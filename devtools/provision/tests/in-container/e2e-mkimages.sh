#!/bin/bash
# 在带 e2fsprogs 的容器（psl-sdk）里生成 psl_var0 / psl_home / psl_meta 的 4 KiB 块 ext4 镜像。由 ../qemu-e2e.sh 调用。
#   /w : 输出目录（可写）
# 用法: e2e-mkimages.sh <var 字节数> <home 字节数> <meta 字节数>
# var 和 home 里各放一个标记文件（psl-e2e-marker），QEMU 里读出来就能证明挂上的确实是这两个镜像。
# UUID、hash 种子和时间都固定，同样的输入得到同样的镜像。
set -euo pipefail
VAR=$1; HOME_SZ=$2; META=$3
T=$(mktemp -d)
mk() {  # $1=文件名 $2=字节数 $3=卷标 $4=UUID $5=内容目录
  rm -f "/w/$1"; truncate -s "$2" "/w/$1"
  E2FSPROGS_FAKE_TIME=1700000000 mkfs.ext4 -q -F -b 4096 -L "$3" -U "$4" \
    -E "hash_seed=$4,lazy_itable_init=0,lazy_journal_init=0" -d "$5" "/w/$1"
  E2FSPROGS_FAKE_TIME=1700000000 e2fsck -fn "/w/$1" >/dev/null
  echo "$1: $(dumpe2fs -h "/w/$1" 2>/dev/null | sed -n 's/^Block size: *//p') 字节的块，卷标 $3，$2 字节"
}
mkdir -p "$T/var" "$T/home" "$T/meta"
echo "psl-e2e var image" > "$T/var/psl-e2e-marker"
echo "psl-e2e home image" > "$T/home/psl-e2e-marker"
mk var.e2e.img  "$VAR"     pslvar0 70736c2d-6532-4e00-8000-000000000001 "$T/var"
mk home.e2e.img "$HOME_SZ" pslhome 70736c2d-6532-4e00-8000-000000000002 "$T/home"
mk meta.e2e.img "$META"    pslmeta 70736c2d-6532-4e00-8000-000000000003 "$T/meta"
rm -rf "$T"
