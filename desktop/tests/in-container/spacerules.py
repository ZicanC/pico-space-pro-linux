"""psl-spaced 的交互规则（desktop/docs/03-interaction.md），用 Python 另写的一遍。
检查器用它在录制的真值流（head、gaze、hands、controllers）上算出：这段轨迹应当让空间桌面报出哪些窗口事件、
回放结束时每个窗口应当在哪。它不读 psl-spaced 的任何输出，只读录制目录和回放开始前的窗口表。
C 的实现在 src/psl-spaced/space.h 的 sp_interact()。两边的数值不会逐位相同（psl-spaced 看到的是经过协处理器队列
的单精度数），所以比较时事件的条数、顺序、帧号、对象要完全相同，位姿按容差比。"""
import json, math, os

PINCH_CLOSE, PINCH_OPEN = 0.025, 0.045       # 手：拇指尖到食指尖的距离（米）
TRIGGER_CLOSE, TRIGGER_OPEN = 0.7, 0.3       # 手柄：扳机的值
RAY_MAX = 10.0
MOVE_EPS = 1e-6
EFFECTORS = ("hand_left", "hand_right", "ctrl_left", "ctrl_right")
KBD_KEYS = ("1234567890", "qwertyuiop", "asdfghjkl<", "zxcvbnm-_>")
KEY_NAMES = {"<": "BackSpace", "_": "space", ">": "Return"}
THUMB_TIP, INDEX_TIP = 5, 10                 # XR_HAND_JOINT_THUMB_TIP_EXT、XR_HAND_JOINT_INDEX_TIP_EXT

# ---------- 四元数 x y z w ----------
def q_mul(a, b):
    return (a[3]*b[0] + a[0]*b[3] + a[1]*b[2] - a[2]*b[1],
            a[3]*b[1] - a[0]*b[2] + a[1]*b[3] + a[2]*b[0],
            a[3]*b[2] + a[0]*b[1] - a[1]*b[0] + a[2]*b[3],
            a[3]*b[3] - a[0]*b[0] - a[1]*b[1] - a[2]*b[2])
def q_conj(q): return (-q[0], -q[1], -q[2], q[3])
def q_norm(q):
    n = math.sqrt(sum(x * x for x in q))
    return tuple(x / n for x in q)
def q_rot(q, v):
    r = q_mul(q_mul(q, (v[0], v[1], v[2], 0.0)), q_conj(q))
    return (r[0], r[1], r[2])
def pose_mul(a, b):           # a ∘ b，位姿是 (位置, 四元数)
    p = q_rot(a[1], b[0])
    return ((a[0][0] + p[0], a[0][1] + p[1], a[0][2] + p[2]), q_norm(q_mul(a[1], b[1])))
def pose_inv(a):
    qc = q_conj(a[1])
    return (q_rot(qc, (-a[0][0], -a[0][1], -a[0][2])), qc)
IDENT = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0))

