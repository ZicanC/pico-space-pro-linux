#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-display - the B12 display service of vivian-ep
(docs/b12-display-rpc.md).

The test plays the AP at the rpmsg level (hooks x-rpmsg-a2v /
x-rpmsg-v2a-last), so every request below is a real LiteRPC frame through the
model's own framing, not a hook shortcut. What it covers without a guest:

  * the service is off by default: no name-service entry, no transcript line,
    and every state-changing hook command refuses;
  * display on / off / repeat: 0x5003 replies, the state machine reaches "on"
    only after the ready delay, 0x5002 turns it off, and a repeated request
    in either direction is answered ALREADY instead of acting twice;
  * the state report to the AP: VST_READY travels out as a reverse LiteRPC
    call to the AP service "XrDisplay" (name query, request, reply);
  * every rejection path: a short request, an unknown code, the ON argument
    bits, the fps and vendor bounds, backlight while the panels are dark;
  * the boot gate, the timeout and the recovery: with display-gate=boot an ON
    waits for the AP's boot-display-on (deferred reply), gives up with
    NOT_READY after display-boot-timeout, and a later ON succeeds once the
    gate is open;
  * abnormal and recover: the state, the report, and that an ON is refused
    while abnormal;
  * the frame side (the acceptance condition "after display off no new frame
    may be reported"): with frame-gate=display a replayed frame is recorded
    while the panels are lit and dropped with "display-off" when they are
    not, and "S vst frame-check" records the mode the AP asked for against
    the size that actually arrived;
  * property validation at realize time;
  * determinism: two identical runs produce byte-identical transcripts.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-display.py
"""

import importlib.util
import os
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)
_spec = importlib.util.spec_from_file_location(
    "frame_mark", "/stageb/userspace/tools/frame-mark.py")
fmtool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fmtool)

OUT = "/stageb/out/p3/a/qtest"
WORK = "/stageb/out/b12/qtest"
CELL = 8
V_VST = 0x414
V_CLIENT = 0x411
AP = 0x430
NAME = b"vivian_vst"
XRD = b"XrDisplay"

OP_ON, OP_OFF, OP_BL, OP_TEMP, OP_QUERY = 0x5003, 0x5002, 0x5014, 0x501A, 0x5000
R_OK, R_ALREADY, R_BADREQ, R_BADARG, R_NOT_READY, R_ABNORMAL = 0, 1, -1, -2, -3, -4
ST_OFF, ST_STARTING, ST_ON, ST_FAULT = 0, 1, 2, 3

checks = 0
failures = []


def check(cond, what):
    global checks
    checks += 1
    if not cond:
        failures.append(what)
        print("FAIL %s" % what)
    else:
        print("ok   %s" % what)


def frame(seq, data):
    return bytes([seq]) + bytes(7) + bytes(data)


def req(op, arg0=0, arg1=0, seq=1):
    return struct.pack("<IIII", op, arg0, arg1, seq)


def kv(reply):
    assert reply.startswith("ok "), reply
    out = {}
    for tok in reply[3:].split(" "):
        k, _, v = tok.partition("=")
        out[k] = v
    return out


class Ap:
    """The AP side at the rpmsg level."""

    def __init__(self, q):
        self.q = q
        self.seq = 0x40

    def send(self, src, dst, data):
        return self.q.hook(f"x-rpmsg-a2v {src:#x} {dst:#x} {bytes(data).hex()}")

    def last(self):
        r = self.q.hook("x-rpmsg-v2a-last")
        if r == "none":
            return None
        p = r.split(" ")
        return int(p[0], 16), int(p[1], 16), bytes.fromhex(p[2] if len(p) > 2 else "")

    def call(self, data, dst=V_VST):
        """One LiteRPC request to the service; returns the reply data or None."""
        self.seq = (self.seq + 1) & 0xFF
        before = len(self.q.events(stream=f"rpmsg.v{dst:#x}", event="rpmsg", dir="v2a"))
        self.send(AP, dst, frame(self.seq, data))
        after = len(self.q.events(stream=f"rpmsg.v{dst:#x}", event="rpmsg", dir="v2a"))
        if after == before:
            return None
        s, d, b = self.last()
        if (s, d) != (dst, AP) or b[0] != self.seq:
            return None
        return b[8:]

    def vst(self, op, arg0=0, arg1=0):
        """Returns (result, state, shown) of one request, or None."""
        r = self.call(req(op, arg0, arg1))
        if r is None or len(r) != 16:
            return None
        op2, res, state, shown = struct.unpack("<IiII", r)
        assert op2 == op or res == R_BADREQ, (op2, op)
        return res, state, shown

    def answer_report(self, addr=0x4C0):
        """Plays the AP name service and the XrDisplay server for one report.
        Returns the payload the model sent, or None."""
        s, d, b = self.last() or (0, 0, b"")
        if (s, d) != (V_CLIENT, 0):
            return None
        name = b[8:].rstrip(b"\0")
        self.send(0, V_CLIENT, frame(b[0], struct.pack("<I", addr)))
        s2, d2, b2 = self.last()
        if (s2, d2) != (V_CLIENT, addr):
            return None
        self.send(addr, V_CLIENT, frame(b2[0], b"ack"))
        return name, b2[8:]


def body(w, h):
    rgb = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            p = (y * w + x) * 3
            rgb[p] = x & 0xFF
            rgb[p + 1] = y & 0xFF
    return rgb


def marked(w, h, frame_no):
    rgb = body(w, h)
    fmtool.draw_band(rgb, w, h, frame_no, kind=0, cell=CELL)
    return rgb


def write_ppm(path, w, h, rgb):
    with open(path, "wb") as fp:
        fp.write(b"P6\n%d %d\n255\n" % (w, h))
        fp.write(bytes(rgb))
    return path


def rows_of(d):
    with open(os.path.join(d, "frames.csv")) as fp:
        head = fp.readline().lstrip("#").strip().split(",")
        return [dict(zip(head, line.strip().split(","))) for line in fp
                if line.strip()]


def fresh(name):
    d = "%s/%s" % (WORK, name)
    subprocess.run(["rm", "-rf", d], check=False)
    return d


def setup(q):
    q.enumerate()
    q.assign_bars()
    q.enable(mem=True, bme=True)
    q.msi_enable(mme=5, mask=0xFFFFFFFF)
    return Ap(q)


os.makedirs(WORK, exist_ok=True)
os.makedirs(OUT, exist_ok=True)
W, H = 512, 64
IN1 = write_ppm(f"{WORK}/in-f1.ppm", W, H, marked(W, H, 1))
IN2 = write_ppm(f"{WORK}/in-f2.ppm", W, H, marked(W, H, 2))
IN3 = write_ppm(f"{WORK}/in-f3.ppm", W, H, marked(W, H, 3))

ON_DPU = 1                      # arg0 bit0: display on, DPU mode
ON_BYPASS = 1 | 2

# ------------------------------------------- 1. off by default
print("== 1. the service is off by default")
with ql.VivianQTest(transcript=f"{OUT}/vst-off.transcript") as q:
    ap = setup(q)
    st = kv(q.hook("vst status"))
    check(st["on"] == "0" and st["state"] == "off",
          "vst status says on=0 state=off by default: %s" % st)
    check("vst" in q.hook("help").split(),
          "the hook word 'vst' is registered even while the service is off")
    for cmd in ("gate open", "abnormal mipi", "recover"):
        r = q.hook("vst " + cmd)
        check(r == "error: display=off",
              "'vst %s' refuses while display=off (%s)" % (cmd, r))
    check(not q.events(stream="vst"),
          "nothing on the 'vst' stream after realize, reset and link up")
    r = ap.call(NAME + b"\0", dst=0)
    check(r == struct.pack("<I", 0xFFFFFFFF),
          "the name service does not know vivian_vst: %s" % (r,))
    check(ap.call(req(OP_ON, ON_DPU, 90)) is None,
          "a request to 0x414 is answered by nobody while the service is off")

# ------------------------------------------- 2. attach and name service
print("== 2. attach")
with ql.VivianQTest(transcript=f"{OUT}/vst-attach.transcript",
                    props={"display": "on"}) as q:
    ap = setup(q)
    at = q.events(stream="vst", event="attach")
    check(len(at) == 1 and at[0]["kv"].get("addr") == "0x414" and
          at[0]["kv"].get("gate") == "none" and at[0]["kv"].get("ready") == "20",
          "S vst attach addr=0x414 gate=none ready=20: %s" %
          (at[0]["raw"] if at else "none"))
    r = ap.call(NAME + b"\0", dst=0)
    check(r == struct.pack("<I", V_VST),
          "name service: vivian_vst -> 0x414 (%s)" % (r,))

# ------------------------------------------- 3. on / ready / report / off
print("== 3. display on, ready, the report, display off")
with ql.VivianQTest(transcript=f"{OUT}/vst-on.transcript",
                    props={"display": "on"}) as q:
    ap = setup(q)
    check(ap.vst(OP_ON, ON_DPU | (1 << 16), 90) == (R_OK, ST_STARTING, 0),
          "0x5003 arg0=0x10001 arg1=90 -> ok, state=starting: %s" %
          (ap.vst(OP_QUERY),))
    st = kv(q.hook("vst status"))
    check(st["mode"] == "dpu" and st["fps"] == "90" and st["vendor"] == "1" and
          st["arg0"] == "0x10001",
          "the mode the AP asked for is recorded verbatim: %s" % st)
    q.clock_step(25_000_000)
    check(kv(q.hook("vst status"))["state"] == "on",
          "after the 20 ms ready delay the state is on")
    got = ap.answer_report()
    check(got is not None and got[0] == XRD and got[1] == b"VST_READY",
          "VST_READY goes to the AP service XrDisplay as a reverse call: %s" %
          (got,))
    rep = q.events(stream="vst", event="report")
    check(rep and rep[-1]["kv"].get("svc") == "XrDisplay" and
          rep[-1]["kv"].get("msg") == "VST_READY" and
          rep[-1]["kv"].get("status") == "0",
          "S vst report svc=XrDisplay msg=VST_READY status=0: %s" %
          (rep[-1]["raw"] if rep else "none"))
    check(ap.vst(OP_ON, ON_DPU, 90) == (R_ALREADY, ST_ON, 0),
          "a repeated 0x5003 while on -> ALREADY, still on")
    check(ap.vst(OP_BL, 128) == (R_OK, ST_ON, 0),
          "0x5014 backlight 128 while on -> ok")
    check(ap.vst(OP_TEMP, 3600) == (R_OK, ST_ON, 0), "0x501a temp -> ok")
    check(ap.vst(OP_OFF) == (R_OK, ST_OFF, 0), "0x5002 -> ok, state=off")
    check(ap.vst(OP_OFF) == (R_ALREADY, ST_OFF, 0),
          "a repeated 0x5002 -> ALREADY")
    sts = [(e["kv"].get("from"), e["kv"].get("to"), e["kv"].get("why"))
           for e in q.events(stream="vst", event="state")]
    check(sts == [("off", "starting", "req"), ("starting", "on", "ready"),
                  ("on", "off", "req")],
          "the state line records every change with its reason: %s" % sts)
    st = kv(q.hook("vst status"))
    check(st["on_n"] == "1" and st["off_n"] == "1" and st["already"] == "2",
          "the counters: one on, one off, two repeats: %s" % st)

# ------------------------------------------- 4. rejections
print("== 4. rejections")
with ql.VivianQTest(transcript=f"{OUT}/vst-reject.transcript",
                    props={"display": "on"}) as q:
    ap = setup(q)
    for what, arg0, arg1, want in [
            ("arg0 without bit0 (not an 'on')", 0, 90, R_BADARG),
            ("fps 0", ON_DPU, 0, R_BADARG),
            ("fps above display-fps-max", ON_DPU, 1000, R_BADARG),
            ("panel vendor above display-vendor-max", ON_DPU | (3 << 16), 90,
             R_BADARG)]:
        check(ap.vst(OP_ON, arg0, arg1) == (R_BADARG, ST_OFF, 0),
              "0x5003 %s -> BADARG, still off" % what)
    check(ap.vst(OP_BL, 300) == (R_BADARG, ST_OFF, 0),
          "0x5014 level 300 -> BADARG")
    check(ap.vst(OP_BL, 10) == (R_NOT_READY, ST_OFF, 0),
          "0x5014 while the panels are dark -> NOT_READY")
    check(ap.vst(0x5099) == (R_BADREQ, ST_OFF, 0),
          "an unknown request code -> BADREQ")
    r = ap.call(struct.pack("<II", OP_ON, 1))
    check(r is not None and struct.unpack("<IiII", r)[1] == R_BADREQ,
          "an 8-byte request -> BADREQ (%s)" % (r.hex() if r else None))
    whys = [e["kv"].get("why") for e in q.events(cls="X", stream="vst",
                                                 event="reject")]
    check(whys == ["badarg"] * 4 + ["badarg", "not-on", "badreq", "badreq"],
          "every rejection is on the transcript with its reason: %s" % whys)
    check(kv(q.hook("vst status"))["reject"] == "8",
          "the reject counter: 8")
    check(ap.vst(OP_QUERY) == (R_OK, ST_OFF, 0),
          "0x5000 query -> ok, state=off (this model's own code)")

# ------------------------------------------- 5. the boot gate, timeout, recovery
print("== 5. the boot gate: timeout and recovery")
with ql.VivianQTest(transcript=f"{OUT}/vst-gate.transcript",
                    props={"display": "on", "display-gate": "boot"}) as q:
    ap = setup(q)
    at = q.events(stream="vst", event="attach")
    check(at and at[0]["kv"].get("gate") == "boot", "attach says gate=boot")
    check(ap.vst(OP_ON, ON_DPU, 90) is None,
          "with the gate closed the ON reply is deferred, not sent")
    check(kv(q.hook("vst status"))["state"] == "starting",
          "while waiting for the gate the state is starting")
    second = ap.vst(OP_ON, ON_DPU, 90)
    check(second == (R_ALREADY, ST_STARTING, 0),
          "a second ON while one waits for the gate -> ALREADY, answered at "
          "once, and the first one keeps the deferred reply (%s)" % (second,))
    q.clock_step(1_300_000_000)
    s, d, b = ap.last()
    res = struct.unpack("<IiII", b[8:])
    check((s, d) == (V_VST, AP) and res[1] == R_NOT_READY and res[2] == ST_OFF,
          "after display-boot-timeout the deferred reply arrives: "
          "NOT_READY, state off (%s)" % (res,))
    x = q.events(cls="X", stream="vst", event="reject")
    check(x and x[-1]["kv"].get("why") == "gate-timeout",
          "X vst reject why=gate-timeout: %s" % (x[-1]["raw"] if x else "none"))
    check(kv(q.hook("vst status"))["gate_timeout"] == "1",
          "the gate-timeout counter: 1")
    # recovery: the AP opens the gate, the next ON goes through
    check(q.hook("vst gate open") == "ok", "vst gate open")
    check(ap.vst(OP_ON, ON_DPU, 90) == (R_OK, ST_STARTING, 0),
          "after the gate is open the next ON is accepted at once")
    q.clock_step(25_000_000)
    check(kv(q.hook("vst status"))["state"] == "on",
          "and reaches on: the timeout is recoverable")

with ql.VivianQTest(transcript=f"{OUT}/vst-gate2.transcript",
                    props={"display": "on", "display-gate": "boot"}) as q:
    ap = setup(q)
    check(ap.vst(OP_ON, ON_DPU, 72) is None, "ON deferred again")
    q.hook("vst gate open")
    s, d, b = ap.last()
    res = struct.unpack("<IiII", b[8:])
    check((s, d) == (V_VST, AP) and res[1] == R_OK and res[2] == ST_STARTING,
          "the gate opening before the timeout completes the ON: %s" % (res,))
    check(not q.events(cls="X", stream="vst", event="reject"),
          "and nothing was rejected")

# ------------------------------------------- 6. abnormal and recover
print("== 6. abnormal and recover")
with ql.VivianQTest(transcript=f"{OUT}/vst-abnormal.transcript",
                    props={"display": "on"}) as q:
    ap = setup(q)
    ap.vst(OP_ON, ON_DPU, 90)
    q.clock_step(25_000_000)
    ap.answer_report()
    check(q.hook("vst abnormal mipi") == "ok", "vst abnormal mipi")
    check(kv(q.hook("vst status"))["state"] == "abnormal", "the state is abnormal")
    got = ap.answer_report()
    check(got is not None and got[1] == b"VST_MIPI_ABNORMAL",
          "VST_MIPI_ABNORMAL is reported to XrDisplay: %s" % (got,))
    check(ap.vst(OP_ON, ON_DPU, 90) == (R_ABNORMAL, ST_FAULT, 0),
          "an ON while abnormal -> ABNORMAL")
    check(q.hook("vst recover") == "ok", "vst recover")
    check(kv(q.hook("vst status"))["state"] == "off",
          "recover leaves the service off, ready for a new ON")
    check(ap.vst(OP_ON, ON_DPU, 90) == (R_OK, ST_STARTING, 0),
          "and the next ON is accepted")
    check(q.hook("vst recover").startswith("error"),
          "vst recover while not abnormal -> error")
    check(q.hook("vst abnormal nosuch") == "unknown",
          "vst abnormal with an unknown kind -> unknown")
    check(q.hook("vst gate sideways") == "unknown",
          "vst gate with a bad argument -> unknown")
    check(q.hook("vst nosuch") == "unknown", "an unknown subcommand -> unknown")

# ------------------------------------------- 7. the frame side
print("== 7. frames follow the display state")
d = fresh("gate")
with ql.VivianQTest(transcript=f"{OUT}/vst-frames.transcript",
                    props={"display": "on", "frame-gate": "display",
                           "frame-dir": d, "frame-csv-drops": True,
                           "display-size-dpu": "512x64"}) as q:
    ap = setup(q)
    r1 = q.hook(f"frame replay {IN1}")
    r2 = q.hook(f"frame replay {IN1}")
    check(r1 == r2 and not r1.startswith("ok"),
          "a frame while the panels are dark is refused: %s" % r1)
    rows = rows_of(d)
    check(all(r["status"] == "drop:display-off" for r in rows) and len(rows) == 2,
          "the evidence table says drop:display-off: %s" %
          [r["status"] for r in rows])
    x = q.events(cls="X", stream="vst", event="frame-gate")
    check(x and x[-1]["kv"].get("n") == "2",
          "X vst frame-gate counts the blocked frames: %s" %
          (x[-1]["raw"] if x else "none"))
    ap.vst(OP_ON, ON_DPU, 90)
    q.clock_step(25_000_000)
    ap.answer_report()
    check(q.hook(f"frame replay {IN2}") == "ok seq=0 frame=2",
          "once the panels are lit the same frame tap records normally")
    fc = q.events(stream="vst", event="frame-check")
    check(len(fc) == 1 and fc[0]["kv"].get("mode") == "dpu" and
          fc[0]["kv"].get("fps") == "90" and fc[0]["kv"].get("want") == "512x64"
          and fc[0]["kv"].get("got") == "512x64" and
          fc[0]["kv"].get("match") == "1",
          "S vst frame-check records the asked-for mode against the real "
          "size: %s" % (fc[0]["raw"] if fc else "none"))
    ap.vst(OP_OFF)
    r3 = q.hook(f"frame replay {IN3}")
    check(not r3.startswith("ok"),
          "after display off a new frame is refused again, %s "
          "(no false report of a new frame)" % r3)
    ins = [r for r in rows_of(d) if r["status"] == "ok"]
    check(len(ins) == 1 and ins[0]["frame_no"] == "2",
          "exactly one frame was recorded, the one shown while on: %s" %
          [(r["frame_no"], r["status"]) for r in rows_of(d)])

d = fresh("mismatch")
with ql.VivianQTest(transcript=f"{OUT}/vst-mismatch.transcript",
                    props={"display": "on", "frame-dir": d,
                           "display-size-dpu": "4160x2176",
                           "display-size-bypass": "512x64"}) as q:
    ap = setup(q)
    ap.vst(OP_ON, ON_DPU, 90)
    q.clock_step(25_000_000)
    ap.answer_report()
    q.hook(f"frame replay {IN1}")
    fc = q.events(stream="vst", event="frame-check")
    check(fc and fc[-1]["kv"].get("want") == "4160x2176" and
          fc[-1]["kv"].get("got") == "512x64" and
          fc[-1]["kv"].get("match") == "0",
          "a frame that does not match the mode's size is recorded "
          "match=0, not dropped: %s" % (fc[-1]["raw"] if fc else "none"))
    check(len([r for r in rows_of(d) if r["status"] == "ok"]) == 1,
          "and the frame itself is still in the evidence table")
    ap.vst(OP_OFF)
    ap.vst(OP_ON, ON_BYPASS, 72)
    q.clock_step(25_000_000)
    q.hook(f"frame replay {IN2}")
    fc = q.events(stream="vst", event="frame-check")
    check(fc[-1]["kv"].get("mode") == "bypass" and
          fc[-1]["kv"].get("want") == "512x64" and
          fc[-1]["kv"].get("match") == "1",
          "the bypass mode is checked against its own size: %s" %
          fc[-1]["raw"])
    check(len(fc) == 2, "one frame-check line per mode, not per frame (%d)" %
          len(fc))

d = fresh("nogate")
with ql.VivianQTest(transcript=f"{OUT}/vst-nogate.transcript",
                    props={"display": "on", "frame-dir": d}) as q:
    check(q.hook(f"frame replay {IN1}") == "ok seq=0 frame=1",
          "without frame-gate=display the tap is not gated at all")
    check(not q.events(cls="X", stream="vst", event="frame-gate"),
          "and nothing is counted as blocked")

# ------------------------------------------- 8. property validation
print("== 8. property validation")


def realize_error(props):
    saved = os.dup(2)
    path = "%s/stderr.txt" % WORK
    with open(path, "w+") as fp:
        os.dup2(fp.fileno(), 2)
        try:
            with ql.VivianQTest(props=props, transcript="none") as q:
                q.hook("vst status")
            raised = False
        except Exception:                 # noqa: BLE001 - expected
            raised = True
        finally:
            os.dup2(saved, 2)
            os.close(saved)
    with open(path) as fp:
        return raised, fp.read()


for prop, val, want in [
        ("display", "maybe", "display must be"),
        ("display-gate", "later", "display-gate must be"),
        ("display-size-dpu", "4160", "display-size-dpu must be"),
        ("display-size-dpu", "0x10", "display-size-dpu must be"),
        ("display-size-bypass", "wide", "display-size-bypass must be"),
        ("display-fps-max", "0", "display-fps-max must be"),
        ("frame-gate", "sometimes", "frame-gate must be")]:
    raised, err = realize_error({prop: val})
    check(raised and want in err, "%s=%s is refused at realize with the "
          "intended message (%s)" % (prop, val,
          (err.strip().splitlines() or ["accepted"])[-1][-70:]))

# ------------------------------------------- 9. determinism
print("== 9. determinism")
sums = []
for i in (1, 2):
    d = fresh("det%d" % i)
    t = f"{OUT}/vst-det{i}.transcript"
    with ql.VivianQTest(transcript=t,
                        props={"display": "on", "frame-gate": "display",
                               "frame-dir": d, "display-size-dpu": "512x64"}) as q:
        ap = setup(q)
        ap.vst(OP_ON, ON_DPU, 90)
        q.clock_step(25_000_000)
        ap.answer_report()
        q.hook(f"frame replay {IN1}")
        ap.vst(OP_OFF)
        q.hook(f"frame replay {IN2}")
        q.hook("vst status")
        q.flush()
    with open(t) as fp:
        sums.append([l for l in fp if not l.startswith("#")])
check(sums[0] == sums[1], "two identical runs: byte-identical transcripts")

print("\n# %d checks, %d failed" % (checks, len(failures)))
for f in failures:
    print("# FAIL %s" % f)
sys.exit(1 if failures else 0)
