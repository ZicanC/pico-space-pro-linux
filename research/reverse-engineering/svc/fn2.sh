#!/bin/bash
# fn2.sh <elf> <funcs(sorted)> <start-hex>
elf=$1; ff=$2; s=$((16#${3#0x}))
next=$(awk -v s="$s" '{v=strtonum("0x"$1)} v>s{print $1; exit}' "$ff" 2>/dev/null)
[ -z "$next" ] && next=$(python3 -I -c "import sys
s=$s
for l in open('$ff'):
  a=int(l.split()[0],16)
  if a>s: print('%x'%a); break")
args=$(awk '{a=$1; sub(/^0+/,"",a); printf "%s %s\n", a, $2}' "$ff" | c++filt)
IFS=$'\n'; python3 -I "$(dirname "$0")/../annot.py" "$elf" $(printf 0x%x $s) 0x$next $args
