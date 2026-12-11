#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""mk-part-info.py - synthetic Vivian boot image set (stage B7).

Builds PART_INFO containers that are valid per docs/b7-boot-spec.md 2.3 / 2.4 / 5.6 with
deterministic dummy payloads, so that no test ever needs a vendor image:

  OUT/fw/vivian/<name>_<slot>.img   12 containers (6 images x slots a, b), the firmware file
                                    names psl_vivian_boot asks for
  OUT/c_misc.img, c_misc-zero.img   c_misc with primary + backup record and a dynamic command
                                    line at 0x1000; an all-zero variant
  OUT/corrupt/<variant>.img         negative / edge samples derived from uboot_a (see VARIANTS)
  OUT/manifest.json                 per image: slot, id, name, file, data_size, crc32, md5,
                                    version, header crc; the command line; per corrupt variant
                                    the expected parser verdict; the vivian-ep boot-manifest
                                    property value per slot
  OUT/boot-manifest-<slot>.txt      the same property value alone (one line)

Payload bytes: SHA-256 counter stream keyed by (seed, image id, slot), so every image of every
slot differs and the output is identical on every host. If a header CRC came out as 0 (the
loader treats 0 as a failure) the payload key is bumped until it does not.

  mk-part-info.py --out DIR [--seed N] [--size ID[SLOT]=BYTES ...] [--cmdline TEXT]
                  [--part-size BYTES] [--check]

  --size       payload size override, e.g. --size 4=1048577 (both slots) or --size 5b=0
  --part-size  pad every container to this size (default: next 4 KiB boundary)
  --check      re-read everything written and verify it with an independent decoder
