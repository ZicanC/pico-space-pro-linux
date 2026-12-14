#!/usr/bin/env python3
"""M5.10 Venus: rebuild a kernel variant of kernel-emu-job.sh only when its inputs changed (a psl build system step).

    simulator/gpu/venus/kernel-build.py emu|emu-hmd            # build if needed (Builder VM job), export, check
    simulator/gpu/venus/kernel-build.py emu|emu-hmd --check    # build nothing. Exit 0: up to date; 1: the VM job
                                                                # must run; 3: only kernel-export.py's files are stale
                                                                # (it would export, its files differ)
    simulator/gpu/venus/kernel-build.py emu|emu-hmd --force    # build even when up to date

The Image is made of (content sha256, one line each, in this order):
  stage B's build record of the variant: config, Kconfig.stageb, Module.symvers, kernelrelease (kernel-export.RECORD)
  emu-hmd only: stage B's compositor kernel patches, stageb-qemu/out/b11/kdir/patches/*.patch
  this directory's patches/linux-6.12.58-*.patch and kernel-emu-job.sh
  the kernel tarball stageA/cache/kernel/linux-6.12.58.tar.xz
  the Builder VM's pinned toolchain: devtools/builder/base.json and packages.lock
  the job command line
BUILD-INPUTS.txt next to the Image records those lines plus the Image's sha256. It is removed before a build starts
and written only after the job, kernel-export.py and kernel-export.py --check succeeded, with the inputs taken before
the job (and compared again after it), so an interrupted or failed build leaves no record and --check says "rebuild".
A missing input is a line of its own ("missing  <path>"), so it never matches a record.
The module tree the guest boots is not an input of the Image; kernel-export.py --check covers it (stage B's
SHA256SUMS module lines, EXPORT-INFO.txt, module lists). --check asks kernel-export.expected() directly: when
kernel-export.py would refuse to export (a job output such as build-info.txt lost or edited, or a stricter rule in a
newer kernel-export.py), that is exit 1, a VM job. When it would export and only its files differ, the export is
rewritten on the host without a VM job (exit 3 tells psl build system not to start the Builder VM for it); should that
re-export still fail, the build falls back to the VM job instead of failing the same way on every run.
Stage B's b10k/b11 "all" rewrite their export's EXPORT-INFO.txt (exported_utc) on every run, and the Venus export
names that file's sha256, so in a full psl build system run these steps re-export on the host (well under a second,
no VM) instead of reporting "up to date"; with --only (stage B not rerun) they report "up to date".
Runs from the build copy (psl build system) and from the checkout; WORK is found as for kernel-export.py.
"""
import argparse
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Callable, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
V = "6.12.58"
RECORD_FILES = ("config", "Kconfig.stageb", "Module.symvers", "kernelrelease")
HMD_PATCHES = "stageb-qemu/out/b11/kdir/patches"
STAMP = "BUILD-INPUTS.txt"
EXPORT_ONLY = 3                       # --check: only the export files are stale (no VM job needed)


