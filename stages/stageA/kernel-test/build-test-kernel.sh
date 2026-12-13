#!/usr/bin/env bash
# 编译 QEMU 测试用的 arm64 内核（主线 6.12.58，与原厂 GKI 同版本，配置模仿原厂 GKI 的关键缺项）。
# 只用于测试 initramfs / rootfs 逻辑，不会、也不能用在设备上。
# 后端（env.sh）：默认 Builder VM（builder/job.sh kernel，虚拟机自己的 GCC），PSL_BUILD_BACKEND=docker 用 debian 容器。
source "$(dirname "$0")/../env.sh"
V=${KERNEL_VERSION:-6.12.58}
K="$CACHE_DIR/kernel"; mkdir -p "$K"
for f in linux-$V.tar.xz linux-$V.tar.sign; do
  [ -f "$K/$f" ] || curl -fL --retry 5 -o "$K/$f" "https://cdn.kernel.org/pub/linux/kernel/v6.x/$f"
done
OUT="$OUT_DIR/test-kernel${KERNEL_VARIANT:+-$KERNEL_VARIANT}"; mkdir -p "$OUT"   # KERNEL_VARIANT=fhandle|devtmpfs|base：诊断变体
if [ "$PSL_BUILD_BACKEND" = builder ]; then
  # collect 按顶层项整体替换（mods/ 整个换成新的）
  vjob --collect "$(wrel "$OUT")" --name stagea-kernel kernel "$V" "${KERNEL_VARIANT:-}"
  exit $?
fi
"${DOCKER[@]}" volume create psl-stagea-kbuild >/dev/null
"${DOCKER[@]}" run --rm --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/kernel-test:/src:ro" -v "$CACHE_DIR:/cache:ro" \
  -v psl-stagea-kbuild:/build -v "$OUT:/out" "$DEBIAN_IMAGE" /src/in-container-build.sh "$V" "${KERNEL_VARIANT:-}"
