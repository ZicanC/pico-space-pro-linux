"""psl/simdev.py（模拟设备）和 provision/fake-fastboot 的单元测试：不需要 docker，没有真机。

假 fastboot 都是用子进程真的执行 provision/fake-fastboot（同一个解释器），环境变量 PSL_SIMDEV 指向临时目录里的
模拟设备（--small 布局；多数用 1 GiB 的 super，更快）。"""
import argparse
import contextlib
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from psl import avb, lp, simdev  # noqa: E402

MIB = 1024 * 1024
FASTBOOT = ROOT / "provision" / "fake-fastboot"
LOCKED_MSG = "FAILED (remote: 'Flashing is not allowed in Lock State')"


class Base(unittest.TestCase):
    SUPER = "1G"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="psl-simdev-test-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def make(self, name="dev", **kw):
        kw.setdefault("small", True)
        kw.setdefault("super_size", self.SUPER)
        kw.setdefault("unlocked", True)
        return simdev.create(self.tmp / name, "swan", **kw)

    def fb(self, dev, *args, env=None, check=None):
        """执行假 fastboot。返回 CompletedProcess（stdout / stderr 是文本）。check=True/False 断言成功/失败。"""
        e = dict(os.environ)
        e.pop("PSL_SIMDEV_FAULT", None)
        e.pop("ANDROID_SERIAL", None)
        if dev is not None:
            e["PSL_SIMDEV"] = str(dev.path if isinstance(dev, simdev.SimDevice) else dev)
        else:
            e.pop("PSL_SIMDEV", None)
        e.update(env or {})
        r = subprocess.run([sys.executable, str(FASTBOOT)] + [str(a) for a in args], env=e,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
        if check is True:
            self.assertEqual(r.returncode, 0, "fastboot %s 失败：%s" % (args, r.stderr))
        elif check is False:
            self.assertEqual(r.returncode, 1, "fastboot %s 应当失败：%s" % (args, r.stderr))
        return r

    def getvar(self, dev, name):
        r = self.fb(dev, "getvar", name, check=True)
        first = r.stderr.splitlines()[0]
        self.assertTrue(first.startswith(name + ": "), first)
        return first[len(name) + 2:]

    def image(self, name, size, label=None):
        return simdev.make_test_image(self.tmp / name, size, label or name.split(".")[0][:16])

    def psl_init_boot(self, dev):
        return simdev.make_fake_psl_init_boot(dev.kit_dir, self.tmp / "init_boot.psl.img")

    def log(self, dev):
        return simdev.load(dev.path).read_log()

    def state(self, dev):
        return json.loads((dev.path / "state.json").read_text())


# ---------------------------------------------------------------------------------------------
class LayoutTest(Base):
    def test_full_layout(self):
        lay = simdev.load_layout("swan")
        gpt = dict(lay["gpt"])
        self.assertEqual(gpt["boot_a"], 96 * MIB)
        self.assertEqual(gpt["init_boot_b"], 8 * MIB)
        self.assertEqual(gpt["vendor_boot_a"], 96 * MIB)
        self.assertEqual(gpt["dtbo_a"], 35 * MIB)
        self.assertEqual(gpt["recovery_b"], 100 * MIB)
        for n in ("vbmeta_a", "vbmeta_system_b", "vbmeta_vendor_a", "vbmeta_odm_b"):
            self.assertEqual(gpt[n], 64 * 1024)
        self.assertEqual((gpt["misc"], gpt["metadata"], gpt["persist"]), (1 * MIB, 16 * MIB, 32 * MIB))
        self.assertEqual(gpt["super"], 20 * 1024 * MIB)
        self.assertEqual(gpt["userdata"], 64 * MIB)
        self.assertEqual(lay["product"], "swan")
        sup = lay["super"]
        self.assertEqual([g[0] for g in sup["groups"]], ["qti_dynamic_partitions_a", "qti_dynamic_partitions_b"])
        self.assertEqual(sup["groups"][0][1], 20 * 1024 * MIB - 4 * MIB)
        sizes = dict((p[0], p[1]) for p in sup["partitions"])
        self.assertEqual(sizes["system_a"], 9541 * MIB)
        self.assertEqual(sizes["system_ext_a"], 1270 * MIB)
        self.assertEqual(sizes["product_a"], 2297 * MIB)
        self.assertEqual(sizes["vendor_a"], 631 * MIB)
        self.assertEqual(sizes["odm_a"], 277 * MIB)
        self.assertEqual(sizes["system_dlkm_a"], 51 * MIB)
        self.assertEqual(sizes["vendor_dlkm_a"], 47 * MIB)
        self.assertTrue(all(sizes[n] == 0 for n in sizes if n.endswith("_b")))
        self.assertTrue(all(p[3] == lp.ATTR_READONLY for p in sup["partitions"]))
        # 未在真机确认的字段都标出来了；dtbo 的大小来自公开镜像清单
        for key in ("product", "gpt:super", "group:qti_dynamic_partitions", "super"):
            self.assertIn(key, lay["unconfirmed"])
        self.assertNotIn("gpt:dtbo", lay["unconfirmed"])
        psl = lay["psl"]
        self.assertEqual([(p["name"], p["size"] // MIB) for p in psl["partitions"]],
                         [("psl_meta", 16), ("psl_home", 256), ("psl_var0", 256), ("psl_var1", 256),
                          ("psl_root0", 4096), ("psl_root1", 512)])
        self.assertEqual((psl["reserve_mib"], psl["default_root"], psl["group"]), (0, "lpx:psl_root0", "default"))
        # 完整布局放得下 Android + 全部 PSL 分区
        self.assertLess(sum(sizes.values()) + sum(p["size"] for p in psl["partitions"]), sup["groups"][0][1])

    def test_small_and_super_size(self):
        lay = simdev.load_layout("swan", small=True)
        self.assertEqual(dict(lay["gpt"])["super"], 6 * 1024 * MIB)
        sizes = dict((p[0], p[1]) for p in lay["super"]["partitions"])
        self.assertEqual(sizes["system_a"], 150 * MIB)           # 9541/64 向上取整到 1 MiB
        self.assertEqual(sizes["vendor_dlkm_a"], 1 * MIB)
        self.assertEqual(dict(lay["gpt"])["boot_a"], 96 * MIB)    # GPT 分区不缩
        self.assertEqual(lay["psl"]["partitions"][4]["size"], 4096 * MIB)
        tight = simdev.load_layout("swan", small=True, super_size="300M")
        self.assertEqual(dict(tight["gpt"])["super"], 300 * MIB)
        self.assertEqual(tight["super"]["groups"][0][1], 296 * MIB)
        self.assertEqual(simdev.parse_size("0x100000"), MIB)
        self.assertEqual(simdev.parse_size("2GiB"), 2048 * MIB)
        self.assertEqual(simdev.parse_size("64K"), 65536)
        with self.assertRaises(simdev.SimError):
            simdev.parse_size("lots")
        with self.assertRaises(simdev.SimError):
            simdev.load_layout("no-such-layout")

    def test_layout_file_has_only_structure(self):
        raw = json.loads((ROOT / "provision" / "layouts" / "swan.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["product"]["confirmed"], False)
        sup = [e for e in raw["gpt"]["partitions"] if e["name"] == "super"][0]
        self.assertEqual(sup["confirmed"], False)
        self.assertIn("lpdump", sup["note"])
        self.assertEqual(raw["super"]["groups"][0]["confirmed"], False)


class CreateTest(Base):
    def test_default_small_layout_and_determinism(self):
        """默认的 --small（6 GiB super）：两次创建 digest 相同；seek 与 scan 两种算法一致。"""
        a = simdev.create(self.tmp / "a", "swan", small=True)
        b = simdev.create(self.tmp / "b", "swan", small=True)
        da = a.digest()
        self.assertEqual(da, b.digest())
        self.assertEqual(a.part_digests(), b.part_digests())
        self.assertEqual(da, a.digest("scan"))
        if simdev.have_seek_data():
            self.assertEqual(da, a.digest("seek"))
        self.assertEqual(da, simdev.digest(a.path))
        self.assertEqual(a.gpt["super"], 6 * 1024 * MIB)
        self.assertEqual(os.path.getsize(a.super_path), 6 * 1024 * MIB)
        self.assertLess(os.stat(a.super_path).st_blocks * 512, 64 * MIB)       # 稀疏
        self.assertEqual(json.loads((a.path / "state.json").read_text()),
                         json.loads((b.path / "state.json").read_text()))
        self.assertEqual((a.path / "gpt.json").read_bytes(), (b.path / "gpt.json").read_bytes())
        for n in ("init_boot.img", "vbmeta.img", "SHA256SUMS"):
            self.assertEqual((a.kit_dir / n).read_bytes(), (b.kit_dir / n).read_bytes())
        # 默认是锁定的、在 bootloader、序列号是固定假值
        self.assertEqual((a.state["unlocked"], a.state["mode"], a.state["serial"]), (False, "bootloader", "PSLSIM0001"))
        # 6 GiB 的 small 设备放得下全部 PSL 分区（默认大小）
        psl = sum(p["size"] for p in a.layout()["psl"]["partitions"])
        self.assertGreater(a.metadata().free_bytes(), psl)

    def test_structure(self):
        dev = self.make()
        for sub in ("parts", "stock-kit", "host-state"):
            self.assertTrue((dev.path / sub).is_dir())
        for f in ("state.json", "gpt.json", "layout.json", "command.log"):
            self.assertTrue((dev.path / f).is_file())
        self.assertEqual(sorted(p.name[:-4] for p in dev.parts_dir.glob("*.img")), sorted(dev.gpt))
        for name, size in dev.gpt.items():
            self.assertEqual(os.path.getsize(dev.part_path(name)), size, name)
        self.assertTrue(all(dev.untouched().values()))
        self.assertIn("system_a", dev.untouched())
        self.assertIn("userdata", dev.untouched())
        # super：Virtual A/B，v10.2，3 个元数据槽，每槽内容相同
        md = lp.read_metadata(str(dev.super_path), 0)
        self.assertEqual((md.major, md.minor), (10, 2))
        self.assertEqual(md.header_flags & lp.HEADER_FLAG_VIRTUAL_AB_DEVICE, lp.HEADER_FLAG_VIRTUAL_AB_DEVICE)
        self.assertEqual(md.geometry.metadata_slot_count, 3)
        self.assertEqual(len(set(lp.metadata_slot_digests(str(dev.super_path)))), 1)
        table = dev.snapshot_table()
        self.assertEqual(table, md.table())
        self.assertEqual(simdev.snapshot_table(dev.path, sort=True), md.table(sort=True))
        names = [r[0] for r in table]
        self.assertEqual(len(names), 14)
        self.assertEqual(dict((r[0], r[3]) for r in table)["system_a"], 150 * MIB)
        self.assertEqual(dict((r[0], r[3]) for r in table)["system_b"], 0)
        self.assertEqual(dict((r[0], r[2]) for r in table)["vendor_b"], "qti_dynamic_partitions_b")
        self.assertEqual(dev.read_logical("system_a", 24), b"PSLSIM-LOGICAL:system_a\n")
        with open(dev.part_path("boot_b"), "rb") as f:
            self.assertEqual(f.read(20), b"PSLSIM-PART:boot_b\n\0")

    def test_stock_kit(self):
        dev = self.make()
        kit = dev.kit_dir
        sums = dict((l.split()[1], l.split()[0]) for l in (kit / "SHA256SUMS").read_text().splitlines())
        self.assertEqual(sorted(sums), ["init_boot.img", "vbmeta.img"])
        for n, h in sums.items():
            self.assertEqual(simdev.C.sha256_file(kit / n), h)
        h = avb.parse_boot_header(kit / "init_boot.img")
        self.assertEqual((h.version, h.kernel_size), (4, 0))
        self.assertGreater(h.ramdisk_size, 0)
        self.assertEqual(os.path.getsize(kit / "init_boot.img"), 8 * MIB)
        self.assertIsNotNone(avb.find_footer(kit / "init_boot.img"))
        blob = (kit / "vbmeta.img").read_bytes()
        self.assertEqual(len(blob), 65536)
        vb = avb.parse_vbmeta(blob)
        self.assertEqual((vb.algorithm, vb.flags), ("NONE", 0))
        desc = avb.find_hash_descriptor(vb, "init_boot")
        self.assertTrue(avb.verify_hash_descriptor(desc, kit / "init_boot.img"))
        self.assertEqual([c.partition_name for c in avb.find_chain_descriptors(vb)],
                         ["boot", "recovery", "vbmeta_system", "vbmeta_vendor", "vbmeta_odm"])
        self.assertIsNotNone(avb.find_hash_descriptor(vb, "dtbo"))
        self.assertIsNotNone(avb.find_hash_descriptor(vb, "vendor_boot"))
        for s in "ab":
            self.assertEqual(dev.part_path("init_boot_" + s).read_bytes(), (kit / "init_boot.img").read_bytes())
            self.assertEqual(dev.part_path("vbmeta_" + s).read_bytes(), blob)
        self.assertEqual(dev.state["trusted"]["vbmeta-sha256"], sums["vbmeta.img"])

    def test_existing_dir(self):
        dev = self.make()
        with self.assertRaises(simdev.SimError):
            self.make()
        d0 = dev.digest()
        self.fb(dev, "flash", "vbmeta", self.image("x.img", 65536), check=True)
        self.assertNotEqual(simdev.load(dev.path).digest(), d0)
        again = self.make(force=True)
        self.assertEqual(again.digest(), d0)
        self.assertEqual(again.read_log(), [])
        other = self.tmp / "other"
        other.mkdir()
        (other / "keep.txt").write_text("x")
        with self.assertRaises(simdev.SimError):
            simdev.create(other, "swan", small=True, force=True)
        self.assertTrue((other / "keep.txt").exists())
        with self.assertRaises(simdev.SimError):
            simdev.load(self.tmp / "missing")
        with self.assertRaises(simdev.SimError):
            self.make("tiny", super_size="64M")              # 放不下 Android 的逻辑分区

    def test_file_digest_methods_agree(self):
        p = self.tmp / "sparse.bin"
        with open(p, "wb") as f:
            f.truncate(40 * MIB + 12345)
            f.seek(3 * MIB + 17)
            f.write(b"hello")
            f.seek(5 * MIB)
            f.write(bytes(2 * MIB))                           # 写出来的零：有数据块但全零
            f.seek(20 * MIB - 3)
            f.write(b"straddle")                              # 跨 1 MiB 边界
            f.seek(40 * MIB + 12000)
            f.write(b"tail")                                  # 最后一个不满 1 MiB 的块
        scan = simdev.file_digest(p, "scan")
        self.assertEqual(simdev.file_digest(p), scan)
        if simdev.have_seek_data():
            self.assertEqual(simdev.file_digest(p, "seek"), scan)
        # 同样的逻辑内容、不同的空洞分布 → 摘要相同
        q = self.tmp / "dense.bin"
        q.write_bytes(p.read_bytes())
        self.assertEqual(simdev.file_digest(q, "scan"), scan)
        self.assertEqual(simdev.file_digest(q), scan)
        # 内容或长度变了 → 摘要不同
        with open(q, "r+b") as f:
            f.seek(30 * MIB)
            f.write(b"\x01")
        self.assertNotEqual(simdev.file_digest(q), scan)
        with open(p, "r+b") as f:
            f.truncate(40 * MIB + 12346)
        self.assertNotEqual(simdev.file_digest(p), scan)
        empty = self.tmp / "empty.bin"
        empty.write_bytes(b"")
        self.assertEqual(simdev.file_digest(empty, "scan"), simdev.file_digest(empty))

    def test_test_image_helpers(self):
        img = self.image("var.img", 8 * MIB, "psl-var")
        data = img.read_bytes()
        self.assertEqual(len(data), 8 * MIB)
        self.assertEqual(struct.unpack_from("<H", data, 1080)[0], 0xEF53)
        self.assertEqual(struct.unpack_from("<I", data, 1024 + 24)[0], 2)
        self.assertEqual(struct.unpack_from("<I", data, 1024 + 4)[0], 8 * MIB // 4096)
        self.assertEqual(simdev.fs_superblock(data[:4096]), {"type": "ext4", "block_size": 4096, "label": "psl-var"})
        self.assertIsNone(simdev.fs_superblock(bytes(4096)))
        erofs = bytearray(4096)
        struct.pack_into("<I", erofs, 1024, 0xE0F5E1E2)
        erofs[1024 + 12] = 12
        self.assertEqual(simdev.fs_superblock(bytes(erofs)), {"type": "erofs", "block_size": 4096})
        self.assertEqual(self.image("var2.img", 8 * MIB, "psl-var").read_bytes(), data)      # 确定
        with self.assertRaises(simdev.SimError):
            simdev.make_test_image(self.tmp / "bad.img", 5000, "x")

    def test_fake_psl_init_boot(self):
        dev = self.make()
        out = self.psl_init_boot(dev)
        h = avb.parse_boot_header(out)
        stock = avb.parse_boot_header(dev.kit_dir / "init_boot.img")
        self.assertEqual((h.version, h.os_version_raw), (4, stock.os_version_raw))
        self.assertEqual(os.path.getsize(out), 8 * MIB)
        rd, stock_rd = avb.boot_ramdisk(out), avb.boot_ramdisk(dev.kit_dir / "init_boot.img")
        self.assertTrue(rd.startswith(stock_rd))                  # 原厂 ramdisk 在前
        self.assertIn(simdev.PSL_MARKER, rd)
        self.assertNotIn(simdev.PSL_MARKER, stock_rd)
        self.assertIsNotNone(avb.find_footer(out))
        vb = avb.parse_vbmeta((dev.kit_dir / "vbmeta.img").read_bytes())
        self.assertFalse(avb.verify_hash_descriptor(avb.find_hash_descriptor(vb, "init_boot"), out))
        first = out.read_bytes()
        self.assertEqual(self.psl_init_boot(dev).read_bytes(), first)


# ---------------------------------------------------------------------------------------------
class FastbootBasicsTest(Base):
    def test_no_env(self):
        r = self.fb(None, "devices", check=False)
        self.assertIn("PSL_SIMDEV", r.stderr)
        r = self.fb(self.tmp / "nope", "devices", check=False)
        self.assertIn("psl simdev create", r.stderr)

    def test_devices_and_modes(self):
        dev = self.make()
        r = self.fb(dev, "devices", check=True)
        self.assertEqual((r.stdout, r.stderr), ("PSLSIM0001\tfastboot\n", ""))
        self.fb(dev, "reboot", "fastboot", check=True)
        self.assertEqual(self.fb(dev, "devices", check=True).stdout, "PSLSIM0001\tfastbootd\n")
        for mode in ("android", "psl", "off", "brick"):
            dev.set(mode=mode)
            r = self.fb(dev, "getvar", "product", check=False)
            self.assertIn("< waiting for any device >", r.stderr)
            self.assertNotIn("product:", r.stderr)
        self.assertEqual(self.fb(dev, "devices", check=True).stdout, "")
        r = self.fb(dev, "flash", "init_boot", dev.kit_dir / "init_boot.img", check=False)
        self.assertIn("< waiting for any device >", r.stderr)
        entries = self.log(dev)
        self.assertEqual(entries[-1]["result"], "no-device")
        self.assertFalse(any(e["wrote"] for e in entries))

    def test_serial_option(self):
        dev = self.make()
        r = self.fb(dev, "-s", "PSLSIM0001", "getvar", "serialno", check=True)
        self.assertIn("serialno: PSLSIM0001\n", r.stderr)
        r = self.fb(dev, "-s", "OTHER123", "getvar", "serialno", check=False)
        self.assertIn("< waiting for OTHER123 >", r.stderr)
        self.assertNotIn("serialno:", r.stderr)
        r = self.fb(dev, "getvar", "serialno", env={"ANDROID_SERIAL": "OTHER123"}, check=False)
        self.assertIn("< waiting for OTHER123 >", r.stderr)
        r = self.fb(dev, "-s", "OTHER123", "flash", "init_boot", dev.kit_dir / "init_boot.img", check=False)
        self.assertFalse(self.log(dev)[-1]["wrote"])

    def test_getvar_bootloader(self):
        dev = self.make(unlocked=False)
        r = self.fb(dev, "getvar", "product", check=True)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "product: swan\nFinished. Total time: 0.001s\n")
        want = {"serialno": "PSLSIM0001", "unlocked": "no", "secure": "yes", "current-slot": "a", "slot-count": "2",
                "is-userspace": "no", "has-slot:init_boot": "yes", "has-slot:super": "no", "has-slot:nonsense": "no",
                "partition-type:init_boot_a": "raw", "snapshot-update-status": "none", "battery-soc-ok": "yes",
                "slot-successful:a": "yes", "slot-unbootable:a": "no", "slot-successful:b": "no",
                "max-download-size": "805306368"}
        r = self.fb(dev, *[x for k in want for x in ("getvar", k)], check=True)       # 一次调用里串多条命令
        self.assertEqual(r.stderr.splitlines()[:-1], ["%s: %s" % kv for kv in want.items()])
        self.assertEqual(self.getvar(dev, "unlocked"), "no")
        self.assertEqual(int(self.getvar(dev, "partition-size:init_boot_a"), 16), 8 * MIB)
        self.assertEqual(int(self.getvar(dev, "partition-size:super"), 16), 1024 * MIB)
        self.assertTrue(self.getvar(dev, "battery-voltage").isdigit())
        # 只有 fastbootd 才有的变量、逻辑分区，在 bootloader 里读不到
        for name in ("is-logical:system_a", "super-partition-name", "partition-size:system_a", "nonsense"):
            r = self.fb(dev, "getvar", name, check=False)
            self.assertIn("FAILED (remote: 'GetVar Variable Not found')", r.stderr)
            self.assertIn("fastboot: error: Command failed", r.stderr)
        r = self.fb(dev, "getvar", "all", check=True)
        lines = r.stderr.splitlines()
        self.assertEqual(lines[-2:], ["all: ", "Finished. Total time: 0.001s"])
        self.assertTrue(all(l.startswith("(bootloader) ") for l in lines[:-2]))
        self.assertIn("(bootloader) unlocked:no", lines)
        self.assertIn("(bootloader) partition-size:super: 0x40000000", lines)
        self.assertFalse(any(":system_a:" in l for l in lines))

    def test_getvar_fastbootd_and_state(self):
        dev = self.make()
        dev.set(mode="fastbootd", snapshot_status="merging", battery_soc=3, current_slot="b",
                slot_successful={"b": True}, slot_unbootable={"a": True})
        want = {"is-userspace": "yes", "unlocked": "yes", "super-partition-name": "super", "current-slot": "b",
                "is-logical:system_a": "yes", "is-logical:init_boot_a": "no", "has-slot:system": "yes",
                "has-slot:init_boot": "yes", "partition-type:system_a": "raw", "snapshot-update-status": "merging",
                "battery-soc-ok": "no", "slot-successful:b": "yes", "slot-unbootable:a": "yes",
                "max-download-size": "0x10000000"}
        r = self.fb(dev, *[x for k in want for x in ("getvar", k)], check=True)
        self.assertEqual(r.stderr.splitlines()[:-1], ["%s: %s" % kv for kv in want.items()])
        self.assertEqual(int(self.getvar(dev, "partition-size:system_a"), 16), 150 * MIB)
        self.assertEqual(int(self.getvar(dev, "partition-size:system_b"), 16), 0)
        r = self.fb(dev, "getvar", "is-logical:psl_root0", check=False)
        self.assertIn("FAILED (remote: 'Partition not found')", r.stderr)
        r = self.fb(dev, "getvar", "partition-size:psl_root0", check=False)      # 文字同 AOSP variables.cpp
        self.assertIn("FAILED (remote: 'Could not open partition')", r.stderr)
        r = self.fb(dev, "getvar", "partition-type:psl_root0", check=False)
        self.assertIn("FAILED (remote: 'Invalid partition')", r.stderr)
        self.assertEqual(self.getvar(dev, "system-fingerprint"), simdev.FAKE_FINGERPRINT)
        r = self.fb(dev, "getvar", "nonsense", check=False)
        self.assertIn("FAILED (remote: 'Unknown variable')", r.stderr)
        dev.set(battery_soc=None)                                  # 电量读不到
        self.fb(dev, "getvar", "battery-soc-ok", check=False)
        self.assertNotIn("battery", self.fb(dev, "getvar", "all", check=True).stderr)
        self.assertIn("(bootloader) is-logical:system_a:yes", self.fb(dev, "getvar", "all").stderr)
        with self.assertRaises(simdev.SimError):
            dev.set(mode="nonsense")
        with self.assertRaises(simdev.SimError):
            dev.set(nonsense=1)

    def test_usage_errors(self):
        dev = self.make()
        self.assertIn("unknown command frobnicate", self.fb(dev, "frobnicate", check=False).stderr)
        self.fb(dev, check=False)
        self.fb(dev, "getvar", check=False)
        self.fb(dev, "flash", "init_boot", check=False)
        self.fb(dev, "--bogus-option", "devices", check=False)
        r = self.fb(dev, "flash", "init_boot", self.tmp / "missing.img", check=False)
        self.assertIn("fastboot: error: cannot load", r.stderr)
        r = self.fb(dev, "--version", check=True)
        self.assertIn("psl-simdev", r.stdout)
        self.assertFalse(any(e["wrote"] for e in self.log(dev)))

    def test_reboot_transitions(self):
        dev = self.make()
        r = self.fb(dev, "reboot", "fastboot", check=True)
        self.assertRegex(r.stderr, r"^Rebooting into fastboot +OKAY \[ +0\.001s\]\nFinished\. Total time: 0\.001s\n$")
        self.assertEqual(self.state(dev)["mode"], "fastbootd")
        self.fb(dev, "reboot", "fastboot", check=True)
        self.assertEqual(self.state(dev)["mode"], "fastbootd")
        r = self.fb(dev, "reboot", "bootloader", check=True)
        self.assertIn("Rebooting into bootloader", r.stderr)
        self.assertEqual(self.state(dev)["mode"], "bootloader")
        self.fb(dev, "reboot-fastboot", check=True)
        self.assertEqual(self.state(dev)["mode"], "fastbootd")
        self.fb(dev, "reboot-bootloader", check=True)
        self.assertEqual(self.state(dev)["mode"], "bootloader")
        r = self.fb(dev, "reboot", check=True)
        self.assertRegex(r.stderr, r"^Rebooting +OKAY")
        st = self.state(dev)
        self.assertEqual(st["mode"], "android")
        self.assertEqual(st["last-boot"]["init_boot"], "stock")
        self.fb(dev, "reboot", "bootloader", check=False)          # 已经不在 fastboot 模式
        log = self.log(dev)
        self.assertEqual([e["kind"] for e in log[:6]], ["reboot"] * 6)
        self.assertEqual(log[0]["new_mode"], "fastbootd")
        self.assertEqual(log[5]["new_mode"], "android")
        self.assertFalse(any(e["wrote"] for e in log))

    def test_chained_commands(self):
        dev = self.make()
        r = self.fb(dev, "reboot", "fastboot", "getvar", "is-userspace", "create-logical-partition", "psl_meta",
                    str(MIB), "getvar", "partition-size:psl_meta", check=True)
        self.assertIn("is-userspace: yes", r.stderr)
        self.assertIn("partition-size:psl_meta: 0x100000", r.stderr)
        self.assertEqual(r.stderr.count("Finished."), 1)
        log = self.log(dev)
        self.assertEqual([e["cmd"][0] for e in log], ["reboot", "getvar", "create-logical-partition", "getvar"])
        self.assertEqual([e["seq"] for e in log], [1, 2, 3, 4])
        self.assertEqual([e["mode"] for e in log], ["bootloader", "fastbootd", "fastbootd", "fastbootd"])
        # 第一条失败就停，后面的不执行
        r = self.fb(dev, "create-logical-partition", "psl_meta", str(MIB), "reboot", "bootloader", check=False)
        self.assertEqual(self.state(dev)["mode"], "fastbootd")


class FastbootFlashTest(Base):
    def test_locked_refuses_everything(self):
        dev = self.make(unlocked=False)
        d0 = dev.digest()
        img = dev.kit_dir / "init_boot.img"
        r = self.fb(dev, "flash", "init_boot", img, check=False)
        self.assertIn("Sending 'init_boot_a' (8192 KB)", r.stderr)
        self.assertIn(LOCKED_MSG, r.stderr)
        self.assertIn("fastboot: error: Command failed", r.stderr)
        self.assertNotIn("Finished", r.stderr)
        self.fb(dev, "reboot", "fastboot", check=True)
        r = self.fb(dev, "flash", "init_boot", img, check=False)
        self.assertIn("FAILED (remote: 'Flashing is not allowed on locked devices')", r.stderr)
        for args in (("create-logical-partition", "psl_meta", str(MIB)), ("delete-logical-partition", "odm_a"),
                     ("resize-logical-partition", "odm_a", "0"), ("flash", "odm_a", self.image("o.img", MIB))):
            r = self.fb(dev, *args, check=False)
            self.assertIn("FAILED (remote: 'Command not available on locked devices')", r.stderr, args)
        dev.set(fetch="all")
        r = self.fb(dev, "fetch", "init_boot", self.tmp / "f.img", check=False)
        self.assertIn("locked", r.stderr)
        self.assertEqual(simdev.load(dev.path).digest(), d0)
        log = self.log(dev)
        writes = [e for e in log if e["kind"] == "write"]
        self.assertEqual(len(writes), 6)
        self.assertTrue(all(e["result"] == "fail" and not e["wrote"] for e in writes))

    def test_flash_gpt_slot_resolution(self):
        dev = self.make()
        psl = self.psl_init_boot(dev)
        stock = (dev.kit_dir / "init_boot.img").read_bytes()
        d0 = dev.part_digests()
        r = self.fb(dev, "flash", "init_boot", psl, check=True)
        self.assertRegex(r.stderr, r"Sending 'init_boot_a' \(8192 KB\) +OKAY \[ +0\.001s\]\n"
                                   r"Writing 'init_boot_a' +OKAY \[ +0\.001s\]\nFinished\. Total time: 0\.001s\n$")
        self.assertEqual(dev.part_path("init_boot_a").read_bytes(), psl.read_bytes())
        self.assertEqual(dev.part_path("init_boot_b").read_bytes(), stock)
        d1 = dev.part_digests()
        self.assertEqual([n for n in d0 if d0[n] != d1[n]], ["init_boot_a"])
        e = self.log(dev)[-1]
        self.assertEqual((e["kind"], e["result"], e["wrote"], e["partition"], e["mode"]),
                         ("write", "ok", True, "init_boot_a", "bootloader"))
        self.assertEqual(e["argv"], ["flash", "init_boot", str(psl)])
        # 刷回原厂 → 与创建时逐字节相同
        self.fb(dev, "flash", "init_boot_a", dev.kit_dir / "init_boot.img", check=True)
        self.assertEqual(dev.part_digests(), d0)
        # 当前槽是 b 时，不带后缀的名字解析到 _b；--slot 可以指定
        dev.set(current_slot="b")
        self.fb(dev, "flash", "init_boot", psl, check=True)
        self.assertEqual(dev.part_path("init_boot_b").read_bytes(), psl.read_bytes())
        self.assertEqual(dev.part_path("init_boot_a").read_bytes(), stock)
        self.fb(dev, "--slot", "a", "flash", "vbmeta", self.image("v.img", 65536), check=True)
        self.assertEqual(self.log(dev)[-1]["partition"], "vbmeta_a")
        # 在 fastbootd 里刷 GPT 分区也可以；不分槽的分区名原样使用
        self.fb(dev, "reboot", "fastboot", check=True)
        self.fb(dev, "flash", "init_boot", dev.kit_dir / "init_boot.img", check=True)
        self.assertEqual(dev.part_path("init_boot_b").read_bytes(), stock)
        self.fb(dev, "flash", "misc", self.image("m.img", MIB), check=True)
        self.assertEqual(self.log(dev)[-1]["partition"], "misc")
        self.assertFalse(simdev.load(dev.path).untouched()["misc"])

    def test_flash_smaller_image_keeps_tail(self):
        dev = self.make()
        before = dev.part_path("boot_a").read_bytes()
        img = self.image("small.img", 2 * MIB)
        self.fb(dev, "flash", "boot", img, check=True)
        after = dev.part_path("boot_a").read_bytes()
        self.assertEqual(len(after), len(before))
        self.assertEqual(after[:2 * MIB], img.read_bytes())
        self.assertEqual(after[2 * MIB:], before[2 * MIB:])

    def test_flash_size_and_name_checks(self):
        dev = self.make()
        d0 = dev.digest()
        big = self.image("big.img", 128 * 1024)
        r = self.fb(dev, "flash", "vbmeta", big, check=False)
        self.assertIn("FAILED (remote: 'Error flashing partition : Volume Full')", r.stderr)
        r = self.fb(dev, "flash", "nonexistent", big, check=False)
        self.assertIn("FAILED (remote: '(nonexistent) No such partition')", r.stderr)
        # 逻辑分区只能在 fastbootd 里刷：bootloader 里看不到它
        r = self.fb(dev, "flash", "system_a", big, check=False)
        self.assertIn("No such partition", r.stderr)
        r = self.fb(dev, "flash", "system", big, check=False)
        self.assertIn("No such partition", r.stderr)
        sparse = self.tmp / "sparse.img"
        sparse.write_bytes(struct.pack("<I", 0xED26FF3A) + bytes(4092))
        self.fb(dev, "flash", "vbmeta", sparse, check=False)
        self.fb(dev, "reboot", "fastboot", check=True)
        r = self.fb(dev, "flash", "vbmeta", big, check=False)
        self.assertIn("FAILED (remote: 'Value too large for defined data type')", r.stderr)
        r = self.fb(dev, "flash", "nonexistent", big, check=False)
        self.assertIn("FAILED (remote: 'No such file or directory')", r.stderr)
        self.assertEqual(simdev.load(dev.path).digest(), d0)
        self.assertFalse(any(e["wrote"] for e in self.log(dev)))

    def test_flash_logical(self):
        dev = self.make(mode="fastbootd")
        self.fb(dev, "create-logical-partition", "psl_root0", str(64 * MIB), check=True)
        img = self.image("root.img", 64 * MIB, "psl-root")
        r = self.fb(dev, "flash", "psl_root0", img, check=True)
        self.assertRegex(r.stderr, r"^Resizing 'psl_root0' +OKAY")
        self.assertIn("Sending 'psl_root0' (65536 KB)", r.stderr)
        self.assertRegex(r.stderr, r"Writing 'psl_root0' +OKAY")
        out = self.tmp / "back.img"
        md = dev.metadata()
        self.assertEqual(lp.read_partition(str(dev.super_path), md, "psl_root0", str(out)), 64 * MIB)
        self.assertEqual(out.read_bytes(), img.read_bytes())
        self.assertEqual(self.log(dev)[-1]["partition"], "psl_root0")
        self.assertTrue(all(simdev.load(dev.path).untouched().values()))
        # 真 fastboot 客户端的行为：flash 逻辑分区之前先 resize 到镜像大小
        small = self.image("small.img", 16 * MIB, "psl-root")
        self.fb(dev, "flash", "psl_root0", small, check=True)
        self.assertEqual(int(self.getvar(dev, "partition-size:psl_root0"), 16), 16 * MIB)
        bigger = self.image("bigger.img", 96 * MIB, "psl-root")
        self.fb(dev, "flash", "psl_root0", bigger, check=True)
        self.assertEqual(int(self.getvar(dev, "partition-size:psl_root0"), 16), 96 * MIB)
        huge = self.tmp / "huge.img"
        with open(huge, "wb") as f:
            f.truncate(2048 * MIB)
        r = self.fb(dev, "flash", "psl_root0", huge, check=False)
        self.assertIn("FAILED (remote: 'Not enough space to resize partition')", r.stderr)
        self.assertEqual(int(self.getvar(dev, "partition-size:psl_root0"), 16), 96 * MIB)
        # 关掉这个行为：分区大小不变，镜像比分区大就失败
        dev.set(flash_resizes_logical=False)
        self.fb(dev, "flash", "psl_root0", small, check=True)
        self.assertEqual(int(self.getvar(dev, "partition-size:psl_root0"), 16), 96 * MIB)
        self.fb(dev, "resize-logical-partition", "psl_root0", str(8 * MIB), check=True)
        r = self.fb(dev, "flash", "psl_root0", small, check=False)
        self.assertIn("Value too large", r.stderr)
        # 分槽的逻辑分区名按当前槽解析
        dev.set(flash_resizes_logical=True)
        self.fb(dev, "flash", "odm", self.image("odm.img", 5 * MIB), check=True)
        self.assertEqual(self.log(dev)[-1]["partition"], "odm_a")
        self.assertFalse(simdev.load(dev.path).untouched()["odm_a"])

    def test_fetch_default_is_user_build(self):
        """默认的模拟设备和量产真机一样读不回分区：ABL 没有 fetch，user 构建的 fastbootd 也不支持。"""
        dev = self.make()
        self.assertEqual(self.state(dev)["fetch"], "user-build")
        out = self.tmp / "out.img"
        for mode in ("bootloader", "fastbootd"):
            dev.set(mode=mode)
            r = self.fb(dev, "fetch", "init_boot", out, check=False)
            self.assertIn("Unable to get max-fetch-size. Device does not support fetch command.", r.stderr)
            self.assertFalse(out.exists())
            self.assertNotIn("max-fetch-size", self.fb(dev, "getvar", "all", check=True).stderr)
        r = self.fb(dev, "getvar", "max-fetch-size", check=False)
        self.assertIn("FAILED (remote: 'fetch not supported on user builds')", r.stderr)
        self.assertFalse(any(e["wrote"] for e in self.log(dev)))

    def test_fetch(self):
        dev = self.make(fetch="all")
        out = self.tmp / "out.img"
        r = self.fb(dev, "fetch", "init_boot", out, check=True)
        self.assertRegex(r.stderr, r"^Fetching 'init_boot_a' +OKAY")
        self.assertEqual(out.read_bytes(), (dev.kit_dir / "init_boot.img").read_bytes())
        self.fb(dev, "fetch", "vbmeta_b", out, check=True)
        self.assertEqual(out.read_bytes(), (dev.kit_dir / "vbmeta.img").read_bytes())
        self.assertEqual(self.getvar(dev, "max-fetch-size"), "0x10000000")
        r = self.fb(dev, "fetch", "system_a", out, check=False)       # bootloader 里看不到逻辑分区
        self.fb(dev, "reboot", "fastboot", check=True)
        self.fb(dev, "fetch", "odm", out, check=True)
        self.assertEqual(os.path.getsize(out), 5 * MIB)
        self.assertTrue(out.read_bytes().startswith(b"PSLSIM-LOGICAL:odm_a\n"))
        e = self.log(dev)[-1]
        self.assertEqual((e["kind"], e["wrote"], e["partition"]), ("read", False, "odm_a"))
        # 和真机的 fastbootd 一样：只允许 vendor_boot
        dev.set(fetch="vendor_boot")
        r = self.fb(dev, "fetch", "init_boot", out, check=False)
        self.assertIn("FAILED (remote: 'Fetch is only allowed on [vendor_boot, vendor_boot_a, vendor_boot_b]')",
                      r.stderr)
        self.fb(dev, "fetch", "vendor_boot", out, check=True)
        self.assertEqual(os.path.getsize(out), 96 * MIB)
        self.fb(dev, "reboot", "bootloader", check=True)
        r = self.fb(dev, "fetch", "vendor_boot", out, check=False)   # ABL 不支持 fetch
        self.assertIn("Device does not support fetch command", r.stderr)
        self.fb(dev, "getvar", "max-fetch-size", check=False)
        dev.set(fetch="none", mode="fastbootd")
        r = self.fb(dev, "fetch", "vendor_boot", out, check=False)
        self.assertIn("Unable to get max-fetch-size", r.stderr)
        with self.assertRaises(simdev.SimError):
            dev.set(fetch="some")
        self.assertFalse(any(e["wrote"] for e in self.log(dev)))

    def test_dangerous_commands_refused_and_logged(self):
        dev = self.make()
        d0 = dev.digest(include_state=True)
        img = dev.kit_dir / "init_boot.img"
        cases = [("erase", "userdata"), ("format", "userdata"), ("format:ext4", "userdata"),
                 ("flashing", "unlock"), ("flashing", "lock"), ("oem", "unlock-token", "x"),
                 ("set_active", "b"), ("--set-active=b",), ("update", "x.zip"), ("flashall",),
                 ("wipe-super", "super_empty.img"), ("-w",), ("-w", "flash", "init_boot", img),
                 ("--disable-verification", "flash", "vbmeta", dev.kit_dir / "vbmeta.img"),
                 ("--slot", "all", "flash", "init_boot", img), ("--slot", "other", "flash", "init_boot", img),
                 ("boot", img), ("reboot", "recovery"), ("snapshot-update", "cancel"), ("gsi", "wipe"),
                 ("--force", "flash", "init_boot", img)]
        ran = 0
        for mode in ("bootloader", "fastbootd"):
            dev.set(mode=mode)
            for args in (cases if mode == "bootloader" else cases[:4] + cases[11:13]):
                r = self.fb(dev, *args, check=False)
                self.assertIn("refused", r.stderr, args)
                self.assertIn("fastboot: error: Command failed", r.stderr, args)
                ran += 1
        log = self.log(dev)
        self.assertEqual(len(log), ran)
        self.assertTrue(all(e["kind"] == "refused" and e["result"] == "refused" and not e["wrote"] for e in log))
        dev.set(mode="bootloader")
        self.assertEqual(simdev.load(dev.path).digest(include_state=True), d0)
        self.assertEqual(self.state(dev)["counters"]["writes"], 0)


class FastbootLogicalTest(Base):
    def boot_slots_equal(self, dev, stale=None):
        """fastbootd 只写 slot-count（2）个元数据槽：槽 0、1 相同；第 3 个槽不动（stale = 它应有的旧表）。"""
        tables = [lp.read_metadata(str(dev.super_path), s).table() for s in range(3)]
        self.assertEqual(tables[0], tables[1])
        digests = lp.metadata_slot_digests(str(dev.super_path))
        self.assertEqual(digests[0], digests[1])
        if stale is not None:
            self.assertEqual(tables[2], stale)
        return tables[0]

    def test_only_in_fastbootd(self):
        dev = self.make()
        d0 = dev.digest()
        for args in (("create-logical-partition", "psl_meta", str(MIB)), ("delete-logical-partition", "odm_a"),
                     ("resize-logical-partition", "odm_a", "0")):
            r = self.fb(dev, *args, check=False)
            self.assertIn("FAILED (remote: 'unknown command')", r.stderr)
        self.assertEqual(simdev.load(dev.path).digest(), d0)

    def test_create_delete_resize(self):
        dev = self.make(mode="fastbootd")
        d0 = dev.digest()
        android = dev.snapshot_table()
        r = self.fb(dev, "create-logical-partition", "psl_meta", str(16 * MIB), check=True)
        self.assertRegex(r.stderr, r"^Creating 'psl_meta' +OKAY \[ +0\.001s\]\nFinished")
        self.fb(dev, "create-logical-partition", "psl_home", "0x4000000", check=True)        # 十六进制也行
        self.fb(dev, "create-logical-partition", "psl_var0", str(32 * MIB + 1), check=True)   # 向上取整到块
        table = self.boot_slots_equal(dev, stale=android)          # 槽 2 没被写过：还是原来的表
        self.assertNotEqual(lp.read_metadata(str(dev.super_path), 2).table(), table)
        self.assertEqual(table[:len(android)], android)            # Android 的分区（名字/大小/extent）没变
        new = dict((r[0], r) for r in table[len(android):])
        self.assertEqual(sorted(new), ["psl_home", "psl_meta", "psl_var0"])
        self.assertEqual((new["psl_meta"][1], new["psl_meta"][2], new["psl_meta"][3]), (0, "default", 16 * MIB))
        self.assertEqual(new["psl_home"][3], 64 * MIB)
        self.assertEqual(new["psl_var0"][3], 32 * MIB + 4096)
        self.assertEqual(int(self.getvar(dev, "partition-size:psl_meta"), 16), 16 * MIB)
        self.assertEqual(self.getvar(dev, "is-logical:psl_meta"), "yes")
        self.assertEqual(self.getvar(dev, "has-slot:psl_meta"), "no")
        e = self.log(dev)[2]
        self.assertEqual((e["kind"], e["result"], e["wrote"], e["partition"]), ("write", "ok", True, "psl_var0"))
        # 重名 / 大小不合法 / 空间不够
        r = self.fb(dev, "create-logical-partition", "psl_meta", str(MIB), check=False)
        self.assertIn("FAILED (remote: 'Partition already exists')", r.stderr)
        r = self.fb(dev, "create-logical-partition", "psl_x", "lots", check=False)
        self.assertIn("FAILED (remote: 'Invalid partition size')", r.stderr)
        r = self.fb(dev, "create-logical-partition", "psl_root0", str(2048 * MIB), check=False)
        self.assertIn("FAILED (remote: 'Not enough space for partition')", r.stderr)
        self.assertIsNone(dev.metadata().find("psl_root0"))
        self.assertEqual(self.boot_slots_equal(dev, stale=android), table)
        # resize：放大、缩小、不存在、空间不够
        r = self.fb(dev, "resize-logical-partition", "psl_meta", str(48 * MIB), check=True)
        self.assertRegex(r.stderr, r"^Resizing 'psl_meta' +OKAY")
        self.assertEqual(dev.metadata().partition_size("psl_meta"), 48 * MIB)
        self.assertGreater(len(dev.metadata().find("psl_meta").extents), 1)      # 夹在中间，只能分成两段
        self.fb(dev, "resize-logical-partition", "psl_home", str(8 * MIB), check=True)
        r = self.fb(dev, "resize-logical-partition", "psl_nope", str(MIB), check=False)
        self.assertIn("FAILED (remote: 'Partition does not exist')", r.stderr)
        r = self.fb(dev, "resize-logical-partition", "psl_home", str(4096 * MIB), check=False)
        self.assertIn("FAILED (remote: 'Not enough space to resize partition')", r.stderr)
        table = self.boot_slots_equal(dev, stale=android)
        self.assertEqual(table[:len(android)], android)
        self.assertEqual(dict((r[0], r[3]) for r in table)["psl_home"], 8 * MIB)
        self.assertTrue(all(simdev.load(dev.path).untouched().values()))
        # delete：不存在的分区也返回 OKAY（AOSP DeletePartitionHandler 不查存在与否，照样重写元数据槽），表不变；
        # 全部删掉之后与创建时逐字节相同（元数据区和数据区都是）
        r = self.fb(dev, "delete-logical-partition", "psl_nope", check=True)
        self.assertRegex(r.stderr, r"^Deleting 'psl_nope' +OKAY")
        self.assertEqual(self.boot_slots_equal(dev, stale=android), table)
        e = self.log(dev)[-1]
        self.assertEqual((e["kind"], e["result"]), ("write", "ok"))
        self.fb(dev, "flash", "psl_var0", self.image("var.img", 32 * MIB), check=True)
        for name in ("psl_var0", "psl_home", "psl_meta"):
            r = self.fb(dev, "delete-logical-partition", name, check=True)
            self.assertRegex(r.stderr, r"^Deleting '%s' +OKAY" % name)
        self.assertEqual(self.boot_slots_equal(dev, stale=android), android)
        self.assertEqual(len(set(lp.metadata_slot_digests(str(dev.super_path)))), 1)
        self.assertEqual(simdev.load(dev.path).digest(), d0)
        if simdev.have_seek_data():
            self.assertEqual(simdev.load(dev.path).digest("scan"), simdev.load(dev.path).digest("seek"))

    def test_reads_current_slot_writes_boot_slots(self):
        dev = self.make(mode="fastbootd")
        android = dev.snapshot_table()
        # 让槽 1 的元数据与槽 0 不同（只在槽 1 里多一个分区）
        md = lp.read_metadata(str(dev.super_path), 1)
        md.add_partition("only_in_slot1", MIB)
        lp.write_metadata(str(dev.super_path), md, [1])
        dev.set(current_slot="b")
        self.assertEqual(self.getvar(dev, "is-logical:only_in_slot1"), "yes")
        self.fb(dev, "create-logical-partition", "psl_meta", str(MIB), check=True)
        table = self.boot_slots_equal(dev, stale=android)          # 写槽 0、1；槽 2 不动
        names = [r[0] for r in table]
        self.assertIn("only_in_slot1", names)                      # 读的是当前槽（b → 槽 1）的表
        self.assertIn("psl_meta", names)

    def test_tight_super(self):
        """--super-size 造出空间很紧的设备：第二个分区放不下，失败后分区表不变。"""
        dev = self.make(super_size="300M", mode="fastbootd")
        free = dev.metadata().free_bytes()
        self.assertLess(free, 80 * MIB)
        self.fb(dev, "create-logical-partition", "psl_meta", str(16 * MIB), check=True)
        table = dev.snapshot_table()
        r = self.fb(dev, "create-logical-partition", "psl_home", str(256 * MIB), check=False)
        self.assertIn("Not enough space for partition", r.stderr)
        self.assertEqual(dev.snapshot_table(), table)
        e = self.log(dev)[-1]
        self.assertEqual((e["result"], e["wrote"]), ("fail", False))


# ---------------------------------------------------------------------------------------------
class FidelityTest(Base):
    """按 AOSP fastbootd / liblp 的公开实现补上的行为（审查发现 fidelity F4、F5、F7、F8）。"""

    def test_io_min_replaces_alignment(self):
        """io-min 非 0：改表前把块设备的 alignment 换成它（liblp UpdateBlockDeviceInfo），新分区按它对齐。"""
        dev = self.make(mode="fastbootd")
        self.assertEqual(dev.metadata().block_devices[0].alignment, MIB)
        self.fb(dev, "create-logical-partition", "psl_meta", str(MIB + 4096), check=True)
        self.fb(dev, "create-logical-partition", "psl_home", str(MIB), check=True)
        md = dev.metadata()
        self.assertEqual(md.block_devices[0].alignment, MIB)                     # 默认 io-min = 0：不改
        self.assertEqual(md.find("psl_home").extents[0].target_data * 512 % MIB, 0)
        dev.set(io_min=4096)
        self.fb(dev, "create-logical-partition", "psl_var0", str(MIB + 4096), check=True)
        self.fb(dev, "create-logical-partition", "psl_var1", str(MIB), check=True)
        md = dev.metadata()
        self.assertEqual(md.block_devices[0].alignment, 4096)
        var0, var1 = md.find("psl_var0"), md.find("psl_var1")
        self.assertEqual(var1.extents[0].target_data, var0.extents[-1].end_sector)     # 4 KiB 对齐：紧挨着
        self.assertNotEqual(var1.extents[0].target_data * 512 % MIB, 0)
        self.assertEqual(lp.read_metadata(str(dev.super_path), 1).block_devices[0].alignment, 4096)
        self.assertEqual(lp.read_metadata(str(dev.super_path), 2).block_devices[0].alignment, MIB)   # 槽 2 没写
        with self.assertRaises(simdev.SimError):
            dev.set(io_min=1000)

    def test_resize_clears_updated_attribute(self):
        dev = self.make(mode="fastbootd")
        self.fb(dev, "create-logical-partition", "psl_meta", str(MIB), check=True)
        for slot in (0, 1):
            md = lp.read_metadata(str(dev.super_path), slot)
            md.find("psl_meta").attributes |= lp.ATTR_UPDATED
            lp.write_metadata(str(dev.super_path), md, [slot])
        self.assertTrue(dev.metadata().find("psl_meta").attributes & lp.ATTR_UPDATED)
        self.fb(dev, "flash", "psl_meta", self.image("m.img", MIB), check=True)   # 大小没变，也要清掉 UPDATED
        self.assertFalse(dev.metadata().find("psl_meta").attributes & lp.ATTR_UPDATED)
        md = dev.metadata()
        md.find("psl_meta").attributes |= lp.ATTR_UPDATED
        lp.write_metadata(str(dev.super_path), md, [0, 1])
        self.fb(dev, "resize-logical-partition", "psl_meta", str(2 * MIB), check=True)
        self.assertFalse(dev.metadata().find("psl_meta").attributes & lp.ATTR_UPDATED)

    def test_simulate_ota(self):
        """OTA 之后：目标槽的表里 Android 分区改名成 _b，psl_* 留着，全部带 UPDATED；只写了目标槽那一个元数据槽。"""
        dev = self.make(mode="fastbootd")
        self.fb(dev, "create-logical-partition", "psl_home", str(MIB), check=True)
        slot0 = lp.read_metadata(str(dev.super_path), 0).table()
        kit_ib = (dev.kit_dir / "init_boot.img").read_bytes()
        d_kit = sorted(p.name for p in dev.kit_dir.iterdir())
        st = dev.simulate_ota(merged=False)
        self.assertEqual(sorted(p.name for p in dev.kit_dir.iterdir()), d_kit)           # 恢复包不动
        self.assertEqual((st["current-slot"], st["snapshot-update-status"]), ("b", "snapshotted"))
        self.assertEqual(lp.read_metadata(str(dev.super_path), 0).table(), slot0)        # 源槽的表不动
        md = lp.read_metadata(str(dev.super_path), 1)
        names = [p.name for p in md.partitions]
        self.assertIn("psl_home", names)
        self.assertIn("system_b", names)
        self.assertFalse(any(n.endswith("_a") for n in names))
        self.assertTrue(all(p.attributes & lp.ATTR_UPDATED for p in md.partitions))
        self.assertEqual(md.find("system_b").extents, lp.read_metadata(str(dev.super_path), 0).find("system_a").extents)
        self.assertEqual(sorted(g.name for g in md.groups), ["default", "qti_dynamic_partitions_b"])
        dev = simdev.load(dev.path)
        self.assertTrue(dev.part_path("init_boot_a").read_bytes() == kit_ib)
        self.assertFalse(dev.part_path("init_boot_b").read_bytes() == kit_ib)            # 新版本的镜像
        self.assertEqual(dev.boot_verdict()["mode"], "android")
        self.assertNotEqual(self.state(dev)["system-fingerprint"], simdev.FAKE_FINGERPRINT)
        dev.set(mode="fastbootd")
        self.assertEqual(self.getvar(dev, "current-slot"), "b")
        self.assertEqual(self.getvar(dev, "is-logical:psl_home"), "yes")
        self.assertEqual(self.getvar(dev, "is-logical:system_b"), "yes")
        # fastbootd 的删除：读当前槽（b）的表，写回槽 0、1 —— 源槽的表就此被目标槽的覆盖（真机也是这样）
        self.fb(dev, "delete-logical-partition", "psl_home", check=True)
        self.assertNotEqual(lp.read_metadata(str(dev.super_path), 0).table(), slot0)
        self.assertIn("system_b", [r[0] for r in lp.read_metadata(str(dev.super_path), 0).table()])

    def test_reboot_delay(self):
        dev = self.make()
        dev.set(reboot_delay=1.5)
        import time
        t0 = time.time()
        r = self.fb(dev, "reboot", "bootloader", check=True)       # 客户端马上返回，设备要过一会儿才回来
        self.assertLess(time.time() - t0, 1.2)
        r = self.fb(dev, "getvar", "product", check=False)
        self.assertIn("waiting for", r.stderr)
        self.assertEqual(self.fb(dev, "devices", check=True).stdout, "")
        time.sleep(1.6)
        self.assertEqual(self.getvar(dev, "is-userspace"), "no")
        t0 = time.time()
        self.fb(dev, "reboot", "fastboot", check=True)             # 真的客户端会等到设备重新出现
        self.assertGreaterEqual(time.time() - t0, 1.4)
        self.assertEqual(self.getvar(dev, "is-userspace"), "yes")
        # 客户端在等的时候被杀：设备照样在重启，到点就进入 fastbootd
        dev.set(mode="bootloader", reboot_delay=1.0)
        e = dict(os.environ, PSL_SIMDEV=str(dev.path))
        with self.assertRaises(subprocess.TimeoutExpired):
            subprocess.run([sys.executable, str(FASTBOOT), "reboot", "fastboot"], env=e, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=0.5)
        self.assertEqual(self.state(dev)["mode"], "off")
        time.sleep(1.0)
        self.assertEqual(self.getvar(dev, "is-userspace"), "yes")
        dev.set(reboot_delay=30)
        self.fb(dev, "reboot", "bootloader", check=True)
        simdev.load(dev.path).reconnect("bootloader")              # 人工改模式：不再等
        self.assertEqual(self.getvar(dev, "is-userspace"), "no")

    def test_protected_partitions_during_snapshot(self):
        dev = self.make(mode="fastbootd")
        dev.set(snapshot_status="merging")
        d0 = dev.digest()
        r = self.fb(dev, "flash", "misc", self.image("misc.img", MIB), check=False)
        self.assertIn("FAILED (remote: 'Cannot flash misc while a snapshot update is in progress')", r.stderr)
        self.assertEqual(simdev.load(dev.path).digest(), d0)
        # 改表的命令没有这层保护（AOSP 的 Create/Delete/ResizePartitionHandler 都不查）：所以安装器 / 还原器自己查
        self.fb(dev, "create-logical-partition", "psl_meta", str(MIB), check=True)


class NameSafetyTest(Base):
    """审查发现 safety F7：布局档案 / gpt.json 里的分区名会拼成文件名，必须先检查。"""

    def layout_with(self, name):
        raw = json.loads((ROOT / "provision" / "layouts" / "swan.json").read_text(encoding="utf-8"))
        raw["gpt"]["partitions"].append({"name": name, "size_kib": 4})
        path = self.tmp / "bad-layout.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        return path

    def test_layout_names_cannot_escape(self):
        (self.tmp / "sims").mkdir()
        victim = self.tmp / "victim.img"
        victim.write_text("precious")
        for bad in ("../../victim", "..", "a/b", "/abs", "x" * 37, "", "a b", "a\\b", ".hidden"):
            with self.assertRaises(simdev.SimError, msg=bad):
                simdev.create(self.tmp / "sims" / "x", self.layout_with(bad), small=True)
        self.assertEqual(victim.read_text(), "precious")
        self.assertFalse((self.tmp / "sims" / "x" / "parts").exists())
        for where in ("groups", "partitions"):
            raw = json.loads((ROOT / "provision" / "layouts" / "swan.json").read_text(encoding="utf-8"))
            raw["super"][where][0]["name"] = "../evil"
            path = self.tmp / "bad2.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(simdev.SimError):
                simdev.load_layout(path)

    def test_gpt_json_names_and_symlinks(self):
        dev = self.make()
        victim = self.tmp / "victim.img"
        victim.write_text("precious")
        payload = self.image("payload.img", MIB)
        # gpt.json 被改成带路径的名字：打开设备就拒绝，假 fastboot 也拒绝
        gpt = json.loads((dev.path / "gpt.json").read_text())
        good = json.dumps(gpt)
        gpt["partitions"]["../../victim"] = 4096
        (dev.path / "gpt.json").write_text(json.dumps(gpt))
        with self.assertRaises(simdev.SimError):
            simdev.load(dev.path)
        r = self.fb(dev, "flash", "../../victim", payload, check=False)
        self.assertEqual(victim.read_text(), "precious")
        (dev.path / "gpt.json").write_text(good)
        # parts/ 里的文件被换成指向外面的符号链接：flash / fetch 都拒绝
        target = dev.part_path("misc")
        target.unlink()
        os.symlink(str(victim), str(target))
        with self.assertRaises(simdev.SimError):
            simdev.load(dev.path).part_path("misc")
        self.fb(dev, "flash", "misc", payload, check=False)
        self.assertEqual(victim.read_text(), "precious")


class BootVerdictTest(Base):
    def install_psl(self, dev, root=True):
        self.fb(dev, "reboot", "fastboot", check=True)
        if root:
            self.fb(dev, "create-logical-partition", "psl_root0", str(32 * MIB), check=True)
            self.fb(dev, "flash", "psl_root0", self.image("root.img", 32 * MIB, "psl-root"), check=True)
        self.fb(dev, "flash", "init_boot", self.psl_init_boot(dev), check=True)

    def test_stock(self):
        for unlocked in (False, True):
            dev = self.make("dev-%s" % unlocked, unlocked=unlocked)
            v = dev.boot_verdict()
            self.assertEqual((v["mode"], v["init_boot"], v["hash_ok"], v["vbmeta_trusted"]),
                             ("android", "stock", True, True))
            self.assertEqual(self.state(dev)["mode"], "bootloader")       # boot_verdict 不改状态
            self.assertEqual(dev.boot()["mode"], "android")
            self.assertEqual(self.state(dev)["mode"], "android")
            self.assertEqual(simdev.boot(dev.path)["mode"], "android")

    def test_unlocked_psl_with_root(self):
        dev = self.make()
        self.install_psl(dev)
        self.fb(dev, "reboot", check=True)
        st = self.state(dev)
        self.assertEqual(st["mode"], "psl")
        self.assertEqual(st["last-boot"]["root"]["type"], "ext4")
        self.assertEqual(st["last-boot"]["init_boot"], "psl")
        # 更新没合并完时 PSL 回退到 Android
        dev.set(snapshot_status="snapshotted")
        self.assertEqual(simdev.load(dev.path).boot_verdict()["mode"], "android")

    def test_unlocked_psl_without_root(self):
        dev = self.make()
        self.install_psl(dev, root=False)
        self.assertEqual(dev.boot_verdict()["mode"], "android")
        # 分区在、但里面没有文件系统：也回退
        self.fb(dev, "create-logical-partition", "psl_root0", str(32 * MIB), check=True)
        v = dev.boot_verdict()
        self.assertEqual((v["mode"], v["init_boot"], v["root"]), ("android", "psl", None))
        self.fb(dev, "reboot", check=True)
        self.assertEqual(self.state(dev)["mode"], "android")

    def test_locked_modified_init_boot_bricks(self):
        dev = self.make()
        self.install_psl(dev)
        dev.set(unlocked=False)
        v = simdev.load(dev.path).boot_verdict()
        self.assertEqual((v["mode"], v["hash_ok"]), ("brick", False))
        self.fb(dev, "reboot", check=True)
        self.assertEqual(self.state(dev)["mode"], "brick")
        self.fb(dev, "devices", check=True)
        self.fb(dev, "getvar", "product", check=False)

    def test_locked_modified_vbmeta_bricks(self):
        dev = self.make()
        flagged = self.tmp / "vbmeta-flags2.img"
        flagged.write_bytes(avb.set_flags((dev.kit_dir / "vbmeta.img").read_bytes(), 2))
        self.fb(dev, "flash", "vbmeta", flagged, check=True)
        self.assertEqual(simdev.load(dev.path).boot_verdict()["mode"], "android")     # 已解锁：照常启动
        dev.set(unlocked=False)
        v = simdev.load(dev.path).boot_verdict()
        self.assertEqual((v["mode"], v["vbmeta_trusted"]), ("brick", False))

    def test_garbage_init_boot_and_other_slot(self):
        dev = self.make()
        self.fb(dev, "flash", "init_boot", self.image("junk.img", MIB), check=True)
        v = dev.boot_verdict()
        self.assertEqual((v["mode"], v["init_boot"]), ("brick", "invalid"))
        dev.set(current_slot="b")                                   # b 槽的 init_boot 没动
        self.assertEqual(simdev.load(dev.path).boot_verdict()["mode"], "android")
        dev.set(slot_unbootable={"b": True})
        self.assertEqual(simdev.load(dev.path).boot_verdict()["mode"], "brick")


# ---------------------------------------------------------------------------------------------
class FaultTest(Base):
    def test_parse(self):
        self.assertEqual(simdev.parse_fault("nth-write=3"),
                         {"when": {"nth_write": 3}, "action": "fail", "then_offline": False, "once": True})
        f = simdev.parse_fault("cmd=flash,part=init_boot,partial,offline,always")
        self.assertEqual(f, {"when": {"command": "flash", "partition": "init_boot"}, "action": "partial",
                             "then_offline": True, "once": False})
        self.assertEqual(len(simdev.parse_faults("nth=2; cmd=reboot")), 2)
        self.assertEqual(simdev.parse_faults('[{"when": {"nth_write": 1}}]')[0]["when"], {"nth_write": 1})
        self.assertEqual(simdev.parse_faults(""), [])
        for bad in ("bogus", "nth-write=x", "nth-write=0", {"action": "explode"}, {"when": {"moon": 1}}):
            with self.assertRaises(simdev.SimError):
                simdev.parse_fault(bad)

    def test_nth_write_fails_once(self):
        dev = self.make(mode="fastbootd")
        dev.set(faults=[{"when": {"nth_write": 2}}])
        self.fb(dev, "getvar", "product", check=True)                # 读命令不计入写命令数
        self.fb(dev, "create-logical-partition", "psl_meta", str(MIB), check=True)
        table = dev.snapshot_table()
        r = self.fb(dev, "create-logical-partition", "psl_home", str(MIB), check=False)
        self.assertIn("FAILED (remote: 'simulated failure (psl-simdev fault injection)')", r.stderr)
        self.assertIn("fastboot: error: Command failed", r.stderr)
        self.assertEqual(dev.snapshot_table(), table)                # 失败的那条什么都没改
        self.fb(dev, "create-logical-partition", "psl_home", str(MIB), check=True)   # 只触发一次
        st = self.state(dev)
        self.assertEqual(len(st["fired"]), 1)
        self.assertEqual((st["fired"][0]["fault"], st["fired"][0]["write"], st["fired"][0]["cmd"]),
                         (0, 2, ["create-logical-partition", "psl_home"]))
        self.assertEqual(st["counters"]["writes"], 3)
        self.assertFalse(st["offline"])
        e = self.log(dev)[2]
        self.assertEqual((e["result"], e["wrote"], e["fault"]), ("fail", False, "fail"))
        # 计数归零后可以重新安排
        dev.set(reset_counters=True, faults=["nth-write=1"])
        self.fb(dev, "delete-logical-partition", "psl_home", check=False)
        self.fb(dev, "delete-logical-partition", "psl_home", check=True)

    def test_named_command_and_partition(self):
        dev = self.make()
        dev.set(faults=["cmd=flash,part=init_boot,msg=boom", "cmd=reboot", "cmd=getvar,part=unlocked,always"])
        self.fb(dev, "flash", "vbmeta", dev.kit_dir / "vbmeta.img", check=True)       # 别的分区不受影响
        d0 = dev.digest()
        r = self.fb(dev, "flash", "init_boot", self.psl_init_boot(dev), check=False)
        self.assertIn("FAILED (remote: 'boom')", r.stderr)
        self.assertEqual(simdev.load(dev.path).digest(), d0)
        self.fb(dev, "flash", "init_boot_a", dev.kit_dir / "init_boot.img", check=True)
        self.fb(dev, "reboot", "fastboot", check=False)
        self.assertEqual(self.state(dev)["mode"], "bootloader")
        self.fb(dev, "reboot", "fastboot", check=True)
        self.fb(dev, "getvar", "unlocked", check=False)
        self.fb(dev, "getvar", "unlocked", check=False)              # always：每次都失败
        self.fb(dev, "getvar", "product", check=True)
        self.assertEqual(len(self.state(dev)["fired"]), 4)

    def test_partial_flash_then_offline_until_reconnect(self):
        dev = self.make()
        psl = self.psl_init_boot(dev)
        stock = (dev.kit_dir / "init_boot.img").read_bytes()
        dev.set(faults=[{"when": {"command": "flash", "partition": "init_boot_a"}, "action": "partial",
                         "then_offline": True}])
        r = self.fb(dev, "flash", "init_boot", psl, check=False)
        self.assertIn("FAILED (Status read failed (No such device))", r.stderr)
        got = dev.part_path("init_boot_a").read_bytes()
        half = len(stock) // 2
        self.assertEqual(got[:half], psl.read_bytes()[:half])        # 前一半是新的
        self.assertEqual(got[half:], stock[half:])                   # 后一半还是旧的
        e = self.log(dev)[-1]
        self.assertEqual((e["result"], e["wrote"], e["fault"]), ("fail", True, "partial"))
        self.assertTrue(self.state(dev)["offline"])
        # 掉线：之后的命令全部失败，devices 什么都不列
        self.assertEqual(self.fb(dev, "devices", check=True).stdout, "")
        for args in (("getvar", "product"), ("flash", "init_boot", dev.kit_dir / "init_boot.img"), ("reboot",)):
            r = self.fb(dev, *args, check=False)
            self.assertIn("< waiting for any device >", r.stderr)
        self.assertEqual(self.log(dev)[-1]["result"], "no-device")
        with self.assertRaises(simdev.SimError):
            simdev.load(dev.path).boot()
        self.assertEqual(dev.part_path("init_boot_a").read_bytes(), got)
        # 写了一半的 init_boot：锁不锁都启动不了正常的东西（hash 不符）
        self.assertFalse(simdev.load(dev.path).boot_verdict()["hash_ok"])
        st = simdev.reconnect(dev.path)
        self.assertFalse(st["offline"])
        self.fb(dev, "flash", "init_boot", dev.kit_dir / "init_boot.img", check=True)
        self.assertEqual(dev.part_path("init_boot_a").read_bytes(), stock)
        self.assertEqual(simdev.load(dev.path).boot_verdict()["mode"], "android")

    def test_partial_logical_ops(self):
        dev = self.make(mode="fastbootd")
        d0 = dev.digest()
        android = dev.snapshot_table()
        dev.set(faults=["cmd=create-logical-partition,partial"])
        self.fb(dev, "create-logical-partition", "psl_meta", str(MIB), check=False)
        # 只有槽 0 写进去了：槽 0 有新分区，槽 1、2 还是旧表
        self.assertIsNotNone(lp.read_metadata(str(dev.super_path), 0).find("psl_meta"))
        self.assertEqual(lp.read_metadata(str(dev.super_path), 1).table(), android)
        self.assertEqual(lp.read_metadata(str(dev.super_path), 2).table(), android)
        self.assertEqual(self.log(dev)[-1]["wrote"], True)
        # 当前槽（a）看得见它，所以能删掉；删完所有槽一致、与最初逐字节相同
        self.fb(dev, "delete-logical-partition", "psl_meta", check=True)
        self.assertEqual(simdev.load(dev.path).digest(), d0)
        # 逻辑分区写一半
        self.fb(dev, "create-logical-partition", "psl_var0", str(8 * MIB), check=True)
        img = self.image("var.img", 8 * MIB)
        with open(img, "r+b") as f:
            f.seek(6 * MIB)
            f.write(b"second half")
        dev.set(faults=["cmd=flash,partial"])
        self.fb(dev, "flash", "psl_var0", img, check=False)
        out = self.tmp / "back.img"
        lp.read_partition(str(dev.super_path), dev.metadata(), "psl_var0", str(out))
        self.assertEqual(out.read_bytes()[:4 * MIB], img.read_bytes()[:4 * MIB])
        self.assertEqual(out.read_bytes()[4 * MIB:], bytes(4 * MIB))
        self.assertEqual(list((dev.path / "tmp").glob("*")), [])     # 临时文件清掉了
        self.fb(dev, "delete-logical-partition", "psl_var0", check=True)
        self.assertEqual(simdev.load(dev.path).digest(), d0)

    def test_env_faults(self):
        dev = self.make(mode="fastbootd")
        env = {"PSL_SIMDEV_FAULT": "nth-write=2,offline"}
        self.fb(dev, "create-logical-partition", "psl_meta", str(MIB), env=env, check=True)
        r = self.fb(dev, "create-logical-partition", "psl_home", str(MIB), env=env, check=False)
        self.assertIn("FAILED (Status read failed (No such device))", r.stderr)
        self.assertIsNone(dev.metadata().find("psl_home"))
        st = self.state(dev)
        self.assertTrue(st["offline"])
        self.assertTrue(st["fired"][0]["fault"].startswith("env:"))
        self.fb(dev, "getvar", "product", env=env, check=False)
        dev.reconnect(mode="bootloader")
        self.assertEqual(self.getvar(dev, "is-userspace"), "no")
        # once：按命令名的环境变量故障只触发一次（触发记录在 state.json 里）
        env = {"PSL_SIMDEV_FAULT": '{"when": {"command": "getvar"}}'}
        self.fb(dev, "getvar", "product", env=env, check=False)
        self.fb(dev, "getvar", "product", env=env, check=True)
        r = self.fb(dev, "getvar", "product", env={"PSL_SIMDEV_FAULT": "garbage"}, check=False)
        self.assertIn("故障描述", r.stderr)


# ---------------------------------------------------------------------------------------------
class LogAndCliTest(Base):
    def test_command_log(self):
        dev = self.make()
        self.fb(dev, "devices", check=True)
        self.fb(dev, "getvar", "all", check=True)
        self.fb(dev, "reboot", "fastboot", check=True)
        self.fb(dev, "create-logical-partition", "psl_meta", str(MIB), check=True)
        self.fb(dev, "create-logical-partition", "psl_meta", str(MIB), check=False)
        self.fb(dev, "erase", "userdata", check=False)
        lines = (dev.path / "command.log").read_text().splitlines()
        log = [json.loads(l) for l in lines]
        self.assertEqual(log, dev.read_log())
        self.assertEqual([e["seq"] for e in log], [1, 2, 3, 4, 5, 6])
        self.assertEqual([e["kind"] for e in log], ["read", "read", "reboot", "write", "write", "refused"])
        self.assertEqual([e["result"] for e in log], ["ok", "ok", "ok", "ok", "fail", "refused"])
        self.assertEqual([e["wrote"] for e in log], [False, False, False, True, False, False])
        self.assertEqual([e["mode"] for e in log], ["bootloader"] * 3 + ["fastbootd"] * 3)
        self.assertEqual(log[3]["argv"], ["create-logical-partition", "psl_meta", str(MIB)])
        self.assertEqual(log[4]["error"], "Partition already exists")
        for e in log:
            self.assertTrue({"seq", "argv", "cmd", "mode", "kind", "result", "wrote"} <= set(e))
        st = self.state(dev)
        self.assertEqual((st["counters"]["commands"], st["counters"]["writes"]), (5, 2))
        # digest 不受 command.log 和计数影响；state.json 没有留下临时文件
        self.assertEqual(simdev.load(dev.path).digest(include_state=True),
                         simdev.load(dev.path).digest(include_state=True))
        self.assertEqual([p.name for p in dev.path.glob("state.json.*")], [])
        dev.clear_log()
        self.assertEqual(dev.read_log(), [])
        self.fb(dev, "devices", check=True)
        self.assertEqual(dev.read_log()[0]["seq"], 7)

    def test_digest_ignores_log_and_counters(self):
        dev = self.make(fetch="all")
        d0, ds0 = dev.digest(), dev.digest(include_state=True)
        for _ in range(3):
            self.fb(dev, "getvar", "all", check=True)
        self.fb(dev, "reboot", "fastboot", check=True)
        self.fb(dev, "fetch", "init_boot", self.tmp / "f.img", check=True)
        again = simdev.load(dev.path)
        self.assertEqual((again.digest(), again.digest(include_state=True)), (d0, ds0))
        dev.set(unlocked=False)
        again = simdev.load(dev.path)
        self.assertEqual(again.digest(), d0)
        self.assertNotEqual(again.digest(include_state=True), ds0)

    def run_cli(self, *argv):
        parser = argparse.ArgumentParser(prog="psl")
        simdev.register(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["simdev"] + [str(a) for a in argv])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = args.func(args)
        return rc, out.getvalue(), err.getvalue()

    def test_register_cli(self):
        d = self.tmp / "cli"
        rc, _out, _err = self.run_cli("create", "--dir", d, "--small", "--super-size", "1G", "--unlocked")
        self.assertEqual(rc, 0)
        dev = simdev.load(d)
        self.assertTrue(dev.state["unlocked"])
        with self.assertRaises(simdev.SimError):
            self.run_cli("create", "--dir", d, "--small")
        rc, out, _ = self.run_cli("info", "--dir", d, "--json")
        info = json.loads(out)
        self.assertEqual((info["serial"], info["mode"], info["unlocked"]), ("PSLSIM0001", "bootloader", True))
        self.assertEqual(info["env"], {"PSL_SIMDEV": str(d)})
        self.assertEqual(info["fake-fastboot"], str(FASTBOOT))
        self.assertEqual(len(info["logical"]), 14)
        rc, out, _ = self.run_cli("info", "--dir", d)
        self.assertIn("system_a", out)
        self.assertIn("PSLSIM0001", out)
        rc, out, _ = self.run_cli("digest", "--dir", d, "--parts")
        self.assertEqual(out.splitlines()[-1], dev.digest())
        self.assertEqual(len(out.splitlines()), len(dev.gpt) + 1)
        rc, _, _ = self.run_cli("set", "--dir", d, "--unlocked", "no", "--fetch", "none", "--snapshot-status",
                                "merging", "--battery", "unknown", "--slot", "b", "--slot-successful", "b=yes",
                                "--fault", "nth-write=1;cmd=reboot,offline", "--mode", "fastbootd")
        st = simdev.load(d).state
        self.assertEqual((st["unlocked"], st["fetch"], st["snapshot-update-status"], st["battery-soc"],
                          st["current-slot"], st["mode"], len(st["faults"])),
                         (False, "none", "merging", None, "b", "fastbootd", 2))
        self.assertTrue(st["slots"]["b"]["successful"])
        with self.assertRaises(simdev.SimError):
            self.run_cli("set", "--dir", d)
        self.fb(d, "reboot", "bootloader", check=False)             # 故障：reboot 失败并掉线
        self.assertTrue(simdev.load(d).state["offline"])
        rc, _, _ = self.run_cli("reconnect", "--dir", d, "--mode", "bootloader")
        self.assertEqual((simdev.load(d).state["offline"], simdev.load(d).state["mode"]), (False, "bootloader"))
        self.run_cli("set", "--dir", d, "--clear-faults", "--reset-counters", "--unlocked", "yes", "--slot", "a",
                     "--snapshot-status", "none")
        self.assertEqual(simdev.load(d).state["faults"], [])
        rc, out, _ = self.run_cli("boot", "--dir", d, "--dry-run", "--json")
        self.assertEqual(json.loads(out)["mode"], "android")
        self.assertEqual(simdev.load(d).state["mode"], "bootloader")
        rc, out, _ = self.run_cli("boot", "--dir", d)
        self.assertTrue(out.startswith("android"))
        self.assertEqual(simdev.load(d).state["mode"], "android")
        rc, out, _ = self.run_cli("log", "--dir", d)
        self.assertIn("reboot bootloader", out)
        rc, out, _ = self.run_cli("log", "--dir", d, "--json", "--writes")
        self.assertEqual(out, "")
        self.run_cli("log", "--dir", d, "--clear")
        self.assertEqual(simdev.load(d).read_log(), [])
        self.assertEqual(simdev.default_dir("x").name, "x")
        with self.assertRaises(simdev.SimError):
            simdev.default_dir("../x")


if __name__ == "__main__":
    unittest.main()
