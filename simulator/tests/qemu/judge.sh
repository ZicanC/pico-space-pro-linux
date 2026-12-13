#!/usr/bin/env bash
# 判定一次 QEMU 运行（tests/qemu/run-qemu.sh 的第 3 步，也可以单独重跑）： judge.sh <out 目录> <场景> <QEMU 退出码>
# 只读运行结果，用 psl-sim 的检查命令；每条检查打一行 PASS / FAIL，末行 "M4 qemu <场景>: ALL OK" 或 "FAILED"。
set -uo pipefail
OUT=$1; SC=$2; QRC=${3:-0}
HERE="$(cd "$(dirname "$0")" && pwd -P)"; SIM_DIR="$(cd "$HERE/../.." && pwd -P)"
PSL="python3 -B $SIM_DIR/tools/psl-sim"
RES=$OUT/share/results; REC=$OUT/share/sim/rec; RUNS=$RES/runs
FAILS=0
ok() { echo "PASS  $*"; }
bad() { echo "FAIL  $*"; FAILS=$((FAILS+1)); }
# must <说明> <命令…>：命令成功才算过；输出缩进打印
must() { local what=$1; shift; if "$@" > "$OUT/.judge.tmp" 2>&1; then ok "$what"; else bad "$what"; fi; sed 's/^/        /' "$OUT/.judge.tmp" | grep -E "ok   |FAIL|=>|      " | head -40; }
# must_mismatch <说明> <命令…>：命令必须报告"不一致"（退出码 1），别的退出码（比如文件缺失的 2）不算
must_mismatch() { local what=$1; shift; "$@" > "$OUT/.judge.tmp" 2>&1; local e=$?; if [ $e = 1 ]; then ok "${what}（被检出）"; else bad "${what}：退出码 ${e}，应当是报告不一致的 1"; fi; grep -E "FAIL" "$OUT/.judge.tmp" | head -3 | sed 's/^/        /'; }

echo "== 客体"
[ "$QRC" = 0 ] && ok "QEMU 正常走完" || bad "QEMU 没有正常走完（退出码 ${QRC}）"
grep -q "PSL-COMPTEST end $SC" "$RES/serial.log" 2>/dev/null && ok "客体脚本跑到了最后" || bad "客体脚本没有跑到最后"
if grep -q "PSL-COMPTEST timeout" "$RES/serial.log" 2>/dev/null; then bad "客体里有等待超时：$(grep -o 'PSL-COMPTEST timeout.*' "$RES/serial.log" | tr -d '\r' | head -3 | paste -sd';' -)"; else ok "客体里没有等待超时"; fi
echo "        系统状态 $(cat "$RES/system-state.txt" 2>/dev/null)；$(tr '\n' ' ' < "$OUT/base.txt" 2>/dev/null)"
grep -q "libopenxr_loader" "$RES/openxr-loader.txt" 2>/dev/null && ok "客体里有 OpenXR loader 和 active_runtime.json（应用经 loader 找运行时）" || bad "客体里没找到 OpenXR loader"
for r in run1 run2 run-changed; do
  grep -q "PSL-COMPTEST app $r rc=0" "$RES/serial.log" 2>/dev/null && ok "psl-room-app（${r}）退出码 0：$(grep '^psl-room-app: [0-9]* frames' "$RES/app-$r.log" | tail -1)" || bad "psl-room-app（${r}）没有正常结束：$(tail -2 "$RES/app-$r.log" 2>/dev/null | paste -sd' ' -)"
done
grep -h "rendering" "$RES/app-run1.log" 2>/dev/null | sed 's/^/        /'
grep -hE "Selected|created with|simulation clock" "$RES/monado-run1.log" 2>/dev/null | head -4 | sed 's/^/        /'
grep -hE "PSL_XR_PATH_RESOLVED|PSL_LEASE_SCANOUT_RESOLVED|XRT_COMPOSITOR" "$RES/monado-env-run1.txt" 2>/dev/null | paste -sd' ' - | sed 's/^/        上屏方式：/'

