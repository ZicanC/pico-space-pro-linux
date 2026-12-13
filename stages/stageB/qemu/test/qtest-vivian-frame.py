#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-frame - the B11 frame tap of vivian-ep (docs/b11-frame-interface.md).

What this covers without a guest:
  * the marker codec: the model's "frame mark" hook, this file's own encoder and
    userspace/tools/frame-mark.py must agree, bit for bit, on a set of vectors;
  * offline replay ("frame replay <ppm>"): the canonical payload, the evidence
    table frames.csv, the per-frame sidecar, the dumped PPM and the transcript
    lines, for the marked, unmarked, corrupted, duplicate, bottom-origin,
    cell-size-4 and frame-max cases;
  * the negative cases the plan asks for: a frame the model never saw must make
    the test fail (the counters of "frame status" and the row count of the table
    are asserted, not just the hook replies), an unmarked frame is refused with
    frame-mark=require, a frame whose CRC was flipped is refused with the reason
    "crc", and no eye output appears while no B13 backend is attached;
  * the console tap: with -device virtio-gpu-pci the listener attaches to the
    adapter's console ("tap=console"), without one the tap reports "failed" and
    an X line. Real refreshes need a guest that draws: that is covered by
    scripts/b11-run-frame.sh, not here.
  * determinism: two identical runs produce byte-identical transcripts.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-frame.py
