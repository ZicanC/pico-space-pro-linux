"""最小 AVB（Android Verified Boot，libavb / avbtool 的格式）+ Android boot 镜像头，纯 Python。

用途（provision/DESIGN.md §2、§3、§5）：
- 解析 vbmeta（256 字节头 `AVB0`、认证块、辅助块里的描述符）、分区镜像末尾的 footer（`AVBf`）；
- 核对 hash 描述符（salt + 镜像前 image_size 字节的 sha256/sha512）；
- 计算 vbmeta digest（与 `avbtool calculate_vbmeta_digest` 相同）；
- 改顶层 vbmeta 的 flags；
- 给模拟设备生成 Algorithm NONE 的 vbmeta 和带未签名 hash footer 的镜像；
- 检查 / 生成 boot 镜像头 v3、v4（`ANDROID!`，页大小 4096）。

AVB 的所有整数是大端；boot 镜像头是小端。

**不做**：不验证 RSA 签名（没有密钥，也不需要）；`VBMeta.algorithm` 只是把头里的算法报告出来。
带签名的 vbmeta 用 auth_hash_ok() 可以核对认证块里的摘要（那只是完整性检查，不是签名验证）。
本模块不产生随机数也不看时间：默认 salt 由分区名确定性地导出。

与 AOSP 的 avbtool / mkbootimg 的交叉验证见 provision/tests/avb-crosscheck.sh。
"""
from __future__ import annotations

import hashlib
import os
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

from .common import PslError

PathLike = Union[str, Path]


class AvbError(PslError):
    """AVB / boot 镜像格式错误，或镜像与要求不符。（PslError 的子类：cli 会打印消息并以非零退出。）"""


# ---------------------------------------------------------------- 常量
VBMETA_MAGIC = b"AVB0"
VBMETA_HEADER_SIZE = 256
VBMETA_HEADER_FMT = "!4s2L2QL2Q2Q2Q2Q2QQLL47sx80x"
FLAGS_OFFSET = 120                      # 头里 flags（uint32）的偏移
MAX_VBMETA_SIZE = 64 * 1024             # avbtool 给 vbmeta 留的最大空间
MAX_FOOTER_SIZE = 4096

FOOTER_MAGIC = b"AVBf"
FOOTER_SIZE = 64
FOOTER_FMT = "!4s2LQQQ28x"

BLOCK_SIZE = 4096                       # avbtool 对非 sparse 镜像用的块大小
DEFAULT_RELEASE_STRING = "avbtool 1.3.0"

FLAG_HASHTREE_DISABLED = 1              # AVB_VBMETA_IMAGE_FLAGS_HASHTREE_DISABLED
FLAG_VERIFICATION_DISABLED = 2          # AVB_VBMETA_IMAGE_FLAGS_VERIFICATION_DISABLED

TAG_PROPERTY = 0
TAG_HASHTREE = 1
TAG_HASH = 2
TAG_KERNEL_CMDLINE = 3
TAG_CHAIN_PARTITION = 4

DESC_HEADER_FMT = "!QQ"                 # tag, num_bytes_following
PROPERTY_FMT = "!QQQQ"                  # + key 长度, value 长度
HASHTREE_FMT = "!QQLQQQLLLQQ32sLLLL60s"
HASH_FMT = "!QQQ32sLLLL60s"
KERNEL_CMDLINE_FMT = "!QQLL"
CHAIN_FMT = "!QQLLLL60s"

# AvbAlgorithmType → (名字, 认证块里摘要的 hashlib 名, 摘要字节数, 签名字节数, 公钥字节数)
ALGORITHMS = {
    0: ("NONE", "", 0, 0, 0),
    1: ("SHA256_RSA2048", "sha256", 32, 256, 520),
    2: ("SHA256_RSA4096", "sha256", 32, 512, 1032),
    3: ("SHA256_RSA8192", "sha256", 32, 1024, 2056),
    4: ("SHA512_RSA2048", "sha512", 64, 256, 520),
    5: ("SHA512_RSA4096", "sha512", 64, 512, 1032),
    6: ("SHA512_RSA8192", "sha512", 64, 1024, 2056),
    7: ("MLDSA65", "", 0, 3309, 1952),
    8: ("MLDSA87", "", 0, 4627, 2592),
}
HASH_ALGORITHMS = ("sha256", "sha512")

BOOT_MAGIC = b"ANDROID!"
BOOT_PAGE = 4096
BOOT_HEADER_V3_SIZE = 1580
BOOT_HEADER_V4_SIZE = 1584
BOOT_CMDLINE_SIZE = 1536
BOOT_V3_FMT = "<8sIIII4II1536s"         # magic, kernel, ramdisk, os_version, header_size, 保留×4, 头版本, cmdline
_CHUNK = 1 << 20


