#!/usr/bin/env python3
# SPDX-License-Identifier: BSL-1.0
"""The walk through the shell of the end-to-end test (container-shell): what the user does, and what has to come out.

    tour.py DIR     writes DIR/shell-tour.json, the scenario for simulator/tools/psl-sim record,
                    and DIR/shell-tour-plan.json, what has to be there at which frame

The user stands still, looks and pinches; no controllers. Where to look is worked out with geometry.py from
desktop/docs/05-shell.md, not from what psl-spaced says, so a wrong place in either of them makes the test fail.
The recording stops at the frames of the plan until everything that takes real time (an application that starts, a
panel that is drawn) has happened; run_tour.py does that.
"""
import json, os, sys

import geometry as g

RATE = 72
HEAD = (0.0, 1.62, 0.6)
HAND = (0.20, 1.30, 0.20)  # where the right hand pinches
JERK = 0.016  # with so much of a jerk every movement of it begins, see Tour.carry()
PALM = (-0.10, 1.50, 0.20)  # where the left hand shows its palm
AWAY = (0.0, 3.2, -1.2)  # nothing is there
PROBE, FILES = "psl-probe", "thunar"  # ids of the applications, and of their windows
FIRST = 1280, 720  # the size in which they are opened (10.3)
PINNED = 2  # both are in the dock
WIDE = 2250  # about so wide is a window pulled that needs one of the large swapchains: more than 2048 (8.4)


RELOAD = """swaymsg -q reload; sleep 2; i=0  # it comes back before sway has begun
until swaymsg -t get_binding_state -r | grep -q psl-shell || [ $i -ge 120 ]; do i=$((i+1)); sleep 0.5; done; sleep 2"""


WRITING = ("pkill", "-USR1", "-f", "^python3 .*probe.py")  # tells the probe that it is a field for text, or no longer
TEXT = "你好"
# The user sets a PIN: here it is the file that psl-shell would write (6.9). run_tour.py runs this where tour.pin is.
SET_PIN = ("sh", "-c", 'install -D -m 600 tour.pin "$HOME/.config/psl-desktop/pin"')
PIN = "2580"  # what tour.pin is made from
BY_WORDS = ("menu",)  # how wide these are depends on the words in them (9.7)


def plain(nodes):
    return {k: {"p": n.p, "q": n.q, "mpdp": n.mpdp, "w": None if k in BY_WORDS else n.w, "h": n.h} for k, n in nodes.items()}


