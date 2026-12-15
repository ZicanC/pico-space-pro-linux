#!/usr/bin/env python3
"""AP output breakdown (gpu-venus.md 8.6) from one measure.sh run.

    simulator/gpu/venus/apout/analyse.py <measure dir> <profile dir> [--minw 3000]

Host side (host.txt of the instrumented QEMU, host clock = the model's frame-timing clock): per link-size frame
the TRANSFER_TO_HOST_2D copy, RESOURCE_FLUSH's console update (Vivian tap + model) and what the main loop and the
vCPUs did meanwhile.

Guest side (aptrace.txt, ftrace with trace_clock=mono = Monado's CLOCK_MONOTONIC) aligned to the host clock through
the ctrl-queue notify: the guest queues TRANSFER/SET_SCANOUT/FLUSH and notifies once; the host logs the notify (K).
host_K - guest_queue = clock offset + notify latency, so its lower envelope is the offset. The offset drifts in some
runs (the guest's CLOCK_MONOTONIC runs at a different rate), so a line is fitted through the per-second minima.

Per frame (frame number from Monado's frame mark log and the model's record):
  mark -> model     Monado logs the frame mark (it starts drawing the frame) -> the model's tap has the frame
  mark -> commit    ... -> the Venus WSI thread (vn_wsi) goes to sleep after wl_surface.commit, waking sway
  commit -> atomic  sway composites the window into the HMD output's dumb buffer (pixman) and commits
  atomic -> xfer    kernel worker queues the commands, notify, host starts the transfer
  xfer -> model     host copy, SET_SCANOUT, tap start
Monado's GPU end timestamps (VK_EXT_calibrated_timestamps through Venus) are checked against the mark: on Venus
they are not in the guest's clock domain, which is why the anchor is the mark.
"""
import argparse
import bisect
import re
import statistics as st
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "interactive"))
import segtiming as S  # noqa: E402


def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(p / 100 * len(v)))] if v else float("nan")


def row(name, v):
    if not v:
        print("  %-46s (none)" % name)
        return
    print("  %-46s n=%5d  median %6.2f  p10 %6.2f  p90 %6.2f ms" % (name, len(v), st.median(v), pct(v, 10), pct(v, 90)))


def load_host(path, minw):
    L = [ln.split() for ln in open(path) if ln.strip()]
    h = {"X": [], "F": [], "P": [], "V": [], "B": []}
    for f in L:
        try:
            if f[0] == "X" and int(f[4]) >= minw:
                h["X"].append((int(f[9]), int(f[10]), int(f[7]), int(f[8])))      # t0 t1 iov_cnt bytes
            elif f[0] == "F" and int(f[4]) >= minw:
                h["F"].append((int(f[6]), int(f[7])))
            elif f[0] == "P":
                h["P"].append((f[1], int(f[4]), int(f[6]), int(f[7])))             # type kick start end
            elif f[0] == "V":
                h["V"].append((int(f[2]), int(f[3])))
            elif f[0] == "B":
                h["B"].append((f[1], int(f[2]), int(f[3])))
        except (IndexError, ValueError):
            pass
    return h


GUEST_LINE = re.compile(r"^\s*(.+?)\s+\[(\d+)\]\s+\S+\s+(\d+\.\d+):\s+([^:\s]+):")


def load_guest(path):
    ev = []
    for ln in open(path, errors="replace"):
        m = GUEST_LINE.match(ln)
        if m:
            ev.append((int(round(float(m.group(3)) * 1e9)), m.group(1), m.group(4), ln))
    return ev


