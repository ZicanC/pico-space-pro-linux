#!/usr/bin/env python3
"""B15 · AP 侧 DFS 元数据的合成样本生成器（实验格式）。

依据 ../b15-dfs-ap-side.md 的记录，从分块参数和注视点算出元数据，
编码成一行像素，并给出三类样本的描述：最小有效、截断、越界。

所有样本都由本脚本从参数算出，不含任何从固件里取出的数据表。
格式常量（起止标记、版本、0x20–0x3b 常量区、Q12 缩放比）来自记录里
标明证据的字段，含义未明的照记录原样填入。

用法：
    ap_dfs_samples.py                 打印三类样本的描述（JSON）
    ap_dfs_samples.py --out DIR       另外写出每个样本的 RGBA8 像素行（.rgba）
    ap_dfs_samples.py --selftest      自检（编码/解码往返、总宽不变等）
"""
import argparse
import json
import os
import struct
import sys
import zlib

STRUCT_BYTES = 0x158          # 结构大小
WORDS = STRUCT_BYTES // 2     # 172 个 u16
PIXELS = WORDS * 8            # 1376 个像素（每个 u16 占 8 个像素）
CRC_START, CRC_END = 0x008, 0x150
MAGIC = 0x00F0

# pampas.yaml 的默认分块（x：链路帧纵向 / 面板 3840 方向；y：链路帧横向 / 面板 3552 方向）
DEFAULT_X = dict(t1=36, h2=11, h4=5, tile=32, border=1)
DEFAULT_Y = dict(t1=35, h2=11, h4=4, tile=32, border=1)

LINK_W, LINK_H, EYE_W = 4160, 2176, 2080


def round_half_away(v):
    """与 AArch64 fcvtas 一致：四舍五入，0.5 远离零。"""
    return int(v + 0.5) if v >= 0 else -int(-v + 0.5)


