"""Shared helpers for the simulator --gui tests (test_launch_gui.py, test_simfake.py).

Not a test module itself (no test_ prefix). Loads simulator/interactive/launch.py by path, builds the
golden QEMU argv cases, compares JSON documents with the shared fixtures in devtools/tests/fixtures/sim-gui/,
and makes a throwaway build tree with a fake qemu-system-aarch64 for QEMU-free runs of the launcher.
"""
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import textwrap
import time

REPO = Path(__file__).resolve().parents[3]
LAUNCH = REPO / "simulator" / "interactive" / "launch.py"
FIXTURES = REPO / "devtools" / "tests" / "fixtures" / "sim-gui"


def load_launch(path=LAUNCH, name="psl_launch_gui"):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fixture(name):
    p = FIXTURES / name
    if name.endswith(".jsonl"):
        return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
    return json.loads(p.read_text())


# ---------------------------------------------------------------- golden argv

# A trimmed copy of the bypass descriptor's qemu_args (devtools/local/emu/backends/vivian-qemu-frames.json),
# frozen here so a later descriptor change does not look like a launcher change.
BE_QEMU_ARGS = [
    "-device",
    "vivian-ep,id=vivian,pose-producer=on,slam-rate-hz=100,sensor-run=timer,pose-confidence=1,pose-basis=app,"
    "transcript={state}/vivian.transcript,frame-tap=console,frame-mode=bypass,frame-dir={state}/frames,"
    "frame-mark=require,frame-mark-cell=8,frame-mark-origin=tl,frame-eyes=on,frame-eye-split=lr,"
    "frame-eye-tag=corner,display=on,frame-gate=display,display-size-bypass=3552x3840",
    "-device", "virtio-gpu-pci,xres=3552,yres=3840",
    "-device", "virtio-keyboard-pci",
    "-qmp", "unix:/run/psl-emu/qmp.sock,server=on,wait=off",
]


class _Args:
    def __init__(self, **kw):
        base = dict(cmd="start", mode="fast", link="bypass", no_tap=False, accel="hvf", frame_dump=0,
                    frame_hash=False, size="1280x720", smp=6, mem=6144, ready_timeout=600, display="cocoa",
                    prop=None, env=None, qemu="")
        base.update(kw)
        self.__dict__.update(base)


def _session(L, args):
    """A Session with fixed paths, built without __init__ (no build tree, no temp dir)."""
    s = L.Session.__new__(L.Session)
    w = Path("/W")
    s.args, s.work = args, w
    s.full = args.mode == "full"
    s.art = {"kernel": w / "compositor/out/kernel/Image", "initrd": w / "stageA/out/initramfs/psl-initramfs.cpio.lz4",
             "rootfs": w / "desktop/out/rootfs/psl-desktop-rootfs-aarch64.ext4"}
    s.out = w / "simulator/out/interactive"
    s.share = s.out / "share"
    s.tmp = Path("/T/psl-sim-x")
    s.qmp_path = s.tmp / "qmp.sock"
    s.serial = s.out / "serial.log"
    if s.full:
        s.be = {"qemu_args": list(BE_QEMU_ARGS), "cmdline_extra": ["cma=64M"], "memory": 4096}
        s.fc = {"memory": None}
        s.kernel = w / "stageb-qemu/out/export/emu/Image"
        s.moddir = w / "stageb-qemu/out/export/emu/lib/modules/6.12.58-stageb-emu"
        s.rel = s.moddir.name
        s.qemu = w / "stageb-qemu/out/macos/qemu-system-aarch64"
        s.state = s.out / "full"
        s.initrd = s.state / "initrd.img"
    return s


