#!/usr/bin/env python3
"""在宿主上（默认，原生 QEMU）或 psl-sim-tools 容器里运行：拉起 QEMU（TCG），跟着客体打在串口上的 "PSL-COMPTEST ..." 行做事：
  shot <名字>   → 用 QMP screendump 把 QEMU 的显示输出（virtio-gpu 的扫描输出，也就是合成器上屏的画面）
                  存成 /share/results/<名字>.ppm，再建 ack-<名字> 让客体继续
  exit ...      → 等 QEMU 自己关机退出
结束后串口全文在 /share/results/serial.log。退出码：0 = QEMU 正常走完；1 = 超时或 QEMU 异常退出。
通过与否不在这里判定。做法沿用 compositor/tests/in-container/orchestrate.py（客体里的入口 psl-comptest.service
也是 compositor 的测试包提供的）。"""
import argparse, json, os, re, select, socket, subprocess, sys, time

ap = argparse.ArgumentParser()
ap.add_argument("--scenario", required=True)
ap.add_argument("--kernel", required=True); ap.add_argument("--initrd", required=True); ap.add_argument("--rootfs", required=True)
ap.add_argument("--share", default="/share")
ap.add_argument("--gpu", default="xres=1280,yres=720")
ap.add_argument("--append", default="")
ap.add_argument("--timeout", type=int, default=10800)
ap.add_argument("--smp", default="4"); ap.add_argument("--mem", default="4096")
# Mac 上原生运行时 QMP 套接字放在短路径（macOS 的 UNIX 套接字路径上限 104 字节）；QEMU 用 PSL_QEMU 或 PATH 里的。
# 默认 TCG（-cpu max）：截屏判据按 TCG 定；--accel hvf 只用来试速度（-cpu host）。做法同 compositor 的 orchestrate.py
ap.add_argument("--qmp", default="/tmp/qmp.sock")
ap.add_argument("--accel", default="tcg", choices=("tcg", "hvf"))
a = ap.parse_args()
QEMU = os.environ.get("PSL_QEMU") or "qemu-system-aarch64"

res = os.path.join(a.share, "results")
os.makedirs(res, exist_ok=True)
qmp_path = a.qmp
if os.path.exists(qmp_path):
    os.unlink(qmp_path)
cmdline = ("console=ttyAMA0 panic=-1 psl.root=label:pslroot psl.comptest=%s %s" % (a.scenario, a.append)).strip()
cpu_accel = ["-cpu", "max,pauth-impdef=on", "-accel", "tcg,thread=multi"] if a.accel == "tcg" else ["-cpu", "host", "-accel", "hvf"]
argv = [QEMU, "-M", "virt"] + cpu_accel[:2] + ["-smp", a.smp, "-m", a.mem] + cpu_accel[2:] + [
        "-display", "none", "-serial", "stdio", "-monitor", "none",
        "-qmp", "unix:%s,server=on,wait=off" % qmp_path, "-nic", "none", "-no-reboot",
        "-kernel", a.kernel, "-initrd", a.initrd, "-append", cmdline,
        "-drive", "file=%s,format=raw,if=none,snapshot=on,id=d0" % a.rootfs, "-device", "virtio-blk-pci,drive=d0,romfile=",
        "-fsdev", "local,id=share,path=%s,security_model=none" % a.share,
        "-device", "virtio-9p-pci,fsdev=share,mount_tag=pslshare",
        "-device", "virtio-gpu-pci," + a.gpu]
with open(os.path.join(res, "qemu-cmdline.txt"), "w") as f:
    f.write(" ".join(argv) + "\n")
    f.write(subprocess.run([QEMU, "--version"], capture_output=True, text=True).stdout.splitlines()[0] + "\n")
print("[orchestrate] cmdline:", cmdline, flush=True)
t0 = time.time()
p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
qmp = None

def qmp_cmd(cmd, **args):
    global qmp
    if qmp is None:
        for _ in range(100):
            try:
                s = socket.socket(socket.AF_UNIX); s.connect(qmp_path); qmp = s.makefile("rwb", buffering=0); break
            except OSError:
                time.sleep(0.1)
        json.loads(qmp.readline())                       # greeting
        qmp.write(json.dumps({"execute": "qmp_capabilities"}).encode() + b"\n"); json.loads(qmp.readline())
    qmp.write(json.dumps({"execute": cmd, "arguments": args}).encode() + b"\n")
    while True:
        r = json.loads(qmp.readline())
        if "return" in r or "error" in r:
            return r

serial = open(os.path.join(res, "serial.log"), "wb")
buf = b""; rc = 1; exit_seen = None
pat = re.compile(rb"PSL-COMPTEST (\S+) ?(.*)$")
while True:
    left = a.timeout - (time.time() - t0)
    if left <= 0:
        print("[orchestrate] 超时（%ds），杀掉 QEMU" % a.timeout, flush=True); p.kill(); break
    if exit_seen and time.time() - exit_seen > 180:
        print("[orchestrate] 客体结束后 180 秒 QEMU 没有退出，杀掉", flush=True); p.kill(); rc = 0; break
    r, _, _ = select.select([p.stdout], [], [], min(left, 5))
    if not r:
        if p.poll() is not None: break
        continue
    chunk = os.read(p.stdout.fileno(), 65536)
    if not chunk:
        break
    serial.write(chunk); serial.flush(); buf += chunk
    while b"\n" in buf:
        line, buf = buf.split(b"\n", 1)
        m = pat.search(line.rstrip(b"\r"))
        if not m:
            continue
        verb, rest = m.group(1).decode(), m.group(2).decode(errors="replace").strip()
        print("[orchestrate %5ds] %s %s" % (time.time() - t0, verb, rest), flush=True)
        if verb == "shot":
            name = re.sub(r"[^A-Za-z0-9_.-]", "_", rest.split()[0])
            out = os.path.join(res, name + ".ppm")
            rr = qmp_cmd("screendump", filename=out)
            ok = "return" in rr and os.path.exists(out)
            print("[orchestrate] screendump %s: %s" % (name, "ok %d bytes" % os.path.getsize(out) if ok else rr), flush=True)
            open(os.path.join(res, "ack-" + name), "w").write("ok\n" if ok else "failed\n")
        elif verb == "exit":
            exit_seen = time.time()
p.wait()
serial.close()
if exit_seen and p.returncode == 0:
    rc = 0
print("[orchestrate] QEMU 退出码 %s，用时 %ds，结果 %s" % (p.returncode, time.time() - t0, "正常" if rc == 0 else "异常"), flush=True)
sys.exit(rc)
