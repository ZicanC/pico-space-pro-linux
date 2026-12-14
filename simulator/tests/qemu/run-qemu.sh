#!/usr/bin/env bash
# M4 在虚拟设备里：QEMU（TCG）客体 + 真正的合成器会话里回放一段录制，并判定。
#   从仓库根： tools/workspace.py run simulator/tests/qemu/run-qemu.sh [sim-window|sim-lease]
#     sim-window  头显连接器是合成器的普通输出，Monado 在 sway 里开全屏窗口（默认）
#     sim-lease   头显连接器带 non-desktop，Monado 经 DRM 租约上屏
# 不依赖 devtools：内核、initramfs、图形会话的测试 rootfs 用 compositor 和 stageA 已经构建好的产物（只读），
# 测试程序和录制经 9p 共享目录送进客体，单元的改动是运行时写的 drop-in（见 guest/run.sh）。
# 步骤：
#   1. 在 monado-pico 的构建环境里编出客体用的三个程序，生成录制，并在那里回放一遍（对照甲：构建环境）；
#      再把客体的 rootfs 只读挂上，chroot 进去用客体的 monado-service 回放一遍（对照乙：同一套
#      用户态、原生 CPU、null 合成器；要能挂 loop，镜像文件只读）
#   2. 起 QEMU：客体里回放同一段录制两次（第一次在三帧上停住，宿主对显示输出截屏）、再回放一段改过的
#   3. 在宿主上判定（psl-sim compare / check / check-render / check-screen）
# 运行方式 PSL_SIM_RUNNER：
#   builder（默认，不用 Docker）  第 1 步在 Builder VM 的 SDK 根里（psl builder sdk-run；构建目录是 psl monado test 的
#                                vol monado-pico-build，要先 psl monado test 编好 Monado）；第 2 步宿主上原生的
#                                qemu-system-aarch64（Homebrew，PSL_QEMU 可换；默认 TCG，和容器里同样的参数，QEMU_ACCEL=hvf
#                                只用来试速度）
#   docker                       原来的容器：monado-pico-build、psl-sim-tools:2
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
RUNNER="${PSL_SIM_RUNNER:-builder}"
case "$RUNNER" in
  builder)
    QEMU_BIN="${PSL_QEMU:-qemu-system-aarch64}"
    command -v "$QEMU_BIN" >/dev/null || { echo "没有 ${QEMU_BIN}（brew install qemu，或用 PSL_QEMU 指定）" >&2; exit 1; } ;;
  docker)
    : "${DOCKER_CONFIG:=$SIM_DIR/out/dockercfg}"; mkdir -p "$DOCKER_CONFIG"; [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
    export DOCKER_CONFIG ;;
  *) echo "PSL_SIM_RUNNER=${RUNNER}：只能是 builder 或 docker" >&2; exit 2 ;;
esac
TOOLS_IMAGE=psl-sim-tools:2
# sdkrun [psl builder sdk-run 的选项…] -- 命令…：Builder VM 的 SDK 根上的一次性 chroot（虚拟机没开时自动开、用完关）
sdkrun() { python3 "$PSL_WORK/devtools/bin/psl" builder sdk-run --root --no-caches "$@"; }
log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }

rm -rf "$OUT"; mkdir -p "$RES" "$OUT/share/guest"
cp "$HERE/guest/run.sh" "$OUT/share/guest/run.sh"
SUM="$OUT/summary.log"; : > "$SUM"

