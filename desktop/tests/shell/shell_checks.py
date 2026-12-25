# SPDX-License-Identifier: BSL-1.0
"""外壳场景（container-shell、desktop-shell）的判定，由 tests/in-container/checks.py 调用。

预期全部来自 tour.py 写的计划（用 geometry.py 按 docs/05-shell.md 算出来的），实际来自四处互相独立的材料：
  事件    psl-spaced 的事件记录：按下的先后、对象、区域、结果，送进应用的指针事件
  节点    每一站 psl-spacectl nodes 的输出：看得见的是哪些，位姿和大小
  画面    头显输出的截屏。用计划里的位姿（不用 psl-spaced 报的）和每个节点的参考图，把每个采样点应有的颜色算出来再比：
          后画的盖住先画的，半透明的在线性光里混合，什么都没有的地方是黑的
  应用    终端里的 probe.py 记下的鼠标、按键、窗口大小；sway 的窗口树和输出表
"""
import json, math, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "../in-container")]
import geometry as g, tour

STEP = 24           # 画面上采样点的间隔（像素）
TOL = 16            # 每通道容差
MARK = (512, 8)     # 左下角帧号标记带的宽和高（像素），不比
FLAT = 20           # 参考图里一个点周围的通道极差不超过它才比
POS_TOL = 0.004     # 节点位置（米）
ANG_TOL = 0.25      # 节点朝向（度）
EXTRA = ("tip", "corner", "cursor", "toast")    # 可以看得见而不在计划里的节点；短提示按自己的钟走，到那一站还在不在说不准
CORNER_DP = 32      # 窗口圆角的半径
BEHIND, PALE = ("window", "bar", "corner", "dock"), 0.5     # 有一个面板在，后面的这些只看得见一半；有一个模态的在，后面的面板也是（3.4）

LIN = [((c / 255 + 0.055) / 1.055) ** 2.4 if c > 10 else c / 255 / 12.92 for c in range(256)]


def encode(v):
    v = min(1.0, max(0.0, v))
    return 255 * (12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055)


class Picture:
    """PPM (P6) or PAM (P7, RGB_ALPHA): what psl-spaced hands to the runtime for a node; premultiplied, sRGB bytes."""

    def __init__(self, path):
        with open(path, "rb") as f:
            data = f.read()
        if data[:2] == b"P7":
            head, _, body = data.partition(b"ENDHDR\n")
            kv = dict(line.split(b" ", 1) for line in head.splitlines()[1:] if b" " in line)
            self.w, self.h, self.n = int(kv[b"WIDTH"]), int(kv[b"HEIGHT"]), int(kv[b"DEPTH"])
        else:
            m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", data)
            if not m:
                raise ValueError("%s: neither PPM nor PAM" % path)
            self.w, self.h, self.n, body = int(m[1]), int(m[2]), 3, data[m.end():]
        if len(body) < self.w * self.h * self.n:
            raise ValueError("%s is too short" % path)
        self.px = body

    def around(self, u, v, r):
        """The mean (r, g, b, a) of the square of 2r+1 pixels around a point and the largest range of a channel; None at the edge."""
        x, y = int(u * self.w), int(v * self.h)
        if x < r or y < r or x + r >= self.w or y + r >= self.h:
            return None
        n, px = self.n, self.px
        lo, hi, tot = [255] * n, [0] * n, [0] * n
        for yy in range(y - r, y + r + 1):
            i = (yy * self.w + x - r) * n
            for k in range(i, i + (2 * r + 1) * n, n):
                for c in range(n):
                    p = px[k + c]
                    tot[c] += p
                    if p < lo[c]: lo[c] = p
                    if p > hi[c]: hi[c] = p
        cnt = (2 * r + 1) ** 2
        mean = [t / cnt for t in tot]
        return mean + ([255.0] if n == 3 else []), max(b - a for a, b in zip(lo, hi))


def from_plan(d):
    return g.Node(d["p"], d["q"], d["mpdp"], d["w"], d["h"])


def drawing_order(nodes, kinds, head):
    """3.10: ids from first to last drawn. nodes: id -> geometry.Node"""
    after = {"dock": 1, "library": 2, "control": 2, "tasks": 2, "notes": 2, "spaces": 2, "menu": 3, "tip": 3.5, "keyboard": 4,
             "dialog": 5, "power": 5, "pin": 5, "setup": 5, "popup": 6, "lesson": 6, "toast": 6, "volume": 6, "immersion": 6,
             "palm": 7, "cursor": 8}

    def key(name):
        kind = kinds[name]
        if kind == "window":
            return 0, -g.dist(head, nodes[name].p), 0
        if kind == "bar":
            return 0, -g.dist(head, nodes[name[4:]].p), 1
        if kind == "corner":    # it goes with its window, too; the walk has one only while there is no other window
            return 0, 0, 0
        return after.get(kind, 9), 0, 0
    return sorted(nodes, key=key)


def in_corner(node, x, y):
    """Whether a point (dp) is cut off by the round corners of a window; None: too close to the edge of the cut to tell"""
    cx = CORNER_DP - x if x < CORNER_DP else x - (node.w - CORNER_DP) if x > node.w - CORNER_DP else 0
    cy = CORNER_DP - y if y < CORNER_DP else y - (node.h - CORNER_DP) if y > node.h - CORNER_DP else 0
    if cx <= 0 or cy <= 0:
        return False
    d = math.hypot(cx, cy) - CORNER_DP
    return None if abs(d) < 3 else d > 0


