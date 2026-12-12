#!/usr/bin/env python3
"""DPU 模式的 DFS 编码和帧内元数据行（实验格式）：对一张 4160x2176 的截屏做判定。由 checks.py 调用。

这里的检查全部是自洽性检查：期望值来自 AP 侧记录（research/reverse-engineering/b15-dfs-ap-side.md）和照它写的
样本生成器 ap_dfs_samples.py（只读挂载在 /ap），编码器（monado-pico 的 psl_dfs.h）也是照同一份记录写的。
它们能说明“编码器做的就是记录里写的”，不能说明记录本身对不对。独立对照要等 Stage B 照 Vivian 侧记录写的解码器（B16）。

本文件自己实现的部分（与 C 实现无关的另一种写法）：坐标网格图案、眼图旋转和镜像、由分区边界求每个链路像素
对应的面板像素块并取平均。分区边界和元数据的解码、检查用 ap_dfs_samples.py。
"""
import importlib.util, os, sys

sys.dont_write_bytecode = True
AP_TOOL = os.environ.get("AP_DFS_SAMPLES", "/ap/ap_dfs_samples.py")
TOL = 8
EYE_W, EYE_H = 2080, 2176            # 每眼在链路帧里的尺寸（AP 记录 §2）
PANEL_W, PANEL_H = 3552, 3840        # 每眼展开后的尺寸（AP 记录 §2）
WHITE, GREEN, YELLOW = (255, 255, 255), (0, 255, 0), (255, 255, 0)
EYE_BG = [(0, 0, 255), (255, 0, 0)]
FACTOR = (4, 2, 1, 2, 4)

_ap = None
def ap():
    global _ap
    if _ap is None:
        spec = importlib.util.spec_from_file_location("ap_dfs_samples", AP_TOOL)
        _ap = importlib.util.module_from_spec(spec); spec.loader.exec_module(_ap)
    return _ap

def dfsgrid_px(w, h, eye, x, y):
    """psl-xr-bars --pattern dfsgrid 的一个像素（应用自己的图像坐标）。几何定义见 psl-xr-bars.c 开头。"""
    if w >= 1536 and h >= 1024:
        for corner in range(4):
            y0 = h - 256 if corner & 2 else 128
            if y0 <= y < y0 + 128:
                for k in range(corner + 1):
                    x0 = w - 256 - 256 * k if corner & 1 else 128 + 256 * k
                    if x0 <= x < x0 + 128:
                        return GREEN
        n = eye + 1
        bx = (w - (n * 256 + (n - 1) * 256)) // 2; by = (h - 256) // 2
        if by <= y < by + 256:
            for k in range(n):
                if bx + 512 * k <= x < bx + 512 * k + 256:
                    return YELLOW
    if x % 64 < 4 or y % 64 < 4:
        return WHITE
    return EYE_BG[eye]

def srgb(m):
    return 12.92 * m if m <= 0.0031308 else 1.055 * m ** (1 / 2.4) - 0.055

