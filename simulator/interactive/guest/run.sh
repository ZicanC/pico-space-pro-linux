#!/bin/bash
# 交互式模拟器（M5.5 快速模式、M5.6 完整模式）的客体一侧。由 compositor 测试包里的 psl-comptest.service
# 运行（root），内核命令行 psl.comptest=<场景>：interactive-fast、interactive-full 或 interactive-debug（调试模式，在 debug.sh 里）。
# 宿主的启动器是 simulator/interactive/launch.py。
#
# 完整模式（interactive-full）：内核是阶段 B 的 emu / emu-hmd，带 Vivian 驱动栈。启动器把配套的模块树、
# 加载清单、Monado 的环境和开屏工具放在共享目录 full/ 里；这里装模块、等 /dev/lq，Monado 从真的设备节点读数据
# （PICO_SWAN_SOURCE=sim 而不加垫片：和 device 只差一项，多读一条手柄扳机和按键的队列），输入桥写 virtio-serial 口，
# 宿主把它接到 Vivian 模型的 sim-live。
#
# 做的事：
#   1. 把宿主共享目录里的程序拿进来：带实时输入的 copro-sim、垫片、输入桥 psl-simdrive
#   2. psl-copro-sim.service 换成实时模式（运行时的 drop-in，不改包里的单元），Monado 用 copro-sim 的数据源
#   3. 起空间桌面（psl-desktop.target）和输入桥。桌面默认是旧规则：浏览器、终端、文件管理器；宿主 --shell 时是外壳
#   4. 就绪后往控制台打 "PSL-COMPTEST ready …"，之后每秒把状态写到共享目录的 results/status.txt
#   5. 一直运行，直到宿主让客体关机（QMP system_powerdown）；comptest-boot 在这个脚本返回后关机
# 向宿主发信号 = 往控制台打一行 "PSL-COMPTEST ..."（宿主读串口日志）。
set -u
SC=${1:-}
SHARE=/run/psl-comptest; RES=$SHARE/results; RT=/run/user/1000
OPT=/opt/psl-sim; WORK=/run/psl-sim
LIVE=/run/copro-sim/live.sock; STATUS=$RES/simdrive.status    # 输入桥直接写进共享目录（每秒 10 次）
FRAMES=/tmp/psl-desktop-frames.jsonl
SMOKE=0; grep -qw psl.simsmoke /proc/cmdline && SMOKE=1        # 宿主的无窗口自测（launch.py smoke）
# 桌面用哪一种规则：外壳（宿主 --shell，内核命令行 psl.simshell；desktop/docs/05-shell.md）还是旧规则
DESK=classic; grep -qw psl.simshell /proc/cmdline && DESK=shell
# 外壳要不要先走首次设置（05-shell.md 6.10）。镜像里的默认是要，用户自己的文件里写着才不走。这里的磁盘是快照，每次开机都是
# 第一次，所以平时写 0；宿主 --setup（内核命令行 psl.simsetup）时写 1
SETUP=0; grep -qw psl.simsetup /proc/cmdline && SETUP=1
CONF=/home/psl/.config/psl-desktop/shell.conf
# 预览分辨率（宿主 --size）：头显连接器（Virtual-1）从链路模式（bypass 3552x3840）改成这个，Monado 的全屏窗口跟着变小
SIZE=$(sed -n 's/.*psl\.simsize=\([0-9]*x[0-9]*\).*/\1/p' /proc/cmdline)
T0=$(cut -d' ' -f1 /proc/uptime)
mkdir -p "$RES" $OPT $WORK
say() { echo "PSL-COMPTEST $*"; }
uenv() { setpriv --reuid=1000 --regid=1000 --init-groups env HOME=/home/psl USER=psl XDG_RUNTIME_DIR=$RT DBUS_SESSION_BUS_ADDRESS=unix:path=$RT/bus "$@"; }
uctl() { uenv systemctl --user "$@"; }
wd() { uctl show-environment 2>/dev/null | sed -n 's/^WAYLAND_DISPLAY=//p'; }
as_psl() { uenv env SWAYSOCK=$RT/sway-ipc.sock WAYLAND_DISPLAY="$(wd)" "$@"; }
ctl() { as_psl psl-spacectl "$@"; }
uptime_s() { cut -d' ' -f1 /proc/uptime; }
wait_until() {
  local t=$1 what=$2 i=0; shift 2
  while ! "$@" >/dev/null 2>&1; do
    i=$((i+1)); [ $i -ge "$t" ] && { say "timeout $what (${t}s)"; diag "$what"; return 1; }
    sleep 1
  done
  say "reached $what at $(uptime_s)s"
}
# 超时时把相关服务的状态和日志收进共享目录（宿主的 results/diag-<名字>.txt）
diag() {
  {
    echo "== $1 at $(uptime_s)s"
    systemctl --no-pager status psl-copro-sim.service psl-simdrive.service 2>&1 | head -n 40
    journalctl --no-pager -o short-monotonic -u psl-copro-sim.service -u psl-simdrive.service 2>&1 | tail -n 60
    echo "== user units"
    uctl --no-pager list-units --all 'psl-*' 'monado*' 'sway*' 2>&1 | head -n 40
    journalctl --no-pager -o short-monotonic _UID=1000 2>&1 | tail -n 200
    ls -la /run/copro-sim /dev/input 2>&1
    tail -n 40 /run/copro-sim/transcript 2>&1
  } > "$RES/diag-$1.txt" 2>&1
}
session_ready() { [ "$(uctl is-active psl-session.target)" = active ] && grep -q '^PSL_HMD_IS_OUTPUT=' $RT/psl-compositor/state.env; }
windows_ready() { [ "$(ctl list 2>/dev/null | grep -c '^window .* output=HEADLESS-[0-9]* .* uploads=[1-9]')" -ge 3 ]; }
shown() { ctl nodes 2>/dev/null | grep -qE "\"id\":\"($1)\",.*\"visible\":true"; }
# 平时看得见程序坞；首次设置时只有它的页面，锁着时只有数字盘（05-shell.md 6.8）
shell_ready() { shown 'dock|setup|pin'; }
# 宿主 --setup 要首次设置，出来的却是程序坞：镜像里的外壳还没有它
check_setup() { [ $SETUP = 0 ] || ! shown dock || say "no first use, the psl-shell in this image does not have it"; }
# 用户设置里的一项换成 <键> <值>，别的行不动。外壳起来以前用：它起来以后自己写这个文件
setting() {
  local rest
  rest=$(grep -v "^$1=" "$CONF" 2>/dev/null)
  install -d -o psl -g psl /home/psl/.config "${CONF%/*}"
  printf '%s\n' ${rest:+"$rest"} "$1=$2" | install -o psl -g psl -m 644 /dev/stdin "$CONF"
}