class Around:
    """6.6: the picture around the user, from the whole of it (scenery.c), where its front is and how much is drawn of it."""
    W, H = 1024, 512

    def __init__(self, name, yaw_deg, value):
        with open(os.path.join(os.environ.get("REC_DIR", "/rec"), "shell-tour", name + ".bgra"), "rb") as f:
            self.px = f.read()
        assert len(self.px) == self.W * self.H * 4
        self.q = g.euler(-yaw_deg, 0)
        self.half = math.radians(99 * value if value <= 0.9 else 89.1 + 909 * (value - 0.9))
        self.edge = math.radians(12) if value < 1 else 0

    def light(self, d):
        """What is seen of it in a direction of the room: linear light that is multiplied with the second value, how much of
        what is behind it hides; None when it cannot be told"""
        x, y, z = g.qrot(self.q, g.mul(d, 1 / g.norm(d)))
        angle = math.acos(max(-1.0, min(1.0, -z)))
        a = 1.0
        if self.edge:
            s = min(1.0, max(0.0, (self.half - angle) / self.edge))
            a = s * s * (3 - 2 * s)
        if a == 0:
            return [0.0, 0.0, 0.0], 0.0
        # A row is an angle from the front, the middle column is above it, then it goes on to the right (environment.h).
        col, row = int((math.atan2(x, y) / (2 * math.pi) + 0.5) * self.W), int(angle / math.pi * self.H)
        near = [self.px[i:i + 3] for r in range(max(0, row - 1), min(self.H, row + 2)) for i in
                (4 * (r * self.W + (col + c) % self.W) for c in (-1, 0, 1))]
        if max(max(p[k] for p in near) - min(p[k] for p in near) for k in range(3)) > FLAT:
            return None
        return [a * sum(LIN[p[k]] for p in near) / len(near) for k in (2, 1, 0)], a


class Scene:
    """What one eye should see: the nodes of the plan with their pictures. around: an Around, or None; room: behind all of it
    there is something that the plan does not know."""

    def __init__(self, view, head, nodes, kinds, refs, seen=None, around=None, room=False):
        self.v, self.nodes, self.kinds, self.refs, self.much, self.around, self.room = view, nodes, kinds, refs, seen or {}, around, room
        self.right = view.rot == "right"
        self.w, self.h = (view.rect[3], view.rect[2]) if self.right else (view.rect[2], view.rect[3])
        self.eye = g.add(head[0], g.qrot(head[1], view.pos))
        self.q = g.qmul(head[1], view.ori)
        self.per_px = (view.tr - view.tl) / self.w      # tangent per pixel
        self.order = drawing_order(nodes, kinds, head[0])
        there = set(kinds.values())
        pale = g.EXCLUSIVE + BEHIND if there & {"dialog", "power", "pin"} else BEHIND if there & set(g.EXCLUSIVE) else ()
        self.plain = {n: PALE if kinds[n] in pale else 1 for n in nodes}    # what is seen of it without an animation
        self.axes = {n: [g.qrot(nodes[n].q, e) for e in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))] for n in nodes}

    def pixel(self, p):
        """Where a point of the room is seen, or None"""
        e = g.qrot((-self.q[0], -self.q[1], -self.q[2], self.q[3]), g.sub(p, self.eye))
        if e[2] > -0.05:
            return None
        v = self.v
        x, y = (e[0] / -e[2] - v.tl) / (v.tr - v.tl) * self.w, (v.tu - e[1] / -e[2]) / (v.tu - v.td) * self.h
        return (x, y) if 4 <= x < self.w - 4 and 4 <= y < self.h - 4 else None

    def colour(self, x, y):
        """-> ((r, g, b), id of the topmost node that shows there or None), or None when it cannot be told"""
        v = self.v
        d = g.qrot(self.q, (v.tl + (x + 0.5) / self.w * (v.tr - v.tl), v.tu - (y + 0.5) / self.h * (v.tu - v.td), -1.0))
        behind = self.around.light(d) if self.around else ([0.0, 0.0, 0.0], 0.0)
        out, top, unsure = behind[0] if behind else None, None, behind is None or self.room and behind[1] < 1
        out = out or [0.0, 0.0, 0.0]
        for name in self.order:
            n, (ax, ay, az) = self.nodes[name], self.axes[name]
            c = g.dot(az, d)
            if c >= -1e-9:
                continue
            rel = g.sub(n.p, self.eye)
            t = g.dot(az, rel) / c
            if t <= 0:
                continue
            hit = g.sub(g.mul(d, t), rel)
            nx, ny = g.dot(hit, ax) / n.mpdp + n.w / 2, n.h / 2 - g.dot(hit, ay) / n.mpdp
            foot = self.per_px * t / n.mpdp     # dp of the node under one pixel
            edge = min(nx, ny, n.w - nx, n.h - ny)
            if edge < -3 * foot:
                continue
            cut = in_corner(n, nx, ny) if self.kinds[name] == "window" and edge >= 0 else False
            if cut:
                continue
            ref = self.refs.get(name)
            s = None if edge < 3 * foot or cut is None or ref is None else \
                ref.around(nx / n.w, ny / n.h, max(1, min(12, int(math.ceil(1.5 * foot * ref.w / n.w)))))
            if s is None or s[1] > FLAT:
                unsure = True
                continue
            rgba = s[0]
            if rgba[3] < 1 and max(rgba[:3]) < 1:
                continue
            much = self.much.get(name, self.plain[name])
            a = rgba[3] / 255 * much
            out = [LIN[int(rgba[k] + 0.5)] * much + (1 - a) * out[k] for k in range(3)]
            if a > 0.99:
                unsure = False      # whatever is below does not matter
            top = name
        return None if unsure else ([encode(c) for c in out], top)

    def seen(self, img, x, y):
        x0, y0 = self.v.rect[:2]
        x, y = (x0 + self.h - 1 - y, y0 + x) if self.right else (x0 + x, y0 + y)
        if x < MARK[0] + 2 and y >= img.h - MARK[1] - 2:
            return None
        got = img.box(x, y, 1)
        return got and got[0]


