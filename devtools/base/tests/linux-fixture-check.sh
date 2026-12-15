#!/bin/bash
# linux-pico-swan 配方的测试（base/DESIGN.md §3）：真的内核产物（work/kernel/out/psl）还没有时，用假的产物
# （base/tests/fixtures/linux：只有镜像头的 Image、两个小目标文件当模块，布局同 kernel/build-kernel.sh 的输出）证明
#   1  产物完整时配方能构建；全新目录里再构建一次，包和数据库逐字节相同
#   2  包的内容：Image、模块、depmod 的索引、config、System.map；没有 build/source 链接；modprobe 能按索引解析依赖
#   3  产物不全（没有 SHA256SUMS / 只有 config-diff.txt）：跳过并写明，不算失败
#   4  产物坏了（Image 与 SHA256SUMS 不符、kernelrelease 与 pkgver 不符）：check() 失败，不出包
#   5  真实的 WORK 现在是什么状态（只报告）
# 一次性 SDK 环境：默认 Builder VM 的 SDK 根，PSL_BUILD_BACKEND=docker 用 SDK 镜像（base/tests/sdkctr.sh）；不联网。临时文件都在 out/tmp 下，结束时删除。
# 日志：logs/base/linux-fixture-check.log（另存一份带时间的）。用法：base/tests/linux-fixture-check.sh
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT" || exit 1
mkdir -p logs/base out/tmp
STAMP=$(date -u +%Y%m%d-%H%M%S)
LOG=logs/base/linux-fixture-check-$STAMP.log
RAW=$(mktemp out/tmp/linux-fixture-log.XXXXXX)
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$ROOT/out/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
export PSL_JOBS=${PSL_JOBS:-3}
# shellcheck disable=SC2034  # base/tests/sdkctr.sh 的 docker 运行方式用它
IMAGE=${PSL_SDK_IMAGE:-psl-sdk:latest}
. base/tests/sdkctr.sh
PSL=./bin/psl
FIX=base/tests/fixtures/linux
REL=6.12.58-psl-fixture
T=$(mktemp -d out/tmp/linux-fixture.XXXXXX)
fails=0
nstep=0
cleanup() {
  sdkctr_vm_end
  rm -rf "$T"
  sed -e "s|$DOCKER_CONFIG|<DOCKER_CONFIG>|g" -e "s|$ROOT|<devtools>|g" -e "s|$HOME|~|g" "$RAW" > "$LOG"
  cp "$LOG" logs/base/linux-fixture-check.log
  rm -f "$RAW"
  echo "日志：$LOG"
}
trap cleanup EXIT
exec > >(tee "$RAW") 2>&1
step() { nstep=$((nstep + 1)); echo; echo "=== $nstep. $*"; }
ok() { echo "PASS: $*"; }
ko() { echo "FAIL: $*"; fails=$((fails + 1)); }
quiet() { grep -Ev '^\[psl-repo\]|^==>|^  ->|^$' || true; }
repo() {   # repo <锁> <仓库目录> <work> 子命令 [参数…]
  local lock=$1 dir=$2 work=$3 cmd=$4
  shift 4
  $PSL repo "$cmd" --conf "$FIX/repo.conf" --lock "$lock" --repo-dir "$dir" --work "$work" "$@"
}
sums() { (cd "$1" && shasum -a 256 -- * | LC_ALL=C sort -k2); }
K=$T/work/kernel/out/psl
PKG=linux-pico-swan-6.12.58-1-aarch64.pkg.tar.zst

echo "linux-pico-swan 配方测试 ${STAMP}（UTC），$(sdkctr_desc)，PSL_JOBS=$PSL_JOBS"
sdkctr_vm_begin || { echo "RESULT: SKIP"; exit 77; }
mkdir -p "$K"
sdkctr -v "$ROOT/base/tests/in-container:/t/tests:ro" -v "$ROOT/$FIX:/t/src:ro" -v "$ROOT/$K:/t/out" -- \
  bash /t/tests/make-kernel-fixture.sh "$REL" || { ko "生成假内核产物失败"; echo "RESULT: FAIL"; exit 1; }

step "产物完整：构建；全新目录里再构建一次，结果相同"
if repo "$T/lock1" "$T/r1" "$T/work" build --update-lock > "$T/build1.out" 2>&1; then ok "第一次构建"; else ko "第一次构建失败"; fi
quiet < "$T/build1.out"
if grep -q 'needs unknown symbol' "$T/build1.out"; then ko "depmod 报告了解析不了的符号（System.map 里的内核符号应该算数）"; else ok "depmod -e -F System.map：模块引用的符号都有着落（模块 B 导出的、内核导出的）"; fi
if PSL_JOBS=1 repo "$T/lock2" "$T/r2" "$T/work" build --update-lock 2>&1 | quiet > /dev/null; then ok "第二次构建（独立的锁，-j1）"; else ko "第二次构建失败"; fi
sums "$T/r1" | tee "$T/s1"
sums "$T/r2" > "$T/s2"
# linux-pico-swan 的输入是别的流水线的产物（kernel/out/psl）：它的锁条目在本机的锁里（<仓库目录>.local/versions.lock），
# 不进 --lock 指的那个入库的锁
L1=$T/r1.local/versions.lock; L2=$T/r2.local/versions.lock
if [ -f "$T/r1/$PKG" ] && cmp -s "$T/s1" "$T/s2" && [ -s "$L1" ] && cmp -s "$L1" "$L2"; then ok "两次构建的包、数据库和锁逐字节相同"; else ko "两次构建的结果不同"; diff "$T/s1" "$T/s2"; fi
if [ ! -e "$T/lock1" ] && grep -q '"linux-pico-swan"' "$L1"; then ok "锁条目写在本机的锁里（r1.local/versions.lock），没有写进入库的锁"; else ko "linux-pico-swan 的锁条目不在本机的锁里"; fi
if repo "$T/lock1" "$T/r1" "$T/work" verify --rebuild 2>&1 | quiet | tail -2; then ok "verify --rebuild"; else ko "verify --rebuild 失败"; fi

