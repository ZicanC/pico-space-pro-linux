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


def sampled(cap, keep=(1, 5, 9), by="model", logged=True):
    """采样模式的采集（displaylive.segment_model）：AP 侧只截到 keep 那几帧（按段内序号），其余只在运行时日志里
    （logged=False 时连日志也没有）；段 = 原来 AP 的全部帧号。"""
    seqs = [f["seq"] for f in cap["ap"]]
    ap = []
    for i, f in enumerate(cap["ap"]):
        if i in keep:
            ap.append(dict(f))
        elif logged:
            ap.append({"seq": None, "aux_seq": f["aux_seq"], "eye": None, "size": None, "t_ns": None,
                       "note": "截屏采样没有拍到这一帧（运行时日志里有）"})
    cap = dict(cap, ap=ap)
    cap["source"] = {"window": [seqs[0], seqs[-1]], "segment": {"by": by, "lo": seqs[0], "hi": seqs[-1]}}
    return cap


class SampledJudgeTest(unittest.TestCase):
    """段按模型帧号定、AP 侧只截屏采样（GPU 速度）的判据；没有 source.segment 的采集照原来的判据。"""

    def test_default_path_judgement_is_unchanged(self):
        st = {s["id"]: s for s in D.judge(D.synthetic_capture())}
        self.assertEqual((st["ap-frames"]["status"], st["ap-frames"]["actual"]), ("PASS", "12 帧，帧号 100–111"))
        self.assertEqual(st["model-continuity"]["actual"], "帧号 100–111 之间一个不缺")
        self.assertIn("至少 8 个不同的帧号", st["ap-frames"]["expected"])
        # 没有段的来历时，AP 侧没截到的帧照旧判失败（截屏必须拍到每一帧），模型收到的帧也照旧只对截屏比
        cap = sampled(D.synthetic_capture())
        del cap["source"]["segment"]
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertEqual(st["ap-frames"]["status"], "FAIL")
        self.assertIn("从像素里解不出帧号", st["ap-frames"]["actual"])
        self.assertIn("模型收到了 AP 没有提交过的帧号", st["model-frames"]["actual"])

    def test_every_frame_segment_keeps_the_old_strict_criteria(self):
        # 默认路径（--gpu none）：段按模型帧号定，但来历写明每一帧都截得到，判据和原来一样严
        cap = sampled(D.synthetic_capture())
        cap["source"]["segment"]["ap_every_frame"] = True
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertEqual(st["ap-frames"]["status"], "FAIL")
        self.assertIn("从像素里解不出帧号", st["ap-frames"]["actual"])
        self.assertIn("至少 8 个不同的帧号", st["ap-frames"]["expected"])
        # 运行时日志里有、模型没收到的帧：采样模式下只列出，这里照旧判失败
        cap = D.synthetic_capture()
        cap["source"] = {"window": [100, 111], "segment": {"by": "model", "lo": 100, "hi": 111, "ap_every_frame": True}}
        cap["model"] = [f for f in cap["model"] if f["seq"] != 103]
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertEqual(st["model-continuity"]["status"], "FAIL")
        self.assertIn("模型缺了 AP 提交过的帧号：103", st["model-continuity"]["actual"])
        cap = D.synthetic_capture()
        cap["source"] = {"window": [100, 111], "segment": {"by": "model", "lo": 100, "hi": 111, "ap_every_frame": True}}
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertIsNone(E.first_failure(list(st.values())))

    def test_sampled_chain_passes_and_says_where_completeness_comes_from(self):
        st = {s["id"]: s for s in D.judge(sampled(D.synthetic_capture()))}
        self.assertIsNone(E.first_failure(list(st.values())))
        self.assertIn("截屏采到 3 帧 / 段内 12 帧", st["ap-frames"]["actual"])
        self.assertIn("段内完整性的独立证据只有截屏采到的帧", st["model-continuity"]["actual"])
        self.assertIn("同源", st["model-continuity"]["actual"])
        self.assertEqual(st["ap-frames"]["title"], "AP 侧采样到的帧（独立观察）")

    def test_too_few_samples_fail(self):
        st = {s["id"]: s for s in D.judge(sampled(D.synthetic_capture(), keep=(1, 5)))}
        self.assertEqual(st["ap-frames"]["status"], "FAIL")
        self.assertIn("截屏只采到 2 个不同的帧号", st["ap-frames"]["actual"])

    def test_sampled_pixels_must_match_what_the_model_got(self):
        cap = sampled(D.synthetic_capture())
        cap["ap"][5]["digest"] = "ab" * 32                 # 段内第 6 帧（截到的那一帧）
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertEqual(st["ap-frames"]["status"], "FAIL")
        self.assertIn("截屏的像素与模型收到的不同", st["ap-frames"]["actual"])

    def test_model_frames_not_submitted_fail(self):
        cap = sampled(D.synthetic_capture(), logged=False)  # 运行时日志也没有：截屏外的帧号都不算 AP 提交过
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertEqual(st["model-frames"]["status"], "FAIL")
        self.assertIn("截屏没采到、运行时日志里也没有", st["model-frames"]["actual"])

    def test_segment_gaps_are_listed_and_unreceived_samples_fail(self):
        # 运行时日志里有、截屏没截到、模型也没收到：GPU 速度下合成器用后一帧盖掉的帧，和链路丢帧分不开，只列出
        cap = sampled(D.synthetic_capture())
        cap["model"] = [f for f in cap["model"] if f["seq"] != 103]
        for side in ("left", "right"):
            cap[side] = [f for f in cap[side] if f["seq"] != 103]
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertEqual(st["model-continuity"]["status"], "PASS")
        self.assertIn("运行时日志里有、模型没收到 1 个（103，扫描输出上也没截到）", st["model-continuity"]["actual"])
        self.assertIn("分不开", st["model-continuity"]["actual"])
        # 截屏截到的那一帧（扫描输出上确实有）模型没收到：失败
        cap = sampled(D.synthetic_capture())
        cap["model"] = [f for f in cap["model"] if f["seq"] != 105]
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertEqual(st["model-continuity"]["status"], "FAIL")
        self.assertIn("截屏采到的帧号模型没收到（扫描输出上确实有）：105", st["model-continuity"]["actual"])

    def test_negative_cases_are_still_caught_with_three_samples(self):
        for fault, want in (("replay", "panel-fresh"), ("drop", "panel-continuity"), ("swap", "panel-left")):
            st = D.judge(sampled(D.synthetic_capture(fault)))
            self.assertEqual((E.first_failure(st) or {}).get("id"), want, fault)
        st = D.judge(sampled(D.synthetic_capture("disconnect"), by="ap"))   # 模型不收帧：段按截屏定
        self.assertEqual((E.first_failure(st) or {}).get("id"), "model-frames")

    def test_dpu_sampled_chain_passes(self):
        cap = D.synthetic_dpu_capture()
        st = D.judge(sampled(cap, keep=(1, 4, 7)))
        self.assertIsNone(E.first_failure(st), [(s["id"], s["actual"]) for s in st if s["status"] != "PASS"])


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
        live.capture.side_effect = C.PslError("读不了 %s/x/cam.ppm" % Path.home())       # 家目录不进证据记录
        self.assertEqual(D.run_case("chain", live)["detail"], "读不了 ~/x/cam.ppm")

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
            with self.assertRaises(C.PslError):                  # DPU 的用例不在 bypass 的表里
                self.run_cmd(d, case=["meta-bad-crc"])


