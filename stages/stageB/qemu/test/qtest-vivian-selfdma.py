#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-selfdma - P3 fix A1 (audit-code): AP DMA into the endpoint's own BARs.

A guest that registers its rpmsg buffer area (and a vq0 rx descriptor) on the endpoint's
own BAR4 used to make vivian-ep DMA into its own resource table: the vq0 delivery's buffer
write landed on the status byte, reset the vdev in the middle of the delivery and
push_used() then computed used_idx % num with num == 0 (P3 audit PoC
out/audit-code/poc-selfdma.py). Fixed model behaviour checked here:
  - the delivery is refused with 'X pci dma-drop why=self-bar' (no write reaches BAR4),
  - no vdev-status change / vdev-reset, no vq-used record, QEMU alive,
  - the status byte still reads 7 and the vring num field 0x200,
  - a second, normal delivery into guest RAM after the refused one still works,
  - two runs give byte-identical transcripts.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-selfdma.py
"""
import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/fix/qtest"
RSC_OFF = 0x6500000
NUM, ALIGN = 0x200, 0x10
LAY = ql.VivianQTest.vring_layout(NUM, ALIGN)
VRING_DESC_F_WRITE = 2


def run(check, transcript, n):
    with ql.VivianQTest(transcript=transcript) as q:
        q.enumerate()
        q.assign_bars(high=True)
        q.enable(mem=True, bme=True)
        q.msi_enable(mme=5, mask=0xFFFFFFFF)
        q.iatu_program_reference()
        tbl = q.bar(4) + RSC_OFF

        def wr(off, size, val):
            q.write(size, tbl + off, val)

        def status(v):
            q.read(1, tbl + 0x170)
            wr(0x170, 1, v)

        status(0)
        status(1)
        status(3)
        ring = {}
        for i in (0, 1):
            ring[i] = q.alloc(0x4000, align=0x1000)
            wr(0x198 + 0x20 * i, 8, NUM | (ALIGN << 32))
            wr(0x180 + 0x20 * i, 8, ring[i])
        # rx descriptor 0 on BAR4 (the rpmsg header's reserved word would hit the status byte)
        evil = tbl + 0x168
        q.memwrite(ring[0] + LAY["desc"], struct.pack("<QIHH", evil, 0x400, VRING_DESC_F_WRITE, 0))
        q.memwrite(ring[0] + LAY["avail"] + 4, struct.pack("<H", 0))
        q.writew(ring[0] + LAY["avail"] + 2, 1)
        q.writew(ring[1] + LAY["avail"], 1)
        # rpmsg buffer area = the device's own BAR4 (resource table page)
        wr(0x1D8, 4, 0x80000)
        wr(0x1C0, 8, tbl + 0x100)
        status(7)
        q.clock_step(10 * ql.MS)
        q.hook("x-rpmsg-v2a 0x401 0x402 41424344")
        q.clock_step(10 * ql.MS)
        q.flush()
        check(f"run {n}: QEMU alive after the delivery attempt", q.proc.poll() is None)
        ev = q.events()
        # only what happened from the delivery attempt on (setup resets the vdev itself)
        hk = [e["seq"] for e in ev if e["stream"] == "hook" and "x-rpmsg-v2a" in e["raw"]]
        if hk:
            ev = [e for e in ev if e["seq"] >= hk[0]]
        drops = [e for e in ev if e["cls"] == "X" and e["event"] == "dma-drop"
                 and e["kv"].get("why") == "self-bar"]
        check(f"run {n}: delivery into the own BAR4 refused (X dma-drop why=self-bar)",
              len(drops) >= 1, str([e["raw"] for e in ev if e["cls"] == "X"]))
        resets = [e for e in ev if e["stream"] == "rsc" and e["event"] in ("vdev-reset",)]
        st = [e for e in ev if e["stream"] == "rsc" and e["event"] == "vdev-status"
              and e["kv"].get("to") == "0x0"]
        check(f"run {n}: no vdev reset caused by the delivery", not resets and not st,
              str([e["raw"] for e in resets + st]))
        used = [e for e in ev if e["stream"] == "vq0" and e["event"] == "vq-used"]
        check(f"run {n}: no vq-used record for the refused delivery", not used,
              str([e["raw"] for e in used]))
        check(f"run {n}: status byte still 7", q.read(1, tbl + 0x170) == 7)
        check(f"run {n}: vring num field still 0x200", q.read(4, tbl + 0x174) == NUM)
        # a normal delivery afterwards: rx descriptor 1 in guest RAM, bufs area moved to RAM
        bufs = q.alloc(0x80000, align=0x1000)
        good = bufs + 0x400
        q.memwrite(ring[0] + LAY["desc"] + 16, struct.pack("<QIHH", good, 0x400, VRING_DESC_F_WRITE, 0))
        q.memwrite(ring[0] + LAY["avail"] + 6, struct.pack("<H", 1))
        q.writew(ring[0] + LAY["avail"] + 2, 2)
        status(0)       # driver-style reset and re-setup with a sane buffer area
        status(1)
        status(3)
        for i in (0, 1):
            wr(0x198 + 0x20 * i, 8, NUM | (ALIGN << 32))
            wr(0x180 + 0x20 * i, 8, ring[i])
        q.memwrite(ring[0] + LAY["avail"] + 4, struct.pack("<HH", 1, 1))
        q.writew(ring[0] + LAY["avail"] + 2, 2)
        wr(0x1D8, 4, 0x80000)
        wr(0x1C0, 8, bufs)
        status(7)
        q.clock_step(10 * ql.MS)
        q.hook("x-rpmsg-v2a 0x401 0x402 45464748")
        q.clock_step(10 * ql.MS)
        q.flush()
        used = [e for e in q.events() if e["stream"] == "vq0" and e["event"] == "vq-used"]
        check(f"run {n}: a later delivery into guest RAM works (vq-used)", len(used) >= 1,
              str(len(used)))
        payload = q.memread(good + 16, 4)
        check(f"run {n}: payload landed in guest RAM", payload == bytes.fromhex("45464748"),
              payload.hex())
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()
    d = [run(check, f"{OUT}/qtest-selfdma-{n}.transcript", n) for n in (1, 2)]
    check("two identical runs give byte-identical transcripts", d[0] == d[1])
    return check.summary("qtest-vivian-selfdma")


if __name__ == "__main__":
    sys.exit(main())
