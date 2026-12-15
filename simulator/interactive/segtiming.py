#!/usr/bin/env python3
"""Segment timing of the full-mode display chain (M5.11): parse what a profile run collected, report.

    segtiming.py <run dir> [--json <file>]
                                 rebuild report.md from a saved run (simulator/out/interactive/profile/…),
                                 printed; --json also writes the rebuilt report dict there
    segtiming.py compare [--rebuild] <run dir>...
                                 one table over several runs: grouped by link, model build and tag,
                                 mean and spread of each figure across the rounds of a group
                                 (--rebuild: from each run's records instead of its saved report.json)

launch.py profile runs the simulator headless and collects four records; this module only reads
them (no QEMU, no guest), so the same report can be rebuilt from a saved run directory:

    model-timing.csv     the Vivian model's frame-timing ring (stages/stageB/qemu/overlay/hw/misc/
                         vivian/vivian-timing.h): one row per input frame offered to the frame tap,
                         host CLOCK_MONOTONIC, per-stage durations, a change measure of the frame
    monado-metrics.pb    Monado's own metrics file (XRT_METRICS_FILE, src/xrt/auxiliary/util/
                         u_metrics.c): app frames (begin, delivered), which app frame each
                         compositor frame used, compositor GPU start/end; guest CLOCK_MONOTONIC
    marks.txt            Monado's "PSL frame mark: frame N" journal lines (guest CLOCK_MONOTONIC):
                         ties compositor frames to the frame numbers the model reads in the pixels
    record.txt           the input bridge's events (guest CLOCK_MONOTONIC of each evdev event)
    inputs.json          what the host injected and when (host CLOCK_MONOTONIC)

Two clocks. The model's records and the injections share the host's CLOCK_MONOTONIC (launch.py
checks that against the model's "timing now"); Monado, the marks and the bridge use the guest's.
Segments are reported inside one clock where they can be. The ones that cross (the AP output:
Monado done -> the model has the frame) use an offset bracketed from both directions: the guest
stamps each injected mouse event after the host sent it, so min(guest stamp - host send) bounds
guest - host from above; the model receives each frame after its anchor (below), so
max(anchor - model receive) bounds it from below. The offset used is the upper bound; the
bracket's width bounds the error of every cross-clock value (each is too long by at most that
much) - provided the offset stays put and the anchor stamps are tight. A crossed bracket,
or a lower bound that moves across the window, says one of those does not hold: the cross-clock
values are then marked unreliable. Input-to-panel latency needs no offset: injection and eye output are both on the host
clock (valid only when launch.py's clock check passed).

The AP output's anchor (the guest-side start of the segment) is Monado's GPU end timestamp only
when those timestamps are in the guest clock: Lavapipe stamps them on a guest CPU thread, so a
frame's GPU end lies after its frame mark and before Monado's done stamp, and GPU durations are
positive. Venus takes them from the host GPU (VK_EXT_calibrated_timestamps through virtio-gpu):
GPU end lands before the frame mark, durations are negative (docs/simulator/gpu-venus.md 8.6).
On Venus, on a run whose timestamps fail that check, and without GPU timestamps, the anchor is
the frame mark instead (guest CPU clock; journald's receive time of Monado's log line, logged
while the frame's commands are recorded): the segment then also holds Monado's compositing and
is longer than the true AP output. report.json names the anchor (segments.ap_output.anchor,
ap_anchor); "mark_to_model" (frame mark -> model) is reported on every route, one definition
for comparing routes.

Python 3.9 standard library only.
"""
import json
from pathlib import Path

CHANGE_PPM = 5000            # a frame "shows the input" when >= 0.5 % of the thumbnail changed
LATENCY_MAX_NS = 5 * 10**9   # an injection's response must come within this and before the next injection
MIN_SPREAD_PAIRS = 3         # fewer matched injections: no delivery-delay spread
DRIFT_BIN_NS = 10 * 10**9    # the lower bound is also taken per bin of the window, to see the offset move
DRIFT_MAX_NS = 10 * 10**6    # more movement than this (or a crossed bracket): cross-clock segments unreliable
GPU_CLOCK_BAD_SHARE = 0.05   # more frames than this with GPU end <= GPU start: the GPU stamps are not in the guest clock
STAGES = ("tap_copy", "tap_mark", "hash", "files", "preview", "thumb", "unfold", "alpha_unfold",
          "camera", "blend", "screen", "eye_mark", "stash", "inject_copy")


# ------------------------------------------------------------------ statistics

