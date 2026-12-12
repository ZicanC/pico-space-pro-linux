#!/bin/bash
# 在 psl-sdk-base 容器里以 root 运行，由 psl sdk build 调用，不要直接运行。
# 底座 = 一份包集合与当前 stageA rootfs 相同的 rootfs 导出（可以来自更早的一次 rootfs 构建：ext4 字节不同没关系）。
# 输入（宿主用 docker cp 放进 /tmp/psl-sdk，构建结束时删掉，不进镜像）：
#   src/             SDK 配方：packages.txt、packages.lock、in-container/{build-sdk.sh,entry.sh}、toolchain/*
#                    （宿主的配方哈希正好覆盖这些文件；toolchain/ 和 entry.sh 原样装进 /opt/psl-sdk）
#   lockdb/*.db      与 rootfs 相同的锁定同步数据库（stageA/cache/rootfs-lock-db）
#   rootfs.manifest  stageA/out/rootfs/packages.manifest（rootfs 的包集合）
#   env              构建参数（MIRROR、REPOS、DB_SHAS、ROOTFS_PACKAGES、LOCK_*、BASE_*、IMAGE、CREATED…）
# 用法:
#   build-sdk.sh relock   写 /tmp/psl-sdk/resolved："repo 名字 版本 文件名 sha256"（顶层包的闭包减去 rootfs 已有的包），
#                         包下载到缓存；宿主用 docker cp 取走结果，再写 sdk/packages.lock
#   build-sdk.sh fetch    把锁里缓存中还没有的包按锁定版本下载到缓存（不安装）
#     relock/fetch 的容器挂载缓存：/var/cache/pacman/pkg = devtools/cache/pkg（可写）、/psl/cache/stagea = stageA/cache/pkg（只读），
#     用完即删、不 commit。
#   build-sdk.sh build    按 packages.lock 精确安装、核对、配置 SDK（之后由宿主 docker commit）。
#     这个容器没有任何绑定挂载、没有网络（--network none）：宿主把锁里的包文件（已核对 sha256）用 docker cp 放进
#     /var/cache/pacman/pkg，装完删掉。这样提交的镜像里不会带上 Docker Desktop 记录绑定挂载的标签（含宿主路径），
#     也证明了只凭缓存就能离线复现。
# stdout 只留给宿主要的结果：pacman 等命令的输出一律写 stderr（宿主把 docker start -a 的 stdout 也转到 stderr）。
set -euo pipefail
MODE=${1:?relock|fetch|build}
S=/tmp/psl-sdk
# shellcheck disable=SC1091
set -a; source $S/env; set +a      # 导出：后面的 python3 片段也要读这些参数
log() { printf '[sdk %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "错误: $*"; exit 1; }

DBP=/usr/lib/psl/pacman          # 和 rootfs 一样：pacman 本地库在 /usr 里（参照 SteamOS 的 /usr/lib/holo/pacmandb）
CACHE_RW=/var/cache/pacman/pkg
CACHE_RO=/psl/cache/stagea
GNUPG=/etc/pacman.d/gnupg
LOCK=$S/src/packages.lock
# 镜像里 makepkg 的默认并行度（配方常量，不随构建机变化）；环境变量 MAKEFLAGS 优先，run_in_sdk 总是传 -j<PSL_JOBS>
SDK_MAKEFLAGS=-j6
PKGS=$(sed -e 's/#.*//' $S/src/packages.txt | xargs)
[ -n "$PKGS" ] || die "packages.txt 里没有包"

# ---------------------------------------------------------------- 公共步骤
# 两个已排序集合文件的差异（rootfs 里没有 diffutils，用 coreutils 的 comm）：
# "- x" 只在 $1（期望）里，"+ y" 只在 $2（实际）里；有差异时返回 1
setdiff() {
  local out
  out=$(LC_ALL=C comm -3 "$1" "$2" | sed -e 's/^\t/+ /' -e '/^+ /!s/^/- /')
  [ -z "$out" ] && return 0
  printf '%s\n' "$out" >&2
  return 1
}

check_base() {
  # 1. 底座的包集合必须等于 stageA rootfs 的包集合（packages.manifest）。规范化规则与宿主的
  #    psl.sdk.package_set_hash() 相同："名字 版本" 行按字节序排序，每行 \n 结尾，整体 sha256。
  grep -v '^#' $S/rootfs.manifest | awk 'NF {print $1" "$2}' | LC_ALL=C sort > /tmp/rootfs.set
  pacman -Q | LC_ALL=C sort > /tmp/base.set
  setdiff /tmp/rootfs.set /tmp/base.set || die "底座镜像的包集合与 stageA rootfs 的 packages.manifest 不同（- 只在 manifest 里，+ 只在镜像里）"
  local h
  h=$(sha256sum < /tmp/rootfs.set | cut -d' ' -f1)
  [ "$h" = "$ROOTFS_PACKAGES" ] || die "rootfs 包集合哈希 $h 与宿主算的 $ROOTFS_PACKAGES 不同"
  # 2. rootfs 确实是按这份锁定快照构建的：每个已装的包都在锁定的同步数据库里（没有外来包），而且版本相同
  #    （pacman -Sl 对版本不同的已装包标 "[installed: 旧版本]"）
  #    stageA 预装的本地包（rootfs/local-packages.txt，名字由宿主经 ROOTFS_LOCAL_PACKAGES 给）本来就不在数据库里
  pacman -Qmq 2>/dev/null | { grep -vxF -f <(printf '%s\n' ${ROOTFS_LOCAL_PACKAGES:-} "") || true; } > /tmp/foreign
  [ ! -s /tmp/foreign ] || die "rootfs 里有锁定数据库中没有的包：$(xargs < /tmp/foreign)"
  pacman -Sl > /tmp/sync.list || die "pacman -Sl 失败"
  if grep -F '[installed: ' /tmp/sync.list >&2; then
    die "rootfs 的包版本与锁定的同步数据库不同（见上）：stageA rootfs 不是按 stageA/rootfs/packages.lock 构建的"
  fi
  log "底座 = stageA rootfs 的包集合：$(wc -l < /tmp/base.set) 个包（哈希 ${h:0:12}），${ROOTFS_LOCAL_PACKAGES:+除 stageA 预装的本地包（$ROOTFS_LOCAL_PACKAGES）外}全部来自锁定数据库且版本一致"
}

write_pacman_conf() {
  install -d -m755 $CACHE_RW $CACHE_RO
  {
    echo "# PSL SDK 的 pacman 配置（psl sdk build 生成，不要手改）"
    echo "# 同步数据库 = 与 PSL rootfs 相同的锁定快照（$DBP/sync），所以 pacman -S 只会装锁定的版本。"
    echo "# 不要 pacman -Sy / -Syu：那会换成镜像站当前的数据库，破坏锁定（SDK 容器用完即删，镜像本身不受影响）。"
    echo "# 要更新版本：在宿主上 psl sdk build --relock。"
    echo "# 包缓存：$CACHE_RW = 宿主 devtools/cache/pkg（可写，下载落在这里）；$CACHE_RO = stageA/cache/pkg（只读复用）。"
    echo "[options]"
    echo "DBPath      = $DBP/"
    echo "CacheDir    = $CACHE_RW/"
    echo "CacheDir    = $CACHE_RO/"
    echo "HoldPkg     = pacman glibc"
    echo "Architecture = aarch64"
    echo "ParallelDownloads = 4"
    echo "# 刻意不设 DownloadUser：pacman 7 用它时会在第一个可写 CacheDir 里建 download-XXXXXX 临时目录，要下载的包"
    echo "# 都已在缓存里时不删（实测），而这个缓存是宿主上共享的 devtools/cache/pkg。SDK 容器本身就是一次性的隔离环境。"
    echo "# Docker 默认的 seccomp 不允许 Landlock：万一加回 DownloadUser，下载沙箱需要这一行"
    echo "DisableSandboxFilesystem"
    echo "# SDK 是构建容器：新装的包不解出文档、man/info 页（rootfs 里没有 man-db）和翻译（同 Arch 官方 Docker 镜像的做法）；"
    echo "# 只影响文件，不影响包集合（底座 rootfs 的文件原样保留）"
    echo "NoExtract   = usr/share/doc/* usr/share/man/* usr/share/info/* usr/share/locale/* usr/share/gtk-doc/* usr/share/help/*"
    echo "# 签名照常校验：数据库里的 PGPSIG + rootfs 自带的 archlinuxarm-keyring"
    echo "SigLevel    = Required DatabaseOptional"
    echo "LocalFileSigLevel = Optional"
    for r in $REPOS; do printf '\n[%s]\nServer = %s\n' "$r" "$MIRROR"; done
  } > /etc/pacman.conf
}

install_dbs() {
  # 锁定的同步数据库：sha256 必须等于 stageA/rootfs/packages.lock 头部记录的值（宿主已核对，这里再核对一次）
  install -d -m755 $DBP/sync
  local r want got
  for r in $REPOS; do
    want=$(printf '%s\n' $DB_SHAS | awk -F: -v r=$r '$1==r {print $2}')
    got=$(sha256sum $S/lockdb/$r.db | cut -d' ' -f1)
    [ -n "$want" ] && [ "$want" = "$got" ] || die "锁定数据库 $r.db 的 sha256 不符（记录 ${want:-无}，实际 $got）"
    install -m644 $S/lockdb/$r.db $DBP/sync/$r.db
  done
  log "已放入锁定的同步数据库（$REPOS）"
}

stop_gpg_agent() {
  gpgconf --homedir $GNUPG --kill all >/dev/null 2>&1 || true
  rm -f $GNUPG/S.* 2>/dev/null || true
}

init_keyring() {
  if [ ! -s $GNUPG/trustdb.gpg ]; then
    log "初始化 pacman 密钥环（rootfs 自带的 archlinuxarm-keyring）"
    { pacman-key --init && pacman-key --populate archlinuxarm; } > /tmp/pacman-key.log 2>&1 \
      || { cat /tmp/pacman-key.log >&2; die "pacman-key 失败"; }
    # --init 生成的本地主密钥只用来给发行版密钥做本地签名（lsign）；签名留在公钥环和 trustdb 里，校验包签名不再
    # 需要私钥。删掉私钥材料（同 Arch 官方 Docker 镜像），否则每个 SDK 容器都共享同一把私钥。
    stop_gpg_agent
    rm -rf $GNUPG/private-keys-v1.d $GNUPG/openpgp-revocs.d $GNUPG/pubring.gpg~
  fi
}

# 包文件在哪个缓存里（可写缓存优先）
pkgfile() { local f; for f in $CACHE_RW/$1 $CACHE_RO/$1; do [ -f "$f" ] && { echo "$f"; return 0; }; done; return 1; }

# ---------------------------------------------------------------- relock
if [ "$MODE" = relock ]; then
  write_pacman_conf
  install_dbs
  check_base
  init_keyring
  log "解析顶层包的依赖闭包（--needed：rootfs 已有的包不算）：$PKGS"
  # shellcheck disable=SC2086
  pacman -Sp --needed --noconfirm --print-format 'PSL-PKG %r %n %v %f' $PKGS > /tmp/resolved.raw
  grep -v '^PSL-PKG ' /tmp/resolved.raw >&2 || true
  sed -n 's/^PSL-PKG //p' /tmp/resolved.raw | LC_ALL=C sort -k2,2 > /tmp/resolved
  [ -s /tmp/resolved ] || die "解析结果为空（所有包都已在 rootfs 里？）"
  # 闭包里不能有 rootfs 已有的包（否则就是要升级/替换 rootfs 的包，说明数据库不一致）
  if awk 'NR==FNR {have[$1]=1; next} ($2 in have) {print; bad=1} END {exit bad}' /tmp/base.set /tmp/resolved >&2; then :; else
    die "闭包里出现了 rootfs 已有的包（见上）"; fi
  log "下载 $(wc -l < /tmp/resolved) 个包（已在缓存里的不再下载）"
  # shellcheck disable=SC2086
  pacman -Sw --needed --noconfirm $PKGS >&2
  : > $S/resolved.tmp
  while read -r repo name ver file; do
    f=$(pkgfile "$file") || die "下载后缓存里仍没有 $file"
    echo "$repo $name $ver $file $(sha256sum "$f" | cut -d' ' -f1)" >> $S/resolved.tmp
  done < /tmp/resolved
  mv $S/resolved.tmp $S/resolved          # 宿主用 docker cp 取走
  stop_gpg_agent
  log "解析完成：$(wc -l < $S/resolved) 个包"
  exit 0
fi

# ---------------------------------------------------------------- fetch
if [ "$MODE" = fetch ]; then
  [ -f $LOCK ] || die "缺少 packages.lock"
  write_pacman_conf
  install_dbs
  check_base
  init_keyring
  mapfile -t TARGETS < <(awk '!/^#/ && NF {print $1"/"$2}' $LOCK)
  log "按锁定版本下载缓存里还没有的包（共 ${#TARGETS[@]} 个目标，已在缓存里的跳过）"
  pacman -Sw --noconfirm "${TARGETS[@]}" >&2
  stop_gpg_agent
  log "下载完成"
  exit 0
fi

[ "$MODE" = build ] || die "未知模式 $MODE"

# ---------------------------------------------------------------- build
[ -f $LOCK ] || die "缺少 packages.lock（先 psl sdk build --relock）"
write_pacman_conf
install_dbs
check_base
init_keyring

# 构建容器里的 /var/cache/pacman/pkg 不能是挂载（装完要清空它，不能清掉宿主的缓存）
if mountpoint -q $CACHE_RW; then die "$CACHE_RW 是挂载点：build 模式的包文件应由宿主 docker cp 放进来"; fi
log "校验宿主放进来的锁定包文件（离线安装，不下载）"
present=0
while read -r repo name ver file sum; do
  case "$repo" in \#*|"") continue;; esac
  f=$(pkgfile "$file") || die "缺少包文件 $file（宿主应先 fetch 再放进来）"
  echo "$sum  $f" | sha256sum -c --quiet - || die "sha256 不符: $f"
  present=$((present + 1))
done < $LOCK
log "$present 个包文件齐全，sha256 与锁一致"

# 目标 = 锁里的每一个包（repo/名字），所以装的就是锁定的集合，不靠重新解析；pacman 仍会检查依赖是否完整
mapfile -t TARGETS < <(awk '!/^#/ && NF {print $1"/"$2}' $LOCK)
log "安装 ${#TARGETS[@]} 个锁定的包"
pacman -S --noconfirm --needed --asdeps "${TARGETS[@]}" >&2
# 顶层包标成“显式安装”（pacman -Qe 有意义）；rootfs 里已有的顶层包不动
EXPLICIT=$(for p in $PKGS; do awk -v p="$p" '!/^#/ && $2==p {print p}' $LOCK; done | xargs)
# shellcheck disable=SC2086
[ -z "$EXPLICIT" ] || pacman -D --asexplicit $EXPLICIT >/dev/null

log "核对：已安装集合 = rootfs 集合 ∪ SDK 锁"
awk '!/^#/ && NF {print $2" "$3}' $LOCK | LC_ALL=C sort > /tmp/lock.set
LC_ALL=C sort -u /tmp/rootfs.set /tmp/lock.set > /tmp/expected.set
pacman -Q | LC_ALL=C sort > /tmp/installed.set
setdiff /tmp/expected.set /tmp/installed.set || die "已安装集合与“rootfs ∪ 锁”不同（- 只在期望里，+ 只在已安装里）"
echo "PSL-ASSERT installed=$(wc -l < /tmp/installed.set) rootfs=$(wc -l < /tmp/rootfs.set) lock=$(wc -l < /tmp/lock.set) expected=$(wc -l < /tmp/expected.set) diff=0 OK" >&2
pacman -Dk >&2 || die "pacman -Dk 报告依赖不一致"

log "再次校验锁定包文件的 sha256（安装后）"
while read -r repo name ver file sum; do
  case "$repo" in \#*|"") continue;; esac
  f=$(pkgfile "$file") || die "安装后缓存里没有 $file"
  echo "$sum  $f" | sha256sum -c --quiet - || die "sha256 不符: $f"
done < $LOCK
log "全部 $(grep -vc '^#' $LOCK) 个包文件与锁一致"
mountpoint -q $CACHE_RW || find $CACHE_RW -mindepth 1 -delete      # 宿主放进来的包文件，不进镜像

# ---------------------------------------------------------------- 配置
log "makepkg.conf：MAKEFLAGS（默认 $SDK_MAKEFLAGS，环境变量可覆盖）、PKGEXT=.pkg.tar.zst、OPTIONS 含 !debug"
MC=/etc/makepkg.conf
sed -i -E "s|^#?MAKEFLAGS=.*|MAKEFLAGS=\"\${MAKEFLAGS:-$SDK_MAKEFLAGS}\"|" $MC
sed -i -E "s|^PKGEXT=.*|PKGEXT='.pkg.tar.zst'|" $MC
sed -i -E '/^OPTIONS=/ { s/([( ])debug([ )])/\1!debug\2/; /!debug/! s/\)$/ !debug)/ }' $MC
# makepkg 要求 "名字 <邮箱>" 格式，否则每次都警告；.invalid 是保留的占位域名（RFC 2606），不是真实地址
grep -q '^PACKAGER=' $MC || echo 'PACKAGER="PSL SDK local build <psl-sdk@localhost.invalid>"' >> $MC
# shellcheck disable=SC1090
CHECK=$(env -i MAKEFLAGS= bash -c "source $MC; echo \"\$MAKEFLAGS|\$PKGEXT|\${OPTIONS[*]}\"")
log "  → $CHECK"
case "$CHECK" in "$SDK_MAKEFLAGS|.pkg.tar.zst|"*'!debug'*) ;; *) die "makepkg.conf 修改没有生效：$CHECK";; esac

