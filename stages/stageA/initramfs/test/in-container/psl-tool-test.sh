#!/bin/bash
# psl-tool 单元测试：在 PSL rootfs 的 chroot 里运行（lpmake/lpdump 来自锁定的 android-tools），/initramfs = out/initramfs
set -uo pipefail
PT=/initramfs/psl-tool
T=/tmp/pt; rm -rf $T; mkdir -p $T; cd $T
pass=0; fail=0
ok()  { echo "PASS: $*"; pass=$((pass+1)); }
bad() { echo "FAIL: $*"; fail=$((fail+1)); }
same() { [ "$(sha256sum < "$1")" = "$(sha256sum < "$2")" ]; }   # rootfs 里没有 diffutils（cmp）
flip() { printf '\377' | dd of="$1" bs=1 seek="$2" conv=notrunc status=none; }   # $1=文件 $2=偏移：改坏一个字节

$PT selftest >/dev/null 2>&1 && ok "SHA-256 自检（FIPS 180-2 向量 + 百万 a）" || bad "SHA-256 自检"
head -c 1048576 /dev/urandom > a.img; head -c 2097152 /dev/urandom > b.img
mk() {   # $1=输出 其余=lpmake 额外参数
  local out=$1; shift
  lpmake --metadata-size 65536 --super-name super --metadata-slots 3 --device super:$((64 * 1048576)) \
    --group g_a:$((16 * 1048576)) --group g_b:$((16 * 1048576)) \
    --partition sys_a:readonly:1048576:g_a --image sys_a=a.img \
    --partition psl_root0:none:2097152 --image psl_root0=b.img \
    --partition sys_b:readonly:0:g_b "$@" --output "$out" >/dev/null
}
mk v10.img; mk v12.img --virtual-ab
lpdump v10.img | grep -q "Metadata version: 10.0" && lpdump v12.img | grep -q "Metadata version: 10.2" \
  && ok "lpmake 生成 v10.0 与 v10.2（--virtual-ab，256 字节扩展头）" || bad "lpmake 版本"
listok() { grep -q "^psl_root0 attrs=0x0 extents=1 size=2097152$" "$1" && grep -q "^sys_a attrs=0x1,readonly extents=1 size=1048576$" "$1"; }
for f in v10 v12; do
  $PT lplist $f.img _a > out 2> err && listok out && [ ! -s err ] && ok "$f：lplist 槽 a，校验和全部通过" || { bad "$f：lplist 槽 a"; cat out err; }
done
# 偏移：几何区主 4096、备 8192；元数据槽 0 主 12288、备 12288 + 3*65536
P0=12288; B0=$((12288 + 3 * 65536)); P1=$((12288 + 65536))
cp v12.img g.img; flip g.img $((4096 + 44))
$PT lplist g.img _a > out 2> err && listok out && grep -q "主几何区校验失败，改用备份" err && ok "主几何区损坏 → 用备份几何区" || { bad "几何区回退"; cat out err; }
cp v12.img g2.img; flip g2.img $((4096 + 44)); flip g2.img $((8192 + 44))
! $PT lplist g2.img _a > out 2> err && ok "主备几何区都损坏 → 拒绝" || { bad "几何区都坏"; cat out err; }
cp v12.img h.img; flip h.img $((P0 + 200))
$PT lplist h.img _a > out 2> err && listok out && grep -q "槽 0 的主元数据校验失败，改用备份" err && ok "v10.2 扩展头（第 128~255 字节）损坏 → 用备份元数据" || { bad "头部回退"; cat out err; }
cp v12.img t.img; flip t.img $((P0 + 256 + 3))
$PT lplist t.img _a > out 2> err && listok out && grep -q "槽 0 的主元数据校验失败，改用备份" err && ok "分区表损坏（表校验和）→ 用备份元数据" || { bad "表回退"; cat out err; }
cp v12.img t2.img; flip t2.img $((P0 + 256 + 3)); flip t2.img $((B0 + 256 + 3))
! $PT lplist t2.img _a > out 2> err && ok "主备元数据都损坏 → 拒绝（不会按坏表映射）" || { bad "主备都坏"; cat out err; }
$PT lplist t2.img _b > out 2> err && listok out && ok "槽 0 全坏时槽 b 仍按自己的元数据读出（lplist/lpmapx 按当前槽）" || { bad "槽 b"; cat out err; }
cp v10.img h10.img; flip h10.img $((P0 + 100))
$PT lplist h10.img _a > out 2> err && listok out && grep -q "改用备份" err && ok "v10.0 头损坏 → 用备份元数据" || { bad "v10.0 头回退"; cat out err; }

