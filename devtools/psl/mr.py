"""MR 透视（里程碑 M3，实验格式）：开发工具自己的那一份——测试图案的定义、相机帧的选取和重投影、混合公式、
虚拟时钟和断流的预期、五级屏端处理表。psl displaytest --link mr 用它算**期望值**。

这里不引用合成器、模拟器和 Stage B 的代码，只照文档的文字再写一遍：

  图案      compositor/docs/08-mr-alpha.md §3（psl-xr-bars --pattern mr）：透明背景、不透明的虚拟窗口、半透明区、角标。
  载体      同一份文档 §1：链路帧宽一倍，左半是乘过 Alpha 的 RGB（编码值 × Alpha），右半是 Alpha 图（R、G、B 同值）。
  混合      stages/stageB/docs/b18-mr-plan.md：输出 = 图形 + (1 − Alpha) × 相机，整数形式 g + ((255 − a) × c + 127) / 255，
            和超过 255 时夹到 255（b18-mr-model.md §1）。
  相机      b18-mr-model.md §2：相机目录的格式；每只眼取“曝光时刻 ≤ 显示时刻”的最新一条；曝光位姿取记录里的，显示位姿
            按显示时刻查头部流（取该时刻或之前最新的一条，不插值）；平面单应 H = K_eye · (R + t·nᵀ/d) · K_cam⁻¹，
            眼侧像素按 H⁻¹ 最近邻取样，落在相机图像外的是黑。面板像素 (x, y) 对应眼内参坐标
            ((x + 0.5) × 眼宽 / 面板宽, (y + 0.5) × 眼高 / 面板高)——这一条文档正文没有写，是照 Stage B 的参考脚本
            mr-camgen.py 的做法定的，所以取样位置这一层只独立于模型的 C 代码，不独立于 Stage B 的约定。
  时钟      b18-mr-model.md §4：第一帧（或显示服务复位后的第一帧）在 (帧号 − 1) × 间隔；连续编号的帧每帧加
            (帧号差) × 间隔；刷新率切换后的下一帧、帧号重启后的那一帧都只加一个间隔。72 Hz 13888889 ns，90 Hz 11111111 ns。
  断流      同上（2026-12-12 语义写明之后的版本）：门限的单位是相机自己的曝光周期（一台相机相邻两次曝光的最小间隔）。
            一只眼这一帧没有新的相机帧，而且显示时刻 − 它手里那张相机帧的曝光时刻 ≥ N 个周期，算断流；新帧到来解除。
            断流期间保持的是最后一个相机帧的内容，照常按当前显示位姿重投影（b18-mr-plan.md“状态和恢复”）——所以
            期望值的算法和平时完全一样，只是相机帧不再更新。

容差（跑之前写定，见 DESIGN.md §7.4，不随结果调整）：
  * 取样位置：相机像素允许差 1（CAM_NEIGHBOUR）——两份实现在取整边界上可能落到相邻的像素。
  * 灰阶：全透明区和全不透明区 Q_LSB = 2（同 M2 的量化余量）；半透明区 HALF_LIMIT = 4（图形的余量 2 + Alpha 的余量 2
    乘上最多 255/255 的相机值）。
  * 判据只有“超过上限的抽样点 0 个”。抽样：每眼按步长 STEP = 8、偏移 4 取点，多图层另加横竖错开的点。

格式称“实验格式”：Alpha 载体、混合、标定、重投影、屏端处理、断流判定都没有原厂证据。
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import shutil
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

INTERVAL_NS = {72: 13888889, 90: 11111111}
Q_LSB = 2
HALF_LIMIT = 4
CAM_NEIGHBOUR = 1
STEP = 8
OFFSET = 4
REGIONS = ("transparent", "half", "opaque")
REGION_TITLES = {"transparent": "全透明（相机画面）", "half": "半透明（按公式混合）", "opaque": "全不透明（图形）"}
LIMITS = {"transparent": Q_LSB, "half": HALF_LIMIT, "opaque": Q_LSB}
# 多图层（--pattern mrquads）：图层先在一张 8 位的中间图像上合并，每个通道比单图层多一次量化，上限各加 2
LAYER_EXTRA = 2
LAYER_MARGIN = 4          # 离任何区域边界这么多个面板像素以内的抽样点不比（四边形的边不在像素上，纹理是双线性放大的）
PATTERNS = ("mr", "mrquads")


def matches_mode(mode, w: int, h: int, hz: int) -> bool:
    """Sway 的刷新率单位是 mHz。"""
    return bool(mode and len(mode) == 3 and list(mode[:2]) == [w, h] and mode[2] is not None
                and abs(mode[2] - hz * 1000) <= 500)


def limits_for(name: str) -> Dict[str, int]:
    return {r: v + LAYER_EXTRA for r, v in LIMITS.items()} if name == "mrquads" else dict(LIMITS)


class MrError(ValueError):
    pass


# ---------------------------------------------------------------- 图案（应用自己的图像坐标）
def _snap(v: int) -> int:
    return v // 64 * 64


def pattern(w: int, h: int, eye: int, x: int, y: int) -> Tuple[int, int, int, int]:
    """--pattern mr 在 (x, y) 处的 (R, G, B, Alpha)，颜色没有乘过 Alpha。eye：0 左、1 右。"""
    X = lambda n: _snap(w * n // 16)       # noqa: E731
    Y = lambda n: _snap(h * n // 16)       # noqa: E731
    # 角标：64×64 的不透明白块，间隔 128，离边 64：左上 1、右上 2、左下 3、右下 4
    for corner in range(4):
        right, bottom = corner & 1, corner & 2
        y0 = h - 128 if bottom else 64
        if y0 <= y < y0 + 64:
            for k in range(corner + 1):
                x0 = w - 128 - 128 * k if right else 64 + 128 * k
                if x0 <= x < x0 + 64:
                    return (255, 255, 255, 255)
    wx0, wx1, wy0, wy1 = X(2), X(10), Y(3), Y(9)
    if wx0 <= x < wx1 and wy0 <= y < wy1:          # 虚拟窗口：不透明
        if y < wy0 + 64:
            return (255, 255, 255, 255)           # 标题栏
        if wy0 + 128 <= y < wy0 + 256:
            for k in range(eye + 1):               # 黑块：左眼 1 个、右眼 2 个
                bx = wx0 + 128 + 256 * k
                if bx <= x < bx + 128:
                    return (0, 0, 0, 255)
        return (255, 255, 0, 255) if eye else (0, 255, 255, 255)
    hx0, hx1, hy0, hy1 = X(6), X(14), Y(11), Y(14)
    if hx0 <= x < hx1 and hy0 <= y < hy1:          # 半透明区：左半白、右半绿
        return (255, 255, 255, 128) if x < (hx0 + hx1) // 2 else (0, 255, 0, 128)
    return (0, 0, 0, 0)


# ---- 多图层：--pattern mrquads = 上面的投影图层 + 两个四边形图层（compositor/docs/08-mr-alpha.md §6）
# 显示参数（compositor/docs/05-hmd-output.md）：每眼视锥 ±47.5° × ±43°，瞳距 63 mm，每眼向外倾 5°
FOV_H_DEG, FOV_V_DEG, IPD_M, CANT_DEG = 47.5, 43.0, 0.063, 5.0
# (中心 x, y, z；宽, 高)，米，头显系，正对观察者；纹理 256×256，Alpha 不预乘
QUADS = (((-0.25, 0.20, -1.0), (0.6, 0.5)), ((0.10, 0.0, -0.8), (0.6, 0.6)))


def quad_texel(index: int, u: float, v: float) -> Tuple[int, int, int, int]:
    """四边形 index 的纹理在 (u, v)（0..1，v 向下）处的 (R, G, B, Alpha)。"""
    x, y = u * 256, v * 256
    if index == 0:                                  # 左上四分之一白，其余品红，都不透明
        return (255, 255, 255, 255) if x < 128 and y < 128 else (255, 0, 255, 255)
    if y < 64:                                      # 最上面四分之一全透明
        return (0, 0, 0, 0)
    return (255, 255, 255, 128) if x < 128 else (0, 0, 255, 255)      # 左半白 Alpha 128，右半蓝不透明


def layer_stack(w: int, h: int, eye: int, x: float, y: float) -> Tuple:
    """眼图像素 (x, y) 上从下到上的图层：(投影图层的 RGBA, 四边形 0 的 RGBA 或 None, 四边形 1 的 RGBA 或 None)。"""
    th, tv = math.tan(math.radians(FOV_H_DEG)), math.tan(math.radians(FOV_V_DEG))
    tx, ty = -th + 2 * th * (x + 0.5) / w, tv - 2 * tv * (y + 0.5) / h
    cant = math.radians(CANT_DEG if eye == 0 else -CANT_DEG)          # 左眼绕 +Y 转 +5°（朝外）
    dx, dy, dz = tx * math.cos(cant) - math.sin(cant), ty, -tx * math.sin(cant) - math.cos(cant)
    ox = -IPD_M / 2 if eye == 0 else IPD_M / 2
    out = [pattern(w, h, eye, int(x), int(y))]
    for i, ((cx, cy, cz), (sw, sh)) in enumerate(QUADS):
        t = cz / dz
        u, v = (ox + dx * t - cx) / sw + 0.5, 0.5 - (dy * t - cy) / sh
        out.append(quad_texel(i, u, v) if t > 0 and 0 <= u < 1 and 0 <= v < 1 else None)
    return tuple(out)


def _srgb_dec(v: float) -> float:
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _srgb_enc(v: float) -> float:
    return v * 12.92 if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def composite(stack: Sequence) -> Tuple[Tuple[int, int, int], int]:
    """图层按顺序在线性光里合并（后面的盖在前面的上面，Alpha = 源 + 目标 × (1 − 源)），再按载体的规则取值：
    (合成色的编码值 × 合成的 Alpha, 合成的 Alpha)，都是 8 位。"""
    P, A = [0.0, 0.0, 0.0], 0.0
    for layer in stack:
        if layer is None:
            continue
        a = layer[3] / 255.0
        P = [_srgb_dec(c / 255.0) * a + p * (1 - a) for c, p in zip(layer[:3], P)]
        A = a + A * (1 - a)
    if A <= 0:
        return (0, 0, 0), 0
    return tuple(int(round(255 * _srgb_enc(min(1.0, p / A)) * A)) for p in P), int(round(255 * A))


def link_value(name: str, w: int, h: int, eye: int, x: int, y: int) -> Optional[Tuple[Tuple[int, int, int], int]]:
    """图案 name 在眼图像素 (x, y) 处，链路帧上应有的值：(左半的 RGB, 右半的 Alpha)。None = 这个点不比
    （多图层：离区域边界不到 LAYER_MARGIN 个像素）。"""
    if name == "mr":
        rgba = pattern(w, h, eye, x, y)
        return premultiplied(rgba), rgba[3]
    if name != "mrquads":
        raise MrError("没有这个 MR 测试图案：%r" % name)
    st = layer_stack(w, h, eye, x, y)
    m = LAYER_MARGIN
    if any(layer_stack(w, h, eye, min(max(x + ox, 0), w - 1), min(max(y + oy, 0), h - 1)) != st
           for ox in (-m, m) for oy in (-m, m)):
        return None
    return composite(st)


_QUAD_PROBE: Dict[Tuple[int, int, int], Tuple[int, int]] = {}


def quad_probe(w: int, h: int, eye: int) -> Tuple[int, int]:
    """眼图里一个确定落在四边形 1 的蓝色区里的点（四周 ±32 个像素也都是）：用来认出“这一帧是多图层的图案”。"""
    key = (w, h, eye)
    if key not in _QUAD_PROBE:
        blue = (0, 0, 255, 255)
        for y in range(h // 2, h, 32):
            for x in range(w // 2, w, 32):
                if all(layer_stack(w, h, eye, x + ox, y + oy)[2] == blue for ox in (-32, 0, 32) for oy in (-32, 0, 32)
                       if 0 <= x + ox < w and 0 <= y + oy < h):
                    _QUAD_PROBE[key] = (x, y)
                    break
            if key in _QUAD_PROBE:
                break
        else:
            raise MrError("%dx%d 的眼图里找不到四边形 1 的蓝色区" % (w, h))
    return _QUAD_PROBE[key]


def region_of(alpha: int) -> str:
    return "transparent" if alpha == 0 else ("opaque" if alpha == 255 else "half")


def premultiplied(rgba: Sequence[int]) -> Tuple[int, int, int]:
    """链路帧左半的值：编码值 × Alpha（四舍五入）。"""
    a = rgba[3]
    return tuple((c * a + 127) // 255 for c in rgba[:3])


def blend(g: int, a: int, c: int) -> int:
    return min(255, g + ((255 - a) * c + 127) // 255)


def link_content(px: bytes, w: int, h: int, eye_w: int, dpu: bool = False, name: str = "mr") -> Optional[str]:
    """双倍宽链路帧左半里两只眼各是什么画面：看虚拟窗口里的颜色（左眼青、右眼黄）。"LR" = 正常，"RL" = 对调了，
    None = 不是这张图案（例如还没有应用在画的清屏帧）。dpu：每眼是 DFS 压缩过、转了 90° 的图，看每眼正中的一小块
    （面板中心在窗口里）。"""
    half = w // 2
    out = ""
    for i in range(half // eye_w):
        if dpu:
            n = {"L": 0, "R": 0}
            for dy in (-40, 0, 40):
                for dx in (-40, 0, 40):
                    x, y = i * eye_w + eye_w // 2 + dx, h // 2 + dy
                    r, g, b = px[(y * w + x) * 3:(y * w + x) * 3 + 3]
                    if r < 40 and g > 215 and b > 215:
                        n["L"] += 1
                    elif r > 215 and g > 215 and b < 40:
                        n["R"] += 1
            if max(n.values()) < 7:
                return None
            out += "L" if n["L"] >= 7 else "R"
            continue
        X0, X1 = _snap(eye_w * 2 // 16), _snap(eye_w * 10 // 16)
        Y0, Y1 = _snap(h * 3 // 16), _snap(h * 9 // 16)
        n = {"L": 0, "R": 0}
        # 多图层：两个四边形盖住了窗口的中间和右边，看窗口最左边那一条（两只眼里都没有被盖住）
        for fy in (0.55, 0.7, 0.85):
            for fx in ((0.02, 0.05, 0.08) if name == "mrquads" else (0.2, 0.5, 0.8)):
                x, y = i * eye_w + int(X0 + (X1 - X0) * fx), int(Y0 + (Y1 - Y0) * fy)
                r, g, b = px[(y * w + x) * 3:(y * w + x) * 3 + 3]
                if r < 40 and g > 215 and b > 215:
                    n["L"] += 1
                elif r > 215 and g > 215 and b < 40:
                    n["R"] += 1
        if name == "mrquads":                         # 还要看得到四边形 1 的蓝色：只有投影图层的画面不算
            qx, qy = quad_probe(eye_w, h, i)
            r, g, b = px[(qy * w + i * eye_w + qx) * 3:(qy * w + i * eye_w + qx) * 3 + 3]
            if not (r < 40 and g < 40 and b > 215):
                return None
        if n["L"] >= 7:
            out += "L"
        elif n["R"] >= 7:
            out += "R"
        else:
            return None
    return out


# ---------------------------------------------------------------- 3×3 矩阵
def _mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _vec(a, v):
    return [sum(a[i][k] * v[k] for k in range(3)) for i in range(3)]


def _tr(a):
    return [[a[j][i] for j in range(3)] for i in range(3)]


def _inv(m):
    (a, b, c), (d, e, f), (g, h, i) = m
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det) < 1e-18:
        raise MrError("重投影矩阵不可逆")
    return [[(e * i - f * h) / det, (c * h - b * i) / det, (b * f - c * e) / det],
            [(f * g - d * i) / det, (a * i - c * g) / det, (c * d - a * f) / det],
            [(d * h - e * g) / det, (b * g - a * h) / det, (a * e - b * d) / det]]


def _rot(q):
    x, y, z, w = q
    return [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]


def _compose(ra, ta, rb, tb):
    """位姿 A · 位姿 B。"""
    v = _vec(ra, tb)
    return _mul(ra, rb), [v[k] + ta[k] for k in range(3)]


_FLIP = [[1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, -1.0]]     # 头显系（+Y 上、−Z 前）→ 光学约定（+Y 下、+Z 前）


# ---------------------------------------------------------------- 相机目录
def _time_of(rec: Dict) -> int:
    for k in ("sim_time_ns", "t"):
        if k in rec:
            return int(rec[k])
    raise MrError("记录里没有模拟时间（sim_time_ns 或 t）")


class Camera:
    """一个相机目录（b18-mr-model.md §2 的格式）。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            self.calib = json.loads((self.path / "calib.json").read_text())
            cams = [json.loads(ln) for ln in (self.path / "camera.jsonl").read_text().splitlines() if ln.strip()]
            head = [json.loads(ln) for ln in (self.path / "head.jsonl").read_text().splitlines() if ln.strip()]
        except (OSError, ValueError) as e:
            raise MrError("相机目录读不了：%s" % e)
        self.records: Dict[int, List[Dict]] = {}
        for r in cams:
            self.records.setdefault(int(r["camera_id"]), []).append(dict(r, sim_time_ns=_time_of(r)))
        for lst in self.records.values():
            lst.sort(key=lambda r: r["sim_time_ns"])
        self.head = sorted(({"sim_time_ns": _time_of(s), "p": s["p"], "q": s["q"]} for s in head),
                           key=lambda s: s["sim_time_ns"])
        self.plane_m = float(self.calib["plane_m"])
        self._images: Dict[str, Tuple[int, int, bytes]] = {}

    def camera_for(self, eye: int) -> int:
        return eye if len(self.calib["cameras"]) > 1 else 0

    def pick(self, cid: int, t: int) -> Optional[Dict]:
        """这个相机里曝光时刻 ≤ t 的最新一条；没有 → None。"""
        best = None
        for r in self.records.get(cid, []):
            if r["sim_time_ns"] > t:
                break
            best = r
        return best

    def period(self, cid: int) -> int:
        """这台相机的曝光周期：相邻两次曝光的最小间隔（丢帧只会让间隔变大）；不到两条记录 → 0。"""
        ts = [r["sim_time_ns"] for r in self.records.get(cid, [])]
        gaps = [b - a for a, b in zip(ts, ts[1:]) if b > a]
        return min(gaps) if gaps else 0

    def head_at(self, t: int) -> Dict:
        """t 时刻或之前最新的头部样本（不插值）；之前一条都没有 → 原点。"""
        out = {"sim_time_ns": None, "p": [0.0, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]}
        for s in self.head:
            if s["sim_time_ns"] > t:
                break
            out = s
        return out

    def image(self, name: str) -> Tuple[int, int, bytes]:
        if name not in self._images:
            if len(self._images) >= 8:
                self._images.pop(next(iter(self._images)))
            raw = (self.path / name).read_bytes()
            parts = raw.split(None, 4)
            if len(parts) < 5 or parts[0] != b"P6" or parts[3] != b"255":
                raise MrError("%s 不是 8 位的 P6 图像" % name)
            w, h = int(parts[1]), int(parts[2])
            px = raw[len(raw) - w * h * 3:]
            self._images[name] = (w, h, px)
        return self._images[name]

    def inverse_map(self, eye: int, cid: int, rec: Dict, t_display: int) -> Tuple[List[List[float]], Dict, Dict]:
        """(M⁻¹, 眼内参, 相机内参)：眼侧归一化坐标 v → 相机侧 u = M⁻¹·v，M = R + t·nᵀ/d（光学约定）。"""
        e, c = self.calib["eyes"][eye], self.calib["cameras"][cid]
        hd = self.head_at(t_display)
        he = rec.get("pose") or self.head_at(rec["sim_time_ns"])
        ra, ta = _compose(_rot(hd["q"]), list(hd["p"]), _rot(e["pose"]["q"]), list(e["pose"]["p"]))     # 房间 ← 眼（显示时刻）
        ri = _tr(ra)
        ti = [-x for x in _vec(ri, ta)]
        rb, tb = _compose(_rot(he["q"]), list(he["p"]), _rot(c["pose"]["q"]), list(c["pose"]["p"]))     # 房间 ← 相机（曝光时刻）
        rr, tt = _compose(ri, ti, rb, tb)                                                               # 眼 ← 相机
        m = _mul(_mul(_FLIP, rr), _FLIP)
        topt = _vec(_FLIP, tt)
        for k in range(3):
            m[k][2] += topt[k] / self.plane_m
        return _inv(m), e, c