say "start $SC kernel=$(uname -r) uptime=${T0}s"
# 调试模式：只有 Arch 和桌面，下面的都不用
# shellcheck source-path=SCRIPTDIR source=debug.sh
[ "$SC" != interactive-debug ] || { . "$SHARE/guest/debug.sh"; exit; }
cp "$SHARE"/bin/* $OPT/ && chmod 755 $OPT/*
FULL=0; [ "$SC" = interactive-full ] && FULL=1
F=$SHARE/full

if [ "$FULL" = 1 ]; then
  # 模块树：内核版本要和共享目录里的一致（启动器按后端的内核挑的）
  REL=$(cat $F/kernelrelease)
  [ "$REL" = "$(uname -r)" ] || say "kernel mismatch running=$(uname -r) modules=$REL"
  mkdir -p /usr/lib/modules && rm -rf "/usr/lib/modules/$REL" && cp -R "$F/modules/$REL" /usr/lib/modules/ && depmod "$REL"
  # 驱动栈带自己的 rpmsg 总线模块；设备节点给 psl 组（Monado 以 psl 运行）。同 psl-emu-vivian 包
  mkdir -p /run/modprobe.d && echo "blacklist virtio_rpmsg_bus" > /run/modprobe.d/psl-emu-vivian.conf
  mkdir -p /run/udev/rules.d
  printf '%s\n' 'KERNEL=="lq", SUBSYSTEM=="misc", GROUP="psl", MODE="0660"' 'KERNEL=="literpc*", GROUP="psl", MODE="0660"' \
    'KERNEL=="copro_*", GROUP="psl", MODE="0660"' > /run/udev/rules.d/70-psl-emu-vivian.rules
  udevadm control --reload 2>/dev/null
  modprobe virtio_console
  n=0; bad=""
  while read -r mod _; do
    case "$mod" in ''|'#'*) continue ;; esac
    if modprobe "$mod"; then n=$((n+1)); else bad="$bad $mod"; fi
  done < $F/modules.list
  say "modules loaded=$n${bad:+ failed=$bad}"
  vivian_nodes() { [ -c /dev/lq ] && [ -c /dev/literpc_ctrl0 ]; }
  wait_until 30 "vivian" vivian_nodes
  udevadm trigger --action=change --subsystem-match=misc --subsystem-match=literpc --subsystem-match=rpmsg >/dev/null 2>&1
  udevadm settle --timeout=5 >/dev/null 2>&1
  # copro-sim 不用：数据来自 Vivian 模型
  systemctl stop psl-copro-sim.service 2>/dev/null
  mkdir -p /run/psl-comptest-env
  cp $F/monado.env /run/psl-comptest-env/monado-sim.env
  LIVE_ARGS="--serial /dev/virtio-ports/psl.live"
  INPUT=gaze,controllers       # 模型的实时输入没有手
  wait_until 30 "liveport" test -c /dev/virtio-ports/psl.live
else
# copro-sim：实时输入。ExecCondition 清空：模拟器镜像里可能有只让 copro-sim 后端运行的条件。
# 记录写到运行目录里的文件：这个 copro-sim 是 monado/pico-swan/sim 的源码版，不像打包版那样把 "-" 当成标准输出
mkdir -p /run/systemd/system/psl-copro-sim.service.d
cat > /run/systemd/system/psl-copro-sim.service.d/40-interactive.conf <<E
[Service]
ExecCondition=
ExecStart=
ExecStart=$OPT/copro-sim /run/copro-sim /run/copro-sim/transcript
Environment=COPRO_SIM_LIVE=$LIVE
Environment=COPRO_SIM_POSE_HZ=500
E
# Monado：数据源是 copro-sim（经垫片）；不按帧推进（实时）。
# 这个文件由 compositor 测试包的 drop-in monado.service.d/20-psl-sim.conf 读（EnvironmentFile=-…）
mkdir -p /run/psl-comptest-env
cat > /run/psl-comptest-env/monado-sim.env <<E
LD_PRELOAD=$OPT/shim.so
COPRO_SIM_DIR=/run/copro-sim
PICO_COPRO_SYSFS=/run/copro-sim/sysfs/
PICO_SWAN_SOURCE=sim
PICO_SWAN_ENABLE=1
PICO_SWAN_HANDS=1
PICO_SWAN_LOG=info
PSL_FRAME_MARK=1
E
systemctl daemon-reload
systemctl restart psl-copro-sim.service
wait_until 30 "copro-sim" test -S $LIVE
LIVE_ARGS="--live $LIVE"
INPUT=gaze,hands,controllers
fi

# 输入桥（root：要独占输入设备）。--start 和桌面默认布局的站位一致（desktop/docs/01-design.md）
# 所有键鼠事件记进 results/record.txt（宿主 launch.py replay 用它重放同一段操作）。--control：psl-spaced 的控制接口，头显上的键
# （旋钮、功能键、音量键）从这里送进去。它属于 psl 用户，root 也能连；桌面还没起来时按的键丢掉
# shellcheck disable=SC2086  # LIVE_ARGS is two words on purpose
systemd-run --quiet --unit=psl-simdrive --collect $OPT/psl-simdrive $LIVE_ARGS --status $STATUS --record $RES/record.txt \
  --control $RT/psl-desktop/control.sock
wait_until 30 "simdrive" test -s $STATUS

if wait_until 600 "session" session_ready; then
  if [ "$FULL" = 1 ]; then
    # 链路模式（PROFILE）：换了就重启合成器，等会话回来（同 psl displaytest 的 session_conf）
    want=$(cat $F/profile)
    if ! grep -q "^PROFILE=$want\$" /etc/psl/compositor.conf; then
      sed -i "s|^PROFILE=.*|PROFILE=$want|" /etc/psl/compositor.conf
      grep -q '^PROFILE=' /etc/psl/compositor.conf || echo "PROFILE=$want" >> /etc/psl/compositor.conf
      uctl stop monado.service 2>/dev/null; rm -f $RT/psl-compositor/state.env
      systemctl try-restart psl-compositor.service psl-compositor-vt.service
      wait_until 300 "session-profile" session_ready
    fi
    say "profile $(sed -n 's/^PSL_PROFILE=//p' $RT/psl-compositor/state.env) mode $(sed -n 's/^PSL_HMD_MODE_W=//p' $RT/psl-compositor/state.env)x$(sed -n 's/^PSL_HMD_MODE_H=//p' $RT/psl-compositor/state.env)"
    SIZE=""                       # 完整模式保留链路的原始分辨率
  fi
  # Monado 的全屏窗口按头显的链路尺寸（bypass 3552x3840）渲染，不跟输出的模式走：输出换成小模式之后，
  # 再用缩放（输出高 / 链路高，小于 1）让 sway 把整张链路帧缩进这个模式里，左右眼并排显示
  hmd=$(sed -n 's/^PSL_HMD_CONNECTOR=//p' $RT/psl-compositor/state.env)
  lh=$(sed -n 's/^PSL_HMD_MODE_H=//p' $RT/psl-compositor/state.env)
  if [ -n "$SIZE" ] && [ -n "$hmd" ] && [ "$hmd" != none ] && [ -n "$lh" ]; then
    sc=$(awk -v h="${SIZE#*x}" -v l="$lh" 'BEGIN { printf "%.6f", h / l }')
    if { as_psl swaymsg -- output "$hmd" mode "$SIZE" >/dev/null 2>&1 || as_psl swaymsg -- output "$hmd" mode --custom "$SIZE" >/dev/null 2>&1; } &&
       as_psl swaymsg -- output "$hmd" scale "$sc" >/dev/null 2>&1
    then say "preview $hmd $SIZE scale $sc"; else say "preview $hmd $SIZE failed"; fi
  fi
  # Monado 要在 copro-sim 换成实时模式之后才启动：会话起得比这里早时，重启一次 Monado
  uctl restart monado.service 2>/dev/null
  # 帧号标记（运行时画在链路帧上；完整模式下模型据此认帧）：Monado 的日志里每合成一帧一行，宿主据此算
  # 合成器实际出帧的速率，完整模式下还拿它和模型的帧号对照
  ( journalctl --no-pager -f -o short-monotonic _UID=1000 2>/dev/null | grep --line-buffered 'PSL frame mark: frame' > "$RES/marks.txt" ) &
  if [ "$FULL" = 1 ]; then
    # 开屏（模型 frame-gate=display：屏没开时不收帧）。参数来自后端描述（72 --bypass / 90）
    # shellcheck disable=SC2046
    $OPT/psl-vst-ap $(cat $F/display-on) > "$RES/display-on.txt" 2>&1
    say "display-on $(tail -n1 "$RES/display-on.txt")"
  fi
  # 旧规则下 psl-spaced 的注视、手和手柄输入默认关着（desktop/docs/03-interaction.md）：打开。都来自输入桥
  uctl set-environment PSL_SPACED_INPUT=$INPUT
  # 这里的 Vulkan 是 CPU 做的，不设就不画环境（desktop/docs/05-shell.md 6.6）。没有选环境时不花时间
  uctl set-environment PSL_SPACED_ENVIRONMENT=1
  # 帧日志（每帧一行，约 250 KB/秒，写在内存里）只在自测时打开：宿主用它量输入桥到应用帧的延迟
  [ "$SMOKE" = 1 ] && uctl set-environment PSL_SPACED_FRAME_LOG=$FRAMES
  if [ $DESK = shell ] && [ ! -f /usr/lib/systemd/user/psl-shell.service ]; then
    DESK=classic; say "no psl-shell in this image, starting the classic desktop"
  fi
  # 桌面的几个服务都读这个文件，它比 set-environment 优先，所以改文件（磁盘是快照，改动不进镜像）
  sed -i '/^PSL_SPACED_SHELL=/d' /etc/psl/desktop/desktop.env 2>/dev/null
  echo "PSL_SPACED_SHELL=$([ $DESK = shell ] && echo 1 || echo 0)" >> /etc/psl/desktop/desktop.env
  echo $DESK > "$RES/desktop.txt"
  [ $DESK = classic ] || setting setup "$SETUP"
  uctl enable psl-desktop.target >/dev/null 2>&1
  uctl start --no-block psl-desktop.target
  if [ $DESK = shell ]; then
    wait_until 600 "shell" shell_ready && check_setup
    # 布局有变动时 sway 才把 Monado 的画面摆到输出的正中。旧规则下开应用就会变动；外壳起来时没有应用，所以把缩放再设一次
    [ -n "${sc:-}" ] && as_psl swaymsg -- output "$hmd" scale "$sc" >/dev/null 2>&1
  else
    wait_until 600 "windows" windows_ready
  fi
fi
as_psl swaymsg -t get_outputs -r > "$RES/outputs.json" 2>/dev/null
cp $RT/psl-compositor/state.env "$RES/state.env" 2>/dev/null
uptime_s > "$RES/ready.txt"
diag ready                          # 就绪时的服务状态和日志，排查画面问题用
say "ready uptime=$(uptime_s)s"

# 状态（每秒一次）：psl-spaced 的帧数 + Monado 是否在跑。宿主据此算帧率。输入桥的状态在 results/simdrive.status
while true; do
  {
    echo "uptime=$(uptime_s)"
    ctl status 2>/dev/null | head -n1
    echo "monado=$(uctl is-active monado.service 2>/dev/null) spaced=$(uctl is-active psl-desktop.service 2>/dev/null)"
  } > "$RES/status.tmp" && mv "$RES/status.tmp" "$RES/status.txt"
  ctl list > "$RES/windows.tmp" 2>/dev/null && mv "$RES/windows.tmp" "$RES/windows.txt"
  ctl status 2>/dev/null | grep '^space ' > "$RES/space.txt"
  [ -f /tmp/psl-typed.txt ] && cp /tmp/psl-typed.txt "$RES/typed.txt"    # 自测在终端里打的那一行
  [ "$SMOKE" = 1 ] && [ -f $FRAMES ] && tail -n 600 $FRAMES > "$RES/frames.tmp" && mv "$RES/frames.tmp" "$RES/frames-tail.jsonl"
  # 调试用：宿主放进共享目录 cmd/ 的脚本（root）在这里执行一次，输出写到 results/cmd-<名字>.out
  for f in "$SHARE"/cmd/*.sh; do
    [ -f "$f" ] || continue
    n=$(basename "$f" .sh); mv "$f" "$WORK/$n.sh"
    ( export RT; bash "$WORK/$n.sh" > "$RES/cmd-$n.tmp" 2>&1; echo "exit=$?" >> "$RES/cmd-$n.tmp"; mv "$RES/cmd-$n.tmp" "$RES/cmd-$n.out" ) &
  done
  sleep 1
done
