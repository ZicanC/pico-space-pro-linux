"""psl simtest 的纯函数：检查项、退出码的判定（反向用例只认“被检出”的退出码）、改动版场景、汇总。"""
import json
import unittest
from pathlib import Path

from psl import common as C
from psl import simtest as S


class ChecksTableTest(unittest.TestCase):
    def test_ids_are_unique_and_ordered(self):
        self.assertEqual(len(set(S.CHECK_IDS)), len(S.CHECK_IDS))
        self.assertEqual(S.CHECK_IDS[0], "replay-1")
        self.assertLess(S.CHECK_IDS.index("replay-2"), S.CHECK_IDS.index("compare"))

    def test_there_are_negative_cases(self):
        neg = [c[0] for c in S.CHECKS if c[1] == "negative"]
        self.assertEqual(neg, ["neg-compare", "neg-check", "neg-seal", "neg-noclock"])
        for kind in (c[1] for c in S.CHECKS):
            self.assertIn(kind, ("positive", "negative"))
        for where in (c[2] for c in S.CHECKS):
            self.assertIn(where, ("guest", "host"))

    def test_instance_is_not_shared_with_other_commands(self):
        from psl import selftest
        self.assertNotEqual(S.INSTANCE, selftest.EMU_INSTANCE)
        self.assertNotIn(S.INSTANCE, ("default", "displaytest", selftest.E2E_INSTANCE))
        self.assertNotIn(S.ssh_port(), (2242, selftest.EMU_SSH_PORT, 2262))


class JudgeTest(unittest.TestCase):
    def test_positive_needs_zero(self):
        self.assertEqual(S.judge_rc("positive", 0)[0], "PASS")
        for rc in (1, 2, 124, 255, None):
            self.assertEqual(S.judge_rc("positive", rc)[0], "FAIL", rc)

    def test_negative_needs_exactly_the_mismatch_code(self):
        """psl-sim：1 = 不一致，2 = 用法或文件问题。反向用例只有 1 才算检出——文件缺失不是“检出了差异”。"""
        self.assertEqual(S.judge_rc("negative", 1)[0], "PASS")
        st, why = S.judge_rc("negative", 0)
        self.assertEqual(st, "FAIL")
        self.assertIn("没有被检出", why)
        for rc in (2, 124, 255, None):
            st, why = S.judge_rc("negative", rc)
            self.assertEqual(st, "FAIL", rc)

    def test_replay_needs_the_frame_stepped_summary_line(self):
        ok = ("psl-sim-replay: backend=copro-sim clock=frame render=1\n"
              "psl-room-app: rendering 222x480 per eye (recommended 1776x3840), format 43, Vulkan device \"llvmpipe\"\n"
              "psl-room-app: 80 frames, 5 events, 93.2 s wall (0.9 frames/s), frame-stepped clock, inputs 0123456789ab\n"
              "psl-sim-replay: app rc=0\n")
        st, why = S.judge_replay(0, ok)
        self.assertEqual(st, "PASS")
        self.assertIn("80 帧", why)
        self.assertEqual(S.judge_replay(1, ok)[0], "FAIL")
        self.assertEqual(S.judge_replay(0, "psl-sim-replay: app rc=0\n")[0], "FAIL")     # 没有汇总行
        self.assertEqual(S.judge_replay(0, ok.replace("frame-stepped clock", "realtime clock"))[0], "FAIL")
        self.assertEqual(S.judge_replay(4, ok)[0], "FAIL")                               # seal 失败

    def test_noclock_must_fail_for_the_right_reason(self):
        msg = "psl-room-app: cannot connect to the frame clock socket /run/user/1000/pico_swan_simclock\npsl-sim-replay: app rc=1\n"
        self.assertEqual(S.judge_noclock(1, msg)[0], "PASS")
        self.assertEqual(S.judge_noclock(0, msg)[0], "FAIL")                             # 应用居然跑完了
        self.assertEqual(S.judge_noclock(1, "psl-room-app: no OpenXR loader\n")[0], "FAIL")   # 以 1 退出，但原因不对
        self.assertEqual(S.judge_noclock(3, msg)[0], "FAIL")                             # 环境没起来，不算
        self.assertEqual(S.judge_noclock(124, msg)[0], "FAIL")

    def test_stale_packages(self):
        """rootfs 里预装的旧运行时不会被 `pacman -S --needed` 换掉：simtest 要认得出来。"""
        have = S.parse_pacman_q("monado-pico 25.1.0-4\npsl-copro-sim 0.1.0.r1-1\nkernel 6.12.58\nwarning: x y z\n")
        self.assertEqual(have, {"monado-pico": "25.1.0-4", "psl-copro-sim": "0.1.0.r1-1", "kernel": "6.12.58"})
        want = {"monado-pico": "25.1.0.r20261212.151557-1", "psl-copro-sim": "0.1.0.r1-1", "psl-emu-vivian": "0.1.0-5"}
        self.assertEqual(S.stale_packages(want, have), [("monado-pico", "25.1.0-4", "25.1.0.r20261212.151557-1")])
        self.assertEqual(S.stale_packages(want, {"monado-pico": want["monado-pico"]}), [])
        self.assertIn("monado-pico", S.LOCAL_RUNTIME_PACKAGES)

    def test_summarize(self):
        r = lambda i, s: {"id": i, "status": s}
        self.assertEqual(S.summarize([r("a", "PASS"), r("b", "PASS")]), ("PASS", None))
        self.assertEqual(S.summarize([r("a", "PASS"), r("b", "SKIP")]), ("PASS", None))
        self.assertEqual(S.summarize([r("a", "PASS"), r("b", "FAIL"), r("c", "FAIL")]), ("FAIL", "b"))
        self.assertEqual(S.summarize([r("a", "PASS"), r("b", "NOT_RUN")]), ("FAIL", "b"))   # 没执行的不算通过
        self.assertEqual(S.summarize([r("a", "SKIP")]), ("SKIP", None))
        self.assertEqual(S.summarize([]), ("SKIP", None))