# Linux 宿主上挂进来的仓库可能属于别的 uid，git 会拒绝（dubious ownership）；SDK 是构建容器，全部放行
git config --system --add safe.directory '*'

log "用户 psl（uid 1000，wheel，免密 sudo：makepkg -s 要用 sudo pacman 装 makedepends）"
[ "$(id -u psl)" = 1000 ] || die "psl 的 uid 不是 1000"
id -nG psl | tr ' ' '\n' | grep -qx wheel || die "psl 不在 wheel 组"
if ! runuser -u psl -- sudo -n true 2>/dev/null; then
  log "rootfs 里 wheel 没有免密 sudo（非开发镜像？），SDK 里补一条 /etc/sudoers.d/90-psl-sdk"
  echo '%wheel ALL=(ALL:ALL) NOPASSWD: ALL' > /etc/sudoers.d/90-psl-sdk
  chmod 0440 /etc/sudoers.d/90-psl-sdk
fi
runuser -u psl -- sudo -n true || die "psl 仍不能免密 sudo"
log "  → $(cat /etc/sudoers.d/*wheel* 2>/dev/null | head -1)；runuser -u psl -- sudo -n true 通过"
for t in setpriv usermod groupmod mountpoint; do command -v $t >/dev/null || die "entry.sh 需要的 $t 不在镜像里"; done

