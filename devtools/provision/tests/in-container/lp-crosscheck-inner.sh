#!/bin/bash
# psl/lp.py 与 AOSP lpmake / lpdump / lpunpack、stageA 的 psl-tool 交叉验证。在容器里运行：
#   /devtools  = devtools 检出（只读）    /initramfs = stageA out/initramfs（只读，含静态的 psl-tool；没有就跳过那几项）
# 全部输入都是这里生成的随机数据，不含任何设备内容。
set -uo pipefail
export PYTHONPATH=/devtools PYTHONDONTWRITEBYTECODE=1 LC_ALL=C
PT=/initramfs/psl-tool
T=$(mktemp -d /tmp/lpx.XXXXXX); cd "$T" || exit 2
pass=0; fail=0; skip=0
ok()   { echo "PASS: $*"; pass=$((pass+1)); }
bad()  { echo "FAIL: $*"; fail=$((fail+1)); }
skp()  { echo "SKIP: $*"; skip=$((skip+1)); }
pydump() { python3 -m psl.lp dump "$@"; }
MIB=1048576

echo "== 环境"
uname -m; python3 --version
for t in lpmake lpdump lpunpack; do command -v $t >/dev/null || { echo "缺少 $t"; exit 2; }; done
pacman -Q android-tools 2>/dev/null || true
HAVE_PT=0; [ -x $PT ] && $PT selftest >/dev/null 2>&1 && HAVE_PT=1
echo "psl-tool: $([ $HAVE_PT = 1 ] && echo 可用 || echo 不可用，相关项跳过)"

head -c $((1 * MIB)) /dev/urandom > a.img
head -c $((3 * MIB + 8192)) /dev/urandom > b.img
head -c $((2 * MIB)) /dev/urandom > c.img
# 稀疏内容：中间有 2 MiB 全零
{ head -c $MIB /dev/urandom; head -c $((2 * MIB)) /dev/zero; head -c 4096 /dev/urandom; } > s.img

# 每个槽：lpdump 的文本输出与 python3 -m psl.lp dump 逐行相同
same_dump() {   # $1=镜像 $2=槽数
  local img=$1 n=$2 s rc=0
  for ((s = 0; s < n; s++)); do
    lpdump --slot $s "$img" > ld.$s.txt 2> ld.$s.err || { echo "lpdump 槽 $s 失败:"; cat ld.$s.err; rc=1; continue; }
    pydump --slot $s "$img" > py.$s.txt 2> py.$s.err || { echo "lp.py 槽 $s 失败:"; cat py.$s.err; rc=1; continue; }
    diff -u ld.$s.txt py.$s.txt || rc=1
  done
  return $rc
}
# psl-tool lplist 的每行（去掉 attrs 的文字部分）与 lp.py 的分区表相同
ptlist_same() {   # $1=镜像 $2=槽后缀(_a/_b) $3=槽号
  $PT lplist "$1" "$2" > pt.out 2> pt.err || { cat pt.err; return 1; }
  python3 - "$1" "$3" > py.list <<'PY'
import sys
from psl import lp
md = lp.read_metadata(sys.argv[1], int(sys.argv[2]))
print("# metadata v%d.%d slots=%d max=%d block_devices=%d" % (md.major, md.minor, md.geometry.metadata_slot_count,
                                                             md.geometry.metadata_max_size, len(md.block_devices)))
for p in md.partitions:
    print("%s attrs=0x%x extents=%d size=%d" % (p.name, p.attributes, len(p.extents), p.size))
PY
  sed -E 's/( attrs=0x[0-9a-f]+)[^ ]*/\1/' pt.out > pt.norm
  diff -u pt.norm py.list
}

