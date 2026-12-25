# SPDX-License-Identifier: BSL-1.0
"""psl-shell: the first use, the calibration of the eyes, the card that offers it, and the lessons. fakespaced.py stands in for
psl-spaced: it says what came of a pinch at a point (pinch()) and what the data of the eyes are like (eyes_are()).

    PSL_SHELL=/path/to/psl-shell PSL_SHELL_DATA=.../src/psl-shell python3 -B test_setup.py [-v] [name of a test]

Which page is there is told by its title: it looks as in the pictures that `psl-shell --shots` makes of all pages.
Contract: desktop/docs/05-shell.md 4.6, 6.2, 6.8, 6.10, 9.13, 9.14.
"""
import contextlib, ctypes, functools, operator, os, re, shutil, signal, subprocess, sys, tempfile, time, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_panels import EXE, Case, Machine

RING, AMBER = (0x3D, 0x86, 0xF5), (0xE0, 0xA0, 0x30)
DOTS = [(380, 280), (95, 92), (665, 92), (665, 468), (95, 468)]  # 9.13
SIX = "-1.5,0,0,2,0,0"  # what the stand-in finds out about the eyes
FURTHER = 280  # dp: further than the Chinese text for practising goes, and not to the end of the English one
BRIGHT = bytes(v > 128 for v in range(256))


def png(path):
    """(width, height, premultiplied BGRA bytes), as fakespaced has them of a panel"""
    c = ctypes.CDLL("libcairo.so.2")
    c.cairo_image_surface_create_from_png.restype = ctypes.c_void_p
    c.cairo_image_surface_get_data.restype = ctypes.c_void_p
    picture = ctypes.c_void_p(c.cairo_image_surface_create_from_png(path.encode()))
    w, h, line = (getattr(c, "cairo_image_surface_get_" + what)(picture) for what in ("width", "height", "stride"))
    data = ctypes.string_at(c.cairo_image_surface_get_data(picture), h * line)
    c.cairo_surface_destroy(picture)
    return w, h, b"".join(data[y * line:y * line + w * 4] for y in range(h))


@functools.lru_cache(None)
def pictures(language):
    """{name: picture} of everything that can be seen of the first use and the lessons"""
    with tempfile.TemporaryDirectory() as d:
        subprocess.run([EXE, "--shots", d, "setup", "lesson"], env=dict(os.environ, PSL_SHELL_LANGUAGE=language), check=True,
                       stdout=subprocess.DEVNULL)
        return {name[:-len(".png")]: png(os.path.join(d, name)) for name in os.listdir(d)}


def bright(picture, x0, y0, x1, y1):
    """Where this part of a picture (dp) is bright: there are letters"""
    w, _, px = picture
    return b"".join(px[(y * w + 2 * x0) * 4 + 2:(y * w + 2 * x1) * 4:4] for y in range(2 * y0, 2 * y1)).translate(BRIGHT)


def nearest(there, names, box):
    """Which of these pictures has the same in this place. names: {(language, name of the picture): what it is called here}"""
    now = bright(there, *box)
    off = {(k, called): sum(map(operator.ne, now, bright(pictures(k[0])[k[1]], *box))) for k, called in names.items()}
    best = min(off, key=off.get)
    return best[1] if off[best] < 8 else None


class Base(Case):
    """conf is what stands in /etc, eyes what psl-spaced says about them after a moment"""
    scale, conf, eyes = 2, "", {"seen": 1}

    def prepare(self):
        self.write("etc.conf", self.conf)
        self.env["PSL_SHELL_CONF"] = self.path("etc.conf")

    def setUp(self):
        super().setUp()
        if self.eyes:
            self.s.eyes_are(**self.eyes)

    def equal(self, get, want, timeout=20):
        """It becomes that. A picture is read while psl-shell draws it, and messages come later when the machine has much to do."""
        try:
            self.s.wait(lambda: get() == want, timeout)
        except AssertionError as e:
            raise AssertionError("%r instead of %r, %s" % (get(), want, e)) from None

    def tells(self, pointing, eyes):
        """What psl-spaced is to go by"""
        self.equal(lambda: (self.told("pointing"), self.told("eyes")), (pointing, eyes))

    def kept(self, key):
        """What the user's own file says, or None: as in /etc"""
        try:
            with open(os.path.join(self.s.env["XDG_CONFIG_HOME"], "psl-desktop/shell.conf")) as f:
                return dict(line.rstrip("\n").split("=", 1) for line in f if not line.startswith("#")).get(key)
        except FileNotFoundError:
            return None

    def told(self, key):
        """What psl-spaced goes by"""
        return self.s.settings.get(key)

    def kill(self):
        """psl-shell is killed and started again; psl-spaced goes on."""
        self.s.proc.kill()
        self.s.proc.wait()
        self.s.sock.close()
        self.s.errors.close()
        self.s.panels = {}
        self.s.told = {}
        self.s.start()

    @contextlib.contextmanager
    def at_once(self):
        """psl-shell gets all that is sent in here in the same moment"""
        self.s.proc.send_signal(signal.SIGSTOP)
        try:
            yield
        finally:
            self.s.proc.send_signal(signal.SIGCONT)

    def owned(self):
        """The notifications come to psl-shell"""
        def look():
            try:
                return "psl-shell" in self.bus.call("GetServerInformation")
            except RuntimeError:
                return False
        self.s.wait(look, text="the name on the bus")

    # ---- the first use

    TITLES = {(lang, "setup-" + picture): name + mark for lang, mark in (("en", ""), ("zh", " zh")) for picture, name in
              [(p, p) for p in ("language", "wear", "eyes", "good", "pinch", "scroll", "network", "end")] + [("bad-fit", "bad")]}

    def title(self):
        p = self.s.panels.get("setup")
        if not (p and p.shown):
            return None
        return "dots" if (p.w, p.h) == (760, 560) else nearest(self.s.pixels("setup"), self.TITLES, (100, 26, 540, 78))

    SIZES = {"go": (240, 80), "other": (240, 80), "zh": (240, 80), "en": (240, 80), "back": (56, 56), "cancel": (56, 56), "ring": (96, 96)}

    def page(self, name):
        self.equal(self.title, name)
        self.assertEqual(self.s.mode, "setup")
        p = self.s.panels["setup"]
        buttons = {r.name: (r.w, r.h) for r in p.regions.values() if r.kind == "button"}
        self.assertEqual((name == "dots" or (p.w, p.h) == (640, 420), buttons), (True, {n: self.SIZES[n] for n in buttons}))

    def numbered(self):
        """Whether the upper right corner says which page this is (9.13)"""
        return any(bright(self.s.pixels("setup"), 560, 42, 602, 62))

    def back(self):
        """To the first page, one after the other"""
        now = self.title()
        while now != "language":
            self.click("back")
            now = self.s.wait(lambda: self.title() not in (None, now) and self.title(), text="the page before %s" % now)

    def edge(self):
        """The button with the blue edge; there is only one"""
        p = self.s.panels["setup"]
        found = [r.name for r in p.regions.values() if r.kind == "button" and self.color("setup", r.mid[0], r.y + 2) == RING]
        return found[0] if len(found) == 1 else found

    def no_point(self):
        """Nothing is measured any more"""
        self.equal(lambda: self.s.point, None)

    def click(self, region):
        self.s.click("setup", region)

    def dots(self):
        """All five points, one after the other"""
        for n, at in enumerate(DOTS):
            self.s.wait(lambda: self.s.point, text="the point %d" % n)
            self.assertEqual(self.s.point, (n, "setup", *at))
            self.s.pinch()

    WAY = {"language": "en", "wear": "go", "eyes": "go", "dots": None, "good": "go", "pinch": "other", "scroll": "other", "end": "go"}

    def walk(self, to=None, start="language"):
        """From one page to another, the quickest way; without a page to the desktop"""
        names = list(self.WAY)
        for name in names[names.index(start):names.index(to) if to else None]:
            self.page(name)
            self.click(self.WAY[name]) if self.WAY[name] else self.dots()
        if to:
            self.page(to)

    def pointing_with(self):
        """What the first lesson speaks of"""
        names = {("en", "lesson-1"): "eyes", ("en", "lesson-1-head"): "head"}
        return nearest(self.s.pixels("lesson"), names, (28, 68, 332, 116))

    def desktop(self):
        self.s.wait(lambda: self.s.mode == "open", text="the desktop")
        self.s.wait_hidden("setup")
        self.s.wait_shown("dock")


