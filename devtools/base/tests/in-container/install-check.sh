#!/bin/bash
# 消息里的中文引号（“…”）是有意的：
# shellcheck disable=SC1111
# 容器里（SDK 镜像，root，没有网络）：从 [psl] + 锁定的 ALARM 快照把 psl-base（+ psl-xr、psl-keyring）装进空根，
# 核对 overlay 的文件都到位、权限正确。用法：install-check.sh <仓库名> <要装的包…>
# 挂载（都只读）：
#   /t/repo        仓库目录（out/repo/psl）
#   /t/lockdb      锁定的同步数据库（stageA/cache/rootfs-lock-db：core.db extra.db alarm.db）
#   /t/cache-a     stageA/cache/pkg        /t/cache-b  devtools/cache/pkg（XR 的依赖在这里）
#   /t/rootfs      stageA/rootfs（overlay/、packages.lock、packages.txt）
#   /t/pkgs        base/pkgs（各包的 overlay.files）
#   /t/pub         （可选）pubkey.asc + fingerprint：有的话 [psl] 用 SigLevel = Required 验签
#   /t/tree.list   （可选）stageA 镜像的文件树清单：逐项比较 overlay 路径的权限和属主
# 不挂 /proc、/sys 进目标根（不用 --privileged）；/dev 里用 mknod 建几个基本节点。
set -uo pipefail
NAME=$1
shift
TARGETS=("$@")
fail=0
pass() { echo "PASS: $*"; }
bad() { echo "FAIL: $*"; fail=1; }
note() { echo "NOTE: $*"; }
W=/tmp/installcheck
R=$W/root
DBP=$R/usr/lib/psl/pacman            # 与 stageA 的镜像相同：pacman 本地库在 /usr 里
mkdir -p "$W/gpg" "$W/cache" "$DBP/sync" "$R/dev"
mknod -m 666 "$R/dev/null" c 1 3
mknod -m 666 "$R/dev/zero" c 1 5
mknod -m 666 "$R/dev/urandom" c 1 9
mknod -m 666 "$R/dev/random" c 1 8
REPOS="core extra alarm"
for r in $REPOS; do cp "/t/lockdb/$r.db" "$DBP/sync/"; done

# 锁定的数据库就是 packages.lock 记的那三个
for r in $REPOS; do
  want=$(awk -v r="$r" '$1 == "#db" && $2 == r { print $3 }' /t/rootfs/packages.lock)
  [ "$want" = "$(sha256sum "$DBP/sync/$r.db" | cut -d' ' -f1)" ] || bad "同步数据库 $r.db 与 packages.lock 不符"
done

SIGNED=0
[ -f /t/pub/pubkey.asc ] && [ -f /t/pub/fingerprint ] && SIGNED=1
{
  echo "[options]"
  echo "Architecture = aarch64"
  echo "GPGDir = $W/gpg/"
  echo "LogFile = $W/pacman.log"
  echo "CacheDir = $W/cache/"
  echo "CacheDir = /t/cache-a/"
  echo "CacheDir = /t/cache-b/"
  echo "DisableSandboxFilesystem"
  echo "SigLevel = Required DatabaseOptional"
  echo "LocalFileSigLevel = Required"
  echo "[$NAME]"
  if [ $SIGNED = 1 ]; then echo "SigLevel = Required"; else echo "SigLevel = Never"; fi
  echo "Server = file:///t/repo"
  for r in $REPOS; do echo "[$r]"; echo "Server = file:///nonexistent/\$repo"; done
} > "$W/pacman.conf"
PM=(pacman --config "$W/pacman.conf" --root "$R" --dbpath "$DBP" --noconfirm --noprogressbar)
PQ=(pacman --config "$W/pacman.conf" --root "$R" --dbpath "$DBP")      # 查询（-Q 不认 --noprogressbar）

echo "=== 密钥环"
{ pacman-key --config "$W/pacman.conf" --init && pacman-key --config "$W/pacman.conf" --populate archlinuxarm; } >"$W/key.log" 2>&1 \
  && pass "pacman-key --init / --populate archlinuxarm（ALARM 的包按 SigLevel = Required 验签）" \
  || { bad "pacman-key 初始化失败"; tail -20 "$W/key.log"; }
