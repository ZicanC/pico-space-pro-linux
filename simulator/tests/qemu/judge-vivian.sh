#!/usr/bin/env bash
# 判定 Vivian 后端的运行（run-vivian.sh 的第 3 步，可单独重跑）： judge-vivian.sh <out 目录>
# PASS / FAIL 是必须成立的检查；DIFF 是两个后端之间实测到的差异（写明哪条流、差在哪）。
# 末行 "M4 qemu vivian: CHECKS OK; …" 或 "M4 qemu vivian: FAILED (n)"。
set -uo pipefail
OUT=$1
HERE="$(cd "$(dirname "$0")" && pwd -P)"; SIM_DIR="$(cd "$HERE/../.." && pwd -P)"
PSL="python3 -B $SIM_DIR/tools/psl-sim"
RES=$OUT/share/results; REC=$OUT/share/sim/rec; RUNS=$RES/runs
FAILS=0
ok() { echo "PASS  $*"; }
bad() { echo "FAIL  $*"; FAILS=$((FAILS+1)); }

echo "== 基础：$(tr '\n' ' ' < "$OUT/base.txt" | cut -c1-420)"
for r in device device2; do
  grep -qa "psl-sim-init: modules ok=13 failed=0" "$OUT/serial-$r.log" && ok "${r}：13 个模块（virtio_blk + 协处理器栈 12 个）加载成功" || bad "${r}：模块没有全部加载"
  if grep -qa "PSL-SIM app $r rc=0" "$OUT/serial-$r.log"; then ok "${r}：$(grep '^psl-room-app: [0-9]* frames' "$RES/app-$r.log" | tail -1)"; else bad "${r}：房间应用没有正常结束：$(grep 'psl-room-app:' "$RES/app-$r.log" 2>/dev/null | tail -1 | cut -c1-160)"; fi
  n=$(grep -ciE "oops|panic|BUG:" "$RES/dmesg-$r.txt" 2>/dev/null); [ "${n:-1}" = 0 ] && ok "${r}：内核没有 oops / panic" || bad "${r}：内核日志里有 oops / panic（${n} 行）"
  grep -h "simulation clock\|created with\|not available" "$RES/service-$r.log" 2>/dev/null | cut -c1-200 | sed 's/^/        /'
  # 模型拒收 IMU 记录时在自己的记录里打一行 why=imu-not-taken（首次及每 1000 次）；没有这一行 = 一条都没丢
  if [ -s "$OUT/transcript-$r.txt" ]; then
    n=$(grep -c "imu-not-taken" "$OUT/transcript-$r.txt"); [ "$n" = 0 ] && ok "${r}：模型没有拒收 IMU 记录（它的记录里没有 imu-not-taken，共 $(wc -l < "$OUT/transcript-$r.txt" | tr -d ' ') 行）" || bad "${r}：模型拒收了 IMU 记录：$(grep "imu-not-taken" "$OUT/transcript-$r.txt" | tail -1 | cut -c1-160)"
  else bad "${r}：没有模型的记录文件"; fi
  $PSL seal "$RUNS/$r" "$REC" --backend vivian-qemu > /dev/null 2>&1 && ok "seal ${r}" || bad "seal ${r}"
done
$PSL seal "$OUT/native/run" "$REC" --backend copro-sim > /dev/null 2>&1 && ok "seal copro-sim 对照（客体的用户态和 monado-service，原生，null 合成器）" || bad "seal copro-sim 对照"

python3 -B - "$OUT/native/run" "$RUNS" "$REC" > "$OUT/.j" <<'PY'
import collections, json, sys
ref_dir, runs, rec = sys.argv[1:4]
def rd(d, n):
    try: return [json.loads(l) for l in open("%s/%s.jsonl" % (d, n))]
    except OSError: return None
fails = 0
def out(tag, text):
    global fails
    fails += tag == "FAIL"; print("%-5s %s" % (tag, text))
def first_diff(x, y):
    for i, (p, q) in enumerate(zip(x, y)):
        if p != q:
            return "第一处不同在第 %d 条（第 %s 帧）的 %s" % (i + 1, p.get("frame"), ",".join(k for k in p if p.get(k) != q.get(k)))
    return "条数 %d / %d" % (len(x), len(y))
