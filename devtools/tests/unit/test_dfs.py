"""dfs：DPU 链路模式（DFS 实验格式）里开发工具自己的那一份——载体层（像素 ↔ 172 个值）、结构层的检查、
由图案定义直接算出的面板空间参考图、三类区域的划分和误差上限。不需要 docker 或虚拟机。

这里的“编码”（盒式平均）和“展开”（最近邻）是测试自己写的两个小函数，只为了造出可判的面板图；它们不是
合成器的编码器，也不是 Stage B 的解码器。"""
import struct
import sys
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import dfs as D  # noqa: E402

# 缩小的几何（编造的数，只为了算得快）：每眼链路 1376×64 → 面板 1696×144，5×5 分区，倍数 4、2、1、2、4
SMALL_EYE, SMALL_PANEL = (1376, 64), (1696, 144)
SMALL_X = ([128, 256, 1440, 1568, 1696], [32, 96, 1280, 1344, 1376])
SMALL_Y = ([32, 64, 80, 112, 144], [8, 24, 40, 56, 64])


def small_meta():
    e = [0] * D.N_ELEMS
    e[D.I_START] = e[D.I_END] = D.MARK
    e[4], e[5], e[D.I_FS_MODE] = 1, 1, 2
    e[D.I_EYE_W], e[D.I_EYE_H], e[D.I_OUT_W], e[D.I_OUT_H] = SMALL_EYE + SMALL_PANEL
    e[D.I_TCXO:D.I_TCXO + 5], e[D.I_TCXI:D.I_TCXI + 5] = SMALL_X
    e[D.I_TCYO:D.I_TCYO + 5], e[D.I_TCYI:D.I_TCYI + 5] = SMALL_Y
    e[D.I_SFX:D.I_SFX + 5] = e[D.I_SFY:D.I_SFY + 5] = [1024, 2048, 4096, 2048, 1024]
    D.set_crc(e)
    return e


def small_zones():
    return D.axis_zones(*SMALL_X), D.axis_zones(*SMALL_Y)


