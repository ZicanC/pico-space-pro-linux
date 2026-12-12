#!/bin/bash
# 容器里（SDK 镜像，root，没有网络）：证明 pacman 接受引擎生成的数据库，并与 repo-add 的结果逐字段比较。
# 挂载：/t/repo = 仓库目录（只读）。用法：db-check.sh <仓库名> <SOURCE_DATE_EPOCH>
set -uo pipefail
NAME=$1
SDE=$2
fail=0
pass() { echo "PASS: $*"; }
bad() { echo "FAIL: $*"; fail=1; }
W=/tmp/dbcheck
mkdir -p "$W/db" "$W/cache" "$W/root" "$W/gpg"
cat > "$W/pacman.conf" <<CONF
[options]
DBPath = $W/db/
CacheDir = $W/cache/
GPGDir = $W/gpg/
LogFile = $W/pacman.log
Architecture = aarch64
DisableSandboxFilesystem
SigLevel = Never
[$NAME]
Server = file:///t/repo
CONF
P=(pacman --config "$W/pacman.conf" --noconfirm --noprogressbar)
shopt -s nullglob
pkgs=(/t/repo/*.pkg.tar.zst)
[ ${#pkgs[@]} -gt 0 ] || { bad "仓库里没有包文件"; exit 1; }

# 1. 数据库文件本身：gzip 头、tar 成员的顺序 / mtime / 属主
python3 - "$NAME" "$SDE" <<'PY' && pass "数据库文件：gzip 头不带时间和文件名；tar 成员按名字排序，mtime = SOURCE_DATE_EPOCH，uid/gid 0" || bad "数据库文件的格式不对"
import io, gzip, sys, tarfile
name, sde = sys.argv[1], int(sys.argv[2])
for ext in ("db", "files"):
    raw = open("/t/repo/%s.%s" % (name, ext), "rb").read()
    assert raw[:4] == b"\x1f\x8b\x08\x00" and raw[4:8] == b"\0\0\0\0", "gzip 头"
    tf = tarfile.open(fileobj=io.BytesIO(gzip.decompress(raw)))
    ms = tf.getmembers()
    names = [m.name for m in ms]
    assert names == sorted(names) and names, "成员顺序"
    for m in ms:
        assert (m.mtime, m.uid, m.gid) == (sde, 0, 0), (m.name, m.mtime, m.uid, m.gid)
    print("  %s.%s：%d 个成员" % (name, ext, len(ms)))
PY

# 2. pacman -Sy / -Sl / -Si
if "${P[@]}" -Sy >"$W/sy.log" 2>&1; then pass "pacman -Sy 接受 $NAME.db"; else bad "pacman -Sy 失败"; cat "$W/sy.log"; fi
names=()
for f in "${pkgs[@]}"; do
  n=$(bsdtar -xOqf "$f" .PKGINFO | sed -n 's/^pkgname = //p')
  v=$(bsdtar -xOqf "$f" .PKGINFO | sed -n 's/^pkgver = //p')
  names+=("$n")
  si=$("${P[@]}" -Si "$n" 2>&1)
  if grep -q "^Version *: $v\$" <<<"$si" && grep -q "^Repository *: $NAME\$" <<<"$si"; then
    pass "pacman -Si ${n}：版本 ${v}，仓库 $NAME"
  else
    bad "pacman -Si $n 的结果不对"; echo "$si"
  fi
done
echo "--- pacman -Sl $NAME"; "${P[@]}" -Sl "$NAME"
echo "--- pacman -Si ${names[0]}"; "${P[@]}" -Si "${names[0]}"

# 3. pacman -Fy / -Fl：文件清单与包里的一致
if "${P[@]}" -Fy >"$W/fy.log" 2>&1; then pass "pacman -Fy 接受 $NAME.files"; else bad "pacman -Fy 失败"; cat "$W/fy.log"; fi
for f in "${pkgs[@]}"; do
  n=$(bsdtar -xOqf "$f" .PKGINFO | sed -n 's/^pkgname = //p')
  "${P[@]}" -Flq "$n" | LC_ALL=C sort -u > "$W/fl.txt"
  bsdtar --exclude='^.*' -tf "$f" | LC_ALL=C sort -u > "$W/tf.txt"
  if [ -s "$W/fl.txt" ] && cmp -s "$W/fl.txt" "$W/tf.txt"; then
    pass "pacman -Fl ${n}：$(wc -l < "$W/fl.txt") 个条目，与包文件一致"
  else
    bad "pacman -Fl $n 与包文件不一致"; diff "$W/fl.txt" "$W/tf.txt" | head -20
  fi
done

# 4. 从这个仓库安装（-dd：ALARM 的依赖不在这个只有一个仓库的配置里）
if "${P[@]}" --root "$W/root" -Sdd "${names[@]}" >"$W/inst.log" 2>&1 && pacman --config "$W/pacman.conf" --root "$W/root" -Qk "${names[@]}" >"$W/qk.log" 2>&1; then
  pass "pacman -S 从 $NAME 安装 ${names[*]}，-Qk 没有缺文件"
else
  bad "从 $NAME 安装失败"; cat "$W/inst.log" "$W/qk.log" 2>/dev/null | tail -30
fi

# 5. 与 repo-add 逐字段比较
mkdir -p "$W/ra" "$W/x/ours-db" "$W/x/ours-files" "$W/x/ra-db" "$W/x/ra-files"
cp "${pkgs[@]}" "$W/ra/"
(cd "$W/ra" && repo-add -q "$NAME.db.tar.gz" ./*.pkg.tar.zst >"$W/repo-add.log" 2>&1) || { bad "repo-add 失败"; cat "$W/repo-add.log"; }
bsdtar -xf "/t/repo/$NAME.db" -C "$W/x/ours-db"
bsdtar -xf "/t/repo/$NAME.files" -C "$W/x/ours-files"
bsdtar -xf "$W/ra/$NAME.db.tar.gz" -C "$W/x/ra-db"
bsdtar -xf "$W/ra/$NAME.files.tar.gz" -C "$W/x/ra-files"
fields() { awk '/^%[A-Z0-9]+%$/ { f = $0; next } NF { print f "\t" $0 }' "$1"; }
for kind in db files; do
  (cd "$W/x/ra-$kind" && find . -type f | LC_ALL=C sort) > "$W/ra.list"
  (cd "$W/x/ours-$kind" && find . -type f | LC_ALL=C sort) > "$W/ours.list"
  if ! cmp -s "$W/ra.list" "$W/ours.list"; then bad "$NAME.$kind 的成员与 repo-add 的不同"; diff "$W/ra.list" "$W/ours.list"; continue; fi
  nf=0
  same=1
  while IFS= read -r m; do
    fields "$W/x/ra-$kind/$m" > "$W/a.f"
    fields "$W/x/ours-$kind/$m" > "$W/b.f"
    nf=$((nf + $(cut -f1 "$W/a.f" | sort -u | wc -l)))
    if ! cmp -s "$W/a.f" "$W/b.f" || ! cmp -s "$W/x/ra-$kind/$m" "$W/x/ours-$kind/$m"; then
      same=0
      echo "  $m 不同："; diff "$W/a.f" "$W/b.f" | head -20
    fi
  done < "$W/ra.list"
  if [ $same = 1 ]; then
    pass "$NAME.${kind}：$(wc -l < "$W/ra.list") 个成员、$nf 个字段与 repo-add 的结果逐字段（且逐字节）相同"
  else
    bad "$NAME.$kind 的内容与 repo-add 的不同"
  fi
done
echo "--- 引擎生成的 desc（${names[0]}）"
cat "$W"/x/ours-db/"${names[0]}"-*/desc
[ $fail = 0 ] && echo "db-check: PASS" || echo "db-check: FAIL"
exit $fail
