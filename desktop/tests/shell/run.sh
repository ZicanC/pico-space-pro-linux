#!/bin/bash
# 外壳的单元测试：规则引擎（src/psl-spaced/shell_core.c）、动画（shell_motion.c）、环境（surround.c）、调试模式画平面画面的那部分
# （flat.c）、整个视野的画面（photo.c）、两边之间的消息（src/shell-proto），几处都写着的快捷键和面板的名字是不是一样
# （test_words.py），还有把场景 shell 的整段操作（tour.py）对着规则引擎演练一遍（test_tour.py）。Mac 和 Linux 上都能直接跑，不需要头显、虚拟机和网络，一分钟左右。每组一行 PASS、FAIL 或 SKIP，最后一行是合计，也写着哪些程序没有跑到底；全部通过时退出码是 0，否则是 1。
# 用法：run.sh [文字]    只跑规则引擎里名字含有这段文字的组，例如 run.sh 3.4（组名以 docs/05-shell.md 的节号开头）
# 环境变量 CC 指定编译器。macOS 的 unix 套接字没有 SOCK_SEQPACKET，用到它的几组在那里跳过。
set -u
HERE=$(cd "$(dirname "$0")" && pwd) || exit 1
SRC=$HERE/../../src
T=$(mktemp -d "${TMPDIR:-/tmp}/psl-shell-unit.XXXXXX") || exit 1
# shellcheck disable=SC2046  # 几个进程号
trap 'kill $(jobs -p) 2> /dev/null; rm -rf "$T"' EXIT
SANITIZE="-g -O1 -fsanitize=address,undefined -fno-sanitize-recover=all"
SYSTEM=""; [ "$(uname)" = Darwin ] && SYSTEM=-D_DARWIN_C_SOURCE
FAILED=0
BROKEN=
: > "$T/out"

# start <名字> <命令…>：在后台跑，输出写进文件。各部分互不相干，所以同时跑
NAMES=() PIDS=()
start() {
  local name=$1; shift
  "$@" > "$T/$name.txt" 2>&1 &
  NAMES+=("$name") PIDS+=($!)
}

# unit <名字> <程序的参数> <编译参数和源文件…>：编译，运行
# shellcheck disable=SC2329  # start 按名字调用
unit() {
  local name=$1 arg=$2; shift 2
  # shellcheck disable=SC2086  # CC 和 SYSTEM 可以是空的或者几个词
  ${CC:-cc} -std=c11 -Wall -Wextra -Werror $SYSTEM "$@" -lm -o "$T/$name" || { echo "FAIL: $name 编译不过"; return 2; }
  "$T/$name" "$arg"
}

# shellcheck disable=SC2329
words() {
  # 缩进：它自己也写“FAIL: ”，合计里只算一组
  if python3 -B "$HERE/test_words.py" 2> "$T/words"; then echo "PASS: words"; else sed 's/^/  /' "$T/words"; echo "FAIL: words"; return 1; fi
}

# shellcheck disable=SC2329
tour() {
  # shellcheck disable=SC2086
  if ${CC:-cc} -std=c11 -Wall -Wextra -Werror $SYSTEM -O1 "$HERE/tour_core.c" "$SRC/psl-spaced/shell_core.c" -lm -o "$T/tour_core" &&
     python3 -B "$HERE/test_tour.py" "$T/tour_core"; then echo "PASS: tour"; else echo "FAIL: tour"; return 1; fi
}

# 等开始了的都跑完。输出按开始的先后打印，也记下来用于合计
finish() {
  local i name rc
  for i in "${!NAMES[@]}"; do
    name=${NAMES[$i]}
    wait "${PIDS[$i]}"; rc=$?
    tee -a "$T/out" < "$T/$name.txt"
    [ "$rc" != 0 ] || continue
    echo "$name 的退出码是 ${rc}"; FAILED=1
    # 跑到底的程序退出码是 1 时一定有失败的组。不是这样，或者是 sanitizer 停下的，后面的组就没有跑
    if [ "$rc" != 1 ] || ! grep -q "^FAIL: " "$T/$name.txt" || grep -qE "Sanitizer: |runtime error: " "$T/$name.txt"; then BROKEN+=" $name"; fi
  done
  NAMES=() PIDS=()
}

# shellcheck disable=SC2086  # SANITIZE 是几个词
start core unit core "${1:-}" $SANITIZE "$HERE/test_core.c" "$SRC/psl-spaced/shell_core.c"
if [ $# = 0 ]; then
  # shellcheck disable=SC2086
  start proto unit proto "$T" $SANITIZE "$HERE/test_proto.c" "$SRC/shell-proto/shell_proto.c"
  # shellcheck disable=SC2086
  start motion unit motion "" $SANITIZE "$HERE/test_motion.c" "$SRC/psl-spaced/shell_motion.c" "$SRC/psl-spaced/shell_core.c"
  # shellcheck disable=SC2086
  start flat unit flat "" $SANITIZE -pthread "$HERE/test_flat.c" "$SRC/psl-spaced/flat.c"
  # shellcheck disable=SC2086
  start surround unit surround "" $SANITIZE -pthread "$HERE/test_surround.c" "$SRC/psl-spaced/surround.c" "$SRC/psl-spaced/environment.c" "$SRC/psl-spaced/shell_core.c"
  # shellcheck disable=SC2086
  start photo unit photo "$T" $SANITIZE -pthread "$HERE/test_photo.c" "$SRC/psl-spaced/photo.c" "$SRC/psl-spaced/flat.c"
  start words words
  start tour tour
  finish
  # 速度要优化过、不带检查、没有别的在跑才有意义
  start speed unit speed speed -O2 "$HERE/test_core.c" "$SRC/psl-spaced/shell_core.c"
fi
finish
count() { grep -c "^$1: " "$T/out"; }
echo "合计：$(count PASS) 组通过，$(count FAIL) 组失败，$(count SKIP) 组跳过${BROKEN:+；没有跑到底：${BROKEN# }}"
exit "$FAILED"
