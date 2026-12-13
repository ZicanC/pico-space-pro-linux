#!/usr/bin/env python3
"""在 psl-compositor-tools 容器里运行：拉起 QEMU（TCG），跟着客体打在串口上的 "PSL-COMPTEST ..." 行做事：
  shot <名字> / shotwait <名字> <秒>  → 用 QMP screendump 把 QEMU 的显示输出（virtio-gpu 的扫描输出）存成 /share/results/<名字>.ppm，
                 再建 ack-<名字> 让客体继续
  burst-start <名字> / burst-stop <名字>  → 两者之间连续截屏（约每 0.5 秒一次），每次只留下最上面 16 行
                 （帧号标记带所在的位置），内容和上一张相同的不留：/share/results/<名字>-b<序号>.ppm
  exit ...     → 等 QEMU 自己关机退出
结束后串口全文在 /share/results/serial.log。退出码：0 = QEMU 正常走完；1 = 超时或 QEMU 异常退出。
通过与否不在这里判定（见 checks.py）。"""
import argparse, json, os, re, select, socket, subprocess, sys, time

ap = argparse.ArgumentParser()
ap.add_argument("--scenario", required=True)
ap.add_argument("--kernel", required=True); ap.add_argument("--initrd", required=True); ap.add_argument("--rootfs", required=True)
ap.add_argument("--share", default="/share")
ap.add_argument("--gpu", default="xres=1280,yres=720")
ap.add_argument("--append", default="")
ap.add_argument("--timeout", type=int, default=2400)
ap.add_argument("--smp", default="4"); ap.add_argument("--mem", default="3072")
# M5.8：Mac 上原生运行时 QMP 套接字放在短路径（macOS 的 UNIX 套接字路径上限 104 字节）；QEMU 用 PSL_QEMU 或 PATH 里的。
# 默认仍是 TCG（-cpu max）：截屏判据与容器里同一套；--accel hvf 只用来试速度（-cpu host）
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
argv = [QEMU, "-M", "virt"] + cpu_accel[:2] + ["-smp", a.smp, "-m", a.mem] + cpu_accel[2:] + ["-display", "none", "-serial", "stdio", "-monitor", "none",
        "-qmp", "unix:%s,server=on,wait=off" % qmp_path, "-nic", "none", "-no-reboot",
        "-kernel", a.kernel, "-initrd", a.initrd, "-append", cmdline,
        "-drive", "file=%s,format=raw,if=none,snapshot=on,id=d0" % a.rootfs, "-device", "virtio-blk-pci,drive=d0,romfile=",
        "-device", "virtio-keyboard-pci",
        "-fsdev", "local,id=share,path=%s,security_model=none" % a.share,
        "-device", "virtio-9p-pci,fsdev=share,mount_tag=pslshare"]
if a.gpu != "none":      # --gpu none：不带显卡（验证没有显示设备时的启动）
    argv += ["-device", "virtio-gpu-pci," + a.gpu]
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

