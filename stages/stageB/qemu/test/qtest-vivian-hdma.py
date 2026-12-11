#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-hdma - stage B6: the HDMA engine of vivian-ep (docs/b6-hdma-spec.md section 2,
docs/b6-model.md). The script plays the AP the way mainline dw-hdma-v0-core does (remote
setup): engine-off loop, per-channel MSI configuration, linked list written through BAR4,
start sequence, doorbell, interrupt handling.

Sections: register block (store / read-only status / engine-off loop / local-channel
diagnostic), single element in both directions, multi-element list, multi-chunk (cursor
continues at the link target without an llp rewrite; CB / cycle recorded, not checked), llp
given as a V address, link element without TCB, non-linked-list mode, Vivian-local channel
through x-hdma-reg, error cases of spec 2.7 (doorbell while disabled, llp 0 / untranslatable,
list overrun, self link, AP address outside RAM / in the own BARs, V address outside RAM),
injected abort, interrupt gating (mask, remote enable, MSI vector masked), delayed completion
(running state, cancel by ch_en = 0 and by link down), all 3 + 3 AP channels in flight at
once, hooks, determinism (two byte-identical transcripts).

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-hdma.py
"""
import hashlib
import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/b6/qtest"
HDMA = 0x4000
LL_WR, LL_RD = 0x6400000, 0x6480000        # BAR4 offsets, 0x8000 per channel
V_BAR4 = 0x20C000000                       # V address of BAR4+0 under reference window 8
V_XFER = 0x210B00000                       # hdma_transfer
V_XFER_SIZE = 0x1500000
# struct dw_hdma_v0_ch_regs
CH_EN, DOORBELL, LLP, CYCLE, XSIZE, SAR, DAR, CONTROL1 = 0x00, 0x04, 0x10, 0x18, 0x1C, 0x20, 0x28, 0x34
CH_STAT, INT_STAT, INT_SETUP, INT_CLEAR, MSI_STOP, MSI_ABORT, MSI_DATA = 0x80, 0x84, 0x88, 0x8C, 0x90, 0xA0, 0xA8
STOP, ABORT = 1, 4
CB, TCB, LLPF, LWIE, RWIE = 1, 2, 4, 8, 16
VEC = {("wr", 0): 0, ("wr", 1): 1, ("wr", 2): 2, ("rd", 0): 5, ("rd", 1): 6, ("rd", 2): 7}


def pattern(seed, n):
    return bytes((((i + seed) * 0x9E3779B1) & 0xFFFFFFFF) >> 24 for i in range(n))


class AP:
    """The AP side of the engine, mainline dw-hdma-v0-core style."""

    def __init__(self, q):
        self.q = q
        self.b0 = q.bar(0)
        self.b4 = q.bar(4)

    def reg(self, d, ch, r):
        return self.b0 + HDMA + ch * 0x200 + (0x100 if d == "rd" else 0) + r

    def rd(self, d, ch, r):
        return self.q.readl(self.reg(d, ch, r))

    def wr(self, d, ch, r, v):
        self.q.writel(self.reg(d, ch, r), v)

    def ll_off(self, d, ch):
        return (LL_RD if d == "rd" else LL_WR) + ch * 0x8000

    def ll_bus(self, d, ch):
        return self.b4 + self.ll_off(d, ch)

    def core_off(self):
        for ch in range(8):
            for r, v in ((INT_SETUP, STOP | ABORT), (INT_CLEAR, STOP | ABORT), (CH_EN, 0)):
                self.wr("wr", ch, r, v)
                self.wr("rd", ch, r, v)

    def ch_config(self, d, ch, vec=None):
        vec = VEC[(d, ch)] if vec is None else vec
        for r in (MSI_STOP, MSI_ABORT):
            self.wr(d, ch, r, ql.V2M_SETSPI)
            self.wr(d, ch, r + 4, 0)
        self.wr(d, ch, MSI_DATA, ql.MSI_DATA_BASE + vec)

    def write_chunk(self, d, ch, elems, cb=1, link_to=None, at=None, tcb=True):
        """elems: [(size, sar, dar)]; list at the channel's region (or bus address at)."""
        base = self.ll_bus(d, ch) if at is None else at
        blob = b""
        for i, (sz, sar, dar) in enumerate(elems):
            ctl = (CB if cb else 0) | ((LWIE | RWIE) if i == len(elems) - 1 else 0)
            blob += struct.pack("<IIQQ", ctl, sz, sar, dar)
        ctl = LLPF | (TCB if tcb else 0) | (0 if cb else CB)
        blob += struct.pack("<IIQ", ctl, 0, self.ll_bus(d, ch) if link_to is None else link_to)
        blob += b"\0" * 8
        self.q.memwrite(base, blob)

    def start(self, d, ch, first=True, llp=None):
        if first:
            self.wr(d, ch, CH_EN, 1)
            t = self.rd(d, ch, INT_SETUP)
            self.wr(d, ch, INT_SETUP, (t & ~(STOP | ABORT)) | 0x78)
            self.wr(d, ch, CONTROL1, 1)
            llp = self.ll_bus(d, ch) if llp is None else llp
            self.wr(d, ch, LLP, llp & 0xFFFFFFFF)
            self.wr(d, ch, LLP + 4, llp >> 32)
        self.wr(d, ch, CYCLE, 3)
        self.q.readl(self.ll_bus(d, ch))            # dummy read of the list (sync_ll_data)
        self.wr(d, ch, DOORBELL, 1)

    def irq(self, d, ch):
        """Interrupt handler: returns int_stat, clears what was set."""
        st = self.rd(d, ch, INT_STAT)
        if st & STOP:
            self.wr(d, ch, INT_CLEAR, STOP)
        if st & ABORT:
            self.wr(d, ch, INT_CLEAR, ABORT)
        return st

    def xfer(self, d, ch, elems, **kw):
        self.write_chunk(d, ch, elems)
        self.start(d, ch, **kw)


