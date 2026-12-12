#!/usr/bin/env python3
"""The MR camera path on the simulator's RENDERED room, not on a synthetic
pattern.

The M4 session's `psl-sim camera <recording> <out>` writes a camera frame
directory that this model's `frame-mr-camera=dir:` reads. Everything else is
already checked against synthetic recordings in qtest-vivian-eyes.py section
13; what is new here is only that a directory which came out of the room
renderer is read correctly, that the per-frame choice and the reprojection
agree with an independent implementation, and that the camera pixels arrive on
the panel where that implementation says they should.

The oracle is userspace/tools/mr-camgen.py (`load` / `pick` / `head_at` /
`expect`), which implements the convention separately from the model; it is
pointed at the simulator's directory here instead of one it wrote itself.

The directory is mounted read-only at /simcam. Nothing here writes to it.
"""

import os
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql                                           # noqa: E402

SIMCAM = os.environ.get("SIMCAM_DIR", "/simcam")
HOST = os.environ.get("PSL_WORK", "") + "/simulator/out/camera"
if not os.path.isdir("/simcam") and not os.path.isdir(HOST):
    # the rendered sample comes from the simulator session; without it there is
    # nothing to check here, and that is not a failure of this module
    print("# skipped: no rendered camera directory at %s" % HOST)
    print("# 0 checks, 0 failed")
    sys.exit(0)
ql.ensure_container(__file__, "%s:/simcam:ro" % HOST)

import importlib.util                                           # noqa: E402


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


camgen = _load("mr_camgen", "/stageb/userspace/tools/mr-camgen.py")
fmtool = _load("frame_mark", "/stageb/userspace/tools/frame-mark.py")

OUT = "/stageb/out/b13/camsim"
WORK = OUT
os.makedirs(WORK, exist_ok=True)

n_check = n_fail = 0


def check(ok, what):
    global n_check, n_fail
    n_check += 1
    if not ok:
        n_fail += 1
    print("%s %s" % ("ok  " if ok else "FAIL", what))


def kv(s):
    return dict(p.split("=", 1) for p in s.split() if "=" in p)


def ppm_read(path):
    with open(path, "rb") as fp:
        data = fp.read()
    parts = []
    i = 0
    while len(parts) < 4:
        while data[i:i + 1].isspace():
            i += 1
        if data[i:i + 1] == b"#":
            while data[i:i + 1] != b"\n":
                i += 1
            continue
        j = i
        while not data[j:j + 1].isspace():
            j += 1
        parts.append(data[i:j])
        i = j
    assert parts[0] == b"P6", parts[0]
    return int(parts[1]), int(parts[2]), bytearray(data[i + 1:])


def write_ppm(path, w, h, px):
    with open(path, "wb") as fp:
        fp.write(b"P6\n%d %d\n255\n" % (w, h))
        fp.write(bytes(px))
    return path


def dumps(d, eye):
    p = "%s/%s" % (d, eye)
    return sorted(f for f in os.listdir(p) if f.endswith(".ppm")) \
        if os.path.isdir(p) else []


def px_at(px, w, x, y):
    o = (y * w + x) * 3
    return (px[o], px[o + 1], px[o + 2])


# ------------------------------------------------------------------ the input
# calib says the eyes are 320x240, so a panel of exactly that size makes the
# identity homography land pixel for pixel and keeps the comparison readable.
calib, cam, head = camgen.load(SIMCAM)
EW, EH = calib["eyes"][0]["w"], calib["eyes"][0]["h"]
print("# %s: %d camera records, %d head records, plane %.3f m, eyes %dx%d"
      % (SIMCAM, len(cam), len(head), calib["plane_m"], EW, EH))

# the link frame: left half premultiplied graphics, right half alpha.
# top band opaque (graphics only), the rest transparent (camera only), so one
# frame checks both halves of the blend.
BAND = 24
CELL = 4            # 64 band cells need 256 px; the panel is 320 wide


def link_frame(n):
    """One double-wide link frame carrying frame number n: the picture half is
    black with the frame-number band in its first rows, the alpha half is 255
    over the band (the convention) and 0 below it, so the rendered room shows
    through everywhere else."""
    pic = bytearray(EW * EH * 3)
    fmtool.draw_band(pic, EW, EH, n, kind=0, cell=CELL)
    px = bytearray(EW * 2 * EH * 3)
    for y in range(EH):
        for x in range(EW):
            o = (y * EW + x) * 3
            d = (y * EW * 2 + x) * 3
            px[d], px[d + 1], px[d + 2] = pic[o], pic[o + 1], pic[o + 2]
            a = 255 if y < BAND else 0
            d = (y * EW * 2 + EW + x) * 3
            px[d] = px[d + 1] = px[d + 2] = a
    return write_ppm("%s/link-%d.ppm" % (WORK, n), EW * 2, EH, px)


