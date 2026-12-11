"""命令行拼装：目标注册表、远端命令的引用（真的用 bash 执行一遍）、journalctl 参数、copro 写命令判断、`--` 分割。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import cli, copro, deploy  # noqa: E402
from psl import target as T  # noqa: E402


class TargetRegistryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reg = Path(self.tmp.name) / "targets.json"
        self.p = mock.patch.object(T, "REGISTRY", self.reg)
        self.p.start()
        os.environ.pop("PSL_TARGET", None)

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_emu_register_and_default(self):
        t = T.register_emu("default", 2242)
        self.assertEqual(t.name, "emu:default")
        self.assertEqual(T.default_name(), "emu:default")
        got = T.get()
        self.assertEqual((got.host, got.port, got.container_host, got.container_port), ("127.0.0.1", 2242, "psl-emu-default", 2242))
        self.assertEqual(T.get("default").name, "emu:default")     # 省略 emu: 前缀
        opts = got.ssh_opts(key="/k")
        self.assertIn("UserKnownHostsFile=/dev/null", opts)         # 模拟器的主机密钥每次 reset 都变
        copts = got.container_ssh_opts()
        self.assertIn(T.KEY_IN_CONTAINER, copts)
        self.assertEqual(got.dest(in_container=True), "psl@psl-emu-default")

    def test_ssh_target_and_remove(self):
        T.register_emu("default", 2242)
        T.put(T.Target(name="dev", kind="ssh", host="172.16.42.1"), make_default=True)
        self.assertEqual(T.default_name(), "dev")
        self.assertIn("StrictHostKeyChecking=accept-new", T.get().ssh_opts(key="/k"))
        T.remove("dev")
        self.assertEqual(T.default_name(), "emu:default")
        with mock.patch.dict(os.environ, {"PSL_TARGET": "emu:default"}):
            self.assertEqual(T.get().name, "emu:default")
        data = json.loads(self.reg.read_text())
        self.assertEqual(set(data["targets"]), {"emu:default"})


class RemoteCommandTest(unittest.TestCase):
    def _run_remote(self, cmd, home):
        return subprocess.run(["bash", "-c", cmd], env={"HOME": home, "PATH": "/usr/bin:/bin"},
                              capture_output=True, text=True)

    def test_run_quoting_executes(self):
        with tempfile.TemporaryDirectory() as home:
            app = Path(home) / "apps" / "my app" / "bin"
            app.mkdir(parents=True)
            exe = app / "hello"
            exe.write_text('#!/bin/sh\nprintf "[%s]" "$@"; printf " FOO=%s" "$FOO"\n')
            exe.chmod(0o755)
            proj = {"name": "my app", "run": "bin/hello", "args": ["a b"], "env": {"FOO": "x'y z"}}
            cmd = deploy.remote_run_cmd(proj, ["--x", "$(touch pwned)", "c;d"], {})
            cp = self._run_remote(cmd, home)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            self.assertEqual(cp.stdout, "[a b][--x][$(touch pwned)][c;d] FOO=x'y z")
            self.assertFalse((Path(home) / "apps" / "my app" / "pwned").exists())

    def test_wrapper_and_rpath(self):
        self.assertEqual(deploy.rpath("~/apps/x y"), "\"$HOME\"/'apps/x y'")
        self.assertEqual(deploy.rpath("/opt/a"), "/opt/a")
        cmd = deploy.remote_run_cmd({"name": "n", "run": "bin/n"}, [], {}, wrapper="gdbserver --once 127.0.0.1:2345")
        self.assertIn("exec psl-app-run gdbserver --once 127.0.0.1:2345 ./bin/n", cmd)

    def _jargs(self, **kw):
        a = dict(output="short-precise", all_boots=False, kernel=False, unit=None, user_unit=None, grep=None,
                 since=None, follow=False, lines=50)
        a.update(kw)
        return SimpleNamespace(**a)

    def test_journal_cmd_system_unit(self):
        cmd = deploy.journal_cmd(self._jargs(unit=["psl-copro-sim.service"], grep="START|STOP"))
        self.assertIn("-u psl-copro-sim.service", cmd)
        self.assertIn("-g 'START|STOP'", cmd)
        self.assertTrue(cmd.startswith("sudo journalctl --no-pager"))

    def test_journal_cmd_user_unit_uses_field_matches(self):
        # sudo journalctl --user-unit 会按 root 的 uid 过滤；必须用字段匹配，并放在所有选项之后
        cmd = deploy.journal_cmd(self._jargs(user_unit=["monado.service"]))
        self.assertNotIn("--user-unit", cmd)
        self.assertTrue(cmd.endswith("-n 50 _SYSTEMD_USER_UNIT=monado.service + USER_UNIT=monado.service"), cmd)
        with self.assertRaises(Exception):
            deploy.journal_cmd(self._jargs(user_unit=["monado.service"], unit=["x.service"]))

    def test_remote_dir_guard(self):
        ok = {"~/apps/x": "~/apps/x", "~/apps/x/": "~/apps/x", "/opt/psl/app": "/opt/psl/app",
              "/home/psl/apps/x": "/home/psl/apps/x", "~/a b": "~/a b"}
        for raw, want in ok.items():
            self.assertEqual(deploy.check_remote_dir(raw), want)
        for bad in ["", "~", "~/", "/", "/home", "/home/psl", "/root", "/usr/lib/x", "/etc/x", "apps",
                    "~/..", "~/apps/../..", "/opt/../home/psl", "~/.", "/var", "/tmp", "a\nb"]:
            with self.assertRaises(Exception, msg=repr(bad)):
                deploy.check_remote_dir(bad)

    def test_copro_write_guard(self):
        self.assertFalse(copro.is_write(["lookup", "some_svc"]))
        self.assertFalse(copro.is_write(["domains"]))
        self.assertFalse(copro.is_write(["pose", "50", "--no-start"]))
        self.assertTrue(copro.is_write(["pose", "50"]))
        self.assertTrue(copro.is_write(["imu", "10"]))
        self.assertTrue(copro.is_write(["some-future-command"]))      # 默认拒绝


class DashDashTest(unittest.TestCase):
    def test_split(self):
        seen = {}
        with mock.patch.object(deploy, "cmd_run", side_effect=lambda a: seen.update(dir=a.dir, app=a.app_args) or 0):
            self.assertEqual(cli.main(["run", "samples/x", "--", "--frames", "5", "--", "z"]), 0)
        self.assertEqual(seen, {"dir": "samples/x", "app": ["--frames", "5", "--", "z"]})

    def test_unknown_option_rejected(self):
        with self.assertRaises(SystemExit):
            with mock.patch("sys.stderr"):
                cli.main(["run", "--frmaes", "5"])


if __name__ == "__main__":
    unittest.main()
