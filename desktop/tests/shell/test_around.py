# SPDX-License-Identifier: BSL-1.0
"""What is around the user (docs/05-shell.md 6.5, 6.6), in the whole desktop on an ordinary screen as in test_view.py: how a
scenery comes, opens and goes, and what is left of it when one of the programs starts again. What it looks like is tested in
test_view.py, and with a headset, where there is a safety circle too, in around.py. About one minute.

    python3 -B test_around.py [-v] [name of a test]

It needs what test_view.py needs, and takes the same variables.
"""
import contextlib, os, re, sys, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_view
from test_view import Client, Session, ctl, seen, until


def state():
    m = re.search(r"^surroundings (.*)$", ctl("status"), re.M)
    return dict(p.split("=") for p in m[1].split())


class Around(Session):

    def shell(self, *words):
        self.assertEqual(ctl("shell", *words), "OK\n")

    def choose(self, scenery):
        """psl-shell tells it to psl-spaced a moment after the answer"""
        self.shell("set", "environment", scenery)
        until(lambda: state()["scenery"] == scenery, scenery)

    def there(self, scenery, half, seconds=60):
        """All of it is seen, open so far"""
        def test():
            s = state()
            return s["scenery"] == scenery and s["ready"] == "1" and float(s["seen"]) == (scenery != "none") and abs(float(s["half"]) - half) < 0.2
        try:
            until(test, "it", seconds)
        except AssertionError:
            self.fail("%s and %g degrees after %g s, but: %s" % (scenery, half, seconds, state()))

    def watch(self, seconds, *keys):
        """What these numbers were meanwhile, each time one of them changed"""
        got, end = [], time.monotonic() + seconds
        while time.monotonic() < end:
            s = state()
            now = tuple(float(s[k]) for k in keys)
            if not got or got[-1] != now:
                got.append(now)
        return got

    def test_10_nothing_at_the_start(self):
        s = state()
        s.pop("front")
        self.assertEqual(s, {"can": "yes", "scenery": "none", "ready": "1", "half": "0.0", "seen": "0.000", "safety": "1.000"})

    def test_11_a_scenery_comes(self):
        """It is computed first, then it fades in, half open and with its front where the user looks"""
        ctl("view", "look", 25, 0)
        time.sleep(0.2)
        self.choose("lake")
        got = []
        while not got or got[-1] < 1:
            s = state()
            if s["ready"] == "0":
                self.assertEqual(s["seen"], "0.000")
            got.append(float(s["seen"]))
            self.assertLess(len(got), 20000)
        self.assertEqual(got, sorted(got))
        self.assertGreater(len({v for v in got if 0 < v < 1}), 2)
        self.there("lake", 49.5, 1)
        self.assertAlmostEqual(float(state()["front"]), 25, delta=0.2)

    def test_12_the_crown_opens_it(self):
        ctl("crown", 0.5)
        self.there("lake", 180, 5)
        ctl("crown", -0.5)
        self.there("lake", 49.5, 5)

    def test_13_looking_at_the_room(self):
        self.assertEqual(ctl("room", "on"), "OK\n")
        until(lambda: state()["seen"] == "0.000", "nothing of it")
        self.assertEqual((state()["scenery"], state()["ready"]), ("lake", "1"))
        self.assertEqual(ctl("room", "off"), "OK\n")
        self.there("lake", 49.5, 5)

    def test_14_the_view_is_reset(self):
        """Its front goes to where the user looks, while nothing of it is seen"""
        ctl("view", "look", -40, 10)
        time.sleep(0.2)
        ctl("recenter")
        got = self.watch(2, "seen", "front")
        self.assertIn(0, [s for s, _ in got])
        self.assertTrue(all(s == 0 or abs(f - 25) < 0.2 or abs(f + 40) < 0.2 for s, f in got), got)
        k = max(i for i, (s, _) in enumerate(got) if s == 0)
        self.assertTrue(all(abs(f + 40) < 0.2 for _, f in got[k:]), got)
        self.there("lake", 49.5, 1)

    def test_15_another_one(self):
        """The old one stays until the new one is computed, then one goes and the other one comes"""
        self.choose("studio")
        s = state()
        self.assertEqual(s["ready"], "0")
        while s["ready"] == "0":
            self.assertEqual(s["seen"], "1.000")
            s = state()
        got = [v for v, in self.watch(1.5, "seen")]
        k = got.index(min(got))
        self.assertLess(got[k], 0.2)
        self.assertEqual((got[:k + 1], got[k:]), (sorted(got[:k + 1], reverse=True), sorted(got[k:])))
        self.there("studio", 49.5, 1)

    def test_16_it_goes(self):
        """It fades out as open as it is, although psl-shell takes back the immersion at the same time"""
        self.choose("none")
        got = self.watch(1, "seen", "half")
        self.assertGreater(len({s for s, _ in got if 0 < s < 1}), 2)
        self.assertTrue(all(s == 0 or h == 49.5 for s, h in got), got)
        self.there("none", 0, 1)
        self.assertIn(" immersion=0.000 ", ctl("status"))

    def test_17_off_and_on_again(self):
        """Nothing is computed again for the one that was there a moment ago, nor for the one before it"""
        self.choose("lake")
        self.there("lake", 49.5)
        for name in "none", "lake", "studio":
            self.choose(name)
            if name != "studio":
                got = self.watch(1.5, "ready", "seen")
                self.assertEqual({ready for ready, _ in got}, {1}, name)
                shades = [a for _, a in got]
                self.assertEqual(shades, sorted(shades, reverse=name == "none"))
                self.assertGreater(len({a for a in shades if 0 < a < 1}), 2, "it fades: " + name)
            self.there(name, 0 if name == "none" else 49.5)
        self.choose("lake")  # back to the last one
        self.assertEqual(self.watch(1.5, "ready"), [(1,)])
        self.there("lake", 49.5, 1)

    def test_20_many_choices_quickly(self):
        for k in range(4):
            for name in ("clouds", "night", "studio", "none", "lake", "studio", "clouds", "none", "night"):
                self.shell("set", "environment", name)
                time.sleep(0.02 * k)
        self.there("night", 49.5)
        for name in ("studio", "clouds", "none"):
            self.choose(name)
            self.there(name, 0 if name == "none" else 49.5)

    def test_30_the_shell_starts_again(self):
        """Meanwhile the scenery stays, and afterwards nothing of it flickers"""
        self.choose("studio")
        self.there("studio", 49.5)
        time.sleep(3)  # it writes its settings after a while
        self.rig.kill("shell")
        until(lambda: not seen("dock"), "the panels to go")
        self.there("studio", 49.5, 0.1)
        self.rig.start("shell", test_view.SHELL)
        self.assertEqual(self.watch(3, "seen", "half", "ready"), [(1, 49.5, 1)])
        self.assertTrue(seen("dock"))

    def test_31_psl_spaced_starts_again(self):
        spaced = self.rig.running.pop("spaced")
        spaced.terminate()
        self.assertEqual(spaced.wait(10), 0)
        self.rig.start("spaced", test_view.SPACED)
        until(lambda: ctl("status").startswith("OK"), "psl-spaced")
        self.there("studio", 49.5)

    def test_32_the_end_while_it_computes(self):
        self.choose("clouds")
        self.assertEqual(state()["ready"], "0")
        spaced, t = self.rig.running.pop("spaced"), time.monotonic()
        spaced.terminate()
        self.assertEqual(spaced.wait(10), 0)
        self.assertLess(time.monotonic() - t, 3)
        self.rig.kill("shell")
        self.rig.start("spaced", test_view.SPACED)
        until(lambda: ctl("status").startswith("OK"), "psl-spaced")

    def test_33_what_else_may_be_said(self):
        """Another program in the place of psl-shell: names that do not exist change nothing"""
        client = Client()
        self.addCleanup(client.s.close)
        self.assertEqual(client.hello["surroundings"], "yes")
        client.say("set", ("environment", "studio"))
        client.say("immersion", ("value", 1.0))
        for name in ("nowhere", "", "Studio", "studio ", "a" * 5000):
            client.say("set", ("environment", name))
        self.there("studio", 180)
        # What takes longer than a moment is told, and its end as well
        client.s.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            while client.s.recv(16384):  # about the studio
                pass
        client.s.settimeout(15)
        client.say("set", ("environment", "clouds"))
        self.assertEqual(client.hear("surroundings"), {"ready": "0"})
        self.assertEqual(state()["ready"], "0")
        self.assertEqual(client.hear("surroundings"), {"ready": "1"})
        self.there("clouds", 180, 1)
        client.say("set", ("environment", "night"))
        self.assertEqual(client.hear("surroundings"), {"ready": "0"})
        client.s.close()  # whoever comes now is told as well
        client = Client()
        self.addCleanup(client.s.close)
        self.assertEqual(client.hear("surroundings"), {"ready": "0"})
        client.say("set", ("environment", "clouds"))  # that one is still there
        self.assertEqual(client.hear("surroundings"), {"ready": "1"})
        # Without animations it goes at once
        client.say("set", ("motion", 0))
        client.say("set", ("environment", "none"))
        until(lambda: state()["scenery"] == "none", "the message")
        time.sleep(0.05)
        self.assertEqual(state()["seen"], "0.000")


if __name__ == "__main__":
    unittest.main()
