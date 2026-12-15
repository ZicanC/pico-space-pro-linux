#!/usr/bin/env python3
"""M5.10 Venus: rebuild the guest Venus driver and the psl-gpu-venus package (mesa-job.sh, Builder VM) only when its
inputs changed (the psl build system step venus-guest-mesa).

    simulator/gpu/venus/mesa-build.py                 # build if needed: pinned inputs into WORK, VM job, record
    simulator/gpu/venus/mesa-build.py --check         # build nothing. Exit 0: up to date; 1: the VM job must run
    simulator/gpu/venus/mesa-build.py --force         # run the VM job even when up to date
    simulator/gpu/venus/mesa-build.py --update-lock   # rewrite host.lock's guest entries from this machine

The job's inputs are pinned in host.lock (venus-inputs.py): the Mesa tarball (sha256; downloaded into
WORK/gpu/venus/src/dl/ when missing), venus-protocol (commit; shallow clone into WORK/gpu/venus/src/), and the wheels
WORK/gpu/venus/pylib is made of (pure-Python parts; mesa-job.sh imports mako, yaml, packaging from it because the
Builder VM has no python-mako). mesa-job.sh checks the same three against host.lock inside the VM.
BUILD-INPUTS.txt in WORK/gpu/venus/mesa records (one line each): host.lock's guest entries, the tarball's sha256,
venus-protocol's HEAD (and whether its tree is clean), pylib's tree digest, the sha256 of mesa-job.sh, the Mesa
patches, pkg/PKGBUILD, pkg/psl_venus_icd.json, guest/vkshare-probe.c, guest/vkdevice.c, the Builder VM's base.json
and packages.lock (the job requires its glibc, libdrm, ... to be the compositor rootfs's: a new packages.lock means a
new package), the job command line; then the sha256 of every product (libvulkan_virtio.so, vkshare-probe,
psl-venus-device, build-info.txt, SHA256SUMS, psl-gpu-venus-*.pkg.tar.*). A missing or edited package, or one built
from other inputs, is "rebuild". The record is removed before the job starts and written only after the job succeeded
and its SHA256SUMS matched the collected files, with the inputs taken before the job (and compared again after it).
psl builder job --collect only replaces files of the same name, so after a successful job a psl-gpu-venus package
that its SHA256SUMS does not list (an older version or pkgrel) is moved to gpu/venus/mesa/old-<time>/ (kept, not
deleted; profile-gpu.py and the stamp then see only this job's package).
"""
import argparse
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent


def _load_inputs():
    spec = importlib.util.spec_from_file_location("venus_inputs", HERE / "venus-inputs.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)                      # only defines functions/constants
    return m


VI = _load_inputs()
STAMP = "BUILD-INPUTS.txt"
OUT = "gpu/venus/mesa"
PRODUCTS = ("libvulkan_virtio.so", "vkshare-probe", "psl-venus-device", "build-info.txt", "SHA256SUMS")


def job_args() -> List[str]:
    """psl builder job arguments, as in docs/simulator/gpu-venus.md §8.7."""
    return ["builder", "job", "--start", "--cpus", "4", "--mem", "4096", "--collect", OUT,
            "simulator/gpu/venus/mesa-job.sh"]


def input_files(work: Path) -> List[str]:
    v = "simulator/gpu/venus/"
    return [v + "mesa-job.sh"] + sorted(v + "patches/" + p.name for p in (work / v / "patches").glob(
        "mesa-%s-*.patch" % VI.MESA_V)) + [v + "pkg/PKGBUILD", v + "pkg/psl_venus_icd.json", v + "guest/vkshare-probe.c",
                                           v + "guest/vkdevice.c", "devtools/builder/base.json",
                                           "devtools/builder/packages.lock",
                                           "gpu/venus/src/dl/mesa-%s.tar.xz" % VI.MESA_V]


def inputs(work: Path, entries: Sequence) -> List[str]:
    lines = ["lock " + e.line() for e in VI.entries_for(entries, "mesa")]
    lines += [VI.file_line(work / r, r) for r in input_files(work)]
    head, clean = VI.git_state(work / VI.VP_DIR)
    lines.append("git %s %s%s" % (VI.VP_DIR, head or "missing", "" if clean else " dirty"))
    pl = work / "gpu/venus/pylib"
    lines.append("pylib %s" % (VI.pylib_digest(pl) if pl.is_dir() else "missing"))
    lines.append("job: psl " + " ".join(job_args()))
    return lines


def packages(out: Path) -> List[str]:
    return sorted(p.name for p in out.glob("psl-gpu-venus-*.pkg.tar.*") if not p.name.endswith(".sig"))


def outputs(work: Path) -> List[str]:
    out = work / OUT
    return ["out " + VI.file_line(out / n, OUT + "/" + n) for n in list(PRODUCTS) + packages(out)]


def sums_problems(work: Path) -> List[str]:
    """SHA256SUMS (written by the job) against the collected files."""
    out = work / OUT
    if not (out / "SHA256SUMS").is_file():
        return ["没有 %s/SHA256SUMS" % OUT]
    why = []
    listed = set()
    for ln in (out / "SHA256SUMS").read_text().splitlines():
        h, _, n = ln.partition("  ")
        listed.add(n)
        if not (out / n).is_file() or VI.sha(out / n) != h:
            why.append("%s/%s 和 SHA256SUMS 不符" % (OUT, n))
    for n in ("libvulkan_virtio.so", "vkshare-probe", "psl-venus-device"):
        if n not in listed:
            why.append("SHA256SUMS 里没有 %s" % n)
    if not packages(out):
        why.append("没有 %s/psl-gpu-venus-*.pkg.tar.*" % OUT)
    for p in packages(out):
        if p not in listed:
            why.append("SHA256SUMS 里没有 %s（不是这次作业打的包）" % p)
    return why


def retire_stale_packages(work: Path) -> List[str]:
    """After a successful job: move packages its SHA256SUMS does not list to OUT/old-<time>/ (never deleted)."""
    out = work / OUT
    if not (out / "SHA256SUMS").is_file():
        return []
    listed = {ln.partition("  ")[2] for ln in (out / "SHA256SUMS").read_text().splitlines()}
    have = packages(out)
    stale = [p for p in have if p not in listed]
    if not stale or len(stale) == len(have):          # the job left no package of its own: let sums_problems say so
        return []
    old = out / ("old-%s" % time.strftime("%Y%m%d-%H%M%S"))
    old.mkdir(parents=True, exist_ok=True)
    for p in stale:
        for f in (out / p, out / (p + ".sig")):
            if f.exists():
                f.rename(old / f.name)
        print("venus-guest-mesa: %s 不是这次作业打的包，挪到 %s/" % (p, old.relative_to(work)))
    return stale


def check(work: Path, entries: Sequence) -> Tuple[int, List[str]]:
    """(exit code, reasons): 0 up to date, 1 the VM job must run (inputs not ready counts as that)."""
    why = VI.verify_mesa(work, entries)
    if why:
        return 1, why
    why = VI.stale(work / OUT / STAMP, inputs(work, entries), outputs(work), work)
    return (1 if why else 0), why


def summary(work: Path) -> str:
    out = work / OUT
    p = packages(out)
    return "%s %s" % (p[-1] if p else "没有包", VI.sha(out / p[-1])[:16] if p else "")


def run(cmd: Sequence[str], work: Path) -> int:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(list(cmd), cwd=str(work), env=dict(os.environ, PSL_WORK=str(work))).returncode


def build(work: Path, entries: Sequence, force: bool = False) -> int:
    rc, why = check(work, entries)
    if rc == 0 and not force:
        print("venus-guest-mesa: 已是最新，不重编（%s）" % summary(work))
        return 0
    for w in why:
        print(w)
    VI.fetch(work, "mesa", entries)                 # sha256 / commit checked; refuses on mismatch
    record = inputs(work, entries)                  # taken before the job: what this build is made of
    stamp = work / OUT / STAMP
    stamp.unlink(missing_ok=True)                   # a build that fails from here on leaves no record
    t0 = time.time()
    if run([sys.executable, "-B", str(work / "devtools" / "bin" / "psl")] + job_args(), work):
        print("venus-guest-mesa: Builder VM 作业失败")
        return 1
    print("venus-guest-mesa: Builder VM 作业 %.0f 秒" % (time.time() - t0))
    retire_stale_packages(work)
    bad = sums_problems(work)
    if bad:
        for b in bad:
            print(b)
        return 1
    if inputs(work, entries) != record:
        print("venus-guest-mesa: 输入在构建期间变了，不写 %s，重跑这一步" % STAMP)
        return 1
    VI.write_stamp(stamp, record, outputs(work))
    print("venus-guest-mesa: 已构建（%s）" % summary(work))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="build nothing; exit 0 up to date, 1 the VM job must run")
    g.add_argument("--force", action="store_true", help="run the VM job even when up to date")
    g.add_argument("--update-lock", action="store_true", help="rewrite host.lock's guest entries from this machine")
    a = ap.parse_args(argv)
    work = VI.find_work()
    if a.update_lock:
        VI.update_lock(work, "mesa")
        return 0
    entries = VI.read_lock()
    if not a.check:
        return build(work, entries, a.force)
    rc, why = check(work, entries)
    for w in why:
        print(w)
    print("venus-guest-mesa: %s（%s）" % ("已是最新" if rc == 0 else "要重编", summary(work)))
    return rc


if __name__ == "__main__":
    sys.exit(main())
