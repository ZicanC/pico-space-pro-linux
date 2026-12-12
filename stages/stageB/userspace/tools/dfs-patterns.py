#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dfs-patterns - test patterns for the DFS reference decoder (stage B16).

The acceptance conditions of plan row B16 are "check sampling boundaries,
direction and eye crosstalk with a coordinate grid, a single-pixel pulse and
colour bars". This module generates those patterns and, just as importantly,
CHECKS a decoded panel against them: a pattern whose result nobody can judge
proves nothing.

Nothing here knows any DFS format value. A pattern is a function of the frame
size only; where the decoder samples from is the decoder's business, and the
checks below are written so that they report what they found (which source
pixel each output pixel came from) instead of asserting a layout.

  dfs-patterns.py grid   <w> <h> <out.ppm> [--cell 8]
  dfs-patterns.py pulse  <w> <h> <out.ppm> [--at X,Y]
  dfs-patterns.py bars   <w> <h> <out.ppm> [--n 8]
  dfs-patterns.py eyes   <w> <h> <out.ppm>        left half red, right green
  dfs-patterns.py decode-grid <panel.ppm> [--cell 8]   where did pixels come from
  dfs-patterns.py crosstalk   <panel.ppm> --eye left|right
  dfs-patterns.py selftest

The grid encodes the source coordinate IN the colour, which is what makes a
decoded panel readable: R = x / cell (mod 256), G = y / cell (mod 256),
B = 0x40 on a cell border and 0xc0 inside, so a sampling-boundary error shows
up as a band of wrong B values and a direction error shows up as R and G
running the wrong way.
"""

import argparse
import sys

CELL_DEF = 8


# ------------------------------------------------------------------ images

def new(w, h):
    return [bytearray(w * 3) for _ in range(h)]


def write_ppm(path, rows, w, h):
    with open(path, "wb") as fp:
        fp.write(b"P6\n%d %d\n255\n" % (w, h))
        for r in rows:
            fp.write(bytes(r))


def read_ppm(path):
    with open(path, "rb") as fp:
        data = fp.read()
    if not data.startswith(b"P6"):
        raise ValueError("%s: not a binary PPM" % path)
    vals, i = [], 2
    while len(vals) < 3:
        while i < len(data) and data[i : i + 1].isspace():
            i += 1
        if data[i : i + 1] == b"#":
            while i < len(data) and data[i] != 0x0A:
                i += 1
            continue
        j = i
        while j < len(data) and data[j : j + 1].isdigit():
            j += 1
        vals.append(int(data[i:j]))
        i = j
    w, h, maxv = vals
    if maxv != 255:
        raise ValueError("%s: maxval %d" % (path, maxv))
    i += 1
    px = data[i : i + w * h * 3]
    if len(px) != w * h * 3:
        raise ValueError("%s: short pixel data" % path)
    rows = [bytearray(px[y * w * 3 : (y + 1) * w * 3]) for y in range(h)]
    return w, h, rows


def put(rows, w, x, y, rgb):
    if 0 <= x < w and 0 <= y < len(rows):
        rows[y][x * 3 : x * 3 + 3] = bytes(rgb)


def get(rows, w, x, y):
    return tuple(rows[y][x * 3 : x * 3 + 3])


# ---------------------------------------------------------------- patterns

def grid_rgb(x, y, cell):
    border = (x % cell == 0) or (y % cell == 0) or \
             (x % cell == cell - 1) or (y % cell == cell - 1)
    return ((x // cell) & 0xFF, (y // cell) & 0xFF, 0x40 if border else 0xC0)


def pat_grid(w, h, cell=CELL_DEF):
    rows = new(w, h)
    for y in range(h):
        for x in range(w):
            put(rows, w, x, y, grid_rgb(x, y, cell))
    return rows


def pat_pulse(w, h, at=None):
    """A single white pixel on black. Finds mirroring, rotation and offset."""
    rows = new(w, h)
    x, y = at if at else (w // 3, h // 4)
    put(rows, w, x, y, (255, 255, 255))
    return rows, (x, y)


def pat_bars(w, h, n=8):
    """Vertical colour bars; the order finds a left/right mirror."""
    colours = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0),
               (0, 255, 255), (255, 0, 255), (255, 255, 255), (64, 64, 64)]
    rows = new(w, h)
    for y in range(h):
        for x in range(w):
            put(rows, w, x, y, colours[(x * n // max(w, 1)) % len(colours)])
    return rows


def pat_eyes(w, h):
    """Left half pure red, right half pure green: any green pixel on the left
    panel (or red on the right) is eye crosstalk, nothing else looks like it."""
    rows = new(w, h)
    for y in range(h):
        for x in range(w):
            put(rows, w, x, y, (255, 0, 0) if x < w // 2 else (0, 255, 0))
    return rows


# ------------------------------------------------------------------ checks

def decode_grid(path, cell=CELL_DEF, skip_rows=0):
    """Read a decoded panel that came from pat_grid and report, per output
    row/column, which source cell it was sampled from. Prints the corners, the
    step along each axis and how many pixels sit on a cell border.

    skip_rows ignores that many rows at the top. The DFS link carries its
    metadata INSIDE the image (b15-dfs-vivian-side.md section 5.6), so the
    output rows that sample the metadata row do not hold picture at all; a
    caller that knows how many those are says so here."""
    w, h, rows = read_ppm(path)
    if skip_rows:
        rows = rows[skip_rows:]
        h -= skip_rows
    corners = {name: get(rows, w, x, y) for name, (x, y) in
               (("tl", (0, 0)), ("tr", (w - 1, 0)),
                ("bl", (0, h - 1)), ("br", (w - 1, h - 1)))}
    dx = [get(rows, w, x, h // 2)[0] for x in range(0, w, max(w // 8, 1))]
    dy = [get(rows, w, w // 2, y)[1] for y in range(0, h, max(h // 8, 1))]
    border = sum(1 for y in range(h) for x in range(w)
                 if get(rows, w, x, y)[2] == 0x40)
    print("panel %dx%d cell %d" % (w, h, cell))
    for k in ("tl", "tr", "bl", "br"):
        r, g, b = corners[k]
        print("  %s source cell (%d,%d) %s" %
              (k, r, g, "border" if b == 0x40 else "inside"))
    print("  R along x: %s" % dx)
    print("  G along y: %s" % dy)
    print("  pixels on a cell border: %d (%.2f%%)" %
          (border, 100.0 * border / max(w * h, 1)))
    mono_x = all(b >= a for a, b in zip(dx, dx[1:]))
    mono_y = all(b >= a for a, b in zip(dy, dy[1:]))
    print("  x increases left to right: %s" % mono_x)
    print("  y increases top to bottom: %s" % mono_y)
    return mono_x and mono_y


def crosstalk(path, eye, skip_rows=0):
    """Count the pixels of the other eye's colour on this panel (pat_eyes).

    skip_rows ignores that many rows at the top - see decode_grid."""
    w, h, rows = read_ppm(path)
    if skip_rows:
        rows = rows[skip_rows:]
        h -= skip_rows
    own, other = 0, 0
    for y in range(h):
        for x in range(w):
            r, g, _ = get(rows, w, x, y)
            if r > 128 and g < 64:
                own += 1 if eye == "left" else 0
                other += 0 if eye == "left" else 1
            elif g > 128 and r < 64:
                own += 1 if eye == "right" else 0
                other += 0 if eye == "right" else 1
    print("panel %dx%d eye=%s own=%d other=%d verdict=%s" %
          (w, h, eye, own, other, "CLEAN" if other == 0 else "CROSSTALK"))
    return other == 0


# ---------------------------------------------------------------- self-test

def selftest():
    checks = failures = 0

    def check(cond, what):
        nonlocal checks, failures
        checks += 1
        print("%s %s" % ("ok  " if cond else "not ok", what))
        if not cond:
            failures += 1

    rows = pat_grid(32, 16, 8)
    check(get(rows, 32, 0, 0) == (0, 0, 0x40), "grid (0,0) is cell 0,0 border")
    check(get(rows, 32, 9, 9) == (1, 1, 0xC0), "grid (9,9) is cell 1,1 inside")
    check(get(rows, 32, 16, 8)[0] == 2, "grid R counts cells along x")
    check(get(rows, 32, 8, 15)[1] == 1, "grid G counts cells along y")

    rows, (px, py) = pat_pulse(20, 12)
    lit = [(x, y) for y in range(12) for x in range(20)
           if get(rows, 20, x, y) != (0, 0, 0)]
    check(lit == [(px, py)], "the pulse is exactly one pixel")

    rows = pat_bars(16, 4, 8)
    check(get(rows, 16, 0, 0) == (255, 0, 0), "first bar is red")
    check(get(rows, 16, 2, 0) == (0, 255, 0), "second bar is green")

    rows = pat_eyes(8, 2)
    check(get(rows, 8, 0, 0) == (255, 0, 0) and
          get(rows, 8, 7, 0) == (0, 255, 0), "eyes pattern: red | green")

    # a round trip through the PPM reader, so the checks above also hold for
    # what the decoder will be handed
    import tempfile
    import os
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "g.ppm")
        rows = pat_grid(24, 24, 8)
        write_ppm(p, rows, 24, 24)
        w, h, back = read_ppm(p)
        check((w, h) == (24, 24) and back == rows, "PPM round trip is exact")
        check(decode_grid(p, 8), "decode-grid reports both axes increasing")
        p2 = os.path.join(d, "e.ppm")
        write_ppm(p2, pat_eyes(8, 8), 8, 8)
        # the left half of the eyes pattern is a clean left panel
        left = [bytearray(r[: 4 * 3]) for r in pat_eyes(8, 8)]
        p3 = os.path.join(d, "l.ppm")
        write_ppm(p3, left, 4, 8)
        check(crosstalk(p3, "left"), "a clean left panel has no crosstalk")
        check(not crosstalk(p2, "left"), "the full frame does show crosstalk")

    print("\n# %d checks, %d failed" % (checks, failures))
    return 1 if failures else 0


# --------------------------------------------------------------------- main

def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("cmd", choices=["grid", "pulse", "bars", "eyes",
                                    "decode-grid", "crosstalk", "selftest"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--cell", type=int, default=CELL_DEF)
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--at")
    ap.add_argument("--eye", choices=["left", "right"], default="left")
    ap.add_argument("--skip-rows", type=int, default=0,
                    help="ignore this many top rows (the metadata row's "
                         "output zone carries no picture)")
    a = ap.parse_args(argv)

    if a.cmd == "selftest":
        return selftest()
    if a.cmd == "decode-grid":
        if len(a.args) != 1:
            ap.error("decode-grid needs <panel.ppm>")
        return 0 if decode_grid(a.args[0], a.cell, a.skip_rows) else 1
    if a.cmd == "crosstalk":
        if len(a.args) != 1:
            ap.error("crosstalk needs <panel.ppm>")
        return 0 if crosstalk(a.args[0], a.eye, a.skip_rows) else 1

    if len(a.args) != 3:
        ap.error("%s needs <w> <h> <out.ppm>" % a.cmd)
    w, h, out = int(a.args[0]), int(a.args[1]), a.args[2]
    if a.cmd == "grid":
        rows = pat_grid(w, h, a.cell)
    elif a.cmd == "pulse":
        at = tuple(int(v) for v in a.at.split(",")) if a.at else None
        rows, _ = pat_pulse(w, h, at)
    elif a.cmd == "bars":
        rows = pat_bars(w, h, a.n)
    else:
        rows = pat_eyes(w, h)
    write_ppm(out, rows, w, h)
    print("%s: %dx%d %s" % (out, w, h, a.cmd))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
