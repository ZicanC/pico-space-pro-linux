"""部署/运行（不需要 docker 或模拟器）。

“目标”是本机的 bash：FakeTarget.ssh_cmd 把远端命令交给 `env HOME=… PATH=… bash -c`，PATH 里放假的
sudo/systemctl/journalctl/sleep 等。这样远端命令（引用、exit $?、trap、timeout(1)）是真的被 shell 执行的。
"""
import contextlib
import io
import os
import pty
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import time
import tty
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import common as C  # noqa: E402
from psl import deploy  # noqa: E402
from psl import devkit  # noqa: E402
from psl import repo  # noqa: E402
from psl import target as T  # noqa: E402


def _gnu_timeout():
    exe = shutil.which("timeout")
    if not exe:
        return None
    cp = subprocess.run([exe, "--version"], capture_output=True, text=True)
    return exe if "GNU coreutils" in cp.stdout else None


GNU_TIMEOUT = _gnu_timeout()
_REAL_RUN = C.run


class FakeTarget(T.Target):
    """ssh 换成本机的 bash：HOME 和 PATH 由测试决定。quiet=True：远端命令的 stdout/stderr 丢掉（不管它们原来
    要去哪；只用于不需要取回输出的命令）。"""

    def __init__(self, home, path, env=None, quiet=False, **kw):
        super().__init__(name=kw.pop("name", "fake"), kind=kw.pop("kind", "emu"), host="127.0.0.1", **kw)
        self._home, self._path, self._env, self._quiet = str(home), str(path), dict(env or {}), quiet

    def ssh_cmd(self, remote=None, *, tty=False, extra=()):
        envs = ["HOME=" + self._home, "PATH=" + self._path] + ["%s=%s" % kv for kv in sorted(self._env.items())]
        remote = remote or "true"
        if self._quiet:
            remote = "exec >/dev/null 2>&1; " + remote
        return ["/usr/bin/env", "-i"] + envs + ["bash", "-c", remote]


class _Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.home = self.dir / "home"
        self.bin = self.dir / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        self.path = "%s:/usr/bin:/bin" % self.bin

    def stub(self, name, body, shell="/bin/sh"):
        p = self.bin / name
        p.write_text("#!%s\n%s" % (shell, body))
        p.chmod(0o755)
        return p

    def app(self, name, body):
        """目标上部署好的应用 ~/apps/<名字>/bin/<名字>。"""
        d = self.home / "apps" / name / "bin"
        d.mkdir(parents=True, exist_ok=True)
        p = d / name
        p.write_text(body)
        p.chmod(0o755)
        return {"name": name, "run": "bin/" + name, "args": [], "env": {}}

    def target(self, **env):
        return FakeTarget(self.home, self.path, env)


