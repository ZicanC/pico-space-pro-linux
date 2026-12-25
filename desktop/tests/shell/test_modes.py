# SPDX-License-Identifier: BSL-1.0
"""What psl-spaced has to do by itself, whatever psl-shell does (desktop/docs/05-shell.md 3.12, 3.13, 4.6, 6.8, 6.9, 8.5, 8.9): the
spaces, the groups of windows, the lock, the points for the eyes, and all of that after it has been started again. Everything
is as in test_view.py, but a stand-in takes the place of psl-shell. About two minutes.

    python3 -B test_modes.py [-v] [name of a test]
"""
import math, os, re, shutil, signal, socket, subprocess, sys, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from geometry import add, dot, euler, norm, qrot, sub
from test_view import (FIELDS, H, HERE, LEFT, SIZE, SPACED, UP, W, Client, Session, ctl, decode, drawn, frames, nodes, seen,
                       until, where)

HEAD = (0.0, 1.6, 0.0)
PIVOT = (0.0, 1.58, 0.08)  # 3.2: a hand and what it moves turn around this point while the head looks straight ahead
MIDDLE = SIZE * UP  # there it looks
SHUT = ("pin", "power", "volume", "immersion", "toast", "tip", "cursor")  # what may be seen while it is locked (6.8)


def angle(a, b):
    return math.degrees(math.acos(max(-1.0, min(1.0, dot(a, b) / norm(a) / norm(b)))))


def status():
    return dict(re.findall(r"(\w+)=(\S+)", next(l for l in ctl("status").splitlines() if l.startswith("shell "))))


class Stand(Client):
    """Shows what a test needs, and remembers what it has been told since it has said something itself"""

    def __init__(self):
        self.heard = []
        super().__init__()

    def read(self, seconds):
        """One more message, if there is one within this time"""
        self.s.settimeout(max(seconds, 0.001))
        try:
            data = self.s.recv(16384)
        except socket.timeout:
            return False
        finally:
            self.s.settimeout(15)
        if not data:
            raise AssertionError("psl-spaced has closed the connection")
        verb, pairs = decode(data)
        self.heard.append((verb, dict(pairs)))
        return True

    def forget(self):
        while self.read(0):
            pass
        self.heard.clear()

    def say(self, verb, *pairs, fds=()):
        self.forget()
        super().say(verb, *pairs, fds=fds)

    def hear(self, verb, **want):
        """The next of these messages that says this. The others are kept for the next question"""
        end = time.monotonic() + 15
        while True:
            for i, (got, m) in enumerate(self.heard):
                if got == verb and all(m.get(k) == str(v) for k, v in want.items()):
                    del self.heard[i]
                    return m
            if not self.read(end - time.monotonic()):
                raise AssertionError("waited 15 s for %s %s, heard %s" % (verb, want or "", self.heard[-12:]))

    def quiet(self, verb, seconds=0.4):
        """All of these messages until so long from now"""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.read(end - time.monotonic())
        got = [m for v, m in self.heard if v == verb]
        self.heard = [(v, m) for v, m in self.heard if v != verb]
        return got

    def panel(self, name, kind, w, h, colour, regions=(), parent=None, scale=1, wait=True):
        """regions: (name, kind, x, y, w, h). wait: it is asked for only when its picture is there"""
        fd = os.memfd_create(name)
        os.write(fd, bytes(colour) * (w * h * scale ** 2))
        self.say("panel", ("id", name), ("kind", kind), ("w", w), ("h", h), ("scale", scale), fds=[fd])
        os.close(fd)
        self.say("regions", ("id", name), *(("r", "%s:%s:%g,%g,%g,%g" % r) for r in regions))
        self.say("commit", ("id", name), ("n", 1), ("x", 0), ("y", 0), ("w", w * scale), ("h", h * scale))
        if wait:
            self.hear("done", id=name)
        if parent:
            self.say("attach", ("id", name), ("parent", parent), ("x", 0), ("y", 0), ("align", "below"), ("lift", 0))
        self.say("show", ("id", name))

    def bar(self, win):
        self.panel("bar:" + win, "bar", 300, 104, (90, 90, 90, 255), [("move", "move", 102, 24, 96, 56)], win)


class Alone(Session):
    """psl-spaced without psl-shell"""

    shell = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.c = Stand()

    @classmethod
    def clear(cls):
        cls.c.s.close()
        super().clear()

    def again(self, how=signal.SIGKILL, wait=0.0, meanwhile=lambda: None):
        """psl-spaced ends, and is started again after so many seconds. Returns what it says to psl-shell"""
        drawn()
        p = self.rig.running.pop("spaced")
        p.send_signal(how)
        p.wait(10)
        self.c.s.close()
        meanwhile()
        time.sleep(wait)
        self.rig.start("spaced", SPACED)
        until(lambda: ctl("status").startswith("OK"), "psl-spaced")
        type(self).c = Stand()
        return self.c.hello

    def late(self, *commands):
        """All of these wait for psl-spaced when it goes on: it has stood still, as while the screen is off (6.8)"""
        spaced = self.rig.running["spaced"]
        spaced.send_signal(signal.SIGSTOP)
        try:
            for words in commands:
                s = socket.socket(socket.AF_UNIX)
                self.addCleanup(s.close)
                s.connect(self.rig.path("rt/psl-desktop/control.sock"))
                s.sendall((" ".join(map(str, words)) + "\n").encode())
        finally:
            spaced.send_signal(signal.SIGCONT)

    def open_again(self):
        """However this test ends: for the next one there is no PIN, and it is open"""
        ctl("worn", "on")
        self.c.say("set", ("lock_after", -1))
        self.c.say("mode", ("name", "open"))
        self.c.hear("mode", name="open")

    def picture(self):
        """The next one: the last one may have been drawn before what has just been said was read"""
        n = frames()
        until(lambda: frames() > n, "the next picture")
        return super().picture()

    def open(self, name, w=900, h=600, space=None, wait=True):
        self.c.say("expect", ("id", name), *([("space", space)] if space else []))
        p = self.rig.run("open", "psl-desktopctl", "open", name, "%dx%d" % (w, h), "--",
                         "foot --title %s -e python3 -B %s/probe.py %s" % (name, HERE, self.rig.path(name + ".jsonl")))
        if wait:
            self.assertEqual(p.wait(60), 0)
            until(lambda: name in nodes() and (nodes()[name]["w_m"] > 0.01 or status()["mode"] != "open"), name)  # 3.1: it has no place yet
        return p

    def program_ends(self, name):
        """The one in this window, and not that of another session on this machine"""
        subprocess.run(["pkill", "-f", "foot --title %s .*%s" % (name, self.rig.path(name + ".jsonl"))])

    def there(self, *names):
        """All of these windows can be seen, and no other one"""
        until(lambda: sorted(n["id"] for n in nodes().values() if n["kind"] == "window" and n["visible"]) == sorted(names), " ".join(names) or "no window")

    def places(self, *names):
        all = nodes()
        return {n: all[n]["p"] + all[n]["q"] + [all[n]["w_m"], all[n]["h_m"]] for n in names or all if all[n]["kind"] == "window"}

    def assertSame(self, a, b, delta=0.002):
        self.assertEqual(sorted(a), sorted(b))
        for n in a:
            self.assertNear(a[n], b[n], delta, n)

    def assertWall(self, centre, *names):
        """3.13: these windows, from the left or from the top, stand at the same distance around the centre, 5 degrees apart"""
        all = [nodes()[n] for n in names]
        stacked = all[0]["stacked"]
        away = [sub(n["p"], centre) for n in all]
        half = [math.degrees(math.atan((n["h_m"] if stacked else n["w_m"]) / 2 / norm(v))) for n, v in zip(all, away)]
        off = [angle(qrot(n["q"], (0, 0, -1)), v) for n, v in zip(all, away)]
        self.assertLess(off[0], 12)  # 2.3: a window that is a little higher or lower stands upright
        for i, v in enumerate(away):
            self.assertAlmostEqual(norm(v), norm(away[0]), 3)
            self.assertAlmostEqual(off[i], off[0], 1)
        axis = qrot(all[0]["q"], (1, 0, 0) if stacked else (0, 1, 0))  # they are turned around this one
        flat = [sub(v, tuple(dot(v, axis) * a for a in axis)) for v in away]
        for i in range(1, len(all)):
            self.assertAlmostEqual(angle(flat[i - 1], flat[i]), half[i - 1] + half[i] + 5, 1)
            side = qrot(all[i - 1]["q"], (0, -1, 0) if stacked else (1, 0, 0))
            self.assertGreater(dot(sub(away[i], away[i - 1]), side), 0, "%s is on the wrong side of %s" % (names[i], names[i - 1]))


