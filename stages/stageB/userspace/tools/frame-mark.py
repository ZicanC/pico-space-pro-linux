#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""frame-mark - draw and read the B11 frame-number marker band.

The band is the normative way a frame number travels through the display
chain (docs/b11-frame-interface.md section 3). This file is a reference
implementation for the compositor (draw) and for devtools (read); both are
free to implement the four pages of specification themselves, which is the
point of writing it down. The model has its own implementation in C
(qemu/overlay/hw/misc/vivian/vivian-frame.c) and the two are cross-checked by
qemu/test/qtest-vivian-frame.py.

    frame-mark.py encode <frame_no> [--kind in|eyeL|eyeR|test] [--flags N]
        print the 8 marker bytes as hex

    frame-mark.py decode <file.ppm> [--cell N] [--origin tl|bl]
        print "frame_no=<n> kind=<name> flags=<n>" or exit 1 with the reason

    frame-mark.py draw <in.ppm> <out.ppm> <frame_no> [--kind ...] [--cell N]
        copy in.ppm to out.ppm with the band drawn in

    frame-mark.py new <out.ppm> <width> <height> <frame_no> [--kind ...]
        write a test image: the band, four asymmetric corner marks and a
        gradient body (deterministic, no dependencies)

Only binary PPM (P6, maxval 255) is read and written: that is the canonical
payload format of the frame interface and what QMP screendump produces.
"""

import argparse
import sys

MARK_BYTES = 8
MARK_CELLS = MARK_BYTES * 8
MAGIC = 0x5A
VERSION = 1
CELL_DEFAULT = 8
KINDS = {"in": 0, "eyeL": 1, "eyeR": 2, "test": 3}
KIND_NAMES = {v: k for k, v in KINDS.items()}


def crc8(data):
    """CRC-8, polynomial 0x07, init 0x00, no reflection, no final xor."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def encode(frame_no, kind=0, flags=0):
    """The 8 marker bytes."""
    if not 0 <= frame_no <= 0xFFFFFFFF:
        raise ValueError("frame_no out of range")
    b = bytearray(MARK_BYTES)
    b[0] = MAGIC
    b[1] = (VERSION << 4) | (kind & 0xF)
    b[2:6] = frame_no.to_bytes(4, "big")
    b[6] = flags & 0xFF
    b[7] = crc8(b[:7])
    return bytes(b)


def decode_bytes(b):
    """(frame_no, kind, flags) or raise ValueError with the reason."""
    if len(b) != MARK_BYTES:
        raise ValueError("size")
    if b[0] != MAGIC:
        raise ValueError("magic")
    if b[1] >> 4 != VERSION:
        raise ValueError("version")
    if crc8(b[:7]) != b[7]:
        raise ValueError("crc")
    return int.from_bytes(b[2:6], "big"), b[1] & 0xF, b[6]


def luma(r, g, b):
    return (54 * r + 183 * g + 19 * b) >> 8


