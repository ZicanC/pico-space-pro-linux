#!/usr/bin/env python3
"""Interactive simulator launcher (M5.5): boot the spatial desktop on the Mac and drive it.

    launch.py start [--mode fast] [--display cocoa|none] [--size 1280x720] [--smp N] [--mem MB]
                    [--shell|--classic] [--setup]
    launch.py start --mode debug         only Arch and the desktop, for working on the desktop: one flat picture, the
                                          mouse is the user; builds again when a source changes (debugmode.py)
    launch.py smoke [--seconds N]        headless self-test: boot, inject input over QMP, measure
    launch.py profile --link L            full mode, headless: segment timing of the display chain (M5.11),
                                          one report per run under simulator/out/interactive/profile/
    launch.py replay [DIR]                boot again, replay a saved session's input, compare the result
    launch.py prepare                     only build the guest programs
    launch.py start --gui [...]           the same start for a front end (the macOS app, M5.12): session.json,
                                          live.json and a control socket; see docs/simulator/gui-control.md
    launch.py start --gui --fake --out D  a stand-in without QEMU for front-end tests (simfake.py)

One run at a time: every subcommand takes simulator/out/interactive/.session.lock and exits with 4 while
another run holds it.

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
from collections import deque
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback

HERE = Path(__file__).resolve().parent
SCENARIO = {"fast": "interactive-fast", "full": "interactive-full", "debug": "interactive-debug"}
# --size, --smp and --mem when they are not given
DEFAULTS = {"fast": ("1280x720", 6, 6144), "full": ("1280x720", 6, 6144), "debug": ("1920x1200", 4, 3072)}
BUILD_IMAGE = "monado-pico-build"
# Full mode: which psl displaytest backend describes each link (model properties, kernel, guest
# settings). Read from devtools/local/emu/backends/ so the two never drift apart.
LINKS = {"bypass": "vivian-qemu-frames", "dpu": "vivian-qemu-frames-dpu", "mr": "vivian-qemu-frames-mr"}
NOTAP = "vivian-qemu-frames-notap"          # the same device without the frame tap: "model disconnected"
METRICS_GUEST = "/run/user/1000/psl-monado-metrics.pb"   # profile: Monado's metrics file in the guest
PREVIEW_VIEWS = {"a": "ap", "l": "left", "r": "right", "s": "sbs"}
# The rules of the desktop when start has neither --shell nor --classic: "shell" (look and pinch, desktop/docs/05-shell.md)
# or "classic" (three applications at boot, moved with a ray). smoke and profile need the classic windows and always get them.
DESKTOP = "shell"
# MR camera time for the interactive simulator: 30 minutes of virtual time (head samples at 72 Hz stay well under the
# model's 262144 records per stream); after that the camera counts as stalled, as before
LIVE_CAMERA_SPAN_NS = 1800 * 10 ** 9


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


# Called by die() before it exits (the --gui session records the error in session.json).
_ON_DIE = []


def die(msg):
    log("错误: " + msg)
    for f in list(_ON_DIE):
        try:
            f(msg)
        except Exception:        # noqa: BLE001  -- recording the error must never hide it
            pass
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


def prepare(work, out, ctl=None):
    """Compile copro-sim (live input), the shim and psl-simdrive for the guest, if their sources changed.
    With a Control (start), the build job is stoppable: a stop request ends it and raises StopRun."""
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
        rc = run_child(psl + ["builder", "job", "--start", "--collect", str(rel), "simulator/interactive/build-guest.sh"],
                       ctl, cwd=str(work / "devtools"), env=dict(os.environ, PSL_WORK=str(work)))
        if rc is None:
            raise StopRun("guest build")
        if rc or not all((bindir / n).is_file() for n in ("copro-sim", "shim.so", "psl-simdrive")):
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
    rc = run_child(["docker", "run", "--rm", "--name", "psl-m55-prepare", "--platform", "linux/arm64",
                    "-v", "%s:/src:ro" % work, "-v", "%s:/out" % bindir, BUILD_IMAGE, "sh", "-c", script], ctl)
    if rc is None:
        raise StopRun("guest build")
    if rc:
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

    ctl = None          # set per instance; a stand-in Session (tests) gets a plain Control lazily (_control)
    _stoppable = False
    debug = False       # --mode debug
    desktop = None      # and then a debugmode.Desktop

    def __init__(self, args, work, ctl=None, tmp=None):
        """ctl: the run's Control (start passes one: stop requests end the QEMU rebuild and the boot wait;
        with --gui also session.json and ctl.sock). tmp: the run directory for the UNIX sockets, when the
        caller made it already (--gui: ctl.sock lives there before the QEMU check)."""
        self.args = args
        self.work = work
        self.ctl = ctl or Control()
        self._stoppable = ctl is not None
        self.full = getattr(args, "mode", "fast") == "full"
        self.debug = getattr(args, "mode", "fast") == "debug"
        args.size = check_size(getattr(args, "mode", "fast"), args.size)
        self.art = artifacts(work)
        self.out = work / "simulator" / "out" / "interactive"
        self.out.mkdir(parents=True, exist_ok=True)
        self.share = self.out / "share"
        # short path for the UNIX sockets; made before setup_full so --gui's ctl.sock is up during the QEMU rebuild
        self.tmp = Path(tmp) if tmp else Path(tempfile.mkdtemp(prefix="psl-sim-"))
        self.qmp_path = self.tmp / "qmp.sock"
        self.serial = self.out / "serial.log"
        self.proc = None
        self.t_start = None
        self.marks = {}
        self.stopping = False
        self.recording = None
        if self.full:
            try:
                self.setup_full()
            except BaseException:
                if not tmp:
                    shutil.rmtree(self.tmp, ignore_errors=True)
                raise

    def _control(self):
        if self.ctl is None:
            self.ctl = Control()
        return self.ctl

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
            ctl = self._control()
            ctl.phase("building-qemu")
            rc = run_child([sys.executable, str(w / "stageb-qemu/qemu/build-qemu-macos.py")],
                           ctl if self._stoppable else None)
            if rc is None:
                raise StopRun("QEMU build")
            if rc:
                die("构建 macOS 版 Vivian QEMU 失败")
            ctl.phase("preparing")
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

    def stage_share(self, bindir=None):
        shutil.rmtree(self.share, ignore_errors=True)
        (self.share / "guest").mkdir(parents=True)
        (self.share / "results").mkdir()
        (self.share / "cmd").mkdir()                 # debug hook: guest/run.sh runs *.sh dropped here
        for n in ("run.sh", "debug.sh"):
            shutil.copy2(HERE / "guest" / n, self.share / "guest" / n)
        if bindir:                                   # debug mode needs none of these programs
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
            env["PICO_SWAN_HANDS"] = "0"          # the model's sim-live carries head and controllers only
            # trigger, squeeze and buttons come through a queue that only simulators have (SimCtrlInput), and the driver
            # opens it only for its source "sim": the same code as "device" once clock and time sync are set like this
            env.update(PICO_SWAN_SOURCE="sim", PICO_SWAN_HOST_CLOCK="qtimer", PICO_SWAN_TIMESYNC="on")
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

    def wants_shell(self):
        return getattr(self.args, "desktop", "classic") == "shell"

    def wants_setup(self):
        """The first use (05-shell.md 6.10). The disk is a snapshot, so every start is the first one: guest/run.sh and
        guest/debug.sh turn it off unless this is asked for."""
        return getattr(self.args, "setup", False)

    def has_shell(self):
        """What the guest started: it falls back to the classic desktop when its image has no psl-shell."""
        f = self.share / "results" / "desktop.txt"
        return f.is_file() and f.read_text().strip() == "shell"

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
        if self.wants_shell():
            cmdline.append("psl.simshell")
        if self.wants_setup():
            cmdline.append("psl.simsetup")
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
        if self.wants_shell():
            append += " psl.simshell"
        if self.wants_setup():
            append += " psl.simsetup"
        append += " psl.simsize=%s" % self.args.size   # preview resolution of the headset connector
        argv = ["qemu-system-aarch64", "-name", "PICO Space Simulator (%s)" % self.args.mode,
                "-M", "virt", "-cpu", "host", "-accel", "hvf", "-smp", str(self.args.smp), "-m", str(self.args.mem),
                "-kernel", str(self.art["kernel"]), "-initrd", str(self.art["initrd"]), "-append", append,
                "-drive", "file=%s,format=raw,if=none,snapshot=on,id=d0" % self.art["rootfs"],
                "-device", "virtio-blk-pci,drive=d0",
                "-device", "virtio-gpu-pci,xres=%s,yres=%s" % (w, h),
                # debug: a mouse that says where it is, so nothing has to be captured
                "-device", "virtio-keyboard-pci", "-device", "virtio-tablet-pci" if self.debug else "virtio-mouse-pci",
                "-netdev", "user,id=n0", "-device", "virtio-net-pci,netdev=n0,romfile=",
                "-fsdev", "local,id=share,path=%s,security_model=none" % self.share,
                "-device", "virtio-9p-pci,fsdev=share,mount_tag=pslshare",
                "-serial", "file:%s" % self.serial, "-monitor", "none", "-no-reboot",
                "-qmp", "unix:%s,server=on,wait=off" % self.qmp_path,
                # a second QMP socket for tools (screendumps, hooks) while the launcher holds the first
                "-qmp", "unix:%s,server=on,wait=off" % (self.tmp / "qmp-tools.sock")]
        if display == "cocoa" and self.debug:
            argv += ["-display", "cocoa"]           # the window has the size of the picture, a pixel is a pixel
        elif display == "cocoa":
            # full-grab：抓住鼠标时连 Cmd+Tab 这类系统快捷键也交给客体（桌面的 Super 键就是 Cmd）。
            # 不开 zoom-to-fit：开了的话窗口一直是刚打开时的 640×480，QEMU 还会让客体换成这个大小
            argv += ["-display", "cocoa,full-grab=on"]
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
        ctl = self._control()
        # --gui: QEMU in its own session, so a signal to the front end's process group cannot kill it before
        # the guest powers down (stop() does that)
        kw = {"start_new_session": True} if ctl.gui else {}
        self.proc = subprocess.Popen(argv, stdout=open(self.out / "qemu.out", "w"), stderr=subprocess.STDOUT, **kw)
        ctl.phase("booting", qemu_pid=self.proc.pid)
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

    def watch(self, until=None, timeout=900.0, should_stop=None):
        """Print PSL-COMPTEST milestones as they appear; return True when `until` shows up.
        should_stop: returns True to give up early (start: a stop request); checked every 0.2 s."""
        seen = len(self.marks)
        end = time.time() + timeout
        ctl = self._control()
        while self.alive() and time.time() < end:
            if should_stop is not None and should_stop():
                return False
            lines = [l for l in self.serial_lines() if "PSL-COMPTEST" in l]
            for l in lines[seen:]:
                msg = l.split("PSL-COMPTEST", 1)[1].strip()
                key = msg.split()[0] if msg else ""
                self.marks.setdefault(key + "#%d" % seen, time.time() - self.t_start)
                log("客体 +%5.1fs  %s" % (time.time() - self.t_start, msg))
                ctl.milestone(round(time.time() - self.t_start, 1), msg)
                seen += 1
                if until and msg.startswith(until):
                    return True
            ctl.pump(0.2)
        return False

    def status(self):
        """results/simdrive.status (the bridge, 10 Hz) merged with results/status.txt (the desktop, 1 Hz)."""
        return read_status(self.share)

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
                                                 "smp": self.args.smp, "mem": self.args.mem,
                                                 "desktop": "shell" if self.has_shell() else "classic",
                                                 "setup": self.wants_setup()}, indent=1) + "\n")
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
            self.power_off()
            if self._control().gui:
                self._wait_gui(60)         # keeps answering ctl.sock while the guest shuts down
            else:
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

    def power_off(self):
        """Press the power button. The shell only opens its power panel then, so guest/run.sh is asked as well."""
        if self.has_shell():
            f = self.share / "cmd" / "poweroff.tmp"
            f.write_text("systemctl poweroff\n")
            f.rename(f.with_suffix(".sh"))
        q = Qmp(self.qmp_path, timeout=5)
        q.cmd("system_powerdown")
        q.close()

    def _wait_gui(self, timeout, again=5.0):
        """--gui: wait for QEMU to exit after system_powerdown, serving ctl.sock. The power button is an edge: one
        pressed before the guest's handler is up (a stop while booting) is lost, and the wait would run the whole
        timeout. So it is pressed again every `again` seconds; a guest already shutting down ignores the repeats."""
        end = time.time() + timeout
        again_at = time.time() + again
        while self.proc.poll() is None:
            if time.time() >= end:
                raise subprocess.TimeoutExpired(self.proc.args, timeout)
            if time.time() >= again_at:
                again_at = time.time() + again
                try:
                    self.power_off()
                except Exception:   # noqa: BLE001  -- QEMU may be exiting; the timeout still applies
                    pass
            self.ctl.pump(0.2)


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

    def poll(self, q, vst=False):
        """One round of hooks. vst=True (--gui) also asks the display service's state (vst status)."""
        fr = hook_kv(q.hook("frame status"))
        pv = hook_kv(q.hook("preview status"))
        lv = hook_kv(q.hook("live"))
        vs = hook_kv(q.hook("vst status")) if vst else {}
        now = time.time()
        cur = (now, int(fr.get("in", 0) or 0), int(fr.get("out", 0) or 0))
        rate = panel_rate(self.prev, cur)
        self.prev = cur
        why = panel_reason(fr, rate)
        self.notice = why
        out = {"in": cur[1], "out": cur[2], "rate": rate, "frame": fr, "preview": pv, "live": lv, "no_output": why}
        if vst:
            out["vst"] = vs
        return out


