# SPDX-License-Identifier: BSL-1.0
"""Where the shell puts things, worked out from desktop/docs/05-shell.md without looking at shell_core.c.

Used to write the scenario of the end-to-end test (where does the user have to look?) and to judge its result. Only the
rules that this test needs. Section numbers refer to the document. Right-handed, metres, quaternions x y z w.
"""
import math

DP = 0.0008


def add(a, b): return tuple(x + y for x, y in zip(a, b))
def sub(a, b): return tuple(x - y for x, y in zip(a, b))
def mul(a, s): return tuple(x * s for x in a)
def dot(a, b): return sum(x * y for x, y in zip(a, b))
def norm(a): return math.sqrt(dot(a, a))
def dist(a, b): return norm(sub(a, b))
def unit(a): return mul(a, 1 / norm(a))
def cross(a, b): return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def qmul(a, b):
    return (a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1], a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
            a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3], a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2])


def qrot(q, v):
    r = qmul(qmul(q, (*v, 0.0)), (-q[0], -q[1], -q[2], q[3]))
    return r[:3]


def euler(yaw_deg, pitch_deg):
    """First pitch about X, then yaw about Y."""
    y, p = math.radians(yaw_deg) / 2, math.radians(pitch_deg) / 2
    return qmul((0.0, math.sin(y), 0.0, math.cos(y)), (math.sin(p), 0.0, 0.0, math.cos(p)))


def law(d, k):
    """2.2: metres per dp at a distance"""
    return DP * (0.8 * max(d, 0.4) + 0.1) / k


K_WINDOW = {"large": 0.839, "medium": 0.943, "small": 1.0}
K_WIDE = 0.79  # library, control, tasks, notes, spaces
K_OTHER = 0.839
EXCLUSIVE = ("library", "control", "tasks", "notes", "spaces")


def direction(head, p):
    """Yaw (left is positive) and elevation of a point seen from the head, degrees"""
    v = sub(p, head)
    return math.degrees(math.atan2(-v[0], -v[2])), math.degrees(math.atan2(v[1], math.hypot(v[0], v[2])))


def at(head, yaw_deg, elev_deg, d):
    y, e = math.radians(yaw_deg), math.radians(elev_deg)
    return add(head, (-math.sin(y) * math.cos(e) * d, math.sin(e) * d, -math.cos(y) * math.cos(e) * d))


def tilt(elev, panel):
    """2.3: how far a node seen at an elevation leans, in the same sense as the elevation"""
    if panel:
        return 0.0 if -10 <= elev <= 14 else elev
    if -10 <= elev <= 15:
        return 0.0
    if 15 < elev < 30:
        return elev * (elev - 15) / 15
    if -30 < elev < -10:
        return elev * (-10 - elev) / 20
    return elev


class Node:
    """A rectangle in the room: centre, orientation, metres per dp, size in dp."""

    def __init__(self, p, q, mpdp, w, h):
        self.p, self.q, self.mpdp, self.w, self.h = tuple(p), tuple(q), mpdp, w, h

    def point(self, x, y):
        """The room position of a point given in dp from the upper left corner"""
        return add(self.p, qrot(self.q, ((x - self.w / 2) * self.mpdp, (self.h / 2 - y) * self.mpdp, 0.0)))

    def meet(self, o, d):
        """Where a ray meets the plane of the node: (distance, x, y) in dp, or None from behind"""
        n = qrot(self.q, (0.0, 0.0, 1.0))
        c = dot(n, d)
        if c >= -1e-9:
            return None
        t = dot(n, sub(self.p, o)) / c
        if t <= 0:
            return None
        v = sub(add(o, mul(d, t)), self.p)
        x, y = dot(v, qrot(self.q, (1.0, 0.0, 0.0))), dot(v, qrot(self.q, (0.0, 1.0, 0.0)))
        return t, x / self.mpdp + self.w / 2, self.h / 2 - y / self.mpdp


def facing(head, p, panel):
    yaw, elev = direction(head, p)
    # The front (+Z) looks back at the head: a node that is seen above the horizon leans its face down.
    return euler(yaw, tilt(elev, panel))


def panel(kind, head, yaw, elev, d, w, h):
    p = at(head, yaw, elev, d)
    return Node(p, facing(head, p, True), law(d, K_WIDE if kind in EXCLUSIVE else K_OTHER), w, h)


def dock(head, yaw, w, h=292):
    """3.5, for a head that is not raised. 76 dp above and below its two rows are empty, but for the grip (9.2)"""
    p = at(head, yaw, -31, 1.765)
    return Node(p, euler(yaw, -31), law(1.765, K_OTHER), w, h)


def exclusive(kind, head, yaw, w, h, from_node=None):
    """3.4, for a head that is not raised; from_node: the dock, or None"""
    if from_node:
        yaw, elev = direction(head, from_node.p)
        elev += -30 if elev > 0 else 30
        return panel(kind, head, yaw, elev, 1.5, w, h)
    return panel(kind, head, yaw, -2, 1.5, w, h)


