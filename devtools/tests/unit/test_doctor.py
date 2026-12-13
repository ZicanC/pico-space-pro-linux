"""psl/doctor.py：Docker 什么时候是必需的、可选项的 FAIL 降级（M5.8：原生运行方式不要求 Docker）。"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import doctor  # noqa: E402


class DockerRequiredTest(unittest.TestCase):
    def env(self, **kw):
        base = {k: v for k, v in os.environ.items() if k not in ("PSL_EMU_RUNNER", "PSL_BUILD_BACKEND")}
        base.update(kw)
        return mock.patch.dict(os.environ, base, clear=True)

    def test_required_only_when_something_uses_docker(self):
        with self.env(PSL_EMU_RUNNER="native", PSL_BUILD_BACKEND="builder"), \
                mock.patch.object(doctor, "build_backend", return_value="builder"):
            self.assertFalse(doctor.docker_required())
        with self.env(PSL_EMU_RUNNER="docker"), mock.patch.object(doctor, "build_backend", return_value="builder"):
            self.assertTrue(doctor.docker_required())
        with self.env(PSL_EMU_RUNNER="native"), mock.patch.object(doctor, "build_backend", return_value="docker"):
            self.assertTrue(doctor.docker_required())

    def test_soft_report_downgrades_fail(self):
        r = doctor.Report()
        r.fail("a")
        r.soft = True
        r.fail("b")
        r.soft = False
        self.assertEqual([s for s, _, _ in r.items], ["FAIL", "WARN"])
        self.assertTrue(r.failed)

    def test_optional_docker_never_fails_the_report(self):
        # Docker 可选时根本不去问它（M5.9：没启动或卡住都不能让 doctor 挂住或失败）
        r = doctor.Report()
        with mock.patch.object(doctor, "docker_required", return_value=False), \
                mock.patch.object(doctor.C, "have", return_value=True), \
                mock.patch.object(doctor, "_docker", return_value=(None, "超时")) as dk:
            self.assertFalse(doctor.check_docker(r))
        dk.assert_not_called()
        self.assertFalse(r.failed, r.items)
        self.assertEqual([s for s, n, _ in r.items if n == "docker"], ["PASS"])
        r = doctor.Report()
        with mock.patch.object(doctor, "docker_required", return_value=True), \
                mock.patch.object(doctor.C, "have", return_value=True), \
                mock.patch.object(doctor, "_docker", return_value=(None, "超时")):
            self.assertFalse(doctor.check_docker(r))
        self.assertTrue(r.failed)
        self.assertFalse(r.soft)


if __name__ == "__main__":
    unittest.main()
