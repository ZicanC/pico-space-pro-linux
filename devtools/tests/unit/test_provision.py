"""psl install / psl restore（psl/provision.py）在模拟设备上的测试：provision/DESIGN.md §6 的安全性质 1–7、
真机闸门、命令白名单、前提检查、回滚和还原。

全部用 `psl simdev` 的小号模拟设备（临时目录）和 simdev.make_test_image 的测试镜像；不需要 docker，
不会启动真的 fastboot（真机路径只在 mock 掉 subprocess 的情况下碰）。相互独立的场景用线程并行跑
（时间都花在假 fastboot 的子进程上）。
"""
import argparse
import contextlib
import gzip
import io
import itertools
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import avb, cli, lp, simdev  # noqa: E402
from psl import common as C  # noqa: E402
from psl import provision as P  # noqa: E402

BIN = Path(__file__).resolve().parents[2] / "bin" / "psl"
TMP = None
DIGEST = None                                           # 小号模拟设备自带恢复包的 vbmeta digest（每台都一样）
IMG = {}
_patches = []
READ_ONLY = ("getvar", "devices", "fetch")


def setUpModule():
    global TMP, DIGEST
    TMP = Path(tempfile.mkdtemp(prefix="psl-test-provision-"))
    DIGEST = simdev.create(TMP / "dev-digest", small=True).kit_vbmeta_digest()
    for key, label, size in (("meta_image", "psl-meta", 256 << 10), ("home_image", "psl-home", 256 << 10),
                             ("var_image", "psl-var", 256 << 10), ("rootfs", "psl-root", 1 << 20)):
        IMG[key] = str(simdev.make_test_image(TMP / "images" / (key + ".ext4"), size, label))
    for target in ((P, "_say"), (C, "info"), (C, "warn")):
        p = mock.patch.object(target[0], target[1], lambda *a, **k: None)
        p.start()
        _patches.append(p)


def tearDownModule():
    for p in _patches:
        p.stop()
    shutil.rmtree(str(TMP), ignore_errors=True)


_counter = itertools.count()


def new_device(**kw):
    """新的小号模拟设备（默认已解锁、bootloader 模式）→ provision.Device。
    fetch 用 simdev 的默认值 "user-build"：和量产真机一样读不回分区，所以 iopts() / cli_images() 默认带
    --vbmeta-digest（证据 (b)）。要测“读回比对”的场景显式传 fetch="all"。"""
    kw.setdefault("unlocked", True)
    path = TMP / ("dev%d" % next(_counter))
    simdev.create(path, small=True, **kw)
    return P.open_sim_device(str(path), wait_timeout=2)


def iopts(**over):
    o = dict(IMG, kit=None, init_boot=None, root_mode="rw", vbmeta="keep", no_reboot=False, reinstall=False,
             skip_battery_check=False, vbmeta_digest=DIGEST, init_boot_unverified=False)
    o.update(over)
    return o


def ropts(**over):
    o = dict(kit=None, keep_data=False, no_reboot=False, vbmeta_digest=None, kit_unverified=False,
             init_boot_only=False, flash_vbmeta=False)
    o.update(over)
    return o


def sim_of(dev):
    return simdev.load(dev.sim.path)                    # 重新读 state.json


def log(dev):
    return sim_of(dev).read_log()


def write_entries(dev):
    return [e for e in log(dev) if e["kind"] in ("write", "refused") or e.get("wrote")]


def non_read_entries(dev):
    return [e for e in log(dev) if not e["cmd"] or e["cmd"][0] not in READ_ONLY]


def install(dev, **over):
    plan, _ctx = P.plan_install(dev, iopts(**over))
    if not plan.ok:
        raise AssertionError("前提检查没有通过：%s" % [(r["id"], r["message"]) for r in plan.preflight if not r["ok"]])
    return P.execute_install(dev, plan)


def restore(dev, **over):
    plan, _ctx = P.plan_restore(dev, ropts(**over))
    if not plan.ok:
        raise AssertionError("还原的前提检查没有通过：%s" % [(r["id"], r["message"]) for r in plan.preflight if not r["ok"]])
    return P.execute_restore(dev, plan)


def to_bootloader(dev):
    sim_of(dev).reconnect("bootloader")


def psl_parts(dev):
    return sorted(row[0] for row in sim_of(dev).snapshot_table() if row[0].startswith("psl_"))


def parallel(fns):
    with ThreadPoolExecutor(max_workers=6) as ex:
        futures = [ex.submit(f) for f in fns]
        return [f.result() for f in futures]


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


def cli_sub(argv):
    """在子进程里跑 bin/psl（并行的场景用它：不碰本进程的 stdout / 全局状态）。"""
    cp = subprocess.run([sys.executable, str(BIN)] + argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return cp.returncode, cp.stdout, cp.stderr


HEAVY = {}
FUTURES = {}


def run_heavy():
    """第一次用到时把所有登记的场景一起跑完（全部跑完才返回：别的测试会 mock subprocess，不能和它们同时跑）。"""
    if FUTURES:
        return
    pool = ThreadPoolExecutor(max_workers=8)
    for key, (cls, name, fn) in HEAVY.items():
        FUTURES[key] = pool.submit(fn, cls(name))
    pool.shutdown(wait=True)


def heavy(cls):
    """类里的每个 test_* 都要开模拟设备、跑很多次假 fastboot：第一次用到时用线程池一起跑完，
    测试方法本身只取结果（断言失败照常算在这个方法头上）。方法体不能改全局状态（mock、redirect）。"""
    for name, fn in list(vars(cls).items()):
        if not name.startswith("test_"):
            continue
        key = "%s.%s" % (cls.__name__, name)
        HEAVY[key] = (cls, name, fn)

        def wrapper(self, _key=key):
            run_heavy()
            return FUTURES[_key].result()
        wrapper.__name__ = name
        wrapper.__doc__ = fn.__doc__
        setattr(cls, name, wrapper)
    return cls


def cli_images():
    return ["--rootfs", IMG["rootfs"], "--var-image", IMG["var_image"], "--home-image", IMG["home_image"],
            "--meta-image", IMG["meta_image"], "--vbmeta-digest", DIGEST]


def failed_ids(plan):
    return [r["id"] for r in plan.preflight if not r["ok"]]


# ------------------------------------------------------------------------------------------------
class WhitelistTest(unittest.TestCase):
    """性质 6：只可能发出白名单里的命令；别的在启动子进程之前就抛错。"""

    BAD = [
        [], ["erase", "userdata"], ["format", "userdata"], ["format:ext4", "userdata"], ["flashing", "unlock"],
        ["flashing", "lock"], ["oem", "unlock"], ["set_active", "b"], ["-w"], ["update", "x.zip"], ["flashall"],
        ["wipe-super", "/abs/super.img"], ["boot", "/abs/boot.img"], ["reboot", "recovery"], ["reboot", "edl"],
        ["reboot", "bootloader", "extra"], ["reboot-bootloader"],
        ["flash", "userdata", "/abs/x.img"], ["flash", "boot", "/abs/x.img"], ["flash", "boot_a", "/abs/x.img"],
        ["flash", "super", "/abs/x.img"], ["flash", "persist", "/abs/x.img"], ["flash", "modem_a", "/abs/x.img"],
        ["flash", "vbmeta_system", "/abs/x.img"], ["flash", "vbmeta_system_a", "/abs/x.img"],
        ["flash", "system_a", "/abs/x.img"], ["flash", "psl_home"], ["flash", "psl_home", "relative.img"],
        ["flash", "init_boot", "/abs/x.img", "extra"], ["flash", "--slot", "all"],
        ["flash", "init_boot_c", "/abs/x.img"], ["flash", "PSL_home", "/abs/x.img"],
        ["--disable-verity", "flash", "vbmeta", "/abs/x.img"], ["flash", "vbmeta", "--disable-verification"],
        ["create-logical-partition", "system_a", "4096"], ["create-logical-partition", "userdata", "4096"],
        ["create-logical-partition", "psl_x", "lots"], ["create-logical-partition", "psl_x"],
        ["create-logical-partition", "psl_", "4096"], ["create-logical-partition", "psl_x;rm", "4096"],
        ["delete-logical-partition", "system_a"], ["delete-logical-partition", "vendor_b"],
        ["delete-logical-partition", "psl_home", "--force"], ["delete-logical-partition", "userdata"],
        ["resize-logical-partition", "psl_home", "0"], ["resize-logical-partition", "system_a", "0"],
        ["getvar"], ["getvar", "all", "x"], ["getvar", "a b"], ["devices", "-l"],
        ["fetch", "userdata", "/abs/x"], ["fetch", "boot_a", "/abs/x"], ["fetch", "super", "/abs/x"],
        ["snapshot-update", "cancel"], ["gsi", "wipe"], ["continue"], ["stage", "/abs/x"],
    ]
    GOOD = {
        "read": [["devices"], ["getvar", "all"], ["getvar", "partition-size:super"], ["getvar", "is-userspace"],
                 ["fetch", "init_boot_a", "/abs/o"], ["fetch", "vbmeta_b", "/abs/o"], ["fetch", "psl_root0", "/abs/o"]],
        "reboot": [["reboot"], ["reboot", "bootloader"], ["reboot", P.FB]],
        "write": [["create-logical-partition", "psl_meta", "16777216"], ["delete-logical-partition", "psl_root1"],
                  ["flash", "psl_home", "/abs/home.img"], ["flash", "init_boot", "/abs/i.img"],
                  ["flash", "init_boot_a", "/abs/i.img"], ["flash", "vbmeta_b", "/abs/v.img"],
                  ["flash", "vbmeta", "/abs/v.img"]],
    }

    def test_bad_commands_raise_before_spawn(self):
        fb = P.Fastboot(["/nonexistent/should-never-run"], "PSLSIM0001")
        with mock.patch.object(P.subprocess, "run", side_effect=AssertionError("不应启动子进程")):
            for args in self.BAD:
                with self.assertRaises(P.ProvisionError, msg=args):
                    P.check_command(args)
                with self.assertRaises(P.ProvisionError, msg=args):
                    fb.run(args)
                with self.assertRaises(P.ProvisionError, msg=args):
                    fb.argv(args)
        self.assertEqual(fb.sent, [])

    def test_good_commands(self):
        for kind, cmds in self.GOOD.items():
            for args in cmds:
                self.assertEqual(P.check_command(args), kind, args)

    def test_argv_is_a_list_with_serial(self):
        fb = P.Fastboot(["/x/python", "/x/fake"], "PSLSIM0001")
        self.assertEqual(fb.argv(["getvar", "product"]), ["/x/python", "/x/fake", "-s", "PSLSIM0001", "getvar", "product"])
        with self.assertRaises(P.ProvisionError):
            P.Fastboot(["x"], "bad serial; rm -rf")
        cp = subprocess.CompletedProcess([], 0, b"", b"product: swan\nFinished. Total time: 0.001s\n")
        with mock.patch.object(P.subprocess, "run", return_value=cp) as run:
            self.assertEqual(fb.getvar("product"), "swan")
        self.assertIsInstance(run.call_args[0][0], list)
        self.assertNotIn("shell", run.call_args[1])

    def test_getvar_parsing_and_timeout(self):
        fb = P.Fastboot(["x"], "S1")
        err = (b"(bootloader) partition-size:boot_a: 0x6000000\n(bootloader) is-userspace:no\n"
               b"(bootloader) slot-successful:a:yes\nall: \nFinished. Total time: 0.001s\n")
        with mock.patch.object(P.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"", err)):
            v = fb.getvar_all()
        self.assertEqual(v, {"partition-size:boot_a": "0x6000000", "is-userspace": "no", "slot-successful:a": "yes"})
        with mock.patch.object(P.subprocess, "run", side_effect=subprocess.TimeoutExpired(["x"], 1)):
            res = fb.run(["getvar", "product"])
            self.assertTrue(res.timed_out)
            self.assertFalse(res.ok)
            with self.assertRaises(P.CommandFailed):
                fb.check(["reboot", "bootloader"])
        fail = subprocess.CompletedProcess([], 1, b"", b"getvar:x FAILED (remote: 'GetVar Variable Not found')\n")
        with mock.patch.object(P.subprocess, "run", return_value=fail):
            self.assertIsNone(fb.getvar("x"))
            self.assertIsNone(fb.getvar_all())


