#!/usr/bin/env python3
"""对一次 QEMU 场景的结果目录做判定：截屏像素、合成器报告的输出、各进程的日志。
场景：window | lease | nodisplay | nopatch | mark-window | mark-lease（帧号标记带 + 眼标记图案）
      | dfs-window | dfs-lease（DPU 模式的 DFS 编码和帧内元数据行，实验格式；像素检查在 dfs_checks.py）
      | mr-window | mr-lease（MR 透视的 Alpha 载体：双倍宽链路帧，Bypass 和 DPU 各一次，实验格式；像素检查在 mr_checks.py）
      | mrq-window | mrq-lease（同上，但应用提交三个图层：投影图层 + 两个四边形图层，验证合并图层后的 Alpha）
用法：checks.py <场景> <结果目录>      打印每条检查的 PASS / FAIL，末尾一行 "RESULT <场景> PASS|FAIL pass=N fail=M"
      checks.py --selftest            检查器自测：对合成的正确 / 错误图像，像素检查必须分别通过 / 失败
      checks.py --shot <PPM> <图案>   只判一张截图：xr-bypass | xr-dpu | wl:<c0>,<c1>,<c2>,<c3>（见 check_shot）
截屏是 QEMU 的 screendump（KMS 扫描输出）或合成器截图（grim），PPM（P6）。检查完生成 1/8 的 PNG 缩略图留证，
默认删掉 PPM（一张 40 MB）；KEEP_PPM=1 保留。"""
import glob, json, os, re, struct, subprocess, sys, zlib
sys.dont_write_bytecode = True
import dfs_checks, mr_checks

RED, GREEN, BLUE, YELLOW = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)
CYAN, MAGENTA, WHITE, ORANGE, GREY = (0, 255, 255), (255, 0, 255), (255, 255, 255), (255, 128, 0), (128, 128, 128)
NAMES = {RED: "red", GREEN: "green", BLUE: "blue", YELLOW: "yellow", CYAN: "cyan", MAGENTA: "magenta",
         WHITE: "white", ORANGE: "orange", GREY: "grey", (0, 0, 0): "black"}
# psl-xr-bars 提交的每眼图像的四个象限 [左上, 右上, 左下, 右下]
XR_LEFT, XR_RIGHT = [RED, GREEN, BLUE, YELLOW], [CYAN, MAGENTA, WHITE, ORANGE]
TOL = 8          # 每通道容差（sRGB 往返、双线性采样）

def rotate(quads, rot):
    """眼图在视口里旋转后，视口的 [左上, 右上, 左下, 右下] 各显示图像的哪个象限。
    right = 顺时针 90°：图像的左上角到了视口的右上角。"""
    tl, tr, bl, br = quads
    return {"none": [tl, tr, bl, br], "right": [bl, tl, br, tr], "left": [tr, br, tl, bl], "180": [br, bl, tr, tl]}[rot]

class Image:
    def __init__(self, path):
        with open(path, "rb") as f:
            data = f.read()
        m = re.match(rb"P6\s+(?:#[^\n]*\n\s*)*(\d+)\s+(\d+)\s+(\d+)\s", data)
        if not m or int(m.group(3)) != 255:
            raise ValueError("%s 不是 8 位 P6 PPM" % path)
        self.w, self.h = int(m.group(1)), int(m.group(2))
        self.px = memoryview(data)[m.end():]
        if len(self.px) != self.w * self.h * 3:
            raise ValueError("%s 的数据长度和头不符" % path)
    @classmethod
    def synth(cls, w, h, fn):
        o = cls.__new__(cls); o.w, o.h = w, h
        b = bytearray(w * h * 3)
        for y in range(h):
            for x in range(w):
                b[(y * w + x) * 3:(y * w + x) * 3 + 3] = bytes(fn(x, y))
        o.px = memoryview(bytes(b)); return o
    def at(self, x, y):
        i = (y * self.w + x) * 3
        return (self.px[i], self.px[i + 1], self.px[i + 2])
    def region_stats(self, x0, y0, x1, y1, want, n=40):
        """区域里 n×n 个采样点：有多少个在容差内，以及实际出现最多的颜色。"""
        good = 0; seen = {}
        for j in range(n):
            y = y0 + (y1 - y0) * (2 * j + 1) // (2 * n)
            for i in range(n):
                x = x0 + (x1 - x0) * (2 * i + 1) // (2 * n)
                c = self.at(x, y)
                if all(abs(c[k] - want[k]) <= TOL for k in range(3)):
                    good += 1
                seen[c] = seen.get(c, 0) + 1
        return good, n * n, max(seen.items(), key=lambda kv: kv[1])[0]
    def thumbnail_png(self, path, f=8):
        w, h = self.w // f, self.h // f
        raw = bytearray()
        for y in range(h):
            raw.append(0)
            row = self.px[(y * f) * self.w * 3:(y * f) * self.w * 3 + self.w * 3]
            for x in range(w):
                raw += row[x * f * 3:x * f * 3 + 3]
        def chunk(t, d):
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
        with open(path, "wb") as fo:
            fo.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))

class Report:
    def __init__(self): self.passed = 0; self.failed = 0
    def check(self, ok, what, detail=""):
        if ok: self.passed += 1
        else: self.failed += 1
        print("%s  %s%s" % ("PASS" if ok else "FAIL", what, ("  [" + detail + "]") if detail else ""))
        return ok

