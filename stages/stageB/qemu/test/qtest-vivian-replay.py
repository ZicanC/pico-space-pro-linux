#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-replay - the model playing a simulator recording (M4).

Rules under test: simulator/docs/backend-replay.md (the simulator session's
document, not ours); the other back end that follows them is copro-sim. Model
notes and the differences between the two back ends: docs/m4-replay.md.

What this covers without a guest:
  * off by default: with no sim-replay property nothing changes - the replay
    hook says so, no queue gains a replayed element, the queues keep their
    old geometry, and the simulation-clock algorithm id is answered the way
    any unknown id is (opRes -22), so a device that knows nothing about the
    simulator is not imitated;
  * the pack is read with the simulator's own reader: the stream counts and
    the header fields the model reports back must be the ones the generator
    wrote (userspace/tools/replay-pack.py, an independent writer with its own
    self-test);
  * INFO / STEP / OUTPUT over the vendor RPC framing, byte for byte against
    struct psl_sim_info / psl_sim_step built here;
  * frame stepping: nothing before the first STEP, one frame per step, the
    simulation time of frame F is (F - 1) x interval, the end status when the
    recording runs out;
  * the five queues: SlamDataQueue, ConDataQueue + SimCtrlInput,
    HandDataQueue, EyeDataQueue. Every element is checked field by field
    against values computed here from the recording - position and quaternion
    in the RAW basis, the previous record in pose2, confidence 0 when head
    tracking is lost, the button mask, the disconnected bit, the hand poses
    relative to the head, the gaze direction with +z forward;
  * each stream is written only after its own service started (and hands also
    need DOFAE), which is what section 3 says;
  * the imu stream: every record up to the frame time, two events each
    (accelerometer then gyroscope), in the model's own sensor ring;
  * the scenario stream: temperature in the events, the throttle skipping
    tracking refreshes, the IPD coming back in the STEP reply, sleep / wake
    only logged;
  * reverse cases: a pack that is not a pack, an empty path, a queue that is
    too narrow, a STEP without a recording, an unknown command.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-replay.py