def panel_rate(prev, cur):
    """(in, out) frames per second between two (time, in, out) samples of the model's frame status."""
    if prev and cur[0] > prev[0]:
        dt = cur[0] - prev[0]
        return ((cur[1] - prev[1]) / dt, (cur[2] - prev[2]) / dt)
    return None


def panel_reason(fr, rate):
    """Why the panel shows nothing (Chinese, for the terminal and the app), or None when frames flow."""
    if fr.get("tap") in ("off", "failed", None) and not fr:
        return "模型没有取帧（frame-tap 没接）"
    if fr.get("tap") in ("off", "failed"):
        return "模型没有接上 AP 的输出（frame tap=%s）" % fr.get("tap")
    if rate is not None and rate[0] == 0:
        return "AP 没有送来帧（模型收到的输入帧不再增加；屏没开、帧没有标记或合成器停了）"
    if rate is not None and rate[1] == 0:
        return "模型收到输入帧，但眼后端没有输出（eyes off 或出错）"
    return None


# ---------------------------------------------------------------- shared metrics (start, smoke, --gui)

def parse_kv(text, into=None):
    """'a=1 b=2 …' tokens -> dict; the first value of a key wins (as Session.status always did)."""
    st = {} if into is None else into
    for tok in text.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            st.setdefault(k, v)
    return st