class DpuJudgeTest(unittest.TestCase):
    """DPU 链路模式（DFS 实验格式）：多出来的四个检查点，八个用例。bypass 的表和判据不许跟着变。"""

    def stage(self, st, sid):
        return next(s for s in st if s["id"] == sid)

    def test_bypass_tables_are_untouched(self):
        self.assertEqual(D.CASE_NAMES, ["chain", "model-disconnected", "stale-replay", "frame-dropped", "eyes-swapped"])
        self.assertEqual(D.MODEL_STAGE_IDS, ["ap-frames", "rpc-display-on", "model-frames", "model-continuity", "panel-left",
                                             "panel-right", "panel-fresh", "panel-continuity", "panel-pairing"])
        self.assertEqual([s["id"] for s in D.model_stages()], D.MODEL_STAGE_IDS)
        self.assertEqual(D.cases_for("bypass"), D.CASES)
        self.assertEqual([s["id"] for s in D.judge(D.synthetic_capture())], D.MODEL_STAGE_IDS)

    def test_case_and_stage_tables(self):
        self.assertEqual(D.cases_for("dpu"), D.DPU_CASES)
        self.assertEqual([c[0] for c in D.DPU_CASES],
                         ["chain", "stale-replay", "eyes-swapped", "meta-bad-crc", "meta-no-end-mark", "meta-bounds",
                          "meta-last-size", "zones-wrong"])
        self.assertEqual(D.DPU_STAGE_IDS, ["ap-frames", "rpc-display-on", "model-frames", "model-continuity", "dfs-meta",
                                           "panel-left", "panel-right", "panel-fresh", "panel-continuity", "panel-pairing",
                                           "error-centre", "error-boundary", "error-periphery"])
        seg = {s["id"]: s["segment"] for s in D.model_stages(link="dpu")}
        self.assertEqual((seg["dfs-meta"], seg["error-centre"], seg["error-periphery"]), ("transport", "image", "image"))
        for name, _, fault, expect in D.DPU_CASES:
            self.assertEqual(fault is None, expect is None, name)
            if expect:
                self.assertIn(expect, D.DPU_STAGE_IDS)
        # 错眼、错分区、错帧号、四种损坏的元数据都在表里；超出 16 位的值检不出来，不在表里
        expect = {c[0]: c[3] for c in D.DPU_CASES}
        self.assertEqual((expect["eyes-swapped"], expect["stale-replay"], expect["zones-wrong"]),
                         ("panel-left", "panel-fresh", "error-centre"))
        self.assertEqual({expect[n] for n in ("meta-bad-crc", "meta-no-end-mark", "meta-bounds", "meta-last-size")},
                         {"dfs-meta"})
        from psl import dfs, displaylive
        self.assertEqual(set(displaylive.INJECTIONS), {c[0] for c in D.DPU_CASES if (c[2] or "").startswith("inject:")})
        self.assertEqual({c[2] for c in D.DPU_CASES if (c[2] or "").startswith("inject:")},
                         {"inject:" + k for k in dfs.MUTATIONS})
        for case, kind in displaylive.INJECTIONS.items():
            self.assertEqual(next(c[2] for c in D.DPU_CASES if c[0] == case), "inject:" + kind)

    def test_clean_chain_passes_all_thirteen(self):
        cap = D.synthetic_dpu_capture()
        self.assertEqual(D.validate_capture(cap), [])
        st = D.judge(cap)
        self.assertEqual([s["id"] for s in st], D.DPU_STAGE_IDS)
        self.assertEqual(set(status(st).values()), {"PASS"}, [(s["id"], s["actual"]) for s in st if s["status"] != "PASS"])
        self.assertIn("CRC", self.stage(st, "dfs-meta")["actual"])
        self.assertIn("超过上限的像素 0 个", self.stage(st, "error-centre")["actual"])

    def test_each_fault_is_caught_at_its_stage(self):
        for name, _, fault, expect in D.DPU_CASES:
            st = D.judge(D.synthetic_dpu_capture(fault))
            ff = E.first_failure(st)
            self.assertEqual(ff["id"] if ff else None, expect, name)
            self.assertEqual(D.verdict(st, expect)[0], "PASS", name)
        with self.assertRaises(ValueError):
            D.synthetic_dpu_capture("drop")

    def test_injected_frames_are_exempt_only_in_dpu_mode(self):
        # 从模型输入处注入的帧不是 AP 提交的：DPU 模式不拿它和 AP 对；bypass 的判据不变，照样是失败
        cap = D.synthetic_dpu_capture("inject:zones")
        self.assertEqual(status(D.judge(cap))["model-frames"], "PASS")
        for f in cap["model"]:
            f.pop("replay", None)                                # 没有标成注入的：就是一帧来历不明的帧
        st = D.judge(cap)
        self.assertEqual(status(st)["model-frames"], "FAIL")
        self.assertIn("AP 没有提交过", self.stage(st, "model-frames")["actual"])
        byp = D.synthetic_capture()
        byp["model"].append(dict(byp["model"][-1], seq=900000, reported_seq=900000, replay=True,
                                 t_ns=byp["model"][-1]["t_ns"] + 10))
        st = D.judge(byp)
        self.assertEqual(status(st)["model-frames"], "FAIL")
        self.assertIn("900000", self.stage(st, "model-frames")["actual"])

    def test_metadata_checkpoint(self):
        def judged(mutate):
            cap = D.synthetic_dpu_capture()
            mutate(cap)
            return self.stage(D.judge(cap), "dfs-meta")

        def differ(cap):
            m = cap["model"][3]["meta"]["R"]
            m["values"] = list(m["values"])
            m["values"][20] = 7
        s = judged(differ)
        self.assertEqual(s["status"], "FAIL")
        self.assertIn("两只眼的元数据不同", s["actual"])

        s = judged(lambda cap: cap["source"].update(runtime_meta_values=[0] * 172))
        self.assertEqual(s["status"], "FAIL")
        self.assertIn("运行时日志", s["actual"])
        s = judged(lambda cap: cap["source"].pop("runtime_meta_values"))       # 没有独立通道：不因此失败，也不声称对过
        self.assertEqual(s["status"], "PASS")
        self.assertNotIn("运行时日志", s["actual"])

        s = judged(lambda cap: cap["model"][2]["model_dfs"]["L"].update(zones="preset", issues="1"))
        self.assertEqual(s["status"], "FAIL")
        self.assertIn("却没有按它展开", s["actual"])
        s = judged(lambda cap: cap["model"][2]["model_dfs"].pop("R"))
        self.assertEqual(s["status"], "FAIL")
        self.assertIn("没有报这只眼的结论", s["actual"])
        s = judged(lambda cap: cap["model"][2].update(model_dfs={}))            # transcript 里没有这一帧的行
        self.assertEqual(s["status"], "FAIL")
        s = judged(lambda cap: cap["model"][2].pop("meta"))
        self.assertEqual(s["status"], "FAIL")
        self.assertIn("没有元数据的解码结果", s["actual"])
        s = judged(lambda cap: cap["model"][2]["meta"].pop("L"))
        self.assertEqual(s["status"], "FAIL")
        self.assertIn("没有这只眼的元数据", s["actual"])

        # 元数据无效而模型照样按它展开：要写出来
        cap = D.synthetic_dpu_capture("inject:crc")
        cap["model"][-1]["model_dfs"] = {e: {"zones": "frame", "issues": "0"} for e in "LR"}
        s = self.stage(D.judge(cap), "dfs-meta")
        self.assertEqual(s["status"], "FAIL")
        self.assertIn("模型却按它展开了", s["actual"])
        self.assertIn("crc", s["actual"])

    def test_error_checkpoints(self):
        cap = D.synthetic_dpu_capture()
        cap["right"][4]["err"]["boundary"].update(over_limit=3, max_abs=40,
                                                  first_bad={"x": 1, "y": 2, "got": [0, 0, 40], "want": [0, 0, 0], "limit": 2})
        st = D.judge(cap)
        self.assertEqual((status(st)["error-centre"], status(st)["error-boundary"], status(st)["error-periphery"]),
                         ("PASS", "FAIL", "PASS"))
        self.assertIn("右眼：3 个像素超过上限", self.stage(st, "error-boundary")["actual"])
        self.assertIn("(1,2)", self.stage(st, "error-boundary")["actual"])

        cap = D.synthetic_dpu_capture()
        cap["left"][0]["err"]["periphery"]["truncated"] = True              # 没有算完的不算通过
        self.assertEqual(status(D.judge(cap))["error-periphery"], "FAIL")

        cap = D.synthetic_dpu_capture()
        cap["left"][1]["err"] = None                                         # 没有误差统计的帧不算通过
        cap["left"][1]["err_note"] = "找不到这一帧的输入帧"
        st = D.judge(cap)
        self.assertEqual({status(st)["error-" + c] for c in ("centre", "boundary", "periphery")}, {"FAIL"})
        self.assertIn("找不到这一帧的输入帧", self.stage(st, "error-centre")["actual"])

        cap = D.synthetic_dpu_capture()
        cap["left"], cap["right"] = [], []                                   # 没有帧可比：失败，不是空集合通过
        st = D.judge(cap)
        self.assertEqual({status(st)["error-" + c] for c in ("centre", "boundary", "periphery")}, {"FAIL"})

        # 误差等于上限（最大误差 2、没有超限像素）是通过：判据只有“超过上限的像素 0 个”
        cap = D.synthetic_dpu_capture()
        for f in cap["left"] + cap["right"]:
            f["err"]["periphery"].update(differing=100, max_abs=2, mean_abs=0.002)
        st = D.judge(cap)
        self.assertEqual(status(st)["error-periphery"], "PASS")
        self.assertIn("最大误差 2", self.stage(st, "error-periphery")["actual"])

    def test_wrong_panel_size_fails_the_panel_checkpoints(self):
        cap = D.synthetic_dpu_capture()
        for f in cap["left"]:
            f["size"] = [2080, 2176]                                         # 没有展开：面板不是 3552×3840
        st = D.judge(cap)
        self.assertEqual((status(st)["panel-left"], status(st)["panel-right"]), ("FAIL", "PASS"))
        cap = D.synthetic_dpu_capture()
        for f in cap["ap"]:
            f["size"] = [3552, 3840]                                         # AP 出的不是 4160×2176 的链路帧
        self.assertEqual(status(D.judge(cap))["ap-frames"], "FAIL")

    def test_pending_and_skip_use_the_dpu_stages(self):
        r = D.run_case("zones-wrong", None, link="dpu")
        self.assertEqual((r["status"], [s["id"] for s in r["stages"]]), ("PENDING", D.DPU_STAGE_IDS))
        self.assertEqual(r["expect_fail_at"], "error-centre")
        live = mock.Mock()
        live.prereqs.return_value = ["没有参考解码器"]
        r = D.run_case("chain", live, link="dpu")
        self.assertEqual((r["status"], {s["status"] for s in r["stages"]}), ("SKIP", {"SKIP"}))
        live.prereqs.return_value = []
        live.capture.side_effect = lambda case, fault: D.synthetic_dpu_capture(fault)
        names = [c[0] for c in D.DPU_CASES]
        self.assertEqual([D.run_case(n, live, link="dpu")["status"] for n in names], ["PASS"] * 8)
        live.capture.side_effect = lambda case, fault: D.synthetic_dpu_capture(None)     # 故障没有真的注入
        self.assertEqual([D.run_case(n, live, link="dpu")["status"] for n in names], ["PASS"] + ["FAIL"] * 7)


