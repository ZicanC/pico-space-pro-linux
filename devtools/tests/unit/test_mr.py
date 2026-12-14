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


def stageb_screen():
    """Stage B 的参考脚本（屏端各级的表和逐级的参考实现）；不在这棵树里就跳过。"""
    import importlib.util
    path = Path(__file__).resolve().parents[3] / "stages" / "stageB" / "userspace" / "tools" / "screen-tables.py"
    if not path.is_file():
        raise unittest.SkipTest("没有 %s" % path)
    spec = importlib.util.spec_from_file_location("stageb_screen_tables", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


class LayersTest(unittest.TestCase):
    """多图层（--pattern mrquads）：投影图层上面叠两个四边形图层。"""
    W, H = 1776, 3840

    def test_hand_computed_stacks(self):
        C = M.composite
        white_half, blue, magenta = (255, 255, 255, 128), (0, 0, 255, 255), (255, 0, 255, 255)
        self.assertEqual(C([(0, 0, 0, 0), None, None]), ((0, 0, 0), 0))                       # 透明背景
        self.assertEqual(C([(0, 0, 0, 0), None, white_half]), ((128, 128, 128), 128))         # 半透明白单独在透明背景上
        self.assertEqual(C([(0, 0, 0, 0), magenta, white_half]), ((255, 188, 255), 255))      # 线性光里 0.502 白 + 0.498 品红
        self.assertEqual(C([(255, 255, 255, 128), None, white_half]), ((192, 192, 192), 192)) # Alpha = 0.502 + 0.498 × 0.502
        self.assertEqual(C([(0, 255, 255, 255), None, white_half]), ((188, 255, 255), 255))   # 盖在左眼的青色窗口上
        self.assertEqual(C([(0, 255, 255, 255), magenta, blue]), ((0, 0, 255), 255))          # 不透明的图层盖住下面的一切
        self.assertEqual(C([(0, 255, 255, 255), magenta, (0, 0, 0, 0)]), ((255, 0, 255), 255))  # 上层全透明处露出下层
        self.assertEqual(C([(0, 255, 0, 128), None, None]), ((0, 128, 0), 128))               # 只有投影图层：和单图层一样

    def test_quad_textures_and_geometry(self):
        self.assertEqual([M.quad_texel(0, u, v) for u, v in ((0.1, 0.1), (0.6, 0.1), (0.1, 0.6))],
                         [(255, 255, 255, 255), (255, 0, 255, 255), (255, 0, 255, 255)])
        self.assertEqual([M.quad_texel(1, u, v) for u, v in ((0.3, 0.1), (0.3, 0.5), (0.7, 0.5))],
                         [(0, 0, 0, 0), (255, 255, 255, 128), (0, 0, 255, 255)])
        # 正前方 0.8 米处的四边形 1 的中心 (0.10, 0, −0.8)：左眼在 x = −31.5 mm、向左转 5°，
        # 所以它在左眼里的方向是 atan(0.1315 / 0.8) + 5° = 14.33°，像素 x = (tan + tan47.5°) / (2 tan47.5°) × 宽
        th = math.tan(math.radians(47.5))
        for eye, sign in ((0, 1), (1, -1)):
            ang = math.atan((0.10 + sign * 0.0315) / 0.8) + sign * math.radians(5.0)
            x = (math.tan(ang) + th) / (2 * th) * self.W
            st_l = M.layer_stack(self.W, self.H, eye, int(x) - 3, self.H // 2)
            st_r = M.layer_stack(self.W, self.H, eye, int(x) + 3, self.H // 2)
            self.assertEqual((st_l[2], st_r[2]), ((255, 255, 255, 128), (0, 0, 255, 255)), eye)   # 中线左边白、右边蓝
        # 两只眼里四边形的位置不同（视差）
        self.assertNotEqual(M.quad_probe(self.W, self.H, 0), M.quad_probe(self.W, self.H, 1))

    def test_every_stack_is_sampled_in_both_eyes(self):
        want = {((0, 0, 0), 0), ((128, 128, 128), 128), ((255, 188, 255), 255), ((192, 192, 192), 192),
                ((0, 0, 255), 255), ((255, 0, 255), 255), ((255, 255, 255), 255)}
        for eye in (0, 1):
            seen, skipped = set(), 0
            for y in range(4, self.H, 32):
                for x in range(4, self.W, 8):
                    v = M.link_value("mrquads", self.W, self.H, eye, x, y)
                    if v is None:
                        skipped += 1
                    else:
                        seen.add(v)
            self.assertTrue(want <= seen, (eye, want - seen))
            self.assertIn(((188, 255, 255), 255) if eye == 0 else ((255, 255, 188), 255), seen)
            self.assertGreater(skipped, 0)                                           # 边界附近的点不比
        self.assertEqual(M.link_value("mr", self.W, self.H, 0, 300, 2000), ((0, 255, 255), 255))
        with self.assertRaises(M.MrError):
            M.link_value("bars", self.W, self.H, 0, 0, 0)
        self.assertEqual(M.limits_for("mr"), {"transparent": 2, "half": 4, "opaque": 2})
        self.assertEqual(M.limits_for("mrquads"), {"transparent": 4, "half": 6, "opaque": 4})   # 写定的数

    def test_link_content_tells_the_two_patterns_apart(self):
        w, h, ew = 2 * 2 * self.W, self.H, self.W

        def frame(name):
            px = bytearray(w * h * 3)
            for eye in (0, 1):
                qx, qy = M.quad_probe(ew, h, eye)
                pts = [(int(192 + 896 * fx), int(704 + 1408 * fy)) for fy in (0.55, 0.7, 0.85)
                       for fx in (0.02, 0.05, 0.08, 0.2, 0.5, 0.8)] + [(qx, qy)]
                for x, y in pts:
                    v = M.link_value(name, ew, h, eye, x, y)
                    px[(y * w + eye * ew + x) * 3:(y * w + eye * ew + x) * 3 + 3] = bytes(v[0] if v else (1, 2, 3))
            return bytes(px)

        self.assertEqual(M.link_content(frame("mrquads"), w, h, ew, name="mrquads"), "LR")
        self.assertIsNone(M.link_content(frame("mr"), w, h, ew, name="mrquads"))     # 只有投影图层的画面不算多图层
        self.assertEqual(M.link_content(frame("mr"), w, h, ew), "LR")
        self.assertIsNone(M.link_content(frame("mrquads"), w, h, ew))                # 窗口中间被四边形盖住了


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
        self.assertEqual((self.cam.period(0), self.cam.period(1)), (4 * IV72, 4 * IV72))    # 相邻两次曝光的最小间隔
        tl = M.timeline(frames(list(range(1, 11))), self.cam, stall=3)
        L = [f["eyes"]["L"] for f in tl]
        self.assertEqual([e["cam_frame"] for e in L], [1, 1, 1, 1, 3, 3, 3, 3, 5, 5])   # 每 4 个显示帧一条新的
        self.assertEqual([e["no_new"] for e in L], [0, 1, 2, 3, 0, 1, 2, 3, 0, 1])
        self.assertFalse(any(e["stalled"] for e in L))                              # 正常的节奏（一个周期里复用 3 帧）不算断流
        self.assertFalse(any(e["stalled"] for f in M.timeline(frames(list(range(1, 11))), self.cam, stall=1)
                             for e in f["eyes"].values()))                          # 门限 1 个周期也不算：新帧正好在整周期到
        self.assertEqual([f["eyes"]["R"]["cam_frame"] for f in tl][:5], [2, 2, 2, 2, 4])  # 右眼走 1 号相机
        # 去掉第 5、9、13 帧时刻的三次曝光：周期还是 4 帧（最小间隔）；第 13 帧起断流（离手里那张的曝光满 3 个周期），
        # 第 17 帧恢复
        gap = Path(self.tmp.name) / "gap"
        M.derive_camera_dir(Path(self.tmp.name), gap, 0, [4 * IV72, 8 * IV72, 12 * IV72], 40 * IV72)
        cam = M.Camera(gap)
        self.assertEqual(cam.period(0), 4 * IV72)
        tl = M.timeline(frames(list(range(1, 20))), cam, stall=3)
        L = [f["eyes"]["L"] for f in tl]
        self.assertEqual([e["stalled"] for e in L], [False] * 12 + [True] * 4 + [False] * 3)
        self.assertEqual([e["recovered"] for e in L].index(True), 16)
        self.assertEqual({e["cam_frame"] for e in L[:16]}, {1})                     # 断流期间还是最后那一张相机帧
        self.assertNotIn("hold_t", L[13])                                           # 没有“冻住的那一帧”：照常按当前位姿重投影
        self.assertEqual([e["stalled"] for e in [f["eyes"]["L"] for f in M.timeline(frames(list(range(1, 20))), cam, stall=2)]],
                         [False] * 8 + [True] * 8 + [False] * 3)                    # 门限 2 个周期：第 9 帧起
        self.assertFalse(any(f["eyes"]["L"]["stalled"] for f in M.timeline(frames(list(range(1, 20))), cam, stall=0)))
        # 72 → 90 Hz：帧间隔变短，同一个周期里复用的显示帧变多，按周期数的门限不误判（按显示帧数会）
        evs = frames([1, 2]) + [{"kind": "hz", "hz": 90}] + frames(list(range(3, 24)), 2)
        self.assertFalse(any(e["stalled"] for f in M.timeline(evs, self.cam, stall=1) for e in f["eyes"].values()))
        # 显示服务复位：断流状态忘掉
        evs = frames(list(range(1, 15))) + [{"kind": "svc-reset"}] + frames([15], 14)
        tl = M.timeline(evs, cam, stall=3)
        self.assertTrue(tl[-2]["eyes"]["L"]["stalled"])
        self.assertFalse(tl[-1]["eyes"]["L"]["stalled"])
        # 只有一条记录的相机算不出周期：退回数显示帧
        one = Path(self.tmp.name) / "one"
        make_camera(one, exposures=1)
        self.assertEqual(M.Camera(one).period(0), 0)
        self.assertEqual([f["eyes"]["L"]["stalled"] for f in M.timeline(frames([1, 2, 3, 4, 5]), M.Camera(one), stall=3)],
                         [False, False, False, True, True])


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

    def test_stall_keeps_the_camera_frame_not_the_panel(self):
        # 断流期间：旧的相机帧按现在的显示位姿重投影；按更早那一帧的位姿投出来的面板（冻住的面板）对不上
        self.assertNotEqual(self.tl[4]["t"], self.f["t"])
        old = build_panel(self.cam, 0, self.exp, self.tl[4]["t"])
        self.assertGreater(self.check(old, exp=dict(self.exp, stalled=True, new=False))["transparent"]["bad"], 0)
        self.assertEqual(self.check(self.panel, exp=dict(self.exp, stalled=True, new=False))["transparent"]["bad"], 0)

    def test_screen_tables_are_the_documented_test_tables(self):
        ref = stageb_screen()
        for stage in M.SCREEN_STAGES:
            mine, theirs = M.screen_table(stage), ref.table(stage, "test")
            self.assertEqual({k: v for k, v in mine.items() if k != "note"}, {k: v for k, v in theirs.items() if k != "note"}, stage)
        g = M.gamma_table()
        self.assertEqual((g["kind"], g["size"], [t[10] for t in g["table"]], [t[255] for t in g["table"]]),
                         ("gamma", 256, [245, 10, 5], [0, 255, 127]))
        with self.assertRaises(M.MrError):
            M.screen_table("sharpen")

    def test_screen_points_by_hand(self):
        t = M.screen_table
        self.assertEqual(M.screen_point("gamma", t("gamma"), (10, 20, 30), 0, 0, 8, 8), [245, 20, 15])
        self.assertEqual(M.screen_point("tonemap", t("tonemap"), (100, 100, 100), 0, 0, 8, 8), [50, 50, 50])
        self.assertEqual(M.screen_point("tonemap", t("tonemap"), (0, 0, 0), 0, 0, 8, 8), [0, 0, 0])
        for trip in ((10, 20, 30), (0, 0, 0), (255, 255, 255), (7, 200, 99)):
            self.assertEqual(M.screen_point("lut3d", t("lut3d"), trip, 0, 0, 8, 8), [trip[2], trip[1], trip[0]])
        self.assertEqual([M.screen_point("uniformity", t("uniformity"), (64, 64, 200), x, y, 4, 4)
                          for x, y in ((0, 0), (3, 0), (0, 3), (3, 3))],
                         [[64, 64, 200], [32, 32, 100], [128, 128, 255], [64, 64, 200]])

    def test_each_screen_stage_against_the_reference_implementation(self):
        ref = stageb_screen()
        for stage in M.SCREEN_STAGES:
            tab = M.screen_table(stage)
            px = bytearray(self.panel)
            ref.apply(stage, ref.table(stage, "test"), px, EW, EH)             # Stage B 的参考实现，整幅地做
            self.assertNotEqual(bytes(px), self.panel, stage)
            r = self.check(bytes(px), screen=(stage, tab))
            self.assertEqual({k: (r[k]["bad"], r[k]["max_abs"]) for k in M.REGIONS}, {k: (0, 0) for k in M.REGIONS}, stage)
            self.assertTrue(all(r[k]["samples"] > 100 for k in M.REGIONS), stage)
            r = self.check(self.panel, screen=(stage, tab))                     # 没过这一级的面板对不上
            self.assertGreater(sum(r[k]["bad"] for k in M.REGIONS), 0, stage)
            for other in M.SCREEN_STAGES:                                       # 过的是另一级也对不上
                if other != stage:
                    r = self.check(bytes(px), screen=(other, M.screen_table(other)))
                    self.assertGreater(sum(r[k]["bad"] for k in M.REGIONS), 0, (stage, other))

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

    def test_carrier_and_panel_of_the_layered_pattern(self):
        W, H = 1776, 1024                                   # 窄一条：够放下四边形的上半部分
        w = 2 * 2 * W
        px = bytearray(w * H * 3)
        for eye in (0, 1):
            for y, xs in M.sample_rows("mrquads", W, H):
                for x in xs:
                    v = M.link_value("mrquads", W, H, eye, x, y) or ((9, 9, 9), 77)     # 不比的点：随便填
                    px[(y * w + eye * W + x) * 3:(y * w + eye * W + x) * 3 + 3] = bytes(v[0])
                    px[(y * w + 2 * W + eye * W + x) * 3:(y * w + 2 * W + eye * W + x) * 3 + 3] = bytes([v[1]] * 3)
        for y in range(8):
            px[(y * w + 2 * W) * 3:(y * w + 2 * W + 512) * 3] = b"\xff" * (512 * 3)
        c = M.check_carrier(bytes(px), w, H, W, "mrquads")
        self.assertEqual(([c[k]["bad"] for k in M.REGIONS], c["band_alpha_bad"]), ([0, 0, 0], 0))
        self.assertTrue(all(c[k]["samples"] > 50 for k in M.REGIONS), c)
        self.assertGreater(sum(M.check_carrier(bytes(px), w, H, W)[k]["bad"] for k in M.REGIONS), 0)   # 按单图层比对不上
        # 白块左边界在 64。原网格的 60 落在排除带，52 太远，新增的 59 能发现向左延伸 5 像素。
        edge = (95 * w + 59) * 3
        bad = bytearray(px)
        bad[edge:edge + 3] = bytes([255]) * 3
        self.assertEqual(M.check_carrier(bytes(bad), w, H, W, "mrquads")["transparent"]["bad"], 1)
        bad = bytearray(px)
        x, y = next((x, y) for y in range(100, H, 8) for x in range(4, W, 8)
                    if M.link_value("mrquads", W, H, 0, x, y) == ((255, 0, 255), 255))
        p = (y * w + x) * 3
        bad[p + 1] = 4                                      # 差 4：多图层的上限正好是 4
        self.assertEqual(sum(M.check_carrier(bytes(bad), w, H, W, "mrquads")[k]["bad"] for k in M.REGIONS), 0)
        bad[p + 1] = 5
        c = M.check_carrier(bytes(bad), w, H, W, "mrquads")
        self.assertEqual((c["opaque"]["bad"], c["opaque"]["first_bad"]["limit"]), (1, 4))
        # 面板：没有相机（期望里没有相机帧）时，面板就是图形
        panel = bytearray(W * H * 3)
        for y, xs in M.sample_rows("mrquads", W, H):
            for x in xs:
                v = M.link_value("mrquads", W, H, 0, x, y) or ((9, 9, 9), 77)
                panel[(y * W + x) * 3:(y * W + x) * 3 + 3] = bytes(v[0])
        exp = {"camera": 0, "cam_frame": None, "image": None}
        r = M.check_panel(bytes(panel), W, H, 0, self.cam, exp, 0, name="mrquads")
        self.assertEqual([r[k]["bad"] for k in M.REGIONS], [0, 0, 0])
        self.assertGreater(sum(M.check_panel(bytes(panel), W, H, 0, self.cam, exp, 0)[k]["bad"] for k in M.REGIONS), 0)

    def test_layered_sampling(self):
        grid = {(x, y) for y in range(4, 64, 8) for x in range(4, 64, 8)}
        self.assertEqual({(x, y) for y, xs in M.sample_rows("mr", 64, 64) for x in xs}, grid)
        pts = [(x, y) for y, xs in M.sample_rows("mrquads", 64, 64) for x in xs]
        self.assertTrue(grid <= set(pts))
        self.assertEqual(len(pts), 127)
        self.assertEqual(len(set(pts)), len(pts))
        self.assertEqual(len({(x % 8, y % 8) for x, y in pts}), 64)

    def test_dpu_carrier(self):
        # 小号的 DPU：面板 512×1024（眼图是 1024×512，顺时针转 90°），两个方向都是 4:1、2:1、1:1、2:1、4:1
        pw, ph = 512, 1024
        zx = [(0, 64, 0, 16, 4), (64, 128, 16, 48, 2), (128, 384, 48, 304, 1), (384, 448, 304, 336, 2), (448, 512, 336, 352, 4)]
        zy = [(0, 128, 0, 32, 4), (128, 256, 32, 96, 2), (256, 768, 96, 608, 1), (768, 896, 608, 672, 2), (896, 1024, 672, 704, 4)]
        ew, h = 352, 704
        w = 4 * ew

        def build(alpha_zones=True):
            px = bytearray(w * h * 3)
            for eye in (0, 1):
                for y in range(h):
                    Y = M._panel_point(zy, y)
                    for x in range(ew):
                        X = M._panel_point(zx, x)
                        rgba = M.pattern(ph, pw, eye, Y, pw - 1 - X)
                        p = (y * w + eye * ew + x) * 3
                        px[p:p + 3] = bytes(M.premultiplied(rgba))
                        a = rgba[3] if alpha_zones else M.pattern(ph, pw, eye, min(y, ph - 1), pw - 1 - min(x, pw - 1))[3]
                        q = p + 2 * ew * 3
                        px[q:q + 3] = bytes([a] * 3)
            for y in range(h - 8, h):                       # 标记带的位置（左下角）：右半写 255
                px[(y * w + 2 * ew) * 3:(y * w + 2 * ew + ew) * 3] = b"\xff" * (ew * 3)     # 小图里带只到左眼的右边
            for e in (0, 1):                                # 元数据行的位置：右半写 255
                n = min(1376, ew)
                px[(2 * ew + e * ew) * 3:(2 * ew + e * ew + n) * 3] = b"\xff" * (n * 3)
            return bytes(px)

        good = build()
        c = M.check_carrier_dpu(good, w, h, zx, zy)
        self.assertEqual([c[k]["bad"] for k in M.REGIONS], [0, 0, 0])
        self.assertTrue(all(c[k]["samples"] > 20 for k in M.REGIONS), c)
        self.assertGreater(sum(M.check_carrier_dpu(build(alpha_zones=False), w, h, zx, zy)[k]["bad"] for k in M.REGIONS), 0)
        # 认画面：真实尺寸（8320×2176，每眼 2080×2176），每眼正中的一小块在面板中心，面板中心在窗口里
        W, Hh, EWd = 8320, 2176, 2080
        real = bytearray(W * Hh * 3)
        for eye in (0, 1):
            self.assertEqual(M.pattern(3840, 3552, eye, 1920, 3552 - 1 - 1776), (255, 255, 0, 255) if eye else (0, 255, 255, 255))
            for dy in (-40, 0, 40):
                for dx in (-40, 0, 40):
                    q = ((Hh // 2 + dy) * W + eye * EWd + EWd // 2 + dx) * 3
                    real[q:q + 3] = bytes((255, 255, 0) if eye else (0, 255, 255))
        self.assertEqual(M.link_content(bytes(real), W, Hh, EWd, dpu=True), "LR")
        self.assertIsNone(M.link_content(bytes(W * Hh * 3), W, Hh, EWd, dpu=True))

    def test_worst(self):
        a = self.check(self.panel)
        w = M.worst([a, None, a])
        self.assertEqual((w["half"]["frames"], w["half"]["bad"], w["half"]["limit"]), (2, 0, 4))
        self.assertEqual(M.worst([]), {})
        self.assertEqual(M.worst([a], M.limits_for("mrquads"))["half"]["limit"], 6)


P72 = 4 * IV72                    # 模拟器相机的曝光周期 55555556 ns：正好 4 个 72 Hz 的显示帧
T0_REAL = 1385888900              # 后端描述的 camera_t0_ns：25 个周期减 3 ms
DEFAULT_DROP = [169666668, 225222224, 280777780]


def make_real_source(d, K=255):
    """和 simulator/out/camera 同样几何的来源目录：两台相机每个周期曝光一次（第 k 次在 k × P，相机帧号 2k+1+相机号），
    头部每个 72 Hz 显示帧一个样本，最后一个在 K × P + 2 个间隔。图像只有 4×3，位姿随时间线性地走。"""
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    intr = {"w": 4, "h": 3, "fx": 4.0, "fy": 4.0, "cx": 2.0, "cy": 1.5}
    (d / "calib.json").write_text(json.dumps({"plane_m": 2.0, "cameras": [dict(intr, id=i, pose=POSE0) for i in range(2)],
                                              "eyes": [dict(intr, pose=POSE0) for _ in range(2)]}))
    recs = []
    for k in range(K + 1):
        for c in range(2):
            n = 2 * k + 1 + c
            name = "cam%d-%06d.ppm" % (c, n)
            (d / name).write_bytes(b"P6\n4 3\n255\n" + bytes([n % 256]) * 36)
            recs.append({"cam_frame": n, "sim_time_ns": k * P72, "camera_id": c, "image": name,
                         "pose": {"p": [0.001 * k, 1.62, 0.6], "q": [0.0, 0.0, 0.0, 1.0]}})
    (d / "camera.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    (d / "head.jsonl").write_text("".join(json.dumps({"sim_time_ns": m * IV72, "p": [0.00025 * m, 1.62, 0.6],
                                                      "q": [0.0, 0.0, 0.0, 1.0]}) + "\n" for m in range(4 * K + 3)))
    return d


class FoldTest(unittest.TestCase):
    """GPU 路线的相机目录：折返延长（derive_camera_dir fold=True）、二分查找的 IndexedCamera、按目录推出的断流时间线、
    显示服务复位的安全帧号。fold=False 和原来逐字节相同。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.src = make_real_source(Path(cls.tmp.name) / "src")
        cls.drop = M.exposure_slots(cls.src, T0_REAL, 120, 211)
        cls.info = M.derive_camera_dir(cls.src, Path(cls.tmp.name) / "fold", T0_REAL, cls.drop, 60 * 10 ** 9, fold=True)
        cls.cam = M.IndexedCamera(Path(cls.tmp.name) / "fold")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_unfolded_output_is_byte_identical_to_before(self):
        import hashlib
        with tempfile.TemporaryDirectory() as d:
            src = make_camera(Path(d) / "src", exposures=8, shift_x=0.01)
            M.derive_camera_dir(src, Path(d) / "dst", 4 * IV72, [8 * IV72], 20 * IV72)
            got = [hashlib.sha256((Path(d) / "dst" / f).read_bytes()).hexdigest()
                   for f in ("camera.jsonl", "head.jsonl", "derived.json")]
            # 改动之前（提交 1271957）的 derive_camera_dir 对同一个来源写出的三个文件
            self.assertEqual(got, ["30d40ee502ff256b33200edd2c8c58f38e52e54c39ec5cbe05019bca23063d22",
                                   "9007022e63f2acbf4143dc9dc3b96a7495d8be5b5fd4ded076e1457a51870cf9",
                                   "0cd3d74fe79123f9968b7a2a46bd7a88a553cc9273c756d799cc9263be53f93f"])
            self.assertNotIn("fold", json.loads((Path(d) / "dst" / "derived.json").read_text()))

    def test_drop_range_expands_to_the_derived_exposure_times(self):
        self.assertEqual(self.drop, [3000000 + j * 55555556 for j in range(120, 212)])

    def test_folded_records_are_on_the_grid_and_unique(self):
        for cid in (0, 1):
            recs = self.cam.records[cid]
            times = [r["sim_time_ns"] for r in recs]
            self.assertEqual(times, sorted(times))
            self.assertTrue(all((t - 3000000) % P72 == 0 for t in times))
            self.assertEqual(self.cam.period(cid), P72)                       # 折返处也是一个周期
            cfs = [r["cam_frame"] for r in recs]
            self.assertTrue(all(b > a for a, b in zip(cfs, cfs[1:])))
            self.assertEqual(max(times), 3000000 + (60 * 10 ** 9 - 3000000) // P72 * P72)
        allc = [r["cam_frame"] for lst in self.cam.records.values() for r in lst]
        self.assertEqual(len(allc), len(set(allc)))
        heads = [s["sim_time_ns"] for s in self.cam.head]
        self.assertTrue(all(b - a == IV72 for a, b in zip(heads, heads[1:])))
        self.assertEqual(self.info["fold_axes_ns"], [25 * P72 + 2 * IV72, 255 * P72 + 2 * IV72])
        self.assertEqual(self.info["fold_axes_ns"][1], 1022 * IV72)                # 上轴正好是最后一个头部样本
        self.assertEqual(self.info["dropped_exposures_ns"], self.drop)
        self.assertEqual(len(self.info["dropped_cam_frames"]), 2 * 92)

    def test_first_pass_equals_the_unfolded_derivation(self):
        with tempfile.TemporaryDirectory() as d:
            plain = M.derive_camera_dir(self.src, Path(d) / "plain", T0_REAL, self.drop, 12 * 10 ** 9)     # 第一次折返在 12.8 秒
            cam = M.Camera(Path(d) / "plain")
            n = len(cam.records[0])
            for cid in (0, 1):
                self.assertEqual(self.cam.records[cid][:n], cam.records[cid])
            self.assertEqual(self.cam.head[:len(cam.head)], cam.head)
            self.assertEqual(plain["dropped_cam_frames"], self.info["dropped_cam_frames"])

    def test_images_are_copied_once_and_poses_do_not_jump_at_the_turns(self):
        names = {r["image"] for lst in self.cam.records.values() for r in lst}
        files = {p.name for p in (Path(self.tmp.name) / "fold").glob("cam*.ppm")}
        self.assertEqual(files, names)
        self.assertEqual(self.info["images"], len(names))
        self.assertEqual(len(names), 2 * (256 - 25))                             # 第 25 次曝光之前的来源记录用不到
        for cid in (0, 1):                                                       # 相邻两次曝光（断流处除外）
            rs = self.cam.records[cid]
            jumps = [abs(b["pose"]["p"][0] - a["pose"]["p"][0]) for a, b in zip(rs, rs[1:])
                     if b["sim_time_ns"] - a["sim_time_ns"] == P72]
            self.assertLessEqual(max(jumps), 0.001 + 1e-12)                       # 不超过来源相邻两条之差
        hx = [s["p"][0] for s in self.cam.head]
        self.assertLessEqual(max(abs(b - a) for a, b in zip(hx, hx[1:])), 0.00025 + 1e-12)
        turn = next(i for i, (a, b) in enumerate(zip(hx, hx[1:])) if b < a)     # 第一次折返：头部开始往回走
        self.assertEqual(self.cam.head[turn]["sim_time_ns"], self.info["fold_first_turn_ns"])

    def test_indexed_camera_equals_the_linear_one(self):
        import random
        plain = M.Camera(Path(self.tmp.name) / "fold")
        rng = random.Random(7)
        end = self.cam.head[-1]["sim_time_ns"]
        ts = [rng.randint(-P72, end + 3 * P72) for _ in range(10000)] + [-1, 0, 2999999, 3000000, end, end + 1]
        for t in ts[:2000]:                                                       # 线性的那个慢：抽两千个比全部字段
            for cid in (0, 1):
                self.assertEqual(self.cam.pick(cid, t), plain.pick(cid, t), t)
            self.assertEqual(self.cam.head_at(t), plain.head_at(t), t)
        for t in ts:                                                              # 一万个比选到的时刻
            for cid in (0, 1):
                a = self.cam.pick(cid, t)
                self.assertEqual(a["sim_time_ns"] if a else None,
                                 max([x for x in self.cam._times[cid] if x <= t], default=None))
        self.assertIsNone(self.cam.pick(0, 2999999))
        self.assertEqual(self.cam.head_at(-1), {"sim_time_ns": None, "p": [0.0, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]})
        self.assertEqual((self.cam.period(0), self.cam.period(1)), (plain.period(0), plain.period(1)))

    def test_stall_schedule(self):
        with tempfile.TemporaryDirectory() as d:
            M.derive_camera_dir(self.src, Path(d) / "default", T0_REAL, DEFAULT_DROP, 6 * 10 ** 9)
            self.assertEqual(M.stall_schedule(M.Camera(Path(d) / "default")), (22, 21 * IV72, 26, 25 * IV72))
        self.assertEqual(M.stall_schedule(self.cam), (490, 489 * IV72, 850, 849 * IV72))
        # 时钟跟着帧号走：缺几个帧号也是这两个时刻
        tl = M.timeline(frames([480, 487, 495, 700, 853, 860]), self.cam)
        self.assertEqual([any(e["stalled"] for e in f["eyes"].values()) for f in tl], [False, False, True, True, False, False])
        self.assertEqual([f["frame_no"] for f in tl if any(e["recovered"] for e in f["eyes"].values())], [853])

    def test_svc_reset_safe_from_guards_the_reanchor(self):
        evs = frames(list(range(1, 901)))
        safe = M.svc_reset_safe_from(self.cam, evs, 90)
        self.assertEqual(safe, 1060)                     # 恢复的曝光在 11780777872 ns：第 1061 帧的下一帧 1062 才过了它
        self.assertEqual(M.svc_reset_safe_from(self.cam, evs, 90, margin=8), 1068)

        def restalls(c):
            tl = M.timeline([{"kind": "svc-reset"}] + frames(list(range(c + 1, 1200))), self.cam, 90)
            return any(e["stalled"] for f in tl for e in f["eyes"].values())
        self.assertFalse(restalls(safe))
        self.assertTrue(restalls(safe - 1))              # 早一帧复位：时钟锚回断流段里，模型又判一次断流
        self.assertTrue(restalls(900))
        self.assertEqual(M.svc_reset_safe_from(self.cam, frames([1100]), 90), 1100)    # 已经过了：现在就能发
        with tempfile.TemporaryDirectory() as d:          # 默认的目录：第 30 帧以后复位就不会再断流
            M.derive_camera_dir(self.src, Path(d) / "default", T0_REAL, DEFAULT_DROP, 6 * 10 ** 9)
            self.assertEqual(M.svc_reset_safe_from(M.Camera(Path(d) / "default"), [], 90), 30)

    def test_fold_refuses_sources_off_the_grid(self):
        with tempfile.TemporaryDirectory() as d:
            src = make_camera(Path(d) / "src", exposures=8, every=3)               # 周期 3 个间隔：一半不是间隔的整数倍
            with self.assertRaises(M.MrError):
                M.derive_camera_dir(src, Path(d) / "x", 0, [], 100 * IV72, fold=True)


if __name__ == "__main__":
    unittest.main()