"""

import importlib.util
import math
import os
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)
_spec = importlib.util.spec_from_file_location(
    "replay_pack", "/stageb/userspace/tools/replay-pack.py")
rpack = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rpack)

WORK = "/stageb/out/m4/qtest"
OUT = "/stageb/out/p3/a/qtest"
os.makedirs(WORK, exist_ok=True)
os.makedirs(OUT, exist_ok=True)

MAGIC = 0x1234ABCD
ALGO_HEAD = 0x00200002
ALGO_CTRL = 0x00200003
ALGO_HAND = 0x00200004
ALGO_EYE = 0x00200007
ALGO_SIM = 0x7F505301
CMD_INFO, CMD_STEP, CMD_OUTPUT = 0x5301, 0x5302, 0x5303
VIVIAN_BASE = 1000000000
HZ72 = 13888889
HAND_JOINTS = 26


def frame(seq, data):
    """The 8-byte LiteRPC frame head (qtest-vivian-literpc.py)."""
    return bytes([seq]) + bytes(7) + bytes(data)


# the sensor service's wire format, as qtest-vivian-sensor.py builds it
SNS_W8 = 0x00100004
SNS_NAME = b"ap"


def sns_open(flick=False):
    return (struct.pack("<IIII", MAGIC, 0x60, SNS_W8, 1)
            + struct.pack("<II", 128, int(flick))
            + SNS_NAME.ljust(32, b"\0") + SNS_NAME.ljust(32, b"\0")
            + struct.pack("<IBBH", 0x1380 if flick else 0xC0, int(flick),
                          int(flick), 0))


def sns_config(chl, typ, client, rate, p=(0, 0, 0, 0)):
    return (struct.pack("<IIII", MAGIC, 0x38, SNS_W8, 2)
            + struct.pack("<IIIIQ4I", chl, typ, client, 0, rate, *p))

checks = 0
failures = []


def check(cond, what, detail=""):
    global checks
    checks += 1
    print(("ok   " if cond else "FAIL ") + what + (" | " + str(detail)
                                                   if detail and not cond
                                                   else ""))
    if not cond:
        failures.append(what)


def kv(reply):
    assert reply.startswith("ok "), reply
    out = {}
    for tok in reply[3:].split(" "):
        k, _, v = tok.partition("=")
        out[k] = v
    return out


# --------------------------------------------------------------- the pack
def write_pack(name, **kw):
    path = "%s/%s.bin" % (WORK, name)
    with open(path, "wb") as fp:
        fp.write(rpack.demo(**kw))
    return path


# ------------------------------------------------- expectations, computed here
def to_raw(p, q, v, w, a=None, dw=None):
    """psl_replay_to_raw in Python: the room-frame vector in the RAW basis is
    (y, -x, z); the quaternion is stored w x y z; the angular quantities go to
    the body frame first (the inverse of the orientation). Written out here so
    the expected bytes do not come from the code under test."""
    def ax(u):
        return [u[1], -u[0], u[2]]

    def qinv_rot(qq, u):
        x, y, z, wq = qq
        # body = R(q)^-1 * u
        t = [wq * u[0] - (y * u[2] - z * u[1]),
             wq * u[1] - (z * u[0] - x * u[2]),
             wq * u[2] - (x * u[1] - y * u[0])]
        return [t[0] + (y * (x * u[1] - y * u[0]) -
                        z * (z * u[0] - x * u[2])) * 0,
                t[1], t[2]]

    return {"pos": ax(p), "quat": [q[3], q[0], q[1], q[2]],
            "v": ax(v), "a": ax(a or [0, 0, 0])}


def f64(b, off):
    return struct.unpack_from("<d", b, off)[0]


def f32(b, off):
    return struct.unpack_from("<f", b, off)[0]


def close(a, b, tol=1e-9):
    return abs(a - b) <= tol


# ----------------------------------------------------------------- the AP side
class Ap:
    def __init__(self, q):
        self.q = q
        self.hooks = set(q.hook("help").split())

    def send(self, src, dst, data):
        return self.q.hook("x-rpmsg-a2v %#x %#x %s"
                           % (src, dst, bytes(data).hex()))

    def last(self):
        r = self.q.hook("x-rpmsg-v2a-last")
        if r == "none":
            return None
        parts = r.split(" ")
        return (int(parts[0], 16), int(parts[1], 16),
                bytes.fromhex(parts[2] if len(parts) > 2 else ""))

    def call(self, dst, data, seq=0x11, src=0x421):
        before = self.q.events(stream="rpmsg.v%#x" % dst, event="rpmsg",
                               dir="v2a")
        self.send(src, dst, frame(seq, data))
        after = self.q.events(stream="rpmsg.v%#x" % dst, event="rpmsg",
                              dir="v2a")
        if len(after) == len(before):
            return None
        _s, _d, b = self.last()
        return b[8:]

    def trk(self, cmd, body=b"", length=None, algo=ALGO_HEAD, total=None):
        raw = struct.pack("<IIII", MAGIC, total if total else
                          (len(body) + 16), algo, cmd) + bytes(body)
        if length is not None:
            raw = raw.ljust(length, b"\0")
        return self.call(0x406, raw)

    def create(self, name, algo=ALGO_HEAD):
        body = (struct.pack("<II", 0x9002, 0) + name.encode().ljust(0x40, b"\0")
                + struct.pack("<I", 0x1000))
        return self.trk(0x23, body, 0x98, algo=algo, total=0x98)

    def start(self, algo):
        return self.trk(0x0A, struct.pack("<II", 3, 0), 0x18, algo=algo,
                        total=0x18)

    def stop(self, algo):
        return self.trk(0x0B, b"", 0x18, algo=algo, total=0x18)

    def dofae(self, on=True):
        return self.trk(0x9002 if on else 0x9003, struct.pack("<II", 0, 0),
                        0x18, algo=ALGO_HAND, total=0x18)

    def sim(self, cmd, arg0=0, arg1=0, payload=b""):
        body = struct.pack("<II", arg0, arg1) + payload
        raw = struct.pack("<IIII", MAGIC, 0x18 + len(payload), ALGO_SIM,
                          cmd) + body
        return self.call(0x406, raw)

    def vread(self, va, n):
        """V memory as the AP sees it: the debug hook when the build has it,
        otherwise through the reference iATU mapping (qtest-vivian-literpc)."""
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
    """The queue's write index, read the way qtest-vivian-lq.py reads it."""
    return struct.unpack_from("<I", ap.vread(va, 4))[0]


def slot(ap, va, e_sz, n):
    return ap.vread(va + 0x40 + n * e_sz, e_sz)


def setup(q):
    q.enumerate()
    q.assign_bars()
    q.enable(mem=True, bme=True)
    q.msi_enable(mme=5, mask=0xFFFFFFFF)


