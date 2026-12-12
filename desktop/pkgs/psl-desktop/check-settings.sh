#!/bin/bash
# PKGBUILD 的 check()：设置的读写规则（psl-desktopctl settings …，不需要 psl-spaced 和合成器）。参数：包的源目录。
set -euo pipefail
D=$1; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export XDG_RUNTIME_DIR=$T/rt XDG_CONFIG_HOME=$T/config HOME=$T/home PSL_DESKTOP_LIB=$D PSL_DESKTOP_LAUNCHER_SYSTEM=$D/launcher.conf
unset PSL_DESKTOP_LAUNCHER PSL_DESKTOP_CONFIG
mkdir -p "$XDG_RUNTIME_DIR" "$HOME"
F=$XDG_CONFIG_HOME/psl-desktop/settings; L=$XDG_CONFIG_HOME/psl-desktop/launcher.conf
N=0
dc() { bash "$D/psl-desktopctl" settings "$@"; }
fail() { echo "check-settings: $*" >&2; exit 1; }
is() { N=$((N+1)); [ "$2" = "$3" ] || fail "$1：得到 [$2]，应当是 [$3]"; }
refuse() { N=$((N+1)); local what=$1; shift; if dc "$@" >/dev/null 2>&1; then fail "应当拒绝：$what"; fi; }

is "默认的距离" "$(dc get launch.distance)" 1.20
is "默认的宽度" "$(dc get launch.width)" auto
is "还没有改过时不建文件" "$([ -e "$F" ] && echo yes || echo no)" no
is "改距离" "$(dc set launch.distance 0.9)" "OK launch.distance=0.90"
is "改了之后读回来（另一个进程）" "$(dc get launch.distance)" 0.90
is "写进了文件" "$(cat "$F")" "launch.distance=0.90"
is "改宽度" "$(dc set launch.width 0.4)" "OK launch.width=0.40"
is "列出全部" "$(dc list | xargs)" "launch.distance=0.90 launch.width=0.40 launcher=$D/launcher.conf"
is "不带子命令 = list" "$(dc | xargs)" "launch.distance=0.90 launch.width=0.40 launcher=$D/launcher.conf"
refuse "距离太大" set launch.distance 99
refuse "距离太小" set launch.distance 0.1
refuse "距离不是数" set launch.distance near
refuse "距离是负数" set launch.distance -1
refuse "宽度是 0" set launch.width 0
refuse "没有这个键" set window.colour red
refuse "读没有的键" get window.colour
is "被拒绝之后值没有变" "$(dc get launch.distance) $(dc get launch.width)" "0.90 0.40"
is "同一个键改第二次只留一行" "$(dc set launch.distance 1.5 >/dev/null; grep -c '^launch.distance=' "$F")" 1
is "宽度改回 auto" "$(dc set launch.width auto)" "OK launch.width=auto"
printf 'launch.distance=banana\nlaunch.width=77\n' > "$F"
is "文件里的值不合法时用默认值" "$(dc get launch.distance) $(dc get launch.width)" "1.20 auto"
dc set launch.distance 2 >/dev/null
is "恢复一个键的默认值" "$(dc reset launch.distance >/dev/null; dc get launch.distance)" 1.20
dc set launch.distance 2 >/dev/null
is "全部恢复默认" "$(dc reset all >/dev/null; dc get launch.distance; [ -e "$F" ] && echo yes || echo no)" "1.20
no"
# 启动器的列表
SYS=$(grep -v '^[[:space:]]*#' "$D/launcher.conf" | grep -c '|')
is "没有改过时列的是系统的列表" "$(dc launcher list | grep -c '|')" "$SYS"
is "加一项" "$(dc launcher add note 640x400 0.5 foot --app-id %APPID% -e sh -c "'echo hi; exec sleep infinity'")" "OK added note"
is "加了之后用的是用户的列表" "$(dc list | sed -n 's/^launcher=//p')" "$L"
is "用户的列表 = 系统的各项 + 新的一项" "$(dc launcher list | grep -c '|')" "$((SYS + 1))"
is "新的一项原样写进去了" "$(dc launcher list | tail -n1)" "note|640x400|0.50|foot --app-id %APPID% -e sh -c 'echo hi; exec sleep infinity'"
refuse "重名" launcher add note 640x400 0.5 foot
refuse "名字里有大写" launcher add Note 640x400 0.5 foot
refuse "像素尺寸不对" launcher add other 640 0.5 foot
refuse "像素尺寸太小" launcher add other 10x10 0.5 foot
refuse "宽度越界" launcher add other 640x400 9 foot
refuse "没有命令" launcher add other 640x400 0.5
is "被拒绝之后列表没有变" "$(dc launcher list | grep -c '|')" "$((SYS + 1))"
is "去掉一项" "$(dc launcher remove terminal)" "OK removed terminal"
is "去掉之后少一项，剩下的里面没有它" "$(dc launcher list | grep -c '|') $(dc launcher list | grep -c '^terminal|' || true)" "$SYS 0"
refuse "去掉没有的项" launcher remove nothing
is "回到系统的列表" "$(dc launcher reset)" "OK launcher list is $D/launcher.conf"
is "回去之后是系统的各项" "$(dc launcher list | grep -c '|') $([ -e "$L" ] && echo yes || echo no)" "$SYS no"
echo "check-settings: ${N} 项通过"
