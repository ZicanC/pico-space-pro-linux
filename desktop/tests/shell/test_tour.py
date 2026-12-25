#!/usr/bin/env python3
# SPDX-License-Identifier: BSL-1.0
"""Plays the walk of tour.py into the rules engine alone: the same scenario and the same plan as the end-to-end scene
container-shell, but in a second and on any machine. This file acts as psl-shell: it adds the panels with the regions
of desktop/docs/05-shell.md section 9 and does what is clicked.

    test_tour.py TOUR_CORE [-v]     TOUR_CORE: tour_core.c compiled together with shell_core.c
"""
import json, math, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "../../../simulator")]
import geometry as g, shell_checks, tour
from psl_sim import world

FINGERS = ((7, 8, 9, 10), (12, 13, 14, 15), (17, 18, 19, 20), (22, 23, 24, 25))  # knuckle ... tip, XR_EXT_hand_tracking


class Core:
    def __init__(self, exe):
        self.p = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.events = []
        self.frame = 1

    def ask(self, *words):
        self.p.stdin.write(" ".join("%.10g" % w if isinstance(w, float) else str(w) for w in words) + "\n")
        self.p.stdin.flush()
        out = []
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise SystemExit("tour_core ended")
            if line == ".\n":
                break
            out.append(json.loads(line))
        new = [e for e in out if "event" in e]
        for e in new:
            e["type"], e["frame"] = e.pop("event"), self.frame
            # The keys are written without their names (8.6); FakeShell needs them.
            e["key"] = e["region"][4:] if e["region"].startswith("key:") else None
            e["region"] = "key" if e["key"] else e["region"] or None
            e["corner"] = e["corner"] if e["corner"] >= 0 else None
        self.events += new
        return [e for e in out if "type" not in e], new

    def nodes(self):
        return {n["id"]: n for n in self.ask("nodes")[0]}


def hand_words(h):
    """What psl-spaced makes of the joints of a hand (5.1, 5.4)"""
    if not h["tracked"]:
        return [0] + [0.0] * 4 + [0] + [0.0] * 10
    j = [tuple(x[:3]) for x in h["joints"]]
    q = tuple(h["joints"][0][3:7])
    ratio = [g.dist(j[f[0]], j[f[3]]) / sum(g.dist(j[a], j[b]) for a, b in zip(f, f[1:])) for f in FINGERS]
    spread = min(1.0, max(0.0, (sum(ratio) / 4 - 0.55) / 0.40))
    mid = g.mul(g.add(j[5], j[10]), 0.5)
    return [1, g.dist(j[5], j[10]), *mid, 1, *j[0], *g.qrot(q, (0.0, -1.0, 0.0)), *g.qrot(q, (0.0, 0.0, -1.0)), spread]


