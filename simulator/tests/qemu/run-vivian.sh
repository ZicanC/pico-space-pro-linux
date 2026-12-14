#!/usr/bin/env bash
# M4 第六阶段：同一个房间应用，后端换成 QEMU 里的 Vivian 模型（Stage B），和 copro-sim 后端的结果比较。
#   从仓库根： tools/workspace.py run simulator/tests/qemu/run-vivian.sh
# 照 stages/stageB/docs/m4-replay.md 第 5 节：QEMU 用镜像 psl-emu-vivian-qemu:1 里的那个（vivian-ep 带 sim-replay=），
# 内核和模块用 stageb-qemu/out/export/emu-hmd（只读），12 个模块按 modules-b8.list 的顺序加载。
# 根文件系统是 compositor 的测试 rootfs（只读，snapshot）：自己的小 initramfs 加载模块后 chroot 进去，直接起
# monado-service（null 合成器，那个内核没有测试用的头显输出）和房间应用。systemd 和合成器不在这个场景里（第五阶段测过）。
# Monado 用 tests/qemu/build-monado-pkg.sh 构建的那一份包（带当前驱动补丁），叠在 rootfs 快照上；copro-sim 一侧的
# 对照也用同一份。录制是 scenarios/backend-tour.json（注视、手抓、手柄扳机 / 按键 / 摇杆、手柄抓取、头部丢失、
# 手柄断开、温度、瞳距）。一个 QEMU 进程只能放一遍录制，所以每个运行启动一次 QEMU，两次都是
# PICO_SWAN_SOURCE=device（对接清单写的配置）：device、device2（重复性）。
# QEMU 镜像固定在 Stage B 给的不可变标签上（不用 :1，它会被重新指向）；QEMU_IMAGE 可以换。标签和镜像号记进 base.txt。
# 产物 simulator/out/qemu/vivian/，汇总 summary.log，末行以 "M4 qemu vivian: CHECKS OK" 开头才算通过；
# 后面跟着两个后端之间逐条相同的流数和不同的流（不同的流逐条列在 DIFF 行里，不算失败，原因见 docs/qemu-vivian.md）。
# 2026-12-14 起退役：不用 Docker 的做法是 psl simtest --backend vivian-qemu（同一件事放进 psl 的虚拟设备：原生 QEMU 里的
# Vivian 模型回放录制，systemd、套接字激活的 Monado，检查项和 copro-sim 后端相同）。默认只打印替代命令；
# PSL_SIM_RUNNER=docker 时照旧跑这里的容器版（它多一项：同一次运行里和 copro-sim 后端逐条对照，见 docs/qemu-vivian.md）。
set -euo pipefail
if [ "${PSL_SIM_RUNNER:-}" != docker ]; then
  cat >&2 <<'MSG'
run-vivian.sh 已退役，默认不再运行（它要 Docker：monado-pico-build、psl-sim-tools、psl-emu-vivian-qemu 镜像）。
不用 Docker 的替代（Vivian 模型在原生 QEMU 里回放，psl 的虚拟设备）：
  tools/workspace.py psl simtest --backend vivian-qemu --scenario backend-tour
和 copro-sim 后端对照：同一个场景再跑一次 copro-sim 后端，用 psl-sim compare 比两次的 runs/run1：
  tools/workspace.py psl simtest --scenario backend-tour
  然后在构建副本（WORK）的根目录：
  simulator/tools/psl-sim compare devtools/out/simtest/<copro-sim 那次>/runs/run1 devtools/out/simtest/<vivian-qemu 那次>/runs/run1
  （两次要用同一个 monado-pico 包，也就是中间没有重新构建 compositor-pkgs，obs_views 才可比）
仍要原来的容器版：PSL_SIM_RUNNER=docker tools/workspace.py run simulator/tests/qemu/run-vivian.sh
MSG
  exit 2
fi
HERE="$(cd "$(dirname "$0")" && pwd -P)"
SIM_DIR="$(cd "$HERE/../.." && pwd -P)"
: "${PSL_WORK:=$(cd "$SIM_DIR/.." && pwd -P)}"
COMP_DIR="$PSL_WORK/compositor"; EXPORT="$PSL_WORK/stageb-qemu/out/export/emu-hmd"
OUT="$SIM_DIR/out/qemu/vivian"; RES="$OUT/share/results"
ROOTFS="$COMP_DIR/out/rootfs/psl-compositor-rootfs-aarch64.ext4"
REL=$(cat "$EXPORT/kernelrelease")
for f in "$ROOTFS" "$EXPORT/Image" "$EXPORT/modules-b8.list"; do [ -f "$f" ] || { echo "缺少 ${f}" >&2; exit 1; }; done
: "${DOCKER_CONFIG:=$SIM_DIR/out/dockercfg}"; mkdir -p "$DOCKER_CONFIG"; [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
export DOCKER_CONFIG
TOOLS_IMAGE=psl-sim-tools:2; QEMU_IMAGE="${QEMU_IMAGE:-psl-emu-vivian-qemu:m4repl-2026-12-12T11-20-00Z-1087c1bc1c95}"; PKG="$SIM_DIR/out/pkg"
log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }

"$HERE/build-monado-pkg.sh"
rm -rf "$OUT"; mkdir -p "$RES" "$OUT/share/guest"
cp -a "$PKG/root" "$OUT/share/pkgroot"; cp "$PKG/pkg.txt" "$OUT/pkg.txt"
cp "$HERE/guest/vivian.sh" "$OUT/share/guest/vivian.sh"

log "1/3 程序、录制、两个 copro-sim 对照（构建容器；客体用户态的原生回放）、initramfs"
docker run --rm --name psl-sim-prepare-vivian --platform linux/arm64 -v "$PSL_WORK":/src:ro -v monado-pico-build:/build \
  -v "$OUT":/out -e EYE_SIZE="${EYE_SIZE:-222x480}" -e SCENARIO="${SCENARIO:-backend-tour}" monado-pico-build sh /src/simulator/tests/qemu/prepare-in-container.sh 2>&1 | tee "$OUT/prepare.log"
docker image inspect "$TOOLS_IMAGE" >/dev/null 2>&1 || docker build --platform linux/arm64 -t "$TOOLS_IMAGE" "$HERE" >&2
docker run --rm --name psl-sim-native-vivian --privileged --platform linux/arm64 -v "$COMP_DIR/out/rootfs:/r:ro" -v "$OUT:/out" \
  -v "$PKG:/pkg:ro" -v "$HERE:/t:ro" "$TOOLS_IMAGE" sh /t/native-ref.sh psl-compositor-rootfs-aarch64.ext4 2>&1 | tee "$OUT/native.log"
docker run --rm --name psl-sim-initramfs --platform linux/arm64 -v "$EXPORT/lib/modules/$REL:/mod:ro" -v "$EXPORT:/lists:ro" \
  -v "$HERE:/t:ro" -v "$OUT:/out" "$TOOLS_IMAGE" sh /t/vivian/mkinitramfs.sh 2>&1 | tee "$OUT/initramfs.log"
{ echo "monado-pico $(cat "$OUT/pkg.txt")"; echo "qemu-image $QEMU_IMAGE $(docker image inspect "$QEMU_IMAGE" --format '{{.Id}}')"; echo "kernel $REL $(shasum -a 256 "$EXPORT/Image" | cut -c1-16)"; echo "rootfs $(cut -c1-16 "$COMP_DIR/out/rootfs/SHA256SUMS" | head -1)"
  docker run --rm --name psl-sim-qver "$QEMU_IMAGE" sh -c 'cat /opt/vivian-qemu/MODEL_BUILD 2>/dev/null | head -5; /opt/vivian-qemu/bin/qemu-system-aarch64 --version | head -1'; } > "$OUT/base.txt" 2>&1

log "2/3 QEMU（Vivian 模型）"
for run in ${RUNS:-device:device device2:device}; do
  name=${run%%:*}
  log "    $run"
  set +e
  docker run --rm --name "psl-sim-vivian-$name" --platform linux/arm64 \
    -v "$EXPORT:/k:ro" -v "$COMP_DIR/out/rootfs:/r:ro" -v "$OUT:/out" "$QEMU_IMAGE" \
    timeout "${QEMU_TIMEOUT:-3600}" /opt/vivian-qemu/bin/qemu-system-aarch64 -M virt,gic-version=3 -cpu max -smp 4 -m 4096 \
      -accel tcg,thread=multi -nodefaults -display none -serial stdio -no-reboot \
      -kernel /k/Image -initrd /out/initramfs.cpio.gz \
      -append "console=ttyAMA0 earlycon loglevel=4 cma=64M psl.sim=$run" \
      -device "vivian-ep,bus=pcie.0,addr=0x2,sim-replay=/out/share/sim/rec/replay.bin,transcript=/out/transcript-$name.txt" \
      -drive "file=/r/psl-compositor-rootfs-aarch64.ext4,format=raw,if=none,snapshot=on,id=d0" -device virtio-blk-pci,drive=d0 \
      -fsdev local,id=share,path=/out/share,security_model=none -device virtio-9p-pci,fsdev=share,mount_tag=pslshare \
      > "$OUT/serial-$name.log" 2>&1
  echo "qemu $name rc=$?" | tee -a "$OUT/qemu-rc.txt"
  set -e
  grep -a "PSL-SIM\|psl-sim-init" "$OUT/serial-$name.log" | tr -d '\r' | cut -c1-200 >&2 || true
done

log "3/3 判定"
"$HERE/judge-vivian.sh" "$OUT" 2>&1 | tee "$OUT/summary.log"
tail -1 "$OUT/summary.log" | grep "CHECKS OK" >/dev/null
