#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""qtestlib - drive the vivian-ep model through QEMU's qtest protocol, no guest kernel.

The test script plays the AP: it enumerates the endpoint through ECAM, assigns and
enables the BARs, enables MSI, lays out rings in guest RAM, and reads the device
transcript. Everything runs on QEMU_CLOCK_VIRTUAL, which only moves on clock_step,
so every run is deterministic.

Where it runs: inside the tool container with the QEMU build volume mounted at
/qemu-build (and stageb-qemu at /stageb). From the host, call ensure_container()
first thing in a test script: it re-executes the script in docker
(QEMU_VOLUME selects the build volume, default psl-stageb-qemu).

MSI capture: the machine is virt with GICv2 + GICv2m (the ITS needs table setup a
test cannot sensibly do). MSI address = GICv2m MSI_SETSPI_NS, data base = INTID 96,
so vector v raises INTID 96 + v = GICv2m output line 16 + v. qtest's
"irq_intercept_out <gicv2m> sysbus-irq" reports every pulse as "IRQ raise 16+v", which
gives exact per-vector delivery counts (msi_counts()). Alternative msi_mode="ram":
the MSI address points into guest RAM and msi_last() returns the last data word.

Minimal use:

    import qtestlib as ql
    ql.ensure_container(__file__)
    with ql.VivianQTest(transcript="/stageb/out/x.transcript") as q:
        q.enumerate(); q.assign_bars(); q.enable(mem=True, bme=True)
        q.msi_enable(mme=5, mask=0xffffffff)
        print(q.hook("msi-test 3"), q.msi_counts())
        q.clock_step(10 * ql.MS)
        print(q.events(stream="pci", event="msi"))
