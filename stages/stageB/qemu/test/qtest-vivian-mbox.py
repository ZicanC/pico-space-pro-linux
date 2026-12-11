#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-mbox: kernel-free checks of the PL320 register mode of vivian-ep.

Covers device-spec 5 (vivian-mbox), the routing/logging side of 7 (vivian-ipc,
register mode) and the MSI rules of 1 / 6.5 as they apply to mailbox MSIs:
  * AP->V register mode on domains 1/2/3/5 (BAR2 through the reference iATU
    windows): DR0..DR6 + SEND=1 -> SEND=2, tx-ack MSI 26+c / 20+c / 23+c (none on
    domain 5), "S lipc.<id> ipc-tx ... mode=reg n=<DRs written>" (N9),
    unhandled ids flagged, built-in log+ack ids, SEND=0 store, other SEND values,
    ipc-stall on/off, a masked tx-ack vector latched and delivered on unmask;
  * V->AP register mode on domain 4 (BAR0+0x8000): DRs + SEND=1 + MSI 11+c,
    one message in flight until the AP writes SEND=2, ipc-ack / spurious acks,
    ipc-rx-stuck after 1 s, msg_id/channel check, FIFO overflow, suspend hook
    (0x22131309 on (4,1), MSI 12), link down drops the FIFO and clears a SEND
    left at 1;
  * raw kick channel (2,0): bad kick words flagged.