echo
echo "== 1. lpmake 生成 → lp.py 读取（与 lpdump 逐行对比）"
mk() {   # $1=输出 其余=lpmake 额外参数
  local out=$1; shift
  lpmake --metadata-size 65536 --super-name super --metadata-slots 3 --device-size $((64 * MIB)) \
    --group g_a:$((16 * MIB)) --group g_b:$((16 * MIB)) \
    --partition sys_a:readonly:$((1 * MIB)):g_a --image sys_a=a.img \
    --partition vendor_a:readonly:$((3 * MIB + 8192)):g_a --image vendor_a=b.img \
    --partition psl_root0:none:$((2 * MIB)) --image psl_root0=c.img \
    --partition sys_b:readonly:0:g_b \
    --partition data_x:none:$((3 * MIB + 4096)) --image data_x=s.img "$@" --output "$out" > lpmake.log 2>&1 \
    || { cat lpmake.log; return 1; }
}
mk m10.img && grep -q "^Metadata version: 10.0$" < <(lpdump m10.img) && same_dump m10.img 3 \
  && ok "v10.0（128 字节头）：3 个槽的 lpdump 与 lp.py 输出相同" || bad "v10.0 读取"
mk m12.img --virtual-ab && grep -q "^Metadata version: 10.2$" < <(lpdump m12.img) && same_dump m12.img 3 \
  && ok "v10.2（--virtual-ab，256 字节头，flags=virtual_ab_device）：3 个槽相同" || bad "v10.2 读取"
lpmake --metadata-size 8192 --super-name mysuper --metadata-slots 2 --device-size $((32 * MIB)) --block-size 4096 \
  --alignment 65536 --group grp:$((8 * MIB)) --partition p1:none:12288:grp --partition p2:readonly:$((5 * MIB + 4096)):grp \
  --partition p3:none:4096 --force-full-image --output mo.img > lpmake.log 2>&1 && same_dump mo.img 2 \
  && ok "别的参数（metadata 8192、2 槽、对齐 64 KiB、块设备名 mysuper）相同" || { bad "别的参数读取"; cat lpmake.log; }
lpmake --metadata-size 65536 --super-name super --metadata-slots 3 --device-size $((64 * MIB)) --virtual-ab \
  --group g_a:$((16 * MIB)) --partition sys_a:readonly:0:g_a --output me.img > lpmake.log 2>&1 \
  || { bad "lpmake super_empty"; cat lpmake.log; }

python3 - <<'PY' && ok "lp.py 从 lpmake 的镜像里读出的分区内容与原文件相同（含多 MiB 全零的稀疏内容）" || bad "读分区内容"
import filecmp, os, sys
from psl import lp
for img in ("m10.img", "m12.img"):
    md = lp.read_metadata(img)
    assert md.source == "primary" and not md.warnings
    for name, src in (("sys_a", "a.img"), ("vendor_a", "b.img"), ("psl_root0", "c.img"), ("data_x", "s.img")):
        n = lp.read_partition(img, md, name, "rd.out")
        assert n == md.partition_size(name) == os.path.getsize("rd.out")
        want = open(src, "rb").read()
        got = open("rd.out", "rb").read()
        assert got[:len(want)] == want and not any(got[len(want):]), (img, name)
    assert md.partition_size("sys_b") == 0
PY

echo
echo "== 2. 同样的输入：lp.py 新建的镜像与 lpmake 的逐字节比较"
python3 - <<'PY'
from psl import lp
MIB = 1048576
def build(virtual_ab, suffix=False):
    md = lp.new_metadata(64 * MIB, metadata_max_size=65536, metadata_slots=3, virtual_ab=virtual_ab,
                         groups=[("g_a", 16 * MIB), ("g_b", 16 * MIB)])
    md.add_partition("sys_a", 1 * MIB, "g_a", lp.ATTR_READONLY)
    md.add_partition("vendor_a", 3 * MIB + 8192, "g_a", lp.ATTR_READONLY)
    md.add_partition("psl_root0", 2 * MIB)
    md.add_partition("sys_b", 0, "g_b", lp.ATTR_READONLY)
    md.add_partition("data_x", 3 * MIB + 4096)
    return md
imgs = {"sys_a": "a.img", "vendor_a": "b.img", "psl_root0": "c.img", "data_x": "s.img", "sys_b": None}
lp.write_image("p10.img", build(False), imgs)
lp.write_image("p12.img", build(True), imgs)
md = lp.new_metadata(32 * MIB, metadata_max_size=8192, metadata_slots=2, alignment=65536, virtual_ab=False,
                     groups=[("grp", 8 * MIB)], super_name="mysuper")
