#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""test-part-info.py - host tests of the shared container parser (stage B7).

  test-part-info.py TOOL GENERATOR WORKDIR

TOOL = psl-part-info built from drivers/psl_vivian_boot/psl_part_info.c (with sanitizers),
GENERATOR = userspace/boot-tools/mk-part-info.py. Generates the synthetic image set twice
(byte-identical), runs the tool over every image, every corrupt variant, c_misc and its
variants, sweeps the header length, and checks each result against manifest.json.
Prints one line per check ("ok" / "FAIL"), a summary line, exit status 1 on any failure.
"""
import hashlib
import json
import os
import struct
import subprocess
import sys
import zlib

TOOL, GEN, WORK = sys.argv[1:4]
nok = nfail = 0


def check(what, ok, detail=""):
    global nok, nfail
    if ok:
        nok += 1
    else:
        nfail += 1
    print(f"{'ok  ' if ok else 'FAIL'} {what}{'' if ok or not detail else ': ' + str(detail)}")
    return ok


def tool(*args):
    p = subprocess.run([TOOL, *args], capture_output=True, text=True)
    kv = dict(line.split("=", 1) for line in p.stdout.splitlines() if "=" in line)
    return p.returncode, kv, p.stderr


def tree_hash(d):
    h = hashlib.sha256()
    for root, dirs, files in os.walk(d):
        dirs.sort()
        for f in sorted(files):
            p = os.path.join(root, f)
            h.update(os.path.relpath(p, d).encode() + b"\0" + open(p, "rb").read())
    return h.hexdigest()


def main():
    sets = [os.path.join(WORK, n) for n in ("set1", "set2")]
    for s in sets:
        r = subprocess.run([sys.executable, GEN, "--out", s, "--check"], capture_output=True, text=True)
        check(f"generator --check ({os.path.basename(s)})", r.returncode == 0, r.stdout + r.stderr)
    check("two generator runs are byte-identical", tree_hash(sets[0]) == tree_hash(sets[1]))
    r = subprocess.run([sys.executable, GEN, "--out", os.path.join(WORK, "set3"), "--seed", "8"],
                       capture_output=True, text=True)
    check("another seed gives another set", r.returncode == 0
          and tree_hash(os.path.join(WORK, "set3")) != tree_hash(sets[0]))
    S = sets[0]
    man = json.load(open(os.path.join(S, "manifest.json")))

    crcs = set()
    for m in man["images"]:
        rc, kv, err = tool(os.path.join(S, m["file"]))
        crcs.add(m["crc32"])
        check(f"{m['name']}_{m['slot']}: accepted, size / crc / version / md5 as in the manifest",
              rc == 0 and kv.get("result") == "OK" and kv["data_size"] == str(m["data_size"])
              and kv["payload_crc"] == m["crc32"] and kv["payload_crc_stored"] == m["crc32"]
              and kv["version"] == m["version"] and kv["md5"] == m["md5"] and kv["flags"] == "-"
              and kv["hdr_crc"] == m["hdr_crc"] and kv["hdr_size"] == "0xd0" and kv["data_off"] == "0x1000",
              (rc, kv, err))
        check(f"{m['name']}_{m['slot']}: no sanitizer output", err == "", err)
    nonzero = [m for m in man["images"] if m["data_size"]]
    check("payloads differ per image and slot", len({m["crc32"] for m in nonzero}) == len(nonzero))
    check("the set has a zero-length payload and an odd-sized one",
          any(m["data_size"] == 0 for m in man["images"]) and any(m["data_size"] % 2 for m in man["images"]))

    base = next(m for m in man["images"] if m["name"] == "uboot" and m["slot"] == "a")
    for c in man["corrupt"]:
        rc, kv, err = tool(os.path.join(S, c["file"]))
        ok = kv.get("result") == c["expect"] and rc == (0 if c["expect"] == "OK" else 1) and err == ""
        n = c["name"]
        if ok and n == "magic-changed":
            ok = kv["flags"] == "MAGIC," and kv["payload_crc"] == base["crc32"]
        elif ok and n == "payload-bit":
            ok = kv["payload_crc"] != kv["payload_crc_stored"] and kv["payload_crc_stored"] == base["crc32"] \
                and kv["flags"] == "-"
        elif ok and n == "size-high-bits":
            ok = kv["flags"] == "SIZE_HIGH," and kv["data_size"] == str(base["data_size"]) \
                and kv["payload_crc"] == base["crc32"]
        elif ok and n == "v1-valid":
            ok = kv["hdr_size"] == "0x30" and kv["hdr_version"] == "1" and kv["payload_crc"] == base["crc32"] \
                and kv["payload_crc_stored"] == "0x00000000"
        elif ok and n == "data-in-header":
            ok = kv["flags"] == "DATA_IN_HDR," and kv["data_off"] == "0x100"
        elif ok and n in ("no-trailer", "trailer-crc-bit"):
            ok = kv["version"] == "" and kv["payload_crc"] == base["crc32"]
        check(f"corrupt/{n}: {c['expect']} ({c['what']})", ok, (rc, kv, err))

    f = os.path.join(S, base["file"])
    res = [tool("--head", str(n), f)[1].get("result") for n in range(0, 0xE1)]
    check("header length sweep 0..0xe0: E_SHORT below 0xd8, OK from 0xd8",
          all(r == "E_SHORT" for r in res[:0xD8]) and all(r == "OK" for r in res[0xD8:]),
          [i for i, r in enumerate(res) if r != ("E_SHORT" if i < 0xD8 else "OK")][:8])
    v1 = os.path.join(S, "corrupt", "v1-valid.img")
    res = [tool("--head", str(n), v1)[1].get("result") for n in range(0, 0x41)]
    check("old layout length sweep: E_SHORT below 0x38, OK from 0x38",
          all(r == "E_SHORT" for r in res[:0x38]) and all(r == "OK" for r in res[0x38:]))

    out = os.path.join(WORK, "payload.bin")
    rc, kv, err = tool("--extract", out, os.path.join(S, "fw/vivian/kernel_a.img"))
    k = next(m for m in man["images"] if m["name"] == "kernel" and m["slot"] == "a")
    data = open(out, "rb").read() if rc == 0 else b""
    check("--extract writes exactly the payload", len(data) == k["data_size"]
          and f"0x{zlib.crc32(data):08x}" == k["crc32"] and hashlib.md5(data).hexdigest() == k["md5"])

    rc, kv, err = tool("--c-misc", os.path.join(S, "c_misc.img"))
    check("c_misc: primary copy, command line as in the manifest",
          rc == 0 and kv.get("result") == "OK" and kv["copy"] == "0" and kv["cmdline"] == man["cmdline"]
          and kv["cmdline_len"] == str(len(man["cmdline"])), (rc, kv, err))
    rc, kv, err = tool("--c-misc", os.path.join(S, "c_misc-zero.img"))
    check("c_misc all zero: refused", rc == 1 and kv.get("result") == "E_CMISC" and err == "")
    cm = bytearray(open(os.path.join(S, "c_misc.img"), "rb").read())
    cm[0x20] ^= 1
    open(os.path.join(WORK, "cm-primary-bad.img"), "wb").write(cm)
    rc, kv, err = tool("--c-misc", os.path.join(WORK, "cm-primary-bad.img"))
    check("c_misc with a damaged primary copy: backup copy used", rc == 0 and kv.get("copy") == "1"
          and kv.get("cmdline") == man["cmdline"], (rc, kv))
    cm[0x128 + 0x20] ^= 1
    open(os.path.join(WORK, "cm-both-bad.img"), "wb").write(cm)
    check("c_misc with both copies damaged: refused",
          tool("--c-misc", os.path.join(WORK, "cm-both-bad.img"))[0] == 1)
    cm = bytearray(open(os.path.join(S, "c_misc.img"), "rb").read())
    struct.pack_into("<I", cm, 0, 0)
    open(os.path.join(WORK, "cm-magic.img"), "wb").write(cm)
    rc, kv, err = tool("--c-misc", os.path.join(WORK, "cm-magic.img"))
    check("c_misc primary without the magic: backup copy used", rc == 0 and kv.get("copy") == "1")
    open(os.path.join(WORK, "cm-short.img"), "wb").write(bytes(cm[:0x24F]))
    check("c_misc shorter than 0x250 bytes: refused",
          tool("--c-misc", os.path.join(WORK, "cm-short.img"))[0] == 1)

    bm = man["boot_manifest"]["a"].split(",")
    check("boot-manifest property value: 6 entries id:size:crc",
          len(bm) == 6 and bm[3] == f"3:{base['data_size']}:{base['crc32']}", bm)
    print(f"test-part-info: {nok} ok, {nfail} failed: {'PASS' if not nfail else 'FAIL'}")
    return 1 if nfail else 0


if __name__ == "__main__":
    sys.exit(main())
