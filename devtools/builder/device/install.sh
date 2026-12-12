#!/bin/bash
# Device VM side of "psl builder handoff": install a package exported by the Builder VM.
# Run as root by comptest-boot (psl-compositor-tests) from the 9p share, kernel command line
# psl.comptest=builder-install. The share (host: WORK/builder/handoff/share) holds:
#   pkgs/<file>.pkg.tar.zst and pkgs/<file>.json   the exported package and its manifest
#   guest/run.sh                                     this script
# Results go to results/ in the share; lines starting with "PSL-COMPTEST" go to the serial log.
set -u
SHARE=/run/psl-comptest; RES=$SHARE/results
say() { echo "PSL-COMPTEST $*"; }
mkdir -p "$RES"
exec 3> "$RES/install.txt"
rec() { echo "$*" >&3; }
fails=0
check() {   # <name> <command...>
  local name=$1; shift
  if "$@" >> "$RES/install.log" 2>&1; then rec "PASS $name"; else rec "FAIL $name"; fails=$((fails + 1)); fi
}
say "builder-install start kernel=$(uname -r)"
for man in "$SHARE"/pkgs/*.json; do
  pkg=${man%.json}
  file=${pkg##*/}
  name=$(sed -n 's/^ *"name": "\(.*\)",*$/\1/p' "$man" | head -n1)
  ver=$(sed -n 's/^ *"version": "\(.*\)",*$/\1/p' "$man" | head -n1)
  sha=$(sed -n 's/^ *"sha256": "\([0-9a-f]*\)",*$/\1/p' "$man" | head -n1)
  rec "package $file name=$name version=$ver sha256=$sha"
  rec "before $(pacman -Q "$name" 2>/dev/null || echo not-installed)"
  check "sha256 $file" sh -c "echo '$sha  $pkg' | sha256sum -c -"
  check "pkginfo $file" sh -c "bsdtar -xOf '$pkg' .PKGINFO | grep -qx 'pkgver = $ver'"
  check "pacman -U $file" pacman -U --noconfirm --noprogressbar "$pkg"
  check "version $name" sh -c "[ \"\$(pacman -Q '$name')\" = '$name $ver' ]"
  check "files $name" pacman -Qkk "$name"
  # every regular file of the package is on disk with the same sha256
  bsdtar -tvf "$pkg" | awk '$1 ~ /^-/ { print $NF }' | grep -v '^\.' > /tmp/psl-files.txt || true
  bad=0; n=0
  while read -r f; do
    n=$((n + 1))
    a=$(bsdtar -xOf "$pkg" "$f" | sha256sum | cut -d' ' -f1)
    b=$(sha256sum "/$f" 2>/dev/null | cut -d' ' -f1)
    [ "$a" = "$b" ] || { rec "differs /$f"; bad=$((bad + 1)); }
  done < /tmp/psl-files.txt
  if [ "$bad" -eq 0 ] && [ "$n" -gt 0 ]; then rec "PASS installed files ($n regular files)"; else rec "FAIL installed files ($bad of $n differ)"; fails=$((fails + 1)); fi
  rec "after $(pacman -Q "$name" 2>/dev/null || echo not-installed)"
  pacman -Qi "$name" > "$RES/pacman-Qi-$name.txt" 2>&1
done
# The program runs: copro-sim refuses a missing replay pack with a clear message (a check() in the PKGBUILD too)
if command -v copro-sim > /dev/null; then
  mkdir -p /tmp/psl-cs
  COPRO_SIM_REPLAY=/nonexistent.bin timeout 10 copro-sim /tmp/psl-cs /tmp/psl-cs.transcript > /tmp/psl-cs.out 2>&1
  if grep -q 'cannot load replay pack' /tmp/psl-cs.out; then rec "PASS copro-sim runs"; else rec "FAIL copro-sim runs"; fails=$((fails + 1)); fi
fi
rec "fails $fails"
exec 3>&-
say "builder-install done fails=$fails"
