"""psl build system / psl test all (psl/regress.py, M5.9): step tables and the no-Docker check."""
import argparse
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from psl import regress as R  # noqa: E402


def args(**kw):
    d = dict(only=None, skip=None, no_docker=False, keep_going=False, list=False, quick=False)
    d.update(kw)
    return argparse.Namespace(**d)


class StepTables(unittest.TestCase):
    def test_names_unique_and_titled(self):
        for steps in (R.BUILD_STEPS, R.TEST_STEPS):
            names = [s["name"] for s in steps]
            self.assertEqual(len(names), len(set(names)))
            for s in steps:
                self.assertTrue(s["title"] and s["cmd"])

    def test_quick_steps_exist(self):
        self.assertTrue(R.QUICK <= {s["name"] for s in R.TEST_STEPS})

    def test_unknown_step_is_refused(self):
        with self.assertRaises(R.C.PslError):
            R.run_steps("test all", R.TEST_STEPS, args(only="nonexistent"))


class NoDocker(unittest.TestCase):
    def run_fake(self, script, no_docker):
        steps = [{"name": "a", "title": "t", "cmd": ["sh", "-c", script], "timeout": 30}]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R.C, "WORK", Path(d)):
            rc = R.run_steps("test all", steps, args(no_docker=no_docker))
            out = next((Path(d) / "devtools" / "out" / "regress").iterdir())
            return rc, json.loads((out / "report.json").read_text())

    def test_docker_call_fails_the_step(self):
        rc, rep = self.run_fake("docker ps || true; exit 0", True)
        self.assertEqual(rc, 1)
        self.assertEqual(rep["steps"][0]["status"], "docker")
        self.assertEqual(rep["steps"][0]["docker_calls"], 1)

    def test_step_without_docker_passes(self):
        rc, rep = self.run_fake("exit 0", True)
        self.assertEqual(rc, 0)
        self.assertEqual(rep["steps"][0]["status"], "pass")

    def test_failing_step_and_skips(self):
        steps = [{"name": "a", "title": "t", "cmd": ["sh", "-c", "exit 3"]},
                 {"name": "b", "title": "t", "cmd": ["true"], "pre": lambda: "缺少 x"}]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R.C, "WORK", Path(d)):
            rc = R.run_steps("test all", steps, args(keep_going=True))
            out = next((Path(d) / "devtools" / "out" / "regress").iterdir())
            rep = json.loads((out / "report.json").read_text())
            summary = (out / "summary.md").read_text()
        self.assertEqual(rc, 1)
        self.assertEqual([s["status"] for s in rep["steps"]], ["fail", "skip"])
        self.assertIn("跳过（不计入通过）：b（缺少 x）", summary)