def row_distance(n):
    """3.1"""
    return 0.45 + 1.30 * 0.95 ** n


def window(head, yaw, elev, d, w, h, k=K_WINDOW["large"]):
    p = at(head, yaw, elev, d)
    return Node(p, facing(head, p, False), law(d, k), w, h)


def bar(win, w=300, h=104):
    """3.6: under the lower edge of a window; 2.2: its dp is that of the window"""
    down = qrot(win.q, (0.0, -1.0, 0.0))
    return Node(add(win.p, mul(down, (win.h + h) / 2 * win.mpdp)), win.q, win.mpdp, w, h)


def beside(centre, main, other, side):
    """3.13: a window that is grouped with main, at its right (1) or left (-1). It is main turned about an axis through the
    centre of the group that goes the way main stands, so far that 5 degrees are between their edges."""
    d = dist(centre, main.p)
    half = [math.degrees(math.atan(w / 2 * main.mpdp / d)) for w in (main.w, other.w)]
    a = -side * math.radians(sum(half) + 5) / 2
    turn = (*mul(qrot(main.q, (0.0, 1.0, 0.0)), math.sin(a)), math.cos(a))
    return Node(add(centre, qrot(turn, sub(main.p, centre))), qmul(turn, main.q), main.mpdp, other.w, other.h)


def bars_apart(head, held, other):
    """3.13: how far one bar is from another as the head sees them; up to 1 is near enough to join their windows. That is 150
    dp to a side and 100 up or down, 21 to a degree."""
    (yaw0, elev0), (yaw1, elev1) = direction(head, held.p), direction(head, other.p)
    return max(abs(yaw0 - yaw1) * math.cos(math.radians(elev1)) * 21 / 150, abs(elev0 - elev1) * 21 / 100)


def menu(win_bar, items):
    """3.6, 9.7: the menu of a bar hangs from it, 20 dp in front of it. How wide it is depends on the words in it; its middle
    does not."""
    h = 8 + MENU_ROW * items + 8
    p = add(win_bar.point(win_bar.w / 2, MENU_AT + h / 2), qrot(win_bar.q, (0.0, 0.0, 20 * win_bar.mpdp)))
    return Node(p, win_bar.q, win_bar.mpdp, 300, h)


def pad(head, yaw):
    """3.7, for a head that is not raised: where the PIN is typed"""
    return Node(at(head, yaw, -10, 0.45), euler(yaw, -10), law(0.45, K_OTHER), 420, 508)


def keyboard(head, head_yaw, win, win_bar):
    """3.8, for a head that is not raised: below the bar of the window with the focus, 0.45 m away. That is the place of the keys:
    the row of words (9.8) is above them."""
    yaw, low = direction(head, win.p)[0], direction(head, win_bar.point(win_bar.w / 2, win_bar.h))[1] - 13.2
    aside = (yaw - head_yaw + 180) % 360 - 180
    assert abs(low + 30) > 0.5 and abs(aside) < 39.5  # else the slightest difference would put it somewhere else
    keys = panel("keyboard", head, head_yaw + aside / (1 if low > -30 else 4.5), max(-45, low), 0.45, 744, 400)
    return Node(add(keys.p, qrot(keys.q, (0.0, 32 * keys.mpdp, 0.0))), keys.q, keys.mpdp, 744, 464)


def ease(x):
    """3.11: the curve of all animations, cubic-bezier(0.3, 0, 0.2, 1)"""
    lo, hi = 0.0, 1.0
    for _ in range(40):
        t = (lo + hi) / 2
        if 3 * (1 - t) ** 2 * t * 0.3 + 3 * (1 - t) * t * t * 0.2 + t ** 3 < x:
            lo = t
        else:
            hi = t
    return 3 * (1 - hi) * hi * hi + hi ** 3


def carried(head, win):
    """3.11: how much is seen of a window that the user holds, and of its bar"""
    return 1 - (0.3 + 0.4 / (1 + math.exp(-3 * (dist(head, win.p) - 2.4))))


def recentred(seconds):
    """3.11: how much is seen of everything so long after it was put in front of the user again: first it goes away where it
    was, then there is nothing, then it comes where it is now."""
    return 1 - ease(seconds / 0.30) if seconds < 0.30 else ease(max(0.0, seconds - 0.60) / 0.48) if seconds < 1.08 else 1.0


def hand_gain(head, held, hand):
    """3.3: how much further than the hand a corner goes"""
    return max(1.0, dist(head, held) / max(dist(head, hand), 0.2))


def drag_gain(head, held):
    """4.4: the same for sliders, scrolling and pulling inside a window"""
    return 0.84 * (1 + 2 * dist(head, held))


def pivot(head):
    """3.2: what a hand and the window that it moves turn around, for a head that looks along -Z"""
    return add(head, (0.0, -0.02, 0.08))


