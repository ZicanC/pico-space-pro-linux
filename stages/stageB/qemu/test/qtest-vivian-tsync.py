#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-tsync - SERVICES layer, stage B8: the time-sync peer of vivian-ep
(docs/b8-timesync-spec.md 2 and 5, docs/b8-model.md).

Checks: the peer is off and silent by default; the synthetic clock cnt(T) / Q / vclock
(spec 5.2, computed here independently, counter period 52 ns as with cntfrq=19200000);
hook "tsync" (on/off, now, pulse, arm, get, last, set, ipc, reset) and its replies; the
message {0x30530705, seq, vts, mcu_off} on (4,5) in register mode with MSI 16, sent
tsync-ipc-delay after the pulse and only when the AP acknowledged the previous one
(SEND = 2); nothing is sent with "tsync ipc off" or while the link is down; reset; two
identical runs give byte-identical transcripts.

Usage (host): [QEMU_VOLUME=psl-stageb-qemu] python3 qemu/test/qtest-vivian-tsync.py
"""

import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/a/qtest"
ID = 0x30530705
P = 52
US = 1000
M64 = (1 << 64) - 1


def cnt(t):
    return t // P


def qns(tick):
    return tick * 625 // 12


def vclock(tick, v0=5_000_000_000, ppm=20):
    q = qns(tick)
    d = q * abs(ppm) // 1_000_000
    return (v0 + q + (d if ppm >= 0 else -d)) & M64


def words(seq, vts, mcu):
    mcu &= M64
    return [ID, seq, vts & 0xFFFFFFFF, vts >> 32, mcu & 0xFFFFFFFF, mcu >> 32]


def setup(q):
    q.enumerate()
    q.assign_bars()
    q.enable(mem=True, bme=True)
    q.msi_enable(mme=5, mask=0xFFFFFFFF & ~(1 << 16))   # only MSI 16 unmasked


def rx(q):
    out = []
    for e in q.events(stream=f"lipc.{ID:#010x}", event="ipc-rx"):
        out.append([int(x, 16) for x in e["kv"]["w"].strip("[]").split(",")])
    return out


def ack(q):
    """AP rx handler of (4,5): SEND = 2 lets the next register-mode message out."""
    q.writel(q.mbox_addr(4, 5, "SEND"), 2)


def run(check, transcript):
    with ql.VivianQTest(transcript=transcript, props={"tsync-cnt-period": P}) as q:
        setup(q)
        print("== off by default")
        q.clock_step(50 * ql.MS)
        check("no tsync line, no 0x30530705 message", not q.events(stream="tsync") and not rx(q))
        check("tsync pulse while off -> off", q.hook("tsync pulse") == "off")
        check("tsync arm while off -> off", q.hook("tsync arm 1000 500 2") == "off")
        check("tsync last -> none", q.hook("tsync last") == "none")
        check("tsync now -> ok <cnt(now)> (works while off)", q.hook("tsync now") == f"ok {cnt(q.now())}",
              q.hook_reply())
        check("unknown sub-command -> unknown", q.hook("tsync frob") == "unknown" and q.hook("tsync") == "unknown")
        check("still nothing logged on stream tsync", not q.events(stream="tsync"))

        print("== tsync on, relative pulse")
        check("tsync on -> ok ('S tsync tsync op=on')", q.hook("tsync on") == "ok" and
              q.events(stream="tsync", event="tsync")[-1]["kv"] == {"op": "on"})
        t = q.now() + 1000 * US
        r = q.hook("tsync pulse")
        check("tsync pulse -> ok 0 <tick of now + 1000 us>", r == f"ok 0 {cnt(t)}", r)
        p = q.events(stream="tsync", event="pulse")
        check("S tsync pulse seq=0x0 tick= vts= mcu_off=0x186a0 src=hook",
              p and p[-1]["kv"] == {"seq": "0x0", "tick": hex(cnt(t)), "vts": hex(vclock(cnt(t))),
                                    "mcu_off": "0x186a0", "src": "hook"}, p[-1]["raw"] if p else "none")
        check("tsync last / get 0 -> ok 0 <tick> <vts> 100000",
              q.hook("tsync last") == f"ok 0 {cnt(t)} {vclock(cnt(t))} 100000" and
              q.hook("tsync get 0") == q.hook("tsync last"), q.hook_reply())
        check("tsync get 5 -> none", q.hook("tsync get 5") == "none")
        q.clock_step(2900 * US)
        check("message not sent before pulse time + tsync-ipc-delay (2000 us)", not rx(q))
        m0 = q.msi_counts().get(16, 0)
        q.clock_step(200 * US)
        got = rx(q)
        check("then {0x30530705, seq 0, vts lo, vts hi, mcu_off lo, mcu_off hi} on (4,5), register mode",
              len(got) == 1 and got[0][:6] == words(0, vclock(cnt(t)), 100000) and
              q.events(stream=f"lipc.{ID:#010x}", event="ipc-rx")[-1]["kv"].get("d") == "4" and
              q.events(stream=f"lipc.{ID:#010x}", event="ipc-rx")[-1]["kv"].get("c") == "5" and
              q.events(stream=f"lipc.{ID:#010x}", event="ipc-rx")[-1]["kv"].get("mode") == "reg",
              str(got))
        check("  MSI 16 raised once", q.msi_counts().get(16, 0) == m0 + 1, str(q.msi_counts()))
        dr = [q.readl(q.mbox_addr(4, 5, f"DR{i}")) for i in range(7)]
        check("  DR0..DR6 of (4,5) hold the 6 words and 0", dr == words(0, vclock(cnt(t)), 100000) + [0], str(dr))
        ack(q)

        print("== parameters")
        check("tsync set ppm -20 / v0 0 / mcu-off -7 / ipc-delay 500 -> ok",
              q.hook("tsync set ppm -20") == "ok" and q.hook("tsync set v0 0") == "ok" and
              q.hook("tsync set mcu-off -7") == "ok" and q.hook("tsync set ipc-delay 500") == "ok")
        check("bad set -> unknown", q.hook("tsync set ppm 2000000") == "unknown" and
              q.hook("tsync set nosuch 1") == "unknown")
        t = q.now() + 250 * US
        r = q.hook("tsync pulse 250")
        check("pulse 250: seq 1, tick of now + 250 us", r == f"ok 1 {cnt(t)}", r)
        q.clock_step(800 * US)
        got = rx(q)
        check("  message after 250 + 500 us: vts = Q - floor(Q * 20 / 10^6), mcu_off = -7",
              len(got) == 2 and got[1][:6] == words(1, vclock(cnt(t), 0, -20), -7), str(got[-1:]))
        ack(q)
        q.hook("tsync set ppm 20")
        q.hook("tsync set v0 5000000000")
        q.hook("tsync set mcu-off 100000")
        q.hook("tsync set ipc-delay 2000")

        print("== absolute schedule (tsync arm)")
        now_ms = q.now() // ql.MS
        t0 = now_ms + 100
        check("tsync arm in the past -> late", q.hook(f"tsync arm {now_ms - 1} 500 3") == "late")
        check("tsync arm bad arguments -> unknown", q.hook("tsync arm 1 0 3") == "unknown")
        check(f"tsync arm {t0} 500 3 -> ok", q.hook(f"tsync arm {t0} 500 3") == "ok")
        seen = []
        for k in range(3):
            tk = (t0 + 500 * k) * ql.MS
            q.clock_set(tk + 3 * ql.MS)
            seen.append(rx(q)[-1][:6] == words(2 + k, vclock(cnt(tk)), 100000) and
                        q.hook(f"tsync get {2 + k}") == f"ok {2 + k} {cnt(tk)} {vclock(cnt(tk))} 100000")
            ack(q)
        check("3 pulses at t0 + 500k ms: tick = floor(T_k / 52), vts = vclock(T_k), seq 2..4", all(seen), str(seen))
        check("  pulse lines carry src=arm", [e["kv"]["src"] for e in q.events(stream="tsync", event="pulse")][-3:] ==
              ["arm"] * 3)
        n = len(rx(q))
        q.clock_step(1500 * ql.MS)
        check("  schedule ends after count pulses", len(rx(q)) == n)

        print("== AP does not acknowledge: the next message waits")
        q.hook("tsync pulse")
        q.clock_step(5 * ql.MS)
        n = len(rx(q))
        q.hook("tsync pulse")
        q.clock_step(5 * ql.MS)
        check("second message held back until SEND = 2", len(rx(q)) == n)
        ack(q)
        q.clock_step(1 * ql.MS)
        check("  delivered after the acknowledge", len(rx(q)) == n + 1 and rx(q)[-1][1] == 6, str(rx(q)[-1]))
        ack(q)

        print("== tsync ipc off, link down, off, reset")
        check("tsync ipc off -> ok", q.hook("tsync ipc off") == "ok")
        n = len(rx(q))
        r = q.hook("tsync pulse")
        q.clock_step(5 * ql.MS)
        x = q.events(cls="X", stream="tsync", event="tsync-nosend")
        check("pulse latched (seq 7, in the history) but not sent: X tsync tsync-nosend seq=0x7 why=ipc-off",
              r.startswith("ok 7 ") and len(rx(q)) == n and x and x[-1]["kv"] == {"seq": "0x7", "why": "ipc-off"} and
              q.hook("tsync last").startswith("ok 7 "), x[-1]["raw"] if x else "none")
        q.hook("tsync ipc on")
        q.enable(mem=True, bme=False)
        q.hook("tsync pulse")
        q.clock_step(5 * ql.MS)
        x = q.events(cls="X", stream="tsync", event="tsync-nosend")
        check("link down: why=link", x[-1]["kv"] == {"seq": "0x8", "why": "link"}, x[-1]["raw"])
        q.enable(mem=True, bme=True)
        q.hook("tsync pulse")
        q.clock_step(5 * ql.MS)
        check("link up again: seq continues (9) and is delivered", rx(q)[-1][1] == 9, str(rx(q)[-1]))
        ack(q)
        q.hook(f"tsync arm {q.now() // ql.MS + 50} 100 5")
        check("tsync off -> ok; pending schedule cancelled", q.hook("tsync off") == "ok")
        n = len(rx(q))
        q.clock_step(700 * ql.MS)
        check("  no pulse after off", len(rx(q)) == n and q.hook("tsync pulse") == "off")
        check("tsync on, tsync reset -> ok: seq and history cleared", q.hook("tsync on") == "ok" and
              q.hook("tsync reset") == "ok" and q.hook("tsync last") == "none" and
              q.hook("tsync pulse").startswith("ok 0 "))
        q.clock_step(5 * ql.MS)
        ack(q)
        q.flush()
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def prop_run(check):
    print("== properties tsync=on, tsync-v0, tsync-ppm, tsync-mcu-off, tsync-ipc-delay; pose stamps")
    with ql.VivianQTest(transcript=f"{OUT}/qtest-tsync-props.transcript",
                        props={"tsync": True, "tsync-cnt-period": P, "tsync-v0": 123, "tsync-ppm": -5,
                               "tsync-mcu-off": -42, "tsync-ipc-delay": 100}) as q:
        setup(q)
        t = q.now() + 1000 * US
        r = q.hook("tsync pulse")
        q.clock_step(1200 * US)
        check("peer on from reset; message uses the property values",
              r == f"ok 0 {cnt(t)}" and rx(q) and rx(q)[-1][:6] == words(0, vclock(cnt(t), 123, -5), -42),
              str(rx(q)))
    with ql.VivianQTest(props={"tsync-cnt-period": 0}) as q:
        setup(q)
        q.clock_step(10 * ql.MS)
        r = q.hook("tsync now")
        cpus = q.qmp("query-cpus-fast")
        hz = q.qmp("qom-get", path=cpus[0]["qom-path"], property="cntfrq")
        per = 10**9 // hz if 0 < hz < 10**9 else 1
        check(f"tsync-cnt-period=0: period floor(10^9 / cntfrq) of the first CPU (cntfrq {hz} -> {per} ns)",
              r == f"ok {q.now() // per}", f"{r} now={q.now()}")
    try:
        with ql.VivianQTest(props={"tsync-ppm": 2000000}) as q:
            q.enumerate()
        started = True
    except Exception:
        started = False
    check("tsync-ppm out of range -> device not created", not started)


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()
    digests = []
    for n in (1, 2):
        print(f"######## run {n}")
        digests.append(run(check, f"{OUT}/qtest-tsync-{n}.transcript"))
        print(f"######## run {n}: transcript sha256 {digests[-1]}")
    check("two identical runs give byte-identical transcripts", digests[0] == digests[1])
    prop_run(check)
    return check.summary("qtest-vivian-tsync")


if __name__ == "__main__":
    sys.exit(main())
