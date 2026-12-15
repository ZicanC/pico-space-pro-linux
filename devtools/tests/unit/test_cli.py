"""命令行拼装：目标注册表、远端命令的引用（真的用 bash 执行一遍）、journalctl 参数、copro 写命令判断、`--` 分割、
命令组的帮助。"""
import contextlib
import io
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
from psl import common as C  # noqa: E402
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
        with mock.patch("sys.stderr"):
            T.remove("dev")
        # 删掉默认目标后不自动换成别的目标（更多情形见 test_target.py 的 DefaultTargetTest）
        self.assertIsNone(T.default_name())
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
        self.assertIn("then psl-app-run gdbserver --once 127.0.0.1:2345 ./bin/n;", cmd)
        # 不 exec：shell 留着把退出码（被信号结束时 128+N）经 exit-status 带回来（test_deploy.py 里真的跑）
        self.assertNotIn("exec ", cmd)
        self.assertTrue(cmd.endswith("fi; exit $?"), cmd)
        self.assertNotIn("timeout", cmd)
        cmd = deploy.remote_run_cmd({"name": "n", "run": "bin/n"}, [], {}, timeout=2.5)
        self.assertIn("then timeout --foreground -k %s 2.5 psl-app-run ./bin/n;" % deploy.TIMEOUT_KILL_AFTER, cmd)
        self.assertIn("else timeout --foreground -k %s 2.5 ./bin/n;" % deploy.TIMEOUT_KILL_AFTER, cmd)
        self.assertEqual([deploy.secs(x) for x in (10, 2.5, 0.1, 1e9, 1e-9)],
                         ["10", "2.5", "0.1", "1000000000", "0.001"])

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

    def test_run_rel_keeps_hidden_dirs(self):
        self.assertEqual(deploy.run_rel({"name": "x", "run": ".bin/x"}), "./.bin/x")
        self.assertEqual(deploy.run_rel({"name": "x", "run": "././bin/x"}), "./bin/x")
        self.assertEqual(deploy.run_rel({"name": "x", "run": ""}), "./bin/x")
        self.assertEqual(deploy.run_rel({"name": "x", "run": "/usr/bin/true"}), "/usr/bin/true")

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