def box_encode(img, pw, zx, zy):
    """面板图 → 链路图：每个链路像素 = 它对应的 kx×ky 个面板像素的平均（四舍五入）。测试自己的实现。"""
    lw, lh = zx[-1][3], zy[-1][3]
    out = bytearray(lw * lh * 3)
    for yo0, _, yi0, yi1, ky in zy:
        for ly in range(yi0, yi1):
            for xo0, _, xi0, xi1, kx in zx:
                for lx in range(xi0, xi1):
                    acc = [0, 0, 0]
                    for dy in range(ky):
                        o = ((yo0 + (ly - yi0) * ky + dy) * pw + xo0 + (lx - xi0) * kx) * 3
                        for dx in range(kx):
                            acc[0] += img[o + dx * 3]
                            acc[1] += img[o + dx * 3 + 1]
                            acc[2] += img[o + dx * 3 + 2]
                    n = kx * ky
                    p = (ly * lw + lx) * 3
                    out[p:p + 3] = bytes((a + n // 2) // n for a in acc)
    return out, lw, lh


def nearest_unfold(link, lw, zx, zy):
    """链路图 → 面板图：每个面板像素取它所在块对应的那一个链路像素。测试自己的实现。"""
    pw, ph = zx[-1][1], zy[-1][1]
    out = bytearray(pw * ph * 3)
    for yo0, yo1, yi0, _, ky in zy:
        for py in range(yo0, yo1):
            ly = yi0 + (py - yo0) // ky
            for xo0, xo1, xi0, _, kx in zx:
                for px in range(xo0, xo1):
                    s = (ly * lw + xi0 + (px - xo0) // kx) * 3
                    d = (py * pw + px) * 3
                    out[d:d + 3] = link[s:s + 3]
    return out


class CarrierTest(unittest.TestCase):
    def test_bit_layout_follows_the_record(self):
        # 第 n 个像素承载第 n÷8 个值的第 2×(n mod 8) 位（R）和下一位（G）；两位都是 1 时 B 为 1；取值 0 或 255
        e = [0] * D.N_ELEMS
        e[0] = 0b01_10_11                      # 像素 0：两位都是 1；像素 1：只有高位；像素 2：只有低位
        e[3] = 0x8000                          # 第 3 个值的最高位 → 第 3×8+7 个像素的 G
        raw = D.encode_carrier(e)
        self.assertEqual(len(raw), D.CARRIER_PX * 3)
        self.assertEqual(D.CARRIER_PX, 1376)
        self.assertEqual(raw[0:9], bytes([255, 255, 255, 0, 255, 0, 255, 0, 0]))
        self.assertEqual(raw[(3 * 8 + 7) * 3:(3 * 8 + 7) * 3 + 3], bytes([0, 255, 0]))
        self.assertEqual(set(raw), {0, 255})

    def test_round_trip_at_an_offset_and_row(self):
        w, h, x0, row = 1400, 3, 20, 2
        px = bytearray(w * h * 3)
        vals = [(i * 2654435761) & 0xFFFF for i in range(D.N_ELEMS)]
        D.write_carrier(px, w, x0, row, vals)
        got, info = D.decode_carrier(bytes(px), w, h, x0, row)
        self.assertEqual(got, vals)
        self.assertEqual(info, {"pixels": 1376, "redundancy_err": 0})
        self.assertEqual(bytes(px[:(row * w + x0) * 3]), b"\x00" * ((row * w + x0) * 3))     # 别处没有动
        other, _ = D.decode_carrier(bytes(px), w, h, x0, 0)
        self.assertEqual(other, [0] * D.N_ELEMS)

    def test_threshold_and_redundancy(self):
        vals = D.default_meta()
        raw = bytearray(D.encode_carrier(vals))
        noisy = bytearray(127 if b == 0 else 128 for b in raw)                   # 推到阈值两侧仍然解得出
        self.assertEqual(D.decode_carrier(bytes(noisy), 1376, 1, 0, 0)[0], vals)
        raw[2] ^= 255                                                           # 第 0 个像素的 B 与两位的“与”不符
        got, info = D.decode_carrier(bytes(raw), 1376, 1, 0, 0)
        self.assertEqual((got, info["redundancy_err"]), (vals, 1))

    def test_out_of_image(self):
        px = bytes(1376 * 3)
        for x0, row in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            with self.assertRaises(D.DfsError):
                D.decode_carrier(px, 1376, 1, x0, row)

    def test_wide_values_cannot_survive_the_carrier(self):
        # 超出 16 位的值在载体里放不下：解出来的是低 16 位，查不出来——所以它不能做反向用例
        vals = D.default_meta()
        wide = list(vals)
        wide[D.I_TCXO] += 0x10000
        self.assertEqual(D.decode_carrier(D.encode_carrier(wide), 1376, 1, 0, 0)[0], vals)
        self.assertNotIn("wide", " ".join(D.MUTATIONS))


class StructureTest(unittest.TestCase):
    def test_default_meta_is_the_documented_preset(self):
        e = D.default_meta()
        self.assertEqual(len(e), 172)
        self.assertEqual((e[0], e[1], e[168], e[169:172]), (240, 0, 240, [0, 0, 0]))
        self.assertEqual(e[4:8], [1, 1, 2, 0])
        self.assertEqual(e[12:16], [2080, 2176, 3552, 3840])
        self.assertEqual(e[16:28], [0] * 12)                                    # 常量区：编码器写的是占位的 0
        self.assertEqual(e[28:30], [111, 120])
        self.assertEqual(e[30:35], [512, 1216, 2336, 3040, 3552])
        self.assertEqual(e[35:40], [640, 1344, 2496, 3200, 3840])
        self.assertEqual(e[40:45] + e[45:72], [128, 480, 1600, 1952, 2080] + [0] * 27)
        self.assertEqual(e[72:77] + e[77:104], [160, 512, 1664, 2016, 2176] + [0] * 27)
        self.assertEqual(e[104:109], [1024, 2048, 4096, 2048, 1024])
        self.assertEqual(e[136:141], [1024, 2048, 4096, 2048, 1024])
        m = D.check_meta(e, [2080, 2176], [3552, 3840])
        self.assertTrue(m["valid"], m["issues"])
        self.assertEqual(m["zones"]["x"], {"out": e[30:35], "in": e[40:45], "sf": e[104:109]})

    def test_crc_is_zlib_over_elements_4_to_167_little_endian(self):
        e = D.default_meta()
        blob = struct.pack("<164H", *e[4:168])
        self.assertEqual(len(blob), 328)
        self.assertEqual(D.meta_crc(e), zlib.crc32(blob) & 0xFFFFFFFF)
        self.assertEqual(e[2] | (e[3] << 16), D.meta_crc(e))                    # 低 16 位在元素 2，高 16 位在元素 3
        e2 = list(e)
        e2[0], e2[1], e2[168], e2[171] = 1, 2, 3, 4                              # 首尾标记不在 CRC 的覆盖范围里
        self.assertEqual(D.meta_crc(e2), D.meta_crc(e))

    def issues(self, e, eye=(2080, 2176), panel=(3552, 3840)):
        return [i["id"] for i in D.check_meta(e, eye, panel)["issues"]]

    def test_each_mutation_is_what_its_name_says(self):
        good = D.default_meta()
        self.assertEqual(self.issues(D.mutate_meta(good, "crc")), ["crc"])
        e = D.mutate_meta(good, "end-mark")
        self.assertEqual(self.issues(e), ["end-mark"])                           # CRC 照样对：只验 CRC 查不出来
        self.assertEqual(e[2] | (e[3] << 16), D.meta_crc(e))
        e = D.mutate_meta(good, "bounds")
        self.assertIn("monotonic", self.issues(e))
        self.assertNotIn("crc", self.issues(e))
        e = D.mutate_meta(good, "last-size")
        self.assertIn("last-size", self.issues(e))
        self.assertNotIn("crc", self.issues(e))
        e = D.mutate_meta(good, "zones")                                         # 错分区：元数据本身完全有效
        self.assertEqual(self.issues(e), [])
        self.assertNotEqual(e[30:35], good[30:35])
        self.assertEqual((e[34], e[44]), (3552, 2080))
        self.assertEqual(good, D.default_meta())                                 # 不改传进来的那一份
        with self.assertRaises(ValueError):
            D.mutate_meta(good, "nope")
        self.assertEqual(set(D.MUTATIONS), {"crc", "end-mark", "bounds", "last-size", "zones"})

    def test_other_checks(self):
        good = D.default_meta()

        def changed(**kw):
            e = list(good)
            for k, v in kw.items():
                e[int(k[1:])] = v
            D.set_crc(e)
            return e

        self.assertEqual(self.issues(good[:171]), ["count"])
        e = list(good)
        e[0] = 0
        self.assertEqual(self.issues(e), ["start-mark"])
        self.assertEqual(self.issues(changed(i6=0)), ["fs-mode"])
        self.assertEqual(self.issues(changed(i104=0)), ["sf-range"])              # 缩放比 0
        self.assertEqual(self.issues(changed(i104=8192)), ["sf-range"])           # 缩放比大于 1:1
        self.assertEqual(self.issues(changed(i104=2048)), ["zone-consistency"])   # 面板宽 × 缩放比 ≠ 链路宽 × 4096
        self.assertEqual(self.issues(changed(i12=2000)), ["declared-size"])
        self.assertEqual(self.issues(changed(i44=2000)), ["last-size", "zone-consistency"])
        self.assertIn("last-size", self.issues(good, panel=(3552, 3000)))
        # 零宽的分区不查缩放比（注视点偏到一边时最外一区是空的）：这里把 y 方向最后一区去掉
        e = changed(i39=3200, i76=2016, i140=0, i13=2016, i15=3200)
        self.assertEqual(self.issues(e, eye=(2080, 2016), panel=(3552, 3200)), [])

    def test_axis_zones_and_panel_point(self):
        zx = D.axis_zones([512, 1216, 2336, 3040, 3552], [128, 480, 1600, 1952, 2080])
        self.assertEqual(zx, [(0, 512, 0, 128, 4), (512, 1216, 128, 480, 2), (1216, 2336, 480, 1600, 1),
                              (2336, 3040, 1600, 1952, 2), (3040, 3552, 1952, 2080, 4)])
        self.assertEqual([D.panel_point(zx, v) for v in (0, 1, 128, 479, 480, 1376, 1600, 2079, 2080)],
                         [0, 4, 512, 1214, 1216, 2112, 2336, 3548, 3552])
        self.assertEqual(D.axis_zones([0, 100, 100, 100, 100], [0, 100, 100, 100, 100]), [(0, 100, 0, 100, 1)])
        self.assertEqual(D.axis_zones([90], [40])[0][4], 0)                      # 不整除：倍数记 0


class ReferenceTest(unittest.TestCase):
    def test_pattern_definition(self):
        w, h = 3840, 3552                      # 应用自己的图像（眼图转 90° 之前）
        c = D.dfsgrid_color
        self.assertEqual(c(w, h, 0, 10, 10), (0, 0, 255))                        # 左眼蓝底
        self.assertEqual(c(w, h, 1, 10, 10), (255, 0, 0))                        # 右眼红底
        for x, y in ((0, 10), (3, 10), (64, 10), (10, 67), (10, 128 + 64)):
            self.assertEqual(c(w, h, 0, x, y), (255, 255, 255), (x, y))          # 每 64 像素一条 4 像素宽的白线
        self.assertEqual(c(w, h, 0, 4, 4), (0, 0, 255))
        # 四角的绿块 128×128、间隔 256、离角 128：左上 1 个、右上 2 个、左下 3 个、右下 4 个
        green = (0, 255, 0)
        count = lambda ys, xs: sum(1 for x in xs if c(w, h, 0, x, ys) == green)   # noqa: E731
        top, bottom = 128 + 60, h - 256 + 60
        left = [128 + 256 * k + 60 for k in range(5)]
        right = [w - 256 - 256 * k + 60 for k in range(5)]
        self.assertEqual((count(top, left), count(top, right), count(bottom, left), count(bottom, right)), (1, 2, 3, 4))
        # 眼编号的黄块 256×256、间隔 512、居中：左眼 1 个、右眼 2 个
        mid = h // 2
        runs = lambda eye: sum(1 for x in range(8, w, 16) if c(w, h, eye, x, mid) == (255, 255, 0))   # noqa: E731
        self.assertEqual((runs(0), runs(1)), (16, 32))
        self.assertEqual(c(w, h, 0, 1930, mid), (255, 255, 0))
        self.assertEqual(c(w, h, 1, 1930, mid), (255, 0, 0))                     # 右眼两块之间是底色

    def test_rotation_right_puts_the_image_top_left_at_the_panel_top_right(self):
        ref = D.Reference(0, 3552, 3840, "right")
        self.assertEqual((ref.aw, ref.ah), (3840, 3552))
        self.assertEqual(ref.app_xy(3551, 0), (0, 0))                            # 图像的左上角 → 面板的右上角
        self.assertEqual(ref.app_xy(3551, 3839), (3839, 0))                      # 图像的右上角 → 面板的右下角
        self.assertEqual(ref.app_xy(0, 0), (0, 3551))                            # 图像的左下角 → 面板的左上角
        # 左上角那 1 个绿块（图像 x、y 都在 128–255）在面板的右上角
        self.assertEqual(ref.color(3551 - 190, 190), (0, 255, 0))
        self.assertNotEqual(ref.color(3551 - 190, 190 + 256), (0, 255, 0))       # 左上只有 1 个
        self.assertEqual(ref.color(3551 - 190, 3840 - 256 - 256 + 60), (0, 255, 0))   # 右上有 2 个：在面板的右下角
        self.assertEqual(ref.color(190, 190), (0, 255, 0))                       # 图像的左下角（3 个）在面板的左上角
        for rot, want in (("none", (5, 7)), ("left", (3840 - 1 - 7, 5)), ("180", (3552 - 1 - 5, 3840 - 1 - 7))):
            self.assertEqual(D.Reference(0, 3552, 3840, rot).app_xy(5, 7), want, rot)
        with self.assertRaises(D.DfsError):
            D.Reference(0, 3552, 3840, "sideways")
        with self.assertRaises(D.DfsError):
            D.Reference(0, 3552, 3840, "right", "bars")

    def test_cached_rows_equal_the_per_pixel_definition(self):
        for eye, rot in ((0, "right"), (1, "right"), (1, "left"), (0, "none"), (1, "180")):
            ref = D.Reference(eye, 3552, 3840, rot)
            for py in (0, 3, 4, 63, 64, 130, 200, 1600, 1791, 1792, 1919, 1920, 2047, 2048, 2304, 3583, 3584, 3700, 3839):
                row = ref.row(py)
                want = b"".join(bytes(ref.color(px, py)) for px in range(0, 3552, 7))
                self.assertEqual(b"".join(row[px * 3:px * 3 + 3] for px in range(0, 3552, 7)), want, (eye, rot, py))
        ref = D.Reference(0, 3552, 3840, "right")
        self.assertLess(len(ref._rows), 40)                                      # 行按内容共用，不是 3840 份

    def test_every_edge_is_on_a_multiple_of_four(self):
        # 上限的前提：这张图案在 4×4 的块里颜色不变（面板空间、两只眼都是）
        zx = D.axis_zones([512, 1216, 2336, 3040, 3552], [128, 480, 1600, 1952, 2080])
        zy = D.axis_zones([640, 1344, 2496, 3200, 3840], [160, 512, 1664, 2016, 2176])
        for eye in (0, 1):
            ref = D.Reference(eye, 3552, 3840, "right")
            for py in (0, 60, 64, 128, 252, 1788, 1792, 2044, 3584, 3836):
                for px in range(0, 3552, 4):
                    self.assertEqual(ref.block_range(px, py, zx[0], zy[0]), 0, (eye, px, py))
        self.assertEqual(ref.block_range(30, 10, (2, 3552, 0, 0, 4), zy[0]), 255)    # 块不对齐时跨过一条线


class RegionTest(unittest.TestCase):
    def test_classes_partition_the_panel(self):
        zx = D.axis_zones([512, 1216, 2336, 3040, 3552], [128, 480, 1600, 1952, 2080])
        segs = D._axis_segments(zx, 3552)
        self.assertEqual(segs[0][0], 0)
        self.assertEqual(segs[-1][1], 3552)
        self.assertTrue(all(a[1] == b[0] for a, b in zip(segs, segs[1:])))       # 不重不漏
        cls = {}
        for a, b, c, _ in segs:
            cls[c] = cls.get(c, 0) + b - a
        self.assertEqual(cls, {"b": 4 * 2 * D.BOUNDARY_PX, "c": 1120 - 2 * D.BOUNDARY_PX,
                               "p": 3552 - 1120 - 6 * D.BOUNDARY_PX})
        # 每条边界两侧各一段边界带
        self.assertEqual([s[2] for s in segs], ["p", "b", "b", "p", "b", "b", "c", "b", "b", "p", "b", "b", "p"])
        self.assertEqual(D.BOUNDARY_PX, 4)
        self.assertEqual(D.Q_LSB, 2)                                             # 上限是写定的数：改它要连文档一起改

    def test_exclusions(self):
        zx = D.axis_zones([512, 1216, 2336, 3040, 3552], [128, 480, 1600, 1952, 2080])
        zy = D.axis_zones([640, 1344, 2496, 3200, 3840], [160, 512, 1664, 2016, 2176])
        fc = {"mark": {"cell": 8, "origin": "bl", "panel_origin": "tl"}, "dfs": {"meta_row": "top", "exclude_top_rows": 16}}
        # 顶部 16 行（模型自己写的）；元数据行：链路第 0 行的 1376 个像素 → 面板 4 行 × 2112 列；
        # 帧号标记带：链路左下角 512×8 → 面板 1248×32，只在左眼
        self.assertEqual(D.exclusions(zx, zy, 0, fc), [(0, 3552, 0, 16), (0, 2112, 0, 4), (0, 1248, 3808, 3840)])
        self.assertEqual(D.exclusions(zx, zy, 1, fc), [(0, 3552, 0, 16), (0, 2112, 0, 4)])
        # 模型把自己的标记带画在面板左下角时（跟 frame-mark-origin 走的模型）：那 512×8 一块两只眼都不比
        fc3 = {"mark": {"cell": 8, "origin": "bl", "panel_origin": "bl"}, "dfs": {"meta_row": "top", "exclude_top_rows": 16}}
        self.assertEqual(D.exclusions(zx, zy, 1, fc3), [(0, 3552, 0, 16), (0, 512, 3832, 3840), (0, 2112, 0, 4)])
        self.assertEqual(D.exclusions(zx, zy, 0, fc3)[1], (0, 512, 3832, 3840))
        fc4 = {"mark": {"cell": 8, "origin": "bl"}, "dfs": {}}                      # 不写 panel_origin：和输入帧的带同一个位置
        self.assertIn((0, 512, 3832, 3840), D.exclusions(zx, zy, 1, fc4))
        fc2 = {"mark": {"cell": 8, "origin": "tl"}, "dfs": {"meta_row": "bottom"}}
        self.assertEqual(D.exclusions(zx, zy, 0, fc2), [(0, 3552, 0, 16), (0, 2112, 3836, 3840), (0, 1248, 0, 32)])


class AnalyseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.zx, cls.zy = small_zones()
        cls.pw, cls.ph = SMALL_PANEL
        cls.ref = D.Reference(0, cls.pw, cls.ph, "right")
        cls.img = cls.ref.image()
        link, lw, _ = box_encode(cls.img, cls.pw, cls.zx, cls.zy)
        cls.out = nearest_unfold(link, lw, cls.zx, cls.zy)

    def test_box_average_then_nearest_is_exact_for_this_pattern(self):
        self.assertEqual(bytes(self.out), self.img)                             # 边都在 4 的倍数上：没有误差
        st = D.analyse(bytes(self.out), self.pw, self.ph, self.ref, self.zx, self.zy)
        self.assertEqual(sum(st[c]["pixels"] for c in D.CLASSES), self.pw * self.ph)
        self.assertEqual(st["centre"]["pixels"], (1184 - 8) * (16 - 8))
        for c in D.CLASSES:
            self.assertEqual((st[c]["differing"], st[c]["max_abs"], st[c]["over_limit"], st[c]["truncated"],
                              st[c]["first_bad"], st[c]["mean_abs"]), (0, 0, 0, False, None, 0.0), c)

    def test_quantisation_margin(self):
        got = bytearray(self.out)
        x, y = 700, 72                                                          # 中心区
        p = (y * self.pw + x) * 3
        got[p] = got[p] + 2 if got[p] < 128 else got[p] - 2                     # 差 2 个灰阶：在余量内
        st = D.analyse(bytes(got), self.pw, self.ph, self.ref, self.zx, self.zy)
        self.assertEqual((st["centre"]["differing"], st["centre"]["max_abs"], st["centre"]["over_limit"]), (1, 2, 0))
        got[p] = got[p] + 1 if got[p] < 128 else got[p] - 1                     # 差 3 个：超过上限
        st = D.analyse(bytes(got), self.pw, self.ph, self.ref, self.zx, self.zy)
        self.assertEqual((st["centre"]["max_abs"], st["centre"]["over_limit"]), (3, 1))
        fb = st["centre"]["first_bad"]
        self.assertEqual((fb["x"], fb["y"], fb["limit"]), (x, y, 2))
        self.assertEqual((st["boundary"]["over_limit"], st["periphery"]["over_limit"]), (0, 0))

    def test_each_class_catches_its_own_pixels(self):
        for cls, (x, y) in (("centre", (700, 72)), ("boundary", (257, 72)), ("periphery", (40, 72)),
                            ("periphery", (700, 10)), ("boundary", (700, 78))):
            got = bytearray(self.out)
            p = (y * self.pw + x) * 3
            got[p + 1] ^= 0x80
            st = D.analyse(bytes(got), self.pw, self.ph, self.ref, self.zx, self.zy)
            self.assertEqual({c: st[c]["over_limit"] for c in D.CLASSES},
                             {c: (1 if c == cls else 0) for c in D.CLASSES}, (cls, x, y))

    def test_excluded_rectangles_are_not_compared(self):
        got = bytearray(self.out)
        for x in range(0, 300):
            got[(1 * self.pw + x) * 3] ^= 0xFF
        st = D.analyse(bytes(got), self.pw, self.ph, self.ref, self.zx, self.zy)
        self.assertGreater(sum(st[c]["over_limit"] for c in D.CLASSES), 0)
        st = D.analyse(bytes(got), self.pw, self.ph, self.ref, self.zx, self.zy, [(0, 300, 0, 2)])
        self.assertEqual(sum(st[c]["over_limit"] for c in D.CLASSES), 0)
        self.assertEqual(sum(st[c]["pixels"] for c in D.CLASSES), self.pw * self.ph - 600)

    def test_wrong_zones_show_up_in_the_centre(self):
        # 错分区：用左移了的分区去展开同一幅链路图 → 中心区整片对不上
        link, lw, _ = box_encode(self.img, self.pw, self.zx, self.zy)
        bad_x = D.axis_zones([64, 192, 1376, 1504, 1696], [16, 80, 1264, 1328, 1376])   # 左移 16 个链路像素，仍然自洽
        self.assertEqual([z[4] for z in bad_x], [4, 2, 1, 2, 4])
        out = nearest_unfold(link, lw, bad_x, self.zy)
        st = D.analyse(bytes(out), self.pw, self.ph, self.ref, bad_x, self.zy)
        self.assertGreater(st["centre"]["over_limit"], 0)
        self.assertEqual(st["centre"]["max_abs"], 255)
        self.assertIsNotNone(st["centre"]["first_bad"])

    def test_limit_follows_the_block_range_when_edges_do_not_align(self):
        # 分区的块不对齐到网格线时，盒式平均会抹开一条线：误差大，但不超过“2 + 块内取值范围”
        pw, ph = 226, 8
        zx = D.axis_zones([62, 126, 226, 226, 226], [31, 47, 147, 147, 147])     # 2:1、4:1（从 62 起，跨过第 64 列的线）、1:1
        zy = D.axis_zones([ph] * 5, [ph] * 5)
        self.assertEqual([z[4] for z in zx], [2, 4, 1])
        ref = D.Reference(0, pw, ph, "none")
        link, lw, _ = box_encode(ref.image(), pw, zx, zy)
        out = nearest_unfold(link, lw, zx, zy)
        st = D.analyse(bytes(out), pw, ph, ref, zx, zy)
        self.assertGreater(max(st[c]["max_abs"] for c in D.CLASSES), 100)
        self.assertEqual([st[c]["over_limit"] for c in D.CLASSES], [0, 0, 0])
        self.assertEqual(ref.block_range(63, 4, zx[1], zy[0]), 255)
        self.assertEqual(ref.block_range(70, 4, zx[1], zy[0]), 0)
        # 同一幅图在 1:1 的区里错开一个像素：那里的上限就是 2
        shifted = bytearray(out)
        for y in range(ph):
            shifted[(y * pw + 127) * 3:(y * pw + 226) * 3] = out[(y * pw + 126) * 3:(y * pw + 225) * 3]
        st = D.analyse(bytes(shifted), pw, ph, ref, zx, zy)
        self.assertGreater(st["centre"]["over_limit"], 0)

    def test_truncated_analysis_is_reported(self):
        got = bytearray(self.out)
        for y in (70, 71, 72, 73):
            for x in range(600, 900):
                got[(y * self.pw + x) * 3 + 2] ^= 0xFF
        with mock.patch.object(D, "ANALYSE_BUDGET", 100):
            st = D.analyse(bytes(got), self.pw, self.ph, self.ref, self.zx, self.zy)
        self.assertTrue(st["centre"]["truncated"])                               # 没有逐个算完：判定时不算通过
        self.assertEqual(st["centre"]["max_abs"], 255)

    def test_budget_is_per_class(self):
        # 整幅都不对时外围先被扫到：它用完自己的份额，中心区照样逐个算完
        got = bytearray(self.out)
        for i in range(2, len(got), 3):
            got[i] ^= 0xFF
        with mock.patch.object(D, "ANALYSE_BUDGET", 10000):
            st = D.analyse(bytes(got), self.pw, self.ph, self.ref, self.zx, self.zy)
        self.assertTrue(st["periphery"]["truncated"])
        self.assertFalse(st["centre"]["truncated"])
        self.assertEqual(st["centre"]["over_limit"], st["centre"]["pixels"])
        self.assertEqual(st["centre"]["first_bad"]["limit"], 2)

    def test_size_mismatch(self):
        with self.assertRaises(D.DfsError):
            D.analyse(bytes(3 * 4), 2, 2, self.ref, self.zx, self.zy)

    def test_worst_merges_frames(self):
        a = D.analyse(bytes(self.out), self.pw, self.ph, self.ref, self.zx, self.zy)
        got = bytearray(self.out)
        got[(72 * self.pw + 700) * 3] ^= 0xFF
        b = D.analyse(bytes(got), self.pw, self.ph, self.ref, self.zx, self.zy)
        w = D.worst([a, None, b])
        self.assertEqual((w["centre"]["frames"], w["centre"]["max_abs"], w["centre"]["over_limit"]), (2, 255, 1))
        self.assertEqual(w["centre"]["first_bad"]["x"], 700)
        self.assertEqual(w["periphery"]["over_limit"], 0)
        self.assertEqual(D.worst([]), {})


class ContentTest(unittest.TestCase):
    def test_panel_eye_reads_the_picture(self):
        left = D.Reference(0, 3552, 3840, "right").image()
        right = D.Reference(1, 3552, 3840, "right").image()
        self.assertEqual(D.panel_eye(left, 3552, 3840), "L")
        self.assertEqual(D.panel_eye(right, 3552, 3840), "R")
        self.assertEqual(D.panel_eye(D.Reference(1, 3552, 3840, "left").image(), 3552, 3840), "R")   # 不依赖旋转方向
        self.assertIsNone(D.panel_eye(bytes(3552 * 3840 * 3), 3552, 3840))
        # 底色是左眼的、黄块却有两个：两样对不上 → 不认
        mixed = bytearray(left)
        row = 1920 * 3552 * 3
        mixed[row + 2500 * 3:row + 2700 * 3] = bytes([255, 255, 0]) * 200
        self.assertIsNone(D.panel_eye(bytes(mixed), 3552, 3840))
        # 中心行、中心列都换成右眼的内容：读到的就是右眼（判的是画面内容）
        swapped = bytearray(left)
        swapped[row:row + 3552 * 3] = right[row:row + 3552 * 3]
        for y in range(3840):
            swapped[(y * 3552 + 1776) * 3:(y * 3552 + 1776) * 3 + 3] = right[(y * 3552 + 1776) * 3:(y * 3552 + 1776) * 3 + 3]
        self.assertEqual(D.panel_eye(bytes(swapped), 3552, 3840), "R")

    def test_link_content(self):
        w, h = 416, 216

        def frame(a, b):
            row = bytes(a) * (w // 2) + bytes(b) * (w // 2)
            return row * h

        blue, red = (0, 0, 255), (255, 0, 0)
        self.assertEqual(D.link_content(frame(blue, red), w, h), "LR")
        self.assertEqual(D.link_content(frame(red, blue), w, h), "RL")
        self.assertEqual(D.link_content(frame(blue, blue), w, h), "LL")
        self.assertIsNone(D.link_content(frame(blue, (0, 0, 0)), w, h))
        self.assertIsNone(D.link_content(frame((255, 255, 255), red), w, h))


if __name__ == "__main__":
    unittest.main()