# ------------------------------------------------------------------------------------------------
class GateTest(unittest.TestCase):
    """真机闸门（DESIGN §7）。"""

    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="psl-gate-", dir=str(TMP)))
        self.good = self.d / "good"
        self.good.write_text("stage0-confirmed: yes\nserial: ABC123\ni-accept-the-risk-of-bricking-this-device\n")
        self.other = self.d / "other"
        self.other.write_text("stage0-confirmed: yes\nserial: ZZZ999\ni-accept-the-risk-of-bricking-this-device\n")
        self.partial = self.d / "partial"
        self.partial.write_text("stage0-confirmed: yes\nserial: ABC123\n")

    def test_truth_table(self):
        files = [None, self.d / "missing", self.other, self.partial, self.good]
        n_ok = 0
        for f, serial, flag, tty, typed, done in itertools.product(
                files, [None, "", "ABC123"], [False, True], [False, True], [None, "ZZZ999", "ABC123", "ABC123\n"],
                [False, True, 1, "yes"]):
            ok, reasons = P.gate_real_device(f, serial, flag, tty, typed, done)
            want = (f == self.good and serial == "ABC123" and flag and tty and typed in ("ABC123", "ABC123\n")
                    and done is True)
            self.assertEqual(ok, want, (f, serial, flag, tty, typed, done, reasons))
            self.assertEqual(ok, not reasons)
            if done is not True:
                self.assertFalse(ok)
                self.assertTrue(any("REAL_DEVICE_STAGE0_DONE" in r for r in reasons))
            n_ok += ok
        self.assertEqual(n_ok, 2)

    def test_dry_run_gate(self):
        for f, serial, flag, tty, typed, done in itertools.product(
                [None, self.good], [None, "ABC123"], [False, True], [False, True], [None, "ABC123"], [False, True]):
            ok, _ = P.gate_real_device(f, serial, flag, tty, typed, done, execute=False)
            self.assertEqual(ok, bool(done and flag and serial), (f, serial, flag, tty, typed, done))

    def test_constant_is_false(self):
        self.assertIs(P.REAL_DEVICE_STAGE0_DONE, False)
        src = Path(P.__file__).read_text()
        self.assertIn("\nREAL_DEVICE_STAGE0_DONE = False\n", src)
        self.assertEqual(src.count("REAL_DEVICE_STAGE0_DONE ="), src.count("REAL_DEVICE_STAGE0_DONE = False"))
        self.assertNotIn("environ.get(\"PSL_REAL", src)

    def _args(self, **kw):
        ns = argparse.Namespace(device="real", serial="ABC123", real_device=True, wait_timeout=None)
        ns.__dict__.update(kw)
        return ns

    def test_everything_but_the_constant(self):
        """解锁文件、--real-device --serial、终端确认都满足，常量是 False → 仍然拒绝，不启动任何进程。"""
        stdin = mock.Mock()
        stdin.isatty.return_value = True
        stdin.readline.return_value = "ABC123\n"
        err = io.StringIO()
        with mock.patch.object(P, "UNLOCK_FILE", self.good), mock.patch.object(sys, "stdin", stdin), \
                mock.patch.object(P.subprocess, "run", side_effect=AssertionError("不应启动子进程")), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("不应启动子进程")), \
                contextlib.redirect_stderr(err):
            for execute in (True, False):
                self.assertIsNone(P._resolve_device(self._args(), execute))
            stdin.readline.assert_not_called()          # 常量为 False 时连确认都不问
            with self.assertRaises(P.ProvisionError):
                P._open_real_device("ABC123", 1)
            fb = P.Fastboot([P.FB], "ABC123", real=True)
            for args in (["getvar", "all"], ["devices"], ["reboot"]):
                with self.assertRaises(P.ProvisionError):
                    fb.run(args)
        self.assertIn("REAL_DEVICE_STAGE0_DONE", err.getvalue())

    def test_gate_open_path_only_with_constant(self):
        """把常量 patch 成 True（只在这个测试里，subprocess 全部 mock 掉）：闸门的其余条件才起作用。"""
        stdin = mock.Mock()
        stdin.isatty.return_value = True
        stdin.readline.return_value = "ABC123\n"
        err = io.StringIO()
        with mock.patch.object(P, "REAL_DEVICE_STAGE0_DONE", True), mock.patch.object(sys, "stdin", stdin), \
                mock.patch.object(P.subprocess, "run", side_effect=AssertionError("不应启动子进程")), \
                contextlib.redirect_stderr(err):
            with mock.patch.object(P, "UNLOCK_FILE", self.d / "missing"):
                self.assertIsNone(P._resolve_device(self._args(), True))
            with mock.patch.object(P, "UNLOCK_FILE", self.other):
                self.assertIsNone(P._resolve_device(self._args(), True))
            with mock.patch.object(P, "UNLOCK_FILE", self.good):
                self.assertIsNone(P._resolve_device(self._args(real_device=False), True))
                self.assertIsNone(P._resolve_device(self._args(serial=None), True))
                stdin.readline.return_value = "WRONG\n"
                self.assertIsNone(P._resolve_device(self._args(), True))
                stdin.readline.return_value = "ABC123\n"
                stdin.isatty.return_value = False
                self.assertIsNone(P._resolve_device(self._args(), True))
                stdin.isatty.return_value = True
                dev = P._resolve_device(self._args(), True)
            self.assertEqual((dev.kind, dev.serial, dev.fb.binary, dev.fb.real), ("real", "ABC123", [P.FB], True))
            self.assertIsNone(dev.sim)
        # 常量回到 False：已经造出来的真机传输层也不会启动进程
        with mock.patch.object(P.subprocess, "run", side_effect=AssertionError("不应启动子进程")):
            with self.assertRaises(P.ProvisionError):
                dev.fb.run(["getvar", "all"])

    def test_cli_never_spawns_real_fastboot(self):
        """PATH 最前面放一个会记录调用的假 fastboot：任何参数组合都不会启动它。"""
        d = self.d / "bin"
        d.mkdir()
        marker = self.d / "called"
        for tool in ("fastboot", "adb", "edl"):
            f = d / tool
            f.write_text("#!/bin/sh\necho \"$0 $*\" >> %s\nexit 0\n" % marker)
            f.chmod(f.stat().st_mode | stat.S_IEXEC)
        env = dict(os.environ, PATH=str(d) + os.pathsep + os.environ.get("PATH", ""),
                   REAL_DEVICE_STAGE0_DONE="1", PSL_REAL_DEVICE_STAGE0_DONE="True", PSL_REAL_DEVICE="1",
                   ANDROID_SERIAL="ABC123")
        real = ["--device", "real"]
        full = real + ["--real-device", "--serial", "ABC123"]
        cases = []
        for cmd in ("install", "restore"):
            cases += [[cmd] + real, [cmd] + real + ["--execute"], [cmd] + full, [cmd] + full + ["--execute"],
                      [cmd] + full + ["--execute", "--yes-delete-psl-data", "--json"],
                      [cmd, "--device", "ABC123", "--real-device", "--serial", "ABC123", "--execute"],
                      [cmd, "--execute"], [cmd]]
        cases += [["install"] + full + ["--rollback"], ["install"] + full + ["--reinstall", "--execute",
                                                                              "--yes-delete-psl-data"],
                  ["install"] + full + ["--execute", "--skip-battery-check", "--init-boot-unverified",
                                        "--vbmeta", "disable-verification", "--vbmeta-digest", "0" * 64],
                  ["restore"] + full + ["--execute", "--keep-data", "--kit-unverified-i-accept"]]

        def one(argv):
            cp = subprocess.run([sys.executable, str(BIN)] + argv, env=env, capture_output=True, text=True,
                                stdin=subprocess.DEVNULL)
            return argv, cp

        for argv, cp in parallel([lambda a=a: one(a) for a in cases]):
            self.assertNotEqual(cp.returncode, 0, (argv, cp.stdout, cp.stderr))
            if "--device" in argv:
                self.assertEqual(cp.returncode, P.GATE_EXIT, (argv, cp.stderr))
                self.assertIn("拒绝操作真机", cp.stderr)
        self.assertFalse(marker.exists(), marker.read_text() if marker.exists() else "")
        self.assertFalse(P.UNLOCK_FILE.exists(), "测试和工具都不得创建 REAL-DEVICE-UNLOCK")

    def test_sim_device_rejects_real_flag(self):
        dev = new_device()
        rc, _out, err = run_cli(["install", "--device", "sim:%s" % dev.sim.path, "--real-device", "--serial", "X"])
        self.assertEqual(rc, 1)
        self.assertEqual(log(dev), [])