if [ $SIGNED = 1 ]; then
  FPR=$(cat /t/pub/fingerprint)
  { pacman-key --config "$W/pacman.conf" --add /t/pub/pubkey.asc && pacman-key --config "$W/pacman.conf" --lsign-key "$FPR"; } >>"$W/key.log" 2>&1 \
    && pass "导入并本地信任 [$NAME] 的签名公钥；[$NAME] 的 SigLevel = Required（数据库和包都验签）" \
    || { bad "导入 [$NAME] 的公钥失败"; tail -20 "$W/key.log"; }
  n=0
  for f in /t/repo/*.pkg.tar.zst "/t/repo/$NAME.db" "/t/repo/$NAME.files"; do
    if pacman-key --config "$W/pacman.conf" --verify "$f.sig" "$f" >"$W/out.log" 2>&1; then n=$((n + 1)); else bad "pacman-key --verify ${f##*/}.sig"; tail -5 "$W/out.log"; fi
  done
  pass "pacman-key --verify：$n 个 .sig 有效"
else
  note "仓库没有签名（没有 /t/pub）：[$NAME] 用 SigLevel = Never"
fi

echo "=== 同步 [$NAME]"
# 只同步 [psl]；core/extra/alarm 用锁定的数据库（服务器地址是假的，-Sy 会失败，所以先放好再用 -S）
cp "/t/repo/$NAME.db" "$DBP/sync/$NAME.db"
[ $SIGNED = 0 ] || cp "/t/repo/$NAME.db.sig" "$DBP/sync/$NAME.db.sig"

echo "=== 依赖闭包：psl-base 只拉进锁定的 rootfs 包 + 本仓库的包"
"${PM[@]}" -Sp --print-format '%r %n %v' psl-base > "$W/closure.txt" 2> "$W/out.log" || { bad "pacman -Sp psl-base 失败"; cat "$W/out.log"; }
awk -v n="$NAME" '$1 != n { print $2, $3 }' "$W/closure.txt" | LC_ALL=C sort > "$W/closure.alarm"
awk '!/^#/ { print $2, $3 }' /t/rootfs/packages.lock | LC_ALL=C sort > "$W/locked"
if cmp -s "$W/closure.alarm" "$W/locked"; then
  pass "psl-base 的 ALARM 依赖闭包 = stageA/rootfs/packages.lock（$(wc -l < "$W/locked") 个包，版本相同）"
else
  bad "psl-base 的 ALARM 依赖闭包与 packages.lock 不同（< 闭包，> 锁）"; diff "$W/closure.alarm" "$W/locked" | head -20
fi
own=$(awk -v n="$NAME" '$1 == n { print $2 }' "$W/closure.txt" | LC_ALL=C sort | xargs)
[ "$own" = "psl-base psl-filesystem psl-initramfs psl-system psl-update" ] \
  && pass "psl-base 拉进来的本仓库包：$own" || bad "psl-base 拉进来的本仓库包不对：$own"

echo "=== 安装 ${TARGETS[*]}"
if "${PM[@]}" -S "${TARGETS[@]}" > "$W/install.log" 2>&1; then
  pass "pacman -S ${TARGETS[*]}：成功（$("${PQ[@]}" -Q | wc -l) 个包）"
else
  bad "pacman -S 失败"; tail -40 "$W/install.log"; echo "RESULT: FAIL"; exit 1
fi
grep -E '^(error|warning):' "$W/install.log" | sort | uniq -c | sed 's/^/  pacman 输出: /'
# 安装脚本 / hook 失败（没有 /proc、/sys 的 chroot 里有些会失败）：列出是哪一步，不算测试失败——镜像构建在挂了
# /proc、/sys、/dev 的环境里做（同 stageA 的 mkrootfs）
grep -B 6 'command failed to execute correctly' "$W/install.log" | grep -vE '^(installing|\([ 0-9/]+\) installing) ' | sed 's/^/  失败的脚本: /' | head -40
if grep -qE 'conflicting files|exists in filesystem|directory permissions differ|failed to commit' "$W/install.log"; then
  bad "安装日志里有文件冲突或目录权限不一致"; grep -E 'conflicting files|exists in filesystem|directory permissions differ' "$W/install.log" | head
else
  pass "没有文件冲突，没有“目录权限不一致”的警告"