def q_from_columns(x, y, z):
    """列向量为 x、y、z 的旋转矩阵 → 四元数。"""
    m00, m10, m20 = x; m01, m11, m21 = y; m02, m12, m22 = z
    tr = m00 + m11 + m22
    if tr > 0:
        s = math.sqrt(tr + 1.0) * 2
        q = ((m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s, 0.25 * s)
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2
        q = (0.25 * s, (m01 + m10) / s, (m02 + m20) / s, (m21 - m12) / s)
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2
        q = ((m01 + m10) / s, 0.25 * s, (m12 + m21) / s, (m02 - m20) / s)
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2
        q = ((m02 + m20) / s, (m12 + m21) / s, 0.25 * s, (m10 - m01) / s)
    return q_norm(q)

def room_planes(room):
    """房间文件里的所有平面（墙、地面、天花板、家具的面）→ {id: 平面系在房间系里的位姿}。
    平面系：原点在平面中心，+X 沿 u，+Z 沿法线，+Y = 法线 × u（simulator/docs/room-format.md）。"""
    out = {}
    def walk(node):
        if isinstance(node, dict):
            if all(k in node for k in ("id", "center", "normal", "u")) and node["id"] not in out:
                n, u = node["normal"], node["u"]
                y = (n[1]*u[2] - n[2]*u[1], n[2]*u[0] - n[0]*u[2], n[0]*u[1] - n[1]*u[0])
                out[node["id"]] = (tuple(float(v) for v in node["center"]), q_from_columns(u, y, n))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(room)
    return out

# ---------- 窗口 ----------
class Win:
    def __init__(self, wid, anchor, pos, ori, width, px, pinned=False, builtin=False, shown=True):
        self.id, self.anchor, self.pos, self.ori = wid, anchor, tuple(pos), tuple(ori)
        self.width, self.px, self.pinned, self.builtin, self.shown = width, tuple(px), pinned, builtin, shown
    def size_m(self):
        return self.width, self.width * self.px[1] / self.px[0]

def anchor_frame(win, planes, head):
    if win.anchor == "room":
        return IDENT
    if win.anchor == "head":
        return head
    if win.anchor.startswith("plane:"):
        return planes.get(win.anchor[6:])
    return None

def room_pose(win, planes, head):
    """窗口在房间系里的位姿；锚点现在定不下来（房间文件里没有这个平面）时是 None。"""
    f = anchor_frame(win, planes, head)
    return None if f is None else pose_mul(f, (win.pos, win.ori))

def ray_window(o, d, win, planes, head):
    """射线和窗口正面的交点 → (距离, u, v)，没有命中是 None。u、v 从窗口左上角量。"""
    if not win.shown:
        return None
    room = room_pose(win, planes, head)
    if room is None:
        return None
    n = q_rot(room[1], (0.0, 0.0, 1.0))
    den = d[0]*n[0] + d[1]*n[1] + d[2]*n[2]
    if den > -1e-6:
        return None
    rel = (room[0][0] - o[0], room[0][1] - o[1], room[0][2] - o[2])
    t = (rel[0]*n[0] + rel[1]*n[1] + rel[2]*n[2]) / den
    if t <= 0 or t > RAY_MAX:
        return None
    hit = (o[0] + d[0]*t - room[0][0], o[1] + d[1]*t - room[0][1], o[2] + d[2]*t - room[0][2])
    local = q_rot(q_conj(room[1]), hit)
    wm, hm = win.size_m()
    u, v = local[0] / wm + 0.5, 0.5 - local[1] / hm
    if u < 0 or u > 1 or v < 0 or v > 1:
        return None
    return t, u, v

def ray_pick(o, d, wins, planes, head):
    """射线打到的最近的窗口 → (窗口, u, v) 或 None。距离相同时取窗口表里靠后的。"""
    best = None
    for w in wins:
        h = ray_window(o, d, w, planes, head)
        if h and (best is None or h[0] <= best[1][0]):
            best = (w, h)
    return None if best is None else (best[0], best[1][1], best[1][2])

def kbd_key_at(u, v):
    col = min(9, max(0, int(u * 10))); row = min(3, max(0, int(v * 4)))
    return KBD_KEYS[row][col]

# ---------- 录制 ----------
def load_stream(rec, name):
    with open(os.path.join(rec, name + ".jsonl")) as f:
        return [json.loads(line) for line in f if line.strip()]

class Recording:
    def __init__(self, rec):
        self.dir = rec
        with open(os.path.join(rec, "manifest.json")) as f:
            self.manifest = json.load(f)
        with open(os.path.join(rec, "room.json")) as f:
            self.room = json.load(f)
        self.planes = room_planes(self.room)
        self.interval = self.manifest["frame_interval_ns"]
        self.frames = self.manifest["frames"]
        self.head, self.gaze = load_stream(rec, "head"), load_stream(rec, "gaze")
        self.hands, self.controllers = load_stream(rec, "hands"), load_stream(rec, "controllers")
        for s in (self.head, self.gaze, self.hands, self.controllers):
            if len(s) != self.frames or any(r["t"] != i * self.interval for i, r in enumerate(s)):
                raise ValueError("录制里的 head / gaze / hands / controllers 不是每帧一条")
    def head_pose(self, frame):
        """第 frame 帧（从 1 起）头显在房间系里的位姿。"""
        r = self.head[frame - 1]
        return (tuple(r["p"]), tuple(r["q"]))

def event_pose(win):
    return {"anchor": win.anchor, "p": list(win.pos), "q": list(win.ori), "width": win.width}

def simulate(rec, wins, stats=None, stop=None):
    """在录制 rec（Recording）上跑交互规则。wins 是回放开始前的窗口表（按 psl-spaced 的窗口表顺序），会被改成回放结束时的样子。
    返回预期事件的列表，字段和 psl-spaced 写的 events 流相同。
    stop：只算到第 stop 帧（含）为止，wins 是那一帧处理完之后的样子（回放停在那一帧时用）。"""
    planes = rec.planes
    eff = {e: {"closed": False, "held": None} for e in EFFECTORS}
    hover = None
    events = []
    for frame in range(1, (stop if stop is not None else rec.frames) + 1):
        i = frame - 1
        t = i * rec.interval
        def emit(kind, obj, **more):
            ev = {"t": t, "frame": frame, "type": kind, "object": obj}
            ev.update(more); events.append(ev)
        hrec = rec.head[i]
        head_tracked = hrec.get("tracked", True)
        head = (tuple(hrec["p"]), tuple(hrec["q"]))
        # 这一帧的输入
        cur = {}
        for side in ("left", "right"):
            h = rec.hands[i][side]
            if h.get("tracked") and head_tracked:
                a, b = h["joints"][THUMB_TIP][:3], h["joints"][INDEX_TIP][:3]
                cur["hand_" + side] = {"tracked": True, "pose": (tuple((a[k] + b[k]) / 2 for k in range(3)), IDENT[1]), "grip": math.dist(a, b)}
            else:
                cur["hand_" + side] = {"tracked": False, "grip": 0.0}
            c = rec.controllers[i][side]
            if c.get("tracked"):
                cur["ctrl_" + side] = {"tracked": True, "pose": (tuple(c["p"]), tuple(c["q"])), "grip": c.get("trigger", 0.0)}
            else:
                cur["ctrl_" + side] = {"tracked": False, "grip": c.get("trigger", 0.0)}
        g = rec.gaze[i]
        gaze = (head[0], q_rot(head[1], g["dir"])) if g.get("valid") and head_tracked else None
        # 1. 握合状态（带回差）；被拿着的窗口跟着执行器走
        was = {}
        for e in EFFECTORS:
            st, c = eff[e], cur[e]
            hand = e.startswith("hand")
            was[e] = st["closed"]
            if not c["tracked"]:
                st["closed"] = False
            elif hand:
                st["closed"] = (c["grip"] <= PINCH_OPEN) if st["closed"] else (c["grip"] < PINCH_CLOSE)
            else:
                st["closed"] = (c["grip"] >= TRIGGER_OPEN) if st["closed"] else (c["grip"] >= TRIGGER_CLOSE)
            w = st["held"]
            if w is not None and c["tracked"]:
                frame_pose = anchor_frame(w, planes, head)
                if frame_pose is None:
                    continue
                if hand:
                    room = (tuple(st["grab_pos"][k] + (c["pose"][0][k] - st["grab_point"][k]) for k in range(3)),
                            pose_mul(frame_pose, (w.pos, w.ori))[1])
                else:
                    room = pose_mul(c["pose"], st["grab_rel"])
                local = pose_mul(pose_inv(frame_pose), room)
                if any(abs(x - y) > MOVE_EPS for x, y in zip(local[0] + local[1], w.pos + w.ori)):
                    w.pos, w.ori = local
                    emit("window_move", w.id, by=e, **event_pose(w))
        # 2. 注视落在哪个窗口上
        pick = ray_pick(gaze[0], gaze[1], wins, planes, head) if gaze else None
        now = pick[0] if pick else None
        if now is not hover:
            if hover is not None:
                emit("gaze_leave", hover.id)
            if now is not None:
                emit("gaze_enter", now.id)
            hover = now
        # 3. 抓取、按键、放下
        for e in EFFECTORS:
            st, c = eff[e], cur[e]
            hand = e.startswith("hand")
            if st["closed"] and not was[e] and st["held"] is None:
                if hand:
                    target = pick
                else:
                    target = ray_pick(c["pose"][0], q_rot(c["pose"][1], (0.0, 0.0, -1.0)), wins, planes, head)
                if target is None:
                    continue
                w, u, v = target
                if w.builtin:
                    k = kbd_key_at(u, v)
                    emit("key", w.id, by=e, key=KEY_NAMES.get(k, k))
                    continue
                if w.pinned or any(eff[o]["held"] is w for o in EFFECTORS):
                    if stats is not None and w.pinned:
                        stats["refused_pinned"] = stats.get("refused_pinned", 0) + 1
                    continue
                room = room_pose(w, planes, head)
                if room is None:
                    continue
                st["held"] = w
                st["grab_point"] = c["pose"][0]
                st["grab_pos"] = room[0]
                st["grab_rel"] = pose_mul(pose_inv(c["pose"]), room)
                emit("grab", w.id, by=e)
            elif not st["closed"] and st["held"] is not None:
                w = st["held"]; st["held"] = None
                emit("release", w.id, by=e, **event_pose(w))
    return events

def compare_events(actual, expected, pos_tol=2e-4, ang_tol=2e-4):
    """实际事件和预期事件逐条比。条数、顺序、时间、帧号、类型、对象、执行器、按键、锚点要相同；位姿和宽度按容差。
    返回 (是否相同, 说明, 位置的最大偏差, 四元数分量的最大偏差)。"""
    worst_p = worst_q = 0.0
    if len(actual) != len(expected):
        n = min(len(actual), len(expected))
        first = next((i for i in range(n) if any(actual[i].get(k) != expected[i].get(k) for k in ("frame", "type", "object", "by"))), n)
        a = actual[first] if first < len(actual) else None
        e = expected[first] if first < len(expected) else None
        return False, "实际 %d 条，预期 %d 条；第 %d 条起不同：实际 %s，预期 %s" % (
            len(actual), len(expected), first + 1, json.dumps(a, ensure_ascii=False)[:160], json.dumps(e, ensure_ascii=False)[:160]), 0.0, 0.0
    for i, (a, e) in enumerate(zip(actual, expected)):
        for k in ("t", "frame", "type", "object", "by", "key", "anchor"):
            if a.get(k) != e.get(k):
                return False, "第 %d 条的 %s 不同：实际 %s，预期 %s" % (i + 1, k, json.dumps(a, ensure_ascii=False)[:160], json.dumps(e, ensure_ascii=False)[:160]), worst_p, worst_q
        if ("p" in a) != ("p" in e):
            return False, "第 %d 条一边有位姿一边没有" % (i + 1), worst_p, worst_q
        if "p" in a:
            dp = max(abs(x - y) for x, y in zip(a["p"], e["p"]))
            dq = min(max(abs(x - y) for x, y in zip(a["q"], e["q"])), max(abs(x + y) for x, y in zip(a["q"], e["q"])))
            worst_p, worst_q = max(worst_p, dp), max(worst_q, dq)
            if dp > pos_tol or dq > ang_tol or abs(a["width"] - e["width"]) > 1e-6:
                return False, "第 %d 条（第 %d 帧 %s %s）的位姿差得太多：位置差 %.2e 米，四元数差 %.2e" % (
                    i + 1, a["frame"], a["type"], a["object"], dp, dq), worst_p, worst_q
    return True, "%d 条" % len(actual), worst_p, worst_q
