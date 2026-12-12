#!/usr/bin/env python3
"""对一次 QEMU 场景的结果目录做判定：截屏像素、合成器报告的输出、各进程的日志。
用法：checks.py <场景> <结果目录>      打印每条检查的 PASS / FAIL，末尾一行 "RESULT <场景> PASS|FAIL pass=N fail=M"
      checks.py --selftest            检查器自测：对合成的正确 / 错误图像，像素检查必须分别通过 / 失败
      checks.py --shot <PPM> <图案>   只判一张截图：xr-bypass | xr-dpu | wl:<c0>,<c1>,<c2>,<c3>（见 check_shot）
截屏是 QEMU 的 screendump（KMS 扫描输出）或合成器截图（grim），PPM（P6）。检查完生成 1/8 的 PNG 缩略图留证，
默认删掉 PPM（一张 40 MB）；KEEP_PPM=1 保留。"""
import json, os, re, struct, sys, zlib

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
        {"window": scenario_window, "lease": scenario_lease, "nodisplay": scenario_nodisplay, "nopatch": scenario_nopatch, "debug": lambda r, x: r.check(True, "debug 场景不做判定")}[sc](rep, d)
    print("RESULT %s %s pass=%d fail=%d" % (sc, "PASS" if rep.failed == 0 and rep.passed > 0 else "FAIL", rep.passed, rep.failed))
    sys.exit(0 if rep.failed == 0 and rep.passed > 0 else 1)