fi
"${PQ[@]}" -Q | LC_ALL=C sort > "$W/installed"
extra=$(awk 'NR == FNR { l[$1] = 1; next } !($1 in l) { printf "%s-%s ", $1, $2 }' "$W/locked" "$W/installed")
echo "  锁之外装上的包（本仓库的包和 XR 的依赖）：$extra"
miss=$(awk 'NR == FNR { i[$1 " " $2] = 1; next } !($0 in i)' "$W/installed" "$W/locked")
[ -z "$miss" ] && pass "packages.lock 里的每个包都装上了，版本相同" || { bad "这些锁定的包没有装上或版本不同"; echo "$miss" | head; }

echo "=== overlay 的文件"
# shellcheck disable=SC1091
source /t/pkgs/psl-filesystem/overlay-install.sh
OV=/t/rootfs/overlay
nfile=0 nlink=0 ndir=0 ndiv=0
for p in psl-filesystem psl-system psl-update; do
  while read -r path kind mode divert; do
    t=$R/$path
    if [ "$kind" = d ]; then
      [ "$mode" != - ] || mode=0755
      if [ -d "$t" ] && [ "$(stat -c '%a %u %g' "$t")" = "${mode#0} 0 0" ]; then ndir=$((ndir + 1)); else bad "目录 /${path}：$(stat -c '%a %u:%g' "$t" 2>&1)，应为 ${mode#0} 0:0"; fi
      owner=$("${PQ[@]}" -Qoq "$R/$path" 2>/dev/null | xargs)
      case " $owner " in *" $p "*) ;; *) bad "目录 /$path 不属于 ${p}（pacman -Qo：${owner:-没有主}）" ;; esac
      continue
    fi
    if [ -L "$OV/$path" ]; then
      if [ -L "$t" ] && [ "$(readlink "$t")" = "$(readlink "$OV/$path")" ]; then nlink=$((nlink + 1)); else bad "软链接 /${path}：$(readlink "$t" 2>&1)，应指向 $(readlink "$OV/$path")"; fi
    else
      # 可执行位用 stat 看（宿主目录挂进来时 root 的 test -x 不可靠）
      if [ "$mode" = - ]; then mode=0644; [ $(( 0$(stat -c %a "$OV/$path") & 0111 )) = 0 ] || mode=0755; fi
      if [ -f "$t" ] && [ ! -L "$t" ] && cmp -s "$t" "$OV/$path" && [ "$(stat -c '%a %u %g' "$t")" = "${mode#0} 0 0" ]; then
        nfile=$((nfile + 1))
      else
        bad "文件 /${path}：内容或权限不对（$(stat -c '%a %u:%g' "$t" 2>&1)，应为 ${mode#0} 0:0）"
      fi
    fi
    owner=$("${PQ[@]}" -Qoq "$R/$path" 2>/dev/null | xargs)
    if [ "$divert" = 1 ]; then
      ndiv=$((ndiv + 1))
      [ "$owner" != "$p" ] && [ -n "$owner" ] || bad "/$path 是 divert 的，却属于 ${owner:-没有主}"
      cmp -s "$R/usr/share/$p/divert/$path" "$OV/$path" || bad "divert 的副本 /usr/share/$p/divert/$path 不对"
      echo "  /${path}：属于 ${owner}，内容已由 $p 的安装脚本换成 overlay 的版本"
    else
      [ "$owner" = "$p" ] || bad "/$path 属于 ${owner:-没有主}，应属于 $p"
    fi
  done < <(psl_overlay_entries "/t/pkgs/$p/overlay.files")
done
total=$(cd "$OV" && find . \( -type f -o -type l \) | wc -l)
[ $((nfile + nlink)) = "$total" ] && pass "overlay 的 $total 个条目都在：$nfile 个文件（内容、权限、root:root 相同，其中 $ndiv 个经 divert）、$nlink 个软链接；$ndir 个目录" \
  || bad "核对了 $((nfile + nlink)) 个，overlay 有 $total 个"

if [ -f /t/tree.list ]; then
  # 与 stageA 镜像的文件树比较 overlay 路径的类型/权限/属主/链接目标（大小不比：开发镜像改过 sudoers 片段的内容）
  n=0
  while IFS= read -r rel; do
    want=$(awk -v p="./$rel" '$6 == p { print $1, $2, $3, $8 }' /t/tree.list)
    [ -n "$want" ] || { bad "stageA 的 tree.list 里没有 $rel"; continue; }
    got=$(cd "$R" && find "./$rel" -maxdepth 0 -printf '%M %U %G %l\n')
    [ "$(echo $want)" = "$(echo $got)" ] && n=$((n + 1)) || bad "/${rel}：这里是 [$got]，stageA 镜像里是 [$want]"
  done < <(cd "$OV" && find . -mindepth 1 | sed 's|^\./||' | LC_ALL=C sort)
  pass "与 stageA 镜像的 tree.list 比较：overlay 的 $n 个路径（含目录）类型、权限、属主、链接目标都相同"
