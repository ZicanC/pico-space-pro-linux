"""psl/avb.py：vbmeta / footer / hash 描述符 / digest / flags / boot 镜像头。

只用本模块自己生成的数据（固定的 salt 和内容，没有随机数和时间）。与 AOSP avbtool / mkbootimg 的
交叉验证在 provision/tests/avb-crosscheck.sh（需要工作区里的 AOSP 工具，不属于单元测试）。
"""
import hashlib
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import avb  # noqa: E402
from psl.common import PslError  # noqa: E402

SALT = bytes(range(32))
RAMDISK = b"psl-test-ramdisk\n" * 300           # 5100 字节：跨一个页边界
PART = 1024 * 1024                              # 1 MiB 的“分区”


def fake_key(n=1032):
    return bytes((i * 7 + 3) & 0xFF for i in range(n))


class TmpCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def write(self, name, data):
        p = self.dir / name
        p.write_bytes(data)
        return p

    def init_boot(self, name="init_boot.img", footer=True):
        p = self.write(name, avb.make_boot_image(RAMDISK, os_version="13.0.0", os_patch_level="2024-06"))
        if footer:
            avb.add_hash_footer(p, PART, "init_boot", SALT)
        return p


class DescriptorTest(unittest.TestCase):
    def all_kinds(self):
        return [
            avb.ChainDescriptor("boot", 3, fake_key(), 0),
            avb.ChainDescriptor("vbmeta_system", 2, fake_key(520), 1),
            avb.HashDescriptor("init_boot", 12288, "sha256", SALT, b"\x11" * 32, 0),
            avb.HashDescriptor("dtbo", 4097, "sha512", b"", b"\x22" * 64, 1),
            avb.HashtreeDescriptor("system", 1, 1 << 30, 1 << 30, 8 << 20, 4096, 4096, 2, (1 << 30) + (8 << 20),
                                   1 << 20, "sha256", SALT[:20], b"\x33" * 32, 0),
            avb.PropertyDescriptor("com.android.build.boot.os_version", b"13"),
            avb.PropertyDescriptor("blob", b"\x00\xff\x01"),
            avb.KernelCmdlineDescriptor(1, "dm=\"1 vroot none ro\" root=/dev/dm-0"),
            avb.UnknownDescriptor(77, b"abcdefgh" * 3),
        ]

    def test_round_trip_all_descriptor_kinds(self):
        descs = self.all_kinds()
        blob = avb.make_vbmeta(descs, flags=0, rollback_index=5, pad_to=None, rollback_index_location=0)
        vb = avb.parse_vbmeta(blob)
        self.assertEqual(vb.descriptors, descs)
        self.assertEqual(vb.algorithm_type, 0)
        self.assertEqual(vb.algorithm, "NONE")
        self.assertFalse(vb.signed)
        self.assertEqual((vb.flags, vb.rollback_index, vb.rollback_index_location), (0, 5, 0))
        self.assertEqual(vb.release_string, "avbtool 1.3.0")
        self.assertEqual(vb.auth_size, 0)
        self.assertEqual(vb.aux_size % 64, 0)
        self.assertEqual(vb.public_key, b"")
        self.assertEqual(vb.total_size, 256 + vb.aux_size)
        self.assertEqual(vb.total_size, len(blob))
        self.assertEqual(avb.vbmeta_blob_size(blob), len(blob))
        self.assertEqual(vb.libavb_version, (1, 3))         # chain 描述符带 DO_NOT_USE_AB
        # 每个描述符 8 字节对齐
        for d in descs:
            self.assertEqual(len(d.encode()) % 8, 0, d)

    def test_hash_descriptor_bytes(self):
        """hash 描述符的编码逐字节对照格式定义（不经过本模块的解析器）。"""
        d = avb.HashDescriptor("init_boot", 12288, "sha256", SALT, b"\xaa" * 32, 0)
        raw = d.encode()
        tag, nbf, size, alg, name_len, salt_len, digest_len, flags = struct.unpack_from("!QQQ32sLLLL", raw)
        self.assertEqual((tag, size, name_len, salt_len, digest_len, flags), (2, 12288, 9, 32, 32, 0))
        self.assertEqual(alg, b"sha256" + b"\0" * 26)
        self.assertEqual(raw[72:132], b"\0" * 60)
        self.assertEqual(raw[132:141], b"init_boot")
        self.assertEqual(raw[141:173], SALT)
        self.assertEqual(raw[173:205], b"\xaa" * 32)
        self.assertEqual(nbf, len(raw) - 16)
        self.assertEqual(len(raw), 208)                     # 132 + 9 + 32 + 32 = 205 → 补到 208

    def test_header_bytes(self):
        blob = avb.make_vbmeta([], flags=2, rollback_index=7, release_string="x 1", pad_to=None,
                               rollback_index_location=1)
        self.assertEqual(len(blob), 256)
        self.assertEqual(blob[:4], b"AVB0")
        self.assertEqual(struct.unpack_from("!LL", blob, 4), (1, 2))      # 回滚位置 > 0 → libavb 1.2
        self.assertEqual(struct.unpack_from("!Q", blob, 112), (7,))
        self.assertEqual(struct.unpack_from("!LL", blob, 120), (2, 1))
        self.assertEqual(blob[128:131], b"x 1")
        self.assertEqual(blob[131:], b"\0" * 125)
        vb = avb.parse_vbmeta(blob)
        self.assertEqual(vb.descriptors, [])
        self.assertTrue(vb.verification_disabled)
        self.assertFalse(vb.hashtree_disabled)

    def test_padding(self):
        d = [avb.HashDescriptor("init_boot", 1, "sha256", SALT, b"\x01" * 32)]
        blob = avb.make_vbmeta(d)
        self.assertEqual(len(blob), 65536)
        bare = avb.make_vbmeta(d, pad_to=None)
        self.assertEqual(blob[:len(bare)], bare)
        self.assertEqual(blob[len(bare):], b"\0" * (65536 - len(bare)))
        self.assertEqual(avb.vbmeta_blob_size(blob), len(bare))
        self.assertEqual(avb.parse_vbmeta(blob).total_size, len(bare))
        with self.assertRaises(avb.AvbError):
            avb.make_vbmeta(d, pad_to=256)
        with self.assertRaises(avb.AvbError):
            avb.make_vbmeta(d, release_string="r" * 48)

    def test_find_descriptors(self):
        vb = avb.parse_vbmeta(avb.make_vbmeta(self.all_kinds()))
        self.assertEqual(avb.find_hash_descriptor(vb, "init_boot").image_size, 12288)
        self.assertEqual(avb.find_hash_descriptor(vb, "dtbo").hash_algorithm, "sha512")
        self.assertIsNone(avb.find_hash_descriptor(vb, "system"))       # 那是 hashtree
        self.assertIsNone(avb.find_hash_descriptor(vb, "init_boot_a"))
        self.assertEqual([c.partition_name for c in avb.find_chain_descriptors(vb)], ["boot", "vbmeta_system"])

    def test_error_is_psl_error(self):
        self.assertTrue(issubclass(avb.AvbError, PslError))
        self.assertTrue(issubclass(avb.AvbError, Exception))
        self.assertIs(avb.Unknown, avb.UnknownDescriptor)