def mr_sampled(cap, keep=(0, 3, 6)):
    """MR 的采集换成 GPU 路线的样子（displaylive.mr_segment）：AP 侧只截到 keep 那几帧，其余在运行时日志里。"""
    out = sampled(cap, keep=keep)
    out["source"]["segment"]["ap_every_frame"] = False
    return out


def borrowed(cap, chain_lo=40, chain_hi=55, samples=(41, 47, 53), ap_window=True):
    """重放用例（GPU 路线）：AP 侧和 RPC 借自正向运行的 chain 段（帧号和重放的不同），带上 chain 段的来历。"""
    out = dict(cap)
    out["model"] = [dict(f, replay=True) for f in cap["model"]]      # 重放的帧都经 hook frame replay 进模型
    out["ap"] = [{"seq": n, "aux_seq": n, "eye": None, "size": [7104, 3840], "t_ns": 10 ** 9 + n, "digest": "%064x" % (n + 7)}
                 for n in samples]
    seqs = [f["seq"] for f in cap["model"]]
    seg = {"by": "model", "lo": chain_lo, "hi": chain_hi, "ap_sampled": list(samples), "ap_every_frame": False,
           "replay_of": "chain"}
    if ap_window:
        seg["ap_window"] = [chain_lo, chain_hi]
    out["source"] = {"window": [seqs[0], seqs[-1]], "segment": seg}
    return out


class MrSampledJudgeTest(unittest.TestCase):
    """MR 的 GPU 路线：段带着来历（AP 侧只是采样），重放用例借 chain 段的 AP 侧并按它的段界判，相机断流另对排定的
    时间线。没有这些键的采集判法不变。"""

    def test_sampled_mr_capture(self):
        cap = D.synthetic_mr_capture(frames=8)
        st = {s["id"]: s for s in D.judge(mr_sampled(cap))}
        self.assertIsNone(E.first_failure(list(st.values())), [(k, v["actual"]) for k, v in st.items() if v["status"] != "PASS"])
        self.assertIn("截屏采到 3 帧 / 段内 8 帧", st["ap-frames"]["actual"])
        st = {s["id"]: s for s in D.judge(mr_sampled(cap, keep=(0, 5)))}
        self.assertEqual(E.first_failure(list(st.values()))["id"], "ap-frames")
        self.assertIn("截屏只采到 2 个不同的帧号", st["ap-frames"]["actual"])

    def test_replay_judges_the_borrowed_ap_side_by_the_chain_window(self):
        cap = borrowed(D.synthetic_mr_capture("gamma"))
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertIsNone(E.first_failure(list(st.values())), [(k, v["actual"]) for k, v in st.items() if v["status"] != "PASS"])
        self.assertIn("帧号 40–55", st["ap-frames"]["actual"])
        self.assertEqual(st["model-continuity"]["status"], "PASS")
        # 不写 ap_window：借来的截屏不在重放的帧号里，ap-frames 失败（按帧号重排时钟的方案就会这样）
        st = {s["id"]: s for s in D.judge(borrowed(D.synthetic_mr_capture("gamma"), ap_window=False))}
        self.assertEqual(E.first_failure(list(st.values()))["id"], "ap-frames")
        self.assertIn("截屏的帧号不在段 18–21 里", st["ap-frames"]["actual"])

    def test_reverse_cases_still_fail_where_expected(self):
        for name, _, fault, expect in D.MR_CASES:
            if not expect:
                continue
            cap = D.synthetic_mr_capture(fault)
            cap = borrowed(cap)
            if cap["mr"].get("post"):
                cap["mr"]["post"] = borrowed(cap["mr"]["post"])
            st = D.judge(cap)
            self.assertEqual(E.first_failure(st)["id"], expect, name)
            self.assertEqual(D.verdict(st, expect)[0], "PASS", name)
        # 反过来：故障没有发生的重放用例在借来的段下照样全部通过（不会因为采样的放宽把故障“判出来”）
        st = D.judge(borrowed(D.synthetic_mr_capture("gamma")))
        self.assertEqual(D.verdict(st, "mr-transparent")[0], "FAIL")

    def test_stall_schedule_cross_check(self):
        base = D.judge(D.synthetic_mr_capture("stall"))
        cap = D.synthetic_mr_capture("stall")
        cap["mr"]["disturbance"]["schedule"] = {"stall_frame": 22, "recover_frame": 26, "expected_stall_frame_no": 22,
                                                "expected_recover_frame_no": 26, "interval_ns": 13888889}
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertIsNone(E.first_failure(list(st.values())))
        self.assertIn("断流落在排定的帧号 22", st["mr-disturbance"]["actual"])
        self.assertEqual([s["status"] for s in base], [st[s["id"]]["status"] for s in base])
        cap["mr"]["disturbance"]["schedule"]["expected_stall_frame_no"] = 23
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertEqual(E.first_failure(list(st.values()))["id"], "mr-disturbance")
        self.assertIn("排定的时间线", st["mr-disturbance"]["actual"])
        cap["mr"]["disturbance"]["schedule"].update(expected_stall_frame_no=22, expected_recover_frame_no=27)
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertEqual(E.first_failure(list(st.values()))["id"], "mr-recovery")
        self.assertIn("排定的时间线", st["mr-recovery"]["actual"])

    def test_live_sampled_capture_without_ap_window_uses_its_own_window(self):
        # 正向运行的段（mr_segment）不写 ap_window：截屏的帧号照旧按自己的段界判，和写上 ap_window = 段界完全一样
        for name, _, fault, expect in D.MR_CASES:
            cap = mr_sampled(D.synthetic_mr_capture(fault))
            a = D.judge(cap)
            cap2 = json.loads(json.dumps(cap))
            cap2["source"]["segment"]["ap_window"] = list(cap["source"]["window"])
            b = D.judge(cap2)
            self.assertEqual([(s["id"], s["status"], s["actual"]) for s in a], [(s["id"], s["status"], s["actual"]) for s in b], name)
        cap = mr_sampled(D.synthetic_mr_capture(frames=8))
        lo, hi = cap["source"]["window"]
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertEqual(st["ap-frames"]["status"], "PASS")
        self.assertIn("帧号 %d–%d" % (lo, hi), st["ap-frames"]["actual"])
        cap["source"]["window"] = [lo + 1, hi]                           # 第一张截屏落在段外
        st = {s["id"]: s for s in D.judge(cap)}
        self.assertEqual(E.first_failure(list(st.values()))["id"], "ap-frames")
        self.assertIn("截屏的帧号不在段 %d–%d 里：%d" % (lo + 1, hi, lo), st["ap-frames"]["actual"])

    def test_record_notes_the_gpu_timeline(self):
        res = [{"name": "chain", "title": "t", "status": "PASS", "seconds": 1.0, "detail": "", "expect_fail_at": None,
                "stages": D.judge(D.synthetic_mr_capture()), "capture": D.synthetic_mr_capture()}]
        gt = {"stall_frame": 490, "recover_frame": 850, "camera_span_ns": 900 * 10 ** 9, "camera_drop_range": [120, 211],
              "svc_reset_from": 1068, "chain_from": "chain"}
        live = SimpleNamespace(extra={"link": "mr", "gpu": "venus", "mr_gpu_timeline": gt, "kept": []})
        with mock.patch("psl.emu.list_backends", lambda: []):
            rec = D.build_record(res, None, ["displaytest"], live=live)
            plain = D.build_record(res, None, ["displaytest"], live=SimpleNamespace(extra={"link": "mr", "kept": []}))
        notes = [d for d in rec["display"]["differences_from_vendor"] if d.startswith("GPU 路线的 MR")]
        self.assertEqual(len(notes), 1)
        self.assertIn("帧号 490–850", notes[0])
        self.assertIn("900 秒", notes[0])
        self.assertIn("j=120..211", notes[0])
        self.assertIn("1068", notes[0])
        self.assertEqual(rec["display"]["mr_gpu_timeline"], gt)
        self.assertNotIn("mr_gpu_timeline", plain["display"])
        self.assertFalse([d for d in plain["display"]["differences_from_vendor"] if d.startswith("GPU 路线的 MR")])


