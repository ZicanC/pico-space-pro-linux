#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-live - live head/controller input on property sim-live (M5.6).

The interactive simulator's full mode drives the model's tracking queues from the guest's
input bridge: struct sim_live records (160 bytes, the datagram copro-sim takes on
COPRO_SIM_LIVE, monado/pico-swan/sim/sim.c) arrive on the chardev named by sim-live and are
published at slam-rate-hz into SlamDataQueue, ConDataQueue and SimCtrlInput with the same
conversions as a replayed recording (vendor/psl_replay.h). This test plays the bridge on a
socket chardev and the AP over qtest, and checks the elements byte by byte against values
computed here:
  1. without sim-live nothing changes: hook "live" says off, ConDataQueue keeps 0x100
  2. with sim-live, before the first record nothing is written; after it, one element per
     SLAM period, position and quaternion in the RAW basis, stamped with the virtual clock
  3. controllers: ConDataQueue 0x300, SimCtrlInput created, the right hand's trigger,
     squeeze, stick and buttons, the left controller parked
  4. a byte stream that starts mid-record resynchronises on the magic; a wrong version is
     counted and dropped
  5. sim-live and sim-replay exclude each other (the device refuses to realize)
"""
import math
import os
import socket
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/a/qtest"
os.makedirs(OUT, exist_ok=True)
MS = ql.MS

MAGIC_RPC = 0x1234ABCD
ALGO_HEAD = 0x00200002
ALGO_CTRL = 0x00200003

checks = 0
failures = []


def check(cond, what, detail=""):
    global checks
    checks += 1
    print(("ok   " if cond else "FAIL ") + what + (" | " + str(detail) if detail and not cond else ""))
    if not cond:
        failures.append(what)


def kv(reply):
    assert reply.startswith("ok "), reply
    return dict(t.partition("=")[::2] for t in reply[3:].split(" "))


def f64(b, off):
    return struct.unpack_from("<d", b, off)[0]


def f32(b, off):
    return struct.unpack_from("<f", b, off)[0]


def close(a, b, tol=1e-9):
    return abs(a - b) <= tol


def frame(seq, data):
    return bytes([seq]) + bytes(7) + bytes(data)


class Ap:
    """The AP side over the debug hooks, as qtest-vivian-replay.py drives it."""

    def __init__(self, q):
        self.q = q
        self.hooks = set(q.hook("help").split())

    def call(self, dst, data, seq=0x11, src=0x421):
        self.q.hook("x-rpmsg-a2v %#x %#x %s" % (src, dst, bytes(frame(seq, data)).hex()))

    def trk(self, cmd, body=b"", length=None, algo=ALGO_HEAD, total=None):
        raw = struct.pack("<IIII", MAGIC_RPC, total if total else (len(body) + 16), algo, cmd) + bytes(body)
        if length is not None:
            raw = raw.ljust(length, b"\0")
        self.call(0x406, raw)

    def create(self, name, algo=ALGO_HEAD):
        body = struct.pack("<II", 0x9002, 0) + name.encode().ljust(0x40, b"\0") + struct.pack("<I", 0x1000)
        self.trk(0x23, body, 0x98, algo=algo, total=0x98)

    def start(self, algo):
        self.trk(0x0A, struct.pack("<II", 3, 0), 0x18, algo=algo, total=0x18)

    def vread(self, va, n):
        if "x-vspace-rd" in self.hooks:
            return bytes.fromhex(self.q.hook("x-vspace-rd %x %x" % (va, n)))
        if not getattr(self, "_iatu", False):
            self.q.iatu_program_reference()
            self._iatu = True
        return self.q.memread(self.q.bar_of_v(va), n)


def queue_addr(q, name):
    ev = q.events(stream="lq", event="lq", op="create", name=name)
    assert ev, "no create event for " + name
    return int(ev[-1]["kv"]["addr"], 16), int(ev[-1]["kv"]["e_sz"], 16)


def wr_idx(ap, va):
    return struct.unpack_from("<I", ap.vread(va, 4))[0]


def slot(ap, va, e_sz, n):
    return ap.vread(va + 0x40 + n * e_sz, e_sz)


def setup(q):
    q.enumerate()
    q.assign_bars()
    q.enable(mem=True, bme=True)
    q.msi_enable(mme=5, mask=0xFFFFFFFF)


def record(seq=1, head=(0.3, 1.5, -0.2), yaw_deg=30.0, ctrl=None, trigger=0.0, squeeze=0.0,
           stick=(0.0, 0.0), buttons=0, flags=0x7, version=1):
    """struct sim_live, built field by field here (not by the code under test)."""
    h = math.radians(yaw_deg) / 2
    q = (0.0, math.sin(h), 0.0, math.cos(h))                  # x y z w, yaw about +Y
    cp, cq = ctrl or (head, q)
    b = struct.pack("<IIII", 0x564C5350, version, seq, flags)
    b += struct.pack("<3d4d", *head, *q)
    b += struct.pack("<3d4d", *cp, *cq)
    b += struct.pack("<4fI3f", trigger, squeeze, stick[0], stick[1], buttons, 0.0, 0.0, 1.0)
    assert len(b) == 160
    return b


class Bridge:
    """The guest's input bridge, played on the client side of a socket chardev."""

    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        end = time.time() + 10
        while True:
            try:
                self.s.connect(path)
                break
            except OSError:
                if time.time() > end:
                    raise
                time.sleep(0.05)

    def send(self, q, data):
        self.s.sendall(data)
        time.sleep(0.15)               # let QEMU's main loop read the socket
        q.hook("live")                 # and come back through the qtest loop once


