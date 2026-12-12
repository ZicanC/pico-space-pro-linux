# shellcheck shell=bash
# /usr/lib/psl-desktop/settings.sh —— 空间桌面的设置。被 psl-desktopctl、psl-launcher-menu、psl-settings-menu 引入（source）。
#
# 设置存在用户的配置目录里，改了立即写盘，会话重启、重新开机之后还在：
#   ${XDG_CONFIG_HOME:-~/.config}/psl-desktop/settings        每行 键=值；没有写的键用默认值
#   ${XDG_CONFIG_HOME:-~/.config}/psl-desktop/launcher.conf   用户自己的启动器列表；有它就不用 /etc/psl/desktop/launcher.conf
#
# 键：
#   launch.distance   启动器开出的新窗口出现在头的正前方多远（米，0.3 到 5，默认 1.20）
#   launch.width      新窗口在空间里的宽度（米，0.1 到 5），或者 auto：用启动器列表里那个应用自己的默认宽度（默认 auto）
# 布局里已经记着的窗口不受这两项影响：它回到上次的位置和大小。
PSL_SETTINGS_DIR=${PSL_DESKTOP_CONFIG:-${XDG_CONFIG_HOME:-${HOME:-/tmp}/.config}/psl-desktop}
PSL_SETTINGS_FILE=$PSL_SETTINGS_DIR/settings
PSL_LAUNCHER_USER=$PSL_SETTINGS_DIR/launcher.conf
PSL_LAUNCHER_SYSTEM=${PSL_DESKTOP_LAUNCHER_SYSTEM:-/etc/psl/desktop/launcher.conf}

settings_keys() { printf '%s\n' launch.distance launch.width; }
settings_default() {
  case "$1" in
    launch.distance) echo 1.20 ;;
    launch.width) echo auto ;;
    *) return 1 ;;
  esac
}
# settings_check <键> <值>：值合法时打印规范写法并返回 0
settings_check() {
  local lo hi
  case "$1" in
    launch.distance) lo=0.3; hi=5 ;;
    launch.width) [ "$2" = auto ] && { echo auto; return 0; }; lo=0.1; hi=5 ;;
    *) return 1 ;;
  esac
  awk -v v="$2" -v lo="$lo" -v hi="$hi" 'BEGIN { if (v !~ /^[0-9]+(\.[0-9]+)?$/ || v + 0 < lo || v + 0 > hi) exit 1; printf "%.2f\n", v }'
}
# settings_get <键>：文件里写着而且合法就用它，否则用默认值
settings_get() {
  local v=""
  settings_default "$1" >/dev/null || return 1
  [ -f "$PSL_SETTINGS_FILE" ] && v=$(awk -F= -v k="$1" '$1 == k { v = substr($0, length(k) + 2) } END { print v }' "$PSL_SETTINGS_FILE")
  if [ -n "$v" ] && v=$(settings_check "$1" "$v"); then echo "$v"; else settings_default "$1"; fi
}
# settings_write <键> <值|空>：改一个键（值为空 = 去掉这一行，回到默认值）。先写临时文件再改名
settings_write() {
  mkdir -p "$PSL_SETTINGS_DIR" || return 1
  { [ -f "$PSL_SETTINGS_FILE" ] && awk -F= -v k="$1" '$1 != k' "$PSL_SETTINGS_FILE"
    [ -z "$2" ] || echo "$1=$2"; } > "$PSL_SETTINGS_FILE.tmp" && sync "$PSL_SETTINGS_FILE.tmp" && mv "$PSL_SETTINGS_FILE.tmp" "$PSL_SETTINGS_FILE"
}
# 启动器现在用的是哪一份列表：环境变量 PSL_DESKTOP_LAUNCHER > 用户的 > 系统的
launcher_conf() {
  if [ -n "${PSL_DESKTOP_LAUNCHER:-}" ]; then echo "$PSL_DESKTOP_LAUNCHER"
  elif [ -f "$PSL_LAUNCHER_USER" ]; then echo "$PSL_LAUNCHER_USER"
  else echo "$PSL_LAUNCHER_SYSTEM"; fi
}
launcher_entries() { grep -v '^[[:space:]]*#' "$(launcher_conf)" 2>/dev/null | grep '|'; }