class Tour:
    def __init__(self):
        self.steps, self.stops, self.presses = [], [], []
        self.frames = 0  # length so far
        self.head_yaw = 0.0
        self.nodes = {}  # what is visible now: id -> geometry.Node

    # ---- the recording

    def step(self, do, frames=0, **more):
        self.steps.append({"do": do, "dur": frames / RATE, **more})
        self.frames += frames

    def look(self, point, settle=22):
        """The eyes jump to a point and stay there until the filter of 4.1 has come to rest."""
        self.step("look", 8, point=[round(v, 6) for v in point])
        self.step("wait", settle)

    def look_at(self, node, x, y):
        self.look(self.nodes[node].point(x, y))

    def grip(self, value, hand="hand_right"):
        self.step("grip", 7, effector=hand, value=value)

    def press(self, node, region, result, corner=None):
        self.presses.append({"object": node, "region": region, "corner": corner, "result": result, "frame": self.frames + 1})

    def click(self, node, region, x, y):
        """Looks at a point of a node (dp) and pinches."""
        self.look_at(node, x, y)
        self.press(node, region, "click")
        self.grip(1.0)
        self.step("wait", 4)
        self.grip(0.0)
        self.step("wait", 4)

    def carry(self, by, frames):
        """The hand that holds something goes so far. The way until that counts as a movement is lost (4.4). How far the hand is by
        then would depend on the frame, so it begins with a jerk that is just enough. Returns where the movement begins."""
        begin = g.add(HAND, g.mul(by, JERK / g.norm(by)))
        for frames, to in ((1, begin), (0, None), (frames, g.add(HAND, by))):
            if to:
                self.step("carry", frames, effector="hand_right", to=[round(v, 6) for v in to])
            else:
                self.step("wait", 3)
        return begin

    def hold(self, node, region, result, x, y, by, corner=None, frames=36):
        """Looks at a point, pinches and moves the hand by so many metres. Returns where the movement begins."""
        self.look_at(node, x, y)
        self.press(node, region, result, corner)
        self.grip(1.0)
        self.step("wait", 4)
        return self.carry(by, frames)

    def pinch_beside(self, node, x, y):
        """A pinch that only closes the panel beside this window: nobody is told that something has been pressed (4.4)."""
        self.look_at(node, x, y)
        self.grip(1.0)
        self.step("wait", 4)
        self.grip(0.0)

    def drag(self, *what, **more):
        """hold(), and then it lets go."""
        begin = self.hold(*what, **more)
        self.step("wait", 4)
        self.grip(0.0)
        self.step("wait", 4)
        self.step("carry", 14, effector="hand_right", to=list(HAND))
        return begin

    def stop(self, name, wait=(), shot=False, then=(), seen=None, drawn=None, around=None, view=False):
        """The recording stands still here. wait: conditions for run_tour.py; shot: a picture is taken; then: commands
        that are run before it goes on. In the middle of an animation: seen: how much is seen of the nodes, id -> (least,
        most); drawn: where they are drawn, when that is not where the rules have them. around: the surroundings (6.6):
        (name, yaw of the front, immersion); view: psl-spaced writes its own picture of the view, too (8.8)."""
        self.step("wait", 3)
        self.stops.append({
            "name": name, "frame": self.frames + 1, "wait": [list(w) for w in wait], "shot": shot, "then": [list(c) for c in then],
            "head": {"p": HEAD, "yaw_deg": self.head_yaw}, "nodes": plain(self.nodes), "seen": seen or {}, "drawn": plain(drawn or {}),
            "around": around, "view": view,
        })
        self.step("wait", 3)

    def loaded(self, name, scenery, wait=()):
        """A stop that waits for the picture of other surroundings. It is loaded in real time but fades in in that of the
        recording (3.11, 6.6): if the recording stood still in the middle of that, it would stay half transparent."""
        self.stop(name, [*wait, ("loaded", scenery)])
        self.step("wait", 45)

    # ---- what is there

    def put(self, name, node):
        self.nodes[name] = node

    def put_window(self, name, node):
        """A window and its bar"""
        self.nodes[name] = node
        self.nodes["bar:" + name] = g.bar(node)

    def take(self, *names):
        for n in names:
            self.nodes.pop(n)

    def take_window(self, name):
        self.take(name, "bar:" + name)

    def while_held(self, held, *others):
        """3.11: how much is seen of everything while one of the windows is held: id -> (least, most)"""
        some = [g.carried(HEAD, self.nodes[held])] * 2
        return {held: some, "bar:" + held: some, "dock": (1, 1), **{n: (1, 1) for w in others for n in (w, "bar:" + w)}}

    def step_back(self):
        """3.4: the windows and the dock while a panel is open. Returns how they stand without it."""
        here = dict(self.nodes)
        for name, node in here.items():
            if name == "dock" or "bar:" + name in here:
                self.put(name, g.stepped_back(HEAD, node))
                if name != "dock":
                    self.put("bar:" + name, g.bar(self.nodes[name]))
        return here


