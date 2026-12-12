#!/bin/bash
# 基础层仓库的全部测试（base/DESIGN.md §3.2、§4.4、§5、§6）。
#   base/tests/run-all.sh [--rebuild] [--image] [--boot] [--all] [--only 阶段,阶段…] [--keep-going]
# 默认的阶段（都不联网，几分钟）：
#   unit        base 的单元测试（test_baserepo、test_base_manifest、test_base_image；系统的 python3 和 PATH 里的各跑一次）
#   repro       引擎的容器测试：夹具包构建三次逐字节相同、反例、数据库、签名（repro-check.sh）
#   verify      真实仓库：psl repo verify（锁 ↔ 输入 ↔ 包文件 ↔ 数据库）；签过名的再 verify --sigs
#   install     真实仓库装进空根：验签、闭包 = packages.lock、overlay 的文件（install-check.sh）
#   linux       linux-pico-swan 的配方用假的内核产物走一遍（linux-fixture-check.sh）
# 加选项才跑的阶段：
#   --rebuild   rebuild：psl repo verify --rebuild，全部包在全新的目录里重建，逐字节相同（要编译 Monado，十几分钟）
#   --image     image：从仓库构建镜像两次（erofs 逐字节相同），与 stageA 的镜像比较文件树（image-check.sh）
#   --boot      boot：仓库镜像在模拟器里启动到 systemd running（image-boot.sh；临时建一个 ext4，结束时去掉）
#   --all       以上全部
# --only 只跑列出的阶段（名字同上）。默认某个阶段失败就停；--keep-going 继续后面的阶段。
# 退出码：有 FAIL 为 1。SKIP（脚本返回 77：缺 stageA 的产物、已有模拟器在运行等）不算失败。
# 日志：logs/base/run-all-<时间>.log（全部输出）、logs/base/run-all.summary（最近一次的汇总表）；各阶段的脚本另有自己的日志。
set -uo pipefail
# Python 的子进程里 LC_CTYPE 可能是裸的 UTF-8：/bin/bash 3.2 在那个 locale 下解析不了“变量名后面紧跟中文”的脚本
case "${LC_CTYPE:-}" in UTF-8|C.UTF-8) unset LC_CTYPE ;; esac
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT" || exit 1
WORK=${PSL_WORK:-$(cd "$ROOT/.." && pwd)}
DEFAULT_STAGES="unit repro verify install linux"
ALL_STAGES="unit repro verify install linux rebuild image boot"
stages=$DEFAULT_STAGES
only=
keep_going=0
while [ $# -gt 0 ]; do
  case "$1" in
    --rebuild) stages="$stages rebuild" ;;
    --image) stages="$stages image" ;;
    --boot) stages="$stages boot" ;;
    --all) stages=$ALL_STAGES ;;
    --only) [ $# -ge 2 ] || { echo "--only 需要阶段名" >&2; exit 2; }; only=$(echo "$2" | tr ',' ' '); shift ;;
    --keep-going) keep_going=1 ;;
    -h|--help) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "未知参数：$1（--rebuild --image --boot --all --only 阶段,… --keep-going）" >&2; exit 2 ;;
  esac
  shift
done
if [ -n "$only" ]; then
  for s in $only; do
    case " $ALL_STAGES " in *" $s "*) ;; *) echo "未知阶段：${s}（可选：${ALL_STAGES}）" >&2; exit 2 ;; esac
  done
  stages=$only
fi
mkdir -p logs/base out/tmp
STAMP=$(date -u +%Y%m%d-%H%M%S)
LOG=logs/base/run-all-$STAMP.log
RAW=$(mktemp out/tmp/run-all-log.XXXXXX)
SUMMARY=$(mktemp out/tmp/run-all-summary.XXXXXX)
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$ROOT/out/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
export PSL_JOBS=${PSL_JOBS:-3}
scrub() { LC_ALL=C sed -e "s|$DOCKER_CONFIG|<DOCKER_CONFIG>|g" -e "s|$ROOT|<devtools>|g" -e "s|$WORK|<work>|g" -e "s|$HOME|~|g"; }
finish() {
  scrub < "$RAW" > "$LOG"
  scrub < "$SUMMARY" > logs/base/run-all.summary
  rm -f "$RAW" "$SUMMARY"
  echo "日志：${LOG}；汇总：logs/base/run-all.summary"
}
trap finish EXIT