# ---------------------------------------------------------------- 数据类
@dataclass
class HashDescriptor:
    partition_name: str
    image_size: int
    hash_algorithm: str
    salt: bytes
    digest: bytes
    flags: int = 0

    def encode(self) -> bytes:
        name = self.partition_name.encode("utf-8")
        nbf = struct.calcsize(HASH_FMT) + len(name) + len(self.salt) + len(self.digest) - 16
        padded = _round_up(nbf, 8)
        head = struct.pack(HASH_FMT, TAG_HASH, padded, self.image_size, self.hash_algorithm.encode("ascii"),
                           len(name), len(self.salt), len(self.digest), self.flags, b"\0" * 60)
        return head + name + self.salt + self.digest + b"\0" * (padded - nbf)


@dataclass
class ChainDescriptor:
    partition_name: str
    rollback_index_location: int
    public_key: bytes
    flags: int = 0

    def encode(self) -> bytes:
        name = self.partition_name.encode("utf-8")
        nbf = struct.calcsize(CHAIN_FMT) + len(name) + len(self.public_key) - 16
        padded = _round_up(nbf, 8)
        head = struct.pack(CHAIN_FMT, TAG_CHAIN_PARTITION, padded, self.rollback_index_location,
                           len(name), len(self.public_key), self.flags, b"\0" * 60)
        return head + name + self.public_key + b"\0" * (padded - nbf)


@dataclass
class HashtreeDescriptor:
    """只解析（不核对 hashtree）。"""
    partition_name: str
    dm_verity_version: int
    image_size: int
    tree_offset: int
    tree_size: int
    data_block_size: int
    hash_block_size: int
    fec_num_roots: int
    fec_offset: int
    fec_size: int
    hash_algorithm: str
    salt: bytes
    root_digest: bytes
    flags: int = 0

    def encode(self) -> bytes:
        name = self.partition_name.encode("utf-8")
        nbf = struct.calcsize(HASHTREE_FMT) + len(name) + len(self.salt) + len(self.root_digest) - 16
        padded = _round_up(nbf, 8)
        head = struct.pack(HASHTREE_FMT, TAG_HASHTREE, padded, self.dm_verity_version, self.image_size,
                           self.tree_offset, self.tree_size, self.data_block_size, self.hash_block_size,
                           self.fec_num_roots, self.fec_offset, self.fec_size,
                           self.hash_algorithm.encode("ascii"), len(name), len(self.salt),
                           len(self.root_digest), self.flags, b"\0" * 60)
        return head + name + self.salt + self.root_digest + b"\0" * (padded - nbf)


@dataclass
class PropertyDescriptor:
    key: str
    value: bytes

    def encode(self) -> bytes:
        key = self.key.encode("utf-8")
        nbf = struct.calcsize(PROPERTY_FMT) + len(key) + len(self.value) + 2 - 16
        padded = _round_up(nbf, 8)
        head = struct.pack(PROPERTY_FMT, TAG_PROPERTY, padded, len(key), len(self.value))
        return head + key + b"\0" + self.value + b"\0" + b"\0" * (padded - nbf)


@dataclass
class KernelCmdlineDescriptor:
    flags: int
    kernel_cmdline: str

    def encode(self) -> bytes:
        cmdline = self.kernel_cmdline.encode("utf-8")
        nbf = struct.calcsize(KERNEL_CMDLINE_FMT) + len(cmdline) - 16
        padded = _round_up(nbf, 8)
        head = struct.pack(KERNEL_CMDLINE_FMT, TAG_KERNEL_CMDLINE, padded, self.flags, len(cmdline))
        return head + cmdline + b"\0" * (padded - nbf)


@dataclass
class UnknownDescriptor:
    """不认识的 tag：原样保留（data 是 16 字节描述符头之后的内容）。"""
    tag: int
    data: bytes

    def encode(self) -> bytes:
        padded = _round_up(len(self.data), 8)
        return struct.pack(DESC_HEADER_FMT, self.tag, padded) + self.data + b"\0" * (padded - len(self.data))


Unknown = UnknownDescriptor
Descriptor = Union[HashDescriptor, ChainDescriptor, HashtreeDescriptor, PropertyDescriptor,
                   KernelCmdlineDescriptor, UnknownDescriptor]


@dataclass
class VBMeta:
    algorithm_type: int
    flags: int
    rollback_index: int
    rollback_index_location: int
    release_string: str
    descriptors: List[Descriptor]
    auth_size: int                      # 认证块字节数
    aux_size: int                       # 辅助块字节数
    public_key: bytes                   # AVB 公钥 blob（未签名时为空）
    total_size: int                     # 256 + auth_size + aux_size
    libavb_version: Tuple[int, int] = (1, 0)   # required_libavb_version_major / minor
    public_key_metadata: bytes = b""

    @property
    def algorithm(self) -> str:
        """算法名（NONE、SHA256_RSA4096…）；不认识的类型给出 UNKNOWN(<n>)。"""
        entry = ALGORITHMS.get(self.algorithm_type)
        return entry[0] if entry else "UNKNOWN(%d)" % self.algorithm_type

    @property
    def signed(self) -> bool:
        return self.algorithm_type != 0

    @property
    def verification_disabled(self) -> bool:
        return bool(self.flags & FLAG_VERIFICATION_DISABLED)

    @property
    def hashtree_disabled(self) -> bool:
        return bool(self.flags & FLAG_HASHTREE_DISABLED)


