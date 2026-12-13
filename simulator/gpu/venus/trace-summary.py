#!/usr/bin/env python3
"""Line up the guest's submission log with the host's Metal command buffers, per phase (M5.10 step 3).

    trace-summary.py <run dir>        (a run of run-guest.sh --trace --phases ...)

Inputs in the run dir:
  results/<drv>-phases.out      PHASE start/end lines (guest CLOCK_MONOTONIC and CLOCK_REALTIME)
  results/<drv>-phases.submits  one line per guest submission (guest monotonic ns)
  mtl.<pid>                     one line per host MTLCommandBuffer completed (mtltrace.dylib)
  gpu-util.tsv                  host samples (gpu-sampler.py): system GPU %, per-process-tree GPU time, CPU %, RSS
drv is venus and, with --lvp, lvp (the Lavapipe control run in the same boot).

Guest and host realtime clocks differ by the guest RTC's offset (PL031, whole seconds). The offset is
estimated by cross-correlating guest submission completions with host Metal completions (100 ms bins,
lag search +-3 s) during the venus phases; phase windows are then mapped to host time and trimmed by
0.5 s at each edge. Writes trace-summary.json and trace-summary.md into the run dir.
Python 3 standard library only.
"""
import glob
import json
import os
import re
import statistics
import sys

BIN = 0.1
TRIM = 0.5


def read_phases(path):
    phases, cur = [], {}
    for line in open(path, errors="replace"):
        m = re.match(r"PHASE (\S+) start mono=(\d+) real=(\d+) seconds=(\S+)", line)
        if m:
            cur = {"name": m[1], "g_mono0": int(m[2]), "g_real0": int(m[3])}
            continue
        m = re.match(r"PHASE (\S+) end mono=(\d+) real=(\d+) submissions=(\d+) bad=(-?\d+) gpu_ms_sum=(\S+) rate=(\S+)/s", line)
        if m and cur.get("name") == m[1]:
            cur.update(g_mono1=int(m[2]), g_real1=int(m[3]), submissions=int(m[4]), bad=int(m[5]),
                       guest_gpu_ms=float(m[6]), guest_rate=float(m[7]))
            phases.append(cur)
            cur = {}
    return phases


def read_submits(path, mono_to_real):
    out = []
    if not os.path.exists(path):
        return out
    for line in open(path):
        if line.startswith("#"):
            continue
        p = line.split()
        out.append((p[0], (int(p[3]) + mono_to_real) / 1e9, float(p[4]), int(p[5])))
    return out


def read_metal(run):
    cbs = []
    for f in glob.glob(os.path.join(run, "mtl.*")):
        for line in open(f, errors="replace"):
            if line.startswith("#"):
                continue
            p = line.split(None, 8)
            if len(p) < 8:
                continue
            real = int(p[2]) / 1e9
            gs, ge = float(p[3]), float(p[4])
            cbs.append({"pid": int(p[0]), "real_done": real, "gpu_s": max(0.0, ge - gs), "start_media": gs, "end_media": ge,
                        "status": int(p[7]), "label": p[8].strip() if len(p) > 8 else ""})
    # Metal's GPU times are in media time (mach absolute); map to host realtime with the median completion offset
    if cbs:
        off = statistics.median(c["real_done"] - c["end_media"] for c in cbs if c["end_media"] > 0) if any(
            c["end_media"] > 0 for c in cbs) else 0.0
        for c in cbs:
            c["real_start"] = c["start_media"] + off if c["start_media"] > 0 else c["real_done"]
            c["real_end"] = c["end_media"] + off if c["end_media"] > 0 else c["real_done"]
    return cbs


def read_util(path):
    rows = []
    if not os.path.exists(path):
        return rows
    for line in open(path):
        if line.startswith("#"):
            continue
        p = line.rstrip("\n").split("\t")
        try:
            r = {"t": int(p[0]) / 1e9, "dev": int(p[1])}
            if len(p) >= 8:
                r.update(gpu_ns=int(p[5]), cpu=float(p[6]), rss=int(p[7]))
            rows.append(r)
        except (ValueError, IndexError):
            pass
    return rows


def busy_seconds(intervals, lo, hi):
    """Union length of [s,e] intervals clipped to [lo,hi]."""
    iv = sorted((max(s, lo), min(e, hi)) for s, e in intervals if e > lo and s < hi)
    total, cs, ce = 0.0, None, None
    for s, e in iv:
        if cs is None or s > ce:
            if cs is not None:
                total += ce - cs
            cs, ce = s, e
        else:
            ce = max(ce, e)
    if cs is not None:
        total += ce - cs
    return total


