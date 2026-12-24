# shellcheck shell=bash
# 调试模式（launch.py start --mode debug）的客体一侧。run.sh 引入它，用的是 run.sh 的 say、uctl、as_psl、ctl、wait_until、setting。
# 只有 Arch 和桌面：sway、psl-spaced、外壳、应用。没有协处理器的替身，没有 Monado，也没有头显的显示链：psl-spaced 自己把一只眼睛
# 看到的画面画在一个占满屏幕的窗口里（desktop/src/psl-spaced/view.h），鼠标指着哪里就是看着哪里，按下就是捏住。
#   1. 宿主把现在的源码构建好放在共享目录的 desktop-<n>/ 里，desktop-<n>.list 是和上一次不同的文件，文件 desktop 写着 n。把这些文件
#      换上（磁盘是快照，镜像不变），只重启用到它们的程序，换了什么写进 results/update.txt
#   2. 鼠标（QEMU 的平板，报的是位置）直接交给 psl-spaced，sway 不用它
#   3. 日志一直写到 results/log.txt，宿主把它显示出来
UPDATE=$SHARE/desktop; DONE=0
ctl() { as_psl timeout 2 psl-spacectl "$@"; }     # psl-spaced 卡住时它要等 120 秒，下面的循环不能跟着停

# 换上 desktop-<n>.list 里的文件，换好一个打印一行。源码里已经没有的去掉
install_files() {
  local from=$SHARE/desktop-$1 f
  while read -r f; do
    [ -e "$from$f" ] || { rm -f "$f" && echo "$f"; continue; }
    mkdir -p "${f%/*}" && cp --preserve=mode "$from$f" "$f.psl-new" && mv "$f.psl-new" "$f" && echo "$f"
  done < "$from.list"
}
# 镜像里的包带着、现在的源码里没有的文件
leftovers() {
  pacman --dbpath /usr/lib/psl/pacman -Qlq psl-desktop 2>/dev/null | while read -r f; do
    [ ! -f "$f" ] || [ -e "$SHARE/desktop-$1$f" ] || { rm -f "$f" && echo "$f"; }
  done
}
# 换上的文件（每行一个，从标准输入来）是谁用的，就重启谁。psl-spaced 重启时窗口留着，应用不受影响
restart_users() {
  local f all="" spaced="" shell=""
  while read -r f; do
    case "$f" in
      /etc/psl/compositor/*|/usr/lib/systemd/*|/etc/psl/desktop/desktop.env|/usr/lib/psl-desktop/psl-desktop-session) all=1 ;;
      /usr/bin/psl-spaced) spaced=1 ;;
      /usr/bin/psl-shell|/usr/share/psl/*|/usr/lib/psl-desktop/psl-pinyin|/etc/psl/desktop/*) shell=1 ;;
    esac
  done
  if [ -n "$all" ]; then
    # 一个 restart，不是 stop 再 start：停还没有停完时，start 会把排着队的停止取消掉，旧的 psl-spaced 就一直用下去
    uctl daemon-reload; screen; uctl restart --no-block psl-desktop.target
  else
    [ -z "$spaced" ] || uctl restart --no-block psl-desktop.service
    [ -z "$shell" ] || uctl restart --no-block psl-shell.service
  fi
}
update() {
  local n files
  n=$(cat "$UPDATE" 2>/dev/null) && [ -n "$n" ] && [ "$n" != "$DONE" ] || return 0
  DONE=$n
  files=$(install_files "$n"; [ "${1:-}" != first ] || leftovers "$n")
  [ "${1:-}" = first ] || restart_users <<< "$files"
  { echo "$n"; [ -z "$files" ] || echo "$files"; } > "$RES/update.tmp" && mv "$RES/update.tmp" "$RES/update.txt"
}
# 屏幕：读一遍 sway 的配置，再设成宿主要的大小（重新读配置会把它设回去）
screen() {
  local hmd
  hmd=$(sed -n 's/^PSL_HMD_CONNECTOR=//p' "$RT/psl-compositor/state.env")
  as_psl swaymsg reload >/dev/null
  as_psl swaymsg -- output "$hmd" mode "$SIZE" >/dev/null 2>&1 || as_psl swaymsg -- output "$hmd" mode --custom "$SIZE" >/dev/null 2>&1 \
    || say "screen $hmd $SIZE failed"
}
mouse() {
  local d name id
  for d in /sys/class/input/event*; do
    name=$(cat "$d/device/name")
    case "$name" in *[Tt]ablet*) ;; *) continue ;; esac
    MOUSE=/dev/input/${d##*/}
    chgrp psl "$MOUSE" && chmod 660 "$MOUSE"
    id=$(printf '%d:%d:%s' "0x$(cat "$d/device/id/vendor")" "0x$(cat "$d/device/id/product")" "${name// /_}")
    echo "input \"$id\" events disabled" >> /etc/psl/compositor/sway.d/70-psl-debug.conf
    return 0
  done
  say "no mouse"
}

