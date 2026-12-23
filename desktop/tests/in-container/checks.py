#!/usr/bin/env python3
"""空间桌面的判定：截屏里每个窗口是不是在按布局算出的位置上、内容是不是对应的应用、操作和重启之后布局对不对。
用法：checks.py <场景> <结果目录>   打印每条检查的 PASS / FAIL，末尾一行 "RESULT <场景> PASS|FAIL pass=N fail=M"
      checks.py --selftest          检查器自测：对合成的正确 / 错误画面，投影检查必须分别通过 / 失败
场景：desktop-window（QEMU，头显是普通输出，Monado 开全屏窗口，bypass 链路帧）
      desktop-lease（QEMU，头显带 non-desktop，Monado 经 DRM 租约）
      container（arm64 容器里的 headless 会话，原生速度；不是验收用的结果，只用来开发和回归）
      container-replay、desktop-replay、desktop-replay-lease（回放一段录制：头部位姿、注视、手、手柄来自录制，按帧推进；
      见 replay_scenario。-lease 是同样的步骤走 DRM 租约）
      container-mr、desktop-mr、desktop-mr-lease（MR 桌面：双倍宽的链路帧，左半是画面，右半是 Alpha 图；见 mr_scenario）
      container-shell（外壳：看和捏，见 ../shell/shell_checks.py）
      录制目录用环境变量 REC_DIR 给出，默认 /rec

投影检查的做法（见 docs/02-verification.md）：
  头部位姿来自 pico_swan 的合成轨迹，是时间的确定函数，但截屏那一帧用的是哪个时刻的位姿不知道。所以在
  截屏前后的一段时间里找一个时刻 t*，使得三个窗口在两眼里的投影同时和截屏吻合。吻合的判据是三类采样点：
    内部   窗口里面的点，颜色要等于该窗口的参考截图（合成器对它的虚拟输出的截图）在同一位置的颜色
    边缘   窗口边界内侧一点的点，同上：窗口再小一点或偏一点，这些点就会落到黑底上
    外圈   窗口边界外侧一点的点，要是黑的：窗口再大一点或偏一点，这些点就会落到窗口里
  只比参考截图里局部均匀、而且不是黑色的点（文字边缘不比；和黑底分不开的点比了也说明不了什么），每通道容差 TOL。
  一个窗口可比的内部点不足 10 个就判失败，所以全黑的窗口（应用没有起来）过不了。
截屏是 PPM（P6）。检查完生成 1/8 的 PNG 缩略图留证，默认删掉 PPM；KEEP_PPM=1 保留。"""
import json, math, os, re, struct, subprocess, sys, zlib
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(sys.path[0], "../shell"))
import spacerules

TOL = 14            # 每通道容差（sRGB 往返、双线性采样、缩放）
BLACK_MAX = 10      # 外圈和背景：每通道不超过它算黑
FLAT_RANGE = 24     # 参考截图里一个点周围的通道极差不超过它，才算局部均匀
MIN_INTERIOR = 0.95
MIN_EDGE = 0.85
MIN_RING = 0.90
MIN_VISIBLE = 0.25  # 窗口内部采样点至少这么多落在该眼的画面里，才算这只眼能看到它
EYE_W, EYE_H = 1776, 3840   # bypass 链路帧：左右各半，不旋转（compositor/docs/05）

# ---------- 图像 ----------
class Image:
    def __init__(self, path=None, w=0, h=0, data=None):
        if path is None:
            self.w, self.h, self.px = w, h, memoryview(bytes(data)); return
        with open(path, "rb") as f:
            data = f.read()
        m = re.match(rb"P6\s+(?:#[^\n]*\n\s*)*(\d+)\s+(\d+)\s+(\d+)\s", data)
        if not m or int(m.group(3)) != 255:
            raise ValueError("%s 不是 8 位 P6 PPM" % path)
        self.w, self.h = int(m.group(1)), int(m.group(2))
        self.px = memoryview(data)[m.end():]
        if len(self.px) != self.w * self.h * 3:
            raise ValueError("%s 的数据长度和头不符" % path)
    def at(self, x, y):
        i = (y * self.w + x) * 3
        return (self.px[i], self.px[i + 1], self.px[i + 2])
    def box(self, x, y, r):
        """(x, y) 周围 (2r+1)² 个像素的平均色和通道极差。越界返回 None。"""
        x, y = int(round(x)), int(round(y))
        if x - r < 0 or y - r < 0 or x + r >= self.w or y + r >= self.h:
            return None
        s = [0, 0, 0]; lo = [255, 255, 255]; hi = [0, 0, 0]
        w, px = self.w, self.px
        for yy in range(y - r, y + r + 1):
            i = (yy * w + x - r) * 3
            row = px[i:i + (2 * r + 1) * 3]
            for k in range(0, len(row), 3):
                for c in range(3):
                    v = row[k + c]; s[c] += v
                    if v < lo[c]: lo[c] = v
                    if v > hi[c]: hi[c] = v
        n = (2 * r + 1) ** 2
        return (s[0] / n, s[1] / n, s[2] / n), max(hi[c] - lo[c] for c in range(3))
    def dominant(self, n=48):
        """n×n 个采样点里出现最多的颜色（每通道量化到 8 的倍数）和它占的比例。"""
        seen = {}
        for j in range(n):
            y = self.h * (2 * j + 1) // (2 * n)
            for i in range(n):
                c = self.at(self.w * (2 * i + 1) // (2 * n), y)
                q = (c[0] & 0xf8, c[1] & 0xf8, c[2] & 0xf8)
                seen[q] = seen.get(q, 0) + 1
        c, k = max(seen.items(), key=lambda kv: kv[1])
        return c, k / (n * n)
    def thumbnail_png(self, path, f=8):
        w, h = self.w // f, self.h // f
        raw = bytearray()
        for y in range(h):
            raw.append(0)
            row = self.px[(y * f) * self.w * 3:(y * f) * self.w * 3 + self.w * 3]
            for x in range(w):
                raw += row[x * f * 3:x * f * 3 + 3]
        def chunk(t, d):
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
        with open(path, "wb") as fo:
            fo.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))

# ---------- 几何（约定见 docs/simulator/conventions.md：右手系，米，四元数 x y z w） ----------
def q_mul(a, b):
    return (a[3]*b[0] + a[0]*b[3] + a[1]*b[2] - a[2]*b[1],
            a[3]*b[1] - a[0]*b[2] + a[1]*b[3] + a[2]*b[0],
            a[3]*b[2] + a[0]*b[1] - a[1]*b[0] + a[2]*b[3],
            a[3]*b[3] - a[0]*b[0] - a[1]*b[1] - a[2]*b[2])
def q_conj(q): return (-q[0], -q[1], -q[2], q[3])
def q_rot(q, v):
    r = q_mul(q_mul(q, (v[0], v[1], v[2], 0.0)), q_conj(q))
    return (r[0], r[1], r[2])
def v_add(a, b): return (a[0]+b[0], a[1]+b[1], a[2]+b[2])
def v_sub(a, b): return (a[0]-b[0], a[1]-b[1], a[2]-b[2])

def trajectory(t):
    """pico_swan 合成源和 copro-sim 共用的头部轨迹（monado/pico-swan：pswan_synth_trajectory / sim_trajectory）。
    t 是客体的 CLOCK_MONOTONIC，单位秒。返回房间系里的位置和姿态。"""
    yaw = 0.4 * math.sin(0.3 * t)
    return ((0.10 * math.sin(0.5 * t), 1.60 + 0.02 * math.sin(2.0 * t), -0.10 * math.cos(0.5 * t)),
            (0.0, math.sin(yaw / 2.0), 0.0, math.cos(yaw / 2.0)))

class Window:
    def __init__(self, wid, anchor, pos, ori, width, px, pinned=False, output="-"):
        self.id, self.anchor, self.pos, self.ori, self.width, self.px, self.pinned, self.output = wid, anchor, tuple(pos), tuple(ori), width, tuple(px), pinned, output
    def size_m(self):
        return self.width, self.width * self.px[1] / self.px[0]
    def key(self):
        return (self.id, self.anchor, self.pinned, self.pos, self.ori, self.width, self.px)

class View:
    """一只眼：相对头显系的位姿、视场角（弧度，左右上下）、在链路帧里的视口，以及眼图在视口里的旋转。
    rot="right"（DPU 链路模式）：眼图顺时针转 90°，图像的左上角到了视口的右上角（定义同 compositor/tests 的 rotate()）。"""
    def __init__(self, pos, ori, fov, rect, rot="none"):
        self.pos, self.ori, self.fov, self.rect, self.rot = tuple(pos), tuple(ori), tuple(fov), tuple(rect), rot
        self.tl, self.tr, self.tu, self.td = (math.tan(a) for a in fov)

def default_views(eye_w=EYE_W, eye_h=EYE_H):
    """pico_swan 的默认参数：瞳距 63 mm，外倾 5°，视场 95°×86°。只在没有帧日志时用（自测）。"""
    s = math.sin(math.radians(2.5)); c = math.cos(math.radians(2.5))
    fov = (-math.radians(47.5), math.radians(47.5), math.radians(43.0), -math.radians(43.0))
    return [View((-0.0315, 0, 0), (0, s, 0, c), fov, (0, 0, eye_w, eye_h)),
            View((0.0315, 0, 0), (0, -s, 0, c), fov, (eye_w, 0, eye_w, eye_h))]

def projector(win, view, head):
    """返回函数 (u, v) → 链路帧里的像素坐标（或 None：在眼后面）。u、v 是窗口里的位置，左上角 (0, 0)，右下角 (1, 1)。"""
    wm, hm = win.size_m()
    hp, hq = head
    hqc, eqc = q_conj(hq), q_conj(view.ori)
    x0, y0, w, h = view.rect
    right = view.rot == "right"
    lw, lh = (h, w) if right else (w, h)        # 眼图自己的尺寸（应用看到的）
    def f(u, v):
        p = v_add(win.pos, q_rot(win.ori, ((u - 0.5) * wm, (0.5 - v) * hm, 0.0)))
        if win.anchor == "room":
            p = q_rot(hqc, v_sub(p, hp))
        e = q_rot(eqc, v_sub(p, view.pos))
        if e[2] > -0.05:
            return None
        xt, yt = e[0] / -e[2], e[1] / -e[2]
        xl, yl = (xt - view.tl) / (view.tr - view.tl) * lw, (view.tu - yt) / (view.tu - view.td) * lh
        return (x0 + (lh - yl), y0 + xl) if right else (x0 + xl, y0 + yl)
    return f

def inside_quad(pt, quad):
    """点是否在凸四边形里（顶点按顺序）。"""
    sign = 0
    for i in range(4):
        a, b = quad[i], quad[(i + 1) % 4]
        cr = (b[0] - a[0]) * (pt[1] - a[1]) - (b[1] - a[1]) * (pt[0] - a[0])
        if cr != 0:
            s = 1 if cr > 0 else -1
            if sign == 0: sign = s
            elif s != sign: return False
    return True

# ---------- 采样点 ----------
def sample_points(n_in, n_edge):
    """(类别, u, v)。内部：n_in×n_in 的网格；边缘：四条边内侧 2% 处各 n_edge 个；外圈：四条边外侧 3% 处各 n_edge 个。"""
    pts = []
    for j in range(n_in):
        for i in range(n_in):
            pts.append(("in", 0.06 + 0.88 * (i + 0.5) / n_in, 0.06 + 0.88 * (j + 0.5) / n_in))
    for k in range(n_edge):
        s = 0.04 + 0.92 * (k + 0.5) / n_edge
        for kind, d in (("edge", 0.02), ("ring", -0.03)):
            pts += [(kind, s, d), (kind, s, 1 - d), (kind, d, s), (kind, 1 - d, s)]
    return pts

FULL_POINTS = sample_points(10, 12)
COARSE_POINTS = sample_points(4, 4)

class Ref:
    """一个窗口的参考截图，带局部均匀性的缓存。"""
    def __init__(self, img):
        self.img = img; self.cache = {}
    def color(self, u, v, r=3):
        """(u, v) 周围半径 r 个像素的平均色；这一片不均匀（通道极差超过 FLAT_RANGE）或越界时返回 None。"""
        k = (u, v, r)
        if k not in self.cache:
            b = self.img.box(u * (self.img.w - 1), v * (self.img.h - 1), r)
            self.cache[k] = None if b is None or b[1] > FLAT_RANGE else b[0]
        return self.cache[k]

def evaluate(img, refs, wins, views, head, points):
    """对一个头部位姿算每个（窗口, 眼）的三类计数。返回 {(窗口, 眼序号): {"in": [符合, 总数], "edge": …, "ring": …, "visible": 比例}}。"""
    out = {}
    for ei, view in enumerate(views):
        x0, y0, w, h = view.rect
        fs = {win.id: projector(win, view, head) for win in wins}
        quads = {}
        for win in wins:
            c = [fs[win.id](u, v) for u, v in ((0, 0), (1, 0), (1, 1), (0, 1))]
            quads[win.id] = None if any(p is None for p in c) else c
        for win in wins:
            f, ref = fs[win.id], refs[win.id]
            # 窗口在屏上被缩小了多少：屏上 3×3 像素对应参考截图里多大一片，均匀性就要在那么大一片上看
            a, b = f(0.0, 0.5), f(1.0, 0.5)
            span = math.hypot(b[0] - a[0], b[1] - a[1]) if a and b else 0.0
            rr = max(3, min(24, int(math.ceil(2.0 * ref.img.w / span)))) if span > 1 else 3
            cnt = {"in": [0, 0], "edge": [0, 0], "ring": [0, 0]}
            vis = [0, 0]
            for kind, u, v in points:
                p = f(u, v)
                on = p is not None and x0 + 3 <= p[0] < x0 + w - 3 and y0 + 3 <= p[1] < y0 + h - 3
                if kind == "in":
                    vis[1] += 1; vis[0] += on
                if not on:
                    continue
                if kind == "ring":
                    if any(o != win.id and quads[o] is not None and inside_quad(p, quads[o]) for o in quads):
                        continue        # 这个点落在别的窗口里，不算
                    got = img.box(p[0], p[1], 1)
                    cnt["ring"][1] += 1
                    cnt["ring"][0] += got is not None and max(got[0]) <= BLACK_MAX
                else:
                    want = ref.color(u, v, rr)
                    if want is None or max(want) <= BLACK_MAX + TOL:
                        continue        # 参考截图里这一点不是局部均匀的，或者和黑底分不开（比了也说明不了什么）
                    if any(o != win.id and quads[o] is not None and inside_quad(p, quads[o]) for o in quads):
                        continue        # 被别的窗口挡住或挡着别的窗口，不算
                    got = img.box(p[0], p[1], 1)
                    cnt[kind][1] += 1
                    cnt[kind][0] += got is not None and all(abs(got[0][c] - want[c]) <= TOL for c in range(3))
            cnt["visible"] = vis[0] / vis[1] if vis[1] else 0.0
            out[(win.id, ei)] = cnt
    return out

