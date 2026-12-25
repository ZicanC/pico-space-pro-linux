# SPDX-License-Identifier: BSL-1.0
"""The settings application (src/psl-shell/prefs.c, docs/05-shell.md 9.9) on the real desktop of test_view.py: it is opened,
clicked and scrolled with the mouse, and what it changes has to arrive in the shell, in its file and in the space. Three
minutes.

    python3 -B test_prefs.py [-v] [name of a test]
"""
import contextlib, itertools, json, os, re, shutil, signal, subprocess, time, unittest, unittest.mock

from test_view import SHELL, Session, ctl, nodes, seen, until, where

APP = "psl-settings"
PLATE, TILE, HOT, ACCENT, RING = (0x14, 0x20, 0x1F), (0x2A, 0x3B, 0x38), (0x3D, 0x52, 0x4E), (0x1F, 0x5F, 0xBF), (0x3D, 0x86, 0xF5)


def over(front, k, behind):
    return tuple(round(k * a + (1 - k) * b) for a, b in zip(front, behind))


def near(a, b, delta=2):
    return max(abs(x - y) for x, y in zip(a, b)) <= delta


GROUND = over(TILE, 0.6, PLATE)  # a card
LINE = over((255, 255, 255), 0.14, GROUND)  # between two lines of it
MESSAGES = {"for a moment": HOT, "no answer": over((0xE0, 0xA0, 0x30), 0.25, PLATE)}