class FakeShell:
    """As much of psl-shell as the walk needs."""

    def __init__(self, core):
        self.core, self.todo = core, []
        ask = core.ask
        ask("space", 1)
        ask("add", "palm", "palm", 96, 72)
        ask("region", "palm", "home", "button", 26, 30, 44, 36)
        w = g.dock_width(1 + tour.PINNED)
        ask("add", "dock", "dock", w, 292)
        ask("region", "dock", "plate", "move", 0, 76, w, 88)
        ask("region", "dock", "grip", "move", w / 2 - 48, 241, 96, 48)
        for i, name in enumerate(("library", "app:" + tour.PROBE, "app:" + tour.FILES)):
            x, y = g.dock_item(i, 1 + tour.PINNED)
            ask("region", "dock", name, "button", x - 38, y - 38, 76, 76)
        for name, x, wide in (("spaces", 0, 56), ("tasks", 56, 56), ("status", 112, 160), ("notes", 272, 56)):
            ask("region", "dock", name, "button", w / 2 - 164 + x, 168, wide, 48)
        ask("add", "library", "library", *g.LIBRARY)
        ask("region", "library", "grid", "scroll", 0, 219, g.LIBRARY[0], 501)
        for i, name in enumerate((tour.PROBE, tour.FILES)):
            x, y = g.library_icon(i)
            ask("region", "library", "app:" + name, "button", x - 60, y - 44, 120, 134)
        ask("add", "control", "control", 740, 592)
        ask("region", "control", "plate", "area", 40, 0, 660, 420)
        for name, (x, y) in (("home", g.CONTROL_HOME), ("close", g.CONTROL_CLOSE)):
            ask("region", "control", name, "button", x - 32, y - 28, 64, 56)
        ask("add", "keyboard", "keyboard", 744, 464)
        ask("region", "keyboard", "plate", "area", 0, 64, 744, 400)
        for name in ("language", *"nihao"):
            x, y = g.key(name)
            ask("region", "keyboard", "key:" + name, "button", x - 33, y - 32, 66, 64)
        ask("region", "keyboard", "key:word-0", "button", 12, 0, 80, 64)
        ask("add", "corner", "corner", 40, 40)
        ask("region", "corner", "dot", "area", 0, 0, 40, 40)
        ask("add", "pin", "pin", 420, 508)
        for i, name in enumerate((*"123456789", "cancel", "0", "back")):
            if name != "cancel":  # it is not there while it is locked
                ask("region", "pin", "key:" + name, "button", 32 + 124 * (i % 3), 172 + 80 * (i // 3), 108, 64)
        ask("show", "dock")
        ask("show", "library")
        self.writing = False
        self.locks, self.pin = False, ""  # whether there is a PIN; what has been typed

    def window(self, name, source):
        self.core.ask("add", name, "window", *tour.FIRST)
        self.core.ask("add", "bar:" + name, "bar", 300, 104)
        for region, *what in (("bar", "area", 0, 0, 300, 104), ("move", "move", 102, 0, 96, 104), ("close", "button", 0, 24, 102, 56),
                              ("min", "button", 198, 24, 102, 56)):
            self.core.ask("region", "bar:" + name, region, *what)
        self.core.ask("attach", "bar:" + name, name, 0, 0, "below", 0)
        self.core.ask("show", "bar:" + name)
        self.core.ask("place", name, source)

    def menu(self, bar):
        """That of two windows in a group; there is no third one that could join them (9.6)."""
        h = 8 + 7 * g.MENU_ROW + 8
        self.core.ask("add", "menu", "menu", 300, h)
        self.core.ask("region", "menu", "plate", "area", 0, 0, 300, h)
        for i in range(7):
            self.core.ask("region", "menu", "item:%d" % i, "button", 8, 8 + g.MENU_ROW * i, 284, g.MENU_ROW)
        self.core.ask("attach", "menu", bar, 150, g.MENU_AT, "below", 20)
        self.core.ask("show", "menu", bar)

    def write(self):
        """The cursor goes into a field for text, or leaves it."""
        self.writing = not self.writing
        self.core.ask("show" if self.writing else "hide", "keyboard")

    def react(self, events):
        for e in events:
            if e["type"] == "action" and e["action"] == "home":
                pass  # psl-spaced has done it
            if e["type"] != "click":
                continue
            what, region = e["object"], e["region"] or ""
            if what == "library" and region.startswith("app:"):
                self.todo.append(lambda r=region: self.window(r[4:], "library"))
            elif what == "dock" and region == "status":
                self.core.ask("show", "control", "dock")
            elif what == "dock" and region.startswith("app:"):
                self.core.ask("raise", region[4:])
            elif what == "control" and region == "close":
                self.core.ask("hide", "control")
            elif what.startswith("bar:") and region == "move":
                self.todo.append(lambda w=what: self.menu(w))
            elif what == "menu" and region == "item:3":
                self.core.ask("remove", "menu")
                self.core.ask("split", tour.PROBE)
            elif what == "pin":
                self.pin += e["key"]
            elif what.startswith("bar:") and region == "min":
                self.core.ask("min", what[4:], 1)
            elif what.startswith("bar:") and region == "close":
                self.todo.append(lambda w=what: (self.core.ask("remove", w[4:]), self.core.ask("remove", w)))

    def slow_things(self):
        """What takes real time happens while the recording stands still."""
        for f in self.todo:
            f()
        self.todo = []
        if self.pin == tour.PIN:
            self.mode("open")

    def mode(self, name):
        """As psl-shell does, the pad is there as long as it is locked."""
        self.pin = ""
        self.core.ask("mode", name)
        self.core.ask("show" if name == "shut" else "hide", "pin")

    def command(self, words):
        """What the plan says between two stops, as far as it means something here"""
        if words[:2] == ["psl-spacectl", "key"]:
            self.core.ask("key", *words[2:], self.now)
        elif words == list(tour.SET_PIN):
            self.locks = True
        elif words == ["psl-spacectl", "shell", "lock"] and self.locks:
            self.mode("shut")
        elif words[:2] == ["psl-spacectl", "shell"] and words[2].startswith("space "):
            self.core.ask(*words[2].split())
        elif words == list(tour.WRITING):
            self.write()


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    verbose = "-v" in sys.argv
    walk = tour.build()
    w = world.World({"objects": []}, {"start": {"pos": [tour.HEAD[0], tour.HEAD[2]], "height": tour.HEAD[1]}, "controllers": False, "tail": 0.2, "steps": walk.steps})
    core = Core(sys.argv[1])
    shell = FakeShell(core)
    stops = {s["frame"]: s for s in walk.stops}
    failed = 0
    for i in range(int(round(w.end * tour.RATE)) + 1):
        t, core.frame = i / tour.RATE, i + 1
        head, (yaw, dyaw) = w.head(t)
        gaze = w.gaze(t, head)
        words = ["frame", t, 1, *head["p"], *head["q"], int(gaze["valid"]), *head["p"], *g.qrot(tuple(head["q"]), tuple(gaze["dir"]))]
        for side in ("left", "right"):
            words += hand_words(w.hand(side, t, head, yaw, dyaw))
        shell.react(core.ask(*words)[1])
        if core.frame in stops:
            stop = stops[core.frame]
            shell.slow_things()
            why, dp, da = shell_checks.compare_nodes(stop["nodes"], core.nodes())
            failed += bool(why)
            print("%s  %-16s %s" % ("FAIL" if why else "PASS", stop["name"], "；".join(why) if why else "%d nodes, %.2f mm, %.3f°" % (len(stop["nodes"]), dp * 1000, da)))
            shell.now = t
            for c in stop["then"]:
                shell.command(c)
    got, want = shell_checks.presses(core.events), walk.presses
    first = next((k for k, (a, b) in enumerate(zip(got, want)) if not shell_checks.same_press(a, b)), None)
    ok = first is None and len(got) == len(want)
    failed += not ok
    print("%s  presses          %s" % ("PASS" if ok else "FAIL", "%d" % len(got) if ok else "%d of %d; first difference: %s / %s" % (
        len(got), len(want), got[first] if first is not None else "", want[first] if first is not None else "")))
    if verbose:
        for e in core.events:
            print({k: v for k, v in e.items() if k != "key" and v not in (0, None, "", "none")})
    print("RESULT tour %s" % ("FAIL" if failed else "PASS"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
