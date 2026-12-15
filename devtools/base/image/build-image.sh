#!/bin/bash
# 从基础层仓库 [psl] 构建系统镜像（base/DESIGN.md §6）。`psl image build --from-repo` 调用的就是这个脚本。
#   base/image/build-image.sh [--ext4] [--base-only] [--with-kernel] [--meta-order] [--allow-unsigned] [--out 目录]
#     --ext4        另外生成可写的开发根 psl-rootfs-aarch64.ext4（4 GiB 的稀疏文件）；默认只有 erofs(+verity)
#     --base-only   只装 psl-base（不装 psl-xr、linux-pico-swan、psl-keyring）：内容最接近 stageA 的镜像，比较用
#     --with-kernel 另外装自编内核包 linux-pico-swan（阶段 C / 可选；默认不装，镜像和虚拟设备不依赖它）
#     --meta-order  只把 [psl] 的包交给 pacman（pacman -S psl-base …），不先按 stageA 的顺序列 packages.txt 的包：
#                   包集合相同，但动态分配的系统用户的 UID 与 stageA 的镜像不同（base/README.md）
#     --allow-unsigned  本机有签名密钥（或锁里有 psl-keyring）而仓库没有签名时也构建——不加这个选项会失败：
#                   有密钥却出一个没验签的镜像，多半是重建之后忘了 psl repo sign。没有密钥时不需要它
#     --out 目录    输出目录（默认 out/image）
# 环境：PSL_DEV_AUTOLOGIN=0  正式镜像（去掉串口 root 自动登录和免密 sudo；默认 1 = 开发镜像）
# 装哪些包：psl-base；锁里有的话再加 psl-xr；加了 --with-kernel 而且锁里有的话再加 linux-pico-swan；仓库签了名而且锁里有 psl-keyring 时再加它
#           （按 psl repo list 的结果决定，不看仓库目录里碰巧有什么文件：锁里有而仓库里不完好的包是失败，不是“不装”）。
# 前提：psl repo build 已经构建好仓库（psl repo verify --strict 通过）；stageA 的锁定快照（cache/rootfs-lock-db、
#       cache/pkg）和宿主镜像 psl-alarm-host 在。只读取 stageA，不改它。
# 后端 PSL_BUILD_BACKEND（和 stageA 的 rootfs 构建相同）：
#   builder（默认，不用 Docker）  Builder VM 里 stageA/builder/job.sh alarm：锁定的引导 tarball 解开的目录代替
#                                  psl-alarm-host 镜像，每次一层新的 overlay（vrun.sh，root，要在新根里挂 /proc /sys /dev
#                                  再 chroot）；输出先写在虚拟机的缓存盘上，结束后取回输出目录（--out 要在 WORK 里）
#   docker                        一次性容器（psl-alarm-host 镜像，--privileged，没有网络）
# 根目录和中间文件都在容器（虚拟机）里，结束时删除；宿主上只写输出目录和 logs/base/image-build*.log。
set -uo pipefail
# Python（psl 的子进程）会把 C 的 LC_CTYPE 换成裸的 UTF-8：/bin/bash 3.2 在那个 locale 下把变量名后面紧跟的中文字节
# 当成变量名的一部分。这里的脚本不依赖 locale，去掉它
case "${LC_CTYPE:-}" in UTF-8|C.UTF-8) unset LC_CTYPE ;; esac
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT" || exit 1
WORK=${PSL_WORK:-$(cd "$ROOT/.." && pwd)}
STAGEA=${PSL_STAGEA:-$WORK/stageA}
EXT4=0
BASE_ONLY=0
WITH_KERNEL=0
META_ORDER=0
ALLOW_UNSIGNED=0
OUT=$ROOT/out/image
while [ $# -gt 0 ]; do
  case "$1" in
    --ext4) EXT4=1 ;;
    --base-only) BASE_ONLY=1 ;;
    --with-kernel) WITH_KERNEL=1 ;;
    --meta-order) META_ORDER=1 ;;
    --allow-unsigned) ALLOW_UNSIGNED=1 ;;
    --out) [ $# -ge 2 ] || { echo "--out 需要一个目录" >&2; exit 2; }; OUT=$2; shift ;;
    -h|--help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "未知参数：$1（--ext4、--base-only、--with-kernel、--meta-order、--allow-unsigned、--out 目录）" >&2; exit 2 ;;
  esac
  shift
done
mkdir -p "$OUT" logs/base out/tmp || exit 1
OUT=$(cd "$OUT" && pwd)
NAME=$(sed -n 's/^name *= *\([A-Za-z0-9_.-]*\).*/\1/p' base/repo.conf | head -1)
NAME=${NAME:-psl}
REPO=$ROOT/out/repo/$NAME
STAMP=$(date -u +%Y%m%d-%H%M%S)
LOG=logs/base/image-build-$STAMP.log
RAW=$(mktemp out/tmp/image-build-log.XXXXXX)
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$ROOT/out/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
PUB=
LOCKDIR=$OUT/.build.lock
HAVE_LOCK=0
cleanup() {
  [ -z "$PUB" ] || rm -rf "$PUB"
  [ -z "${PKGSTATE:-}" ] || rm -f "$PKGSTATE"
  [ $HAVE_LOCK = 0 ] || rm -rf "$LOCKDIR"
  # 日志里不留本机路径
  LC_ALL=C sed -e "s|$DOCKER_CONFIG|<DOCKER_CONFIG>|g" -e "s|$ROOT|<devtools>|g" -e "s|$WORK|<work>|g" -e "s|$HOME|~|g" "$RAW" > "$LOG"
  cp "$LOG" logs/base/image-build.log
  rm -f "$RAW"
  echo "日志：$LOG" >&2
}
trap cleanup EXIT
exec > >(tee "$RAW") 2>&1
say() { printf '[build-image %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { say "错误：$*"; echo "RESULT: FAIL"; exit 1; }

say "从仓库 [$NAME] 构建镜像 ${STAMP}（UTC）→ ${OUT#"$ROOT"/}"
# 同一个输出目录同一时间只有一次构建
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  pid=$(cat "$LOCKDIR/pid" 2>/dev/null || true)
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then die "另一次构建（进程 ${pid}）正在写 ${OUT#"$ROOT"/}"; fi
  say "去掉上一次构建被打断留下的锁"
  rm -rf "$LOCKDIR"; mkdir "$LOCKDIR" || die "建不了锁目录"
fi
HAVE_LOCK=1
echo $$ > "$LOCKDIR/pid"

for need in "$STAGEA/rootfs/rootfs.conf" "$STAGEA/rootfs/packages.lock" "$STAGEA/rootfs/packages.txt" "$STAGEA/rootfs/bootstrap.lock" \
            "$STAGEA/cache/rootfs-lock-db/core.db" "$STAGEA/cache/pkg"; do
  [ -e "$need" ] || die "缺少 stageA 的 ${need#"$STAGEA"/}：先在 stageA 里构建 rootfs（生成锁定的快照）"
done
[ -f "$REPO/$NAME.db" ] || die "没有仓库 out/repo/${NAME}：先 psl repo build"
# --strict：锁里有、包在仓库里但输入不在（没法核对它是否仍与输入相符）的包也算失败；并核对数据库所依据的元数据
./bin/psl repo verify --strict || die "仓库与锁不一致（psl repo verify --strict）：先 psl repo build（输入变了要加 --update-lock），签过名的再 psl repo sign"
# 每个包在锁里的版本和状态（名字 状态 版本）
PKGSTATE=$(mktemp out/tmp/image-build-state.XXXXXX)
./bin/psl repo list --json | python3 -c '
import json, sys
for p in json.load(sys.stdin)["packages"]:
    print(p["name"], p["state"], p.get("version") or "-")' > "$PKGSTATE" || die "psl repo list --json 失败"

SHA=$(sed -n 's/^ALARM_TARBALL_SHA256=//p' "$STAGEA/rootfs/bootstrap.lock" | head -1)
BACKEND=${PSL_BUILD_BACKEND:-builder}
case "$BACKEND" in
  builder)
    IMAGE="Builder VM（stageA/builder/job.sh alarm：引导 tarball ${SHA:0:12} 解开的目录）"
    [ -f "$STAGEA/cache/bootstrap/ArchLinuxARM-aarch64-latest.tar.gz" ] || die "没有引导 tarball：先运行 stageA 的 rootfs/fetch-bootstrap.sh"
    # wrel 路径：WORK 下的路径 → 相对 WORK 的路径（虚拟机里在 /psl/src/ 下）
    wrel() { case "$1" in "$WORK"/*) echo "${1#"$WORK"/}" ;; *) die "Builder VM 后端只能用 WORK（${WORK}）里的路径：$1" ;; esac; }
    wrel "$OUT" > /dev/null; wrel "$STAGEA" > /dev/null ;;
  docker)
    IMAGE=${PSL_IMAGE_HOST:-psl-alarm-host:${SHA:0:12}}
    docker image inspect "$IMAGE" >/dev/null 2>&1 || die "没有宿主镜像 ${IMAGE}：先运行 stageA 的 rootfs/fetch-bootstrap.sh" ;;
  *) die "PSL_BUILD_BACKEND=${BACKEND}：只能是 builder 或 docker" ;;
esac

# 锁里有这个包吗（有版本）。锁里有的包一定是完好的：上面的 verify --strict 已经保证了，这里再看一眼状态
locked() { awk -v n="$1" '$1 == n && $3 != "-" { f = 1 } END { exit !f }' "$PKGSTATE"; }
state_of() { awk -v n="$1" '$1 == n { print $2 }' "$PKGSTATE"; }
want_pkg() {
  if ! locked "$1"; then say "锁里没有 ${1}（$(state_of "$1")）：不装"; return 1; fi
  [ "$(state_of "$1")" = ok ] || die "锁里有 $1 但它的状态是 $(state_of "$1")：先 psl repo build"
  ls "$REPO"/"$1"-[0-9]*.pkg.tar.zst >/dev/null 2>&1 || die "锁里有 $1 但仓库目录里没有它的包文件"
}
targets=(psl-base)
locked psl-base && [ "$(state_of psl-base)" = ok ] || die "仓库里没有完好的 psl-base（psl repo list）"
vols=(-v "$ROOT/base/image/in-container:/img:ro" -v "$REPO:/repo:ro" -v "$STAGEA/rootfs:/src:ro"
      -v "$STAGEA/cache/rootfs-lock-db:/lockdb:ro" -v "$STAGEA/cache/pkg:/cache-a:ro" -v "$OUT:/out")
mkdir -p cache/pkg
vols+=(-v "$ROOT/cache/pkg:/cache-b:ro")
SIGNED=0
if [ -f out/keys/repo/pubkey.asc ] && [ -f out/keys/repo/fingerprint ] && [ -f "$REPO/$NAME.db.sig" ]; then
  SIGNED=1
  # 只把公开的两个文件给容器（密钥目录本身不挂）
  PUB=$(mktemp -d out/tmp/image-build-pub.XXXXXX)
  cp out/keys/repo/pubkey.asc out/keys/repo/fingerprint "$PUB/"
  chmod 755 "$PUB"; chmod 644 "$PUB"/*
  vols+=(-v "$ROOT/$PUB:/pub:ro")
  ./bin/psl repo verify --sigs || die "仓库的签名无效：psl repo sign"
else
  # 没签名。没有密钥时这是正常的（DESIGN §5）；有密钥（或锁里有 psl-keyring = 这个仓库本来是签名的）却没签名，
  # 多半是重建之后忘了 psl repo sign：要明确说 --allow-unsigned 才继续
  if [ -e out/keys/repo/pubkey.asc ] || [ -d out/keys/repo/private-keys-v1.d ] || locked psl-keyring; then
    [ $ALLOW_UNSIGNED = 1 ] || die "本机有仓库签名密钥（或锁里有 psl-keyring），但仓库没有签名（没有 $NAME.db.sig）：先 psl repo sign；确实要未签名的镜像就加 --allow-unsigned"
    say "警告：--allow-unsigned：有签名密钥但仓库没有签名，照样构建"
  fi
  say "仓库没有签名：[$NAME] 的包不验签，不装 psl-keyring；镜像的 /etc/pacman.conf 和 build-info.txt 里写明 repo_signed=0"
fi
if [ $BASE_ONLY = 0 ]; then
  if want_pkg psl-xr; then targets+=(psl-xr); fi
  if [ $WITH_KERNEL = 1 ]; then
    if want_pkg linux-pico-swan; then targets+=(linux-pico-swan); else die "--with-kernel：锁里没有 linux-pico-swan（kernel/out/psl 没有内核产物）"; fi
  fi
  if [ $SIGNED = 1 ]; then
    if want_pkg psl-keyring; then targets+=(psl-keyring); fi
  fi
fi
rm -f "$PKGSTATE"
say "宿主镜像 ${IMAGE}；要装的包：${targets[*]}；ext4：${EXT4}；开发镜像：${PSL_DEV_AUTOLOGIN:-1}；仓库签名：$([ $SIGNED = 1 ] && echo 已签名、验签 || echo 未签名)"
df -k "$ROOT" | awk 'NR == 2 { printf "开始时磁盘可用：%.1f GiB\n", $4 / 1048576 }'

envs=(-e PSL_REPO_NAME="$NAME" -e PSL_IMAGE_META_ORDER="$META_ORDER" -e PSL_IMAGE_EXT4="$EXT4" -e PSL_DEV_AUTOLOGIN="${PSL_DEV_AUTOLOGIN:-1}")
if [ "$BACKEND" = docker ]; then
  docker run --rm --init --pull never --privileged --platform linux/arm64 --network none --name "psl-base-image-$$" \
    "${envs[@]}" "${vols[@]}" "$IMAGE" bash /img/mkimage.sh "${targets[@]}"
  rc=$?
else
  # 同样的挂载换成 job.sh alarm 的写法（-v 相对 WORK）；/out 先写在缓存盘上（--out-local），成功后取回 $OUT
  jargs=()
  set -- "${vols[@]}"
  while [ $# -gt 0 ]; do
    spec=$2; shift 2
    host=${spec%%:*}; rest=${spec#*:}
    if [ "$rest" = /out ]; then jargs+=(--out-local /out); else jargs+=(-v "$(wrel "$host"):$rest"); fi
  done
  (cd "$WORK/devtools" && PSL_WORK="$WORK" python3 bin/psl builder job --start --name "psl-base-image-$$" \
     --collect "$(wrel "$OUT")" stageA/builder/job.sh alarm "${jargs[@]}" "${envs[@]}" -- bash /img/mkimage.sh "${targets[@]}")
  rc=$?
fi
[ $rc = 0 ] || die "容器里的构建失败（退出码 ${rc}）"
if [ "$BACKEND" = builder ] && [ $EXT4 = 0 ] && [ -e "$OUT/psl-rootfs-aarch64.ext4" ]; then
  # mkimage.sh 在 docker 里直接写 $OUT，会自己去掉；虚拟机里它写的是空的缓存目录，这一步在宿主上补
  say "去掉上一次构建留下的 ext4（与新的 SHA256SUMS 对不上）"; rm -f "$OUT/psl-rootfs-aarch64.ext4" "$OUT/e2fsck.log"
fi
# 镜像只读（容器里已经 chmod 过，但 Docker Desktop 的文件共享不一定把权限位带到宿主）
chmod 444 "$OUT"/psl-rootfs-aarch64.erofs
[ $EXT4 = 0 ] || chmod 444 "$OUT"/psl-rootfs-aarch64.ext4
if command -v sha256sum >/dev/null 2>&1; then SUMCHECK=(sha256sum -c); else SUMCHECK=(shasum -a 256 -c); fi
(cd "$OUT" && "${SUMCHECK[@]}" SHA256SUMS >/dev/null) || die "输出目录里的文件与 SHA256SUMS 不符"
cat "$OUT/SHA256SUMS"; cat "$OUT/build-info.txt"
if [ $SIGNED = 1 ]; then say "镜像来自已签名的仓库（包都验过签）"; else say "注意：镜像来自未签名的仓库（[$NAME] 的包没有验签）"; fi
df -k "$ROOT" | awk 'NR == 2 { printf "结束时磁盘可用：%.1f GiB\n", $4 / 1048576 }'
echo "RESULT: PASS"
