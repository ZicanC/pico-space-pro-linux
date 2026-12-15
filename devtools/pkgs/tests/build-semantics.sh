#!/bin/bash
# psl pkg build 的集成测试（原创，不涉及 local 包）：版本与仓库语义、构建隔离、中断处理。
# 在一个全新的临时 PSL_OUT 里进行（不碰 out/repo/psl-local），用 pkgs/psl-devkit 的副本和几个测试用 PKGBUILD。
#   pkgs/tests/build-semantics.sh [临时目录（会被清空），默认 devtools/out/tmp/pkg-semantics]
# 后端同 psl pkg build（PSL_BUILD_BACKEND）：builder（默认，不用 Docker）在 Builder VM 的 SDK 根里构建，脚本开始时
# 虚拟机没开就先开（第 7 步两个构建同时用它，不能让被中断的那个顺手关机），结束时关掉自己开的；docker 用 SDK 镜像。
# 大约 2 分钟。输出就是测试记录（logs/pkg-semantics.log）。
set -u
set -m            # 作业控制：后台任务保留默认的 SIGINT 处理（像在终端里按 Ctrl-C）
DEV=$(cd "$(dirname "$0")/../.." && pwd)
W=${1:-$DEV/out/tmp/pkg-semantics}
OUT=$W/out; T=$W/tpkgs
rm -rf "$W"; mkdir -p "$OUT" "$T"
cd "$DEV"
PY=${PSL_PYTHON:-python3}
BACKEND=${PSL_BUILD_BACKEND:-builder}
case "$BACKEND" in
  builder) ;;
  docker) export DOCKER_CONFIG=$(mktemp -d); echo '{}' > "$DOCKER_CONFIG/config.json" ;;
  *) echo "PSL_BUILD_BACKEND=${BACKEND}：只能是 builder 或 docker" >&2; exit 2 ;;
esac
export PSL_BUILD_BACKEND=$BACKEND
STARTED_VM=0
if [ "$BACKEND" = builder ] && ! $PY bin/psl builder status 2>/dev/null | grep -q '运行 *是'; then
  $PY bin/psl builder start > /dev/null || { echo "Builder VM 起不来（psl builder init？）" >&2; exit 2; }
  STARTED_VM=1
fi
stop_vm() { [ "$STARTED_VM" = 1 ] && $PY bin/psl builder stop > /dev/null; STARTED_VM=0; }
trap stop_vm EXIT
# running_slow：正在跑的 psl-test-slow 构建（docker：容器名；builder：虚拟机里 sdkroot.sh run 的作业名）
running_slow() {
  if [ "$BACKEND" = docker ]; then docker ps -a --format '{{.Names}}' | grep '^psl-pkg-slow-'
  else $PY bin/psl builder shell "pgrep -af 'sdkroot.sh run /psl/jobs/' || true" 2>/dev/null | grep -o 'psl-pkg-slow-[0-9-]*' | sort -u
  fi
}
echo "python: $($PY --version 2>&1)  pkg.py sha256: $($PY -c "import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest()[:16])" psl/pkg.py)  backend: $BACKEND  date: $(date -u +%FT%TZ)"
filter() { grep -E '^\[psl|^/|^probe:|错误|警告|MISSING|MISMATCH|^名字|^psl-|^共 ' ; }
run() { echo; echo "\$ psl pkg build $*"; PSL_OUT=$OUT $PY bin/psl pkg build "$@" 2>&1 | filter | sed "s|$W|<scratch>|g"; echo "# exit code ${PIPESTATUS[0]}"; }
lst() { echo; echo "\$ psl pkg list"; PSL_OUT=$OUT $PY bin/psl pkg list 2>&1 | sed "s|$W|<scratch>|g"; echo "# exit code ${PIPESTATUS[0]}"; }
upd() { $PY - "$1" <<'PYEOF'
import hashlib, re, sys
from pathlib import Path
p = Path(sys.argv[1]); s = p.read_text()
names = [a or b or c for a, b, c in re.findall(r"'([^']+)'|\"([^\"]+)\"|(\S+)", re.search(r"^source=\(([^)]*)\)", s, re.M | re.S).group(1))]
sums = " ".join("'%s'" % hashlib.sha256((p.parent / n).read_bytes()).hexdigest() for n in names)
p.write_text(re.sub(r"^sha256sums=\([^)]*\)", "sha256sums=(%s)" % sums, s, count=1, flags=re.M | re.S))
PYEOF
}

