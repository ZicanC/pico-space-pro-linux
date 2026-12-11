#!/bin/bash
# 在工具链容器里构建一个内核变体。由 build-kernel.sh 调用。
#   /k   : work/kernel（只读）   /kb : docker 卷（源码 /kb/src、构建目录 /kb/out）   /out : work/kernel/out/<变体>
#   /abi : Stage B 从原厂二进制恢复的 ABI（只读；Module.symvers = 原厂符号 CRC）
# 用法: build.sh <变体> [片段...]     变体名只决定输出目录；片段在 config/ 下，按顺序叠加在原厂 IKCONFIG 上
set -euo pipefail
VARIANT=$1; shift; FRAGS=("$@")
source /k/kernel.conf
SRC=/kb/src; O=/kb/out; COMPAT=/kb/compat
log() { printf '[build %s %s] %s\n' "$VARIANT" "$(date -u +%H:%M:%S)" "$*" >&2; }

# 源码：没有或 tree id 不对就重新解包（校验内容的 git tree id，gitiles 的 tarball 不是逐字节可复现的）
if [ "$(cat $SRC/.psl-tree 2>/dev/null)" != "$ACK_TREE" ]; then
  log "校验并解包 $ACK_TAG"
  got=$(python3 -I /k/tools/git_tree_hash.py /k/cache/$ACK_TAG.tar.gz | sed -n 's/.*tree=\([0-9a-f]*\).*/\1/p')
  [ "$got" = "$ACK_TREE" ] || { echo "源码 tree id 不符：$got（应为 $ACK_TREE）"; exit 1; }
  rm -rf $SRC; mkdir -p $SRC; tar -xzf /k/cache/$ACK_TAG.tar.gz -C $SRC
  # 省空间：arm64 构建用不到的文档和其它架构的源文件（它们的 Kconfig 和 syscall 表要留着）
  find $SRC/Documentation -mindepth 1 -maxdepth 1 ! -name Kconfig -exec rm -rf {} +
  # arch/um 也留着：fs/hostfs/Makefile 无条件 include arch/um/scripts/Makefile.rules
  for d in $SRC/arch/*/; do case "$(basename $d)" in arm|arm64|um) ;; *) find "$d" -type f ! -name 'Kconfig*' ! -name '*.tbl' -delete;; esac; done
  echo "$ACK_TREE" > $SRC/.psl-tree
fi
# 补丁：按顺序；能干净地反向应用的说明已经打过
for p in /k/patches/*.patch; do
  if patch -d $SRC -p1 -R --dry-run -s -f < "$p" >/dev/null 2>&1; then :
  else log "打补丁 $(basename $p)"; patch -d $SRC -p1 -s -f --no-backup-if-mismatch < "$p"; fi
done
mkdir -p $COMPAT; cp /k/config/Kconfig.ext $COMPAT/Kconfig.ext

export KBUILD_BUILD_TIMESTAMP KBUILD_BUILD_USER KBUILD_BUILD_HOST
export PSL_STOCK_SYMVERS=/abi/Module.symvers PSL_NATURAL_CRC_LOG=/kb/natural-crcs.raw
MK=(make -C $SRC O=$O ARCH=arm64 LLVM=-19 KCONFIG_EXT_PREFIX=$COMPAT/ KBUILD_SYMTYPES=1)

log "配置：原厂 IKCONFIG + ${FRAGS[*]}"
rm -rf $O /kb/natural-crcs.raw; mkdir -p $O /out
cp /k/config/stock-ikconfig.config $O/.config
echo "$LOCALVERSION_FILE" > $O/localversion
F=(); for f in "${FRAGS[@]}"; do F+=(/k/config/$f.fragment); done
(cd $SRC && ARCH=arm64 LLVM=-19 KCONFIG_EXT_PREFIX=$COMPAT/ scripts/kconfig/merge_config.sh -m -O $O $O/.config "${F[@]}" > $O/merge.log 2>&1) || { cat $O/merge.log; exit 1; }
"${MK[@]}" -s olddefconfig
# 片段里的每一行都必须真的生效（被依赖关系悄悄改掉的要报出来）
bad=0
for f in "${F[@]}"; do
  while IFS= read -r l; do
    case "$l" in
    CONFIG_*=*) grep -qxF "$l" $O/.config || { echo "没有生效：$l（$(basename $f)）→ $(grep -E "^(# )?${l%%=*}[= ]" $O/.config || echo 不存在)"; bad=1; };;
    "# CONFIG_"*" is not set") s=${l#\# }; s=${s% is not set}; grep -qE "^$s=" $O/.config && { echo "没有关掉：$s（$(basename $f)）"; bad=1; };;
    esac
  done < "$f"
done
[ $bad = 0 ] || exit 1
python3 -I /k/tools/config_diff.py /k/config/stock-ikconfig.config $O/.config > /out/config-diff.txt || true
[ "${CONFIG_ONLY:-0}" = 1 ] && { cat /out/config-diff.txt; exit 0; }

J=${JOBS:-3}; [ "$J" -le 3 ] || J=3
log "编译 Image 和模块（-j$J）"
"${MK[@]}" -s -j"$J" Image modules 2>&1 | tee $O/build.log | grep -vE "^\s*$" | tail -30 || true
[ -f $O/arch/arm64/boot/Image ] || { echo "构建失败，见 build.log"; tail -40 $O/build.log; exit 1; }

log "收集产物"
rel=$(cat $O/include/config/kernel.release)
[ "$rel" = "$STOCK_RELEASE" ] || { echo "kernelrelease 是 $rel，应为 $STOCK_RELEASE"; exit 1; }
rm -rf /out/modules; "${MK[@]}" -s INSTALL_MOD_PATH=/out/modules INSTALL_MOD_STRIP=1 DEPMOD=true modules_install
cp $O/arch/arm64/boot/Image /out/Image; cp $O/.config /out/config; cp $O/System.map /out/System.map
cp $O/Module.symvers /out/Module.symvers; cp $O/vmlinux.symvers /out/vmlinux.symvers 2>/dev/null || true
echo "$rel" > /out/kernelrelease
LC_ALL=C sort -u -k2 /kb/natural-crcs.raw > /out/natural-crcs.tsv
# 全部导出符号涉及的类型定义（genksyms -T 的输出，去重）：两个变体之间哪个结构体变了，看它的 diff
find $O -name '*.symtypes' -print0 | xargs -0 cat | LC_ALL=C sort -u | xz -T0 -6 > /out/symtypes.txt.xz
# struct module 的布局：自己编出来的模块的 .gnu.linkonce.this_module 必须和原厂模块一样（0x640、init 在 0x188、exit 在 0x5f8）
ko=$(find /out/modules -name zram.ko | head -1)
llvm-readelf-19 -S -r "$ko" > $O/zram.readelf
{ echo "kernelrelease=$rel"
  echo "vermagic=$(strings "$ko" | sed -n 's/^vermagic=//p')"
  echo "this_module_size=$(awk '$2 == ".gnu.linkonce.this_module" || $3 == ".gnu.linkonce.this_module" {for (i = 1; i <= NF; i++) if ($i == "NOBITS" || $i == "PROGBITS") {print "0x" $(i+3); exit}}' $O/zram.readelf)"
  echo "this_module_relocs=$(awk '/\.rela\.gnu\.linkonce\.this_module/ {f = 1; next} f && /^Relocation section/ {f = 0} f && /init_module|cleanup_module/ {printf "%s@0x%s ", $NF == "0" ? $(NF-2) : $(NF-2), substr($1, length($1) - 2)}' $O/zram.readelf)"
  echo "image_bytes=$(stat -c %s /out/Image)"
  echo "modules=$(find /out/modules -name '*.ko' | wc -l)"
  echo "exports_vmlinux=$(grep -c 'vmlinux' /out/Module.symvers) exports_total=$(wc -l < /out/Module.symvers)"
  echo "clang=$(clang-19 --version | head -1)"; echo "lld=$(ld.lld-19 --version | head -1)"
  echo "fragments=${FRAGS[*]}"; echo "ack_tag=$ACK_TAG ack_tree=$ACK_TREE"
  echo "patches=$(cd /k/patches && sha256sum *.patch | sha256sum | cut -c1-16)"
} > /out/build-info.txt
# 布局探针：95 个内核结构体在这次配置下的大小，与原厂内核 BTF 里记录的逐个比较。
# baseline 和 psl 必须全部相同（--strict）；full 只记录哪些变了
rm -rf /kb/probe; cp -r /k/tools/layout-probe /kb/probe
"${MK[@]}" -s M=/kb/probe probe.o > /kb/probe/build.log 2>&1 || { tail -20 /kb/probe/build.log; echo "布局探针编译失败"; exit 1; }
llvm-nm-19 -S /kb/probe/probe.o > /kb/probe/nm.txt; pahole -s /abi/stock-vmlinux.btf > /kb/probe/stock-sizes.txt
STRICT=--strict; [ "$VARIANT" = full ] && STRICT=
python3 -I /k/tools/layout-check.py /kb/probe/nm.txt /kb/probe/stock-sizes.txt $STRICT > /out/layout.txt || { grep -v SAME /out/layout.txt; echo "结构体布局与原厂不同"; exit 1; }
tail -1 /out/layout.txt
rm -rf /kb/probe
(cd /out && { sha256sum Image config System.map Module.symvers; find modules -name '*.ko' | LC_ALL=C sort | xargs sha256sum; } > SHA256SUMS)
cp $O/build.log /out/build.log
cat /out/build-info.txt
du -sh $O | sed 's/^/构建目录 /'
rm -rf $O /kb/natural-crcs.raw            # 中间产物不留（磁盘紧张）
log "完成"