# 调试模式的按键：⌃⌥（Ctrl+Alt）加一个键。Super 键的那些（60-psl-shell.conf）在 Mac 的窗口里到不了客体。
# 一行一个：键，什么时候有用，做什么。open 只在平时；always 在锁屏和首次设置里也有用（05-shell.md 6.8）；hold 和 always 一样，
# 而且按住时一直来。⌃⌥1 到 ⌃⌥9 和 ⌃⌥G 是 QEMU 的窗口自己的，⌃⌥空格是 macOS 的：不能用。
# 启动时的说明（debugmode.py 的 KEYS）、README 的表和 PSLSim 的按钮（Strings.swift）里也是这些键，测试会拿它们和这里比
keys() {
  cat <<'E'
h open psl-spacectl home
c open psl-spacectl shell toggle control
n open psl-spacectl shell toggle notes
t open psl-spacectl shell toggle tasks
k open psl-spacectl shell keyboard
i open psl-spacectl shell typing
w open psl-spacectl shell close-window
Down open psl-spacectl shell minimise
r open psl-spacectl key crown down; sleep 0.6; psl-spacectl key crown up
s open psl-spacectl shell screenshot view
Up open psl-spacectl shell toggle spaces
Left open psl-spacectl shell space previous
Right open psl-spacectl shell space next
x open psl-spacectl shell lock
Return always psl-spacectl key crown down; psl-spacectl key crown up
bracketleft hold psl-spacectl crown -0.05
bracketright hold psl-spacectl crown 0.05
j always psl-spacectl key function down; psl-spacectl key function up
e always for n in 1 2 3 4; do psl-spacectl key function down; psl-spacectl key function up; done
minus always psl-spacectl key volume_down down; psl-spacectl key volume_down up
equal always psl-spacectl key volume_up down; psl-spacectl key volume_up up
l always psl-spacectl room toggle
v always if psl-spacectl status | grep -q ' worn=0 '; then psl-spacectl worn on; else psl-spacectl worn off; fi
y always psl-spacectl view eyes 3 0 0 -2 0 0
u always psl-spacectl view eyes
b always psl-spacectl view eyes off
m always psl-spacectl view type toggle
p always psl-spacectl view palm toggle
o always psl-spacectl view outline toggle
z always psl-spacectl view zoom toggle
0 always psl-spacectl view look 0 0
E
}
# sway 的两个绑定模式：平时的 psl-shell 有全部，锁屏和首次设置的 psl-shut 只有后两种。60-psl-shell.conf 里也有这两段，
# 同名的加在一起。命令写在引号里：在引号外面，sway 会在分号处把一行切开
key_modes() {
  local mode key when what once
  for mode in psl-shell psl-shut; do
    echo "mode \"$mode\" {"
    keys | while read -r key when what; do
      [ "$mode $when" != "psl-shut open" ] || continue
      once="--no-repeat "; [ "$when" != hold ] || once=""
      echo "	bindsym ${once}Ctrl+Mod1+$key exec \"$what\""
    done
    echo "}"
  done
}

key_modes > /etc/psl/compositor/sway.d/70-psl-debug.conf
mouse
# 这里总有一个真键盘：屏幕上的键盘只在叫它的时候出来
[ -e "$CONF" ] || setting keyboard asked
setting setup "$SETUP"
# 正在写的程序卡住了，换上改好的时不等它（平时等 120 秒和 90 秒）。启动也不限次数：一启动就崩溃的 psl-spaced 每 2 秒重来一次，
# 10 秒里满 5 次 systemd 就不再启动它，改好的也不启动
# （psl-desktop-apps 要给应用 5 秒自己关，等得久一点）
for u in psl-desktop:3 psl-shell:3 psl-desktop-apps:15; do
  d=/run/systemd/user/${u%:*}.service.d
  mkdir -p "$d"
  printf '[Unit]\nStartLimitIntervalSec=0\n[Service]\nTimeoutStopSec=%s\n' "${u#*:}" > "$d/50-psl-debug.conf"
done
echo "Environment=PSL_SPACED_VIEW=1 PSL_SPACED_VIEW_MOUSE=${MOUSE:-}" >> /run/systemd/user/psl-desktop.service.d/50-psl-debug.conf
( journalctl --no-pager -f -n 0 -o short-precise --no-hostname _UID=1000 + SYSLOG_IDENTIFIER=systemd-coredump > "$RES/log.txt" 2>/dev/null ) &
if wait_until 600 "session" session_ready; then
  update first
  screen
  uctl daemon-reload
  echo shell > "$RES/desktop.txt"
  uctl start --no-block psl-desktop.target
  # 起不来的那个可能已经改好了，在共享目录里等着
  shell_or_newer() { shell_ready || [ "$(cat "$UPDATE" 2>/dev/null)" != "$DONE" ]; }
  wait_until 60 "shell" shell_or_newer && check_setup
fi
uptime_s > "$RES/ready.txt"
say "ready uptime=$(uptime_s)s"

n=0
while true; do
  update
  for f in "$SHARE"/cmd/*.sh; do       # 宿主放进来的脚本（root）运行一次，输出写到 results/cmd-<名字>.out，和 run.sh 里一样
    [ -f "$f" ] || continue
    c=$(basename "$f" .sh); mv "$f" "$WORK/$c.sh"
    ( export RT; bash "$WORK/$c.sh" > "$RES/cmd-$c.tmp" 2>&1; echo "exit=$?" >> "$RES/cmd-$c.tmp"; mv "$RES/cmd-$c.tmp" "$RES/cmd-$c.out" ) &
  done
  if [ $((n++ % 5)) = 0 ]; then
    {
      echo "uptime=$(uptime_s)"
      ctl status 2>/dev/null | head -n1
      echo "monado=none spaced=$(uctl is-active psl-desktop.service 2>/dev/null)"
    } > "$RES/status.tmp" && mv "$RES/status.tmp" "$RES/status.txt"
    ctl list > "$RES/windows.tmp" 2>/dev/null && mv "$RES/windows.tmp" "$RES/windows.txt"
  fi
  sleep 0.2
done
