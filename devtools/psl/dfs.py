"""DPU 链路模式的 DFS（实验格式）：开发工具自己的元数据解析、面板空间的参考图、按区域的误差统计。

psl displaytest --link dpu 用。链路帧 4160×2176，左右眼各占一半（2080×2176），每眼带一份 172 个 u16 的元数据
（一行里的 1376 个像素），设备模型按元数据里的分区把每眼展开成 3552×3840。这里的三样东西都**不引用编码器
（合成器）和解码器（Stage B）的代码**，只照文档的文字写：

  元数据    像素 → 172 个值 → 字段和检查。像素怎样承载（载体层）照 stages/stageB/docs/b15-comparison.md 的
            “载体层”一节，结构和检查项照 stages/stageB/docs/b16-dfs-decoder.md 第 4 节。载体层只有 AP 侧一份证据，
            编码器、解码器和这里三方同源：在这一层对上不算独立验证。
  参考图    面板上应有的样子，直接由测试图案的定义（compositor/src/psl-xr-bars 的 --pattern dfsgrid，文件头的
            文字）和文档写明的眼图旋转（compositor/docs/devtools-handoff.md §3.3：right = 顺时针 90°，图像的左上角
            到视口的右上角）算出，不经过编码器和解码器。
  误差      面板输出逐像素减参考图，分三类区域统计：中心区（两个方向都在 1:1 分区里）、分区边界（离任何一条
            分区边界不到 BOUNDARY_PX 个面板像素）、外围（其余，2:1 和 4:1 分区内部）。

误差上限（跑之前按算法写定，不随结果调整）：
  编码器在倍数 k 的分区里把 kx×ky 个面板像素做盒式平均成一个链路像素，模型的展开是最近邻（把这个值复制回
  kx×ky 个面板像素）。所以一个面板像素的误差不超过参考图在它所在的 kx×ky 块里的取值范围（最大值 − 最小值），
  再加 Q_LSB 个灰阶的量化余量（渲染目标 8 位取整一次、sRGB 与线性光来回转换取整一次）：

      上限(像素) = Q_LSB + 参考图在该像素所在块里的取值范围        Q_LSB = 2

  中心区是 1:1，块就是像素自己，上限 = 2。坐标网格图案的每条边都落在 4 的倍数上，2×2、4×4 的块里颜色不变，
  所以这张图案在 2:1、4:1 分区和分区边界上的上限也是 2；换成边不对齐的图案时上限按上式逐像素算。
  面板输出里不是画面的部分不比较：模型写在顶部的标记带和可见标记、元数据行落到的那几行、帧号标记带展开后的
  那一块（只在左眼）。

格式称“实验格式”：没有原厂帧或真机验证，不是原厂兼容。
"""
from __future__ import annotations

import struct
import zlib
from typing import Dict, List, Optional, Sequence, Tuple

N_ELEMS = 172
CARRIER_PX = N_ELEMS * 8        # 每眼 1376 个像素
MARK = 240
SF_ONE = 4096
LEVEL_HI = 128                  # 通道值 ≥ 它算 1，否则算 0
Q_LSB = 2                       # 量化余量（见文件头）
BOUNDARY_PX = 4                 # 分区边界带的半宽（面板像素）：一个最大的块
ANALYSE_BUDGET = 1500000        # 每类区域逐像素分析最多这么多个像素（整帧都不对时不必全算；截断了不算通过）。
                                # 按类分开算：外围先被扫到，不能让它把中心区的份额用完
RANGE_CACHE = 200000            # 参考图“块内取值范围”的缓存条数上限（只为了快，不影响结果）
CLASSES = ("centre", "boundary", "periphery")
CLASS_TITLES = {"centre": "中心区（1:1）", "boundary": "分区边界", "periphery": "外围（2:1、4:1）"}

# 结构里的下标（b16-dfs-decoder.md 第 4 节）
I_START, I_CRC_LO, I_CRC_HI, I_FS_MODE = 0, 2, 3, 6
I_EYE_W, I_EYE_H, I_OUT_W, I_OUT_H = 12, 13, 14, 15
I_TCXO, I_TCYO, I_TCXI, I_TCYI, I_SFX, I_SFY, I_END = 30, 35, 40, 72, 104, 136, 168
CRC_FIRST, CRC_END = 4, 168     # CRC 覆盖元素 4..167
ZONES = 5
MUTATIONS = ("crc", "end-mark", "bounds", "last-size", "zones")


