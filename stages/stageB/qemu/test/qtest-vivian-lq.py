#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-lq - SERVICES layer: LiteQueue on the Vivian side of vivian-ep
(docs/device-spec.md 13, hooks of 16): COPRO table page, queue buffers, produce,
AP-instance command 0x22231308 + reply, ap-queue, lq-reply-len, link down, pose
producer, reset.

AP->V lite_ipc messages are injected with the vivian-ipc contract hook
"x-ipc-a2v <dom> <chan> <w0..>"; the reply is read from the transcript line
"S lipc.0x22231308 ipc-rx d=4 c=2 mode=... w=[..]" (and x-ipc-v2a-last on the private
mock build). Vivian memory is read/written with the vspace mock hooks x-vspace-rd/-wr
when present (they use the same MemoryRegions, I/O ops included), else through BAR4
after programming the reference iATU windows (real CORE). AP memory (AP instance) is
guest RAM, read with qtest.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu-services] python3 qemu/test/qtest-vivian-lq.py
"""

import hashlib
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/a/qtest"   # P3 qtest owner ref-a (was out/p1-dm-services)
TBL = 0x213C00000
BUF = 0x213C02000
LQ_ID = 0x22231308
MAGIC = 0x1234ABCD
VCLOCK_OFF = 1_000_000_000_000


def frame(seq, data):
    return bytes([seq]) + bytes(7) + bytes(data)


class Dev:
    def __init__(self, q):
        self.q = q
        self.hooks = set(q.hook("help").split())
        self.iatu = False

    def _bar_ready(self):
        if not self.iatu:
            self.q.iatu_program_reference()
            self.iatu = True

    def vread(self, va, n):
        if "x-vspace-rd" in self.hooks:
            return bytes.fromhex(self.q.hook(f"x-vspace-rd {va:x} {n:x}"))
        self._bar_ready()
        return self.q.memread(self.q.bar_of_v(va), n)

    def vwrite(self, va, data):
        """AP-style write to V (table page writes are trapped and logged)."""
        if "x-vspace-wr" in self.hooks:
            return self.q.hook(f"x-vspace-wr {va:x} {bytes(data).hex()}")
        self._bar_ready()
        a = self.q.bar_of_v(va)
        for i in range(0, len(data), 8):        # 8-byte stores like the AP memset
            chunk = data[i:i + 8]
            if len(chunk) == 8:
                self.q.writeq(a + i, int.from_bytes(chunk, "little"))
            else:
                for j, b in enumerate(chunk):
                    self.q.writeb(a + i + j, b)
        return "ok"

    def entry(self, idx):
        e = self.vread(TBL + 48 * idx, 48)
        return e[:32].rstrip(b"\0").decode("latin1"), *struct.unpack("<IIQ", e[32:48])

    def wr(self, va):
        return struct.unpack("<I", self.vread(va, 4))[0]

    def ipc(self, *words):
        """Inject an AP->V lite_ipc message on (2,2); then act like the AP's rx IRQ
        handler for (4,2): write SEND = 2 so that the next register-mode V->AP
        message can go out (spec 5.4; a no-op raw BAR0 write on the mock build)."""
        r = self.q.hook("x-ipc-a2v 2 2 " + " ".join(f"{w:#x}" for w in words))
        self.q.writel(self.q.mbox_addr(4, 2, "SEND"), 2)
        return r

    def last_reply(self):
        ev = self.q.events(stream=f"lipc.{LQ_ID:#x}", event="ipc-rx")
        if not ev:
            return None
        w = ev[-1]["kv"]["w"].strip("[]").split(",")
        return [int(x, 16) for x in w], ev[-1]


def setup(q):
    q.enumerate()
    q.assign_bars()
    q.enable(mem=True, bme=True)
    q.msi_enable(mme=5, mask=0xFFFFFFFF)


def table_section(q, d, check):
    print("== reset state: COPRO table with the pre-built TestQueue")
    ev = q.events(stream="lq", event="lq", op="create")
    check("S lq lq op=create name=TestQueue idx=0x0 e_sz=0x40 e_cnt=0x8 addr=0x213c02000 wr=0x3",
          ev and ev[0]["kv"] == {"op": "create", "name": "TestQueue", "idx": "0x0", "e_sz": "0x40",
                                 "e_cnt": "0x8", "addr": "0x213c02000", "wr": "0x3"},
          ev[0]["raw"] if ev else "none")
    check("table entry 0 = {TestQueue, 0x40, 8, V:0x2_13c0_2000}", d.entry(0) == ("TestQueue", 0x40, 8, BUF),
          str(d.entry(0)))
    check("TestQueue wr_idx = 3", d.wr(BUF) == 3)
    check("entry 1 empty", d.entry(1) == ("", 0, 0, 0))
    check("AP reads of the table are not logged as A lines", not q.events(cls="A", stream="lq"))

    print("== create-queue hook")
    check("create-queue MyQ 64 4 -> ok", q.hook("create-queue MyQ 64 4") == "ok")
    check("  entry 1 = {MyQ, 64, 4, 0x2_13c0_3000} (page after TestQueue)",
          d.entry(1) == ("MyQ", 64, 4, BUF + 0x1000), str(d.entry(1)))
    check("  wr_idx 3", d.wr(BUF + 0x1000) == 3)
    check("create-queue Big 1024 1024 -> ok (4 KiB-rounded 0x100040 -> 0x101000)",
          q.hook("create-queue Big 1024 1024") == "ok" and d.entry(2)[3] == BUF + 0x2000)
    check("create-queue Huge 4096 1024 (4 MiB) -> full", q.hook("create-queue Huge 4096 1024") == "full")
    check("create-queue Z 0 4 -> invalid", q.hook("create-queue Z 0 4") == "invalid")
    check("create-queue with a 32-char name -> invalid", q.hook("create-queue " + "N" * 32 + " 8 8") == "invalid")
    check("create-queue missing args -> unknown", q.hook("create-queue X 8") == "unknown")
    check("create-queue MyQ 64 4 again -> ok (reuse=1)", q.hook("create-queue MyQ 64 4") == "ok" and
          q.events(stream="lq", event="lq", name="MyQ")[-1]["kv"].get("reuse") == "1")

    print("== AP table writes (ioctl 0x6c03 clears an entry)")
    r = d.vwrite(TBL + 48, bytes(48))
    w = q.events(cls="A", stream="lq")
    check("48 zero bytes -> six 8-byte writes logged 'A lq W lqtbl+0x30 8 0x0000000000000000 sym=e1.name' ...",
          r == "ok" and len(w) == 6 and w[0]["off"] == 0x30 and w[0]["size"] == 8 and
          w[0]["kv"].get("sym") == "e1.name" and w[4]["kv"].get("sym") == "e1.e_sz" and
          w[5]["kv"].get("sym") == "e1.addr", str([x["raw"] for x in w]))
    rd = q.events(cls="B", stream="lq", event="lqtbl-reads")
    check("AP reads counted (B lq lqtbl-reads before the first write)", bool(rd), str(rd[-1]["raw"] if rd else None))
    de = q.events(stream="lq", event="lq", op="destroy")
    check("S lq lq op=destroy name=MyQ idx=0x1 by=ap",
          de and de[-1]["kv"] == {"op": "destroy", "name": "MyQ", "idx": "0x1", "by": "ap"},
          de[-1]["raw"] if de else "none")
    check("no X for zero writes", not q.events(cls="X", stream="lq", event="lqtbl-write"))
    check("produce MyQ 1 while cleared -> no-queue", q.hook("produce MyQ 1") == "no-queue")
    check("create-queue MyQ 64 4 -> ok, entry rewritten in place (same buffer, wr 3)",
          q.hook("create-queue MyQ 64 4") == "ok" and d.entry(1) == ("MyQ", 64, 4, BUF + 0x1000) and
          d.wr(BUF + 0x1000) == 3 and
          q.events(stream="lq", event="lq", name="MyQ")[-1]["kv"].get("rewrite") == "1")
    d.vwrite(TBL + 48 * 5 + 32, struct.pack("<I", 0x40))
    check("non-zero AP write -> X lq lqtbl-write idx=0x5 (once)",
          bool(q.events(cls="X", stream="lq", event="lqtbl-write", idx="0x5")))
    d.vwrite(TBL + 48 * 5 + 32, bytes(4))
    if "x-vspace-wr" in d.hooks:
        d.vwrite(TBL + 0x31, b"\x00\x00")
        check("unaligned AP write logged X lq lqtbl-unaligned",
              bool(q.events(cls="X", stream="lq", event="lqtbl-unaligned")))
        check("  entry 1 name changed by the AP write ('M\\0\\0' + ...)", d.entry(1)[0] == "M")
        d.vwrite(TBL + 0x31, b"yQ")


def produce_section(q, d, check):
    print("== produce hook (copro-sim pattern, overrun)")
    check("produce TestQueue 5 -> 'ok 5'", q.hook("produce TestQueue 5") == "ok 5")
    el = d.vread(BUF + 0x40 + 3 * 0x40, 0x40)
    check("slot 3 = seq 0 pattern (byte i = i, u32 seq @0x10)",
          el[:0x10] == bytes(range(16)) and struct.unpack("<I", el[0x10:0x14])[0] == 0 and
          el[0x14:] == bytes(range(0x14, 0x40)), el.hex())
    el = d.vread(BUF + 0x40 + 4 * 0x40, 0x40)
    check("slot 4 = seq 1 (byte i = 7 + i)", el[0] == 7 and el[0x3F] == (7 + 0x3F) & 0xFF and
          struct.unpack("<I", el[0x10:0x14])[0] == 1)
    check("wr_idx 3 + 5 = 0 (mod 8)", d.wr(BUF) == 0)
    p = q.events(stream="lq", event="lq", op="produce")
    check("S lq lq op=produce name=TestQueue n=0x5 seq=0x0 wr=0x0",
          p and p[-1]["kv"] == {"op": "produce", "name": "TestQueue", "n": "0x5", "seq": "0x0", "wr": "0x0"},
          p[-1]["raw"] if p else "none")
    check("produce TestQueue 1000003 -> ok (only the last 8 slots written)",
          q.hook("produce TestQueue 1000003") == "ok 1000003")
    check("  wr = (0 + 1000003) % 8 = 3", d.wr(BUF) == 1000003 % 8)
    last_seq = 5 + 1000003 - 1
    el = d.vread(BUF + 0x40 + 2 * 0x40, 0x40)
    check("  slot 2 holds the newest element (seq 1000007)",
          struct.unpack("<I", el[0x10:0x14])[0] == last_seq and el[0] == (last_seq * 7) & 0xFF)
    check("produce Big 0 -> 'ok 0'", q.hook("produce Big 0") == "ok 0")


def ap_section(q, d, check):
    print("== AP instance (msg_id 0x22231308, spec 13.3)")
    check("ap-queue before any AP instance -> no-instance", q.hook("ap-queue ApQ 64 8") == "no-instance")
    apbuf = q.alloc(16 << 20, align=1 << 20)
    lo, hi = apbuf & 0xFFFFFFFF, apbuf >> 32
    r = d.ipc(LQ_ID, lo, hi, 0x400, 0x00800020)
    check("x-ipc-a2v 2 2 {0x22231308, lo, hi, 0x400, 0x00800020} -> ok", r == "ok", r)
    ev = q.events(stream="lq", event="lq", op="ap-instance")
    check("S lq lq op=ap-instance addr=ap:lqbuf size=0x1000000 e_cnt=0x80 type=0x0 ctrl=0x800020 reply=0x10000021 n=0x5",
          ev and ev[-1]["kv"] == {"op": "ap-instance", "addr": "ap:lqbuf", "size": "0x1000000",
                                  "e_cnt": "0x80", "type": "0x0", "ctrl": "0x800020",
                                  "reply": "0x10000021", "n": "0x5"}, ev[-1]["raw"] if ev else "none")
    rep = d.last_reply()
    check("reply on (4,2): {0x22231308, 0, 0, 0, 0x10000021}",
          rep and rep[0][:5] == [LQ_ID, 0, 0, 0, 0x10000021] and rep[1]["kv"].get("c") == "2",
          rep[1]["raw"] if rep else "none")
    if "x-ipc-v2a-last" in d.hooks:
        check("  (mock) x-ipc-v2a-last = '2 0x22231308 0x0 0x0 0x0 0x10000021'",
              q.hook("x-ipc-v2a-last") == "2 0x22231308 0x0 0x0 0x0 0x10000021")
    d.ipc(LQ_ID, lo, hi, 0x400, 0x00800020)
    ev = q.events(stream="lq", event="lq", op="ap-instance")
    check("AP retry -> answered again with an identical line (idempotent)",
          len(ev) == 2 and ev[0]["raw"].split(" ", 1)[1] == ev[1]["raw"].split(" ", 1)[1])

    print("== ap-queue hook (queue inside the AP buffer, via DMA)")
    check("ap-queue ApQ 64 8 -> ok", q.hook("ap-queue ApQ 64 8") == "ok")
    ent = q.memread(apbuf, 48)
    check("AP table entry 0 = {ApQ, 64, 8, apbuf + 0x2000}",
          ent[:32].rstrip(b"\0") == b"ApQ" and struct.unpack("<IIQ", ent[32:48]) == (64, 8, apbuf + 0x2000),
          ent.hex())
    check("AP queue wr_idx = 3", struct.unpack("<I", q.memread(apbuf + 0x2000, 4))[0] == 3)
    c = q.events(stream="lq", event="lq", op="create", where="ap")
    check("  logged addr=ap:lqbuf+0x2000", c and c[-1]["kv"].get("addr") == "ap:lqbuf+0x2000",
          c[-1]["raw"] if c else "none")
    check("ap-queue Ap2 4096 8 -> ok, next page-aligned slot",
          q.hook("ap-queue Ap2 4096 8") == "ok" and
          struct.unpack("<Q", q.memread(apbuf + 48 + 40, 8))[0] == apbuf + 0x3000)
    check("produce ApQ 2 -> 'ok 2' (AP queue through DMA)", q.hook("produce ApQ 2") == "ok 2")
    el = q.memread(apbuf + 0x2000 + 0x40 + 3 * 64, 64)
    check("  slot 3 = seq 0 pattern, wr_idx 5",
          el[:4] == bytes([0, 1, 2, 3]) and struct.unpack("<I", el[0x10:0x14])[0] == 0 and
          struct.unpack("<I", q.memread(apbuf + 0x2000, 4))[0] == 5)
    check("ap-queue too large -> full", q.hook("ap-queue Fat 65536 512") == "full")

    print("== lq-reply-len")
    check("lq-reply-len 4 -> ok", q.hook("lq-reply-len 4") == "ok")
    d.ipc(LQ_ID, lo, hi, 0x400, 0x00800020)
    rep = d.last_reply()
    check("  next reply has 1 word (msg_id only), n=0x1",
          rep and rep[0] == [LQ_ID] and q.events(stream="lq", event="lq", op="ap-instance")[-1]["kv"]["n"] == "0x1",
          rep[1]["raw"] if rep else "none")
    d.ipc(LQ_ID, lo, hi, 0x400, 0x00800020)
    check("  only for one reply (back to 5 words)", d.last_reply()[0][:5] == [LQ_ID, 0, 0, 0, 0x10000021])
    q.hook("lq-reply-len 29")
    d.ipc(LQ_ID, lo, hi, 0x400, 0x00800020)
    rep = d.last_reply()
    check("lq-reply-len 29 -> 7 words + X lq-reply-len (IPC carries at most 28 bytes)",
          len(rep[0]) == 7 and bool(q.events(cls="X", stream="lq", event="lq-reply-len")), rep[1]["raw"])
    check("lq-reply-len 0 -> unknown", q.hook("lq-reply-len 0") == "unknown")
    r = d.ipc(LQ_ID, lo, hi)
    check("short request (3 words) -> X lq-ap-short, still answered",
          r == "ok" and bool(q.events(cls="X", stream="lq", event="lq-ap-short")))

    print("== link down drops the AP instance, keeps the COPRO table")
    d.ipc(LQ_ID, lo, hi, 0x400, 0x00800020)
    q.enable(mem=True, bme=False)
    check("S lq lq op=ap-instance-drop why=link",
          bool(q.events(stream="lq", event="lq", op="ap-instance-drop", why="link")))
    check("ap-queue after link down -> no-instance", q.hook("ap-queue ApQ 64 8") == "no-instance")
    check("produce ApQ 1 -> no-queue (AP queues gone)", q.hook("produce ApQ 1") == "no-queue")
    check("COPRO TestQueue still there", d.entry(0)[0] == "TestQueue" and q.hook("produce TestQueue 1") == "ok 1")
    r = d.ipc(LQ_ID, lo, hi, 0x400, 0x00800020)
    check("request injected while the link is down: ignored (X lq-ap-link-down), no instance",
          bool(q.events(cls="X", stream="lq", event="lq-ap-link-down")) and
          q.hook("ap-queue ApQ 64 8") == "no-instance", r)
    q.enable(mem=True, bme=True)


def trk(q, cmd, total, body=b"", length=None):
    raw = struct.pack("<IIII", MAGIC, total, 0x00200002, cmd) + body
    if length:
        raw = raw.ljust(length, b"\0")
    q.hook(f"x-rpmsg-a2v 0x421 0x406 {frame(0x10, raw).hex()}")


def f64(b, off):
    return struct.unpack("<d", b[off:off + 8])[0]


def pose_section(q, d, check):
    print("== SlamDataQueue pose producer (off by default, spec 13.5)")
    body = struct.pack("<II", 0x9002, 0) + b"SlamDataQueue".ljust(0x40, b"\0") + struct.pack("<I", 0x1000)
    trk(q, 0x23, 0x98, body, 0x98)
    c = q.events(stream="lq", event="lq", op="create", name="SlamDataQueue")
    va = int(c[-1]["kv"]["addr"], 16)
    idx = int(c[-1]["kv"]["idx"], 16)
    trk(q, 0x0A, 0x18, struct.pack("<II", 3, 0))
    q.clock_step(50 * ql.MS)
    check("START with pose-producer=off: nothing produced in 50 ms", d.wr(va) == 3)
    check("pose on -> ok", q.hook("pose on") == "ok")
    t0 = q.now()
    check("  B lq pose op=start", bool(q.events(cls="B", stream="lq", event="pose", op="start")))
    q.clock_step(35 * ql.MS)
    check("100 Hz: 3 elements after 35 ms (wr 3 -> 6)", d.wr(va) == 6, str(d.wr(va)))
    el = [d.vread(va + 0x40 + s * 0x190, 0x190) for s in (3, 4, 5)]
    T = 0.01
    ok = True
    detail = ""
    for k, e in enumerate(el):
        seq, = struct.unpack("<I", e[0:4])
        vns, = struct.unpack("<q", e[8:16])
        a = e[0x20:]
        ts, = struct.unpack("<q", a[0:8])
        t = seq * T
        exp_vns = t0 + (k + 1) * 10 * ql.MS + VCLOCK_OFF
        conds = [seq == k, vns == exp_vns, ts == vns - 2 * ql.MS,
                 abs(f64(a, 0x08) - 0.1 * math.sin(t)) < 1e-12, f64(a, 0x10) == 1.6,
                 abs(f64(a, 0x18) - 0.1 * math.cos(t)) < 1e-12,
                 abs(f64(a, 0x20) - math.cos(0.25 * t)) < 1e-12, f64(a, 0x28) == 0.0,
                 abs(f64(a, 0x30) - math.sin(0.25 * t)) < 1e-12, f64(a, 0x38) == 0.0,
                 a[0x40] == 1, a[0x41] == 3, a[0x44:0x70] == bytes(0x2C),
                 abs(f64(a, 0xE0) - 0.1 * math.cos(t)) < 1e-12,
                 abs(f64(a, 0xF8 + 0x10) + 0.1 * math.cos(t)) < 1e-12,
                 f64(a, 0x110 + 8) == 0.5, a[0x128:0x170] == bytes(0x48),
                 e[4:8] == bytes(4) and e[16:0x20] == bytes(16)]
        if k > 0:
            conds.append(a[0x70:0xE0] == el[k - 1][0x20:0x90])     # pose2 = previous pose
        else:
            conds.append(struct.unpack("<q", a[0x70:0x78])[0] == ts - 10 * ql.MS)
        if not all(conds):
            ok = False
            detail = f"elem {k}: {[i for i, c in enumerate(conds) if not c]}"
    check("elements: seq, V clock (+1e12), ts = v - 2 ms, trajectory, status/confidence, pose2, kinematics",
          ok, detail)
    check("pose off -> producer stops", q.hook("pose off") == "ok" and
          bool(q.events(cls="B", stream="lq", event="pose", op="stop")))
    q.clock_step(30 * ql.MS)
    check("  no element after pose off", d.wr(va) == 6)
    q.hook("pose on")
    q.clock_step(10 * ql.MS)
    w1 = d.wr(va)
    q.enable(mem=True, bme=False)
    q.clock_step(30 * ql.MS)
    check("link down pauses the producer", d.wr(va) == w1, f"{w1} {d.wr(va)}")
    q.enable(mem=True, bme=True)
    q.clock_step(20 * ql.MS)
    check("link up resumes it", d.wr(va) == (w1 + 2) % 16, f"{w1} -> {d.wr(va)}")
    trk(q, 0x0B, 0x18, length=0x18)
    w2 = d.wr(va)
    q.clock_step(30 * ql.MS)
    check("STOP stops it", d.wr(va) == w2)
    trk(q, 0x0A, 0x18, struct.pack("<II", 3, 0))
    d.vwrite(TBL + 48 * idx, bytes(48))
    q.clock_step(30 * ql.MS)
    check("AP clearing the SlamDataQueue entry stops it", d.wr(va) == w2 and
          q.events(cls="B", stream="lq", event="pose")[-1]["kv"]["op"] == "stop")
    q.hook("pose off")


def reset_section(q, d, check):
    print("== system reset: table emptied, TestQueue re-created")
    q.qmp("system_reset")
    q.clock_step(1 * ql.MS)
    if "x-vspace-rd" not in d.hooks:              # BAR path: BARs are gone after reset
        setup(q)
        d.iatu = False
    check("entry 1 empty after reset", d.entry(1) == ("", 0, 0, 0), str(d.entry(1)))
    check("entry 0 = TestQueue, wr 3", d.entry(0) == ("TestQueue", 0x40, 8, BUF) and d.wr(BUF) == 3)
    el = d.vread(BUF + 0x40, 0x40)
    check("old queue contents zeroed", el == bytes(0x40))


def fallback_section(q, d, check):
    """Real CORE only: a window whose limit is not 4 KiB aligned is served by the BAR
    fallback MMIO (spec 3.3), which re-enters the device through the vspace
    AddressSpace; the table page must still answer (disable_reentrancy_guard)."""
    if "x-vspace-rd" in d.hooks:
        return
    print("== table page through the iATU fallback MMIO (unaligned window 8)")
    ib = q.bar(0) + ql.IATU_BASE + 8 * ql.IATU_STRIDE + ql.IATU_IB
    base = q.bar(4) + 0x421000
    limit = base + 0x7BDF000 - 1 - 0x800
    q.writel(ib + 0x10, limit & 0xFFFFFFFF)
    q.writel(ib + 0x20, limit >> 32)
    a = q.bar_of_v(TBL)
    e = q.memread(a, 48)
    check("entry 0 read through the fallback = TestQueue",
          e[:9] == b"TestQueue" and struct.unpack("<IIQ", e[32:48]) == (0x40, 8, BUF), e.hex())
    q.writel(a + 48 * 9 + 32, 0)
    w = q.events(cls="A", stream="lq")
    check("write through the fallback logged (sym=e9.e_sz)",
          bool(w) and w[-1]["kv"].get("sym") == "e9.e_sz", w[-1]["raw"] if w else "none")


def run(check, transcript):
    with ql.VivianQTest(transcript=transcript) as q:
        setup(q)
        d = Dev(q)
        mocks = sorted(e["kv"]["mod"] for e in q.events(cls="X", stream="model", event="mock"))
        print(f"   (mocks in this build: {mocks or 'none'})")
        check("hooks produce create-queue ap-queue pose lq-reply-len registered",
              {"produce", "create-queue", "ap-queue", "pose", "lq-reply-len"} <= d.hooks)
        table_section(q, d, check)
        produce_section(q, d, check)
        ap_section(q, d, check)
        pose_section(q, d, check)
        reset_section(q, d, check)
        fallback_section(q, d, check)
        q.flush()
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def pose_prop_run(check):
    print("== property pose-producer=on, slam-rate-hz=1000 (separate instance)")
    with ql.VivianQTest(transcript=f"{OUT}/qtest-lq-poseprop.transcript",
                        props={"pose-producer": True, "slam-rate-hz": 1000}) as q:
        setup(q)
        d = Dev(q)
        body = struct.pack("<II", 0x9002, 0) + b"SlamDataQueue".ljust(0x40, b"\0") + struct.pack("<I", 0x1000)
        trk(q, 0x23, 0x98, body, 0x98)
        va = int(q.events(stream="lq", event="lq", op="create", name="SlamDataQueue")[-1]["kv"]["addr"], 16) \
            if q.events(stream="lq", event="lq", op="create", name="SlamDataQueue") else 0x213C03000
        q.clock_step(5 * ql.MS)
        check("no START yet: no element", d.wr(va) == 3)
        trk(q, 0x0A, 0x18, struct.pack("<II", 3, 0))
        q.clock_step(5 * ql.MS)
        check("START + pose-producer=on at 1 kHz: 5 elements in 5 ms", d.wr(va) == 8, str(d.wr(va)))


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()
    digests = []
    for n in (1, 2):
        print(f"######## run {n}")
        digests.append(run(check, f"{OUT}/qtest-lq-{n}.transcript"))
        print(f"######## run {n}: transcript sha256 {digests[-1]}")
    check("two identical runs give byte-identical transcripts", digests[0] == digests[1])
    pose_prop_run(check)
    return check.summary("qtest-vivian-lq")


if __name__ == "__main__":
    sys.exit(main())