GOLDEN_CASES = {
    "fast-start-cocoa": dict(cmd="start", display="cocoa"),
    "fast-start-none-size": dict(cmd="start", display="none", size="1920x1080", smp=4, mem=4096),
    "fast-smoke": dict(cmd="smoke", display="none"),
    "full-start-cocoa": dict(cmd="start", mode="full", display="cocoa"),
    "full-start-none-notap": dict(cmd="start", mode="full", display="none", no_tap=True),
    "full-smoke-tcg-hash": dict(cmd="smoke", mode="full", display="none", accel="tcg", frame_hash=True),
    "full-profile-props": dict(cmd="profile", mode="full", display="none", smp=4, mem=4096,
                               prop=["frame-hash=on", "slam-rate-hz=72"], frame_dump=3),
}


def golden_argv(L):
    """{case: argv} from launch.py's qemu_argv(); UDP ports fixed."""
    ports = iter(range(41000, 41100))
    old = L.free_udp_port
    L.free_udp_port = lambda: next(ports)
    state = tempfile.mkdtemp(prefix="psg-state-")          # --frame-dump makes <state>/frames
    out = {}
    try:
        for name, kw in GOLDEN_CASES.items():
            a = _Args(**kw)
            s = _session(L, a)
            if s.full:
                s.state = Path(state)
            out[name] = [str(x).replace(state, "/S") for x in s.qemu_argv(a.display)]
        return out
    finally:
        L.free_udp_port = old
        import shutil
        shutil.rmtree(state, ignore_errors=True)


# ---------------------------------------------------------------- JSON shape

def shape_diff(want, got, path="$"):
    """Differences between two JSON documents' shapes: the same keys at every object level, compatible
    types (int/float interchangeable, null matches anything: the contract's nullable fields). Lists
    are compared element by element against the fixture's first element. [] means the same shape."""
    if want is None or got is None:
        return []
    num = (int, float)
    if isinstance(want, bool) or isinstance(got, bool):
        return [] if isinstance(want, bool) and isinstance(got, bool) else ["%s: %r vs %r" % (path, want, got)]
    if isinstance(want, num) and isinstance(got, num):
        return []
    if isinstance(want, dict):
        if not isinstance(got, dict):
            return ["%s: object expected, got %r" % (path, type(got).__name__)]
        out = []
        for k in sorted(set(want) - set(got)):
            out.append("%s: missing key %s" % (path, k))
        for k in sorted(set(got) - set(want)):
            out.append("%s: extra key %s" % (path, k))
        for k in sorted(set(want) & set(got)):
            out += shape_diff(want[k], got[k], "%s.%s" % (path, k))
        return out
    if isinstance(want, list):
        if not isinstance(got, list):
            return ["%s: list expected, got %r" % (path, type(got).__name__)]
        if not want:
            return []
        out = []
        for i, g in enumerate(got):
            out += shape_diff(want[0], g, "%s[%d]" % (path, i))
        return out
    if type(want) is not type(got):
        return ["%s: %s expected, got %s" % (path, type(want).__name__, type(got).__name__)]
    return []


# ---------------------------------------------------------------- QEMU-free launcher runs