# =============================================================================
print("== 1. off by default")
with ql.VivianQTest(transcript="none") as q:
    setup(q)
    ap = Ap(q)
    st = kv(q.hook("replay status"))
    check(st["loaded"] == "off" and st["advance"] == "none" and
          st["frame"] == "0" and st["elems"] == "0",
          "no sim-replay property: nothing is loaded and nothing was "
          "written: %s" % st)
    r = ap.sim(CMD_INFO)
    check(r == struct.pack("<IIIIIi", MAGIC, 0x18, ALGO_SIM, CMD_INFO, 0, -22),
          "the simulation-clock algorithm id is answered like any other "
          "unknown id (opRes -22), not with a simulator reply",
          r.hex() if r else "none")
    ap.create("ConDataQueue", algo=ALGO_CTRL)
    _va, esz = queue_addr(q, "ConDataQueue")
    check(esz == 0x100,
          "and the queue geometry is unchanged: ConDataQueue is still 0x100 "
          "wide (got %#x)" % esz)
    check(q.hook("replay step") == "ok status=2 frame=0 sim_t=0 viv=0 "
          "ipd_um=0",
          "a step without a recording answers status 2 (no recording)")

print()
print("== 2. a pack is loaded")
PACK = write_pack("demo", frames=4, yaw=0.01, imu_per_frame=2)
with ql.VivianQTest(transcript=f"{OUT}/replay-load.transcript",
                    props={"sim-replay": PACK}) as q:
    setup(q)
    ap = Ap(q)
    st = kv(q.hook("replay status"))
    cnt = kv(q.hook("replay counts"))
    check(st["loaded"] == "on" and st["advance"] == "frame" and
          st["interval"] == str(HZ72) and st["frames"] == "4",
          "the model reads the header the generator wrote: %s" % st)
    check(cnt == {"imu_sent": "0", "imu_dropped": "0", "head": "4",
                  "imu": "8", "gaze": "4", "hands": "4", "ctrl": "4"},
          "and every stream has the number of records that were written: %s"
          % cnt)
    check(st["frame"] == "0" and st["elems"] == "0",
          "loading writes nothing: the AP side has to step first (%s)" % st)
    check(st["temp"] == "30.000" and st["throttle"] == "1" and
          st["ipd_um"] == "0" and st["asleep"] == "off",
          "the scheduled-event state starts where copro-sim starts: %s" % st)
    ev = q.events(stream="lq", event="replay")
    check(ev and ev[-1]["kv"]["advance"] == "frame" and
          ev[-1]["kv"]["frames"] == "4" and
          len(ev[-1]["kv"]["inputs"]) == 64,
          "one evidence line names the pack, including its inputs digest",
          ev[-1]["raw"] if ev else "none")

print()
print("== 3. INFO and STEP over the vendor framing")
with ql.VivianQTest(transcript="none", props={"sim-replay": PACK}) as q:
    setup(q)
    ap = Ap(q)
    pk = open(PACK, "rb").read()
    digest = pk[48:80]
    r = ap.sim(CMD_INFO)
    want = struct.pack("<IIIIIi", MAGIC, 0x18 + 88, ALGO_SIM, CMD_INFO, 0, 0)
    want += struct.pack("<IIQQQQqq", 0, 0, HZ72, 4, 4 * HZ72, 0, 0, 0)
    want += digest
    check(r == want, "INFO: 24-byte head then psl_sim_info, byte for byte",
          (r.hex() if r else "none") + " want " + want.hex())
    r = ap.sim(CMD_STEP, arg0=1)
    want = struct.pack("<IIIIIi", MAGIC, 0x18 + 32, ALGO_SIM, CMD_STEP, 0, 0)
    want += struct.pack("<IIQqq", 0, 0, 1, 0, VIVIAN_BASE)
    check(r == want,
          "STEP 1: frame 1 is at simulation time 0 and its elements are "
          "stamped 1 s on the Vivian clock",
          (r.hex() if r else "none") + " want " + want.hex())
    r = ap.sim(CMD_STEP, arg0=2)
    st = struct.unpack_from("<IIQqq", r, 24)
    check(st == (0, 0, 3, 2 * HZ72, 2 * HZ72 + VIVIAN_BASE),
          "STEP 2 more: frame 3, simulation time 2 x interval: %s" % (st,))
    r = ap.sim(CMD_STEP, arg0=5)
    st = struct.unpack_from("<IIQqq", r, 24)
    check(st[0] == 1 and st[2] == 4,
          "stepping past the end answers status 1 and stops at the last "
          "frame: %s" % (st,))
    r = ap.sim(CMD_INFO)
    info = struct.unpack_from("<IIQQQQqq", r, 24)
    check(info[5] == 4 and info[6] == 3 * HZ72,
          "INFO afterwards reports frame 4 and its simulation time: %s"
          % (info,))
    r = ap.sim(CMD_OUTPUT, arg0=1, arg1=1,
               payload=struct.pack("<4d", 0.5, 0.25, 160.0, 0.0))
    check(r == struct.pack("<IIIIIi", MAGIC, 0x18, ALGO_SIM, CMD_OUTPUT, 0, 0),
          "OUTPUT is acknowledged with a bare head and recorded",
          r.hex() if r else "none")
    st = kv(q.hook("replay status"))
    check(st["outputs"] == "1", "...and counted: %s" % st)

