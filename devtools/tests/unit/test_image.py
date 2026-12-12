"""刷写/解锁/恢复类命令硬禁用：退出码 3，且不启动任何子进程（PATH 里放假的 fastboot/adb 记录调用）。
image_info：SDK 锁与 rootfs 包集合是否对应（假的 stageA，见 sdk/tests/unit-test.py 的 fake_stagea）。"""
import argparse
import contextlib
import importlib.util
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import cli, image, sdk  # noqa: E402
from psl import common as C  # noqa: E402

BIN = Path(__file__).resolve().parents[2] / "bin" / "psl"


def _sdk_unit_test():
    """sdk/tests/unit-test.py（它的 fake_stagea 造最小的 stageA 产物）。"""
    path = Path(__file__).resolve().parents[2] / "sdk" / "tests" / "unit-test.py"
    spec = importlib.util.spec_from_file_location("psl_sdk_unit_test_for_image", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


U = _sdk_unit_test()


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


@unittest.skipUnless((C.DEVTOOLS / "sdk" / "packages.lock").exists(), "没有 sdk/packages.lock")
class FromRepoTest(unittest.TestCase):
    """psl image build --from-repo：base/image/build-image.sh 的包装（base/DESIGN.md §6）。"""

    def ns(self, **kw):
        d = dict(from_repo=True, ext4=False, base_only=False, meta_order=False, out=None, dry_run=True,
                 relock=False, rootfs=False, initramfs=False, kernel=False, assets=False)
        d.update(kw)
        return argparse.Namespace(**d)

    def test_argv(self):
        self.assertEqual(image.from_repo_argv(self.ns()), ["bash", str(image.FROM_REPO_SCRIPT)])
        argv = image.from_repo_argv(self.ns(ext4=True, base_only=True, meta_order=True, out="/tmp/psl-img-x"))
        self.assertEqual(argv[2:5], ["--ext4", "--base-only", "--meta-order"])
        self.assertEqual(argv[5], "--out")
        self.assertTrue(argv[6].endswith("psl-img-x"))

    def test_script_exists_and_default_is_erofs_only(self):
        self.assertTrue(image.FROM_REPO_SCRIPT.is_file())
        self.assertTrue((image.FROM_REPO_SCRIPT.parent / "in-container" / "mkimage.sh").is_file())
        self.assertNotIn("--ext4", image.from_repo_argv(self.ns()))

    def test_dry_run_starts_nothing(self):
        out = io.StringIO()
        with mock.patch.object(C, "run", side_effect=AssertionError("不应启动子进程")), contextlib.redirect_stdout(out):
            self.assertEqual(image.cmd_build(self.ns(ext4=True)), 0)
        self.assertIn("build-image.sh --ext4", out.getvalue())

    def test_rejects_mixing_with_stagea_parts(self):
        with self.assertRaises(C.PslError) as cm:
            image.cmd_build(self.ns(rootfs=True))
        self.assertEqual(cm.exception.code, 2)
        with self.assertRaises(C.PslError) as cm:
            image.cmd_build(self.ns(from_repo=False, ext4=True))
        self.assertEqual(cm.exception.code, 2)

    def test_runs_the_script_with_work_dirs(self):
        calls = []

        def fake_run(cmd, **kw):
            calls.append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(C, "run", side_effect=fake_run), mock.patch.object(C, "docker_config_dir"), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(image.cmd_build(self.ns(dry_run=False)), 0)
        self.assertEqual(len(calls), 1)
        cmd, kw = calls[0]
        self.assertEqual(cmd, ["bash", str(image.FROM_REPO_SCRIPT)])
        self.assertEqual(kw["env"], {"PSL_WORK": str(C.WORK), "PSL_STAGEA": str(C.STAGEA)})

    def test_failure_is_reported(self):
        with mock.patch.object(C, "run", return_value=subprocess.CompletedProcess([], 1)), \
                mock.patch.object(C, "docker_config_dir"), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(C.PslError):
                image.cmd_build(self.ns(dry_run=False))

    def test_image_scripts_never_touch_devices(self):
        for f in (image.FROM_REPO_SCRIPT, image.FROM_REPO_SCRIPT.parent / "in-container" / "mkimage.sh"):
            text = f.read_text()
            for tool in ("fastboot", "adb ", "edl "):
                self.assertNotIn(tool, text, "%s 里出现了 %s" % (f.name, tool.strip()))


class ImageInfoTest(unittest.TestCase):
    """sdk_lock_matches_rootfs：SDK 锁绑定的是 rootfs 的包集合（#rootfs-packages），不是 ext4 的字节；
    stageA 正在重建（清单与 SHA256SUMS 不一致）时立刻给 False，不等（time.sleep 换成报错）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="psl-test-image-"))
        self.root = self.tmp / "stageA"
        U.fake_stagea(self.root)
        real = C.stagea_paths

        def paths():
            return {k: Path(str(v).replace(str(C.STAGEA), str(self.root))) for k, v in real().items()}
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(mock.patch.object(C, "stagea_paths", paths))
        self.stack.enter_context(mock.patch.object(
            sdk.time, "sleep", side_effect=AssertionError("image info 不应等 stageA 重建（rootfs_snapshot 应当 wait=0）")))
        _, pkgs = sdk.rootfs_snapshot(wait=0)
        self.pset = sdk.package_set_hash(pkgs)

    def tearDown(self):
        self.stack.close()
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def info(self, lock_pset):
        with mock.patch.object(sdk, "parse_lock", return_value={"rootfs_packages": lock_pset}):
            return image.image_info()

    def test_lock_matches_the_package_set_not_the_ext4_bytes(self):
        info = self.info(self.pset)
        self.assertIs(info["sdk_lock_matches_rootfs"], True)
        self.assertEqual(info["rootfs"]["sha256"], "a" * 64)
        U.fake_stagea(self.root, ext4_sha="9" * 64)                 # stageA 用同样的包重建：ext4 变了，包集合没变
        info = self.info(self.pset)
        self.assertIs(info["sdk_lock_matches_rootfs"], True)
        self.assertEqual(info["rootfs"]["sha256"], "9" * 64)

    def test_lock_for_another_package_set(self):
        self.assertIs(self.info("0" * 64)["sdk_lock_matches_rootfs"], False)
        self.assertIs(self.info(None)["sdk_lock_matches_rootfs"], False)      # 旧格式的锁没有 #rootfs-packages
        out = io.StringIO()
        with mock.patch.object(sdk, "parse_lock", return_value={"rootfs_packages": "0" * 64}), \
                contextlib.redirect_stdout(out):
            self.assertEqual(image.cmd_info(argparse.Namespace(json=False)), 0)
        self.assertIn("SDK 锁与当前 rootfs 的包集合对应：否", out.getvalue())

    def test_rebuilding_stagea_gives_false_at_once(self):
        (self.root / "out" / "rootfs" / "packages.manifest").write_text(U.MANIFEST + "extra 1-1\n")
        t0 = time.time()
        self.assertIs(self.info(self.pset)["sdk_lock_matches_rootfs"], False)
        self.assertLess(time.time() - t0, 10)


if __name__ == "__main__":
    unittest.main()
