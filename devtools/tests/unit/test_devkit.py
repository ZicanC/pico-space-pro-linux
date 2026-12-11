"""psl.devkit：目标上执行的脚本（真的用 bash 跑，systemctl/sudo/loginctl/sleep/id 换成 PATH 里的桩）、
psl-local 里可用的包、psl devkit install 对单元失败的处理。不需要 docker 或虚拟机。"""
import hashlib
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import common as C  # noqa: E402
from psl import devkit  # noqa: E402
from psl import pkg  # noqa: E402

PACMAN_WARNING_FILTER = "grep -v \"^warning: database file for '[^']*' does not exist\""

# 桩：每次调用记一行到 $STUB_LOG。单元集合用环境变量给（空格分隔；用户单元写成 user:<名>）：
# STUB_UNITS 存在的单元、STUB_ENABLED 被设为开机自启的、STUB_ACTIVE 处于 active 的、STUB_STARTFAIL 启动失败的
STUBS = {
    "systemctl": r"""#!/bin/sh
echo "systemctl $*" >> "$STUB_LOG"
user=""
if [ "$1" = "--user" ]; then user="user:"; shift; fi
has() { case " $1 " in *" $user$2 "*) return 0 ;; esac; return 1; }
case "$1" in
  cat) has "$STUB_UNITS" "$2" ;;
  is-enabled) [ "$2" = "-q" ] && shift; has "$STUB_ENABLED" "$2" ;;
  is-active) [ "$2" = "-q" ] && shift; has "$STUB_ACTIVE" "$2" || exit 3 ;;
  start) if has "$STUB_STARTFAIL" "$2"; then echo "Job for $2 failed." >&2; exit 1; fi ;;
  --no-pager) echo "STUB-FAILED-LIST $*" ;;
esac
""",
    "sudo": "#!/bin/sh\necho \"sudo $*\" >> \"$STUB_LOG\"\nexec \"$@\"\n",
    "loginctl": "#!/bin/sh\necho \"loginctl $*\" >> \"$STUB_LOG\"\n",
    "sleep": "#!/bin/sh\necho \"sleep $*\" >> \"$STUB_LOG\"\n",
    "id": "#!/bin/sh\ncase \"$1\" in -un) echo psl-test-nobody ;; -u) echo 4242 ;; *) echo uid=4242 ;; esac\n",
}


class ScriptTextTest(unittest.TestCase):
    CASES = [([], []), (["a.service"], []), ([], ["b.socket"]), (["a.service", "c.service"], ["b.socket", "d.service"])]

    def _bash_n(self, script):
        cp = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
        self.assertEqual(cp.returncode, 0, cp.stderr + script)

    def test_scripts_parse(self):
        for units, user_units in self.CASES:
            self._bash_n(devkit.emu_post_script(units, user_units))
            self._bash_n(devkit.emu_post_script(units, user_units, wait=1))
            self._bash_n(devkit.status_script(["psl-devkit", "gdb"], units, user_units))

    def test_never_enables_units(self):
        # 开机自启由包负责：这里 enable 会在 ~/.config 留下卸包也删不掉的链接
        for units, user_units in self.CASES:
            for s in (devkit.emu_post_script(units, user_units),
                      devkit.status_script(["psl-devkit"], units, user_units)):
                self.assertNotIn("systemctl --user enable", s)
                self.assertNotIn("systemctl enable", s)
                self.assertNotIn("enable --now", s)

    def test_status_filters_pacman_warning(self):
        s = devkit.status_script(["psl-devkit"], ["a.service"], ["b.socket"])
        self.assertIn(PACMAN_WARNING_FILTER, s)
        self.assertIn("printf '  unit %s: %s\\n'", s)            # selftest.unit_states 按这个格式解析
        self.assertIn("printf '  user-unit %s: %s\\n'", s)