def live_dev(tag):
    path = "/tmp/qtest-live-%d-%s.sock" % (os.getpid(), tag)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    return path, ["-chardev", "socket,id=live,path=%s,server=on,wait=off" % path]


# =============================================================================
print("== 1. off by default")
with ql.VivianQTest(transcript=f"{OUT}/live-off.transcript") as q:
    setup(q)
    ap = Ap(q)
    st = kv(q.hook("live"))
    check(st["live"] == "off" and st["msgs"] == "0", "no sim-live: hook live reports off: %s" % st)
    ap.create("ConDataQueue", algo=ALGO_CTRL)
    _va, esz = queue_addr(q, "ConDataQueue")
    check(esz == 0x100, "and ConDataQueue keeps its 0x100 elements (0x%x)" % esz)
    ap.start(ALGO_CTRL)
    check(not q.events(stream="lq", event="lq", op="create", name="SimCtrlInput"),
          "and starting the controller service creates no SimCtrlInput")

print()
print("== 2. head: one element per SLAM period after the first record")
path, extra = live_dev("head")
with ql.VivianQTest(transcript=f"{OUT}/live-head.transcript",
                    props={"sim-live": "live", "slam-rate-hz": 100}, extra_args=extra) as q:
    setup(q)
    ap = Ap(q)
    br = Bridge(path)
    ap.create("SlamDataQueue")
    va, esz = queue_addr(q, "SlamDataQueue")
    ap.start(ALGO_HEAD)
    w0 = wr_idx(ap, va)
    q.clock_step(35 * MS)
    check(wr_idx(ap, va) == w0, "before the first record nothing is written (wr %d)" % wr_idx(ap, va))
    br.send(q, record(seq=7))
    st = kv(q.hook("live"))
    check(st["live"] == "on" and st["msgs"] == "1" and st["seq"] == "7",
          "the record arrived: %s" % st)
    q.clock_step(30 * MS)
    w1 = wr_idx(ap, va)
    check(w1 - w0 == 3, "30 ms at 100 Hz: three elements (wr %d -> %d)" % (w0, w1))
    el = slot(ap, va, esz, w1 - 1)
    a = el[0x20:]
    check(close(f64(a, 0x08), 1.5) and close(f64(a, 0x10), -0.3) and close(f64(a, 0x18), -0.2),
          "position (0.3, 1.5, -0.2) in the RAW basis (y, -x, z): %s" % [f64(a, 0x08), f64(a, 0x10), f64(a, 0x18)])
    c, s_ = math.cos(math.radians(15)), math.sin(math.radians(15))
    check(close(f64(a, 0x20), c) and close(f64(a, 0x28), s_) and close(f64(a, 0x30), 0.0)
          and close(f64(a, 0x38), 0.0),
          "a 30 degree yaw about room +Y: w x y z = (cos 15, sin 15, 0, 0) in the raw basis: %s"
          % [f64(a, 0x20), f64(a, 0x28), f64(a, 0x30), f64(a, 0x38)])
    check(a[0x40] == 1 and a[0x41] == 1, "status40 and confidence 1")
    ts = struct.unpack_from("<q", el, 8)[0]
    check(ts > 0 and ts == struct.unpack_from("<q", a, 0)[0],
          "the element and its algo_result carry the same virtual-clock stamp (%d)" % ts)
    check(struct.unpack_from("<q", a, 0x70)[0] == ts - 10 * MS,
          "pose2 is stamped one SLAM period earlier")
    check(all(close(f64(a, off), 0.0) for off in range(0xe0, 0x140, 8)),
          "velocities and accelerations are zero (the bridge sends poses only)")
    br.send(q, record(seq=8, head=(0.0, 1.0, 0.0), yaw_deg=0.0))
    q.clock_step(10 * MS)
    a = slot(ap, va, esz, wr_idx(ap, va) - 1)[0x20:]
    check(close(f64(a, 0x08), 1.0) and close(f64(a, 0x10), 0.0) and close(f64(a, 0x20), 1.0),
          "the next element follows the newest record: %s" % [f64(a, 0x08), f64(a, 0x10), f64(a, 0x20)])

