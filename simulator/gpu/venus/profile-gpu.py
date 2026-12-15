#!/usr/bin/env python3
"""M5.10 Venus, second round: the M5.11 segment-timing run (simulator/interactive/launch.py profile) with the
guest's Vulkan on Venus (host Apple GPU) or on Lavapipe, everything else the same.

    simulator/gpu/venus/profile-gpu.py --gpu venus|lvp [--trace] [launch.py profile options: --link, --tag, ...]

launch.py is imported and left unchanged; this wrapper only swaps the GPU route:
  * backend descriptor: <link>-venus for both arms (devtools/local/emu/backends/), so the kernel variant
    (gpu/venus/kernel-emu, blob backports) and the Vivian QEMU (build-vivian-qemu.py, through
    qemu-vivian-venus.sh) are the same binaries in both arms;
  * GPU device: venus = virtio-gpu-gl-pci,venus=on,blob=on,hostmem=2G; lvp = virtio-gpu-pci (the daily device);
  * guest: guest/desktop.sh runs first (installs psl-gpu-venus, points the user manager's VK_DRIVER_FILES and
    Monado's at the arm's ICD, kernel argument psl.gpumonado=venus|lvp), then launch.py's guest script as is.
After the run the guest's device evidence is copied into the profile directory and checked (gpu-check.json):
venus needs monado-service and psl-spaced on /usr/lib/psl-venus/libvulkan_virtio.so, no libvulkan_lvp.so,
and the ICD's device "Virtio-GPU Venus (Apple ..."; lvp the other way round. A run that does not match
exits 3: a CPU fallback never counts as a GPU result.
gpu-check.json also names the QEMU binary the wrapper actually ran (qemu_executed: the prefix one, or the one
PSL_VENUS_QEMU points at, which then also gets a host_files entry; the descriptor's host_files list the prefix one).
Each run also samples the QEMU process tree (gpu-sampler.py: GPU time, CPU %, RSS) into gpu-util.tsv.
--trace adds the Metal command-buffer log (mtltrace) for the execution evidence; traced runs are not
performance runs.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
WORK = Path(os.environ.get("PSL_WORK") or (REPO.parent / "pico-space-linux-build.nosync" / "work")).resolve()
if not (WORK / "simulator/interactive/launch.py").is_file():          # run from the build copy itself
    WORK = REPO
G = WORK / "gpu/venus"
WRAPPER = WORK / "simulator/gpu/venus/qemu-vivian-venus.sh"
VENUS_QEMU = "gpu/venus/prefix/bin/qemu-system-aarch64-vivian"     # what WRAPPER execs unless PSL_VENUS_QEMU is set
LVP_ICD = "/usr/share/vulkan/icd.d/lvp_icd.json"
VENUS_GPU = "virtio-gpu-gl-pci,venus=on,blob=on,hostmem=2G,"
EVIDENCE = ("monado-maps.txt", "spaced-maps.txt", "monado-env.txt", "monado-device.txt", "gpu-device.txt",
            "user-env.txt", "gpu-desktop-versions.txt", "pacman-psl-gpu-venus.log")


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main():
    argv = sys.argv[1:]
    gpu = trace = None
    rest = []
    i = 0
    while i < len(argv):
        if argv[i] == "--gpu":
            gpu = argv[i + 1]
            i += 2
        elif argv[i] == "--trace":
            trace = True
            i += 1
        else:
            rest.append(argv[i])
            i += 1
    if gpu not in ("venus", "lvp"):
        sys.exit("用法: profile-gpu.py --gpu venus|lvp [--trace] [launch.py profile 的参数]")
    sys.path.insert(0, str(WORK / "simulator/interactive"))
    import launch as L                   # noqa: E402

    # the -venus descriptors for both arms (same kernel and QEMU); their host checks must pass
    links = {k: v + "-venus" for k, v in L.LINKS.items()}
    for name in set(links.values()):
        if not (WORK / "devtools/local/emu/backends" / (name + ".json")).is_file():
            links = {k: v for k, v in links.items() if v != name}
    L.LINKS.clear()
    L.LINKS.update(links)
    pkg = sorted(p for p in (G / "mesa").glob("psl-gpu-venus-*.pkg.tar.*") if not p.name.endswith(".sig"))
    if not pkg:
        sys.exit("缺少 gpu/venus/mesa/psl-gpu-venus-*.pkg.tar.*（mesa-job.sh）")
    pkg = pkg[-1]
    qemu_run = executed_qemu(os.environ)        # read before start() touches the environment

    orig_setup, orig_stage, orig_argv = L.Session.setup_full, L.Session.stage_share, L.Session.full_argv
    orig_start, orig_stop = L.Session.start, L.Session.stop
    state = {}

    def setup_full(self):
        orig_setup(self)
        fc = self.be["selftest"]["frames"]
        for chk in (fc.get("gpu") or {}).get("host_checks") or []:
            r = subprocess.run([sys.executable, str(WORK / chk[0])] + chk[1:], capture_output=True, text=True, cwd=WORK)
            if r.returncode:
                sys.exit("宿主检查不通过：%s\n%s" % (" ".join(chk), (r.stdout + r.stderr).strip()[-600:]))
        self.be["cmdline_extra"] = list(self.be.get("cmdline_extra") or []) + ["psl.gpumonado=%s" % gpu]
        if gpu == "lvp":                 # Monado's own env file (launch.py writes runtime_env into it)
            fc["runtime_env"] = dict(fc.get("runtime_env") or {}, VK_DRIVER_FILES=LVP_ICD)
        state["be"] = self.be

    def stage_share(self, bindir):
        orig_stage(self, bindir)
        g = self.share / "guest"
        (g / "run.sh").rename(g / "interactive-run.sh")
        shutil.copy2(HERE / "guest" / "desktop.sh", g / "run.sh")
        (self.share / "pkgs").mkdir(exist_ok=True)
        shutil.copy2(pkg, self.share / "pkgs" / pkg.name)

    def full_argv(self, display):
        out = orig_argv(self, display)
        for k, a in enumerate(out):
            if a.startswith(VENUS_GPU):
                out[k] = (a if gpu == "venus" else "virtio-gpu-pci," + a[len(VENUS_GPU):]) + ",id=gpu0"
        if not any(a.startswith(("virtio-gpu-pci,", "virtio-gpu-gl-pci,")) and a.endswith(",id=gpu0") for a in out):
            sys.exit("没找到要换的显卡参数")
        return out

    def start(self, display):
        old = dict(os.environ)
        if trace:
            mt = G / "mtltrace/libpslmtltrace.dylib"
            if not mt.is_file():
                sys.exit("缺少 %s（build-host.sh）" % mt)
            state["mtl"] = self.out / "mtl"
            shutil.rmtree(state["mtl"], ignore_errors=True)
            state["mtl"].mkdir()
            os.environ.update(PSL_VENUS_INSERT=str(mt), PSL_MTLTRACE=str(state["mtl"] / "mtl"))
        try:
            orig_start(self, display)
        finally:
            os.environ.clear()
            os.environ.update(old)
        state["tsv"] = self.out / "gpu-util.tsv"
        state["sampler"] = subprocess.Popen([sys.executable, str(HERE / "gpu-sampler.py"), str(self.proc.pid),
                                             str(state["tsv"]), "1.0"], stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL)

    def stop(self):
        r = orig_stop(self)
        sp = state.get("sampler")
        if sp is not None:
            try:
                sp.wait(timeout=10)
            except subprocess.TimeoutExpired:
                sp.terminate()
        return r

    L.Session.setup_full, L.Session.stage_share, L.Session.full_argv = setup_full, stage_share, full_argv
    L.Session.start, L.Session.stop = start, stop

    sys.argv = [str(WORK / "simulator/interactive/launch.py"), "profile", "--qemu", str(WRAPPER)] + rest
    profdir = WORK / "simulator/out/interactive/profile"
    before = set(profdir.iterdir()) if profdir.is_dir() else set()
    rc = 0
    try:
        L.main()
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else 1
    new = sorted(set(profdir.iterdir()) - before) if profdir.is_dir() else []
    if not new:
        sys.exit(rc or 1)
    res = new[-1]
    share = WORK / "simulator/out/interactive/share/results"
    for n in EVIDENCE:
        if (share / n).is_file():
            shutil.copy2(share / n, res / n)
    if state.get("tsv") and state["tsv"].is_file():
        shutil.move(str(state["tsv"]), res / "gpu-util.tsv")
    if state.get("mtl"):
        shutil.move(str(state["mtl"]), res / "mtl")
    verdict = check(res, gpu)
    verdict["descriptor"] = (state.get("be") or {}).get("name")
    verdict["trace"] = bool(trace)
    verdict["host_files"] = {}
    fc = ((state.get("be") or {}).get("selftest") or {}).get("frames") or {}
    for f in (fc.get("gpu") or {}).get("host_files") or []:
        p = Path(f) if f.startswith("/") else WORK / f
        if p.is_file():
            verdict["host_files"][f] = sha(p)
    for name, p in (("molten-vk", "/opt/homebrew/opt/molten-vk"), ("vulkan-loader", "/opt/homebrew/opt/vulkan-loader")):
        if os.path.exists(p):
            verdict["host_files"][name] = os.path.basename(os.path.realpath(p))
    # the descriptor's host_files name the prefix binary; with PSL_VENUS_QEMU the wrapper ran another one
    verdict["qemu_executed"] = qemu_run
    if qemu_run["via"] == "PSL_VENUS_QEMU":
        verdict["host_files"]["PSL_VENUS_QEMU=" + qemu_run["path"]] = qemu_run["sha256"]
    verdict["guest_package"] = {pkg.name: sha(pkg)}
    verdict["util"] = util(res / "gpu-util.tsv", res / "inputs.json")
    (res / "gpu-check.json").write_text(json.dumps(verdict, ensure_ascii=False, indent=1) + "\n")
    print("[%s] GPU 核对（%s）：%s%s；结果目录 %s" % (time.strftime("%H:%M:%S"), gpu, "通过" if verdict["ok"] else "失败",
                                             "" if verdict["ok"] else "：" + "；".join(verdict["problems"]), res))
    if rc:
        sys.exit(rc)
    if not verdict["ok"]:
        sys.exit(3)


def executed_qemu(environ):
    """The QEMU binary qemu-vivian-venus.sh execs: PSL_VENUS_QEMU if set (the old/new alternation,
    apout/measure.sh), else the prefix one. {path, sha256 (None if missing), via, not_run}."""
    alt = environ.get("PSL_VENUS_QEMU")
    p = Path(alt).resolve() if alt else WORK / VENUS_QEMU
    return {"path": str(p) if alt else VENUS_QEMU, "sha256": sha(p) if p.is_file() else None,
            "via": "PSL_VENUS_QEMU" if alt else "prefix", "not_run": VENUS_QEMU if alt else None}


def check(res, gpu):
    """The arm's driver is the one in use: Monado and psl-spaced map it, not the other one."""
    def lines(n):
        p = res / n
        return p.read_text(errors="replace").split("\n") if p.is_file() else None
    probs = []
    want, forbid = (("/usr/lib/psl-venus/libvulkan_virtio.so", "libvulkan_lvp.so") if gpu == "venus" else
                    ("libvulkan_lvp.so", "libvulkan_virtio.so"))
    for n in ("monado-maps.txt", "spaced-maps.txt"):
        m = lines(n)
        if m is None:
            probs.append("没有 %s" % n)
            continue
        if not any(x.endswith(want) for x in m):
            probs.append("%s 里没有 %s" % (n, want))
        if any(x.endswith(forbid) for x in m):
            probs.append("%s 里有 %s" % (n, forbid))
    dev = lines("gpu-device.txt") or []
    names = [m.group(1) for m in (re.search(r'name="([^"]*)"', x) for x in dev) if m]
    rx = r"^Virtio-GPU Venus \(Apple " if gpu == "venus" else r"^llvmpipe"
    if not names or not all(re.search(rx, n) for n in names):
        probs.append("ICD 给出的设备 %s 不匹配 %s" % (names or "（无）", rx))
    return {"gpu": gpu, "ok": not probs, "problems": probs, "devices": names}