props = {"frame-eyes": "on", "frame-alpha": "split", "frame-eye-split": "same",
         "frame-mr-camera": "dir:%s" % SIMCAM,
         "frame-mr-reproject": "homography",
         "frame-mark-cell": CELL}

print("== 1. the rendered directory is read")
d = "%s/run" % WORK
subprocess.run(["rm", "-rf", d], check=False)
with ql.VivianQTest(transcript="%s/camsim.transcript" % OUT,
                    props=dict(props, **{"frame-dir": d})) as q:
    st = kv(q.hook("eyes mr"))
    check(st["cam"] == "dir" and st["recs"] == str(len(cam))
          and st["head"] == str(len(head))
          and st["plane_m"] == "%.3f" % calib["plane_m"],
          "the model reads the same record counts and plane distance as the "
          "oracle: recs=%s head=%s plane_m=%s" % (st["recs"], st["head"],
                                                  st["plane_m"]))
    check(st["reproj"] == "homography" and st["inject"] == "off",
          "reprojection is on and no fault is injected")

    print("== 2. three display frames: the chosen record and the blend")
    for n in (1, 2, 7):
        q.hook("frame replay %s" % link_frame(n))
        st = kv(q.hook("eyes mr"))
        expl = camgen.expect(SIMCAM, "L", n, (EW, EH), (0, 0))
        expr = camgen.expect(SIMCAM, "R", n, (EW, EH), (0, 0))
        check(st["camframe"] == "%d/%d" % (expl["camframe"],
                                           expr["camframe"])
              and st["display"] == str(expl["display"])
              and st["expose"] == "%d/%d" % (expl["expose"], expr["expose"]),
              "frame %d: the camera record chosen per eye, the display time "
              "and both exposure times are the oracle's (oracle "
              "camframe=%s/%s display=%s expose=%s/%s; model camframe=%s "
              "display=%s expose=%s)"
              % (n, expl["camframe"], expr["camframe"], expl["display"],
                 expl["expose"], expr["expose"], st["camframe"],
                 st["display"], st["expose"]))
        check(st["oob"] == "0",
              "frame %d: no eye pixel maps outside the camera image" % n)

    # the last frame's panels, pixel against pixel
    for eye, exp in (("L", camgen.expect(SIMCAM, "L", 7, (EW, EH), (0, 0))),
                     ("R", camgen.expect(SIMCAM, "R", 7, (EW, EH), (0, 0)))):
        name = dumps(d, "eye" + eye)[-1]
        pw, ph, out = ppm_read("%s/eye%s/%s" % (d, eye, name))
        iw, ih, img = ppm_read("%s/%s" % (SIMCAM, exp["image"]))
        check((pw, ph) == (EW, EH) and (iw, ih) == (EW, EH),
              "eye %s: panel and rendered camera image are both %dx%d"
              % (eye, EW, EH))
        bad = []
        for y in range(BAND, ph, 3):
            for x in range(0, pw, 5):
                src = camgen.eye_to_cam(
                    calib, 1 if eye == "R" else 0,
                    1 if eye == "R" else 0,
                    camgen.head_at(head, exp["display"]),
                    camgen.head_at(head, exp["expose"]),
                    x + 0.5, y + 0.5)
                sx = min(iw - 1, max(0, int(src[0])))
                sy = min(ih - 1, max(0, int(src[1])))
                if px_at(out, pw, x, y) != px_at(img, iw, sx, sy):
                    bad.append((x, y))
        check(not bad, "eye %s: where alpha is 0 the panel carries the "
              "rendered room at the pixel the oracle's homography points at "
              "(%d of the sampled points differ)" % (eye, len(bad)))
        lw, lh, link = ppm_read("%s/link-7.ppm" % WORK)
        # Rows 0..CELL-1 are the model's OWN band, drawn over the blend with
        # frame-mark-cell / frame-mark-origin (so with CELL=4 it is 4 rows
        # tall, not 8); compare the link graphics below it.
        bad = [(x, y) for y in range(CELL, BAND, 3) for x in range(0, pw, 5)
               if px_at(out, pw, x, y) != px_at(link, lw, x, y)]
        check(not bad, "eye %s: where alpha is 255 the panel carries the "
              "graphics alone, the rendered room does not show through "
              "(%d differ)" % (eye, len(bad)))
        try:
            got = fmtool.read_band(out, pw, ph, cell=CELL)
        except Exception as exc:                            # noqa: BLE001
            got = "raised %s" % exc
        check(got == (7, 1 if eye == "L" else 2, 0),
              "eye %s: the panel's own band is on top and names frame 7 and "
              "that eye: %s" % (eye, got))

