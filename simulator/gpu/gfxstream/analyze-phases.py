#!/usr/bin/env python3
"""Line up a run-guest.py phases run: guest phase windows (vkgpu-sample PHASE lines, guest realtime)
against the host samples (gpu.csv: Metal GPU time of the QEMU process, QEMU CPU%/RSS).

Clock alignment: run-guest.py's sampler stamps, on the host clock, the moment each guest
"PSL-GPU phase ..." console line appears; the line also carries the guest realtime (greal=). The
smallest host-minus-guest difference over those lines is the offset (it over-estimates by the
console + sampling latency, at most one sampling interval plus the serial delay). Windows are
trimmed by --trim seconds on both ends so that error does not leak between phases.

    simulator/gpu/gfxstream/analyze-phases.py RUN_DIR [--trim 1.0] [--json OUT]
Prints one row per phase: host GPU ms per second, QEMU CPU %, guest submissions, guest GPU ms
(timestamp queries) and readback errors.
"""
import argparse
import csv
import json
import pathlib
import re
import sys


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run")
    ap.add_argument("--trim", type=float, default=1.0)
    ap.add_argument("--json")
    a = ap.parse_args()
    run = pathlib.Path(a.run)
    rows = list(csv.DictReader(open(run / "gpu.csv")))
    samples = [(float(r["t"]), int(r["qemu_gpu_ns"]), float(r["qemu_cpu_pct"]), int(r["qemu_rss_kb"]),
                int(r["device_util_pct"])) for r in rows]
    samples = [s for s in samples if s[3] > 0]          # QEMU alive (ps gave an RSS); a CPU-only run has no Metal client: 0 ns
    offs = []
    for r in csv.DictReader(open(run / "phases.csv")):
        m = re.search(r"greal=(\d+\.\d+)", r["line"])
        if m:
            offs.append(float(r["t"]) - float(m.group(1)))
    if not offs:
        sys.exit("phases.csv 里没有带 greal 的行")
    off = min(offs)
    out = (run / "results" / "sample-phases.out").read_text().splitlines()
    starts, phases = {}, []
    for l in out:
        m = re.match(r"PHASE (\w+) start mono=\d+ real=(\d+)", l)
        if m:
            starts = {"name": m.group(1), "g0": int(m.group(2)) / 1e9}
            continue
        m = re.match(r"PHASE (\w+) end mono=\d+ real=(\d+) submissions=(\d+) bad=(-?\d+) gpu_ms_sum=([\d.]+) rate=([\d.]+)", l)
        if m:
            p = dict(starts, g1=int(m.group(2)) / 1e9, submissions=int(m.group(3)), bad=int(m.group(4)),
                     guest_gpu_ms=float(m.group(5)), rate=float(m.group(6)))
            phases.append(p)
    res = []
    for i, p in enumerate(phases):
        h0, h1 = p["g0"] + off + a.trim, p["g1"] + off - a.trim
        win = [s for s in samples if h0 <= s[0] <= h1]
        if len(win) < 2:
            res.append(dict(p, idx=i, host_gpu_ms_per_s=None))
            continue
        dt = win[-1][0] - win[0][0]
        gpu_rate = (win[-1][1] - win[0][1]) / 1e6 / dt
        cpu = sum(s[2] for s in win) / len(win)
        rss = max(s[3] for s in win) / 1024
        util = sum(s[4] for s in win) / len(win)
        res.append(dict(p, idx=i, host_gpu_ms_per_s=round(gpu_rate, 1), qemu_cpu_pct=round(cpu, 0),
                        qemu_rss_mb=round(rss, 0), device_util_pct=round(util, 0), host_seconds=round(dt, 1),
                        n_samples=len(win)))
    print("offset host-guest %.3f s (from %d lines; spread %.3f s)" % (off, len(offs), max(offs) - off))
    print("%-3s %-8s %8s %12s %9s %8s %7s %11s %10s %5s" % ("#", "phase", "host_s", "hostGPUms/s", "devUtil%",
                                                          "qemuCPU%", "RSS_MB", "submissions", "guestGPUms", "bad"))
    for r in res:
        if r.get("host_gpu_ms_per_s") is None:
            print("%-3d %-8s (no host samples)" % (r["idx"], r["name"]))
            continue
        print("%-3d %-8s %8.1f %12.1f %9.0f %8.0f %7.0f %11d %10.1f %5d" % (
            r["idx"], r["name"], r["host_seconds"], r["host_gpu_ms_per_s"], r["device_util_pct"], r["qemu_cpu_pct"],
            r["qemu_rss_mb"], r["submissions"], r["guest_gpu_ms"], r["bad"]))
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps({"offset_s": off, "phases": res}, indent=2) + "\n")


if __name__ == "__main__":
    main()