print()
print("== 3. controllers and buttons")
path, extra = live_dev("ctrl")
with ql.VivianQTest(transcript=f"{OUT}/live-ctrl.transcript",
                    props={"sim-live": "live", "slam-rate-hz": 100}, extra_args=extra) as q:
    setup(q)
    ap = Ap(q)
    br = Bridge(path)
    ap.create("ConDataQueue", algo=ALGO_CTRL)
    cva, cesz = queue_addr(q, "ConDataQueue")
    check(cesz == 0x300, "with sim-live ConDataQueue is created 0x300 wide, as for a recording (0x%x)" % cesz)
    ap.start(ALGO_CTRL)
    sva, sesz = queue_addr(q, "SimCtrlInput")
    check(sesz == 0x40, "starting the controller service creates SimCtrlInput (0x%x)" % sesz)
    br.send(q, record(seq=1, ctrl=((0.1, 1.3, -0.5), (0.0, 0.0, 0.0, 1.0)), trigger=1.0, squeeze=0.5,
                      stick=(0.25, -0.5), buttons=0x80))
    c0, s0 = wr_idx(ap, cva), wr_idx(ap, sva)
    q.clock_step(10 * MS)
    check(wr_idx(ap, cva) == c0 + 1 and wr_idx(ap, sva) == s0 + 2,
          "one refresh: one pose element and two button elements (wr %d->%d, %d->%d)"
          % (c0, wr_idx(ap, cva), s0, wr_idx(ap, sva)))
    el = slot(ap, cva, cesz, c0)
    left, right = el[0x20:], el[0x190:]
    check(close(f64(right, 0x08), 1.3) and close(f64(right, 0x10), -0.1) and close(f64(right, 0x18), -0.5),
          "the right controller (0.1, 1.3, -0.5) in the RAW basis at +0x190: %s"
          % [f64(right, 0x08), f64(right, 0x10), f64(right, 0x18)])
    check(close(f64(left, 0x08), 0.90) and close(f64(left, 0x10), 0.25) and close(f64(left, 0x18), -0.20),
          "the left controller is parked at (-0.25, 0.90, -0.20), as copro-sim parks it: %s"
          % [f64(left, 0x08), f64(left, 0x10), f64(left, 0x18)])
    b1 = slot(ap, sva, sesz, s0 + 1)
    check(struct.unpack_from("<I", b1, 8)[0] == 1 and struct.unpack_from("<I", b1, 0x0c)[0] == 0x80,
          "hand 1 (right) carries the buttons mask 0x80 (trigger touch)")
    check(close(f32(b1, 0x10), 1.0) and close(f32(b1, 0x14), 0.5) and close(f32(b1, 0x18), 0.25)
          and close(f32(b1, 0x1c), -0.5),
          "trigger, squeeze, stick: %s" % [f32(b1, 0x10), f32(b1, 0x14), f32(b1, 0x18), f32(b1, 0x1c)])
    check(struct.unpack_from("<I", b1, 0x20)[0] == 100 and struct.unpack_from("<I", b1, 0x24)[0] == 0,
          "battery 100, connected")
    b0 = slot(ap, sva, sesz, s0)
    check(struct.unpack_from("<I", b0, 8)[0] == 0 and struct.unpack_from("<I", b0, 0x0c)[0] == 0
          and close(f32(b0, 0x10), 0.0),
          "hand 0 (left): no buttons, no trigger")

print()
print("== 4. resynchronisation and bad records")
path, extra = live_dev("sync")
with ql.VivianQTest(transcript=f"{OUT}/live-sync.transcript",
                    props={"sim-live": "live"}, extra_args=extra) as q:
    setup(q)
    br = Bridge(path)
    br.send(q, b"\x01\x02\x03\x04\x05\x06\x07" + record(seq=3)[:100])
    st = kv(q.hook("live"))
    check(st["msgs"] == "0", "seven stray bytes and a partial record: nothing taken yet: %s" % st)
    br.send(q, record(seq=3)[100:])
    st = kv(q.hook("live"))
    check(st["msgs"] == "1" and st["seq"] == "3" and int(st["bad"]) == 7,
          "the record after the stray bytes is taken, the seven bytes counted: %s" % st)
    br.send(q, record(seq=4, version=2) + record(seq=5, head=(1.0, 1.25, 2.0)))
    st = kv(q.hook("live"))
    check(st["msgs"] == "2" and st["seq"] == "5" and int(st["bad"]) == 8 and st["head"] == "1.000,1.250,2.000",
          "a record of another version is counted and dropped, the next one taken: %s" % st)
    check(any("why=live-resync" in l for l in q.transcript_lines()), "the first resync is logged")

print()
print("== 5. sim-live and sim-replay exclude each other")
path, extra = live_dev("excl")
try:
    with ql.VivianQTest(transcript="none", props={"sim-live": "live", "sim-replay": "/nonexistent"},
                        extra_args=extra) as q:
        refused = False
except ql.QTestError as e:
    refused = True
    print("     (expected) %s" % e)
check(refused, "the device does not realize with both")

print()
print("# %d checks, %d failed" % (checks, len(failures)))
print("qtest-vivian-live: %s" % ("PASS" if not failures else "FAIL"))
sys.exit(1 if failures else 0)
