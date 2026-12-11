#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-sensor - SERVICES layer, stage B8: sensor_vivian_svr of vivian-ep
(docs/b8-sensor-spec.md 2 and 4, docs/b8-model.md).

The test plays the AP at the rpmsg level (hooks x-rpmsg-a2v / x-rpmsg-v2a-last, as
qtest-vivian-literpc.py) and reads Vivian memory the way the AP does: the COPRO table
and the sensor-hub SRAM (imu_raw_q buffer, V:0x2040_0000) through BAR4 after programming
the reference iATU windows. Checks: the service is passive until used; OPEN / CONFIG /
CLOSE wire format and transcript lines; queue registration before the OPEN reply; the
synthetic events against the formulas of spec 4.2 / 4.3 (computed here independently);
step hooks and their replies; fault injection; timer mode on the virtual clock; link
down; two identical runs give byte-identical transcripts. The exhaustive per-type and
fault matrix is in svc-unit/test-sensor.c.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-sensor.py
"""

import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/a/qtest"
MAGIC, W8 = 0x1234ABCD, 0x00100004
V_SNS = 0x412
TBL = 0x213C00000
QBUF = 0x213C02000
IMU = 0x20400000
TS0 = 1_000_000_000_000
NAME = b"sensor_vivian_svr"


def frame(seq, data):
    return bytes([seq]) + bytes(7) + bytes(data)


def hdr(total, cmd):
    return struct.pack("<IIII", MAGIC, total, W8, cmd)


def open_req(flick):
    return (hdr(0x60, 1) + struct.pack("<II", 128, int(flick)) + NAME.ljust(32, b"\0") +
            NAME.ljust(32, b"\0") + struct.pack("<IBBH", 0x1380 if flick else 0xC0, int(flick),
                                                int(flick), 0))


def config_req(chl, typ, client, rate, p=(0, 0, 0, 0)):
    return hdr(0x38, 2) + struct.pack("<IIIIQ4I", chl, typ, client, 0, rate, *p)


def close_req(chl, flick, client):
    return hdr(0x20, 3) + struct.pack("<IIII", chl, int(flick), client, 0)


def short_reply(res):
    return struct.pack("<IIIi", MAGIC, 0x18, W8, res) + bytes(8)


def open_reply(res, chl, client, name):
    return (struct.pack("<IIIiIIi", MAGIC, 0x40, W8, res, chl, 0, client) +
            name.ljust(32, b"\0") + bytes(4))


def ev_common(typ, ts, cnt=0):
    e = bytearray(192)
    struct.pack_into("<IIiIQ", e, 0, 1, 0, typ, cnt, ts)
    return e


def ev1(n, ts):
    e = ev_common(1, ts)
    struct.pack_into("<4f", e, 0x18, (n % 64 - 32) * 0.25, 9.75, -0.5 * (n % 8), 25 + 0.125 * (n % 16))
    struct.pack_into("<Q", e, 0x30, n + 1)
    return bytes(e)


def ev2(n, ts):
    e = ev_common(2, ts)
    struct.pack_into("<4f", e, 0x18, (n % 128 - 64) * 0.015625, ((3 * n) % 128 - 64) * 0.0078125,
                     0.5, 25 + 0.125 * (n % 16))
    struct.pack_into("<Q", e, 0x30, n + 1)
    return bytes(e)


def ev6(n, ts):
    e = ev_common(6, ts)
    k = n // 2
    struct.pack_into("<B3h3hhBBBQ", e, 0x18, 1 + n % 2, (3 * k) % 2001 - 1000, -(k % 501), 250,
                     k % 257 - 128, 2048, -((5 * k) % 1001), k % 64, k & 0xFF, (k + 1) & 0xFF, 0,
                     ts - 500000)
    return bytes(e)


def ev7(n, ts):
    e = ev_common(7, ts)
    e[0x18] = 1
    e[0x1A] = (n + 1) & 0xFF
    struct.pack_into("<Q", e, 0x1C, ts - 500000)
    struct.pack_into("<3h3h3Hh", e, 0x28, (3 * n) % 2001 - 1000, -(n % 501), 250, n % 257 - 128,
                     2048, -((5 * n) % 1001), 32768 + n % 512, 32768 - n % 256, 33000, n % 64)
    return bytes(e)


def ev11(n, ts, p):
    e = ev_common(11, ts)
    struct.pack_into("<3H", e, 0x18, p[1] & 0xFFFF, p[1] >> 16, p[2] & 0xFFFF)
    struct.pack_into("<13H", e, 0x30, *[(1000 * (i + 1) + n) & 0xFFFF for i in range(13)])
    return bytes(e)


def ev12(n, ts, p):
    e = ev_common(12, ts, cnt=10)
    for j in range(10):
        s = 10 * n + j
        struct.pack_into("<3H", e, 0x18 + 10 * j, 2048 + (37 * s) % 1024, p[0] & 0xFFFF, p[0] >> 16)
    return bytes(e)


def ev13(n, ts):
    e = bytearray(4992)
    struct.pack_into("<IIiIQii", e, 0, 1, 0, 13, 0, ts, 2700 + n % 3800, n % 1000)
    for o in range(0x30, 0x1364):
        e[o] = (7 * o + n) & 0xFF
    struct.pack_into("<3f", e, 0x1364, 0.25, 0.5, 0.75)
    return bytes(e)


class Ap:
    def __init__(self, q):
        self.q = q
        self.seq = 0x20
        self.iatu = False

    def call(self, src, dst, data):
        self.seq = (self.seq + 1) & 0xFF
        before = len(self.q.events(stream=f"rpmsg.v{dst:#x}", event="rpmsg", dir="v2a"))
        self.q.hook(f"x-rpmsg-a2v {src:#x} {dst:#x} {frame(self.seq, data).hex()}")
        after = len(self.q.events(stream=f"rpmsg.v{dst:#x}", event="rpmsg", dir="v2a"))
        if after == before:
            return None
        parts = self.q.hook("x-rpmsg-v2a-last").split(" ")
        b = bytes.fromhex(parts[2])
        if int(parts[0], 16) != dst or int(parts[1], 16) != src or b[0] != self.seq:
            return None
        return b[8:]

    def vread(self, va, n):
        if not self.iatu:
            self.q.iatu_program_reference()
            self.iatu = True
        return self.q.memread(self.q.bar_of_v(va), n)

    def entry(self, idx):
        e = self.vread(TBL + 48 * idx, 48)
        return e[:32].rstrip(b"\0").decode("latin1"), *struct.unpack("<IIQ", e[32:48])

    def imu_wr(self):
        return struct.unpack("<I", self.vread(IMU, 4))[0]

    def imu_slot(self, slot):
        return self.vread(IMU + 0x40 + 192 * (slot % 128), 192)

    def sns(self):
        return self.q.events(stream="rpmsg.v0x412", event="sns")


def setup(q):
    q.enumerate()
    q.assign_bars()
    q.enable(mem=True, bme=True)
    q.msi_enable(mme=5, mask=0xFFFFFFFF)


def passive_section(q, ap, check):
    print("== passive until used")
    lines = q.transcript_lines()
    check("no sensor line after realize, reset and link up",
          not any(" sns" in l or "imu_raw_q" in l or "sns-" in l for l in lines))
    words = set(q.hook("help").split())
    check("hooks sensor-emit / sensor-burst / sensor-fault / sensor-state registered",
          {"sensor-emit", "sensor-burst", "sensor-fault", "sensor-state"} <= words)
    check("COPRO table entry 1 empty before the first OPEN", ap.entry(1) == ("", 0, 0, 0), str(ap.entry(1)))
    check("sensor-emit 1 1 -> not-enabled 1", q.hook("sensor-emit 1 1") == "not-enabled 1")
    check("sensor-state: run=step clients=0", q.hook("sensor-state").startswith("run=step clients=0"),
          q.hook_reply())
    r = ap.call(0x430, 0, NAME + b"\0")
    check("name service: sensor_vivian_svr -> 0x412", r == struct.pack("<I", V_SNS), str(r))


def rpc_section(q, ap, check):
    print("== OPEN / CONFIG / CLOSE")
    r = ap.call(0x430, V_SNS, open_req(False))
    check("OPEN: reply 0x40 bytes {magic, 0x40, 0x00100004, 0, chl 1, 0, client 1, 'imu_raw_q' + NULs}",
          r == open_reply(0, 1, 1, b"imu_raw_q"), r.hex() if r else "none")
    check("  COPRO table entry 1 = {imu_raw_q, 0xc0, 128, V:0x2040_0000} (read through BAR4)",
          ap.entry(1) == ("imu_raw_q", 0xC0, 128, IMU), str(ap.entry(1)))
    check("  buffer wr_idx = 3", ap.imu_wr() == 3)
    lq = q.events(stream="lq", event="lq", op="create", name="imu_raw_q")
    check("  S lq lq op=create name=imu_raw_q idx=0x1 e_sz=0xc0 e_cnt=0x80 addr=0x20400000 wr=0x3 ext=1",
          lq and lq[-1]["kv"] == {"op": "create", "name": "imu_raw_q", "idx": "0x1", "e_sz": "0xc0",
                                  "e_cnt": "0x80", "addr": "0x20400000", "wr": "0x3", "ext": "1"},
          lq[-1]["raw"] if lq else "none")
    s = ap.sns()
    check("  S rpmsg.v0x412 sns op=open ... q=imu_raw_q res=0, after the lq create line",
          s and s[-1]["kv"] == {"op": "open", "len": "0x60", "elem_cnt": "0x80", "is_ap": "0x0",
                                "inst": "sensor_vivian_svr", "lq": "sensor_vivian_svr", "e_sz": "0xc0",
                                "is_ddr": "0x0", "is_flick": "0x0", "chl": "0x1", "client": "0x1",
                                "q": "imu_raw_q", "res": "0"} and lq[-1]["seq"] < s[-1]["seq"],
          s[-1]["raw"] if s else "none")
    r = ap.call(0x431, V_SNS, open_req(True))
    check("OPEN is_flick: chl 2, client 2, 'flick_data_q'", r == open_reply(0, 2, 2, b"flick_data_q"),
          r.hex() if r else "none")
    check("  COPRO table entry 2 = {flick_data_q, 0x1380, 128, V:0x2_13c0_3000}",
          ap.entry(2) == ("flick_data_q", 0x1380, 128, QBUF + 0x1000), str(ap.entry(2)))
    r = ap.call(0x430, V_SNS, config_req(1, 1, 1, 0xFA000))
    check("CONFIG type 1 @ 1000 Hz: reply 0x18 bytes, result 0", r == short_reply(0), r.hex() if r else "none")
    check("  sns op=config chl=0x1 type=0x1 client=0x1 rate=0xfa000 p=[0x0,0x0,0x0,0x0] res=0",
          ap.sns()[-1]["kv"] == {"op": "config", "len": "0x38", "chl": "0x1", "type": "0x1",
                                 "client": "0x1", "rate": "0xfa000", "p": "[0x0,0x0,0x0,0x0]", "res": "0"},
          ap.sns()[-1]["raw"])
    r = ap.call(0x430, V_SNS, config_req(1, 1, 9, 0xFA000))
    check("CONFIG unknown client -> -1", r == short_reply(-1))
    r = ap.call(0x430, V_SNS, config_req(1, 16, 1, 0xFA000))
    check("CONFIG type 16 -> -1", r == short_reply(-1))
    r = ap.call(0x430, V_SNS, hdr(0x18, 7) + bytes(8))
    check("unknown command -> 0x18 bytes, -1 (op=unhandled)", r == short_reply(-1) and
          ap.sns()[-1]["kv"].get("op") == "unhandled")
    r = ap.call(0x430, V_SNS, struct.pack("<IIII", 0xDEADBEEF, 0x60, W8, 1) + bytes(0x50))
    x = q.events(cls="X", stream="rpmsg.v0x412", event="sns-bad-request")
    check("bad magic -> 0x18 bytes, -1, 'X rpmsg.v0x412 sns-bad-request ... why=header'",
          r == short_reply(-1) and x and x[-1]["kv"].get("why") == "header", x[-1]["raw"] if x else "none")
    r = ap.call(0x430, V_SNS, open_req(False)[:0x5C])
    check("OPEN shorter than 0x60 -> -1 (why=short)", r == short_reply(-1) and
          q.events(cls="X", event="sns-bad-request")[-1]["kv"].get("why") == "short")


def data_section(q, ap, check):
    print("== synthetic events (step mode)")
    p11 = (0, 512 | 77 << 16, 35970, 0)
    p12 = (512 | 500 << 16, 0, 0, 0)
    ok = all(ap.call(0x430, V_SNS, config_req(1, t, 1, 0xFA000, p)) == short_reply(0)
             for t, p in ((2, (0,) * 4), (6, (0,) * 4), (7, (0,) * 4), (11, p11), (12, p12)))
    check("types 2, 6, 7, 11 (again/atime/astep), 12 (fgain/ftime) configured", ok)
    check("sensor-emit 1,2,6,7,11,12 4 -> ok 24", q.hook("sensor-emit 1,2,6,7,11,12 4") == "ok 24",
          q.hook_reply())
    check("  wr_idx 3 -> 27", ap.imu_wr() == 27, str(ap.imu_wr()))
    bad = []
    for k in range(4):
        ts = TS0 + k * 1_000_000
        want = [ev1(k, ts), ev2(k, ts), ev6(k, ts), ev7(k, ts), ev11(k, ts, p11), ev12(k, ts, p12)]
        for i, w in enumerate(want):
            got = ap.imu_slot(3 + 6 * k + i)
            if got != w:
                bad.append((k, i, got.hex(), w.hex()))
    check("  24 slots (192 bytes each) byte-identical to the spec formulas, in emit order", not bad,
          str(bad[:1]))
    em = q.events(cls="S", stream="lq", event="sns-emit")
    check("  24 'S lq sns-emit type= n= q=imu_raw_q slot=' lines; first type=0x1 n=0x0 slot=0x3",
          len(em) == 24 and em[0]["kv"] == {"type": "0x1", "n": "0x0", "q": "imu_raw_q", "slot": "0x3"} and
          em[-1]["kv"] == {"type": "0xc", "n": "0x3", "q": "imu_raw_q", "slot": "0x1a"},
          em[-1]["raw"] if em else "none")

    r = ap.call(0x430, V_SNS, config_req(1, 2, 1, 0x7D000))
    check("rate change type 2 -> 500 Hz, 2 more events: timestamp step 2 000 000 ns, n continues",
          r == short_reply(0) and q.hook("sensor-emit 2 2") == "ok 2" and
          ap.imu_slot(27) == ev2(4, TS0 + 4_000_000) and ap.imu_slot(28) == ev2(5, TS0 + 6_000_000))
    r = ap.call(0x430, V_SNS, config_req(1, 1, 1, 0))
    check("rate 0 disables type 1 (sensor-emit -> not-enabled 1); others unaffected",
          r == short_reply(0) and q.hook("sensor-emit 1 1") == "not-enabled 1" and
          q.hook("sensor-emit 6 1") == "ok 1")
    check("sensor-emit limits: 65 -> too-many; bad list -> unknown",
          q.hook("sensor-emit 2 65") == "too-many" and q.hook("sensor-emit 2,zz 1") == "unknown")
    wr0 = ap.imu_wr()
    check("sensor-burst 2 200 -> ok 200; wr_idx = (wr + 200) mod 128", q.hook("sensor-burst 2 200") == "ok 200" and
          ap.imu_wr() == (wr0 + 200) % 128, f"{wr0} -> {ap.imu_wr()}")
    check("  newest slot = sample 6 + 199 at 500 Hz steps",
          ap.imu_slot(wr0 + 199) == ev2(205, TS0 + 4_000_000 + 201 * 2_000_000))
    check("sensor-burst 2 1025 -> too-many", q.hook("sensor-burst 2 1025") == "too-many")

    r = ap.call(0x431, V_SNS, config_req(2, 13, 2, 0x2800, (0, 0x11, 0x22, 0)))
    check("flick client: CONFIG type 13 @ 10 Hz; sensor-emit 13 3 -> ok 3",
          r == short_reply(0) and q.hook("sensor-emit 13 3") == "ok 3", q.hook_reply())
    fq = QBUF + 0x1000
    got = ap.vread(fq + 0x40 + 4 * 4992, 4992)
    check("  flick_data_q slot 4 = type 13 sample 1 (4992 bytes), wr_idx 6",
          got == ev13(1, TS0 + 1024000000000 // 0x2800) and
          struct.unpack("<I", ap.vread(fq, 4))[0] == 6)
    st = q.hook("sensor-state")
    check("sensor-state lists both clients and type 2", "client 1 chl=1" in st and "client 2 chl=2" in st and
          "type 2 en=1 rate=0x7d000 n=206" in st, st)


def fault_section(q, ap, check):
    print("== fault injection (never active by default)")
    check("sensor-fault open-result -1 -> ok", q.hook("sensor-fault open-result -1") == "ok")
    r = ap.call(0x432, V_SNS, open_req(False))
    check("  next OPEN: result -1, empty name, no ids; fault=open-result logged",
          r == open_reply(-1, 0, 0, b"") and ap.sns()[-1]["kv"].get("fault") == "open-result",
          r.hex() if r else "none")
    q.hook("sensor-fault open-result-only -1")
    r = ap.call(0x432, V_SNS, open_req(False))
    check("open-result-only -1: result -1 but name and client 3 present",
          r == open_reply(-1, 1, 3, b"imu_raw_q"), r.hex() if r else "none")
    q.hook("sensor-fault config-result -2")
    r = ap.call(0x432, V_SNS, config_req(1, 3, 3, 0x19000))
    check("config-result -2: result -2, not applied", r == short_reply(-2) and
          q.hook("sensor-emit 3 1") == "not-enabled 3")
    q.hook("sensor-fault drop-reply config")
    r = ap.call(0x432, V_SNS, config_req(1, 3, 3, 0x19000))
    check("drop-reply config: no reply at all", r is None and ap.sns()[-1]["kv"].get("fault") == "drop-reply")
    r = ap.call(0x432, V_SNS, close_req(1, False, 3))
    check("CLOSE client 3 -> 0", r == short_reply(0))
    q.hook("sensor-fault open-name-raw")
    r = ap.call(0x432, V_SNS, open_req(False))
    check("open-name-raw: 32 name bytes without NUL (the stock kernel must never see this)",
          r and len(r) == 0x40 and b"\0" not in r[0x1C:0x3C] and r[0x1C:0x25] == b"imu_raw_q")
    r = ap.call(0x432, V_SNS, close_req(1, False, 3))
    check("  close", r == short_reply(0))
    check("ns-hide on: name service answers 0xffffffff", q.hook("sensor-fault ns-hide on") == "ok" and
          ap.call(0x432, 0, NAME + b"\0") == b"\xff\xff\xff\xff")
    check("ns-hide off: 0x412 again", q.hook("sensor-fault ns-hide off") == "ok" and
          ap.call(0x432, 0, NAME + b"\0") == struct.pack("<I", V_SNS))
    check("unknown fault name -> unknown", q.hook("sensor-fault nosuch 1") == "unknown")


def close_section(q, ap, check):
    print("== CLOSE, link down")
    r = ap.call(0x431, V_SNS, close_req(2, True, 2))
    check("CLOSE flick client -> 0; sns op=close is_flick=0x1 client=0x2 res=0", r == short_reply(0) and
          ap.sns()[-1]["kv"] == {"op": "close", "len": "0x20", "chl": "0x2", "is_flick": "0x1",
                                 "client": "0x2", "res": "0"}, ap.sns()[-1]["raw"])
    check("  type 13 no longer enabled", q.hook("sensor-emit 13 1") == "not-enabled 13")
    wr = ap.imu_wr()
    q.enable(mem=True, bme=False)                   # link down
    check("link down: 'sns op=link-drop clients=0x1'", ap.sns()[-1]["kv"] == {"op": "link-drop", "clients": "0x1"},
          ap.sns()[-1]["raw"])
    q.enable(mem=True, bme=True)
    check("  enable state gone, queue kept (entry and wr_idx)", q.hook("sensor-emit 2 1") == "not-enabled 2" and
          ap.entry(1) == ("imu_raw_q", 0xC0, 128, IMU) and ap.imu_wr() == wr)
    r = ap.call(0x430, V_SNS, open_req(False))
    check("  OPEN after the link cycle: client 1 again, queue reused", r == open_reply(0, 1, 1, b"imu_raw_q") and
          q.events(stream="lq", event="lq", op="create", name="imu_raw_q")[-1]["kv"].get("reuse") == "1")
    ok = ap.call(0x430, V_SNS, config_req(1, 1, 1, 0xFA000)) == short_reply(0)
    check("  new session: n = 0, ts = TS0", ok and q.hook("sensor-emit 1 1") == "ok 1" and
          ap.imu_slot(wr) == ev1(0, TS0))
    r = ap.call(0x430, V_SNS, close_req(1, False, 1))
    check("  CLOSE -> 0", r == short_reply(0))


def timer_run(check):
    print("== sensor-run=timer (virtual clock)")
    with ql.VivianQTest(transcript=f"{OUT}/qtest-sensor-timer.transcript",
                        props={"sensor-run": "timer"}) as q:
        setup(q)
        ap = Ap(q)
        ap.call(0x430, V_SNS, open_req(False))
        q.clock_step(30 * ql.MS)
        check("no events before a CONFIG", ap.imu_wr() == 3)
        ok = (ap.call(0x430, V_SNS, config_req(1, 1, 1, 0xFA000)) == short_reply(0) and
              ap.call(0x430, V_SNS, config_req(1, 2, 1, 0x7D000)) == short_reply(0))
        q.clock_step(20 * ql.MS)
        check("20 ms of virtual time: 20 events @ 1000 Hz + 10 @ 500 Hz", ok and ap.imu_wr() == 33,
              str(ap.imu_wr()))
        bad = 0
        seen = {1: [], 2: []}
        for i in range(30):
            e = ap.imu_slot(3 + i)
            t, = struct.unpack_from("<i", e, 8)
            n = struct.unpack_from("<Q", e, 0x30)[0] - 1
            want = ev1(n, TS0 + n * 1_000_000) if t == 1 else ev2(n, TS0 + n * 2_000_000)
            bad += e != want
            seen.setdefault(t, []).append(n)
        check("  every event matches the formulas; per-type sample numbers strictly increasing from 0",
              not bad and seen[1] == list(range(20)) and seen[2] == list(range(10)), str(seen))
        check("  timer events are background lines (B lq sns-emit ... src=timer), none in class S",
              q.events(cls="B", stream="lq", event="sns-emit") and
              not q.events(cls="S", stream="lq", event="sns-emit"))
        r = ap.call(0x430, V_SNS, close_req(1, False, 1))
        q.clock_step(20 * ql.MS)
        check("CLOSE stops production", r == short_reply(0) and ap.imu_wr() == 33 and
              q.events(cls="B", stream="lq", event="sns-timer")[-1]["kv"].get("op") == "stop")
    print("== bad property values are refused at realize")
    for prop in ({"sensor-run": "fast"}, {"sensor-flick": "x"}):
        try:
            with ql.VivianQTest(props=prop) as q:
                q.enumerate()
            started = True
        except Exception:                           # QEMU exits: the pipe breaks
            started = False
        check(f"{prop} -> device not created", not started)


def run(check, transcript):
    with ql.VivianQTest(transcript=transcript) as q:
        setup(q)
        ap = Ap(q)
        ap.vread(TBL, 8)                             # program the windows before the checks
        passive_section(q, ap, check)
        rpc_section(q, ap, check)
        data_section(q, ap, check)
        fault_section(q, ap, check)
        close_section(q, ap, check)
        q.flush()
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()
    digests = []
    for n in (1, 2):
        print(f"######## run {n}")
        digests.append(run(check, f"{OUT}/qtest-sensor-{n}.transcript"))
        print(f"######## run {n}: transcript sha256 {digests[-1]}")
    check("two identical runs give byte-identical transcripts", digests[0] == digests[1])
    timer_run(check)
    return check.summary("qtest-vivian-sensor")


if __name__ == "__main__":
    sys.exit(main())