log "/opt/psl-sdk：工具链文件、entry.sh（Linux 宿主 uid 映射）、清单、sdk-info.json"
install -d -m755 /opt/psl-sdk /work /psl /psl/keys $CACHE_RO
chown 1000:1000 /work
install -m644 $S/src/toolchain/* /opt/psl-sdk/
install -m755 $S/src/in-container/entry.sh /opt/psl-sdk/entry.sh
install -m644 $S/src/packages.txt $S/src/packages.lock /opt/psl-sdk/
pacman -Q > /opt/psl-sdk/manifest.txt
cat > /etc/profile.d/psl-sdk.sh <<'EOF'
# PSL SDK 环境（登录 shell 自动加载；docker exec 形式直接运行的命令不经过这里，需要时 . /opt/psl-sdk/env.sh）
[ -r /opt/psl-sdk/env.sh ] && . /opt/psl-sdk/env.sh
EOF
NPKG=$(wc -l < /opt/psl-sdk/manifest.txt)
SDK_MAKEFLAGS=$SDK_MAKEFLAGS python3 - "$NPKG" <<'EOF'
import json, os, sys
e = os.environ
dbs = dict(x.split(":", 1) for x in e["DB_SHAS"].split())
info = {
    "image": e["IMAGE"],
    "lock_sha256": e["LOCK_SHA256"],
    "lock_hash": e["LOCK_SHA256"][:12],
    "recipe_sha256": e["RECIPE_SHA256"],
    "rootfs_packages_sha256": e["ROOTFS_PACKAGES"],
    # 底座导出自的那次 stageA rootfs ext4（仅供参考：SDK 只和 rootfs 的包集合绑定）
    "rootfs_sha256": e["BASE_ROOTFS_SHA256"],
    "base_image": e["BASE_IMAGE"],
    "base_image_id": e["BASE_IMAGE_ID"],
    "base_recipe_sha256": e["BASE_RECIPE_SHA256"],
    "created": e["CREATED"],
    "db_sha256": dbs,
    "mirror": e["MIRROR"],
    "packages": {"total": int(sys.argv[1]), "rootfs": int(e["N_ROOTFS"]), "sdk": int(e["N_LOCK"])},
    "fs_bytes": 0,
    "makeflags_default": e["SDK_MAKEFLAGS"],
    "uid_map_entrypoint": "/opt/psl-sdk/entry.sh",
    "toolchain": {"cmake": "/opt/psl-sdk/toolchain.cmake", "meson_native": "/opt/psl-sdk/meson-native.ini",
                  "meson_cross": "/opt/psl-sdk/meson-cross.ini", "env": "/opt/psl-sdk/env.sh"},
}
with open("/opt/psl-sdk/sdk-info.json", "w") as f:
    json.dump(info, f, indent=2, ensure_ascii=False, sort_keys=True)
    f.write("\n")
EOF
log "  → $(tr -d '\n ' < /opt/psl-sdk/sdk-info.json | cut -c1-160)…"

# 工具链冒烟测试：原生模式下 CMake 能用工具链文件配置并编出 aarch64 程序
log "工具链冒烟测试（原生模式）"
T=/tmp/psl-tc-test; rm -rf $T; mkdir -p $T
printf 'cmake_minimum_required(VERSION 3.22)\nproject(t C)\nadd_executable(t t.c)\n' > $T/CMakeLists.txt
printf '#include <stdio.h>\nint main(void){puts("psl-sdk-ok");return 0;}\n' > $T/t.c
chown -R 1000:1000 $T
runuser -u psl -- sh -c "cd $T && cmake -S . -B b -G Ninja -DCMAKE_TOOLCHAIN_FILE=/opt/psl-sdk/toolchain.cmake >/tmp/tc.log 2>&1 && cmake --build b >>/tmp/tc.log 2>&1" \
  || { cat /tmp/tc.log >&2; die "工具链冒烟测试失败"; }
[ "$($T/b/t)" = psl-sdk-ok ] || die "测试程序运行结果不对"
log "  → $(file -b $T/b/t | cut -d, -f1-2)"

# ---------------------------------------------------------------- 清理（不留进镜像）
stop_gpg_agent
rm -rf $GNUPG/private-keys-v1.d $GNUPG/openpgp-revocs.d $GNUPG/pubring.gpg~
if [ -e $GNUPG/private-keys-v1.d ] || [ -e $GNUPG/openpgp-revocs.d ]; then die "pacman 密钥环里还有私钥材料"; fi
log "pacman 密钥环：没有私钥材料，只留公钥环和 trustdb（$(ls $GNUPG | xargs)）"
rm -rf /tmp/* /tmp/.[!.]* /var/tmp/* /root/.cache /home/psl/.cache 2>/dev/null || true
# 镜像文件系统的大小（清理之后量；du -b = 表观大小）记进 sdk-info.json
FS_BYTES=$(du -sxb / 2>/dev/null | cut -f1)
python3 - "$FS_BYTES" <<'EOF'
import json, sys
p = "/opt/psl-sdk/sdk-info.json"
with open(p) as f:
    d = json.load(f)
d["fs_bytes"] = int(sys.argv[1])
with open(p, "w") as f:
    json.dump(d, f, indent=2, ensure_ascii=False, sort_keys=True)
    f.write("\n")
EOF
log "完成：$NPKG 个包（rootfs $N_ROOTFS + SDK $N_LOCK），文件系统 $((FS_BYTES / 1048576)) MiB"
