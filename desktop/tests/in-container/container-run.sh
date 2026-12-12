#!/bin/bash
# psl-sdk 容器里（root）：装三个应用的包和本目录的包，然后以 psl 用户跑 container-session.sh。
#   /t（tests/in-container，只读） /lock（rootfs/packages.lock） /pkg /pkg-ro/*（包缓存，只读）
#   /repo（desktop/out/repo，只读） /repo-comp（compositor/out/repo，只读） /res（结果目录）
set -euo pipefail
printf '[options]\nArchitecture = aarch64\nSigLevel = Never\n' > /tmp/p.conf
files=()
while read -r set repo name ver file sum; do
  [ "$set" = apps ] || continue
  p=; for d in /pkg /pkg-ro/*; do [ -f "$d/$file" ] && { p="$d/$file"; break; }; done
  [ -n "$p" ] || { echo "缓存里没有 $file"; exit 1; }
  echo "$sum  $p" | sha256sum -c --quiet -
  files+=("$p")
done < /lock
P=(pacman --config /tmp/p.conf --dbpath /usr/lib/psl/pacman --noconfirm)
"${P[@]}" -U --needed "${files[@]}" > /res/pacman.log 2>&1 || { tail -n 30 /res/pacman.log; exit 1; }
"${P[@]}" -U "/repo-comp/$(cat /repo-comp/monado-pico.current)" "/repo/$(cat /repo/psl-desktop.current)" >> /res/pacman.log 2>&1 || { tail -n 30 /res/pacman.log; exit 1; }
"${P[@]}" -Q monado-pico psl-desktop netsurf thunar foot sway > /res/versions.txt
chown psl:psl /res
exec setpriv --reuid=psl --regid=psl --init-groups bash /t/container-session.sh
