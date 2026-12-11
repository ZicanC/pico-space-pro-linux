#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-ipc: kernel-free checks of the handshake and memory mode of vivian-ep.

The script plays the stock AP (p0-dep-copro_liteipc.md 1.5, 2.4, 3, 4.2, 4.3) against
device-spec 6 (vivian-ipc): link up + iATU reference windows + vector 13 unmasked ->
hs-delay -> request on (4,2) in register mode -> AP ring info on (2,2) (tx-ack 22) ->
hs-resp-delay -> response -> AP SEND=2 -> H4 -> hs-post-delay -> memory mode:
  * ring element format, indexes written in separate DMA calls, MSI 11+c, r written
    back after an AP->V doorbell, no tx-ack / SEND change in memory mode,
    V->AP messages queued from H2 until the post-delay is over, ring-full retry,
    (4,0) notify with coalescing, ring index corruption, ring header mismatch,
    hs-ap-still-reg pause, N9 trimming and N15 symbolisation (ap:ipcbuf, ap:lqbuf);
  * link down -> H0 (symbols dropped, new cycle restarts the handshake);
  * variants: resends (retry=K), early switch by SEND=0 (race 2, no response sent),
    H3 timeout, rejected ring info, resend exhaustion with small hs-retry, request
    skipped while (4,2) is busy, the 130 s hint, x-ipc-force-mem;
  * P3 (ref-a) B2a test hooks: x-ipc-hs-burst (armed / now), x-ipc-hs-reject, x-ipc-ring-w.