class MrJudgeTest(unittest.TestCase):
    """MR 透视（--link mr，实验格式）：多出来的检查点、十四个用例、扰动用例的“扰动前 / 扰动 / 恢复后”。"""

    def stage(self, st, sid):
        return next(s for s in st if s["id"] == sid)

    def test_tables(self):
        self.assertEqual(D.cases_for("mr"), D.MR_CASES)
        self.assertEqual([c[0] for c in D.MR_CASES],
                         ["chain", "camera-stall", "hz-switch", "svc-reset", "compositor-restart", "multi-layer",
                          "screen-chroma", "screen-uniformity", "screen-gamma", "screen-tonemap", "screen-lut3d",
                          "alpha-inverted", "camera-stale", "no-recover"])
        self.assertEqual((D.cases_for("mr-dpu"), [c[0] for c in D.MR_DPU_CASES]), (D.MR_DPU_CASES, ["chain"]))
        self.assertEqual(D.LINKS, ("bypass", "dpu", "mr", "mr-dpu"))
        self.assertEqual(D.MR_STAGE_IDS, ["ap-frames", "rpc-display-on", "model-frames", "model-continuity", "mr-carrier",
                                          "panel-left", "panel-right", "panel-fresh", "panel-continuity", "panel-pairing",
                                          "mr-camera", "mr-transparent", "mr-half", "mr-opaque", "mr-disturbance", "mr-recovery"])
        self.assertEqual({c[0]: c[3] for c in D.MR_CASES if c[3]},
                         {"alpha-inverted": "mr-transparent", "camera-stale": "mr-camera", "no-recover": "mr-recovery"})
        seg = {s["id"]: s["segment"] for s in D.model_stages(link="mr")}
        self.assertEqual((seg["mr-carrier"], seg["mr-camera"], seg["mr-recovery"]), ("compositor", "image", "image"))
        # Bypass 和 DPU 的表不跟着变
        self.assertEqual(len(D.MODEL_STAGE_IDS), 9)
        self.assertEqual(len(D.DPU_STAGE_IDS), 13)

    def test_every_case_is_judged_as_designed(self):
        for name, _, fault, expect in D.MR_CASES:
            cap = D.synthetic_mr_capture(fault)
            self.assertEqual(D.validate_capture(cap), [], name)
            st = D.judge(cap)
            ff = E.first_failure(st)
            self.assertEqual(ff["id"] if ff else None, expect, name)
            self.assertEqual(D.verdict(st, expect)[0], "PASS", name)
            disturbed = bool(cap["mr"]["disturbance"])
            self.assertEqual([s["id"] for s in st],
                             [i for i in D.MR_STAGE_IDS if disturbed or i not in D.MR_DISTURBANCE_IDS], name)
        with self.assertRaises(ValueError):
            D.synthetic_mr_capture("drop")

    def test_region_and_camera_checkpoints(self):
        cap = D.synthetic_mr_capture()
        cap["right"][2]["mr"]["regions"]["half"].update(bad=3, max_abs=9,
                                                        first_bad={"x": 700, "y": 2700, "got": [1, 2, 3], "want": [4, 5, 6], "limit": 4})
        st = D.judge(cap)
        self.assertEqual([s["id"] for s in st if s["status"] == "FAIL"], ["mr-half"])
        self.assertIn("右眼：3 个抽样点超过上限", self.stage(st, "mr-half")["actual"])
        cap = D.synthetic_mr_capture()
        cap["left"][0]["mr"] = None                                           # 没有比较结果的帧不算通过
        cap["left"][0]["mr_note"] = "这一帧不在时间线里"
        st = D.judge(cap)
        self.assertEqual({status(st)["mr-" + r] for r in ("transparent", "half", "opaque")}, {"FAIL"})
        cap = D.synthetic_mr_capture()
        cap["model"][1]["mr_model"]["R"]["mr_cam"]["display"] = "1"           # 模型记的显示时刻不对
        self.assertEqual(E.first_failure(D.judge(cap))["id"], "mr-camera")
        cap = D.synthetic_mr_capture()
        cap["model"][1]["mr_model"].pop("L")                                  # 模型没有记这只眼用了哪个相机帧
        self.assertIn("没有记它用了哪个相机帧", self.stage(D.judge(cap), "mr-camera")["actual"])
        cap = D.synthetic_mr_capture()
        cap["model"][0]["mr_carrier"]["opaque"].update(bad=5, first_bad={"eye": "L", "x": 4, "y": 4, "rgb": [0, 0, 0],
                                                                         "alpha": [0, 0, 0], "want_rgb": [255] * 3, "want_alpha": 255})
        self.assertEqual(E.first_failure(D.judge(cap))["id"], "mr-carrier")
        cap = D.synthetic_mr_capture()
        cap["model"][0]["mr_carrier"]["band_alpha_bad"] = 7                   # 标记带的位置右半不是 255（旧约定）
        self.assertEqual(E.first_failure(D.judge(cap))["id"], "mr-carrier")
        cap = D.synthetic_mr_capture()
        cap["model"][0].update(mr_carrier=None, content=None)                 # 清屏帧不是测试图案
        self.assertEqual(E.first_failure(D.judge(cap))["id"], "mr-carrier")
        # 每段稳态的帧数：MR 是 4（写在后端描述里），少一帧就不够
        cap = D.synthetic_mr_capture(frames=3)
        self.assertEqual(E.first_failure(D.judge(cap))["id"], "ap-frames")
        # 重放的帧只在 MR / DPU 模式下不和 AP 对
        cap = D.synthetic_mr_capture("inject:cam-stale")
        for side in ("model", "left", "right"):
            for f in cap[side]:
                f.update(seq=f["seq"] + 100, reported_seq=f["seq"] + 100)
        self.assertEqual(status(D.judge(cap))["model-frames"], "PASS")
        for f in cap["model"]:
            f.pop("replay")
        self.assertEqual(status(D.judge(cap))["model-frames"], "FAIL")

    def test_disturbance_checkpoints(self):
        def judged(fault, mutate):
            cap = D.synthetic_mr_capture(fault)
            mutate(cap)
            return D.judge(cap)

        st = judged("stall", lambda c: c["mr"]["disturbance"].update(abnormal=[]))
        self.assertEqual(E.first_failure(st)["id"], "mr-disturbance")
        self.assertIn("没有上报相机异常", self.stage(st, "mr-disturbance")["actual"])
        st = judged("stall", lambda c: c["mr"]["disturbance"].update(stalled=c["mr"]["disturbance"]["stalled"][:1]))
        self.assertEqual(E.first_failure(st)["id"], "mr-disturbance")
        st = judged("stall", lambda c: c["mr"]["disturbance"]["during"][0]["mr"]["regions"]["transparent"].update(bad=9))
        self.assertIn("不是“最后那个相机帧按当前位姿重投影”的结果（例如帧号 22：9 个抽样点不符）",
                      self.stage(st, "mr-disturbance")["actual"])
        for mutate in (lambda d: d["during"].pop(1),
                       lambda d: d["stalled"][0].update(held="99"),
                       lambda d: d["during"][2]["mr_model"]["L"]["mr_cam"].update(camframe="99"),
                       lambda d: d.update(model_status_after="ok hold=1")):
            st = judged("stall", lambda c: mutate(c["mr"]["disturbance"]))
            self.assertEqual(E.first_failure(st)["id"], "mr-disturbance")
        # 恢复事件比 AP 截屏先到：新曝光首次出现在 post，检查的帧号和时刻不变。
        cap = D.synthetic_mr_capture("stall")
        dist = cap["mr"]["disturbance"]
        frame = dist["during"].pop()
        post = cap["mr"]["post"]
        for k in ("ap", "model", "left", "right"):
            for f in post[k]:
                f["seq"] -= 1
                if "reported_seq" in f:
                    f["reported_seq"] -= 1
                if "aux_seq" in f:
                    f["aux_seq"] -= 1
        post["model"][0].update(mr=frame["mr"], mr_model=frame["mr_model"])
        self.assertIsNone(E.first_failure(D.judge(cap)))
        dist["recovered"][0]["camframe"] = "55"
        self.assertEqual(E.first_failure(D.judge(cap))["id"], "mr-recovery")
        st = judged("stall", lambda c: c["mr"]["disturbance"]["recovered"][0].update(camframe="55"))
        self.assertEqual(E.first_failure(st)["id"], "mr-recovery")
        st = judged("hz", lambda c: c["mr"]["disturbance"].update(output={
            "switched": True, "output": "Virtual-1", "steady": {"current": [7104, 3840, 72000]}}))
        self.assertEqual(E.first_failure(st)["id"], "mr-disturbance")
        st = judged("gamma", lambda c: c["mr"]["replay"]["model_status"].update(screen="ok screen=off"))
        self.assertEqual(E.first_failure(st)["id"], "mr-carrier")
        ok = D.judge(D.synthetic_mr_capture("stall"))
        self.assertIn("模型报的曝光周期 55555556 ns 和按相机目录算的一致，断流期间没有冻住过面板",
                      self.stage(ok, "mr-disturbance")["actual"])
        # 模型自己报的曝光周期和按相机目录算的不一样；断流期间冻住过面板；判断流的时刻和推出来的不一样
        st = judged("stall", lambda c: c["mr"]["disturbance"].update(camera_period_ns=13888889))
        self.assertIn("模型报的相机曝光周期是 55555556 ns，按相机目录算是 13888889 ns", self.stage(st, "mr-disturbance")["actual"])
        st = judged("stall", lambda c: c["mr"]["disturbance"].update(
            model_status=c["mr"]["disturbance"]["model_status"].replace("hold=0", "hold=8")))
        self.assertIn("冻住过面板（hold 从 0 变成 8）", self.stage(st, "mr-disturbance")["actual"])
        st = judged("stall", lambda c: c["mr"]["disturbance"].update(      # 断流之前就有的不算
            model_status=c["mr"]["disturbance"]["model_status"].replace("hold=0", "hold=2"),
            model_status_before="recs=120 hold=2"))
        self.assertIsNone(E.first_failure(st))
        st = judged("stall", lambda c: c["mr"]["disturbance"].update(predicted_display_ns=1))
        self.assertIn("模型判断流的显示时刻是", self.stage(st, "mr-disturbance")["actual"])
        # 刷新率切换：合成器一侧的输出模式换没换都写进说明；模式表里有 90 Hz 的模式却没换上才算失败
        ok = D.judge(D.synthetic_mr_capture("hz"))
        self.assertIn("合成器一侧的输出模式没有换（模式表里 7104x3840 只有 [72000] mHz，没有 90 Hz 的）",
                      self.stage(ok, "mr-disturbance")["actual"])
        st = judged("hz", lambda c: c["mr"]["disturbance"].update(output={"switched": True, "set": {"reply": ""}}))
        self.assertIn("也换到了 90 Hz", self.stage(st, "mr-disturbance")["actual"])
        st = judged("hz", lambda c: c["mr"]["disturbance"].update(output={"switched": False, "set": {"reply": "Error: refused"}}))
        self.assertEqual(E.first_failure(st)["id"], "mr-disturbance")
        self.assertIn("没有换到 90 Hz 的模式：Error: refused", self.stage(st, "mr-disturbance")["actual"])
        st = judged("stall", lambda c: c["mr"]["disturbance"].update(display_before="ok on=1 state=on"))
        self.assertEqual(E.first_failure(st)["id"], "mr-disturbance")
        st = judged("stall", lambda c: c["mr"]["disturbance"].update(display_after="ok on=0 state=off"))
        self.assertEqual(E.first_failure(st)["id"], "mr-recovery")
        self.assertIn("屏不是开的", self.stage(st, "mr-recovery")["actual"])
        st = judged("stall", lambda c: c["mr"]["post"]["left"][0]["mr"]["regions"]["opaque"].update(bad=1))
        self.assertIn("mr-opaque 没有通过", self.stage(st, "mr-recovery")["actual"])
        st = judged("stall", lambda c: c["mr"].update(post=None))
        self.assertEqual(E.first_failure(st)["id"], "mr-recovery")
        st = judged("hz", lambda c: c["mr"]["disturbance"].update(events=[{"hz": "72", "interval": "13888889"}]))
        self.assertEqual(E.first_failure(st)["id"], "mr-disturbance")

        def wrong_interval(c):                              # 切换后帧间隔还是 72 Hz 的
            for i, f in enumerate(c["mr"]["post"]["model"]):
                f["mr"]["t"] = 10 ** 9 + i * 13888889
                for e in "LR":
                    f["mr_model"][e]["mr_cam"]["display"] = str(f["mr"]["t"])
                    f["mr"]["expect"][e]["expose"] = int(f["mr_model"][e]["mr_cam"]["expose"])
        st = judged("hz", wrong_interval)
        self.assertEqual(E.first_failure(st)["id"], "mr-recovery")
        self.assertIn("帧间隔不是 11111111", self.stage(st, "mr-recovery")["actual"])
        st = judged("restart", lambda c: [f.update(seq=f["seq"] + 100) for k in ("ap", "model", "left", "right")
                                          for f in c["mr"]["post"][k]])
        self.assertEqual(E.first_failure(st)["id"], "mr-disturbance")       # 帧号没有重新开始
        st = judged("svc-reset", lambda c: c["mr"]["disturbance"].update(events=[]))
        self.assertEqual(E.first_failure(st)["id"], "mr-disturbance")