cp -a pkgs/psl-devkit "$T/static"
mkdir -p "$T/derived" "$T/probe/src" "$T/probe/.git" "$T/probe/build-psl" "$T/slow"
cat > "$T/derived/PKGBUILD" <<'PB'
# test package: version from pkgver() (like the local packages' mtime-derived versions)
pkgname=psl-test-derived
pkgver=1.0
pkgrel=1
pkgdesc='psl pkg build test: derived version'
arch=('any')
license=('MIT')
source=('data.txt' 'ver.txt')
sha256sums=('SKIP' 'SKIP')
pkgver() { printf '1.0.r%s' "$(cat "$srcdir/ver.txt")"; }
package() { install -Dm644 data.txt "$pkgdir/usr/share/psl-test/data.txt"; }
PB
echo one > "$T/derived/data.txt"; echo 20261210 > "$T/derived/ver.txt"
cat > "$T/probe/PKGBUILD" <<'PB'
# test package: isolation probe; builds from "$startdir/src" (in-tree project layout)
pkgname=psl-test-probe
pkgver=1.0
pkgrel=1
pkgdesc='psl pkg build test: isolation probe'
arch=('any')
license=('MIT')
build() {
  echo "probe: uid:gid $(id -u):$(id -g)  PSL_WORK=${PSL_WORK:-unset}"
  if touch /psl/repo/probe-write 2>/dev/null; then echo "probe: FAIL /psl/repo is writable"; return 1; fi
  echo "probe: /psl/repo is read-only (touch: $(touch /psl/repo/probe-write 2>&1 | sed 's/.*: //'))"
  if [ -e /psl/work ]; then echo "probe: FAIL /psl/work exists for a recipe outside local/"; return 1; fi
  echo "probe: no /psl/work for a recipe outside local/"
  [ -f "$startdir/src/main.txt" ] || { echo "probe: FAIL \$startdir/src was removed"; return 1; }
  echo "probe: the project's own \$startdir/src is kept: $(cat "$startdir/src/main.txt")"
  if [ -e "$startdir/.git" ] || [ -e "$startdir/build-psl" ]; then echo "probe: FAIL .git/build-psl copied"; return 1; fi
  echo "probe: .git/ and build-psl/ are not copied into the build"
  if [ -e /psl/keys/psl_ed25519 ] || grep -q " /psl/keys " /proc/self/mountinfo; then echo "probe: FAIL dev key mounted"; return 1; fi
  echo "probe: no dev SSH key in the build container"
}
package() { install -Dm644 "$startdir/src/main.txt" "$pkgdir/usr/share/psl-test/main.txt"; }
PB
echo "in-tree source" > "$T/probe/src/main.txt"; echo "[core]" > "$T/probe/.git/config"; echo x > "$T/probe/build-psl/x"
cat > "$T/slow/PKGBUILD" <<'PB'
# test package: slow build() for the interruption tests
pkgname=psl-test-slow
pkgver=1.0
pkgrel=1
pkgdesc='psl pkg build test: slow build'
arch=('any')
license=('MIT')
build() { echo "slow: sleeping"; sleep 300; }
package() { :; }
PB

echo; echo "################ 1. static version: unchanged -> skip; mtime/junk only -> skip; content -> pkgrel+1; --rebuild -> verify"
run "$T/static"
run "$T/static"
touch "$T/static/psl-app-run" "$T/static/PKGBUILD"; echo "(touched psl-app-run and PKGBUILD: newer mtime, same content)"; run "$T/static"
echo junk > "$T/static/.DS_Store"; echo junk > "$T/static/PKGBUILD~"; echo "(added .DS_Store and PKGBUILD~)"; run "$T/static"
echo "# changed" >> "$T/static/psl-app-run"; upd "$T/static/PKGBUILD"; echo "(changed psl-app-run content)"; run "$T/static"
run --rebuild "$T/static"
lst

echo; echo "################ 2. real downgrade (PKGBUILD pkgver lowered): refused; --allow-older; going forward never reuses a version"
cp -a "$T/static" "$T/older"; sed 's/^pkgver=0.1.0$/pkgver=0.0.9/' "$T/static/PKGBUILD" > "$T/older/PKGBUILD"; echo "(older: pkgver=0.0.9)"
run "$T/older"
lst
run --allow-older "$T/older"
run "$T/static"
echo; echo "state file (highest published version kept per package):"
$PY -c 'import json,sys; d=json.load(open(sys.argv[1]))["packages"]; [print("  %s %s max_version=%s inputs=%s…" % (k, v["filename"], v.get("max_version"), v["inputs"][:23])) for k, v in sorted(d.items())]' "$OUT/repo/psl-local.inputs.json"

