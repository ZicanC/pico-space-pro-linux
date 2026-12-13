#!/usr/bin/env python3
"""M5.10 rutabaga/gfxstream route: boot a trusted test guest headless and run Vulkan checks in it.

Backends (--backend):
  gfxstream  QEMU built by build-host.sh with -device virtio-gpu-rutabaga-pci,gfxstream-vulkan=on;
             the guest loader only sees Mesa's gfxstream ICD (vulkan-gfxstream 26.3.1, injected
             through the 9p share), so a CPU fallback cannot pass as GPU: no other ICD is listed.
  lavapipe   Same guest, same QEMU binary, plain virtio-gpu-pci; the guest loader only sees
             lvp_icd (Mesa Lavapipe in the image). This is the forced CPU control.

The guest is the space desktop test image (read-only, snapshot=on) with the compositor test kernel
and stage A initramfs, as simulator/interactive/launch.py uses them. Its psl-comptest.service mounts
the share and runs <share>/guest/run.sh, then powers off. Nothing in the image is changed.

Usage (from the repo root):
  simulator/gpu/gfxstream/run-guest.py --backend gfxstream [--samples DIR] [--tag NAME] [--timeout 300]
  simulator/gpu/gfxstream/run-guest.py --backend lavapipe ...
Results: <build>/work/gpu/gfxstream/runs/<time>-<backend>[-tag]/ (serial.log, qemu.out, results/*).
"""
import argparse
import datetime
import json
import os
import pathlib
import shutil
import subprocess
import sys
import re
import shlex
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[2]
BUILD = pathlib.Path(os.environ.get("PSL_BUILD_DIR", REPO.parent / "pico-space-linux-build.nosync")).resolve()
WORK = BUILD / "work"
ROOT = pathlib.Path(os.environ.get("PSL_GFXSTREAM_ROOT", WORK / "gpu" / "gfxstream"))
PREFIX = ROOT / "prefix"

ART = {
    "kernel": WORK / "compositor/out/kernel/Image",
    "initrd": WORK / "stageA/out/initramfs/psl-initramfs.cpio.lz4",
    "rootfs": WORK / "desktop/out/rootfs/psl-desktop-rootfs-aarch64.ext4",
}
GUEST_ICD_PKG = ROOT / "guest" / "vulkan-gfxstream"     # extracted vulkan-gfxstream-1:26.3.1-3
MVK_ICD = pathlib.Path("/opt/homebrew/etc/vulkan/icd.d/MoltenVK_icd.json")
VK_LOADER = pathlib.Path("/opt/homebrew/lib/libvulkan.1.dylib")


def log(msg):
    print("[run-guest] %s" % msg, file=sys.stderr, flush=True)


def stage_share(share, backend, samples, guest_env):
    shutil.rmtree(share, ignore_errors=True)
    (share / "guest").mkdir(parents=True)
    (share / "results").mkdir()
    shutil.copy2(HERE / "guest-run.sh", share / "guest" / "run.sh")
    if backend == "gfxstream":
        icd = share / "icd"
        icd.mkdir()
        shutil.copy2(GUEST_ICD_PKG / "usr/lib/libvulkan_gfxstream.so", icd / "libvulkan_gfxstream.so")
        j = json.loads((GUEST_ICD_PKG / "usr/share/vulkan/icd.d/gfxstream_vk_icd.json").read_text())
        j["ICD"]["library_path"] = "/run/psl-comptest/icd/libvulkan_gfxstream.so"
        (icd / "gfxstream_vk_icd.json").write_text(json.dumps(j, indent=2) + "\n")
    for d in samples or []:
        shutil.copytree(d, share / "samples", dirs_exist_ok=True)
    env = {"PSL_GPU_BACKEND": backend}
    env.update(guest_env)
    (share / "guest" / "env").write_text("".join("%s=%s\n" % (k, shlex.quote(v)) for k, v in sorted(env.items())))


