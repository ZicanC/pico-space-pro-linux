#!/bin/bash
# 仓库引擎（psl repo，base/DESIGN.md §4、§5）的容器测试：用 base/tests/fixtures 的夹具包证明
#   1–3  全新目录里构建三次（其中一次 -j1），包和数据库逐字节相同；verify / verify --rebuild 通过
#   4    输入和文件都没变时不构建
#   5    改了输入：不加 --update-lock 被拒绝（锁不变），加了之后 pkgrel 加 1、依赖它的包也跟着升
#   6    包文件损坏 / 丢失：verify 发现，build 按锁重建出相同的字节
#   7    反例：故意不可复现的包，verify --rebuild 失败并指出不同的成员
#   8    pacman 接受引擎生成的数据库（-Sy / -Si / -Fl / 安装），与 repo-add 的结果逐字段相同
#   9    签名：临时密钥签名、重签结果相同、验签；pacman 验签通过；改一个字节失败；另一把密钥被拒绝
# 一次性 SDK 环境：默认 Builder VM 的 SDK 根，PSL_BUILD_BACKEND=docker 用 SDK 镜像（base/tests/sdkctr.sh）；不联网。临时文件都在 out/tmp 和 out/keys/repo/.test-* 下，结束时删除。
# 日志：logs/base/repro-check.log（另存一份带时间的）。用法：base/tests/repro-check.sh
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT" || exit 1
mkdir -p logs/base out/tmp
STAMP=$(date -u +%Y%m%d-%H%M%S)
LOG=logs/base/repro-check-$STAMP.log
RAW=$(mktemp out/tmp/repro-check-log.XXXXXX)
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
FIX=base/tests/fixtures
T=$(mktemp -d out/tmp/repro-check.XXXXXX)
KA=out/keys/repo/.test-$$-a
KB=out/keys/repo/.test-$$-b
fails=0
nstep=0

cleanup() {
  sdkctr_vm_end
  rm -rf "$T" "$KA" "$KB"
  rmdir out/keys/repo 2>/dev/null || true
  # 日志里不留本机路径
  sed -e "s|$DOCKER_CONFIG|<DOCKER_CONFIG>|g" -e "s|$ROOT|<devtools>|g" -e "s|$HOME|~|g" "$RAW" > "$LOG"
  cp "$LOG" logs/base/repro-check.log
  rm -f "$RAW"
  echo "日志：$LOG"
}
trap cleanup EXIT
exec > >(tee "$RAW") 2>&1

step() { nstep=$((nstep + 1)); echo; echo "=== $nstep. $*"; }
ok() { echo "PASS: $*"; }
ko() { echo "FAIL: $*"; fails=$((fails + 1)); }
quiet() { grep -Ev '^\[psl-repo\]|^==>|^  ->|^    [^ ]+ \.\.\. |^cc |^$|^resolving|^looking|^Packages|^Total|^::|^checking|^loading|^installing|^\([0-9]+/[0-9]+\)' || true; }
repo() {   # repo <锁> <仓库目录> 子命令 [参数…]
  local lock=$1 dir=$2 cmd=$3
  shift 3
  # shellcheck disable=SC2086  # $cmd 可以是两个词（key init）
  $PSL repo $cmd --conf "$FIX/repo.conf" --lock "$lock" --repo-dir "$dir" --work "$T/work" "$@"
}
sums() { (cd "$1" && shasum -a 256 -- * | LC_ALL=C sort -k2); }
incontainer() {   # incontainer <脚本> <参数…> -- <宿主:容器[:ro] 挂载…>（root，sdkctr.sh）
  local script=$1 args=() vols=()
  shift
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do args+=("$1"); shift; done
  shift
  for v in "$@"; do vols+=(-v "$v"); done
  sdkctr --root -v "$ROOT/base/tests/in-container:/t/tests:ro" "${vols[@]}" -- bash "/t/tests/$script" "${args[@]}"
}