def build():
    t = Tour()
    dock = g.dock(HEAD, 0, g.dock_width(1 + PINNED))
    library = g.exclusive("library", HEAD, 0, *g.LIBRARY)

    # 1. The session has come up: no window, so the library is open over the dock (10.1).
    t.put("dock", dock)
    t.put("library", library)
    t.stop("start", [("shown", "dock"), ("shown", "library")], shot=True)
    t.put("dock", g.stepped_back(HEAD, dock))
    t.step("reach", 14, effector="hand_right", point=list(HAND))

    # 2. Looking at an application makes it bright.
    t.look_at("library", *g.library_icon(0))
    t.stop("hover", [("hot", "library", "app:" + PROBE)], shot=True)

    # 3. Pinching opens it: at 1.75 m in the direction of the library, which goes away (3.1, 3.4).
    t.click("library", "app:" + PROBE, *g.library_icon(0))
    probe = g.window(HEAD, *g.direction(HEAD, library.p), g.row_distance(0), *FIRST)
    t.take("library")
    t.put_window(PROBE, probe)
    # Right after the click: the application is awaited while the recording stands still, so no time has passed for the dock,
    # however long that takes. Until the probe has begun, the terminal is a field for text, and the keyboard may come by itself for a
    # moment (9.8).
    t.stop("opened", [("window", PROBE, *FIRST), ("shown", "bar:" + PROBE), ("hidden", "library"), ("probe", "size", 1),
                      ("hidden", "keyboard")])
    t.look(AWAY)
    t.put("dock", dock)
    t.step("wait", 60)  # the library goes within 0.26 s, then the window comes within 0.48 s and the dock within 0.72 s (3.11)
    t.stop("opened-still", [], shot=True)

    # 4. A click arrives in the application where the user looked.
    t.click(PROBE, None, 320, 240)
    t.stop("clicked", [("probe", "click-left", 1)], then=[("sh", "-c", RELOAD)])

    # 5. Held for a moment: the other mouse button.
    t.look_at(PROBE, 900, 260)
    t.press(PROBE, None, "long")
    t.grip(1.0)
    t.step("wait", 60)
    t.grip(0.0)
    t.stop("held", [("probe", "click-right", 1)])

    # 6. Pinch and move: the content follows the hand; the hand goes up, so the content below comes up.
    t.drag(PROBE, None, "drag", 640, 520, (0.0, 0.06, 0.0))
    t.stop("scrolled", [("probe", "wheel-down", 1)])

    # 7. The bar moves the window (3.2).
    by = (-0.14, 0.05, -0.07)
    begin = t.drag("bar:" + PROBE, "move", "move", *g.BAR_MOVE, by, frames=50)
    t.look(AWAY)
    t.put_window(PROBE, g.moved(probe, HEAD, g.BAR_MOVE, begin, g.add(HAND, by)))
    t.stop("moved", [], shot=True)

    # 8. A corner changes its size (3.3); the application gets the new resolution.
    probe = t.nodes[PROBE]
    corner = (probe.w + 5, probe.h + 5)
    gain = g.hand_gain(HEAD, probe.point(*corner), HAND)
    by = g.mul(g.add(g.mul(g.qrot(probe.q, (1.0, 0.0, 0.0)), -110 * probe.mpdp), g.mul(g.qrot(probe.q, (0.0, 1.0, 0.0)), 50 * probe.mpdp)), 1 / gain)
    begin = t.drag(PROBE, None, "resize", *corner, by, corner="lower_right")
    t.look(AWAY)
    size = g.resized(probe, g.mul(g.sub(g.add(HAND, by), begin), gain), True, True)
    t.put_window(PROBE, g.Node(probe.p, probe.q, probe.mpdp, *size))
    t.stop("resized", [("window", PROBE, *size), ("fits", *size)], shot=True)

    # 9. The palm of the left hand: a button appears beside it, a pinch opens the library in front (5.4, 6.1).
    t.step("parallel", 0, steps=[
        [{"do": "reach", "dur": 20 / RATE, "effector": "hand_left", "point": list(PALM)}],
        [{"do": "wrist", "dur": 20 / RATE, "effector": "hand_left", "yaw_deg": 180, "pitch_deg": 90}]])
    t.frames += 20
    t.look(palm_target())
    t.step("wait", 40)
    t.stop("palm", [("shown", "palm")], shot=True)
    t.press("palm", "home", "palm")
    t.grip(1.0, "hand_left")
    t.step("wait", 4)
    t.grip(0.0, "hand_left")
    t.step("parallel", 0, steps=[
        [{"do": "release", "dur": 20 / RATE, "effector": "hand_left"}],
        [{"do": "wrist", "dur": 20 / RATE, "effector": "hand_left", "yaw_deg": 0, "pitch_deg": 0}]])
    t.frames += 20
    t.look(AWAY)
    here = t.step_back()
    t.put("library", library)
    t.stop("home", [("shown", "library")])
    t.step("wait", 45)  # what is behind it steps back for 0.54 s and pales for 0.72 s
    t.stop("home-still", [], shot=True)

    # 10. A second application stands a little nearer in the same row (3.1).
    t.click("library", "app:" + FILES, *g.library_icon(1))
    t.take("library")
    files = g.window(HEAD, *g.direction(HEAD, library.p), g.row_distance(1), *FIRST)
    t.put_window(FILES, files)
    t.stop("files", [("window", FILES, *FIRST), ("shown", "bar:" + FILES), ("hidden", "library")])  # right after the click, as before
    t.look(AWAY)
    t.nodes.update(here)
    t.step("wait", 60)  # as before
    t.stop("two", [], shot=True, view=True)

    # A window in the hand lets through what is behind it (3.11). It goes back to where it was.
    by = (0.03, 0.02, 0.0)
    begin = t.hold("bar:" + FILES, "move", "move", *g.BAR_MOVE, by, frames=20)
    t.step("wait", 20)  # it takes 0.24 s
    t.put_window(FILES, g.moved(files, HEAD, g.BAR_MOVE, begin, g.add(HAND, by)))
    t.stop("carried", [], shot=True, seen=t.while_held(FILES, PROBE))
    t.step("carry", 20, effector="hand_right", to=[round(v, 6) for v in begin])
    t.step("wait", 4)
    t.grip(0.0)
    files = g.moved(files, HEAD, g.BAR_MOVE, begin, begin)  # but it faces the point that it has been turned around
    t.put_window(FILES, files)
    t.step("carry", 14, effector="hand_right", to=list(HAND))
    t.step("wait", 20)

    # 11. Minimised with the bar, brought back from the dock to where it was.
    t.click("bar:" + FILES, "min", *g.BAR_MIN)
    t.take_window(FILES)
    t.stop("minimised", [("hidden", FILES), ("hidden", "bar:" + FILES)])
    t.click("dock", "app:" + FILES, *g.dock_item(2, 1 + PINNED))
    t.put_window(FILES, files)
    t.look(AWAY)
    t.stop("restored", [("shown", FILES), ("shown", "bar:" + FILES)])

    # 12. The control centre comes from the dock. The first pinch on a window beside it closes it and does nothing else (3.4).
    control = g.exclusive("control", HEAD, 0, *g.CONTROL, dock)
    t.click("dock", "status", *g.dock_status(dock.w))
    t.look(AWAY)
    here = t.step_back()
    t.put("control", control)
    t.stop("control", [("shown", "control")])
    t.step("wait", 45)
    t.stop("control-still", [], shot=True)
    t.pinch_beside(PROBE, 100, 300)
    t.nodes = dict(here)
    t.step("wait", 26)  # they are back within 0.30 s
    t.stop("control-gone", [("hidden", "control")])

    # Once more, and closed with its button.
    t.click("dock", "status", *g.dock_status(dock.w))
    t.step_back()
    t.put("control", control)
    t.step("wait", 40)
    t.stop("control-again", [("shown", "control")])
    t.click("control", "close", *g.CONTROL_CLOSE)
    t.nodes = dict(here)
    t.step("wait", 45)
    t.stop("control-closed", [("hidden", "control")], then=[("psl-spacectl", "shell", "space 2")])

    # 13. Another space (3.12): the dock and the surroundings of that space (9.11), no window. Back again they stand where they were.
    here = dict(t.nodes)
    t.nodes = {"dock": dock}
    t.loaded("space", "studio", [("hidden", PROBE), ("hidden", FILES)])
    t.stop("space-still", [("around", "studio", 1)], shot=True, around=("studio", 0, 1), then=[("psl-spacectl", "shell", "space 1")])
    t.nodes = here
    t.stop("space-back", [("shown", PROBE), ("shown", FILES)])

    # 14. Two windows become one group (3.13): one of them is held with its bar beside the bar of the other one.
    by = (-0.14, 0.08, -0.07)
    assert g.bars_apart(HEAD, t.nodes["bar:" + FILES], t.nodes["bar:" + PROBE]) > 1  # as long as it is there it does not count
    begin = t.hold("bar:" + FILES, "move", "move", *g.BAR_MOVE, by, frames=40)
    t.step("wait", 60)  # it takes 0.75 s
    t.put_window(FILES, g.moved(files, HEAD, g.BAR_MOVE, begin, g.add(HAND, by)))
    assert g.bars_apart(HEAD, t.nodes["bar:" + FILES], t.nodes["bar:" + PROBE]) < 0.5
    t.stop("joining", [("around", "none", 0)], seen=t.while_held(FILES, PROBE))
    t.grip(0.0)
    t.step("carry", 14, effector="hand_right", to=list(HAND))
    t.take_window(FILES)
    front = t.nodes[PROBE]  # it stays there, but now both are arranged around the head
    front = g.Node(front.p, g.facing(HEAD, front.p, False), front.mpdp, front.w, front.h)
    t.put_window(PROBE, front)
    t.put(FILES, g.beside(HEAD, front, files, 1))  # it was at the right; there is one bar for both
    t.stop("joined", [("hidden", "bar:" + FILES)])
    t.step("wait", 45)  # it slides there within 0.66 s

    # They move together, and are arranged around the point that they have been turned around.
    by = (-0.03, 0.02, -0.02)
    begin = t.drag("bar:" + PROBE, "move", "move", *g.BAR_MOVE, by)
    t.look(AWAY)
    t.put_window(PROBE, g.moved(front, HEAD, g.BAR_MOVE, begin, g.add(HAND, by)))
    t.put(FILES, g.beside(g.pivot(HEAD), t.nodes[PROBE], files, 1))
    t.stop("together", [], shot=True)

    # A click on the bar opens its menu (9.6). Taken apart they stay where they are, and each has its own bar again.
    t.click("bar:" + PROBE, "move", *g.BAR_MOVE)
    t.put("menu", g.menu(t.nodes["bar:" + PROBE], 7))
    t.stop("menu", [("shown", "menu")])
    t.click("menu", "item:3", *g.menu_item(t.nodes["menu"], 3))
    t.take("menu")
    t.put_window(FILES, t.nodes[FILES])
    t.look(AWAY)
    t.stop("split", [("hidden", "menu"), ("shown", "bar:" + FILES)], then=[SET_PIN, ("psl-spacectl", "shell", "lock")])

    # 15. Locked: there is nothing but the pad (6.8). The PIN is pinched, and everything is where it was.
    here = dict(t.nodes)
    t.nodes = {"pin": g.pad(HEAD, 0)}
    t.stop("locked", [("shown", "pin"), ("hidden", "dock"), ("hidden", PROBE), ("hidden", FILES)])
    t.step("wait", 45)
    t.stop("locked-still", [], shot=True)
    for digit in PIN:
        t.click("pin", "key", *g.pad_key(digit))
    t.look(AWAY)
    t.nodes = here
    t.stop("unlocked", [("hidden", "pin"), ("shown", "dock"), ("shown", PROBE), ("shown", FILES)])
    t.step("wait", 80)
    t.stop("unlocked-still", [], shot=True)

    # 16. The user turns round and holds the crown: everything comes along (6.4).
    t.step("turn", 40, yaw_deg=35)
    t.head_yaw = 35.0
    t.stop("turned", [], then=[("psl-spacectl", "key", "crown", "down")])
    down = t.stops[-1]["frame"]
    turn = g.euler(35, 0)

    def turned(n):
        return g.Node(g.add(HEAD, g.qrot(turn, g.sub(n.p, HEAD))), g.qmul(turn, n.q), n.mpdp, n.w, n.h)
    was = dict(t.nodes)
    for name in list(t.nodes):
        t.put(name, turned(t.nodes[name]))

    def animated(name, seconds, drawn=None):
        """A stop so long after that: 0.5 s after the crown went down, one frame more or less"""
        t.step("wait", down + round((0.5 + seconds) * RATE) - 4 - t.frames)
        a = sorted(g.recentred(seconds + k / RATE) for k in (-1, 0, 1))
        t.stop(name, [], shot=True, seen={n: (a[0], a[-1]) for n in t.nodes}, drawn=drawn)
    animated("leaving", 0.10, was)  # the rules have moved it already, what is seen fades out where it was
    animated("arriving", 0.72)
    t.step("wait", 30)
    t.stop("recentered", [], shot=True, then=[("psl-spacectl", "key", "crown", "up")])
    t.step("wait", 4)

    # 17. Closed with the bar: the application ends, its display goes away.
    t.click("bar:" + FILES, "close", *g.BAR_CLOSE)
    t.take_window(FILES)
    t.look(AWAY)
    t.stop("closed", [("gone", FILES), ("gone", "bar:" + FILES)])
    t.step("wait", 26)
    t.stop("closed-still", [], shot=True, then=[WRITING])

    # 18. The cursor is in a field for text now: the keyboard comes by itself (9.8). Chinese is chosen, the pinyin is
    # spelled, and the word above the keys is taken.
    t.put("keyboard", g.keyboard(HEAD, t.head_yaw, t.nodes[PROBE], t.nodes["bar:" + PROBE]))
    t.stop("keyboard", [("shown", "keyboard")])
    t.step("wait", 26)
    t.stop("keyboard-still", [], shot=True)
    for k in ("language", *"nihao"):
        t.click("keyboard", "key", *g.key(k))
    t.look_at("keyboard", *g.FIRST_WORD)
    t.stop("words", [("hot", "keyboard", "key")], shot=True)  # psl-pinyin has been started for this
    t.press("keyboard", "key", "click")
    t.grip(1.0)
    t.step("wait", 4)
    t.grip(0.0)
    t.look(AWAY)
    t.stop("typed", [("typed", TEXT)], shot=True, then=[WRITING])
    t.take("keyboard")
    t.stop("keyboard-away", [("hidden", "keyboard")])
    t.step("wait", 20)
    t.stop("written", [], shot=True, then=[("psl-spacectl", "shell", "set environment lake")])

    # 19. Other surroundings: they open half way in front of the user, wherever that is (6.6), then all around.
    t.loaded("scenery-loaded", "lake")
    t.stop("scenery", [("around", "lake", 0.5)], shot=True, view=True, around=("lake", t.head_yaw, 0.5), then=[("psl-spacectl", "crown", "0.5")])
    front = t.head_yaw
    t.head_yaw += 45  # past the window, so that it stays in sight
    t.step("turn", 40, yaw_deg=t.head_yaw)
    t.stop("scenery-around", [("around", "lake", 1), ("hidden", "immersion")])  # the dial of the crown goes after 3 s
    t.step("wait", 26)
    t.stop("scenery-full", [], shot=True, around=("lake", front, 1),
           then=[("psl-spacectl", "shell", "set environment none"), ("psl-spacectl", "crown", "-1")])

    # 20. Another corner is pulled out so far that the window does not fit into the swapchains of the beginning any more (8.4). The
    # hand stands still before it lets go: the application has got its size by then, and beside the corner there is the drop (3.3).
    probe = t.nodes[PROBE]
    t.head_yaw = round(g.direction(HEAD, probe.p)[0], 1)  # so that all of it can be seen
    t.step("turn", 40, yaw_deg=t.head_yaw)
    t.stop("scenery-gone", [("around", "none", 0)])
    corner = (-5, probe.h + 5)
    gain = g.hand_gain(HEAD, probe.point(*corner), HAND)
    by = g.mul(g.add(g.mul(g.qrot(probe.q, (1.0, 0.0, 0.0)), -(WIDE - probe.w) / 2 * probe.mpdp), g.mul(g.qrot(probe.q, (0.0, 1.0, 0.0)), -40 * probe.mpdp)), 1 / gain)
    begin = t.hold(PROBE, None, "resize", *corner, by, corner="lower_left")
    t.step("wait", 16)  # its size changes every 0.2 s
    size = g.resized(probe, g.mul(g.sub(g.add(HAND, by), begin), gain), False, True)
    probe = g.Node(probe.p, probe.q, probe.mpdp, *size)
    t.put_window(PROBE, probe)
    t.put("corner", g.drop(probe, t.nodes["bar:" + PROBE], False, True))
    t.stop("wide", [("window", PROBE, *size), ("fits", *size)], shot=True, seen={**t.while_held(PROBE), "corner": (1, 1)})
    t.grip(0.0)
    t.take("corner")
    t.look(AWAY)
    t.head_yaw = front  # what starts again after this puts the dock in front of the head
    t.step("turn", 40, yaw_deg=front)
    t.stop("end")
    return t