def host_env(a):
    env = dict(os.environ)
    if a.backend == "gfxstream":
        # Same settings gfxstream's own ANDROID_EMU_VK_ICD=moltenvk branch applies, but pinned here
        # to the Homebrew loader + MoltenVK ICD so nothing else on the host gets picked.
        env.update({
            "VK_DRIVER_FILES": str(MVK_ICD), "VK_ICD_FILENAMES": str(MVK_ICD),
            "ANDROID_EMU_VK_LOADER_PATH": str(VK_LOADER),
            "MVK_CONFIG_LOG_LEVEL": a.mvk_log,
            "MVK_CONFIG_VK_SEMAPHORE_SUPPORT_STYLE": "0",
            "MVK_CONFIG_USE_METAL_ARGUMENT_BUFFERS": "0",
            "MVK_CONFIG_USE_MTLHEAP": "1",
        })
        if a.verbose:
            env["ANDROID_EMUGL_VERBOSE"] = "1"
            env["RUST_LOG"] = "debug"
    return env


def qemu_argv(a, share, serial):
    q = PREFIX / "bin" / "qemu-system-aarch64"
    append = "console=ttyAMA0 panic=-1 psl.root=label:pslroot psl.comptest=gpu-%s" % a.backend
    if a.backend == "gfxstream":
        gpu = "virtio-gpu-rutabaga-pci,gfxstream-vulkan=on,hostmem=%s,wsi=%s" % (a.hostmem, a.wsi)
    else:
        gpu = "virtio-gpu-pci"
    machine = "virt" + (",highmem=on" if a.backend == "gfxstream" else "")
    return [str(q), "-L", str(ROOT / "src" / "qemu-11.1.4" / "pc-bios"), "-name", "psl-gpu-%s" % a.backend, "-M", machine, "-cpu", "host", "-accel", "hvf",
            "-smp", str(a.smp), "-m", str(a.mem),
            "-kernel", str(ART["kernel"]), "-initrd", str(ART["initrd"]), "-append", append,
            "-drive", "file=%s,format=raw,if=none,snapshot=on,id=d0" % ART["rootfs"],
            "-device", "virtio-blk-pci,drive=d0",
            "-device", gpu,
            "-fsdev", "local,id=share,path=%s,security_model=none" % share,
            "-device", "virtio-9p-pci,fsdev=share,mount_tag=pslshare",
            "-serial", "file:%s" % serial, "-monitor", "none", "-display", "none", "-no-reboot"]