"""

import json
import os
import socket
import subprocess
import sys
import time

DEFAULT_QEMU = "/qemu-build/install/bin/qemu-system-aarch64"
MS = 1000 * 1000
US = 1000

ECAM = 0x3F000000                       # virt, highmem-ecam=off
RAM_BASE = 0x40000000                   # virt guest RAM
PCI_MMIO_LO = 0x10000000                # 32-bit PCI MMIO window (to 0x3efeffff)
PCI_MMIO_HI = 0x8000000000              # 64-bit window (topology 0 BAR range)
V2M_BASE = 0x08020000
V2M_SETSPI = V2M_BASE + 0x40
V2M_FIRST_INTID = 80                    # virt: GICv2m SPIs 48.. -> INTID 80..143
MSI_DATA_BASE = 96                      # aligned to 32: vectors 0..31 -> INTID 96..127
GICD = 0x08000000

VENDOR, DEVICE = 0x1E93, 0x100B
IATU_BASE, IATU_STRIDE, IATU_IB = 0x5000, 0x200, 0x100
IATU_REF = [                            # device-spec 3.3: (bar, bar offset, V target, size)
    (2, 0x0000, 0x40000000, 0x1000), (2, 0x1000, 0x40613000, 0x1000),
    (2, 0x2000, 0x40800000, 0x1000), (2, 0x3000, 0x40801000, 0x1000),
    (4, 0x000000, 0x201C00000, 0x200000), (4, 0x200000, 0x20400000, 0x20000),
    (4, 0x220000, 0x27FC00000, 0x200000), (4, 0x420000, 0x40208000, 0x1000),
    (4, 0x421000, 0x20C421000, 0x7BDF000),
]
MBOX_SEND, MBOX_DR0 = 0x20, 0x24
PLC_BAR2_OFF = {1: 0x0000, 2: 0x1000, 3: 0x2000, 5: 0x3000}   # SCP, A55, SH0, SH1
V_RSC_A55 = 0x212500000                 # resource table (BAR4+0x6500000)
V_LQ_TABLE = 0x213C00000                # COPRO LiteQueue table (BAR4+0x7c00000)
PM_CAP, MSI_CAP, EXP_CAP = 0x40, 0x50, 0x70
BAR_SIZES = {0: 64 << 10, 2: 16 << 10, 4: 128 << 20}
SUFFIX = {1: "b", 2: "w", 4: "l", 8: "q"}


class QTestError(RuntimeError):
    pass


def ensure_container(script, *extra_mounts):
    """Re-run `script` (with the same argv) inside the tool container if needed."""
    if os.path.exists("/qemu-build/install/bin") and os.path.isdir("/stageb"):
        return
    here = os.path.dirname(os.path.abspath(__file__))
    stageb = os.path.dirname(os.path.dirname(here))
    rel = os.path.relpath(os.path.abspath(script), stageb)
    if rel.startswith(".."):
        raise SystemExit(f"{script} must live below {stageb}")
    if "docker" not in (os.environ.get("PSL_STAGEB_RUNNER"), os.environ.get("PSL_BUILD_BACKEND")):
        # M5.8: no Docker locally unless asked for (stages/stageB/env.sh); the native runner does the same run
        sys.stderr.write(
            f"{os.path.basename(script)}: runs in the psl-stageb-base container against the QEMU of a Docker volume;\n"
            "locally Docker is no longer used by default (M5.8). Without Docker, against the native build\n"
            "out/macos/qemu-system-aarch64 (qemu/build-qemu-macos.py):\n"
            "  python3 qemu/test/run-native.py <log prefix> --only <test names>   (names from tests= in qemu/test/run-all.sh,\n"
            "  e.g. --only skel,iatu)\n"
            f"With Docker as before: PSL_STAGEB_RUNNER=docker python3 {rel} ...\n")
        raise SystemExit(2)
    vol = os.environ.get("QEMU_VOLUME", "psl-stageb-qemu")
    if not (vol == "psl-stageb-qemu" or vol.startswith("psl-stageb-qemu-")):
        raise SystemExit(f"QEMU_VOLUME must be psl-stageb-qemu[-*], got {vol}")
    timeout = os.environ.get("QTEST_TIMEOUT", "600")
    args = " ".join("'" + a.replace("'", "'\\''") + "'" for a in sys.argv[1:])
    mounts = " ".join(f"-v {m}" for m in extra_mounts)
    cmd = (f"source '{stageb}/env.sh'; drun --init -v {vol}:/qemu-build:ro {mounts} -- "
           f"timeout -k 10 {timeout} python3 -u /stageb/{rel} {args}")
    os.execvp("bash", ["bash", "-c", cmd])


def parse_line(line):
    """Parse one transcript v2 line into a dict (None for comments/blank lines).

    Event:  {'seq', 'cls', 'stream', 'event', 'kv': {k: v}, 'args': [...], 'ns'}
    Access: {'seq', 'cls': 'A', 'stream', 'event': 'R'|'W', 'space', 'off', 'size',
             'value', 'kv' (sym/val), 'count', 'ns'}
    """
    line = line.rstrip("\n")
    if not line or line.startswith("#"):
        return None
    tok = line.split(" ")
    ns = None
    if tok[-1].startswith("@"):
        ns = int(tok.pop()[1:])
    d = {"seq": int(tok[0]), "cls": tok[1], "stream": tok[2], "event": tok[3],
         "kv": {}, "args": [], "ns": ns, "raw": line}
    rest = tok[4:]
    if d["cls"] == "A":
        space, off = rest[0].split("+", 1)
        d.update(space=space, off=int(off, 16), size=int(rest[1]),
                 value=int(rest[2], 16), count=1)
        rest = rest[3:]
    for t in rest:
        if d["cls"] == "A" and t.startswith("x") and t[1:].isdigit():
            d["count"] = int(t[1:])
        elif "=" in t:
            k, v = t.split("=", 1)
            d["kv"][k] = v
        else:
            d["args"].append(t)
    return d


class VivianQTest:
    """One QEMU process running vivian-ep under -accel qtest."""

    def __init__(self, transcript=None, props=None, addr=2, qemu=DEFAULT_QEMU,
                 msi_mode="v2m", ram_mb=256, extra_args=(), trace_cmds=False,
                 device_id="vivian"):
        self.addr = addr
        self.cfg_base = ECAM + ((addr << 3) << 12)
        self.transcript = transcript
        self.msi_mode = msi_mode
        self.trace_cmds = trace_cmds
        self.device_id = device_id
        self.irq_raises = {}            # intercepted line -> raise count
        self._now = 0
        self.bars = {}
        self._ram_next = RAM_BASE + (16 << 20)
        self._ram_end = RAM_BASE + (ram_mb << 20)
        self.msi_ram_addr = None
        if transcript:
            try:
                os.unlink(transcript)
            except FileNotFoundError:
                pass
        dev = [f"vivian-ep,id={device_id},addr={addr:#x}"]
        if transcript:
            dev.append(f"transcript={transcript}")
        for k, v in (props or {}).items():
            if isinstance(v, bool):
                v = "on" if v else "off"
            dev.append(f"{k}={v}")
        self.qmp_path = f"/tmp/qtestlib-{os.getpid()}-{id(self):x}.qmp"
        argv = [qemu, "-M", "virt,gic-version=2,highmem-ecam=off", "-cpu", "max",
                "-m", f"{ram_mb}M", "-accel", "qtest", "-display", "none",
                "-nodefaults", "-qtest", "stdio", "-qtest-log", "none",
                "-qmp", f"unix:{self.qmp_path},server=on,wait=off",
                "-device", ",".join(dev), *extra_args]
        self.argv = argv
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, bufsize=1)
        self._qmp = None
        self._qmp_buf = b""
        self._qmp_connect()
        if msi_mode == "v2m":
            path = self.find_type("arm-gicv2m")
            self.cmd(f"irq_intercept_out {path} sysbus-irq")

    # ------------------------------------------------------------ lifecycle
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.proc.poll() is None:
            try:
                if self._qmp:
                    self.qmp("quit")
            except Exception:
                pass
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if self._qmp:
            self._qmp.close()
            self._qmp = None
        try:
            os.unlink(self.qmp_path)
        except FileNotFoundError:
            pass

    # ---------------------------------------------------------------- qtest
    def cmd(self, line):
        """Send one qtest command, return the text after OK (or None)."""
        if self.trace_cmds:
            print(f"    qtest> {line}")
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        while True:
            resp = self.proc.stdout.readline()
            if not resp:
                raise QTestError(f"QEMU exited (rc={self.proc.poll()}) while handling {line!r}")
            words = resp.split()
            if words and words[0] == "IRQ":
                if words[1] == "raise":
                    n = int(words[2])
                    self.irq_raises[n] = self.irq_raises.get(n, 0) + 1
                continue
            if not words or words[0] != "OK":
                raise QTestError(f"{line!r} -> {resp.strip()!r}")
            return " ".join(words[1:]) if len(words) > 1 else None

    def read(self, size, addr):
        return int(self.cmd(f"read{SUFFIX[size]} {addr:#x}"), 0)

    def write(self, size, addr, value):
        self.cmd(f"write{SUFFIX[size]} {addr:#x} {value:#x}")

    def readb(self, a): return self.read(1, a)
    def readw(self, a): return self.read(2, a)
    def readl(self, a): return self.read(4, a)
    def readq(self, a): return self.read(8, a)
    def writeb(self, a, v): self.write(1, a, v)
    def writew(self, a, v): self.write(2, a, v)
    def writel(self, a, v): self.write(4, a, v)
    def writeq(self, a, v): self.write(8, a, v)

    def memread(self, addr, size):
        return bytes.fromhex(self.cmd(f"read {addr:#x} {size:#x}")[2:])

    def memwrite(self, addr, data):
        if data:
            self.cmd(f"write {addr:#x} {len(data):#x} 0x{bytes(data).hex()}")

    def memset(self, addr, size, byte=0):
        self.cmd(f"memset {addr:#x} {size:#x} {byte:#x}")

    def sync(self):
        """No-op qtest round trip: collects IRQ messages QEMU emitted meanwhile (e.g.
        MSIs raised while handling a QMP command such as hook())."""
        self.cmd("endianness")

    def clock_step(self, ns=None):
        """Advance QEMU_CLOCK_VIRTUAL by ns > 0 (None: to the next timer deadline).
        Returns the new virtual time in ns."""
        if ns is not None and int(ns) <= 0:
            return self._now
        self._now = int(self.cmd("clock_step" + ("" if ns is None else f" {int(ns)}")))
        return self._now

    def clock_set(self, ns):
        """Advance QEMU_CLOCK_VIRTUAL to absolute time ns (>= now)."""
        if int(ns) <= self._now:
            return self._now
        self._now = int(self.cmd(f"clock_set {int(ns)}"))
        return self._now

    def now(self):
        """Current virtual time (only clock_step/clock_set move it under qtest)."""
        return self._now

    # ----------------------------------------------------------------- QMP
    def _qmp_connect(self):
        deadline = time.time() + 30
        while True:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(self.qmp_path)
                break
            except (FileNotFoundError, ConnectionRefusedError):
                s.close()
                if self.proc.poll() is not None or time.time() > deadline:
                    raise QTestError(f"QMP socket did not appear (rc={self.proc.poll()})")
                time.sleep(0.05)
        self._qmp = s
        self._qmp_recv()                    # greeting
        self.qmp("qmp_capabilities")

    def _qmp_recv(self):
        while True:
            while b"\n" not in self._qmp_buf:
                chunk = self._qmp.recv(65536)
                if not chunk:
                    raise QTestError("QMP connection closed")
                self._qmp_buf += chunk
            line, self._qmp_buf = self._qmp_buf.split(b"\n", 1)
            if not line.strip():
                continue
            msg = json.loads(line)
            if "event" in msg:
                continue
            return msg

    def qmp(self, command, **arguments):
        req = {"execute": command}
        if arguments:
            req["arguments"] = arguments
        self._qmp.sendall((json.dumps(req) + "\n").encode())
        if command == "quit":
            return None
        msg = self._qmp_recv()
        if "error" in msg:
            raise QTestError(f"QMP {command}: {msg['error']}")
        return msg.get("return")

    def find_type(self, typename, root="/machine"):
        """QOM path of the first object of type `typename` below root (breadth first)."""
        todo = [root]
        while todo:
            path = todo.pop(0)
            for child in self.qmp("qom-list", path=path):
                t = child["type"]
                if not t.startswith("child<"):
                    continue
                cpath = f"{path}/{child['name']}" if path != "/" else f"/{child['name']}"
                if t[6:-1] == typename:
                    return cpath
                todo.append(cpath)
        raise QTestError(f"no {typename} below {root}")

    def device_path(self):
        return f"/machine/peripheral/{self.device_id}"

    def hook(self, line):
        """Run a test-hook command through the QMP 'hook' property; return the reply.

        Deferred commands (e.g. "call") complete later: step the clock and use
        hook_reply() to read the latest completed reply.
        """
        self.qmp("qom-set", path=self.device_path(), property="hook", value=line)
        self.sync()
        return self.hook_reply()

    def hook_reply(self):
        return self.qmp("qom-get", path=self.device_path(), property="hook")

    # --------------------------------------------------------- config space
    def cfg_read(self, off, size=4):
        return self.read(size, self.cfg_base + off)

    def cfg_write(self, off, size, value):
        self.write(size, self.cfg_base + off, value)

    def capabilities(self):
        caps, ptr = {}, self.cfg_read(0x34, 1)
        while ptr:
            cap_id = self.cfg_read(ptr, 1)
            caps[cap_id] = ptr
            ptr = self.cfg_read(ptr + 1, 1)
        return caps

    def enumerate(self):
        """Read identity and capability chain; returns a dict (raises if not vivian-ep)."""
        info = {
            "vendor": self.cfg_read(0x00, 2), "device": self.cfg_read(0x02, 2),
            "class": self.cfg_read(0x08, 4) >> 8, "rev": self.cfg_read(0x08, 1),
            "subsys_vendor": self.cfg_read(0x2C, 2), "subsys": self.cfg_read(0x2E, 2),
            "int_pin": self.cfg_read(0x3D, 1), "caps": self.capabilities(),
            "msi_ctrl": self.cfg_read(MSI_CAP + 2, 2),
        }
        if (info["vendor"], info["device"]) != (VENDOR, DEVICE):
            raise QTestError(f"not vivian-ep at 00:{self.addr:02x}.0: {info}")
        return info

    def assign_bars(self, high=False):
        """Size and program BAR0/2/4 (32-bit window, or 64-bit window at 0x80_0000_0000)."""
        base = PCI_MMIO_HI if high else PCI_MMIO_LO
        layout = {0: base, 2: base + 0x10000, 4: base + 0x8000000}
        for bar, addr in layout.items():
            reg = 0x10 + 4 * bar
            self.cfg_write(reg, 4, 0xFFFFFFFF)
            low = self.cfg_read(reg, 4)
            size = 0x100000000 - (low & ~0xF)
            if size != BAR_SIZES[bar] or (low & 0x7) != 0x4:
                raise QTestError(f"BAR{bar}: sizing read {low:#x}")
            self.cfg_write(reg + 4, 4, 0xFFFFFFFF)
            self.cfg_write(reg, 4, addr & 0xFFFFFFFF)
            self.cfg_write(reg + 4, 4, addr >> 32)
        self.bars = dict(layout)
        return self.bars

    def enable(self, mem=True, bme=True):
        cmd = self.cfg_read(0x04, 2) & ~0x6
        self.cfg_write(0x04, 2, cmd | (0x2 if mem else 0) | (0x4 if bme else 0))

    def bar(self, n):
        return self.bars[n]

    # ------------------------------------------------------------------ MSI
    def msi_enable(self, mme=5, mask=0, enable=True):
        """Program address/data, per-vector mask, MME, then the enable bit."""
        if self.msi_mode == "v2m":
            addr, data = V2M_SETSPI, MSI_DATA_BASE
        else:
            if self.msi_ram_addr is None:
                self.msi_ram_addr = self.alloc(64)
            addr, data = self.msi_ram_addr, 0x100
        self.cfg_write(MSI_CAP + 0x04, 4, addr & 0xFFFFFFFF)
        self.cfg_write(MSI_CAP + 0x08, 4, addr >> 32)
        self.cfg_write(MSI_CAP + 0x0C, 2, data)
        self.cfg_write(MSI_CAP + 0x10, 4, mask)
        ctrl = self.cfg_read(MSI_CAP + 2, 2) & ~0x71
        self.cfg_write(MSI_CAP + 2, 2, ctrl | (mme << 4) | (1 if enable else 0))

    def msi_disable(self):
        self.cfg_write(MSI_CAP + 2, 2, self.cfg_read(MSI_CAP + 2, 2) & ~0x1)

    def msi_set_mask(self, mask):
        self.cfg_write(MSI_CAP + 0x10, 4, mask)

    def msi_mask(self, vector, masked=True):
        m = self.cfg_read(MSI_CAP + 0x10, 4)
        self.msi_set_mask(m | (1 << vector) if masked else m & ~(1 << vector))

    def msi_qemu_pending(self):
        """QEMU's own MSI pending register (must stay 0: the model latches itself)."""
        return self.cfg_read(MSI_CAP + 0x14, 4)

    def msi_counts(self):
        """{vector: deliveries} seen since start / msi_clear() (v2m mode)."""
        self.sync()
        first = MSI_DATA_BASE - V2M_FIRST_INTID
        return {n - first: c for n, c in sorted(self.irq_raises.items())
                if first <= n < first + 32}

    def msi_clear(self):
        self.irq_raises.clear()

    def msi_last(self):
        """ram mode: last MSI data word written (0 if none since msi_ram_reset)."""
        return int.from_bytes(self.memread(self.msi_ram_addr, 4), "little")

    def msi_ram_reset(self):
        self.memset(self.msi_ram_addr, 4, 0)

    # ------------------------------------------------------------ guest RAM
    def alloc(self, size, align=4096, zero=True):
        """Bump allocator in guest RAM (from RAM base + 16 MiB). Returns the address."""
        addr = (self._ram_next + align - 1) & ~(align - 1)
        if addr + size > self._ram_end:
            raise QTestError("guest RAM allocator exhausted")
        self._ram_next = addr + size
        if zero:
            self.memset(addr, size, 0)
        return addr

    # ------------------------------------------- AP-side protocol helpers
    def iatu_program_reference(self, regions=None):
        """Program the 9 reference inbound windows (device-spec 3.3) through BAR0 like the
        clean-room driver (driver-plan 3 step 3): BASE, TARGET, CTRL1 bit13, LIMIT /
        UPPER_LIMIT, then CTRL2 = EN (address match). Requires assign_bars()+enable()."""
        for i, (bar, off, target, size) in enumerate(IATU_REF):
            if regions is not None and i not in regions:
                continue
            ib = self.bar(0) + IATU_BASE + i * IATU_STRIDE + IATU_IB
            base = self.bar(bar) + off
            limit = base + size - 1
            self.writel(ib + 0x08, base & 0xFFFFFFFF)
            self.writel(ib + 0x0C, base >> 32)
            self.writel(ib + 0x14, target & 0xFFFFFFFF)
            self.writel(ib + 0x18, target >> 32)
            self.writel(ib + 0x00, 1 << 13)                 # TYPE MEM, INCREASE_REGION_SIZE
            self.writel(ib + 0x10, limit & 0xFFFFFFFF)
            self.writel(ib + 0x20, limit >> 32)
            self.writel(ib + 0x04, 1 << 31)                 # REGION_EN, address match

    def bar_of_v(self, va):
        """AP address of Vivian address va through the reference windows (None if none)."""
        for bar, off, target, size in IATU_REF:
            if target <= va < target + size:
                return self.bar(bar) + off + (va - target)
        return None

    @staticmethod
    def mbox_reg(dom, chan, reg):
        """(bar, offset) of a PL320 register: reg = 'SEND' or 'DR0'..'DR6' (device-spec 5)."""
        off = MBOX_SEND if reg == "SEND" else MBOX_DR0 + 4 * int(reg[2:])
        if dom == 4:
            return 0, 0x8000 + chan * 0x40 + off
        return 2, PLC_BAR2_OFF[dom] + chan * 0x40 + off

    def mbox_addr(self, dom, chan, reg):
        bar, off = self.mbox_reg(dom, chan, reg)
        return self.bar(bar) + off

    def ipc_ringbuf_init(self, addr=None):
        """Allocate (if addr is None) and initialise the 0xc000 memory-mode buffer the way
        the AP does (device-spec 6.2): 6 rings, n=254, esz=32, r=w=0. Returns the address."""
        if addr is None:
            addr = self.alloc(0xC000, align=0x1000)
        self.memset(addr, 0xC000, 0)
        for k in range(6):
            ring = addr + k * 0x2000
            self.writel(ring + 0x04, 254)
            self.writel(ring + 0x08, 32)
        return addr

    @staticmethod
    def ring_of(k):
        """Offset of memory-mode ring k (1..6) in the buffer: 1=(2,0) 2=(4,0) 3=(2,1)
        4=(4,1) 5=(2,2) 6=(4,2)."""
        return (k - 1) * 0x2000

    @staticmethod
    def vring_layout(num=0x200, align=0x10):
        """Legacy split ring offsets (device-spec 9.1): dict(desc, avail, used, size)."""
        avail = 16 * num
        used = (avail + 6 + 2 * num + align - 1) & ~(align - 1)
        return {"desc": 0, "avail": avail, "used": used, "size": used + 6 + 8 * num}

    # ---------------------------------------------------------- transcript
    def flush(self):
        """Make a pending coalesced read line appear (runs hook "echo", 2 extra lines)."""
        self.hook("echo")

    def transcript_lines(self):
        """All transcript lines (header removed). A read is written only when the next
        different line is logged (coalescing, transcript-coalesce=on): call flush() (or
        set the property off) before looking for the last read."""
        if not self.transcript:
            return []
        with open(self.transcript, encoding="utf-8") as f:
            return [l.rstrip("\n") for l in f if l.strip() and not l.startswith("#")]

    def events(self, cls=None, stream=None, event=None, **kv):
        """Parsed transcript lines filtered by class/stream/event and key=value."""
        out = []
        for line in self.transcript_lines():
            d = parse_line(line)
            if d is None:
                continue
            if cls and d["cls"] != cls:
                continue
            if stream and d["stream"] != stream:
                continue
            if event and d["event"] != event:
                continue
            if any(d["kv"].get(k) != str(v) for k, v in kv.items()):
                continue
            out.append(d)
        return out

    def wait_for(self, pred, step_ns=MS, max_ns=10_000 * MS):
        """Step the virtual clock until pred(self) is true; returns the elapsed ns."""
        t = 0
        while not pred(self):
            if t >= max_ns:
                raise QTestError(f"condition not met within {max_ns} ns")
            self.clock_step(step_ns)
            t += step_ns
        return t


class Checker:
    """Tiny PASS/FAIL collector for test scripts."""

    def __init__(self):
        self.failures = []
        self.count = 0

    def __call__(self, what, ok, detail=""):
        self.count += 1
        print(f"  {'PASS' if ok else 'FAIL'}  {what}" + (f"  [{detail}]" if detail and not ok else ""))
        if not ok:
            self.failures.append(what)
        return ok

    def summary(self, name):
        print(f"{name}: {self.count - len(self.failures)}/{self.count} checks passed")
        print(f"{name}: " + ("FAIL" if self.failures else "PASS"))
        return 1 if self.failures else 0
