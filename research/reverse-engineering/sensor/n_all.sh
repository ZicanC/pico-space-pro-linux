#!/bin/bash
# n_all.sh <elf> <out.s> : annotated disassembly of the whole .text (plus PLT names when resolvable)
elf=$1; out=$2
rng=$(python3 -I - "$elf" <<'PY'
import sys,struct
d=open(sys.argv[1],'rb').read()
shoff,=struct.unpack_from("<Q",d,0x28); shentsize,shnum,shstrndx=struct.unpack_from("<HHH",d,0x3a)
sh=[struct.unpack_from("<IIQQQQIIQQ",d,shoff+i*shentsize) for i in range(shnum)]
stro=sh[shstrndx][4]
for s in sh:
    n=d[stro+s[0]:d.find(b"\0",stro+s[0])].decode()
    if n==".text": print(hex(s[3]),hex(s[3]+s[5]))
PY
)
IFS=$'\n'; args=(); [ -n "$3" ] && args=($(cat "$3")); IFS=$' \t\n'
python3 -I "$(dirname "$0")/../annot.py" "$elf" $rng "${args[@]}" > "$out"
wc -l "$out"