def _load_export():
    spec = importlib.util.spec_from_file_location("venus_kernel_export", HERE / "kernel-export.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)                      # only defines functions/constants
    return m


KE = _load_export()


def job_args(variant: str) -> List[str]:
    """psl builder job arguments, as in kernel-emu-job.sh's header."""
    return ["builder", "job", "--start", "--cpus", "4", "--mem", "4096", "--name", "kernel-" + variant,
            "--collect", "gpu/venus/kernel-" + variant, "simulator/gpu/venus/kernel-emu-job.sh", variant]


def input_paths(work: Path, variant: str) -> List[str]:
    """WORK-relative paths of the Image's inputs, in a fixed order."""
    rec = KE.RECORD[variant]
    paths = ["%s/%s" % (rec, f) for f in RECORD_FILES]
    if variant == "emu-hmd":
        paths += sorted("%s/%s" % (HMD_PATCHES, p.name) for p in (work / HMD_PATCHES).glob("*.patch"))
    paths += sorted("simulator/gpu/venus/patches/%s" % p.name for p in (work / "simulator/gpu/venus/patches").glob(
        "linux-%s-*.patch" % V))
    paths += ["simulator/gpu/venus/kernel-emu-job.sh", "stageA/cache/kernel/linux-%s.tar.xz" % V,
              "devtools/builder/base.json", "devtools/builder/packages.lock"]
    return paths


def inputs(work: Path, variant: str) -> List[str]:
    """One line per input: '<sha256>  <path>' (or 'missing  <path>'), then the job command line."""
    lines = []
    for rel in input_paths(work, variant):
        p = work / rel
        lines.append("%s  %s" % (KE.sha(p) if p.is_file() else "missing", rel))
    if variant == "emu-hmd" and not (work / HMD_PATCHES).is_dir():
        lines.append("missing  %s/" % HMD_PATCHES)
    lines.append("job: psl " + " ".join(job_args(variant)))
    return lines


def out_dir(work: Path, variant: str) -> Path:
    return work / "gpu" / "venus" / ("kernel-" + variant)


def image_line(out: Path) -> str:
    img = out / "Image"
    return "image_sha256=%s" % (KE.sha(img) if img.is_file() else "missing")


def stale_inputs(work: Path, variant: str) -> List[str]:
    """Why the VM job must run ([] = the Image is the one built from the current inputs)."""
    out = out_dir(work, variant)
    stamp = out / STAMP
    if not stamp.is_file():
        return ["没有 %s（还没有经这个脚本成功构建过，或上次构建没有完成）" % stamp.relative_to(work)]
    have = stamp.read_text().splitlines()
    want = inputs(work, variant)
    why = ["输入变了：%s" % ln for ln in want if ln not in have]
    why += ["输入没了：%s" % ln for ln in have if ln not in want and not ln.startswith("image_sha256=")]
    if image_line(out) not in have:
        why.append("Image 不是记录里构建出来的那个（%s）" % image_line(out))
    return why


def export_state(work: Path, variant: str) -> Tuple[List[str], List[str]]:
    """(problems, stale files) of kernel-export.py <variant> --check, split as kernel-export.expected() sees them:
    problems = kernel-export.py would refuse to export (job output missing or not matching stage B; only a VM job
    fixes that), stale files = it would export, and the files it writes differ from what is on disk."""
    out = out_dir(work, variant)
    files, problems = KE.expected(work, variant, out)
    if problems:
        return problems, []
    return [], [n for n, text in sorted(files.items()) if not (out / n).is_file() or (out / n).read_text() != text]


def check(work: Path, variant: str,
          export: Callable[[Path, str], Tuple[List[str], List[str]]] = export_state) -> Tuple[int, List[str]]:
    """(exit code, reasons): 0 up to date, 1 the VM job must run, EXPORT_ONLY only the export is stale."""
    why = stale_inputs(work, variant)
    if why:
        return 1, why
    problems, stale = export(work, variant)
    if problems:          # e.g. build-info.txt lost, or a stricter kernel-export.py rule: re-exporting cannot fix it
        return 1, ["kernel-export.py %s 不能导出，要重编：%s" % (variant, p) for p in problems]
    if stale:
        return EXPORT_ONLY, ["导出文件不是最新的（kernel-export.py %s --check）：%s" % (variant, "、".join(stale))]
    return 0, []


def run(cmd: Sequence[str], work: Path) -> int:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(list(cmd), cwd=str(work), env=dict(os.environ, PSL_WORK=str(work))).returncode


def build(work: Path, variant: str, force: bool = False) -> int:
    out = out_dir(work, variant)
    rc, why = check(work, variant)
    if rc == 0 and not force:
        print("kernel-%s: 已是最新，不重编（%s）" % (variant, image_line(out)))
        return 0
    for w in why:
        print(w)
    psl = [sys.executable, "-B", str(work / "devtools" / "bin" / "psl")]
    ke = [sys.executable, str(HERE / "kernel-export.py"), variant]

    def export() -> bool:
        return not run(ke, work) and not run(ke + ["--check"], work)

    record = inputs(work, variant)                  # taken before the job: what this build is made of
    vm_job = rc == 1 or force
    if not vm_job:
        print("kernel-%s: Image 的输入没变，只重写导出文件" % variant)
        if not export():
            # check() said kernel-export.py would export; if it still refuses (or its --check fails), a re-export
            # will not get better on the next run: rebuild now instead of failing the same way every time
            print("kernel-%s: 只重写导出文件没通过，改为在 Builder VM 里重编" % variant)
            vm_job = True
    if vm_job:
        (out / STAMP).unlink(missing_ok=True)       # a build that fails from here on leaves no record
        t0 = time.time()
        if run(psl + job_args(variant), work):
            print("kernel-%s: Builder VM 作业失败" % variant)
            return 1
        print("kernel-%s: Builder VM 作业 %.0f 秒" % (variant, time.time() - t0))
        if not export():
            print("kernel-%s: kernel-export.py 没通过" % variant)
            return 1
    if inputs(work, variant) != record:
        (out / STAMP).unlink(missing_ok=True)
        print("kernel-%s: 输入在构建期间变了，不写 %s，重跑这一步" % (variant, STAMP))
        return 1
    tmp = out / (STAMP + ".tmp")
    tmp.write_text("\n".join(record + [image_line(out)]) + "\n")
    tmp.replace(out / STAMP)
    print("kernel-%s: %s（%s）" % (variant, "已构建并导出" if vm_job else "已重新导出", image_line(out)))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("variant", choices=sorted(KE.RECORD))
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="build nothing; exit 0 up to date, 1 rebuild, 3 export only")
    g.add_argument("--force", action="store_true", help="run the VM job even when up to date")
    a = ap.parse_args(argv)
    work = KE.find_work()
    if not a.check:
        return build(work, a.variant, a.force)
    rc, why = check(work, a.variant)
    for w in why:
        print(w)
    print("kernel-%s: %s（%s）" % (a.variant, {0: "已是最新", 1: "要重编", EXPORT_ONLY: "只需重新导出"}[rc],
                                   image_line(out_dir(work, a.variant))))
    return rc


if __name__ == "__main__":
    sys.exit(main())
