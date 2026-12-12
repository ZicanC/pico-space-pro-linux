#!/usr/bin/env python3
"""Generate the screen-side processing tables of stage B18e, and apply the
same stages independently so a test can compare the model against them.

Specification: stages/stageB/docs/b18-mr-model.md section 3.

EVERY TABLE HERE IS SYNTHETIC AND COMES FROM A FORMULA. The stages, their
order and their table formats are an experimental convention with no stock
evidence, and the tables of a real unit are per-unit calibration data which
does NOT belong in this repository. Nothing here is measured from a device.

Each stage gets a passthrough table and one non-passthrough table whose
result can be worked out by hand:

  chroma      scale = [2, 1, 1]: red is magnified 2x about the centre, green
              and blue untouched
  uniformity  a 2x2 grid of gains 256/128/512/256 in 1/256 units: the top-left
              cell unchanged, the top-right halved, the bottom-left doubled
              (and clamped), the bottom-right unchanged
  gamma       red -> 255 - v (inverted), green -> v (unchanged), blue -> v // 2
  tonemap     curve[y] = y // 2: every pixel's luma is halved and the channels
              follow proportionally
  lut3d       (r, g, b) -> (b, g, r) on a 16^3 grid whose step is exactly
              255/15 = 17: the table is an exact linear function of the index,
              so trilinear interpolation reproduces it exactly at EVERY
              input, which is what makes it hand-computable

usage:
    screen-tables.py write <dir>
    screen-tables.py apply <dir> <stage> <r> <g> <b>     # one pixel
    screen-tables.py selftest
"""

import json
import os
import sys

STAGES = ("chroma", "uniformity", "gamma", "tonemap", "lut3d")
NOTE = "SYNTHETIC. generated from a formula, not measured from any device"


# ------------------------------------------------------------- the tables