class MalformedVbmetaTest(unittest.TestCase):
    def good(self):
        return avb.make_vbmeta([avb.HashDescriptor("init_boot", 4096, "sha256", SALT, b"\x01" * 32),
                                avb.ChainDescriptor("boot", 3, fake_key())], pad_to=None)

    def patched(self, fmt, offset, *values):
        b = bytearray(self.good())
        struct.pack_into(fmt, b, offset, *values)
        return bytes(b)

    def assert_bad(self, data):
        with self.assertRaises(avb.AvbError):
            avb.parse_vbmeta(data)

    def test_truncated_and_empty(self):
        good = self.good()
        for n in (0, 1, 4, 255, 256, 300, len(good) - 1):
            self.assert_bad(good[:n])
        with self.assertRaises(avb.AvbError):
            avb.vbmeta_blob_size(good[:100])
        with self.assertRaises(avb.AvbError):
            avb.set_flags(good[:255], 2)

    def test_bad_magic_and_version(self):
        self.assert_bad(b"AVBf" + self.good()[4:])
        self.assert_bad(b"\0" * 65536)
        self.assert_bad(self.patched("!L", 4, 2))                       # 主版本 2
        with self.assertRaises(avb.AvbError):
            avb.vbmeta_blob_size(b"XXXX" + self.good()[4:])

    def test_block_sizes_out_of_bounds(self):
        self.assert_bad(self.patched("!Q", 12, 64))                     # 凭空多出认证块 → 超出数据
        self.assert_bad(self.patched("!Q", 20, 1 << 40))                # 辅助块巨大
        self.assert_bad(self.patched("!Q", 20, 100))                    # 不是 64 的倍数
        self.assert_bad(self.patched("!QQ", 32, 0, 32))                 # 摘要在不存在的认证块里
        self.assert_bad(self.patched("!QQ", 48, 0, 512))                # 签名同上
        self.assert_bad(self.patched("!QQ", 64, 0, 1 << 20))            # 公钥超出辅助块
        self.assert_bad(self.patched("!QQ", 80, 1 << 63, 1 << 63))      # 公钥元数据：偏移 + 大小溢出 64 位
        self.assert_bad(self.patched("!QQ", 96, 8, len(self.good())))   # 描述符超出辅助块

    def test_descriptor_bounds(self):
        aux = 256
        self.assert_bad(self.patched("!Q", aux + 8, 1 << 32))           # num_bytes_following 巨大
        self.assert_bad(self.patched("!Q", aux + 8, 4))                 # 不是 8 的倍数
        self.assert_bad(self.patched("!Q", aux + 8, 8))                 # hash 描述符比定长部分还短
        self.assert_bad(self.patched("!L", aux + 56, 5000))             # 分区名长度超出描述符
        self.assert_bad(self.patched("!L", aux + 60, 0xFFFFFFFF))       # salt 长度
        self.assert_bad(self.patched("!L", aux + 64, 0xFFFFFFFF))       # digest 长度
        good = bytearray(self.good())
        good[aux + 132] = 0xFF                                          # 分区名不是 UTF-8
        self.assert_bad(bytes(good))
        # 描述符区比声明的短 8 字节：最后一个描述符被截断
        self.assert_bad(self.patched("!QQ", 96, 0, struct.unpack_from("!Q", self.good(), 104)[0] - 8))

    def test_every_single_byte_flip_never_crashes(self):
        """逐字节翻转：要么解析成功，要么 AvbError，不能有别的异常。"""
        good = self.good()
        for i in range(len(good)):
            b = bytearray(good)
            b[i] ^= 0xFF
            try:
                avb.parse_vbmeta(bytes(b))
            except avb.AvbError:
                pass

    def test_every_truncation_never_crashes(self):
        good = self.good()
        for n in range(len(good)):
            with self.assertRaises(avb.AvbError):
                avb.parse_vbmeta(good[:n])


