#!/usr/bin/env python3
"""M5.10 Venus second round: give the kernel variants of kernel-emu-job.sh the layout of a stage B kernel export.

kernel-emu-job.sh leaves Image, config, kernelrelease, build-info.txt in WORK/gpu/venus/kernel-<variant>/. The
-venus backend descriptors boot that Image with stage B's module tree (stageb-qemu/out/export/<variant>/lib/modules,
same Module.symvers), and psl's evidence reads the kernel's identity from files next to the Image, as for a stage B
export: config-<release>, EXPORT-INFO.txt, modules.list and SHA256SUMS (whose own sha256 is modules_sums_sha256).
This script writes those, with the same meaning as in a stage B export:
  SHA256SUMS      = this directory's Image, config, kernelrelease, EXPORT-INFO.txt, module lists, plus stage B's
                    lib/modules/... lines (the module tree the guest gets), so it names kernel, config and modules;
  EXPORT-INFO.txt = kernelrelease, variant, image_sha256, built_utc, and where config, Module.symvers and modules
                    come from (stage B's sha256s and its EXPORT-INFO.txt).
It refuses when the variant's config is not stage B's or Module.symvers was not compared with stage B's current one.

    simulator/gpu/venus/kernel-export.py emu|emu-hmd           # write the files (no build, no VM)
    simulator/gpu/venus/kernel-export.py emu|emu-hmd --check   # exit 1 if stage B's module tree, config or
                                                                # Module.symvers moved on since (run before displaytest)
Works from the checkout and from the build copy (WORK found as for build-vivian-qemu.py).
"""
import argparse
import datetime
import hashlib
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
# stage B build records (config, Module.symvers) as kernel-emu-job.sh uses them
RECORD = {"emu": "stageb-qemu/out/b10k/kernel/emu", "emu-hmd": "stageb-qemu/out/b11/kernel/emu-hmd"}


def find_work() -> Path:
    for c in ([Path(os.environ["PSL_WORK"])] if os.environ.get("PSL_WORK") else []) + [
            HERE.parents[2],                                                   # build copy: WORK/simulator/gpu/venus
            HERE.parents[3] / "pico-space-linux-build.nosync" / "work"]:       # checkout
        if (c / "stageb-qemu" / "out").is_dir():
            return c.resolve()
    sys.exit("找不到构建目录（设 PSL_WORK）")


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def kv(p: Path) -> dict:
    return dict(ln.split("=", 1) for ln in p.read_text().splitlines() if "=" in ln) if p.is_file() else {}


