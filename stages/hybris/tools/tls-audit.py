#!/usr/bin/env python3
"""tls-audit：统计 aarch64 Android 库里直接读写 bionic TLS 槽的位置。

bionic 在 arm64 上把线程指针（tpidr_el0）当作槽数组：
  -1 BIONIC_TLS  0 DTV  1 THREAD_ID  2 APP  3 OPENGL  4 OPENGL_API
   5 STACK_GUARD 6 SANITIZER 7 ART_THREAD_SELF
glibc 的线程指针指向自己的 TCB（[0]=dtv，[1]=private，+16 起是静态 TLS），
所以在 glibc 进程里跑没有打过补丁的 bionic 代码时，这些访问会读写到 glibc 的数据。

用法：
  tls-audit.py summary <库>...                  每个库一行：访问了哪些槽、各多少处
  tls-audit.py exports <libc.so> [--hooks hooks.c]
        列出"会走到 TLS 槽访问"的导出函数（沿库内直接调用做闭包），
        并标出 libhybris 是否已经把它换成 glibc 实现（hooked）

只输出符号名、槽号和计数，不输出反汇编。依赖 binutils 的 objdump / readelf。
"""
import collections
import re
import subprocess
import sys

SLOT_NAMES = {-1: "BIONIC_TLS", 0: "DTV", 1: "THREAD_ID", 2: "APP", 3: "OPENGL",
              4: "OPENGL_API", 5: "STACK_GUARD", 6: "SANITIZER", 7: "ART_THREAD_SELF"}
INSN = re.compile(r"^\s*([0-9a-f]+):\s+(\S+)\s*(.*)$")
MEM = re.compile(r"\[(x\d+|sp)(?:,\s*#(-?(?:0x)?[0-9a-f]+))?\]")


def run(*cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, errors="replace").stdout


def dynsyms(lib):
    """导出的函数：地址 -> [名字]"""
    out = collections.defaultdict(list)
    for line in run("readelf", "-sW", "--dyn-syms", lib).splitlines():
        f = line.split()
        if len(f) >= 8 and f[3] in ("FUNC", "IFUNC") and f[6] != "UND":
            try:
                addr = int(f[1], 16)
            except ValueError:
                continue
            name = f[7].split("@")[0]
            if name not in out[addr]:
                out[addr].append(name)
    return out


def disasm(lib):
    insns = []
    for line in run("objdump", "-d", "--no-show-raw-insn", "-j", ".text", lib).splitlines():
        m = INSN.match(line)
        if m:
            ops = m.group(3).split("//")[0].strip()
            insns.append((int(m.group(1), 16), m.group(2), ops))
    return insns


