#!/bin/sh
# busybox ash 下的单元测试：从 init_functions / hooks 里抽出纯函数直接测。构建时由 build.sh 用 busybox sh 运行。
# 用法：ash-unit.sh <initramfs/src 目录>
set -u
S=$1; T=$(mktemp -d); cd "$T" || exit 1
pass=0; fail=0
ok()  { echo "PASS: $*"; pass=$((pass + 1)); }
bad() { echo "FAIL: $*"; fail=$((fail + 1)); }
# 抽出一个函数（多行，或 "name() { …; }" 一行）
fn() { awk -v f="$1" 'index($0, f "()") == 1 { p = 1 } p { print; if ($0 ~ /^}/ || (index($0, f "()") == 1 && $0 ~ /}[ \t]*$/)) exit }' "$2"; }
for f in num_or cmdline_words console_name console_usable; do fn $f "$S/init_functions"; done > lib.sh
fn part_allowed "$S/hooks/blockdev_ro" >> lib.sh
fn meta_set "$S/hooks/psl_bootstate" >> lib.sh
sed -i -e "s#/proc/cmdline#$T/cmdline#g" -e "s#/proc/consoles#$T/consoles#g" lib.sh
[ "$(grep -c '()' lib.sh)" -ge 6 ] && ok "抽出 6 个函数" || { bad "抽函数"; cat lib.sh; }
. ./lib.sh

# 语法：所有 shell 文件都能被 busybox sh 解析
for f in "$S/init" "$S/init_functions" "$S"/hooks/* "$S/psl-telnet-login" "$S/psl-android"; do
	busybox sh -n "$f" 2>/dev/null || bad "语法：$f"
done; ok "busybox sh -n：init、init_functions、hooks、telnet/android 脚本"

# num_or：只有非负整数（最多 9 位）原样通过
r=""; for v in 15 0 007 "" 1.5 2s -1 1234567890 "1 2"; do r="$r[$(num_or "$v" D)]"; done
[ "$r" = "[15][0][007][D][D][D][D][D][D]" ] && ok "num_or：$r" || bad "num_or：$r"

# cmdline_words：双引号里的空格不切，引号去掉
printf '%s\n' 'console=ttyAMA0 psl.root="label:pslroot"  psl.modules_defer="copro_reset copro_boot msm_drm" quiet "a b"' > cmdline
cmdline_words > words
[ "$(sed -n 3p words)" = "psl.modules_defer=copro_reset copro_boot msm_drm" ] && [ "$(sed -n 2p words)" = "psl.root=label:pslroot" ] \
	&& [ "$(wc -l < words)" -eq 5 ] && [ "$(sed -n 5p words)" = "a b" ] && ok "cmdline_words：带引号的值" || { bad "cmdline_words"; cat words; }

# console_name / console_usable：/proc/consoles 的名字带序号（ttynull0），以 C 标志为准
printf 'ttyAMA0              -W- (E  p a)    204:64\nttynull0             -W- (EC   a)\n' > consoles
[ "$(console_name)" = ttynull0 ] && ! console_usable && ok "console：ttynull0 是 /dev/console → 不可交互" || bad "console ttynull"
printf 'ttyAMA0              -W- (EC p a)    204:64\nttynull0             -W- (E    a)\n' > consoles
[ "$(console_name)" = ttyAMA0 ] && console_usable && ok "console：ttyAMA0 是 /dev/console → 可交互" || bad "console ttyAMA0"
: > consoles; ! console_usable && ok "console：没有控制台 → 不可交互" || bad "console 空"

# part_allowed：通配符给 case 用，不能先按当前目录展开（这里有 sbin、sys）；之后文件名展开要恢复
mkdir -p sbin sys
PSL_RW_PARTS='s*'; part_allowed super && ! part_allowed modem_a && ok "part_allowed：s* 匹配 super（不被展开成 sbin sys）" || bad "part_allowed s*"
PSL_RW_PARTS='modem_? persist'; part_allowed modem_a && part_allowed persist && ! part_allowed misc && ok "part_allowed：多个模式" || bad "part_allowed 多模式"
set -- s*; [ "$1" = sbin ] && ok "part_allowed 之后文件名展开已恢复（set +f）" || bad "set +f 没恢复：$1"

# meta_set：正常改写；文件不存在（等同写不进去）时返回 1，不留下半成品
R=$T; mkdir -p meta; printf 'A=1\nB=2\n' > meta/bootstate
meta_set A 5 && meta_set B "" && [ "$(cat meta/bootstate)" = "A=5" ] && ok "meta_set：改值、删键" || { bad "meta_set"; cat meta/bootstate; }
rm -f meta/bootstate; ! meta_set A 1 && [ ! -e meta/bootstate ] && [ ! -e meta/bootstate.new ] && ok "meta_set：写失败返回 1，不留半成品" || bad "meta_set 失败路径"

# 日志按修改时间只留 5 份（与 persist_log 同一条管道）
mkdir -p logs; i=1; while [ $i -le 8 ]; do touch -d "2026-01-01 00:0$i:00" logs/boot-$((10 - i)).log; i=$((i + 1)); done
ls -t logs/boot-*.log 2>/dev/null | tail -n +6 | while read -r old; do rm -f "$old"; done
[ "$(ls logs | tr '\n' ' ')" = "boot-2.log boot-3.log boot-4.log boot-5.log boot-6.log " ] && ok "日志轮换：按时间留最新 5 份" || bad "日志轮换：$(ls logs | tr '\n' ' ')"

# psl-telnet-login：横幅里有原因和日志尾；会话正常结束、或者先收到 SIGHUP（断线）再结束，都要写 telnet-done
mkdir -p run; echo "psl.boot=shell" > run/shell-reason; printf 'line1\nline-last\n' > run/initramfs.log
out=$(PSL_RUN=$T/run busybox sh "$S/psl-telnet-login" < /dev/null 2>&1)
echo "$out" | grep -q "原因：psl.boot=shell" && echo "$out" | grep -q "line-last" && [ -e run/telnet-done ] && [ -e run/stay ] \
	&& ok "psl-telnet-login：横幅（原因、日志尾）+ 正常结束写 telnet-done" || { bad "psl-telnet-login 横幅/结束"; echo "$out"; }
rm -f run/telnet-done; mkfifo run/in
( PSL_RUN=$T/run busybox sh "$S/psl-telnet-login" < run/in > /dev/null 2>&1 ) & lp=$!
exec 7> run/in; sleep 1
kill -HUP "$(cat run/telnet-pid)" 2>/dev/null; exec 7>&-; wait $lp 2>/dev/null
[ -e run/telnet-done ] && ok "psl-telnet-login：断线（SIGHUP）后也写 telnet-done" || bad "psl-telnet-login：SIGHUP 后没有 telnet-done"

echo "== ash 单元测试: PASS=$pass FAIL=$fail"
[ $fail = 0 ]