def read_status(share):
    """results/simdrive.status (the bridge, 10 Hz) merged with results/status.txt (the desktop, 1 Hz)."""
    st = {}
    for name in ("simdrive.status", "status.txt"):
        try:
            txt = (Path(share) / "results" / name).read_text()
        except OSError:
            continue
        parse_kv(txt, st)
    return st


def submit_rate(last, st):
    """psl-spaced's submitted frames per second from two status.txt samples (frames and guest uptime come
    from the same line, so the rate is in guest time). Returns (new last sample, rate or None)."""
    fr, up = st.get("frames", ""), st.get("uptime", "")
    rate = None
    if fr.isdigit() and up.replace(".", "", 1).isdigit():
        cur = (float(up), int(fr))
        if last and cur[0] > last[0]:
            rate = (cur[1] - last[1]) / (cur[0] - last[0])
        if not last or cur[0] > last[0]:
            last = cur
    return last, rate


def parse_marks(text, into=None):
    """marks.txt text (Monado's 'PSL frame mark: frame N' journal lines) -> {N: guest monotonic seconds}."""
    out = {} if into is None else into
    for line in text.splitlines():
        if "PSL frame mark: frame " not in line or not line.startswith("["):
            continue
        t = float(line[1:line.index("]")])
        n = int(line.split("PSL frame mark: frame ", 1)[1].split()[0])
        out.setdefault(n, t)
    return out


MARK_WINDOW_S = 10.0   # live composed rate: Monado's frame marks over this much guest time
MARK_LAG_S = 1.0       # a mark reaches marks.txt through journald, grep and 9p: skip the newest second


def composed_fps(marks, now_s=None, window=MARK_WINDOW_S, lag=MARK_LAG_S):
    """Frames Monado composed per second, from frame marks {N: guest seconds}.
    now_s None (smoke): over the last 60 marks, None if fewer than two.
    now_s (the guest's CLOCK_MONOTONIC, e.g. simdrive now_ns): marks in (now-lag-window, now-lag] / window once
    the window is covered by the record; before that over the marks there are; 0.0 when marks stopped coming."""
    if now_s is None:
        recent = sorted(marks)[-60:]
        if len(recent) > 1 and marks[recent[-1]] > marks[recent[0]]:
            return (len(recent) - 1) / (marks[recent[-1]] - marks[recent[0]])
        return None
    hi = now_s - lag
    lo = hi - window
    ts = sorted(marks.values())
    if not ts:
        return None
    inside = [t for t in ts if lo < t <= hi]
    if ts[0] <= lo:                       # the record covers the whole window
        return len(inside) / window
    if len(inside) > 1 and inside[-1] > inside[0]:
        return (len(inside) - 1) / (inside[-1] - inside[0])
    return None


def input_to_compose(marks, t_ev, frame=None):
    """The guest-clock segment input -> composed frame. t_ev: when the bridge applied the input (simdrive
    last_input_ns, seconds). Returns (first frame composed at or after the input, seconds to `frame` if given
    (smoke --mode full: the first changed panel frame) else to that first frame; None if not in the marks)."""
    after = sorted(n for n, t in marks.items() if t >= t_ev)
    first = after[0] if after else None
    if frame is not None:
        return first, (marks[frame] - t_ev if frame in marks else None)
    return first, (marks[first] - t_ev if first is not None else None)


class MarksTail:
    """marks.txt read incrementally (it grows by one line per composed frame). Keeps the newest marks."""

    def __init__(self, path, keep=4000):
        self.path = Path(path)
        self.keep = keep
        self.off = 0
        self.part = b""
        self.marks = {}

    def read(self):
        try:
            size = self.path.stat().st_size
        except OSError:
            return self.marks
        if size < self.off:                 # a new run truncated it
            self.off, self.part, self.marks = 0, b"", {}
        try:
            with open(self.path, "rb") as f:
                f.seek(self.off)
                data = f.read()
        except OSError:
            return self.marks
        self.off += len(data)
        lines = (self.part + data).split(b"\n")
        self.part = lines.pop()
        new = parse_marks(b"\n".join(lines).decode(errors="replace"))
        for n in sorted(new):
            if self.marks and n < max(self.marks):      # Monado restarted: frame numbers begin again at 1
                self.marks = {}
            self.marks.setdefault(n, new[n])
        if len(self.marks) > self.keep:
            for n in sorted(self.marks)[:len(self.marks) - self.keep]:
                del self.marks[n]
        return self.marks


class LatencyTrack:
    """Live 输入→合成 latency on the guest clock: each new simdrive last_input_ns against the first frame mark
    at or after it. Lower bound of input-to-picture; the authoritative number is profile's host-clock one."""

    def __init__(self, keep=20):
        self.samples = deque(maxlen=keep)
        self.pending = None
        self.done = None

    def feed(self, last_input_ns, marks):
        if last_input_ns and last_input_ns != self.done:
            self.pending = last_input_ns
        if self.pending:
            _, lat = input_to_compose(marks, self.pending / 1e9)
            if lat is not None:
                self.samples.append(round(lat * 1000, 1))
                self.done, self.pending = self.pending, None

    def snapshot(self):
        xs = sorted(self.samples)
        med = None
        if xs:
            m = len(xs) // 2
            med = xs[m] if len(xs) % 2 else round((xs[m - 1] + xs[m]) / 2, 1)
        return {"bridge_to_compose_ms": self.samples[-1] if self.samples else None, "median_ms": med,
                "n": len(xs), "clock": "guest"}


def _num(v, kind=float):
    try:
        return kind(v)
    except (TypeError, ValueError):
        return None


def live_input(st):
    head = st.get("head")
    return {"mode": st.get("mode"),
            "head": [_num(x) for x in head.split(",")] if head else None,
            "yaw": _num(st.get("yaw")), "pitch": _num(st.get("pitch")), "points": st.get("points"),
            "keyboards": _num(st.get("keyboards"), int), "mice": _num(st.get("mice"), int)}


def live_desktop(st, submit_fps):
    return {"submit_fps": None if submit_fps is None else round(submit_fps, 2), "xr": st.get("xr"),
            "session": st.get("session"), "windows": _num(st.get("windows"), int),
            "attached": _num(st.get("attached"), int), "monado": st.get("monado"), "spaced": st.get("spaced")}


def live_model(pw):
    """The model part of live.json from one PanelWatch.poll() result (None before the first poll)."""
    if not pw:
        return None
    fr, pv, lv, vs = pw["frame"], pw["preview"], pw["live"], pw.get("vst") or {}
    rate = pw["rate"]
    return {"in_fps": None if rate is None else round(rate[0], 2),
            "pairs_fps": None if rate is None else round(rate[1] / 2, 2),
            "drops": _num(fr.get("drops"), int), "tap": fr.get("tap"), "view": pv.get("view"),
            "stale": pv.get("stale") == "1" if "stale" in pv else None,
            "frame_no": _num(pv.get("left"), int), "in_age_ms": _num(pv.get("in_age_ms"), int),
            "eye_age_ms": _num(pv.get("eye_age_ms"), int), "live_msgs": _num(lv.get("msgs"), int),
            "vst_state": vs.get("state")}


def live_windows(path):
    out = []
    for wid, f in sorted(parse_windows(path).items()):
        pos = f.get("pos")
        out.append({"id": wid, "anchor": f.get("anchor"), "pinned": f.get("pinned") == "1" if "pinned" in f else None,
                    "pos": [_num(x) for x in pos.split(",")] if pos else None, "width": _num(f.get("width")),
                    "pixels": f.get("pixels"), "output": f.get("output")})
    return out


# ---------------------------------------------------------------- lock, stop requests, --size