FAKE_QEMU = textwrap.dedent(r'''
    #!PYTHON
    """Fake qemu-system-aarch64 for the launcher tests: boots in a second, serves QMP, powers down."""
    import json, os, select, signal, socket, sys, time
    argv = sys.argv[1:]
    def opt(name):
        return [argv[i + 1] for i in range(len(argv) - 1) if argv[i] == name]
    serial = opt("-serial")[0].split(":", 1)[1]
    share = [a for a in opt("-fsdev") if a.startswith("local,id=share,")][0].split("path=", 1)[1].split(",")[0]
    socks = [q.split(":", 1)[1].split(",")[0] for q in opt("-qmp")]
    mode = os.environ.get("FAKE_QEMU_MODE", "ok")       # ok | die-early | slow
    res = os.path.join(share, "results")
    os.makedirs(res, exist_ok=True)
    def say(s):
        with open(serial, "a") as f:
            f.write("PSL-COMPTEST %s\n" % s)
    def put(name, text):                # the guest writes these through a temp file and mv, so do we
        with open(os.path.join(res, name + ".tmp"), "w") as f:
            f.write(text)
        os.replace(os.path.join(res, name + ".tmp"), os.path.join(res, name))
    def status(up):
        put("status.txt", "uptime=%.2f\nOK xr=ready session=running frames=%d room_space=stage windows=3 attached=3 "
                          "layout_source=default\nmonado=active spaced=active\n" % (up, int(up * 70)))
        put("simdrive.status", "mode=view seq=1 head=0.0000,1.6200,0.6000 yaw=-0.000 pitch=0.000 trigger=0.0 "
                               "squeeze=0.0 keyboards=1 mice=1 events=0 switches=0 last_input_ns=0 recorded=0 "
                               "now_ns=%d\n" % int(up * 1e9))
    say("start interactive-fast kernel=fake uptime=0.1s")
    if mode == "die-early":
        sys.stderr.write("qemu-system-aarch64: fake failure for the test\n")
        sys.exit(1)
    time.sleep(0.3)
    say("reached session at 1.0s")
    time.sleep(0.3)
    if mode != "slow":
        open(os.path.join(res, "record.txt"), "w").write("# psl-simdrive record 1 start_ns=1 mode=view\n")
        open(os.path.join(res, "ready.txt"), "w").write("1.5\n")
        say("ready uptime=1.5s")
    srv = []
    for p in socks:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(p)
        s.listen(4)
        srv.append(s)
    conns = {}
    stop = []
    signal.signal(signal.SIGTERM, lambda *a: stop.append(1))
    t0 = time.time()
    up = 1.5
    while not stop:
        r, _, _ = select.select(srv + list(conns), [], [], 0.25)
        for s in r:
            if s in srv:
                c, _ = s.accept()
                conns[c] = c.makefile("rwb")
                conns[c].write(b'{"QMP": {"version": {}, "capabilities": []}}\n')
                conns[c].flush()
                continue
            f = conns[s]
            line = f.readline()
            if not line:
                f.close(); s.close(); del conns[s]
                continue
            req = json.loads(line)
            f.write(b'{"return": {}}\n')
            f.flush()
            if req.get("execute") == "system_powerdown":
                stop.append(1)
        up = 1.5 + time.time() - t0
        if mode != "slow":
            status(up)
    sys.exit(0)
''').lstrip()


def make_fake_work(tmp, python=sys.executable):
    """A throwaway build tree for fast mode: dummy artifacts, guest programs already 'built' (the stamp
    matches), and a fake qemu-system-aarch64 in tmp/bin. Returns (work, env)."""
    work = Path(tmp) / "work"
    for rel in ("compositor/out/kernel/Image", "stageA/out/initramfs/psl-initramfs.cpio.lz4",
                "desktop/out/rootfs/psl-desktop-rootfs-aarch64.ext4"):
        p = work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    src = [work / "monado-pico/sim/sim.c", work / "monado-pico/sim/shim.c", work / "monado-pico/sim/proto.h",
           work / "simulator/interactive/psl-simdrive.c"]
    for p in src:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("/* %s */\n" % p.name)
    out = work / "simulator/out/interactive"
    (out / "bin").mkdir(parents=True)
    for n in ("copro-sim", "shim.so", "psl-simdrive"):
        (out / "bin" / n).write_text("fake\n")
    import hashlib
    h = hashlib.sha256()
    for p in src:
        h.update(p.name.encode() + b"\0" + p.read_bytes())
    (out / "bin.sha256").write_text(h.hexdigest() + "\n")
    bindir = Path(tmp) / "bin"
    bindir.mkdir()
    q = bindir / "qemu-system-aarch64"
    q.write_text(FAKE_QEMU.replace("PYTHON", python))
    q.chmod(0o755)
    env = dict(os.environ, PSL_WORK=str(work), PATH="%s%s%s" % (bindir, os.pathsep, os.environ.get("PATH", "")),
               PYTHONUNBUFFERED="1")
    return work, env


def wait_for(pred, timeout=10.0, step=0.05):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return None


def read_json(p):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return None