Usage (host): QEMU_VOLUME=<vol> python3 qemu/test/qtest-vivian-mbox.py
"""

import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/a/qtest"   # P3 qtest owner ref-a (was out/p1-dm-core)
TXACK = {1: 26, 2: 20, 3: 23, 5: None}


def setup(q, mask=1 << 13):
    """Vector 13 stays masked: the handshake trigger (spec 6.6) never arms here."""
    q.enumerate()
    q.assign_bars(high=False)
    q.enable(mem=True, bme=True)
    q.msi_enable(mme=5, mask=mask)
    q.iatu_program_reference()


def ap_send(q, dom, chan, words):
    """AP register-mode send (p0-dep-copro_liteipc 3.1): SEND != 1, DRs, SEND = 1."""
    send = q.mbox_addr(dom, chan, "SEND")
    busy = q.readl(send) == 1
    for i, w in enumerate(words):
        q.writel(q.mbox_addr(dom, chan, f"DR{i}"), w)
    q.writel(send, 1)
    return busy


def ap_recv(q, chan, ack=True):
    """AP rx handler on (4,chan): read 7 DRs, then SEND = 2."""
    w = [q.readl(q.mbox_addr(4, chan, f"DR{i}")) for i in range(7)]
    if ack:
        q.writel(q.mbox_addr(4, chan, "SEND"), 2)
    return w


def run(check, transcript):
    with ql.VivianQTest(transcript=transcript) as q:
        setup(q)
        print("== AP->V register mode, domains 1/2/3/5")
        for dom in (1, 2, 3, 5):
            for chan in range(3):
                if dom == 2 and chan == 0:
                    continue                      # raw kick channel, below
                q.msi_clear()
                msg_id = (dom << 28) | (chan << 24) | (2 << 20) | 0x3F00 | (dom * 16 + chan)
                busy = ap_send(q, dom, chan, [msg_id, 0x11, 0x22])
                send = q.readl(q.mbox_addr(dom, chan, "SEND"))
                got = q.msi_counts()
                want = {TXACK[dom] + chan: 1} if TXACK[dom] is not None else {}
                check(f"({dom},{chan}): SEND 1 -> 2, tx-ack {want or 'none'}",
                      not busy and send == 2 and got == want, f"send={send} msi={got}")
                ev = q.events(cls="S", event="ipc-tx", stream=f"lipc.{msg_id:#010x}")
                check(f"({dom},{chan}): 'S lipc.{msg_id:#010x} ipc-tx d={dom} c={chan} mode=reg n=3 "
                      f"w=[..] unhandled=1'",
                      len(ev) == 1 and ev[0]["kv"] == {
                          "d": str(dom), "c": str(chan), "mode": "reg", "n": "3",
                          "w": f"[{msg_id:#x},0x11,0x22]", "unhandled": "1"},
                      ev[0]["raw"] if ev else "none")
        a = [x for x in q.events(cls="A", event="W") if x["space"] == "plc.scp"]
        check("domain 1 accesses: 'A ipc.d1c<c> W plc.scp+0x.. sym=c<c>.DR0/SEND'",
              a and a[0]["stream"] == "ipc.d1c0" and a[0]["kv"]["sym"] == "c0.DR0" and
              a[3]["kv"]["sym"] == "c0.SEND", str([x["raw"] for x in a[:4]]))

        print("== N9: only the DRs written since the last doorbell")
        q.writel(q.mbox_addr(1, 1, "DR0"), 0x10630F02)
        q.writel(q.mbox_addr(1, 1, "SEND"), 1)
        ev = q.events(cls="S", event="ipc-tx", stream="lipc.0x10630f02")
        check("stale DR1/DR2 not listed (n=1)", ev and ev[-1]["kv"]["n"] == "1" and
              ev[-1]["kv"]["w"] == "[0x10630f02]", ev[-1]["raw"] if ev else "none")

        print("== built-in log+ack ids, x-ipc-a2v")
        ap_send(q, 2, 2, [0x2213130D, 1, 0, 0, 0, 0, 0])
        ev = q.events(cls="S", event="ipc-tx", stream="lipc.0x2213130d")
        check("0x2213130d handled (no unhandled=1), n=7", ev and "unhandled" not in ev[-1]["kv"]
              and ev[-1]["kv"]["n"] == "7", ev[-1]["raw"] if ev else "none")
        ap_send(q, 2, 2, [0x2223130C, 1, 0xBDE00000, 0, 0x600000, 0, 0])
        ev = q.events(cls="S", event="ipc-tx", stream="lipc.0x2223130c")
        check("0x2223130c address words symbolised (ap:?k.lo,ap:?k.hi)",
              ev and ev[-1]["kv"]["w"].startswith("[0x2223130c,0x1,ap:?") and
              ".lo,ap:?" in ev[-1]["kv"]["w"], ev[-1]["raw"] if ev else "none")
        check("x-ipc-a2v routes without SEND/tx-ack: unknown -> 'unhandled'",
              q.hook("x-ipc-a2v 3 1 0x30530705 7") == "unhandled")
        check("x-ipc-a2v 0x2213130d -> 'ok'", q.hook("x-ipc-a2v 2 2 0x2213130d 1") == "ok")
        last = q.events(cls="S", event="ipc-tx")[-1]
        check("x-ipc-a2v logs mode=reg with the given words",
              last["kv"] == {"d": "2", "c": "2", "mode": "reg", "n": "2",
                             "w": "[0x2213130d,0x1]"}, last["raw"])

        print("== raw kick channel (2,0)")
        q.msi_clear()
        ap_send(q, 2, 0, [5])
        check("kick word 5 -> X kick-bad, tx-ack 20 still sent",
              bool(q.events(cls="X", stream="ipc.d2c0", event="kick-bad", w="0x5")) and
              q.msi_counts() == {20: 1}, str(q.msi_counts()))
        check("kick logged on stream ipc.d2c0", bool(q.events(cls="S", stream="ipc.d2c0",
                                                              event="ipc-tx", n="1")))

        print("== SEND=0 / unexpected values / stall")
        q.msi_clear()
        q.writel(q.mbox_addr(3, 0, "SEND"), 0)
        check("SEND=0: stored, nothing sent", q.readl(q.mbox_addr(3, 0, "SEND")) == 0 and
              q.msi_counts() == {})
        q.writel(q.mbox_addr(3, 0, "SEND"), 5)
        check("SEND=5: stored, X ipc-unexpected-send",
              q.readl(q.mbox_addr(3, 0, "SEND")) == 5 and
              bool(q.events(cls="X", event="ipc-unexpected-send", d=3, c=0, v="0x5")))
        check("ipc-stall on", q.hook("ipc-stall on") == "ok")
        n_tx = len(q.events(event="ipc-tx"))
        ap_send(q, 3, 2, [0x33300001])
        check("stalled doorbell: SEND stays 1, no tx-ack, no delivery, S ipc-stalled",
              q.readl(q.mbox_addr(3, 2, "SEND")) == 1 and q.msi_counts() == {} and
              len(q.events(event="ipc-tx")) == n_tx and
              bool(q.events(cls="S", stream="ipc.d3c2", event="ipc-stalled")))
        check("ipc-stall off", q.hook("ipc-stall off") == "ok")
        # P3 (ref-a) model choice: a doorbell swallowed by the stall is delivered at
        # 'ipc-stall off' while its SEND is still 1 (vivian-mbox.h)
        check("P3: stall off delivers the swallowed (3,2) doorbell: S ipc-stall-resume, "
              "SEND=2, tx-ack 25, ipc-tx",
              bool(q.events(cls="S", stream="ipc.d3c2", event="ipc-stall-resume", d=3, c=2))
              and q.readl(q.mbox_addr(3, 2, "SEND")) == 2 and q.msi_counts() == {25: 1} and
              len(q.events(event="ipc-tx")) == n_tx + 1 and
              q.events(event="ipc-tx")[-1]["kv"].get("w") == "[0x33300001]",
              f"{q.msi_counts()} {q.events(event='ipc-tx')[-1]['raw']}")
        check("ipc-stall bad arg -> usage", q.hook("ipc-stall maybe").startswith("usage"))
        q.msi_clear()
        busy = ap_send(q, 3, 1, [0x33100002])
        check("after stall off: doorbell answered again (SEND=2, MSI 24)",
              not busy and q.readl(q.mbox_addr(3, 1, "SEND")) == 2 and q.msi_counts() == {24: 1})
        q.hook("ipc-stall on")
        q.msi_clear()
        n_res = len(q.events(event="ipc-stall-resume"))
        ap_send(q, 3, 0, [0x33000003])
        q.writel(q.mbox_addr(3, 0, "SEND"), 0)            # AP gave up and cleared SEND
        q.hook("ipc-stall off")
        check("P3: stalled doorbell whose SEND was cleared by the AP is not delivered",
              len(q.events(event="ipc-stall-resume")) == n_res and q.msi_counts() == {} and
              q.readl(q.mbox_addr(3, 0, "SEND")) == 0, str(q.msi_counts()))

        print("== masked tx-ack vector (spec 6.5 latch)")
        q.msi_clear()
        q.msi_mask(21, True)
        ap_send(q, 2, 1, [0x22131300])
        check("masked 21: not delivered, 'D pci msi v=21 pending=1'",
              q.msi_counts() == {} and bool(q.events(cls="D", event="msi", v=21, pending=1)))
        check("QEMU pending register untouched", q.msi_qemu_pending() == 0)
        q.msi_mask(21, False)
        check("unmask 21 -> delivered once, 'deferred=1'",
              q.msi_counts() == {21: 1} and bool(q.events(event="msi", v=21, deferred=1)))

        print("== V->AP register mode, domain 4")
        q.msi_clear()
        check("x-ipc-v2a 1 0x22131309 -> ok", q.hook("x-ipc-v2a 1 0x22131309 0xa") == "ok")
        check("first message: SEND=1, MSI 12 once", q.readl(q.mbox_addr(4, 1, "SEND")) == 1
              and q.msi_counts() == {12: 1}, str(q.msi_counts()))
        ev = q.events(cls="S", event="ipc-rx", stream="lipc.0x22131309")
        check("'S lipc.0x22131309 ipc-rx d=4 c=1 mode=reg w=[0x22131309,0xa]'",
              ev and ev[-1]["kv"] == {"d": "4", "c": "1", "mode": "reg",
                                      "w": "[0x22131309,0xa]"}, ev[-1]["raw"] if ev else "")
        check("second message queued behind the first",
              q.hook("x-ipc-v2a 1 0x22131309 0xb") == "ok" and q.msi_counts() == {12: 1})
        w = ap_recv(q, 1, ack=False)
        check("DRs hold the first message, unused words 0", w == [0x22131309, 0xA, 0, 0, 0, 0, 0],
              str(w))
        q.clock_step(999 * ql.MS)
        check("no ipc-rx-stuck before 1 s", not q.events(cls="X", event="ipc-rx-stuck"))
        q.clock_step(2 * ql.MS)
        check("X ipc-rx-stuck d=4 c=1 after 1 s (once)",
              len(q.events(cls="X", stream="ipc.d4c1", event="ipc-rx-stuck")) == 1)
        q.clock_step(2000 * ql.MS)
        check("still once", len(q.events(cls="X", event="ipc-rx-stuck")) == 1)
        q.writel(q.mbox_addr(4, 1, "SEND"), 2)
        second = ap_recv(q, 1)
        check("AP SEND=2 -> 'S ipc.d4c1 ipc-ack d=4 c=1', next message sent (MSI 12 again)",
              bool(q.events(cls="S", stream="ipc.d4c1", event="ipc-ack", d=4, c=1)) and
              q.msi_counts() == {12: 2} and second[1] == 0xB, f"{q.msi_counts()} {second}")
        q.writel(q.mbox_addr(4, 1, "SEND"), 2)
        sp = q.events(cls="S", stream="ipc.d4c1", event="ipc-ack")
        check("SEND=2 with nothing in flight -> spurious=1", sp[-1]["kv"].get("spurious") == "1",
              sp[-1]["raw"])
        q.writel(q.mbox_addr(4, 0, "SEND"), 2)            # liteipc domain-4 online
        check("(4,0) online ack -> 'ipc-ack d=4 c=0 spurious=1'",
              bool(q.events(cls="S", stream="ipc.d4c0", event="ipc-ack", spurious=1)))
        r = q.hook("x-ipc-v2a 3 0x22231308 1")
        check("msg_id [23:20] != chan -> err -22 + X ipc-msgid-chan",
              r == "err -22" and bool(q.events(cls="X", event="ipc-msgid-chan")), r)
        q.writel(q.bar(0) + 0x8000 + 3 * 0x40 + 0x04, 0x80000000)   # (4,3).DSET store
        q.writel(q.bar(0) + 0x8000 + 0x300, 0x12345678)              # past channel 8
        check("domain-4 store registers", q.readl(q.bar(0) + 0x8000 + 3 * 0x40 + 0x04) ==
              0x80000000 and q.readl(q.bar(0) + 0x8300) == 0x12345678)
        q.msi_clear()
        replies = [q.hook(f"x-ipc-v2a 5 0x22531300 {i}") for i in range(66)]
        check("FIFO depth 64 (+1 in flight): the 66th -> err -28, X ipc-txq-overflow",
              replies[:65] == ["ok"] * 65 and replies[65] == "err -28" and
              bool(q.events(cls="X", event="ipc-txq-overflow", d=4, c=5)), str(replies[-3:]))

        print("== suspend hook")
        q.msi_clear()
        check("suspend -> ok", q.hook("suspend") == "ok")
        check("'S pm pm op=suspend-req' + 0x22131309 on (4,1) in register mode",
              bool(q.events(cls="S", stream="pm", event="pm", op="suspend-req")) and
              q.events(cls="S", event="ipc-rx")[-1]["kv"]["w"] == "[0x22131309,0x0,0x0,0x0,0x0,"
              "0x0,0x0]" and q.msi_counts() == {12: 1}, str(q.msi_counts()))

        print("== link down drops V->AP state, clears a SEND left at 1")
        q.hook("ipc-stall on")
        ap_send(q, 1, 2, [0x12300001])                    # SEND left at 1
        q.enable(mem=True, bme=False)                     # link cycle while stalled
        q.enable(mem=True, bme=True)
        n_res = len(q.events(event="ipc-stall-resume"))
        q.hook("ipc-stall off")
        check("P3: the stall doorbell pending at link down is dropped (no resume)",
              len(q.events(event="ipc-stall-resume")) == n_res)
        q.msi_clear()
        q.writel(q.mbox_addr(4, 5, "SEND"), 2)            # old in-flight message
        check("after the link cycle the (4,5) FIFO is gone (ack is spurious, no MSI)",
              q.events(cls="S", stream="ipc.d4c5", event="ipc-ack")[-1]["kv"].get("spurious")
              == "1" and q.msi_counts() == {})
        check("AP->V SEND left at 1 reads 0 in the new cycle",
              q.readl(q.mbox_addr(1, 2, "SEND")) == 0)
        check("x-ipc-v2a while link down -> err -11",
              (q.enable(mem=True, bme=False) or q.hook("x-ipc-v2a 1 0x22131309")) == "err -11")
        q.enable(mem=True, bme=True)
        check("no model diagnostics besides the expected ones",
              {e["event"] for e in q.events(cls="X")} <=
              {"kick-bad", "ipc-unexpected-send", "ipc-rx-stuck", "ipc-msgid-chan",
               "ipc-txq-overflow", "dma-outside-iova"},
              str({e["event"] for e in q.events(cls="X")}))
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()
    d = []
    for n in (1, 2):
        print(f"######## run {n}")
        d.append(run(check, f"{OUT}/qtest-mbox-{n}.transcript"))
        print(f"######## run {n}: transcript sha256 {d[-1]}")
    check("two runs give byte-identical transcripts", d[0] == d[1])
    return check.summary("QTEST-VIVIAN-MBOX")


if __name__ == "__main__":
    sys.exit(main())