EXIT_LOCK_BUSY, EXIT_READY_TIMEOUT, EXIT_QEMU = 4, 5, 6
LOCK_NAME = ".session.lock"
LOCK_RETRY_S = 0.5
CTL_REQUEST_S = 1.0     # ctl.sock: the whole request line must arrive within this (the launcher is single-threaded)
SIZE_LIMITS = {"fast": (320, 4096), "full": (64, 4096), "debug": (640, 4096)}     # per side; the app uses the same table


def check_size(mode, size):
    """--size for a mode, as the app checks it: WxH, fast 320..4096 per side (the guest's output mode), full
    64..4096 per side with the width rounded down to even (the model's preview console, vivian-preview.c).
    Returns the size to use; anything else die()s with a Chinese message."""
    m = re.fullmatch(r"([0-9]+)x([0-9]+)", size or "")
    if not m:
        die("--size %s 的格式不对：要写成 宽x高，比如 1280x720" % size)
    w, h = int(m.group(1)), int(m.group(2))
    lo, hi = SIZE_LIMITS[mode]
    if not (lo <= w <= hi and lo <= h <= hi):
        die("%s %s 超出范围：每边 %d 到 %d" % ("预览窗口分辨率" if mode == "full" else "画面分辨率", size, lo, hi))
    if mode == "full" and w % 2:
        log("预览窗口的宽要取偶数：%s 改成 %dx%d" % (size, w - 1, h))
        w -= 1
    return "%dx%d" % (w, h)