def best_lag(guest_times, host_times, lo, hi):
    n = int((hi - lo) / BIN) + 1
    if n < 10 or not guest_times or not host_times:
        return 0.0, 0.0
    h = [0] * n
    for t in host_times:
        i = int((t - lo) / BIN)
        if 0 <= i < n:
            h[i] += 1
    best = (0.0, -2.0)
    for k in range(-30, 31):
        lag = k * BIN
        g = [0] * n
        for t in guest_times:
            i = int((t + lag - lo) / BIN)
            if 0 <= i < n:
                g[i] += 1
        mg, mh = sum(g) / n, sum(h) / n
        cov = sum((a - mg) * (b - mh) for a, b in zip(g, h))
        vg = sum((a - mg) ** 2 for a in g) ** 0.5
        vh = sum((b - mh) ** 2 for b in h) ** 0.5
        r = cov / (vg * vh) if vg and vh else 0.0
        if r > best[1]:
            best = (lag, r)
    return best


def main():
    run = sys.argv[1]
    res = os.path.join(run, "results")
    metal = read_metal(run)
    util = read_util(os.path.join(run, "gpu-util.tsv"))
    report = {"run": run, "metal_command_buffers_total": len(metal), "drivers": {}}
    lines = ["| 驱动 | 时段 | 时长 s | 客体提交 | 客体错项 | 宿主 Metal 命令缓冲 | 每次提交的命令缓冲 | GPU 忙 ms | GPU 忙 % | 系统 GPU 利用率均值 % | 本 VM 进程 GPU 时间 ms/s | 本 VM 进程 CPU % | 本 VM 进程 RSS MB |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    lag = None
    for drv in ("venus", "lvp"):
        po = os.path.join(res, "%s-phases.out" % drv)
        if not os.path.exists(po):
            continue
        phases = read_phases(po)
        if not phases:
            continue
        m2r = phases[0]["g_real0"] - phases[0]["g_mono0"]
        subs = read_submits(os.path.join(res, "%s-phases.submits" % drv), m2r)
        lo = phases[0]["g_real0"] / 1e9 - 5
        hi = phases[-1]["g_real1"] / 1e9 + 5
        if drv == "venus":
            lag, r = best_lag([s[1] for s in subs], [c["real_done"] for c in metal], lo - 3, hi + 3)
            report["guest_to_host_lag_s"] = lag
            report["lag_correlation"] = r
        rows = []
        for ph in phases:
            a = ph["g_real0"] / 1e9 + (lag or 0.0) + TRIM
            b = ph["g_real1"] / 1e9 + (lag or 0.0) - TRIM
            dur = max(0.0, b - a)
            cb = [c for c in metal if a <= c["real_done"] < b]
            busy = busy_seconds([(c["real_start"], c["real_end"]) for c in cb], a, b)
            gs = [s for s in subs if a - (lag or 0.0) <= s[1] < b - (lag or 0.0)]
            win = [r for r in util if a <= r["t"] < b]
            u = [r["dev"] for r in win]
            tg = [r for r in win if "gpu_ns" in r]
            vm_gpu = ((tg[-1]["gpu_ns"] - tg[0]["gpu_ns"]) / 1e6 / (tg[-1]["t"] - tg[0]["t"])
                      if len(tg) >= 2 and tg[-1]["t"] > tg[0]["t"] else None)
            cpu = statistics.mean(r["cpu"] for r in tg) if tg else None
            rss = max(r["rss"] for r in tg) if tg else None
            row = {"phase": ph["name"], "seconds": round(dur, 2), "guest_submissions": len(gs), "guest_bad": sum(s[3] for s in gs),
                   "metal_cbs": len(cb), "metal_cbs_per_submission": round(len(cb) / len(gs), 2) if gs else None,
                   "gpu_busy_ms": round(busy * 1000, 1), "gpu_busy_pct": round(100 * busy / dur, 1) if dur else 0,
                   "sys_gpu_util_mean": round(statistics.mean(u), 1) if u else None,
                   "metal_error_status": sum(1 for c in cb if c["status"] != 4),
                   "vm_gpu_ms_per_s": round(vm_gpu, 1) if vm_gpu is not None else None,
                   "vm_cpu_pct_mean": round(cpu, 1) if cpu is not None else None,
                   "vm_rss_mb_max": round(rss / 1024) if rss is not None else None}
            rows.append(row)
            lines.append("| %s | %s | %.1f | %d | %d | %d | %s | %.1f | %.1f | %s | %s | %s | %s |" % (
                drv, row["phase"], row["seconds"], row["guest_submissions"], row["guest_bad"], row["metal_cbs"],
                row["metal_cbs_per_submission"], row["gpu_busy_ms"], row["gpu_busy_pct"], row["sys_gpu_util_mean"],
                row["vm_gpu_ms_per_s"], row["vm_cpu_pct_mean"], row["vm_rss_mb_max"]))
        report["drivers"][drv] = rows
    hdr = "客体→宿主时钟偏移（互相关）%.1f s，相关系数 %.2f；时段两端各去掉 %.1f s。Metal 命令缓冲共 %d 个。\n\n" % (
        report.get("guest_to_host_lag_s") or 0.0, report.get("lag_correlation") or 0.0, TRIM, len(metal))
    md = hdr + "\n".join(lines) + "\n"
    json.dump(report, open(os.path.join(run, "trace-summary.json"), "w"), indent=1, ensure_ascii=False)
    open(os.path.join(run, "trace-summary.md"), "w").write(md)
    print(md)


if __name__ == "__main__":
    main()
