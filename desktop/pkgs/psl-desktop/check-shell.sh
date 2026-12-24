#!/bin/bash
# PKGBUILD 的 check()：外壳模式的配置文件。写错的键外壳只会跳过，写错的按键绑定 sway 只会记一行日志，所以在这里查。
# 参数：包的源目录。
set -euo pipefail
D=$1; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
N=0
fail() { echo "check-shell: $*" >&2; exit 1; }
ok() { N=$((N+1)); }
lines() { grep -vE '^(#.*)?$' "$1" || true; }

[[ $(lines "$D/desktop.env") =~ ^PSL_SPACED_SHELL=[01]$ ]] || fail "desktop.env 应当只有一行 PSL_SPACED_SHELL=0 或 1"; ok

# shell.conf：读法同 psl-shell 的 settings.c，键和取值见 docs/05-shell.md 第 7 节
declare -A V=()
while IFS= read -r line; do
  key=${line%%=*}; value=${line#*=}
  [ "$key" != "$line" ] || fail "shell.conf：不是 键=值：$line"
  [ -z "${V[$key]+x}" ] || fail "shell.conf：${key} 写了两次"
  case "$key" in
    pointing) re='eyes|head' ;;
    pinch) re='light|standard|firm' ;;
    window_size) re='large|medium|small' ;;
    immersion) re='0(\.[0-9]+)?|1' ;;
    dnd|motion|setup) re='[01]' ;;
    lock_after) re='[0-9]{1,3}|[12][0-9]{3}|3[0-5][0-9]{2}|3600' ;;
    eyes) re='' ;;
    language) re='auto|zh|en' ;;
    keyboard) re='auto|asked' ;;
    typing) re='auto|zh|en' ;;
    environment) re='none|lake|clouds|night|studio' ;;
    picture) re='window|view' ;;
    dock|hidden|first|hide) re='([A-Za-z0-9._-]+(,[A-Za-z0-9._-]+)*)?' ;;
    sizes) re='' ;;
    names_zh) re='([A-Za-z0-9._-]+=[^=,]+(,[A-Za-z0-9._-]+=[^=,]+)*)?' ;;
    *) fail "shell.conf：没有这个键：$key" ;;
  esac
  [[ $value =~ ^($re)$ ]] || fail "shell.conf：${key} 的值不对：$value"
  V[$key]=$value; ok
done < <(lines "$D/shell.conf")
[ "${#V[@]}" = 20 ] || fail "shell.conf 应当把 20 个键都写出来，现在有 ${#V[@]} 个"; ok
for app in ${V[dock]//,/ } ${V[first]//,/ }; do
  case ",${V[hide]}," in *",$app,"*) fail "shell.conf：${app} 既要显示又列在 hide 里" ;; esac
done; ok

# 两个绑定模式。头显的键和电源键在两个里都要有，不然锁着的时候音量、电源不管用，手看不见时也开不了锁。两个一起按着时的松开，
# 每一对都要有绑定（原因见 sway-shell.conf），不然 psl-spaced 会以为键一直按着
block() { sed -n "/^mode \"$1\" {\$/,/^}\$/p" "$D/sway-shell.conf" | grep -E '^[[:space:]]*bindsym ' || true; }
keys=(XF86HomePage XF86WebCam XF86AudioRaiseVolume XF86AudioLowerVolume XF86PowerOff)
[ "$(grep -cE '^mode "' "$D/sway-shell.conf")" = 2 ] || fail "sway-shell.conf：应当有两个绑定模式，psl-shell 和 psl-shut"
for mode in psl-shell psl-shut; do
  block "$mode" > "$T/$mode"; [ -s "$T/$mode" ] || fail "sway-shell.conf：没有绑定模式 $mode"
  for ((i = 0; i < ${#keys[@]}; i++)); do
    for ((j = i + 1; j < ${#keys[@]}; j++)); do
      grep -qE "^[[:space:]]*bindsym --release .*(${keys[i]}\+${keys[j]}|${keys[j]}\+${keys[i]}) exec " "$T/$mode" \
        || fail "sway-shell.conf，$mode：${keys[i]} 和 ${keys[j]} 一起按着时，松开没有绑定"
    done
  done
  grep -E 'XF86' "$T/$mode" > "$T/$mode.keys"; ok
done
cmp -s "$T/psl-shell.keys" "$T/psl-shut.keys" || { diff "$T/psl-shell.keys" "$T/psl-shut.keys" >&2 || true; fail "sway-shell.conf：头显的键在两个绑定模式里不一样"; }; ok
# 锁着时只有这些：头显的键，和什么也不做的鼠标按键（6.9）。别的键绑在这里就到不了数字盘，或者在锁着的时候做了不该做的事
ours="(${keys[0]}$(printf '|%s' "${keys[@]:1}"))"
odd=$(grep -vE "^[[:space:]]*bindsym (--(release|no-repeat|inhibited|locked) )*$ours(\+$ours)? exec (\"psl-spacectl [^\"]*\"|psl-spacectl [^;]*)\$" "$T/psl-shut" \
  | grep -vE '^[[:space:]]*bindsym --whole-window (button[1-9]|BTN_FORWARD|BTN_BACK|BTN_TASK) nop$' || true)
[ -z "$odd" ] || fail "sway-shell.conf：这些不能放在 psl-shut 里：$odd"; ok
for button in button{1..9} BTN_FORWARD BTN_BACK BTN_TASK; do
  grep -qE "^[[:space:]]*bindsym --whole-window $button nop\$" "$T/psl-shut" || fail "sway-shell.conf，psl-shut：没有挡住鼠标的 $button"
done; ok

# 锁着的时候没有外壳就没有数字盘，所以不管它怎样结束、结束多少次，都要再起来（6.9、10.1）
for line in Restart=always StartLimitIntervalSec=0; do
  grep -qx "$line" "$D/psl-shell.service" || fail "psl-shell.service：没有 $line"
done; ok

# sway 自己检查两份按键绑定（旧规则的一份定义了外壳的一份要用的 $psl）。不用 include：被包含的文件里有错时
# sway --validate 照样返回 0
if command -v sway >/dev/null; then
  cat "$D/sway-desktop.conf" "$D/sway-shell.conf" > "$T/sway.conf"
  XDG_RUNTIME_DIR=$T WLR_BACKENDS=headless WLR_RENDERER=pixman sway --validate -c "$T/sway.conf" > "$T/sway.log" 2>&1 \
    || { cat "$T/sway.log" >&2; fail "sway 不接受按键绑定"; }
  ok
else
  echo "check-shell: 没有 sway，按键绑定没有检查"
fi

# 等宽字体：绑定要是 strong（(s)），不然中文环境里 fontconfig 仍然先按语言挑
if command -v fc-pattern >/dev/null; then
  got=$(FONTCONFIG_FILE=$D/fonts.conf fc-pattern -c monospace 2>&1)
  [[ $got == *'"Adwaita Mono"(s) "monospace"'* && $got != *'Fontconfig '* ]] || fail "fonts.conf：monospace 没有定为 Adwaita Mono：$got"; ok
else
  echo "check-shell: 没有 fc-pattern，等宽字体没有检查"
fi
echo "check-shell: ${N} 项通过"
