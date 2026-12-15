#!/bin/bash
# 真实仓库的安装测试（base/DESIGN.md §3、§5）：在一次性 SDK 环境里（默认 Builder VM 的 SDK 根，PSL_BUILD_BACKEND=docker 时
# SDK 镜像；见 base/tests/sdkctr.sh。root，没有网络，不用 --privileged）
# 从 [psl]（out/repo/psl）+ 锁定的 ALARM 快照把 psl-base、psl-xr（有密钥时再加 psl-keyring）装进空根，核对
#   - pacman 验签通过（有密钥时 [psl] 用 SigLevel = Required；ALARM 的包也验签）
#   - psl-base 的依赖闭包 = stageA/rootfs/packages.lock + 本仓库的系统包
#   - overlay 的每个文件都到位：内容、权限、属主、所属的包；与 stageA 镜像的 tree.list 一致
#   - 安装脚本和 hook 的结果（divert 的文件、gen-unit-overrides）；preset-all 之后要恢复的链接
# 前提：psl repo build 已经构建好仓库（psl repo verify 通过）。不改仓库，不留下任何文件（根目录在容器里）。
# 日志：logs/base/install-check.log（另存一份带时间的）。用法：base/tests/install-check.sh
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT" || exit 1
WORK=${PSL_WORK:-$(cd "$ROOT/.." && pwd)}
mkdir -p logs/base out/tmp
STAMP=$(date -u +%Y%m%d-%H%M%S)
LOG=logs/base/install-check-$STAMP.log
RAW=$(mktemp out/tmp/install-check-log.XXXXXX)
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$ROOT/out/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
# shellcheck disable=SC2034  # base/tests/sdkctr.sh 的 docker 运行方式用它
IMAGE=${PSL_SDK_IMAGE:-psl-sdk:latest}
. base/tests/sdkctr.sh
PUB=
cleanup() {
  sdkctr_vm_end
  [ -z "$PUB" ] || rm -rf "$PUB"
  # 日志里不留本机路径
  sed -e "s|$DOCKER_CONFIG|<DOCKER_CONFIG>|g" -e "s|$ROOT|<devtools>|g" -e "s|$WORK|<work>|g" -e "s|$HOME|~|g" "$RAW" > "$LOG"
  cp "$LOG" logs/base/install-check.log
  rm -f "$RAW"
  echo "日志：$LOG"
}
trap cleanup EXIT
exec > >(tee "$RAW") 2>&1

echo "psl 仓库安装测试 ${STAMP}（UTC），$(sdkctr_desc)"
for need in "$WORK/stageA/cache/rootfs-lock-db/core.db" "$WORK/stageA/cache/pkg" "$WORK/stageA/rootfs/overlay" \
            "$WORK/stageA/rootfs/packages.lock" out/repo/psl/psl.db; do
  [ -e "$need" ] || { echo "缺少 ${need#"$WORK"/}：先构建 stageA 的 rootfs（锁定的快照）和 psl repo build"; echo "RESULT: SKIP"; exit 77; }
done
if ! ./bin/psl repo verify; then echo "仓库与锁不一致：先 psl repo build"; echo "RESULT: FAIL"; exit 1; fi
./bin/psl repo list

targets=(psl-base)
if compgen -G 'out/repo/psl/psl-xr-*.pkg.tar.zst' >/dev/null; then targets+=(psl-xr); fi
vols=(-v "$ROOT/base/tests/in-container:/t/tests:ro" -v "$ROOT/out/repo/psl:/t/repo:ro"
      -v "$WORK/stageA/cache/rootfs-lock-db:/t/lockdb:ro" -v "$WORK/stageA/cache/pkg:/t/cache-a:ro"
      -v "$ROOT/cache/pkg:/t/cache-b:ro" -v "$WORK/stageA/rootfs:/t/rootfs:ro" -v "$ROOT/base/pkgs:/t/pkgs:ro")
[ ! -f "$WORK/stageA/out/rootfs/tree.list" ] || vols+=(-v "$WORK/stageA/out/rootfs/tree.list:/t/tree.list:ro")
if [ -f out/keys/repo/pubkey.asc ] && [ -f out/repo/psl/psl.db.sig ]; then
  # 只把公开的两个文件给容器（密钥目录本身不挂）
  PUB=$(mktemp -d out/tmp/install-check-pub.XXXXXX)
  cp out/keys/repo/pubkey.asc out/keys/repo/fingerprint "$PUB/"
  chmod 755 "$PUB"; chmod 644 "$PUB"/*
  vols+=(-v "$ROOT/$PUB:/t/pub:ro")
  if compgen -G 'out/repo/psl/psl-keyring-*.pkg.tar.zst' >/dev/null; then targets+=(psl-keyring); fi
else
  echo "仓库没有签名（没有 out/keys/repo 或没有 psl.db.sig）：不验签，不装 psl-keyring"
fi
df -k "$ROOT" | awk 'NR == 2 { printf "开始时磁盘可用：%.1f GiB\n", $4 / 1048576 }'
sdkctr_vm_begin || { echo "RESULT: SKIP"; exit 77; }
sdkctr --root "${vols[@]}" -- bash /t/tests/install-check.sh psl "${targets[@]}"
rc=$?
df -k "$ROOT" | awk 'NR == 2 { printf "结束时磁盘可用：%.1f GiB\n", $4 / 1048576 }'
exit $rc
