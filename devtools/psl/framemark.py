"""帧里的测试标记：帧号标记带、眼标记图案、区域比对（psl displaytest 的像素解码这一半）。

显示链路用例要回答"这是哪一帧、哪只眼"，而且只能从像素里回答。画标记的是合成器（帧号标记带）、测试画面客户端
（眼标记图案）和设备模型（眼输出上的标记带）；这里是**独立写的解码**，只照接口文档的文字实现，不引用任何一方的
代码——两边读出同一个值才说明接口文档被读对了。

帧号标记带（stages/stageB/docs/b11-frame-interface.md 第 3 节）：
  64 个方格横排，每格 cell×cell 像素（默认 8），在帧的左上角（origin=tl）或左下角（bl）。白 = 1，黑 = 0，
  每字节高位在前。8 个字节：魔数 0x5A；版本（高 4 位，当前 1）和 kind（低 4 位：0 in、1 eyeL、2 eyeR、3 test）；
  帧号（大端 32 位）；flags；CRC-8（多项式 0x07，初值 0，覆盖前 7 个字节）。
  判读：每格取中心四分之一区域的平均亮度 (54R+183G+19B)>>8，≤63 是 0，≥192 是 1，其余整条带无效。

眼标记图案（compositor/docs/06-frame-mark.md 第 2 节；测试画面客户端 --pattern eyemark）：每只眼的图像里，
S = min(宽, 高) / 24：
  背景     左眼蓝 (0,0,255)，右眼红 (255,0,0)
  四角标记 白色 S×S 方块，间隔 2S，离边 S：左上 1 个、右上 2 个、左下 3 个、右下 4 个
  眼编号   绿色 2S×2S 方块，间隔 4S，居中：左眼 1 个、右眼 2 个
四角不对称，所以对调、镜像、转 180° 都读得出来。

这些标记只是这条虚拟链路的测试约定，与原厂的帧内编码无关。
"""
from __future__ import annotations

import hashlib
from typing import Dict, List, Optional, Sequence, Tuple

from psl.ppmcheck import PpmError, parse_ppm

MAGIC = 0x5A
VERSION = 1
CELLS = 64
KINDS = {0: "in", 1: "eyeL", 2: "eyeR", 3: "test"}
KIND_IDS = {v: k for k, v in KINDS.items()}
LOW, HIGH = 63, 192            # 亮度阈值
BAND_ROWS = 16                 # 眼输出顶部由模型自己写的行数（标记带 8 行 + 可见标记 8 行）：区域比对时跳过


class MarkError(ValueError):
    """标记带读不出来。reason：size / cell / level / magic / version / crc。"""

    def __init__(self, reason: str, detail: str = ""):
        ValueError.__init__(self, "%s%s" % (reason, "：" + detail if detail else ""))
        self.reason = reason


def crc8(data: Sequence[int]) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def encode(frame_no: int, kind: str = "in", flags: int = 0) -> bytes:
    """帧号 → 标记带的 8 个字节。"""
    if kind not in KIND_IDS:
        raise ValueError("未知的 kind：%r" % kind)
    if not 0 <= frame_no <= 0xFFFFFFFF:
        raise ValueError("帧号超出 32 位：%r" % frame_no)
    head = bytes([MAGIC, (VERSION << 4) | KIND_IDS[kind]]) + frame_no.to_bytes(4, "big") + bytes([flags & 0xFF])
    return head + bytes([crc8(head)])


def parse_bytes(raw: bytes) -> Dict:
    """标记带的 8 个字节 → {frame_no, kind, flags}；不合规范时抛 MarkError。"""
    if len(raw) != 8:
        raise MarkError("size", "要 8 个字节")
    if raw[0] != MAGIC:
        raise MarkError("magic", "0x%02x" % raw[0])
    if raw[1] >> 4 != VERSION:
        raise MarkError("version", str(raw[1] >> 4))
    if crc8(raw[:7]) != raw[7]:
        raise MarkError("crc", raw.hex())
    return {"frame_no": int.from_bytes(raw[2:6], "big"), "kind": KINDS.get(raw[1] & 0x0F, "kind%d" % (raw[1] & 0x0F)),
            "flags": raw[6]}


