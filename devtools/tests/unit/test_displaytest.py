"""displaytest：显示链路用例的判定（一次采集 → 检查点）、反向用例的裁决（注入的故障必须在预期的检查点被检出）、
没有现场取帧或缺依赖时的状态（不许假通过）、证据记录（里程碑帧、两种分眼假设）、离线回放。不需要 docker 或虚拟机；
现场取帧用假的适配器。"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import common as C  # noqa: E402
from psl import displaytest as D  # noqa: E402
from psl import evidence as E  # noqa: E402


def status(stages):
    return {s["id"]: s["status"] for s in stages}


class JudgeTest(unittest.TestCase):
    def test_clean_chain_passes_every_stage(self):
        st = D.judge(D.synthetic_capture())
        self.assertEqual(set(status(st).values()), {"PASS"})
        self.assertEqual([s["id"] for s in st], D.MODEL_STAGE_IDS)
        self.assertEqual(D.verdict(st, None)[0], "PASS")

    def test_each_fault_is_caught_at_its_stage(self):
        for name, _, fault, expect in D.CASES:
            st = D.judge(D.synthetic_capture(fault))
            ff = E.first_failure(st)
            self.assertEqual(ff["id"] if ff else None, expect, name)
            self.assertEqual(D.verdict(st, expect)[0], "PASS", name)

    def test_disconnected_model_keeps_ap_side_green_and_fails_in_transport(self):
        st = D.judge(D.synthetic_capture("disconnect"))
        s = status(st)
        self.assertEqual(s["ap-frames"], "PASS")                 # AP 侧的检查看不出模型断开了
        self.assertEqual(s["model-frames"], "FAIL")
        self.assertEqual(E.first_failure(st)["segment"], "transport")
        # 空集合不许蒙混过关：没有帧可比的检查点也是失败
        self.assertEqual((s["model-continuity"], s["panel-left"], s["panel-right"], s["panel-fresh"],
                          s["panel-continuity"], s["panel-pairing"]), ("FAIL",) * 6)
        self.assertEqual(s["rpc-display-on"], "PASS")            # 开屏请求照样有回复

    def test_swapped_eyes_fail_in_image_segment(self):
        st = D.judge(D.synthetic_capture("swap"))
        self.assertEqual(status(st)["model-frames"], "PASS")
        self.assertEqual(E.first_failure(st)["segment"], "image")

    def test_stale_replay(self):
        st = D.judge(D.synthetic_capture("replay"))
        s = status(st)
        self.assertEqual((s["panel-left"], s["panel-right"], s["panel-fresh"]), ("PASS", "PASS", "FAIL"))
        self.assertIn("105 之后没有前进", next(x for x in st if x["id"] == "panel-fresh")["actual"])
        cap = D.synthetic_capture()                              # 模型输入一侧的重放：同一帧反复到达
        cap["model"] = [dict(cap["model"][0], t_ns=f["t_ns"]) for f in cap["model"]]
        self.assertIn("同一帧在重放", next(x for x in D.judge(cap) if x["id"] == "model-frames")["actual"])

    def test_dropped_frame_names_the_missing_number(self):
        st = D.judge(D.synthetic_capture("drop", frames=12, first=100))
        s = status(st)
        self.assertEqual((s["panel-fresh"], s["panel-continuity"], s["panel-pairing"]), ("PASS", "FAIL", "PASS"))
        self.assertIn("106", next(x for x in st if x["id"] == "panel-continuity")["actual"])
        cap = D.synthetic_capture(frames=12, first=100)          # 模型输入一侧丢帧
        del cap["model"][6]
        self.assertIn("106", next(x for x in D.judge(cap) if x["id"] == "model-continuity")["actual"])

    def test_eye_split_hypotheses(self):
        st = D.judge(D.synthetic_capture(eye_split="same"))
        self.assertEqual(set(status(st).values()), {"PASS"})
        cap = D.synthetic_capture(eye_split="same")
        cap["mode"]["eye_split"] = "lr"                          # 两眼同图的输出按"左右各半"判：对不上
        self.assertEqual(E.first_failure(D.judge(cap))["id"], "panel-left")
        cap = D.synthetic_capture()
        cap["mode"].update(eye_split="same", panel_size=[3552, 3840])
        self.assertEqual(E.first_failure(D.judge(cap))["id"], "panel-left")
        # 两眼同图时两块面板的内容本来就一样：对调检不出来（这是这个假设自身的性质，不是判定的缺陷）
        self.assertIsNone(E.first_failure(D.judge(D.synthetic_capture("swap", eye_split="same"))))
        cap["mode"]["eye_split"] = "tb"
        self.assertTrue(D.validate_capture(cap))

    def test_pixels_decide_not_the_models_own_labels(self):
        cap = D.synthetic_capture()
        cap["left"][2]["eye_band"] = "R"                         # 面板标记带里写的眼别不是这块面板的
        self.assertEqual(status(D.judge(cap))["panel-left"], "FAIL")
        cap = D.synthetic_capture()
        cap["right"][2]["region"] = None                         # 像素不等于输入帧的任何一个区域
        self.assertEqual(status(D.judge(cap))["panel-right"], "FAIL")
        cap = D.synthetic_capture()
        cap["model"][4]["reported_seq"] += 1                     # 模型报的帧号与落盘图里的不一致
        self.assertIn("模型报的", next(x for x in D.judge(cap) if x["id"] == "model-frames")["actual"])
        cap = D.synthetic_capture()
        cap["model"][4]["digest"] = "f" * 64                     # 模型收到的像素不是 AP 输出的那一帧
        self.assertIn("摘要不等", next(x for x in D.judge(cap) if x["id"] == "model-frames")["actual"])
        cap = D.synthetic_capture()
        cap["rpc"][0]["args"]["res"] = "-2"                      # 开屏请求被拒绝
        self.assertEqual(status(D.judge(cap))["rpc-display-on"], "FAIL")

    def test_order_from_the_model_record_beats_timestamps(self):
        cap = D.synthetic_capture()
        for i, f in enumerate(cap["model"]):
            f["order"] = 100 + i
        cap["rpc"] = [{"order": 50, "name": "display_on", "args": {}}]
        self.assertEqual(status(D.judge(cap))["rpc-display-on"], "PASS")
        cap["rpc"][0]["order"] = 105                             # 开屏晚于第一帧
        self.assertEqual(status(D.judge(cap))["rpc-display-on"], "FAIL")
        cap["rpc"] = [{"order": 50, "name": "display_on", "args": {}}, {"order": 103, "name": "display_off", "args": {}}]
        self.assertEqual(status(D.judge(cap))["rpc-display-on"], "FAIL")

    def test_frame_number_must_come_from_pixels(self):
        cap = D.synthetic_capture()
        for f in cap["model"]:
            f["seq"] = None                                      # 只有独立通道的帧号
        self.assertEqual(status(D.judge(cap))["model-frames"], "FAIL")
        cap = D.synthetic_capture()
        cap["ap"][3]["aux_seq"] += 1                              # 两个来源不一致
        st = D.judge(cap)
        self.assertEqual(status(st)["ap-frames"], "FAIL")
        self.assertIn("不一致", next(s for s in st if s["id"] == "ap-frames")["actual"])

    def test_other_defects(self):
        cap = D.synthetic_capture()
        cap["model"].append(dict(cap["model"][-1], seq=999, reported_seq=999))  # AP 没有提交过的帧
        self.assertEqual(status(D.judge(cap))["model-frames"], "FAIL")
        cap = D.synthetic_capture()
        cap["left"][0]["size"] = [3552, 3840]                    # 没有分眼
        self.assertEqual(status(D.judge(cap))["panel-left"], "FAIL")
        cap = D.synthetic_capture()
        cap["right"].pop()                                       # 右眼少一帧
        s = status(D.judge(cap))
        self.assertEqual((s["panel-right"], s["panel-continuity"], s["panel-pairing"]), ("PASS", "FAIL", "FAIL"))
        cap = D.synthetic_capture()
        cap["rpc"] = []
        self.assertEqual(status(D.judge(cap))["rpc-display-on"], "FAIL")
        cap = D.synthetic_capture()
        cap["rpc"].append({"t_ns": cap["model"][2]["t_ns"], "name": "display_off", "args": {}})
        self.assertEqual(status(D.judge(cap))["rpc-display-on"], "FAIL")       # 关屏后还报新帧
        cap = D.synthetic_capture(frames=3)
        self.assertEqual(status(D.judge(cap))["ap-frames"], "FAIL")           # 帧太少
        cap = D.synthetic_capture()
        cap["ap"][1]["seq"] = cap["ap"][0]["seq"]
        self.assertEqual(status(D.judge(cap))["ap-frames"], "FAIL")           # 帧号不前进

    def test_validate_capture(self):
        self.assertEqual(D.validate_capture(D.synthetic_capture()), [])
        self.assertTrue(D.validate_capture({"schema": "x"}))
        cap = D.synthetic_capture()
        del cap["left"]
        cap["mode"]["size"] = [0, 1]
        self.assertEqual(len(D.validate_capture(cap)), 2)


class VerdictTest(unittest.TestCase):
    def test_undetected_fault_is_a_failure(self):
        st = D.judge(D.synthetic_capture())                       # 故障没有真的注入
        v, why = D.verdict(st, "model-frames")
        self.assertEqual(v, "FAIL")
        self.assertIn("没有被检出", why)

    def test_failure_elsewhere_is_a_failure(self):
        st = D.judge(D.synthetic_capture("swap"))
        self.assertEqual(D.verdict(st, "model-frames")[0], "FAIL")
        self.assertEqual(D.verdict(st, None)[0], "FAIL")


class PendingTest(unittest.TestCase):
    """没有现场取帧（PENDING）、缺本地依赖（SKIP）、采集没做成（FAIL）：哪一种都不是 PASS。"""

    def test_live_adapter_is_wired(self):
        self.assertIs(D.LIVE, D.make_live)
        from psl import displaylive
        self.assertIsInstance(D.make_live("window"), displaylive.EmuAdapter)

    def test_cases_report_pending_without_an_adapter(self):
        for name in D.CASE_NAMES:
            r = D.run_case(name, None)
            self.assertEqual(r["status"], "PENDING", name)
            self.assertEqual({s["status"] for s in r["stages"]}, {"PENDING"})
        rs = [D.run_case(n, None) for n in D.CASE_NAMES]
        self.assertEqual(D.exit_code(rs), D.EXIT_PENDING)
        self.assertNotEqual(D.EXIT_PENDING, 0)

    def test_capture_failure_is_a_failure_not_a_skip(self):
        live = mock.Mock()
        live.prereqs.return_value = []
        live.capture.side_effect = C.PslError("采集没有做成：虚拟设备没起来")
        for name in ("chain", "model-disconnected"):             # 反向用例也不能因为"反正要失败"而通过
            r = D.run_case(name, live)
            self.assertEqual(r["status"], "FAIL", name)
            self.assertEqual({s["status"] for s in r["stages"]}, {"NOT_RUN"})
            self.assertIn("没起来", r["detail"])

    def test_exit_codes(self):
        mk = lambda *st: [{"status": s} for s in st]  # noqa: E731
        self.assertEqual(D.exit_code(mk("PASS", "PASS")), 0)
        self.assertEqual(D.exit_code(mk("PASS", "PENDING")), 4)
        self.assertEqual(D.exit_code(mk("PASS", "SKIP")), 4)
        self.assertEqual(D.exit_code(mk("PENDING", "FAIL")), 1)
        self.assertEqual(D.exit_code([]), 4)

    def test_missing_prereqs_are_skip(self):
        live = mock.Mock()
        live.prereqs.return_value = ["没有 emu-hmd 内核"]
        r = D.run_case("chain", live)
        self.assertEqual(r["status"], "SKIP")
        live.capture.assert_not_called()

    def test_live_adapter_drives_the_cases(self):
        live = mock.Mock()
        live.prereqs.return_value = []
        live.capture.side_effect = lambda case, fault: D.synthetic_capture(fault)
        self.assertEqual([D.run_case(n, live)["status"] for n in D.CASE_NAMES], ["PASS"] * len(D.CASES))
        # 适配器没有真的把模型断开（故障注入是空操作）：反向用例必须失败
        live.capture.side_effect = lambda case, fault: D.synthetic_capture(None)
        self.assertEqual([D.run_case(n, live)["status"] for n in D.CASE_NAMES], ["PASS"] + ["FAIL"] * 4)

    def test_case_table(self):
        self.assertEqual(D.CASE_NAMES[0], "chain")
        self.assertIn("model-disconnected", D.CASE_NAMES)
        for name, _, fault, expect in D.CASES:
            self.assertEqual(fault is None, expect is None, name)
            if expect:
                self.assertIn(expect, D.MODEL_STAGE_IDS)


class CommandTest(unittest.TestCase):
    def run_cmd(self, d, **kw):
        args = SimpleNamespace(list=False, case=None, replay=None, fault=None, path="window", keep=False,
                               no_hypotheses=False)
        args.__dict__.update(kw)
        out = io.StringIO()
        with mock.patch.object(E, "ROOT", Path(d) / "evidence"), \
                mock.patch.object(E, "collect_versions", lambda be, **k: {"devtools": {}, "kernel": None,
                                                                         "model": None, "drivers": None,
                                                                         "images": {}}), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = D.cmd_displaytest(args)
        ids = E.list_runs(Path(d) / "evidence")
        rec = E.load(ids[-1], Path(d) / "evidence") if ids else None
        return rc, out.getvalue(), rec

    def test_run_without_live_capture_is_pending_and_recorded(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", None):
            rc, out, rec = self.run_cmd(d)
            self.assertEqual(rc, 4)
            self.assertNotIn("PASS  ", out.split("结果：")[0])
            self.assertEqual((rec["kind"], rec["result"], rec["complete"]), ("display", "NONE", False))
            self.assertEqual(rec["counts"]["pass"], 0)
            self.assertEqual(rec["counts"]["pending"], len(D.CASES) + len(D.MODEL_STAGE_IDS))
            self.assertEqual(E.validate(rec), [])
            self.assertEqual(rec["repro"], ["tools/workspace.py psl displaytest"])

    def test_live_run_records_milestone_hypotheses_and_differences(self):
        class Fake:
            def __init__(self, path, **kw):
                self.kw = kw
                self.extra = {"path": path, "backend": "vivian-qemu-frames", "guest_packages": {"monado-pico": "9"},
                              "kept": ["chain-f000102-ap.ppm.gz", "chain-f000102-in.ppm.gz", "chain-f000102-eyeL.ppm.gz",
                                       "chain-f000102-eyeR.ppm.gz", "same-f000130-eyeL.ppm.gz"],
                              "same_capture": D.synthetic_capture(eye_split="same"), "timing": {"main_seconds": 1}}

            def prereqs(self):
                return []

            def prepare(self, cases):
                self.cases = list(cases)

            def capture(self, case, fault):
                cap = D.synthetic_capture(fault)
                cap["source"] = {"window": [100, 111], "kept_frame": 102, "hook": fault, "rpc_all": cap["rpc"]}
                return cap

        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", Fake):
            rc, out, rec = self.run_cmd(d, path="lease")
            self.assertEqual(rc, 0)
            self.assertEqual((rec["result"], rec["complete"], rec["conclusion"]["level"]), ("PASS", True, "synthetic"))
            self.assertEqual(rec["repro"], ["tools/workspace.py psl displaytest --path lease"])
            self.assertEqual(rec["versions"]["guest_packages"], {"monado-pico": "9"})
            disp = rec["display"]
            self.assertEqual([c["first_failure"] for c in disp["cases"]],
                             [None, "model-frames", "panel-fresh", "panel-continuity", "panel-left"])
            ms = disp["milestone"]
            self.assertEqual((ms["reached"], ms["frame"], ms["ap_equals_model_input"]), (True, 102, True))
            self.assertEqual(len(ms["files"]), 4)
            self.assertEqual(ms["left"]["content"], "L")
            self.assertTrue(ms["rpc"])
            hyp = {h["eye_split"]: h for h in disp["hypotheses"]}
            self.assertEqual((hyp["lr"]["status"], hyp["same"]["status"]), ("PASS", "PASS"))
            self.assertEqual(hyp["same"]["left"]["content"], ["LR"])
            self.assertEqual(hyp["same"]["files"], ["same-f000130-eyeL.ppm.gz"])
            for h in hyp.values():
                self.assertIn("不作结论", h["conclusion"])            # 两种假设都记录，哪种对不下结论
            self.assertTrue(any("DSC" in x for x in disp["differences_from_vendor"]))
            self.assertTrue(any("返回码" in x for x in disp["differences_from_vendor"]))
            self.assertIn("里程碑", out)
            art = Path(d) / "evidence" / rec["run_id"]
            self.assertEqual(sorted(p.name for p in art.glob("capture-*.json")),
                             sorted(["capture-%s.json" % n for n in D.CASE_NAMES] + ["capture-hypothesis-same.json"]))
            # 采到的故障没有真的注入：反向用例失败，记录的结果是 FAIL
            Fake.capture = lambda self, case, fault: D.synthetic_capture(None)
            rc, out, rec = self.run_cmd(d, case=["chain", "eyes-swapped"])
            self.assertEqual((rc, rec["result"]), (1, "FAIL"))
            self.assertIsNone(rec["failed_stage"])                    # 检查点（取自正向用例）都通过：坏的是反向用例
            self.assertFalse(rec["display"]["milestone"]["reached"])  # 没有留文件的那一帧

    def test_missing_dependencies_skip_every_case(self):
        class Fake:
            extra = {}

            def __init__(self, path, **kw):
                pass

            def prereqs(self):
                return ["没有 QEMU 镜像"]

            def prepare(self, cases):
                pass

        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", Fake):
            rc, out, rec = self.run_cmd(d)
            self.assertEqual(rc, 4)
            self.assertEqual((rec["result"], rec["counts"]["skip"]), ("NONE", len(D.CASES) + len(D.MODEL_STAGE_IDS)))

    def test_replay(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "cap.json"
            f.write_text(json.dumps(D.synthetic_capture("disconnect")))
            rc, out, rec = self.run_cmd(d, case=["model-disconnected"], replay=str(f))
            self.assertEqual(rc, 0)                              # 反向用例：故障按预期被检出
            self.assertEqual(rec["steps"][0]["status"], "PASS")
            self.assertIn("replay:cap.json", rec["inputs"]["digests"])
            self.assertIn("离线回放", rec["mode"]["capture"])
            # 同一份采集结果当作正向用例：失败，坏在通信段
            rc, out, rec = self.run_cmd(d, case=["chain"], replay=str(f))
            self.assertEqual(rc, 1)
            self.assertEqual((rec["failed_stage"], rec["failed_segment"]), ("model-frames", "transport"))
            self.assertIn("通信", out)
            with self.assertRaises(C.PslError):                  # 回放要指明用例
                self.run_cmd(d, replay=str(f))
            f.write_text("{}")
            with self.assertRaises(C.PslError):
                self.run_cmd(d, case=["chain"], replay=str(f))

    def test_unknown_case(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(C.PslError):
                self.run_cmd(d, case=["nope"])


if __name__ == "__main__":
    unittest.main()