def quadrants(rep, img, label, rect, colors, inner=0.6):
    """rect=(x, y, w, h) 的四个象限（各取中间 inner 的部分）必须是 colors=[左上, 右上, 左下, 右下]。"""
    x, y, w, h = rect
    ok_all = True
    for qi, (qx, qy) in enumerate([(0, 0), (1, 0), (0, 1), (1, 1)]):
        cx0, cy0 = x + qx * w // 2, y + qy * h // 2
        mx, my = int(w / 2 * (1 - inner) / 2), int(h / 2 * (1 - inner) / 2)
        good, total, top = img.region_stats(cx0 + mx, cy0 + my, cx0 + w // 2 - mx, cy0 + h // 2 - my, colors[qi])
        name = ["左上", "右上", "左下", "右下"][qi]
        ok_all &= rep.check(good == total, "%s %s象限 = %s" % (label, name, NAMES.get(colors[qi], colors[qi])),
                            "%d/%d 个采样点符合，最多的颜色 %s" % (good, total, NAMES.get(top, top)))
    return ok_all

# —— 眼标记图案（psl-xr-bars --pattern eyemark；几何定义见 src/psl-xr-bars/psl-xr-bars.c 开头）
EYE_BG = [BLUE, RED]

def eyemark_boxes(w, h, eye):
    """应用自己的图像坐标里应该出现的方块：[(x0, y0, 边长, 颜色, 说明)]。除了该有的方块，还列出“不该有”的位置
    （每个角多出来的下一格、另一只眼的编号方块的位置），那里必须是背景色：这样多一块、少一块、左右眼对调都判得出。"""
    s = min(w, h) // 24
    bg = EYE_BG[eye]; out = []
    for corner, cname in enumerate(["左上", "右上", "左下", "右下"]):
        right, bottom = corner & 1, corner & 2
        n = corner + 1
        y0 = h - 2 * s if bottom else s
        for k in range(n + 1):
            x0 = w - 2 * s - 2 * s * k if right else s + 2 * s * k
            out.append((x0, y0, s, WHITE if k < n else bg, "%s角第 %d 格%s" % (cname, k + 1, "" if k < n else "（应为空）")))
    by = (h - 2 * s) // 2
    for n in (1, 2):                      # n = 这只眼的编号方块数；另一只眼的位置应为空
        bx = (w - (n * 2 * s + (n - 1) * 2 * s)) // 2
        for k in range(n):
            out.append((bx + 4 * s * k, by, 2 * s, GREEN if n == eye + 1 else bg,
                        "眼编号 %d 的第 %d 块%s" % (n, k + 1, "" if n == eye + 1 else "（另一只眼的，应为空）")))
    out.append((w // 4, h // 4, s, bg, "背景"))
    return out

def eyemark_px(w, h, eye, x, y):
    """自测用：按同一份几何定义生成图案的一个像素（独立于 C 实现的另一种写法：逐个方块判断）。"""
    s = min(w, h) // 24
    for x0, y0, size, col, _ in eyemark_boxes(w, h, eye):
        if col != EYE_BG[eye] and x0 <= x < x0 + size and y0 <= y < y0 + size:
            return col
    return EYE_BG[eye]

def eyemark(rep, img, label, rect, eye, rot="none"):
    """rect=(x, y, w, h) 的视口里是 eye（0 左 1 右）的眼标记图案；rot = 图像在视口里的旋转（同 rotate()）。"""
    vx, vy, vw, vh = rect
    w, h = (vw, vh) if rot in ("none", "180") else (vh, vw)        # 应用看到的图像尺寸
    def to_view(x, y):
        return {"none": (x, y), "right": (h - 1 - y, x), "left": (y, w - 1 - x), "180": (w - 1 - x, h - 1 - y)}[rot]
    bad = []
    for x0, y0, size, col, what in eyemark_boxes(w, h, eye):
        good = total = 0; seen = {}
        for j in range(5):
            for i in range(5):
                px, py = to_view(x0 + size // 4 + (size // 2) * i // 4, y0 + size // 4 + (size // 2) * j // 4)
                c = img.at(vx + px, vy + py); total += 1; seen[c] = seen.get(c, 0) + 1
                if all(abs(c[k] - col[k]) <= TOL for k in range(3)):
                    good += 1
        if good != total:
            top = max(seen.items(), key=lambda kv: kv[1])[0]
            bad.append("%s 应为 %s，实际多为 %s" % (what, NAMES.get(col, col), NAMES.get(top, top)))
    n = len(eyemark_boxes(w, h, eye))
    return rep.check(not bad, "%s = %s眼的眼标记图案（四角 1/2/3/4 个白块、中间 %d 个绿块、%s底，共 %d 处）"
                     % (label, "左右"[eye], eye + 1, NAMES[EYE_BG[eye]], n), "; ".join(bad[:4]))

# —— 帧号标记带：用 Stage B 的参考解码器读（只读挂载在 /fm；本目录的编码在 monado-pico 的 psl_frame_mark.h，是另一份实现）
FRAME_MARK_TOOL = os.environ.get("FRAME_MARK_TOOL", "/fm/frame-mark.py")

def mark_decode(path, cell=8, origin="tl"):
    """→ (帧号, kind, flags) 或 (None, 原因, None)。"""
    r = subprocess.run([sys.executable, "-B", FRAME_MARK_TOOL, "decode", path, "--cell", str(cell), "--origin", origin], capture_output=True, text=True)
    m = re.match(r"frame_no=(\d+) kind=(\S+) flags=(\d+)", r.stdout)
    if r.returncode == 0 and m:
        return int(m.group(1)), m.group(2), int(m.group(3))
    return None, (r.stderr.strip() or r.stdout.strip() or "rc=%d" % r.returncode), None

def mark_encode(no):
    r = subprocess.run([sys.executable, FRAME_MARK_TOOL, "encode", str(no), "--kind", "in"], capture_output=True, text=True)
    return r.stdout.strip()

def read(d, name):
    try:
        with open(os.path.join(d, name), errors="replace") as f: return f.read()
    except OSError:
        return None

def load_shot(rep, d, name, size):
    p = os.path.join(d, name + ".ppm")
    if not rep.check(os.path.exists(p), "截屏 %s 存在" % name):
        return None
    try:
        img = Image(p)
    except ValueError as e:
        rep.check(False, "截屏 %s 可解析" % name, str(e)); return None
    img.thumbnail_png(os.path.join(d, name + ".thumb.png"))
    if os.environ.get("KEEP_PPM") != "1":
        os.remove(p)
    if not rep.check((img.w, img.h) == size, "截屏 %s 的尺寸 = %dx%d" % (name, size[0], size[1]), "实际 %dx%d" % (img.w, img.h)):
        return None
    return img

def outputs(rep, d, tag):
    t = read(d, "outputs-%s.json" % tag)
    try:
        return {o["name"]: o for o in json.loads(t)}
    except Exception:
        rep.check(False, "合成器的输出列表 outputs-%s.json 可解析" % tag); return {}

def check_output(rep, outs, tag, name, w, h, hz=None):
    o = outs.get(name)
    if not rep.check(o is not None and o.get("active"), "[%s] 输出 %s 存在并启用" % (tag, name), "输出：%s" % ",".join(outs)):
        return
    m = o.get("current_mode") or {}
    rep.check((m.get("width"), m.get("height")) == (w, h), "[%s] %s 的模式 = %dx%d" % (tag, name, w, h), "实际 %sx%s" % (m.get("width"), m.get("height")))
    if hz is not None:
        rep.check(abs(m.get("refresh", 0) - hz * 1000) <= 500, "[%s] %s 的刷新率 = %d Hz" % (tag, name, hz), "实际 %.3f Hz" % (m.get("refresh", 0) / 1000))
    rep.check(o.get("scale") == 1.0 and o.get("transform") == "normal", "[%s] %s 不缩放、不旋转" % (tag, name),
              "scale=%s transform=%s" % (o.get("scale"), o.get("transform")))

def check_xr(rep, d, name, path, eye_wh, mode, shot_size, viewports, rot):
    """一次 XR 运行：客户端日志、Monado 日志、环境、截屏。eye_wh = 客户端看到的每眼尺寸。"""
    log = read(d, "xr-%s.log" % name) or ""
    rep.check("runtime Monado" in log, "[%s] OpenXR 客户端连上的运行时是 Monado" % name)
    m = re.search(r'system "([^"]*)", views (\d+)x(\d+) \+ (\d+)x(\d+)', log)
    rep.check(bool(m) and "PICO Space Pro" in m.group(1), "[%s] 系统名含 PICO Space Pro（pico_swan 的头显）" % name, m.group(1) if m else "没有 system 行")
    rep.check(bool(m) and (int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5))) == eye_wh + eye_wh,
              "[%s] 每眼推荐尺寸 = %dx%d" % (name, eye_wh[0], eye_wh[1]), m.group(0) if m else "")
    frames = [int(x) for x in re.findall(r"frame (\d+) submitted", log)]
    rep.check(len(frames) >= 4, "[%s] 客户端提交了 ≥4 帧" % name, "%d 帧" % len(frames))
    poses = set(re.findall(r"submitted, head pos \(([^)]*)\) ori \(([^)]*)\)", log))
    flags = set(re.findall(r"flags (0x[0-9a-f]+)", log))
    rep.check(len(poses) >= 2, "[%s] 头部位姿逐帧在变（sim 数据源在出数据）" % name, "%d 种位姿" % len(poses))
    rep.check(flags == {"0xf"}, "[%s] 位姿的位置和朝向都有效且在追踪" % name, "flags %s" % ",".join(sorted(flags)))
    rep.check(re.search(r"done, \d+ frames submitted", log) is not None, "[%s] 客户端收到 SIGTERM 后正常结束会话" % name)
    mlog = read(d, "monado-%s.log" % name) or ""
    rep.check("pico_swan" in mlog and re.search(r"created with sim source", mlog) is not None,
              "[%s] Monado 选中 pico_swan，数据源是 sim" % name)
    rep.check(re.search(r"display %s" % re.escape(mode), mlog) is not None or mode in mlog, "[%s] pico_swan 的链路模式 = %s" % (name, mode))
    env = read(d, "monado-env-%s.txt" % name) or ""
    rep.check("PSL_XR_PATH_RESOLVED=%s" % path in env, "[%s] 上屏方式 = %s" % (name, path))
    if path == "lease":
        # 租约下谁来扫描输出：Vulkan 实例有 VK_KHR_display + VK_EXT_acquire_drm_display 时是 Vulkan 驱动（direct_wayland），
        # 否则是 Monado 自己用 KMS dumb buffer（direct_wayland_dumb）。QEMU 里的 lavapipe 没有这两个扩展，所以这里
        # 期望的是 dumb；哪天 lavapipe 有了，期望值跟着 vulkaninfo 变，不用改检查。
        vk = read(d, "vulkaninfo.txt") or ""
        scanout = "vulkan" if ("VK_KHR_display" in vk and "VK_EXT_acquire_drm_display" in vk) else "dumb"
        got = re.search(r"PSL_LEASE_SCANOUT_RESOLVED=(\w+)", env)
        rep.check(bool(got) and got.group(1) == scanout, "[%s] 租约下的扫描输出方式 = %s（按 Vulkan 实例有没有 VK_KHR_display 定）" % (name, scanout),
                  got.group(0) if got else "环境里没有 PSL_LEASE_SCANOUT_RESOLVED")
        var = "XRT_COMPOSITOR_FORCE_WAYLAND_DIRECT=1" if scanout == "vulkan" else "XRT_COMPOSITOR_FORCE_WAYLAND_DIRECT_DUMB=1"
        ident = "direct_wayland" if scanout == "vulkan" else "direct_wayland_dumb"
        rep.check(var in env.split(), "[%s] Monado 用 DRM 租约目标（%s）" % (name, ident))
        rep.check("Lease granted" in mlog, "[%s] 合成器把头显连接器租给了 Monado（Lease granted）" % name)
        if scanout == "dumb":
            rep.check(re.search(r"First frame on the leased connector: %s, dumb buffer scanout" % mode_res(mode).split("@")[0], mlog) is not None,
                      "[%s] Monado 在租来的连接器上翻出了第一帧（KMS dumb buffer）" % name)
        w, h, hz = re.match(r"(\d+)x(\d+)@(\d+)", mode_res(mode)).groups()
        mm = re.search(r"Choosing (?:Vk|KMS) direct mode \d+: (\d+)x(\d+)@([\d.]+) \(matches", mlog)
        rep.check(bool(mm) and (mm.group(1), mm.group(2)) == (w, h) and abs(float(mm.group(3)) - float(hz)) < 0.6,
                  "[%s] 租约下 Monado 选的模式 = %sx%s@%s" % (name, w, h, hz), mm.group(0) if mm else "日志里没有选模式的行")
    else:
        rep.check("XRT_COMPOSITOR_FORCE_WAYLAND=1" in env, "[%s] Monado 用 Wayland 窗口目标" % name)
    cs = read(d, "copro-sim-%s.log" % name) or ""
    rep.check("TRK tracking started" in cs, "[%s] copro-sim 收到了追踪 START" % name)
    img = load_shot(rep, d, name, shot_size)
    if img is not None:
        quadrants(rep, img, "[%s] 左眼视口" % name, viewports[0], rotate(XR_LEFT, rot))
        quadrants(rep, img, "[%s] 右眼视口" % name, viewports[1], rotate(XR_RIGHT, rot))
        # 帧号标记带默认关闭：它会占的左上角 512x8 必须全是左眼视口左上象限的颜色，Monado 也没有打过标记带的日志
        want = rotate(XR_LEFT, rot)[0]
        good, total, top = img.region_stats(0, 0, 512, 8, want, n=8)
        rep.check(good == total and "PSL frame mark" not in mlog, "[%s] 帧号标记带关闭：左上角 512x8 全是 %s，Monado 日志里没有标记带" % (name, NAMES.get(want, want)),
                  "%d/%d 个采样点符合，最多的颜色 %s" % (good, total, NAMES.get(top, top)))

def mode_res(mode):
    return {"dpu": "4160x2176@90", "bypass": "3552x3840@72"}[mode]

def common(rep, d, sc):
    serial = read(d, "serial.log") or ""
    rep.check("PSL-COMPTEST end %s" % sc in serial, "客体脚本跑到了结尾")
    t = re.findall(r"PSL-COMPTEST timeout (.*)", serial)
    rep.check(not t, "客体里没有步骤超时", "; ".join(x.strip() for x in t))
    rep.check("Kernel panic" not in serial, "没有内核 panic")
    bu = read(d, "boot-units.txt") or ""
    for k in ("logind", "user", "compositor", "session", "monado_socket"):
        rep.check("%s=active" % k in bu, "开机后未经干预：%s 是 active" % k)
    rep.check(re.search(r"wayland_display=wayland-\d+", bu) is not None, "开机后未经干预：会话里有 WAYLAND_DISPLAY")
    env = read(d, "env.txt") or ""
    rep.check("devtmpfs=0 vt=0" in env, "测试内核和原厂 GKI 一样没有 devtmpfs、没有 VT", env.splitlines()[0] if env else "")
    rep.check("failed, forcibly" not in (read(d, "journal.txt") or "") and "timed out. Killing" not in (read(d, "journal.txt") or ""), "没有单元是靠超时后 SIGKILL 停下来的")
    m = re.search(r"seat0_sessions=(.*)", bu)
    rep.check(bool(m) and "psl:" in m.group(1), "开机后未经干预：psl 用户在 seat0 上有 logind 会话", m.group(1) if m else "")
    rep.check("WLR_RENDERER=pixman" in env and "LIBSEAT_BACKEND=logind" in env, "合成器进程的环境：pixman（CPU）渲染器、libseat 的 logind 后端",
              (re.search(r"sway_env=(.*)", env) or [None, ""])[1])
    vk = read(d, "vulkaninfo.txt") or ""
    rep.check("llvmpipe" in vk, "Vulkan 设备是 lavapipe（软件）")
    bd = read(d, "bddisplay.txt") or ""
    rep.check("rc=3" in bd, "psl-bddisplay：没有 /dev/bd_display0 时退出码 3（不发 ioctl）", bd.strip().replace("\n", " | "))

def scenario_window(rep, d):
    common(rep, d, "window")
    outs = outputs(rep, d, "boot")
    rep.check(set(outs) == {"Virtual-1"} and outs["Virtual-1"].get("non_desktop") is False, "[boot] 合成器只有头显这一个输出（没有 non-desktop，按普通输出用）", ",".join(outs))
    rep.check("code=killed, status=11/SEGV" not in (read(d, "sway.log") or ""), "合成器没有崩溃过")
    check_output(rep, outs, "boot", "Virtual-1", 3552, 3840, 72)
    img = load_shot(rep, d, "wl-bypass", (3552, 3840))
    if img is not None:
        quadrants(rep, img, "[wl-bypass] Wayland 客户端全屏", (0, 0, 3552, 3840), [RED, GREEN, BLUE, WHITE])
    check_xr(rep, d, "xr-window-bypass", "window", (1776, 3840), "bypass", (3552, 3840),
             [(0, 0, 1776, 3840), (1776, 0, 1776, 3840)], "none")
    check_output(rep, outputs(rep, d, "xr-xr-window-bypass"), "xr-window-bypass", "Virtual-1", 3552, 3840, 72)
    outs = outputs(rep, d, "dpu")
    check_output(rep, outs, "dpu", "Virtual-1", 4160, 2176, 90)
    check_xr(rep, d, "xr-window-dpu", "window", (2176, 2080), "dpu", (4160, 2176),
             [(0, 0, 2080, 2176), (2080, 0, 2080, 2176)], "right")
    outs = outputs(rep, d, "reload")                                                      # swaymsg reload 之后
    check_output(rep, outs, "reload", "Virtual-1", 4160, 2176, 90)
    check_output(rep, outs, "reload", "HEADLESS-1", 1280, 800)
    outs = outputs(rep, d, "plain")
    check_output(rep, outs, "plain", "Virtual-1", 1280, 720)
    img = load_shot(rep, d, "wl-plain", (1280, 720))
    if img is not None:
        quadrants(rep, img, "[wl-plain] Wayland 客户端全屏（普通显示器）", (0, 0, 1280, 720), [CYAN, MAGENTA, YELLOW, GREY])

def scenario_lease(rep, d):
    common(rep, d, "lease")
    outs = outputs(rep, d, "boot")
    v = outs.get("Virtual-1", {})
    rep.check(v.get("non_desktop") is True and not v.get("active"), "[boot] 头显连接器是 non-desktop，合成器没有把它当输出用",
              "non_desktop=%s active=%s" % (v.get("non_desktop"), v.get("active")))
    check_output(rep, outs, "boot", "HEADLESS-1", 1920, 1080)
    st = read(d, "state-boot.env") or ""
    rep.check("PSL_HMD_CONNECTOR=Virtual-1" in st and "PSL_HMD_IS_OUTPUT=0" in st and "PSL_HEADLESS=1" in st,
              "[boot] 会话状态：头显 = Virtual-1，不是输出，建了虚拟桌面")
    img = load_shot(rep, d, "wl-headless", (1920, 1080))
    if img is not None:
        quadrants(rep, img, "[wl-headless] Wayland 客户端在虚拟桌面上全屏（合成器截图）", (0, 0, 1920, 1080), [RED, GREEN, BLUE, WHITE])
    check_xr(rep, d, "xr-lease-bypass", "lease", (1776, 3840), "bypass", (3552, 3840),
             [(0, 0, 1776, 3840), (1776, 0, 1776, 3840)], "none")
    check_xr(rep, d, "xr-lease-dpu", "lease", (2176, 2080), "dpu", (4160, 2176),
             [(0, 0, 2080, 2176), (2080, 0, 2080, 2176)], "right")
    outs = outputs(rep, d, "xr-xr-lease-dpu")
    rep.check(not outs.get("Virtual-1", {}).get("active"), "[xr-lease-dpu] 租约期间头显仍然不是合成器的输出")
    j = read(d, "journal.txt") or ""
    rep.check("Unable to clone DRM fd" not in j, "合成器能重新打开 DRM 设备（租约需要）")
    rep.check("code=killed, status=11/SEGV" not in (read(d, "sway.log") or ""), "合成器没有崩溃过")

def scenario_nodisplay(rep, d):
    """QEMU 不带显卡：没有 DRM 设备时合成器单元被启动条件跳过，系统不是 degraded。"""
    serial = read(d, "serial.log") or ""
    rep.check("PSL-COMPTEST end nodisplay" in serial, "客体脚本跑到了结尾")
    t = re.findall(r"PSL-COMPTEST timeout (.*)", serial)
    rep.check(not t, "客体里没有步骤超时", "; ".join(x.strip() for x in t))
    rep.check("Kernel panic" not in serial, "没有内核 panic")
    nd = read(d, "nodisplay.txt") or ""
    rep.check("sys_cards=0" in nd and "dev_cards=0" in nd, "客体里没有 DRM 设备（/sys/class/drm/card*、/dev/dri/card* 都没有）",
              " ".join(l for l in nd.splitlines() if "cards=" in l))
    rep.check("devtmpfs=0 vt=0" in nd, "测试内核和原厂 GKI 一样没有 devtmpfs、没有 VT")
    st = (read(d, "system-state.txt") or "").strip()
    rep.check(st == "running", "开机完成后系统状态 = running（不是 degraded）", st)
    failed = (read(d, "failed-units.txt") or "").strip()
    rep.check(read(d, "failed-units.txt") is not None and failed == "", "没有失败的单元", failed.replace("\n", " | "))
    cu = read(d, "compositor-unit.txt") or ""
    units = dict((m.group(1), m.group(2)) for m in re.finditer(r"== (\S+)\n((?:(?!== ).*\n?)*)", cu))
    u = units.get("psl-compositor.service", "")
    rep.check("LoadState=loaded" in u and "ActiveState=inactive" in u and "ConditionResult=no" in u,
              "psl-compositor.service 被启动条件跳过（inactive，ConditionResult=no）",
              " ".join(l for l in u.splitlines() if l.split("=")[0] in ("LoadState", "ActiveState", "SubState", "ConditionResult")))
    rep.check("ConditionPathExistsGlob=/sys/class/drm/card[0-9]*" in u.splitlines(), "psl-compositor.service 带着“有 DRM 设备才启动”的条件（ConditionPathExistsGlob=/sys/class/drm/card[0-9]*）",
              " ".join(l for l in u.splitlines() if l.startswith("Condition")))
    cp = read(d, "compositor-unit-copy.txt") or ""
    rep.check("start_rc=0" in cp and "ActiveState=inactive" in cp and "ConditionResult=no" in cp and "ExecMainStartTimestampMonotonic=0" in cp
              and "state_after=running" in cp and ".service.d/" not in cp,
              "包里的单元文件单独拿出来（不带 stageA 的 drop-in）手动启动：同样被条件跳过，系统仍是 running",
              " ".join(l for l in cp.splitlines() if not l.startswith(("#", "Condition"))))
    rep.check("NRestarts=0" in u and "ExecMainStartTimestampMonotonic=0" in u, "psl-compositor.service 一次都没有被执行、没有重启过",
              " ".join(l for l in u.splitlines() if l.startswith(("NRestarts", "ExecMainStart"))))
    v = units.get("psl-compositor-vt.service", "")
    rep.check("ActiveState=inactive" in v and "NRestarts=0" in v, "psl-compositor-vt.service 同样没有启动")
    j = read(d, "journal.txt") or ""
    rep.check("psl-compositor.service: Scheduled restart job" not in j and "psl-compositor.service: Failed" not in j,
              "日志里没有 psl-compositor.service 的重启或失败记录")
    rep.check("sway_procs=0" in nd, "没有 sway 进程")
    rep.check("logind=active" in nd and "user=active" in nd and "monado_socket=active" in nd,
              "其余部分照常：logind、psl 的用户会话、monado.socket 都是 active", " ".join(l for l in nd.splitlines() if l.startswith(("logind", "user", "monado"))))
    # 没有显示设备时的 Monado：null 合成器，客户端照样跑
    env = read(d, "monado-env-null.txt") or ""
    rep.check("XRT_COMPOSITOR_NULL=1" in env.split() and "PSL_XR_PATH_RESOLVED=none" in env.split(), "[xr-null] 没有显示设备时 psl-xr-env 给 Monado 选了 null 合成器（不上屏）")
    log = read(d, "xr-null.log") or ""
    m = re.search(r'system "([^"]*)"', log)
    rep.check("runtime Monado" in log and bool(m) and "PICO Space Pro" in m.group(1), "[xr-null] OpenXR 客户端连上了 Monado，头显是 pico_swan", m.group(1) if m else "没有 system 行")
    dm = re.search(r"done, (\d+) frames submitted", log)      # --frames 8：结束会话的那一圈可能再多提交一帧
    rep.check(bool(dm) and int(dm.group(1)) >= 8 and "PSL-COMPTEST xr-null rc=0" in serial, "[xr-null] 客户端提交完 ≥8 帧后正常退出（退出码 0）",
              dm.group(0) if dm else "没有 done 行")
    poses = set(re.findall(r"submitted, head pos \(([^)]*)\) ori \(([^)]*)\)", log))
    rep.check(len(poses) >= 2 and set(re.findall(r"flags (0x[0-9a-f]+)", log)) == {"0xf"}, "[xr-null] 头部位姿逐帧在变且有效（sim 数据源）", "%d 种位姿" % len(poses))
    after = read(d, "after-xr-null.txt") or ""
    rep.check("system=running" in after and "failed_system=0" in after and "failed_user=0" in after, "[xr-null] 之后系统仍是 running，系统和用户单元都没有失败的", after.strip().replace("\n", " "))

def scenario_nopatch(rep, d):
    """内核不带头显补丁的参数，QEMU 的显卡直接给 3552x3840（devtools 的模拟器就是这样）。"""
    common(rep, d, "nopatch")
    cmd = read(d, "cmdline.txt") or ""
    rep.check("psl_hmd" not in cmd and "psl_non_desktop" not in cmd, "内核命令行没有头显补丁的参数", cmd.strip())
    outs = outputs(rep, d, "boot")
    check_output(rep, outs, "boot", "Virtual-1", 3552, 3840)
    modes = set((m.get("width"), m.get("height")) for m in outs.get("Virtual-1", {}).get("modes", []))
    rep.check((3552, 3840) in modes and (4160, 2176) not in modes, "[boot] 模式表里有 QEMU 给的 3552x3840，没有 4160x2176")
    st = read(d, "state-boot.env") or ""
    rep.check("PSL_HMD_MODE_SET=1" in st.split() and "PSL_HMD_IS_OUTPUT=1" in st.split(), "[boot] 链路模式是从模式表里选的（PSL_HMD_MODE_SET=1）")
    img = load_shot(rep, d, "wl-nopatch", (3552, 3840))
    if img is not None:
        quadrants(rep, img, "[wl-nopatch] Wayland 客户端全屏", (0, 0, 3552, 3840), [RED, GREEN, BLUE, WHITE])
    check_xr(rep, d, "xr-nopatch-bypass", "window", (1776, 3840), "bypass", (3552, 3840),
             [(0, 0, 1776, 3840), (1776, 0, 1776, 3840)], "none")
    # DPU：模式表里没有 → 自定义模式回退
    st = (read(d, "state-dpu.env") or "").split()
    ms = [x.split("=", 1)[1] for x in st if x.startswith("PSL_HMD_MODE_SET=")]
    rep.check("PSL_HMD_IS_OUTPUT=1" in st and ms in (["0"], ["custom"]), "[dpu] 模式表里没有 4160x2176 时会话照样起来（走了自定义模式回退）",
              "PSL_HMD_MODE_SET=%s" % ",".join(ms))
    j = read(d, "journal.txt") or ""
    rep.check("unrecognized option" not in j, "[dpu] swaymsg 没有把 --custom 当成自己的选项（日志里没有 unrecognized option）")
    cur = (outputs(rep, d, "dpu").get("Virtual-1", {}).get("current_mode") or {})
    if ms == ["custom"]:
        rep.check((cur.get("width"), cur.get("height")) == (4160, 2176), "[dpu] 自定义模式设上了：Virtual-1 = 4160x2176", "实际 %sx%s" % (cur.get("width"), cur.get("height")))
        check_xr(rep, d, "xr-nopatch-dpu", "window", (2176, 2080), "dpu", (4160, 2176),
                 [(0, 0, 2080, 2176), (2080, 0, 2080, 2176)], "right")
    else:
        # 驱动拒绝自定义模式时：必须有告警，输出保持原来的模式（这时 DPU 的像素布局没法断言）
        rep.check("自定义模式 4160x2176@90Hz 也设不上" in j and (cur.get("width"), cur.get("height")) == (3552, 3840),
                  "[dpu] 驱动拒绝了自定义模式：有告警，输出保持 3552x3840", "实际 %sx%s" % (cur.get("width"), cur.get("height")))
    rep.check("code=killed, status=11/SEGV" not in (read(d, "sway.log") or ""), "合成器没有崩溃过")

def scenario_mark(rep, d, sc):
    """帧号标记带（PSL_FRAME_MARK=1）+ 眼标记图案，bypass。sc = mark-window | mark-lease。"""
    path = sc.split("-")[1]; name = "xr-" + sc
    common(rep, d, sc)
    if not rep.check(os.path.exists(FRAME_MARK_TOOL), "Stage B 的参考解码器 frame-mark.py 在（只读挂载）", FRAME_MARK_TOOL):
        return
    log = read(d, "xr-%s.log" % name) or ""
    rep.check("pattern eyemark" in log, "[%s] 客户端画的是眼标记图案" % name)
    frames = [int(x) for x in re.findall(r"frame (\d+) submitted", log)]
    rep.check(len(frames) >= 12, "[%s] 客户端提交了 ≥12 帧" % name, "%d 帧" % len(frames))
    env = read(d, "monado-env-%s.txt" % name) or ""
    rep.check("PSL_XR_PATH_RESOLVED=%s" % path in env, "[%s] 上屏方式 = %s" % (name, path))
    mlog = read(d, "monado-%s.log" % name) or ""
    if path == "lease":
        rep.check("Lease granted" in mlog, "[%s] 合成器把头显连接器租给了 Monado（Lease granted）" % name)
    rep.check("display bypass" in mlog or "bypass" in mlog, "[%s] pico_swan 的链路模式 = bypass" % name)
    rep.check("PSL frame mark: on, cell 8, origin tl" in mlog, "[%s] Monado 打开了标记带（cell 8，左上角）" % name)
    # 独立通道：Monado 日志里每帧一行帧号
    logged = [(int(a), b) for a, b in re.findall(r"PSL frame mark: frame (\d+) bytes ([0-9a-f]{16})", mlog)]
    nums = [a for a, _ in logged]
    rep.check(len(nums) >= 8 and nums == list(range(1, len(nums) + 1)), "[%s] Monado 日志里的帧号从 1 起逐帧 +1、不重复" % name,
              "%d 帧，%s…%s" % (len(nums), nums[:1], nums[-1:]))
    if logged:
        ok = all(mark_encode(a) == b for a, b in (logged[0], logged[len(logged) // 2], logged[-1]))
        rep.check(ok, "[%s] Monado 算出的 8 个字节 = 参考实现 encode 的结果（第一、中间、最后一帧）" % name, "%d → %s" % logged[-1])
    # 连拍：每一张不同的标记带都由参考解码器读
    strips = sorted(glob.glob(os.path.join(d, "%s-b[0-9]*.ppm" % name)))
    seq = []; bad_after = []; before = 0
    for sp in strips:
        no, kind, flags = mark_decode(sp)
        if no is None:
            if seq: bad_after.append("%s: %s" % (os.path.basename(sp), kind))
            else: before += 1
            continue
        seq.append(no)
        if kind != "in" or flags != 0:
            bad_after.append("%s: kind=%s flags=%s" % (os.path.basename(sp), kind, flags))
    ack = (read(d, "ack-%s-burst" % name) or "0 0").split()
    rep.check(len(seq) >= 8, "[%s] 连拍里读出 ≥8 张带标记的画面" % name, "截屏 %s 次，不同的 %d 张，其中第一帧之前没有标记的 %d 张" % (ack[0], len(strips), before))
    rep.check(not bad_after, "[%s] 第一帧之后每一张都读得出标记（kind=in，flags=0）" % name, "; ".join(bad_after[:4]))
    rep.check(seq == sorted(seq), "[%s] 屏上的帧号只增不减" % name, " ".join(map(str, seq[:40])))
    distinct = sorted(set(seq))
    # 连拍是采样（实际约 0.8 秒一次），停留时间比它短的帧拍不到：Monado 刚启动、客户端的第一帧还没到时的几帧清屏帧
    # 相隔只有 0.1–0.3 秒。所以按 Monado 日志的时间戳分两类：停留 ≥ DWELL 秒的帧号必须每一个都在屏上读到；
    # 停留更短的只要求不出现乱序（上面那条），读不到的列出来。另外要求读到的最后 8 个帧号连续。
    DWELL = 2.0
    ts = dict((int(n), float(t)) for t, n in re.findall(r"^\[\s*([0-9.]+)\].*PSL frame mark: frame (\d+) bytes", read(d, "journal.txt") or "", re.M))
    last = distinct[-1] if distinct else 0
    must = [n for n in range(1, last) if n in ts and n + 1 in ts and ts[n + 1] - ts[n] >= DWELL]
    short = [n for n in range(1, last) if n in ts and n + 1 in ts and ts[n + 1] - ts[n] < DWELL]
    missing = [n for n in must if n not in distinct]
    rep.check(len(must) >= 6 and not missing, "[%s] 停留 ≥%g 秒的帧号每一个都在屏上读到（没有丢帧、没有跳号）" % (name, DWELL),
              "这样的帧 %d 个：%s；没读到 %s" % (len(must), " ".join(map(str, must)), missing or "无"))
    tail = distinct[-8:]
    rep.check(len(tail) == 8 and tail == list(range(tail[0], tail[0] + 8)), "[%s] 屏上读到的最后 8 个帧号连续" % name, " ".join(map(str, tail)))
    print("NOTE  [%s] 停留不足 %g 秒、连拍拍不到也不算失败的帧号：%s（其中读到了 %s）" % (name, DWELL, " ".join(map(str, short)) or "无", " ".join(str(n) for n in short if n in distinct) or "无"))
    rep.check(bool(distinct) and distinct[0] == 1, "[%s] 屏上的第一个帧号是 1" % name, "实际 %s" % distinct[:1])
    rep.check(bool(distinct) and set(distinct) <= set(nums), "[%s] 屏上读出的每个帧号都在 Monado 的日志里（像素和独立通道一致）" % name)
    # 整帧：标记带 + 两眼的眼标记图案
    full = os.path.join(d, name + ".ppm")
    if os.path.exists(full):
        no, kind, flags = mark_decode(full)
        rep.check(no is not None and kind == "in" and bool(distinct) and no >= distinct[-1] and no in nums,
                  "[%s] 整帧截屏左上角读出帧号（不小于连拍里的最后一个，且在日志里）" % name, "frame_no=%s %s" % (no, kind))
    img = load_shot(rep, d, name, (3552, 3840))
    if img is not None:
        eyemark(rep, img, "[%s] 左半 1776x3840" % name, (0, 0, 1776, 3840), 0)
        eyemark(rep, img, "[%s] 右半 1776x3840" % name, (1776, 0, 1776, 3840), 1)
    rep.check("code=killed, status=11/SEGV" not in (read(d, "sway.log") or ""), "合成器没有崩溃过")
    for sp in strips:
        if os.environ.get("KEEP_PPM") != "1" and sp not in (strips[:1] + strips[-3:]):
            os.remove(sp)             # 留第一张和最后三张作证，其余删掉

def scenario_dfs(rep, d, sc):
    """DPU 模式 + DFS 编码 + 帧内元数据行（实验格式）+ 帧号标记带。sc = dfs-window | dfs-lease。
    每次运行的配置要和 tests/guest/run.sh 里 xr_dfs 的调用一致。"""
    path = sc.split("-")[1]
    common(rep, d, sc)
    ok = rep.check(os.path.exists(dfs_checks.AP_TOOL), "AP 侧样本生成器 ap_dfs_samples.py 在（只读挂载）", dfs_checks.AP_TOOL)
    ok &= rep.check(os.path.exists(FRAME_MARK_TOOL), "Stage B 的参考解码器 frame-mark.py 在（只读挂载）", FRAME_MARK_TOOL)
    if not ok:
        return
    outs = outputs(rep, d, "dpu")
    if path == "window":
        check_output(rep, outs, "dpu", "Virtual-1", 4160, 2176, 90)
    runs = [("xr-" + sc, dict(mirror="none", gaze=(0.0, 0.0), meta_row="top", band="bl"))]
    if sc == "dfs-window":   # 变体：没有证据的几项换成另一种取值，确认它们真的可配置
        runs.append(("xr-" + sc + "-var", dict(mirror="x", gaze=(0.4, -0.25), meta_row="bottom", band="tl")))
    for name, cfg in runs:
        log = read(d, "xr-%s.log" % name) or ""
        rep.check("pattern dfsgrid" in log, "[%s] 客户端画的是坐标网格图案" % name)
        m = re.search(r'views (\d+)x(\d+) \+ (\d+)x(\d+)', log)
        rep.check(bool(m) and tuple(map(int, m.groups())) == (3840, 3552, 3840, 3552), "[%s] 每眼推荐尺寸 = 3840x3552（面板尺寸，眼图转 90°）" % name, m.group(0) if m else "没有 system 行")
        rep.check(len(re.findall(r"frame (\d+) submitted", log)) >= 4, "[%s] 客户端提交了 ≥4 帧" % name)
        rep.check(re.search(r"done, \d+ frames submitted", log) is not None, "[%s] 客户端收到 SIGTERM 后正常结束会话" % name)
        env = read(d, "monado-env-%s.txt" % name) or ""
        rep.check("PSL_XR_PATH_RESOLVED=%s" % path in env and "PICO_SWAN_DISPLAY_MODE=dpu" in env and "PICO_SWAN_VIEW_ROT=right" in env,
                  "[%s] 上屏方式 = %s，链路模式 dpu，眼图旋转 right" % (name, path))
        mlog = read(d, "monado-%s.log" % name) or ""
        if path == "lease":
            rep.check("Lease granted" in mlog, "[%s] 合成器把头显连接器租给了 Monado（Lease granted）" % name)
        gz = "gaze (%g, %g)" % cfg["gaze"]
        rep.check("EXPERIMENTAL DFS encoding" in mlog and gz in mlog and ("mirror %s." % cfg["mirror"]) in mlog,
                  "[%s] pico_swan 打开了 DFS 编码并标明是实验格式（%s，镜像 %s）" % (name, gz, cfg["mirror"]),
                  (re.search(r"EXPERIMENTAL DFS encoding.*", mlog) or [""])[0][:200])
        rep.check(("PSL DFS meta: on (experimental format), row %s" % cfg["meta_row"]) in mlog and "placeholder zeros" in mlog,
                  "[%s] Monado 打开了元数据行（%s，常量区是占位值）" % (name, {"top": "首行", "bottom": "末行"}[cfg["meta_row"]]))
        hx = re.search(r"PSL DFS meta: words ([0-9a-f]{688})", mlog)
        rep.check(bool(hx), "[%s] Monado 日志里记了元数据的 344 个字节" % name)
        rep.check(("PSL frame mark: on, cell 8, origin %s" % cfg["band"]) in mlog and "same edge" not in mlog,
                  "[%s] 帧号标记带在另一头（%s），没有和元数据行抢同一条边" % (name, {"bl": "左下角", "tl": "左上角"}[cfg["band"]]))
        nums = [int(a) for a in re.findall(r"PSL frame mark: frame (\d+) bytes", mlog)]
        full = os.path.join(d, name + ".ppm")
        if os.path.exists(full):
            no, kind, flags = mark_decode(full, origin=cfg["band"])
            rep.check(no is not None and kind == "in" and no in nums, "[%s] 整帧截屏的%s读出帧号（参考解码器，--origin %s），且在 Monado 日志里" % (name, {"bl": "左下角", "tl": "左上角"}[cfg["band"]], cfg["band"]),
                      "frame_no=%s %s" % (no, kind))
        img = load_shot(rep, d, name, (4160, 2176))
        if img is not None:
            dfs_checks.check_frame(rep, img, "[%s]" % name, rot="right", logged_hex=hx.group(1) if hx else None, **cfg)
    rep.check("code=killed, status=11/SEGV" not in (read(d, "sway.log") or ""), "合成器没有崩溃过")

def scenario_mr(rep, d, sc):
    """MR 透视的 Alpha 载体（PICO_SWAN_MR=1，实验格式）+ 帧号标记带。sc = mr-window | mr-lease | mrq-window | mrq-lease。
    一次启动里先 Bypass（PROFILE=hmd-bypass-mr，7104x3840）再 DPU（PROFILE=hmd-dpu-mr，8320x2176，带 DFS 和元数据行）。
    mrq-*：客户端提交三个图层（psl-xr-bars --pattern mrquads），走 Monado 合并图层的路径。"""
    path = sc.split("-")[1]; pattern = "mrquads" if sc.startswith("mrq-") else "mr"
    common(rep, d, sc)
    ok = rep.check(os.path.exists(dfs_checks.AP_TOOL), "AP 侧样本生成器 ap_dfs_samples.py 在（只读挂载）", dfs_checks.AP_TOOL)
    ok &= rep.check(os.path.exists(FRAME_MARK_TOOL), "Stage B 的参考解码器 frame-mark.py 在（只读挂载）", FRAME_MARK_TOOL)
    if not ok:
        return
    for link, tag, size, eye_wh, hz, band, profile in (("bypass", "bypass", (7104, 3840), (1776, 3840), 72, "tl", "hmd-bypass-mr"),
                                                       ("dpu", "dpu", (8320, 2176), (3840, 3552), 90, "bl", "hmd-dpu-mr")):
        name = "xr-%s-%s" % (sc, tag)
        st = read(d, "state-mr-%s.env" % tag) or ""
        rep.check("PSL_PROFILE=%s" % profile in st.split(), "[%s] 会话用的是配置 %s" % (name, profile))
        if path == "window":
            check_output(rep, outputs(rep, d, "mr-%s" % tag), "mr-%s" % tag, "Virtual-1", size[0], size[1], hz)
            rep.check("PSL_HMD_MODE_SET=1" in st.split(), "[%s] 双倍宽的模式是从连接器的模式表里选的（测试内核提供）" % name)
        log = read(d, "xr-%s.log" % name) or ""
        rep.check(("pattern %s\n" % pattern) in log, "[%s] 客户端画的是 MR 测试图案（%s）" % (name, "投影图层 + 两个四边形图层" if pattern == "mrquads" else "一个投影图层"))
        bm = re.search(r"environment blend modes((?: \d+)+)", log)
        rep.check(bool(bm) and bm.group(1).split()[:1] == ["3"] and "1" in bm.group(1).split(),
                  "[%s] 运行时报告的环境混合模式：ALPHA_BLEND（首选）和 OPAQUE" % name, bm.group(0) if bm else "没有这一行")
        m = re.search(r'views (\d+)x(\d+) \+ (\d+)x(\d+)', log)
        rep.check(bool(m) and tuple(map(int, m.groups())) == eye_wh + eye_wh, "[%s] 每眼推荐尺寸 = %dx%d（不随链路帧加宽而变）" % ((name,) + eye_wh), m.group(0) if m else "")
        rep.check(len(re.findall(r"frame (\d+) submitted", log)) >= 4, "[%s] 客户端提交了 ≥4 帧" % name)
        rep.check(re.search(r"done, \d+ frames submitted", log) is not None, "[%s] 客户端收到 SIGTERM 后正常结束会话" % name)
        env = read(d, "monado-env-%s.txt" % name) or ""
        rep.check("PSL_XR_PATH_RESOLVED=%s" % path in env and "PICO_SWAN_MR=1" in env and ("PICO_SWAN_DISPLAY_MODE=%s" % link) in env,
                  "[%s] 上屏方式 = %s，链路模式 %s，MR 打开（由配置文件给出）" % (name, path, link))
        mlog = read(d, "monado-%s.log" % name) or ""
        if path == "lease":
            rep.check("Lease granted" in mlog, "[%s] 合成器把头显连接器租给了 Monado（Lease granted）" % name)
            mm = re.search(r"Choosing (?:Vk|KMS) direct mode \d+: (\d+)x(\d+)@", mlog)
            rep.check(bool(mm) and (int(mm.group(1)), int(mm.group(2))) == size, "[%s] 租约下 Monado 选的模式 = %dx%d" % ((name,) + size), mm.group(0) if mm else "日志里没有选模式的行")
        rep.check("EXPERIMENTAL MR alpha carrier" in mlog and ("screen %dx%d" % size) in mlog, "[%s] pico_swan 打开了 MR 载体并标明是实验格式（屏 %dx%d）" % ((name,) + size))
        rep.check("does not keep alpha" not in mlog, "[%s] 没有“图层合并不保留 Alpha”的告警" % name)
        hx = None
        if link == "dpu":
            rep.check("EXPERIMENTAL DFS encoding" in mlog, "[%s] DFS 编码打开" % name)
            hx = re.search(r"PSL DFS meta: words ([0-9a-f]{688})", mlog)
            rep.check(bool(hx) and "x=0 and x=2080" in mlog, "[%s] 元数据行在左半：两眼的起点是第 0 列和第 2080 列" % name)
        rep.check(("PSL frame mark: on, cell 8, origin %s" % band) in mlog, "[%s] 帧号标记带打开（%s）" % (name, band))
        nums = [int(a) for a in re.findall(r"PSL frame mark: frame (\d+) bytes", mlog)]
        full = os.path.join(d, name + ".ppm")
        if os.path.exists(full):
            no, kind, flags = mark_decode(full, origin=band)
            rep.check(no is not None and kind == "in" and no in nums, "[%s] 整帧截屏左半的%s读出帧号（参考解码器），且在 Monado 日志里" % (name, {"bl": "左下角", "tl": "左上角"}[band]),
                      "frame_no=%s %s" % (no, kind))
        first = None
        if os.path.exists(full):
            first = no
        img = load_shot(rep, d, name, size)
        if img is not None:
            c0 = rep.failed
            mr_checks.check_frame(rep, img, "[%s]" % name, link, band=band, logged_hex=hx.group(1) if hx else None, pattern=pattern)
            # 连续多帧：之后合成器每画一帧又截了一张，每一张都做同样的检查
            results = [(first, rep.failed - c0, "见上面的 FAIL 行")] + mr_more_frames(rep, d, name, size, link, band, hx.group(1) if hx else None, pattern)
            mr_checks.sequence_verdict(rep, "[%s]" % name, results)
        mr_view_poses(rep, name, log)
    if pattern == "mrquads":
        mr_negative_yaw(rep, d, "xr-%s-yaw" % sc)
        if path == "window":
            mr_sequence(rep, d, "xr-%s-seq" % sc)
    rep.check("code=killed, status=11/SEGV" not in (read(d, "sway.log") or ""), "合成器没有崩溃过")

def mr_more_frames(rep, d, name, size, link, band, logged_hex, pattern, proj_yaw=0.0):
    """<名字>-f2 … 的整帧截屏：读帧号，做和第一张一样的检查（不逐条打印）。→ [(帧号, 失败条数, 第一条失败)]"""
    out = []
    for k in range(2, 40):
        fk = "%s-f%d" % (name, k); p = os.path.join(d, fk + ".ppm")
        if not os.path.exists(p):
            break
        no, kind, _ = mark_decode(p, origin=band)
        img = load_shot(rep, d, fk, size)
        if img is None:
            out.append((None, 1, "截屏不可用")); continue
        c = mr_checks.Collect()
        mr_checks.check_frame(c, img, "[%s]" % fk, link, band=band, logged_hex=logged_hex, pattern=pattern, proj_yaw=proj_yaw)
        out.append((no if kind == "in" else None, c.failed, c.fails[0] if c.fails else ""))
    return out

def mr_view_poses(rep, name, log):
    """头在动（copro-sim 的轨迹），但 VIEW 空间里定位出来的视图位姿就是眼的位姿，不能跟着变：变了的话，
    头锁定的投影图层在 Monado 合并图层的路径上会被重投影（M3 端到端用例里隔帧不符的原因）。"""
    m = re.search(r"done, (\d+) frames submitted, (\d+) distinct head poses", log)
    v = re.search(r"view poses in VIEW space: (\d+) distinct, max deviation ([0-9.]+) deg", log)
    rep.check(bool(m) and int(m.group(2)) >= 4, "[%s] 头在动：客户端每帧定位到的头部位姿在变" % name, m.group(0) if m else "没有这一行")
    rep.check(bool(v) and int(v.group(1)) == 1 and float(v.group(2)) == 0.0, "[%s] VIEW 空间里的视图位姿每一帧都相同（头的运动没有漏进去）" % name,
              v.group(0) if v else "没有这一行")

def mr_negative_yaw(rep, d, name):
    """反向用例（真实的链路）：客户端把投影图层的位姿转 0.3° 再提交。Monado 合并图层时按位姿重投影它，
    所以每一帧都必须被逐帧检查判为不符，并且符合“投影图层转了 0.3°、四边形不动”的模型。"""
    size = (7104, 3840)
    log = read(d, "xr-%s.log" % name) or ""
    rep.check("NEGATIVE TEST: projection view poses turned by 0.3000 degrees" in log, "[%s] 反向用例：客户端把投影图层的位姿转了 0.3°" % name)
    full = os.path.join(d, name + ".ppm")
    no = mark_decode(full, origin="tl")[0] if os.path.exists(full) else None
    img = load_shot(rep, d, name, size)
    if img is None:
        return
    def both(im):
        a = mr_checks.Collect(); mr_checks.check_frame(a, im, "T", "bypass", band="tl", pattern="mrquads")
        b = [mr_checks.Collect(), mr_checks.Collect()]
        for c, yaw in zip(b, (0.3, -0.3)):
            mr_checks.check_frame(c, im, "T", "bypass", band="tl", pattern="mrquads", proj_yaw=yaw)
        return a, b
    a, b = both(img)
    frames = [(no, a, b)]
    for k in range(2, 40):
        fk = "%s-f%d" % (name, k); p = os.path.join(d, fk + ".ppm")
        if not os.path.exists(p): break
        nk = mark_decode(p, origin="tl")[0]
        im = load_shot(rep, d, fk, size)
        if im is not None:
            frames.append((nk,) + both(im))
    rep.check(len(frames) >= 2 and all(f[1].failed > 0 for f in frames), "[%s] 反向用例：%d 帧都被逐帧检查判为不符" % (name, len(frames)),
              "；".join("第 %s 帧 %d 条不符" % (f[0], f[1].failed) for f in frames))
    q = mr_checks.Collect()
    rep.check(not mr_checks.sequence_verdict(q, "T", [(f[0], f[1].failed, "") for f in frames], min_distinct=1), "[%s] 反向用例：连续多帧的结论是失败" % name)
    rep.check(all(min(c.failed for c in f[2]) == 0 for f in frames), "[%s] 反向用例：每一帧都符合“投影图层转了 0.3°、四边形图层不动”的模型" % name,
              "；".join("第 %s 帧 +0.3°: %d 条不符, −0.3°: %d 条不符" % (f[0], f[2][0].failed, f[2][1].failed) for f in frames))

def mr_sequence(rep, d, name):
    """M3 端到端用例里出过隔帧不符的那个顺序（窗口路径，Bypass MR）：头显输出换成 90 Hz 的自定义模式 → monado.service
    重启 → 单图层的 mr 图案连续多帧 → 运行时不重启、只把客户端换成 mrquads，连续多帧。"""
    size = (7104, 3840)
    check_output(rep, outputs(rep, d, "seq-90hz-%s" % name), "seq-90hz", "Virtual-1", size[0], size[1], 90)
    pids = []
    for pat in ("mr", "mrquads"):
        t = read(d, "seq-monado-%s-%s.txt" % (name, pat)) or ""
        m = re.search(r"MainPID=(\d+)", t)
        rep.check("monado_active=active" in t and bool(m) and m.group(1) != "0", "[%s] %s 客户端退出后 monado.service 还在运行" % (name, pat), t.replace("\n", " ")[:120])
        pids.append(m.group(1) if m else None)
    rep.check(pids[0] is not None and pids[0] == pids[1], "[%s] 两个客户端之间运行时没有重启（同一个进程）" % name, "MainPID %s → %s" % tuple(pids))
    mlog = read(d, "monado-%s.log" % name) or ""
    rep.check(len(re.findall(r"EXPERIMENTAL MR alpha carrier", mlog)) >= 2, "[%s] monado.service 在 90 Hz 之后重启过一次（日志里有两次启动）" % name)
    for pat in ("mr", "mrquads"):
        nm = "%s-%s" % (name, pat)
        log = read(d, "xr-%s.log" % nm) or ""
        rep.check(("pattern %s\n" % pat) in log, "[%s] 客户端画的是 %s 图案" % (nm, pat))
        full = os.path.join(d, nm + ".ppm")
        no = mark_decode(full, origin="tl")[0] if os.path.exists(full) else None
        img = load_shot(rep, d, nm, size)
        if img is not None:
            c = mr_checks.Collect()
            mr_checks.check_frame(c, img, "[%s]" % nm, "bypass", band="tl", pattern=pat)
            results = [(no, c.failed, c.fails[0] if c.fails else "")] + mr_more_frames(rep, d, nm, size, "bypass", "tl", None, pat)
            mr_checks.sequence_verdict(rep, "[%s]" % nm, results)
        mr_view_poses(rep, nm, log)

def scenario_swapchain(rep, d):
    """租约路径上运行中创建交换链。合成器正在画一帧（软件渲染几十秒）时，Monado 里创建交换链的那次提交要排在它后面，
    默认只等 10 秒。超时是允许的（客户端拿到错误），但 Monado 不能因此崩溃；用 PSL_VK_CMD_WAIT_ATTEMPTS 放宽后必须成功。"""
    sc = "swapchain-lease"
    common(rep, d, sc)
    for tag, relaxed in (("default", False), ("wait", True)):
        name = "xr-%s-%s" % (sc, tag)
        log = read(d, "xr-%s.log" % name) or ""
        mlog = read(d, "monado-%s.log" % name) or ""
        late = read(d, "late-%s.txt" % name) or ""
        res = re.search(r"late swapchain: (XR_\w+)", log)
        timed_out = "vkWaitForFences: VK_TIMEOUT" in mlog
        rep.check("Lease granted" in mlog, "[%s] 走的是 DRM 租约路径" % name)
        rep.check(bool(res), "[%s] 客户端在运行中创建了交换链并拿到了结果" % name, res.group(1) if res else "没有结果行（客户端或 Monado 中途没了）")
        if relaxed:
            rep.check(bool(res) and res.group(1) == "XR_SUCCESS" and not timed_out, "[%s] 放宽等待（PSL_VK_CMD_WAIT_ATTEMPTS=1800）后创建成功，没有超时" % name,
                      "%s，超时 %s" % (res.group(1) if res else "?", timed_out))
        else:
            rep.check(bool(res) and ((res.group(1) == "XR_ERROR_RUNTIME_FAILURE") == timed_out), "[%s] 默认的等待：超时则客户端拿到 XR_ERROR_RUNTIME_FAILURE，没超时则成功" % name,
                      "%s，超时 %s" % (res.group(1) if res else "?", timed_out))
            print("NOTE  [%s] 这一次默认的 10 秒等待%s" % (name, "超时了（出错路径被走到）" if timed_out else "没有超时（出错路径没有被走到，这一轮对崩溃没有检验力）"))
            if timed_out:
                rep.check("waiting for the device to go idle before cleaning up" in mlog, "[%s] 超时之后先等设备空闲再清理" % name)
        ex = (read(d, "monado-exit-%s.txt" % name) or "").strip()
        rep.check("monado=active" in late and "SEGV" not in ex and "status=11" not in ex, "[%s] 之后 Monado 还在运行，没有段错误" % name,
                  (late.strip().replace("\n", " ") + " " + ex)[:300])
        fa = re.search(r"frames_at_result=(\d+)\s+frames_after=(\d+)", late)
        rep.check("client_procs=1" in late and bool(fa) and int(fa.group(2)) >= int(fa.group(1)) + 2, "[%s] 客户端还在，之后又提交了 ≥2 帧" % name, late.strip().replace("\n", " "))
        rep.check(re.search(r"done, \d+ frames submitted", log) is not None, "[%s] 客户端收到 SIGTERM 后正常结束会话" % name)

def selftest():
    """像素检查必须能判错：正确的图通过；左右眼对调、转错方向、整屏一色、偏移半个象限都必须失败。"""
    rep = Report()
    W, H = 416, 216
    def two_eyes(left, right):
        def fn(x, y):
            q = left if x < W // 2 else right
            lx = x % (W // 2)
            return q[(2 if y >= H // 2 else 0) + (1 if lx >= W // 4 else 0)]
        return fn
    vps = [(0, 0, W // 2, H), (W // 2, 0, W // 2, H)]
    class Quiet(Report):
        def check(self, ok, what, detail=""):
            if ok: self.passed += 1
            else: self.failed += 1
            return ok
    def run(img, lq, rq):
        q = Quiet(); quadrants(q, img, "L", vps[0], lq); quadrants(q, img, "R", vps[1], rq); return q.failed == 0
    good = Image.synth(W, H, two_eyes(XR_LEFT, XR_RIGHT))
    rep.check(run(good, XR_LEFT, XR_RIGHT), "自测：正确的图通过")
    rep.check(not run(Image.synth(W, H, two_eyes(XR_RIGHT, XR_LEFT)), XR_LEFT, XR_RIGHT), "自测：左右眼对调 → 失败")
    rep.check(not run(Image.synth(W, H, two_eyes(rotate(XR_LEFT, "right"), rotate(XR_RIGHT, "right"))), XR_LEFT, XR_RIGHT), "自测：多转了 90° → 失败")
    rep.check(not run(good, rotate(XR_LEFT, "left"), rotate(XR_RIGHT, "left")), "自测：期望方向相反 → 失败")
    rep.check(not run(Image.synth(W, H, lambda x, y: (0, 0, 0)), XR_LEFT, XR_RIGHT), "自测：全黑 → 失败")
    shifted = Image.synth(W, H, lambda x, y: two_eyes(XR_LEFT, XR_RIGHT)((x + W // 8) % W, y))
    rep.check(not run(shifted, XR_LEFT, XR_RIGHT), "自测：横向偏移半个象限 → 失败")
    off = Image.synth(W, H, lambda x, y: tuple(max(0, c - 20) for c in two_eyes(XR_LEFT, XR_RIGHT)(x, y)))
    rep.check(not run(off, XR_LEFT, XR_RIGHT), "自测：颜色偏 20 级 → 失败")
    near = Image.synth(W, H, lambda x, y: tuple(max(0, c - 5) for c in two_eyes(XR_LEFT, XR_RIGHT)(x, y)))
    rep.check(run(near, XR_LEFT, XR_RIGHT), "自测：颜色偏 5 级（容差内）→ 通过")
    # 眼标记图案：两眼各 240x480，并排
    EW, EH = 240, 480
    def em(left_eye, right_eye, flip=False):
        def fn(x, y):
            e = left_eye if x < EW else right_eye
            lx = x % EW
            return eyemark_px(EW, EH, e, EW - 1 - lx if flip else lx, y)
        return Image.synth(2 * EW, EH, fn)
    def run_em(img, rot="none"):
        q = Quiet(); eyemark(q, img, "L", (0, 0, EW, EH), 0, rot); eyemark(q, img, "R", (EW, 0, EW, EH), 1, rot); return q.failed == 0
    rep.check(run_em(em(0, 1)), "自测：眼标记图案正确 → 通过")
    rep.check(not run_em(em(1, 0)), "自测：眼标记左右眼对调 → 失败")
    rep.check(not run_em(em(0, 0)), "自测：眼标记两眼同图 → 失败")
    rep.check(not run_em(em(0, 1, flip=True)), "自测：眼标记左右镜像 → 失败")
    rep.check(not run_em(em(0, 1), "180"), "自测：眼标记期望转了 180° → 失败")
    whole = Image.synth(2 * EW, EH, lambda x, y: eyemark_px(2 * EW, EH, 0, x, y))
    rep.check(not run_em(whole), "自测：整帧只有一幅图（不分左右半）→ 失败")
    dfs_checks.selftest(rep, Quiet)
    mr_checks.selftest(rep, Quiet)
    return rep

# 单张截图的判定（给别的目录用，不依赖本目录的结果目录结构）：期望的画面由 psl-xr-bars / psl-wl-fill 的固定图案决定
SHOT_PATTERNS = {
    # 名字: (尺寸, [(标签, 视口, [左上, 右上, 左下, 右下]), …])
    "xr-bypass": ((3552, 3840), [("左眼视口", (0, 0, 1776, 3840), rotate(XR_LEFT, "none")), ("右眼视口", (1776, 0, 1776, 3840), rotate(XR_RIGHT, "none"))]),
    "xr-dpu": ((4160, 2176), [("左眼视口", (0, 0, 2080, 2176), rotate(XR_LEFT, "right")), ("右眼视口", (2080, 0, 2080, 2176), rotate(XR_RIGHT, "right"))]),
}

def check_shot(rep, path, pattern):
    """checks.py --shot <PPM> <图案>。图案：xr-bypass | xr-dpu（psl-xr-bars 在两种链路模式下的画面），
    或 wl:<c0>,<c1>,<c2>,<c3>（psl-wl-fill --fullscreen --colors … 的画面，RRGGBB，任意尺寸）。"""
    try:
        img = Image(path)
    except (OSError, ValueError) as e:
        rep.check(False, "截图可解析", str(e)); return
    if pattern.startswith("wl:"):
        cols = [tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)) for c in pattern[3:].split(",")]
        if len(cols) != 4:
            rep.check(False, "wl: 后面要四个 RRGGBB 颜色"); return
        quadrants(rep, img, "Wayland 客户端全屏 %dx%d" % (img.w, img.h), (0, 0, img.w, img.h), cols)
        return
    if pattern not in SHOT_PATTERNS:
        rep.check(False, "认识这个图案", "%s 不在 %s 里" % (pattern, ", ".join(sorted(SHOT_PATTERNS)) + ", wl:…")); return
    size, views = SHOT_PATTERNS[pattern]
    if not rep.check((img.w, img.h) == size, "截图尺寸 = %dx%d" % size, "实际 %dx%d" % (img.w, img.h)):
        return
    for label, rect, cols in views:
        quadrants(rep, img, label, rect, cols)

if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        rep = selftest(); sc = "checker-selftest"
    elif len(sys.argv) == 4 and sys.argv[1] == "--shot":
        rep = Report(); sc = "shot:" + sys.argv[3]
        check_shot(rep, sys.argv[2], sys.argv[3])
    else:
        sc, d = sys.argv[1], sys.argv[2]
        rep = Report()
        {"window": scenario_window, "lease": scenario_lease, "nodisplay": scenario_nodisplay, "nopatch": scenario_nopatch,
         "mark-window": lambda r, x: scenario_mark(r, x, "mark-window"), "mark-lease": lambda r, x: scenario_mark(r, x, "mark-lease"),
         "dfs-window": lambda r, x: scenario_dfs(r, x, "dfs-window"), "dfs-lease": lambda r, x: scenario_dfs(r, x, "dfs-lease"),
         "mr-window": lambda r, x: scenario_mr(r, x, "mr-window"), "mr-lease": lambda r, x: scenario_mr(r, x, "mr-lease"), "swapchain-lease": scenario_swapchain,
         "mrq-window": lambda r, x: scenario_mr(r, x, "mrq-window"), "mrq-lease": lambda r, x: scenario_mr(r, x, "mrq-lease"), "debug": lambda r, x: r.check(True, "debug 场景不做判定")}[sc](rep, d)
    print("RESULT %s %s pass=%d fail=%d" % (sc, "PASS" if rep.failed == 0 and rep.passed > 0 else "FAIL", rep.passed, rep.failed))
    sys.exit(0 if rep.failed == 0 and rep.passed > 0 else 1)