# ------------------------------------------------------------------------------------------------
class RamdiskTest(unittest.TestCase):
    """“PSL init_boot 里的原厂 ramdisk 来自同一个 kit”的核对（lz4 legacy + cpio，stageA 的实际布局）。"""

    @staticmethod
    def lz4_legacy(data, block=4096):
        """只用字面量的 lz4 legacy 帧（合法，但不压缩），每块 block 字节。"""
        out = bytearray(P.LZ4_LEGACY_MAGIC)
        for i in range(0, len(data), block):
            chunk = data[i:i + block]
            n = len(chunk)
            tok = bytearray([min(n, 15) << 4])
            if n >= 15:
                rest = n - 15
                tok += b"\xff" * (rest // 255) + bytes([rest % 255])
            body = bytes(tok) + chunk
            out += struct.pack("<I", len(body)) + body
        return bytes(out)

    def test_lz4_block_with_matches(self):
        # 字面量 "abcd"，然后偏移 4、长度 12 的重叠匹配（4 + 8），再 "XY" 结尾
        block = bytes([0x48]) + b"abcd" + struct.pack("<H", 4) + bytes([0x20]) + b"XY"
        frame = P.LZ4_LEGACY_MAGIC + struct.pack("<I", len(block)) + block
        self.assertEqual(P.lz4_legacy_decompress(frame), b"abcd" + b"abcd" * 3 + b"XY")
        # 偏移 1 的游程
        block = bytes([0x1f]) + b"z" + struct.pack("<H", 1) + bytes([10])
        frame = P.LZ4_LEGACY_MAGIC + struct.pack("<I", len(block)) + block
        self.assertEqual(P.lz4_legacy_decompress(frame), b"z" * (1 + 15 + 10 + 4))
        data = os.urandom(10000)
        self.assertEqual(P.lz4_legacy_decompress(self.lz4_legacy(data)), data)
        with self.assertRaises(P.ProvisionError):
            P.lz4_legacy_decompress(b"nope")
        bad = bytes([0x0f]) + struct.pack("<H", 9)       # 偏移指到数据之前
        with self.assertRaises(P.ProvisionError):
            P.lz4_legacy_decompress(P.LZ4_LEGACY_MAGIC + struct.pack("<I", len(bad)) + bad)

    STOCK = [(b"init", 0o100755, b"stock init binary"), (b"system", 0o040755, b""),
             (b"system/etc", 0o040755, b""), (b"system/etc/ramdisk.prop", 0o100644, b"ro.x=1\n"),
             (b"first_stage", 0o120777, b"init")]

    def merged(self, change=None, drop=None):
        """stageA 的做法：原厂 /init → /init.android，加上 PSL 的文件，重新打包。"""
        entries = []
        for name, mode, data in self.STOCK:
            if name == drop:
                continue
            if name == change:
                data = data + b"!"
            entries.append((b"init.android" if name == b"init" else name, mode, data))
        entries += [(b"init", 0o100755, b"psl init"), (b"bin", 0o040755, b""), (b"bin/busybox", 0o100755, b"bb")]
        return simdev._cpio_newc(sorted(entries))

    def test_stagea_layout(self):
        stock = self.lz4_legacy(simdev._cpio_newc(self.STOCK))
        ok, msg = P.check_stock_ramdisk_in_psl(stock, self.lz4_legacy(self.merged()))
        self.assertTrue(ok, msg)
        self.assertIn("3 个文件条目", msg)
        ok, msg = P.check_stock_ramdisk_in_psl(stock, gzip.compress(self.merged()))   # gzip 也认
        self.assertTrue(ok, msg)
        for kw in ({"change": b"init"}, {"change": b"system/etc/ramdisk.prop"}, {"drop": b"first_stage"},
                   {"drop": b"system/etc"}, {"change": b"first_stage"}):
            ok, msg = P.check_stock_ramdisk_in_psl(stock, self.lz4_legacy(self.merged(**kw)))
            self.assertFalse(ok, kw)
            self.assertIn("对不上", msg)

    def test_other_shapes(self):
        stock = simdev._cpio_newc(self.STOCK)
        extra = simdev._cpio_newc([(b"psl", 0o040755, b"")])
        self.assertTrue(P.check_stock_ramdisk_in_psl(stock, stock + extra)[0])          # 原样在前
        self.assertFalse(P.check_stock_ramdisk_in_psl(stock, stock)[0])                 # 就是原厂镜像
        self.assertFalse(P.check_stock_ramdisk_in_psl(b"", stock)[0])
        ok, msg = P.check_stock_ramdisk_in_psl(stock, b"garbage that is not a ramdisk")
        self.assertFalse(ok)
        self.assertIn("无法核对", msg)
        # 相接的两个 cpio：后面的覆盖前面的
        e = P.ramdisk_entries(stock + simdev._cpio_newc([(b"init", 0o100755, b"new")]))
        self.assertEqual(e["init"][1], b"new")
        self.assertEqual(e["first_stage"][0], 0o120000)


# ------------------------------------------------------------------------------------------------
@heavy
class PreflightTest(unittest.TestCase):
    def test_init_boot_ramdisk_check(self):
        dev = new_device()
        kit = dev.sim.kit_dir
        plan, _ = P.plan_install(dev, iopts(init_boot=str(kit / "init_boot.img")))      # 原厂镜像当 PSL 用
        self.assertEqual(failed_ids(plan), ["9", "10"])
        # 用另一个“原厂 ramdisk”造的 PSL init_boot
        other = TMP / "other-psl-init_boot.img"
        other.write_bytes(avb.make_boot_image(simdev._cpio_newc([(b"init", 0o100755, b"another vendor build")])
                                              + simdev._psl_ramdisk_extra(), header_version=4))
        avb.add_hash_footer(other, 8 << 20, "init_boot")
        plan, _ = P.plan_install(dev, iopts(init_boot=str(other)))
        self.assertEqual(failed_ids(plan), ["9", "10"])
        self.assertIn("对不上", [r for r in plan.preflight if r["id"] == "9"][0]["message"])
        plan, _ = P.plan_install(dev, iopts(init_boot=str(other), init_boot_unverified=True))
        self.assertTrue(plan.ok)                                                        # 只对模拟设备放行
        self.assertEqual(non_read_entries(dev), [])

    def test_dry_run_is_read_only(self):
        """性质 1：不带 --execute 时 command.log 里只有 getvar / devices / fetch。"""
        dev = new_device()
        before = dev.sim.digest()
        spec = "sim:%s" % dev.sim.path
        rc, out, _err = cli_sub(["install", "--device", spec] + cli_images())
        self.assertEqual(rc, 0, out)
        self.assertIn("演练", out)
        for n in range(1, 14):
            self.assertRegex(out, r"\[PASS[^\]]*\] %d " % n)
        self.assertIn("create-logical-partition psl_root0", out)
        rc, out, _err = cli_sub(["install", "--device", spec, "--json"] + cli_images())
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertEqual([s["id"] for s in data["steps"]],
                         ["I%d" % i for i in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16)])
        self.assertEqual(len(data["preflight"]), 13)
        rc, out, _err = cli_sub(["restore", "--device", spec, "--vbmeta-digest", DIGEST])
        self.assertEqual(rc, 0, out)
        self.assertIn("不可逆", out)
        rc, out, _err = cli_sub(["restore", "--device", spec, "--json", "--vbmeta-digest", DIGEST])
        self.assertEqual(json.loads(out)["kind"], "restore")
        rc, out, _err = cli_sub(["install", "--device", spec, "--rollback"])       # 回滚的演练也只读
        self.assertEqual(rc, 0, out)
        self.assertFalse(dev.backup_path.exists())      # 演练不写 backup.json，只写候选清单
        self.assertTrue(dev.candidate_path.exists())
        entries = log(dev)
        self.assertGreater(len(entries), 8)
        for e in entries:
            self.assertIn(e["cmd"][0], READ_ONLY, e)
            self.assertEqual(e["kind"], "read", e)
            self.assertFalse(e["wrote"], e)
        self.assertEqual(sim_of(dev).state["counters"]["writes"], 0)
        self.assertEqual(sim_of(dev).state["mode"], "bootloader")
        self.assertEqual(dev.sim.digest(), before)
        self.assertIsNone(P.load_journal(dev))

    def test_locked_refuses_with_zero_writes(self):
        """性质 2：锁定的 bootloader → 拒绝，零写命令。"""
        dev = new_device(unlocked=False)
        before = dev.sim.digest()
        spec = "sim:%s" % dev.sim.path
        for argv in (["install", "--device", spec, "--execute"] + cli_images(),
                     ["install", "--device", spec] + cli_images(),
                     ["restore", "--device", spec, "--execute", "--yes-delete-psl-data"],
                     ["install", "--device", spec, "--execute", "--reinstall", "--yes-delete-psl-data"] + cli_images()):
            rc, out, _err = cli_sub(argv)
            self.assertEqual(rc, 1, argv)
            self.assertRegex(out, r"\[FAIL\] 2 ")
            self.assertIn("不提供解锁", out)
        self.assertEqual(non_read_entries(dev), [])
        self.assertEqual(write_entries(dev), [])
        self.assertEqual(dev.sim.digest(), before)
        self.assertIsNone(P.load_journal(dev))
        with self.assertRaises(P.ProvisionError):
            P.execute_install(dev, P.plan_install(dev, iopts())[0])
        self.assertEqual(non_read_entries(dev), [])

    def test_kit_evidence(self):
        """性质 3：没有备份哈希或恢复手段的证据 → 拒绝，零写命令。"""
        dev = new_device(fetch="all")
        sizes = dev.sim.gpt
        # 没有 kit / kit 不全
        self.assertIn("6", failed_ids(P.plan_install(dev, iopts(kit=str(TMP / "no-such-kit")))[0]))
        empty = TMP / "kit-empty"
        empty.mkdir()
        shutil.copy(str(dev.sim.kit_dir / "init_boot.img"), str(empty / "init_boot.img"))
        plan = P.plan_install(dev, iopts(kit=str(empty)))[0]
        self.assertEqual(failed_ids(plan)[:3], ["6", "7", "8"])
        self.assertEqual(plan.steps, [])
        # 自洽、但不是这台设备的版本（vbmeta 不同）
        other = TMP / "kit-other"
        extra = TMP / "other-dtbo"
        extra.write_bytes(b"another build" * 400)
        simdev.make_stock_kit(other, sizes["init_boot_a"], sizes["vbmeta_a"], {"dtbo": extra})
        plan = P.plan_install(dev, iopts(kit=str(other)))[0]
        self.assertEqual(failed_ids(plan), ["7", "8"])
        self.assertIn("vbmeta_a", [r for r in plan.preflight if r["id"] == "7"][0]["message"])
        # 不自洽的 kit（init_boot 被改了一个字节）
        broken = TMP / "kit-broken"
        shutil.copytree(str(dev.sim.kit_dir), str(broken))
        data = bytearray((broken / "init_boot.img").read_bytes())
        data[5000] ^= 1
        (broken / "init_boot.img").write_bytes(bytes(data))
        plan = P.plan_install(dev, iopts(kit=str(broken)))[0]
        self.assertIn("6", failed_ids(plan))
        self.assertFalse(dev.backup_path.exists())
        rc, _out, _err = cli_sub(["install", "--device", "sim:%s" % dev.sim.path, "--kit", str(other), "--execute"]
                                 + cli_images())
        self.assertEqual(rc, 1)
        self.assertEqual(non_read_entries(dev), [])
        # 读不回分区的设备（默认）：别的版本的恢复包与用户给的 digest 对不上，同样拒绝
        dev2 = new_device()
        plan = P.plan_install(dev2, iopts(kit=str(other)))[0]
        self.assertEqual(failed_ids(plan), ["7", "8"])
        self.assertIn("不一致", [r for r in plan.preflight if r["id"] == "7"][0]["message"])
        self.assertEqual(non_read_entries(dev2), [])

    def test_fetch_unsupported_needs_digest(self):
        """证据 (b)：设备不支持 fetch 时要 --vbmeta-digest；错的拒绝，对的放行，而且整个流程走得通。"""
        dev = new_device(fetch="none")
        before = dev.sim.digest()
        plan = P.plan_install(dev, iopts(vbmeta_digest=None))[0]
        self.assertEqual(failed_ids(plan), ["7", "8"])
        plan = P.plan_install(dev, iopts(vbmeta_digest="ab" * 32))[0]
        self.assertEqual(failed_ids(plan), ["7", "8"])
        plan = P.plan_install(dev, iopts(vbmeta_digest="not-hex"))[0]
        self.assertEqual(failed_ids(plan), ["7", "8"])
        self.assertEqual(non_read_entries(dev), [])
        self.assertFalse(dev.backup_path.exists())
        good = avb.vbmeta_digest([(dev.sim.kit_dir / "vbmeta.img").read_bytes()])
        self.assertEqual(P.kit_vbmeta_digest(dev.sim.kit_dir, strict=False)[0], good)
        self.assertIsNone(P.kit_vbmeta_digest(dev.sim.kit_dir, strict=True)[0])       # 真机：kit 要带齐 chained 镜像
        plan, _ = P.plan_install(dev, iopts(vbmeta_digest=good.upper()))
        self.assertTrue(plan.ok, plan.preflight)
        self.assertEqual(json.loads(dev.candidate_path.read_text())["evidence"], "vbmeta-digest")
        self.assertIn("没有办法向设备核实", [r for r in plan.preflight if r["id"] == "7"][0]["message"])
        j = P.execute_install(dev, plan)
        self.assertEqual(P.load_json_backup(dev)["evidence"], "vbmeta-digest")
        self.assertEqual(j["status"], P.J_INSTALLED)
        self.assertEqual(sim_of(dev).state["mode"], "psl")
        self.assertIn("未能在设备上核对", json.dumps(j, ensure_ascii=False))
        to_bootloader(dev)
        rplan, _ = P.plan_restore(dev, ropts())
        self.assertNotIn("R2", [s.id for s in rplan.steps])       # journal 记录安装没有改 vbmeta：不刷
        j = P.execute_restore(dev, rplan)
        self.assertTrue(any("未能在设备上核对" in u for u in j["restore"]["unverified"]))
        self.assertEqual(dev.sim.digest(), before)
        self.assertEqual(sim_of(dev).state["mode"], "android")

    def test_all_checks_run_and_report(self):
        """不在第一个失败处停下：每一项都有结果。"""
        dev = new_device(unlocked=False, battery_soc=None, fetch="all")
        dev.sim.set(snapshot_status="merging", slot_unbootable={"a": True})
        plan = P.plan_install(dev, iopts())[0]
        self.assertEqual([r["id"] for r in plan.preflight], [str(i) for i in range(1, 14)])
        self.assertEqual(failed_ids(plan), ["2", "3", "4", "5", "7", "8"])
        text = P.render_plan(plan)
        self.assertEqual(text.count("[FAIL]"), 6)
        self.assertIn("拒绝执行", text)
        for r in plan.preflight:
            self.assertTrue(r["message"])
        # --skip-battery-check 只管电量
        dev2 = new_device(battery_soc=None)
        self.assertEqual(failed_ids(P.plan_install(dev2, iopts())[0]), ["5"])
        self.assertTrue(P.plan_install(dev2, iopts(skip_battery_check=True))[0].ok)
        dev2.sim.set(battery_soc=5)
        self.assertEqual(failed_ids(P.plan_install(dev2, iopts())[0]), ["5"])
        # 设备不在 fastboot 模式
        dev2.sim.set(mode="android", battery_soc=80)
        plan = P.plan_install(dev2, iopts())[0]
        self.assertFalse(plan.ok)
        self.assertEqual(plan.steps, [])
        self.assertEqual(non_read_entries(dev), [])

    def test_bad_images(self):
        dev = new_device()
        not_fs = TMP / "not-a-fs.ext4"
        with open(not_fs, "wb") as f:
            f.truncate(256 << 10)
        odd = TMP / "odd-size.ext4"
        shutil.copy(IMG["home_image"], str(odd))
        with open(odd, "ab") as f:
            f.write(b"x" * 100)
        for over in ({"home_image": str(not_fs)}, {"rootfs": str(not_fs)}, {"var_image": str(odd)},
                     {"meta_image": str(TMP / "missing.ext4")}, {"root_mode": "ro"}):
            plan = P.plan_install(dev, iopts(**over))[0]
            self.assertEqual(failed_ids(plan), ["9", "10"], over)
            self.assertEqual(plan.steps, [])

    def test_backup_manifest(self):
        dev = new_device(fetch="all")
        plan, ctx = P.plan_install(dev, iopts(no_reboot=True))
        self.assertTrue(plan.ok)
        self.assertFalse(dev.backup_path.exists())                   # 演练只写候选清单
        b = json.loads(dev.candidate_path.read_text())
        self.assertEqual(b["serial"], "PSLSIM0001")
        self.assertEqual(b["evidence"], "fetch")
        self.assertEqual((b["slot"], b["confirmed"]), ("a", False))
        self.assertEqual(sorted(b["kit"]["files"]), ["init_boot.img", "vbmeta.img"])
        self.assertEqual(b["kit"]["files"]["init_boot.img"]["sha256"], C.sha256_file(dev.sim.kit_dir / "init_boot.img"))
        self.assertEqual(b["kit"]["fingerprint"], simdev.FAKE_FINGERPRINT)
        self.assertEqual(sorted(b["device"]["partitions"]), ["init_boot_a", "vbmeta_a"])
        self.assertTrue(all(p["matches_kit"] for p in b["device"]["partitions"].values()))
        self.assertEqual(b["getvar_all"]["unlocked"], "yes")
        self.assertIsNone(b["logical"])                              # bootloader 里读不到，I2 之后补
        self.assertEqual(b["sim"]["digest"], dev.sim.digest())
        self.assertEqual(len(b["sim"]["metadata_slot_sha256"]), 3)
        self.assertEqual(len(b["sim"]["table"]), 14)
        # 执行：I1 启用清单，I2 复查通过后补上分区表和指纹并标成 confirmed
        pristine = dev.sim.digest()
        j = P.execute_install(dev, plan)
        self.assertIn("读回的 SHA-256 与镜像相同", json.dumps(j, ensure_ascii=False))
        b = P.load_json_backup(dev)
        self.assertTrue(b["confirmed"])
        self.assertEqual(len(b["logical"]), 14)
        self.assertEqual(b["fingerprint"], simdev.FAKE_FINGERPRINT)
        self.assertEqual(b["last_install"]["slot"], "a")
        self.assertEqual(b["last_install"]["vbmeta"], "keep")
        self.assertEqual(b["sim"]["digest"], pristine)
        # 审查发现 safety F6 / bugs F4：restore --keep-data 之后的演练（和再次安装）不能覆盖这份安装前的记录
        restore(dev, keep_data=True, no_reboot=True)
        self.assertEqual(psl_parts(dev), ["psl_home", "psl_var0", "psl_var1"])
        before = dev.backup_path.read_bytes()
        for mode in ("bootloader", "fastbootd"):
            sim_of(dev).set(mode=mode)
            p2, _ = P.plan_install(dev, iopts())
            self.assertEqual(dev.backup_path.read_bytes(), before, mode)
            self.assertIn("保留", [r for r in p2.preflight if r["id"] == "8"][0]["message"])
        self.assertIsNone(json.loads(dev.candidate_path.read_text())["sim"]["digest"])   # 候选清单看到的不是原厂状态
        sim_of(dev).set(mode="bootloader")
        rc, _out, _err = cli_sub(["install", "--device", "sim:%s" % dev.sim.path] + cli_images())
        self.assertEqual(dev.backup_path.read_bytes(), before)
        p2, _ = P.plan_install(dev, iopts())
        with self.assertRaises(P.ProvisionError) as cm:              # 执行：I2 复查发现留着的 psl_*，零写命令
            P.execute_install(dev, p2)
        self.assertIn("psl_home", str(cm.exception))
        self.assertIn("没有动它们", str(cm.exception))
        self.assertNotIn("安装前的状态", str(cm.exception))
        self.assertEqual(psl_parts(dev), ["psl_home", "psl_var0", "psl_var1"])
        kept = json.loads(dev.backup_path.read_text())
        kept.pop("last_install")
        orig = json.loads(before.decode())
        orig.pop("last_install")
        self.assertEqual(kept, orig)                                  # 安装前的记录还在（只更新了 last_install）
        # 之后完整还原：R10 真的拿安装前的记录来比，而不是“没有记录所以通过”
        to_bootloader(dev)
        j = restore(dev, no_reboot=True)
        text = j["restore"]["steps"][-2]["result"]
        self.assertIn("Android 的 14 个逻辑分区的名字和大小与安装前相同", text)
        self.assertIn("整机摘要与安装前相同", text)
        self.assertEqual(j["restore"]["unverified"], [])
        self.assertEqual(sim_of(dev).digest(), pristine)
        # fastbootd 里做前提检查：逻辑分区表直接记下来，空间预算和构建指纹当场核对
        dev = new_device(fetch="all", mode="fastbootd")
        plan, ctx = P.plan_install(dev, iopts())
        self.assertTrue(plan.ok)
        self.assertFalse(any(r["deferred"] for r in plan.preflight))
        b = json.loads(dev.candidate_path.read_text())
        self.assertEqual(len(b["logical"]), 14)
        self.assertEqual(b["logical"]["system_a"], 150 << 20)
        self.assertEqual(b["fingerprint"], simdev.FAKE_FINGERPRINT)

    def test_tight_super(self):
        """super 太小：fastbootd 里前提检查当场拒绝；bootloader 里推迟到 I2 之后复查，仍然零写命令。"""
        a = new_device(super_size="600M", mode="fastbootd")
        plan = P.plan_install(a, iopts())[0]
        self.assertEqual(failed_ids(plan), ["10"])
        self.assertIn("放不下", [r for r in plan.preflight if r["id"] == "10"][0]["message"])
        rc, _out, _err = cli_sub(["install", "--device", "sim:%s" % a.sim.path, "--execute"] + cli_images())
        self.assertEqual(rc, 1)
        self.assertEqual(non_read_entries(a), [])
        b = new_device(super_size="600M")
        before = b.sim.digest()
        plan = P.plan_install(b, iopts())[0]
        self.assertTrue(plan.ok)
        self.assertEqual([r["id"] for r in plan.preflight if r["deferred"]], ["10", "11", "13"])
        with self.assertRaises(P.ProvisionError) as cm:
            P.execute_install(b, plan)
        self.assertIn("放不下", str(cm.exception))
        self.assertEqual(write_entries(b), [])
        self.assertEqual([e["cmd"] for e in non_read_entries(b)], [["reboot", P.FB], ["reboot", "bootloader"]])
        self.assertEqual(b.sim.digest(), before)
        self.assertEqual(P.load_journal(b)["status"], P.J_ROLLED_BACK)
        self.assertEqual(sim_of(b).state["mode"], "bootloader")
        # 连空的 super 都放不下：bootloader 里就拒绝
        ok, msg, _ = P.space_budget(64 << 20, {}, [["psl_root0", 128 << 20]], {})
        self.assertFalse(ok)
        ok, msg, left = P.space_budget(1 << 30, {"system_a": 100 << 20}, [["psl_root0", 128 << 20]], {}, 0)
        self.assertTrue(ok)
        self.assertEqual(left, (1 << 30) - (1 << 20) - (228 << 20))
        self.assertFalse(P.space_budget(1 << 30, {"system_a": 100 << 20}, [["psl_root0", 128 << 20]], {}, left + 1)[0])


