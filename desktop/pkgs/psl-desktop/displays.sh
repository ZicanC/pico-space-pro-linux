# shellcheck shell=bash
# /usr/lib/psl-desktop/displays.sh —— 外壳模式下，一个窗口一块虚拟显示器：建、找、收（docs/05-shell.md 10.3）。
# 被 psl-desktopctl 和 psl-desktop-session 引入（source），用它们的 DIR、STATE 和 ctl。
#
# 窗口 <标识> = 虚拟显示器 HEADLESS-n + 它上面唯一的工作区 desk-<标识> + psl-spaced 里的窗口 <标识>。
# 对应关系记在 $STATE，每行 "标识 输出名"。sway 不重复使用输出名，所以记着的名字不会指到别的显示器。
# 还没有结束的 psl-desktopctl open 占着锁 $DIR/open-<标识>.lock，目录 $DIR/open-<标识>/ 里是它和 psl-app-run 交换的东西。

# 外壳模式还是旧规则。systemd 单元和测试的环境里有 PSL_SPACED_SHELL；sway 的按键绑定启动的命令没有，
# 看现在的会话是哪一种（psl-desktop-session 起外壳会话时建这个文件）
shell_mode() {
  case "${PSL_SPACED_SHELL:-}" in 1) return 0 ;; "") [ -e "$DIR/shell-session" ] ;; *) return 1 ;; esac
}
outputs() { swaymsg -p -t get_outputs | sed -n 's/^Output \([^ ]*\) .*/\1/p'; }
state_get() { [ ! -f "$STATE" ] || awk -v i="$1" '$1 == i {o = $2} END {print o}' "$STATE"; }
# sway 的窗口树，每行一项："workspace <输出> <工作区>"、"window <容器号> <进程号> <工作区>"（浮动的窗口也算）。
# -r 的输出每行一个键，字符串里的引号和换行都转义过，所以窗口的标题骗不了这里
sway_tree() {
  swaymsg -r -t get_tree | awk '
    function value() { sub(/^[^:]*: */, ""); sub(/,$/, ""); gsub(/^"|"$/, ""); return $0 }
    $1 == "\"id\":" { id = value() }
    $1 == "\"type\":" { type = value() }
    $1 == "\"name\":" && type == "output" { out = value() }
    $1 == "\"name\":" && type == "workspace" { ws = value(); print "workspace", out, ws }
    $1 == "\"pid\":" { print "window", id, value(), ws }'
}
# 窗口 <标识> 的工作区上的程序窗口，每行 "容器号 进程号"
windows_of() { sway_tree | awk -v w="desk-$1" '$1 == "window" && $4 == w {print $2, $3}'; }

# 在同一把锁里运行一个函数。几个 open 同时跑时，这样才不会认错“刚建出来的是哪一块”，也不会互相盖掉 $STATE。
# 函数在子 shell 里运行，结果从标准输出拿
locked() {
  mkdir -p "$DIR"
  ( flock -w 30 9 || { echo "等了 30 秒，别的命令还占着虚拟显示器的锁" >&2; exit 1; }; "$@" ) 9> "$DIR/displays.lock"
}
# 显示器 <输出名> 在 sway 的布局里从多高的地方开始。和 psl-desktopctl 的 new_display 一样：排在会话自己建的那些输出下面，互不重叠。
# 左边都是 0：GTK 3 弹出一列候选时把显示器的左边当成窗口的左边，不是 0 就弹到窗口外面去（10.3）
display_top() { echo $((32768 + (${1##*-} + 16) * 8192)); }
# 都放回自己的位置：重读配置的 sway 忘掉了，把它们从左往右排
displays_back() {
  local out places=
  while read -r _ out; do
    [ -z "$out" ] || places+="output $out position 0 $(display_top "$out"); "
  done < <(cat "$STATE" 2>/dev/null)
  [ -z "$places" ] || swaymsg -q -- "$places"
}
# display_new <标识> <宽> <高>：建一块显示器，上面的工作区叫 desk-<标识>，打印输出名。最大 2700x1800。键盘焦点不动。在锁里用
display_new() {
  local before out ws w=$(($2 < 2700 ? $2 : 2700)) h=$(($3 < 1800 ? $3 : 1800))
  before=$(outputs); [ -n "$before" ] || { echo "问不到 sway 有哪些输出" >&2; return 1; }
  swaymsg create_output >/dev/null || { echo "建不了虚拟显示器" >&2; return 1; }
  out=$(outputs | grep -vxF -- "$before" | grep -x 'HEADLESS-[0-9]*' | head -n1)
  [ -n "$out" ] || { echo "建了虚拟显示器但找不到它" >&2; return 1; }
  echo "$1 $out" >> "$STATE"          # 先记下来：后面哪一步不成，display_drop 都能按它收掉
  swaymsg -- output "$out" mode "${w}x${h}" position 0 "$(display_top "$out")" scale 1 >/dev/null \
    || { echo "输出 ${out} 设不上 ${w}x${h}" >&2; return 1; }
  # sway 给新输出配的工作区名字是个数字。改名不动焦点，切过去（workspace desk-…）会
  ws=$(sway_tree | awk -v o="$out" '$1 == "workspace" && $2 == o {print $3; exit}')
  swaymsg "rename workspace \"$ws\" to desk-$1" >/dev/null || { echo "工作区 desk-$1 建不起来" >&2; return 1; }
  echo "$out"
}
state_drop() { [ ! -f "$STATE" ] || { awk -v i="$1" '$1 != i' "$STATE" > "$STATE.tmp" && mv "$STATE.tmp" "$STATE"; }; }   # 在锁里用
# display_drop <标识>：不再显示这个窗口，拔掉它的显示器。早就没有了不算错。上面还有程序的窗口（或者问不到 sway）时
# 不动它，返回 1：拔掉的话 sway 会把窗口搬到别的显示器上去。psl-spaced 连不上时返回 2（显示器已经收掉）。
# 锁只在改 $STATE 时占着：psl-spaced 一帧回答一次，软件渲染下一帧可以很久，别的 open 不用等它
display_drop() {
  local left out rc=0
  left=$(windows_of "$1") && [ -z "$left" ] || return 1
  out=$(state_get "$1")
  ctl detach "$1" >/dev/null 2>&1 || rc=$?
  # psl-spaced 一帧才回答一次。程序可能正好在这时开了下一个窗口：位置还给它
  if left=$(windows_of "$1") && [ -n "$left" ]; then
    [ -z "$out" ] || ctl attach "$1" "$out" >/dev/null 2>&1 || true
    return 1
  fi
  [ -z "$out" ] || swaymsg -- output "$out" unplug >/dev/null 2>&1 || true
  locked state_drop "$1" || true
  [ "$rc" != 2 ] || return 2
}