print()
print("== 4. the head queue carries the recording")
with ql.VivianQTest(transcript=f"{OUT}/replay-head.transcript",
                    props={"sim-replay": PACK}) as q:
    setup(q)
    ap = Ap(q)
    ap.create("SlamDataQueue")
    va, esz = queue_addr(q, "SlamDataQueue")
    check(esz == 0x190, "SlamDataQueue keeps its 0x190 elements")
    ap.sim(CMD_STEP, arg0=1)
    check(wr_idx(ap, va) == 3,
          "the head stream is not written before its service started "
          "(section 3)")
    ap.start(ALGO_HEAD)
    ap.sim(CMD_STEP, arg0=1)
    check(wr_idx(ap, va) == 4, "after START one step writes one element")
    el = slot(ap, va, esz, 3)
    a = el[0x20:]
    viv = HZ72 + VIVIAN_BASE
    check(struct.unpack_from("<q", el, 8)[0] == viv and
          struct.unpack_from("<q", a, 0)[0] == viv,
          "the element and its algo_result carry the Vivian stamp of frame 2")
    # frame index 1 of the generator: p = (0.01, 1.6, -0.02), yaw 0.01 rad
    check(close(f64(a, 0x08), 1.6) and close(f64(a, 0x10), -0.01) and
          close(f64(a, 0x18), -0.02),
          "the position is the room position in the RAW basis (y, -x, z): "
          "%s" % [f64(a, 0x08), f64(a, 0x10), f64(a, 0x18)])
    # the quaternion is stored w x y z AND its vector part goes to the raw
    # axes like any other vector (section 2: "position, the vector part of the
    # quaternion, velocity and acceleration"), so a yaw about the room's +Y
    # ends up about the raw +X: (0, sin, 0) -> (sin, -0, 0)
    qw = math.cos(0.005)
    qs = math.sin(0.005)
    check(close(f64(a, 0x20), qw) and close(f64(a, 0x28), qs) and
          close(f64(a, 0x30), 0.0) and close(f64(a, 0x38), 0.0),
          "the quaternion is w x y z with its vector part in the raw basis, "
          "so a 0.01 rad yaw about room +Y gives (cos 0.005, sin 0.005, 0, "
          "0): %s" % [f64(a, 0x20), f64(a, 0x28), f64(a, 0x30), f64(a, 0x38)])
    check(a[0x40] == 1 and a[0x41] == 1,
          "status40 and confidence are 1 while tracking holds")
    check(struct.unpack_from("<q", a, 0x70)[0] == VIVIAN_BASE and
          close(f64(a, 0x78), 1.6) and close(f64(a, 0x80), 0.0),
          "pose2 at +0x70 is the previous record of the stream (frame 1, "
          "which was at the origin): %s"
          % [struct.unpack_from("<q", a, 0x70)[0], f64(a, 0x78),
             f64(a, 0x80)])
    check(close(f64(a, 0xe0), 0.0) and close(f64(a, 0xe8), -0.1) and
          close(f64(a, 0xf0), -0.2),
          "the velocity (0.1, 0, -0.2) in the RAW basis is (0, -0.1, -0.2): "
          "%s" % [f64(a, 0xe0), f64(a, 0xe8), f64(a, 0xf0)])
    check(close(f64(a, 0xf8), -9.80665) and close(f64(a, 0x100), 0.0),
          "the acceleration (0, -9.80665, 0) becomes (-9.80665, 0, 0): %s"
          % [f64(a, 0xf8), f64(a, 0x100), f64(a, 0x108)])
    st = kv(q.hook("replay status"))
    check(st["head"] == "2" and st["elems"] == "1",
          "two head records are consumed (frames 1 and 2), one element "
          "written: %s" % st)

print()
print("== 5. head tracking lost: the confidence byte")
P2 = write_pack("lost", frames=3, lose_head=(1,))
with ql.VivianQTest(transcript="none", props={"sim-replay": P2}) as q:
    setup(q)
    ap = Ap(q)
    ap.create("SlamDataQueue")
    va, esz = queue_addr(q, "SlamDataQueue")
    ap.start(ALGO_HEAD)
    ap.sim(CMD_STEP, arg0=2)
    el = slot(ap, va, esz, 4)
    check(el[0x20 + 0x41] == 0 and el[0x20 + 0x40] == 1,
          "tracked = 0 in the recording clears the confidence byte but not "
          "status40, and the pose is still the true one (%d, %d)"
          % (el[0x20 + 0x40], el[0x20 + 0x41]))
    check(close(f64(el[0x20:], 0x08), 1.6),
          "...the position is written as recorded")

