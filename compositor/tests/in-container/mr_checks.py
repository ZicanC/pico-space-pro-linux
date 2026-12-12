#!/usr/bin/env python3
"""MR 透视的 Alpha 载体（实验格式）：对一张双倍宽的截屏做判定。由 checks.py 调用。

载体是本项目自己的约定（stages/stageB/docs/b18-mr-plan.md）：链路帧加宽一倍，左半是乘过 Alpha 的 RGB，右半是 Alpha 图
（Alpha 写在 R、G、B 三个通道）。Bypass 7104x3840，DPU 8320x2176；DPU 下右半按同一组 DFS 分区压缩。元数据行和帧号标记带
只画在左半，右半在它们所占的位置是 255（那里的左半是载体，不是画面，不能和相机画面混合）。

这里的检查是自洽性检查：截屏和 psl-xr-bars --pattern mr 的图案定义（本文件里另写了一遍）逐区域、逐像素比较。
混合的结果（相机画面 + 图形）由模型一侧验证，不在这里。
"""
import math, os, sys

sys.dont_write_bytecode = True
import dfs_checks as D

TOL = 8
CLEAR, WHITE, BLACK = (0, 0, 0, 0), (255, 255, 255, 255), (0, 0, 0, 255)
WINDOW = [(0, 255, 255, 255), (255, 255, 0, 255)]
HALF_WHITE, HALF_GREEN = (255, 255, 255, 128), (0, 255, 0, 128)