class SessionLock:
    """One launcher run at a time (share/, full/, serial.log and the result directories are shared).
    fcntl.flock on out/interactive/.session.lock; the file says who holds it. The kernel drops the lock when
    the holder exits, so a crashed run never leaves it behind."""

    def __init__(self, path):
        self.path = Path(path)
        self.fd = None

    def acquire(self, info, retry=LOCK_RETRY_S):
        """Non-blocking, but tried again for `retry` seconds: a front end's probe (a shared flock held for
        microseconds) must not make a launcher that starts at that moment report "busy"."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
        end = time.time() + retry
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() >= end:
                    os.close(fd)
                    return False
                time.sleep(0.05)
        os.ftruncate(fd, 0)
        os.write(fd, (json.dumps(info, ensure_ascii=False) + "\n").encode())
        self.fd = fd
        return True

    def holder(self):
        try:
            return json.loads(self.path.read_text() or "{}")
        except (OSError, ValueError):
            return {}

    def release(self):
        if self.fd is not None:
            try:
                os.ftruncate(self.fd, 0)
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None


_LOCK = None    # held for the life of the process


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError, OverflowError):
        return False
    return True


def take_lock(work, argv):
    """Take the run lock or exit 4 with a message naming the holder."""
    global _LOCK
    lock = SessionLock(work / "simulator" / "out" / "interactive" / LOCK_NAME)
    if not lock.acquire({"pid": os.getpid(), "cmd": " ".join(["launch.py"] + list(argv)), "started": round(time.time(), 3)}):
        h = lock.holder()
        since = time.strftime("%H:%M:%S", time.localtime(h["started"])) if isinstance(h.get("started"), (int, float)) else "?"
        if h.get("pid") is not None and not pid_alive(h["pid"]):
            # the file names the last holder; someone else holds the lock right now (a short probe, or a job that
            # just started and has not written its name yet)
            log("错误: 模拟器正被另一个任务占用（锁文件里记的 pid %s 已经不在了，可能是刚开始或刚结束的任务）。"
                "稍后再试" % h["pid"])
        else:
            log("错误: 模拟器正被另一个任务占用：pid %s，%s（%s 开始）。等它结束再试，或者先停掉它"
                % (h.get("pid", "?"), h.get("cmd", "命令不明"), since))
        sys.exit(EXIT_LOCK_BUSY)
    _LOCK = lock
    return lock


class StopRun(Exception):
    """A stop request arrived while a build job ran (start only); the job was ended."""


class Control:
    """Stop requests for one run. Plain start: the signal handlers set the flag and pump() only waits.
    GuiControl adds session.json, live.json and ctl.sock; the hooks below are no-ops here."""

    gui = False

    def __init__(self):
        self.stop = False
        self.reason = None
        self.signum = None           # the signal behind a "signal" stop (SIGINT or SIGTERM)

    def request_stop(self, reason):
        if not self.stop:
            self.stop, self.reason = True, reason

    def pump(self, timeout):
        """Wait up to `timeout` seconds (serving requests in GuiControl); True once a stop was requested."""
        if timeout > 0 and not self.stop:
            time.sleep(timeout)
        return self.stop

    def phase(self, name, **kw):
        pass

    def milestone(self, t, text):
        pass

    def error(self, kind, text, file=None):
        pass

    def update(self, **kw):
        pass


def end_child(p, waits=((signal.SIGINT, 20), (signal.SIGTERM, 10))):
    """End a build job like Ctrl+C would (SIGINT, so it cleans up), then SIGTERM, then SIGKILL."""
    for sig, wait in waits:
        if p.poll() is not None:
            return
        try:
            p.send_signal(sig)
            p.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            return
    if p.poll() is None:
        p.kill()
        p.wait()


CHILD_GRACE_S = 30.0    # a build job that got the terminal's Ctrl+C itself: time to clean up (e.g. power the Builder VM down)


def tty_foreground():
    """True when this process group is the foreground group of a controlling terminal: a Ctrl+C typed there
    went to every process in the group, our build children included."""
    try:
        fd = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
    except OSError:
        return False                 # no controlling terminal (the app, a service)
    try:
        return os.tcgetpgrp(fd) == os.getpgrp()
    except OSError:
        return False
    finally:
        os.close(fd)


def child_got_signal(ctl, kw):
    """The stop came from SIGINT typed at the terminal, and the child shares our process group: it has the
    SIGINT already. A second one from end_child would cut its own cleanup short."""
    return (ctl.reason == "signal" and ctl.signum == signal.SIGINT and not kw.get("start_new_session")
            and tty_foreground())


def run_child(argv, ctl=None, **kw):
    """subprocess.run(argv).returncode; with a Control, polled every 0.2 s and ended on a stop request
    (returns None then, also when the child ended by itself after the request, e.g. Ctrl+C reached it).
    A Ctrl+C from the terminal reaches the child too: then it gets CHILD_GRACE_S to finish on its own before
    SIGTERM; any other stop (ctl, stdin EOF, a signal sent to the launcher alone) sends SIGINT first."""
    if ctl is None:
        return subprocess.run(argv, **kw).returncode
    if ctl.stop:
        return None                  # the request came before: a child started now would not have got the Ctrl+C
    p = subprocess.Popen(argv, **kw)
    try:
        while p.poll() is None:
            if ctl.pump(0.2):
                name = Path(argv[1] if len(argv) > 1 else argv[0]).name
                if child_got_signal(ctl, kw):
                    log("停止：构建（%s）也收到了 Ctrl+C，等它自己收尾（最多 %d 秒）" % (name, CHILD_GRACE_S))
                    end = time.time() + CHILD_GRACE_S
                    while p.poll() is None and time.time() < end:
                        ctl.pump(0.2)
                    end_child(p, waits=((signal.SIGTERM, 10),))
                else:
                    log("停止：结束正在运行的构建（%s）" % name)
                    end_child(p)
                return None
    except BaseException:
        end_child(p)
        raise
    return None if ctl.stop else p.returncode


def qemu_exit_text(s, lines=20):
    """Chinese text for a QEMU that exited on its own: the exit code and the end of qemu.out."""
    try:
        tail = (s.out / "qemu.out").read_text(errors="replace").splitlines()[-lines:]
    except OSError:
        tail = []
    rc = s.proc.returncode if s.proc is not None else None
    return "QEMU 自己退出了（退出码 %s）。qemu.out 最后几行：\n%s" % (rc, "\n".join(tail) if tail else "（空）")


# ---------------------------------------------------------------- --gui: session.json, live.json, ctl.sock

SESSION_SCHEMA = "psl-sim-session/1"
LIVE_SCHEMA = "psl-sim-live/1"
LIVE_EVERY_S = 2.0
VIEWS = ("ap", "left", "right", "sbs")


def write_json_atomic(path, doc):
    """Readers (the app) never see half a file: write next to it, then rename over it."""
    path = Path(path)
    tmp = path.with_name(".%s.%d.tmp" % (path.name, os.getpid()))
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    os.replace(str(tmp), str(path))


class GuiControl(Control):
    """start --gui: the contract with a front end (docs/simulator/gui-control.md).

    Single-threaded: pump(timeout) waits on ctl.sock, stdin and a wake-up pipe with select() and serves one
    request at a time. The launcher calls it from every wait: the QEMU rebuild, the guest build, watch()
    (every 0.2 s), the main loop (every 2 s) and stop(). So ctl `view` runs on the launcher's own QMP
    connection between two PanelWatch polls and the two never interleave on the model's hook property."""

    gui = True

    def __init__(self, out, args, run_dir, stdin_fd=None, fake=False):
        super().__init__()
        self.out = Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.run_dir = Path(run_dir)
        self.session_path = self.out / "session.json"
        self.live_path = self.out / "live.json"
        self.ctl_path = self.run_dir / "ctl.sock"
        self.full = getattr(args, "mode", "fast") == "full"
        self.t0 = time.time()
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(str(self.ctl_path))
        self.srv.listen(8)
        if stdin_fd is None:
            try:
                stdin_fd = sys.stdin.fileno()
            except (AttributeError, OSError, ValueError):
                stdin_fd = -1                    # no stdin at all: nothing to watch for EOF
        self.stdin_fd = stdin_fd if stdin_fd >= 0 else None
        self.stdin_buf = b""
        self.wake_r, self.wake_w = os.pipe()
        for fd in (self.wake_r, self.wake_w):
            os.set_blocking(fd, False)
        self.on_view = None          # set by start once the main QMP connection is up (full mode, ready)
        self.model = None
        self.no_output = None
        self.share = None
        self.marks = None
        self.latency = LatencyTrack()
        self.submit_last, self.submit_fps = None, None
        self.last_live = 0.0
        self.closed = False
        self.doc = {
            "schema": SESSION_SCHEMA, "pid": os.getpid(), "qemu_pid": None, "cmd": "start",
            "argv": sys.argv[1:], "fake": bool(fake),
            "mode": getattr(args, "mode", "fast"), "link": args.link if self.full else None,
            "no_tap": bool(getattr(args, "no_tap", False)) if self.full else False,
            "display": getattr(args, "display", "cocoa"), "size": args.size, "smp": args.smp, "mem": args.mem,
            "accel": args.accel if self.full else "hvf",      # fast mode is always HVF
            "gpu": "lvp",                                     # the guest renders with Lavapipe (Venus: later)
            "desktop": getattr(args, "desktop", "classic"),   # asked for; from "ready" on what the guest has started
            "setup": bool(getattr(args, "setup", False)),     # asked for
            "phase": "preparing", "started": round(self.t0, 3), "updated": round(self.t0, 3), "ready_s": None,
            "ctl": str(self.ctl_path), "qmp_tools": str(self.run_dir / "qmp-tools.sock"), "run_dir": str(self.run_dir),
            "out": str(self.out), "live": str(self.live_path), "share": str(self.out / "share"),
            "serial": str(self.out / "serial.log"), "qemu_out": str(self.out / "qemu.out"),
            "milestones": [], "errors": [], "exit_code": None, "recording": None}
        _ON_DIE.append(self._on_die)
        self.write_session()
        self.write_live()

    # -- state ------------------------------------------------------------------------------------
    def elapsed(self):
        return round(time.time() - self.t0, 1)

    def request_stop(self, reason):
        super().request_stop(reason)
        try:
            os.write(self.wake_w, b"x")          # wake a select() in progress (signal handlers come here too)
        except OSError:
            pass

    def update(self, **kw):
        self.doc.update(kw)
        self.write_session()

    def phase(self, name, **kw):
        if self.doc["phase"] == "failed" and name != "failed":
            return
        self.doc["phase"] = name
        if name == "ready" and "ready_s" not in kw:
            kw["ready_s"] = self.elapsed()
        self.doc.update(kw)
        self.write_session()
        self.write_live()

    def milestone(self, t, text):
        self.doc["milestones"].append({"t": t, "text": text})
        if text.startswith("timeout "):
            what = text.split()[1] if len(text.split()) > 1 else "?"
            diag = Path(self.doc["share"]) / "results" / ("diag-%s.txt" % what)
            self.error("guest-timeout", "客体等「%s」超时：%s（诊断在 diag-%s.txt）" % (what, text, what), diag)
        else:
            self.write_session()

    def error(self, kind, text, file=None):
        self.doc["errors"].append({"t": self.elapsed(), "kind": kind, "text": text,
                                   "file": str(file) if file else None})
        self.write_session()

    def _on_die(self, msg):
        self.error("die", msg)
        self.phase("failed")

    def set_model(self, pw):
        self.model = live_model(pw) if pw else self.model
        if pw is not None:
            self.no_output = pw["no_output"]

    def finish(self, code, **kw):
        """The run is over: final phase and exit code; ctl.sock goes away."""
        self.doc.update(kw)
        self.doc["exit_code"] = code
        if self.doc["phase"] != "failed":
            self.doc["phase"] = "stopped" if code == 0 else "failed"
        self.on_view = None
        self.write_session()
        self.write_live()
        self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self._on_die in _ON_DIE:
            _ON_DIE.remove(self._on_die)
        for o in (self.srv,):
            try:
                o.close()
            except OSError:
                pass
        for fd in (self.wake_r, self.wake_w):
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            self.ctl_path.unlink()
        except OSError:
            pass

    # -- files ------------------------------------------------------------------------------------
    def write_session(self):
        self.doc["updated"] = round(time.time(), 3)
        write_json_atomic(self.session_path, self.doc)

    def live_snapshot(self):
        st = {}
        if self.share is not None and self.doc["phase"] in ("booting", "ready", "stopping"):
            st = read_status(self.share)
            self.submit_last, r = submit_rate(self.submit_last, st)
            if r is not None:
                self.submit_fps = r
            marks = self.marks.read() if self.marks else {}
            now_ns = _num(st.get("now_ns"), int)
            cfps = composed_fps(marks, now_ns / 1e9) if now_ns else None
            self.latency.feed(_num(st.get("last_input_ns"), int), marks)
            windows = live_windows(self.share / "results" / "windows.txt")
        else:
            cfps, windows = None, []
        return {"schema": LIVE_SCHEMA, "t": round(time.time(), 3), "phase": self.doc["phase"],
                "elapsed": self.elapsed(), "uptime": _num(st.get("uptime")),
                "input": live_input(st), "desktop": live_desktop(st, self.submit_fps if st else None),
                "composed_fps": None if cfps is None else round(cfps, 2), "latency": self.latency.snapshot(),
                "model": self.model if self.full and self.doc["phase"] == "ready" else None,
                "no_output": self.no_output if self.full else None, "windows": windows}

    def write_live(self):
        self.last_live = time.time()
        self.live = self.live_snapshot()
        write_json_atomic(self.live_path, self.live)

    # -- requests ---------------------------------------------------------------------------------
    def readers(self):
        r = [self.srv, self.wake_r]
        if self.stdin_fd is not None:
            r.append(self.stdin_fd)
        return r

    def on_readable(self, x):
        if x is self.srv:
            self.serve_one()
        elif x == self.wake_r:
            try:
                os.read(self.wake_r, 512)
            except OSError:
                pass
        elif x == self.stdin_fd:
            self.read_stdin()

    def pump(self, timeout):
        if self.closed:
            return super().pump(timeout)
        end = time.time() + max(0.0, timeout)
        stop0 = self.stop
        while True:
            try:
                r, _, _ = select.select(self.readers(), [], [], max(0.0, end - time.time()))
            except (OSError, ValueError):
                r = []
            for x in r:
                self.on_readable(x)
            self.tick()
            if time.time() - self.last_live >= LIVE_EVERY_S:
                self.write_live()
            # a new stop request ends the wait at once (the wake-up pipe makes select return); once stopping,
            # callers (stop()'s wait for QEMU) still wait the whole timeout and keep serving requests
            if (self.stop and not stop0) or time.time() >= end:
                return self.stop

    def tick(self):
        """Called once per pump round (simfake drives its fake guest from here)."""

    def read_stdin(self):
        try:
            data = os.read(self.stdin_fd, 4096)
        except OSError:
            data = b""
        if not data:
            self.stdin_fd = None           # EOF: the front end went away (closed or crashed): stop
            if not self.stop:
                log("标准输入关闭了：停止")
            self.request_stop("stdin-eof")
            return
        self.stdin_buf += data
        while b"\n" in self.stdin_buf:
            line, self.stdin_buf = self.stdin_buf.split(b"\n", 1)
            key = line.decode(errors="replace").strip().lower()
            if key in PREVIEW_VIEWS:       # the terminal's a/l/r/s keys work here too
                rep = self.handle({"op": "view", "view": PREVIEW_VIEWS[key]})
                print("\n[预览] %s" % (rep.get("reply") or rep.get("error")), flush=True)
                self.write_live()          # model.view follows at once, as after a ctl request

    def serve_one(self):
        try:
            conn, _ = self.srv.accept()
        except OSError:
            return
        try:
            # one deadline for the whole request: a silent or trickling client holds the launcher (no polling,
            # no live.json, no QEMU-exit check) for at most CTL_REQUEST_S
            end = time.time() + CTL_REQUEST_S
            data = b""
            while b"\n" not in data and len(data) < 65536:
                left = end - time.time()
                if left <= 0:
                    raise socket.timeout("ctl request")
                conn.settimeout(left)
                b = conn.recv(4096)
                if not b:
                    break
                data += b
            rep = self.handle(data.split(b"\n", 1)[0])
            conn.settimeout(CTL_REQUEST_S)
            conn.sendall((json.dumps(rep, ensure_ascii=False) + "\n").encode())
        except (OSError, socket.timeout):
            pass
        finally:
            conn.close()
        self.write_live()

    def handle(self, raw):
        """One request (bytes or dict) -> the reply dict."""
        req = raw
        if isinstance(raw, (bytes, str)):
            try:
                req = json.loads(raw)
            except ValueError:
                req = None
        if not isinstance(req, dict) or not isinstance(req.get("op"), str):
            return self.bad(None, "看不懂的请求：要一行 JSON，带 op")
        op = req["op"]
        if op == "ping":
            return {"ok": True, "op": op, "pid": os.getpid(), "phase": self.doc["phase"]}
        if op == "status":
            return {"ok": True, "op": op, "live": self.live_snapshot()}
        if op == "stop":
            phase = self.doc["phase"]
            self.request_stop("ctl")
            return {"ok": True, "op": op, "phase": phase}
        if op == "view":
            v = req.get("view")
            if v not in VIEWS:
                return self.bad(op, "view 只能是 ap、left、right、sbs")
            if not self.full:
                return self.err(op, "not_full", "%s模式只有一个画面，没有 AP、左眼、右眼的预览"
                                % ("调试" if self.doc.get("mode") == "debug" else "快速"))
            if self.doc["phase"] != "ready" or self.on_view is None:
                return self.err(op, "not_ready", "客体还没就绪，就绪以后才能切换预览")
            try:
                reply = self.on_view(v)
            except Exception as e:      # noqa: BLE001  -- QMP failure: tell the front end
                return self.err(op, "hook_failed", "切换预览失败：%s" % e)
            ok = isinstance(reply, str) and reply.startswith("ok view=")
            if ok and self.model is not None:
                self.model["view"] = v
            if not ok:
                return self.err(op, "hook_failed", "模型没有切换预览：%s" % reply)
            return {"ok": True, "op": op, "view": v, "reply": reply}
        return self.bad(op, "不认识的 op：%s（只有 ping、status、view、stop）" % op)

    @staticmethod
    def err(op, code, text):
        return {"ok": False, "op": op, "code": code, "error": text}

    def bad(self, op, text):
        return self.err(op, "bad_request", text)