class FooterTest(TmpCase):
    def test_add_hash_footer_layout(self):
        p = self.init_boot()
        self.assertEqual(p.stat().st_size, PART)
        footer = avb.find_footer(p)
        self.assertEqual(footer.original_image_size, 12288)             # 头 4096 + ramdisk 5100→8192
        self.assertEqual(footer.vbmeta_offset, 12288)
        self.assertEqual(footer.version, (1, 0))
        self.assertEqual(avb.strip_footer_size(p), 12288)
        data = p.read_bytes()
        self.assertEqual(data[-64:-60], b"AVBf")
        self.assertEqual(data[footer.vbmeta_offset:footer.vbmeta_offset + 4], b"AVB0")
        self.assertEqual(data[footer.vbmeta_offset + footer.vbmeta_size:-64],
                         b"\0" * (PART - 64 - footer.vbmeta_offset - footer.vbmeta_size))
        vb, blob = avb.read_image_vbmeta(p)
        self.assertEqual(len(blob), footer.vbmeta_size)
        self.assertEqual(vb.total_size, footer.vbmeta_size)
        self.assertEqual(vb.algorithm, "NONE")
        self.assertEqual(len(vb.descriptors), 1)
        d = avb.find_hash_descriptor(vb, "init_boot")
        self.assertEqual((d.image_size, d.hash_algorithm, d.salt, d.flags), (12288, "sha256", SALT, 0))
        self.assertEqual(d.digest, hashlib.sha256(SALT + data[:12288]).digest())

    def test_verify_true_then_false_after_one_byte(self):
        p = self.init_boot()
        vb, _ = avb.read_image_vbmeta(p)
        d = avb.find_hash_descriptor(vb, "init_boot")
        self.assertTrue(avb.verify_hash_descriptor(d, p))
        data = bytearray(p.read_bytes())
        for offset in (0, 4096 + 17, d.image_size - 1):
            changed = bytearray(data)
            changed[offset] ^= 0x01
            q = self.write("changed.img", bytes(changed))
            self.assertFalse(avb.verify_hash_descriptor(d, q), offset)
        # image_size 之后的字节不在哈希范围内
        changed = bytearray(data)
        changed[d.image_size + 5000] ^= 0x01
        self.assertTrue(avb.verify_hash_descriptor(d, self.write("after.img", bytes(changed))))
        # 比 image_size 短的镜像、不存在的镜像
        self.assertFalse(avb.verify_hash_descriptor(d, self.write("short.img", bytes(data[:d.image_size - 1]))))
        with self.assertRaises(avb.AvbError):
            avb.verify_hash_descriptor(d, self.dir / "missing.img")

    def test_verify_edge_cases(self):
        p = self.write("x.img", b"x" * 5000)
        d512 = avb.make_hash_descriptor("x", p, hash_algorithm="sha512", salt=b"")
        self.assertEqual(d512.digest, hashlib.sha512(b"x" * 5000).digest())
        self.assertTrue(avb.verify_hash_descriptor(d512, p))
        self.assertFalse(avb.verify_hash_descriptor(
            avb.HashDescriptor("x", 5000, "sha256", b"", b""), p))      # 没有 digest：无从核对
        with self.assertRaises(avb.AvbError):
            avb.verify_hash_descriptor(avb.HashDescriptor("x", 5000, "md5", b"", b"\0" * 16), p)
        with self.assertRaises(avb.AvbError):
            avb.make_hash_descriptor("x", p, image_size=5001)

    def test_default_salt_is_deterministic(self):
        p = self.write("x.img", b"x" * 5000)
        a, b = avb.make_hash_descriptor("x", p), avb.make_hash_descriptor("x", p)
        self.assertEqual(a, b)
        self.assertEqual(a.salt, avb.default_salt("x"))
        self.assertEqual(len(a.salt), 32)
        self.assertNotEqual(avb.default_salt("x"), avb.default_salt("y"))
        self.assertEqual(a.image_size, 5000)

    def test_footer_is_idempotent_and_unaligned_image(self):
        p = self.write("odd.img", b"q" * 5001)                          # 不是 4096 的倍数
        avb.add_hash_footer(p, PART, "odd", SALT)
        first = p.read_bytes()
        footer = avb.find_footer(p)
        self.assertEqual((footer.original_image_size, footer.vbmeta_offset), (5001, 8192))
        self.assertEqual(first[5001:8192], b"\0" * (8192 - 5001))
        avb.add_hash_footer(p, PART, "odd", SALT)
        self.assertEqual(p.read_bytes(), first)
        vb, _ = avb.read_image_vbmeta(p)
        self.assertTrue(avb.verify_hash_descriptor(avb.find_hash_descriptor(vb, "odd"), p))
        # make_hash_descriptor 对带 footer 的镜像默认只算原始部分
        self.assertEqual(avb.make_hash_descriptor("odd", p, salt=SALT), avb.find_hash_descriptor(vb, "odd"))

    def test_add_hash_footer_refusals_leave_image_alone(self):
        p = self.write("big.img", b"z" * (PART - 4096))
        before = p.read_bytes()
        for size in (PART, 4096 * 3, PART + 1):
            with self.assertRaises(avb.AvbError):
                avb.add_hash_footer(p, size, "big", SALT)
            self.assertEqual(p.read_bytes(), before)
        with self.assertRaises(avb.AvbError):
            avb.add_hash_footer(self.dir / "missing.img", PART, "x", SALT)

    def test_no_footer(self):
        p = self.write("plain.img", b"p" * 8192)
        self.assertIsNone(avb.find_footer(p))
        self.assertEqual(avb.strip_footer_size(p), 8192)
        self.assertIsNone(avb.find_footer(self.write("tiny.img", b"AVBf")))
        self.assertIsNone(avb.find_footer(self.write("empty.img", b"")))
        with self.assertRaises(avb.AvbError):
            avb.find_footer(self.dir / "missing.img")
        with self.assertRaises(avb.AvbError):
            avb.read_image_vbmeta(p)                                    # 既没有 footer 也不是 vbmeta
        with self.assertRaises(avb.AvbError):
            avb.read_image_vbmeta(self.write("e.img", b""))

    def test_corrupt_footer(self):
        p = self.init_boot()
        data = p.read_bytes()

        def with_footer(original, offset, size, major=1):
            return self.write("f.img", data[:-64] + struct.pack("!4s2LQQQ28x", b"AVBf", major, 0,
                                                                original, offset, size))
        footer = avb.find_footer(p)
        ok = (footer.original_image_size, footer.vbmeta_offset, footer.vbmeta_size)
        self.assertIsNotNone(avb.find_footer(with_footer(*ok)))
        for bad in ((ok[0], PART, ok[2]),               # vbmeta 偏移在镜像之外
                    (ok[0], ok[1], PART),               # vbmeta 太大
                    (ok[0], 1 << 63, 1 << 63),          # 溢出
                    (ok[1] + 1, ok[1], ok[2]),          # 原始大小超过 vbmeta 偏移
                    (ok[0], ok[1], 100),                # vbmeta 比头还小
                    (ok[0], PART - 64 - 100, 256)):     # vbmeta 伸进 footer
            with self.assertRaises(avb.AvbError):
                avb.find_footer(with_footer(*bad))
            with self.assertRaises(avb.AvbError):
                avb.read_image_vbmeta(self.dir / "f.img")
            with self.assertRaises(avb.AvbError):
                avb.strip_footer_size(self.dir / "f.img")
        with self.assertRaises(avb.AvbError):
            avb.find_footer(with_footer(*ok, major=2))
        # footer 指向的位置不是 vbmeta
        with self.assertRaises(avb.AvbError):
            avb.read_image_vbmeta(with_footer(ok[0], ok[1] + 4096, ok[2]))
        # footer 声明的 vbmeta 比头里声明的小 → 截断
        with self.assertRaises(avb.AvbError):
            avb.read_image_vbmeta(with_footer(ok[0], ok[1], ok[2] - 64))

    def test_bare_vbmeta_image(self):
        boot = self.init_boot()
        inner, _ = avb.read_image_vbmeta(boot)
        top = avb.make_vbmeta([avb.find_hash_descriptor(inner, "init_boot")])
        p = self.write("vbmeta.img", top)
        self.assertIsNone(avb.find_footer(p))
        vb, blob = avb.read_image_vbmeta(p)
        self.assertEqual(len(blob), vb.total_size)
        self.assertLess(len(blob), 65536)
        self.assertEqual(blob, top[:len(blob)])
        self.assertTrue(avb.verify_hash_descriptor(avb.find_hash_descriptor(vb, "init_boot"), boot))
        with self.assertRaises(avb.AvbError):
            avb.read_image_vbmeta(self.write("cut.img", top[:len(blob) - 1]))


