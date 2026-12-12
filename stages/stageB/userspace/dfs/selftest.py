#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""selftest.py - the reference decoder's own test (stage B16).

What it covers, and which layer each part belongs to (see psl-dfs.h):

  1. the parameter loader and its source rule;
  2. params/vivian-side.params: loads, and every value is sourced or marked
     assumed;
  3. layer 2 against the record's OWN 13 samples
     (research/reverse-engineering/b15/vivian_dfs_samples.py), u16 and u32,
     each with the expected verdict - this part is independent of the encoder;
  4. layers 1+2+3 over real pixels on the reduced test geometry of
     params/selftest.params: the carrier round trip, hand-computed control
     points, the zone walk, the 1:1 identity of the centre zone;
  5. interpolation: all three filters, the 1:1 identity, a constant region,
     bilinear's midpoint, and what the zone-edge rule changes;
  6. robustness: every sample class injected into the PIXELS, the three
     meta.invalid.action choices, the B redundancy bit, carrier.row=bottom,
     and noise on the carrier pixels (the stand-in for the DSC);
  7. orientation: rotation 180, 90/270 refused on a non-square panel, and the
     eye order flip.

The carrier layer is AP-sourced, so part 4 agreeing with the encoder would not
be independent verification; parts 3 and 5 are.

Usage: userspace/dfs/selftest.py [--bin out/b16/psl-dfs-decode]
                                 [--samples <dir with the B15 sample files>]
