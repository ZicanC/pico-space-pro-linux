"""psl/lp.py（liblp super 元数据）的单元测试：不需要 docker，几秒钟。
与 AOSP lpmake/lpdump/lpunpack 的交叉验证在 provision/tests/lp-crosscheck.sh。"""
import contextlib
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import lp  # noqa: E402

MIB = 1024 * 1024
P0 = 12288                       # 槽 0 主元数据
B0 = 12288 + 3 * 65536           # 槽 0 备份元数据（3 槽、每槽 65536）


def flip(path, offset):
    with open(path, "r+b") as f:
        f.seek(offset)
        b = f.read(1)
        f.seek(offset)
        f.write(bytes([b[0] ^ 0xFF]))


def rd(path, n=-1):
    with open(path, "rb") as f:
        return f.read(n)


def sample(virtual_ab=True, size=64 * MIB):
    md = lp.new_metadata(size, virtual_ab=virtual_ab, groups=[("g_a", 16 * MIB), ("g_b", 16 * MIB)])
    md.add_partition("sys_a", 1 * MIB, "g_a", lp.ATTR_READONLY)
    md.add_partition("psl_root0", 2 * MIB)
    md.add_partition("sys_b", 0, "g_b", lp.ATTR_READONLY)
    return md


class LpTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.d = Path(self._tmp.name)

    def img(self, md, name="super.img", images=None):
        p = str(self.d / name)
        lp.write_image(p, md, images or {})
        return p

    def blob(self, name, data):
        p = str(self.d / name)
        with open(p, "wb") as f:
            f.write(data)
        return p


