# SPDX-License-Identifier: BSL-1.0
"""The settings application (src/psl-shell/prefs.c, docs/05-shell.md 9.9) on the real desktop of test_view.py: it is opened,
clicked and scrolled with the mouse, and what it changes has to arrive in the shell, in its file and in the space. About a
minute.

    python3 -B test_prefs.py [-v] [name of a test]
"""
import contextlib, json, os, signal, subprocess, time, unittest

from test_view import SHELL, W, Session, ctl, nodes, seen, until, where

APP = "psl-settings"
ACCENT, TILE, RING = (0x1F, 0x5F, 0xBF), (0x2A, 0x3B, 0x38), (0x3D, 0x86, 0xF5)
GROUPS = ("general", "interaction", "windows", "notifications", "keyboard", "network", "sound", "storage", "apps", "about")
RIGHT = 1280 - 32 - 24  # where the controls end
FIRST, SECOND = 108, 196  # the first lines of a group that has been chosen
CARD = {name: (440 + 176 * k, 197) for k, name in enumerate(("lake", "clouds", "night", "studio", "none"))}  # 160 x 90
IMMERSION, WINDOW_SIZE, PICTURE = 336, 424, 512  # the lines below the cards


class Settings(Session):

    def setUp(self):
        super().setUp()
        if not seen(APP):
            self.open()

    def open(self):
        if not seen("library"):
            ctl("home")
            until(lambda: seen("library"), "the library")
        self.click("library", "app:" + APP)
        until(lambda: seen(APP), "the window")
        until(lambda: seen("bar:" + APP), "the bar")
        until(lambda: not seen("library"), "the library to go")

    def at(self, x, y):
        """Where a pixel of the window is on the screen"""
        n = seen(APP)
        cx, cy, w, h = where(APP)
        return cx + (x / n["w"] - 0.5) * w, cy + (y / n["h"] - 0.5) * h

    def tap(self, x, y):
        self.go(*self.at(x, y))
        time.sleep(0.25)
        self.press()
        time.sleep(0.15)

    def group(self, name):
        self.tap(150, 88 + 60 * GROUPS.index(name) + 28)
        self.wait_colour(TILE, 270, 88 + 60 * GROUPS.index(name) + 28, name)

    def choose(self, line, k, n):
        self.tap(RIGHT - 296 + 4 + 288 / n * (k + 0.5), line)

    def window(self):
        """The window itself, not how it looks in the space: a function that gives the colour of a pixel"""
        path = self.rig.path("window.ppm")
        self.assertTrue(ctl("dump", APP, path).startswith("OK"))
        with open(path, "rb") as f:
            self.assertEqual(f.readline(), b"P6\n")
            w, h = map(int, f.readline().split())
            f.readline()
            pixels = f.read()
        self.assertEqual(w * 800, h * 1280)

        def colour(x, y):
            at = 3 * (int(y * h / 800) * w + int(x * w / 1280))
            return tuple(pixels[at:at + 3])
        return colour

    def scenery(self):
        """What the window shows as chosen, and how far the slider below is open"""
        colour = self.window()
        ring = [name for name, (x, y) in CARD.items() if colour(x - 80 - 4.5, y) == RING]
        blue = [x for x in range(RIGHT - 292 + 48, RIGHT) if colour(x + 0.5, IMMERSION) == ACCENT]
        return ring, round(len(blue) / 240, 2)

    def shown(self, x, y):
        return self.colour(self.picture(), *self.at(x, y))

    def wait_colour(self, want, x, y, what):
        until(lambda: max(abs(a - b) for a, b in zip(self.shown(x, y), want)) < 8, "%s: %s at %g,%g" % (what, want, x, y), 5)

    def saved(self):
        """The settings as they are after the next start: the file has only what is not as delivered"""
        got = {}
        for name in ("/etc/psl/desktop/shell.conf", self.rig.path("shell.conf"), self.rig.path("home/.config/psl-desktop/shell.conf")):
            try:
                with open(name) as f:
                    got.update(l.rstrip("\n").split("=", 1) for l in f if "=" in l and l[0] != "#")
            except OSError:
                pass
        return got

    def title(self):
        def look(n):
            if n.get("app_id") == APP:
                return n["name"]
            return next(filter(None, map(look, n["nodes"] + n["floating_nodes"])), None)
        return look(json.loads(subprocess.run(["swaymsg", "-r", "-t", "get_tree"], stdout=subprocess.PIPE, text=True).stdout))

    def test_10_window_size(self):
        n = seen(APP)
        self.assertEqual((n["w"], n["h"]), (1280, 800))
        self.group("windows")
        self.wait_colour(ACCENT, RIGHT - 296 + 4 + 48, WINDOW_SIZE - 18, "large is chosen")
        wide = where(APP)[2]
        self.choose(WINDOW_SIZE, 2, 3)
        until(lambda: where(APP)[2] < wide * 0.9, "the windows to become smaller")
        until(lambda: self.saved().get("window_size") == "small", "the file")
        self.wait_colour(ACCENT, RIGHT - 296 + 4 + 240, WINDOW_SIZE - 18, "small is chosen")
        self.assertEqual((seen(APP)["w"], seen(APP)["h"]), (1280, 800))
        self.choose(WINDOW_SIZE, 0, 3)
        until(lambda: abs(where(APP)[2] - wide) < 2, "the windows to become large again")
        until(lambda: self.saved().get("window_size") == "large", "the file")

    def immersion(self):
        return float(self.saved()["immersion"])

    def test_11_immersion(self):
        """A slider can be clicked, pulled at once (that arrives as scrolling), and held first and then pulled"""
        self.group("windows")
        left = RIGHT - 296 + 28
        x0, y = self.at(left, IMMERSION)
        x1, _ = self.at(left + 240 * 0.75, IMMERSION)
        self.drag(x0, y, x1, y)
        until(lambda: abs(self.immersion() - 0.75) < 0.05, "0.75 in the file")
        self.tap(left, IMMERSION)
        until(lambda: self.immersion() == 0, "0 in the file")
        self.drag(x0, y, x1, y, hold=0.8)
        until(lambda: abs(self.immersion() - 0.75) < 0.03, "0.75 in the file")
        self.tap(left + 240 * 0.25, IMMERSION)
        until(lambda: abs(self.immersion() - 0.25) < 0.02, "0.25 in the file")
        self.tap(left, IMMERSION)
        until(lambda: self.immersion() == 0, "0 in the file")

    def test_12_language(self):
        self.assertEqual(self.title(), "Settings")
        self.group("general")
        self.choose(FIRST, 1, 3)
        until(lambda: self.saved().get("language") == "zh", "the file")
        self.wait_colour(ACCENT, RIGHT - 296 + 4 + 144, FIRST - 18, "Chinese is chosen")
        if subprocess.run(["fc-list", ":lang=zh"], stdout=subprocess.PIPE).stdout:  # without a font it stays English
            until(lambda: self.title() == "设置", "the title")
        self.choose(FIRST, 2, 3)
        until(lambda: self.saved().get("language") == "en", "the file")
        until(lambda: self.title() == "Settings", "the title")

    def test_13_what_is_changed_elsewhere_is_seen_here(self):
        self.group("notifications")
        self.wait_colour(TILE, RIGHT - 12, FIRST, "off")
        self.assertTrue(ctl("shell", "set dnd 1").startswith("OK"))
        self.wait_colour(ACCENT, RIGHT - 60, FIRST, "on")
        self.tap(RIGHT - 36, FIRST)
        until(lambda: self.saved().get("dnd") == "0", "the file")
        self.wait_colour(TILE, RIGHT - 12, FIRST, "off")

    def test_14_the_applications(self):
        """The dock has the application of the test view, and what is running"""
        self.group("apps")
        order = [n[4:] for n in self.regions("library", "app:")]
        self.assertIn(APP, order)
        line = 64 + 64 * order.index("psl-probe") + 32
        self.assertIn("app:psl-probe", self.regions("dock", "app:"))
        self.tap(RIGHT - 96 - 24 - 36, line)
        until(lambda: "app:psl-probe" not in self.regions("dock", "app:"), "the dock without it")
        until(lambda: self.saved().get("dock") == "", "the file")
        self.tap(RIGHT - 96 - 24 - 36, line)
        until(lambda: "app:psl-probe" in self.regions("dock", "app:"), "the dock with it")
        self.tap(RIGHT - 96 - 24 - 104 - 36, line)
        until(lambda: self.saved().get("hidden") == "psl-probe", "the file")
        self.assertNotIn("app:psl-probe", self.regions("library", "app:"))
        self.tap(RIGHT - 96 - 24 - 104 - 36, line)
        until(lambda: self.saved().get("hidden") == "", "the file")

    def wait_scenery(self, name, immersion):
        """In the file, and in the window"""
        until(lambda: (self.saved()["environment"], self.immersion()) == (name, immersion), "%s and %g in the file" % (name, immersion))
        until(lambda: self.scenery() == ([name], immersion), "%s and %g in the window" % (name, immersion))

    def test_15_scenery(self):
        """A card is chosen; the immersion that the shell sets with it is seen in the window as well"""
        self.group("windows")

        def small(name):
            colour, (x, y) = self.window(), CARD[name]
            return {colour(x + 6 * i, y + 6 * j) for i in range(-12, 13) for j in range(-6, 7)}
        until(lambda: all(len(small(name)) > 40 for name in CARD if name != "none"), "the small pictures")
        self.assertEqual(self.scenery(), (["none"], 0))
        with self.frozen("shell"):  # what the window shows without having read the file
            self.tap(*CARD["lake"])
            until(lambda: self.scenery() == (["lake"], 0.5), "the ring and the immersion")
            self.assertEqual(self.saved()["environment"], "none")
        self.wait_scenery("lake", 0.5)
        self.tap(RIGHT - 292 + 24 + 240 * 0.75, IMMERSION)
        until(lambda: abs(self.immersion() - 0.75) < 0.02, "0.75 in the file")
        self.tap(*CARD["studio"])
        until(lambda: self.saved()["environment"] == "studio", "the file")
        self.assertAlmostEqual(self.immersion(), 0.75, delta=0.02)
        self.tap(*CARD["none"])
        self.wait_scenery("none", 0)
        ctl("shell", "set immersion 0.25")
        ctl("shell", "set environment night")  # as the control centre does it
        self.wait_scenery("night", 0.25)
        self.tap(*CARD["none"])  # the shell knows what the immersion was before, this window does not
        self.wait_scenery("none", 0.25)
        ctl("shell", "set immersion 0")
        self.wait_scenery("none", 0)

    def test_16_picture_and_typing(self):
        for group, line, key, values in ("windows", PICTURE, "picture", ("window", "view")), ("keyboard", SECOND, "typing", ("auto", "zh", "en")):
            self.group(group)
            for i in *range(1, len(values)), 0:
                self.choose(line, i, len(values))
                until(lambda: self.saved()[key] == values[i], "%s=%s in the file" % (key, values[i]))
                self.wait_colour(ACCENT, RIGHT - 292 + 288 / len(values) * (i + 0.5), line - 18, values[i])

    def test_17_scenery_that_cannot_be_drawn(self):
        """The line above the cards says so, and what is chosen all the same does not make the room dark"""
        def words():
            self.group("windows")
            until(lambda: all(n["a"] in (0, 1) for n in nodes().values()), "a quiet picture")
            colour = self.window()
            return [colour(x, y) for y in range(108, 136) for x in range(360, 900)]
        usual = words()
        os.mkdir(self.rig.path("bin"))
        self.rig.write("bin/psl-spacectl", """#!/bin/sh
/usr/bin/psl-spacectl "$@" | { [ "$1" = status ] && sed 's/^surroundings .*/surroundings can=cpu scenery=none/' || cat; }
""")
        os.chmod(self.rig.path("bin/psl-spacectl"), 0o755)
        self.test_90_closing()
        time.sleep(0.3)  # then the shell knows, and the next window gets the same name
        path = os.environ["PATH"]
        os.environ["PATH"] = self.rig.path("bin") + ":" + path
        self.addCleanup(os.environ.__setitem__, "PATH", path)
        program = self.rig.run("prefs", SHELL, "--settings")
        until(lambda: seen("bar:" + APP), "the window")
        os.environ["PATH"] = path
        self.group("windows")
        until(lambda: words() != usual, "other words")
        with self.frozen("shell"):
            self.tap(*CARD["lake"])
            until(lambda: self.scenery() == (["lake"], 0), "the ring, and no immersion")
            self.tap(*CARD["none"])
            until(lambda: self.scenery() == (["none"], 0), "the ring, and no immersion")
        self.test_90_closing()
        self.assertEqual(program.wait(10), 0)

    @contextlib.contextmanager
    def frozen(self, program):
        p = self.rig.running[program]
        p.send_signal(signal.SIGSTOP)
        try:
            yield
        finally:
            p.send_signal(signal.SIGCONT)

    def regions(self, node, prefix):
        """Of a panel, from left to right and from top to bottom; the library is opened for it when it has to be"""
        asked = node == "library" and not seen("library")
        if asked:
            ctl("home")
            until(lambda: seen("library"), "the library")
            time.sleep(0.3)
        got = [r[0] for r in nodes()[node].get("regions", []) if r[0].startswith(prefix)]
        if asked:
            ctl("home")
            until(lambda: not seen("library"), "the library to go")
        return got

    def test_20_wheel_and_keys(self):
        self.group("general")
        self.go(*self.at(700, 400))
        time.sleep(0.25)
        for _ in range(4):
            self.mouse.wheel(-1)
            time.sleep(0.1)
        time.sleep(0.4)
        moved = [i for i in range(10) if max(abs(a - b) for a, b in zip(self.shown(270, 88 + 60 * i + 28), TILE)) < 8]
        self.assertEqual(len(moved), 1)
        self.assertGreater(moved[0], 0)
        self.keyboard.press("end")
        self.wait_colour(TILE, 270, 88 + 60 * 9 + 28, "about")
        self.keyboard.press("home")
        self.wait_colour(TILE, 270, 88 + 28, "general")

    def test_30_the_shell_is_not_there(self):
        self.group("interaction")
        self.wait_colour(ACCENT, RIGHT - 296 + 4 + 144, SECOND - 18, "standard")
        self.rig.kill("shell")
        self.choose(SECOND, 2, 3)
        self.keyboard.press("home")
        until(lambda: self.shown(700, 56)[0] > 0x30, "the line that says so")
        self.rig.start("shell", SHELL)
        until(lambda: seen("bar:" + APP), "the shell")
        self.assertEqual(self.saved()["pinch"], "standard")
        self.group("interaction")
        self.wait_colour(ACCENT, RIGHT - 296 + 4 + 144, SECOND - 18, "standard")
        self.choose(SECOND, 2, 3)
        until(lambda: self.saved()["pinch"] == "firm", "the file")
        self.keyboard.press("home")
        until(lambda: self.shown(700, 56)[0] < 0x30, "the line to go")
        self.group("interaction")
        self.choose(SECOND, 1, 3)
        until(lambda: self.saved()["pinch"] == "standard", "the file")

    def test_40_narrow(self):
        """A corner of the window is pulled in: the list of the groups has only its pictures, and still works"""
        x, y, w, h = where(APP)
        self.drag(x + w / 2 + 8, y + h / 2 + 8, x + w * 0.18, y + h / 2)
        until(lambda: seen(APP)["w"] < 900, "the smaller window")
        time.sleep(0.5)
        n = seen(APP)
        each = min(52, max(48, (n["h"] - 32) / 10))
        self.tap(40, 20 + 7 * each + each / 2)
        self.wait_colour(TILE, 20, 20 + 7 * each + each / 2, "storage")
        self.tap(40, 20 + each / 2)
        self.wait_colour(TILE, 20, 20 + each / 2, "general")

    def test_90_closing(self):
        self.click("bar:" + APP, "close")
        until(lambda: APP not in nodes(), "the window to go")
        for program in "psl-shell --settings", "psl-desktopctl reap":
            until(lambda: subprocess.run(["pgrep", "-f", program], stdout=subprocess.DEVNULL).returncode != 0, program + " to end")


if __name__ == "__main__":
    unittest.main()
