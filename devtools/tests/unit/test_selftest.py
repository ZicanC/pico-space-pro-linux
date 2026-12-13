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


_REAL_WRITE_EVIDENCE = S.write_evidence


def setUpModule():
    """这里的测试会跑 cmd_selftest（用假的 psl）：不写证据记录（它要问 docker 镜像号，还会写进 out/evidence）。
    证据记录本身在 EvidenceTest 里测。"""
    S.write_evidence = lambda c, results, args: None


def tearDownModule():
    S.write_evidence = _REAL_WRITE_EVIDENCE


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

    def test_sdk_root_from_builder_vm(self):
        """构建后端是 Builder VM 时，psl sdk build 的 stdout 是 SDK 根的标识。"""
        self.assertEqual(S.parse_sdk_ref("builder-vm:sdkroot/0123abcd\n"), "builder-vm:sdkroot/0123abcd")
        for bad in ("builder-vm:sdkroot/\n", "builder-vm:sdkroot/a b\n", "x\nbuilder-vm:sdkroot/a\n"):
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


class FakeSim:
    """s_provision 用到的 psl simdev / install / restore 的假实现：只有“装了没有”和故障两个状态。"""
    PRISTINE, INSTALLED = "a" * 64, "b" * 64

    def __init__(self, rollback_ok=True, restore_ok=True, dry_run_writes=False, rollback_guard=True,
                 needs_digest=True):
        self.rollback_guard, self.needs_digest = rollback_guard, needs_digest
        self.installed = False
        self.fault = False
        self.dirty = False                       # 回滚没做干净
        self.writes = []
        self.rollback_ok, self.restore_ok, self.dry_run_writes = rollback_ok, restore_ok, dry_run_writes

    def __call__(self, a):
        if a[:2] == ["simdev", "digest"]:
            return 0, (self.INSTALLED if self.installed or self.dirty else self.PRISTINE) + "\n", ""
        if a[:2] == ["simdev", "boot"]:
            return 0, '{"mode": "%s"}\n' % ("psl" if self.installed else "android"), ""
        if a[:2] == ["simdev", "log"]:
            if "--clear" in a:
                self.writes = []
                return 0, "", ""
            return 0, "".join(w + "\n" for w in self.writes), ""
        if a[:2] == ["simdev", "set"]:
            self.fault = "--fault" in a
            return 0, "", ""
        if a[:2] == ["simdev", "info"]:
            return 0, '{"fetch": "user-build", "kit-vbmeta-digest": "%s"}\n' % ("c" * 64), ""
        if a[0] == "simdev":
            return 0, "", ""
        if a[0] == "install" and "--rollback" in a:
            if "--execute" not in a:
                return 0, "PSL 回滚计划（演练）\n执行要同时加 --execute 和 --yes-delete-psl-data\n", ""
            if "--yes-delete-psl-data" not in a and self.rollback_guard:
                return 1, "", "确认要加 --yes-delete-psl-data\n"
            self.installed = False
            self.writes.append("delete-logical-partition psl_home")
            return (1 if "--yes-delete-psl-data" not in a else 0), "", ""
        if a[0] == "install":
            if self.needs_digest and "--vbmeta-digest" not in a:
                return 1, "[FAIL] 7\n", ""
            if "--execute" not in a:
                if self.dry_run_writes:
                    self.writes.append("flash init_boot_a")
                return 0, "I1 写 journal\n   撤销：删 journal\n加 --execute 才会执行\n", ""
            if self.fault:
                self.writes += ["w%d" % i for i in range(6)]
                self.dirty = not self.rollback_ok
                return 1, "", "已回滚\n"
            self.writes += ["w%d" % i for i in range(11)]
            self.installed = True
            return 0, "", ""
        if a[0] == "restore":
            if "--yes-delete-psl-data" not in a:
                return 1, "", "需要 --yes-delete-psl-data\n"
            self.installed = not self.restore_ok
            return 0, "", ""
        raise AssertionError("没有预料到的命令：%s" % a)


