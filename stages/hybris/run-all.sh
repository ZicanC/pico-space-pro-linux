#!/usr/bin/env bash
# 一条命令重建并重跑 A3（libhybris + Android vendor 库容器）的全部验证。日志在 logs/。
#
#   ./run-all.sh [--quick] [--no-scan]
#     --quick    不做第二次构建（可复现性比对）
#     --no-scan  QEMU 里不跑全量加载扫描（省 15 分钟左右）
#
# 步骤：1 软件包（android-headers、libhybris、psl-hybris）→ 2 QEMU 用的 Android 根镜像
#       → 3 TLS 审计（宿主容器）→ 4 QEMU 客体测试 → 5 汇总（logs/summary.txt）
# 依赖（只读）：stageA 的 rootfs 和测试内核、devtools 的 psl-sdk 镜像、原厂文件树和 vendor/odm 镜像。
# 同一时间只起一个重的容器；构建并行度 JOBS（默认 3）。
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
: "${JOBS:=3}"; export JOBS
# shellcheck source=env.sh
source "$HERE/env.sh"
QUICK=0; SCAN=1
for a in "$@"; do case $a in --quick) QUICK=1 ;; --no-scan) SCAN=0 ;; *) die "未知参数 $a" ;; esac; done
cd "$HERE"
S=$LOG_DIR/summary.txt
: > "$S"
note() { echo "$*" | tee -a "$S"; }
note "# hybris run-all $(date -u +%FT%TZ)  固件 $PSL_FW_VERSION  libhybris ${LIBHYBRIS_COMMIT:0:12}  AOSP $AOSP_TAG"

log "1/5 软件包"
if [ $QUICK = 1 ]; then pkg/build-packages.sh > "$LOG_DIR/step1.out" 2>&1; else pkg/build-packages.sh --check-repro > "$LOG_DIR/step1.out" 2>&1; fi \
  || { tail -20 "$LOG_DIR/step1.out"; die "软件包构建失败"; }
note "## 1 软件包"; sed 's/^/  /' "$OUT_DIR/pkg/SHA256SUMS" | tee -a "$S"
grep -E '^REPRO-' "$LOG_DIR/step1.out" | sed 's/^/  /' | tee -a "$S" || true

log "2/5 Android 根镜像"
qemu/build-stock-images.sh > "$LOG_DIR/stock-images.log" 2>&1 || { tail "$LOG_DIR/stock-images.log"; die "镜像构建失败"; }
note "## 2 测试用 Android 根镜像（out/stock-images，不分发）"; (cd "$OUT_DIR/stock-images" && ls -l ./*.erofs | awk '{print "  " $5, $9}') | tee -a "$S"

log "3/5 TLS 审计"
sdkrun -v "$PSL_FS_DIR:/stock/fs:ro" -v "$PSL_APEX_DIR:/stock/apex:ro" -- bash -c '
  git --git-dir=/hybris/cache/src/libhybris show '"$LIBHYBRIS_COMMIT"':hybris/common/hooks.c > /tmp/hooks.c
  A=/hybris/tools/tls-audit.py; V=/stock/fs/vendor/lib64; S=/stock/fs/system/system/lib64
  python $A exports /stock/apex/com.android.runtime/lib64/bionic/libc.so --hooks /tmp/hooks.c > /hybris/logs/tls-audit-libc.txt
  python $A summary $S/libEGL.so $S/libGLESv2.so $S/libGLESv3.so $S/libvulkan.so $S/libc++.so $S/libbinder_ndk.so \
     $V/egl/libEGL_adreno.so $V/egl/libGLESv2_adreno.so $V/egl/libGLESv1_CM_adreno.so $V/egl/eglSubDriverAndroid.so \
     $V/hw/vulkan.adreno.so $V/libgsl.so $V/libllvm-glnext.so $V/libbddisplay.so $V/literpc.so $V/lite_queue.so \
     $V/hw/camera.qcom.so $V/libcamxcore*.so $V/libchicore.so $V/libpal*.so $V/libagm.so 2>/dev/null > /hybris/logs/tls-audit-libs.txt' \
  || die "TLS 审计失败"
note "## 3 TLS 审计"; head -1 "$LOG_DIR/tls-audit-libc.txt" | sed 's/^# /  /' | tee -a "$S"
note "  libc.so 未挂钩且碰 bionic 私有槽（-1 / 1）的导出函数：$(awk -F'\t' '$3=="NO" && $2 ~ /BIONIC_TLS|THREAD_ID/' "$LOG_DIR/tls-audit-libc.txt" | wc -l | tr -d ' ') 个（明细 logs/tls-audit-libc.txt）"
note "  各库的槽访问：logs/tls-audit-libs.txt"

log "4/5 QEMU 客体测试"
tests=func,tls,audit,container; [ $SCAN = 1 ] && tests=func,tls,audit,scan,container
ok=0
for try in 1 2; do
  if qemu/run-qemu-test.sh --timeout "${QEMU_TIMEOUT:-3300}" "$tests" > "$LOG_DIR/step4.out" 2>&1; then ok=1; break; fi
  log "QEMU 第 $try 次没跑完（机器负载高时会超时），重试"
done
[ $ok = 1 ] || { tail -5 "$LOG_DIR/step4.out"; die "QEMU 测试没有跑完，见 logs/qemu-guest.log"; }

log "5/5 汇总"
G=$LOG_DIR/qemu-guest.log
note "## 4 QEMU 客体（$(grep -m1 '^GUEST-START' "$G")）"
grep -E '^(RESULT |SCAN-SUMMARY|  hwservicemanager|  原生|  init.svc|  已注册)' "$G" | sed 's/^/  /' | cut -c1-260 | tee -a "$S"
# 判定：标了 [EXPECT-HW] 的项和已知问题（README §8）不算失败
KNOWN='boringssl'
bad=$(grep -E '^RESULT .* (FAIL|CRASH)' "$G" | grep -v 'EXPECT-HW' | grep -vE "^RESULT [^ ]*($KNOWN) " || true)
hw=$(grep -cE '^RESULT .* (FAIL|CRASH).*EXPECT-HW' "$G" || true)
kn=$(grep -E '^RESULT .* (FAIL|CRASH)' "$G" | grep -v 'EXPECT-HW' | grep -cE "^RESULT [^ ]*($KNOWN) " || true)
note "## 结论"
note "  通过 $(grep -cE '^RESULT .* PASS' "$G") 项；需要真机硬件的项失败/崩溃 $hw 项（预期）；已知问题 $kn 项（BoringSSL 自检，README §8）；跳过 $(grep -cE '^RESULT .* SKIP' "$G") 项"
if [ -n "$bad" ]; then note "  意外失败："; echo "$bad" | sed 's/^/    /' | tee -a "$S"; note "RUN-ALL FAIL"; exit 1; fi
note "RUN-ALL PASS"
