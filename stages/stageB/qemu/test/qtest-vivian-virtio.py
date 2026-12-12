#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-virtio - VIRTIO layer of vivian-ep (device-spec 8, 9, 10) with the
test playing the AP: resource table through BAR4, the 0xa55 gate and rules, the
virtio status sequence, vring/buffer registration, vq1 consumption, vq0 delivery,
notifications through ring 2 + MSI 11, rpmsg routing and the V->AP pending queue,
link cycles, and run-to-run determinism.

Dependencies on the CORE layer are used only through their documented contracts:
x-ipc-force-mem (jump to memory mode), the A55 PL320 doorbell on BAR2 for kicks
(memory-mode ring 1, spec 5.3 / 6.3), ring 2 + MSI 11 for notifications
(vivian_ipc_notify), BAR4 -> V translation of the resource table. In the VIRTIO
private overlay these come from qemu/wip/virtio/overlay/hw/misc/vivian/mock/core-*.c;
on the integrated device from the real CORE modules.

Usage (host):  [QEMU_VOLUME=psl-stageb-qemu-virtio] python3 qemu/test/qtest-vivian-virtio.py
               [--kick=ring|hook] [--out DIR]
  --kick=ring (default): AP kicks = SEND 0, ring-1 element, w+1, SEND 1 (BAR2+0x1020)
  --kick=hook: AP kicks through the CORE test hook "x-ipc-a2v 2 0 <word>"
