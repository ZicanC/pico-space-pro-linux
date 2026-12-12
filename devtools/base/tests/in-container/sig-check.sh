#!/bin/bash
# 容器里（SDK 镜像，root，没有网络）：pacman 用密钥 A 的公钥验签。
# 挂载（都只读）：/t/repo = 用密钥 A 签名的仓库，/t/pub = A 的 pubkey.asc 和 fingerprint，
#                 /t/other = 同样的包、用密钥 B 签名的仓库。用法：sig-check.sh <仓库名>
set -uo pipefail
NAME=$1
fail=0
pass() { echo "PASS: $*"; }
bad() { echo "FAIL: $*"; fail=1; }
W=/tmp/sigcheck
mkdir -p "$W/gpg"
FPR=$(cat /t/pub/fingerprint)
conf() {   # conf <标签> <仓库目录> → 新的 DBPath / 根目录 / 配置文件；信任的密钥都一样（只有 A）
  mkdir -p "$W/$1/db" "$W/$1/cache" "$W/$1/root"
  cat > "$W/$1/pacman.conf" <<CONF
[options]
DBPath = $W/$1/db/
CacheDir = $W/$1/cache/
GPGDir = $W/gpg/
LogFile = $W/$1/pacman.log
Architecture = aarch64
DisableSandboxFilesystem
SigLevel = Required
LocalFileSigLevel = Required
[$NAME]
Server = file://$2
CONF
}
pm() { local tag=$1; shift; pacman --config "$W/$tag/pacman.conf" --root "$W/$tag/root" --noconfirm --noprogressbar "$@"; }
flip() { python3 -c 'import sys; p=sys.argv[1]; b=bytearray(open(p,"rb").read()); i=len(b)//2; b[i]^=0x01; open(p,"wb").write(b)' "$1"; }
expect_fail() {   # expect_fail <说明> <日志里应该出现的正则> 命令…
  local what=$1 pat=$2; shift 2
  if "$@" >"$W/out.log" 2>&1; then bad "${what}：本应失败，却成功了"; tail -5 "$W/out.log"
  elif grep -Eqi "$pat" "$W/out.log"; then pass "${what}：被拒绝（$(grep -Ei "$pat" "$W/out.log" | head -1 | sed 's/^ *//')）"
  else bad "${what}：失败了，但不是因为签名"; tail -5 "$W/out.log"; fi
}
shopt -s nullglob
pkgs=(/t/repo/*.pkg.tar.zst)
names=()
for f in "${pkgs[@]}"; do names+=("$(bsdtar -xOqf "$f" .PKGINFO | sed -n 's/^pkgname = //p')"); done
one=${pkgs[0]##*/}

# 钥匙圈：只信任密钥 A
conf good /t/repo
{ pacman-key --config "$W/good/pacman.conf" --init && pacman-key --config "$W/good/pacman.conf" --add /t/pub/pubkey.asc \
    && pacman-key --config "$W/good/pacman.conf" --lsign-key "$FPR"; } >"$W/key.log" 2>&1 \
  && pass "pacman-key：导入并本地信任密钥 $FPR" || { bad "pacman-key 初始化失败"; tail -20 "$W/key.log"; }

# 1. 正常：数据库和包的签名都要求（SigLevel = Required）
if pm good -Sy >"$W/out.log" 2>&1; then pass "pacman -Sy（SigLevel = Required）：数据库签名有效"; else bad "pacman -Sy 验签失败"; tail -5 "$W/out.log"; fi
if pm good -Sdd "${names[@]}" >"$W/out.log" 2>&1; then pass "pacman -S ${names[*]}：包签名有效，已安装"; else bad "pacman -S 验签失败"; tail -10 "$W/out.log"; fi
for f in "${pkgs[@]}" "/t/repo/$NAME.db" "/t/repo/$NAME.files"; do
  if pacman-key --config "$W/good/pacman.conf" --verify "$f.sig" "$f" >"$W/out.log" 2>&1; then pass "pacman-key --verify ${f##*/}.sig"; else bad "pacman-key --verify ${f##*/}.sig"; tail -5 "$W/out.log"; fi
done
conf local /t/repo     # 仓库是好的：下面用它做 pacman -U，失败的原因只能是那个包文件自己的签名
pm local -Sy >/dev/null 2>&1
if pm local -Udd "/t/repo/$one" >"$W/out.log" 2>&1; then pass "pacman -U ${one}（LocalFileSigLevel = Required）：通过（对照）"; else bad "pacman -U 对照失败"; tail -5 "$W/out.log"; fi

# 2. 数据库改一个字节
cp -R /t/repo "$W/bad-db"
flip "$W/bad-db/$NAME.db"
conf baddb "$W/bad-db"
expect_fail "数据库改了一个字节后 pacman -Sy" 'signature|invalid|corrupt' pm baddb -Sy

# 3. 包改一个字节（数据库不动）
cp -R /t/repo "$W/bad-pkg"
flip "$W/bad-pkg/$one"
conf badpkg "$W/bad-pkg"
expect_fail "包改了一个字节后 pacman -U $one" 'signature|invalid|corrupt' pm local -Udd "$W/bad-pkg/$one"
expect_fail "包改了一个字节后 pacman-key --verify" 'BAD signature|could not be verified|invalid' \
  pacman-key --config "$W/good/pacman.conf" --verify "$W/bad-pkg/$one.sig" "$W/bad-pkg/$one"
pm badpkg -Sy >/dev/null 2>&1
expect_fail "包改了一个字节后 pacman -S（从仓库）" 'signature|invalid|corrupt' pm badpkg -Sdd "${names[0]}"

# 4. 没有签名
cp -R /t/repo "$W/nosig"
rm -f "$W/nosig"/*.sig
conf nosig "$W/nosig"
expect_fail "去掉 .sig 后 pacman -Sy" 'signature|missing|invalid|failed' pm nosig -Sy
expect_fail "去掉 .sig 后 pacman -U $one" 'signature|missing|invalid' pm local -Udd "$W/nosig/$one"

# 5. 另一把密钥（B）签的：钥匙圈里只有 A
conf other /t/other
expect_fail "密钥 B 签的数据库 pacman -Sy" 'signature|unknown|invalid' pm other -Sy
expect_fail "密钥 B 签的包 pacman -U $one" 'required key missing|is unknown' pm local -Udd "/t/other/$one"
expect_fail "密钥 B 签的包 pacman-key --verify" 'No public key|could not be verified|unknown' \
  pacman-key --config "$W/good/pacman.conf" --verify "/t/other/$one.sig" "/t/other/$one"
[ $fail = 0 ] && echo "sig-check: PASS" || echo "sig-check: FAIL"
exit $fail
