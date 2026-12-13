#!/usr/bin/bash
# Builder VM, first boot, stage 2 (psl-builder-provision.service, root): configure the system that
# stage1-init unpacked, install the toolchain and power off. The host (psl builder init) waits for
# QEMU to exit and reads the results from the writable share (pslout -> WORK/builder/out/provision).
#
# MODE=lock     offline: the packages pinned in packages.lock come from the host's package store
#               (read-only share pslpkgs; sha256 checked here and on the host) through a throwaway
#               file:// repository; the installed set must end up equal to the lock.
# MODE=refresh  online: pacman -Syu from the Arch Linux ARM mirror (signatures checked against the
#               archlinuxarm keyring), then the installed set is written out as a new lock and the
#               downloaded package files are copied to the share for the host's package store.
set -euo pipefail
export LANG=C LC_ALL=C TZ=UTC
D=/usr/local/lib/psl-builder
# shellcheck disable=SC1091
. "$D/config.env"            # MODE HOST_UID BUILDER_HOSTNAME
say() { echo "PSL-BUILDER $*"; }   # stdout goes to the journal and the serial console
up() { cut -d' ' -f1 /proc/uptime; }
errline='?'
trap 'errline=$LINENO' ERR
finish() {
  local rc=$?
  if [ "$rc" -ne 0 ]; then
    say "provision failed rc=$rc line=$errline"
    [ -f "${OUT:-/nonexistent}/pacman.log" ] && tail -n 5 "$OUT/pacman.log" | sed 's/^/PSL-BUILDER pacman: /' || true
    [ -d "${OUT:-/nonexistent}" ] && journalctl -b --no-pager -o short-monotonic 2>&1 | tail -n 300 > "$OUT/journal-tail.txt" || true
  fi
  sync
  systemctl --no-block poweroff
}
trap finish EXIT
trap 'errline="$LINENO (SIGTERM)"; exit 143' TERM
say "stage2 start mode=$MODE uptime=$(up)s"

M9=trans=virtio,version=9p2000.L,msize=524288
mkdir -p /psl/pkgs /psl/out /psl/src /psl/jobs
mount -t 9p -o "$M9,ro" pslpkgs /psl/pkgs
mount -t 9p -o "$M9" pslout /psl/out
OUT=/psl/out/provision
mkdir -p "$OUT"

# ---- cache disk (separate image, kept across restarts; psl builder rebuild recreates it)
mkdir -p /var/cache/psl
cat >> /etc/fstab <<'E'
LABEL=pslbcache /var/cache/psl ext4 defaults,noatime 0 2
pslsrc /psl/src 9p trans=virtio,version=9p2000.L,msize=524288,ro,nofail 0 0
pslout /psl/out 9p trans=virtio,version=9p2000.L,msize=524288,nofail 0 0
psljobs /psl/jobs 9p trans=virtio,version=9p2000.L,msize=524288,ro,nofail 0 0
E
mount /var/cache/psl
install -d -m 0755 /var/cache/psl/pacman/pkg
sed -i 's|^#CacheDir .*|CacheDir    = /var/cache/psl/pacman/pkg/|' /etc/pacman.conf
grep -q '^CacheDir *= /var/cache/psl/pacman/pkg/' /etc/pacman.conf

# ---- basic system
echo "$BUILDER_HOSTNAME" > /etc/hostname
ln -sf /usr/share/zoneinfo/UTC /etc/localtime
echo 'LANG=C.UTF-8' > /etc/locale.conf
systemctl disable --now systemd-timesyncd.service 2>/dev/null || true