def decode_band(px: bytes, w: int, h: int, cell: int = 8, origin: str = "tl") -> Dict:
    """从 RGB 像素（每行 w*3 字节）里读标记带 → {frame_no, kind, flags, bytes}。读不出抛 MarkError。"""
    if cell < 2:
        raise MarkError("cell", str(cell))
    if w < CELLS * cell or h < cell:
        raise MarkError("size", "%dx%d 放不下 %d 格" % (w, h, CELLS))
    y0 = 0 if origin == "tl" else h - cell
    q = cell // 4
    bits = 0
    for i in range(CELLS):
        total = n = 0
        for y in range(y0 + q, y0 + cell - q):
            row = y * w * 3
            for x in range(i * cell + q, i * cell + cell - q):
                p = row + x * 3
                total += (54 * px[p] + 183 * px[p + 1] + 19 * px[p + 2]) >> 8
                n += 1
        mean = total // n
        if mean >= HIGH:
            bit = 1
        elif mean <= LOW:
            bit = 0
        else:
            raise MarkError("level", "第 %d 格的亮度 %d" % (i, mean))
        bits = (bits << 1) | bit
    raw = bits.to_bytes(8, "big")
    out = parse_bytes(raw)
    out["bytes"] = raw.hex()
    return out


def draw_band(px: bytearray, w: int, h: int, frame_no: int, kind: str = "in", cell: int = 8, origin: str = "tl") -> None:
    """把标记带画进像素（造测试图用）。"""
    raw = encode(frame_no, kind)
    y0 = 0 if origin == "tl" else h - cell
    for i in range(CELLS):
        v = 255 if (raw[i // 8] >> (7 - i % 8)) & 1 else 0
        for y in range(y0, y0 + cell):
            p = (y * w + i * cell) * 3
            px[p:p + cell * 3] = bytes([v]) * (cell * 3)


# ---------------------------------------------------------------- 眼标记图案
def _classify(r: int, g: int, b: int) -> str:
    hi, lo = 200, 80
    if r >= hi and g >= hi and b >= hi:
        return "white"
    if g >= hi and r < lo and b < lo:
        return "green"
    if b >= hi and r < lo and g < lo:
        return "blue"
    if r >= hi and g < lo and b < lo:
        return "red"
    if r < lo and g < lo and b < lo:
        return "black"
    return "other"


def _runs(px: bytes, w: int, y: int, x0: int, x1: int, min_len: int) -> List[Tuple[str, int, int]]:
    """第 y 行 [x0, x1) 里的同色段：(颜色类, 起点, 长度)，短于 min_len 的不算。"""
    out: List[Tuple[str, int, int]] = []
    row = y * w * 3
    cur, start = None, x0
    for x in range(x0, x1 + 1):
        c = _classify(px[row + x * 3], px[row + x * 3 + 1], px[row + x * 3 + 2]) if x < x1 else None
        if c != cur:
            if cur is not None and x - start >= min_len:
                out.append((cur, start, x - start))
            cur, start = c, x
    return out


def decode_eye_image(px: bytes, w: int, h: int, x0: int, ew: int, eh: int) -> Dict:
    """读一只眼的图像（在整幅图里从列 x0 起、宽 ew、高 eh，顶边对齐）上的眼标记图案。
    返回 {eye: "L" | "R" | None, bg, green, corners: [左上, 右上, 左下, 右下], problem}。"""
    s = min(ew, eh) // 24
    res: Dict = {"eye": None, "bg": None, "green": None, "corners": None, "problem": None}
    if s < 4 or x0 + ew > w or eh > h:
        res["problem"] = "图像太小或超出范围（%dx%d，眼图 %dx%d@%d）" % (w, h, ew, eh, x0)
        return res
    mid = x0 + ew // 2
    m = max(2, s // 4)

    def count(y: int, a: int, b: int, color: str) -> int:
        return sum(1 for c, _, _ in _runs(px, w, y, a, b, m) if c == color)

    top, bottom = s + s // 2, eh - 2 * s + s // 2
    res["corners"] = [count(top, x0, mid, "white"), count(top, mid, x0 + ew, "white"),
                      count(bottom, x0, mid, "white"), count(bottom, mid, x0 + ew, "white")]
    res["green"] = count(eh // 2, x0, x0 + ew, "green")
    bgs = sorted(set(c for y in (eh // 4, eh // 2, 3 * eh // 4) for c, _, _ in _runs(px, w, y, x0, x0 + ew, m)
                     if c not in ("white", "green")))
    res["bg"] = bgs[0] if len(bgs) == 1 else "+".join(bgs) or "none"
    if res["corners"] != [1, 2, 3, 4]:
        res["problem"] = "四角标记是 %s，应为 [1, 2, 3, 4]（镜像、旋转或者不是眼标记图案）" % res["corners"]
    elif res["bg"] == "blue" and res["green"] == 1:
        res["eye"] = "L"
    elif res["bg"] == "red" and res["green"] == 2:
        res["eye"] = "R"
    else:
        res["problem"] = "背景 %s、眼编号方块 %d 个：对不上左眼（蓝、1 个）或右眼（红、2 个）" % (res["bg"], res["green"])
    return res


def decode_eyes(px: bytes, w: int, h: int, eye_size: Sequence[int]) -> Dict:
    """一幅图（链路帧或一块面板）里从左到右有哪几只眼。eye_size = 一只眼的图像尺寸 [宽, 高]。
    返回 {eyes: "L" | "R" | "LR" | "RL" | … | None, parts: [每只眼的 decode_eye_image 结果]}：宽度装得下几只就读
    几只；任何一只读不出来 eyes 就是 None。"""
    ew, eh = int(eye_size[0]), int(eye_size[1])
    n = w // ew if ew > 0 else 0
    if n < 1 or w % ew or eh > h:
        return {"eyes": None, "parts": [], "problem": "图像 %dx%d 不是眼图 %dx%d 的整数倍宽" % (w, h, ew, eh)}
    parts = [decode_eye_image(px, w, h, i * ew, ew, eh) for i in range(n)]
    eyes = "".join(p["eye"] or "?" for p in parts)
    bad = [p["problem"] for p in parts if p["problem"]]
    return {"eyes": None if "?" in eyes else eyes, "parts": parts, "problem": "；".join(bad) or None}


def eyemark_image(ew: int, eh: int, eye: str) -> bytearray:
    """照规范画一只眼的眼标记图案（造测试图用；不是测试画面客户端的代码）。"""
    s = min(ew, eh) // 24
    bg = bytes([0, 0, 255]) if eye == "L" else bytes([255, 0, 0])
    px = bytearray(bg * (ew * eh))

    def box(x: int, y: int, bw: int, bh: int, color: bytes) -> None:
        for yy in range(y, y + bh):
            p = (yy * ew + x) * 3
            px[p:p + bw * 3] = color * bw

    white, green = bytes([255, 255, 255]), bytes([0, 255, 0])
    for corner in range(4):
        right, bottom = corner & 1, corner & 2
        for k in range(corner + 1):
            box(ew - 2 * s - 2 * s * k if right else s + 2 * s * k, eh - 2 * s if bottom else s, s, s, white)
    n = 1 if eye == "L" else 2
    total = n * 2 * s + (n - 1) * 2 * s
    for k in range(n):
        box((ew - total) // 2 + 4 * s * k, (eh - 2 * s) // 2, 2 * s, 2 * s, green)
    return px


def side_by_side(images: Sequence[bytes], ew: int, eh: int) -> bytearray:
    """几幅同尺寸的图左右拼成一幅（造测试图用）。"""
    out = bytearray()
    for y in range(eh):
        for im in images:
            out += im[y * ew * 3:(y + 1) * ew * 3]
    return out


# ---------------------------------------------------------------- 区域比对
def region_of(panel: bytes, pw: int, ph: int, src: bytes, sw: int, sh: int, skip_rows: int = BAND_ROWS) -> Optional[str]:
    """面板输出的像素等于输入帧的哪个区域："L"（左半）、"R"（右半）、"full"（整帧），都不是则 None。
    顶部 skip_rows 行是模型自己写的标记，不比。只做逐字节比较，不缩放、不旋转。"""
    if ph != sh or ph <= skip_rows:
        return None
    cands: List[Tuple[str, int]] = []
    if pw == sw:
        cands.append(("full", 0))
    if pw == sw // 2:
        cands += [("L", 0), ("R", sw - sw // 2)]
    for name, x0 in cands:
        a, n = x0 * 3, pw * 3
        if all(panel[y * pw * 3:(y + 1) * pw * 3] == src[y * sw * 3 + a:y * sw * 3 + a + n] for y in range(skip_rows, ph)):
            return name
    return None


def payload_sha256(px: bytes) -> str:
    """规范载荷（不含 PPM 头）的 sha256：与显卡当时的像素格式无关，各方可以独立算出同一个值。"""
    return hashlib.sha256(px).hexdigest()


def read_ppm(path) -> Tuple[int, int, bytes]:
    with open(str(path), "rb") as f:
        return parse_ppm(f.read())


__all__ = ["MarkError", "PpmError", "crc8", "encode", "parse_bytes", "decode_band", "draw_band", "decode_eye_image",
           "decode_eyes", "eyemark_image", "side_by_side", "region_of", "payload_sha256", "read_ppm", "BAND_ROWS"]