def ctl(path, req, timeout=10.0):
    """One ctl.sock request: send a JSON line, read the JSON reply line."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(str(path))
    try:
        s.sendall((req if isinstance(req, str) else json.dumps(req)).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            b = s.recv(65536)
            if not b:
                break
            buf += b
        return json.loads(buf.decode())
    finally:
        s.close()


class QmpClient:
    """A minimal QMP client (what the app's QMPClient does): greeting, capabilities, commands."""

    def __init__(self, path, timeout=10.0):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(timeout)
        self.s.connect(str(path))
        self.f = self.s.makefile("rwb")
        self.greeting = json.loads(self.f.readline())
        self.cmd("qmp_capabilities")

    def cmd(self, name, **args):
        req = {"execute": name}
        if args:
            req["arguments"] = args
        self.f.write((json.dumps(req) + "\n").encode())
        self.f.flush()
        while True:
            msg = json.loads(self.f.readline())
            if "event" not in msg:
                return msg

    def close(self):
        self.f.close()
        self.s.close()


def tmpdir():
    """A short temp dir (UNIX socket paths must stay under 104 bytes on macOS)."""
    return tempfile.mkdtemp(prefix="psg-")


def run_plain_start(launch, tmp, extra=(), python=sys.executable, until_status=True):
    """launch.py start --display none in a fake build tree (fast mode, fake QEMU); stop it with SIGTERM
    after the first status line. Returns (exit code, raw stdout)."""
    import signal
    import subprocess
    work, env = make_fake_work(tmp, python)
    p = subprocess.Popen([python, "-B", str(launch), "start", "--display", "none", "--ready-timeout", "20"] + list(extra),
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    buf = b""
    os.set_blocking(p.stdout.fileno(), False)
    end = time.time() + 30
    want = b"\r[\xe7\x8a\xb6\xe6\x80\x81]" if until_status else "就绪".encode()      # "\r[状态]"
    while time.time() < end and want not in buf and p.poll() is None:
        try:
            b = p.stdout.read()
        except BlockingIOError:
            b = None
        if b:
            buf += b
        time.sleep(0.05)
    if p.poll() is None:
        p.send_signal(signal.SIGTERM)
    try:
        p.wait(timeout=30)
    finally:
        if p.poll() is None:
            p.kill()
    os.set_blocking(p.stdout.fileno(), True)
    buf += p.stdout.read()
    p.stdin.close()
    p.stdout.close()
    return p.returncode, buf.decode(errors="replace"), work


def normalize_output(text, work):
    """Stable form of the launcher's terminal output: clock times, durations, rates, run-specific paths."""
    import re
    t = text.replace(str(Path(work).resolve()), "<WORK>").replace(str(work), "<WORK>")
    t = re.sub(r"\[\d\d:\d\d:\d\d\]", "[T]", t)
    t = re.sub(r"\d{8}-\d{6}-", "<STAMP>-", t)
    t = re.sub(r"\+\s*\d+\.\d+s", "+Ns", t)
    t = re.sub(r"\d+\.\d+", "N", t)
    lines = []
    for raw in t.split("\n"):
        # the \r status line repeats every 2 s: keep one copy of each distinct form
        parts = [x.rstrip() for x in raw.split("\r") if x.strip()]
        for x in parts:
            if x.startswith("[状态]"):
                x = x.replace(" 帧率 N", "")       # the rate shows from the second status line on (timing)
            if not lines or lines[-1] != x:
                lines.append(x)
    return lines


# Plain full-mode start without QEMU: launch.py's own cmd_start with a stand-in Session (a sleep process
# for QEMU, a fake QMP that answers the Vivian hooks). Checks the a/l/r/s keys and that stdin EOF only
# turns the key reader off without --gui.
FULL_DRIVER = textwrap.dedent(r'''
    import importlib.util, json, os, socket, subprocess, sys, tempfile, threading, time
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("L", sys.argv[1])
    L = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(L)
    tmp = Path(tempfile.mkdtemp(prefix="psg-fd-"))
    calls = []

    def serve(path, proc_box):
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(path))
        srv.listen(4)
        while True:
            c, _ = srv.accept()
            f = c.makefile("rwb")
            f.write(b'{"QMP": {"version": {}, "capabilities": []}}\n'); f.flush()
            last = ""
            for line in f:
                req = json.loads(line)
                ex, a = req["execute"], req.get("arguments", {})
                calls.append(ex if ex != "qom-set" else "qom-set " + a["value"])
                ret = {}
                if ex == "qom-set":
                    last = a["value"]
                elif ex == "qom-get":
                    ret = {"frame status": "ok tap=console in=10 out=20 drops=0",
                           "preview status": "ok preview=on view=sbs stale=0 left=7 right=7",
                           "live": "ok live=1 msgs=5"}.get(last, "ok view=" + last.split()[-1])
                elif ex == "system_powerdown":
                    proc_box[0].terminate()
                f.write((json.dumps({"return": ret}) + "\n").encode()); f.flush()
            f.close(); c.close()

    box = [None]

    class S(L.Session):
        def __init__(self, args, work, *a, **kw):
            self.args, self.work, self.full = args, work, True
            self.out = tmp
            self.share = tmp / "share"
            self.tmp = tmp / "run"
            self.tmp.mkdir()
            self.qmp_path = self.tmp / "qmp.sock"
            self.serial = tmp / "serial.log"
            self.proc = None
            self.t_start = None
            self.marks = {}
            self.stopping = False
            self.recording = None
            self.rel = "6.12-fake"
            threading.Thread(target=serve, args=(self.qmp_path, box), daemon=True).start()
        def stage_share(self, bindir):
            pass
        def start(self, display):
            self.t_start = time.time()
            self.proc = box[0] = subprocess.Popen(["sleep", "30"])
            L.log("QEMU 已启动（假的）")
        def watch(self, until=None, timeout=900.0, *a, **kw):
            return True
        def status(self):
            return {}
        def save_recording(self):
            return None

    L.find_work = lambda: tmp
    L.prepare = lambda work, out, *a, **kw: tmp
    L.Session = S
    sys.argv = ["launch.py", "start", "--mode", "full"] + sys.argv[2:]
    try:
        L.main()
    finally:
        print("CALLS " + json.dumps([c for c in calls if c.startswith("qom-set preview ") and c != "qom-set preview status"]))
        import shutil
        shutil.rmtree(str(tmp), ignore_errors=True)
''').lstrip()


def run_plain_full(launch, keys, python=sys.executable, extra=()):
    """FULL_DRIVER with `keys` written to stdin (then EOF); SIGTERM once the views were answered."""
    import signal
    import subprocess
    d = tempfile.mkdtemp(prefix="psg-")
    drv = Path(d) / "driver.py"
    drv.write_text(FULL_DRIVER)
    p = subprocess.Popen([python, "-B", str(drv), str(launch)] + list(extra), stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=dict(os.environ, PYTHONUNBUFFERED="1"))
    time.sleep(1.0)
    for k in keys:
        p.stdin.write((k + "\n").encode())
        p.stdin.flush()
        time.sleep(0.6)               # one line at a time: the loop selects on the fd, then reads one line
    p.stdin.close()                   # EOF: without --gui the launcher keeps running (watch only)
    time.sleep(2.5)                   # at least one more 2 s round after the EOF
    alive_after_eof = p.poll() is None
    p.send_signal(signal.SIGTERM)
    import threading
    killer = threading.Timer(30, p.kill)
    killer.start()
    try:
        out = p.stdout.read()
        p.wait()
    finally:
        killer.cancel()
        p.stdout.close()
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    return p.returncode, out.decode(errors="replace"), alive_after_eof


def normalize_full(text):
    """FULL_DRIVER output without clock times and without the [面板] lines (their place depends on timing)."""
    import re
    lines = []
    for l in text.splitlines():
        l = re.sub(r"\[\d\d:\d\d:\d\d\]", "[T]", l).rstrip()
        l = re.sub(r"\d+\.\d+ 秒", "N 秒", l)
        if l and not l.startswith("[面板]"):
            lines.append(l)
    return lines
