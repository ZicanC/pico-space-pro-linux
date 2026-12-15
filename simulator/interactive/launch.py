#!/usr/bin/env python3
"""Interactive simulator launcher (M5.5): boot the spatial desktop on the Mac and drive it.

    launch.py start [--mode fast] [--display cocoa|none] [--size 1280x720] [--smp N] [--mem MB]
    launch.py smoke [--seconds N]        headless self-test: boot, inject input over QMP, measure
    launch.py profile --link L            full mode, headless: segment timing of the display chain (M5.11),
                                          one report per run under simulator/out/interactive/profile/
    launch.py replay [DIR]                boot again, replay a saved session's input, compare the result
    launch.py prepare                     only build the guest programs

Every start / smoke / replay saves its session under simulator/out/interactive/recordings/<time>-<cmd>/:
the input events the guest bridge saw (record.txt), the window list at the end (windows.txt) and
the bridge's last status. replay injects record.txt through QMP with the original timing.

Runs on the host (macOS, Apple silicon). QEMU is the native one (Homebrew) with HVF; the guest
is the desktop test image (desktop/out/rootfs), the compositor's test kernel and the stage A
initramfs, all read from the build tree and never written (the disk is opened with snapshot=on).
The guest programs (copro-sim with live input, its shim and the input bridge psl-simdrive) are
compiled in the monado-pico build container and handed over through a 9p share, as the other
QEMU tests do. See simulator/interactive/README.md.

Python 3.9 standard library only.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
SCENARIO = {"fast": "interactive-fast", "full": "interactive-full"}
BUILD_IMAGE = "monado-pico-build"
# Full mode: which psl displaytest backend describes each link (model properties, kernel, guest
# settings). Read from devtools/local/emu/backends/ so the two never drift apart.
LINKS = {"bypass": "vivian-qemu-frames", "dpu": "vivian-qemu-frames-dpu", "mr": "vivian-qemu-frames-mr"}
NOTAP = "vivian-qemu-frames-notap"          # the same device without the frame tap: "model disconnected"
METRICS_GUEST = "/run/user/1000/psl-monado-metrics.pb"   # profile: Monado's metrics file in the guest
PREVIEW_VIEWS = {"a": "ap", "l": "left", "r": "right", "s": "sbs"}
# MR camera time for the interactive simulator: 30 minutes of virtual time (head samples at 72 Hz stay well under the
# model's 262144 records per stream); after that the camera counts as stalled, as before
LIVE_CAMERA_SPAN_NS = 1800 * 10 ** 9


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def die(msg):
    log("错误: " + msg)
    sys.exit(1)


def find_work():
    """The build tree: where the kernel, initramfs and rootfs were built."""
    cands = []
    if os.environ.get("PSL_WORK"):
        cands.append(Path(os.environ["PSL_WORK"]))
    cands.append(HERE.parents[1])                                   # run from the build copy
    cands.append(HERE.parents[2] / "pico-space-linux-build.nosync" / "work")  # run from the checkout
    for c in cands:
        if (c / "desktop" / "out" / "rootfs").is_dir():
            return c.resolve()
    die("找不到构建目录（需要 desktop/out/rootfs）。先跑 tools/workspace.py run desktop/run-all.sh，或设 PSL_WORK")


def artifacts(work):
    a = {"kernel": work / "compositor/out/kernel/Image",
         "initrd": work / "stageA/out/initramfs/psl-initramfs.cpio.lz4",
         "rootfs": work / "desktop/out/rootfs/psl-desktop-rootfs-aarch64.ext4"}
    for k, p in a.items():
        if not p.is_file():
            die("缺少 %s：%s" % (k, p))
    return a


def sha_files(paths):
    h = hashlib.sha256()
    for p in paths:
        h.update(p.name.encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def prepare(work, out):
    """Compile copro-sim (live input), the shim and psl-simdrive for the guest, if their sources changed."""
    src = [work / "monado-pico/sim/sim.c", work / "monado-pico/sim/shim.c", work / "monado-pico/sim/proto.h",
           work / "simulator/interactive/psl-simdrive.c"]
    for p in src:
        if not p.is_file():
            die("缺少源文件 %s（先运行 tools/workspace.py prepare）" % p)
    bindir = out / "bin"
    stamp = out / "bin.sha256"
    want = sha_files(src)
    if stamp.is_file() and stamp.read_text().strip() == want and all((bindir / n).is_file()
                                                                      for n in ("copro-sim", "shim.so", "psl-simdrive")):
        return bindir
    if os.environ.get("PSL_GUEST_BUILD", "builder") != "docker":
        # M5.8: the Builder VM (Arch Linux ARM, like the desktop image), no Docker
        log("编译客体程序（Builder VM：psl builder job simulator/interactive/build-guest.sh）")
        shutil.rmtree(bindir, ignore_errors=True)
        rel = bindir.relative_to(work)
        psl = [sys.executable, str(work / "devtools" / "bin" / "psl")]
        if not Path(psl[1]).is_file():
            psl = [sys.executable, "-m", "psl"]
        r = subprocess.run(psl + ["builder", "job", "--start", "--collect", str(rel), "simulator/interactive/build-guest.sh"],
                           cwd=str(work / "devtools"), env=dict(os.environ, PSL_WORK=str(work)))
        if r.returncode or not all((bindir / n).is_file() for n in ("copro-sim", "shim.so", "psl-simdrive")):
            die("Builder VM 里编译客体程序失败（没有初始化时先 psl builder init；要用 Docker 设 PSL_GUEST_BUILD=docker）")
        stamp.write_text(want + "\n")
        return bindir
    log("编译客体程序（%s 容器，PSL_GUEST_BUILD=docker）" % BUILD_IMAGE)
    if subprocess.run(["docker", "image", "inspect", BUILD_IMAGE], capture_output=True).returncode:
        die("没有 %s 镜像（monado/pico-swan 的构建镜像，见 monado/pico-swan/README.md）" % BUILD_IMAGE)
    shutil.rmtree(bindir, ignore_errors=True)
    bindir.mkdir(parents=True)
    script = ("set -e; "
              "gcc -O2 -Wall -Wextra -Werror -o /out/copro-sim /src/monado-pico/sim/sim.c -lm; "
              "clang -DTARGET_GLIBC -O2 -nostdinc -ffreestanding -fno-stack-protector -fPIC -shared "
              "-o /out/shim.so /src/monado-pico/sim/shim.c -ldl; "
              "gcc -O2 -Wall -Wextra -Werror -o /out/psl-simdrive /src/simulator/interactive/psl-simdrive.c -lm")
    r = subprocess.run(["docker", "run", "--rm", "--name", "psl-m55-prepare", "--platform", "linux/arm64",
                        "-v", "%s:/src:ro" % work, "-v", "%s:/out" % bindir, BUILD_IMAGE, "sh", "-c", script])
    if r.returncode:
        die("编译失败")
    stamp.write_text(want + "\n")
    return bindir


class Qmp:
    def __init__(self, path, timeout=30.0):
        end = time.time() + timeout
        while True:
            try:
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.s.connect(str(path))
                break
            except OSError:
                if time.time() > end:
                    raise
                time.sleep(0.1)
        self.s.settimeout(15)               # QEMU serves one QMP client at a time: never wait forever
        self.f = self.s.makefile("rwb")
        self._read()                       # greeting
        self.cmd("qmp_capabilities")

    def _read(self):
        while True:
            line = self.f.readline()
            if not line:
                raise EOFError("QMP closed")
            msg = json.loads(line)
            if "event" not in msg:
                return msg

    def cmd(self, name, **args):
        req = {"execute": name}
        if args:
            req["arguments"] = args
        self.f.write((json.dumps(req) + "\n").encode())
        self.f.flush()
        rep = self._read()
        if "error" in rep:
            raise RuntimeError("%s: %s" % (name, rep["error"]))
        return rep.get("return")

    def key(self, qcode, down):
        self.cmd("input-send-event", events=[{"type": "key", "data": {"down": down, "key": {"type": "qcode", "data": qcode}}}])

    def tap(self, qcode, hold=0.05):
        self.key(qcode, True)
        time.sleep(hold)
        self.key(qcode, False)

    def rel(self, dx=0, dy=0):
        ev = []
        if dx:
            ev.append({"type": "rel", "data": {"axis": "x", "value": dx}})
        if dy:
            ev.append({"type": "rel", "data": {"axis": "y", "value": dy}})
        self.cmd("input-send-event", events=ev)

    def button(self, name, down):
        self.cmd("input-send-event", events=[{"type": "btn", "data": {"down": down, "button": name}}])

    def hook(self, line, path="/machine/peripheral/vivian"):
        """A Vivian model hook: qom-set writes the command, qom-get reads the reply (QMP, not HMP)."""
        self.cmd("qom-set", path=path, property="hook", value=line)
        return self.cmd("qom-get", path=path, property="hook")

    def close(self):
        # The file from makefile() holds its own reference to the socket: closing only the socket leaves
        # the connection open, QEMU keeps serving this client, and the next one (stop()'s powerdown)
        # never gets a greeting. Close the file too.
        for o in (getattr(self, "f", None), self.s):
            try:
                if o is not None:
                    o.close()
            except OSError:
                pass


class Session:
    """One QEMU run: share directory, serial log, QMP socket."""

    def __init__(self, args, work):
        self.args = args
        self.work = work
        self.full = getattr(args, "mode", "fast") == "full"
        self.art = artifacts(work)
        self.out = work / "simulator" / "out" / "interactive"
        self.out.mkdir(parents=True, exist_ok=True)
        if self.full:
            self.setup_full()
        self.share = self.out / "share"
        self.tmp = Path(tempfile.mkdtemp(prefix="psl-sim-"))     # short path for the UNIX sockets
        self.qmp_path = self.tmp / "qmp.sock"
        self.serial = self.out / "serial.log"
        self.proc = None
        self.t_start = None
        self.marks = {}
        self.stopping = False
        self.recording = None

    def setup_full(self):
        """Full mode: the link's backend descriptor, the Stage B kernel with the Vivian driver stack,
        an initrd that carries the block driver module, and the macOS build of the Vivian QEMU."""
        a, w = self.args, self.work
        name = NOTAP if a.no_tap else LINKS[a.link]
        if a.no_tap and a.link != "bypass":
            die("--no-tap 只有 bypass 的描述（%s）" % NOTAP)
        self.be = json.loads((w / "devtools/local/emu/backends" / (name + ".json")).read_text())
        self.fc = self.be.get("selftest", {}).get("frames", {})
        if a.no_tap:                      # the no-tap descriptor has no guest settings of its own
            self.fc = dict(json.loads((w / "devtools/local/emu/backends" / (LINKS["bypass"] + ".json"))
                                      .read_text())["selftest"]["frames"], **{k: v for k, v in self.fc.items()})
        self.kernel = w / self.be["kernel"]
        self.moddir = w / self.be["kernel_modules"]
        self.rel = self.moddir.name
        self.export = self.kernel.parent
        for p in (self.kernel, self.moddir, self.export / "modules-b8.list", w / self.fc["display_tool"]):
            if not p.exists():
                die("缺少 %s（阶段 B 的导出目录：stageb-qemu/out/export/，见 stages/stageB/）" % p)
        self.qemu = w / "stageb-qemu/out/macos/qemu-system-aarch64"
        if getattr(a, "qemu", ""):
            # profile --qemu: another build of the model, for an A/B of one change (no rebuild check)
            self.qemu = Path(a.qemu).resolve()
            if not self.qemu.is_file():
                die("没有 %s" % self.qemu)
            return self._setup_full_rest()
        chk = subprocess.run([sys.executable, str(w / "stageb-qemu/qemu/build-qemu-macos.py"), "--check"],
                             capture_output=True, text=True)
        if chk.returncode != 0:
            log("macOS 版 Vivian QEMU 不是最新的，先构建（stages/stageB/qemu/build-qemu-macos.py）")
            if subprocess.run([sys.executable, str(w / "stageb-qemu/qemu/build-qemu-macos.py")]).returncode:
                die("构建 macOS 版 Vivian QEMU 失败")
        self._setup_full_rest()

    def _setup_full_rest(self):
        a, w = self.args, self.work
        self.state = self.out / "full"
        shutil.rmtree(self.state, ignore_errors=True)
        self.state.mkdir(parents=True)
        # initrd = the pseudo vendor_boot ramdisk psl emu builds (virtio_blk & co. are modules in the
        # Stage B kernel) followed by the stage A initramfs; the kernel unpacks both
        sys.path.insert(0, str(w / "devtools"))
        from psl import emu as E          # noqa: E402  (same helpers psl emu start uses)
        closure = E.module_closure(self.moddir, list(E.VENDOR_MODULES))
        ramdisk = E.newc_archive(E.vendor_ramdisk_entries(self.moddir, closure))
        self.initrd = self.state / "initrd.img"
        self.initrd.write_bytes(ramdisk + self.art["initrd"].read_bytes())
        mr = self.fc.get("mr")
        if mr and not a.no_tap:
            from psl import mr as MR      # noqa: E402
            # the rendered room's camera; no injected dropouts here (psl displaytest adds them). The model's camera
            # clock follows frame numbers, so the descriptor's 6 s span ran out after ~432 frames (about 2 minutes on
            # Lavapipe, about 7 s on Venus) and the display stayed off from then on. The interactive simulator folds
            # the recording back and forth to LIVE_CAMERA_SPAN_NS instead; the first pass is the same derivation.
            MR.derive_camera_dir(w / mr["camera_src"], self.state / mr["camera_dir"], int(mr["camera_t0_ns"]), [],
                                 max(int(mr["camera_span_ns"]), LIVE_CAMERA_SPAN_NS), fold=True)

    def stage_share(self, bindir):
        shutil.rmtree(self.share, ignore_errors=True)
        (self.share / "guest").mkdir(parents=True)
        (self.share / "results").mkdir()
        (self.share / "cmd").mkdir()                 # debug hook: guest/run.sh runs *.sh dropped here
        shutil.copy2(HERE / "guest" / "run.sh", self.share / "guest" / "run.sh")
        shutil.copytree(bindir, self.share / "bin")
        if self.full:
            f = self.share / "full"
            f.mkdir()
            shutil.copytree(self.moddir, f / "modules" / self.rel, symlinks=False)
            (f / "kernelrelease").write_text(self.rel + "\n")
            shutil.copy2(self.export / "modules-b8.list", f / "modules.list")
            shutil.copy2(self.work / self.fc["display_tool"], self.share / "bin" / "psl-vst-ap")
            env = dict(self.be.get("monado_env") or {})
            env.update(self.fc.get("runtime_env") or {})
            env.setdefault("PICO_SWAN_LOG", "info")
            env["PICO_SWAN_HANDS"] = "0"          # the bridge drives head and controllers only
            if self.args.cmd == "profile":
                # Monado's own per-frame metrics (u_metrics.c): app begin/delivered, the app frame each
                # compositor frame used, compositor GPU start/end. In the user's runtime directory (the
                # share's results/ is root's); profile copies it out at the end
                env["XRT_METRICS_FILE"] = METRICS_GUEST
                env["XRT_METRICS_EARLY_FLUSH"] = "1"
            for kv in getattr(self.args, "env", None) or []:
                k, _, v = kv.partition("=")
                env[k] = v                        # A/B switches, e.g. PICO_SWAN_DFS=0
            (f / "monado.env").write_text("".join("%s=%s\n" % kv for kv in sorted(env.items())))
            prof = ((self.fc.get("session_conf") or {}).get("set") or {}).get("PROFILE", "hmd-bypass")
            (f / "profile").write_text(prof + "\n")
            (f / "display-on").write_text(" ".join(self.fc["display_on"]) + "\n")

    def full_argv(self, display):
        """QEMU for full mode: the backend's vivian-ep line, changed for an interactive run."""
        a = self.args
        dev = None
        rest = []
        qa = self.be["qemu_args"]
        i = 0
        while i < len(qa):
            if qa[i] == "-device" and qa[i + 1].startswith("vivian-ep,"):
                dev = qa[i + 1]
                i += 2
            elif qa[i] == "-device" and qa[i + 1].startswith("virtio-gpu-pci"):
                rest += ["-device", qa[i + 1] + ",id=gpu0"]
                i += 2
            elif qa[i] in ("-qmp",) or (qa[i] == "-device" and qa[i + 1].startswith("virtio-keyboard")):
                i += 2                    # ours below
            else:
                rest.append(qa[i])
                i += 1
        props = []
        for kv in dev.split(",")[1:]:
            k = kv.split("=", 1)[0]
            if k in ("pose-producer", "frame-dir"):
                continue                  # live input replaces the fixed trajectory; no PPM dumps by default
            props.append(kv.replace("{state}", str(self.state)))
        # frame-hash=off: the per-frame sha256 is most of the model's cost at link resolution; the
        # frame numbers, not the hashes, are what an interactive run correlates (--frame-hash keeps them)
        props += ["sim-live=live", "frame-preview=on", "frame-preview-size=%s" % a.size,
                  "frame-hash=%s" % ("on" if a.frame_hash else "off")]
        if a.cmd == "profile":
            props.append("frame-timing=on")       # the model's per-stage host timing (vivian-timing.h)
        for kv in getattr(a, "prop", None) or []:
            k = kv.split("=", 1)[0]
            props = [p for p in props if p.split("=", 1)[0] != k] + [kv]
        if not a.no_tap:
            props.append("frame-console=gpu0")
        if a.frame_dump:
            (self.state / "frames").mkdir(exist_ok=True)
            props += ["frame-dir=%s" % (self.state / "frames"), "frame-max=%d" % a.frame_dump]
        pg, pm = free_udp_port(), free_udp_port()
        cmdline = ["console=ttyAMA0", "panic=-1", "psl.root=label:pslroot", "systemd.mask=psl-remoteproc.service",
                   "psl.comptest=%s" % SCENARIO["full"]] + list(self.be.get("cmdline_extra") or [])
        if a.cmd in ("smoke", "profile"):
            cmdline.append("psl.simsmoke")
        mem = self.fc.get("memory") or self.be.get("memory") or a.mem
        accel = ["-cpu", "host", "-accel", "hvf"] if a.accel == "hvf" else \
            ["-cpu", "max,pauth-impdef=on", "-accel", "tcg,thread=multi"]
        # The Vivian driver wants 32 MSI vectors in one block. Plain "virt" is a GICv2 with a GICv2m
        # (64 SPIs, shared with every virtio device), and with full mode's devices the block is not there:
        # the probe fails with -ENOSPC, under HVF and under TCG alike. A GICv3 with an ITS gives LPIs
        # instead; HVF needs QEMU's own GIC for that (kernel-irqchip=off), TCG always emulates it.
        machine = "virt,kernel-irqchip=off,gic-version=3,msi=its" if a.accel == "hvf" else "virt,gic-version=3,msi=its"
        argv = [str(self.qemu), "-name", "PICO Space Simulator (full %s%s)" % (a.link, " no-tap" if a.no_tap else ""),
                "-M", machine] + accel + ["-smp", str(a.smp), "-m", str(max(int(mem), a.mem)),
                "-kernel", str(self.kernel), "-initrd", str(self.initrd), "-append", " ".join(cmdline),
                # the model first, so its preview console is the one the window opens on
                "-device", "vivian-ep," + ",".join(props)] + rest + [
                "-drive", "file=%s,format=raw,if=none,snapshot=on,id=d0" % self.art["rootfs"],
                "-device", "virtio-blk-pci,drive=d0",
                "-device", "virtio-keyboard-pci", "-device", "virtio-mouse-pci",
                # the bridge's records: guest virtio-serial port -> loopback UDP -> the model's sim-live
                "-device", "virtio-serial-pci",
                "-chardev", "udp,id=livein,host=127.0.0.1,port=%d,localaddr=127.0.0.1,localport=%d" % (pm, pg),
                "-device", "virtserialport,chardev=livein,name=psl.live",
                "-chardev", "udp,id=live,host=127.0.0.1,port=%d,localaddr=127.0.0.1,localport=%d" % (pg, pm),
                "-netdev", "user,id=n0", "-device", "virtio-net-pci,netdev=n0,romfile=",
                "-fsdev", "local,id=share,path=%s,security_model=none" % self.share,
                "-device", "virtio-9p-pci,fsdev=share,mount_tag=pslshare",
                "-serial", "file:%s" % self.serial, "-monitor", "none", "-no-reboot",
                "-qmp", "unix:%s,server=on,wait=off" % self.qmp_path,
                # a second QMP socket for tools (screendumps, hooks) while the launcher holds the first
                "-qmp", "unix:%s,server=on,wait=off" % (self.tmp / "qmp-tools.sock")]
        argv += ["-display", "cocoa,zoom-to-fit=on,full-grab=on"] if display == "cocoa" else ["-display", "none"]
        return argv

    def qemu_argv(self, display):
        if self.full:
            return self.full_argv(display)
        w, h = self.args.size.split("x")
        append = "console=ttyAMA0 panic=-1 psl.root=label:pslroot psl.comptest=%s" % SCENARIO[self.args.mode]
        # The GKI kernel binds the USB debug gadget to dummy_hcd, but no host-side ACM driver ever opens the
        # other end of ttyGS0, so its output never drains. The dev image autologins root there; at shutdown that
        # shell, blocked in a TCSADRAIN, holds poweroff for 20 s (stop timeout) plus 15 s (u_serial close drain).
        append += " systemd.mask=serial-getty@ttyGS0.service"
        if self.args.cmd == "smoke":
            append += " psl.simsmoke"           # the guest also keeps a frame log for the latency check
        append += " psl.simsize=%s" % self.args.size   # preview resolution of the headset connector
        argv = ["qemu-system-aarch64", "-name", "PICO Space Simulator (%s)" % self.args.mode,
                "-M", "virt", "-cpu", "host", "-accel", "hvf", "-smp", str(self.args.smp), "-m", str(self.args.mem),
                "-kernel", str(self.art["kernel"]), "-initrd", str(self.art["initrd"]), "-append", append,
                "-drive", "file=%s,format=raw,if=none,snapshot=on,id=d0" % self.art["rootfs"],
                "-device", "virtio-blk-pci,drive=d0",
                "-device", "virtio-gpu-pci,xres=%s,yres=%s" % (w, h),
                "-device", "virtio-keyboard-pci", "-device", "virtio-mouse-pci",
                "-netdev", "user,id=n0", "-device", "virtio-net-pci,netdev=n0,romfile=",
                "-fsdev", "local,id=share,path=%s,security_model=none" % self.share,
                "-device", "virtio-9p-pci,fsdev=share,mount_tag=pslshare",
                "-serial", "file:%s" % self.serial, "-monitor", "none", "-no-reboot",
                "-qmp", "unix:%s,server=on,wait=off" % self.qmp_path,
                # a second QMP socket for tools (screendumps, hooks) while the launcher holds the first
                "-qmp", "unix:%s,server=on,wait=off" % (self.tmp / "qmp-tools.sock")]
        if display == "cocoa":
            # full-grab：抓住鼠标时连 Cmd+Tab 这类系统快捷键也交给客体（桌面的 Super 键就是 Cmd）
            argv += ["-display", "cocoa,zoom-to-fit=on,full-grab=on"]
        else:
            argv += ["-display", "none"]
        return argv

    def start(self, display):
        if not self.full and not shutil.which("qemu-system-aarch64"):
            die("没有原生 qemu-system-aarch64（brew install qemu）")
        self.serial.write_text("")
        self.t_start = time.time()
        argv = self.qemu_argv(display)
        (self.out / "qemu-argv.txt").write_text(" ".join(argv) + "\n")
        self.proc = subprocess.Popen(argv, stdout=open(self.out / "qemu.out", "w"), stderr=subprocess.STDOUT)
        if self.full:
            log("QEMU 已启动（完整模式，链路 %s%s，%s，%s CPU，显示 %s；内核 %s）"
                % (self.args.link, "，模型不接取帧" if self.args.no_tap else "", self.args.accel.upper(),
                   self.args.smp, display, self.rel))
        else:
            log("QEMU 已启动（HVF，%s CPU，%s MB，显示 %s，画面 %s）" % (self.args.smp, self.args.mem, display, self.args.size))

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def serial_lines(self):
        try:
            return self.serial.read_text(errors="replace").splitlines()
        except OSError:
            return []

    def watch(self, until=None, timeout=900.0):
        """Print PSL-COMPTEST milestones as they appear; return True when `until` shows up."""
        seen = len(self.marks)
        end = time.time() + timeout
        while self.alive() and time.time() < end:
            lines = [l for l in self.serial_lines() if "PSL-COMPTEST" in l]
            for l in lines[seen:]:
                msg = l.split("PSL-COMPTEST", 1)[1].strip()
                key = msg.split()[0] if msg else ""
                self.marks.setdefault(key + "#%d" % seen, time.time() - self.t_start)
                log("客体 +%5.1fs  %s" % (time.time() - self.t_start, msg))
                seen += 1
                if until and msg.startswith(until):
                    return True
            time.sleep(0.2)
        return False

    def status(self):
        """results/simdrive.status (the bridge, 10 Hz) merged with results/status.txt (the desktop, 1 Hz)."""
        st = {}
        for name in ("simdrive.status", "status.txt"):
            try:
                txt = (self.share / "results" / name).read_text()
            except OSError:
                continue
            for tok in txt.split():
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    st.setdefault(k, v)
        return st

    def save_recording(self):
        """Keep this session's input and end state (before the guest shuts its desktop down)."""
        r = self.share / "results"
        if not (r / "record.txt").is_file():
            return None
        d = self.out / "recordings" / ("%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), self.args.cmd))
        d.mkdir(parents=True, exist_ok=True)
        for n in ("record.txt", "windows.txt", "simdrive.status", "status.txt", "ready.txt", "typed.txt", "space.txt"):
            if (r / n).is_file():
                shutil.copy2(r / n, d / n)
        (d / "meta.json").write_text(json.dumps({"cmd": self.args.cmd, "mode": self.args.mode, "size": self.args.size,
                                                 "smp": self.args.smp, "mem": self.args.mem}, indent=1) + "\n")
        latest = self.out / "recordings" / "latest"
        try:
            if latest.is_symlink() or latest.exists():
                latest.unlink()
            latest.symlink_to(d.name)
        except OSError:
            pass
        self.recording = d
        return d

    def stop(self):
        if not self.alive():
            if self.proc is not None and not self.stopping:
                log("QEMU 已退出（窗口关闭或客体关机），退出码 %s" % self.proc.returncode)
                d = self.save_recording()
                if d:
                    log("这次的操作记录：%s（窗口关闭后才保存，结束状态可能不是最后一刻的）" % d)
            shutil.rmtree(self.tmp, ignore_errors=True)
            return
        self.stopping = True
        d = self.save_recording()
        if d:
            log("这次的操作记录：%s（launch.py replay %s 可以重放）" % (d, d))
        log("关闭客体（system_powerdown）")
        try:
            q = Qmp(self.qmp_path, timeout=5)
            q.cmd("system_powerdown")
            q.close()
            self.proc.wait(timeout=60)
        except Exception as e:   # noqa: BLE001  -- any failure: fall back to stopping QEMU
            log("客体没有按时关机（%s），结束 QEMU" % e)
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        shutil.rmtree(self.tmp, ignore_errors=True)
        log("已结束，QEMU 退出码 %s" % self.proc.returncode)


def free_udp_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def hook_kv(reply):
    """'ok a=1 b=2' -> {'a': '1', 'b': '2'} ({} for anything else)."""
    if not reply or not reply.startswith("ok"):
        return {}
    return dict(t.split("=", 1) for t in reply.split()[1:] if "=" in t)


class PanelWatch:
    """Full mode: is the model's panel producing frames? Reads frame/preview status once a call."""

    def __init__(self):
        self.prev = None
        self.notice = None

    def poll(self, q):
        fr = hook_kv(q.hook("frame status"))
        pv = hook_kv(q.hook("preview status"))
        lv = hook_kv(q.hook("live"))
        now = time.time()
        cur = (now, int(fr.get("in", 0) or 0), int(fr.get("out", 0) or 0))
        rate = None
        if self.prev and cur[0] > self.prev[0]:
            dt = cur[0] - self.prev[0]
            rate = ((cur[1] - self.prev[1]) / dt, (cur[2] - self.prev[2]) / dt)
        self.prev = cur
        why = None
        if fr.get("tap") in ("off", "failed", None) and not fr:
            why = "模型没有取帧（frame-tap 没接）"
        elif fr.get("tap") in ("off", "failed"):
            why = "模型没有接上 AP 的输出（frame tap=%s）" % fr.get("tap")
        elif rate is not None and rate[0] == 0:
            why = "AP 没有送来帧（模型收到的输入帧不再增加；屏没开、帧没有标记或合成器停了）"
        elif rate is not None and rate[1] == 0:
            why = "模型收到输入帧，但眼后端没有输出（eyes off 或出错）"
        self.notice = why
        return {"in": cur[1], "out": cur[2], "rate": rate, "frame": fr, "preview": pv, "live": lv, "no_output": why}


def cmd_prepare(args):
    work = find_work()
    out = work / "simulator" / "out" / "interactive"
    log("客体程序：%s" % prepare(work, out))


def cmd_start(args):
    work = find_work()
    s = Session(args, work)
    s.stage_share(prepare(work, s.out))
    s.start(args.display)
    stop = {"flag": False}

    def on_sig(*_):
        stop["flag"] = True
    signal.signal(signal.SIGINT, on_sig)
    signal.signal(signal.SIGTERM, on_sig)
    try:
        if not s.watch(until="ready", timeout=args.ready_timeout):
            if s.alive() and not stop["flag"]:
                log("没有等到客体就绪（%ss），看 %s" % (args.ready_timeout, s.serial))
        else:
            log("就绪：启动用时 %.1f 秒" % (time.time() - s.t_start))
            log("操作：在窗口里点一下抓住鼠标；F1 切换 视角/应用；视角模式下 鼠标转头、WASD 移动、E/Q 升降、"
                "Shift 加速、左键抓窗口、R 回到起点；Ctrl+Option+G 把鼠标还给 macOS；关窗口或 Ctrl+C 结束")
            if s.full:
                log("完整模式：窗口先显示设备模型的预览（双眼并排）；在这个终端输入 a / l / r / s 回车切换 "
                    "AP 输出 / 左眼 / 右眼 / 双眼并排。QEMU 窗口的 View 菜单里还有虚拟显卡本身的输出")
        last = None                       # (guest uptime, frames): both from the same line of status.txt
        fps = ""
        q = None
        watch = PanelWatch()
        said = None
        stdin_ok = True
        if s.full and s.alive():
            q = Qmp(s.qmp_path)
        while s.alive() and not stop["flag"]:
            if q is not None and stdin_ok:
                import select
                r, _, _ = select.select([sys.stdin], [], [], 2.0)
                if r:
                    line = sys.stdin.readline()
                    if not line:
                        stdin_ok = False          # no terminal (EOF): only watch
                    elif line.strip().lower() in PREVIEW_VIEWS:
                        print("\n[预览] %s" % q.hook("preview " + PREVIEW_VIEWS[line.strip().lower()]))
            else:
                time.sleep(2)
            st = s.status()
            pw = None
            if q is not None:
                try:
                    pw = watch.poll(q)
                except (OSError, RuntimeError, EOFError) as e:
                    print("\n[模型] 查询失败：%s" % e)
                if pw and pw["no_output"] != said:
                    said = pw["no_output"]
                    print("\n[面板] %s" % ("面板无输出：" + said if said else "面板有输出了"))
            if not st:
                continue
            fr, up = st.get("frames", ""), st.get("uptime", "")
            if fr.isdigit() and up.replace(".", "", 1).isdigit():
                cur = (float(up), int(fr))
                if last and cur[0] > last[0]:
                    fps = " 帧率 %.1f" % ((cur[1] - last[1]) / (cur[0] - last[0]))
                if not last or cur[0] > last[0]:
                    last = cur
            model = ""
            if pw and pw["rate"]:
                model = " 模型 入 %.1f 出 %.1f 帧/秒 帧号 %s" % (pw["rate"][0], pw["rate"][1] / 2,
                                                          pw["preview"].get("left", "?"))
            print("\r[状态] 模式 %s 头 %s 偏航 %s 俯仰 %s%s%s   " % (st.get("mode", "?"), st.get("head", "?"),
                                                             st.get("yaw", "?"), st.get("pitch", "?"), fps, model),
                  end="", flush=True)
        print()
    finally:
        if q is not None:
            q.close()
        s.stop()


def ppm_diff(a, b):
    """Fraction of pixels that differ between two P6 PPM files of the same size."""
    def load(p):
        data = Path(p).read_bytes()
        parts, off = [], 0
        while len(parts) < 4:
            while data[off:off + 1].isspace():
                off += 1
            if data[off:off + 1] == b"#":
                off = data.index(b"\n", off) + 1
                continue
            end = off
            while not data[end:end + 1].isspace():
                end += 1
            parts.append(data[off:end])
            off = end
        return int(parts[1]), int(parts[2]), data[off + 1:]
    wa, ha, pa = load(a)
    wb, hb, pb = load(b)
    if (wa, ha) != (wb, hb):
        return 1.0
    step = 3 * 7                       # sample every 7th pixel
    n = d = 0
    for i in range(0, len(pa) - 2, step):
        n += 1
        if abs(pa[i] - pb[i]) + abs(pa[i + 1] - pb[i + 1]) + abs(pa[i + 2] - pb[i + 2]) > 24:
            d += 1
    return d / max(n, 1)


def marks_times(path):
    """marks.txt (Monado's 'PSL frame mark: frame N' journal lines) -> {N: guest monotonic seconds}."""
    out = {}
    try:
        for line in Path(path).read_text(errors="replace").splitlines():
            if "PSL frame mark: frame " not in line or not line.startswith("["):
                continue
            t = float(line[1:line.index("]")])
            n = int(line.split("PSL frame mark: frame ", 1)[1].split()[0])
            out.setdefault(n, t)
    except OSError:
        pass
    return out


def transcript_frames(path, start_line=0):
    """Frame numbers of the model's accepted input frames ('S frame in ... frame=N'), after start_line."""
    nums = []
    try:
        with open(path, errors="replace") as f:
            for i, line in enumerate(f):
                if i < start_line or " S frame in " not in line:
                    continue
                for tok in line.split():
                    if tok.startswith("frame="):
                        nums.append(int(tok[6:]))
    except OSError:
        pass
    return nums


def cmd_smoke_full(args):
    """Full mode, headless: the Vivian chain from AP output to both eyes, live input through the model,
    frame-number correlation, preview switching; or, with --no-tap, the "no panel output" notice."""
    args.display = "none"
    work = find_work()
    s = Session(args, work)
    s.stage_share(prepare(work, s.out))
    res = s.out / ("smoke-full-%s%s" % (args.link, "-notap" if args.no_tap else ""))
    shutil.rmtree(res, ignore_errors=True)
    res.mkdir()
    report = {"link": args.link, "no_tap": args.no_tap, "accel": args.accel, "smp": args.smp,
              "link_size": s.fc.get("size"), "eye_size": s.fc.get("eye_size"),
              "refresh_hz_nominal": s.fc.get("refresh_hz_nominal")}
    ok = True

    def check(name, cond, detail=""):
        nonlocal ok
        ok = ok and bool(cond)
        log("%s  %s  %s" % ("PASS" if cond else "FAIL", name, detail))
        report.setdefault("checks", []).append({"name": name, "pass": bool(cond), "detail": detail})

    def serial_has(text):
        return any(text in l for l in s.serial_lines() if "PSL-COMPTEST" in l)

    s.start("none")
    q = None
    try:
        ready = s.watch(until="ready", timeout=args.ready_timeout)
        report["boot_to_ready_s"] = round(time.time() - s.t_start, 1)
        check("启动到空间桌面就绪", ready, "%.1f 秒（内核 %s，%s）" % (report["boot_to_ready_s"], s.rel, args.accel))
        if not ready:
            return
        check("Vivian 驱动栈起来了（/dev/lq、/dev/literpc_ctrl0）", serial_has("reached vivian"))
        don = next((l.split("display-on", 1)[1].strip() for l in s.serial_lines() if "PSL-COMPTEST display-on" in l), "")
        check("开屏请求被模型接受", "res=0" in don, don)
        q = Qmp(s.qmp_path)
        tr = s.state / "vivian.transcript"
        watch = PanelWatch()
        time.sleep(3)
        if args.no_tap:
            for _ in range(3):
                pw = watch.poll(q)
                time.sleep(1.5)
            pv = hook_kv(q.hook("preview status"))
            check("模型不接取帧时，启动器明确提示面板无输出", pw["no_output"] is not None, "提示：%s" % pw["no_output"])
            check("预览窗口进入“无输出”画面", pv.get("stale") == "1", "preview status: stale=%s in=%s" % (pv.get("stale"), pv.get("in")))
            p = res / "preview-notap.ppm"
            q.cmd("screendump", filename=str(p), device="vivian")
            time.sleep(0.5)
            report["preview_notap"] = str(p)
            return
        # Rates over a quiet stretch: AP frames Monado composed (frame marks), frames the model took, eye outputs.
        nlines0 = sum(1 for _ in open(tr, errors="replace"))
        m0 = marks_times(s.share / "results" / "marks.txt")
        pw0 = watch.poll(q)
        t0 = time.time()
        time.sleep(args.seconds)
        pw1 = watch.poll(q)
        t1 = time.time()
        m1 = marks_times(s.share / "results" / "marks.txt")
        got = transcript_frames(tr, nlines0)
        new_marks = sorted(n for n in m1 if n not in m0)
        span = (m1[new_marks[-1]] - m1[new_marks[0]]) if len(new_marks) > 1 else 0
        report["ap_fps"] = round((len(new_marks) - 1) / span, 2) if span > 0 else None
        report["model_in_fps"] = round((pw1["in"] - pw0["in"]) / (t1 - t0), 2)
        report["eye_pairs_fps"] = round((pw1["out"] - pw0["out"]) / 2 / (t1 - t0), 2)
        if got:
            lo, hi = got[0], got[-1]
            composed = [n for n in new_marks if lo <= n <= hi]
            missing = sorted(set(composed) - set(got))
            report["frames_composed"] = len(composed)
            report["frames_to_panel"] = len(set(got))
            report["frames_dropped"] = len(missing)
        check("AP 的帧进入模型、左右眼有输出", report["model_in_fps"] > 0 and report["eye_pairs_fps"] > 0,
              "Monado 合成 %s 帧/秒（帧号标记），模型收下 %s 帧/秒，左右眼 %s 对/秒；标称刷新 %s Hz"
              % (report["ap_fps"], report["model_in_fps"], report["eye_pairs_fps"], report["refresh_hz_nominal"]))
        check("帧号连续可查（丢帧数单列）", got and report.get("frames_composed"),
              "这 %.0f 秒里 Monado 合成了 %s 帧（帧号 %s–%s），模型收下 %s 帧，没送到面板的 %s 帧"
              % (args.seconds, report.get("frames_composed"), got[0] if got else "-", got[-1] if got else "-",
                 report.get("frames_to_panel"), report.get("frames_dropped")))

        def shot(name):
            p = res / (name + ".ppm")
            st0 = hook_kv(q.hook("preview status"))
            q.cmd("screendump", filename=str(p), device="vivian")
            st1 = hook_kv(q.hook("preview status"))
            for _ in range(50):
                if p.is_file() and p.stat().st_size > 0:
                    break
                time.sleep(0.05)
            same = st0.get("left") == st1.get("left") and st0.get("right") == st1.get("right")
            return p, (st1.get("left") if same else None)

        # Live input through the model, correlated by frame number.
        a, fa = shot("before-turn")
        st = s.status()
        live0 = int(hook_kv(q.hook("live")).get("msgs", 0))
        yaw0 = float(st.get("yaw", "0"))
        t_in = time.time()
        q.rel(dx=250)
        changed_no, changed_t, frac = None, None, 0.0
        end = time.time() + 20
        k = 0
        while time.time() < end:
            b, fb = shot("after-turn-%d" % k)
            frac = ppm_diff(a, b)
            if frac > 0.005 and fb is not None:
                changed_no, changed_t = int(fb), time.time() - t_in
                break
            b.unlink()
            k += 1
        st = s.status()
        live1 = int(hook_kv(q.hook("live")).get("msgs", 0))
        report["live_msgs_per_s"] = round((live1 - live0) / max(0.1, time.time() - t_in), 1)
        check("鼠标右移：输入桥转头，记录经 virtio-serial 送进 Vivian 模型",
              float(st.get("yaw", "0")) < yaw0 - 10 and live1 > live0,
              "偏航 %.1f → %s；模型收到 %s 条实时记录/秒" % (yaw0, st.get("yaw"), report["live_msgs_per_s"]))
        report["first_changed_panel_frame"] = changed_no
        report["input_to_panel_host_s"] = changed_t and round(changed_t, 3)
        lat = None
        if changed_no is not None and st.get("last_input_ns", "0").isdigit():
            # The preview sees a frame through the Vivian device, but its mark reaches marks.txt through
            # journald, journalctl -f, grep and 9p, which can lag: wait for the mark instead of reporting None.
            mt = marks_times(s.share / "results" / "marks.txt")
            mark_end = time.time() + 5
            while changed_no not in mt and time.time() < mark_end:
                time.sleep(0.2)
                mt = marks_times(s.share / "results" / "marks.txt")
            # the first composed frame at or after the input: frame numbers are Monado's, so look up the time
            t_ev = int(st["last_input_ns"]) / 1e9
            after = sorted(n for n, t in mt.items() if t >= t_ev)
            if changed_no in mt:
                lat = mt[changed_no] - t_ev
            report["first_frame_after_input"] = after[0] if after else None
        report["input_to_changed_frame_guest_s"] = lat and round(lat, 3)
        check("面板画面随头动而变，以帧号关联输入和面板",
              changed_no is not None,
              "%.1f%% 的预览像素变了；左右眼第一次变化的是第 %s 帧（输入后 Monado 合成的第一帧是第 %s 帧）；"
              "输入桥应用鼠标位移到第 %s 帧合成 %s 秒（客体时钟），宿主注入到看见这一帧 %s 秒"
              % (100 * frac, changed_no, report.get("first_frame_after_input"), changed_no, report["input_to_changed_frame_guest_s"],
                 report["input_to_panel_host_s"]))

        # Preview views: AP output, left eye, right eye, side by side.
        views = {}
        for v in ("left", "right", "ap", "sbs"):
            n0 = hook_kv(q.hook("preview status")).get("left")
            r = q.hook("preview " + v)
            # The preview redraws in the new view when the next frame arrives: at least 1.5 s as before, and
            # until a new eye frame came (about 10 s apart under TCG), at most 40 s
            time.sleep(1.5)
            end = time.time() + 38.5
            while time.time() < end and hook_kv(q.hook("preview status")).get("left") == n0:
                time.sleep(0.5)
            p, _ = shot("view-" + v)
            views[v] = (r, p)
        check("预览可以切换 AP 输出 / 左眼 / 右眼 / 双眼并排",
              all(r.startswith("ok view=") for r, _ in views.values()) and ppm_diff(views["left"][1], views["right"][1]) > 0.002
              and ppm_diff(views["ap"][1], views["sbs"][1]) > 0.002,
              "左眼和右眼的预览不同（%.1f%%），AP 输出和双眼并排不同（%.1f%%）"
              % (100 * ppm_diff(views["left"][1], views["right"][1]), 100 * ppm_diff(views["ap"][1], views["sbs"][1])))
        fr = hook_kv(q.hook("frame status"))
        report["model_frame_status"] = fr
    finally:
        try:
            report["last_status"] = s.status()
        except Exception:      # noqa: BLE001
            pass
        if q is not None:
            q.close()
        s.stop()
        report["pass"] = ok
        (res / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
        log("结果：%s，报告 %s" % ("PASS" if ok else "FAIL", res / "report.json"))
        if not ok:
            sys.exit(1)


def mono():
    """Host CLOCK_MONOTONIC in ns: the clock the model's frame-timing records use (QEMU_CLOCK_REALTIME)."""
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def host_facts(qemu):
    out = {"loadavg": [round(x, 2) for x in os.getloadavg()]}
    for k, cmd in (("model", ["sysctl", "-n", "hw.model"]), ("ncpu", ["sysctl", "-n", "hw.ncpu"]),
                   ("memsize", ["sysctl", "-n", "hw.memsize"]), ("macos", ["sw_vers", "-productVersion"])):
        try:
            out[k] = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            out[k] = None
    try:
        out["qemu_sha256"] = hashlib.sha256(Path(qemu).read_bytes()).hexdigest()
    except OSError:
        out["qemu_sha256"] = None
    repo = os.environ.get("PSL_ARCHIVE_REPO")
    if repo:
        try:
            rev = subprocess.run(["git", "-C", repo, "rev-parse", "--short=12", "HEAD"], capture_output=True,
                                 text=True, timeout=10).stdout.strip()
            dirty = subprocess.run(["git", "-C", repo, "status", "--porcelain", "--untracked-files=no"],
                                   capture_output=True, text=True, timeout=10).stdout.strip()
            out["commit"] = rev + ("+uncommitted" if dirty else "")
        except (OSError, subprocess.SubprocessError):
            pass
    return out


def host_sample():
    """One host-load sample for a profile run's evidence: the 1/5/15-minute load and the busiest
    processes (ps's %CPU), stamped with the CLOCK_MONOTONIC the measurement window uses."""
    try:
        ps = subprocess.run(["ps", "-Ao", "pcpu,comm", "-r"], capture_output=True, text=True,
                            timeout=5).stdout.splitlines()[1:9]
    except (OSError, subprocess.SubprocessError):
        ps = []
    top = []
    for line in ps:
        pc, _, comm = line.strip().partition(" ")
        try:
            top.append([float(pc), comm.strip().rsplit("/", 1)[-1]])
        except ValueError:
            pass
    return {"mono_ns": mono(), "load": [round(x, 2) for x in os.getloadavg()], "top": top}


def cmd_profile(args):
    """Full mode, headless: where a frame's time goes (M5.11). Boots like smoke --mode full with the
    model's frame-timing and Monado's metrics file on, waits for a steady stretch, then injects a few
    mouse motions; collects the records into one run directory and writes report.json / report.md
    (segtiming.py, which can also rebuild the report from the directory)."""
    import segtiming as P             # simulator/interactive/segtiming.py, next to this file
    args.display, args.mode, args.no_tap = "none", "full", False
    work = find_work()
    s = Session(args, work)
    if "frame-timing" not in subprocess.run([str(s.qemu), "-device", "vivian-ep,help"], capture_output=True,
                                            text=True).stdout:
        die("这个 Vivian QEMU 没有 frame-timing（M5.11）：先构建 stages/stageB/qemu/build-qemu-macos.py")
    s.stage_share(prepare(work, s.out))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    res = s.out / "profile" / ("%s-%s%s" % (stamp, args.link, "-" + args.tag if args.tag else ""))
    res.mkdir(parents=True)
    mem = int(s.fc.get("memory") or s.be.get("memory") or args.mem)
    cfg = {"link": args.link, "accel": args.accel, "smp": args.smp, "mem_mb": max(mem, args.mem),
           "link_size": s.fc.get("size"), "eye_size": s.fc.get("eye_size"),
           "refresh_hz_nominal": s.fc.get("refresh_hz_nominal"), "env": args.env or [], "props": args.prop or [],
           "seconds": args.seconds, "min_pairs": args.min_pairs, "inputs": args.inputs, "started": stamp,
           "tag": args.tag, "qemu": str(s.qemu),
           # the guest's Vulkan route if a wrapper set it (gpu/venus/profile-gpu.py: psl.gpumonado=venus|lvp);
           # segtiming.py picks the AP output's anchor by it (Venus GPU timestamps are not in the guest clock)
           "gpu_route": next((x.split("=", 1)[1] for x in s.be.get("cmdline_extra") or []
                              if x.startswith("psl.gpumonado=")), None)}
    cfg.update(host_facts(s.qemu))
    inp = {"config": cfg, "injections": []}
    log("分段计时：链路 %s，%s，%d vCPU，%d MB；结果目录 %s" % (args.link, args.accel, args.smp, cfg["mem_mb"], res))
    s.start("none")
    q = None
    ok = False
    try:
        if not s.watch(until="ready", timeout=args.ready_timeout):
            log("客体没有就绪")
            return
        cfg["boot_to_ready_s"] = round(time.time() - s.t_start, 1)
        q = Qmp(s.tmp / "qmp-tools.sock")      # the main socket stays free for stop()
        a = mono()
        r = q.hook("timing now")
        b = mono()
        t = int(r.split()[1]) if r.startswith("ok ") else -1
        inp["clock_check"] = {"before": a, "model": t, "after": b, "same_clock": a <= t <= b}
        if not a <= t <= b:
            log("警告：模型的计时时钟和本进程的 CLOCK_MONOTONIC 对不上（%s），输入延迟不可信" % inp["clock_check"])
        # warm-up: frames flowing, then the configured time
        end = time.time() + 120
        while time.time() < end and int(hook_kv(q.hook("frame status")).get("out", 0) or 0) == 0:
            time.sleep(1)
        log("预热 %d 秒" % args.warmup)
        time.sleep(args.warmup)
        # the steady window: at least --seconds and --min-pairs eye pairs, at most --max-seconds
        out0 = int(hook_kv(q.hook("frame status")).get("out", 0) or 0)
        load = [host_sample()]                 # what else ran on the host: every ~10 s of the window
        t0 = mono()
        while True:
            time.sleep(2)
            if mono() - load[-1]["mono_ns"] >= 10e9:
                load.append(host_sample())
            pairs = (int(hook_kv(q.hook("frame status")).get("out", 0) or 0) - out0) // 2
            el = (mono() - t0) / 1e9
            if (el >= args.seconds and pairs >= args.min_pairs) or el >= args.max_seconds:
                break
        t1 = mono()
        load.append(host_sample())
        inp["window"] = [t0, t1]
        inp["host_load"] = load
        log("稳态窗口 %.0f 秒，%d 对眼帧" % ((t1 - t0) / 1e9, pairs))
        # input to picture: alternate left / right so the head ends where it started
        for k in range(args.inputs):
            dx = args.input_dx if k % 2 == 0 else -args.input_dx
            in0 = int(hook_kv(q.hook("frame status")).get("in", 0) or 0)
            ta = mono()
            q.rel(dx=dx)
            tb = mono()
            inp["injections"].append({"t0": ta, "t1": tb, "dx": dx})
            end = time.time() + 30
            while time.time() < end:          # three new frames and 1.5 s before the next motion
                time.sleep(0.25)
                if int(hook_kv(q.hook("frame status")).get("in", 0) or 0) - in0 >= 3 and mono() - ta > 1.5e9:
                    break
        r = q.hook("timing save %s" % (res / "model-timing.csv"))
        log("模型计时：%s" % r)
        inp["frame_status"] = q.hook("frame status")
        inp["eyes_status"] = q.hook("eyes status")
        inp["timing_status"] = q.hook("timing status")
        # Monado's metrics file: copied out by the guest's debug hook (results/ is root's)
        cmd = s.share / "cmd" / "profile-metrics.sh"
        cmd.write_text("cp %s /run/psl-comptest/results/monado-metrics.pb && ls -l %s\n" % (METRICS_GUEST, METRICS_GUEST))
        done = s.share / "results" / "cmd-profile-metrics.out"
        end = time.time() + 30
        while time.time() < end and not done.is_file():
            time.sleep(0.5)
        for name in ("monado-metrics.pb", "marks.txt", "record.txt", "frames-tail.jsonl", "cmd-profile-metrics.out"):
            p = s.share / "results" / name
            if p.is_file():
                shutil.copy2(p, res / name)
        cfg["loadavg_end"] = [round(x, 2) for x in os.getloadavg()]
        ok = True
    finally:
        (res / "inputs.json").write_text(json.dumps(inp, ensure_ascii=False, indent=1))
        if q is not None:
            q.close()
        s.stop()
        shutil.copy2(s.serial, res / "serial.log") if s.serial.is_file() else None
    if not ok:
        sys.exit(1)
    run, _ = P.load_run(res)
    rep = P.analyse(run, tuple(inp["window"]))
    rep["config"] = cfg
    rep["host_load"] = P.host_load(inp.get("host_load", []), tuple(inp["window"]))
    (res / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    (res / "report.md").write_text(P.render_md(rep))
    rt = rep.get("rates", {})
    log("合成 %s 帧/秒，模型收下 %s 帧/秒，左右眼 %s 对/秒；输入到画面中位数 %s ms；报告 %s"
        % (rt.get("composed_fps"), rt.get("model_in_fps"), rt.get("eye_pairs_per_s"),
           rep.get("latency", {}).get("host", {}).get("median_ms"), res / "report.md"))


def cmd_smoke(args):
    """Headless: boot, then drive the head over QMP and check that the bridge and the picture follow."""
    if args.mode == "full":
        return cmd_smoke_full(args)
    args.display = "none"
    work = find_work()
    s = Session(args, work)
    s.stage_share(prepare(work, s.out))
    res = s.out / "smoke"
    shutil.rmtree(res, ignore_errors=True)
    res.mkdir()
    report = {"size": args.size, "smp": args.smp, "mem": args.mem}
    ok = True

    def check(name, cond, detail=""):
        nonlocal ok
        ok = ok and bool(cond)
        log("%s  %s  %s" % ("PASS" if cond else "FAIL", name, detail))
        report.setdefault("checks", []).append({"name": name, "pass": bool(cond), "detail": detail})

    s.start("none")
    try:
        ready = s.watch(until="ready", timeout=args.ready_timeout)
        report["boot_to_ready_s"] = round(time.time() - s.t_start, 1)
        check("启动到空间桌面就绪", ready, "%.1f 秒" % report["boot_to_ready_s"])
        if not ready:
            return
        q = Qmp(s.qmp_path)

        def shot(name):
            p = res / (name + ".ppm")
            q.cmd("screendump", filename=str(p))
            for _ in range(50):
                if p.is_file() and p.stat().st_size > 0:
                    break
                time.sleep(0.05)
            return p

        def wait_status(pred, timeout=10.0):
            end = time.time() + timeout
            while time.time() < end:
                st = s.status()
                if st and pred(st):
                    return st
                time.sleep(0.05)
            return None

        # Frame rate over a quiet stretch (psl-spaced frames, the desktop's own submissions).
        # Frames and guest uptime come from the same line of status.txt, so the rate is in guest time.
        st0 = wait_status(lambda st: st.get("frames", "").isdigit(), 60)
        time.sleep(args.seconds)
        st1 = s.status()
        if st0 and st1.get("frames", "").isdigit() and float(st1["uptime"]) > float(st0["uptime"]):
            report["desktop_fps"] = round((int(st1["frames"]) - int(st0["frames"])) /
                                          (float(st1["uptime"]) - float(st0["uptime"])), 2)
        mk = marks_times(s.share / "results" / "marks.txt")
        recent = sorted(mk)[-60:]
        if len(recent) > 1 and mk[recent[-1]] > mk[recent[0]]:
            report["compositor_fps"] = round((len(recent) - 1) / (mk[recent[-1]] - mk[recent[0]]), 2)
        check("桌面在出帧", report.get("desktop_fps", 0) > 0,
              "psl-spaced 提交 %s 帧/秒；Monado 实际合成 %s 帧/秒（帧号标记，%s 的链路帧，软件渲染）"
              % (report.get("desktop_fps"), report.get("compositor_fps"), "3552x3840"))
        check("输入桥找到了键盘和鼠标", st1.get("keyboards", "0") != "0" and st1.get("mice", "0") != "0",
              "keyboards=%s mice=%s" % (st1.get("keyboards"), st1.get("mice")))
        check("开始时是视角模式", st1.get("mode") == "view", "mode=%s" % st1.get("mode"))

        # Turn the head with the mouse: the bridge's yaw changes, then the picture changes.
        a = shot("before-turn")
        yaw0 = float(st1.get("yaw", "0"))
        t_in = time.time()
        q.rel(dx=250)
        st = wait_status(lambda st: abs(float(st.get("yaw", "0")) - yaw0) > 10)
        t_bridge = time.time() - t_in if st else None
        report["input_to_bridge_s"] = t_bridge and round(t_bridge, 3)
        check("鼠标右移，头向右转", st is not None and float(st["yaw"]) < yaw0,
              "偏航 %.1f → %s；输入到输入桥的状态文件 %s 秒（状态每 0.1 秒写一次，经 9p 共享）"
              % (yaw0, st and st.get("yaw"), report["input_to_bridge_s"]))
        # Bridge -> first desktop frame that used the new head pose, both on the guest's CLOCK_MONOTONIC:
        # the bridge reports when it applied the motion, psl-spaced logs when it queried the head pose.
        lat_frame = None
        if st and st.get("last_input_ns", "0").isdigit():
            t_ev = int(st["last_input_ns"])
            import math
            for _ in range(40):
                time.sleep(0.25)
                try:
                    recs = [json.loads(l) for l in (s.share / "results" / "frames-tail.jsonl").read_text().splitlines() if l.strip()]
                except (OSError, ValueError):
                    recs = []
                hits = []
                for r_ in recs:
                    h_ = r_.get("head", {})
                    if not h_.get("valid") or r_.get("mono_ns", 0) < t_ev:
                        continue
                    x, y, z, w = h_["ori"]
                    yaw = math.degrees(math.atan2(2 * (w * y + x * z), 1 - 2 * (x * x + y * y)))
                    if abs(yaw - float(st["yaw"])) < 1.0:
                        hits.append(r_["mono_ns"])
                if hits:
                    lat_frame = (min(hits) - t_ev) / 1e9
                    break
        report["bridge_to_frame_s"] = lat_frame and round(lat_frame, 4)
        check("输入桥到桌面帧拿到新位姿", lat_frame is not None and lat_frame < 0.25,
              "%s 秒（客体时钟：输入桥应用鼠标位移 → psl-spaced 查询头部位姿时已是新朝向的第一帧）"
              % report["bridge_to_frame_s"])

        # Screendumps back to back: the first one that differs bounds the latency from above, the one
        # before it from below (a screendump shows the frame scanned out when it was taken).
        changed, lo, hi, prev_t = 0.0, None, None, t_in
        end = time.time() + 15
        k = 0
        while time.time() < end:
            t_req = time.time()
            b = shot("after-turn-%d" % k)
            changed = ppm_diff(a, b)
            if changed > 0.005:               # the windows cover ~4% of the 1280x720 preview
                lo, hi = prev_t - t_in, time.time() - t_in
                break
            prev_t = t_req
            b.unlink()
            k += 1
        report["input_to_picture_s"] = hi and [round(lo, 3), round(hi, 3)]
        t_sd = time.time()
        shot("screendump-cost").unlink()
        report["screendump_s"] = round(time.time() - t_sd, 3)
        check("转头之后画面变了", hi is not None,
              "%.1f%% 的抽样像素变了；输入到画面在 %s 秒之间（两次截屏之间；一次截屏本身要 %s 秒，上界里含这一段）"
              % (100 * changed, report["input_to_picture_s"], report.get("screendump_s")))

        # Walk forward with W for one second; wait until the head stops moving, then compare with 1.2 m/s.
        def head(st):
            return [float(v) for v in st["head"].split(",")]
        p0 = head(s.status())
        t_down = time.time()
        q.key("w", True)
        time.sleep(1.0)
        q.key("w", False)
        held = time.time() - t_down
        last, same = None, 0
        for _ in range(60):
            cur = s.status().get("head")
            same = same + 1 if cur == last else 0
            last = cur
            if same >= 3:
                break
            time.sleep(0.1)
        p1 = head(s.status())
        dist = ((p1[0] - p0[0]) ** 2 + (p1[2] - p0[2]) ** 2) ** 0.5
        report["walk_m"] = round(dist, 3)
        check("按住 W 约一秒，头往前走 1.2 米/秒", abs(dist - 1.2 * held) < 0.3 * 1.2 * held,
              "走了 %.2f 米，按键按住 %.2f 秒（按键经 QMP 送达有抖动，允许 ±30%%）" % (dist, held))

        # Grab: from the start pose the view ray hits the browser; hold the left button, turn right, let go.
        def windows():
            out = {}
            try:
                for line in (s.share / "results" / "windows.txt").read_text().splitlines():
                    f = dict(t.split("=", 1) for t in line.split()[1:] if "=" in t)
                    if "id" in f:
                        out[f["id"]] = f
            except OSError:
                pass
            return out
        q.tap("r")
        wait_status(lambda st: st.get("head", "").startswith("0.0000,1.6200,0.6000") and st.get("yaw") == "0.000")
        time.sleep(2.5)                                   # windows.txt is rewritten once a second
        w0 = windows().get("browser", {}).get("pos")
        q.button("left", True)
        time.sleep(0.5)
        for _ in range(10):
            q.rel(dx=12)                                  # 10 x 12 counts = 14.4 degrees to the right
            time.sleep(0.05)
        time.sleep(0.5)
        q.button("left", False)
        time.sleep(2.5)
        w1 = windows().get("browser", {}).get("pos")
        moved_x = (w0 and w1) and float(w1.split(",")[0]) - float(w0.split(",")[0])
        report["grab_browser_dx_m"] = moved_x and round(moved_x, 3)
        check("看着浏览器按住左键再向右转头，浏览器跟着向右移", bool(moved_x) and moved_x > 0.1,
              "浏览器位置 %s → %s" % (w0, w1))

        # F1: app mode, the bridge lets go; F1 again: view mode.
        q.tap("f1")
        st = wait_status(lambda st: st.get("mode") == "app")
        check("F1 切到应用模式", st is not None)
        yaw1 = float(s.status().get("yaw", "0"))
        q.rel(dx=300)
        time.sleep(0.5)
        check("应用模式下鼠标不转头", abs(float(s.status().get("yaw", "0")) - yaw1) < 0.01)
        # Typing goes to the desktop: Super+Tab moves the keyboard focus between windows (sway binding of
        # the desktop); press it until the terminal has focus is not observable from here, so type into
        # whatever is focused first and look for the line, then cycle once and retry, up to three windows.
        typed = s.share / "results" / "typed.txt"
        line = "echo psl-typed-%d > /tmp/psl-typed.txt" % int(time.time())
        got = False
        for attempt in range(3):
            for ch in line:
                qc = {" ": "spc", "-": "minus", ">": None, "/": "slash", ".": "dot"}.get(ch, ch)
                if ch == ">":
                    q.key("shift", True); q.tap("dot"); q.key("shift", False)
                else:
                    q.tap(qc, hold=0.01)
            q.tap("ret")
            end = time.time() + 4
            while time.time() < end and not got:
                got = typed.is_file() and line.split()[1] in typed.read_text()
                time.sleep(0.2)
            if got:
                break
            q.key("meta_l", True); q.tap("tab"); q.key("meta_l", False)   # next window
            time.sleep(0.5)
        check("应用模式下在终端里打字", got, "打的是一行 shell 命令，结果文件里%s出现这一行" % ("" if got else "没有"))
        q.tap("f1")
        check("再按 F1 回到视角模式", wait_status(lambda st: st.get("mode") == "view") is not None)
        q.tap("r")
        # The grab above turned the head 14.4 degrees but left it at the start position, so the position alone is
        # already true before R lands; wait for the yaw too, or the recording's final state can predate R
        check("R 回到起点", wait_status(lambda st: st.get("head", "").startswith("0.0000,1.6200,0.6000")
                                       and st.get("yaw") == "0.000") is not None)
    finally:
        try:
            st = s.status()
            report["last_status"] = st
        except Exception:      # noqa: BLE001
            pass
        try:
            q.close()                      # one QMP client at a time: stop() opens its own
        except NameError:
            pass
        s.stop()
        report["pass"] = ok
        (res / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
        log("结果：%s，报告 %s" % ("PASS" if ok else "FAIL", res / "report.json"))
        if not ok:
            sys.exit(1)


# Linux key codes -> QEMU "number" key codes (XT set 1; 0x80 | code for the 0xe0-prefixed keys).
# Codes 1..88 are the same in both; the rest are the extended keys a session is likely to use.
LINUX_TO_QNUM = {96: 0x9c, 97: 0x9d, 98: 0xb5, 99: 0xb7, 100: 0xb8, 102: 0xc7, 103: 0xc8, 104: 0xc9, 105: 0xcb,
                 106: 0xcd, 107: 0xcf, 108: 0xd0, 109: 0xd1, 110: 0xd2, 111: 0xd3, 125: 0xdb, 126: 0xdc, 127: 0xdd}
LINUX_BTN = {0x110: "left", 0x111: "right", 0x112: "middle", 0x113: "side", 0x114: "extra"}


def load_record(path):
    """record.txt -> [(t_ns, kind, type, code, value)] (comments skipped)."""
    out = []
    for line in Path(path).read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        t, kind, ty, code, val = line.split()
        out.append((int(t), kind, int(ty), int(code), int(val)))
    return out


def qmp_events(ev):
    """One recorded event -> the QMP input events that reproduce it ([] = nothing to send)."""
    _, _, ty, code, val = ev
    if ty == 1:                                   # EV_KEY
        if val == 2:                              # autorepeat: the guest makes its own
            return []
        if code in LINUX_BTN:
            return [{"type": "btn", "data": {"down": val != 0, "button": LINUX_BTN[code]}}]
        qn = code if 1 <= code <= 88 else LINUX_TO_QNUM.get(code)
        if qn is None:
            return []
        return [{"type": "key", "data": {"down": val != 0, "key": {"type": "number", "data": qn}}}]
    if ty == 2:                                   # EV_REL
        if code in (0, 1):
            return [{"type": "rel", "data": {"axis": "x" if code == 0 else "y", "value": val}}]
        if code in (8, 6) and val:                # wheel: one press + release per notch
            b = {(8, True): "wheel-up", (8, False): "wheel-down", (6, True): "wheel-right", (6, False): "wheel-left"}[(code, val > 0)]
            out = []
            for _ in range(min(abs(val), 10)):
                out += [{"type": "btn", "data": {"down": True, "button": b}}, {"type": "btn", "data": {"down": False, "button": b}}]
            return out
    return []


def parse_windows(path):
    out = {}
    try:
        for line in Path(path).read_text().splitlines():
            f = dict(t.split("=", 1) for t in line.split()[1:] if "=" in t)
            if "id" in f:
                out[f["id"]] = f
    except OSError:
        pass
    return out


def cmd_replay(args):
    """Boot again, inject a saved session's input with its original timing, compare windows and events."""
    work = find_work()
    out = work / "simulator" / "out" / "interactive"
    src = Path(args.dir) if args.dir else out / "recordings" / "latest"
    src = src.resolve()
    if not (src / "record.txt").is_file():
        die("没有操作记录 %s/record.txt（先用 start 或 smoke 跑一次）" % src)
    meta = json.loads((src / "meta.json").read_text()) if (src / "meta.json").is_file() else {}
    args.size = meta.get("size", args.size)
    evs = load_record(src / "record.txt")
    try:
        ready_ns = float((src / "ready.txt").read_text().split()[0]) * 1e9
    except (OSError, ValueError, IndexError):
        ready_ns = None
    evs = [e for e in evs if ready_ns is None or e[0] >= ready_ns]     # only what happened after the desktop was up
    if not evs:
        die("记录里桌面就绪之后没有输入事件")
    lead = max(3.0, (evs[0][0] - ready_ns) / 1e9) if ready_ns else 3.0
    log("重放 %s：%d 个事件，时长 %.1f 秒，就绪后 %.1f 秒开始" % (src, len(evs), (evs[-1][0] - evs[0][0]) / 1e9, lead))

    s = Session(args, work)
    s.stage_share(prepare(work, s.out))
    s.start(args.display)
    report = {"source": str(src), "events": len(evs)}
    ok = True

    def check(name, cond, detail=""):
        nonlocal ok
        ok = ok and bool(cond)
        log("%s  %s  %s" % ("PASS" if cond else "FAIL", name, detail))
        report.setdefault("checks", []).append({"name": name, "pass": bool(cond), "detail": detail})

    q = None
    try:
        ready = s.watch(until="ready", timeout=args.ready_timeout)
        check("启动到空间桌面就绪", ready)
        if not ready:
            return
        q = Qmp(s.qmp_path)
        time.sleep(lead)
        t0, e0 = time.monotonic(), evs[0][0]
        late = []
        i = 0
        while i < len(evs):
            j = i                                 # events with the same time stamp go in one call
            while j + 1 < len(evs) and evs[j + 1][0] == evs[i][0]:
                j += 1
            due = t0 + (evs[i][0] - e0) / (1e9 * args.speed)
            wait = due - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            else:
                late.append(-wait)
            batch = [x for e in evs[i:j + 1] for x in qmp_events(e)]
            if batch:
                q.cmd("input-send-event", events=batch)
            i = j + 1
        report["late_max_ms"] = round(1000 * max(late), 1) if late else 0.0
        log("注入完毕；最晚的一次比原时间晚 %.1f 毫秒" % report["late_max_ms"])
        time.sleep(3.5)                           # windows.txt is rewritten once a second
        r = s.share / "results"
        # Same input events, in the same order, as the guest bridge saw them the first time.
        def sig(e):
            return (e[2], e[3], e[4]) if not (e[2] == 1 and e[4] == 2) else None
        a = [x for x in map(sig, evs) if x]
        b_all = load_record(r / "record.txt")
        rd = float((r / "ready.txt").read_text().split()[0]) * 1e9
        b = [x for x in map(sig, [e for e in b_all if e[0] >= rd]) if x]
        report["events_original"], report["events_replayed"] = len(a), len(b)
        first_diff = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), None)
        check("客体输入桥收到的事件和原来一样（不计自动重复）", a == b,
              "原来 %d 个，重放 %d 个%s" % (len(a), len(b), "" if first_diff is None else "，第 %d 个开始不同：%s / %s" % (first_diff, a[first_diff], b[first_diff])))
        # Windows where they were.
        w0, w1 = parse_windows(src / "windows.txt"), parse_windows(r / "windows.txt")
        worst = 0.0
        rows = []
        for wid in sorted(set(w0) | set(w1)):
            p0, p1 = w0.get(wid, {}).get("pos"), w1.get(wid, {}).get("pos")
            if not p0 or not p1:
                rows.append("%s: %s / %s" % (wid, p0, p1))
                worst = float("inf")
                continue
            d = sum((float(x) - float(y)) ** 2 for x, y in zip(p0.split(","), p1.split(","))) ** 0.5
            worst = max(worst, d)
            rows.append("%s %s / %s（差 %.3f 米）" % (wid, p0, p1, d))
        report["window_max_diff_m"] = worst if worst != float("inf") else None
        check("窗口回到原来的位置（各窗口差不超过 %.2f 米）" % args.tolerance, w0 and worst <= args.tolerance, "；".join(rows))
        st0 = dict(t.split("=", 1) for t in (src / "simdrive.status").read_text().split() if "=" in t)
        st1 = s.status()
        same_mode = st0.get("mode") == st1.get("mode")
        h0 = [float(v) for v in st0.get("head", "0,0,0").split(",")]
        h1 = [float(v) for v in st1.get("head", "0,0,0").split(",")]
        dh = sum((x - y) ** 2 for x, y in zip(h0, h1)) ** 0.5
        dyaw = abs(float(st0.get("yaw", 0)) - float(st1.get("yaw", 0)))
        check("结束时的模式、头部位置和朝向一致", same_mode and dh < 0.25 and dyaw < 0.5,
              "模式 %s / %s，头 %s / %s（差 %.3f 米），偏航差 %.2f 度（走路的距离取决于按键按住多久，允许 0.25 米）"
              % (st0.get("mode"), st1.get("mode"), st0.get("head"), st1.get("head"), dh, dyaw))
        if (src / "typed.txt").is_file():
            t1 = (r / "typed.txt").read_text() if (r / "typed.txt").is_file() else ""
            check("终端里打出的文字一样", t1 == (src / "typed.txt").read_text(), repr(t1.strip()))
    finally:
        if q:
            q.close()
        s.stop()
        report["pass"] = ok
        res = s.out / "replay"
        res.mkdir(exist_ok=True)
        (res / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
        log("结果：%s，报告 %s" % ("PASS" if ok else "FAIL", res / "report.json"))
        if not ok:
            sys.exit(1)


def main():
    ap = argparse.ArgumentParser(prog="launch.py", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("start", "smoke", "replay", "profile"):
        p = sub.add_parser(name)
        p.add_argument("--mode", choices=sorted(SCENARIO), default="full" if name == "profile" else "fast")
        p.add_argument("--link", choices=sorted(LINKS), default="bypass", help="完整模式的链路")
        p.add_argument("--no-tap", action="store_true", help="完整模式：模型不接 AP 的输出（核对“面板无输出”的提示）")
        p.add_argument("--accel", choices=("hvf", "tcg"), default="hvf")
        p.add_argument("--frame-dump", type=int, default=0, help="完整模式：模型把前 N 帧的输入和左右眼落盘（PPM）")
        p.add_argument("--frame-hash", action="store_true", help="完整模式：模型照常给每帧算 sha256（慢，约一半的帧时间）")
        p.add_argument("--size", default="1280x720")
        # profile: a fixed, smaller default (4 vCPU / 4 GB, what a run may take next to other work); the
        # numbers are only comparable between runs with the same values, which the report records
        p.add_argument("--smp", type=int, default=4 if name == "profile" else 6)
        p.add_argument("--mem", type=int, default=4096 if name == "profile" else 6144)
        p.add_argument("--ready-timeout", type=float, default=600)
        if name == "start":
            p.add_argument("--display", choices=("cocoa", "none"), default="cocoa")
        elif name == "smoke":
            p.add_argument("--seconds", type=float, default=20, help="测帧率的时长")
        elif name == "profile":
            p.add_argument("--seconds", type=float, default=60, help="稳态窗口至少这么长（秒）")
            p.add_argument("--min-pairs", type=int, default=120, help="稳态窗口至少收集这么多对眼帧")
            p.add_argument("--max-seconds", type=float, default=600, help="稳态窗口最长（秒）")
            p.add_argument("--warmup", type=float, default=20, help="出帧以后先等这么久（秒）")
            p.add_argument("--inputs", type=int, default=10, help="量输入延迟的注入次数")
            p.add_argument("--input-dx", type=int, default=150, help="每次注入的鼠标位移（计数，0.12°/计数）")
            p.add_argument("--env", action="append", metavar="K=V", help="Monado 的环境变量（对照用，可重复）")
            p.add_argument("--prop", action="append", metavar="K=V", help="Vivian 模型的属性（对照用，可重复）")
            p.add_argument("--tag", default="", help="结果目录名后缀")
            p.add_argument("--qemu", default="", help="另一份 Vivian QEMU（对照一项改动；默认 stageb-qemu/out/macos）")
        else:
            p.add_argument("dir", nargs="?", help="操作记录目录（默认 recordings/latest）")
            p.add_argument("--display", choices=("cocoa", "none"), default="none")
            p.add_argument("--speed", type=float, default=1.0, help="重放速度（1 = 原速）")
            p.add_argument("--tolerance", type=float, default=0.05, help="窗口位置允许的差（米）")
    sub.add_parser("prepare")
    args = ap.parse_args()
    {"start": cmd_start, "smoke": cmd_smoke, "replay": cmd_replay, "prepare": cmd_prepare,
     "profile": cmd_profile}[args.cmd](args)


if __name__ == "__main__":
    main()
