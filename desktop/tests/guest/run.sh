#!/bin/bash
# 客体里由 psl-comptest.service 运行（root；入口是 compositor 的测试包，本目录只提供这个脚本）。
# 参数：场景名（内核命令行 psl.comptest=<场景>）：desktop-window | desktop-lease | desktop-replay、desktop-replay-lease、desktop-mr、
# desktop-mr-lease（这四个转给 replay.sh）| desktop-shell（转给 shell.sh）。前两个场景的步骤相同，差别只在
# 内核命令行让头显连接器带不带 non-desktop（Monado 开全屏窗口，还是经 DRM 租约）。
# 这里只负责把东西跑起来、在该截屏的时候发信号、把材料收齐；通过与否由宿主侧的 checks.py 判定。
# 向宿主发信号 = 往控制台打一行 "PSL-COMPTEST ..."（shot = 截屏，key / type = 往虚拟键盘上按键）。
set -u
SC=${1:-}
# 外壳场景用装好的设置（外壳模式）。其余的场景都是旧规则：桌面默认不启用，这时它的单元还没有起来
case "$SC" in desktop-shell*) exec bash "$(dirname "$0")/shell.sh" "$SC" ;; esac
sed -i 's/^PSL_SPACED_SHELL=.*/PSL_SPACED_SHELL=0/' /etc/psl/desktop/desktop.env
# 回放场景（头部位姿和输入来自录制）在另一个脚本里
case "$SC" in desktop-replay*|desktop-mr*) exec bash "$(dirname "$0")/replay.sh" "$SC" ;; esac
SHARE=/run/psl-comptest; RES=$SHARE/results; RT=/run/user/1000
LAYOUT=/home/psl/.local/state/psl-desktop/layout; FRAMES=/tmp/psl-desktop-frames.jsonl
TIMEOUTS=0; KEYSEQ=0
# 等三个窗口就绪的上限（秒）。内核命令行 psl.deskwait=<秒> 可以改（查问题时用短的）
READY_WAIT_S=$(sed -n 's/.*\bpsl\.deskwait=\([0-9]*\).*/\1/p' /proc/cmdline); READY_WAIT_S=${READY_WAIT_S:-2400}
mkdir -p "$RES"
say() { echo "PSL-COMPTEST $*"; }
# setpriv 而不是 runuser：不经过 PAM（每次 runuser 都会建一个 logind 会话，TCG 下要好几秒）
uenv() { setpriv --reuid=1000 --regid=1000 --init-groups env HOME=/home/psl USER=psl XDG_RUNTIME_DIR=$RT DBUS_SESSION_BUS_ADDRESS=unix:path=$RT/bus "$@"; }
uctl() { uenv systemctl --user "$@"; }
wd() { uctl show-environment 2>/dev/null | sed -n 's/^WAYLAND_DISPLAY=//p'; }
as_psl() { uenv env SWAYSOCK=$RT/sway-ipc.sock WAYLAND_DISPLAY="$(wd)" "$@"; }
ctl() { as_psl psl-spacectl "$@"; }
dctl() { as_psl psl-desktopctl "$@"; }
# wait_until <秒> <说明> <命令…>：轮询到命令成功；超时打一行 timeout（宿主侧会判失败）
wait_until() {
  local t=$1 what=$2 i=0; shift 2
  while ! "$@" >/dev/null 2>&1; do
    i=$((i+1)); [ $i -ge "$t" ] && { say "timeout $what (${t}s)"; TIMEOUTS=$((TIMEOUTS+1)); return 1; }
    sleep 1
  done
  say "reached $what (${i}s)"
}
session_ready() { [ "$(uctl is-active psl-session.target)" = active ] && grep -q '^PSL_HMD_IS_OUTPUT=' $RT/psl-compositor/state.env; }
sim_on() {     # Monado 的数据源：copro-sim 模拟的协处理器（和 compositor 的测试相同）
  systemctl start psl-copro-sim.service; say "copro-sim $(systemctl is-active psl-copro-sim.service)"
  mkdir -p /run/psl-comptest-env
  cat > /run/psl-comptest-env/monado-sim.env <<'E'
LD_PRELOAD=/usr/lib/psl-copro-sim/shim.so
COPRO_SIM_DIR=/run/copro-sim
PICO_COPRO_SYSFS=/run/copro-sim/sysfs/
PICO_SWAN_SOURCE=sim
PICO_SWAN_ENABLE=1
PSL_FRAME_MARK=1
PSL_FRAME_MARK_ORIGIN=bl
E
  # 帧号标记带（compositor/docs/06-frame-mark.md）在这里只用它的日志：Monado 每合成一帧记一行，
  # 截屏前靠它等到合成器真的出了新帧。标记带画在左下角 512x8 像素里，不在任何窗口附近
}
MONADO_SINCE=$(date '+%Y-%m-%d %H:%M:%S')
last_mark() { journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$MONADO_SINCE" | sed -n 's/.*PSL frame mark: frame \([0-9]*\) .*/\1/p' | tail -n1; }
mark_reached() { local m; m=$(last_mark); [ -n "$m" ] && [ "$m" -ge "$1" ]; }
mono() { ctl status | sed -n 's/^clock mono_ns=\([0-9]*\)$/\1/p' | awk '{printf "%.3f", $1 / 1e9}'; }
frames() { ctl status | sed -n 's/^OK .* frames=\([0-9]*\) .*/\1/p'; }
# 三个（或给定个数的）窗口都抓到并上传过画面
windows_ready() {
  local l; l=$(ctl list) || return 1
  [ "$(echo "$l" | grep -c '^window .* output=HEADLESS-[0-9]* .* uploads=[1-9]')" = "${1:-3}" ]
}
captures() { ctl list | sed -n 's/.* captures=\([0-9]*\) .*/\1/p' | paste -sd, -; }
uploads_done() { ! ctl list | grep '^window .* output=HEADLESS' | awk '{c=""; u=""; for (i=1;i<=NF;i++) { if ($i ~ /^captures=/) c=substr($i,10); if ($i ~ /^uploads=/) u=substr($i,9) } if (c != u) print}' | grep -q .; }
# 画面稳定：连续 12 秒没有新的抓取，而且每次抓取都已经上传
settle() {
  local last="" same=0 i=0 cur
  while [ $same -lt 4 ] && [ $i -lt 100 ]; do
    cur=$(captures); if [ "$cur" = "$last" ] && uploads_done; then same=$((same+1)); else same=0; last=$cur; fi
    i=$((i+1)); sleep 3
  done
  [ $same -ge 4 ] || { say "timeout settle"; TIMEOUTS=$((TIMEOUTS+1)); }
}
frames_advanced() { local f; f=$(frames); [ -n "$f" ] && [ "$f" -ge "$1" ]; }
# shot <名字>：窗口表、窗口树、每个窗口的参考截图（合成器对它的虚拟输出的截图），然后请宿主对 QEMU 的显示输出截屏。
# 截屏前要等最新的窗口内容和布局进了头显画面：先等 psl-spaced 再提交 2 帧，再等 Monado 在那之后又合成出 3 帧
# （客户端提交得比合成器出帧快，只数客户端的帧不够）
shot() {
  local name=$1 id out f0 m0
  settle
  ctl list > "$RES/$name-list.txt"
  as_psl swaymsg -t get_tree -r > "$RES/$name-tree.json" 2>/dev/null
  sed -n 's/^window id=\([^ ]*\) .* output=\(HEADLESS-[0-9]*\) .*/\1 \2/p' "$RES/$name-list.txt" | while read -r id out; do
    # psl 用户写不了 9p 共享目录（宿主文件属于别的 uid），先写到 /tmp 再由 root 拷过去
    as_psl grim -o "$out" -t ppm "/tmp/ref-$id.ppm" 2>>"$RES/grim.err"
    cp "/tmp/ref-$id.ppm" "$RES/$name-ref-$id.ppm" 2>>"$RES/grim.err"; rm -f "/tmp/ref-$id.ppm"
  done
  f0=$(frames); wait_until 600 "frames-$name" frames_advanced $(( ${f0:-0} + 2 ))
  m0=$(last_mark); wait_until 900 "marks-$name" mark_reached $(( ${m0:-0} + 3 ))
  rm -f "$RES/ack-$name"
  local mb ma
  mb=$(mono); say "shot $name"; wait_until 300 "ack-$name" test -e "$RES/ack-$name"; ma=$(mono)
  printf 'mono_before=%s\nmono_after=%s\nlag=90\nhow=qemu\n' "$mb" "$ma" > "$RES/$name.meta"
}
# key <键…>：请宿主在虚拟键盘上按键（一个参数是一组同时按下的键）。type <文字>：逐字打出来并回车
key() { KEYSEQ=$((KEYSEQ+1)); rm -f "$RES/ack-key-$KEYSEQ"; say "key $KEYSEQ $*"; wait_until 120 "ack-key-$KEYSEQ" test -e "$RES/ack-key-$KEYSEQ"; }
type_text() { KEYSEQ=$((KEYSEQ+1)); rm -f "$RES/ack-key-$KEYSEQ"; say "type $KEYSEQ $*"; wait_until 300 "ack-key-$KEYSEQ" test -e "$RES/ack-key-$KEYSEQ"; }
focused_window() {   # 键盘焦点所在的输出对应的窗口标识
  local out; out=$(as_psl swaymsg -p -t get_outputs | sed -n 's/^Output \([^ ]*\) .*(focused).*/\1/p' | head -n1)
  ctl list | sed -n "s/^window id=\([^ ]*\) .* output=$out .*/\1/p"
}
focus_by_key() {     # 按 Super+Tab 直到焦点到了指定的窗口（最多 5 次）
  local i
  for i in 1 2 3 4 5; do
    [ "$(focused_window)" = "$1" ] && { say "focus $1 ok"; return 0; }
    key meta_l+tab; sleep 2
  done
  [ "$(focused_window)" = "$1" ] || { say "timeout focus-$1"; TIMEOUTS=$((TIMEOUTS+1)); }
}
win_field() { ctl list | sed -n "s/^window id=$1 .* $2=\([^ ]*\).*/\1/p"; }
changed() { [ "$(win_field "$1" "$2")" != "$3" ]; }
# key_until <窗口> <字段> <键>：按键，等到这个窗口的这个字段变了（按键经 sway 的绑定、psl-desktopctl 到 psl-spaced）
key_until() { local old; old=$(win_field "$1" "$2"); key "$3"; wait_until 180 "key-effect-$1-$2" changed "$1" "$2" "$old"; }
no_proc() { ! pgrep -x "$1"; }
# 应用那个单元是 oneshot：它变成 active 表示三个应用的窗口都出现过了（虚拟输出一建好就能抓到黑的一帧，
# 所以只看“抓到并上传过”不够）
apps_started() { [ "$(uctl is-active psl-desktop-apps.service)" = active ]; }
files_resized() { ctl list | grep -q 'id=files .* captured=1200x700'; }
old_gone() { local p; for p in $OLD_PIDS; do kill -0 "$p" 2>/dev/null && return 1; done; return 0; }
app_pids() { for n in netsurf-gtk3 foot thunar; do pgrep -x "$n" | head -n1; done | paste -sd, -; }
collect() {
  cp "$FRAMES" "$RES/frames.jsonl" 2>/dev/null
  cp /etc/psl/desktop/default-layout "$RES/default-layout"
  cp $RT/psl-compositor/monado.env "$RES/monado-env.txt" 2>/dev/null
  cp $RT/psl-compositor/state.env "$RES/state.env" 2>/dev/null
  journalctl --no-pager -b -o short-monotonic > "$RES/journal.txt" 2>&1
  journalctl --no-pager -b -o cat _SYSTEMD_USER_UNIT=monado.service > "$RES/monado.log" 2>&1
  journalctl --no-pager -b -o cat _SYSTEMD_USER_UNIT=psl-desktop.service > "$RES/spaced.log" 2>&1
  journalctl --no-pager -b -o cat _SYSTEMD_USER_UNIT=psl-desktop-apps.service > "$RES/session.log" 2>&1
  uctl --failed --no-legend > "$RES/failed-user-units.txt" 2>&1
  systemctl --failed --no-legend > "$RES/failed-units.txt" 2>&1
  as_psl swaymsg -t get_outputs -r > "$RES/outputs.json" 2>/dev/null
  cat /proc/cmdline > "$RES/cmdline.txt"; uname -r > "$RES/kernel.txt"
  pacman --dbpath /usr/lib/psl/pacman -Q monado-pico psl-compositor psl-desktop netsurf thunar foot sway > "$RES/versions.txt" 2>&1
  free -m > "$RES/free.txt" 2>&1
  { echo "input=qmp-keyboard"; echo "timeouts=$TIMEOUTS"; } > "$RES/steps.txt"
}

say "begin $SC kernel=$(uname -r)"
case "$SC" in desktop-window|desktop-lease) ;; *) say "timeout unknown-scenario-$SC"; say "end $SC"; exit 1;; esac
wait_until 240 "boot-session" session_ready || { systemctl status psl-compositor.service --no-pager -l 2>&1 | tail -n 40; collect; say "end-early $SC"; exit 1; }