class IndexedCamera(Camera):
    """同一个相机目录，选帧和查头部样本用二分查找（语义和 Camera 相同：曝光时刻 ≤ t 的最新一条；之前没有 → None /
    原点）。只给折返延长过的长目录用（GPU 路线，几万条记录）；默认路径仍用 Camera。"""

    def __init__(self, path: Path):
        super().__init__(path)
        self._times = {cid: [r["sim_time_ns"] for r in lst] for cid, lst in self.records.items()}
        self._head_times = [s["sim_time_ns"] for s in self.head]
        self._periods: Dict[int, int] = {}

    def pick(self, cid: int, t: int) -> Optional[Dict]:
        ts = self._times.get(cid) or []
        i = bisect.bisect_right(ts, t)
        return self.records[cid][i - 1] if i else None

    def period(self, cid: int) -> int:
        if cid not in self._periods:
            self._periods[cid] = Camera.period(self, cid)
        return self._periods[cid]

    def head_at(self, t: int) -> Dict:
        i = bisect.bisect_right(self._head_times, t)
        return self.head[i - 1] if i else {"sim_time_ns": None, "p": [0.0, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]}


def _fold(s: int, lo: int, hi: int) -> int:
    """三角折返：s ≤ hi 原样（第一遍）；之后在 [lo, hi] 之间来回。"""
    if s <= hi:
        return s
    span = hi - lo
    u = (s - lo) % (2 * span)
    return lo + u if u <= span else lo + 2 * span - u