class FormatTest(LpTestCase):
    def test_struct_sizes_and_offsets(self):
        g = lp.Geometry(65536, 3, 4096)
        self.assertEqual(lp.primary_metadata_offset(g, 0), 12288)
        self.assertEqual(lp.primary_metadata_offset(g, 2), 12288 + 2 * 65536)
        self.assertEqual(lp.backup_metadata_offset(g, 0), 12288 + 3 * 65536)
        self.assertEqual(lp.backup_metadata_offset(g, 1), 12288 + 4 * 65536)
        self.assertEqual(lp.total_metadata_size(65536, 3), 4096 + (4096 + 65536 * 3) * 2)
        self.assertEqual(lp.SECTOR, 512)

    def test_geometry_block(self):
        raw = lp.serialize_geometry(lp.Geometry(65536, 3, 4096))
        self.assertEqual(len(raw), 4096)
        magic, size = struct.unpack_from("<II", raw)
        self.assertEqual((magic, size), (0x616C4467, 52))
        self.assertEqual(struct.unpack_from("<III", raw, 40), (65536, 3, 4096))
        zeroed = raw[:8] + bytes(32) + raw[40:52]
        self.assertEqual(hashlib.sha256(zeroed).digest(), raw[8:40])
        self.assertFalse(any(raw[52:]))

    def test_new_metadata_first_logical_sector(self):
        # liblp Init：4096 + 2*4096 + 65536*3*2 = 405504 → 向上到 1 MiB
        md = lp.new_metadata(64 * MIB)
        self.assertEqual(md.super_device.first_logical_sector, 2048)
        self.assertEqual([g.name for g in md.groups], ["default"])
        self.assertEqual((md.major, md.minor, md.header_flags), (10, 2, lp.HEADER_FLAG_VIRTUAL_AB_DEVICE))
        # 元数据区超过 1 MiB → 2 MiB
        md = lp.new_metadata(64 * MIB, metadata_max_size=262144, metadata_slots=3)
        self.assertEqual(md.super_device.first_logical_sector * 512, 2 * MIB)
        # 对齐 4096：405504 本身就是 4096 的倍数
        md = lp.new_metadata(64 * MIB, alignment=4096)
        self.assertEqual(md.super_device.first_logical_sector * 512, 405504)
        # metadata_max_size 向上取整到扇区
        md = lp.new_metadata(64 * MIB, metadata_max_size=1000)
        self.assertEqual(md.geometry.metadata_max_size, 1024)

    def test_new_metadata_rejects_bad_parameters(self):
        for kw in (dict(metadata_slots=0), dict(metadata_max_size=100), dict(logical_block_size=1000),
                   dict(alignment=1000), dict(super_name="x" * 37)):
            with self.assertRaises(lp.LpError, msg=str(kw)):
                lp.new_metadata(64 * MIB, **kw)
        with self.assertRaises(lp.LpError):
            lp.new_metadata(64 * MIB + 1)             # 不是块的整数倍
        with self.assertRaises(lp.LpError):
            lp.new_metadata(MIB)                      # 放不下元数据 + 一个块
        with self.assertRaises(lp.LpError):
            lp.new_metadata(0)

    def test_header_v10_0_is_128_bytes(self):
        md = sample(virtual_ab=False)
        blob = lp.serialize_metadata(md)
        magic, major, minor, header_size = struct.unpack_from("<IHHI", blob)
        self.assertEqual((magic, major, minor, header_size), (0x414C5030, 10, 0, 128))
        tables_size = struct.unpack_from("<I", blob, 44)[0]
        self.assertEqual(len(blob), 128 + tables_size)
        self.assertEqual(tables_size, 3 * 52 + 2 * 24 + 3 * 48 + 64)
        # 表描述符：分区 @0，extent 紧随其后，再是组、块设备
        desc = struct.unpack_from("<12I", blob, 80)
        self.assertEqual(desc, (0, 3, 52, 156, 2, 24, 204, 3, 48, 348, 1, 64))

    def test_header_v10_2_is_256_bytes_with_flags(self):
        blob = lp.serialize_metadata(sample(virtual_ab=True))
        _magic, major, minor, header_size = struct.unpack_from("<IHHI", blob)
        self.assertEqual((major, minor, header_size), (10, 2, 256))
        self.assertEqual(struct.unpack_from("<I", blob, 128)[0], lp.HEADER_FLAG_VIRTUAL_AB_DEVICE)
        self.assertFalse(any(blob[132:256]))
        self.assertEqual(len(blob), 668)              # 与 lpmake 对同样输入的 "Metadata size" 相同

    def test_checksums_follow_liblp_rules(self):
        blob = lp.serialize_metadata(sample())
        header_size = struct.unpack_from("<I", blob, 8)[0]
        header = bytearray(blob[:header_size])
        stored = bytes(header[12:44])
        header[12:44] = bytes(32)
        self.assertEqual(hashlib.sha256(bytes(header)).digest(), stored)
        self.assertEqual(hashlib.sha256(blob[header_size:]).digest(), blob[48:80])

    def test_minor_version_upgrades(self):
        md = lp.new_metadata(64 * MIB, virtual_ab=False)
        self.assertEqual(lp.effective_minor(md), 0)
        md.add_partition("a", MIB, attributes=lp.ATTR_UPDATED)
        self.assertEqual(lp.effective_minor(md), 1)
        self.assertEqual(struct.unpack_from("<I", lp.serialize_metadata(md), 8)[0], 128)
        self.assertEqual(lp.read_metadata(self.img(md)).minor, 1)
        md.header_flags = lp.HEADER_FLAG_VIRTUAL_AB_DEVICE
        self.assertEqual(lp.effective_minor(md), 2)
        self.assertEqual(struct.unpack_from("<I", lp.serialize_metadata(md), 8)[0], 256)

    def test_name_field_may_use_all_36_bytes(self):
        md = lp.new_metadata(64 * MIB)
        name = "n" * 36
        md.add_partition(name, MIB)
        self.assertEqual(lp.read_metadata(self.img(md)).find(name).size, MIB)