class GroupHelpTest(unittest.TestCase):
    """只给命令组、不给子命令时打印的是这个组自己的用法（原来 psl target 打印 psl shell 的、psl image 打印 psl device 的）。"""

    def test_each_group_prints_its_own_usage(self):
        for group in ("target", "image", "device", "trace"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli.main([group])
            self.assertEqual(rc, 2, group)
            self.assertTrue(out.getvalue().startswith("usage: psl %s " % group), (group, out.getvalue()[:80]))


class SimulatorPassthroughTest(unittest.TestCase):
    """psl simulator 把子命令和它后面的选项原样交给 launch.py（原来 --mode full 这类选项被 psl 报成无法识别）。"""

    def test_options_after_the_subcommand_reach_the_launcher(self):
        from psl import simulator
        for argv in (["start"], ["start", "--mode", "full", "--link", "mr"],
                     ["smoke", "--mode", "full", "--link", "dpu", "--accel", "tcg"], ["prepare"]):
            seen = {}
            with mock.patch.object(simulator.LAUNCHER.__class__, "is_file", return_value=True), \
                    mock.patch.object(simulator.os, "execv", side_effect=lambda exe, a: seen.setdefault("argv", a)):
                rc = cli.main(["simulator"] + argv)
            self.assertEqual(rc, 0, argv)
            self.assertEqual(seen["argv"][3:], argv, argv)
            self.assertTrue(seen["argv"][2].endswith("launch.py"), seen["argv"])


    def test_app_goes_to_build_app(self):
        """psl simulator app [...] runs simulator/macos-app/build-app.py (M5.12); nothing else changes route."""
        from psl import simulator
        for argv in (["app"], ["app", "--check"], ["app", "--test"], ["app", "--open"]):
            seen = {}
            with mock.patch.object(simulator.APP_BUILD.__class__, "is_file", return_value=True), \
                    mock.patch.object(simulator.os, "execv", side_effect=lambda exe, a: seen.setdefault("argv", a)):
                rc = cli.main(["simulator"] + argv)
            self.assertEqual(rc, 0, argv)
            self.assertTrue(seen["argv"][2].endswith("macos-app/build-app.py"), seen["argv"])
            self.assertEqual(seen["argv"][3:], argv[1:], argv)


class CoproArgsTest(unittest.TestCase):
    def _parse(self, argv):
        return cli.build_parser().parse_args(argv)

    def test_misplaced_psl_options_rejected_before_anything_runs(self):
        for argv, want in ((["copro", "imu", "10", "--allow-write"], "psl copro --allow-write imu 10"),
                           (["copro", "imu", "--timeout", "5", "10"], "psl copro --timeout 5 imu 10"),
                           (["copro", "lookup", "svc", "-t", "dev"], "psl copro -t dev lookup svc"),
                           (["copro", "--", "pose", "5", "--target=dev"], "psl copro --target=dev pose 5")):
            a = self._parse(argv)
            with mock.patch.object(T, "get", side_effect=AssertionError("不应选目标")):
                with self.assertRaises(C.PslError) as cm:
                    copro.cmd_copro(a)
            self.assertEqual(cm.exception.code, 2, argv)
            self.assertIn(want, str(cm.exception))
            self.assertIn("前面", str(cm.exception))

    def test_options_before_args_still_work(self):
        a = self._parse(["copro", "--allow-write", "--timeout", "5", "imu", "10"])
        self.assertEqual((a.allow_write, a.timeout, a.cli_args), (True, 5.0, ["imu", "10"]))
        self.assertEqual(copro.misplaced_options(["pose", "50", "--no-start"]), ([], ["pose", "50", "--no-start"]))

    def test_write_refusal_shows_where_the_flag_goes(self):
        a = self._parse(["copro", "imu", "10"])
        dev = T.Target(name="dev", kind="ssh", host="h")
        with mock.patch.object(T, "get", return_value=dev), self.assertRaises(C.PslError) as cm:
            copro.cmd_copro(a)
        self.assertIn("psl copro --allow-write imu 10", str(cm.exception))

    def _run_remote(self, cli_args, body):
        """copro.remote_cmd 真的用 bash 执行：PATH 里放假的 copro-cli 和 sudo（宿主上没有 /etc/psl/emulator）。"""
        with tempfile.TemporaryDirectory() as d:
            for name, text in (("copro-cli", body), ("sudo", 'exec "$@"\n')):
                p = Path(d) / name
                p.write_text("#!/bin/sh\n" + text)
                p.chmod(0o755)
            return subprocess.run(["bash", "-c", copro.remote_cmd(cli_args)], capture_output=True, text=True,
                                  env={"PATH": d + ":/usr/bin:/bin", "HOME": d})

    def test_remote_cmd_exit_codes(self):
        cp = self._run_remote(["domains"], 'echo "args:$*"; exit 7\n')
        self.assertEqual((cp.returncode, cp.stdout), (7, "args:domains\n"))
        cp = self._run_remote(["imu", "1"], "kill -SEGV $$\n")
        self.assertEqual(cp.returncode, 128 + 11, cp.stderr)        # 原来 exec：ssh 只能报 255
        self.assertNotIn("exec ", copro.remote_cmd(["x"]))


class OwnerSpecificsTest(unittest.TestCase):
    def test_no_owner_machine_specifics(self):
        """代码里不写开发者自己机器的细节（Docker VM 大小、不相关的镜像名）。"""
        from psl import common as Cm, emu
        self.assertFalse(hasattr(Cm, "PROTECTED_IMAGES"))
        for mod in (Cm, emu):
            text = Path(mod.__file__).read_text()
            self.assertNotIn("7.75", text, mod.__name__)
            self.assertNotIn("10 核", text, mod.__name__)


class ImageBuildHintTest(unittest.TestCase):
    def test_hint_covers_boot_artefacts_and_snapshotless_instances(self):
        from psl import image
        ns = SimpleNamespace(relock=False, rootfs=False, initramfs=False, kernel=False, assets=False, dry_run=True)
        err = io.StringIO()
        with mock.patch.object(image, "run_stagea", return_value=0) as rs, contextlib.redirect_stderr(err):
            self.assertEqual(image.cmd_build(ns), 0)
        self.assertEqual([c.args[0] for c in rs.call_args_list], ["rootfs", "initramfs"])
        text = err.getvalue()
        for want in ("psl emu reset", "--allow-boot-update", "没有快照的实例", "内核/initramfs", "psl sdk build --relock"):
            self.assertIn(want, text)


if __name__ == "__main__":
    unittest.main()