# ------------------------------------------------------------------------------------------------
@heavy
class PlanTest(unittest.TestCase):
    def test_every_step_has_undo_or_is_marked_irreversible(self):
        """性质 4：每一步要么有撤销动作，要么在计划输出里标“不可逆”。"""
        dev = new_device()
        plans = [P.plan_install(dev, iopts())[0], P.plan_install(dev, iopts(vbmeta="disable-verification"))[0],
                 P.plan_restore(dev, ropts(vbmeta_digest=DIGEST))[0],
                 P.plan_restore(dev, ropts(vbmeta_digest=DIGEST, keep_data=True))[0],
                 P.plan_restore(dev, ropts(vbmeta_digest=DIGEST, init_boot_only=True, flash_vbmeta=True))[0]]
        for plan in plans:
            self.assertTrue(plan.ok)
            self.assertGreater(len(plan.steps), 3)
            text = P.render_plan(plan)
            blocks = re.split(r"\n  (?=\S)", text)
            for s in plan.steps:
                self.assertTrue(s.irreversible != (s.undo is not None), s.id)
                block = [b for b in blocks if b.startswith("%-4s " % s.id)]
                self.assertEqual(len(block), 1, s.id)
                self.assertIn("撤销：", block[0])
                self.assertEqual("撤销：不可逆" in block[0], s.irreversible, s.id)
                for c in s.commands:
                    P.check_command(c)
                    self.assertIn("fastboot -s PSLSIM0001 " + " ".join(c), block[0])
                for c in (s.undo.commands if s.undo else []):
                    P.check_command(c)
                    self.assertIn("fastboot -s PSLSIM0001 " + " ".join(c), block[0])
                if any(P.check_command(c) == "write" for c in s.commands) and not s.irreversible:
                    if plan.kind == "install":
                        self.assertTrue(s.undo.commands, s.id)      # 安装里的写命令都有真的撤销命令
            again = P.Plan.from_dict(json.loads(json.dumps(plan.to_dict())))
            self.assertEqual(again.to_dict(), plan.to_dict())
        install, with_vbmeta, rest, keep, only = plans
        self.assertEqual([s.id for s in only.steps], ["R1", "R2", "R10", "R11"])        # 只刷回，不进 fastbootd、不删
        self.assertFalse(any(s.irreversible for s in only.steps))
        self.assertNotIn("R2", [s.id for s in rest.steps])                              # 没有记录说明改过 vbmeta：不刷
        self.assertFalse(any(s.irreversible for s in install.steps))
        self.assertIn("I13", [s.id for s in with_vbmeta.steps])
        self.assertNotIn("I13", [s.id for s in install.steps])
        self.assertEqual([s.op["name"] for s in rest.steps if s.irreversible],
                         ["psl_root1", "psl_root0", "psl_var1", "psl_var0", "psl_home", "psl_meta"])
        self.assertEqual([s.op["name"] for s in keep.steps if s.irreversible], ["psl_root1", "psl_root0", "psl_meta"])
        self.assertEqual(rest.steps[0].commands[0][:2], ["flash", "init_boot_a"])       # R1 最先做
        self.assertEqual(install.steps[-3].id, "I14")                                   # 提交点在最后
        self.assertEqual(non_read_entries(dev), [])

    def test_restore_needs_explicit_confirmation(self):
        dev = new_device()
        rc, _out, err = cli_sub(["restore", "--device", "sim:%s" % dev.sim.path, "--execute", "--vbmeta-digest", DIGEST])
        self.assertEqual(rc, 1)
        self.assertIn("--yes-delete-psl-data", err)
        self.assertEqual(non_read_entries(dev), [])


# ------------------------------------------------------------------------------------------------
@heavy
class RollbackTest(unittest.TestCase):
    def test_fault_at_every_write_command(self):
        """性质 5、6、7：对安装的第 1…N 条写命令逐一注入失败 → 回滚后设备与安装前逐字节相同、启动判定 android；
        第 N+1 条不存在，安装成功。N 由成功的那一次的 command.log 数出来，保证每一条写命令都被注入过。"""
        probe = new_device()
        plan = P.plan_install(probe, iopts())[0]
        n_writes = sum(1 for s in plan.steps for c in s.commands if P.check_command(c) == "write")
        self.assertEqual(n_writes, 11)

        def scenario(k):
            dev = new_device()
            pristine = dev.sim.digest()
            parts_before = dev.sim.part_digests()
            table_before = dev.sim.snapshot_table()
            dev.sim.set(faults=["nth-write=%d" % k])
            try:
                install(dev)
            except P.ProvisionError as e:
                st = sim_of(dev)
                self.assertEqual(len(st.state["fired"]), 1, k)
                self.assertEqual(e.code, 1, (k, str(e)))
                self.assertIn("已回滚", str(e))
                self.assertEqual(st.digest(), pristine, "第 %d 条写命令失败后没有还原" % k)
                self.assertEqual(st.snapshot_table(), table_before, k)
                self.assertEqual(st.boot_verdict()["mode"], "android", k)
                self.assertEqual(st.state["mode"], "bootloader", k)
                self.assertTrue(all(st.untouched().values()), k)
                j = P.load_journal(dev)
                self.assertEqual(j["status"], P.J_ROLLED_BACK, k)
                self.assertEqual([s["status"] for s in j["plan"]["steps"] if s["status"] == P.S_FAILED], [], k)
                self.assertTrue(P.plan_install(dev, iopts())[0].ok, k)         # 可以重新安装
                return ("rolled-back", k, None)
            st = sim_of(dev)
            self.assertEqual(st.state["fired"], [], k)
            return ("installed", k, (dev, pristine, parts_before, table_before))

        results = parallel([lambda k=k: scenario(k) for k in range(1, n_writes + 2)])
        self.assertEqual([r[0] for r in results], ["rolled-back"] * n_writes + ["installed"])
        dev, pristine, parts_before, table_before = results[-1][2]

        # ---- 成功的那一次：正好 N 条写命令，全部在白名单里；Android 的分区没有被碰过
        st = sim_of(dev)
        entries = st.read_log()
        writes = [e for e in entries if e["kind"] == "write"]
        self.assertEqual(len(writes), n_writes)
        self.assertEqual(st.state["counters"]["writes"], n_writes)
        bad = [e for e in entries if e["kind"] == "refused" or e["result"] != "ok"]
        # 唯一允许失败的命令：fetch（这台设备和量产真机一样不支持，每种模式问一次）
        self.assertTrue(all(e["cmd"][0] == "fetch" and "does not support fetch" in e["error"] for e in bad), bad)
        self.assertLessEqual(len(bad), 2)
        for e in entries:
            P.check_command(e["cmd"])
        self.assertEqual(sorted(set(e["partition"] for e in writes)),
                         ["init_boot_a", "psl_home", "psl_meta", "psl_root0", "psl_root1", "psl_var0", "psl_var1"])
        self.assertEqual(st.state["mode"], "psl")
        self.assertEqual(st.boot_verdict()["mode"], "psl")
        self.assertEqual(P.load_journal(dev)["status"], P.J_INSTALLED)
        after = st.part_digests()
        self.assertEqual(sorted(n for n in after if after[n] != parts_before[n]), ["init_boot_a", "super"])
        table = st.snapshot_table()
        self.assertEqual([r for r in table if not r[0].startswith("psl_")], table_before)   # 逐 extent 相同
        self.assertEqual(sorted(r[0] for r in table if r[0].startswith("psl_")), sorted(P.PSL_ORDER))
        self.assertTrue(all(st.untouched().values()))
        self.assertEqual(simdev.fs_superblock(st.read_logical("psl_home"))["label"], "psl-home")
        self.assertEqual(len(P.load_json_backup(dev)["logical"]), 14)
        # 已安装：再装一次被拒绝（journal 和已有的 psl_*）
        to_bootloader(dev)
        self.assertEqual(failed_ids(P.plan_install(dev, iopts())[0]), ["11"])

        # ---- 性质 7：安装 → 还原之后与刚创建时逐字节相同
        sim_of(dev).set(clear_faults=True)              # 第 N+1 条写命令的故障没有触发过，别让它落到还原头上
        j = restore(dev)
        st = sim_of(dev)
        self.assertEqual(j["status"], P.J_RESTORED)
        self.assertEqual(st.digest(), pristine)
        self.assertEqual(st.snapshot_table(), table_before)
        self.assertEqual(st.state["mode"], "android")
        self.assertEqual(st.boot_verdict()["mode"], "android")
        self.assertIn("整机摘要与安装前相同", json.dumps(j, ensure_ascii=False))
        entries = st.read_log()
        self.assertEqual([e for e in entries if e["kind"] == "refused"], [])
        for e in entries:
            P.check_command(e["cmd"])
        # 还原是幂等的：再来一次
        to_bootloader(dev)
        restore(dev)
        self.assertEqual(sim_of(dev).digest(), pristine)

    def test_partial_writes(self):
        """性质 5：写到一半失败（镜像写了一半 / 元数据只写了一个槽）→ 回滚后逐字节相同。"""
        def scenario(spec, vbmeta="keep"):
            dev = new_device()
            pristine = dev.sim.digest()
            dev.sim.set(faults=[spec])
            with self.assertRaises(P.ProvisionError) as cm:
                install(dev, vbmeta=vbmeta)
            st = sim_of(dev)
            self.assertEqual(cm.exception.code, 1, spec)
            self.assertEqual(len(st.state["fired"]), 1, spec)
            self.assertEqual(st.state["fired"][0]["action"], "partial", spec)
            self.assertTrue(any(e["result"] == "fail" and e["wrote"] for e in st.read_log()), spec)
            self.assertEqual(st.digest(), pristine, spec)
            self.assertEqual(st.boot_verdict()["mode"], "android", spec)
            self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLED_BACK, spec)

        parallel([lambda: scenario("cmd=flash,part=init_boot_a,partial"),
                  lambda: scenario("cmd=flash,part=psl_root0,partial"),
                  lambda: scenario("cmd=create-logical-partition,part=psl_var0,partial"),
                  lambda: scenario("cmd=create-logical-partition,part=psl_root1,partial"),
                  lambda: scenario("cmd=flash,part=vbmeta_a,partial", "disable-verification"),
                  lambda: scenario("cmd=flash,part=init_boot_a,partial", "disable-verification")])

    def test_vbmeta_option_roundtrip(self):
        dev = new_device()
        pristine = dev.sim.digest()
        install(dev, vbmeta="disable-verification", no_reboot=True)
        st = sim_of(dev)
        vb = avb.parse_vbmeta(st.part_path("vbmeta_a").read_bytes())
        self.assertTrue(vb.verification_disabled)
        self.assertEqual(st.state["mode"], "fastbootd")                 # --no-reboot
        self.assertEqual(st.boot_verdict()["mode"], "psl")
        plan, _ = P.plan_restore(dev, ropts(no_reboot=True))
        self.assertIn("R2", [s.id for s in plan.steps])                 # journal 记录改过 vbmeta
        P.execute_restore(dev, plan)
        st = sim_of(dev)
        self.assertEqual(st.digest(), pristine)
        self.assertEqual(st.state["mode"], "bootloader")

    def test_offline_then_reconnect(self):
        """性质 5：写到一半设备掉线 → 回滚做不了（rollback-failed，打印手工命令）→ 重连后
        psl install --rollback 和 psl restore 都能还原。"""
        def scenario(how):
            dev = new_device()
            pristine = dev.sim.digest()
            dev.sim.set(faults=["cmd=flash,part=init_boot_a,partial,offline"])
            with self.assertRaises(P.ProvisionError) as cm:
                install(dev)
            self.assertEqual(cm.exception.code, 2)
            msg = str(cm.exception)
            self.assertIn("rollback-failed", msg)
            self.assertIn("fastboot -s PSLSIM0001 flash init_boot_a %s" % (dev.sim.kit_dir.resolve() / "init_boot.img"), msg)
            self.assertEqual(msg.count("delete-logical-partition psl_meta"), 1)
            self.assertIn("fastboot -s PSLSIM0001 delete-logical-partition psl_meta", msg)
            self.assertIn("psl restore", msg)
            j = P.load_journal(dev)
            self.assertEqual(j["status"], P.J_ROLLBACK_FAILED)
            st = sim_of(dev)
            self.assertTrue(st.state["offline"])
            self.assertNotEqual(st.digest(), pristine)
            # 掉线时什么都做不了，也不会乱动
            with self.assertRaises(P.ProvisionError):
                P.execute_rollback(dev, confirm_delete_data=True)
            self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLBACK_FAILED)
            sim_of(dev).reconnect()
            # 未完成的 journal 挡住新的安装
            plan = P.plan_install(dev, iopts())[0]
            self.assertIn("12", failed_ids(plan))
            with self.assertRaises(P.ProvisionError):
                P.execute_install(dev, P.Plan.from_dict(dict(plan.to_dict(), preflight=[
                    dict(r, ok=True) for r in plan.preflight])))
            if how == "rollback":
                did, _msg = P.execute_rollback(dev, confirm_delete_data=True)
                self.assertTrue(did)
                self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLED_BACK)
                self.assertEqual(P.execute_rollback(dev)[0], False)      # 再来一次：没有要做的
            else:
                j = restore(dev, no_reboot=True)
                self.assertEqual(j["status"], P.J_RESTORED)
            st = sim_of(dev)
            self.assertEqual(st.digest(), pristine, how)
            self.assertEqual(st.boot_verdict()["mode"], "android")
            self.assertEqual(st.state["mode"], "bootloader")
            self.assertTrue(P.plan_install(dev, iopts())[0].ok)
            return dev

        parallel([lambda: scenario("rollback"), lambda: scenario("restore")])

    def test_offline_during_restore(self):
        """还原中途掉线：journal 标 restore-failed，重连后重跑还原收敛。"""
        dev = new_device()
        pristine = dev.sim.digest()
        install(dev, no_reboot=True)
        dev.sim.set(add_faults=["cmd=delete-logical-partition,part=psl_var0,partial,offline"])
        with self.assertRaises(P.ProvisionError) as cm:
            restore(dev)
        self.assertEqual(cm.exception.code, 2)
        self.assertEqual(P.load_journal(dev)["status"], P.J_RESTORE_FAILED)
        st = sim_of(dev)
        self.assertEqual(st.boot_verdict()["mode"], "android")           # R1 最先做：已经只会启动 Android
        st.reconnect()
        self.assertIn("12", failed_ids(P.plan_install(dev, iopts())[0]))
        with self.assertRaises(P.ProvisionError):
            P.execute_rollback(dev)                                      # 没做完的还原：只能接着还原
        restore(dev, no_reboot=True)
        self.assertEqual(sim_of(dev).digest(), pristine)
        self.assertEqual(P.load_journal(dev)["status"], P.J_RESTORED)


