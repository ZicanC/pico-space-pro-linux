"""MR 透视（里程碑 M3，实验格式）：开发工具自己的那一份——测试图案的定义、相机帧的选取和重投影、混合公式、
虚拟时钟和断流的预期、屏端 Gamma 表。psl displaytest --link mr 用它算**期望值**。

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
  断流      同上：一只眼连续 N 个显示帧没有新的相机帧（没有可用记录，或选到的还是上一条）算断流，新帧到来解除。断流期间
            “保持最后一帧相机画面”：判定断流的那一帧仍按当时的显示位姿重投影，之后各帧保持的是那一帧的相机画面
            （不再跟着位姿变）。后半句文档没有写到这么细，是对着模型的输出定下来的，写在这里并报给 Stage B。

容差（跑之前写定，见 DESIGN.md §7.4，不随结果调整）：
  * 取样位置：相机像素允许差 1（CAM_NEIGHBOUR）——两份实现在取整边界上可能落到相邻的像素。
  * 灰阶：全透明区和全不透明区 Q_LSB = 2（同 M2 的量化余量）；半透明区 HALF_LIMIT = 4（图形的余量 2 + Alpha 的余量 2
    乘上最多 255/255 的相机值）。
  * 判据只有“超过上限的抽样点 0 个”。抽样：每眼按步长 STEP = 8、偏移 4 取点（区域的边界都在 64 的倍数上，取不到边界上）。

格式称“实验格式”：Alpha 载体、混合、标定、重投影、屏端处理、断流判定都没有原厂证据。
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

INTERVAL_NS = {72: 13888889, 90: 11111111}
Q_LSB = 2
HALF_LIMIT = 4
CAM_NEIGHBOUR = 1
STEP = 8
OFFSET = 4
REGIONS = ("transparent", "half", "opaque")
REGION_TITLES = {"transparent": "全透明（相机画面）", "half": "半透明（按公式混合）", "opaque": "全不透明（图形）"}
LIMITS = {"transparent": Q_LSB, "half": HALF_LIMIT, "opaque": Q_LSB}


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


def region_of(alpha: int) -> str:
    return "transparent" if alpha == 0 else ("opaque" if alpha == 255 else "half")


def premultiplied(rgba: Sequence[int]) -> Tuple[int, int, int]:
    """链路帧左半的值：编码值 × Alpha（四舍五入）。"""
    a = rgba[3]
    return tuple((c * a + 127) // 255 for c in rgba[:3])


def blend(g: int, a: int, c: int) -> int:
    return min(255, g + ((255 - a) * c + 127) // 255)


def link_content(px: bytes, w: int, h: int, eye_w: int) -> Optional[str]:
    """双倍宽链路帧左半里两只眼各是什么画面：看虚拟窗口里的颜色（左眼青、右眼黄）。"LR" = 正常，"RL" = 对调了，
    None = 不是这张图案（例如还没有应用在画的清屏帧）。"""
    half = w // 2
    out = ""
    for i in range(half // eye_w):
        X0, X1 = _snap(eye_w * 2 // 16), _snap(eye_w * 10 // 16)
        Y0, Y1 = _snap(h * 3 // 16), _snap(h * 9 // 16)
        n = {"L": 0, "R": 0}
        for fy in (0.55, 0.7, 0.85):
            for fx in (0.2, 0.5, 0.8):
                x, y = i * eye_w + int(X0 + (X1 - X0) * fx), int(Y0 + (Y1 - Y0) * fy)
                r, g, b = px[(y * w + x) * 3:(y * w + x) * 3 + 3]
                if r < 40 and g > 215 and b > 215:
                    n["L"] += 1
                elif r > 215 and g > 215 and b < 40:
                    n["R"] += 1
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


def derive_camera_dir(src: Path, dst: Path, t0_ns: int, drop_ns: Sequence[int], span_ns: int) -> Dict:
    """从模拟器渲染的相机目录派生测试用的一份：只取 [t0, t0 + span) 这一段并把时间减去 t0（让头部从第一帧起就在动），
    再去掉曝光时刻（减去 t0 之后）在 drop_ns 里的记录（造一段相机断流）。图像文件原样拷贝，相机帧号不改。"""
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
            "source_camera_jsonl_sha256": hashlib.sha256((src / "camera.jsonl").read_bytes()).hexdigest(),
            "images_sha256": digest.hexdigest(), "t0_ns": t0_ns, "span_ns": span_ns, "dropped_exposures_ns": sorted(set(drop_ns)),
            "dropped_cam_frames": [r["cam_frame"] for r in dropped], "records": len(kept), "head": len(heads),
            "note": "由 psl displaytest 从模拟器渲染的相机目录派生：时间整体减去 t0，去掉的曝光用来造相机断流"}
    (dst / "derived.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n")
    return info


# ---------------------------------------------------------------- 时钟、选帧和断流的预期
def timeline(events: Sequence[Dict], cam: Camera, hz: int = 72, stall: int = 5) -> List[Dict]:
    """按模型收到帧和 hook 的先后（events：{"kind": "frame", "seq", "frame_no"} | {"kind": "hz", "hz"} |
    {"kind": "svc-reset"}）推出每个显示帧的预期：显示时刻、每只眼该用的相机帧、连续没有新帧的帧数、是否断流。"""
    out: List[Dict] = []
    t, last, rebase = -1, -1, False
    fresh = lambda: {e: {"cam_frame": None, "no_new": 0, "stalled": False, "hold_t": None} for e in "LR"}     # noqa: E731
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
                st.update(cam_frame=rec["cam_frame"], no_new=0, stalled=False, hold_t=None)
            else:
                st["no_new"] += 1
                if stall > 0 and st["no_new"] >= stall and not st["stalled"]:
                    st.update(stalled=True, hold_t=t)       # 判定断流的这一帧还按当前位姿重投影；之后保持的是这一帧的相机画面
            frame["eyes"][e] = {"camera": cid, "cam_frame": rec["cam_frame"] if rec else None,
                                "expose": rec["sim_time_ns"] if rec else None, "image": rec["image"] if rec else None,
                                "new": new, "no_new": st["no_new"], "stalled": st["stalled"], "recovered": recovered,
                                "hold_t": st["hold_t"],
                                "head_time": cam.head_at(t)["sim_time_ns"]}
        out.append(frame)
    return out


# ---------------------------------------------------------------- 屏端处理：Gamma
def gamma_table() -> Dict:
    """一张能手算的非直通 Gamma 表（b18-mr-model.md §3 的测试表）：红 255 − v，绿 v，蓝 v / 2。由公式生成，不是标定数据。"""
    return {"kind": "gamma", "note": "由公式生成的测试表（psl displaytest），不是原厂或个体标定数据", "size": 256,
            "table": [[255 - v for v in range(256)], list(range(256)), [v // 2 for v in range(256)]]}


# ---------------------------------------------------------------- 比较
def _stats() -> Dict:
    return {"samples": 0, "bad": 0, "max_abs": 0, "neighbour": 0, "first_bad": None}


def check_carrier(px: bytes, w: int, h: int, eye_w: int) -> Dict:
    """链路帧（双倍宽）对图案定义：左半是乘过 Alpha 的颜色，右半三个通道都是 Alpha。按三类区域统计；
    另查帧号标记带的位置右半是 255。返回 {区域: {samples, bad, max_abs, first_bad}, "band_alpha_bad": n}。"""
    if w % 2 or (w // 2) % eye_w:
        raise MrError("链路帧宽 %d 不是双倍宽的 %d 的整数倍" % (w, eye_w))
    half = w // 2
    out = {r: _stats() for r in REGIONS}
    for eye in range(half // eye_w):
        for y in range(OFFSET, h, STEP):
            row = y * w * 3
            for x in range(OFFSET, eye_w, STEP):
                if eye == 0 and y < 8 and x < 512:          # 帧号标记带
                    continue
                rgba = pattern(eye_w, h, eye, x, y)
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
    band = sum(1 for y in (1, 4, 6) for x in range(4, 512, 16)
               if min(px[(y * w + half + x) * 3:(y * w + half + x) * 3 + 3]) != 255)
    out["band_alpha_bad"] = band
    return out


def check_panel(px: bytes, w: int, h: int, eye: int, cam: Camera, expect: Dict, t_display: int, top_rows: int = 16,
                gamma: Optional[Sequence[Sequence[int]]] = None) -> Dict:
    """一块面板的输出对期望值：期望 = 混合(图案定义里的图形和 Alpha, 重投影后的相机帧)，再过 Gamma 表（给了的话）。
    expect 是 timeline() 里这只眼的那一项（用哪一条相机记录）。按三类区域统计抽样点：
    {区域: {samples, bad, max_abs, neighbour（靠相邻相机像素才对上的点数）, first_bad}}。"""
    out = {r: _stats() for r in REGIONS}
    img = None
    if expect.get("image"):
        rec = next(r for r in cam.records[expect["camera"]] if r["cam_frame"] == expect["cam_frame"])
        # 断流期间保持的是判定断流那一帧的相机画面：按那一帧的显示时刻重投影，不跟着后面的位姿变
        t_map = expect["hold_t"] if expect.get("hold_t") is not None else t_display
        minv, e, c = cam.inverse_map(eye, expect["camera"], rec, t_map)
        cw, ch, img = cam.image(expect["image"])
        sx, sy = e["w"] / w, e["h"] / h
    nb = [(0, 0)] + [(dx, dy) for dy in range(-CAM_NEIGHBOUR, CAM_NEIGHBOUR + 1)
                     for dx in range(-CAM_NEIGHBOUR, CAM_NEIGHBOUR + 1) if (dx, dy) != (0, 0)]
    for y in range(OFFSET, h, STEP):
        if y < top_rows:
            continue
        row = y * w * 3
        if img is not None:
            vy = ((y + 0.5) * sy - e["cy"]) / e["fy"]
            b0, b1, b2 = (minv[k][1] * vy + minv[k][2] for k in range(3))
        for x in range(OFFSET, w, STEP):
            rgba = pattern(w, h, eye, x, y)
            a = rgba[3]
            region = region_of(a)
            st = out[region]
            st["samples"] += 1
            g = premultiplied(rgba)
            got = px[row + x * 3:row + x * 3 + 3]
            cu = cv = None
            if a != 255 and img is not None:
                vx = ((x + 0.5) * sx - e["cx"]) / e["fx"]
                u0, u1, u2 = minv[0][0] * vx + b0, minv[1][0] * vx + b1, minv[2][0] * vx + b2
                if u2 > 1e-9:
                    cu = math.floor(c["fx"] * (u0 / u2) + c["cx"])
                    cv = math.floor(c["fy"] * (u1 / u2) + c["cy"])
            best = None
            for k, (dx, dy) in enumerate(nb):
                if cu is None or a == 255:
                    col = (0, 0, 0)
                else:
                    ux, uy = cu + dx, cv + dy
                    col = img[(uy * cw + ux) * 3:(uy * cw + ux) * 3 + 3] if 0 <= ux < cw and 0 <= uy < ch else (0, 0, 0)
                want = [blend(g[i], a, col[i]) for i in range(3)]
                if gamma is not None:
                    want = [gamma[i][want[i]] for i in range(3)]
                d = max(abs(got[0] - want[0]), abs(got[1] - want[1]), abs(got[2] - want[2]))
                if best is None or d < best[0]:
                    best = (d, k, want)
                if d <= LIMITS[region] or cu is None or a == 255:
                    break
            d, k, want = best
            if d > st["max_abs"]:
                st["max_abs"] = d
            if d > LIMITS[region]:
                st["bad"] += 1
                if st["first_bad"] is None:
                    st["first_bad"] = {"x": x, "y": y, "got": list(got), "want": list(want), "limit": LIMITS[region],
                                       "camera_pixel": [cu, cv] if cu is not None else None}
            elif k:
                st["neighbour"] += 1
    return out


def worst(per_frame: Sequence[Dict]) -> Dict:
    """多帧的统计合成一份：各区域取最坏的。"""
    out: Dict = {}
    for r in REGIONS:
        rows = [f[r] for f in per_frame if f and r in f]
        if rows:
            out[r] = {"frames": len(rows), "samples": rows[0]["samples"], "bad": sum(x["bad"] for x in rows),
                      "max_abs": max(x["max_abs"] for x in rows), "neighbour": max(x.get("neighbour", 0) for x in rows),
                      "limit": LIMITS[r], "first_bad": next((x["first_bad"] for x in rows if x["first_bad"]), None)}
    return out
