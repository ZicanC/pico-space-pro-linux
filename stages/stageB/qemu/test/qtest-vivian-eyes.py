#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-eyes - the B13 eye backend of vivian-ep (docs/b13-eye-backend.md).

What this covers without a guest (the frame tap itself is qtest-vivian-frame.py):
  * the backend starts disconnected: with the default properties an input frame
    produces no eye output at all, and that is visible in the evidence table,
    not only in a hook reply;
  * the three eye layouts (lr, same, tb - all ASSUMPTIONS, see the doc): the
    output pixels are compared against the input region pixel by pixel, so a
    wrong region, a mirrored region or an off-by-one edge fails here;
  * panel fit: "crop" pads with black and crops, "nearest" samples at the
    centre of the output pixel (hand-computed samples);
  * the frame number and the eye travel in the output pixels: each dump is
    decoded again with userspace/tools/frame-mark.py, which must read back the
    input's frame number and kind eyeL / eyeR;
  * the visible tag (frame-eye-tag=corner): turning it on must change ONLY the
    output - the input dump has to stay byte-identical;
  * the four fault injections and the reverse cases they serve:
      - "eyes off" at runtime    -> input recorded, no eye frames
      - eyes fault drop          -> no eye frames for that input
      - eyes fault stale         -> the eye frames carry the PREVIOUS frame
                                    number and the previous pixels
      - eyes fault swap          -> the left panel carries the right region
    each asserted on the evidence table and the dumped pixels;
  * a fault armed for a frame number (at=<frame>) waits for that frame, and
    one armed for a frame already past applies from the next input;
  * property validation at realize time and the hook's argument errors;
  * determinism: two identical runs produce byte-identical transcripts.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-eyes.py
