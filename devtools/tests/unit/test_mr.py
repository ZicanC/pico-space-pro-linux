"""mr：MR 透视（实验格式）里开发工具自己算期望值的那一份——图案、混合公式、相机目录、选帧、平面单应、虚拟时钟、
断流的预期、对载体和面板的抽样比较。不需要 docker 或虚拟机；相机目录是测试自己造的小图。"""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import mr as M  # noqa: E402

IV72, IV90 = 13888889, 11111111
POSE0 = {"p": [0.0, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]}
EW, EH = 512, 1024            # 一只眼的图像（比真的小，够放下图案的每一种区域）


def cam_image(n, w=64, h=48):
    """第 n 个相机帧：每个像素的颜色都不同，而且跟 n 有关。"""
    return b"P6\n%d %d\n255\n" % (w, h) + bytes(v for y in range(h) for x in range(w)
                                                 for v in ((x * 4 + n) % 256, (y * 5 + 3 * n) % 256, (x + y + 7 * n) % 256))


def make_camera(d, exposures=8, every=4, shift_x=0.0, cams=2):
    """一个相机目录：每 every 个显示帧曝光一次；头部每个显示帧沿 +X 走 shift_x 米。"""
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    intr = {"w": 64, "h": 48, "fx": 64.0, "fy": 64.0, "cx": 32.0, "cy": 24.0}
    calib = {"plane_m": 2.0, "cameras": [dict(intr, id=i, pose=POSE0) for i in range(cams)],
             "eyes": [dict(intr, pose=POSE0) for _ in range(2)]}
    (d / "calib.json").write_text(json.dumps(calib))
    recs, n = [], 0
    for k in range(exposures):
        for c in range(cams):
            n += 1
            t = k * every * IV72
            name = "cam%d-%06d.ppm" % (c, n)
            (d / name).write_bytes(cam_image(n))
            recs.append({"cam_frame": n, "sim_time_ns": t, "camera_id": c, "image": name,
                         "pose": {"p": [shift_x * k * every, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]}})
    (d / "camera.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    (d / "head.jsonl").write_text("".join(json.dumps({"t": i * IV72, "p": [shift_x * i, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]})
                                          + "\n" for i in range(exposures * every)))
    return d


def frames(nums, start_seq=0):
    return [{"kind": "frame", "seq": start_seq + i, "frame_no": n} for i, n in enumerate(nums)]


def build_panel(cam, eye, expect, t, invert=False, gamma=None):
    """面板应有的样子，逐像素：混合(图案, 重投影后的相机像素)。测试自己的慢实现（只借用 mr 的图案、公式和矩阵）。"""
    rec = next(r for r in cam.records[expect["camera"]] if r["cam_frame"] == expect["cam_frame"])
    minv, e, c = cam.inverse_map(eye, expect["camera"], rec, t)
    cw, ch, img = cam.image(expect["image"])
    out = bytearray(EW * EH * 3)
    for y in range(EH):
        vy = ((y + 0.5) * e["h"] / EH - e["cy"]) / e["fy"]
        for x in range(EW):
            rgba = M.pattern(EW, EH, eye, x, y)
            a = 255 - rgba[3] if invert else rgba[3]
            g = M.premultiplied(rgba)
            col = (0, 0, 0)
            if a != 255:
                vx = ((x + 0.5) * e["w"] / EW - e["cx"]) / e["fx"]
                u = [minv[k][0] * vx + minv[k][1] * vy + minv[k][2] for k in range(3)]
                cu, cv = math.floor(c["fx"] * (u[0] / u[2]) + c["cx"]), math.floor(c["fy"] * (u[1] / u[2]) + c["cy"])
                if 0 <= cu < cw and 0 <= cv < ch:
                    col = img[(cv * cw + cu) * 3:(cv * cw + cu) * 3 + 3]
            v = [M.blend(g[i], a, col[i]) for i in range(3)]
            if gamma:
                v = [gamma[i][v[i]] for i in range(3)]
            out[(y * EW + x) * 3:(y * EW + x) * 3 + 3] = bytes(v)
    return bytes(out)