def _read_jsonl(path: Path) -> List[Dict]:
    return [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]


def exposure_slots(src: Path, t0_ns: int, first: int, last: int) -> List[int]:
    """派生之后第 first..last 次曝光（从 0 数）的时刻：减去 t0 之后第一次曝光的时刻 + j × 曝光周期。后端描述用
    camera_drop_range 写要去掉的曝光时，按这个展开成 camera_drop_ns。"""
    recs = _read_jsonl(Path(src) / "camera.jsonl")
    if not recs:
        raise MrError("相机目录 %s 没有记录" % src)
    cid = min(int(r["camera_id"]) for r in recs)
    ts = sorted({_time_of(r) for r in recs if int(r["camera_id"]) == cid})
    gaps = [b - a for a, b in zip(ts, ts[1:]) if b > a]
    after = [t - t0_ns for t in ts if t >= t0_ns]
    if not gaps or not after:
        raise MrError("相机目录 %s 算不出曝光周期或 t0 之后没有曝光" % src)
    return [after[0] + j * min(gaps) for j in range(first, last + 1)]


def _derive_folded(src: Path, dst: Path, t0_ns: int, drop_ns: Sequence[int], span_ns: int) -> Dict:
    """derive_camera_dir(fold=True)：模拟器渲染的一段只有十几秒，GPU 路线要几百秒的相机时间。派生目录的曝光时刻
    排在 τ_j = τ_0 + j × P（P = 曝光周期，τ_0 = 减去 t0 之后的第一次曝光），第 j 条取来源里时刻 fold(t0 + τ_j) 的
    那一条（图像和曝光位姿照抄，时刻写 τ_j）。fold 是三角折返，轴在第一次用到的曝光之后半个周期和最后一次曝光之后
    半个周期：P 是显示帧间隔的整数倍，折返之后曝光和头部样本都还落在来源的网格上，每个时刻都有来源记录可取。
    第一遍（折返之前）和不折返的派生完全相同；相机帧号从第一遍的最后一条往后按相机数递增（唯一、递增）。
    头部样本同样按来源的间隔排、同样折返。去掉的曝光按派生之后的时刻算，同一张图像只拷一次。"""
    if dst.exists():
        shutil.rmtree(str(dst))
    dst.mkdir(parents=True)
    shutil.copy2(str(src / "calib.json"), str(dst / "calib.json"))
    by_cam: Dict[int, Dict[int, Dict]] = {}
    for r in _read_jsonl(src / "camera.jsonl"):
        by_cam.setdefault(int(r["camera_id"]), {})[_time_of(r)] = r
    heads = {_time_of(s): s for s in _read_jsonl(src / "head.jsonl")}
    if not by_cam or not heads:
        raise MrError("相机目录 %s 没有记录" % src)
    cids = sorted(by_cam)
    ts = sorted(by_cam[cids[0]])
    gaps = [b - a for a, b in zip(ts, ts[1:]) if b > a]
    hts = sorted(heads)
    hgaps = [b - a for a, b in zip(hts, hts[1:]) if b > a]
    after = [t for t in ts if t >= t0_ns]
    hafter = [t for t in hts if t >= t0_ns]
    if not gaps or not hgaps or not after or not hafter:
        raise MrError("相机目录 %s 在 t0 之后没有可折返的记录" % src)
    period, hstep = min(gaps), min(hgaps)
    if period % 2 or (period // 2) % hstep:
        raise MrError("曝光周期 %d ns 的一半不是头部样本间隔 %d ns 的整数倍：折返之后头部样本不在来源的网格上" % (period, hstep))
    lo, hi = after[0] + period // 2, ts[-1] + period // 2
    if hi <= lo:
        raise MrError("相机目录 %s 太短，折返不了" % src)
    drop = set(int(x) for x in drop_ns)
    kept, dropped = [], []
    last_cf: Dict[int, int] = {}
    j_end = None
    j = 0
    while after[0] - t0_ns + j * period < span_ns:
        tau = after[0] - t0_ns + j * period
        s = _fold(after[0] + j * period, lo, hi)
        if s != after[0] + j * period and j_end is None:
            j_end = j - 1
        for cid in cids:
            r = by_cam[cid].get(s)
            if r is None:
                raise MrError("折返之后的时刻 %d ns 在相机 %d 的记录里没有" % (s, cid))
            r = dict(r)
            r.pop("t", None)
            r["sim_time_ns"] = tau
            if j_end is None:
                last_cf[cid] = int(r["cam_frame"])
            else:
                r["cam_frame"] = last_cf[cid] + (j - j_end) * len(cids)
            (dropped if tau in drop else kept).append(r)
        j += 1
    hs = []
    n = 0
    while hafter[0] - t0_ns + n * hstep < span_ns:
        s = _fold(hafter[0] + n * hstep, lo, hi)
        h = heads.get(s)
        if h is None:
            raise MrError("折返之后的时刻 %d ns 没有头部样本" % s)
        hs.append({"sim_time_ns": hafter[0] - t0_ns + n * hstep, "p": h["p"], "q": h["q"]})
        n += 1
    if not kept or not hs:
        raise MrError("相机目录 %s 在 [%d, %d) 这一段没有记录" % (src, t0_ns, t0_ns + span_ns))
    digest = hashlib.sha256()
    copied = set()
    for r in kept:
        if r["image"] in copied:
            continue
        copied.add(r["image"])
        data = (src / r["image"]).read_bytes()
        digest.update(r["image"].encode() + b"\0" + hashlib.sha256(data).digest())
        (dst / r["image"]).write_bytes(data)
    (dst / "camera.jsonl").write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in kept))
    (dst / "head.jsonl").write_text("".join(json.dumps(s, separators=(",", ":")) + "\n" for s in hs))
    info = {"source": str(src.name), "source_calib_sha256": hashlib.sha256((src / "calib.json").read_bytes()).hexdigest(),
            "source_head_jsonl_sha256": hashlib.sha256((src / "head.jsonl").read_bytes()).hexdigest(),
            "source_camera_jsonl_sha256": hashlib.sha256((src / "camera.jsonl").read_bytes()).hexdigest(),
            "images_sha256": digest.hexdigest(), "t0_ns": t0_ns, "span_ns": span_ns, "dropped_exposures_ns": sorted(drop),
            "dropped_cam_frames": [r["cam_frame"] for r in dropped], "records": len(kept), "head": len(hs),
            "images": len(copied), "fold": True, "fold_axes_ns": [lo, hi], "fold_period_ns": period,
            "fold_first_turn_ns": hi - t0_ns,
            "note": "从模拟器渲染的相机目录派生（psl displaytest 的 GPU 路线、交互模拟器）：时间整体减去 t0，来源的时间在"
                    "两条轴之间来回折返，延长到 span_ns；去掉的曝光用来造相机断流。折返处头部的运动反向，是合成的测试数据"}
    (dst / "derived.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    return info


def derive_camera_dir(src: Path, dst: Path, t0_ns: int, drop_ns: Sequence[int], span_ns: int, fold: bool = False) -> Dict:
    """从模拟器渲染的相机目录派生测试用的一份：只取 [t0, t0 + span) 这一段并把时间减去 t0（让头部从第一帧起就在动），
    再去掉曝光时刻（减去 t0 之后）在 drop_ns 里的记录（造一段相机断流）。图像文件原样拷贝，相机帧号不改。
    fold：来源不够长时折返延长（只有 GPU 路线用，见 _derive_folded）。"""
    if fold:
        return _derive_folded(Path(src), Path(dst), t0_ns, drop_ns, span_ns)
    src, dst = Path(src), Path(dst)
    if dst.exists():
        shutil.rmtree(str(dst))
    dst.mkdir(parents=True)
    shutil.copy2(str(src / "calib.json"), str(dst / "calib.json"))
    kept, dropped = [], []
    for ln in (src / "camera.jsonl").read_text().splitlines():
        if not ln.strip():
            continue
        r = json.loads(ln)
        t = _time_of(r) - t0_ns
        if not 0 <= t < span_ns:
            continue
        r.pop("t", None)
        r["sim_time_ns"] = t
        (dropped if t in drop_ns else kept).append(r)
    heads = []
    for ln in (src / "head.jsonl").read_text().splitlines():
        if not ln.strip():
            continue
        s = json.loads(ln)
        t = _time_of(s) - t0_ns
        if 0 <= t < span_ns:
            heads.append({"sim_time_ns": t, "p": s["p"], "q": s["q"]})
    if not kept or not heads:
        raise MrError("相机目录 %s 在 [%d, %d) 这一段没有记录" % (src, t0_ns, t0_ns + span_ns))
    digest = hashlib.sha256()                     # 用到的图像的摘要：模拟器那边随时会重新渲染这个目录，记下这次用的是什么
    for r in kept:
        data = (src / r["image"]).read_bytes()
        digest.update(r["image"].encode() + b"\0" + hashlib.sha256(data).digest())
        (dst / r["image"]).write_bytes(data)
    (dst / "camera.jsonl").write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in kept))
    (dst / "head.jsonl").write_text("".join(json.dumps(s, separators=(",", ":")) + "\n" for s in heads))
    info = {"source": str(src.name), "source_calib_sha256": hashlib.sha256((src / "calib.json").read_bytes()).hexdigest(),
            "source_head_jsonl_sha256": hashlib.sha256((src / "head.jsonl").read_bytes()).hexdigest(),
            "source_camera_jsonl_sha256": hashlib.sha256((src / "camera.jsonl").read_bytes()).hexdigest(),
            "images_sha256": digest.hexdigest(), "t0_ns": t0_ns, "span_ns": span_ns, "dropped_exposures_ns": sorted(set(drop_ns)),
            "dropped_cam_frames": [r["cam_frame"] for r in dropped], "records": len(kept), "head": len(heads),
            "note": "由 psl displaytest 从模拟器渲染的相机目录派生：时间整体减去 t0，去掉的曝光用来造相机断流"}
    (dst / "derived.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    return info


# ---------------------------------------------------------------- 时钟、选帧和断流的预期
def timeline(events: Sequence[Dict], cam: Camera, hz: int = 72, stall: int = 3) -> List[Dict]:
    """按模型收到帧和 hook 的先后（events：{"kind": "frame", "seq", "frame_no"} | {"kind": "hz", "hz"} |
    {"kind": "svc-reset"}）推出每个显示帧的预期：显示时刻、每只眼该用的相机帧、是否断流。stall = 门限（曝光周期数，
    0 = 永不断流）。"""
    out: List[Dict] = []
    t, last, rebase = -1, -1, False
    fresh = lambda: {e: {"cam_frame": None, "cur_t": None, "no_new": 0, "stalled": False} for e in "LR"}     # noqa: E731
    state = fresh()
    for ev in events:
        if ev["kind"] == "hz":
            hz, rebase = int(ev["hz"]), True
            continue
        if ev["kind"] == "svc-reset":
            t, last, rebase = -1, -1, False
            state = fresh()
            continue
        n, iv = ev["frame_no"], INTERVAL_NS[hz]
        if t < 0:
            t = (n - 1) * iv if n >= 1 else 0
        elif rebase or n < 1 or n <= last:
            t += iv
            rebase = False
        else:
            t += (n - last) * iv
        last = n
        frame = {"seq": ev["seq"], "frame_no": n, "t": t, "hz": hz, "eyes": {}}
        for i, e in enumerate("LR"):
            cid = cam.camera_for(i)
            rec = cam.pick(cid, t)
            st = state[e]
            new = rec is not None and rec["cam_frame"] != st["cam_frame"]
            recovered = False
            if new:
                recovered = st["stalled"]
                st.update(cam_frame=rec["cam_frame"], cur_t=rec["sim_time_ns"], no_new=0, stalled=False)
            else:
                st["no_new"] += 1
                period = cam.period(cid)
                if stall <= 0:
                    pass
                elif period and st["cur_t"] is not None:
                    if t - st["cur_t"] >= stall * period:
                        st["stalled"] = True
                elif st["no_new"] >= stall:       # 算不出周期（只有一条记录），或者手里还没有相机帧：退回数显示帧
                    st["stalled"] = True
            frame["eyes"][e] = {"camera": cid, "cam_frame": rec["cam_frame"] if rec else None,
                                "expose": rec["sim_time_ns"] if rec else None, "image": rec["image"] if rec else None,
                                "new": new, "no_new": st["no_new"], "stalled": st["stalled"], "recovered": recovered,
                                "head_time": cam.head_at(t)["sim_time_ns"]}
        out.append(frame)
    return out


def stall_schedule(cam: Camera, hz: int = 72, stall: int = 3, upto: int = 2000) -> Tuple[Optional[int], Optional[int],
                                                                                        Optional[int], Optional[int]]:
    """按相机目录，帧号 1..upto 连续到来时第一次断流和随后恢复的 (帧号, 显示时刻)：(断流帧号, 断流时刻, 恢复帧号,
    恢复时刻)，推不到的是 None。时钟跟着帧号走，所以中间缺几个帧号也是这两个时刻：模型实际收到的第一个 ≥ 断流帧号
    的帧判断流，第一个 ≥ 恢复帧号的帧恢复。"""
    tl = timeline([{"kind": "frame", "seq": n, "frame_no": n} for n in range(1, upto + 1)], cam, hz, stall)
    st = next((f for f in tl if any(e["stalled"] for e in f["eyes"].values())), None)
    rc = next((f for f in tl if st and f["seq"] > st["seq"] and any(e["recovered"] for e in f["eyes"].values())), None)
    return (st["frame_no"] if st else None, st["t"] if st else None, rc["frame_no"] if rc else None, rc["t"] if rc else None)


def _gap_horizon(cam: Camera, stall: int) -> int:
    """相机目录里最后一段断流（相邻两次曝光的间隔大于周期）结束之后再过 stall + 1 个周期的时刻；没有断流 → 0。"""
    out = 0
    for cid, lst in cam.records.items():
        p = cam.period(cid)
        ts = [r["sim_time_ns"] for r in lst]
        for a, b in zip(ts, ts[1:]):
            if p and b - a > p:
                out = max(out, b + (stall + 1) * p)
    return out


def svc_reset_safe_from(cam: Camera, events: Sequence[Dict], hz: int, stall: int = 3, margin: int = 0) -> int:
    """显示服务复位会把时钟重新锚到 (下一帧的帧号 − 1) × 当时的间隔：帧号小时会锚回相机目录的断流段里，模型再判一次
    断流。返回最小的“当前帧号”C（不小于 events 里最新的帧号），使得 [复位, 帧 C+1, C+2, …] 一直推到相机目录最后一段
    断流结束之后都不判断流；再加 margin。hz = 复位时的刷新率。"""
    iv = INTERVAL_NS[hz]
    horizon = _gap_horizon(cam, stall)
    cur = max([int(e["frame_no"]) for e in events if e.get("kind") == "frame"] or [0])

    def safe(c: int) -> bool:
        n_end = max(c + stall + 2, horizon // iv + 2)
        evs = [{"kind": "svc-reset"}] + [{"kind": "frame", "seq": n, "frame_no": n} for n in range(c + 1, n_end + 1)]
        return not any(e["stalled"] for f in timeline(evs, cam, hz, stall) for e in f["eyes"].values())

    lo, hi = cur, max(cur, horizon // iv + 1)
    if safe(lo):
        return lo + margin
    if not safe(hi):
        raise MrError("显示服务复位之后怎样都会再断流（相机目录到帧号 %d 还有断流）" % hi)
    while hi - lo > 1:                            # safe(lo) 假、safe(hi) 真
        mid = (lo + hi) // 2
        if safe(mid):
            hi = mid
        else:
            lo = mid
    return hi + margin


# ---------------------------------------------------------------- 屏端处理：Gamma
SCREEN_STAGES = ("chroma", "uniformity", "gamma", "tonemap", "lut3d")
_NOTE = "由公式生成的测试表（psl displaytest），不是原厂或个体标定数据"


def screen_table(stage: str) -> Dict:
    """每一级一张能手算的非直通表（b18-mr-model.md §3 的测试表，按那里写的公式再生成一遍）。"""
    if stage == "chroma":            # 红通道以面板中心放大 2 倍，绿蓝不动
        return {"kind": "chroma", "note": _NOTE, "scale": [2.0, 1.0, 1.0], "centre": [0.5, 0.5]}
    if stage == "uniformity":        # 2×2 网格：左上不变、右上减半、左下加倍（会夹到 255）、右下不变
        return {"kind": "uniformity", "note": _NOTE, "cols": 2, "rows": 2, "gain_q8": [256, 128, 512, 256]}
    if stage == "gamma":             # 红 255 − v，绿 v，蓝 v / 2
        return {"kind": "gamma", "note": _NOTE, "size": 256,
                "table": [[255 - v for v in range(256)], list(range(256)), [v // 2 for v in range(256)]]}
    if stage == "tonemap":           # 亮度减半：curve[y] = y / 2
        return {"kind": "tonemap", "note": _NOTE, "size": 256, "table": [v // 2 for v in range(256)]}
    if stage == "lut3d":             # (r, g, b) → (b, g, r)，16³，r 变化最快；步长正好 17，插值对每个输入都精确
        n = 16
        return {"kind": "lut3d", "note": _NOTE, "size": n,
                "table": [[b * 17, g * 17, r * 17] for b in range(n) for g in range(n) for r in range(n)]}
    raise MrError("没有屏端处理这一级：%r" % stage)


def gamma_table() -> Dict:
    return screen_table("gamma")


def _clamp(v: int) -> int:
    return 0 if v < 0 else 255 if v > 255 else v


def screen_point(stage: str, tab: Dict, rgb: Sequence[int], x: int, y: int, w: int, h: int) -> List[int]:
    """逐点的四级（uniformity / gamma / tonemap / lut3d）在面板像素 (x, y) 上的结果。chroma 是几何级，不在这里。"""
    r, g, b = rgb
    if stage == "uniformity":
        gain = tab["gain_q8"][min(y * tab["rows"] // h, tab["rows"] - 1) * tab["cols"] + min(x * tab["cols"] // w, tab["cols"] - 1)]
        return [_clamp((v * gain + 128) // 256) for v in rgb]
    if stage == "gamma":
        return [tab["table"][i][rgb[i]] for i in range(3)]
    if stage == "tonemap":
        yv = min(255, (77 * r + 150 * g + 29 * b) // 256)
        t = tab["table"][yv]
        return [t, t, t] if yv == 0 else [_clamp((v * t + yv // 2) // yv) for v in rgb]
    if stage == "lut3d":
        n = tab["size"]
        idx, frac = [], []
        for v in rgb:                             # 位置 v × (n − 1) / 255：整数部分和 255 分之几
            idx.append(min(v * (n - 1) // 255, n - 2))
            frac.append(v * (n - 1) - idx[-1] * 255)
        out = [0, 0, 0]
        for db in (0, 1):
            for dg in (0, 1):
                for dr in (0, 1):
                    wgt = ((frac[0] if dr else 255 - frac[0]) * (frac[1] if dg else 255 - frac[1])
                           * (frac[2] if db else 255 - frac[2]))
                    ent = tab["table"][(idx[0] + dr) + (idx[1] + dg) * n + (idx[2] + db) * n * n]
                    for i in range(3):
                        out[i] += wgt * ent[i]
        den = 255 ** 3
        return [_clamp((v + den // 2) // den) for v in out]
    raise MrError("不是逐点的屏端处理：%r" % stage)


# ---------------------------------------------------------------- 比较
def _stats() -> Dict:
    return {"samples": 0, "bad": 0, "max_abs": 0, "neighbour": 0, "first_bad": None}


def sample_rows(name: str, w: int, h: int) -> Iterator[Tuple[int, range]]:
    """先查原网格。多图层每个 8×8 块再取一点，横坐标偏移由块行决定，纵坐标偏移由块列决定。"""
    for y in range(OFFSET, h, STEP):
        yield y, range(OFFSET, w, STEP)
    if name == "mrquads":
        for y in range(h):
            dx = (y // STEP) % STEP
            dy = y % STEP
            if dx == dy == OFFSET:  # 已在原网格
                continue
            yield y, range(dy * STEP + dx, w, STEP * STEP)


def check_carrier(px: bytes, w: int, h: int, eye_w: int, name: str = "mr") -> Dict:
    """链路帧（双倍宽）对图案定义：左半是乘过 Alpha 的颜色，右半三个通道都是 Alpha。按三类区域统计；
    另查帧号标记带的位置右半是 255。返回 {区域: {samples, bad, max_abs, first_bad}, "band_alpha_bad": n}。"""
    if w % 2 or (w // 2) % eye_w:
        raise MrError("链路帧宽 %d 不是双倍宽的 %d 的整数倍" % (w, eye_w))
    half = w // 2
    out = {r: _stats() for r in REGIONS}
    limit = Q_LSB + (LAYER_EXTRA if name == "mrquads" else 0)
    for eye in range(half // eye_w):
        for y, xs in sample_rows(name, eye_w, h):
            row = y * w * 3
            for x in xs:
                if eye == 0 and y < 8 and x < 512:          # 帧号标记带
                    continue
                val = link_value(name, eye_w, h, eye, x, y)
                if val is None:
                    continue
                want, alpha = val
                st = out[region_of(alpha)]
                st["samples"] += 1
                p = row + (eye * eye_w + x) * 3
                q = p + half * 3
                d = max(abs(px[p] - want[0]), abs(px[p + 1] - want[1]), abs(px[p + 2] - want[2]),
                        abs(px[q] - alpha), abs(px[q + 1] - alpha), abs(px[q + 2] - alpha))
                if d > st["max_abs"]:
                    st["max_abs"] = d
                if d > limit:
                    st["bad"] += 1
                    if st["first_bad"] is None:
                        st["first_bad"] = {"eye": "LR"[eye], "x": x, "y": y, "rgb": list(px[p:p + 3]),
                                           "alpha": list(px[q:q + 3]), "want_rgb": list(want), "want_alpha": alpha,
                                           "limit": limit}
    band = sum(1 for y in (1, 4, 6) for x in range(4, 512, 16)
               if min(px[(y * w + half + x) * 3:(y * w + half + x) * 3 + 3]) != 255)
    out["band_alpha_bad"] = band
    return out


def _panel_point(zones, link: int) -> int:
    for o0, o1, i0, i1, _k in zones:
        if i0 <= link < i1:
            return o0 + (link - i0) * (o1 - o0) // (i1 - i0)
    return zones[-1][1]


def check_carrier_dpu(px: bytes, w: int, h: int, zx, zy) -> Dict:
    """DPU 的 MR 链路帧（8320×2176）对图案定义：每眼是按分区 zx、zy（[(面板起, 面板止, 链路起, 链路止, 倍数)…]）压缩过、
    顺时针转了 90° 的图；图案的边都在 32 的倍数上，压缩的块里颜色不变，所以链路像素的期望值就是它那一块的图案值。
    右半是按同一组分区压缩的 Alpha。元数据行（首行每眼前 1376 列）和帧号标记带（左下角 512×8）的位置右半要是 255。"""
    half, eye_w = w // 2, w // 4
    pw, ph = zx[-1][1], zy[-1][1]
    out = {r: _stats() for r in REGIONS}
    for eye in (0, 1):
        for y in range(OFFSET, h, STEP):
            row = y * w * 3
            Y = _panel_point(zy, y)
            for x in range(OFFSET, eye_w, STEP):
                if eye == 0 and y >= h - 8 and x < 512:
                    continue
                X = _panel_point(zx, x)
                rgba = pattern(ph, pw, eye, Y, pw - 1 - X)
                st = out[region_of(rgba[3])]
                st["samples"] += 1
                p = row + (eye * eye_w + x) * 3
                q = p + half * 3
                want = premultiplied(rgba)
                d = max(abs(px[p] - want[0]), abs(px[p + 1] - want[1]), abs(px[p + 2] - want[2]),
                        abs(px[q] - rgba[3]), abs(px[q + 1] - rgba[3]), abs(px[q + 2] - rgba[3]))
                if d > st["max_abs"]:
                    st["max_abs"] = d
                if d > Q_LSB:
                    st["bad"] += 1
                    if st["first_bad"] is None:
                        st["first_bad"] = {"eye": "LR"[eye], "x": x, "y": y, "rgb": list(px[p:p + 3]),
                                           "alpha": list(px[q:q + 3]), "want_rgb": list(want), "want_alpha": rgba[3]}
    spots = [(half + x, y) for y in (h - 7, h - 4, h - 2) for x in range(4, 512, 16)] \
        + [(half + e * eye_w + x, 0) for e in (0, 1) for x in range(4, 1376, 24)]
    out["band_alpha_bad"] = sum(1 for x, y in spots if min(px[(y * w + x) * 3:(y * w + x) * 3 + 3]) != 255)
    return out


def check_panel(px: bytes, w: int, h: int, eye: int, cam: Camera, expect: Dict, t_display: int, top_rows: int = 16,
                screen: Optional[Tuple[str, Dict]] = None, rot: str = "none", skip_bottom: int = 0,
                name: str = "mr") -> Dict:
    """一块面板的输出对期望值：期望 = 混合(图案定义里的图形和 Alpha, 重投影后的相机帧)，再过一级屏端处理（给了的话）。
    expect 是 timeline() 里这只眼的那一项（用哪一条相机记录）。rot = 眼图在面板上的旋转（Bypass 是 none，DPU 是
    right：图像的左上角到面板的右上角）。按三类区域统计抽样点：
    {区域: {samples, bad, max_abs, neighbour（靠相邻相机像素才对上的点数）, first_bad}}。"""
    out = {r: _stats() for r in REGIONS}
    img = None
    if expect.get("image"):
        rec = next(r for r in cam.records[expect["camera"]] if r["cam_frame"] == expect["cam_frame"])
        minv, e, c = cam.inverse_map(eye, expect["camera"], rec, t_display)
        cw, ch, img = cam.image(expect["image"])
        sx, sy = e["w"] / w, e["h"] / h
    aw, ah = (h, w) if rot == "right" else (w, h)
    stage, tab = screen if screen else (None, None)
    if stage == "chroma":
        ccx, ccy = tab["centre"][0] * w, tab["centre"][1] * h

    limits = limits_for(name)

    def pre(x: int, y: int, dx: int, dy: int) -> Optional[Tuple[List[int], int, bool]]:
        """屏端处理之前 (x, y) 应有的颜色；相机取样位置偏 (dx, dy) 个相机像素。返回 (颜色, Alpha, 用没用到相机)；
        None = 这个点不比。"""
        val = link_value(name, aw, ah, eye, y, ah - 1 - x) if rot == "right" else link_value(name, aw, ah, eye, x, y)
        if val is None:
            return None
        g, a = val
        if a == 255 or img is None:
            return list(g), a, False
        vx, vy = ((x + 0.5) * sx - e["cx"]) / e["fx"], ((y + 0.5) * sy - e["cy"]) / e["fy"]
        u0, u1, u2 = (minv[k][0] * vx + minv[k][1] * vy + minv[k][2] for k in range(3))
        col = (0, 0, 0)
        if u2 > 1e-9:
            ux = math.floor(c["fx"] * (u0 / u2) + c["cx"]) + dx
            uy = math.floor(c["fy"] * (u1 / u2) + c["cy"]) + dy
            if 0 <= ux < cw and 0 <= uy < ch:
                col = img[(uy * cw + ux) * 3:(uy * cw + ux) * 3 + 3]
        return [blend(g[i], a, col[i]) for i in range(3)], a, True

    nb = [(0, 0)] + [(dx, dy) for dy in range(-CAM_NEIGHBOUR, CAM_NEIGHBOUR + 1)
                     for dx in range(-CAM_NEIGHBOUR, CAM_NEIGHBOUR + 1) if (dx, dy) != (0, 0)]
    for y, xs in sample_rows(name, w, h - skip_bottom):
        if y < top_rows:
            continue
        row = y * w * 3
        for x in xs:
            got = px[row + x * 3:row + x * 3 + 3]
            best = None
            for k, (dx, dy) in enumerate(nb):
                val = pre(x, y, dx, dy)
                if val is None:
                    break
                want, a, used = val
                if stage == "chroma":             # 几何级：每个通道从自己的位置取样，落在面板外的是 0
                    want = []
                    for i in range(3):
                        ix = math.floor(ccx + (x + 0.5 - ccx) / tab["scale"][i])
                        iy = math.floor(ccy + (y + 0.5 - ccy) / tab["scale"][i])
                        if 0 <= ix < w and 0 <= iy < h:
                            v, _, u = pre(ix, iy, dx, dy) or ([0, 0, 0], 0, False)
                            used = used or u
                            want.append(v[i])
                        else:
                            want.append(0)
                elif stage:
                    want = screen_point(stage, tab, want, x, y, w, h)
                region = region_of(a)
                d = max(abs(got[0] - want[0]), abs(got[1] - want[1]), abs(got[2] - want[2]))
                if best is None or d < best[0]:
                    best = (d, k, want)
                if d <= limits[region] or not used:
                    break
            if best is None:
                continue
            d, k, want = best
            st = out[region]
            st["samples"] += 1
            if d > st["max_abs"]:
                st["max_abs"] = d
            if d > limits[region]:
                st["bad"] += 1
                if st["first_bad"] is None:
                    st["first_bad"] = {"x": x, "y": y, "got": list(got), "want": list(want), "limit": limits[region]}
            elif k:
                st["neighbour"] += 1
    return out


def worst(per_frame: Sequence[Dict], limits: Optional[Dict[str, int]] = None) -> Dict:
    """多帧的统计合成一份：各区域取最坏的。"""
    out: Dict = {}
    for r in REGIONS:
        rows = [f[r] for f in per_frame if f and r in f]
        if rows:
            out[r] = {"frames": len(rows), "samples": rows[0]["samples"], "bad": sum(x["bad"] for x in rows),
                      "max_abs": max(x["max_abs"] for x in rows), "neighbour": max(x.get("neighbour", 0) for x in rows),
                      "limit": (limits or LIMITS)[r], "first_bad": next((x["first_bad"] for x in rows if x["first_bad"]), None)}
    return out