def expected(work: Path, variant: str, out: Path):
    """(files {name: text}, problems). Text of EXPORT-INFO.txt and SHA256SUMS as they should be now."""
    rec, exp = work / RECORD[variant], work / "stageb-qemu" / "out" / "export" / variant
    problems = []
    for f in (out / "Image", out / "config", out / "kernelrelease", out / "build-info.txt", out / "symvers-diff.txt",
              rec / "config", rec / "Module.symvers", exp / "EXPORT-INFO.txt", exp / "SHA256SUMS", exp / "kernelrelease"):
        if not f.is_file():
            problems.append("没有 %s" % f)
    if problems:
        return {}, problems
    rel = (out / "kernelrelease").read_text().strip()
    if rel != (exp / "kernelrelease").read_text().strip() or rel != "6.12.58-stageb-" + variant:
        problems.append("kernelrelease %s 与阶段 B 导出的不同" % rel)
    cfg = sha(out / "config")
    info = (out / "build-info.txt").read_text()
    if cfg != sha(rec / "config") or cfg not in info or not (exp / ("config-" + rel)).is_file() \
            or sha(exp / ("config-" + rel)) != cfg:
        problems.append("config 和阶段 B 的 %s 变体不同（构建记录 %s、导出目录 config-%s）：重编 kernel-emu-job.sh %s"
                        % (variant, RECORD[variant], rel, variant))
    if (out / "symvers-diff.txt").stat().st_size or "Module.symvers identical to stage B %s: yes" % variant not in info:
        problems.append("构建作业没有确认 Module.symvers 和阶段 B 的相同")
    symvers = sha(rec / "Module.symvers")
    old = kv(out / "EXPORT-INFO.txt")
    built_symvers = [ln.split(": ", 1)[1].strip() for ln in info.splitlines() if ln.startswith("Module.symvers sha256: ")]
    if built_symvers:                             # jobs since 12-13 record the sha256 they compared
        if built_symvers[0] != symvers:
            problems.append("阶段 B 的 Module.symvers 和构建作业比较的那份不同：重编 kernel-emu-job.sh %s" % variant)
    elif old.get("stageb_symvers_sha256"):
        if old["stageb_symvers_sha256"] != symvers:
            problems.append("阶段 B 的 Module.symvers 变了（%s → %s）：重编 kernel-emu-job.sh %s"
                            % (old["stageb_symvers_sha256"][:12], symvers[:12], variant))
    elif (rec / "Module.symvers").stat().st_mtime > (out / "symvers-diff.txt").stat().st_mtime:
        # first export of an older job output: its comparison was against the file as it is now only if that file
        # has not been rewritten since the job wrote symvers-diff.txt
        problems.append("阶段 B 的 Module.symvers 比构建作业的比较新：重编 kernel-emu-job.sh %s" % variant)
    sb = kv(exp / "EXPORT-INFO.txt")
    img = sha(out / "Image")
    built = datetime.datetime.fromtimestamp((out / "Image").stat().st_mtime, datetime.timezone.utc)
    patches = [ln.split()[0] + "  " + ln.split()[1] for ln in info.splitlines()
               if ln.startswith("  ") and len(ln.split()) == 2 and "linux-" in ln]
    lines = ["kernelrelease=%s" % rel, "variant=%s+venus" % variant,
             "built_utc=%s" % built.strftime("%Y-%m-%dT%H:%M:%SZ"), "image_sha256=%s" % img,
             "venus_patches=%s" % " ".join(p.split()[1].rsplit("/", 1)[-1] + "@" + p.split()[0][:16] for p in patches),
             "config_from=%s/config" % RECORD[variant], "stageb_config_sha256=%s" % cfg,
             "stageb_symvers_sha256=%s" % symvers,
             "modules_from=stageb-qemu/out/export/%s" % variant,
             "modules_export_info_sha256=%s" % sha(exp / "EXPORT-INFO.txt"),
             "driver_commit=%s" % sb.get("driver_commit", ""),
             "modules_kernel=%s" % sb.get("modules_kernel", ""), "modules_extra=%s" % sb.get("modules_extra", "")]
    files = {"EXPORT-INFO.txt": "\n".join(lines) + "\n"}
    lists = sorted(p.name for p in exp.glob("modules*.list"))
    for n in lists:
        files[n] = (exp / n).read_text()
    files["config-" + rel] = (out / "config").read_text()
    mods = [ln for ln in (exp / "SHA256SUMS").read_text().splitlines() if ln.split("  ", 1)[-1].startswith("lib/modules/")]
    if not mods:
        problems.append("阶段 B 导出目录的 SHA256SUMS 里没有模块")
    own = ["%s  %s" % (hashlib.sha256(files["EXPORT-INFO.txt"].encode()).hexdigest(), "EXPORT-INFO.txt"),
           "%s  Image" % img, "%s  config-%s" % (cfg, rel), "%s  kernelrelease" % sha(out / "kernelrelease")]
    own += ["%s  %s" % (hashlib.sha256(files[n].encode()).hexdigest(), n) for n in lists]
    files["SHA256SUMS"] = "\n".join(own + mods) + "\n"
    return files, problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("variant", choices=sorted(RECORD))
    ap.add_argument("--check", action="store_true", help="write nothing; exit 1 if the files are missing or stale")
    a = ap.parse_args()
    work = find_work()
    out = work / "gpu" / "venus" / ("kernel-" + a.variant)
    files, problems = expected(work, a.variant, out)
    if a.check:
        for name, text in sorted(files.items()):
            p = out / name
            if not p.is_file() or p.read_text() != text:
                problems.append("%s 不是最新的：重跑 simulator/gpu/venus/kernel-export.py %s" % (name, a.variant))
    for p in problems:
        print(p)
    if problems:
        print("kernel-%s: %s" % (a.variant, "不能导出" if not a.check else "不是最新的"))
        return 1
    if not a.check:
        for name, text in files.items():
            tmp = out / (name + ".tmp")
            tmp.write_text(text)
            tmp.replace(out / name)
    print("kernel-%s: %s（Image %s，SHA256SUMS %s）" % (a.variant, "一致" if a.check else "已导出",
                                                      sha(out / "Image")[:16], sha(out / "SHA256SUMS")[:16]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