echo "psl repo 引擎测试 ${STAMP}（UTC），$(sdkctr_desc)，PSL_JOBS=$PSL_JOBS"
sdkctr_vm_begin || { echo "RESULT: SKIP"; exit 77; }
df -k "$ROOT" | awk 'NR == 2 { printf "开始时磁盘可用：%.1f GiB\n", $4 / 1048576 }'
mkdir -p "$T/work/stageA/rootfs"
printf 'base\nsudo\n' > "$T/work/stageA/rootfs/packages.txt"
SDE=$(sed -n 's/^source_date_epoch *= *//p' "$FIX/repo.conf")

step "全新目录里构建（新锁，--update-lock）"
if repo "$T/lock1" "$T/r1" build --update-lock 2>&1 | quiet; then ok "第一次构建"; else ko "第一次构建失败"; fi
cat "$T/lock1"

step "另外两个全新目录：按第一次的锁重建（r2）；独立的新锁、-j1（r3）"
cp "$T/lock1" "$T/lock2"
if repo "$T/lock2" "$T/r2" build 2>&1 | quiet; then ok "r2：按锁重建，引擎核对 sha256 = 锁"; else ko "r2 构建失败"; fi
if PSL_JOBS=1 repo "$T/lock3" "$T/r3" build --update-lock 2>&1 | quiet; then ok "r3：独立构建（-j1）"; else ko "r3 构建失败"; fi
sums "$T/r1" | tee "$T/s1"
sums "$T/r2" > "$T/s2"
sums "$T/r3" > "$T/s3"
if [ -s "$T/s1" ] && cmp -s "$T/s1" "$T/s2" && cmp -s "$T/s1" "$T/s3"; then ok "三次构建的包和数据库（$(wc -l < "$T/s1" | tr -d ' ') 个文件）逐字节相同"; else ko "三次构建的结果不同"; diff "$T/s1" "$T/s2"; diff "$T/s1" "$T/s3"; fi
if cmp -s "$T/lock1" "$T/lock3"; then ok "两把独立生成的锁相同"; else ko "两把锁不同"; fi

step "psl repo verify / verify --rebuild / list"
if repo "$T/lock1" "$T/r1" verify 2>&1; then ok "verify"; else ko "verify 失败"; fi
if repo "$T/lock1" "$T/r1" verify --rebuild 2>&1 | quiet; then ok "verify --rebuild（全部包和数据库）"; else ko "verify --rebuild 失败"; fi
if repo "$T/lock1" "$T/r1" verify --rebuild psl-fixture-hello 2>&1 | quiet; then ok "verify --rebuild psl-fixture-hello（只重建一个包）"; else ko "verify --rebuild 单包失败"; fi
repo "$T/lock1" "$T/r1" list

step "没有变化时不构建"
out=$(repo "$T/lock1" "$T/r1" build 2>"$T/err")
echo "$out"
if [ "$(echo "$out" | awk -F'\t' '$3 == "skip"' | wc -l | tr -d ' ')" = 2 ] && ! grep -q '一次性 SDK 容器' "$T/err"; then ok "两个包都沿用，没有起构建容器"; else ko "没有变化却重建了"; cat "$T/err"; fi

step "输入变了：不加 --update-lock 被拒绝"
cp "$T/lock1" "$T/lock1.before"
printf 'base\nsudo\nless\n' > "$T/work/stageA/rootfs/packages.txt"
repo "$T/lock1" "$T/r1" build > "$T/out" 2>&1
rc=$?
quiet < "$T/out"
if [ $rc -ne 0 ] && grep -q 'psl-fixture-hello 的输入变了' "$T/out" && grep -q 'stageA/rootfs/packages.txt' "$T/out"; then ok "被拒绝（退出码 ${rc}），并指出 psl-fixture-hello 的 stageA/rootfs/packages.txt 变了"; else ko "输入变了却没有被正确拒绝（退出码 ${rc}）"; fi
if cmp -s "$T/lock1" "$T/lock1.before" && sums "$T/r1" | cmp -s - "$T/s1"; then ok "锁和仓库都没有被改动"; else ko "被拒绝的构建改了锁或仓库"; fi
if repo "$T/lock1" "$T/r1" verify > "$T/out" 2>&1; then ko "verify 没有发现输入变了"; else ok "verify 报告：$(head -1 "$T/out")"; fi
if repo "$T/lock1" "$T/r1" build --update-lock 2>&1 | quiet; then ok "--update-lock 接受"; else ko "--update-lock 失败"; fi
ls "$T/r1"
if [ -f "$T/r1/psl-fixture-hello-1.0.0-2-any.pkg.tar.zst" ] && [ -f "$T/r1/psl-fixture-chello-1.0.0-2-aarch64.pkg.tar.zst" ] \
   && [ "$(find "$T/r1" -name '*.pkg.tar.zst' | wc -l | tr -d ' ')" = 2 ]; then
  ok "psl-fixture-hello 升到 1.0.0-2；依赖它的 psl-fixture-chello 也升到 1.0.0-2；旧包文件已删除"