print()
print("== 6. controllers, buttons and the simulator's own queue")
with ql.VivianQTest(transcript=f"{OUT}/replay-ctrl.transcript",
                    props={"sim-replay": PACK}) as q:
    setup(q)
    ap = Ap(q)
    ap.create("ConDataQueue", algo=ALGO_CTRL)
    cva, cesz = queue_addr(q, "ConDataQueue")
    check(cesz == 0x300,
          "while a recording is loaded ConDataQueue is created wide enough "
          "for a replayed element (0x%x)" % cesz)
    ap.start(ALGO_CTRL)
    sva, sesz = queue_addr(q, "SimCtrlInput")
    check(sesz == 0x40,
          "starting the controller service creates SimCtrlInput (0x%x), the "
          "simulator's own queue" % sesz)
    ap.sim(CMD_STEP, arg0=2)
    check(wr_idx(ap, cva) == 5 and wr_idx(ap, sva) == 7,
          "two steps are two refreshes: one pose element and two button "
          "elements each, from the queues' initial index 3 (wr %d, %d)"
          % (wr_idx(ap, cva), wr_idx(ap, sva)))
    el = slot(ap, cva, cesz, 4)         # the second refresh = frame 2
    left = el[0x20:]
    right = el[0x190:]
    check(close(f64(left, 0x08), 1.2) and close(f64(left, 0x10), 0.2),
          "the left controller's position (-0.2, 1.2, -0.4) in the RAW "
          "basis: %s" % [f64(left, 0x08), f64(left, 0x10), f64(left, 0x18)])
    check(close(f64(right, 0x10), -0.2),
          "the right controller is the second result at +0x190")
    b = slot(ap, sva, sesz, 5)          # frame 2, hand 0
    btn = struct.unpack_from("<I", b, 0x0c)[0]
    check(struct.unpack_from("<I", b, 8)[0] == 0 and btn == 1,
          "frame 2 of the recording presses 'primary': hand 0, mask 1 "
          "(got hand %d mask %d)" % (struct.unpack_from("<I", b, 8)[0], btn))
    check(close(f32(b, 0x10), 0.25, 1e-7) and close(f32(b, 0x14), 0.5) and
          close(f32(b, 0x18), 0.1, 1e-7) and close(f32(b, 0x1c), -0.1, 1e-7),
          "trigger, grip and stick are single precision in that order: %s"
          % [f32(b, 0x10), f32(b, 0x14), f32(b, 0x18), f32(b, 0x1c)])
    check(struct.unpack_from("<I", b, 0x20)[0] == 100 and
          struct.unpack_from("<I", b, 0x24)[0] == 0,
          "battery 100 and the disconnected bit clear")

P3 = write_pack("disc", frames=3, disconnect=(1,))
with ql.VivianQTest(transcript="none", props={"sim-replay": P3}) as q:
    setup(q)
    ap = Ap(q)
    ap.create("ConDataQueue", algo=ALGO_CTRL)
    cva, cesz = queue_addr(q, "ConDataQueue")
    ap.start(ALGO_CTRL)
    sva, sesz = queue_addr(q, "SimCtrlInput")
    ap.sim(CMD_STEP, arg0=2)
    el = slot(ap, cva, cesz, 4)         # frame 2 is the disconnected one
    check(el[0x20:0x20 + 0x170] == bytes(0x170),
          "a controller that is not tracked leaves its whole result zero")
    b = slot(ap, sva, sesz, 5)
    check(struct.unpack_from("<I", b, 0x24)[0] == 1,
          "...and the disconnected bit is set in the button element")