class GpuSampler(threading.Thread):
    """Host-side evidence while the guest runs, all on the host clock (time.time()):
    - gpu.csv: per-process Metal GPU time of the QEMU process from IORegistry (AGXDeviceUserClient
      AppUsage[].accumulatedGPUTime, ns, summed over the process's command queues), its command
      queue count, the GPU's global "Device Utilization %", and QEMU's CPU% / RSS from ps.
    - phases.csv: host time at which each guest "PSL-GPU phase ..." console line appeared.
    Xcode/xctrace is not installed on this Mac, so this stands in for a Metal System Trace."""

    def __init__(self, pid, serial, out, interval):
        super().__init__(daemon=True)
        self.pid, self.serial, self.out, self.interval = pid, serial, out, interval
        self.stop = threading.Event()

    def gpu_ns(self):
        txt = subprocess.run(["ioreg", "-r", "-c", "AGXDeviceUserClient", "-w0", "-d", "1"],
                             capture_output=True, text=True).stdout
        total, queues = 0, 0
        for block in txt.split("+-o AGXDeviceUserClient")[1:]:
            m = re.search(r'"IOUserClientCreator" = "pid (\d+),', block)
            if not m or int(m.group(1)) != self.pid:
                continue
            total += sum(int(x) for x in re.findall(r'"accumulatedGPUTime"=(\d+)', block))
            q = re.search(r'"CommandQueueCount" = (\d+)', block)
            queues += int(q.group(1)) if q else 0
        return total, queues

    @staticmethod
    def dev_util():
        txt = subprocess.run(["ioreg", "-r", "-c", "AGXAccelerator", "-w0", "-d", "1"],
                             capture_output=True, text=True).stdout
        m = re.search(r'"Device Utilization %"=(\d+)', txt)
        return int(m.group(1)) if m else -1

    def cpu_rss(self):
        r = subprocess.run(["ps", "-o", "%cpu=,rss=", "-p", str(self.pid)], capture_output=True, text=True).stdout.split()
        return (float(r[0]), int(r[1])) if len(r) == 2 else (-1.0, -1)

    def run(self):
        seen = 0
        with open(self.out / "gpu.csv", "w") as g, open(self.out / "phases.csv", "w") as ph:
            g.write("t,qemu_gpu_ns,queues,device_util_pct,qemu_cpu_pct,qemu_rss_kb\n")
            ph.write("t,line\n")
            while not self.stop.is_set():
                t = time.time()
                ns, q = self.gpu_ns()
                cpu, rss = self.cpu_rss()
                g.write("%.3f,%d,%d,%d,%.1f,%d\n" % (t, ns, q, self.dev_util(), cpu, rss))
                try:
                    lines = self.serial.read_text(errors="replace").splitlines()
                except OSError:
                    lines = []
                for l in lines[seen:]:
                    if "PSL-GPU phase" in l:
                        ph.write("%.3f,%s\n" % (t, l.split("PSL-GPU phase", 1)[1].strip()))
                seen = len(lines)
                g.flush()
                ph.flush()
                self.stop.wait(self.interval)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--backend", choices=["gfxstream", "lavapipe"], required=True)
    ap.add_argument("--samples", action="append", help="directory copied into <share>/samples (repeatable): vkgpu-sample, vkext-probe")
    ap.add_argument("--tag", default="")
    ap.add_argument("--smp", type=int, default=4)
    ap.add_argument("--mem", type=int, default=4096)
    ap.add_argument("--hostmem", default="1G")
    ap.add_argument("--wsi", default="surfaceless")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--mvk-log", default="2")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--gpu-sample", type=float, default=0.0, metavar="SECONDS",
                    help="sample host GPU time of the QEMU process every SECONDS (gpu.csv, phases.csv)")
    ap.add_argument("--guest-env", action="append", default=[], help="KEY=VALUE for the guest run (repeatable)")
    a = ap.parse_args()

    for k, p in ART.items():
        if not p.is_file():
            sys.exit("缺 %s：%s" % (k, p))
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = ROOT / "runs" / ("%s-%s%s" % (stamp, a.backend, "-" + a.tag if a.tag else ""))
    out.mkdir(parents=True)
    share = out / "share"
    stage_share(share, a.backend, a.samples, dict(kv.split("=", 1) for kv in a.guest_env))
    serial = out / "serial.log"
    serial.write_text("")
    argv = qemu_argv(a, share, serial)
    (out / "qemu-argv.txt").write_text(" ".join(argv) + "\n")
    env = host_env(a)
    (out / "host-env.txt").write_text("".join("%s=%s\n" % (k, env[k]) for k in sorted(env)
                                              if k.startswith(("VK_", "MVK_", "ANDROID_EMU", "RUST_LOG"))))
    t0 = time.time()
    log("启动 %s（%s CPU，%s MB）→ %s" % (a.backend, a.smp, a.mem, out))
    with open(out / "qemu.out", "w") as qo:
        p = subprocess.Popen(argv, stdout=qo, stderr=subprocess.STDOUT, env=env)
        sampler = None
        if a.gpu_sample > 0:
            sampler = GpuSampler(p.pid, serial, out, a.gpu_sample)
            sampler.start()
        try:
            rc = p.wait(timeout=a.timeout)
        except subprocess.TimeoutExpired:
            log("超时 %.0f 秒，结束 QEMU" % a.timeout)
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
            rc = "timeout"
        if sampler:
            sampler.stop.set()
            sampler.join(timeout=5)
    dt = time.time() - t0
    shutil.copytree(share / "results", out / "results", dirs_exist_ok=True)
    (out / "run.json").write_text(json.dumps({"backend": a.backend, "qemu_rc": rc, "seconds": round(dt, 1),
                                              "argv": argv}, indent=2) + "\n")
    log("QEMU 退出 rc=%s，用时 %.1f 秒" % (rc, dt))
    for line in serial.read_text(errors="replace").splitlines():
        if "PSL-GPU" in line or "PSL-COMPTEST" in line:
            print(line)
    print(out)


if __name__ == "__main__":
    main()