def all_black(path):
    """PPM 的 64x64 采样点是否全为 (0,0,0)。"""
    try:
        with open(path, "rb") as f:
            data = f.read()
        m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", data)
        w, h = int(m.group(1)), int(m.group(2)); px = memoryview(data)[m.end():]
        for j in range(64):
            for i in range(64):
                o = ((h * (2 * j + 1) // 128) * w + w * (2 * i + 1) // 128) * 3
                if px[o] or px[o + 1] or px[o + 2]:
                    return False
        return True
    except Exception:
        return True

BURST_ROWS = 16
burst = None       # {"name", "n"（截屏次数）, "kept"（留下的张数）, "last"（上一张留下的内容）, "t"}

def burst_dump():
    """连拍中的一次截屏：只保留最上面 BURST_ROWS 行，和上一张不同才写盘。"""
    tmp = os.path.join(res, ".burst.ppm")
    rr = qmp_cmd("screendump", filename=tmp)
    burst["n"] += 1; burst["t"] = time.time()
    try:
        with open(tmp, "rb") as f:
            head = f.read(64)
            m = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", head)
            w, h = int(m.group(1)), int(m.group(2))
            f.seek(m.end()); rows = f.read(w * 3 * min(BURST_ROWS, h))
        os.remove(tmp)
    except Exception as e:
        print("[orchestrate] burst %s: 第 %d 次截屏失败 %s %s" % (burst["name"], burst["n"], rr.get("error", ""), e), flush=True); return
    strip = b"P6\n%d %d\n255\n" % (w, min(BURST_ROWS, h)) + rows
    if strip != burst["last"]:
        burst["last"] = strip
        with open(os.path.join(res, "%s-b%04d.ppm" % (burst["name"], burst["kept"])), "wb") as f:
            f.write(strip)
        burst["kept"] += 1

serial = open(os.path.join(res, "serial.log"), "wb")
buf = b""; state = "run"; rc = 1; exit_seen = None
pat = re.compile(rb"PSL-COMPTEST (\S+) ?(.*)$")
while True:
    left = a.timeout - (time.time() - t0)
    if left <= 0:
        print("[orchestrate] 超时（%ds），杀掉 QEMU" % a.timeout, flush=True); p.kill(); break
    if exit_seen and time.time() - exit_seen > 180:
        print("[orchestrate] 客体结束后 180 秒 QEMU 没有退出，杀掉", flush=True); p.kill(); rc = 0; break
    if burst and time.time() - burst["t"] >= 0.5:
        burst_dump()
    r, _, _ = select.select([p.stdout], [], [], min(left, 0.25 if burst else 5))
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
        print("[orchestrate %4ds] %s %s" % (time.time() - t0, verb, rest), flush=True)
        if verb in ("shot", "shotwait"):
            # shot <名字>：立即截屏。shotwait <名字> <秒>：每 4 秒截一次，直到画面不再是全黑（软件渲染下 XR 合成器
            # 一帧要几秒，客户端提交的帧要过一会儿才上屏），再等一拍后截最终的一张；到时间仍全黑就保留那张黑的，
            # 由 checks.py 判失败。这里只决定"什么时候截"，不决定通过与否。
            parts = rest.split()
            name = re.sub(r"[^A-Za-z0-9_.-]", "_", parts[0])
            out = os.path.join(res, name + ".ppm")
            rr = qmp_cmd("screendump", filename=out)
            if verb == "shotwait":
                deadline = time.time() + int(parts[1]); tries = 1
                while all_black(out) and time.time() < deadline:
                    time.sleep(4); rr = qmp_cmd("screendump", filename=out); tries += 1
                if not all_black(out):
                    time.sleep(6); rr = qmp_cmd("screendump", filename=out)
                print("[orchestrate] shotwait %s: 截了 %d 次，%s" % (name, tries, "仍全黑" if all_black(out) else "画面非黑"), flush=True)
            ok = "return" in rr and os.path.exists(out)
            print("[orchestrate] screendump %s: %s" % (name, "ok %d bytes" % os.path.getsize(out) if ok else rr), flush=True)
            open(os.path.join(res, "ack-" + name), "w").write("ok\n" if ok else "failed\n")
        elif verb == "burst-start":
            burst = {"name": re.sub(r"[^A-Za-z0-9_.-]", "_", rest.split()[0]), "n": 0, "kept": 0, "last": None, "t": 0}
        elif verb == "burst-stop" and burst:
            burst_dump()
            print("[orchestrate] burst %s: 截了 %d 次，留下 %d 张不同的" % (burst["name"], burst["n"], burst["kept"]), flush=True)
            open(os.path.join(res, "ack-%s-burst" % burst["name"]), "w").write("%d %d\n" % (burst["n"], burst["kept"]))
            burst = None
        elif verb == "exit":
            exit_seen = time.time()
p.wait()
serial.close()
if exit_seen and p.returncode == 0:
    rc = 0
print("[orchestrate] QEMU 退出码 %s，用时 %ds，结果 %s" % (p.returncode, time.time() - t0, "正常" if rc == 0 else "异常"), flush=True)
if a.qmp != "/tmp/qmp.sock" and os.path.exists(qmp_path):
    os.unlink(qmp_path)
sys.exit(rc)