# 构造“元数据校验和都对、但 psl_root0 的 extent 指向 sys_a 的扇区”的镜像（主、备副本都改，重新算 SHA-256）
u32() { od -An -tu4 -j"$2" -N4 "$1" | tr -d ' '; }
u64() { od -An -tu8 -j"$2" -N8 "$1" | tr -d ' '; }
wle() { local v=$3 i s=""; for ((i = 0; i < $4; i++)); do s="$s\\x$(printf %02x $(( (v >> (8 * i)) & 255 )))"; done; printf "$s" | dd of="$1" bs=1 seek="$2" conv=notrunc status=none; }
whex() { printf "$(echo "$3" | sed 's/../\\x&/g')" | dd of="$1" bs=1 seek="$2" conv=notrunc status=none; }
craft_overlap() {
  local img=$1 base hs ts po pn eo T i name first si pi tgt
  for base in $P0 $B0; do
    hs=$(u32 $img $((base + 8))); ts=$(u32 $img $((base + 44))); po=$(u32 $img $((base + 80))); pn=$(u32 $img $((base + 84))); eo=$(u32 $img $((base + 92)))
    T=$((base + hs))
    for ((i = 0; i < pn; i++)); do
      name=$(dd if=$img bs=1 skip=$((T + po + i * 52)) count=36 status=none | tr -d '\0')
      first=$(u32 $img $((T + po + i * 52 + 40)))
      [ "$name" = sys_a ] && si=$first; [ "$name" = psl_root0 ] && pi=$first
    done
    tgt=$(u64 $img $((T + eo + si * 24 + 12)))
    wle $img $((T + eo + pi * 24 + 12)) $tgt 8
    whex $img $((base + 48)) "$(dd if=$img bs=1 skip=$T count=$ts status=none | sha256sum | cut -c1-64)"
    dd if=$img bs=1 skip=$base count=$hs status=none > hdr.bin
    head -c 32 /dev/zero | dd of=hdr.bin bs=1 seek=12 conv=notrunc status=none
    whex $img $((base + 12)) "$(sha256sum < hdr.bin | cut -c1-64)"
  done
}
cp v12.img ov.img; craft_overlap ov.img
$PT lplist ov.img _a > out 2> err && [ ! -s err ] && ok "构造的重叠元数据校验和正确（lplist 照常读出）" || { bad "构造重叠元数据"; cat out err; }

# dm 映射（容器有 device-mapper 时）：成功映射、按槽读取，以及 DM_TABLE_LOAD 失败时回滚（不留空设备）
if [ -e /dev/mapper/control ] && L=$(losetup -f --show v12.img 2>/dev/null); then
  if $PT lpmapx "$L" _a psl_root0 > out 2> err && [ -b /dev/mapper/psl_root0 ] && \
     [ "$(head -c 2097152 /dev/mapper/psl_root0 | sha256sum)" = "$(sha256sum < b.img)" ]; then
    ok "lpmapx 映射 psl_root0，内容与镜像一致"
  else bad "lpmapx 映射"; cat out err; fi
  $PT dmremove psl_root0 >/dev/null 2>&1
  ! $PT lpmapx "$L" _a sys > out 2>&1 && grep -q "找不到逻辑分区 sys" out && ok "lpmapx 只按精确名字找（有 sys_a 也不会当成 sys）" || { bad "lpmapx 精确名字"; cat out; }
  losetup -d "$L"
  L=$(losetup -f --show ov.img)
  if ! $PT lpmapx "$L" _a psl_root0 > out 2> err && grep -q "与 sys_a 的 extent 重叠，拒绝可写映射" err && ! ls /sys/block/dm-*/dm/name 2>/dev/null | xargs -r cat | grep -qx psl_root0; then
    ok "可写映射拒绝与其它分区重叠的 extent（不建 dm 设备）"
  else bad "重叠检查：$(cat out err)"; $PT dmremove psl_root0 >/dev/null 2>&1; fi
  if PSL_LP_FORCE_RO=1 $PT lpmapx "$L" _a psl_root0 > out 2> err; then ok "只读映射不受重叠检查限制（读不会写坏别的分区）"; else bad "只读映射：$(cat err)"; fi
  $PT dmremove psl_root0 >/dev/null 2>&1; losetup -d "$L"
  # 设备在 psl_root0 的 extent 中间就结束了（元数据声明的 super 更大，所以用户态检查放行）：
  # DM_TABLE_LOAD 失败 → 必须删掉刚建的 dm 设备
  start=$(lpdump v12.img | awk '/Name: psl_root0/ {f = 1} f && / linear / {print $NF; exit}')
  L=$(losetup -f --show --sizelimit $(( (start + 1) * 512 )) v12.img)
  if ! $PT lpmapx "$L" _a psl_root0 > out 2> err && ! ls /sys/block/dm-*/dm/name 2>/dev/null | xargs -r cat | grep -qx psl_root0; then
    ok "DM_TABLE_LOAD 失败后回滚，不留空 dm 设备（$(grep -o 'DM_TABLE_LOAD[^,]*' err | head -1)）"
  else bad "回滚：$(cat err)"; $PT dmremove psl_root0 >/dev/null 2>&1; fi
  losetup -d "$L"