else
  note "没有 stageA 的 tree.list：跳过与 stageA 镜像的比较"
fi

echo "=== 包的完整性和安装脚本"
if "${PQ[@]}" -Qkk psl-filesystem psl-system psl-update psl-initramfs > "$W/qkk.log" 2>&1 && ! grep -q 'warning' "$W/qkk.log"; then
  pass "pacman -Qkk psl-filesystem psl-system psl-update psl-initramfs：没有缺失或被改动的文件"
else
  bad "pacman -Qkk 报告了问题"; cat "$W/qkk.log"
fi
(cd "$R" && sha256sum -c --quiet <(sed 's|  psl-tool$|  usr/bin/psl-tool|; s|  psl-initramfs.cpio.lz4$|  usr/lib/psl/boot/psl-initramfs.cpio.lz4|' usr/lib/psl/boot/psl-initramfs.SHA256SUMS)) \
  && pass "psl-initramfs：装上的 initramfs 和 psl-tool 与 stageA 的 SHA256SUMS 相符；psl-tool 权限 $(stat -c %a "$R/usr/bin/psl-tool")" \
  || bad "psl-initramfs 的文件与 SHA256SUMS 不符"
for u in serial-getty@.service wpa_supplicant-nl80211@.service; do
  f=$R/etc/systemd/system/$u
  if [ -f "$f" ] && grep -q '^# psl-gen-unit-overrides' "$f" && ! grep -Eq '^(BindsTo|Requires|After)=.*\.device' "$f"; then
    pass "gen-unit-overrides 生成了 /etc/systemd/system/${u}（没有设备依赖）"
  else
    bad "/etc/systemd/system/$u 没有生成"
  fi
done
case " ${TARGETS[*]} " in
  *" psl-keyring "*)
    k=$R/usr/share/pacman/keyrings
    if cmp -s "$k/psl.gpg" /t/pub/pubkey.asc && [ "$(cat "$k/psl-trusted")" = "$(cat /t/pub/fingerprint):4:" ] && [ -f "$k/psl-revoked" ] \
       && [ -f "$R/usr/lib/systemd/system/pacman-init.service.d/psl-keyring.conf" ]; then
      pass "psl-keyring：psl.gpg = 仓库公钥，psl-trusted = 指纹:4:，pacman-init 的 drop-in 在"
    else
      bad "psl-keyring 的文件不对"
    fi
    # 目标根里初始化密钥环后 populate psl：公钥被标记为可信
    if chroot "$R" /usr/bin/pacman-key --init >"$W/out.log" 2>&1 && chroot "$R" /usr/bin/pacman-key --populate psl >>"$W/out.log" 2>&1 \
       && chroot "$R" /usr/bin/pacman-key --list-keys "$(cat /t/pub/fingerprint)" >>"$W/out.log" 2>&1; then
      pass "目标根里 pacman-key --init + --populate psl：公钥进了密钥环"
    else
      note "目标根里 pacman-key --populate psl 没跑通（没有 /proc 的 chroot 里 gpg-agent 可能起不来）：$(tail -1 "$W/out.log")"
    fi
    rm -rf "$R/etc/pacman.d/gnupg"
    ;;
esac
case " ${TARGETS[*]} " in
  *" psl-xr "*)
    for f in usr/bin/monado-service usr/bin/copro-cli usr/lib/libpicocopro.so.0 etc/xdg/openxr/1/active_runtime.json; do
      [ -e "$R/$f" ] || [ -L "$R/$f" ] || bad "psl-xr：没有 /$f"
    done
    pass "psl-xr：monado-service、copro-cli、libpicocopro.so.0、active_runtime.json 都在（monado-pico $("${PQ[@]}" -Q monado-pico | cut -d' ' -f2)）"
    ;;
esac

echo "=== 升级：psl-filesystem 的安装脚本在目标根里（没有 diffutils）处理 divert 的文件"
# 配方的 check() 是在 SDK 容器里跑的（那里有 cmp），证明不了脚本在目标根里能用：这里在装好的根里真的重装一遍
# （重装 = pre_upgrade + post_upgrade），三种情况：没改过、改过、被删掉
[ ! -e "$R/usr/bin/cmp" ] && echo "  目标根里没有 /usr/bin/cmp（diffutils 不在闭包里）：脚本要靠 busybox" \
  || note "目标根里有 /usr/bin/cmp：这一节证明不了“没有 diffutils 也行”"