@dataclass
class Footer:
    original_image_size: int
    vbmeta_offset: int
    vbmeta_size: int
    version: Tuple[int, int] = (1, 0)


@dataclass
class BootHeader:
    version: int
    kernel_size: int
    ramdisk_size: int
    os_version_raw: int
    header_size: int
    cmdline: str
    signature_size: int = 0             # 只有 v4 有；v3 恒为 0

    @property
    def kernel_offset(self) -> int:
        return BOOT_PAGE

    @property
    def ramdisk_offset(self) -> int:
        return BOOT_PAGE + _round_up(self.kernel_size, BOOT_PAGE)

    @property
    def content_size(self) -> int:
        """头 + kernel + ramdisk + 签名（各自按页对齐）的总字节数。"""
        return (self.ramdisk_offset + _round_up(self.ramdisk_size, BOOT_PAGE)
                + _round_up(self.signature_size, BOOT_PAGE))

    @property
    def os_version(self) -> str:
        v = self.os_version_raw >> 11
        return "%d.%d.%d" % ((v >> 14) & 0x7F, (v >> 7) & 0x7F, v & 0x7F) if v else ""

    @property
    def os_patch_level(self) -> str:
        p = self.os_version_raw & 0x7FF
        return "%04d-%02d" % (2000 + (p >> 4), p & 0xF) if p else ""


# ---------------------------------------------------------------- 小工具
def _round_up(n: int, size: int) -> int:
    return (n + size - 1) // size * size


def _read_at(path: PathLike, offset: int, size: int) -> bytes:
    with open(str(path), "rb") as f:
        f.seek(offset)
        return f.read(size)


def _file_size(path: PathLike) -> int:
    try:
        return os.path.getsize(str(path))
    except OSError as e:
        raise AvbError("读不到镜像 %s：%s" % (path, e.strerror or e))


def _decode(raw: bytes, what: str) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise AvbError("%s 不是合法的 UTF-8" % what)


def _hasher(name: str):
    if name not in HASH_ALGORITHMS:
        raise AvbError("不支持的哈希算法 %r（只支持 %s）" % (name, " / ".join(HASH_ALGORITHMS)))
    return hashlib.new(name)


def _hash_name(raw: bytes) -> str:
    return _decode(raw.split(b"\0", 1)[0], "描述符里的哈希算法名")


def default_salt(partition_name: str) -> bytes:
    """确定性的默认 salt（32 字节）：只由分区名决定，不用随机数。只给模拟设备和测试用。"""
    return hashlib.sha256(b"psl-avb-salt:" + partition_name.encode("utf-8")).digest()


# ---------------------------------------------------------------- vbmeta 解析
def _in_block(offset: int, size: int, block: int) -> bool:
    return offset + size <= block


def _unpack_header(data: bytes) -> tuple:
    if len(data) < VBMETA_HEADER_SIZE:
        raise AvbError("vbmeta 太短：%d 字节，头就要 %d 字节" % (len(data), VBMETA_HEADER_SIZE))
    fields = struct.unpack(VBMETA_HEADER_FMT, bytes(data[:VBMETA_HEADER_SIZE]))
    if fields[0] != VBMETA_MAGIC:
        raise AvbError("不是 vbmeta：魔数不是 AVB0")
    return fields


def vbmeta_blob_size(data: bytes) -> int:
    """vbmeta 结构的实际字节数：256 + 认证块 + 辅助块（不含 vbmeta 分区后面的填充）。"""
    fields = _unpack_header(data)
    return VBMETA_HEADER_SIZE + fields[3] + fields[4]


def parse_descriptors(data: bytes) -> List[Descriptor]:
    """解析辅助块里的描述符区。"""
    out = []                            # type: List[Descriptor]
    pos = 0
    while pos < len(data):
        if len(data) - pos < 16:
            raise AvbError("描述符区在偏移 %d 处被截断" % pos)
        tag, nbf = struct.unpack_from(DESC_HEADER_FMT, data, pos)
        if nbf % 8 or pos + 16 + nbf > len(data):
            raise AvbError("偏移 %d 处的描述符长度不合法（num_bytes_following=%d）" % (pos, nbf))
        out.append(_parse_descriptor(tag, data[pos:pos + 16 + nbf]))
        pos += 16 + nbf
    return out