class SharedBuilderVM(unittest.TestCase):
    """psl build system starts the Builder VM once for the "vm" steps and stops it at the end, only if it started it."""

    def run_build(self, status, start_rc=0, steps=None, **kw):
        calls = []

        def fake(self_, *a, timeout=300):
            calls.append(a)
            out = json.dumps(status) if a[:2] == ("builder", "status") else ""
            rc = start_rc if a[:2] == ("builder", "start") else 0
            return mock.Mock(returncode=rc, stdout=out, stderr="boom" if rc else "")
        steps = steps or [{"name": "native", "title": "t", "cmd": ["true"]},
                          {"name": "a", "title": "t", "cmd": ["true"], "vm": True},
                          {"name": "b", "title": "t", "cmd": ["true"], "vm": True}]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R.C, "WORK", Path(d)), \
                mock.patch.object(R.SharedVM, "_psl", fake):
            rc = R.run_steps("build system", steps, args(**kw))
            out = next((Path(d) / "devtools" / "out" / "regress").iterdir())
            rep = json.loads((out / "report.json").read_text())
        return rc, rep, [c[:2] for c in calls]

    def test_starts_once_and_stops_at_end(self):
        rc, rep, calls = self.run_build({"initialized": True, "running": False})
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [("builder", "status"), ("builder", "start"), ("builder", "stop")])
        self.assertIn("start_s", rep["builder_vm"])

    def test_vm_already_running_is_left_running(self):
        _, rep, calls = self.run_build({"initialized": True, "running": True})
        self.assertEqual(calls, [("builder", "status")])
        self.assertIn("沿用", rep["builder_vm"]["note"])

    def test_start_failure_falls_back_to_per_step(self):
        rc, rep, calls = self.run_build({"initialized": True, "running": False}, start_rc=1)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [("builder", "status"), ("builder", "start")])
        self.assertIn("没有开起来", rep["builder_vm"]["note"])

    def test_what_is_said_at_the_end(self):
        """Not switched off when somebody else has begun to build in it meanwhile (exit code 3)."""
        for code, note in ((0, None), (3, "里面还有别的作业，结束时没有关"), (1, "结束时关机失败")):
            vm, asked = R.SharedVM({}, enabled=True), []
            vm.started = True
            with mock.patch.object(vm, "_psl", lambda *a, timeout: asked.append(a) or mock.Mock(returncode=code)), \
                    mock.patch.object(R.C, "info"):
                vm.close()
                vm.close()
            self.assertEqual((asked, vm.info.get("note")), ([("builder", "stop", "--if-idle")], note))

    def test_stops_even_when_a_step_fails(self):
        steps = [{"name": "a", "title": "t", "cmd": ["sh", "-c", "exit 2"], "vm": True}]
        rc, _, calls = self.run_build({"initialized": True, "running": False}, steps=steps)
        self.assertEqual(rc, 1)
        self.assertEqual(calls[-1], ("builder", "stop"))

    def test_no_vm_steps_selected_no_vm(self):
        _, _, calls = self.run_build({"initialized": True, "running": False}, only="native")
        self.assertEqual(calls, [])

    def test_vm_per_step_disables_sharing(self):
        _, _, calls = self.run_build({"initialized": True, "running": False}, vm_per_step=True)
        self.assertEqual(calls, [])

    def test_test_all_never_shares(self):
        steps = [{"name": "a", "title": "t", "cmd": ["true"], "vm": True}]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R.C, "WORK", Path(d)), \
                mock.patch.object(R.SharedVM, "_psl", side_effect=AssertionError("no VM calls in test all")):
            self.assertEqual(R.run_steps("test all", steps, args()), 0)

    def test_vm_steps_are_marked(self):
        marked = {s["name"] for s in R.BUILD_STEPS if s.get("vm")}
        self.assertNotIn("builder", marked)
        self.assertNotIn("vivian-qemu", marked)
        self.assertTrue({"stagea-kernel", "stageb-kernel-emu", "repo", "compositor-kernel"} <= marked)


class CheckedSteps(unittest.TestCase):
    """A step's "check" (M5.10 Venus steps): exit 0 = up to date, the command is not run and no VM is started;
    CHECK_NO_VM = the command runs without the shared VM; anything else = the command runs as usual."""

    def run_build(self, steps, status=None):
        calls = []

        def fake(self_, *a, timeout=300):
            calls.append(a[:2])
            out = json.dumps(status or {"initialized": True, "running": False}) if a[:2] == ("builder", "status") else ""
            return mock.Mock(returncode=0, stdout=out, stderr="")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R.C, "WORK", Path(d)), \
                mock.patch.object(R.SharedVM, "_psl", fake):
            rc = R.run_steps("build system", steps, args())
            out = next((Path(d) / "devtools" / "out" / "regress").iterdir())
            rep = json.loads((out / "report.json").read_text())
            logs = {s["name"]: (out / s["log"]).read_text() for s in rep["steps"] if s.get("log")}
            summary = (out / "summary.md").read_text()
        return rc, rep, calls, logs, summary

    def test_up_to_date_step_passes_without_running_or_vm(self):
        steps = [{"name": "a", "title": "t", "vm": True, "check": ["sh", "-c", "echo fresh-line; exit 0"],
                  "cmd": ["sh", "-c", "exit 9"]}]
        rc, rep, calls, logs, summary = self.run_build(steps)
        self.assertEqual(rc, 0)
        self.assertEqual(rep["result"], "pass")
        st = rep["steps"][0]
        self.assertEqual((st["status"], st.get("uptodate")), ("pass", True))
        self.assertIn("fresh-line", st["reason"])
        self.assertNotIn("exit", st)
        self.assertEqual(calls, [])
        self.assertIn("fresh-line", logs["a"])
        self.assertIn("已是最新", summary)

    def test_stale_step_runs_with_the_shared_vm(self):
        steps = [{"name": "a", "title": "t", "vm": True, "check": ["sh", "-c", "echo stale; exit 1"],
                  "cmd": ["sh", "-c", "echo built"]}]
        rc, rep, calls, logs, _ = self.run_build(steps)
        self.assertEqual(rc, 0)
        self.assertEqual(rep["steps"][0]["status"], "pass")
        self.assertNotIn("uptodate", rep["steps"][0])
        self.assertEqual(calls, [("builder", "status"), ("builder", "start"), ("builder", "stop")])
        self.assertLess(logs["a"].index("stale"), logs["a"].index("built"))       # check output, then the build's

    def test_no_vm_exit_runs_without_vm(self):
        steps = [{"name": "a", "title": "t", "vm": True, "check": ["sh", "-c", "exit %d" % R.CHECK_NO_VM],
                  "cmd": ["true"]}]
        rc, rep, calls, _, _ = self.run_build(steps)
        self.assertEqual((rc, rep["steps"][0]["status"], calls), (0, "pass", []))

    def test_failing_build_after_stale_check_fails(self):
        steps = [{"name": "a", "title": "t", "check": ["false"], "cmd": ["sh", "-c", "exit 4"]}]
        rc, rep, _, _, _ = self.run_build(steps)
        self.assertEqual((rc, rep["steps"][0]["status"], rep["steps"][0]["exit"]), (1, "fail", 4))

    def test_unrunnable_check_means_run(self):
        steps = [{"name": "a", "title": "t", "check": ["/nonexistent/psl-check"], "cmd": ["true"]}]
        rc, rep, _, _, _ = self.run_build(steps)
        self.assertEqual((rc, rep["steps"][0]["status"]), (0, "pass"))
        self.assertNotIn("uptodate", rep["steps"][0])


