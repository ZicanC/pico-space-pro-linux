#!/bin/bash
# 外壳面板的行为测试。container-run.sh 装好包之后以 psl 用户运行：测的是装好的 psl-shell，psl-spaced、sway、
# 通知的总线和系统的状态由 tests/shell 里的替身代替；只有 view、prefs（设置应用）、programs（浏览器和文件管理器）、
# modes（平行空间、锁定，外壳是替身）、locked（锁着的时候）、keyboard_view（打中文）和 around（环境）是整个桌面（真的 sway、
# psl-spaced 和应用），画面画在平面上。
# pinyin 只测 psl-pinyin，用的是真的 librime 和词库。
# 不要头显的运行时，半小时左右跑完。协议的单元测试也在这里再编一次、跑一次：
# 其中几组要 SOCK_SEQPACKET，tests/shell/run.sh 在 Mac 上只能跳过它们。
#   /ts（tests/shell，只读） /src/shell-proto（协议的源码，只读） /res（结果：每个文件一份 <名字>.log，shots-<语言>.log）
# 每个文件一行 PASS 或 FAIL，最后一行 RESULT container-parts …；全部通过时退出码是 0。
set -u
RES=/res PASSED=0 FAILED=0
export TMPDIR=/tmp HOME=/tmp/home
mkdir -p "$HOME" && cd /tmp || exit 1

# part <名字>：跑一个测试文件，完整的输出进日志。跳过了测试也算失败：它们要的东西这里都有
part() {
  python3 -B "/ts/test_$1.py" -v > "$RES/$1.log" 2>&1 && ! grep -q '^OK (skipped' "$RES/$1.log"
  echo $? > "/tmp/$1.rc"
}
verdict() {   # verdict <名字> <退出码> <说明>
  if [ "$2" = 0 ]; then echo "PASS  $1  $3"; PASSED=$((PASSED + 1))
  else echo "FAIL  $1  $3（退出码 $2，日志 $1.log）"; FAILED=$((FAILED + 1)); fi
}

# shellcheck disable=SC2015  # 编译不过时退出码也不是 0
cc -std=c11 -Wall -Wextra -Werror -g -O1 -fsanitize=address,undefined -fno-sanitize-recover=all /ts/test_proto.c /src/shell-proto/shell_proto.c \
  -lm -o /tmp/test_proto > "$RES/proto.log" 2>&1 && /tmp/test_proto /tmp >> "$RES/proto.log" 2>&1 && ! grep -q '^SKIP' "$RES/proto.log"
verdict proto $? "$(tail -n1 "$RES/proto.log")"
# 离线画出所有面板的所有状态：画布画不下、区域太小或者重叠时 psl-shell 自己会说出来，退出码不是 0。
# 放不下的字以省略号结束。样例里故意写得太长的标题、名字和正文是这样，很窄的设置窗口（small）也允许；别的图里都要放得下。
LONG='[a-z]*-long|menu-red|menu-faint|library-2|tasks|popup|settings-small'
for lang in en zh; do
  mkdir -p "/tmp/shots-$lang"
  PSL_SHELL_LANGUAGE=$lang psl-shell --shots "/tmp/shots-$lang" > "$RES/shots-$lang.log" 2>&1
  rc=$?
  cut=$(grep -E ', [1-9][0-9]* texts cut$' "$RES/shots-$lang.log" | grep -vE "/($LONG)[^/]*\.png:" | sed 's/:.*//; s/.*\///' | paste -sd ' ' -)
  [ -z "$cut" ] || { rc=1; echo "有放不下的字：$cut" >> "$RES/shots-$lang.log"; }
  verdict "shots-$lang" $rc "$(find "/tmp/shots-$lang" -name '*.png' | wc -l | tr -d ' ') 张图，$(tail -n1 "$RES/shots-$lang.log")"
done
# lanes <名字…>…：每个参数是一条道，里面的一个接一个跑，几条道同时跑。最多三条：测试按真实时间等，太多一起跑会互相拖慢
lanes() {
  local lane name
  for lane in "$@"; do ( for name in $lane; do part "$name"; done ) & done
  wait
  for lane in "$@"; do
    for name in $lane; do verdict "$name" "$(cat "/tmp/$name.rc")" "$(grep -E '^(Ran|OK|FAILED)' "$RES/$name.log" | paste -sd ' ' -)"; done
  done
}
# 用替身的。三条差不多长（秒，旁边还有别的在跑：apps 359，spaces 272；panels 361，bars 206；keyboard 193，lock 175，setup 255，pinyin 26，session 4）
lanes "apps spaces" "panels bars" "keyboard lock setup pinyin session"
# 每个都开一整个桌面的
lanes view "prefs programs" "modes locked"
lanes keyboard_view
lanes around
echo "RESULT container-parts $([ "$FAILED" = 0 ] && echo PASS || echo FAIL) pass=$PASSED fail=$FAILED"
[ "$FAILED" = 0 ]
