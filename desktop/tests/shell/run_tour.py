#!/usr/bin/env python3
# SPDX-License-Identifier: BSL-1.0
"""Runs in the session of the end-to-end test: lets the recording of tour.py play from stop to stop. At every stop it
waits for what the plan names, keeps the table of nodes and windows, takes a picture when the plan says so, runs the
commands of the stop and lets the recording go on. Whether all of that is right is decided later (shell_checks.py).

    run_tour.py PLAN RESULTS PREFIX

Environment: PSL_TOUR_PROBE (file the probe application writes), PSL_SPACED_EVENTS, PSL_TOUR_SHOT (grim:<output>, or
"host": the test bench outside of the virtual machine takes the picture when it reads "PSL-COMPTEST shot <name>" and
puts an ack file into PSL_TOUR_ACK), PSL_TOUR_FRESH (a command that returns when what has been drawn so far is on the
display; without it half a second is waited), PSL_TOUR_SLOW (factor for all time limits, default 1).
"""
import json, os, re, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
plan, results, prefix = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3]
probe_file, events_file = os.environ["PSL_TOUR_PROBE"], os.environ["PSL_SPACED_EVENTS"]
shot_by, slow = os.environ.get("PSL_TOUR_SHOT", "grim:HEADLESS-1"), float(os.environ.get("PSL_TOUR_SLOW", "1"))
timeouts = 0


def say(text):
    print("[tour] " + text, flush=True)


def run(*argv):
    r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=HERE)
    return r.stdout


def ctl(*argv):
    return run("psl-spacectl", *argv)


def keep(name, text):
    with open(os.path.join(results, "%s%s" % (prefix, name)), "w") as f:
        f.write(text)


def lines(text):
    out = []
    for line in text.splitlines():
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def read(path):
    try:
        with open(path) as f:
            return lines(f.read())
    except OSError:
        return []


def nodes():
    return {n["id"]: n for n in lines(ctl("nodes"))}


def windows():
    """What list says of the windows: id -> (width, height) of the picture that is shown"""
    out = {}
    for m in re.finditer(r"^window id=(\S+) .*captured=(\d+)x(\d+) .*uploads=(\d+)", ctl("list"), re.M):
        if int(m[4]) > 0:
            out[m[1]] = (int(m[2]), int(m[3]))
    return out


def probe_count(what):
    n = 0
    for e in read(probe_file):
        mouse = e.get("type") == "mouse"
        n += (what == "size" and e.get("type") == "size" or what == "click-left" and mouse and e["button"] == 0 and not e["down"]
              or what == "click-right" and mouse and e["button"] == 2 and not e["down"] or what == "wheel-down" and mouse and e["button"] == 65)
    return n


def probe_size():
    """What the terminal has told the probe last: its size in pixels, whole cells"""
    return next(((e["w"], e["h"]) for e in reversed(read(probe_file)) if e.get("type") == "size"), (0, 0))


def typed():
    """The text that the probe has got from a keyboard"""
    return b"".join(e["bytes"].encode("latin-1") for e in read(probe_file) if e.get("type") == "key").decode("utf-8", "replace")


def met(cond):
    kind, args = cond[0], cond[1:]
    if kind in ("shown", "hidden", "gone"):
        n = nodes().get(args[0])
        return bool(n and n["visible"]) if kind == "shown" else n is None or (kind == "hidden" and not n["visible"])
    if kind == "window":
        n = nodes().get(args[0])
        return bool(n and n["visible"]) and windows().get(args[0]) == tuple(args[1:])
    if kind == "hot":
        hover = [e for e in read(events_file) if e.get("type") == "hover"]
        return bool(hover) and hover[-1].get("object") == args[0] and hover[-1].get("region") == args[1]
    if kind == "probe":
        return probe_count(args[0]) >= args[1]
    if kind == "fits":  # less than a cell is missing
        return all(abs(a - b) <= 40 for a, b in zip(probe_size(), args))
    if kind == "typed":
        return typed() == args[0]
    if kind in ("loaded", "around"):  # the picture args[0], or none
        m = re.search(r"^surroundings can=yes scenery=(\S+) ready=1 half=([0-9.]+) seen=([0-9.]+) ", ctl("status"), re.M)
        if kind == "loaded" or not m:
            return bool(m) and m[1] == args[0]
        half = 180 if args[1] >= 1 else 99 * args[1]  # open as far as immersion args[1] says (6.6), to a row of the picture
        return m[1] == args[0] and abs(float(m[2]) - half) < 0.2 and float(m[3]) == (args[0] != "none")
    raise ValueError("unknown condition %r" % (cond,))