def score(ev):
    """粗搜索用的总分：三类符合比例的平均（没有采样点的类别不计）。"""
    tot = n = 0
    for cnt in ev.values():
        for kind in ("in", "edge", "ring"):
            if cnt[kind][1]:
                tot += cnt[kind][0] / cnt[kind][1]; n += 1
    return tot / n if n else 0.0

def verdict(ev, wins, nviews=2):
    """按阈值判定。返回 (是否通过, 每个窗口每只眼的说明, 不通过的原因)。"""
    ok = True; lines = []; why = []
    for win in wins:
        for ei in range(nviews):
            c = ev[(win.id, ei)]
            eye = "左眼" if ei == 0 else "右眼"
            fr = lambda k: (c[k][0] / c[k][1]) if c[k][1] else None
            lines.append("%s %s：内部 %d/%d，边缘 %d/%d，外圈黑 %d/%d，可见 %d%%" % (
                win.id, eye, c["in"][0], c["in"][1], c["edge"][0], c["edge"][1], c["ring"][0], c["ring"][1], round(c["visible"] * 100)))
            bad = []
            if c["visible"] < MIN_VISIBLE: bad.append("不在视野里")
            else:
                if c["in"][1] < 10: bad.append("可比的内部点不足 10 个")
                elif fr("in") < MIN_INTERIOR: bad.append("内部不符")
                if c["edge"][1] >= 6 and fr("edge") < MIN_EDGE: bad.append("边缘不符")
                if c["ring"][1] >= 6 and fr("ring") < MIN_RING: bad.append("外圈不黑")
            if bad:
                ok = False; why.append("%s %s %s" % (win.id, eye, "、".join(bad)))
    return ok, lines, why

def fit(img, refs, wins, views, t_lo, t_hi, coarse=0.02):
    """在 [t_lo, t_hi] 里找使投影最吻合的时刻。返回 (t*, 完整采样点的计数)。"""
    def best(times, points):
        """分数最高的那些时刻。"""
        s = [score(evaluate(img, refs, wins, views, trajectory(t), points)) for t in times]
        return [t for t, x in zip(times, s) if x >= max(s) - 1e-9]
    def middle(times, step):
        """第一段连着的时刻的中间。"""
        n = 1
        while n < len(times) and times[n] - times[n - 1] < 1.5 * step:
            n += 1
        return (times[0] + times[n - 1]) / 2
    n = max(1, int((t_hi - t_lo) / coarse))
    # 头摆到头、快停下来的时候，前后零点几秒里粗的点都符合，而时刻差零点几秒，窗口就偏几个像素。所以这些时刻全都用完整的点再比，
    # 还是一样好的取中间，最后在它两侧各一格里细分。
    some = best([t_lo + (t_hi - t_lo) * i / n for i in range(n + 1)], COARSE_POINTS)
    t0 = middle(best(some, FULL_POINTS), coarse)
    t = middle(best([t0 + coarse * i / 10 for i in range(-10, 11)], FULL_POINTS), coarse / 10)
    return t, evaluate(img, refs, wins, views, trajectory(t), FULL_POINTS)


# ---------- MR：链路帧右半的 Alpha 图 ----------
ALPHA_TOL = 8       # Alpha 半边和“窗口之外是 0”的容差（8 位值）

def seg_dist(p, a, b):
    """点到线段的距离。"""
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)

