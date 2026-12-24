#!/bin/bash
# 客体里（root，由 run.sh 转过来）：外壳场景 desktop-shell。和 tests/in-container/container-shell.sh 是同一段操作、同一份计划
# （tests/shell/tour.py）、同样的结果文件，差别是这里是真的会话：开机进来就是外壳模式（装好的 desktop.env，不改它），
# psl-spaced、psl-shell、会话脚本由 systemd 的用户单元启动和重新拉起，应用各在自己的 scope 里，sway 在 DRM 上，
# 截屏是宿主对 QEMU 的扫描输出截的。
#   1  录制在计划里的帧上停下来，等应用和面板，截屏，再往前走
#   2  杀掉 psl-shell，再杀掉 psl-spaced：各自由 systemd 拉起来，窗口和面板回到原处，应用没有重启；
#      锁着的时候 psl-shell 没了，窗口不露出来
#   3  停下图形会话
# 判定在宿主侧：checks.py 的 desktop-shell 场景（tests/shell/shell_checks.py）。
set -u
SC=${1:-}
SHARE=/run/psl-comptest; RES=$SHARE/results; RT=/run/user/1000
REC=/tmp/rec; TS=/tmp/ts; OUT=/tmp/shell-res; FRAMES=/tmp/psl-desktop-frames.jsonl; EVENTS=$RT/psl-desktop/events.jsonl
TIMEOUTS=0
mkdir -p "$RES"
say() { echo "PSL-COMPTEST $*"; }
uenv() { setpriv --reuid=1000 --regid=1000 --init-groups env HOME=/home/psl USER=psl XDG_RUNTIME_DIR=$RT DBUS_SESSION_BUS_ADDRESS=unix:path=$RT/bus "$@"; }
uctl() { uenv systemctl --user "$@"; }
wd() { uctl show-environment 2>/dev/null | sed -n 's/^WAYLAND_DISPLAY=//p'; }
as_psl() { uenv env SWAYSOCK=$RT/sway-ipc.sock WAYLAND_DISPLAY="$(wd)" "$@"; }
ctl() { as_psl psl-spacectl "$@"; }
wait_until() {
  local t=$1 what=$2 i=0; shift 2
  while ! "$@" >/dev/null 2>&1; do
    i=$((i+1)); [ $i -ge "$t" ] && { say "timeout $what (${t}s)"; TIMEOUTS=$((TIMEOUTS+1)); return 1; }
    sleep 1
  done
  say "reached $what (${i}s)"
}
session_ready() { [ "$(uctl is-active psl-session.target)" = active ] && grep -q '^PSL_HMD_IS_OUTPUT=' $RT/psl-compositor/state.env; }
active() { [ "$(uctl is-active "$1")" = active ]; }
visible() { ctl nodes | grep -q "\"id\":\"$1\",.*\"visible\":true"; }
absent() { ! ctl nodes | grep -q "\"id\":\"$1\","; }
gone() { ! kill -0 "$1" 2>/dev/null; }
collect() {
  cp -R $OUT/. "$RES/" 2>/dev/null
  journalctl --no-pager -b -o short-monotonic > "$RES/journal.txt" 2>&1
  local u
  for u in monado:monado psl-desktop:spaced-t1 psl-shell:shell-t1 psl-desktop-apps:session; do
    journalctl --no-pager -b -o cat _SYSTEMD_USER_UNIT="${u%:*}.service" > "$RES/${u#*:}.log" 2>&1
  done
  uctl --failed --no-legend > "$RES/failed-user-units.txt" 2>&1
  systemctl --failed --no-legend > "$RES/failed-units.txt" 2>&1
  pacman --dbpath /usr/lib/psl/pacman -Q monado-pico psl-compositor psl-desktop psl-desktop-tests psl-copro-sim thunar foot sway > "$RES/versions.txt" 2>&1
  { echo "input=recording"; echo "timeouts=$TIMEOUTS"; } > "$RES/steps.txt"
}

