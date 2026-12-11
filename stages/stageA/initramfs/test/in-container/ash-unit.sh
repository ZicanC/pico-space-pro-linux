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
for f in meta_ok meta_get meta_set meta_setm slot_spec slot_state slot_pick slot_fail; do fn $f "$S/init_functions"; done >> lib.sh
fn is_erofs "$S/hooks/psl_root" >> lib.sh
sed -i -e "s#/proc/cmdline#$T/cmdline#g" -e "s#/proc/consoles#$T/consoles#g" lib.sh
[ "$(grep -c '^[a-z_]*()' lib.sh)" -eq 14 ] && ok "抽出 14 个函数" || { bad "抽函数"; cat lib.sh; }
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

# meta_setm：一次改多个键（值为空 = 删除），其它键保留；文件不存在时返回 1
printf 'A=1\nB=2\nC=3\n' > meta/bootstate
meta_setm A=9 B= D=4 && [ "$(sort meta/bootstate | tr '\n' ' ')" = "A=9 C=3 D=4 " ] && ok "meta_setm：改、删、加，一次完成" || { bad "meta_setm"; cat meta/bootstate; }
rm -f meta/bootstate; ! meta_setm A=1 && [ ! -e meta/bootstate.new ] && ok "meta_setm：没有 bootstate 时返回 1，不留半成品" || bad "meta_setm 失败路径"

# A/B 选槽（slot_pick / slot_fail）。meta_ok 在这里恒真；日志函数换成记录到文件
meta_ok() { return 0; }
log() { echo "L:$*" >> slotlog; }; warn() { echo "W:$*" >> slotlog; }
bs() { printf '%s\n' "$@" > meta/bootstate; SLOT=0; SLOT_TRIED=" "; SLOT_EXHAUSTED=; ACTIVE=$(meta_get ACTIVE); ACTIVE=${ACTIVE:-0}; : > slotlog; }
PSL_MAX_ATTEMPTS=3; SLOTTED=1
bs; slot_pick && [ "$SLOT" = 0 ] && [ "$(meta_get SLOT0_ATTEMPTS)" = 1 ] && [ "$(slot_state 0)$(slot_state 1)" = goodempty ] \
	&& ok "选槽：空的 bootstate → 槽 0（缺省 good），计数 1；槽 1 缺省 empty" || bad "选槽：空 bootstate"
bs ACTIVE=1 SLOT1_STATE=new SLOT1_ATTEMPTS=1 SLOT0_STATE=good
slot_pick && [ "$SLOT" = 1 ] && [ "$(meta_get SLOT1_ATTEMPTS)" = 2 ] && ok "选槽：默认槽是新装的槽 1，第 2 次尝试" || bad "选槽：new 槽"
bs ACTIVE=1 SLOT1_STATE=new SLOT1_ATTEMPTS=3 SLOT0_STATE=good SLOT0_ATTEMPTS=0
slot_pick && [ "$SLOT" = 0 ] && [ "$(meta_get SLOT1_STATE)" = bad ] && [ "$(meta_get SLOT1_REASON)" = attempts ] && grep -q "W:回退：默认槽 1 不可启动（bad），这次用槽 0" slotlog \
	&& ok "回退：新槽试满 3 次 → 标成 bad，改用旧槽 0" || { bad "回退：new 槽试满"; cat meta/bootstate slotlog; }
bs ACTIVE=0 SLOT0_STATE=good SLOT0_ATTEMPTS=3 SLOT1_STATE=good SLOT1_ATTEMPTS=1
slot_pick && [ "$SLOT" = 1 ] && [ "$(meta_get SLOT0_STATE)" = good ] && [ "$SLOT_EXHAUSTED" = 3 ] && ok "好槽试满 → 保留 good、跳过，改用另一个好槽" || bad "好槽试满"
bs ACTIVE=0 SLOT0_STATE=good SLOT0_ATTEMPTS=3 SLOT1_STATE=bad
! slot_pick && [ "$SLOT_EXHAUSTED" = 3 ] && ok "没有可启动的槽（好槽试满 + 另一个 bad）→ 返回 1" || bad "没有可启动的槽"
bs ACTIVE=0 SLOT0_STATE=bad SLOT1_STATE=empty
! slot_pick && [ -z "$SLOT_EXHAUSTED" ] && ok "两个槽都不可用（bad + empty）→ 返回 1" || bad "bad + empty"
bs ACTIVE=0 SLOT0_ATTEMPTS=0 SLOT1_STATE=good
slot_pick && [ "$SLOT" = 0 ]; slot_fail verity-mismatch; slot_pick && [ "$SLOT" = 1 ] && [ "$(meta_get SLOT0_ATTEMPTS)" = 3 ] && [ "$(meta_get SLOT0_REASON)" = verity-mismatch ] \
	&& ok "slot_fail：好槽的根不可用 → 计数置满、记原因，同一次启动里换到槽 1" || { bad "slot_fail 好槽"; cat meta/bootstate; }
! slot_pick && ok "同一次启动里试过的槽不再选" || bad "SLOT_TRIED"
bs ACTIVE=1 SLOT1_STATE=new SLOT0_STATE=good
slot_pick; slot_fail root-unusable; [ "$(meta_get SLOT1_STATE)" = bad ] && slot_pick && [ "$SLOT" = 0 ] && ok "slot_fail：新槽的根不可用 → 当场标 bad，换回槽 0" || bad "slot_fail 新槽"
SLOTTED=0; bs ACTIVE=0 SLOT0_ATTEMPTS=3 SLOT1_STATE=good
! slot_pick && ok "不分槽（psl.root 写死分区）时不会去选另一个槽" || bad "不分槽"
SLOTTED=1; SLOT=1; [ "$(slot_spec 'lpx:psl_root%s,part:linux')" = "lpx:psl_root1,part:linux" ] && ok "slot_spec：%s → 槽号" || bad "slot_spec"
PSL_MAX_ATTEMPTS=x; bs SLOT0_ATTEMPTS=abc; PSL_MAX_ATTEMPTS=3; slot_pick && [ "$(meta_get SLOT0_ATTEMPTS)" = 1 ] && ok "选槽：bootstate 里的坏数字按 0 处理" || bad "坏数字"

# is_erofs：busybox od 读 erofs 超级块魔数（偏移 1024，小端 0xE0F5E1E2）
head -c 4096 /dev/zero > e.img; printf '\342\341\365\340' | dd of=e.img bs=1 seek=1024 conv=notrunc 2>/dev/null
is_erofs e.img && ok "is_erofs：认出 erofs 魔数" || bad "is_erofs 魔数"
head -c 4096 /dev/zero > n.img; ! is_erofs n.img && ! is_erofs /nonexistent && ok "is_erofs：不是 erofs / 读不了 → 否" || bad "is_erofs 反例"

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