class ProvisionStepTest(_TmpTest):
    """provision 步骤：只用模拟设备（sim:<临时目录>），判据是摘要、启动判定和写命令记录。"""

    def test_pass_and_cleanup(self):
        sim = FakeSim()
        c = FakeCtx(self.tmp, sim)
        detail = S.s_provision(c)
        self.assertIn("11 条写命令", detail)
        self.assertIn("摘要 = 安装前", detail)
        devices = set(a[a.index("--device") + 1] for a in c.calls if "--device" in a)
        self.assertEqual(devices, {"sim:%s" % (self.tmp / "provision-sim")})      # 永远是模拟设备
        self.assertFalse(any("--real-device" in a or "real" in a for a in c.calls))
        installs = [a for a in c.calls if a[0] == "install"]
        self.assertNotIn("--vbmeta-digest", installs[0])                             # 第一次不给 digest：必须被拒绝
        first_install = installs[1]
        self.assertEqual(first_install[first_install.index("--vbmeta-digest") + 1], "c" * 64)
        self.assertNotIn("--execute", first_install)                                 # 先演练
        rollbacks = [a for a in installs if "--rollback" in a]
        self.assertEqual(["--execute" in a for a in rollbacks], [False, True])       # 回滚：先演练，再试没有确认的执行
        self.assertFalse(any("--yes-delete-psl-data" in a for a in rollbacks))
        for opt in ("--rootfs", "--var-image", "--home-image", "--meta-image"):      # 自带测试镜像：不用 docker、stageA
            self.assertIn(opt, first_install)
        self.assertIn(["restore", "--device", "sim:%s" % (self.tmp / "provision-sim"), "--execute",
                       "--yes-delete-psl-data"], c.calls)
        self.assertFalse((self.tmp / "provision-sim").exists())
        self.assertFalse((self.tmp / "provision-img").exists())                      # 测试镜像也删掉

    def test_failures_are_detected(self):
        for kw, msg in ((dict(rollback_ok=False), "没有回滚"), (dict(restore_ok=False), "还原之后"),
                        (dict(dry_run_writes=True), "演练"), (dict(rollback_guard=False), "--rollback")):
            with self.assertRaises(S.StepFail) as cm:
                S.s_provision(FakeCtx(self.subdir(), FakeSim(**kw)))
            self.assertIn(msg, str(cm.exception))

    def test_command_failure_still_cleans_up(self):
        def respond(a):
            return (1, "", "boom") if a[:2] == ["simdev", "create"] else (0, "", "")
        c = FakeCtx(self.tmp, respond)
        with self.assertRaises(S.StepFail):
            S.s_provision(c)
        self.assertFalse((self.tmp / "provision-img").exists())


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


class ScrubTest(unittest.TestCase):
    def test_emails_are_scrubbed_but_units_are_kept(self):
        at = "@"
        self.assertEqual(S.scrub_emails("key of builder+x" + at + "example.org is unknown"), "key of <email> is unknown")
        keep = "serial-getty" + at + "ttyAMA0.service user" + at + "1000.service"
        self.assertEqual(S.scrub_emails(keep), keep)


