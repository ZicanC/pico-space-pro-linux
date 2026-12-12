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

echo "== 基础：$(tr '\n' ' ' < "$OUT/base.txt" | cut -c1-200)"
for r in device sim sim2; do
  grep -qa "psl-sim-init: modules ok=13 failed=0" "$OUT/serial-$r.log" && ok "${r}：13 个模块（virtio_blk + 协处理器栈 12 个）加载成功" || bad "${r}：模块没有全部加载"
  if grep -qa "PSL-SIM app $r rc=0" "$OUT/serial-$r.log"; then ok "${r}：$(grep '^psl-room-app: [0-9]* frames' "$RES/app-$r.log" | tail -1)"; else bad "${r}：房间应用没有正常结束：$(grep 'psl-room-app:' "$RES/app-$r.log" 2>/dev/null | tail -1 | cut -c1-160)"; fi
  n=$(grep -ciE "oops|panic|BUG:" "$RES/dmesg-$r.txt" 2>/dev/null); [ "${n:-1}" = 0 ] && ok "${r}：内核没有 oops / panic" || bad "${r}：内核日志里有 oops / panic（${n} 行）"
  grep -h "simulation clock\|created with\|not available" "$RES/service-$r.log" 2>/dev/null | cut -c1-200 | sed 's/^/        /'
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
strip = lambda r: {k: v for k, v in r.items() if k != "frame"}
uses_gaze = lambda e: e["type"].startswith("gaze_") or e.get("object") == "gaze"
result = {}
for name, what in (("device", "PICO_SWAN_SOURCE=device"), ("sim", "PICO_SWAN_SOURCE=sim，无垫片")):
    d = "%s/%s" % (runs, name); same = []; diff = []
    print("== 两个后端：copro-sim 对 Vivian 模型（%s）" % what)
    for n in ("obs_head", "obs_views", "obs_hands", "obs_controllers", "obs_gaze", "drv_events"):
        x, y = rd(ref_dir, n), rd(d, n)
        if x is not None and x == y: out("PASS", "%s：%d 条逐条相同" % (n, len(x))); same.append(n); continue
        diff.append(n)
        extra = ""
        if n == "obs_gaze":
            extra = "；模型后端上 %d / %d 帧注视有效，copro-sim 上 %d 帧" % (sum(1 for r in y if r.get("valid")), len(y), sum(1 for r in x if r.get("valid")))
        if n == "obs_controllers":
            keys = ("buttons", "trigger", "squeeze", "stick")
            nb = sum(1 for p, q in zip(x, y) if any(p[h].get(k) != q[h].get(k) for h in ("left", "right") for k in keys))
            np_ = sum(1 for p, q in zip(x, y) if any(p[h].get(k) != q[h].get(k) for h in ("left", "right") for k in p[h] if k not in keys))
            extra = "；按键 / 扳机 / 握力 / 摇杆不同的有 %d 帧，位姿或追踪标志不同的有 %d 帧" % (nb, np_)
        out("DIFF", "%s：%s，共 %d / %d 条不同%s" % (n, first_diff(x or [], y or []), sum(p != q for p, q in zip(x, y)), len(x), extra))
    x, y = rd(ref_dir, "events"), rd(d, "events")
    if x == y: out("PASS", "events：%d 条逐条相同" % len(x)); same.append("events")
    else:
        diff.append("events")
        miss = [e for e in x if e not in y]; more = [e for e in y if e not in x]
        out("DIFF", "events：copro-sim %d 条，模型 %d 条；模型上没有的：%s；模型上多出的：%s" % (len(x), len(y),
            ", ".join("%s(%s)@%d" % (e["type"], e.get("object") or e.get("by"), e["frame"]) for e in miss) or "无",
            ", ".join("%s(%s)@%d" % (e["type"], e.get("object") or e.get("by"), e["frame"]) for e in more) or "无"))
        print("      其中不依赖注视的差异 %d 条" % sum(1 for e in miss + more if not uses_gaze(e)))
    x, y = rd(ref_dir, "drv_imu"), rd(d, "drv_imu")
    if x == y: out("PASS", "drv_imu：%d 条逐条相同" % len(x)); same.append("drv_imu")
    else:
        diff.append("drv_imu")
        prefix = all(strip(p) == strip(q) for p, q in zip(x, y)) and len(y) <= len(x)
        lag = collections.Counter(q["frame"] - p["frame"] for p, q in zip(x, y))
        lost = collections.Counter(p["frame"] for p in x[len(y):])
        out("DIFF", "drv_imu：事件的内容和顺序%s（%d / %d 条，不比“驱动在第几帧读到”这一项）；读到的帧比 copro-sim 晚 %s；没读到 %d 条%s"
            % ("相同" if prefix else "不同", len(y), len(x), "、".join("%d 帧的 %d 条" % kv for kv in sorted(lag.items())), len(x) - len(y),
               "（第 %s 帧的）" % ",".join(map(str, sorted(lost))) if lost else ""))
        out("PASS" if prefix else "FAIL", "drv_imu：读到的事件的内容和顺序与 copro-sim 相同")
    result[name] = (same, diff)
a_dir, b_dir = runs + "/sim", runs + "/sim2"
print("== 模型上重复回放（sim 和 sim2，两次启动 QEMU）")
for n in ("obs_head", "obs_views", "obs_hands", "obs_controllers", "obs_gaze", "events", "drv_events"):
    x, y = rd(a_dir, n), rd(b_dir, n)
    out("PASS" if x is not None and x == y else "FAIL", "%s：两次%s" % (n, "逐条相同（%d 条）" % len(x) if x == y else "不同，" + first_diff(x or [], y or [])))
x, y = rd(a_dir, "drv_imu"), rd(b_dir, "drv_imu")
if x == y: out("PASS", "drv_imu：两次逐条相同")
else: out("DIFF", "drv_imu：两次不是逐条相同（%s；%d / %d 条）" % (first_diff(x, y), len(x), len(y)))
print("SUMMARY %d %s" % (fails, " ".join("%s:%d/8:%s" % (k, len(v[0]), ",".join(v[1]) or "-") for k, v in result.items())))
PY
grep -v "^SUMMARY" "$OUT/.j"
set -- $(grep "^SUMMARY" "$OUT/.j"); FAILS=$((FAILS + ${2:-1})); SUMMARY="${3:-} ${4:-}"

echo "== 对录制的真值（psl-sim check，按容差）"
for r in device sim; do
  $PSL check "$REC" "$RUNS/$r" > "$OUT/check-$r.txt" 2>&1
  echo "      -- ${r}"; grep -E "ok   |FAIL" "$OUT/check-$r.txt" | sed 's/^/        /'
done
rm -f "$OUT/.j"
[ $FAILS = 0 ] && echo "M4 qemu vivian: CHECKS OK; 两个后端逐条相同的流数和不同的流（运行:相同数:不同的流）：${SUMMARY}" || echo "M4 qemu vivian: FAILED ($FAILS)"
