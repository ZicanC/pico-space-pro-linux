#!/usr/bin/env python3
"""Run the vivian-ep qtest suite against the native macOS QEMU build, without Docker (M5.6).

    run-native.py [LOG_PREFIX] [--jobs N] [--only NAME,...] [--qemu PATH]

The qtests were written for the tool container: the stage B tree mounted at /stageb and the QEMU
build volume at /qemu-build. macOS has no such root directories (and creating them needs a
reboot), so this runner copies each test script and qtestlib.py into a scratch directory with the
two prefixes replaced by the real paths, and runs the copies with the host python3:
    /qemu-build/install/bin/qemu-system-aarch64  ->  WORK/stageb-qemu/out/macos/qemu-system-aarch64
    /stageb                                      ->  WORK/stageb-qemu
The tests themselves are not changed; ensure_container() sees the (rewritten) paths and does not
re-execute in docker. The test list is the one in run-all.sh, so the two runs are comparable:
logs go to WORK/stageb-qemu/logs/<LOG_PREFIX>-<test>.log and <LOG_PREFIX>-summary.log, the same
format as run-all.sh writes. Host unit tests (svc-unit, tools-selftest) are left to run-all.sh.

Python 3.9 standard library only.
"""
import argparse
import concurrent.futures as cf
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent          # <stageb>/qemu/test
STAGEB = HERE.parents[1]


def suite():
    """The (name, script, args) list of run-all.sh, read from it so the two cannot drift."""
    txt = (HERE / "run-all.sh").read_text()
    body = re.search(r"^tests=\((.*?)\)", txt, re.S | re.M).group(1)
    out = []
    for tok in re.findall(r'"([^"]+)"|(\S+)', body):
        t = tok[0] or tok[1]
        name, cmd = t.split(":", 1)
        parts = cmd.split()
        out.append((name, parts[0], parts[1:]))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("prefix", nargs="?", default="native-" + time.strftime("%Y%m%d-%H%M%S"))
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--only", default="", help="comma-separated test names")
    ap.add_argument("--qemu", default="", help="another build of the model to test (default: out/macos)")
    args = ap.parse_args()
    qemu = Path(args.qemu).resolve() if args.qemu else STAGEB / "out" / "macos" / "qemu-system-aarch64"
    if not qemu.is_file():
        sys.exit("没有 %s：先运行 qemu/build-qemu-macos.py" % qemu)
    scratch = Path(tempfile.mkdtemp(prefix="vivian-qtest-"))
    subst = [("/qemu-build/install/bin/qemu-system-aarch64", str(qemu)),
             ("/qemu-build/install/bin", str(qemu.parent)),
             ("/stageb", str(STAGEB))]

    # One pass, so a replacement is never rewritten again (the real stage B path itself contains
    # "/stageb-qemu"); "/stageb" only as a whole path component.
    pat = re.compile("|".join(re.escape(a) + (r"(?![\w-])" if a == "/stageb" else "") for a, _ in subst))
    table = dict(subst)

    def rewrite(src):
        t = pat.sub(lambda m: table[m.group(0)], src.read_text())
        dst = scratch / src.name
        dst.write_text(t)
        return dst

    for p in HERE.glob("*.py"):
        rewrite(p)
    logs = STAGEB / "logs"
    logs.mkdir(exist_ok=True)
    tests = suite()
    if args.only:
        keep = set(args.only.split(","))
        tests = [t for t in tests if t[0] in keep]

    # qtest-vivian-camsim: the rendered camera sample (mounted at /simcam in the container)
    env = dict(os.environ, PSL_WORK=str(STAGEB.parent), SIMCAM_DIR=str(STAGEB.parent / "simulator/out/camera"))

    def run(t):
        name, script, extra = t
        log = logs / ("%s-%s.log" % (args.prefix, name))
        # Each test in its own working directory, as each container has its own on Linux: tests that
        # pass transcript="none" make the model write a file of that name into the current directory.
        cwd = scratch / ("cwd-" + name)
        cwd.mkdir()
        t0 = time.time()
        with open(log, "w") as f:
            rc = subprocess.run([sys.executable, "-u", str(scratch / script)] + extra, cwd=str(cwd), env=env,
                                stdout=f, stderr=subprocess.STDOUT).returncode
            f.write("rc=%d\n" % rc)
        return name, rc, time.time() - t0, log

    t_all = time.time()
    with cf.ThreadPoolExecutor(args.jobs) as ex:
        results = list(ex.map(run, tests))
    h = hashlib.sha256(qemu.read_bytes()).hexdigest()
    lines = ["# run-native.py %s  %s  qemu %s sha256 %s" % (args.prefix, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), qemu, h)]
    fail = 0
    for name, rc, dt, log in results:
        txt = log.read_text(errors="replace").splitlines()
        verdict = " ".join([l for l in txt if re.search(r": (PASS|FAIL)$|checks passed|checks, [0-9]+ failed|^# [0-9]+ checks|PASS|FAIL", l)][-2:])
        st = "PASS" if rc == 0 else "FAIL"
        fail |= rc != 0
        lines.append("%-14s %s  rc=%d  %5.1fs  %s" % (name, st, rc, dt, verdict[:160]))
    lines.append("overall: %s (%.0f s)" % ("FAIL" if fail else "PASS", time.time() - t_all))
    (logs / ("%s-summary.log" % args.prefix)).write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    shutil.rmtree(scratch, ignore_errors=True)
    sys.exit(1 if fail else 0)


if __name__ == "__main__":
    main()
