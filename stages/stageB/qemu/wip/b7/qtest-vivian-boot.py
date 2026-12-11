#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-boot - stage B7: the fake boot stage of vivian-ep (docs/b7-boot-spec.md
section 5, docs/b7-impl.md). The script plays the AP: it takes the loader's requests from
(4,6), reads the synthetic PART_INFO containers of userspace/boot-tools/mk-part-info.py,
moves the payloads with an HDMA read channel (mainline dw-hdma-v0-core register sequence)
and replies on (1,0).

Sections: default mode (boot-stage=off: nothing of this module is visible), happy path
(requests in script order, command line block, verdicts against the manifest, status,
handshake held back until the handover and started after it), determinism (two identical
transcripts), fault injection (image 6 / unknown command / command 4 without reply, payload
bit flip, image of the other slot, short transfer, engine abort, reply timeout: fail and
resend, repeated request, odd target addresses and DR1 bits 25:24, early request with
vector 17 masked, second request before the first reply, link down in a request, status
other than 1, stall), bl-handover=relink, bl-pci-id=alt, bad properties.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-boot.py
"""
import hashlib
import json
import os
import struct
import subprocess
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/b7/qtest"
GEN = "/stageb/userspace/boot-tools/mk-part-info.py"
SET = "/tmp/b7-qtest-set"
MSG = 0x10630F01
HDMA = 0x4000
LL_RD = 0x6480000
A3, A4, A5 = 0x240000000, 0x250000000, 0x260000000
BLK = 0x80000
NAMES = ["sbl", "spl", "c_ddr", "uboot", "kernel", "scp_fw"]
CH_EN, DOORBELL, LLP, CYCLE, CONTROL1 = 0x00, 0x04, 0x10, 0x18, 0x34
CH_STAT, INT_STAT, INT_SETUP, INT_CLEAR, MSI_STOP, MSI_ABORT, MSI_DATA = 0x80, 0x84, 0x88, 0x8C, 0x90, 0xA0, 0xA8


class Images:
    """The synthetic image set and its manifest."""

    def __init__(self):
        subprocess.run([sys.executable, GEN, "--out", SET, "--check"], check=True,
                       stdout=subprocess.DEVNULL)
        self.man = json.load(open(f"{SET}/manifest.json"))
        self.cmdline = self.man["cmdline"]

    def payload(self, img, slot="a", path=None):
        """What an AP sends for a container: (payload bytes, data_size)."""
        blob = open(path or f"{SET}/fw/vivian/{NAMES[img]}_{slot}.img", "rb").read()
        hs, blk, start, n = struct.unpack_from("<QQQQ", blob, 0x10)
        assert hs == 0xD0 and struct.unpack_from("<Q", blob, hs)[0] == zlib.crc32(blob[:hs])
        return blob[blk * start:blk * start + n]

    def entry(self, img, slot="a"):
        return next(m for m in self.man["images"] if m["id"] == img and m["slot"] == slot)

    def manifest(self, slot="a", cmdline=True):
        s = self.man["boot_manifest"][slot]
        if cmdline:
            t = self.cmdline.encode()
            s += f",c:{len(t)}:0x{zlib.crc32(t):08x}"
        return s.replace(",", "/")          # '/' needs no escaping in a -device option


class AP:
    """AP side: lite_ipc register mode + one HDMA read channel per transfer."""

    def __init__(self, q, mask=1 << 13):
        self.q = q
        q.assign_bars(high=True)
        q.enable(mem=True, bme=True)
        q.msi_enable(mme=5, mask=mask)
        q.iatu_program_reference()
        self.b0, self.b4 = q.bar(0), q.bar(4)
        self.buf = q.alloc(0x200000)
        self.nxfer = 0
        for ch in range(8):                                 # dw_hdma_v0_core_off
            for d in (0, 0x100):
                for r, v in ((INT_SETUP, 5), (INT_CLEAR, 5), (CH_EN, 0)):
                    q.writel(self.reg(ch, d, r), v)
        for ch in range(3):                                 # read channels 0..2: vectors 5..7
            for r in (MSI_STOP, MSI_ABORT):
                q.writel(self.reg(ch, 0x100, r), ql.V2M_SETSPI)
                q.writel(self.reg(ch, 0x100, r + 4), 0)
            q.writel(self.reg(ch, 0x100, MSI_DATA), ql.MSI_DATA_BASE + 5 + ch)

    def reg(self, ch, d, r):
        return self.b0 + HDMA + ch * 0x200 + d + r

    def request(self):
        """The message in flight on (4,6), acknowledged; None if there is none."""
        q = self.q
        if q.readl(q.mbox_addr(4, 6, "SEND")) != 1:
            return None
        w = [q.readl(q.mbox_addr(4, 6, f"DR{i}")) for i in range(7)]
        q.writel(q.mbox_addr(4, 6, "SEND"), 2)
        return w

    def wait_request(self, max_ms=50):
        for _ in range(max_ms * 4):
            w = self.request()
            if w:
                return w
            self.q.clock_step(ql.MS // 4)
        return None

    def reply(self, img, length, tag, w1=0x01000002, w2=0x1C, chan=0):
        q = self.q
        for i, w in enumerate([MSG, w1, w2, img, length, 0, tag]):
            q.writel(q.mbox_addr(1, chan, f"DR{i}"), w)
        q.writel(q.mbox_addr(1, chan, "SEND"), 1)

    def send(self, data, va, ch=0, nel=3, wait=True, d=0x100):
        """One doorbell moving data to V address va (read channel) in nel elements.
        Returns int_stat (1 = stop, 4 = abort) after the completion, or None (no wait)."""
        q = self.q
        q.memwrite(self.buf, data)
        ll = self.b4 + LL_RD + ch * 0x8000
        step = max(1, -(-len(data) // nel))
        blob, off = b"", 0
        while off < len(data):
            n = min(step, len(data) - off)
            last = off + n >= len(data)
            blob += struct.pack("<IIQQ", 1 | (0x18 if last else 0), n, self.buf + off, va + off)
            off += n
        blob += struct.pack("<IIQ", 4 | 2, 0, ll) + b"\0" * 8
        q.memwrite(ll, blob)
        q.writel(self.reg(ch, d, CH_EN), 1)
        q.writel(self.reg(ch, d, INT_SETUP), 0x78)
        q.writel(self.reg(ch, d, CONTROL1), 1)
        q.writel(self.reg(ch, d, LLP), ll & 0xFFFFFFFF)
        q.writel(self.reg(ch, d, LLP + 4), ll >> 32)
        q.writel(self.reg(ch, d, CYCLE), 3)
        q.writel(self.reg(ch, d, DOORBELL), 1)
        self.nxfer += 1
        if not wait:
            return None
        for _ in range(200):
            st = q.readl(self.reg(ch, d, INT_STAT))
            if st:
                q.writel(self.reg(ch, d, INT_CLEAR), st)
                return st
            q.clock_step(ql.MS // 4)
        return 0

    def serve(self, w, images, slot="a", cmdline=None, data=None, chunk=0x40000):
        """Serve a download request like the reference: optional command line block, payload
        in chunks, reply with the payload length. Returns the bytes sent as payload."""
        img, addr = w[3], w[4] | (w[5] << 32)
        if data is None:
            data = images.payload(img, slot)
        if img == 4 and (w[6] >> 8) & 0xFF == 1:
            text = (images.cmdline if cmdline is None else cmdline).encode()
            blk = struct.pack("<II", 0x12345678, len(text)) + text
            self.send(blk + bytes(BLK - len(blk)), addr, ch=1, nel=4)
            addr += BLK
        for off in range(0, len(data), chunk):
            self.send(data[off:off + chunk], addr + off, ch=(off // chunk) % 3)
        self.reply(img, len(data), w[6] & 0xFFFF)
        return data


def boot_events(q, event=None, since=0):
    q.flush()
    return [e for e in q.events(stream="boot") if e["seq"] > since
            and (event is None or e["event"] == event)]


def last_seq(q):
    q.flush()
    ev = q.events()
    return ev[-1]["seq"] if ev else 0


def state(q):
    return dict(kv.split("=", 1) for kv in q.hook("x-boot-state").split()[1:])


def run_default(check):
    print("== default mode (boot-stage=off)")
    tr = f"{OUT}/qtest-boot-default.transcript"
    with ql.VivianQTest(transcript=tr) as q:
        info = q.enumerate()
        ap = AP(q, mask=0)
        check("identity 1e93:100b", (info["vendor"], info["device"]) == (0x1E93, 0x100B))
        check("help has no x-boot-* word", "x-boot" not in q.hook("help"), q.hook_reply())
        check("x-boot-state is unknown", q.hook("x-boot-state") == "unknown", q.hook_reply())
        q.clock_step(600 * ql.MS)
        check("handshake request after hs-delay as before (no boot stage in the way)",
              q.hook("x-ipc-state").startswith("hs=req") and q.msi_counts().get(13) == 1
              and ap.request() is None, q.hook_reply())
        ap.send(b"\x55" * 64, A3)
        ap.reply(3, 64, 0)
        q.flush()
        ev = q.events()
        check("a transfer outside V RAM is a v-miss, 0x10630f01 on (1,0) is unhandled",
              any(e["event"] == "v-miss" for e in ev)
              and any(e["event"] == "ipc-tx" and e["kv"].get("unhandled") == "1" for e in ev))
        check("no line of stream boot", not q.events(stream="boot"))


def run_happy(check, images, transcript, n):
    def ck(what, ok, detail=""):
        return check(f"run {n}: {what}", ok, detail)

    props = {"boot-stage": True, "bl-manifest": images.manifest(), "hdma-delay-us": 1000}
    with ql.VivianQTest(transcript=transcript, props=props) as q:
        info = q.enumerate()
        ck("same PCI identity in the boot stage", (info["vendor"], info["device"]) == (0x1E93, 0x100B)
           and info["class"] == 0x0B4000)
        ck("help lists the x-boot-* hooks",
           {"x-boot-state", "x-boot-result", "x-boot-restart", "x-boot-manifest"} <= set(q.hook("help").split()))
        ck("before the link: state wait", state(q)["state"] == "wait")
        ap = AP(q, mask=0)
        w = ap.wait_request()
        ck("request 1 on (4,6): download image 3 to V:0x240000000, DR2 = 0x1c, seq 0",
           w == [MSG, 1, 0x1C, 3, A3 & 0xFFFFFFFF, A3 >> 32, 0], str(w))
        ck("MSI 17 for the request", q.msi_counts().get(17) == 1, str(q.msi_counts()))
        q.clock_step(3000 * ql.MS)
        ck("3 s later: no handshake request, no MSI 13 (held back by the boot stage)",
           q.hook("x-ipc-state").startswith("hs=idle") and 13 not in q.msi_counts(), q.hook_reply())
        q.msi_clear()
        t0 = last_seq(q)
        ap.serve(w, images)
        ev = boot_events(q, "boot-img", since=t0)
        e3 = images.entry(3)
        ck("image 3: verdict ok, len and crc of the manifest",
           len(ev) == 1 and ev[0]["kv"].get("verdict") == "ok" and ev[0]["kv"]["id"] == "3"
           and int(ev[0]["kv"]["len"], 16) == e3["data_size"] and ev[0]["kv"]["crc"] == e3["crc32"]
           and ev[0]["kv"]["exp"] == "manifest", str([e["raw"] for e in ev]))
        ck("completion on vector 5 (read channel 0), tx-ack 26 for the reply",
           q.msi_counts().get(5, 0) >= 1 and q.msi_counts().get(26) == 1, str(q.msi_counts()))
        w = ap.wait_request()
        ck("request 2: image 4 with the command line flag (DR6 = 0x0101)",
           w == [MSG, 1, 0x1C, 4, A4 & 0xFFFFFFFF, A4 >> 32, 0x101], str(w))
        t0 = last_seq(q)
        ap.serve(w, images, chunk=0x20000)
        ev = boot_events(q, "boot-img", since=t0)
        e4 = images.entry(4)
        text = images.cmdline.encode()
        ck("image 4: command line block + payload behind it, verdict ok",
           len(ev) == 1 and ev[0]["kv"].get("verdict") == "ok"
           and int(ev[0]["kv"]["len"], 16) == e4["data_size"] and ev[0]["kv"]["crc"] == e4["crc32"]
           and ev[0]["kv"]["cl_len"] == str(len(text))
           and ev[0]["kv"]["cl_crc"] == f"0x{zlib.crc32(text):08x}", str([e["raw"] for e in ev]))
        w = ap.wait_request()
        ck("request 3: image 5", w == [MSG, 1, 0x1C, 5, A5 & 0xFFFFFFFF, A5 >> 32, 2], str(w))
        ap.serve(w, images)
        ck("image 5: verdict ok", boot_events(q, "boot-img")[-1]["kv"].get("verdict") == "ok")
        w = ap.wait_request()
        ck("status message: command 3, value 1", w == [MSG, 3, 0x1C, 0, 1, 0, 3], str(w))
        ck("x-boot-state: 4 items ok", state(q)["ok"] == "4" and state(q)["fail"] == "0", q.hook_reply())
        q.msi_clear()
        q.clock_step(90 * ql.MS)
        ck("inside bl-handover-delay: still no handshake", q.hook("x-ipc-state").startswith("hs=idle")
           and state(q)["state"] == "handover", q.hook_reply())
        q.clock_step(20 * ql.MS)
        ck("handover: state run", state(q)["state"] == "run", q.hook_reply())
        q.clock_step(600 * ql.MS)
        ck("running system: handshake request on (4,2) after hs-delay (MSI 13)",
           q.hook("x-ipc-state").startswith("hs=req") and q.msi_counts().get(13) == 1, q.hook_reply())
        q.flush()
        raws = [e["raw"] for e in q.events() if e["cls"] != "A"]
        i_hand = next(i for i, r in enumerate(raws) if " boot-handover " in r)
        i_hs = next(i for i, r in enumerate(raws) if " hs state=req" in r)
        ck("transcript order: boot-handover mode=keep before hs state=req", i_hand < i_hs
           and "mode=keep ok=4 fail=0" in raws[i_hand], raws[i_hand])
        x = [r for r in raws if r.startswith("X ") and (" boot " in r or " hdma " in r)]
        ck("no X line of the boot or hdma stream", not x, str(x[:4]))
        ck("no payload or command line text in the transcript",
           images.cmdline not in open(transcript).read())
        ck("x-boot-result 1", q.hook("x-boot-result 1").startswith("ok kind=dl img=4 sent=1 closed=1 verdict=ok"),
           q.hook_reply())
        ck("QEMU alive", q.proc.poll() is None)
        q.flush()
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def run_faults(check, images):
    print("== fault injection (bl-handover=never, one script per case)")
    tr = f"{OUT}/qtest-boot-faults.transcript"
    props = {"boot-stage": True, "bl-manifest": images.manifest(), "bl-handover": "never",
             "bl-reply-timeout": 300, "bl-noreply": 50}
    with ql.VivianQTest(transcript=tr, props=props) as q:
        q.enumerate()
        ap = AP(q, mask=0)
        w = ap.wait_request()
        check("first request of the default script", w is not None and w[3] == 3)

        def case(script):
            r = q.hook(f"x-boot-restart {script}")
            assert r.startswith("ok"), r
            return ap.wait_request()

        def verdict(i=0):
            return dict(kv.split("=", 1) for kv in q.hook(f"x-boot-result {i}").split()[1:])

        w = case("6@0x1000,x9,x4,3@0x240000000")
        check("image 6 requested", w[1] == 1 and w[3] == 6, str(w))
        q.clock_step(60 * ql.MS)
        w2 = ap.request()
        q.clock_step(60 * ql.MS)
        w3 = ap.request()
        q.clock_step(60 * ql.MS)
        w4 = ap.request()
        check("unanswered: image 6, command 9, command 4; each closed ok after bl-noreply",
              w2 and w2[1] == 9 and w3 and w3[1] == 4 and w4 and w4[3] == 3
              and [verdict(i)["verdict"] for i in range(3)] == ["ok"] * 3, f"{w2} {w3} {w4}")
        ap.serve(w4, images)
        check("the image after them is served", verdict(3)["verdict"] == "ok", q.hook_reply())

        w = case("3@0x240000000,s1")
        bad = bytearray(images.payload(3))
        bad[100] ^= 0x04
        ap.serve(w, images, data=bytes(bad))
        check("payload bit flip (header untouched): verdict fail why=crc, loader stops",
              verdict()["why"] == "crc" and state(q)["state"] == "fail" and ap.wait_request(5) is None,
              q.hook_reply())

        w = case("3@0x240000000,s1")
        ap.serve(w, images, slot="b")
        check("image of slot b against the manifest of slot a: fail why=size",
              verdict()["why"] == "size", q.hook_reply())

        w = case("5@0x260000000,s1")
        d = images.payload(5)
        ap.send(d[:0x8000], A5)
        ap.reply(5, len(d), w[6])
        check("reply length larger than what was transferred: fail why=coverage",
              verdict()["why"] == "coverage", q.hook_reply())

        w = case("5@0x260000000,s1")
        q.hook("x-hdma-abort 0 rd 1")
        st = ap.send(images.payload(5), A5, nel=1)
        q.clock_step(310 * ql.MS)
        check("engine abort, AP does not reply: int_stat = abort, fail why=reply-timeout",
              st == 4 and verdict()["why"] == "reply-timeout", f"{st} {q.hook_reply()}")

        w = case("3@0x240000000,3@0x240000000,s1")
        ap.serve(w, images)
        w = ap.wait_request()
        ap.serve(w, images)
        w = ap.wait_request()
        check("same image requested twice: both served, then the status",
              verdict(0)["verdict"] == "ok" and verdict(1)["verdict"] == "ok" and w[1] == 3, str(w))

        w = case("5@0x12345678901+b3,3@0xffffffff00000003+b1,s1")
        check("DR1 bits 25:24 set, 40-bit odd address", w[1] == 0x03000001 and w[4] == 0x45678901
              and w[5] == 0x123, str(w))
        ap.serve(w, images)
        w = ap.wait_request()
        ap.serve(w, images)
        check("odd / high target addresses: served and verified",
              verdict(0)["verdict"] == "ok" and verdict(1)["verdict"] == "ok", q.hook_reply())

        w = case("s2,5@0x260000000,s0,s1,stall")
        check("status 2 before any image", w[1] == 3 and w[4] == 2, str(w))
        w = ap.wait_request()
        ap.serve(w, images)
        s0 = ap.wait_request()
        s1 = ap.wait_request()
        q.clock_step(100 * ql.MS)
        check("status 0, status 1, then the script stalls", s0[4] == 0 and s1[4] == 1
              and state(q)["state"] == "stalled" and ap.request() is None, q.hook_reply())
        t0 = last_seq(q)
        ap.send(b"\x11" * 32, A5)
        ap.reply(5, 32, 0x77)
        ev = [e["event"] for e in boot_events(q, since=t0)]
        check("activity after the status: boot-hdma-unsolicited and boot-unexpected-reply",
              ev == ["boot-hdma-unsolicited", "boot-unexpected-reply"], str(ev))

        w = case("3@0x240000000,!5@0x260000000,s1")
        w5 = ap.wait_request(5)
        check("second request before the first reply ('!')", w[3] == 3 and w5 and w5[3] == 5, f"{w} {w5}")
        ap.serve(w, images)
        ap.serve(w5, images)
        check("both served in order: two verdicts ok",
              verdict(0)["verdict"] == "ok" and verdict(1)["verdict"] == "ok", q.hook_reply())

        w = case("4@0x250000000+c,s1")
        ap.serve(w, images, cmdline="another command line")
        check("command line differs from the manifest: fail why=cl-content",
              verdict()["why"] == "cl-content", q.hook_reply())
        w = case("4@0x250000000+c,s1")
        d = images.payload(4)
        ap.send(d[:0x1000], A4)                 # payload where the block belongs
        ap.reply(4, 0x1000, w[6])
        check("flagged image 4 without the block: fail",
              verdict()["verdict"] == "fail", q.hook_reply())

        w = case("5@0x260000000,s1")
        q.hook("link-down")
        q.clock_step(5 * ql.MS)
        check("link down in a request: loader back to wait", state(q)["state"] == "wait")
        q.hook("link-up")
        q.enable(mem=False, bme=False)
        q.enable(mem=True, bme=True)
        w = ap.wait_request()
        check("new link cycle: the same request again", w is not None and w[3] == 5 and w[1] == 1, str(w))
        ap.serve(w, images)
        check("... and served", verdict()["verdict"] == "ok", q.hook_reply())
        check("QEMU alive", q.proc.poll() is None)

    print("== reply timeout with resend, early request, relink, alternative id")
    props = {"boot-stage": True, "bl-manifest": images.manifest(), "bl-reply-timeout": 100,
             "bl-on-timeout": "resend", "bl-resend-max": 2, "bl-script": "5@0x260000000/s1",
             "bl-start-delay": 10}
    with ql.VivianQTest(transcript=f"{OUT}/qtest-boot-resend.transcript", props=props) as q:
        q.enumerate()
        ap = AP(q, mask=0xFFFFFFFF)             # every vector masked: no driver yet
        q.clock_step(11 * ql.MS)
        check("bl-start-delay: request in the registers although vector 17 is masked, no MSI",
              q.readl(q.mbox_addr(4, 6, "SEND")) == 1 and q.msi_counts() == {}, str(q.msi_counts()))
        q.msi_mask(17, False)
        check("unmask: the latched MSI 17 arrives", q.msi_counts() == {17: 1}, str(q.msi_counts()))
        w = ap.request()
        q.clock_step(101 * ql.MS)
        w2 = ap.wait_request()
        check("no reply within bl-reply-timeout: same request again, next sequence number",
              w and w2 and w[3] == w2[3] == 5 and w2[6] == w[6] + 1, f"{w} {w2}")
        ap.serve(w2, images)
        r = q.hook("x-boot-result 0")
        check("resent request served: verdict ok resends=1", "verdict=ok" in r and "resends=1" in r, r)

    props = {"boot-stage": True, "bl-script": "s1", "bl-handover": "relink", "bl-handover-delay": 10,
             "bl-relink-time": 50}
    with ql.VivianQTest(transcript=f"{OUT}/qtest-boot-relink.transcript", props=props) as q:
        q.enumerate()
        ap = AP(q, mask=0)
        w = ap.wait_request()
        check("script s1: status only", w and w[1] == 3 and w[4] == 1, str(w))
        q.clock_step(15 * ql.MS)
        check("relink: BARs read all ones after the handover", q.readl(q.bar(0) + 0x8000) == 0xFFFFFFFF)
        q.clock_step(60 * ql.MS)
        q.enable(mem=False, bme=False)
        q.enable(mem=True, bme=True)
        q.iatu_program_reference()
        q.clock_step(600 * ql.MS)
        check("after the AP re-enabled the function: handshake request of the running system",
              q.hook("x-ipc-state").startswith("hs=req"), q.hook_reply())
        ev = [e["kv"].get("mode") for e in boot_events(q, "boot-handover")]
        check("boot-handover mode=relink", ev == ["relink"], str(ev))

    with ql.VivianQTest(props={"boot-stage": True, "bl-pci-id": "alt"}) as q:
        check("bl-pci-id=alt: identity 15b3:101f", (q.cfg_read(0, 2), q.cfg_read(2, 2)) == (0x15B3, 0x101F))

    for bad in ({"bl-script": "3@zz"}, {"bl-manifest": "3:1"}, {"bl-handover": "maybe"}, {"bl-pci-id": "x"}):
        p = dict({"boot-stage": True}, **bad)
        args = ",".join(f"{k}={'on' if v is True else v}" for k, v in p.items())
        r = subprocess.run([ql.DEFAULT_QEMU, "-M", "virt", "-display", "none", "-nodefaults", "-accel", "qtest",
                            "-device", f"vivian-ep,{args}", "-S"], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
        check(f"bad property {bad}: QEMU refuses to start", r.returncode != 0 and "vivian-ep" in r.stderr,
              r.stderr.strip()[-120:])


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()
    images = Images()
    run_default(check)
    print("== happy path")
    d = [run_happy(check, images, f"{OUT}/qtest-boot-{n}.transcript", n) for n in (1, 2)]
    check("two identical runs give byte-identical transcripts", d[0] == d[1])
    run_faults(check, images)
    return check.summary("qtest-vivian-boot")


if __name__ == "__main__":
    sys.exit(main())