class First(Base):
    begins, conf = "setup", "setup=1\n"

    def test_with_the_crown_alone(self):
        """Turning goes round all buttons of a page, pressing clicks the one with the blue edge."""
        self.page("language")
        self.equal(self.edge, "en")
        self.assertFalse(self.s.shown("dock") or self.s.shown("library"))
        crown = lambda *what: [self.s.action(w) for w in what]
        crown("next")
        self.equal(self.edge, "zh")
        crown("next", "choose")
        self.page("wear")
        for turn, now in ("next", "back"), ("next", "go"), ("previous", "back"):
            crown(turn)
            self.equal(self.edge, now)
        crown("choose")
        self.page("language")
        crown("choose")
        self.page("wear")
        crown("choose")
        self.page("eyes")
        self.equal(self.edge, "go")
        for now in "other", "back", "go":
            crown("next")
            self.equal(self.edge, now)
        crown("choose")
        self.page("dots")
        self.dots()  # the crown says the same as a pinch there (4.6)
        self.page("good")
        self.equal(self.edge, "go")
        crown("choose")
        self.page("pinch")
        for _ in range(3):
            self.equal(self.edge, "ring")
            crown("choose")
        self.page("scroll")
        self.equal(self.edge, "other")
        crown("choose")
        self.page("end")
        self.equal(self.edge, "go")
        self.s.pump(1.2)  # the file is written a second later
        self.assertIsNone(self.kept("setup"))
        crown("choose")
        self.desktop()
        self.s.wait_shown("library")

    def test_the_crown_and_the_power_panel(self):
        """The crown closes that panel, and chooses and presses nothing behind it (6.8)."""
        self.page("language")
        self.s.cmd("power")
        self.s.wait_shown("power")
        self.s.action("next")
        self.s.pump(0.2)
        self.equal(self.edge, "en")
        self.s.action("choose")
        self.s.wait_hidden("power")
        self.page("language")
        self.s.action("next")
        self.equal(self.edge, "zh")
        self.s.action("choose")
        self.page("wear zh")

    def test_by_pinching(self):
        """What the user sees and does, from the first page to the desktop, and what is kept of it."""
        self.page("language")
        self.equal(lambda: self.told("pointing"), "head")  # although the setting says the eyes: they are not calibrated
        self.click("en")
        self.page("wear")
        self.equal(lambda: self.kept("language"), "en")
        self.click("go")
        self.page("eyes")
        self.assertTrue(self.numbered())
        self.click("go")
        self.page("dots")
        self.dots()
        self.page("good")
        self.tells("eyes", SIX)
        self.click("go")
        self.page("pinch")
        places = []
        for left in 2, 1, 0:
            places.append(self.s.wait_region("setup", "ring").x)
            self.click("ring")
            if left:
                self.s.wait(lambda: self.s.panels["setup"].regions["ring"].x != places[-1], text="the next circle")
        self.assertEqual(len(set(places)), 3)
        self.page("scroll")
        self.assertNotIn("go", self.s.panels["setup"].regions)
        self.scroll("setup", "text", -90)
        self.assertNotIn("go", self.s.panels["setup"].regions)  # there is more of it
        for _ in range(10):
            if "go" not in self.s.panels["setup"].regions:
                self.scroll("setup", "text", -90)
        self.s.wait_region("setup", "go")
        self.assertNotIn("other", self.s.panels["setup"].regions)
        self.equal(self.edge, "go")
        self.click("go")
        self.page("end")
        self.assertIsNone(self.kept("setup"))
        self.click("go")
        self.desktop()
        self.assertEqual(self.kept("setup"), "0")  # at once: the battery may go
        self.s.wait_shown("library")
        self.tells("eyes", SIX)
        self.equal(lambda: self.kept("eyes"), SIX)
        self.assertFalse(self.s.shown("lesson"))

    def test_the_end_with_the_lessons(self):
        self.walk("end")
        self.click("other")
        self.desktop()
        self.s.wait_shown("lesson")
        self.s.pump(0.3)
        self.assertFalse(self.s.shown("library"))
        self.assertEqual(self.kept("setup"), "0")

    def test_back_from_every_page(self):
        self.page("language")
        self.assertNotIn("back", self.s.panels["setup"].regions)
        self.assertNotIn("cancel", self.s.panels["setup"].regions)
        self.walk("end")
        for name in "scroll", "pinch", "good", "eyes", "wear", "language":
            self.click("back")
            self.page(name)
        # It has been calibrated: that is kept when it is not done once more.
        self.walk("eyes")
        self.click("other")
        self.page("pinch")
        self.tells("eyes", SIX)

    def test_only_buttons_count(self):
        """A pinch beside the buttons does nothing, and neither does a button of the page before. The edge goes to what is
        pointed at, and stays there."""
        self.walk("wear")
        self.click("plate")
        self.s.send("click", ("id", "setup"), ("x", 5.0), ("y", 300.0), ("by", "head"))
        self.s.send("click", ("id", "setup"), ("region", "en"), ("x", 450.0), ("y", 300.0), ("by", "head"))
        self.s.pump(0.2)
        self.page("wear")
        self.click("go")
        self.page("eyes")
        self.s.look("setup", "other")
        self.equal(self.edge, "other")
        self.s.look("setup", "plate")
        self.s.look()
        self.s.pump(0.2)
        self.equal(self.edge, "other")
        self.s.action("choose")
        self.page("pinch")  # it was "point with the head"
        self.equal(lambda: self.told("pointing"), "head")

    def test_the_edge_on_a_new_page(self):
        """A button of the same name may be somewhere else there. As soon as nobody points at it the main one has the edge."""
        for name, now, main in ("eyes", "pinch", "ring"), ("scroll", "end", "go"):
            with self.subTest(now):
                self.walk(name)
                self.click("other")
                self.page(now)
                self.equal(self.edge, "other")
                self.s.look()
                self.equal(self.edge, main)
                self.back()

    def test_language(self):
        """It changes at once, and back again, whatever is there."""
        self.page("language")
        self.click("zh")
        self.page("wear zh")
        self.equal(lambda: self.kept("language"), "zh")
        self.click("back")
        self.page("language zh")
        self.equal(self.edge, "zh")
        self.click("zh")
        self.click("go")
        self.page("eyes zh")
        self.s.cmd("set language en")
        self.page("eyes")
        self.click("back")
        self.click("back")
        self.page("language")
        self.equal(self.edge, "en")

    def test_another_language_in_the_middle_of_the_practice_text(self):
        """The Chinese one is shorter: whoever has pulled the English one further than that has come to its end."""
        self.walk("scroll")
        self.s.drag("setup", "text", [(0, -FURTHER)])
        self.s.pump(0.3)
        self.assertNotIn("go", self.s.panels["setup"].regions)
        self.s.cmd("set language zh")
        self.page("scroll zh")
        self.s.wait_region("setup", "go")
        self.click("go")
        self.page("end zh")

    def test_another_page_while_a_button_is_held(self):
        """Letting go belongs to the page on which it was pinched (4.4): the calibration is not given up that way."""
        self.walk("eyes")
        _, where = self.s._press("setup", "go")
        self.s.eyes_are(lost=1)
        self.page("bad")
        self.s.send("click", *where)
        self.s.pump(0.3)
        self.page("bad")
        self.assertIsNone(self.kept("pointing"))
        # The next one counts, also when the hand has moved meanwhile and there was no click.
        self.click("back")
        self.page("wear")
        self.s.eyes_are(lost=0)
        self.click("go")
        self.page("eyes")
        _, where = self.s._press("setup", "go")
        self.s.eyes_are(lost=1)
        self.page("bad")
        self.s.send("up", *where, ("long", 0))
        self.click("go")
        self.page("pinch")

    def test_lost_when_something_else_was_wrong(self):
        """Without data the head is what works: then it is the main button (6.10)."""
        self.walk("dots")
        for _ in range(3):
            self.s.pinch("head")
        self.page("bad")
        self.s.eyes_are(lost=1)
        self.s.pump(0.3)
        self.click("go")
        self.page("pinch")
        self.equal(lambda: self.kept("pointing"), "head")

    def test_dots_again(self):
        """What has been found out once stays until there is something new."""
        self.walk("good")
        self.s.six = "0.5,0,0,-1,0,0"
        self.click("other")
        self.page("dots")
        self.dots()
        self.page("good")
        self.equal(lambda: self.told("eyes"), "0.5,0,0,-1,0,0")

    def amber(self):
        """How many points of the page are in the colour of a warning"""
        px = self.s.pixels("setup")[2]
        return sum(b == AMBER[2] and g == AMBER[1] and r == AMBER[0] for b, g, r in zip(px[0::4], px[1::4], px[2::4]))

    def test_what_is_wrong_with_a_point(self):
        """It is said in words, and the same point waits; a point that was good goes on to the next one."""
        self.walk("dots")
        said = set()
        for n, why in enumerate(("lost", "head", "moving", "far")):
            self.s.wait(lambda: self.s.point and self.s.point[0] == n, text="the point %d" % n)
            self.equal(self.amber, 0)
            for _ in range(2):
                self.assertEqual(self.s.pinch(why), n)
                self.s.wait(lambda: self.amber() > 100, text="what was wrong: " + why)
            looks = len(self.s.sent("eyes", do="look"))
            self.assertEqual(self.s.point[0], n)
            said.add(bright(self.s.pixels("setup"), 160, 100, 600, 460) if n else why)
            self.s.pinch()
            self.s.wait(lambda: len(self.s.sent("eyes", do="look")) == looks + 1, text="the next point")
        self.assertEqual(len(said), 4)
        self.s.pinch()
        self.page("good")

    def test_three_times_at_the_same_point(self):
        for why in "lost", "head", "moving", "far":
            with self.subTest(why):
                if self.title() == "bad":
                    self.click("go")  # once more
                else:
                    self.walk("dots")
                self.s.pinch()  # the first one is good
                for _ in range(3):
                    self.assertEqual(self.s.pinch(why), 1)
                self.page("bad")
                self.no_point()  # it does not wait any more
                # Without data the head is what works; otherwise it is worth another try.
                self.equal(self.edge, "go")
                if why == "lost":
                    self.click("other")
                    self.page("dots")
                    self.equal(lambda: self.s.point and self.s.point[0], 0)  # from the beginning
                    for _ in range(3):
                        self.s.pinch("head")
                    self.page("bad")
        self.equal(lambda: self.told("pointing"), "head")
        self.click("other")
        self.page("pinch")
        self.equal(lambda: self.kept("pointing"), "head")
        self.assertIsNone(self.kept("eyes"))

    def test_the_points_do_not_go_together(self):
        """One that does not fit is measured again, by itself. Three times count as not measured, whatever was between."""
        self.walk("dots")
        self.s.misfits = [3]
        self.dots()
        self.equal(lambda: self.s.point and self.s.point[0], 3)
        self.s.wait(lambda: self.amber() > 100, text="that it does not fit")
        self.s.pinch()
        self.page("good")
        self.s.misfits = [1, 1, 1]
        self.click("other")
        self.dots()
        for _ in range(2):
            self.equal(lambda: self.s.point and self.s.point[0], 1)
            self.s.pinch()
        self.page("bad")
        self.s.misfits = ["all"]
        self.click("go")
        self.dots()
        self.page("bad")
        # The first time was good: that counts until there is something better.
        self.click("back")
        self.page("eyes")
        self.click("other")
        self.page("pinch")
        self.tells("eyes", SIX)

    def test_the_eyes_are_lost(self):
        self.walk("dots")
        self.s.pinch()
        self.s.eyes_are(lost=1)
        self.page("bad")
        self.no_point()
        self.click("other")
        self.s.wait_shown("toast")  # still no data
        self.page("bad")
        self.s.eyes_are(lost=0)
        self.click("other")
        self.page("dots")
        self.dots()
        self.page("good")
        self.s.eyes_are(lost=1)
        self.s.pump(0.2)
        self.page("good")  # nothing is measured there
        self.assertFalse("eyes" in self.s.panels and self.s.panels["eyes"].wanted)  # the card is for the desktop

    def test_the_function_key(self):
        """Four presses: the head points, and the pages about the eyes are over."""
        for name in "eyes", "dots", "bad", "good":
            with self.subTest(name):
                self.walk("dots" if name == "bad" else name)
                if name == "bad":
                    self.s.eyes_are(lost=1)
                    self.page("bad")
                self.s.action("pointing")
                self.page("pinch")
                self.no_point()
                self.equal(lambda: self.told("pointing"), "head")
                self.equal(lambda: self.kept("pointing"), "head")
                self.s.eyes_are(lost=0)
                self.back()
        self.s.action("pointing")
        self.s.wait_shown("toast")
        self.page("language")

    def test_killed_on_every_page(self):
        """As long as it has not come to its end it begins from the front, and then never again."""
        for name in self.WAY:
            with self.subTest(name):
                self.walk(name)
                if name == "end":
                    self.s.pump(1.2)
                self.kill()
                self.s.wait_shown("setup")
                self.page("language")
                self.equal(lambda: self.told("pointing"), "head")
        self.walk()
        self.desktop()
        self.kill()
        self.desktop()
        self.tells("eyes", SIX)

    def test_psl_spaced_starts_anew_on_every_page(self):
        for name in self.WAY:
            for knows in True, False:
                with self.subTest(name, knows=knows):
                    self.walk(name)
                    if not knows:
                        self.s.mode = "none"
                    self.s.again()
                    self.s.wait_shown("setup")
                    self.page("eyes" if name == "dots" else name)
                    self.back()

    def test_locked_on_every_page(self):
        """It goes on where it was; the points begin with their explanation."""
        for name in self.WAY:
            with self.subTest(name):
                self.walk(name)
                self.s.change_mode("shut")
                self.s.wait_hidden("setup")
                self.s.pump(0.1)
                self.s.change_mode("setup")
                self.s.wait_shown("setup")
                self.page("eyes" if name == "dots" else name)
                self.back()
        self.assertIsNone(self.kept("setup"))

    def test_nothing_else_comes_up(self):
        """No notification, no panel, no key of the desktop"""
        self.walk("wear")
        self.s.log.clear()
        refused = ("open library", "open control", "close-panel", "dock", "keyboard", "typing", "only", "screenshot view", "space next", "pin set", "lessons", "eyes",
                   "setup", "launch editor", "notify One")
        for what in refused:
            self.s.cmd(what)
        for what in "control", "screenshot", "notes", "tasks":
            self.s.action(what)
        self.s.pump(0.3)
        self.page("wear")
        self.assertEqual(re.findall(r"not while it is locked, or during the first use: (.*)", self.s.output()), [t.split()[0] for t in refused])
        self.assertEqual([m for m in self.s.log if m[0] in ("do", "win", "show", "picture", "space", "set")], [])
        self.assertEqual([p.id for p in self.s.panels.values() if p.wanted and p.kind not in ("dock", "setup", "status")], [])