def desktop_of(s, ctl=None):
    """Debug mode: the desktop as its sources are now, built and handed over for the first time."""
    import debugmode                  # simulator/interactive/debugmode.py, next to this file
    d = debugmode.Desktop(s.work, s.out, s.share, ctl, log, run_child)
    try:
        ok = d.build()
        if ok is None:
            raise StopRun("desktop build")
        if not ok:
            die(d.why or "桌面构建不成（%s）：改好以后再启动" % d.dir)
        d.hand_over()
    except BaseException:
        d.close()
        raise
    return d


def cmd_prepare(args):
    work = find_work()
    out = work / "simulator" / "out" / "interactive"
    log("客体程序：%s" % prepare(work, out))


def cmd_start(args):
    work = find_work()
    gui = getattr(args, "gui", False)
    run_dir = Path(tempfile.mkdtemp(prefix="psl-sim-")) if gui else None
    ctl = GuiControl(work / "simulator" / "out" / "interactive", args, run_dir) if gui else Control()

    def on_sig(signum, _frame):
        if not ctl.stop:
            ctl.signum = signum
        ctl.request_stop("signal")
    # before the QEMU check and the guest build: a stop request ends those too, and the boot wait
    signal.signal(signal.SIGINT, on_sig)
    signal.signal(signal.SIGTERM, on_sig)

    def on_hup(signum, frame):
        """The terminal was closed: nothing can be written to it any more, but what runs has to be put away."""
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        on_sig(signum, frame)
    if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:          # nohup
        signal.signal(signal.SIGHUP, on_hup)
    if not gui:
        return start_session(args, work, ctl)
    code = 1
    try:
        code = start_session(args, work, ctl)
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
    except Exception as e:           # noqa: BLE001  -- record it for the front end, then the traceback
        traceback.print_exc()
        ctl.error("die", "启动器内部错误：%s: %s" % (type(e).__name__, e))
        ctl.phase("failed")
        code = 1
    finally:
        ctl.finish(code)
        shutil.rmtree(run_dir, ignore_errors=True)
    sys.exit(code)