md.add_partition("p1", 12288, "grp"); md.add_partition("p2", 5 * MIB + 4096, "grp", lp.ATTR_READONLY)
md.add_partition("p3", 4096)
lp.write_image("po.img", md, {})
md = lp.new_metadata(64 * MIB, virtual_ab=True, groups=[("g_a", 16 * MIB)])
md.add_partition("sys_a", 0, "g_a", lp.ATTR_READONLY)
# super_empty.img 是另一种文件格式（liblp WriteToImageFile：几何区 4096 字节 + 元数据 blob，没有保留区和备份），
# lp.py 不读写这种文件；这里只用它核对两段序列化结果
with open("pe.img", "wb") as f:
    f.write(lp.serialize_geometry(md.geometry) + lp.serialize_metadata(md))
PY
bytecmp() {   # $1=lp.py 的镜像 $2=lpmake 的镜像 $3=说明 [$4=只比较前多少字节]
  local n=${4:-}
  if [ -n "$n" ]; then
    cmp -n "$n" "$1" "$2" && ok "$3：前 $n 字节（整个元数据区）逐字节相同" || { bad "$3：元数据区不同"; cmp -l -n "$n" "$1" "$2" | head -40; }
  else
    cmp "$1" "$2" && ok "$3：整个镜像（$(stat -c %s "$2") 字节，含分区内容）逐字节相同" || { bad "$3：镜像不同"; cmp -l "$1" "$2" | head -40; }
  fi
}
bytecmp p10.img m10.img "v10.0"
bytecmp p12.img m12.img "v10.2"
bytecmp po.img mo.img "对齐 64 KiB / 2 槽 / mysuper"
cmp pe.img me.img && ok "super_empty.img（$(stat -c %s me.img) 字节）= serialize_geometry + serialize_metadata，逐字节相同" \
  || { bad "super_empty 不同"; cmp -l pe.img me.img | head -40; }

echo
echo "== 3. lp.py 写出（增/删/改之后，含不连续的 extent）→ lpdump / lpunpack / psl-tool 读取"
python3 - <<'PY' && ok "lp.py 生成 f10/f11/f12.img（A,B,C → 删 B → 建更大的 D 跨两段 → C 变大 → A 缩小）" || bad "lp.py 生成镜像"
import os
from psl import lp
MIB = 1048576
def rnd(path, n):
    with open(path, "wb") as f:
        f.write(os.urandom(n))
def build(virtual_ab):
    md = lp.new_metadata(64 * MIB, virtual_ab=virtual_ab, groups=[("g_a", 24 * MIB), ("g_b", 8 * MIB)])
    md.add_partition("part_a", 3 * MIB, "g_a", lp.ATTR_READONLY)
    md.add_partition("part_b", 2 * MIB, "g_a")
    md.add_partition("part_c", 4 * MIB + 4096, "g_b")
    md.remove_partition("part_b")
    d = md.add_partition("psl_root0", 5 * MIB)                    # 2 MiB 的洞 + C 后面
    assert len(d.extents) == 2, d.extents
    md.resize_partition("part_c", 6 * MIB)                        # C 后面已被 D 占用 → C 也变成多段
    assert len(md.find("part_c").extents) >= 2
    md.resize_partition("part_a", 1 * MIB + 4096)                 # 缩小，留出不对齐的尾巴
    md.add_partition("psl_var0", 3 * MIB)
    md.add_partition("empty_b", 0, "g_b", lp.ATTR_READONLY)
    return md
