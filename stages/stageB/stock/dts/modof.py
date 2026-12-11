#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""modof.py [--json OUT] MODULE.ko... - which device-tree properties does a module ask for?

For every call from a module into a firmware-node / device-tree / GPIO / pinctrl lookup API,
print the calling function, the callee and the string literals that sit in the argument
registers x1/x2 at the call (property name, con_id, state name, compatible ...).

Method: llvm-objdump -d -r; string literals are found through the ADRP/ADD relocation pair
against .rodata* (+ addend), tracked per register inside a function (moves are followed,
x0-x18 are forgotten after every call).  There is no control-flow analysis, so a value that
reaches a call only on another path can be missed or misattributed; calls without a string
argument are still listed.  Prints no disassembly, only symbol names and literals.
"""
import json
import os
import re
import shutil
import struct
import subprocess
import sys

CALLEE_RE = re.compile(
    r"^(__of_|of_|fwnode_|device_property_|devm_gpiod_|gpiod_get|devm_of_|devm_fwnode_|"
    r"pinctrl_lookup_state|platform_get_(irq|resource)_byname|extcon_get_edev_by_phandle|"
    r"devm_regulator_get|regulator_get|devm_clk_get|clk_get$|irq_of_parse_and_map|"
    r"devm_pinctrl_get|pinctrl_select_state|gpio_to_desc|devm_gpio_request|gpio_request)")
# callees whose 2nd argument (x1) is not a name and whose 3rd (x2) is
X2_NAME = {"of_find_compatible_node", "of_reserved_mem_device_init_by_name", "platform_get_resource_byname"}
OBJDUMP = next((p for p in ("llvm-objdump-19", "llvm-objdump") if shutil.which(p)), None)


class Elf:
    def __init__(self, path):
        self.d = open(path, "rb").read()
        d = self.d
        shoff, = struct.unpack_from("<Q", d, 0x28)
        n, ix = struct.unpack_from("<HH", d, 0x3C)
        secs = [struct.unpack_from("<IIQQQQIIQQ", d, shoff + i * 64) for i in range(n)]
        so = secs[ix][4]
        name = lambda o: d[so + o:d.index(b"\0", so + o)].decode()
        self.sec = {name(s[0]): s for s in secs}

    def cstr(self, secname, off):
        s = self.sec.get(secname)
        if not s or off >= s[5]:
            return None
        p = s[4] + off
        e = self.d.index(b"\0", p)
        try:
            t = self.d[p:e].decode()
        except UnicodeDecodeError:
            return None
        return t if t and all(0x20 <= ord(c) < 0x7f for c in t) else None


def scan(path):
    elf = Elf(path)
    out = subprocess.run([OBJDUMP, "-d", "-r", "--no-show-raw-insn", path],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    calls = []
    func = None
    regs = {}
    last_insn = None  # (mnemonic, operands)
    clobber = False   # a call was seen: forget x0-x18 before the next instruction
    for line in out:
        m = re.match(r"^[0-9a-f]+ <(.+)>:$", line)
        if m:
            func, regs, last_insn, clobber = m.group(1), {}, None, False
            continue
        m = re.search(r"R_AARCH64_(\w+)\s+(\S+)", line)
        if m:
            kind, tgt = m.groups()
            if last_insn is None:
                continue
            mnem, ops = last_insn
            if kind.startswith("ADD_ABS_LO12") and mnem == "add":
                mm = re.match(r"(\.rodata[\w.]*)(?:\+0x([0-9a-f]+))?$", tgt)
                dst = ops.split(",")[0].strip()
                if mm:
                    s = elf.cstr(mm.group(1), int(mm.group(2) or "0", 16))
                    regs[dst] = s
                else:
                    regs.pop(dst, None)
            elif kind in ("CALL26", "JUMP26") and mnem in ("bl", "b"):
                callee = re.sub(r"\+0x[0-9a-f]+$", "", tgt)
                if CALLEE_RE.match(callee):
                    a1, a2 = regs.get("x1"), regs.get("x2")
                    name = a2 if callee in X2_NAME else a1
                    calls.append({"function": func, "callee": callee, "name": name,
                                  "x1": a1, "x2": a2})
            continue
        m = re.match(r"^\s+[0-9a-f]+:\s+(\S+)\s*(.*)$", line)
        if not m:
            continue
        mnem, ops = m.group(1), m.group(2).split("//")[0].strip()
        last_insn = (mnem, ops)
        if clobber:
            for r in ["x%d" % i for i in range(19)]:
                regs.pop(r, None)
            clobber = False
        if mnem == "mov":
            parts = [p.strip() for p in ops.split(",")]
            if len(parts) == 2 and re.fullmatch(r"x\d+", parts[0]):
                if re.fullmatch(r"x\d+", parts[1]) and parts[1] in regs:
                    regs[parts[0]] = regs[parts[1]]
                else:
                    regs.pop(parts[0], None)
        elif mnem == "adrp":
            pass  # the ADD with the LO12 relocation carries the string
        elif mnem in ("bl", "blr"):
            clobber = True  # the CALL26 relocation line still has to see the arguments
        else:
            dst = ops.split(",")[0].strip() if ops else ""
            if re.fullmatch(r"[xw]\d+", dst):
                regs.pop("x" + dst[1:], None)
    return calls


def main():
    args = sys.argv[1:]
    jout = None
    if args[:1] == ["--json"]:
        jout, args = args[1], args[2:]
    if not args or OBJDUMP is None:
        sys.exit(__doc__ if args or OBJDUMP else "llvm-objdump not found")
    res = {}
    for p in args:
        mod = os.path.basename(p)[:-3]
        res[mod] = scan(p)
        seen = set()
        print("## %s" % mod)
        for c in res[mod]:
            key = (c["function"], c["callee"], c["name"], c["x2"])
            if key in seen:
                continue
            seen.add(key)
            extra = ""
            if c["callee"] not in X2_NAME and c["x2"]:
                extra = '  (x2 "%s")' % c["x2"]
            print("  %-34s %-40s %s%s" % (c["function"], c["callee"],
                                          '"%s"' % c["name"] if c["name"] else "-", extra))
        if not res[mod]:
            print("  (no lookup calls)")
    if jout:
        with open(jout, "w") as f:
            json.dump(res, f, indent=1)


if __name__ == "__main__":
    main()