def util(tsv, inputs):
    """Mean CPU % / RSS and GPU time per second of the QEMU process tree over launch.py's steady window."""
    try:
        win = json.loads(inputs.read_text()).get("window")
        rows = [x.split("\t") for x in tsv.read_text().splitlines()]
    except (OSError, ValueError):
        return {}
    head, rows = [h.lstrip("# ") for h in rows[0]], rows[1:]
    if not win or not rows:
        return {}
    ix = {k: i for i, k in enumerate(head)}
    need = ("realtime_ns", "tree_gpu_ns", "tree_cpu_pct", "tree_rss_kb")
    if not all(k in ix for k in need):
        return {"columns": head}
    # the window is CLOCK_MONOTONIC (launch.py mono()); the sampler stamps CLOCK_REALTIME: map by offset
    off = time.clock_gettime_ns(time.CLOCK_REALTIME) - time.clock_gettime_ns(time.CLOCK_MONOTONIC)
    lo, hi = win[0] + off, win[1] + off
    sel = []
    for r in rows:
        try:
            v = [float(r[ix[k]]) for k in need]
        except (ValueError, IndexError):
            continue
        if lo <= v[0] <= hi:
            sel.append(v)
    if len(sel) < 2:
        return {"samples": len(sel)}
    dt = (sel[-1][0] - sel[0][0]) / 1e9
    return {"samples": len(sel), "seconds": round(dt, 1),
            "gpu_ms_per_s": round((sel[-1][1] - sel[0][1]) / 1e6 / dt, 1) if dt > 0 else None,
            "cpu_pct_mean": round(sum(v[2] for v in sel) / len(sel), 1),
            "rss_mb_max": round(max(v[3] for v in sel) / 1024, 1)}


if __name__ == "__main__":
    main()