class MrCommandTest(CommandTest):
    class Fake:
        def __init__(self, path, **kw):
            self.kw, self.path = kw, path
            self.extra = {"path": path, "link": kw.get("link"), "backend": "vivian-qemu-frames-mr", "guest_packages": {},
                          "kept": ["chain-f000019-in.ppm.gz"], "timing": {"main_seconds": 1},
                          "mr_camera": {"t0_ns": 1388888900, "dropped_cam_frames": [57, 58]},
                          "throughput": [{"segment": "chain", "frames": [18, 21], "mode": "mr 7104x3840，window 路径",
                                          "seconds_per_frame": {"median": 20.2, "min": 20.0, "max": 23.9, "intervals": 4},
                                          "host_loadavg_1min": 21.7}]}

        def prereqs(self):
            return []

        def prepare(self, cases):
            self.cases = list(cases)

        def capture(self, case, fault):
            cap = D.synthetic_mr_capture(fault)
            cap["mode"]["path"] = self.path
            cap["source"] = {"window": [18, 21], "kept_frame": 19, "hook": fault, "rpc_all": cap["rpc"]}
            return cap

    def test_mr_replay_requires_the_requested_case_and_geometry(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "cap.json"
            f.write_text(json.dumps(D.synthetic_mr_capture()))
            for link, name in (("mr-dpu", "chain"), ("mr", "camera-stall"), ("mr", "multi-layer"), ("mr", "screen-gamma")):
                with self.assertRaises(C.PslError):
                    self.run_cmd(d, link=link, case=[name], replay=str(f))
            f.write_text(json.dumps(D.synthetic_mr_capture("layers")))
            rc, _, rec = self.run_cmd(d, link="mr", case=["multi-layer"], replay=str(f))
            self.assertEqual(rc, 0)
            self.assertEqual(rec["display"]["mr"]["multi_layer"]["errors"]["left"]["half"]["limit"], 6)
            with self.assertRaises(C.PslError), redirect_stderr(io.StringIO()):
                D.cmd_sample(SimpleNamespace(link="mr-dpu", fault=None))

    def test_list_sample_and_record(self):
        out = io.StringIO()
        with redirect_stdout(out):
            D.cmd_displaytest(SimpleNamespace(list=True, link="mr"))
        self.assertEqual([ln.split()[0] for ln in out.getvalue().splitlines()], [c[0] for c in D.MR_CASES])
        out = io.StringIO()
        with redirect_stdout(out):
            D.cmd_sample(SimpleNamespace(fault="inject:no-recover", link="mr"))
        self.assertEqual(E.first_failure(D.judge(json.loads(out.getvalue())))["id"], "mr-recovery")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", self.Fake):
            rc, out, rec = self.run_cmd(d, link="mr", path="lease")
            self.assertEqual(rc, 0)
            self.assertEqual(E.validate(rec), [])
            self.assertEqual((rec["result"], rec["conclusion"]["level"], rec["mode"]["link"], rec["mode"]["size"]),
                             ("PASS", "synthetic", "mr", [7104, 3840]))
            self.assertEqual(rec["repro"], ["tools/workspace.py psl displaytest --link mr --path lease"])
            self.assertTrue(any("实验格式" in a for a in rec["conclusion"]["assumptions"]))
            disp = rec["display"]
            self.assertEqual((disp["link"], disp["hypotheses"], disp["differences_from_vendor"]), ("mr", [], D.DIFFERENCES_MR))
            self.assertNotIn("dfs", disp)
            self.assertEqual([c["first_failure"] for c in disp["cases"]],
                             [None] * 11 + ["mr-transparent", "mr-camera", "mr-recovery"])
            mr = disp["mr"]
            self.assertEqual((mr["format"], mr["level"], len(mr["experimental"])), ("实验格式", "合成测试", 8))
            self.assertEqual(mr["frame"], dict(mr["frame"], display_frame=19, sim_time_ns=18 * 13888889, hz=72,
                                               camera_frame={"L": 39, "R": 40}))
            self.assertEqual((mr["limits"]["q_lsb"], mr["limits"]["half_limit"], mr["limits"]["fixed_before_run"]), (2, 4, True))
            self.assertEqual(mr["errors"]["left"]["transparent"], dict(mr["errors"]["left"]["transparent"], frames=4, bad=0, limit=2))
            self.assertEqual(mr["throughput"][0]["seconds_per_frame"]["median"], 20.2)
            self.assertEqual({k: v for k, v in mr["screen_stages"].items() if k != "note"},
                             {st: "PASS" for st in ("chroma", "uniformity", "gamma", "tonemap", "lut3d")})
            self.assertEqual((mr["multi_layer"]["status"], mr["multi_layer"]["limits"], mr["multi_layer"]["errors"]["left"]["half"]["limit"]),
                             ("PASS", {"transparent": 4, "half": 6, "opaque": 4}, 6))
            self.assertFalse(mr["output_mode"]["hz_switch"]["switched"])
            acc = mr["m3_acceptance"]
            self.assertEqual([a["status"] for a in acc], ["PASS"] * 5 + ["SEE_OTHER_RECORD"])
            self.assertEqual(acc[3]["cases"], {"compositor-restart": "PASS", "svc-reset": "PASS"})
            self.assertIn("lease", acc[0]["item"])
            text = E.render(rec)
            for want in ("MR 透视（实验格式；结论等级：合成测试）", "显示帧 19：模拟时间 250000002 ns", "相机帧 左 39 / 右 40",
                         "M3 验收项 → 用例和检查点", "每帧中位数 20.2 秒",
                         "屏端处理（每次只开一级）：chroma PASS、uniformity PASS、gamma PASS、tonemap PASS、lut3d PASS",
                         "多图层（mrquads）：PASS"):
                self.assertIn(want, text)
            self.assertIn("M3 验收项", out)
            self.assertIn("每帧中位数 20.2 秒", out)
            old = json.loads(json.dumps(rec))                     # 旧记录（只有 Gamma 一级）照样渲染得出来
            old["display"]["mr"]["screen_stages"] = {"gamma": "PASS", "others": "其余四级只在单元级测试里"}
            for k in ("multi_layer", "output_mode"):
                old["display"]["mr"].pop(k)
            self.assertIn("屏端处理：Gamma PASS；其余四级只在单元级测试里", E.render(old))
            dpu = json.loads(json.dumps(rec))
            dpu["display"]["mr"]["dpu"] = {"link_size": [8320, 2176], "panel_size": [3552, 3840], "view_rot": "right",
                                           "meta_valid": {"L": True, "R": True}, "note": "只做了正向的同屏用例"}
            dpu["display"]["mr"]["output_mode"] = {
                "hz_switch": {"switched": False, "why": "模式表里没有 90 Hz 的"},
                "probe": {"tried": True, "accepted": False, "frames_after": 2, "set": {"request": "--custom 7104x3840@90Hz", "reply": "x"}}}
            text = E.render(dpu)
            for want in ("DPU 的 MR 帧：链路帧 [8320, 2176]", "刷新率切换时合成器的输出模式：没有换（模式表里没有 90 Hz 的）",
                         "请求 --custom 7104x3840@90Hz → 没有设上（x），之后又来了 2 帧"):
                self.assertIn(want, text)
            rc, out, rec = self.run_cmd(d, link="mr", case=["chain", "hz-switch"])
            acc = rec["display"]["mr"]["m3_acceptance"]
            self.assertEqual([a["status"] for a in acc[:5]], ["PASS", "NOT_RUN", "PASS", "NOT_RUN", "NOT_RUN"])
            with mock.patch.object(self.Fake, "capture", lambda self, case, fault: D.synthetic_mr_capture(None)):
                rc, out, rec = self.run_cmd(d, link="mr", case=["chain", "alpha-inverted", "svc-reset", "compositor-restart"])
            self.assertEqual(rc, 1)                                       # 故障没有真的注入：反向用例失败
            self.assertEqual([a["status"] for a in rec["display"]["mr"]["m3_acceptance"][:5]],
                             ["PASS", "NOT_RUN", "NOT_RUN", "PASS", "FAIL"])


class DpuCommandTest(CommandTest):
    """--link dpu 的命令和证据记录。"""

    class Fake:
        made = []

        def __init__(self, path, **kw):
            self.kw, self.path = kw, path
            DpuCommandTest.Fake.made.append(kw)
            self.extra = {"path": path, "link": kw.get("link", "bypass"), "backend": "vivian-qemu-frames-dpu",
                          "guest_files": {"monado-pico-x.pkg.tar.zst": "11" * 32, "psl-vst-ap": "22" * 32},
                          "guest_packages": {"monado-pico": "25.1.0-20"},
                          "kept": ["chain-f000042-ap.ppm.gz", "chain-f000042-in.ppm.gz", "chain-f000042-eyeL.ppm.gz",
                                   "chain-f000042-eyeR.ppm.gz"],
                          "timing": {"main_seconds": 1},
                          "reference_decoder": {"ran": True, "exit": 0, "frame": 42,
                                                "eyes": {e: {"size": [3552, 3840], "equals_model_below_row_16": True}
                                                         for e in "LR"}}}

        def prereqs(self):
            return []

        def prepare(self, cases):
            self.cases = list(cases)

        def capture(self, case, fault):
            cap = D.synthetic_dpu_capture(fault)
            cap["mode"]["path"] = self.path
            cap["source"].update({"window": [40, 49], "kept_frame": 42, "hook": fault, "rpc_all": cap["rpc"]})
            return cap

    def test_list_and_sample(self):
        out = io.StringIO()
        with redirect_stdout(out):
            D.cmd_displaytest(SimpleNamespace(list=True, link="dpu"))
        names = [ln.split()[0] for ln in out.getvalue().splitlines()]
        self.assertEqual(names, [c[0] for c in D.DPU_CASES])
        self.assertIn("预期在 error-centre 失败", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            D.cmd_displaytest(SimpleNamespace(list=True))                     # 不带 --link：还是 bypass 的五个
        self.assertEqual([ln.split()[0] for ln in out.getvalue().splitlines()], D.CASE_NAMES)
        out = io.StringIO()
        with redirect_stdout(out):
            D.cmd_sample(SimpleNamespace(fault="inject:bounds", link="dpu"))
        cap = json.loads(out.getvalue())
        self.assertEqual((cap["mode"]["link"], cap["mode"]["format"]), ("dpu", "实验格式"))
        self.assertEqual(E.first_failure(D.judge(cap))["id"], "dfs-meta")
        with self.assertRaises(C.PslError), redirect_stderr(io.StringIO()):
            D.cmd_sample(SimpleNamespace(fault="drop", link="dpu"))
        with self.assertRaises(C.PslError), redirect_stderr(io.StringIO()):
            D.cmd_sample(SimpleNamespace(fault="inject:crc", link="bypass"))

    def test_live_run_records_what_m2_needs(self):
        self.Fake.made = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", self.Fake):
            rc, out, rec = self.run_cmd(d, link="dpu", path="lease")
            self.assertEqual(rc, 0)
            self.assertEqual(self.Fake.made[-1]["link"], "dpu")
            self.assertEqual(E.validate(rec), [])
            self.assertEqual((rec["result"], rec["complete"], rec["conclusion"]["level"]), ("PASS", True, "synthetic"))
            self.assertEqual(rec["repro"], ["tools/workspace.py psl displaytest --link dpu --path lease"])
            with mock.patch.object(self.Fake, "prepare", lambda self, cases: self.extra.update(model_image_pin="sha256:pin")):
                _, _, pinned = self.run_cmd(d, link="dpu", case=["chain"])
            self.assertEqual(pinned["repro"],                                  # 复现命令带上固定模型镜像的环境变量
                             ["PSL_EMU_QEMU_IMAGE=sha256:pin tools/workspace.py psl displaytest --link dpu --case chain"])
            self.assertEqual((rec["mode"]["link"], rec["mode"]["size"], rec["mode"]["panel_size"], rec["mode"]["format"]),
                             ("dpu", [4160, 2176], [3552, 3840], "实验格式"))
            self.assertTrue(any("实验格式" in a for a in rec["conclusion"]["assumptions"]))
            self.assertEqual([s["id"] for s in rec["stages"]], D.DPU_STAGE_IDS)
            # 这次送进客体的包和程序的摘要进输入摘要
            self.assertEqual(rec["inputs"]["digests"]["guest:monado-pico-x.pkg.tar.zst"], "11" * 32)
            self.assertEqual(rec["inputs"]["digests"]["guest:psl-vst-ap"], "22" * 32)
            disp = rec["display"]
            self.assertEqual(disp["link"], "dpu")
            self.assertEqual([c["first_failure"] for c in disp["cases"]],
                             [None, "panel-fresh", "panel-left", "dfs-meta", "dfs-meta", "dfs-meta", "dfs-meta", "error-centre", None])
            self.assertEqual(rec["steps"][-1]["name"], "refdec")              # 参考解码器对照单列一项（M5.9）
            self.assertEqual(rec["steps"][-1]["status"], "PASS")
            self.assertEqual(disp["hypotheses"], [])                          # 两种分眼假设只在 bypass 下采
            self.assertEqual(disp["differences_from_vendor"], D.DIFFERENCES_DPU)
            dfs = disp["dfs"]
            self.assertEqual((dfs["format"], dfs["level"]), ("实验格式", "合成测试"))
            self.assertEqual(len(dfs["meta_values"]), 172)
            self.assertEqual((dfs["meta_values"][0], dfs["meta_values"][168]), (240, 240))
            self.assertTrue(dfs["meta_equals_runtime_log"])
            self.assertTrue(dfs["meta_same_in_all_frames"])
            self.assertEqual(dfs["zones"]["x"], {"panel": [512, 1216, 2336, 3040, 3552], "link": [128, 480, 1600, 1952, 2080],
                                                 "scale_q12": [1024, 2048, 4096, 2048, 1024]})
            self.assertEqual(dfs["zones"]["y"]["panel"], [640, 1344, 2496, 3200, 3840])
            self.assertEqual((dfs["error_limit"]["q_lsb"], dfs["error_limit"]["fixed_before_run"]), (2, True))
            for side in ("left", "right"):
                self.assertEqual(sorted(dfs["errors"][side]), ["boundary", "centre", "periphery"])
                self.assertEqual(dfs["errors"][side]["centre"]["over_limit"], 0)
                self.assertEqual(dfs["errors"][side]["centre"]["frames"], 10)
            self.assertEqual((dfs["errors_max_abs"], dfs["errors_headroom"]), (0, 2))
            self.assertTrue(dfs["zones_equal_boot_preset"])                   # 居中的分区正好等于模型的开机预设
            self.assertIn("居中", dfs["gaze"])
            self.assertNotIn("压线", out)
            # 各层的证据分量分开写：载体层同源，结构层和展开层独立
            layers = {x["layer"].split("：")[0]: x["independent"] for x in dfs["layers"]}
            self.assertEqual(layers, {"载体层": False, "结构层": True, "展开层": True, "取样和滤波": False})
            self.assertTrue(dfs["reference_decoder"]["ran"])
            acc = dfs["m2_acceptance"]
            self.assertEqual([a["status"] for a in acc], ["PASS", "PASS", "PASS", "PASS", "SEE_OTHER_RECORD"])
            self.assertEqual(acc[0]["checkpoints"], ["ap-frames", "model-frames"])
            self.assertEqual(acc[2]["checkpoints"], ["error-centre", "error-boundary", "error-periphery"])
            self.assertEqual(acc[3]["checkpoints"], ["dfs-meta", "error-centre", "panel-fresh", "panel-left"])
            self.assertEqual((len(acc[3]["cases"]), acc[3]["cases_not_run"]), (7, []))
            self.assertIn("lease", acc[2]["item"])
            text = json.dumps(rec, ensure_ascii=False)
            self.assertNotIn("原厂兼容", text.replace("不能叫原厂兼容", "").replace("不是原厂兼容", ""))
            self.assertTrue(disp["milestone"]["reached"])
            # psl evidence show 把这一节打印出来
            text = E.render(rec)
            for want in ("用例（反向用例", "zones-wrong", "预期失败于 error-centre，第一处失败 error-centre",
                         "DFS（实验格式；结论等级：合成测试）", "帧内元数据里的分区等于模型的开机预设", "172 个值：240 0 ",
                         "左眼 中心区（1:1）", "右眼 外围（2:1、4:1）", "量化余量 2 − 最大误差 0 = 2",
                         "同源/自定 载体层", "独立验证 结构层", "独立验证 展开层", "M2 验收项 → 检查点",
                         "宿主侧参考解码器 L 眼：3552×3840，与模型的输出逐像素相同", "与原厂的差异"):
                self.assertIn(want, text)
            self.assertIn("DFS（实验格式）", out)
            self.assertIn("M2 验收项", out)
            self.assertIn("参考解码器 左眼：3552×3840，与模型的输出逐像素相同", out)
            art = Path(d) / "evidence" / rec["run_id"]
            self.assertEqual(sorted(p.name for p in art.glob("capture-*.json")),
                             sorted("capture-%s.json" % c[0] for c in D.DPU_CASES))

            # 只跑了一部分反向用例：“检出错误元数据”不记通过
            rc, out, rec = self.run_cmd(d, link="dpu", case=["chain", "meta-bad-crc"])
            acc = rec["display"]["dfs"]["m2_acceptance"]
            self.assertEqual(rc, 0)
            self.assertEqual(acc[3]["status"], "INCOMPLETE")
            self.assertEqual(len(acc[3]["cases_not_run"]), 6)
            rc, out, rec = self.run_cmd(d, link="dpu", case=["chain"])
            self.assertEqual(rec["display"]["dfs"]["m2_acceptance"][3]["status"], "NOT_RUN")

            # 故障没有真的注入：反向用例失败，验收项也是失败
            with mock.patch.object(self.Fake, "capture", lambda self, case, fault: D.synthetic_dpu_capture(None)):
                rc, out, rec = self.run_cmd(d, link="dpu")
            self.assertEqual((rc, rec["result"]), (1, "FAIL"))
            self.assertEqual(rec["display"]["dfs"]["m2_acceptance"][3]["status"], "FAIL")

    def test_model_image_is_the_one_the_run_used(self):
        # 运行期间镜像的标签被别的构建改指到新镜像：记录里写这次运行的容器实际用的那一个，并写明两者不同
        r = D.run_case("chain", None, D.synthetic_dpu_capture(), "dpu")
        live = SimpleNamespace(extra={"backend": "vivian-qemu-frames-dpu", "link": "dpu", "model_image_id": "sha256:ran"})
        versions = {"devtools": {}, "kernel": None, "drivers": None, "images": {},
                    "model": {"qemu_image": "x:1", "qemu_image_id": "sha256:rebuilt"}}
        with mock.patch.object(E, "collect_versions", lambda be, **k: json.loads(json.dumps(versions))):
            rec = D.build_record([r], None, ["displaytest", "--link", "dpu"], None, live, "20260101-000000-display")
            m = rec["versions"]["model"]
            self.assertEqual((m["qemu_image_id"], m["qemu_image_id_at_record_time"]), ("sha256:ran", "sha256:rebuilt"))
            self.assertIn("sha256:ran", m["note"])
            live.extra["model_image_id"] = "sha256:rebuilt"                      # 没有变：不加说明
            rec = D.build_record([r], None, ["displaytest"], None, live, "20260101-000001-display")
            self.assertNotIn("note", rec["versions"]["model"])
            self.assertIn("容器", rec["versions"]["model"]["qemu_image_id_source"])
            live.extra.update(model_image_id="sha256:ran", model_image_pin="sha256:ran")   # 用环境变量固定的
            rec = D.build_record([r], None, ["displaytest"], None, live, "20260101-000003-display")
            m = rec["versions"]["model"]
            self.assertEqual((m["qemu_image_id"], m["qemu_image_pinned_by_env"]), ("sha256:ran", "sha256:ran"))
            self.assertIn("PSL_EMU_QEMU_IMAGE", m["note"])
            live.extra.pop("model_image_pin")
            # 内核同理：导出目录在运行期间被换过时，记这个实例启动时用的那一个
            versions["kernel"] = {"release": "6.12", "image_sha256": "exported-later", "built_utc": "x"}
            live.extra["kernel_image_sha256"] = "booted"
            rec = D.build_record([r], None, ["displaytest"], None, live, "20260101-000004-display")
            k = rec["versions"]["kernel"]
            self.assertEqual((k["image_sha256"], k["image_sha256_at_record_time"]), ("booted", "exported-later"))
            self.assertIn("booted", k["note"])
            live.extra["kernel_image_sha256"] = "exported-later"
            rec = D.build_record([r], None, ["displaytest"], None, live, "20260101-000005-display")
            self.assertNotIn("note", rec["versions"]["kernel"])
            versions["kernel"] = None
            live.extra.pop("kernel_image_sha256")
            # 原生运行方式：写二进制，不写镜像标签；写记录时不问 Docker（None），也不加“标签被改指”的说明
            versions["model"]["qemu_image_id"] = None
            live.extra.update(model_image_id="sha256:bin", model_identity={
                "runner": "native", "qemu_binary": "stageb-qemu/out/macos/qemu-system-aarch64",
                "qemu_binary_sha256": "bin", "qemu_version": "11.1.4", "accel": "tcg", "machine": "virt"})
            rec = D.build_record([r], None, ["displaytest"], None, live, "20260101-000006-display")
            m = rec["versions"]["model"]
            self.assertEqual((m["runner"], m["qemu_image"], m["qemu_image_id"], m["qemu_binary_sha256"], m["accel"]),
                             ("native", None, "sha256:bin", "bin", "tcg"))
            self.assertNotIn("note", m)
            self.assertNotIn("qemu_image_id_at_record_time", m)
            self.assertNotIn("容器", m["qemu_image_id_source"])
            self.assertIn("原生 stageb-qemu/out/macos/qemu-system-aarch64，二进制 bin", E.render(rec))
            live.extra.pop("model_identity")
            versions["model"]["qemu_image_id"] = "sha256:rebuilt"
            live.extra.pop("model_image_id")                                     # 没有取到：保持按标签查到的
            rec = D.build_record([r], None, ["displaytest"], None, live, "20260101-000002-display")
            self.assertEqual(rec["versions"]["model"], versions["model"])

    def test_reference_decoder_is_its_own_item(self):
        # M5.9：参考解码器没跑以前只在报告里写一行；现在单列一项，没跑算跳过（退出码不是 0），对不上算失败
        ok_eye = {"size": [3552, 3840], "equals_model_below_row_16": True}
        cases = [(None, "SKIP"), ({"ran": False, "why": "没有参考解码器"}, "SKIP"),
                 ({"ran": True, "exit": 1, "eyes": {"L": ok_eye, "R": ok_eye}}, "FAIL"),
                 ({"ran": True, "exit": 0, "eyes": {"L": ok_eye}}, "FAIL"),
                 ({"ran": True, "exit": 0, "eyes": {"L": ok_eye, "R": {"problem": "R.ppm：No such file or directory"}}}, "FAIL"),
                 ({"ran": True, "exit": 0, "eyes": {"L": ok_eye, "R": dict(ok_eye, equals_model_below_row_16=False)}}, "FAIL"),
                 ({"ran": True, "exit": 0, "eyes": {"L": ok_eye, "R": {"size": [1, 1], "model_problem": "读不了"}}}, "FAIL"),
                 ({"ran": True, "exit": 0, "frame": 7, "eyes": {"L": ok_eye, "R": ok_eye}}, "PASS")]
        for rd, want in cases:
            r = D.refdec_result(rd)
            self.assertEqual((r["name"], r["status"], r["stages"]), ("refdec", want, []), rd)

        class NoDecoder(self.Fake):
            def capture(self, case, fault):
                cap = super().capture(case, fault)
                self.extra["reference_decoder"] = {"ran": False, "why": "没有参考解码器或它的参数文件（a，b）"}
                return cap

        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", NoDecoder):
            rc, out, rec = self.run_cmd(d, link="dpu", case=["chain"])
            self.assertEqual(rc, D.EXIT_PENDING)
            self.assertEqual(E.validate(rec), [])
            self.assertEqual([(s["name"], s["status"]) for s in rec["steps"]], [("chain", "PASS"), ("refdec", "SKIP")])
            self.assertTrue(any(x.startswith("refdec：参考解码器没有跑") for x in rec["skipped"]), rec["skipped"])
            self.assertFalse(rec["complete"])
            _, _, only = self.run_cmd(d, link="dpu", case=["stale-replay"])     # 没跑正向用例时不加这一项
            self.assertNotIn("refdec", [s["name"] for s in only["steps"]])

    def test_gaze_variant(self):
        # 分区不居中的变体：只跑不改元数据的用例；记录里写明注视点，“检出错误元数据”不记通过
        class Gazed(self.Fake):
            def capture(self, case, fault):
                cap = super().capture(case, fault)
                cap["mode"]["dfs_gaze"] = self.kw.get("gaze")
                for f in cap["model"]:
                    for e in "LR":
                        f["meta"][e]["values"] = list(f["meta"][e]["values"])
                        f["meta"][e]["values"][30] = 256                      # 不是开机预设的分区（合成的，只看记录的写法）
                cap["source"]["runtime_meta_values"] = list(cap["model"][0]["meta"]["L"]["values"])
                return cap

        self.Fake.made = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", Gazed):
            rc, out, rec = self.run_cmd(d, link="dpu", gaze="0.4,-0.25")
            self.assertEqual(self.Fake.made[-1], {"log": self.Fake.made[-1]["log"], "art": self.Fake.made[-1]["art"],
                                                  "keep": False, "hypotheses": True, "link": "dpu", "gaze": "0.4,-0.25"})
            self.assertEqual([st["name"] for st in rec["steps"]], ["chain", "stale-replay", "eyes-swapped", "refdec"])
            self.assertEqual(rec["repro"], ["tools/workspace.py psl displaytest --link dpu --gaze 0.4,-0.25"])
            self.assertEqual(rec["mode"]["dfs_gaze"], "0.4,-0.25")
            dfs = rec["display"]["dfs"]
            self.assertEqual((dfs["gaze"], dfs["zones_equal_boot_preset"]), ("0.4,-0.25", False))
            self.assertEqual(dfs["m2_acceptance"][3]["status"], "INCOMPLETE")
            for bad in (dict(link="dpu", gaze="0.4,-0.25", case=["zones-wrong"]), dict(gaze="0.1,0.1"),
                        dict(link="dpu", gaze="0.1,0.1", case=["chain"], replay="x.json")):
                with self.assertRaises(C.PslError), redirect_stderr(io.StringIO()):
                    self.run_cmd(d, **bad)

    def test_zero_headroom_is_visible(self):
        # 最大误差等于量化余量：通过，但记录和输出里都要看得见“正好压线”
        class AtLimit(self.Fake):
            def capture(self, case, fault):
                cap = super().capture(case, fault)
                for f in cap["left"] + cap["right"]:
                    if f.get("err"):
                        f["err"]["periphery"].update(differing=9, max_abs=2, mean_abs=0.002)
                return cap

        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", AtLimit):
            rc, out, rec = self.run_cmd(d, link="dpu", case=["chain"])
            self.assertEqual(rc, 0)
            dfs = rec["display"]["dfs"]
            self.assertEqual((dfs["errors_max_abs"], dfs["errors_headroom"]), (2, 0))
            self.assertIn("正好压线，没有余量", out)

    def test_bypass_adapter_call_is_unchanged(self):
        self.Fake.made = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", self.Fake), \
                mock.patch.object(self.Fake, "capture", lambda self, case, fault: D.synthetic_capture(fault)):
            rc, out, rec = self.run_cmd(d, case=["chain"])
            self.assertNotIn("link", self.Fake.made[-1])                      # bypass 时不多传参数
            self.assertNotIn("dfs", rec["display"])
            self.assertNotIn("link", rec["display"])
            text = E.render(rec)
            self.assertIn("用例（反向用例", text)
            self.assertIn("与原厂的差异", text)
            self.assertNotIn("DFS（", text)
            self.assertEqual(rec["display"]["differences_from_vendor"], D.DIFFERENCES)
            self.assertEqual([s["id"] for s in rec["stages"]], D.MODEL_STAGE_IDS)
            self.assertNotIn("DFS", out)

    def test_dpu_replay(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "cap.json"
            f.write_text(json.dumps(D.synthetic_dpu_capture("inject:last-size")))
            rc, out, rec = self.run_cmd(d, link="dpu", case=["meta-last-size"], replay=str(f))
            self.assertEqual(rc, 0)
            self.assertEqual((rec["mode"]["link"], rec["mode"]["panel_size"]), ("dpu", [3552, 3840]))
            self.assertEqual(rec["display"]["cases"][0]["first_failure"], "dfs-meta")
            rc, out, rec = self.run_cmd(d, link="dpu", case=["chain"], replay=str(f))
            self.assertEqual((rc, rec["failed_stage"], rec["failed_segment"]), (1, "dfs-meta", "transport"))
            with self.assertRaises(C.PslError), redirect_stderr(io.StringIO()):          # 链路模式要对得上
                self.run_cmd(d, case=["chain"], replay=str(f))
            f.write_text(json.dumps(D.synthetic_capture()))
            with self.assertRaises(C.PslError), redirect_stderr(io.StringIO()):
                self.run_cmd(d, link="dpu", case=["chain"], replay=str(f))


if __name__ == "__main__":
    unittest.main()


class GpuCommandTest(CommandTest):
    """--gpu（M5.10）：默认 none 时命令行、适配器参数和记录都和原来一样；venus 只用于现场运行。"""

    def fake(self, gpu_check=None):
        test = self

        class Fake:
            def __init__(self, path, **kw):
                test.kw = kw
                self.extra = {"path": path, "backend": "vivian-qemu-frames" + ("-venus" if kw.get("gpu") else ""),
                              "gpu": kw.get("gpu", "none"), "timing": {}}
                if gpu_check:
                    self.extra["gpu_check"] = gpu_check

            def prereqs(self):
                return []

            def prepare(self, cases):
                pass

            def capture(self, case, fault):
                cap = D.synthetic_capture(fault)
                cap["source"] = {"window": [100, 111], "kept_frame": None, "hook": fault, "rpc_all": cap["rpc"]}
                return cap
        return Fake

    def test_default_is_unchanged(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", self.fake()):
            rc, out, rec = self.run_cmd(d, case=["chain"], gpu="none")
            self.assertEqual(rc, 0)
            self.assertNotIn("gpu", self.kw)
            self.assertEqual(rec["repro"], ["tools/workspace.py psl displaytest --case chain"])
            self.assertEqual(rec["display"]["gpu"], "none")
            self.assertNotIn("gpu_check", rec["display"])

    def test_venus_is_passed_on_and_recorded(self):
        chk = {"gpu": "venus", "ok": True, "devices": ['index=0 name="Virtio-GPU Venus (Apple M4)"'],
               "host_files": {"gpu/venus/prefix/bin/qemu-system-aarch64-vivian": "aa" * 32}}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", self.fake(chk)):
            rc, out, rec = self.run_cmd(d, case=["chain"], gpu="venus")
            self.assertEqual(rc, 0)
            self.assertEqual(self.kw["gpu"], "venus")
            self.assertEqual(rec["repro"], ["tools/workspace.py psl displaytest --gpu venus --case chain"])
            self.assertEqual((rec["display"]["gpu"], rec["display"]["backend"]), ("venus", "vivian-qemu-frames-venus"))
            self.assertEqual(rec["display"]["gpu_check"], chk)
            self.assertEqual(E.validate(rec), [])

    def test_differences_follow_the_gpu_route(self):
        own = ["客体 GPU 走 virtio-gpu Venus（测试用的一条）"]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(D, "LIVE", self.fake({"gpu": "venus", "ok": True})):
            fake = D.LIVE
            orig = fake.__init__

            def init(self, path, **kw):
                orig(self, path, **kw)
                self.extra["gpu_differences"] = own
            fake.__init__ = init
            rc, out, rec = self.run_cmd(d, case=["chain"], gpu="venus")
            diffs = rec["display"]["differences_from_vendor"]
            self.assertFalse(any("软件渲染" in x or "virtio-gpu（2D）" in x for x in diffs), diffs)
            self.assertEqual(diffs[-1:], own)
            self.assertTrue(any("返回码" in x for x in diffs))           # 与 GPU 无关的差别保留
        self.assertEqual(D.gpu_differences(list(D.DIFFERENCES), {"gpu": "none"}), D.DIFFERENCES)
        fallback = D.gpu_differences(list(D.DIFFERENCES), {"gpu": "venus"})
        self.assertIn("venus", fallback[-1])

    def test_venus_needs_a_live_run(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "cap.json"
            f.write_text(json.dumps(D.synthetic_capture()))
            with self.assertRaises(C.PslError), redirect_stderr(io.StringIO()):
                self.run_cmd(d, case=["chain"], replay=str(f), gpu="venus")
            with mock.patch.object(D, "LIVE", None), self.assertRaises(C.PslError), redirect_stderr(io.StringIO()):
                self.run_cmd(d, gpu="venus")