def slot_accesses(insns, i):
    """insns[i] 是 mrs xN, tpidr_el0；向后看几条指令，返回访问到的槽号集合。
    找不到固定偏移的内存访问时返回 {'tp'}（把线程指针当指针传走/做加法：ELF TLS 等）。"""
    reg = insns[i][2].split(",")[0].strip()
    found = set()
    for addr, mn, ops in insns[i + 1:i + 7]:
        if mn in ("ret", "b", "br", "bl", "blr"):
            break
        for m in MEM.finditer(ops):
            if m.group(1) == reg:
                off = int(m.group(2), 0) if m.group(2) else 0
                if off % 8 == 0 and -64 <= off <= 128:
                    found.add(off // 8)
        # 寄存器被覆盖就停
        dst = ops.split(",")[0].strip()
        if dst == reg and mn not in ("str", "stur", "stp", "cmp", "tst", "cbz", "cbnz"):
            if not MEM.search(ops) or MEM.search(ops).group(1) != reg:
                break
            break
    return found or {"tp"}


def analyse(lib):
    insns = disasm(lib)
    syms = dynsyms(lib)
    starts = set(syms)
    text = {a for a, _, _ in insns}
    for addr, mn, ops in insns:
        if mn == "bl":
            try:
                t = int(ops.split()[0], 16)
            except (ValueError, IndexError):
                continue
            if t in text:
                starts.add(t)
    order = sorted(starts)
    import bisect

    def func_of(addr):
        k = bisect.bisect_right(order, addr) - 1
        return order[k] if k >= 0 else None

    direct = collections.defaultdict(set)   # 函数 -> 槽
    calls = collections.defaultdict(set)    # 函数 -> 被调函数
    for i, (addr, mn, ops) in enumerate(insns):
        f = func_of(addr)
        if f is None:
            continue
        if mn == "mrs" and "tpidr_el0" in ops:
            direct[f] |= slot_accesses(insns, i)
        elif mn in ("bl", "b"):
            try:
                t = int(ops.split()[0], 16)
            except (ValueError, IndexError):
                continue
            if t in starts and t != f:
                calls[f].add(t)
    return insns, syms, order, direct, calls


def closure(direct, calls, funcs):
    """每个函数沿库内直接调用能到达的槽集合"""
    memo = {}

    def visit(f, stack):
        if f in memo:
            return memo[f]
        if f in stack:
            return set()
        stack.add(f)
        s = set(direct.get(f, ()))
        for c in calls.get(f, ()):
            s |= visit(c, stack)
        stack.discard(f)
        memo[f] = s
        return s

    sys.setrecursionlimit(100000)
    return {f: visit(f, set()) for f in funcs}


def fmt_slots(slots):
    parts = []
    for s in sorted(slots, key=lambda x: (isinstance(x, str), x)):
        parts.append("tp(ELF-TLS/其他)" if s == "tp" else f"{s}:{SLOT_NAMES.get(s, '?')}")
    return ",".join(parts)


def hooked_names(hooks_c):
    names = set()
    pat = re.compile(r"HOOK_(?:DIRECT|DIRECT_NO_DEBUG|INDIRECT|TO)\(\s*([A-Za-z0-9_]+)")
    with open(hooks_c, errors="replace") as fh:
        for line in fh:
            m = pat.search(line)
            if m:
                names.add(m.group(1))
    return names


def cmd_summary(libs):
    print("# 库\t直接访问的槽（处数）")
    for lib in libs:
        try:
            insns, _, _, _, _ = analyse(lib)
        except subprocess.CalledProcessError as e:
            print(f"{lib}\tERROR {e.stderr.strip()[:80]}")
            continue
        cnt = collections.Counter()
        for i, (_, mn, ops) in enumerate(insns):
            if mn == "mrs" and "tpidr_el0" in ops:
                for s in slot_accesses(insns, i):
                    cnt[s] += 1
        if not cnt:
            print(f"{lib}\t-")
        else:
            items = sorted(cnt.items(), key=lambda kv: (isinstance(kv[0], str), kv[0]))
            print(lib + "\t" + " ".join(
                ("tp" if s == "tp" else f"{s}:{SLOT_NAMES.get(s, '?')}") + f"={n}" for s, n in items))


def cmd_exports(lib, hooks_c):
    _, syms, _, direct, calls = analyse(lib)
    reach = closure(direct, calls, list(syms))
    hooked = hooked_names(hooks_c) if hooks_c else set()
    rows = []
    for addr, names in syms.items():
        slots = {s for s in reach.get(addr, ()) if s != "tp"}
        if not slots:
            continue
        for n in names:
            rows.append((n, slots, n in hooked, bool({s for s in direct.get(addr, ()) if s != "tp"})))
    rows.sort()
    nh = sum(1 for r in rows if r[2])
    print(f"# {lib}: 会走到 TLS 槽访问的导出函数 {len(rows)} 个，其中 libhybris 已挂钩 {nh} 个，未挂钩 {len(rows) - nh} 个")
    print("# 符号\t槽\thooked\t直接访问")
    for n, slots, h, d in rows:
        print(f"{n}\t{fmt_slots(slots)}\t{'yes' if h else 'NO'}\t{'direct' if d else 'via-call'}")


def main(argv):
    if len(argv) >= 3 and argv[1] == "summary":
        cmd_summary(argv[2:])
    elif len(argv) >= 3 and argv[1] == "exports":
        hooks = argv[argv.index("--hooks") + 1] if "--hooks" in argv else None
        cmd_exports(argv[2], hooks)
    else:
        sys.stderr.write(__doc__)
        return 64
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