def _tail(raw: bytes, fixed: int, lengths: Sequence[int], what: str) -> List[bytes]:
    """描述符定长部分之后依次排列的变长字段。"""
    if fixed + sum(lengths) > len(raw):
        raise AvbError("%s描述符里的长度字段超出描述符本身" % what)
    out, pos = [], fixed
    for n in lengths:
        out.append(raw[pos:pos + n])
        pos += n
    return out


def _parse_descriptor(tag: int, raw: bytes) -> Descriptor:
    def fixed(fmt: str, what: str) -> tuple:
        if len(raw) < struct.calcsize(fmt):
            raise AvbError("%s描述符太短" % what)
        return struct.unpack_from(fmt, raw, 0)

    if tag == TAG_HASH:
        _, _, image_size, alg, name_len, salt_len, digest_len, flags, _ = fixed(HASH_FMT, "hash ")
        name, salt, digest = _tail(raw, struct.calcsize(HASH_FMT), (name_len, salt_len, digest_len), "hash ")
        return HashDescriptor(_decode(name, "分区名"), image_size, _hash_name(alg), salt, digest, flags)
    if tag == TAG_CHAIN_PARTITION:
        _, _, location, name_len, key_len, flags, _ = fixed(CHAIN_FMT, "chain ")
        name, key = _tail(raw, struct.calcsize(CHAIN_FMT), (name_len, key_len), "chain ")
        return ChainDescriptor(_decode(name, "分区名"), location, key, flags)
    if tag == TAG_HASHTREE:
        (_, _, version, image_size, tree_offset, tree_size, data_bs, hash_bs, fec_roots, fec_offset, fec_size,
         alg, name_len, salt_len, digest_len, flags, _) = fixed(HASHTREE_FMT, "hashtree ")
        name, salt, digest = _tail(raw, struct.calcsize(HASHTREE_FMT), (name_len, salt_len, digest_len),
                                   "hashtree ")
        return HashtreeDescriptor(_decode(name, "分区名"), version, image_size, tree_offset, tree_size, data_bs,
                                  hash_bs, fec_roots, fec_offset, fec_size, _hash_name(alg), salt, digest, flags)
    if tag == TAG_PROPERTY:
        _, _, key_len, value_len = fixed(PROPERTY_FMT, "属性")
        key, _, value = _tail(raw, struct.calcsize(PROPERTY_FMT), (key_len, 1, value_len), "属性")
        return PropertyDescriptor(_decode(key, "属性名"), value)
    if tag == TAG_KERNEL_CMDLINE:
        _, _, flags, cmdline_len = fixed(KERNEL_CMDLINE_FMT, "内核命令行")
        (cmdline,) = _tail(raw, struct.calcsize(KERNEL_CMDLINE_FMT), (cmdline_len,), "内核命令行")
        return KernelCmdlineDescriptor(flags, _decode(cmdline, "内核命令行"))
    return UnknownDescriptor(tag, raw[16:])


def parse_vbmeta(data: bytes) -> VBMeta:
    """解析 vbmeta（data 从 `AVB0` 头开始，后面可以带填充）。

    检查魔数、版本、各块大小和偏移；**不验证签名**：算法见返回值的 algorithm_type / algorithm。
    """
    (_, major, minor, auth_size, aux_size, algorithm_type, hash_offset, hash_size, sig_offset, sig_size,
     key_offset, key_size, pkmd_offset, pkmd_size, desc_offset, desc_size, rollback_index, flags,
     rollback_location, release) = _unpack_header(data)
    if major != 1:
        raise AvbError("不支持的 vbmeta 主版本 %d（只支持 1）" % major)
    if auth_size % 64 or aux_size % 64:
        raise AvbError("vbmeta 的认证块 / 辅助块大小不是 64 的倍数")
    total = VBMETA_HEADER_SIZE + auth_size + aux_size
    if total > len(data):
        raise AvbError("vbmeta 被截断：头声明 %d 字节，实际只有 %d 字节" % (total, len(data)))
    if not (_in_block(hash_offset, hash_size, auth_size) and _in_block(sig_offset, sig_size, auth_size)):
        raise AvbError("vbmeta 的摘要 / 签名超出认证块")
    if not (_in_block(key_offset, key_size, aux_size) and _in_block(pkmd_offset, pkmd_size, aux_size)
            and _in_block(desc_offset, desc_size, aux_size)):
        raise AvbError("vbmeta 的公钥 / 描述符超出辅助块")
    aux = VBMETA_HEADER_SIZE + auth_size
    data = bytes(data[:total])
    return VBMeta(
        algorithm_type=algorithm_type, flags=flags, rollback_index=rollback_index,
        rollback_index_location=rollback_location,
        release_string=_decode(release.rstrip(b"\0"), "release string"),
        descriptors=parse_descriptors(data[aux + desc_offset:aux + desc_offset + desc_size]),
        auth_size=auth_size, aux_size=aux_size,
        public_key=data[aux + key_offset:aux + key_offset + key_size],
        total_size=total, libavb_version=(major, minor),
        public_key_metadata=data[aux + pkmd_offset:aux + pkmd_offset + pkmd_size])