print()
print("== 7. hands: relative to the head, and only with DOFAE")
with ql.VivianQTest(transcript="none", props={"sim-replay": PACK}) as q:
    setup(q)
    ap = Ap(q)
    ap.create("SlamDataQueue")
    ap.create("HandDataQueue", algo=ALGO_HAND)
    hva, hesz = queue_addr(q, "HandDataQueue")
    check(hesz == 0x1348,
          "HandDataQueue is created 0x%x wide for a replayed element" % hesz)
    ap.start(ALGO_HEAD)
    ap.start(ALGO_HAND)
    ap.sim(CMD_STEP, arg0=1)
    check(wr_idx(ap, hva) == 3,
          "the hand stream needs DOFAE as well as START (section 3)")
    ap.dofae(True)
    ap.sim(CMD_STEP, arg0=1)
    check(wr_idx(ap, hva) == 5, "with DOFAE one step writes both hands")
    el = slot(ap, hva, hesz, 3)
    h = el[0x20:]
    check(struct.unpack_from("<I", h, 0x4b4)[0] == 0 and
          struct.unpack_from("<I", slot(ap, hva, hesz, 4)[0x20:],
                             0x4b4)[0] == 1,
          "the two elements are hand type 0 then 1")
    check(h[0] == 1,
          "the left hand's pinch is 0.5, so only the tracked bit is set "
          "(flags %d)" % h[0])
    check(slot(ap, hva, hesz, 4)[0x20] == 3,
          "the right hand's pinch is 0.95 (> 0.9), so it also reads as "
          "clicked")
    # the wrist is 0.2 m below and 0.3 m in front of the head, which is at
    # (0.01, 1.6, -0.02) with a 0.01 rad yaw; the queue carries the pose
    # relative to the head, so x is about -0.11, y about -1.8, z about -0.28
    wq = [f32(h, 0x10 + 4 * i) for i in range(4)]
    wp = [f32(h, 0x20 + 4 * i) for i in range(3)]
    check(abs(wp[1] - -1.8) < 1e-3 and abs(wp[0] - -0.11) < 2e-2 and
          abs(wp[2] - -0.28) < 2e-2,
          "the wrist position is relative to the head pose of the same "
          "simulation time: %s" % wp)
    check(abs(wq[3] - math.cos(0.005)) < 1e-5 and
          abs(wq[1] - -math.sin(0.005)) < 1e-5,
          "its orientation is the head orientation's inverse (x y z w on the "
          "wire): %s" % wq)
    check(abs(f32(h, 0x458) - 0.5) < 1e-6,
          "the click strength is the recorded pinch")
    check(struct.unpack_from("<I", h, 0x47c)[0] == 1,
          "the hand confidence word is 1")

print()
print("== 8. gaze")
with ql.VivianQTest(transcript="none", props={"sim-replay": PACK}) as q:
    setup(q)
    ap = Ap(q)
    ap.create("EyeDataQueue", algo=ALGO_EYE)
    eva, eesz = queue_addr(q, "EyeDataQueue")
    check(eesz == 0x480,
          "EyeDataQueue is created 0x%x wide for a replayed element" % eesz)
    ap.start(ALGO_EYE)
    ap.sim(CMD_STEP, arg0=1)
    check(wr_idx(ap, eva) == 4, "one element per refresh")
    r = slot(ap, eva, eesz, 3)[0x20:]
    d = [f32(r, 0x220 + 4 * i) for i in range(3)]
    check(r[0x21c] == 1 and close(d[0], 0.0) and close(d[1], 0.0) and
          close(d[2], 1.0, 1e-6),
          "the recorded direction (0, 0, -1) is written in the +z-forward "
          "frame the driver reads, so it becomes (0, 0, 1): %s" % d)
    check(r[0x20d] == 1 and r[0x370] == 1 and close(f32(r, 0x374), 63.0, 1e-5),
          "the fixed fields copro-sim writes are there too (eye position "
          "valid, the IPD field)")

print()
print("== 9. the imu stream goes into the sensor ring")
with ql.VivianQTest(transcript=f"{OUT}/replay-imu.transcript",
                    props={"sim-replay": PACK}) as q:
    setup(q)
    ap = Ap(q)
    # the AP opens the sensor service and enables both types
    r = ap.call(0x412, sns_open())
    check(r is not None, "the sensor service answers OPEN")
    iva, iesz = queue_addr(q, "imu_raw_q")
    for ty in (1, 2):
        ap.call(0x412, sns_config(1, ty, 1, 200 * 1024))
    ap.sim(CMD_STEP, arg0=1)
    st = kv(q.hook("replay status"))
    check(st["imu"] == "1",
          "frame 1 is at simulation time 0, so only the imu record at 0 is "
          "due: %s" % st)
    ap.sim(CMD_STEP, arg0=1)
    st = kv(q.hook("replay status"))
    check(st["imu"] == "3",
          "frame 2 brings the two records of the first interval as well - "
          "every record up to the time, not only the newest: %s" % st)
    e0 = ap.vread(iva + 0x40 + 3 * iesz, iesz)
    e1 = ap.vread(iva + 0x40 + 4 * iesz, iesz)
    check(struct.unpack_from("<I", e0, 8)[0] == 1 and
          struct.unpack_from("<I", e1, 8)[0] == 2,
          "each record becomes an accelerometer event then a gyroscope one")
    check(struct.unpack_from("<q", e0, 0x10)[0] == VIVIAN_BASE,
          "the event timestamp is the Vivian stamp of the record's time")
    check(close(f32(e0, 0x18), 0.0, 1e-6) and
          close(f32(e0, 0x1c), 9.80665, 1e-5) and
          close(f32(e0, 0x20), 0.0, 1e-6),
          "the accelerometer values are the recorded ones, single precision: "
          "%s" % [f32(e0, 0x18), f32(e0, 0x1c), f32(e0, 0x20)])
    check(close(f32(e1, 0x18), 0.001, 1e-7),
          "and the gyroscope's: %s" % f32(e1, 0x18))
    check(close(f32(e0, 0x24), 30.0, 1e-5),
          "the temperature field carries the current temperature (30 C "
          "before any thermal event)")
    check(struct.unpack_from("<Q", e0, 0x30)[0] == 0 and
          struct.unpack_from("<Q", e1, 0x30)[0] == 0,
          "the per-type sequence starts at 0, as copro-sim's ring does")

