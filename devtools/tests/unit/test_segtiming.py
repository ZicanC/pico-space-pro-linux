"""simulator/interactive/segtiming.py: the M5.11 profile report, from synthetic records with known answers."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

_SRC = Path(__file__).resolve().parents[3] / "simulator" / "interactive" / "segtiming.py"
_spec = importlib.util.spec_from_file_location("segtiming", _SRC)
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)

MS = 1000000
G0 = 500 * 1000 * MS          # guest clock at the start
OFF = 7 * 1000 * MS           # guest = host + OFF (+ delivery)
H0 = G0 - OFF


def varint(v):
    if v < 0:
        v += 1 << 64
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def msg(fields):
    out = b""
    for num, val in fields.items():
        if isinstance(val, bytes):
            out += varint(num << 3 | 2) + varint(len(val)) + val
        else:
            out += varint(num << 3) + varint(val)
    return out


def record(tag, fields):
    body = msg({tag: msg(fields)})
    return varint(len(body)) + body


STAGE_COLS = ",".join(s + "_ns" for s in S.STAGES)


class Run:
    """Ten compositor frames 250 ms apart; the model takes each 40 ms after Monado's GPU finished,
    spends 30 ms on it (unfold 20 ms, stash 5 ms); frame 6 never reaches the model; one duplicate
    update of frame 3. One injection at frame 7's time; frame 8 is the first changed frame."""

    def __init__(self, d):
        self.d = Path(d)
        marks, rows, mrec = [], [], []
        mrec.append(record(1, {1: 1, 2: 2}))
        seq = 0
        for n in range(1, 11):
            g_mark = G0 + n * 250 * MS
            g_done = g_mark + 100 * MS
            marks.append("[%6d.%06d] host monado-service[1]: PSL frame mark: frame %d bytes 00 target 1x1"
                         % (g_mark // 10**9, (g_mark % 10**9) // 1000, n))
            # app frame n: begin 60 ms before the mark, delivered 10 ms before it
            mrec.append(record(2, {1: 1, 2: n, 11: g_mark - 60 * MS, 12: g_mark - 10 * MS, 14: 0}))
            mrec.append(record(3, {1: 1, 2: n, 3: 100 + n, 4: g_mark - 5 * MS}))
            mrec.append(record(5, {1: 100 + n, 2: g_mark + 20 * MS, 3: g_mark + 90 * MS, 4: g_done}))
            if n == 6:
                continue
            t_in = g_done - OFF + 40 * MS
            change = 0 if n < 8 else 400000
            stages = {s: 0 for s in S.STAGES}
            stages["unfold"] = 20 * MS
            stages["stash"] = 5 * MS
            rows.append((seq, t_in, t_in + 30 * MS, n, "ok", change if n > 1 else "-", 2, stages))
            seq += 1
            if n == 3:
                rows.append((seq, t_in + 31 * MS, t_in + 32 * MS, 3, "dup", "-", 0, {s: 0 for s in S.STAGES}))
                seq += 1
        lines = ["seq,t_in_ns,t_done_ns,frame,status,change_ppm,eyes," + STAGE_COLS]
        for seq_, a, b, n, st, ch, eyes, stg in rows:
            lines.append("%d,%d,%d,%d,%s,%s,%d,%s" % (seq_, a, b, n, st, ch, eyes,
                                                      ",".join(str(stg[s]) for s in S.STAGES)))
        (self.d / "model-timing.csv").write_text("\n".join(lines) + "\n")
        (self.d / "marks.txt").write_text("\n".join(marks) + "\n")
        (self.d / "monado-metrics.pb").write_bytes(b"".join(mrec) + b"\x05\x12")   # cut-off tail
        # the injection at host time of frame 7's mark - 50 ms; the guest stamps it 0.4 ms later
        t_inj = G0 + 7 * 250 * MS - OFF - 50 * MS
        (self.d / "record.txt").write_text("%d m 2 0 150\n" % (t_inj + OFF + 400000))
        self.t_inj = t_inj
        self.window = (H0, H0 + 4000 * MS)
        (self.d / "inputs.json").write_text(json.dumps({
            "window": list(self.window), "config": {"link": "bypass"},
            "injections": [{"t0": t_inj, "t1": t_inj + 2 * MS, "dx": 150}]}))


class SegtimingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run = Run(self.tmp.name)
        self.r, self.inp = S.load_run(self.tmp.name)
        self.rep = S.analyse(self.r, tuple(self.inp["window"]))

    def tearDown(self):
        self.tmp.cleanup()

    def test_stats(self):
        st = S.stats([4 * MS, 1 * MS, 3 * MS, 2 * MS])
        self.assertEqual(st["n"], 4)
        self.assertEqual(st["median_ms"], 2.5)
        self.assertEqual(st["p95_ms"], 4.0)
        self.assertEqual(st["min_ms"], 1.0)
        self.assertEqual(S.stats([]), {"n": 0})

    def test_parsers(self):
        self.assertEqual(self.r["metrics"]["version"], "1.2")
        self.assertEqual(len(self.r["metrics"]["gpu"]), 10)
        self.assertEqual(len(self.r["metrics"]["session"]), 10)
        self.assertEqual(self.r["marks"][1], G0 + 250 * MS)
        self.assertEqual(len(self.r["model"]), 10)          # 9 frames + 1 duplicate

    def test_offset(self):
        off = self.r["offset"]
        self.assertEqual(off["pairs"], 1)
        self.assertEqual(off["offset_ns"], OFF + 400000)
        self.assertIsNone(off["delay_spread_ns"])             # one match: no spread
        # bracketed from below by the frames (each reaches the model 50 ms after its GPU end)
        c = self.rep["clock"]["offset"]
        self.assertEqual(c["lower_ns"], OFF - 50 * MS)
        self.assertEqual(c["bound_ns"], 50 * MS + 400000)
        self.assertTrue(c["reliable"])
        self.assertEqual(c["drift_ns"], 0)
        md = S.render_md(dict(self.rep, config={"link": "bypass"}))
        self.assertIn("两者之差 50.4 ms", md)
        self.assertIn("无法估计", md)

    def test_offset_drift(self):
        # the guest clock slewed: frames late in the window reach the model "earlier" each bin
        run = copy.deepcopy(self.r)
        for i, r in enumerate(run["model"]):
            r["t_in"] -= i * 4 * MS
        bin_ns, S.DRIFT_BIN_NS = S.DRIFT_BIN_NS, 500 * MS      # the synthetic run is 2.25 s long
        try:
            rep = S.analyse(run, tuple(self.inp["window"]))
        finally:
            S.DRIFT_BIN_NS = bin_ns
        c = rep["clock"]["offset"]
        self.assertFalse(c["reliable"])
        self.assertFalse(rep["segments"]["ap_output"]["reliable"])
        md = S.render_md(dict(rep, config={"link": "dpu"}))
        self.assertIn("跨时钟的段不可靠", md)
        self.assertIn("跨时钟（不可靠，见文末）", md)
        self.assertIsNone(S._ap(rep))

    def test_rates_and_drops(self):
        rep = self.rep
        self.assertEqual(rep["rates"]["composed_fps"], 4.0)
        self.assertEqual(rep["rates"]["model_in_fps"], round(8 / 2.25, 3))  # 9 frames over 1..10
        self.assertEqual(rep["frames"]["composed"], 10)
        self.assertEqual(rep["frames"]["to_model"], 9)
        self.assertEqual(rep["frames"]["composed_not_taken"], [6])
        self.assertEqual(rep["model"]["drops"], {"dup": 1})
        self.assertEqual(rep["model"]["updates_per_taken_frame"], round(10 / 9, 2))

    def test_segments(self):
        seg = self.rep["segments"]
        self.assertEqual(seg["app_submit"]["median_ms"], 50.0)
        self.assertEqual(seg["monado_gpu"]["median_ms"], 70.0)
        self.assertEqual(seg["monado_compose"]["median_ms"], 105.0)
        self.assertEqual(seg["model_unfold"]["median_ms"], 20.0)
        self.assertEqual(seg["model_total"]["median_ms"], 30.0)
        self.assertEqual(seg["model_other"]["median_ms"], 5.0)
        self.assertNotIn("model_camera", seg)
        # from the GPU end (10 ms before Monado's done stamp) to the model: 50 ms, read with an
        # offset 0.4 ms too large
        self.assertAlmostEqual(seg["ap_output"]["median_ms"], 50.4, places=3)

    def test_latency(self):
        lat = self.rep["latency"]
        self.assertEqual(lat["missed"], 0)
        s = lat["samples"][0]
        self.assertEqual(s["frame"], 8)
        t_done8 = G0 + 8 * 250 * MS + 100 * MS - OFF + 70 * MS
        self.assertAlmostEqual(s["host_ms"], (t_done8 - self.run.t_inj) / MS, places=2)
        # injection -> frame 8's mark in the guest, read with the offset (0.4 ms too large)
        self.assertAlmostEqual(s["to_mark_ms"], 299.6, places=2)
        self.assertEqual(lat["to_mark"]["n"], 1)
        self.assertTrue(lat["valid"])

    def test_latency_window(self):
        # an earlier injection with no changed frame before the next one is not detected (it must
        # not be credited with the next injection's response)
        run = dict(self.r)
        early = self.run.t_inj - 1000 * MS
        run["injections"] = [{"t0": early, "t1": early + MS, "dx": 150}] + self.r["injections"]
        lat = S.latency(run, self.r["marks"], None)
        self.assertEqual(lat["missed"], 1)
        self.assertNotIn("host_ms", lat["samples"][0])
        self.assertEqual(lat["samples"][1]["frame"], 8)
        # and nothing past LATENCY_MAX_NS
        late = dict(self.r, injections=[{"t0": self.run.t_inj - S.LATENCY_MAX_NS, "t1": 0, "dx": 150}])
        self.assertEqual(S.latency(late, self.r["marks"], None)["missed"], 1)

    def test_latency_invalid_clock(self):
        run = dict(self.r, clock_check={"before": 1, "model": 5, "after": 2, "same_clock": False})
        rep = S.analyse(run, tuple(self.inp["window"]))
        self.assertFalse(rep["latency"]["valid"])
        md = S.render_md(dict(rep, config={"link": "bypass"}))
        self.assertIn("**无效**", md)
        self.assertNotIn("中位数 %.0f ms" % rep["latency"]["host"]["median_ms"], md)
        self.assertIsNone(S._lat(rep, "median_ms"))

    def test_compare(self):
        a = dict(self.rep, config={"link": "dpu", "qemu_sha256": "aaaa1111bbbb", "smp": 4, "tag": ""})
        b = json.loads(json.dumps(a))
        b["rates"]["composed_fps"] = 2.0
        c = dict(self.rep, config={"link": "dpu", "qemu_sha256": "cccc2222dddd", "smp": 4, "tag": "dfs"})
        md = S.compare([("a", a), ("b", b), ("c", c)])
        rows = [l for l in md.splitlines() if l.startswith("| dpu")]
        self.assertEqual(len(rows), 2)
        self.assertIn("| aaaa1111 | — | — | 4 | 2 | 3 (2–4) |", rows[0])
        self.assertIn("| cccc2222 | dfs | — | 4 | 1 | 4 |", rows[1])
        # the same tag with a different --env is a different group
        e = json.loads(json.dumps(a))
        e["config"]["env"] = ["PICO_SWAN_DFS=0"]
        rows = [l for l in S.compare([("a", a), ("e", e)]).splitlines() if l.startswith("| dpu")]
        self.assertEqual(len(rows), 2)
        self.assertIn("| PICO_SWAN_DFS=0 |", rows[1])

    def test_compare_median_and_load(self):
        reps = []
        for fps in (5.0, 9.0, 6.0):
            r = json.loads(json.dumps(self.rep))
            r["config"] = {"link": "mr", "qemu_sha256": "eeee", "smp": 4, "tag": "x", "loadavg": [7.0, 7, 7]}
            r["rates"]["composed_fps"] = fps
            reps.append(("r", r))
        reps[0][1]["host_load"] = {"load1_mean": 9.0, "background_cpu_pct": 200.0}
        row = [l for l in S.compare(reps).splitlines() if l.startswith("| mr")][0]
        self.assertIn("| 3 | 6 (5–9) |", row)
        self.assertIn("| 7 (7–9) | 200 |", row)

    # ---- the AP output's anchor (GPU end only when Monado's GPU stamps are in the guest clock)

    def test_anchor_gpu_end(self):
        # the synthetic run is Lavapipe-like: GPU end 90 ms after the mark, 10 ms before Monado's done
        rep = self.rep
        self.assertEqual(rep["ap_anchor"], {"anchor": "gpu_end", "reason": None, "route": None})
        self.assertEqual(rep["segments"]["ap_output"]["anchor"], "gpu_end")
        self.assertEqual(rep["clock"]["anchor"], "gpu_end")
        gc = rep["gpu_clock"]
        self.assertTrue(gc["in_guest_clock"])
        self.assertEqual((gc["frames"], gc["end_after_mark_ms"], gc["done_after_end_ms"], gc["nonpositive_share"]),
                         (10, 90.0, 10.0, 0.0))
        # mark -> model on every route: 140 ms (mark +100 done, +40 to the model), offset 0.4 ms too large
        self.assertAlmostEqual(rep["segments"]["mark_to_model"]["median_ms"], 140.4, places=3)
        self.assertNotIn("reliable", rep["segments"]["monado_gpu"])
        md = S.render_md(dict(rep, config={"link": "bypass"}))
        self.assertIn("AP 输出（Monado GPU 结束", md)
        self.assertIn("帧号日志 → 模型收到", md)
        self.assertNotIn("起点是帧号日志", md)
        self.assertIn("客体 GPU 结束 → 模型收到", md)

    def _mark_anchored(self, rep, why):
        seg = rep["segments"]
        self.assertEqual(rep["ap_anchor"]["anchor"], "frame_mark")
        self.assertEqual(rep["ap_anchor"]["reason"], why)
        self.assertEqual(seg["ap_output"]["anchor"], "frame_mark")
        self.assertAlmostEqual(seg["ap_output"]["median_ms"], 140.4, places=3)
        self.assertEqual(seg["ap_output"]["median_ms"], seg["mark_to_model"]["median_ms"])
        # the lower bound comes from the marks: each frame reaches the model 140 ms after its mark
        c = rep["clock"]["offset"]
        self.assertEqual(c["lower_ns"], OFF - 140 * MS)
        self.assertEqual(c["bound_ns"], 140 * MS + 400000)
        self.assertTrue(c["reliable"])
        md = S.render_md(dict(rep, config={"link": "bypass"}))
        self.assertIn(S.AP_MARK_LABEL, md)
        self.assertNotIn("帧号日志 → 模型收到（Monado 开始画这一帧", md)    # not twice
        self.assertIn("起点是帧号日志", md)
        self.assertIn("客体的帧号日志 → 模型收到", md)
        return md

    def test_anchor_venus_route(self):
        # Venus: the mark even when the stamps happen to look consistent
        run = dict(self.r, gpu="venus")
        rep = S.analyse(run, tuple(self.inp["window"]))
        self.assertTrue(rep["gpu_clock"]["in_guest_clock"])
        md = self._mark_anchored(rep, "venus")
        self.assertIn("Venus 路线", md)
        self.assertNotIn("reliable", rep["segments"]["monado_gpu"])

    def test_anchor_gpu_clock_mismatch(self):
        # half the frames: GPU end 20 ms before the mark (before the GPU start): not the guest clock
        run = copy.deepcopy(self.r)
        for g in run["metrics"]["gpu"]:
            if g["frame_id"] % 2 == 0:
                g["gpu_end_ns"] = g["gpu_start_ns"] - 40 * MS
        rep = S.analyse(run, tuple(self.inp["window"]))
        gc = rep["gpu_clock"]
        self.assertFalse(gc["in_guest_clock"])
        self.assertEqual(gc["nonpositive_share"], 0.5)
        md = self._mark_anchored(rep, "gpu_clock")
        self.assertFalse(rep["segments"]["monado_gpu"]["reliable"])
        self.assertIn("GPU 执行那一行混了两个时钟", md)
        self.assertIn("GPU 时长不为正的帧占 50%", md)
        self.assertIsNone(S._seg(rep, "monado_gpu"))
        # one frame in twenty-five (<= GPU_CLOCK_BAD_SHARE) is noise, not a different clock
        gm = {n: {"gpu_start_ns": 2, "gpu_end_ns": 5 if n else 1, "when_ns": 6} for n in range(25)}
        gc = S.gpu_clock({n: 1 for n in range(25)}, gm)
        self.assertEqual(gc["nonpositive_share"], 0.04)
        self.assertTrue(gc["in_guest_clock"])
        gm[1]["gpu_end_ns"] = 1
        self.assertFalse(S.gpu_clock({n: 1 for n in range(25)}, gm)["in_guest_clock"])

    def test_anchor_gpu_end_before_mark(self):
        # every GPU end before its mark (positive durations): still not the guest clock
        run = copy.deepcopy(self.r)
        for g in run["metrics"]["gpu"]:
            g["gpu_start_ns"] -= 200 * MS
            g["gpu_end_ns"] -= 200 * MS
        rep = S.analyse(run, tuple(self.inp["window"]))
        self.assertLess(rep["gpu_clock"]["end_after_mark_ms"], 0)
        self.assertEqual(rep["gpu_clock"]["nonpositive_share"], 0.0)
        self._mark_anchored(rep, "gpu_clock")

    def test_anchor_no_gpu_timestamps(self):
        # without GPU records the AP output is still reported, from the marks
        run = copy.deepcopy(self.r)
        run["metrics"]["gpu"] = []
        rep = S.analyse(run, tuple(self.inp["window"]))
        self.assertIsNone(rep["gpu_clock"])
        self.assertFalse(rep["monado_gpu_timestamps"])
        self._mark_anchored(rep, "no_gpu_timestamps")

    def test_ap_anchor_choice(self):
        good = {"in_guest_clock": True}
        self.assertEqual(S.ap_anchor(good, "lvp"), ("gpu_end", None))
        self.assertEqual(S.ap_anchor(good, None), ("gpu_end", None))
        self.assertEqual(S.ap_anchor(good, "venus"), ("frame_mark", "venus"))
        self.assertEqual(S.ap_anchor({"in_guest_clock": False}, "lvp"), ("frame_mark", "gpu_clock"))
        self.assertEqual(S.ap_anchor(None, "lvp"), ("frame_mark", "no_gpu_timestamps"))

    def test_gpu_route(self):
        d = Path(self.tmp.name)
        self.assertIsNone(self.r["gpu"])
        inp = json.loads((d / "inputs.json").read_text())
        inp["config"]["gpu_route"] = "lvp"
        (d / "inputs.json").write_text(json.dumps(inp))
        self.assertEqual(S.load_run(d)[0]["gpu"], "lvp")
        (d / "gpu-check.json").write_text(json.dumps({"gpu": "venus", "ok": True}))   # profile-gpu.py's verdict wins
        run, _ = S.load_run(d)
        self.assertEqual(run["gpu"], "venus")
        rep = S.rebuild(d)
        self.assertEqual(rep["ap_anchor"]["anchor"], "frame_mark")
        self.assertEqual(rep["config"]["gpu_route"], "lvp")

    def test_compare_anchor(self):
        old = json.loads(json.dumps(self.rep))
        del old["segments"]["ap_output"]["anchor"]             # a report from before the anchor was recorded
        del old["segments"]["mark_to_model"]
        ven = S.analyse(dict(self.r, gpu="venus"), tuple(self.inp["window"]))
        for r, tag in ((old, "old"), (ven, "ven")):
            r["config"] = {"link": "mr", "qemu_sha256": "ffff", "smp": 4, "tag": tag}
        mixed = json.loads(json.dumps(ven))
        mixed["config"]["tag"] = "old"
        md = S.compare([("o", old), ("v", ven), ("m", mixed)])
        head = md.splitlines()[0].split(" | ")
        ia, im = head.index("AP 起点"), head.index("帧号→模型 ms")
        rows = {l.split(" | ")[2]: l.split(" | ") for l in md.splitlines() if l.startswith("| mr")}
        self.assertEqual(rows["ven"][ia], "帧号日志")
        self.assertEqual(rows["ven"][im], "140")
        self.assertEqual(rows["old"][ia], "混合")
        self.assertEqual(rows["old"][im], "140")                # only the new report has it
        self.assertIn("帧号日志起算的包含 Monado 合成", md)

    def test_cli_rebuild_json(self):
        import subprocess
        import sys
        out = Path(self.tmp.name) / "rebuilt.json"
        r = subprocess.run([sys.executable, str(_SRC), self.tmp.name, "--json", str(out)], capture_output=True,
                           text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("AP 输出", r.stdout)
        self.assertEqual(json.loads(out.read_text())["ap_anchor"]["anchor"], "gpu_end")
        (Path(self.tmp.name) / "report.json").write_text("{}")      # a stale saved report: --rebuild ignores it
        r = subprocess.run([sys.executable, str(_SRC), "compare", "--rebuild", self.tmp.name], capture_output=True,
                           text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("| GPU 结束 |", r.stdout)

    def test_host_load(self):
        samples = [{"mono_ns": t, "load": [l, 0, 0], "top": [[300.0, "qemu-system-aarch64"], [b, "fileproviderd"], [20.0, "node"]]}
                   for t, l, b in ((5, 1.0, 0.0), (10, 8.0, 100.0), (20, 10.0, 180.0), (40, 2.0, 0.0))]
        h = S.host_load(samples, (10, 20))
        self.assertEqual(h["samples"], 2)
        self.assertEqual(h["load1_mean"], 9.0)
        self.assertEqual(h["background_cpu_pct"], 160.0)
        self.assertEqual(h["top"][0], ["fileproviderd", 140.0])
        self.assertEqual(S.host_load(samples, (11, 12))["samples"], 1)
        self.assertIsNone(S.host_load([], (0, 1)))

    def test_markdown(self):
        rep = dict(self.rep, config={"link": "bypass", "smp": 4})
        md = S.render_md(rep)
        self.assertIn("Vivian 解码", md)
        self.assertIn("| 4.0 |", md)
        self.assertIn("AP 输出", md)
        rep["host_load"] = {"load1_mean": 8.5, "background_cpu_pct": 210.0, "top": [["fileproviderd", 150.0]],
                            "samples": 7}
        self.assertIn("宿主背景负载 | 1 分钟负载 8.5；QEMU 以外的进程 210.0% CPU（fileproviderd 150.0%", S.render_md(rep))


if __name__ == "__main__":
    unittest.main()