# ------------------------------------------------------------------------------------------------
@heavy
class KillTest(unittest.TestCase):
    """进程在某条命令前后被杀（测试钩子抛 BaseException，执行器不会接住它）→ journal 停在 running。"""

    def killed_install(self, stage, match):
        dev = new_device()
        pristine = dev.sim.digest()
        plan = P.plan_install(dev, iopts())[0]

        def hook(st, arg):
            if st == stage and isinstance(arg, list) and arg[:2] == match:
                raise P._Killed()

        dev.fb.hook = hook
        try:
            with self.assertRaises(P._Killed):
                P.execute_install(dev, plan)
        finally:
            dev.fb.hook = None
        j = P.load_journal(dev)
        self.assertEqual(j["status"], P.J_RUNNING)
        self.assertEqual(len([s for s in j["plan"]["steps"] if s["status"] == P.S_RUNNING]), 1)
        self.assertEqual(j["plan"]["kind"], "install")                  # journal 里有完整的计划
        self.assertTrue(all("undo" in s and "op" in s for s in j["plan"]["steps"]))
        self.assertNotEqual(sim_of(dev).digest(), pristine)
        # 未完成的 journal：拒绝新的安装（演练和执行都是）
        rc, out, _err = cli_sub(["install", "--device", "sim:%s" % dev.sim.path, "--execute"] + cli_images())
        self.assertEqual(rc, 1)
        self.assertRegex(out, r"\[FAIL\] 12 ")
        self.assertEqual(P.load_journal(dev)["status"], P.J_RUNNING)
        return dev, pristine

    def test_killed_before_a_write_then_rollback(self):
        dev, pristine = self.killed_install("command", ["flash", "psl_root0"])
        running = [s for s in P.load_journal(dev)["plan"]["steps"] if s["status"] == P.S_RUNNING][0]
        self.assertEqual(running["id"], "I12")
        self.assertEqual(psl_parts(dev), sorted(P.PSL_ORDER))
        # 审查发现 safety F1：--rollback 不带 --execute 只是演练，不发任何设备命令
        mid = sim_of(dev).digest()
        n_log = len(log(dev))
        rc, out, _err = cli_sub(["install", "--device", "sim:%s" % dev.sim.path, "--rollback"])
        self.assertEqual(rc, 0, out)
        self.assertIn("演练", out)
        self.assertIn("fastboot -s PSLSIM0001 delete-logical-partition psl_root0", out)
        self.assertIn("--execute", out)
        self.assertEqual(len(log(dev)), n_log)
        self.assertEqual(sim_of(dev).digest(), mid)
        self.assertEqual(P.load_journal(dev)["status"], P.J_RUNNING)
        rc, out, _err = cli_sub(["install", "--device", "sim:%s" % dev.sim.path, "--rollback", "--json"])
        self.assertEqual(json.loads(out)["needs_confirmation"], False)                 # 提交点还没开始
        rc, out, _err = cli_sub(["install", "--device", "sim:%s" % dev.sim.path, "--rollback", "--execute"])
        self.assertEqual(rc, 0, out)
        st = sim_of(dev)
        self.assertEqual(st.digest(), pristine)
        self.assertEqual(st.boot_verdict()["mode"], "android")
        self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLED_BACK)
        self.assertTrue(P.plan_install(dev, iopts())[0].ok)

    def test_killed_after_commit_then_rollback_from_bootloader(self):
        """init_boot 已经写完、journal 还没来得及记“完成”时被杀；设备随后被重启回 bootloader。"""
        dev, pristine = self.killed_install("after", ["flash", "init_boot_a"])
        running = [s for s in P.load_journal(dev)["plan"]["steps"] if s["status"] == P.S_RUNNING][0]
        self.assertEqual(running["id"], "I14")
        self.assertEqual(sim_of(dev).boot_verdict()["mode"], "psl")      # 这一步其实已经生效了
        to_bootloader(dev)
        # 提交点已经开始过：设备可能启动过 PSL，回滚要显式确认删除数据（审查发现 safety F1 / bugs F3）
        n_log = len(log(dev))
        with self.assertRaises(P.ProvisionError) as cm:
            P.execute_rollback(dev)
        self.assertIn("--yes-delete-psl-data", str(cm.exception))
        self.assertEqual(len(log(dev)), n_log)
        rc, _out, err = cli_sub(["install", "--device", "sim:%s" % dev.sim.path, "--rollback", "--execute"])
        self.assertEqual(rc, 1)
        self.assertIn("--yes-delete-psl-data", err)
        self.assertEqual(len([e for e in log(dev)[n_log:] if e["kind"] != "read"]), 0)
        did, _msg = P.execute_rollback(dev, confirm_delete_data=True)
        self.assertTrue(did)
        st = sim_of(dev)
        self.assertEqual(st.digest(), pristine)
        self.assertEqual(st.state["mode"], "bootloader")

    def test_killed_then_restore(self):
        dev, pristine = self.killed_install("after", ["create-logical-partition", "psl_var1"])
        rc, out, _err = cli_sub(["restore", "--device", "sim:%s" % dev.sim.path, "--execute",
                                 "--yes-delete-psl-data"])
        self.assertEqual(rc, 0, out)
        st = sim_of(dev)
        self.assertEqual(st.digest(), pristine)
        self.assertEqual(st.state["mode"], "android")
        self.assertEqual(P.load_journal(dev)["status"], P.J_RESTORED)
        to_bootloader(dev)
        self.assertTrue(P.plan_install(dev, iopts())[0].ok)

    def test_keyboard_interrupt_rolls_back(self):
        """Ctrl-C 不是“被杀”：执行器接住它并回滚。"""
        dev = new_device()
        pristine = dev.sim.digest()
        plan = P.plan_install(dev, iopts())[0]

        def hook(st, arg):
            if st == "command" and arg[:2] == ["flash", "psl_home"]:
                dev.fb.hook = None
                raise KeyboardInterrupt()

        dev.fb.hook = hook
        try:
            with self.assertRaises(P.ProvisionError):
                P.execute_install(dev, plan)
        finally:
            dev.fb.hook = None
        self.assertEqual(sim_of(dev).digest(), pristine)
        self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLED_BACK)


# ------------------------------------------------------------------------------------------------
@heavy
class RestoreTest(unittest.TestCase):
    def test_restore_without_journal_and_without_backup(self):
        """还原不依赖 journal；连 backup.json 也没有时要证据 (b) 或（仅模拟）显式放行。"""
        dev = new_device()
        pristine = dev.sim.digest()
        install(dev, no_reboot=True)
        dev.journal_path.unlink()
        j = restore(dev, no_reboot=True)
        self.assertEqual(j["kind"], "restore")
        self.assertEqual(j["status"], P.J_RESTORED)
        self.assertEqual(sim_of(dev).digest(), pristine)
        # 再装一次，这回 journal 和 backup.json 都丢了
        install(dev, no_reboot=True)
        dev.journal_path.unlink()
        dev.backup_path.unlink()
        plan = P.plan_restore(dev, ropts())[0]
        self.assertEqual(failed_ids(plan), ["7"])
        self.assertEqual(failed_ids(P.plan_restore(dev, ropts(vbmeta_digest="0" * 64))[0]), ["7"])
        good = P.kit_vbmeta_digest(dev.sim.kit_dir, strict=False)[0]
        self.assertTrue(P.plan_restore(dev, ropts(vbmeta_digest=good))[0].ok)
        n_writes = len(write_entries(dev))
        rc, _out, _err = cli_sub(["restore", "--device", "sim:%s" % dev.sim.path, "--execute",
                                  "--yes-delete-psl-data"])
        self.assertEqual(rc, 1)
        self.assertEqual(len(write_entries(dev)), n_writes)             # 被拒绝：没有新的写命令
        rc, out, _err = cli_sub(["restore", "--device", "sim:%s" % dev.sim.path, "--execute",
                                 "--yes-delete-psl-data", "--kit-unverified-i-accept", "--no-reboot"])
        self.assertEqual(rc, 0, out)
        st = sim_of(dev)
        self.assertEqual(st.digest(), pristine)
        self.assertEqual(st.boot_verdict()["mode"], "android")
        # 在原厂状态的设备上还原（从来没装过）：也只是收敛到原厂状态
        fresh = new_device()
        p0 = fresh.sim.digest()
        P.execute_restore(fresh, P.plan_restore(fresh, ropts(kit_unverified=True, no_reboot=True))[0])
        self.assertEqual(sim_of(fresh).digest(), p0)

    def test_restore_rejects_wrong_kit(self):
        dev = new_device()
        install(dev, no_reboot=True)
        other = TMP / "kit-other-restore"
        extra = TMP / "other-dtbo-restore"
        extra.write_bytes(b"another build" * 400)
        simdev.make_stock_kit(other, dev.sim.gpt["init_boot_a"], dev.sim.gpt["vbmeta_a"], {"dtbo": extra})
        n_writes = len(write_entries(dev))
        plan = P.plan_restore(dev, ropts(kit=str(other)))[0]
        self.assertEqual(failed_ids(plan), ["7"])
        self.assertIn("拿错了版本", [r for r in plan.preflight if r["id"] == "7"][0]["message"])
        rc, _out, _err = cli_sub(["restore", "--device", "sim:%s" % dev.sim.path, "--kit", str(other), "--execute",
                                  "--yes-delete-psl-data"])
        self.assertEqual(rc, 1)
        self.assertEqual(len(write_entries(dev)), n_writes)

    def test_keep_data_then_reinstall(self):
        dev = new_device()
        pristine = dev.sim.digest()
        spec = "sim:%s" % dev.sim.path
        install(dev, no_reboot=True)
        home_before = sim_of(dev).read_logical("psl_home", 8192)
        rc, out, _err = cli_sub(["restore", "--device", spec, "--execute", "--yes-delete-psl-data", "--keep-data",
                                 "--no-reboot"])
        self.assertEqual(rc, 0, out)
        st = sim_of(dev)
        self.assertEqual(psl_parts(dev), ["psl_home", "psl_var0", "psl_var1"])
        self.assertEqual(st.read_logical("psl_home", 8192), home_before)
        self.assertEqual(st.boot_verdict()["mode"], "android")
        self.assertEqual(C.sha256_file(st.part_path("init_boot_a")), C.sha256_file(dev.sim.kit_dir / "init_boot.img"))
        self.assertEqual(P.load_journal(dev)["status"], P.J_RESTORED)
        # 留着 psl_home：直接安装被拒绝（进 fastbootd 之后发现同名分区，零写命令），--reinstall 才行
        n_writes = len(write_entries(dev))
        with self.assertRaises(P.ProvisionError) as cm:
            install(dev)
        self.assertIn("psl_home", str(cm.exception))
        self.assertEqual(len(write_entries(dev)), n_writes)
        self.assertEqual(psl_parts(dev), ["psl_home", "psl_var0", "psl_var1"])
        rc, out, err = cli_sub(["install", "--device", spec, "--reinstall", "--execute", "--no-reboot"] + cli_images())
        self.assertEqual(rc, 1)                                          # 没有确认删除数据
        self.assertIn("--yes-delete-psl-data", err)
        self.assertEqual(len(write_entries(dev)), n_writes)
        rc, out, _err = cli_sub(["install", "--device", spec, "--reinstall"] + cli_images())
        self.assertEqual(rc, 0, out)                                     # 演练：还原计划 + 安装计划
        self.assertIn("PSL 还原计划", out)
        self.assertIn("PSL 安装计划", out)
        self.assertEqual(len(write_entries(dev)), n_writes)
        rc, out, _err = cli_sub(["install", "--device", spec, "--reinstall", "--execute", "--yes-delete-psl-data",
                                 "--no-reboot"] + cli_images())
        self.assertEqual(rc, 0, out)
        st = sim_of(dev)
        self.assertEqual(psl_parts(dev), sorted(P.PSL_ORDER))
        self.assertEqual(st.boot_verdict()["mode"], "psl")
        self.assertEqual(P.load_journal(dev)["status"], P.J_INSTALLED)
        restore(dev, no_reboot=True)
        self.assertEqual(sim_of(dev).digest(), pristine)