class Axis:
    """一个方向上的分区。单位：块（压缩后的块）。"""

    def __init__(self, t1, h2, h4, tile, border):
        if border > h2:
            raise ValueError("border 不能大于 half_time2_tiles")
        self.t1, self.h2, self.h4, self.tile, self.border = t1, h2, h4, tile, border
        self.v = t1 + 2 * (h2 + h4)        # 压缩后的块数
        self.u = t1 + 4 * h2 + 8 * h4      # 展开后的块数
        self.c = [h4, h4 + h2, h4 + h2 + t1, h4 + 2 * h2 + t1]   # 居中时的 4 个边界

    def scaled(self, s):
        """DfsSettings(scale)：块数乘 s，块大小除以 s。"""
        return Axis(self.t1 * s, self.h2 * s, self.h4 * s, self.tile // s, self.border * s)

    def update(self, g):
        """g：注视点的屏幕归一化坐标，-1..1。更新压缩边界 c0..c3。"""
        t1, h2, v, u, b = self.t1, self.h2, self.v, self.u, self.border
        center = (g + 1.0) * 0.5 * u
        half = t1 / 2.0
        if g > 0:
            e = center + half
            if e >= u - 2 * b:
                c3 = v
                c2 = v - b
            elif e + 2 * h2 > u:
                c3 = v
                c2 = v - round_half_away((u - e) * 0.5)
            else:
                c3 = v - round_half_away((u - (e + 2 * h2)) * 0.25)
                c2 = c3 - h2
            c1 = c2 - t1
            c0 = c1 + (c3 - c2) - 2 * h2
        else:
            s = center - half
            if s <= 2 * b:
                c0, c1 = 0, b
            elif s - 2 * h2 < 0:
                c0, c1 = 0, round_half_away(s * 0.5)
            else:
                c0 = round_half_away((s - 2 * h2) * 0.25)
                c1 = h2 + c0
            c2 = c1 + t1
            c3 = 2 * h2 + t1 + c0
        self.c = [c0, c1, c2, c3]
        return self

    def compressed_px(self):
        return [x * self.tile for x in self.c + [self.v]]

    def uncompressed_px(self):
        c0, c1, c2, c3 = self.c
        t = self.tile
        return [4 * c0 * t, 2 * (c0 + c1) * t, (2 * c0 + c1 + c2) * t,
                (2 * c0 + c1 - c2 + 2 * c3) * t, self.u * t]


def build_words(ax, ay):
    """按记录 §5 的字段表填 172 个 u16（CRC 先留 0）。"""
    w = [0] * WORDS

    def put(off, val):
        if not 0 <= val <= 0xFFFF:
            raise ValueError("字段 0x%03x 的值 %d 放不进 u16" % (off, val))
        w[off // 2] = val

    put(0x000, MAGIC)
    put(0x008, 1)
    put(0x00A, 1)
    put(0x00C, 2)                                   # 模式：多分区 DFS
    put(0x018, ay.v * ay.tile)                      # 压缩宽
    put(0x01A, ax.v * ax.tile)                      # 压缩高
    put(0x01C, ay.u * ay.tile)                      # 展开宽
    put(0x01E, ax.u * ax.tile)                      # 展开高
    for i, val in enumerate((2720, 3056, 3552, 3840, 3552, 3840, 3552, 3840,
                             3552, 3840, 1184, 1280, 111, 120)):
        put(0x020 + 2 * i, val)                     # 常量区，含义未明
    for i in range(5):
        put(0x03C + 2 * i, ay.uncompressed_px()[i])
        put(0x046 + 2 * i, ax.uncompressed_px()[i])
        put(0x050 + 2 * i, ay.compressed_px()[i])
        put(0x090 + 2 * i, ax.compressed_px()[i])
    for base in (0x0D0, 0x110):
        for i, val in enumerate((1024, 2048, 4096, 2048, 1024)):
            put(base + 2 * i, val)                  # Q12 缩放比：1/4、1/2、1、1/2、1/4
    put(0x150, MAGIC)
    return w


def seal(words):
    """算 CRC32（0x008–0x14f，按小端字节）写进 0x004。"""
    raw = bytearray(struct.pack("<%dH" % WORDS, *words))
    crc = zlib.crc32(bytes(raw[CRC_START:CRC_END])) & 0xFFFFFFFF
    struct.pack_into("<I", raw, 4, crc)
    return list(struct.unpack("<%dH" % WORDS, raw)), crc


def encode_pixels(words):
    """每个 u16 从低位起每 2 位一个像素：R=bit0，G=bit1，B=bit0&bit1，A=0。输出 RGBA8（0/255）。"""
    out = bytearray()
    for v in words:
        for i in range(8):
            b0 = (v >> (2 * i)) & 1
            b1 = (v >> (2 * i + 1)) & 1
            out += bytes((255 * b0, 255 * b1, 255 * (b0 & b1), 0))
    return bytes(out)


def decode_pixels(px):
    """参考解码：R、G 各取阈值 128。返回 (words, 错误列表)。"""
    errs = []
    n = len(px) // 4
    if n < PIXELS:
        errs.append("像素不足：%d < %d" % (n, PIXELS))
    words = []
    for k in range(min(n, PIXELS) // 8):
        v = 0
        for i in range(8):
            r, g, b, a = px[(k * 8 + i) * 4:(k * 8 + i) * 4 + 4]
            b0, b1 = int(r >= 128), int(g >= 128)
            if int(b >= 128) != (b0 & b1):
                errs.append("像素 %d 的 B 通道与 R&G 不一致" % (k * 8 + i))
            v |= (b0 | (b1 << 1)) << (2 * i)
        words.append(v)
    return words, errs


def check(words):
    """AP 侧记录能推出的全部检查项。返回错误列表（空 = 通过）。"""
    errs = []
    if len(words) < WORDS:
        return ["长度不足：%d 个 u16 < %d" % (len(words), WORDS)]
    raw = struct.pack("<%dH" % WORDS, *words)
    g = lambda off: words[off // 2]
    if g(0x000) != MAGIC:
        errs.append("起始标记错")
    if g(0x150) != MAGIC:
        errs.append("结束标记错")
    if struct.unpack_from("<I", raw, 4)[0] != zlib.crc32(raw[CRC_START:CRC_END]) & 0xFFFFFFFF:
        errs.append("CRC 不符")
    if g(0x00C) != 2:
        errs.append("模式不是 2（本检查只覆盖多分区模式）")
        return errs
    for name, comp, unc, csize, usize in (
            ("横向", 0x050, 0x03C, g(0x018), g(0x01C)),
            ("纵向", 0x090, 0x046, g(0x01A), g(0x01E))):
        c = [g(comp + 2 * i) for i in range(5)]
        u = [g(unc + 2 * i) for i in range(5)]
        if c != sorted(c) or u != sorted(u):
            errs.append(name + "边界不是单调不减")
        if c[4] != csize:
            errs.append("%s压缩边界末项 %d 不等于压缩尺寸 %d" % (name, c[4], csize))
        if u[4] != usize:
            errs.append("%s展开边界末项 %d 不等于展开尺寸 %d" % (name, u[4], usize))
        widths_c = [c[0]] + [c[i] - c[i - 1] for i in range(1, 5)]
        widths_u = [u[0]] + [u[i] - u[i - 1] for i in range(1, 5)]
        for i, k in enumerate((4, 2, 1, 2, 4)):
            if widths_c[i] >= 0 and widths_u[i] != widths_c[i] * k:
                errs.append("%s第 %d 区展开宽 %d 不等于压缩宽 %d × %d" % (name, i, widths_u[i], widths_c[i], k))
    return errs


def place_row(left_px, right_px, width=LINK_W):
    """按合成器的画法摆一行：左眼占列 0..1375，右眼占列 width/2..width/2+1375，其余列不写（这里填 0）。"""
    row = bytearray(width * 4)
    row[0:len(left_px)] = left_px
    half = width // 2
    row[half * 4:half * 4 + len(right_px)] = right_px
    return bytes(row)


def describe(name, kind, words, pixels, note):
    raw = struct.pack("<%dH" % len(words), *words)
    dec, perr = decode_pixels(pixels)
    return dict(
        name=name, kind=kind, note=note,
        struct_bytes=len(raw), u16_count=len(words), pixel_count=len(pixels) // 4,
        crc32="%08x" % struct.unpack_from("<I", raw, 4)[0] if len(raw) >= 8 else None,
        words_hex=raw.hex(),
        expect_errors=perr + (check(dec) if not perr or len(dec) >= WORDS else []),
    )


def samples():
    out = []
    # 1. 最小有效：默认分块，注视点在屏幕中心
    ax, ay = Axis(**DEFAULT_X).update(0.0), Axis(**DEFAULT_Y).update(-0.0)
    w, _ = seal(build_words(ax, ay))
    px = encode_pixels(w)
    out.append((describe("minimal-valid", "valid", w, px,
                         "默认分块，注视点 (0,0)。检查应全部通过。"), px))
    # 1b. 有效：注视点偏到右下角，边界贴边
    ax, ay = Axis(**DEFAULT_X).update(0.9), Axis(**DEFAULT_Y).update(-0.9)
    w, _ = seal(build_words(ax, ay))
    px = encode_pixels(w)
    out.append((describe("valid-gaze-corner", "valid", w, px,
                         "注视点 (0.9, 0.9)，传给纵/横两个方向的是 (0.9, -0.9)。压缩尺寸不变，边界移动。"), px))
    # 2. 截断：只有前一半像素；以及只差最后一个 u16
    ax, ay = Axis(**DEFAULT_X).update(0.0), Axis(**DEFAULT_Y).update(0.0)
    w, _ = seal(build_words(ax, ay))
    px = encode_pixels(w)
    out.append((describe("truncated-half", "truncated", w[:WORDS // 2], px[:PIXELS * 2],
                         "只有 688 个像素（86 个 u16）。结束标记和后半段缺失，必须拒绝。"), px[:PIXELS * 2]))
    cut = (0x150 // 2) * 8 * 4
    out.append((describe("truncated-before-end-marker", "truncated", w[:0x150 // 2], px[:cut],
                         "CRC 覆盖的范围完整，但结束标记之前截断（1344 个像素）。只验 CRC 不验长度的解码器会放过它。"), px[:cut]))
    # 3. 越界：CRC 正确，但字段取值不合法
    bad = list(w)
    bad[0x058 // 2] = 2080 + 64            # 横向压缩边界末项超出压缩宽
    bad, _ = seal(bad)
    out.append((describe("oob-compressed-end", "out-of-range", bad, encode_pixels(bad),
                         "横向压缩边界末项 2144 > 压缩宽 2080，CRC 重新算过。必须靠范围检查拒绝。"), encode_pixels(bad)))
    bad = list(w)
    bad[0x03E // 2], bad[0x040 // 2] = bad[0x040 // 2], bad[0x03E // 2]   # 展开边界乱序
    bad, _ = seal(bad)
    out.append((describe("oob-nonmonotonic", "out-of-range", bad, encode_pixels(bad),
                         "横向展开边界第 1、2 项对调，不再单调。CRC 正确。"), encode_pixels(bad)))
    bad = list(w)
    bad[0x048 // 2] = 3840 + 128           # 纵向展开边界超出展开高
    bad[0x04E // 2] = 3840 + 128
    bad, _ = seal(bad)
    out.append((describe("oob-uncompressed-end", "out-of-range", bad, encode_pixels(bad),
                         "纵向展开边界超出展开高 3840。CRC 正确。"), encode_pixels(bad)))
    return out


def selftest():
    for gx in (-1.0, -0.7, -0.31, 0.0, 0.31, 0.7, 1.0):
        for gy in (-1.0, -0.5, 0.0, 0.5, 1.0):
            for s in (1, 2):
                ax = Axis(**DEFAULT_X).scaled(s).update(gx)
                ay = Axis(**DEFAULT_Y).scaled(s).update(-gy)
                assert ax.compressed_px()[4] == 2176 and ay.compressed_px()[4] == 2080
                assert ax.uncompressed_px()[4] == 3840 and ay.uncompressed_px()[4] == 3552
                w, _ = seal(build_words(ax, ay))
                assert check(w) == [], (gx, gy, s, check(w))
                dec, errs = decode_pixels(encode_pixels(w))
                assert dec == w and not errs
                assert ax.c[2] - ax.c[1] == ax.t1 and ay.c[2] - ay.c[1] == ay.t1
    ax, ay = Axis(**DEFAULT_X).update(0.0), Axis(**DEFAULT_Y).update(0.0)
    assert ax.compressed_px() == [160, 512, 1664, 2016, 2176]
    assert ax.uncompressed_px() == [640, 1344, 2496, 3200, 3840]
    assert ay.compressed_px() == [128, 480, 1600, 1952, 2080]
    assert ay.uncompressed_px() == [512, 1216, 2336, 3040, 3552]
    kinds = {}
    for d, _ in samples():
        kinds.setdefault(d["kind"], []).append(bool(d["expect_errors"]))
    assert kinds["valid"] == [False, False]
    assert all(kinds["truncated"]) and all(kinds["out-of-range"])
    row = place_row(encode_pixels(w), encode_pixels(w))
    assert len(row) == LINK_W * 4 and row[EYE_W * 4:EYE_W * 4 + 8] == row[0:8]
    print("selftest ok")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", help="把每个样本的 RGBA8 像素行写到这个目录")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        selftest()
        return 0
    res = samples()
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        for d, px in res:
            with open(os.path.join(a.out, d["name"] + ".rgba"), "wb") as f:
                f.write(px)
    json.dump([d for d, _ in res], sys.stdout, ensure_ascii=False, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