say "begin $SC kernel=$(uname -r)"
wait_until 240 "boot-session" session_ready || { collect; say "end-early $SC"; exit 1; }
if ! { cp -R $SHARE/rec/shell-tour $REC && cp -R $SHARE/ts $TS && [ -f $REC/replay.bin ] && [ -f $TS/run_tour.py ]; }; then
  say "timeout no-recording"; TIMEOUTS=$((TIMEOUTS+1)); collect; say "end-early $SC"; exit 1
fi
chmod -R a+rX $REC $TS
mkdir -p $OUT; chown psl:psl $OUT
cp $REC/manifest.json "$RES/recording-manifest.json"; cp $REC/plan.json "$RES/plan.json"
uenv mkdir -p /home/psl/Documents /home/psl/Downloads /home/psl/Pictures /home/psl/.local/share/applications
uenv tee /home/psl/.local/share/applications/psl-probe.desktop > /dev/null <<D
[Desktop Entry]
Type=Application
Name=Probe
Icon=utilities-terminal
Exec=foot --title Probe -e python3 -B $TS/probe.py /tmp/probe.jsonl
D
uctl set-environment PSL_SPACED_FRAME_LOG=$FRAMES PSL_DESKTOP_APP_WAIT_S=900 PSL_DESKTOP_SPACED_WAIT_S=900 \
  PSL_SPACED_SIM_CLOCK=1 PSL_SPACED_ROOM=$REC/room.json PSL_SPACED_EVENTS=$EVENTS PSL_SHELL_CONF=$TS/tour.conf \
  PSL_SPACED_ENVIRONMENT=1   # 这里的 Vulkan 是 CPU 做的，不设就不画环境（05-shell.md 6.6）
uctl enable psl-desktop.target; say "enable rc=$?"

say "step 1 session with the recording"
systemctl stop psl-compositor.service
wait_until 300 "old-session-gone" sh -c '! pgrep -x sway && ! pgrep -x monado-service'
rm -f $RT/psl-compositor/state.env $FRAMES
systemctl stop psl-copro-sim.service
systemd-run --quiet --unit=psl-desktop-replay-sim --uid=psl --gid=psl -p RuntimeDirectory=copro-sim -p RuntimeDirectoryMode=0755 \
  -E COPRO_SIM_REPLAY=$REC/replay.bin /usr/lib/psl-desktop-tests/copro-sim-replay /run/copro-sim /tmp/copro-sim.transcript
wait_until 60 "copro-sim" test -e /run/copro-sim/ready
mkdir -p /run/psl-comptest-env
cat > /run/psl-comptest-env/monado-sim.env <<'E'
LD_PRELOAD=/usr/lib/psl-copro-sim/shim.so
COPRO_SIM_DIR=/run/copro-sim
PICO_COPRO_SYSFS=/run/copro-sim/sysfs/
PICO_SWAN_SOURCE=sim
PICO_SWAN_ENABLE=1
PICO_SWAN_SIM_CLOCK=frame
PICO_SWAN_LOG=info
PSL_FRAME_MARK=1
PSL_FRAME_MARK_ORIGIN=bl
E
systemctl start psl-compositor.service
wait_until 300 "session" session_ready
wait_until 900 "spaced-control" ctl status
wait_until 900 "session-script" active psl-desktop-apps.service
wait_until 300 "shell" active psl-shell.service
cat $RT/psl-compositor/monado.env /run/psl-comptest-env/monado-sim.env > "$RES/monado-env.txt" 2>/dev/null