# ------------------------------------------------------------------------------------------------
def sha(path):
    return C.sha256_file(Path(path))


def kit_sha(dev, name="init_boot.img"):
    return sha(dev.sim.kit_dir / name)


def part_sha(dev, name):
    return sha(sim_of(dev).part_path(name))


def sim_of_keep_transit(dev, **kw):
    """改模拟设备的状态但不打断正在进行的重启（SimDevice.set(mode=…) 才会打断）。"""
    return sim_of(dev).set(**kw)


def writes_since(dev, n):
    """command.log 第 n 条之后的非只读命令。"""
    return [e["cmd"][:2] for e in log(dev)[n:] if e["kind"] != "read"]


@heavy
class ReviewSafetyTest(unittest.TestCase):
    """审查发现（safety 组）的回归测试。每个测试的文档串写明对应的发现。"""

    def test_rollback_cli_needs_execute_and_confirmation(self):
        """safety F1 / bugs F3：psl install --rollback 不带 --execute 不发任何命令；对已完成的安装还要
        --yes-delete-psl-data。"""
        dev = new_device()
        pristine = dev.sim.digest()
        spec = "sim:%s" % dev.sim.path
        install(dev, no_reboot=True)
        installed = sim_of(dev).digest()
        n = len(log(dev))
        rc, out, _err = cli_sub(["install", "--device", spec, "--rollback"])
        self.assertEqual(rc, 0, out)
        self.assertIn("演练", out)
        self.assertIn("--yes-delete-psl-data", out)
        self.assertIn("fastboot -s PSLSIM0001 flash init_boot_a", out)
        self.assertEqual(len(log(dev)), n)                           # 一条设备命令都没有发
        rc, _out, err = cli_sub(["install", "--device", spec, "--rollback", "--execute"])
        self.assertEqual(rc, 1)
        self.assertIn("--yes-delete-psl-data", err)
        self.assertEqual(writes_since(dev, n), [])
        rc, _out, err = cli_sub(["install", "--device", spec, "--rollback", "--yes-delete-psl-data"])
        self.assertEqual(rc, 0)                                      # 没有 --execute：还是演练
        self.assertEqual(len(log(dev)), n)
        self.assertEqual(sim_of(dev).digest(), installed)
        self.assertEqual(psl_parts(dev), sorted(P.PSL_ORDER))
        self.assertEqual(P.load_journal(dev)["status"], P.J_INSTALLED)
        rc, out, _err = cli_sub(["install", "--device", spec, "--rollback", "--execute", "--yes-delete-psl-data"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(sim_of(dev).digest(), pristine)
        self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLED_BACK)
        rc, out, _err = cli_sub(["install", "--device", spec, "--rollback"])
        self.assertIn("没有要回滚的", out)

    def test_restore_after_slot_switch(self):
        """safety F2 / fidelity F2 / bugs F1：切槽（OTA）之后还原刷的是安装时的槽，不碰新的当前槽；
        不靠模拟专用的整机摘要也能发现并做对。"""
        dev = new_device()
        install(dev, no_reboot=True)
        self.assertNotEqual(part_sha(dev, "init_boot_a"), kit_sha(dev))
        sim_of(dev).simulate_ota(merged=True)                        # 当前槽变成 b，b 上是新版本的镜像
        to_bootloader(dev)
        ib_b, vb_b = part_sha(dev, "init_boot_b"), part_sha(dev, "vbmeta_b")
        self.assertNotEqual(ib_b, kit_sha(dev))
        plan, ctx = P.plan_restore(dev, ropts(no_reboot=True))
        self.assertTrue(plan.ok, plan.preflight)
        self.assertEqual((plan.device["slot"], plan.data["target_slot"], plan.data["slot_source"]),
                         ("b", "a", "journal"))
        flashes = [c for s in plan.steps for c in s.commands if c[0] == "flash"]
        self.assertEqual([c[1] for c in flashes], ["init_boot_a"])
        self.assertIn("不会", [r for r in plan.preflight if r["id"] == "14"][0]["message"])
        n = len(log(dev))
        j = P.execute_restore(dev, plan)
        self.assertEqual(j["status"], P.J_RESTORED)
        self.assertEqual(part_sha(dev, "init_boot_a"), kit_sha(dev))            # 装过 PSL 的槽：原厂 init_boot
        self.assertEqual((part_sha(dev, "init_boot_b"), part_sha(dev, "vbmeta_b")), (ib_b, vb_b))   # 新槽没被动过
        self.assertEqual(psl_parts(dev), [])
        self.assertTrue(all(c[1].startswith("psl_") or c[1] == "init_boot_a"
                            for c in writes_since(dev, n) if c[0] != "reboot"))
        self.assertTrue(any("不是安装时的槽" in u for u in j["restore"]["unverified"]))
        # 幂等：再来一次仍然只碰槽 a
        to_bootloader(dev)
        n = len(log(dev))
        restore(dev, no_reboot=True)
        self.assertEqual([c for c in writes_since(dev, n) if c[0] == "flash"], [["flash", "init_boot_a"]])
        self.assertEqual((part_sha(dev, "init_boot_b"), part_sha(dev, "vbmeta_b")), (ib_b, vb_b))

    def test_restore_slot_records(self):
        """同上：journal 丢了就看 backup.json 的记录；两份记录矛盾就拒绝；都没有才按当前槽（并明说）。"""
        dev = new_device()
        install(dev, no_reboot=True)
        sim_of(dev).set(current_slot="b", slot_successful={"b": True}, mode="bootloader")
        dev.journal_path.unlink()
        plan, _ = P.plan_restore(dev, ropts())
        self.assertEqual((plan.data["target_slot"], plan.data["slot_source"]), ("a", "backup.json"))
        self.assertEqual(plan.steps[0].commands[0][:2], ["flash", "init_boot_a"])
        # 矛盾的记录
        b = P.load_json_backup(dev)
        good = json.dumps(b)
        P.save_json_atomic(dev.journal_path, {"schema": 1, "kind": "install", "serial": dev.serial, "status": "installed",
                                              "plan": {"kind": "install", "steps": [], "data": {"slot": "b"}}})
        plan, _ = P.plan_restore(dev, ropts())
        self.assertEqual(failed_ids(plan), ["14"])
        self.assertEqual(plan.steps, [])
        dev.journal_path.unlink()
        # 都没有
        dev.backup_path.unlink()
        plan, _ = P.plan_restore(dev, ropts(vbmeta_digest=DIGEST))
        self.assertTrue(plan.ok)
        self.assertEqual((plan.data["target_slot"], plan.data["slot_source"]), ("b", "current"))
        self.assertIn("没有安装时的记录", "".join(plan.notes))
        self.assertNotIn("R2", [s.id for s in plan.steps])                       # 判断不了 vbmeta：默认不刷
        plan, _ = P.plan_restore(dev, ropts(vbmeta_digest=DIGEST, flash_vbmeta=True))
        self.assertIn("R2", [s.id for s in plan.steps])
        dev.backup_path.write_text(good)
        j = restore(dev, no_reboot=True)
        self.assertEqual(part_sha(dev, "init_boot_a"), kit_sha(dev))
        self.assertEqual(j["status"], P.J_RESTORED)

    def test_undo_delete_read_failure_is_not_absence(self):
        """safety F3：撤销里读分区表失败不能当成“分区不存在”；回滚结束前在设备上确认 psl_* 都删了。"""
        dev = new_device()
        pristine = dev.sim.digest()
        plan = P.plan_install(dev, iopts())[0]

        def kill(st, arg):
            if st == "after" and arg[:2] == ["create-logical-partition", "psl_var0"]:
                raise P._Killed()
        dev.fb.hook = kill
        with self.assertRaises(P._Killed):
            P.execute_install(dev, plan)
        to_bootloader(dev)
        self.assertEqual(psl_parts(dev), ["psl_home", "psl_meta", "psl_var0"])

        def fault(st, arg):                             # 回滚重启进 fastbootd 之后，下一次 getvar all 失败一次
            if st == "after" and arg == ["reboot", P.FB]:
                dev.fb.hook = None
                sim_of(dev).set(add_faults=[{"when": {"command": "getvar", "partition": "all"}}])
        dev.fb.hook = fault
        with self.assertRaises(P.ProvisionError) as cm:
            P.execute_rollback(dev)
        self.assertEqual(cm.exception.code, 2)
        self.assertEqual(len(sim_of(dev).state["fired"]), 1)
        j = P.load_journal(dev)
        self.assertEqual(j["status"], P.J_ROLLBACK_FAILED)           # 以前：rolled-back，psl_var0 还留在设备上
        self.assertIn("psl_var0", psl_parts(dev))
        self.assertNotIn(P.S_UNDONE, [s["status"] for s in j["plan"]["steps"] if s["id"] == "I5"])
        # 没有 backup.json（真机的情形：没有模拟专用的摘要可比）：不能报告成功
        aside = dev.backup_path.with_name("backup.aside")
        os.replace(str(dev.backup_path), str(aside))
        with self.assertRaises(P.ProvisionError) as cm:
            P.execute_rollback(dev)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("没有核对", str(cm.exception))
        self.assertEqual(psl_parts(dev), [])                         # 撤销本身做完了，设备上也核对过
        self.assertIn("设备上核对过", " ".join(P.load_journal(dev)["history"]))
        os.replace(str(aside), str(dev.backup_path))
        did, msg = P.execute_rollback(dev)
        self.assertTrue(did)
        self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLED_BACK)
        self.assertEqual(sim_of(dev).digest(), pristine)

    def test_reinstall_checks_install_before_restoring(self):
        """safety F4：--reinstall --execute 在删任何东西之前先跑安装的前提检查；不过就什么都不做。"""
        dev = new_device()
        spec = "sim:%s" % dev.sim.path
        install(dev, no_reboot=True)
        home = sim_of(dev).read_logical("psl_home", 8192)
        installed = sim_of(dev).digest()
        n = len(log(dev))
        argv = ["install", "--device", spec, "--reinstall", "--execute", "--yes-delete-psl-data", "--no-reboot",
                "--meta-image", IMG["meta_image"], "--home-image", IMG["home_image"], "--var-image", IMG["var_image"],
                "--vbmeta-digest", DIGEST, "--rootfs", str(TMP / "no-such-rootfs.ext4")]
        rc, out, err = cli_sub(argv)
        self.assertEqual(rc, 1)
        self.assertRegex(out, r"\[FAIL\] 9 ")
        self.assertIn("什么都没有做", err)
        self.assertEqual(writes_since(dev, n), [])                   # 以前：init_boot 已刷回、六个分区已删除
        self.assertEqual(sim_of(dev).digest(), installed)
        self.assertEqual(psl_parts(dev), sorted(P.PSL_ORDER))
        self.assertEqual(sim_of(dev).read_logical("psl_home", 8192), home)
        self.assertEqual(P.load_journal(dev)["status"], P.J_INSTALLED)
        # 还原之后安装才失败的情形（这里让镜像在两次检查之间消失）：结论要如实说还原已经做了
        gone = TMP / "vanishing-rootfs.ext4"
        shutil.copy(IMG["rootfs"], str(gone))
        text = P.render_plan(P.plan_install(dev, iopts(rootfs=str(TMP / "no-such-rootfs.ext4")))[0], False,
                             "--reinstall 的还原已经执行")
        self.assertIn("--reinstall 的还原已经执行", text)
        self.assertNotIn("没有发出任何写命令", text)

    def test_corrupt_journal_is_not_no_journal(self):
        """safety F5 / bugs F7：journal.json 在但读不了 ≠ 没有 journal。安装拒绝、备份清单不动、journal 不被覆盖；
        还原照常（把坏文件改名留底）；形状不对的 journal 不会让还原 / 回滚崩溃。"""
        def scenario(damage):
            dev = new_device()
            pristine = dev.sim.digest()
            plan = P.plan_install(dev, iopts())[0]

            def kill(st, arg):
                if st == "after" and arg[:2] == ["create-logical-partition", "psl_var1"]:
                    raise P._Killed()
            dev.fb.hook = kill
            with self.assertRaises(P._Killed):
                P.execute_install(dev, plan)
            dev.fb.hook = None
            to_bootloader(dev)
            good = dev.journal_path.read_text()
            if damage == "truncated":
                dev.journal_path.write_text(good[:len(good) // 2])
            elif damage == "status":
                j = json.loads(good)
                j["status"] = "garbage-status"
                dev.journal_path.write_text(json.dumps(j))
            elif damage == "steps":
                j = json.loads(good)
                j["plan"]["steps"] = "not-a-list"
                dev.journal_path.write_text(json.dumps(j))
            else:
                dev.journal_path.write_text('{"status": "runn')
            bad = dev.journal_path.read_bytes()
            backup = dev.backup_path.read_bytes()
            self.assertIsNone(P.load_journal(dev))
            self.assertTrue(P.journal_problem(dev), damage)
            n = len(log(dev))
            p2 = P.plan_install(dev, iopts())[0]
            self.assertEqual(failed_ids(p2), ["8", "12"], damage)
            self.assertIn("不等于", [r for r in p2.preflight if r["id"] == "12"][0]["message"])
            forced = P.Plan.from_dict(dict(p2.to_dict(), preflight=[dict(r, ok=True) for r in p2.preflight]))
            with self.assertRaises(P.ProvisionError):
                P.execute_install(dev, forced)
            with self.assertRaises(P.ProvisionError) as cm:
                P.execute_rollback(dev, confirm_delete_data=True)
            self.assertIn("psl restore", str(cm.exception))
            rc, out, err = cli_sub(["install", "--device", "sim:%s" % dev.sim.path, "--rollback", "--execute"])
            self.assertEqual(rc, 1, damage)
            self.assertNotIn("Traceback", out + err)
            self.assertEqual(dev.journal_path.read_bytes(), bad, damage)       # 没有被覆盖
            self.assertEqual(dev.backup_path.read_bytes(), backup, damage)
            self.assertEqual(writes_since(dev, n), [], damage)
            self.assertEqual(len(psl_parts(dev)), 4)
            rc, out, err = cli_sub(["restore", "--device", "sim:%s" % dev.sim.path, "--execute",
                                    "--yes-delete-psl-data", "--no-reboot"])
            self.assertEqual(rc, 0, (damage, out, err))
            self.assertNotIn("Traceback", out + err)
            self.assertEqual(sim_of(dev).digest(), pristine, damage)
            self.assertEqual(P.load_journal(dev)["status"], P.J_RESTORED)
            kept = list(dev.state_dir.glob("journal.corrupt-*.json"))
            self.assertEqual(len(kept), 1)
            self.assertEqual(kept[0].read_bytes(), bad)
            self.assertTrue(P.plan_install(dev, iopts())[0].ok)

        parallel([lambda d=d: scenario(d) for d in ("truncated", "status", "steps", "tiny")])

@heavy
class ReviewFidelityTest(unittest.TestCase):
    """审查发现（fidelity 组）的回归测试。"""

    def test_restore_refuses_deletes_during_snapshot_update(self):
        """fidelity F1：Virtual A/B 更新没合并完时还原不删分区（会把当前槽的表写到另一个槽上）；
        --init-boot-only 只刷回 init_boot。"""
        dev = new_device()
        pristine = dev.sim.digest()
        spec = "sim:%s" % dev.sim.path
        install(dev, no_reboot=True)
        sim_of(dev).set(snapshot_status="snapshotted", mode="bootloader")
        n = len(log(dev))
        plan, _ = P.plan_restore(dev, ropts())
        self.assertEqual(failed_ids(plan), ["4"])
        self.assertIn("--init-boot-only", [r for r in plan.preflight if r["id"] == "4"][0]["message"])
        rc, out, _err = cli_sub(["restore", "--device", spec, "--execute", "--yes-delete-psl-data"])
        self.assertEqual(rc, 1)
        self.assertEqual(writes_since(dev, n), [])                   # 以前：六条 delete-logical-partition 都发出去了
        with self.assertRaises(P.ProvisionError) as cm:              # 按 journal 回滚也要删分区：同样拒绝
            P.execute_rollback(dev, confirm_delete_data=True)
        self.assertIn("snapshot-update-status", str(cm.exception))
        self.assertEqual(writes_since(dev, n), [])
        rc, out, _err = cli_sub(["restore", "--device", spec, "--execute", "--init-boot-only", "--no-reboot"])
        self.assertEqual(rc, 0, out)
        self.assertIn("restore-partial", out)
        self.assertEqual(writes_since(dev, n), [["flash", "init_boot_a"]])
        self.assertEqual(part_sha(dev, "init_boot_a"), kit_sha(dev))
        self.assertEqual(psl_parts(dev), sorted(P.PSL_ORDER))
        self.assertEqual(P.load_journal(dev)["status"], P.J_RESTORE_PARTIAL)
        self.assertEqual(sim_of(dev).boot_verdict()["mode"], "android")
        self.assertIn("12", failed_ids(P.plan_install(dev, iopts())[0]))        # 还没还原完：不能装
        with self.assertRaises(P.ProvisionError):
            P.execute_rollback(dev, confirm_delete_data=True)
        # 合并完了：完整还原
        sim_of(dev).set(snapshot_status="none")
        j = restore(dev, no_reboot=True)
        self.assertEqual(j["status"], P.J_RESTORED)
        self.assertEqual(sim_of(dev).digest(), pristine)

    def test_restore_rechecks_snapshot_in_fastbootd(self):
        """fidelity F1：bootloader 里看着是 none、进了 fastbootd 才发现更新在进行 → R1 已做，删除一条都不发。"""
        dev = new_device()
        install(dev, no_reboot=True)
        to_bootloader(dev)
        plan, _ = P.plan_restore(dev, ropts(no_reboot=True))
        self.assertTrue(plan.ok)

        def hook(st, arg):
            if st == "after" and arg == ["reboot", P.FB]:
                dev.fb.hook = None
                sim_of(dev).set(snapshot_status="merging")
        dev.fb.hook = hook
        n = len(log(dev))
        with self.assertRaises(P.ProvisionError) as cm:
            P.execute_restore(dev, plan)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("不删除任何分区", str(cm.exception))
        self.assertEqual([c for c in writes_since(dev, n) if c[0] != "reboot"], [["flash", "init_boot_a"]])
        self.assertEqual(psl_parts(dev), sorted(P.PSL_ORDER))
        self.assertEqual(P.load_journal(dev)["status"], P.J_RESTORE_FAILED)
        # 安装也在 fastbootd 里复查
        dev2 = new_device()
        plan = P.plan_install(dev2, iopts())[0]

        def hook2(st, arg):
            if st == "after" and arg == ["reboot", P.FB]:
                dev2.fb.hook = None
                sim_of(dev2).set(snapshot_status="snapshotted")
        dev2.fb.hook = hook2
        with self.assertRaises(P.ProvisionError) as cm:
            P.execute_install(dev2, plan)
        self.assertIn("snapshot-update-status", str(cm.exception))
        self.assertEqual(write_entries(dev2), [])

    def test_fingerprint_ties_kit_to_device(self):
        """fidelity F3：恢复包的构建指纹要和设备在 fastbootd 里报告的一致（设备自己说的，不是用户给的）。"""
        dev = new_device()
        pristine = dev.sim.digest()
        dev.sim.set(system_fingerprint="pslsim/other/other:1/X/2:user/sim-keys")     # 设备已经是另一个版本
        plan = P.plan_install(dev, iopts())[0]
        self.assertTrue(plan.ok)                                     # bootloader 里读不到：推迟到 I2
        self.assertIn("13", [r["id"] for r in plan.preflight if r["deferred"]])
        with self.assertRaises(P.ProvisionError) as cm:
            P.execute_install(dev, plan)
        self.assertIn("system-fingerprint", str(cm.exception))
        self.assertEqual(write_entries(dev), [])
        self.assertEqual(sim_of(dev).digest(), pristine)
        self.assertFalse(P.load_json_backup(dev)["confirmed"])
        dev.sim.set(mode="fastbootd")
        self.assertEqual(failed_ids(P.plan_install(dev, iopts())[0]), ["13"])
        dev.sim.set(system_fingerprint=None)                         # 读不到：也拒绝
        self.assertEqual(failed_ids(P.plan_install(dev, iopts())[0]), ["13"])
        dev.sim.set(system_fingerprint=simdev.FAKE_FINGERPRINT)
        self.assertTrue(P.plan_install(dev, iopts())[0].ok)
        (dev.sim.kit_dir / "fingerprint.txt").write_text("two lines\nhere\n")
        self.assertIn("6", failed_ids(P.plan_install(dev, iopts())[0]))
        (dev.sim.kit_dir / "fingerprint.txt").unlink()               # 没有指纹文件：只对模拟设备放行，并明说
        plan = P.plan_install(dev, iopts())[0]
        self.assertTrue(plan.ok)
        self.assertIn("只对模拟设备允许", [r for r in plan.preflight if r["id"] == "13"][0]["message"])
        self.assertEqual(P._fingerprint_verdict(None, "x", False)[0], False)        # 真机：必须有
        self.assertEqual(P._fingerprint_verdict("x", "x", False)[0], True)

    def test_io_min_and_boot_slots(self):
        """fidelity F4：fastbootd 把 alignment 换成 io-min、只写两个元数据槽的设备上，安装和还原照样做对。"""
        dev = new_device()
        dev.sim.set(io_min=4096)
        pristine_table = dev.sim.snapshot_table()
        parts0 = dev.sim.part_digests()
        install(dev, no_reboot=True)
        st = sim_of(dev)
        md = st.metadata()
        self.assertEqual(md.block_devices[0].alignment, 4096)
        self.assertEqual(lp.read_metadata(str(st.super_path), 2).table(), pristine_table)     # 槽 2 没被写过
        self.assertEqual(lp.read_metadata(str(st.super_path), 1).table(), md.table())
        self.assertEqual([r for r in st.snapshot_table() if not r[0].startswith("psl_")], pristine_table)
        j = restore(dev, no_reboot=True)
        self.assertEqual(j["status"], P.J_RESTORED)
        self.assertIn("io-min=4096", j["restore"]["steps"][-2]["result"])
        st = sim_of(dev)
        self.assertEqual(st.snapshot_table(), pristine_table)
        parts1 = st.part_digests()
        self.assertEqual(sorted(n for n in parts0 if parts0[n] != parts1[n]), ["super"])
        self.assertEqual(st.boot_verdict()["mode"], "android")
        # 故障 + 回滚在这种设备上也收敛
        dev.sim.set(faults=["nth-write=9"], reset_counters=True, mode="bootloader")
        with self.assertRaises(P.ProvisionError) as cm:
            install(dev)
        self.assertEqual(cm.exception.code, 1)
        self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLED_BACK)
        self.assertEqual(sim_of(dev).snapshot_table(), pristine_table)

    def test_psl_partitions_with_updated_attribute(self):
        """fidelity F5：OTA 之后 psl_* 带 UPDATED 属性、两个槽的表不同；还原仍然删得干净（见 test_restore_after_slot_switch），
        --keep-data 留下的分区也还读得出来。"""
        dev = new_device()
        install(dev, no_reboot=True)
        home = sim_of(dev).read_logical("psl_home", 8192)
        sim_of(dev).simulate_ota(merged=True)
        st = sim_of(dev)
        self.assertTrue(all(p.attributes & lp.ATTR_UPDATED for p in st.metadata().partitions))
        self.assertNotEqual(lp.read_metadata(str(st.super_path), 0).table(), lp.read_metadata(str(st.super_path), 1).table())
        to_bootloader(dev)
        j = restore(dev, keep_data=True, no_reboot=True)
        self.assertEqual(j["status"], P.J_RESTORED)
        self.assertEqual(psl_parts(dev), ["psl_home", "psl_var0", "psl_var1"])
        self.assertEqual(sim_of(dev).read_logical("psl_home", 8192), home)
        self.assertEqual(part_sha(dev, "init_boot_a"), kit_sha(dev))

    def test_slow_reboot_to_fastbootd(self):
        """fidelity F7：设备重启进 fastbootd 比客户端的超时还慢 → 不算失败，接着轮询。"""
        dev = new_device()
        dev.fb.wait_timeout = 1.5                       # reboot fastboot 的子进程 1.5 秒超时，之后再轮询最多 1.5 秒
        dev.sim.set(reboot_delay=2.2)
        pristine = dev.sim.digest()
        plan = P.plan_install(dev, iopts())[0]
        dev.sim.set(faults=["nth-write=2"])
        seen = []

        def hook(st, arg):                              # 进 fastbootd 那一次慢；之后的重启不再延迟
            if st == "after" and arg == ["reboot", P.FB]:
                dev.fb.hook = None
                seen.append(sim_of(dev).state["mode"])
                sim_of_keep_transit(dev, reboot_delay=0)
        dev.fb.hook = hook
        with self.assertRaises(P.ProvisionError) as cm:
            P.execute_install(dev, plan)
        self.assertEqual(seen, ["off"])                 # 客户端超时返回时设备还在重启途中
        self.assertEqual(cm.exception.code, 1, str(cm.exception))    # 走到了第 2 条写命令才失败，然后正常回滚
        self.assertEqual(len(sim_of(dev).state["fired"]), 1)
        self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLED_BACK)
        self.assertEqual(sim_of(dev).digest(), pristine)
        # 真的等不到：报超时（不是“命令失败”）
        dev.sim.set(reboot_delay=30, mode="bootloader")
        with self.assertRaises(P.ProvisionError) as cm:
            dev.fb.reboot_to(P.FB)
        self.assertIn("超时", str(cm.exception))
        sim_of(dev).reconnect("bootloader")