class DigestAndFlagsTest(TmpCase):
    def test_digest(self):
        top = avb.make_vbmeta([avb.ChainDescriptor("boot", 3, fake_key()),
                               avb.HashDescriptor("init_boot", 4096, "sha256", SALT, b"\x01" * 32)])
        chained = avb.make_vbmeta([avb.HashDescriptor("boot", 8192, "sha256", SALT, b"\x02" * 32)], pad_to=None)
        top_size = avb.vbmeta_blob_size(top)
        self.assertEqual(avb.vbmeta_digest([top]), hashlib.sha256(top[:top_size]).hexdigest())
        self.assertEqual(avb.vbmeta_digest([top[:top_size]]), avb.vbmeta_digest([top]))    # 填充不算
        both = avb.vbmeta_digest([top, chained])
        self.assertEqual(both, hashlib.sha256(top[:top_size] + chained).hexdigest())
        self.assertNotEqual(both, avb.vbmeta_digest([chained, top]))                        # 顺序有关
        self.assertEqual(avb.vbmeta_digest([top, chained], "sha512"),
                         hashlib.sha512(top[:top_size] + chained).hexdigest())
        self.assertEqual(len(both), 64)
        for bad in ([], [top, b"junk"], [top[:100]]):
            with self.assertRaises(avb.AvbError):
                avb.vbmeta_digest(bad)
        with self.assertRaises(avb.AvbError):
            avb.vbmeta_digest([top], "md5")

    def test_digest_from_images(self):
        boot = self.init_boot()
        vb, blob = avb.read_image_vbmeta(boot)
        self.assertEqual(avb.vbmeta_digest([blob]), hashlib.sha256(blob).hexdigest())

    def test_set_flags(self):
        top = avb.make_vbmeta([avb.HashDescriptor("init_boot", 4096, "sha256", SALT, b"\x01" * 32)])
        patched = avb.set_flags(top, 2)
        self.assertEqual(len(patched), len(top))
        self.assertEqual([i for i in range(len(top)) if top[i] != patched[i]], [123])
        self.assertEqual(patched[120:124], b"\0\0\0\2")
        a, b = avb.parse_vbmeta(top), avb.parse_vbmeta(patched)
        self.assertEqual((a.flags, b.flags), (0, 2))
        self.assertTrue(b.verification_disabled)
        self.assertEqual(a.descriptors, b.descriptors)
        self.assertEqual(avb.set_flags(patched, 0), top)                # 可以改回去
        self.assertEqual(avb.set_flags(top, 0), top)
        self.assertNotEqual(avb.vbmeta_digest([top]), avb.vbmeta_digest([patched]))
        self.assertEqual(avb.set_flags(top, 0xFFFFFFFF)[120:124], b"\xff" * 4)
        self.assertIsInstance(avb.set_flags(bytearray(top), 1), bytes)
        for bad in (-1, 1 << 32):
            with self.assertRaises(avb.AvbError):
                avb.set_flags(top, bad)
        with self.assertRaises(avb.AvbError):
            avb.set_flags(b"\0" * 65536, 2)

    def test_signed_layout_is_reported_not_verified(self):
        """手工拼一个“带签名”布局的 vbmeta（签名是填充字节，不是真签名）：算法被报告，摘要可核对。"""
        desc = avb.HashDescriptor("init_boot", 4096, "sha256", SALT, b"\x01" * 32).encode()
        key = fake_key()
        aux = desc + key
        aux += b"\0" * (-len(aux) % 64)
        auth_size = 576                                                 # 32 + 512 → 补到 64 的倍数
        header = struct.pack(avb.VBMETA_HEADER_FMT, b"AVB0", 1, 0, auth_size, len(aux), 2,
                             0, 32, 32, 512, len(desc), len(key), len(desc) + len(key), 0, 0, len(desc),
                             9, 0, 0, b"avbtool 1.3.0")
        digest = hashlib.sha256(header + aux).digest()
        blob = header + digest + b"\x5a" * 512 + b"\0" * 32 + aux
        vb = avb.parse_vbmeta(blob + b"\0" * 1000)
        self.assertEqual((vb.algorithm_type, vb.algorithm, vb.signed), (2, "SHA256_RSA4096", True))
        self.assertEqual((vb.auth_size, vb.aux_size, vb.total_size), (576, len(aux), len(blob)))
        self.assertEqual(vb.public_key, key)
        self.assertEqual(vb.rollback_index, 9)
        self.assertEqual(avb.find_hash_descriptor(vb, "init_boot").image_size, 4096)
        self.assertIs(avb.auth_hash_ok(blob), True)
        self.assertIs(avb.auth_hash_ok(avb.set_flags(blob, 2)), False)  # 改 flags 后摘要对不上
        self.assertIsNone(avb.auth_hash_ok(avb.make_vbmeta([])))
        unknown = bytearray(avb.make_vbmeta([]))
        struct.pack_into("!L", unknown, 28, 99)
        self.assertEqual(avb.parse_vbmeta(bytes(unknown)).algorithm, "UNKNOWN(99)")
        with self.assertRaises(avb.AvbError):
            avb.auth_hash_ok(bytes(unknown))