class Begin(Alone):
    def test_10_on_a_table(self):
        """6.4: a session that begins with the lock. Until it is opened the headset may lie on a table, and the dock is not
        arranged for that"""
        c = self.c
        ctl("view", "look", 30, -80)
        drawn()
        c.say("mode", ("name", "shut"))
        c.hear("mode")
        c.say("space", ("id", 1))
        c.panel("dock", "dock", 420, 148, (40, 40, 40, 255))
        ctl("view", "look", 0, 0)
        drawn()
        self.assertFalse(seen("dock"))
        c.say("mode", ("name", "open"))
        until(lambda: seen("dock"), "the dock")
        self.assertAlmostEqual(nodes()["dock"]["p"][0], 0, 3)


class Rules(Alone):
    def test_10_nobody_has_said_anything(self):
        self.assertEqual({k: self.c.hello.get(k) for k in ("mode", "space", "room", "worn", "away")},
                         {"mode": "none", "space": "0", "room": "0", "worn": "none", "away": None})
        self.assertEqual(self.c.hear("eyes"), {"seen": "1"})
        s = status()
        self.assertEqual([s[k] for k in ("mode", "space", "worn", "measuring")], ["none", "0", "none", "0"])
        self.open("one")
        self.assertEqual(self.c.hear("window", id="one", visible=1)["space"], "0")
        before = self.places("one")
        self.c.say("mode", ("name", "open"))
        self.assertEqual(self.c.hear("mode")["name"], "open")
        self.c.say("space", ("id", 3))
        got = self.c.hear("window", id="one", space=3)
        self.assertEqual((got["visible"], got["focus"]), ("1", "1"))
        self.assertSame(before, self.places("one"), 1e-6)
        self.assertEqual(status()["space"], "3")
        self.c.say("mode", ("name", "asleep"))
        self.assertIn("asleep", self.c.hear("error")["text"])
        self.c.say("space", ("id", 100))
        self.assertIn("99", self.c.hear("error")["text"])

    def test_20_another_space(self):
        """3.12: the windows of the other spaces are not there, and are as they were when the user comes back, unless one has come up there"""
        before = self.places("one")
        self.c.panel("dock", "dock", 420, 148, (40, 40, 40, 255))
        self.c.panel("control", "control", 740, 592, (40, 60, 40, 255))
        until(lambda: seen("control"), "the control centre")
        self.c.say("space", ("id", 1))
        self.assertEqual(self.c.hear("shown", id="control", on=0)["why"], "space")
        got = self.c.hear("window", id="one", visible=0)
        self.assertEqual((got["focus"], got["space"], got["min"]), ("0", "3", "0"))
        self.there()
        self.assertTrue(seen("dock"))
        # What was opened for a space comes up there, whenever that is, and does not take the focus
        self.open("two", space=3)
        got = self.c.hear("window", id="two")
        self.assertEqual((got["space"], got["visible"], got["focus"]), ("3", "0", "0"))
        self.open("three")
        self.assertEqual(self.c.hear("window", id="three", visible=1)["space"], "1")
        self.c.say("win", ("id", "one"), ("do", "raise"))  # seen only when the user goes there
        time.sleep(0.3)
        self.there("three")
        self.c.say("space", ("id", 3))
        self.there("one", "two")
        self.assertEqual(self.c.hear("window", id="one", visible=1)["focus"], "1")
        # The one that was called last is in front of the one that has come up meanwhile, which would hide it (3.1)
        got = self.places("one", "two")
        self.assertNear(got["two"], before["one"], 1e-6, "two")
        self.assertNear(got["one"][:7], [0, HEAD[1], -1.685] + before["one"][3:7], 1e-6, "one")
        self.c.say("space", ("id", 1))
        self.there("three")
        self.c.say("space", ("id", 3))
        self.there("one", "two")
        self.assertSame(got, self.places("one", "two"), 1e-6)

    def test_21_to_another_space(self):
        """... at the same place in front of the user, and minimised or not as before"""
        before = self.places("two")
        self.c.say("win", ("id", "two"), ("do", "space"), ("space", 1))
        self.there("one")
        self.assertEqual(self.c.hear("window", id="two", visible=0)["space"], "1")
        self.c.say("space", ("id", 1))
        self.there("two", "three")
        self.assertSame(before, self.places("two"), 0.01)

    def test_22_the_user_has_walked(self):
        """3.12: then the windows of the other space are brought along"""
        self.c.say("space", ("id", 3))
        self.there("one")
        before = nodes()["one"]
        ctl("view", "look", 90, 0)
        time.sleep(0.4)
        self.c.say("space", ("id", 1))
        self.there("two", "three")
        for name in ("two", "three"):
            p = nodes()[name]["p"]
            self.assertLess(angle((p[0], 0, p[2]), (-1, 0, 0)), 50, name + " is in front of the user")
        self.c.say("space", ("id", 3))
        self.there("one")
        after = nodes()["one"]
        self.assertAlmostEqual(angle((before["p"][0], 0, before["p"][2]), (after["p"][0], 0, after["p"][2])), 90, 0)
        self.assertFalse([e for e in self.events() if e["type"] == "recenter"])
        ctl("recenter")  # and back to where the other tests are
        ctl("view", "look", 0, 0)
        time.sleep(0.4)
        ctl("recenter")
        time.sleep(0.3)

    def test_30_a_group(self):
        """3.13"""
        c = self.c
        for name in ("two", "three"):
            c.say("win", ("id", name), ("do", "space"), ("space", 3))
        self.there("one", "two", "three")
        for name in ("one", "two", "three"):
            c.bar(name)
        until(lambda: all(seen("bar:" + n) for n in ("one", "two", "three")), "the bars")
        c.say("win", ("id", "two"), ("do", "join"), ("with", "one"))
        got = c.hear("window", id="two", host="one")
        self.assertEqual((got["seat"], got["stacked"]), ("1", "0"))
        self.assertEqual(c.hear("window", id="one", host="one")["seat"], "0")
        self.assertEqual(c.hear("shown", id="bar:two", on=0)["why"], "group")
        self.assertWall(HEAD, "one", "two")
        c.say("win", ("id", "one"), ("do", "stack"))  # the main window is the lower one, and psl-shell draws the icons in that order
        self.assertEqual(c.hear("window", id="two", stacked=1)["seat"], "-1")
        self.assertEqual((nodes()["two"]["seat"], nodes()["one"]["seat"]), (-1, 0))
        self.assertWall(HEAD, "two", "one")
        c.say("win", ("id", "one"), ("do", "row"))
        self.assertEqual(c.hear("window", id="two", stacked=0)["seat"], "1")
        self.assertWall(HEAD, "one", "two")
        c.say("win", ("id", "three"), ("do", "join"), ("with", "two"))
        self.assertEqual(c.hear("window", id="three", host="one")["seat"], "-1")
        self.assertWall(HEAD, "three", "one", "two")
        self.assertEqual([n for n in ("one", "two", "three") if seen("bar:" + n)], ["one"])
        c.say("win", ("id", "one"), ("do", "stack"))
        c.hear("window", id="three", stacked=1)
        self.assertWall(HEAD, "three", "one", "two")
        c.say("win", ("id", "two"), ("do", "row"))
        c.hear("window", id="three", stacked=0)
        self.assertWall(HEAD, "three", "one", "two")

    def test_31_as_one_window(self):
        c = self.c
        c.say("win", ("id", "three"), ("do", "min"))
        self.there()
        c.say("win", ("id", "two"), ("do", "raise"))
        self.there("one", "two", "three")
        self.assertWall(HEAD, "three", "one", "two")
        x, y, _, _ = where("bar:one", "move")
        self.drag(x, y, x - 200, y - 60, rest=0.3)
        self.assertEqual(c.hear("moved")["id"], "one")
        self.assertWall(PIVOT, "three", "one", "two")
        c.say("win", ("id", "one"), ("do", "space"), ("space", 1))
        self.there()
        ctl("view", "look", 10, 0)  # test_32 asks for it: where they looked when they left
        time.sleep(0.4)
        c.say("space", ("id", 1))
        self.there("one", "two", "three")
        # 3.12: they have been brought to where the user looks now, and the point they face with them
        self.assertWall(add(HEAD, qrot(euler(10, 0), sub(PIVOT, HEAD))), "three", "one", "two")
        c.say("win", ("id", "one"), ("do", "space"), ("space", 3))
        c.say("space", ("id", 3))
        self.there("one", "two", "three")
        ctl("view", "look", 0, 0)
        time.sleep(0.4)

    def test_32_psl_spaced_starts_again(self):
        """8.9: the spaces, the groups and the places"""
        path = self.rig.path("rt/psl-desktop/shell-state")
        self.open("four", 700, 500, space=1)
        for what in "lock", "min":
            self.c.say("win", ("id", "four"), ("do", what))
        ctl("view", "look", 20, 0)
        time.sleep(0.4)
        self.c.say("set", ("environment", "night"))  # its front is where they look now (6.6)
        self.c.say("immersion", ("value", 0.4))

        def kept():
            """What the file says: also where the user stood in each space and when they left it, and the front there"""
            with open(path) as f:
                return [line.split() for line in f]

        def told():
            return {n["id"]: [n.get(k) for k in ("space", "host", "seat", "stacked", "min", "locked", "focus", "w", "h")]
                    for n in nodes().values() if n["kind"] == "window"}
        until(lambda: ["around", "night", "0.4"] in kept() and any(l[1] == "four" and l[-3:] == ["1"] * 3 for l in kept()), "the file")
        ctl("view", "look", 0, 0)
        time.sleep(0.4)
        before, there, file = self.places(), told(), kept()
        stands = [line for line in file if line[0] == "stand"]
        self.assertEqual([len(line) for line in stands], [11, 11])
        self.assertIn(20, [round(abs(float(line[6]))) for line in stands])
        self.assertEqual([round(abs(float(line[10]))) for line in stands], [10, 10])
        for how in signal.SIGTERM, signal.SIGKILL:
            written = os.stat(path).st_ino
            hello = self.again(how)
            self.assertEqual((hello["mode"], hello["space"]), ("open", "3"))
            self.there("one", "two", "three")
            until(lambda: "four" in nodes(), "the window of the other space")
            self.assertEqual(there, told())
            self.assertSame(before, self.places())
            until(lambda: os.stat(path).st_ino != written, "the file")  # all that was in it is known again
            for a, b in zip(file, kept(), strict=True):
                self.assertEqual(len(a), len(b), "%s instead of %s" % (b, a))
                same = [x == y or abs(float(x) - float(y)) <= 0.002 for x, y in zip(a, b)]
                self.assertTrue(all(same), "%s instead of %s" % (b, a))
        # One above the other they come back like that
        self.c.say("win", ("id", "one"), ("do", "stack"))
        until(lambda: ["group", "three", "one", "-1", "1"] in [line[:5] for line in kept()], "the file")
        before, there = self.places(), told()
        self.again()
        self.there("one", "two", "three")
        self.assertEqual(there, told())
        self.assertSame(before, self.places())
        self.c.say("win", ("id", "one"), ("do", "row"))
        self.c.hear("window", id="two", stacked=0)
        self.c.say("set", ("environment", "none"))
        self.c.say("immersion", ("value", 0))

    def test_33_apart_again(self):
        c = self.c
        before = self.places("one", "two", "three")
        c.say("win", ("id", "one"), ("do", "split"))
        until(lambda: not any("host" in n for n in nodes().values()), "no group")
        self.assertSame(before, self.places("one", "two", "three"), 1e-6)
        c.say("win", ("id", "one"), ("do", "lock"))
        c.hear("window", id="one", locked=1)
        c.say("win", ("id", "two"), ("do", "join"), ("with", "one"))  # one that is fixed cannot
        time.sleep(0.3)
        self.assertFalse([n for n in nodes().values() if "host" in n])
        c.say("win", ("id", "one"), ("do", "unlock"))
        c.hear("window", id="one", locked=0)

    def test_34_pulled_together(self):
        """A window that is held where the bar of another one is for 0.75 s: letting go puts them together"""
        c = self.c
        c.say("win", ("id", "three"), ("do", "min"))
        for name in ("one", "two"):
            c.bar(name)
        until(lambda: seen("bar:one") and seen("bar:two"), "the bars")
        x1, y1, _, _ = where("bar:one", "move")
        x2, y2, _, _ = where("bar:two", "move")
        self.assertGreater(abs(x1 - x2), 250, "the two are not side by side")

        def pull(seconds):
            """so long, and then to somewhere else"""
            self.go(x2, y2)
            time.sleep(0.3)
            self.mouse.button(LEFT, True)
            for i in range(1, 21):
                self.go(x2 + (x1 + 30 - x2) * i / 20, y2 + (y1 - y2) * i / 20)
                time.sleep(0.02)
            time.sleep(seconds)

        def kept():
            """Where the file says it is (8.9)"""
            with open(self.rig.path("rt/psl-desktop/shell-state")) as f:
                return next([float(v) for v in line.split()[3:6]] for line in f if line.startswith("window two "))
        before = kept()
        pull(0.3)
        self.assertGreater(norm(sub(nodes()["two"]["p"], before)), 0.1)
        self.assertEqual(kept(), before)  # that is written when the hand has let go
        self.go(x2, y2)
        time.sleep(0.2)
        self.mouse.button(LEFT, False)
        c.hear("moved", id="two")
        until(lambda: norm(sub(nodes()["two"]["p"], kept())) < 0.002, "the file")
        self.assertFalse([n for n in nodes().values() if "host" in n])
        x2, y2, _, _ = where("bar:two", "move")
        pull(0.2)
        got = c.hear("join")
        self.assertEqual((got["id"], got["with"], got["on"]), ("two", "one", "1"))
        self.mouse.button(LEFT, False)
        self.assertEqual(c.hear("window", id="two", host="one")["stacked"], "0")
        c.hear("moved", id="two")
        self.assertWall(HEAD, *(("two", "one") if x2 < x1 else ("one", "two")))
        c.say("win", ("id", "one"), ("do", "split"))
        c.say("win", ("id", "three"), ("do", "raise"))
        self.there("one", "two", "three")

    def test_35_without_the_main_window(self):
        """8.9: its application has ended while psl-spaced was not there. The others leave no hole where it was (3.13)"""
        self.c.forget()
        self.open("six", 700, 500)
        output = self.c.hear("window", id="six")["output"]

        def ends():
            """as psl-desktopctl does it"""
            self.program_ends("six")
            subprocess.run(["swaymsg", "output %s unplug" % output], stdout=subprocess.DEVNULL)
        for name in "one", "two":
            self.c.say("win", ("id", name), ("do", "join"), ("with", "six"))
            self.c.hear("window", id=name, host="six")
        first, last = sorted(("one", "two"), key=lambda n: nodes()[n]["seat"])
        self.assertWall(HEAD, first, "six", last)
        before = self.places(first)
        self.again(meanwhile=ends)
        until(lambda: nodes().get(last, {}).get("host") == first, "the group")
        self.there("one", "two", "three")
        self.assertSame(before, self.places(first))
        self.assertWall(HEAD, first, last)
        self.c.say("win", ("id", first), ("do", "split"))
        until(lambda: not any("host" in n for n in nodes().values()), "no group")
        self.c.say("win", ("id", "three"), ("do", "raise"))

    def test_40_locked(self):
        """6.8: from the next picture on there is nothing of the windows and of the panels, also after a new start"""
        c = self.c
        c.panel("dock", "dock", 420, 148, (40, 40, 40, 255))
        before = self.places("one", "two", "three")  # 3.4: they step back behind the tasks
        c.panel("tasks", "tasks", 560, 733, (40, 60, 40, 255))
        until(lambda: seen("tasks"), "the tasks")
        c.say("mode", ("name", "shut"))
        self.assertEqual(c.hear("mode")["name"], "shut")
        for name in ("dock", "tasks"):
            self.assertEqual(c.hear("shown", id=name, on=0)["why"], "mode")
        c.panel("pin", "pin", 420, 508, (30, 30, 90, 255), [("key:%d" % k, "button", 32 + 124 * (k % 3), 172 + 80 * (k // 3), 108, 64) for k in range(9)])
        until(lambda: seen("pin"), "the number pad")
        x, y, _, _ = where("pin", "key:4")
        # In the picture, too: it is made a little later when the machine has much to do
        until(lambda: max(abs(a - b) for a, b in zip(self.colour(self.picture(), x, y), (90, 30, 30))) <= 12, "a picture of it")

        def only_the_pad():
            for n in nodes().values():
                self.assertFalse(n["visible"] and n["kind"] not in SHUT, n["id"])
            drawn()
            picture = self.picture()
            for x in range(20, W, 40):
                for y in range(20, H, 40):
                    colour = self.colour(picture, x, y, r=0)
                    for f in FIELDS:
                        if max(abs(a - b) for a, b in zip(colour, f)) <= 12:
                            with open(self.rig.path("failed.ppm"), "wb") as out:
                                out.write(b"P6\n%d %d\n255\n" % (W, H) + picture)
                            self.fail("something of a window at %d, %d" % (x, y))
        only_the_pad()
        self.assertEqual(status()["mode"], "shut")
        with open(self.rig.path("rt/psl-desktop/shell-mode")) as f:
            self.assertIn("\nmode shut\n", f.read())
        n = len(self.events())
        ctl("view", "tap", "pin", "key:4")
        got = c.hear("click")
        self.assertEqual((got["id"], got["region"]), ("pin", "key:4"))
        ctl("home")
        ctl("recenter")
        self.open("five", 700, 500)
        self.assertEqual(c.quiet("window", 0.3), [])  # 8.3: it is told when it has a place
        only_the_pad()
        clicks = [e for e in self.events(n) if e.get("region")]
        self.assertTrue(clicks)
        self.assertEqual({e["region"] for e in clicks}, {"key"}, "a digit is in the events file")
        self.assertFalse([e for e in clicks if "x" in e or "y" in e])
        for how in signal.SIGKILL, signal.SIGTERM:
            hello = self.again(how)
            self.assertEqual((hello["mode"], hello["space"]), ("shut", "3"))
            until(lambda: "four" in nodes() and "five" in nodes(), "the windows")
            only_the_pad()
        self.c.say("mode", ("name", "open"))
        self.c.hear("window", id="five", visible=1)
        self.there("one", "two", "three", "five")
        self.assertSame(before, self.places("one", "two", "three"))
        self.assertTrue(until(lambda: next((n for n in nodes().values() if n.get("focus")), None), "a window with the focus"))
        self.program_ends("five")
        self.c.say("win", ("id", "five"), ("do", "min"))

    def test_41_taken_off(self):
        """6.9: psl-spaced locks by itself"""
        c = self.c
        c.say("set", ("lock_after", 1))
        ctl("worn", "on")
        self.assertEqual(c.hear("worn")["on"], "1")
        ctl("worn", "off")
        self.assertEqual(c.hear("worn")["on"], "0")
        begin = time.monotonic()
        self.assertEqual(c.hear("mode")["name"], "shut")
        self.assertTrue(0.8 < time.monotonic() - begin < 1.6, "after %.2f s" % (time.monotonic() - begin))
        c.say("mode", ("name", "open"))  # once is enough: it has been unlocked since
        c.hear("mode")
        time.sleep(1.3)
        self.assertEqual(status()["mode"], "open")
        ctl("worn", "on")
        c.hear("worn")
        ctl("worn", "off")  # on again in time
        time.sleep(0.4)
        ctl("worn", "on")
        time.sleep(1.2)
        self.assertEqual(status()["mode"], "open")
        c.say("set", ("lock_after", 20))
        time.sleep(0.1)
        ctl("worn", "off", 60)  # that long ago
        self.assertEqual(c.hear("mode")["name"], "shut")
        c.say("mode", ("name", "open"))
        ctl("worn", "on")
        time.sleep(0.2)
        c.say("set", ("lock_after", -1))  # there is no PIN
        time.sleep(0.1)
        ctl("worn", "off", 60)
        time.sleep(0.3)
        self.assertEqual(status()["mode"], "open")
        c.say("set", ("lock_after", 2))  # and now there is
        c.quiet("worn", 0.1)
        ctl("worn", "on")
        time.sleep(0.1)
        ctl("worn", "off")
        hello = self.again(wait=2.2)  # nobody was there when the time was over
        self.assertEqual((hello["mode"], hello["worn"]), ("shut", "0"))
        self.assertGreaterEqual(int(hello["away"]), 2)
        self.there()
        ctl("worn", "on")
        self.c.hear("worn")
        self.assertEqual(status()["mode"], "shut")
        self.c.say("mode", ("name", "open"))
        self.c.hear("mode")
        self.there("one", "two", "three")

    def test_42_on_again_before_anybody_has_looked(self):
        """6.9: the screen was off as well, and psl-spaced reads both messages when it comes on"""
        c = self.c
        self.addCleanup(self.open_again)
        c.say("set", ("lock_after", 5))
        ctl("worn", "on")
        c.forget()
        now = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        self.late(("worn", "off", now - 8 * 10**9), ("worn", "on", now - 4 * 10**9))
        self.assertEqual([c.hear("worn")["on"] for _ in range(2)], ["0", "1"])
        self.assertFalse(c.quiet("mode"))
        self.assertEqual(status()["mode"], "open")
        self.late(("worn", "off", now - 8 * 10**9), ("worn", "on", now - 2 * 10**9))
        self.assertEqual(c.hear("mode")["name"], "shut")

    def test_43_there_are_no_pictures(self):
        """6.9: the runtime is gone, or has stopped the session. It is locked all the same, and in time"""
        folder, here = self.rig.path("no-runtime"), self.rig.path("rt")
        self.addCleanup(self.open_again)

        def kept(where):
            with open(where + "/psl-desktop/shell-mode") as f:
                return f.read()
        self.c.say("set", ("lock_after", 1))
        until(lambda: re.search(r"\nmode open\n(.*\n)*lock_after 1\n", kept(here)), "the setting")
        os.makedirs(folder + "/psl-desktop", 0o700)
        shutil.copy(here + "/psl-desktop/shell-mode", folder + "/psl-desktop/")
        view = "PSL_SPACED_VIEW", "PSL_SPACED_VIEW_MOUSE", "PSL_SPACED_EVENTS"
        env = {k: v for k, v in os.environ.items() if k not in view}
        env.update(XDG_RUNTIME_DIR=folder, WAYLAND_DISPLAY=os.path.join(here, os.environ["WAYLAND_DISPLAY"]))

        def ask(*argv):
            return ctl("--socket", folder + "/psl-desktop/control.sock", *argv)
        with open(self.rig.path("no-runtime.log"), "w") as log:
            p = subprocess.Popen([SPACED], env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            until(lambda: " mode=open " in ask("status"), "the second psl-spaced")
            self.assertEqual(ask("worn", "off"), "OK\n")
            until(lambda: " mode=shut " in ask("status"), "the lock", 5)
            self.assertIn("\nmode shut\n", kept(folder))
        finally:
            p.terminate()
            self.assertEqual(p.wait(10), 0)

    def test_44_said_before_it_knew(self):
        """8.2: psl-spaced has locked by itself, and psl-shell finds out later. What it says until then opens nothing"""
        c = self.c
        self.addCleanup(self.open_again)

        def ask(name, was):
            c.say("mode", ("name", name), ("from", was))
            got = c.hear("mode")["name"]
            self.assertEqual(status()["mode"], got)
            return got
        c.say("mode", ("name", "shut"))
        c.hear("mode")
        for name, was in (("open", "setup"), ("setup", "open"), ("open", "open"), ("shut", "open")):
            self.assertEqual(ask(name, was), "shut")
        self.assertEqual(ask("setup", "shut"), "setup")
        self.assertEqual(ask("open", "setup"), "open")

    def test_45_a_message_from_before_the_lock(self):
        """6.9: the name of a file may stand in it, and psl-shell did not know yet. Only what says so is there for anybody"""
        c = self.c
        self.addCleanup(self.open_again)
        self.addCleanup(c.say, "drop", ("id", "toast"))
        c.say("mode", ("name", "shut"))
        for always in 0, 1, 0:
            c.panel("toast", "toast", 300, 60, (40, 40, 90, 255))  # which shows it
            if always:
                c.say("show", ("id", "toast"), ("always", 1))
            c.say("mode", ("name", "shut"))
            c.hear("mode")  # everything up to here has been read
            self.assertEqual(bool(seen("toast")), bool(always))
        c.say("mode", ("name", "open"))
        c.hear("mode")
        self.assertTrue(seen("toast"))

    def test_46_off_again_before_it_opens(self):
        """6.9: the right PIN takes a moment to compare. Whoever takes the headset off meanwhile leaves it locked"""
        c = self.c
        self.addCleanup(self.open_again)
        c.say("set", ("lock_after", 0))
        ctl("worn", "on")
        c.say("mode", ("name", "shut"))
        c.hear("mode")
        ctl("worn", "off")
        c.say("mode", ("name", "open"), ("from", "shut"))
        self.assertEqual(c.hear("mode")["name"], "open")
        self.assertEqual(c.hear("mode")["name"], "shut")
        c.say("mode", ("name", "open"), ("from", "shut"))  # once is enough: also when nobody ever says that it is worn
        self.assertEqual(c.hear("mode")["name"], "open")
        self.assertFalse(c.quiet("mode"))

    def test_47_there_is_no_room_to_write_it_down(self):
        """6.8, 6.9: it is locked all the same, and what is left of the time before does not open it for the next psl-spaced"""
        kept = self.rig.path("rt/psl-desktop/shell-mode")
        self.addCleanup(self.open_again)
        os.mkdir(kept + ".tmp")
        try:
            for name in "shut", "open", "shut":
                self.c.say("mode", ("name", name))
                self.assertEqual(self.c.hear("mode")["name"], name)
            self.there()
            self.assertEqual(self.again()["mode"], "shut")  # written over the old one
            for gone in (True,) if os.getuid() == 0 else (True, False):  # root writes to everything
                self.c.say("mode", ("name", "open"))
                self.c.hear("mode")
                if gone:
                    os.unlink(kept)
                else:
                    os.rmdir(kept + ".tmp")
                    until(lambda: os.path.exists(kept), "the file, now that there is room", 5)
                    os.mkdir(kept + ".tmp")
                    os.chmod(kept, 0o400)
                self.c.say("mode", ("name", "shut"))
                self.c.hear("mode")
                self.assertEqual(self.again()["mode"], "none", gone)  # as at the beginning: whoever has a PIN is asked for it (10.1)
            self.c.say("mode", ("name", "open"))
            self.c.hear("mode")
        finally:
            os.rmdir(kept + ".tmp")
        until(lambda: os.path.exists(kept), "the file, now that there is room", 5)
        self.assertEqual(self.again()["mode"], "open")

    def test_50_the_eyes(self):
        """4.6: five points, and what comes of them puts it right"""
        c = self.c
        c.say("mode", ("name", "setup"))
        c.hear("mode")
        c.say("set", ("pointing", "head"))
        spots = [(380, 280), (95, 92), (665, 92), (665, 468), (95, 468)]
        c.panel("setup", "setup", 760, 560, (32, 31, 20, 255), [("dot%d" % i, "area", x - 48, y - 48, 96, 96) for i, (x, y) in enumerate(spots)])
        until(lambda: seen("setup"), "the page")
        wrong = (3, 0.05, -0.02, -2, 0.01, 0.06)
        ctl("view", "eyes", *wrong)
        for i, (x, y) in enumerate(spots):
            c.say("eyes", ("do", "look"), ("n", i), ("id", "setup"), ("x", x), ("y", y))
            until(lambda: status()["measuring"] == "1", "the measuring")
            ctl("view", "tap", "setup", "dot%d" % i)
            self.assertEqual(c.hear("eyes"), {"ok": "1", "n": str(i)})
        c.say("eyes", ("do", "fit"))
        got = c.hear("eyes")
        self.assertEqual(got["fit"], "1")
        self.assertLess(float(got["worst"]), 0.5)
        self.assertEqual(status()["measuring"], "0")
        self.assertFalse(c.quiet("click"), "looking at a point is no click")
        ctl("view", "look", 0, 0)
        drawn()
        c.say("set", ("pointing", "eyes"))
        c.panel("setup", "setup", 760, 560, (32, 31, 20, 255), [("b", "button", 350, 252, 60, 56)])

        def tap():
            """The mouse is on the button: does the rule think so?"""
            x, y, _, _ = where("setup", "b")
            self.go(20, 20)
            time.sleep(0.3)
            self.go(x, y)
            time.sleep(0.4)
            return self.last("hover").get("region")
        self.assertIsNone(tap(), "3.6 degrees beside it")
        c.say("set", ("eyes", got["p"]))
        self.assertEqual(tap(), "b")
        for value in "16,0,0,0,0,0", "0,0.36,0,0,0,0", "1,2,3", "nan,0,0,0,0,0":  # no calibration says that: it stays as it is
            c.say("set", ("eyes", value))
        self.assertEqual(tap(), "b")
        c.say("set", ("eyes", ""))
        self.assertIsNone(tap())
        ctl("view", "eyes")
        self.assertEqual(tap(), "b")

    def test_51_the_mouse_turns_the_head(self):
        """8.7: when the head points, a click at something turns the head there first"""
        c = self.c
        c.say("set", ("pointing", "head"))
        c.panel("setup", "setup", 640, 420, (32, 31, 20, 255), [("b", "button", 20, 20, 100, 60), ("text", "scroll", 200, 200, 400, 200)])
        for hold in 0, 0.3:
            ctl("view", "look", 0, 0)
            until(lambda: abs(where("setup", "b")[0] - W / 2) > 100, "the head to look ahead")
            x, y, _, _ = where("setup", "b")
            c.forget()
            self.go(x, y)
            self.mouse.button(LEFT, True)
            time.sleep(hold)
            self.go(x + 1, y)  # a hand trembles
            self.mouse.button(LEFT, False)
            got = c.hear("click")
            self.assertEqual((got["id"], got["region"], got["by"]), ("setup", "b", "head"))
            at = where("setup", "b")
            self.assertLess(math.hypot(at[0] - W / 2, at[1] - MIDDLE), 3)
            self.assertFalse(c.quiet("click", 0.2))
        x, y, _, _ = where("setup", "text")
        self.go(x, y)
        self.mouse.wheel(1)
        got = c.hear("drag", phase="begin")
        self.assertEqual((got["id"], got["region"]), ("setup", "text"))
        ctl("view", "look", 0, 0)
        c.say("set", ("pointing", "eyes"))

    def test_52_the_eyes_are_lost(self):
        c = self.c
        c.say("set", ("pointing", "eyes"))
        ctl("view", "eyes", "off")
        begin = time.monotonic()
        self.assertEqual(c.hear("eyes"), {"lost": "1"})
        self.assertTrue(2.5 < time.monotonic() - begin < 4.5, "after %.2f s" % (time.monotonic() - begin))
        c.s.close()
        type(self).c = c = Stand()
        self.assertEqual({**c.hear("eyes"), **c.hear("eyes")}, {"lost": "1", "seen": "1"}, "8.3: the next one is told as well")
        spots = [(380, 280)]
        c.panel("setup", "setup", 760, 560, (32, 31, 20, 255), [("dot0", "area", 332, 232, 96, 96)])
        time.sleep(0.2)
        c.say("eyes", ("do", "look"), ("n", 0), ("id", "setup"), ("x", 380), ("y", 280))
        until(lambda: status()["measuring"] == "1", "the measuring")
        ctl("view", "tap", "setup", "dot0")
        self.assertEqual(c.hear("eyes"), {"ok": "0", "n": "0", "why": "lost"})
        ctl("view", "eyes")
        self.assertEqual(c.hear("eyes"), {"lost": "0"})
        c.say("mode", ("name", "open"))  # nobody measures there
        until(lambda: status()["measuring"] == "0", "the end of it")
        self.there("one", "two", "three")
        ctl("view", "look", 0, 0)

    def test_53_five_turns_of_the_crown(self):
        """6.8: the first use can do without eyes and hands"""
        c = self.c
        c.say("mode", ("name", "setup"))
        c.quiet("action", 0.2)
        ctl("crown", 0.05)
        ctl("crown", 0.05)
        ctl("crown", -0.05)
        ctl("key", "crown", "down")
        ctl("key", "crown", "up")
        self.assertEqual([a["name"] for a in c.quiet("action", 0.6)], ["next", "next", "previous", "choose"])
        ctl("home")
        self.assertFalse([a for a in c.quiet("action", 0.6) if a["name"] == "home"])
        c.say("mode", ("name", "open"))
        self.there("one", "two", "three")

    def test_60_psl_shell_goes_while_it_is_locked(self):
        """There is nobody any more who could open it, and it stays closed. The first use stays as well (1)"""
        for mode in "shut", "setup":
            c = self.c
            c.say("mode", ("name", mode))
            c.hear("mode")
            c.s.close()
            time.sleep(0.5)
            self.there()
            self.assertEqual(status()["mode"], mode)
            type(self).c = Stand()
            self.assertEqual(self.c.hello["mode"], mode)
            self.c.say("mode", ("name", "open"))
            self.there("one", "two", "three")

    def test_61_a_program_that_says_nothing(self):
        """It has connected to the control socket and says nothing, or not all of it. The picture does not wait for it (8.5)"""
        def caller(said):
            s = socket.socket(socket.AF_UNIX)
            self.addCleanup(s.close)
            s.settimeout(10)
            s.connect(self.rig.path("rt/psl-desktop/control.sock"))
            s.sendall(said)
            return s

        c = self.c
        c.forget()
        begin = time.monotonic()
        nothing, half = caller(b""), caller(b"shell fir")
        drawn()
        self.assertLess(time.monotonic() - begin, 3)
        half.sendall(b"st\n")
        self.assertEqual(c.hear("cmd")["text"], "first")
        self.assertTrue(nothing.recv(100).startswith(b"ERR"))  # nobody has to wait for ever

        # what comes first counts first, also from a program that is slow to say it: a key goes down before it goes up
        for _ in range(10):
            begin = time.monotonic()
            first, second = caller(b""), caller(b"shell second\n")
            early = c.quiet("cmd", 0.05)
            first.sendall(b"shell first\n")
            in_time = time.monotonic() - begin < 0.25
            got = [m["text"] for m in early + [c.hear("cmd") for _ in range(2 - len(early))]]
            if in_time:  # else this machine was too slow to say it while the second one still waits
                break
        self.assertEqual((in_time, got), (True, ["first", "second"]))


class Kept(Alone):
    """What is rare: files that cannot be written or are of another session, windows that do not come back or come late,
    messages that are heard late or say what cannot be; and the pictures of the view"""

    def kept(self, name, text=None):
        """What is in one of the two files; or puts this into it"""
        with open(self.rig.path("rt/psl-desktop/" + name), "r" if text is None else "w", errors="surrogateescape") as f:
            return f.read() if text is None else f.write(text)

    def files(self, target):
        """How many files of psl-spaced are this one"""
        folder, count = "/proc/%d/fd/" % self.rig.running["spaced"].pid, 0
        for name in os.listdir(folder):
            try:
                count += os.readlink(folder + name) == target
            except OSError:
                pass
        return count

    def full(self, name):
        """There is no room for this file, until what is returned is called"""
        path = self.rig.path("rt/psl-desktop/%s.tmp" % name)
        os.symlink("/dev/full", path)

        def room():
            if os.path.islink(path):
                os.unlink(path)
        self.addCleanup(room)
        return room

    def content(self, *looks):
        """What can be seen in a picture of the view: "window", and those of the others whose colour is in it"""
        file, looks = self.rig.path("photo.ppm"), [("window", f) for f in FIELDS] + list(looks)
        self.c.say("picture", ("file", file))
        self.assertEqual(self.c.hear("picture")["ok"], "1")
        with open(file, "rb") as f:
            picture = f.read()[-3 * 2048 * 1536:]
        spots = [picture[k:k + 3] for y in range(8, 1536, 16) for k in range(3 * (2048 * y + 8), 3 * 2048 * (y + 1), 48)]
        return {name for name, colour in looks if any(max(abs(a - b) for a, b in zip(s, colour)) <= 6 for s in spots)}

    def setUp(self):
        super().setUp()
        self.c.say("mode", ("name", "open"))
        self.c.say("space", ("id", 1))
        for name in "one", "two", "three":
            if name not in nodes():
                self.open(name, 500, 400)

    def test_10_the_folder_is_full(self):
        """6.8: it can be locked and opened all the same, and what was locked is not open after a restart"""
        self.full("shell-mode")
        for name in "shut", "open", "shut":
            self.c.say("mode", ("name", name))
            self.assertEqual(self.c.hear("mode")["name"], name)
            self.assertIn("\nmode %s\n" % name, self.kept("shell-mode"))
        self.there()
        self.assertEqual(self.again()["mode"], "shut")
        self.there()

    def test_11_until_there_is_room_again(self):
        """What cannot be written is written as soon as it can be, and nothing stays open until then"""
        path, c = self.rig.path("rt/psl-desktop/shell-mode"), self.c
        for i in range(1, 100):  # then there is much to write
            c.say("space", ("id", i))
        until(lambda: "\nstand 99 " in self.kept("shell-state"), "the file")
        os.unlink(path)
        mode, state = self.full("shell-mode"), self.full("shell-state")
        c.say("mode", ("name", "shut"))
        c.say("space", ("id", 2))
        with open(self.rig.path("spaced.log"), errors="replace") as log:
            until(lambda: re.search("cannot write .*shell-state", log.read()), "an attempt")
        self.assertEqual(self.files("/dev/full"), 0, "it is still open")
        mode()
        state()
        until(lambda: os.path.exists(path) and "\nmode shut\n" in self.kept("shell-mode"), "the mode", 2)
        until(lambda: "\nspace 2\n" in self.kept("shell-state"), "the spaces", 6)

    def test_12_the_last_words(self):
        """8.1: what psl-shell has said counts, also when it is gone before it is heard, and the next one is there"""
        # told: whether psl-spaced has something to say to it before that. More than once: it is stopped anywhere in its loop
        for told in False, True, True, True:
            self.c.say("mode", ("name", "open"))
            self.there("one", "two", "three")
            p = self.rig.running["spaced"]
            p.send_signal(signal.SIGSTOP)
            Client.say(self.c, "mode", ("name", "shut"))
            self.c.s.close()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.connect(self.rig.path("rt/psl-desktop/control.sock"))
                s.sendall(b"shell anybody\n" if told else b"status\n")
                on = subprocess.Popen(["sh", "-c", "sleep 0.3; kill -CONT %d" % p.pid])
                type(self).c = Stand()
                self.assertEqual(self.c.hello["mode"], "shut", told)
                on.wait(10)

    def test_20_the_main_window_is_gone(self):
        """3.13: the left one takes its place, also when it went while psl-spaced was not there"""
        c = self.c
        for name in "two", "three":
            c.say("win", ("id", name), ("do", "join"), ("with", "one"))
            c.hear("window", id=name, host="one")
        self.assertWall(HEAD, "three", "one", "two")
        until(lambda: "\ngroup three one -1 " in self.kept("shell-state"), "the file", 6)

        def reap():
            self.program_ends("one")
            self.rig.run("reap", "psl-desktopctl", "reap", "one", wait=True)  # it says that psl-spaced is not there
        self.again(meanwhile=reap)
        self.there("two", "three")
        self.assertEqual({n["id"]: (n["host"], n["seat"]) for n in nodes().values() if "host" in n},
                         {"two": ("three", 1), "three": ("three", 0)})
        self.assertWall(HEAD, "three", "two")

    def test_21_another_session(self):
        """8.9: what was written beside another compositor does not count"""
        self.c.say("mode", ("name", "shut"))
        self.c.hear("mode")
        outputs = {n: until(lambda: re.search(r"^window %s (\S+) " % n, self.kept("shell-state"), re.M), "the file").group(1)
                   for n in ("one", "two", "three")}

        def older():
            for name in "shell-mode", "shell-state":
                self.kept(name, re.sub("^session ", "session 1", self.kept(name)))
        hello = self.again(meanwhile=older)
        self.assertEqual([hello[k] for k in ("mode", "space", "worn")], ["none", "0", "none"])
        self.assertFalse([n for n in nodes().values() if n["kind"] == "window"])
        for name, output in outputs.items():
            self.assertTrue(ctl("attach", name, output).startswith("OK"))
        self.there("one", "two", "three")

    def test_22_the_windows_are_first(self):
        """8.9: psl-shell is let in when the windows of the last run stand where they were. One that came up later would close the
        panel that it shows again (3.4)"""
        def at_the_door():  # from the first moment on
            try:
                return Stand()
            except (FileNotFoundError, ConnectionRefusedError):
                return None
        for _ in range(3):
            drawn()
            self.rig.kill("spaced")
            self.c.s.close()
            self.rig.start("spaced", SPACED)
            type(self).c = until(at_the_door, "psl-spaced", every=0.001)
            self.c.panel("library", "library", 600, 400, (90, 90, 90, 255), wait=False)
            self.there("one", "two", "three")
            drawn()
            self.assertTrue(seen("library"))
        self.c.say("drop", ("id", "library"))

    def test_30_worn_again_in_time(self):
        """6.9: both of it was said while the picture stood still, and is heard only when it is late"""
        c = self.c
        c.say("set", ("lock_after", 1))
        ctl("worn", "on")
        c.hear("worn", on=1)
        for late in 0.3, 1.3:
            p = self.rig.running["spaced"]
            p.send_signal(signal.SIGSTOP)
            said = [subprocess.Popen(["psl-spacectl", "worn", "off"], stdout=subprocess.DEVNULL)]
            time.sleep(late)
            said.append(subprocess.Popen(["psl-spacectl", "worn", "on"], stdout=subprocess.DEVNULL))
            time.sleep(1.6 - late)
            p.send_signal(signal.SIGCONT)
            self.assertEqual([s.wait(10) for s in said], [0, 0])
            c.hear("worn", on=1)
            self.assertEqual(status()["mode"], "open" if late < 1 else "shut")
        c.say("mode", ("name", "open"))
        c.hear("mode")
        c.say("set", ("lock_after", -1))

    def test_40_expected_again(self):
        """8.2: the last one counts, and the others are still expected"""
        c = self.c
        c.say("expect", ("id", "late"), ("space", 5))
        for i in range(20):
            c.say("expect", ("id", "often"), ("space", 2))
        p = self.rig.run("open", "psl-desktopctl", "open", "late", "500x400", "--", "foot -e sleep 100")
        self.assertEqual(p.wait(60), 0)
        self.assertEqual(c.hear("window", id="late")["space"], "5")

    def test_41_numbers_of_spaces(self):
        """8.1: what is wrong is said"""
        c = self.c
        for m in (("win", ("id", "two"), ("do", "space")), ("win", ("id", "two"), ("do", "space"), ("space", 100)),
                  ("expect", ("id", "x"), ("space", 0)), ("space",), ("space", ("id", "two"))):
            c.say(*m)
            self.assertIn("99", c.hear("error")["text"])

    def test_50_the_picture_of_the_view(self):
        """8.8: what may be seen is in it and nothing else, while it is locked, in the first use and in another space"""
        c, looks = self.c, [("pin", (40, 40, 200)), ("setup", (200, 200, 40))]
        for name, colour in looks:
            c.panel(name, name, 420, 420, colour[::-1] + (255,))
        for mode, space, want in ("shut", 1, "pin"), ("setup", 1, "setup"), ("open", 2, ""), ("open", 1, "window"):
            if mode == "open":
                c.say("hide", ("id", "pin"))
            c.say("mode", ("name", mode))
            c.say("space", ("id", space))
            until(lambda: self.content(*looks) == set(want.split()), "a picture with nothing but %s in it" % (want or "the room"))

    def test_51_the_widest_dock(self):
        """8.4: there is a swapchain for it from the beginning, with its grip and all the applications that fit in it (9.2)"""
        self.addCleanup(self.c.say, "drop", ("id", "dock"))
        colour = (200, 40, 200)
        self.c.panel("dock", "dock", 1428, 292, colour[::-1] + (255,), scale=int(self.c.hello["scale"]))
        until(lambda: "dock" in self.content(("dock", colour)), "its picture")  # only then it has one
        with open(self.rig.path("spaced.log"), errors="replace") as f:
            self.assertNotIn(" for dock: a swapchain", f.read())

    def test_60_windows_that_nobody_sees(self):
        """8.4: they take no swapchain from the others, and none is made for them before somebody sees them"""
        def log(text):
            with open(self.rig.path("spaced.log"), errors="replace") as f:
                return re.findall(text, f.read())

        def made():
            return log(r"made for (\S+): a swapchain")
        c = self.c
        self.open("near", 500, 400)
        here = [n["id"] for n in nodes().values() if n["kind"] == "window" and n["space"] == 1 and not n["min"]]  # of other tests, too
        self.assertGreaterEqual(len(here), 4)
        self.there(*here)
        before = made()  # every one that there is now belongs to a window in view
        self.open("far", 500, 400, space=2)
        c.say("mode", ("name", "shut"))
        self.open("night", 500, 400)
        self.assertEqual(made(), before)
        self.open_again()
        self.there("night", *here)
        until(lambda: made() == before + ["night"], "one for this window")
        until(lambda: all(nodes()[n]["a"] == 1 for n in ["night"] + here), "all of them, as they are")  # they are still coming until then
        c.say("space", ("id", 2))
        self.there("far")
        until(lambda: self.content() == {"window"}, "its picture")
        self.assertEqual(made(), before + ["night", "far"])  # while it comes the others are still going
        self.again()  # there is one window in view, and there are four from the beginning
        self.assertEqual(log(r"shell: (\d+) swapchains")[-1], log(r"shell: (\d+) swapchains")[0])
        self.c.say("space", ("id", 1))
        self.there("night", *here)
        self.again()
        self.assertEqual(int(log(r"shell: (\d+) swapchains")[-1]), int(log(r"shell: (\d+) swapchains")[0]) + len(here) + 1 - 4)

    def test_70_the_order_of_use(self):
        """8.3: when psl-shell starts anew it hears of the windows in this order, which nobody else can tell it"""
        for order in ["two", "three", "one"], ["three", "one", "two"], ["one", "two", "three"]:
            for name in order:
                self.c.say("win", ("id", name), ("do", "raise"))
                until(lambda: nodes()[name]["focus"], "the focus of " + name)
            self.c.s.close()
            type(self).c = Stand()
            self.assertEqual([m["id"] for m in self.c.quiet("window") if m["id"] in order], order)

    def test_71_large_windows(self):
        """8.4: one that does not fit into 2048 x 1536 gets a swapchain in which the largest fits, and keeps it when it gets smaller"""
        def log(text):
            with open(self.rig.path("spaced.log"), errors="replace") as f:
                return re.findall(text, f.read())

        def made():
            return log(r"made for (\S+): a swapchain of (\S+)")
        large = "2700x1800"
        before = made()
        self.c.forget()
        self.open("wide", 2100, 900)
        output = self.c.hear("window", id="wide")["output"]
        until(lambda: made() == before + [("wide", large)], "one for the largest")
        for size in (2700, 1800), (640, 400), (400, 1600), (640, 400):
            subprocess.run(["swaymsg", "output %s mode %dx%d" % (output, *size)], stdout=subprocess.DEVNULL)
            until(lambda: (nodes()["wide"]["w"], nodes()["wide"]["h"]) == size, "%d x %d" % size)
        self.open("high", 400, 1540)  # the first one belongs to the other window, however small that is
        until(lambda: made() == before + [("wide", large), ("high", large)], "another one")
        here = [n["id"] for n in nodes().values() if n["kind"] == "window" and n["space"] == 1 and not n["min"]]
        self.again()  # what is large in this moment has one from the beginning
        self.there(*here)
        count = [int(n) for n in log(r"shell: (\d+) swapchains")]
        self.assertEqual(count[-1] - count[0], max(0, len(here) - 1 - 4) + 1)
        self.assertEqual(made(), before + [("wide", large), ("high", large)])


if __name__ == "__main__":
    unittest.main()