def read_band(rgb, width, height, cell=CELL_DEFAULT, bottom=False):
    """Read the band out of RGB rows; raise ValueError with the reason."""
    if cell < 2:
        raise ValueError("cell")
    if width < cell * MARK_CELLS or height < cell:
        raise ValueError("size")
    y0 = height - cell if bottom else 0
    bits = bytearray(MARK_BYTES)
    for i in range(MARK_CELLS):
        x0, x1 = i * cell + cell // 4, i * cell + cell - cell // 4
        ys, ye = y0 + cell // 4, y0 + cell - cell // 4
        total = n = 0
        for y in range(ys, ye):
            row = (y * width) * 3
            for x in range(x0, x1):
                p = row + x * 3
                total += luma(rgb[p], rgb[p + 1], rgb[p + 2])
                n += 1
        avg = total // n
        if avg <= 63:
            bit = 0
        elif avg >= 192:
            bit = 1
        else:
            raise ValueError("level")
        bits[i // 8] |= bit << (7 - (i % 8))
    return decode_bytes(bytes(bits))


def draw_band(rgb, width, height, frame_no, kind=0, flags=0,
              cell=CELL_DEFAULT, bottom=False):
    """Draw the band into a bytearray of RGB rows, in place."""
    if width < cell * MARK_CELLS or height < cell:
        raise ValueError("image too small for the band: need %dx%d"
                         % (cell * MARK_CELLS, cell))
    b = encode(frame_no, kind, flags)
    y0 = height - cell if bottom else 0
    for i in range(MARK_CELLS):
        v = 0xFF if (b[i // 8] >> (7 - (i % 8))) & 1 else 0x00
        for y in range(y0, y0 + cell):
            start = (y * width + i * cell) * 3
            rgb[start:start + cell * 3] = bytes([v]) * (cell * 3)
    return rgb


# --------------------------------------------------------------- PPM (P6)

def ppm_read(path):
    with open(path, "rb") as fp:
        data = fp.read()
    if data[:2] != b"P6":
        raise ValueError("not a binary PPM (P6)")
    vals, i = [], 2
    while len(vals) < 3:
        while i < len(data) and data[i:i + 1].isspace():
            i += 1
        if data[i:i + 1] == b"#":
            while i < len(data) and data[i] != 0x0A:
                i += 1
            continue
        j = i
        while j < len(data) and data[j:j + 1].isdigit():
            j += 1
        if j == i:
            raise ValueError("bad PPM header")
        vals.append(int(data[i:j]))
        i = j
    if vals[2] != 255:
        raise ValueError("maxval must be 255")
    i += 1                                  # exactly one whitespace byte
    w, h = vals[0], vals[1]
    need = w * h * 3
    body = data[i:i + need]
    if len(body) != need:
        raise ValueError("short PPM body")
    return w, h, bytearray(body)


def ppm_write(path, w, h, rgb):
    with open(path, "wb") as fp:
        fp.write(b"P6\n%d %d\n255\n" % (w, h))
        fp.write(bytes(rgb))


def test_image(w, h, frame_no, kind=0, cell=CELL_DEFAULT):
    """Band + four asymmetric corner marks + a deterministic gradient."""
    rgb = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            p = (y * w + x) * 3
            rgb[p] = (x * 251) % 256
            rgb[p + 1] = (y * 241) % 256
            rgb[p + 2] = ((x + y) * 7) % 256
    # corner marks: top-left 1 square, top-right 2, bottom-left 3, bottom-right 4
    marks = [(0, cell, 1), (w - 4 * cell, cell, 2),
             (0, h - 2 * cell, 3), (w - 4 * cell, h - 2 * cell, 4)]
    for mx, my, n in marks:
        for k in range(n):
            for y in range(my, min(my + cell, h)):
                for x in range(mx + k * cell, min(mx + (k + 1) * cell, w)):
                    p = (y * w + x) * 3
                    rgb[p] = rgb[p + 1] = rgb[p + 2] = 0xFF
    draw_band(rgb, w, h, frame_no, kind, 0, cell, False)
    return rgb


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("encode", "decode", "draw", "new"):
        p = sub.add_parser(name)
        p.add_argument("args", nargs="*")
        p.add_argument("--kind", default="in", choices=sorted(KINDS))
        p.add_argument("--flags", type=int, default=0)
        p.add_argument("--cell", type=int, default=CELL_DEFAULT)
        p.add_argument("--origin", default="tl", choices=("tl", "bl"))
    a = ap.parse_args(argv)
    kind = KINDS[a.kind]

    if a.cmd == "encode":
        print(encode(int(a.args[0], 0), kind, a.flags).hex())
    elif a.cmd == "decode":
        w, h, rgb = ppm_read(a.args[0])
        try:
            no, k, fl = read_band(rgb, w, h, a.cell, a.origin == "bl")
        except ValueError as e:
            print("no marker: %s" % e, file=sys.stderr)
            return 1
        print("frame_no=%d kind=%s flags=%d" % (no, KIND_NAMES.get(k, k), fl))
    elif a.cmd == "draw":
        w, h, rgb = ppm_read(a.args[0])
        draw_band(rgb, w, h, int(a.args[2], 0), kind, a.flags, a.cell,
                  a.origin == "bl")
        ppm_write(a.args[1], w, h, rgb)
    elif a.cmd == "new":
        w, h = int(a.args[1]), int(a.args[2])
        ppm_write(a.args[0], w, h,
                  test_image(w, h, int(a.args[3], 0), kind, a.cell))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
