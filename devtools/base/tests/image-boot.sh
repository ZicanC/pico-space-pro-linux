#!/bin/bash
# 把从仓库构建的镜像在模拟器里启动一次，到 systemd running（base/DESIGN.md §6）。
#   base/tests/image-boot.sh [--image 目录] [--keep-ext4]
# 模拟器（psl emu）的根是可写的 ext4（内核命令行 psl.root=label:pslroot），所以这里用镜像目录里的
# psl-rootfs-aarch64.ext4：没有的话先 `base/image/build-image.sh --ext4` 建出来，测试结束时再用不带 --ext4 的构建
# 去掉它（--keep-ext4 保留）。erofs 槽镜像的启动（只读根 + verity + 按槽的 /var）要 stageA 的 QEMU 测试素材，
# 这里不测。
# 做法：不改 psl emu，也不碰 stageA——在 out/tmp 下搭一个只有软链接的目录当作 PSL_STAGEA（out/rootfs 指向镜像目录，
# 内核、initramfs、rootfs.conf 指向真正的 stageA），用专用实例 psl-base-image（后端 none，SSH 端口 2262，
# PSL_BASE_BOOT_SSH_PORT 可换）启动；结束时 psl emu reset 删除实例，默认目标恢复原样。
# 同一时间只起一个模拟器：已有别的 psl emu 实例在运行时不启动（RESULT: SKIP，退出码 77）。
# 日志：logs/base/image-boot.log（另存一份带时间的）。
set -uo pipefail
# Python（psl 的子进程）会把 C 的 LC_CTYPE 换成裸的 UTF-8：/bin/bash 3.2 在那个 locale 下把变量名后面紧跟的中文字节
# 当成变量名的一部分。这里的脚本不依赖 locale，去掉它
case "${LC_CTYPE:-}" in UTF-8|C.UTF-8) unset LC_CTYPE ;; esac
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT" || exit 1
WORK=${PSL_WORK:-$(cd "$ROOT/.." && pwd)}
REAL_STAGEA=${PSL_STAGEA:-$WORK/stageA}
IMG=$ROOT/out/image
KEEP_EXT4=0
while [ $# -gt 0 ]; do
  case "$1" in
    --image) [ $# -ge 2 ] || { echo "--image 需要一个目录" >&2; exit 2; }; IMG=$(cd "$2" && pwd) || exit 2; shift ;;
    --keep-ext4) KEEP_EXT4=1 ;;
    *) echo "未知参数：$1（--image 目录、--keep-ext4）" >&2; exit 2 ;;
  esac
  shift
done
mkdir -p logs/base out/tmp
STAMP=$(date -u +%Y%m%d-%H%M%S)
LOG=logs/base/image-boot-$STAMP.log
RAW=$(mktemp out/tmp/image-boot-log.XXXXXX)
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$ROOT/out/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
NAME=psl-base-image
PORT=${PSL_BASE_BOOT_SSH_PORT:-2262}
TARGET=emu:$NAME
FAKE=
STARTED=0
BUILT_EXT4=0
ORIG_DEFAULT=$(python3 -c 'from psl import target as T; d = T.registry_default(); print(d if d else "")' 2>/dev/null || true)
fails=0
ok() { echo "PASS: $*"; }
ko() { echo "FAIL: $*"; fails=$((fails + 1)); }
cleanup() {
  if [ $STARTED = 1 ]; then
    echo "--- 清理：删除实例 $NAME"
    PSL_STAGEA="$FAKE" ./bin/psl emu reset --name "$NAME" --force 2>&1 | tail -3
    python3 -c 'import sys
from psl import target as T
orig = sys.argv[1] or None
if T.registry_default() != orig:
    T.restore_default(orig)' "$ORIG_DEFAULT" 2>/dev/null || true
  fi
  [ -z "$FAKE" ] || rm -rf "$FAKE"
  if [ $BUILT_EXT4 = 1 ] && [ $KEEP_EXT4 = 0 ] && [ "$IMG" = "$ROOT/out/image" ]; then
    echo "--- 清理：重新构建（不带 --ext4），去掉这次测试建的 ext4"
    PSL_STAGEA="$REAL_STAGEA" bash base/image/build-image.sh 2>&1 | grep -E '去掉上一次|错误' || true
    if [ -e "$IMG/psl-rootfs-aarch64.ext4" ]; then echo "WARNING: 没能去掉 ${IMG#"$ROOT"/}/psl-rootfs-aarch64.ext4（手动运行 bin/psl image build --from-repo）"; fi
  fi
  LC_ALL=C sed -e "s|$DOCKER_CONFIG|<DOCKER_CONFIG>|g" -e "s|$ROOT|<devtools>|g" -e "s|$WORK|<work>|g" -e "s|$HOME|~|g" "$RAW" > "$LOG"
  cp "$LOG" logs/base/image-boot.log
  rm -f "$RAW"
  echo "日志：$LOG"
}
trap cleanup EXIT
exec > >(tee "$RAW") 2>&1

