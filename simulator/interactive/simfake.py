#!/usr/bin/env python3
"""A stand-in for `launch.py start --gui` without QEMU (M5.12): front-end tests on a busy host, no human.

    launch.py start --gui --fake --out DIR [--mode fast|full|debug] [--link L] [--size WxH] [--ready-timeout S]

Walks preparing -> booting -> ready in about 1.2 s and writes DIR/session.json and DIR/live.json in the
real launcher's schemas (docs/simulator/gui-control.md). Serves the same ctl.sock and a small QMP server on
qmp-tools.sock:
  * greeting, qmp_capabilities (required first, as in QEMU), query-status;
  * input-send-event: each call appended to DIR/inputs.jsonl and applied to a fake input bridge
    (F1 flips view/app, F2 what points, rel x/y turn the head at 0.12 degrees per count, W/A/S/D walk at 1.2 m/s, R goes back
    to the start, as psl-simdrive does); in debug mode abs x/y (0 ... 32767) moves the mouse, there is no bridge;
  * screendump (PPM only): a P6 at --size whose pixels follow the preview view and the last input;
  * one asynchronous event (RESUME) right after qmp_capabilities, so clients must skip events;
  * qom-* is refused and noted in DIR/forbidden.jsonl: only the launcher may use the model's hook.
One QMP client at a time, like QEMU. Stops on ctl `stop`, EOF on stdin or SIGINT/SIGTERM, exit 0.
PSL_SIMFAKE_FAIL=die|qemu-exit|guest-timeout|ready-timeout|panel plays one failure instead (exit 1, 6,
-, 5, -). Never takes the run lock and never touches the build tree.

Python 3.9 standard library only.
"""
import json
import math
import os
from pathlib import Path
import shutil
import signal
import socket
import sys
import tempfile
import time

PREP_S, BOOT_S, STOP_S = 0.4, 0.8, 0.3
START_HEAD = (0.0, 1.62, 0.6)
DEG_PER_COUNT = 0.12            # psl-simdrive: one mouse count turns the head this much
WALK_MPS = 1.2
WALK = {"w": (0.0, -1.0), "s": (0.0, 1.0), "a": (-1.0, 0.0), "d": (1.0, 0.0)}   # (right, back) per key
# what the real runs measured (simulator/interactive/README.md), so the app shows plausible numbers
COMPOSED_FPS = {"fast": 12.0, "bypass": 4.2, "dpu": 0.84, "mr": 4.2, "debug": None}    # debug: no runtime
SUBMIT_FPS = 71.6
LATENCY_MS = {"fast": 9.0, "full": 250.0}
VIEW_RGB = {"ap": (24, 44, 96), "left": (112, 32, 32), "right": (32, 104, 44), "sbs": (72, 72, 72)}
FAST_RGB = (40, 60, 84)
WINDOWS_TXT = (
    "window id=browser anchor=room pinned=0 pos=0.000000,1.800000,-1.600000 ori=0,0,0,1 width=0.900000 "
    "pixels=1280x800 output=HEADLESS-1\n"
    "window id=terminal anchor=room pinned=0 pos=-0.420000,1.200000,-1.500000 ori=0,0.135716,0,0.990748 "
    "width=0.700000 pixels=1024x768 output=HEADLESS-2\n"
    "window id=files anchor=room pinned=0 pos=0.420000,1.200000,-1.500000 ori=0,-0.135716,0,0.990748 "
    "width=0.700000 pixels=1024x768 output=HEADLESS-3\n")


