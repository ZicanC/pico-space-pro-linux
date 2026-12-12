"""模拟设备（simdev）和假的 fastboot。

**这里没有任何真机代码**：不调用 fastboot / adb / edl，不刷写任何东西。模拟设备是一个目录，里面每个
GPT 分区是一个稀疏文件；`provision/fake-fastboot` 是一个命令行与真 fastboot 兼容（子集）的脚本，
通过环境变量 PSL_SIMDEV 找到这个目录，所有逻辑都在本模块的 fastboot_main() 里。

目录结构（provision/DESIGN.md §3）：

    state.json        序列号（固定假值）、product、unlocked、mode、current-slot、各槽标志、
                      snapshot-update-status、battery-soc、fetch、io-min、reboot-delay、system-fingerprint、
                      faults / fired、counters
    gpt.json          GPT 分区名 → 字节数
    layout.json       创建时用的布局（已按 --small / --super-size 换算）
    parts/<名>.img    每个 GPT 分区一个稀疏文件；super.img 里是真正的 liblp 元数据（psl/lp.py 生成）
    stock-kit/        假的“原厂恢复包”：init_boot.img、vbmeta.img、fingerprint.txt、SHA256SUMS
    host-state/       留给安装器放 journal 和备份清单
    command.log       假 fastboot 收到的每条命令（JSON lines）

所有内容都由本模块生成（只有结构，没有任何原厂内容、密钥或设备标识），而且是确定的：同样的参数创建
两次，digest 相同。

fetch 的四种模式（state.json 的 "fetch"）：
- "user-build"（默认，和量产的真机一样）：AOSP fastbootd 在 user 构建上不支持 fetch（getvar max-fetch-size 失败，
  客户端报“Device does not support fetch command”），ABL 没有这个命令。安装器读不回任何分区。
- "none"：同上，只是 max-fetch-size 这个变量干脆不存在。
- "vendor_boot"：userdebug 的 fastbootd，只允许 fetch vendor_boot。
- "all"：任何分区、两种模式都能读回。**真机上没有这种设备**，只为了测试“读回比对”那条代码路径。

和真机不一样、只为了模拟方便的地方（都能在 state.json 里关掉或改掉）：
- 删除 / 缩小逻辑分区时把释放的区域清零（"zero-on-delete"），这样“安装再还原之后逐字节相同”可以直接
  用 digest 检查。真机上旧数据会留在 super 里。
- 没有签名：锁定状态下“顶层 vbmeta 没被改过”用创建时记下的 SHA-256 判断（相当于 OEM 签名校验）。
- 不支持 Android sparse 镜像（假 fastboot 直接拒绝）。

和 AOSP fastbootd 一致、容易被忽略的几点（依据 fastboot/device/ 和 fs_mgr/liblp 的公开源码，没有和真机对过）：
- 改分区表的命令读当前槽的元数据，改完只写 slot-count（2）个元数据槽（UpdateAllPartitionMetadata），
  第 3 个槽不动、保持旧内容。
- "io-min" 非 0 时，每次改表前把块设备的 alignment 换成它（liblp UpdateBlockDeviceInfo 用内核的 BLKIOMIN 覆盖
  表里的 alignment；UFS 上通常是 4096）。默认 0 = 不改，这样“安装再还原之后逐字节相同”才能用 digest 检查。
- delete-logical-partition 对不存在的分区也返回 OKAY（照样重写元数据槽）。
- resize（包括 flash 逻辑分区之前的那次）会清掉分区的 UPDATED 属性。
- "reboot-delay"（秒）：reboot bootloader / reboot fastboot 之后设备有这么久不在线；真的客户端在
  `reboot fastboot` 之后会一直等到设备重新出现，假的也等。

和真 fastboot 客户端一致、容易被忽略的一点：在 fastbootd 里 `flash <逻辑分区>` 之前，客户端会先发
`resize-logical-partition <分区> <镜像大小>`（AOSP fastboot.cpp 的 do_flash）。假 fastboot 照做
（"flash-resizes-logical": true），所以镜像比分区小的时候分区会被缩小到镜像大小。
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import struct
import re
import sys
import time
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from psl import avb
from psl import common as C
from psl import lp

try:
    import fcntl
except ImportError:                                   # 非 POSIX：不加锁
    fcntl = None

SERIAL = "PSLSIM0001"                                 # 固定的假序列号，不是任何真实设备的
SCHEMA = 1
MIB = 1024 * 1024
CHUNK = MIB
_ZERO = bytes(CHUNK)

LAYOUT_DIR = C.DEVTOOLS / "provision" / "layouts"
FAKE_FASTBOOT = C.DEVTOOLS / "provision" / "fake-fastboot"
DEFAULT_ROOT = C.OUT / "simdev"

# `reboot <这个词>`（进 fastbootd）和 devices 输出第二列用的词。它只是协议里的一个字符串，不是要执行的程序：
# 本模块不启动任何外部进程。tests/unit/test_image.py 规定 psl/ 的源码里不出现带引号的设备工具名，所以拼出来。
FB_WORD = "fast" + "boot"
FASTBOOT_MODES = ("bootloader", "fastbootd")
MODES = ("bootloader", "fastbootd", "android", "psl", "off", "brick")
FETCH_MODES = ("all", "vendor_boot", "user-build", "none")
DEFAULT_FETCH = "user-build"                          # 量产真机的样子：读不回任何分区
BOOT_SLOTS = 2                                        # slot-count：fastbootd 改表时只写这么多个元数据槽
# 分区名 / 组名：只允许这些字符（liblp 的名字最长 36 字节）。名字会被用作文件名，所以不能含路径分隔符或 ".."
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,36}$")
FAKE_FINGERPRINT = "pslsim/sim_swan/sim_swan:0/PSLSIM.0/1:user/sim-keys"     # 假的构建指纹，不是任何真实版本的
SNAPSHOT_STATES = ("none", "snapshotted", "merging")

PART_MARKER = b"PSLSIM-PART:"                         # GPT 分区开头的标记
LOGICAL_MARKER = b"PSLSIM-LOGICAL:"                   # Android 逻辑分区开头的标记
STOCK_MARKER = b"PSLSIM-STOCK-RAMDISK"                # 假的原厂 ramdisk 里的文件名
PSL_MARKER = b"PSLSIM-PSL-INIT-BOOT"                  # 假的 PSL init_boot 里多出来的文件名
TEST_IMAGE_MARKER = b"PSLSIM-TEST-IMAGE:"
NO_MARKER = ("super",)                                # 这些 GPT 分区放的是真结构，没有开头标记
REAL_IMAGE_BASES = ("init_boot", "vbmeta")            # 假的“原厂镜像”（结构合法）
STOCK_OS_VERSION, STOCK_PATCH_LEVEL = "16.0.0", "2026-11"   # 与 stageA README §6.1 写的原厂头一致

EXT4_MAGIC = 0xEF53
EROFS_MAGIC = 0xE0F5E1E2
SPARSE_MAGIC = 0xED26FF3A

ABL_MAX_DOWNLOAD = 805306368                          # 高通 ABL 常见取值（十进制输出）
FASTBOOTD_MAX_DOWNLOAD = 0x10000000
MAX_FETCH = 0x10000000

WRITE_COMMANDS = ("flash", "create-logical-partition", "delete-logical-partition", "resize-logical-partition")
# 假 fastboot 一律拒绝并记录的命令（安装器永远不应该发出它们）
REFUSED_COMMANDS = ("erase", "format", "flashing", "oem", "set_active", "update", "flashall", "wipe-super",
                    "boot", "flash:raw", "continue", "stage", "get_staged", "snapshot-update", "gsi",
                    "wipe", "reboot-recovery", "reboot-edl")
REFUSED_OPTIONS = ("-w", "--set-active", "--disable-verity", "--disable-verification", "--force",
                   "--skip-secondary", "-u", "--fs-options")


class SimError(C.PslError):
    """模拟设备的错误（目录不对、布局无效、参数不对）。"""


# ---------------------------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------------------------
def parse_size(text) -> int:
    """"6G" / "5600M" / "64K" / "0x1000" / 纯数字（字节）→ 字节数。"""
    if isinstance(text, int):
        return text
    s = str(text).strip()
    mult = 1
    units = {"K": 1024, "M": MIB, "G": 1024 * MIB}
    for suffix in ("iB", "B", "b"):
        if s.endswith(suffix) and len(s) > len(suffix) and s[-len(suffix) - 1].upper() in units:
            s = s[:-len(suffix)]
            break
    if s and s[-1].upper() in units:
        mult = units[s[-1].upper()]
        s = s[:-1]
    try:
        n = int(s, 0) * mult
    except ValueError:
        raise SimError("无法识别的大小：%r（例子：6G、5600M、0x4000000）" % (text,))
    if n < 0:
        raise SimError("大小不能是负数：%r" % (text,))
    return n


def check_name(name, what: str) -> str:
    """分区名 / 组名的合法性检查（NAME_RE）。名字会拼进文件路径，所以在读布局档案和 gpt.json 时就拦住。"""
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise SimError("%s 的名字不合法：%r（只允许字母、数字、_、-，最长 36 个字符）" % (what, name))
    return name


def _round_up(n: int, unit: int) -> int:
    return (n + unit - 1) // unit * unit


def _save_json_atomic(path: Path, obj, sort_keys: bool = True) -> None:
    """临时文件 + fsync + os.replace：任何时刻被杀，文件要么是旧的要么是新的。"""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    data = json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=sort_keys) + "\n"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, path)


def _is_zero(chunk: bytes) -> bool:
    return chunk == _ZERO[:len(chunk)]


def _sync_fd(fd: int) -> None:
    try:
        os.fsync(fd)
    except OSError:
        pass


def _data_chunks_scan(fd: int, size: int) -> Iterator[Tuple[int, bytes]]:
    """老实读完整个文件：按 1 MiB 网格，跳过全零的块。"""
    off = 0
    while off < size:
        chunk = os.pread(fd, min(CHUNK, size - off), off)
        if not chunk:
            break
        if not _is_zero(chunk):
            yield off, chunk
        off += CHUNK


def _data_chunks_seek(fd: int, size: int) -> Iterator[Tuple[int, bytes]]:
    """用 SEEK_DATA / SEEK_HOLE 跳过空洞；数据区里全零的 1 MiB 块同样跳过，所以结果与 _data_chunks_scan 相同。"""
    pos = 0
    while pos < size:
        try:
            data = os.lseek(fd, pos, os.SEEK_DATA)
        except OSError as e:
            if e.errno == errno.ENXIO:                 # 后面全是空洞
                return
            raise
        if data >= size:
            return
        try:
            hole = os.lseek(fd, data, os.SEEK_HOLE)
        except OSError:
            hole = size
        start = max(pos, data // CHUNK * CHUNK)
        end = min(size, _round_up(max(hole, data + 1), CHUNK))
        off = start
        while off < end:
            chunk = os.pread(fd, min(CHUNK, size - off), off)
            if chunk and not _is_zero(chunk):
                yield off, chunk
            off += CHUNK
        pos = end


def have_seek_data() -> bool:
    return hasattr(os, "SEEK_DATA") and hasattr(os, "SEEK_HOLE")


def file_digest(path, method: str = "auto") -> str:
    """稀疏文件的内容摘要（十六进制 SHA-256）。

    定义：按 1 MiB 网格，对每个**非全零**的块依次喂入（偏移 8 字节小端、长度 4 字节小端、内容），最后喂入
    b"size" 和文件长度。所以摘要只取决于文件的逻辑内容和长度，与空洞怎么分布无关。
    method："seek"（SEEK_DATA/SEEK_HOLE，快）、"scan"（读完整个文件）、"auto"（能用 seek 就用，出错退回 scan）。
    两种方法结果相同（单元测试覆盖）。
    """
    if method not in ("auto", "seek", "scan"):
        raise SimError("file_digest: 未知的 method %r" % method)
    if method == "seek" and not have_seek_data():
        raise SimError("这个平台没有 SEEK_DATA / SEEK_HOLE")
    fd = os.open(str(path), os.O_RDONLY)
    try:
        size = os.fstat(fd).st_size
        _sync_fd(fd)                                   # 有的文件系统对还没落盘的数据会报成空洞

        def run(chunks) -> str:
            h = hashlib.sha256()
            for off, chunk in chunks:
                h.update(struct.pack("<QI", off, len(chunk)))
                h.update(chunk)
            h.update(b"size" + struct.pack("<Q", size))
            return h.hexdigest()

        if method == "scan" or not have_seek_data():
            return run(_data_chunks_scan(fd, size))
        try:
            return run(_data_chunks_seek(fd, size))
        except OSError:
            if method == "seek":
                raise
            return run(_data_chunks_scan(fd, size))
    finally:
        os.close(fd)


def copy_sparse(src_path, dst_path, length: Optional[int] = None, dst_offset: int = 0,
                create: bool = False) -> int:
    """把 src 的前 length 字节（缺省整个文件）写到 dst 的 dst_offset 处，按 1 MiB 一块，保持稀疏：
    源块全零时，只有目标上原来非零才写。create=True 新建/截断目标并把长度设成 dst_offset + length。
    返回写入范围的字节数。"""
    size = os.path.getsize(str(src_path))
    length = size if length is None else min(length, size)
    if create:
        with open(str(dst_path), "wb"):
            pass
        os.truncate(str(dst_path), dst_offset + length)
    sfd = os.open(str(src_path), os.O_RDONLY)
    dfd = os.open(str(dst_path), os.O_RDWR)
    try:
        off = 0
        while off < length:
            n = min(CHUNK, length - off)
            chunk = os.pread(sfd, n, off)
            if len(chunk) < n:
                chunk += bytes(n - len(chunk))
            if _is_zero(chunk):
                if not create:
                    old = os.pread(dfd, n, dst_offset + off)
                    if old and not _is_zero(old):
                        os.pwrite(dfd, bytes(len(old)), dst_offset + off)
            else:
                os.pwrite(dfd, chunk, dst_offset + off)
            off += n
        _sync_fd(dfd)
    finally:
        os.close(sfd)
        os.close(dfd)
    return length


# ---------------------------------------------------------------------------------------------
# 布局档案
# ---------------------------------------------------------------------------------------------
def _entry_size(entry: dict, what: str) -> int:
    if "size_bytes" in entry:
        return int(entry["size_bytes"])
    if "size_kib" in entry:
        return int(entry["size_kib"]) * 1024
    if "size_mib" in entry and not isinstance(entry["size_mib"], dict):
        return int(entry["size_mib"]) * MIB
    raise SimError("布局档案：%s 没有大小（size_mib / size_kib / size_bytes）" % what)


def load_layout(layout="swan", small: bool = False, super_size=None) -> dict:
    """读布局档案（名字 → provision/layouts/<名字>.json，或者直接给路径）并换算成字节。

    small=True：按档案里的 scale.small 把 Android 逻辑分区除以 logical_divisor（向上取整到 1 MiB）、
    super 改成 super_size_mib。super_size（字节或 "5600M"）再覆盖 super 的大小，用来造“空间很紧”的设备。
    返回一个只含 JSON 类型的 dict：
      name, product, slots, small,
      gpt: [[分区名, 字节数], …]（分槽的已展开成 _a/_b）, slotted: [不带后缀的分槽分区名],
      super: {partition, size, metadata_max_size, metadata_slots, logical_block_size, alignment, virtual_ab,
              groups: [[名, 上限字节]], partitions: [[名, 字节数, 组, 属性]]},
      psl: 档案里的 psl 段原样（另加 partitions[i].size = 字节数）, unconfirmed: [没在真机确认的字段说明]
    """
    p = Path(str(layout))
    if not (p.suffix == ".json" or os.sep in str(layout)):
        p = LAYOUT_DIR / (str(layout) + ".json")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except OSError as e:
        raise SimError("读不到布局档案 %s：%s" % (p, e.strerror or e))
    except ValueError as e:
        raise SimError("布局档案 %s 不是合法的 JSON：%s" % (p, e))
    try:
        return _resolve_layout(raw, small, super_size)
    except (KeyError, TypeError) as e:
        raise SimError("布局档案 %s 缺字段或类型不对：%r" % (p, e))


def _resolve_layout(raw: dict, small: bool, super_size) -> dict:
    slots = list(raw.get("slots") or ["a", "b"])
    if slots != ["a", "b"]:
        raise SimError("布局档案：只支持 slots = [a, b]")
    scale = (raw.get("scale") or {}).get("small") or {}
    divisor = int(scale.get("logical_divisor", 1)) if small else 1
    unconfirmed: List[str] = []
    product = raw["product"]
    if isinstance(product, dict):
        if not product.get("confirmed", False):
            unconfirmed.append("product")
        product = product["value"]
    sup = raw["super"]
    super_name = check_name(sup.get("partition", "super"), "super 分区")
    gpt: List[List] = []
    slotted: List[str] = []
    for e in raw["gpt"]["partitions"]:
        check_name(e.get("name"), "GPT 分区")
        if len(e["name"]) > 34 and e.get("slotted"):
            raise SimError("布局档案：分槽的 GPT 分区名太长：%r" % (e["name"],))
        size = _entry_size(e, "GPT 分区 " + e["name"])
        if e["name"] == super_name:
            if small and "super_size_mib" in scale:
                size = int(scale["super_size_mib"]) * MIB
            if super_size is not None:
                size = parse_size(super_size)
        if not e.get("confirmed", False):
            unconfirmed.append("gpt:" + e["name"])
        if e.get("slotted"):
            slotted.append(e["name"])
            gpt += [[e["name"] + "_" + s, size] for s in slots]
        else:
            gpt.append([e["name"], size])
    names = [n for n, _ in gpt]
    if len(set(names)) != len(names):
        raise SimError("布局档案：GPT 分区重名")
    sizes = dict((n, s) for n, s in gpt)
    if super_name not in sizes:
        raise SimError("布局档案：GPT 里没有 %s" % super_name)
    super_bytes = sizes[super_name]
    groups: List[List] = []
    for g in sup.get("groups", []):
        check_name(g.get("name"), "组")
        mx = g.get("max_size", 0)
        if isinstance(mx, dict):
            mx = super_bytes - int(mx["super_minus_mib"]) * MIB
        else:
            mx = int(mx)
        if not g.get("confirmed", False):
            unconfirmed.append("group:" + g["name"])
        for s in (slots if g.get("slotted") else [None]):
            groups.append([g["name"] + ("_" + s if s else ""), mx])
    parts: List[List] = []
    for e in sup["partitions"]:
        check_name(e.get("name"), "逻辑分区")
        if e.get("group") is not None:
            check_name(e["group"], "组")
        attrs = 0
        for a in e.get("attributes", []):
            attrs |= {"readonly": lp.ATTR_READONLY}.get(a, 0)
        if not e.get("confirmed", False):
            unconfirmed.append("logical:" + e["name"])
        for s in (slots if e.get("slotted") else [None]):
            mib = e["size_mib"]
            if isinstance(mib, dict):
                mib = mib.get(s, 0) if s else 0
            size = int(mib) * MIB
            if divisor > 1 and size:
                size = _round_up(-(-size // divisor), MIB)
            group = e.get("group", lp.DEFAULT_GROUP)
            if e.get("slotted") and group != lp.DEFAULT_GROUP:
                group = group + "_" + s
            parts.append([e["name"] + ("_" + s if s else ""), size, group, attrs])
    if not sup.get("confirmed", False):
        unconfirmed.append("super")
    psl = json.loads(json.dumps(raw.get("psl") or {}))
    for e in psl.get("partitions", []):
        check_name(e.get("name"), "PSL 分区")
        e["size"] = _entry_size(e, "PSL 分区 " + e["name"])
    return {
        "name": raw.get("name", "?"), "product": product, "slots": slots, "small": bool(small),
        "gpt": gpt, "slotted": slotted,
        "super": {
            "partition": super_name, "size": super_bytes,
            "metadata_max_size": int(sup.get("metadata_max_size", 65536)),
            "metadata_slots": int(sup.get("metadata_slots", 3)),
            "logical_block_size": int(sup.get("logical_block_size", 4096)),
            "alignment": int(sup.get("alignment_bytes", lp.DEFAULT_ALIGNMENT)),
            "virtual_ab": bool(sup.get("virtual_ab", True)),
            "groups": groups, "partitions": parts,
        },
        "psl": psl, "unconfirmed": unconfirmed,
    }


# ---------------------------------------------------------------------------------------------
# 假镜像（全部由这里的代码生成）
# ---------------------------------------------------------------------------------------------
def _cpio_newc(entries) -> bytes:
    """最小的 cpio newc 归档：entries = [(名字, 模式, 内容)]；没有时间戳，inode 从 1 递增。"""
    out = bytearray()

    def add(name: bytes, mode: int, data: bytes, ino: int) -> None:
        fields = (ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name) + 1, 0)
        out.extend(b"070701" + b"".join(b"%08X" % f for f in fields))
        out.extend(name + b"\0")
        out.extend(b"\0" * (-len(out) % 4))
        out.extend(data)
        out.extend(b"\0" * (-len(out) % 4))

    for i, (name, mode, data) in enumerate(entries, 1):
        add(name, mode, data, i)
    add(b"TRAILER!!!", 0, b"", 0)
    out.extend(b"\0" * (-len(out) % 512))
    return bytes(out)


def _stock_ramdisk(variant: str = "") -> bytes:
    """假的原厂 ramdisk。variant 非空 = “另一个版本”（多一个文件，镜像的哈希不同）。"""
    entries = [
        (b"init", 0o100755, b"#!/psl-simdev\n# simulated stock first-stage init (generated, no vendor content)\n"),
        (STOCK_MARKER, 0o100644, b"generated by psl simdev\n"),
    ]
    if variant:
        entries.append((b"build-variant", 0o100644, variant.encode() + b"\n"))
    return _cpio_newc(entries)


def _psl_ramdisk_extra() -> bytes:
    return _cpio_newc([
        (b"psl", 0o040755, b""),
        (b"psl/" + PSL_MARKER, 0o100644, b"simulated PSL initramfs marker (generated by psl simdev)\n"),
    ])


def _write_sums(directory: Path, names) -> None:
    lines = ["%s  %s\n" % (C.sha256_file(directory / n), n) for n in names]
    (directory / "SHA256SUMS").write_text("".join(lines))


def make_stock_kit(kit_dir, init_boot_size: int, vbmeta_size: int, extra_hash_images=None,
                   fingerprint: Optional[str] = FAKE_FINGERPRINT, variant: str = "") -> dict:
    """生成假的“原厂恢复包”：init_boot.img（boot 头 v4 + 假 ramdisk + 未签名 hash footer，长度 = 分区大小）、
    vbmeta.img（Algorithm NONE 的顶层 vbmeta，内嵌 init_boot 的 hash 描述符，结构仿照原厂：chain 描述符 +
    dtbo / init_boot / vendor_boot 的 hash 描述符；chain 的“公钥”是生成的假字节）、SHA256SUMS。
    extra_hash_images：{分区名: 文件路径}，给 dtbo、vendor_boot 之类算 hash 描述符（取前 4096 字节）。
    fingerprint：写进 fingerprint.txt 的构建指纹（一行；相当于 OTA 包元数据里的 post-build）；None = 不写这个文件。
    variant：非空时生成“另一个版本”的镜像（init_boot 的 ramdisk 里多一个文件）。
    返回 {文件名: sha256}。"""
    kit = Path(kit_dir)
    kit.mkdir(parents=True, exist_ok=True)
    init_boot = kit / "init_boot.img"
    init_boot.write_bytes(avb.make_boot_image(_stock_ramdisk(variant), os_version=STOCK_OS_VERSION,
                                              os_patch_level=STOCK_PATCH_LEVEL, header_version=4))
    avb.add_hash_footer(init_boot, init_boot_size, "init_boot")
    chains = [avb.ChainDescriptor(name, loc, b"PSLSIM-FAKE-PUBLIC-KEY:" + name.encode())
              for name, loc in (("boot", 3), ("recovery", 1), ("vbmeta_system", 2), ("vbmeta_vendor", 5),
                                ("vbmeta_odm", 6))]
    hashes = [avb.make_hash_descriptor("init_boot", init_boot)]
    for name, path in sorted((extra_hash_images or {}).items()):
        hashes.append(avb.make_hash_descriptor(name, path, image_size=4096))
    hashes.sort(key=lambda d: d.partition_name)
    (kit / "vbmeta.img").write_bytes(avb.make_vbmeta(chains + hashes, pad_to=vbmeta_size))
    names = ["init_boot.img", "vbmeta.img"]
    fp = kit / "fingerprint.txt"
    if fingerprint is not None:
        fp.write_text(fingerprint + "\n", encoding="utf-8")
    elif fp.exists():
        fp.unlink()
    _write_sums(kit, names)
    return dict((n, C.sha256_file(kit / n)) for n in names)


def make_fake_psl_init_boot(kit_dir, out_path) -> Path:
    """用恢复包里的假原厂 init_boot 生成假的 “PSL init_boot”：原厂 ramdisk 后面接一个只含标记文件的 cpio
    （真的 init_boot.psl.img 也是“原厂 ramdisk + PSL initramfs”），头 v4、os_version 与原厂相同、未签名
    hash footer、长度与原厂镜像相同。

    **只是测试替身**：simdev 的启动判定靠那个标记文件认出“这是 PSL”。真正的镜像由 stageA 构建
    （out/local-only/init_boot.psl.img）。"""
    stock = Path(kit_dir) / "init_boot.img"
    header = avb.parse_boot_header(stock)
    ramdisk = avb.boot_ramdisk(stock) + _psl_ramdisk_extra()
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(avb.make_boot_image(ramdisk, os_version=header.os_version_raw, header_version=4))
    avb.add_hash_footer(out, os.path.getsize(str(stock)), "init_boot")
    return out


def make_test_image(path, size: int, label: str) -> Path:
    """写一个 size 字节的稀疏文件，里面只有一个最小的 ext4 超级块（偏移 1024；魔数 0xEF53 在偏移 1080；
    s_log_block_size = 2 即 4 KiB 块；卷标 = label）和一小段标记。

    **只是测试替身，不是能挂载的文件系统**：用来练安装器的“是不是 4 KiB 块的 ext4”超级块检查，以及
    simdev 启动判定里的“psl_root0 有内容”。真正的镜像用 `mkfs.ext4 -b 4096` 生成。"""
    if size < 64 * 1024 or size % 4096:
        raise SimError("make_test_image: 大小要是 4096 的倍数且不小于 64 KiB")
    name = label.encode("utf-8")
    if len(name) > 16:
        raise SimError("make_test_image: 卷标最多 16 字节")
    sb = bytearray(1024)
    blocks = size // 4096
    struct.pack_into("<I", sb, 0, max(16, blocks // 4))         # s_inodes_count
    struct.pack_into("<I", sb, 4, blocks)                        # s_blocks_count_lo
    struct.pack_into("<I", sb, 20, 0)                            # s_first_data_block（4 KiB 块时为 0）
    struct.pack_into("<I", sb, 24, 2)                            # s_log_block_size：1024 << 2 = 4096
    struct.pack_into("<I", sb, 28, 2)                            # s_log_cluster_size
    struct.pack_into("<I", sb, 32, 32768)                        # s_blocks_per_group
    struct.pack_into("<I", sb, 36, 32768)                        # s_clusters_per_group
    struct.pack_into("<I", sb, 40, max(16, blocks // 4))         # s_inodes_per_group
    struct.pack_into("<H", sb, 56, EXT4_MAGIC)                   # s_magic（文件偏移 1080）
    struct.pack_into("<H", sb, 58, 1)                            # s_state：clean
    struct.pack_into("<I", sb, 76, 1)                            # s_rev_level：dynamic
    struct.pack_into("<H", sb, 88, 256)                          # s_inode_size
    sb[104:120] = hashlib.sha256(b"psl-simdev-uuid:" + name).digest()[:16]   # s_uuid（由卷标算出，确定）
    sb[120:120 + len(name)] = name                               # s_volume_name
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "wb") as f:
        f.truncate(size)
        f.seek(1024)
        f.write(bytes(sb))
        f.seek(4096)
        f.write(TEST_IMAGE_MARKER + name + b"\n")
    return p


def fs_superblock(data: bytes) -> Optional[dict]:
    """从分区/镜像开头的字节（至少 2048）认文件系统：ext4 → {"type": "ext4", "block_size", "label"}，
    erofs → {"type": "erofs", "block_size"}，认不出 → None。"""
    if len(data) >= 1024 + 136 and struct.unpack_from("<H", data, 1080)[0] == EXT4_MAGIC:
        log = struct.unpack_from("<I", data, 1048)[0]
        label = data[1144:1160].split(b"\0", 1)[0].decode("utf-8", "replace")
        return {"type": "ext4", "block_size": (1024 << log) if log < 16 else 0, "label": label}
    if len(data) >= 1024 + 16 and struct.unpack_from("<I", data, 1024)[0] == EROFS_MAGIC:
        return {"type": "erofs", "block_size": 1 << data[1024 + 12]}
    return None


# ---------------------------------------------------------------------------------------------
# 故障注入的写法
# ---------------------------------------------------------------------------------------------
def parse_fault(spec) -> dict:
    """故障描述 → 规范的 dict。

    可以直接给 dict：{"when": {"nth_write": 3}, "action": "fail"|"partial", "then_offline": false,
    "once": true, "message": "..."}；when 的键（全部满足才触发）：
      nth_write N    第 N 条写命令（flash / create- / delete- / resize-logical-partition；按 state.json 的
                     counters.writes 计，从 1 开始；`simdev set --reset-counters` 归零）
      nth_command N  第 N 条命令（counters.commands）
      command 名     指定命令（flash、getvar、reboot、fetch、create-logical-partition …）
      partition 名   命令的分区参数（写 init_boot 或 init_boot_a 都行）
    when 为空 = 每条写命令。
    也可以给字符串（环境变量 PSL_SIMDEV_FAULT 用这种，多个故障用分号隔开）：
      "nth-write=3"  "nth=5,offline"  "cmd=flash,part=init_boot,partial,offline"  "cmd=reboot,always"
    action：fail = 命令失败、设备上什么都没变；partial = flash 写了一半再失败，逻辑分区命令只写了第 0 个
    元数据槽再失败。then_offline：之后设备掉线，直到 simdev reconnect。once（默认）：只触发一次。"""
    if isinstance(spec, dict):
        f = {"when": dict(spec.get("when") or {}), "action": spec.get("action", "fail"),
             "then_offline": bool(spec.get("then_offline", False)), "once": bool(spec.get("once", True))}
        if spec.get("message"):
            f["message"] = str(spec["message"])
        if "fired" in spec:
            f["fired"] = spec["fired"]
    else:
        f = {"when": {}, "action": "fail", "then_offline": False, "once": True}
        for tok in str(spec).split(","):
            tok = tok.strip()
            if not tok:
                continue
            key, _, val = tok.partition("=")
            try:
                if key in ("nth-write", "nth_write"):
                    f["when"]["nth_write"] = int(val)
                elif key in ("nth", "nth-command", "nth_command"):
                    f["when"]["nth_command"] = int(val)
                elif key in ("cmd", "command") and val:
                    f["when"]["command"] = val
                elif key in ("part", "partition") and val:
                    f["when"]["partition"] = val
                elif key in ("fail", "partial") and not val:
                    f["action"] = key
                elif key == "offline" and not val:
                    f["then_offline"] = True
                elif key == "always" and not val:
                    f["once"] = False
                elif key in ("msg", "message") and val:
                    f["message"] = val
                else:
                    raise ValueError(tok)
            except ValueError:
                raise SimError("看不懂的故障描述 %r（例子：nth-write=3 / cmd=flash,part=init_boot,partial,offline）"
                               % (spec,))
    if f["action"] not in ("fail", "partial"):
        raise SimError("故障的 action 只能是 fail 或 partial：%r" % (f["action"],))
    unknown = set(f["when"]) - {"nth_write", "nth_command", "command", "partition"}
    if unknown:
        raise SimError("故障的 when 里有不认识的键：%s" % ", ".join(sorted(unknown)))
    for k in ("nth_write", "nth_command"):
        if k in f["when"] and (not isinstance(f["when"][k], int) or f["when"][k] < 1):
            raise SimError("故障的 %s 要是从 1 开始的整数" % k)
    return f


def parse_faults(text) -> List[dict]:
    """PSL_SIMDEV_FAULT 的值：JSON（一个对象或数组），或者用分号隔开的简写。"""
    text = (text or "").strip()
    if not text:
        return []
    if text[0] in "[{":
        try:
            obj = json.loads(text)
        except ValueError as e:
            raise SimError("PSL_SIMDEV_FAULT 不是合法的 JSON：%s" % e)
        return [parse_fault(x) for x in (obj if isinstance(obj, list) else [obj])]
    return [parse_fault(x) for x in text.split(";") if x.strip()]


# ---------------------------------------------------------------------------------------------
# 模拟设备
# ---------------------------------------------------------------------------------------------
def default_dir(name: str = "default") -> Path:
    if not name or any(c in name for c in "/\\") or name.startswith("."):
        raise SimError("模拟设备的名字不能含路径分隔符：%r" % (name,))
    return DEFAULT_ROOT / name


class _Lock:
    """目录级的互斥（flock）：假 fastboot 的每次调用、simdev 的每次修改都在锁里完成。"""

    def __init__(self, directory: Path):
        self.path = Path(directory) / ".lock"
        self.fd = None

    def __enter__(self):
        if fcntl is not None:
            self.fd = os.open(str(self.path), os.O_CREAT | os.O_RDWR, 0o644)
            fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None
        return False


class SimDevice:
    """一个模拟设备目录。state / gpt 在构造时读入；改 state 后调 save()。"""

    def __init__(self, path):
        self.path = Path(path)
        state = C.load_json(self.path / "state.json")
        gpt = C.load_json(self.path / "gpt.json")
        if not isinstance(state, dict) or not isinstance(gpt, dict) or state.get("serial") != SERIAL:
            raise SimError("%s 不是模拟设备目录（没有有效的 state.json / gpt.json）。先运行 psl simdev create"
                           % self.path)
        self.state: dict = state
        self.gpt: Dict[str, int] = dict(gpt.get("partitions") or {})
        self.slotted: List[str] = list(gpt.get("slotted") or [])
        self.super_name: str = gpt.get("super", "super")
        for name in list(self.gpt) + self.slotted + [self.super_name]:
            check_name(name, "%s 的 gpt.json 里的分区" % self.path)

    # ---- 路径
    @property
    def parts_dir(self) -> Path:
        return self.path / "parts"

    @property
    def super_path(self) -> Path:
        return self.part_path(self.super_name)

    @property
    def kit_dir(self) -> Path:
        return self.path / "stock-kit"

    @property
    def host_state_dir(self) -> Path:
        return self.path / "host-state"

    @property
    def log_path(self) -> Path:
        return self.path / "command.log"

    def part_path(self, name: str) -> Path:
        """GPT 分区的文件。名字要在 gpt.json 里而且合法；文件必须就在 parts/ 里，不能是符号链接
        （假 fastboot 只碰模拟设备目录里的东西）。"""
        if name not in self.gpt:
            raise SimError("没有 GPT 分区 %s" % name)
        check_name(name, "GPT 分区")
        p = self.parts_dir / (name + ".img")
        if p.is_symlink() or self.parts_dir.is_symlink():
            raise SimError("分区文件 %s 是符号链接，拒绝使用" % p)
        if os.path.dirname(os.path.realpath(str(p))) != os.path.realpath(str(self.parts_dir)):
            raise SimError("分区文件 %s 不在模拟设备目录里，拒绝使用" % p)
        return p

    def lock(self) -> _Lock:
        return _Lock(self.path)

    def save(self) -> None:
        _save_json_atomic(self.path / "state.json", self.state)

    def layout(self) -> dict:
        return C.load_json(self.path / "layout.json", {}) or {}

    def fastboot_env(self, base=None) -> dict:
        """运行假 fastboot 要用的环境变量（在 base 或 os.environ 的基础上加 PSL_SIMDEV）。"""
        env = dict(os.environ if base is None else base)
        env["PSL_SIMDEV"] = str(self.path)
        return env

    # ---- 状态
    @property
    def slot(self) -> str:
        return self.state.get("current-slot", "a")

    @property
    def slot_index(self) -> int:
        return 1 if self.slot == "b" else 0

    def metadata(self, slot: Optional[int] = None) -> lp.Metadata:
        return lp.read_metadata(str(self.super_path), self.slot_index if slot is None else slot)

    def snapshot_table(self, slot: Optional[int] = None, sort: bool = False):
        """当前槽（或指定元数据槽）的 LP 分区表：lp.Metadata.table() 的结果
        [(名字, 属性, 组, 字节数, ((扇区数, 类型, 起始扇区, 块设备), …)), …]。"""
        return self.metadata(slot).table(sort=sort)

    def read_logical(self, name: str, length: int = 4096, slot: Optional[int] = None) -> bytes:
        """逻辑分区开头的 length 字节（不超过第一个 extent）；分区不存在或大小为 0 → b""。"""
        md = self.metadata(slot)
        if md.find(name) is None:
            return b""
        ranges = md.byte_ranges(name)
        if not ranges:
            return b""
        off, size = ranges[0]
        with open(self.super_path, "rb") as f:
            f.seek(off)
            return f.read(min(length, size))

    def part_digests(self, method: str = "auto") -> Dict[str, str]:
        out = {}
        for p in sorted(self.parts_dir.glob("*.img")):
            out[p.name[:-4]] = file_digest(p, method)
        return out

    def digest(self, method: str = "auto", include_state: bool = False) -> str:
        """整台设备的内容摘要：parts/ 下每个 *.img（名字、长度、file_digest）加上 gpt.json 的原始字节。
        不含 command.log、state.json。include_state=True 时再加上 state 里“属于设备”的字段
        （unlocked、current-slot、各槽标志、snapshot-update-status、product；不含 mode、计数、故障配置）。"""
        h = hashlib.sha256()
        for p in sorted(self.parts_dir.glob("*.img")):
            h.update(("%s\t%d\t%s\n" % (p.name, p.stat().st_size, file_digest(p, method))).encode())
        h.update(b"gpt.json\t" + hashlib.sha256((self.path / "gpt.json").read_bytes()).hexdigest().encode() + b"\n")
        if include_state:
            keep = dict((k, self.state.get(k)) for k in
                        ("serial", "product", "unlocked", "current-slot", "slots", "snapshot-update-status"))
            h.update(b"state\t" + json.dumps(keep, sort_keys=True).encode() + b"\n")
        return h.hexdigest()

    def untouched(self) -> Dict[str, bool]:
        """每个带标记的分区（GPT 分区和当前槽表里的 Android 逻辑分区）开头的标记是否还在。
        不含 init_boot / vbmeta / super（它们放的是真结构，用 digest 比）和 psl_* 分区。"""
        out = {}
        for name in self.gpt:
            if name in NO_MARKER or _base(name) in REAL_IMAGE_BASES:
                continue
            want = PART_MARKER + name.encode() + b"\n"
            with open(self.part_path(name), "rb") as f:
                out[name] = f.read(len(want)) == want
        layout_parts = dict((e[0], e[1]) for e in (self.layout().get("super") or {}).get("partitions", []))
        for name, size in layout_parts.items():
            if not size:
                continue
            want = LOGICAL_MARKER + name.encode() + b"\n"
            out[name] = self.read_logical(name, len(want)) == want
        return out

    def read_log(self) -> List[dict]:
        try:
            text = self.log_path.read_text(encoding="utf-8")
        except OSError:
            return []
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def clear_log(self) -> None:
        with self.lock():
            with open(self.log_path, "w"):
                pass

    def info(self) -> dict:
        st = self.state
        out = {
            "dir": str(self.path), "serial": st.get("serial"), "product": st.get("product"),
            "layout": st.get("layout"), "small": st.get("small"),
            "mode": st.get("mode"), "offline": bool(st.get("offline")), "unlocked": bool(st.get("unlocked")),
            "current-slot": self.slot, "slots": st.get("slots"),
            "snapshot-update-status": st.get("snapshot-update-status"), "battery-soc": st.get("battery-soc"),
            "fetch": st.get("fetch"), "flash-resizes-logical": st.get("flash-resizes-logical"),
            "zero-on-delete": st.get("zero-on-delete"), "io-min": st.get("io-min", 0),
            "reboot-delay": st.get("reboot-delay", 0), "system-fingerprint": st.get("system-fingerprint"),
            "faults": st.get("faults"), "fired": st.get("fired"), "counters": st.get("counters"),
            "last-boot": st.get("last-boot"),
            "gpt": dict(self.gpt),
            "kit": str(self.kit_dir), "kit-vbmeta-digest": self.kit_vbmeta_digest(),
            "host-state": str(self.host_state_dir),
            "fake-fastboot": str(FAKE_FASTBOOT), "env": {"PSL_SIMDEV": str(self.path)},
        }
        try:
            md = self.metadata()
            out["logical"] = [{"name": n, "attributes": a, "group": g, "size": s, "extents": len(e)}
                              for n, a, g, s, e in md.table()]
            out["super-free"] = md.free_bytes()
            out["metadata-slots"] = lp.metadata_slot_digests(str(self.super_path))
        except lp.LpError as e:
            out["logical-error"] = str(e)
        return out

    def kit_vbmeta_digest(self) -> Optional[str]:
        """自带的假恢复包的顶层 vbmeta 摘要：模拟“设备锁定且正常启动时 Android 报告的 ro.boot.vbmeta.digest”，
        fetch 不可用时安装器要用它（--vbmeta-digest）。恢复包不在了 → None。"""
        try:
            return avb.vbmeta_digest([(self.kit_dir / "vbmeta.img").read_bytes()])
        except (OSError, avb.AvbError):
            return None

    # ---- 启动判定
    def boot_verdict(self) -> dict:
        """按 DESIGN §3 的规则判断“现在重启进系统会怎样”，不执行任何代码、不改任何东西。
        返回 {"mode": android|psl|brick, "reason": 说明, "init_boot": stock|psl|unknown|invalid,
              "hash_ok": bool, "vbmeta_trusted": bool, "root": None 或文件系统信息}。"""
        st = self.state
        slot = self.slot
        unlocked = bool(st.get("unlocked"))
        init_boot = self.part_path("init_boot_" + slot)
        vbmeta_path = self.part_path("vbmeta_" + slot)
        v = {"mode": "brick", "slot": slot, "unlocked": unlocked, "init_boot": "invalid", "hash_ok": False,
             "vbmeta_trusted": False, "root": None}
        trusted = (st.get("trusted") or {}).get("vbmeta-sha256")
        v["vbmeta_trusted"] = bool(trusted) and C.sha256_file(vbmeta_path) == trusted
        vb = None
        try:
            vb = avb.parse_vbmeta(vbmeta_path.read_bytes())
            desc = avb.find_hash_descriptor(vb, "init_boot")
            v["hash_ok"] = bool(desc) and avb.verify_hash_descriptor(desc, init_boot)
        except avb.AvbError as e:
            v["vbmeta_error"] = str(e)
        try:
            ramdisk = avb.boot_ramdisk(init_boot)
            if PSL_MARKER in ramdisk:
                v["init_boot"] = "psl"
            elif STOCK_MARKER in ramdisk:
                v["init_boot"] = "stock"
            else:
                v["init_boot"] = "unknown"
        except avb.AvbError as e:
            v["init_boot_error"] = str(e)
        if (st.get("slots") or {}).get(slot, {}).get("unbootable"):
            v["reason"] = "当前槽 %s 被标成 unbootable" % slot
            return v
        if not unlocked:
            if not v["vbmeta_trusted"]:
                v["reason"] = "锁定状态：顶层 vbmeta 被改过（真机上签名校验不过），拒绝启动"
                return v
            if vb is not None and vb.flags != 0:
                v["reason"] = "锁定状态：vbmeta 的 flags 非零，拒绝启动"
                return v
            if not v["hash_ok"]:
                v["reason"] = "锁定状态：init_boot 与 vbmeta 里的 hash 描述符不符，拒绝启动"
                return v
            v["mode"] = "android"
            v["reason"] = "锁定状态，验证通过：启动 Android"
            return v
        if v["init_boot"] == "invalid":
            v["reason"] = "init_boot 不是合法的 boot 镜像：启动不了"
            return v
        if v["init_boot"] == "unknown":
            v["reason"] = "认不出的 init_boot（模拟器只认识自己生成的假原厂 / 假 PSL ramdisk）：按启动不了处理"
            return v
        if v["init_boot"] == "stock":
            v["mode"] = "android"
            v["reason"] = "已解锁，原厂 init_boot：启动 Android"
            return v
        # PSL init_boot
        v["mode"] = "android"
        if st.get("snapshot-update-status", "none") != "none":
            v["reason"] = "PSL init_boot，但 Virtual A/B 更新没有合并完：PSL 回退到 Android"
            return v
        try:
            md = self.metadata()
        except lp.LpError as e:
            v["reason"] = "PSL init_boot，但读不了 super 元数据（%s）：PSL 回退到 Android" % e
            return v
        p = md.find("psl_root0")
        if p is None or p.size == 0:
            v["reason"] = "PSL init_boot，但没有 psl_root0：PSL 回退到 Android"
            return v
        fs = fs_superblock(self.read_logical("psl_root0", 4096))
        if fs is None:
            v["reason"] = "PSL init_boot，psl_root0 存在但里面没有认得出的文件系统：PSL 回退到 Android"
            return v
        v["root"] = fs
        v["mode"] = "psl"
        v["reason"] = "已解锁，PSL init_boot，psl_root0 里有 %s：启动 PSL" % fs["type"]
        return v

    def boot(self) -> dict:
        """启动判定，并把结果写回 state.json 的 mode（设备掉线时不改，直接抛 SimError）。"""
        with self.lock():
            self.state = C.load_json(self.path / "state.json") or self.state
            if self.state.get("offline"):
                raise SimError("模拟设备处于掉线状态：先 psl simdev reconnect")
            v = self.boot_verdict()
            self.state["mode"] = v["mode"]
            self.state["last-boot"] = v
            self.save()
        return v

    def reconnect(self, mode: Optional[str] = None) -> dict:
        """清除“掉线”状态（相当于重新插上线）。mode 给了就同时改模式（例如用户手动按键进了 bootloader）。"""
        return self.set(offline=False, **({"mode": mode} if mode else {}))

    def set(self, **kw) -> dict:
        """修改模拟设备的状态。关键字参数（都可选）：
        unlocked: bool；mode: MODES 之一；offline: bool；fetch: "all" | "vendor_boot" | "none"；
        snapshot_status: "none" | "snapshotted" | "merging"；battery_soc: 0–100 或 None（读不到）；
        io_min: 0 或 512 的倍数（见模块说明）；reboot_delay: 秒；system_fingerprint: 字符串或 None（读不到）；
        current_slot: "a" | "b"；slot_successful / slot_unbootable: {"a": bool, …}；
        flash_resizes_logical: bool；zero_on_delete: bool；
        faults: [故障, …]（整个替换；元素见 parse_fault）；add_faults: [故障, …]（追加）；clear_faults: bool；
        reset_counters: bool（命令计数归零，并清空 fired 记录）。
        返回修改后的 state。"""
        with self.lock():
            st = C.load_json(self.path / "state.json") or self.state
            for key, val in kw.items():
                if key == "unlocked":
                    st["unlocked"] = bool(val)
                elif key == "mode":
                    if val not in MODES:
                        raise SimError("mode 只能是 %s" % " / ".join(MODES))
                    st["mode"] = val
                    st.pop("transit", None)
                elif key == "io_min":
                    if not isinstance(val, int) or val < 0 or val % 512:
                        raise SimError("io-min 要是 0 或 512 的倍数")
                    st["io-min"] = val
                elif key == "reboot_delay":
                    if not isinstance(val, (int, float)) or val < 0 or val > 600:
                        raise SimError("reboot-delay 要是 0–600 秒")
                    st["reboot-delay"] = float(val)
                elif key == "system_fingerprint":
                    st["system-fingerprint"] = None if val is None else str(val)
                elif key == "offline":
                    st["offline"] = bool(val)
                elif key == "fetch":
                    if val not in FETCH_MODES:
                        raise SimError("fetch 只能是 %s" % " / ".join(FETCH_MODES))
                    st["fetch"] = val
                elif key == "snapshot_status":
                    if val not in SNAPSHOT_STATES:
                        raise SimError("snapshot-update-status 只能是 %s" % " / ".join(SNAPSHOT_STATES))
                    st["snapshot-update-status"] = val
                elif key == "battery_soc":
                    if val is not None and not (isinstance(val, int) and 0 <= val <= 100):
                        raise SimError("battery-soc 要是 0–100 的整数，或 None（读不到）")
                    st["battery-soc"] = val
                elif key == "current_slot":
                    if val not in ("a", "b"):
                        raise SimError("current-slot 只能是 a 或 b")
                    st["current-slot"] = val
                elif key in ("slot_successful", "slot_unbootable"):
                    field = key.split("_", 1)[1]
                    for s, flag in dict(val).items():
                        if s not in ("a", "b"):
                            raise SimError("槽只能是 a 或 b")
                        st.setdefault("slots", {}).setdefault(s, {})[field] = bool(flag)
                elif key == "flash_resizes_logical":
                    st["flash-resizes-logical"] = bool(val)
                elif key == "zero_on_delete":
                    st["zero-on-delete"] = bool(val)
                elif key == "faults":
                    st["faults"] = [parse_fault(f) for f in (val or [])]
                elif key == "add_faults":
                    st["faults"] = list(st.get("faults") or []) + [parse_fault(f) for f in (val or [])]
                elif key == "clear_faults":
                    if val:
                        st["faults"] = []
                elif key == "reset_counters":
                    if val:
                        st["counters"] = {"commands": 0, "writes": 0,
                                          "logged": (st.get("counters") or {}).get("logged", 0)}
                        st["fired"] = []
                else:
                    raise SimError("simdev set：不认识的参数 %s" % key)
            self.state = st
            self.save()
        return st

    def simulate_ota(self, merged: bool = True, new_build: bool = True) -> dict:
        """模拟一次 Virtual A/B OTA 对设备的影响（只有结构，按 liblp UpdateMetadataForInPlaceSnapshot 的公开实现）：

        - 目标槽 = 当前槽的另一个。分区表：以当前槽的表为准，名字带目标槽后缀的分区和组去掉；带当前槽后缀的
          改名成目标槽后缀；其余的（例如不带后缀的 psl_*）原样留下。**留下来的每个分区都加上 UPDATED 属性**。
          结果只写进目标槽的那一个元数据槽，当前槽的表不动——所以两个槽的表从此不一样。
        - new_build=True：目标槽的 init_boot / vbmeta 换成“另一个版本”的假镜像（和恢复包不同），
          system-fingerprint 也变。
        - current-slot 改成目标槽并标成 successful；snapshot-update-status：merged=True → none，否则 snapshotted。

        没有模拟的：COW 分区、快照的合并、super 空间不够时的行为。返回修改后的 state。"""
        with self.lock():
            st = C.load_json(self.path / "state.json") or self.state
            self.state = st
            src = st.get("current-slot", "a")
            dst = "b" if src == "a" else "a"
            new = self.metadata(0 if src == "a" else 1).copy()
            sfx_src, sfx_dst = "_" + src, "_" + dst
            dropped = set(g.name for g in new.groups if g.name.endswith(sfx_dst))
            new.groups = [g for g in new.groups if g.name not in dropped]
            new.partitions = [p for p in new.partitions
                              if not p.name.endswith(sfx_dst) and p.group_name not in dropped]
            for g in new.groups:
                if g.name.endswith(sfx_src):
                    g.name = g.name[:-2] + sfx_dst
            for p in new.partitions:
                if p.name.endswith(sfx_src):
                    p.name = p.name[:-2] + sfx_dst
                if p.group_name.endswith(sfx_src):
                    p.group_name = p.group_name[:-2] + sfx_dst
                p.attributes |= lp.ATTR_UPDATED
            new.validate()
            lp.write_metadata(str(self.super_path), new, [0 if dst == "a" else 1])
            if new_build:
                tmp = self.path / "tmp" / "ota-kit"
                extra = self.path / "tmp" / "ota-extra.bin"
                tmp.mkdir(parents=True, exist_ok=True)
                extra.write_bytes(b"PSLSIM-OTA-BUILD\n" * 256)
                make_stock_kit(tmp, self.gpt["init_boot_" + dst], self.gpt["vbmeta_" + dst], {"dtbo": extra},
                               fingerprint=None, variant="ota")
                for base in REAL_IMAGE_BASES:
                    copy_sparse(tmp / (base + ".img"), self.part_path("%s_%s" % (base, dst)))
                shutil.rmtree(tmp, ignore_errors=True)
                extra.unlink()
                if st.get("system-fingerprint"):
                    st["system-fingerprint"] = str(st["system-fingerprint"]) + ".ota"
            st["current-slot"] = dst
            st.setdefault("slots", {}).setdefault(dst, {}).update({"successful": True, "unbootable": False})
            st["snapshot-update-status"] = "none" if merged else "snapshotted"
            self.save()
        return st


def _base(name: str) -> str:
    return name[:-2] if name.endswith(("_a", "_b")) else name


def _looks_like_simdev(path: Path) -> bool:
    st = C.load_json(path / "state.json")
    return isinstance(st, dict) and st.get("serial") == SERIAL


def create(path, layout="swan", *, small: bool = False, super_size=None, unlocked: bool = False,
           mode: str = "bootloader", fetch: str = DEFAULT_FETCH, battery_soc: Optional[int] = 80,
           force: bool = False) -> SimDevice:
    """在 path 新建模拟设备（见模块说明的目录结构）。

    layout：布局名或 JSON 路径；small / super_size 见 load_layout。
    unlocked 默认 False（和出厂的真机一样是锁定的）；mode 默认 bootloader；fetch 默认 "user-build"
    （和量产的真机一样读不回分区；见模块说明）。
    path 已存在时：是模拟设备目录且 force=True 才覆盖（只删自己建的那几个文件/目录），否则抛 SimError。
    结果是确定的：同样的参数创建两次，digest() 相同。"""
    path = Path(path)
    lay = load_layout(layout, small=small, super_size=super_size)
    if mode not in MODES:
        raise SimError("mode 只能是 %s" % " / ".join(MODES))
    if fetch not in FETCH_MODES:
        raise SimError("fetch 只能是 %s" % " / ".join(FETCH_MODES))
    if path.exists() and any(path.iterdir()):
        if not _looks_like_simdev(path):
            raise SimError("%s 已存在而且不是模拟设备目录，不动它" % path)
        if not force:
            raise SimError("模拟设备 %s 已存在（加 --force 重建）" % path)
        for sub in ("parts", "stock-kit", "host-state", "tmp"):
            shutil.rmtree(path / sub, ignore_errors=True)
        for name in ("state.json", "gpt.json", "layout.json", "command.log", ".lock"):
            try:
                (path / name).unlink()
            except OSError:
                pass
    parts = path / "parts"
    parts.mkdir(parents=True, exist_ok=True)
    (path / "host-state").mkdir(exist_ok=True)
    sizes = dict((n, s) for n, s in lay["gpt"])
    sup = lay["super"]

    # 1. 普通 GPT 分区：稀疏文件 + 开头的标记
    for name, size in lay["gpt"]:
        if name == sup["partition"] or _base(name) in REAL_IMAGE_BASES:
            continue
        check_name(name, "GPT 分区")                    # load_layout 已经查过；这里是写文件前的最后一道
        with open(parts / (name + ".img"), "wb") as f:
            f.truncate(size)
            f.write(PART_MARKER + name.encode() + b"\n")

    # 2. 假的原厂恢复包，以及两个槽的 init_boot / vbmeta（内容与恢复包相同）
    for base in REAL_IMAGE_BASES:
        if base + "_a" not in sizes or base + "_b" not in sizes:
            raise SimError("布局档案：GPT 里要有分槽的 %s" % base)
    extra = dict((b, parts / (b + "_a.img")) for b in ("dtbo", "vendor_boot") if b + "_a" in sizes)
    trusted = make_stock_kit(path / "stock-kit", sizes["init_boot_a"], sizes["vbmeta_a"], extra)
    for base in REAL_IMAGE_BASES:
        for s in lay["slots"]:
            copy_sparse(path / "stock-kit" / (base + ".img"), parts / ("%s_%s.img" % (base, s)), create=True)
            if os.path.getsize(str(parts / ("%s_%s.img" % (base, s)))) != sizes["%s_%s" % (base, s)]:
                raise SimError("内部错误：%s 镜像大小与分区不符" % base)

    # 3. super：真正的 liblp 元数据 + 每个 Android 逻辑分区开头的标记
    try:
        md = lp.new_metadata(sup["size"], metadata_max_size=sup["metadata_max_size"],
                             metadata_slots=sup["metadata_slots"], logical_block_size=sup["logical_block_size"],
                             alignment=sup["alignment"], virtual_ab=sup["virtual_ab"],
                             groups=[tuple(g) for g in sup["groups"]], super_name=sup["partition"])
        for name, size, group, attrs in sup["partitions"]:
            md.add_partition(name, size, group, attrs)
        super_path = parts / (sup["partition"] + ".img")
        lp.write_image(str(super_path), md)
    except lp.LpError as e:
        raise SimError("按布局生成 super 失败（super 太小？）：%s" % e)
    with open(super_path, "r+b") as f:
        for name, size, _group, _attrs in sup["partitions"]:
            if size:
                f.seek(md.byte_ranges(name)[0][0])
                f.write(LOGICAL_MARKER + name.encode() + b"\n")
        f.flush()
        _sync_fd(f.fileno())

    _save_json_atomic(path / "gpt.json", {"schema": SCHEMA, "layout": lay["name"], "super": sup["partition"],
                                          "slotted": lay["slotted"],
                                          "partitions": dict((n, s) for n, s in lay["gpt"])}, sort_keys=False)
    _save_json_atomic(path / "layout.json", lay)
    state = {
        "schema": SCHEMA, "serial": SERIAL, "product": lay["product"], "layout": lay["name"], "small": bool(small),
        "unlocked": bool(unlocked), "mode": mode, "offline": False,
        "current-slot": "a",
        "slots": {"a": {"successful": True, "unbootable": False}, "b": {"successful": False, "unbootable": False}},
        "snapshot-update-status": "none", "battery-soc": battery_soc,
        "fetch": fetch, "flash-resizes-logical": True, "zero-on-delete": True,
        "io-min": 0, "reboot-delay": 0, "system-fingerprint": FAKE_FINGERPRINT,
        "faults": [], "fired": [], "counters": {"commands": 0, "writes": 0},
        "trusted": {"vbmeta-sha256": trusted["vbmeta.img"], "init_boot-sha256": trusted["init_boot.img"]},
    }
    _save_json_atomic(path / "state.json", state)
    with open(path / "command.log", "w"):
        pass
    return SimDevice(path)


def load(path) -> SimDevice:
    return SimDevice(path)


# 模块级的便捷函数（参数是目录）
def info(path) -> dict:
    return load(path).info()


def boot(path) -> dict:
    return load(path).boot()


def reconnect(path, mode: Optional[str] = None) -> dict:
    return load(path).reconnect(mode)


def set_state(path, **kw) -> dict:
    return load(path).set(**kw)


def digest(path, method: str = "auto", include_state: bool = False) -> str:
    return load(path).digest(method, include_state)


def snapshot_table(path, slot: Optional[int] = None, sort: bool = False):
    return load(path).snapshot_table(slot, sort)


def read_log(path) -> List[dict]:
    return load(path).read_log()


# ---------------------------------------------------------------------------------------------
# 假 fastboot
# ---------------------------------------------------------------------------------------------
class _CmdFail(Exception):
    """一条命令失败。text 是括号里的内容（remote=True 时显示成 remote: '…'）；client=True 是客户端自己的错误。"""

    def __init__(self, text: str, remote: bool = True, client: bool = False, result: str = "fail",
                 wrote: bool = False):
        super().__init__(text)
        self.text, self.remote, self.client, self.result, self.wrote = text, remote, client, result, wrote


class _NoDevice(Exception):
    pass


class _Fastboot:
    T = "0.001s"                                       # 固定的假耗时，输出是确定的

    def __init__(self, dev: SimDevice, argv: List[str], env: dict, stdout, stderr):
        self.dev, self.argv, self.env = dev, list(argv), env
        self.out, self.err = stdout, stderr
        self.st = dev.state
        self.slot_override: Optional[str] = None
        self.serial: Optional[str] = env.get("ANDROID_SERIAL") or None
        self.env_faults = parse_faults(env.get("PSL_SIMDEV_FAULT"))
        self.list_long = False
        self.talked = False
        self.block_seconds = 0.0                        # 命令返回前客户端还要等多久（reboot-delay）

    # ---- 输出
    def e(self, text: str) -> None:
        self.err.write(text)

    def act(self, text: str) -> None:
        self.e("%-50s " % text)

    def okay(self) -> None:
        self.e("OKAY [  %s]\n" % self.T)

    def finished(self) -> None:
        self.e("Finished. Total time: %s\n" % self.T)

    # ---- 日志和计数
    def log(self, cmd: List[str], mode, kind: str, result: str, wrote: bool, **extra) -> None:
        cnt = self.st.setdefault("counters", {"commands": 0, "writes": 0})
        entry = {"seq": cnt.get("logged", 0) + 1, "argv": self.argv, "cmd": cmd, "mode": mode, "kind": kind,
                 "result": result, "wrote": bool(wrote)}
        cnt["logged"] = entry["seq"]
        for k, v in extra.items():
            if v is not None:
                entry[k] = v
        with open(self.dev.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")

    # ---- 设备信息
    @property
    def mode(self) -> str:
        return self.st.get("mode", "off")

    @property
    def userspace(self) -> bool:
        return self.mode == "fastbootd"

    @property
    def locked(self) -> bool:
        return not self.st.get("unlocked")

    def connected(self) -> bool:
        return not self.st.get("offline") and not self.st.get("transit") and self.mode in FASTBOOT_MODES

    def md(self) -> Optional[lp.Metadata]:
        try:
            return self.dev.metadata()
        except (lp.LpError, OSError):
            return None

    def logical_names(self) -> List[str]:
        if not self.userspace:
            return []
        md = self.md()
        return [p.name for p in md.partitions] if md else []

    def exists(self, name: str) -> bool:
        return name in self.dev.gpt or name in self.logical_names()

    def has_slot(self, base: str) -> bool:
        return self.exists(base + "_a") or self.exists(base + "_b")

    def resolve(self, name: str) -> str:
        """真 fastboot 客户端的做法：问 has-slot，分槽的就接上当前槽（或 --slot 指定的槽）。"""
        if self.has_slot(name) and not self.exists(name):
            return "%s_%s" % (name, self.slot_override or self.dev.slot)
        return name

    def fetch_supported(self) -> bool:
        f = self.st.get("fetch", "none")                # "user-build" / "none"：两种模式都不行
        return f == "all" or (f == "vendor_boot" and self.userspace)

    def variables(self) -> List[Tuple[str, str]]:
        st, dev, us = self.st, self.dev, self.userspace
        out: List[Tuple[str, str]] = []
        add = lambda k, v: out.append((k, v))          # noqa: E731
        yn = lambda b: "yes" if b else "no"            # noqa: E731
        add("product", str(st.get("product")))
        add("serialno", SERIAL)
        add("secure", "yes")
        add("unlocked", yn(st.get("unlocked")))
        add("is-userspace", yn(us))
        add("slot-count", "2")
        add("current-slot", dev.slot)
        for s in ("a", "b"):
            flags = (st.get("slots") or {}).get(s, {})
            add("slot-successful:" + s, yn(flags.get("successful")))
            add("slot-unbootable:" + s, yn(flags.get("unbootable")))
        add("snapshot-update-status", st.get("snapshot-update-status", "none"))
        soc = st.get("battery-soc")
        if soc is not None:
            add("battery-soc-ok", yn(soc >= 15))
            add("battery-voltage", str(3400 + int(soc) * 8))
        add("max-download-size", ("0x%X" % FASTBOOTD_MAX_DOWNLOAD) if us else str(ABL_MAX_DOWNLOAD))
        if self.fetch_supported():
            add("max-fetch-size", "0x%X" % MAX_FETCH)
        if us:
            add("super-partition-name", dev.super_name)
            if st.get("system-fingerprint"):
                add("system-fingerprint", str(st["system-fingerprint"]))
                add("vendor-fingerprint", str(st["system-fingerprint"]))
        size_fmt = "0x%X" if us else " 0x%X"           # ABL 的 partition-size 值前面多一个空格
        for base in dev.slotted:
            add("has-slot:" + base, "yes")
        for name, size in dev.gpt.items():
            if _base(name) not in dev.slotted or not name.endswith(("_a", "_b")):
                add("has-slot:" + name, "no")
            add("partition-size:" + name, size_fmt % size)
            add("partition-type:" + name, "raw")
            if us:
                add("is-logical:" + name, "no")
        if us:
            md = self.md()
            seen = set()
            for p in (md.partitions if md else []):
                base = _base(p.name)
                if p.name.endswith(("_a", "_b")):
                    if base not in seen and base not in dev.slotted:
                        seen.add(base)
                        add("has-slot:" + base, "yes")
                else:
                    add("has-slot:" + p.name, "no")
                add("partition-size:" + p.name, "0x%X" % p.size)
                add("partition-type:" + p.name, "raw")
                add("is-logical:" + p.name, "yes")
        return out

    # ---- 故障
    def check_fault(self, cmd: str, parts: List[str], is_write: bool) -> Optional[dict]:
        cnt = self.st["counters"]
        fired = self.st.setdefault("fired", [])

        def matches(f: dict) -> bool:
            w = f.get("when") or {}
            if not w and not is_write:
                return False
            if "nth_write" in w and not (is_write and cnt["writes"] == w["nth_write"]):
                return False
            if "nth_command" in w and cnt["commands"] != w["nth_command"]:
                return False
            if "command" in w and w["command"] != cmd:
                return False
            if "partition" in w and w["partition"] not in parts:
                return False
            return True

        hit = None
        for i, f in enumerate(self.st.get("faults") or []):
            if f.get("once", True) and f.get("fired"):
                continue
            if matches(f):
                f["fired"] = cnt["commands"]
                hit = (i, f)
                break
        if hit is None:
            for f in self.env_faults:
                key = "env:" + json.dumps(f, sort_keys=True)
                if f.get("once", True) and any(r.get("fault") == key for r in fired):
                    continue
                if matches(f):
                    hit = (key, f)
                    break
        if hit is None:
            return None
        fired.append({"fault": hit[0], "command": cnt["commands"], "write": cnt["writes"] if is_write else None,
                      "cmd": [cmd] + parts[:1], "action": hit[1].get("action", "fail"),
                      "then_offline": bool(hit[1].get("then_offline"))})
        return hit[1]

    def fault_fail(self, fault: dict, wrote: bool = False) -> _CmdFail:
        if fault.get("then_offline"):
            self.st["offline"] = True
        if fault.get("message"):
            return _CmdFail(fault["message"], wrote=wrote)
        if fault.get("then_offline"):
            return _CmdFail("Status read failed (No such device)", remote=False, wrote=wrote)
        return _CmdFail("simulated failure (psl-simdev fault injection)", wrote=wrote)

    # ---- 命令
    def cmd_getvar(self, name: str) -> None:
        if name == "all":
            for k, v in self.variables():
                self.e("(bootloader) %s:%s\n" % (k, v))
            self.e("all: \n")
            return
        table = dict(self.variables())
        if name in table:
            self.e("%s: %s\n" % (name, table[name]))
            return
        if name.startswith("has-slot:"):
            self.e("%s: no\n" % name)
            return
        self.act("getvar:" + name)
        if not self.userspace:
            raise _CmdFail("GetVar Variable Not found")
        # 文字同 AOSP fastboot/device/variables.cpp
        if name == "max-fetch-size" and self.st.get("fetch") == "user-build":
            raise _CmdFail("fetch not supported on user builds")
        head = name.split(":", 1)[0]
        if head == "partition-size":
            raise _CmdFail("Could not open partition")
        if head == "partition-type":
            raise _CmdFail("Invalid partition")
        if head == "is-logical":
            raise _CmdFail("Partition not found")
        raise _CmdFail("Unknown variable")

    def _parse_size_arg(self, text: str) -> int:
        try:
            n = int(text, 0)
        except ValueError:
            raise _CmdFail("Invalid partition size")
        if n < 0:
            raise _CmdFail("Invalid partition size")
        return n

    def _lp_begin(self, label: str, name: str) -> lp.Metadata:
        self.act("%s '%s'" % (label, name))
        if not self.userspace:
            raise _CmdFail("unknown command")           # ABL 不认识这些命令
        if self.locked:
            raise _CmdFail("Command not available on locked devices")
        md = self.md()
        if md is None:
            raise _CmdFail("Could not open super partition")
        self._apply_io_min(md)
        return md

    def _apply_io_min(self, md: lp.Metadata) -> None:
        """liblp MetadataBuilder::New(opener, …) → UpdateBlockDeviceInfo：内核报的 BLKIOMIN 非 0 就覆盖表里的 alignment。"""
        io_min = int(self.st.get("io-min") or 0)
        if io_min and md.block_devices:
            md.block_devices[0].alignment = io_min

    def _write_table(self, md: lp.Metadata, only_first: bool = False) -> None:
        """fastbootd 的 UpdateAllPartitionMetadata：只写 slot-count（BOOT_SLOTS）个元数据槽，其余的槽不动。"""
        n = min(BOOT_SLOTS, md.geometry.metadata_slot_count)
        lp.write_metadata(str(self.dev.super_path), md, [0] if only_first else list(range(n)))

    def _lp_commit(self, md: lp.Metadata, partial: Optional[dict]) -> None:
        """fastbootd 把改好的表写进 slot-count 个元数据槽。partial 故障：只写了第 0 个槽就失败。"""
        try:
            self._write_table(md, only_first=bool(partial))
        except (lp.LpError, OSError):
            raise _CmdFail("Failed to write partition table")
        self._sync_super()
        if partial:
            raise self.fault_fail(partial, wrote=True)

    def _sync_super(self) -> None:
        fd = os.open(str(self.dev.super_path), os.O_RDONLY)
        try:
            _sync_fd(fd)
        finally:
            os.close(fd)

    def _zero(self, ranges) -> None:
        if self.st.get("zero-on-delete", True) and ranges:
            lp.zero_ranges(str(self.dev.super_path), ranges)

    def cmd_create(self, name: str, size_text: str, partial: Optional[dict]) -> None:
        md = self._lp_begin("Creating", name)
        size = self._parse_size_arg(size_text)
        if md.find(name) is not None:
            raise _CmdFail("Partition already exists")
        try:
            md.add_partition(name, 0)
        except lp.LpError:
            raise _CmdFail("Failed to add partition")
        try:
            md.resize_partition(name, size)
        except lp.LpError:
            raise _CmdFail("Not enough space for partition")
        self._lp_commit(md, partial)
        self.okay()

    def cmd_delete(self, name: str, partial: Optional[dict]) -> None:
        """AOSP DeletePartitionHandler：不查分区在不在（RemovePartition 对不存在的名字什么都不做），
        照样把表写回去并返回 OKAY。所以“分区本来就不存在”从返回值看不出来。"""
        md = self._lp_begin("Deleting", name)
        if md.find(name) is not None:
            ranges = md.byte_ranges(name)
            md.remove_partition(name)
            self._zero(ranges)
        self._lp_commit(md, partial)
        self.okay()

    def _resize(self, md: lp.Metadata, name: str, size: int) -> None:
        p = md.find(name)
        if p is None:
            raise _CmdFail("Partition does not exist")
        p.attributes &= ~lp.ATTR_UPDATED                # ResizePartitionHandler：“Remove the updated flag”
        before = md.byte_ranges(name)
        try:
            md.resize_partition(name, size)
        except lp.LpError:
            raise _CmdFail("Not enough space to resize partition")
        after = md.byte_ranges(name)
        freed = _subtract_ranges(before, after)
        self._zero(freed)

    def cmd_resize(self, name: str, size_text: str, partial: Optional[dict]) -> None:
        md = self._lp_begin("Resizing", name)
        size = self._parse_size_arg(size_text)
        self._resize(md, name, size)
        self._lp_commit(md, partial)
        self.okay()

    def _send(self, name: str, size: int) -> None:
        mx = FASTBOOTD_MAX_DOWNLOAD if self.userspace else ABL_MAX_DOWNLOAD
        if size <= mx:
            self.act("Sending '%s' (%d KB)" % (name, size // 1024))
            self.okay()
            self.act("Writing '%s'" % name)
            return
        n = -(-size // mx)
        for i in range(1, n + 1):
            self.act("Sending sparse '%s' %d/%d (%d KB)" % (name, i, n, min(mx, size - (i - 1) * mx) // 1024))
            self.okay()
            self.act("Writing '%s'" % name)
            if i < n:
                self.okay()

    def cmd_flash(self, part: str, image: str, partial: Optional[dict]) -> Tuple[str, bool]:
        """返回 (解析后的分区名, 有没有改动设备)。"""
        dev = self.dev
        try:
            size = os.path.getsize(image)
            with open(image, "rb") as f:
                head = f.read(4)
        except OSError as e:
            raise _CmdFail("cannot load '%s': %s" % (image, e.strerror or e), client=True)
        if len(head) == 4 and struct.unpack("<I", head)[0] == SPARSE_MAGIC:
            raise _CmdFail("psl-simdev: Android sparse images are not supported by the simulated device",
                           client=True)
        name = self.resolve(part)
        md = self.md() if self.userspace else None
        logical = md is not None and md.find(name) is not None
        wrote = False
        if logical and self.st.get("flash-resizes-logical", True):
            # AOSP fastboot.cpp do_flash：is_logical(分区) 时先 ResizePartition(分区, 镜像大小)
            self.act("Resizing '%s'" % name)
            if self.locked:
                raise _CmdFail("Command not available on locked devices")
            # 真的 fastbootd 每次 resize 都重写表（哪怕大小没变）；这里大小和属性都没变时不写，
            # 省一次写盘，结果相同（io-min 非 0 时 alignment 字段要变，所以照写）
            if (md.partition_size(name) != _round_up(size, md.geometry.logical_block_size)
                    or md.find(name).attributes & lp.ATTR_UPDATED or int(self.st.get("io-min") or 0)):
                self._apply_io_min(md)
                self._resize(md, name, size)
                try:
                    self._write_table(md)
                except (lp.LpError, OSError):
                    raise _CmdFail("Failed to write partition table")
                wrote = True
            self.okay()
        self._send(name, size)
        try:
            if self.locked:
                raise _CmdFail("Flashing is not allowed on locked devices" if self.userspace
                               else "Flashing is not allowed in Lock State")
            if (self.userspace and name in ("userdata", "metadata", "misc")
                    and self.st.get("snapshot-update-status", "none") != "none"):
                # AOSP FlashHandler / IsProtectedPartitionDuringMerge：只保护这三个分区
                raise _CmdFail("Cannot flash %s while a snapshot update is in progress" % name)
            if logical:
                if size > md.partition_size(name):
                    raise _CmdFail("Value too large for defined data type")
                src = image
                if partial:
                    src = self._half_copy(image, size)
                try:
                    lp.write_partition(str(dev.super_path), md, name, src)
                finally:
                    if partial:
                        os.unlink(src)
                self._sync_super()
            elif name in dev.gpt:
                if size > dev.gpt[name]:
                    raise _CmdFail("Value too large for defined data type" if self.userspace
                                   else "Error flashing partition : Volume Full")
                copy_sparse(image, dev.part_path(name), length=(size // 2 if partial else None))
            else:
                raise _CmdFail("No such file or directory" if self.userspace else "(%s) No such partition" % name)
            if partial:
                raise self.fault_fail(partial, wrote=True)
        except _CmdFail as e:
            e.wrote = e.wrote or wrote
            raise
        self.okay()
        return name, True

    def _half_copy(self, image: str, size: int) -> str:
        tmp_dir = self.dev.path / "tmp"
        tmp_dir.mkdir(exist_ok=True)
        tmp = tmp_dir / ("partial-%d.img" % os.getpid())
        copy_sparse(image, tmp, length=size // 2, create=True)
        return str(tmp)

    def cmd_fetch(self, part: str, out_path: str) -> str:
        if not self.fetch_supported():
            raise _CmdFail("Unable to get max-fetch-size. Device does not support fetch command.", client=True)
        name = self.resolve(part)
        self.act("Fetching '%s'" % name)
        if self.st.get("fetch") == "vendor_boot" and _base(name) != "vendor_boot":
            raise _CmdFail("Fetch is only allowed on [vendor_boot, vendor_boot_a, vendor_boot_b]")
        if self.locked:
            raise _CmdFail("Fetch is not allowed on locked devices")
        md = self.md() if self.userspace else None
        try:
            if md is not None and md.find(name) is not None:
                lp.read_partition(str(self.dev.super_path), md, name, out_path)
            elif name in self.dev.gpt:
                copy_sparse(self.dev.part_path(name), out_path, create=True)
            else:
                raise _CmdFail("No such file or directory" if self.userspace else "(%s) No such partition" % name)
        except OSError as e:
            raise _CmdFail("cannot write '%s': %s" % (out_path, e.strerror or e), remote=False)
        self.okay()
        return name

    def cmd_reboot(self, target: Optional[str]) -> str:
        delay = float(self.st.get("reboot-delay") or 0)
        if target in ("bootloader", FB_WORD):
            new = "bootloader" if target == "bootloader" else "fastbootd"
            self.act("Rebooting into " + ("bootloader" if target == "bootloader" else FB_WORD))
            if delay > 0:
                # 设备要过 delay 秒才重新出现；这期间它不在线。真的客户端在 reboot fastboot 之后会一直等
                # 到设备回来（fastboot.cpp reboot_to_userspace_fastboot），reboot bootloader 则马上返回。
                self.st["mode"] = "off"
                self.st["transit"] = {"to": new, "until": time.time() + delay}
                if target == FB_WORD:
                    self.block_seconds = delay
                self.okay()
                return new
            self.st["mode"] = new
        else:
            self.act("Rebooting")
            v = self.dev.boot_verdict()
            self.st["mode"] = v["mode"]
            self.st["last-boot"] = v
        self.okay()
        return self.st["mode"]

    # ---- 主循环
    def run(self) -> int:
        args: List[str] = []
        refused_opts: List[str] = []
        it = iter(self.argv)
        for a in it:
            if a == "-s":
                self.serial = next(it, None)
                if self.serial is None:
                    self.e("fastboot: option requires an argument -- s\n")
                    return 1
            elif a.startswith("-s") and len(a) > 2 and not a.startswith("--"):
                self.serial = a[2:]
            elif a == "--slot":
                self.slot_override = next(it, "")
            elif a.startswith("--slot="):
                self.slot_override = a.split("=", 1)[1]
            elif a in ("-S", "--sparse-limit"):
                next(it, None)
            elif a == "-l":
                self.list_long = True
            elif a in ("--skip-reboot", "--unbuffered", "--verbose", "-v") or a.startswith("-S"):
                pass
            elif a in ("--version", "version", "-h", "--help", "help") and not args:
                args.append(a.lstrip("-"))
            elif a.startswith("-") and len(a) > 1 and (a in REFUSED_OPTIONS or a.split("=", 1)[0] in REFUSED_OPTIONS):
                refused_opts.append(a)
            elif a.startswith("-") and len(a) > 1 and not args:
                self.e("fastboot: unrecognized option '%s'\n" % a)
                self.log([a], self.mode, "client", "usage", False, error="unrecognized option")
                return 1
            else:
                args.append(a)
        if self.slot_override is not None and self.slot_override not in ("a", "b"):
            refused_opts.append("--slot=" + self.slot_override)
        if refused_opts:
            self.e("fastboot(psl-simdev): refused option(s): %s\n" % " ".join(refused_opts))
            self.e("fastboot: error: Command failed\n")
            self.log(refused_opts + args, self.mode, "refused", "refused", False,
                     error="模拟设备拒绝这些选项（安装器不应该用到）")
            return 1
        if not args:
            self.e("fastboot: usage: no command\n")
            self.log([], self.mode, "client", "usage", False)
            return 1
        if args[0] in ("version", "help", "h"):
            self.out.write("fastboot version 0.0.0-psl-simdev\nSimulated fastboot (provision/fake-fastboot); "
                           "no real device is ever contacted.\n")
            self.log(args[:1], self.mode, "client", "ok", False)
            return 0
        rc = 0
        try:
            while args and rc == 0:
                rc = self.one(args)
        except _NoDevice:
            return 1
        if rc == 0 and self.talked:                     # devices 自己不打印 Finished
            self.finished()
        return rc

    def need_device(self, cmd: List[str]) -> None:
        if self.connected() and (self.serial in (None, SERIAL)):
            return
        self.e("< waiting for %s >\n" % (self.serial or "any device"))
        if self.connected():
            why = "no device with serial %s" % self.serial
        elif self.st.get("offline"):
            why = "device is offline (psl simdev reconnect)"
        else:
            why = "device is not in fastboot mode (mode: %s)" % self.mode
        self.e("fastboot(psl-simdev): %s; a real fastboot would wait forever\n" % why)
        self.log(cmd, self.mode, "none", "no-device", False, error=why)
        raise _NoDevice()

    def one(self, args: List[str]) -> int:
        """执行 args 开头的一条命令（用掉相应的参数）。返回 0 或 1。"""
        cmd = args.pop(0)
        st = self.st
        mode = self.mode
        cnt = st.setdefault("counters", {"commands": 0, "writes": 0})

        def take(n: int, usage: str) -> List[str]:
            if len(args) < n:
                self.e("fastboot: usage: %s\n" % usage)
                self.log([cmd] + args, mode, "client", "usage", False)
                del args[:]
                raise _CmdFail("usage", client=True, result="usage")
            got = args[:n]
            del args[:n]
            return got

        if cmd == "devices":
            if self.connected():
                self.out.write("%s\t%s\n" % (SERIAL, "fastbootd" if self.userspace else FB_WORD))
            self.log([cmd], mode, "read", "ok", False)
            return 0

        refused = cmd in REFUSED_COMMANDS or cmd.split(":", 1)[0] in ("format", "erase", "flash:raw")
        if cmd == "reboot" and args and args[0] not in ("bootloader", FB_WORD) and not _is_command(args[0]):
            # reboot recovery / sideload / 紧急下载模式之类：不是安装器该用的
            refused = True
        known = (cmd in WRITE_COMMANDS or cmd in ("getvar", "fetch", "reboot", "reboot-bootloader",
                                                   "reboot-fastboot"))
        if not refused and not known:
            self.e("fastboot: usage: unknown command %s\n" % cmd)
            self.log([cmd] + args, mode, "client", "usage", False)
            del args[:]
            return 1
        full = [cmd] + list(args)
        self.need_device(full)
        self.talked = True
        cnt["commands"] = cnt.get("commands", 0) + 1
        if refused:
            del args[:]
            self.act(" ".join(full))
            text = "psl-simdev: command refused: %s" % cmd
            self.e("FAILED (remote: '%s')\nfastboot: error: Command failed\n" % text)
            self.log(full, mode, "refused", "refused", False,
                     error="模拟设备拒绝并记录这条命令（安装器不应该发出它）")
            return 1

        is_write = cmd in WRITE_COMMANDS
        kind = "write" if is_write else ("reboot" if cmd.startswith("reboot") else "read")
        used: List[str] = [cmd]
        extra: dict = {}
        wrote = False
        try:
            if cmd == "getvar":
                a = take(1, "expected argument")
            elif cmd == "flash":
                a = take(1, "expected argument")
                if args and not _is_command(args[0]):
                    a += take(1, "")
                else:
                    self.e("fastboot: error: cannot determine image filename for '%s'\n" % a[0])
                    self.log([cmd] + a, mode, kind, "fail", False, error="no image file")
                    return 1
            elif cmd in ("create-logical-partition", "resize-logical-partition"):
                a = take(2, "%s <partition> <size>" % cmd)
            elif cmd == "delete-logical-partition":
                a = take(1, "%s <partition>" % cmd)
            elif cmd == "fetch":
                a = take(2, "fetch <partition> <outfile>")
            elif cmd == "reboot":
                a = [args.pop(0)] if args and args[0] in ("bootloader", FB_WORD) else []
            else:                                       # reboot-bootloader / reboot-fastboot
                a = []
            used += a
            if is_write:
                cnt["writes"] = cnt.get("writes", 0) + 1
            part_names = []
            if cmd in WRITE_COMMANDS or cmd == "fetch":
                part_names = [a[0], self.resolve(a[0])]
                extra["partition"] = part_names[1]
            elif cmd == "getvar":
                part_names = [a[0]]
            fault = self.check_fault(cmd, part_names, is_write)
            if fault:
                extra["fault"] = fault.get("action", "fail")
            partial = fault if (fault and fault.get("action") == "partial" and is_write) else None
            if fault and not partial:
                self.act({"flash": "Sending '%s'" % part_names[-1] if part_names else "Sending"}.get(
                    cmd, " ".join(used)))
                raise self.fault_fail(fault)
            if cmd == "getvar":
                self.cmd_getvar(a[0])
            elif cmd == "flash":
                _name, wrote = self.cmd_flash(a[0], a[1], partial)
            elif cmd == "create-logical-partition":
                self.cmd_create(a[0], a[1], partial)
                wrote = True
            elif cmd == "delete-logical-partition":
                self.cmd_delete(a[0], partial)
                wrote = True
            elif cmd == "resize-logical-partition":
                self.cmd_resize(a[0], a[1], partial)
                wrote = True
            elif cmd == "fetch":
                self.cmd_fetch(a[0], a[1])
            elif cmd == "reboot":
                extra["new_mode"] = self.cmd_reboot(a[0] if a else None)
            elif cmd == "reboot-bootloader":
                extra["new_mode"] = self.cmd_reboot("bootloader")
            elif cmd == "reboot-fastboot":
                extra["new_mode"] = self.cmd_reboot(FB_WORD)
        except _CmdFail as f:
            if f.result == "usage":
                return 1
            if f.client:
                self.e("fastboot: error: %s\n" % f.text)
            else:
                self.e(("FAILED (remote: '%s')\n" if f.remote else "FAILED (%s)\n") % f.text)
                self.e("fastboot: error: Command failed\n")
            self.log(used, mode, kind, "fail", f.wrote, error=f.text, **extra)
            return 1
        except (lp.LpError, avb.AvbError, OSError, SimError) as ex:
            # 模拟器自己出了意料之外的错：照样失败并记下来。可能已经改了一部分，所以 wrote 按最坏情况记
            self.e("FAILED (psl-simdev internal error: %s: %s)\nfastboot: error: Command failed\n"
                   % (type(ex).__name__, ex))
            self.log(used, mode, kind, "error", is_write, error="%s: %s" % (type(ex).__name__, ex), **extra)
            return 1
        self.log(used, mode, kind, "ok", wrote, **extra)
        return 0


def _is_command(tok: str) -> bool:
    return (tok in WRITE_COMMANDS or tok in REFUSED_COMMANDS
            or tok in ("getvar", "fetch", "reboot", "devices", "reboot-bootloader", "reboot-fastboot"))


def _subtract_ranges(before, after):
    """before 里有、after 里没有的字节区间（两边都是 [(偏移, 长度)]）。"""
    out = []
    for off, length in before:
        segs = [(off, off + length)]
        for a_off, a_len in after:
            nxt = []
            for s, e in segs:
                a_s, a_e = a_off, a_off + a_len
                if a_e <= s or a_s >= e:
                    nxt.append((s, e))
                    continue
                if s < a_s:
                    nxt.append((s, a_s))
                if a_e < e:
                    nxt.append((a_e, e))
            segs = nxt
        out += [(s, e - s) for s, e in segs if e > s]
    return out


def fastboot_main(argv=None, env=None, stdout=None, stderr=None) -> int:
    """假 fastboot 的入口（provision/fake-fastboot 调它）。设备目录来自环境变量 PSL_SIMDEV。
    整个调用在设备目录的锁里完成；state.json 在结束时原子写回。返回进程退出码。"""
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    directory = env.get("PSL_SIMDEV")
    if not directory:
        stderr.write("fastboot(psl-simdev): 没有设置环境变量 PSL_SIMDEV（模拟设备目录）。这是假的 fastboot，"
                     "只能操作模拟设备。\n")
        return 1
    try:
        dev = SimDevice(directory)
    except SimError as e:
        stderr.write("fastboot(psl-simdev): %s\n" % e)
        return 1
    with dev.lock():
        dev.state = C.load_json(dev.path / "state.json") or dev.state
        settle_transit(dev.state)
        try:
            fb = _Fastboot(dev, argv, env, stdout, stderr)
        except SimError as e:
            stderr.write("fastboot(psl-simdev): %s\n" % e)
            return 1
        try:
            rc = fb.run()
        finally:
            dev.save()
    if fb.block_seconds > 0:                            # 锁已经放开、state 已经写回：这时被杀也不影响设备状态
        try:
            stderr.flush()
        except (OSError, ValueError):
            pass
        time.sleep(fb.block_seconds)
    return rc


def settle_transit(state: dict) -> None:
    """reboot-delay：重启途中的设备到点了就进入目标模式。"""
    t = state.get("transit")
    if isinstance(t, dict) and time.time() >= float(t.get("until") or 0):
        state["mode"] = t.get("to", "bootloader")
        state.pop("transit", None)


# ---------------------------------------------------------------------------------------------
# psl simdev …
# ---------------------------------------------------------------------------------------------
def _dev_dir(args) -> Path:
    if getattr(args, "dir", None):
        return Path(args.dir)
    return default_dir(getattr(args, "name", None) or "default")


def _yes_no(text: str) -> bool:
    t = str(text).lower()
    if t in ("yes", "y", "1", "true", "on"):
        return True
    if t in ("no", "n", "0", "false", "off"):
        return False
    raise SimError("要写 yes 或 no：%r" % (text,))


def _slot_flags(items) -> dict:
    out = {}
    for item in items or []:
        s, sep, v = item.partition("=")
        if not sep:
            raise SimError("写成 槽=yes|no，例如 a=yes：%r" % (item,))
        out[s] = _yes_no(v)
    return out


def _fmt_size(n: int) -> str:
    if n and n % MIB == 0:
        return "%d MiB" % (n // MIB)
    if n and n % 1024 == 0:
        return "%d KiB" % (n // 1024)
    return "%d B" % n


def _print_info(i: dict) -> None:
    print("模拟设备 %s" % i["dir"])
    print("  序列号 %s（固定假值）  product %s  布局 %s%s" % (i["serial"], i["product"], i["layout"],
                                                       "（small）" if i.get("small") else ""))
    print("  模式 %s%s  bootloader %s  当前槽 %s  snapshot-update-status %s  电量 %s  fetch %s"
          % (i["mode"], "（掉线）" if i["offline"] else "", "已解锁" if i["unlocked"] else "锁定",
             i["current-slot"], i["snapshot-update-status"],
             "读不到" if i["battery-soc"] is None else "%s%%" % i["battery-soc"], i["fetch"]))
    print("  命令计数 %s  故障 %d 条（已触发 %d 次）" % (json.dumps(i.get("counters"), sort_keys=True),
                                               len(i.get("faults") or []), len(i.get("fired") or [])))
    print("  GPT 分区 %d 个：" % len(i["gpt"]))
    for name, size in i["gpt"].items():
        print("    %-18s %s" % (name, _fmt_size(size)))
    if "logical" in i:
        print("  super 里的逻辑分区（当前槽的元数据），剩余 %s：" % _fmt_size(i["super-free"]))
        for p in i["logical"]:
            print("    %-18s %-12s %-28s extent×%d" % (p["name"], _fmt_size(p["size"]), p["group"], p["extents"]))
    else:
        print("  super 元数据读不了：%s" % i.get("logical-error"))
    print("  io-min %s  reboot-delay %s 秒  system-fingerprint %s" % (
        i.get("io-min", 0), i.get("reboot-delay", 0), i.get("system-fingerprint") or "读不到"))
    print("  原厂恢复包（假的）：%s" % i["kit"])
    print("  恢复包的 vbmeta digest（模拟设备锁定时的 ro.boot.vbmeta.digest）：%s" % i.get("kit-vbmeta-digest"))
    print("  假 fastboot：PSL_SIMDEV=%s %s <命令>" % (i["dir"], i["fake-fastboot"]))


def cmd_create(args) -> int:
    path = _dev_dir(args)
    dev = create(path, args.layout, small=args.small, super_size=args.super_size, unlocked=args.unlocked,
                 fetch=args.fetch, force=args.force)
    C.info("已创建模拟设备 %s（%s，digest %s）" % (C.rel(dev.path), "已解锁" if args.unlocked else "锁定",
                                           dev.digest()[:16]))
    if args.fetch in ("user-build", "none"):
        C.info("fetch=%s（和量产真机一样读不回分区）：psl install 要加 --vbmeta-digest %s" % (
            args.fetch, dev.kit_vbmeta_digest()))
        C.info("（这个值模拟“设备锁定且正常启动时的 ro.boot.vbmeta.digest”；psl simdev info 里也有）")
    lay = dev.layout()
    if lay.get("unconfirmed"):
        C.info("布局里没有在真机确认的字段：%s" % "、".join(lay["unconfirmed"]))
    C.info("用法：PSL_SIMDEV=%s %s getvar all" % (dev.path, C.rel(FAKE_FASTBOOT)))
    return 0


def cmd_info(args) -> int:
    i = load(_dev_dir(args)).info()
    if args.json:
        print(json.dumps(i, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        _print_info(i)
    return 0


def cmd_boot(args) -> int:
    dev = load(_dev_dir(args))
    v = dev.boot_verdict() if args.dry_run else dev.boot()
    if args.json:
        print(json.dumps(v, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        print("%s：%s" % (v["mode"], v.get("reason", "")))
        if args.dry_run:
            print("（--dry-run：没有改 mode）")
    return 0


def cmd_set(args) -> int:
    kw = {}
    if args.unlocked is not None:
        kw["unlocked"] = _yes_no(args.unlocked)
    if args.mode:
        kw["mode"] = args.mode
    if args.fetch:
        kw["fetch"] = args.fetch
    if args.snapshot_status:
        kw["snapshot_status"] = args.snapshot_status
    if args.battery is not None:
        kw["battery_soc"] = None if args.battery in ("unknown", "none") else int(args.battery)
    if args.slot:
        kw["current_slot"] = args.slot
    if args.slot_successful:
        kw["slot_successful"] = _slot_flags(args.slot_successful)
    if args.slot_unbootable:
        kw["slot_unbootable"] = _slot_flags(args.slot_unbootable)
    if args.flash_resizes_logical is not None:
        kw["flash_resizes_logical"] = _yes_no(args.flash_resizes_logical)
    if args.zero_on_delete is not None:
        kw["zero_on_delete"] = _yes_no(args.zero_on_delete)
    if args.io_min is not None:
        kw["io_min"] = int(args.io_min)
    if args.reboot_delay is not None:
        kw["reboot_delay"] = float(args.reboot_delay)
    if args.clear_faults:
        kw["clear_faults"] = True
    if args.fault:
        kw["add_faults"] = [f for text in args.fault for f in parse_faults(text)]
    if args.reset_counters:
        kw["reset_counters"] = True
    if not kw:
        raise SimError("simdev set：没有要改的东西（见 psl simdev set --help）")
    st = load(_dev_dir(args)).set(**kw)
    C.info("已更新：mode=%s unlocked=%s fetch=%s snapshot=%s battery=%s slot=%s faults=%d"
           % (st.get("mode"), "yes" if st.get("unlocked") else "no", st.get("fetch"),
              st.get("snapshot-update-status"), st.get("battery-soc"), st.get("current-slot"),
              len(st.get("faults") or [])))
    return 0


def cmd_reconnect(args) -> int:
    st = load(_dev_dir(args)).reconnect(args.mode)
    C.info("模拟设备已重新连接（mode=%s）" % st.get("mode"))
    return 0


def cmd_digest(args) -> int:
    dev = load(_dev_dir(args))
    if args.parts:
        for name, d in dev.part_digests(args.method).items():
            print("%s  %s" % (d, name))
    print(dev.digest(args.method, include_state=args.with_state))
    return 0


def cmd_log(args) -> int:
    dev = load(_dev_dir(args))
    if args.clear:
        dev.clear_log()
        C.info("已清空 command.log")
        return 0
    for e in dev.read_log():
        if args.writes and e.get("kind") not in ("write", "refused"):
            continue
        if args.json:
            print(json.dumps(e, ensure_ascii=False, sort_keys=True))
        else:
            print("%4d %-10s %-7s %-9s %s%s%s" % (
                e.get("seq", 0), e.get("mode", ""), e.get("kind", ""), e.get("result", ""),
                " ".join(e.get("cmd") or []), "  [改动了设备]" if e.get("wrote") else "",
                ("  ← " + e["error"]) if e.get("error") else ""))
    return 0


def register(sub) -> None:
    p = sub.add_parser("simdev", help="模拟设备：create/info/boot/set/reconnect/digest/log（只有假数据，不碰真机）")
    sp = p.add_subparsers(dest="simdev_cmd", metavar="<子命令>")

    def common(q) -> None:
        q.add_argument("--name", default="default", help="模拟设备的名字（目录 out/simdev/<名字>/，默认 default）")
        q.add_argument("--dir", help="直接指定模拟设备目录（优先于 --name）")

    q = sp.add_parser("create", help="按布局档案新建模拟设备（稀疏文件 + 真的 liblp 元数据 + 假的原厂恢复包）")
    common(q)
    q.add_argument("--layout", default="swan", help="布局名（provision/layouts/<名>.json）或 JSON 路径，默认 swan")
    q.add_argument("--small", action="store_true", help="缩小 Android 逻辑分区和 super（测试用，快）")
    q.add_argument("--super-size", metavar="大小", help="覆盖 super 的大小（例如 5600M），用来造空间很紧的设备")
    q.add_argument("--unlocked", action="store_true", help="bootloader 已解锁（默认锁定，和出厂的真机一样）")
    q.add_argument("--fetch", choices=FETCH_MODES, default=DEFAULT_FETCH,
                   help="fetch 支持：user-build（默认，和量产真机一样不支持）/ none / vendor_boot（userdebug 的 "
                        "fastbootd）/ all（真机上没有，只为测试读回比对）")
    q.add_argument("--force", action="store_true", help="已有同名模拟设备时重建")
    q.set_defaults(func=cmd_create)

    q = sp.add_parser("info", help="状态、分区表、路径")
    common(q)
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_info)

    q = sp.add_parser("boot", help="启动判定（android / psl / brick；不执行任何代码），结果写回 mode")
    common(q)
    q.add_argument("--dry-run", action="store_true", help="只给出判定，不改 mode")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_boot)

    q = sp.add_parser("set", help="改模拟设备的状态：锁定状态、fetch、snapshot、电量、槽标志、故障注入")
    common(q)
    q.add_argument("--unlocked", metavar="yes|no")
    q.add_argument("--mode", choices=MODES)
    q.add_argument("--fetch", choices=FETCH_MODES)
    q.add_argument("--snapshot-status", choices=SNAPSHOT_STATES)
    q.add_argument("--battery", metavar="0-100|unknown", help="电量；unknown = getvar 读不到")
    q.add_argument("--slot", choices=("a", "b"), help="当前槽")
    q.add_argument("--slot-successful", action="append", metavar="槽=yes|no")
    q.add_argument("--slot-unbootable", action="append", metavar="槽=yes|no")
    q.add_argument("--flash-resizes-logical", metavar="yes|no",
                   help="flash 逻辑分区前先 resize 到镜像大小（真 fastboot 客户端的行为，默认 yes）")
    q.add_argument("--zero-on-delete", metavar="yes|no", help="删除/缩小逻辑分区时清零释放的区域（默认 yes）")
    q.add_argument("--io-min", type=int, metavar="字节",
                   help="模拟内核的 BLKIOMIN：非 0 时 fastbootd 每次改表都把块设备的 alignment 换成它（真机 UFS 多半是 4096；默认 0 = 不改）")
    q.add_argument("--reboot-delay", type=float, metavar="秒", help="reboot bootloader / fastboot 之后设备过多久才重新出现（默认 0）")
    q.add_argument("--fault", action="append", metavar="描述",
                   help="追加故障，例如 nth-write=3 或 cmd=flash,part=init_boot,partial,offline（可多次）")
    q.add_argument("--clear-faults", action="store_true")
    q.add_argument("--reset-counters", action="store_true", help="命令计数归零并清空故障触发记录")
    q.set_defaults(func=cmd_set)

    q = sp.add_parser("reconnect", help="清除“掉线”状态（故障注入让设备掉线之后用）")
    common(q)
    q.add_argument("--mode", choices=MODES, help="同时把模式改成这个")
    q.set_defaults(func=cmd_reconnect)

    q = sp.add_parser("digest", help="整台模拟设备的内容摘要（所有分区文件 + gpt.json）")
    common(q)
    q.add_argument("--parts", action="store_true", help="同时列出每个分区文件的摘要")
    q.add_argument("--with-state", action="store_true", help="把锁定状态、当前槽等也算进去")
    q.add_argument("--method", choices=("auto", "seek", "scan"), default="auto")
    q.set_defaults(func=cmd_digest)

    q = sp.add_parser("log", help="假 fastboot 收到的命令（command.log）")
    common(q)
    q.add_argument("--json", action="store_true")
    q.add_argument("--writes", action="store_true", help="只看写命令和被拒绝的命令")
    q.add_argument("--clear", action="store_true", help="清空")
    q.set_defaults(func=cmd_log)

    p.set_defaults(func=lambda a, _p=p: (_p.print_help(), 2)[1])