def auth_hash_ok(data: bytes) -> Optional[bool]:
    """认证块里的摘要是否等于 hash(头 + 辅助块)。未签名（NONE）或算法不带摘要时返回 None。

    这只是完整性检查：签名本身不验证。
    """
    vb = parse_vbmeta(data)
    entry = ALGORITHMS.get(vb.algorithm_type)
    if entry is None:
        raise AvbError("不认识的 vbmeta 算法类型 %d" % vb.algorithm_type)
    if not entry[1]:
        return None
    fields = _unpack_header(data)
    hash_offset, hash_size = fields[6], fields[7]
    stored = bytes(data[VBMETA_HEADER_SIZE + hash_offset:VBMETA_HEADER_SIZE + hash_offset + hash_size])
    h = hashlib.new(entry[1])
    h.update(bytes(data[:VBMETA_HEADER_SIZE]))
    h.update(bytes(data[VBMETA_HEADER_SIZE + vb.auth_size:vb.total_size]))
    return h.digest() == stored


# ---------------------------------------------------------------- footer / 读镜像
def find_footer(path: PathLike) -> Optional[Footer]:
    """分区镜像最后 64 字节的 AvbFooter；没有（魔数不符或文件太短）返回 None。

    魔数对但内容不自洽（偏移越界等）→ AvbError。
    """
    size = _file_size(path)
    if size < FOOTER_SIZE:
        return None
    raw = _read_at(path, size - FOOTER_SIZE, FOOTER_SIZE)
    magic, major, minor, original, offset, vbmeta_size = struct.unpack(FOOTER_FMT, raw)
    if magic != FOOTER_MAGIC:
        return None
    if major != 1:
        raise AvbError("%s：不支持的 footer 主版本 %d" % (path, major))
    if (original > offset or offset + vbmeta_size > size - FOOTER_SIZE
            or vbmeta_size < VBMETA_HEADER_SIZE or vbmeta_size > MAX_VBMETA_SIZE):
        raise AvbError("%s：footer 不自洽（原始大小 %d，vbmeta 偏移 %d、大小 %d，镜像 %d 字节）"
                       % (path, original, offset, vbmeta_size, size))
    return Footer(original, offset, vbmeta_size, (major, minor))


def strip_footer_size(path: PathLike) -> int:
    """去掉 footer 后的原始镜像字节数；没有 footer 就是文件大小。不改文件。"""
    footer = find_footer(path)
    return footer.original_image_size if footer else _file_size(path)


def read_image_vbmeta(path: PathLike) -> Tuple[VBMeta, bytes]:
    """读出镜像的 vbmeta：裸 vbmeta 镜像（从偏移 0 开始）或带 footer 的分区镜像都可以。

    返回 (VBMeta, blob)；blob 恰好是 256 + 认证块 + 辅助块，可以直接交给 vbmeta_digest()。
    """
    footer = find_footer(path)
    offset = footer.vbmeta_offset if footer else 0
    limit = footer.vbmeta_size if footer else _file_size(path) - offset
    head = _read_at(path, offset, VBMETA_HEADER_SIZE)
    try:
        size = vbmeta_blob_size(head)
    except AvbError as e:
        raise AvbError("%s：%s" % (path, e))
    if size > limit:
        raise AvbError("%s：vbmeta 被截断（头声明 %d 字节，可用 %d 字节）" % (path, size, limit))
    if size > 16 * MAX_VBMETA_SIZE:
        raise AvbError("%s：vbmeta 大得不合理（%d 字节）" % (path, size))
    blob = _read_at(path, offset, size)
    try:
        return parse_vbmeta(blob), blob
    except AvbError as e:
        raise AvbError("%s：%s" % (path, e))


# ---------------------------------------------------------------- hash 描述符 / digest / flags
def find_hash_descriptor(vb: VBMeta, partition_name: str) -> Optional[HashDescriptor]:
    """vbmeta 里指定分区（不带 _a/_b）的 hash 描述符；没有返回 None。"""
    for d in vb.descriptors:
        if isinstance(d, HashDescriptor) and d.partition_name == partition_name:
            return d
    return None


def find_chain_descriptors(vb: VBMeta) -> List[ChainDescriptor]:
    """按描述符顺序给出所有 chain 描述符（vbmeta_digest 要按这个顺序带上各自的 vbmeta）。"""
    return [d for d in vb.descriptors if isinstance(d, ChainDescriptor)]


def _hash_file(path: PathLike, algorithm: str, salt: bytes, size: int) -> Optional[bytes]:
    """hash(salt + 文件前 size 字节)；文件不够长返回 None。"""
    h = _hasher(algorithm)
    h.update(salt)
    left = size
    try:
        with open(str(path), "rb") as f:
            while left:
                chunk = f.read(min(_CHUNK, left))
                if not chunk:
                    return None
                h.update(chunk)
                left -= len(chunk)
    except OSError as e:
        raise AvbError("读不到镜像 %s：%s" % (path, e.strerror or e))
    return h.digest()


