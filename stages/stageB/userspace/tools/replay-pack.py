#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""replay-pack - write a replay pack (replay.bin) for testing the model's replay.

The format is the simulator session's, specified in simulator/docs/backend-replay.md
section 1; the C reader the model uses is simulator/backend/psl_replay.h. This
is an INDEPENDENT implementation of the writer: the simulator's own writer
(simulator/psl_sim/pack.py) builds a pack out of a recorded directory, which a
qtest of the model cannot do - it has no recording and no simulator in its
container. Writing the bytes here from the documented layout means the model's
tests can state what they expect of every field, and a disagreement between
this writer and the specification shows up as a failing model test rather than
as a silent mismatch.

Cross-check against the simulator's own writer: scripts/replay-crosscheck.sh
(host side, where simulator/ is available).

Subcommands
  write <path> [options]   one pack, printing a summary of what it contains
  selftest                 the checks below, against hand-computed values

Nothing here is evidence about the real device: the pack is the simulator's own
format, and the simulation-clock commands that play it are explicitly not a
vendor interface.
"""

import hashlib
import math
import os
import struct
import sys

MAGIC = b"PSLRPLY1"
VERSION = 1
HEADER = struct.Struct("<8sIIIIQQQ32s16s")          # 96 bytes
ENTRY = struct.Struct("<IIQQQ")                     # 32 bytes
HAND_JOINTS = 26
STREAM_IDS = {"head": 1, "imu": 2, "gaze": 3, "hands": 4, "controllers": 5,
              "scenario": 6}
REC_SIZE = {"head": 168, "imu": 56, "gaze": 40,
            "hands": 8 + 2 * (16 + 56 + HAND_JOINTS * 56),
            "controllers": 8 + 2 * 144, "scenario": 32}
ADVANCE = {"frame": 0, "realtime": 1}
SCENARIO_CODES = {"thermal": 1, "throttle": 2, "ipd": 3, "sleep": 4, "wake": 5}
BUTTONS = ["primary", "secondary", "menu", "system", "thumbstick",
           "primary_touch", "secondary_touch", "trigger_touch",
           "thumbstick_touch"]
CTRL_TRACKED, CTRL_CONNECTED = 1, 2
IDENT = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0]         # p then q, q = (0,0,0,1)
HZ72 = 13888889


def button_mask(names):
    m = 0
    for n in names:
        m |= 1 << BUTTONS.index(n)
    return m


# ----------------------------------------------------------------- encoders
def enc_head(r):
    return struct.pack("<q19dII", r["t"], *r["p"], *r["q"], *r["v"], *r["w"],
                       *r.get("a", (0.0,) * 3), *r.get("dw", (0.0,) * 3),
                       1 if r.get("tracked", True) else 0, 0)


def enc_imu(r):
    return struct.pack("<q6d", r["t"], *r["acc"], *r["gyro"])


def enc_gaze(r):
    return struct.pack("<q3dII", r["t"], *r["dir"],
                       1 if r.get("valid", True) else 0, 0)


def enc_hands(r):
    out = [struct.pack("<q", r["t"])]
    for h in r["hands"]:
        if h.get("tracked", True):
            out.append(struct.pack("<IId7d", 1, 0, h["pinch"],
                                   *h["wrist"]["p"], *h["wrist"]["q"]))
            out.append(b"".join(struct.pack("<7d", *j) for j in h["joints"]))
        else:
            out.append(struct.pack("<IId7d", 0, 0, 0.0, *IDENT))
            out.append(struct.pack("<7d", *IDENT) * HAND_JOINTS)
    return b"".join(out)


def enc_controllers(r):
    out = [struct.pack("<q", r["t"])]
    for c in r["controllers"]:
        flags = (CTRL_TRACKED if c.get("tracked", True) else 0) | \
                (CTRL_CONNECTED if c.get("connected", True) else 0)
        out.append(struct.pack("<II17d", flags, button_mask(c.get("buttons", [])),
                               *c["p"], *c["q"], *c.get("v", (0.0,) * 3),
                               *c.get("w", (0.0,) * 3), c.get("trigger", 0.0),
                               c.get("squeeze", 0.0), *c.get("stick", (0.0, 0.0))))
    return b"".join(out)


def enc_scenario(r):
    return struct.pack("<qII2d", r["t"], SCENARIO_CODES[r["type"]], 0,
                       float(r.get("value", 0.0)), 0.0)


ENCODERS = {"head": enc_head, "imu": enc_imu, "gaze": enc_gaze,
            "hands": enc_hands, "controllers": enc_controllers,
            "scenario": enc_scenario}


def pack(streams, frames, interval_ns=HZ72, advance="frame", digest=None):
    """The bytes of a pack. streams: {name: [records]} in any order (the
    stream table is written in the documented stream-number order)."""
    names = [n for n in STREAM_IDS if n in streams]
    blobs = []
    for name in names:
        blob = b"".join(ENCODERS[name](r) for r in streams[name])
        assert len(blob) == REC_SIZE[name] * len(streams[name]), name
        blobs.append(blob)
    header_size = HEADER.size + ENTRY.size * len(names)
    offset = header_size
    table = []
    for name, blob in zip(names, blobs):
        table.append(ENTRY.pack(STREAM_IDS[name], REC_SIZE[name],
                                len(blob) // REC_SIZE[name], offset, 0))
        offset += len(blob)
    duration = frames * interval_ns
    if digest is None:
        digest = hashlib.sha256(b"".join(blobs)).digest()
    header = HEADER.pack(MAGIC, VERSION, header_size, ADVANCE[advance],
                         len(names), interval_ns, frames, duration, digest,
                         b"\0" * 16)
    return header + b"".join(table) + b"".join(blobs)


# ------------------------------------------------------- a recording to play
def quat_yaw(a):
    return [0.0, math.sin(a / 2.0), 0.0, math.cos(a / 2.0)]


def ident_hand(side, t):
    """A hand whose wrist is 0.2 m in front of the head and whose joints are
    all at the wrist: enough for the model's element to be checkable by hand."""
    p = [-0.1 if side == 0 else 0.1, -0.2, -0.3]
    q = [0.0, 0.0, 0.0, 1.0]
    return {"tracked": True, "pinch": 0.5 if side == 0 else 0.95,
            "wrist": {"p": p, "q": q},
            "joints": [p + q for _ in range(HAND_JOINTS)]}


