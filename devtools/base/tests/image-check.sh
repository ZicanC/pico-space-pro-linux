#!/bin/bash
# 从仓库构建镜像的测试（base/DESIGN.md §6）：
#   1  bin/psl image build --from-repo：构建到 out/image（erofs + verity；不建 ext4）
#   2  在另一个全新的目录里再构建一次：erofs、清单逐字节相同（可复现）
#   3  与 stageA 的镜像比较文件树（base/image/compare-tree.py）：每一处不同都要归到已知的类别
#   4  --base-only 的镜像（只装 psl-base）与 stageA 的镜像比较：差别应该只剩“overlay 改由包提供”带来的那几类
#   5  --meta-order（只写 pacman -S psl-base …）：包集合相同；动态系统用户的 UID 与 stageA 不同（列为未解决）
#   6  未签名的仓库（把 .sig 暂时挪开，结束时放回并重新验签）：本机有密钥时不加 --allow-unsigned 必须失败；
#      加了能构建，build-info.txt 和镜像的 /etc/pacman.conf 里都写明没有验签，不装 psl-keyring
# 第二、四、五、六次构建的输出在 out/tmp 下，比较完就删。不启动模拟器（启动测试是 base/tests/image-boot.sh）。
# 日志：logs/base/image-check.log（另存一份带时间的）。用法：base/tests/image-check.sh
set -uo pipefail
# Python（psl 的子进程）会把 C 的 LC_CTYPE 换成裸的 UTF-8：/bin/bash 3.2 在那个 locale 下把变量名后面紧跟的中文字节
# 当成变量名的一部分。这里的脚本不依赖 locale，去掉它
case "${LC_CTYPE:-}" in UTF-8|C.UTF-8) unset LC_CTYPE ;; esac
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT" || exit 1
WORK=${PSL_WORK:-$(cd "$ROOT/.." && pwd)}
STAGEA=${PSL_STAGEA:-$WORK/stageA}
mkdir -p logs/base out/tmp
STAMP=$(date -u +%Y%m%d-%H%M%S)
LOG=logs/base/image-check-$STAMP.log
RAW=$(mktemp out/tmp/image-check-log.XXXXXX)
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$ROOT/out/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
T=$(mktemp -d out/tmp/image-check.XXXXXX)
fails=0
nstep=0
SIGS=
restore_sigs() {
  [ -n "$SIGS" ] && [ -d "$SIGS" ] || return 0
  mv "$SIGS"/*.sig out/repo/psl/ 2>/dev/null
  rmdir "$SIGS" 2>/dev/null
  SIGS=
}
cleanup() {
  restore_sigs
  chmod -R u+w "$T" 2>/dev/null
  rm -rf "$T"
  LC_ALL=C sed -e "s|$DOCKER_CONFIG|<DOCKER_CONFIG>|g" -e "s|$ROOT|<devtools>|g" -e "s|$WORK|<work>|g" -e "s|$HOME|~|g" "$RAW" > "$LOG"
  cp "$LOG" logs/base/image-check.log
  rm -f "$RAW"
  echo "日志：$LOG"
}
trap cleanup EXIT
exec > >(tee "$RAW") 2>&1
step() { nstep=$((nstep + 1)); echo; echo "=== $nstep. $*"; }
ok() { echo "PASS: $*"; }
ko() { echo "FAIL: $*"; fails=$((fails + 1)); }
brief() { grep -E '^\[build-image|^\[mkimage|错误' || true; }
sum_of() { sed -n "s/  $2\$//p" "$1/SHA256SUMS"; }
compare() { python3 base/image/compare-tree.py "$STAGEA/out/rootfs" "$1" --overlay "$STAGEA/rootfs/overlay" --examples "${2:-3}"; }

echo "仓库镜像测试 ${STAMP}（UTC）"
df -k "$ROOT" | awk 'NR == 2 { printf "开始时磁盘可用：%.1f GiB\n", $4 / 1048576 }'

step "psl image build --from-repo（out/image）"
if ./bin/psl image build --from-repo 2>&1 | brief && [ -f out/image/SHA256SUMS ]; then ok "构建成功"; else ko "构建失败（logs/base/image-build.log）"; echo "RESULT: FAIL"; exit 1; fi
sed 's/^/  | /' out/image/build-info.txt
[ ! -e out/image/psl-rootfs-aarch64.ext4 ] && ok "默认只有 erofs，没有 ext4" || ko "out/image 里有 ext4"
E1=$(sum_of out/image psl-rootfs-aarch64.erofs)
vh=$(sed -n 's/^root_hash=//p' out/image/verity.info)
[ -n "$vh" ] && grep -q "^verity_root_hash=$vh\$" out/image/build-info.txt && ok "verity root hash ${vh}（verity.info = build-info.txt）" || ko "verity root hash 对不上"

step "在全新的目录里再构建一次：可复现"
if ./bin/psl image build --from-repo --out "$T/second" 2>&1 | brief && [ -f "$T/second/SHA256SUMS" ]; then
  E2=$(sum_of "$T/second" psl-rootfs-aarch64.erofs)
  if [ -n "$E1" ] && [ "$E1" = "$E2" ] && cmp -s out/image/psl-rootfs-aarch64.erofs "$T/second/psl-rootfs-aarch64.erofs"; then
    ok "两次构建的 erofs 逐字节相同（sha256 ${E1}，$(wc -c < out/image/psl-rootfs-aarch64.erofs | xargs) 字节）"
  else ko "两次构建的 erofs 不同：$E1 / $E2"; fi
  if cmp -s out/image/SHA256SUMS "$T/second/SHA256SUMS"; then ok "SHA256SUMS 相同（erofs、packages.manifest、tree.list、tree.sha256）"; else ko "SHA256SUMS 不同"; diff out/image/SHA256SUMS "$T/second/SHA256SUMS"; fi
  d=$(diff out/image/build-info.txt "$T/second/build-info.txt" | grep -c '^[<>]' || true)
  [ "$d" = 2 ] && ok "build-info.txt 只有 built_at 一行不同" || ko "build-info.txt 有 $d 行不同"
else
  ko "第二次构建失败"
fi
chmod -R u+w "$T/second" 2>/dev/null; rm -rf "$T/second"

if [ -f "$STAGEA/out/rootfs/tree.list" ]; then
  step "与 stageA 的镜像比较（默认的镜像：psl-base + XR + 内核 + 密钥环）"
  sed 's/^/  stageA | /' "$STAGEA/out/rootfs/build-info.txt" | head -4
  if compare out/image 3; then ok "每一处不同都有解释"; else ko "有没有解释的不同"; fi

  step "--base-only 的镜像与 stageA 的镜像比较"
  if ./bin/psl image build --from-repo --base-only --out "$T/base" 2>&1 | brief && [ -f "$T/base/tree.list" ]; then
    if compare "$T/base" 0; then ok "--base-only：每一处不同都有解释"; else ko "--base-only：有没有解释的不同"; fi
  else ko "--base-only 构建失败"; fi
  chmod -R u+w "$T/base" 2>/dev/null; rm -rf "$T/base"

  step "--meta-order --base-only（只写 pacman -S psl-base）与 stageA 的镜像比较"
  if ./bin/psl image build --from-repo --base-only --meta-order --out "$T/meta" 2>&1 | brief && [ -f "$T/meta/tree.list" ]; then
    compare "$T/meta" 4 > "$T/meta.txt"; rc=$?
    cat "$T/meta.txt"
    # shellcheck disable=SC1111  # 消息里的中文引号是有意的（这个 if / elif 里的两条）
    if [ $rc = 0 ] && grep -q '^\[未解决\] 动态分配的系统用户' "$T/meta.txt"; then ok "--meta-order：没有“没有解释”的不同；UID 的差别列为未解决"
    elif [ $rc = 0 ]; then ok "--meta-order：没有“没有解释”的不同，UID 也相同"
    else ko "--meta-order：有没有解释的不同"; fi
    # 空行（build-info.txt 里 extra_alarm_packages= 为空时）也要去掉：选择支里有空的一支，macOS 的 grep -E 报 empty (sub)expression
    if cmp -s <(grep -v '^#' "$T/meta/packages.manifest") <(grep -v '^#' out/image/packages.manifest | grep -vE "^($(sed -n 's/^repo_packages=//p;s/^extra_alarm_packages=//p' out/image/build-info.txt | tr ' ' '\n' | sed -E '/^$/d; s/-[^-]+-[^-]+$//' | grep -vE '^(psl-base|psl-filesystem|psl-system|psl-update|psl-initramfs)$' | paste -sd'|' -)) "); then
      ok "--meta-order --base-only 的包集合 = 默认镜像去掉 XR、内核、密钥环之后的包集合"
    else ko "--meta-order 的包集合不同"; fi
  else ko "--meta-order 构建失败"; fi
  chmod -R u+w "$T/meta" 2>/dev/null; rm -rf "$T/meta"
else
  echo; echo "NOTE: 没有 stageA 的 out/rootfs/tree.list：跳过与 stageA 镜像的比较"
fi

step "未签名的仓库"
if [ -f out/repo/psl/psl.db.sig ] && [ -f out/keys/repo/pubkey.asc ]; then
  SIGS=$(mktemp -d out/tmp/image-check-sigs.XXXXXX)
  mv out/repo/psl/*.sig "$SIGS"/
  ./bin/psl image build --from-repo --base-only --out "$T/unsigned" > "$T/unsigned.log" 2>&1; rc=$?
  if [ $rc != 0 ] && grep -q -- '--allow-unsigned' "$T/unsigned.log" && [ ! -e "$T/unsigned/SHA256SUMS" ]; then
    ok "有签名密钥、仓库没有签名、不加 --allow-unsigned：构建失败并说明原因"
  else ko "有签名密钥而仓库没有签名时，构建没有失败（退出码 ${rc}）"; tail -5 "$T/unsigned.log"; fi
  if ./bin/psl image build --from-repo --base-only --allow-unsigned --out "$T/unsigned" 2>&1 | brief && [ -f "$T/unsigned/SHA256SUMS" ]; then
    grep -q '^repo_signed=0' "$T/unsigned/build-info.txt" && ok "--allow-unsigned：构建成功，build-info.txt 写明 repo_signed=0" || ko "build-info.txt 里没有 repo_signed=0"
    if grep -q '^#SigLevel = Never$' "$T/unsigned/etc-pacman.conf" && grep -q '没有签名' "$T/unsigned/etc-pacman.conf" \
       && ! grep -q '^\[psl\]' "$T/unsigned/etc-pacman.conf"; then
      ok "镜像的 /etc/pacman.conf 里写明了构建时仓库没有签名（注释掉的 [psl]：SigLevel = Never）"
    else ko "镜像的 /etc/pacman.conf 里没有未签名的记录"; fi
    grep -q '^psl-keyring ' "$T/unsigned/packages.manifest" && ko "未签名的镜像里装了 psl-keyring" || ok "未签名的镜像里没有 psl-keyring"
    if [ -f "$STAGEA/out/rootfs/tree.list" ]; then
      if compare "$T/unsigned" 0 > "$T/unsigned.cmp"; then ok "未签名的 --base-only 镜像与 stageA 比较：每一处不同都有解释"; else ko "未签名的镜像：有没有解释的不同"; cat "$T/unsigned.cmp"; fi
    fi
  else ko "--allow-unsigned 构建失败"; fi
  chmod -R u+w "$T/unsigned" 2>/dev/null; rm -rf "$T/unsigned"
  restore_sigs
  if ./bin/psl repo verify --sigs > "$T/sigs.log" 2>&1; then ok "签名放回之后 psl repo verify --sigs 通过"; else ko "签名放回之后验签失败"; cat "$T/sigs.log"; fi
else
  echo "NOTE: 仓库本来就没有签名（或没有密钥）：第 1 步构建的就是未签名的镜像，这一步不重复"
fi

echo
df -k "$ROOT" | awk 'NR == 2 { printf "结束时磁盘可用：%.1f GiB\n", $4 / 1048576 }'
if [ $fails = 0 ]; then echo "RESULT: PASS（$nstep 步）"; exit 0; else echo "RESULT: FAIL（$fails 项）"; exit 1; fi