def verify_hash_descriptor(desc: HashDescriptor, image_path: PathLike) -> bool:
    """镜像是否与 hash 描述符相符：hash(salt + 镜像前 image_size 字节) == digest。

    镜像比 image_size 短、或描述符没有 digest（设备上的 persistent digest，这里无从核对）→ False。
    """
    if not desc.digest:
        _hasher(desc.hash_algorithm)
        return False
    digest = _hash_file(image_path, desc.hash_algorithm, desc.salt, desc.image_size)
    return digest is not None and digest == desc.digest


def vbmeta_digest(blobs: Sequence[bytes], alg: str = "sha256") -> str:
    """vbmeta digest（十六进制），与 `avbtool calculate_vbmeta_digest` 相同。

    blobs：顶层 vbmeta 的 blob，后面按顶层 vbmeta 里 chain 描述符的顺序跟上每个 chained 分区的 vbmeta blob
    （read_image_vbmeta() 返回的第二项）。比头里声明的大小长的 blob（带分区填充）只取声明的那部分。
    设备上 Android 的 ro.boot.vbmeta.digest 是同一个值。
    """
    if not blobs:
        raise AvbError("vbmeta_digest：至少要有顶层 vbmeta")
    h = _hasher(alg)
    for blob in blobs:
        size = parse_vbmeta(blob).total_size
        h.update(bytes(blob[:size]))
    return h.hexdigest()


def set_flags(vbmeta_data: bytes, flags: int) -> bytes:
    """返回把头里的 flags 改成给定值的副本（长度不变，其它字节不动）。

    注意：改过之后认证块里的摘要和签名就对不上了（原来有签名的 vbmeta 变成“签名无效”）。
    只有已解锁的设备才会接受这样的 vbmeta；Algorithm NONE 的 vbmeta 本来就没有签名。
    """
    if not 0 <= flags <= 0xFFFFFFFF:
        raise AvbError("flags 超出 32 位范围：%r" % (flags,))
    parse_vbmeta(vbmeta_data)
    out = bytearray(vbmeta_data)
    struct.pack_into("!L", out, FLAGS_OFFSET, flags)
    return bytes(out)


# ---------------------------------------------------------------- 生成（Algorithm NONE）
def _required_minor(descriptors: Sequence[Descriptor], rollback_index_location: int) -> int:
    """avbtool 的规则：DO_NOT_USE_AB 或 persistent digest（没有 digest）→ 1.1；回滚位置 > 0 → 1.2；
    chain 描述符带 DO_NOT_USE_AB → 1.3。"""
    minor = 0
    for d in descriptors:
        if isinstance(d, HashDescriptor) and (d.flags & 1 or not d.digest):
            minor = max(minor, 1)
        elif isinstance(d, HashtreeDescriptor) and (d.flags & 1 or not d.root_digest):
            minor = max(minor, 1)
        elif isinstance(d, ChainDescriptor) and d.flags & 1:
            minor = max(minor, 3)
    if rollback_index_location > 0:
        minor = max(minor, 2)
    return minor


def make_vbmeta(descriptors: Sequence[Descriptor], flags: int = 0, rollback_index: int = 0,
                release_string: str = DEFAULT_RELEASE_STRING, pad_to: Optional[int] = 65536,
                rollback_index_location: int = 0, libavb_minor: Optional[int] = None) -> bytes:
    """生成未签名（Algorithm NONE、没有认证块）的 vbmeta，编码与 avbtool 逐字节相同。

    descriptors 按给定顺序写入。（avbtool make_vbmeta_image 的顺序是：chain 描述符在前，
    --include_descriptors_from_image 的描述符按“类型名_分区名”排序在后；要逐字节一致由调用方排好。）
    pad_to：把结果用 0 补到这么多字节（vbmeta 分区镜像通常 65536）；None 或 0 不补。
    libavb_minor：头里要求的 libavb 次版本；None 时按 avbtool 的规则由内容推出。
    """
    encoded = b"".join(d.encode() for d in descriptors)
    aux_size = _round_up(len(encoded), 64)
    release = release_string.encode("utf-8")
    if len(release) > 47:
        raise AvbError("release string 太长（最多 47 字节）")
    if libavb_minor is None:
        libavb_minor = _required_minor(descriptors, rollback_index_location)
    header = struct.pack(
        VBMETA_HEADER_FMT, VBMETA_MAGIC, 1, libavb_minor,
        0, aux_size,                    # 认证块、辅助块大小
        0,                              # Algorithm NONE
        0, 0, 0, 0,                     # 摘要、签名：偏移和大小
        len(encoded), 0,                # 公钥：紧跟在描述符后，大小 0
        len(encoded), 0,                # 公钥元数据
        0, len(encoded),                # 描述符
        rollback_index, flags, rollback_index_location, release)
    blob = header + encoded + b"\0" * (aux_size - len(encoded))
    if pad_to:
        if len(blob) > pad_to:
            raise AvbError("vbmeta 有 %d 字节，放不进 %d 字节" % (len(blob), pad_to))
        blob += b"\0" * (pad_to - len(blob))
    return blob


