"""selftest 的判据（纯函数）：位姿解析、运行结果判定、devkit status 解析。"""
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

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


class StepTableTest(unittest.TestCase):
    def test_names_unique_and_complete(self):
        names = [s[0] for s in S.STEPS]
        self.assertEqual(len(names), len(set(names)))
        for must in ("sdk", "build", "emu", "devkit", "run", "logs", "gdb", "safety"):
            self.assertIn(must, names)


if __name__ == "__main__":
    unittest.main()