echo "== 运行目录"
for r in run1 run2; do must "seal $r" $PSL seal "$RUNS/$r" "$REC" --backend copro-sim; done
must "seal run-changed" $PSL seal "$RUNS/run-changed" "$OUT/share/sim/rec-changed" --backend copro-sim

echo "== 判定 3：同一段录制在客体里回放两次，逐条相同"
must "客体里两次回放逐条相同" $PSL compare "$RUNS/run1" "$RUNS/run2"

echo "== 判定 1：客体里的结果和容器里同一段录制的结果"
must "seal 对照乙" $PSL seal "$OUT/native/run" "$REC" --backend copro-sim
echo "        对照乙的用户态：$(paste -sd' ' "$OUT/native/userland.txt" 2>/dev/null)"
must "对照乙（客体的 rootfs 用户态，原生 CPU，null 合成器）和客体（TCG，合成器会话）的 8 条流逐条相同" $PSL compare "$OUT/native/run" "$RUNS/run1"
# 对照甲是 monado/pico-swan 的构建容器（Debian bookworm，自己编的 monado-service）。两边的 Monado 不是同一个构建，
# 浮点末位可以不同；这里不作为通过条件，只把第一处不同打出来。数值是否在容差内由下面对录制的检查判定
if $PSL compare "$OUT/ref-run" "$RUNS/run1" > "$OUT/compare-buildcontainer-guest.txt" 2>&1; then
  echo "NOTE  对照甲（构建容器）和客体逐条相同"
else
  echo "NOTE  对照甲（构建容器，另一个 Monado 构建）和客体不是逐条相同（全文 compare-buildcontainer-guest.txt）："
  grep -E "FAIL" "$OUT/compare-buildcontainer-guest.txt" | sed 's/^/        /'
  python3 -B - "$OUT/ref-run" "$RUNS/run1" <<'PY'
import json, sys
def flat(o):
    if isinstance(o, dict):
        for v in o.values(): yield from flat(v)
    elif isinstance(o, list):
        for v in o: yield from flat(v)
    elif isinstance(o, (int, float)) and not isinstance(o, bool): yield o
for name in ("obs_head", "obs_gaze", "obs_views", "obs_hands", "obs_controllers"):
    a = [json.loads(l) for l in open("%s/%s.jsonl" % (sys.argv[1], name))]
    b = [json.loads(l) for l in open("%s/%s.jsonl" % (sys.argv[2], name))]
    n = sum(x != y for x, y in zip(a, b))
    worst = max((abs(u - v) for x, y in zip(a, b) for u, v in zip(flat(x), flat(y))), default=0)
    if n: print("        %s: %d / %d 条不同，最大差 %.3g" % (name, n, len(a), worst))
PY
fi
must "客体里的观察值对录制（数值在容差内，事件一致）" $PSL check "$REC" "$RUNS/run1"
must "客体里应用画的眼图对参考渲染" $PSL check-render "$REC" "$RUNS/run1"