def predict(img, views, head, nodes, kinds, refs, step=STEP, **more):
    """Compares a picture with what the plan says. nodes: id -> geometry.Node; head: (position, quaternion); more: for Scene.
    -> {"per": {(id, eye): [right, compared]}, "edge": the same for points just inside and outside of the edges,
        "empty": [right, compared], "worst": [...]}"""
    res = {"per": {(n, e): [0, 0] for n in nodes for e in range(len(views))}, "edge": {(n, e): [0, 0] for n in nodes for e in range(len(views))},
           "empty": [0, 0], "worst": []}

    def compare(scene, ei, x, y, edge_of=None):
        want = scene.colour(x, y)
        if want is None:
            return
        want, top = want
        if edge_of is None and top is not None and max(want) <= TOL + 10:
            return              # cannot be told from the black ground
        got = scene.seen(img, x, y)
        if got is None:
            return
        ok = all(abs(got[k] - want[k]) <= TOL for k in range(3))
        cnt = res["edge"][(edge_of, ei)] if edge_of is not None else res["empty"] if top is None else res["per"][(top, ei)]
        cnt[0] += ok
        cnt[1] += 1
        if not ok and len(res["worst"]) < 400:
            res["worst"].append((edge_of or top, ei, x, y, [round(c) for c in want], [round(c) for c in got]))
    for ei, view in enumerate(views):
        scene = Scene(view, head, nodes, kinds, refs, **more)
        for y in range(step // 2, scene.h, step):
            for x in range(step // 2, scene.w, step):
                compare(scene, ei, x, y)
        for name, n in nodes.items():
            foot = scene.per_px * g.dist(scene.eye, n.p) / n.mpdp
            for k in range(144 if min(n.w, n.h) < 2 * step * foot else 0):  # so small that the grid may miss it
                p = scene.pixel(n.point((k % 12 + 0.5) / 12 * n.w, (k // 12 + 0.5) / 12 * n.h))
                if p:
                    compare(scene, ei, int(p[0]), int(p[1]))
            for k in range(16):
                s = 0.06 + 0.88 * (k + 0.5) / 16
                for out in (-4.5 * foot, 4.5 * foot):
                    for x, y in ((s * n.w, -out), (s * n.w, n.h + out), (-out, s * n.h), (n.w + out, s * n.h)):
                        p = scene.pixel(n.point(x, y))
                        if p:
                            compare(scene, ei, int(p[0]), int(p[1]), name)
    return res


def judge(res, nodes, need, empty=200):
    """-> (ok, reasons). need: id -> least number of compared points over both eyes; empty: of those where no node is."""
    why = []

    def add(what, name):
        return [sum(c[i] for (n, _), c in res[what].items() if n == name) for i in (0, 1)]
    for n in nodes:
        right, total = add("per", n)
        if total < need.get(n, 1):
            why.append("%s 只有 %d 个点可比" % (n, total))
        elif right < 0.96 * total:
            why.append("%s 只有 %d / %d 个点颜色对" % (n, right, total))
        right, total = add("edge", n)
        if right < 0.93 * total:
            why.append("%s 的边只有 %d / %d 个点颜色对" % (n, right, total))
    if res["empty"][1] < empty:
        why.append("空白处只有 %d 个点可比" % res["empty"][1])
    elif res["empty"][0] < 0.995 * res["empty"][1]:
        why.append("空白处有 %d / %d 个点颜色不对" % (res["empty"][1] - res["empty"][0], res["empty"][1]))
    return not why, why


def need_points(nodes, kinds, eyes=2):
    """How many points of a node have to be comparable: big ones many, small ones a few."""
    return {n: {"window": 150, "library": 20, "control": 50, "pin": 50, "dock": 10, "bar": 0}.get(kinds[n], 0.5) * eyes for n in nodes}


# ---------- 事件 ----------
def presses(events):
    """The events file -> one summary per press, in the form of tour.py's list"""
    out, cur = [], None

    def end():
        nonlocal cur
        if cur:
            out.append(cur)
        cur = None
    for e in events:
        kind, phase = e.get("type"), e.get("phase")
        if kind == "down":
            end()
            cur = {"object": e["object"], "region": e.get("region"), "corner": None, "result": "palm" if e.get("by") == "palm" else "nothing", "frame": e["frame"]}
        elif kind == "resize" and phase == "begin":
            end()
            cur = {"object": e["object"], "region": None, "corner": e.get("corner"), "result": "resize", "frame": e["frame"]}
        elif kind == "resize" and phase == "end":
            end()
        elif cur and kind == "long":
            cur["result"] = "long"
        elif cur and kind == "drag" and phase == "begin":
            cur["result"] = "held drag" if cur["result"] == "long" else "drag"
        elif cur and kind == "move" and phase == "begin":
            cur["result"] = "move"
        elif cur and kind == "click":
            cur["result"] = "click"
            end()
        elif cur and kind == "up":
            end()
    end()
    return out


def same_press(a, b):
    late = 48 if b["result"] == "resize" else 12    # a press on a corner is only reported when the hand has moved (4.4)
    corner = {None: None, 0: "upper_left", 1: "upper_right", 2: "lower_left", 3: "lower_right"}.get(a["corner"], a["corner"])
    return a["object"] == b["object"] and a["region"] == b["region"] and a["result"] == b["result"] and corner == b["corner"] and 0 <= a["frame"] - b["frame"] <= late


# ---------- 节点 ----------
def angle(a, b):
    c = min(1.0, abs(sum(x * y for x, y in zip(a, b))))
    return math.degrees(2 * math.acos(c))


def compare_nodes(want, got, corners_dp=4):
    """want: plan (id -> dict), got: id -> dict of the nodes command. -> (reasons, largest distance, largest angle)"""
    why, dp, da = [], 0.0, 0.0
    for name, w in want.items():
        n = got.get(name)
        if n is None or not n["visible"]:
            why.append("%s 不在" % name)
            continue
        p, a = g.dist(w["p"], n["p"]), angle(w["q"], n["q"])
        dp, da = max(dp, p), max(da, a)
        if p > POS_TOL:
            why.append("%s 的位置差 %.1f 毫米" % (name, p * 1000))
        if a > ANG_TOL:
            why.append("%s 的朝向差 %.2f°" % (name, a))
        wide = w["w"] or n["w"]  # how wide a menu is depends on its words
        if abs(n["w"] - wide) > corners_dp or abs(n["h"] - w["h"]) > corners_dp:
            why.append("%s 的大小是 %gx%g，应是 %gx%g" % (name, n["w"], n["h"], wide, w["h"]))
        elif abs(n["w_m"] / n["w"] / w["mpdp"] - 1) > 0.003:
            why.append("%s 的每 dp 米数是 %.6f，应是 %.6f" % (name, n["w_m"] / n["w"], w["mpdp"]))
    for name, n in got.items():
        if n["visible"] and name not in want and n["kind"] not in EXTRA and not (n["kind"] == "palm"):
            why.append("多出 %s" % name)
    return why, dp, da


def jsonl(text):
    return [json.loads(line) for line in text.splitlines() if line.startswith("{")]


# ---------- 场景 ----------
def read(d, name):
    try:
        with open(os.path.join(d, name), errors="replace") as f:
            return f.read()
    except OSError:
        return ""


VIEW = (2048, 1536)     # 8.8


def picture_check(rep, d, tag, stop, views, label, expect=True, change=None, more=0, turned=0):
    """The picture of a stop against the plan; views None: the one that psl-spaced has made itself (8.8). change: a function that
    spoils the nodes, for the cases that have to fail; more: is added to how much is seen of them; turned: degrees that are
    added to the front of the surroundings."""
    import checks
    got = {n["id"]: n for n in jsonl(read(d, "%s%s-nodes.jsonl" % (tag, stop["name"])))}
    nodes = {n: from_plan(w) for n, w in (stop["drawn"] or stop["nodes"]).items()}
    kinds = {n: got[n]["kind"] if n in got else "window" for n in nodes}
    head = (tuple(stop["head"]["p"]), g.euler(stop["head"]["yaw_deg"], 0))
    # What may be there besides the plan is taken from where psl-spaced says it is.
    for n, node in got.items():
        if node["visible"] and n not in nodes:
            nodes[n], kinds[n] = g.Node(node["p"], node["q"], node["w_m"] / node["w"], node["w"], node["h"]), node["kind"]
    if change:
        nodes = change(dict(nodes))
    refs = {}
    for n in nodes:
        try:
            refs[n] = Picture(os.path.join(d, "%s%s-ref-%s.pam" % (tag, stop["name"], n.replace(":", "."))))
        except (OSError, ValueError):
            pass
    own = views is None
    if own:     # one eye between the two, 90 degrees from left to right
        up = math.atan(VIEW[1] / VIEW[0])
        views = [checks.View((0, 0, 0), (0, 0, 0, 1), (-math.pi / 4, math.pi / 4, up, -up), (0, 0, *VIEW))]
    try:
        img = checks.Image(os.path.join(d, "%s%s%s.ppm" % (tag, stop["name"], "-view" if own else "")))
    except (OSError, ValueError) as e:
        return rep.check(False, label, str(e))
    if (img.w, img.h) != (sum(v.rect[2] for v in views), views[0].rect[3]):
        return rep.check(False, label, "截屏是 %dx%d" % (img.w, img.h))
    # How far an animation has come: from psl-spaced, within what the plan allows (scenario()).
    seen = {n: min(1.0, max(0.0, got[n]["a"] + more)) for n in nodes if n in got} if stop["seen"] else {}
    around = stop["around"] and Around(stop["around"][0], stop["around"][1] + turned, stop["around"][2])
    res = predict(img, views, head, nodes, kinds, refs, seen=seen, around=around, room=own)
    ok, why = judge(res, nodes, need_points(nodes, kinds, len(views)), 0 if own and not around else 200)
    parts = []
    for n in nodes:
        c = [sum(res["per"][(n, e)][i] for e in range(len(views))) for i in (0, 1)]
        e = [sum(res["edge"][(n, e)][i] for e in range(len(views))) for i in (0, 1)]
        parts.append("%s %d/%d 边 %d/%d" % (n, *c, *e))
    detail = "；".join(why) if why else "%s；空白 %d/%d" % ("，".join(parts), *res["empty"])
    if expect:
        rep.check(ok, label, detail)
        if not ok:
            for w in res["worst"][:6]:
                rep.note("  不对的点：%s 眼 %d (%d, %d) 应是 %s，实际 %s" % w)
    else:
        rep.check(not ok, label, detail)
    return ok


def drop_sides(d, tag, stop, views, turned=0):
    """3.3: the drop is round but for its tip, which points at the corner of the window. How bright the picture is a little outside
    of the round part: towards the corner, then the other three ways round; for every eye that sees all of it. turned: degrees."""
    import checks
    drop = from_plan(stop["nodes"]["corner"])
    a = math.radians(turned) / 2
    drop.q = g.qmul(drop.q, (0.0, 0.0, math.sin(a), math.cos(a)))
    try:
        img = checks.Image(os.path.join(d, tag + stop["name"] + ".ppm"))
    except (OSError, ValueError):
        return []
    out = []
    for view in views:
        scene = Scene(view, (tuple(stop["head"]["p"]), g.euler(stop["head"]["yaw_deg"], 0)), {}, {}, {})
        at = [scene.pixel(drop.point(20 + x, 20 + y)) for x, y in ((-10, -10), (10, -10), (10, 10), (-10, 10))]
        if all(at):
            out.append([round(max(scene.seen(img, int(x), int(y)))) for x, y in at])
    return out


def keep_thumbnail(d, name):
    """The pictures take 50 MB for every stop: only a small copy stays, unless KEEP_PPM=1."""
    import checks
    try:
        checks.Image(os.path.join(d, name + ".ppm")).thumbnail_png(os.path.join(d, name + ".thumb.png"))
    except (OSError, ValueError):
        return
    if os.environ.get("KEEP_PPM") != "1":
        for f in os.listdir(d):
            if f == name + ".ppm" or (f.startswith(name + "-ref-") and f.endswith(".pam")):
                os.remove(os.path.join(d, f))


def moved_by(name, by):
    def change(nodes):
        n = nodes[name]
        nodes[name] = g.Node(g.add(n.p, by), n.q, n.mpdp, n.w, n.h)
        return nodes
    return change


def scenario(rep, d, sc):
    import checks
    plan = json.loads(read(d, "plan.json") or "{}")
    if not rep.check(bool(plan.get("stops")), "有这段操作的计划（tour.py）", ""):
        return
    tag = "t1-"
    stops = {s["name"]: s for s in plan["stops"]}
    rep.check(read(d, tag + "timeouts.txt").strip() == "0", "每一站要等的都等到了", "超时 %s 次" % (read(d, tag + "timeouts.txt").strip() or "？"))
    views = checks.views_from_log(checks.frame_log(d, tag + "frames.jsonl"), os.environ.get("VIEW_ROT", "none"))
    if not rep.check(views is not None, "帧日志里有两只眼的视场和视口", ""):
        return

    # —— 1. 每一站看得见的节点、它们的位姿和大小
    for s in plan["stops"]:
        got = {n["id"]: n for n in jsonl(read(d, "%s%s-nodes.jsonl" % (tag, s["name"])))}
        why, dp, da = compare_nodes(s["nodes"], got)
        rep.check(not why, "[%s] 看得见的窗口和面板、位姿和大小 = 按规则算出来的" % s["name"],
                  "；".join(why) if why else "%d 个，最大偏差 %.1f 毫米、%.2f°" % (len(s["nodes"]), dp * 1000, da))
        if s["seen"]:
            much = {n: got[n]["a"] if n in got else -1 for n in s["seen"]}
            rep.check(all(lo - 0.005 <= much[n] <= hi + 0.005 for n, (lo, hi) in s["seen"].items()),
                      "[%s] 动画走到一半：每个窗口和面板的不透明度 = 按规则算出来的" % s["name"],
                      " ".join("%s %.3f（%.3f 到 %.3f）" % (n, much[n], *s["seen"][n]) for n in much))
    wrong = json.loads(json.dumps(stops["moved"]["nodes"]))
    wrong["psl-probe"]["p"][0] += 0.01
    why, _, _ = compare_nodes(wrong, {n["id"]: n for n in jsonl(read(d, tag + "moved-nodes.jsonl"))})
    rep.check(bool(why), "反向：计划里把一个窗口右移 1 厘米，比较判失败", "；".join(why))

    # —— 2. 按下的先后、对象和结果
    events = jsonl(read(d, tag + "events.jsonl"))
    got, want = presses(events), plan["presses"]
    first = next((i for i, (a, b) in enumerate(zip(got, want)) if not same_press(a, b)), None)
    rep.check(first is None and len(got) == len(want), "每次捏合落在该落的对象和区域上，得到该得的结果（点按、按住、拖、移动、改大小），没有多也没有少",
              "%d 次" % len(got) if first is None and len(got) == len(want) else "实际 %d 次，应是 %d 次；第一个不同：%s / %s" % (
                  len(got), len(want), got[first] if first is not None else "", want[first] if first is not None else ""))
    home = [e for e in events if e.get("type") == "action"]
    rep.check([(e["action"], e.get("by")) for e in home] == [("home", "palm"), ("recenter", "key")], "动作只有手心按钮的主页和旋钮的重置视图",
              " ".join("%s/%s" % (e["action"], e.get("by")) for e in home))

    joins = [(e["object"], e.get("with")) for e in events if e.get("type") == "join" and e.get("on")]
    rep.check(joins == [("thunar", "psl-probe")], "拿着一个窗口的条在另一个的条旁边待 0.75 秒，说一次松手就组合", str(joins))
    keys = [e for e in events if (e.get("region") or "").startswith("key")]
    told = [e for e in keys if e["region"] != "key" or "x" in e or "y" in e]
    rep.check({e["object"] for e in keys} == {"keyboard", "pin"} and not told, "事件记录里看不出按的是哪个键（打的字和密码）", str(told[:3]))

    log = read(d, "spaced-t1.log") + read(d, "spaced-t2.log")    # with real units both runs are in the first one
    late = re.findall(r"(made|failed) for (\S+): a swapchain of (\S+) while frames are made", log)
    rep.check(late == [("made", "psl-probe", "2700x1800")], "在两帧之间只建了一条交换链：窗口拉得放不进小的那种的时候（开始时建的够用，8.4）",
              " ".join("%s:%s:%s" % x for x in late) or "一条也没有")
    pools = [int(n) for n in re.findall(r"shell: (\d+) swapchains", log)]
    rep.check(len(pools) >= 2 and pools[-1] == pools[0] + 1, "psl-spaced 重新起来时先给眼前的大窗口建好一条大的", "开始时建了 %s 条" % "、".join(map(str, pools)))

    # —— 3. 应用收到的
    probe = jsonl(read(d, tag + "probe.jsonl"))
    mouse = [e for e in probe if e["type"] == "mouse"]
    button = [e for e in mouse if e["button"] in (0, 2)]

    def close(e, x, y):
        return abs(e["x"] - x) <= 4 and abs(e["y"] - y) <= 4
    rep.check(len(button) == 4 and [e["button"] for e in button] == [0, 0, 2, 2] and [e["down"] for e in button] == [True, False] * 2
              and all(close(e, 320, 240) for e in button[:2]) and all(close(e, 900, 260) for e in button[2:]),
              "终端里的程序收到一次左键（看着的点 320,240）和一次右键（900,260），位置差不超过 4 像素",
              " ".join("%d:%d,%d%s" % (e["button"], e["x"], e["y"], "按" if e["down"] else "松") for e in button))
    wheel = [e["button"] for e in mouse if e["button"] >= 64]
    rep.check(wheel.count(65) >= 2 and not wheel.count(64), "手往上拖时它收到的全是向下滚", "向下 %d 次，向上 %d 次" % (wheel.count(65), wheel.count(64)))
    keys = b"".join(e["bytes"].encode("latin-1") for e in probe if e["type"] == "key").decode("utf-8", "replace")
    rep.check(keys == plan["text"], "看着字母捏出拼音，再捏上面的第一个词：终端里的程序收到的正好是这个词", "“%s”，应是“%s”" % (keys, plan["text"]))
    plain = [e for e in mouse if e["button"] == 35]
    rep.check(len(plain) <= 4, "只看着的时候应用什么都收不到（没有按键的移动只在点按的那一刻有）", "%d 次移动" % len(plain))
    scroll = sum(e.get("dy", 0) for e in events if e.get("type") == "pointer" and e.get("do") == "scroll")
    s = stops["scrolled"]
    win = from_plan(s["nodes"]["psl-probe"])
    head = tuple(s["head"]["p"])
    expected = g.drag_gain(head, win.point(640, 520)) * (0.06 - tour.JERK) / win.mpdp
    rep.check(abs(scroll - expected) <= 0.03 * expected, "滚动的总量 = 手的位移按规则放大", "%.1f，应是 %.1f" % (scroll, expected))
    size = [(e["w"], e["h"]) for e in probe if e["type"] == "size"]
    sizes = [tuple(int(stops[s]["nodes"]["psl-probe"][k]) for k in ("w", "h")) for s in ("opened", "resized", "wide")]

    def fits(got, want):
        return all(abs(a - b) <= 40 for a, b in zip(got, want))
    rep.check(len(size) >= 3 and fits(size[0], sizes[0]) and any(fits(s, sizes[1]) for s in size) and fits(size[-1], sizes[2]),
              "它的窗口先是 1280x720，两次拉角以后是新的大小（终端按整格算，差不到一格）",
              "%s，应是 %s" % (" → ".join("%dx%d" % x for x in size), " → ".join("%dx%d" % x for x in sizes)))

    # —— 4. 画面
    for s in plan["stops"]:
        if s["shot"]:
            picture_check(rep, d, tag, s, views, "[%s] 头显画面 = 按计划的位姿把窗口和面板画出来应有的样子" % s["name"])
        if s["view"]:
            picture_check(rep, d, tag, s, None, "[%s] 整个视野的画面（dump view）= 同一个计划画出来应有的样子" % s["name"])
    picture_check(rep, d, tag, stops["scenery"], views, "反向：把环境的正面多算 3°，画面的检查判失败", expect=False, turned=3)
    picture_check(rep, d, tag, stops["two"], views, "反向：计划里把一个窗口右移 3 厘米，画面的检查判失败", expect=False, change=moved_by("thunar", (0.03, 0, 0)))
    picture_check(rep, d, tag, stops["carried"], views, "反向：把不透明度多算 0.15，画面的检查判失败", expect=False, more=0.15)
    picture_check(rep, d, tag, stops["start"], views, "反向：计划里把主页上移 3 厘米，画面的检查判失败", expect=False, change=moved_by("library", (0, 0.03, 0)))

    def pointed(sides):
        return bool(sides) and all(s[0] > 100 and max(s[1:]) < 50 for s in sides)
    sides, wrong = drop_sides(d, tag, stops["wide"], views), drop_sides(d, tag, stops["wide"], views, 90)
    rep.check(pointed(sides), "[wide] 拉着窗口左下角的时候，水滴的尖朝着这个角", str(sides))
    rep.check(bool(wrong) and not pointed(wrong), "反向：把水滴多转 90°，判失败", str(wrong))
    for s in plan["stops"]:
        if s["view"]:
            keep_thumbnail(d, tag + s["name"] + "-view")
        if s["shot"]:
            keep_thumbnail(d, tag + s["name"])

    # —— 5. sway 里剩下的
    def outputs(name):
        return {o["name"]: o for o in json.loads(read(d, name) or "[]")}

    def shown_on(stop):
        return {m[1]: m[2] for m in re.finditer(r"^window id=(\S+) .*output=(\S+)", read(d, "%s%s-list.txt" % (tag, stop)), re.M)}
    out, was = outputs(tag + "outputs.json"), shown_on("two")
    rep.check(tour_files(was) in was and was[tour_files(was)] not in out, "关掉的应用，它的虚拟显示器收掉了", "%s，还剩 %s" % (was, " ".join(sorted(out))))
    o = out.get(was.get("psl-probe"))
    mode = (o or {}).get("current_mode") or {}
    rep.check((mode.get("width"), mode.get("height")) == sizes[-1], "拉过角的窗口，它的虚拟显示器换成了新的大小", "%s，应是 %s" % (mode, sizes[-1]))
    rep.check(not read(d, tag + "thunar.txt").strip(), "用窗口条关掉的应用退出了", read(d, tag + "thunar.txt").strip())

    # —— 6. 外壳或 psl-spaced 自己重启
    def table(name):
        return {n["id"]: n for n in jsonl(read(d, "r-%s-nodes.jsonl" % name)) if n["visible"]}
    before, alone, again, pad, opened, spaced = (table(n) for n in ("before", "noshell", "shell", "pad", "open", "spaced"))

    def same(want, got):
        return compare_nodes({n: {"p": w["p"], "q": w["q"], "mpdp": w["w_m"] / w["w"], "w": w["w"], "h": w["h"]} for n, w in want.items()}, got)[0]
    windows = {n: w for n, w in before.items() if w["kind"] == "window"}
    large, w = stops["resized"]["nodes"]["psl-probe"]["mpdp"], before.get("psl-probe")
    small = w["w_m"] / w["w"] if w else 0
    rep.check(0 < small < 0.95 * large, "重启之前窗口换成了“小”的一档", "每 dp %.6f 米，原来 %.6f 米" % (small, large))
    why = same(windows, alone)
    rep.check(bool(windows) and not why, "psl-shell 没了：窗口原地不动，它的面板都没了", "；".join(why) or "剩下 %s" % " ".join(sorted(alone)))
    for got, label in ((again, "psl-shell 重新起来以后，面板回到原处"), (spaced, "psl-spaced 重新起来以后，窗口和面板回到原处")):
        why = same(before, got)
        rep.check(len(before) >= 3 and not why, label, "；".join(why) or " ".join(sorted(got)))
    dead = jsonl(read(d, "r-dead-nodes.jsonl"))
    rep.check(any(n["kind"] == "window" for n in dead) and not any(n["visible"] for n in dead),
              "锁着的时候 psl-shell 没了：窗口还在，可是什么都看不见", " ".join(n["id"] for n in dead if n["visible"]))
    rep.check(list(pad) == ["pin"], "它重新起来以后还锁着，看得见的只有数字盘", " ".join(sorted(pad)))
    why = same(again, opened)
    rep.check(len(again) >= 3 and not why, "psl-desktopctl passcode remove：锁马上开了，窗口和面板在原处", "；".join(why) or " ".join(sorted(opened)))
    files = read(d, "r-files.txt").split()
    rep.check(not {"pin", "pin-tries"} & set(files), "密码和记着错过几次的文件也没有了", " ".join(files))
    if not sc.startswith("desktop-"):
        status = read(d, "r-status.txt")
        rep.check(re.search(r" events=-$", status, re.M) is not None, "没有设 PSL_SPACED_EVENTS 时不写事件记录", status[:200] if " events=-" not in status else "")
    kv = dict(line.split("=", 1) for line in read(d, "recover.txt").splitlines() if "=" in line)
    rep.check(bool(kv.get("app_before")) and kv.get("app_before") == kv.get("app_after"), "两次重启都没有碰到应用（进程没有变）", str(kv))
    mode = json.loads(read(d, "t1-mode.json") or "{}").get("name")
    rep.check(mode == "psl-shell", "sway 重读配置以后还是外壳的按键", str(mode))
    if sc.startswith("desktop-"):  # the only scene with the real units
        failed = read(d, "failed-user-units.txt").strip()
        rep.check(failed == "", "结束时没有失败的用户单元", failed[:200])
        rep.check(kv.get("shell_restarts") == "0", "走一遍的过程中 psl-shell 没有自己重启", str(kv))
    left = outputs("end-outputs.json")
    rep.check(len(left) == 1, "停下来以后只剩头显的输出", " ".join(sorted(left)))
    rep.check("timeouts=0" in read(d, "steps.txt").split(), "整个流程没有超时", read(d, "steps.txt").replace("\n", " ").strip())


def tour_files(windows):
    """The window of the second application: every one but the probe"""
    return next((w for w in windows if w != "psl-probe"), "")


# ---------- 自测 ----------
def selftest(rep):
    """The judge has to accept the right picture and refuse wrong ones."""
    import checks
    head = ((0.0, 1.62, 0.6), (0.0, 0.0, 0.0, 1.0))
    views = checks.default_views(444, 960)
    near, far = g.window(head[0], -12, 4, 1.5, 1000, 700), g.window(head[0], 8, -3, 1.75, 1280, 800)
    nodes = {"near": near, "far": far, "dock": g.dock(head[0], 0, 420)}
    kinds = {"near": "window", "far": "window", "dock": "dock"}
    colours = {"near": [(200, 60, 50), (40, 140, 90), (60, 90, 190), (200, 170, 60)], "far": [(90, 90, 90), (210, 210, 210), (150, 60, 150), (60, 150, 150)],
               "dock": [(70, 90, 80)] * 4}
    images = {n: checks.synth_ref(int(v.w / 2), int(v.h / 2), colours[n]) for n, v in nodes.items()}
    wins = [checks.Window(n, "room", v.p, v.q, v.w * v.mpdp, (int(v.w), int(v.h)), False, "X") for n, v in nodes.items()]
    img = checks.synth_frame(wins, {n: checks.Ref(i) for n, i in images.items()}, views, head)

    class Plain(Picture):
        def __init__(self, i):
            self.w, self.h, self.n, self.px = i.w, i.h, 3, i.px
    refs = {n: Plain(i) for n, i in images.items()}

    def run(label, expect, change=None):
        now = dict(nodes)
        if change:
            change(now)
        res = predict(img, views, head, now, kinds, refs, step=6)
        ok, why = judge(res, now, {n: 20 for n in now})
        rep.check(ok == expect, "[自测 外壳] " + label, "；".join(why) or "%d 个空白点" % res["empty"][1])

    def shift(name, by):
        return lambda m: m.update({name: g.Node(g.add(m[name].p, by), m[name].q, m[name].mpdp, m[name].w, m[name].h)})
    run("对的画面：通过", True)
    # This picture is four times coarser than a real one: a pixel is 1 cm at the distance of the windows.
    run("一个窗口右移 6 厘米：判失败", False, shift("far", (0.06, 0, 0)))
    run("一个窗口上移 6 厘米：判失败", False, shift("near", (0, 0.06, 0)))
    run("一个窗口远了 10 厘米：判失败", False, shift("far", (0, 0, -0.1)))
    run("程序坞大了十分之一：判失败", False, lambda m: m.update(dock=g.Node(m["dock"].p, m["dock"].q, m["dock"].mpdp * 1.1, m["dock"].w, m["dock"].h)))
    run("少一个面板：判失败", False, lambda m: m.pop("dock"))
    # The nearer window goes behind the other one and keeps its place in the picture.
    k = 1.3
    run("前后对调：判失败", False, lambda m: m.update(near=g.Node(g.add(head[0], g.mul(g.sub(near.p, head[0]), k)), near.q, near.mpdp * k, near.w, near.h)))

    # Half transparent white (premultiplied, encoded: 188) over black and over mid grey, in linear light
    class Flat(Picture):
        def __init__(self, *rgba):
            self.w = self.h = 64
            self.n, self.px = 4, bytes(rgba) * 64 * 64
    glass = {"low": g.Node((0, 1.62, -1.0), (0, 0, 0, 1), 0.001, 400, 400), "high": g.Node((0, 1.62, -0.9), (0, 0, 0, 1), 0.001, 200, 200)}
    sc = Scene(views[0], head, glass, {"low": "dock", "high": "menu"}, {"low": Flat(127, 127, 127, 255), "high": Flat(188, 188, 188, 128)})
    x, y = sc.pixel((0.0, 1.62, -0.9))
    over = sc.colour(int(x), int(y))
    x, y = sc.pixel((0.15, 1.62, -1.0))
    under = sc.colour(int(x), int(y))
    rep.check(over is not None and abs(over[0][0] - 206) <= 1.5 and over[1] == "high" and under is not None and round(under[0][0]) == 127,
              "[自测 外壳] 半透明的面板在线性光里盖在别的上面", "%s %s" % (over, under))
    # Behind a panel half of the same grey is left (92), and the panel in front of it is as it was
    sc = Scene(views[0], head, glass, {"low": "dock", "high": "library"}, {"low": Flat(127, 127, 127, 255), "high": Flat(188, 188, 188, 255)})
    under = sc.colour(int(x), int(y))
    x, y = sc.pixel((0.0, 1.62, -0.9))
    over = sc.colour(int(x), int(y))
    rep.check(under is not None and abs(under[0][0] - 92) <= 1.5 and over is not None and round(over[0][0]) == 188,
              "[自测 外壳] 面板后面的只看得见一半", "%s %s" % (over, under))

    events = [{"type": "hover", "object": "dock", "region": "library", "frame": 3}, {"type": "down", "object": "dock", "region": "library", "by": "gaze", "frame": 9},
              {"type": "click", "object": "dock", "region": "library", "frame": 14}, {"type": "down", "object": "w", "region": None, "by": "gaze", "frame": 30},
              {"type": "long", "object": "w", "frame": 60}, {"type": "drag", "object": "w", "phase": "begin", "frame": 70}, {"type": "drag", "object": "w", "phase": "end", "frame": 80},
              {"type": "up", "object": "w", "frame": 80}, {"type": "resize", "object": "w", "corner": 3, "phase": "begin", "frame": 90}, {"type": "resize", "object": "w", "phase": "end", "frame": 95}]
    got = [(p["object"], p["region"], p["corner"], p["result"], p["frame"]) for p in presses(events)]
    rep.check(got == [("dock", "library", None, "click", 9), ("w", None, None, "held drag", 30), ("w", None, 3, "resize", 90)], "[自测 外壳] 从事件里认出点按、按住再拖、拉角", str(got))
