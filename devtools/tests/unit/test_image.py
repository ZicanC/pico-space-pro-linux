"""刷写/解锁/恢复类命令硬禁用：退出码 3，且不启动任何子进程（PATH 里放假的 fastboot/adb 记录调用）。"""
import contextlib
import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import cli, image  # noqa: E402

BIN = Path(__file__).resolve().parents[2] / "bin" / "psl"


class DisabledTest(unittest.TestCase):
    CASES = [
        ["image", "flash"],
        ["image", "flash", "--all", "--force", "init_boot", "x.img"],
        ["device", "unlock"],
        ["device", "lock"],
        ["device", "recovery", "--yes"],
        ["device", "backup"],
        ["device", "reboot-bootloader"],
    ]

    def test_in_process_no_subprocess(self):
        for argv in self.CASES:
            err = io.StringIO()
            with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("不应启动子进程")), \
                    mock.patch.object(os, "system", side_effect=AssertionError("不应调用 os.system")), \
                    contextlib.redirect_stderr(err):
                rc = cli.main(argv)
            self.assertEqual(rc, image.DISABLED_EXIT, argv)
            self.assertIn("硬禁用", err.getvalue())
            self.assertIn("阶段 0", err.getvalue())

    def test_fake_tools_not_called(self):
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / "called"
            for tool in ("fastboot", "adb", "edl", "dd", "sudo"):
                f = Path(d) / tool
                f.write_text("#!/bin/sh\necho \"$0 $*\" >> %s\nexit 0\n" % marker)
                f.chmod(f.stat().st_mode | stat.S_IEXEC)
            env = dict(os.environ, PATH=d + os.pathsep + os.environ.get("PATH", ""))
            for argv in self.CASES:
                cp = subprocess.run([sys.executable, str(BIN)] + argv, env=env, capture_output=True, text=True)
                self.assertEqual(cp.returncode, image.DISABLED_EXIT, (argv, cp.stderr))
            self.assertFalse(marker.exists(), marker.read_text() if marker.exists() else "")

    def test_no_device_tools_in_source(self):
        """psl 源码里不应出现调用 fastboot/adb/edl 的命令行。"""
        src = Path(__file__).resolve().parents[2] / "psl"
        for py in src.glob("*.py"):
            text = py.read_text()
            for tool in ('"fastboot"', "'fastboot'", '"adb"', "'adb'", '"edl"', "'edl'"):
                self.assertNotIn(tool, text, "%s 含有 %s" % (py.name, tool))

    def test_build_plan(self):
        ns = type("A", (), {})()
        for n in ("relock", "rootfs", "initramfs", "kernel", "assets"):
            setattr(ns, n, False)
        self.assertEqual(image.build_plan(ns), ["rootfs", "initramfs"])
        ns.relock = True
        self.assertEqual(image.build_plan(ns), ["relock", "rootfs"])


if __name__ == "__main__":
    unittest.main()