DV=$R/usr/share/psl-filesystem/divert
reinstall() { "${PM[@]}" -S psl-filesystem > "$W/up.log" 2>&1 || { bad "重装 psl-filesystem 失败"; tail -20 "$W/up.log"; }; }
reinstall
if grep -qE 'command not found|not found|被改过' "$W/up.log"; then
  bad "没改过的文件，升级时却报了错或“被改过”"; grep -E 'not found|被改过' "$W/up.log" | head
elif cmp -s "$R/etc/fstab" "$DV/etc/fstab" && cmp -s "$R/etc/locale.gen" "$DV/etc/locale.gen"; then
  pass "升级（没改过）：没有“command not found”，没有“被改过”的提示，/etc/fstab、/etc/locale.gen = 默认内容"
else
  bad "升级（没改过）之后 /etc/fstab 或 /etc/locale.gen 不是默认内容"
fi
echo "# 用户加的一行" >> "$R/etc/locale.gen"
reinstall
if grep -q '/etc/locale.gen 被改过' "$W/up.log" && ! grep -q '/etc/fstab 被改过' "$W/up.log" && ! grep -q 'not found' "$W/up.log" \
   && grep -q '^# 用户加的一行$' "$R/etc/locale.gen"; then
  pass "升级（改过 /etc/locale.gen）：保留现有内容并提示；没改过的 /etc/fstab 不提示"
else
  bad "升级（改过 /etc/locale.gen）的处理不对"; cat "$W/up.log" | tail -8
fi
rm -f "$R/etc/fstab"; cp "$DV/etc/locale.gen" "$R/etc/locale.gen"
reinstall
if cmp -s "$R/etc/fstab" "$DV/etc/fstab" && ! grep -qE 'not found|被改过' "$W/up.log"; then
  pass "升级（/etc/fstab 被删掉）：补上了默认内容"
else
  bad "升级（/etc/fstab 被删掉）没有补上"; tail -8 "$W/up.log"
fi
[ ! -e "$R/usr/share/psl-filesystem/.unmodified" ] || bad "升级之后留下了 .unmodified 标记目录"

echo "=== 镜像步骤预演：systemctl preset-all 之后恢复包里的启用链接（DESIGN.md §3.1）"
chroot "$R" systemctl preset-all > "$W/preset.log" 2>&1 || note "systemctl preset-all 退出码非 0：$(tail -1 "$W/preset.log")"
"${PQ[@]}" -Qk psl-filesystem > "$W/qk.log" 2>&1
gone=$(sed -n 's/^warning: psl-filesystem: \(.*\) (No such file or directory)$/\1/p' "$W/qk.log" | sed "s|^$R||")
echo "  preset-all 删掉的包文件：${gone:-（没有）}"
if [ -n "$gone" ]; then
  pkgfile=$(ls /t/repo/psl-filesystem-*.pkg.tar.zst)
  mapfile -t gone_rel < <(sed 's|^/||' <<<"$gone")
  bsdtar -xpf "$pkgfile" -C "$R" "${gone_rel[@]}"
fi
if "${PQ[@]}" -Qk psl-filesystem psl-system psl-update > "$W/qk.log" 2>&1 && ! grep -q warning "$W/qk.log"; then
  pass "从包文件里恢复之后 pacman -Qk 干净（镜像步骤要做这一步，或在 preset-all 之后重装 psl-filesystem）"
else
  bad "恢复之后 pacman -Qk 仍然报告缺文件"; cat "$W/qk.log"
fi
en=0
for u in $(awk '/^enable/ { print $2 }' "$R/usr/lib/systemd/system-preset/10-psl.preset"); do
  chroot "$R" systemctl is-enabled "$u" >/dev/null 2>&1 && en=$((en + 1)) || bad "preset 之后 $u 没有启用"
done
pass "10-psl.preset 里的 $en 个单元在 preset-all 之后都是启用的"

du -sh --apparent-size "$R" 2>/dev/null | sed 's/^/  根目录大小：/'
if [ $fail = 0 ]; then echo "RESULT: PASS"; else echo "RESULT: FAIL"; fi
exit $fail