"""

import importlib.util
import json
import math
import os
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)
_spec = importlib.util.spec_from_file_location(
    "frame_mark", "/stageb/userspace/tools/frame-mark.py")
fmtool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fmtool)

OUT = "/stageb/out/p3/a/qtest"
WORK = "/stageb/out/b13/qtest"
CELL = 8
MARK_CELLS = 64

checks = 0
failures = []


def check(cond, what):
    global checks
    checks += 1
    if not cond:
        failures.append(what)
        print("FAIL %s" % what)
    else:
        print("ok   %s" % what)


def body(w, h):
    """A deterministic pattern in which every pixel names its own column and
    row, so a region cut can be checked without trusting a second copy."""
    rgb = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            p = (y * w + x) * 3
            rgb[p] = x & 0xFF
            rgb[p + 1] = y & 0xFF
            rgb[p + 2] = (x >> 8) & 0xFF
    return rgb


def marked(w, h, frame_no):
    rgb = body(w, h)
    fmtool.draw_band(rgb, w, h, frame_no, kind=0, cell=CELL)
    return rgb


def write_ppm(path, w, h, rgb):
    with open(path, "wb") as fp:
        fp.write(b"P6\n%d %d\n255\n" % (w, h))
        fp.write(bytes(rgb))
    return path


def px(rgb, w, x, y):
    p = (y * w + x) * 3
    return tuple(rgb[p:p + 3])


def rows_of(d):
    with open(os.path.join(d, "frames.csv")) as fp:
        head = fp.readline().lstrip("#").strip().split(",")
        return [dict(zip(head, line.strip().split(","))) for line in fp
                if line.strip()]


def kv(reply):
    assert reply.startswith("ok "), reply
    out = {}
    for tok in reply[3:].split(" "):
        k, _, v = tok.partition("=")
        out[k] = v
    return out


def dumps(d, kind):
    p = os.path.join(d, kind)
    return sorted(f for f in os.listdir(p) if f.endswith(".ppm"))


def read_dump(d, name):
    return fmtool.ppm_read(os.path.join(d, name))


def fresh(name):
    d = "%s/%s" % (WORK, name)
    subprocess.run(["rm", "-rf", d], check=False)
    return d


os.makedirs(WORK, exist_ok=True)
os.makedirs(OUT, exist_ok=True)

W, H = 1024, 64                      # lr -> two 512x64 eyes: the band just fits
IN1 = write_ppm(f"{WORK}/in-f7.ppm", W, H, marked(W, H, 7))
IN2 = write_ppm(f"{WORK}/in-f8.ppm", W, H, marked(W, H, 8))
IN3 = write_ppm(f"{WORK}/in-f9.ppm", W, H, marked(W, H, 9))
SRC = marked(W, H, 7)

# ------------------------------------------- 1. the backend starts off
print("== 1. disconnected by default")
d = fresh("off")
with ql.VivianQTest(transcript=f"{OUT}/eyes-off.transcript",
                    props={"frame-dir": d}) as q:
    st = kv(q.hook("eyes status"))
    check(st["on"] == "0", "eyes status says on=0 by default: %s" % st)
    check(st["split"] == "lr" and st["fit"] == "crop" and st["tag"] == "0" and
          st["panel"] == "auto" and st["fault"] == "none:0",
          "the defaults are lr / crop / no tag / auto panel / no fault: %s" % st)
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    st = kv(q.hook("eyes status"))
    check(st["in"] == "0" and st["out"] == "0",
          "a disconnected backend counts nothing: %s" % st)
    check(dumps(d, "eyeL") == [] and dumps(d, "eyeR") == [],
          "no eye dumps while the backend is disconnected")
    rows = rows_of(d)
    check(len(rows) == 1 and rows[0]["kind"] == "in",
          "the evidence table holds the input only (%d rows)" % len(rows))
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    skips = [x for x in ev if x and x["event"] == "skip"]
    check(len(skips) == 1 and skips[0]["kv"]["why"] == "off",
          "one 'X frame skip why=off' line: %s" % skips)
    check(not [x for x in ev if x and x["event"] == "out"],
          "no 'S frame out' line")

# ------------------------------------------- 2. lr split, exact pixels
print("== 2. lr split")
d = fresh("lr")
with ql.VivianQTest(transcript=f"{OUT}/eyes-lr.transcript",
                    props={"frame-dir": d, "frame-eyes": "on"}) as q:
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    st = kv(q.hook("eyes status"))
    check(st["on"] == "1" and st["in"] == "1" and st["out"] == "2" and
          st["skipped"] == "0", "one input, two outputs: %s" % st)
    L, R = dumps(d, "eyeL"), dumps(d, "eyeR")
    check(L == ["000000-f000007.ppm"] and R == ["000000-f000007.ppm"],
          "both eyes dumped as 000000-f000007.ppm: %s %s" % (L, R))

    lw, lh, lrgb = read_dump(d, "eyeL/" + L[0])
    rw, rh, rrgb = read_dump(d, "eyeR/" + R[0])
    check((lw, lh) == (512, 64) and (rw, rh) == (512, 64),
          "each eye is 512x64 (got %sx%s, %sx%s)" % (lw, lh, rw, rh))
    check(fmtool.read_band(lrgb, lw, lh) == (7, 1, 0),
          "the left dump's band reads frame 7, kind eyeL")
    check(fmtool.read_band(rrgb, rw, rh) == (7, 2, 0),
          "the right dump's band reads frame 7, kind eyeR")
    # outside the band (y >= CELL) every pixel must be the input pixel
    bad = []
    for y in (CELL, CELL + 1, 31, 63):
        for x in (0, 1, 255, 511):
            if px(lrgb, lw, x, y) != px(SRC, W, x, y):
                bad.append(("L", x, y, px(lrgb, lw, x, y), px(SRC, W, x, y)))
            if px(rrgb, rw, x, y) != px(SRC, W, x + 512, y):
                bad.append(("R", x, y, px(rrgb, rw, x, y),
                            px(SRC, W, x + 512, y)))
    check(not bad, "left = columns 0..511, right = columns 512..1023: %s"
          % bad[:3])

    rows = rows_of(d)
    check(len(rows) == 3, "3 rows: one input, two eyes (got %d)" % len(rows))
    er = [r for r in rows if r["kind"] in ("eyeL", "eyeR")]
    check(all(r["frame_no"] == "7" and r["frame_no_src"] == "pixel" and
              r["source"] == "backend" and r["status"] == "ok" and
              r["width"] == "512" and r["height"] == "64" and
              r["stride"] == "1536" and r["format"] == "RGB8" for r in er),
          "both eye rows: frame 7 from the pixels, 512x64, source=backend: %s"
          % er)
    check(er[0]["kind"] == "eyeL" and er[1]["kind"] == "eyeR",
          "the left eye is recorded before the right one")

    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    eyes = [x for x in ev if x and x["event"] == "eyes"]
    outs = [x for x in ev if x and x["event"] == "out"]
    check(len(eyes) == 1 and eyes[0]["kv"]["frame"] == "7" and
          eyes[0]["kv"]["swap"] == "0" and eyes[0]["kv"]["stale"] == "0" and
          eyes[0]["kv"]["split"] == "lr",
          "one 'S frame eyes' line for the frame: %s" % eyes)
    check(len(outs) == 2 and [x["kv"]["kind"] for x in outs] ==
          ["eyeL", "eyeR"], "two 'S frame out' lines, left then right")
    attach = [x for x in ev if x and x["event"] == "eyes-attach"]
    check(len(attach) == 1 and attach[0]["kv"]["panel"] == "auto",
          "one attach line: %s" % attach)

# ------------------------------------------- 3. same and tb
print("== 3. same / tb splits")
d = fresh("same")
with ql.VivianQTest(props={"frame-dir": d, "frame-eyes": "on",
                           "frame-eye-split": "same"}) as q:
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    lw, lh, lrgb = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check((lw, lh) == (1024, 64), "split=same gives the full 1024x64")
    check(fmtool.read_band(lrgb, lw, lh) == (7, 1, 0),
          "the band of the full-size left eye reads frame 7, kind eyeL")
    check(px(lrgb, lw, 1023, 63) == px(SRC, W, 1023, 63),
          "the last pixel of the frame is in the left eye too")
    rw, rh, rrgb = read_dump(d, "eyeR/" + dumps(d, "eyeR")[0])
    check(lrgb[lw * CELL * 3:] == rrgb[rw * CELL * 3:],
          "with split=same both eyes carry the same picture below the band")
    check(lrgb[:lw * CELL * 3] != rrgb[:rw * CELL * 3],
          "but their bands differ (eyeL vs eyeR)")

TBW, TBH = 512, 128
TBSRC = marked(TBW, TBH, 11)
IN_TB = write_ppm(f"{WORK}/in-tb.ppm", TBW, TBH, TBSRC)
d = fresh("tb")
with ql.VivianQTest(props={"frame-dir": d, "frame-eyes": "on",
                           "frame-eye-split": "tb"}) as q:
    check(q.hook(f"frame replay {IN_TB}") == "ok seq=0 frame=11", "replay f11")
    lw, lh, lrgb = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    rw, rh, rrgb = read_dump(d, "eyeR/" + dumps(d, "eyeR")[0])
    check((lw, lh) == (512, 64) and (rw, rh) == (512, 64),
          "split=tb halves the height")
    check(px(lrgb, lw, 7, 20) == px(TBSRC, TBW, 7, 20),
          "the left eye is the top half")
    check(px(rrgb, rw, 7, 20) == px(TBSRC, TBW, 7, 20 + 64),
          "the right eye is the bottom half")

# ------------------------------------------- 4. panel fit
print("== 4. panel fit")
d = fresh("crop")
with ql.VivianQTest(props={"frame-dir": d, "frame-eyes": "on",
                           "frame-eye-panel": "600x80"}) as q:
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    lw, lh, lrgb = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check((lw, lh) == (600, 80), "the panel is 600x80")
    check(px(lrgb, lw, 100, 30) == px(SRC, W, 100, 30),
          "the region sits at the top left of the panel")
    check(px(lrgb, lw, 511, 30) == px(SRC, W, 511, 30),
          "the last region column is kept")
    check(px(lrgb, lw, 512, 30) == (0, 0, 0) and
          px(lrgb, lw, 599, 79) == (0, 0, 0),
          "everything past the region is black padding")
    check(px(lrgb, lw, 100, 63) == px(SRC, W, 100, 63) and
          px(lrgb, lw, 100, 64) == (0, 0, 0),
          "the padding starts right after the last region row")

d = fresh("nearest")
with ql.VivianQTest(props={"frame-dir": d, "frame-eyes": "on",
                           "frame-eye-panel": "256x32",
                           "frame-eye-fit": "nearest"}) as q:
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    lw, lh, lrgb = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check((lw, lh) == (256, 32), "the panel is 256x32")
    # nearest: sx = floor((2x+1) * 512 / (2*256)) = 2x+1, sy = 2y+1
    bad = [(x, y) for x in (0, 1, 128, 255) for y in (8, 16, 31)
           if px(lrgb, lw, x, y) != px(SRC, W, 2 * x + 1, 2 * y + 1)]
    check(not bad, "nearest samples the centre of each output pixel: %s" % bad)
    rows = [r for r in rows_of(d) if r["kind"] == "eyeL"]
    check(rows[0]["frame_no"] == "-1" and rows[0]["frame_no_src"] == "none",
          "a panel narrower than 64 cells carries no band, and the table "
          "says so: %s" % rows[0])

# ------------------------------------------- 5. the visible tag
print("== 5. visible tag")
d_notag = fresh("tag-off")
with ql.VivianQTest(props={"frame-dir": d_notag, "frame-eyes": "on"}) as q:
    q.hook(f"frame replay {IN1}")
d_tag = fresh("tag-on")
with ql.VivianQTest(props={"frame-dir": d_tag, "frame-eyes": "on",
                           "frame-eye-tag": "corner"}) as q:
    check(kv(q.hook("eyes status"))["tag"] == "1", "eyes status says tag=1")
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")

with open(os.path.join(d_notag, "in", dumps(d_notag, "in")[0]), "rb") as a, \
     open(os.path.join(d_tag, "in", dumps(d_tag, "in")[0]), "rb") as b:
    check(a.read() == b.read(),
          "turning the tag on leaves the INPUT dump byte-identical")
with open(os.path.join(d_notag, "eyeL", dumps(d_notag, "eyeL")[0]), "rb") as a,\
     open(os.path.join(d_tag, "eyeL", dumps(d_tag, "eyeL")[0]), "rb") as b:
    check(a.read() != b.read(), "but the eye dump changes")
lw, lh, lrgb = read_dump(d_tag, "eyeL/" + dumps(d_tag, "eyeL")[0])
rw, rh, rrgb = read_dump(d_tag, "eyeR/" + dumps(d_tag, "eyeR")[0])
check(px(lrgb, lw, 4, CELL + 4) == (255, 255, 255) and
      px(lrgb, lw, 2 * CELL + 4, CELL + 4) != (255, 255, 255),
      "the left eye's tag is one square")
check(px(rrgb, rw, 4, CELL + 4) == (255, 255, 255) and
      px(rrgb, rw, 2 * CELL + 4, CELL + 4) == (255, 255, 255),
      "the right eye's tag is two squares (asymmetric)")
check(fmtool.read_band(lrgb, lw, lh) == (7, 1, 0),
      "the tag does not disturb the band")

# ------------------------------------------- 6. fault injection
print("== 6. fault injection")
d = fresh("faults")
with ql.VivianQTest(transcript=f"{OUT}/eyes-faults.transcript",
                    props={"frame-dir": d, "frame-eyes": "on",
                           "frame-eye-tag": "corner"}) as q:
    # a good frame first, so "stale" has something to replay
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    good_l = open(os.path.join(d, "eyeL/000000-f000007.ppm"), "rb").read()

    check(q.hook("eyes fault drop 1") == "ok", "arm drop for 1 frame")
    check(q.hook(f"frame replay {IN2}") == "ok seq=1 frame=8", "replay f8")
    check(dumps(d, "eyeL") == ["000000-f000007.ppm"],
          "the dropped frame produced no eye dump: %s" % dumps(d, "eyeL"))
    st = kv(q.hook("eyes status"))
    check(st["in"] == "2" and st["out"] == "2" and st["skipped"] == "1" and
          st["fault"] == "drop:0", "drop disarmed itself: %s" % st)

    check(q.hook("eyes fault stale 1") == "ok", "arm stale for 1 frame")
    check(q.hook(f"frame replay {IN3}") == "ok seq=2 frame=9", "replay f9")
    # "stale" repeats what the panels last actually showed, which is frame 7:
    # frame 8 was dropped, so it never reached a panel and is not stashed
    # (docs/b13-eye-backend.md section 4).
    L = dumps(d, "eyeL")
    check(L == ["000000-f000007.ppm", "000001-f000007.ppm"],
          "the stale output repeats the last frame the panels showed: %s" % L)
    lw, lh, lrgb = read_dump(d, "eyeL/000001-f000007.ppm")
    check(fmtool.read_band(lrgb, lw, lh) == (7, 1, 0),
          "the stale eye frame's band reads 7 while the input was 9")
    check(open(os.path.join(d, "eyeL/000001-f000007.ppm"), "rb").read() ==
          good_l, "and its pixels are byte-identical to the earlier output")
    rows = [r for r in rows_of(d) if r["kind"] == "eyeL"]
    check([r["frame_no"] for r in rows] == ["7", "7"],
          "the evidence table shows 7 twice for an input run of 7, 8, 9 - a "
          "frame number that stands still is what the display test looks "
          "for: %s" % [r["frame_no"] for r in rows])

    check(q.hook("eyes fault swap 1") == "ok", "arm swap for 1 frame")
    check(q.hook(f"frame replay {IN1}") == "ok seq=3 frame=7", "replay f7 again")
    lw, lh, lrgb = read_dump(d, "eyeL/000002-f000007.ppm")
    check(fmtool.read_band(lrgb, lw, lh) == (7, 1, 0),
          "the swapped frame still calls the left panel eyeL")
    check(px(lrgb, lw, 7, 30) == px(SRC, W, 7 + 512, 30),
          "but the left panel carries the RIGHT region")
    check(px(lrgb, lw, 4, CELL + 4) == (255, 255, 255) and
          px(lrgb, lw, 2 * CELL + 4, CELL + 4) == (255, 255, 255),
          "and the visible tag on the left panel is the right eye's two "
          "squares, which is how a swap is seen from the outside")

    check(q.hook("eyes fault none") == "ok", "disarm")
    check(kv(q.hook("eyes status"))["fault"] == "none:0", "fault is none:0")
    check(q.hook("eyes fault bogus") == "err arg", "unknown fault -> err arg")
    check(q.hook("eyes fault drop 0") == "err arg", "drop 0 -> err arg")
    check(q.hook("eyes fault") == "err arg", "fault without a kind -> err arg")
    check(q.hook("eyes split sideways") == "err arg", "bad split -> err arg")
    check(q.hook("eyes tag maybe") == "err arg", "bad tag -> err arg")
    check(q.hook("eyes nonsense") == "unknown", "unknown subcommand")

    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    faults = [x["kv"]["kind"] for x in ev if x and x["event"] == "fault"]
    check(faults == ["drop", "stale", "swap", "none"],
          "every armed fault left an X line: %s" % faults)
    eyes = [x for x in ev if x and x["event"] == "eyes"]
    # three lines, not four: the dropped frame never reaches a panel, so it
    # leaves only the skip line
    check([x["kv"]["stale"] for x in eyes] == ["0", "1", "0"] and
          [x["kv"]["swap"] for x in eyes] == ["0", "0", "1"],
          "the eye lines mark which frame was stale and which was swapped: %s"
          % [(x["kv"]["stale"], x["kv"]["swap"]) for x in eyes])
    skips = sorted({x["kv"]["why"] for x in ev if x and x["event"] == "skip"})
    check(skips == ["drop"], "the only skip reason was 'drop': %s" % skips)

d = fresh("stale-first")
with ql.VivianQTest(props={"frame-dir": d, "frame-eyes": "on"},
                    transcript=f"{OUT}/eyes-stale-first.transcript") as q:
    check(q.hook("eyes fault stale 2") == "ok", "arm stale before any frame")
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    check(q.hook(f"frame replay {IN2}") == "ok seq=1 frame=8", "replay f8")
    L = dumps(d, "eyeL")
    check(L == ["000000-f000007.ppm", "000001-f000007.ppm"],
          "with nothing shown yet the first frame passes through and the "
          "second one freezes on it: %s" % L)
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    why = [x["kv"]["why"] for x in ev if x and x["event"] == "skip"]
    check(why == ["stale-none"],
          "and the pass-through is recorded as why=stale-none: %s" % why)

# ------------------------------------------- 6b. fault at a frame number
# "eyes fault <kind> <n> at=<frame>": the fault waits for an input with that
# frame number (or a later one). psl displaytest uses it at GPU speed, where
# the hook can arrive several frames after the harness chose the run of frames.
print("== 6b. fault at a frame number")
d = fresh("fault-at")
with ql.VivianQTest(transcript=f"{OUT}/eyes-fault-at.transcript",
                    props={"frame-dir": d, "frame-eyes": "on"}) as q:
    check(q.hook("eyes fault drop 1 at=9") == "ok", "arm drop for frame 9")
    st = kv(q.hook("eyes status"))
    check(st["fault"] == "drop:1" and st["fault_at"] == "9",
          "status shows the pending fault and its frame: %s" % st)
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    check(q.hook(f"frame replay {IN2}") == "ok seq=1 frame=8", "replay f8")
    check(dumps(d, "eyeL") == ["000000-f000007.ppm", "000001-f000008.ppm"],
          "frames 7 and 8 come before at=9 and pass: %s" % dumps(d, "eyeL"))
    check(kv(q.hook("eyes status"))["fault"] == "drop:1",
          "the fault is still armed after frames before at=")
    check(q.hook(f"frame replay {IN3}") == "ok seq=2 frame=9", "replay f9")
    check(dumps(d, "eyeL") == ["000000-f000007.ppm", "000001-f000008.ppm"],
          "frame 9 is dropped: %s" % dumps(d, "eyeL"))
    st = kv(q.hook("eyes status"))
    check(st["fault"] == "drop:0" and st["fault_at"] == "-1",
          "and the fault disarmed itself: %s" % st)

    # stale at=8: frame 7 passes, frame 8 repeats frame 7
    check(q.hook("eyes fault stale 1 at=8") == "ok", "arm stale for frame 8")
    check(q.hook(f"frame replay {IN1}") == "ok seq=3 frame=7", "replay f7")
    check(q.hook(f"frame replay {IN2}") == "ok seq=4 frame=8", "replay f8")
    L = dumps(d, "eyeL")
    check(L[-2:] == ["000002-f000007.ppm", "000003-f000007.ppm"],
          "frame 7 passes, frame 8 shows frame 7 again: %s" % L)

    # a hook that arrives late (at= already passed) applies from the next input
    check(q.hook("eyes fault drop 1 at=5") == "ok", "arm drop for frame 5 (past)")
    check(q.hook(f"frame replay {IN3}") == "ok seq=5 frame=9", "replay f9")
    check(len(dumps(d, "eyeL")) == 4, "the next input (9) is dropped: %s" % dumps(d, "eyeL"))

    check(q.hook("eyes fault drop 1 at=") == "err arg", "at= without a number -> err arg")
    check(q.hook("eyes fault drop 1 at=x") == "err arg", "at=x -> err arg")
    check(q.hook("eyes fault drop 1 at=-3") == "err arg", "negative at= -> err arg")
    check(q.hook("eyes fault drop 1 bogus") == "err arg", "unknown word -> err arg")
    check(kv(q.hook("eyes status"))["fault"] == "drop:0",
          "a rejected hook does not arm anything")

    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    starts = [(x["kv"]["kind"], x["kv"]["at"], x["kv"]["frame"]) for x in ev
              if x and x["event"] == "fault-start"]
    check(starts == [("drop", "9", "9"), ("stale", "8", "8"), ("drop", "5", "9")],
          "each fault records the frame it started on: %s" % starts)
    armed = [x["kv"].get("at") for x in ev if x and x["event"] == "fault"]
    check(armed == ["9", "8", "5"], "and the X line carries at=: %s" % armed)

# ------------------------------------------- 7. runtime disconnect
print("== 7. runtime disconnect")
d = fresh("unplug")
with ql.VivianQTest(props={"frame-dir": d, "frame-eyes": "on"}) as q:
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    check(q.hook("eyes off") == "ok", "disconnect the backend")
    check(q.hook(f"frame replay {IN2}") == "ok seq=1 frame=8", "replay f8")
    check(dumps(d, "eyeL") == ["000000-f000007.ppm"],
          "nothing is produced while the backend is unplugged")
    check(q.hook("eyes on") == "ok", "plug it back in")
    check(q.hook(f"frame replay {IN3}") == "ok seq=2 frame=9", "replay f9")
    check(dumps(d, "eyeL") == ["000000-f000007.ppm", "000001-f000009.ppm"],
          "and it resumes: %s" % dumps(d, "eyeL"))
    st = kv(q.hook("eyes status"))
    check(st["in"] == "2" and st["out"] == "4",
          "the unplugged frame is not counted as an input: %s" % st)
    frows = [r for r in rows_of(d) if r["kind"] == "in"]
    check(len(frows) == 3,
          "all three inputs are still recorded (%d)" % len(frows))

# ------------------------------------------- 8. property validation
print("== 8. property validation")
def realize_error(props):
    """Run one device and return what it printed on stderr. QEMU writes the
    property error to fd 2, which the child inherits, so capture it there."""
    saved = os.dup(2)
    path = "%s/stderr.txt" % WORK
    with open(path, "w+") as fp:
        os.dup2(fp.fileno(), 2)
        try:
            with ql.VivianQTest(props=props, transcript="none") as q:
                q.hook("eyes status")
            raised = False
        except Exception:                 # noqa: BLE001 - expected
            raised = True
        finally:
            os.dup2(saved, 2)
            os.close(saved)
    with open(path) as fp:
        return raised, fp.read()


for prop, val, want in [
        ("frame-eyes", "maybe", "frame-eyes must be"),
        ("frame-eye-split", "diagonal", "frame-eye-split must be"),
        ("frame-eye-panel", "0x10", "frame-eye-panel must be"),
        ("frame-eye-panel", "abc", "frame-eye-panel must be"),
        ("frame-eye-panel", "512x64x2", "frame-eye-panel must be"),
        ("frame-eye-panel", "99999x64", "frame-eye-panel must be"),
        ("frame-eye-fit", "bilinear", "frame-eye-fit must be"),
        ("frame-eye-tag", "yes", "frame-eye-tag must be")]:
    raised, err = realize_error({prop: val})
    check(raised and want in err, "%s=%s is refused at realize with the "
          "intended message (%s)" % (prop, val,
          (err.strip().splitlines() or ["accepted"])[-1][-70:]))

# ------------------------------------------- 9. determinism
print("== 9. determinism")
sums = []
for i in (1, 2):
    d = fresh("det%d" % i)
    t = f"{OUT}/eyes-det{i}.transcript"
    with ql.VivianQTest(transcript=t,
                        props={"frame-dir": d, "frame-eyes": "on",
                               "frame-eye-tag": "corner"}) as q:
        q.hook(f"frame replay {IN1}")
        q.hook("eyes fault swap 1")
        q.hook(f"frame replay {IN2}")
        q.flush()
    with open(t) as fp:
        sums.append([l for l in fp if not l.startswith("#")])
check(sums[0] == sums[1], "two identical runs: byte-identical transcripts")

# ------------------------------------- the DPU link entry (B16 preparation)
# frame-eye-link=dpu plus the pluggable unfold stage. No DFS value is involved:
# only that the entry exists, that the region is still half the frame, that the
# panel defaults to the plan's DPU size, that the unfold runs, and that nothing
# of this happens in the default (bypass) configuration.
print("== 10. the DPU link entry and the unfold stage")
d = fresh("dpu-default")
with ql.VivianQTest(transcript=f"{OUT}/eyes-link-default.transcript",
                    props={"frame-dir": d, "frame-eyes": "on"}) as q:
    st = kv(q.hook("eyes status"))
    check(st["link"] == "bypass" and st["unfold"] == "passthrough" and
          st["geom"] == "0",
          "the default link is bypass with the passthrough unfold: %s" % st)
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    w, h, _ = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check((w, h) == (W // 2, H),
          "bypass still produces a %dx%d panel (got %dx%d)" % (W // 2, H, w, h))

# a small stand-in for a DPU frame: the sizes of the real link are 4160x2176
# and 3552x3840, which a qtest cannot paint in reasonable time, so the panel is
# set explicitly here and the nominal-size check is exercised on purpose.
d = fresh("dpu-small")
with ql.VivianQTest(transcript=f"{OUT}/eyes-link-dpu.transcript",
                    props={"frame-dir": d, "frame-eyes": "on",
                           "frame-eye-link": "dpu",
                           "frame-eye-panel": "600x80"}) as q:
    st = kv(q.hook("eyes status"))
    check(st["link"] == "dpu" and st["unfold"] == "passthrough",
          "link=dpu, unfold=passthrough: %s" % st)
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    st = kv(q.hook("eyes status"))
    check(st["out"] == "2" and st["skipped"] == "0",
          "both eyes come out of the dpu path: %s" % st)
    check(st["geom"] == "1",
          "the input was not the nominal 4160x2176, and that is counted: %s"
          % st)
    w, h, px = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check((w, h) == (600, 80), "the panel is the requested 600x80")
    check(fmtool.read_band(px, w, h) == (7, 1, 0),
          "the left panel still carries frame 7, kind eyeL")
    wr, hr, pxr = read_dump(d, "eyeR/" + dumps(d, "eyeR")[0])
    check(fmtool.read_band(pxr, wr, hr) == (7, 2, 0),
          "the right panel carries frame 7, kind eyeR")
    # passthrough = crop / pad: the region's first row must appear unchanged
    # (below the marker band, which both writes over)
    row = H // 2
    src_row = [SRC[(row * W + x) * 3] for x in range(0, W // 2)]
    got_row = [px[(row * w + x) * 3] for x in range(0, min(w, W // 2))]
    check(src_row[:len(got_row)] == got_row,
          "the unfold passed the pixels through unchanged (row %d)" % row)
    check(all(px[(row * w + x) * 3] == 0 for x in range(W // 2, w)),
          "and padded the rest of the row with black")
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    att = [x for x in ev if x and x["event"] == "eyes-attach"]
    check(len(att) == 1 and att[0]["kv"]["link"] == "dpu" and
          att[0]["kv"]["unfold"] == "passthrough",
          "the attach line records link and unfold: %s" % att)
    geom = [x for x in ev if x and x["event"] == "eyes-geom"]
    check(len(geom) == 1 and geom[0]["kv"]["want"] == "4160x2176" and
          geom[0]["kv"]["got"] == "1024x64",
          "one X frame eyes-geom line with both sizes: %s" % geom)

# the panel defaults to the plan's DPU size when nothing else is asked for
d = fresh("dpu-auto")
with ql.VivianQTest(transcript="none",
                    props={"frame-dir": d, "frame-eyes": "on",
                           "frame-eye-link": "dpu", "frame-max": "1"}) as q:
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=7", "replay f7")
    w, h, _ = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check((w, h) == (3552, 3840),
          "with no frame-eye-panel the dpu path uses 3552x3840 (got %dx%d)"
          % (w, h))

# property validation
def realize_error(props):
    saved = os.dup(2)
    path = f"{WORK}/stderr-link.txt"
    with open(path, "w+") as fp:
        os.dup2(fp.fileno(), 2)
        try:
            with ql.VivianQTest(props=props, transcript="none") as q:
                q.hook("eyes status")
            raised = False
        except Exception:                 # noqa: BLE001 - expected
            raised = True
        finally:
            os.dup2(saved, 2)
            os.close(saved)
    with open(path) as fp:
        return raised, fp.read()


for prop, val, want in [
        ("frame-eye-link", "dsi", "frame-eye-link must be"),
        ("frame-eye-unfold", "magic", "frame-eye-unfold must be")]:
    raised, err = realize_error({prop: val})
    check(raised and want in err,
          "%s=%s is refused at realize (%s)" % (prop, val, want))

raised, err = realize_error({"frame-eye-unfold": "dfs"})
check(not raised, "frame-eye-unfold=dfs now realizes (stage B16): %s" % err)

# ------------------------------- the DFS unfold stage (stage B16)
# The model's unfold (vivian-eyes-dfs.c) is a SECOND implementation of the
# algorithm the reference decoder in userspace/dfs/ implements. Here the model
# decodes a frame whose metadata row this test writes itself, and the result is
# compared against hand-computed positions; the reference decoder is compared
# against the same frame by userspace/dfs/selftest.py. Only the geometry is
# compared: the model does nearest neighbour only.
print("== 11. the DFS unfold stage")

DFS_N = 172
DFS_MARK, DFS_SF_ONE = 240, 4096
DFS_I = dict(start=0, crc_lo=2, crc_hi=3, fs_mode=6, info=8, ho=28, vo=29,
             tcxo=30, tcyo=35, tcxi=40, tcyi=72, sfx=104, sfy=136, end=168)

# A reduced geometry so a qtest can paint it: per eye 1376x64 (the carrier row
# is exactly 1376 px), panel 2064x96. Same zone widths as
# userspace/dfs/params/selftest.params.
DW, DH = 1376, 64
DPW, DPH = 2064, 96
DZX = (256, 304, 944, 304, 256)
DZY = (8, 20, 40, 20, 8)
DZSF = (1024, 2048, 4096, 2048, 1024)


def cum(ws):
    out, acc = [], 0
    for w in ws:
        acc += w
        out.append(acc)
    return out


DTCXO, DTCYO = cum(DZX), cum(DZY)
DTCXI = cum([w * s // DFS_SF_ONE for w, s in zip(DZX, DZSF)])
DTCYI = cum([w * s // DFS_SF_ONE for w, s in zip(DZY, DZSF)])


def dfs_crc(elems):
    import zlib
    data = b"".join(struct.pack("<H", v & 0xFFFF) for v in elems[4:168])
    return zlib.crc32(data) & 0xFFFFFFFF


def dfs_meta(start=DFS_MARK, end=DFS_MARK, fs_mode=2, crc=None,
             tcxo=None, in_wh=(DW, DH), tcxi=None):
    e = [0] * DFS_N
    e[DFS_I["start"]] = start
    e[4] = e[5] = 1
    e[DFS_I["fs_mode"]] = fs_mode
    e[DFS_I["info"] + 4], e[DFS_I["info"] + 5] = in_wh
    e[DFS_I["info"] + 6], e[DFS_I["info"] + 7] = DPW, DPH
    e[DFS_I["ho"]], e[DFS_I["vo"]] = DPW // 32, DPH // 32
    e[DFS_I["tcxo"]:DFS_I["tcxo"] + 5] = list(tcxo or DTCXO)
    e[DFS_I["tcyo"]:DFS_I["tcyo"] + 5] = DTCYO
    e[DFS_I["tcxi"]:DFS_I["tcxi"] + 5] = list(tcxi or DTCXI)
    e[DFS_I["tcyi"]:DFS_I["tcyi"] + 5] = DTCYI
    e[DFS_I["sfx"]:DFS_I["sfx"] + 5] = list(DZSF)
    e[DFS_I["sfy"]:DFS_I["sfy"] + 5] = list(DZSF)
    e[DFS_I["end"]] = end
    c = dfs_crc(e) if crc is None else crc
    e[DFS_I["crc_lo"]] = c & 0xFFFF
    e[DFS_I["crc_hi"]] = (c >> 16) & 0xFFFF
    return e


def dfs_frame(elems, row_pos="top", pattern=None):
    """A 2752x64 frame: a coordinate pattern plus the metadata row of
    docs/b15-comparison.md "载体层" in both eyes."""
    w, h = 2 * DW, DH
    px = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            o = (y * w + x) * 3
            if pattern == "pulse":
                v = 255 if (x, y) == (DTCXI[1] + 5, DTCYI[1] + 3) else 0
                px[o] = px[o + 1] = px[o + 2] = v
            else:
                px[o] = (x // 8) & 0xFF
                px[o + 1] = (y // 8) & 0xFF
                px[o + 2] = 0xC0
    row = 0 if row_pos == "top" else h - 1
    for eye in (0, 1):
        for n in range(DFS_N * 8):
            v = elems[n // 8]
            b0 = (v >> (2 * (n % 8))) & 1
            b1 = (v >> (2 * (n % 8) + 1)) & 1
            o = ((row * w) + eye * DW + n) * 3
            px[o] = 255 if b0 else 0
            px[o + 1] = 255 if b1 else 0
            px[o + 2] = 255 if (b0 and b1) else 0
    return w, h, px


def write_raw(path, w, h, px):
    with open(path, "wb") as fp:
        fp.write(b"P6\n%d %d\n255\n" % (w, h))
        fp.write(bytes(px))
    return path


def dumps_maybe(d, kind):
    """dumps() for a case where the panel may never have been written."""
    try:
        return dumps(d, kind)
    except FileNotFoundError:
        return []


# frame-mark=optional for most of these frames: they carry a metadata row
# instead of a marker band. The two together are checked at the end of this
# section.
DPROPS = {"frame-eyes": "on", "frame-eye-link": "dpu",
          "frame-eye-unfold": "dfs", "frame-mark": "optional",
          "frame-eye-panel": "%dx%d" % (DPW, DPH)}

d = fresh("dfs-good")
w, h, px = dfs_frame(dfs_meta())
f_good = write_raw("%s/dfs-good.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript=f"{OUT}/eyes-dfs.transcript",
                    props=dict(DPROPS, **{"frame-dir": d})) as q:
    st = kv(q.hook("eyes dfs"))
    check(st["dfsrow"] == "top" and st["dfsinvalid"] == "preset",
          "the dfs stage defaults to row=top, invalid=preset: %s" % st)
    check(q.hook(f"frame replay {f_good}").startswith("ok seq=0"),
          "replay the dfs frame (it carries no marker band)")
    st = kv(q.hook("eyes dfs"))
    check(st["dfsframe"] == "2" and st["dfspreset"] == "0" and
          st["dfsrefuse"] == "0",
          "both eyes took their zones from the frame's own metadata: %s" % st)
    check(st["dfsredundancy"] == "0",
          "the B redundancy bit agreed on every carrier pixel")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check((pw, ph) == (DPW, DPH), "the panel is %dx%d" % (DPW, DPH))

    # hand-computed control points, the same rule the reference decoder uses
    def at(x, y):
        o = (y * pw + x) * 3
        return out[o], out[o + 1], out[o + 2]

    def src(x, y):
        o = (y * w + x) * 3
        return px[o], px[o + 1], px[o + 2]

    y_out = DTCYO[1] + 1
    y_in = DTCYI[1] + 1
    check(all(at(DTCXO[1] + u, y_out) == src(DTCXI[1] + u, y_in)
              for u in range(DZX[2])),
          "the 1:1 centre zone is copied pixel for pixel (%d px)" % DZX[2])
    check(at(0, y_out) == src(0, y_in) and at(3, y_out) == src(0, y_in) and
          at(4, y_out) == src(1, y_in),
          "x zone 0 (1/4): panel 0..3 read input 0, panel 4 reads input 1")
    pwr, phr, outr = read_dump(d, "eyeR/" + dumps(d, "eyeR")[0])

    def atr(x, y):
        o = (y * pwr + x) * 3
        return outr[o], outr[o + 1], outr[o + 2]

    check(atr(DTCXO[1], y_out) == src(DW + DTCXI[1], y_in),
          "the right panel reads the second half of the frame")
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    dfs = [x for x in ev if x and x["event"] == "dfs"]
    check(len(dfs) == 2 and all(x["kv"]["zones"] == "frame" for x in dfs) and
          {x["kv"]["eye"] for x in dfs} == {"L", "R"},
          "two 'S frame dfs' lines, one per eye, both zones=frame: %s"
          % [x["kv"] for x in dfs])
    check(all(x["kv"]["issues"] == "0" for x in dfs),
          "and neither reports an issue")

# a single-pixel pulse inside the 1:1 zone lands on exactly one panel pixel
d = fresh("dfs-pulse")
w, h, px = dfs_frame(dfs_meta(), pattern="pulse")
f_pulse = write_raw("%s/dfs-pulse.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript="none",
                    props=dict(DPROPS, **{"frame-dir": d})) as q:
    q.hook(f"frame replay {f_pulse}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    lit = [(x, y) for y in range(DTCYO[0], ph) for x in range(pw)
           if out[(y * pw + x) * 3:(y * pw + x) * 3 + 3] != b"\x00\x00\x00"]
    check(lit == [(DTCXO[1] + 5, DTCYO[1] + 3)],
          "a pulse at input (%d,%d) lands exactly at panel (%d,%d): %s"
          % (DTCXI[1] + 5, DTCYI[1] + 3, DTCXO[1] + 5, DTCYO[1] + 3, lit[:3]))

# The whole panel against a straight port of the per-pixel unfold that the
# index tables replaced (M5.11): byte for byte, both eyes, for the frame's own
# zones, then a second zone set in the same run (the tables must be rebuilt),
# then the first again, then broken metadata on the preset (whose bounds lie
# past this reduced panel, so most of it stays black).
DFS_PRESET = dict(tcxo=(512, 1216, 2336, 3040, 3552),
                  tcxi=(128, 480, 1600, 1952, 2080),
                  tcyo=(640, 1344, 2496, 3200, 3840),
                  tcyi=(160, 512, 1664, 2016, 2176),
                  sfx=DZSF, sfy=DZSF, in_w=DW, in_h=DH)


def ref_nearest(i0, u, sf, lo, hi):
    pos2 = 2 * i0 * DFS_SF_ONE + (2 * u + 1) * sf
    if pos2 < DFS_SF_ONE:
        return lo
    idx = pos2 // (2 * DFS_SF_ONE)          # (pos2 - SF_ONE + SF_ONE) / 2 SF_ONE
    return min(max(idx, lo), hi)


def ref_unfold(z, src, sw, rx, pw, ph):
    out = bytearray(pw * ph * 3)
    for zy in range(5):
        oy0, oy1 = (z["tcyo"][zy - 1] if zy else 0), z["tcyo"][zy]
        iy0, iy1 = (z["tcyi"][zy - 1] if zy else 0), z["tcyi"][zy]
        if oy1 <= oy0 or oy1 > ph or iy1 > z["in_h"] or iy1 == 0:
            continue
        for oy in range(oy0, oy1):
            sy = ref_nearest(iy0, oy - oy0, z["sfy"][zy], iy0, iy1 - 1)
            for zx in range(5):
                ox0, ox1 = (z["tcxo"][zx - 1] if zx else 0), z["tcxo"][zx]
                ix0, ix1 = (z["tcxi"][zx - 1] if zx else 0), z["tcxi"][zx]
                if ox1 <= ox0 or ox1 > pw or ix1 > z["in_w"] or ix1 == 0:
                    continue
                for ox in range(ox0, ox1):
                    sx = ref_nearest(ix0, ox - ox0, z["sfx"][zx], ix0, ix1 - 1)
                    i = (sy * sw + rx + sx) * 3
                    o = (oy * pw + ox) * 3
                    out[o:o + 3] = src[i:i + 3]
    return bytes(out)


DZX2 = (240, 328, 936, 304, 256)            # same totals, other zone widths
Z1 = dict(tcxo=DTCXO, tcyo=DTCYO, tcxi=DTCXI, tcyi=DTCYI, sfx=DZSF,
          sfy=DZSF, in_w=DW, in_h=DH)
Z2 = dict(Z1, tcxo=cum(DZX2),
          tcxi=cum([w * s // DFS_SF_ONE for w, s in zip(DZX2, DZSF)]))
d = fresh("dfs-whole")
seq = []
for name, meta, z in (("zones 1", dfs_meta(), Z1),
                      ("zones 2", dfs_meta(tcxo=Z2["tcxo"], tcxi=Z2["tcxi"]), Z2),
                      ("zones 1 again", dfs_meta(), Z1),
                      ("preset", dfs_meta(end=0), DFS_PRESET)):
    w, h, px = dfs_frame(meta)
    seq.append((name, write_raw("%s/dfs-whole-%d.ppm" % (WORK, len(seq)), w, h,
                                px), z, bytes(px)))
with ql.VivianQTest(transcript="none",
                    props=dict(DPROPS, **{"frame-dir": d})) as q:
    for _, f, _, _ in seq:
        q.hook(f"frame replay {f}")
    st = kv(q.hook("eyes dfs"))
    check(st["dfsframe"] == "6" and st["dfspreset"] == "2",
          "three frames decoded from their own metadata, one on the preset: %s"
          % st)
    for eye, rx in (("eyeL", 0), ("eyeR", DW)):
        names = dumps(d, eye)
        check(len(names) == len(seq), "%s: one panel per frame" % eye)
        for (name, _, z, src), dump in zip(seq, names):
            pw, ph, out = read_dump(d, "%s/%s" % (eye, dump))
            want = ref_unfold(z, src, 2 * DW, rx, DPW, DPH)
            check((pw, ph) == (DPW, DPH) and bytes(out) == want,
                  "%s, %s: the whole panel equals the per-pixel unfold "
                  "byte for byte" % (eye, name))

# broken metadata: each of the three actions
for name, meta, action, want_zones, want_dump in (
        ("end marker cleared", dfs_meta(end=0), "preset", "preset", True),
        ("one CRC bit flipped", dfs_meta(crc=dfs_crc(dfs_meta()) ^ 1),
         "preset", "preset", True),
        ("fs_mode 7", dfs_meta(fs_mode=7), "preset", "preset", True),
        ("a bound past the panel",
         dfs_meta(tcxo=DTCXO[:4] + [DPW + 16]), "preset", "preset", True),
        ("end marker cleared", dfs_meta(end=0), "refuse", None, False),
        ("end marker cleared", dfs_meta(end=0), "hold", None, False)):
    d = fresh("dfs-bad-%s-%d" % (action, checks))
    w, h, px = dfs_frame(meta)
    f = write_raw("%s/dfs-bad.ppm" % WORK, w, h, px)
    with ql.VivianQTest(transcript=f"{OUT}/eyes-dfs-{action}.transcript",
                        props=dict(DPROPS, **{"frame-dir": d,
                                              "frame-eye-dfs-invalid": action})
                        ) as q:
        q.hook(f"frame replay {f}")
        st = kv(q.hook("eyes dfs"))
        q.flush()
        ev = [ql.parse_line(x) for x in q.transcript_lines()]
        if want_zones:
            check(st["dfspreset"] == "2" and st["dfsframe"] == "0",
                  "%s with action=%s: both eyes fall back to the preset"
                  % (name, action))
            lines = [x for x in ev if x and x["event"] == "dfs"]
            check(len(lines) == 2 and
                  all(x["kv"]["zones"] == want_zones and
                      int(x["kv"]["issues"]) > 0 for x in lines),
                  "...and the record says zones=%s with issues>0" % want_zones)
            check(want_dump == bool(dumps_maybe(d, "eyeL")),
                  "...and a panel is still produced")
        else:
            check(st["dfsrefuse"] == "2" and st["dfsframe"] == "0",
                  "%s with action=%s: both eyes are refused" % (name, action))
            check(not dumps_maybe(d, "eyeL") and not dumps_maybe(d, "eyeR"),
                  "...and no panel is written at all")
            xs = [x for x in ev if x and x["event"] == "dfs"]
            check(len(xs) == 2 and all(x["kv"]["why"] == "invalid"
                                       for x in xs),
                  "...and two 'X frame dfs why=invalid' lines: %s"
                  % [x["kv"] for x in xs])

# invalid=hold keeps the previous frame's zones
d = fresh("dfs-hold")
w, h, px = dfs_frame(dfs_meta())
f_ok = write_raw("%s/dfs-h-ok.ppm" % WORK, w, h, px)
w, h, px = dfs_frame(dfs_meta(end=0))
f_bad = write_raw("%s/dfs-h-bad.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript="none",
                    props=dict(DPROPS, **{"frame-dir": d,
                                          "frame-eye-dfs-invalid": "hold"})
                    ) as q:
    q.hook(f"frame replay {f_ok}")
    q.hook(f"frame replay {f_bad}")
    st = kv(q.hook("eyes dfs"))
    check(st["dfsframe"] == "2" and st["dfshold"] == "2" and
          st["dfsrefuse"] == "0",
          "action=hold: the good frame is taken, the broken one holds its "
          "zones: %s" % st)
    check(len(dumps(d, "eyeL")) == 2,
          "and both frames produce a panel")

# ...but not zones that were checked for another eye size: the unfold would
# read past this smaller frame (M5.11 review)
d = fresh("dfs-hold-geom")
w, h, px = dfs_frame(dfs_meta(end=0))
hh = DH // 2
f_small = write_raw("%s/dfs-h-small.ppm" % WORK, w, hh, px[:w * hh * 3])
with ql.VivianQTest(transcript=f"{OUT}/eyes-dfs-hold-geom.transcript",
                    props=dict(DPROPS, **{"frame-dir": d,
                                          "frame-eye-dfs-invalid": "hold"})
                    ) as q:
    q.hook(f"frame replay {f_ok}")
    q.hook(f"frame replay {f_small}")
    st = kv(q.hook("eyes dfs"))
    check(st["dfsframe"] == "2" and st["dfshold"] == "0" and
          st["dfsrefuse"] == "2",
          "action=hold after the eye size changed: both eyes refused, the "
          "held zones are not used: %s" % st)
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    xs = [x for x in ev if x and x["event"] == "dfs" and
          x["kv"].get("action") == "hold-geom"]
    check(len(xs) == 2 and all(x["kv"]["held"] == "%dx%d" % (DW, DH) and
                               x["kv"]["now"] == "%dx%d" % (DW, hh)
                               for x in xs),
          "...with two 'action=hold-geom held=%dx%d' lines: %s"
          % (DW, DH, [x["kv"] for x in xs]))
    check(len(dumps(d, "eyeL")) == 1, "and only the first frame has a panel")

# the metadata row at the bottom
d = fresh("dfs-bottom")
w, h, px = dfs_frame(dfs_meta(), row_pos="bottom")
f_bot = write_raw("%s/dfs-bot.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript="none",
                    props=dict(DPROPS, **{"frame-dir": d,
                                          "frame-eye-dfs-row": "bottom"})) as q:
    q.hook(f"frame replay {f_bot}")
    st = kv(q.hook("eyes dfs"))
    check(st["dfsrow"] == "bottom" and st["dfsframe"] == "2",
          "frame-eye-dfs-row=bottom reads the last row: %s" % st)
d = fresh("dfs-bottom-wrong")
with ql.VivianQTest(transcript="none",
                    props=dict(DPROPS, **{"frame-dir": d,
                                          "frame-eye-dfs-invalid": "refuse"})
                    ) as q:
    q.hook(f"frame replay {f_bot}")
    st = kv(q.hook("eyes dfs"))
    check(st["dfsrefuse"] == "2",
          "...and reading that frame with row=top does not silently work")

# the stage is off unless asked for, and the property values are validated
d = fresh("dfs-off")
with ql.VivianQTest(transcript="none",
                    props={"frame-dir": d, "frame-eyes": "on"}) as q:
    check(q.hook("eyes dfs") == "ok dfs=off",
          "without frame-eye-unfold=dfs the stage does not exist")
    st = kv(q.hook("eyes status"))
    check(st["unfold"] == "passthrough" and st["link"] == "bypass",
          "and the defaults are unchanged: %s" % st)
# The marker band and the metadata row in one frame. The band is 64 cells of
# 8 px, so with frame-mark-origin=bl it sits in the last 8 rows and the
# metadata row stays at the top: the two do not overlap. Which position the
# real link uses is NOT established - this only shows both are supported.
d = fresh("dfs-band")
w, h, px_band = dfs_frame(dfs_meta())
fmtool.draw_band(px_band, w, h, 4242, kind=0, cell=8, bottom=True)
f_band = write_raw("%s/dfs-band.ppm" % WORK, w, h, px_band)
with ql.VivianQTest(transcript="none",
                    props=dict(DPROPS, **{"frame-dir": d,
                                          "frame-mark": "require",
                                          "frame-mark-origin": "bl"})) as q:
    r = q.hook(f"frame replay {f_band}")
    check(r == "ok seq=0 frame=4242",
          "a frame with the band at bl and the metadata row at the top is "
          "accepted and its frame number read: %s" % r)
    st = kv(q.hook("eyes dfs"))
    check(st["dfsframe"] == "2" and st["dfsrefuse"] == "0",
          "...and the metadata still decodes from the top row: %s" % st)

for prop, val, want in (("frame-eye-dfs-row", "middle", "must be 'top'"),
                        ("frame-eye-dfs-invalid", "ignore",
                         "must be 'preset'"),
                        ("frame-eye-unfold", "magic", "must be 'passthrough'")):
    raised, err = realize_error(dict(DPROPS, **{prop: val}))
    check(raised and want in err,
          "%s=%s is refused at realize (%s)" % (prop, val, want))

# ------------------------- the MR alpha carrier and the blend (stage B18d)
# docs/b18-mr-plan.md "对接约定（实验格式）": the link frame is twice as wide,
# left half = premultiplied picture, right half = alpha in R/G/B. The blend is
#     out = graphics + (1 - alpha) * camera,  integer: g + ((255-a)*c+127)/255
# EXPERIMENTAL CONVENTION - there is no stock evidence for any of it.
print("== 12. the MR alpha carrier and the blend (stage B18d)")


def mr_frame(w, h, pic, alpha):
    """A double-wide frame: pic(x,y) on the left, alpha(x,y) on the right.
    `alpha` returns one value, written into R, G and B as the convention
    says."""
    px = bytearray(2 * w * h * 3)
    for y in range(h):
        for x in range(w):
            o = (y * 2 * w + x) * 3
            px[o], px[o + 1], px[o + 2] = pic(x, y)
            a = alpha(x, y)
            o = (y * 2 * w + w + x) * 3
            px[o] = px[o + 1] = px[o + 2] = a
    return 2 * w, h, px


def blend1(g, a, c):
    """The convention's integer blend, computed here independently."""
    return min(255, g + ((255 - a) * c + 127) // 255)


MRW, MRH = 256, 32
CAM = (10, 200, 60)
MRPROPS = {"frame-eyes": "on", "frame-alpha": "split",
           "frame-mark": "optional", "frame-eye-split": "same"}

# 1. alpha = 255 everywhere -> the output is the graphics, untouched
# 2. alpha = 0 everywhere   -> the output is graphics + camera
# 3. a vertical alpha ramp  -> every pixel equals the formula
for name, afn in (("opaque", lambda x, y: 255),
                  ("transparent", lambda x, y: 0),
                  ("ramp", lambda x, y: (x * 255) // (MRW - 1))):
    d = fresh("mr-%s" % name)
    w, h, px = mr_frame(MRW, MRH, lambda x, y: (x % 251, y % 253, 7), afn)
    f = write_raw("%s/mr-%s.ppm" % (WORK, name), w, h, px)
    with ql.VivianQTest(transcript=f"{OUT}/eyes-mr-{name}.transcript",
                        props=dict(MRPROPS, **{
                            "frame-dir": d,
                            "frame-mr-camera": "rgb:%d/%d/%d" % CAM})) as q:
        r = q.hook(f"frame replay {f}")
        check(r.startswith("ok seq=0"), "%s: the double-wide frame replays "
              "(%s)" % (name, r))
        pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
        check((pw, ph) == (MRW, MRH),
              "%s: the panel is the PICTURE half's size %dx%d (got %dx%d)"
              % (name, MRW, MRH, pw, ph))
        bad = []
        for y in range(0, ph, 7):
            for x in range(pw):
                g = (x % 251, y % 253, 7)
                a = afn(x, y)
                want = tuple(blend1(g[k], a, CAM[k]) for k in range(3))
                got = tuple(out[(y * pw + x) * 3 + k] for k in range(3))
                if got != want:
                    bad.append((x, y, got, want))
        check(not bad, "%s: every sampled pixel equals the formula "
              "(%d differ, first %s)" % (name, len(bad), bad[:2]))
        if name == "opaque":
            check(all(out[(y * pw + x) * 3] == x % 251
                      for y in range(0, ph, 5) for x in range(0, pw, 5)),
                  "alpha=255: the output IS the graphics half, byte for byte")
        if name == "transparent":
            check(all(tuple(out[(y * pw + x) * 3 + k] for k in range(3)) ==
                      tuple(min(255, (x % 251, y % 253, 7)[k] + CAM[k])
                            for k in range(3))
                      for y in range(0, ph, 5) for x in range(0, pw, 5)),
                  "alpha=0: the output is graphics + camera (black graphics "
                  "would be the camera alone)")
        st = kv(q.hook("eyes mr"))
        check(st["alpha"] == "split" and st["blended"] == "2" and
              st["alphadis"] == "0",
              "%s: both eyes blended, no alpha channel disagreement: %s"
              % (name, st))
        q.flush()
        ev = [ql.parse_line(x) for x in q.transcript_lines()]
        mr = [x for x in ev if x and x["event"] == "mr"]
        check(len(mr) == 2 and {x["kv"]["eye"] for x in mr} == {"L", "R"} and
              all(x["kv"]["cam"] == "rgb" for x in mr),
              "%s: one 'S frame mr' line per eye: %s" % (name, [x["kv"]
                                                               for x in mr]))

# a fully transparent frame with BLACK graphics must equal the camera picture
d = fresh("mr-camera-only")
w, h, px = mr_frame(MRW, MRH, lambda x, y: (0, 0, 0), lambda x, y: 0)
f = write_raw("%s/mr-camonly.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript="none",
                    props=dict(MRPROPS, **{
                        "frame-dir": d,
                        "frame-mr-camera": "rgb:%d/%d/%d" % CAM})) as q:
    q.hook(f"frame replay {f}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check(all(tuple(out[(y * pw + x) * 3 + k] for k in range(3)) == CAM
              for y in range(0, ph, 4) for x in range(0, pw, 4)),
          "fully transparent over black graphics = the camera plane exactly")

# camera source "file:<ppm>": a still exactly the panel's size is used 1:1
d = fresh("mr-file")
still = bytearray(MRW * MRH * 3)
for y in range(MRH):
    for x in range(MRW):
        o = (y * MRW + x) * 3
        still[o], still[o + 1], still[o + 2] = (x % 256), (y * 8) % 256, 9
f_still = write_raw("%s/mr-still.ppm" % WORK, MRW, MRH, still)
w, h, px = mr_frame(MRW, MRH, lambda x, y: (0, 0, 0), lambda x, y: 0)
f = write_raw("%s/mr-file.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript="none",
                    props=dict(MRPROPS, **{
                        "frame-dir": d,
                        "frame-mr-camera": "file:%s" % f_still})) as q:
    q.hook(f"frame replay {f}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    bad = [(x, y) for y in range(0, ph, 3) for x in range(0, pw, 3)
           if tuple(out[(y * pw + x) * 3 + k] for k in range(3)) !=
           tuple(still[(y * MRW + x) * 3 + k] for k in range(3))]
    check(not bad, "camera=file: a panel-sized still over transparent black "
          "graphics comes out unchanged (%d differ)" % len(bad))
    st = kv(q.hook("eyes mr"))
    check(st["cam"] == "file:%dx%d" % (MRW, MRH),
          "...and 'eyes mr' names the still's size: %s" % st)
raised, err = realize_error(dict(MRPROPS, **{
    "frame-mr-camera": "file:/stageb/does-not-exist.ppm"}))
check(raised and "open" in err,
      "a camera still that cannot be read is refused at realize (%s)"
      % err.strip().splitlines()[-1:])
raised, err = realize_error(dict(MRPROPS, **{"frame-mr-camera": "rgb:1,2,3"}))
check(raised and ("'/'" in err or "not found" in err),
      "rgb:R,G,B with commas is refused - QEMU's own option parser cuts the "
      "value at the comma, which is exactly why the separator is '/': %s"
      % err.strip().splitlines()[-1:])
raised, err = realize_error({"frame-eyes": "on", "frame-mr-camera":
                             "rgb:1/2/3"})
check(raised and "frame-alpha=split" in err,
      "a camera without frame-alpha=split is refused, not silently ignored")

# REVERSE CASE 1: frame-mr-inject=alpha-invert must CHANGE the output
d = fresh("mr-invert")
w, h, px = mr_frame(MRW, MRH, lambda x, y: (x % 251, y % 253, 7),
                    lambda x, y: 255)
f = write_raw("%s/mr-inv.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript="none",
                    props=dict(MRPROPS, **{
                        "frame-dir": d, "frame-mr-camera": "rgb:%d/%d/%d" % CAM,
                        "frame-mr-inject": "alpha-invert"})) as q:
    q.hook(f"frame replay {f}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    bad = [(x, y) for y in range(0, ph, 7) for x in range(0, pw, 3)
           if tuple(out[(y * pw + x) * 3 + k] for k in range(3)) !=
           tuple(blend1((x % 251, y % 253, 7)[k], 0, CAM[k])
                 for k in range(3))]
    check(not bad, "inject=alpha-invert: an opaque frame comes out as the "
          "TRANSPARENT result (%d differ)" % len(bad))
    st = kv(q.hook("eyes mr"))
    check(st["inject"] == "alpha-invert",
          "...and the fault is named in 'eyes mr': %s" % st)

# REVERSE CASE 2: without the alpha carrier nothing is blended at all
d = fresh("mr-off")
with ql.VivianQTest(transcript="none",
                    props={"frame-dir": d, "frame-eyes": "on"}) as q:
    check(q.hook("eyes mr") == "ok mr=off alpha=off",
          "with no frame-alpha the MR stage does not exist")
    st = kv(q.hook("eyes status"))
    check(st["unfold"] == "passthrough" and st["link"] == "bypass",
          "and the eye backend's defaults are unchanged: %s" % st)

# REVERSE CASE 3: frame-alpha=split alone splits but does NOT blend
d = fresh("mr-nocam")
w, h, px = mr_frame(MRW, MRH, lambda x, y: (x % 251, y % 253, 7),
                    lambda x, y: 0)
f = write_raw("%s/mr-nocam.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript="none",
                    props=dict(MRPROPS, **{"frame-dir": d})) as q:
    q.hook(f"frame replay {f}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check((pw, ph) == (MRW, MRH) and
          all(out[(y * pw + x) * 3] == x % 251
              for y in range(0, ph, 5) for x in range(0, pw, 5)),
          "frame-alpha=split with no camera: the picture half passes through "
          "untouched even where alpha is 0")

# the alpha half's channels must agree; a disagreement is counted, not hidden
d = fresh("mr-disagree")
w, h, px = mr_frame(MRW, MRH, lambda x, y: (0, 0, 0), lambda x, y: 255)
for k in range(4):                      # break G on four pixels of row 0
    px[(0 * 2 * MRW + MRW + k) * 3 + 1] = 0
f = write_raw("%s/mr-dis.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript="none",
                    props=dict(MRPROPS, **{
                        "frame-dir": d,
                        "frame-mr-camera": "rgb:%d/%d/%d" % CAM})) as q:
    q.hook(f"frame replay {f}")
    st = kv(q.hook("eyes mr"))
    check(st["alphadis"] == "8",
          "4 pixels with a disagreeing alpha channel are counted on both "
          "eyes (8): %s" % st)

# an odd frame width cannot be split in two halves -> refused, not guessed
d = fresh("mr-odd")
px = bytearray(255 * 8 * 3)
f = write_raw("%s/mr-odd.ppm" % WORK, 255, 8, px)
with ql.VivianQTest(transcript=f"{OUT}/eyes-mr-odd.transcript",
                    props=dict(MRPROPS, **{"frame-dir": d})) as q:
    q.hook(f"frame replay {f}")
    st = kv(q.hook("eyes status"))
    check(st["out"] == "0" and st["skipped"] != "0",
          "an odd-width frame is refused, not split by guessing: %s" % st)

# an unexpected (but even) size is recorded once and let through
d = fresh("mr-geom")
w, h, px = mr_frame(MRW, MRH, lambda x, y: (1, 2, 3), lambda x, y: 255)
f = write_raw("%s/mr-geom.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript=f"{OUT}/eyes-mr-geom.transcript",
                    props=dict(MRPROPS, **{"frame-dir": d})) as q:
    q.hook(f"frame replay {f}")
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    g = [x for x in ev if x and x["event"] == "mr-geom"]
    check(len(g) == 1 and g[0]["kv"]["want"] == "7104x3840" and
          g[0]["kv"]["got"] == "%dx%d" % (w, h),
          "a size other than the nominal 7104x3840 is recorded once: %s"
          % [x["kv"] for x in g])
    st = kv(q.hook("eyes status"))
    check(st["out"] == "2", "...and the frame is still turned into 2 panels")

# the dpu path: the alpha half is unfolded with the SAME zones as the picture
d = fresh("mr-dpu")
dmeta = dfs_meta()
w, h, px = dfs_frame(dmeta)
mw = 2 * w
mpx = bytearray(mw * h * 3)
for y in range(h):
    row = px[(y * w) * 3:(y * w + w) * 3]
    mpx[(y * mw) * 3:(y * mw + w) * 3] = row            # picture half
    for x in range(w):                                   # alpha half: 255
        o = (y * mw + w + x) * 3
        mpx[o] = mpx[o + 1] = mpx[o + 2] = 255
f_mrdpu = write_raw("%s/mr-dpu.ppm" % WORK, mw, h, mpx)
with ql.VivianQTest(transcript=f"{OUT}/eyes-mr-dpu.transcript",
                    props=dict(DPROPS, **{
                        "frame-dir": d, "frame-alpha": "split",
                        "frame-mr-camera": "rgb:%d/%d/%d" % CAM})) as q:
    r = q.hook(f"frame replay {f_mrdpu}")
    check(r.startswith("ok seq=0"), "dpu+MR: the 2x-wide frame replays (%s)"
          % r)
    st = kv(q.hook("eyes dfs"))
    check(st["dfsframe"] == "2",
          "dpu+MR: the metadata still comes from the picture half: %s" % st)
    st = kv(q.hook("eyes mr"))
    check(st["blended"] == "2" and st["alphadis"] == "0",
          "dpu+MR: both eyes blended: %s" % st)
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])

    def src_pic(x, y):
        o = (y * mw + x) * 3
        return mpx[o], mpx[o + 1], mpx[o + 2]

    y_out, y_in = DTCYO[1] + 1, DTCYI[1] + 1
    check(all(tuple(out[(y_out * pw + DTCXO[1] + u) * 3 + k]
                    for k in range(3)) == src_pic(DTCXI[1] + u, y_in)
              for u in range(0, DZX[2], 11)),
          "dpu+MR: alpha=255 everywhere, so the 1:1 centre zone is still the "
          "picture pixel for pixel")