def mr_px(w, h, eye, x, y):
    """psl-xr-bars --pattern mr 的一个像素 → ((R, G, B, Alpha), 区域名)。应用自己的图像坐标，Alpha 不预乘。
    几何定义见 psl-xr-bars.c 开头。"""
    X = lambda n: (w * n // 16) // 64 * 64
    Y = lambda n: (h * n // 16) // 64 * 64
    for corner in range(4):
        y0 = h - 128 if corner & 2 else 64
        if y0 <= y < y0 + 64:
            for k in range(corner + 1):
                x0 = w - 128 - 128 * k if corner & 1 else 64 + 128 * k
                if x0 <= x < x0 + 64:
                    return WHITE, "角标"
    wx0, wx1, wy0, wy1 = X(2), X(10), Y(3), Y(9)
    if wx0 <= x < wx1 and wy0 <= y < wy1:
        if y < wy0 + 64:
            return WHITE, "窗口标题栏"
        if wy0 + 128 <= y < wy0 + 256:
            for k in range(eye + 1):
                if wx0 + 128 + 256 * k <= x < wx0 + 256 + 256 * k:
                    return BLACK, "窗口里的黑块"
        return WINDOW[eye], "窗口"
    hx0, hx1, hy0, hy1 = X(6), X(14), Y(11), Y(14)
    if hx0 <= x < hx1 and hy0 <= y < hy1:
        return (HALF_WHITE, "半透明白") if x < (hx0 + hx1) // 2 else (HALF_GREEN, "半透明绿")
    return CLEAR, "透明背景"

# 每个区域在屏上应该是什么（手算的值，不经过下面的模型）：RGB 半边 = 颜色 × Alpha，Alpha 半边 = Alpha
HAND = {
    "透明背景": ((0, 0, 0), 0),
    "窗口标题栏": ((255, 255, 255), 255),
    "窗口里的黑块": ((0, 0, 0), 255),
    "角标": ((255, 255, 255), 255),
    "半透明白": ((128, 128, 128), 128),       # 255 × 128/255
    "半透明绿": ((0, 128, 0), 128),
}
HAND_WINDOW = [((0, 255, 255), 255), ((255, 255, 0), 255)]

def dec(e):
    return e / 12.92 if e <= 0.04045 else ((e + 0.055) / 1.055) ** 2.4

class Model:
    """期望的双倍宽链路帧。link = "bypass"（每眼 1776x3840，不压缩）| "dpu"（每眼 2080x2176，DFS，分区居中）。
    几个参数是故意弄错时用的（自测里的反例）。"""
    def __init__(self, link, rot=None, swap_eyes=False, invert_alpha=False, straight=False, dfs_alpha=True):
        self.link = link
        self.rot = rot if rot is not None else ("none" if link == "bypass" else "right")
        self.swap_eyes, self.invert_alpha, self.straight, self.dfs_alpha = swap_eyes, invert_alpha, straight, dfs_alpha
        if link == "bypass":
            self.ew, self.eh = 1776, 3840
            self.pw, self.ph = 1776, 3840
            self.geo = None
        else:
            self.ew, self.eh = D.EYE_W, D.EYE_H
            self.pw, self.ph = D.PANEL_W, D.PANEL_H
            self.geo = D.Model(self.rot)                 # 只用它的分区边界
        self.lw = 2 * self.ew                            # 链路帧（左半）的宽
        self.aw, self.ah = (self.pw, self.ph) if self.rot in ("none", "180") else (self.ph, self.pw)
        self._cache = {}
    def panel(self, eye, px, py):
        w, h = self.aw, self.ah
        x, y = {"none": (px, py), "right": (py, h - 1 - px), "left": (w - 1 - py, px), "180": (w - 1 - px, h - 1 - py)}[self.rot]
        return mr_px(w, h, 1 - eye if self.swap_eyes else eye, x, y)
    def block(self, X, Y, dfs=True):
        if self.geo is None:
            return X, 1, Y, 1
        if not dfs:      # 反例：Alpha 半边没有按分区压缩，整幅等比缩小
            return min(self.pw - 1, X * self.pw // self.ew), 1, min(self.ph - 1, Y * self.ph // self.eh), 1
        x0, kx = D.Model.span(self.geo.hc, self.geo.he, X); y0, ky = D.Model.span(self.geo.vc, self.geo.ve, Y)
        return x0, kx, y0, ky
    def pixel(self, eye, px, py):
        """一个面板像素 → (编码值 × Alpha 的三个分量 0..1, Alpha 0..1, 区域名)。"""
        (r, g, b, a), name = self.panel(eye, px, py)
        f = 1.0 if self.straight else a / 255.0
        return (r / 255.0 * f, g / 255.0 * f, b / 255.0 * f), a / 255.0, name
    def hand(self, name, eye):
        """区域名 → 手算的 (RGB, Alpha)；没有手算值的返回 None。"""
        return HAND_WINDOW[eye] if name == "窗口" else HAND.get(name)
    def at(self, eye, X, Y):
        """眼内链路像素 (X, Y) → (RGB 半边的期望值, Alpha 半边的期望值, 区域名或 None)。"""
        key = (eye, X, Y)
        if key in self._cache: return self._cache[key]
        def avg(dfs):
            x0, kx, y0, ky = self.block(X, Y, dfs)
            acc = [0.0, 0.0, 0.0]; aa = 0.0; names = set()
            for j in range(ky):
                for i in range(kx):
                    e, a, name = self.pixel(eye, x0 + i, y0 + j)
                    names.add(name)
                    acc[0] += dec(e[0]); acc[1] += dec(e[1]); acc[2] += dec(e[2])
                    aa += a
            n = kx * ky
            return tuple(int(round(255 * D.srgb(v / n))) for v in acc), aa / n, names
        rgb, a, names = avg(True)
        if not self.dfs_alpha:
            _, a, _ = avg(False)
        if self.invert_alpha: a = 1.0 - a
        out = (rgb, int(round(255 * a)), names.pop() if len(names) == 1 else None)
        self._cache[key] = out
        return out
    def meta_words(self):
        return self.geo.meta_words([0] * 12)

# —— 多图层（psl-xr-bars --pattern mrquads）：mr 图案的投影图层上面依次叠两个四边形图层。几何定义见 psl-xr-bars.c 开头。
# 视锥、外倾角、瞳距是 pico_swan 驱动的显示参数（compositor/docs/05）。
TAN_H, TAN_V = 0.055435751 / 0.0508, 0.047369664 / 0.0508
IPD, CANT = 0.063, math.radians(5.0)
QUADS = [((-0.25, 0.20, -1.0), (0.6, 0.5)), ((0.10, 0.0, -0.8), (0.6, 0.6))]      # (中心, 尺寸)，米，头显系

def quad_px(index, u, v):
    """四边形图层 index 的纹理在 (u, v)（0..1，v 向下）处 → ((R, G, B, Alpha), 名字)。"""
    x, y = u * 256, v * 256
    if index == 0:
        return ((255, 255, 255, 255), "白") if x < 128 and y < 128 else ((255, 0, 255, 255), "品红")
    if y < 64: return (0, 0, 0, 0), "透明条"
    return ((255, 255, 255, 128), "半白") if x < 128 else ((0, 0, 255, 255), "蓝")

# 手算的值（图层在线性光里按顺序合成，最后 RGB = 合成色的编码值 × 合成的 Alpha）。键 = (投影图层的区域, 四边形 0, 四边形 1)，None = 任意 / 没有
HAND_QUADS = [
    (("透明背景", "", ""), ((0, 0, 0), 0)),
    ((None, "品红", ""), ((255, 0, 255), 255)),                 # 不透明的四边形盖住下面的一切
    ((None, "白", ""), ((255, 255, 255), 255)),
    ((None, None, "蓝"), ((0, 0, 255), 255)),
    (("透明背景", "", "半白"), ((128, 128, 128), 128)),         # 半透明白单独在透明背景上
    ((None, "品红", "半白"), ((255, 188, 255), 255)),           # 0.502 白 + 0.498 品红（线性光）→ G = sRGB(0.502) = 188
    ((None, "白", "半白"), ((255, 255, 255), 255)),
    ((None, "品红", "透明条"), ((255, 0, 255), 255)),           # 上层全透明的地方露出下层
    ((None, "白", "透明条"), ((255, 255, 255), 255)),
    (("透明背景", "", "透明条"), ((0, 0, 0), 0)),
    (("半透明白", "", "半白"), ((192, 192, 192), 192)),         # Alpha = 0.502 + 0.498 × 0.502 = 0.752
    (("窗口L", "", "半白"), ((188, 255, 255), 255)),            # 0.502 白盖在左眼的青色窗口上
    (("窗口R", "", "半白"), ((255, 255, 188), 255)),
]

class QuadModel(Model):
    """mrquads 的期望帧。reverse = 两个四边形的顺序颠倒；quad_opaque = 四边形的 Alpha 被当成 1；
    flat = 合成后 Alpha 全是 1（都是自测里的反例）。
    proj_yaw = 投影图层被重投影了：它的位姿绕 +Y 转了这么多度（头的运动漏进了头锁定图层的位姿时就是这样；
    四边形图层不受影响）。重投影后落在投影图层的图像之外、或离图像的边不到 MARGIN 的像素不比。"""
    MARGIN = 4      # 面板像素：离任何边界这么近的像素不比（四边形的边不在像素上，纹理是双线性放大的）
    def __init__(self, link, reverse=False, quad_opaque=False, flat=False, proj_yaw=0.0, **kw):
        Model.__init__(self, link, **kw)
        self.reverse, self.quad_opaque, self.flat, self.proj_yaw = reverse, quad_opaque, flat, proj_yaw
    def stack(self, eye, px, py):
        """面板像素（可以是小数）→ (投影图层的 (颜色, 名字), [每个四边形的 (颜色, 名字) 或 None])。"""
        w, h = self.aw, self.ah
        x, y = {"none": (px, py), "right": (py, h - 1 - px), "left": (w - 1 - py, px), "180": (w - 1 - px, h - 1 - py)}[self.rot]
        e = 1 - eye if self.swap_eyes else eye
        tx = -TAN_H + 2 * TAN_H * (x + 0.5) / w; ty = TAN_V - 2 * TAN_V * (y + 0.5) / h
        if self.proj_yaw:
            # 屏上这个方向落在转过的投影图层的哪个像素上
            t2 = math.tan(math.atan(tx) + math.radians(self.proj_yaw)); u2 = ty * math.sqrt((1 + t2 * t2) / (1 + tx * tx))
            sx = (t2 + TAN_H) / (2 * TAN_H) * w - 0.5; sy = (TAN_V - u2) / (2 * TAN_V) * h - 0.5
            m = self.MARGIN + 1
            base = mr_px(w, h, e, int(sx), int(sy)) if (m <= sx < w - m and m <= sy < h - m) else (CLEAR, "图像之外")
        else:
            base = mr_px(w, h, e, int(x), int(y))
        th = CANT if e == 0 else -CANT
        dx, dy, dz = tx * math.cos(th) - math.sin(th), ty, -tx * math.sin(th) - math.cos(th)     # 绕 +Y 转 th 后的 (tx, ty, -1)
        ox = -IPD / 2 if e == 0 else IPD / 2
        hits = []
        for qi, ((cx, cy, cz), (sw, sh)) in enumerate(QUADS):
            t = cz / dz
            u = (ox + dx * t - cx) / sw + 0.5; v = 0.5 - (dy * t - cy) / sh
            hits.append(quad_px(qi, u, v) if 0 <= u < 1 and 0 <= v < 1 else None)
        return base, hits
    def key(self, eye, px, py):
        base, hits = self.stack(eye, px, py)
        bname = base[1] if base[1] != "窗口" else "窗口" + "LR"[1 - eye if self.swap_eyes else eye]
        return (bname,) + tuple(h[1] if h else "" for h in hits)
    def pixel(self, eye, px, py):
        m = self.MARGIN
        k = self.key(eye, px, py)
        if k[0] == "图像之外" or any(self.key(eye, px + ox, py + oy) != k for ox in (-m, m) for oy in (-m, m)):
            k = None                                           # 边界附近：不比
        base, hits = self.stack(eye, px, py)
        layers = [base[0]] + [h[0] for h in (hits[::-1] if self.reverse else hits) if h]
        P = [0.0, 0.0, 0.0]; A = 0.0
        for li, (r, g, b, a) in enumerate(layers):
            a = 1.0 if (self.quad_opaque and li > 0) else a / 255.0
            P = [dec(c / 255.0) * a + p * (1 - a) for c, p in zip((r, g, b), P)]
            A = a + A * (1 - a)
        e = tuple(D.srgb(min(1.0, p / A)) * A for p in P) if A > 0 else (0.0, 0.0, 0.0)
        if self.flat:
            e = tuple(D.srgb(min(1.0, p)) for p in P); A = 1.0
        return e, A, k
    def block(self, X, Y, dfs=True):
        return Model.block(self, X, Y, dfs)
    def at(self, eye, X, Y):
        key = (eye, X, Y)
        if key in self._cache: return self._cache[key]
        rgb, a, name = Model.at(self, eye, X, Y)
        if name is not None and self.geo is not None:
            # 压缩区：整个面板像素块再往外 MARGIN 都要在同一个区域里
            x0, kx, y0, ky = self.block(X, Y)
            if any(self.key(eye, x0 + ox, y0 + oy) != name for ox in (-self.MARGIN, kx - 1 + self.MARGIN) for oy in (-self.MARGIN, ky - 1 + self.MARGIN)):
                name = None
        self._cache[key] = (rgb, a, name)
        return self._cache[key]
    def hand(self, name, eye):
        for pat, val in HAND_QUADS:
            if all(p is None or p == n for p, n in zip(pat, name)):
                return val
        return None
    def name_str(self, name):
        return "投影:%s 四边形0:%s 四边形1:%s" % (name[0], name[1] or "—", name[2] or "—")
    REQUIRED = [("透明背景", "", ""), (None, "品红", ""), ("透明背景", "", "半白"), (None, "品红", "半白"), (None, None, "蓝"), (None, "品红", "透明条")]

class ModelImage:
    """自测用：按一个（可能故意弄错的）模型即时算出像素的“截屏”。"""
    def __init__(self, model, swap_halves=False, meta_in_alpha=False, meta_row="top", meta_alpha=255):
        self.m = model; self.w, self.h = 2 * model.lw, model.eh
        self.swap_halves, self.meta_in_alpha, self.meta_alpha = swap_halves, meta_in_alpha, meta_alpha
        self.meta_y = None if model.geo is None else (0 if meta_row == "top" else model.eh - 1)
        self.meta_px = D.ap().encode_pixels(model.meta_words()) if model.geo is not None else b""
    def at(self, x, y):
        half, lx = divmod(x, self.m.lw)
        if self.swap_halves: half = 1 - half
        eye, X = divmod(lx, self.m.ew)
        if y == self.meta_y:
            if X < D.ap().PIXELS:
                if half == 0 or self.meta_in_alpha: return tuple(self.meta_px[4 * X:4 * X + 3])
                return (self.meta_alpha,) * 3
        rgb, a, _ = self.m.at(eye, X, y)
        return rgb if half == 0 else (a, a, a)

class LeftHalf:
    """截屏的左半（RGB 半边）当成一张普通的链路帧，给 dfs_checks 的元数据检查用。"""
    def __init__(self, img, lw): self.img, self.w, self.h = img, lw, img.h
    def at(self, x, y): return self.img.at(x, y)

def near(c, want):
    return all(abs(c[k] - want[k]) <= TOL for k in range(3))

def lines(model):
    """要逐像素比较的行和列（眼内坐标）：均匀取一批，加上图案里每条区域边界的两侧；DPU 再加每条分区边界的两侧。"""
    ew, eh = model.ew, model.eh
    rows = set(range(11, eh, 389)); cols = set(range(7, ew, 211))
    for eye in (0, 1):
        for fx in (0.2, 0.3, 0.45, 0.6, 0.8):          # 沿几条竖线找 Alpha 或颜色变化的位置
            X = int(ew * fx); prev = None
            for Y in range(eh):
                v = model.at(eye, X, Y)[:2]
                if prev is not None and v != prev: rows |= {Y - 1, Y}
                prev = v
        for fy in (0.1, 0.25, 0.4, 0.55, 0.75, 0.9):
            Y = int(eh * fy); prev = None
            for X in range(ew):
                v = model.at(eye, X, Y)[:2]
                if prev is not None and v != prev: cols |= {X - 1, X}
                prev = v
    if model.geo is not None:
        r2, c2 = D.sample_lines(model.geo); rows |= set(r2); cols |= set(c2)
    cols |= {0, ew - 1}
    return sorted(r for r in rows if 0 <= r < eh), sorted(c for c in cols if 0 <= c < ew)

class Collect:
    """不打印的报告：只记通过、失败的条数和失败的那几条（逐帧检查用）。"""
    def __init__(self): self.passed = 0; self.failed = 0; self.fails = []
    def check(self, ok, what, detail=""):
        if ok: self.passed += 1
        else: self.failed += 1; self.fails.append("%s%s" % (what, ("  [" + detail + "]") if detail else ""))
        return ok

def sequence_verdict(rep, label, results, min_distinct=6):
    """连续多帧逐帧检查的结论。results = [(帧号或 None, 这一帧失败的条数, 第一条失败的说明)]，按截屏的先后。
    同一个帧号截到两次只算一帧。每一帧都必须符合；不符合时写明是哪几帧、是不是隔帧出现。"""
    seen = {}
    for no, failed, first in results:
        if no is None:
            seen[("?", len(seen))] = (failed, first)
        elif no not in seen or failed > seen[no][0]:
            seen[no] = (failed, first)
    nums = sorted(k for k in seen if not isinstance(k, tuple))
    ok = rep.check(len(nums) >= min_distinct and len(nums) == len(seen), "%s 连续截到了 ≥%d 个不同的帧（帧号从标记带里读）" % (label, min_distinct),
                   "截了 %d 张，帧号 %s%s" % (len(results), " ".join(map(str, nums)), "" if len(nums) == len(seen) else "，另有读不出帧号的"))
    for no in nums:
        failed, first = seen[no]
        ok &= rep.check(failed == 0, "%s 第 %d 帧符合图案定义" % (label, no), "" if failed == 0 else "%d 条不符；第一条：%s" % (failed, first))
    bad = [no for no in nums if seen[no][0]]
    good = [no for no in nums if not seen[no][0]]
    alt = len(bad) >= 2 and len(good) >= 2 and all((a % 2) == (bad[0] % 2) for a in bad) and all((a % 2) != (bad[0] % 2) for a in good)
    ok &= rep.check(not bad, "%s 逐帧检查：%d 帧全部符合" % (label, len(nums)),
                    "" if not bad else "不符的帧 %s，符合的帧 %s%s" % (" ".join(map(str, bad)), " ".join(map(str, good)) or "无", "（隔帧交替）" if alt else ""))
    return ok

def check_frame(rep, img, label, link, meta_row="top", band="tl", logged_hex=None, pattern="mr", proj_yaw=0.0):
    """一张双倍宽链路帧的全部像素检查。band = 帧号标记带在左半的哪个角（None = 没开）。
    pattern = "mr"（一个投影图层）| "mrquads"（投影图层 + 两个四边形图层）。"""
    if pattern == "mrquads":
        return check_quads(rep, img, label, link, meta_row, band, logged_hex, proj_yaw)
    model = Model(link)
    lw, ew, eh = model.lw, model.ew, model.eh
    ok = rep.check((img.w, img.h) == (2 * lw, eh), "%s 帧的尺寸 = %dx%d（左半 %d 列是 RGB，右半是 Alpha 图）" % (label, 2 * lw, eh, lw), "实际 %dx%d" % (img.w, img.h))
    if not ok:
        return False
    meta_y = None if model.geo is None else (0 if meta_row == "top" else eh - 1)
    def in_band(x, y):       # 标记带在左半的位置；右半同一位置是 255，也不是画面
        return band is not None and x < 512 and ((band == "tl" and y < 8) or (band == "bl" and y >= eh - 8))
    # 1. 逐区域：每个区域里的采样点，RGB 半边和 Alpha 半边都等于手算的值
    stats = {}
    for eye in (0, 1):
        for Y in range(5, eh, 16):
            if Y == meta_y: continue
            for X in range(5, ew, 16):
                _, _, name = model.at(eye, X, Y)
                if name is None: continue                 # 压缩后跨了两个区域的像素，留给逐像素比较
                x = eye * ew + X
                want_rgb, want_a = HAND_WINDOW[eye] if name == "窗口" else HAND[name]
                key = (name if name != "窗口" else "窗口（%s眼）" % "左右"[eye], want_rgb, want_a)
                st = stats.setdefault(key, [0, 0, 0, None])
                st[0] += 1
                if not in_band(x, Y):
                    c = img.at(x, Y)
                    if not near(c, want_rgb): st[1] += 1; st[3] = st[3] or ("RGB (%d,%d) = %s" % (x, Y, c))
                if not in_band(x, Y):
                    c = img.at(lw + x, Y)
                    if not near(c, (want_a,) * 3): st[2] += 1; st[3] = st[3] or ("Alpha (%d,%d) = %s" % (lw + x, Y, c))
    want_regions = {"透明背景", "窗口标题栏", "窗口里的黑块", "角标", "半透明白", "半透明绿", "窗口（左眼）", "窗口（右眼）"}
    ok &= rep.check(set(k[0] for k in stats) == want_regions, "%s 图案的 8 种区域在帧里都采到了" % label, "、".join(sorted(k[0] for k in stats)))
    for (name, want_rgb, want_a), st in sorted(stats.items()):
        ok &= rep.check(st[1] == 0 and st[2] == 0, "%s %s：RGB 半边 = %s，Alpha 半边 = %d" % (label, name, want_rgb, want_a),
                        "%d 个采样点，RGB 不符 %d，Alpha 不符 %d%s" % (st[0], st[1], st[2], ("；第一个：" + st[3]) if st[3] else ""))
    # 2. 逐像素：行和列，区域边界、两眼的最外侧、（DPU）分区边界都在里面
    rows, cols = lines(model)
    pts = [(e, X, Y) for e in (0, 1) for Y in rows for X in range(ew)] + [(e, X, Y) for e in (0, 1) for X in cols for Y in range(eh)]
    bad_rgb = bad_a = n_rgb = n_a = 0; first = None
    for e, X, Y in pts:
        if Y == meta_y: continue
        x = e * ew + X
        rgb, a, _ = model.at(e, X, Y)
        if not in_band(x, Y):
            n_rgb += 1; c = img.at(x, Y)
            if not near(c, rgb): bad_rgb += 1; first = first or "RGB %s眼 (%d,%d) 实际 %s 期望 %s" % ("左右"[e], X, Y, c, rgb)
        if not in_band(x, Y):
            n_a += 1; c = img.at(lw + x, Y)
            if not near(c, (a, a, a)): bad_a += 1; first = first or "Alpha %s眼 (%d,%d) 实际 %s 期望 %d" % ("左右"[e], X, Y, c, a)
    ok &= rep.check(bad_rgb == 0 and bad_a == 0, "%s 逐像素符合图案定义：%d 行 + %d 列（两眼、两个半边），区域边界%s都在里面（容差 %d）"
                    % (label, len(rows), len(cols), "和 DFS 分区边界" if model.geo is not None else "", TOL),
                    "RGB 半边 %d 个像素里 %d 个不符，Alpha 半边 %d 个里 %d 个不符%s" % (n_rgb, bad_rgb, n_a, bad_a, ("；第一个：" + first) if first else ""))
    # 3. 标记带只画在左半；右半在它占的 512x8 上全是 255，紧挨着的外面一圈是画面的 Alpha
    if band is not None:
        y0 = 0 if band == "tl" else eh - 8
        miss = sum(1 for Y in range(y0, y0 + 8) for X in range(512) if not near(img.at(lw + X, Y), (255,) * 3))
        ring = [(X, Y) for Y in ((y0 + 8,) if band == "tl" else (y0 - 1,)) for X in range(0, 520)] + [(512 + i, Y) for i in range(4) for Y in range(y0, y0 + 8)]
        out = sum(1 for X, Y in ring if Y != meta_y and not (Y == meta_y) and not near(img.at(lw + X, Y), (model.at(0, X, Y)[1],) * 3))
        ok &= rep.check(miss == 0 and out == 0, "%s 帧号标记带只在左半：右半在它占的 512x8 上全是 255，外面一圈是画面的 Alpha" % label,
                        "512x8 里 %d 个不是 255，外圈 %d 个不符" % (miss, out))
    # 4. DPU：元数据行在左半、解得出；右半在元数据占的列上是 255，那一行其余的列是画面的 Alpha
    if model.geo is not None:
        ok &= D.check_meta(rep, LeftHalf(img, lw), label, model.geo, meta_row, logged_hex)
        npx = D.ap().PIXELS; miss = out = 0
        for e in (0, 1):
            for X in range(ew):
                x = e * ew + X
                if in_band(x, meta_y): continue
                c = img.at(lw + x, meta_y)
                if X < npx: miss += not near(c, (255,) * 3)
                else: out += not near(c, (model.at(e, X, meta_y)[1],) * 3)
        ok &= rep.check(miss == 0 and out == 0, "%s 右半（Alpha 图）在元数据占的位置（每眼前 %d 列）是 255，那一行其余的列是画面的 Alpha" % (label, npx),
                        "该是 255 的 %d 个不符，其余 %d 个不符" % (miss, out))
    return ok

def check_quads(rep, img, label, link, meta_row="top", band="tl", logged_hex=None, proj_yaw=0.0):
    """多图层的帧：逐区域（每种图层叠法）比手算的值和模型，离边界 MARGIN 以内的像素不比。
    proj_yaw：期望的帧是"投影图层被转了这么多度"的（反向用例用）。"""
    model = QuadModel(link, proj_yaw=proj_yaw)
    lw, ew, eh = model.lw, model.ew, model.eh
    ok = rep.check((img.w, img.h) == (2 * lw, eh), "%s 帧的尺寸 = %dx%d（左半 %d 列是 RGB，右半是 Alpha 图）" % (label, 2 * lw, eh, lw), "实际 %dx%d" % (img.w, img.h))
    if not ok:
        return False
    meta_y = None if model.geo is None else (0 if meta_row == "top" else eh - 1)
    def in_band(x, y):
        return band is not None and x < 512 and ((band == "tl" and y < 8) or (band == "bl" and y >= eh - 8))
    stats = {}; skipped = 0; total = 0
    step = 8 if model.geo is None else 6
    # 采样点不在规则的格子上：每一行的起点、每一列的行号都错开，所以横竖两个方向上所有的余数都采得到。
    # 规则格子（间隔 8）遇上都落在 64 的倍数上的图案边界，会看不出几个像素的平移（M3 端到端用例里出过）
    for eye in (0, 1):
        for Yi in range(eh // step):
            for Xi in range(ew // step):
                X = Xi * step + (Yi * 5) % step; Y = Yi * step + (Xi * 7) % step
                if Y == meta_y: continue
                x = eye * ew + X
                if in_band(x, Y): continue
                total += 1
                rgb, a, name = model.at(eye, X, Y)
                if name is None: skipped += 1; continue
                hand = model.hand(name, eye)
                st = stats.setdefault((eye, name), [0, 0, 0, None, hand, False])
                st[0] += 1
                if hand is not None and (not near(rgb, hand[0]) or abs(a - hand[1]) > 2): st[5] = True      # 模型和手算对不上（检查器自己的错）
                want_rgb, want_a = hand if hand is not None else (rgb, a)
                c = img.at(x, Y)
                if not near(c, want_rgb): st[1] += 1; st[3] = st[3] or ("RGB (%d,%d) = %s" % (x, Y, c))
                c = img.at(lw + x, Y)
                if not near(c, (want_a,) * 3): st[2] += 1; st[3] = st[3] or ("Alpha (%d,%d) = %s" % (lw + x, Y, c))
    for eye in (0, 1):
        seen = [n for (e, n) in stats if e == eye]
        missing = [model.name_str(tuple(p if p is not None else "任意" for p in pat)) for pat in QuadModel.REQUIRED
                   if not any(all(p is None or p == q for p, q in zip(pat, n)) for n in seen)]
        ok &= rep.check(not missing, "%s %s眼里采到了要求的 6 种图层叠法（只有透明背景、不透明四边形、半透明盖在透明背景上、半透明盖在不透明四边形上、上层不透明、上层全透明处露出下层）" % (label, "左右"[eye]),
                        "采到 %d 种；缺 %s" % (len(seen), "；".join(missing) or "无"))
    for (eye, name), st in sorted(stats.items()):
        if st[0] < 20: continue                                  # 太小的碎块不单列
        want = st[4]
        ok &= rep.check(st[1] == 0 and st[2] == 0 and not st[5], "%s %s眼 %s：%s" % (label, "左右"[eye], model.name_str(name),
                        ("RGB 半边 = %s，Alpha 半边 = %d（手算）" % want) if want else "两个半边都符合按顺序合成的结果"),
                        "%d 个采样点，RGB 不符 %d，Alpha 不符 %d%s%s" % (st[0], st[1], st[2], ("；第一个：" + st[3]) if st[3] else "", "；模型和手算的值对不上" if st[5] else ""))
    small = sum(st[1] + st[2] for (e, n), st in stats.items() if st[0] < 20)
    ok &= rep.check(small == 0 and skipped < total // 4, "%s 其余的小块也都符合；离区域边界 %d 个面板像素以内的采样点不比" % (label, QuadModel.MARGIN),
                    "共 %d 个采样点，边界附近跳过 %d 个，小块里不符 %d 个" % (total, skipped, small))
    if band is not None:
        y0 = 0 if band == "tl" else eh - 8
        miss = sum(1 for Y in range(y0, y0 + 8) for X in range(512) if not near(img.at(lw + X, Y), (255,) * 3))
        ok &= rep.check(miss == 0, "%s 右半在帧号标记带占的 512x8 上全是 255" % label, "%d 个不是 255" % miss)
    if model.geo is not None:
        ok &= D.check_meta(rep, LeftHalf(img, lw), label, model.geo, meta_row, logged_hex)
        npx = D.ap().PIXELS
        miss = sum(1 for e in (0, 1) for X in range(npx) if not in_band(e * ew + X, meta_y) and not near(img.at(lw + e * ew + X, meta_y), (255,) * 3))
        ok &= rep.check(miss == 0, "%s 右半（Alpha 图）在元数据占的位置（每眼前 %d 列）是 255" % (label, npx), "%d 个不符" % miss)
    return ok

def selftest(rep, Quiet):
    """检查必须能判错。"""
    if not rep.check(os.path.exists(D.AP_TOOL), "自测（MR）：AP 侧样本生成器在（只读挂载）", D.AP_TOOL):
        return
    def run(img, link, **kw):
        q = Quiet(); check_frame(q, img, "T", link, **kw); return q.failed == 0
    for link, name in (("bypass", "Bypass"), ("dpu", "DPU")):
        kw = dict(band=None)
        rep.check(run(ModelImage(Model(link)), link, **kw), "自测（MR，%s）：正确的帧 → 通过" % name)
        rep.check(not run(ModelImage(Model(link, invert_alpha=True)), link, **kw), "自测（MR，%s）：Alpha 反相 → 失败" % name)
        rep.check(not run(ModelImage(Model(link, straight=True)), link, **kw), "自测（MR，%s）：RGB 没有乘 Alpha → 失败" % name)
        rep.check(not run(ModelImage(Model(link), swap_halves=True), link, **kw), "自测（MR，%s）：RGB 和 Alpha 两个半边对调 → 失败" % name)
        rep.check(not run(ModelImage(Model(link, swap_eyes=True)), link, **kw), "自测（MR，%s）：左右眼对调 → 失败" % name)
    rep.check(not run(ModelImage(Model("dpu", dfs_alpha=False)), "dpu", band=None), "自测（MR，DPU）：Alpha 半边没有按分区压缩 → 失败")
    rep.check(not run(ModelImage(Model("dpu"), meta_in_alpha=True), "dpu", band=None), "自测（MR，DPU）：元数据行也画进了右半 → 失败")
    rep.check(not run(ModelImage(Model("dpu"), meta_alpha=0), "dpu", band=None), "自测（MR，DPU）：右半在元数据的位置写了 0（旧约定）→ 失败")
    rep.check(not run(ModelImage(Model("dpu"), meta_row="bottom"), "dpu", band=None), "自测（MR，DPU）：元数据行放错了行 → 失败")
    rep.check(not run(ModelImage(Model("dpu", rot="left")), "dpu", band=None), "自测（MR，DPU）：眼图转反了方向 → 失败")
    # 多图层
    kw = dict(band=None, pattern="mrquads")
    rep.check(run(ModelImage(QuadModel("bypass")), "bypass", **kw), "自测（MR 多图层，Bypass）：正确的帧 → 通过")
    rep.check(run(ModelImage(QuadModel("dpu")), "dpu", **kw), "自测（MR 多图层，DPU）：正确的帧 → 通过")
    rep.check(not run(ModelImage(QuadModel("bypass", reverse=True)), "bypass", **kw), "自测（MR 多图层）：两个四边形图层的顺序颠倒 → 失败")
    rep.check(not run(ModelImage(QuadModel("bypass", quad_opaque=True)), "bypass", **kw), "自测（MR 多图层）：四边形图层的 Alpha 被当成 1 → 失败")
    rep.check(not run(ModelImage(QuadModel("bypass", flat=True)), "bypass", **kw), "自测（MR 多图层）：合成后 Alpha 全是 1（改动之前的行为）→ 失败")
    rep.check(not run(ModelImage(Model("bypass")), "bypass", **kw), "自测（MR 多图层）：只有投影图层，四边形没画出来 → 失败")
    rep.check(not run(ModelImage(QuadModel("bypass", swap_eyes=True)), "bypass", **kw), "自测（MR 多图层）：左右眼对调 → 失败")
    # 连续多帧：投影图层在其中几帧被重投影（转了 0.3°，M3 端到端用例里隔帧出现的那种不符）
    def one(img, **k2):
        c = Collect(); check_frame(c, img, "T", "bypass", **dict(kw, **k2)); return c.failed, (c.fails[0] if c.fails else "")
    yawed = ModelImage(QuadModel("bypass", proj_yaw=0.3))
    g = one(ModelImage(QuadModel("bypass"))); b = one(yawed)
    rep.check(g[0] == 0 and b[0] > 0, "自测（MR 多图层）：投影图层被重投影 0.3° 的帧 → 失败", "正确的帧 %d 条不符，转过的帧 %d 条不符：%s" % (g[0], b[0], b[1][:120]))
    rep.check(one(yawed, proj_yaw=0.3)[0] == 0 and one(yawed, proj_yaw=-0.3)[0] > 0, "自测（MR 多图层）：转过的帧符合“投影图层转了 +0.3°”的模型，不符合 −0.3° 的")
    def verdict(results, **k2):
        q = Quiet(); sequence_verdict(q, "T", results, **k2); return q.failed == 0
    rep.check(verdict([(n,) + g for n in range(15, 21)]), "自测（连续多帧）：6 帧都正确 → 通过")
    rep.check(not verdict([(n,) + (b if n % 2 == 0 else g) for n in range(15, 21)]), "自测（连续多帧）：隔帧不符（第 16、18、20 帧被重投影）→ 失败")
    rep.check(not verdict([(n,) + (b if n == 19 else g) for n in range(15, 21)]), "自测（连续多帧）：只有一帧不符 → 失败")
    rep.check(not verdict([(n,) + g for n in (15, 15, 16, 16, 17, 17)]), "自测（连续多帧）：截了 6 张但只有 3 个不同的帧 → 失败")
    rep.check(not verdict([(None,) + g] + [(n,) + g for n in range(15, 21)]), "自测（连续多帧）：有一张读不出帧号 → 失败")