else ko "版本没有按预期提高"; fi
if repo "$T/lock1" "$T/r1" verify 2>&1; then ok "verify（新锁）"; else ko "verify 失败"; fi

step "包文件损坏 / 丢失：verify 发现，build 按锁重建"
cp "$T/lock1" "$T/lock1.v2"
sums "$T/r1" > "$T/s1v2"
printf 'x' >> "$T/r1/psl-fixture-hello-1.0.0-2-any.pkg.tar.zst"
rm -f "$T/r1/psl-fixture-chello-1.0.0-2-aarch64.pkg.tar.zst"
if repo "$T/lock1" "$T/r1" verify > "$T/out" 2>&1; then ko "verify 没有发现损坏"; else ok "verify 报告：$(grep -c . "$T/out" | tr -d ' ') 行"; cat "$T/out"; fi
if repo "$T/lock1" "$T/r1" build 2>&1 | quiet; then ok "build 修复"; else ko "build 修复失败"; fi
if sums "$T/r1" | cmp -s - "$T/s1v2" && cmp -s "$T/lock1" "$T/lock1.v2"; then ok "重建出的包和数据库与损坏前逐字节相同，锁没变"; else ko "修复后的结果不同"; fi

step "反例：故意不可复现的包"
ND="--conf $FIX/nondet/repo.conf --lock $T/lockn --repo-dir $T/rn --work $T/work"
# shellcheck disable=SC2086
if $PSL repo build $ND --update-lock 2>&1 | quiet; then ok "第一次构建（写入锁）"; else ko "反例的第一次构建失败"; fi
# shellcheck disable=SC2086
$PSL repo verify $ND --rebuild > "$T/out" 2>&1
rc=$?
quiet < "$T/out"
if [ $rc -ne 0 ] && grep -q '不可复现' "$T/out" && grep -q 'usr/share/psl-fixture-nondet/stamp' "$T/out"; then
  ok "verify --rebuild 失败（退出码 ${rc}），并指出不同的成员 usr/share/psl-fixture-nondet/stamp"
else ko "没有发现不可复现的包（退出码 ${rc}）"; fi
if grep -q 'usr/share/psl-fixture-nondet/stable：' "$T/out"; then ko "把相同的成员也列成了不同"; else ok "相同的成员（stable）没有被列出"; fi

step "pacman 接受引擎生成的数据库；与 repo-add 逐字段比较"
if incontainer db-check.sh pslfix "$SDE" -- "$ROOT/$T/r1:/t/repo:ro"; then ok "db-check.sh"; else ko "db-check.sh 失败"; fi