class RoundTripTest(LpTestCase):
    def test_round_trip_all_slots(self):
        for vab in (False, True):
            md = sample(vab)
            p = self.img(md)
            for slot in range(3):
                got = lp.read_metadata(p, slot)
                self.assertEqual(got, md)
                self.assertEqual(got.source, "primary")
                self.assertEqual(got.warnings, [])
                self.assertEqual(got.table(), md.table())
            self.assertEqual(lp.read_geometry(p), md.geometry)

    def test_read_from_file_object(self):
        md = sample()
        p = self.img(md)
        with open(p, "rb") as f:
            self.assertEqual(lp.read_metadata(f, 1), md)
            self.assertEqual(lp.read_geometry(f), md.geometry)
            self.assertFalse(f.closed)
        buf = io.BytesIO(rd(p, 2 * MIB))
        self.assertEqual(lp.read_metadata(buf), md)

    def test_table_and_queries(self):
        md = sample()
        self.assertEqual(md.table(), [
            ("sys_a", 1, "g_a", MIB, ((2048, 0, 2048, 0),)),
            ("psl_root0", 0, "default", 2 * MIB, ((4096, 0, 4096, 0),)),
            ("sys_b", 1, "g_b", 0, ()),
        ])
        self.assertEqual([r[0] for r in md.table(sort=True)], ["psl_root0", "sys_a", "sys_b"])
        self.assertIsNone(md.find("nope"))
        self.assertEqual(md.find("sys_a").group_name, "g_a")
        self.assertEqual(md.partition_size("psl_root0"), 2 * MIB)
        self.assertEqual(md.used_sectors(), 6144)
        self.assertEqual(md.byte_ranges("psl_root0"), [(2 * MIB, 2 * MIB)])
        self.assertEqual(md.byte_ranges("sys_b"), [])
        self.assertEqual(md.free_regions(), [(8192, 64 * 2048 - 8192)])
        self.assertEqual(md.free_bytes(), 60 * MIB)
        with self.assertRaises(lp.LpError):
            md.partition_size("nope")

    def test_copy_is_deep(self):
        md = sample()
        c = md.copy()
        self.assertEqual(c, md)
        c.resize_partition("psl_root0", 4 * MIB)
        c.add_partition("x", MIB)
        self.assertEqual(md.partition_size("psl_root0"), 2 * MIB)
        self.assertIsNone(md.find("x"))
        self.assertNotEqual(c.table(), md.table())

    def test_metadata_slot_digests(self):
        md = sample()
        p = self.img(md)
        want = hashlib.sha256(lp.serialize_metadata(md)).hexdigest()
        self.assertEqual(lp.metadata_slot_digests(p), [want] * 3)
        md2 = md.copy()
        md2.add_partition("psl_var0", MIB)
        lp.write_metadata(p, md2, slots=[1])
        d = lp.metadata_slot_digests(p)
        self.assertEqual((d[0], d[2]), (want, want))
        self.assertEqual(d[1], hashlib.sha256(lp.serialize_metadata(md2)).hexdigest())
        flip(p, P0)                                   # 头坏了 → 算整个槽，仍然给出 3 个值
        self.assertEqual(len(lp.metadata_slot_digests(p)), 3)
        self.assertNotEqual(lp.metadata_slot_digests(p)[0], want)