echo "== 判定 2：合成器上屏的画面（QEMU screendump）"
. "$OUT/share/sim/plan.env"
for f in ${HOLD_FRAMES//,/ }; do
  if [ -f "$RES/run1-f$f.ppm" ]; then
    must "截屏：第 ${f} 帧" $PSL check-screen "$REC" "$RUNS/run1" "$f" "$RES/run1-f$f.ppm"
  else bad "没有第 ${f} 帧的截屏"; fi
done

echo "== 帧时钟：应用停住时合成器继续上屏，模拟时间不动"
for f in ${HOLD_FRAMES//,/ }; do
  line=$(grep "released frame $f " "$RES/app-run1.log" 2>/dev/null)
  marks=$(grep "^frame=$f " "$RES/hold-run1.txt" 2>/dev/null | tr '\n' ' ')
  if echo "$line" | grep "clock frame $f\$" >/dev/null; then ok "第 ${f} 帧：${line#psl-room-app: }；合成器帧号 ${marks}"; else bad "第 ${f} 帧停住期间帧时钟动了或没有记录：${line} ${marks}"; fi
done

echo "== 判定 4：反向用例"
must_mismatch "改过的轨迹对原来的运行" $PSL compare "$RUNS/run1" "$RUNS/run-changed"
must_mismatch "改过的运行对原来的录制" $PSL check "$REC" "$RUNS/run-changed"
set -- ${HOLD_FRAMES//,/ }
[ -f "$RES/run1-f$2.ppm" ] && must_mismatch "把第 $2 帧（抓着）的截屏当成第 $1 帧（注视）" $PSL check-screen "$REC" "$RUNS/run1" "$1" "$RES/run1-f$2.ppm"
# 针对形心判据的反向用例：把第一张截屏整体向右平移 2 个眼图像素，检查必须不过，而且不过的要包括形心那一项
if [ -f "$RES/run1-f$1.ppm" ]; then
  python3 -B - "$RES/run1-f$1.ppm" "$OUT/.shifted.ppm" "${EYE_SIZE%x*}" <<'PY'
import sys
d = open(sys.argv[1], "rb").read().split(b"\n", 3)
w, h = map(int, d[1].split()); px = d[3]; k = 2 * (w // 2) // int(sys.argv[3])     # 2 eye-image pixels in screen pixels
rows = [px[3 * y * w:3 * (y + 1) * w] for y in range(h)]
open(sys.argv[2], "wb").write(b"P6\n%d %d\n255\n" % (w, h) + b"".join(r[-3 * k:] + r[:-3 * k] for r in rows))
PY
  $PSL check-screen "$REC" "$RUNS/run1" "$1" "$OUT/.shifted.ppm" > "$OUT/.judge.tmp" 2>&1; e=$?
  if [ $e = 1 ] && grep -q "FAIL.*off by" "$OUT/.judge.tmp"; then ok "第 $1 帧的截屏整体平移 2 个眼图像素（被检出，形心一项不过 $(grep -c 'FAIL.*off by' "$OUT/.judge.tmp") 处）"; else bad "平移 2 个眼图像素的截屏没有被形心判据检出（退出码 ${e}）"; fi
  grep -E "FAIL" "$OUT/.judge.tmp" | head -3 | cut -c1-200 | sed 's/^/        /'
  rm -f "$OUT/.shifted.ppm"
fi
if grep -q "PSL-COMPTEST app noclock rc=1" "$RES/serial.log" 2>/dev/null && grep -q "psl-room-app:.*clock" "$RES/app-noclock.log"; then
  ok "Monado 没开帧时钟时应用报错退出：$(grep 'psl-room-app:' "$RES/app-noclock.log" | tail -1 | cut -c1-120)"
else bad "Monado 没开帧时钟时应用没有按预期报错"; fi

echo "== 耗时（客体里，TCG）"
for r in run1 run2 run-changed; do grep '^psl-room-app: [0-9]* frames' "$RES/app-$r.log" 2>/dev/null | sed "s/^/        $r: /"; done
grep -o "PSL-COMPTEST reached session ([0-9]*s)" "$RES/serial.log" 2>/dev/null | head -1 | sed 's/^/        /'
tail -1 "$OUT/qemu.log" 2>/dev/null | sed 's/^/        /'

# 整幅截屏很大（每张 41 MB）：判定完只留缩小的 PNG，除非 KEEP_PPM=1
python3 -B - "$RES" "${KEEP_PPM:-0}" <<'PY'
import os, struct, sys, zlib
res, keep = sys.argv[1], sys.argv[2] == "1"
for name in sorted(os.listdir(res)):
    if not (name.startswith("run") and name.endswith(".ppm")):
        continue
    d = open(os.path.join(res, name), "rb").read().split(b"\n", 3)
    w, h = map(int, d[1].split()); px = d[3]; f = 6
    rows = b"".join(b"\0" + b"".join(px[3 * (y * w + x):3 * (y * w + x) + 3] for x in range(0, w - f + 1, f)) for y in range(0, h - f + 1, f))
    ch = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
    open(os.path.join(res, name[:-4] + ".png"), "wb").write(b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w // f, h // f, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(rows)) + ch(b"IEND", b""))
    if not keep:
        os.remove(os.path.join(res, name))
PY
rm -f "$OUT/.judge.tmp"
[ $FAILS = 0 ] && echo "M4 qemu $SC: ALL OK" || echo "M4 qemu $SC: FAILED ($FAILS)"