def alpha_evaluate(img, wins, views, head, step=16, margin=6, mark=(512, 8)):
    """MR 的链路帧（左半画面、右半 Alpha 图）：在左半的每只眼里按 step 像素的网格取点，按布局的投影把点分成
    “在某个窗口里面”和“在所有窗口外面”（离任何窗口的边不到 margin 像素的点不算：边上是插值出来的中间值），
    然后看：里面的点右半是 255；外面的点右半是 0、左半也是 0。mark：左下角帧号标记带占的宽和高，那里是载体，不比。
    返回计数 {"in": [符合, 总数], "out_alpha": …, "out_rgb": …, "per": {(窗口, 眼): [符合, 总数]}, "bad": [几个不符的例子]}。"""
    W = img.w // 2
    res = {"in": [0, 0], "out_alpha": [0, 0], "out_rgb": [0, 0], "per": {}, "bad": []}
    for ei, view in enumerate(views):
        x0, y0, w, h = view.rect
        quads = []
        for win in wins:
            f = projector(win, view, head)
            c = [f(u, v) for u, v in ((0, 0), (1, 0), (1, 1), (0, 1))]
            res["per"][(win.id, ei)] = [0, 0]
            if any(p is None for p in c):
                continue
            quads.append((win.id, c, min(p[0] for p in c) - margin, min(p[1] for p in c) - margin, max(p[0] for p in c) + margin, max(p[1] for p in c) + margin))
        for y in range(y0 + step // 2, y0 + h, step):
            for x in range(x0 + step // 2, x0 + w, step):
                if x < mark[0] + margin and y >= img.h - mark[1] - margin:
                    continue
                inside = None; near = False
                for wid, c, bx0, by0, bx1, by1 in quads:
                    if x < bx0 or x > bx1 or y < by0 or y > by1:
                        continue
                    if min(seg_dist((x, y), c[i], c[(i + 1) % 4]) for i in range(4)) < margin:
                        near = True; break
                    if inside_quad((x, y), c):
                        inside = wid
                if near:
                    continue
                a = img.at(x + W, y); rgb = img.at(x, y)
                if inside is not None:
                    ok = min(a) >= 255 - ALPHA_TOL
                    res["in"][1] += 1; res["in"][0] += ok
                    res["per"][(inside, ei)][1] += 1; res["per"][(inside, ei)][0] += ok
                    if not ok and len(res["bad"]) < 4: res["bad"].append("窗口 %s 里 (%d,%d) 的 Alpha 是 %s" % (inside, x, y, a))
                else:
                    oka = max(a) <= ALPHA_TOL; okc = max(rgb) <= ALPHA_TOL
                    res["out_alpha"][1] += 1; res["out_alpha"][0] += oka
                    res["out_rgb"][1] += 1; res["out_rgb"][0] += okc
                    if not (oka and okc) and len(res["bad"]) < 4: res["bad"].append("窗口之外 (%d,%d) 左半 %s、Alpha %s" % (x, y, rgb, a))
    return res

def alpha_verdict(res, wins, nviews=2, min_in=40, min_out=500):
    """一个不符的点都不允许。每个窗口在每只眼里至少要有 min_in 个可判的点，窗口之外至少 min_out 个。"""
    why = []
    for win in wins:
        for ei in range(nviews):
            ok, n = res["per"].get((win.id, ei), [0, 0])
            if n < min_in: why.append("%s %s 可判的点只有 %d 个" % (win.id, "左眼" if ei == 0 else "右眼", n))
            elif ok != n: why.append("%s %s 里 %d / %d 个点的 Alpha 不是 255" % (win.id, "左眼" if ei == 0 else "右眼", n - ok, n))
    if res["out_alpha"][1] < min_out: why.append("窗口之外可判的点只有 %d 个" % res["out_alpha"][1])
    if res["out_alpha"][0] != res["out_alpha"][1]: why.append("窗口之外 %d / %d 个点的 Alpha 不是 0" % (res["out_alpha"][1] - res["out_alpha"][0], res["out_alpha"][1]))
    if res["out_rgb"][0] != res["out_rgb"][1]: why.append("窗口之外 %d / %d 个点的左半不是 0" % (res["out_rgb"][1] - res["out_rgb"][0], res["out_rgb"][1]))
    return not why, why

def check_alpha(rep, shot, views, head, wins, label, expect=True, step=16, margin=6, mark=(512, 8), min_in=40, min_out=500):
    """Alpha 图的检查。wins 是 {id: Window}（房间系或头显系）。expect=False：反向用例，要求判失败。"""
    ws = [w for w in wins.values() if w.output != "-" and not getattr(w, "hidden", False)]
    res = alpha_evaluate(shot["img"], ws, views, head, step, margin, mark)
    ok, why = alpha_verdict(res, ws, len(views), min_in, min_out)
    detail = "窗口里 %d / %d 个点的 Alpha 是 255；窗口之外 %d / %d 个点的 Alpha 是 0，%d / %d 个点的左半是 0（网格 %d 像素，离窗口边 %d 像素以内不比）%s" % (
        res["in"][0], res["in"][1], res["out_alpha"][0], res["out_alpha"][1], res["out_rgb"][0], res["out_rgb"][1], step, margin,
        ("；" + "；".join(why + res["bad"][:2])) if why else "")
    rep.check(ok if expect else not ok, shot["tag"] + label, detail)
    if expect:
        for w in ws:
            rep.note(shot["tag"] + "%s：左眼 %d / %d，右眼 %d / %d 个点的 Alpha 是 255" % (w.id, *res["per"].get((w.id, 0), [0, 0]), *res["per"].get((w.id, 1), [0, 0])))
    return ok

# ---------- 报告 ----------
class Report:
    def __init__(self): self.passed = self.failed = 0
    def check(self, ok, what, detail=""):
        self.passed += bool(ok); self.failed += not ok
        print("%s  %s%s" % ("PASS" if ok else "FAIL", what, ("  [" + detail + "]") if detail else ""), flush=True)
        return bool(ok)
    def note(self, text):
        print("NOTE  " + text, flush=True)

# ---------- 结果目录里的文件 ----------
def read(d, name):
    try:
        with open(os.path.join(d, name), errors="replace") as f:
            return f.read()
    except OSError:
        return ""

def parse_layout_lines(text):
    """psl-spacectl list 的输出或布局文件 → {id: Window}（按出现顺序）。"""
    wins = {}
    for line in text.splitlines():
        if not line.startswith("window "):
            continue
        kv = dict(tok.split("=", 1) for tok in line.split()[1:] if "=" in tok)
        flags = [tok for tok in line.split()[1:] if "=" not in tok]
        try:
            px = tuple(int(v) for v in kv["pixels"].split("x"))
            cap = kv.get("captured")
            if cap and cap != "0x0":
                px = tuple(int(v) for v in cap.split("x"))      # 实际抓到的尺寸（决定窗口在空间里的高度）
            wins[kv["id"]] = Window(kv["id"], kv["anchor"], [float(v) for v in kv["pos"].split(",")],
                                    [float(v) for v in kv["ori"].split(",")], float(kv["width"]), px,
                                    kv["pinned"] == "1", kv.get("output", "-"))
            wins[kv["id"]].want_px = tuple(int(v) for v in kv["pixels"].split("x"))
            wins[kv["id"]].captures = int(kv.get("captures", "0")); wins[kv["id"]].uploads = int(kv.get("uploads", "0"))
            wins[kv["id"]].builtin = "builtin" in flags; wins[kv["id"]].hidden = "hidden" in flags
            wins[kv["id"]].panel = "panel" in flags          # 通知的面板：只是看的，射线不打它
            if wins[kv["id"]].builtin and not wins[kv["id"]].hidden:
                wins[kv["id"]].output = "builtin"       # psl-spaced 自己画的面板：没有虚拟输出，但在显示
        except (KeyError, ValueError):
            pass
    return wins

def parse_meta(text):
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

def frame_log(d, name="frames.jsonl"):
    recs = []
    for line in read(d, name).splitlines():
        try: recs.append(json.loads(line))
        except ValueError: pass
    return recs

def views_from_log(recs, rot="none"):
    """帧日志里最后一条带两只眼的记录 → [View, View]。size 是运行时推荐的眼图尺寸（缩放 100% 时 = 视口尺寸；
    rot="right" 时视口的宽高和眼图的对调）。"""
    for r in reversed(recs):
        vs = r.get("views") or []
        if len(vs) == 2 and all(v["size"][0] > 0 for v in vs):
            x = 0; out = []
            for v in vs:
                w, h = (v["size"][1], v["size"][0]) if rot == "right" else (v["size"][0], v["size"][1])
                out.append(View(v["pos"], v["ori"], v["fov"], (x, 0, w, h), rot)); x += w
            return out
    return None

def tree_apps(text):
    """sway 的 get_tree → {输出名: [该输出上各窗口的 app_id]}。"""
    try: tree = json.loads(text)
    except ValueError: return {}
    res = {}
    def walk(node, out):
        if node.get("type") == "output":
            out = node.get("name")
        if node.get("app_id") and out:
            res.setdefault(out, []).append(node["app_id"])
        for k in ("nodes", "floating_nodes"):
            for c in node.get(k, []) or []:
                walk(c, out)
    walk(tree, None)
    return res

# —— 帧号标记带：屏上是 Monado 合成的第几帧。用 Stage B 的参考解码器读（只读挂载在 /fm），编码在 compositor 的 monado-pico 里
FRAME_MARK_TOOL = os.environ.get("FRAME_MARK_TOOL", "/fm/frame-mark.py")

def mark_decode(path):
    """→ 帧号，读不出来（没有打开标记带、没有解码器）时是 None。标记带在左下角，格子 8 像素。"""
    if not os.path.exists(FRAME_MARK_TOOL) or not os.path.exists(path):
        return None
    r = subprocess.run([sys.executable, "-B", FRAME_MARK_TOOL, "decode", path, "--cell", "8", "--origin", "bl"], capture_output=True, text=True)
    m = re.match(r"frame_no=(\d+) kind=(\S+) flags=(\d+)", r.stdout)
    return int(m.group(1)) if r.returncode == 0 and m else None

def journal_marks(text):
    """日志（journalctl -o short-monotonic）里 Monado 每合成一帧记的一行 → [(客体单调时钟秒, 进程号, 帧号)]。"""
    out = []
    for m in re.finditer(r"^\[\s*(\d+\.\d+)\] \S+ monado-service\[(\d+)\]: .*PSL frame mark: frame (\d+) ", text, re.M):
        out.append((float(m.group(1)), int(m.group(2)), int(m.group(3))))
    return out

def frame_window(marks, frame_no, t_after):
    """屏上那一帧的合成时间段：从同一个进程的上一帧记下标记，到这一帧记下标记。找不到返回 None。"""
    cand = [e for e in marks if e[2] == frame_no and e[0] <= t_after + 1.0]
    if not cand:
        return None
    t, pid, _ = cand[-1]
    prev = [e for e in marks if e[1] == pid and e[2] == frame_no - 1]
    return (prev[-1][0] if prev else t - 30.0), t

def finish_shot(d, name, img):
    try:
        img.thumbnail_png(os.path.join(d, name + ".thumb.png"))
    except Exception as e:
        print("NOTE  缩略图 %s 没有生成：%s" % (name, e))
    if os.environ.get("KEEP_PPM") != "1":
        for f in os.listdir(d):
            if f == name + ".ppm" or (f.startswith(name + "-ref-") and f.endswith(".ppm")):
                try: os.remove(os.path.join(d, f))
                except OSError: pass

# ---------- 各项检查 ----------
APPS = {"browser": "netsurf-gtk3", "terminal": "psl-terminal", "files": "thunar"}
RED, GREEN, BLUE, YELLOW = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)

def near(c, want, tol=TOL):
    return all(abs(c[k] - want[k]) <= tol for k in range(3))

def load_shot(rep, d, name):
    """读一次截屏的全部材料。返回 dict 或 None。"""
    tag = "[%s] " % name
    try:
        img = Image(os.path.join(d, name + ".ppm"))
    except (OSError, ValueError) as e:
        rep.check(False, tag + "有头显画面的截屏", str(e)); return None
    wins = parse_layout_lines(read(d, name + "-list.txt"))
    refs = {}
    for wid in wins:
        try: refs[wid] = Ref(Image(os.path.join(d, "%s-ref-%s.ppm" % (name, wid))))
        except (OSError, ValueError): pass
    meta = parse_meta(read(d, name + ".meta"))
    return {"name": name, "tag": tag, "img": img, "wins": wins, "refs": refs, "meta": meta,
            "apps": tree_apps(read(d, name + "-tree.json")),
            "mark": mark_decode(os.path.join(d, name + ".ppm")), "marks": journal_marks(read(d, "journal.txt"))}

def check_apps_present(rep, shot, expect_ids=("browser", "terminal", "files"), quiet=False):
    """三个应用的窗口都在各自的虚拟输出上，参考截图的内容对得上这个应用。quiet：只返回缺了什么，不记检查项。"""
    tag = shot["tag"]; missing = []
    chk = (lambda ok, what, detail="": ok) if quiet else rep.check
    for wid in expect_ids:
        win = shot["wins"].get(wid)
        if not chk(win is not None and win.output != "-", tag + "窗口 %s 在布局里并对应到一个虚拟输出" % wid,
                   "" if win is None else "输出 %s，%dx%d" % (win.output, win.px[0], win.px[1])):
            missing.append(wid); continue
        ids = shot["apps"].get(win.output, [])
        if not chk(APPS[wid] in ids, tag + "输出 %s 上的窗口是 %s（app_id %s）" % (win.output, wid, APPS[wid]), "实际 %s" % (ids or "没有窗口")):
            missing.append(wid)
        ref = shot["refs"].get(wid)
        if not chk(ref is not None, tag + "有窗口 %s 的参考截图" % wid):
            if wid not in missing: missing.append(wid)
            continue
        im = ref.img
        chk((im.w, im.h) == win.px, tag + "窗口 %s 的参考截图尺寸 = psl-spaced 抓到的尺寸" % wid, "%dx%d，%dx%d" % (im.w, im.h, win.px[0], win.px[1]))
        dom, frac = im.dominant()
        if wid == "browser":
            # 起始页最上面是四个等宽的色块（页面宽度的 25%），在工具栏下面：取页面区域里 4 个色块的中心
            got = []
            y = None
            for yy in range(20, min(im.h, 400), 4):      # 从上往下找第一行红色（色块的上沿）
                if near(im.at(int(im.w * 0.10), yy), RED): y = yy; break
            if y is not None:
                got = [im.at(int(im.w * f), y + 40) for f in (0.10, 0.36, 0.61, 0.86)]
            ok = len(got) == 4 and all(near(g, w) for g, w in zip(got, (RED, GREEN, BLUE, YELLOW)))
            if not chk(ok, tag + "浏览器的参考截图里是起始页：从左到右红、绿、蓝、黄四个色块", "色块上沿 y=%s，取到 %s" % (y, got)):
                if wid not in missing: missing.append(wid)
        elif wid == "terminal":
            # 终端：一大片均匀的深色背景，上面有少量文字
            dark = max(dom) < 96
            if not chk(dark and 0.5 < frac < 0.9999, tag + "终端的参考截图是深色背景加文字", "主色 %s 占 %.1f%%" % (dom, frac * 100)):
                if wid not in missing: missing.append(wid)
        elif wid == "files":
            # 文件管理器：浅色背景，里面有文件夹图标（蓝色调的像素）
            light = min(dom) > 200
            blue = 0
            for j in range(0, im.h, 6):
                for i in range(0, im.w, 6):
                    c = im.at(i, j)
                    blue += c[2] > c[0] + 40 and c[2] > 120
            if not chk(light and blue >= 20, tag + "文件管理器的参考截图是浅色背景，里面有文件夹图标（测试在主目录里建了三个文件夹）", "主色 %s 占 %.1f%%，蓝色调采样点 %d 个" % (dom, frac * 100, blue)):
                if wid not in missing: missing.append(wid)
    return missing

def check_projection(rep, shot, views, wins=None, refs=None, label="三个窗口在两眼画面里的位置和按布局算出的投影一致", expect=True, lag=None):
    """投影检查。expect=False：这是一个反向用例，要求检查判失败。返回 (是否吻合, t*)。"""
    tag = shot["tag"]; img = shot["img"]
    wins = list((wins if wins is not None else shot["wins"]).values())
    refs = refs if refs is not None else shot["refs"]
    wins = [w for w in wins if w.id in refs and w.output != "-"]
    meta = shot["meta"]
    try:
        t_before, t_after = float(meta["mono_before"]), float(meta["mono_after"])
    except (KeyError, ValueError):
        rep.check(False, tag + "截屏带着客体的单调时钟（.meta）"); return False, None
    if lag is None:
        lag = float(meta.get("lag", "40"))
    # 时间范围：画面里有帧号标记带、日志里有这一帧的记录时，就是 Monado 合成这一帧的那段时间（前后各放宽 1 秒）；
    # 否则是截屏前 lag 秒到截屏后 0.5 秒
    win = frame_window(shot.get("marks") or [], shot.get("mark"), t_after) if shot.get("mark") is not None else None
    if win:
        t_lo, t_hi = win[0] - 1.0, win[1] + 1.0
        span = "屏上是 Monado 的第 %d 帧，合成于 %.2f–%.2f s，截屏在 %.2f–%.2f s" % (shot["mark"], win[0], win[1], t_before, t_after)
    else:
        t_lo, t_hi = t_before - lag, t_after + 0.5
        span = "截屏在 %.2f–%.2f s，向前找 %.0f 秒" % (t_before, t_after, lag)
    t, ev = fit(img, refs, wins, views, t_lo, t_hi)
    ok, lines, why = verdict(ev, wins, len(views))
    pos, ori = trajectory(t)
    yaw = math.degrees(2 * math.asin(ori[1]))
    detail = "t*=%.2f s（%s），头部偏航 %.1f°；%s" % (t, span, yaw, "；".join(why) if why else "全部符合")
    if expect:
        rep.check(ok, tag + label, detail)
        for line in lines:
            rep.note(tag + line)
    else:
        rep.check(not ok, tag + label, detail)
    return ok, t

def check_frame_shape(rep, shot, views):
    tag = shot["tag"]; img = shot["img"]
    total_w = sum(v.rect[2] for v in views)
    rep.check((img.w, img.h) == (total_w, views[0].rect[3]), tag + "截屏的尺寸 = 链路帧（左右各一只眼）", "%dx%d，每眼 %dx%d" % (img.w, img.h, views[0].rect[2], views[0].rect[3]))

def check_head_on_trajectory(rep, recs):
    """帧日志里的头部位姿都在合成轨迹上（时间基准和轨迹公式是对的）。"""
    worst = 0.0; n = 0; worst_dt = 0.0
    for r in recs:
        if not r.get("head", {}).get("valid"):
            continue
        t0 = r["mono_ns"] * 1e-9; best = (1e9, 0.0)
        for i in range(-300, 101):      # 位姿是为预测的显示时刻取的，驱动最多外推 45 毫秒；软件渲染下记录时刻和它可以差几秒
            dt = i * 0.01
            p, q = trajectory(t0 + dt)
            e = max(max(abs(p[k] - r["head"]["pos"][k]) for k in range(3)), 0.5 * abs(q[1] - r["head"]["ori"][1]))
            if e < best[0]: best = (e, dt)
        n += 1
        if best[0] > worst: worst, worst_dt = best
    rep.check(n >= 3 and worst < 0.004, "psl-spaced 记下的头部位姿都在合成轨迹上（时间基准是客体的单调时钟）",
              "%d 帧，最大偏差 %.1f mm（该帧相对记录时刻 %+.2f s）" % (n, worst * 1000, worst_dt))

def same_window(a, b, tol=2e-6):
    return (a.id == b.id and a.anchor == b.anchor and a.pinned == b.pinned and a.px == b.px and abs(a.width - b.width) <= tol
            and all(abs(x - y) <= tol for x, y in zip(a.pos + a.ori, b.pos + b.ori)))

def fmt_win(w):
    return "pos=%.3f,%.3f,%.3f 宽 %.3f m %dx%d%s" % (w.pos[0], w.pos[1], w.pos[2], w.width, w.px[0], w.px[1], " pinned" if w.pinned else "")

# ---------- 场景 ----------
def scenario(rep, d, sc):
    recs = frame_log(d)
    views = views_from_log(recs)
    if not rep.check(views is not None, "帧日志里有两只眼的视场和视口", "%d 条记录" % len(recs)):
        return
    for i, v in enumerate(views):
        rep.note("%s：相对头显 %.4f,%.4f,%.4f 米，外倾 %.1f°，视场 左 %.1f° 右 %.1f° 上 %.1f° 下 %.1f°，视口 %dx%d+%d" % (
            "左眼" if i == 0 else "右眼", v.pos[0], v.pos[1], v.pos[2], math.degrees(2 * math.asin(v.ori[1])),
            *(math.degrees(a) for a in v.fov), v.rect[2], v.rect[3], v.rect[0]))
    check_head_on_trajectory(rep, recs)
    marks = journal_marks(read(d, "journal.txt"))
    if marks:
        gaps = sorted(b[0] - a[0] for a, b in zip(marks, marks[1:]) if a[1] == b[1])
        rep.note("Monado 一共合成了 %d 帧，相邻两帧的间隔：中位数 %.1f 秒，最长 %.1f 秒（软件渲染；没有图层的帧很快，有图层的帧慢）；psl-spaced 提交了 %d 帧" % (
            len(marks), gaps[len(gaps) // 2] if gaps else 0.0, gaps[-1] if gaps else 0.0, len(recs)))
    steps = parse_meta(read(d, "steps.txt"))
    rep.check(steps.get("timeouts", "1") == "0", "客体里没有步骤超时", "timeouts=%s" % steps.get("timeouts", "?"))
    default = parse_layout_lines(read(d, "default-layout"))

    # —— 1. 初始：布局文件不存在，走默认布局；三个应用同时在两眼的画面里
    st = read(d, "initial-status.txt")
    rep.check("layout_source=default" in st and "layout file missing" in st,
              "反向用例：布局文件不存在时 psl-spaced 用默认布局", (st.splitlines() or ["没有 status"])[0][:160])
    rep.check("room_space=stage" in st, "房间系用的是 OpenXR 的 STAGE 空间", "")
    shot = load_shot(rep, d, "initial")
    if shot is None:
        return
    check_frame_shape(rep, shot, views)
    check_apps_present(rep, shot)
    rep.check(len(default) == 3 and all(w in shot["wins"] and all(abs(a - b) < 2e-6 for a, b in zip(
        shot["wins"][w].pos + shot["wins"][w].ori + (shot["wins"][w].width,), default[w].pos + default[w].ori + (default[w].width,))) for w in default),
        "[initial] 三个窗口的位姿和宽度 = 默认布局文件里写的", "；".join("%s %s" % (w, fmt_win(shot["wins"][w])) for w in shot["wins"]))
    doms = {w: shot["refs"][w].img.dominant()[0] for w in shot["refs"]}
    rep.check(len(set(doms.values())) == len(doms) == 3, "[initial] 三个窗口的参考截图主色两两不同（内容能区分是哪个应用）", str(doms))
    ok, _ = check_projection(rep, shot, views)
    if ok:
        # 反向：把两个窗口的参考截图对调、把一个窗口挪 10 厘米、放大 1.25 倍，同一张截屏都必须判失败
        swapped = dict(shot["refs"]); swapped["terminal"], swapped["files"] = shot["refs"]["files"], shot["refs"]["terminal"]
        if (swapped["terminal"].img.w, swapped["terminal"].img.h) == shot["wins"]["terminal"].px:
            check_projection(rep, shot, views, refs=swapped, expect=False, label="反向用例：把终端和文件管理器的参考截图对调，投影检查判失败")
        moved = dict(shot["wins"]); w = moved["browser"]
        moved["browser"] = Window(w.id, w.anchor, (w.pos[0] + 0.10, w.pos[1], w.pos[2]), w.ori, w.width, w.px, w.pinned, w.output)
        check_projection(rep, shot, views, wins=moved, expect=False, label="反向用例：布局里把浏览器右移 10 厘米（画面没动），投影检查判失败")
        scaled = dict(shot["wins"]); w = scaled["files"]
        scaled["files"] = Window(w.id, w.anchor, w.pos, w.ori, w.width * 1.25, w.px, w.pinned, w.output)
        check_projection(rep, shot, views, wins=scaled, expect=False, label="反向用例：布局里把文件管理器放大到 1.25 倍（画面没动），投影检查判失败")
    initial = shot
    finish_shot(d, "initial", shot["img"])

    # —— 2. 脚本化的输入：移动并缩放终端和文件管理器，浏览器不动；往终端里打字
    shot = load_shot(rep, d, "moved")
    if shot is None:
        return
    how = steps.get("input", "?")
    rep.note("输入方式：%s" % {"qmp-keyboard": "QEMU 的虚拟键盘（QMP send-key）→ sway 的按键绑定 → psl-desktopctl", "ctl": "直接调用 psl-desktopctl（容器里没有输入设备）"}.get(how, how))
    a, b = initial["wins"], shot["wins"]
    # 期望：终端沿自己的 +X 滑 0.20 米、宽度 ×1.25；文件管理器沿自己的 +Y 滑 0.10 米、宽度 ×0.8、像素 1200x700
    def expect(w, slide, factor):
        d3 = q_rot(w.ori, slide)
        return v_add(w.pos, d3), w.width * factor
    for wid, slide, factor in (("terminal", (0.20, 0, 0), 1.25), ("files", (0, 0.10, 0), 0.8)):
        if wid in a and wid in b:
            pos, width = expect(a[wid], slide, factor)
            ok = all(abs(x - y) < 1e-5 for x, y in zip(b[wid].pos, pos)) and abs(b[wid].width - width) < 1e-5 and b[wid].ori == a[wid].ori
            rep.check(ok, "[moved] 窗口 %s 到了新位置：沿自己的方向滑动 %s 米，宽度 ×%s" % (wid, slide, factor),
                      "之前 %s；之后 %s" % (fmt_win(a[wid]), fmt_win(b[wid])))
    rep.check("files" in b and b["files"].px == (1200, 700), "[moved] 文件管理器的像素尺寸改成了 1200x700（虚拟输出和抓到的画面都是）",
              "%dx%d" % b["files"].px if "files" in b else "")
    rep.check("browser" in a and "browser" in b and same_window(a["browser"], b["browser"]), "[moved] 浏览器没有动", fmt_win(b["browser"]) if "browser" in b else "")
    check_apps_present(rep, shot)
    # 打字：终端的参考截图变了（多了几行文字），但仍是终端
    t0, t1 = initial["refs"].get("terminal"), shot["refs"].get("terminal")
    if how != "qmp-keyboard":
        rep.note("没有输入设备，这一轮不检查往终端里打字")
    elif t0 and t1 and (t0.img.w, t0.img.h) == (t1.img.w, t1.img.h):
        diff = tot = 0
        for j in range(0, t0.img.h, 3):
            for i in range(0, t0.img.w, 3):
                tot += 1; diff += t0.img.at(i, j) != t1.img.at(i, j)
        rep.check(0.0005 < diff / tot < 0.30, "[moved] 键盘输入到了终端：终端的画面多了文字", "%.2f%% 的采样点变了" % (100.0 * diff / tot))
    ok, _ = check_projection(rep, shot, views)
    if ok:
        check_projection(rep, shot, views, wins={**b, **{w: Window(a[w].id, a[w].anchor, a[w].pos, a[w].ori, a[w].width, b[w].px, a[w].pinned, b[w].output) for w in ("terminal", "files") if w in a and w in b}},
                         expect=False, label="反向用例：用移动之前的布局去对移动之后的截屏，投影检查判失败（窗口确实换了位置）")
    moved = shot
    finish_shot(d, "moved", shot["img"])

    # —— 3. 固定：pinned 的窗口不响应移动和缩放
    pin = read(d, "pin.txt")
    rep.check("pin-set=OK" in pin and "slide-while-pinned=ERR" in pin and "scale-while-pinned=ERR" in pin and "is pinned" in pin,
              "固定（pin）之后，移动和缩放浏览器被拒绝", " ".join(pin.split())[:200])
    after_pin = parse_layout_lines(read(d, "pin-list.txt"))
    rep.check("browser" in after_pin and after_pin["browser"].pinned and all(
        abs(x - y) < 2e-6 for x, y in zip(after_pin["browser"].pos + (after_pin["browser"].width,), moved["wins"]["browser"].pos + (moved["wins"]["browser"].width,))),
        "固定之后浏览器的位姿和宽度没有变，布局里记着 pinned", fmt_win(after_pin["browser"]) if "browser" in after_pin else "")

    # —— 4. 重启会话：布局恢复
    before_file = parse_layout_lines(read(d, "layout-before-restart"))
    after_file = parse_layout_lines(read(d, "layout-after-restart"))
    rep.check(len(before_file) == 3 and read(d, "layout-before-restart") == read(d, "layout-after-restart"),
              "重启会话前后，布局文件逐字相同", "%d 个窗口" % len(before_file))
    rst = read(d, "restart.txt")
    rep.check("stopped=1" in rst and "apps-gone=1" in rst, "重启会话时旧的合成器、psl-spaced 和三个应用都退出了", " ".join(rst.split())[:200])
    st = read(d, "restored-status.txt")
    rep.check("layout_source=file" in st, "重启后 psl-spaced 从布局文件恢复", (st.splitlines() or ["没有 status"])[0][:160])
    shot = load_shot(rep, d, "restored")
    if shot is None:
        return
    c = shot["wins"]
    rep.check(len(c) == 3 and all(w in c and same_window(c[w], after_pin[w]) for w in after_pin),
              "[restored] 重启后三个窗口的位姿、宽度、像素尺寸、固定状态都和重启前一致", "；".join("%s %s" % (w, fmt_win(c[w])) for w in c))
    pids = parse_meta(read(d, "restart.txt"))
    rep.check(pids.get("pids_before", "") != pids.get("pids_after", "") and len(pids.get("pids_after", "").split(",")) == 3,
              "[restored] 三个应用是重启后新起的进程", "之前 %s，之后 %s" % (pids.get("pids_before"), pids.get("pids_after")))
    check_apps_present(rep, shot)
    check_projection(rep, shot, views, label="重启后三个窗口在两眼画面里的位置和恢复出来的布局一致")
    restored = shot

    # —— 5. 反向用例：关掉文件管理器，“三个窗口都在”的检查必须判失败
    gone = load_shot(rep, d, "missing")
    if gone is not None:
        missing = check_apps_present(rep, gone, quiet=True)
        rep.check(missing == ["files"], "反向用例：文件管理器被关掉之后，“三个应用的窗口都在”这项检查判失败，缺的正是它", "检查器报告缺 %s" % missing)
        # 用关掉之前的参考截图去对这张截屏：文件管理器那一块对不上
        gw = [gone["wins"][w] for w in ("browser", "terminal", "files") if w in gone["wins"]]
        t_after = float(gone["meta"]["mono_after"])
        win = frame_window(gone["marks"], gone["mark"], t_after) if gone["mark"] is not None else None
        t_lo, t_hi = (win[0] - 1.0, win[1] + 1.0) if win else (float(gone["meta"]["mono_before"]) - float(gone["meta"].get("lag", "40")), t_after + 0.5)
        ok, lines, why = verdict(fit(gone["img"], restored["refs"], gw, views, t_lo, t_hi)[1], gw)
        rep.check(not ok and any(x.startswith("files ") for x in why) and not any(x.startswith(("browser ", "terminal ")) for x in why),
                  "反向用例：用关掉之前的参考截图对这张截屏，文件管理器的位置对不上，另外两个窗口仍然对得上", "；".join(why) or "全部符合")
        finish_shot(d, "missing", gone["img"])
    finish_shot(d, "restored", restored["img"])

    # —— 6. 反向用例：布局文件损坏时走默认布局
    st = read(d, "corrupt-status.txt")
    rep.check("layout_source=default" in st and "layout file malformed" in st, "反向用例：布局文件损坏时 psl-spaced 用默认布局并说明原因",
              " / ".join(st.splitlines()[:2])[:200])
    cl = parse_layout_lines(read(d, "corrupt-list.txt"))
    rep.check(len(default) == 3 and all(w in cl and all(abs(x - y) < 2e-6 for x, y in zip(cl[w].pos + (cl[w].width,), default[w].pos + (default[w].width,))) for w in default),
              "布局文件损坏之后三个窗口回到默认布局的位置", "；".join("%s %s" % (w, fmt_win(cl[w])) for w in cl))

    # —— 路径
    env = read(d, "monado-env.txt")
    want = {"desktop-window": "PSL_XR_PATH_RESOLVED=window", "desktop-lease": "PSL_XR_PATH_RESOLVED=lease"}.get(sc)
    if want:
        rep.check(want in env, "上屏方式是 %s" % want.split("=")[1], " ".join(l for l in env.splitlines() if "RESOLVED" in l or "FORCE" in l))
        rep.check("PICO_SWAN_DISPLAY_MODE=bypass" in env, "链路模式是 bypass", "")
        mon = read(d, "monado.log")
        rep.check("pico_swan" in mon, "Monado 用的头显驱动是 pico_swan", "")
        if sc == "desktop-lease":
            rep.check("Lease granted" in read(d, "journal.txt") or "ease granted" in mon, "合成器把头显连接器租给了 Monado", "")
    failed = read(d, "failed-user-units.txt").strip()
    rep.check(failed == "", "结束时没有失败的用户单元", failed[:200])

# ---------- 回放场景 ----------
def read_events(d, name):
    out = []
    for line in read(d, name).splitlines():
        out.append(json.loads(line))
    return out

def rules_windows(wins):
    """psl-spacectl list 解析出来的窗口表 → spacerules 用的窗口表（顺序不变）。"""
    return [spacerules.Win(w.id, w.anchor, w.pos, w.ori, w.width, w.px, w.pinned, w.builtin,
                           shown=not w.hidden and not w.panel and (w.builtin or w.output != "-")) for w in wins.values()]

def in_room(wins, planes, head):
    """把窗口表换成都以房间系为锚点的（贴在平面上的窗口用房间文件里的平面算出房间系位姿）。定不下来的窗口丢掉。"""
    out = {}
    for w in wins.values() if isinstance(wins, dict) else wins:
        if w.anchor == "room" or w.anchor == "head":
            out[w.id] = w; continue
        pose = spacerules.room_pose(spacerules.Win(w.id, w.anchor, w.pos, w.ori, w.width, w.px), planes, head)
        if pose is not None:
            nw = Window(w.id, "room", pose[0], pose[1], w.width, w.px, w.pinned, w.output)
            out[w.id] = nw
    return out

def check_projection_at(rep, shot, views, head, wins, label, expect=True, refs=None, note=""):
    """头部位姿已知（来自录制）时的投影检查：不搜索，直接用这个位姿。wins 是 {id: Window}（房间系或头显系）。"""
    refs = refs if refs is not None else shot["refs"]
    ws = [w for w in wins.values() if w.id in refs and w.output != "-" and not getattr(w, "hidden", False)]
    ev = evaluate(shot["img"], refs, ws, views, head, FULL_POINTS)
    ok, lines, why = verdict(ev, ws, len(views))
    yaw = math.degrees(2 * math.atan2(head[1][1], head[1][3]))
    detail = "%s头部 %.3f,%.3f,%.3f 偏航 %.1f°，%d 个窗口；%s" % (note, head[0][0], head[0][1], head[0][2], yaw, len(ws), "；".join(why) if why else "全部符合")
    if expect:
        rep.check(ok and len(ws) > 0, shot["tag"] + label, detail)
        for line in lines:
            rep.note(shot["tag"] + line)
    else:
        rep.check(not ok, shot["tag"] + label, detail)
    return ok

def close_window(a, b, tol=2e-4):
    return (a.anchor == b.anchor and abs(a.width - b.width) < 1e-6 and all(abs(x - y) <= tol for x, y in zip(a.pos, b.pos))
            and min(max(abs(x - y) for x, y in zip(a.ori, b.ori)), max(abs(x + y) for x, y in zip(a.ori, b.ori))) <= tol)

def summon_pose(head, dist=1.2, drop=0.10):
    """psl-spaced 的 summon：头的水平前方 dist 米、比头低 drop 米、面朝头。"""
    d = q_rot(head[1], (0.0, 0.0, -1.0)); n = math.hypot(d[0], d[2])
    yaw = math.atan2(-d[0], -d[2])
    return (head[0][0] + dist * d[0] / n, head[0][1] - drop, head[0][2] + dist * d[2] / n), (0.0, math.sin(yaw / 2), 0.0, math.cos(yaw / 2))

EVENT_TYPES = {"window_move", "gaze_enter", "gaze_leave", "grab", "release", "key"}

def replay_scenario(rep, d, sc):
    recdir = os.environ.get("REC_DIR", "/rec")
    try:
        rec = spacerules.Recording(os.path.join(recdir, "desk-drag"))
        rec_changed = spacerules.Recording(os.path.join(recdir, "desk-drag-changed"))
    except (OSError, ValueError) as e:
        rep.check(False, "读得到录制 desk-drag 和 desk-drag-changed", str(e)); return
    rep.check(read(d, "recording-manifest.json") == read(recdir, "desk-drag/manifest.json"), "客体回放的就是这段录制（清单相同）",
              "%d 帧，帧间隔 %d ns，输入摘要 %s" % (rec.frames, rec.interval, rec.manifest.get("inputs_sha256", "")[:12]))
    steps = parse_meta(read(d, "steps.txt"))
    rep.check(steps.get("timeouts", "1") == "0", "客体里没有步骤超时", "timeouts=%s" % steps.get("timeouts", "?"))
    recs = frame_log(d, "r1-frames.jsonl")
    views = views_from_log(recs)
    if not rep.check(views is not None, "帧日志里有两只眼的视场和视口", "%d 条记录" % len(recs)):
        return
    st = read(d, "r1-status.txt")
    m = re.search(r"^space sim_clock=(\S+) input=(\S*) focused=(\d) planes=(\d+)", st, re.M)
    rep.check(bool(m) and m.group(1) == "on" and m.group(2).rstrip(",") == "gaze,hands,controllers" and int(m.group(4)) == len(rec.planes),
              "psl-spaced 接上了驱动的帧时钟，注视、手、手柄三种输入都有，房间文件里的平面都读到了",
              (m.group(0) if m else "status 里没有 space 这一行") + "；房间文件里有 %d 个平面" % len(rec.planes))
    rep.check("room_space=stage" in st, "房间系用的是 OpenXR 的 STAGE 空间", "")

    # —— 1. 头部位姿来自录制
    seen = {}; bad = 0; worst = 0.0; order_ok = True; last = 0
    for r in recs:
        f = r.get("sim_frame")
        if f is None or not r.get("head", {}).get("valid"):
            continue
        if f < last: order_ok = False
        if f > last + 1 and last: order_ok = False
        last = f
        seen[f] = seen.get(f, 0) + 1
        hp, hq = rec.head_pose(f)
        e = max(max(abs(a - b) for a, b in zip(r["head"]["pos"], hp)),
                min(max(abs(a - b) for a, b in zip(r["head"]["ori"], hq)), max(abs(a + b) for a, b in zip(r["head"]["ori"], hq))))
        worst = max(worst, e); bad += e > 2e-4
    rep.check(len(seen) == rec.frames and bad == 0, "psl-spaced 每一帧用的头部位姿 = 录制里同一帧的头部位姿",
              "帧日志覆盖录制的 %d / %d 帧，最大偏差 %.2e（米或四元数分量）" % (len(seen), rec.frames, worst))
    rep.check(order_ok and all(seen.get(f, 0) == 1 for f in range(2, rec.frames)), "回放开始后每出一帧录制前进一帧：不跳帧，不重复",
              "第 1 帧出现 %d 次（回放开始前停在这里），最后一帧出现 %d 次（回放结束后停在这里）" % (seen.get(1, 0), seen.get(rec.frames, 0)))
    head1, headN = rec.head_pose(1), rec.head_pose(rec.frames)
    rep.note("录制的头部位姿：第 1 帧偏航 %.1f°，最后一帧偏航 %.1f°" % tuple(math.degrees(2 * math.atan2(h[1][1], h[1][3])) for h in (head1, headN)))

    # —— 2. 回放前：贴在墙上的浏览器、终端、文件管理器、虚拟键盘
    before = load_shot(rep, d, "r1-before")
    if before is None:
        return
    check_frame_shape(rep, before, views)
    check_apps_present(rep, before)
    bw = before["wins"]
    br = bw.get("browser")
    rep.check(br is not None and br.anchor == "plane:wall.front" and br.pinned and all(abs(a - b) < 1e-6 for a, b in zip(br.pos, (0.0, 0.5, 0.01))),
              "[r1-before] 浏览器的锚点是房间文件里的平面 wall.front，面内偏移 (0, 0.5)，离墙面 1 厘米，已固定",
              "" if br is None else "anchor=%s pos=%s pinned=%s" % (br.anchor, br.pos, br.pinned))
    kb = bw.get("keyboard")
    rep.check(kb is not None and kb.builtin and not kb.hidden and "keyboard" in before["refs"], "[r1-before] 虚拟键盘的面板在显示（psl-spaced 自己画的，640x240）",
              "" if kb is None else fmt_win(kb))
    if "keyboard" in before["refs"]:
        im = before["refs"]["keyboard"].img
        keys = sum(near(im.at(int(im.w * (c + 0.12) / 10), int(im.h * (r + 0.5) / 4)), (72, 76, 96), 2) for r in range(4) for c in range(10))
        white = sum(1 for y in range(0, im.h, 2) for x in range(0, im.w, 2) if im.at(x, y) == (255, 255, 255))
        rep.check(keys == 40 and white > 400, "[r1-before] 面板上是 4 行 10 列的按键，上面有字", "%d 个键位是键的底色，%d 个白色采样点" % (keys, white))
    planes = rec.planes
    ok = check_projection_at(rep, before, views, head1, in_room(bw, planes, head1),
                             "回放前：四个窗口在两眼画面里的位置 = 用录制第 1 帧的头部位姿和房间文件里的平面算出的投影")
    if ok:
        default = parse_layout_lines(read(d, "default-layout") or "")
        wrong = dict(in_room(bw, planes, head1))
        w = wrong["browser"]
        wrong["browser"] = Window(w.id, "room", (0.0, 1.80, -1.60), (0.0, 0.0, 0.0, 1.0), w.width, w.px, w.pinned, w.output)
        check_projection_at(rep, before, views, head1, wrong, "反向用例：把浏览器当成还在默认位置（没有贴到墙上），投影检查判失败", expect=False)
        off = dict(planes); c, q = planes["wall.front"]; off["wall.front"] = ((c[0], c[1], c[2] - 0.30), q)
        check_projection_at(rep, before, views, head1, in_room(bw, off, head1), "反向用例：把房间文件里的前墙推远 30 厘米，投影检查判失败", expect=False)
    finish_shot(d, "r1-before", before["img"])

    # —— 3. 窗口事件
    interval = rec.interval
    try:
        ev1 = read_events(d, "r1-events.jsonl")
    except ValueError as e:
        rep.check(False, "events 流的每一行都是 JSON", str(e)); return
    fmt_ok = all(isinstance(e.get("t"), int) and isinstance(e.get("frame"), int) and e.get("type") in EVENT_TYPES and isinstance(e.get("object"), str)
                 and e["t"] == (e["frame"] - 1) * interval for e in ev1)
    mono_ok = all(a["t"] <= b["t"] for a, b in zip(ev1, ev1[1:]))
    ids = set(parse_layout_lines(read(d, "r1-after-list.txt")))
    rep.check(len(ev1) > 0 and fmt_ok and mono_ok and all(e["object"] in ids for e in ev1),
              "events 流：每行是一条 JSON，有 t、frame、type、object；t 是模拟时间 = (帧号 − 1) × 帧间隔，不倒退；object 是布局里的窗口标识",
              "%d 条，类型 %s" % (len(ev1), sorted({e["type"] for e in ev1})))
    cmd1 = [e for e in ev1 if e.get("by") == "command"]
    act1 = [e for e in ev1 if e.get("by") != "command"]
    rep.check(len(cmd1) >= 1 and ev1[:len(cmd1)] == cmd1 and all(e["type"] == "window_move" and e["frame"] == 1 for e in cmd1),
              "回放开始前用命令摆布局产生的事件排在最前面，都记在第 1 帧上", "%d 条 by=command 的 window_move" % len(cmd1))
    before_list = parse_layout_lines(read(d, "r1-before-list.txt"))
    stats = {}
    wins_exp = rules_windows(before_list)
    expected = spacerules.simulate(rec, wins_exp, stats)
    kinds = {}
    for e in expected: kinds[e["type"]] = kinds.get(e["type"], 0) + 1
    grabs = [(e["object"], e["by"]) for e in expected if e["type"] == "grab"]
    rep.check(grabs == [("terminal", "hand_right"), ("files", "ctrl_right")] and kinds.get("key") == 4 and stats.get("refused_pinned", 0) >= 1,
              "按规则在录制的真值上算出的预期：右手抓终端，右手柄抓文件管理器，四次按键；对着固定住的浏览器捏合不算抓取",
              "预期 %d 条：%s；被固定挡下的抓取 %d 次" % (len(expected), kinds, stats.get("refused_pinned", 0)))
    ok, detail, wp, wq = spacerules.compare_events(act1, expected)
    rep.check(ok, "psl-spaced 写的窗口事件 = 预期事件（条数、顺序、帧号、类型、对象、执行器、按键相同；位姿在容差内）",
              "%s；位置最大差 %.2e 米，四元数最大差 %.2e" % (detail, wp, wq))
    after_list = parse_layout_lines(read(d, "r1-after-list.txt"))
    exp_final = {w.id: w for w in wins_exp}
    moved_ok = all(wid in after_list and close_window(after_list[wid], exp_final[wid]) for wid in exp_final)
    rep.check(moved_ok, "回放结束时每个窗口的位姿 = 按轨迹算出的位姿",
              "；".join("%s %s" % (wid, fmt_win(after_list[wid])) for wid in ("terminal", "files") if wid in after_list))
    tb, ta = before_list.get("terminal"), after_list.get("terminal")
    rep.check(tb is not None and ta is not None and all(abs((a - b) - dlt) < 2e-4 for a, b, dlt in zip(ta.pos, tb.pos, (0.12, 0.08, -0.08))) and ta.ori == tb.ori,
              "终端平移的量 = 轨迹脚本里右手移动的量 (+0.12, +0.08, −0.08) 米，朝向没变", "" if not (tb and ta) else "之前 %s，之后 %s" % (tb.pos, ta.pos))
    fb, fa = before_list.get("files"), after_list.get("files")
    rep.check(fb is not None and fa is not None and max(abs(a - b) for a, b in zip(fa.pos, fb.pos)) > 0.1 and fa.ori != fb.ori,
              "文件管理器跟着右手柄平移并转动了", "" if not (fb and fa) else "之前 %s，之后 %s" % (fmt_win(fb), fmt_win(fa)))
    rep.check("browser" in after_list and same_window(after_list["browser"], before_list["browser"]), "固定住的浏览器没有动", "")
    layout = parse_layout_lines(read(d, "r1-layout"))
    rep.check(all(wid in layout and same_window(layout[wid], after_list[wid]) for wid in after_list) and "anchor=plane:wall.front" in read(d, "r1-layout"),
              "布局文件里记的 = 回放结束时的窗口表（放下窗口时存盘）；贴墙的窗口记成 anchor=plane:wall.front", "%d 个窗口" % len(layout))

    # —— 4. 回放后的画面
    after = load_shot(rep, d, "r1-after")
    if after is not None:
        check_apps_present(rep, after)
        ok = check_projection_at(rep, after, views, headN, in_room(after["wins"], planes, headN),
                                 "回放后：窗口在两眼画面里的位置 = 用录制最后一帧的头部位姿和回放后的布局算出的投影")
        if ok:
            check_projection_at(rep, after, views, head1, in_room(after["wins"], planes, head1),
                                "反向用例：换成录制第 1 帧的头部位姿（头还没转），投影检查判失败", expect=False)
            check_projection_at(rep, after, views, headN, in_room({**after["wins"], **{w: Window(w, before_list[w].anchor, before_list[w].pos, before_list[w].ori, before_list[w].width, after["wins"][w].px, False, after["wins"][w].output) for w in ("terminal", "files")}}, planes, headN),
                                "反向用例：用回放前的布局去对回放后的截屏，投影检查判失败（窗口确实被拖走了）", expect=False)
            # 改动过的轨迹算出的窗口位置去对这张截屏：必须对不上
            wins_chg = rules_windows(before_list)
            spacerules.simulate(rec_changed, wins_chg)
            chg = dict(after["wins"])
            for w in wins_chg:
                if w.id in chg and w.id in ("terminal", "files"):
                    chg[w.id] = Window(w.id, w.anchor, w.pos, w.ori, w.width, chg[w.id].px, False, chg[w.id].output)
            check_projection_at(rep, after, views, headN, in_room(chg, planes, headN),
                                "反向用例：用改动过的轨迹（右手多移 5 厘米）算出的窗口位置去对这张截屏，投影检查判失败", expect=False)
        finish_shot(d, "r1-after", after["img"])

    # —— 5. 两次回放逐行相同；改动轨迹后不同
    e1, e2, ec = read(d, "r1-events.jsonl"), read(d, "r2-events.jsonl"), read(d, "rc-events.jsonl")
    rep.check(len(e1) > 0 and e1 == e2, "同一段录制回放两次，窗口事件逐行相同", "%d 行和 %d 行" % (len(e1.splitlines()), len(e2.splitlines())))
    rep.check(read(d, "r1-layout") == read(d, "r2-layout") and read(d, "r1-layout") != "", "两次回放之后的布局文件逐字相同", "")
    rep.check(len(ec) > 0 and ec != e1, "反向用例：回放改动过的轨迹，窗口事件和第一次回放不同", "%d 行" % len(ec.splitlines()))
    try:
        actc = [e for e in read_events(d, "rc-events.jsonl") if e.get("by") != "command"]
    except ValueError:
        actc = []
    okc, detailc, _, _ = spacerules.compare_events(actc, expected)
    rep.check(not okc, "反向用例：改动过的轨迹回放出来的事件去和原轨迹的预期事件比，比较判失败", detailc)
    exp_c = spacerules.simulate(rec_changed, rules_windows(parse_layout_lines(read(d, "rc-before-list.txt"))))
    okcc, detailcc, wp, wq = spacerules.compare_events(actc, exp_c)
    rep.check(okcc, "改动过的轨迹回放出来的事件 = 按改动过的轨迹算出的预期事件", "%s；位置最大差 %.2e 米" % (detailcc, wp))


    # —— 5b. 回放进行中的画面：第二次回放停在第 95 帧（右手正拖着终端，头不动）和第 221 帧（右手柄正拖着文件管理器，头正在转）
    recs2 = frame_log(d, "r2-frames.jsonl")
    seen2 = {}; held_seen = {}; order2 = True; last = 0
    for r in recs2:
        f = r.get("sim_frame")
        if f is None or not r.get("head", {}).get("valid"):
            continue
        if f < last or (last and f > last + 1): order2 = False
        last = f
        seen2[f] = seen2.get(f, 0) + 1
        if r.get("live"):
            held_seen[f] = held_seen.get(f, 0) + 1
    hold_txt = read(d, "r2-hold.txt")
    rep.check(hold_txt.startswith("OK 2 frames to hold") and hold_txt.count("OK released frame") == 2, "回放开始前告诉 psl-spaced 在第 95 帧和第 221 帧停住，两次都放行了", " / ".join(hold_txt.split("\n"))[:160])
    rep.check(order2 and len(seen2) == rec.frames and all(held_seen.get(f, 0) == 1 for f in range(2, rec.frames)) and seen2.get(95, 0) > 1 and seen2.get(221, 0) > 1,
              "停住不打乱回放：录制的每一帧仍然只处理一次、不跳帧；停住期间帧号不动，psl-spaced 照常提交画面",
              "帧日志覆盖 %d / %d 帧；停在第 95 帧时提交了 %d 帧，停在第 221 帧时提交了 %d 帧" % (len(seen2), rec.frames, seen2.get(95, 0), seen2.get(221, 0)))
    before2 = parse_layout_lines(read(d, "r2-before-list.txt"))
    wins_end = rules_windows(before2); spacerules.simulate(rec, wins_end)
    end_pose = {w.id: w for w in wins_end}
    for N, wid, by, head_moves in ((95, "terminal", "右手", False), (221, "files", "右手柄", True)):
        hs = load_shot(rep, d, "r2-hold-%d" % N)
        if hs is None:
            continue
        clock = read(d, "r2-hold-%d-clock.txt" % N)
        rep.check((" held=%d " % N) in clock and clock.startswith("OK frame=%d " % N), hs["tag"] + "截屏的时候回放停在第 %d 帧" % N, clock.strip()[:120])
        wins_n = rules_windows(before2)
        ev_n = spacerules.simulate(rec, wins_n, stop=N)
        holder = None
        for e in ev_n:
            if e["type"] == "grab": holder = (e["object"], e["by"])
            elif e["type"] == "release": holder = None
        exp_n = {w.id: w for w in wins_n}
        hl = hs["wins"]
        b0, mid, fin = before2.get(wid), exp_n.get(wid), end_pose.get(wid)
        dist = lambda a, b: math.dist(a.pos, b.pos)
        rep.check(holder is not None and holder[0] == wid and b0 is not None and dist(mid, b0) > 0.02 and dist(mid, fin) > 0.02,
                  hs["tag"] + "按规则算到第 %d 帧：%s正拖着窗口 %s，窗口在拖动的中途" % (N, by, wid),
                  "拿着它的是 %s；离拖动前 %.3f 米，离拖动结束时 %.3f 米" % (holder, dist(mid, b0) if b0 else -1, dist(mid, fin)))
        rep.check(all(i in hl and close_window(hl[i], exp_n[i]) for i in exp_n), hs["tag"] + "psl-spaced 的窗口表里每个窗口的位姿 = 按轨迹算到第 %d 帧的位姿" % N,
                  "%s %s" % (wid, fmt_win(hl[wid]) if wid in hl else "不在"))
        # 投影用的窗口位姿是按规则算出来的（不是 psl-spaced 报的），头部位姿是录制里这一帧的
        proj = {i: Window(i, exp_n[i].anchor if i in exp_n else w.anchor, exp_n[i].pos if i in exp_n else w.pos, exp_n[i].ori if i in exp_n else w.ori,
                          w.width, w.px, w.pinned, w.output) for i, w in hl.items()}
        for i, w in hl.items(): proj[i].hidden = w.hidden
        head_n = rec.head_pose(N)
        ok = check_projection_at(rep, hs, views, head_n, in_room(proj, planes, head_n),
                                 "回放停在第 %d 帧：窗口在两眼画面里的位置 = 用录制第 %d 帧的头部位姿和按轨迹算到这一帧的窗口位姿算出的投影" % (N, N))
        if ok:
            def with_pose(src):
                p2 = dict(proj); w = proj[wid]
                p2[wid] = Window(wid, src.anchor, src.pos, src.ori, w.width, w.px, w.pinned, w.output)
                return p2
            check_projection_at(rep, hs, views, head_n, in_room(with_pose(b0), planes, head_n),
                                "反向用例：把 %s 当成还在拖动之前的位置，投影检查判失败" % wid, expect=False)
            check_projection_at(rep, hs, views, head_n, in_room(with_pose(fin), planes, head_n),
                                "反向用例：把 %s 当成已经在拖动结束时的位置，投影检查判失败" % wid, expect=False)
            if head_moves:
                y1, yn, ye = (math.degrees(2 * math.atan2(h[1][1], h[1][3])) for h in (head1, head_n, headN))
                rep.check(abs(yn - y1) > 1.0 and abs(yn - ye) > 1.0, hs["tag"] + "这一帧头正转到一半", "偏航：第 1 帧 %.1f°，第 %d 帧 %.1f°，最后一帧 %.1f°" % (y1, N, yn, ye))
                check_projection_at(rep, hs, views, head1, in_room(proj, planes, head1), "反向用例：换成录制第 1 帧的头部位姿（头还没转），投影检查判失败", expect=False)
                check_projection_at(rep, hs, views, headN, in_room(proj, planes, headN), "反向用例：换成录制最后一帧的头部位姿（头已经转完），投影检查判失败", expect=False)
        finish_shot(d, "r2-hold-%d" % N, hs["img"])

    # —— 6. 虚拟键盘打字
    clock = read(d, "r1-clock.txt")
    rep.check(read(d, "r1-typed.txt") == "psl\n" and "keys_failed=0" in clock.split(),
              "虚拟键盘：回放里左手柄的射线依次点了 p、s、l、回车，终端里的 cat 收到的正是 psl 加换行", "文件内容 %r；%s" % (read(d, "r1-typed.txt"), clock.strip()[:160]))
    rep.check(read(d, "typed-cmd.txt") == "psl\nok\n", "虚拟键盘：用命令按 o、k、回车，同样打进了有键盘焦点的终端（文件里多了一行 ok）", "文件内容 %r" % read(d, "typed-cmd.txt"))
    hid = parse_layout_lines(read(d, "vkbd-hidden-list.txt")).get("keyboard")
    rep.check(hid is not None and hid.hidden, "虚拟键盘收起后不再显示（窗口表里标着 hidden）", "")

    # —— 7. 启动器
    l1 = read(d, "launch-1.txt"); l2 = read(d, "launch-2.txt")
    shot = load_shot(rep, d, "launch")
    if shot is not None:
        lw = shot["wins"]
        rep.check(l1.startswith("OK terminal-2 HEADLESS-") and "terminal-2" in lw and lw["terminal-2"].output.startswith("HEADLESS-"),
                  "启动器：psl-desktopctl launch terminal 开出新窗口 terminal-2，它有自己的虚拟显示器并进了布局", l1.strip()[:80])
        ll = parse_layout_lines(read(d, "launcher-list.txt"))
        lt = tree_apps(read(d, "launcher-tree.json"))
        rep.check("launcher" in ll and ll["launcher"].output.startswith("HEADLESS-") and "psl-launcher" in lt.get(ll["launcher"].output, []),
                  "启动器：psl-desktopctl launcher 打开了菜单窗口（app_id psl-launcher）", l2.strip()[:80])
        rep.check("calendar-2" in lw and lw["calendar-2"].output.startswith("HEADLESS-") and any(a.startswith("psl-calendar-2-") for a in shot["apps"].get(lw["calendar-2"].output, [])),
                  "启动器：在菜单里按数字键 3，启动了列表里的第三项（calendar），新窗口 calendar-2 进了布局", "%s" % shot["apps"].get(lw["calendar-2"].output if "calendar-2" in lw else "", []))
        rep.check("launcher" in lw and lw["launcher"].output == "-", "启动器：选完之后菜单窗口自己关掉了", "")
        if "calendar-2" in lw:
            pos, ori = summon_pose(headN)
            w = lw["calendar-2"]
            rep.check(all(abs(a - b) < 1e-3 for a, b in zip(w.pos + w.ori, pos + ori)) and abs(w.width - 0.5) < 1e-6,
                      "启动器：新窗口出现在头的正前方 1.2 米、比头低 0.1 米、面朝头（头部位姿是录制最后一帧的）", "%s，预期位置 %.3f,%.3f,%.3f" % (fmt_win(w), *pos))
        layout = parse_layout_lines(read(d, "launch-layout"))
        rep.check("terminal-2" in layout and "calendar-2" in layout, "启动器：新窗口写进了布局文件", "%d 个窗口" % len(layout))
        check_projection_at(rep, shot, views, headN, in_room(lw, planes, headN), "启动器开出的窗口和原有的窗口都在两眼画面里按布局算出的位置上")
        launch_ref = shot["refs"].get("terminal-2")
        finish_shot(d, "launch", shot["img"])
        # —— 8. 多个窗口共用一个显示器
        sh = load_shot(rep, d, "shared")
        if sh is not None and "terminal-2" in sh["wins"]:
            out = sh["wins"]["terminal-2"].output
            apps = sh["apps"].get(out, [])
            rep.check(read(d, "shared.txt").startswith("OK terminal-2 ") and len(apps) == 2 and any(a.startswith("psl-terminal-2-") for a in apps),
                      "共用显示器：psl-desktopctl launch calendar --on terminal-2 之后，terminal-2 的虚拟显示器上有两个应用窗口", "输出 %s 上：%s" % (out, apps))
            rep.check(set(sh["wins"]) == set(lw), "共用显示器：没有多出新的空间窗口", "%d 个" % len(sh["wins"]))
            a, b = launch_ref, sh["refs"].get("terminal-2")
            if a and b and (a.img.w, a.img.h) == (b.img.w, b.img.h):
                half = sum(a.img.at(x, y) != b.img.at(x, y) for y in range(0, a.img.h, 4) for x in range(a.img.w // 2 + 8, a.img.w, 4))
                tot = len(range(0, a.img.h, 4)) * len(range(a.img.w // 2 + 8, a.img.w, 4))
                rep.check(half / tot > 0.005, "共用显示器：这个显示器的右半边现在是第二个应用的画面（和启动前不同）", "右半边 %.1f%% 的采样点变了" % (100.0 * half / tot))
            check_projection_at(rep, sh, views, headN, in_room(sh["wins"], planes, headN), "共用显示器：两个应用平铺在同一个空间窗口里，窗口仍在按布局算出的位置上")
            finish_shot(d, "shared", sh["img"])


    # —— 8b. 设置
    stx = parse_meta(read(d, "settings.txt"))
    rep.check(stx.get("default") == "1.20 auto", "设置：没有改过时，新窗口的距离是 1.20 米，宽度用应用自己的（auto）", "default=%s" % stx.get("default"))
    rep.check(stx.get("set-distance") == "OK launch.distance=0.90" and stx.get("set-width") == "OK launch.width=0.40" and stx.get("add") == "OK added note",
              "设置：psl-desktopctl settings 把新窗口的距离改成 0.9 米、宽度改成 0.4 米，往启动器的列表里加了一项 note",
              "%s；%s；%s" % (stx.get("set-distance"), stx.get("set-width"), stx.get("add")))
    rep.check("不能设成" in stx.get("set-bad", "") and "没有这个设置" in stx.get("set-unknown", ""), "反向用例：距离设成 99 米、设一个没有的键，都被拒绝",
              "%s / %s" % (stx.get("set-bad", "")[:70], stx.get("set-unknown", "")[:60]))
    sl = parse_meta(read(d, "settings-list.txt"))
    rep.check(sl.get("launch.distance") == "0.90" and sl.get("launch.width") == "0.40" and sl.get("launcher", "").endswith("/.config/psl-desktop/launcher.conf"),
              "设置：列出来的是改过的值，启动器用的是用户自己的列表", " ".join(read(d, "settings-list.txt").split()))
    snl = parse_layout_lines(read(d, "settings-launch-list.txt"))
    if rep.check(read(d, "settings-launch.txt").startswith("OK note-2 HEADLESS-") and "note-2" in snl, "设置：加进列表的 note 能启动，新窗口 note-2 进了布局", read(d, "settings-launch.txt").strip()[:60]):
        pos, ori = summon_pose(headN, 0.9)
        w = snl["note-2"]
        rep.check(all(abs(a - b) < 1e-3 for a, b in zip(w.pos + w.ori, pos + ori)) and abs(w.width - 0.4) < 1e-6 and w.want_px == (640, 400),
                  "设置起作用：新窗口出现在头的正前方 0.9 米（不是默认的 1.2 米），宽 0.4 米（不是列表里写的 0.5 米）", "%s，预期位置 %.3f,%.3f,%.3f" % (fmt_win(w), *pos))
        far, _ = summon_pose(headN, 1.2)
        rep.check(math.dist(w.pos, far) > 0.25, "反向用例：它不在默认距离 1.2 米的位置上", "离那个位置 %.3f 米" % math.dist(w.pos, far))
    sml = parse_layout_lines(read(d, "settings-menu-list.txt")); smt = tree_apps(read(d, "settings-menu-tree.json"))
    rep.check("settings" in sml and sml["settings"].output.startswith("HEADLESS-") and "psl-settings" in smt.get(sml["settings"].output, []),
              "设置的菜单：psl-desktopctl settings menu 打开了菜单窗口（app_id psl-settings）", read(d, "settings-menu.txt").strip()[:60])
    sla = parse_meta(read(d, "settings-list-after-menu.txt"))
    rep.check(sla.get("launch.distance") == "1.20" and sla.get("launch.width") == "0.40", "设置的菜单：按数字键 1，距离换到下一档（0.90 → 1.20），另一项没有动",
              " ".join(read(d, "settings-list-after-menu.txt").split()))
    sf = read(d, "settings-file")
    rep.check(sorted(sf.split()) == ["launch.distance=1.20", "launch.width=0.40"] and "note|640x400|0.50|" in read(d, "settings-launcher-file"),
              "设置写在用户的配置目录里：settings 里是这两个键，launcher.conf 里有加的那一项", " ".join(sf.split()))
    slr = read(d, "settings-list-restored.txt")
    rep.check(slr != "" and slr == read(d, "settings-list-after-menu.txt"), "重启会话后设置还在：列出来的和重启前逐字相同", " ".join(slr.split()))

    # —— 8c. 通知
    nb = parse_layout_lines(read(d, "notify-before-list.txt"))
    rep.check("notifications" not in nb or nb["notifications"].output == "-", "通知：没有通知的时候，空间里没有通知的面板", "")
    nd = read(d, "notify-daemon.txt")
    rep.check("rc=0" in read(d, "notify-send.txt") and nd.startswith("aa{sv} 1 ") and '"PSL desktop"' in nd and '"notification check"' in nd,
              "通知：notify-send 发的一条通知到了通知守护进程（mako 报告现在有 1 条，标题和正文相同）", nd.strip()[:100])
    ex = load_shot(rep, d, "extras")
    if ex is not None:
        ew = ex["wins"]; nw = ew.get("notifications")
        rep.check(nw is not None and nw.output.startswith("HEADLESS-") and nw.panel and not nw.hidden and nw.anchor == "head" and nw.px == (480, 160),
                  "[extras] 通知的面板在显示：窗口 notifications 对应画通知的那个虚拟显示器，跟着头走（anchor=head）", "" if nw is None else "输出 %s，%s" % (nw.output, fmt_win(nw)))
        if "notifications" in ex["refs"]:
            im = ex["refs"]["notifications"].img
            bg = sum(near(im.at(x, y), (0x1f, 0x3a, 0x5f), 6) for y in range(1, im.h, 3) for x in range(1, im.w, 3))
            white = sum(min(im.at(x, y)) > 200 for y in range(1, im.h, 2) for x in range(1, im.w, 2))
            tot = len(range(1, im.h, 3)) * len(range(1, im.w, 3))
            rep.check(bg / tot > 0.15 and white > 60, "[extras] 画通知的显示器上是 mako 画的一条通知：配置里的底色上有白色的字", "底色占 %.0f%%，白色采样点 %d 个" % (100.0 * bg / tot, white))
        rep.check("note-2" in ew and any(a.startswith("psl-note-2-") for a in ex["apps"].get(ew["note-2"].output, [])), "[extras] 设置里加的那个应用的窗口 note-2 在它的虚拟显示器上", "")
        rep.check("settings" in ew and ew["settings"].output == "-", "[extras] 设置的菜单按 q 之后关掉了", "")
        ok = check_projection_at(rep, ex, views, headN, in_room(ew, planes, headN), "通知的面板、设置里加的应用的窗口和原有的窗口，都在两眼画面里按布局算出的位置上")
        if ok and nw is not None:
            wrong = dict(in_room(ew, planes, headN))
            wrong["notifications"] = Window(nw.id, nw.anchor, (nw.pos[0] - 0.10, nw.pos[1], nw.pos[2]), nw.ori, nw.width, nw.px, nw.pinned, nw.output)
            check_projection_at(rep, ex, views, headN, wrong, "反向用例：把通知的面板当成偏左 10 厘米，投影检查判失败", expect=False)
            fixed = dict(in_room(ew, planes, headN))
            fixed["notifications"] = Window(nw.id, "room", nw.pos, nw.ori, nw.width, nw.px, nw.pinned, nw.output)
            check_projection_at(rep, ex, views, headN, fixed, "反向用例：把面板的位姿当成房间系里的（不是相对头的），投影检查判失败", expect=False)
        finish_shot(d, "extras", ex["img"])
    na = parse_layout_lines(read(d, "notify-after-list.txt"))
    rep.check("notifications" in na and na["notifications"].output == "-", "通知：关掉这条通知（makoctl dismiss）之后，面板不再显示", "")
    rep.check("window id=notifications anchor=head " in read(d, "extras-layout"), "通知的面板的位置记在布局文件里", "")

    # —— 9. 重启会话后布局恢复（含贴墙的窗口）
    rep.check(read(d, "layout-before-restart") == read(d, "layout-after-restart") and read(d, "layout-before-restart") != "", "重启会话前后，布局文件逐字相同", "")
    rl = parse_layout_lines(read(d, "restored-list.txt"))
    bl = parse_layout_lines(read(d, "layout-before-restart"))
    rep.check("layout_source=file" in read(d, "restored-status.txt") and all(w in rl and same_window(rl[w], bl[w]) for w in ("browser", "terminal", "files")),
              "重启后三个窗口的位姿、锚点（浏览器仍是 plane:wall.front）、固定状态都恢复了", "；".join("%s %s %s" % (w, rl[w].anchor, fmt_win(rl[w])) for w in ("browser", "terminal", "files") if w in rl))
    rs = load_shot(rep, d, "restored")
    if rs is not None:
        check_projection_at(rep, rs, views, head1, in_room(rs["wins"], planes, head1),
                            "重启后（录制回到第 1 帧）三个窗口在两眼画面里的位置 = 恢复出来的布局的投影")
        finish_shot(d, "restored", rs["img"])
    env = read(d, "monado-env.txt")
    rep.check("PICO_SWAN_SIM_CLOCK=frame" in env and "PICO_SWAN_SOURCE=sim" in env, "Monado 的数据源是 copro-sim，驱动按帧推进", "")
    if sc == "desktop-replay-lease":
        rep.check("PSL_XR_PATH_RESOLVED=lease" in env and "PICO_SWAN_DISPLAY_MODE=bypass" in env, "上屏方式是 lease（DRM 租约），回放时的链路模式是 bypass",
                  " ".join(l for l in env.splitlines() if "RESOLVED" in l or "FORCE" in l))
        rep.check("Lease granted" in read(d, "journal.txt") or "ease granted" in read(d, "monado.log"), "合成器把头显连接器租给了 Monado", "")
        rep.check("PSL_VK_CMD_WAIT_ATTEMPTS=" in env, "测试环境给 monado-service 放宽了交换链创建里的等待（软件渲染下一帧比默认的 10 秒长）",
                  " ".join(l for l in env.splitlines() if "PSL_VK_CMD_WAIT_ATTEMPTS" in l))
        # 只是观察，不计入通过与否：不放宽等待（默认 10 秒）时，运行中新开一个窗口会怎样
        dw = parse_meta(read(d, "dw.txt"))
        if dw:
            dl = parse_layout_lines(read(d, "dw-list.txt"))
            shown = sorted(w.id for w in dl.values() if w.output != "-" and w.uploads > 0)
            rep.note("观察（不放宽等待，默认 10 秒；租约路径；只跑了这一次）：psl-desktopctl launch terminal 的结果：%s" % " / ".join(read(d, "dw-launch.txt").split("\n"))[:200])
            rep.note("观察：这期间 Monado 报了 %s 次 VK_TIMEOUT，psl-spaced 报了 %s 次 xrCreateSwapchain failed；psl-spaced 的进程号 %s → %s，psl-desktop.service 的重启次数 %s → %s" % (
                dw.get("monado_timeouts"), dw.get("spaced_create_failed"), dw.get("spaced_pid_before"), dw.get("spaced_pid_after"), dw.get("restarts_before"), dw.get("restarts_after")))
            rep.note("观察：Monado 的进程号 %s → %s（%s）；三个应用的进程号 %s → %s（%s）" % (
                dw.get("monado_pid_before"), dw.get("monado_pid_after"), "没有重启" if dw.get("monado_pid_before") == dw.get("monado_pid_after") else "变了",
                dw.get("apps_before"), dw.get("apps_after"), "没有重启" if dw.get("apps_before") == dw.get("apps_after") else "变了"))
            rep.note("观察：之后显示着（对应到输出并且上传过画面）的窗口：%s；这一步的会话启动里超时 %s 次；环境里有没有放宽等待的变量：%s" % (
                " ".join(shown) or "没有", dw.get("session_timeouts"), "有" if dw.get("env_has_wait") != "0" else "没有"))
            ta = tree_apps(read(d, "dw-tree.json"))
            rep.note("观察：之后各个虚拟显示器上的应用：%s" % "；".join("%s（%s）：%s" % (w.id, w.output, ",".join(ta.get(w.output, [])) or "没有应用窗口") for w in dl.values() if w.output != "-"))
    elif sc.startswith("desktop-"):
        rep.check("PSL_XR_PATH_RESOLVED=window" in env and "PICO_SWAN_DISPLAY_MODE=bypass" in env, "上屏方式是 window，回放时的链路模式是 bypass", "")

    # —— 运行中创建的交换链（第一次回放的那个会话里）
    slog = read(d, "spaced-r1.log")
    first = slog.find("frame 1 submitted")
    late = re.findall(r"window (\S+): swapchain \d+x\d+", slog[first:]) if first >= 0 else []
    want_late = {"keyboard", "terminal-2", "launcher", "calendar-2", "note-2", "settings", "notifications"}
    rep.check(first >= 0 and want_late <= set(late) and "xrCreateSwapchain failed" not in slog and slog.count("psl-spaced: ready,") == 1,
              "运行中（已经在出帧之后）新建的交换链都成功了：虚拟键盘、启动器开的窗口、设置的菜单、通知的面板；psl-spaced 没有重启",
              "出帧之后新建 %d 条：%s" % (len(late), " ".join(late)))
    mlog = read(d, "monado-r1.log")
    rep.check(mlog != "" and "VK_TIMEOUT" not in mlog, "这个会话里 Monado 没有报交换链创建超时", "%d 行日志" % len(mlog.splitlines()))

    # —— 10. DPU 链路模式下的桌面
    dv = views_from_log(frame_log(d, "dpu-frames.jsonl"), "right")
    ds = load_shot(rep, d, "dpu")
    if ds is not None and rep.check(dv is not None, "[dpu] 帧日志里有两只眼的视场和眼图尺寸", ""):
        denv = read(d, "monado-env-dpu.txt")
        rep.check("PICO_SWAN_DISPLAY_MODE=dpu" in denv and "PICO_SWAN_VIEW_ROT=right" in denv, "[dpu] 链路模式是 dpu，眼图旋转是 right（compositor 的 hmd-dpu 配置）", "")
        rep.check((ds["img"].w, ds["img"].h) == (4160, 2176) and [v.rect for v in dv] == [(0, 0, 2080, 2176), (2080, 0, 2080, 2176)],
                  "[dpu] 链路帧是 4160x2176，每只眼的视口 2080x2176，眼图自己是 2176x2080", "截屏 %dx%d，视口 %s" % (ds["img"].w, ds["img"].h, [v.rect for v in dv]))
        check_apps_present(rep, ds)
        ok = check_projection_at(rep, ds, dv, head1, in_room(ds["wins"], planes, head1),
                                 "DPU 模式：三个窗口在链路帧里的位置 = 按布局投影到眼图、再顺时针转 90° 放进视口算出的位置")
        if ok:
            flat = [View(v.pos, v.ori, v.fov, v.rect, "none") for v in dv]
            check_projection_at(rep, ds, flat, head1, in_room(ds["wins"], planes, head1), "反向用例：不考虑眼图的旋转，投影检查判失败", expect=False)
            swapped = [View(dv[1].pos, dv[1].ori, dv[1].fov, dv[0].rect, "right"), View(dv[0].pos, dv[0].ori, dv[0].fov, dv[1].rect, "right")]
            check_projection_at(rep, ds, swapped, head1, in_room(ds["wins"], planes, head1), "反向用例：左右眼对调，投影检查判失败", expect=False)
        finish_shot(d, "dpu", ds["img"])

        # —— 11. psl-spaced 被杀掉之后重新起来（在 DPU 的那个会话里）
        rc = parse_meta(read(d, "recover.txt"))
        rep.check(rc.get("spaced_pid_before", "") not in ("", rc.get("spaced_pid_after")) and rc.get("spaced_pid_after", "") != "",
                  "psl-spaced 被杀掉（SIGKILL）之后又起来了，是一个新的进程", "进程号 %s → %s" % (rc.get("spaced_pid_before"), rc.get("spaced_pid_after")))
        if sc.startswith("desktop-"):
            rep.check(rc.get("restarts_before", "").isdigit() and rc.get("restarts_after", "").isdigit() and int(rc["restarts_after"]) == int(rc["restarts_before"]) + 1,
                      "它是 systemd 按 Restart=on-failure 重新拉起的，只拉了一次", "psl-desktop.service 的重启次数 %s → %s" % (rc.get("restarts_before"), rc.get("restarts_after")))
        rep.check(len(rc.get("apps_before", "").split(",")) == 3 and rc.get("apps_before") == rc.get("apps_after"),
                  "三个应用没有跟着重启（进程号不变）", "%s → %s" % (rc.get("apps_before"), rc.get("apps_after")))
        rep.check(rc.get("monado_pid_before", "") != "" and rc.get("monado_pid_before") == rc.get("monado_pid_after"), "Monado 没有重启", "进程号 %s" % rc.get("monado_pid_after"))
        rs2 = load_shot(rep, d, "dpu-recovered")
        if rs2 is not None:
            rb = parse_layout_lines(read(d, "recover-before-list.txt"))
            rep.check("layout_source=file" in read(d, "recover-status.txt") and all(w in rs2["wins"] and same_window(rs2["wins"][w], rb[w]) and rs2["wins"][w].output == rb[w].output for w in ("browser", "terminal", "files") if w in rb) and len(rb) >= 3,
                      "[dpu-recovered] 重新起来的 psl-spaced 把三个窗口接回了原来的虚拟显示器，位姿和之前一样", "；".join("%s %s" % (w, rs2["wins"][w].output) for w in ("browser", "terminal", "files") if w in rs2["wins"]))
            check_apps_present(rep, rs2)
            ok2 = check_projection_at(rep, rs2, dv, head1, in_room(rs2["wins"], planes, head1), "psl-spaced 重新起来之后，三个窗口又在链路帧里按布局算出的位置上")
            if ok2:
                gone = {k: v for k, v in in_room(rs2["wins"], planes, head1).items()}
                w = gone["terminal"]
                gone["terminal"] = Window(w.id, w.anchor, (w.pos[0] + 0.10, w.pos[1], w.pos[2]), w.ori, w.width, w.px, w.pinned, w.output)
                check_projection_at(rep, rs2, dv, head1, gone, "反向用例：布局里把终端右移 10 厘米，投影检查判失败", expect=False)
            finish_shot(d, "dpu-recovered", rs2["img"])


# ---------- MR 桌面 ----------
def mr_views(views):
    """MR 的链路帧是双倍宽：两只眼的视口都在左半，位置和不带 MR 时相同。"""
    return views

def mr_scenario(rep, d, sc):
    recdir = os.environ.get("REC_DIR", "/rec")
    try:
        rec = spacerules.Recording(os.path.join(recdir, "desk-drag"))
    except (OSError, ValueError) as e:
        rep.check(False, "读得到录制 desk-drag", str(e)); return
    rep.check(read(d, "recording-manifest.json") == read(recdir, "desk-drag/manifest.json"), "客体里的头部位姿来自这段录制（清单相同）；回放没有开始，头停在第 1 帧", "")
    steps = parse_meta(read(d, "steps.txt"))
    rep.check(steps.get("timeouts", "1") == "0", "客体里没有步骤超时", "timeouts=%s" % steps.get("timeouts", "?"))
    recs = frame_log(d, "mr-frames.jsonl")
    views = views_from_log(recs)
    if not rep.check(views is not None, "帧日志里有两只眼的视场和视口", "%d 条记录" % len(recs)):
        return
    head1 = rec.head_pose(1); planes = rec.planes
    hw = [r for r in recs if r.get("head", {}).get("valid")]
    worst = max((max(abs(a - b) for a, b in zip(r["head"]["pos"] + r["head"]["ori"], head1[0] + head1[1])) for r in hw), default=1.0)
    rep.check(len(hw) > 0 and worst < 2e-4 and all(r.get("sim_frame") == 1 for r in hw), "psl-spaced 每一帧用的头部位姿 = 录制第 1 帧的头部位姿", "%d 帧，最大偏差 %.2e" % (len(hw), worst))
    env = read(d, "monado-env.txt")
    rep.check("PICO_SWAN_MR=1" in env and "PICO_SWAN_DISPLAY_MODE=bypass" in env, "Monado 打开了 MR 的 Alpha 载体（PICO_SWAN_MR=1），链路模式是 bypass", "")
    if sc == "desktop-mr":
        rep.check("PSL_XR_PATH_RESOLVED=window" in env, "上屏方式是 window", " ".join(l for l in env.splitlines() if "RESOLVED" in l or "FORCE" in l))
    elif sc == "desktop-mr-lease":
        rep.check("PSL_XR_PATH_RESOLVED=lease" in env, "上屏方式是 lease（DRM 租约）", " ".join(l for l in env.splitlines() if "RESOLVED" in l or "FORCE" in l))
        rep.check("Lease granted" in read(d, "journal.txt") or "ease granted" in read(d, "monado.log"), "合成器把头显连接器租给了 Monado", "")
    st = read(d, "mr-status.txt")
    m = re.search(r"^display blend=(\S+) offered=(\S+)", st, re.M)
    rep.check(bool(m) and m.group(1) == "alpha" and m.group(2).split(",")[0] == "alpha" and "opaque" in m.group(2).split(","),
              "运行时报告的环境混合模式里 Alpha 混合排第一，psl-spaced 没有指定就用了它", m.group(0) if m else "status 里没有 display 这一行")
    rep.check(all(r.get("blend") == "alpha" for r in recs) and len(recs) > 0, "psl-spaced 每一帧都是用 Alpha 混合模式提交的", "%d 帧" % len(recs))
    rep.check("room_space=stage" in st, "房间系用的是 OpenXR 的 STAGE 空间", "")

    def frame_ok(shot):
        img = shot["img"]; tw = sum(v.rect[2] for v in views)
        return rep.check((img.w, img.h) == (2 * tw, views[0].rect[3]), shot["tag"] + "截屏的尺寸 = 双倍宽的链路帧（左半是画面，右半是 Alpha 图）",
                         "%dx%d，左半每眼 %dx%d" % (img.w, img.h, views[0].rect[2], views[0].rect[3]))

    # —— 1. 默认布局：三个窗口加虚拟键盘的面板
    shot = load_shot(rep, d, "mr")
    if shot is None or not frame_ok(shot):
        return
    check_apps_present(rep, shot)
    kb = shot["wins"].get("keyboard")
    rep.check(kb is not None and kb.builtin and not kb.hidden and "keyboard" in shot["refs"], "[mr] 虚拟键盘的面板在显示", "")
    wr = in_room(shot["wins"], planes, head1)
    ok = check_projection_at(rep, shot, views, head1, wr, "左半：四个窗口的位置 = 按布局和录制第 1 帧的头部位姿算出的投影，窗口里是窗口的画面，窗口外圈是黑的")
    oka = check_alpha(rep, shot, views, head1, wr, "右半：窗口所在的位置 Alpha 是 255；窗口之外 Alpha 是 0，左半也是 0")
    if ok and oka:
        moved = dict(wr); w = moved["browser"]
        moved["browser"] = Window(w.id, w.anchor, (w.pos[0] + 0.10, w.pos[1], w.pos[2]), w.ori, w.width, w.px, w.pinned, w.output)
        check_alpha(rep, shot, views, head1, moved, "反向用例：布局里把浏览器右移 10 厘米（画面没动），Alpha 图的检查判失败", expect=False)
        fewer = {k: v for k, v in wr.items() if k != "files"}
        check_alpha(rep, shot, views, head1, fewer, "反向用例：布局里去掉文件管理器（画面里它还在），Alpha 图的检查判失败", expect=False)
        img = shot["img"]; W = img.w // 2
        rows = bytearray(img.px)
        for y in range(img.h):
            a = y * img.w * 3
            rows[a:a + img.w * 3] = rows[a + W * 3:a + img.w * 3] + rows[a:a + W * 3]
        sw = dict(shot, img=Image(w=img.w, h=img.h, data=rows))
        check_alpha(rep, sw, views, head1, wr, "反向用例：把截屏的两个半边对调，Alpha 图的检查判失败", expect=False)
        check_projection_at(rep, sw, views, head1, wr, "反向用例：把截屏的两个半边对调，左半的投影检查判失败", expect=False)
        del rows, sw
    initial = shot
    finish_shot(d, "mr", shot["img"])

    # —— 2. 移动和缩放之后
    shot = load_shot(rep, d, "mr-moved")
    if shot is not None and frame_ok(shot):
        a, b = initial["wins"], shot["wins"]
        exp_t = v_add(a["terminal"].pos, q_rot(a["terminal"].ori, (0.20, 0, 0))) if "terminal" in a else None
        rep.check("terminal" in b and exp_t is not None and all(abs(x - y) < 1e-5 for x, y in zip(b["terminal"].pos, exp_t)) and "files" in b and abs(b["files"].width - a["files"].width * 0.8) < 1e-5,
                  "[mr-moved] 终端沿自己的方向右移了 20 厘米，文件管理器缩到 0.8 倍", "；".join("%s %s" % (w, fmt_win(b[w])) for w in ("terminal", "files") if w in b))
        wr2 = in_room(b, planes, head1)
        ok = check_projection_at(rep, shot, views, head1, wr2, "左半：窗口在新布局的位置上")
        oka = check_alpha(rep, shot, views, head1, wr2, "右半：Alpha 图跟着窗口走（新位置上是 255，窗口之外是 0）")
        if ok and oka:
            old = dict(wr2)
            for w in ("terminal", "files"):
                old[w] = Window(w, a[w].anchor, a[w].pos, a[w].ori, a[w].width, b[w].px, a[w].pinned, b[w].output)
            check_alpha(rep, shot, views, head1, old, "反向用例：用移动之前的布局去对移动之后的截屏，Alpha 图的检查判失败（窗口原来的地方现在是透明的）", expect=False)
        finish_shot(d, "mr-moved", shot["img"])

    # —— 3. 反向：不透明模式（只在容器里跑）
    if os.path.exists(os.path.join(d, "mr-opaque.ppm")):
        shot = load_shot(rep, d, "mr-opaque")
        st = read(d, "mr-opaque-status.txt")
        rep.check("display blend=opaque " in st, "[mr-opaque] psl-spaced 按 PSL_SPACED_BLEND=opaque 改用了不透明模式", "")
        if shot is not None and frame_ok(shot):
            wr3 = in_room(shot["wins"], planes, head1)
            check_projection_at(rep, shot, views, head1, wr3, "不透明模式下左半的窗口位置不变")
            check_alpha(rep, shot, views, head1, wr3, "反向用例：psl-spaced 用不透明模式提交时，窗口之外的 Alpha 不是 0，Alpha 图的检查判失败", expect=False)
            res = alpha_evaluate(shot["img"], [w for w in wr3.values() if w.output != "-" and not getattr(w, "hidden", False)], views, head1)
            rep.check(res["in"][0] == res["in"][1] and res["out_alpha"][0] == 0 and res["out_rgb"][0] == res["out_rgb"][1],
                      "[mr-opaque] 这时整幅的 Alpha 都是 255（窗口之外的左半仍然是 0）：背景不透明", "窗口之外 %d 个点里 Alpha 为 0 的 %d 个" % (res["out_alpha"][1], res["out_alpha"][0]))
            finish_shot(d, "mr-opaque", shot["img"])
    elif sc == "container-mr":
        rep.check(False, "[mr-opaque] 有不透明模式的截屏", "")
    slog = read(d, "spaced-mr.log")
    rep.check("xrCreateSwapchain failed" not in slog and slog != "", "psl-spaced 没有报交换链创建失败", "")
    if sc.startswith("desktop-"):
        failed = read(d, "failed-user-units.txt").strip()
        rep.check(failed == "", "结束时没有失败的用户单元", failed[:200])

# ---------- 自测 ----------
def synth_ref(w, h, colors, text=True):
    """合成的窗口内容：四个色块 + 一些细条纹（模拟文字）。"""
    b = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            c = colors[(2 if y >= h // 2 else 0) + (1 if x >= w // 2 else 0)]
            if text and (y // 4) % 9 == 3 and (x // 3) % 2 == 0 and x < w // 3:
                c = (240, 240, 240)
            b[(y * w + x) * 3:(y * w + x) * 3 + 3] = bytes(c)
    return Image(w=w, h=h, data=b)

def synth_frame(wins, refs, views, head, mr=False):
    """正向渲染：对每个像素求视线和各窗口平面的交点（近的盖住远的），取参考图的颜色。
    mr=True：画成 MR 的双倍宽链路帧，右半是 Alpha 图（有窗口的像素 255，其余 0）。"""
    half = sum(v.rect[2] for v in views); H = views[0].rect[3]
    W = half * 2 if mr else half
    b = bytearray(W * H * 3)
    hp, hq = head
    for v in views:
        x0, y0, w, h = v.rect
        eye_pos = v_add(hp, q_rot(hq, v.pos)); eye_q = q_mul(hq, v.ori)
        planes = []
        for win in wins:
            wm, hm = win.size_m()
            n = q_rot(win.ori, (0, 0, 1)); ax = q_rot(win.ori, (1, 0, 0)); ay = q_rot(win.ori, (0, 1, 0))
            planes.append((win, wm, hm, n, ax, ay))
        for py in range(h):
            yt = v.tu - (py + 0.5) / h * (v.tu - v.td)
            for px in range(w):
                xt = v.tl + (px + 0.5) / w * (v.tr - v.tl)
                dr = q_rot(eye_q, (xt, yt, -1.0))
                best = None
                for win, wm, hm, n, ax, ay in planes:
                    den = dr[0]*n[0] + dr[1]*n[1] + dr[2]*n[2]
                    if den >= -1e-9:      # 只有正面可见
                        continue
                    rel = v_sub(win.pos, eye_pos)
                    s = (rel[0]*n[0] + rel[1]*n[1] + rel[2]*n[2]) / den
                    if s <= 0 or (best and s >= best[0]):
                        continue
                    hit = v_sub(v_add(eye_pos, (dr[0]*s, dr[1]*s, dr[2]*s)), win.pos)
                    u = (hit[0]*ax[0] + hit[1]*ax[1] + hit[2]*ax[2]) / wm + 0.5
                    vv = 0.5 - (hit[0]*ay[0] + hit[1]*ay[1] + hit[2]*ay[2]) / hm
                    if 0 <= u < 1 and 0 <= vv < 1:
                        best = (s, win.id, u, vv)
                if best:
                    im = refs[best[1]].img
                    c = im.at(min(im.w - 1, int(best[2] * im.w)), min(im.h - 1, int(best[3] * im.h)))
                    i = ((y0 + py) * W + x0 + px) * 3
                    b[i:i + 3] = bytes(c)
                    if mr:
                        b[i + half * 3:i + half * 3 + 3] = b"\xff\xff\xff"
    return Image(w=W, h=H, data=b)

def selftest():
    rep = Report()
    ew, eh = 444, 960
    views = default_views(ew, eh)
    def W(wid, pos, yaw_deg, width, px):
        return Window(wid, "room", pos, (0, math.sin(math.radians(yaw_deg) / 2), 0, math.cos(math.radians(yaw_deg) / 2)), width, px, False, "OUT-" + wid)
    wins = {"browser": W("browser", (0, 1.80, -1.6), 0, 0.9, (320, 200)),
            "terminal": W("terminal", (-0.42, 1.20, -1.5), 15.6, 0.7, (256, 192)),
            "files": W("files", (0.42, 1.20, -1.5), -15.6, 0.7, (256, 192))}
    refs = {"browser": Ref(synth_ref(320, 200, [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)])),
            "terminal": Ref(synth_ref(256, 192, [(36, 36, 36), (36, 36, 36), (40, 60, 40), (36, 36, 36)])),
            "files": Ref(synth_ref(256, 192, [(250, 250, 250), (200, 220, 250), (250, 250, 250), (230, 230, 230)]))}
    t_true = 104.72       # 偏航正经过 0，转得最快的时刻
    frame = synth_frame(list(wins.values()), refs, views, trajectory(t_true))
    shot = {"name": "selftest", "tag": "[自测] ", "img": frame, "wins": wins, "refs": refs,
            "meta": {"mono_before": "%.2f" % (t_true + 1.0), "mono_after": "%.2f" % (t_true + 1.2), "lag": "6"}}
    ok, t = check_projection(rep, shot, views, label="正确的画面：投影检查通过")
    rep.check(ok and t is not None and abs(t - t_true) < 0.08, "找到的时刻就是渲染用的时刻", "t*=%.3f，实际 %.3f" % (t or 0, t_true))
    # 偏航摆到头、快停下来的时候，前后零点几秒的画面差不多。找到的要在中间，不在最早的那一头
    t_end = 109.956
    t = fit(synth_frame(list(wins.values()), refs, views, trajectory(t_end)), refs, list(wins.values()), views, t_end - 3, t_end + 0.6)[0]
    rep.check(abs(t - t_end) < 0.08, "头摆到头的时候，找到的时刻也是渲染用的时刻", "t*=%.3f，实际 %.3f" % (t, t_end))
    def variant(label, **changes):
        w2 = dict(wins)
        for wid, ch in changes.items():
            w = w2[wid]
            w2[wid] = Window(w.id, ch.get("anchor", w.anchor), ch.get("pos", w.pos), ch.get("ori", w.ori), ch.get("width", w.width), w.px, False, w.output)
        check_projection(rep, shot, views, wins=w2, expect=False, label=label)
    variant("布局里把一个窗口右移 8 厘米：判失败", browser={"pos": (0.08, 1.80, -1.6)})
    variant("布局里把一个窗口上移 8 厘米：判失败", terminal={"pos": (-0.42, 1.28, -1.5)})
    variant("布局里把一个窗口推远 30 厘米：判失败", browser={"pos": (0, 1.80, -1.9)})
    variant("布局里把一个窗口放大到 1.2 倍：判失败", files={"width": 0.84})
    variant("布局里把一个窗口缩小到 0.8 倍：判失败", files={"width": 0.56})
    variant("布局里把一个窗口多转 15°：判失败", terminal={"ori": (0, math.sin(math.radians(30.6) / 2), 0, math.cos(math.radians(30.6) / 2))})
    variant("布局里把两个窗口的位置对调：判失败", terminal={"pos": wins["files"].pos, "ori": wins["files"].ori}, files={"pos": wins["terminal"].pos, "ori": wins["terminal"].ori})
    # 画面上少一个窗口
    frame2 = synth_frame([wins["browser"], wins["terminal"]], refs, views, trajectory(t_true))
    check_projection(rep, dict(shot, img=frame2), views, expect=False, label="画面上少了一个窗口：判失败")
    # 左右眼对调
    b = bytearray(frame.w * frame.h * 3)
    for y in range(frame.h):
        row = bytes(frame.px[y * frame.w * 3:(y + 1) * frame.w * 3])
        b[y * frame.w * 3:(y + 1) * frame.w * 3] = row[ew * 3:] + row[:ew * 3]
    check_projection(rep, dict(shot, img=Image(w=frame.w, h=frame.h, data=b)), views, expect=False, label="左右眼的画面对调：判失败")
    # 全黑
    check_projection(rep, dict(shot, img=Image(w=frame.w, h=frame.h, data=bytes(frame.w * frame.h * 3))), views, expect=False, label="全黑的画面：判失败")
    # 截屏的时间窗口不包含渲染时刻、且窗口里也没有等价的位姿：判失败
    shot3 = dict(shot, meta={"mono_before": "%.2f" % (t_true + 4.0), "mono_after": "%.2f" % (t_true + 4.2), "lag": "1.5"})   # 这段时间里偏航在 16° 到 23° 之间
    check_projection(rep, shot3, views, expect=False, label="头部位姿不在截屏前的时间窗口里：判失败")
    # MR：双倍宽的链路帧，右半是 Alpha 图。头部位姿已知（不搜索）
    head = trajectory(t_true)
    mrf = synth_frame(list(wins.values()), refs, views, head, mr=True)
    mshot = dict(shot, img=mrf, tag="[自测 MR] ")
    kw = dict(step=4, margin=3, mark=(0, 0), min_in=40, min_out=500)
    check_projection_at(rep, mshot, views, head, wins, "正确的 MR 画面：左半的投影检查通过")
    check_alpha(rep, mshot, views, head, wins, "正确的 MR 画面：Alpha 图的检查通过", **kw)
    def mr_variant(label, fn, layout=None):
        b2 = bytearray(mrf.px); hw = mrf.w // 2
        for y in range(mrf.h):
            for x in range(hw):
                i = (y * mrf.w + x) * 3; j = i + hw * 3
                b2[i:i + 3], b2[j:j + 3] = fn(bytes(b2[i:i + 3]), bytes(b2[j:j + 3]))
        check_alpha(rep, dict(mshot, img=Image(w=mrf.w, h=mrf.h, data=b2)), views, head, layout or wins, label, expect=False, **kw)
    mr_variant("Alpha 整幅都是 255（背景不透明）：判失败", lambda c, a: (c, b"\xff\xff\xff"))
    mr_variant("Alpha 反相：判失败", lambda c, a: (c, bytes(255 - v for v in a)))
    mr_variant("两个半边对调：判失败", lambda c, a: (a, c))
    mr_variant("窗口之外的左半不是 0（背景是灰的）：判失败", lambda c, a: (c if a[0] else b"\x28\x28\x28", a))
    mr_variant("Alpha 图整幅是 0（窗口也成了透明的）：判失败", lambda c, a: (c, b"\x00\x00\x00"))
    w = wins["browser"]
    check_alpha(rep, mshot, views, head, dict(wins, browser=Window(w.id, w.anchor, (0.08, 1.80, -1.6), w.ori, w.width, w.px, False, w.output)),
                "MR：布局里把一个窗口右移 8 厘米：Alpha 图的检查判失败", expect=False, **kw)
    check_alpha(rep, mshot, views, head, {k: v for k, v in wins.items() if k != "files"}, "MR：布局里少一个窗口：Alpha 图的检查判失败", expect=False, **kw)
    mrf2 = synth_frame([wins["browser"], wins["terminal"]], refs, views, head, mr=True)
    check_alpha(rep, dict(mshot, img=mrf2), views, head, wins, "MR：画面上少了一个窗口：Alpha 图的检查判失败", expect=False, **kw)
    # 布局解析
    txt = "window id=a anchor=room pinned=1 pos=0.100000,1.500000,-1.000000 ori=0.000000,0.000000,0.000000,1.000000 width=0.500000 pixels=640x480 output=HEADLESS-2 captured=600x400 captures=3 uploads=2\n"
    w = parse_layout_lines(txt).get("a")
    rep.check(w is not None and w.pinned and w.px == (600, 400) and w.want_px == (640, 480) and w.output == "HEADLESS-2", "psl-spacectl list 的一行解析正确", "")
    import shell_checks
    shell_checks.selftest(rep)
    return rep

if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest":
        rep = selftest(); sc = "selftest"
    elif len(sys.argv) == 3:
        sc, d = sys.argv[1], sys.argv[2]
        rep = Report()
        if sc.endswith("-shell"):
            import shell_checks
            run = shell_checks.scenario
        else:
            run = replay_scenario if "replay" in sc else mr_scenario if sc.endswith(("-mr", "-mr-lease")) else scenario
        run(rep, d, sc)
    else:
        print(__doc__); sys.exit(2)
    print("RESULT %s %s pass=%d fail=%d" % (sc, "PASS" if rep.failed == 0 and rep.passed > 0 else "FAIL", rep.passed, rep.failed))
    sys.exit(0 if rep.failed == 0 and rep.passed > 0 else 1)