class PostScriptRunTest(unittest.TestCase):
    """真的执行 emu_post_script（桩代替 systemctl 等），检查退出码和调用了什么。"""

    @classmethod
    def setUpClass(cls):
        # 桩只建一次：macOS 第一次执行新建的可执行文件要额外花零点几秒
        cls.dir = Path(tempfile.mkdtemp(prefix="psl-test-devkit-"))
        cls.stubs = cls.dir / "stubs"
        cls.stubs.mkdir()
        for name, body in STUBS.items():
            p = cls.stubs / name
            p.write_text(body)
            p.chmod(0o755)
        cls.log = cls.dir / "stub.log"
        (cls.dir / "run").mkdir()                     # XDG_RUNTIME_DIR：没有 bus 套接字

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(str(cls.dir), ignore_errors=True)

    def run_script(self, units, user_units, *, exist="", enabled="", active="", startfail="", wait=2):
        env = {"PATH": "%s:/usr/bin:/bin" % self.stubs, "HOME": str(self.dir), "STUB_LOG": str(self.log),
               "XDG_RUNTIME_DIR": str(self.dir / "run"), "STUB_UNITS": exist, "STUB_ENABLED": enabled,
               "STUB_ACTIVE": active, "STUB_STARTFAIL": startfail}
        self.log.write_text("")
        t0 = time.time()
        cp = subprocess.run(["bash", "-s"], input=devkit.emu_post_script(units, user_units, wait=wait),
                            env=env, capture_output=True, text=True, timeout=60)
        return cp, self.log.read_text().splitlines(), time.time() - t0

    def test_all_active_without_user_units(self):
        cp, calls, _ = self.run_script(["a.service"], [], exist="a.service", enabled="a.service", active="a.service")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("sudo systemctl start a.service", calls)
        self.assertFalse([c for c in calls if "loginctl" in c], calls)          # 没有用户单元：不碰 linger
        self.assertFalse([c for c in calls if c.startswith("systemctl --user")], calls)
        self.assertFalse([c for c in calls if c.startswith("sleep")], calls)
        self.assertNotIn("没有被包设为开机自启", cp.stderr)

    def test_all_active_with_user_units(self):
        cp, calls, _ = self.run_script(["a.service"], ["b.socket"], exist="a.service user:b.socket",
                                       enabled="a.service", active="a.service user:b.socket")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("sudo loginctl enable-linger psl-test-nobody", calls)
        self.assertIn("loginctl enable-linger psl-test-nobody", calls)
        self.assertIn("systemctl --user start b.socket", calls)
        # 用户单元没被包设为开机自启时，提示与系统单元相同
        self.assertIn("用户单元 b.socket 没有被包设为开机自启，只启动这一次", cp.stderr)
        self.assertFalse([c for c in calls if " enable " in " %s " % c and "is-enabled" not in c
                          and "enable-linger" not in c], calls)

    def test_system_unit_not_enabled_gets_notice(self):
        cp, _, _ = self.run_script(["a.service"], [], exist="a.service", active="a.service")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("a.service 没有被包设为开机自启，只启动这一次", cp.stderr)

    def test_missing_unit_fails_quickly(self):
        cp, calls, dt = self.run_script(["missing.service", "a.service"], [], exist="a.service",
                                        enabled="a.service", active="a.service", wait=30)
        self.assertEqual(cp.returncode, 1, cp.stderr)
        self.assertIn("（没有单元 missing.service）", cp.stderr)
        self.assertIn("后端要求的单元不存在（提供它的包没装上？）：missing.service", cp.stderr)
        self.assertNotIn("systemctl is-active -q missing.service", calls)    # 不存在的单元不等
        self.assertNotIn("sudo systemctl start missing.service", calls)
        self.assertFalse([c for c in calls if c.startswith("sleep")], calls)
        self.assertIn("systemctl --no-pager --failed", calls)
        self.assertIn("STUB-FAILED-LIST", cp.stderr)
        self.assertLess(dt, 20)

    def test_missing_user_unit_fails(self):
        cp, calls, _ = self.run_script([], ["b.socket"], wait=2)
        self.assertEqual(cp.returncode, 1, cp.stderr)
        self.assertIn("（没有用户单元 b.socket）", cp.stderr)
        self.assertIn("b.socket（用户单元）", cp.stderr)
        self.assertIn("systemctl --user --no-pager --failed", calls)

    def test_inactive_unit_fails_after_wait(self):
        cp, calls, _ = self.run_script(["slow.service"], [], exist="slow.service", enabled="slow.service", wait=3)
        self.assertEqual(cp.returncode, 1, cp.stderr)
        self.assertEqual(len([c for c in calls if c == "sleep 1"]), 3, calls)
        self.assertIn("等了 3 秒仍不是 active：slow.service", cp.stderr)

    def test_start_failure_is_reported(self):
        cp, calls, _ = self.run_script(["bad.service", "a.service"], [], exist="bad.service a.service",
                                       enabled="bad.service a.service", active="a.service", startfail="bad.service")
        self.assertEqual(cp.returncode, 1, cp.stderr)
        self.assertIn("启动失败：bad.service", cp.stderr)
        self.assertNotIn("systemctl is-active -q bad.service", calls)
        self.assertIn("sudo systemctl start a.service", calls)          # 一个失败不妨碍启动其它的

    def test_no_units_at_all(self):
        cp, calls, _ = self.run_script([], [], wait=5)
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(calls, ["sudo systemctl daemon-reload", "systemctl daemon-reload"])


