#!/bin/bash
# usage: fn.sh <elf> <funcs-file> <name>   -> annotated disassembly of one function
elf=$1; ff=$2; name=$3
start=$(awk -v n="$name" '$2==n{print $1; exit}' "$ff")
next=$(awk -v s="$start" '$1>s{print $1; exit}' "$ff")
args=$(awk '{a=$1; sub(/^0+/,"",a); printf "%s %s\n", a, $2}' "$ff")
IFS=$'\n'; python3 -I ../annot.py "$elf" 0x$start 0x$next $args