Usage (host): QEMU_VOLUME=<vol> python3 qemu/test/qtest-vivian-ipc.py
"""

import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/a/qtest"   # P3 qtest owner ref-a (was out/p1-dm-core)
HS = 0x2223130A
LQ = 0x22231308
ALL_MASKED = 0xFFFFFFFF
TXACK_RX_VECS = list(range(12, 29))       # liteipc request_irq: rx 12..19, tx-ack 20..28


def stock_iatu(q):
    for n in range(32):
        a = q.bar(0) + 0x5000 + n * 0x200 + 0x104
        v = q.readl(a)
        q.writel(a, v & ~(1 << 31))
        q.readl(a)
    for i, (bar, off, target, size) in enumerate(ql.IATU_REF):
        ib = q.bar(0) + 0x5000 + i * 0x200 + 0x100
        base, limit = q.bar(bar) + off, q.bar(bar) + off + size - 1
        for reg, val in ((0x08, base & 0xFFFFFFFF), (0x0C, base >> 32),
                         (0x14, target & 0xFFFFFFFF), (0x18, target >> 32)):
            q.writel(ib + reg, val)
        q.writel(ib, q.readl(ib) | (1 << 13))
        q.writel(ib + 0x10, limit & 0xFFFFFFFF)
        q.writel(ib + 0x20, limit >> 32)
        q.writel(ib + 4, q.readl(ib + 4) & ~(1 << 30))
        q.writel(ib + 4, q.readl(ib + 4) | (1 << 31))
        q.readl(ib + 4)


def bringup(q, high=True, ringbuf=True):
    """copro_pcie probe + liteipc domains online (stock order), returns the ring buffer."""
    q.enumerate()
    q.assign_bars(high=high)
    q.enable(mem=True, bme=True)
    q.msi_enable(mme=5, mask=ALL_MASKED)
    stock_iatu(q)
    buf = q.ipc_ringbuf_init() if ringbuf else None
    q.writel(q.mbox_addr(4, 0, "SEND"), 2)            # copro_ipc_clear_ack on (4,0)
    m = ALL_MASKED
    for v in TXACK_RX_VECS:                           # request_irq -> unmask
        m &= ~(1 << v)
    q.msi_set_mask(m)
    return buf


def ap_send_reg(q, dom, chan, words):
    send = q.mbox_addr(dom, chan, "SEND")
    assert q.readl(send) != 1, "channel busy"
    for i, w in enumerate(words):
        q.writel(q.mbox_addr(dom, chan, f"DR{i}"), w)
    q.writel(send, 1)


def ap_recv_reg(q, chan):
    w = [q.readl(q.mbox_addr(4, chan, f"DR{i}")) for i in range(7)]
    q.writel(q.mbox_addr(4, chan, "SEND"), 2)
    return w


def ring(buf, k):
    return buf + (k - 1) * 0x2000


def ap_send_mem(q, buf, chan, words):
    """__copro_ipc_xmit_mem: SEND=0, element at w, w+1, SEND=1 (ring 2c+1)."""
    r = ring(buf, 2 * chan + 1)
    w = q.readl(r + 0x10)
    q.writel(q.mbox_addr(2, chan, "SEND"), 0)
    q.memwrite(r + 0x40 + 32 * w, struct.pack(f"<{len(words)}I", *words))
    q.writel(r + 0x10, (w + 1) % 254)
    q.writel(q.mbox_addr(2, chan, "SEND"), 1)


def ap_recv_mem(q, buf, chan, nwords=7):
    """copro_ipc_mem_recv on ring 2c+2: all elements r..w, then r written back."""
    r = ring(buf, 2 * chan + 2)
    rd, wr, out = q.readl(r + 0x0C), q.readl(r + 0x10), []
    while rd != wr:
        out.append(list(struct.unpack("<7I", q.memread(r + 0x40 + 32 * rd, 28)))[:nwords])
        rd = (rd + 1) % 254
    q.writel(r + 0x0C, rd)
    return out


def hs_kv(q):
    return [e["kv"] for e in q.events(cls="S", stream="hs", event="hs")]


def handshake_ok(q, buf, check, tag=""):
    """Drive the normal handshake; returns True at H4 (post-delay not yet over)."""
    q.msi_clear()
    q.clock_step(499 * ql.MS)
    check(f"{tag}no request before hs-delay (500 ms after vector 13 unmask)",
          not q.events(stream="hs", event="hs"))
    q.clock_step(1 * ql.MS)
    check(f"{tag}request at +500 ms: 'S hs hs state=req retry=0', MSI 13",
          hs_kv(q) == [{"state": "req", "retry": "0"}] and q.msi_counts() == {13: 1},
          f"{hs_kv(q)} {q.msi_counts()}")
    req = ap_recv_reg(q, 2)
    check(f"{tag}request words {{0x2223130a, 0 x6}} in (4,2) DRs", req == [HS] + [0] * 6, str(req))
    ap_send_reg(q, 2, 2, [HS, 0xC000, buf & 0xFFFFFFFF, buf >> 32, 0xFE, 0x20])
    check(f"{tag}ring info: tx-ack MSI 22, SEND=2", q.msi_counts() == {13: 1, 22: 1} and
          q.readl(q.mbox_addr(2, 2, "SEND")) == 2, str(q.msi_counts()))
    ev = q.events(cls="S", stream=f"lipc.{HS:#010x}", event="ipc-tx")
    check(f"{tag}N15: ring info line symbolised w=[..,ap:ipcbuf.lo,ap:ipcbuf.hi,..]",
          ev and ev[-1]["kv"]["w"] == "[0x2223130a,0xc000,ap:ipcbuf.lo,ap:ipcbuf.hi,0xfe,0x20]"
          and ev[-1]["kv"]["n"] == "6", ev[-1]["raw"] if ev else "none")
    check(f"{tag}'S hs hs state=ringinfo base=ap:ipcbuf size=0xc000 n=0xfe esz=0x20 retry=0'",
          hs_kv(q)[-1] == {"state": "ringinfo", "base": "ap:ipcbuf", "size": "0xc000",
                           "n": "0xfe", "esz": "0x20", "retry": "0"}, str(hs_kv(q)[-1]))
    q.clock_step(9 * ql.MS)
    check(f"{tag}no response before hs-resp-delay", q.msi_counts().get(13) == 1)
    q.clock_step(1 * ql.MS)
    check(f"{tag}response at +10 ms: 'state=resp', MSI 13", hs_kv(q)[-1] == {"state": "resp"}
          and q.msi_counts().get(13) == 2)
    resp = ap_recv_reg(q, 2)
    check(f"{tag}response words {{0x2223130a, 0, ..}} (word 1 = 0: success)",
          resp == [HS] + [0] * 6, str(resp))
    last = hs_kv(q)[-1]
    check(f"{tag}AP SEND=2 on (4,2) -> 'state=done why=ack base=ap:ipcbuf'",
          last == {"state": "done", "why": "ack", "base": "ap:ipcbuf"}, str(last))
    return last.get("state") == "done"


def run_main(check, transcript):
    with ql.VivianQTest(transcript=transcript) as q:
        print("== normal handshake (stock AP order), 64-bit BARs")
        buf = bringup(q, high=True)
        # a header mismatch on ring 1 must be reported at H4 and ignored
        q.writel(ring(buf, 1) + 4, 0x80)
        handshake_ok(q, buf, check)
        check("X ipc-ring-hdr k=1 at H4 (handshake geometry still used)",
              bool(q.events(cls="X", event="ipc-ring-hdr", k=1)))
        q.writel(ring(buf, 1) + 4, 254)

        print("== post-delay queueing, then ring 6")
        q.msi_clear()
        check("x-ipc-v2a 2 (LiteQueue reply) during post-delay -> ok (queued)",
              q.hook("x-ipc-v2a 2 0x22231308 0 0 0 0x10000021") == "ok")
        check("nothing written to ring 6 during hs-post-delay",
              q.readl(ring(buf, 6) + 0x10) == 0 and q.msi_counts() == {})
        q.clock_step(999 * ql.MS)
        check("still nothing at +999 ms", q.readl(ring(buf, 6) + 0x10) == 0)
        q.clock_step(1 * ql.MS)
        check("post-delay over: 'S hs hs state=ready', ring 6 w=1, MSI 13",
              hs_kv(q)[-1] == {"state": "ready"} and q.readl(ring(buf, 6) + 0x10) == 1 and
              q.msi_counts() == {13: 1}, f"{hs_kv(q)[-1]} {q.msi_counts()}")
        got = ap_recv_mem(q, buf, 2)
        check("element = 7 words, unused 0", got == [[LQ, 0, 0, 0, 0x10000021, 0, 0]], str(got))
        ev = q.events(cls="S", stream=f"lipc.{LQ:#010x}", event="ipc-rx")
        check("'S lipc.0x22231308 ipc-rx d=4 c=2 mode=mem w=[..]'",
              ev and ev[-1]["kv"] == {"d": "4", "c": "2", "mode": "mem",
                                      "w": "[0x22231308,0x0,0x0,0x0,0x10000021]"},
              ev[-1]["raw"] if ev else "")
        check("x-ipc-state -> hs=done mem=1 ring=1", q.hook("x-ipc-state") == "hs=done mem=1 ring=1")

        print("== AP->V memory mode on (2,2)")
        q.msi_clear()
        lqbuf = 0x7DD00000
        ap_send_mem(q, buf, 2, [LQ, lqbuf, 0, 0x400, 0x800020])
        ev = q.events(cls="S", stream=f"lipc.{LQ:#010x}", event="ipc-tx")
        # P3 (ref-a): since the SERVICES merge vivian-lq handles 0x22231308 (spec 13.3):
        # no 'unhandled' key, and the AP-instance reply goes out on ring 6 with MSI 13.
        check("mem doorbell: 'ipc-tx mode=mem n=5' (N9 known length), ap:lqbuf symbolised",
              ev and ev[-1]["kv"] == {"d": "2", "c": "2", "mode": "mem", "n": "5",
                                      "w": "[0x22231308,ap:lqbuf.lo,ap:lqbuf.hi,0x400,0x800020]"},
              ev[-1]["raw"] if ev else "")
        check("r written back (ring 5 r=1), SEND stays 1, no tx-ack; LQ reply MSI 13 only",
              q.readl(ring(buf, 5) + 0x0C) == 1 and q.readl(q.mbox_addr(2, 2, "SEND")) == 1
              and q.msi_counts() == {13: 1}, str(q.msi_counts()))
        lqop = q.events(cls="S", stream="lq", event="lq")
        check("vivian-lq: 'S lq lq op=ap-instance addr=ap:lqbuf ... reply=0x10000021'",
              bool(lqop) and lqop[-1]["kv"].get("op") == "ap-instance" and
              lqop[-1]["kv"].get("addr") == "ap:lqbuf" and
              lqop[-1]["kv"].get("reply") == "0x10000021",
              lqop[-1]["raw"] if lqop else "none")
        got = ap_recv_mem(q, buf, 2)
        check("LQ AP-instance reply on ring 6 = {0x22231308,0,0,0,0x10000021,0,0}",
              got == [[LQ, 0, 0, 0, 0x10000021, 0, 0]], str(got))
        q.msi_clear()
        r5 = ring(buf, 5)
        w = q.readl(r5 + 0x10)
        q.writel(q.mbox_addr(2, 2, "SEND"), 0)
        for i in range(3):
            q.memwrite(r5 + 0x40 + 32 * ((w + i) % 254),
                       struct.pack("<7I", 0x22230100 + i, i, 0, 0, 0, 0, 0))
        q.writel(r5 + 0x10, (w + 3) % 254)
        q.writel(q.mbox_addr(2, 2, "SEND"), 1)
        ev = [e for e in q.events(cls="S", event="ipc-tx") if e["kv"].get("mode") == "mem"]
        check("one doorbell drains 3 elements (unknown id: n=7 len=?), no MSI",
              q.msi_counts() == {} and [e["stream"] for e in ev[-3:]] == ["lipc.0x22230100", "lipc.0x22230101",
                                                  "lipc.0x22230102"] and
              ev[-1]["kv"].get("len") == "?" and ev[-1]["kv"]["n"] == "7" and
              q.readl(r5 + 0x0C) == 4, str([e["raw"] for e in ev[-3:]]))
        q.writel(q.mbox_addr(2, 1, "SEND"), 1)          # no SEND=0 first
        check("(2,1) doorbell without SEND=0 in H4 -> register mode + X ipc-reg-after-mem",
              bool(q.events(cls="X", event="ipc-reg-after-mem", d=2, c=1)) and
              q.msi_counts() == {21: 1}, str(q.msi_counts()))

        print("== ring full retry on (4,1)")
        q.msi_clear()
        r4 = ring(buf, 4)
        q.writel(r4 + 0x0C, 2)                          # AP r=2 with model w=0: 1 slot left
        check("first message fits", q.hook("x-ipc-v2a 1 0x22131309 1") == "ok" and
              q.readl(r4 + 0x10) == 1)
        check("second: ring full -> queued (w stays 1)", q.hook("x-ipc-v2a 1 0x22131309 2")
              == "ok" and q.readl(r4 + 0x10) == 1)
        q.clock_step(5 * ql.MS)
        check("still full after 5 ms of 1 ms retries", q.readl(r4 + 0x10) == 1)
        q.writel(r4 + 0x0C, 3)
        q.clock_step(1 * ql.MS)
        check("AP advanced r -> queued element written within 1 ms (w=2, MSI 12 x2)",
              q.readl(r4 + 0x10) == 2 and q.msi_counts() == {12: 2}, str(q.msi_counts()))
        q.writel(r4 + 0x0C, 2)

        print("== (4,0) notify and coalescing (spec 9.5)")
        r2 = ring(buf, 2)
        q.msi_mask(11, False)                           # copro_virtio request_irq(11)
        # With the VIRTIO layer merged, unmasking 11 releases the 0xa55 element
        # (a55-gate=vec11) and vivian-rsc runs its own MSI-11 timers; so the
        # checks attribute ring writes and MSIs to each hook call through the
        # transcript lines between 'hook' and 'hook-done' (hooks run synchronously).
        q.clock_step(1 * ql.MS)
        ap_recv_mem(q, buf, 0, nwords=1)
        q.clock_step(50 * ql.MS)
        w0 = q.readl(r2 + 0x10)
        nxt = lambda k: (w0 + k) % 254                  # noqa: E731

        def notify(args):
            reply = q.hook(f"x-ipc-notify {args}")
            ev = [ql.parse_line(x) for x in q.transcript_lines()]
            start = max(i for i, e in enumerate(ev) if e and e["event"] == "hook"
                        and e["kv"].get("cmd") == "x-ipc-notify")
            inside = ev[start:]
            rx = [e["kv"]["w"] for e in inside if e["event"] == "ipc-rx"]
            msi = sum(1 for e in inside if e["event"] == "msi" and e["kv"].get("v") == "11")
            return reply, rx, msi

        got = notify("0xa55 0")
        check("x-ipc-notify 0xa55 -> one ring 2 element w=[0xa55], one MSI 11",
              got == ("ok", ["[0xa55]"], 1) and q.readl(r2 + 0x10) == nxt(1), str(got))
        check("ipc-rx on stream ipc.d4c0", bool(q.events(cls="S", stream="ipc.d4c0",
                                                         event="ipc-rx", w="[0xa55]")))
        q.writel(r2 + 0x0C, nxt(1))                     # consumed
        got = [notify("1 1"), notify("1 1")]
        check("coalesce: same unconsumed word -> 2nd call writes nothing, sends no MSI",
              got == [("ok", ["[0x1]"], 1), ("ok", [], 0)] and q.readl(r2 + 0x10) == nxt(2),
              str(got))
        q.clock_step(2000 * ql.MS)
        got = notify("1 1")
        check("older than 2 s -> only the MSI is re-sent", got == ("ok", [], 1) and
              q.readl(r2 + 0x10) == nxt(2), str(got))
        got = notify("2 1")
        check("different word -> new element", got == ("ok", ["[0x2]"], 1) and
              q.readl(r2 + 0x10) == nxt(3), str(got))
        q.writel(r2 + 0x0C, nxt(3))
        got = notify("2 1")
        check("consumed -> same word written again", got == ("ok", ["[0x2]"], 1) and
              q.readl(r2 + 0x10) == nxt(4), str(got))
        q.writel(r2 + 0x0C, nxt(4))

        print("== race 3: AP still in register mode (spurious SEND=2 on (4,2))")
        q.msi_clear()
        q.writel(q.mbox_addr(4, 2, "SEND"), 2)
        check("X hs-ap-still-reg c=2", bool(q.events(cls="X", event="hs-ap-still-reg", c=2)))
        q.hook("x-ipc-v2a 2 0x22231308 0 0 0 0x10000021")
        w6 = q.readl(ring(buf, 6) + 0x10)
        q.clock_step(999 * ql.MS)
        check("(4,2) paused for hs-post-delay", q.readl(ring(buf, 6) + 0x10) == w6 and
              q.msi_counts() == {})
        q.clock_step(1 * ql.MS)
        check("pause over -> written", q.readl(ring(buf, 6) + 0x10) == (w6 + 1) % 254 and
              q.msi_counts() == {13: 1})

        print("== ring index corruption")
        r3 = ring(buf, 3)
        q.writel(q.mbox_addr(2, 1, "SEND"), 0)
        q.writel(r3 + 0x10, 300)
        q.writel(q.mbox_addr(2, 1, "SEND"), 1)
        check("w >= n -> X ipc-ring-idx k=3 w=0x12c", bool(q.events(cls="X", event="ipc-ring-idx",
                                                                     k=3, w="0x12c")))
        n_tx = len(q.events(event="ipc-tx"))
        q.writel(r3 + 0x10, 1)
        q.writel(q.mbox_addr(2, 1, "SEND"), 0)
        q.writel(q.mbox_addr(2, 1, "SEND"), 1)
        check("ring 3 stays dead for the rest of the cycle", len(q.events(event="ipc-tx")) == n_tx)

        print("== unexpected handshake message in H4")
        q.hook("x-ipc-a2v 2 2 0x2223130a 0xc000 1 0 0xfe 0x20")
        check("X hs-unexpected state=done", bool(q.events(cls="X", event="hs-unexpected",
                                                          state="done")))

        print("== link down -> H0, new cycle restarts the handshake")
        q.enable(mem=True, bme=False)
        check("'S hs hs state=idle why=link'", hs_kv(q)[-1] == {"state": "idle", "why": "link"})
        check("x-ipc-state -> hs=idle mem=0 ring=0", q.hook("x-ipc-state") == "hs=idle mem=0 ring=0")
        q.enable(mem=True, bme=True)
        n_req = len([k for k in hs_kv(q) if k.get("state") == "req"])
        q.clock_step(500 * ql.MS)
        reqs = [k for k in hs_kv(q) if k.get("state") == "req"]
        check("cycle 2: request 500 ms after link up (vector 13 already unmasked)",
              len(reqs) == n_req + 1, str(hs_kv(q)[-2:]))
        ap_recv_reg(q, 2)
        buf2 = q.ipc_ringbuf_init()
        ap_send_reg(q, 2, 2, [HS, 0xC000, buf2 & 0xFFFFFFFF, buf2 >> 32, 0xFE, 0x20])
        check("cycle 2 ring info symbolised again (new ap:ipcbuf)",
              hs_kv(q)[-1].get("base") == "ap:ipcbuf")
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def run_variants(check, transcript):
    print("== variants")
    with ql.VivianQTest(transcript=transcript) as q:
        print("-- resends, then early switch by SEND=0 (race 2), 32-bit BARs")
        buf = bringup(q, high=False)
        q.clock_step(500 * ql.MS)
        ap_recv_reg(q, 2)
        q.clock_step(2000 * ql.MS)
        ap_recv_reg(q, 2)
        q.clock_step(2000 * ql.MS)
        ap_recv_reg(q, 2)
        reqs = [k["retry"] for k in hs_kv(q) if k["state"] == "req"]
        check("no ring info -> resent every hs-retry (retry=0,1,2)", reqs == ["0", "1", "2"],
              str(reqs))
        ap_send_reg(q, 2, 2, [HS, 0xC000, buf, 0, 0xFE, 0x20])
        check("ringinfo carries retry=2", hs_kv(q)[-1].get("retry") == "2")
        q.clock_step(5 * ql.MS)
        q.msi_clear()
        q.writel(q.mbox_addr(2, 0, "SEND"), 0)           # AP already switched
        check("SEND=0 in H2 -> 'state=done why=send0 early=1'",
              hs_kv(q)[-1] == {"state": "done", "why": "send0", "early": "1",
                               "base": "ap:ipcbuf"}, str(hs_kv(q)[-1]))
        q.clock_step(20 * ql.MS)
        check("response never sent after the early switch (no MSI 13)",
              13 not in q.msi_counts() and
              not [k for k in hs_kv(q) if k.get("state") == "resp"])
        q.clock_step(4000 * ql.MS)
        check("no further requests after ring info",
              [k["retry"] for k in hs_kv(q) if k["state"] == "req"] == ["0", "1", "2"])

    with ql.VivianQTest(transcript=transcript + ".b") as q:
        print("-- H3 timeout, link cycle, rejected ring info")
        buf = bringup(q)
        q.clock_step(500 * ql.MS)
        ap_recv_reg(q, 2)
        ap_send_reg(q, 2, 2, [HS, 0xC000, buf, 0, 0xFE, 0x20])
        q.clock_step(10 * ql.MS)                          # response in flight, never acked
        q.clock_step(999 * ql.MS)
        check("no H4 before hs-resp-timeout", hs_kv(q)[-1] == {"state": "resp"})
        q.clock_step(1 * ql.MS)
        check("hs-resp-timeout -> 'state=done why=timeout'",
              hs_kv(q)[-1] == {"state": "done", "why": "timeout", "base": "ap:ipcbuf"})
        q.enable(mem=True, bme=False)
        q.enable(mem=True, bme=True)
        q.writel(q.mbox_addr(4, 2, "SEND"), 2)            # free (4,2)
        q.clock_step(500 * ql.MS)
        ap_recv_reg(q, 2)
        q.msi_clear()
        ap_send_reg(q, 2, 2, [HS, 0x8000, buf, 0, 0xFE, 0x20])
        check("bad size 0x8000 -> X hs-bad-ringinfo, 'state=failed why=bad-ringinfo'",
              bool(q.events(cls="X", event="hs-bad-ringinfo")) and
              hs_kv(q)[-1] == {"state": "failed", "why": "bad-ringinfo"}, str(hs_kv(q)[-1]))
        rej = ap_recv_reg(q, 2)
        check("reject {0x2223130a, 1} sent on (4,2)", rej == [HS, 1, 0, 0, 0, 0, 0] and
              q.msi_counts() == {22: 1, 13: 1}, f"{rej} {q.msi_counts()}")
        check("X hs-failed why=bad-ringinfo", bool(q.events(cls="X", event="hs-failed",
                                                            why="bad-ringinfo")))

    with ql.VivianQTest(transcript=transcript + ".c",
                        props={"hs-retry": 10, "hs-retry-max": 3}) as q:
        print("-- resend exhaustion (hs-retry=10 hs-retry-max=3), skipped while busy")
        bringup(q)
        check("hs-retry below 2 s accepted with 'X model config'",
              bool(q.events(cls="X", stream="model", event="config")))
        q.clock_step(500 * ql.MS)
        ap_recv_reg(q, 2)                                 # AP acks the first only
        q.clock_step(10 * ql.MS)
        q.clock_step(10 * ql.MS)
        sk = q.events(cls="X", event="hs-req-skipped")
        check("second resend skipped while (4,2) still holds the first resend",
              len(sk) == 1 and sk[0]["kv"] == {"retry": "2", "pending": "1"},
              str([e["raw"] for e in sk]))
        q.clock_step(10 * ql.MS)
        q.clock_step(10 * ql.MS)
        check("after 3 resends: X hs-no-ringinfo retry=3, 'state=failed why=no-ringinfo'",
              bool(q.events(cls="X", event="hs-no-ringinfo", retry=3)) and
              hs_kv(q)[-1] == {"state": "failed", "why": "no-ringinfo"}, str(hs_kv(q)[-2:]))

    with ql.VivianQTest(transcript=transcript + ".d") as q:
        print("-- default resend budget and the 130 s hint")
        bringup(q)
        for _ in range(140):
            q.clock_step(1000 * ql.MS)
            if q.readl(q.mbox_addr(4, 2, "SEND")) == 1:
                ap_recv_reg(q, 2)
        reqs = [k for k in hs_kv(q) if k["state"] == "req"]
        check("61 requests (retry 0..60) at 2 s intervals", len(reqs) == 61 and
              reqs[-1]["retry"] == "60", str(len(reqs)))
        check("H5 at 120.5 s, hint at 130.5 s",
              hs_kv(q)[-1] == {"state": "failed", "why": "no-ringinfo"} and
              bool(q.events(cls="X", event="hs-no-ringinfo", hint="ap-replay?")))

    with ql.VivianQTest(transcript=transcript + ".e") as q:
        print("-- x-ipc-force-mem (layer-test contract)")
        q.enumerate()
        q.assign_bars()
        q.enable(mem=True, bme=True)
        check("force-mem without link -> no-link", q.hook("x-ipc-force-mem 0x41000000") == "no-link")
        q.msi_enable(mme=5, mask=0)
        buf = q.ipc_ringbuf_init()
        check("x-ipc-force-mem <buf> -> ok", q.hook(f"x-ipc-force-mem {buf:#x}") == "ok")
        check("'state=done forced=1 base=ap:ipcbuf' then 'state=ready'",
              hs_kv(q) == [{"state": "done", "forced": "1", "base": "ap:ipcbuf"},
                           {"state": "ready"}], str(hs_kv(q)))
        q.msi_clear()
        w0 = q.readl(ring(buf, 2) + 0x10)
        q.hook("x-ipc-notify 0xa55")
        check("notify works immediately (ring 2 w+1, MSI 11)",
              q.readl(ring(buf, 2) + 0x10) == w0 + 1 and q.msi_counts().get(11) == 1)
    with ql.VivianQTest(transcript=transcript + ".f") as q:
        print("-- P3 B2a hooks: x-ipc-hs-burst, x-ipc-hs-reject, x-ipc-ring-w")
        check("hook usage errors",
              q.hook("x-ipc-hs-burst 1").startswith("usage") and
              q.hook("x-ipc-hs-burst 17").startswith("usage") and
              q.hook("x-ipc-hs-burst 3 later").startswith("usage") and
              q.hook("x-ipc-ring-w 3 1").startswith("usage") and
              q.hook("x-ipc-hs-reject maybe").startswith("usage"), q.hook_reply())
        check("x-ipc-ring-w without a ring -> no-ring", q.hook("x-ipc-ring-w 0 5") == "no-ring")
        check("x-ipc-hs-burst 3 now without link -> no-link",
              q.hook("x-ipc-hs-burst 3 now") == "no-link")
        check("x-ipc-hs-burst 3 (armed) -> ok", q.hook("x-ipc-hs-burst 3") == "ok")
        check("x-ipc-hs-reject (armed) -> ok", q.hook("x-ipc-hs-reject") == "ok")
        buf = bringup(q)
        q.msi_clear()
        q.clock_step(500 * ql.MS)
        check("burst: 'S hs hs state=req retry=0 burst=3', first copy on (4,2), MSI 13",
              hs_kv(q) == [{"state": "req", "retry": "0", "burst": "3"}] and
              q.msi_counts() == {13: 1}, f"{hs_kv(q)} {q.msi_counts()}")
        got = [ap_recv_reg(q, 2) for _ in range(3)]
        check("3 identical requests back-to-back, each right after SEND=2 (MSI 13 x3)",
              got == [[HS] + [0] * 6] * 3 and q.msi_counts() == {13: 3} and
              q.readl(q.mbox_addr(4, 2, "SEND")) == 2, f"{got} {q.msi_counts()}")
        q.clock_step(2000 * ql.MS)
        check("burst is one-shot: the resend is a single request (retry=1)",
              hs_kv(q)[-1] == {"state": "req", "retry": "1"} and
              ap_recv_reg(q, 2) == [HS] + [0] * 6 and
              q.readl(q.mbox_addr(4, 2, "SEND")) == 2, str(hs_kv(q)[-1]))
        q.msi_clear()
        ap_send_reg(q, 2, 2, [HS, 0xC000, buf & 0xFFFFFFFF, buf >> 32, 0xFE, 0x20])
        check("valid ring info accepted first ('state=ringinfo')",
              hs_kv(q)[-1].get("state") == "ringinfo")
        q.clock_step(10 * ql.MS)
        check("reject armed: after hs-resp-delay 'state=resp reject=1' then "
              "'state=failed why=reject-hook'",
              hs_kv(q)[-2:] == [{"state": "resp", "reject": "1"},
                                {"state": "failed", "why": "reject-hook"}], str(hs_kv(q)[-2:]))
        rej = ap_recv_reg(q, 2)
        check("reject {0x2223130a, 1} on (4,2), X hs-failed why=reject-hook",
              rej == [HS, 1, 0, 0, 0, 0, 0] and q.msi_counts() == {22: 1, 13: 1} and
              bool(q.events(cls="X", event="hs-failed", why="reject-hook")),
              f"{rej} {q.msi_counts()}")
        check("x-ipc-ring-w in H5 -> no-ring", q.hook("x-ipc-ring-w 0 5") == "no-ring")
        q.enable(mem=True, bme=False)                     # new link cycle: reject consumed
        q.enable(mem=True, bme=True)
        q.clock_step(500 * ql.MS)
        ap_recv_reg(q, 2)
        ap_send_reg(q, 2, 2, [HS, 0xC000, buf & 0xFFFFFFFF, buf >> 32, 0xFE, 0x20])
        q.clock_step(10 * ql.MS)
        resp = ap_recv_reg(q, 2)
        check("reject is one-shot: cycle 2 response {0x2223130a, 0} -> 'state=done why=ack'",
              resp == [HS] + [0] * 6 and
              hs_kv(q)[-1] == {"state": "done", "why": "ack", "base": "ap:ipcbuf"},
              f"{resp} {hs_kv(q)[-1]}")
        q.clock_step(1000 * ql.MS)
        q.msi_clear()
        r = q.hook("x-ipc-ring-w 1 0x1ff")
        check("x-ipc-ring-w 1 0x1ff -> 'ok model-w=0x0', ring 4 w=0x1ff, MSI 12",
              r == "ok model-w=0x0" and q.readl(ring(buf, 4) + 0x10) == 0x1FF and
              q.msi_counts() == {12: 1}, f"{r} {q.msi_counts()}")
        check("the model keeps its own index: next (4,1) message at slot 0, w=1",
              q.hook("x-ipc-v2a 1 0x22131309 1") == "ok" and
              q.readl(ring(buf, 4) + 0x10) == 1)
        q.msi_clear()
        check("x-ipc-hs-burst 2 now in H4 -> ok, 'S hs hs-inject n=2 state=done'",
              q.hook("x-ipc-hs-burst 2 now") == "ok" and
              bool(q.events(cls="S", stream="hs", event="hs-inject", n=2, state="done")))
        got = [ap_recv_reg(q, 2) for _ in range(2)]
        check("2 injected requests delivered in register mode on (4,2) (MSI 13 x2)",
              got == [[HS] + [0] * 6] * 2 and q.msi_counts() == {13: 2},
              f"{got} {q.msi_counts()}")
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()
    d = []
    for n in (1, 2):
        print(f"######## run {n}")
        d.append((run_main(check, f"{OUT}/qtest-ipc-{n}.transcript"),
                  run_variants(check, f"{OUT}/qtest-ipc-var-{n}.transcript")))
        print(f"######## run {n}: sha256 {[x[:16] for x in d[-1]]}")
    check("two runs give byte-identical transcripts", d[0] == d[1])
    return check.summary("QTEST-VIVIAN-IPC")


if __name__ == "__main__":
    sys.exit(main())