def moved(win, head, held, hand0, hand1):
    """3.2: where a window is let go. A hand has taken hold of its bar, at the point held (dp), and has gone from hand0, where the
    movement began (4.4), to hand1; the head was at rest. The held point turns around the pivot as the hand does, and goes farther away
    as the hand does; the window hangs on it, turns to the pivot and changes its size."""
    c = pivot(head)
    frames = []
    for hand in (hand0, hand1):  # to the right, up, back
        back = unit(sub(c, hand))
        right = unit(cross((0.0, 1.0, 0.0), back))
        frames.append((right, cross(back, right), back))

    def turned(v):
        x, y, z = (mul(new, dot(old, v)) for old, new in zip(*frames))
        return add(add(x, y), z)
    point = bar(win).point(*held)
    far = ((1 + 4 * dist(c, point)) * math.exp(4 * 1.9 * (dist(c, hand1) - dist(c, hand0))) - 1) / 4
    d0 = dist(head, win.p)
    want, p, node = add(c, mul(turned(unit(sub(point, c))), far)), add(c, turned(sub(win.p, c))), win
    for _ in range(60):
        node = Node(p, facing(c, p, False), win.mpdp * law(dist(head, p), 1) / law(d0, 1), win.w, win.h)
        p = add(p, sub(want, bar(node).point(*held)))
    assert dist(p, node.p) < 1e-6
    assert 0.45 < dist(head, node.p) < 11
    return node


def resized(win, by, right, lower):
    """3.3: size in dp after a corner has been pulled so far (metres in the room); even numbers"""
    dx, dy = dot(by, qrot(win.q, (1.0, 0.0, 0.0))) / win.mpdp, -dot(by, qrot(win.q, (0.0, 1.0, 0.0))) / win.mpdp
    w, h = win.w + 2 * dx * (1 if right else -1), win.h + 2 * dy * (1 if lower else -1)
    return 2 * round(min(2700, max(320, w)) / 2), 2 * round(min(1800, max(180, h)) / 2)


def drop(win, win_bar, right, lower):
    """3.3: the drop at a corner of a window. It is drawn for the lower right one, with its upper left corner on that of the window; for
    the others it is turned around that point. 2.2: its dp is that of the window, as that of the bar is."""
    a = math.radians({(True, True): 0, (True, False): 90, (False, False): 180, (False, True): -90}[right, lower]) / 2
    q = qmul(win.q, (0.0, 0.0, math.sin(a), math.cos(a)))
    middle = qrot(q, (20 * win_bar.mpdp, -20 * win_bar.mpdp, 0.0))
    return Node(add(win.point(win.w if right else 0, win.h if lower else 0), middle), q, win_bar.mpdp, 40, 40)


def stepped_back(head, node):
    """3.4: how a window or the dock stands while a panel is open that is nearer than it"""
    d = max(0.05, 1.5 * 0.01 / 0.45 * (dist(head, node.p) - 0.45))
    return Node(sub(node.p, mul(qrot(node.q, (0.0, 0.0, 1.0)), d)), node.q, node.mpdp, node.w, node.h)


# Section 9: places inside the panels (dp)
LIBRARY = (1128, 880)


def library_icon(i):
    """Middle of the icon of entry i on its page"""
    return 168 + 168 * (i % 5) + 60, 229 + 144 * (i // 5) + 44


def dock_width(items, separators=0):
    return min(1428, max(420, 40 + 76 * items + 20 * separators))


def dock_item(i, items, separators=0, after_separator=False):
    """Middle of item i of the icon row (0: the library button), when they are not shrunk"""
    left = (dock_width(items, separators) - (76 * items + 20 * separators)) / 2
    return left + 76 * i + 38 + (20 if after_separator else 0), 120


def dock_status(width):
    """Middle of the capsule with the time: two buttons are at its left, one is at its right"""
    return width / 2 - 164 + 2 * 56 + 80, 192


CONTROL, CONTROL_HOME, CONTROL_CLOSE = (740, 592), (370, 484), (370, 564)
BAR_MOVE, BAR_CLOSE, BAR_MIN = (150, 52), (90, 52), (210, 52)
FIRST_WORD = (48, 40)
MENU_ROW, MENU_AT = 48, 107  # its upper edge on the bar


def menu_item(node, i):
    """Middle of a line of a menu"""
    return node.w / 2, 8 + MENU_ROW * i + MENU_ROW / 2


def pad_key(c):
    """Middle of a digit of the pad: three columns, the 0 is in the middle of the last row"""
    i = "123456789 0".index(c)
    return 32 + 124 * (i % 3) + 54, 172 + 80 * (i // 3) + 32


def key(c):
    """Middle of a letter or digit of the keyboard, or of the key that changes the language"""
    if c == "language":
        return 138, 364
    for row, (left, keys) in enumerate(((72, "1234567890"), (72, "qwertyuiop"), (105, "asdfghjkl"), (138, "zxcvbnm"))):
        if c in keys:
            return left + 66 * keys.index(c) + 33, 108 + 64 * row
    raise ValueError(c)
