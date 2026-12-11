#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check, in the pinned build, the QEMU APIs the Vivian model will be built on.

The skeleton device has no behaviour yet, so this uses QEMU's own reference device
"edu" (hw/misc/edu.c, docs/specs/edu.rst), which exercises exactly these APIs:

  pci_dma_read / pci_dma_write   device-initiated DMA into guest RAM
  timer on QEMU_CLOCK_VIRTUAL    the DMA completes 100 ms of virtual time later
  msi_notify                     MSI message written through the bus-master space

Runs inside the tool container under "-accel qtest" (no guest code, virtual time only
moves on clock_step), so the outcome is deterministic. GICv2 + GICv2m is used because
its MSI frame needs no table setup: an MSI is one write that latches one SPI.
"""

import subprocess
import sys

ECAM = 0x3F000000                  # virt, highmem-ecam=off
CFG = ECAM + ((2 << 3) << 12)      # edu at 00:02.0
BAR = 0x10100000                   # edu BAR0 (1 MiB) inside the 32-bit PCI MMIO window
RAM = 0x40000000                   # start of guest RAM on virt
GICD = 0x08000000
V2M_SETSPI = 0x08020000 + 0x40     # GICv2m MSI_SETSPI_NS
INTID = 80                         # first SPI owned by virt's GICv2m frame
EDU_BUF = 0x40000                  # edu's internal DMA buffer address
MS = 1000 * 1000

failures = []


def check(what, ok):
    print(f"  {'PASS' if ok else 'FAIL'}  {what}")
    if not ok:
        failures.append(what)


class QTest:
    def __init__(self, qemu):
        self.proc = subprocess.Popen(
            [qemu, "-M", "virt,gic-version=2,highmem-ecam=off", "-cpu", "max", "-m", "64M",
             "-accel", "qtest", "-display", "none", "-nodefaults",
             "-qtest", "stdio", "-qtest-log", "none",
             "-device", "edu,addr=2,dma_mask=0xffffffffffffffff"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)

    def cmd(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        resp = self.proc.stdout.readline().split()
        if not resp or resp[0] != "OK":
            raise RuntimeError(f"{line!r} -> {' '.join(resp)!r}")
        return resp[1] if len(resp) > 1 else None

    def r(self, size, addr):
        return int(self.cmd(f"read{size} {addr:#x}"), 0)

    def w(self, size, addr, value):
        self.cmd(f"write{size} {addr:#x} {value:#x}")

    def ram_write(self, addr, data):
        self.cmd(f"write {addr:#x} {len(data):#x} 0x{data.hex()}")

    def ram_read(self, addr, size):
        return bytes.fromhex(self.cmd(f"read {addr:#x} {size:#x}")[2:])

    def step(self, ns):
        self.cmd(f"clock_step {ns}")

    def close(self):
        self.proc.stdin.close()
        self.proc.terminate()
        self.proc.wait(timeout=30)


def edu_dma(q, src, dst, count, to_ram):
    q.w("q", BAR + 0x80, src)
    q.w("q", BAR + 0x88, dst)
    q.w("q", BAR + 0x90, count)
    q.w("q", BAR + 0x98, 0x1 | (0x2 if to_ram else 0))    # run, direction


def main():
    qemu = sys.argv[1] if len(sys.argv) > 1 else "/qemu-build/install/bin/qemu-system-aarch64"
    q = QTest(qemu)
    try:
        print("setup")
        check("edu enumerates (1234:11e8)", q.r("l", CFG) == 0x11E81234)
        q.w("l", CFG + 0x10, BAR)
        q.w("w", CFG + 0x04, 0x0002)                       # memory decoding only
        check("edu identification register", q.r("l", BAR) == 0x010000ED)

        pattern = bytes(range(0x30, 0x40))
        q.ram_write(RAM + 0x1000, pattern)

        print("DMA without bus mastering")
        edu_dma(q, RAM + 0x1000, EDU_BUF, len(pattern), to_ram=False)
        q.step(100 * MS)
        edu_dma(q, EDU_BUF, RAM + 0x2000, len(pattern), to_ram=True)
        q.step(100 * MS)
        check("guest RAM untouched while Bus Master Enable is clear",
              q.ram_read(RAM + 0x2000, len(pattern)) == bytes(len(pattern)))

        print("DMA with bus mastering")
        q.w("w", CFG + 0x04, 0x0006)                       # + bus master
        edu_dma(q, RAM + 0x1000, EDU_BUF, len(pattern), to_ram=False)
        q.step(99 * MS)
        edu_dma(q, EDU_BUF, RAM + 0x3000, len(pattern), to_ram=True)   # ignored: still running
        q.step(1 * MS)                                     # 100 ms reached: pci_dma_read happens
        edu_dma(q, EDU_BUF, RAM + 0x2000, len(pattern), to_ram=True)
        q.step(99 * MS)
        check("pci_dma_write not done before the virtual-clock timer expires",
              q.ram_read(RAM + 0x2000, len(pattern)) == bytes(len(pattern)))
        q.step(1 * MS)
        check("pci_dma_read + pci_dma_write round trip through guest RAM",
              q.ram_read(RAM + 0x2000, len(pattern)) == pattern)
        check("a DMA command issued while one was running was ignored",
              q.ram_read(RAM + 0x3000, len(pattern)) == bytes(len(pattern)))

        print("MSI")
        cap = q.r("b", CFG + 0x34)
        check(f"edu MSI capability found at {cap:#x}", q.r("b", CFG + cap) == 0x05)
        q.w("l", GICD + 0xC00 + 4 * (INTID // 16), 0x2 << (2 * (INTID % 16)))   # edge-triggered
        pend_reg = GICD + 0x200 + 4 * (INTID // 32)
        pend_bit = 1 << (INTID % 32)
        q.w("l", CFG + cap + 4, V2M_SETSPI)                # message address
        q.w("l", CFG + cap + 8, 0)
        q.w("w", CFG + cap + 12, INTID)                    # message data (64-bit layout)
        q.w("l", BAR + 0x60, 0x1)                          # raise: MSI still disabled -> INTx
        check("no MSI while the capability is disabled", not q.r("l", pend_reg) & pend_bit)
        q.w("l", BAR + 0x64, 0x1)
        q.w("w", CFG + cap + 2, q.r("w", CFG + cap + 2) | 0x1)   # MSI enable
        q.w("l", BAR + 0x60, 0x1)                          # edu calls msi_notify(pdev, 0)
        check(f"msi_notify latched INTID {INTID} in the GIC through the GICv2m frame",
              bool(q.r("l", pend_reg) & pend_bit))
    finally:
        q.close()

    print("QTEST-APIS: " + ("FAIL" if failures else "PASS"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