def hdma_events(q, event=None, cls=None, since=0):
    return [e for e in q.events(stream="hdma") if e["seq"] > since and e["cls"] != "A"
            and (event is None or e["event"] == event) and (cls is None or e["cls"] == cls)]


def last_seq(q):
    q.flush()
    ev = q.events()
    return ev[-1]["seq"] if ev else 0


def run(check, transcript, n):
    def ck(what, ok, detail=""):
        return check(f"run {n}: {what}", ok, detail)

    with ql.VivianQTest(transcript=transcript) as q:
        q.enumerate()
        q.assign_bars(high=True)
        q.enable(mem=True, bme=True)
        q.msi_enable(mme=5, mask=0)
        q.iatu_program_reference()
        ap = AP(q)
        crc = lambda b: f"0x{zlib.crc32(b):08x}"   # noqa: E731

        print("== register block")
        ck("reset: every channel register reads 0",
           all(ap.rd(d, ch, r) == 0 for d in ("wr", "rd") for ch in range(8)
               for r in (CH_EN, CH_STAT, INT_STAT, INT_SETUP, LLP)))
        ap.wr("wr", 0, 0x08, 0x11223344)          # prefetch: plain store
        ap.wr("wr", 0, CH_STAT, 0xFFFFFFFF)
        ap.wr("wr", 0, INT_STAT, 0xFFFFFFFF)
        ck("store register reads back, ch_stat / int_stat are read-only",
           ap.rd("wr", 0, 0x08) == 0x11223344 and ap.rd("wr", 0, CH_STAT) == 0
           and ap.rd("wr", 0, INT_STAT) == 0)
        ap.wr("wr", 0, 0x08, 0)
        ap.core_off()
        ck("engine-off loop over 8 x 2 channels: no diagnostic", not hdma_events(q, cls="X"),
           str([e["raw"] for e in hdma_events(q, cls="X")]))
        ap.wr("rd", 5, MSI_DATA, 0x1234)
        x = hdma_events(q, "ap-wrote-local-chan")
        ck("AP write to a Vivian-local channel (5): X ap-wrote-local-chan",
           len(x) == 1 and x[0]["kv"] == {"ch": "5", "dir": "rd", "off": "0xa8", "val": "0x1234"},
           str([e["raw"] for e in x]))
        ap.wr("rd", 5, MSI_DATA, 0)
        for d, ch in VEC:
            ap.ch_config(d, ch)
        ck("help lists the x-hdma-* hooks",
           {"x-hdma-fill", "x-hdma-sum", "x-hdma-peek", "x-hdma-reg", "x-hdma-abort",
            "x-hdma-delay", "x-hdma-state"} <= set(q.hook("help").split()))

        print("== single element, AP -> Vivian (read channel 0)")
        src = q.alloc(0x2000)
        data = pattern(7, 0x1000)
        q.memwrite(src, data)
        q.msi_clear()
        t0 = last_seq(q)
        ap.xfer("rd", 0, [(0x1000, src, V_XFER)])
        ck("completion MSI on the programmed vector (5) only", q.msi_counts() == {5: 1},
           str(q.msi_counts()))
        ck("ch_stat = 3 (stopped), int_stat = stop", ap.rd("rd", 0, CH_STAT) == 3
           and ap.rd("rd", 0, INT_STAT) == STOP)
        ck("irq handler: int_clear clears the stop bit", ap.irq("rd", 0) == STOP
           and ap.rd("rd", 0, INT_STAT) == 0)
        ck("x-hdma-sum of the V side = crc32 of the source",
           q.hook(f"x-hdma-sum {V_XFER:#x} 0x1000") == f"ok len=0x1000 crc={crc(data)}", q.hook_reply())
        ck("V side visible through BAR4 (hdma_transfer is RAM)",
           q.memread(q.bar_of_v(V_XFER), 0x1000) == data)
        ck("x-hdma-peek", q.hook(f"x-hdma-peek {V_XFER:#x} 8") == "ok " + data[:8].hex(), q.hook_reply())
        ev = hdma_events(q, since=t0)
        ck("transcript: start, xfer, link, done, msi",
           [e["event"] for e in ev] == ["start", "xfer", "link", "done", "msi"],
           str([e["raw"] for e in ev]))
        kv = {e["event"]: e["kv"] for e in ev}
        ck("start: mode=ll llp=bar4+0x6480000 first=1 cycle=0x3",
           kv["start"] == {"ch": "0", "dir": "rd", "mode": "ll", "llp": "bar4+0x6480000",
                           "first": "1", "cycle": "0x3"}, str(kv["start"]))
        ck("xfer: sar = AP symbol, dar = V address, size, cb, crc",
           kv["xfer"]["sar"].startswith("ap:") and kv["xfer"]["dar"] == f"V:{V_XFER:#x}"
           and kv["xfer"]["sz"] == "0x1000" and kv["xfer"]["cb"] == "1"
           and kv["xfer"]["crc"] == crc(data), str(kv["xfer"]))
        ck("done: st=done n=1 bytes crc", kv["done"] == {"ch": "0", "dir": "rd", "st": "done", "n": "1",
                                                         "bytes": "0x1000", "crc": crc(data)}, str(kv["done"]))
        ck("msi: kind=stop addr=v2m data=+5 v=5",
           kv["msi"] == {"ch": "0", "dir": "rd", "kind": "stop", "addr": "v2m", "data": "+5", "v": "5"},
           str(kv["msi"]))
        ck("no payload bytes in the transcript (length + crc only)",
           data[:16].hex() not in open(transcript).read())

        print("== single element, Vivian -> AP (write channel 0)")
        dst = q.alloc(0x2000)
        r = q.hook(f"x-hdma-fill {V_XFER + 0x10000:#x} 0x1800 99")
        want = pattern(99, 0x1800)
        ck("x-hdma-fill reply carries the crc", r == f"ok len=0x1800 crc={crc(want)}", r)
        q.msi_clear()
        t0 = last_seq(q)
        ap.xfer("wr", 0, [(0x1800, V_XFER + 0x10000, dst)])
        ck("completion MSI on vector 0", q.msi_counts() == {0: 1}, str(q.msi_counts()))
        ck("AP buffer = the pattern", q.memread(dst, 0x1800) == want)
        ck("bytes after the element untouched", q.memread(dst + 0x1800, 0x100) == b"\0" * 0x100)
        x = hdma_events(q, "xfer", since=t0)[0]["kv"]
        ck("xfer: sar = V address, dar = AP symbol",
           x["sar"] == f"V:{V_XFER + 0x10000:#x}" and x["dar"].startswith("ap:"), str(x))
        ck("irq handler", ap.irq("wr", 0) == STOP)

        print("== multi-element list (read channel 1, 5 scattered AP buffers)")
        sizes = [0x10, 0x1000, 0x333, 0x2001, 0x800]
        bufs, blob, off, elems = [], b"", 0, []
        for i, sz in enumerate(sizes):
            a = q.alloc(sz + 0x1000) + 0x123
            p = pattern(20 + i, sz)
            q.memwrite(a, p)
            elems.append((sz, a, V_XFER + 0x40000 + off))
            blob += p
            off += sz
        q.msi_clear()
        t0 = last_seq(q)
        ap.xfer("rd", 1, elems)
        ck("one doorbell, one MSI (vector 6)", q.msi_counts() == {6: 1}, str(q.msi_counts()))
        ck("V side = concatenation", q.hook(f"x-hdma-sum {V_XFER + 0x40000:#x} {off:#x}")
           == f"ok len={off:#x} crc={crc(blob)}", q.hook_reply())
        d = hdma_events(q, "done", since=t0)[0]["kv"]
        ck("done: n=5, total bytes, crc over the stream",
           d["n"] == "5" and d["bytes"] == f"{off:#x}" and d["crc"] == crc(blob), str(d))
        ck("5 xfer lines i=0..4 with the element sizes",
           [(e["kv"]["i"], e["kv"]["sz"]) for e in hdma_events(q, "xfer", since=t0)]
           == [(str(i), f"{s:#x}") for i, s in enumerate(sizes)])
        ap.irq("rd", 1)

        print("== multi-chunk (write channel 1): second doorbell without an llp write")
        q.hook(f"x-hdma-fill {V_XFER + 0x80000:#x} 0x3000 5")
        want = pattern(5, 0x3000)
        d1, d2 = q.alloc(0x2000), q.alloc(0x1000)
        q.msi_clear()
        t0 = last_seq(q)
        ap.write_chunk("wr", 1, [(0x1000, V_XFER + 0x80000, d1), (0x1000, V_XFER + 0x81000, d1 + 0x1000)], cb=1)
        ap.start("wr", 1, first=True)
        ck("chunk 1 done (MSI vector 1)", q.msi_counts() == {1: 1} and ap.irq("wr", 1) == STOP)
        ap.write_chunk("wr", 1, [(0x1000, V_XFER + 0x82000, d2)], cb=0)
        ap.start("wr", 1, first=False)
        ck("chunk 2 done (second MSI)", q.msi_counts() == {1: 2} and ap.irq("wr", 1) == STOP)
        ck("both chunks landed", q.memread(d1, 0x2000) + q.memread(d2, 0x1000) == want)
        st = hdma_events(q, "start", since=t0)
        ck("start lines: first=1 then first=0, same list address",
           [e["kv"]["first"] for e in st] == ["1", "0"] and st[0]["kv"]["llp"] == st[1]["kv"]["llp"],
           str([e["raw"] for e in st]))
        ck("CB of the data elements recorded: 1 for chunk 1, 0 for chunk 2 (not checked by the model)",
           [e["kv"]["cb"] for e in hdma_events(q, "xfer", since=t0)] == ["1", "1", "0"])
        ck("link elements: ctl 0x6 (LLP|TCB) then 0x7 (LLP|TCB|CB)",
           [e["kv"]["ctl"] for e in hdma_events(q, "link", since=t0)] == ["0x6", "0x7"])

        print("== llp as a V address; link element without TCB")
        a = q.alloc(0x1000)
        q.memwrite(a, pattern(31, 0x400))
        b = q.alloc(0x1000)
        q.memwrite(b, pattern(32, 0x400))
        q.msi_clear()
        t0 = last_seq(q)
        second = ap.ll_bus("rd", 2) + 0x1000
        ap.write_chunk("rd", 2, [(0x400, a, V_XFER + 0xA0000)], link_to=second, tcb=False)
        ap.write_chunk("rd", 2, [(0x400, b, V_XFER + 0xA0400)], at=second)
        ap.start("rd", 2, llp=V_BAR4 + ap.ll_off("rd", 2))
        ck("done through both tables, one MSI (vector 7)", q.msi_counts() == {7: 1}, str(q.msi_counts()))
        ck("data of both tables", q.hook(f"x-hdma-sum {V_XFER + 0xA0000:#x} 0x800")
           == f"ok len=0x800 crc={crc(pattern(31, 0x400) + pattern(32, 0x400))}", q.hook_reply())
        ck("start line shows the V address as written",
           hdma_events(q, "start", since=t0)[0]["kv"]["llp"] == f"{V_BAR4 + ap.ll_off('rd', 2):#x}")
        ck("2 link lines, the first without TCB (ctl=0x4)",
           [e["kv"]["ctl"] for e in hdma_events(q, "link", since=t0)] == ["0x4", "0x6"])
        ap.irq("rd", 2)

        print("== non-linked-list mode (write channel 2)")
        q.hook(f"x-hdma-fill {V_XFER + 0xC0000:#x} 0x200 77")
        d3 = q.alloc(0x1000)
        q.msi_clear()
        t0 = last_seq(q)
        ap.wr("wr", 2, CH_EN, 1)
        ap.wr("wr", 2, INT_SETUP, 0x78)
        ap.wr("wr", 2, CONTROL1, 0)
        ap.wr("wr", 2, XSIZE, 0x200)
        ap.wr("wr", 2, SAR, (V_XFER + 0xC0000) & 0xFFFFFFFF)
        ap.wr("wr", 2, SAR + 4, (V_XFER + 0xC0000) >> 32)
        ap.wr("wr", 2, DAR, d3 & 0xFFFFFFFF)
        ap.wr("wr", 2, DAR + 4, d3 >> 32)
        ap.wr("wr", 2, DOORBELL, 1)
        ck("single transfer done (vector 2), data correct",
           q.msi_counts() == {2: 1} and q.memread(d3, 0x200) == pattern(77, 0x200))
        ck("start mode=single", hdma_events(q, "start", since=t0)[0]["kv"]["mode"] == "single")
        ap.irq("wr", 2)

        print("== Vivian-local channel 4 through x-hdma-reg (no AP access, no diagnostic)")
        d4 = q.alloc(0x1000)
        t0 = last_seq(q)
        q.msi_clear()
        for r, v in ((CH_EN, 1), (INT_SETUP, STOP | ABORT), (CONTROL1, 0), (XSIZE, 0x100),
                     (SAR, (V_XFER + 0xC0000) & 0xFFFFFFFF), (SAR + 4, (V_XFER + 0xC0000) >> 32),
                     (DAR, d4 & 0xFFFFFFFF), (DAR + 4, d4 >> 32), (DOORBELL, 1)):
            q.hook(f"x-hdma-reg 4 wr {r:#x} {v:#x}")
        ck("data moved, no MSI (masked), msi-skip why=masked, no X line",
           q.memread(d4, 0x100) == pattern(77, 0x100) and q.msi_counts() == {}
           and hdma_events(q, "msi-skip", since=t0)[0]["kv"]["why"] == "masked"
           and not hdma_events(q, cls="X", since=t0), str([e["raw"] for e in hdma_events(q, since=t0)]))
        ck("x-hdma-reg read: ch_stat = 3", q.hook(f"x-hdma-reg 4 wr {CH_STAT:#x}") == "ok 0x3", q.hook_reply())
        ck("no AP access line for the hook writes",
           not [e for e in q.events(cls="A", stream="hdma") if e["seq"] > t0])

        print("== error cases (spec 2.7)")
        t0 = last_seq(q)
        q.msi_clear()
        ap.wr("rd", 0, CH_EN, 0)
        ap.wr("rd", 0, DOORBELL, 1)
        ck("doorbell with ch_en = 0: X doorbell-disabled, nothing else",
           [e["event"] for e in hdma_events(q, since=t0)] == ["doorbell-disabled"]
           and q.msi_counts() == {} and ap.rd("rd", 0, CH_STAT) == 0,
           str([e["raw"] for e in hdma_events(q, since=t0)]))

        def expect_abort(what, why, d="rd", ch=0, vec=5, extra=None):
            t = last_seq(q)
            q.msi_clear()
            extra()
            ev = hdma_events(q, since=t)
            ab = [e for e in ev if e["event"] == "abort"]
            ok = (len(ab) == 1 and ab[0]["kv"]["why"] == why and q.msi_counts() == {vec: 1}
                  and ap.rd(d, ch, CH_STAT) == 2 and ap.rd(d, ch, INT_STAT) == ABORT
                  and [e["kv"]["kind"] for e in ev if e["event"] == "msi"] == ["abort"])
            ck(f"{what}: abort why={why}, abort MSI, ch_stat = 2, int_stat = abort", ok,
               str([e["raw"] for e in ev]) + str(q.msi_counts()))
            ck(f"{what}: irq handler clears the abort bit", ap.irq(d, ch) == ABORT and ap.rd(d, ch, INT_STAT) == 0)
            return ev

        expect_abort("llp = 0", "llp-zero", extra=lambda: ap.start("rd", 0, llp=0))
        expect_abort("llp in BAR0 (no inbound window)", "llp-untranslated",
                     extra=lambda: ap.start("rd", 0, llp=q.bar(0) + 0x100))
        expect_abort("llp outside V RAM", "llp-not-ram", extra=lambda: ap.start("rd", 0, llp=0x300000000))

        def overrun():
            q.memset(ap.ll_bus("rd", 0), 0x8000, 0)      # 1365 zero elements, then the next region
            q.memset(ap.ll_bus("rd", 1), 0x8000, 0)
            q.memset(ap.ll_bus("rd", 2), 0x8000, 0)
            q.memset(ap.ll_bus("rd", 2) + 0x8000, 0x8000, 0)
            ap.start("rd", 0)
        ev = expect_abort("list without an end mark", "ll-overrun", extra=overrun)
        ck("X ll-overrun n=4096 and X elem-zero n=4096",
           [e["kv"].get("n") for e in ev if e["event"] in ("ll-overrun", "elem-zero")] == ["4096", "4096"],
           str([e["raw"] for e in ev if e["cls"] == "X"]))

        def selflink():
            q.memwrite(ap.ll_bus("rd", 0), struct.pack("<IIQ", LLPF, 0, ap.ll_bus("rd", 0)))
            ap.start("rd", 0)
        ev = expect_abort("link element pointing at itself", "ll-overrun", extra=selflink)
        ck("X ll-overrun loop=1", any(e["event"] == "ll-overrun" and e["kv"].get("loop") == "1" for e in ev))

        def inject():
            q.hook("x-hdma-abort 0 rd")
            ap.xfer("rd", 0, [(0x1000, src, V_XFER + 0x100000)])
        expect_abort("injected abort", "inject", extra=inject)
        ck("injected abort moved no data", q.hook(f"x-hdma-sum {V_XFER + 0x100000:#x} 0x1000")
           == f"ok len=0x1000 crc={crc(bytes(0x1000))}", q.hook_reply())
        t0 = last_seq(q)
        q.msi_clear()
        ap.xfer("rd", 0, [(0x1000, src, V_XFER + 0x100000)])
        ck("the transfer after the injected abort completes", q.msi_counts() == {5: 1}
           and ap.irq("rd", 0) == STOP and ap.rd("rd", 0, CH_STAT) == 3)

        print("== bad element addresses: skipped, transfer still completes")
        good = q.alloc(0x1000)
        q.memwrite(good, pattern(41, 0x1000))
        t0 = last_seq(q)
        q.msi_clear()
        ap.xfer("rd", 0, [(0x100, 0x7000000000, V_XFER + 0x110000),         # AP: no RAM there
                          (0x100, q.bar(4) + 0x6500000, V_XFER + 0x110100),  # AP: own BAR4
                          (0x100, good, 0x300000000),                        # V: not RAM
                          (0x100, good, V_XFER + 0x110300)])                 # fine
        ev = hdma_events(q, since=t0)
        ck("completed with a stop MSI", q.msi_counts() == {5: 1} and ap.irq("rd", 0) == STOP)
        ck("elem-skip why=ap for elements 0 and 1, v-miss for element 2",
           [(e["event"], e["kv"]["i"]) for e in ev if e["cls"] == "X"]
           == [("elem-skip", "0"), ("elem-skip", "1"), ("v-miss", "2")],
           str([e["raw"] for e in ev if e["cls"] == "X"]))
        px = [e for e in q.events(cls="X", stream="pci") if e["seq"] > t0]
        ck("X pci dma-fail (no RAM) and X pci dma-drop why=self-bar (own BAR)",
           [e["event"] for e in px] == ["dma-fail", "dma-drop"] and px[1]["kv"]["why"] == "self-bar"
           and px[1]["kv"]["who"] == "hdma", str([e["raw"] for e in px]))
        ck("the good element landed, done n=4 bytes=0x100",
           q.memread(q.bar_of_v(V_XFER + 0x110300), 0x100) == pattern(41, 0x100)
           and [e["kv"]["bytes"] for e in ev if e["event"] == "done"] == ["0x100"])
        ck("partial=1 on the three bad xfer lines only",
           [e["kv"].get("partial") for e in ev if e["event"] == "xfer"] == ["1", "1", "1", None])
        q.memwrite(dst, b"\xaa" * 0x200)
        t0 = last_seq(q)
        ap.xfer("wr", 0, [(0x200, 0x300000000, dst)])
        ck("write channel, V source not RAM: AP gets zeros, X v-miss",
           q.memread(dst, 0x200) == bytes(0x200) and len(hdma_events(q, "v-miss", since=t0)) == 1)
        ap.irq("wr", 0)

        print("== interrupt gating")
        t0 = last_seq(q)
        q.msi_clear()
        ap.write_chunk("rd", 0, [(0x10, good, V_XFER + 0x120000)])
        ap.wr("rd", 0, INT_SETUP, 0x78 | STOP)
        ap.wr("rd", 0, DOORBELL, 1)
        ck("stop masked in int_setup: int_stat set, no MSI, msi-skip why=masked",
           ap.rd("rd", 0, INT_STAT) == STOP and q.msi_counts() == {}
           and hdma_events(q, "msi-skip", since=t0)[0]["kv"]["why"] == "masked")
        ap.irq("rd", 0)
        ap.wr("rd", 0, INT_SETUP, 0x50)
        ap.wr("rd", 0, DOORBELL, 1)
        ck("remote enable clear: no MSI, msi-skip why=remote-off",
           q.msi_counts() == {} and hdma_events(q, "msi-skip", since=t0)[-1]["kv"]["why"] == "remote-off")
        ap.irq("rd", 0)
        ap.wr("rd", 0, INT_SETUP, 0x78)
        q.msi_mask(5, True)
        ap.wr("rd", 0, DOORBELL, 1)
        ck("MSI vector masked in the capability: latched, not delivered", q.msi_counts() == {})
        q.msi_mask(5, False)
        ck("delivered on unmask (completion is not lost)", q.msi_counts() == {5: 1}, str(q.msi_counts()))
        ap.irq("rd", 0)
        ap.wr("rd", 0, MSI_DATA, 0x777)
        ram = q.alloc(0x1000)
        ap.wr("rd", 0, MSI_STOP, ram & 0xFFFFFFFF)
        t0 = last_seq(q)
        q.msi_clear()
        ap.wr("rd", 0, DOORBELL, 1)
        ck("MSI message that is none of the function's vectors: raw 4-byte write of msgdata",
           q.readl(ram) == 0x777 and q.msi_counts() == {}
           and hdma_events(q, "msi", since=t0)[0]["kv"].get("raw") == "1",
           str([e["raw"] for e in hdma_events(q, "msi", since=t0)]))
        ap.irq("rd", 0)
        ap.ch_config("rd", 0)

        print("== delayed completion, cancel, all 3 + 3 channels in flight")
        ck("x-hdma-delay 5000", q.hook("x-hdma-delay 5000") == "ok 5000")
        q.msi_clear()
        ap.xfer("rd", 0, [(0x10, good, V_XFER + 0x120000)])
        ck("in flight: ch_stat = 1, int_stat = 0, no MSI",
           ap.rd("rd", 0, CH_STAT) == 1 and ap.rd("rd", 0, INT_STAT) == 0 and q.msi_counts() == {})
        t0 = last_seq(q)
        ap.wr("rd", 0, DOORBELL, 1)
        ck("doorbell while in flight: X doorbell-busy",
           [e["event"] for e in hdma_events(q, since=t0)] == ["doorbell-busy"])
        q.clock_step(4 * ql.MS)
        ck("still in flight after 4 ms", ap.rd("rd", 0, CH_STAT) == 1 and q.msi_counts() == {})
        q.clock_step(2 * ql.MS)
        ck("completed after 5 ms", ap.rd("rd", 0, CH_STAT) == 3 and q.msi_counts() == {5: 1})
        ap.irq("rd", 0)
        t0 = last_seq(q)
        q.msi_clear()
        ap.xfer("rd", 0, [(0x10, good, V_XFER + 0x120000)])
        ap.wr("rd", 0, CH_EN, 0)
        q.clock_step(10 * ql.MS)
        ck("ch_en = 0 in flight: cancel why=ch-en, no MSI, ch_stat 0, int_stat 0",
           q.msi_counts() == {} and ap.rd("rd", 0, CH_STAT) == 0 and ap.rd("rd", 0, INT_STAT) == 0
           and [e["kv"]["why"] for e in hdma_events(q, "cancel", since=t0)] == ["ch-en"])

        jobs = {}
        for k, (d, ch) in enumerate(sorted(VEC)):
            p = pattern(100 + k, 0x1000 + 0x100 * k)
            va = V_XFER + 0x200000 + k * 0x10000
            buf = q.alloc(0x2000)
            if d == "rd":
                q.memwrite(buf, p)
                el = (len(p), buf, va)
            else:
                q.hook(f"x-hdma-fill {va:#x} {len(p):#x} {100 + k}")
                el = (len(p), va, buf)
            jobs[(d, ch)] = (p, va, buf)
            ap.write_chunk(d, ch, [el])
        q.msi_clear()
        t0 = last_seq(q)
        for d, ch in sorted(VEC):
            ap.start(d, ch)
        ck("6 channels running at once", all(ap.rd(d, ch, CH_STAT) == 1 for d, ch in VEC)
           and q.msi_counts() == {})
        ck("x-hdma-state per channel: busy=1", "busy=1" in q.hook("x-hdma-state 2 wr"), q.hook_reply())
        q.clock_step(6 * ql.MS)
        ck("each channel raised its own vector once",
           q.msi_counts() == {v: 1 for v in sorted(VEC.values())}, str(q.msi_counts()))
        ok = True
        for (d, ch), (p, va, buf) in jobs.items():
            ok &= ap.irq(d, ch) == STOP and ap.rd(d, ch, CH_STAT) == 3
            got = q.memread(q.bar_of_v(va), len(p)) if d == "rd" else q.memread(buf, len(p))
            ok &= got == p
        ck("every channel: stop status and its own data, no cross-talk", ok)
        done = hdma_events(q, "done", since=t0)
        ck("6 done lines with per-channel crc",
           sorted((e["kv"]["dir"], int(e["kv"]["ch"]), e["kv"]["crc"]) for e in done)
           == sorted((d, ch, crc(p)) for (d, ch), (p, _, _) in jobs.items()))
        ck("x-hdma-state summary counts doorbells per channel",
           q.hook("x-hdma-state").startswith("ok wr0:"), q.hook_reply())

        print("== link down cancels a transfer in flight")
        t0 = last_seq(q)
        q.msi_clear()
        ap.xfer("wr", 0, [(0x10, V_XFER, dst)])
        q.hook("link-down")
        q.clock_step(10 * ql.MS)
        q.hook("link-up")
        ck("cancel why=link, no completion, no MSI",
           [e["kv"]["why"] for e in hdma_events(q, "cancel", since=t0)] == ["link"]
           and not hdma_events(q, "done", since=t0) and q.msi_counts() == {},
           str([e["raw"] for e in hdma_events(q, since=t0)]))
        ck("x-hdma-delay 0", q.hook("x-hdma-delay 0") == "ok 0")
        ck("hook argument errors", q.hook("x-hdma-sum 1") == "err usage"
           and q.hook("x-hdma-sum 0x1000 16") == "err not-ram" and q.hook("x-hdma-reg 9 wr 0") == "err usage"
           and q.hook(f"x-hdma-fill {V_XFER + V_XFER_SIZE - 8:#x} 16 1") == "err not-ram")
        ck("QEMU alive", q.proc.poll() is None)
        q.flush()
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()
    d = [run(check, f"{OUT}/qtest-hdma-{n}.transcript", n) for n in (1, 2)]
    check("two identical runs give byte-identical transcripts", d[0] == d[1])
    return check.summary("qtest-vivian-hdma")


if __name__ == "__main__":
    sys.exit(main())