class DfsError(ValueError):
    pass


# ---------------------------------------------------------------- 载体层：像素 ↔ 172 个值
def decode_carrier(px: bytes, w: int, h: int, x0: int, row: int) -> Tuple[List[int], Dict]:
    """一行里从 x0 起的 1376 个像素 → 172 个 u16。第 n 个像素承载第 n÷8 个值的第 2×(n mod 8) 位（R）和下一位（G）；
    B 是冗余位（两位都是 1 时为 1），不符的个数记在 redundancy_err 里。"""
    if x0 < 0 or x0 + CARRIER_PX > w or not 0 <= row < h:
        raise DfsError("元数据行超出图像（x0=%d，row=%d，图像 %dx%d）" % (x0, row, w, h))
    off = (row * w + x0) * 3
    elems = [0] * N_ELEMS
    red = 0
    for n in range(CARRIER_PX):
        b0 = 1 if px[off] >= LEVEL_HI else 0
        b1 = 1 if px[off + 1] >= LEVEL_HI else 0
        if (1 if px[off + 2] >= LEVEL_HI else 0) != (b0 & b1):
            red += 1
        off += 3
        elems[n >> 3] |= (b0 | (b1 << 1)) << (2 * (n & 7))
    return elems, {"pixels": CARRIER_PX, "redundancy_err": red}


def encode_carrier(elems: Sequence[int]) -> bytes:
    out = bytearray(CARRIER_PX * 3)
    for n in range(CARRIER_PX):
        two = (elems[n >> 3] >> (2 * (n & 7))) & 3
        out[n * 3] = 255 if two & 1 else 0
        out[n * 3 + 1] = 255 if two & 2 else 0
        out[n * 3 + 2] = 255 if two == 3 else 0
    return bytes(out)


def write_carrier(px: bytearray, w: int, x0: int, row: int, elems: Sequence[int]) -> None:
    off = (row * w + x0) * 3
    px[off:off + CARRIER_PX * 3] = encode_carrier(elems)


# ---------------------------------------------------------------- 结构层：字段和检查
def meta_crc(elems: Sequence[int]) -> int:
    """标准 CRC-32，覆盖元素 4..167 按 u16 小端排成的 328 个字节。"""
    return zlib.crc32(struct.pack("<%dH" % (CRC_END - CRC_FIRST), *[e & 0xFFFF for e in elems[CRC_FIRST:CRC_END]])) & 0xFFFFFFFF


def set_crc(elems: List[int]) -> None:
    crc = meta_crc(elems)
    elems[I_CRC_LO], elems[I_CRC_HI] = crc & 0xFFFF, crc >> 16


