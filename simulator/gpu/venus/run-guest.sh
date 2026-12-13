#!/bin/bash
# M5.10 Venus：用 build-host.sh 构建的 QEMU（virtio-gpu-gl-pci,venus=on）启动无窗口客体，跑 vkgpu-sample。
#   simulator/gpu/venus/run-guest.sh [--name 名字] [--phases idle:10,compute:10,...] [--gpuargs --n,4194304,--rounds,64]
#                                    [--lvp] [--trace] [--kernel compositor|venus|<路径>] [--smp 4] [--mem 4096] [--hostmem 2G] [--timeout 1200]
# --kernel venus：kernel-job.sh 构建的内核变体（合成器测试内核 + VIRTIO_GPU_F_BLOB_ALIGNMENT 回移，WORK/gpu/venus/kernel/Image）。
#                 默认 compositor（WORK/compositor/out/kernel/Image，未打回移补丁：16K 页宿主上映射 blob 会失败）。
# --desktop venus|lvp [--seconds 60]：第 4 步。快速模式的空间桌面（simulator/interactive/guest/run.sh 原样运行，
#                 外面包一层 guest/desktop.sh 选 Monado 的 ICD），客体报就绪后保持这么多秒，截一张 QMP 屏，再关机。
#                 --cmd 脚本：就绪后放进共享目录 cmd/，客体（root）执行一次，输出在 results/cmd-<名字>.out。
# --share：第二轮，只测客体里跨进程共享图像（guest/vkshare-probe.c，Venus 和 Lavapipe 各跑一遍）。
# --stock-mesa：不带 mesa-job.sh 编的补丁版 libvulkan_virtio.so（用 ALARM 原包，复现第一轮的阻塞）。
# --cmp：离屏样例之后再按 rutabaga/gfxstream 路线的参数跑一遍 compute / render（两条路线同一张比较表）。
# --trace：把 mtltrace 注入宿主进程（每个 Metal 命令缓冲一行，带 GPU 起止时间，文件 mtl.<pid>），
#          同时用 gpu-sampler.py 采系统 GPU 利用率（gpu-util.tsv），开始和结束各记一次宿主负载（host-load.txt）。
# 客体：桌面测试镜像（只读，snapshot=on）+ 合成器测试内核 + 阶段 A initramfs；psl.comptest=venus 让测试包运行
# 共享目录里的 guest/run.sh。图形会话（psl-compositor.service）屏蔽掉：这一步只做离屏样例。
# 输出：WORK/gpu/venus/runs/<时间>-<名字>/（serial.log、qemu.log、results/、run.json）。
# 环境变量 PSL_VENUS_QEMU_ENV 里的赋值（空格分隔）原样加给 QEMU（例如 MVK_CONFIG_LOG_LEVEL=2）。
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../.." && pwd)
WORK=${PSL_WORK:-$(cd "$REPO/../pico-space-linux-build.nosync/work" && pwd)}
G=$WORK/gpu/venus
name=run; phases=; gpuargs=; lvp=0; trace=0; kernel=compositor; debug=0; desktop=; seconds=60; cmdfile=; cmp=0; share=0; stockmesa=0; smp=4; mem=4096; hostmem=2G; tmo=1200
while [ $# -gt 0 ]; do
  case $1 in
    --name) name=$2; shift 2 ;;
    --phases) phases=$2; shift 2 ;;
    --gpuargs) gpuargs=$2; shift 2 ;;
    --lvp) lvp=1; shift ;;
    --trace) trace=1; shift ;;
    --kernel) kernel=$2; shift 2 ;;
    --debug) debug=1; shift ;;
    --desktop) desktop=$2; shift 2 ;;
    --seconds) seconds=$2; shift 2 ;;
    --cmd) cmdfile=$2; shift 2 ;;
    --cmp) cmp=1; shift ;;
    --share) share=1; shift ;;
    --stock-mesa) stockmesa=1; shift ;;
    --smp) smp=$2; shift 2 ;;
    --mem) mem=$2; shift 2 ;;
    --hostmem) hostmem=$2; shift 2 ;;
    --timeout) tmo=$2; shift 2 ;;
    *) echo "未知参数 $1" >&2; exit 1 ;;
  esac
done
QEMU=$G/build/qemu/qemu-system-aarch64
SAMPLE=$WORK/gpu/samples/bin/vkgpu-sample
for f in "$QEMU" "$SAMPLE"; do [ -e "$f" ] || { echo "缺少 ${f}（先跑 build-host.sh / samples/build.sh）" >&2; exit 1; }; done