step "签名：临时密钥"
ka=$(repo "$T/lock1" "$T/r1" "key init" --key-dir "$KA" 2>"$T/err") || { ko "key init 失败"; cat "$T/err"; }
echo "密钥 A 的指纹：$ka"
if repo "$T/lock1" "$T/r1" "key init" --key-dir "$KA" > "$T/out" 2>&1; then ko "已有密钥时 key init 没有拒绝"; else ok "已有密钥时 key init 拒绝：$(tail -1 "$T/out")"; fi
if grep -q 'BEGIN PGP PUBLIC KEY BLOCK' < <(repo "$T/lock1" "$T/r1" "key export" --key-dir "$KA"); then ok "key export 输出公钥"; else ko "key export"; fi
if $PSL repo key init --key-dir "$T/elsewhere" > "$T/out" 2>&1; then ko "接受了 out/keys/repo 之外的密钥目录"; else ok "out/keys/repo 之外的密钥目录被拒绝"; fi
if repo "$T/lock1" "$T/r1" sign --key-dir "$T/nokey" > "$T/out" 2>&1; then ko "没有密钥却签了名"; else ok "没有密钥时 sign 拒绝"; fi
if repo "$T/lock1" "$T/r1" sign --key-dir "$KA"; then ok "sign（密钥 A）"; else ko "sign 失败"; fi
(cd "$T/r1" && shasum -a 256 -- *.sig) | tee "$T/sig1"
repo "$T/lock1" "$T/r1" sign --key-dir "$KA" > /dev/null 2>&1
if [ "$(wc -l < "$T/sig1" | tr -d ' ')" = 4 ] && (cd "$T/r1" && shasum -a 256 -- *.sig) | cmp -s - "$T/sig1"; then ok "同一把密钥重签：4 个 .sig 逐字节相同"; else ko "重签的结果不同"; fi
if repo "$T/lock1" "$T/r1" verify --sigs --key-dir "$KA" 2>&1; then ok "verify --sigs"; else ko "verify --sigs 失败"; fi
repo "$T/lock1" "$T/r1" list --key-dir "$KA"
# 改了数据库之外的东西不应该让签名失效；改了包则 verify --sigs 要发现
cp -R "$T/r1" "$T/rbad"
cp -R "$T/r1.state" "$T/rbad.state"
python3 -c 'import sys; p=sys.argv[1]; b=bytearray(open(p,"rb").read()); b[len(b)//2]^=1; open(p,"wb").write(b)' "$T/rbad/pslfix.db.sig"
if repo "$T/lock1" "$T/rbad" verify --sigs --key-dir "$KA" > "$T/out" 2>&1; then ko "verify --sigs 没有发现坏签名"; else ok "签名改一个字节后 verify --sigs 报告：$(head -1 "$T/out")"; fi
# 密钥 B：同样的包，另一把密钥
kb=$(repo "$T/lock1" "$T/r1" "key init" --key-dir "$KB" 2>"$T/err") || { ko "key init（B）失败"; cat "$T/err"; }
echo "密钥 B 的指纹：$kb"
mkdir "$T/rb"
cp "$T/r1"/*.pkg.tar.zst "$T/r1"/pslfix.db "$T/r1"/pslfix.files "$T/rb/"
cp -R "$T/r1.state" "$T/rb.state"
if repo "$T/lock1" "$T/rb" sign --key-dir "$KB" > /dev/null; then ok "sign（密钥 B，仓库副本）"; else ko "sign（B）失败"; fi
if [ -n "$ka" ] && [ "$ka" != "$kb" ] && ! cmp -s "$T/r1/pslfix.db.sig" "$T/rb/pslfix.db.sig"; then ok "两把密钥的指纹和签名不同"; else ko "两把密钥没有区别"; fi
if repo "$T/lock1" "$T/rb" verify --sigs --key-dir "$KA" > "$T/out" 2>&1; then ko "用 A 的公钥验过了 B 的签名"; else ok "verify --sigs：B 签的仓库用 A 的公钥验不过"; fi
mkdir "$T/pub"
cp "$KA/pubkey.asc" "$KA/fingerprint" "$T/pub/"
if incontainer sig-check.sh pslfix -- "$ROOT/$T/r1:/t/repo:ro" "$ROOT/$T/pub:/t/pub:ro" "$ROOT/$T/rb:/t/other:ro"; then ok "sig-check.sh"; else ko "sig-check.sh 失败"; fi
if [ -n "$(find "$T" base logs -type f \( -name '*.key' -o -name 'private-keys-v1.d' \) 2>/dev/null)" ]; then ko "密钥目录之外出现了私钥文件"; else ok "私钥只在 out/keys/repo 下（测试结束时删除临时密钥）"; fi

echo
echo "临时目录占用：$(du -sh "$T" | cut -f1)"
df -k "$ROOT" | awk 'NR == 2 { printf "结束时磁盘可用：%.1f GiB\n", $4 / 1048576 }'
if [ $fails = 0 ]; then echo "RESULT: PASS（$nstep 步）"; else echo "RESULT: FAIL（$fails 项失败）"; fi
exit $((fails > 0))