class Upgrade(Base):
    """The version before was used, and there is a file of the user. The first use comes all the same, once (section 7)."""
    begins, conf = "setup", "setup=1\nlanguage=zh\npointing=eyes\ndock=editor,mail\n"
    OWN = {"language": "en", "pointing": "head", "pinch": "firm", "immersion": "0.4", "dock": "term,mail"}

    def prepare(self):
        super().prepare()
        self.env["XDG_CONFIG_HOME"] = self.path("config")
        self.write("config/psl-desktop/shell.conf", "".join("%s=%s\n" % pair for pair in self.OWN.items()))

    def test_with_the_head(self):
        self.walk("eyes")
        self.click("other")
        self.walk(start="pinch")
        self.desktop()
        self.assertEqual({key: self.kept(key) for key in self.OWN}, self.OWN)
        self.assertEqual(self.kept("setup"), "0")
        self.tells("head", "")
        self.kill()
        self.s.wait_shown("library")
        self.assertEqual(self.s.mode, "open")
        self.assertFalse(self.s.shown("setup"))
        self.tells("head", "")
        self.assertEqual(self.told("pinch"), "firm")

    def test_with_the_eyes(self):
        """Whoever has had the head point until now, and calibrates the eyes, points with them from then on."""
        self.walk()
        self.desktop()
        self.tells("eyes", SIX)
        self.assertEqual({key: self.kept(key) for key in self.OWN}, dict(self.OWN, pointing=None))  # as in /etc
        self.assertEqual((self.kept("setup"), self.kept("eyes")), ("0", SIX))


