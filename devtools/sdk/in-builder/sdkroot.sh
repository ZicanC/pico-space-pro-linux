#!/bin/bash
# Builder VM 里的 SDK 根（M5.8）：psl-sdk 镜像在虚拟机里的等价物，和每次运行用的一次性 overlay chroot。
# 由宿主的 psl（devtools/psl/builder.py 的 sdkroot_build() / sdk_run()）经 sudo 调用，不要直接运行。
#
#   sdkroot.sh build <目录> <stageA ext4> <ext4 sha256> <输入 tar> <包文件清单>
#       与 Docker 路径同样的两步，只是不用 docker：
#       1. 底座：把 stageA 的 rootfs ext4 只读 loop 挂载，用 export-rootfs.sh 同样的 tar 参数（数字属主、xattr、ACL、
#          不含 lost+found）复制成底座 sdkbase/<ext4 sha256 前 16 位>/root（按 sha256 缓存），再本地复制成 <目录>.new/root；
#          核对用的清单（##Q 包集合、##CAP 文件 capability、##TREE 元数据、##SHA 内容）随底座一起留着，拷到
#          <目录>.new/base-check.txt，宿主按 stageA 的 tree.list / tree.sha256 逐条比对。
#       2. SDK 层：输入 tar（宿主 sdk._inputs()：配方、锁、锁定数据库、rootfs 清单、参数）解到 root/tmp/psl-sdk，
#          锁里的包文件（宿主已核对 sha256）连同 .sig 放进 root/var/cache/pacman/pkg，然后在没有网络的 chroot 里
#          **原样**运行 in-container/build-sdk.sh build（安装、断言“已安装集合 = rootfs ∪ 锁”、配置、冒烟测试、清理）。
#       成功后宿主核对 base-check.txt，再 mv <目录>.new <目录>。
#   sdkroot.sh base <底座的父目录> <stageA ext4> <ext4 sha256> <取回目录>
#       只做上面的第 1 步（同一个缓存），核对清单拷到 <取回目录>。psl sdk build --relock 和缺包时的下载在底座上的
#       一次性 overlay 里（run 模式，ROOT = 底座）运行 build-sdk.sh relock|fetch：解析要在只有 rootfs 包的根上做。
#   sdkroot.sh run <规格文件>
#       在 <ROOT>（只读的 SDK 根）上叠一层 overlay（上层在 SCRATCH，用完删掉），新的 mount/pid/uts/ipc 命名空间，
#       默认没有网络（unshare --net：只有 lo，和 docker --network none 一样），挂 proc、sys、/dev、/dev/shm、/run，
#       按 MOUNTS 绑定挂载，切到 RUN_USER（psl 时 setpriv --init-groups）在 WORKDIR 里运行 CMD。
#       MOUNTS 每项 "模式|源|容器里的路径|拷回去的位置"：
#         ro  源 = 虚拟机里的路径（9p 共享 /psl/src 或 /psl/jobs），只读绑定
#         rw  源 = 预先拷进来的内容（可以为空）；运行时是虚拟机本地的目录（属于 RUN_USER，0777），结束后（不论成败）
#             内容拷到“拷回去的位置”（可写共享 /psl/out 下），宿主再并回原来的目录；“拷回去的位置”为空时不拷回。
#             源是单个文件时拷一份（属于 RUN_USER，权限不变），绑定到容器里的那个文件
#         bind 源 = 虚拟机里的目录（9p，只读）；在它上面叠一层 overlay（上层在 SCRATCH），像 docker 的可写绑定挂载一样
#             不用先拷：只有改过、新建的文件进上层。结束后把上层的变化（文件、删掉的路径、整个换掉的目录）写到
#             “拷回去的位置”，宿主照着改原来的目录。9p 上的文件属于宿主 uid：RUN_USER 不是 root 时，overlay 里
#             的 psl 改成 MAP_UID（宿主 uid，同 in-container/entry.sh 给 Linux 宿主做的映射），才能在这些目录里写。
#         vol 源 = 虚拟机缓存盘上的目录（不存在时建，属于 RUN_USER），读写绑定，运行结束后留着：相当于 docker 的
#             命名卷（monado/pico-swan 的增量构建目录用它）。
#       PRIVILEGED=1 时 /sys 可写（相当于 docker --privileged；chroot 里本来就是 root，loop 设备经 /dev 可用）。
#       规格文件由宿主生成（bash 赋值，值都经过 shlex.quote）：ROOT SCRATCH RUN_USER NETWORK PRIVILEGED SHM HOSTNAME_ WORKDIR MAP_UID
#       ENVS=(K=V …) MOUNTS=(…) CMD=(…)。退出码 = CMD 的退出码。
set -euo pipefail
log() { printf '[sdkroot %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "错误: $*"; exit 1; }
[ "$(id -u)" = 0 ] || die "要以 root 运行（sudo）"
MODE=${1:?build|run}; shift

# 底座：stageA 的 rootfs ext4 只读 loop 挂载、用 export-rootfs.sh 同样的 tar 参数复制成 <底座目录>/root，连同核对清单
# base-check.txt、caps-src.txt。按 ext4 的 sha256 缓存（从 9p 读 4 GiB 的 ext4、复制、再核对要几分钟；本地复制几秒），
# 同一个父目录里别的底座删掉。build 和 base 两种模式共用。
ensure_base() {  # ensure_base <底座目录> <ext4> <sha256>
  local BASE=$1 IMG=$2 SHA=$3 R
  if [ ! -f "$BASE/base-check.txt" ]; then
    rm -rf "$BASE.new"; mkdir -p "$BASE.new/root" "$BASE.new/mnt"
    log "核对 $(basename "$IMG") 的 sha256（与 stageA/out/rootfs/SHA256SUMS 比对）"
    echo "$SHA  $IMG" | sha256sum -c --quiet - || die "sha256 不符（stageA 可能正在重建 rootfs）"
    # ro + noload，和 export-rootfs.sh 相同的 tar 参数；新的 mount 命名空间里挂，退出时自动卸掉
    unshare --mount bash -euo pipefail -c '
      mount --make-rprivate /
      mount -o loop,ro,noload -t ext4 "$1" "$2/mnt"
      getcap -r "$2/mnt" 2>/dev/null | sed "s|^$2/mnt||" | LC_ALL=C sort > "$2/caps-src.txt" || true
      tar -C "$2/mnt" --numeric-owner --xattrs --xattrs-include="*" --acls --one-file-system --exclude=./lost+found -cf - . \
        | tar -C "$2/root" --numeric-owner --xattrs --xattrs-include="*" --acls -xpf -
    ' _ "$IMG" "$BASE.new"
    rmdir "$BASE.new/mnt"
    echo "$SHA  $IMG" | sha256sum -c --quiet - || die "复制过程中 $(basename "$IMG") 变了（stageA 正在重建？），结果作废"
    R=$BASE.new/root
    log "底座：$(find "$R" -xdev | wc -l) 个条目；写核对清单"
    {
      echo '##Q'; chroot "$R" pacman -Q 2>/dev/null
      echo '##CAP'; getcap -r "$R/usr" 2>/dev/null | sed "s|^$R||" | LC_ALL=C sort || true
      echo '##TREE'; (cd "$R" && find . -xdev \( -path ./proc -o -path ./sys -o -path ./dev \) -prune -o -printf '%M %U %G %s %T@ %p -> %l\n')
      echo '##SHA'; (cd "$R" && find . -xdev \( -path ./proc -o -path ./sys -o -path ./dev \) -prune -o -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum)
    } > "$BASE.new/base-check.txt"
    rm -rf "$BASE"; mv "$BASE.new" "$BASE"
    for o in "$(dirname "$BASE")"/*; do [ "$o" = "$BASE" ] || rm -rf "$o"; done
  else
    log "底座 sdkbase/${SHA:0:16} 已有（按 ext4 sha256 缓存）"
  fi
}

if [ "$MODE" = build ]; then
  D=${1:?目录} IMG=${2:?ext4} SHA=${3:?sha256} INPUTS=${4:?输入 tar} LIST=${5:?包文件清单}
  N=$D.new
  BASE=$(dirname "$D")/../sdkbase/${SHA:0:16}
  ensure_base "$BASE" "$IMG" "$SHA"
  rm -rf "$N"; mkdir -p "$N"
  cp -a "$BASE/root" "$N/root"
  cp "$BASE/base-check.txt" "$BASE/caps-src.txt" "$N/"
  R=$N/root
  log "SDK 层：放入输入和锁定的包文件"
  mkdir -p "$R/tmp" "$R/var/cache/pacman/pkg"
  tar -C "$R/tmp" -xf "$INPUTS"
  n=0
  while read -r f; do
    [ -n "$f" ] || continue
    install -m 0644 "$f" "$R/var/cache/pacman/pkg/"; n=$((n + 1))
  done < "$LIST"
  log "$n 个文件（包和 .sig）；在 chroot 里运行 build-sdk.sh build（没有网络）"
  unshare --mount --uts --ipc --net --pid --fork --kill-child bash -euo pipefail -c '
    mount --make-rprivate /
    R=$1
    mount -t proc proc "$R/proc"; mount -t sysfs -o ro sysfs "$R/sys"; mount --rbind /dev "$R/dev"
    mount -t tmpfs -o mode=1777,size=64m shm "$R/dev/shm"; mount -t tmpfs -o mode=755 run "$R/run"
    echo psl-sdk-build > /proc/sys/kernel/hostname
    chroot "$R" /usr/bin/env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin HOME=/root HOSTNAME=psl-sdk-build \
      bash /tmp/psl-sdk/src/in-container/build-sdk.sh build
  ' _ "$R"
  [ -z "$(ls -A "$R/var/cache/pacman/pkg")" ] || die "build-sdk.sh 没有清空包缓存"
  [ ! -e "$R/tmp/psl-sdk" ] || die "build-sdk.sh 没有清理 /tmp"
  log "完成：$(du -sxh "$R" | cut -f1)"
  fstrim /var/cache/psl 2>/dev/null || true
  exit 0
fi

if [ "$MODE" = base ]; then
  # 只要底座（psl sdk build --relock 和缺包时的下载在它上面的一次性 overlay 里运行 build-sdk.sh relock|fetch：
  # 解析要在只有 rootfs 包的根上做，SDK 根已经装了锁里的包）。核对清单拷到 <取回目录>，宿主比对 stageA 的 tree.list。
  P=${1:?底座的父目录} IMG=${2:?ext4} SHA=${3:?sha256} BACK=${4:?取回目录}
  ensure_base "$P/${SHA:0:16}" "$IMG" "$SHA"
  mkdir -p "$BACK"; cp "$P/${SHA:0:16}/base-check.txt" "$P/${SHA:0:16}/caps-src.txt" "$BACK/"
  exit 0
fi

[ "$MODE" = run ] || die "未知模式 $MODE"
SPEC=${1:?规格文件}
# shellcheck disable=SC1090
source "$SPEC"
[ -d "$ROOT/usr" ] || die "SDK 根 $ROOT 不存在：先 psl sdk build --backend builder"
S=$SCRATCH
rm -rf "$S"; mkdir -p "$S/upper" "$S/work" "$S/root"
uid=$(awk -F: -v u="$RUN_USER" '$1 == u {print $3}' "$ROOT/etc/passwd")
gid=$(awk -F: -v u="$RUN_USER" '$1 == u {print $4}' "$ROOT/etc/passwd")
[ -n "$uid" ] || die "SDK 根里没有用户 $RUN_USER"
i=0
for m in "${MOUNTS[@]}"; do
  IFS='|' read -r mode src inside back <<< "$m"
  if [ "$mode" = vol ] && [ ! -d "$src" ]; then
    mkdir -p "$src"; chown "$uid:$gid" "$src"
  fi
  if [ "$mode" = rw ]; then
    d=$S/rw$i
    if [ -n "$src" ] && [ ! -d "$src" ]; then     # 单个文件（例如开发密钥）：拷一份，属于运行的用户，权限不变
      cp -a "$src" "$d"; chown "$uid:$gid" "$d"
    else
      mkdir -p "$d"
      if [ -n "$src" ]; then cp -a --sparse=always "$src/." "$d/"; fi
      chown -R "$uid:$gid" "$d"; chmod 0777 "$d"
    fi
  fi
  i=$((i + 1))
done
net=(--net); [ "${NETWORK:-0}" = 1 ] && net=()
set +e
unshare --mount --uts --ipc --pid --fork --kill-child "${net[@]}" bash -euo pipefail -c '
  SPEC=$1; source "$SPEC"; S=$SCRATCH; M=$S/root
  mount --make-rprivate /
  mount -t overlay overlay -o "lowerdir=$ROOT,upperdir=$S/upper,workdir=$S/work" "$M"
  sysro=ro; [ "${PRIVILEGED:-0}" = 1 ] && sysro=rw
  mount -t proc proc "$M/proc"; mount -t sysfs -o $sysro sysfs "$M/sys"; mount --rbind /dev "$M/dev"
  mount -t tmpfs -o "mode=1777,size=${SHM:-64m}" shm "$M/dev/shm"; mount -t tmpfs -o mode=755 run "$M/run"
  # rootfs 里它是指向 systemd-resolved 的文件的链接（绝对路径，会写到虚拟机自己的 /run 里去），chroot 里没有 systemd-resolved
  [ "${NETWORK:-0}" = 1 ] && rm -f "$M/etc/resolv.conf" && cp /etc/resolv.conf "$M/etc/resolv.conf"
  echo "${HOSTNAME_:-psl-sdk}" > /proc/sys/kernel/hostname
  i=0; nbind=0
  for m in "${MOUNTS[@]}"; do
    IFS="|" read -r mode src inside back <<< "$m"
    [ "$mode" = rw ] && src=$S/rw$i
    t=$M$inside
    if [ -d "$src" ]; then mkdir -p "$t"; else mkdir -p "$(dirname "$t")"; [ -e "$t" ] || : > "$t"; fi
    if [ "$mode" = bind ]; then
      b=$S/b$i; mkdir -p "$b/u" "$b/w"
      chown --reference="$src" "$b/u"; chmod --reference="$src" "$b/u"    # overlay 的根取上层的属主和权限
      mount -t overlay overlay -o "lowerdir=$src,upperdir=$b/u,workdir=$b/w" "$t"
      nbind=$((nbind + 1))
    else
      mount --bind "$src" "$t"
      [ "$mode" = ro ] && mount -o remount,bind,ro "$t"
    fi
    i=$((i + 1))
  done
  if [ "$nbind" -gt 0 ] && [ "$RUN_USER" != root ] && [ -n "${MAP_UID:-}" ]; then
    chroot "$M" usermod -o -u "$MAP_UID" "$RUN_USER" >/dev/null
    home=$(awk -F: -v u="$RUN_USER" "\$1 == u {print \$6}" "$M/etc/passwd")
    [ -z "$home" ] || [ ! -d "$M$home" ] || chown -R "$MAP_UID" "$M$home"
  fi
  home=$(awk -F: -v u="$RUN_USER" "\$1 == u {print \$6}" "$M/etc/passwd")
  as=(); [ "$RUN_USER" = root ] || as=(setpriv --reuid="$RUN_USER" --regid="$RUN_USER" --init-groups)
  exec chroot "$M" /usr/bin/env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    HOSTNAME="${HOSTNAME_:-psl-sdk}" HOME="$home" LANG=C.UTF-8 "${ENVS[@]}" \
    bash -c "cd \"\$1\" && shift && exec \"\$@\"" _ "${WORKDIR:-/}" "${as[@]}" "${CMD[@]}"
' _ "$SPEC"
rc=$?
set -e
i=0
for m in "${MOUNTS[@]}"; do
  IFS='|' read -r mode src inside back <<< "$m"
  if [ "$mode" = bind ] && [ -n "$back" ]; then
    # overlay 上层 → 变化：普通文件、目录、软链接原样拷出；whiteout（0/0 字符设备）记成删除；带 opaque 标记的目录
    # 记成“整个换掉”（宿主先清空它再放上层的内容）。清单写在 .psl-changes.json
    mkdir -p "$back"
    python3 - "$S/b$i/u" "$back" <<'PY' || { log "取 $inside 的变化失败"; [ "$rc" != 0 ] || rc=1; }
import json, os, shutil, stat, sys
up, back = sys.argv[1], sys.argv[2]
deleted, opaque = [], []
for d, dirs, files in os.walk(up):
    rel = os.path.relpath(d, up)
    if rel != ".":
        try:
            if os.getxattr(d, "trusted.overlay.opaque") == b"y":
                opaque.append(rel)
        except OSError:
            pass
        os.makedirs(os.path.join(back, rel), exist_ok=True)
        shutil.copystat(d, os.path.join(back, rel))
    for n in files + [x for x in dirs if os.path.islink(os.path.join(d, x))]:
        p = os.path.join(d, n)
        r = os.path.normpath(os.path.join(rel, n))
        st = os.lstat(p)
        if stat.S_ISCHR(st.st_mode) and st.st_rdev == 0:
            deleted.append(r)
        elif stat.S_ISLNK(st.st_mode):
            os.symlink(os.readlink(p), os.path.join(back, r))
        elif stat.S_ISREG(st.st_mode):
            shutil.copy2(p, os.path.join(back, r))
with open(os.path.join(back, ".psl-changes.json"), "w") as f:
    json.dump({"deleted": sorted(deleted), "opaque": sorted(opaque)}, f)
PY
  fi
  if [ "$mode" = rw ] && [ -n "$back" ]; then
    mkdir -p "$back"
    cp -R --no-dereference --preserve=mode,timestamps --sparse=always "$S/rw$i/." "$back/" || { log "拷回 $inside 失败"; [ "$rc" != 0 ] || rc=1; }
  fi
  i=$((i + 1))
done
[ -n "${KEEP_SCRATCH:-}" ] || rm -rf "$S"
# 缓存盘是宿主上的稀疏文件：删掉的 overlay 上层不 trim 就一直占着宿主的磁盘（一次 rootfs 构建几个 GiB）
fstrim /var/cache/psl 2>/dev/null || true
exit $rc