class BootImageTest(TmpCase):
    def test_v4_round_trip(self):
        image = avb.make_boot_image(RAMDISK, os_version="13.0.0", os_patch_level="2024-06")
        self.assertEqual(len(image), 4096 + 8192)
        self.assertEqual(image[:8], b"ANDROID!")
        p = self.write("init_boot.img", image)
        h = avb.parse_boot_header(p)
        self.assertEqual((h.version, h.kernel_size, h.ramdisk_size, h.header_size, h.signature_size, h.cmdline),
                         (4, 0, len(RAMDISK), 1584, 0, ""))
        self.assertEqual(h.os_version_raw, (((13 << 14) << 11) | ((24 << 4) | 6)))
        self.assertEqual((h.os_version, h.os_patch_level), ("13.0.0", "2024-06"))
        self.assertEqual((h.ramdisk_offset, h.content_size), (4096, 12288))
        self.assertEqual(avb.boot_ramdisk(p), RAMDISK)
        self.assertEqual(image[4096 + len(RAMDISK):], b"\0" * (8192 - len(RAMDISK)))
        self.assertEqual(image[1584:4096], b"\0" * (4096 - 1584))

    def test_kernel_cmdline_v3_and_padding(self):
        kernel = b"K" * 4097
        image = avb.make_boot_image(RAMDISK, kernel, os_version=0x12345678, header_version=3,
                                    cmdline="console=ttyS0 quiet", pad_to=65536)
        self.assertEqual(len(image), 65536)
        p = self.write("boot.img", image)
        h = avb.parse_boot_header(p)
        self.assertEqual((h.version, h.kernel_size, h.ramdisk_size, h.os_version_raw, h.header_size,
                          h.cmdline, h.signature_size),
                         (3, 4097, len(RAMDISK), 0x12345678, 1580, "console=ttyS0 quiet", 0))
        self.assertEqual(h.ramdisk_offset, 4096 + 8192)
        self.assertEqual(avb.boot_ramdisk(p), RAMDISK)
        self.assertEqual(image[4096:4096 + 4097], kernel)
        with self.assertRaises(avb.AvbError):
            avb.make_boot_image(RAMDISK, pad_to=4096)
        self.assertEqual(avb.parse_boot_header_bytes(image[:1584]).version, 3)

    def test_with_footer(self):
        p = self.init_boot()
        h = avb.parse_boot_header(p)
        self.assertEqual(h.ramdisk_size, len(RAMDISK))
        self.assertEqual(avb.boot_ramdisk(p), RAMDISK)

    def test_rejects(self):
        good = avb.make_boot_image(RAMDISK)

        def bad(data, name="b.img"):
            with self.assertRaises(avb.AvbError):
                avb.parse_boot_header(self.write(name, data))
            with self.assertRaises(avb.AvbError):
                avb.boot_ramdisk(self.dir / name)

        bad(b"")
        bad(b"ANDROID!")
        bad(good[:1000])
        bad(b"ANDROID?" + good[8:])
        bad(b"\0" * 8192)
        bad(avb.make_vbmeta([]))
        bad(good[:4096 + 4096])                                         # ramdisk 被截断
        for version in (0, 1, 2, 5, 0xFFFFFFFF):
            b = bytearray(good)
            struct.pack_into("<I", b, 40, version)
            bad(bytes(b))
        b = bytearray(good)
        struct.pack_into("<I", b, 20, 1580)                             # v4 却写 v3 的 header_size
        bad(bytes(b))
        b = bytearray(good)
        struct.pack_into("<I", b, 8, 0xFFFFFFF0)                        # kernel_size 巨大
        bad(bytes(b))
        b = bytearray(good)
        struct.pack_into("<I", b, 1580, 4096)                           # 声明了签名段但镜像里没有
        bad(bytes(b))
        b = bytearray(good)
        b[44] = 0xFF                                                    # cmdline 不是 UTF-8
        bad(bytes(b))
        with self.assertRaises(avb.AvbError):
            avb.parse_boot_header(self.dir / "missing.img")
        for kwargs in ({"header_version": 2}, {"os_version": "13.x"}, {"os_version": "200.0.0"},
                       {"os_version": "13", "os_patch_level": "2024-13"}, {"os_version": 1 << 32},
                       {"os_version": 5, "os_patch_level": "2024-06"}, {"cmdline": "c" * 1536}):
            with self.assertRaises(avb.AvbError, msg=str(kwargs)):
                avb.make_boot_image(RAMDISK, **kwargs)

    def test_os_version_encoding(self):
        self.assertEqual(avb.encode_os_version(), 0)
        self.assertEqual(avb.encode_os_version("14"), (14 << 14) << 11)
        self.assertEqual(avb.encode_os_version("12.1", "2023-11-05"), (((12 << 14) | (1 << 7)) << 11) | (23 << 4) | 11)
        h = avb.parse_boot_header_bytes(avb.make_boot_image(b"r"))
        self.assertEqual((h.os_version, h.os_patch_level, h.os_version_raw), ("", "", 0))

    def test_every_header_byte_flip_never_crashes(self):
        good = avb.make_boot_image(RAMDISK, b"kernel", cmdline="a=b")
        for i in range(1584):
            b = bytearray(good)
            b[i] ^= 0xFF
            try:
                avb.parse_boot_header_bytes(bytes(b), len(b))
            except avb.AvbError:
                pass