# docs/b18-mr-plan.md now writes 255 into the alpha half where the metadata
# row and the frame-number band sit, because the picture half is a CARRIER
# there, not premultiplied picture. First the CURRENT convention: alpha=255 on
# that row leaves the carrier rows exactly as they were, nothing blended.
d = fresh("mr-dpu-metarow-255")
with ql.VivianQTest(transcript="none",
                    props=dict(DPROPS, **{
                        "frame-dir": d, "frame-alpha": "split",
                        "frame-mr-camera": "rgb:%d/%d/%d" % CAM})) as q:
    q.hook(f"frame replay {f_mrdpu}")   # its alpha half is 255 everywhere
    st = kv(q.hook("eyes mr"))
    check(st["clip"] == "0",
          "alpha=255 on the metadata row (the convention): nothing clamps, "
          "so the carrier rows are untouched: %s" % st)
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check(all(tuple(out[(0 * pw + x) * 3 + k] for k in range(3)) ==
              src_pic(x // 4, 0) for x in range(0, DTCXO[0], 37)),
          "...and those rows are the metadata pattern itself, not blended")

# REVERSE CASE: the OLD convention wrote 0 there. Keeping it as a test shows
# what that costs - the carrier is not premultiplied, so the rows come out as
# "metadata pattern + camera" and the clamp counter says so.
d = fresh("mr-dpu-metarow")
mpx3 = bytearray(mpx)
for x in range(w):                      # the alpha half's row 0 -> 0
    o3 = (0 * mw + w + x) * 3
    mpx3[o3] = mpx3[o3 + 1] = mpx3[o3 + 2] = 0
f3 = write_raw("%s/mr-dpu-metarow.ppm" % WORK, mw, h, mpx3)
with ql.VivianQTest(transcript="none",
                    props=dict(DPROPS, **{
                        "frame-dir": d, "frame-alpha": "split",
                        "frame-mr-camera": "rgb:%d/%d/%d" % CAM})) as q:
    q.hook(f"frame replay {f3}")
    st = kv(q.hook("eyes mr"))
    check(int(st["clip"]) > 0,
          "alpha=0 on the metadata row (the superseded convention): the "
          "carrier is not premultiplied, so the blend clamps and says so "
          "(clip=%s)" % st["clip"])
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    y0 = 0
    # x zone 0 only, where the mapping is the hand-computable 4x upscale
    bad = [x for x in range(0, DTCXO[0], 37)
           if tuple(out[(y0 * pw + x) * 3 + k] for k in range(3)) !=
           tuple(blend1(src_pic(x // 4, 0)[k], 0, CAM[k]) for k in range(3))]
    check(not bad, "...and those rows are metadata+camera, NOT camera alone "
          "(%d of the sampled points differ from the formula)" % len(bad))
    y_out, y_in = DTCYO[1] + 1, DTCYI[1] + 1
    check(tuple(out[(y_out * pw + DTCXO[1]) * 3 + k] for k in range(3)) ==
          src_pic(DTCXI[1], y_in),
          "...while the picture rows, whose alpha stayed 255, are untouched")

# dpu+MR with alpha 0 in a band: the blend follows the zones, not the pixels
d = fresh("mr-dpu-band")
mpx2 = bytearray(mpx)
for y in range(h):
    for x in range(DTCXI[1], DTCXI[2]):          # the 1:1 input zone only
        o = (y * mw + w + x) * 3
        mpx2[o] = mpx2[o + 1] = mpx2[o + 2] = 0
f2 = write_raw("%s/mr-dpu-band.ppm" % WORK, mw, h, mpx2)
with ql.VivianQTest(transcript="none",
                    props=dict(DPROPS, **{
                        "frame-dir": d, "frame-alpha": "split",
                        "frame-mr-camera": "rgb:%d/%d/%d" % CAM})) as q:
    q.hook(f"frame replay {f2}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    y_out, y_in = DTCYO[1] + 1, DTCYI[1] + 1
    bad = [u for u in range(0, DZX[2], 11)
           if tuple(out[(y_out * pw + DTCXO[1] + u) * 3 + k]
                    for k in range(3)) !=
           tuple(blend1(src_pic(DTCXI[1] + u, y_in)[k], 0, CAM[k])
                 for k in range(3))]
    check(not bad, "dpu+MR: the transparent input zone maps to the matching "
          "output zone and blends there (%d differ)" % len(bad))
    check(tuple(out[(y_out * pw + 0) * 3 + k] for k in range(3)) ==
          src_pic(0, y_in),
          "...while x zone 0, whose alpha stayed 255, is untouched")



# ---------------------------------------------------------------------------
# 13. B18c: the camera path - a recording directory, the synthetic
#     calibration and the planar-homography reprojection.
#     docs/b18-mr-model.md section 2. The expected values come from
#     userspace/tools/mr-camgen.py, an independent implementation of the same
#     rule, NOT from this model.
# ---------------------------------------------------------------------------

_cg = importlib.util.spec_from_file_location(
    "mr_camgen", "/stageb/userspace/tools/mr-camgen.py")
camgen = importlib.util.module_from_spec(_cg)
_cg.loader.exec_module(camgen)

_cgrc = subprocess.run([sys.executable, "/stageb/userspace/tools/mr-camgen.py",
                        "selftest"], stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT)
check(_cgrc.returncode == 0,
      "mr-camgen's own self-test passes, so the expected values below come "
      "from a checked independent implementation: %s"
      % [l.lstrip("# ") for l in
         _cgrc.stdout.decode().strip().splitlines()[-1:]])

CW, CH = 512, 64            # camera image = picture half = panel
IV72, IV90 = 13888889, 11111111


def cam_frame(n, alpha_below=0):
    """A double-wide link frame: a black picture with the frame-number band in
    its first rows, and an alpha half that is 255 where the band sits (the
    convention) and `alpha_below` everywhere else."""
    pic = bytearray(CW * CH * 3)
    fmtool.draw_band(pic, CW, CH, n, kind=0, cell=CELL)
    px = bytearray(2 * CW * CH * 3)
    for y in range(CH):
        for x in range(CW):
            o = (y * CW + x) * 3
            d = (y * 2 * CW + x) * 3
            px[d], px[d + 1], px[d + 2] = pic[o], pic[o + 1], pic[o + 2]
            a = 255 if y < CELL else alpha_below
            d = (y * 2 * CW + CW + x) * 3
            px[d] = px[d + 1] = px[d + 2] = a
    return 2 * CW, CH, px


def camprops(d, rec, **kw):
    p = {"frame-eyes": "on", "frame-alpha": "split",
         "frame-eye-split": "same", "frame-dir": d,
         "frame-mr-camera": "dir:%s" % rec}
    p.update(kw)
    return p


def lit_pixels(out, pw, ph, y0=CELL):
    return [(x, y) for y in range(y0, ph) for x in range(pw)
            if out[(y * pw + x) * 3] == 255]


# (a) an identity recording: the camera image lands on the panel 1:1
rec = "%s/camrec-id" % WORK
camgen.write_recording(rec, frames=3, w=CW, h=CH)
img = fmtool.ppm_read("%s/cam0-000001.ppm" % rec)
d = fresh("cam-id")
w, h, px = cam_frame(1)
f = write_raw("%s/cam-id.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript=f"{OUT}/eyes-cam-id.transcript",
                    props=camprops(d, rec,
                                   **{"frame-mr-reproject": "homography"})) as q:
    q.hook(f"frame replay {f}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    iw, ih, ipx = img
    check((pw, ph) == (CW, CH) and (iw, ih) == (CW, CH),
          "camera path: panel and camera image are both %dx%d" % (CW, CH))
    bad = [(x, y) for y in range(CELL, ph) for x in range(0, pw, 7)
           if tuple(out[(y * pw + x) * 3 + k] for k in range(3)) !=
           tuple(ipx[(y * iw + x) * 3 + k] for k in range(3))]
    check(not bad, "identity poses and K_eye == K_cam: the homography is the "
          "identity, so the camera frame lands on the panel pixel for pixel "
          "(%d of the sampled points differ)" % len(bad))
    st = kv(q.hook("eyes mr"))
    exp = camgen.expect(rec, "L", 1, (CW, CH), (0, 0))
    expr = camgen.expect(rec, "R", 1, (CW, CH), (0, 0))
    check(st["cam"] == "dir" and st["reproj"] == "homography" and
          st["camframe"] == "%d/%d" % (exp["camframe"], expr["camframe"]) and
          st["display"] == str(exp["display"]) and
          st["expose"] == "%d/%d" % (exp["expose"], expr["expose"]) and
          st["oob"] == "0",
          "...and the chosen camera frame, exposure and display time match "
          "mr-camgen's own answer %s: %s" % (exp, st))
    check(st["recs"] == "10" and st["head"] == "5" and st["plane_m"] == "2.000",
          "the recording's two streams and the plane distance are read from "
          "the directory: %s" % st)
with open(f"{OUT}/eyes-cam-id.transcript") as fp:
    tr = fp.read()
check("S frame cam eye=L cam=0 camframe=1 expose=0 display=0 "
      "reproj=homography oob=0" in tr,
      "the evidence line names the camera frame, both times and the camera")
check("hp=0.0000/0.0000/0.0000 hq=0.0000/0.0000/0.0000/1.0000" in tr,
      "...and the head pose used at display time")

# (b) three display frames: the camera frame chosen per frame, vs mr-camgen
d = fresh("cam-walk")
files = []
for n in (1, 2, 3):
    w, h, px = cam_frame(n)
    files.append(write_raw("%s/cam-walk-%d.ppm" % (WORK, n), w, h, px))
with ql.VivianQTest(transcript=f"{OUT}/eyes-cam-walk.transcript",
                    props=camprops(d, rec,
                                   **{"frame-mr-reproject": "homography"})) as q:
    got = []
    for n, fn in zip((1, 2, 3), files):
        q.hook(f"frame replay {fn}")
        st = kv(q.hook("eyes mr"))
        got.append((st["camframe"].split("/")[0], st["display"]))
    want = [(str(camgen.expect(rec, "L", n, (CW, CH), (0, 0))["camframe"]),
             str((n - 1) * IV72)) for n in (1, 2, 3)]
    check(got == want,
          "display frames 1..3 pick camera frames %s at the 72 Hz display "
          "times (got %s)" % (want, got))
    st = kv(q.hook("eyes mr"))
    check(st["reuse"] == "0",
          "with a camera as fast as the display nothing is reused: %s" % st)

# (c) a 5-degree yaw with the camera exposed one display frame earlier: the
#     sample moves by fx * tan(theta), and every lit panel pixel maps back to
#     the dot - checked against mr-camgen, not against this model.
yrec = "%s/camrec-yaw" % WORK
camgen.write_recording(yrec, frames=4, w=CW, h=CH, pattern="dot",
                       dot=(CW // 2, CH // 2), yaw=5.0,
                       cam_period_ns=2 * IV72, one_camera=True)
d = fresh("cam-yaw")
w, h, px = cam_frame(2)
f = write_raw("%s/cam-yaw.ppm" % WORK, w, h, px)
with ql.VivianQTest(transcript="none",
                    props=camprops(d, yrec,
                                   **{"frame-mr-reproject": "homography"})) as q:
    q.hook(f"frame replay {f}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    lit = lit_pixels(out, pw, ph)
    check(lit, "yaw: the dot is still on the panel (%d lit pixels)" % len(lit))
    bad = [p for p in lit
           if camgen.expect(yrec, "L", 2, (CW, CH), p)["src"] !=
           (CW // 2, CH // 2)]
    check(lit and not bad,
          "every lit panel pixel samples the camera's lit pixel, by "
          "mr-camgen's own mapping (%d of %d do not)" % (len(bad), len(lit)))
    shift = CW * math.tan(math.radians(5.0))
    dx = min(abs(p[0] - CW // 2) for p in lit)
    check(abs(dx - shift) < 2.0,
          "the dot moved by fx*tan(5deg) = %.1f px (measured %d)"
          % (shift, dx))
    st = kv(q.hook("eyes mr"))
    check(st["camframe"].split("/")[0] == "1" and
          st["expose"].split("/")[0] == "0" and
          st["display"] == str(IV72),
          "the camera frame used was exposed one display frame earlier: %s"
          % st)

# (d) REVERSE CASE: reproject=off on the same recording leaves the dot put
d = fresh("cam-yaw-off")
with ql.VivianQTest(transcript="none", props=camprops(d, yrec)) as q:
    q.hook(f"frame replay {f}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    lit = lit_pixels(out, pw, ph)
    check(lit and all(p[0] == CW // 2 for p in lit),
          "reproject=off (the default): the camera frame is only scaled, so "
          "the dot stays at the centre column (%s)" % lit[:3])
    check(kv(q.hook("eyes mr"))["reproj"] == "off",
          "...and the status says reproj=off")

# (e) REVERSE CASE: frame-mr-inject=cam-stale hands out the previous record
d = fresh("cam-stale")
with ql.VivianQTest(transcript="none",
                    props=camprops(d, rec, **{
                        "frame-mr-reproject": "homography",
                        "frame-mr-inject": "cam-stale"})) as q:
    for n, fn in zip((1, 2, 3), files):
        q.hook(f"frame replay {fn}")
    st = kv(q.hook("eyes mr"))
    fresh_cf = camgen.expect(rec, "L", 3, (CW, CH), (0, 0))["camframe"]
    check(st["inject"] == "cam-stale" and st["stale"] == "on" and
          int(st["camframe"].split("/")[0]) < fresh_cf,
          "inject=cam-stale: display frame 3 gets an older camera frame than "
          "the %d it should (%s)" % (fresh_cf, st))

# (f) a camera slower than the display: the same frame is reused and counted
srec = "%s/camrec-slow" % WORK
camgen.write_recording(srec, frames=4, w=CW, h=CH,
                       cam_period_ns=3 * IV72, one_camera=True)
d = fresh("cam-slow")
with ql.VivianQTest(transcript="none",
                    props=camprops(d, srec,
                                   **{"frame-mr-reproject": "homography"})) as q:
    cfs = []
    for n, fn in zip((1, 2, 3), files):
        q.hook(f"frame replay {fn}")
        cfs.append(kv(q.hook("eyes mr"))["camframe"].split("/")[0])
    st = kv(q.hook("eyes mr"))
    check(cfs == ["1", "1", "1"] and int(st["reuse"]) == 4,
          "a camera 3x slower than the display holds its frame and the reuse "
          "counter sees it (frames %s, %s) - this count is what B18f's "
          "stall rule will be built on" % (cfs, st))

# (g) no camera frame at or before the display time: the frame is skipped and
#     the reason is recorded, rather than a silently black panel
lrec = "%s/camrec-late" % WORK
camgen.write_recording(lrec, frames=3, w=CW, h=CH, one_camera=True)
lines = [l for l in open("%s/camera.jsonl" % lrec) if l.strip()]
with open("%s/camera.jsonl" % lrec, "w") as fp:
    fp.writelines(lines[1:])           # drop the record exposed at t=0
d = fresh("cam-late")
with ql.VivianQTest(transcript=f"{OUT}/eyes-cam-late.transcript",
                    props=camprops(d, lrec,
                                   **{"frame-mr-reproject": "homography"})) as q:
    q.hook(f"frame replay {files[0]}")          # display frame 1, t = 0
    st = kv(q.hook("eyes status"))
    check(st["out"] == "0" and int(st["skipped"]) >= 1,
          "no camera frame at or before display frame 1: the frame is "
          "skipped, not blended with nothing: %s" % st)
    st = kv(q.hook("eyes mr"))
    check(int(st["missing"]) >= 1, "...and counted as missing: %s" % st)
    q.hook(f"frame replay {files[1]}")          # display frame 2 has one
    check(int(kv(q.hook("eyes mr"))["blended"]) >= 1,
          "...while the next display frame, which has a camera frame, blends")
with open(f"{OUT}/eyes-cam-late.transcript") as fp:
    check("X frame cam why=no-frame" in fp.read(),
          "the missing camera frame is an X line with a reason")

# (h) a big yaw pushes part of the panel off the camera image: counted, black
brec = "%s/camrec-bigyaw" % WORK
camgen.write_recording(brec, frames=4, w=CW, h=CH, yaw=30.0,
                       cam_period_ns=2 * IV72, one_camera=True)
d = fresh("cam-oob")
with ql.VivianQTest(transcript="none",
                    props=camprops(d, brec,
                                   **{"frame-mr-reproject": "homography"})) as q:
    q.hook(f"frame replay {f}")
    st = kv(q.hook("eyes mr"))
    check(int(st["oob"]) > 0,
          "a 30-degree yaw sends part of the panel outside the camera image, "
          "and those pixels are counted rather than guessed: %s" % st)

# (i) 90 Hz: the display times, and so the camera frames, change
d = fresh("cam-90")
with ql.VivianQTest(transcript="none",
                    props=camprops(d, rec, **{
                        "frame-mr-reproject": "homography",
                        "frame-mr-hz": "90"})) as q:
    q.hook(f"frame replay {files[1]}")          # display frame 2
    st = kv(q.hook("eyes mr"))
    clk = kv(q.hook("eyes clock"))
    exp = camgen.expect(rec, "L", 2, (CW, CH), (0, 0), hz=90)
    check(clk["interval"] == str(IV90) and st["display"] == str(IV90) and
          st["camframe"].split("/")[0] == str(exp["camframe"]),
          "frame-mr-hz=90: display frame 2 is at 11111111 ns and takes camera "
          "frame %s (%s, %s)" % (exp["camframe"], clk, st))

# (j) REVERSE CASES: everything that must be refused at realize
bad_dir = "%s/camrec-bad" % WORK
os.makedirs(bad_dir, exist_ok=True)
with open("%s/calib.json" % bad_dir, "w") as fp:
    fp.write('{"plane_m": 2.0, "eyes": []}')
with open("%s/camera.jsonl" % bad_dir, "w") as fp:
    fp.write('{"cam_frame": 1, "sim_time_ns": 0, "camera_id": 0, '
             '"image": "x.ppm"}\n')
unsorted = "%s/camrec-unsorted" % WORK
camgen.write_recording(unsorted, frames=2, w=16, h=16, one_camera=True)
lines = [l for l in open("%s/camera.jsonl" % unsorted) if l.strip()]
with open("%s/camera.jsonl" % unsorted, "w") as fp:
    fp.writelines(reversed(lines))
for props, want, what in (
        ({"frame-mr-camera": "dir:/stageb/no-such-recording"}, "cannot read",
         "a recording directory that is not there"),
        ({"frame-mr-camera": "dir:%s" % bad_dir}, "cameras",
         "a calibration file with no camera"),
        ({"frame-mr-camera": "dir:%s" % unsorted}, "back in simulated time",
         "a camera stream that goes back in simulated time"),
        ({"frame-mr-camera": "dir:%s" % rec,
          "frame-mr-reproject": "bilinear"}, "homography",
         "an unknown frame-mr-reproject"),
        ({"frame-mr-camera": "dir:%s" % rec, "frame-mr-hz": "60"}, "'72'",
         "an unsupported refresh rate"),
        ({"frame-mr-camera": "rgb:1/2/3",
          "frame-mr-inject": "cam-stale"}, "cam-stale",
         "cam-stale without a recording directory")):
    raised, err = realize_error(dict(
        {"frame-eyes": "on", "frame-alpha": "split"}, **props))
    check(raised and want in err, "refused at realize: %s (%s)"
          % (what, err.strip().splitlines()[-1:]))
raised, err = realize_error({"frame-eyes": "on",
                             "frame-mr-reproject": "homography"})
check(raised and "frame-alpha=split" in err,
      "refused at realize: frame-mr-reproject without the alpha carrier")



# ---------------------------------------------------------------------------
# 14. B18e: the screen-side stages. docs/b18-mr-model.md section 3.
#     The tables and the expected pixels come from
#     userspace/tools/screen-tables.py, an independent implementation of the
#     same five stages, NOT from this model.
# ---------------------------------------------------------------------------

_sc = importlib.util.spec_from_file_location(
    "screen_tables", "/stageb/userspace/tools/screen-tables.py")
scr = importlib.util.module_from_spec(_sc)
_sc.loader.exec_module(scr)

_scrc = subprocess.run([sys.executable,
                        "/stageb/userspace/tools/screen-tables.py",
                        "selftest"], stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT)
check(_scrc.returncode == 0,
      "screen-tables' own self-test passes, so the tables and expectations "
      "below come from a checked independent implementation: %s"
      % [l.lstrip("# ") for l in
         _scrc.stdout.decode().strip().splitlines()[-1:]])

TABDIR = "%s/screen-tables" % WORK
TAB = scr.write_all(TABDIR)
SW, SH = 64, 16          # panel for the screen stages


def screen_src(x, y):
    """The picture the screen stages are fed, and the same formula the test
    uses to compute the expected result."""
    return ((x * 31) % 256, (y * 17) % 256, (x + y) % 251)


def screen_frame():
    px = bytearray(SW * SH * 3)
    for y in range(SH):
        for x in range(SW):
            o = (y * SW + x) * 3
            px[o], px[o + 1], px[o + 2] = screen_src(x, y)
    return SW, SH, px


SPROPS = {"frame-eyes": "on", "frame-mark": "optional",
          "frame-eye-split": "same"}
sw_, sh_, spx = screen_frame()
sfile = write_raw("%s/screen-in.ppm" % WORK, sw_, sh_, spx)

# every stage off: the panel is byte-for-byte the input (the default path)
d = fresh("screen-off")
with ql.VivianQTest(transcript="none",
                    props=dict(SPROPS, **{"frame-dir": d})) as q:
    q.hook(f"frame replay {sfile}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check(bytes(out) == bytes(spx),
          "no table named: the panel is byte-for-byte the input")
    check(kv(q.hook("eyes screen"))["screen"] == "off",
          "...and 'eyes screen' says the whole block is off")

# each stage's PASSTHROUGH table, one at a time: still byte-for-byte
for stage in scr.STAGES:
    d = fresh("screen-pass-%s" % stage)
    with ql.VivianQTest(transcript="none",
                        props=dict(SPROPS, **{
                            "frame-dir": d,
                            "frame-screen-%s" % stage:
                                TAB[(stage, "pass")]})) as q:
        q.hook(f"frame replay {sfile}")
        pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
        check(bytes(out) == bytes(spx),
              "%s with its passthrough table: the panel is unchanged" % stage)
        st = kv(q.hook("eyes screen"))
        check(st[stage] == "on" and st["n_%s" % stage] == "2" and
              all(st[o] == "off" for o in scr.STAGES if o != stage),
              "...and only that stage ran, twice (one per eye): %s" % st)

# each stage's NON-PASSTHROUGH table, one at a time, against screen-tables.py
for stage in scr.STAGES:
    d = fresh("screen-test-%s" % stage)
    want = bytearray(spx)
    scr.apply(stage, scr.load(TAB[(stage, "test")]), want, SW, SH)
    check(bytes(want) != bytes(spx),
          "%s's test table really changes the picture (a passing comparison "
          "below would be worthless otherwise)" % stage)
    with ql.VivianQTest(transcript="none",
                        props=dict(SPROPS, **{
                            "frame-dir": d,
                            "frame-screen-%s" % stage:
                                TAB[(stage, "test")]})) as q:
        q.hook(f"frame replay {sfile}")
        pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
        bad = [(x, y) for y in range(SH) for x in range(SW)
               if bytes(out[(y * SW + x) * 3:(y * SW + x) * 3 + 3]) !=
               bytes(want[(y * SW + x) * 3:(y * SW + x) * 3 + 3])]
        check(not bad, "%s: every panel pixel equals screen-tables' own "
              "result (%d of %d differ, first %s)"
              % (stage, len(bad), SW * SH, bad[:3]))

# hand-computed single pixels, written out here rather than computed
# (gamma: 255-v / v / v//2; tonemap: grey 100 -> 50; lut3d: r and b swap)
HAND = ((0, 0), (1, 0), (0, 1))
d = fresh("screen-hand")
hpx = bytearray(SW * SH * 3)
for i in range(SW * SH):
    hpx[i * 3:i * 3 + 3] = bytes((10, 20, 30))
hfile = write_raw("%s/screen-hand.ppm" % WORK, SW, SH, hpx)
for stage, want in (("gamma", (245, 20, 15)),
                    ("lut3d", (30, 20, 10))):
    d = fresh("screen-hand-%s" % stage)
    with ql.VivianQTest(transcript="none",
                        props=dict(SPROPS, **{
                            "frame-dir": d,
                            "frame-screen-%s" % stage:
                                TAB[(stage, "test")]})) as q:
        q.hook(f"frame replay {hfile}")
        pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
        got = tuple(out[0:3])
        check(got == want and all(tuple(out[i * 3:i * 3 + 3]) == want
                                  for i in (5, 100, SW * SH - 1)),
              "%s: (10,20,30) comes out as %s by hand (got %s)"
              % (stage, want, got))
d = fresh("screen-hand-tonemap")
gpx = bytearray(b"\x64" * (SW * SH * 3))
gfile = write_raw("%s/screen-grey.ppm" % WORK, SW, SH, gpx)
with ql.VivianQTest(transcript="none",
                    props=dict(SPROPS, **{
                        "frame-dir": d,
                        "frame-screen-tonemap": TAB[("tonemap", "test")]})) as q:
    q.hook(f"frame replay {gfile}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    check(all(v == 50 for v in out[:300]),
          "tonemap: grey 100 has luma 100, the curve halves it, so every "
          "channel comes out 50 (%s)" % list(out[:3]))

# all five at once: the model's fixed order must match screen-tables' order
d = fresh("screen-all")
want = bytearray(spx)
for stage in scr.STAGES:
    scr.apply(stage, scr.load(TAB[(stage, "test")]), want, SW, SH)
props = dict(SPROPS, **{"frame-dir": d})
for stage in scr.STAGES:
    props["frame-screen-%s" % stage] = TAB[(stage, "test")]
with ql.VivianQTest(transcript=f"{OUT}/eyes-screen-all.transcript",
                    props=props) as q:
    q.hook(f"frame replay {sfile}")
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[0])
    bad = [(x, y) for y in range(SH) for x in range(SW)
           if bytes(out[(y * SW + x) * 3:(y * SW + x) * 3 + 3]) !=
           bytes(want[(y * SW + x) * 3:(y * SW + x) * 3 + 3])]
    check(not bad, "all five stages on: the panel equals screen-tables' "
          "result in the same fixed order chroma -> uniformity -> gamma -> "
          "tonemap -> lut3d (%d differ)" % len(bad))
    st = kv(q.hook("eyes screen"))
    check(all(st[s] == "on" and st["n_%s" % s] == "2" for s in scr.STAGES),
          "...and each of the five ran once per eye: %s" % st)
    check(int(st["clip"]) > 0,
          "...and the clamped values are counted rather than hidden "
          "(clip=%s)" % st["clip"])

# REVERSE CASE: the order is not a free choice - the reverse order differs
rev = bytearray(spx)
for stage in reversed(scr.STAGES):
    scr.apply(stage, scr.load(TAB[(stage, "test")]), rev, SW, SH)
check(bytes(rev) != bytes(want),
      "the five stages do not commute, so the fixed order is a real "
      "assumption and the check above would catch a wrong one")

# REVERSE CASE: the band is still readable, so screen processing runs before it
d = fresh("screen-band")
BW, BH = MARK_CELLS * CELL, 32      # wide enough for the real band
bpx = bytearray(BW * BH * 3)
for y in range(BH):
    for x in range(BW):
        o = (y * BW + x) * 3
        bpx[o], bpx[o + 1], bpx[o + 2] = screen_src(x, y)
fmtool.draw_band(bpx, BW, BH, 7, kind=0, cell=CELL)
bfile = write_raw("%s/screen-band.ppm" % WORK, BW, BH, bpx)
with ql.VivianQTest(transcript="none",
                    props=dict(SPROPS, **{
                        "frame-dir": d, "frame-mark": "optional",
                        "frame-screen-gamma": TAB[("gamma", "test")]})) as q:
    q.hook(f"frame replay {bfile}")
    r = rows_of(d)[-1]
    check(r["frame_no"] == "7",
          "the frame number still comes out of the link frame with a screen "
          "stage on: %s" % r["frame_no"])

# REVERSE CASES: every bad table is refused at realize
bad_dir = "%s/screen-bad" % WORK
os.makedirs(bad_dir, exist_ok=True)


def badtab(name, obj):
    p = "%s/%s.json" % (bad_dir, name)
    with open(p, "w") as fp:
        json.dump(obj, fp)
    return p


for prop, path, want, what in (
        ("gamma", "/stageb/no-such-table.json", "cannot read",
         "a table file that is not there"),
        ("gamma", badtab("wrongkind", {"kind": "tonemap", "size": 256,
                                       "table": list(range(256))}),
         '"kind" must be "gamma"',
         "a table whose kind does not match the stage it is given to"),
        ("gamma", badtab("shortgamma", {"kind": "gamma", "size": 256,
                                        "table": [list(range(256))] * 2}),
         "of 768", "a gamma table with two channels instead of three"),
        ("tonemap", badtab("shorttone", {"kind": "tonemap", "size": 256,
                                         "table": list(range(100))}),
         "has 100 of 256", "a tonemap curve that is too short"),
        ("tonemap", badtab("bigtone", {"kind": "tonemap", "size": 128,
                                       "table": list(range(128))}),
         "must be 256", "a tonemap curve of the wrong size"),
        ("uniformity", badtab("badgrid", {"kind": "uniformity", "cols": 2,
                                          "rows": 2, "gain_q8": [256, 256]}),
         "has 2 of 4", "a uniformity grid with too few gains"),
        ("uniformity", badtab("biggain", {"kind": "uniformity", "cols": 1,
                                          "rows": 1, "gain_q8": [99999]}),
         "out of range", "a uniformity gain out of range"),
        ("lut3d", badtab("smalllut", {"kind": "lut3d", "size": 1,
                                      "table": [[0, 0, 0]]}),
         "size must be", "a 3D LUT of size 1"),
        ("lut3d", badtab("shortlut", {"kind": "lut3d", "size": 4,
                                      "table": [[0, 0, 0]] * 10}),
         "has 10 of 64", "a 3D LUT with too few entries"),
        ("chroma", badtab("badscale", {"kind": "chroma", "scale": [0.0, 1, 1]}),
         "out of range", "a chroma scale of zero"),
        ("chroma", badtab("noscale", {"kind": "chroma"}),
         "needs \"scale\"", "a chroma table with no scale")):
    raised, err = realize_error({"frame-eyes": "on",
                                 "frame-screen-%s" % prop: path})
    check(raised and want in err, "refused at realize: %s (%s)"
          % (what, err.strip().splitlines()[-1:]))



# ---------------------------------------------------------------------------
# 15. B18f: the virtual clock, the 72/90 Hz switch, the camera stall with its
#     hold / report / recovery, and the display-service reset.
#     docs/b18-mr-model.md section 4. Every disturbance has a steady stretch
#     before and after it, and the state changes go into the evidence table.
# ---------------------------------------------------------------------------

# the clock alone, without any MR property: the default path still has one
d = fresh("clk-plain")
cfiles = []
for n in range(1, 7):
    w, h, px = cam_frame(n)
    cfiles.append(write_raw("%s/clk-%d.ppm" % (WORK, n), w, h, px))
pfiles = []
for n in range(1, 7):
    pp = bytearray(CW * CH * 3)
    fmtool.draw_band(pp, CW, CH, n, kind=0, cell=CELL)
    pfiles.append(write_raw("%s/clkp-%d.ppm" % (WORK, n), CW, CH, pp))
with ql.VivianQTest(transcript="none",
                    props={"frame-eyes": "on", "frame-dir": d}) as q:
    seen = []
    for f_ in pfiles[:3]:
        q.hook(f"frame replay {f_}")
        seen.append(kv(q.hook("eyes clock"))["t"])
    check(seen == [str(i * IV72) for i in range(3)],
          "the virtual clock advances one 72 Hz interval per display frame "
          "even with the whole MR block off: %s" % seen)
    check(kv(q.hook("eyes clock"))["rebases"] == "0",
          "...and nothing had to be rebased")

# 72 -> 90 at run time: a steady stretch, the switch, a steady stretch
d = fresh("clk-switch")
with ql.VivianQTest(transcript=f"{OUT}/eyes-clk-switch.transcript",
                    props={"frame-eyes": "on", "frame-dir": d}) as q:
    before = []
    for f_ in pfiles[:3]:
        q.hook(f"frame replay {f_}")
        before.append(int(kv(q.hook("eyes clock"))["t"]))
    check(q.hook("eyes hz 90").startswith("ok"), "the rate switches at 90 Hz")
    after = []
    for f_ in pfiles[3:6]:
        q.hook(f"frame replay {f_}")
        after.append(int(kv(q.hook("eyes clock"))["t"]))
    check([before[i + 1] - before[i] for i in range(2)] == [IV72, IV72],
          "steady before: the step is the 72 Hz interval (%s)" % before)
    check(after[0] - before[-1] == IV90 and
          [after[i + 1] - after[i] for i in range(2)] == [IV90, IV90],
          "the switch rebases to one 90 Hz interval and stays there (%s -> "
          "%s)" % (before, after))
    st = kv(q.hook("eyes clock"))
    check(st["hz"] == "90" and st["rebases"] == "0",
          "...and the switch is not counted as a frame-number rebase: %s" % st)
    check(q.hook("eyes hz 60") == "err arg",
          "a rate the convention does not have is refused")
with open(f"{OUT}/eyes-clk-switch.transcript") as fp:
    tr = fp.read()
check("S frame clock hz=90 interval=11111111" in tr,
      "the rate switch is one line in the evidence table")

# a compositor restart: frame numbers start again at 1 and time goes forward
d = fresh("clk-restart")
with ql.VivianQTest(transcript="none",
                    props={"frame-eyes": "on", "frame-dir": d}) as q:
    for f_ in pfiles[:3]:
        q.hook(f"frame replay {f_}")
    t_before = int(kv(q.hook("eyes clock"))["t"])
    for f_ in pfiles[:2]:               # 1, 2 again - the compositor restarted
        q.hook(f"frame replay {f_}")
    st = kv(q.hook("eyes clock"))
    check(int(st["t"]) == t_before + 2 * IV72 and st["frame"] == "2",
          "a frame-number restart does not move the clock backwards: it just "
          "goes on one interval per frame (%s after %d)" % (st, t_before))
    check(int(st["rebases"]) == 1,
          "...and the rebase is counted, so a capture can span a restart: %s"
          % st)

# the camera stall: keep showing the last camera frame, report it, recover on
# a new one.
#
# The recording is a camera running AT the display rate that then drops out:
# frames 1..3 at 0, 1 and 2 intervals, nothing until 8 intervals, then frames
# 9.. every interval again. The threshold counts the camera's own exposure
# periods (one display interval here, the smallest gap in the recording), so
# this is a real dropout and not a camera that is simply slower than the
# display - stage B18g; before it the threshold counted display frames, which
# called every cadence of a slower camera a stall.
srec2 = "%s/camrec-stall" % WORK
camgen.write_recording(srec2, frames=12, w=CW, h=CH, one_camera=True,
                       cam_period_ns=IV72)
_hole = [l for l in open("%s/camera.jsonl" % srec2)
         if not 4 <= json.loads(l)["cam_frame"] <= 8]
with open("%s/camera.jsonl" % srec2, "w") as _fp:
    _fp.write("".join(_hole))
sfiles = []                             # ten display frames for this section
for n_ in range(1, 11):
    w, h, px = cam_frame(n_)
    sfiles.append(write_raw("%s/stall-%d.ppm" % (WORK, n_), w, h, px))
d = fresh("cam-stall")
with ql.VivianQTest(transcript=f"{OUT}/eyes-cam-stall.transcript",
                    props=camprops(d, srec2, **{
                        "frame-mr-reproject": "homography",
                        "frame-mr-stall": "2", "display": "on"})) as q:
    # frames 1..3: a new camera frame each. 4..8: the dropout, so a stall
    for f_ in sfiles[:3]:
        q.hook(f"frame replay {f_}")
    st = kv(q.hook("eyes mr"))
    check(st["stalled"] == "off" and st["hold"] == "0" and
          st["camperiod"] == str(IV72),
          "steady before: new camera frames, no stall, nothing frozen, and "
          "the exposure period read off the recording: %s" % st)
    q.hook(f"frame replay {sfiles[3]}")
    check(kv(q.hook("eyes mr"))["stalled"] == "off",
          "one exposure period without a new camera frame is not yet a stall")
    q.hook(f"frame replay {sfiles[4]}")
    st = kv(q.hook("eyes mr"))
    check(st["stalled"] == "on" and st["stallev"] == "2",
          "frame-mr-stall=2: two of the camera's own exposure periods with "
          "nothing new is a stall, for each eye: %s" % st)
    pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[-1])
    check(st["camframe"].split("/")[0] == "3",
          "...and the camera frame being shown is still number 3: %s" % st)
    vst = kv(q.hook("vst status"))
    check(vst["state"] == "abnormal",
          "...and the display service went abnormal, which is how the AP "
          "hears about it: %s" % vst)
    # display frame 9 has a new camera frame (exposed at 8 * interval)
    for f_ in sfiles[5:9]:
        q.hook(f"frame replay {f_}")
    st = kv(q.hook("eyes mr"))
    check(st["stalled"] == "off" and int(st["recovered"]) == 2 and
          st["camframe"].split("/")[0] == "9",
          "a new camera frame clears the stall and the next camera frame is "
          "used: %s" % st)
    check(kv(q.hook("vst status"))["state"] == "abnormal",
          "the display service stays abnormal until the AP recovers it - the "
          "model does not silently un-fault someone else's service")
    check(q.hook("vst recover").startswith("ok") and
          kv(q.hook("vst status"))["state"] == "off",
          "...and 'vst recover' is what clears it, as before B18f")
    q.hook(f"frame replay {sfiles[9]}")
    st = kv(q.hook("eyes mr"))
    check(st["stalled"] == "off" and int(st["blended"]) >= 10,
          "steady after: frames keep being blended (%s)" % st)
with open(f"{OUT}/eyes-cam-stall.transcript") as fp:
    tr = fp.read()
check("X frame cam why=stalled eye=L cam=0 held=3 frames=2" in tr,
      "the stall is an X line naming the held camera frame and how many "
      "display frames went by")
check("S frame cam recovered eye=L cam=0 camframe=9" in tr,
      "the recovery is its own S line")
check("S vst report svc=XrDisplay msg=VST_CAMERA_ABNORMAL" in tr,
      "...and the camera fault reaches the display service's report, the same "
      "message the 'vst abnormal camera' hook sends")

# with the head STILL, showing the last camera frame is pixel for pixel the
# last panel: the head pose at display has not changed, so reprojecting the
# same camera frame again lands in the same place. (srec2 has no yaw; the
# moving-head case is the section below, where the panel must NOT repeat.)
d = fresh("cam-hold-px")
with ql.VivianQTest(transcript="none",
                    props=camprops(d, srec2, **{"frame-mr-stall": "2"})) as q:
    for f_ in sfiles[:3]:
        q.hook(f"frame replay {f_}")
    pw, ph, first = read_dump(d, "eyeL/" + dumps(d, "eyeL")[-1])
    q.hook(f"frame replay {sfiles[3]}")
    q.hook(f"frame replay {sfiles[4]}")
    pw2, ph2, held = read_dump(d, "eyeL/" + dumps(d, "eyeL")[-1])
    rows = [y for y in range(CELL, ph)
            if bytes(first[y * pw * 3:(y + 1) * pw * 3]) !=
            bytes(held[y * pw2 * 3:(y + 1) * pw2 * 3])]
    check(not rows, "with the head still, the camera half of the panel during "
          "a stall is the previous panel pixel for pixel (%d rows differ)"
          % len(rows))

# REVERSE CASE: frame-mr-stall=0 never reports a stall, but still holds
d = fresh("cam-stall-off")
with ql.VivianQTest(transcript="none",
                    props=camprops(d, srec2, **{"frame-mr-stall": "0"})) as q:
    for f_ in sfiles[:5]:
        q.hook(f"frame replay {f_}")
    st = kv(q.hook("eyes mr"))
    check(st["stalled"] == "off" and st["stallev"] == "0" and
          int(st["reuse"]) > 0,
          "frame-mr-stall=0: no stall is ever reported, the frame is still "
          "held and the reuse is still counted: %s" % st)

# REVERSE CASE: frame-mr-inject=no-recover - the recovery does not happen
d = fresh("cam-norecover")
with ql.VivianQTest(transcript="none",
                    props=camprops(d, srec2, **{
                        "frame-mr-reproject": "homography",
                        "frame-mr-stall": "2",
                        "frame-mr-inject": "no-recover"})) as q:
    for f_ in sfiles[:5]:
        q.hook(f"frame replay {f_}")
    st = kv(q.hook("eyes mr"))
    check(st["stalled"] == "on" and st["norecover"] == "on",
          "inject=no-recover: the stall happens as usual: %s" % st)
    for f_ in sfiles[5:10]:             # new camera frames are available
        q.hook(f"frame replay {f_}")
    st = kv(q.hook("eyes mr"))
    check(st["stalled"] == "on" and st["recovered"] == "0" and
          st["camframe"].split("/")[0] == "3",
          "...and however many new camera frames arrive, the stall never "
          "clears and the camera frame being shown never changes: %s" % st)
    check(st["hold"] == "0",
          "...and it is still REPROJECTING that frame, not handing back a "
          "frozen panel - nothing was frozen at all (%s)" % st)

# ---------------------------------------------------------------------------
# 15b. B18g: what a stall SHOWS while the head is moving. The frame that is
#      held is the CAMERA frame, not the panel: it is reprojected again for
#      every new display frame's head pose, so with the head turning the panel
#      changes every frame even though no new camera frame arrived. Freezing
#      the panel instead would let the see-through picture turn with the head,
#      which is worse than an old frame put in the right place.
#
#      Both the plain stall and inject=no-recover do this - that is the point
#      of the pair below; before B18g the injected one handed back the frozen
#      panel and so differed from a plain stall in a second way.
#
#      The expected panel comes from mr-camgen's own homography with the
#      camera frame forced (expect(..., camframe=N)), not from this model.
# ---------------------------------------------------------------------------
mrec = "%s/camrec-stall-yaw" % WORK
camgen.write_recording(mrec, frames=12, w=CW, h=CH, one_camera=True,
                       pattern="dot", dot=(CW // 2, CH // 2), yaw=3.0,
                       cam_period_ns=IV72)
_hole = [l for l in open("%s/camera.jsonl" % mrec)
         if not 4 <= json.loads(l)["cam_frame"] <= 8]
with open("%s/camera.jsonl" % mrec, "w") as _fp:
    _fp.write("".join(_hole))

for inject, when, held_cf in (("off", 5, 3), ("no-recover", 10, 3)):
    # display frame 5 is two exposure periods into the dropout (the stall);
    # display frame 10 is past the point where new camera frames are back, so
    # only the injected run is still stalled there.
    props = {"frame-mr-reproject": "homography", "frame-mr-stall": "2"}
    if inject != "off":
        props["frame-mr-inject"] = inject
    d = fresh("cam-stall-yaw-%s" % inject)
    with ql.VivianQTest(transcript="none",
                        props=camprops(d, mrec, **props)) as q:
        panels = []
        for f_ in sfiles[:when]:
            q.hook(f"frame replay {f_}")
            pw, ph, out = read_dump(d, "eyeL/" + dumps(d, "eyeL")[-1])
            panels.append((pw, ph, bytes(out)))
        st = kv(q.hook("eyes mr"))
        check(st["stalled"] == "on" and
              st["camframe"].split("/")[0] == str(held_cf),
              "inject=%s: stalled on camera frame %d at display frame %d: %s"
              % (inject, held_cf, when, st))
        pw, ph, out = panels[-1]
        lit = lit_pixels(out, pw, ph)
        bad = [q_ for q_ in lit
               if camgen.expect(mrec, "L", when, (CW, CH), q_,
                                camframe=held_cf)["src"] !=
               (CW // 2, CH // 2)]
        check(lit and not bad,
              "inject=%s: every lit panel pixel of the stalled frame samples "
              "the camera's lit pixel under mr-camgen's own homography for "
              "camera frame %d at display frame %d's head pose (%d of %d do "
              "not)" % (inject, held_cf, when, len(bad), len(lit)))
        # and it really moved: the frozen-panel reading would repeat
        prev = panels[-2]
        check(bytes(prev[2][CELL * pw * 3:]) != bytes(out[CELL * pw * 3:]),
              "inject=%s: ...and with the head yawing the panel is NOT the "
              "previous panel repeated, which is what freezing the panel "
              "would have given" % inject)
        own = camgen.expect(mrec, "L", held_cf, (CW, CH), (CW // 2, CH // 2),
                            camframe=held_cf)
        now = camgen.expect(mrec, "L", when, (CW, CH), (CW // 2, CH // 2),
                            camframe=held_cf)
        check(own["src"] != now["src"],
              "inject=%s: (the two are different by mr-camgen too: %s vs %s)"
              % (inject, own["src"], now["src"]))
        check(st["hold"] == "0",
              "inject=%s: nothing was frozen: the camera plane is reprojected "
              "every display frame (%s)" % (inject, st))

# the display-service reset: the clock, the stash and the stall are forgotten
d = fresh("svc-reset")
with ql.VivianQTest(transcript=f"{OUT}/eyes-svc-reset.transcript",
                    props=camprops(d, srec2, **{
                        "frame-mr-reproject": "homography",
                        "frame-mr-stall": "2"})) as q:
    for f_ in sfiles[:5]:
        q.hook(f"frame replay {f_}")
    check(kv(q.hook("eyes mr"))["stalled"] == "on",
          "before the reset: the camera is stalled")
    check(q.hook("eyes svc-reset").startswith("ok"),
          "the model's display service is reset")
    st = kv(q.hook("eyes mr"))
    clk = kv(q.hook("eyes clock"))
    check(st["stalled"] == "off" and clk["t"] == "-1" and
          clk["svcresets"] == "1",
          "the reset forgets the stall and the clock: %s %s" % (clk, st))
    check(int(st["blended"]) == 10,
          "...but not the counters: one run is one evidence table (%s)"
          % st["blended"])
    # the compositor comes back and starts at frame 1 again
    q.hook(f"frame replay {sfiles[0]}")
    st = kv(q.hook("eyes mr"))
    clk = kv(q.hook("eyes clock"))
    check(clk["t"] == "0" and st["camframe"].split("/")[0] == "1" and
          int(st["blended"]) == 12,
          "steady after: frame 1 is at t=0 again, the camera frame is used "
          "and the blend continues (%s %s)" % (clk, st))
with open(f"{OUT}/eyes-svc-reset.transcript") as fp:
    check("S frame svc-reset n=1" in fp.read(),
          "the reset is one line in the evidence table")

# REVERSE CASES at realize
for props, want, what in (
        ({"frame-mr-stall": "x"}, "number of display frames",
         "a stall limit that is not a number"),
        ({"frame-mr-stall": "5000"}, "0..1000", "a stall limit out of range"),
        ({"frame-mr-camera": "rgb:1/2/3", "frame-mr-inject": "no-recover"},
         "no-recover needs", "no-recover without a recording directory")):
    base = {"frame-eyes": "on", "frame-alpha": "split",
            "frame-mr-camera": "dir:%s" % srec2}
    base.update(props)
    raised, err = realize_error(base)
    check(raised and want in err, "refused at realize: %s (%s)"
          % (what, err.strip().splitlines()[-1:]))

# ---------------------------------- 13. the band follows frame-mark's geometry
# What this is about: the model DRAWS the band into its own eye output and then
# DECODES it again for the evidence table. Those two have to agree about where
# the band is and how big a cell is. They did not: the draw was pinned to the
# top-left with cell 8 while the decode honours frame-mark-origin and
# frame-mark-cell. With origin=bl (what the B18g MR work runs with) the eyeR
# row came out frame_no_src=none note=level, and - worse - the eyeL row
# reported "pixel" by reading the INPUT's band, which the copied region
# carries along at the bottom. So the frame number in that row was not the
# eye output's own at all.
print("== 13. the eye band follows frame-mark-origin / frame-mark-cell")


def pixel(rgb, w, x, y):            # px is rebound by section 10 above
    p = (y * w + x) * 3
    return tuple(rgb[p:p + 3])


for origin, cell, panel, what in (
        ("bl", 8, None, "origin bl, default cell"),
        ("tl", 4, None, "origin tl, cell 4"),
        ("bl", 16, "1024x72", "origin bl, cell 16 (panel widened to fit)")):
    d = fresh("geom-%s-%d" % (origin, cell))
    src = bytearray(body(W, H))
    fmtool.draw_band(src, W, H, 7, kind=0, cell=cell, bottom=origin == "bl")
    inp = write_ppm(os.path.join(WORK, "in-%s-%d.ppm" % (origin, cell)),
                    W, H, src)
    props = {"frame-dir": d, "frame-eyes": "on",
             "frame-mark-origin": origin, "frame-mark-cell": str(cell)}
    if panel:
        props["frame-eye-panel"] = panel
    with ql.VivianQTest(props=props) as q:
        check(q.hook("frame replay %s" % inp) == "ok seq=0 frame=7",
              "%s: the input itself replays (its band is where the "
              "properties say)" % what)
        er = [r for r in rows_of(d) if r["kind"] in ("eyeL", "eyeR")]
        check(len(er) == 2 and all(r["frame_no"] == "7" and
                                   r["frame_no_src"] == "pixel" for r in er),
              "%s: BOTH eye rows name frame 7 from their own pixels: %s"
              % (what, [(r["kind"], r["frame_no"], r["frame_no_src"],
                         r["note"]) for r in er]))
        for side, kno in (("eyeL", 1), ("eyeR", 2)):
            w2, h2, rgb2 = read_dump(d, side + "/" + dumps(d, side)[0])
            try:
                got = fmtool.read_band(rgb2, w2, h2, cell=cell,
                                       bottom=origin == "bl")
            except Exception as exc:                        # noqa: BLE001
                got = "raised %s" % exc
            check(got == (7, kno, 0),
                  "%s: the %s panel's own band decodes at the configured "
                  "edge, and names that eye: %s" % (what, side, got))
        # the kind in each band above (1=eyeL, 2=eyeR) is what proves the
        # band is the model's OWN: the input's band always says kind=in, so
        # the leak that produced eyeL=(7, 0, 0) before cannot pass those.
        w2, h2, rgb2 = read_dump(d, "eyeR/" + dumps(d, "eyeR")[0])
        y_far = 0 if origin == "bl" else h2 - 1
        check(pixel(rgb2, w2, 0, y_far) == pixel(SRC, W, 512, y_far),
              "%s: the edge away from the band is still the picture" % what)

print("\n# %d checks, %d failed" % (checks, len(failures)))
for f in failures:
    print("# FAIL %s" % f)
sys.exit(1 if failures else 0)