class Blind(Base):
    """There are never any data from the eyes in this session."""
    begins, conf, eyes = "setup", "setup=1\n", {}

    def test_eyes_that_never_come(self):
        self.page("language")
        self.s.eyes_are(lost=1)  # psl-spaced says it after three seconds
        self.click("en")
        self.click("go")
        self.page("bad")  # nobody has to find out by pinching at points
        self.equal(self.edge, "go")
        self.click("back")
        self.page("wear")
        self.click("go")
        self.page("bad")
        self.click("go")
        self.page("pinch")
        self.walk(start="pinch")
        self.desktop()
        self.s.pump(0.3)
        self.assertFalse(self.s.shown("eyes"))  # no card about eyes that are not there
        self.equal(lambda: (self.told("pointing"), self.kept("pointing")), ("head", "head"))
        self.assertIsNone(self.kept("eyes"))
        self.s.action("pointing")
        self.equal(lambda: self.told("pointing"), "eyes")
        self.s.action("pointing")
        self.equal(lambda: self.told("pointing"), "head")
        self.assertFalse(self.s.shown("eyes"))
        self.s.cmd("eyes")
        self.s.pump(0.2)
        self.assertEqual(self.s.mode, "open")


class Offline(Machine, Base):
    """There is a Wi-Fi adapter, and no network."""
    begins, conf, online = "setup", "setup=1\n", False

    def prepare(self):
        Base.prepare(self)
        Machine.prepare(self)

    def test_page_about_the_network(self):
        self.walk("scroll")
        self.click("other")
        self.page("network")
        self.equal(self.edge, "go")
        self.click("go")
        self.page("end")
        self.click("back")
        self.page("network")
        self.online = True  # somebody has set it up from a computer
        self.machine()
        self.look_again()
        self.page("end")
        self.click("back")
        self.page("scroll")

    def test_the_network_comes_while_the_button_is_held(self):
        """It was for the page about the network, and not for the one that is there when the hand opens (4.4)."""
        self.walk("scroll")
        self.click("other")
        self.page("network")
        _, where = self.s._press("setup", "go")
        self.online = True
        self.machine()
        self.look_again()
        self.s.pump(1)
        self.s.send("click", *where)
        self.s.pump(0.3)
        self.page("end")
        self.click("go")
        self.desktop()