class E2ETest(unittest.TestCase):
    BE = {"name": "x", "available": True, "kernel": "k/Image", "kernel_modules": "k/mods", "qemu_image": "img:1",
          "selftest": {"display": {"client": ["c"], "size": [4, 4], "viewports": [], "test_package": "p/t.current"}}}

    def test_prereqs(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            w = Path(d)
            pkg, missing = S.e2e_prereqs(self.BE, w, lambda r: False)
            self.assertIsNone(pkg)
            self.assertEqual(len(missing), 4)                 # 内核、模块树、镜像、测试包
            (w / "k" / "mods").mkdir(parents=True)
            (w / "k" / "Image").write_text("x")
            (w / "p").mkdir()
            (w / "p" / "t.current").write_text("t-1.pkg.tar.zst\n")
            pkg, missing = S.e2e_prereqs(self.BE, w, lambda r: True)
            self.assertEqual(len(missing), 1)                 # .current 指向的文件还不在
            (w / "p" / "t-1.pkg.tar.zst").write_text("x")
            pkg, missing = S.e2e_prereqs(self.BE, w, lambda r: True)
            self.assertEqual((pkg, missing), (w / "p" / "t-1.pkg.tar.zst", []))
            _, missing = S.e2e_prereqs(dict(self.BE, available=False, selftest={}), w, lambda r: True)
            self.assertEqual(len(missing), 2)
            # 原生运行方式：查设备模型用 model_check（阶段 B 的 macOS 版 QEMU），不看镜像
            _, missing = S.e2e_prereqs(self.BE, w, lambda r: False, lambda be: None)
            self.assertEqual(missing, [])
            _, missing = S.e2e_prereqs(self.BE, w, lambda r: True, lambda be: "macOS 版 QEMU 不是最新的")
            self.assertEqual(missing, ["macOS 版 QEMU 不是最新的"])

    def test_analyze_bars(self):
        ok = 'x: system "Monado: HMD (device)", views\nx: done, 100 frames submitted, 100 distinct head poses\n'
        self.assertIn("100 帧", S.analyze_bars(ok, {"system_name_regex": r"\(device\)"}))
        with self.assertRaises(S.StepFail):
            S.analyze_bars(ok, {"system_name_regex": r"\(sim\)"})
        with self.assertRaises(S.StepFail):                    # 位姿不变
            S.analyze_bars(ok.replace("100 distinct", "1 distinct"), {})
        with self.assertRaises(S.StepFail):
            S.analyze_bars('x: system "a"\n', {})


class EvidenceTest(_TmpTest):
    """自测结束时写的证据记录：e2e 走到哪个检查点、坏在哪一段；跳过和待接入的不算通过。"""

    BE = {"name": "vivian-qemu", "qemu_image": "img:1", "qemu_args": ["-device", "dev"],
          "selftest": {"display": {"client": ["c"], "size": [4, 4], "viewports": []}}}

    def ctx(self):
        return S.Ctx(self.tmp / "selftest-x.log", quick=False, keep=False)

    def walk(self, c, upto=None):
        c.e2e["ran"] = True
        c.at("boot")
        for nxt in ("copro", "session", "pose", "ap-scanout", "client", None):
            if c.e2e["current"] == upto:
                return
            c.at(nxt, "ok")

    def build(self, c, results):
        from psl import evidence as E
        rec = S.build_evidence(c, results, ["selftest"], self.BE, docker=False)
        self.assertEqual(E.validate(rec), [])
        return rec

    def test_stage_table(self):
        st = S.e2e_stages()
        self.assertEqual([x["id"] for x in st], ["boot", "copro", "session", "pose", "ap-scanout", "client"])
        self.assertEqual([x["segment"] for x in st],
                         ["platform", "transport", "compositor", "transport", "compositor", "compositor"])

    def test_full_pass_is_still_incomplete(self):
        from psl import displaytest as D
        c = self.ctx()
        self.walk(c)
        c.e2e["guest_packages"] = {"monado-pico": "25.1.0-4", "kernel": "6.12"}
        rec = self.build(c, [("unit", "单元测试", "PASS", 1.0, "ok"), ("e2e", "端到端", "PASS", 9.0, "ok")])
        self.assertEqual((rec["result"], rec["complete"], rec["failed_stage"]), ("PASS", False, None))
        self.assertEqual(rec["counts"], {"pass": 8, "fail": 0, "skip": len(D.MODEL_STAGE_IDS), "pending": 0})
        by = {x["id"]: x["status"] for x in rec["stages"]}
        self.assertEqual(by["ap-scanout"], "PASS")
        self.assertEqual({by[i] for i in D.MODEL_STAGE_IDS}, {"SKIP"})        # 模型一侧：归 psl displaytest，不是通过
        self.assertEqual(rec["versions"]["guest_packages"]["monado-pico"], "25.1.0-4")
        self.assertEqual(rec["log"], "logs/selftest-x.log")
        self.assertEqual(rec["repro"], ["tools/workspace.py psl selftest"])
        self.assertTrue(any("psl displaytest" in x for x in rec["skipped"]))

    def test_failure_is_located(self):
        for upto, seg in (("boot", "platform"), ("copro", "transport"), ("session", "compositor"),
                          ("pose", "transport"), ("ap-scanout", "compositor"), ("client", "compositor")):
            c = self.ctx()
            self.walk(c, upto)
            rec = self.build(c, [("e2e", "端到端", "FAIL", 9.0, "坏了：" + upto)])
            self.assertEqual((rec["result"], rec["failed_stage"], rec["failed_segment"]), ("FAIL", upto, seg))
            st = {x["id"]: x for x in rec["stages"]}
            self.assertEqual(st[upto]["actual"], "坏了：" + upto)
            after = [x["status"] for x in rec["stages"][:6]][[x["id"] for x in rec["stages"]].index(upto) + 1:]
            self.assertEqual(set(after) - {"NOT_RUN"}, set())

    def test_e2e_skipped_or_not_selected(self):
        c = self.ctx()
        rec = self.build(c, [("unit", "单元测试", "PASS", 1.0, "ok"), ("e2e", "端到端", "SKIP", 0.0, "没有 QEMU 镜像")])
        self.assertEqual({x["status"] for x in rec["stages"][:6]}, {"SKIP"})
        self.assertEqual((rec["result"], rec["complete"], rec["counts"]["skip"]),
                         ("PASS", False, 1 + len(S.e2e_stages()) + 9))        # e2e 步骤 + 它的 6 个检查点 + 模型一侧 9 个
        self.assertTrue(any("没有 QEMU 镜像" in x for x in rec["skipped"]))
        rec = self.build(c, [("unit", "单元测试", "PASS", 1.0, "ok")])
        self.assertEqual({x["status"] for x in rec["stages"][:6]}, {"SKIP"})
        rec = self.build(c, [("e2e", "端到端", "SKIP", 0.0, "缺")])
        self.assertEqual(rec["result"], "NONE")                    # 什么都没执行：不是 PASS

    def test_argv(self):
        a = SimpleNamespace(quick=True, keep=False, keep_going=True, only=["e2e"], skip=["unit"], start="sdk")
        self.assertEqual(S.selftest_argv(a), ["selftest", "--quick", "--keep-going", "--only", "e2e", "--skip", "unit",
                                              "--from", "sdk"])

    def test_guest_packages(self):
        out = "monado-pico 25.1.0-4\npsl-compositor 0.1.0-4\nother 1\n6.12.58-stageb-emu\n"
        self.assertEqual(S.parse_guest_packages(out), {"monado-pico": "25.1.0-4", "psl-compositor": "0.1.0-4",
                                                       "kernel": "6.12.58-stageb-emu"})
        self.assertEqual(S.parse_guest_packages(""), {})

    def test_write_failure_is_only_a_note(self):
        c = self.ctx()
        with mock.patch.object(S, "build_evidence", side_effect=RuntimeError("boom")):
            self.assertIsNone(_REAL_WRITE_EVIDENCE(c, [], SimpleNamespace(quick=False, keep=False, keep_going=False,
                                                                         only=None, skip=None, start=None)))
        self.assertTrue(any("boom" in n for n in c.notes))


class StepTableTest(unittest.TestCase):
    def test_names_unique_and_complete(self):
        names = [s[0] for s in S.STEPS]
        self.assertEqual(len(names), len(set(names)))
        for must in ("sdk", "build", "emu", "devkit", "run", "logs", "gdb", "service", "safety", "stop"):
            self.assertIn(must, names)
        self.assertEqual(len(names), 21)
        self.assertEqual(names[-1], "e2e")                                       # 另起一个实例：排在 stop 后面
        self.assertEqual(names.index("repo"), names.index("pkgs") + 1)          # 基础层仓库排在目标包后面，不用模拟器
        self.assertEqual(names.index("provision"), names.index("safety") + 1)   # 不用模拟器，排在刷写硬禁用后面
        self.assertEqual(names.index("service"), names.index("strace") + 1)
        self.assertEqual(names.index("trace"), names.index("service") + 1)
        self.assertEqual(names[-2], "stop")

    def test_own_instance(self):
        self.assertEqual(S.EMU_INSTANCE, "selftest")
        self.assertEqual(S.SELFTEST_TARGET, "emu:selftest")
        self.assertNotEqual(S.EMU_SSH_PORT, 2242)                    # default 实例的默认端口



class RepoStepTest(unittest.TestCase):
    """repo 步骤的纯函数（base/DESIGN.md §7）。"""

    ROWS = [
        {"name": "psl-filesystem", "dir": "base/pkgs/psl-filesystem", "arch": "any", "state": "ok"},
        {"name": "psl-initramfs", "dir": "base/pkgs/psl-initramfs", "arch": "aarch64", "state": "ok"},
        {"name": "linux-pico-swan", "dir": "base/pkgs/linux-pico-swan", "arch": "aarch64", "state": "skipped"},
        {"name": "psl-base", "dir": "base/pkgs/psl-base", "arch": "any", "state": "ok"},
        {"name": "psl-devkit", "dir": "pkgs/psl-devkit", "arch": "any", "state": "ok"},
    ]

    def test_rebuild_candidates_prefer_script_packages(self):
        self.assertEqual(S.repo_rebuild_candidates(self.ROWS), ["psl-filesystem", "psl-base"])
        self.assertEqual(S.repo_rebuild_candidates(self.ROWS, limit=5), ["psl-filesystem", "psl-base", "psl-devkit"])

    def test_rebuild_candidates_only_ok_any(self):
        rows = [dict(r) for r in self.ROWS]
        rows[0]["state"] = "skipped"                # 公开检出：base/pkgs 的输入不在
        rows[3]["state"] = "skipped"
        self.assertEqual(S.repo_rebuild_candidates(rows), ["psl-devkit"])
        self.assertEqual(S.repo_rebuild_candidates([r for r in self.ROWS if r["arch"] != "any"]), [])
        rows = [{"name": "zz-other", "arch": "any", "state": "ok"}, {"name": "psl-devkit", "arch": "any", "state": "ok"}]
        self.assertEqual(S.repo_rebuild_candidates(rows), ["psl-devkit", "zz-other"])

    def test_rebuild_includes_one_compiled_package(self):
        """R8：慢的部分不只重建脚本包。"""
        rows = self.ROWS + [{"name": "monado-pico", "arch": "aarch64", "state": "ok"},
                            {"name": "psl-copro-sim", "arch": "aarch64", "state": "ok"},
                            {"name": "pico-copro", "arch": "aarch64", "state": "ok"}]
        self.assertEqual(S.repo_rebuild_compiled(rows), ["pico-copro"])
        rows[-1]["state"] = "drift"
        self.assertEqual(S.repo_rebuild_compiled(rows), ["psl-copro-sim"])
        self.assertEqual(S.repo_rebuild_compiled(self.ROWS), [])         # 公开检出：没有编译的小包，不硬凑

    def test_unittest_counts_include_skipped(self):
        """TEST-1：跳过的测试不算跑过。"""
        self.assertEqual(S.parse_unittest_counts("....\n-----\nRan 21 tests in 0.1s\n\nOK\n"), (21, 0))
        self.assertEqual(S.parse_unittest_counts("Ran 21 tests in 0.1s\n\nOK (skipped=7)\n"), (21, 7))
        self.assertEqual(S.parse_unittest_counts("Ran 1 test in 0.1s\n\nOK (skipped=1)\n"), (1, 1))
        self.assertEqual(S.parse_unittest_counts("Ran 3 tests in 0.1s\n\nOK (expected failures=1, skipped=2)\n"), (3, 2))
        self.assertEqual(S.parse_unittest_counts("boom"), (-1, 0))

    def test_only_unchecked_problems_are_tolerated(self):
        probs = ["linux-pico-swan：输入不存在：kernel/out/psl（还缺 SHA256SUMS）：包文件与锁相符，但没有核对它是否仍与输入相符"]
        self.assertTrue(S.repo_unchecked_only(probs, ["linux-pico-swan"]))
        self.assertFalse(S.repo_unchecked_only(probs, []))
        self.assertFalse(S.repo_unchecked_only(probs + ["psl-base-0.4.0-1-any.pkg.tar.zst：元数据缓存与包文件不符"],
                                               ["linux-pico-swan"]))
        self.assertFalse(S.repo_unchecked_only([], ["linux-pico-swan"]))

    def test_reused_rows_allow_optional_skips(self):
        self.assertTrue(S.repo_all_reused("a\t1-1\tskip\ta.pkg\nlinux-pico-swan\t-\tskipped\t\n"))
        self.assertFalse(S.repo_all_reused("a\t1-1\tskip\ta.pkg\nb\t1-1\tbuilt\tb.pkg\n"))
        self.assertIn("unchecked", S.REPO_GOOD_STATES)
        self.assertNotIn("missing", S.REPO_GOOD_STATES)

    def test_parse_db_listing(self):
        out = "REPO-PKG psl-base 0.4.0-1\nnoise\nREPO-PKG psl-devkit 0.1.0-1\nREPO-FILES 447\n"
        self.assertEqual(S.parse_repo_db_listing(out), ({"psl-base": "0.4.0-1", "psl-devkit": "0.1.0-1"}, 447))
        self.assertEqual(S.parse_repo_db_listing(""), ({}, -1))

    def test_db_script_uses_the_repo_name_and_no_network(self):
        sh = S.REPO_DB_SH.replace("@NAME@", "psl")
        self.assertNotIn("@NAME@", sh)
        self.assertIn("[psl]", sh)
        self.assertIn("Server = file://", sh)
        self.assertNotIn("http", sh)

    def test_sign_subset_drops_packages_that_depend_on_the_key(self):
        conf = "name = psl\npkg = base/pkgs/psl-base\npkg = local/base-pkgs/psl-keyring   # 密钥\npkg = pkgs/psl-devkit\n"
        lock = {"psl-base": {"version": "1-1"}, "psl-keyring": {"version": "1-1"}, "psl-devkit": {"version": "1-1"},
                "linux-pico-swan": {"version": "6-1"}}
        rows = [{"name": "psl-base", "dir": "base/pkgs/psl-base", "state": "ok"},
                {"name": "psl-keyring", "dir": "local/base-pkgs/psl-keyring", "state": "ok"},
                {"name": "linux-pico-swan", "dir": "base/pkgs/linux-pico-swan", "state": "skipped"},
                {"name": "psl-devkit", "dir": "pkgs/psl-devkit", "state": "ok"}]
        has_keyring = (S.C.DEVTOOLS / "local" / "base-pkgs" / "psl-keyring" / "psl-inputs").is_file()
        text, sub, keyed = S.repo_sign_subset(conf, lock, rows)
        self.assertNotIn("linux-pico-swan", sub)             # 这份检出里没有的包不进临时锁
        self.assertIn("pkg = base/pkgs/psl-base", text)
        self.assertIn("pkg = pkgs/psl-devkit", text)
        if has_keyring:
            self.assertEqual(keyed, ["psl-keyring"])
            self.assertNotIn("psl-keyring", text)
            self.assertEqual(sorted(sub), ["psl-base", "psl-devkit"])
        else:                                                # 公开检出：没有 local/，清单原样
            self.assertEqual(keyed, [])
            self.assertIn("psl-keyring", text)

    def test_repo_step_skips_without_base(self):
        with mock.patch.object(S.C, "DEVTOOLS", Path("/nonexistent-devtools")):
            with self.assertRaises(S.Skip):
                S.s_repo(None)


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
