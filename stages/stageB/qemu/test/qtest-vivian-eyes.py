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
  * property validation at realize time and the hook's argument errors;
  * determinism: two identical runs produce byte-identical transcripts.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-eyes.py
"""

import importlib.util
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
             tcxo=None, in_wh=(DW, DH)):
    e = [0] * DFS_N
    e[DFS_I["start"]] = start
    e[4] = e[5] = 1
    e[DFS_I["fs_mode"]] = fs_mode
    e[DFS_I["info"] + 4], e[DFS_I["info"] + 5] = in_wh
    e[DFS_I["info"] + 6], e[DFS_I["info"] + 7] = DPW, DPH
    e[DFS_I["ho"]], e[DFS_I["vo"]] = DPW // 32, DPH // 32
    e[DFS_I["tcxo"]:DFS_I["tcxo"] + 5] = list(tcxo or DTCXO)
    e[DFS_I["tcyo"]:DFS_I["tcyo"] + 5] = DTCYO
    e[DFS_I["tcxi"]:DFS_I["tcxi"] + 5] = DTCXI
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

print("\n# %d checks, %d failed" % (checks, len(failures)))
for f in failures:
    print("# FAIL %s" % f)
sys.exit(1 if failures else 0)
