# SPDX-License-Identifier: BSL-1.0
"""The settings application (src/psl-shell/prefs.c, docs/05-shell.md 9.9) on the real desktop of test_view.py: it is opened,
clicked and scrolled with the mouse, and what it changes has to arrive in the shell, in its file and in the space. About a
minute.

    python3 -B test_prefs.py [-v] [name of a test]
"""
import contextlib, json, os, re, signal, subprocess, time, unittest, unittest.mock

from test_view import SHELL, W, Session, ctl, nodes, seen, until, where

APP = "psl-settings"
ACCENT, TILE, RING = (0x1F, 0x5F, 0xBF), (0x2A, 0x3B, 0x38), (0x3D, 0x86, 0xF5)
GROUPS = ("general", "interaction", "windows", "notifications", "keyboard", "network", "sound", "storage", "apps", "lock", "about")
RIGHT = 1280 - 32 - 24  # where the controls end
FIRST, SECOND, THIRD = 108, 196, 284  # the first lines of a group that has been chosen
CARD = {name: (440 + 176 * k, 197) for k, name in enumerate(("lake", "clouds", "night", "studio", "none"))}  # 160 x 90
IMMERSION, WINDOW_SIZE, PICTURE = 336, 424, 512  # the lines below the cards
DND = 748  # the next group, when the one with the cards has been chosen
PIN, TAKEN_OFF = 168, 256  # the lines of the lock: after the next group the page ends, so it does not come to the top
MESSAGE = 1100, 800 - 16 - 28  # in the line at the bottom, behind the words
MESSAGES = {"for a moment": (0x3D, 0x52, 0x4E), "no answer": (0x47, 0x40, 0x23)}