say "step 2 the walk"
# run_tour.py 每次截屏前运行这一行：等 psl-spaced 再交 2 帧、Monado 在那之后又合成 3 帧，新的内容才一定在画面里
cat > /tmp/fresh.sh <<'F'
frames() { psl-spacectl status | sed -n 's/^OK .* frames=\([0-9]*\) .*/\1/p'; }
marks() { journalctl --no-pager -b -o cat _SYSTEMD_USER_UNIT=monado.service | sed -n 's/.*PSL frame mark: frame \([0-9]*\) .*/\1/p' | tail -n1; }
f=$(frames); i=0; until [ "$(frames)" -ge $((f + 2)) ]; do i=$((i+1)); [ $i -lt 600 ] || exit 1; sleep 1; done
m=$(marks); i=0; until [ "$(marks)" -ge $((m + 3)) ]; do i=$((i+1)); [ $i -lt 900 ] || exit 1; sleep 1; done
F
as_psl env PSL_SPACED_EVENTS=$EVENTS PSL_TOUR_PROBE=/tmp/probe.jsonl PSL_TOUR_SHOT=host PSL_TOUR_ACK="$RES" PSL_TOUR_FRESH="bash /tmp/fresh.sh" PSL_TOUR_SLOW=30 \
  python3 -B $TS/run_tour.py $REC/plan.json $OUT t1- || TIMEOUTS=$((TIMEOUTS+1))
cp $EVENTS "$RES/t1-events.jsonl"; cp /tmp/probe.jsonl "$RES/t1-probe.jsonl"; cp $FRAMES "$RES/t1-frames.jsonl"
as_psl swaymsg -t get_outputs -r > "$RES/t1-outputs.json"; as_psl swaymsg -t get_tree -r > "$RES/t1-tree.json"
as_psl swaymsg -t get_binding_state -r > "$RES/t1-mode.json"
pgrep -ax thunar > "$RES/t1-thunar.txt"

restarts=$(uctl show -p NRestarts --value psl-shell.service) # 到这里为止不该有
say "step 3 the shell and psl-spaced die"
ctl shell "set window_size small"; sleep 5 # 不是默认的那一档：它们重新起来以后，窗口的大小也要对
ctl nodes > "$RES/r-before-nodes.jsonl"
shell=$(pgrep -x psl-shell); app=$(pgrep -x foot | head -n1)
uctl stop psl-shell.service; wait_until 120 "panels-gone" absent dock
ctl nodes > "$RES/r-noshell-nodes.jsonl"
uctl start psl-shell.service; wait_until 300 "dock" visible dock
new=$(pgrep -x psl-shell)
kill -KILL "$new"; wait_until 120 "shell-killed" gone "$new"
wait_until 300 "dock-back" visible dock; wait_until 300 "bar-back" visible bar:psl-probe
sleep 5; ctl nodes > "$RES/r-shell-nodes.jsonl"
ctl shell lock; wait_until 300 "locked" visible pin   # 密码是走一遍的时候放好的
uctl stop psl-shell.service; wait_until 120 "pad-gone" absent pin
ctl nodes > "$RES/r-dead-nodes.jsonl"
uctl start psl-shell.service; wait_until 300 "pad-back" visible pin
ctl nodes > "$RES/r-pad-nodes.jsonl"
as_psl psl-desktopctl passcode remove; wait_until 300 "open" visible bar:psl-probe
ctl nodes > "$RES/r-open-nodes.jsonl"
uenv ls -A /home/psl/.config/psl-desktop > "$RES/r-files.txt"
spaced=$(pgrep -x psl-spaced)
kill -KILL "$spaced"; wait_until 120 "spaced-killed" gone "$spaced"
wait_until 900 "window-back" visible psl-probe; wait_until 300 "dock-back-2" visible dock; wait_until 300 "bar-back-2" visible bar:psl-probe
sleep 5; ctl nodes > "$RES/r-spaced-nodes.jsonl"
{ echo "shell_restarts=$restarts"; echo "app_before=$app"; echo "app_after=$(pgrep -x foot | head -n1)"; echo "shell_first=$shell"; echo "shell_last=$(pgrep -x psl-shell)"; } > "$RES/recover.txt"

say "step 4 the desktop is stopped"
uctl stop psl-desktop.target
wait_until 300 "desktop-gone" sh -c '! pgrep -x psl-spaced && ! pgrep -x psl-shell && ! pgrep -x foot'
as_psl swaymsg -t get_outputs -r > "$RES/end-outputs.json"
collect
say "end $SC"
