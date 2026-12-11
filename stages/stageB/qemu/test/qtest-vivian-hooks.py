#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtest-vivian-hooks: kernel-free checks of the test-hook layer of vivian-ep.

Covers device-spec 16 (vivian-hooks) and the CORE-owned commands:
  * scenario file: '<virtual ms> <command>' lines, comments / blank lines / tabs,
    stable time ordering, execution on QEMU_CLOCK_VIRTUAL (transcript-vtime=on gives
    the exact @ns of each line), absolute time, replies logged; a malformed
    scenario file makes realize fail;
  * QMP 'hook' property: set runs a command, get returns the last reply;
  * log format: 'S hook hook cmd= src= args=<%XX-escaped>' and 'S hook hook-done ...
    len= reply=', unknown words, 'help' vocabulary (CORE words present);
  * CORE commands from a scenario: ipc-stall (effect on a doorbell), heartbeat
    (0x22231003 every 10 s on (4,2)), suspend (err while the link is down, ok when
    up), msi-test / link-down / link-up, x-ipc-* test hooks.

Usage (host): QEMU_VOLUME=<vol> python3 qemu/test/qtest-vivian-hooks.py
"""

import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qtestlib as ql  # noqa: E402

ql.ensure_container(__file__)

OUT = "/stageb/out/p3/a/qtest"   # P3 qtest owner ref-a (was out/p1-dm-core)
SCENARIO = f"{OUT}/qtest-hooks.scenario"
BAD_SCENARIO = f"{OUT}/qtest-hooks-bad.scenario"
CORE_WORDS = {"echo", "help", "msi-test", "link-down", "link-up", "ipc-stall", "heartbeat",
              "suspend", "x-ipc-force-mem", "x-ipc-a2v", "x-ipc-v2a", "x-ipc-notify",
              "x-ipc-state"}

SCENARIO_TEXT = """# scenario for qtest-vivian-hooks (virtual ms, absolute)
\t
300 suspend
100 echo first line
100\techo second line, same time (stable order)
2000 ipc-stall on
2100 ipc-stall off
2200 heartbeat on
50 echo  two  spaces %percent
33000 heartbeat off
34000 x-ipc-state
35000 link-down
35500 link-up
36000 help
"""


def run(check, transcript):
    with open(SCENARIO, "w") as f:
        f.write(SCENARIO_TEXT)
    props = {"scenario": SCENARIO, "transcript-vtime": True}
    with ql.VivianQTest(transcript=transcript, props=props) as q:
        print("== scenario loading")
        sc = q.events(cls="S", stream="hook", event="scenario")
        check("'S hook scenario lines=12' (comments, blank and tab-only lines skipped)",
              len(sc) == 1 and sc[0]["kv"] == {"lines": "12"}, str([e["raw"] for e in sc]))

        print("== QMP hook property")
        check("set/get: 'echo hi there' -> 'hi there'", q.hook("echo hi there") == "hi there")
        check("get repeats the last completed reply", q.hook_reply() == "hi there")
        check("unknown word -> 'unknown'", q.hook("nosuch 1 2") == "unknown")
        check("empty echo -> empty reply", q.hook("echo") == "")
        words = set(q.hook("help").split())
        check("help lists the CORE command words", CORE_WORDS <= words,
              str(sorted(CORE_WORDS - words)))
        ev = q.events(cls="S", stream="hook", event="hook", src="qmp")
        check("'S hook hook cmd=echo src=qmp args=hi%20there'",
              ev and ev[0]["kv"] == {"cmd": "echo", "src": "qmp", "args": "hi%20there"},
              ev[0]["raw"] if ev else "")
        dn = q.events(cls="S", stream="hook", event="hook-done", src="qmp")
        check("'S hook hook-done cmd=echo src=qmp len=8 reply=hi%20there'",
              dn and dn[0]["kv"] == {"cmd": "echo", "src": "qmp", "len": "8",
                                     "reply": "hi%20there"}, dn[0]["raw"] if dn else "")
        check("usage replies for bad arguments", q.hook("heartbeat maybe").startswith("usage")
              and q.hook("x-ipc-a2v 4 0 1").startswith("usage")
              and q.hook("x-ipc-force-mem").startswith("usage"))

        print("== scenario execution on virtual time")
        q.clock_set(60 * ql.MS)
        s = q.events(cls="S", stream="hook", event="hook", src="scenario")
        check("50 ms line ran at exactly 50 ms with %XX-escaped args",
              len(s) == 1 and s[0]["ns"] == 50 * ql.MS and
              s[0]["kv"]["args"] == "%20two%20%20spaces%20%25percent", str([e["raw"] for e in s]))
        d = q.events(cls="S", stream="hook", event="hook-done", src="scenario")
        check("its reply is the verbatim text after 'echo '",
              d and d[0]["kv"]["reply"] == "%20two%20%20spaces%20%25percent")
        q.clock_set(150 * ql.MS)
        d = q.events(cls="S", stream="hook", event="hook-done", src="scenario")
        check("two lines with the same time run in file order at 100 ms",
              [e["kv"]["reply"] for e in d[1:]] == [
                  "first%20line", "second%20line,%20same%20time%20(stable%20order)"],
              str([e["raw"] for e in d]))
        check("... both stamped 100 ms", [e["ns"] for e in d[1:]] == [100 * ql.MS] * 2)
        q.clock_set(310 * ql.MS)
        d = q.events(cls="S", stream="hook", event="hook-done", src="scenario")
        check("300 ms suspend while the link is down -> 'err -11'",
              d[-1]["kv"]["cmd"] == "suspend" and d[-1]["kv"]["reply"] == "err%20-11",
              d[-1]["raw"])

        print("== CORE commands under a scenario, link up")
        q.enumerate()
        q.assign_bars()
        q.enable(mem=True, bme=True)
        q.msi_enable(mme=5, mask=1 << 13)               # no handshake in this test
        q.iatu_program_reference()
        check("suspend via QMP with the link up -> ok", q.hook("suspend") == "ok")
        q.writel(q.mbox_addr(4, 1, "SEND"), 2)
        q.clock_set(2050 * ql.MS)
        q.msi_clear()
        q.writel(q.mbox_addr(1, 0, "DR0"), 0x10630F02)
        q.writel(q.mbox_addr(1, 0, "SEND"), 1)
        check("scenario 'ipc-stall on' at 2000 ms: doorbell not answered",
              q.readl(q.mbox_addr(1, 0, "SEND")) == 1 and q.msi_counts() == {})
        q.clock_set(2150 * ql.MS)
        q.writel(q.mbox_addr(1, 1, "DR0"), 0x10630F02)
        q.writel(q.mbox_addr(1, 1, "SEND"), 1)
        # P3 (ref-a): at 'ipc-stall off' the swallowed (1,0) doorbell is delivered (MSI 26)
        check("scenario 'ipc-stall off' at 2100 ms: stalled (1,0) doorbell resumed (MSI 26), "
              "new (1,1) doorbell answered (MSI 27)",
              q.readl(q.mbox_addr(1, 0, "SEND")) == 2 and
              q.readl(q.mbox_addr(1, 1, "SEND")) == 2 and q.msi_counts() == {26: 1, 27: 1} and
              bool(q.events(cls="S", stream="ipc.d1c0", event="ipc-stall-resume")),
              str(q.msi_counts()))
        hb = []
        for t in (12200, 22200, 32200, 42200):
            q.clock_set(t * ql.MS + 1)
            if q.readl(q.mbox_addr(4, 2, "SEND")) == 1:
                hb.append((q.readl(q.mbox_addr(4, 2, "DR0")), q.readl(q.mbox_addr(4, 2, "DR1"))))
                q.writel(q.mbox_addr(4, 2, "SEND"), 2)
        check("heartbeat on at 2.2 s, off at 33 s: 0x22231003/2 at 12.2, 22.2, 32.2 s",
              hb == [(0x22231003, 2)] * 3, str(hb))
        ev = q.events(cls="S", stream="lipc.0x22231003", event="ipc-rx")
        check("heartbeat lines 'S lipc.0x22231003 ipc-rx d=4 c=2 mode=reg w=[0x22231003,0x2,..]'",
              len(ev) == 3 and ev[0]["kv"]["w"] == "[0x22231003,0x2,0x0,0x0,0x0,0x0,0x0]" and
              ev[0]["ns"] == 12200 * ql.MS, str([e["raw"] for e in ev]))
        q.clock_set(36500 * ql.MS)
        d = {e["kv"]["cmd"]: e["kv"]["reply"] for e in
             q.events(cls="S", stream="hook", event="hook-done", src="scenario")}
        check("x-ipc-state at 34 s -> hs=idle (vector 13 masked)",
              d.get("x-ipc-state") == "hs=idle%20mem=0%20ring=0", str(d))
        check("link-down at 35 s / link-up at 35.5 s -> ok; link state down meanwhile",
              d.get("link-down") == "ok" and d.get("link-up") == "ok" and
              q.events(stream="pci", event="link")[-1]["kv"]["state"] == "down")
        hd = [e for e in q.events(cls="S", stream="hook", event="hook-done", src="scenario")
              if e["kv"]["cmd"] == "help"]
        check("help ran from the scenario at 36 s (reply escaped, cut at 96 chars + '~')",
              len(hd) == 1 and hd[0]["ns"] == 36000 * ql.MS and
              hd[0]["kv"]["reply"].endswith("~") and int(hd[0]["kv"]["len"]) > 96,
              str([e["raw"] for e in hd]))
    return hashlib.sha256(open(transcript, "rb").read()).hexdigest()


def bad_scenario(check):
    print("== malformed scenario file")
    with open(BAD_SCENARIO, "w") as f:
        f.write("10 echo ok\nabc echo bad\n")
    try:
        with ql.VivianQTest(transcript=f"{OUT}/qtest-hooks-bad.transcript",
                            props={"scenario": BAD_SCENARIO}) as q:
            q.hook("echo")
        ok = False
    except Exception as e:                          # realize fails -> QEMU exits
        ok = True
        print(f"     (expected) {type(e).__name__}: {e}")
    check("realize refuses a scenario line without '<virtual ms> <command>'", ok)


def main():
    os.makedirs(OUT, exist_ok=True)
    check = ql.Checker()
    d = []
    for n in (1, 2):
        print(f"######## run {n}")
        d.append(run(check, f"{OUT}/qtest-hooks-{n}.transcript"))
        print(f"######## run {n}: transcript sha256 {d[-1]}")
    check("two runs give byte-identical transcripts", d[0] == d[1])
    bad_scenario(check)
    return check.summary("QTEST-VIVIAN-HOOKS")


if __name__ == "__main__":
    sys.exit(main())