# —— 1. 启动空间桌面。布局文件还不存在；文件管理器打开主目录，里面放三个文件夹
sim_on
uenv mkdir -p /home/psl/Documents /home/psl/Downloads /home/psl/Pictures
uctl set-environment PSL_SPACED_FRAME_LOG=$FRAMES PSL_DESKTOP_APP_WAIT_S=900 PSL_DESKTOP_SPACED_WAIT_S=900
uctl enable psl-desktop.target; say "enable rc=$?"
uctl start --no-block psl-desktop.target
wait_until 900 "spaced-control" ctl status
ctl status > "$RES/initial-status.txt"
wait_until "$READY_WAIT_S" "apps-started" apps_started
if ! wait_until "$READY_WAIT_S" "windows-ready" windows_ready; then
  ctl list > "$RES/initial-list.txt" 2>&1
  uctl status psl-desktop.service psl-desktop-apps.service monado.service --no-pager -l > "$RES/units-at-failure.txt" 2>&1
  collect; say "end-early $SC"; exit 1
fi
shot initial

# —— 2. 键盘操作：终端右移两格、放大一档；往终端里打一行字；文件管理器上移一格、缩小一档。浏览器不动
focus_by_key terminal
key_until terminal pos meta_l+right
key_until terminal pos meta_l+right
key_until terminal width meta_l+equal
type_text "echo psl-desktop-ok"
focus_by_key files
key_until files pos meta_l+up
key_until files width meta_l+minus
# 像素尺寸没有绑定按键，用命令改
dctl pixels files 1200 700 > "$RES/pixels.txt" 2>&1
wait_until 300 "files-resized" files_resized
shot moved

