#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-skel: kernel-free checks of the P1 interface skeleton of vivian-ep.

Demonstrates qtestlib and verifies what the interfaces phase implemented for real:
PCI identity, BAR assignment, transcript v2 format (+ coalescing), the MSI sending
rules of device-spec section 1 (drop / model-side pending / deferred delivery,
never msi_notify on a masked vector), link state + cycles, the hook dispatcher
(QMP 'hook' property, scenario file, command vocabulary), link-down / link-up,
no stub module left (no "unimplemented" line), and run-to-run determinism.

Usage (host): python3 qemu/test/qtest-skel.py [--mock-rpmsg]
  QEMU_VOLUME selects the build volume (default psl-stageb-qemu).
  --mock-rpmsg: the build links mock/vivian-rpmsg-mock.c instead of vivian-rpmsg.c
  (private-overlay workflow check); adds the mock's x-rpmsg-* hook checks.
"""

import hashlib
import os
import sys

# P3 (ref-a): CORE's adapted copy (qemu/wip/core/qtest-skel.py) adopted after the P1
# merge: the stub-phase checks of BAR0/BAR4 raw logging are replaced by the implemented
# vivian-dw / vivian-mbox behaviour, the help check accepts additional x- words, and the
# SERVICES stub checks ('produce' -> unimplemented) now expect the implemented service.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/a/qtest"   # P3 qtest owner ref-a
SCENARIO = f"{OUT}/qtest-skel.scenario"
MOCK_RPMSG = "--mock-rpmsg" in sys.argv[1:]
EXPECTED_HOOKS = sorted(
    "a55-gate ap-queue call create-queue echo heartbeat help ipc-stall link-down "
    "link-up lq-reply-len msi-test ns-query-raw pose produce state suspend "
    "sensor-burst sensor-emit sensor-fault sensor-state tsync "              # stage B8
    "frame eyes vst ".split()                                              # stage B11/B13/B12
    + ["replay"]                                                     # M4 replay
    + ["live", "preview"]                                            # M5.6 live input, preview console
    + ["x-ipc-a2v", "x-ipc-force-mem", "x-ipc-notify", "x-ipc-state", "x-ipc-v2a"]
    + (["x-rpmsg-a2v", "x-rpmsg-v2a-last"] if MOCK_RPMSG else []))


def mock_rpmsg_section(q, check):
    print("== rpmsg mock (private overlay build)")
    check("mock announced in the transcript",
          bool(q.events(cls="X", stream="model", event="mock", mod="vivian-rpmsg")))
    name = b"brpc_tracking_svr\0"
    frame = bytes([0x21]) + bytes(7) + name            # LiteRPC: seqno, rsv[7], data
    r = q.hook(f"x-rpmsg-a2v 0x400 0x0 {frame.hex()}")
    check("inject AP->V frame to V addr 0: no endpoint yet (services are stubs) -> drop",
          r == "drop", r)
    ev = q.events(stream="rpmsg.v0x0", event="rpmsg", dir="a2v")
    check("canonical a2v line: src=ape#1 dst=0x0 raw=0x400 drop=1",
          len(ev) == 1 and ev[0]["kv"].get("src") == "ape#1" and
          ev[0]["kv"].get("dst") == "0x0" and ev[0]["kv"].get("raw") == "0x400" and
          ev[0]["kv"].get("drop") == "1" and ev[0]["kv"].get("data") == frame.hex(),
          ev[0]["raw"] if ev else "none")
    check("no V->AP frame yet", q.hook("x-rpmsg-v2a-last") == "none")


def run(check, transcript):
    os.makedirs(OUT, exist_ok=True)
    with open(SCENARIO, "w") as f:
        f.write("# <virtual ms> <command>\n50 echo scenario-hello\n60 nosuchcmd x\n")

    with ql.VivianQTest(transcript=transcript, props={"scenario": SCENARIO}) as q:
        print("== identity / capabilities")
        info = q.enumerate()
        check("IDs 1e93:100b", (info["vendor"], info["device"]) == (0x1E93, 0x100B))
        check("subsystem 1e93:0000", (info["subsys_vendor"], info["subsys"]) == (0x1E93, 0))
        check("class 0x0b4000 rev 0", info["class"] == 0x0B4000 and info["rev"] == 0)
        check("interrupt pin 0 (no INTx)", info["int_pin"] == 0)
        check("capability chain PM@0x40 MSI@0x50 PCIe@0x70",
              info["caps"] == {0x01: 0x40, 0x05: 0x50, 0x10: 0x70}, str(info["caps"]))
        check("MSI: 32 vectors, 64-bit, per-vector mask (msgctl 0x018a)",
              info["msi_ctrl"] == 0x018A, hex(info["msi_ctrl"]))

        print("== transcript v2 basics")
        lines = q.transcript_lines()
        head = [" ".join(l.split(" ")[1:]) for l in lines[:3]]
        if MOCK_RPMSG:
            check("mock announced first", head[0] == "X model mock mod=vivian-rpmsg", head[0])
            head = head[1:]
        check("realize then reset: 'S hook scenario lines=2', 'S pci reset'",
              head[:2] == ["S hook scenario lines=2", "S pci reset"], str(lines[:3]))
        hdr = open(transcript).readline()
        check("v2 header", hdr.startswith("# vivian-ep transcript v2:"), hdr.strip())
        check("no cfg lines by default (transcript-config=off)",
              not q.events(stream="cfg"))

        print("== hooks before link-up")
        check("help lists the full command vocabulary (other layers may add x- words)",
              set(EXPECTED_HOOKS) <= set(q.hook("help").split()) and
              all(w in EXPECTED_HOOKS or w.startswith("x-") for w in q.hook("help").split()),
              q.hook_reply())
        check("echo through QMP", q.hook("echo a b  c") == "a b  c")
        check("unknown command", q.hook("frobnicate 1") == "unknown")
        check("msi-test while link down -> 'ok 0'", q.hook("msi-test") == "ok 0")
        check("produce on the reset-time TestQueue -> 'ok 3' (vivian-lq implemented)",
              q.hook("produce TestQueue 3") == "ok 3", q.hook_reply())
        check("no 'X model unimplemented' line from any module (no stubs left)",
              not q.events(cls="X", stream="model", event="unimplemented"),
              str([e["raw"] for e in q.events(cls="X", stream="model", event="unimplemented")]))
        check("state -> unsupported", q.hook("state 2 1") == "unsupported")

        print("== BARs, CORE register logging, read coalescing")
        bars = q.assign_bars()
        q.enable(mem=True, bme=False)
        check("pci-cmd mem=1 bme=0 logged", bool(q.events(stream="pci", event="pci-cmd",
                                                          mem=1, bme=0)))
        for _ in range(3):
            v = q.readl(bars[0] + 0x5104)
        q.writel(bars[0] + 0x8020, 1)
        check("iATU CTRL2 reads its reset value 0", v == 0)
        acc = q.events(cls="A", stream="iatu")
        check("3 identical reads coalesced into one line x3 (iatu+0x104 sym=ib0.CTRL2)",
              len(acc) >= 1 and acc[0]["event"] == "R" and acc[0]["off"] == 0x104
              and acc[0]["count"] == 3 and acc[0]["kv"].get("sym") == "ib0.CTRL2",
              str([a["raw"] for a in acc]))
        mb = q.events(cls="A", stream="ipc.d4c0")
        check("write logged with 2*size digits (A ipc.d4c0 W mbx+0x20 4 0x00000001)",
              mb and " W mbx+0x20 4 0x00000001 sym=c0.SEND" in mb[-1]["raw"],
              mb[-1]["raw"] if mb else "none")
        check("dw and mbox are not stubs any more",
              not q.events(event="unimplemented", mod="vivian-dw") and
              not q.events(event="unimplemented", mod="vivian-mbox"))
        r = q.readq(bars[4] + 0x6500170)
        q.flush()                       # the read is held back by coalescing until now
        check("BAR4 access without iATU window: all-ones + 'A iatu R bar4+0x6500170' + iatu-miss",
              r == 0xFFFFFFFFFFFFFFFF and
              any(a["off"] == 0x6500170 and a["size"] == 8 and a["space"] == "bar4"
                  for a in q.events(cls="A", stream="iatu")) and
              bool(q.events(cls="X", event="iatu-miss", bar=4, off="0x6500170")))

        print("== MSI rules (device-spec 1, 6.5)")
        q.enable(mem=True, bme=True)
        q.msi_enable(mme=5, mask=0xFFFFFFFF & ~(1 << 3))      # only vector 3 unmasked
        up = q.events(stream="pci", event="link", state="up")
        check("link up, cycle 1 (mem+bme+msi)", len(up) == 1 and up[0]["kv"]["cycle"] == "1")
        check("msi-cfg logged with v2m symbol",
              bool(q.events(stream="pci", event="msi-cfg", en=1, mme=5)))
        check("msi-mask events on stream pci.mask",
              len(q.events(stream="pci.mask", event="msi-mask")) == 31)
        q.msi_clear()
        check("msi-test 3 -> ok 1", q.hook("msi-test 3") == "ok 1")
        check("vector 3 delivered exactly once", q.msi_counts() == {3: 1}, str(q.msi_counts()))
        check("'D pci msi v=3' logged", bool(q.events(cls="D", event="msi", v=3)))

        q.msi_clear()
        q.hook("msi-test 13")
        check("masked vector 13 not delivered", q.msi_counts() == {}, str(q.msi_counts()))
        check("'msi v=13 pending=1' logged", bool(q.events(event="msi", v=13, pending=1)))
        check("QEMU pending register untouched (model latch)", q.msi_qemu_pending() == 0,
              hex(q.msi_qemu_pending()))
        q.msi_mask(13, False)
        check("unmask 13 -> delivered once (deferred)", q.msi_counts() == {13: 1},
              str(q.msi_counts()))
        check("'msi v=13 deferred=1' logged", bool(q.events(event="msi", v=13, deferred=1)))

        q.msi_clear()
        n = q.hook("msi-test")
        got = q.msi_counts()
        check("msi-test (all): 32 submitted", n == "ok 32", n)
        check("only unmasked vectors 3 and 13 delivered", got == {3: 1, 13: 1}, str(got))
        check("30 others latched pending", len(q.events(event="msi", pending=1)) == 1 + 30)

        # MME=2 (4 vectors): v >= 4 dropped, never an assert in msi_notify
        q.msi_enable(mme=2, mask=0xFFFFFFFF)                # keep everything masked
        q.msi_clear()
        q.hook("msi-test 5")
        check("v=5 with MME=2 -> X msi-drop why=mme",
              bool(q.events(cls="X", event="msi-drop", v=5, why="mme")))
        q.msi_set_mask(0)
        delivered = q.msi_counts()
        check("unmask with MME=2: only pending vectors 0..2 delivered (>= 4 stay latched)",
              delivered == {0: 1, 1: 1, 2: 1}, str(delivered))

        print("== link down clears pending; cycles")
        q.msi_enable(mme=5, mask=1 << 14)
        q.msi_clear()
        q.hook("msi-test 14")
        q.enable(mem=True, bme=False)                       # link down
        check("link down on BME clear",
              bool(q.events(stream="pci", event="link", state="down")))
        check("pending 14 dropped 'msi v=14 deferred-drop why=link'",
              any(e["args"] == ["deferred-drop"] for e in q.events(event="msi", v=14,
                                                                   why="link")))
        q.enable(mem=True, bme=True)
        q.msi_mask(14, False)
        check("no delivery of the dropped vector after re-enable", 14 not in q.msi_counts())
        ups = q.events(stream="pci", event="link", state="up")
        check("second link-up is cycle 2", ups[-1]["kv"]["cycle"] == "2", ups[-1]["raw"])

        print("== link-down / link-up hooks")
        check("link-down -> ok", q.hook("link-down") == "ok")
        check("BAR0 reads all-ones while link down", q.readl(bars[0]) == 0xFFFFFFFF)
        check("BAR4 8-byte read all-ones", q.readq(bars[4]) == 0xFFFFFFFFFFFFFFFF)
        check("msi-test refused while link down", q.hook("msi-test 3") == "ok 0")
        q.hook("link-up")
        check("link stays down after link-up until config re-enable",
              q.events(stream="pci", event="link")[-1]["kv"]["state"] == "down")
        check("link-down-access counted", bool(q.events(cls="X", event="link-down-access", n=2)))
        q.enable(mem=True, bme=False)
        q.enable(mem=True, bme=True)
        last = q.events(stream="pci", event="link")[-1]
        check("re-enable after link-up -> cycle 3", last["kv"] == {"state": "up", "cycle": "3"},
              last["raw"])
        check("BAR0 decodes again (dbi+0x0 reads 0)", q.readl(bars[0]) == 0)

        print("== scenario file (virtual time)")
        check("virtual time still 0 (qtest: only clock_step moves it)", q.now() == 0)
        q.clock_set(70 * ql.MS)
        sc = q.events(stream="hook", event="hook", src="scenario")
        check("scenario lines ran at virtual time", [e["kv"]["cmd"] for e in sc] ==
              ["echo", "nosuchcmd"], str([e["raw"] for e in sc]))
        done = q.events(stream="hook", event="hook-done", src="scenario")
        check("scenario replies logged", [e["kv"]["reply"] for e in done] ==
              ["scenario-hello", "unknown"], str([e["raw"] for e in done]))

        if MOCK_RPMSG:
            mock_rpmsg_section(q, check)

        print("== AP-side helpers (layouts from device-spec 3.3, 5, 6.2, 9.1)")
        check("vring layout num 0x200 align 0x10: avail 0x2000, used 0x2410",
              ql.VivianQTest.vring_layout() == {"desc": 0, "avail": 0x2000, "used": 0x2410,
                                                "size": 0x3416})
        check("mailbox registers: (4,2).SEND = BAR0+0x80a0, (2,1).DR0 = BAR2+0x1064",
              q.mbox_reg(4, 2, "SEND") == (0, 0x80A0) and q.mbox_reg(2, 1, "DR0") == (2, 0x1064))
        check("resource table V:0x2_1250_0000 -> BAR4+0x6500000",
              q.bar_of_v(ql.V_RSC_A55) == bars[4] + 0x6500000)
        ring = q.ipc_ringbuf_init()
        check("IPC ring buffer header (ring 6: n=254 esz=32)",
              q.readl(ring + q.ring_of(6) + 4) == 254 and q.readl(ring + q.ring_of(6) + 8) == 32)
        q.iatu_program_reference(regions=[8])
        q.flush()
        w = [e for e in q.events(cls="A", stream="iatu") if e["event"] == "W"
             and 8 * 0x200 + 0x100 <= e["off"] < 9 * 0x200]
        check("iatu_program_reference(8): 8 register writes, CTRL2 last = 0x80000000",
              len(w) == 8 and w[-1]["off"] == 8 * 0x200 + 0x104 and
              w[-1]["value"] == 0x80000000, str([hex(e["off"]) for e in w]))
        c = q.events(cls="S", stream="iatu", event="iatu-commit")
        check("... one commit r=8 ref=ok, no iatu-ready (only 1 of 9 windows)",
              len(c) == 1 and c[0]["kv"].get("r") == "8" and c[0]["kv"].get("ref") == "ok"
              and not q.events(event="iatu-ready"), str([e["raw"] for e in c]))

        print("== guest RAM allocator / memory access")
        a = q.alloc(0x3000)
        q.memwrite(a + 0x10, b"\x11\x22\x33\x44")
        check("alloc/memwrite/memread/readl", q.readl(a + 0x10) == 0x44332211 and
              q.memread(a + 0x10, 2) == b"\x11\x22")
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def main():
    check = ql.Checker()
    digests = []
    for n in (1, 2):
        print(f"######## run {n}")
        tag = "-mock" if MOCK_RPMSG else ""
        digests.append(run(check, f"{OUT}/qtest-skel{tag}-{n}.transcript"))
        print(f"######## run {n}: transcript sha256 {digests[-1]}")
    check("two identical runs give byte-identical transcripts", digests[0] == digests[1])
    return check.summary("QTEST-SKEL")


if __name__ == "__main__":
    sys.exit(main())
