# SPDX-License-Identifier: BSL-1.0
"""What psl-spaced has to do by itself, whatever psl-shell does (desktop/docs/05-shell.md 3.12, 3.13, 4.6, 6.8, 6.9, 8.9): the
spaces, the groups of windows, the lock, the points for the eyes, and all of that after it has been started again. Everything
is as in test_view.py, but a stand-in takes the place of psl-shell. About half a minute.

    python3 -B test_modes.py [-v] [name of a test]
"""
import math, os, re, signal, socket, subprocess, sys, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from geometry import add, dot, norm, qrot, sub
from test_view import FIELDS, H, HERE, LEFT, SPACED, W, Client, Session, ctl, decode, nodes, seen, until, where

HEAD = (0.0, 1.6, 0.0)
MIDDLE = H * math.tan(math.radians(28.5)) / (math.tan(math.radians(28.5)) + math.tan(math.radians(48)))  # there it looks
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

    def panel(self, name, kind, w, h, colour, regions=(), parent=None):
        """regions: (name, kind, x, y, w, h)"""
        fd = os.memfd_create(name)
        os.write(fd, bytes(colour) * (w * h))
        self.say("panel", ("id", name), ("kind", kind), ("w", w), ("h", h), ("scale", 1), fds=[fd])
        os.close(fd)
        self.say("regions", ("id", name), *(("r", "%s:%s:%g,%g,%g,%g" % r) for r in regions))
        self.say("commit", ("id", name), ("n", 1), ("x", 0), ("y", 0), ("w", w), ("h", h))
        self.hear("done", id=name)
        if parent:
            self.say("attach", ("id", name), ("parent", parent), ("x", 0), ("y", 0), ("align", "below"), ("lift", 0))
        self.say("show", ("id", name))

    def bar(self, win):
        self.panel("bar:" + win, "bar", 300, 104, (90, 90, 90, 255), [("move", "move", 102, 24, 96, 56)], win)


class Rules(Session):
    shell = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.c = Stand()

    @classmethod
    def clear(cls):
        cls.c.s.close()
        super().clear()

    def again(self, how=signal.SIGKILL, wait=0.0):
        """psl-spaced ends, and is started again after so many seconds. Returns what it says to psl-shell"""
        p = self.rig.running.pop("spaced")
        p.send_signal(how)
        p.wait(10)
        self.c.s.close()
        time.sleep(wait)
        self.rig.start("spaced", SPACED)
        until(lambda: ctl("status").startswith("OK"), "psl-spaced")
        type(self).c = Stand()
        return self.c.hello

    def open(self, name, w=900, h=600, space=None, wait=True):
        self.c.say("expect", ("id", name), *([("space", space)] if space else []))
        p = self.rig.run("open", "psl-desktopctl", "open", name, "%dx%d" % (w, h), "--",
                         "foot --title %s -e python3 -B %s/probe.py %s" % (name, HERE, self.rig.path(name + ".jsonl")))
        if wait:
            self.assertEqual(p.wait(60), 0)
            until(lambda: name in nodes() and (nodes()[name]["w_m"] > 0.01 or status()["mode"] != "open"), name)  # 3.1: it has no place yet
        return p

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

    # the tests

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
        """3.12: the windows of the other spaces are not there, and are as they were when the user comes back"""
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
        self.assertSame(before, self.places("one"), 1e-6)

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
        self.assertWall(HEAD, "three", "one", "two")
        c.say("win", ("id", "one"), ("do", "space"), ("space", 1))
        self.there()
        c.say("space", ("id", 1))
        self.there("one", "two", "three")
        self.assertWall(HEAD, "three", "one", "two")
        c.say("win", ("id", "one"), ("do", "space"), ("space", 3))
        c.say("space", ("id", 3))
        self.there("one", "two", "three")

    def test_32_psl_spaced_starts_again(self):
        """8.9: the spaces, the groups and the places"""
        self.open("four", 700, 500, space=1)
        before, there = self.places(), {n["id"]: (n["space"], n.get("host"), n.get("seat"), n.get("stacked")) for n in nodes().values()
                                        if n["kind"] == "window"}
        for how in signal.SIGTERM, signal.SIGKILL:
            hello = self.again(how)
            self.assertEqual((hello["mode"], hello["space"]), ("open", "3"))
            self.there("one", "two", "three")
            until(lambda: "four" in nodes(), "the window of the other space")
            self.assertEqual(there, {n["id"]: (n["space"], n.get("host"), n.get("seat"), n.get("stacked")) for n in nodes().values()
                                     if n["kind"] == "window"})
            self.assertSame(before, self.places())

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
        pull(0.3)
        self.go(x2, y2)
        time.sleep(0.2)
        self.mouse.button(LEFT, False)
        c.hear("moved", id="two")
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

    def test_40_locked(self):
        """6.8: from the next picture on there is nothing of the windows and of the panels, also after a new start"""
        c = self.c
        c.panel("dock", "dock", 420, 148, (40, 40, 40, 255))
        c.panel("tasks", "tasks", 560, 733, (40, 60, 40, 255))
        until(lambda: seen("tasks"), "the tasks")
        before = self.places("one", "two", "three")
        c.say("mode", ("name", "shut"))
        self.assertEqual(c.hear("mode")["name"], "shut")
        for name in ("dock", "tasks"):
            self.assertEqual(c.hear("shown", id=name, on=0)["why"], "mode")
        c.panel("pin", "pin", 420, 508, (30, 30, 90, 255), [("key:%d" % k, "button", 32 + 124 * (k % 3), 172 + 80 * (k // 3), 108, 64) for k in range(9)])
        until(lambda: seen("pin"), "the number pad")

        def only_the_pad():
            for n in nodes().values():
                self.assertFalse(n["visible"] and n["kind"] not in SHUT, n["id"])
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
        time.sleep(0.3)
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
        self.there("one", "two", "three", "five")
        self.assertSame(before, self.places("one", "two", "three"))
        self.assertTrue(until(lambda: next((n for n in nodes().values() if n.get("focus")), None), "a window with the focus"))
        subprocess.run(["pkill", "-f", "foot --title five"])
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
        """There is nobody any more who could open it, and it stays closed"""
        c = self.c
        c.say("mode", ("name", "shut"))
        c.hear("mode")
        c.s.close()
        time.sleep(0.5)
        self.there()
        self.assertEqual(status()["mode"], "shut")
        type(self).c = Stand()
        self.assertEqual(self.c.hello["mode"], "shut")
        self.c.say("mode", ("name", "open"))
        self.there("one", "two", "three")


if __name__ == "__main__":
    unittest.main()
