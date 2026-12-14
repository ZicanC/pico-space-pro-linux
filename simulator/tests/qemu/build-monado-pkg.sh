#!/usr/bin/env bash
# 用 compositor/pkgs/monado-pico 的配方（只读）构建一份 monado-pico 包，产物放 simulator/out/pkg/。
#   从仓库根： tools/workspace.py run simulator/tests/qemu/build-monado-pkg.sh [--force]
# 用途：把当前驱动补丁（monado/pico-swan/patches）对应的驱动装进测试客体，不等 compositor 重建它的包和 rootfs。
# 做法和 compositor/pkgs/build-pkgs.sh 相同（psl-sdk 容器里跑它的 in-container/build.sh），只是输出目录是自己的，
# 容器名是 psl-sim-pkg；compositor 的目录、缓存都是只读挂载。
# Monado 源码树：MONADO_TREE（默认 $PSL_WORK/monado-pico/monado，也就是和仓库里的补丁一致的那棵）。
# 输入（配方目录、驱动源码、pico-copro）没变就跳过。产物：out/pkg/monado-pico-*.pkg.tar.zst 和解开的 out/pkg/root/。
# 2026-12-14 起退役（只给容器版的 run-vivian.sh 用）：带当前驱动补丁的 monado-pico 包现在由 psl build system 的
# compositor-pkgs 一步在 Builder VM 里构建（compositor/pkgs/build-pkgs.sh，输入变了才重编）。默认只打印替代命令；
# PSL_SIM_RUNNER=docker 时照旧在 psl-sdk 容器里构建。
set -euo pipefail
if [ "${PSL_SIM_RUNNER:-}" != docker ]; then
  cat >&2 <<'MSG'
build-monado-pkg.sh 已退役，默认不再运行（要 Docker 的 psl-sdk 镜像）。带当前驱动补丁的 monado-pico 包在 Builder VM 里构建：
  tools/workspace.py psl build system --only compositor-pkgs      # 产物 compositor/out/repo/，输入没变就跳过
仍要原来的容器版：PSL_SIM_RUNNER=docker tools/workspace.py run simulator/tests/qemu/build-monado-pkg.sh [--force]
MSG
  exit 2
fi
HERE="$(cd "$(dirname "$0")" && pwd -P)"
SIM_DIR="$(cd "$HERE/../.." && pwd -P)"
: "${PSL_WORK:=$(cd "$SIM_DIR/.." && pwd -P)}"
COMP_DIR="$PSL_WORK/compositor"; STAGEA_DIR="$PSL_WORK/stageA"
TREE="${MONADO_TREE:-$PSL_WORK/monado-pico/monado}"
OUT="$SIM_DIR/out/pkg"; mkdir -p "$OUT"
: "${DOCKER_CONFIG:=$SIM_DIR/out/dockercfg}"; mkdir -p "$DOCKER_CONFIG"; [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
export DOCKER_CONFIG
h=$( { cd "$PSL_WORK" && find compositor/pkgs/monado-pico compositor/pkgs/in-container pico-copro/src pico-copro/include -type f -not -name '.*' -print0 | LC_ALL=C sort -z | xargs -0 shasum -a 256
       cd "$TREE" && find src CMakeLists.txt cmake -type f -not -name '.*' -print0 | LC_ALL=C sort -z | xargs -0 shasum -a 256; } | shasum -a 256 | cut -d' ' -f1)
if [ "${1:-}" != --force ] && [ "$(cat "$OUT/inputs" 2>/dev/null)" = "$h" ] && ls "$OUT"/monado-pico-*.pkg.tar.zst >/dev/null 2>&1 && [ -x "$OUT/root/usr/bin/monado-service" ]; then
  echo "[pkg] 输入没变，跳过：$(for p in "$OUT"/monado-pico-*.pkg.tar.zst; do basename "$p"; done)" >&2
else
  rm -rf "${OUT:?}"/monado-pico-*.pkg.tar.zst "${OUT:?}/root" "${OUT:?}/inputs"
  docker run --rm --name psl-sim-pkg --platform linux/arm64 -u root -e JOBS="${JOBS:-4}" \
    -v "$COMP_DIR:/work/compositor:ro" -v "$TREE:/work/monado-pico/monado:ro" -v "$PSL_WORK/pico-copro:/work/pico-copro:ro" \
    -v "$STAGEA_DIR/rootfs/packages.lock:/stagea-lock:ro" -v "$COMP_DIR/cache/pkg:/cache/pkg:ro" -v "$STAGEA_DIR/cache/pkg:/cache-stagea:ro" \
    -v "$PSL_WORK/devtools/cache/pkg:/cache-devtools:ro" -v "$OUT:/out" \
    psl-sdk:latest bash -c 'bash /work/compositor/pkgs/in-container/build.sh monado-pico && mkdir -p /out/root && bsdtar -xf /out/monado-pico-*.pkg.tar.zst -C /out/root && chmod -R a+rX /out/root' 2>&1 | tee "$OUT/build.log" | tail -5 >&2
  echo "$h" > "$OUT/inputs"
fi
{ for p in "$OUT"/monado-pico-*.pkg.tar.zst; do basename "$p"; done; shasum -a 256 "$OUT"/monado-pico-*.pkg.tar.zst | cut -c1-16; shasum -a 256 "$OUT/root/usr/bin/monado-service" | cut -c1-16; } | paste -sd' ' - > "$OUT/pkg.txt"
cat "$OUT/pkg.txt" >&2