"""

import argparse
import importlib.util
import os
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "dfs_patterns", os.path.join(HERE, "..", "tools", "dfs-patterns.py"))
pat = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pat)

checks = 0
failures = []


def check(cond, what):
    global checks
    checks += 1
    print("%s %s" % ("ok  " if cond else "not ok", what))
    if not cond:
        failures.append(what)


# --------------------------------------------------------------- structure
# Element indices, record section 5.1. Repeated here on purpose: if the C and
# the Python disagree, one of them is wrong and the test says so.
N = 172
I_START, I_CRC_LO, I_CRC_HI = 0, 2, 3
I_FS_MODE, I_DPU_INFO, I_HO, I_VO = 6, 8, 28, 29
I_TCXO, I_TCYO, I_TCXI, I_TCYI, I_SFX, I_SFY = 30, 35, 40, 72, 104, 136
I_END = 168
MARK, SF_ONE = 240, 4096

# The reduced test geometry of params/selftest.params (invented; see that
# file's header).
EYE_W, EYE_H, PAN_W, PAN_H = 1376, 64, 2064, 96
IN_W = 2 * EYE_W
ZX_OUT = (256, 304, 944, 304, 256)
ZY_OUT = (8, 20, 40, 20, 8)
ZSF = (1024, 2048, 4096, 2048, 1024)
CARRIER_PX = N * 8          # 1376


def cumulative(ws):
    out, acc = [], 0
    for w in ws:
        acc += w
        out.append(acc)
    return out


TCXO = cumulative(ZX_OUT)
TCYO = cumulative(ZY_OUT)
TCXI = cumulative([w * s // SF_ONE for w, s in zip(ZX_OUT, ZSF)])
TCYI = cumulative([w * s // SF_ONE for w, s in zip(ZY_OUT, ZSF)])


def meta_crc(elems):
    """Record section 5.4: CRC-32 over elements 4..167, each u16 LE."""
    data = b"".join(struct.pack("<H", v & 0xFFFF) for v in elems[4:168])
    return zlib.crc32(data) & 0xFFFFFFFF


def build_meta(tcxo=None, tcyo=None, tcxi=None, tcyi=None, sfx=None, sfy=None,
               fs_mode=2, in_wh=(EYE_W, EYE_H), out_wh=(PAN_W, PAN_H),
               start=MARK, end=MARK, crc=None):
    e = [0] * N
    e[I_START] = start
    e[4] = 1          # dpu_mode: the value the record's 5x5 presets carry
    e[5] = 1          # gp_mode
    e[I_FS_MODE] = fs_mode
    e[I_DPU_INFO + 4], e[I_DPU_INFO + 5] = in_wh
    e[I_DPU_INFO + 6], e[I_DPU_INFO + 7] = out_wh
    e[I_HO] = out_wh[0] // 32
    e[I_VO] = out_wh[1] // 32
    e[I_TCXO:I_TCXO + 5] = list(tcxo or TCXO)
    e[I_TCYO:I_TCYO + 5] = list(tcyo or TCYO)
    e[I_TCXI:I_TCXI + 5] = list(tcxi or TCXI)
    e[I_TCYI:I_TCYI + 5] = list(tcyi or TCYI)
    e[I_SFX:I_SFX + 5] = list(sfx or ZSF)
    e[I_SFY:I_SFY + 5] = list(sfy or ZSF)
    e[I_END] = end
    c = meta_crc(e) if crc is None else crc
    e[I_CRC_LO] = c & 0xFFFF
    e[I_CRC_HI] = (c >> 16) & 0xFFFF
    return e


# ------------------------------------------------------------- the carrier
# docs/b15-comparison.md "载体层" (AP side): pixel n carries bits 2*(n mod 8)
# and the next of element n/8, low bit first; the low bit is in R, the high bit
# in G, and B is 1 only when both are 1. Values 0 or 255.

def write_carrier(rows, w, elems, x0, row, hi=255, lo=0):
    for n in range(CARRIER_PX):
        v = elems[n // 8]
        b0 = (v >> (2 * (n % 8))) & 1
        b1 = (v >> (2 * (n % 8) + 1)) & 1
        pat.put(rows, w, x0 + n, row,
                (hi if b0 else lo, hi if b1 else lo,
                 hi if (b0 and b1) else lo))


def frame(pattern_rows, elems_left, elems_right=None, row_pos="top",
          hi=255, lo=0):
    rows = [bytearray(r) for r in pattern_rows]
    row = 0 if row_pos == "top" else len(rows) - 1
    write_carrier(rows, IN_W, elems_left, 0, row, hi, lo)
    write_carrier(rows, IN_W, elems_right or elems_left, EYE_W, row, hi, lo)
    return rows


def run(binary, args):
    p = subprocess.run([binary] + args, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def variant(base, out, **repl):
    """A copy of a parameter file with some keys replaced ('__' is '.')."""
    with open(base) as fp:
        text = fp.read()
    for k, v in repl.items():
        key = k.replace("__", ".")
        lines, done = [], False
        for line in text.splitlines():
            if line.split("=")[0].strip() == key and not line.startswith("#"):
                lines.append("%s = %s" % (key, v))
                done = True
            else:
                lines.append(line)
        assert done, "key %s not in %s" % (key, base)
        text = "\n".join(lines) + "\n"
    with open(out, "w") as fp:
        fp.write(text)
    return out


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", default=os.path.join(HERE, "..", "..", "out",
                                                  "b16", "psl-dfs-decode"))
    ap.add_argument("--samples", default=None)
    a = ap.parse_args(argv)
    binary = os.path.abspath(a.bin)
    if not os.path.exists(binary):
        print("selftest: no %s (run userspace/dfs/build.sh)" % binary)
        return 2
    real = os.path.join(HERE, "params", "vivian-side.params")
    small = os.path.join(HERE, "params", "selftest.params")

    with tempfile.TemporaryDirectory() as d:
        L = os.path.join(d, "L.ppm")
        R = os.path.join(d, "R.ppm")

        # ============================================= 1. parameter loader
        print("== 1. the parameter loader and its source rule")
        bad = os.path.join(d, "bad.params")
        with open(bad, "w") as fp:
            fp.write("rotation = 90\n")
        rc, out = run(binary, ["--params", bad, "--dump"])
        check(rc == 1 and "neither" in out and ".source" in out,
              "a value with no .source and no .assumed is refused")
        with open(bad, "w") as fp:
            fp.write("nonsense.key = 1\nnonsense.key.source = x\n")
        rc, out = run(binary, ["--params", bad, "--dump"])
        check(rc == 1 and "unknown key" in out, "an unknown key is refused")
        with open(bad, "w") as fp:
            fp.write("eye.w = wide\neye.w.source = x\n")
        rc, out = run(binary, ["--params", bad, "--dump"])
        check(rc == 1 and "not a number" in out,
              "a non-numeric value is refused")
        for key, val, want in (("rotation", "45", "rotation must be"),
                               ("interp", "magic", "interp must be"),
                               ("carrier.row", "middle", "must be top or"),
                               ("meta.invalid.action", "ignore",
                                "must be preset"),
                               ("interp.zone_edge", "wrap",
                                "must be truncate")):
            with open(bad, "w") as fp:
                fp.write("%s = %s\n%s.assumed = 1\n" % (key, val, key))
            rc, out = run(binary, ["--params", bad, "--dump"])
            check(rc == 1 and want in out, "%s = %s is refused" % (key, val))
        with open(bad, "w") as fp:
            fp.write("rotation = 0\nrotation.assumed = 1\n")
        rc, out = run(binary, ["--params", bad, "--dump"])
        check(rc == 1 and "unset:" in out,
              "a file missing the required geometry is refused with 'unset:'")

        # ===================================== 2. params/vivian-side.params
        print("\n== 2. params/vivian-side.params (filled from the record)")
        rc, out = run(binary, ["--params", real, "--dump"])
        check(rc == 0, "it loads")
        check("in = 4160x2176" in out and "eye = 2080x2176" in out and
              "panel = 3552x3840" in out,
              "the geometry is the record's section 3")
        check("1376 px, 2 bit/px" in out, "the carrier is 1376 px, 2 bit/px")
        check("preset tcxo = 512 1216 2336 3040 3552" in out and
              "preset tcxi = 128 480 1600 1952 2080" in out,
              "the fallback preset is the section 4.3 default (centre "
              "1120x1152 at 1:1)")
        last = [l for l in out.splitlines() if l.startswith("values:")][-1]
        n_set = int(last.split()[1])
        n_src = int(last.split(",")[1].split()[0])
        n_asm = int(last.split(",")[2].split()[0])
        check(n_set == n_src + n_asm and n_src > 0 and n_asm > 0,
              "every value is sourced or marked assumed (%s)" % last.strip())
        with open(real) as fp:
            text = fp.read()
        check("b15-dfs-ap-side" in text and "NOT independent" in text,
              "the file names the one AP-sourced block and says agreement "
              "there is not independent verification")
        # The frame-number band and the metadata row must not share a row.
        # bl + top is the pair the compositor's DPU encoder currently emits
        # (its interim result); both values are still assumptions.
        row = [l for l in out.splitlines() if "carrier" in l and "row" in l]
        mark = [l for l in out.splitlines() if "mark_origin" in l]
        check(("row top" in " ".join(row) or "row = top" in " ".join(row))
              and "bl" in " ".join(mark),
              "the band and the metadata row are on different rows "
              "(carrier.row=top with frame.mark_origin=bl): %s %s"
              % (row, mark))

        # ============== 3. layer 2 against the record's own 13 samples
        print("\n== 3. layer 2 against the record's own 13 samples")
        sdir = a.samples
        if not sdir:
            # the repo checkout, then the path the stage B base image sees
            # (env.sh mounts the research notes at /re)
            for gen in (os.path.abspath(os.path.join(
                            HERE, "..", "..", "..", "..", "research",
                            "reverse-engineering", "b15",
                            "vivian_dfs_samples.py")),
                        "/re/b15/vivian_dfs_samples.py"):
                if os.path.exists(gen):
                    sdir = os.path.join(d, "b15s")
                    subprocess.run([sys.executable, gen, "--out", sdir],
                                   capture_output=True, check=True)
                    break
        if not sdir or not os.path.isdir(sdir):
            check(False, "the B15 sample files are available")
        else:
            expect = {
                "valid_min":         (True,  None),
                "trunc_171":         (False, "element count 171"),
                "trunc_no_end":      (False, "element count 168"),
                "trunc_172_bytes":   (False, "element count 86"),
                "oob_out_right":     (False, "last output bound"),
                "oob_in_right":      (False, "last input bound"),
                "oob_non_monotonic": (False, "not non-decreasing"),
                "oob_sf_zero":       (False, "scale 0 outside"),
                "oob_sf_gt_one":     (False, "scale 8192 outside"),
                "oob_fs_mode":       (False, "does not fit in 2 bits"),
                "oob_wide_value":    (False, "wider than 16 bits"),
                "bad_crc":           (False, "crc "),
                "bad_end_mark":      (False, "end marker 0"),
            }
            for name, (ok_want, needle) in sorted(expect.items()):
                f = os.path.join(sdir, name + ".u32le.bin")
                rc, out = run(binary, ["--params", real, "--meta-bin", f,
                                       "--u32"])
                good = (rc == 0) if ok_want else (rc == 3)
                if needle:
                    good = good and needle in out
                check(good, "sample %-17s -> %s" % (
                    name, "valid" if ok_want else "rejected (%s)"
                    % needle.strip()))
            f = os.path.join(sdir, "oob_wide_value.u16le.bin")
            rc, out = run(binary, ["--params", real, "--meta-bin", f])
            check(rc == 0,
                  "oob_wide_value in u16 form is indistinguishable from valid "
                  "- 16 bits per element is all the carrier has, so that "
                  "sample cannot be caught through pixels at all")
            f = os.path.join(sdir, "valid_min.u16le.bin")
            rc, out = run(binary, ["--params", real, "--meta-bin", f])
            check(rc == 0 and "172 u16 element" in out,
                  "valid_min is valid in the 344-byte u16 form as well")

        # ===================== 4. the whole pixel path, reduced geometry
        print("\n== 4. all three layers over real pixels (reduced geometry)")
        grid = pat.pat_grid(IN_W, EYE_H, 8)
        good = build_meta()
        f_grid = os.path.join(d, "grid.ppm")
        pat.write_ppm(f_grid, frame(grid, good), IN_W, EYE_H)
        rc, out = run(binary, ["--params", small, "--in", f_grid,
                               "--left", L, "--right", R])
        check(rc == 0 and "zones=frame" in out,
              "the frame decodes and the zones come from the frame itself")
        check("redundancy_err=0 ambiguous=0" in out,
              "the carrier reads back with no redundancy error")
        check("zones_walked=25" in out, "5 x 5 = 25 zone rectangles walked")
        check("samples=%d" % (PAN_W * PAN_H) in out,
              "all %d panel pixels written" % (PAN_W * PAN_H))
        pw, ph, prows = pat.read_ppm(L)
        check((pw, ph) == (PAN_W, PAN_H), "the panel is %dx%d" % (PAN_W, PAN_H))

        # Hand-computed control points. Rule (a) of psl-dfs-unfold.c:
        #   pos = in_start + (2u+1)*sf / (2*4096) - 0.5, nearest = floor(pos+.5)
        # x zone 0 has sf=1024 (4:1 upscale): u=0..3 -> input 0, u=4..7 -> 1.
        y_mid = TCYO[1] + 1                 # inside the 1:1 y zone
        src_y = TCYI[1] + (y_mid - TCYO[1])
        for ox, want_ix in ((0, 0), (3, 0), (4, 1), (7, 1), (255, 63)):
            check(pat.get(prows, pw, ox, y_mid) ==
                  pat.get(grid, IN_W, want_ix, src_y),
                  "x zone 0 (1/4): panel x=%d reads input x=%d"
                  % (ox, want_ix))
        same = all(pat.get(prows, pw, TCXO[1] + u, y_mid) ==
                   pat.get(grid, IN_W, TCXI[1] + u, src_y)
                   for u in range(ZX_OUT[2]))
        check(same, "the 1:1 centre zone is copied pixel for pixel (%d px)"
              % ZX_OUT[2])
        pwr, _, prrows = pat.read_ppm(R)
        check(pat.get(prrows, pwr, TCXO[1], y_mid) ==
              pat.get(grid, IN_W, EYE_W + TCXI[1], src_y),
              "the right panel reads the second half of the frame")
        pulse, (px, py) = pat.pat_pulse(IN_W, EYE_H,
                                        (TCXI[1] + 5, TCYI[1] + 3))
        f_pulse = os.path.join(d, "pulse.ppm")
        pat.write_ppm(f_pulse, frame(pulse, good), IN_W, EYE_H)
        run(binary, ["--params", small, "--in", f_pulse, "--left", L,
                     "--eye", "left"])
        pw, ph, prows = pat.read_ppm(L)
        # Rows above TCYO[0] are the output of the metadata row, which is a
        # bright 0/255 pattern (record section 5.6: the metadata occupies
        # image pixels). Only the picture rows are looked at here.
        lit = [(x, y) for y in range(TCYO[0], ph) for x in range(pw)
               if pat.get(prows, pw, x, y) != (0, 0, 0)]
        check(lit == [(TCXO[1] + 5, TCYO[1] + 3)],
              "a pulse at input (%d,%d) lands exactly at panel (%d,%d) "
              "(got %s)" % (px, py, TCXO[1] + 5, TCYO[1] + 3, lit[:4]))
        f_eyes = os.path.join(d, "eyes.ppm")
        pat.write_ppm(f_eyes, frame(pat.pat_eyes(IN_W, EYE_H), good),
                      IN_W, EYE_H)
        run(binary, ["--params", small, "--in", f_eyes, "--left", L,
                     "--right", R])
        # The metadata row is INSIDE the image (record section 5.6), so the
        # output rows of y zone 0 sample it and carry no picture. Skip them -
        # and check separately that they really are the only affected rows.
        check(pat.crosstalk(L, "left", skip_rows=TCYO[0]),
              "no crosstalk on the left panel (below the metadata row's zone)")
        check(pat.crosstalk(R, "right", skip_rows=TCYO[0]),
              "no crosstalk on the right panel")
        f_bars = os.path.join(d, "bars.ppm")
        pat.write_ppm(f_bars, frame(pat.pat_bars(IN_W, EYE_H, 8), good),
                      IN_W, EYE_H)
        run(binary, ["--params", small, "--in", f_bars, "--left", L,
                     "--eye", "left"])
        pw, ph, prows = pat.read_ppm(L)
        check(pat.get(prows, pw, TCXO[1], y_mid) !=
              pat.get(prows, pw, TCXO[2] - 1, y_mid),
              "the colour bars survive as bars across the centre zone")
        run(binary, ["--params", small, "--in", f_grid, "--left", L,
                     "--eye", "left"])
        check(pat.decode_grid(L, 8, skip_rows=TCYO[0]),
              "decode-grid: both axes increase, so nothing is mirrored")

        # ========================================= 5. interpolation
        print("\n== 5. interpolation (bounds declared in psl-dfs-unfold.c)")
        for name in ("nearest", "bilinear", "lanczos3"):
            pv = variant(small, os.path.join(d, "i-%s.params" % name),
                         interp=name)
            rc, out = run(binary, ["--params", pv, "--in", f_grid,
                                   "--left", L, "--eye", "left"])
            check(rc == 0, "interp=%s decodes" % name)
            pw, ph, prows = pat.read_ppm(L)
            same = all(pat.get(prows, pw, TCXO[1] + u, y_mid) ==
                       pat.get(grid, IN_W, TCXI[1] + u, src_y)
                       for u in range(ZX_OUT[2]))
            check(same, "interp=%s: the 1:1 zone is bit-exact identity"
                  % name)
        flat = [bytearray([77, 88, 99] * IN_W) for _ in range(EYE_H)]
        f_flat = os.path.join(d, "flat.ppm")
        pat.write_ppm(f_flat, frame(flat, good), IN_W, EYE_H)
        pv = variant(small, os.path.join(d, "i-l3.params"), interp="lanczos3")
        run(binary, ["--params", pv, "--in", f_flat, "--left", L,
                     "--eye", "left"])
        pw, ph, prows = pat.read_ppm(L)
        bad_px = [(x, y) for y in range(TCYO[0], ph) for x in range(pw)
                  if pat.get(prows, pw, x, y) != (77, 88, 99)]
        check(not bad_px, "lanczos3 keeps a constant region exactly constant "
                          "(%d deviating pixels below the metadata zone)"
              % len(bad_px))
        touched = [y for y in range(ph) if any(
            pat.get(prows, pw, x, y) != (77, 88, 99) for x in range(pw))]
        check(touched == list(range(TCYO[0])),
              "and the only rows the metadata row reaches are y zone 0's %d "
              "output rows (got %s) - the record says the metadata sits "
              "inside the image, so this is expected, not a bug"
              % (TCYO[0], touched[:3] + ["..."] if len(touched) > 3
                 else touched))
        ramp = []
        for _ in range(EYE_H):
            row = bytearray()
            for x in range(IN_W):
                v = (x * 4) % 256
                row += bytes((v, v, v))
            ramp.append(row)
        f_ramp = os.path.join(d, "ramp.ppm")
        pat.write_ppm(f_ramp, frame(ramp, good), IN_W, EYE_H)
        pv = variant(small, os.path.join(d, "i-bl.params"), interp="bilinear")
        run(binary, ["--params", pv, "--in", f_ramp, "--left", L,
                     "--eye", "left"])
        pw, ph, prows = pat.read_ppm(L)
        u = 11                             # x zone 1 is sf=2048, a 2x upscale
        got = pat.get(prows, pw, TCXO[0] + u, y_mid)[0]
        i0 = TCXI[0] + u // 2
        want = (((i0 * 4) % 256) + (((i0 + 1) * 4) % 256)) / 2.0
        check(abs(got - want) <= 1,
              "bilinear at a half-sample position is the mean of the two "
              "neighbours within 1 LSB (got %d, want %.1f)" % (got, want))
        pv = variant(small, os.path.join(d, "i-cross.params"),
                     interp="lanczos3", interp__zone_edge="cross")
        _, out_cross = run(binary, ["--params", pv, "--in", f_grid,
                                    "--left", L, "--eye", "left"])
        pv = variant(small, os.path.join(d, "i-trunc.params"),
                     interp="lanczos3", interp__zone_edge="truncate")
        _, out_tr = run(binary, ["--params", pv, "--in", f_grid,
                                 "--left", L, "--eye", "left"])
        cl_cross = int(out_cross.split("clamped=")[1].split()[0])
        cl_tr = int(out_tr.split("clamped=")[1].split()[0])
        check(cl_tr > cl_cross,
              "zone_edge=truncate clamps more taps than cross (%d vs %d), and "
              "both report the count" % (cl_tr, cl_cross))

        # ========================================= 6. robustness
        print("\n== 6. robustness (every class injected into the PIXELS)")
        cases = [
            ("a good frame", build_meta(), 0, None),
            ("start marker cleared", build_meta(start=0), 3, "start marker"),
            ("end marker cleared, CRC recomputed over it",
             build_meta(end=0), 3, "end marker"),
            ("one CRC bit flipped",
             build_meta(crc=meta_crc(build_meta()) ^ 1), 3, "crc "),
            ("output bound past the panel",
             build_meta(tcxo=list(TCXO[:4]) + [PAN_W + 16]), 3,
             "last output bound"),
            ("input bound past the eye",
             build_meta(tcxi=list(TCXI[:4]) + [EYE_W + 64]), 3,
             "last input bound"),
            ("non-monotonic y bounds",
             build_meta(tcyo=[TCYO[0], TCYO[2], TCYO[1], TCYO[3], TCYO[4]]),
             3, "not non-decreasing"),
            ("centre scale 0",
             build_meta(sfx=[1024, 2048, 0, 2048, 1024]), 3, "scale 0"),
            ("a scale above 1.0",
             build_meta(sfy=[2 * SF_ONE] + list(ZSF[1:])), 3, "outside"),
            ("fs_mode 7", build_meta(fs_mode=7), 3, "2 bits"),
            ("the metadata declares the wrong input size",
             build_meta(in_wh=(EYE_W + 8, EYE_H)), 3, "!= eye"),
        ]
        for name, elems, want_rc, needle in cases:
            f = os.path.join(d, "case.ppm")
            pat.write_ppm(f, frame(grid, elems), IN_W, EYE_H)
            rc, out = run(binary, ["--params", small, "--in", f, "--left", L,
                                   "--eye", "left"])
            ok = rc == want_rc and (not needle or needle in out)
            check(ok, "%s -> rc %d%s" % (name, want_rc,
                                         " (%s)" % needle.strip()
                                         if needle else ""))
        bad_meta = build_meta(end=0)
        f_bad = os.path.join(d, "bad.ppm")
        pat.write_ppm(f_bad, frame(grid, bad_meta), IN_W, EYE_H)
        rc, out = run(binary, ["--params", small, "--in", f_bad, "--left", L,
                               "--eye", "left"])
        check(rc == 3 and "zones=preset" in out and "zones_walked=25" in out,
              "action=preset: a picture is still produced, from the preset, "
              "and the issue is reported")
        pv = variant(small, os.path.join(d, "refuse.params"),
                     meta__invalid__action="refuse")
        rc, out = run(binary, ["--params", pv, "--in", f_bad, "--left", L,
                               "--eye", "left"])
        check(rc == 1 and "zones=none" in out and "REFUSED" in out,
              "action=refuse: no picture at all")
        pv = variant(small, os.path.join(d, "hold.params"),
                     meta__invalid__action="hold")
        rc, out = run(binary, ["--params", pv, "--in", f_bad, "--left", L,
                               "--eye", "left"])
        check(rc == 1 and "zones=none" in out,
              "action=hold with no earlier frame refuses")
        rows = frame(grid, good)
        rows[0][2 * 3 + 2] = 255 if rows[0][2 * 3 + 2] == 0 else 0
        f = os.path.join(d, "bred.ppm")
        pat.write_ppm(f, rows, IN_W, EYE_H)
        rc, out = run(binary, ["--params", small, "--in", f, "--left", L,
                               "--eye", "left"])
        check("redundancy_err=1" in out,
              "one wrong B channel is counted as a redundancy error")
        pv = variant(small, os.path.join(d, "noredun.params"),
                     carrier__b_redundancy="0")
        rc, out = run(binary, ["--params", pv, "--in", f, "--left", L,
                               "--eye", "left"])
        check("redundancy_err=0" in out,
              "carrier.b_redundancy=0 stops using the B channel")
        pv = variant(small, os.path.join(d, "bottom.params"),
                     carrier__row="bottom", frame__mark_origin="tl")
        f = os.path.join(d, "bot.ppm")
        pat.write_ppm(f, frame(grid, good, row_pos="bottom"), IN_W, EYE_H)
        rc, out = run(binary, ["--params", pv, "--in", f, "--left", L,
                               "--eye", "left"])
        check(rc == 0 and "zones=frame" in out,
              "carrier.row=bottom reads the metadata from the last row")
        rc, out = run(binary, ["--params", small, "--in", f, "--left", L,
                               "--eye", "left"])
        check(rc != 0,
              "...and that frame read with carrier.row=top does not silently "
              "work")

        print("\n   noise on the carrier pixels (the DSC stand-in)")
        for amp, want_ok in ((16, True), (64, True), (100, True),
                             (127, True), (200, False)):
            f = os.path.join(d, "noise%d.ppm" % amp)
            pat.write_ppm(f, frame(grid, good, hi=255 - amp, lo=amp),
                          IN_W, EYE_H)
            rc, out = run(binary, ["--params", small, "--in", f, "--left", L,
                                   "--eye", "left"])
            if want_ok:
                check(rc == 0 and "zones=frame" in out,
                      "carrier levels pushed %d towards the middle still "
                      "decode (threshold 128)" % amp)
            else:
                check(rc != 0,
                      "levels pushed %d, past the threshold, do not decode "
                      "silently" % amp)
        pv = variant(small, os.path.join(d, "band.params"),
                     carrier__hi="200", carrier__lo="55")
        f = os.path.join(d, "amb.ppm")
        pat.write_ppm(f, frame(grid, good, hi=128, lo=127), IN_W, EYE_H)
        rc, out = run(binary, ["--params", pv, "--in", f, "--left", L,
                               "--eye", "left"])
        n_amb = int(out.split("ambiguous=")[1].split(")")[0])
        check(n_amb == CARRIER_PX,
              "with hi=200 lo=55 all %d carrier pixels are reported ambiguous "
              "(got %d)" % (CARRIER_PX, n_amb))

        # ========================================= 7. orientation
        print("\n== 7. orientation")
        pv = variant(small, os.path.join(d, "rot180.params"), rotation="180")
        run(binary, ["--params", pv, "--in", f_pulse, "--left", L,
                     "--eye", "left"])
        pw, ph, prows = pat.read_ppm(L)
        # rotated by 180, the metadata zone's output is at the BOTTOM
        lit = [(x, y) for y in range(ph - TCYO[0]) for x in range(pw)
               if pat.get(prows, pw, x, y) != (0, 0, 0)]
        check(lit == [(PAN_W - 1 - (TCXO[1] + 5), PAN_H - 1 - (TCYO[1] + 3))],
              "rotation=180 maps the pulse to the opposite corner: %s" % lit)
        for rot in ("90", "270"):
            pv = variant(small, os.path.join(d, "rot%s.params" % rot),
                         rotation=rot)
            rc, out = run(binary, ["--params", pv, "--in", f_grid,
                                   "--left", L, "--eye", "left"])
            check(rc == 1 and "square panel" in out,
                  "rotation=%s is refused on a non-square panel instead of "
                  "cropping" % rot)
        pv = variant(small, os.path.join(d, "swap.params"),
                     eye__right_first="1")
        run(binary, ["--params", pv, "--in", f_grid, "--left", L,
                     "--right", R])
        pw, ph, prows = pat.read_ppm(L)
        check(pat.get(prows, pw, TCXO[1], y_mid) ==
              pat.get(grid, IN_W, EYE_W + TCXI[1], src_y),
              "eye.right_first=1 swaps which half each panel comes from")

        # ================ 8. the full-size path with vivian-side.params
        # Everything above runs on the reduced INVENTED geometry of
        # params/selftest.params. This section is the real one: a 4160x2176
        # link frame, the record's own startup preset (section 4.3) in the
        # metadata, and a 3552x3840 panel out.
        print("\n== 8. the full size, with the record's own preset "
              "(4160x2176 -> 3552x3840)")
        FXO = (512, 1216, 2336, 3040, 3552)
        FXI = (128, 480, 1600, 1952, 2080)
        FYO = (640, 1344, 2496, 3200, 3840)
        FYI = (160, 512, 1664, 2016, 2176)
        FW, FH, FEW, FPW, FPH = 4160, 2176, 2080, 3552, 3840
        fmeta = [0] * N
        fmeta[I_START] = MARK
        fmeta[4] = fmeta[5] = 1
        fmeta[I_FS_MODE] = 2
        fmeta[I_DPU_INFO + 4], fmeta[I_DPU_INFO + 5] = FEW, FH
        fmeta[I_DPU_INFO + 6], fmeta[I_DPU_INFO + 7] = FPW, FPH
        fmeta[I_HO], fmeta[I_VO] = 111, 120
        fmeta[I_TCXO:I_TCXO + 5] = list(FXO)
        fmeta[I_TCYO:I_TCYO + 5] = list(FYO)
        fmeta[I_TCXI:I_TCXI + 5] = list(FXI)
        fmeta[I_TCYI:I_TCYI + 5] = list(FYI)
        fmeta[I_SFX:I_SFX + 5] = list(ZSF)
        fmeta[I_SFY:I_SFY + 5] = list(ZSF)
        fmeta[I_END] = MARK
        c = meta_crc(fmeta)
        fmeta[I_CRC_LO], fmeta[I_CRC_HI] = c & 0xFFFF, (c >> 16) & 0xFFFF

        # R = x low byte, B = x high byte, G = y low byte: every pixel names
        # its own column and row, so a mapping can be checked by hand.
        base = bytearray(FW * 3)
        for x in range(FW):
            base[x * 3] = x & 0xFF
            base[x * 3 + 2] = (x >> 8) & 0xFF
        frows = []
        for y in range(FH):
            r = bytearray(base)
            r[1::3] = bytes([y & 0xFF]) * FW
            frows.append(r)
        write_carrier(frows, FW, fmeta, 0, 0)
        write_carrier(frows, FW, fmeta, FEW, 0)
        f_full = os.path.join(d, "full.ppm")
        pat.write_ppm(f_full, frows, FW, FH)
        rc, out = run(binary, ["--params", real, "--in", f_full,
                               "--left", L, "--right", R])
        check(rc == 0 and "metadata=valid" in out and "zones=frame" in out,
              "the full-size frame decodes from its own metadata: %s"
              % out.strip().splitlines()[:1])
        check("zones_walked=25" in out,
              "all 5x5 = 25 zones are walked")
        check("samples=%d" % (FPW * FPH) in out,
              "one sample per output pixel (%d)" % (FPW * FPH))
        check("clamped=0" in out and "redundancy_err=0" in out,
              "no clamped tap and no carrier redundancy error: %s"
              % [x for x in out.split() if "clamped" in x or
                 "redundancy" in x])
        pw, ph, prows = pat.read_ppm(L)
        check((pw, ph) == (FPW, FPH),
              "the panel is %dx%d (got %dx%d)" % (FPW, FPH, pw, ph))

        def fsrc(x, y):
            return (x & 0xFF, y & 0xFF, (x >> 8) & 0xFF)

        # the 1:1 centre zone: panel (1216+u, 1344+v) == input (480+u, 512+v)
        bad = [(u, v) for v in (0, 1, 575, 1151) for u in range(0, 1120, 7)
               if pat.get(prows, pw, FXO[1] + u, FYO[1] + v) !=
               fsrc(FXI[1] + u, FYI[1] + v)]
        check(not bad,
              "the 1120x1152 centre zone is an exact copy (%d sampled points "
              "differ)" % len(bad))
        # zone 0, sf=1024: four output pixels per input pixel
        check(all(pat.get(prows, pw, k, FYO[1]) == fsrc(k // 4, FYI[1])
                  for k in (0, 1, 2, 3, 4, 8, 100, 511)),
              "x zone 0 is a 4x upscale: panel x reads input x//4")
        # zone 1, sf=2048: two output pixels per input pixel
        check(all(pat.get(prows, pw, FXO[0] + k, FYO[1]) ==
                  fsrc(FXI[0] + k // 2, FYI[1])
                  for k in (0, 1, 2, 3, 700, 703)),
              "x zone 1 is a 2x upscale: panel 512+k reads input 128+k//2")
        # y zone 3 and 4, on the far side of the centre
        check(pat.get(prows, pw, FXO[1], FYO[2] + 2) ==
              fsrc(FXI[1], FYI[2] + 1) and
              pat.get(prows, pw, FXO[1], FYO[3] + 4) ==
              fsrc(FXI[1], FYI[3] + 1),
              "y zones 3 and 4 downsample the bottom of the picture")
        rw, rh, rrows = pat.read_ppm(R)
        check(pat.get(rrows, rw, FXO[1], FYO[1]) ==
              fsrc(FEW + FXI[1], FYI[1]),
              "the right panel reads the second 2080-px half of the frame")

    print("\n# %d checks, %d failed" % (checks, len(failures)))
    for f in failures:
        print("# FAILED: %s" % f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