class CorruptionTest(LpTestCase):
    def test_primary_header_corrupt_falls_back_to_backup(self):
        for vab, off in ((True, 200), (True, 20), (False, 100)):
            md = sample(vab)
            p = self.img(md)
            flip(p, P0 + off)
            got = lp.read_metadata(p, 0)
            self.assertEqual(got.source, "backup")
            self.assertEqual(got, md)
            self.assertTrue(any("改用备份" in w for w in got.warnings))
            self.assertEqual(lp.read_metadata(p, 1).source, "primary")

    def test_primary_tables_corrupt_falls_back_to_backup(self):
        md = sample()
        p = self.img(md)
        flip(p, P0 + 256 + 3)
        got = lp.read_metadata(p)
        self.assertEqual((got.source, got.table()), ("backup", md.table()))

    def test_both_copies_corrupt_raises(self):
        p = self.img(sample())
        flip(p, P0 + 256 + 3)
        flip(p, B0 + 256 + 3)
        with self.assertRaises(lp.LpError):
            lp.read_metadata(p, 0)
        self.assertEqual(lp.read_metadata(p, 1).source, "primary")    # 其它槽不受影响

    def test_geometry_fallback_and_failure(self):
        md = sample()
        p = self.img(md)
        flip(p, 4096 + 44)
        self.assertEqual(lp.read_geometry(p), md.geometry)
        got = lp.read_metadata(p)
        self.assertEqual(got, md)
        self.assertTrue(any("几何区" in w for w in got.warnings))
        flip(p, 8192 + 44)
        with self.assertRaises(lp.LpError):
            lp.read_geometry(p)
        with self.assertRaises(lp.LpError):
            lp.read_metadata(p)

    def test_not_a_super_image(self):
        p = self.blob("junk.img", os.urandom(100000))
        with self.assertRaises(lp.LpError):
            lp.read_metadata(p)
        with self.assertRaises(lp.LpError):
            lp.read_metadata(self.blob("short.img", b"abc"))

    def _craft(self, mutate):
        """改 sample() 序列化后的表/头，重算两级校验和，写进主、备两份。mutate(header, tables) 就地修改。"""
        md = sample()
        p = self.img(md)
        blob = lp.serialize_metadata(md)
        header, tables = bytearray(blob[:256]), bytearray(blob[256:])
        mutate(header, tables)
        header[48:80] = hashlib.sha256(bytes(tables)).digest()
        header[12:44] = bytes(32)
        header[12:44] = hashlib.sha256(bytes(header)).digest()
        with open(p, "r+b") as f:
            for off in (P0, B0):
                f.seek(off)
                f.write(bytes(header) + bytes(tables))
        return p

    def test_crafted_image_without_mutation_is_valid(self):
        self.assertEqual(lp.read_metadata(self._craft(lambda h, t: None)), sample())

    def test_out_of_bounds_indices_rejected(self):
        # 表内偏移：分区 @0（52 字节/项），extent @156，组 @204，块设备 @348
        cases = {
            "group_index 越界": lambda h, t: struct.pack_into("<I", t, 48, 3),
            "extent 列表越界": lambda h, t: struct.pack_into("<I", t, 44, 5),
            "first_extent_index 越界": lambda h, t: struct.pack_into("<I", t, 40, 2),
            "first+num 溢出": lambda h, t: struct.pack_into("<II", t, 40, 0xFFFFFFFF, 2),
            "extent 的块设备下标越界": lambda h, t: struct.pack_into("<I", t, 156 + 20, 1),
            "未知属性位": lambda h, t: struct.pack_into("<I", t, 36, 0x10),
            "表偏移超出 tables_size": lambda h, t: struct.pack_into("<I", h, 92, 10000),
            "表项数超出 tables_size": lambda h, t: struct.pack_into("<I", h, 84, 1000),
            "表项大小不对": lambda h, t: struct.pack_into("<I", h, 88, 48),
            "tables_size 超过 metadata_max_size": lambda h, t: struct.pack_into("<I", h, 44, 70000),
            "没有块设备": lambda h, t: struct.pack_into("<I", h, 120, 0),
            "元数据区与数据区重叠": lambda h, t: struct.pack_into("<Q", t, 348, 16),
            "主版本不对": lambda h, t: struct.pack_into("<H", h, 4, 11),
            "次版本太新": lambda h, t: struct.pack_into("<H", h, 6, 3),
            "header_size 与版本不符": lambda h, t: struct.pack_into("<I", h, 8, 128),
            "魔数不对": lambda h, t: struct.pack_into("<I", h, 0, 0x12345678),
        }
        for what, mutate in cases.items():
            with self.subTest(what):
                with self.assertRaises(lp.LpError):
                    lp.read_metadata(self._craft(mutate))

    def test_v1_attributes_rejected_in_v10_0(self):
        md = sample(virtual_ab=False)
        blob = bytearray(lp.serialize_metadata(md))
        struct.pack_into("<I", blob, 128 + 36, lp.ATTR_UPDATED)      # 10.0 的头里出现 10.1 才有的属性
        blob[48:80] = hashlib.sha256(bytes(blob[128:])).digest()
        blob[12:44] = bytes(32)
        blob[12:44] = hashlib.sha256(bytes(blob[:128])).digest()
        with self.assertRaises(lp.LpError):
            lp.parse_metadata_blob(md.geometry, bytes(blob))