@heavy
class ReviewBugsTest(unittest.TestCase):
    """审查发现（bugs 组）的回归测试。"""

    def test_readback_failure_fails_the_step(self):
        """bugs F2：这个模式下 fetch 明明成功过，之后失败 → 那一步失败并回滚，而不是“设备不支持 fetch”。"""
        dev = new_device(fetch="all")
        pristine = dev.sim.digest()
        plan = P.plan_install(dev, iopts())[0]
        self.assertTrue(plan.ok)
        # init_boot_a 的 fetch：计划阶段已经在 bootloader 里成功过一次；执行到 I14 的读回时让它失败
        def hook(st, arg):
            if st == "after" and arg[:2] == ["flash", "init_boot_a"]:
                dev.fb.hook = None
                sim_of(dev).set(add_faults=["cmd=fetch,part=init_boot_a"])
        dev.fb.hook = hook
        with self.assertRaises(P.ProvisionError) as cm:
            P.execute_install(dev, plan)
        self.assertEqual(cm.exception.code, 1, str(cm.exception))
        self.assertIn("fetch init_boot_a", str(cm.exception))
        self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLED_BACK)       # 以前：installed，读回被跳过
        self.assertEqual(sim_of(dev).digest(), pristine)

    def test_restore_when_slot_is_marked_unbootable(self):
        """bugs F5：PSL 启动失败把槽标成 unbootable 正是需要还原的时候：还原照做，只提醒。安装仍然拒绝。"""
        dev = new_device()
        pristine = dev.sim.digest()
        install(dev, no_reboot=True)
        sim_of(dev).set(slot_unbootable={"a": True}, slot_successful={"a": False}, mode="bootloader")
        self.assertIn("3", failed_ids(P.plan_install(dev, iopts(reinstall=True))[0]))
        plan, _ = P.plan_restore(dev, ropts(no_reboot=True))
        self.assertTrue(plan.ok, plan.preflight)
        msg = [r for r in plan.preflight if r["id"] == "3"][0]["message"]
        self.assertIn("警告", msg)
        self.assertIn("slot-unbootable:a 是 yes", msg)
        self.assertIn("不改槽标志", "".join(plan.notes))
        P.execute_restore(dev, plan)
        self.assertEqual(part_sha(dev, "init_boot_a"), kit_sha(dev))
        self.assertEqual(sim_of(dev).digest(), pristine)
        dev.sim.set(mode="android")                                  # 读不到 current-slot 时仍然拒绝
        self.assertIn("3", failed_ids(P.plan_restore(dev, ropts())[0]))

    def test_host_lock_and_stale_plan(self):
        """bugs F6：同一台设备同时只有一个执行者；别人执行过之后，手里的旧计划作废。"""
        dev = new_device()
        other = P.open_sim_device(str(dev.sim.path), wait_timeout=2)
        plan_a = P.plan_install(dev, iopts(no_reboot=True))[0]
        plan_b = P.plan_install(other, iopts(no_reboot=True))[0]
        rplan = P.plan_restore(other, ropts(vbmeta_digest=DIGEST))[0]
        # 演练不能改动别人可能正在用的工作文件：内容没变就连 inode / mtime 都不变（以前每次演练都原地重写假 init_boot，
        # 另一个正在执行的进程读到半个文件，报“镜像在生成计划之后变了”）
        P.plan_install(other, iopts(vbmeta="disable-verification"))
        files = [dev.work_dir / "init_boot.psl-sim.img", dev.work_dir / "vbmeta.flags2.img"]
        stamps = [(f.stat().st_ino, f.stat().st_mtime_ns) for f in files]
        P.plan_install(other, iopts(vbmeta="disable-verification"))
        self.assertEqual([(f.stat().st_ino, f.stat().st_mtime_ns) for f in files], stamps)
        self.assertEqual([f.name for f in dev.work_dir.glob("*.tmp.*")], [])
        with P.HostLock(dev, "测试占着锁"):
            n = len(log(dev))
            for fn in (lambda: P.execute_install(other, plan_b), lambda: P.execute_restore(other, rplan),
                       lambda: P.execute_rollback(other, confirm_delete_data=True)):
                with self.assertRaises(P.ProvisionError) as cm:
                    fn()
                self.assertIn("另一个进程", str(cm.exception))
            self.assertEqual(len(log(dev)), n)                       # 一条命令都没发
            self.assertIsNone(P.load_journal(dev))
        P.execute_install(dev, plan_a)
        installed = sim_of(dev).digest()
        n = len(log(dev))
        with self.assertRaises(P.ProvisionError) as cm:              # B 的计划是 A 执行之前做的
            P.execute_install(other, plan_b)
        self.assertIn("过时", str(cm.exception))
        self.assertEqual(len(log(dev)), n)
        self.assertEqual(P.load_journal(dev)["status"], P.J_INSTALLED)          # A 的 journal 没被覆盖
        self.assertEqual(sim_of(dev).digest(), installed)
        # 两个进程同时执行：正好一个成功
        dev2 = new_device()
        spec = "sim:%s" % dev2.sim.path
        argv = [sys.executable, str(BIN), "install", "--device", spec, "--execute", "--no-reboot"] + cli_images()
        procs = [subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
                 for _ in range(2)]
        results = [(p.communicate(), p.returncode) for p in procs]
        codes = sorted(rc for _o, rc in results)
        self.assertEqual(codes, [0, 1], [(rc, o[1].decode()[-300:]) for o, rc in results])
        self.assertEqual(P.load_journal(dev2)["status"], P.J_INSTALLED)
        self.assertEqual(psl_parts(dev2), sorted(P.PSL_ORDER))
        self.assertEqual(sim_of(dev2).boot_verdict()["mode"], "psl")
        self.assertEqual(len([e for e in log(dev2) if e["kind"] == "write"]), 11)   # 输的那个一条写命令都没发

    def test_restore_reports_what_it_could_not_verify(self):
        """safety F6 的后半：没有安装前的记录时 R10 不说“通过”，而是逐条列出没核对的项目。"""
        dev = new_device()
        install(dev, no_reboot=True)
        dev.journal_path.unlink()
        dev.backup_path.unlink()
        dev.candidate_path.unlink()
        rc, out, _err = cli_sub(["restore", "--device", "sim:%s" % dev.sim.path, "--execute", "--yes-delete-psl-data",
                                 "--no-reboot", "--vbmeta-digest", DIGEST])
        self.assertEqual(rc, 0, out)
        self.assertIn("没有在设备上核对的项目", out)
        self.assertIn("Android 逻辑分区没有核对", out)
        j = P.load_journal(dev)
        un = "；".join(j["restore"]["unverified"])
        for word in ("init_boot_a：设备不支持 fetch", "逻辑分区没有核对", "整机摘要：没有核对"):
            self.assertIn(word, un)
        self.assertEqual(psl_parts(dev), [])
        self.assertEqual(part_sha(dev, "init_boot_a"), kit_sha(dev))


