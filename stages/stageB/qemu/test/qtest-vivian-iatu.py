#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-iatu: kernel-free checks of the CORE address layers of vivian-ep.

Covers device-spec sections 2-4 (vivian-dw, vivian-vspace) and the CPUSS page of 15.1:
  * BAR0 register file: dbi / hdma store semantics and spaces, iATU register file
    (DW unroll layout, read back = written), the stock 32-region clear loop whose
    regions >= 24 land in the PCIe_MAILBOX block (p0-dep-copro_pcie.md 3.3);
  * the stock programming sequence of the 9 reference windows -> one iatu-commit
    per region with ref=ok, base/limit symbolised as barN+off, then iatu-ready,
    for 64-bit (topology 0, 0x80_0000_0000) and 32-bit BAR addresses;
  * BAR2/BAR4 accesses reach the right Vivian regions: RAM windows (distinct RAM,
    not logged), a window re-targeted onto the DFX RAM, PL320 blocks, CPUSS page,
    vmiss holes, iatu-miss (all-ones, write dropped), unaligned windows through the
    fallback MMIO (into RAM and into an I/O region), lowest region number wins,
    BAR re-assignment, bad / BAR-match / non-MEM windows.

Usage (host): QEMU_VOLUME=<vol> python3 qemu/test/qtest-vivian-iatu.py
"""

import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/a/qtest"   # P3 qtest owner ref-a (was out/p1-dm-core)
IB = ql.IATU_IB
EN, BARMATCH, INCR = 1 << 31, 1 << 30, 1 << 13


def ib_addr(q, n, reg):
    return q.bar(0) + ql.IATU_BASE + n * ql.IATU_STRIDE + IB + reg


def stock_clear_loop(q):
    """Step 1 of the stock pci_iatu_init: n = 0..31 read CTRL2, clear EN, write, read."""
    for n in range(32):
        a = q.bar(0) + ql.IATU_BASE + n * ql.IATU_STRIDE + IB + 0x04
        v = q.readl(a)
        q.writel(a, v & ~EN)
        q.readl(a)


def stock_program(q, n, bar_addr, target, size):
    """Step 2 of the stock pci_iatu_init for one region (write order of 3.3)."""
    base = bar_addr
    limit = base + size - 1
    q.writel(ib_addr(q, n, 0x08), base & 0xFFFFFFFF)
    q.writel(ib_addr(q, n, 0x0C), base >> 32)
    q.writel(ib_addr(q, n, 0x14), target & 0xFFFFFFFF)
    q.writel(ib_addr(q, n, 0x18), target >> 32)
    q.writel(ib_addr(q, n, 0x00), q.readl(ib_addr(q, n, 0x00)) | INCR)
    q.writel(ib_addr(q, n, 0x10), limit & 0xFFFFFFFF)
    q.writel(ib_addr(q, n, 0x20), limit >> 32)
    q.writel(ib_addr(q, n, 0x04), q.readl(ib_addr(q, n, 0x04)) & ~BARMATCH)
    q.writel(ib_addr(q, n, 0x04), q.readl(ib_addr(q, n, 0x04)) | EN)
    q.readl(ib_addr(q, n, 0x04))


def stock_iatu(q):
    stock_clear_loop(q)
    for i, (bar, off, target, size) in enumerate(ql.IATU_REF):
        stock_program(q, i, q.bar(bar) + off, target, size)


def disable(q, n):
    q.writel(ib_addr(q, n, 0x04), q.readl(ib_addr(q, n, 0x04)) & ~EN)


def setup(q, high):
    q.enumerate()
    q.assign_bars(high=high)
    q.enable(mem=True, bme=True)
    q.msi_enable(mme=5, mask=0xFFFFFFFF)


def commits(q):
    return q.events(cls="S", stream="iatu", event="iatu-commit")


def sym_base(bar, off):
    return f"bar{bar}" + (f"+{off:#x}" if off else "")


def run_reference(check, transcript, high):
    tag = "high" if high else "low"
    print(f"== stock iATU sequence, {tag} BARs ({transcript})")
    with ql.VivianQTest(transcript=transcript) as q:
        setup(q, high)
        bars = q.bars
        stock_iatu(q)
        q.flush()
        c = commits(q)
        check(f"[{tag}] exactly 9 commits (clear loop on inactive regions commits nothing)",
              len(c) == 9, str([e["raw"] for e in c]))
        ok = True
        for i, (bar, off, target, size) in enumerate(ql.IATU_REF):
            e = c[i] if i < len(c) else {"kv": {}}
            want = {"r": str(i), "en": "1", "base": sym_base(bar, off),
                    "limit": f"bar{bar}+{off + size - 1:#x}", "target": f"V:{target:#x}",
                    "size": f"{size:#x}", "ref": "ok"}
            if e["kv"] != want:
                ok = False
                print(f"     region {i}: got {e['kv']} want {want}")
        check(f"[{tag}] commits r=0..8 en=1 base/limit=barN+off target size ref=ok", ok)
        rdy = q.events(cls="S", stream="iatu", event="iatu-ready")
        check(f"[{tag}] one 'S iatu iatu-ready n=9', right after the r=8 commit",
              len(rdy) == 1 and rdy[0]["kv"] == {"n": "9"} and c and
              rdy[0]["seq"] == c[-1]["seq"] + 1, str([e["raw"] for e in rdy]))
        check(f"[{tag}] no X lines from the stock sequence",
              not q.events(cls="X", stream="iatu"), str(q.events(cls="X", stream="iatu")))
        # register file read back
        regs_ok = all(q.readl(ib_addr(q, i, 0x04)) == EN and
                      q.readl(ib_addr(q, i, 0x00)) == INCR for i in range(9))
        check(f"[{tag}] CTRL1/CTRL2 read back 0x2000 / 0x80000000", regs_ok)
        b4 = bars[4]
        check(f"[{tag}] UPPER_BASE/UPPER_LIMIT hold the 64-bit high word",
              q.readl(ib_addr(q, 8, 0x0C)) == b4 >> 32 and
              q.readl(ib_addr(q, 8, 0x20)) == (b4 + 0x7FFFFFF) >> 32)
        # clear loop n >= 24 hits the mailbox block, n < 24 the iATU space
        acc = q.events(cls="A")
        mb = [a for a in acc if a["space"] == "mbx"]
        check(f"[{tag}] clear loop n=24..31 lands in the PCIe_MAILBOX block (3 accesses each)",
              len(mb) == 24 and {a["off"] for a in mb} ==
              {0x104 + 0x200 * k for k in range(4)} | {0x904 + 0x200 * k for k in range(4)}
              and mb[0]["stream"] == "ipc.d4c4" and mb[0]["kv"].get("sym") == "c4.DSET",
              str([(a["stream"], hex(a["off"]), a["kv"]) for a in mb[:4]]))
        ia = [a for a in acc if a["space"] == "iatu"]
        check(f"[{tag}] iATU accesses symbolised ib<n>.<REG>",
              any(a["kv"].get("sym") == "ib8.UPPER_LIMIT" for a in ia) and
              any(a["kv"].get("sym") == "ib0.CTRL2" for a in ia))
        return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def run_regions(check, transcript):
    print(f"== BAR2/BAR4 -> Vivian regions ({transcript})")
    with ql.VivianQTest(transcript=transcript) as q:
        setup(q, high=True)
        b0, b2, b4 = q.bar(0), q.bar(2), q.bar(4)

        print("-- BAR0 store spaces")
        q.writel(b0 + 0x710, 0xA5A5A5A5)               # PORT_LOGIC
        q.writew(b0 + 0x712, 0x1234)                   # byte-merged
        q.writel(b0 + 0x4010, 0xCAFE0001)              # HDMA
        q.writeq(b0 + 0x9000, 0x1122334455667788)      # dbi above the mailbox
        q.writel(b0 + 0x5000 + 3 * 0x200 + 0x08, 0xDEAD0000)   # outbound block (store)
        check("PORT_LOGIC 32-bit store with byte merge",
              q.readl(b0 + 0x710) == 0x1234A5A5, hex(q.readl(b0 + 0x710)))
        check("HDMA store", q.readl(b0 + 0x4010) == 0xCAFE0001)
        check("dbi 0x9000 8-byte store", q.readq(b0 + 0x9000) == 0x1122334455667788)
        check("outbound block store, no commit",
              q.readl(b0 + 0x5000 + 3 * 0x200 + 0x08) == 0xDEAD0000 and not commits(q))
        q.flush()
        spaces = {(a["stream"], a["space"], a["off"]) for a in q.events(cls="A", event="W")}
        check("spaces: dbi+0x710 (BAR0 offset), hdma+0x10, dbi+0x9000, iatu+0x608 sym=ob3.LOWER_BASE",
              {("dbi", "dbi", 0x710), ("hdma", "hdma", 0x10), ("dbi", "dbi", 0x9000),
               ("iatu", "iatu", 0x608)} <= spaces and
              any(a["kv"].get("sym") == "ob3.LOWER_BASE" for a in q.events(cls="A")),
              str(sorted(spaces)))

        print("-- iatu-miss before any window")
        v = q.readl(b2 + 0x24)
        q.writel(b2 + 0x24, 0x77)
        q.readl(b4 + 0x10)
        q.flush()
        check("BAR2 read without window -> all-ones", v == 0xFFFFFFFF, hex(v))
        miss = q.events(cls="X", stream="iatu", event="iatu-miss")
        check("X iatu-miss once per page (bar=2 off=0x24 R; bar=4 off=0x10 R)",
              [m["kv"] for m in miss] == [{"bar": "2", "off": "0x24", "dir": "R"},
                                          {"bar": "4", "off": "0x10", "dir": "R"}],
              str([m["raw"] for m in miss]))
        check("miss accesses logged as 'A iatu R|W bar2+0x24'",
              [a["event"] for a in q.events(cls="A", stream="iatu") if a["space"] == "bar2"]
              == ["R", "W"])

        stock_iatu(q)
        print("-- RAM windows (spec 4): distinct regions, not trapped")
        q.flush()
        n_a = len(q.events(cls="A"))
        q.writel(b4 + 0x100, 0x11111111)               # DSP_LOG  V:0x2_01c0_0100
        q.writel(b4 + 0x200100, 0x22222222)            # SENSOR_HUB_SRAM
        q.writel(b4 + 0x220100, 0x33333333)            # SENSOR_HUB_DDR
        q.writel(b4 + 0x6000100, 0x44444444)           # DFX (window 8)
        q.writeq(b4 + 0x6502000, 0x5555555566666666)   # A55 virtio shm (window 8)
        q.writel(b4 + 0x7C02000, 0x77777777)           # LiteQueue buffers (window 8)
        vals = [q.readl(b4 + 0x100), q.readl(b4 + 0x200100), q.readl(b4 + 0x220100),
                q.readl(b4 + 0x6000100), q.readq(b4 + 0x6502000), q.readl(b4 + 0x7C02000)]
        check("RAM windows keep distinct contents",
              vals == [0x11111111, 0x22222222, 0x33333333, 0x44444444, 0x5555555566666666,
                       0x77777777], str([hex(x) for x in vals]))
        q.flush()
        check("RAM accesses are not logged", len(q.events(cls="A")) == n_a,
              str(q.events(cls="A")[n_a:]))

        print("-- re-targeted window: translation honours the target")
        disable(q, 4)
        stock_program(q, 4, b4, 0x212000000, 0x1000)   # BAR4+0 -> DFX
        c = commits(q)[-1]
        check("re-target commit r=4 target=V:0x212000000 size=0x1000 ref=mismatch",
              c["kv"].get("target") == "V:0x212000000" and c["kv"].get("ref") == "mismatch"
              and c["kv"].get("size") == "0x1000", c["raw"])
        check("BAR4+0x100 now reads the DFX word written through window 8",
              q.readl(b4 + 0x100) == 0x44444444, hex(q.readl(b4 + 0x100)))
        disable(q, 4)
        stock_program(q, 4, b4, 0x201C00000, 0x200000)
        check("restored window 4: ref=ok and DSP_LOG content survived (Vivian RAM kept)",
              commits(q)[-1]["kv"].get("ref") == "ok" and q.readl(b4 + 0x100) == 0x11111111)
        rdy = q.events(cls="S", stream="iatu", event="iatu-ready")
        check("iatu-ready again after the reference set was restored (2 in total)",
              len(rdy) == 2, str([e["raw"] for e in rdy]))

        print("-- PL320 blocks and CPUSS through the windows")
        q.writel(b2 + 0x1000 + 0x40 + 0x24, 0xABCD0001)      # (2,1).DR0
        check("PL320 A55 DR0 read back", q.readl(b2 + 0x1000 + 0x64) == 0xABCD0001)
        q.writel(b2 + 0x3000 + 0x80 + 0x00, 0x5)             # (5,2).SOURCE store
        q.flush()
        acc = [(a["stream"], a["space"], a["off"], a["kv"].get("sym"))
               for a in q.events(cls="A", event="W")]
        check("A ipc.d2c1 W plc.a55+0x64 sym=c1.DR0; A ipc.d5c2 W plc.sh1+0x80 sym=c2.SOURCE",
              ("ipc.d2c1", "plc.a55", 0x64, "c1.DR0") in acc and
              ("ipc.d5c2", "plc.sh1", 0x80, "c2.SOURCE") in acc, str(acc[-4:]))
        q.writel(b4 + 0x420240, 0xAABB)
        check("CPUSS +0x240 store (resume handshake)", q.readl(b4 + 0x420240) == 0xAABB)
        q.writel(b4 + 0x420238, 1)
        before = q.readl(b4 + 0x420238)
        q.clock_step(19 * ql.MS)
        mid = q.readl(b4 + 0x420238)
        q.clock_step(2 * ql.MS)
        after = q.readl(b4 + 0x420238)
        q.writel(b4 + 0x420238, 0xFFFFFFFF)
        done = q.readl(b4 + 0x420238)
        check("CPUSS +0x238: 1 -> reads 1 until pm-ack-delay (20 ms), then 3; 0xffffffff -> 0",
              (before, mid, after, done) == (1, 1, 3, 0), str((before, mid, after, done)))
        pm = [e["kv"] for e in q.events(cls="S", stream="pm", event="pm")]
        check("pm events: cpuss-240 val, cpuss-238 val=0x1, ack=0x3, suspend-ack-done",
              pm == [{"op": "cpuss-240", "val": "0xaabb"}, {"op": "cpuss-238", "val": "0x1"},
                     {"op": "cpuss-238", "ack": "0x3"}, {"op": "suspend-ack-done"}], str(pm))
        cp = [a for a in q.events(cls="A", stream="pm") if a["off"] == 0x238 and a["event"] == "R"]
        check("CPUSS accesses: space cpuss, sym=SUSPEND", cp and cp[0]["space"] == "cpuss"
              and cp[0]["kv"].get("sym") == "SUSPEND")

        print("-- vmiss holes, hdma_transfer RAM (stage B6)")
        v = q.readl(b4 + 0x421000)                     # V:0x2_0c42_1000: hole
        q.readl(b4 + 0x421008)
        q.writel(b4 + 0x422000, 0x99)                  # V:0x2_0c42_2000: hole
        vm = q.events(cls="X", event="vmiss")
        check("hole reads 0", v == 0)
        check("X iatu vmiss once per 4 KiB page",
              [e["kv"] for e in vm] == [{"va": "0x20c421000", "dir": "R", "size": "4"},
                                        {"va": "0x20c422000", "dir": "W", "size": "4"}],
              str([e["raw"] for e in vm]))
        # V:0x2_10b0_0000 (BAR4+0x4b00000 through reference window 8) is the hdma_transfer
        # RAM of stage B6 (docs/b6-model.md 1): plain RAM, no vmiss, not logged
        q.writeq(b4 + 0x4b00000, 0x0123456789ABCDEF)
        q.writel(b4 + 0x4b00000 + 0x14FFFFC, 0x5A5A5A5A)        # last word of the region
        q.flush()
        check("hdma_transfer is RAM: reads back, no vmiss, no A line",
              q.readq(b4 + 0x4b00000) == 0x0123456789ABCDEF
              and q.readl(b4 + 0x4b00000 + 0x14FFFFC) == 0x5A5A5A5A
              and len(q.events(cls="X", event="vmiss")) == len(vm)
              and not [a for a in q.events(cls="A") if a["off"] in (0x4B00000, 0x5FFFFFC)],
              str([e["raw"] for e in q.events(cls="X", event="vmiss")]))
        q.writeq(b4 + 0x4b00000, 0)
        q.writel(b4 + 0x4b00000 + 0x14FFFFC, 0)

        print("-- fallback MMIO: unaligned windows, priority")
        disable(q, 7)                                   # CPUSS window off
        stock_program(q, 15, b4 + 0x420100, 0x40208200, 0x100)   # unaligned -> fallback
        c = commits(q)[-1]
        check("unaligned extra window commit r=15 ref=extra", c["kv"].get("r") == "15" and
              c["kv"].get("ref") == "extra", c["raw"])
        q.writel(b4 + 0x420138, 0x0)                   # -> V:0x40208238 through fallback
        q.writel(b4 + 0x420140, 0x1234)                # -> V:0x40208240
        q.flush()
        cp = [(a["event"], a["off"]) for a in q.events(cls="A", stream="pm")]
        check("fallback reaches the CPUSS I/O region (no re-entrancy block)",
              cp[-2:] == [("W", 0x238), ("W", 0x240)] and q.readl(b4 + 0x420140) == 0x1234,
              str(cp[-3:]))
        r = q.readl(b4 + 0x420000)
        check("outside the narrowed window -> iatu-miss all-ones", r == 0xFFFFFFFF and
              q.events(cls="X", event="iatu-miss")[-1]["kv"] ==
              {"bar": "4", "off": "0x420000", "dir": "R"})
        stock_program(q, 16, b4 + 0x420010, 0x201C00100, 0x20)   # unaligned into DSP_LOG
        check("fallback into RAM: BAR4+0x420010 reads DSP_LOG+0x100",
              q.readl(b4 + 0x420010) == 0x11111111, hex(q.readl(b4 + 0x420010)))
        # region 9 overlaps region 2 (lower number wins)
        stock_program(q, 9, b2 + 0x2000, 0x40613000, 0x1000)
        q.writel(b2 + 0x2000 + 0x40 + 0x28, 0x42)      # (3,1).DR1 through region 2
        q.flush()
        last = q.events(cls="A", event="W")[-1]
        check("overlap: region 2 (SH0) wins over region 9 (A55)",
              last["stream"] == "ipc.d3c1" and last["space"] == "plc.sh0", last["raw"])
        check("r=9 commit ref=extra", commits(q)[-1]["kv"].get("ref") == "extra")
        disable(q, 2)
        q.writel(b2 + 0x2000 + 0x40 + 0x28, 0x43)
        q.flush()
        last = q.events(cls="A", event="W")[-1]
        check("region 2 off: region 9 maps BAR2+0x2000 onto A55 PLC",
              last["stream"] == "ipc.d2c1" and last["space"] == "plc.a55", last["raw"])

        print("-- bad / unsupported windows")
        stock_program(q, 20, b4 + 0x1000, 0, 0x1000)
        q.writel(ib_addr(q, 20, 0x10), 0)              # limit < base while enabled
        q.writel(ib_addr(q, 20, 0x20), 0)
        q.writel(ib_addr(q, 21, 0x04), EN | BARMATCH)
        q.writel(ib_addr(q, 22, 0x00), 0x2)            # TYPE = 2
        q.writel(ib_addr(q, 22, 0x04), EN)
        xs = [e["event"] for e in q.events(cls="X", stream="iatu")]
        check("X iatu-bad / iatu-barmatch / iatu-type", {"iatu-bad", "iatu-barmatch",
                                                         "iatu-type"} <= set(xs), str(xs))
        cc = [e for e in commits(q) if e["kv"].get("r") in ("20", "21", "22")]
        check("r=20 en=1 then en=0 when it became bad; r=21/22 never active",
              [e["kv"].get("en") for e in cc] == ["1", "0"], str([e["raw"] for e in cc]))

        print("-- BAR re-assignment: windows keep bus addresses")
        n_rdy = len(q.events(event="iatu-ready"))
        q.cfg_write(0x20, 4, (b4 + 0x10000000) & 0xFFFFFFFF)     # move BAR4 by 256 MiB
        q.cfg_write(0x24, 4, (b4 + 0x10000000) >> 32)
        r = q.readl(b4 + 0x10000000 + 0x100)
        check("moved BAR4: old windows no longer match -> all-ones + iatu-miss",
              r == 0xFFFFFFFF and q.events(cls="X", event="iatu-miss")[-1]["kv"]["bar"] == "4")
        q.cfg_write(0x20, 4, b4 & 0xFFFFFFFF)
        q.cfg_write(0x24, 4, b4 >> 32)
        check("BAR4 moved back: windows match again", q.readl(b4 + 0x200100) == 0x22222222)
        check("no iatu-ready while region 2/4.. are not the reference set",
              len(q.events(event="iatu-ready")) == n_rdy)
        return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()
    d = []
    for n in (1, 2):
        print(f"######## run {n}")
        d.append((run_reference(check, f"{OUT}/qtest-iatu-high-{n}.transcript", True),
                  run_reference(check, f"{OUT}/qtest-iatu-low-{n}.transcript", False),
                  run_regions(check, f"{OUT}/qtest-iatu-regions-{n}.transcript")))
        print(f"######## run {n}: sha256 {[x[:16] for x in d[-1]]}")
    check("two runs give byte-identical transcripts", d[0] == d[1])
    return check.summary("QTEST-VIVIAN-IATU")


if __name__ == "__main__":
    sys.exit(main())