"""

import hashlib
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)
sys.path.insert(0, "/stageb/userspace/tools")
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "frame_mark", "/stageb/userspace/tools/frame-mark.py")
fmtool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fmtool)

OUT = "/stageb/out/p3/a/qtest"
WORK = "/stageb/out/b11/qtest"
MARK_CELLS = 64
CELL = 8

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


# ------------------------------------------------------ independent encoder
def my_crc8(data):
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def my_mark(frame_no, kind=0, flags=0):
    b = [0x5A, (1 << 4) | (kind & 0xF),
         (frame_no >> 24) & 0xFF, (frame_no >> 16) & 0xFF,
         (frame_no >> 8) & 0xFF, frame_no & 0xFF, flags & 0xFF]
    return bytes(b + [my_crc8(b)])


def my_draw(rgb, w, h, frame_no, kind=0, flags=0, cell=CELL, bottom=False):
    """Draw the band with this file's own encoder (not the shared tool)."""
    b = my_mark(frame_no, kind, flags)
    y0 = h - cell if bottom else 0
    for i in range(MARK_CELLS):
        v = 0xFF if (b[i // 8] >> (7 - (i % 8))) & 1 else 0x00
        for y in range(y0, y0 + cell):
            start = (y * w + i * cell) * 3
            rgb[start:start + cell * 3] = bytes([v]) * (cell * 3)
    return rgb


def body(w, h):
    rgb = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            p = (y * w + x) * 3
            rgb[p] = (x * 251) % 256
            rgb[p + 1] = (y * 241) % 256
            rgb[p + 2] = ((x + y) * 7) % 256
    return rgb


def write_ppm(path, w, h, rgb):
    with open(path, "wb") as fp:
        fp.write(b"P6\n%d %d\n255\n" % (w, h))
        fp.write(bytes(rgb))
    return path


def sha(rgb):
    return hashlib.sha256(bytes(rgb)).hexdigest()


def csv_rows(d):
    with open(os.path.join(d, "frames.csv")) as fp:
        head = fp.readline().lstrip("#").strip().split(",")
        return [dict(zip(head, line.strip().split(","))) for line in fp
                if line.strip()]


def status(q):
    """Parse the 'frame status' reply into a dict."""
    r = q.hook("frame status")
    assert r.startswith("ok "), r
    out = {}
    for tok in r[3:].split(" "):
        k, _, v = tok.partition("=")
        out[k] = v
    return out


os.makedirs(WORK, exist_ok=True)
os.makedirs(OUT, exist_ok=True)

# --------------------------------------------------------- 1. marker codec
print("== 1. marker codec: model hook vs this file vs frame-mark.py")
with ql.VivianQTest(transcript=f"{OUT}/frame-mark.transcript") as q:
    for no, kind in ((0, 0), (1, 0), (123, 0), (0xFFFF, 1), (0xDEADBEEF, 2),
                     (0x7FFFFFFF, 3), (0xFFFFFFFF, 0)):
        want = my_mark(no, kind)
        got = q.hook(f"frame mark {no} {kind}")
        check(got == "ok " + want.hex(),
              f"hook 'frame mark {no} {kind}' = {want.hex()} (got {got})")
        check(fmtool.encode(no, kind) == want,
              f"frame-mark.py encode({no},{kind}) agrees")
        check(fmtool.decode_bytes(want) == (no, kind, 0),
              f"frame-mark.py decode_bytes round trip {no}")
    check(q.hook("frame mark") == "err args", "'frame mark' without a number")
    check(q.hook("frame nonsense") == "unknown", "unknown subcommand")
    st = status(q)
    check(st["tap"] == "off" and st["in"] == "0" and st["updates"] == "0",
          "a device without frame-tap has no tap and no frames: %s" % st)

# ------------------------------------------------------- 2. offline replay
print("\n== 2. offline replay of a marked image")
W, H = 640, 480
rgb1 = my_draw(body(W, H), W, H, 1001)
img1 = write_ppm(f"{WORK}/f1001.ppm", W, H, rgb1)
rgb2 = my_draw(body(W, H), W, H, 1002)
img2 = write_ppm(f"{WORK}/f1002.ppm", W, H, rgb2)
plain = write_ppm(f"{WORK}/plain.ppm", W, H, body(W, H))

d = f"{WORK}/d-basic"
subprocess.run(["rm", "-rf", d], check=False)
with ql.VivianQTest(transcript=f"{OUT}/frame-replay.transcript",
                    props={"frame-dir": d}) as q:
    r = q.hook(f"frame replay {img1}")
    check(r == "ok seq=0 frame=1001", f"replay f1001 -> {r}")
    r = q.hook(f"frame replay {img2}")
    check(r == "ok seq=1 frame=1002", f"replay f1002 -> {r}")

    rows = csv_rows(d)
    check(len(rows) == 2, "evidence table has 2 rows (got %d)" % len(rows))
    r0 = rows[0]
    check(r0["seq"] == "0" and r0["kind"] == "in" and r0["frame_no"] == "1001",
          "row 0 seq/kind/frame_no: %s" % r0)
    check(r0["frame_no_src"] == "pixel" and r0["meta_src"] == "pixel",
          "row 0 says the number came from the pixels")
    check((r0["width"], r0["height"], r0["stride"]) == ("640", "480", "1920"),
          "row 0 geometry 640x480 stride 1920: %s" % r0)
    check(r0["format"] == "RGB8" and r0["source"] == "replay" and
          r0["status"] == "ok", "row 0 format/source/status")
    check(r0["sha"] == sha(rgb1), "row 0 sha256 is over the canonical rows")
    check(r0["aux_frame_no"] == "-1" and r0["full"] == "1",
          "row 0 has no aux number and covers the whole frame")
    check(rows[1]["frame_no"] == "1002" and rows[1]["sha"] == sha(rgb2),
          "row 1 is the second frame")

    dumped = os.path.join(d, rows[0]["file"])
    check(os.path.exists(dumped), "the dump %s exists" % rows[0]["file"])
    with open(dumped, "rb") as a, open(img1, "rb") as b:
        check(a.read() == b.read(), "the dumped PPM equals the replayed file")
    w, h, back = fmtool.ppm_read(dumped)
    check(fmtool.read_band(back, w, h) == (1001, 0, 0),
              "frame-mark.py reads 1001 back out of the dump")

    side = dumped[:-4] + ".json"
    with open(side) as fp:
        js = json.load(fp)
    check(js["frame_no"] == 1001 and js["format"] == "RGB8" and
          js["sha256"] == sha(rgb1) and js["source"] == "replay" and
          js["mode"] == "unknown" and js["vclock_ns"] is None,
          "the sidecar JSON agrees with the table: %s" % js)

    st = status(q)
    check(st["in"] == "2" and st["out"] == "0" and st["drops"] == "0",
          "status counts 2 in, 0 out, 0 drops: %s" % st)
    check(os.listdir(os.path.join(d, "eyeL")) == [],
          "no eye output while no B13 backend is attached")

    q.flush()
    lines = [ql.parse_line(x) for x in q.transcript_lines()]
    ev = [x for x in lines if x and x["stream"] == "frame"]
    ins = [x for x in ev if x["event"] == "in"]
    check(len(ins) == 2 and ins[0]["kv"]["frame"] == "1001" and
          ins[0]["kv"]["src"] == "pixel" and ins[0]["kv"]["sha"][:8] == sha(rgb1)[:8],
          "transcript: two S frame in lines with the right numbers")
    check([x for x in ev if x["event"] == "replay"] != [],
          "transcript: an S frame replay line per replayed file")

# ------------------------------------------------- 3. the negative cases
print("\n== 3. refusals: no marker, bad CRC, duplicate, missing file")
d = f"{WORK}/d-neg"
subprocess.run(["rm", "-rf", d], check=False)
with ql.VivianQTest(transcript=f"{OUT}/frame-neg.transcript",
                    props={"frame-dir": d}) as q:
    check(q.hook(f"frame replay {plain}") == "err dropped",
          "frame-mark=require refuses an unmarked frame")
    bad = bytearray(rgb1)
    # flip the last cell of the band: magic, version and layout stay valid
    i = MARK_CELLS - 1
    for y in range(CELL):
        start = (y * W + i * CELL) * 3
        bad[start:start + CELL * 3] = bytes([0xFF ^ bad[start]]) * (CELL * 3)
    imgbad = write_ppm(f"{WORK}/crc.ppm", W, H, bad)
    check(q.hook(f"frame replay {imgbad}") == "err dropped",
          "a flipped CRC bit is refused")
    check(q.hook(f"frame replay {img1}") == "ok seq=0 frame=1001",
          "the good frame is still accepted afterwards")
    check(q.hook(f"frame replay {img1}") == "err dropped",
          "the same frame number twice is a duplicate")
    check(q.hook(f"frame replay {img2}") == "ok seq=1 frame=1002",
          "a new number is accepted again")
    check(q.hook(f"frame replay {WORK}/does-not-exist.ppm") == "err open",
          "a missing file reports 'open'")
    with open(f"{WORK}/short.ppm", "wb") as fp:
        fp.write(b"P6\n640 480\n255\n" + b"\0" * 100)
    check(q.hook(f"frame replay {WORK}/short.ppm") == "err short",
          "a truncated file reports 'short'")
    with open(f"{WORK}/notppm.ppm", "wb") as fp:
        fp.write(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
    check(q.hook(f"frame replay {WORK}/notppm.ppm") == "err magic",
          "a non-PPM file reports 'magic'")
    write_ppm(f"{WORK}/huge.ppm", 1, 1, b"\0\0\0")
    with open(f"{WORK}/huge.ppm", "wb") as fp:
        fp.write(b"P6\n99999 99999\n255\n")
    check(q.hook(f"frame replay {WORK}/huge.ppm") == "err size",
          "an oversized header reports 'size'")

    st = status(q)
    check(st["in"] == "2" and st["drops"] == "3",
          "status: 2 captured, 3 dropped (nomark, crc, dup): %s" % st)
    check(len(csv_rows(d)) == 2,
          "the evidence table holds the captures only (frame-csv-drops=off)")
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    drops = [x for x in ev if x and x["stream"] == "frame" and
             x["event"] == "drop"]
    whys = sorted(x["kv"]["why"] for x in drops)
    check(whys == ["crc", "dup", "nomark"],
          "one X frame drop line per reason: %s" % whys)

# ------------------------------------- 4. frame-csv-drops, mark=off, dup=on
print("\n== 4. frame-csv-drops / frame-mark=off / frame-dup=on / frame-max")
d = f"{WORK}/d-drops"
subprocess.run(["rm", "-rf", d], check=False)
with ql.VivianQTest(props={"frame-dir": d, "frame-csv-drops": True},
                    transcript="none") as q:
    q.hook(f"frame replay {plain}")
    q.hook(f"frame replay {img1}")
    rows = csv_rows(d)
    check(len(rows) == 2 and rows[0]["status"] == "drop:nomark" and
          rows[0]["sha"] == "-" and rows[1]["status"] == "ok",
          "frame-csv-drops=on gives the dropped update a row: %s" % rows)

d = f"{WORK}/d-markoff"
subprocess.run(["rm", "-rf", d], check=False)
with ql.VivianQTest(props={"frame-dir": d, "frame-mark": "off"},
                    transcript="none") as q:
    r = q.hook(f"frame replay {plain}")
    check(r == "ok seq=0 frame=-1", "frame-mark=off accepts an unmarked frame")
    rows = csv_rows(d)
    check(rows[0]["frame_no"] == "-1" and rows[0]["frame_no_src"] == "none" and
          rows[0]["file"].endswith("000000-fnone.ppm"),
          "an unnumbered frame is filed as fnone: %s" % rows[0])

with ql.VivianQTest(props={"frame-dup": True}, transcript="none") as q:
    check(q.hook(f"frame replay {img1}") == "ok seq=0 frame=1001" and
          q.hook(f"frame replay {img1}") == "ok seq=1 frame=1001",
          "frame-dup=on records a repeated frame number")

with ql.VivianQTest(props={"frame-max": 1}, transcript="none") as q:
    check(q.hook(f"frame replay {img1}") == "ok seq=0 frame=1001",
          "frame-max=1 takes the first frame")
    check(q.hook(f"frame replay {img2}") == "err dropped",
          "frame-max=1 refuses the second")

# ----------------------------------------- 5. cell size and bottom origin
print("\n== 5. frame-mark-cell=4 and frame-mark-origin=bl")
small = my_draw(body(320, 200), 320, 200, 777, cell=4)
img4 = write_ppm(f"{WORK}/cell4.ppm", 320, 200, small)
with ql.VivianQTest(props={"frame-mark-cell": 4}, transcript="none") as q:
    check(q.hook(f"frame replay {img4}") == "ok seq=0 frame=777",
          "a 4-pixel cell band in a 320x200 frame")
with ql.VivianQTest(transcript="none") as q:
    check(q.hook(f"frame replay {img4}") == "err dropped",
          "the default 8-pixel cell does not read a 4-pixel band")

bl = my_draw(body(W, H), W, H, 42, bottom=True)
imgbl = write_ppm(f"{WORK}/bottom.ppm", W, H, bl)
with ql.VivianQTest(props={"frame-mark-origin": "bl"}, transcript="none") as q:
    check(q.hook(f"frame replay {imgbl}") == "ok seq=0 frame=42",
          "frame-mark-origin=bl reads the band from the last rows")
with ql.VivianQTest(transcript="none") as q:
    check(q.hook(f"frame replay {imgbl}") == "err dropped",
          "the default origin does not see a bottom band")

# ----------------------------------------------- 6. property validation
print("\n== 6. property validation")
for prop, value in (("frame-tap", "sometimes"), ("frame-mark", "maybe"),
                    ("frame-mode", "stereo"), ("frame-mark-origin", "tr"),
                    ("frame-mark-cell", 1)):
    try:
        with ql.VivianQTest(props={prop: value}, transcript="none") as q:
            q.hook("frame status")
            check(False, f"{prop}={value} must be refused at realize")
    except Exception:
        check(True, f"{prop}={value} is refused at realize")

# --------------------------------------------------- 7. the console tap
print("\n== 7. console tap attach / no console")
with ql.VivianQTest(transcript=f"{OUT}/frame-tap.transcript",
                    props={"frame-tap": "console"},
                    extra_args=("-device", "virtio-gpu-pci")) as q:
    st = status(q)
    check(st["tap"] == "console", "the listener attached: %s" % st)
    check(st["con"] != "-", "the console has a label: %s" % st["con"])
    # virtio-gpu offers its own start-up updates of the null scanout even
    # with no guest; none of them carries a marker, so none is captured.
    check(st["in"] == "0" and st["out"] == "0" and
          int(st["drops"]) == int(st["updates"]),
          "no guest has drawn: every start-up update is dropped: %s" % st)
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    taps = [x for x in ev if x and x["stream"] == "frame" and x["event"] == "tap"]
    check(len(taps) == 1, "exactly one S frame tap line: %s" % taps)

with ql.VivianQTest(transcript=f"{OUT}/frame-notap.transcript",
                    props={"frame-tap": "console"}) as q:
    st = status(q)
    check(st["tap"] == "failed",
          "frame-tap=console without an adapter reports 'failed': %s" % st)
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    bad = [x for x in ev if x and x["stream"] == "frame" and
           x["event"] == "tap-failed"]
    check(len(bad) == 1 and bad[0]["kv"]["why"] == "no-console",
          "X frame tap-failed why=no-console: %s" % bad)

# ------------------------------------------------------- 8. determinism
print("\n== 7b. frame dump off/on: rows without files")
d = f"{WORK}/d-dump"
subprocess.run(["rm", "-rf", d], check=False)
with ql.VivianQTest(transcript=f"{OUT}/frame-dump.transcript",
                    props={"frame-dir": d}) as q:
    check(status(q)["dump"] == "on", "dumping is on by default")
    check(q.hook("frame dump off") == "ok", "frame dump off")
    check(status(q)["dump"] == "off", "status says dump=off")
    check(q.hook(f"frame replay {img1}") == "ok seq=0 frame=1001", "replay f1001 with dumping off")
    check(q.hook("frame dump on") == "ok", "frame dump on")
    check(q.hook(f"frame replay {img2}") == "ok seq=1 frame=1002", "replay f1002 with dumping on")
    check(q.hook("frame dump maybe") == "err arg", "bad dump argument -> err arg")
    rows = csv_rows(d)
    check([(r["frame_no"], r["file"]) for r in rows] ==
          [("1001", "-"), ("1002", "in/000001-f001002.ppm")],
          "both frames are in the table; only the second has a file: %s"
          % [(r["frame_no"], r["file"]) for r in rows])
    check(sorted(os.listdir(os.path.join(d, "in"))) ==
          ["000001-f001002.json", "000001-f001002.ppm"],
          "no PPM or sidecar was written while dumping was off: %s"
          % sorted(os.listdir(os.path.join(d, "in"))))
    check(rows[0]["sha"] == sha(rgb1), "the row still carries the frame's sha256")
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    check([x["kv"]["on"] for x in ev if x and x["event"] == "dump"] == ["0", "1"],
          "each switch leaves an X line")

print("\n== 8. two identical replay runs give identical transcripts")
paths = []
for i in (1, 2):
    p = f"{OUT}/frame-det{i}.transcript"
    with ql.VivianQTest(transcript=p, props={"frame-mode": "bypass"}) as q:
        q.hook(f"frame replay {img1}")
        q.hook(f"frame replay {img2}")
        q.clock_step(10 * ql.MS)
        q.flush()
    paths.append(p)
a = open(paths[0], "rb").read()
b = open(paths[1], "rb").read()
check(a == b, "the two transcripts are byte-identical")
check(b"mode=bypass" in a, "frame-mode=bypass is recorded in the transcript")

# ------------------------------------------------- 9. input-side injection
# frame-inject (stage B14 item 3): the reverse test case for a continuity
# check. Off by default, so nothing above this section sees it.
print("\n== 9. frame-inject: drop and replay on the model's input side")

imgs = [img1, img2]
rgbs = {1001: rgb1, 1002: rgb2}
for no in (1003, 1004):
    rgbs[no] = my_draw(body(W, H), W, H, no)
    imgs.append(write_ppm(f"{WORK}/f{no}.ppm", W, H, rgbs[no]))

with ql.VivianQTest(transcript=f"{OUT}/frame-inj-off.transcript") as q:
    st = status(q)
    check(st["inject"] == "off" and st["injected"] == "0",
          "without the property the injector is off: %s" % st)

d = f"{WORK}/d-inj-drop"
subprocess.run(["rm", "-rf", d], check=False)
with ql.VivianQTest(transcript=f"{OUT}/frame-inj-drop.transcript",
                    props={"frame-dir": d, "frame-inject": "drop:2"}) as q:
    replies = [q.hook(f"frame replay {p}") for p in imgs]
    check([r.startswith("ok") for r in replies] == [True, False, True, False],
          "drop:2 swallows every second frame: %s" % replies)
    rows = csv_rows(d)
    check([r["frame_no"] for r in rows] == ["1001", "1003"],
          "the table shows a gap in the frame numbers: %s" %
          [r["frame_no"] for r in rows])
    st = status(q)
    check(st["inject"] == "drop" and st["injected"] == "2" and st["in"] == "2",
          "status counts 2 injections and 2 recorded frames: %s" % st)
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    inj = [x for x in ev if x and x["stream"] == "frame" and
           x["event"] == "inject"]
    check(len(inj) == 2 and all(x["kv"]["why"] == "drop" for x in inj),
          "two X frame inject why=drop lines: %s" % inj)
    cfg = [x for x in ev if x and x["event"] == "inject-config"]
    check(len(cfg) == 1 and cfg[0]["kv"]["mode"] == "drop" and
          cfg[0]["kv"]["every"] == "0x2",
          "the configuration is in the transcript: %s" % cfg)

d = f"{WORK}/d-inj-replay"
subprocess.run(["rm", "-rf", d], check=False)
with ql.VivianQTest(transcript=f"{OUT}/frame-inj-replay.transcript",
                    props={"frame-dir": d, "frame-inject": "replay:2"}) as q:
    r1 = q.hook(f"frame replay {img1}")
    r2 = q.hook(f"frame replay {img2}")
    check(r1 == "ok seq=0 frame=1001" and r2 == "ok seq=1 frame=1001",
          "the second frame is recorded as the FIRST one again: %s / %s"
          % (r1, r2))
    rows = csv_rows(d)
    check(len(rows) == 2 and rows[1]["frame_no"] == "1001" and
          rows[1]["sha"] == sha(rgb1),
          "row 1 is a stale frame: old number, old pixels: %s" % rows[1])
    check(rows[1]["note"] == "inject-replay",
          "the row says it was injected: %s" % rows[1])
    check(rows[0]["sha"] == rows[1]["sha"],
          "both rows hash the same pixels, which is what a stale frame is")
    st = status(q)
    check(st["inject"] == "replay" and st["injected"] == "1" and
          st["in"] == "2" and st["drops"] == "0",
          "a replayed frame is recorded, not dropped: %s" % st)
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    inj = [x for x in ev if x and x["stream"] == "frame" and
           x["event"] == "inject"]
    check(len(inj) == 1 and inj[0]["kv"]["why"] == "replay" and
          inj[0]["kv"]["prev"] == "1001",
          "one X frame inject why=replay prev=1001: %s" % inj)

with ql.VivianQTest(transcript=f"{OUT}/frame-inj-first.transcript",
                    props={"frame-inject": "replay:1"}) as q:
    r = q.hook(f"frame replay {img1}")
    check(r == "ok seq=0 frame=1001",
          "with nothing to replay yet the frame passes through: %s" % r)
    st = status(q)
    check(st["injected"] == "0", "that is not counted as an injection: %s" % st)
    q.flush()
    ev = [ql.parse_line(x) for x in q.transcript_lines()]
    skip = [x for x in ev if x and x["event"] == "inject" and
            x["kv"]["why"] == "replay-skipped"]
    check(len(skip) == 1 and skip[0]["kv"]["reason"] == "no-prev",
          "it is reported as replay-skipped reason=no-prev: %s" % skip)


def realize_error(props):
    saved = os.dup(2)
    path = f"{WORK}/stderr-inj.txt"
    with open(path, "w+") as fp:
        os.dup2(fp.fileno(), 2)
        try:
            with ql.VivianQTest(props=props, transcript="none") as q:
                q.hook("frame status")
            raised = False
        except Exception:                 # noqa: BLE001 - expected
            raised = True
        finally:
            os.dup2(saved, 2)
            os.close(saved)
    with open(path) as fp:
        return raised, fp.read()


for val, want in [("sometimes", "frame-inject must be"),
                  ("drop:0", "N must be"),
                  ("drop:x", "N must be"),
                  ("drop:", "N must be"),
                  ("replay:2x", "N must be"),
                  ("replay:1000001", "N must be")]:
    raised, err = realize_error({"frame-inject": val})
    check(raised and want in err,
          "frame-inject=%s is refused at realize (%s)"
          % (val, err.strip().splitlines()[-1] if err.strip() else "no message"))

for val in ("off", ""):
    with ql.VivianQTest(transcript="none",
                        props={"frame-inject": val} if val else {}) as q:
        check(status(q)["inject"] == "off",
              "frame-inject=%r means off" % val)

print("\n# %d checks, %d failed" % (checks, len(failures)))
for f in failures:
    print("# FAILED: %s" % f)
sys.exit(1 if failures else 0)