def make_hash_descriptor(partition_name: str, image_path: PathLike, image_size: Optional[int] = None,
                         salt: Optional[bytes] = None, hash_algorithm: str = "sha256",
                         flags: int = 0) -> HashDescriptor:
    """给镜像算 hash 描述符。

    image_size 缺省 = 去掉 footer 后的原始大小（没有 footer 就是文件大小）；salt 缺省 = default_salt(分区名)。
    """
    if image_size is None:
        image_size = strip_footer_size(image_path)
    if salt is None:
        salt = default_salt(partition_name)
    digest = _hash_file(image_path, hash_algorithm, salt, image_size)
    if digest is None:
        raise AvbError("%s 不到 %d 字节，算不了 hash 描述符" % (image_path, image_size))
    return HashDescriptor(partition_name, image_size, hash_algorithm, bytes(salt), digest, flags)


def add_hash_footer(image_path: PathLike, partition_size: int, partition_name: str,
                    salt: Optional[bytes] = None, hash_algorithm: str = "sha256",
                    release_string: str = DEFAULT_RELEASE_STRING) -> None:
    """就地给镜像加未签名的 hash footer，相当于 `avbtool add_hash_footer --algorithm NONE`。

    结果文件恰好 partition_size 字节：原始内容（补 0 到 4096 的倍数）、vbmeta blob（补到 4096 的倍数）、
    空洞、最后一个块的末尾 64 字节是 footer。已经有 footer 的镜像先截回原始大小（幂等）。
    salt 缺省 = default_salt(分区名)。出错时文件恢复为原始大小。
    """
    if partition_size % BLOCK_SIZE:
        raise AvbError("分区大小 %d 不是 %d 的倍数" % (partition_size, BLOCK_SIZE))
    reserve = MAX_VBMETA_SIZE + MAX_FOOTER_SIZE
    if partition_size < reserve:
        raise AvbError("分区大小 %d 太小，至少要 %d" % (partition_size, reserve))
    original = strip_footer_size(image_path)
    if original > partition_size - reserve:
        raise AvbError("镜像 %d 字节，超过分区 %d 字节能放的上限 %d（要给 vbmeta 和 footer 留 %d）"
                       % (original, partition_size, partition_size - reserve, reserve))
    with open(str(image_path), "r+b") as f:
        f.truncate(original)
    try:
        desc = make_hash_descriptor(partition_name, image_path, original, salt, hash_algorithm)
        blob = make_vbmeta([desc], release_string=release_string, pad_to=None)
        vbmeta_offset = _round_up(original, BLOCK_SIZE)
        footer = struct.pack(FOOTER_FMT, FOOTER_MAGIC, 1, 0, original, vbmeta_offset, len(blob))
        with open(str(image_path), "r+b") as f:
            f.truncate(partition_size)  # 中间是空洞（稀疏）
            f.seek(vbmeta_offset)
            f.write(blob)
            f.seek(partition_size - FOOTER_SIZE)
            f.write(footer)
    except Exception:
        with open(str(image_path), "r+b") as f:
            f.truncate(original)
        raise


# ---------------------------------------------------------------- boot 镜像头（v3 / v4）
def encode_os_version(os_version: str = "", os_patch_level: str = "") -> int:
    """"13.0.0" + "2023-05" → 头里的 os_version 字段（与 mkbootimg 的 --os_version / --os_patch_level 相同）。"""
    version = 0
    if os_version:
        m = re.match(r"^(\d{1,3})(?:\.(\d{1,3})(?:\.(\d{1,3}))?)?$", os_version)
        if not m:
            raise AvbError("os_version 格式不对：%r（应为 A[.B[.C]]）" % os_version)
        a, b, c = (int(x) if x else 0 for x in m.groups())
        if max(a, b, c) >= 128:
            raise AvbError("os_version 每段必须小于 128：%r" % os_version)
        version = (a << 14) | (b << 7) | c
    patch = 0
    if os_patch_level:
        m = re.match(r"^(\d{4})-(\d{2})(?:-\d{2})?$", os_patch_level)
        if not m or not (2000 <= int(m.group(1)) < 2128 and 1 <= int(m.group(2)) <= 12):
            raise AvbError("os_patch_level 格式不对：%r（应为 YYYY-MM）" % os_patch_level)
        patch = ((int(m.group(1)) - 2000) << 4) | int(m.group(2))
    return (version << 11) | patch