def axis_zones(tco: Sequence[int], tci: Sequence[int]) -> List[Tuple[int, int, int, int, int]]:
    """一个方向的分区 → [(面板起, 面板止, 链路起, 链路止, 倍数)…]，空分区不列。倍数 = 面板宽 ÷ 链路宽（不整除时取 0）。"""
    out = []
    o0 = i0 = 0
    for o1, i1 in zip(tco, tci):
        if o1 > o0 and i1 > i0:
            out.append((o0, o1, i0, i1, (o1 - o0) // (i1 - i0) if (o1 - o0) % (i1 - i0) == 0 else 0))
        o0, i0 = o1, i1
    return out


def check_meta(elems: Sequence[int], eye_size: Sequence[int], panel_size: Sequence[int]) -> Dict:
    """172 个值 → {valid, issues: [{id, text}…], crc_read, crc_calc, fs_mode, zones: {x: {out, in, sf}, y: …}}。
    检查项：个数、首尾标记、CRC、fs_mode、边界单调、末项等于尺寸、缩放比范围、分区自洽、声明的尺寸。CRC 对了也
    可能该拒绝（缺尾标记、边界不单调、末项不等于尺寸），所以每一项都单独查。"""
    issues: List[Dict] = []

    def bad(i: str, text: str) -> None:
        issues.append({"id": i, "text": text})

    if len(elems) != N_ELEMS:
        bad("count", "元素个数 %d，不是 %d" % (len(elems), N_ELEMS))
        return {"valid": False, "issues": issues}
    if elems[I_START] != MARK:
        bad("start-mark", "首标记是 %d，不是 %d" % (elems[I_START], MARK))
    if elems[I_END] != MARK:
        bad("end-mark", "尾标记是 %d，不是 %d" % (elems[I_END], MARK))
    crc_read = elems[I_CRC_LO] | (elems[I_CRC_HI] << 16)
    crc_calc = meta_crc(elems)
    if crc_read != crc_calc:
        bad("crc", "CRC 读到 %08x，算出 %08x" % (crc_read, crc_calc))
    fs = elems[I_FS_MODE]
    if fs != 2:
        bad("fs-mode", "fs_mode 是 %d，不是 2（5×5 分区）" % fs)
    zones: Dict = {}
    for name, i_o, i_i, i_s, in_size, out_size in (("x", I_TCXO, I_TCXI, I_SFX, eye_size[0], panel_size[0]),
                                                   ("y", I_TCYO, I_TCYI, I_SFY, eye_size[1], panel_size[1])):
        tco, tci, sf = list(elems[i_o:i_o + ZONES]), list(elems[i_i:i_i + ZONES]), list(elems[i_s:i_s + ZONES])
        zones[name] = {"out": tco, "in": tci, "sf": sf}
        for label, arr, size in (("面板", tco, out_size), ("链路", tci, in_size)):
            if any(b < a for a, b in zip(arr, arr[1:])):
                bad("monotonic", "%s 方向%s边界不单调：%s" % (name, label, arr))
            if arr[-1] != size:
                bad("last-size", "%s 方向%s边界的末项 %d 不等于尺寸 %d" % (name, label, arr[-1], size))
        o0 = i0 = 0
        for k in range(ZONES):
            ow, iw = tco[k] - o0, tci[k] - i0
            o0, i0 = tco[k], tci[k]
            if ow <= 0 and iw <= 0:
                continue
            if not 0 < sf[k] <= SF_ONE:
                bad("sf-range", "%s 方向第 %d 区的缩放比 %d 不在 (0, %d]" % (name, k, sf[k], SF_ONE))
            elif ow * sf[k] != iw * SF_ONE:
                bad("zone-consistency", "%s 方向第 %d 区：面板宽 %d × 缩放比 %d ≠ 链路宽 %d × %d" % (name, k, ow, sf[k], iw, SF_ONE))
    if [elems[I_EYE_W], elems[I_EYE_H]] != list(eye_size) or [elems[I_OUT_W], elems[I_OUT_H]] != list(panel_size):
        bad("declared-size", "声明的尺寸 %dx%d → %dx%d，不是 %dx%d → %dx%d"
            % (elems[I_EYE_W], elems[I_EYE_H], elems[I_OUT_W], elems[I_OUT_H], eye_size[0], eye_size[1],
               panel_size[0], panel_size[1]))
    return {"valid": not issues, "issues": issues, "crc_read": "%08x" % crc_read, "crc_calc": "%08x" % crc_calc,
            "fs_mode": fs, "zones": zones}


def default_meta(eye_size: Sequence[int] = (2080, 2176), panel_size: Sequence[int] = (3552, 3840)) -> List[int]:
    """一份居中分区的有效元数据（单元测试和合成的采集结果用）。分区取 b16-dfs-decoder.md 第 3 节列出的开机预设。"""
    e = [0] * N_ELEMS
    e[I_START] = e[I_END] = MARK
    e[4], e[5], e[I_FS_MODE] = 1, 1, 2
    e[I_EYE_W], e[I_EYE_H], e[I_OUT_W], e[I_OUT_H] = eye_size[0], eye_size[1], panel_size[0], panel_size[1]
    e[28], e[29] = panel_size[0] // 32, panel_size[1] // 32
    e[I_TCXO:I_TCXO + 5] = [512, 1216, 2336, 3040, 3552]
    e[I_TCYO:I_TCYO + 5] = [640, 1344, 2496, 3200, 3840]
    e[I_TCXI:I_TCXI + 5] = [128, 480, 1600, 1952, 2080]
    e[I_TCYI:I_TCYI + 5] = [160, 512, 1664, 2016, 2176]
    e[I_SFX:I_SFX + 5] = e[I_SFY:I_SFY + 5] = [1024, 2048, 4096, 2048, 1024]
    set_crc(e)
    return e


def mutate_meta(elems: Sequence[int], kind: str) -> List[int]:
    """造一份有问题的元数据（反向用例从模型输入处注入）：
      crc        CRC 字段翻一位：CRC 不对
      end-mark   尾标记清零：CRC 不覆盖它，所以 CRC 照样对
      bounds     x 方向链路边界的第 1、2 项对调后重算 CRC：CRC 对，边界不单调
      last-size  x 方向面板边界的末项减 32 后重算 CRC：CRC 对，末项不等于尺寸
      zones      x 方向的分区整体左移 32 个链路像素（最外两区一边减一边加）后重算 CRC：元数据完全有效，
                 但和画面实际的排布不符（错分区）"""
    e = list(elems)
    if kind == "crc":
        e[I_CRC_LO] ^= 1
    elif kind == "end-mark":
        e[I_END] = 0
    elif kind == "bounds":
        e[I_TCXI + 1], e[I_TCXI + 2] = e[I_TCXI + 2], e[I_TCXI + 1]
        set_crc(e)
    elif kind == "last-size":
        e[I_TCXO + 4] -= 32
        set_crc(e)
    elif kind == "zones":
        k0 = SF_ONE // e[I_SFX]                       # 最外一区的倍数
        for i in range(4):
            e[I_TCXI + i] -= 32
            e[I_TCXO + i] -= 32 * k0
        set_crc(e)
    else:
        raise ValueError("未知的元数据改法：%r" % kind)
    return e


# ---------------------------------------------------------------- 参考图：图案定义 + 旋转
def dfsgrid_color(w: int, h: int, eye: int, x: int, y: int) -> Tuple[int, int, int]:
    """坐标网格图案（--pattern dfsgrid）在应用自己的图像坐标里 (x, y) 处的颜色。eye：0 左、1 右。"""
    if w >= 1536 and h >= 1024:
        for corner in range(4):
            right, bottom = corner & 1, corner & 2
            y0 = h - 256 if bottom else 128
            if y0 <= y < y0 + 128:
                for k in range(corner + 1):
                    x0 = w - 256 - 256 * k if right else 128 + 256 * k
                    if x0 <= x < x0 + 128:
                        return (0, 255, 0)
        n = eye + 1
        bx, by = (w - (n * 256 + (n - 1) * 256)) // 2, (h - 256) // 2
        if by <= y < by + 256:
            for k in range(n):
                if bx + 512 * k <= x < bx + 512 * k + 256:
                    return (255, 255, 0)
    if x % 64 < 4 or y % 64 < 4:
        return (255, 255, 255)
    return (255, 0, 0) if eye else (0, 0, 255)


class Reference:
    """面板空间的参考图：面板像素 (px, py) 应有的颜色。rot = 眼图在面板上的旋转（none | right | left | 180）。"""

    def __init__(self, eye: int, panel_w: int, panel_h: int, rot: str = "right", pattern: str = "dfsgrid"):
        if pattern != "dfsgrid":
            raise DfsError("没有图案 %r 的参考图" % pattern)
        if rot not in ("none", "right", "left", "180"):
            raise DfsError("未知的旋转：%r" % rot)
        self.eye, self.w, self.h, self.rot = eye, panel_w, panel_h, rot
        self.aw, self.ah = (panel_h, panel_w) if rot in ("right", "left") else (panel_w, panel_h)
        self._rows: Dict[tuple, bytes] = {}
        self._ranges: Dict[tuple, int] = {}

    def app_xy(self, px: int, py: int) -> Tuple[int, int]:
        if self.rot == "right":                       # 顺时针 90°：图像的左上角到面板的右上角
            return py, self.ah - 1 - px
        if self.rot == "left":
            return self.aw - 1 - py, px
        if self.rot == "180":
            return self.aw - 1 - px, self.ah - 1 - py
        return px, py

    def color(self, px: int, py: int) -> Tuple[int, int, int]:
        x, y = self.app_xy(px, py)
        return dfsgrid_color(self.aw, self.ah, self.eye, x, y)

    def _sig(self, py: int) -> tuple:
        """这一行面板像素的内容只取决于什么：同一个签名的行逐字节相同（3840 行只有十几种）。"""
        if self.rot in ("right", "left"):             # 面板的一行 = 应用图像的一列
            x = self.app_xy(0, py)[0]
            w = self.aw
            n = self.eye + 1
            bx = (w - (n * 256 + (n - 1) * 256)) // 2
            return ("col", x % 64 < 4,
                    tuple(k for k in range(4) if 128 + 256 * k <= x < 256 + 256 * k),
                    tuple(k for k in range(4) if w - 256 - 256 * k <= x < w - 128 - 256 * k),
                    any(bx + 512 * k <= x < bx + 512 * k + 256 for k in range(n)))
        y = self.app_xy(0, py)[1]
        h = self.ah
        return ("row", y % 64 < 4, 128 <= y < 256, h - 256 <= y < h - 128, (h - 256) // 2 <= y < (h - 256) // 2 + 256)

    def row(self, py: int) -> bytes:
        sig = self._sig(py)
        got = self._rows.get(sig)
        if got is None:
            out = bytearray(self.w * 3)
            for px in range(self.w):
                out[px * 3:px * 3 + 3] = bytes(self.color(px, py))
            got = self._rows[sig] = bytes(out)
        return got

    def image(self) -> bytes:
        return b"".join(self.row(y) for y in range(self.h))

    def block_range(self, px: int, py: int, zx: Tuple[int, int, int, int, int], zy: Tuple[int, int, int, int, int]) -> int:
        """参考图在 (px, py) 所在的 kx×ky 块里的取值范围（各通道最大值 − 最小值里最大的）。"""
        kx, ky = max(zx[4], 1), max(zy[4], 1)
        if kx == 1 and ky == 1:
            return 0                                  # 1:1：块就是像素自己
        x0 = zx[0] + (px - zx[0]) // kx * kx
        y0 = zy[0] + (py - zy[0]) // ky * ky
        key = (x0, y0, kx, ky)                        # 同一块里的像素结果相同：整帧都不对时不必每个像素重算
        got = self._ranges.get(key)
        if got is None:
            cols = [self.color(x, y) for y in range(y0, min(y0 + ky, self.h)) for x in range(x0, min(x0 + kx, self.w))]
            got = max(max(c[i] for c in cols) - min(c[i] for c in cols) for i in range(3))
            if len(self._ranges) < RANGE_CACHE:
                self._ranges[key] = got
        return got


# ---------------------------------------------------------------- 区域和误差
def _axis_segments(zones: Sequence[Tuple[int, int, int, int, int]], size: int) -> List[Tuple[int, int, str, int]]:
    """一个方向切成段 [(起, 止, 类, 分区下标)…]：类 c = 1:1 分区内部，p = 其余分区内部，b = 分区边界带。"""
    inner = [z[1] for z in zones[:-1]]               # 分区之间的边界（不含图像边缘）
    cuts = sorted(set([0, size] + [z[0] for z in zones] + [z[1] for z in zones]
                      + [max(0, b - BOUNDARY_PX) for b in inner] + [min(size, b + BOUNDARY_PX) for b in inner]))
    out = []
    for a, b in zip(cuts, cuts[1:]):
        zi = next((i for i, z in enumerate(zones) if z[0] <= a < z[1]), None)
        if zi is None:
            continue
        near = any(a >= e - BOUNDARY_PX and b <= e + BOUNDARY_PX for e in inner)
        out.append((a, b, "b" if near else ("c" if zones[zi][4] == 1 else "p"), zi))
    return out


def panel_point(zones: Sequence[Tuple[int, int, int, int, int]], link: int) -> int:
    """链路坐标 → 面板坐标（所在分区里按倍数放大；等于某个分区的右端时给下一区的起点）。"""
    for o0, o1, i0, i1, k in zones:
        if i0 <= link < i1:
            return o0 + (link - i0) * (o1 - o0) // (i1 - i0)
    return zones[-1][1] if zones else 0


def exclusions(zx, zy, eye: int, fc: Dict) -> List[Tuple[int, int, int, int]]:
    """面板输出里不是画面的矩形 [(x0, x1, y0, y1)…]：模型写在顶部的标记带和可见标记；元数据行落到的那几行；
    帧号标记带展开后的那一块（标记带只画在链路帧的最左边，所以只在左眼）。"""
    pw, ph = zx[-1][1], zy[-1][1]
    link_h = zy[-1][3]
    dfs = fc.get("dfs") or {}
    mark = fc.get("mark") or {}
    out = [(0, pw, 0, int(dfs.get("exclude_top_rows", 16)))]
    # 模型画在面板输出上的帧号标记带：位置跟配置走（mark.panel_origin，不给就和输入帧的 mark.origin 相同）。在左上角时
    # 已经含在顶部那几行里；在左下角时单独去掉（两只眼都有）
    if mark.get("panel_origin", mark.get("origin", "tl")) == "bl":
        pc = int(mark.get("cell", 8))
        out.append((0, min(64 * pc, pw), ph - pc, ph))
    row = 0 if dfs.get("meta_row", "top") == "top" else link_h - 1
    out.append((0, panel_point(zx, CARRIER_PX), panel_point(zy, row), panel_point(zy, row + 1) if row + 1 < link_h else ph))
    if eye == 0:
        cell = int(mark.get("cell", 8))
        bw = min(64 * cell, zx[-1][3])
        if mark.get("origin", "tl") == "bl":
            out.append((0, panel_point(zx, bw), panel_point(zy, link_h - cell), ph))
        else:
            out.append((0, panel_point(zx, bw), 0, panel_point(zy, cell)))
    return out


def analyse(px: bytes, w: int, h: int, ref: Reference, zx, zy, excl: Sequence[Tuple[int, int, int, int]] = ()) -> Dict:
    """面板输出 − 参考图，按三类区域统计。返回 {类: {pixels, differing, max_abs, mean_abs, over_limit, limit,
    first_bad, truncated}}：pixels 比较的像素数；differing 有任何一个通道不同的像素数；max_abs 最大绝对误差（灰阶）；
    mean_abs 平均绝对误差（按通道样本平均）；over_limit 超过上限（Q_LSB + 块内取值范围）的像素数；truncated 有超过
    量化余量的像素但没有逐个算完（整帧都不对时；截断了不算通过）。"""
    stats = {c: {"pixels": 0, "differing": 0, "max_abs": 0, "sum_abs": 0, "over_limit": 0, "first_bad": None,
                 "truncated": False} for c in CLASSES}
    if w != ref.w or h != ref.h:
        raise DfsError("面板输出 %dx%d，参考图 %dx%d" % (w, h, ref.w, ref.h))
    xs, ys = _axis_segments(zx, w), _axis_segments(zy, h)
    budget = {c: ANALYSE_BUDGET for c in CLASSES}
    cls_of = {("c", "c"): "centre"}
    for ya, yb, yc, yi in ys:
        for y in range(ya, yb):
            cut = [(e[0], e[1]) for e in excl if e[2] <= y < e[3]]
            refrow = ref.row(y)
            base = y * w * 3
            for xa, xb, xc, xi in xs:
                cls = "boundary" if "b" in (xc, yc) else cls_of.get((xc, yc), "periphery")
                spans = [(xa, xb)]
                for c0, c1 in cut:                    # 去掉不是画面的部分
                    spans = [s for a, b in spans for s in ((a, min(b, c0)), (max(a, c1), b)) if s[0] < s[1]]
                st = stats[cls]
                for a, b in spans:
                    st["pixels"] += b - a
                    got = px[base + a * 3:base + b * 3]
                    want = refrow[a * 3:b * 3]
                    if got == want:
                        continue
                    # 参考图的通道值只有 0 和 255，所以 |实际 − 期望| = 实际 XOR 期望：整段用大整数一次算完
                    n3 = (b - a) * 3
                    d = (int.from_bytes(got, "big") ^ int.from_bytes(want, "big")).to_bytes(n3, "big")
                    worst_d = max(d)
                    if worst_d <= Q_LSB:
                        st["sum_abs"] += sum(d)
                        if worst_d > st["max_abs"]:
                            st["max_abs"] = worst_d
                        anyc = (int.from_bytes(d[0::3], "big") | int.from_bytes(d[1::3], "big")
                                | int.from_bytes(d[2::3], "big")).to_bytes(b - a, "big")
                        st["differing"] += (b - a) - anyc.count(0)
                        continue
                    if budget[cls] <= 0:              # 有超过量化余量的像素：逐个算它的上限（整帧都不对时不必全算）
                        st["truncated"] = True
                        st["max_abs"] = max(st["max_abs"], worst_d)
                        continue
                    budget[cls] -= b - a
                    for i in range(b - a):
                        j = i * 3
                        dd = max(abs(got[j] - want[j]), abs(got[j + 1] - want[j + 1]), abs(got[j + 2] - want[j + 2]))
                        if not dd:
                            continue
                        d = dd
                        st["differing"] += 1
                        st["sum_abs"] += got[j] ^ want[j]
                        st["sum_abs"] += got[j + 1] ^ want[j + 1]
                        st["sum_abs"] += got[j + 2] ^ want[j + 2]
                        if d > st["max_abs"]:
                            st["max_abs"] = d
                        if d > Q_LSB:
                            lim = Q_LSB + ref.block_range(a + i, y, zx[xi], zy[yi])
                            if d > lim:
                                st["over_limit"] += 1
                                if st["first_bad"] is None:
                                    st["first_bad"] = {"x": a + i, "y": y, "got": list(got[j:j + 3]),
                                                       "want": list(want[j:j + 3]), "limit": lim}
    for c in CLASSES:
        st = stats[c]
        st["mean_abs"] = round(st.pop("sum_abs") / (3 * st["pixels"]), 6) if st["pixels"] else 0.0
        st["limit"] = "%d + 参考图在所在块里的取值范围" % Q_LSB
    return stats


# ---------------------------------------------------------------- 眼别：从画面内容读
def _kind(r: int, g: int, b: int) -> str:
    if r > 200 and g > 200 and b < 80:
        return "y"
    if b > 200 and r < 80 and g < 80:
        return "b"
    if r > 200 and g < 80 and b < 80:
        return "r"
    return "-"


def _line_stats(kinds: Sequence[str]) -> Tuple[int, int, int]:
    runs = 0
    n = 0
    for k in list(kinds) + ["-"]:
        if k == "y":
            n += 1
        else:
            if n >= 64:
                runs += 1
            n = 0
    return runs, sum(1 for k in kinds if k == "b"), sum(1 for k in kinds if k == "r")


def panel_eye(px: bytes, w: int, h: int) -> Optional[str]:
    """一块面板的画面是哪只眼的：沿面板的中心行和中心列看背景色（蓝 = 左，红 = 右）和眼编号的黄块个数
    （左 1 个、右 2 个）。两样对不上 → None。不依赖旋转方向。"""
    cy, cx = h // 2, w // 2
    row = [_kind(*px[(cy * w + x) * 3:(cy * w + x) * 3 + 3]) for x in range(w)]
    col = [_kind(*px[(y * w + cx) * 3:(y * w + cx) * 3 + 3]) for y in range(h)]
    r1, b1, d1 = _line_stats(row)
    r2, b2, d2 = _line_stats(col)
    runs, blue, red = max(r1, r2), b1 + b2, d1 + d2
    if blue > 4 * max(red, 1) and runs == 1:
        return "L"
    if red > 4 * max(blue, 1) and runs == 2:
        return "R"
    return None


def link_content(px: bytes, w: int, h: int) -> Optional[str]:
    """链路帧两半各是什么底色："LR" = 左半蓝（左眼）右半红（右眼），"RL" = 反了，None = 不是这张图案。"""
    out = ""
    for half in (0, 1):
        blue = red = 0
        for iy in range(1, 12):
            y = h * iy // 12 + 3
            for ix in range(1, 12):
                x = half * (w // 2) + (w // 2) * ix // 12 + 3
                k = _kind(*px[(y * w + x) * 3:(y * w + x) * 3 + 3])
                blue += k == "b"
                red += k == "r"
        if blue > 4 * max(red, 1) and blue >= 20:
            out += "L"
        elif red > 4 * max(blue, 1) and red >= 20:
            out += "R"
        else:
            return None
    return out


def worst(per_frame: Sequence[Dict]) -> Dict:
    """多帧的误差统计合成一份：各类取最坏的（最大误差、超限像素数、最大的平均误差）。"""
    out: Dict = {}
    for c in CLASSES:
        rows = [f[c] for f in per_frame if f and c in f]
        if not rows:
            continue
        out[c] = {"frames": len(rows), "pixels": rows[0]["pixels"], "max_abs": max(r["max_abs"] for r in rows),
                  "mean_abs": max(r["mean_abs"] for r in rows), "differing": max(r["differing"] for r in rows),
                  "over_limit": sum(r["over_limit"] for r in rows), "truncated": any(r["truncated"] for r in rows),
                  "first_bad": next((r["first_bad"] for r in rows if r["first_bad"]), None), "limit": rows[0]["limit"]}
    return out
