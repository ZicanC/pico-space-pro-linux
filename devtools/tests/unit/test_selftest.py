"""selftest：判据（纯函数：位姿解析、运行结果判定、devkit status 解析、stdout 约定、trace 判定、pkg build 计数），
子进程的 stdout/stderr 分开记录、目标固定为自测实例，各步骤对 psl 的调用（用假的 psl），失败后清理自测实例。
不需要 docker 或虚拟机。"""
import io
import math
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import psl  # noqa: E402
from psl import common as C  # noqa: E402
from psl import selftest as S  # noqa: E402


def fake_run(n=150, y=1.6, flags="f", moved=0.1025, system="Monado: Headset (test)", step_ns=13888889):
    lines = ["RUNTIME version=25.1.0 name=Monado", "SYSTEM id=1 vendor=0x2a orientation_tracking=1 "
             "position_tracking=1 name=%s" % system]
    for i in range(n):
        a = 2 * math.pi * i / 300
        lines.append("POSE frame=%d t=%d flags=0x%s pos=%.6f,%.6f,%.6f quat=0.000000,0.000000,0.000000,1.000000"
                     % (i, 1000000000 + i * step_ns, flags, 0.05 * math.cos(a), y, 0.05 * math.sin(a)))
    lines.append("CHECK PASS frames=%d/%d tracked=%d (100%%) moved=%.4f m path=0.2 m" % (n, n, n, moved))
    return "\n".join(lines) + "\n"


class PoseParseTest(unittest.TestCase):
    def test_parse(self):
        p = S.parse_poses(fake_run(3))
        self.assertEqual(len(p), 3)
        self.assertEqual(p[0][0], 0)
        self.assertEqual(p[1][2], 0xF)
        self.assertAlmostEqual(p[2][3][1], 1.6)

    def test_rejects_nan_and_garbage(self):
        bad = "POSE frame=1 t=2 flags=0xf pos=nan,1,2 quat=0,0,0,1\nPOSE frame=x\n"
        self.assertEqual(S.parse_poses(bad), [])


class AnalyzeRunTest(unittest.TestCase):
    expect = {"system_name_regex": r"\(test\)", "mean_y_range": [1.3, 1.9]}

    def test_pass(self):
        msg = S.analyze_run(fake_run(), 0, self.expect, 100)
        self.assertIn("150 帧位姿", msg)
        self.assertIn("平均高度 1.60 m", msg)

    def test_generic_backend_without_expectations(self):
        S.analyze_run(fake_run(y=0.0), 0, {}, 100)          # LOCAL 空间、没有后端判据也可以

    def test_failures(self):
        cases = [
            (fake_run(), 4, {}),                                  # 退出码
            (fake_run().replace("CHECK PASS", "CHECK FAIL"), 0, {}),
            (fake_run(n=50), 0, {}),                              # 帧数不够
            (fake_run(flags="3"), 0, {}),                         # 没有 TRACKED
            (fake_run(moved=0.001), 0, {}),                       # 不动
            (fake_run(y=0.01), 0, self.expect),                   # 高度不对（LOCAL 空间）
            (fake_run(system="Monado: Other"), 0, self.expect),   # 系统名不对
            (fake_run(step_ns=0), 0, {}),                         # 时间戳不递增
        ]
        for out, rc, exp in cases:
            with self.assertRaises(S.StepFail):
                S.analyze_run(out, rc, exp, 100)


class UnitStatesTest(unittest.TestCase):
    def test_parse(self):
        out = ("== 单元\n  unit psl-copro-sim.service: active\n  user-unit monado.socket: active\n"
               "  user-unit monado.service: inactive\n  linger: psl\n")
        st = S.unit_states(out)
        self.assertEqual(st["unit psl-copro-sim.service"], "active")
        self.assertEqual(st["user-unit monado.service"], "inactive")
        self.assertNotIn("linger", " ".join(st))