def parse_boot_header_bytes(data: bytes, image_size: Optional[int] = None) -> BootHeader:
    """解析 boot 镜像头（data 至少是镜像开头的 1584 字节）。image_size 给出时检查各段没有超出镜像。"""
    if len(data) < 44 or data[:8] != BOOT_MAGIC:
        raise AvbError("不是 boot 镜像：魔数不是 ANDROID!")
    (version,) = struct.unpack_from("<I", data, 40)
    if version not in (3, 4):
        raise AvbError("不支持的 boot 头版本 %d（只支持 3、4）" % version)
    expected = BOOT_HEADER_V4_SIZE if version == 4 else BOOT_HEADER_V3_SIZE
    if len(data) < expected:
        raise AvbError("boot 镜像头被截断：%d 字节，v%d 要 %d 字节" % (len(data), version, expected))
    _, kernel_size, ramdisk_size, os_version, header_size, _, _, _, _, _, cmdline = \
        struct.unpack_from(BOOT_V3_FMT, data, 0)
    if header_size != expected:
        raise AvbError("boot 头 v%d 的 header_size 是 %d，应为 %d" % (version, header_size, expected))
    signature_size = struct.unpack_from("<I", data, BOOT_HEADER_V3_SIZE)[0] if version == 4 else 0
    header = BootHeader(version, kernel_size, ramdisk_size, os_version, header_size,
                        _decode(cmdline.split(b"\0", 1)[0], "boot cmdline"), signature_size)
    if image_size is not None and header.content_size > image_size:
        raise AvbError("boot 镜像被截断：头声明的内容要 %d 字节，镜像只有 %d 字节"
                       % (header.content_size, image_size))
    return header


def parse_boot_header(path: PathLike) -> BootHeader:
    """读 boot / init_boot 镜像的头（魔数 ANDROID!，v3 或 v4；其它版本 → AvbError）。

    同时检查 kernel / ramdisk / 签名各段没有超出镜像（带 AVB footer 的镜像按原始大小算）。
    """
    try:
        return parse_boot_header_bytes(_read_at(path, 0, BOOT_HEADER_V4_SIZE), strip_footer_size(path))
    except AvbError as e:
        raise AvbError("%s：%s" % (path, e))
    except OSError as e:
        raise AvbError("读不到镜像 %s：%s" % (path, e.strerror or e))


def boot_ramdisk(path: PathLike) -> bytes:
    """boot / init_boot 镜像里的 ramdisk（原样，通常是压缩过的 cpio）。"""
    header = parse_boot_header(path)
    data = _read_at(path, header.ramdisk_offset, header.ramdisk_size)
    if len(data) != header.ramdisk_size:
        raise AvbError("%s：ramdisk 被截断" % path)
    return data


def make_boot_image(ramdisk: bytes, kernel: bytes = b"", os_version: Union[int, str] = 0,
                    header_version: int = 4, pad_to: Optional[int] = None, cmdline: str = "",
                    os_patch_level: str = "") -> bytes:
    """生成 boot 镜像（v3 / v4：页大小 4096；头、kernel、ramdisk 各自补 0 到整页），与 mkbootimg 逐字节相同。

    init_boot 就是 kernel 为空、只有 ramdisk 的 v4 镜像。不带 boot 签名段（signature_size = 0）。
    os_version：头里的原始 32 位值，或 "13.0.0" 这样的字符串（配合 os_patch_level="2023-05"）。
    pad_to：补 0 到这么多字节；None 不补。
    """
    if header_version not in (3, 4):
        raise AvbError("不支持的 boot 头版本 %d（只支持 3、4）" % header_version)
    if isinstance(os_version, str):
        raw_version = encode_os_version(os_version, os_patch_level)
    else:
        raw_version = int(os_version)
        if os_patch_level:
            raise AvbError("os_version 给的是原始值时不能再给 os_patch_level")
    if not 0 <= raw_version <= 0xFFFFFFFF:
        raise AvbError("os_version 超出 32 位范围")
    args = cmdline.encode("utf-8")
    if len(args) >= BOOT_CMDLINE_SIZE:
        raise AvbError("boot cmdline 太长（最多 %d 字节）" % (BOOT_CMDLINE_SIZE - 1))
    header_size = BOOT_HEADER_V4_SIZE if header_version == 4 else BOOT_HEADER_V3_SIZE
    header = struct.pack(BOOT_V3_FMT, BOOT_MAGIC, len(kernel), len(ramdisk), raw_version, header_size,
                         0, 0, 0, 0, header_version, args)
    if header_version == 4:
        header += struct.pack("<I", 0)

    def page(b: bytes) -> bytes:
        return bytes(b) + b"\0" * (_round_up(len(b), BOOT_PAGE) - len(b))

    image = page(header) + page(kernel) + page(ramdisk)
    if pad_to:
        if len(image) > pad_to:
            raise AvbError("boot 镜像有 %d 字节，放不进 %d 字节" % (len(image), pad_to))
        image += b"\0" * (pad_to - len(image))
    return image