def how_to(s):
    """What is said once the guest is ready, line by line."""
    if s.debug:
        import debugmode
        out = ["操作：鼠标指着哪里就是看着哪里，左键捏，右键长按，滚轮滚动（指着空的地方时转头）；键盘直接打进有焦点的应用。"
               "改了 %s 里的源码会自动构建、换上；关窗口或 Ctrl+C 结束" % s.desktop.dir, debugmode.keys_text()]
    else:
        out = ["操作：在窗口里点一下抓住鼠标；F1 切换 视角/应用；视角模式下 鼠标转头、WASD 移动、E/Q 升降、"
               "Shift 加速、左键抓窗口、R 回到起点；Ctrl+Option+G 把鼠标还给 macOS；关窗口或 Ctrl+C 结束"]
        if s.has_shell():
            out.append("外壳：F2 换成眼睛和手（鼠标移动目光，%s，按住右键转头时目光不动）；H 旋钮、J 功能键、[ 和 ] 转旋钮、"
                       "- 和 = 音量、X 锁定、V 摘下或戴上头显、← 和 → 换平行空间" % ("左键是手柄的扳机" if s.full else "左键捏手指"))
        elif s.wants_shell():
            out.append("这个桌面镜像里没有外壳（psl-shell），启动的是旧规则的桌面")
    if s.wants_setup() and s.has_shell():
        out.append("首次设置：" + ("点哪个按钮，头就先转过去，再捏。量眼睛的圆点时，鼠标先在圆点上停半秒再点" if s.debug else
                                "转头让光标落在按钮上，按左键。" + (
                                    "这里没有眼睛，校准那一页选“先用头指”" if s.full else
                                    "量眼睛的圆点时没有光标，把圆点转到光标平时在的地方，停半秒再按")) +
                   "。不用鼠标也行：%s 换一个按钮，%s 按下" % (("⌃⌥[ 和 ⌃⌥]", "⌃⌥回车") if s.debug else ("[ 和 ]", "H")))
    return out


def start_session(args, work, ctl):
    """start's run: build, boot, watch, stop. Returns the --gui exit code (0, 5 ready timeout, 6 QEMU exited
    on its own); plain start ignores it (exit 0 as always)."""
    gui = ctl.gui
    s = None
    try:
        s = Session(args, work, ctl=ctl, tmp=getattr(ctl, "run_dir", None))
        if gui:
            ctl.share, ctl.marks = s.share, MarksTail(s.share / "results" / "marks.txt")
            ctl.update(size=args.size)
        if s.debug:
            s.stage_share()
            s.desktop = desktop_of(s, ctl)
        else:
            s.stage_share(prepare(work, s.out, ctl=ctl))
    except StopRun:
        pass
    except BaseException:
        if s is not None:
            s.stop()                      # nothing runs yet: only its folder goes
        raise
    # --gui: serve a ctl stop or stdin EOF that arrived while nothing was pumping (setup, a guest build that was
    # already up to date), so QEMU is not started only to be powered down. Plain start: a no-op.
    ctl.pump(0)
    if ctl.stop:
        log("已停止（QEMU 还没有启动）")
        if s is not None:
            s.stop()
            if s.desktop is not None:
                s.desktop.close()
        return 0
    code = 0
    q = None
    try:
        # inside the try: if anything fails after Popen (a full disk while writing session.json), the finally
        # below still powers QEMU down; under --gui it runs in its own session and nothing else would reach it
        s.start(args.display)
        if not s.watch(until="ready", timeout=args.ready_timeout,
                       should_stop=lambda: (s.desktop is not None and s.desktop.early()) or ctl.stop):
            if s.alive() and not ctl.stop:
                log("没有等到客体就绪（%ss），看 %s" % (args.ready_timeout, s.serial))
                if gui:
                    ctl.error("ready-timeout", "等了 %s 秒客体还没就绪" % args.ready_timeout, s.serial)
                    return EXIT_READY_TIMEOUT
            elif gui and not s.alive() and not ctl.stop:
                ctl.error("qemu-exit", qemu_exit_text(s), s.out / "qemu.out")
                return EXIT_QEMU
        else:
            log("就绪：启动用时 %.1f 秒" % (time.time() - s.t_start))
            for line in how_to(s):
                log(line)
            if s.full:
                log("完整模式：窗口先显示设备模型的预览（双眼并排）；在这个终端输入 a / l / r / s 回车切换 "
                    "AP 输出 / 左眼 / 右眼 / 双眼并排。QEMU 窗口的 View 菜单里还有虚拟显卡本身的输出")
            ctl.phase("ready", ready_s=round(time.time() - s.t_start, 1), desktop="shell" if s.has_shell() else "classic")
        last = None                       # (guest uptime, frames): both from the same line of status.txt
        fps = ""
        watch = PanelWatch()
        said = None
        stdin_ok = True
        if s.full and s.alive() and not ctl.stop:
            q = Qmp(s.qmp_path)
            if gui:
                ctl.on_view = lambda v: q.hook("preview " + v)
        while s.desktop is not None and s.alive() and not ctl.stop:
            ctl.pump(0.3)                 # debug mode: the log, and the sources (debugmode.py)
            s.desktop.tick()
            if gui and time.time() - ctl.last_live > LIVE_EVERY_S:
                ctl.write_live()
        while s.alive() and not ctl.stop:
            if gui:
                ctl.pump(2.0)             # ctl.sock and stdin; view requests run here, between two polls
                if ctl.stop or not s.alive():
                    break
            elif q is not None and stdin_ok:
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
                    pw = watch.poll(q, vst=gui)
                except (OSError, RuntimeError, EOFError) as e:
                    print("\n[模型] 查询失败：%s" % e)
                if pw and pw["no_output"] != said:
                    said = pw["no_output"]
                    print("\n[面板] %s" % ("面板无输出：" + said if said else "面板有输出了"))
                    if gui and said:
                        ctl.error("panel", "面板无输出：" + said)
            if gui:
                ctl.set_model(pw)
                ctl.write_live()
            if not st:
                continue
            last, rate = submit_rate(last, st)
            if rate is not None:
                fps = " 帧率 %.1f" % rate
            model = ""
            if pw and pw["rate"]:
                model = " 模型 入 %.1f 出 %.1f 帧/秒 帧号 %s" % (pw["rate"][0], pw["rate"][1] / 2,
                                                          pw["preview"].get("left", "?"))
            print("\r[状态] 模式 %s 头 %s 偏航 %s 俯仰 %s%s%s   " % (st.get("mode", "?"), st.get("head", "?"),
                                                             st.get("yaw", "?"), st.get("pitch", "?"), fps, model),
                  end="", flush=True)
        print()
        if gui and not ctl.stop and s.proc is not None and s.proc.poll() not in (None, 0):
            ctl.error("qemu-exit", qemu_exit_text(s), s.out / "qemu.out")
            code = EXIT_QEMU
    finally:
        if q is not None:
            q.close()
        if gui:
            ctl.on_view = None
            ctl.phase("stopping")
        s.stop()
        if s.desktop is not None:
            s.desktop.close()
        if gui:
            ctl.update(recording=str(s.recording) if s.recording else None)
    return code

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
    try:
        return parse_marks(Path(path).read_text(errors="replace"))
    except OSError:
        return {}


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


def check_drag(s, q, check):
    """smoke: from the start pose the view ray hits the browser; hold the left button, turn right, let go.
    Returns how far the browser went to the right (m), None when it is not there."""
    def pos():
        time.sleep(2.5)                                   # windows.txt is rewritten once a second
        return parse_windows(s.share / "results" / "windows.txt").get("browser", {}).get("pos")
    w0 = pos()
    q.button("left", True)
    time.sleep(0.5)
    for _ in range(10):
        q.rel(dx=12)                                      # 10 x 12 counts = 14.4 degrees to the right
        time.sleep(0.05)
    time.sleep(0.5)
    q.button("left", False)
    w1 = pos()
    moved_x = round(float(w1.split(",")[0]) - float(w0.split(",")[0]), 3) if w0 and w1 else None
    check("看着浏览器按住左键再向右转头，浏览器跟着向右移", moved_x is not None and moved_x > 0.1,
          "浏览器位置 %s → %s" % (w0, w1))
    return moved_x


def stage(s):
    """The share for a run that is not start. When its guest programs cannot be built, nothing stays behind."""
    try:
        s.stage_share(prepare(s.work, s.out))
    except BaseException:
        s.stop()
        raise