# ---------------------------------------------------------------- 退出码
class RemoteExitCodeTest(_Case):
    def run_remote(self, proj, **kw):
        cmd = deploy.remote_run_cmd(proj, [], {}, **kw)
        return subprocess.run(self.target().ssh_cmd(cmd), capture_output=True, text=True)

    def test_normal_exit_code_and_stdout_unchanged(self):
        proj = self.app("hello", "#!/bin/sh\necho line1\necho line2\nexit 3\n")
        cp = self.run_remote(proj)
        self.assertEqual((cp.returncode, cp.stdout), (3, "line1\nline2\n"))
        proj = self.app("ok", "#!/bin/sh\necho fine\n")
        self.assertEqual(self.run_remote(proj).returncode, 0)

    def test_signal_death_is_128_plus_n(self):
        proj = self.app("crash", "#!/bin/sh\necho before\nkill -SEGV $$\n")
        cp = self.run_remote(proj)
        self.assertEqual(cp.returncode, 128 + signal.SIGSEGV, cp.stderr)   # 原来 exec：会话进程被信号结束 → ssh 255
        self.assertEqual(cp.stdout, "before\n")
        proj = self.app("abrt", "#!/bin/sh\nkill -ABRT $$\n")
        self.assertEqual(self.run_remote(proj).returncode, 128 + signal.SIGABRT)

    def test_with_real_psl_app_run(self):
        real = Path(deploy.__file__).resolve().parents[1] / "pkgs" / "psl-devkit" / "psl-app-run"
        os.symlink(str(real), str(self.bin / "psl-app-run"))
        proj = self.app("hello", "#!/bin/sh\necho hi \"$@\"\nexit 5\n")
        cmd = deploy.remote_run_cmd(proj, ["a b"], {})
        cp = subprocess.run(self.target().ssh_cmd(cmd), capture_output=True, text=True)
        self.assertEqual((cp.returncode, cp.stdout), (5, "hi a b\n"), cp.stderr)
        proj = self.app("crash", "#!/bin/sh\nkill -SEGV $$\n")
        self.assertEqual(self.run_remote(proj).returncode, 128 + signal.SIGSEGV)

    def test_missing_deploy_dir_is_127(self):
        cp = self.run_remote({"name": "nothere", "run": "bin/nothere"})
        self.assertEqual(cp.returncode, 127)

    def test_ctrl_c_with_tty_reports_130(self):
        """-t 时 Ctrl-C 的 SIGINT 发给整个前台进程组（shell 也收到）：没有 trap 时 shell 跟着被信号结束（ssh 报 255）。"""
        marker = self.dir / "started"
        proj = self.app("sleeper", "#!/bin/sh\ntouch %s\nexec sleep 30\n" % marker)
        cmd = deploy.remote_run_cmd(proj, [], {})
        p = subprocess.Popen(self.target().ssh_cmd(cmd), start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(200):
                if marker.exists():
                    break
                time.sleep(0.05)
            time.sleep(0.1)
            os.killpg(p.pid, signal.SIGINT)
            self.assertEqual(p.wait(timeout=10), 128 + signal.SIGINT)
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()

    @unittest.skipUnless(GNU_TIMEOUT, "没有 GNU coreutils 的 timeout")
    def test_remote_timeout(self):
        os.symlink(GNU_TIMEOUT, str(self.bin / "timeout"))
        # 收到 SIGTERM 就正常退出的守护进程（模板 systemd-service 就是这样）：timeout(1) 报 124
        proj = self.app("daemon", "#!%s\nimport signal, sys, time\n"
                                  "signal.signal(signal.SIGTERM, lambda *a: (print('term', flush=True), sys.exit(0)))\n"
                                  "print('start', flush=True)\ntime.sleep(30)\n" % sys.executable)
        t0 = time.time()
        cp = self.run_remote(proj, timeout=0.5)
        self.assertEqual((cp.returncode, cp.stdout), (124, "start\nterm\n"), cp.stderr)
        self.assertLess(time.time() - t0, 10)
        # 不理 SIGTERM 的：TIMEOUT_KILL_AFTER 秒后 SIGKILL → 137
        proj = self.app("stubborn", "#!%s\nimport signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                                    "time.sleep(30)\n" % sys.executable)
        with mock.patch.object(deploy, "TIMEOUT_KILL_AFTER", 0.3):
            cp = self.run_remote(proj, timeout=0.5)
        self.assertEqual(cp.returncode, 137, cp.stderr)
        # 没超时：退出码照常
        proj = self.app("quick", "#!/bin/sh\nexit 4\n")
        self.assertEqual(self.run_remote(proj, timeout=30).returncode, 4)


# ---------------------------------------------------------------- psl run
class CmdRunTest(_Case):
    def args(self, **kw):
        a = dict(target=None, dir=None, no_build=True, no_deploy=True, release=False, env=None, timeout=None,
                 tty=False, app_args=[])
        a.update(kw)
        return SimpleNamespace(**a)

    def cmd_run(self, proj, **kw):
        out = self.dir / "out.txt"
        t = self.target()
        orig = t.ssh_cmd
        # 把应用的输出接到文件里（测试进程自己的 stdout 不动）
        t.ssh_cmd = lambda remote=None, **k: orig("exec >%s 2>&1; %s" % (out, remote), **k)
        err = io.StringIO()
        with mock.patch.object(T, "get", return_value=t), mock.patch.object(deploy, "prepare", return_value=proj), \
                contextlib.redirect_stderr(err):
            rc = deploy.cmd_run(self.args(**kw))
        return rc, out.read_text() if out.exists() else "", err.getvalue()

    def test_exit_code_and_output(self):
        proj = self.app("hello", "#!/bin/sh\necho \"FOO=$FOO args=$*\"\nexit 3\n")
        rc, out, _ = self.cmd_run(proj, env=["FOO=x y"], app_args=["--", "--frames", "5"])
        self.assertEqual((rc, out), (3, "FOO=x y args=--frames 5\n"))

    def test_signal(self):
        proj = self.app("crash", "#!/bin/sh\nkill -SEGV $$\n")
        rc, _, err = self.cmd_run(proj)
        self.assertEqual(rc, 139)
        self.assertNotIn("255", err)

    @unittest.skipUnless(GNU_TIMEOUT, "没有 GNU coreutils 的 timeout")
    def test_timeout_returns_124(self):
        os.symlink(GNU_TIMEOUT, str(self.bin / "timeout"))
        proj = self.app("stubborn", "#!%s\nimport signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                                    "time.sleep(30)\n" % sys.executable)
        with mock.patch.object(deploy, "TIMEOUT_KILL_AFTER", 0.3):
            rc, _, err = self.cmd_run(proj, timeout=0.5)
        self.assertEqual(rc, 124)                                   # 137（被 SIGKILL）也按超时报 124
        self.assertIn("超过 --timeout 0.5 秒", err)

    def test_bad_timeout_and_env(self):
        with mock.patch.object(T, "get", side_effect=AssertionError("参数不对时不应选目标")):
            for kw in ({"timeout": 0}, {"timeout": -1}, {"timeout": float("nan")}, {"timeout": float("inf")},
                       {"env": ["FOO-BAR=1"]}, {"env": ["X;echo hi;Y=2"]}, {"env": ["=v"]}, {"env": ["NOEQ"]}):
                with self.assertRaises(C.PslError, msg=repr(kw)) as cm:
                    deploy.cmd_run(self.args(**kw))
                self.assertEqual(cm.exception.code, 2, kw)

    def test_parse_env(self):
        self.assertEqual(deploy.parse_env(["A=1", "_b2=x=y", "E="]), {"A": "1", "_b2": "x=y", "E": ""})
        with self.assertRaises(C.PslError) as cm:
            deploy.parse_env(["1A=x"])
        self.assertIn("变量名不合法", str(cm.exception))


class LocalTimeoutTest(unittest.TestCase):
    """本地兜底（目标上的 timeout(1) 没起作用时，例如网络卡住）：SIGTERM ssh，不行再 SIGKILL；终端不留在 raw 模式。"""

    def test_terminate_then_kill(self):
        with mock.patch.object(deploy, "LOCAL_TIMEOUT_GRACE", 0.1):
            rc, timed_out = deploy.run_with_timeout([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.1)
            self.assertEqual((rc, timed_out), (-signal.SIGTERM, True))
            with mock.patch.object(deploy, "STOP_GRACE", 0.3):
                t0 = time.time()
                rc, timed_out = deploy.run_with_timeout(
                    [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                                           "time.sleep(30)"], timeout=0.6)
            self.assertEqual((rc, timed_out), (-signal.SIGKILL, True))
            self.assertLess(time.time() - t0, 10)
        self.assertEqual(deploy.run_with_timeout([sys.executable, "-c", "raise SystemExit(7)"], timeout=30), (7, False))
        self.assertEqual(deploy.run_with_timeout([sys.executable, "-c", "pass"]), (0, False))

    def test_tty_restored_after_kill(self):
        """“ssh”把终端切到 raw 后被结束（来不及恢复）：run_with_timeout 事后把终端设置写回去。"""
        master, slave = pty.openpty()
        stdin = os.fdopen(os.dup(slave), "r")
        try:
            with tempfile.TemporaryDirectory() as d:
                before = termios.tcgetattr(slave)
                marker = Path(d) / "raw"
                child = [sys.executable, "-c",
                         "import os, sys, time, tty\n"
                         "fd = os.open(sys.argv[1], os.O_RDWR | os.O_NOCTTY)\n"
                         "tty.setraw(fd)\nopen(sys.argv[2], 'w').close()\ntime.sleep(30)\n",
                         os.ttyname(slave), str(marker)]
                with mock.patch.object(sys, "stdin", stdin), mock.patch.object(deploy, "LOCAL_TIMEOUT_GRACE", 0.0), \
                        mock.patch.object(deploy, "STOP_GRACE", 1.0):
                    rc, timed_out = deploy.run_with_timeout(child, tty=True, timeout=0.8)
                self.assertTrue(marker.exists(), "子进程没来得及把终端切到 raw")
                self.assertEqual((rc, timed_out), (-signal.SIGTERM, True))
                after = termios.tcgetattr(slave)
                after[3] &= ~getattr(termios, "PENDIN", 0)          # 内核切回规范模式时自己置上的状态位
                self.assertEqual(after, before)
                self.assertTrue(after[3] & termios.ICANON and after[3] & termios.ECHO)
                tty.setraw(slave)                                   # 对照：raw 确实和原来不同
                self.assertFalse(termios.tcgetattr(slave)[3] & termios.ICANON)
        finally:
            stdin.close()
            os.close(slave)
            os.close(master)


# ---------------------------------------------------------------- deploy --pkg
SYSTEMCTL = r"""
echo "systemctl $*" >> "$STUB_LOG"
case "$1" in
  daemon-reload) exit 0 ;;
  enable) exit "${STUB_ENABLE_RC:-0}" ;;
  restart) exit "${STUB_RESTART_RC:-0}" ;;
  is-active) echo "${STUB_STATE:-active}"; [ "${STUB_STATE:-active}" = active ] && exit 0; exit 3 ;;
  show)
    case "$3" in
      NRestarts) echo "${STUB_NRESTARTS:-0}" ;;
      Type) echo "${STUB_TYPE:-simple}" ;;
      Result) echo "${STUB_RESULT:-success}" ;;
    esac ;;
  --no-pager) echo "* $3 - stub status"; exit 0 ;;
esac
exit 0
"""


class ServiceRestartTest(_Case):
    def setUp(self):
        super().setUp()
        self.log = self.dir / "log"
        self.stub("systemctl", SYSTEMCTL)
        self.stub("sudo", 'echo "sudo $*" >> "$STUB_LOG"\nexec "$@"\n')
        self.stub("journalctl", 'echo "journal-line ($*)"\n')
        self.stub("sleep", "exit 0\n")                              # 不真的等 2 秒

    def run_script(self, **env):
        env = dict({"STUB_LOG": str(self.log)}, **env)
        t = FakeTarget(self.home, self.path, env)
        cp = t.ssh("bash -s", input=deploy.service_restart_script("demo.service"), check=False, capture=True)
        return cp.returncode, cp.stdout + cp.stderr, self.log.read_text() if self.log.exists() else ""

    def test_active_after_restart(self):
        rc, out, log = self.run_script()
        self.assertEqual(rc, 0, out)
        calls = [l for l in log.splitlines() if l.startswith("systemctl")]
        self.assertEqual(calls[:3], ["systemctl daemon-reload", "systemctl enable demo.service",
                                     "systemctl restart demo.service"])          # restart：重新部署后跑新程序
        self.assertIn("sudo systemctl restart demo.service", log)
        self.assertIn("stub status", out)
        self.assertNotIn("journal-line", out)

    def test_failures_show_status_and_journal(self):
        for env, want_rc in (({"STUB_RESTART_RC": "1"}, 1), ({"STUB_STATE": "activating"}, 3),
                             ({"STUB_STATE": "failed"}, 3), ({"STUB_NRESTARTS": "2"}, 3),
                             ({"STUB_ENABLE_RC": "1"}, 1), ({"STUB_STATE": "inactive", "STUB_TYPE": "oneshot",
                                                             "STUB_RESULT": "exit-code"}, 3)):
            if self.log.exists():
                self.log.unlink()
            rc, out, _ = self.run_script(**env)
            self.assertEqual(rc, want_rc, (env, out))
            # enable 失败时也要打印 status 和 journal（deploy_pkg 的错误信息说“上面是 systemctl status…”）
            self.assertIn("journal-line (--no-pager -u demo.service -n 20)", out, env)
            self.assertIn("stub status", out, env)

    def test_oneshot_success_is_ok(self):
        rc, out, _ = self.run_script(STUB_STATE="inactive", STUB_TYPE="oneshot", STUB_RESULT="success")
        self.assertEqual(rc, 0, out)

    def test_deploy_pkg_returns_service_status(self):
        """cmd_deploy --pkg 的退出码 = 服务检查的结果（原来总是 0）。"""
        proj = {"name": "demo", "root": str(self.dir), "service": "demo.service"}

        def fake_run(cmd, **kw):            # psl pkg build 假装成功；别的（目标上的 bash）照常执行
            if "pkg" in cmd and "build" in cmd:
                return subprocess.CompletedProcess(cmd, 0)
            return _REAL_RUN(cmd, **kw)
        for env, want in (({}, 0), ({"STUB_STATE": "failed"}, 3)):
            # 目标上的输出（systemctl status 等）不进测试进程的 stdout/stderr
            t = FakeTarget(self.home, self.path, dict({"STUB_LOG": str(self.log)}, **env), quiet=True)
            err = io.StringIO()
            with mock.patch.object(C, "run", side_effect=fake_run), \
                    mock.patch.object(devkit, "install_packages") as inst, \
                    mock.patch.object(deploy, "load", return_value=proj), mock.patch.object(T, "get", return_value=t), \
                    contextlib.redirect_stderr(err):
                rc = deploy.cmd_deploy(SimpleNamespace(dir=None, target=None, pkg=True, build=False, release=False,
                                                       no_deps=False))
            self.assertEqual(rc, want, err.getvalue())
            inst.assert_called_once_with(t, ["demo"], reinstall=True)      # 经 devkit.install_packages
            if want:
                self.assertIn("没有正常运行", err.getvalue())
            self.assertIn("systemctl restart demo.service", self.log.read_text())

    def test_deploy_pkg_without_service(self):
        proj = {"name": "demo", "root": str(self.dir), "package": "demo-pkg"}
        t = mock.Mock()
        with mock.patch.object(C, "run", return_value=subprocess.CompletedProcess([], 0)), \
                mock.patch.object(devkit, "install_packages") as inst, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(deploy.deploy_pkg(proj, t), 0)
        inst.assert_called_once_with(t, ["demo-pkg"], reinstall=True)
        t.ssh.assert_not_called()


class TargetDepsTest(unittest.TestCase):
    def test_missing_deps_go_through_devkit(self):
        t = T.Target(name="dev", kind="ssh", host="h")
        with mock.patch.object(repo, "missing_on_target", return_value=["psl-devkit"]), \
                mock.patch.object(devkit, "install_packages") as inst, \
                mock.patch.object(repo, "install", side_effect=AssertionError("不应绕过 devkit")), \
                contextlib.redirect_stderr(io.StringIO()):
            deploy.ensure_target_deps(t, {"target_deps": ["psl-devkit"]})
        inst.assert_called_once_with(t, ["psl-devkit"])

    def test_emu_only_package_refused_on_device(self):
        """devkit 的检查真的生效：psl-emu-* 不能装进 ssh 目标（原来 deploy 直接调 repo.install，检查被绕过）。"""
        t = T.Target(name="dev", kind="ssh", host="h")
        with mock.patch.object(repo, "missing_on_target", return_value=["psl-emu-guest"]), \
                mock.patch.object(repo, "install", side_effect=AssertionError("不应安装")), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(C.PslError) as cm:
                deploy.ensure_target_deps(t, {"target_deps": ["psl-emu-guest"]})
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("只能装进模拟器", str(cm.exception))


# ---------------------------------------------------------------- strace / trace / gdb
class StraceTest(_Case):
    def test_fetch_and_remove(self):
        t = self.target()
        remote = self.dir / "remote.txt"
        local = self.dir / "sub" / "local.txt"
        remote.write_text("a\nb\n")
        self.assertTrue(deploy.fetch_and_remove(t, str(remote), local))
        self.assertEqual(local.read_text(), "a\nb\n")
        self.assertFalse(remote.exists())                           # 取回后删掉
        remote.write_text("")
        local.write_text("old")
        self.assertFalse(deploy.fetch_and_remove(t, str(remote), local))   # 空文件：不算输出
        self.assertEqual(local.read_text(), "old")                  # 已有的本地文件不被覆盖
        self.assertFalse(remote.exists())
        self.assertFalse(deploy.fetch_and_remove(t, str(remote), local))   # 不存在
        self.assertEqual(sorted(p.name for p in local.parent.iterdir()), ["local.txt"])   # 没有留下 .part

    def test_fetch_failure_dies(self):
        t = FakeTarget(self.home, self.path)
        t.ssh_cmd = lambda remote=None, **k: ["/bin/sh", "-c", "exit 255"]
        with self.assertRaises(C.PslError) as cm:
            deploy.fetch_and_remove(t, "/tmp/x", self.dir / "l.txt")
        self.assertEqual(cm.exception.code, 255)

    def test_no_output_is_not_replaced_by_a_stale_file(self):
        """strace 没打开 -o 就退出（--filter 写错等）：不拿上一次的输出冒充。"""
        proj = self.app("hello", "#!/bin/sh\nexit 0\n")
        proj["root"] = str(self.dir)
        names = set()
        for _ in range(3):
            names.add(deploy.strace_remote_out(proj))
            time.sleep(0.002)
        self.assertEqual(len(names), 3, names)                      # 每次一个新名字
        self.stub("strace", "echo 'strace: invalid system call' >&2\nexit 1\n")
        out = self.dir / "strace.txt"
        args = SimpleNamespace(target=None, dir=None, no_build=True, no_deploy=True, env=None, app_args=[],
                               summary=True, filter="opn", output=str(out))
        t = self.target()
        orig = t.ssh_cmd
        t.ssh_cmd = lambda remote=None, **k: orig("exec 2>/dev/null; " + (remote or "true"), **k)
        err = io.StringIO()
        with mock.patch.object(T, "get", return_value=t), mock.patch.object(deploy, "prepare", return_value=proj), \
                mock.patch.object(deploy, "strace_remote_out", return_value=str(self.dir / "remote-strace.txt")), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = deploy.cmd_strace(args)
        self.assertEqual(rc, 1)
        self.assertIn("strace 没有产生输出", err.getvalue())
        self.assertFalse(out.exists())
        # 正常的一次：输出被取回，目标上的文件被删掉
        self.stub("strace", 'while [ "$1" != -o ]; do shift; done; echo "calls total" > "$2"; shift 2; exec "$@"\n')
        with mock.patch.object(T, "get", return_value=t), mock.patch.object(deploy, "prepare", return_value=proj), \
                mock.patch.object(deploy, "strace_remote_out", return_value=str(self.dir / "remote-strace.txt")), \
                contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            rc = deploy.cmd_strace(args)
        self.assertEqual(rc, 0)
        self.assertEqual(out.read_text(), "calls total\n")
        self.assertFalse((self.dir / "remote-strace.txt").exists())


class TraceTest(_Case):
    def test_probe_script_exit_codes(self):
        tracing = self.dir / "tracing"
        tracing.mkdir()
        self.stub("sudo", "exit 1\n")                               # mount 不了
        # PATH 只留测试自己的目录：宿主装了 trace-cmd（CI 的 runner 上有）也不影响结果
        os.symlink(shutil.which("bash") or "/bin/bash", str(self.bin / "bash"))
        self.path = str(self.bin)
        t = self.target()
        self.assertEqual(t.ssh(deploy.trace_probe_script(str(tracing)), check=False).returncode, deploy.TRACE_NO_TRACEFS)
        (tracing / "events").mkdir()
        self.assertEqual(t.ssh(deploy.trace_probe_script(str(tracing)), check=False).returncode, 4)
        self.stub("trace-cmd", "exit 0\n")
        self.assertEqual(t.ssh(deploy.trace_probe_script(str(tracing)), check=False).returncode, 0)

    def _trace(self, rc, stderr=""):
        t = mock.Mock()
        t.name = "emu:default"
        t.ssh.return_value = subprocess.CompletedProcess([], rc, "", stderr)
        args = SimpleNamespace(target=None, events=None, duration=1, output=None)
        err = io.StringIO()
        with mock.patch.object(T, "get", return_value=t), contextlib.redirect_stderr(err):
            try:
                return deploy.cmd_trace(args), err.getvalue(), t
            except C.PslError as e:
                return e, err.getvalue(), t

    def test_cmd_trace_classifies_probe_failures(self):
        res, _, t = self._trace(255, "ssh: connect to host 127.0.0.1 port 2242: Connection refused\n")
        self.assertIsInstance(res, C.PslError)
        self.assertEqual(res.code, 255)                             # 原来：当成“没有 tracefs”，退出码 3
        self.assertIn("Connection refused", str(res))
        res, err, t3 = self._trace(deploy.TRACE_NO_TRACEFS)
        self.assertEqual(res, 3)
        self.assertIn("内核没有 tracefs", err)
        res, err, t4 = self._trace(4)
        self.assertEqual(res, 2)
        self.assertIn("psl pkg install -t emu:default trace-cmd", err)
        res, _, t1 = self._trace(1, "weird")
        self.assertIsInstance(res, C.PslError)
        for m in (t, t3, t4, t1):
            self.assertEqual(m.ssh.call_count, 1)                   # 探测失败时不往下录制


class GdbScriptTest(unittest.TestCase):
    def _script(self, t, kh=""):
        proj = {"name": "n", "run": "bin/n"}
        return deploy.gdb_script(t, proj, [], 2345, ["target remote 127.0.0.1:2345"], False, {}, known_hosts=kh)

    def test_known_hosts_seeded_for_ssh_targets(self):
        t = T.Target(name="dev", kind="ssh", host="172.16.42.1")
        s = self._script(t, "172.16.42.1 ssh-ed25519 AAAA")
        block = "cat > %s <<'PSL_KH_EOF'\n172.16.42.1 ssh-ed25519 AAAA\nPSL_KH_EOF\n" % T.KNOWN_HOSTS_IN_CONTAINER
        self.assertIn(block, s)
        self.assertLess(s.index(block), s.index(" -L 127.0.0.1:2345"))
        self.assertIn("UserKnownHostsFile=" + T.KNOWN_HOSTS_IN_CONTAINER, s)
        self.assertNotIn("PSL_KH_EOF", self._script(t))
        emu_t = T.Target(name="emu:default", kind="emu", host="127.0.0.1", port=2242, container_host="psl-emu-default")
        self.assertIn("UserKnownHostsFile=/dev/null", self._script(emu_t))
        cp = subprocess.run(["bash", "-n"], input=s, text=True, capture_output=True)
        self.assertEqual(cp.returncode, 0, cp.stderr)              # 语法正确

    def test_cmd_gdb_refuses_unreachable_ssh_target(self):
        t = T.Target(name="dev", kind="ssh", host="172.16.42.1")
        args = SimpleNamespace(target="dev", dir=None, no_build=True, no_deploy=True, env=None, app_args=[])
        with mock.patch.object(T, "get", return_value=t), mock.patch.object(deploy, "prepare", return_value={}), \
                mock.patch.object(T, "probe", return_value=(False, "No route to host")):
            with self.assertRaises(C.PslError) as cm:
                deploy.cmd_gdb(args)
        self.assertEqual(cm.exception.code, 255)
        self.assertIn("No route to host", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
