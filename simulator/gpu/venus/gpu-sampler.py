#!/usr/bin/env python3
"""Sample host GPU and CPU counters while a QEMU process runs (M5.10 step 3/5 context).

    gpu-sampler.py <qemu pid> <out.tsv> [interval_s]

One line per sample:
  realtime_ns            host CLOCK_REALTIME
  device_pct ...         IOAccelerator PerformanceStatistics (system-wide: device/renderer/tiler %, in-use sysmem)
  tree_gpu_ns            IORegistry AGXDeviceUserClient AppUsage accumulatedGPUTime summed over the QEMU
                         process and its descendants (virgl_render_server and its workers): GPU time charged to
                         this VM's processes, cumulative ns (same metric as the gfxstream route's --gpu-sample)
  tree_cpu_pct, tree_rss_kb   ps %cpu and RSS summed over the same process tree
The system-wide numbers include other sessions' GPU work; the per-tree numbers do not. Neither is a pass
criterion on its own (the per-command-buffer Metal log, mtltrace, is). No root needed. Stdlib only.
"""
import os
import re
import subprocess
import sys
import time

FIELDS = ("Device Utilization %", "Renderer Utilization %", "Tiler Utilization %", "In use system memory")


def run(argv):
    return subprocess.run(argv, capture_output=True, text=True).stdout


def tree(root):
    procs = {}
    for line in run(["ps", "-A", "-o", "pid=,ppid=,%cpu=,rss="]).splitlines():
        p = line.split()
        if len(p) == 4:
            procs[int(p[0])] = (int(p[1]), float(p[2]), int(p[3]))
    pids, changed = {root}, True
    while changed:
        changed = False
        for pid, (ppid, _, _) in procs.items():
            if ppid in pids and pid not in pids:
                pids.add(pid)
                changed = True
    cpu = sum(procs[p][1] for p in pids if p in procs)
    rss = sum(procs[p][2] for p in pids if p in procs)
    return pids, cpu, rss


def gpu_ns_by_pid(pids):
    """Sum accumulatedGPUTime of AGXDeviceUserClient entries created by any pid in pids."""
    out = run(["ioreg", "-r", "-c", "AGXDeviceUserClient", "-w0", "-d", "1"])
    total = 0
    for block in out.split("+-o AGXDeviceUserClient")[1:]:
        m = re.search(r'"IOUserClientCreator" = "pid (\d+),', block)
        if not m or int(m.group(1)) not in pids:
            continue
        total += sum(int(x) for x in re.findall(r'"accumulatedGPUTime"=(\d+)', block))
    return total


def sys_stats():
    out = run(["ioreg", "-r", "-c", "IOAccelerator", "-d", "1", "-w0"])
    m = re.search(r'"PerformanceStatistics" = \{([^}]*)\}', out)
    vals = []
    for f in FIELDS:
        mm = re.search(r'"%s"=(\d+)' % re.escape(f), m.group(1)) if m else None
        vals.append(mm.group(1) if mm else "")
    return vals


def main():
    root, path = int(sys.argv[1]), sys.argv[2]
    interval = float(sys.argv[3]) if len(sys.argv) > 3 else 0.2
    with open(path, "w") as f:
        f.write("# realtime_ns\tdevice_pct\trenderer_pct\ttiler_pct\tinuse_sysmem\ttree_gpu_ns\ttree_cpu_pct\ttree_rss_kb\n")
        while True:
            try:
                os.kill(root, 0)
            except OSError:
                break
            pids, cpu, rss = tree(root)
            f.write("%d\t%s\t%d\t%.1f\t%d\n" % (time.time_ns(), "\t".join(sys_stats()), gpu_ns_by_pid(pids), cpu, rss))
            f.flush()
            time.sleep(interval)


if __name__ == "__main__":
    main()