# —— 3. 固定：用按键把浏览器固定住，再试着移动和缩放它
focus_by_key browser
key_until browser pinned meta_l+p
{ echo "pin-set=$([ "$(win_field browser pinned)" = 1 ] && echo OK || echo NO)"
  echo "slide-while-pinned=$(dctl slide browser 0.3 0 0 2>&1)"
  echo "scale-while-pinned=$(dctl scale browser 2 2>&1)"; } > "$RES/pin.txt"
key meta_l+right; sleep 5        # 按键也不该移动它
ctl list > "$RES/pin-list.txt"

# —— 4. 重启会话（重启合成器的系统单元：sway、Monado、psl-spaced、三个应用全部重来）
cp "$LAYOUT" "$RES/layout-before-restart"
pids_before=$(app_pids)
SESSION_PIDS="$(pgrep -x sway | head -n1) $(pgrep -x psl-spaced | head -n1) $(pgrep -x monado-service | head -n1)"
rm -f $RT/psl-compositor/state.env
systemctl restart psl-compositor.service
echo "pids_before=$pids_before" > "$RES/restart.txt"
OLD_PIDS=$SESSION_PIDS; wait_until 300 "old-session-gone" old_gone && echo "stopped=1" >> "$RES/restart.txt"
sleep 1; MONADO_SINCE=$(date '+%Y-%m-%d %H:%M:%S')       # 重启后 Monado 的帧号从 1 重新开始：只看新进程的日志
OLD_PIDS=${pids_before//,/ }; wait_until 300 "old-apps-gone" old_gone && echo "apps-gone=1" >> "$RES/restart.txt"
wait_until 300 "session-restarted" session_ready
wait_until 900 "spaced-control-restored" ctl status
ctl status > "$RES/restored-status.txt"
wait_until "$READY_WAIT_S" "apps-started-restored" apps_started
wait_until "$READY_WAIT_S" "windows-ready-restored" windows_ready
cp "$LAYOUT" "$RES/layout-after-restart"
echo "pids_after=$(app_pids)" >> "$RES/restart.txt"
shot restored

# —— 5. 反向用例：关掉文件管理器
pkill -x thunar
wait_until 120 "thunar-gone" no_proc thunar
sleep 5
shot missing

# —— 6. 反向用例：布局文件损坏
uctl stop psl-desktop.target; wait_until 300 "desktop-stopped" no_proc psl-spaced
echo "this is not a layout" > "$LAYOUT"
uctl start --no-block psl-desktop.target
wait_until 900 "spaced-control-corrupt" ctl status
ctl status > "$RES/corrupt-status.txt"
ctl list > "$RES/corrupt-list.txt"

collect
say "end $SC"
