#!/usr/bin/env bash
# M4 在虚拟设备里：QEMU（TCG）客体 + 真正的合成器会话里回放一段录制，并判定。
#   从仓库根： tools/workspace.py run simulator/tests/qemu/run-qemu.sh [sim-window|sim-lease]
#     sim-window  头显连接器是合成器的普通输出，Monado 在 sway 里开全屏窗口（默认）
#     sim-lease   头显连接器带 non-desktop，Monado 经 DRM 租约上屏
# 不依赖 devtools：内核、initramfs、图形会话的测试 rootfs 用 compositor 和 stageA 已经构建好的产物（只读），
# 测试程序和录制经 9p 共享目录送进客体，单元的改动是运行时写的 drop-in（见 guest/run.sh）。
# 步骤：
#   1. 在 monado-pico 的构建容器里编出客体用的三个程序，生成录制，并在容器里回放一遍（对照甲：构建容器）；
#      再把客体的 rootfs 只读挂进一个容器，chroot 进去用客体的 monado-service 回放一遍（对照乙：同一套
#      用户态、原生 CPU、null 合成器；这一步的容器要 --privileged 才能挂 loop，镜像文件只读）
#   2. 起 QEMU：客体里回放同一段录制两次（第一次在三帧上停住，宿主对显示输出截屏）、再回放一段改过的
#   3. 在宿主上判定（psl-sim compare / check / check-render / check-screen）
# 产物：simulator/out/qemu/<场景>/（构建副本里，不入库），汇总 simulator/out/qemu/<场景>/summary.log，
# 末行 "M4 qemu <场景>: ALL OK" 才算通过。QEMU_TIMEOUT（秒，默认 10800）；KEEP_PPM=1 留下整幅截屏。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd -P)"
SIM_DIR="$(cd "$HERE/../.." && pwd -P)"
: "${PSL_WORK:=$(cd "$SIM_DIR/.." && pwd -P)}"
COMP_DIR="$PSL_WORK/compositor"; STAGEA_DIR="$PSL_WORK/stageA"
SC=${1:-sim-window}
case "$SC" in
  sim-window) APPEND="virtio_gpu.psl_hmd=1" ;;
  sim-lease)  APPEND="virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1" ;;
  *) echo "用法: run-qemu.sh [sim-window|sim-lease]" >&2; exit 2 ;;
esac
SCENARIO="${SCENARIO:-quick-grab}"                 # simulator/scenarios/<名字>.json；默认的短录制之外可以给 walk-look-grab（1023 帧）
OUT="$SIM_DIR/out/qemu/$SC"; [ "$SCENARIO" = quick-grab ] || OUT="$OUT-$SCENARIO"; RES="$OUT/share/results"
KERNEL="$COMP_DIR/out/kernel/Image"; INITRD="$STAGEA_DIR/out/initramfs/psl-initramfs.cpio.lz4"
ROOTFS="$COMP_DIR/out/rootfs/psl-compositor-rootfs-aarch64.ext4"
for f in "$KERNEL" "$INITRD" "$ROOTFS"; do [ -f "$f" ] || { echo "缺少 ${f}（compositor / stageA 的产物）" >&2; exit 1; }; done
: "${DOCKER_CONFIG:=$SIM_DIR/out/dockercfg}"; mkdir -p "$DOCKER_CONFIG"; [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
export DOCKER_CONFIG
TOOLS_IMAGE=psl-sim-tools:2
log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
PSL="python3 -B $SIM_DIR/tools/psl-sim"

rm -rf "$OUT"; mkdir -p "$RES" "$OUT/share/guest"
cp "$HERE/guest/run.sh" "$OUT/share/guest/run.sh"
SUM="$OUT/summary.log"; : > "$SUM"

log "1/3 客体用的程序、录制、容器里的对照运行"
docker run --rm --name psl-sim-prepare --platform linux/arm64 -v "$PSL_WORK":/src:ro -v monado-pico-build:/build \
  -v "$OUT":/out -e EYE_SIZE="${EYE_SIZE:-222x480}" -e SCENARIO="$SCENARIO" monado-pico-build sh /src/simulator/tests/qemu/prepare-in-container.sh 2>&1 | tee "$OUT/prepare.log"

docker image inspect "$TOOLS_IMAGE" >/dev/null 2>&1 || docker build --platform linux/arm64 -t "$TOOLS_IMAGE" "$HERE" >&2
docker run --rm --name "psl-sim-native-$SC" --privileged --platform linux/arm64 -v "$COMP_DIR/out/rootfs:/r:ro" -v "$OUT:/out" \
  -v "$HERE:/t:ro" "$TOOLS_IMAGE" sh /t/native-ref.sh psl-compositor-rootfs-aarch64.ext4 2>&1 | tee "$OUT/native.log"

log "2/3 QEMU（${SC}）"
{ echo "kernel $(shasum -a 256 "$KERNEL" | cut -c1-16)"; echo "rootfs $(cut -c1-16 "$COMP_DIR/out/rootfs/SHA256SUMS" | head -1)"
  grep -E '^(monado-pico|psl-compositor|psl-copro-sim|openxr|vulkan-swrast|mesa) ' "$COMP_DIR/out/rootfs/packages.manifest"; } > "$OUT/base.txt"
set +e
docker run --rm --name "psl-sim-qemu-$SC" --platform linux/arm64 \
  -v "$COMP_DIR/out/kernel:/k:ro" -v "$STAGEA_DIR/out/initramfs:/i:ro" -v "$COMP_DIR/out/rootfs:/r:ro" \
  -v "$OUT/share:/share" -v "$HERE:/t:ro" \
  "$TOOLS_IMAGE" python3 -B /t/orchestrate.py --scenario "$SC" --kernel /k/Image --initrd /i/psl-initramfs.cpio.lz4 \
     --rootfs /r/psl-compositor-rootfs-aarch64.ext4 --append "$APPEND" --timeout "${QEMU_TIMEOUT:-10800}" 2>&1 | tee "$OUT/qemu.log"
qrc=${PIPESTATUS[0]}
set -e

log "3/3 判定"
"$HERE/judge.sh" "$OUT" "$SC" "$qrc" 2>&1 | tee "$SUM"
tail -1 "$SUM" | grep -q "ALL OK"
