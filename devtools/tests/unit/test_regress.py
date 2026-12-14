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


class VenusSteps(unittest.TestCase):
    """--gpu venus build steps (M5.10): placed after what they depend on, incremental, opt-in per host."""

    def names(self):
        return [s["name"] for s in R.BUILD_STEPS]

    def test_order(self):
        # last: after everything they read (stage B QEMU sources, build records, exports), and a Venus failure
        # (without --keep-going) does not stop any default-route step
        n = self.names()
        self.assertEqual(n[-3:], ["venus-qemu", "venus-kernel-emu", "venus-kernel-hmd"])
        for dep in ("vivian-qemu", "stageb-kernel-emu", "stageb-kernel-hmd"):
            self.assertLess(n.index(dep), n.index("venus-qemu"))

    def test_steps(self):
        by = {s["name"]: s for s in R.BUILD_STEPS}
        for name, variant in (("venus-kernel-emu", "emu"), ("venus-kernel-hmd", "emu-hmd")):
            s = by[name]
            self.assertTrue(s["vm"])
            self.assertEqual(s["cmd"][1:], ["simulator/gpu/venus/kernel-build.py", variant])
            self.assertEqual(s["check"][1:], ["simulator/gpu/venus/kernel-build.py", variant, "--check"])
        q = by["venus-qemu"]
        self.assertFalse(q.get("vm"))
        self.assertEqual(q["check"][1:], ["simulator/gpu/venus/build-vivian-qemu.py", "--check"])
        for name in ("venus-qemu", "venus-kernel-emu", "venus-kernel-hmd"):
            self.assertIs(by[name]["pre"], R._venus)
        self.assertFalse([s for s in R.BUILD_STEPS if s.get("check") and not s["name"].startswith("venus-")])

    def test_skipped_without_venus_host_stack(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R.C, "WORK", Path(d)), \
                mock.patch.object(R.sys, "platform", "darwin"):
            self.assertIn("build-host.sh", R._venus())
            (Path(d) / R.VENUS_HOST).parent.mkdir(parents=True)
            (Path(d) / R.VENUS_HOST).write_text("")
            self.assertIsNone(R._venus())
        with mock.patch.object(R.sys, "platform", "linux"):
            self.assertIn("macOS", R._venus())

    def test_skip_is_reported_not_failed(self):
        steps = [s for s in R.BUILD_STEPS if s["name"] in ("venus-qemu", "venus-kernel-emu")]
        steps.append({"name": "x", "title": "t", "cmd": ["true"]})
        with tempfile.TemporaryDirectory() as d, mock.patch.object(R.C, "WORK", Path(d)), \
                mock.patch.object(R.SharedVM, "_psl", side_effect=AssertionError("no VM for skipped steps")):
            rc = R.run_steps("build system", steps, args())
            out = next((Path(d) / "devtools" / "out" / "regress").iterdir())
            rep = json.loads((out / "report.json").read_text())
        self.assertEqual(rc, 0)
        self.assertEqual([s["status"] for s in rep["steps"]], ["skip", "skip", "pass"])
        self.assertTrue(all(s["reason"] for s in rep["steps"][:2]))


if __name__ == "__main__":
    unittest.main()