echo; echo "################ 3. psl pkg list verifies sha256; a corrupt or missing registered file is rebuilt at the same version"
F=$(ls "$OUT"/repo/psl-local/psl-devkit-*.pkg.tar.zst); printf 'X' >> "$F"; echo "(appended one byte to ${F##*/})"
lst; run "$T/static"; lst
rm -f "$OUT"/repo/psl-local/psl-devkit-*.pkg.tar.zst; echo "(deleted the registered psl-devkit file)"
lst; run "$T/static"; lst

echo; echo "################ 4. version from pkgver() goes down (sources restored with old mtimes) -> pkgrel+1; goes up -> new version"
run "$T/derived"
echo two > "$T/derived/data.txt"; echo 20261201 > "$T/derived/ver.txt"; echo "(content changed, derived version went down)"; run "$T/derived"
echo three > "$T/derived/data.txt"; echo "(content changed again, derived version unchanged)"; run "$T/derived"
echo four > "$T/derived/data.txt"; echo 20261211 > "$T/derived/ver.txt"; echo "(content changed, derived version went up)"; run "$T/derived"

echo; echo "################ 5. build isolation probe (recipe outside local/)"
run "$T/probe"

echo; echo "################ 6. repo-add --prevent-downgrade refusal inside a real build_one(): psl pkg build fails, repo unchanged"
PSL_OUT=$OUT $PY - "$T/older" <<'PYEOF' 2>&1 | grep -E '^\[psl|^==> (WARNING|No changes|Adding)|^RESULT' | sed "s|$W|<scratch>|g"
import sys
sys.path.insert(0, ".")
from psl import common as C, pkg, sdk
sdk.use_backend(None).__enter__()           # 和命令行一样按 PSL_BUILD_BACKEND 选后端（库函数默认是 docker）
real = pkg._publish
pkg._publish = lambda res_dir, built, label, allow_older: real(res_dir, built, label, False)   # keep --prevent-downgrade
before = {n: e["filename"] for n, e in pkg.read_repo().items()}
try:
    pkg.build([sys.argv[1]], allow_older=True)
    print("RESULT: UNEXPECTED success")
except C.PslError as e:
    print("RESULT: PslError (exit code %d): %s" % (e.code, e))
after = {n: e["filename"] for n, e in pkg.read_repo().items()}
print("RESULT: psl-local unchanged: %s; orphan files: %s; files: %s" % (after == before, pkg.orphan_files(), pkg.verify_repo()))
PYEOF

echo; echo "################ 7. SIGINT / SIGTERM during a build: container / VM job killed while the lock is held; a waiting build then proceeds"
for sig in INT TERM; do
  echo; echo "--- SIG$sig"
  PSL_OUT=$OUT $PY bin/psl pkg build --rebuild "$T/slow" > "$W/slow-$sig.log" 2>&1 &
  p1=$!
  for i in $(seq 240); do grep -q 'slow: sleeping' "$W/slow-$sig.log" && break; sleep 0.5; done
  echo "build 1 (pid $p1): build() running in $BACKEND job $(running_slow | head -1)"
  PSL_OUT=$OUT $PY bin/psl pkg build "$T/static" > "$W/waiter-$sig.log" 2>&1 &
  p2=$!
  sleep 3
  echo "build 2 (pid $p2) started meanwhile: $(grep -c '正在写 psl-local，等它结束' "$W/waiter-$sig.log") lock-wait message; still waiting: $(kill -0 $p2 2>/dev/null && echo yes || echo no)"
  kill -$sig $p1
  for i in $(seq 120); do kill -0 $p1 2>/dev/null || break; sleep 0.5; done
  if kill -0 $p1 2>/dev/null; then echo "FAIL: build 1 still running 60 s after SIG$sig"; kill -TERM $p1; fi
  wait $p1; echo "build 1 exit code after SIG$sig: $?"
  for i in $(seq 20); do [ -z "$(running_slow)" ] && break; sleep 0.5; done
  echo "psl-pkg-slow-* $BACKEND jobs left: $(running_slow | grep -c .)"
  grep -E '已停止容器|已停止 Builder VM 里的作业|已中断' "$W/slow-$sig.log" | sed 's/^/  build 1: /'
  wait $p2; echo "build 2 exit code: $?"
  grep -E '等它结束|输入没变' "$W/waiter-$sig.log" | sed "s|$W|<scratch>|g; s/^/  build 2: /"
done
echo; echo "leftover temp dirs in PSL_OUT/tmp: $(ls "$OUT/tmp" | wc -l | tr -d ' '); leftover .part-psl files: $(ls -a "$OUT/repo/psl-local" | grep -c part-psl)"
lst

rm -rf "$W"