class Settings(Session):

    def setUp(self):
        super().setUp()
        if not seen(self.win):
            self.open()

    @property
    def win(self):
        """Its name, which is another one while the shell still remembers the window before it"""
        there = nodes()
        return max((id for id in there if re.fullmatch(APP + r"(-\d+)?", id)), key=lambda id: there[id]["visible"], default=APP)

    def open(self):
        if not seen("library"):
            ctl("home")
            until(lambda: seen("library"), "the library")
        self.click("library", "app:" + APP)
        until(lambda: seen(self.win), "the window")
        until(lambda: seen("bar:" + self.win), "the bar")
        until(lambda: not seen("library"), "the library to go")

    def at(self, x, y):
        """Where a pixel of the window is on the screen"""
        n = seen(self.win)
        cx, cy, w, h = where(self.win)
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
        self.assertTrue(ctl("dump", self.win, path).startswith("OK"))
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
        n = seen(self.win)
        self.assertEqual((n["w"], n["h"]), (1280, 800))
        self.group("windows")
        self.wait_colour(ACCENT, RIGHT - 296 + 4 + 48, WINDOW_SIZE - 18, "large is chosen")
        wide = where(self.win)[2]
        self.choose(WINDOW_SIZE, 2, 3)
        until(lambda: where(self.win)[2] < wide * 0.9, "the windows to become smaller")
        until(lambda: self.saved().get("window_size") == "small", "the file")
        self.wait_colour(ACCENT, RIGHT - 296 + 4 + 240, WINDOW_SIZE - 18, "small is chosen")
        self.assertEqual((seen(self.win)["w"], seen(self.win)["h"]), (1280, 800))
        self.choose(WINDOW_SIZE, 0, 3)
        until(lambda: abs(where(self.win)[2] - wide) < 2, "the windows to become large again")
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

    def cancel(self, panel, button):
        """What the shell shows in front of the user goes, and the window is there as before"""
        until(lambda: seen(panel) and nodes()["cursor"]["wanted"] == (panel == "setup"), panel)  # there the head points
        ctl("view", "tap", panel, button)
        until(lambda: not seen(panel) and seen(self.win), "the window")
        ctl("view", "look", 0, 0)

    def test_12a_the_first_use_and_the_lessons(self):
        self.group("general")
        self.tap(RIGHT - 72, SECOND)
        self.cancel("setup", "cancel")
        self.tap(RIGHT - 72, THIRD)
        self.cancel("lesson", "stop")

    def test_12b_the_calibration(self):
        """Until the eyes are calibrated there is one button; then one to do it again, and one to be without it"""
        second = RIGHT - 224
        two = lambda: self.window()(second - 60, THIRD) == TILE  # in the space it may only just be coming back
        self.group("interaction")
        until(lambda: not two(), "one button")
        self.tap(RIGHT - 72, THIRD)
        self.cancel("setup", "cancel")
        ctl("shell", "set eyes -3,0,0,2,0,0")
        until(two, "the second button")
        self.tap(second, THIRD)
        self.cancel("setup", "cancel")
        self.assertEqual(self.saved()["eyes"], "-3,0,0,2,0,0")
        self.tap(RIGHT - 72, THIRD)
        until(lambda: not self.saved().get("eyes"), "the file without them")
        until(lambda: not two(), "one button")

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

    def test_14a_a_name_with_blanks(self):
        """The file of an application can have any name. It is in the lists then, also when something else in them is changed."""
        path = "home/.local/share/applications/My  Game.desktop"
        self.rig.write(path, "[Desktop Entry]\nType=Application\nName=My Game\nExec=true\n")
        self.addCleanup(os.remove, self.rig.path(path))
        until(lambda: "app:My  Game" in self.regions("library", "app:"), "the new application")
        self.group("apps")
        time.sleep(0.5)
        order = [n[4:] for n in self.regions("library", "app:")]
        for name, dock in (("My  Game", "psl-probe,My  Game"), ("psl-probe", "My  Game"), ("psl-probe", "My  Game,psl-probe"),
                           ("My  Game", "psl-probe")):
            self.tap(RIGHT - 96 - 24 - 36, 64 + 64 * order.index(name) + 32)
            until(lambda: self.saved().get("dock") == dock, dock + " in the file")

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

    def test_15a_another_space(self):
        """The page has what belongs to the space in view, and changes it there. There is only one window, and it comes along."""
        def kept():
            with open(self.rig.path("home/.config/psl-desktop/spaces.conf")) as f:
                return dict(line.rstrip("\n").split("=", 1) for line in f if "=" in line)
        self.group("windows")
        self.wait_scenery("none", 0)
        for way, scenery, immersion in ("next", "studio", 1), ("previous", "none", 0):
            ctl("shell", "space " + way)
            until(lambda: not seen(self.win), "the other space")
            self.open()
            self.wait_scenery(scenery, immersion)
            if scenery == "studio":
                self.tap(*CARD["night"])
                self.wait_scenery("night", 1)
        now = kept()
        self.assertEqual([now[key] for key in ("current", "1.environment", "2.environment", "2.immersion")], ["1", "none", "night", "1"])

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
        with self.told("can=cpu scenery=none"):
            until(lambda: words() != usual, "other words")
            with self.frozen("shell"):
                self.tap(*CARD["lake"])
                until(lambda: self.scenery() == (["lake"], 0), "the ring, and no immersion")
                self.tap(*CARD["none"])
                until(lambda: self.scenery() == (["none"], 0), "the ring, and no immersion")

    def test_18_getting_ready(self):
        """The picture of a scenery is computed first. Until it is there, "Preparing" is below its card, not its name."""
        def words():
            colour, (x, y) = self.window(), CARD["lake"]
            return {(i, j) for i in range(x - 80, x + 80) for j in range(y + 56, y + 76) if max(colour(i, j)) > 0x80}

        def told(line):
            self.rig.write("bin/new", line)
            os.replace(self.rig.path("bin/new"), self.rig.path("bin/line"))
        with self.told("can=yes scenery=lake ready=1"):
            self.group("windows")
            thin = words()
            self.tap(*CARD["lake"])
            until(lambda: self.scenery()[0] == ["lake"] and words() != thin, "the ring, and its name in bold")
            time.sleep(0.5)
            name = words()
            self.assertGreater(len(name), 100)
            self.tap(*CARD["none"])
            self.wait_scenery("none", 0)
            told("can=yes scenery=lake ready=0")
            time.sleep(3)
            self.assertEqual(words(), thin)
            self.tap(*CARD["lake"])
            seen_words = [thin, name]  # the ring and the words may come one after the other

            def other():
                seen_words.append(words())
                return seen_words[-1] == seen_words[-2] and seen_words[-1] not in (thin, name)
            until(lambda: self.scenery()[0] == ["lake"] and other(), "other words")
            waiting = seen_words[-1]
            time.sleep(1.5)
            self.assertEqual(words(), waiting)
            told("can=yes scenery=lake ready=1")
            until(lambda: words() == name, "its name")
            self.tap(*CARD["none"])
            self.wait_scenery("none", 0)

    def test_19_a_switch_that_does_nothing(self):
        """The system does not let this user switch Wi-Fi: the reason stands in a line at the bottom for a moment. What is under
        this line cannot be seen, and a pinch at the line does not work it."""
        for name, text in (("net/wlan0/wireless/x", ""), ("net/wlan0/operstate", "up\n"), ("net/wlan0/flags", "0x1003\n"),
                           ("rfkill/rfkill0/type", "wlan\n"), ("rfkill/rfkill0/soft", "0\n"), ("rfkill/rfkill0/hard", "0\n")):
            os.makedirs(os.path.dirname(self.rig.path("root/sys/class/" + name)), exist_ok=True)
            self.rig.write("root/sys/class/" + name, text)
        with self.another(PSL_SHELL_SYSROOT=self.rig.path("root")):
            self.group("network")
            self.assertIsNone(self.message())
            self.assertNotEqual(self.window()(RIGHT - 60, FIRST), ACCENT, "it looks as if it could be switched")
            self.tap(RIGHT - 36, FIRST)
            until(lambda: self.message() == "for a moment", "the reason")
            self.group("windows")
            self.tap(RIGHT - 36, DND)
            self.assertEqual(self.message(), "for a moment", "it is gone too early for this test")
            until(lambda: not self.message(), "the end of it")
            time.sleep(1.2)
            self.assertEqual(self.saved()["dnd"], "0")
            for value in "10":
                self.tap(RIGHT - 36, DND)
                until(lambda: self.saved()["dnd"] == value, "dnd=%s in the file" % value)

    def message(self):
        """Which kind of line stands at the bottom of the window"""
        colour = self.window()(*MESSAGE)
        return next((kind for kind, c in MESSAGES.items() if max(abs(a - b) for a, b in zip(colour, c)) < 3), None)

    @contextlib.contextmanager
    def told(self, line):
        """Another window, which is told this about the surroundings instead of what psl-spaced says"""
        os.makedirs(self.rig.path("bin"), exist_ok=True)
        self.rig.write("bin/line", line)
        self.rig.write("bin/psl-spacectl", """#!/bin/sh
/usr/bin/psl-spacectl "$@" | { [ "$1" = status ] && sed "s/^surroundings .*/surroundings $(cat "${0%/*}/line")/" || cat; }
""")
        os.chmod(self.rig.path("bin/psl-spacectl"), 0o755)
        with self.another(PATH=self.rig.path("bin") + ":" + os.environ["PATH"]):
            yield

    @contextlib.contextmanager
    def another(self, **env):
        """Another window, which has this in its environment"""
        self.test_90_closing()
        with unittest.mock.patch.dict(os.environ, env):
            program = self.rig.run("prefs", SHELL, "--settings")
        until(lambda: seen("bar:" + self.win), "the window")
        try:
            yield
        finally:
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
        for _ in range(6):
            self.mouse.wheel(-1)
            time.sleep(0.1)
        time.sleep(0.4)
        moved = [i for i in range(len(GROUPS)) if max(abs(a - b) for a, b in zip(self.shown(270, 88 + 60 * i + 28), TILE)) < 8]
        self.assertEqual(len(moved), 1)
        self.assertGreater(moved[0], 0)
        self.keyboard.press("end")
        self.wait_colour(TILE, 270, 88 + 60 * GROUPS.index("about") + 28, "about")
        self.keyboard.press("home")
        self.wait_colour(TILE, 270, 88 + 28, "general")

    def pad(self, *keys):
        """On the pad, which stands in front of the user and not in this window"""
        until(lambda: seen("pin") and seen("pin")["a"] == 1, "the pad")
        for key in keys:
            until(lambda: ctl("view", "tap", "pin", key).startswith("OK"), key + " to be there")
            until(lambda: ctl("view", "idle").startswith("OK"), "the pinch")
        until(lambda: not seen("pin"), "the pad to go")
        ctl("view", "look", 0, 0)

    def test_21_the_pin(self):
        """What has come of the pad is seen in the window at once."""
        pin, digits = self.rig.path("home/.config/psl-desktop/pin"), ["key:" + d for d in "7391"]
        os.makedirs(self.rig.path("home/.ssh"), exist_ok=True)
        with open(self.rig.path("home/.ssh/authorized_keys"), "w") as f:
            f.write("ssh-ed25519 AAAA test\n")  # a computer gets in: the pad begins with the new PIN
        self.group("lock")
        change, remove = RIGHT - 224, RIGHT - 72
        ground = self.shown(change, PIN - 40)
        self.wait_colour(ground, change - 60, PIN, "one button")
        self.tap(remove, PIN)  # so far that one is there to set it
        self.pad(*digits, *digits)
        self.assertTrue(os.path.exists(pin))
        self.wait_colour(TILE, change - 60, PIN, "two of them")
        self.tap(change, PIN)
        self.pad("key:cancel")
        self.assertTrue(os.path.exists(pin))
        self.tap(remove, PIN)
        self.pad(*digits)
        until(lambda: not os.path.exists(pin), "the PIN to go")
        self.wait_colour(ground, change - 60, PIN, "one button")

    def test_22_how_long_after_it_is_taken_off(self):
        """As long as nothing has said whether the headset is worn, this is grey and cannot be clicked."""
        chosen = lambda k: (RIGHT - 292 + 72 * k + 36, TAKEN_OFF - 18)
        before = self.saved()["lock_after"]
        self.assertEqual(before, "5")
        self.group("lock")
        self.assertNotEqual(self.window()(*chosen(1)), ACCENT)
        self.choose(TAKEN_OFF, 2, 4)
        time.sleep(1.5)
        self.assertEqual(self.saved()["lock_after"], before)
        ctl("worn", "on")
        self.test_90_closing()
        self.open()
        self.group("lock")
        self.wait_colour(ACCENT, *chosen(1), "5 seconds")
        for k, value in (2, "60"), (3, "300"), (0, "0"), (1, "5"):
            self.choose(TAKEN_OFF, k, 4)
            until(lambda: self.saved()["lock_after"] == value, value + " in the file")
            self.wait_colour(ACCENT, *chosen(k), value)

    def test_30_the_shell_is_not_there(self):
        self.group("interaction")
        self.wait_colour(ACCENT, RIGHT - 296 + 4 + 144, SECOND - 18, "standard")
        self.rig.kill("shell")
        self.choose(SECOND, 2, 3)
        until(lambda: self.message() == "no answer", "the line that says so")
        time.sleep(4.5)  # it does not go before the shell is there again, as others do
        self.assertEqual(self.message(), "no answer")
        self.rig.start("shell", SHELL)
        until(lambda: seen("bar:" + self.win), "the shell")
        until(lambda: not self.message(), "the line to go by itself")
        self.assertEqual(self.saved()["pinch"], "standard")
        self.group("interaction")
        self.wait_colour(ACCENT, RIGHT - 296 + 4 + 144, SECOND - 18, "standard")
        self.choose(SECOND, 2, 3)
        until(lambda: self.saved()["pinch"] == "firm", "the file")
        self.choose(SECOND, 1, 3)
        until(lambda: self.saved()["pinch"] == "standard", "the file")

    def test_40_narrow(self):
        """A corner of the window is pulled in: the list of the groups has only its pictures, and still works"""
        x, y, w, h = where(self.win)
        self.drag(x + w / 2 + 8, y + h / 2 + 8, x + w * 0.18, y + h / 2)
        until(lambda: seen(self.win)["w"] < 900, "the smaller window")
        time.sleep(0.5)
        n = seen(self.win)
        each = min(52, max(48, (n["h"] - 32) / len(GROUPS)))
        self.tap(40, 20 + 7 * each + each / 2)
        self.wait_colour(TILE, 20, 20 + 7 * each + each / 2, "storage")
        self.tap(40, 20 + each / 2)
        self.wait_colour(TILE, 20, 20 + each / 2, "general")

    def test_90_closing(self):
        win = self.win
        self.click("bar:" + win, "close")
        until(lambda: win not in nodes(), "the window to go")
        until(lambda: not self.programs(), "the program to end")

    def programs(self):
        """The settings applications of this session. Another one on the same machine has another home."""
        def ours(pid):
            try:
                with open("/proc/%s/environ" % pid, "rb") as f:
                    return ("HOME=" + self.rig.path("home")).encode() in f.read().split(b"\0")
            except OSError:
                return False
        found = subprocess.run(["pgrep", "-f", "psl-shell --settings"], stdout=subprocess.PIPE, text=True).stdout
        return [pid for pid in found.split() if ours(pid)]


if __name__ == "__main__":
    unittest.main()