class PatternTest(unittest.TestCase):
    def test_regions_of_the_documented_pattern(self):
        P = lambda e, x, y: M.pattern(1776, 3840, e, x, y)       # noqa: E731
        self.assertEqual(P(0, 10, 10), (0, 0, 0, 0))                           # 透明背景
        self.assertEqual(P(0, 70, 70), (255, 255, 255, 255))                   # 左上角 1 个角标
        self.assertEqual(P(0, 200, 70), (0, 0, 0, 0))
        self.assertEqual([P(0, 1776 - 128 - 128 * k + 5, 70)[3] for k in range(3)], [255, 255, 0])      # 右上 2 个
        self.assertEqual([P(0, 64 + 128 * k + 5, 3840 - 100)[3] for k in range(4)], [255, 255, 255, 0])  # 左下 3 个
        # 窗口：x 192–1088，y 704–2112（1/16 的倍数向下取到 64 的倍数）；标题栏 64 行白
        self.assertEqual((P(0, 191, 800)[3], P(0, 192, 800), P(0, 1087, 2111)[3], P(0, 1088, 800)[3], P(0, 500, 2112)[3]),
                         (0, (0, 255, 255, 255), 255, 0, 0))
        self.assertEqual((P(0, 500, 704), P(0, 500, 767), P(0, 500, 768)), ((255,) * 4, (255,) * 4, (0, 255, 255, 255)))
        self.assertEqual(P(1, 500, 1500), (255, 255, 0, 255))                  # 右眼的窗口是黄的
        # 黑块：窗口左上角往右、往下各 128 起，128×128，间隔 256：左眼 1 个，右眼 2 个
        self.assertEqual((P(0, 330, 840), P(0, 590, 840), P(1, 590, 840)), ((0, 0, 0, 255), (0, 255, 255, 255), (0, 0, 0, 255)))
        # 半透明区：x 640–1536，y 2624–3328，Alpha 128；左半白、右半绿
        self.assertEqual((P(0, 700, 2700), P(0, 1200, 2700), P(0, 639, 2700)[3], P(0, 700, 3328)[3]),
                         ((255, 255, 255, 128), (0, 255, 0, 128), 0, 0))
        self.assertEqual([M.region_of(a) for a in (0, 128, 255)], ["transparent", "half", "opaque"])

    def test_carrier_values_and_blend_formula(self):
        self.assertEqual(M.premultiplied((255, 255, 255, 128)), (128, 128, 128))   # 半透明的白在左半是 128
        self.assertEqual(M.premultiplied((0, 255, 0, 128)), (0, 128, 0))
        self.assertEqual(M.premultiplied((0, 255, 255, 255)), (0, 255, 255))
        self.assertEqual(M.premultiplied((9, 9, 9, 0)), (0, 0, 0))
        for c in (0, 1, 77, 200, 255):
            self.assertEqual(M.blend(40, 255, c), 40)                              # 全不透明：就是图形
            self.assertEqual(M.blend(0, 0, c), c)                                  # 全透明：就是相机
        self.assertEqual(M.blend(128, 128, 200), 128 + (127 * 200 + 127) // 255)   # 半透明：公式
        self.assertEqual(M.blend(128, 128, 200), 228)
        self.assertEqual(M.blend(200, 0, 200), 255)                                # 超过 255 夹住
        self.assertEqual((M.Q_LSB, M.HALF_LIMIT, M.CAM_NEIGHBOUR, M.STEP), (2, 4, 1, 8))   # 容差是写定的数

    def test_link_content(self):
        w, h = 4 * EW, EH

        def link(eyes):
            px = bytearray(w * h * 3)
            for i, e in enumerate(eyes):
                for y in range(0, h, 2):
                    for x in range(0, EW, 2):
                        px[(y * w + i * EW + x) * 3:(y * w + i * EW + x) * 3 + 3] = bytes(M.premultiplied(M.pattern(EW, EH, e, x, y)))
            return bytes(px)

        probe = lambda eyes: M.link_content(link(eyes), w, h, EW)      # noqa: E731
        self.assertEqual(probe((0, 1)), None)                                      # 隔一个像素才有值：抽样点落在空的地方
        full = bytearray(w * h * 3)
        for i, e in enumerate((0, 1)):
            for y in range(h):
                row = b"".join(bytes(M.premultiplied(M.pattern(EW, EH, e, x, y))) for x in range(EW))
                full[(y * w + i * EW) * 3:(y * w + (i + 1) * EW) * 3] = row
        self.assertEqual(M.link_content(bytes(full), w, h, EW), "LR")
        self.assertIsNone(M.link_content(bytes(w * h * 3), w, h, EW))               # 清屏帧：不是这张图案


class CameraTest(unittest.TestCase):
    def test_pick_head_and_identity_mapping(self):
        with tempfile.TemporaryDirectory() as d:
            cam = M.Camera(make_camera(d))
            self.assertEqual((cam.camera_for(0), cam.camera_for(1), cam.plane_m), (0, 1, 2.0))
            self.assertEqual(cam.pick(0, 0)["cam_frame"], 1)
            self.assertEqual(cam.pick(1, 4 * IV72 - 1)["cam_frame"], 2)             # 下一次曝光之前还是上一条
            self.assertEqual(cam.pick(1, 4 * IV72)["cam_frame"], 4)
            self.assertIsNone(cam.pick(0, -1))
            self.assertEqual(cam.head_at(5 * IV72 + 3)["sim_time_ns"], 5 * IV72)   # 取之前最新的一条，不插值；字段 t 也认
            # 位姿相同、内参相同：单应是恒等的，面板像素 (x, y) 取相机像素 floor((x + 0.5) × 64 / 面板宽)
            minv, e, c = cam.inverse_map(0, 0, cam.pick(0, 0), 0)
            for i in range(3):
                for j in range(3):
                    self.assertAlmostEqual(minv[i][j], 1.0 if i == j else 0.0)
            w, h, img = cam.image("cam0-000001.ppm")
            self.assertEqual((w, h, len(img)), (64, 48, 64 * 48 * 3))
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(M.MrError):
                M.Camera(d)

    def test_head_translation_shifts_by_f_t_over_d(self):
        # 头部在曝光之后沿 +X 走了 0.0625 m，平面在 2 m，fx = 64：画面在眼里往左移 64 × 0.0625 / 2 = 2 个像素，
        # 也就是眼像素 x 取相机像素 x + 2
        with tempfile.TemporaryDirectory() as d:
            cam = M.Camera(make_camera(d, shift_x=0.0625))
            rec = cam.pick(0, 0)
            minv, e, c = cam.inverse_map(0, 0, rec, 1 * IV72)                       # 显示时刻晚一个显示帧
            u = [minv[k][0] * 0.0 + minv[k][1] * 0.0 + minv[k][2] for k in range(3)]
            self.assertAlmostEqual(c["fx"] * u[0] / u[2] + c["cx"], 32.0 + 2.0)
            self.assertAlmostEqual(c["fy"] * u[1] / u[2] + c["cy"], 24.0)

    def test_derive_shifts_time_and_drops_an_exposure(self):
        with tempfile.TemporaryDirectory() as d:
            src = make_camera(Path(d) / "src", exposures=8)
            info = M.derive_camera_dir(src, Path(d) / "dst", 4 * IV72, [8 * IV72], 20 * IV72)
            cam = M.Camera(Path(d) / "dst")
            times = sorted({r["sim_time_ns"] for r in cam.records[0]})
            self.assertEqual(times, [0, 4 * IV72, 12 * IV72, 16 * IV72])            # 减去 t0；第 8 帧时刻的那次曝光没有了
            self.assertEqual(info["dropped_cam_frames"], [7, 8])
            self.assertEqual(cam.records[0][0]["cam_frame"], 3)                      # 相机帧号不改
            self.assertEqual(cam.head[0]["sim_time_ns"], 0)
            self.assertTrue((Path(d) / "dst" / "cam0-000003.ppm").is_file())
            self.assertFalse((Path(d) / "dst" / "cam0-000007.ppm").exists())
            self.assertEqual(json.loads((Path(d) / "dst" / "derived.json").read_text())["t0_ns"], 4 * IV72)
            # 来源的摘要记下来（模拟器会在原地重新渲染）：同样的来源得到同样的摘要
            again = M.derive_camera_dir(src, Path(d) / "dst2", 4 * IV72, [8 * IV72], 20 * IV72)
            self.assertEqual((again["images_sha256"], again["source_camera_jsonl_sha256"]),
                             (info["images_sha256"], info["source_camera_jsonl_sha256"]))
            self.assertEqual(len(info["images_sha256"]), 64)
            with self.assertRaises(M.MrError):
                M.derive_camera_dir(src, Path(d) / "x", 10 ** 12, [], 10)


class TimelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cam = M.Camera(make_camera(self.tmp.name, exposures=12))

    def tearDown(self):
        self.tmp.cleanup()

    def test_clock_rules(self):
        t = lambda evs: [f["t"] for f in M.timeline(evs, self.cam)]      # noqa: E731
        self.assertEqual(t(frames([1, 2, 3])), [0, IV72, 2 * IV72])                 # 第 n 帧在 (n − 1) × 间隔
        self.assertEqual(t(frames([5, 6, 9])), [4 * IV72, 5 * IV72, 8 * IV72])      # 第一帧不是 1；中间缺帧按帧号差
        evs = frames([1, 2]) + [{"kind": "hz", "hz": 90}] + frames([3, 4], 2)
        self.assertEqual(t(evs), [0, IV72, IV72 + IV90, IV72 + 2 * IV90])           # 切换后每帧一个新间隔
        self.assertEqual([f["hz"] for f in M.timeline(evs, self.cam)], [72, 72, 90, 90])
        self.assertEqual(t(frames([1, 2, 3, 1, 2])), [0, IV72, 2 * IV72, 3 * IV72, 4 * IV72])   # 帧号重启：时间不倒退
        self.assertEqual(t(frames([1, 2, -1])), [0, IV72, 2 * IV72])                # 没有编号的帧：一个间隔之后
        evs = frames([1, 2]) + [{"kind": "hz", "hz": 90}, {"kind": "svc-reset"}] + frames([7], 2)
        self.assertEqual(t(evs), [0, IV72, 6 * IV90])                               # 复位后的第一帧在 (帧号 − 1) × 当时的间隔

    def test_selection_reuse_and_stall(self):
        tl = M.timeline(frames(list(range(1, 11))), self.cam, stall=5)
        L = [f["eyes"]["L"] for f in tl]
        self.assertEqual([e["cam_frame"] for e in L], [1, 1, 1, 1, 3, 3, 3, 3, 5, 5])   # 每 4 个显示帧一条新的
        self.assertEqual([e["no_new"] for e in L], [0, 1, 2, 3, 0, 1, 2, 3, 0, 1])
        self.assertFalse(any(e["stalled"] for e in L))                              # 门限 5：正常的复用不算断流
        self.assertEqual([f["eyes"]["R"]["cam_frame"] for f in tl][:5], [2, 2, 2, 2, 4])  # 右眼走 1 号相机
        self.assertTrue(any(e["stalled"] for e in [f["eyes"]["L"] for f in M.timeline(frames(list(range(1, 11))), self.cam, stall=3)]))
        # 去掉第 5 帧时刻的那次曝光：第 6 帧起断流（连续 5 帧没有新的），第 9 帧恢复
        gap = Path(self.tmp.name) / "gap"
        M.derive_camera_dir(Path(self.tmp.name), gap, 0, [4 * IV72], 40 * IV72)
        tl = M.timeline(frames(list(range(1, 12))), M.Camera(gap), stall=5)
        L = [f["eyes"]["L"] for f in tl]
        self.assertEqual([e["stalled"] for e in L], [False] * 5 + [True] * 3 + [False] * 3)
        self.assertEqual([e["recovered"] for e in L].index(True), 8)
        self.assertEqual([e["hold_t"] for e in L][5:8], [5 * IV72] * 3)             # 保持的是判定断流那一帧的相机画面
        self.assertIsNone(L[8]["hold_t"])
        self.assertEqual(M.timeline(frames([1]), M.Camera(gap), stall=0)[0]["eyes"]["L"]["stalled"], False)
        # 显示服务复位：断流状态忘掉
        evs = frames(list(range(1, 8))) + [{"kind": "svc-reset"}] + frames([8], 7)
        self.assertFalse(M.timeline(evs, M.Camera(gap), stall=5)[-1]["eyes"]["L"]["stalled"])


class CompareTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cam = M.Camera(make_camera(cls.tmp.name, exposures=6, shift_x=0.03))
        cls.tl = M.timeline(frames(list(range(1, 9))), cls.cam, stall=5)
        cls.f = cls.tl[6]                                # 第 7 帧：用的是第 5 帧时刻曝光的相机帧，头部又走了两帧
        cls.exp = cls.f["eyes"]["L"]
        cls.panel = build_panel(cls.cam, 0, cls.exp, cls.f["t"])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def check(self, px, exp=None, **kw):
        return M.check_panel(px, EW, EH, 0, self.cam, exp or self.exp, self.f["t"], **kw)

    def test_panel_matches_and_every_region_is_sampled(self):
        r = self.check(self.panel)
        self.assertEqual({k: (r[k]["bad"], r[k]["max_abs"], r[k]["neighbour"]) for k in M.REGIONS},
                         {k: (0, 0, 0) for k in M.REGIONS})
        self.assertTrue(all(r[k]["samples"] > 100 for k in M.REGIONS), r)
        self.assertEqual(sum(r[k]["samples"] for k in M.REGIONS), (EW // 8) * ((EH - 16) // 8))    # 顶部 16 行不比

    def test_faults_land_in_their_regions(self):
        r = self.check(build_panel(self.cam, 0, self.exp, self.f["t"], invert=True))       # Alpha 反相
        self.assertGreater(r["transparent"]["bad"], 0)
        self.assertGreater(r["opaque"]["bad"], 0)
        self.assertIsNotNone(r["transparent"]["first_bad"])
        stale = self.tl[2]["eyes"]["L"]                                                    # 换成更早的那一条相机帧
        self.assertNotEqual(stale["cam_frame"], self.exp["cam_frame"])
        r = self.check(build_panel(self.cam, 0, stale, self.f["t"]))
        self.assertGreater(r["transparent"]["bad"], 0)
        self.assertEqual(r["opaque"]["bad"], 0)                                            # 不透明区不受相机影响
        r = M.check_panel(self.panel, EW, EH, 1, self.cam, self.f["eyes"]["R"], self.f["t"])   # 左眼的面板当成右眼
        self.assertGreater(r["opaque"]["bad"], 0)                                          # 窗口的颜色、黑块个数分左右眼

    def test_tolerances(self):
        px = bytearray(self.panel)
        x, y = 4, 100                                      # 全透明区的一个抽样点
        p = (y * EW + x) * 3
        px[p] = px[p] + 2 if px[p] < 250 else px[p] - 2
        self.assertEqual(self.check(bytes(px))["transparent"]["bad"], 0)                   # 差 2：在上限内
        px[p + 1] ^= 0x80                                   # 差得多（相邻的相机像素也对不上）：超限，报出是哪个点
        r = self.check(bytes(px))
        self.assertEqual((r["transparent"]["bad"], r["transparent"]["first_bad"]["x"], r["transparent"]["first_bad"]["y"]), (1, x, y))
        # 相机取样差一个像素：算对上，但单独计数。把这个点换成它右边那个相机像素混出来的值
        px = bytearray(self.panel)
        rec = self.cam.pick(0, self.exp["expose"])
        minv, e, c = self.cam.inverse_map(0, 0, rec, self.f["t"])
        vx, vy = ((x + 0.5) * e["w"] / EW - e["cx"]) / e["fx"], ((y + 0.5) * e["h"] / EH - e["cy"]) / e["fy"]
        u = [minv[k][0] * vx + minv[k][1] * vy + minv[k][2] for k in range(3)]
        cu, cv = math.floor(c["fx"] * u[0] / u[2] + c["cx"]) + 1, math.floor(c["fy"] * u[1] / u[2] + c["cy"])
        cw, _, img = self.cam.image(self.exp["image"])
        px[p:p + 3] = img[(cv * cw + cu) * 3:(cv * cw + cu) * 3 + 3]
        r = self.check(bytes(px))
        self.assertEqual((r["transparent"]["bad"], r["transparent"]["neighbour"]), (0, 1))

    def test_gamma_and_hold(self):
        g = M.gamma_table()
        self.assertEqual((g["kind"], g["size"], [t[10] for t in g["table"]], [t[255] for t in g["table"]]),
                         ("gamma", 256, [245, 10, 5], [0, 255, 127]))
        self.assertEqual(self.check(build_panel(self.cam, 0, self.exp, self.f["t"], gamma=g["table"]), gamma=g["table"])
                         ["transparent"]["bad"], 0)
        self.assertGreater(self.check(self.panel, gamma=g["table"])["opaque"]["bad"], 0)   # 没过表的面板对不上
        # 保持的帧：按判定断流那一帧的显示时刻重投影，不跟着现在的位姿
        held = dict(self.exp, hold_t=self.tl[4]["t"], stalled=True, new=False)
        old = build_panel(self.cam, 0, self.exp, self.tl[4]["t"])
        self.assertEqual(self.check(old, exp=held)["transparent"]["bad"], 0)
        self.assertGreater(self.check(old)["transparent"]["bad"], 0)

    def test_carrier(self):
        w = 2 * 2 * EW
        px = bytearray(w * EH * 3)
        for eye in (0, 1):
            for y in range(EH):
                left = bytearray()
                right = bytearray()
                for x in range(EW):
                    rgba = M.pattern(EW, EH, eye, x, y)
                    left += bytes(M.premultiplied(rgba))
                    right += bytes([rgba[3]] * 3)
                px[(y * w + eye * EW) * 3:(y * w + (eye + 1) * EW) * 3] = left
                px[(y * w + 2 * EW + eye * EW) * 3:(y * w + 2 * EW + (eye + 1) * EW) * 3] = right
        for y in range(8):                                  # 帧号标记带的位置：右半写 255
            px[(y * w + 2 * EW) * 3:(y * w + 2 * EW + 512) * 3] = b"\xff" * (512 * 3)
        c = M.check_carrier(bytes(px), w, EH, EW)
        self.assertEqual(([c[k]["bad"] for k in M.REGIONS], c["band_alpha_bad"]), ([0, 0, 0], 0))
        old = bytearray(px)
        for y in range(8):                                  # 旧约定：写 0
            old[(y * w + 2 * EW) * 3:(y * w + 2 * EW + 512) * 3] = bytes(512 * 3)
        self.assertGreater(M.check_carrier(bytes(old), w, EH, EW)["band_alpha_bad"], 0)
        bad = bytearray(px)
        p = (100 * w + 2 * EW + 4) * 3                      # Alpha 半边的一个抽样点（透明区）改成不透明
        bad[p:p + 3] = b"\xff\xff\xff"
        c = M.check_carrier(bytes(bad), w, EH, EW)
        self.assertEqual((c["transparent"]["bad"], c["transparent"]["first_bad"]["want_alpha"]), (1, 0))
        with self.assertRaises(M.MrError):
            M.check_carrier(bytes(3 * 7 * 2), 7, 2, EW)

    def test_worst(self):
        a = self.check(self.panel)
        w = M.worst([a, None, a])
        self.assertEqual((w["half"]["frames"], w["half"]["bad"], w["half"]["limit"]), (2, 0, 4))
        self.assertEqual(M.worst([]), {})


if __name__ == "__main__":
    unittest.main()