Default sizes (bytes): slot a 1, 4095, 4096, 4097, 300001, 65537; slot b 2, 4097, 8192, 0, 4096, 1.
"""
import argparse
import hashlib
import json
import os
import struct
import sys
import zlib

NAMES = ["sbl", "spl", "c_ddr", "uboot", "kernel", "scp_fw"]
SLOTS = ["a", "b"]
DEFAULT_SIZES = {"a": [1, 4095, 4096, 4097, 300001, 65537], "b": [2, 4097, 8192, 0, 4096, 1]}
BLOCK = 0x1000
HDR_V2, HDR_V1 = 0xD0, 0x30
CMISC_MAGIC = 0x5AA5A55A
CMISC_COPY = 0x128
CMDLINE_OFF = 0x1000
DEFAULT_CMDLINE = "psl.synthetic=1 console=ttyS0,115200 b7.cmdline=dynamic"

# corrupt / edge variants: name -> (what, expected parser verdict)
VARIANTS = {
    "hdr-crc-bit": ("one bit of the stored header CRC flipped", "E_CRC"),
    "hdr-crc-zero": ("stored header CRC = 0", "E_CRC"),
    "hdr-body-bit": ("one bit inside the header flipped, CRC not updated", "E_CRC"),
    "hdr-size-40": ("hdr_size = 0x40", "E_HDR_SIZE"),
    "hdr-version-3": ("hdr_version = 3 (CRC valid)", "E_VERSION"),
    "magic-changed": ("magic overwritten, CRC valid: accepted, flag MAGIC", "OK"),
    "payload-bit": ("one payload bit flipped, header untouched: accepted (payload is not checked)", "OK"),
    "size-beyond-file": ("data_size larger than the file (CRC valid): refused by the hardening", "E_RANGE"),
    "start-blk-overflow": ("blk_size * data_start_blk overflows 64 bits (CRC valid)", "E_OVERFLOW"),
    "size-high-bits": ("data_size has bit 32 set (CRC valid): low 32 bits used, flag SIZE_HIGH", "OK"),
    "v1-valid": ("old layout, header size 0x30, CRC at 0x30", "OK"),
    "v1-crc-bit": ("old layout with a wrong CRC", "E_CRC"),
    "truncated-header": ("file cut inside the header", "E_SHORT"),
    "data-in-header": ("blk_size = 0x100: payload starts inside the header block, flag DATA_IN_HDR", "OK"),
    "no-trailer": ("valid container without the VERSION_INFO trailer", "OK"),
    "trailer-crc-bit": ("VERSION_INFO CRC wrong: accepted, version empty", "OK"),
}


def stream(seed, image, slot, bump, n):
    out = bytearray()
    ctr = 0
    key = f"psl-b7:{seed}:{image}:{slot}:{bump}:".encode()
    while len(out) < n:
        out += hashlib.sha256(key + str(ctr).encode()).digest()
        ctr += 1
    return bytes(out[:n])


def header_v2(n, payload_crc, blk=BLOCK, start=1, version=2, magic=b"PART_INFO"):
    h = bytearray(BLOCK)
    h[0:len(magic)] = magic
    struct.pack_into("<QQQQQ", h, 0x10, HDR_V2, blk, start, n, version)
    struct.pack_into("<I", h, 0xC8, payload_crc)
    struct.pack_into("<Q", h, HDR_V2, zlib.crc32(bytes(h[:HDR_V2])))
    return h


def header_v1(n, blk=BLOCK, start=1):
    h = bytearray(BLOCK)
    h[0:9] = b"PART_INFO"
    struct.pack_into("<QQQQ", h, 0x10, HDR_V1, blk, start, n)
    struct.pack_into("<Q", h, HDR_V1, zlib.crc32(bytes(h[:HDR_V1])))
    return h


def trailer(payload, version):
    v = version.encode()
    t = bytearray(0x30)
    t[0:12] = b"VERSION_INFO"
    t[0x10:0x20] = hashlib.md5(payload).digest()
    struct.pack_into("<Q", t, 0x20, len(v))
    struct.pack_into("<I", t, 0x28, zlib.crc32(bytes(t[:0x28])))
    return bytes(t) + v


def pad(b, part_size):
    n = (len(b) + BLOCK - 1) // BLOCK * BLOCK
    if part_size:
        if part_size < n:
            sys.exit(f"--part-size {part_size:#x} is smaller than a container ({n:#x})")
        n = part_size
    return bytes(b) + b"\0" * (n - len(b))


def container(seed, image, slot, n, part_size):
    bump = 0
    while True:
        payload = stream(seed, image, slot, bump, n)
        h = header_v2(n, zlib.crc32(payload))
        if struct.unpack_from("<Q", h, HDR_V2)[0] != 0:
            break
        bump += 1
    version = f"synthetic-{image}-{slot}"
    blob = pad(bytes(h) + payload + trailer(payload, version), part_size)
    info = {
        "slot": slot, "id": image, "name": NAMES[image],
        "file": f"fw/vivian/{NAMES[image]}_{slot}.img",
        "data_size": n, "crc32": f"0x{zlib.crc32(payload):08x}",
        "md5": hashlib.md5(payload).hexdigest(), "version": version,
        "hdr_crc": f"0x{struct.unpack_from('<Q', h, HDR_V2)[0]:08x}",
        "file_size": len(blob), "seed_bump": bump,
    }
    return blob, payload, info


def c_misc(cmdline, last_slot=0):
    text = cmdline.encode()
    rec = bytearray(CMISC_COPY)
    struct.pack_into("<I", rec, 0, CMISC_MAGIC)
    rec[0x14] = last_slot
    struct.pack_into("<II", rec, 0x118, CMDLINE_OFF, len(text))
    struct.pack_into("<Q", rec, 0x120, zlib.crc32(bytes(rec[:0x120])))
    img = bytearray(CMDLINE_OFF + BLOCK)
    img[0:CMISC_COPY] = rec
    img[CMISC_COPY:2 * CMISC_COPY] = rec
    img[CMDLINE_OFF:CMDLINE_OFF + len(text)] = text
    return bytes(img)


def variants(base, payload):
    """Corrupt / edge samples from a valid container (uboot_a) and its payload."""
    n = len(payload)
    out = {}

    def refresh(h, size=HDR_V2):
        struct.pack_into("<Q", h, size, zlib.crc32(bytes(h[:size])))
        return h

    def with_header(h, body=None):
        return bytes(h) + (base[BLOCK:] if body is None else body)

    b = bytearray(base); b[HDR_V2] ^= 0x01; out["hdr-crc-bit"] = bytes(b)
    b = bytearray(base); b[HDR_V2:HDR_V2 + 8] = bytes(8); out["hdr-crc-zero"] = bytes(b)
    b = bytearray(base); b[0x40] ^= 0x80; out["hdr-body-bit"] = bytes(b)
    h = bytearray(base[:BLOCK]); struct.pack_into("<Q", h, 0x10, 0x40)
    struct.pack_into("<Q", h, 0x40, zlib.crc32(bytes(h[:0x40]))); out["hdr-size-40"] = with_header(h)
    out["hdr-version-3"] = with_header(header_v2(n, zlib.crc32(payload), version=3))
    out["magic-changed"] = with_header(header_v2(n, zlib.crc32(payload), magic=b"NOT_PART!"))
    b = bytearray(base); b[BLOCK + n // 2] ^= 0x10; out["payload-bit"] = bytes(b)
    out["size-beyond-file"] = with_header(header_v2(len(base), zlib.crc32(payload)))
    out["start-blk-overflow"] = with_header(header_v2(n, zlib.crc32(payload), blk=1 << 40, start=1 << 40))
    h = bytearray(base[:BLOCK]); struct.pack_into("<Q", h, 0x28, n | (1 << 32))
    out["size-high-bits"] = with_header(refresh(h))
    out["v1-valid"] = with_header(header_v1(n))
    b = bytearray(out["v1-valid"]); b[HDR_V1 + 1] ^= 0x04; out["v1-crc-bit"] = bytes(b)
    out["truncated-header"] = bytes(base[:0x80])
    out["data-in-header"] = with_header(header_v2(n, zlib.crc32(payload), blk=0x100, start=1))
    out["no-trailer"] = pad(bytes(base[:BLOCK]) + payload, 0)
    b = bytearray(base); b[BLOCK + n + 0x28] ^= 0x01; out["trailer-crc-bit"] = bytes(b)
    assert set(out) == set(VARIANTS)
    return out


def decode(blob):
    """Independent decoder used by --check (not shared with the C parser)."""
    hs = struct.unpack_from("<Q", blob, 0x10)[0]
    assert hs in (HDR_V2, HDR_V1), "hdr_size"
    blk, start, n = struct.unpack_from("<QQQ", blob, 0x18)
    if hs == HDR_V2:
        assert struct.unpack_from("<Q", blob, 0x30)[0] == 2, "version"
    crc = struct.unpack_from("<Q", blob, hs)[0]
    assert crc and crc == zlib.crc32(blob[:hs]), "header crc"
    off = blk * start
    payload = blob[off:off + (n & 0xFFFFFFFF)]
    assert len(payload) == n & 0xFFFFFFFF, "payload range"
    return payload


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--size", action="append", default=[], metavar="ID[SLOT]=BYTES")
    ap.add_argument("--cmdline", default=DEFAULT_CMDLINE)
    ap.add_argument("--part-size", type=lambda s: int(s, 0), default=0)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()

    sizes = {s: list(DEFAULT_SIZES[s]) for s in SLOTS}
    for spec in a.size:
        k, _, v = spec.partition("=")
        slots = SLOTS
        if k and k[-1] in SLOTS:
            slots, k = [k[-1]], k[:-1]
        if not k.isdigit() or int(k) >= len(NAMES) or not v:
            sys.exit(f"bad --size {spec}")
        for s in slots:
            sizes[s][int(k)] = int(v, 0)
    if len(a.cmdline.encode()) > 0x7FFF7 or "\0" in a.cmdline:
        sys.exit("--cmdline too long or contains NUL")

    os.makedirs(os.path.join(a.out, "fw", "vivian"), exist_ok=True)
    os.makedirs(os.path.join(a.out, "corrupt"), exist_ok=True)
    man = {"generator": "mk-part-info.py", "seed": a.seed, "cmdline": a.cmdline,
           "cmdline_crc32": f"0x{zlib.crc32(a.cmdline.encode()):08x}",
           "images": [], "boot_manifest": {}, "corrupt": []}
    base = None
    for s in SLOTS:
        for i in range(len(NAMES)):
            blob, payload, info = container(a.seed, i, s, sizes[s][i], a.part_size)
            with open(os.path.join(a.out, info["file"]), "wb") as f:
                f.write(blob)
            man["images"].append(info)
            if s == "a" and i == 3:
                base = (blob, payload)
        man["boot_manifest"][s] = ",".join(
            f"{m['id']}:{m['data_size']}:{m['crc32']}" for m in man["images"] if m["slot"] == s)
        with open(os.path.join(a.out, f"boot-manifest-{s}.txt"), "w") as f:
            f.write(man["boot_manifest"][s] + "\n")
    cm = c_misc(a.cmdline)
    with open(os.path.join(a.out, "c_misc.img"), "wb") as f:
        f.write(cm)
    with open(os.path.join(a.out, "c_misc-zero.img"), "wb") as f:
        f.write(bytes(len(cm)))
    man["c_misc"] = {"file": "c_misc.img", "zero_file": "c_misc-zero.img",
                     "cmdline_off": CMDLINE_OFF, "cmdline_len": len(a.cmdline.encode()), "last_slot": 0}
    for name, blob in sorted(variants(*base).items()):
        with open(os.path.join(a.out, "corrupt", name + ".img"), "wb") as f:
            f.write(blob)
        man["corrupt"].append({"name": name, "file": f"corrupt/{name}.img", "what": VARIANTS[name][0],
                               "expect": VARIANTS[name][1], "sha256": hashlib.sha256(blob).hexdigest()})
    with open(os.path.join(a.out, "manifest.json"), "w") as f:
        json.dump(man, f, indent=1, sort_keys=True)
        f.write("\n")

    if a.check:
        for m in man["images"]:
            blob = open(os.path.join(a.out, m["file"]), "rb").read()
            p = decode(blob)
            assert len(p) == m["data_size"] and f"0x{zlib.crc32(p):08x}" == m["crc32"], m["file"]
            t = blob[BLOCK + len(p):]
            assert t[:12] == b"VERSION_INFO" and t[0x10:0x20] == hashlib.md5(p).digest(), m["file"]
            assert struct.unpack_from("<I", t, 0x28)[0] == zlib.crc32(t[:0x28]), m["file"]
        for c in man["corrupt"]:
            blob = open(os.path.join(a.out, c["file"]), "rb").read()
            try:
                decode(blob)
                ok = True
            except (AssertionError, struct.error):
                ok = False
            # the independent decoder has no hardening: it only tells contract accept / refuse
            want = c["expect"] == "OK" or c["name"] in ("size-beyond-file", "start-blk-overflow")
            if c["name"] in ("size-beyond-file", "start-blk-overflow"):
                continue
            assert ok == want, c["name"]
        print(f"mk-part-info: check ok ({len(man['images'])} images, {len(man['corrupt'])} variants)")
    total = sum(m["file_size"] for m in man["images"])
    print(f"mk-part-info: wrote {len(man['images'])} images ({total} bytes), c_misc, "
          f"{len(man['corrupt'])} corrupt variants, manifest.json to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