def table(stage, variant):
    """variant: "pass" or "test"."""
    if stage == "chroma":
        scale = [1.0, 1.0, 1.0] if variant == "pass" else [2.0, 1.0, 1.0]
        return {"kind": "chroma", "note": NOTE, "scale": scale,
                "centre": [0.5, 0.5]}
    if stage == "uniformity":
        gains = [256, 256, 256, 256] if variant == "pass" else \
                [256, 128, 512, 256]
        return {"kind": "uniformity", "note": NOTE, "cols": 2, "rows": 2,
                "gain_q8": gains}
    if stage == "gamma":
        if variant == "pass":
            t = [list(range(256)) for _ in range(3)]
        else:
            t = [[255 - v for v in range(256)],
                 list(range(256)),
                 [v // 2 for v in range(256)]]
        return {"kind": "gamma", "note": NOTE, "size": 256, "table": t}
    if stage == "tonemap":
        t = list(range(256)) if variant == "pass" else \
            [v // 2 for v in range(256)]
        return {"kind": "tonemap", "note": NOTE, "size": 256, "table": t}
    if stage == "lut3d":
        # size 16: 15 steps of exactly 17, so the node values are an exact
        # linear function of the index and trilinear interpolation reproduces
        # the table exactly for EVERY input, not just at the nodes.
        n = 16
        out = []
        for bi in range(n):
            for gi in range(n):
                for ri in range(n):
                    r = ri * 255 // (n - 1)
                    g = gi * 255 // (n - 1)
                    b = bi * 255 // (n - 1)
                    out.append([r, g, b] if variant == "pass" else [b, g, r])
        return {"kind": "lut3d", "note": NOTE, "size": n, "table": out}
    raise ValueError(stage)


def write_all(d):
    os.makedirs(d, exist_ok=True)
    paths = {}
    for stage in STAGES:
        for variant in ("pass", "test"):
            p = "%s/%s-%s.json" % (d, stage, variant)
            with open(p, "w") as f:
                json.dump(table(stage, variant), f, sort_keys=True)
                f.write("\n")
            paths[(stage, variant)] = p
    return paths


# ------------------------------- the stages again, independently of the model

def clamp(v):
    return 0 if v < 0 else 255 if v > 255 else int(v)


def apply_uniformity(tab, px, w, h):
    """px: a bytearray of w*h*3. In place."""
    for y in range(h):
        cy = min(y * tab["rows"] // h, tab["rows"] - 1)
        for x in range(w):
            cx = min(x * tab["cols"] // w, tab["cols"] - 1)
            g = tab["gain_q8"][cy * tab["cols"] + cx]
            o = (y * w + x) * 3
            for ch in range(3):
                px[o + ch] = clamp((px[o + ch] * g + 128) // 256)


def apply_gamma(tab, px, w, h):
    for i in range(w * h):
        for ch in range(3):
            px[i * 3 + ch] = tab["table"][ch][px[i * 3 + ch]]


def apply_tonemap(tab, px, w, h):
    for i in range(w * h):
        o = i * 3
        r, g, b = px[o], px[o + 1], px[o + 2]
        yv = min(255, (77 * r + 150 * g + 29 * b) // 256)
        t = tab["table"][yv]
        if yv == 0:
            px[o] = px[o + 1] = px[o + 2] = t
            continue
        for ch in range(3):
            px[o + ch] = clamp((px[o + ch] * t + yv // 2) // yv)


def apply_lut3d(tab, px, w, h):
    n = tab["size"]
    cube = tab["table"]
    for i in range(w * h):
        o = i * 3
        lo, fr = [], []
        for ch in range(3):
            gv = px[o + ch] * (n - 1) / 255.0
            l = min(int(gv), n - 2)
            lo.append(l)
            fr.append(gv - l)
        acc = [0.0, 0.0, 0.0]
        for corner in range(8):
            wgt = 1.0
            idx = []
            for ch in range(3):
                bit = (corner >> ch) & 1
                idx.append(lo[ch] + bit)
                wgt *= fr[ch] if bit else 1.0 - fr[ch]
            if wgt == 0.0:
                continue
            ent = cube[(idx[2] * n + idx[1]) * n + idx[0]]
            for ch in range(3):
                acc[ch] += wgt * ent[ch]
        for ch in range(3):
            px[o + ch] = clamp(int(acc[ch] + 0.5))


def apply_chroma(tab, px, w, h):
    import math
    src = bytes(px)
    cx, cy = tab["centre"][0] * w, tab["centre"][1] * h
    for y in range(h):
        for x in range(w):
            for ch in range(3):
                sx = cx + (x + 0.5 - cx) / tab["scale"][ch]
                sy = cy + (y + 0.5 - cy) / tab["scale"][ch]
                ix, iy = math.floor(sx), math.floor(sy)
                o = (y * w + x) * 3 + ch
                if ix < 0 or iy < 0 or ix >= w or iy >= h:
                    px[o] = 0
                else:
                    px[o] = src[(iy * w + ix) * 3 + ch]


APPLY = {"chroma": apply_chroma, "uniformity": apply_uniformity,
         "gamma": apply_gamma, "tonemap": apply_tonemap, "lut3d": apply_lut3d}


def apply(stage, tab, px, w, h):
    """Run one stage over a w*h*3 bytearray, in place."""
    APPLY[stage](tab, px, w, h)
    return px


def load(path):
    with open(path) as f:
        return json.load(f)


# ---------------------------------------------------------------- selftest

def selftest():
    import tempfile
    n_fail = 0

    def check(ok, what):
        nonlocal n_fail
        print(("ok   " if ok else "FAIL ") + what)
        if not ok:
            n_fail += 1

    d = tempfile.mkdtemp(prefix="screen-")
    paths = write_all(d)
    check(len(paths) == 10, "ten table files are written (%d)" % len(paths))

    # every passthrough table leaves a picture exactly as it was
    W = H = 8
    base = bytearray()
    for y in range(H):
        for x in range(W):
            base += bytes(((x * 31) % 256, (y * 17) % 256, (x + y) % 256))
    for stage in STAGES:
        px = bytearray(base)
        apply(stage, load(paths[(stage, "pass")]), px, W, H)
        check(px == base, "%s: the passthrough table changes nothing" % stage)

    # gamma: hand-computed
    px = bytearray(b"\x0a\x14\x1e")
    apply_gamma(load(paths[("gamma", "test")]), px, 1, 1)
    check(bytes(px) == bytes((245, 20, 15)),
          "gamma test table: (10,20,30) -> (245,20,15), by hand (%s)"
          % list(px))

    # tonemap: Y = (77*100 + 150*100 + 29*100)/256 = 100, curve -> 50,
    # so every channel is halved
    px = bytearray(b"\x64\x64\x64")
    apply_tonemap(load(paths[("tonemap", "test")]), px, 1, 1)
    check(bytes(px) == bytes((50, 50, 50)),
          "tonemap test table: grey 100 -> 50, by hand (%s)" % list(px))

    # lut3d: a linear table, so interpolation is exact -> r and b swap
    for trip in ((10, 20, 30), (0, 0, 0), (255, 255, 255), (7, 200, 99)):
        px = bytearray(trip)
        apply_lut3d(load(paths[("lut3d", "test")]), px, 1, 1)
        want = (trip[2], trip[1], trip[0])
        check(tuple(px) == want,
              "lut3d test table: %s -> %s exactly (%s)" % (trip, want,
                                                           list(px)))

    # uniformity: the four cells of a 4x4 picture
    px = bytearray(b"\x40" * (4 * 4 * 3))
    apply_uniformity(load(paths[("uniformity", "test")]), px, 4, 4)
    tl = px[(0 * 4 + 0) * 3]
    tr = px[(0 * 4 + 3) * 3]
    bl = px[(3 * 4 + 0) * 3]
    br = px[(3 * 4 + 3) * 3]
    check((tl, tr, bl, br) == (64, 32, 128, 64),
          "uniformity test table: 64 -> 64/32/128/64 in the four cells (%s)"
          % [tl, tr, bl, br])
    px = bytearray(b"\xc0" * (4 * 4 * 3))
    apply_uniformity(load(paths[("uniformity", "test")]), px, 4, 4)
    check(px[(3 * 4 + 0) * 3] == 255,
          "...and the doubled cell clamps at 255 (%d)" % px[(3 * 4 + 0) * 3])

    # chroma: red magnified 2x about the centre, green and blue put
    px = bytearray(4 * 4 * 3)
    px[(1 * 4 + 1) * 3 + 0] = 200          # a red dot at (1,1)
    px[(1 * 4 + 1) * 3 + 1] = 100
    apply_chroma(load(paths[("chroma", "test")]), px, 4, 4)
    red = sorted((i // 3) % 4 for i in range(0, len(px), 3) if px[i] == 200)
    grn = [(i // 3) % 4 for i in range(0, len(px), 3) if px[i + 1] == 100]
    # scale 2 about the centre (2,2): output x samples 2 + (x+0.5-2)/2, so the
    # source dot at x=1 covers output x in {0,1} (and the same in y): twice as
    # big and further from the centre. Green, at scale 1, does not move.
    check(red == [0, 0, 1, 1] and grn == [1],
          "chroma test table: the red dot doubles in size and moves outward "
          "to x in {0,1}, green stays put (red %s, green %s)" % (red, grn))

    print("# %d checks, %d failed" % (1 + 5 + 2 + 4 + 2 + 1, n_fail))
    return 1 if n_fail else 0


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    if argv[1] == "selftest":
        return selftest()
    if argv[1] == "write":
        for k, v in sorted(write_all(argv[2]).items()):
            print("%s %s %s" % (k[0], k[1], v))
        return 0
    if argv[1] == "apply":
        d, stage = argv[2], argv[3]
        px = bytearray(int(v) for v in argv[4:7])
        apply(stage, load("%s/%s-test.json" % (d, stage)), px, 1, 1)
        print(" ".join(str(v) for v in px))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
