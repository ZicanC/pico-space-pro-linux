#!/bin/bash
# psl-copro-vivian-load 的测试：假的 modprobe、假的 sysfs 和 /dev（不需要 root，不碰真的模块）。
# 用法：loader-test.sh <psl-copro-vivian-load 的路径>
set -u
L=$1
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
fails=0
ok() { echo "PASS: $*"; }
ko() { echo "FAIL: $*"; fails=$((fails + 1)); }
mkdir -p "$T/bin" "$T/sys/class/c/nodea" "$T/dev"
cat > "$T/bin/modprobe" <<'S'
#!/bin/bash
[ "$1" = bad_mod ] && exit 1
echo "$1" >> "$MODLOG"
S
printf '#!/bin/bash\nexit 0\n' > "$T/bin/dmesg"
chmod 755 "$T/bin/modprobe" "$T/bin/dmesg"
export MODLOG=$T/modlog PATH=$T/bin:$PATH PSL_VIVIAN_SYSFS=$T/sys PSL_VIVIAN_DEV=$T/dev
run() { PSL_VIVIAN_LIST=$T/list PSL_VIVIAN_NODES=$T/nodes PSL_VIVIAN_TIMEOUT=${TO:-1} bash "$L" > "$T/out" 2> "$T/err"; }

# 1 顺序：照清单，跳过注释和空行
printf '# c\nmod_b\n\nmod_a\nmod-c\n' > "$T/list"; : > "$T/nodes"; : > "$MODLOG"
if run && [ "$(tr '\n' ' ' < "$MODLOG")" = "mod_b mod_a mod-c " ] && grep -q 'modules loaded（3 个）' "$T/out"; then
  ok "按清单顺序加载，打印 modules loaded"; else ko "顺序或输出不对：$(cat "$T/out" "$T/err")"; fi
# 2 modprobe 失败：退出码 1，后面的不再加载
printf 'mod_a\nbad_mod\nmod_z\n' > "$T/list"; : > "$MODLOG"
if ! run && ! grep -q mod_z "$MODLOG" && grep -q 'modprobe bad_mod' "$T/err"; then ok "modprobe 失败即停"; else ko "modprobe 失败没有停"; fi
# 3 清单缺失、为空、名字不合法
rm "$T/list"; if ! run; then ok "没有清单：失败"; else ko "没有清单却成功"; fi
printf '# only\n' > "$T/list"; if ! run; then ok "空清单：失败"; else ko "空清单却成功"; fi
printf 'a;b\n' > "$T/list"; : > "$MODLOG"
if ! run && [ ! -s "$MODLOG" ]; then ok "不合法的模块名：失败，没有调用 modprobe"; else ko "不合法的名字被接受"; fi
# 4 等节点：sysfs 里有、/dev 里没有 → 超时失败
printf 'mod_a\n' > "$T/list"; printf 'nodea\n' > "$T/nodes"
nulldev=$(stat -c '%t:%T' /dev/null); want="$((16#${nulldev%%:*})):$((16#${nulldev##*:}))"
echo "$want" > "$T/sys/class/c/nodea/dev"
if ! run && grep -q 'nodea 还不可用' "$T/err"; then ok "sysfs 有而节点没有：超时失败"; else ko "没有等节点"; fi
# 5 节点是普通文件 → 仍然失败
: > "$T/dev/nodea"
if ! run; then ok "节点不是字符设备：失败"; else ko "普通文件被当成节点"; fi
rm "$T/dev/nodea"
# 6 节点是字符设备且设备号相符 → 成功（符号链接指向 /dev/null，借它的设备号）
ln -s /dev/null "$T/dev/nodea"
if TO=2 run; then ok "字符设备且设备号与 sysfs 相符：成功"; else ko "相符的节点没有通过：$(cat "$T/err")"; fi
# 7 设备号不符 → 失败
echo "250:99" > "$T/sys/class/c/nodea/dev"
if ! run; then ok "设备号与 sysfs 不符：失败"; else ko "设备号不符却成功"; fi
echo "RESULT: $([ $fails = 0 ] && echo PASS || echo FAIL)"
[ $fails = 0 ]