class Again(Base):
    """From the desktop, by somebody who has been through it."""
    begins, conf = "library", "setup=0\nlanguage=en\npointing=head\neyes=1,0,0,0,0,0\n"

    def was(self):
        """Everything is as it was before"""
        self.desktop()
        self.tells("head", "1,0,0,0,0,0")
        self.s.pump(1.2)  # the file is written a second later
        self.assertEqual([self.kept(k) for k in ("setup", "language", "pointing", "eyes")], [None] * 4)

    def test_cancelled(self):
        self.s.cmd("setup")
        self.page("language")
        self.s.wait_region("setup", "cancel")
        self.assertFalse(self.s.shown("dock"))
        self.click("cancel")
        self.was()
        # It has been to the end of the calibration, in another language, and does not want any of it.
        self.s.cmd("setup")
        self.page("language")
        self.click("zh")
        self.click("go")
        self.click("go")
        self.dots()
        self.page("good zh")
        self.tells("eyes", SIX)
        for name in "eyes zh", "wear zh", "language zh":
            self.click("back")
            self.page(name)
        self.s.action("next")
        self.s.action("next")
        self.equal(self.edge, "cancel")
        self.s.action("choose")
        self.was()

    def test_cancelled_at_the_points(self):
        self.s.cmd("setup")
        self.walk("dots")
        self.s.pinch()
        self.s.action("pointing")
        self.was()
        self.no_point()

    def test_locked_means_cancelled(self):
        self.s.cmd("setup")
        self.walk("pinch")
        self.s.change_mode("shut")
        self.s.pump(0.1)
        self.s.change_mode("open")
        self.was()

    def test_killed(self):
        """psl-shell starts with what it has kept, on the desktop."""
        self.s.cmd("setup")
        self.walk("eyes")
        self.kill()
        self.was()

    def test_psl_spaced_starts_anew(self):
        """10.1: the page is still there, so it goes on, though no setting says that this is the first use."""
        self.s.cmd("setup")
        self.walk("wear")
        self.s.again()
        self.s.wait_shown("setup")
        self.page("wear")
        self.click("back")
        self.page("language")
        self.click("cancel")
        self.was()

    def test_to_the_end(self):
        self.s.cmd("setup")
        self.walk()
        self.desktop()
        self.s.wait_shown("library")
        self.equal(lambda: self.kept("eyes"), SIX)
        self.equal(lambda: self.told("pointing"), "eyes")

    def test_only_the_eyes(self):
        """From the settings and the control centre: one page, five points, and back where it came from."""
        self.s.home("key")
        self.s.wait_hidden("library")
        self.s.cmd("eyes")
        self.page("eyes")
        self.assertFalse(self.numbered(), "there is only this one")
        self.click("cancel")
        self.was()
        self.open("control")
        self.s.click("control", "eyes")
        self.page("eyes")
        self.click("other")  # nothing was calibrated just now: "point with the head"
        self.was()
        self.s.cmd("eyes")
        self.page("eyes")
        self.click("go")
        self.dots()
        self.page("good")
        self.click("back")
        self.page("eyes")
        self.click("other")  # keeps it
        self.desktop()
        self.equal(lambda: self.kept("eyes"), SIX)
        self.tells("eyes", SIX)
        self.assertFalse(self.s.shown("library"))
        self.assertIsNone(self.kept("setup"))

    def test_only_the_eyes_and_locked(self):
        """Once it says that they are calibrated, they are."""
        self.s.cmd("eyes")
        self.page("eyes")
        self.click("go")
        self.dots()
        self.page("good")
        self.s.change_mode("shut")
        self.s.pump(0.1)
        self.s.change_mode("open")
        self.desktop()
        self.equal(lambda: self.kept("eyes"), SIX)
        self.equal(lambda: self.told("pointing"), "eyes")

    def test_no_eyes_any_more(self):
        self.s.eyes_are(lost=1)
        self.s.cmd("eyes")
        self.page("bad")
        self.s.wait_region("setup", "cancel")
        self.s.eyes_are(lost=0)
        self.click("other")
        self.page("dots")
        self.dots()
        self.page("good")
        self.click("go")
        self.desktop()


