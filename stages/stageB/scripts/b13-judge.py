#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""b13-judge.py - judge one frame-dir: did the eye backend really produce the two panels
of every input frame? Used by scripts/b13-run-eyes.sh for the straight case and for the
reverse cases, which must be judged by this very same code - a checker that only passes
because it was not looking is worth nothing (docs/b13-eye-backend.md section 6).

  b13-judge.py <frame-dir> <tools-dir> [--split lr|same|tb] [--min N] [--pixels] [--tag]

Exit code 0 = PASS, 1 = FAIL (every reason is printed), 2 = usage.
Checks, in the order a frame travels:
  1. there is at least one input frame with a frame number read out of its pixels;
  2. every input frame number has an eyeL row AND an eyeR row;
  3. each eye dump's own pixels decode back to that frame number and to that eye;
  4. the eye frame numbers strictly increase (a frozen or repeated number fails);
  5. with --pixels: the eye pixels equal the input region for the given split. The rows the
     model writes itself are left out of that comparison: the marker band (the first 8 rows)
     and, with --tag, the visible corner tag (8 rows more).
"""
import csv
import importlib.util
import os
import sys


def load_tools(d):
    spec = importlib.util.spec_from_file_location("fm", d + "/frame-mark.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def region(split, w, h, right):
    if split == "same":
        return 0, 0, w, h
    if split == "tb":
        rh = h // 2
        return 0, (h - rh) if right else 0, w, rh
    rw = w // 2
    return (w - rw) if right else 0, 0, rw, h


def main(argv):
    if len(argv) < 2:
        sys.exit(__doc__)
    root, tools = argv[0], argv[1]
    split, need, pixels, tag = "lr", 1, False, False
    i = 2
    while i < len(argv):
        if argv[i] == "--split":
            split = argv[i + 1]; i += 2
        elif argv[i] == "--min":
            need = int(argv[i + 1]); i += 2
        elif argv[i] == "--pixels":
            pixels = True; i += 1
        elif argv[i] == "--tag":
            tag = True; i += 1
        else:
            sys.exit("b13-judge.py: unknown argument %s" % argv[i])

    fm = load_tools(tools)
    path = os.path.join(root, "frames.csv")
    bad = []
    if not os.path.exists(path):
        print("[b13] FAIL no evidence table in %s" % root)
        print("[b13] verdict=FAIL")
        return 1
    rows = [r for r in csv.DictReader(open(path)) if r["#seq"] != ""]
    ok_rows = [r for r in rows if r["status"] == "ok"]
    ins = [r for r in ok_rows if r["kind"] == "in"]
    eyes = {"eyeL": [r for r in ok_rows if r["kind"] == "eyeL"],
            "eyeR": [r for r in ok_rows if r["kind"] == "eyeR"]}
    print("[b13] %s: %d input, %d eyeL, %d eyeR (split=%s)"
          % (os.path.basename(root), len(ins), len(eyes["eyeL"]),
             len(eyes["eyeR"]), split))

    in_nos = [int(r["frame_no"]) for r in ins if r["frame_no_src"] == "pixel"]
    if len(in_nos) < need:
        bad.append("only %d input frames with a frame number in the pixels, "
                   "want >= %d" % (len(in_nos), need))

    for kind in ("eyeL", "eyeR"):
        nos = [int(r["frame_no"]) for r in eyes[kind]]
        print("[b13] %s frame numbers: %s" % (kind, nos))
        if not nos:
            bad.append("no %s frames at all: the backend produced nothing" % kind)
            continue
        missing = [n for n in in_nos if n not in nos]
        if missing:
            bad.append("%s is missing the input frames %s" % (kind, missing))
        if any(b <= a for a, b in zip(nos, nos[1:])):
            bad.append("%s frame numbers do not strictly increase (%s): a "
                       "frozen or repeated number means the panels are not "
                       "following the input" % (kind, nos))
        for r in eyes[kind]:
            if r["frame_no_src"] != "pixel":
                bad.append("%s row %s took its number from %s, not the pixels"
                           % (kind, r["#seq"], r["frame_no_src"]))
                continue
            f = os.path.join(root, r["file"])
            if not os.path.exists(f):
                bad.append("%s dump %s is missing" % (kind, r["file"]))
                continue
            w, h, rgb = fm.ppm_read(f)
            try:
                no, dk, _ = fm.read_band(rgb, w, h)
            except ValueError as exc:
                bad.append("%s dump %s has no readable band (%s)"
                           % (kind, r["file"], exc))
                continue
            want_kind = 1 if kind == "eyeL" else 2
            if no != int(r["frame_no"]) or dk != want_kind:
                bad.append("%s dump %s reads frame %d kind %d, the table says "
                           "frame %s kind %s"
                           % (kind, r["file"], no, dk, r["frame_no"], want_kind))

    if pixels:
        skip = 16 if tag else 8
        by_no = {int(r["frame_no"]): r for r in ins
                 if r["frame_no_src"] == "pixel"}
        for kind, right in (("eyeL", False), ("eyeR", True)):
            for r in eyes[kind]:
                src = by_no.get(int(r["frame_no"]))
                if not src:
                    continue
                sw, sh, srgb = fm.ppm_read(os.path.join(root, src["file"]))
                ew, eh, ergb = fm.ppm_read(os.path.join(root, r["file"]))
                rx, ry, rw, rh = region(split, sw, sh, right)
                if (ew, eh) != (rw, rh):
                    bad.append("%s frame %s is %dx%d but the %s region of the "
                               "input is %dx%d"
                               % (kind, r["frame_no"], ew, eh, split, rw, rh))
                    continue
                # the band (and the tag) are the model's own pixels
                diff = 0
                for y in range(skip, eh):
                    a = ((ry + y) * sw + rx) * 3
                    b = (y * ew) * 3
                    if srgb[a:a + rw * 3] != ergb[b:b + rw * 3]:
                        diff += 1
                if diff:
                    bad.append("%s frame %s differs from the input region in "
                               "%d of %d compared rows" % (kind, r["frame_no"],
                                                           diff, eh - skip))
        if not bad:
            print("[b13] pixel comparison: every eye row equals its input region")

    for b in bad:
        print("[b13] FAIL %s" % b)
    print("[b13] verdict=%s" % ("PASS" if not bad else "FAIL"))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