print()
print("== 10. the scenario stream")
P4 = write_pack("scen", frames=6, scenario=[
    {"t": HZ72, "type": "thermal", "value": 42.5},
    {"t": 2 * HZ72, "type": "throttle", "value": 3},
    {"t": 2 * HZ72, "type": "ipd", "value": 63.5},
    {"t": 3 * HZ72, "type": "sleep"},
    {"t": 4 * HZ72, "type": "wake"}])
with ql.VivianQTest(transcript=f"{OUT}/replay-scenario.transcript",
                    props={"sim-replay": P4}) as q:
    setup(q)
    ap = Ap(q)
    ap.create("SlamDataQueue")
    va, esz = queue_addr(q, "SlamDataQueue")
    ap.start(ALGO_HEAD)
    ap.call(0x412, sns_open())
    iva, iesz = queue_addr(q, "imu_raw_q")
    ap.call(0x412, sns_config(1, 1, 1, 200 * 1024))
    ap.sim(CMD_STEP, arg0=2)            # frames 1 and 2: the thermal event
    st = kv(q.hook("replay status"))
    check(st["temp"] == "42.500",
          "the thermal event of frame 2 changes the temperature: %s" % st)
    e = ap.vread(iva + 0x40 + (wr_idx(ap, iva) - 1) * iesz, iesz)
    check(close(f32(e, 0x24), 42.5, 1e-5),
          "...and the events written from then on report it: %s"
          % f32(e, 0x24))
    wr_before = wr_idx(ap, va)
    r = ap.sim(CMD_STEP, arg0=1)        # frame 3: throttle 3 and the IPD
    st = kv(q.hook("replay status"))
    check(st["throttle"] == "3" and st["ipd_um"] == "63500",
          "the throttle and IPD events take effect; the IPD is in "
          "micrometres: %s" % st)
    check(struct.unpack_from("<I", r, 28)[0] == 63500,
          "the STEP reply carries the hardware IPD, which is how the "
          "simulation gets it to the driver (%d)"
          % struct.unpack_from("<I", r, 28)[0])
    check(wr_idx(ap, va) == wr_before,
          "throttle 3 takes effect in the very frame that carries the event: "
          "frame 3 brings no new tracking element (wr %d, was %d)"
          % (wr_idx(ap, va), wr_before))
    ap.sim(CMD_STEP, arg0=1)            # frame 4: still skipped
    check(wr_idx(ap, va) == wr_before, "nor does frame 4")
    ap.sim(CMD_STEP, arg0=1)            # frame 5: three frames on, a refresh
    check(wr_idx(ap, va) == wr_before + 1,
          "the next refresh is three frames after the last one (frame 5)")
    ap.sim(CMD_STEP, arg0=1)            # frame 6: sleep / wake done
    st = kv(q.hook("replay status"))
    check(st["asleep"] == "off" and st["scenario"] == "5",
          "sleep and wake only change the recorded state, and all five "
          "events were handled: %s" % st)
with open(f"{OUT}/replay-scenario.transcript") as fp:
    tr = fp.read()
check("S lq replay scenario t=13888889 code=1 value=42.5" in tr,
      "every scheduled event is one line in the evidence table")
check("code=4" in tr and "code=5" in tr,
      "sleep and wake are logged even though they change nothing else")

print()
print("== 11. reverse cases")


def realize_error(props):
    saved = os.dup(2)
    path = "%s/stderr.txt" % WORK
    with open(path, "w+") as fp:
        os.dup2(fp.fileno(), 2)
        try:
            with ql.VivianQTest(props=props, transcript="none") as q:
                q.hook("replay status")
            raised = False
        except Exception:                 # noqa: BLE001 - expected
            raised = True
        finally:
            os.dup2(saved, 2)
            os.close(saved)
    with open(path) as fp:
        return raised, fp.read()


with open("%s/notapack.bin" % WORK, "wb") as fp:
    fp.write(b"not a replay pack at all, but long enough to be read\n" * 4)
raised, err = realize_error({"sim-replay": "%s/notapack.bin" % WORK})
check(raised and "cannot be read as a replay pack" in err,
      "a file that is not a pack is refused at realize, with the reader's "
      "own reason: %s" % err.strip().splitlines()[-1:])