class Card(Base):
    """The card that offers the calibration"""
    has_bus, conf = shutil.which("dbus-daemon") is not None, "setup=0\neyes=1,0,0,0,0,0\n"
    STAYS = 10  # s

    def test_the_eyes_are_lost(self):
        self.s.eyes_are(lost=1)
        self.s.wait_shown("eyes")
        self.assertEqual((self.s.panels["eyes"].w, self.s.panels["eyes"].h), (480, 88))
        self.s.eyes_are(lost=0)
        self.s.wait_hidden("eyes")
        self.s.eyes_are(lost=1)
        self.s.click("eyes", "go")
        self.page("bad")  # they are still lost
        self.s.eyes_are(lost=0)
        self.click("other")
        self.page("dots")
        self.assertFalse(self.s.shown("eyes"))

    def test_the_function_key(self):
        """It says that the head points now, straight to the points, and another four presses take it back."""
        self.s.action("pointing")
        self.s.wait_shown("eyes")
        self.equal(lambda: self.told("pointing"), "head")
        self.assertFalse(self.s.shown("toast"))
        self.s.action("pointing")
        self.s.wait_hidden("eyes")
        self.equal(lambda: self.told("pointing"), "eyes")
        self.s.action("pointing")
        self.s.click("eyes", "go")
        self.page("dots")
        self.dots()
        self.page("good")
        self.click("go")
        self.desktop()
        self.equal(lambda: self.kept("eyes"), SIX)

    def test_how_long_it_stays(self):
        """Ten seconds, and not while it is looked at."""
        self.s.action("pointing")
        self.s.wait_shown("eyes")
        t0 = time.monotonic()
        self.s.wait_hidden("eyes", 2 * self.STAYS)
        self.assertGreater(time.monotonic() - t0, self.STAYS - 1)
        self.s.eyes_are(lost=1)
        self.s.wait_shown("eyes")
        self.s.pump(6)
        self.s.look("eyes", "go")
        self.s.pump(7)
        self.assertTrue(self.s.shown("eyes"))
        self.s.look()
        t0 = time.monotonic()
        self.s.wait_hidden("eyes")
        self.assertTrue(self.STAYS - 6 - 1.5 < time.monotonic() - t0 < self.STAYS - 1, "it goes on, and does not begin anew")

    @unittest.skipUnless(shutil.which("dbus-daemon"), "needs dbus-daemon")
    def test_the_lessons_begin_in_the_same_moment(self):
        """The card has not been there yet, and nothing waits for it afterwards."""
        self.owned()
        with self.at_once():
            self.s.eyes_are(lost=1)
            self.s.cmd("lessons")
        self.s.click("lesson", "stop")
        self.s.wait_hidden("lesson")
        self.bus.notify("One")
        self.s.wait_shown("popup")
        self.assertFalse(self.s.shown("eyes"))

    @unittest.skipUnless(shutil.which("dbus-daemon"), "needs dbus-daemon")
    def test_a_notification_waits(self):
        """It is in the same place. One that is there gives way, and one that comes is shown afterwards."""
        self.owned()
        self.s.action("pointing")
        self.s.wait_shown("eyes")
        self.bus.notify("One")
        self.s.pump(0.5)
        self.assertTrue(self.s.shown("eyes"))
        self.assertFalse(self.s.shown("popup"))
        self.s.action("pointing")
        self.s.wait_shown("popup")
        self.assertFalse(self.s.shown("eyes"))
        self.s.action("pointing")
        self.s.wait_shown("eyes")
        self.assertFalse(self.s.shown("popup"))

    def test_locked(self):
        self.s.action("pointing")
        self.s.wait_shown("eyes")
        self.s.change_mode("shut")
        self.s.wait_hidden("eyes")
        self.s.change_mode("open")
        self.s.pump(0.3)
        self.assertFalse(self.s.shown("eyes"))

    def test_opened_by_a_command(self):
        """There is no card without a reason, also when it has been there before (8.5)."""
        self.s.cmd("lessons")
        self.s.click("lesson", "stop")
        self.s.wait_hidden("lesson")
        self.s.action("pointing")
        self.s.wait_shown("eyes")
        self.s.action("pointing")
        self.s.wait_hidden("eyes")
        for command in "open eyes", "toggle lesson", "open library":
            self.s.cmd(command)
        self.s.wait_shown("library")
        self.assertFalse(self.s.shown("eyes") or self.s.shown("lesson"))

    def test_psl_spaced_starts_anew(self):
        """It says again that they are lost, and the card is there again. One that sees them says nothing: then there is no card."""
        self.s.eyes_are(lost=1)
        self.s.wait_shown("eyes")
        self.s.again()
        self.s.wait_shown("eyes")
        self.s.eyes_are(lost=0)
        self.s.wait_hidden("eyes")
        self.s.eyes_are(lost=1)
        self.s.wait_shown("eyes")
        self.s.eyes["lost"] = 0
        self.s.again()
        self.s.wait_shown("dock")
        self.s.pump(0.5)
        self.assertFalse(self.s.shown("eyes"))


class NoData(Base):
    """In a session in which the eyes have never given data there is no card, and the tile says so."""
    eyes = {}

    def test_no_card(self):
        self.s.eyes_are(lost=1)
        self.s.action("pointing")
        self.s.wait_shown("toast")
        self.equal(lambda: self.told("pointing"), "head")
        self.s.pump(0.2)
        self.assertFalse(self.s.shown("eyes"))
        self.open("control")
        self.s.look()
        before = self.second_line("eyes")
        self.s.click("control", "eyes")
        self.s.pump(0.2)
        self.assertEqual(self.s.mode, "open")
        self.s.eyes_are(seen=1)
        self.s.wait(lambda: self.second_line("eyes") != before, text="the tile can be used")

    def test_the_lessons(self):
        """The setting says the eyes, and it is the head that points: psl-spaced does not call eyes lost that never were there."""
        self.s.cmd("lessons")
        self.s.wait_shown("lesson")
        self.equal(self.pointing_with, "head")
        self.s.eyes_are(seen=1)
        self.equal(self.pointing_with, "eyes")