# 客体产物在别的会话可能被重建：拷一份（rootfs 用 APFS 克隆，不占空间）到 guest-artifacts，按内容哈希复用
A=$G/guest-artifacts; mkdir -p "$A"
snap() {   # snap <源> <名字>
  local src=$1 dst=$A/$2
  if [ ! -e "$dst" ] || [ "$(stat -f %m "$src")" != "$(cat "$dst.mtime" 2>/dev/null)" ]; then
    rm -f "$dst"; cp -c "$src" "$dst" 2>/dev/null || cp "$src" "$dst"; chmod a-w "$dst"
    stat -f %m "$src" > "$dst.mtime"; shasum -a 256 "$dst" | cut -d' ' -f1 > "$dst.sha256"
  fi
}
case $kernel in
  compositor) ksrc=$WORK/compositor/out/kernel/Image ;;
  venus) ksrc=$G/kernel/Image ;;
  *) ksrc=$kernel ;;
esac
[ -f "$ksrc" ] || { echo "没有内核 $ksrc" >&2; exit 1; }
kname=Image-$(basename "$(dirname "$ksrc")")
snap "$ksrc" "$kname"
snap "$WORK/stageA/out/initramfs/psl-initramfs.cpio.lz4" initramfs.cpio.lz4
snap "$WORK/desktop/out/rootfs/psl-desktop-rootfs-aarch64.ext4" rootfs.ext4

RUN=$G/runs/$(date +%Y%m%d-%H%M%S)-$name
SH=$RUN/share
mkdir -p "$SH/guest" "$SH/bin" "$SH/pkgs" "$SH/results"
# UNIX 套接字路径不能超过 104 字节：放到 /tmp 下
QMP=/tmp/psl-venus-$(id -u)/$name.qmp; mkdir -p "$(dirname "$QMP")"; rm -f "$QMP"
if [ -n "$desktop" ]; then
  cp "$HERE/guest/desktop.sh" "$SH/guest/run.sh"
  cp "$REPO/simulator/interactive/guest/run.sh" "$SH/guest/interactive-run.sh"
  cp "$WORK"/simulator/out/interactive/bin/{copro-sim,shim.so,psl-simdrive} "$SH/bin/"
else
  cp "$HERE/guest/run.sh" "$SH/guest/run.sh"
  cp "$SAMPLE" "$SH/bin/"
  # gfxstream 会话的跨设备共享探针（有就带上）
  [ -x "$WORK/gpu/gfxstream/bin/vkext-probe" ] && cp "$WORK/gpu/gfxstream/bin/vkext-probe" "$SH/bin/"
fi
cp "$G"/guest-pkgs/vulkan-virtio-*.pkg.tar.xz "$SH/pkgs/"
# 第二轮：mesa-job.sh 编的补丁版 Venus 驱动和跨进程探针（--stock-mesa 时不带，复现第一轮的阻塞）
[ "$stockmesa" = 0 ] && [ -f "$G/mesa/libvulkan_virtio.so" ] && cp "$G/mesa/libvulkan_virtio.so" "$SH/pkgs/"
[ -f "$G/mesa/vkshare-probe" ] && cp "$G/mesa/vkshare-probe" "$SH/bin/"     # 探针两种情况都带：原包下应报“不支持”
chmod -R a+rwX "$SH"

if [ -n "$desktop" ]; then
  append="console=ttyAMA0 panic=-1 psl.root=label:pslroot psl.comptest=interactive-fast psl.simsize=1280x720 psl.gpumonado=$desktop"
  gpudev="virtio-gpu-gl-pci,venus=on,blob=on,hostmem=$hostmem,xres=1280,yres=720"
  extra=(-device virtio-keyboard-pci -device virtio-mouse-pci)
else
  append="console=ttyAMA0 panic=-1 psl.root=label:pslroot psl.comptest=venus systemd.mask=psl-compositor.service"
  gpudev="virtio-gpu-gl-pci,venus=on,blob=on,hostmem=$hostmem,stats=on"
  extra=()
fi
[ -n "$phases" ] && append+=" psl.gpuphases=$phases"
[ -n "$gpuargs" ] && append+=" psl.gpuargs=$gpuargs"
[ "$lvp" = 1 ] && append+=" psl.gpulvp=1"
[ "$debug" = 1 ] && append+=" psl.gpudebug=1"
[ "$cmp" = 1 ] && append+=" psl.gpucmp=1"
[ "$share" = 1 ] && append+=" psl.gpushare=1"

argv=("$QEMU" -name "psl-venus-$name" -M virt -cpu host -accel hvf -smp "$smp" -m "$mem"
  -kernel "$A/$kname" -initrd "$A/initramfs.cpio.lz4" -append "$append"
  -drive "file=$A/rootfs.ext4,format=raw,if=none,snapshot=on,id=d0" -device "virtio-blk-pci,drive=d0"
  -device "$gpudev" ${extra[@]+"${extra[@]}"}
  -fsdev "local,id=share,path=$SH,security_model=none" -device "virtio-9p-pci,fsdev=share,mount_tag=pslshare"
  -display none -serial "file:$RUN/serial.log" -monitor none -no-reboot -d guest_errors -D "$RUN/qemu-guest-errors.log"
  -qmp "unix:$QMP,server=on,wait=off")