else
  echo "SKIP: 容器里没有 device-mapper，dm 映射由 QEMU 测试覆盖"
fi

# ---------- PSL_LP_FORCE_RW（非活动槽：不管 LP 的只读属性，可写映射；FORCE_RO 优先）----------
if [ -e /dev/mapper/control ] && L=$(losetup -f --show v12.img 2>/dev/null); then
  $PT lpmapx "$L" _a sys_a >/dev/null 2>&1; r1=$(blockdev --getro /dev/mapper/sys_a); $PT dmremove sys_a >/dev/null 2>&1
  PSL_LP_FORCE_RW=1 $PT lpmapx "$L" _a sys_a >/dev/null 2>&1; r2=$(blockdev --getro /dev/mapper/sys_a); $PT dmremove sys_a >/dev/null 2>&1
  PSL_LP_FORCE_RW=1 PSL_LP_FORCE_RO=1 $PT lpmapx "$L" _a sys_a >/dev/null 2>&1; r3=$(blockdev --getro /dev/mapper/sys_a); $PT dmremove sys_a >/dev/null 2>&1
  [ "$r1$r2$r3" = 101 ] && ok "LP 只读分区：默认只读映射，PSL_LP_FORCE_RW 可写，FORCE_RO 优先" || bad "FORCE_RW：ro=$r1$r2$r3"
  losetup -d "$L"
fi

# ---------- dm-verity：PSL 槽镜像（erofs + PSL verity 头 + veritysetup 哈希树，/usr/lib/psl/mkverity 生成）----------
mkdir -p vt/usr/lib; head -c 3000000 /dev/urandom > vt/usr/lib/blob; echo hello-verity > vt/hello
mkfs.erofs --quiet -T0 -U 5f3c0b6e-7a1d-4c2e-9b8a-0c51d0a7e3aa plain.erofs vt
cp plain.erofs v.erofs; cp plain.erofs v2.erofs
if /usr/lib/psl/mkverity v.erofs --salt 00112233aabb --uuid 5f3c0b6e-7a1d-4c2e-9b8a-0c51d0a7e3ab > v.info 2> err && \
   /usr/lib/psl/mkverity v2.erofs --salt 00112233aabb --uuid 5f3c0b6e-7a1d-4c2e-9b8a-0c51d0a7e3ab > /dev/null 2>&1 && same v.erofs v2.erofs; then
  ok "mkverity：生成槽镜像，固定盐值和 UUID 时两次结果逐位相同（$(stat -c %s plain.erofs) → $(stat -c %s v.erofs) 字节）"
else bad "mkverity"; cat err; fi
VROOT=$(sed -n 's/^root_hash=//p' v.info); D=$(stat -c %s plain.erofs)
! /usr/lib/psl/mkverity v2.erofs >/dev/null 2>&1 && ok "mkverity：拒绝给已经带 verity 的镜像再追加一次" || bad "mkverity 重复追加"
$PT verityinfo v.erofs > out 2> err && [ "$(sed -n 's/^root_hash=//p' out)" = "$VROOT" ] && [ "$(sed -n 's/^data_blocks=//p' out)" = $((D / 4096)) ] \
  && ok "verityinfo：读出的 root hash、data_blocks 与 mkverity 一致" || { bad "verityinfo"; cat out err; }