for tag, vab in (("f10", False), ("f12", True)):
    md = build(vab)
    for p in md.partitions:
        if p.size:
            rnd("%s.%s.src" % (tag, p.name), p.size if p.name != "psl_var0" else p.size - 8192)
    # 路径一：write_image 一次写完
    lp.write_image(tag + ".img", md, {p.name: "%s.%s.src" % (tag, p.name) for p in md.partitions if p.size})
    # 路径二（模拟 fastbootd）：空表建镜像，再逐步 write_metadata（全部槽）+ write_partition
    md2 = lp.new_metadata(64 * MIB, virtual_ab=vab, groups=[("g_a", 24 * MIB), ("g_b", 8 * MIB)])
    lp.write_image(tag + "s.img", md2, {})
    cur = lp.read_metadata(tag + "s.img")
    steps = [("add", "part_a", 3 * MIB, "g_a", lp.ATTR_READONLY), ("add", "part_b", 2 * MIB, "g_a", 0),
             ("add", "part_c", 4 * MIB + 4096, "g_b", 0), ("rm", "part_b"), ("add", "psl_root0", 5 * MIB, "default", 0),
             ("resize", "part_c", 6 * MIB), ("resize", "part_a", 1 * MIB + 4096), ("add", "psl_var0", 3 * MIB, "default", 0),
             ("add", "empty_b", 0, "g_b", lp.ATTR_READONLY)]
    for st in steps:
        cur = lp.read_metadata(tag + "s.img")
        if st[0] == "add":
            cur.add_partition(st[1], st[2], st[3], st[4])
        elif st[0] == "rm":
            cur.remove_partition(st[1])
        else:
            cur.resize_partition(st[1], st[2])
        lp.write_metadata(tag + "s.img", cur)
    cur = lp.read_metadata(tag + "s.img")
    assert cur.table() == md.table(), "两条路径的分区表应相同"
    for p in cur.partitions:
        if p.size:
            lp.write_partition(tag + "s.img", cur, p.name, "%s.%s.src" % (tag, p.name))
    a, b = open(tag + ".img", "rb").read(), open(tag + "s.img", "rb").read()
    assert a == b, "write_image 与 逐步 write_metadata/write_partition 的结果应逐字节相同"
    assert len(set(lp.metadata_slot_digests(tag + ".img"))) == 1
