#!/bin/bash
# PKGBUILD 的 check()：布局文件的读写规则。参数：构建目录、默认布局文件。
set -euo pipefail
B=$1; DEF=$2; T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
fail() { echo "check-layout: $*" >&2; exit 1; }
[ "$("$B/psl-spaced" --check-layout "$DEF" | grep -c '^window ')" = 3 ] || fail "默认布局应当读出 3 个窗口"
"$B/psl-spaced" --check-layout "$DEF" | grep -q '^window id=browser anchor=room pinned=0 pos=0.000000,1.800000,-1.600000 ' || fail "默认布局的 browser 一行读得不对"
bad() {   # bad <说明> <文件内容>：这份布局必须被拒绝
  printf '%s\n' "$2" > "$T/bad"
  if "$B/psl-spaced" --check-layout "$T/bad" >/dev/null; then fail "应当拒绝：$1"; fi
}
H='# psl-desktop layout v1'; W='window id=a anchor=room pinned=0 pos=0,1,-1 ori=0,0,0,1 width=0.8 pixels=1280x800'
printf '%s\n%s\n' "$H" "$W" > "$T/good"; "$B/psl-spaced" --check-layout "$T/good" >/dev/null || fail "最小的合法布局被拒绝"
bad "没有版本行" "$W"
bad "缺字段" "$H
window id=a anchor=room pinned=0 pos=0,1,-1 ori=0,0,0,1 width=0.8"
bad "位置不是三个数" "$H
window id=a anchor=room pinned=0 pos=0,1 ori=0,0,0,1 width=0.8 pixels=1280x800"
bad "宽度越界" "$H
window id=a anchor=room pinned=0 pos=0,1,-1 ori=0,0,0,1 width=50 pixels=1280x800"
bad "像素尺寸越界" "$H
window id=a anchor=room pinned=0 pos=0,1,-1 ori=0,0,0,1 width=0.8 pixels=10x10"
bad "重复的窗口标识" "$H
$W
$W"
bad "未知的键" "$H
$W colour=red"
bad "不是 window 开头的行" "$H
display id=a"
if "$B/psl-spaced" --check-layout "$T/does-not-exist" >/dev/null; then fail "不存在的文件应当报错"; fi
echo "check-layout: 11 项通过"