class Lessons(Base):
    has_sway, has_bus, conf = True, shutil.which("dbus-daemon") is not None, "setup=0\n"
    STEPS = {(lang, "lesson-%d" % n): n for lang in ("en", "zh") for n in range(1, 8)}
    DONE = {("en", "lesson-done"): True, ("zh", "lesson-done"): True, ("en", "lesson-1"): False}

    def step(self):
        """(number, whether it says "well done"), or None: there are no lessons"""
        if not self.s.shown("lesson"):
            return None
        there = self.s.pixels("lesson")
        return nearest(there, self.STEPS, (28, 18, 332, 36)), nearest(there, self.DONE, (28, 40, 332, 66)) is True

    def at(self, n):
        self.equal(self.step, (n, False))

    def done(self, n):
        """That was right: it says so for a second."""
        self.equal(self.step, (n, True))

    def marked(self, window):
        """What has the blue edge in the bar of this window: the icon in the middle, the disc beside it"""
        return [part for part, x in (("move", 128), ("close", 78)) if self.color("bar:" + window, x, 52) == RING]

    def typed(self):
        """The text in the lowest strip of the keyboard, as it looks"""
        w, _, px = self.s.pixels("keyboard")
        r = self.s.panels["keyboard"].regions["text"]
        x0, x1, y0, y1 = (int(self.scale * v) for v in (r.x, r.x + r.w, r.y, r.y + r.h))
        return b"".join(px[(y * w + x0) * 4:(y * w + x1) * 4] for y in range(y0, y1))

    def begin(self):
        self.s.cmd("lessons")
        self.at(1)
        self.s.wait_hidden("library")

    def window_opens(self, id="editor"):
        self.sway.add(id, id, "Title")
        self.s.window(id)

    def resize(self, id, *phases):
        for phase in phases:
            self.s.send("resize", ("id", id), ("w", 900), ("h", 600), ("phase", phase))

    def test_all_seven(self):
        self.open("control")
        self.s.click("control", "lessons")
        self.s.wait_hidden("control")
        self.at(1)
        p = self.s.panels["lesson"]  # 9.14
        self.assertEqual((p.w, p.h, {n: (r.w, r.h) for n, r in p.regions.items()}), (480, 128, {"skip": (112, 48), "stop": (112, 48)}))
        # 1: the house at the hand, and not the crown; and it has to come up, not to go.
        self.s.home("key")
        self.s.wait_shown("library")
        self.s.home("palm")
        self.s.wait_hidden("library")
        self.s.pump(0.2)
        self.at(1)
        self.s.home("palm")
        self.done(1)
        self.at(2)
        # 2: any window is not enough: the one of the icon.
        self.window_opens("mail")
        self.s.pump(0.2)
        self.at(2)
        self.s.click("library", "app:editor")
        self.s.pump(0.2)
        self.at(2)  # it is only starting
        window = self.did("expect")["id"]
        t0 = time.monotonic()
        self.window_opens(window)
        self.done(2)
        self.at(3)
        self.assertGreater(time.monotonic() - t0, 0.9)
        # 3 and 4
        self.equal(lambda: self.marked(window), ["move"])
        self.resize(window, "begin", "move", "end")
        self.s.pump(0.2)
        self.at(3)
        self.s.send("moved", ("id", window))
        self.equal(lambda: (self.step(), self.marked(window)), ((3, True), []))
        self.s.gone("mail")
        self.at(4)
        self.resize(window, "begin", "move")
        self.s.pump(0.2)
        self.at(4)
        self.resize(window, "end")
        self.done(4)
        self.at(5)
        self.equal(lambda: self.marked(window), ["move"])  # the disc is not there before one has looked at the icon
        self.s.look("bar:" + window, "bar")
        self.equal(lambda: self.marked(window), ["close"])
        self.s.look()
        # 5: there is no window any more, but this step was done, not left out.
        self.assertFalse(self.s.shown("keyboard"))
        self.s.gone(window)
        self.done(5)
        self.at(6)
        # 6: two keys on the keyboard, which comes by itself and goes afterwards
        self.s.wait_shown("keyboard")
        self.s.click("keyboard", "key:h")
        self.s.pump(0.2)
        self.at(6)
        self.s.click("keyboard", "key:i")
        self.done(6)
        self.assertTrue(self.s.shown("keyboard"))
        self.at(7)
        self.s.wait_hidden("keyboard")
        # 7: held, not pressed, and by the crown
        self.s.action("recenter", "program")
        self.s.pump(0.2)
        self.at(7)
        self.s.action("recenter", "key")
        self.done(7)
        self.equal(self.step, None)

    def test_an_icon_of_a_window_that_is_there(self):
        """Step 2, in the dock and in the home page: it comes to the front."""
        self.window_opens("mail")
        self.window_opens("editor")
        for panel in "library", "dock":
            with self.subTest(panel):
                self.begin_at(2)
                if panel == "library":
                    self.s.home("palm")
                self.s.click(panel, "app:editor")
                self.done(2)
                self.s.click("lesson", "stop")
                self.equal(self.step, None)

    def begin_at(self, n):
        """Skips the steps before it"""
        self.begin()
        for k in range(1, n):
            self.at(k)
            self.s.click("lesson", "skip")
        self.at(n)

    def test_skipped(self):
        self.window_opens()
        self.begin_at(7)
        self.s.click("lesson", "skip")
        self.equal(self.step, None)

    def test_typing(self):
        """Every key counts, one that is held only once. What has been typed stands on the keyboard itself, which has no button for
        the settings here."""
        self.window_opens()
        self.begin_at(6)
        self.s.wait_shown("keyboard")
        self.s.pump(0.2)
        empty = self.typed()
        _, where = self.s._press("keyboard", "key:backspace")
        self.s.pump(1.5)
        self.s.send("long", *where)
        self.s.send("up", *where, ("long", 1))
        self.s.pump(0.2)
        self.at(6)
        self.assertNotIn("settings", self.s.panels["keyboard"].regions)
        self.s.click("keyboard", "key:a")
        self.done(6)
        self.assertNotEqual(self.typed(), empty)
        self.at(7)
        self.s.wait_hidden("keyboard")
        self.s.click("lesson", "stop")
        # The next time nothing is left of it.
        self.begin_at(6)
        self.s.wait_shown("keyboard")
        self.equal(self.typed, empty)
        self.s.click("keyboard", "key:shift")
        self.s.click("keyboard", "key:signs")
        self.done(6)

    def test_the_keyboard_is_put_away(self):
        """By the user, or because a panel takes its place: it goes on with the next step."""
        self.window_opens()
        for goes in (lambda: self.s.click("keyboard", "hide"), lambda: self.s.cmd("keyboard"), lambda: self.s.cmd("open notes")):
            self.begin_at(6)
            self.s.wait_shown("keyboard")
            goes()
            self.at(7)
            self.s.wait_hidden("keyboard")
            self.s.click("lesson", "stop")
            self.equal(self.step, None)
            self.s.cmd("close notes")
            self.s.pump(0.2)
            self.assertFalse(self.s.shown("keyboard"))

    def test_skipped_while_it_says_well_done(self):
        """That is one step and not two, and after the last one the lessons are over."""
        self.begin()
        with self.at_once():
            self.s.home("palm")
            self.s.click("lesson", "skip")
        self.at(2)
        self.s.pump(1.3)  # it would have gone on by itself now
        self.at(2)
        self.s.click("lesson", "skip")
        self.at(6)
        self.s.click("lesson", "skip")
        self.at(7)
        self.s.wait_hidden("keyboard")
        with self.at_once():
            self.s.action("recenter", "key")
            self.s.click("lesson", "skip")
        self.equal(self.step, None)
        self.s.pump(1.3)
        self.s.action("pointing")
        self.s.wait_shown("eyes")  # which does not come during the lessons

    def test_the_step_changes_while_a_button_is_held(self):
        """Letting go of "Skip" belongs to the step in which it was pinched (4.4). "Stop" says the same in all of them."""
        self.window_opens()
        self.begin_at(3)
        with self.at_once():
            self.s.send("moved", ("id", "editor"))
            _, where = self.s._press("lesson", "skip")
        self.at(4)
        self.s.send("click", *where)
        self.s.pump(0.3)
        self.at(4)
        _, where = self.s._press("lesson", "skip")
        self.s.gone("editor")
        self.at(6)
        self.s.send("click", *where)
        self.s.pump(0.3)
        self.at(6)
        self.s.click("lesson", "skip")
        self.at(7)
        self.s.click("lesson", "skip")
        self.equal(self.step, None)
        self.begin()
        with self.at_once():
            self.s.home("palm")
            _, where = self.s._press("lesson", "stop")
        self.at(2)
        self.s.send("click", *where)
        self.equal(self.step, None)

    def test_stopped(self):
        self.window_opens()
        for n in range(1, 8):
            with self.subTest(n):
                self.begin_at(n)
                self.s.click("lesson", "stop")
                self.equal(self.step, None)
                self.s.pump(0.2)
                self.assertIsNone(self.step())
                self.assertFalse(self.s.shown("keyboard"))

    def test_without_a_window(self):
        """Steps 3 to 5 are about a window: without one it goes on with the sixth, also when it goes in between."""
        self.begin()
        for _ in range(2):
            self.s.click("lesson", "skip")
        self.at(6)
        self.s.click("lesson", "stop")
        for n in 3, 4:
            for goes in lambda: self.s.gone("editor"), lambda: self.s.window("editor", visible=0, min=1, focus=0):
                with self.subTest(n):
                    self.window_opens()
                    self.s.window("editor", visible=1, min=0, focus=1)
                    self.begin_at(n)
                    goes()
                    self.at(6)
                    self.s.click("lesson", "stop")
                    self.equal(self.step, None)

    def test_a_window_of_one_size(self):
        """The settings have no corners to pull: without another window there is no fourth step, also when that goes in between."""
        self.write("data/applications/psl-settings.desktop", "[Desktop Entry]\nType=Application\nName=Settings\nExec=true\n")
        self.s.wait_region("library", "app:psl-settings")
        self.window_opens("psl-settings")
        self.begin_at(3)
        self.s.click("lesson", "skip")
        self.at(5)
        self.s.click("lesson", "stop")
        self.equal(self.step, None)
        self.window_opens("editor")
        self.begin_at(4)
        self.s.gone("editor")
        self.at(5)
        self.s.gone("psl-settings")
        self.done(5)

    def test_locked(self):
        self.window_opens()
        for n in 1, 3, 6:
            with self.subTest(n):
                self.begin_at(n)
                self.s.change_mode("shut")
                self.s.wait_hidden("lesson")
                self.s.change_mode("open")
                self.s.pump(0.3)
                self.assertIsNone(self.step())
                self.assertFalse(self.s.shown("keyboard"))
        self.begin()
        self.s.cmd("setup")
        self.page("language")
        self.click("cancel")
        self.desktop()
        self.assertIsNone(self.step())

    def test_psl_spaced_starts_anew(self):
        """The windows are told a moment later: that is not the end of the steps about them."""
        self.window_opens()
        for n in range(1, 8):
            with self.subTest(n):
                self.begin_at(n)
                self.s.again()
                self.s.wait_shown("lesson")
                self.s.pump(1)
                self.at(n)
                self.assertEqual(self.s.shown("keyboard"), n == 6)
                self.s.click("lesson", "stop")
                self.equal(self.step, None)

    def test_another_space(self):
        """There is no window of this one there: it goes on with the sixth."""
        self.window_opens()
        self.begin_at(3)
        self.s.cmd("space next")
        self.at(6)
        self.s.click("lesson", "stop")
        self.equal(self.step, None)

    def test_again_from_the_beginning(self):
        self.window_opens()
        self.begin_at(3)
        self.s.cmd("lessons")
        self.at(1)

    def test_what_points(self):
        """The words are about the dot when it is the head that points."""
        self.begin()
        self.equal(self.pointing_with, "eyes")
        self.s.action("pointing")
        self.equal(self.pointing_with, "head")
        self.assertFalse(self.s.shown("eyes"))  # the card would be in the same place
        self.s.action("pointing")
        self.equal(self.pointing_with, "eyes")
        self.s.eyes_are(lost=1)
        self.equal(self.pointing_with, "head")
        self.assertFalse(self.s.shown("eyes"))

    @unittest.skipUnless(shutil.which("dbus-daemon"), "needs dbus-daemon")
    def test_notifications(self):
        """They go into the list only. What is critical is shown when the lessons are over."""
        self.owned()
        self.begin()
        self.bus.notify("One")
        self.bus.notify("Two", hints="{'urgency': <byte 2>}")
        self.s.pump(0.5)
        self.assertFalse(self.s.shown("popup"))
        self.s.click("lesson", "stop")
        self.s.wait_shown("popup")
        self.s.click("popup", "popup")
        self.s.wait_shown("notes")
        self.assertEqual(len(self.buttons("notes", "note:")), 2)

    @unittest.skipUnless(shutil.which("dbus-daemon"), "needs dbus-daemon")
    def test_closed_by_somebody_else(self):
        """The lessons are over then, and notifications come up again."""
        self.owned()
        self.begin()
        self.s.cmd("close lesson")
        self.equal(self.step, None)
        self.bus.notify("One")
        self.s.wait_shown("popup")

    def test_chinese(self):
        self.s.cmd("set language zh")
        self.window_opens()
        self.begin_at(7)


if __name__ == "__main__":
    unittest.main()
