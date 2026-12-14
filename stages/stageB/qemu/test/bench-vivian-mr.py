#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""bench-vivian-mr - how long the model takes per frame, at the real link sizes.

This is a HOST-SIDE measurement of the model's own work, not a timing model of
the device: the virtual clock (B18f) never reads the host's elapsed time, so
nothing in the model's behaviour depends on what this script measures. What it
answers is only "can the model keep up, and what does each stage cost?".

Method
  * every configuration gets its own QEMU process, with the eye backend wired
    exactly as the stage-B properties describe it;
  * one input frame of the NOMINAL size is painted once, written as a PPM and
    then replayed N times through the frame tap ("frame replay"), the hook the
    qtests use; the panels are written to a dump directory, so the figure
    includes the model's own output of the eye frames;
  * the clock around each replay is time.perf_counter() on the host; the
    QMP/hook round trip is measured separately with a no-op hook ("eyes
    status") and reported, so it can be subtracted;
  * the first two frames of every configuration are thrown away (page cache,
    allocation of the panel buffers), then N are kept and the median, the
    mean and the slowest frame are reported.

The numbers are only as good as the machine they ran on, so the machine's load
is recorded next to them, including the other sessions' containers, which share
these cores.

Usage (host): python3 qemu/test/bench-vivian-mr.py [-n N] [--only a,b]
                  [--qemu PATH] [--timing] [--distinct K] [--json PATH]
                  [--no-dump]
  -n N           kept frames per configuration (default 10; BENCH_N=N in the
                 environment works too when running natively)
  --qemu PATH    run NATIVELY (no container) against this QEMU binary, e.g. a
                 macOS build or a step binary under out/m511-bin/<step>/: the
                 /stageb paths below are then taken relative to this stage B
                 tree (as run-native.py does for the qtests)
  --timing       also turn on frame-timing and report, per configuration, the
                 median of each model stage over the kept frames (camera,
                 blend, tap_copy, ...: vivian-timing.h), read from the
                 model's own records
  --distinct K   replay K frames that differ only in their frame-number band,
                 in turn, instead of one frame: the eye clock then advances and
                 the camera plane is recomputed every frame (with one frame
                 the camera path may reuse the previous plane, see
                 vivian-eyes-cam.c "M5.11"); the camera recording is made
                 long enough for N + warm-up frames. This is about the dir
                 camera: the rgb / file camera planes depend only on the
                 panel size and are cached per size since M5.11 round 3,
                 so their "camera" stage reads about 0 after the first
                 frame either way (not comparable with earlier rounds)
  --json PATH    where bench.json goes (default: the work directory)
  --no-dump      do not write the panel PPMs and their sidecars ("frame dump
                 off"): only the frames.csv rows stay, so the wall time
                 per frame no longer includes host disk writes (the "files"
                 stage), which made wall-time comparisons between two binaries
                 I/O-noise-limited. The model stages are unaffected either way

Each QEMU writes its transcript to <work>/<configuration>.transcript (the work
directory is out/b13/bench of the stage B tree), never into the current
directory.
"""

import importlib.util
import contextlib
import json
import os
import platform
import statistics
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

# argv, not the environment: the container does not forward the host's env
#   -n <frames>        kept frames per configuration (default 10)
#   --only a,b         only these configurations
#   --qemu PATH / --timing / --distinct K / --json PATH: see the docstring
N = int(os.environ.get("BENCH_N", "10"))
ONLY = None
QEMU = None
TIMING = False
DISTINCT = 1
JSON_OUT = None
NO_DUMP = False
_av = sys.argv[1:]
while _av:
    if _av[0] == "-n" and len(_av) > 1:
        N = int(_av[1])
        _av = _av[2:]
    elif _av[0] == "--only" and len(_av) > 1:
        ONLY = set(_av[1].split(","))
        _av = _av[2:]
    elif _av[0] == "--qemu" and len(_av) > 1:
        QEMU = os.path.abspath(_av[1])
        _av = _av[2:]
    elif _av[0] == "--timing":
        TIMING = True
        _av = _av[1:]
    elif _av[0] == "--distinct" and len(_av) > 1:
        DISTINCT = max(1, int(_av[1]))
        _av = _av[2:]
    elif _av[0] == "--json" and len(_av) > 1:
        JSON_OUT = os.path.abspath(_av[1])
        _av = _av[2:]
    elif _av[0] == "--no-dump":
        NO_DUMP = True
        _av = _av[1:]
    else:
        raise SystemExit("usage: bench-vivian-mr.py [-n frames] [--only a,b] "
                         "[--qemu PATH] [--timing] [--distinct K] "
                         "[--json PATH] [--no-dump]")
WARMUP = 2

if QEMU:
    # native: the stage B tree this script lives in stands for /stageb
    ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    if not os.path.isfile(QEMU):
        raise SystemExit("no QEMU binary at %s" % QEMU)
else:
    ql.ensure_container(__file__)
    ROOT = "/stageb"
    QEMU = ql.DEFAULT_QEMU
_spec = importlib.util.spec_from_file_location(
    "frame_mark", ROOT + "/userspace/tools/frame-mark.py")
fmtool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fmtool)
_spec2 = importlib.util.spec_from_file_location(
    "mr_camgen", ROOT + "/userspace/tools/mr-camgen.py")
camgen = importlib.util.module_from_spec(_spec2)
_spec2.loader.exec_module(camgen)

WORK = ROOT + "/out/b13/bench"

# the nominal link sizes (docs/b11-frame-interface.md, docs/b18-mr-plan.md)
BY_W, BY_H = 3552, 3840          # bypass, no MR
BY_MR_W = 2 * BY_W               # 7104: picture half + alpha half
DPU_W, DPU_H = 4160, 2176        # dpu, no MR
DPU_MR_W = 2 * DPU_W             # 8320

os.makedirs(WORK, exist_ok=True)


def loadavg():
    """The host's load average, on Linux and on macOS."""
    cmd = (["sysctl", "-n", "vm.loadavg"] if sys.platform == "darwin"
           else ["cat", "/proc/loadavg"])
    try:
        return subprocess.run(cmd, capture_output=True, text=True,
                              check=False).stdout.strip()
    except OSError:
        return "?"


def machine():
    """What the figures below were measured on, as far as the host will say."""
    out = {"platform": platform.platform(), "python": platform.python_version(),
           "qemu": QEMU}
    if sys.platform == "darwin":
        probes = (("cpus", ["sysctl", "-n", "hw.ncpu"]),
                  ("loadavg", ["sysctl", "-n", "vm.loadavg"]),
                  ("mem", ["sysctl", "-n", "hw.memsize"]))
    else:
        probes = (("cpus", ["nproc"]),
                  ("loadavg", ["cat", "/proc/loadavg"]),
                  ("mem", ["sh", "-c",
                           "grep -E '^Mem(Total|Available)' /proc/meminfo"
                           " | tr '\\n' ' '"]))
    for key, cmd in probes:
        try:
            out[key] = subprocess.run(cmd, capture_output=True, text=True,
                                      check=False).stdout.strip()
        except OSError:
            out[key] = "?"
    return out


def paint(w, h, alpha_half=False, frame_no=1):
    """A frame of the real size. The picture is a pattern in x (built once and
    repeated down the rows, so painting an 81 MB frame in Python stays cheap -
    the model's work per pixel is the same either way), and with alpha_half the
    right half is an alpha ramp down the rows: the worst case for the blend,
    where every pixel takes the (255 - a) * camera path."""
    half = w // 2 if alpha_half else w
    row = bytearray(half * 3)
    for x in range(half):
        i = x * 3
        row[i] = x & 0xFF
        row[i + 1] = (x * 3) & 0xFF
        row[i + 2] = (x * 7 + 11) & 0xFF
    px = bytearray()
    for y in range(h):
        px += row
        if alpha_half:
            a = (y * 255) // (h - 1)
            px += bytes([a]) * ((w - half) * 3)
    fmtool.draw_band(px, w, h, frame_no, kind=0, cell=8)
    if alpha_half:                       # the band's own cells are opaque (B18d)
        opaque = b"\xff" * ((w - half) * 3)
        for y in range(8):
            off = (y * w + half) * 3
            px[off:off + len(opaque)] = opaque
    return px


def write_raw(path, w, h, px):
    with open(path, "wb") as fp:
        fp.write(b"P6\n%d %d\n255\n" % (w, h))
        fp.write(bytes(px))
    return path


def write_frames(path, w, h, px, alpha_half=False):
    """The frame as painted, and with --distinct K the same frame with the
    frame numbers 2 .. K in its band (nothing else differs), so replaying
    them in turn advances the eye clock. Returns the list of files."""
    out = [write_raw(path, w, h, px)]
    for k in range(2, DISTINCT + 1):
        fmtool.draw_band(px, w, h, k, kind=0, cell=8)
        if alpha_half:
            half = w // 2
            opaque = b"\xff" * ((w - half) * 3)
            for y in range(8):
                off = (y * w + half) * 3
                px[off:off + len(opaque)] = opaque
        out.append(write_raw(path.replace(".ppm", "-f%d.ppm" % k), w, h, px))
    return out


STAGES = ("tap_copy", "unfold", "alpha_unfold", "camera", "blend", "screen",
          "hash", "files")


def stage_medians(csv_path, keep):
    """Per-stage medians in ms over the last `keep` accepted records of the
    model's frame-timing CSV."""
    with open(csv_path) as fp:
        rows = fp.read().splitlines()
    head = rows[0].split(",")
    recs = [dict(zip(head, r.split(","))) for r in rows[1:]]
    recs = [r for r in recs if r["status"] == "ok"][-keep:]
    out = {}
    for st in STAGES:
        k = st + "_ns"
        if k in head and recs:
            out[st] = round(statistics.median(int(r[k]) for r in recs) / 1e6,
                            2)
    return out


CFGS = []


def cfg(name, props, frame_file, note=""):
    CFGS.append({"name": name, "props": props, "frame": frame_file,
                 "note": note})


def drive(group):
    """Measure a group of configurations INTERLEAVED: every QEMU of the group
    is open at the same time and they take turns replaying one frame each, so
    the machine's load drifts through all of them equally. Measuring them one
    after the other does not work on a machine other sessions are using: the
    same configuration came out 18 ms and 36 ms in two sequential passes, and
    a configuration once looked faster than its own superset."""
    rows = []
    with contextlib.ExitStack() as stack:
        qs = []
        for c in group:
            d = "%s/%s" % (WORK, c["name"])
            subprocess.run(["rm", "-rf", d], check=False)
            props = dict(c["props"], **{"frame-dir": d})
            if TIMING:
                props["frame-timing"] = "on"
            # an absolute path under WORK: a relative one would land in
            # whatever directory the bench was started from
            q = stack.enter_context(ql.VivianQTest(
                transcript="%s/%s.transcript" % (WORK, c["name"]),
                props=props, qemu=QEMU))
            if NO_DUMP:
                q.hook("frame dump off")
            qs.append(q)
        hook_us = [[] for _ in group]
        frame_ms = [[] for _ in group]
        for i, q in enumerate(qs):
            for _ in range(5):
                t0 = time.perf_counter()
                q.hook("eyes status")
                hook_us[i].append((time.perf_counter() - t0) * 1e6)
        for r in range(WARMUP + N):
            for i, (q, c) in enumerate(zip(qs, group)):
                frames = c["frame"]
                t0 = time.perf_counter()
                q.hook("frame replay %s" % frames[r % len(frames)])
                dt = (time.perf_counter() - t0) * 1e3
                if r >= WARMUP:
                    frame_ms[i].append(dt)
        for i, (q, c) in enumerate(zip(qs, group)):
            st = q.hook("eyes status")
            mr = q.hook("eyes mr")
            scr = q.hook("eyes screen")
            med = statistics.median(frame_ms[i])
            row = {"name": c["name"], "note": c["note"], "n": N,
                   "median_ms": round(med, 2),
                   "mean_ms": round(statistics.mean(frame_ms[i]), 2),
                   "max_ms": round(max(frame_ms[i]), 2),
                   "fps_median": round(1000.0 / med, 1),
                   "hook_roundtrip_us": round(statistics.median(hook_us[i]), 1),
                   "status": st[:200], "mr": mr[:400], "screen": scr[:200]}
            if TIMING:
                csv_path = "%s/%s-timing.csv" % (WORK, c["name"])
                q.hook("timing save %s" % csv_path)
                row["stage_median_ms"] = stage_medians(csv_path, N)
            print("%-26s %8.2f ms  %6.1f fps   (mean %7.2f, max %7.2f, "
                  "hook %5.1f us)"
                  % (c["name"], row["median_ms"], row["fps_median"],
                     row["mean_ms"], row["max_ms"],
                     row["hook_roundtrip_us"]))
            # the model's own counters, so a row that did less work than it
            # should is visible instead of being read as a speed-up
            print("    %s" % st.replace("ok ", "", 1)[:150])
            if mr.startswith("ok "):
                print("    %s" % mr.replace("ok ", "", 1)[:150])
            if scr.startswith("ok ") and "stages=0" not in scr:
                print("    screen: %s" % scr.replace("ok ", "", 1)[:150])
            if TIMING:
                print("    stages (median ms): %s" % " ".join(
                    "%s=%.2f" % kv for kv in row["stage_median_ms"].items()
                    if kv[1] > 0))
            rows.append(row)
    return rows


print("# bench-vivian-mr: %d frames per configuration, %d warm-up"
      % (N, WARMUP))
mach = machine()
print("# machine: %s" % json.dumps(mach, sort_keys=True))
print("# other containers sharing these cores at the start:")
print(loadavg())

# the frames: painted once each, reused by every configuration
F_BY = write_frames("%s/by.ppm" % WORK, BY_W, BY_H, paint(BY_W, BY_H))
F_BY_MR = write_frames("%s/by-mr.ppm" % WORK, BY_MR_W, BY_H,
                       paint(BY_MR_W, BY_H, alpha_half=True), alpha_half=True)
F_DPU = write_frames("%s/dpu.ppm" % WORK, DPU_W, DPU_H, paint(DPU_W, DPU_H))
F_DPU_MR = write_frames("%s/dpu-mr.ppm" % WORK, DPU_MR_W, DPU_H,
                        paint(DPU_MR_W, DPU_H, alpha_half=True),
                        alpha_half=True)

# a camera recording at the panel size, so the camera path does real work;
# with --distinct, long enough that every kept frame gets a new camera frame
# and a new head pose
CAM_W, CAM_H = BY_W // 2, BY_H // 2
CAM_FRAMES = 4 if DISTINCT == 1 else WARMUP + N + 2
REC = "%s/camrec" % WORK if CAM_FRAMES == 4 else \
      "%s/camrec-%d" % (WORK, CAM_FRAMES)
if not os.path.isdir(REC):
    camgen.write_recording(REC, frames=CAM_FRAMES, w=CAM_W, h=CAM_H,
                           yaw=0.02, shift_x=0.01)

TABLES = ROOT + "/out/b13/qtest/tables"
if not os.path.isdir(TABLES):
    subprocess.run([sys.executable,
                    ROOT + "/userspace/tools/screen-tables.py",
                    "write", TABLES], check=True, capture_output=True)

cfg("tap-only-bypass", {"frame-eyes": "off"}, F_BY,
                "the frame tap alone: the eye backend is off (the default)")
cfg("bypass-eyes", {"frame-eyes": "on", "frame-eye-split": "lr"},
                F_BY, "B13: 3552x3840 -> two panels, no MR")
cfg("bypass-mr", {"frame-eyes": "on", "frame-alpha": "split",
                              "frame-eye-split": "same",
                              "frame-mr-camera": "rgb:10/200/60"}, F_BY_MR,
                "B18d: 7104x3840, blend against a constant camera")
cfg("bypass-mr-cam", {"frame-eyes": "on", "frame-alpha": "split",
                                  "frame-eye-split": "same",
                                  "frame-mr-camera": "dir:%s" % REC},
                F_BY_MR, "B18c: camera recording, reproject=off (scaled)")
cfg("bypass-mr-reproject",
                {"frame-eyes": "on", "frame-alpha": "split",
                 "frame-eye-split": "same",
                 "frame-mr-camera": "dir:%s" % REC,
                 "frame-mr-reproject": "homography"}, F_BY_MR,
                "B18c: the planar homography, per pixel per eye")
cfg("bypass-mr-screen",
                {"frame-eyes": "on", "frame-alpha": "split",
                 "frame-eye-split": "same",
                 "frame-mr-camera": "dir:%s" % REC,
                 "frame-mr-reproject": "homography",
                 "frame-screen-chroma": "%s/chroma-test.json" % TABLES,
                 "frame-screen-uniformity": "%s/uniformity-test.json" % TABLES,
                 "frame-screen-gamma": "%s/gamma-test.json" % TABLES,
                 "frame-screen-tonemap": "%s/tonemap-test.json" % TABLES,
                 "frame-screen-lut3d": "%s/lut3d-test.json" % TABLES},
                F_BY_MR, "B18e: all five screen stages on top")
cfg("dpu-eyes", {"frame-eyes": "on", "frame-eye-link": "dpu",
                             "frame-eye-unfold": "passthrough",
                             "frame-mark": "optional",
                             "frame-eye-split": "lr"}, F_DPU,
                "4160x2176, unfold=passthrough (the DFS unfold is measured "
                "by qtest-vivian-eyes at the stand-in size only)")
cfg("dpu-mr", {"frame-eyes": "on", "frame-eye-link": "dpu",
                           "frame-eye-unfold": "passthrough",
                           "frame-mark": "optional",
                           "frame-alpha": "split",
                           "frame-eye-split": "same",
                           "frame-mr-camera": "dir:%s" % REC}, F_DPU_MR,
                "8320x2176 with the alpha half")

GROUP = 4
rows = []
for _i in range(0, len(CFGS), GROUP):
    rows += drive([c for c in CFGS[_i:_i + GROUP]
                   if not ONLY or c["name"] in ONLY])

print()
END_LOAD = loadavg()
print("# machine at the end: %s" % END_LOAD)
JSON_OUT = JSON_OUT or "%s/bench.json" % WORK
with open(JSON_OUT, "w") as fp:
    json.dump({"machine": mach, "load_end": END_LOAD, "n": N,
               "warmup": WARMUP, "distinct": DISTINCT, "timing": TIMING,
               "dump": not NO_DUMP,
               "rows": rows}, fp, indent=1, sort_keys=True)
    fp.write("\n")
print("# %s" % JSON_OUT)