def _desc(name, version, filename, sha):
    return ("%%FILENAME%%\n%s\n\n%%NAME%%\n%s\n\n%%VERSION%%\n%s\n\n%%SHA256SUM%%\n%s\n\n%%ARCH%%\nany\n\n"
            % (filename, name, version, sha))


class LocalPackagesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="psl-test-devkit-repo-"))
        self.p = mock.patch.object(C, "REPO_DIR", self.root / "repo")
        self.p.start()
        self.dir = pkg.repo_dir()
        self.dir.mkdir(parents=True)

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(str(self.root), ignore_errors=True)

    def write_db(self, entries):
        with tarfile.open(str(self.dir / pkg.DB_NAME), "w:gz") as tf:
            for name, ver, fn, sha in entries:
                body = _desc(name, ver, fn, sha).encode()
                ti = tarfile.TarInfo("%s-%s/desc" % (name, ver))
                ti.size = len(body)
                tf.addfile(ti, io.BytesIO(body))

    def test_only_entries_whose_file_exists(self):
        data = b"package bytes"
        (self.dir / "a-1.0-1-any.pkg.tar.zst").write_bytes(data)
        (self.dir / ".b-1.0-1-any.pkg.tar.zst.part-psl").write_bytes(b"half")   # 发布中的临时文件不算
        self.write_db([("a", "1.0-1", "a-1.0-1-any.pkg.tar.zst", hashlib.sha256(data).hexdigest()),
                       ("b", "1.0-1", "b-1.0-1-any.pkg.tar.zst", "0" * 64)])
        # 只看文件在不在，不算 sha256
        with mock.patch.object(C, "sha256_file", side_effect=AssertionError("local_packages 不应计算 sha256")):
            self.assertEqual(devkit.local_packages(), ["a"])

    def test_no_database(self):
        self.assertEqual(devkit.local_packages(), [])


class CmdInstallTest(unittest.TestCase):
    """后端要求的单元起不来时 psl devkit install 失败，但先把状态打印出来。"""

    def _run(self, post_rc, kind="emu"):
        calls = []

        def ssh(remote, input=None, check=True, timeout=None, **kw):
            what = "post" if input and "daemon-reload" in input else "status"
            calls.append((what, check))
            return SimpleNamespace(returncode=post_rc if what == "post" else 0)

        t = SimpleNamespace(name="emu:x" if kind == "emu" else "dev", kind=kind, emu="x" if kind == "emu" else None,
                            ssh=ssh)
        be = {"name": "test-be", "guest_packages": ["psl-emu-guest"], "guest_units": ["a.service"],
              "guest_user_units": ["b.socket"]}
        args = SimpleNamespace(target=None, profile="auto", extra=None, offline=False, reinstall=False)
        with mock.patch.object(devkit.T, "get", return_value=t), \
                mock.patch.object(devkit, "install_packages"), \
                mock.patch.object(devkit, "backend_of", return_value=be), \
                mock.patch.object(C, "info"):
            try:
                return devkit.cmd_install(args), calls
            except C.PslError as e:
                return e, calls

    def test_success(self):
        rc, calls = self._run(0)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [("post", False), ("status", False)])

    def test_units_not_running_fails_after_status(self):
        err, calls = self._run(1)
        self.assertIsInstance(err, C.PslError)
        self.assertEqual(err.code, 1)
        self.assertIn("test-be", str(err))
        self.assertEqual(calls, [("post", False), ("status", False)])

    def test_device_profile_has_no_post_script(self):
        rc, calls = self._run(1, kind="ssh")
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [("status", False)])


if __name__ == "__main__":
    unittest.main()