def palm_target():
    """5.4: the point to look at for the button at the palm of the left hand. The simulator says where the palm is."""
    sys.path.insert(0, os.environ.get("PSL_SIM_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../../simulator")))
    from psl_sim import world
    q = g.euler(180, 90)
    palm = g.add(PALM, g.qrot(q, g.sub(world.hand_joints_local("left", 0.0)[0], world.pinch_point("left"))))
    n, f = g.qrot(q, (0.0, -1.0, 0.0)), g.qrot(q, (0.0, 0.0, -1.0))
    s = (n[1] * f[2] - n[2] * f[1], n[2] * f[0] - n[0] * f[2], n[0] * f[1] - n[1] * f[0])
    button = g.add(palm, g.add(g.mul(s, 0.078), g.add(g.mul(f, 0.058), g.mul(n, 0.052))))
    return g.add(g.mul(button, 0.75), g.mul(palm, 0.25))


def main():
    t = build()
    scenario = {"name": "shell-tour", "rate_hz": RATE, "start": {"pos": [HEAD[0], HEAD[2]], "height": HEAD[1]}, "controllers": False,
                "tail": 0.2, "steps": t.steps}
    plan = {"rate_hz": RATE, "head": HEAD, "stops": t.stops, "presses": t.presses, "text": TEXT}
    for name, what in (("shell-tour.json", scenario), ("shell-tour-plan.json", plan)):
        with open(os.path.join(sys.argv[1], name), "w") as f:
            json.dump(what, f, indent=1)
            f.write("\n")
    print("%d frames, %d stops, %d presses" % (t.frames, len(t.stops), len(t.presses)))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main()
