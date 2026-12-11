#!/usr/bin/env bash
# monado/pico-swan 的 CI 步骤：在固定的 Monado 提交上打补丁，用 docker/Dockerfile 的环境编译并测试。
# CI 和本地复现用的是同一个脚本（在仓库根目录运行）：
#
#   .github/scripts/monado-ci.sh image          构建镜像 psl-ci-monado（docker/Dockerfile；CI 里由 buildx 带缓存构建）
#   .github/scripts/monado-ci.sh patch          浅克隆 Monado v25.1.0 到 monado/pico-swan/monado，核对提交号，apply-patch.sh
#   .github/scripts/monado-ci.sh build          容器内 docker/build.sh：cmake + ninja + ctest
#   .github/scripts/monado-ci.sh tests          容器内 docker/run-tests.sh：两种配置的 tests_pico_swan
#   .github/scripts/monado-ci.sh sim            容器内 docker/run-sim.sh：copro-sim 隐藏测试 + sim 源的 monado-service 冒烟
#   .github/scripts/monado-ci.sh service        容器内 docker/run-service.sh：合成源的 monado-service 冒烟
#
# 挂载方式和 docker/run.sh 相同（/src/monado-pico、/src/pico-copro 只读，/build 可写），只是把仓库里的
# 目录对应到 work 目录的布局；构建目录默认在 ${PSL_CI_BUILD:-$PWD/.ci-build/monado}。
set -euo pipefail
MONADO_URL=https://gitlab.freedesktop.org/monado/monado.git
MONADO_TAG=v25.1.0
MONADO_COMMIT=3b450e37b624f5edea366492ee2d267d673a35aa   # 与 apply-patch.sh 相同
IMAGE=${PSL_CI_MONADO_IMAGE:-psl-ci-monado}
ROOT=$(pwd -P)
PS=$ROOT/monado/pico-swan
BUILD=${PSL_CI_BUILD:-$ROOT/.ci-build/monado}
[ -f "$PS/apply-patch.sh" ] || { echo "在仓库根目录运行" >&2; exit 2; }

grep -q "$MONADO_COMMIT" "$PS/apply-patch.sh" || {
  echo "apply-patch.sh 里的 Monado 提交不是 $MONADO_COMMIT：同步更新本脚本" >&2; exit 1; }

drun() {
  mkdir -p "$BUILD"
  docker run --rm \
    -v "$PS:/src/monado-pico:ro" -v "$ROOT/lib/pico-copro:/src/pico-copro:ro" -v "$BUILD:/build" \
    -w /build "$IMAGE" "$@"
}

case "${1:-}" in
  image)
    docker build -t "$IMAGE" "$PS/docker"
    ;;
  patch)
    if [ ! -d "$PS/monado/.git" ]; then
      git clone -q --depth 1 --branch "$MONADO_TAG" "$MONADO_URL" "$PS/monado"
    fi
    got=$(git -C "$PS/monado" rev-parse HEAD)
    [ "$got" = "$MONADO_COMMIT" ] || { echo "标签 $MONADO_TAG 指向 $got，不是固定的 $MONADO_COMMIT" >&2; exit 1; }
    sh "$PS/apply-patch.sh" "$PS/monado"
    git -C "$PS/monado" status --short | head -30
    ;;
  build)   drun sh /src/monado-pico/docker/build.sh ;;
  tests)   drun sh /src/monado-pico/docker/run-tests.sh ;;
  sim)     drun sh /src/monado-pico/docker/run-sim.sh ;;
  service) drun sh /src/monado-pico/docker/run-service.sh 6 ;;
  *) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