step "包的内容"
if sdkctr --root -v "$ROOT/base/tests/in-container:/t/tests:ro" -v "$ROOT/$T/r1:/t/repo:ro" -v "$ROOT/$K:/t/in:ro" -- \
     bash /t/tests/linux-pkg-check.sh "$REL"; then ok "linux-pkg-check.sh"; else ko "linux-pkg-check.sh 失败"; fi

step "产物不全：跳过并写明"
mkdir -p "$T/w-partial/kernel/out/psl"
echo x > "$T/w-partial/kernel/out/psl/config-diff.txt"       # 内核会话刚跑完配置比较时的样子
out=$(repo "$T/lock3" "$T/r3" "$T/w-partial" build --update-lock 2>&1); rc=$?
echo "$out"
if [ $rc = 0 ] && grep -q 'linux-pico-swan 跳过' <<<"$out" && grep -q '还缺 Image' <<<"$out" && [ -z "$(ls "$T/r3"/*.pkg.tar.zst 2>/dev/null)" ]; then
  ok "只有 config-diff.txt：build 退出码 0，跳过并说明缺什么，没有出包"
else ko "产物不全时的行为不对（退出码 ${rc}）"; fi
cp -R "$T/work" "$T/w-nosums"
rm "$T/w-nosums/kernel/out/psl/SHA256SUMS"
out=$(repo "$T/lock3" "$T/r3" "$T/w-nosums" list 2>&1); rc=$?
echo "$out"
if [ $rc = 0 ] && grep -q 'skipped' <<<"$out" && grep -q '还缺 SHA256SUMS' <<<"$out"; then ok "没有 SHA256SUMS（构建还没收尾）：list 显示 skipped，退出码 0"; else ko "没有 SHA256SUMS 时的行为不对（退出码 ${rc}）"; fi
out=$(repo "$T/lock3" "$T/r3" "$T/w-none" verify 2>&1); rc=$?
echo "$out"
if [ $rc = 0 ] && grep -q '跳过：linux-pico-swan' <<<"$out"; then ok "目录不存在：verify 通过并注明跳过"; else ko "目录不存在时 verify 的行为不对（退出码 ${rc}）"; fi

step "产物坏了：check() 失败，不出包"
cp -R "$T/work" "$T/w-bad"
printf 'x' >> "$T/w-bad/kernel/out/psl/Image"
out=$(repo "$T/lock4" "$T/r4" "$T/w-bad" build --update-lock 2>&1); rc=$?
if [ $rc != 0 ] && grep -q 'Image: FAILED' <<<"$out" && [ -z "$(ls "$T/r4"/*.pkg.tar.zst 2>/dev/null)" ] && [ ! -s "$T/lock4" ] && [ ! -s "$T/r4.local/versions.lock" ]; then
  ok "Image 与 SHA256SUMS 不符：构建失败（退出码 ${rc}），没有出包，锁没有写"
else ko "Image 被改后的行为不对（退出码 ${rc}）"; echo "$out" | tail -15; fi
cp -R "$T/work" "$T/w-rel"
echo "6.13.0-psl-fixture" > "$T/w-rel/kernel/out/psl/kernelrelease"
out=$(repo "$T/lock5" "$T/r5" "$T/w-rel" build --update-lock 2>&1); rc=$?
if [ $rc != 0 ] && grep -q 'kernelrelease 是 6.13.0-psl-fixture，配方的 pkgver 是 6.12.58' <<<"$out" && [ -z "$(ls "$T/r5"/*.pkg.tar.zst 2>/dev/null)" ]; then
  ok "kernelrelease 与 pkgver 不符：构建失败并说明"
else ko "kernelrelease 不符时的行为不对（退出码 ${rc}）"; echo "$out" | tail -15; fi

step "真实的 WORK 现在的状态（只报告）"
$PSL repo list 2>&1 | grep -E '^linux-pico-swan' || true

echo
echo "临时目录占用：$(du -sh "$T" | cut -f1)"
df -k "$ROOT" | awk 'NR == 2 { printf "结束时磁盘可用：%.1f GiB\n", $4 / 1048576 }'
if [ $fails = 0 ]; then echo "RESULT: PASS（$nstep 步）"; else echo "RESULT: FAIL（$fails 项失败）"; fi
exit $((fails > 0))