STREAMS = ("obs_head", "obs_views", "obs_hands", "obs_controllers", "obs_gaze", "events", "drv_events", "drv_imu")
def detail(n, x, y):
    if n == "obs_gaze":
        return "；模型后端上 %d / %d 帧注视有效，copro-sim 上 %d 帧" % (sum(1 for r in y if r.get("valid")), len(y), sum(1 for r in x if r.get("valid")))
    if n == "events":
        f = lambda es: ", ".join("%s(%s)@%d" % (e["type"], e.get("object") or e.get("by"), e["frame"]) for e in es) or "无"
        return "；后者没有的：%s；后者多出的：%s" % (f([e for e in x if e not in y]), f([e for e in y if e not in x]))
    if n == "drv_imu":
        strip = lambda r: {k: v for k, v in r.items() if k != "frame"}
        same = all(strip(p) == strip(q) for p, q in zip(x, y))
        lag = collections.Counter(q["frame"] - p["frame"] for p, q in zip(x, y))
        return "；内容和顺序%s，读到的帧相差 %s" % ("相同" if same else "不同", "、".join("%d 帧的 %d 条" % kv for kv in sorted(lag.items())))
    return ""
def compare(title, da, db, hard):
    print("== " + title)
    same = []; diff = []
    for n in STREAMS:
        x, y = rd(da, n), rd(db, n)
        if x is not None and x == y:
            out("PASS", "%s：%d 条逐条相同" % (n, len(x))); same.append(n)
        else:
            x, y = x or [], y or []
            out("FAIL" if hard else "DIFF", "%s：%s，共 %d 条不同（%d / %d 条）%s" % (n, first_diff(x, y), sum(p != q for p, q in zip(x, y)) + abs(len(x) - len(y)), len(x), len(y), detail(n, x, y)))
            diff.append(n)
    return same, diff
a_dir, b_dir = runs + "/device", runs + "/device2"
s1, d1 = compare("两个后端：copro-sim 对 Vivian 模型（PICO_SWAN_SOURCE=device，同一段录制、同一个房间应用、同一个 monado-service）", ref_dir, a_dir, False)
s2, d2 = compare("模型上重复回放（device 和 device2，两次启动 QEMU）", a_dir, b_dir, False)
print("== 驱动等 IMU 样本：有没有等不到的帧（drv_events 里的 imu_incomplete）")
for name, d in (("copro-sim", ref_dir), ("device", a_dir), ("device2", b_dir)):
    ev = [e for e in rd(d, "drv_events") or [] if e.get("type") == "imu_incomplete"]
    out("PASS" if not ev else "DIFF", "%s：%d 帧等不到%s" % (name, len(ev), "（第 %s 帧）" % ",".join(str(e["frame"]) for e in ev[:8]) if ev else ""))
print("SUMMARY %d backends:%d/8:%s repeat:%d/8:%s" % (fails, len(s1), ",".join(d1) or "-", len(s2), ",".join(d2) or "-"))
PY
grep -v "^SUMMARY" "$OUT/.j"
# 有意按空格拆开 SUMMARY 行的各个字段
# shellcheck disable=SC2046
set -- $(grep "^SUMMARY" "$OUT/.j"); FAILS=$((FAILS + ${2:-1})); SUMMARY="${3:-} ${4:-}"

echo "== 对录制的真值（psl-sim check，按容差）"
$PSL check "$REC" "$RUNS/device" > "$OUT/check-device.txt" 2>&1 && ok "Vivian 后端的运行对录制：全部在容差内，事件一致" || echo "DIFF  Vivian 后端的运行对录制有不过的项目"
grep -E "ok   |FAIL" "$OUT/check-device.txt" | sed 's/^/        /'
rm -f "$OUT/.j"
[ $FAILS = 0 ] && echo "M4 qemu vivian: CHECKS OK; 逐条相同的流数和不同的流（比较:相同数:不同的流）：${SUMMARY}" || echo "M4 qemu vivian: FAILED ($FAILS)"