def clock_fit(gq, kicks):
    """host = guest + a + b * guest, from the lower envelope of host_kick - guest_queue."""
    # coarse offset: pair the guest's middle transfer with each host kick, keep the offset that pairs the most
    # guest transfers with a kick within 1 ms
    best = None
    for k in kicks:
        c = k - gq[len(gq) // 2]
        n = 0
        for q in gq:
            i = bisect.bisect_left(kicks, q + c - 1e6)
            if i < len(kicks) and abs(kicks[i] - (q + c)) < 1e6:
                n += 1
        if best is None or n > best[0]:
            best = (n, c)
    c0 = best[1]
    pts = []
    for q in gq:
        i = bisect.bisect_left(kicks, q + c0 - 6e6)
        if i < len(kicks) and abs(kicks[i] - (q + c0)) < 6e6:
            pts.append((q, kicks[i] - q))
    env = {}
    for q, d in pts:
        b = (q - pts[0][0]) // 1000000000
        if b not in env or d < env[b][1]:
            env[b] = (q, d)
    xs, ys = [v[0] for v in env.values()], [v[1] for v in env.values()]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx if sxx else 0.0
    a = my - b * mx
    res = [d - (a + b * q) for q, d in pts]
    a += min(res)
    res = sorted(r - min(res) for r in res)
    return a, b, pts, res


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run")
    ap.add_argument("profile")
    ap.add_argument("--minw", type=int, default=3000, help="link-size frames: transfer width at least this")
    a = ap.parse_args()
    run, prof = Path(a.run), Path(a.profile)
    h = load_host(run / "host.txt", a.minw)
    X, F = h["X"], sorted(h["F"])
    if len(X) < 10:
        sys.exit("no link-size transfers in %s" % (run / "host.txt"))
    lo, hi = X[len(X) // 5][0], X[-1][1]                  # skip the first fifth (warm-up)
    win = (hi - lo) / 1e9
    Xw = [x for x in X if lo <= x[0] <= hi]
    Fw = [f for f in F if lo <= f[0] <= hi + 1e8]
    print("host (%.0f s, %d link-size frames, %.1f/s; transfer iov_cnt %s)" %
          (win, len(Xw), len(Xw) / win, sorted(set(x[2] for x in Xw))[:6]))
    row("TRANSFER_TO_HOST_2D copy", [(x[1] - x[0]) / 1e6 for x in Xw])
    print("  %-46s median %.1f GB/s" % ("  copy rate", st.median([x[3] / (x[1] - x[0]) for x in Xw if x[1] > x[0]])))
    row("RESOURCE_FLUSH console update (tap + model)", [(f[1] - f[0]) / 1e6 for f in Fw])
    fz = []
    for x in Xw:
        i = bisect.bisect_left(F, (x[1], 0))
        if i < len(F):
            fz.append((F[i][1] - x[0]) / 1e6)
    row("BQL held per frame (transfer start -> flush end)", fz)
    bh = [(b[2] - b[1]) for b in h["B"] if b[0] == "virtio_gpu_ctrl_bh" and lo <= b[1] <= hi]
    other = {}
    for b in h["B"]:
        if b[0] != "virtio_gpu_ctrl_bh" and lo <= b[1] <= hi:
            other[b[0]] = other.get(b[0], 0) + b[2] - b[1]
    print("  bottom halves > 0.2 ms: virtio_gpu_ctrl_bh %.0f ms/s; others %s" %
          (sum(bh) / 1e6 / win, {k: round(v / 1e6 / win, 1) for k, v in sorted(other.items(), key=lambda kv: -kv[1])[:4]}))
    vw = [(v[1] - v[0]) / 1e6 for v in h["V"] if lo <= v[0] <= hi]
    print("  vCPU waits > 0.3 ms for the BQL after a VM exit: %.1f/s, median %.2f ms" % (len(vw) / win, st.median(vw) if vw else 0))
    kw = [(p[2] - p[1]) / 1e6 for p in h["P"] if p[0] == "105" and p[1] and lo <= p[2] <= hi]
    row("transfer: notify -> main loop starts it", kw)

    g = load_guest(run / "aptrace.txt")
    if not g:
        print("no guest trace")
        return
    gq = [t for t, task, e, ln in g if e == "virtio_gpu_cmd_queue" and "type=0x105" in ln]
    kicks = sorted(p[1] for p in h["P"] if p[0] == "105" and p[1])
    A, B, pts, res = clock_fit(gq, kicks)
    print("clock: host - guest drift %.0f ppm over the guest window; notify latency above the envelope "
          "p50 %.3f p90 %.3f ms (%d transfers)" % (B * 1e6, res[len(res) // 2] / 1e6, res[9 * len(res) // 10] / 1e6, len(pts)))

    def to_host(tg):
        return tg + A + B * tg

    def to_guest(th):
        return (th - A) / (1 + B)

    # guest stalls: gaps with no event at all (sched_switch is traced on every CPU)
    ts = sorted(t for t, task, e, ln in g)
    gaps = [(b - a) / 1e6 for a, b in zip(ts, ts[1:]) if b - a > 5e6]
    print("guest: %d gaps > 5 ms with no event on any CPU in %.1f s, median %.1f ms" %
          (len(gaps), (ts[-1] - ts[0]) / 1e9, st.median(gaps) if gaps else 0))
    met = S.parse_metrics(prof / "monado-metrics.pb")
    mk = S.parse_marks(prof / "marks.txt")
    gm = S._gpu_by_mark(mk, met["gpu"])
    ge = [(gr["gpu_end_ns"] - mk[n]) / 1e6 for n, gr in gm.items() if gr["gpu_end_ns"]]
    gd = [(gr["gpu_end_ns"] - gr["gpu_start_ns"]) / 1e6 for gr in gm.values() if gr["gpu_end_ns"]]
    if ge:
        print("Monado GPU timestamps: GPU end - frame mark median %.1f ms, GPU duration median %.1f ms "
              "(negative = not in the guest's clock domain)" % (st.median(ge), st.median(gd)))
    first = {}
    for r in S.parse_model_csv(prof / "model-timing.csv"):
        first.setdefault(r["frame"], r)
    atomic = [t for t, task, e, ln in g if e == "atomic" and task.startswith("sway")]
    wsi_sleep = [t for t, task, e, ln in g if e == "sched_switch" and task.startswith("vn_wsi") and "prev_state=S" in ln]
    runs, cur = [], None
    for t, task, e, ln in g:
        if e == "sched_switch":
            if "next_comm=vn_wsi" in ln:
                cur = t
            elif "prev_comm=vn_wsi" in ln and cur is not None:
                runs.append((cur, t))
                cur = None
    xs = [x[0] for x in X]
    seg = {k: [] for k in ("total", "mark_commit", "memcpy", "commit_atomic", "atomic_xfer", "xfer_model")}
    for n, m in sorted(mk.items()):
        if n not in first or not (ts[0] + 5e7 < m < ts[-1] - 2e8):
            continue
        tin = first[n]["t_in"]
        i = bisect.bisect_right(xs, tin) - 1
        if i < 0:
            continue
        xg = to_guest(X[i][0])
        j = bisect.bisect_right(atomic, xg) - 1
        if j < 1:
            continue
        w = bisect.bisect_right(wsi_sleep, atomic[j]) - 1
        if w < 0 or wsi_sleep[w] <= atomic[j - 1] or wsi_sleep[w] < m:
            continue
        commit = wsi_sleep[w]
        seg["total"].append((tin - to_host(m)) / 1e6)
        seg["mark_commit"].append((commit - m) / 1e6)
        rr = [r for r in runs if m <= r[1] <= commit + 1]
        if rr:
            seg["memcpy"].append((rr[-1][1] - rr[-1][0]) / 1e6)
        seg["commit_atomic"].append((atomic[j] - commit) / 1e6)
        seg["atomic_xfer"].append((xg - atomic[j]) / 1e6)
        seg["xfer_model"].append((tin - X[i][0]) / 1e6)
    print("per frame, one host clock (frames in the guest window):")
    row("frame mark -> model has the frame", seg["total"])
    row("  mark -> WSI commit (Monado GPU, blit, memcpy)", seg["mark_commit"])
    row("    last vn_wsi run before the commit (memcpy)", seg["memcpy"])
    row("  WSI commit -> sway atomic commit (composite)", seg["commit_atomic"])
    row("  sway atomic -> host transfer start", seg["atomic_xfer"])
    row("  host transfer start -> model (copy, scanout)", seg["xfer_model"])
    model = [r for r in S.parse_model_csv(prof / "model-timing.csv") if r["status"] == "ok"]
    model = model[len(model) // 5:]
    row("model total (t_in -> both eyes), under the BQL", [(r["t_done"] - r["t_in"]) / 1e6 for r in model])
    row("  of which tap copy (surface -> RGB)", [r["tap_copy"] / 1e6 for r in model if r.get("tap_copy")])


if __name__ == "__main__":
    main()