def stats(values):
    """Milliseconds from nanoseconds: n, median, p95 (nearest rank), mean, min, max."""
    v = sorted(x for x in values if x is not None)
    if not v:
        return {"n": 0}
    n = len(v)

    def rank(p):
        return v[min(n - 1, max(0, -(-p * n // 100) - 1))]
    med = v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2
    return {"n": n, "median_ms": round(med / 1e6, 3), "p95_ms": round(rank(95) / 1e6, 3),
            "mean_ms": round(sum(v) / n / 1e6, 3), "min_ms": round(v[0] / 1e6, 3),
            "max_ms": round(v[-1] / 1e6, 3)}


# ------------------------------------------------------------------ parsers

def parse_model_csv(path):
    rows = []
    lines = Path(path).read_text().splitlines()
    if not lines:
        return rows
    head = lines[0].split(",")
    for line in lines[1:]:
        cells = line.split(",")
        if len(cells) != len(head):
            continue
        r = dict(zip(head, cells))
        out = {"seq": int(r["seq"]), "t_in": int(r["t_in_ns"]), "t_done": int(r["t_done_ns"]),
               "frame": int(r["frame"]), "status": r["status"], "eyes": int(r["eyes"]),
               "change_ppm": None if r["change_ppm"] == "-" else int(r["change_ppm"])}
        for s in STAGES:
            out[s] = int(r.get(s + "_ns", "0") or 0)
        rows.append(out)
    return rows


def _varint(buf, i):
    shift = val = 0
    while True:
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not b & 0x80:
            return val, i
        shift += 7


def _fields(buf):
    """Protobuf wire format: {field number: value} of one message (varints and sub-messages)."""
    out = {}
    i = 0
    while i < len(buf):
        key, i = _varint(buf, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            val, i = _varint(buf, i)
        elif wt == 2:
            ln, i = _varint(buf, i)
            val = buf[i:i + ln]
            i += ln
        elif wt == 1:
            val = int.from_bytes(buf[i:i + 8], "little")
            i += 8
        elif wt == 5:
            val = int.from_bytes(buf[i:i + 4], "little")
            i += 4
        else:
            raise ValueError("wire type %d" % wt)
        out[num] = val
    return out


def _s64(v):
    return v - (1 << 64) if v >= 1 << 63 else v


# field numbers from monado_metrics.pb.h (Monado v25.1.0)
_SESSION = {1: "session_id", 2: "frame_id", 3: "predicted_frame_time_ns", 4: "predicted_wake_up_time_ns",
            5: "predicted_gpu_done_time_ns", 6: "predicted_display_time_ns", 7: "predicted_display_period_ns",
            8: "display_time_ns", 9: "when_predicted_ns", 10: "when_wait_woke_ns", 11: "when_begin_ns",
            12: "when_delivered_ns", 13: "when_gpu_done_ns", 14: "discarded"}
_USED = {1: "session_id", 2: "session_frame_id", 3: "system_frame_id", 4: "when_ns"}
_SYSFRAME = {1: "frame_id", 2: "predicted_display_time_ns", 3: "predicted_display_period_ns",
             4: "desired_present_time_ns", 5: "wake_up_time_ns", 6: "present_slop_ns"}
_GPU = {1: "frame_id", 2: "gpu_start_ns", 3: "gpu_end_ns", 4: "when_ns"}
_RECORDS = {2: ("session", _SESSION), 3: ("used", _USED), 4: ("system_frame", _SYSFRAME),
            5: ("gpu", _GPU)}
_SIGNED = {"session_id", "frame_id", "session_frame_id", "system_frame_id"}


def parse_metrics(path):
    """Monado's metrics file: a stream of length-delimited Record messages (pb_encode_submessage)."""
    out = {"version": None, "session": [], "used": [], "system_frame": [], "gpu": []}
    try:
        buf = Path(path).read_bytes()
    except OSError:
        return out
    i = 0
    while i < len(buf):
        try:
            ln, j = _varint(buf, i)
        except IndexError:
            break
        if j + ln > len(buf):
            break                      # the last record was cut off while the file was copied
        rec = _fields(buf[j:j + ln])
        i = j + ln
        if 1 in rec:
            v = _fields(rec[1])
            out["version"] = "%d.%d" % (v.get(1, 0), v.get(2, 0))
        for tag, (name, names) in _RECORDS.items():
            if tag in rec:
                f = _fields(rec[tag])
                out[name].append({k: (_s64(f.get(n, 0)) if k in _SIGNED else f.get(n, 0))
                                  for n, k in names.items()})
    return out


def parse_marks(path):
    """'[  123.456789] ... PSL frame mark: frame N ...' -> {N: guest ns} (first line per number)."""
    out = {}
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        if "PSL frame mark: frame " not in line or not line.startswith("["):
            continue
        try:
            sec = line[1:line.index("]")].strip()
            n = int(line.split("PSL frame mark: frame ", 1)[1].split()[0])
        except ValueError:
            continue
        whole, _, frac = sec.partition(".")
        out.setdefault(n, int(whole) * 1000000000 + int((frac + "000000000")[:9]))
    return out


def parse_record(path):
    """The bridge's record.txt: (guest ns, 'k'|'m', type, code, value) per line."""
    out = []
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        p = line.split()
        if len(p) == 5 and p[0].isdigit():
            out.append((int(p[0]), p[1], int(p[2]), int(p[3]), int(p[4])))
    return out


# ------------------------------------------------------------------ clocks

def clock_offset(injections, events):
    """guest - host offset from the injections: each injected relative X motion (host send window
    [t0, t1]) against the bridge's REL_X events, matched in order after the first injection.
    Returns {offset_ns (an upper bound of guest - host), delay_spread_ns (None with fewer than
    MIN_SPREAD_PAIRS matches), pairs, qmp_rtt_ms} or None. analyse() adds the lower bound."""
    rel = [e for e in events if e[1] == "m" and e[2] == 2 and e[3] == 0]
    inj = [x for x in injections if x.get("dx")]
    if not rel or not inj:
        return None
    pairs = []
    k = 0
    for x in inj:
        # the event with the injected value, the first one not used yet
        while k < len(rel) and rel[k][4] != x["dx"]:
            k += 1
        if k >= len(rel):
            break
        pairs.append((rel[k][0] - x["t0"], x["t1"] - x["t0"]))
        k += 1
    if not pairs:
        return None
    d = [p[0] for p in pairs]
    return {"offset_ns": min(d), "delay_spread_ns": max(d) - min(d) if len(d) >= MIN_SPREAD_PAIRS else None,
            "pairs": len(pairs),
            "qmp_rtt_ms": stats([p[1] for p in pairs])}


# ------------------------------------------------------------------ the report

def _gpu_by_mark(marks, gpu):
    """Compositor frame of each mark: the first GPU record finished at or after the mark was logged
    (the mark is drawn while the frame's commands are recorded; the GPU record comes after the
    queue went idle, before the next frame starts)."""
    g = sorted(gpu, key=lambda r: r["when_ns"])
    out = {}
    j = 0
    for n, t in sorted(marks.items(), key=lambda kv: kv[1]):
        while j < len(g) and g[j]["when_ns"] < t:
            j += 1
        if j < len(g):
            out[n] = g[j]
    return out


def gpu_clock(marks, gm):
    """Are Monado's GPU start/end stamps in the guest clock (the frame marks' and Monado's when_ns)?
    marks: {frame: guest ns}; gm: _gpu_by_mark(). In that clock a frame's GPU end comes after its
    mark, before Monado's done stamp (written once the queue went idle) and after its GPU start.
    None without GPU records that carry both stamps."""
    rows = [(marks[n], g) for n, g in gm.items() if g["gpu_end_ns"] and g["gpu_start_ns"]]
    if not rows:
        return None
    em = _median([g["gpu_end_ns"] - t for t, g in rows])
    de = _median([g["when_ns"] - g["gpu_end_ns"] for t, g in rows])
    bad = sum(1 for _, g in rows if g["gpu_end_ns"] <= g["gpu_start_ns"]) / len(rows)
    return {"frames": len(rows), "end_after_mark_ms": round(em / 1e6, 3), "done_after_end_ms": round(de / 1e6, 3),
            "nonpositive_share": round(bad, 3),
            "in_guest_clock": em >= 0 and de >= 0 and bad <= GPU_CLOCK_BAD_SHARE}


def ap_anchor(gc, route):
    """The AP output's guest-side start: ("gpu_end", None) when the GPU stamps are usable, else
    ("frame_mark", why): "venus" (the route says the stamps come from the host GPU), "gpu_clock"
    (gpu_clock() failed), "no_gpu_timestamps"."""
    if gc is None:
        return "frame_mark", "no_gpu_timestamps"
    if route == "venus":
        return "frame_mark", "venus"
    if not gc["in_guest_clock"]:
        return "frame_mark", "gpu_clock"
    return "gpu_end", None


def analyse(run, window):
    """run: parsed records {model, metrics, marks, record, injections, clock_check, gpu (the GPU
    route if known: "venus", "lvp" or None)}; window: (t0, t1) host ns of the steady measurement.
    Returns the report dict."""
    model, met, marks = run["model"], run["metrics"], run["marks"]
    t0, t1 = window
    rep = {"window_s": round((t1 - t0) / 1e9, 1)}
    inwin = [r for r in model if t0 <= r["t_in"] <= t1]
    taken = [r for r in inwin if r["status"] == "ok"]
    span_in = (taken[-1]["t_in"] - taken[0]["t_in"]) if len(taken) > 1 else 0
    span_out = (taken[-1]["t_done"] - taken[0]["t_done"]) if len(taken) > 1 else 0
    pairs = sum(1 for r in taken if r["eyes"] >= 2)
    nums = sorted({r["frame"] for r in taken if r["frame"] >= 0})
    rep["model"] = {"offers": len(inwin), "taken": len(taken),
                    "drops": _count(r["status"] for r in inwin if r["status"] != "ok"),
                    "eye_frames": sum(r["eyes"] for r in taken),
                    "updates_per_taken_frame": round(len(inwin) / len(taken), 2) if taken else None}
    # intervals between the first and the last frame of the window, so a run is not credited with
    # the time before its first frame (a rate of n frames is n - 1 intervals)
    rep["rates"] = {
        "model_in_fps": round((len(taken) - 1) / (span_in / 1e9), 3) if span_in > 0 else None,
        "eye_pairs_per_s": round((pairs - 1) / (span_out / 1e9), 3) if span_out > 0 and pairs > 1 else None}
    # Monado's frames inside the same frame-number range
    if nums:
        lo, hi = nums[0], nums[-1]
        mk = {n: t for n, t in marks.items() if lo <= n <= hi}
        rep["frames"] = {"first": lo, "last": hi, "composed": len(mk), "to_model": len(nums),
                         "composed_not_taken": sorted(set(mk) - set(nums))[:50],
                         "composed_not_taken_n": len(set(mk) - set(nums)),
                         "taken_without_two_eyes": sum(1 for r in taken if r["eyes"] < 2)}
        if len(mk) > 1:
            ts = sorted(mk.values())
            rep["rates"]["composed_fps"] = round((len(ts) - 1) / ((ts[-1] - ts[0]) / 1e9), 3)
            rep["segments_interval"] = {"monado_frame_interval": stats([b - a for a, b in zip(ts, ts[1:])]),
                                        "model_frame_interval": stats([b["t_in"] - a["t_in"]
                                                                       for a, b in zip(taken, taken[1:])])}
        g_lo, g_hi = min(mk.values()) if mk else None, max(mk.values()) if mk else None
    else:
        mk, g_lo, g_hi = {}, None, None
    seg = {}
    # guest: the app (psl-spaced) and the compositor
    if g_lo is not None:
        ses = [s for s in met["session"] if g_lo <= s["when_delivered_ns"] <= g_hi + 10**9]
        seg["app_submit"] = stats([s["when_delivered_ns"] - s["when_begin_ns"] for s in ses
                                   if s["when_delivered_ns"] and s["when_begin_ns"]])
        seg["app_gpu_after_submit"] = stats([s["when_gpu_done_ns"] - s["when_delivered_ns"] for s in ses
                                             if s["when_gpu_done_ns"] > s["when_delivered_ns"] > 0])
        rep["app"] = {"frames": len(ses), "discarded": sum(1 for s in ses if s["discarded"])}
        if len(ses) > 1:
            d = sorted(s["when_delivered_ns"] for s in ses)
            rep["rates"]["app_fps"] = round((len(d) - 1) / ((d[-1] - d[0]) / 1e9), 3)
    gm = _gpu_by_mark(mk, met["gpu"])
    used = {}
    for u in met["used"]:
        used.setdefault(u["system_frame_id"], u)
    if gm:
        seg["monado_gpu"] = stats([g["gpu_end_ns"] - g["gpu_start_ns"] for g in gm.values()
                                   if g["gpu_end_ns"] > g["gpu_start_ns"]])
        seg["monado_compose"] = stats([g["when_ns"] - used[g["frame_id"]]["when_ns"] for g in gm.values()
                                       if g["frame_id"] in used and g["when_ns"] > used[g["frame_id"]]["when_ns"]])
        seg["monado_mark_to_done"] = stats([g["when_ns"] - mk[n] for n, g in gm.items()])
    rep["monado_gpu_timestamps"] = bool(met["gpu"])
    gc = gpu_clock(mk, gm)
    anchor, why = ap_anchor(gc, run.get("gpu"))
    rep["gpu_clock"] = gc
    rep["ap_anchor"] = {"anchor": anchor, "reason": why, "route": run.get("gpu")}
    if gc and not gc["in_guest_clock"] and seg.get("monado_gpu", {}).get("n"):
        seg["monado_gpu"]["reliable"] = False          # the durations mix two clocks
    # the crossing: Monado done (guest) -> the model has the frame (host)
    off = run.get("offset")
    rep["clock"] = {"offset": off, "check": run.get("clock_check"), "anchor": anchor}
    if off and mk:
        first = {}
        for r in inwin:                     # first offer of each frame number, accepted or not
            first.setdefault(r["frame"], r)
        by_mark = [(mk[n], first[n]["t_in"]) for n in mk if n in first]
        if anchor == "gpu_end":
            # from the GPU's own end timestamp: Monado writes when_ns only after the queue went idle,
            # which is after it presented, so the frame can reach the model before when_ns
            cross = [(g["gpu_end_ns"], first[n]["t_in"]) for n, g in gm.items() if n in first and g["gpu_end_ns"]]
        else:
            cross = by_mark
        if cross:
            lo = max(ge - ti for ge, ti in cross)      # no frame reaches the model before its anchor
            bins = {}
            for ge, ti in cross:
                b = (ti - t0) // DRIFT_BIN_NS
                bins[b] = max(bins.get(b, ge - ti), ge - ti)
            drift = max(bins.values()) - min(bins.values())
            ok = off["offset_ns"] >= lo and drift <= DRIFT_MAX_NS
            off = dict(off, lower_ns=lo, bound_ns=off["offset_ns"] - lo, drift_ns=drift, reliable=ok,
                       lower_by_bin_ms=[round((off["offset_ns"] - bins[b]) / 1e6, 1) for b in sorted(bins)])
            rep["clock"]["offset"] = off
            seg["ap_output"] = stats([ti - (ge - off["offset_ns"]) for ge, ti in cross])
            seg["ap_output"].update(reliable=ok, anchor=anchor)
            # the same crossing from the frame mark on every route (one definition across routes)
            seg["mark_to_model"] = stats([ti - (tm - off["offset_ns"]) for tm, ti in by_mark])
            seg["mark_to_model"]["reliable"] = ok
    # host: the model, per accepted frame (both eyes summed)
    for s in STAGES:
        vals = [r[s] for r in taken]
        if any(vals):
            seg["model_" + s] = stats(vals)
    seg["model_total"] = stats([r["t_done"] - r["t_in"] for r in taken])
    seg["model_other"] = stats([r["t_done"] - r["t_in"] - sum(r[s] for s in STAGES) for r in taken])
    rep["segments"] = seg
    rep["latency"] = latency(run, marks, off)
    return rep


def latency(run, marks, off):
    """Per injection: the first accepted frame after it whose thumbnail changed by CHANGE_PPM or
    more, received before the next injection and within LATENCY_MAX_NS (later: not detected);
    host latency = that frame's eye output (record end) - the injection's send time. marks: all
    of the run's frame marks (the injections come after the steady window)."""
    model = [r for r in run["model"] if r["status"] == "ok"]
    inj = run["injections"]
    cc = run.get("clock_check")
    out = []
    for i, x in enumerate(inj):
        end = x["t0"] + LATENCY_MAX_NS
        if i + 1 < len(inj):
            end = min(end, inj[i + 1]["t0"])
        hit = next((r for r in model if x["t0"] < r["t_in"] < end and (r["change_ppm"] or 0) >= CHANGE_PPM),
                   None)
        row = {"t0": x["t0"], "dx": x.get("dx"), "frame": hit["frame"] if hit else None}
        if hit:
            row["host_ms"] = round((hit["t_done"] - x["t0"]) / 1e6, 2)
            row["to_tap_ms"] = round((hit["t_in"] - x["t0"]) / 1e6, 2)
            if off and hit["frame"] in marks:
                row["to_mark_ms"] = round((marks[hit["frame"]] - off["offset_ns"] - x["t0"]) / 1e6, 2)
        out.append(row)
    vals = [r["host_ms"] * 1e6 for r in out if "host_ms" in r]
    tm = [r["to_mark_ms"] * 1e6 for r in out if "to_mark_ms" in r]
    return {"samples": out, "host": stats(vals), "missed": sum(1 for r in out if "host_ms" not in r),
            "to_mark": stats(tm) if tm else None, "threshold_ppm": CHANGE_PPM,
            "max_ms": LATENCY_MAX_NS // 10**6,
            "valid": not cc or bool(cc.get("same_clock"))}


def _count(it):
    out = {}
    for k in it:
        out[k] = out.get(k, 0) + 1
    return out


# ------------------------------------------------------------------ text

LABELS = [
    ("app_submit", "应用提交（psl-spaced：xrBeginFrame → xrEndFrame）", "客体"),
    ("app_gpu_after_submit", "应用提交后 GPU 完成", "客体"),
    ("monado_compose", "Monado 合成（取应用帧 → GPU 完成，含 DFS 网格、帧号带）", "客体"),
    ("monado_gpu", "其中 GPU 执行（Monado 记下的 GPU 起止时间戳）", "客体"),
    ("monado_mark_to_done", "帧号日志 → GPU 完成", "客体"),
    ("ap_output", "AP 输出（Monado GPU 结束 → 模型收到这一帧：呈现、sway 合成、virtio-gpu）", "跨时钟"),
    ("mark_to_model", "帧号日志 → 模型收到（Monado 开始画这一帧 → 取帧点拿到，各 GPU 路线同一个定义）", "跨时钟"),
    ("model_tap_copy", "取帧拷贝（显示面 → RGB）", "宿主"),
    ("model_tap_mark", "认帧（帧号带解码）", "宿主"),
    ("model_unfold", "Vivian 解码（DFS 展开 / bypass 裁切，两眼）", "宿主"),
    ("model_alpha_unfold", "Alpha 半幅展开（两眼）", "宿主"),
    ("model_camera", "相机重投影（两眼）", "宿主"),
    ("model_blend", "Alpha 混合（两眼）", "宿主"),
    ("model_screen", "屏端校正（两眼）", "宿主"),
    ("model_eye_mark", "眼帧号带", "宿主"),
    ("model_stash", "帧拷贝：留给“旧帧”故障的整帧副本", "宿主"),
    ("model_inject_copy", "帧拷贝：frame-inject=replay 的副本", "宿主"),
    ("model_preview", "预览缩放", "宿主"),
    ("model_hash", "sha256", "宿主"),
    ("model_files", "证据表 / PPM 落盘", "宿主"),
    ("model_thumb", "计时自身的缩略图", "宿主"),
    ("model_other", "模型其他（转写、簿记）", "宿主"),
    ("model_total", "模型合计（收到 → 两眼输出）", "宿主"),
]
AP_MARK_LABEL = "AP 输出，起点用帧号日志（Monado 开始画这一帧 → 模型收到；含 Monado 合成，比真正的 AP 输出长，见文末）"
ANCHOR_WHY = {"venus": "Venus 路线：Monado 的 GPU 时间戳取自宿主 GPU，不在客体时钟里",
              "gpu_clock": "Monado 的 GPU 时间戳不在客体时钟里",
              "no_gpu_timestamps": "Monado 没有写 GPU 时间戳"}


def render_md(rep):
    L = []
    cfg = rep.get("config", {})
    L.append("# 分段计时：%s" % cfg.get("link", "?"))
    L.append("")
    L.append("| 项目 | 值 |")
    L.append("|---|---|")
    for k in ("link", "accel", "smp", "mem_mb", "link_size", "refresh_hz_nominal", "qemu_sha256", "commit",
              "env", "started"):
        if k in cfg:
            L.append("| %s | %s |" % (k, cfg[k]))
    L.append("| 测量窗口 | %s 秒 |" % rep.get("window_s"))
    h = rep.get("host_load")
    if h:
        L.append("| 宿主背景负载 | 1 分钟负载 %s；QEMU 以外的进程 %s%% CPU（%s；窗口内 %s 次采样） |"
                 % (h.get("load1_mean"), h.get("background_cpu_pct"),
                    "、".join("%s %s%%" % (c, p) for c, p in h.get("top", [])), h.get("samples")))
    r = rep.get("rates", {})
    L.append("")
    L.append("## 速率")
    L.append("")
    L.append("| Monado 合成 帧/秒 | 应用提交 帧/秒 | 模型收下 帧/秒 | 左右眼 对/秒 |")
    L.append("|---:|---:|---:|---:|")
    L.append("| %s | %s | %s | %s |" % (r.get("composed_fps"), r.get("app_fps"), r.get("model_in_fps"),
                                      r.get("eye_pairs_per_s")))
    fr, m = rep.get("frames", {}), rep.get("model", {})
    L.append("")
    L.append("帧号 %s–%s：Monado 合成 %s 帧，模型收下 %s 帧，合成了没收下 %s 帧；收下但没有两只眼的 %s 帧；"
             "模型丢弃 %s；应用丢弃 %s 帧；每个收下的帧对应 %s 次显示更新。"
             % (fr.get("first"), fr.get("last"), fr.get("composed"), fr.get("to_model"),
                fr.get("composed_not_taken_n"), fr.get("taken_without_two_eyes"), m.get("drops") or "无",
                rep.get("app", {}).get("discarded"), m.get("updates_per_taken_frame")))
    L.append("")
    L.append("## 分段（毫秒，每帧）")
    L.append("")
    L.append("| 段 | 时钟 | 样本 | 中位数 | P95 | 平均 |")
    L.append("|---|---|---:|---:|---:|---:|")
    seg = rep.get("segments", {})
    mark_anchor = seg.get("ap_output", {}).get("anchor") == "frame_mark"
    for key, label, clk in LABELS:
        s = seg.get(key)
        if not s or not s.get("n"):
            continue
        if key == "mark_to_model" and mark_anchor:
            continue                               # the same numbers as the AP output row
        if key == "ap_output" and mark_anchor:
            label = AP_MARK_LABEL
        if s.get("reliable") is False:
            clk += "（不可靠，见文末）"
        L.append("| %s | %s | %d | %.1f | %.1f | %.1f |" % (label, clk, s["n"], s["median_ms"], s["p95_ms"],
                                                         s["mean_ms"]))
    iv = rep.get("segments_interval", {})
    for key, label in (("monado_frame_interval", "Monado 帧间隔"), ("model_frame_interval", "模型收帧间隔")):
        s = iv.get(key)
        if s and s.get("n"):
            L.append("| %s | — | %d | %.1f | %.1f | %.1f |" % (label, s["n"], s["median_ms"], s["p95_ms"],
                                                             s["mean_ms"]))
    if not rep.get("monado_gpu_timestamps"):
        L.append("")
        L.append("Monado 没有写 GPU 时间戳（Vulkan 驱动没有 VK_EXT_calibrated_timestamps），合成只按帧间隔报告。")
    lat = rep.get("latency", {})
    L.append("")
    L.append("## 输入到画面")
    L.append("")
    h = lat.get("host", {})
    if lat and not lat.get("valid", True):
        L.append("**无效**：模型的计时时钟和注入用的 CLOCK_MONOTONIC 没有通过核对（见 inputs.json 的 clock_check），"
                 "输入到画面不报告。")
    elif h.get("n"):
        L.append("宿主时钟，注入鼠标位移 → 第一帧变化的画面从模型两眼输出：%d 次，中位数 %.0f ms，P95 %.0f ms"
                 "（缩略图变化阈值 %d ppm；要在下一次注入之前、%d ms 之内，否则算没测到；没测到 %d 次）。"
                 % (h["n"], h["median_ms"], h["p95_ms"], lat.get("threshold_ppm"), lat.get("max_ms", 0),
                    lat.get("missed")))
        tm = lat.get("to_mark")
        crossed = (rep.get("clock", {}).get("offset") or {}).get("reliable") is False
        if tm and tm.get("n") and crossed:
            L.append("")
            L.append("注入 → 客体记下帧号这一段跨时钟，这次的时钟差不可靠（见文末），不报告。")
        elif tm and tm.get("n"):
            L.append("")
            L.append("其中注入 → 这一帧在客体里记下帧号（跨时钟，带下面的误差）：中位数 %.0f ms，%d 次。"
                     % (tm["median_ms"], tm["n"]))
        else:
            L.append("")
            L.append("注入 → 客体记下帧号这一段没有算出（没有时钟差或变化帧没有帧号记录），不报告。")
    else:
        L.append("没有测到（%d 次注入都没有在窗口内找到变化的帧）。" % lat.get("missed", 0))
    c = rep.get("clock", {})
    off = c.get("offset")
    mark = c.get("anchor") == "frame_mark"
    lower = "帧号日志" if mark else "GPU 结束"
    L.append("")
    if off and off.get("bound_ns") is not None and not off.get("reliable", True):
        L.append("**跨时钟的段不可靠**：两头夹出的时钟差对不上（窗口内每 %d 秒分段的下限移动 %.1f ms，"
                 "相对注入给出的上限依次为 %s ms；上下限之差 %.1f ms%s）。原因没有查清：可能是两个时钟的关系在测量中变了"
                 "（Venus 下查到过客体时钟相对宿主漂移几百 ppm），也可能是下限用的客体时刻（%s）并不紧。"
                 "AP 输出、帧号日志 → 模型收到和注入 → 帧号不作数；只用一个时钟的各段和输入到画面不受影响。"
                 % (DRIFT_BIN_NS // 10**9, off["drift_ns"] / 1e6, "、".join("%g" % v for v in off["lower_by_bin_ms"]),
                    off["bound_ns"] / 1e6, "，范围交叉" if off["bound_ns"] < 0 else "", lower))
    elif off and off.get("bound_ns") is not None:
        sp = off.get("delay_spread_ns")
        L.append("客体与宿主时钟的差从两头夹出：上限来自 %d 次注入（宿主发出 → 客体记下），下限来自窗口内各帧"
                 "（客体%s → 模型收到）；两者之差 %.1f ms 是跨时钟各段（AP 输出、帧号日志 → 模型收到、注入 → 帧号）的误差上限，"
                 "这些值最多长出这么多。各次注入送达延迟的离散 %s。"
                 % (off["pairs"], "的帧号日志" if mark else " GPU 结束", off["bound_ns"] / 1e6,
                    "%.1f ms" % (sp / 1e6) if sp is not None else "无法估计（匹配不到 %d 次）" % MIN_SPREAD_PAIRS))
    elif off:
        L.append("客体与宿主时钟的差只有上限（%d 次注入），没有帧给出下限：误差无法估计，跨时钟的段只能当上限看。"
                 % off["pairs"])
    else:
        L.append("没有估出客体与宿主时钟的差，跨时钟的段没有报告。")
    a = rep.get("ap_anchor") or {}
    gc = rep.get("gpu_clock")
    if a.get("anchor") == "frame_mark":
        L.append("")
        why = ANCHOR_WHY.get(a.get("reason"), a.get("reason"))
        if gc:
            why += ("（对上帧号的 %d 帧，中位数：GPU 结束 − 帧号日志 %.1f ms，Monado 完成 − GPU 结束 %.1f ms；"
                    "GPU 时长不为正的帧占 %.0f%%）") \
                   % (gc["frames"], gc["end_after_mark_ms"], gc["done_after_end_ms"], 100 * gc["nonpositive_share"])
        L.append("**AP 输出的起点是帧号日志，不是 GPU 结束**：%s。帧号日志是客体 CPU 时钟（journald 收到 Monado 这行日志的时刻，"
                 "Monado 录这一帧的命令时打），所以这一段从 Monado 开始画算起，包含 Monado 合成，比真正的 AP 输出"
                 "（GPU 画完 → 模型收到）长；和 Lavapipe 比，用两边都有的“帧号日志 → 模型收到”。%s"
                 % (why, "GPU 执行那一行混了两个时钟，不作数。"
                    if rep.get("segments", {}).get("monado_gpu", {}).get("reliable") is False else ""))
    return "\n".join(L) + "\n"


def load_run(d):
    d = Path(d)
    inj = json.loads((d / "inputs.json").read_text()) if (d / "inputs.json").is_file() else {}
    run = {"model": parse_model_csv(d / "model-timing.csv") if (d / "model-timing.csv").is_file() else [],
           "metrics": parse_metrics(d / "monado-metrics.pb"),
           "marks": parse_marks(d / "marks.txt"),
           "record": parse_record(d / "record.txt"),
           "injections": inj.get("injections", []),
           "clock_check": inj.get("clock_check"),
           "gpu": gpu_route(d, inj)}
    run["offset"] = clock_offset(run["injections"], run["record"])
    return run, inj


def gpu_route(d, inj):
    """The run's GPU route: profile-gpu.py's gpu-check.json (written after the report) or the
    route launch.py recorded from the kernel arguments (config.gpu_route); None if neither."""
    try:
        g = json.loads((Path(d) / "gpu-check.json").read_text()).get("gpu")
    except (OSError, ValueError):
        g = None
    return g or (inj.get("config") or {}).get("gpu_route")


def rebuild(d):
    """The report of a saved run, from its records (as launch.py profile writes it)."""
    run, inj = load_run(d)
    rep = analyse(run, tuple(inj["window"]))
    rep["config"] = inj.get("config", {})
    if inj.get("host_load"):
        rep["host_load"] = host_load(inj["host_load"], tuple(inj["window"]))
    return rep


def _ap(r):
    a = r.get("segments", {}).get("ap_output", {})
    return a.get("median_ms") if a.get("reliable", True) else None


def _seg(r, k):
    a = r.get("segments", {}).get(k, {})
    return a.get("median_ms") if a.get("reliable", True) else None


ANCHOR_SHORT = {"gpu_end": "GPU 结束", "frame_mark": "帧号日志"}


def _anchor(r):
    """Reports written before the anchor was recorded all started at the GPU end."""
    a = r.get("segments", {}).get("ap_output")
    return ANCHOR_SHORT.get(a.get("anchor", "gpu_end")) if a else None


def _lat(r, k):
    lat = r.get("latency", {})
    return lat.get("host", {}).get(k) if lat.get("valid", True) else None


COMPARE = [("composed_fps", "合成 帧/秒", lambda r: r.get("rates", {}).get("composed_fps")),
           ("eye_pairs", "眼对/秒", lambda r: r.get("rates", {}).get("eye_pairs_per_s")),
           ("lat_p50", "输入延迟 P50 ms", lambda r: _lat(r, "median_ms")),
           ("lat_p95", "P95 ms", lambda r: _lat(r, "p95_ms")),
           ("lat_missed", "没测到", lambda r: r.get("latency", {}).get("missed")),
           ("not_taken", "合成未收", lambda r: r.get("frames", {}).get("composed_not_taken_n")),
           ("monado_gpu", "Monado GPU ms", lambda r: _seg(r, "monado_gpu")),
           ("ap_output", "AP 输出 ms", lambda r: _ap(r)),
           ("ap_anchor", "AP 起点", _anchor),
           ("mark_to_model", "帧号→模型 ms", lambda r: _seg(r, "mark_to_model")),
           ("model_total", "模型合计 ms", lambda r: r.get("segments", {}).get("model_total", {}).get("median_ms")),
           ("unfold", "解码 ms", lambda r: r.get("segments", {}).get("model_unfold", {}).get("median_ms")),
           ("camera", "重投影 ms", lambda r: r.get("segments", {}).get("model_camera", {}).get("median_ms")),
           ("blend", "混合 ms", lambda r: r.get("segments", {}).get("model_blend", {}).get("median_ms")),
           ("stash", "整帧副本 ms", lambda r: r.get("segments", {}).get("model_stash", {}).get("median_ms"))]


def _median(v):
    v = sorted(v)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def host_load(samples, window):
    """samples: host-load records ({"mono_ns", "load": [1, 5, 15 min], "top": [[pcpu, comm]...]}) ->
    the background the window ran under: mean 1-minute load and mean CPU of everything but QEMU."""
    t0, t1 = window
    inside = [s for s in samples if t0 <= s["mono_ns"] <= t1]
    if not inside:                # a window shorter than the sampling period: the nearest sample
        inside = sorted(samples, key=lambda s: min(abs(s["mono_ns"] - t0), abs(s["mono_ns"] - t1)))[:1]
    if not inside:
        return None
    bg, procs = [], {}
    for s in inside:
        other = [(pc, comm) for pc, comm in s["top"] if not comm.startswith("qemu-system")]
        bg.append(sum(pc for pc, _ in other))
        for pc, comm in other:
            procs[comm] = procs.get(comm, 0.0) + pc / len(inside)
    top = sorted(procs.items(), key=lambda kv: -kv[1])[:3]
    return {"samples": len(inside),
            "load1_mean": round(sum(s["load"][0] for s in inside) / len(inside), 2),
            "background_cpu_pct": round(sum(bg) / len(bg), 1),
            "top": [[c, round(p, 1)] for c, p in top]}


def _bg(r):
    h = r.get("host_load")
    return h.get("background_cpu_pct") if h else None


def _load1(r):
    h = r.get("host_load")
    if h:
        return h.get("load1_mean")
    la = r.get("config", {}).get("loadavg")
    return la[0] if la else None


COMPARE += [("load1", "宿主负载（1 分钟）", _load1),
            ("bg_cpu", "背景 CPU %", _bg)]


def compare(reports):
    """reports: [(name, report dict)] -> markdown, one row per (link, model build, tag) group:
    the median of the rounds and, with more than one round, their range."""
    groups = {}
    for name, rep in reports:
        c = rep.get("config", {})
        extra = " ".join(sorted(c.get("env") or []) + sorted(c.get("props") or []))
        key = (c.get("link"), (c.get("qemu_sha256") or "?")[:8], c.get("tag") or "", c.get("smp"), extra)
        groups.setdefault(key, []).append(rep)
    L = ["| 链路 | 模型 | 标记 | 环境/属性 | vCPU | 轮数 | " + " | ".join(t for _, t, _ in COMPARE) + " |",
         "|---|---|---|---|---:|---:|" + "---:|" * len(COMPARE)]
    for key in sorted(groups, key=lambda k: tuple(str(x) for x in k)):
        reps = groups[key]
        cells = []
        for _, _, get in COMPARE:
            v = [get(r) for r in reps if get(r) is not None]
            if not v:
                cells.append("—")
            elif isinstance(v[0], str):            # a label (the AP output's anchor)
                cells.append(v[0] if len(set(v)) == 1 else "混合")
            elif len(v) == 1:
                cells.append("%.3g" % v[0])
            else:
                cells.append("%.3g (%.3g–%.3g)" % (_median(v), min(v), max(v)))
        L.append("| %s | %s | %s | %s | %s | %d | %s |" % (key[0], key[1], key[2] or "—", key[4] or "—", key[3],
                                                          len(reps), " | ".join(cells)))
    L.append("")
    L.append("每格：各轮的中位数（最小–最大）。宿主负载和背景 CPU（QEMU 以外的进程）取测量窗口内的采样平均。"
             "AP 输出的起点见“AP 起点”一列：帧号日志起算的包含 Monado 合成，不能和 GPU 结束起算的直接比；"
             "跨 GPU 路线比“帧号→模型”。跨时钟不可靠的轮次、GPU 时间戳不在客体时钟里的 Monado GPU 不计入。")
    return "\n".join(L) + "\n"


def load_report(d):
    """A run directory's report.json, with host-load.json (sampled beside the run) folded in."""
    d = Path(d)
    rep = json.loads((d / "report.json").read_text())
    h = d / "host-load.json"
    if "host_load" not in rep and h.is_file():
        rep["host_load"] = json.loads(h.read_text())
    return rep


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 2 and sys.argv[1] == "compare":
        again = sys.argv[2] == "--rebuild"       # from the records, not the saved report.json
        reps = []
        for d in sys.argv[3 if again else 2:]:
            if again and (Path(d) / "inputs.json").is_file():
                if "window" in json.loads((Path(d) / "inputs.json").read_text()):   # not a run cut short
                    reps.append((d, rebuild(d)))
            elif not again and (Path(d) / "report.json").is_file():
                reps.append((d, load_report(d)))
        print(compare(reps), end="")
    elif len(sys.argv) > 1:       # rebuild a report from a saved run: segtiming.py <run dir> [--json <file>]
        rep = rebuild(sys.argv[1])
        if len(sys.argv) > 3 and sys.argv[2] == "--json":
            Path(sys.argv[3]).write_text(json.dumps(rep, ensure_ascii=False, indent=1))
        print(render_md(rep))
    else:
        sys.exit(__doc__)