class ScenarioTest(unittest.TestCase):
    BASE = {"name": "quick", "steps": [{"do": "wait", "dur": 0.05},
                                       {"do": "grab", "object": "cup", "dur": 0.35},
                                       {"do": "parallel", "steps": [[{"do": "carry", "dur": 0.25}], [{"do": "turn", "dur": 0.25}]]}]}

    def test_changed_scenario_lengthens_the_grab(self):
        base = json.loads(json.dumps(self.BASE))
        ch = S.changed_scenario(base)
        self.assertEqual(base, self.BASE, "原场景不能被改")
        self.assertEqual(ch["name"], "quick-changed")
        self.assertAlmostEqual(ch["steps"][1]["dur"], 0.45)
        self.assertEqual(ch["steps"][0], self.BASE["steps"][0])
        self.assertEqual(ch["steps"][2], self.BASE["steps"][2])

    def test_changed_scenario_without_a_grab(self):
        ch = S.changed_scenario({"name": "n", "steps": [{"do": "parallel", "steps": [[{"do": "turn", "dur": 0.2}]]}]})
        self.assertAlmostEqual(ch["steps"][0]["steps"][0][0]["dur"], 0.3)
        with self.assertRaises(ValueError):
            S.changed_scenario({"name": "n", "steps": [{"do": "look"}]})

    @unittest.skipUnless((S.SIM_DIR / "scenarios").is_dir(), "这份检出旁边没有 simulator")
    def test_shipped_scenarios_can_be_changed(self):
        for p in sorted((S.SIM_DIR / "scenarios").glob("*.json")):
            sc = json.loads(p.read_text(encoding="utf-8"))
            self.assertNotEqual(S.changed_scenario(sc), sc, p.name)
        self.assertEqual(S.resolve_scenario(S.DEFAULT_SCENARIO).name, S.DEFAULT_SCENARIO + ".json")
        with self.assertRaises(C.PslError):
            S.resolve_scenario("no-such-scenario")


class CliTest(unittest.TestCase):
    def test_registered(self):
        from psl import cli
        self.assertIn("simtest", cli.MODULES)
        args = cli.build_parser().parse_args(["simtest", "--list"])
        self.assertTrue(args.list)
        self.assertEqual(args.backend, "copro-sim")

    def test_replay_helper_and_command_agree_on_options(self):
        """psl simtest 传给客体助手的选项，助手脚本都认。"""
        helper = C.DEVTOOLS / "local" / "pkgs" / "psl-simulator" / "psl-sim-replay"
        if not helper.is_file():
            self.skipTest("没有 local/")
        text = helper.read_text(encoding="utf-8")
        for opt in ("--render", "--eye-size", "--shot-every", "--timeout", "--no-clock", "--backend"):
            self.assertIn("    %s)" % opt, text, opt)
        self.assertIn('say "app rc=$rc"', text)          # REPLAY_RC_RE 认的那一行
        self.assertRegex("psl-sim-replay: app rc=1\n", S.REPLAY_RC_RE)


if __name__ == "__main__":
    unittest.main()
