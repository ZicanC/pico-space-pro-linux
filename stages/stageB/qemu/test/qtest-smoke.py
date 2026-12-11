#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Kernel-free check of the vivian-ep skeleton through QEMU's qtest protocol.

Runs inside the tool container (started by smoke-test.sh). QEMU is started with
"-accel qtest": no guest code runs, this script plays the guest. It enumerates the
device through ECAM, sizes and programs the BARs like firmware would, touches the
BARs and finally compares the transcript with the exact text those accesses must
produce. The whole sequence is run twice to show the transcript is reproducible.
"""

import argparse
import hashlib
import pathlib
import subprocess
import sys

ECAM = 0x3F000000                 # virt machine, highmem-ecam=off
CFG = ECAM + ((1 << 3) << 12)     # bus 0, device 1 (addr=1 below), function 0
BARS = {                          # bar index -> (size, address we program)
    0: (64 << 10, 0x10000000),    # all inside virt's 32-bit PCI MMIO window
    2: (16 << 10, 0x10010000),
    4: (128 << 20, 0x18000000),
}
SUFFIX = {1: "b", 2: "w", 4: "l", 8: "q"}
HEADER = ("# vivian-ep transcript v1: "
          "<seq> R|W <region> <offset> <size> <value> | <seq> E <event>")


class Guest:
    """Talks the qtest protocol and predicts the transcript line of every access."""

    def __init__(self, qemu, transcript):
        self.expected = [HEADER, "0 E reset"]
        self.failures = []
        self.proc = subprocess.Popen(
            [qemu, "-M", "virt,gic-version=3,highmem-ecam=off", "-cpu", "max",
             "-accel", "qtest", "-display", "none", "-nodefaults",
             "-qtest", "stdio", "-qtest-log", "none",
             "-device", f"vivian-ep,addr=1,transcript={transcript}"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)

    def _cmd(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        while True:
            resp = self.proc.stdout.readline()
            if not resp:
                raise RuntimeError(f"QEMU exited while handling {line!r}")
            resp = resp.split()
            if resp and resp[0] == "IRQ":
                continue
            if not resp or resp[0] != "OK":
                raise RuntimeError(f"{line!r} -> {' '.join(resp)!r}")
            return int(resp[1], 0) if len(resp) > 1 else None

    def _log(self, op, region, offset, size, value):
        seq = len(self.expected) - 1
        self.expected.append(
            f"{seq} {op} {region} 0x{offset:08x} {size} 0x{value:0{size * 2}x}")

    def read(self, region, base, offset, size, want=None):
        value = self._cmd(f"read{SUFFIX[size]} {base + offset:#x}")
        self._log("R", region, offset, size, value)
        ok = want is None or value == want
        print(f"  R {region}+{offset:#x}/{size} = {value:#x}"
              + ("" if want is None else f" (want {want:#x}) {'ok' if ok else 'MISMATCH'}"))
        if not ok:
            self.failures.append(f"{region}+{offset:#x}: got {value:#x}, want {want:#x}")
        return value

    def write(self, region, base, offset, size, value):
        self._cmd(f"write{SUFFIX[size]} {base + offset:#x} {value:#x}")
        self._log("W", region, offset, size, value)
        print(f"  W {region}+{offset:#x}/{size} = {value:#x}")

    def cfg_read(self, offset, size, want=None):
        return self.read("cfg", CFG, offset, size, want)

    def cfg_write(self, offset, size, value):
        self.write("cfg", CFG, offset, size, value)

    def close(self):
        self.proc.stdin.close()
        self.proc.terminate()
        self.proc.wait(timeout=30)


def scenario(g):
    print("identity")
    g.cfg_read(0x00, 2, 0x1E93)
    g.cfg_read(0x02, 2, 0x100B)
    g.cfg_read(0x08, 4, 0x0B400000)       # class 0x0b40 (co-processor), prog-if 0, rev 0
    g.cfg_read(0x0E, 1, 0x00)             # header type 0, single function

    print("capability chain")
    g.cfg_read(0x34, 1, 0x40)
    g.cfg_read(0x40, 2, 0x5001)           # PM, next = 0x50
    g.cfg_read(0x50, 2, 0x7005)           # MSI, next = 0x70
    g.cfg_read(0x52, 2, 0x018A)           # 32 vectors, 64-bit, per-vector masking, disabled
    g.cfg_read(0x70, 2, 0x0010)           # PCI Express, end of chain
    g.cfg_read(0x72, 2, 0x0092)           # v2, root complex integrated endpoint (on pcie.0)

    print("BAR sizing and assignment")
    for bar, (size, addr) in BARS.items():
        reg = 0x10 + 4 * bar
        g.cfg_write(reg, 4, 0xFFFFFFFF)
        g.cfg_read(reg, 4, (0x100000000 - size) | 0x4)   # 64-bit, non-prefetchable memory
        g.cfg_write(reg + 4, 4, 0xFFFFFFFF)
        g.cfg_read(reg + 4, 4, 0xFFFFFFFF)
        g.cfg_write(reg, 4, addr)
        g.cfg_write(reg + 4, 4, 0)
    for reg in (0x14, 0x1C, 0x24):                       # odd slots are upper halves
        g.cfg_read(reg, 4, 0)
    g.cfg_write(0x04, 2, 0x0002)                         # memory space enable
    g.cfg_read(0x04, 2, 0x0002)

    print("BAR accesses, every width")
    b0, b2, b4 = BARS[0][1], BARS[2][1], BARS[4][1]
    g.read("bar0", b0, 0x0000, 4, 0)
    g.read("bar0", b0, 0x0700, 2, 0)
    g.write("bar0", b0, 0x8024, 4, 0x00000A55)
    g.read("bar0", b0, 0x8020, 4, 0)
    g.read("bar0", b0, 0xFFFC, 4, 0)
    g.write("bar2", b2, 0x1020, 4, 0x00000001)
    g.read("bar2", b2, 0x3FFF, 1, 0)
    g.write("bar4", b4, 0x6500170, 1, 0x07)
    g.write("bar4", b4, 0x7C00040, 8, 0x1122334455667788)
    g.read("bar4", b4, 0x7FFFFF8, 8, 0)
    g.write("bar4", b4, 0x0000002, 2, 0xBEEF)


def run_once(qemu, transcript):
    path = pathlib.Path(transcript)
    path.unlink(missing_ok=True)
    g = Guest(qemu, transcript)
    try:
        scenario(g)
    finally:
        g.close()
    actual = path.read_text().splitlines()
    if actual != g.expected:
        g.failures.append("transcript differs from the predicted text")
        for i, (a, e) in enumerate(zip(actual + [None] * len(g.expected),
                                       g.expected + [None] * len(actual))):
            if a != e:
                print(f"  first difference at line {i + 1}:\n    actual:   {a}\n    expected: {e}")
                break
    return g.failures, hashlib.sha256(path.read_bytes()).hexdigest(), len(actual)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--qemu", default="/qemu-build/install/bin/qemu-system-aarch64")
    ap.add_argument("--transcript", required=True)
    args = ap.parse_args()

    failures = []
    digests = []
    for n in (1, 2):
        print(f"== run {n}")
        f, digest, lines = run_once(args.qemu, args.transcript)
        print(f"== run {n}: {lines} transcript lines, sha256 {digest}, {len(f)} failure(s)")
        failures += f
        digests.append(digest)
    if digests[0] != digests[1]:
        failures.append("transcript differs between two identical runs")

    for f in failures:
        print(f"FAIL: {f}")
    print("QTEST-SMOKE: " + ("FAIL" if failures else "PASS"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