class FakeGuest:
    """The parts of the guest a front end can see: the input bridge's state and a few counters."""

    def __init__(self):
        self.mode = "view"
        self.points = "controller"
        self.head = list(START_HEAD)
        self.yaw = 0.0
        self.pitch = 0.0
        self.held = set()
        self.events = 0
        self.inputs = 0
        self.last_input = None
        self.at = [0x4000, 0x4000]       # debug mode: where the mouse is
        self.t = time.monotonic()

    def key(self, qcode, down):
        self.events += 1
        if qcode == "f1" and down:
            self.mode = "app" if self.mode == "view" else "view"
            self.held.clear()
        elif self.mode == "view" and qcode == "f2" and down:      # only the word: rel goes on turning the head
            self.points = "hand" if self.points == "controller" else "controller"
        elif self.mode == "view" and qcode == "r" and down:
            self.head, self.yaw, self.pitch = list(START_HEAD), 0.0, 0.0
        elif qcode in WALK:
            (self.held.add if down else self.held.discard)(qcode)

    def rel(self, axis, value):
        self.events += 1
        if self.mode != "view":
            return
        if axis == "x":                  # mouse right turns the head right: yaw goes down (OpenXR, +Y up)
            self.yaw = (self.yaw - value * DEG_PER_COUNT + 180.0) % 360.0 - 180.0
        elif axis == "y":
            self.pitch = max(-85.0, min(85.0, self.pitch - value * DEG_PER_COUNT))

    def abs(self, axis, value):
        self.events += 1
        self.at[axis == "y"] = max(0, min(0x7fff, value))

    def step(self):
        now = time.monotonic()
        dt, self.t = now - self.t, now
        if self.mode != "view" or not self.held:
            return
        r = math.radians(self.yaw)
        for k in self.held:
            right, back = WALK[k]
            # forward is -Z turned by yaw; right is +X turned by yaw
            self.head[0] += (right * math.cos(r) + back * math.sin(r)) * WALK_MPS * dt
            self.head[2] += (-right * math.sin(r) + back * math.cos(r)) * WALK_MPS * dt