raised, err = realize_error({"sim-replay": "%s/does-not-exist.bin" % WORK})
check(raised and "cannot be read as a replay pack" in err,
      "so is a path that does not exist")
with ql.VivianQTest(transcript="none", props={"sim-replay": ""}) as q:
    check(kv(q.hook("replay status"))["loaded"] == "off",
          "an empty sim-replay is the default, not an error")
with ql.VivianQTest(transcript=f"{OUT}/replay-narrow.transcript",
                    props={"sim-replay": PACK}) as q:
    setup(q)
    ap = Ap(q)
    # a queue of that name created by something else, too narrow for a
    # replayed element: the model must refuse to write a truncated element
    check(q.hook("create-queue HandDataQueue 100 8").startswith("ok"),
          "a 0x100-wide HandDataQueue is created by hand")
    ap.start(ALGO_HAND)
    ap.dofae(True)
    ap.create("SlamDataQueue")
    ap.start(ALGO_HEAD)
    ap.sim(CMD_STEP, arg0=1)
    ev = q.events(cls="X", stream="lq", event="replay")
    check(ev and ev[-1]["kv"]["why"] == "narrow-queue" and
          ev[-1]["kv"]["name"] == "HandDataQueue",
          "a queue too narrow for the element is an X line, and nothing is "
          "written: %s" % (ev[-1]["raw"] if ev else "none"))
    st = kv(q.hook("replay status"))
    check(st["hands"] == "0" and st["head"] != "0",
          "...while the streams whose queues are fine keep going: %s" % st)
with ql.VivianQTest(transcript="none", props={"sim-replay": PACK}) as q:
    setup(q)
    ap = Ap(q)
    r = ap.sim(0x53FF)
    check(r == struct.pack("<IIIIIi", MAGIC, 0x18, ALGO_SIM, 0x53FF, 0, 0),
          "an unknown simulation-clock command is answered with a bare head",
          r.hex() if r else "none")
    ev = q.events(cls="X", stream="lq", event="replay")
    check(ev and ev[-1]["kv"]["why"] == "unknown-command",
          "...and recorded as one X line")
    check(q.hook("replay step 0") == "err arg" and
          q.hook("replay nonsense") == "err arg",
          "the hook refuses a bad step count and an unknown subcommand")

print()
print("== 12. the pack generator's own self-test (independent expectations)")
r = subprocess.run([sys.executable, "/stageb/userspace/tools/replay-pack.py",
                    "selftest"], capture_output=True, text=True)
tail = [x.replace("# ", "") for x in r.stdout.strip().splitlines()
        if "checks," in x]
check(r.returncode == 0 and tail and tail[-1].endswith("0 failed"),
      "replay-pack's own self-test passes, so the expectations above come "
      "from a checked independent implementation of the pack format: %s"
      % tail)

# ------------------------------- 13. IMU events the sensor service refuses
# The sensor service takes an event only while that type is enabled and its
# queue is up. Before the AP enables acc / gyro every event is refused, and
# the records are consumed anyway (their time has passed - on the device
# nobody would be listening either). That used to be SILENT: nothing counted
# or logged it, so an AP comparing its IMU stream against the recording could
# not tell a model-side drop from a miss of its own. Reported from the M4
# room-application run, where IMU records went missing.
print("== 13. refused IMU events are counted, not dropped in silence")
pack = write_pack("imu-drop", frames=3, imu_per_frame=2)
with ql.VivianQTest(transcript=f"{OUT}/replay-imu-drop.transcript",
                    props={"sim-replay": pack}) as q:
    q.enumerate()
    before = q.hook("replay counts")
    check("imu_sent=0" in before and "imu_dropped=0" in before,
          "before stepping: nothing sent, nothing dropped: %s" % before)
    for _ in range(3):
        q.hook("replay step 1")
    q.flush()
    after = q.hook("replay counts")
    # Three steps reach frame time 2*interval, so five of the six records are
    # due (the sixth sits half an interval later) - ten events, acc and gyro
    # of each, and not one of them taken.
    check("imu_sent=0" in after and "imu_dropped=10" in after and
          "imu=6" in after,
          "with the sensors never enabled every due event is counted as "
          "dropped, and the pack's own record count is still reported: %s"
          % after)
    ev = [x for x in (ql.parse_line(l) for l in q.transcript_lines())
          if x and x["event"] == "replay"
          and x["kv"].get("why") == "imu-not-taken"]
    check(bool(ev) and ev[0]["kv"].get("type") == "0x1" and
          ev[0]["kv"].get("dropped") == "1",
          "the first refusal is logged with the type and the running count: %s"
          % (ev[0]["raw"] if ev else "none"))

print("\n# %d checks, %d failed" % (checks, len(failures)))
for f in failures:
    print("# FAIL %s" % f)
sys.exit(1 if failures else 0)