def demo(frames=6, interval_ns=HZ72, yaw=0.0, imu_per_frame=2, scenario=None,
         lose_head=(), disconnect=(), advance="frame"):
    """A small recording: one head / gaze / hands / controllers record per
    frame time, imu_per_frame IMU records per frame, plus the scheduled
    events given. Every value is a simple function of the frame number, so a
    test can state the expected queue bytes without running anything."""
    st = {"head": [], "imu": [], "gaze": [], "hands": [], "controllers": []}
    for i in range(frames):
        t = i * interval_ns
        st["head"].append({"t": t, "p": [0.01 * i, 1.6, -0.02 * i],
                           "q": quat_yaw(yaw * i),
                           "v": [0.1, 0.0, -0.2], "w": [0.0, 0.3, 0.0],
                           "a": [0.0, -9.80665, 0.0], "dw": [0.0, 0.0, 0.05],
                           "tracked": i not in lose_head})
        st["gaze"].append({"t": t, "dir": [0.0, 0.0, -1.0], "valid": True})
        st["hands"].append({"t": t, "hands": [ident_hand(0, t),
                                              ident_hand(1, t)]})
        st["controllers"].append({
            "t": t,
            "controllers": [
                {"p": [-0.2, 1.2, -0.4], "q": [0.0, 0.0, 0.0, 1.0],
                 "buttons": ["primary"] if i % 2 else [],
                 "trigger": 0.25 * (i % 4), "squeeze": 0.5,
                 "stick": (0.1, -0.1), "connected": i not in disconnect,
                 "tracked": i not in disconnect},
                {"p": [0.2, 1.2, -0.4], "q": [0.0, 0.0, 0.0, 1.0],
                 "buttons": [], "trigger": 0.0, "squeeze": 0.0,
                 "stick": (0.0, 0.0)}]})
        for k in range(imu_per_frame):
            ti = t + k * (interval_ns // max(imu_per_frame, 1))
            st["imu"].append({"t": ti,
                              "acc": [0.0, 9.80665, 0.0],
                              "gyro": [0.001 * (i + 1), 0.0, 0.0]})
    if scenario:
        st["scenario"] = list(scenario)
    return pack(st, frames, interval_ns, advance)


# ------------------------------------------------------------------ selftest
def selftest():
    checks = [0]
    bad = []

    def ck(cond, what):
        checks[0] += 1
        print(("ok   " if cond else "FAIL ") + what)
        if not cond:
            bad.append(what)

    data = demo(frames=3)
    (magic, ver, hsize, adv, nstreams, interval, frames, duration, digest,
     resv) = HEADER.unpack_from(data)
    ck(magic == MAGIC and ver == 1, "the magic and the version are the ones "
       "the reader checks")
    ck(hsize == 96 + 32 * nstreams == 96 + 32 * 5,
       "the header length is 96 + 32 per stream (%d, %d streams)"
       % (hsize, nstreams))
    ck(adv == 0 and interval == HZ72 and frames == 3 and
       duration == 3 * HZ72,
       "frame-stepped, 72 Hz, 3 frames, duration = frames x interval")
    ck(resv == b"\0" * 16, "the 16 reserved bytes are zero")

    tab = {}
    for i in range(nstreams):
        sid, rsz, cnt, off, _ = ENTRY.unpack_from(data, 96 + 32 * i)
        tab[sid] = (rsz, cnt, off)
    ck(sorted(tab) == [1, 2, 3, 4, 5],
       "one table entry per stream, in stream-number order: %s"
       % sorted(tab))
    ck(tab[1][0] == 168 and tab[2][0] == 56 and tab[3][0] == 40 and
       tab[4][0] == 3064 and tab[5][0] == 296,
       "the record sizes are the documented ones: %s"
       % {k: v[0] for k, v in tab.items()})
    ck(all(tab[s][1] == 3 for s in (1, 3, 4, 5)) and tab[2][1] == 6,
       "three records per per-frame stream, 6 imu records (2 per frame)")
    ck(tab[1][2] == hsize and
       all(tab[s][2] == tab[p][2] + tab[p][0] * tab[p][1]
           for s, p in ((2, 1), (3, 2), (4, 3), (5, 4))),
       "the record areas follow the header back to back, in order")
    ck(len(data) == tab[5][2] + 296 * 3,
       "the file ends with the last record (%d bytes)" % len(data))

    # the head records: times rise, the fields are where the struct says
    t0, = struct.unpack_from("<q", data, tab[1][2])
    t1, = struct.unpack_from("<q", data, tab[1][2] + 168)
    ck(t0 == 0 and t1 == HZ72,
       "the head records are at 0 and 13888889 ns (frame 1 and 2)")
    p = struct.unpack_from("<3d", data, tab[1][2] + 168 + 8)
    ck(p == (0.01, 1.6, -0.02),
       "head record 2 carries the position of frame index 1: %s" % (p,))
    tracked, resv2 = struct.unpack_from("<II", data, tab[1][2] + 160)
    ck(tracked == 1 and resv2 == 0,
       "the head record ends with tracked = 1 and a zero word")
    lost = demo(frames=2, lose_head=(1,))
    off = HEADER.size + 32 * 5
    tr1, = struct.unpack_from("<I", lost, off + 168 + 160)
    ck(tr1 == 0, "lose_head=(1,) clears tracked in the second head record")

    # imu: acc then gyro, as doubles
    acc = struct.unpack_from("<3d", data, tab[2][2] + 8)
    gyro = struct.unpack_from("<3d", data, tab[2][2] + 8 + 24)
    ck(acc == (0.0, 9.80665, 0.0) and gyro == (0.001, 0.0, 0.0),
       "the imu record is acc then gyro, doubles: %s %s" % (acc, gyro))

    # controllers: flags, buttons, then the pose
    flags, btn = struct.unpack_from("<II", data, tab[5][2] + 8)
    ck(flags == 3 and btn == 0,
       "controller 0 of frame 1: tracked | connected = 3, no buttons")
    flags2, btn2 = struct.unpack_from("<II", data, tab[5][2] + 296 + 8)
    ck(btn2 == 1, "frame 2 presses 'primary', which is bit 0")
    dis = demo(frames=2, disconnect=(0,))
    f0, = struct.unpack_from("<I", dis, off + 8)
    ck(f0 == 0, "disconnect=(0,) clears both controller flag bits")

    # hands: 26 joints, the wrist before them
    pinch, = struct.unpack_from("<d", data, tab[4][2] + 8 + 8)
    ck(abs(pinch - 0.5) < 1e-12,
       "the left hand's pinch is in the record before the wrist pose")
    ck(REC_SIZE["hands"] == 8 + 2 * (16 + 56 + 26 * 56) == 3064,
       "the hands record is 3064 bytes: time + two hands of 26 joints")

    # scenario
    sc = demo(frames=2, scenario=[{"t": HZ72, "type": "thermal",
                                   "value": 42.5},
                                  {"t": HZ72, "type": "sleep"}])
    n = struct.unpack_from("<I", sc, 20)[0]
    ck(n == 6, "the scenario stream makes it 6 streams")
    tab2 = {}
    for i in range(n):
        sid, rsz, cnt, off2, _ = ENTRY.unpack_from(sc, 96 + 32 * i)
        tab2[sid] = (rsz, cnt, off2)
    t, code, _r, v0, v1 = struct.unpack_from("<qII2d", sc, tab2[6][2])
    ck(tab2[6][1] == 2 and code == 1 and v0 == 42.5 and v1 == 0.0 and
       t == HZ72, "the thermal event is code 1 with its value in the first "
       "double: %s" % ((t, code, v0, v1),))
    code2, = struct.unpack_from("<I", sc, tab2[6][2] + 32 + 8)
    ck(code2 == 4, "sleep is code 4")

    # realtime packs differ in exactly one header field
    rt = demo(frames=2, advance="realtime")
    ck(struct.unpack_from("<I", rt, 16)[0] == 1 and
       struct.unpack_from("<I", data, 16)[0] == 0,
       "the advance word is 1 for a realtime pack and 0 for a stepped one")

    print("\n# %d checks, %d failed" % (checks[0], len(bad)))
    for b in bad:
        print("# FAIL %s" % b)
    return 1 if bad else 0


def main(argv):
    if len(argv) >= 2 and argv[1] == "selftest":
        return selftest()
    if len(argv) >= 3 and argv[1] == "write":
        kw = {}
        for a in argv[3:]:
            k, _, v = a.partition("=")
            kw[k] = int(v) if v.isdigit() else v
        data = demo(**kw)
        os.makedirs(os.path.dirname(os.path.abspath(argv[2])), exist_ok=True)
        with open(argv[2], "wb") as fp:
            fp.write(data)
        print("%s: %d bytes" % (argv[2], len(data)))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