class MacosAppSteps(unittest.TestCase):
    """The macOS front end (M5.12): one build step, a test step and three real-QEMU steps, no VM, skipped cleanly without Swift."""

    def test_placement_and_commands(self):
        n = [s["name"] for s in R.BUILD_STEPS]
        self.assertLess(n.index("simulator-guest"), n.index("macos-app"))
        self.assertLess(n.index("macos-app"), n.index("venus-host"))
        b = {s["name"]: s for s in R.BUILD_STEPS}["macos-app"]
        t = {s["name"]: s for s in R.TEST_STEPS}["macos-app"]
        self.assertFalse(b.get("vm") or t.get("vm"))
        self.assertEqual(b["cmd"][1:], ["simulator/macos-app/build-app.py"])
        self.assertEqual(b["check"][1:], ["simulator/macos-app/build-app.py", "--check"])
        self.assertEqual(t["cmd"][1:], ["simulator/macos-app/build-app.py", "--test"])
        self.assertIs(b["pre"], R._swift)
        self.assertIs(t["pre"], R._swift)
        self.assertIn("macos-app", R.QUICK)
        # the real-QEMU runs of the app's core: after the stand-in test, skipped the same way, not in --quick
        tn = [s["name"] for s in R.TEST_STEPS]
        for name, spec in (("sim-app-fast", "fast"), ("sim-app-debug", "debug"), ("sim-app-full-bypass", "full-bypass")):
            st = {s["name"]: s for s in R.TEST_STEPS}[name]
            self.assertLess(tn.index("macos-app"), tn.index(name))
            self.assertEqual(st["cmd"][1:], ["simulator/macos-app/build-app.py", "--real", spec])
            self.assertIs(st["pre"], R._swift)
            self.assertNotIn(name, R.QUICK)
            self.assertFalse(st.get("vm"))
        root = Path(__file__).resolve().parents[3]          # checkout or build copy
        self.assertTrue((root / "simulator/macos-app/build-app.py").is_file())

    def test_skips_without_swift_or_off_macos(self):
        for platform, which, want in (("linux", "/usr/bin/swift", "只在 macOS"), ("darwin", None, "没有 swift")):
            R._SWIFT.clear()
            with mock.patch.object(R.sys, "platform", platform), mock.patch.object(R.shutil, "which", return_value=which):
                why = R._swift()
            self.assertIsNotNone(why)
            self.assertIn(want, why)
        R._SWIFT.clear()
        with mock.patch.object(R.sys, "platform", "darwin"), mock.patch.object(R.shutil, "which", return_value="/usr/bin/swift"), \
                mock.patch.object(R.subprocess, "run", return_value=mock.Mock(returncode=0)):
            self.assertIsNone(R._swift())
        R._SWIFT.clear()

    def test_skipped_step_keeps_the_run_green(self):
        steps = [{"name": "a", "title": "t", "cmd": ["true"], "timeout": 30},
                 {"name": "macos-app", "title": "t", "cmd": ["false"], "pre": lambda: "没有 swift（测试）", "timeout": 30}]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R.C, "WORK", Path(d)):
            rc = R.run_steps("test all", steps, args())
            rep = json.loads(next((Path(d) / "devtools/out/regress").glob("*/report.json")).read_text())
        self.assertEqual(rc, 0)
        st = {r["name"]: r for r in rep["steps"]}
        self.assertEqual(st["macos-app"]["status"], "skip")
        self.assertIn("没有 swift", st["macos-app"]["reason"])