! $PT verityinfo plain.erofs > out 2>&1 && ok "verityinfo：纯 erofs（没有 verity 头）→ 返回 1" || bad "verityinfo 纯 erofs"
! $PT verityinfo a.img > out 2>&1 && grep -q "不是 erofs" out && ok "verityinfo：不是 erofs → 返回 1" || bad "verityinfo 非 erofs"
cp v.erofs h1.erofs; printf 'X' | dd of=h1.erofs bs=1 seek=$D conv=notrunc status=none
! $PT verityinfo h1.erofs > out 2>&1 && ok "verity 头的魔数被改 → 拒绝" || bad "verity 头魔数"
cp v.erofs h2.erofs; printf 'PSLVERITY1\ndata_blocks=1\ndata_block_size=4096\nhash_block_size=4096\nhash_start_block=3\nalgorithm=sha256\nsalt=00\nroot_hash=%s\nimage_bytes=%s\n' "$VROOT" "$(stat -c %s v.erofs)" | dd of=h2.erofs bs=4096 seek=$((D / 4096)) count=1 conv=notrunc,sync status=none
! $PT verityinfo h2.erofs > out 2>&1 && grep -q "data_blocks 与 erofs 大小不符" out && ok "verity 头的 data_blocks 与 erofs 大小不符 → 拒绝" || { bad "verity 头 data_blocks"; cat out; }
head -c $((D + 8192)) v.erofs > h3.erofs
! $PT verityinfo h3.erofs > out 2>&1 && ok "镜像被截断（哈希树不全）→ 拒绝" || { bad "截断的镜像"; cat out; }
export DM_DISABLE_UDEV=1
if [ -e /dev/mapper/control ] && dmsetup targets 2>/dev/null | grep -q '^verity' && L=$(losetup -f --show v.erofs 2>/dev/null); then
  if $PT veritymap "$L" pt-verity > out 2> err && [ -b /dev/mapper/pt-verity ] && [ "$(blockdev --getro /dev/mapper/pt-verity)" = 1 ]; then
    ok "veritymap：建出只读的 dm-verity 设备"
  else bad "veritymap"; cat out err; fi
  # 和 veritysetup 自己建的表逐字段比较（除了设备号写法，应该完全一样）
  veritysetup open "$L" vs-verity "$L" "$VROOT" --hash-offset=$((D + 4096)) > err 2>&1
  t1=$(dmsetup table pt-verity | cut -d' ' -f1-3,6-); t2=$(dmsetup table vs-verity | cut -d' ' -f1-3,6-)
  [ -n "$t1" ] && [ "$t1" = "$t2" ] && ok "dm 表与 veritysetup open 建的一致（$(echo "$t1" | cut -d' ' -f1-8) …）" || { bad "dm 表与 veritysetup 不一致"; echo "psl-tool:    $t1"; echo "veritysetup: $t2"; cat err; }
  veritysetup close vs-verity >/dev/null 2>&1
  mkdir -p m; mount -t erofs -o ro /dev/mapper/pt-verity m 2>/dev/null && [ "$(cat m/hello)" = hello-verity ] && same m/usr/lib/blob vt/usr/lib/blob \
    && dd if=/dev/mapper/pt-verity of=/dev/null bs=1M status=none && [ "$(dmsetup status pt-verity | cut -d' ' -f4)" = V ] \
    && ok "经 dm-verity 挂载 erofs，通读全部数据块，状态 V（没有损坏）" || bad "verity 挂载/通读：$(dmsetup status pt-verity)"
  umount m 2>/dev/null; $PT dmremove pt-verity >/dev/null 2>&1; losetup -d "$L"
  # 数据块被改（第 300 块里的一个字节）：读到那一块返回 I/O 错误，状态变成 C
  cp v.erofs c.erofs; flip c.erofs $((300 * 4096 + 77)); L=$(losetup -f --show c.erofs)
  $PT veritymap "$L" pt-verity > out 2> err
  dd if=/dev/mapper/pt-verity of=/dev/null bs=4096 count=200 status=none 2>/dev/null; r1=$?
  dd if=/dev/mapper/pt-verity of=/dev/null bs=4096 skip=300 count=1 iflag=direct status=none 2>/dev/null; r2=$?
  [ $r1 = 0 ] && [ $r2 != 0 ] && [ "$(dmsetup status pt-verity | cut -d' ' -f4)" = C ] && ok "数据块被改：没坏的块照常读，坏块返回 I/O 错误，状态 C" || bad "损坏检测：r1=$r1 r2=$r2 $(dmsetup status pt-verity)"
  $PT dmremove pt-verity >/dev/null 2>&1; losetup -d "$L"
  # 头里的 root hash 被换成别的值：表能建，但第一次读就失败（挂不上）
  cp v.erofs r.erofs; dd if=r.erofs bs=4096 skip=$((D / 4096)) count=1 status=none | tr -d '\0' | sed "s/^root_hash=..../root_hash=0000/" | dd of=r.erofs bs=4096 seek=$((D / 4096)) count=1 conv=notrunc,sync status=none
  L=$(losetup -f --show r.erofs); $PT veritymap "$L" pt-verity > out 2> err
  ! mount -t erofs -o ro /dev/mapper/pt-verity m 2>/dev/null && ok "root hash 不对：dm-verity 设备上什么都读不出来，挂载失败" || { bad "错误的 root hash 竟然能挂载"; umount m; }
  $PT dmremove pt-verity >/dev/null 2>&1; losetup -d "$L"
  ! $PT veritymap v.erofs pt-verity > out 2>&1 && ok "veritymap 拒绝普通文件（需要块设备）" || bad "veritymap 普通文件"
else
  echo "SKIP: 容器内核没有 dm-verity（或没有 device-mapper）：veritymap 由 QEMU 场景覆盖"
fi
echo "== psl-tool 测试: PASS=$pass FAIL=$fail"
[ $fail = 0 ]