echo "仓库镜像的启动测试 ${STAMP}（UTC）：实例 ${NAME}，SSH 端口 $PORT"
for need in "$REAL_STAGEA/out/test-kernel/Image" "$REAL_STAGEA/out/initramfs/psl-initramfs.cpio.lz4" "$REAL_STAGEA/rootfs/rootfs.conf"; do
  [ -e "$need" ] || { echo "缺少 stageA 的 ${need#"$REAL_STAGEA"/}（模拟器要用 stageA 的测试内核和 initramfs）"; echo "RESULT: SKIP"; exit 77; }
done
# 正在运行的 psl emu 实例（原生进程和 docker 容器都算；psl emu list 只在有 docker 实例时才问 Docker）
others=$(./bin/psl emu list 2>/dev/null | awk '$2 == "运行中" { print $1 }' | xargs)
if [ -n "$others" ]; then
  echo "已有模拟器实例在运行（${others}）：同一时间只起一个，这次不启动"; echo "RESULT: SKIP"; exit 77
fi
if [ ! -f "$IMG/psl-rootfs-aarch64.ext4" ]; then
  [ "$IMG" = "$ROOT/out/image" ] || { echo "$IMG 里没有 psl-rootfs-aarch64.ext4（用 --ext4 构建）"; echo "RESULT: FAIL"; exit 1; }
  echo "--- out/image 里没有 ext4：先构建（--ext4）"
  bash base/image/build-image.sh --ext4 2>&1 | grep -E '^\[|RESULT|ext4' || true
  [ -f "$IMG/psl-rootfs-aarch64.ext4" ] || { echo "构建 ext4 失败（logs/base/image-build.log）"; echo "RESULT: FAIL"; exit 1; }
  BUILT_EXT4=1
fi
grep -q '  psl-rootfs-aarch64.ext4$' "$IMG/SHA256SUMS" || { echo "$IMG/SHA256SUMS 里没有 ext4 的记录"; echo "RESULT: FAIL"; exit 1; }
sed 's/^/  | /' "$IMG/build-info.txt"

# 只有软链接的“stageA”：out/rootfs → 镜像目录，其余 → 真正的 stageA（只读取）
FAKE=$(mktemp -d out/tmp/image-boot-stagea.XXXXXX)
FAKE=$ROOT/$FAKE
mkdir -p "$FAKE/out"
ln -s "$IMG" "$FAKE/out/rootfs"
ln -s "$REAL_STAGEA/out/test-kernel" "$FAKE/out/test-kernel"
ln -s "$REAL_STAGEA/out/initramfs" "$FAKE/out/initramfs"
ln -s "$REAL_STAGEA/rootfs" "$FAKE/rootfs"
[ ! -d "$REAL_STAGEA/cache" ] || ln -s "$REAL_STAGEA/cache" "$FAKE/cache"
export PSL_STAGEA="$FAKE"
guest() { PSL_TARGET=$TARGET ./bin/psl shell -t "$TARGET" -- "$@"; }

echo "--- 启动（TCG；机器忙时要几分钟）"
STARTED=1
t0=$(date +%s)
if ./bin/psl emu start --fresh --name "$NAME" --backend none --ssh-port "$PORT" --timeout "${PSL_BASE_BOOT_TIMEOUT:-1200}"; then
  ok "psl emu start：SSH 可用（$(( $(date +%s) - t0 )) 秒）"
else
  ko "psl emu start 失败"
  echo "串口日志末尾："; tail -40 "out/emu/$NAME/serial.log" 2>/dev/null | tr -d '\r' | sed 's/\x1b\[[0-9;?]*[a-zA-Z]//g'
  echo "RESULT: FAIL"; exit 1
fi