# ---- packages
say "keyring at $(up)s"
pacman-key --init > /dev/null 2>&1
pacman-key --populate archlinuxarm > /dev/null 2>&1
mapfile -t want < <(sed -e 's/#.*//' -e 's/[[:space:]]//g' "$D/packages.txt" | grep -v '^$')
say "install ${#want[@]} requested packages (${want[*]}) at $(up)s"
if [ "$MODE" = lock ]; then
  L=/var/tmp/psl-lock
  rm -rf "$L"; mkdir -p "$L"
  n=0
  while read -r kind repo name ver file sha; do
    [ "$kind" = P ] || continue
    [ -f "/psl/pkgs/$file" ] || { say "missing in package store: $file"; exit 1; }
    echo "$sha  /psl/pkgs/$file" | sha256sum -c --quiet -
    ln -s "/psl/pkgs/$file" "$L/$file"
    n=$((n + 1))
  done < <(grep '^P ' "$D/packages.lock")
  say "lock repository: $n package files, sha256 checked, at $(up)s"
  repo-add -q "$L/psl-lock.db.tar.gz" "$L"/*.pkg.tar.* > /dev/null
  awk '/^\[/ && $0 != "[options]" { exit } { print }' /etc/pacman.conf > "$L/pacman.conf"
  printf '\n[psl-lock]\nSigLevel = Never\nServer = file://%s\n' "$L" >> "$L/pacman.conf"
  # Requested packages that stay at the tarball's version (T lines) are in no repository here:
  # leave out the ones already installed, -Syu brings everything else to the locked versions.
  targets=()
  for w in "${want[@]}"; do
    if grep -q "^P [^ ]* $w " "$D/packages.lock" || ! pacman -Qq "$w" > /dev/null 2>&1; then targets+=("$w"); fi
  done
  pacman --config "$L/pacman.conf" -Syu --noconfirm --needed --noprogressbar "${targets[@]}" > "$OUT/pacman.log" 2>&1
  rm -f /var/lib/pacman/sync/psl-lock.db
else
  for _ in $(seq 60); do getent hosts mirror.archlinuxarm.org > /dev/null && break; sleep 1; done
  pacman -Syu --noconfirm --needed --noprogressbar "${want[@]}" > "$OUT/pacman.log" 2>&1
fi
say "packages installed at $(up)s: $(pacman -Q | wc -l) packages"
pacman -Q > "$OUT/installed.txt"

if [ "$MODE" = refresh ]; then
  # New lock: P = package file from the mirror (repo, file name, sha256), T = version from the tarball
  mkdir -p "$OUT/pkgs"
  pacman -Sl | awk '{ print $2, $1 }' | sort -u > /var/tmp/psl-repos.txt
  : > "$OUT/packages.lock.new"
  while read -r name ver; do
    f=
    for c in /var/cache/psl/pacman/pkg/"$name-$ver"-*.pkg.tar.*; do
      case $c in *.sig|*.part) continue ;; esac
      [ -f "$c" ] || continue
      [ "$(bsdtar -xOf "$c" .PKGINFO | sed -n 's/^pkgname = //p')" = "$name" ] && f=$c
    done
    if [ -n "$f" ]; then
      repo=$(awk -v n="$name" '$1 == n { print $2; exit }' /var/tmp/psl-repos.txt)
      [ -n "$repo" ] || repo=-
      cp "$f" "$OUT/pkgs/"
      echo "P $repo $name $ver ${f##*/} $(sha256sum "$f" | cut -d' ' -f1)" >> "$OUT/packages.lock.new"
    else
      echo "T - $name $ver - -" >> "$OUT/packages.lock.new"
    fi
  done < "$OUT/installed.txt"
  say "lock written: $(grep -c '^P ' "$OUT/packages.lock.new") package files, $(grep -c '^T ' "$OUT/packages.lock.new") from the tarball"
else
  # The installed set must be exactly the lock (names and versions)
  awk '$1 == "P" || $1 == "T" { print $3, $4 }' "$D/packages.lock" | sort > /var/tmp/psl-want.txt
  sort "$OUT/installed.txt" > /var/tmp/psl-have.txt
  if ! diff -u /var/tmp/psl-want.txt /var/tmp/psl-have.txt > "$OUT/lock-diff.txt"; then
    say "installed packages differ from packages.lock (see lock-diff.txt)"
    exit 1
  fi
  say "installed set equals packages.lock"
fi

# ---- build user: same uid as the host user, so the 9p shares (security_model=none) need no mapping
if id alarm > /dev/null 2>&1; then userdel -r alarm 2> /dev/null || userdel alarm; fi
useradd -m -u "$HOST_UID" -U -G wheel -s /usr/bin/bash psl
echo 'psl ALL=(ALL:ALL) NOPASSWD: ALL' > /etc/sudoers.d/10-psl
chmod 0440 /etc/sudoers.d/10-psl
install -d -m 0700 -o psl -g psl /home/psl/.ssh
install -m 0600 -o psl -g psl "$D/authorized_keys" /home/psl/.ssh/authorized_keys
passwd -l root > /dev/null
cat > /etc/ssh/sshd_config.d/10-psl.conf <<'E'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers psl
E
grep -q '^Include /etc/ssh/sshd_config.d/\*.conf' /etc/ssh/sshd_config
install -d -m 0755 -o psl -g psl /var/cache/psl/ccache /var/cache/psl/srcdest /var/cache/psl/build
printf 'max_size = 5G\n' > /var/cache/psl/ccache/ccache.conf
chown psl:psl /var/cache/psl/ccache/ccache.conf
echo 'CCACHE_DIR=/var/cache/psl/ccache' >> /etc/environment

# ---- kernel for the following boots (the host boots it with -kernel; root=/dev/vda)
mkdir -p "$OUT/boot"
cp /boot/Image "$OUT/boot/Image"
ls /usr/lib/modules > "$OUT/boot/modules.txt"
pacman -Q linux-aarch64 > "$OUT/boot/kernel-package.txt"

du -sm --exclude=/proc --exclude=/sys --exclude=/dev --exclude=/psl --exclude=/var/cache/psl / 2> /dev/null \
  | cut -f1 > "$OUT/root-mib.txt" || true
# give the blocks freed by the unpack and the upgrades back to the host (discard=unmap punches holes in the image)
systemctl enable fstrim.timer > /dev/null 2>&1 || true
fstrim / > /dev/null 2>&1 || true
fstrim /var/cache/psl > /dev/null 2>&1 || true

# ---- done. The unit file stays (ConditionPathExists on the marker keeps it from running again):
# deleting it while it runs makes the next daemon-reload drop TimeoutStartSec and systemd kills
# this script at the default 90 s. Disabling is the last systemctl call.
date -u +%Y-%m-%dT%H:%M:%SZ > /etc/psl-builder-provisioned
systemctl disable psl-builder-provision.service > /dev/null 2>&1 || true
say "provision ok at $(up)s"
echo ok > "$OUT/status"