{
  echo "{"
  echo "  \"name\": \"$name\", \"started\": \"$(date -u +%FT%TZ)\","
  echo "  \"qemu\": \"$QEMU\", \"qemu_sha256\": \"$(shasum -a 256 "$QEMU" | cut -d' ' -f1)\","
  echo "  \"virglrenderer_sha256\": \"$(shasum -a 256 "$G/prefix/lib/libvirglrenderer.1.dylib" | cut -d' ' -f1)\","
  echo "  \"sample_sha256\": \"$(shasum -a 256 "$SAMPLE" | cut -d' ' -f1)\","
  echo "  \"kernel\": \"$ksrc\", \"kernel_sha256\": \"$(cat "$A/$kname.sha256")\", \"initramfs_sha256\": \"$(cat "$A/initramfs.cpio.lz4.sha256")\","
  echo "  \"rootfs_sha256\": \"$(cat "$A/rootfs.ext4.sha256")\","
  echo "  \"append\": \"$append\","
  echo "  \"trace\": $trace,"
  echo "  \"env\": \"${PSL_VENUS_QEMU_ENV:-}\""
  echo "}"
} > "$RUN/run.json"
printf '%q ' "${argv[@]}" > "$RUN/qemu-cmdline.txt"

echo "运行目录 $RUN"
t0=$(date +%s)
# MoltenVK 在 /opt/homebrew/lib：virglrenderer 按名字 dlopen libvulkan.dylib，dyld 的默认回退路径里没有它
tenv=()
hostload() { { echo "== $1 $(date -u +%FT%TZ)"; top -l 1 -n 12 -o cpu -stats pid,command,cpu,mem | tail -n 14
               echo "-- qemu"; pgrep -fl qemu-system || true; } >> "$RUN/host-load.txt" 2>&1; }
if [ "$trace" = 1 ]; then
  MT=$G/mtltrace/libpslmtltrace.dylib
  [ -e "$MT" ] || die_trace=1
  [ -z "${die_trace:-}" ] || { echo "缺少 ${MT}（build-host.sh 会构建）" >&2; exit 1; }
  tenv=(PSL_MTLTRACE="$RUN/mtl" DYLD_INSERT_LIBRARIES="$MT")
  hostload start
fi
# shellcheck disable=SC2086
env DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib ${tenv[@]+"${tenv[@]}"} ${PSL_VENUS_QEMU_ENV:-} "${argv[@]}" > "$RUN/qemu.log" 2>&1 &
qpid=$!
echo "$qpid" > "$RUN/qemu.pid"
[ "$trace" = 1 ] && { python3 "$HERE/gpu-sampler.py" "$qpid" "$RUN/gpu-util.tsv" 0.2 & }
if [ -n "$desktop" ]; then
  # 等客体就绪，保持 $seconds 秒，截屏，关机
  until grep -aq "PSL-COMPTEST ready" "$RUN/serial.log" 2>/dev/null || ! kill -0 "$qpid" 2>/dev/null \
        || [ $(( $(date +%s) - t0 )) -ge "$tmo" ]; do sleep 2; done
  if kill -0 "$qpid" 2>/dev/null && grep -aq "PSL-COMPTEST ready" "$RUN/serial.log"; then
    echo "客体就绪（$(( $(date +%s) - t0 )) 秒），保持 ${seconds} 秒"
    [ -n "$cmdfile" ] && { mkdir -p "$SH/cmd"; cp "$cmdfile" "$SH/cmd/"; chmod -R a+rwX "$SH/cmd"; }
    sleep "$seconds"
    cp "$SH/results/status.txt" "$RUN/status-at-end.txt" 2>/dev/null || true
    python3 "$HERE/qmp.py" "$QMP" screendump "$RUN/screen.ppm" || true
    python3 "$HERE/qmp.py" "$QMP" powerdown || true
    tmo=$(( $(date +%s) - t0 + 120 ))
  fi
fi
while kill -0 "$qpid" 2>/dev/null; do
  if [ $(( $(date +%s) - t0 )) -ge "$tmo" ]; then
    echo "超时 ${tmo}s，结束 QEMU" | tee -a "$RUN/qemu.log"; kill "$qpid"; sleep 3; kill -9 "$qpid" 2>/dev/null || true; break
  fi
  sleep 2
done
rc=0; wait "$qpid" 2>/dev/null || rc=$?
echo "QEMU 退出 rc=${rc}，用时 $(( $(date +%s) - t0 )) 秒"
ln -sfn share/results "$RUN/results"
if [ "$trace" = 1 ]; then
  hostload end
  [ -n "$phases" ] && python3 "$HERE/trace-summary.py" "$RUN" || true
fi
grep -a 'PSL-GPU' "$RUN/serial.log" || true
ln -sfn "$RUN" "$G/runs/latest"