class AllocationTest(LpTestCase):
    def test_first_fit_and_alignment(self):
        md = lp.new_metadata(64 * MIB)
        a = md.add_partition("a", 1)                  # 向上取整到一个逻辑块
        self.assertEqual(a.size, 4096)
        self.assertEqual(a.extents[0].as_tuple(), (8, lp.TARGET_LINEAR, 2048, 0))
        b = md.add_partition("b", MIB + 1)
        self.assertEqual(b.size, MIB + 4096)
        self.assertEqual(b.extents[0].target_data, 4096)             # 下一个 1 MiB 边界，而不是紧跟 a
        self.assertEqual(md.free_regions()[0], (8192, 64 * 2048 - 8192))   # b 之后对齐到 4 MiB
        z = md.add_partition("z", 0)
        self.assertEqual((z.size, z.extents), (0, []))
        for p in md.partitions:
            for e in p.extents:
                self.assertEqual(e.target_data * 512 % MIB, 0)
                self.assertEqual(e.num_sectors % 8, 0)

    def test_alignment_offset_is_stored_but_not_used(self):
        """现在的 liblp 分配时不看 alignment_offset（AlignSector / Init 只用 alignment）：这个字段只存进表里。
        回归：以前 lp.py 把它加进了 first_logical_sector 和每段的起点（2056 / 10248），与 liblp（2048 / 10240）不同。"""
        md = lp.new_metadata(64 * MIB, alignment=MIB, alignment_offset=4096)
        self.assertEqual(md.block_devices[0].alignment_offset, 4096)
        self.assertEqual(md.block_devices[0].first_logical_sector, 2048)
        md.add_partition("a", 3 * MIB + 4096)
        md.add_partition("b", MIB)
        self.assertEqual(md.find("a").extents[0].target_data, 2048)
        self.assertEqual(md.find("b").extents[0].target_data, 10240)
        plain = lp.new_metadata(64 * MIB, alignment=MIB)
        plain.add_partition("a", 3 * MIB + 4096)
        plain.add_partition("b", MIB)
        self.assertEqual([r[4] for r in md.table()], [r[4] for r in plain.table()])
        back = lp.parse_metadata_blob(md.geometry, lp.serialize_metadata(md))
        self.assertEqual(back.block_devices[0].alignment_offset, 4096)
        with self.assertRaises(lp.LpError):
            lp.new_metadata(64 * MIB, alignment_offset=100)

    def test_alignment_4k(self):
        md = lp.new_metadata(64 * MIB, alignment=4096)
        a = md.add_partition("a", 4096)
        b = md.add_partition("b", 4096)
        self.assertEqual(b.extents[0].target_data, a.extents[0].end_sector)

    def test_grow_extends_misaligned_tail_and_merges(self):
        md = lp.new_metadata(64 * MIB)
        a = md.add_partition("a", MIB + 4096)
        md.resize_partition("a", 3 * MIB)             # 先用掉到下一个对齐点的空当，再接着往后，合并成一段
        self.assertEqual([e.as_tuple() for e in a.extents], [(6144, 0, 2048, 0)])
        md.resize_partition("a", 3 * MIB)             # 大小不变：无操作
        self.assertEqual(a.size, 3 * MIB)

    def test_grow_with_neighbour_fragments(self):
        md = lp.new_metadata(64 * MIB)
        a = md.add_partition("a", MIB)
        md.add_partition("b", MIB)
        md.resize_partition("a", 2 * MIB)
        self.assertEqual([e.as_tuple() for e in a.extents], [(2048, 0, 2048, 0), (2048, 0, 6144, 0)])
        self.assertEqual(md.byte_ranges("a"), [(MIB, MIB), (3 * MIB, MIB)])

    def test_shrink(self):
        md = lp.new_metadata(64 * MIB)
        a = md.add_partition("a", MIB)
        md.add_partition("b", MIB)
        md.resize_partition("a", 3 * MIB)             # 两段：1 MiB + 2 MiB
        md.resize_partition("a", 2 * MIB + 4096)      # 裁最后一段
        self.assertEqual([e.num_sectors for e in a.extents], [2048, 2056])
        md.resize_partition("a", MIB)                 # 正好去掉最后一段
        self.assertEqual([e.as_tuple() for e in a.extents], [(2048, 0, 2048, 0)])
        md.resize_partition("a", 100)
        self.assertEqual(a.size, 4096)
        md.resize_partition("a", 0)
        self.assertEqual(a.extents, [])
        self.assertEqual(md.free_bytes(), 62 * MIB)

    def test_fragmentation_remove_b_then_larger_d(self):
        md = lp.new_metadata(64 * MIB)
        md.add_partition("A", 2 * MIB)
        md.add_partition("B", 2 * MIB)
        md.add_partition("C", 2 * MIB)
        before = md.table()
        md.remove_partition("B")
        self.assertEqual(md.free_regions()[0], (2048 + 4096, 4096))
        d = md.add_partition("D", 5 * MIB)
        self.assertEqual([e.as_tuple() for e in d.extents], [(4096, 0, 6144, 0), (6144, 0, 14336, 0)])
        self.assertEqual(md.byte_ranges("D"), [(3 * MIB, 2 * MIB), (7 * MIB, 3 * MIB)])
        self.assertEqual(md.partition_size("D"), 5 * MIB)
        # 写出再读回，D 的内容跨两段也对
        data = os.urandom(5 * MIB)
        p = self.img(md, images={"D": self.blob("d.bin", data)})
        got = lp.read_metadata(p)
        self.assertEqual(got.table(), md.table())
        lp.read_partition(p, got, "D", str(self.d / "d.out"))
        self.assertEqual(rd(str(self.d / "d.out")), data)
        with open(p, "rb") as f:
            f.seek(3 * MIB)
            self.assertEqual(f.read(2 * MIB), data[:2 * MIB])
            f.seek(7 * MIB)
            self.assertEqual(f.read(3 * MIB), data[2 * MIB:])
        # 删掉 D、放回 B → 与最初完全相同（顺序不同，所以按名字排序比较）
        md.remove_partition("D")
        md.add_partition("B", 2 * MIB)
        self.assertEqual(md.table(sort=True), sorted(before))

    def test_not_enough_space_is_atomic(self):
        md = lp.new_metadata(8 * MIB)                 # 数据区 1 MiB..8 MiB
        md.add_partition("a", 3 * MIB)
        before = md.table()
        with self.assertRaises(lp.LpError) as cm:
            md.add_partition("big", 5 * MIB)
        self.assertIn("Not enough free space to expand partition: big", str(cm.exception))
        self.assertEqual(md.table(), before)
        with self.assertRaises(lp.LpError):
            md.resize_partition("a", 8 * MIB)
        self.assertEqual(md.table(), before)
        md.add_partition("fits", 4 * MIB)
        self.assertEqual(md.free_bytes(), 0)
        self.assertEqual(md.free_regions(), [])

    def test_group_limits(self):
        md = lp.new_metadata(64 * MIB, groups=[("g", 4 * MIB)])
        md.add_partition("a", 3 * MIB, "g")
        with self.assertRaises(lp.LpError) as cm:
            md.add_partition("b", 2 * MIB, "g")
        self.assertIn("is part of group g which does not have enough space free", str(cm.exception))
        self.assertIsNone(md.find("b"))
        md.add_partition("b", MIB, "g")               # 正好用满
        with self.assertRaises(lp.LpError):
            md.resize_partition("a", 3 * MIB + 4096)
        with self.assertRaises(lp.LpError):
            md.add_partition("c", 4096, "g")
        md.add_partition("zero", 0, "g")              # 0 字节不占额度
        md.add_partition("free", 20 * MIB)            # default 组不限
        md.resize_partition("a", MIB)                 # 缩小总是可以
        md.add_partition("c", 2 * MIB, "g")
        self.assertEqual(md.group_size("g"), 4 * MIB)
        with self.assertRaises(lp.LpError) as cm:
            md.add_partition("x", MIB, "nogroup")
        self.assertIn("Could not find partition group", str(cm.exception))

    def test_remove(self):
        md = sample()
        md.remove_partition("sys_a")
        self.assertIsNone(md.find("sys_a"))
        self.assertEqual(md.free_regions()[0], (2048, 2048))
        with self.assertRaises(lp.LpError):
            md.remove_partition("sys_a")
        with self.assertRaises(lp.LpError):
            md.resize_partition("sys_a", MIB)

    def test_name_validation(self):
        md = lp.new_metadata(64 * MIB)
        for bad in ("", "a b", "a/b", "名字", "x" * 37, "a.b", "a\0b", None, 5):
            with self.subTest(bad):
                with self.assertRaises(lp.LpError):
                    md.add_partition(bad, MIB)
        md.add_partition("ok_Name-1", MIB)
        md.add_partition("x" * 36, MIB)
        with self.assertRaises(lp.LpError) as cm:
            md.add_partition("ok_Name-1", MIB)
        self.assertIn("duplicat", str(cm.exception))
        with self.assertRaises(lp.LpError):
            md.add_partition("neg", -1)
        with self.assertRaises(lp.LpError):
            md.add_partition("attr", MIB, attributes=0x100)
        self.assertEqual(len(md.partitions), 2)
        with self.assertRaises(lp.LpError):
            md.add_group("default")

    def test_zero_extent_is_not_allocated_space(self):
        md = lp.new_metadata(64 * MIB)
        p = md.add_partition("z", 0)
        p.extents.append(lp.Extent(2048, lp.TARGET_ZERO, 0, 0))
        self.assertEqual(md.used_sectors(), 0)
        self.assertEqual(md.free_bytes(), 63 * MIB)
        got = lp.read_metadata(self.img(md))
        self.assertEqual(got.find("z").extents[0].target_type, lp.TARGET_ZERO)
        self.assertEqual(got.partition_size("z"), MIB)
        with self.assertRaises(lp.LpError):
            got.byte_ranges("z")
        lp.read_partition(self.img(md), got, "z", str(self.d / "z.out"))
        self.assertEqual(os.path.getsize(str(self.d / "z.out")), MIB)


