#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Header sweep: find every type whose layout differs between our module build environment
and the stock kernel.

For each kernel header (one translation unit per header) this compiles
    #include <linux/kernel.h>
    #include <HEADER>
with the exact compiler flags kbuild uses for external modules (taken from a .cmd file of a
module built earlier) plus -fno-eliminate-unused-debug-types, converts the DWARF to BTF
(pahole -J --btf_encode_detached) and compares every named struct/union/enum/typedef with
the BTF of the stock kernel (see btf_diff.py).  Headers that do not compile on their own are
skipped and counted.

  abi_sweep.py --stock-btf STOCK.btf --src SRC --objtree O --cmd-file .x.o.cmd \
               --report OUT.txt [--known FILE] [--jobs N] [--headers-from FILE | GLOB ...]

GLOBs are relative to SRC (default: a broad set of public include directories plus a few
private headers that out-of-tree bus/transport drivers tend to need).
"""
import argparse
import glob
import multiprocessing
import os
import shlex
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import btf_diff  # noqa: E402

DEFAULT_GLOBS = [
    "include/linux/*.h", "include/linux/*/*.h", "include/linux/*/*/*.h",
    "include/net/*.h", "include/net/*/*.h",
    "include/media/*.h", "include/drm/*.h", "include/drm/*/*.h",
    "include/sound/*.h", "include/soc/*/*.h", "include/scsi/*.h", "include/ufs/*.h",
    "include/crypto/*.h", "include/video/*.h", "include/trace/hooks/*.h",
    "include/kvm/*.h", "include/keys/*.h", "include/misc/*.h", "include/pcmcia/*.h",
    "include/target/*.h", "include/rdma/*.h", "include/xen/*.h", "include/acpi/*.h",
    "include/clocksource/*.h", "include/dt-bindings/*.h", "include/kunit/*.h",
    "include/math-emu/*.h", "include/memory/*.h", "include/vdso/*.h",
    # include/asm-generic is left out on purpose: arm64 overrides several of those headers
    # (compat.h, extable.h, mmu.h, statfs.h), and the ones it does use are pulled in by
    # arch/arm64/include/asm/*.h below.
    "arch/arm64/include/asm/*.h",
    "drivers/rpmsg/*.h", "drivers/remoteproc/*.h", "drivers/virtio/*.h", "drivers/pci/*.h",
    "drivers/pci/controller/*.h", "drivers/pci/controller/dwc/*.h", "drivers/base/*.h",
    "drivers/mailbox/*.h", "drivers/gpio/*.h", "drivers/interconnect/*.h",
    "drivers/dma-buf/*.h", "drivers/iommu/*.h", "drivers/of/*.h", "drivers/irqchip/*.h",
    "drivers/misc/*.h", "drivers/uio/*.h", "drivers/usb/gadget/*.h", "drivers/usb/gadget/function/*.h",
    "drivers/android/*.h", "drivers/tty/*.h", "drivers/tty/serial/*.h", "drivers/base/power/*.h",
    "kernel/sched/*.h", "kernel/*.h", "kernel/irq/*.h", "kernel/time/*.h", "kernel/power/*.h",
    "kernel/module/*.h", "kernel/workqueue_internal.h", "kernel/cgroup/*.h", "kernel/locking/*.h",
    "kernel/rcu/*.h", "kernel/trace/*.h", "kernel/dma/*.h",
    "mm/*.h", "fs/*.h", "fs/proc/*.h", "fs/kernfs/*.h", "fs/debugfs/*.h", "block/*.h",
    "net/core/*.h", "net/unix/*.h", "security/selinux/include/*.h", "io_uring/*.h",
]

G = {}


def init_worker(stock_path, base_cmd, objtree, src):
    G["stock"] = btf_diff.BTF(stock_path)
    G["cmd"] = base_cmd
    G["objtree"] = objtree
    G["src"] = src


def work(header):
    stock = G["stock"]
    src = G["src"]
    rel = header
    with tempfile.TemporaryDirectory(prefix="abisweep-") as td:
        c = os.path.join(td, "t.c")
        o = os.path.join(td, "t.o")
        b = os.path.join(td, "t.btf")
        with open(c, "w") as f:
            f.write("#include <linux/kernel.h>\n#include <linux/types.h>\n")
            if rel.startswith("include/"):
                f.write("#include <%s>\n" % rel[len("include/"):])
            elif rel.startswith("arch/arm64/include/"):
                f.write("#include <%s>\n" % rel[len("arch/arm64/include/"):])
            else:
                f.write('#include "%s"\n' % os.path.join(src, rel))
        cmd = G["cmd"] + ["-I" + os.path.join(src, os.path.dirname(rel)), "-c", "-o", o, c]
        r = subprocess.run(cmd, cwd=G["objtree"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if r.returncode != 0:
            return (rel, "nocompile", r.stderr.decode(errors="replace").strip().split("\n")[0][:200], [])
        r = subprocess.run(["pahole", "-J", "--btf_encode_detached=" + b, o],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if r.returncode != 0 or not os.path.exists(b):
            return (rel, "nobtf", r.stderr.decode(errors="replace").strip()[:200], [])
        ours = btf_diff.BTF(b)
    res = []
    for (cls, name), ids in ours.by_name.items():
        if cls == "func":
            continue
        for tid in ids:
            status, detail = btf_diff.compare_type(stock, ours, cls, name, tid)
            res.append((cls, name, status, detail))
    return (rel, "ok", "", res)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stock-btf", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--objtree", required=True)
    ap.add_argument("--cmd-file", required=True)
    ap.add_argument("--report", required=True)
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--headers-from")
    ap.add_argument("--known", help="file listing accepted differences: '<class> <name>' per line")
    ap.add_argument("globs", nargs="*")
    a = ap.parse_args()

    # compiler command from kbuild's saved command line
    line = None
    for l in open(a.cmd_file):
        if l.startswith("savedcmd_") and ":=" in l:
            line = l.split(":=", 1)[1].strip()
            break
    if not line:
        sys.exit("no savedcmd in " + a.cmd_file)
    toks = shlex.split(line.split(";")[0])
    cmd, skip = [], False
    for t in toks:
        if skip:
            skip = False
            continue
        if t == "-o":
            skip = True
            continue
        if t.startswith("-Wp,-MMD") or t in ("-c", "-Werror") or t.startswith("-DKBUILD_") or t.startswith("-D__KBUILD_"):
            continue
        if t.endswith(".c") and not t.startswith("-"):
            continue
        cmd.append(t)
    cmd += ["-w", "-fno-eliminate-unused-debug-types",
            "-DKBUILD_BASENAME=\"abisweep\"", "-DKBUILD_MODNAME=\"abisweep\"", "-D__KBUILD_MODNAME=kmod_abisweep"]

    if a.headers_from:
        headers = [l.strip() for l in open(a.headers_from) if l.strip() and not l.startswith("#")]
    else:
        headers = []
        for g in (a.globs or DEFAULT_GLOBS):
            headers += [os.path.relpath(p, a.src) for p in glob.glob(os.path.join(a.src, g))]
        headers = sorted(set(headers))
    print("sweeping %d headers with %d jobs" % (len(headers), a.jobs), flush=True)

    # per (class, name): best status seen over all headers.  "diff" wins over everything,
    # then same > same-pad > collision > fwd > absent.
    rank = {"diff": 6, "same": 5, "same-pad": 4, "collision": 3, "fwd": 2, "absent": 1}
    status = {}
    details = {}         # (cls,name) -> [detail, [headers]]
    nocompile, nobtf, ok = [], [], 0
    with multiprocessing.Pool(a.jobs, init_worker, (a.stock_btf, cmd, a.objtree, a.src)) as pool:
        for n, (rel, st, msg, res) in enumerate(pool.imap_unordered(work, headers, chunksize=4)):
            if st == "nocompile":
                nocompile.append((rel, msg))
            elif st == "nobtf":
                nobtf.append((rel, msg))
            else:
                ok += 1
                for cls, name, s, detail in res:
                    key = (cls, name)
                    if rank[s] > rank.get(status.get(key), 0):
                        status[key] = s
                    if s == "diff":
                        d = details.setdefault(key, [detail, []])
                        if len(d[1]) < 3:
                            d[1].append(rel)
            if (n + 1) % 500 == 0:
                print("  %d/%d headers" % (n + 1, len(headers)), flush=True)

    known = btf_diff.load_known(a.known)
    out = []
    out.append("headers: %d total, %d compiled, %d did not compile standalone, %d without BTF" % (
        len(headers), ok, len(nocompile), len(nobtf)))
    for cls in ("struct", "union", "enum", "typedef"):
        keys = [k for k in status if k[0] == cls]
        out.append("%-8s distinct names %6d: identical %6d  identical-with-vendor-padding %3d  DIFFERENT %4d  "
                   "not in stock BTF %5d  name collision %3d  fwd-only %3d" % (
                       cls, len(keys), sum(1 for k in keys if status[k] == "same"),
                       sum(1 for k in keys if status[k] == "same-pad"),
                       sum(1 for k in keys if status[k] == "diff"),
                       sum(1 for k in keys if status[k] == "absent"),
                       sum(1 for k in keys if status[k] == "collision"),
                       sum(1 for k in keys if status[k] == "fwd")))
    unexpected = sorted(k for k in details if k not in known)
    expected = sorted(k for k in details if k in known)
    out.append("")
    out.append("== UNEXPECTED differences (not in the known-differences file): %d" % len(unexpected))
    for key in unexpected:
        detail, hdrs = details[key]
        out.append("%s %s   [seen via %s]" % (key[0], key[1], ", ".join(hdrs)))
        out.append(detail)
    out.append("")
    out.append("== known differences (listed in %s): %d" % (a.known or "-", len(expected)))
    for key in expected:
        detail, hdrs = details[key]
        out.append("%s %s   [seen via %s]" % (key[0], key[1], ", ".join(hdrs)))
        out.append(detail)
    stale = sorted(k for k in known if k not in details)
    if stale:
        out.append("")
        out.append("== entries of the known-differences file that no longer differ / were not seen: %s" % (
            ", ".join("%s %s" % k for k in stale)))
    out.append("")
    out.append("== name collisions (same name, no member in common; not comparable): %s" % (
        ", ".join(sorted("%s %s" % k for k in status if status[k] == "collision"))))
    out.append("")
    out.append("== headers that do not compile standalone (%d)" % len(nocompile))
    for rel, msg in sorted(nocompile):
        out.append("%s: %s" % (rel, msg))
    with open(a.report, "w") as f:
        f.write("\n".join(out) + "\n")
    print("\n".join(out[:6]))
    print("%d differing types (%d unexpected); full report in %s" % (len(details), len(unexpected), a.report))
    return 1 if unexpected else 0


if __name__ == "__main__":
    sys.exit(main())
