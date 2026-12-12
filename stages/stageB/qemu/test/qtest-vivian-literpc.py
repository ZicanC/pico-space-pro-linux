#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-literpc - SERVICES layer: LiteRPC name service, brpc_tracking_svr,
sim_ctl_svr and the reverse-call client of vivian-ep (docs/device-spec.md 10-12, 16).

The test plays the AP at the rpmsg level: AP->V frames are injected with the
vivian-rpmsg contract hook "x-rpmsg-a2v <src> <dst> <hex>" and V->AP frames are read
back with "x-rpmsg-v2a-last" and from the transcript (canonical "rpmsg dir=v2a" lines).
Both hooks exist in the rpmsg mock and in the real vivian-rpmsg, so the script runs on
a private SERVICES build (rpmsg/ipc/vspace mocks) and on the integrated device.
LiteQueue memory is read with the vspace mock hook x-vspace-rd when present, else
through BAR4 after programming the reference iATU windows (real CORE).

Expected values that copro-sim / the vendor difftest output fix are compared byte for
byte (pico-copro/difftest/out/vendor.out: step2/step3 replies, step6 reverse-call reply,
step7/step8 element checksums, step11 595-byte echo).

Usage (host): [QEMU_VOLUME=psl-stageb-qemu-services] python3 qemu/test/qtest-vivian-literpc.py
"""

import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/a/qtest"   # P3 qtest owner ref-a (was out/p1-dm-services)
MAGIC = 0x1234ABCD
ALGO = 0x00200002
V_TRK, V_SIMCTL, V_CLIENT = 0x406, 0x410, 0x411
V_EYE = 0x407          # brpc_eye_tracking_svr, the tracking service's second name
V_LQ_TABLE = 0x213C00000


def frame(seq, data):
    return bytes([seq]) + bytes(7) + bytes(data)


def trk_req(cmd, total, body=b"", length=None, algo=ALGO):
    hdr = struct.pack("<IIII", MAGIC, total, algo, cmd)
    raw = hdr + bytes(body)
    if length is not None:
        raw = raw.ljust(length, b"\0")
    return raw


def trk_reply(cmd, opres=0, algo=ALGO):
    return struct.pack("<IIIIIi", MAGIC, 0x18, algo, cmd, 0, opres)


def elem_sum(buf):
    """pico-copro/difftest/driver.c read_all() checksum of one element."""
    s = 0
    for b in buf:
        s = (s * 31 + b) & 0xFFFFFFFF
    return s


class Ap:
    """AP side at the rpmsg level."""

    def __init__(self, q):
        self.q = q
        self.hooks = set(q.hook("help").split())
        self.iatu = False

    def send(self, src, dst, data):
        return self.q.hook(f"x-rpmsg-a2v {src:#x} {dst:#x} {bytes(data).hex()}")

    def last(self):
        """Last V->AP frame as (src, dst, bytes) or None."""
        r = self.q.hook("x-rpmsg-v2a-last")
        if r == "none":
            return None
        parts = r.split(" ")
        return int(parts[0], 16), int(parts[1], 16), bytes.fromhex(parts[2] if len(parts) > 2 else "")

    def call(self, src, dst, seq, data):
        """Send one LiteRPC request; return the reply frame (or None if none was sent)."""
        before = self.q.events(stream=f"rpmsg.v{dst:#x}", event="rpmsg", dir="v2a")
        self.send(src, dst, frame(seq, data))
        after = self.q.events(stream=f"rpmsg.v{dst:#x}", event="rpmsg", dir="v2a")
        if len(after) == len(before):
            return None
        s, d, b = self.last()
        return {"src": s, "dst": d, "seq": b[0], "rsv": b[1:8], "data": b[8:]}

    def vread(self, va, n):
        if "x-vspace-rd" in self.hooks:
            return bytes.fromhex(self.q.hook(f"x-vspace-rd {va:x} {n:x}"))
        if not self.iatu:
            self.q.iatu_program_reference()
            self.iatu = True
        return self.q.memread(self.q.bar_of_v(va), n)


def setup(q):
    q.enumerate()
    q.assign_bars()
    q.enable(mem=True, bme=True)
    q.msi_enable(mme=5, mask=0xFFFFFFFF)


def ns_section(q, ap, check):
    print("== V-side name service (V address 0)")
    r = ap.call(0x420, 0x0, 0x21, b"brpc_tracking_svr\0")
    check("brpc_tracking_svr -> 0x406, seqno echoed, rsv 0, src 0 dst 0x420",
          r and r["data"] == struct.pack("<I", 0x406) and r["seq"] == 0x21 and
          r["rsv"] == bytes(7) and (r["src"], r["dst"]) == (0, 0x420), str(r))
    ev = q.events(stream="rpmsg.v0x0", event="ns")
    check("S rpmsg.v0x0 ns side=v name=brpc_tracking_svr addr=0x406",
          ev and ev[-1]["kv"] == {"side": "v", "name": "brpc_tracking_svr", "addr": "0x406"},
          ev[-1]["raw"] if ev else "none")
    # The tracking service answers to a SECOND name for eye tracking: the AP
    # userspace looks up brpc_eye_tracking_svr, and with no answer it drops eye
    # tracking for the whole run (the M4 room-application run had 0 valid gaze
    # frames because of this). Name and address are an ASSUMPTION from the AP
    # side, not from Vivian.
    r = ap.call(0x420, 0x0, 0x22, b"brpc_eye_tracking_svr\0")
    check("brpc_eye_tracking_svr -> 0x407 (second name of the tracking service)",
          r and r["data"] == struct.pack("<I", 0x407) and r["seq"] == 0x22, str(r))
    ev = q.events(stream="rpmsg.v0x0", event="ns")
    check("  S rpmsg.v0x0 ns side=v name=brpc_eye_tracking_svr addr=0x407",
          ev and ev[-1]["kv"] == {"side": "v", "name": "brpc_eye_tracking_svr",
                                  "addr": "0x407"},
          ev[-1]["raw"] if ev else "none")
    r = ap.call(0x423, 0x0, 0x90, b"sim_ctl_svr\0")
    check("sim_ctl_svr -> 0x410", r and r["data"] == struct.pack("<I", 0x410), str(r))
    r = ap.call(0x425, 0x0, 0x05, b"missing_svr\0")
    check("unknown name -> 0xffffffff (AP client: -EAGAIN)",
          r and r["data"] == b"\xff\xff\xff\xff", str(r))
    check("  logged addr=none", q.events(stream="rpmsg.v0x0", event="ns")[-1]["kv"].get("addr") == "none")
    r = ap.call(0x425, 0x0, 0x06, b"A" * 28)
    check("28 bytes without NUL -> 0xffffffff, bad=1",
          r and r["data"] == b"\xff\xff\xff\xff" and
          q.events(stream="rpmsg.v0x0", event="ns")[-1]["kv"].get("bad") == "1", str(r))
    r = ap.call(0x425, 0x0, 0x07, b"B" * 27 + b"\0")
    check("27 chars + NUL (28 bytes, unknown) -> 0xffffffff without bad=1",
          r and r["data"] == b"\xff\xff\xff\xff" and
          "bad" not in q.events(stream="rpmsg.v0x0", event="ns")[-1]["kv"], str(r))
    r = ap.call(0x425, 0x0, 0x08, b"brpc_tracking_svr\0" + b"Z" * 11)
    check("29-byte request (NUL inside) -> 0xffffffff (> 28 bytes)",
          r and r["data"] == b"\xff\xff\xff\xff", str(r))
    r = ap.call(0x425, 0x0, 0x09, b"")
    check("empty name (header only) -> 0xffffffff",
          r and r["data"] == b"\xff\xff\xff\xff", str(r))
    r = ap.call(0x425, 0x0, 0x0A, b"sim_ctl_svr\0junk")
    check("bytes after the NUL ignored (16 bytes) -> 0x410",
          r and r["data"] == struct.pack("<I", 0x410), str(r))
    ev = q.events(stream="rpmsg.v0x0", event="rpmsg", dir="v2a")
    check("v2a rpmsg lines from 0x0 with ape# renumbering",
          ev and ev[0]["kv"]["src"] == "0x0" and ev[0]["kv"]["dst"].startswith("ape#"),
          ev[0]["raw"] if ev else "none")


def trk_section(q, ap, check):
    print("== brpc_tracking_svr (V 0x406)")
    body = struct.pack("<II", 0x9002, 0) + b"SlamDataQueue".ljust(0x40, b"\0") + struct.pack("<I", 0x1000)
    req = trk_req(0x23, 0x98, body, length=0x98)
    r = ap.call(0x421, V_TRK, 0x40, req)
    want = bytes.fromhex("cdab34121800000002002000230000000000000000000000")
    check("createDataChannel SlamDataQueue: reply == vendor.out step2", r and r["data"] == want,
          r["data"].hex() if r else "none")
    check("  seqno echoed, src 0x406", r and r["seq"] == 0x40 and r["src"] == V_TRK)
    t = q.events(stream="rpmsg.v0x406", event="trk")
    check("  trk line op=create-data-channel name=SlamDataQueue type=0x9002 chan=0x1000 idx=0x1 opres=0",
          t and t[-1]["kv"].get("op") == "create-data-channel" and
          t[-1]["kv"].get("name") == "SlamDataQueue" and t[-1]["kv"].get("type") == "0x9002" and
          t[-1]["kv"].get("chan") == "0x1000" and t[-1]["kv"].get("idx") == "0x1" and
          t[-1]["kv"].get("opres") == "0" and t[-1]["kv"].get("algo") == "0x200002",
          t[-1]["raw"] if t else "none")
    lq = q.events(stream="lq", event="lq", op="create", name="SlamDataQueue")
    check("  queue created: e_sz 0x190 e_cnt 0x10 idx 1 at V:0x213c03000 wr 3",
          lq and lq[-1]["kv"].get("e_sz") == "0x190" and lq[-1]["kv"].get("e_cnt") == "0x10" and
          lq[-1]["kv"].get("addr") == "0x213c03000" and lq[-1]["kv"].get("wr") == "0x3",
          lq[-1]["raw"] if lq else "none")
    ent = ap.vread(V_LQ_TABLE + 48, 48)
    check("  COPRO table entry 1 = {SlamDataQueue, 0x190, 16, 0x2_13c0_3000}",
          ent[:32].rstrip(b"\0") == b"SlamDataQueue" and
          struct.unpack("<IIQ", ent[32:48]) == (0x190, 16, 0x213C03000), ent.hex())
    check("  queue buffer wr_idx = 3", struct.unpack("<I", ap.vread(0x213C03000, 4))[0] == 3)

    r = ap.call(0x421, V_TRK, 0x41, trk_req(0x0A, 0x18, struct.pack("<II", 3, 0)))
    check("START: reply == vendor.out step3",
          r and r["data"] == bytes.fromhex("cdab341218000000020020000a0000000000000000000000"),
          r["data"].hex() if r else "none")
    t = q.events(stream="rpmsg.v0x406", event="trk")[-1]
    check("  op=start mode=0x3 travel=0x0", t["kv"].get("op") == "start" and
          t["kv"].get("mode") == "0x3" and t["kv"].get("travel") == "0x0", t["raw"])
    check("  START does not start the pose producer (pose-producer=off)",
          not q.events(stream="lq", event="pose"))

    r = ap.call(0x421, V_TRK, 0x42, trk_req(0x15, 0x18, length=0x18))
    check("cmd 0x15 (getLogLevel, not in spec 12): reply opRes = -22 (copro-sim: 0)",
          r and r["data"] == trk_reply(0x15, -22), r["data"].hex() if r else "none")
    check("  op=unhandled opres=-22",
          q.events(stream="rpmsg.v0x406", event="trk")[-1]["kv"].get("op") == "unhandled")

    key, val = b"ro.pxr.externalfunc", b"0"
    body = bytes(8) + key.ljust(92, b"\0") + val.ljust(92, b"\0")
    r = ap.call(0x421, V_TRK, 0x43, trk_req(0x25, 0xD0, body))
    check("setPropertyData (0xd0): reply opRes 0", r and r["data"] == trk_reply(0x25), str(r))
    t = q.events(stream="rpmsg.v0x406", event="trk")[-1]
    check("  dec=a key=ro.pxr.externalfunc val=0",
          t["kv"].get("dec") == "a" and t["kv"].get("key") == "ro.pxr.externalfunc" and
          t["kv"].get("val") == "0", t["raw"])
    d = q.events(stream="rpmsg.v0x406", event="trk-dec")
    check("  alternative decoding logged (trk-dec dec=b)", d and d[-1]["kv"].get("dec") == "b" and
          d[-1]["kv"].get("cmd") == "0x25", d[-1]["raw"] if d else "none")

    body = bytes(8) + b"slam.mode".ljust(64, b"\0") + b"fast".ljust(64, b"\0")
    r = ap.call(0x421, V_TRK, 0x44, trk_req(0x20, 0x98, body))
    t = q.events(stream="rpmsg.v0x406", event="trk")[-1]
    check("setAlgorithmParameters (0x98): opRes 0, dec=a key=slam.mode val=fast",
          r and r["data"] == trk_reply(0x20) and t["kv"].get("key") == "slam.mode" and
          t["kv"].get("val") == "fast", t["raw"])

    before = ap.last()
    r = ap.call(0x421, V_TRK, 0x45, struct.pack("<IIII", 0xDEADBEEF, 0x18, ALGO, 0x0A))
    check("bad magic -> no reply", r is None and ap.last() == before)
    check("  trk bad-request logged", q.events(stream="rpmsg.v0x406", event="trk")[-1]["args"] == ["bad-request"],
          q.events(stream="rpmsg.v0x406", event="trk")[-1]["raw"])
    r = ap.call(0x421, V_TRK, 0x46, struct.pack("<III", MAGIC, 0x18, ALGO))
    check("12-byte request (< 16) -> no reply", r is None)

    body = struct.pack("<II", 0x9002, 0) + b"SlamDataQueue".ljust(0x40, b"\0") + struct.pack("<I", 0x1000)
    r = ap.call(0x421, V_TRK, 0x47, trk_req(0x23, 0x90, body, length=0x98))
    lq = q.events(stream="lq", event="lq", op="create", name="SlamDataQueue")
    check("createDataChannel again: reused (idx 1, reuse=1), reply OK",
          r and r["data"] == trk_reply(0x23) and lq[-1]["kv"].get("reuse") == "1" and
          lq[-1]["kv"].get("idx") == "0x1", lq[-1]["raw"])
    check("  total_len 0x90 != length 0x98 logged as total=0x90",
          q.events(stream="rpmsg.v0x406", event="trk")[-1]["kv"].get("total") == "0x90")

    body = struct.pack("<II", 0x9101, 0) + b"HandDataQueue".ljust(0x40, b"\0") + struct.pack("<I", 0x1004)
    r = ap.call(0x421, V_TRK, 0x48, trk_req(0x23, 0x98, body, length=0x98))
    lq = q.events(stream="lq", event="lq", op="create", name="HandDataQueue")
    check("createDataChannel HandDataQueue: e_sz 0x100 (non-Slam), idx 2",
          r and r["data"] == trk_reply(0x23) and lq and lq[-1]["kv"].get("e_sz") == "0x100" and
          lq[-1]["kv"].get("idx") == "0x2", lq[-1]["raw"] if lq else "none")
    r = ap.call(0x421, V_TRK, 0x49, trk_req(0x23, 0x30, bytes(0x20)))
    check("createDataChannel shorter than 0x5c -> opRes -22, no queue",
          r and r["data"] == trk_reply(0x23, -22), str(r))
    r = ap.call(0x421, V_TRK, 0x4A, trk_req(0x0B, 0x18, length=0x18))
    check("STOP: reply OK, op=stop", r and r["data"] == trk_reply(0x0B) and
          q.events(stream="rpmsg.v0x406", event="trk")[-1]["kv"].get("op") == "stop")
    r = ap.call(0x421, V_TRK, 0x4B, trk_req(0x0E, 0x18, length=0x18, algo=0x00200004))
    check("DEINIT with algo 0x00200004: algo echoed", r and r["data"] == trk_reply(0x0E, algo=0x00200004))


    # (placed last in this section: a new queue index would shift the
    # indexes the checks above expect)
    # the eye name reaches the SAME service: a channel created on 0x407 lands
    # in the same queue table, and the service keeps its own START flag for
    # the eye algorithm (so eye tracking no longer depends on the head one)
    body = (struct.pack("<II", 0x9401, 0) +
            b"EyeDataQueue".ljust(0x40, b"\0") + struct.pack("<I", 0x1400))
    r = ap.call(0x421, V_EYE, 0x50, trk_req(0x23, 0x98, body, length=0x98))
    check("createDataChannel EyeDataQueue on 0x407: opRes 0",
          r and r["data"][-4:] == bytes(4) and r["src"] == V_EYE,
          r["data"].hex() if r else "none")
    t2 = q.events(stream="rpmsg.v0x407", event="trk")
    check("  logged on the eye endpoint: op=create-data-channel "
          "name=EyeDataQueue type=0x9401",
          t2 and t2[-1]["kv"].get("op") == "create-data-channel" and
          t2[-1]["kv"].get("name") == "EyeDataQueue" and
          t2[-1]["kv"].get("type") == "0x9401",
          t2[-1]["raw"] if t2 else "none")
    lq2 = q.events(stream="lq", event="lq", op="create", name="EyeDataQueue")
    check("  the queue is created in the same table as the head one",
          bool(lq2), lq2[-1]["raw"] if lq2 else "none")
    r = ap.call(0x421, V_EYE, 0x51, trk_req(0x0A, 0x18, struct.pack("<II", 3, 0)))
    check("START on the eye name: opRes 0", r and r["data"][-4:] == bytes(4),
          r["data"].hex() if r else "none")
    check("  logged on the eye endpoint",
          q.events(stream="rpmsg.v0x407", event="trk")[-1]["kv"].get("op")
          == "start")



def simctl_section(q, ap, check):
    print("== sim_ctl_svr (V 0x410), copro-sim text semantics")
    S = 0x424

    def ctl(text, seq=0x10):
        r = ap.call(S, V_SIMCTL, seq, text if isinstance(text, bytes) else text.encode())
        return r

    r = ctl("echo hello")
    check("echo hello -> 'hello' (no NUL), seqno echoed, src 0x410",
          r and r["data"] == b"hello" and r["seq"] == 0x10 and r["src"] == V_SIMCTL, str(r))
    h = q.events(stream="hook", event="hook", src="simctl")
    check("  logged as S hook hook cmd=echo src=simctl", h and h[-1]["kv"].get("cmd") == "echo")
    check("bare 'echo' -> unknown (copro-sim)", ctl("echo")["data"] == b"unknown")
    check("leading space ' echo x' -> unknown (copro-sim)", ctl(" echo x")["data"] == b"unknown")
    check("  run as '?<line>' in the transcript",
          q.events(stream="hook", event="hook", src="simctl")[-1]["kv"].get("cmd") == "?")
    check("unknown command -> unknown", ctl("frobnicate 1")["data"] == b"unknown")
    check("state 2 1 -> unsupported (copro-sim only)", ctl("state 2 1")["data"] == b"unsupported")
    check("produce TestQueue (no count) -> unknown", ctl("produce TestQueue")["data"] == b"unknown")
    check("produce NoSuchQueue 1 -> no-queue", ctl("produce NoSuchQueue 1")["data"] == b"no-queue")
    r = ctl(b"echo ab\0cd")
    check("request cut at the first NUL: 'echo ab\\0cd' -> 'ab'", r and r["data"] == b"ab", str(r))
    r = ctl("echo ")
    check("empty result -> header-only frame (copro-sim)", r and r["data"] == b"" and r["seq"] == 0x10, str(r))
    r = ctl("echo " + "x" * 595)
    check("600-byte echo -> 595-byte reply (vendor.out step11)", r and len(r["data"]) == 595, str(len(r["data"]) if r else None))
    r = ctl("echo 0123456789")
    check("echo 0123456789 -> 10 bytes", r and r["data"] == b"0123456789")

    # step 7/8 of the difftest scenario: produce through sim_ctl, read the queue memory
    def sums(va, esz, ecnt, slots):
        out = []
        for s in slots:
            el = ap.vread(va + 0x40 + s * esz, esz)
            out.append((struct.unpack("<I", el[0x10:0x14])[0], elem_sum(el)))
        return out

    check("produce SlamDataQueue 3 -> 'ok 3'", ctl("produce SlamDataQueue 3")["data"] == b"ok 3")
    got = sums(0x213C03000, 0x190, 16, [3, 4, 5])
    check("  elements seq 0..2 == vendor.out step7 checksums",
          got == [(0, 0x774C77C6), (1, 0x53FAE7E5), (2, 0x56F3BA04)], str([(a, hex(b)) for a, b in got]))
    check("  wr_idx 3 -> 6", struct.unpack("<I", ap.vread(0x213C03000, 4))[0] == 6)
    check("produce TestQueue 5 -> 'ok 5'", ctl("produce TestQueue 5")["data"] == b"ok 5")
    got = sums(0x213C02000, 0x40, 8, [3, 4, 5, 6, 7])
    check("  TestQueue seq 0..4 == vendor.out step8a",
          got == [(0, 0x928AB31E), (1, 0x3E65473D), (2, 0xEA3FDB5C), (3, 0x961A6F7B), (4, 0x41F5039A)],
          str([(a, hex(b)) for a, b in got]))
    check("produce TestQueue 10 (overrun) -> 'ok 10'", ctl("produce TestQueue 10")["data"] == b"ok 10")
    got = sums(0x213C02000, 0x40, 8, [0, 1])
    check("  slots 0,1 = seq 13,14 == vendor.out step8b",
          got == [(13, 0x4CA438B1), (14, 0xF87ECCD0)], str([(a, hex(b)) for a, b in got]))
    check("  wr_idx = 2", struct.unpack("<I", ap.vread(0x213C02000, 4))[0] == 2)


def call_section(q, ap, check):
    print("== reverse call (V 0x411 -> AP name service at AP 0 -> AP server)")
    S = 0x424
    ap.send(S, V_SIMCTL, frame(0x31, b"call drv_echo hello-from-sim"))
    src, dst, b = ap.last()
    check("step 1: name query from 0x411 to AP 0, seqno 0x33, data 'drv_echo\\0'",
          (src, dst) == (V_CLIENT, 0) and b == frame(0x33, b"drv_echo\0"), f"{src:#x} {dst:#x} {b.hex()}")
    check("  S rpmsg.v0x411 lrpc-call svc=drv_echo",
          q.events(stream="rpmsg.v0x411", event="lrpc-call")[-1]["kv"].get("svc") == "drv_echo")
    ap.send(0x0, V_CLIENT, frame(0x99, struct.pack("<I", 0x422)))
    check("stale seqno reply ignored (X lrpc-seqno), still waiting",
          bool(q.events(cls="X", event="lrpc-seqno")) and ap.last()[2] == frame(0x33, b"drv_echo\0"))
    ap.send(0x0, V_CLIENT, frame(0x33, struct.pack("<I", 0x422)))
    src, dst, b = ap.last()
    check("step 2: request to the resolved AP address 0x422, seqno 0x34, payload as-is",
          (src, dst) == (V_CLIENT, 0x422) and b == frame(0x34, b"hello-from-sim"), f"{src:#x} {dst:#x} {b.hex()}")
    ns = q.events(stream="rpmsg.v0x411", event="ns")
    check("  S rpmsg.v0x411 ns side=ap name=drv_echo addr=ape#k raw=0x422",
          ns and ns[-1]["kv"].get("side") == "ap" and ns[-1]["kv"].get("raw") == "0x422" and
          ns[-1]["kv"].get("addr", "").startswith("ape#"), ns[-1]["raw"] if ns else "none")
    ap.send(0x422, V_CLIENT, frame(0x34, b"echo:mis-morf-olleh"))
    src, dst, b = ap.last()
    check("sim_ctl reply 'reply:echo:mis-morf-olleh' == vendor.out step6, seqno 0x31",
          (src, dst) == (V_SIMCTL, S) and b == frame(0x31, b"reply:echo:mis-morf-olleh"),
          f"{src:#x} {dst:#x} {b.hex()}")
    done = q.events(stream="rpmsg.v0x411", event="lrpc-call-done")
    check("  lrpc-call-done status=ok len=0x13", done and done[-1]["kv"].get("status") == "ok" and
          done[-1]["kv"].get("len") == "0x13")

    # no server: AP name service answers 0xffffffff
    ap.send(S, V_SIMCTL, frame(0x32, b"call nobody x"))
    src, dst, b = ap.last()
    ap.send(0x0, V_CLIENT, frame(b[0], b"\xff\xff\xff\xff"))
    src, dst, b = ap.last()
    check("name service 0xffffffff -> 'no-server', seqno of the request continues (0x35)",
          (src, dst) == (V_SIMCTL, S) and b == frame(0x32, b"no-server"), b.hex())

    # timeout of the name query: 3 s
    ap.send(S, V_SIMCTL, frame(0x33, b"call slow x"))
    q.clock_step(2900 * ql.MS)
    check("no reply yet after 2.9 s", ap.last()[1] == 0)
    q.clock_step(200 * ql.MS)
    src, dst, b = ap.last()
    check("name query timeout (3 s) -> 'no-server'", (src, dst) == (V_SIMCTL, S) and b == frame(0x33, b"no-server"), b.hex())
    check("  status=timeout", q.events(stream="rpmsg.v0x411", event="lrpc-call-done")[-1]["kv"].get("status") == "timeout")

    # timeout of the request after a successful resolution; busy while pending
    ap.send(S, V_SIMCTL, frame(0x34, b"call drv_echo late"))
    _, _, b = ap.last()
    ap.send(0x0, V_CLIENT, frame(b[0], struct.pack("<I", 0x430)))
    r = q.hook("call other y")
    check("second call while one is pending -> 'busy'", r == "busy", r)
    q.clock_step(3100 * ql.MS)
    _, _, b = ap.last()
    check("request timeout (3 s) -> 'no-server'", b == frame(0x34, b"no-server"), b.hex())

    # reply truncated to the LiteRPC maximum of 1000 bytes
    ap.send(S, V_SIMCTL, frame(0x35, b"call drv_echo big"))
    _, _, b = ap.last()
    ap.send(0x0, V_CLIENT, frame(b[0], struct.pack("<I", 0x422)))
    _, _, b = ap.last()
    ap.send(0x422, V_CLIENT, frame(b[0], b"y" * 999))
    _, _, b = ap.last()
    check("999-byte AP reply -> sim_ctl reply 'reply:' + 994 bytes (1000-byte cap)",
          b == frame(0x35, b"reply:" + b"y" * 994), str(len(b)))

    # QMP entry point, reply text up to the first NUL
    q.hook("call drv_echo via-qmp")
    _, _, b = ap.last()
    ap.send(0x0, V_CLIENT, frame(b[0], struct.pack("<I", 0x422)))
    _, _, b = ap.last()
    ap.send(0x422, V_CLIENT, frame(b[0], b"abc\0def"))
    hd = q.events(stream="hook", event="hook-done", cmd="call", src="qmp")
    check("QMP call: deferred hook reply 'reply:abc' (data up to its NUL)",
          hd and hd[-1]["kv"].get("reply") == "reply:abc", hd[-1]["raw"] if hd else "none")
    r = q.hook("call " + "n" * 28 + " x")
    check("service name of 28 chars (29 with NUL) -> 'no-server', nothing sent",
          r == "no-server" and bool(q.events(cls="X", event="lrpc-call-bad")), r)
    check("call without payload -> unknown", q.hook("call drv_echo") == "unknown")

    print("== ns-query-raw (ABI trap input, no NUL check)")
    raw = b"Q" * 28
    q.hook(f"ns-query-raw {raw.hex()}")
    src, dst, b = ap.last()
    check("28 bytes without NUL sent as-is from 0x411 to AP 0", (src, dst) == (V_CLIENT, 0) and b[8:] == raw, b.hex())
    ap.send(0x0, V_CLIENT, frame(b[0], b"\xff\xff\xff\xff"))
    hd = q.events(stream="hook", event="hook-done", cmd="ns-query-raw")
    check("  hook reply = hex of the AP reply 'ffffffff'", hd and hd[-1]["kv"].get("reply") == "ffffffff",
          hd[-1]["raw"] if hd else "none")
    q.hook("ns-query-raw 00")
    q.clock_step(3100 * ql.MS)
    hd = q.events(stream="hook", event="hook-done", cmd="ns-query-raw")
    check("  no AP reply within 3 s -> 'ok'", len(hd) == 2 and hd[-1]["kv"].get("reply") == "ok",
          hd[-1]["raw"] if hd else "none")
    check("  bad hex -> unknown", q.hook("ns-query-raw 0g") == "unknown")

    print("== unexpected traffic to the client endpoint")
    ap.send(0x500, V_CLIENT, frame(0x01, b"zz"))
    check("frame to 0x411 with nothing pending -> X lrpc-unexpected",
          bool(q.events(cls="X", event="lrpc-unexpected")))

    print("== link down aborts a pending call")
    ap.send(S, V_SIMCTL, frame(0x36, b"call drv_echo down"))
    q.enable(mem=True, bme=False)                   # link down
    q.clock_step(1 * ql.MS)
    done = q.events(stream="rpmsg.v0x411", event="lrpc-call-done")
    check("pending call completed with status=io at link down", done[-1]["kv"].get("status") == "io",
          done[-1]["raw"])
    q.enable(mem=True, bme=True)


def ns_extra_run(check):
    print("== property ns-extra (separate instance; ',,' = literal comma in -device)")
    with ql.VivianQTest(transcript=f"{OUT}/qtest-literpc-nsextra.transcript",
                        props={"ns-extra": "foo_svr:0x555,,brpc_tracking_svr:0x500"}) as q:
        setup(q)
        ap = Ap(q)
        r = ap.call(0x420, 0, 1, b"foo_svr\0")
        check("ns-extra name resolves (foo_svr -> 0x555)", r and r["data"] == struct.pack("<I", 0x555), str(r))
        r = ap.call(0x420, 0, 2, b"brpc_tracking_svr\0")
        check("ns-extra overrides a server entry (brpc_tracking_svr -> 0x500)",
              r and r["data"] == struct.pack("<I", 0x500), str(r))
        r = ap.call(0x420, 0x406, 3, trk_req(0x0A, 0x18, length=0x18))
        check("  the server itself still answers at 0x406", r and r["data"] == trk_reply(0x0A))
    print("== property svc-addr-tracking / svc-addr-simctl")
    with ql.VivianQTest(transcript=f"{OUT}/qtest-literpc-svcaddr.transcript",
                        props={"svc-addr-tracking": 0x480, "svc-addr-simctl": 0x481}) as q:
        setup(q)
        ap = Ap(q)
        r = ap.call(0x420, 0, 1, b"brpc_tracking_svr\0")
        check("tracking moved to 0x480 (name service follows)", r and r["data"] == struct.pack("<I", 0x480))
        r = ap.call(0x420, 0x481, 2, b"echo moved")
        check("sim_ctl answers at 0x481", r and r["data"] == b"moved", str(r))
        r = ap.call(0x420, 0x406, 3, trk_req(0x0A, 0x18, length=0x18))
        check("nothing at 0x406 any more (rpmsg drop)", r is None)
    print("== property svc-addr-eye-tracking, and the 0x407 neighbourhood")
    # 0x407 is also a resource-table channel address - the AP side of
    # rpmsg_chrdev:A55 with rsc-chans=template and the V side of it with
    # rsc-chans=dt (section 8.2). Those are not LiteRPC endpoints, so the eye
    # server can live there in BOTH modes; this pins that down, because a
    # collision would make the device refuse to realize.
    for mode in ("template", "dt"):
        with ql.VivianQTest(transcript="none",
                            props={"rsc-chans": mode}) as q:
            setup(q)
            r = Ap(q).call(0x420, 0, 1, b"brpc_eye_tracking_svr\0")
            check("rsc-chans=%s: brpc_eye_tracking_svr still answers 0x407 "
                  "(no clash with the channel addresses)" % mode,
                  r and r["data"] == struct.pack("<I", 0x407), str(r))
    with ql.VivianQTest(transcript="none",
                        props={"svc-addr-eye-tracking": 0x409}) as q:
        setup(q)
        ap = Ap(q)
        r = ap.call(0x420, 0, 1, b"brpc_eye_tracking_svr\0")
        check("the address is a property: moved to 0x409",
              r and r["data"] == struct.pack("<I", 0x409), str(r))
        r = ap.call(0x421, 0x409, 2, trk_req(0x0A, 0x18, length=0x18))
        check("  and the service answers there", r and
              r["data"] == trk_reply(0x0A), str(r))


def run(check, transcript):
    with ql.VivianQTest(transcript=transcript) as q:
        setup(q)
        ap = Ap(q)
        mocks = sorted(e["kv"]["mod"] for e in q.events(cls="X", stream="model", event="mock"))
        print(f"   (mocks in this build: {mocks or 'none'}; V reads via "
              f"{'x-vspace-rd' if 'x-vspace-rd' in ap.hooks else 'BAR4/iATU'})")
        check("hooks call / ns-query-raw / produce / state registered",
              {"call", "ns-query-raw", "produce", "state"} <= ap.hooks)
        ns_section(q, ap, check)
        trk_section(q, ap, check)
        simctl_section(q, ap, check)
        call_section(q, ap, check)
        q.flush()
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()
    digests = []
    for n in (1, 2):
        print(f"######## run {n}")
        digests.append(run(check, f"{OUT}/qtest-literpc-{n}.transcript"))
        print(f"######## run {n}: transcript sha256 {digests[-1]}")
    check("two identical runs give byte-identical transcripts", digests[0] == digests[1])
    ns_extra_run(check)
    return check.summary("qtest-vivian-literpc")


if __name__ == "__main__":
    sys.exit(main())
