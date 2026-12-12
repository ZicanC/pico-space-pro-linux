#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-pose - pose producer properties of vivian-ep (docs/device-spec.md 13.5,
docs/b10-devtools-qemu.md): pose-confidence (UINT8, default 3) and pose-basis
(raw = default = today's trajectory | app = the inverse of the consumer-side axis
swap, so that the application-side pose carries the 1.6 m standing height).

Each run is a separate device instance: the SlamDataQueue is created with the
tracking service's createDataChannel, START turns the producer on, and the
elements are read back from Vivian memory (vspace mock hooks when present, else
BAR4 through the reference iATU windows).

Checks:
  * default instance: confidence 3 and the spec 13.5 trajectory (unchanged);
  * pose-confidence=1: every element byte-identical to the default run except the
    two confidence bytes (pose and pose2) - this is what pico_swan needs to see
    the pose as VALID+TRACKED (docs/b9-devtools-backend.md 5.3);
  * pose-basis=app: position (1.6, -0.1 sin t, 0.1 cos t), quaternion, velocity,
    acceleration and angular velocity are the inverse swap of the raw values, and
    applying the consumer swap (x,y,z) -> (-y,x,z) to them gives the raw basis
    back, element for element (so the application sees y = 1.6 m and a 0.2 m
    diameter circle);
  * the two properties are independent, and a bad pose-basis is refused at realize;
  * two runs of the app + confidence=1 instance give byte-identical transcripts.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-pose.py