def ppm(w, h, bg, bar_x, bar_y, blk_x, tint):
    """A P6 image: background, a vertical bar (yaw), a horizontal bar (pitch), a block (input count)."""
    bg = bytes(min(255, c + tint) for c in bg)
    bw, bh = max(2, w // 40), max(2, h // 40)

    def paint(row, x, n, rgb):
        x = max(0, min(x, w - 1))
        n = min(n, w - x)
        row[3 * x:3 * (x + n)] = bytes(rgb) * n
    row = bytearray(bg * w)
    paint(row, bar_x, bw, (230, 230, 230))
    brow = bytearray(row)
    paint(brow, blk_x, 16, (250, 200, 40))
    row, brow, hrow = bytes(row), bytes(brow), bytes((230, 230, 230)) * w
    rows = [hrow if bar_y <= y < bar_y + bh else brow if 8 <= y < 24 else row for y in range(h)]
    return b"P6\n%d %d\n255\n" % (w, h) + b"".join(rows)


def make_control(L):
    """The fake's control class: the real GuiControl (same files, same ctl.sock) plus a fake guest and QMP."""

    class FakeControl(L.GuiControl):
        def __init__(self, args, out, run_dir):
            # what live_snapshot() needs before GuiControl writes the first live.json
            self.args = args
            self.debug = args.mode == "debug"
            self.fail = os.environ.get("PSL_SIMFAKE_FAIL", "")
            self.w, self.h = (int(x) for x in args.size.split("x"))
            self.guest = FakeGuest()
            self.view = "sbs"                    # the model's preview starts side by side
            self.t_boot = None
            self.t_ready = None
            self.said = set()
            self.code = None
            super().__init__(out, args, run_dir, fake=True)
            self.inputs_path = self.out / "inputs.jsonl"
            self.forbidden_path = self.out / "forbidden.jsonl"
            for p in (self.inputs_path, self.forbidden_path):
                p.write_text("")
            self.qsrv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.qsrv.bind(self.doc["qmp_tools"])
            self.qsrv.listen(4)
            self.qconn, self.qbuf, self.qcaps = None, b"", False
            self.on_view = None
            (self.out / "share" / "results").mkdir(parents=True, exist_ok=True)
            self.share = self.out / "share"
            self.update(qemu_pid=None, share=str(self.share))

        # -- the fake run ---------------------------------------------------------------------------
        def say(self, text):
            t = round(time.time() - (self.t_boot or self.t0), 1)
            L.log("客体 +%5.1fs  %s" % (t, text))
            self.milestone(t, text)

        def tick(self):
            if self.stop or self.code is not None:
                return
            el = time.time() - self.t0
            if self.t_boot is None:
                if self.fail == "die" and el >= PREP_S / 2:
                    L.die("假的失败：编译客体程序失败（PSL_SIMFAKE_FAIL=die）")
                if el >= PREP_S:
                    self.t_boot = time.time()
                    L.log("QEMU 已启动（替身，%s，画面 %s）" % (self.doc["mode"], self.args.size))
                    self.phase("booting")
                    self.say("start interactive-%s kernel=simfake uptime=0.1s" % self.doc["mode"])
                return
            b = time.time() - self.t_boot
            if self.t_ready is None:
                if b >= BOOT_S / 2 and "half" not in self.said:
                    self.said.add("half")
                    if self.fail == "qemu-exit":
                        self.error("qemu-exit", "QEMU 自己退出了（退出码 1）。qemu.out 最后几行：\n"
                                                "qemu-system-aarch64: 假的失败（PSL_SIMFAKE_FAIL=qemu-exit）",
                                   self.out / "qemu.out")
                        self.code = L.EXIT_QEMU
                        return
                    if self.fail == "guest-timeout":
                        self.say("timeout windows (600s)")
                    else:
                        self.say("reached session at 1.0s")
                if self.fail == "ready-timeout":
                    if b >= self.args.ready_timeout:
                        L.log("没有等到客体就绪（%ss）" % self.args.ready_timeout)
                        self.error("ready-timeout", "等了 %s 秒客体还没就绪" % self.args.ready_timeout,
                                   self.out / "serial.log")
                        self.code = L.EXIT_READY_TIMEOUT
                    return
                if b >= BOOT_S:
                    self.t_ready = time.time()
                    (self.share / "results" / "windows.txt").write_text("" if self.debug else WINDOWS_TXT)
                    self.say("ready uptime=%.1fs" % (1.5 + b))
                    L.log("就绪：启动用时 %.1f 秒（替身）" % b)
                    if self.full:
                        self.on_view = self.fake_view
                    self.phase("ready", ready_s=round(b, 1))
                return
            self.guest.step()
            if self.fail == "panel" and self.full and "panel" not in self.said and time.time() - self.t_ready > 0.5:
                self.said.add("panel")
                self.no_output = "模型没有接上 AP 的输出（frame tap=off）"
                self.error("panel", "面板无输出：" + self.no_output)

        def fake_view(self, v):
            self.view = v
            return "ok view=%s" % v

        def run(self):
            while not self.stop and self.code is None:
                self.pump(0.1)
            if self.code is not None:
                # as the real launcher: its finally passes through stopping before finish() sets failed
                # (phase() ignores it after a die, which already set failed)
                self.on_view = None
                self.phase("stopping")
                return self.code
            L.log("关闭客体（替身，原因 %s）" % self.reason)
            self.on_view = None
            self.phase("stopping")
            end = time.time() + STOP_S
            while time.time() < end:
                self.pump(0.05)
            L.log("已结束（替身）")
            return 0

        # -- live.json from the fake guest, through the launcher's own helpers ------------------------
        def status_dict(self):
            g = self.guest
            up = 1.5 + (time.time() - self.t_boot if self.t_boot else 0.0)
            if self.debug:
                return {"uptime": "%.2f" % up, "xr": "ready", "session": "running", "windows": "0", "attached": "0",
                        "monado": "none", "spaced": "active", "frames": str(int(up * 60))}
            return {"mode": g.mode, "head": "%.4f,%.4f,%.4f" % tuple(g.head), "yaw": "%.3f" % g.yaw,
                    "pitch": "%.3f" % g.pitch, "points": g.points, "keyboards": "1", "mice": "1", "uptime": "%.2f" % up,
                    "xr": "ready", "session": "running", "windows": "3", "attached": "3",
                    "monado": "active", "spaced": "active", "frames": str(int(up * SUBMIT_FPS))}

        def live_snapshot(self):
            ph = self.doc["phase"]
            on = ph in ("booting", "ready", "stopping") and self.t_boot is not None
            st = self.status_dict() if on else {}
            ready = ph == "ready" or (ph == "stopping" and self.t_ready is not None)
            cfps = COMPOSED_FPS[self.doc["link"] if self.full else self.args.mode] if ready else None
            n = 0 if self.debug else self.guest.inputs      # the input bridge measures it
            lat = LATENCY_MS["full" if self.full else "fast"]
            model = None
            if self.full and ph == "ready":
                t = time.time() - self.t_ready
                pw = {"frame": {"tap": "off" if self.no_output else "console", "drops": "0"},
                      "preview": {"view": self.view, "stale": "1" if self.no_output else "0",
                                  "left": str(int(t * cfps)), "in_age_ms": "120", "eye_age_ms": "130"},
                      "live": {"msgs": str(int(t * 250))}, "vst": {"state": "on"},
                      "rate": (0.0, 0.0) if self.no_output else (cfps, 2 * cfps), "no_output": self.no_output}
                model = L.live_model(pw)
            return {"schema": L.LIVE_SCHEMA, "t": round(time.time(), 3), "phase": ph, "elapsed": self.elapsed(),
                    "uptime": L._num(st.get("uptime")), "input": L.live_input(st),
                    "desktop": L.live_desktop(st, (60.0 if self.debug else SUBMIT_FPS) if ready else None),
                    "composed_fps": cfps,
                    "latency": {"bridge_to_compose_ms": lat if n else None, "median_ms": lat if n else None,
                                "n": min(n, 20), "clock": "guest"},
                    "model": model, "no_output": self.no_output if self.full else None,
                    "windows": L.live_windows(self.share / "results" / "windows.txt") if ready else []}

        # -- the fake QMP on qmp-tools.sock ----------------------------------------------------------
        def readers(self):
            r = super().readers()
            r.append(self.qconn if self.qconn is not None else self.qsrv)    # one client at a time
            return r

        def on_readable(self, x):
            if x is self.qsrv:
                self.qconn, _ = self.qsrv.accept()
                self.qbuf, self.qcaps = b"", False
                self.qsend({"QMP": {"version": {"qemu": {"major": 11, "minor": 1, "micro": 4}, "package": "simfake"},
                                    "capabilities": ["oob"]}})
            elif x is self.qconn:
                try:
                    data = self.qconn.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    self.qconn.close()
                    self.qconn = None
                    return
                self.qbuf += data
                while b"\n" in self.qbuf and self.qconn is not None:
                    line, self.qbuf = self.qbuf.split(b"\n", 1)
                    if line.strip():
                        self.qmp_line(line)
            else:
                super().on_readable(x)

        def qsend(self, msg):
            try:
                self.qconn.sendall((json.dumps(msg) + "\n").encode())
            except OSError:
                pass

        def qmp_line(self, line):
            try:
                req = json.loads(line)
                name = req["execute"]
            except (ValueError, KeyError, TypeError):
                return self.qsend({"error": {"class": "GenericError", "desc": "JSON parse error"}})
            args = req.get("arguments") or {}
            rep = self.qmp(name, args)
            if "id" in req:
                rep["id"] = req["id"]
            self.qsend(rep)
            if name == "qmp_capabilities" and "return" in rep:
                ts = time.time()
                self.qsend({"event": "RESUME", "data": {},
                            "timestamp": {"seconds": int(ts), "microseconds": int(ts % 1 * 1e6)}})

        def qmp(self, name, args):
            def err(cls, desc):
                return {"error": {"class": cls, "desc": desc}}
            if name == "qmp_capabilities":
                self.qcaps = True
                return {"return": {}}
            if not self.qcaps:
                return err("CommandNotFound", "Expecting capabilities negotiation with 'qmp_capabilities'")
            if name.startswith("qom-"):
                with open(self.forbidden_path, "a") as f:
                    f.write(json.dumps({"t": round(time.time(), 3), "execute": name, "arguments": args}) + "\n")
                return err("GenericError", "simfake: qom-* 只归启动器用（docs/simulator/gui-control.md）")
            if name == "query-status":
                return {"return": {"running": True, "singlestep": False, "status": "running"}}
            if name == "input-send-event":
                return self.qmp_input(args)
            if name == "screendump":
                return self.qmp_screendump(args)
            if name == "system_powerdown":
                self.request_stop("qmp")
                return {"return": {}}
            return err("CommandNotFound", "The command %s has not been found" % name)

        def qmp_input(self, args):
            evs = args.get("events")
            if not isinstance(evs, list) or not evs:
                return {"error": {"class": "GenericError", "desc": "Parameter 'events' is missing"}}
            with open(self.inputs_path, "a") as f:
                f.write(json.dumps({"t": round(time.time(), 3), "events": evs}) + "\n")
            g = self.guest
            for e in evs:
                ty, d = e.get("type"), e.get("data") or {}
                if ty == "key":
                    k = d.get("key") or {}
                    if k.get("type") == "qcode":
                        g.key(k.get("data"), bool(d.get("down")))
                elif ty == "rel":
                    g.rel(d.get("axis"), int(d.get("value", 0)))
                elif ty == "abs" and self.debug:
                    g.abs(d.get("axis"), int(d.get("value", 0)))
                elif ty == "btn":
                    g.events += 1
            g.inputs += 1
            g.last_input = time.time()
            self.write_live()
            return {"return": {}}

        def qmp_screendump(self, args):
            fn = args.get("filename")
            if not fn:
                return {"error": {"class": "GenericError", "desc": "Parameter 'filename' is missing"}}
            if args.get("format", "ppm") != "ppm":
                return {"error": {"class": "GenericError", "desc": "simfake: only ppm"}}
            dev = args.get("device")
            if dev and (not self.full or dev != "vivian"):
                return {"error": {"class": "DeviceNotFound", "desc": "Device '%s' not found" % dev}}
            g = self.guest
            bg = VIEW_RGB[self.view] if self.full else FAST_RGB
            bw = max(2, self.w // 40)
            bh = max(2, self.h // 40)
            bar_x = int((0.5 - g.yaw / 360.0) % 1.0 * (self.w - bw))
            bar_y = int((0.5 - g.pitch / 180.0) * (self.h - bh))
            if self.debug:                # the bars cross where the mouse is
                bar_x, bar_y = (g.at[0] * self.w // 0x8000 - bw // 2, g.at[1] * self.h // 0x8000 - bh // 2)
                bar_x, bar_y = max(0, bar_x), max(0, bar_y)
            blk_x = (g.events * 37) % max(1, self.w - 16)
            data = ppm(self.w, self.h, bg, bar_x, bar_y, blk_x, 40 if g.mode == "app" else 0)
            try:
                Path(fn).write_bytes(data)
            except OSError as e:
                return {"error": {"class": "GenericError", "desc": "Could not open '%s': %s" % (fn, e.strerror)}}
            return {"return": {}}

        def close(self):
            for o in (self.qconn, self.qsrv):
                try:
                    if o is not None:
                        o.close()
                except OSError:
                    pass
            self.qconn = None
            try:
                os.unlink(self.doc["qmp_tools"])
            except OSError:
                pass
            super().close()

    return FakeControl


def run(args, L):
    """launch.py start --gui --fake --out DIR -> exit code (0, 1, 5, 6 as the real launcher)."""
    args.size = L.check_size(args.mode, args.size)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="psl-fake-"))
    ctl = make_control(L)(args, out, run_dir)

    def on_sig(*_):
        ctl.request_stop("signal")
    signal.signal(signal.SIGINT, on_sig)
    signal.signal(signal.SIGTERM, on_sig)
    L.log("替身（--fake）：不启动 QEMU；会话文件在 %s" % out)
    code = 1
    try:
        code = ctl.run()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
    finally:
        ctl.finish(code)
        shutil.rmtree(run_dir, ignore_errors=True)
    return code


if __name__ == "__main__":
    sys.exit("用 launch.py start --gui --fake --out 目录 运行")