log "1/3 客体用的程序、录制、构建环境里的对照运行（${RUNNER}）"
if [ "$RUNNER" = builder ]; then
  # 挂载点和下面的容器相同。可写的目录只用 out 方式（开始是空的、结束后只并回新写的东西）：不能把 $OUT 整个
  # rw 挂进去 —— rw 结束时会用开始时拷进去的旧副本覆盖宿主上的同名文件，tee 正在写的 prepare.log / native.log 就丢了
  EYE_SIZE="${EYE_SIZE:-222x480}" SCENARIO="$SCENARIO" sdkrun --name psl-sim-prepare -w /build -v "$PSL_WORK:/src:ro" \
    -v monado-pico-build:/build:vol -v "$OUT:/out:out" -e EYE_SIZE -e SCENARIO \
    -- sh /src/simulator/tests/qemu/prepare-in-container.sh 2>&1 | tee "$OUT/prepare.log"
  # 客体的 rootfs 在 9p 上只读：loop 挂载只能只读（native-ref.sh 本来就是 ro,noload + tmpfs 上层）。
  # native-ref.sh 只读 /out/share/sim、只写 /out/native
  sdkrun --name "psl-sim-native-$SC" --privileged -w / -v "$COMP_DIR/out/rootfs:/r:ro" -v "$OUT/share:/out/share:ro" \
    -v "$OUT/native:/out/native:out" -v "$HERE:/t:ro" \
    -- sh /t/native-ref.sh psl-compositor-rootfs-aarch64.ext4 2>&1 | tee "$OUT/native.log"
else
  docker run --rm --name psl-sim-prepare --platform linux/arm64 -v "$PSL_WORK":/src:ro -v monado-pico-build:/build \
    -v "$OUT":/out -e EYE_SIZE="${EYE_SIZE:-222x480}" -e SCENARIO="$SCENARIO" monado-pico-build sh /src/simulator/tests/qemu/prepare-in-container.sh 2>&1 | tee "$OUT/prepare.log"

  docker image inspect "$TOOLS_IMAGE" >/dev/null 2>&1 || docker build --platform linux/arm64 -t "$TOOLS_IMAGE" "$HERE" >&2
  docker run --rm --name "psl-sim-native-$SC" --privileged --platform linux/arm64 -v "$COMP_DIR/out/rootfs:/r:ro" -v "$OUT:/out" \
    -v "$HERE:/t:ro" "$TOOLS_IMAGE" sh /t/native-ref.sh psl-compositor-rootfs-aarch64.ext4 2>&1 | tee "$OUT/native.log"
fi

log "2/3 QEMU（${SC}）"
{ echo "kernel $(shasum -a 256 "$KERNEL" | cut -c1-16)"; echo "rootfs $(cut -c1-16 "$COMP_DIR/out/rootfs/SHA256SUMS" | head -1)"
  grep -E '^(monado-pico|psl-compositor|psl-copro-sim|openxr|vulkan-swrast|mesa) ' "$COMP_DIR/out/rootfs/packages.manifest"; } > "$OUT/base.txt"
set +e
if [ "$RUNNER" = builder ]; then
  PSL_QEMU="$QEMU_BIN" python3 -B "$HERE/orchestrate.py" --scenario "$SC" --kernel "$KERNEL" --initrd "$INITRD" --rootfs "$ROOTFS" \
     --share "$OUT/share" --qmp "/tmp/psl-sim-$$.sock" --accel "${QEMU_ACCEL:-tcg}" --append "$APPEND" \
     --timeout "${QEMU_TIMEOUT:-10800}" 2>&1 | tee "$OUT/qemu.log"
  qrc=${PIPESTATUS[0]}
else
  docker run --rm --name "psl-sim-qemu-$SC" --platform linux/arm64 \
    -v "$COMP_DIR/out/kernel:/k:ro" -v "$STAGEA_DIR/out/initramfs:/i:ro" -v "$COMP_DIR/out/rootfs:/r:ro" \
    -v "$OUT/share:/share" -v "$HERE:/t:ro" \
    "$TOOLS_IMAGE" python3 -B /t/orchestrate.py --scenario "$SC" --kernel /k/Image --initrd /i/psl-initramfs.cpio.lz4 \
       --rootfs /r/psl-compositor-rootfs-aarch64.ext4 --append "$APPEND" --timeout "${QEMU_TIMEOUT:-10800}" 2>&1 | tee "$OUT/qemu.log"
  qrc=${PIPESTATUS[0]}
fi
set -e

log "3/3 判定"
"$HERE/judge.sh" "$OUT" "$SC" "$qrc" 2>&1 | tee "$SUM"
tail -1 "$SUM" | grep "ALL OK" >/dev/null