# slot-suffixed 标志（这个版本的 lpmake 已不支持 --auto-slot-suffixing，所以只验证 lp.py 写、lpdump 读）和 DISABLED
md = lp.new_metadata(64 * MIB, virtual_ab=True, groups=[("grp", 8 * MIB, lp.GROUP_SLOT_SUFFIXED)])
md.block_devices[0].flags |= lp.BLOCK_DEVICE_SLOT_SUFFIXED
md.add_partition("sfx", 2 * MIB, "grp", lp.ATTR_READONLY | lp.ATTR_SLOT_SUFFIXED)
md.add_partition("off", 1 * MIB, attributes=lp.ATTR_DISABLED)
lp.write_image("fx.img", md, {})
# v10.1：用了 UPDATED 属性
md = lp.new_metadata(64 * MIB, virtual_ab=False)
md.add_partition("upd_a", 2 * MIB, attributes=lp.ATTR_READONLY | lp.ATTR_UPDATED)
md.add_partition("plain", 1 * MIB)
rnd("f11.upd_a.src", 2 * MIB); rnd("f11.plain.src", MIB)
lp.write_image("f11.img", md, {"upd_a": "f11.upd_a.src", "plain": "f11.plain.src"})
PY
for f in f10 f12; do
  v=$([ $f = f10 ] && echo 10.0 || echo 10.2)
  same_dump $f.img 3 && grep -q "^Metadata version: $v$" ld.0.txt && ok "${f}：lpdump 接受全部 3 个槽（v${v}），输出与 lp.py 相同" || bad "${f}：lpdump"
  [ "$(grep -A8 "Name: psl_root0" ld.0.txt | grep -c " linear super ")" = 2 ] && ok "${f}：lpdump 看到 psl_root0 的两段 extent" || bad "${f}：extent 数"
  rm -rf un.$f; mkdir un.$f
  if lpunpack $f.img un.$f > lpunpack.log 2>&1; then
    rc=0
    for src in $f.*.src; do
      name=${src#$f.}; name=${name%.src}
      size=$(python3 -c "import sys; from psl import lp; print(lp.read_metadata('$f.img').partition_size('$name'))")
      [ "$(stat -c %s un.$f/$name.img)" = "$size" ] || { echo "$name: 大小不对"; rc=1; }
      cmp -n "$(stat -c %s $src)" $src un.$f/$name.img || rc=1
      # 镜像比分区小的部分应为零
      [ "$(tail -c +$(( $(stat -c %s $src) + 1 )) un.$f/$name.img | tr -d '\0' | wc -c)" = 0 ] || { echo "$name: 尾部非零"; rc=1; }
    done
    [ $rc = 0 ] && ok "${f}：lpunpack 解出的每个分区（$(ls un.$f | tr '\n' ' ')）与写入的内容相同" || bad "${f}：lpunpack 内容"
  else
    bad "${f}：lpunpack 失败"; cat lpunpack.log
  fi
  if [ $HAVE_PT = 1 ]; then
    ptlist_same $f.img _a 0 && ptlist_same $f.img _b 1 && ok "${f}：psl-tool lplist（槽 a、b）与 lp.py 的分区表相同" || bad "${f}：psl-tool lplist"
  else
    skp "${f}：psl-tool lplist"
  fi
done
same_dump f11.img 3 && grep -q "^Metadata version: 10.1$" ld.0.txt && grep -q "Attributes: readonly,updated" ld.0.txt \
  && ok "f11：UPDATED 属性 → v10.1（128 字节头），lpdump 接受且输出相同" || bad "f11：v10.1"
rm -rf un.f11; mkdir un.f11
lpunpack f11.img un.f11 > lpunpack.log 2>&1 && cmp f11.upd_a.src un.f11/upd_a.img && cmp f11.plain.src un.f11/plain.img \
  && ok "f11：lpunpack 内容相同" || { bad "f11：lpunpack"; cat lpunpack.log; }
if [ $HAVE_PT = 1 ]; then
  ptlist_same f11.img _a 0 && ok "f11：psl-tool lplist 相同" || bad "f11：psl-tool lplist"
else
  skp "f11：psl-tool lplist"
fi
same_dump fx.img 3 && [ "$(grep -c "slot-suffixed" ld.0.txt)" = 3 ] && grep -q "Attributes: disabled" ld.0.txt \
  && ok "fx：分区/组/块设备的 slot-suffixed 标志与 DISABLED 属性，lpdump 接受且输出相同" || { bad "fx：标志"; cat ld.0.txt; }

echo
echo "== 3b. 在 lp.py 写出的、有空洞的表上再加分区：liblp（lpadd）与 lp.py 的分配结果逐字节比较"
if command -v lpadd >/dev/null; then
  python3 - <<'PY' && ok "lp.py 生成 la.img（A 缩小留下不对齐的尾巴、B 删除留下空洞）与期望结果 lb.img" || bad "lpadd 用例生成"
import os
from psl import lp
MIB = 1048576
md = lp.new_metadata(64 * MIB, virtual_ab=True, groups=[("g_a", 24 * MIB)])
md.add_partition("part_a", 3 * MIB, "g_a", lp.ATTR_READONLY)
md.add_partition("part_b", 2 * MIB, "g_a")
md.add_partition("part_c", 4 * MIB + 4096)
md.remove_partition("part_b")
md.resize_partition("part_a", 1 * MIB + 4096)
with open("la.c.src", "wb") as f:
    f.write(os.urandom(4 * MIB + 4096))
lp.write_image("la.img", md, {"part_c": "la.c.src"})
with open("la.new.src", "wb") as f:
    f.write(os.urandom(7 * MIB + 100))                 # 不是块的整数倍；要跨空洞和 C 后面两段
# lp.py 这边：和 lpadd 一样只更新槽 0、1（lpadd 固定写两个槽），再写内容
import shutil
shutil.copyfile("la.img", "lb.img")
cur = lp.read_metadata("lb.img")
p = cur.add_partition("newp", 7 * MIB + 100, "g_a", lp.ATTR_READONLY)
assert len(p.extents) == 2
lp.write_metadata("lb.img", cur, slots=[0, 1])
lp.write_partition("lb.img", cur, "newp", "la.new.src")
assert lp.read_metadata("lb.img", 2).find("newp") is None
PY
  if lpadd --readonly la.img newp g_a la.new.src > lpadd.log 2>&1; then
    cmp la.img lb.img && ok "lpadd 的结果与 lp.py（add_partition + write_metadata(slots=[0,1]) + write_partition）整个镜像逐字节相同" \
      || { bad "lpadd 结果不同"; cmp -l la.img lb.img | head -40; lpdump la.img; pydump lb.img; }
  else
    bad "lpadd 失败"; cat lpadd.log
  fi
else
  skp "没有 lpadd"; skp "没有 lpadd"
fi

echo
echo "== 3c. 对齐：4 KiB 对齐、alignment_offset 非零（liblp 分配时不看它）、建表之后 alignment 被改掉（fastbootd 在真机上会这样做）"
lpmake --metadata-size 65536 --super-name super --metadata-slots 3 --device-size $((64 * MIB)) --virtual-ab \
  --alignment 4096 --group g_a:$((24 * MIB)) --partition a1:readonly:$((1 * MIB + 4096)):g_a \
  --partition a2:none:$((3 * MIB + 8192)):g_a --partition a3:none:4096 --force-full-image --output m4k.img > lpmake.log 2>&1 \
  || { bad "lpmake --alignment 4096"; cat lpmake.log; }
lpmake --metadata-size 65536 --super-name super --metadata-slots 3 --device-size $((64 * MIB)) --virtual-ab \
  --alignment $MIB --alignment-offset 4096 --group g_a:$((24 * MIB)) --partition a1:readonly:$((3 * MIB + 4096)):g_a \
  --partition a2:none:$((1 * MIB)):g_a --partition a3:none:4096 --force-full-image --output moff.img > lpmake.log 2>&1 \
  || { bad "lpmake --alignment-offset 4096"; cat lpmake.log; }
python3 - <<'PY' && ok "lp.py 生成 p4k.img / poff.img（同样的参数）与 lq.img / lr.img（先 1 MiB 建表，再把 alignment 改成 4096）" || bad "对齐用例生成"
import os, shutil
from psl import lp
MIB = 1048576
md = lp.new_metadata(64 * MIB, alignment=4096, virtual_ab=True, groups=[("g_a", 24 * MIB)])
md.add_partition("a1", 1 * MIB + 4096, "g_a", lp.ATTR_READONLY)
md.add_partition("a2", 3 * MIB + 8192, "g_a")
md.add_partition("a3", 4096)
assert md.find("a2").extents[0].target_data == md.find("a1").extents[0].end_sector      # 4 KiB 对齐：紧挨着
lp.write_image("p4k.img", md, {})
md = lp.new_metadata(64 * MIB, alignment=MIB, alignment_offset=4096, virtual_ab=True, groups=[("g_a", 24 * MIB)])
md.add_partition("a1", 3 * MIB + 4096, "g_a", lp.ATTR_READONLY)
md.add_partition("a2", 1 * MIB, "g_a")
md.add_partition("a3", 4096)
lp.write_image("poff.img", md, {})
# 真机上的 fastbootd：表是 1 MiB 对齐建的，之后每次改表都把 alignment 换成内核报的 BLKIOMIN（liblp
# UpdateBlockDeviceInfo）。这里造出“改过 alignment 的表”，再让 lpadd（liblp）和 lp.py 各加一个分区。
md = lp.new_metadata(64 * MIB, virtual_ab=True, groups=[("g_a", 24 * MIB)])
md.add_partition("part_a", 3 * MIB, "g_a", lp.ATTR_READONLY)
md.add_partition("part_b", 2 * MIB + 4096, "g_a")
md.add_partition("part_c", 4 * MIB)
md.remove_partition("part_b")
md.block_devices[0].alignment = 4096
lp.write_image("lq.img", md, {})
with open("lq.new.src", "wb") as f:
    f.write(os.urandom(5 * MIB + 4096))
shutil.copyfile("lq.img", "lr.img")
cur = lp.read_metadata("lr.img")
assert cur.block_devices[0].alignment == 4096
p = cur.add_partition("newp", 5 * MIB + 4096, "g_a", lp.ATTR_READONLY)
assert len(p.extents) == 2
lp.write_metadata("lr.img", cur, slots=[0, 1])
lp.write_partition("lr.img", cur, "newp", "lq.new.src")
# 同样的事，表里带着非零的 alignment_offset（真机的 fastbootd 会把 BLKALIGNOFF 记进去）
md.block_devices[0].alignment_offset = 4096
lp.write_image("ls.img", md, {})
shutil.copyfile("ls.img", "lt.img")
cur = lp.read_metadata("lt.img")
cur.add_partition("newp", 5 * MIB + 4096, "g_a", lp.ATTR_READONLY)
lp.write_metadata("lt.img", cur, slots=[0, 1])
lp.write_partition("lt.img", cur, "newp", "lq.new.src")
PY
same_dump m4k.img 3 && cmp p4k.img m4k.img \
  && ok "--alignment 4096：lpdump 与 lp.py 输出相同，lp.py 生成的镜像与 lpmake 逐字节相同" || bad "--alignment 4096"
same_dump moff.img 3 && cmp poff.img moff.img \
  && ok "--alignment-offset 4096：lpdump 与 lp.py 输出相同，镜像与 lpmake 逐字节相同（分配时不看 alignment_offset）" \
  || { bad "--alignment-offset 4096"; lpdump moff.img | head -40; pydump poff.img | head -40; }
if command -v lpadd >/dev/null; then
  lpadd --readonly lq.img newp g_a lq.new.src > lpadd.log 2>&1 && cmp lq.img lr.img \
    && ok "alignment 在建表之后被改成 4096 的表：lpadd 与 lp.py 加分区的结果整个镜像逐字节相同" \
    || { bad "改过 alignment 的表上 lpadd 结果不同"; cat lpadd.log; lpdump lq.img | head -60; pydump lr.img | head -60; }
  lpadd --readonly ls.img newp g_a lq.new.src > lpadd.log 2>&1 && cmp ls.img lt.img \
    && ok "同上，表里带非零的 alignment_offset：lpadd 与 lp.py 的结果逐字节相同" \
    || { bad "带 alignment_offset 的表上 lpadd 结果不同"; cat lpadd.log; lpdump ls.img | head -60; pydump lt.img | head -60; }
else
  skp "没有 lpadd（改过 alignment 的表）"; skp "没有 lpadd（带 alignment_offset 的表）"
fi

echo
echo "== 3d. Virtual A/B OTA 之后的样子：两个元数据槽的表不同，目标槽里 psl_* 带 UPDATED 属性"
python3 - <<'PY' && ok "lp.py 生成 ota.img（槽 0：*_a + psl_*；槽 1：改名成 *_b、全部带 UPDATED，按 liblp UpdateMetadataForInPlaceSnapshot）" || bad "OTA 用例生成"
import os
from psl import lp
MIB = 1048576
md = lp.new_metadata(64 * MIB, virtual_ab=True, groups=[("dyn_a", 24 * MIB), ("dyn_b", 24 * MIB)])
md.add_partition("system_a", 3 * MIB, "dyn_a", lp.ATTR_READONLY)
md.add_partition("system_b", 0, "dyn_b", lp.ATTR_READONLY)
md.add_partition("vendor_a", 2 * MIB, "dyn_a", lp.ATTR_READONLY)
md.add_partition("vendor_b", 0, "dyn_b", lp.ATTR_READONLY)
md.add_partition("psl_meta", 1 * MIB)
md.add_partition("psl_root0", 4 * MIB + 4096)
srcs = {}
for p in md.partitions:
    if p.size:
        srcs[p.name] = "ota.%s.src" % p.name
        with open(srcs[p.name], "wb") as f:
            f.write(os.urandom(p.size))
lp.write_image("ota.img", md, srcs)
new = md.copy()
new.groups = [g for g in new.groups if not g.name.endswith("_b")]
new.partitions = [p for p in new.partitions if not p.name.endswith("_b")]
for g in new.groups:
    if g.name.endswith("_a"):
        g.name = g.name[:-2] + "_b"
for p in new.partitions:
    if p.name.endswith("_a"):
        p.name = p.name[:-2] + "_b"
    if p.group_name.endswith("_a"):
        p.group_name = p.group_name[:-2] + "_b"
    p.attributes |= lp.ATTR_UPDATED
new.validate()
lp.write_metadata("ota.img", new, slots=[1])
a, b = lp.read_metadata("ota.img", 0), lp.read_metadata("ota.img", 1)
assert a.find("psl_root0").extents == b.find("psl_root0").extents == md.find("psl_root0").extents
assert b.find("system_b").extents == a.find("system_a").extents and a.find("system_b").size == 0
assert not a.find("psl_meta").attributes & lp.ATTR_UPDATED and b.find("psl_meta").attributes & lp.ATTR_UPDATED
assert lp.read_metadata("ota.img", 2).table() == a.table()
PY
same_dump ota.img 3 && grep -q "Name: psl_root0" ld.1.txt && [ "$(grep -c "updated" ld.1.txt)" = 4 ] && ! grep -q "updated" ld.0.txt \
  && ok "ota：lpdump 接受三个槽（槽 1 的 4 个分区带 updated，槽 0 没有），输出与 lp.py 相同" || { bad "ota：lpdump"; cat ld.1.txt; }
if [ $HAVE_PT = 1 ]; then
  ptlist_same ota.img _a 0 && ptlist_same ota.img _b 1 && grep -q "^psl_root0 " pt.norm \
    && ok "ota：psl-tool lplist 读槽 a 和槽 b（psl_* 带 UPDATED）都与 lp.py 的分区表相同" || { bad "ota：psl-tool lplist"; cat pt.out pt.err; }
else
  skp "ota：psl-tool lplist"
fi

echo
echo "== 4. 副本损坏时的回退：lp.py 与 psl-tool / lpdump 的行为一致"
flip() { printf '\377' | dd of="$1" bs=1 seek="$2" conv=notrunc status=none; }
P0=12288; B0=$((12288 + 3 * 65536))
cp --sparse=always f12.img h.img; flip h.img $((P0 + 200))
python3 - <<'PY' && ok "主元数据（v10.2 扩展头）损坏：lp.py 改用备份，分区表不变" || bad "lp.py 备份回退"
from psl import lp
a, b = lp.read_metadata("f12.img"), lp.read_metadata("h.img")
assert b.source == "backup" and b.warnings and a.table() == b.table()
assert lp.read_metadata("h.img", 1).source == "primary"
PY
if [ $HAVE_PT = 1 ]; then
  ptlist_same h.img _a 0 && grep -q "改用备份" pt.err && ok "同一个镜像：psl-tool 也改用备份，结果与 lp.py 相同" || { bad "psl-tool 备份回退"; cat pt.err; }
  cp --sparse=always h.img h2.img; flip h2.img $((B0 + 200))
  ! $PT lplist h2.img _a > /dev/null 2>&1 && ! pydump h2.img > /dev/null 2>&1 && pydump --slot 1 h2.img > /dev/null \
    && ok "主备都损坏：psl-tool 与 lp.py 都拒绝槽 0，槽 1 仍可读" || bad "主备都坏"
else
  skp "psl-tool 备份回退"; skp "主备都坏"
fi
cp --sparse=always f12.img g.img; flip g.img $((4096 + 44))
pydump g.img > g.txt 2> g.err && grep -q "主几何区校验失败" g.err && lpdump g.img > g.ld 2>/dev/null; rc=$?
[ $rc = 0 ] && diff -u g.ld g.txt && ok "主几何区损坏：lp.py 与 lpdump 都用备份几何区，输出相同" || bad "几何区回退（lpdump rc=${rc}）"

echo
echo "== 结果: PASS=$pass FAIL=$fail SKIP=$skip"
cd /; rm -rf "$T"
[ $fail = 0 ]
