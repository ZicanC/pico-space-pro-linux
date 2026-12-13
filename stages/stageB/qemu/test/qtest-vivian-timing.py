#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-timing - host-side stage timing of the display path (M5.11, vivian-timing.h).

What this covers without a guest:
  * frame-timing is off by default: no "timing" hook, and a bad value is refused at realize;
  * with frame-timing=on, every replayed input frame gives one record, accepted or dropped
    (a duplicate frame number is a "dup" record), with the frame number, the eye count and
    non-zero durations for the stages that ran (marker decode, hash, eye unfold, eye band,
    stale stash), and zero for the stages that did not (MR camera and blend, screen stages);
  * the change thumbnail: unknown for the first frame, 0 for a frame whose pixels differ from
    the previous one only in the marker band, large for a frame whose content changed;
  * the clock: the records and "timing now" lie between two readings of this process's
    CLOCK_MONOTONIC taken around them, so a profile run can compare them with its own;
  * "timing reset" empties the ring;
  * measurement only: the same replays with frame-timing=on and off give byte-identical
    transcripts.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-timing.py
"""

import csv
import importlib.util
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)
_spec = importlib.util.spec_from_file_location(
    "frame_mark", "/stageb/userspace/tools/frame-mark.py")
fmtool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fmtool)

OUT = "/stageb/out/p3/a/qtest"
WORK = "/stageb/out/m511/qtest"
W, H = 1280, 200
EYES = {"frame-eyes": "on", "frame-eye-split": "lr"}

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


def mono():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def frame(path, frame_no, shade):
    """A marked frame: a horizontal ramp offset by `shade`, the band at the top left."""
    row = bytearray()
    for x in range(W):
        v = (x + shade) & 0xFF
        row += bytes((v, (v * 3) & 0xFF, 255 - v))
    px = bytearray(row * H)
    fmtool.draw_band(px, W, H, frame_no, kind=0, cell=8)
    with open(path, "wb") as fp:
        fp.write(b"P6\n%d %d\n255\n" % (W, H))
        fp.write(bytes(px))
    return path


def kv(reply):
    out = {}
    for tok in reply.split()[1:]:
        if "=" in tok:
            k, v = tok.split("=", 1)
            out[k] = v
    return out


os.makedirs(WORK, exist_ok=True)
os.makedirs(OUT, exist_ok=True)
F1 = frame(f"{WORK}/f1.ppm", 1, 0)
F2 = frame(f"{WORK}/f2.ppm", 2, 0)       # same content, only the band differs
F3 = frame(f"{WORK}/f3.ppm", 3, 97)      # the content moved
REPLAYS = (F1, F2, F2, F3)                # the second F2 is a duplicate number

# ------------------------------------------------------------- 1. off by default
print("\n== 1. off by default, validated")
with ql.VivianQTest(transcript="none", props=dict(EYES)) as q:
    r = q.hook("timing status")
    check(not r.startswith("ok"), "no timing hook without frame-timing=on (reply %r)" % r[:40])
try:
    with ql.VivianQTest(transcript="none", props={"frame-timing": "sometimes"}) as q:
        q.hook("frame status")
        check(False, "frame-timing=sometimes must be refused at realize")
except Exception:
    check(True, "frame-timing=sometimes is refused at realize")

# ------------------------------------------------------------- 2. records
print("\n== 2. one record per offered frame")
csv_path = f"{WORK}/timing.csv"
with ql.VivianQTest(transcript=f"{OUT}/timing-on.transcript",
                    props=dict(EYES, **{"frame-timing": "on"})) as q:
    st = kv(q.hook("timing status"))
    check(st.get("on") == "1" and st.get("recs") == "0", "fresh device: on=1 recs=0 (%s)" % st)
    t_before = mono()
    replies = [q.hook("frame replay %s" % p) for p in REPLAYS]
    t_after = mono()
    now = q.hook("timing now")
    t_now_after = mono()
    check([r.split()[0] for r in replies] == ["ok", "ok", "err", "ok"],
          "replies: ok ok err(dup) ok (%s)" % [r[:24] for r in replies])
    st = kv(q.hook("timing status"))
    check(st.get("recs") == "4" and st.get("taken") == "3" and st.get("drops") == "1",
          "status counts recs=4 taken=3 drops=1 (%s %s %s)" % (st.get("recs"), st.get("taken"), st.get("drops")))
    for stage in ("tap_mark", "hash", "unfold", "eye_mark", "stash", "thumb"):
        check(int(st.get(stage, "0")) > 0, "stage %s has time (%s ns)" % (stage, st.get(stage)))
    for stage in ("camera", "blend", "screen", "alpha_unfold", "tap_copy", "inject_copy"):
        check(st.get(stage) == "0", "stage %s did not run (%s ns)" % (stage, st.get(stage)))
    try:
        t = int(now.split()[1])
    except (IndexError, ValueError):
        t = -1
    check(now.startswith("ok ") and t_after <= t <= t_now_after,
          "timing now lies on this process's CLOCK_MONOTONIC (%d <= %d <= %d)" % (t_after, t, t_now_after))
    r = q.hook("timing save %s" % csv_path)
    check(r == "ok rows=4", "timing save: %r" % r)
    rows = list(csv.DictReader(open(csv_path)))
    check(len(rows) == 4, "CSV has 4 rows (%d)" % len(rows))
    if len(rows) == 4:
        check([r["frame"] for r in rows] == ["1", "2", "2", "3"], "frame numbers 1 2 2 3")
        check([r["status"] for r in rows] == ["ok", "ok", "dup", "ok"], "status ok ok dup ok")
        check([r["eyes"] for r in rows] == ["2", "2", "0", "2"], "two eye frames per accepted frame")
        tin = [int(r["t_in_ns"]) for r in rows]
        tdone = [int(r["t_done_ns"]) for r in rows]
        check(all(t_before <= a <= b <= t_after for a, b in zip(tin, tdone)),
              "t_in <= t_done, both inside the replay window on this clock")
        check(tin == sorted(tin), "records in arrival order")
        ch = [r["change_ppm"] for r in rows]
        check(ch[0] == "-", "first frame: no previous thumbnail (%s)" % ch[0])
        check(ch[1] == "0", "band-only difference does not count as a change (%s)" % ch[1])
        check(ch[3] not in ("-", "0") and int(ch[3]) > 500000,
              "moved content: most of the thumbnail changed (%s ppm)" % ch[3])
        cols = [c for c in rows[0] if c.endswith("_ns") and c not in ("t_in_ns", "t_done_ns")]
        check(len(cols) == 14, "14 stage columns (%d)" % len(cols))
        spent = sum(int(rows[0][c]) for c in cols)
        check(spent <= tdone[0] - tin[0], "stage sum <= record span (%d <= %d)" % (spent, tdone[0] - tin[0]))
    r = q.hook("timing reset")
    st = kv(q.hook("timing status"))
    check(r == "ok" and st.get("recs") == "0" and st.get("unfold") == "0", "reset empties the ring")

# ------------------------------------------------------------- 3. measurement only
print("\n== 3. the transcript does not depend on frame-timing")
with ql.VivianQTest(transcript=f"{OUT}/timing-off.transcript", props=dict(EYES)) as q:
    for p in REPLAYS:
        q.hook("frame replay %s" % p)
a = open(f"{OUT}/timing-on.transcript", "rb").read()
b = open(f"{OUT}/timing-off.transcript", "rb").read()
# the on run also issued timing hooks, which move the line counter (first column): compare the
# frame stream without it
fa = [x.split(b" ", 1)[1] for x in a.splitlines() if b" frame " in x]
fb = [x.split(b" ", 1)[1] for x in b.splitlines() if b" frame " in x]
check(len(fa) > 0 and fa == fb, "frame stream byte-identical with timing on and off (%d lines)" % len(fa))

print("\n%d checks, %d failed" % (checks, len(failures)))
sys.exit(1 if failures else 0)