class StdoutContractTest(unittest.TestCase):
    def test_sdk_ref(self):
        self.assertEqual(S.parse_sdk_ref("psl-sdk:0123456789ab\n"), "psl-sdk:0123456789ab")
        self.assertEqual(S.parse_sdk_ref("psl-sdk:0123456789ab"), "psl-sdk:0123456789ab")
        for bad in ("", "\n", "构建中…\npsl-sdk:0123456789ab\n", "psl-sdk:0123456789ab\n\n", "psl-sdk:0123456789AB\n",
                    "psl-sdk:0123456789a\n", "psl-sdk:latest\n", "psl-sdk:0123456789ab \n", "other:0123456789ab\n"):
            with self.assertRaises(S.StepFail, msg=repr(bad)):
                S.parse_sdk_ref(bad)

    def test_build_stdout(self):
        S.check_build_stdout("/a/b/build-psl/install\n", Path("/a/b/build-psl/install"))
        for bad in ("", "/a/b/build-psl/install", "-- Installing: x\n/a/b/build-psl/install\n",
                    "/a/b/build-psl/install\nextra\n"):
            with self.assertRaises(S.StepFail, msg=repr(bad)):
                S.check_build_stdout(bad, "/a/b/build-psl/install")


class TraceJudgeTest(unittest.TestCase):
    MSG = "目标 emu:selftest 不能录制 ftrace：内核没有 tracefs（QEMU 测试内核没开 CONFIG_FTRACE）。"

    def test_expected_limitation_and_success(self):
        self.assertIn("退出码 3", S.judge_trace(3, self.MSG))
        self.assertEqual(S.judge_trace(0, ""), "trace-cmd 录制成功")

    def test_other_failures(self):
        for rc, text in ((3, "别的原因"), (255, "连不上目标 emu:selftest（ssh 退出码 255）"),
                         (2, "目标 emu:selftest 上没有 trace-cmd：psl pkg install trace-cmd"), (1, self.MSG)):
            with self.assertRaises(S.StepFail, msg="rc=%d" % rc):
                S.judge_trace(rc, text)


class PkgBuildCountTest(unittest.TestCase):
    def test_count(self):
        log = ("[psl 1] —— [1/2] pkgs/psl-devkit ——\n"
               "[psl 1] 已加入 psl-local：psl-devkit 0.1.0-2（12 KiB，安装后 30 KiB；输入变了）\n"
               "[psl 1] pkgs/psl-emu-guest：输入没变（0123456789abcdef0123456），沿用 psl-local 里的 x.pkg.tar.zst\n"
               "[psl 1] local/pkgs/a：输入没变，登记的包构建时跳过了 check()，重新构建并通过了 check()；保留 …\n")
        self.assertEqual(S.count_pkg_build(log), (1, 1, 1))
        self.assertEqual(S.count_pkg_build(""), (0, 0, 0))

    def test_markers_still_logged_by_pkg(self):
        # 计数依赖 pkg.build_one 的日志措辞：措辞改了这里要跟着改
        from psl import pkg
        src = Path(pkg.__file__).read_text(encoding="utf-8")
        self.assertIn(S.PKG_LOG_BUILT, src)
        self.assertIn(S.PKG_LOG_KEPT, src)
        self.assertIn("重新构建%s", src)                      # "%s重新构建%s" % (…, "并通过了 check()" …)
        self.assertIn("并通过了 check()", src)
        self.assertEqual("重新构建" + "并通过了 check()", S.PKG_LOG_VERIFIED)


class ServiceStateTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(S.parse_service_state("state=active\npid=812\n"), ("active", "812"))
        self.assertEqual(S.parse_service_state("state=failed\npid=0\n"), ("failed", "0"))
        self.assertEqual(S.parse_service_state("Connection refused\n"), ("", ""))


class PackageDirsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="psl-test-st-"))
        for d in ("pkgs/psl-devkit", "pkgs/psl-emu-guest"):
            (self.root / d).mkdir(parents=True)
            (self.root / d / "PKGBUILD").write_text("pkgname=x\n")
        (self.root / "pkgs" / "no-recipe").mkdir()
        self.p = mock.patch.object(C, "DEVTOOLS", self.root)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        shutil.rmtree(str(self.root), ignore_errors=True)

    def test_only_recipes_in_this_checkout(self):
        self.assertEqual(S.package_dirs(), ["pkgs/psl-devkit", "pkgs/psl-emu-guest"])

    def test_fallback_is_filtered_too(self):
        saved = psl.__dict__.pop("pkg", None)               # 让 `from psl import pkg` 失败
        try:
            with mock.patch.dict(sys.modules, {"psl.pkg": None}):
                self.assertEqual(S.package_dirs(), ["pkgs/psl-devkit", "pkgs/psl-emu-guest"])
        finally:
            if saved is not None:
                psl.pkg = saved

    def test_local_recipes_kept_when_present(self):
        (self.root / "local/pkgs/psl-copro-sim").mkdir(parents=True)
        (self.root / "local/pkgs/psl-copro-sim/PKGBUILD").write_text("pkgname=x\n")
        self.assertIn("local/pkgs/psl-copro-sim", S.package_dirs())


FAKE_PSL = r'''
import os, sys, time
a = sys.argv[1:]
if a[:1] == ["sleep"]:
    sys.stdout.write("before\n"); sys.stdout.flush(); time.sleep(float(a[1])); sys.exit(0)
if a[:1] == ["quiet"]:
    sys.exit(0)
sys.stdout.write("out:%s target=%s\n" % (" ".join(a), os.environ.get("PSL_TARGET")))
sys.stderr.write("[psl] 日志 %s\n" % " ".join(a))
sys.exit(int(a[1]) if a[:1] == ["rc"] else 0)
'''


