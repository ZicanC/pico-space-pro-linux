"""截图（PPM P6）的像素判定：每个视口分四个象限，每个象限应是一种纯色。

给 psl selftest 的出图步骤用：测试画面客户端每眼提交固定的四象限色块，截图是 QEMU 的 screendump。
这里只有通用的判定；尺寸、视口和颜色由调用方给（后端描述文件的 selftest.display）。
"""
from __future__ import annotations

from typing import Dict, List, Sequence, Tuple

SAMPLES = 40          # 每个象限每个方向的采样点数
MARGIN = 0.2          # 象限四周各留出的比例（只看中间 60%）
TOLERANCE = 8         # 每通道容差


class PpmError(ValueError):
    pass


def parse_ppm(data: bytes) -> Tuple[int, int, bytes]:
    """解析二进制 PPM（P6，maxval 255），返回 (宽, 高, RGB 像素)。"""
    pos = 0
    tokens: List[bytes] = []
    n = len(data)
    while len(tokens) < 4:
        while pos < n and data[pos:pos + 1].isspace():
            pos += 1
        if pos >= n:
            raise PpmError("PPM 头不完整")
        if data[pos:pos + 1] == b"#":
            while pos < n and data[pos:pos + 1] != b"\n":
                pos += 1
            continue
        start = pos
        while pos < n and not data[pos:pos + 1].isspace():
            pos += 1
        tokens.append(data[start:pos])
    pos += 1                                       # maxval 后面恰好一个空白字符
    if tokens[0] != b"P6":
        raise PpmError("不是 P6 格式的 PPM：%r" % tokens[0][:8])
    try:
        w, h, maxval = int(tokens[1]), int(tokens[2]), int(tokens[3])
    except ValueError:
        raise PpmError("PPM 头里的数字不对")
    if maxval != 255 or w <= 0 or h <= 0:
        raise PpmError("只支持 maxval 255 的 PPM（%dx%d，maxval %d）" % (w, h, maxval))
    px = data[pos:pos + w * h * 3]
    if len(px) != w * h * 3:
        raise PpmError("PPM 像素数据不完整：%d 字节，应为 %d" % (len(px), w * h * 3))
    return w, h, px


def parse_color(s: str) -> Tuple[int, int, int]:
    if len(s) != 6:
        raise ValueError("颜色要写成 rrggbb：%r" % (s,))
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def check_quadrants(data: bytes, size: Sequence[int], viewports: Sequence[Dict]) -> List[str]:
    """核对截图。size = [宽, 高]；viewports = [{"rect": [x, y, w, h], "colors": [左上, 右上, 左下, 右下]}…]
    （颜色 rrggbb）。返回问题列表，空 = 通过。全黑的截图单独说明（多半是画面还没上屏）。"""
    try:
        w, h, px = parse_ppm(data)
    except PpmError as e:
        return [str(e)]
    if [w, h] != [int(size[0]), int(size[1])]:
        return ["截图尺寸 %dx%d，应为 %dx%d" % (w, h, size[0], size[1])]
    if not any(px[::max(1, len(px) // 65536)]):
        return ["截图是全黑的"]
    problems: List[str] = []
    names = ("左上", "右上", "左下", "右下")
    for vi, vp in enumerate(viewports):
        x0, y0, vw, vh = [int(v) for v in vp["rect"]]
        if x0 < 0 or y0 < 0 or x0 + vw > w or y0 + vh > h or vw < 4 or vh < 4:
            problems.append("视口 %d 的范围 %r 超出截图" % (vi, vp["rect"]))
            continue
        for qi, col in enumerate(vp["colors"]):
            want = parse_color(col)
            qx = x0 + (qi % 2) * (vw // 2)
            qy = y0 + (qi // 2) * (vh // 2)
            qw, qh = vw // 2, vh // 2
            bad = 0
            first = None
            for sy in range(SAMPLES):
                y = qy + int(qh * (MARGIN + (1 - 2 * MARGIN) * (sy + 0.5) / SAMPLES))
                for sx in range(SAMPLES):
                    x = qx + int(qw * (MARGIN + (1 - 2 * MARGIN) * (sx + 0.5) / SAMPLES))
                    i = (y * w + x) * 3
                    got = (px[i], px[i + 1], px[i + 2])
                    if any(abs(a - b) > TOLERANCE for a, b in zip(got, want)):
                        bad += 1
                        if first is None:
                            first = (x, y, got)
            if bad:
                problems.append("视口 %d %s象限应为 %s：%d/%d 个采样点不符（例如 (%d, %d) 是 %02x%02x%02x）"
                                % (vi, names[qi], col, bad, SAMPLES * SAMPLES, first[0], first[1], *first[2]))
    return problems
