#!/bin/bash
# 客体里由 psl-comptest.service 运行（root）。参数：场景名（内核命令行 psl.comptest=<场景>）。
# 这里只负责"把东西跑起来、在该截屏的时候发信号、把日志收齐"；通过与否由宿主侧的 checks.py 根据
# 截屏像素、日志和合成器的输出信息判定。向宿主发信号 = 往控制台打一行 "PSL-COMPTEST ..."。
set -u
SC=${1:-}
SHARE=/run/psl-comptest; RES=$SHARE/results; RT=/run/user/1000; CONF=/etc/psl/compositor.conf
mkdir -p "$RES"
say() { echo "PSL-COMPTEST $*"; }
# setpriv 而不是 runuser：不经过 PAM（每次 runuser 都会建一个 logind 会话，TCG 下要好几秒）
uenv() { setpriv --reuid=1000 --regid=1000 --init-groups env HOME=/home/psl USER=psl XDG_RUNTIME_DIR=$RT DBUS_SESSION_BUS_ADDRESS=unix:path=$RT/bus "$@"; }
uctl() { uenv systemctl --user "$@"; }
wd() { uctl show-environment 2>/dev/null | sed -n 's/^WAYLAND_DISPLAY=//p'; }
as_psl() { uenv env SWAYSOCK=$RT/sway-ipc.sock WAYLAND_DISPLAY="$(wd)" "$@"; }
# wait_until <秒> <说明> <命令…>：轮询到命令成功；超时打一行 timeout（宿主侧会判失败）
wait_until() {
  local t=$1 what=$2 i=0; shift 2
  while ! "$@" >/dev/null 2>&1; do
    i=$((i+1)); [ $i -ge "$t" ] && { say "timeout $what (${t}s)"; return 1; }
    sleep 1
  done
  say "reached $what (${i}s)"
}
# shot <名字>：请宿主对 QEMU 的显示输出截屏（QMP screendump），等它确认
shot() {
  rm -f "$RES/ack-$1"; say "shot $1"
  wait_until 180 "ack-$1" test -e "$RES/ack-$1"
}
# shotwait <名字> <秒>：同上，但宿主会等到画面不再全黑（最多这么多秒）再截
shotwait() {
  rm -f "$RES/ack-$1"; say "shotwait $1 $2"
  wait_until $(($2 + 120)) "ack-$1" test -e "$RES/ack-$1"
}
set_conf() { sed -i "s|^$1=.*|$1=$2|" $CONF; grep -q "^$1=$2\$" $CONF || say "timeout set_conf $1"; }
monado_stopped() { [ "$(uctl is-active monado.service)" != active ]; }
no_proc() { ! pgrep -x "$1"; }
session_ready() { [ "$(uctl is-active psl-session.target)" = active ] && grep -q '^PSL_HMD_IS_OUTPUT=' $RT/psl-compositor/state.env; }
restart_session() {   # 改了 compositor.conf 之后
  uctl stop monado.service 2>/dev/null
  rm -f $RT/psl-compositor/state.env
  systemctl restart psl-compositor.service
  wait_until 180 "session-$1" session_ready
  snapshot "$1"
}
snapshot() {          # 记录合成器眼里的输出和生成的配置
  as_psl swaymsg -t get_outputs -r > "$RES/outputs-$1.json" 2>"$RES/outputs-$1.err"
  as_psl swaymsg -t get_tree -r > "$RES/tree-$1.json" 2>/dev/null
  cp $RT/psl-compositor/state.env "$RES/state-$1.env" 2>/dev/null
  cp $RT/psl-compositor/sway-generated.conf "$RES/sway-generated-$1.conf" 2>/dev/null
}
# wl_client <名字> <qemu|grim:输出名> <颜色>：四象限色块全屏 → 截屏
wl_client() {
  local name=$1 how=$2 colors=$3 log; log="$RES/wl-$name.log"
  as_psl psl-wl-fill --fullscreen --colors "$colors" > "$log" 2>&1 &
  wait_until 300 "wl-presented-$name" grep -q 'presented' "$log"
  sleep 3   # 合成器把这一帧翻到屏上
  snapshot "wl-$name"
  case "$how" in
    # 不用固定等待后的 shot：负载高时 3 秒内这一帧可能还没上屏，截到全黑（四个色块都不是黑色，等到非黑不放宽判据）
    qemu) shotwait "$name" 120 ;;
    grim:*)   # 合成器截图。psl 用户写不了 9p 共享目录（宿主文件属于别的 uid），先写到 /tmp 再由 root 拷过去
      as_psl grim -o "${how#grim:}" -t ppm "/tmp/$name.ppm" 2>"$RES/grim-$name.err"; say "grim $name rc=$?"
      cp "/tmp/$name.ppm" "$RES/$name.ppm" 2>>"$RES/grim-$name.err"; rm -f "/tmp/$name.ppm" ;;
  esac
  pkill -TERM -x psl-wl-fill; wait_until 30 "wl-exit-$name" no_proc psl-wl-fill
}
# xr_client <名字>：copro-sim + Monado（socket 激活）+ psl-xr-bars → 提交几帧后截屏
xr_client() {
  local name=$1 log since; log="$RES/xr-$name.log"
  since=$(date '+%Y-%m-%d %H:%M:%S')
  as_psl psl-xr-bars > "$log" 2>&1 &
  if wait_until 900 "xr-frames-$name" grep -q 'frame 4 submitted' "$log"; then
    snapshot "xr-$name"
    shotwait "$name" 420
  fi
  pkill -TERM -x psl-xr-bars; wait_until 240 "xr-exit-$name" no_proc psl-xr-bars
  cp $RT/psl-compositor/monado.env "$RES/monado-env-$name.txt" 2>/dev/null
  uctl stop monado.service; wait_until 120 "monado-stopped-$name" monado_stopped
  journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$since" > "$RES/monado-$name.log" 2>&1
  journalctl --no-pager -o cat -u psl-copro-sim --since "$since" | tail -n 400 > "$RES/copro-sim-$name.log" 2>&1
}
# xr_mark <名字>：打开帧号标记带（PSL_FRAME_MARK=1），psl-xr-bars 画眼标记图案；从 Monado 启动之前到 Monado 画出
# 第 18 帧之间请宿主连续截屏（只留标记带所在的最上面几行），然后截一张整帧
xr_mark() {
  local name=$1 log since; log="$RES/xr-$name.log"
  echo "PSL_FRAME_MARK=1" >> /run/psl-comptest-env/monado-sim.env
  since=$(date '+%Y-%m-%d %H:%M:%S')
  say "burst-start $name"
  as_psl psl-xr-bars --pattern eyemark > "$log" 2>&1 &
  # 等的是 Monado 画出的帧（标记带的帧号），不是客户端提交的帧：软件渲染下合成器几秒才出一帧，客户端提交得快得多
  wait_until 1200 "xr-frames-$name" grep -q 'frame 12 submitted' "$log"
  mark_frames() { journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$since" | grep -q "PSL frame mark: frame $1 "; }
  wait_until 1500 "mark-frames-$name" mark_frames 18
  say "burst-stop $name"; wait_until 180 "ack-$name-burst" test -e "$RES/ack-$name-burst"
  snapshot "xr-$name"
  shotwait "$name" 420
  pkill -TERM -x psl-xr-bars; wait_until 240 "xr-exit-$name" no_proc psl-xr-bars
  cp $RT/psl-compositor/monado.env "$RES/monado-env-$name.txt" 2>/dev/null
  uctl stop monado.service; wait_until 120 "monado-stopped-$name" monado_stopped
  journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$since" > "$RES/monado-$name.log" 2>&1
  journalctl --no-pager -o cat -u psl-copro-sim --since "$since" | tail -n 400 > "$RES/copro-sim-$name.log" 2>&1
}
# xr_dfs <名字> <环境变量…>：DPU 模式下打开 DFS 编码和元数据行（实验格式）+ 帧号标记带，psl-xr-bars 画坐标网格；
# 等客户端的画面上屏之后截一张整帧。环境变量是这一次运行额外给 Monado 的（元数据行在哪头、镜像、注视点、标记带在哪头）
xr_dfs() { local name=$1; shift; xr_pattern "$name" dfsgrid PICO_SWAN_DFS=1 "$@"; }
# xr_pattern <名字> <图案> <环境变量…>：打开帧号标记带，psl-xr-bars 画指定的图案，等客户端的画面上屏之后截一张整帧。
# XR_SHOTS=<n>：之后合成器每再画一帧就再截一张（<名字>-f2 … -f<n>），连续多帧逐帧检查用；XR_ARGS：给客户端的额外参数
MARK_SINCE=
last_mark() { journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$MARK_SINCE" | sed -n 's/.*PSL frame mark: frame \([0-9]*\) .*/\1/p' | tail -n1; }
mark_reached() { [ "$(last_mark)" -ge "$1" ] 2>/dev/null; }
# more_shots <名字> <n>：已经截过 <名字>；合成器每再画一帧截一张，直到一共 n 张。日志里出现"画第 N 帧"到这一帧上屏
# 之间还有一段，所以两张截屏有可能是同一帧，也可能跳过一帧：帧号由检查器从标记带里读，重复的不算
more_shots() {
  local name=$1 n=$2 k m
  for k in $(seq 2 "$n"); do
    m=$(last_mark); wait_until 900 "next-frame-$name-f$k" mark_reached $(( ${m:-0} + 1 )) || return 1
    sleep 2; shot "$name-f$k"
  done
}
xr_pattern() {
  local name=$1 pattern=$2 log since n0; shift 2; log="$RES/xr-$name.log"
  sim_on
  printf '%s\n' PSL_FRAME_MARK=1 "$@" >> /run/psl-comptest-env/monado-sim.env
  since=$(date '+%Y-%m-%d %H:%M:%S'); MARK_SINCE=$since
  as_psl psl-xr-bars --pattern "$pattern" ${XR_ARGS:-} > "$log" 2>&1 &
  if wait_until 1800 "xr-frames-$name" grep -q 'frame 6 submitted' "$log"; then
    # 客户端提交得比合成器出帧快：再等合成器画两帧，屏上一定是客户端的画面了
    n0=$(last_mark); wait_until 1500 "dfs-frames-$name" mark_reached $(( ${n0:-0} + 2 ))
    snapshot "xr-$name"
    shotwait "$name" 420
    more_shots "$name" "${XR_SHOTS:-1}"
  fi
  pkill -TERM -x psl-xr-bars; wait_until 300 "xr-exit-$name" no_proc psl-xr-bars
  cp $RT/psl-compositor/monado.env "$RES/monado-env-$name.txt" 2>/dev/null
  uctl stop monado.service; wait_until 120 "monado-stopped-$name" monado_stopped
  journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$since" > "$RES/monado-$name.log" 2>&1
  journalctl --no-pager -o cat -u psl-copro-sim --since "$since" | tail -n 400 > "$RES/copro-sim-$name.log" 2>&1
}
# xr_seq <名字>：M3 端到端用例里出过隔帧不符的那个顺序（窗口路径，Bypass MR）。头显输出换成 90 Hz 的自定义模式，
# monado.service 重启，先跑单图层的 mr 图案（连续截 XR_SHOTS 帧，<名字>-mr），然后运行时不重启、只把客户端换成
# mrquads（连续截 XR_SHOTS 帧，<名字>-mrquads）
xr_seq() {
  local name=$1 since n0 pat log out
  sim_on
  printf '%s\n' PSL_FRAME_MARK=1 >> /run/psl-comptest-env/monado-sim.env
  since=$(date '+%Y-%m-%d %H:%M:%S'); MARK_SINCE=$since
  out=$(sed -n 's/^PSL_HMD_CONNECTOR=//p' $RT/psl-compositor/state.env)
  as_psl swaymsg -- output "${out:-Virtual-1}" mode --custom 7104x3840@90Hz > "$RES/seq-mode-$name.txt" 2>&1; echo "rc=$?" >> "$RES/seq-mode-$name.txt"
  sleep 5; snapshot "seq-90hz-$name"
  # 运行时先起来一次（带一个客户端），再整个重启
  as_psl psl-xr-bars --pattern mr > "$RES/xr-$name-pre.log" 2>&1 &
  wait_until 1800 "xr-frames-$name-pre" grep -q 'frame 6 submitted' "$RES/xr-$name-pre.log"
  uctl restart monado.service; say "seq monado restarted rc=$?"
  pkill -TERM -x psl-xr-bars; wait_until 300 "xr-exit-$name-pre" no_proc psl-xr-bars
  MARK_SINCE=$(date '+%Y-%m-%d %H:%M:%S')
  for pat in mr mrquads; do
    log="$RES/xr-$name-$pat.log"
    as_psl psl-xr-bars --pattern "$pat" > "$log" 2>&1 &
    if wait_until 1800 "xr-frames-$name-$pat" grep -q 'frame 6 submitted' "$log"; then
      n0=$(last_mark); wait_until 1500 "seq-frames-$name-$pat" mark_reached $(( ${n0:-0} + 2 ))
      snapshot "xr-$name-$pat"
      shotwait "$name-$pat" 420
      more_shots "$name-$pat" "${XR_SHOTS:-1}"
    fi
    # 只换客户端：monado.service 留着
    pkill -TERM -x psl-xr-bars; wait_until 300 "xr-exit-$name-$pat" no_proc psl-xr-bars
    { echo "monado_active=$(uctl is-active monado.service)"; uctl show monado.service -p MainPID -p NRestarts -p ExecMainStartTimestampMonotonic; } > "$RES/seq-monado-$name-$pat.txt" 2>&1
  done
  cp $RT/psl-compositor/monado.env "$RES/monado-env-$name.txt" 2>/dev/null
  uctl stop monado.service; wait_until 120 "monado-stopped-$name" monado_stopped
  journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$since" > "$RES/monado-$name.log" 2>&1
}
# xr_late <名字> <环境变量…>：客户端提交 3 帧之后再建一个交换链（合成器正忙着画一帧的时候）。记录创建的结果，
# 以及之后 Monado 和客户端是不是都还活着、客户端有没有继续出帧
xr_late() {
  local name=$1 log since n; shift; log="$RES/xr-$name.log"
  sim_on
  [ $# = 0 ] || printf '%s\n' "$@" >> /run/psl-comptest-env/monado-sim.env
  since=$(date '+%Y-%m-%d %H:%M:%S')
  as_psl psl-xr-bars --pattern mr --late-swapchain 3 > "$log" 2>&1 &
  late_done() { grep -q 'late swapchain: XR_' "$log" || ! pgrep -x psl-xr-bars; }
  wait_until 2400 "late-swapchain-$name" late_done
  n=$(grep -c 'submitted' "$log")
  more_frames() { [ "$(grep -c 'submitted' "$log")" -ge $((n + 2)) ] || ! pgrep -x psl-xr-bars; }
  wait_until 600 "late-more-$name" more_frames
  { echo "monado=$(uctl is-active monado.service)"; echo "client_procs=$(pgrep -cx psl-xr-bars)"
    echo "frames_at_result=$n"; echo "frames_after=$(grep -c 'submitted' "$log")"; } > "$RES/late-$name.txt"
  pkill -TERM -x psl-xr-bars; wait_until 300 "xr-exit-$name" no_proc psl-xr-bars
  uctl stop monado.service; wait_until 120 "monado-stopped-$name" monado_stopped
  journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$since" > "$RES/monado-$name.log" 2>&1
  journalctl --no-pager -o short-monotonic --since "$since" | grep -E 'monado.service: (Main process exited|Failed)' > "$RES/monado-exit-$name.txt" 2>&1
}
sim_on() {
  systemctl start psl-copro-sim.service; say "copro-sim $(systemctl is-active psl-copro-sim.service)"
  mkdir -p /run/psl-comptest-env
  cat > /run/psl-comptest-env/monado-sim.env <<'E'
LD_PRELOAD=/usr/lib/psl-copro-sim/shim.so
COPRO_SIM_DIR=/run/copro-sim
PICO_COPRO_SYSFS=/run/copro-sim/sysfs/
PICO_SWAN_SOURCE=sim
PICO_SWAN_ENABLE=1
E
}
collect() {
  journalctl --no-pager -b -o short-monotonic > "$RES/journal.txt" 2>&1
  journalctl --no-pager -b -o cat -u psl-compositor.service > "$RES/sway.log" 2>&1
  systemctl --failed --no-legend > "$RES/failed-units.txt" 2>&1
  uctl --failed --no-legend > "$RES/failed-user-units.txt" 2>&1
  cat /proc/cmdline > "$RES/cmdline.txt"; uname -r > "$RES/kernel.txt"
  { for f in /sys/class/drm/card*-*; do echo "$f status=$(cat $f/status) modes=$(tr '\n' ' ' < $f/modes)"; done; } > "$RES/drm-sysfs.txt" 2>&1
  { echo "devtmpfs=$(grep -c devtmpfs /proc/filesystems) vt=$([ -e /sys/class/tty/tty0 ] && echo 1 || echo 0)"; ls -l /dev/dri; id psl; echo "sway_env=$(tr '\0' ' ' < "/proc/$(pgrep -x sway | head -1)/environ" | tr ' ' '\n' | grep -E '^(WLR_RENDERER|LIBSEAT_BACKEND|XDG_SEAT|XDG_SESSION_TYPE)=' | xargs)"; } > "$RES/env.txt" 2>&1
  as_psl vulkaninfo --summary > "$RES/vulkaninfo.txt" 2>&1
  psl-bddisplay boot-display-on > "$RES/bddisplay.txt" 2>&1; echo "rc=$?" >> "$RES/bddisplay.txt"
}

say "begin $SC kernel=$(uname -r)"
boot_done() { case "$(systemctl is-system-running)" in running|degraded) return 0;; *) return 1;; esac; }
if [ "$SC" = nodisplay ]; then
  # —— 没有显示设备（QEMU 不带显卡）：合成器单元应该被启动条件跳过，系统状态是 running 而不是 degraded
  wait_until 240 "boot-finished" boot_done
  sleep 20      # 如果单元在反复重启（RestartSec=2），这段时间里会留下痕迹
  systemctl is-system-running > "$RES/system-state.txt" 2>&1
  systemctl --failed --no-legend > "$RES/failed-units.txt" 2>&1
  systemctl list-jobs --no-legend > "$RES/jobs.txt" 2>&1
  for u in psl-compositor.service psl-compositor-vt.service; do
    echo "== $u"; systemctl show "$u" -p LoadState -p ActiveState -p SubState -p ConditionResult -p NRestarts -p Result -p ExecMainStartTimestampMonotonic
    systemctl cat "$u" 2>/dev/null | grep -E '^(# /|Condition)'
  done > "$RES/compositor-unit.txt" 2>&1
  # 只看包里的单元本身（基础镜像里 stageA 还留着一个同样作用的 drop-in，drop-in 按单元名生效）：
  # 把单元文件原样复制成另一个名字再启动，它也必须被自己的条件跳过，而且系统状态不变
  cp /usr/lib/systemd/system/psl-compositor.service /run/systemd/system/psl-comptest-copy.service
  systemctl daemon-reload; systemctl start psl-comptest-copy.service; echo "start_rc=$?" > "$RES/compositor-unit-copy.txt"
  sleep 8
  { systemctl show psl-comptest-copy.service -p ActiveState -p ConditionResult -p NRestarts -p ExecMainStartTimestampMonotonic
    systemctl cat psl-comptest-copy.service | grep -E '^(# /|Condition)'; echo "state_after=$(systemctl is-system-running)"; } >> "$RES/compositor-unit-copy.txt" 2>&1
  { echo "sys_cards=$(ls -d /sys/class/drm/card[0-9]* 2>/dev/null | wc -l)"; echo "dev_cards=$(ls /dev/dri/card* 2>/dev/null | wc -l)"
    echo "sway_procs=$(pgrep -cx sway)"; echo "logind=$(systemctl is-active systemd-logind.service)"; echo "user=$(systemctl is-active user@1000.service)"
    echo "monado_socket=$(uctl is-active monado.socket)"; echo "devtmpfs=$(grep -c devtmpfs /proc/filesystems) vt=$([ -e /sys/class/tty/tty0 ] && echo 1 || echo 0)"; } > "$RES/nodisplay.txt" 2>&1
  # 没有显示设备时 Monado 仍然要能起来（null 合成器，不上屏）：OpenXR 客户端照样拿到追踪数据
  sim_on
  uenv timeout 600 psl-xr-bars --frames 8 > "$RES/xr-null.log" 2>&1; say "xr-null rc=$?"
  cp $RT/psl-compositor/monado.env "$RES/monado-env-null.txt" 2>/dev/null
  uctl stop monado.service; wait_until 120 "monado-stopped-null" monado_stopped
  journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service > "$RES/monado-null.log" 2>&1
  { echo "system=$(systemctl is-system-running)"; echo "failed_system=$(systemctl --failed --no-legend | wc -l)"; echo "failed_user=$(uctl --failed --no-legend | wc -l)"; } > "$RES/after-xr-null.txt" 2>&1
  journalctl --no-pager -b -o short-monotonic > "$RES/journal.txt" 2>&1
  cat /proc/cmdline > "$RES/cmdline.txt"; uname -r > "$RES/kernel.txt"
  say "end $SC"; exit 0
fi
# —— 开机后不做任何干预：会话应该已经自己起来了（psl-compositor.service → logind 会话 → sway → psl-session.target）
wait_until 150 "boot-session" session_ready || { systemctl status psl-compositor.service --no-pager -l 2>&1 | tail -n 40; loginctl list-sessions; collect; say "end-early $SC"; exit 1; }
{ echo "logind=$(systemctl is-active systemd-logind.service)"; echo "user=$(systemctl is-active user@1000.service)"
  echo "compositor=$(systemctl is-active psl-compositor.service)"; echo "session=$(uctl is-active psl-session.target)"
  echo "monado_socket=$(uctl is-active monado.socket)"; echo "monado_service=$(uctl is-active monado.service)"
  echo "system_state=$(systemctl is-system-running)"
  echo "wayland_display=$(wd)"; echo "seat0_sessions=$(loginctl list-sessions --no-legend | awk '$4=="seat0"{print $3":"$6":"$5}' | xargs)"
  loginctl seat-status seat0 2>&1 | head -30; } > "$RES/boot-units.txt"
snapshot boot

case "$SC" in
  window)
    # 头显连接器是普通输出（开发 / 首次点屏的路径）。默认配置：PROFILE=hmd-bypass
    wl_client wl-bypass qemu ff0000,00ff00,0000ff,ffffff
    sim_on
    xr_client xr-window-bypass
    set_conf PROFILE hmd-dpu; restart_session dpu
    xr_client xr-window-dpu
    # 合成器重新读配置：头显的输出还是链路模式（不回到连接器的首选模式），别的程序建的虚拟显示器还是它给的大小
    { as_psl swaymsg create_output; as_psl swaymsg -- output HEADLESS-1 mode 1280x800; as_psl swaymsg reload; } > "$RES/reload.txt" 2>&1
    sleep 5; snapshot reload
    # 普通显示器（不是头显）：合成器用连接器自己的首选模式
    set_conf HMD_CONNECTOR none; set_conf DESKTOP_OUTPUT hmd; restart_session plain
    wl_client wl-plain qemu 00ffff,ff00ff,ffff00,808080
    ;;
  lease)
    # 头显连接器带 non-desktop（成品的路径）：合成器不把它当桌面，2D 在 HEADLESS-1，Monado 经 DRM 租约直出
    wl_client wl-headless grim:HEADLESS-1 ff0000,00ff00,0000ff,ffffff
    sim_on
    xr_client xr-lease-bypass
    set_conf PROFILE hmd-dpu; restart_session dpu
    xr_client xr-lease-dpu
    ;;
  nopatch)
    # 内核命令行不带头显补丁的参数（等于没打补丁）：模式表里只有 QEMU 给的分辨率，这里 QEMU 给的是 3552x3840
    wl_client wl-nopatch qemu ff0000,00ff00,0000ff,ffffff
    sim_on
    xr_client xr-nopatch-bypass
    # 换成 DPU：模式表里没有 4160x2176 → 走自定义模式的回退（swaymsg -- output … mode --custom …）
    set_conf PROFILE hmd-dpu; restart_session dpu
    xr_client xr-nopatch-dpu
    ;;
  mark-window|mark-lease)
    # 帧号标记带 + 眼标记图案（Stage B 的帧接口，bypass）。mark-window：头显是普通输出，Monado 开全屏窗口；
    # mark-lease：头显带 non-desktop，Monado 经 DRM 租约直出。两者只差内核命令行
    sim_on
    xr_mark "xr-$SC"
    ;;
  dfs-window|dfs-lease)
    # DPU 模式的 DFS 编码 + 帧内元数据行（实验格式）。默认取值：元数据在首行、不镜像、分区居中，标记带挪到左下角。
    # dfs-window 多跑一次变体：元数据在末行、左右镜像、注视点 (0.4, -0.25)，标记带回到左上角
    set_conf PROFILE hmd-dpu; restart_session dpu
    xr_dfs "xr-$SC" PSL_FRAME_MARK_ORIGIN=bl
    [ "$SC" != dfs-window ] || xr_dfs "xr-$SC-var" PICO_SWAN_DFS_META_ROW=bottom PICO_SWAN_DFS_MIRROR=x PICO_SWAN_DFS_GAZE=0.4,-0.25
    ;;
  mr-window|mr-lease)
    # MR 透视的 Alpha 载体（实验格式）：链路帧加宽一倍，右半是 Alpha 图。MR 和 DFS 都由配置文件打开（不是 drop-in），
    # 所以这里也验证了 hmd-bypass-mr / hmd-dpu-mr 两个配置。DPU 下元数据行在首行，标记带挪到左下角
    # 连续截 7 张（至少 6 个不同的帧），逐帧检查（单图层走 Monado 的快速路径）
    XR_SHOTS=7
    set_conf PROFILE hmd-bypass-mr; restart_session mr-bypass
    xr_pattern "xr-$SC-bypass" mr
    set_conf PROFILE hmd-dpu-mr; restart_session mr-dpu
    xr_pattern "xr-$SC-dpu" mr PSL_FRAME_MARK_ORIGIN=bl
    ;;
  mrq-window|mrq-lease)
    # 同上，但客户端提交三个图层（投影图层 + 两个四边形图层）：Monado 走合并图层的路径，合并后的 Alpha 要保留
    # 连续截 7 张（至少 6 个不同的帧），逐帧检查：头在动的时候，头锁定的投影图层不能被重投影（M3 端到端用例里隔帧出现过）
    XR_SHOTS=7
    set_conf PROFILE hmd-bypass-mr; restart_session mr-bypass
    xr_pattern "xr-$SC-bypass" mrquads
    # 反向用例：客户端故意把投影图层的位姿转 0.3°（等于头的运动漏进了位姿）→ 画面被重投影，逐帧检查必须判失败
    XR_SHOTS=2 XR_ARGS="--view-yaw 0.3" xr_pattern "xr-$SC-yaw" mrquads
    if [ "$SC" = mrq-window ]; then
      XR_SHOTS=7 xr_seq "xr-$SC-seq"
      restart_session mr-bypass2
    fi
    set_conf PROFILE hmd-dpu-mr; restart_session mr-dpu
    XR_SHOTS=7 xr_pattern "xr-$SC-dpu" mrquads PSL_FRAME_MARK_ORIGIN=bl
    ;;
  swapchain-lease)
    # 租约路径上运行中创建交换链（Monado 的出错路径）。用 MR 的双倍宽帧是因为它慢：合成器一帧几十秒，
    # 交换链创建里那次 10 秒的等待一定超时。第一次用默认的等待，第二次用 PSL_VK_CMD_WAIT_ATTEMPTS 放宽
    set_conf PROFILE hmd-bypass-mr; restart_session mr-bypass
    xr_late "xr-$SC-default"
    xr_late "xr-$SC-wait" PSL_VK_CMD_WAIT_ATTEMPTS=1800
    ;;
  *) say "timeout unknown-scenario-$SC" ;;
esac
collect
say "end $SC"
