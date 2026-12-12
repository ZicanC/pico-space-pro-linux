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


if __name__ == "__main__":
    unittest.main()