class CtxPslTest(unittest.TestCase):
    """Ctx.psl：stdout、stderr 分开收集和记录，返回 stdout，子进程的 PSL_TARGET 固定为自测实例。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="psl-test-st-ctx-"))
        fake = self.root / "fake-psl.py"
        fake.write_text(FAKE_PSL, encoding="utf-8")
        self.patches = [mock.patch.object(C, "OUT", self.root / "out"),
                        mock.patch.object(S, "PSL", [sys.executable, str(fake)])]
        for p in self.patches:
            p.start()
        self.log = self.root / "selftest.log"
        self.c = S.Ctx(self.log, quick=False, keep=False)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(str(self.root), ignore_errors=True)

    def test_returns_stdout_and_logs_both_streams(self):
        with mock.patch.dict(os.environ, {"PSL_TARGET": "dev"}):          # 用户的 PSL_TARGET 不起作用
            rc, out = self.c.psl("hello", "w o")
        self.assertEqual((rc, out), (0, "out:hello w o target=emu:selftest\n"))
        log = self.log.read_text()
        self.assertIn("$ psl hello 'w o'", log)
        i_out, i_err = log.index("----- stdout -----"), log.index("----- stderr -----")
        self.assertLess(i_out, log.index("out:hello w o"))
        self.assertLess(log.index("out:hello w o"), i_err)
        self.assertLess(i_err, log.index("[psl] 日志 hello w o"))
        self.assertIn("[退出码 0，", log)

    def test_stderr_option(self):
        rc, out, err = self.c.psl("x", stderr=True)
        self.assertEqual(rc, 0)
        self.assertNotIn("日志", out)
        self.assertEqual(err, "[psl] 日志 x\n")

    def test_empty_stream_is_marked(self):
        self.c.psl("quiet")
        self.assertIn("----- stdout：空 -----", self.log.read_text())

    def test_check_rc(self):
        with self.assertRaises(S.StepFail) as cm:
            self.c.psl("rc", "3")
        self.assertIn("退出码 3（期望 0）", str(cm.exception))
        self.assertIn("[psl] 日志 rc 3", str(cm.exception))                # 失败信息带上 stderr 的末尾
        self.assertEqual(self.c.psl("rc", "3", check_rc=None)[0], 3)

    def test_timeout(self):
        rc, out, err = self.c.psl("sleep", "20", timeout=0.5, check_rc=None, stderr=True)
        self.assertEqual(rc, 124)
        self.assertIn("0.5 秒超时", err)

    def test_env(self):
        with mock.patch.dict(os.environ, {"PSL_TARGET": "dev", "OTHER": "1"}):
            env = S.psl_env()
        self.assertEqual(env["PSL_TARGET"], "emu:selftest")
        self.assertEqual(env["OTHER"], "1")


class FakeCtx(S.Ctx):
    """不起子进程：psl() 交给 responder(args) → (退出码, stdout, stderr)，并记下每次调用。"""

    def __init__(self, tmp, responder, keep=False):
        self.tmp = Path(tmp)
        self.log = self.tmp / "selftest.log"
        self.quick = False
        self.keep = keep
        self.notes = []
        self._backend = None
        self._home = "/nonexistent-home"
        self.emu_started = False
        self.emu_removed = False
        self.orig_default = None
        self.calls = []
        self.responder = responder

    def psl(self, *args, timeout=3600, check_rc=0, stderr=False):
        args = [str(a) for a in args]
        self.calls.append(args)
        rc, out, err = self.responder(args)
        if check_rc is not None and rc != check_rc:
            raise S.StepFail("psl %s 退出码 %d" % (" ".join(args), rc))
        return (rc, out, err) if stderr else (rc, out)


class _TmpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="psl-test-st-step-"))

    def tearDown(self):
        shutil.rmtree(str(self.tmp), ignore_errors=True)

    def subdir(self):
        return Path(tempfile.mkdtemp(dir=str(self.tmp)))


class ServiceStepTest(_TmpTest):
    def setUp(self):
        super().setUp()
        self.tpl = self.tmp / "template"
        self.tpl.mkdir()
        (self.tpl / "psl.json").write_text("{}")
        self.deploys = 0
        self.pids = ["100", "200"]
        self.fail = {}

    def respond(self, args):
        if args[:2] == ["new", "systemd-service"]:
            proj = Path(args[4]) / args[2]
            proj.mkdir()
            (proj / "psl.json").write_text("{}")
            return 0, "", ""
        if args[:2] == ["deploy", "--pkg"]:
            self.deploys += 1
            return self.fail.get("deploy", 0), "", "[psl] 重启服务\n"
        if args[0] == "shell" and "is-active" in args[2]:
            return 0, "state=active\npid=%s\n" % self.pids[self.deploys - 1], ""
        if args[0] == "shell" and "pacman -R" in args[2]:
            return self.fail.get("uninstall", 0), "", ""
        if args[:2] == ["pkg", "remove"]:
            return self.fail.get("remove", 0), "", ""
        raise AssertionError("意外的调用：%r" % args)

    def run_step(self, registered=True):
        c = FakeCtx(self.tmp, self.respond)
        repo = {S.SERVICE_NAME: {"file_exists": True}} if registered else {}
        with mock.patch.object(S, "SERVICE_TEMPLATE", self.tpl), \
                mock.patch("psl.pkg.read_repo", return_value=repo):
            try:
                return S.s_service(c), c
            except (S.StepFail, S.Skip) as e:
                return e, c

    @staticmethod
    def kinds(c):
        out = []
        for a in c.calls:
            if a[0] == "shell":
                out.append("shell:state" if "is-active" in a[2] else "shell:cleanup")
            else:
                out.append(" ".join(a[:2]))
        return out

    def test_pass_and_cleanup(self):
        detail, c = self.run_step()
        self.assertIsInstance(detail, str, detail)
        self.assertIn("MainPID 100 → 200", detail)
        self.assertEqual(self.kinds(c), ["new systemd-service", "deploy --pkg", "shell:state", "deploy --pkg",
                                         "shell:state", "shell:cleanup", "pkg remove"])
        self.assertEqual(c.calls[1], ["deploy", "--pkg", str(self.tmp / S.SERVICE_NAME)])
        self.assertIn("sudo systemctl disable --now %s.service" % S.SERVICE_NAME, c.calls[5][2])
        self.assertIn("sudo pacman -R --noconfirm %s" % S.SERVICE_NAME, c.calls[5][2])
        self.assertEqual(c.calls[6], ["pkg", "remove", S.SERVICE_NAME])
        self.assertEqual(c.notes, [])

    def test_no_restart_fails_but_still_cleans_up(self):
        self.pids = ["100", "100"]
        err, c = self.run_step()
        self.assertIsInstance(err, S.StepFail)
        self.assertIn("MainPID 还是 100", str(err))
        self.assertEqual(self.kinds(c)[-2:], ["shell:cleanup", "pkg remove"])

    def test_deploy_failure_still_cleans_up(self):
        self.fail["deploy"] = 1
        err, c = self.run_step()
        self.assertIsInstance(err, S.StepFail)
        self.assertEqual(self.kinds(c), ["new systemd-service", "deploy --pkg", "shell:cleanup", "pkg remove"])

    def test_not_in_repo_is_not_removed(self):
        detail, c = self.run_step(registered=False)
        self.assertIsInstance(detail, str)
        self.assertNotIn("pkg remove", self.kinds(c))

    def test_cleanup_problems_become_notes(self):
        self.fail.update(uninstall=1, remove=2)
        detail, c = self.run_step()
        self.assertIsInstance(detail, str)
        self.assertEqual(len(c.notes), 2)
        self.assertIn("psl pkg remove %s" % S.SERVICE_NAME, c.notes[1])

    def test_template_names_unit_after_project(self):
        # s_service 认定单元名 = <项目名>.service（模板 psl.json 的约定）
        manifest = S.SERVICE_TEMPLATE / "psl.json"
        if not manifest.is_file():
            self.skipTest("没有 templates/systemd-service")
        import json
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8")).get("service"), "@PSL_NAME@.service")

    def test_skip_without_template(self):
        c = FakeCtx(self.tmp, self.respond)
        with mock.patch.object(S, "SERVICE_TEMPLATE", self.tmp / "missing"):
            with self.assertRaises(S.Skip):
                S.s_service(c)
        self.assertEqual(c.calls, [])


class StepCallsTest(_TmpTest):
    """各步骤调用的 psl 命令和对 stdout/stderr 的判定（假的 psl）。"""

    def test_emu_start_uses_own_instance(self):
        def respond(a):
            if a[0] == "shell":
                return 0, "running\nkernel=6.12.58\nbackend=none\n", ""
            return 0, "", ""
        c = FakeCtx(self.tmp, respond)
        with mock.patch("psl.emu.current_backend", return_value={"name": "none", "guest_marker": "none"}) as cb:
            detail = S.s_emu_start(c)
        self.assertEqual(c.calls[0], ["emu", "start", "--fresh", "--name", "selftest", "--ssh-port", "2252"])
        cb.assert_called_with("selftest")
        self.assertTrue(c.emu_started)
        self.assertIn("emu:selftest", detail)

    def test_emu_start_detects_wrong_machine(self):
        c = FakeCtx(self.tmp, lambda a: (0, "running\nbackend=copro-sim\n", "") if a[0] == "shell" else (0, "", ""))
        with mock.patch("psl.emu.current_backend", return_value={"name": "none", "guest_marker": "none"}):
            with self.assertRaises(S.StepFail):
                S.s_emu_start(c)
        self.assertTrue(c.emu_started)                     # 失败了也要由 cleanup_emu 清理

    def test_emu_stop_stops_and_resets(self):
        c = FakeCtx(self.tmp, lambda a: (0, "", ""))
        S.s_emu_stop(c)
        self.assertEqual(c.calls, [["emu", "stop", "--name", "selftest"],
                                   ["emu", "reset", "--name", "selftest", "--force"]])
        self.assertTrue(c.emu_removed)
        c = FakeCtx(self.tmp, lambda a: (0, "", ""), keep=True)
        with self.assertRaises(S.Skip):
            S.s_emu_stop(c)
        self.assertEqual(c.calls, [])

    def test_sdk_checks_stdout(self):
        def responder(build_out):
            def respond(a):
                if a[:2] == ["sdk", "build"]:
                    return 0, build_out, "[psl] 复用底座 …\n[sdk] 安装 70 个锁定的包\n"
                if a[:2] == ["sdk", "run"]:
                    return 0, "  Class:                             ELF64\n  Machine:                           AArch64\n", ""
                return 0, "", ""
            return respond
        self.assertIn("psl-sdk:0123456789ab", S.s_sdk(FakeCtx(self.tmp, responder("psl-sdk:0123456789ab\n"))))
        with self.assertRaises(S.StepFail):
            S.s_sdk(FakeCtx(self.tmp, responder("resolving dependencies...\npsl-sdk:0123456789ab\n")))

    def test_build_checks_stdout(self):
        exe = self.tmp / "run"
        exe.write_text("")
        outs = {}

        def respond(a):
            if a[0] == "new":
                (Path(a[4]) / a[2]).mkdir()
                (Path(a[4]) / a[2] / "psl.json").write_text("{}")
                return 0, "", ""
            return 0, outs.get(a[1], "/inst/%s\n" % Path(a[1]).name), "-- Installing: …\n"

        with mock.patch("psl.project.load_project",
                        side_effect=lambda d: {"install_dir": "/inst/%s" % Path(d).name, "run_path": str(exe)}):
            self.assertIn("stdout 只有安装目录", S.s_new_build(FakeCtx(self.subdir(), respond)))
            outs[str(S.SAMPLE)] = "-- Installing: x\n/inst/openxr-hello\n"
            with self.assertRaises(S.StepFail):
                S.s_new_build(FakeCtx(self.subdir(), respond))

    def test_trace(self):
        def run(rc, err, make_file=False):
            d = self.subdir()

            def respond(a):
                self.assertEqual(a[:2], ["trace", "record"])
                out = Path(a[a.index("-o") + 1])
                self.assertEqual(out.parent, d)                # 不写进当前目录
                if make_file:
                    out.write_bytes(b"trace")
                return rc, "", err
            return S.s_trace(FakeCtx(d, respond))
        self.assertIn("退出码 3", run(3, TraceJudgeTest.MSG))
        self.assertEqual(run(0, "", make_file=True), "trace-cmd 录制成功")
        for rc, err in ((0, ""), (255, "连不上目标"), (2, "没有 trace-cmd")):
            with self.assertRaises(S.StepFail, msg="rc=%d" % rc):
                run(rc, err)

    BACKEND = {"name": "sim", "selftest": {"system_name_regex": r"\(test\)", "mean_y_range": [1.3, 1.9],
                                           "logs": [{"args": ["-u", "x.service"], "regex": "tracking started"}],
                                           "copro_probe": {"args": ["lookup", "svc"], "regex": "0x[0-9a-f]+"}}}

    def ctx(self, respond):
        c = FakeCtx(self.subdir(), respond)
        c._backend = self.BACKEND
        return c

    def test_run_judges_stdout_and_reports_stderr(self):
        self.assertIn("150 帧位姿", S.s_run(self.ctx(lambda a: (0, fake_run(), "[psl] 已部署\n"))))
        with self.assertRaises(S.StepFail) as cm:
            S.s_run(self.ctx(lambda a: (1, "RUNTIME version=1\n", "openxr-hello: xrCreateSession 失败\n")))
        self.assertIn("xrCreateSession 失败", str(cm.exception))     # 失败时带上 stderr 的末尾
        with self.assertRaises(S.StepFail):                           # 位姿只认 stdout
            S.s_run(self.ctx(lambda a: (0, "", fake_run())))

    def test_logs_and_copro_read_stdout(self):
        journal = "".join("Dec 10 host unit[%d]: line\n" % i for i in range(10))

        def respond(a):
            if "--serial" in a:
                return 0, "[    0.000000] Linux version 6.12.58\n", ""
            if "-u" in a:
                return 0, journal + "copro-sim: tracking started\n", ""
            return 0, journal, "[psl] 只是日志\n"
        self.assertIn("串口日志可读", S.s_logs(self.ctx(respond)))

        def journal_on_stderr(a):
            return (0, "", journal) if a == ["logs", "-n", "30"] else respond(a)
        with self.assertRaises(S.StepFail) as cm:                     # psl 自己写到 stderr 的不算 journal
            S.s_logs(self.ctx(journal_on_stderr))
        self.assertIn("系统 journal 读不到", str(cm.exception))
        self.assertIn("lookup", S.s_copro(self.ctx(lambda a: (0, "svc -> addr 0x406\n", ""))))
        with self.assertRaises(S.StepFail):                           # 0x… 出现在 stderr（比如调试信息）不算回答
            S.s_copro(self.ctx(lambda a: (0, "", "debug: fd=0x3\n")))

    def test_safety_message_on_stderr(self):
        msg = "psl image flash（把 PSL 镜像写进设备分区）已硬禁用。\n原因：阶段 0 尚未确认。\n"
        self.assertIn("均硬禁用", S.s_safety(self.ctx(lambda a: (3, "", msg))))   # 说明写在 stderr
        for rc, err in ((0, msg), (3, "别的错误\n"), (1, msg)):
            with self.assertRaises(S.StepFail, msg="rc=%d" % rc):
                S.s_safety(self.ctx(lambda a: (rc, "", err)))

    def test_pkgs_counts_stderr(self):
        build_err = ("[psl 1] 已加入 psl-local：psl-devkit 0.1.0-2（…）\n"
                     "[psl 1] pkgs/psl-emu-guest：输入没变（0123），沿用 psl-local 里的 x\n")
        listing = "名字           版本     架构\npsl-devkit     0.1.0-2  any  ok\npsl-emu-guest  0.2.0-1  any  ok\n"

        def respond(a):
            if a[:2] == ["pkg", "build"]:
                return 0, "/repo/psl-devkit-0.1.0-2-any.pkg.tar.zst\n", build_err
            return 0, listing, ""
        c = FakeCtx(self.tmp, respond)
        with mock.patch.object(S, "package_dirs", return_value=["pkgs/psl-devkit", "pkgs/psl-emu-guest"]), \
                mock.patch("psl.devkit.local_packages", return_value=[]):
            detail = S.s_pkgs(c)
        self.assertIn("这次构建并跑过 check() 的 1 个", detail)
        self.assertIn("输入没变沿用的 1 个", detail)
        self.assertEqual(c.calls[0][:2], ["pkg", "build"])
        self.assertEqual([Path(x).name for x in c.calls[0][2:]], ["psl-devkit", "psl-emu-guest"])


class CleanupTest(_TmpTest):
    """某步失败、没走到 stop 时，cmd_selftest 结束前删除自测实例（--keep 时保留并写备注）。"""
    RESET = ["emu", "reset", "--name", "selftest", "--force"]
    STOP = ["emu", "stop", "--name", "selftest"]

    def run_selftest(self, steps, keep=False, keep_going=False):
        calls = []

        def fake_psl(self_, *args, timeout=3600, check_rc=0, stderr=False):
            calls.append([str(a) for a in args])
            return (0, "", "") if stderr else (0, "")

        def emu_step(c):
            c.emu_started = True
            return "起来了"

        def boom(c):
            raise S.StepFail("坏了")
        table = {"emu": ("emu", "启动模拟器", emu_step), "boom": ("boom", "会失败的一步", boom),
                 "stop": ("stop", "关闭并删除模拟器", S.s_emu_stop)}
        args = SimpleNamespace(only=None, skip=None, start=None, quick=False, keep=keep, keep_going=keep_going)
        out = io.StringIO()
        with mock.patch.object(S, "STEPS", [table[s] for s in steps]), \
                mock.patch.object(S.Ctx, "psl", fake_psl), \
                mock.patch.object(C, "LOGS", self.tmp / "logs"), mock.patch.object(C, "OUT", self.tmp / "out"), \
                mock.patch.object(C, "info"), mock.patch("psl.emu.serial_tail", return_value="  | 串口最后一行"), \
                mock.patch("sys.stdout", out):
            rc = S.cmd_selftest(args)
        log = next((self.tmp / "logs").glob("selftest-*.log")).read_text()
        return rc, calls, out.getvalue(), log

    def test_failure_removes_instance(self):
        rc, calls, out, log = self.run_selftest(["emu", "boom", "stop"])
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [self.RESET])
        self.assertIn("已停止并删除自测实例 selftest", out)
        self.assertIn("串口最后一行", log)
        self.assertEqual(list((self.tmp / "out" / "tmp").iterdir()), [])     # 临时目录也删了

    def test_keep_leaves_it_running(self):
        rc, calls, out, _ = self.run_selftest(["emu", "boom", "stop"], keep=True)
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [])
        self.assertIn("仍在运行（--keep）", out)

    def test_stop_step_does_the_work(self):
        rc, calls, out, _ = self.run_selftest(["emu", "stop"])
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [self.STOP, self.RESET])
        self.assertNotIn("备注", out)
        rc, calls, _, _ = self.run_selftest(["emu", "boom", "stop"], keep_going=True)
        self.assertEqual(calls, [self.STOP, self.RESET])

    def test_nothing_to_clean_when_emu_not_started(self):
        _, calls, _, _ = self.run_selftest(["boom", "stop"])
        self.assertEqual(calls, [])


class StepTableTest(unittest.TestCase):
    def test_names_unique_and_complete(self):
        names = [s[0] for s in S.STEPS]
        self.assertEqual(len(names), len(set(names)))
        for must in ("sdk", "build", "emu", "devkit", "run", "logs", "gdb", "service", "safety", "stop"):
            self.assertIn(must, names)
        self.assertEqual(len(names), 18)
        self.assertEqual(names.index("service"), names.index("strace") + 1)
        self.assertEqual(names.index("trace"), names.index("service") + 1)
        self.assertEqual(names[-1], "stop")

    def test_own_instance(self):
        self.assertEqual(S.EMU_INSTANCE, "selftest")
        self.assertEqual(S.SELFTEST_TARGET, "emu:selftest")
        self.assertNotEqual(S.EMU_SSH_PORT, 2242)                    # default 实例的默认端口



class StraceDeployTest(_TmpTest):
    """没有运行时的后端（公开的 none）上 run/gdb 跳过了部署：strace 步骤不能加 --no-deploy。"""

    def run_step(self, backend):
        summary = "% time     seconds  usecs/call     calls    errors syscall\n"
        c = FakeCtx(self.tmp, lambda args: (0, summary, ""))
        c._backend = backend
        S.s_strace(c)
        return c.calls[-1]

    def test_none_backend_deploys(self):
        self.assertNotIn("--no-deploy", self.run_step({"name": "none", "selftest": {}}))

    def test_runtime_backend_reuses_the_deployed_sample(self):
        args = self.run_step({"name": "copro-sim", "selftest": {"system_name_regex": "x"}})
        self.assertIn("--no-deploy", args)


class UserDefaultTest(unittest.TestCase):
    """自测实例登记时接手了默认目标：恢复成运行前的样子（None、悬空的名字都原样写回）。"""

    def check(self, orig, after_start, want_restore):
        c = SimpleNamespace(orig_default=orig, write=lambda t: None)
        from psl import target as T
        with mock.patch.object(T, "registry_default", return_value=after_start), \
                mock.patch.object(T, "restore_default") as rd:
            S.restore_user_default(c)
        if want_restore:
            rd.assert_called_once_with(orig)
        else:
            rd.assert_not_called()

    def test_restore(self):
        self.check(None, "emu:selftest", True)            # 原来没有默认目标
        self.check("emu:default", "emu:selftest", True)   # 原来的默认目标悬空（--fresh 失败后），被自测实例接手
        self.check("emu:default", "emu:default", False)   # 没变
        self.check("emu:selftest", "emu:selftest", False)  # 用户自己就把自测实例设成了默认


class SelftestPortTest(unittest.TestCase):
    def test_env_override(self):
        for raw, want in (("", 2252), ("2260", 2260), ("0", 2252), ("70000", 2252), ("x", 2252)):
            with mock.patch.dict(os.environ, {"PSL_SELFTEST_SSH_PORT": raw}):
                self.assertEqual(S._selftest_port(), want, raw)


if __name__ == "__main__":
    unittest.main()