state=$(guest 'timeout 600 systemctl is-system-running --wait' 2>/dev/null | head -1 | tr -d '\r')
failed=$(guest 'systemctl --failed --no-legend --plain' 2>/dev/null | awk '{print $1}' | xargs)
if [ "$state" = running ]; then ok "systemctl is-system-running：running（没有失败的单元）"
else ko "systemctl is-system-running：${state:-没有输出}；失败的单元：${failed:-无}"; guest 'systemctl --failed --no-pager; journalctl -b -p err --no-pager | tail -30' 2>/dev/null; fi

info=$(guest 'cat /usr/lib/psl/image-info; echo root=$(findmnt -no SOURCE,FSTYPE,OPTIONS / | cut -c1-60); echo kernel=$(uname -r); echo marker=$(cat /etc/psl/emulator)' 2>/dev/null | tr -d '\r')
echo "$info" | sed 's/^/  | /'
want_ver=$(sed -n 's/^image_version=\([^ ]*\).*/\1/p' "$IMG/build-info.txt")
grep -qx "IMAGE_VERSION=$want_ver" <<<"$info" && ok "/usr/lib/psl/image-info 的 IMAGE_VERSION = build-info.txt 的 $want_ver" || ko "image-info 的版本不是 $want_ver"
grep -q '^root=.*ext4' <<<"$info" && ok "根是 ext4（卷标 pslroot 的开发根）" || ko "根不是 ext4"
grep -qx 'marker=none' <<<"$info" && ok "连到的是刚启动的实例（/etc/psl/emulator = none）" || ko "/etc/psl/emulator 不是 none"

# 包：客体里 pacman -Q 的结果 = packages.manifest
guest 'pacman -Q 2>/dev/null' | tr -d '\r' | LC_ALL=C sort > "$FAKE/guest-pkgs"
grep -v '^#' "$IMG/packages.manifest" | LC_ALL=C sort > "$FAKE/want-pkgs"
if cmp -s "$FAKE/guest-pkgs" "$FAKE/want-pkgs"; then ok "客体里 pacman -Q = packages.manifest（$(wc -l < "$FAKE/want-pkgs" | xargs) 个包）"
else ko "客体里的包与 packages.manifest 不同"; diff "$FAKE/guest-pkgs" "$FAKE/want-pkgs" | head; fi
repo_pkgs=$(sed -n 's/^repo_packages=//p' "$IMG/build-info.txt" | sed -E 's/-[^ -]+-[^ -]+( |$)/ /g')
# -Qk 只看文件在不在：镜像把所有 mtime 统一成 SOURCE_DATE_EPOCH（与 stageA 相同），-Qkk 会对每个文件报 mtime 不符
# shellcheck disable=SC2086
qk=$(guest "pacman -Qk $repo_pkgs 2>&1 | grep -v \"^warning: database file for\"" | tr -d '\r')
echo "$qk" | sed 's/^/  | /'
if grep -qE 'No such file|[1-9][0-9]* missing files' <<<"$qk"; then ko "[psl] 的包有文件缺失"; else ok "pacman -Qk（[psl] 的包：$(echo $repo_pkgs)）：没有缺失的文件"; fi

units=$(guest 'for u in sshd systemd-networkd systemd-resolved psl-devnodes psl-zram psl-boot-success psl-create-homedir pacman-init; do printf "%s=%s " $u $(systemctl is-active $u.service); done' 2>/dev/null | tr -d '\r')
echo "  | $units"
case "$units" in *"sshd=active"*"systemd-networkd=active"*) ok "sshd、systemd-networkd 在运行" ;; *) ko "sshd 或 systemd-networkd 不在运行" ;; esac
if grep -q '^repo_signed=1' "$IMG/build-info.txt"; then
  fpr=$(sed -n 's/^repo_signed=1 fingerprint=//p' "$IMG/build-info.txt")
  if grep -q have-key < <(guest "sudo pacman-key --list-keys $fpr >/dev/null 2>&1 && echo have-key" 2>/dev/null); then
    ok "首次启动的 pacman-init 把 [psl] 的公钥加进了密钥环（psl-keyring 的 drop-in）"
  else
    ko "客体的 pacman 密钥环里没有 [psl] 的公钥"; guest 'systemctl status pacman-init.service --no-pager | tail -15' 2>/dev/null
  fi
fi
ids=$(guest 'id -u psl; id -u tss; id -u uuidd' 2>/dev/null | tr -d '\r' | xargs)
echo "  | uid：psl tss uuidd = $ids"

echo
if [ $fails = 0 ]; then echo "RESULT: PASS"; exit 0; else echo "RESULT: FAIL（$fails 项）"; exit 1; fi
