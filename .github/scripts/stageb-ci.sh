#!/usr/bin/env bash
# stages/stageB 里不需要原厂固件的检查。CI 和本地复现用同一个脚本（在仓库根目录运行）：
#
#   .github/scripts/stageb-ci.sh tools       tnorm/tdiff 自测（selftest.py）+ compare.sh 合成用例（run-compare.sh）
#   .github/scripts/stageb-ci.sh svc-unit    SERVICES 模块主机单测（ASan + UBSan），在 debian:trixie 容器里编译运行
#   .github/scripts/stageb-ci.sh qemu        构建 QEMU 11.1.4 + vivian-ep 设备模型，跑 10 个 qtest、svc-unit、tools 自测
#                                            （重：要 psl-stageb-base 镜像和约 15 分钟；CI 里只手动触发）
#
# 原厂提取物的路径（PSL_WORK、PSL_FS_DIR 等）都指向空的临时目录，证明这些步骤不读原厂文件。
# 日志写到 ${PSL_CI_LOGS:-$PWD/.ci-build/stageb-logs}，不覆盖仓库里的 stages/stageB/logs。
set -euo pipefail
ROOT=$(pwd -P)
SB=$ROOT/stages/stageB
[ -f "$SB/env.sh" ] || { echo "在仓库根目录运行" >&2; exit 2; }
CI=${PSL_CI_BUILD:-$ROOT/.ci-build}
# CI 的阶段 B 检查用 Docker 后端（psl-stageb-base 镜像、Docker 卷）：本地默认不用 Docker，stages/stageB/env.sh 只在
# 明确选了 Docker 时才让 docker / drun 运行
export PSL_STAGEB_RUNNER=docker
export LOG_DIR=${PSL_CI_LOGS:-$CI/stageb-logs}
export OUT_DIR=$CI/stageb-out CACHE_DIR=$CI/stageb-cache
EMPTY=$CI/no-firmware
export PSL_WORK=$EMPTY PSL_FS_DIR=$EMPTY/fs PSL_APEX_DIR=$EMPTY/apex
export PSL_KERNEL_TARBALL=$EMPTY/kcache/linux-6.12.58.tar.xz PSL_KERNEL_TARSIGN=$EMPTY/kcache/linux-6.12.58.tar.sign
mkdir -p "$LOG_DIR" "$OUT_DIR" "$CACHE_DIR" "$EMPTY"/{fs,apex,kcache,re,6.3.1-b19307}

case "${1:-}" in
  tools)
    python3 -I -W error "$SB/qemu/test/tools-selftest/selftest.py" | tail -n 3
    bash "$SB/qemu/test/tools-selftest/run-compare.sh" --log ci-tools-compare
    ;;
  svc-unit)
    # 容器内的步骤直接取自 qemu/test/svc-unit/run.sh（heredoc EOS 之间），不复制一份，免得两边走样
    script=$(sed -n "/<<'EOS'/,/^EOS\$/p" "$SB/qemu/test/svc-unit/run.sh" | sed '1d;$d')
    [ -n "$script" ] || { echo "没从 svc-unit/run.sh 里取到容器脚本" >&2; exit 1; }
    # /stageb 可写（单测会写 transcript 到 /stageb/out/...）：用一份临时拷贝，不碰工作区
    rm -rf "$CI/stageb-copy"; mkdir -p "$CI/stageb-copy"
    (cd "$SB" && tar --exclude=./logs --exclude=./out --exclude=./cache -cf - .) | tar -xf - -C "$CI/stageb-copy"
    docker run --rm -v "$CI/stageb-copy:/stageb" -e OVL_REL=qemu/overlay debian:trixie bash -c '
      set -e
      apt-get update -qq >/dev/null
      DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends gcc libc6-dev libglib2.0-dev pkg-config >/dev/null
      bash -c "$0"' "$script" 2>&1 | tee "$LOG_DIR/ci-svcunit.log"
    exit "${PIPESTATUS[0]}"
    ;;
  qemu)
    export QEMU_VOLUME=${QEMU_VOLUME:-psl-stageb-qemu-ci}
    case "$QEMU_VOLUME" in psl-stageb-qemu-?*) ;; *) echo "QEMU_VOLUME 要用 psl-stageb-qemu-<名字>（不动默认卷）" >&2; exit 2 ;; esac
    # qtest 脚本把日志写到 stages/stageB/logs、transcript 写到 out/：在临时拷贝里跑，不碰工作区。
    # 下载缓存（QEMU 源码包）必须在 stageB 目录里面（fetch-qemu.sh 在容器里按 /stageb/cache 验签），
    # 所以拷贝里的 cache/ 跨次保留，CI 缓存的就是 .ci-build/stageb-qemu-copy/cache/qemu
    W=$CI/stageb-qemu-copy
    mkdir -p "$W"
    find "$W" -mindepth 1 -maxdepth 1 ! -name cache -exec rm -rf {} +
    (cd "$SB" && tar --exclude=./logs --exclude=./out --exclude=./cache -cf - .) | tar -xf - -C "$W"
    mkdir -p "$W/logs"
    unset LOG_DIR OUT_DIR CACHE_DIR
    cd "$W"
    bash qemu/build-qemu.sh
    rc=0
    bash qemu/test/run-all.sh ci-qtest 2 || rc=$?
    mkdir -p "${PSL_CI_LOGS:-$CI/stageb-logs}"
    cp logs/ci-qtest-*.log logs/qemu-build-last-*.log "${PSL_CI_LOGS:-$CI/stageb-logs}/" 2>/dev/null || true
    # 设备模型身份：overlay 树必须与冻结的 MODEL_VERSION 一致；二进制哈希依赖工具镜像里的编译器版本，只作提示
    bash qemu/test/p3/model-version.sh > "${PSL_CI_LOGS:-$CI/stageb-logs}/ci-model-version.txt"
    want=$(sed -n 's/^overlay_tree_sha256=//p' qemu/MODEL_VERSION)
    got=$(sed -n 's/^overlay_tree_sha256=//p' "${PSL_CI_LOGS:-$CI/stageb-logs}/ci-model-version.txt")
    wantb=$(sed -n 's/^qemu_binary_sha256=//p' qemu/MODEL_VERSION)
    gotb=$(sed -n 's/^qemu_binary_sha256=//p' "${PSL_CI_LOGS:-$CI/stageb-logs}/ci-model-version.txt")
    echo "overlay 树 sha256：MODEL_VERSION $want，本次 $got"
    echo "QEMU 二进制 sha256：MODEL_VERSION $wantb，本次 $gotb"
    [ "$want" = "$got" ] || { echo "overlay 树和 qemu/MODEL_VERSION 不一致（改了设备模型却没更新冻结记录？）"; rc=1; }
    if [ "$wantb" != "$gotb" ] && [ "${GITHUB_ACTIONS:-}" = true ]; then
      echo "::warning::QEMU 二进制哈希与 MODEL_VERSION 不同（工具镜像的编译器版本不同时属正常）"
    fi
    exit $rc
    ;;
  *) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