class WriteTest(LpTestCase):
    def test_slot_handling(self):
        md = sample()
        p = self.img(md)
        md2 = md.copy()
        md2.add_partition("psl_home", MIB)
        lp.write_metadata(p, md2, slots=[1])
        self.assertIsNone(lp.read_metadata(p, 0).find("psl_home"))
        self.assertIsNotNone(lp.read_metadata(p, 1).find("psl_home"))
        self.assertIsNone(lp.read_metadata(p, 2).find("psl_home"))
        # 备份副本也写了：弄坏槽 1 的主副本后仍读到新表
        flip(p, P0 + 65536 + 30)
        got = lp.read_metadata(p, 1)
        self.assertEqual((got.source, got.table()), ("backup", md2.table()))
        lp.write_metadata(p, md2)                     # None = 全部槽
        for s in range(3):
            self.assertEqual(lp.read_metadata(p, s).table(), md2.table())
        for bad in (3, -1, "0"):
            with self.assertRaises(lp.LpError):
                lp.read_metadata(p, bad)
        with self.assertRaises(lp.LpError):
            lp.write_metadata(p, md2, slots=[3])

    def test_add_then_remove_restores_bytes(self):
        md = sample()
        p = self.img(md)
        before = rd(p, 2 * MIB)
        cur = lp.read_metadata(p)
        cur.add_partition("psl_var0", 3 * MIB)
        cur.add_partition("psl_var1", 3 * MIB)
        lp.write_metadata(p, cur)
        self.assertNotEqual(rd(p, 2 * MIB), before)
        cur = lp.read_metadata(p)
        cur.remove_partition("psl_var1")
        cur.remove_partition("psl_var0")
        lp.write_metadata(p, cur)
        self.assertEqual(rd(p, 2 * MIB), before)

    def test_write_refuses_geometry_mismatch_and_bad_tables(self):
        md = sample()
        p = self.img(md)
        other = lp.new_metadata(64 * MIB, metadata_slots=2)
        with self.assertRaises(lp.LpError):
            lp.write_metadata(p, other)
        bad = md.copy()
        bad.find("psl_root0").extents[0].target_data = 2048          # 与 sys_a 重叠
        with self.assertRaises(lp.LpError):
            lp.write_metadata(p, bad)
        bad = md.copy()
        bad.find("psl_root0").extents[0].num_sectors = 64 * 2048     # 越过设备末尾
        with self.assertRaises(lp.LpError):
            lp.write_metadata(p, bad)
        bad = md.copy()
        bad.find("psl_root0").extents[0].target_data = 8             # 落在元数据区里
        with self.assertRaises(lp.LpError):
            lp.write_metadata(p, bad)
        bad = md.copy()
        bad.find("psl_root0").group_name = "gone"
        with self.assertRaises(lp.LpError):
            lp.write_metadata(p, bad)
        self.assertEqual(lp.read_metadata(p), md)     # 都没有写进去

    def test_metadata_too_large_for_slot(self):
        md = lp.new_metadata(64 * MIB, metadata_max_size=1024, alignment=4096)
        for i in range(12):                           # 256 + 48 + 64 + 12 * 76 > 1024
            md.add_partition("p%d" % i, 4096)
        with self.assertRaises(lp.LpError) as cm:
            self.img(md)
        self.assertIn("too large", str(cm.exception))

    def test_sparse_write_keeps_file_small(self):
        md = lp.new_metadata(8 * 1024 * MIB)          # 8 GiB 的 super
        md.add_partition("big", 6 * 1024 * MIB)
        md.add_partition("tail", 4 * MIB)
        # 源文件：4 GiB 稀疏，开头和 3 GiB 处各有一小段数据
        src = str(self.d / "src.bin")
        with open(src, "wb") as f:
            f.write(b"HEAD" * 1024)
            f.seek(3 * 1024 * MIB)
            f.write(b"MID!" * 1024)
        os.truncate(src, 4 * 1024 * MIB)
        tail = self.blob("tail.bin", b"\xaa" * 10000)
        p = self.img(md, images={"big": src, "tail": tail})
        st = os.stat(p)
        self.assertEqual(st.st_size, 8 * 1024 * MIB)
        self.assertLess(st.st_blocks * 512, 16 * MIB)
        got = lp.read_metadata(p)
        off = got.byte_ranges("big")[0][0]
        with open(p, "rb") as f:
            f.seek(off)
            self.assertEqual(f.read(4096), b"HEAD" * 1024)
            f.seek(off + 3 * 1024 * MIB)
            self.assertEqual(f.read(4096), b"MID!" * 1024)
        out = str(self.d / "big.out")
        self.assertEqual(lp.read_partition(p, got, "big", out), 6 * 1024 * MIB)
        self.assertEqual(os.path.getsize(out), 6 * 1024 * MIB)
        self.assertLess(os.stat(out).st_blocks * 512, 16 * MIB)
        with open(out, "rb") as f:
            f.seek(3 * 1024 * MIB)
            self.assertEqual(f.read(4096), b"MID!" * 1024)

    def test_write_partition_overwrites_and_zeroes(self):
        md = lp.new_metadata(64 * MIB)
        md.add_partition("a", 3 * MIB)
        md.add_partition("b", MIB)
        first = os.urandom(3 * MIB)
        p = self.img(md, images={"a": self.blob("a1.bin", first), "b": self.blob("b.bin", b"B" * MIB)})
        second = os.urandom(4096) + bytes(2 * MIB)    # 后面是零：必须把原来的数据盖掉
        self.assertEqual(lp.write_partition(p, md, "a", self.blob("a2.bin", second)), len(second))
        out = str(self.d / "a.out")
        lp.read_partition(p, md, "a", out)
        got = rd(out)
        self.assertEqual(got[:len(second)], second)
        self.assertEqual(got[len(second):], first[len(second):])     # 镜像之后的部分不动（同 fastboot flash）
        lp.read_partition(p, md, "b", out)
        self.assertEqual(rd(out), b"B" * MIB)
        with self.assertRaises(lp.LpError):
            lp.write_partition(p, md, "b", self.blob("big.bin", bytes(MIB + 1)))
        with self.assertRaises(lp.LpError):
            lp.write_partition(p, md, "nope", self.blob("x.bin", b"x"))
        with self.assertRaises(lp.LpError):
            self.img(md, "bad.img", images={"b": self.blob("big2.bin", b"x" * (MIB + 1))})
        with self.assertRaises(lp.LpError):
            self.img(md, "bad.img", images={"nope": None})

    def test_zero_ranges(self):
        md = lp.new_metadata(64 * MIB)
        md.add_partition("a", 2 * MIB)
        md.add_partition("b", MIB)
        empty = rd(self.img(md, "empty.img"))
        p = self.img(md, images={"a": self.blob("a.bin", os.urandom(2 * MIB - 5))})
        self.assertNotEqual(rd(p), empty)
        lp.zero_ranges(p, md.byte_ranges("a") + md.byte_ranges("b"))
        self.assertEqual(rd(p), empty)

    def test_create_super(self):
        p = str(self.d / "c.img")
        md = lp.create_super(p, 64 * MIB, virtual_ab=False, groups=[("g", 8 * MIB)],
                             partitions=[("a", MIB, "g", lp.ATTR_READONLY), ("b", 4096)])
        self.assertEqual(lp.read_metadata(p), md)
        self.assertEqual(md.minor, 0)
        self.assertEqual(os.path.getsize(p), 64 * MIB)
        md2 = lp.create_super(str(self.d / "c2.img"), md=md, images={"b": self.blob("b.bin", b"hi")})
        self.assertEqual(lp.read_metadata(str(self.d / "c2.img")), md2)
        with self.assertRaises(lp.LpError):
            lp.create_super(p)
        with self.assertRaises(lp.LpError):
            lp.create_super(p, 32 * MIB, md=md)