"""

import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

KICK = "hook" if "--kick=hook" in sys.argv[1:] else "ring"
OUT = "/stageb/out/p3/a/qtest"   # P3 qtest owner ref-a (was qemu/wip/virtio/out)
for i, a in enumerate(sys.argv[1:]):
    if a == "--out" and i + 2 < len(sys.argv):
        OUT = sys.argv[i + 2]

RSC_OFF = 0x6500000                 # BAR4 offset of region 15
NUM, ALIGN = 0x200, 0x10
LAY = ql.VivianQTest.vring_layout(NUM, ALIGN)
RING2, RING1 = 0x2000, 0x0000       # memory-mode rings in the 0xc000 buffer
N_RING = 254
VRING_DESC_F_NEXT, VRING_DESC_F_WRITE = 1, 2

TEMPLATE_CHANS = [("rpmsg-tty-channel", 0x401, 0x402), ("brpc_server", 0x403, 0x404),
                  ("brpc_client", 0x405, 0x406), ("rpmsg_chrdev:A55", 0x407, 0x408)]
DT_CHANS = [("rpmsg-tty-channel", 0x401, 0x402), ("brpc_server", 0x405, 0x406),
            ("brpc_client", 0x403, 0x404), ("rpmsg_chrdev:A55", 0x408, 0x407)]


class AP:
    """The AP side: resource table accessors, IPC rings, vrings (stock write order,
    p0-dep-copro_virtio.md section 8)."""

    def __init__(self, q):
        self.q = q
        self.rb = None
        self.ring = {}
        self.bufs = None
        self.tx_k = 0                       # next tx buffer / vq1 head
        self.vq1_avail = 0
        self.vq0_avail = 0
        self.vq0_used_seen = 0
        self.repost = True

    # ---- resource table
    def t(self, off):
        return self.q.bar(4) + RSC_OFF + off

    def rd(self, off, size=4):
        return self.q.read(size, self.t(off))

    def wr(self, off, size, val):
        self.q.write(size, self.t(off), val)

    def status(self, v):
        self.rd(0x170, 1)                   # stock: read-modify-write of the byte
        self.wr(0x170, 1, v)

    # ---- IPC memory mode
    def force_mem(self):
        self.rb = self.q.ipc_ringbuf_init()
        return self.q.hook(f"x-ipc-force-mem {self.rb:#x}")

    def r2(self, field):
        return self.q.readl(self.rb + RING2 + {"r": 0x0C, "w": 0x10}[field])

    def r2_elem(self, i):
        return self.q.readl(self.rb + RING2 + 0x40 + 32 * i)

    def r2_consume(self):
        """Drain ring 2 like copro_ipc_mem_recv: returns the first words."""
        r, w = self.r2("r"), self.r2("w")
        words = []
        while r != w:
            words.append(self.r2_elem(r))
            r = (r + 1) % N_RING
        self.q.writel(self.rb + RING2 + 0x0C, r)
        return words

    def kick(self, word):
        if KICK == "hook":
            return self.q.hook(f"x-ipc-a2v 2 0 {word:#x}")
        q, base = self.q, self.rb + RING1
        send = q.mbox_addr(2, 0, "SEND")
        w = q.readl(base + 0x10)
        q.writel(send, 0)
        q.memwrite(base + 0x40 + 32 * w, struct.pack("<I", word))
        q.writel(base + 0x10, (w + 1) % N_RING)
        q.writel(send, 1)
        return "ok"

    # ---- virtio bring-up (stock order)
    def setup_rings(self):
        q = self.q
        for i in (0, 1):
            self.ring[i] = q.alloc(0x4000, align=0x1000)
            self.wr(0x198 + 0x20 * i, 8, NUM | (ALIGN << 32))   # one 8-byte store
            self.wr(0x180 + 0x20 * i, 8, self.ring[i])
        self.vq0_avail = self.vq1_avail = self.vq0_used_seen = 0
        self.tx_k = 0

    def post_rx(self, count):
        """Post rx buffers 0..count-1 on vq0 (desc i = bufs + i*0x400, WRITE)."""
        q, r0 = self.q, self.ring[0]
        desc = b"".join(struct.pack("<QIHH", self.bufs + i * 0x400, 0x400,
                                    VRING_DESC_F_WRITE, i + 1) for i in range(count))
        q.memwrite(r0 + LAY["desc"], desc)
        q.memwrite(r0 + LAY["avail"] + 4, b"".join(struct.pack("<H", i)
                                                   for i in range(count)))
        self.vq0_avail = count
        q.writew(r0 + LAY["avail"] + 2, count)

    def driver_ok(self, rx_count=256):
        self.bufs = self.q.alloc(0x80000, align=0x1000)
        self.post_rx(rx_count)
        self.q.writew(self.ring[1] + LAY["avail"], 1)      # disable_cb(vq1)
        self.wr(0x1D8, 4, 0x80000)
        self.wr(0x1C0, 8, self.bufs)
        self.status(7)

    # ---- data path
    def send(self, src, dst, payload, flags=0, addr=None, length=None, hlen=None):
        """Queue one AP->V message on vq1 (no kick). Returns the head."""
        q, r1 = self.q, self.ring[1]
        head = self.tx_k % 256
        self.tx_k += 1
        a = self.bufs + 0x40000 + head * 0x400 if addr is None else addr
        msg = struct.pack("<IIIHH", src, dst, 0, len(payload) if hlen is None else hlen,
                          0) + payload
        if addr is None:
            q.memwrite(a, msg)
        q.memwrite(r1 + LAY["desc"] + 16 * head,
                   struct.pack("<QIHH", a, len(msg) if length is None else length, flags,
                               (head + 1) % 256))
        q.writew(r1 + LAY["avail"] + 4 + 2 * (self.vq1_avail % NUM), head)
        self.vq1_avail += 1
        q.writew(r1 + LAY["avail"] + 2, self.vq1_avail & 0xFFFF)
        return head

    def used(self, i):
        q, ring = self.q, self.ring[i]
        idx = q.readw(ring + LAY["used"] + 2)
        return idx

    def used_elem(self, i, k):
        e = self.q.memread(self.ring[i] + LAY["used"] + 4 + 8 * (k % NUM), 8)
        return struct.unpack("<II", e)

    def recv(self):
        """Collect vq0 used buffers: [(src, dst, rsv, flags, payload, used_len)]."""
        q, out = self.q, []
        idx = self.used(0)
        while self.vq0_used_seen != idx:
            head, ulen = self.used_elem(0, self.vq0_used_seen)
            self.vq0_used_seen = (self.vq0_used_seen + 1) & 0xFFFF
            addr = struct.unpack("<Q", q.memread(self.ring[0] + 16 * head, 8))[0]
            hdr = q.memread(addr, 16)
            src, dst, rsv, ln, fl = struct.unpack("<IIIHH", hdr)
            out.append((src, dst, rsv, fl, q.memread(addr + 16, ln) if ln else b"", ulen,
                        head))
            if self.repost:
                q.writew(self.ring[0] + LAY["avail"] + 4 + 2 * (self.vq0_avail % NUM), head)
                self.vq0_avail += 1
                q.writew(self.ring[0] + LAY["avail"] + 2, self.vq0_avail & 0xFFFF)
        return out


def ev(qt, **kw):
    return qt.events(**kw)


def run(check, transcript):
    os.makedirs(OUT, exist_ok=True)
    with ql.VivianQTest(transcript=transcript) as q:
        ap = AP(q)
        print("== hooks registered by the VIRTIO layer")
        hooks = q.hook("help").split()
        check("help lists a55-gate and the x-rpmsg-* hooks",
              all(h in hooks for h in ("a55-gate", "x-rpmsg-a2v", "x-rpmsg-v2a-last",
                                       "x-rpmsg-v2a", "x-rpmsg-echo")), " ".join(hooks))
        check("a55-gate query -> vec11 (default)", q.hook("a55-gate") == "vec11")
        check("published at QEMU reset (cycle 0)",
              bool(ev(q, stream="rsc", event="rsc-publish", cycle=0, chans="template")))

        print("== link cycle 1: template (device-spec 8.2)")
        q.enumerate()
        q.assign_bars(high=True)
        q.enable(mem=True, bme=True)
        q.msi_enable(mme=5, mask=0xFFFFFFFF)
        q.iatu_program_reference()
        check("rsc-publish at the start of cycle 1",
              bool(ev(q, stream="rsc", event="rsc-publish", cycle=1)))
        check("cvdev_cnt = 1, chan_num = 4 (32-bit)", ap.rd(0x000) == 1 and ap.rd(0x008) == 4)
        check("shm_phys / shm_size (64-bit)",
              ap.rd(0x010, 8) == 0x212502000 and ap.rd(0x018, 8) == 0xFFE000)
        check("peer_domain 4, peer_ipc_ep/tx/rx 0",
              [ap.rd(o) for o in (0x20, 0x24, 0x28, 0x2C)] == [4, 0, 0, 0])
        ok = True
        for i, (name, src, dst) in enumerate(TEMPLATE_CHANS):
            base = 0x30 + 0x28 * i
            raw = bytes(ap.rd(base + j, 1) for j in range(32))     # byte loads (ldrb)
            ok &= raw == name.encode().ljust(32, b"\0")
            ok &= ap.rd(base + 0x20) == src and ap.rd(base + 0x24) == dst
        check("4 channels: names NUL-padded to 32 bytes, template src/dst", ok)
        check("status 0, num 0x200, align 0x10",
              ap.rd(0x170, 1) == 0 and ap.rd(0x174) == NUM and ap.rd(0x178) == ALIGN)
        check("0x180..0x1ff zero (vrings, bufs, brpc shm)",
              all(ap.rd(o, 8) == 0 for o in range(0x180, 0x200, 8)))
        check("0x200..0x1fff zero (sampled)",
              all(ap.rd(o, 8) == 0 for o in range(0x200, 0x2000, 0x1F8)))
        q.flush()
        check("access lines carry field names (num, chan3.name+0x5, shm_phys)",
              bool([a for a in ev(q, cls="A", stream="rsc") if a["off"] == 0x174 and
                    a["kv"].get("sym") == "num"]) and
              bool([a for a in ev(q, cls="A", stream="rsc") if a["off"] == 0xAD and
                    a["kv"].get("sym") == "chan3.name+0x5"]) and
              bool([a for a in ev(q, cls="A", stream="rsc") if a["off"] == 0x10 and
                    a["size"] == 8 and a["kv"].get("sym") == "shm_phys"]))
        ap.wr(0x1000, 8, 0x1122334455667788)
        check("plain storage: 8-byte write reads back as 8/4/2/1-byte loads",
              ap.rd(0x1000, 8) == 0x1122334455667788 and ap.rd(0x1004) == 0x11223344 and
              ap.rd(0x1002, 2) == 0x5566 and ap.rd(0x1007, 1) == 0x11)
        v = ap.rd(0x1001, 4)
        q.flush()
        split = [(a["off"], a["size"]) for a in ev(q, cls="A", stream="rsc")
                 if 0x1001 <= a["off"] < 0x1005 and a["event"] == "R"][-3:]
        # Through an iATU alias the table sees the unaligned access itself (X line);
        # through a BAR fallback MMIO (aligned-only ops) the memory core splits it first.
        check("unaligned 4-byte load = 0x44556677 (flagged X rsc-unaligned, or split by "
              "the memory core into aligned pieces before the table)",
              v == 0x44556677 and
              (bool(ev(q, cls="X", event="rsc-unaligned", off="0x1001")) or
               split == [(0x1001, 1), (0x1002, 2), (0x1004, 1)]), f"{v:#x} {split}")
        ap.wr(0x1000, 8, 0)

        print("== 0xa55, gate vec11 (device-spec 8.5)")
        check("x-ipc-force-mem -> ok", ap.force_mem() == "ok")
        q.msi_clear()
        q.clock_step(100 * ql.MS)
        check("memory mode but vector 11 masked: no 0xa55 yet",
              ap.r2("w") == 0 and not ev(q, stream="rsc", event="a55"))
        q.msi_mask(11, False)                       # copro_virtio requests MSI 11
        check("unmask 11 -> exactly one ring-2 element {0xa55}, w = 1",
              ap.r2("w") == 1 and ap.r2_elem(0) == 0xA55)
        check("MSI 11 delivered once", q.msi_counts() == {11: 1}, str(q.msi_counts()))
        check("'S rsc a55 state=sent path=irq'",
              bool(ev(q, cls="S", stream="rsc", event="a55", state="sent", path="irq")))
        q.clock_step(2100 * ql.MS)
        check("not consumed after 2 s: MSI 11 re-sent, no new element",
              q.msi_counts() == {11: 2} and ap.r2("w") == 1, str(q.msi_counts()))
        check("'a55 state=msi-retry n=1'",
              bool(ev(q, stream="rsc", event="a55", state="msi-retry", n=1)))
        words = ap.r2_consume()                     # rsc_tbl_ready_work reads 1 element
        q.msi_mask(11, True)                        # msi_free(11) before the table parse
        check("AP reads 0xa55 from ring 2", words == [0xA55], str(words))
        ap.rd(0x000)                                # table parse starts
        check("'a55 state=consumed path=irq' before the next table access",
              bool(ev(q, stream="rsc", event="a55", state="consumed", path="irq")))
        q.msi_clear()
        q.clock_step(4500 * ql.MS)
        check("quiet window: no MSI 11, no retry, no ring-2 write for 4.5 s",
              q.msi_counts() == {} and ap.r2("w") == 1 and
              not ev(q, stream="rsc", event="a55", state="msi-retry", n=2), str(q.msi_counts()))
        q.msi_mask(11, False)
        q.msi_mask(11, True)
        check("second unmask in the same cycle: no second 0xa55 (rule 6)",
              ap.r2("w") == 1 and len(ev(q, stream="rsc", event="a55", state="sent")) == 1)

        print("== virtio status sequence and vring registration (device-spec 8.3)")
        ap.status(0)
        ap.status(1)
        ap.status(3)
        st = [(e["kv"]["from"], e["kv"]["to"]) for e in ev(q, stream="rsc", event="vdev-status")]
        check("vdev-status 0->0, 0->1, 1->3", st == [("0x0", "0x0"), ("0x0", "0x1"),
                                                      ("0x1", "0x3")], str(st))
        check("status 0 logged as vdev-reset", len(ev(q, stream="rsc", event="vdev-reset")) == 1)
        ap.setup_rings()
        q.flush()
        acc = [a for a in ev(q, cls="A", stream="rsc") if a["event"] == "W"]
        w180 = [a for a in acc if a["off"] == 0x180]
        w198 = [a for a in acc if a["off"] == 0x198]
        check("8-byte store at 0x198 decoded as vring0.num,vring0.align",
              bool(w198) and w198[0]["size"] == 8 and
              w198[0]["kv"].get("sym") == "vring0.num,vring0.align", str(w198[:1]))
        check("vring0.dma write symbolized val=ap:vring0 (registered before the line, N15)",
              bool(w180) and w180[0]["kv"].get("val") == "ap:vring0", str(w180[:1]))
        vs = [(e["kv"]["q"], e["kv"]["ring"], e["kv"]["num"], e["kv"]["align"])
              for e in ev(q, stream="rsc", event="vq-setup")]
        check("vq-setup q=0/1 ring=ap:vring0/1 num=0x200 align=0x10",
              vs == [("0", "ap:vring0", "0x200", "0x10"), ("1", "ap:vring1", "0x200", "0x10")],
              str(vs))
        check("no X vq-geom for the template geometry", not ev(q, cls="X", event="vq-geom"))
        ap.driver_ok()
        q.flush()
        rdy = ev(q, stream="rsc", event="vdev-ready")
        check("DRIVER_OK -> 'vdev-ready bufs=ap:rpmsgbuf len=0x80000 num=0x200 align=0x10'",
              len(rdy) == 1 and rdy[0]["kv"] == {"bufs": "ap:rpmsgbuf", "len": "0x80000",
                                                 "num": "0x200", "align": "0x10"},
              str(rdy))
        wb = [a for a in ev(q, cls="A", stream="rsc") if a["event"] == "W" and a["off"] == 0x1C0]
        check("bufs_dma write val=ap:rpmsgbuf[0] (slot symbol, N3)", bool(wb) and
              wb[0]["kv"].get("val") == "ap:rpmsgbuf[0]", str(wb[:1]))
        check("status reads back 7 (the model never writes 0x170)", ap.rd(0x170, 1) == 7)
        check("no X vdev-status-seq / vdev-incomplete in the stock sequence",
              not ev(q, cls="X", event="vdev-status-seq") and
              not ev(q, cls="X", event="vdev-incomplete"))
        q.msi_mask(11, False)                       # master_work: a55_rx_vq_intr
        q.msi_clear()
        check(f"first kick vq0 (kick={KICK}) -> ok", ap.kick(1) == "ok")
        check("'S vq0 kick q=0', nothing to deliver",
              bool(ev(q, stream="vq0", event="kick", q=0)) and ap.used(0) == 0)

        print("== AP -> V through vq1 (device-spec 9.3, 10)")
        ap.r2_consume()
        h = ap.send(0x400, 0x404, b"hello")
        ap.kick(2)
        check("vq1 used: idx 1, {id=head, len=16+5}",
              ap.used(1) == 1 and ap.used_elem(1, 0) == (h, 21), str(ap.used_elem(1, 0)))
        e = ev(q, stream="rpmsg.v0x404", event="rpmsg", dir="a2v")
        check("dst 0x404 (rsc channel, no listener) -> canonical a2v line with drop=1",
              len(e) == 1 and e[0]["kv"] == {"dir": "a2v", "src": "ape#1", "dst": "0x404",
                                             "len": "5", "data": "68656c6c6f", "raw": "0x400",
                                             "drop": "1"}, str(e))
        u = ev(q, cls="D", stream="vq1", event="vq-used")
        check("'D vq1 vq-used q=1 head=0x0 buf=ap:rpmsgbuf[256] len=0x15'",
              len(u) == 1 and u[0]["kv"] == {"q": "1", "head": "0x0",
                                             "buf": "ap:rpmsgbuf[256]", "len": "0x15"}, str(u))
        check("vq1 avail.flags NO_INTERRUPT -> no vq1 notification",
              not ev(q, stream="vq1", event="notify") and ap.r2("w") == ap.r2("r"))
        check("x-rpmsg-echo 0x500 on -> ok", q.hook("x-rpmsg-echo 0x500 on") == "ok")
        check("x-rpmsg-echo on again is idempotent", q.hook("x-rpmsg-echo 0x500 on") == "ok")
        q.msi_clear()
        payload = bytes(range(40))
        ap.send(0x401, 0x500, payload)
        ap.kick(2)
        got = ap.recv()
        check("echo reply delivered into a vq0 buffer: hdr {src 0x500, dst 0x401, rsv 0, "
              "flags 0}, payload intact, used.len 0x400",
              len(got) == 1 and got[0][:5] == (0x500, 0x401, 0, 0, payload) and
              got[0][5] == 0x400, str(got))
        check("vq0 notification: ring 2 element {1} + MSI 11",
              ap.r2_consume() == [1] and q.msi_counts() == {11: 1}, str(q.msi_counts()))
        check("'D vq0 notify q=0' and 'D vq0 vq-used q=0 ... buf=ap:rpmsgbuf[0] len=0x400'",
              bool(ev(q, cls="D", stream="vq0", event="notify", q=0)) and
              bool(ev(q, cls="D", stream="vq0", event="vq-used", buf="ap:rpmsgbuf[0]",
                      len="0x400")))
        check("v2a line: src=0x500 dst=ape#2 raw=0x401",
              bool(ev(q, stream="rpmsg.v0x500", event="rpmsg", dir="v2a", src="0x500",
                      dst="ape#2", raw="0x401")))
        nb = len(ev(q, stream="vq0", event="notify"))
        q.msi_clear()
        for k in range(3):
            ap.send(0x402, 0x500, bytes([k]) * (k + 1))
        ap.kick(2)
        got = ap.recv()
        check("3 messages in one kick -> 3 replies in order",
              [g[4] for g in got] == [b"\x00", b"\x01\x01", b"\x02\x02\x02"], str(got))
        check("one batch -> one vq0 notification, one ring-2 element, one MSI",
              len(ev(q, stream="vq0", event="notify")) == nb + 1 and ap.r2_consume() == [1] and
              q.msi_counts() == {11: 1}, str(q.msi_counts()))
        q.writew(ap.ring[1] + LAY["avail"], 0)     # enable_cb(vq1)
        ap.send(0x400, 0x404, b"x")
        ap.kick(2)
        check("vq1 avail.flags 0 -> vq1 notification {2}",
              ap.r2_consume() == [2] and bool(ev(q, stream="vq1", event="notify", q=1)))
        q.writew(ap.ring[1] + LAY["avail"], 1)

        print("== V -> AP through x-rpmsg-v2a (device-spec 9.4)")
        r = q.hook("x-rpmsg-v2a 0x406 0x402 0102030405")
        got = ap.recv()
        check("x-rpmsg-v2a -> ok, delivered", r == "ok" and len(got) == 1 and
              got[0][:5] == (0x406, 0x402, 0, 0, bytes([1, 2, 3, 4, 5])), str(got))
        check("x-rpmsg-v2a-last", q.hook("x-rpmsg-v2a-last") == "0x406 0x402 0102030405")
        ap.r2_consume()
        q.msi_clear()
        w0 = ap.r2("w")
        q.hook("x-rpmsg-v2a 0x406 0x402 aa")
        q.hook("x-rpmsg-v2a 0x406 0x402 bb")
        check("notification coalescing: 2 unconsumed {1} -> one element, one MSI",
              ap.r2("w") == (w0 + 1) % N_RING and q.msi_counts() == {11: 1},
              f"w {w0}->{ap.r2('w')} {q.msi_counts()}")
        q.clock_step(2100 * ql.MS)
        q.hook("x-rpmsg-v2a 0x406 0x402 cc")
        check("coalesced element older than 2 s: MSI re-sent, still one element",
              ap.r2("w") == (w0 + 1) % N_RING and q.msi_counts() == {11: 2},
              str(q.msi_counts()))
        got = ap.recv()
        ap.r2_consume()
        check("all three delivered in order", [g[4] for g in got] == [b"\xaa", b"\xbb", b"\xcc"])
        big = bytes((i * 7) & 0xFF for i in range(1008))
        r = q.hook(f"x-rpmsg-v2a 0x406 0x402 {big.hex()}")
        got = ap.recv()
        check("1008-byte payload (MTU) delivered", r == "ok" and len(got) == 1 and
              got[0][4] == big)
        e = ev(q, stream="rpmsg.v0x406", event="rpmsg", dir="v2a", len=1008)
        check("long payload logged with 256 bytes + sha=", bool(e) and
              len(e[-1]["kv"]["data"]) == 512 and "sha" in e[-1]["kv"])
        check("P3: lsha= = sha256 of the payload without the 8-byte LiteRPC header (seqno)",
              bool(e) and e[-1]["kv"].get("lsha") == hashlib.sha256(big[8:]).hexdigest()[:8]
              and e[-1]["kv"].get("sha") == hashlib.sha256(big).hexdigest()[:8],
              e[-1]["raw"][-60:] if e else "none")
        e = ev(q, stream="rpmsg.v0x406", event="rpmsg", dir="v2a", len=1)
        check("P3: short payload (len=1): neither sha= nor lsha=", bool(e) and
              "sha" not in e[-1]["kv"] and "lsha" not in e[-1]["kv"],
              e[-1]["raw"][-40:] if e else "none")
        check("1009-byte payload refused (too-long)",
              q.hook(f"x-rpmsg-v2a 0x406 0x402 {(big + b'x').hex()}") == "too-long")
        ap.r2_consume()

        print("== descriptor checks (device-spec 9.1, 9.3)")
        nused = ap.used(1)
        nrp = len(ev(q, event="rpmsg", dir="a2v"))
        ap.send(0x400, 0x404, b"chain", flags=VRING_DESC_F_NEXT)
        ap.kick(2)
        check("NEXT flag: X vq-chain, first descriptor still processed",
              bool(ev(q, cls="X", event="vq-chain")) and
              len(ev(q, event="rpmsg", dir="a2v")) == nrp + 1)
        bad = [("addr outside bufs", dict(addr=ap.bufs + 0x80000), "vq-addr"),
               ("len > 1024", dict(length=0x500), "vq-len"),
               ("WRITE flag on vq1", dict(flags=VRING_DESC_F_WRITE), "vq-flags"),
               ("hdr.len > len - 16", dict(hlen=100), "vq-hdr")]
        for what, kw, xev in bad:
            nrp = len(ev(q, event="rpmsg", dir="a2v"))
            h = ap.send(0x400, 0x404, b"bad!", **kw)
            ap.kick(2)
            check(f"{what}: X {xev}, not dispatched, returned with used.len 0",
                  bool(ev(q, cls="X", stream="vq1", event=xev)) and
                  len(ev(q, event="rpmsg", dir="a2v")) == nrp and
                  ap.used_elem(1, ap.used(1) - 1) == (h, 0))
        check("all 5 descriptors returned to the used ring", ap.used(1) == nused + 5,
              f"{nused} -> {ap.used(1)}")
        ap.r2_consume()

        print("== vdev reset (status 0) and link down")
        ap.status(0)
        check("vdev-reset logged", len(ev(q, stream="rsc", event="vdev-reset")) == 2)
        ap.kick(2)
        check("kick after reset: X vq1 vq-kick-idle", bool(ev(q, cls="X", event="vq-kick-idle", q=1)))
        check("V->AP while the vdev is reset: queued (ok)",
              q.hook("x-rpmsg-v2a 0x406 0x402 dd") == "ok")
        ap.status(1)
        q.enable(mem=True, bme=False)
        check("link down: queued V->AP message dropped 'X rpmsg rpmsg-v2a-flush n=1 why=link'",
              bool(ev(q, cls="X", event="rpmsg-v2a-flush", n=1, why="link")))
        check("V->AP while link down -> link-down",
              q.hook("x-rpmsg-v2a 0x406 0x402 ee") == "link-down")

        print("== link cycle 2: republish, vec11 gate timeout, pending FIFO")
        q.enable(mem=True, bme=True)
        check("rsc-publish cycle=2", bool(ev(q, stream="rsc", event="rsc-publish", cycle=2)))
        check("republish cleared status and 0x180..0x1df",
              ap.rd(0x170, 1) == 0 and all(ap.rd(o, 8) == 0 for o in range(0x180, 0x1E0, 8)))
        check("template intact after republish", ap.rd(0x0) == 1 and ap.rd(0x174) == NUM)
        q.msi_clear()
        ap.force_mem()
        q.clock_step(4900 * ql.MS)
        check("vector 11 unmasked all along (no transition this cycle): gate stays closed",
              ap.r2("w") == 0 and len(ev(q, stream="rsc", event="a55", state="sent")) == 1)
        q.clock_step(200 * ql.MS)
        check("a55-vec11-timeout (5 s) -> 'X rsc a55-gate-timeout', 0xa55 sent path=irq",
              bool(ev(q, cls="X", event="a55-gate-timeout", ms=5000)) and
              ap.r2("w") == 1 and ap.r2_elem(0) == 0xA55 and
              ev(q, stream="rsc", event="a55", state="sent")[-1]["kv"]["path"] == "irq")
        ap.r2_consume()
        ap.status(0)
        ap.status(1)
        ap.status(3)
        ap.setup_rings()
        ap.driver_ok(rx_count=4)
        ap.kick(1)
        ap.repost = False
        nv2a = len(ev(q, stream="rpmsg.v0x406", dir="v2a"))
        for k in range(6):
            q.hook(f"x-rpmsg-v2a 0x406 0x402 {k:02x}")
        check("6 sent, 4 AP buffers: 4 delivered, 2 queued, 6 v2a lines logged at send time",
              ap.used(0) == 4 and len(ev(q, stream="rpmsg.v0x406", dir="v2a")) == nv2a + 6)
        got = ap.recv()
        q.writew(ap.ring[0] + LAY["avail"] + 4 + 2 * 4, got[0][6])
        q.writew(ap.ring[0] + LAY["avail"] + 4 + 2 * 5, got[1][6])
        ap.vq0_avail = 6
        q.writew(ap.ring[0] + LAY["avail"] + 2, 6)
        ap.kick(1)
        got2 = ap.recv()
        check("FIFO flushed in order after the AP posts 2 buffers + kick 1",
              [g[4] for g in got + got2] == [bytes([k]) for k in range(6)],
              str([g[4] for g in got + got2]))
        n_ok = sum(q.hook(f"x-rpmsg-v2a 0x406 0x402 {k & 0xff:02x}") == "ok"
                   for k in range(512))
        r = q.hook("x-rpmsg-v2a 0x406 0x402 ff")
        check("512 queued, the 513th -> full + X rpmsg-v2a-overflow",
              n_ok == 512 and r == "full" and bool(ev(q, cls="X", event="rpmsg-v2a-overflow")))
        q.enable(mem=True, bme=False)
        check("link down drops the FIFO (n=512)",
              bool(ev(q, cls="X", event="rpmsg-v2a-flush", n=512, why="link")))
        ap.repost = True

        print("== link cycle 3: a55-gate hs, sync path (vector 11 masked)")
        check("a55-gate hs -> ok", q.hook("a55-gate hs") == "ok")
        q.msi_mask(11, True)
        q.enable(mem=True, bme=True)
        q.msi_clear()
        ap.force_mem()
        check("hs gate: 0xa55 at memory-mode entry, path=sync (vector masked)",
              ap.r2("w") == 1 and
              ev(q, stream="rsc", event="a55", state="sent")[-1]["kv"]["path"] == "sync")
        check("MSI 11 latched by the model ('msi v=11 pending=1'), not delivered",
              bool(ev(q, event="msi", v=11, pending=1)) and q.msi_counts() == {})
        q.clock_step(2100 * ql.MS)
        check("no msi-retry while the vector is latched",
              not ev(q, stream="rsc", event="a55", state="msi-retry", n=2) and
              len(ev(q, stream="rsc", event="a55", state="msi-retry")) == 1)
        ap.r2_consume()                              # synchronous read in set_online
        ap.rd(0x000)
        check("'a55 state=consumed path=sync'",
              ev(q, stream="rsc", event="a55", state="consumed")[-1]["kv"]["path"] == "sync")
        q.msi_mask(11, False)
        check("unmask after consumption: 'msi v=11 deferred-drop why=consumed', no MSI",
              any(e["args"] == ["deferred-drop"] for e in ev(q, event="msi", v=11,
                                                             why="consumed")) and
              q.msi_counts() == {}, str(q.msi_counts()))

        print("== link cycle 4: hs gate, unmasked before consumption -> path irq")
        q.msi_mask(11, True)
        q.enable(mem=True, bme=False)
        q.enable(mem=True, bme=True)
        q.msi_clear()
        ap.force_mem()
        q.msi_mask(11, False)
        check("deferred MSI 11 delivered on unmask (ring 2 not consumed)",
              q.msi_counts() == {11: 1} and bool(ev(q, event="msi", v=11, deferred=1)))
        ap.r2_consume()
        ap.rd(0x000)
        check("'a55 state=consumed path=irq' (sent masked, unmasked first)",
              ev(q, stream="rsc", event="a55", state="consumed")[-1]["kv"]["path"] == "irq")
        ap.status(0)
        ap.status(3)
        check("status 0 -> 3 flagged X vdev-status-seq",
              bool(ev(q, cls="X", event="vdev-status-seq", **{"from": "0x0", "to": "0x3"})))
        ap.status(7)
        check("DRIVER_OK without vrings/bufs -> X vdev-incomplete missing=vring0,vring1,bufs",
              bool(ev(q, cls="X", event="vdev-incomplete", missing="vring0,vring1,bufs")))
        ap.wr(0x198, 8, 0x100 | (ALIGN << 32))
        check("vring0.num 0x100 != table num -> X vq-geom",
              bool(ev(q, cls="X", event="vq-geom", q=0, num="0x100")))
        check("a55-gate vec11 -> ok", q.hook("a55-gate vec11") == "ok")
        check("a55-gate bogus -> usage", q.hook("a55-gate bogus").startswith("usage"))
        check("no X dma-fail / dma-drop in the whole run",
              not ev(q, cls="X", event="dma-fail") and not ev(q, cls="X", event="dma-drop"))
        check("IOVA check: one X dma-outside-iova per who (qtest RAM is below 0xb000_0000)",
              sorted(e["kv"]["who"] for e in ev(q, cls="X", event="dma-outside-iova")) ==
              ["ipcbuf", "rpmsgbuf", "vring"],
              str([e["raw"] for e in ev(q, cls="X", event="dma-outside-iova")]))
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def run_dt(check):
    # the transcript name carries the kick mode: run-all.sh runs --kick=ring
    # and --kick=hook at the same time, and one deleting the other's file at
    # realize made this section fail at random
    with ql.VivianQTest(transcript=f"{OUT}/qtest-virtio-dt-{KICK}.transcript",
                        props={"rsc-chans": "dt", "a55-gate": "hs"}) as q:
        print("== rsc-chans=dt, a55-gate=hs properties")
        ap = AP(q)
        q.enumerate()
        q.assign_bars(high=False)            # topology-2 style 32-bit BARs
        q.enable(mem=True, bme=True)
        q.msi_enable(mme=5, mask=0xFFFFFFFF)
        q.iatu_program_reference()
        ok = all(ap.rd(0x30 + 0x28 * i + 0x20) == s and ap.rd(0x30 + 0x28 * i + 0x24) == d
                 for i, (_, s, d) in enumerate(DT_CHANS))
        check("rsc-chans=dt: DT channel addresses", ok)
        check("rsc-publish chans=dt", bool(ev(q, stream="rsc", event="rsc-publish", chans="dt")))
        check("a55-gate property hs", q.hook("a55-gate") == "hs")
        ap.force_mem()
        check("hs gate from the property: 0xa55 sent at memory-mode entry",
              ap.r2("w") == 1 and ap.r2_elem(0) == 0xA55)


def main():
    check = ql.Checker()
    print(f"kick mode: {KICK}")
    digests = []
    for n in (1, 2):
        print(f"######## run {n}")
        digests.append(run(check, f"{OUT}/qtest-virtio-{KICK}-{n}.transcript"))
        print(f"######## run {n}: transcript sha256 {digests[-1]}")
    check("two identical runs give byte-identical transcripts", digests[0] == digests[1])
    run_dt(check)
    return check.summary("QTEST-VIVIAN-VIRTIO")


if __name__ == "__main__":
    sys.exit(main())