# What 9.9 says in numbers, for a window of 900 x 600. The list and a group that has been chosen begin at TOP.
TOP, LEFT, RIGHT, PAD = 96, 288, 852, 16
PARTS = ("network",), ("interaction", "keyboard"), ("windows",), ("general", "notifications", "sound", "apps", "lock"), ("storage", "about")
GROUPS = tuple(itertools.chain(*PARTS))
ROW = {name: TOP + 52 * GROUPS.index(name) + 12 * k for k, part in enumerate(PARTS) for name in part}  # 48 high, 4 or 16 between
# How high the lines of the groups are, card by card: 72 with only a name, 86 with a line of words below it, 104 with two. A
# number alone: so much more room between two cards. What depends on the machine is not here.
CARDS = {
    "network": [(86,), (72, 72)],
    "interaction": [(104, 104, 104)],
    "keyboard": [(104, 104), 44, 7 * (72,), 4 * (72,), 3 * (72,), 4 * (72,)],
    "windows": [(86 + 2 * 140, 104, 86), (104, 86), (104,)],
    "general": [(104,), (86, 86)],
    "notifications": [(104,)],
    "apps": [32, 24 * (72,)],  # the names of the columns come first
    "lock": [(104, 104)],
    "about": [5 * (72,), (104,)],
}
WIDTH = {2: 216, 3: 272, 4: 296}  # of a control with so many values; a slider is as wide as the one with three
SWITCH, BUTTON, BESIDE = RIGHT - PAD - 36, RIGHT - PAD - 56, RIGHT - PAD - 56 - 120  # the middle of a switch, a button, a second one
CARD = {name: (387.3 + 182.7 * (k % 3), 229 + 140 * (k // 3)) for k, name in enumerate(("lake", "clouds", "night", "studio", "none"))}
IMMERSION = 514  # the line below the cards
MESSAGE = 822, 556  # in the line at the bottom, behind the words


def lines(group):
    """Of a group that has been chosen: where its lines begin, how high they are, and whether they are the first of a card"""
    y = TOP
    for card in CARDS[group]:
        if isinstance(card, int):
            y += card
            continue
        for k, h in enumerate(card):
            yield y, h, k == 0
            y += h
        y += PAD


class Settings(Session):

    def setUp(self):
        super().setUp()
        self.size = 900, 600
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

    def wheel(self, x, y, up, times):
        """The wheel is turned over this place"""
        self.go(*self.at(x, y))
        time.sleep(0.25)
        for _ in range(times):
            self.mouse.wheel(up)
            time.sleep(0.1)
        time.sleep(0.4)

    def window(self):
        """The window itself, not how it looks in the space: a function that gives the colour of a pixel"""
        path = self.rig.path("window.ppm")
        self.assertTrue(ctl("dump", self.win, path).startswith("OK"))
        with open(path, "rb") as f:
            self.assertEqual(f.readline(), b"P6\n")
            w, h = map(int, f.readline().split())
            f.readline()
            pixels = f.read()
        self.assertEqual(w * self.size[1], h * self.size[0])

        def colour(x, y):
            at = 3 * (int(y * h / self.size[1]) * w + int(x * w / self.size[0]))
            return tuple(pixels[at:at + 3])
        return colour

    def shown(self, x, y):
        return self.colour(self.picture(), *self.at(x, y))

    def wait_colour(self, want, x, y, what):
        until(lambda: near(self.shown(x, y), want, 8), "%s: %s at %g,%g" % (what, want, x, y), 5)

    def list(self):
        """How far the list of the groups has been moved up, and which of them is marked (None: it cannot be seen). Where the
        lines are is seen by the round grounds of their signs."""
        colour, h = self.window(), self.size[1]
        signs = []
        for y in range(TOP, h):
            if near(colour(37, y + 0.5), HOT):
                if signs and signs[-1][1] == y:
                    signs[-1][1] = y + 1
                else:
                    signs.append([y, y + 1])
        middles = [(a + b) / 2 for a, b in signs if b - a > 18]  # the others can only be seen in part
        self.assertGreater(len(middles), 5)
        for i in range(len(GROUPS) - len(middles) + 1):
            moved = ROW[GROUPS[i]] + 24 - middles[0]
            if all(abs(ROW[name] + 24 - moved - y) < 1 for name, y in zip(GROUPS[i:], middles)):
                marked = [name for name in GROUPS if TOP < ROW[name] + 24 - moved < h and near(colour(206, ROW[name] + 24 - moved), TILE)]
                self.assertLess(len(marked), 2)
                return moved, marked[0] if marked else None
        self.fail("the lines of the list are not where they belong: %s" % middles)

    def group(self, name):
        """A click at its line, which is brought into the window first"""
        def there():
            y = ROW[name] + 24 - self.list()[0]
            return TOP + 22 < y < self.size[1] - 22 and y
        if not there():
            self.wheel(120, 340, -1 if ROW[name] > 340 else 1, 4)
        self.tap(150, until(there, name + " in the list"))
        until(lambda: self.list()[1] == name, name)

    def wrong(self, group, up=0):
        """What of the cards of a group is not where it belongs, as far as it is in the window. The page has been moved up by so
        much since the group was chosen."""
        colour, found = self.window(), []

        def look(what, want, *places):
            found.extend("%s at %g,%g: %s" % (what, x, y, colour(x, y)) for x, y in places if TOP < y < 600 and not near(colour(x, y), want))
        for y, h, first in lines(group):
            y -= up
            if first:
                look("above a card", PLATE, (570, y - 1))
            else:
                look("the line", LINE, (LEFT + 1, y + 0.5), (570, y + 0.5), (RIGHT - 1, y + 0.5))
                look("above the line", GROUND, (570, y - 1))
            look("below the edge", GROUND, (570, y + 1.5))
            look("beside a card", PLATE, (LEFT - 1, y + h / 2), (RIGHT + 1, y + h / 2))
            look("the end of a card", GROUND, (LEFT + 1, y + h / 2), (RIGHT - 1, y + h / 2))
        look("below the last card", PLATE, (570, y + h + 1))
        return found

    def stands(self, group, up=0):
        """The page comes to stand there."""
        with contextlib.suppress(AssertionError):
            until(lambda: not self.wrong(group, up), "", 5)
        self.assertEqual(self.wrong(group, up), [], "%s, %g further down" % (group, up))

    def line(self, group, k):
        """The middle of a line of a group. The group is chosen for it, and the page is moved when the line is below the window."""
        self.group(group)
        (y, h, _), up = list(lines(group))[k], 0
        while y + h - up > 600:
            self.keyboard.press("pagedown")
            up += 480
        if group == "apps":  # it is not known here how many there are
            time.sleep(0.5)
        else:
            self.stands(group, up)
        return y + h / 2 - up

    def value(self, k, n):
        """The middle of value k of n"""
        return RIGHT - PAD - WIDTH[n] + 4 + (WIDTH[n] - 8) / n * (k + 0.5)

    def choose(self, line, k, n):
        self.tap(self.value(k, n), line)

    def slider(self, value):
        return RIGHT - PAD - WIDTH[3] + 28 + 216 * value

    def scenery(self):
        """What the window shows as chosen, and how far the slider below is open"""
        colour = self.window()
        ring = [name for name, (x, y) in CARD.items() if colour(x - 83.3 - 4.5, y) == RING]
        blue = [x for x in range(int(self.slider(0)) + 24, RIGHT - PAD) if colour(x + 0.5, IMMERSION) == ACCENT]
        return ring, round(len(blue) / 216, 2)

    def words(self, x0, y0, x1, y1):
        """The pixels of words there"""
        colour = self.window()
        return {(x, y) for x in range(x0, x1) for y in range(y0, y1) if max(colour(x + 0.5, y + 0.5)) > 0x80}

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

    def title(self, kind=None):
        """What the compositor has as the title of the window. kind: the name of what it is in"""
        def look(n, name):
            if n.get("app_id") == APP:
                return name or n["name"]
            return next((found for i in n["nodes"] + n["floating_nodes"] if (found := look(i, i["name"] if i["type"] == kind else name))), None)
        return look(json.loads(subprocess.run(["swaymsg", "-r", "-t", "get_tree"], stdout=subprocess.PIPE, text=True).stdout), None)

    def test_05_the_places(self):
        """Titles, list, cards and lines of the groups are where 9.9 says"""
        n = seen(self.win)
        self.assertEqual((n["w"], n["h"]), (900, 600))
        self.assertEqual(self.list(), (0, "network"))
        colour = self.window()
        for what, x0, x1, left, middle in ("Settings", 0, 240, 32, None), ("Wi-Fi", 250, 890, None, 570):
            xs, ys = zip(*self.words(x0, 10, x1, 90))
            self.assertGreater(min(ys), 30, what)
            self.assertLess(max(ys), 66, what)
            if left:
                self.assertAlmostEqual(min(xs), left, delta=3, msg=what)
            if middle:
                self.assertAlmostEqual((min(xs) + max(xs)) / 2, middle, delta=2, msg=what)
        self.assertAlmostEqual(min(x for x, _ in self.words(64, 170, 210, 200)), 76, delta=3, msg="the words of a line")
        for want, places in (TILE, ((25, 120), (214, 120), (120, 97), (120, 143), (33, 105))), (PLATE, ((22, 120), (218, 120), (120, 94), (120, 146), (28, 100))):
            for x, y in places:  # its two ends are round
                self.assertTrue(near(colour(x, y), want), "the ground of the line that is chosen at %d,%d: %s" % (x, y, colour(x, y)))
        between = {colour(x, y) for x in range(244, 286) for y in range(600)}
        self.assertTrue(all(near(c, PLATE) for c in between), "something is between the list and the page: %s" % between)
        for group in GROUPS:
            if group in CARDS and group != "apps":
                self.line(group, 0)
                y, h, _ = list(lines(group))[-1]
                for up in range(480, y + h - 500, 480):
                    self.keyboard.press("pagedown")
                    self.stands(group, up)

    def test_06_the_list(self):
        """It is longer than the window: the wheel and a pull move it, and it follows the page by itself."""
        more = ROW["about"] + 52 - 600
        arrows = lambda: tuple(bool(self.words(224, y, 240, y + 16)) for y in (96, 580))
        self.group("interaction")
        self.group("network")
        self.assertEqual((self.list()[0], arrows()), (0, (False, True)))
        self.wheel(120, 340, -1, 5)
        self.assertEqual((self.list(), arrows()), ((more, None), (True, False)))
        self.stands("network")
        self.drag(*self.at(120, 200), *self.at(120, 260))
        time.sleep(0.5)
        self.assertAlmostEqual(self.list()[0], more - 60, delta=12)
        self.assertEqual(arrows(), (True, True))
        self.stands("network")
        before, n = self.list()[0], len(self.events())
        self.drag(*self.at(120, 200), *self.at(120, 275), hold=1)  # as a pointer: the first bit, which tells it from a click, does not count
        time.sleep(0.5)
        way = [e["dy"] for e in self.events(n) if e["type"] == "drag" and e["dy"]]  # begins with what a hand of 15 mm makes of it: 40 or more
        self.assertGreater(way[-1] - way[0], 12)
        self.assertAlmostEqual(self.list()[0], before - (way[-1] - way[0]), delta=1.5)
        self.keyboard.press("end")
        until(lambda: self.list() == (more, "about"), "the end of the list")
        self.stands("about")
        self.keyboard.press("home")
        until(lambda: self.list() == (0, "network"), "its beginning")
        self.stands("network")
        for name in GROUPS:
            self.group(name)
            y = ROW[name] - self.list()[0]
            self.assertTrue(TOP <= y <= 600 - 48, "%s is at %g" % (name, y))

    def test_07_the_title(self):
        """It is the name of the group on top, however that has come there."""
        words = lambda: frozenset(self.words(250, 24, 890, 72))
        names = {}
        for name in GROUPS:
            self.group(name)
            names[name] = words()
        self.assertEqual(len(set(names.values())), len(GROUPS))
        self.group("general")
        self.keyboard.press("up")  # 88 further up is the end of the group before
        until(lambda: self.list()[1] == "windows", "the group before")
        self.assertEqual(words(), names["windows"])
        self.keyboard.press("down")
        until(lambda: self.list()[1] == "general", "the group")
        self.stands("general")
        self.keyboard.press("home")
        until(lambda: self.list()[1] == "network", "the beginning")
        been = ["network"]
        while been[-1] != "about" and len(been) < 120:  # there may be many applications
            self.keyboard.press("down")
            time.sleep(0.1)
            been.append(self.list()[1])
            self.assertEqual(words(), names[been[-1]], been[-1])
        self.assertEqual([name for name, _ in itertools.groupby(been)], list(GROUPS))

    def ask(self, text, seconds=0):
        """As somebody does who opens the settings at a group, so many seconds ago"""
        self.rig.write("rt/psl-desktop/new", text)
        os.utime(self.rig.path("rt/psl-desktop/new"), (time.time() - seconds,) * 2)
        os.replace(self.rig.path("rt/psl-desktop/new"), self.page)

    @property
    def page(self):
        return self.rig.path("rt/psl-desktop/settings-page")

    def test_08_opened_at_a_group(self):
        """The name of the group is in a file. It is read at the start and when it comes while the window is there."""
        self.group("general")
        for text, group in ("keyboard\n", "keyboard"), ("about", "about"), ("nonsense", "about"), ("", "about"), ("network", "network"):
            self.ask(text)
            until(lambda: not os.path.exists(self.page), "the file to go")
            until(lambda: self.list()[1] == group, "%s after %r" % (group, text))
            time.sleep(0.3)
            self.assertEqual(self.list()[1], group)
            self.stands(group)
        for text, seconds, group in ("notifications", 0, "notifications"), ("notifications", 70, "network"), ("nonsense", 0, "network"):
            self.test_90_closing()
            self.ask(text, seconds)
            self.open()
            until(lambda: not os.path.exists(self.page), "the file to go")
            self.assertEqual(self.list()[1], group, "%r, %d seconds old" % (text, seconds))
            self.stands(group)

    def test_10_window_size(self):
        line = self.line("windows", 3)
        self.wait_colour(ACCENT, self.value(0, 3), line - 18, "large is chosen")
        wide = where(self.win)[2]
        self.choose(line, 2, 3)
        until(lambda: where(self.win)[2] < wide * 0.9, "the windows to become smaller")
        until(lambda: self.saved().get("window_size") == "small", "the file")
        self.wait_colour(ACCENT, self.value(2, 3), line - 18, "small is chosen")
        self.assertEqual((seen(self.win)["w"], seen(self.win)["h"]), (900, 600))
        self.choose(line, 0, 3)
        until(lambda: abs(where(self.win)[2] - wide) < 2, "the windows to become large again")
        until(lambda: self.saved().get("window_size") == "large", "the file")

    def immersion(self):
        return float(self.saved()["immersion"])

    def test_11_immersion(self):
        """A slider can be clicked, pulled at once (that arrives as scrolling), and held first and then pulled"""
        self.group("windows")
        x0, y = self.at(self.slider(0), IMMERSION)
        x1, _ = self.at(self.slider(0.75), IMMERSION)
        self.drag(x0, y, x1, y)
        until(lambda: abs(self.immersion() - 0.75) < 0.05, "0.75 in the file")
        self.tap(self.slider(0), IMMERSION)
        until(lambda: self.immersion() == 0, "0 in the file")
        self.drag(x0, y, x1, y, hold=0.8)
        until(lambda: abs(self.immersion() - 0.75) < 0.03, "0.75 in the file")
        self.tap(self.slider(0.25), IMMERSION)
        until(lambda: abs(self.immersion() - 0.25) < 0.02, "0.25 in the file")
        self.tap(self.slider(0), IMMERSION)
        until(lambda: self.immersion() == 0, "0 in the file")

    def test_12_language(self):
        """What is above becomes higher or lower with other words. The page stands where it was."""
        self.assertEqual(self.title(), "Settings")
        line = self.line("general", 0)
        self.choose(line, 1, 3)
        until(lambda: self.saved().get("language") == "zh", "the file")
        self.wait_colour(ACCENT, self.value(1, 3), line - 18, "Chinese is chosen")
        if subprocess.run(["fc-list", ":lang=zh"], stdout=subprocess.PIPE).stdout:  # without a font it stays English
            until(lambda: self.title() == "设置", "the title")
        self.stands("general")
        self.choose(line, 2, 3)
        until(lambda: self.saved().get("language") == "en", "the file")
        until(lambda: self.title() == "Settings", "the title")
        self.stands("general")

    def cancel(self, panel, button):
        """What the shell shows in front of the user goes, and the window is there as before"""
        until(lambda: seen(panel) and nodes()["cursor"]["wanted"] == (panel == "setup"), panel)  # there the head points
        ctl("view", "tap", panel, button)
        until(lambda: not seen(panel) and seen(self.win), "the window")
        ctl("view", "look", 0, 0)

    def test_12a_the_first_use_and_the_lessons(self):
        self.tap(BUTTON, self.line("general", 1))
        self.cancel("setup", "cancel")
        self.tap(BUTTON, self.line("general", 2))
        self.cancel("lesson", "stop")

    def test_12b_the_calibration(self):
        """Until the eyes are calibrated there is one button; then one to do it again, and one to be without it"""
        line = self.line("interaction", 2)
        two = lambda: self.two_buttons(line)
        until(lambda: not two(), "one button")
        self.tap(BUTTON, line)
        self.cancel("setup", "cancel")
        ctl("shell", "set eyes -3,0,0,2,0,0")
        until(two, "the second button")
        self.tap(BESIDE, line)
        self.cancel("setup", "cancel")
        self.assertEqual(self.saved()["eyes"], "-3,0,0,2,0,0")
        self.tap(BUTTON, line)
        until(lambda: not self.saved().get("eyes"), "the file without them")
        until(lambda: not two(), "one button")

    def two_buttons(self, line):
        """Beside the name, where a single one leaves room for words"""
        return near(self.window()(BESIDE - 20, line - 20), TILE)

    def test_13_what_is_changed_elsewhere_is_seen_here(self):
        line = self.line("notifications", 0)
        self.wait_colour(TILE, SWITCH + 24, line, "off")
        self.assertTrue(ctl("shell", "set dnd 1").startswith("OK"))
        self.wait_colour(ACCENT, SWITCH - 24, line, "on")
        self.tap(SWITCH, line)
        until(lambda: self.saved().get("dnd") == "0", "the file")
        self.wait_colour(TILE, SWITCH + 24, line, "off")

    LIBRARY, DOCK = 608, 704  # the middle of the switches of an application

    def test_14_the_applications(self):
        """The dock has the application of the test view, and what is running"""
        order = [n[4:] for n in self.regions("library", "app:")]
        self.assertIn(APP, order)
        line = self.line("apps", order.index("psl-probe"))
        self.assertIn("app:psl-probe", self.regions("dock", "app:"))
        self.tap(self.DOCK, line)
        until(lambda: "app:psl-probe" not in self.regions("dock", "app:"), "the dock without it")
        until(lambda: self.saved().get("dock") == "", "the file")
        self.tap(self.DOCK, line)
        until(lambda: "app:psl-probe" in self.regions("dock", "app:"), "the dock with it")
        self.tap(self.LIBRARY, line)
        until(lambda: self.saved().get("hidden") == "psl-probe", "the file")
        self.assertNotIn("app:psl-probe", self.regions("library", "app:"))
        self.tap(self.LIBRARY, line)
        until(lambda: self.saved().get("hidden") == "", "the file")

    def test_14a_a_name_with_blanks(self):
        """The file of an application can have any name. It is in the lists then, also when something else in them is changed."""
        path = "home/.local/share/applications/My  Game.desktop"
        self.rig.write(path, "[Desktop Entry]\nType=Application\nName=My Game\nExec=true\n")
        self.addCleanup(os.remove, self.rig.path(path))
        until(lambda: "app:My  Game" in self.regions("library", "app:"), "the new application")
        time.sleep(0.5)
        order = [n[4:] for n in self.regions("library", "app:")]
        for name, dock in (("My  Game", "psl-probe,My  Game"), ("psl-probe", "My  Game"), ("psl-probe", "My  Game,psl-probe"),
                           ("My  Game", "psl-probe")):
            self.tap(self.DOCK, self.line("apps", order.index(name)))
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
        self.tap(self.slider(0.75), IMMERSION)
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
        for group, k, key, values in ("windows", 5, "picture", ("window", "view")), ("keyboard", 1, "typing", ("auto", "zh", "en")):
            line, n = self.line(group, k), len(values)
            for i in *range(1, n), 0:
                self.choose(line, i, n)
                until(lambda: self.saved()[key] == values[i], "%s=%s in the file" % (key, values[i]))
                self.wait_colour(ACCENT, self.value(i, n), line - 18, values[i])

    def test_17_scenery_that_cannot_be_drawn(self):
        """The line above the cards says so, and what is chosen all the same does not make the room dark"""
        above = lambda: self.words(304, 138, 836, 162)
        self.group("windows")
        usual = above()
        self.assertGreater(len(usual), 100)
        with self.told("can=cpu scenery=none"):
            self.group("windows")
            until(lambda: above() != usual, "other words")
            with self.frozen("shell"):
                self.tap(*CARD["lake"])
                until(lambda: self.scenery() == (["lake"], 0), "the ring, and no immersion")
                self.tap(*CARD["none"])
                until(lambda: self.scenery() == (["none"], 0), "the ring, and no immersion")

    def test_18_getting_ready(self):
        """The picture of a scenery is computed first. Until it is there, "Preparing" is below its card, not its name."""
        def words():
            x, y = map(int, CARD["lake"])
            return self.words(x - 83, y + 53, x + 83, y + 76)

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
        self.system({"net/wlan0/wireless/x": "", "net/wlan0/operstate": "up\n", "net/wlan0/flags": "0x1003\n",
                     "rfkill/rfkill0/type": "wlan\n", "rfkill/rfkill0/soft": "0\n", "rfkill/rfkill0/hard": "0\n"})
        with self.another(PSL_SHELL_SYSROOT=self.rig.path("root")):
            line = TOP + 104 / 2  # there are two lines of words
            self.assertIsNone(self.message())
            self.assertNotEqual(self.window()(SWITCH - 24, line), ACCENT, "it looks as if it could be switched")
            self.tap(SWITCH, line)
            until(lambda: self.message() == "for a moment", "the reason")
            self.group("windows")
            self.tap(self.slider(0.5), IMMERSION + 20)  # its lower part is under the line
            self.assertEqual(self.message(), "for a moment", "it is gone too early for this test")
            until(lambda: not self.message(), "the end of it")
            time.sleep(1.2)
            self.assertEqual(self.immersion(), 0)
            for value in 0.5, 0:
                self.tap(self.slider(value), IMMERSION + 20)
                until(lambda: abs(self.immersion() - value) < 0.02, "%g in the file" % value)

    def test_19a_the_brightness(self):
        """A display that lets itself be made brighter has a slider for that, below the one for the immersion."""
        self.system({"backlight/panel/max_brightness": "200\n", "backlight/panel/brightness": "100\n"})

        def bright():
            with open(self.rig.path("root/sys/class/backlight/panel/brightness")) as f:
                return int(f.read() or 0)
        with self.another(PSL_SHELL_SYSROOT=self.rig.path("root")):
            self.group("windows")
            self.keyboard.press("pagedown")
            line = 96 + 366 + 104 + 36 - 480  # a name alone
            until(lambda: self.window()(self.slider(0.45), line) == ACCENT != self.window()(self.slider(0.7), line), "half of it")
            self.tap(self.slider(1.04), line)  # a little to the right of the end: a pixel before it is not all of it yet
            until(lambda: bright() == 200, "the display to become brighter")
            self.tap(self.slider(0.25), line)
            until(lambda: abs(bright() - 50) < 5, "the display to become darker")

    def test_19b_how_large_the_logs_are(self):
        """In the units of the sizes above them, whatever journalctl says it in"""
        os.makedirs(self.rig.path("bin"), exist_ok=True)
        self.addCleanup(shutil.rmtree, self.rig.path("bin"))
        own_disk = os.stat("/home").st_dev != os.stat("/").st_dev  # there is a line for it as well
        y, shown = TOP + 86 * (2 if own_disk else 1), []

        def look():
            """What is written in the line, once the page stands still"""
            before = self.words(RIGHT - 200, y, RIGHT, y + 72)
            time.sleep(0.4)
            return before if before == self.words(RIGHT - 200, y, RIGHT, y + 72) else None
        for size in "1.5G", "1536.0M", "16.0M":
            self.rig.write("bin/journalctl", "#!/bin/sh\necho Archived and active journals take up %s in the file system.\n" % size)
            os.chmod(self.rig.path("bin/journalctl"), 0o755)
            if not seen(self.win):
                self.open()  # it is there when another one takes its place
            with self.another(PATH=self.rig.path("bin") + ":" + os.environ["PATH"]):
                self.group("storage")
                shown.append(until(look, size))
        self.assertEqual(shown[0], shown[1])
        self.assertNotEqual(shown[0], shown[2])

    def system(self, files):
        """What a system says that is not this one. For another()"""
        for name, text in files.items():
            os.makedirs(os.path.dirname(self.rig.path("root/sys/class/" + name)), exist_ok=True)
            self.rig.write("root/sys/class/" + name, text)
        self.addCleanup(shutil.rmtree, self.rig.path("root"))

    def message(self):
        """Which kind of line stands at the bottom of the window"""
        colour = self.window()(*MESSAGE)
        return next((kind for kind, c in MESSAGES.items() if near(colour, c)), None)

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
        self.wheel(570, 400, -1, 6)
        below = GROUPS.index(self.list()[1])
        self.assertGreater(below, GROUPS.index("general"))
        self.wheel(570, 400, 1, 6)
        self.assertLess(GROUPS.index(self.list()[1]), below)
        for key, group, up in ("home", "network", 0), ("down", "network", 88), ("up", "network", 0), ("end", "about", 0), ("home", "network", 0):
            self.keyboard.press(key)
            until(lambda: self.list()[1] == group, group)
            self.stands(group, up)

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
        line = self.line("lock", 0)
        self.assertFalse(self.two_buttons(line))
        self.tap(BUTTON, line)  # so far that one is there to set it
        self.pad(*digits, *digits)
        self.assertTrue(os.path.exists(pin))
        until(lambda: self.two_buttons(line), "two of them")
        self.tap(BESIDE, line)
        self.pad("key:cancel")
        self.assertTrue(os.path.exists(pin))
        self.tap(BUTTON, line)
        self.pad(*digits)
        until(lambda: not os.path.exists(pin), "the PIN to go")
        until(lambda: not self.two_buttons(line), "one button")

    def test_22_how_long_after_it_is_taken_off(self):
        """As long as nothing has said whether the headset is worn, this is grey and cannot be clicked."""
        before = self.saved()["lock_after"]
        self.assertEqual(before, "5")
        line = self.line("lock", 1)
        self.assertNotEqual(self.window()(self.value(1, 4), line - 18), ACCENT)
        self.choose(line, 2, 4)
        time.sleep(1.5)
        self.assertEqual(self.saved()["lock_after"], before)
        ctl("worn", "on")
        self.test_90_closing()
        self.open()
        line = self.line("lock", 1)
        self.wait_colour(ACCENT, self.value(1, 4), line - 18, "5 seconds")
        for k, value in (2, "60"), (3, "300"), (0, "0"), (1, "5"):
            self.choose(line, k, 4)
            until(lambda: self.saved()["lock_after"] == value, value + " in the file")
            self.wait_colour(ACCENT, self.value(k, 4), line - 18, value)

    def test_30_the_shell_is_not_there(self):
        line = self.line("interaction", 1)
        self.wait_colour(ACCENT, self.value(1, 3), line - 18, "standard")
        self.rig.kill("shell")
        self.choose(line, 2, 3)
        until(lambda: self.message() == "no answer", "the line that says so")
        time.sleep(4.5)  # it does not go before the shell is there again, as others do
        self.assertEqual(self.message(), "no answer")
        self.rig.start("shell", SHELL)
        until(lambda: seen("bar:" + self.win), "the shell")
        until(lambda: not self.message(), "the line to go by itself")
        self.assertEqual(self.saved()["pinch"], "standard")
        line = self.line("interaction", 1)
        self.wait_colour(ACCENT, self.value(1, 3), line - 18, "standard")
        self.choose(line, 2, 3)
        until(lambda: self.saved()["pinch"] == "firm", "the file")
        self.choose(line, 1, 3)
        until(lambda: self.saved()["pinch"] == "standard", "the file")

    def resize(self, w, h):
        """As when nothing holds the size of the window"""
        subprocess.run(["swaymsg", "output", self.title("output"), "mode", "%dx%d" % (w, h)], stdout=subprocess.DEVNULL, check=True)
        self.size = w, h

        def there():
            with contextlib.suppress(AssertionError):
                return (seen(self.win)["w"], seen(self.win)["h"]) == (w, h) and self.window()
        until(there, "the other size")

    def test_40_a_narrow_window(self):
        """The names of the groups are still there. The controls are below their words, where they can be clicked."""
        self.addCleanup(self.resize, 900, 600)
        self.resize(600, 640)
        self.group("interaction")
        for name in GROUPS[:9]:
            self.assertTrue(self.words(66, ROW[name] + 12, 200, ROW[name] + 36), name)
        left, firm = 240 + 16 + PAD, TOP + 2 * (104 + 64) - PAD - 28  # the second line of the only card, two lines of words in each
        for k, value in (2, "firm"), (1, "standard"):
            self.tap(left + 4 + 88 * (k + 0.5), firm)
            until(lambda: self.saved()["pinch"] == value, value + " in the file")
        self.group("about")
        colour = self.window()
        self.assertTrue(near(colour(258, TOP + 36), GROUND) and near(colour(582, TOP + 36), GROUND) and near(colour(590, TOP + 36), PLATE))

    def test_90_closing(self):
        win = self.win
        self.click("bar:" + win, "close")
        until(lambda: win not in nodes(), "the window to go")
        until(lambda: not self.programs(), "the program to end")

    def programs(self):
        """The settings applications of this session"""
        return self.ours("psl-shell --settings")


if __name__ == "__main__":
    unittest.main()