class CliTest(LpTestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = lp.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_dump_text_matches_lpdump_layout(self):
        p = self.img(sample())
        rc, out, _err = self.run_cli("dump", p, "--slot", "1")
        self.assertEqual(rc, 0)
        lines = out.splitlines()
        self.assertEqual(lines[:6], ["Slot 1:", "Metadata version: 10.2", "Metadata size: 668 bytes",
                                     "Metadata max size: 65536 bytes", "Metadata slot count: 3",
                                     "Header flags: virtual_ab_device"])
        self.assertIn("    0 .. 2047 linear super 2048", lines)
        self.assertIn("super: 4096 .. 8192: psl_root0 (4096 sectors)", lines)
        self.assertIn("  Attributes: readonly", lines)
        self.assertIn("  Maximum size: 16777216 bytes", lines)

    def test_dump_json(self):
        p = self.img(sample())
        rc, out, _err = self.run_cli("dump", p, "--json")
        self.assertEqual(rc, 0)
        d = json.loads(out)
        self.assertEqual(d["version"], "10.2")
        self.assertEqual([x["name"] for x in d["partitions"]], ["sys_a", "psl_root0", "sys_b"])
        self.assertEqual(d["partitions"][1]["extents"][0]["target_data"], 4096)
        self.assertEqual(d["free_bytes"], 60 * MIB)
        self.assertEqual(d["block_devices"][0]["first_logical_sector"], 2048)

    def test_dump_errors(self):
        rc, _out, err = self.run_cli("dump", self.blob("junk.img", bytes(20000)))
        self.assertEqual(rc, 1)
        self.assertIn("错误", err)
        rc, _out, _err = self.run_cli("dump", self.img(sample()), "--slot", "7")
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