class Model:
    """期望的链路帧。rot = 眼图在视口里的旋转（同 checks.rotate）；mirror = "none"|"x"|"y"|"xy"（链路帧方向）；
    gaze = (gx, gy)；dfs=False 时是不做 DFS 的普通缩放（自测里当反例用）。"""
    def __init__(self, rot="right", mirror="none", gaze=(0.0, 0.0), dfs=True, swap_eyes=False):
        self.rot, self.mirror, self.dfs, self.swap_eyes = rot, mirror, dfs, swap_eyes
        a = ap()
        # AP 记录 §3.3、§3.5：yaml 的 x 是链路帧纵向，收 gx；y 是横向，收 -gy
        self.ver = a.Axis(**a.DEFAULT_X).update(gaze[0]); self.hor = a.Axis(**a.DEFAULT_Y).update(-gaze[1])
        self.hc, self.he = self.hor.compressed_px(), self.hor.uncompressed_px()
        self.vc, self.ve = self.ver.compressed_px(), self.ver.uncompressed_px()
        self.aw, self.ah = (PANEL_W, PANEL_H) if rot in ("none", "180") else (PANEL_H, PANEL_W)   # 应用看到的尺寸
        self._cache = {}
    @staticmethod
    def span(c, e, x):
        """压缩坐标 x 的像素对应展开坐标的 [起点, 起点+k)。"""
        lo_c = lo_e = 0
        for i in range(5):
            if x < c[i]:
                return lo_e + (x - lo_c) * FACTOR[i], FACTOR[i]
            lo_c, lo_e = c[i], e[i]
        raise ValueError(x)
    def zone(self, axis, x):
        c = self.hc if axis == "h" else self.vc
        return next(i for i in range(5) if x < c[i])
    def panel_px(self, eye, px, py):
        if "x" in self.mirror: px = PANEL_W - 1 - px
        if "y" in self.mirror: py = PANEL_H - 1 - py
        w, h = self.aw, self.ah
        x, y = {"none": (px, py), "right": (py, h - 1 - px), "left": (w - 1 - py, px), "180": (w - 1 - px, h - 1 - py)}[self.rot]
        return dfsgrid_px(w, h, eye, x, y)
    def mean(self, eye, X, Y):
        """眼内链路像素 (X, Y) 对应的面板像素块的平均值，每通道 0..1（线性光）。"""
        key = (eye, X, Y)
        if key in self._cache: return self._cache[key]
        if self.swap_eyes: eye = 1 - eye
        if self.dfs:
            x0, kx = self.span(self.hc, self.he, X); y0, ky = self.span(self.vc, self.ve, Y)
            acc = [0, 0, 0]
            for j in range(ky):
                for i in range(kx):
                    c = self.panel_px(eye, x0 + i, y0 + j)
                    acc[0] += c[0]; acc[1] += c[1]; acc[2] += c[2]
            m = tuple(v / (255.0 * kx * ky) for v in acc)
        else:   # 反例：整幅等比缩小，取最近的一个面板像素
            c = self.panel_px(eye, min(PANEL_W - 1, X * PANEL_W // EYE_W), min(PANEL_H - 1, Y * PANEL_H // EYE_H))
            m = tuple(v / 255.0 for v in c)
        self._cache[key] = m
        return m
    def expected(self, eye, X, Y, transfer):
        m = self.mean(eye, X, Y)
        if transfer == "srgb":
            return tuple(int(round(255 * srgb(v))) for v in m)
        return tuple(int(round(255 * v)) for v in m)
    def meta_words(self, consts=None):
        a = ap()
        w = a.build_words(self.ver, self.hor)
        if consts is not None:
            w[0x020 // 2:0x038 // 2] = consts
        return a.seal(w)[0]

class ModelImage:
    """自测用：按一个（可能故意弄错的）模型即时算出像素的“截屏”，不用真的生成 900 万个像素。"""
    def __init__(self, model, meta_row="top", meta_words=None, band=None, transfer="srgb", crosstalk=False):
        self.w, self.h = 2 * EYE_W, EYE_H
        self.model, self.transfer, self.band, self.crosstalk = model, transfer, band, crosstalk
        self.meta_y = None if meta_row is None else (0 if meta_row == "top" else EYE_H - 1)
        words = meta_words if meta_words is not None else model.meta_words([0] * 12)
        self.meta_px = ap().encode_pixels(words)
    def at(self, x, y):
        eye, X = divmod(x, EYE_W)
        if y == self.meta_y and X < ap().PIXELS:
            return tuple(self.meta_px[4 * X:4 * X + 3])
        if self.crosstalk and eye == 1 and X < 8:      # 左眼的最后几列漏进了右眼
            return self.model.expected(0, EYE_W - 8 + X, y, self.transfer)
        return self.model.expected(eye, X, y, self.transfer)

def read_meta(img, eye, row):
    """从截屏里取一只眼的元数据行 → (words, 解码错误, 不是 0/255 的像素数)。列的位置：AP 记录 §6。"""
    a = ap()
    y = 0 if row == "top" else img.h - 1
    x0 = eye * (img.w // 2)
    raw = bytearray(); soft = 0
    for n in range(a.PIXELS):
        r, g, b = img.at(x0 + n, y)
        if any(TOL < v < 255 - TOL for v in (r, g, b)): soft += 1
        raw += bytes((r, g, b, 0))
    words, errs = a.decode_pixels(bytes(raw))
    return words, errs, soft

def check_meta(rep, img, label, model, row, logged_hex=None):
    """元数据行：两眼都解得出、CRC 等检查项通过、与最小有效样本同构、与 Monado 日志里的一致。"""
    a = ap(); ok = True
    got = []
    for eye in (0, 1):
        words, errs, soft = read_meta(img, eye, row)
        got.append(words)
        errs = errs + (a.check(words) if len(words) >= a.WORDS else ["长度不足"])
        ok &= rep.check(not errs and soft == 0, "%s %s眼的元数据行（第 %s 行，第 %d–%d 列）解得出：首尾标记、CRC32、长度、边界单调、末项、各区倍数全部正确，像素只有 0 和 255，B = R 与 G"
                        % (label, "左右"[eye], "0" if row == "top" else str(img.h - 1), eye * img.w // 2, eye * img.w // 2 + a.PIXELS - 1),
                        "; ".join(errs[:3]) + (" 不是 0/255 的像素 %d 个" % soft if soft else ""))
    if not ok:
        return False
    ok &= rep.check(got[0] == got[1], "%s 两眼的元数据相同（同一个固定注视点）" % label)
    want = model.meta_words()                       # 样本生成器在同样的注视点下算出的结构（常量区是它的值）
    w = got[0]
    diff = sorted(i * 2 for i in range(a.WORDS) if w[i] != want[i])
    consts = w[0x020 // 2:0x038 // 2]
    ok &= rep.check(set(diff) <= set(range(0x004, 0x008)) | set(range(0x020, 0x038)),
                    "%s 元数据与样本生成器的结构同构：除常量区 0x020–0x037 和 CRC 外逐字相同" % label, "不同的偏移 %s" % ["0x%03x" % o for o in diff][:8])
    sub = list(w); sub[0x020 // 2:0x038 // 2] = want[0x020 // 2:0x038 // 2]
    ok &= rep.check(a.seal(sub)[0] == want, "%s 把常量区换成样本的值并重算 CRC 后，与样本逐字相同（CRC 的范围和算法一致）" % label)
    ok &= rep.check(all(v == 0 for v in consts), "%s 常量区 0x020–0x037 是占位值 0（没有把原厂的数放进来）" % label, " ".join(map(str, consts)))
    if logged_hex is not None:
        import struct
        ok &= rep.check(struct.pack("<%dH" % a.WORDS, *w).hex() == logged_hex, "%s 屏上解出的结构 = Monado 日志里记的结构（像素和独立通道一致）" % label)
    # 另一行不能也有元数据（放错行、两行都画都判得出）
    other = "bottom" if row == "top" else "top"
    w2, e2, _ = read_meta(img, 0, other)
    ok &= rep.check(bool(e2) or a.check(w2) != [], "%s 另一头（第 %s 行）没有元数据" % (label, "0" if other == "top" else str(img.h - 1)))
    return ok

def sample_lines(model):
    """要逐像素比较的行和列（眼内坐标）：每个分区的中间、每条分区边界的两侧、角标和眼编号穿过的位置、眼的最外侧。"""
    def pick(c, total, extra):
        s = set(extra)
        lo = 0
        for i in range(5):
            if c[i] > lo:
                s.add((lo + c[i]) // 2); s.add(lo + (c[i] - lo) // 4)
            if 0 < c[i] < total:
                s.add(c[i] - 1); s.add(c[i])
            lo = c[i]
        s |= {1, 2, total - 3, total - 2}
        return sorted(v for v in s if 0 <= v < total)
    return pick(model.vc, EYE_H, [EYE_H // 2, 40, 48, EYE_H - 50]), pick(model.hc, EYE_W, [EYE_W // 2, 40, 48, EYE_W - 50, 0, EYE_W - 1])

def excluded(x, y, meta_row, band):
    """不属于画面的位置：元数据行（整行都跳过，没写的那些列另有一条检查）和帧号标记带（512x8）。"""
    if y == (0 if meta_row == "top" else EYE_H - 1): return True
    if band == "tl" and x < 512 and y < 8: return True
    if band == "bl" and x < 512 and y >= EYE_H - 8: return True
    return False

def check_pattern(rep, img, label, model, meta_row, band):
    rows, cols = sample_lines(model)
    pts = [(e, X, Y) for e in (0, 1) for Y in rows for X in range(EYE_W)] + [(e, X, Y) for e in (0, 1) for X in cols for Y in range(EYE_H)]
    pts = [p for p in pts if not excluded(p[0] * EYE_W + p[1], p[2], meta_row, band)]
    res = {}
    for transfer in ("srgb", "linear"):
        bad = []; zones = {}
        for e, X, Y in pts:
            c = img.at(e * EYE_W + X, Y); want = model.expected(e, X, Y, transfer)
            if any(abs(c[k] - want[k]) > TOL for k in range(3)):
                bad.append((e, X, Y, c, want))
                z = ("中心" if model.zone("h", X) == 2 and model.zone("v", Y) == 2 else
                     "外围" if model.zone("h", X) in (0, 4) or model.zone("v", Y) in (0, 4) else "过渡")
                zones[z] = zones.get(z, 0) + 1
        res[transfer] = (bad, zones)
    transfer = min(res, key=lambda t: len(res[t][0]))
    bad, zones = res[transfer]
    detail = "%d 个像素里 %d 个不符（%s）" % (len(pts), len(bad), " ".join("%s %d" % kv for kv in sorted(zones.items())) or "无")
    if bad:
        e, X, Y, c, want = bad[0]
        detail += "；第一个：%s眼 (%d,%d) 实际 %s 期望 %s" % ("左右"[e], X, Y, c, want)
    ok = rep.check(not bad, "%s 坐标网格图案逐像素符合：%d 行 + %d 列（两眼），分区边界、各区 1/2/4 倍压缩后的平均值、眼别、方向都在里面（容差 %d，%s）"
                   % (label, len(rows), len(cols), TOL, "按线性光平均后转回 sRGB" if transfer == "srgb" else "直接对编码值平均"), detail)
    # 元数据行上没写的列保持画面（AP 记录 §6）
    y = 0 if meta_row == "top" else EYE_H - 1
    miss = 0; n = 0
    for e in (0, 1):
        for X in range(ap().PIXELS, EYE_W):
            if band and X + e * EYE_W < 512 and ((band == "tl" and y < 8) or (band == "bl" and y >= EYE_H - 8)): continue
            n += 1; c = img.at(e * EYE_W + X, y); want = model.expected(e, X, y, transfer)
            miss += any(abs(c[k] - want[k]) > TOL for k in range(3))
    ok &= rep.check(miss == 0, "%s 元数据行上没写的列（每眼第 1376–2079 列）还是画面" % label, "%d/%d 个不符" % (miss, n))
    return ok

def runs(img, eye, axis, fixed, meta_row, band):
    """沿一条线（axis="h"：一行，fixed = 眼内 Y；"v"：一列）找出非背景的连续段 [(起点, 长度)]。
    碰到元数据行或帧号标记带的段不算（那里不是画面）。"""
    n = EYE_W if axis == "h" else EYE_H
    bg = EYE_BG[eye]
    out = []; start = None; dirty = False
    for i in range(n + 1):
        x, y = (eye * EYE_W + i, fixed) if axis == "h" else (eye * EYE_W + fixed, i)
        skip = i < n and excluded(x, y, meta_row, band)
        on = False
        if i < n and not skip:
            c = img.at(x, y)
            on = any(abs(c[k] - bg[k]) > 24 for k in range(3))
        if skip and start is not None: dirty = True
        if on and start is None: start = i; dirty = i > 0 and excluded(*((x - 1, y) if axis == "h" else (x, y - 1)), meta_row, band)
        if not on and start is not None:
            if not dirty: out.append((start, i - start))
            start = None
    return out

def check_zones(rep, img, label, model, meta_row, band):
    """从截屏直接量：沿一行 / 一列数网格线，每个分区里线的间距和宽度必须是 64/k 和 4/k（k = 该区的压缩倍数），
    而且换间距的位置就在 AP 记录给的边界上。量的那一行 / 列取在另一个方向的 1:1 区里、不穿过角标和眼编号。"""
    ok = True
    for axis, name, c, other_c, other_e in (("h", "横向", model.hc, model.vc, model.ve), ("v", "纵向", model.vc, model.hc, model.he)):
        # 另一个方向 1:1 区里找一条线：对应的面板坐标不在网格线上，整条线上只有背景和白线
        fixed = None
        n = EYE_W if axis == "h" else EYE_H
        def only_grid(eye, cand):
            # 整条线上只有背景和白线（左眼蓝底：R = G、B = 1；右眼红底：G = B、R = 1），而且大部分是背景
            plain = 0
            for i in range(n):
                m = model.mean(eye, i, cand) if axis == "h" else model.mean(eye, cand, i)
                a_, b_, full = (m[0], m[1], m[2]) if eye == 0 else (m[1], m[2], m[0])
                if a_ != b_ or full != 1: return False
                plain += a_ == 0
            return plain * 2 > n
        for cand in range(other_c[1] + 40, other_c[2] - 8, 7):
            if only_grid(0, cand) and only_grid(1, cand):
                fixed = cand; break
        if fixed is None:
            ok &= rep.check(False, "%s %s：找得到一条不穿过标记的测量线" % (label, name)); continue
        for eye in (0, 1):
            rs = runs(img, eye, axis, fixed, meta_row, band)
            lo = 0; bad = []; desc = []
            for z in range(5):
                hi = c[z]
                if hi <= lo: desc.append("区%d 空" % z); continue
                k = FACTOR[z]
                inside = [r for r in rs if r[0] >= lo and r[0] + r[1] <= hi]
                widths = set(r[1] for r in inside); pitches = set(b[0] - a_[0] for a_, b in zip(inside, inside[1:]))
                desc.append("区%d [%d,%d) %d:1 线宽 %s 间距 %s（%d 条）" % (z, lo, hi, k, sorted(widths), sorted(pitches), len(inside)))
                if not inside or widths != {4 // k} or (len(inside) > 1 and pitches != {64 // k}):
                    bad.append("区%d" % z)
                # 区内第一条和最后一条线离边界不超过两个间距（贴着元数据行的那条线不算，所以放到两个）：间距是在边界附近换的；
                # 边界的精确位置由上面逐像素的比较保证
                if inside and (inside[0][0] - lo > 2 * (64 // k) or hi - inside[-1][0] > 2 * (64 // k)):
                    bad.append("区%d 的线没有铺到边界" % z)
                lo = hi
            ok &= rep.check(not bad, "%s %s眼%s分区（从截屏量网格线）：边界在 %s，各区线宽 / 间距 = 4/k、64/k" % (label, "左右"[eye], name, ",".join(map(str, c[:4]))),
                            "测量线在眼内 %s=%d；%s%s" % ("Y" if axis == "h" else "X", fixed, "；".join(desc), ("；不符：" + ",".join(bad)) if bad else ""))
    return ok

def check_frame(rep, img, label, rot="right", mirror="none", gaze=(0.0, 0.0), meta_row="top", band="bl", logged_hex=None):
    """一张 DFS 链路帧的全部像素检查。"""
    model = Model(rot, mirror, gaze)
    ok = check_meta(rep, img, label, model, meta_row, logged_hex)
    ok &= check_pattern(rep, img, label, model, meta_row, band)
    ok &= check_zones(rep, img, label, model, meta_row, band)
    return ok

def selftest(rep, Quiet):
    """检查必须能判错。正确的帧通过；错眼、错分区、不做 DFS、方向错、镜像、元数据损坏 / 放错行都必须失败。"""
    if not rep.check(os.path.exists(AP_TOOL), "自测（DFS）：AP 侧样本生成器在（只读挂载）", AP_TOOL):
        return
    def run(img, **kw):
        q = Quiet(); check_frame(q, img, "T", **kw); return q.failed == 0
    good = Model()
    rep.check(run(ModelImage(good)), "自测（DFS）：正确的帧（居中分区、元数据在首行）→ 通过")
    rep.check(run(ModelImage(good, transfer="linear")), "自测（DFS）：同一帧但按编码值直接平均 → 通过（两种平均方式都接受，报告里注明是哪一种）")
    rep.check(not run(ModelImage(Model(swap_eyes=True))), "自测（DFS）：左右眼对调 → 失败")
    rep.check(not run(ModelImage(good, crosstalk=True)), "自测（DFS）：左眼最后 8 列漏进右眼 → 失败")
    rep.check(not run(ModelImage(Model(gaze=(0.0, 0.1)), meta_words=good.meta_words([0] * 12))), "自测（DFS）：画面的分区横向偏了（元数据没变）→ 失败")
    rep.check(not run(ModelImage(Model(gaze=(0.1, 0.0)))), "自测（DFS）：画面和元数据的分区一起纵向偏了 → 失败")
    rep.check(not run(ModelImage(Model(dfs=False), meta_words=good.meta_words([0] * 12))), "自测（DFS）：没有做 DFS（整幅等比缩小）→ 失败")
    rep.check(not run(ModelImage(Model(rot="left"))), "自测（DFS）：眼图转反了方向 → 失败")
    rep.check(not run(ModelImage(Model(mirror="x"))), "自测（DFS）：眼图左右镜像 → 失败")
    rep.check(not run(ModelImage(good, meta_row="bottom")), "自测（DFS）：元数据画在末行而期望首行 → 失败")
    rep.check(not run(ModelImage(good, meta_row=None)), "自测（DFS）：没有元数据行 → 失败")
    w = good.meta_words([0] * 12); w[0x050 // 2] += 32
    rep.check(not run(ModelImage(good, meta_words=w)), "自测（DFS）：元数据里一个边界被改、CRC 没重算 → 失败")
    w = ap().seal(w)[0]
    rep.check(not run(ModelImage(good, meta_words=w)), "自测（DFS）：元数据里一个边界被改、CRC 重算过 → 失败（靠各区倍数和与样本的比较）")
    rep.check(not run(ModelImage(good, meta_words=good.meta_words())), "自测（DFS）：常量区不是占位值 → 失败")
    var = dict(mirror="x", gaze=(0.4, -0.25), meta_row="bottom", band="tl")
    vm = Model("right", "x", (0.4, -0.25))
    rep.check(run(ModelImage(vm, meta_row="bottom"), **var), "自测（DFS）：变体（末行、镜像、注视点 0.4,-0.25）正确 → 通过")
    rep.check(not run(ModelImage(good), **var), "自测（DFS）：期望变体而实际是默认 → 失败")