s_unit() {
  local py rc=0 seen=""
  for py in /usr/bin/python3 "$(command -v python3)"; do
    [ -x "$py" ] || continue
    case " $seen " in *" $py "*) continue ;; esac
    seen="$seen $py"
    echo "--- ${py}（$("$py" -c 'import platform; print(platform.python_version())')）"
    "$py" -W error::DeprecationWarning -m unittest tests.unit.test_baserepo tests.unit.test_base_manifest tests.unit.test_base_image 2>&1 || rc=1
  done
  return $rc
}
s_repro() { bash base/tests/repro-check.sh; }
s_verify() {
  ./bin/psl repo list
  ./bin/psl repo verify || return 1
  if [ -f "out/repo/psl/psl.db.sig" ]; then ./bin/psl repo verify --sigs || return 1; else echo "仓库没有签名：不验签"; fi
}
s_install() { bash base/tests/install-check.sh; }
s_linux() { bash base/tests/linux-fixture-check.sh; }
s_rebuild() { ./bin/psl repo verify --rebuild 2>&1 | grep -Ev '^==>|^  ->|^cc |^\[[0-9]+/[0-9]+\]|^$'; return "${PIPESTATUS[0]}"; }
s_image() { bash base/tests/image-check.sh; }
s_boot() { bash base/tests/image-boot.sh; }
title() {
  case "$1" in
    unit) echo "单元测试" ;; repro) echo "引擎可复现（夹具）" ;; verify) echo "仓库与锁一致" ;;
    install) echo "安装进空根" ;; linux) echo "内核包配方（夹具）" ;; rebuild) echo "全部包重建" ;;
    image) echo "镜像构建与比较" ;; boot) echo "镜像启动" ;;
  esac
}

{
  echo "base 测试 ${STAMP}（UTC）：$stages"
  df -k "$ROOT" | awk 'NR == 2 { printf "开始时磁盘可用：%.1f GiB\n", $4 / 1048576 }'
} | tee -a "$RAW"
printf '%-8s %-6s %8s  %s\n' "阶段" "结果" "用时" "说明" > "$SUMMARY"
nfail=0
for s in $stages; do
  echo | tee -a "$RAW"
  echo "==================== ${s}（$(title "$s")）====================" | tee -a "$RAW"
  t0=$(date +%s)
  OUT1=$(mktemp out/tmp/run-all-stage.XXXXXX)
  "s_$s" > "$OUT1" 2>&1
  rc=$?
  dt=$(( $(date +%s) - t0 ))
  cat "$OUT1" >> "$RAW"
  # 屏幕上只留结论行；全部输出在日志里
  grep -E '^(PASS|FAIL|NOTE|RESULT|Ran [0-9]+ tests|OK|FAILED)|错误|^--- ' "$OUT1" | tail -60
  case $rc in
    0) st=PASS ;;
    77) st=SKIP ;;
    *) st=FAIL; nfail=$((nfail + 1)) ;;
  esac
  note=$(grep -E '^RESULT|^Ran [0-9]+ tests|与 base/versions.lock 一致' "$OUT1" | tail -1 | sed -E 's/^\[psl [0-9:]+\] //')
  npass=$(grep -c '^PASS' "$OUT1" || true)
  [ "$npass" = 0 ] || note="${note}（PASS 行 ${npass}）"
  rm -f "$OUT1"
  printf '%-8s %-6s %7ss  %s\n' "$s" "$st" "$dt" "$(title "$s")：$note" >> "$SUMMARY"
  echo ">>> $st $s ${dt}s" | tee -a "$RAW"
  if [ $st = FAIL ] && [ $keep_going = 0 ]; then echo "（$s 失败：停在这里；--keep-going 可继续）" | tee -a "$RAW"; break; fi
done
if [ $nfail = 0 ]; then echo "RESULT: PASS（${STAMP}，日志 logs/base/run-all-$STAMP.log）" >> "$SUMMARY"
else echo "RESULT: FAIL（$nfail 个阶段；${STAMP}，日志 logs/base/run-all-$STAMP.log）" >> "$SUMMARY"; fi
{
  echo
  echo "==================== 汇总 ===================="
  df -k "$ROOT" | awk 'NR == 2 { printf "结束时磁盘可用：%.1f GiB\n", $4 / 1048576 }'
  cat "$SUMMARY"
} | tee -a "$RAW"
[ $nfail = 0 ]