def wait(what, test, seconds):
    global timeouts
    end = time.monotonic() + seconds * slow
    while not test():
        if time.monotonic() > end:
            timeouts += 1
            say("timeout %s" % what)
            return False
        time.sleep(0.1)
    return True


def settle():
    """Until no window and no panel has changed for a second and a half."""
    last, since, end = None, time.monotonic(), time.monotonic() + 40 * slow
    while time.monotonic() < end:
        now = re.findall(r"captures=\d+ uploads=\d+|^panel .*commits=\d+", ctl("list"), re.M)
        if now != last:
            last, since = now, time.monotonic()
        elif time.monotonic() - since > 1.5 * slow:
            return
        time.sleep(0.2)


def mono():
    m = re.search(r"^clock mono_ns=(\d+)$", ctl("status"), re.M)
    return "%.3f" % (int(m[1]) / 1e9) if m else "0"


def shot(name, view):
    global timeouts
    settle()
    # A notice (9.7) stays for 3 s by a clock of its own: it must not go away between its picture and that of everything.
    wait("no toast at %s" % name, lambda: not nodes().get("toast", {"visible": False})["visible"], 15)
    full = prefix + name
    listing = ctl("list")
    keep(name + "-list.txt", listing)
    keep(name + "-nodes.jsonl", ctl("nodes"))
    for n, node in nodes().items():
        if node["visible"]:
            ctl("dump", n, os.path.join(results, "%s-ref-%s.pam" % (full, n.replace(":", "."))))
    fresh = os.environ.get("PSL_TOUR_FRESH")
    if not fresh:
        time.sleep(0.5)
    elif subprocess.run(["sh", "-c", fresh]).returncode:
        timeouts += 1
        say("timeout fresh-%s" % full)
    before = mono()
    if shot_by == "host":
        ack = os.path.join(os.environ["PSL_TOUR_ACK"], "ack-" + full)
        print("PSL-COMPTEST shot %s" % full, flush=True)
        wait("ack-" + full, lambda: os.path.exists(ack), 300)
    else:
        run("grim", "-o", shot_by.split(":", 1)[1], "-t", "ppm", os.path.join(results, full + ".ppm"))
    keep(name + ".meta", "mono_before=%s\nmono_after=%s\nhow=%s\n" % (before, mono(), shot_by))
    if view:
        ctl("dump", "view", os.path.join(results, full + "-view.ppm"))
    say("shot %s" % full)


def held(frame):
    return " held=%d " % frame in ctl("simclock", "status")


started = False
for i, stop in enumerate(plan["stops"]):
    if not started:
        # The first stop is before the recording begins: the session stands still on its first frame.
        pass
    else:
        wait("frame-%d" % stop["frame"], lambda: held(stop["frame"]), 120)
    for cond in stop["wait"]:
        wait("%s: %s" % (stop["name"], " ".join(map(str, cond))), lambda: met(cond), 30)
    if stop["shot"]:
        shot(stop["name"], stop["view"])
    keep(stop["name"] + "-nodes.jsonl", ctl("nodes"))
    say("stop %s: %s" % (stop["name"], ctl("simclock", "status").strip()))
    for command in stop["then"]:
        say("%s: %s" % (" ".join(command), run(*command).strip()))
    if i + 1 < len(plan["stops"]):
        answer = ctl("simclock", "hold", str(plan["stops"][i + 1]["frame"])).strip()
        if not answer.startswith("OK"):
            timeouts += 1
            say("hold: " + answer)
    say(ctl("simclock", "release" if started else "start").strip())
    started = True
wait("replay-ended", lambda: " ended=1 " in ctl("simclock", "status"), 60)
keep("clock.txt", ctl("simclock", "status"))
keep("timeouts.txt", "%d\n" % timeouts)
sys.exit(1 if timeouts else 0)