class ReviewUnitTest(unittest.TestCase):
    """审查发现的回归测试里要 mock 模块全局对象的那几个（不能和 @heavy 的线程池同时跑，所以单独一个类；
    每个测试开头先 run_heavy()，等并行的场景全部跑完）。"""

    def setUp(self):
        run_heavy()

    def test_rollback_device_check_catches_leftover(self):
        """safety F3：撤销动作“成功”了但分区还在（这里用假的只读表模拟）→ rollback-failed，不是 rolled-back。"""
        dev = new_device()
        plan = P.plan_install(dev, iopts())[0]
        dev.sim.set(faults=["cmd=flash,part=psl_root0"])
        with mock.patch.object(P, "_rollback_device_check", side_effect=P.ProvisionError("撤销之后 super 里还有 psl_x")):
            with self.assertRaises(P.ProvisionError) as cm:
                P.execute_install(dev, plan)
        self.assertEqual(cm.exception.code, 2)
        self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLBACK_FAILED)
        self.assertEqual(sim_of(dev).state["mode"], "fastbootd")     # 核对没过：不离开 fastbootd，不报告成功
        did, _ = P.execute_rollback(dev)                             # 真的核对：都删了
        self.assertTrue(did)
        self.assertEqual(P.load_journal(dev)["status"], P.J_ROLLED_BACK)

    def test_journal_shape(self):
        ok = {"schema": 1, "kind": "install", "status": "running", "plan": {"steps": [], "data": {}}}
        self.assertIsNone(P._journal_shape_problem(ok))
        self.assertIsNone(P._journal_shape_problem({"kind": "restore", "status": "restored"}))
        for bad in ([], "x", {}, {"kind": "install", "status": "running"}, dict(ok, status="weird"),
                    dict(ok, kind="other"), dict(ok, plan={"steps": "x"}), dict(ok, plan={"steps": ["x"]}),
                    dict(ok, plan={"steps": [{"id": "I1"}]}), dict(ok, restore=[]),
                    dict(ok, plan={"steps": [{"id": "I1", "op": {}, "undo": "x"}]})):
            self.assertTrue(P._journal_shape_problem(bad), bad)

    def test_layout_names_cannot_reach_installer(self):
        """safety F7：见 test_simdev.NameSafetyTest；这里确认带路径的分区名也过不了安装器的白名单。"""
        for name in ("../../victim", "psl_../x", "init_boot_a/../x"):
            for args in (["flash", name, "/abs/x.img"], ["fetch", name, "/abs/o"],
                         ["delete-logical-partition", name], ["create-logical-partition", name, "4096"]):
                with self.assertRaises(P.ProvisionError):
                    P.check_command(args)


    def test_reboot_timeout_is_not_failure(self):
        fb = P.Fastboot(["x"], "S1", wait_timeout=5)
        calls = []

        def run(argv, **kw):
            calls.append((argv[3:], kw.get("timeout")))
            if argv[3] == "reboot":
                raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
            return subprocess.CompletedProcess(argv, 0, b"", b"is-userspace: yes\n")
        with mock.patch.object(P.subprocess, "run", side_effect=run):
            fb.reboot_to(P.FB)                          # 以前：超时 = CommandFailed
        self.assertEqual(calls[0], (["reboot", P.FB], 5))              # 子进程的超时 = wait_timeout
        self.assertEqual(calls[1][0], ["getvar", "is-userspace"])
        self.assertEqual(P.Fastboot(["x"], "S1", wait_timeout=300).wait_timeout, 300)
        fail = subprocess.CompletedProcess([], 1, b"", b"FAILED (remote: 'unknown reboot target')\n")
        with mock.patch.object(P.subprocess, "run", return_value=fail):
            with self.assertRaises(P.CommandFailed):
                fb.reboot_to(P.FB)                      # 设备明确拒绝：仍然是失败


    def test_fetch_classification(self):
        def fb_with(results):
            fb = P.Fastboot(["x"], "S1")
            it = iter(results)

            def run(argv, **kw):
                rc, err, make = next(it)
                if make:
                    Path(argv[-1]).write_bytes(b"data")
                return subprocess.CompletedProcess(argv, rc, b"", err)
            return fb, mock.patch.object(P.subprocess, "run", side_effect=run)
        out = TMP / "fetch-classify.bin"
        unsupported = b"fastboot: error: Unable to get max-fetch-size. Device does not support fetch command.\n"
        for text in (unsupported, b"FAILED (remote: 'Fetch is not allowed on user build')\n",
                     b"FAILED (remote: 'Fetch is only allowed on [vendor_boot, vendor_boot_a, vendor_boot_b]')\n",
                     b"fastboot: usage: unknown command fetch\n"):
            fb, patch = fb_with([(1, text, False)])
            with patch as run:
                self.assertIsNone(fb.fetch("init_boot_a", out))
                self.assertIsNone(fb.fetch("init_boot_a", out))      # 记住了：不再问
                self.assertEqual(run.call_count, 1)
        # 认不出的失败：不是“不支持”
        fb, patch = fb_with([(1, b"FAILED (Status read failed (Too many links))\n", False)])
        with patch, self.assertRaises(P.CommandFailed):
            fb.fetch("init_boot_a", out)
        # 成功过之后，哪怕失败信息写着“不支持”也是失败
        fb, patch = fb_with([(0, b"", True), (1, unsupported, False), (0, b"", True)])
        with patch:
            self.assertTrue(fb.fetch("init_boot_a", out))
            with self.assertRaises(P.CommandFailed):
                fb.fetch("init_boot_a", out)
            self.assertTrue(fb.fetch("init_boot_a", out))
        # 成功是按模式记的：bootloader 里能读不代表 fastbootd 里能读
        fb, patch = fb_with([(0, b"", True), (1, unsupported, False)])
        with patch:
            fb._mode = "bootloader"
            self.assertTrue(fb.fetch("init_boot_a", out))
            fb._mode = "fastbootd"
            self.assertIsNone(fb.fetch("init_boot_a", out))

    def test_getvar_all_fingerprint_with_colons(self):
        """getvar all 里构建指纹的值本身带冒号。"""
        fb = P.Fastboot(["x"], "S1")
        err = b"(bootloader) system-fingerprint:a/b/c:13/ID/1:user/keys\n(bootloader) partition-size:boot_a:0x10\nall: \n"
        with mock.patch.object(P.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"", err)):
            v = fb.getvar_all()
        self.assertEqual(v, {"system-fingerprint": "a/b/c:13/ID/1:user/keys", "partition-size:boot_a": "0x10"})


# ------------------------------------------------------------------------------------------------
class WiringTest(unittest.TestCase):
    def test_commands_are_registered(self):
        from psl import image
        self.assertLess(cli.MODULES.index("simdev"), cli.MODULES.index("provision"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["--help"])
        for word in ("install", "restore", "simdev", "image", "device"):
            self.assertIn(word, out.getvalue())
        self.assertNotIn("加载失败", out.getvalue())
        rc, _out, err = run_cli(["install"])                              # 没给设备：不猜
        self.assertEqual(rc, 1)
        self.assertIn("--device", err)
        msg = image.disabled_message("image", "flash")
        self.assertIn("硬禁用", msg)
        self.assertIn("psl install", msg)

    def test_no_forbidden_words_in_installer_commands(self):
        """安装器源码里没有 erase / format / set_active 之类命令的发送点：所有命令都经过 Fastboot.run → check_command。"""
        src = Path(P.__file__).read_text()
        self.assertEqual(src.count("subprocess.run("), 1)
        self.assertNotIn("shell=True", src)
        self.assertNotIn("os.system", src)
        self.assertNotIn("Popen", src)


if __name__ == "__main__":
    unittest.main()