class VenusSteps(unittest.TestCase):
    """--gpu venus build steps (M5.10): placed after what they depend on, incremental, opt-in per host."""

    VENUS = ["venus-host", "venus-qemu", "venus-guest-mesa", "venus-kernel-emu", "venus-kernel-hmd"]

    def names(self):
        return [s["name"] for s in R.BUILD_STEPS]

    def test_order(self):
        # last: after everything they read (stage B QEMU sources, build records, exports), and a Venus failure
        # (without --keep-going) does not stop any default-route step; the host backend before the QEMU that links it
        n = self.names()
        self.assertEqual(n[-5:], self.VENUS)
        for dep in ("vivian-qemu", "stageb-kernel-emu", "stageb-kernel-hmd", "compositor-rootfs", "simulator-guest"):
            self.assertLess(n.index(dep), n.index("venus-host"))

    def test_steps(self):
        by = {s["name"]: s for s in R.BUILD_STEPS}
        for name, variant in (("venus-kernel-emu", "emu"), ("venus-kernel-hmd", "emu-hmd")):
            s = by[name]
            self.assertTrue(s["vm"])
            self.assertEqual(s["cmd"][1:], ["simulator/gpu/venus/kernel-build.py", variant])
            self.assertEqual(s["check"][1:], ["simulator/gpu/venus/kernel-build.py", variant, "--check"])
        h = by["venus-host"]
        self.assertFalse(h.get("vm"))
        self.assertEqual(h["cmd"], ["bash", "simulator/gpu/venus/build-host.sh"])
        self.assertEqual(h["check"], ["bash", "simulator/gpu/venus/build-host.sh", "--check"])
        q = by["venus-qemu"]
        self.assertFalse(q.get("vm"))
        # the check also covers the libvirglrenderer the binary links (VIVIAN-QEMU-VIRGL.txt)
        self.assertEqual(q["check"][1:], ["simulator/gpu/venus/venus-inputs.py", "qemu", "--check"])
        self.assertEqual(q["cmd"][1:3], ["simulator/gpu/venus/venus-inputs.py", "qemu"])
        m = by["venus-guest-mesa"]
        self.assertTrue(m["vm"])
        self.assertEqual(m["check"][1:], ["simulator/gpu/venus/mesa-build.py", "--check"])
        self.assertEqual(m["cmd"][1:], ["simulator/gpu/venus/mesa-build.py"])
        for name in ("venus-host", "venus-guest-mesa"):
            self.assertIs(by[name]["pre"], R._venus_opt_in)
        for name in ("venus-qemu", "venus-kernel-emu", "venus-kernel-hmd"):
            self.assertIs(by[name]["pre"], R._venus)
        root = Path(__file__).resolve().parents[3]          # checkout or build copy: both have simulator/
        for name in self.VENUS:
            script = next(a for a in by[name]["check"] if a.startswith("simulator/"))
            self.assertTrue((root / script).is_file(), script)
        self.assertFalse([s for s in R.BUILD_STEPS
                          if s.get("check") and not s["name"].startswith("venus-") and s["name"] != "macos-app"])

    def test_opt_in(self):
        """venus-host / venus-guest-mesa: never on a machine that did not opt in (PSL_VENUS=1, or a prefix from an
        earlier host build); PSL_VENUS=0 always skips; the others also need the host backend built."""
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R.C, "WORK", Path(d)), \
                mock.patch.object(R.sys, "platform", "darwin"):
            with mock.patch.dict(os.environ, {"PSL_VENUS": ""}):
                self.assertIn("PSL_VENUS=1", R._venus_opt_in())
                self.assertIn("PSL_VENUS=1", R._venus())
            with mock.patch.dict(os.environ, {"PSL_VENUS": "1"}):
                self.assertIsNone(R._venus_opt_in())
                self.assertIn("venus-host", R._venus())               # opted in, host backend not built yet
            (Path(d) / R.VENUS_HOST).parent.mkdir(parents=True)
            (Path(d) / R.VENUS_HOST).write_text("")
            with mock.patch.dict(os.environ, {"PSL_VENUS": ""}):
                self.assertIsNone(R._venus_opt_in())                   # prefix exists: built before, keep it current
                self.assertIsNone(R._venus())
            with mock.patch.dict(os.environ, {"PSL_VENUS": "0"}):
                self.assertIn("PSL_VENUS=0", R._venus_opt_in())
                self.assertIn("PSL_VENUS=0", R._venus())
        with mock.patch.object(R.sys, "platform", "linux"), mock.patch.dict(os.environ, {"PSL_VENUS": "1"}):
            self.assertIn("macOS", R._venus_opt_in())
            self.assertIn("macOS", R._venus())

    def test_lock_mismatch_skips_unless_explicitly_opted_in(self):
        """venus-host's check exits 4 when this machine is not what host.lock records (brew upgrade, new command line
        tools): a host that is only opted in because WORK/gpu/venus/prefix exists records a skip naming the items, so
        the default psl build system stays green; PSL_VENUS=1 builds (and build-host.sh then refuses: a failure)."""
        by = {s["name"]: s for s in R.BUILD_STEPS}
        self.assertIs(by["venus-host"]["check_skip"], R._venus_host_check_skip)
        out = "和 host.lock 不符：Homebrew 的 glib 2.1 是 2.1，host.lock 是 2.0\nvenus-host: 本机和 host.lock 不符（x）"
        with mock.patch.dict(os.environ, {"PSL_VENUS": ""}):
            why = R._venus_host_check_skip(R.VENUS_LOCK_MISMATCH, out)
            self.assertIn("glib", why)
            self.assertIn("PSL_VENUS=1", why)
            self.assertIsNone(R._venus_host_check_skip(1, out))            # an ordinary "rebuild"
        with mock.patch.dict(os.environ, {"PSL_VENUS": "1"}):
            self.assertIsNone(R._venus_host_check_skip(R.VENUS_LOCK_MISMATCH, out))
        step = {"name": "venus-host", "title": "t", "cmd": ["false"],
                "check": ["sh", "-c", "echo '和 host.lock 不符：clang 是 a，host.lock 是 b'; exit 4"],
                "check_skip": R._venus_host_check_skip}
        for env, status, rc in (({"PSL_VENUS": ""}, ["skip", "pass"], 0), ({"PSL_VENUS": "1"}, ["fail", "pass"], 1)):
            with tempfile.TemporaryDirectory() as d, mock.patch.object(R.C, "WORK", Path(d)), \
                    mock.patch.dict(os.environ, env):
                got = R.run_steps("build system", [dict(step), {"name": "x", "title": "t", "cmd": ["true"]}],
                                  args(keep_going=True))
                out_dir = next((Path(d) / "devtools" / "out" / "regress").iterdir())
                rep = json.loads((out_dir / "report.json").read_text())
            self.assertEqual([s["status"] for s in rep["steps"]], status, env)
            self.assertEqual(got, rc, env)
            if status[0] == "skip":
                self.assertIn("clang", rep["steps"][0]["reason"])

    def test_skip_is_reported_not_failed(self):
        steps = [s for s in R.BUILD_STEPS if s["name"] in self.VENUS]
        steps.append({"name": "x", "title": "t", "cmd": ["true"]})
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R.C, "WORK", Path(d)), \
                mock.patch.dict(os.environ, {"PSL_VENUS": ""}), \
                mock.patch.object(R.SharedVM, "_psl", side_effect=AssertionError("no VM for skipped steps")):
            rc = R.run_steps("build system", steps, args())
            out = next((Path(d) / "devtools" / "out" / "regress").iterdir())
            rep = json.loads((out / "report.json").read_text())
        self.assertEqual(rc, 0)
        self.assertEqual([s["status"] for s in rep["steps"]], ["skip"] * 5 + ["pass"])
        self.assertTrue(all(s["reason"] for s in rep["steps"][:5]))


if __name__ == "__main__":
    unittest.main()