class SimulatedDeviceShapeTest(TmpCase):
    """DESIGN.md §3 的形状：init_boot（v4 + 未签名 footer）+ 顶层 vbmeta 内嵌它的 hash 描述符。"""

    def test_stock_then_replaced_init_boot(self):
        boot = self.init_boot()
        inner, _ = avb.read_image_vbmeta(boot)
        top_path = self.write("vbmeta.img", avb.make_vbmeta([avb.find_hash_descriptor(inner, "init_boot")]))
        top, top_blob = avb.read_image_vbmeta(top_path)
        desc = avb.find_hash_descriptor(top, "init_boot")
        self.assertTrue(avb.verify_hash_descriptor(desc, boot))
        digest = avb.vbmeta_digest([top_blob])
        # 换掉 ramdisk 的 init_boot（没有 footer 的裸镜像）与原厂描述符不符
        other = self.write("init_boot.psl.img", avb.make_boot_image(RAMDISK + b"psl", pad_to=PART))
        self.assertFalse(avb.verify_hash_descriptor(desc, other))
        # flags=2 的副本：描述符不变，digest 变了
        disabled = self.write("vbmeta.disabled.img", avb.set_flags(top_path.read_bytes(), 2))
        vb2, blob2 = avb.read_image_vbmeta(disabled)
        self.assertEqual(vb2.flags, 2)
        self.assertEqual(vb2.descriptors, top.descriptors)
        self.assertNotEqual(avb.vbmeta_digest([blob2]), digest)
        self.assertEqual(os.path.getsize(str(disabled)), 65536)


if __name__ == "__main__":
    unittest.main()