print("== 3. the evidence line")
with open("%s/camsim.transcript" % OUT) as fp:
    tr = fp.read()
exp = camgen.expect(SIMCAM, "L", 1, (EW, EH), (0, 0))
want = ("S frame cam eye=L cam=0 camframe=%d expose=%d display=%d "
        "reproj=homography oob=0" % (exp["camframe"], exp["expose"],
                                     exp["display"]))
check(want in tr, "the transcript names the rendered record it used: %s"
      % want)

print("== 5. the recording format's field name")
# the recording format calls the time "t"; the camera generator writes
# "sim_time_ns". Both must be read, so that a camera directory can simply be
# part of a recording directory (the coordinator's item 2).
import json                                                     # noqa: E402

tdir = "%s/t-field" % WORK
os.makedirs(tdir, exist_ok=True)
with open("%s/calib.json" % SIMCAM) as fp:
    cal = json.load(fp)
with open("%s/calib.json" % tdir, "w") as fp:
    json.dump(cal, fp)
with open("%s/camera.jsonl" % tdir, "w") as fp:
    for i, r in enumerate(cam[:4]):
        r = dict(r)
        r["t"] = r.pop("sim_time_ns")       # the recording format's name
        fp.write(json.dumps(r) + "\n")
with open("%s/head.jsonl" % tdir, "w") as fp:
    for r in head[:4]:
        r = dict(r)
        r["t"] = r.pop("sim_time_ns")
        fp.write(json.dumps(r) + "\n")
for name in os.listdir(SIMCAM):
    if name.endswith(".ppm"):
        # a link left by a run with another SIMCAM (container /simcam vs. the native macOS path)
        # dangles here: replace any link that does not point at this run's sample
        src, dst = "%s/%s" % (SIMCAM, name), "%s/%s" % (tdir, name)
        if os.path.islink(dst) and os.readlink(dst) != src:
            os.unlink(dst)
        os.path.lexists(dst) or os.symlink(src, dst)
d2 = "%s/run-t" % WORK
subprocess.run(["rm", "-rf", d2], check=False)
with ql.VivianQTest(transcript="none",
                    props=dict(props, **{"frame-dir": d2,
                                         "frame-mr-camera": "dir:%s" % tdir})
                    ) as q:
    st = kv(q.hook("eyes mr"))
    check(st["recs"] == "4" and st["head"] == "4",
          "a directory whose streams use the recording format's \"t\" is read "
          "the same way: recs=%s head=%s" % (st["recs"], st["head"]))
    q.hook("frame replay %s" % link_frame(1))
    st = kv(q.hook("eyes mr"))
    check(st["camframe"] == "1/2" and st["expose"] == "0/0",
          "...and the per-eye choice is the same as with sim_time_ns: %s"
          % st["camframe"])

# a stream with neither name is still refused, and the message says both
bad = "%s/no-field" % WORK
os.makedirs(bad, exist_ok=True)
with open("%s/calib.json" % bad, "w") as fp:
    json.dump(cal, fp)
with open("%s/camera.jsonl" % bad, "w") as fp:
    r = dict(cam[0])
    r.pop("sim_time_ns")
    fp.write(json.dumps(r) + "\n")
with open("%s/head.jsonl" % bad, "w") as fp:
    fp.write(json.dumps(head[0]) + "\n")
def realize_error(p):
    """QEMU writes a property error to fd 2, which the child inherits."""
    saved = os.dup(2)
    path = "%s/stderr.txt" % WORK
    with open(path, "w+") as fp:
        os.dup2(fp.fileno(), 2)
        try:
            with ql.VivianQTest(props=p, transcript="none") as q:
                q.hook("eyes status")
            raised = False
        except Exception:                                       # noqa: BLE001
            raised = True
        finally:
            os.dup2(saved, 2)
            os.close(saved)
    with open(path) as fp:
        return raised, fp.read()


raised, err = realize_error(dict(props,
                                 **{"frame-dir": "%s/run-bad" % WORK,
                                    "frame-mr-camera": "dir:%s" % bad}))
check(raised and "no sim_time_ns (or t)" in err,
      "a record with no time field at all is still refused at realize, and "
      "the message names both spellings (%s)"
      % (err.strip().splitlines() or ["accepted"])[-1][-60:])

print("== 4. the oracle's own self-test")
r = subprocess.run([sys.executable, "/stageb/userspace/tools/mr-camgen.py",
                    "selftest"], capture_output=True, text=True)
tail = [l for l in r.stdout.splitlines() if "checks" in l]
check(r.returncode == 0, "mr-camgen's self-test passes, so the expectations "
      "above come from a checked independent implementation: %s" % tail)

print("# %d checks, %d failed" % (n_check, n_fail))
sys.exit(1 if n_fail else 0)