def cmd_smoke_debug(args):
    """Debug mode, headless: from the start to a changed program in the running guest (debugmode.py)."""
    import debugmode
    args.display, args.desktop = "none", "shell"
    work = find_work()
    s = Session(args, work)
    try:
        s.stage_share()
        s.desktop = desktop_of(s)
    except BaseException:
        s.stop()                      # nothing runs yet: only its folder goes
        raise
    if not debugmode.smoke(s, Qmp, args.ready_timeout):
        sys.exit(1)


def cmd_smoke_full(args):
    """Full mode, headless: the Vivian chain from AP output to both eyes, live input through the model,
    frame-number correlation, preview switching; or, with --no-tap, the "no panel output" notice."""
    args.display = "none"
    work = find_work()
    s = Session(args, work)
    stage(s)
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
            report["first_frame_after_input"], lat = input_to_compose(mt, t_ev, changed_no)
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
        # The trigger takes a way of its own through the model (SimCtrlInput). Not under TCG: ten seconds a frame.
        if args.accel == "hvf":
            q.tap("r")
            report["grab_browser_dx_m"] = check_drag(s, q, check)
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
        broken = sys.exc_info()[0] is not None      # Ctrl+C or an error: the checks that are missing have not passed
        ok = ok and not broken
        report["pass"] = ok
        (res / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
        log("结果：%s，报告 %s" % ("PASS" if ok else "FAIL", res / "report.json"))
        if not ok and not broken:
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
    stage(s)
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
    if args.mode == "debug":
        return cmd_smoke_debug(args)
    args.display = "none"
    work = find_work()
    s = Session(args, work)
    stage(s)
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
        cfps = composed_fps(marks_times(s.share / "results" / "marks.txt"))
        if cfps is not None:
            report["compositor_fps"] = round(cfps, 2)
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

        q.tap("r")
        wait_status(lambda st: st.get("head", "").startswith("0.0000,1.6200,0.6000") and st.get("yaw") == "0.000")
        report["grab_browser_dx_m"] = check_drag(s, q, check)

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
        broken = sys.exc_info()[0] is not None      # Ctrl+C or an error: the checks that are missing have not passed
        ok = ok and not broken
        report["pass"] = ok
        (res / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
        log("结果：%s，报告 %s" % ("PASS" if ok else "FAIL", res / "report.json"))
        if not ok and not broken:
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
    """The application windows of psl-spacectl list; the shell lists its panels there as well."""
    out = {}
    try:
        for line in Path(path).read_text().splitlines():
            f = dict(t.split("=", 1) for t in line.split()[1:] if "=" in t)
            if line.startswith("window ") and "id" in f:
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
    args.desktop, args.setup = meta.get("desktop", "classic"), meta.get("setup", False)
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
    stage(s)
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
        # the shell starts without windows, so a session can end without one
        check("窗口回到原来的位置（各窗口差不超过 %.2f 米）" % args.tolerance,
              (w0 or args.desktop == "shell") and worst <= args.tolerance, "；".join(rows))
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
        broken = sys.exc_info()[0] is not None      # Ctrl+C or an error: the checks that are missing have not passed
        ok = ok and not broken
        report["pass"] = ok
        res = s.out / "replay"
        res.mkdir(exist_ok=True)
        (res / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
        log("结果：%s，报告 %s" % ("PASS" if ok else "FAIL", res / "report.json"))
        if not ok and not broken:
            sys.exit(1)


def main():
    ap = argparse.ArgumentParser(prog="launch.py", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("start", "smoke", "replay", "profile"):
        p = sub.add_parser(name)
        modes = sorted(SCENARIO) if name in ("start", "smoke") else ["fast", "full"]
        p.add_argument("--mode", choices=modes, default="full" if name == "profile" else "fast",
                       help="fast 快速，full 完整（设备模型）" + ("，debug 调试（只有 Arch 和桌面，平面画面）" if "debug" in modes else ""))
        p.add_argument("--link", choices=sorted(LINKS), default="bypass", help="完整模式的链路")
        p.add_argument("--no-tap", action="store_true", help="完整模式：模型不接 AP 的输出（核对“面板无输出”的提示）")
        p.add_argument("--accel", choices=("hvf", "tcg"), default="hvf")
        p.add_argument("--frame-dump", type=int, default=0, help="完整模式：模型把前 N 帧的输入和左右眼落盘（PPM）")
        p.add_argument("--frame-hash", action="store_true", help="完整模式：模型照常给每帧算 sha256（慢，约一半的帧时间）")
        p.add_argument("--size", help="画面大小。默认 %s" % "，".join("%s %s" % (m, DEFAULTS[m][0]) for m in modes))
        # profile: a fixed, smaller default (4 vCPU / 4 GB, what a run may take next to other work); the
        # numbers are only comparable between runs with the same values, which the report records
        p.add_argument("--smp", type=int, default=4 if name == "profile" else None)
        p.add_argument("--mem", type=int, default=4096 if name == "profile" else None)
        p.add_argument("--ready-timeout", type=float, default=600)
        if name == "start":
            p.add_argument("--display", choices=("cocoa", "none"), default="cocoa")
            p.add_argument("--gui", action="store_true",
                           help="给前端用（macOS 应用）：写 session.json 和 live.json，开控制套接字，标准输入关闭就停止；"
                                "见 docs/simulator/gui-control.md")
            p.add_argument("--fake", action="store_true", help="和 --gui、--out 一起用：不启动 QEMU 的替身，测前端用")
            p.add_argument("--out", default="", help="--fake 的输出目录（session.json、live.json、inputs.jsonl）")
            g = p.add_mutually_exclusive_group()
            for d, text in (("shell", "桌面用外壳：看着东西捏手指，应用从主页打开（桌面镜像里要有 psl-shell）"),
                            ("classic", "桌面用旧规则：开机打开三个应用，用射线抓窗口")):
                g.add_argument("--" + d, dest="desktop", action="store_const", const=d, default=DESKTOP,
                               help=text + ("。默认" if d == DESKTOP else ""))
            p.add_argument("--setup", action="store_true", help="外壳先走首次设置：语言、校准眼睛、练习捏合。不写就直接是桌面")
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
    if args.cmd != "prepare":
        size, smp, mem = DEFAULTS[args.mode]
        if args.mode == "debug":
            args.desktop = "shell"        # the flat view is part of it
        if args.cmd == "start" and args.setup and args.desktop != "shell":
            ap.error("--setup 是外壳的首次设置，不能和 --classic 一起用")
        if args.cmd == "start" and args.mode != "full" and args.display == "cocoa" and not args.fake:
            import debugmode
            # QEMU's window has the size of the picture. The app always says --size: the usual one is no wish then
            args.size = debugmode.window_size(None if args.gui and args.size == size else args.size, size,
                                              SIZE_LIMITS[args.mode][0], log)
        args.size, args.smp, args.mem = args.size or size, args.smp or smp, args.mem or mem
    if args.cmd == "start" and (args.fake or args.out) and not (args.fake and args.gui and args.out):
        ap.error("--fake 要和 --gui、--out 目录一起用")
    if args.cmd == "start" and args.fake:
        # the stand-in for front-end tests: its own out dir, no QEMU, no build tree, not the run lock
        sys.path.insert(0, str(HERE))
        import simfake                # noqa: E402  (simulator/interactive/simfake.py)
        sys.exit(simfake.run(args, sys.modules[__name__]))
    take_lock(find_work(), sys.argv[1:])
    {"start": cmd_start, "smoke": cmd_smoke, "replay": cmd_replay, "prepare": cmd_prepare,
     "profile": cmd_profile}[args.cmd](args)


if __name__ == "__main__":
    main()
