# shellcheck shell=bash
# 原子发布构建产物。被 mkrootfs.sh source，verify.sh 里有它的回归测试。
#
# 以前的做法是 cp 到 /out 下的同名文件：那是“原地改写”——文件的 inode 不变、内容先被截断再慢慢写回去。
# 后果：(1) 构建期间读这个文件的人（模拟器、SDK 导出）读到半截内容；(2) 别人对它做的 APFS 克隆 / reflink
# 在每次重建后都要重新占一份空间，即使新旧内容完全一样；(3) 旧文件的硬链接跟着变。
#
# publish SRC DST [MODE]
#   内容相同：DST 完全不动（inode、mtime 都不变），返回 0；
#   内容不同或 DST 不存在：先写到同目录的临时名，再 rename 过去（新 inode；已经打开旧文件的进程继续读到旧内容）。
publish() {
  local src=$1 dst=$2 mode=${3:-644} tmp
  if [ -f "$dst" ] && [ ! -L "$dst" ] && cmp -s "$src" "$dst"; then
    [ "$(stat -c %a "$dst")" = "$mode" ] || chmod "$mode" "$dst"
    return 0
  fi
  tmp="$(dirname "$dst")/.$(basename "$dst").new.$$"
  rm -f "$tmp"
  cp --sparse=always "$src" "$tmp"
  chmod "$mode" "$tmp"
  mv -f "$tmp" "$dst"
}
