#!/bin/bash
# psl-tool veritymap 的设备级测试：需要内核有 dm-verity（DM_VERITY）和 loop。
# 两个地方用同一份：容器里的 psl-tool-test.sh（Docker 的内核没有 DM_VERITY 时跳过），和 QEMU 场景 T27
# （测试内核有 DM_VERITY；mkassets.sh 把本脚本、psl-tool 和测试镜像放进测试 rootfs 的 /usr/lib/psl/test）。
# 用法: verity-dev-tests.sh <psl-tool> <目录>      目录里要有 v.erofs（mkverity 生成的槽镜像）和 v.env：
#   VROOT=root hash   D=erofs 数据区字节数   HELLO=文件 /hello 的内容   BLOB_SHA=/usr/lib/blob 的 sha256
# 每项输出一行 "PASS: …" 或 "FAIL: …"，最后一行 "== veritymap 设备测试: PASS=n FAIL=m"；有失败时返回 1
set -uo pipefail
PT=$1; SRC=$2
. "$SRC/v.env"
T=$(mktemp -d /tmp/vdt.XXXXXX); cd "$T" || exit 2
pass=0; fail=0
ok()  { echo "PASS: $*"; pass=$((pass+1)); }
bad() { echo "FAIL: $*"; fail=$((fail+1)); }
flip() { printf '\377' | dd of="$1" bs=1 seek="$2" conv=notrunc status=none; }
vstat() { dmsetup status "$1" 2>/dev/null | cut -d' ' -f4; }
export DM_DISABLE_UDEV=1
cleanup() { umount "$T/m" 2>/dev/null; "$PT" dmremove pt-verity >/dev/null 2>&1; veritysetup close vs-verity >/dev/null 2>&1
  for l in ${LOOPS:-}; do losetup -d "$l" 2>/dev/null; done; cd /; rm -rf "$T"; }
trap cleanup EXIT
LOOPS=; lo() { local l; l=$(losetup -f --show "$1") || return 1; LOOPS="$LOOPS $l"; echo "$l"; }
cp "$SRC/v.erofs" v.erofs; mkdir -p m

# 1. 建表：只读的 dm-verity 设备
L=$(lo v.erofs) || { echo "FAIL: losetup"; echo "== veritymap 设备测试: PASS=0 FAIL=1"; exit 1; }
if "$PT" veritymap "$L" pt-verity > out 2> err && [ -b /dev/mapper/pt-verity ] && [ "$(blockdev --getro /dev/mapper/pt-verity)" = 1 ]; then
  ok "veritymap：建出只读的 dm-verity 设备"
else bad "veritymap"; cat out err; fi
# 2. 和 veritysetup 自己建的表逐字段比较（除了设备号写法，应该完全一样）。两个映射不能同时存在
#    （dm 独占打开底下的设备），所以先记下 psl-tool 的表、拆掉，再让 veritysetup 建，比完拆掉，最后把 psl-tool 的建回来
t1=$(dmsetup table pt-verity | cut -d' ' -f1-3,6-); "$PT" dmremove pt-verity >/dev/null 2>&1
veritysetup open "$L" vs-verity "$L" "$VROOT" --hash-offset=$((D + 4096)) > err 2>&1
t2=$(dmsetup table vs-verity | cut -d' ' -f1-3,6-)
[ -n "$t1" ] && [ "$t1" = "$t2" ] && ok "dm 表与 veritysetup open 建的一致（$(echo "$t1" | cut -d' ' -f1-8) …）" || { bad "dm 表与 veritysetup 不一致"; echo "psl-tool:    $t1"; echo "veritysetup: $t2"; cat err; }
veritysetup close vs-verity >/dev/null 2>&1
"$PT" veritymap "$L" pt-verity > out 2> err || bad "veritymap 第二次建表"
# 3. 挂载、通读，状态 V
mount -t erofs -o ro /dev/mapper/pt-verity m 2>/dev/null && [ "$(cat m/hello)" = "$HELLO" ] && [ "$(sha256sum < m/usr/lib/blob | cut -d' ' -f1)" = "$BLOB_SHA" ] \
  && dd if=/dev/mapper/pt-verity of=/dev/null bs=1M status=none && [ "$(vstat pt-verity)" = V ] \
  && ok "经 dm-verity 挂载 erofs，通读全部数据块，状态 V（没有损坏）" || bad "verity 挂载/通读：$(dmsetup status pt-verity 2>&1)"
umount m 2>/dev/null; "$PT" dmremove pt-verity >/dev/null 2>&1
# 4. 数据块被改（第 300 块里的一个字节）：读到那一块返回 I/O 错误，状态变成 C
cp v.erofs c.erofs; flip c.erofs $((300 * 4096 + 77)); L=$(lo c.erofs)
"$PT" veritymap "$L" pt-verity > out 2> err
dd if=/dev/mapper/pt-verity of=/dev/null bs=4096 count=200 status=none 2>/dev/null; r1=$?
dd if=/dev/mapper/pt-verity of=/dev/null bs=4096 skip=300 count=1 iflag=direct status=none 2>/dev/null; r2=$?
[ $r1 = 0 ] && [ $r2 != 0 ] && [ "$(vstat pt-verity)" = C ] && ok "数据块被改：没坏的块照常读，坏块返回 I/O 错误，状态 C" || bad "损坏检测：r1=$r1 r2=$r2 $(dmsetup status pt-verity 2>&1)"
"$PT" dmremove pt-verity >/dev/null 2>&1
# 5. 头里的 root hash 被换成别的值：表能建，但第一次读就失败（挂不上）
cp v.erofs r.erofs; dd if=r.erofs bs=4096 skip=$((D / 4096)) count=1 status=none | tr -d '\0' | sed "s/^root_hash=..../root_hash=0000/" | dd of=r.erofs bs=4096 seek=$((D / 4096)) count=1 iflag=fullblock conv=notrunc,sync status=none
L=$(lo r.erofs); "$PT" veritymap "$L" pt-verity > out 2> err
if ! mount -t erofs -o ro /dev/mapper/pt-verity m 2>/dev/null; then ok "root hash 不对：dm-verity 设备上什么都读不出来，挂载失败"; else bad "错误的 root hash 竟然能挂载"; umount m; fi
"$PT" dmremove pt-verity >/dev/null 2>&1
# 6. 普通文件不是块设备
! "$PT" veritymap v.erofs pt-verity > out 2>&1 && ok "veritymap 拒绝普通文件（需要块设备）" || bad "veritymap 普通文件"
echo "== veritymap 设备测试: PASS=$pass FAIL=$fail"
[ $fail = 0 ]