"""

import hashlib
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/a/qtest"
ESZ = 0x190                      # SlamDataQueue element (spec 13.5)
HDR = 0x20                       # element header before algo_result_t
SIX_DOF = 0x70                   # pose; pose2 follows at algo + 0x70
V_OFF, A_OFF, W_OFF = 0xE0, 0xF8, 0x110
VCLOCK_OFF = 1_000_000_000_000
T = 0.01                         # period of the default 100 Hz rate
NELEM = 4


def frame(seq, data):
    return bytes([seq]) + bytes(7) + bytes(data)


def trk(q, cmd, total, body=b"", length=None):
    """One tracking-service request on the V side (brpc_tracking_svr)."""
    raw = struct.pack("<IIII", 0x1234ABCD, total, 0x00200002, cmd) + body
    if length:
        raw = raw.ljust(length, b"\0")
    q.hook(f"x-rpmsg-a2v 0x421 0x406 {frame(0x10, raw).hex()}")


def f64(b, off):
    return struct.unpack("<d", b[off:off + 8])[0]


def vec3(b, off):
    return tuple(f64(b, off + 8 * i) for i in range(3))


def swap(v):
    """The consumer-side axis swap of pico_swan: (x,y,z) -> (-y,x,z)."""
    return (-v[1], v[0], v[2])


def near(a, b, eps=1e-12):
    return all(abs(x - y) < eps for x, y in zip(a, b))


class Dev:
    """Read Vivian memory the way qtest-vivian-lq does."""

    def __init__(self, q):
        self.q = q
        self.hooks = set(q.hook("help").split())
        self.iatu = False

    def vread(self, va, n):
        if "x-vspace-rd" in self.hooks:
            return bytes.fromhex(self.q.hook(f"x-vspace-rd {va:x} {n:x}"))
        if not self.iatu:
            self.q.iatu_program_reference()
            self.iatu = True
        return self.q.memread(self.q.bar_of_v(va), n)

    def wr(self, va):
        return struct.unpack("<I", self.vread(va, 4))[0]


def elements(props, tag, n=NELEM):
    """Run one instance with `props`, return the first n produced elements.

    The producer starts writing at wr_idx 3 (the queue is created empty with
    wr_idx 3), one element every 10 ms of virtual time.
    """
    transcript = f"{OUT}/qtest-pose-{tag}.transcript"
    with ql.VivianQTest(transcript=transcript, props=props) as q:
        q.enumerate()
        q.assign_bars()
        q.enable(mem=True, bme=True)
        q.msi_enable(mme=5, mask=0xFFFFFFFF)
        d = Dev(q)
        body = struct.pack("<II", 0x9002, 0) \
            + b"SlamDataQueue".ljust(0x40, b"\0") + struct.pack("<I", 0x1000)
        trk(q, 0x23, 0x98, body, 0x98)
        ev = q.events(stream="lq", event="lq", op="create", name="SlamDataQueue")
        va = int(ev[-1]["kv"]["addr"], 16)
        trk(q, 0x0A, 0x18, struct.pack("<II", 3, 0))        # START
        q.clock_step((10 * n + 5) * ql.MS)
        wr = d.wr(va)
        el = [d.vread(va + 0x40 + s * ESZ, ESZ) for s in range(3, 3 + n)]
        q.flush()
    return wr, el, transcript


def pose_of(el):
    """(position, quaternion vector part, w, status40, confidence, v, a, w)."""
    a = el[HDR:]
    return dict(pos=vec3(a, 0x08), qw=f64(a, 0x20), qv=vec3(a, 0x28),
                status=a[0x40], conf=a[0x41], vel=vec3(a, V_OFF),
                acc=vec3(a, A_OFF), avel=vec3(a, W_OFF),
                pose2=a[SIX_DOF:SIX_DOF + SIX_DOF])


def raw_section(check, el):
    print("== default instance: pose-basis=raw, pose-confidence=3 (spec 13.5)")
    ok, detail = True, ""
    for k, e in enumerate(el):
        seq, = struct.unpack("<I", e[0:4])
        p = pose_of(e)
        t = seq * T
        conds = [seq == k,
                 near(p["pos"], (0.1 * math.sin(t), 1.6, 0.1 * math.cos(t))),
                 abs(p["qw"] - math.cos(0.25 * t)) < 1e-12,
                 near(p["qv"], (0.0, math.sin(0.25 * t), 0.0)),
                 p["status"] == 1, p["conf"] == 3,
                 near(p["vel"], (0.1 * math.cos(t), 0.0, -0.1 * math.sin(t))),
                 near(p["acc"], (-0.1 * math.sin(t), 0.0, -0.1 * math.cos(t))),
                 near(p["avel"], (0.0, 0.5, 0.0))]
        if not all(conds):
            ok = False
            detail = f"elem {k}: {[i for i, c in enumerate(conds) if not c]}"
    check("trajectory (0.1 sin t, 1.6, 0.1 cos t), yaw about +Y, "
          "status40=1, confidence=3, analytic v / a / angular velocity",
          ok, detail)


def conf_section(check, raw, conf1):
    print("== pose-confidence=1 (pico_swan: position VALID+TRACKED)")
    check("every element differs from the default run in exactly the two "
          "confidence bytes (pose and pose2), value 1",
          all(pose_of(e)["conf"] == 1 for e in conf1) and
          all(patched(r) == c for r, c in zip(raw, conf1)),
          str([[i for i in range(ESZ) if r[i] != c[i]]
               for r, c in zip(raw, conf1)][:1]))


def patched(e):
    """The default-run element with both confidence bytes set to 1."""
    b = bytearray(e)
    b[HDR + 0x41] = 1
    b[HDR + SIX_DOF + 0x41] = 1
    return bytes(b)


def basis_section(check, raw, app):
    print("== pose-basis=app: the inverse of the consumer-side axis swap")
    ok, detail = True, ""
    for k, (r, a) in enumerate(zip(raw, app)):
        pr, pa = pose_of(r), pose_of(a)
        t = k * T
        conds = [
            # written values: the inverse swap (x,y,z) -> (y,-x,z)
            near(pa["pos"], (1.6, -0.1 * math.sin(t), 0.1 * math.cos(t))),
            abs(pa["qw"] - math.cos(0.25 * t)) < 1e-12,
            near(pa["qv"], (math.sin(0.25 * t), 0.0, 0.0)),
            near(pa["vel"], (0.0, -0.1 * math.cos(t), -0.1 * math.sin(t))),
            near(pa["acc"], (0.0, 0.1 * math.sin(t), -0.1 * math.cos(t))),
            near(pa["avel"], (0.5, 0.0, 0.0)),
            # the consumer swap takes them back to the raw basis
            near(swap(pa["pos"]), pr["pos"]), near(swap(pa["qv"]), pr["qv"]),
            near(swap(pa["vel"]), pr["vel"]), near(swap(pa["acc"]), pr["acc"]),
            near(swap(pa["avel"]), pr["avel"]),
            # everything outside the swapped triples is unchanged
            pa["status"] == 1, pa["conf"] == 3, a[0:HDR] == r[0:HDR],
            a[HDR + 0x40:HDR + 0x70] == r[HDR + 0x40:HDR + 0x70],
            a[HDR + 0x128:] == r[HDR + 0x128:],
        ]
        if not all(conds):
            ok = False
            detail = f"elem {k}: {[i for i, c in enumerate(conds) if not c]}"
    check("position (1.6, -0.1 sin t, 0.1 cos t), quaternion / v / a / angular "
          "velocity inverse-swapped; consumer swap gives the raw basis back",
          ok, detail)
    y = [swap(pose_of(e)["pos"])[1] for e in app]
    check("application-side height: mean 1.6 m (selftest mean_y_range [1.3,1.9])",
          abs(sum(y) / len(y) - 1.6) < 1e-12, str(y[:2]))
    xz = [(swap(pose_of(e)["pos"])[0], swap(pose_of(e)["pos"])[2]) for e in app]
    check("application-side circle: radius 0.1 m (0.2 m diameter) about x=z=0",
          all(abs(math.hypot(x, z) - 0.1) < 1e-12 for x, z in xz), str(xz[:1]))
    check("pose2 of element k = pose of element k-1 (previous frame)",
          all(app[k][HDR + SIX_DOF:HDR + 2 * SIX_DOF] ==
              app[k - 1][HDR:HDR + SIX_DOF] for k in range(1, len(app))))


def bad_section(check):
    print("== bad property values are refused at realize")
    for prop in ({"pose-basis": "application"}, {"pose-basis": ""}):
        try:
            with ql.VivianQTest(props=prop) as q:
                q.enumerate()
            started = True
        except Exception:                       # QEMU exits: the pipe breaks
            started = False
        check(f"{prop} -> device not created", not started)


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()

    wr, raw, _ = elements({"pose-producer": True}, "raw")
    check("pose-producer=on at 100 Hz: 4 elements in 45 ms (wr 3 -> 7)",
          wr == 3 + NELEM, str(wr))
    raw_section(check, raw)

    _, conf1, _ = elements({"pose-producer": True, "pose-confidence": 1}, "conf1")
    conf_section(check, raw, conf1)

    _, app, _ = elements({"pose-producer": True, "pose-basis": "app"}, "app")
    basis_section(check, raw, app)

    digests = []
    for n in (1, 2):
        _, both, tr = elements({"pose-producer": True, "pose-basis": "app",
                                "pose-confidence": 1}, f"app-conf1-{n}")
        digests.append(hashlib.sha256(open(tr, "rb").read()).hexdigest())
        if n == 1:
            check("pose-basis=app + pose-confidence=1 are independent "
                  "(app elements with confidence 1 in both six_dof)",
                  [patched(e) for e in app] == both,
                  str([[i for i in range(ESZ) if a[i] != b[i]]
                       for a, b in zip([patched(e) for e in app], both)][:1]))
    print(f"######## transcript sha256 {digests[0]} / {digests[1]}")
    check("two identical runs give byte-identical transcripts",
          digests[0] == digests[1])

    bad_section(check)
    return check.summary("qtest-vivian-pose")


if __name__ == "__main__":
    sys.exit(main())
