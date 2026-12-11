#!/bin/bash
# scan-libs：按类别用 hybris-load 逐个加载原厂库（每个库一个进程），统计结果。
#   scan-libs.sh <输出 TSV> [每个库的超时秒数]
# 需要：/system /vendor /odm /apex 已按 README §5 的布局挂好；hybris-load 在 PATH 里。
# 输出列：类别 <TAB> 库 <TAB> OK|EXIT-CRASH|FAIL|CRASH|TIMEOUT <TAB> 说明
# EXIT-CRASH = 加载和初始化成功，进程退出（析构）时崩溃。SCAN_JOBS 控制并行数。
OUT=${1:?}; TMO=${2:-60}
: > "$OUT"
V=/vendor/lib64; S=/system/lib64
cat_libs() {
  case $1 in
    gpu)     ls $V/egl/*.so $V/hw/vulkan.*.so $V/libgsl.so $V/libadreno*.so $V/libllvm-*.so $V/libOpenCL*.so \
                $V/libCB.so $V/libq3dtools*.so $V/libEGL_adreno.so $V/libGLESv2_adreno.so $V/libVkLayer*.so \
                $V/libkcl.so $V/libkernelmanager.so $V/libpanel.so $S/libEGL.so $S/libGLESv2.so $S/libGLESv3.so $S/libvulkan.so 2>/dev/null ;;
    display) ls $V/libbddisplay.so $V/libxrdisplayconfig.so $V/copro_mesh.so $V/literpc.so $V/lite_queue.so \
                $V/libsdm*.so $V/libdisplay*.so $V/libgralloc*.so $V/libqdMetaData*.so $V/libqdutils.so $V/libdrm*.so \
                $V/libsde*.so $V/libhistogram.so $V/libtinyxml2_1.so $V/libdev_display.so $V/libgpu_tonemapper.so \
                $V/hw/*mapper*.so $V/hw/gralloc*.so $V/vendor.qti.hardware.display.*.so $V/vendor.pico.hardware.display*.so \
                $V/libsnapdragoncolor*.so $V/libqseed3.so $V/libhdr*.so 2>/dev/null ;;
    camera)  ls $V/hw/camera*.so $V/hw/com.qti.chi*.so $V/camx*.so $V/libcamx*.so $V/libchi*.so $V/com.qti.*.so \
                $V/libcamera*.so $V/libmmcamera*.so $V/vendor.qti.hardware.camera*.so $V/vendor.pico.camera*.so \
                $V/libpico*cam*.so $V/camera/components/*.so $V/camera/*.so 2>/dev/null ;;
    audio)   ls $V/libagm*.so $V/libpal*.so $V/libar-*.so $V/hw/audio*.so $V/hw/libaudio*.so $V/libaudio*.so \
                $V/libqtigef*.so $V/libspf*.so $V/libats.so $V/liblx-*.so $V/hw/libsoundtrigger*.so 2>/dev/null ;;
    xr)      ls $V/libpxr*.so $V/libpvr*.so $V/libpico*.so $V/libtracking*.so $V/libcopro*.so $V/copro*.so \
                $V/libsensor*.so $V/sensors.*.so $V/hw/sensors*.so $V/libbd*.so $V/libbytedance*.so /odm/lib64/*.so 2>/dev/null ;;
    radio)   ls $V/libwifi-hal*.so $V/libwpa_client.so $V/libcld80211.so $V/libqmi*.so $V/libbt*.so $V/hw/android.hardware.bluetooth*.so \
                $V/libbluetooth*.so $V/libcnss*.so 2>/dev/null ;;
  esac | sort -u
}
HL=${HYBRIS_LOAD:-hybris-load}
one() { # 类别 库
  local c=$1 lib=$2 out rc msg res
  out=$(timeout -k 5 "$TMO" "$HL" "$lib" 2>&1); rc=$?
  msg=$(printf '%s\n' "$out" | grep -v '^psl-bionic-compat' | tr '\n\t' '  ' | sed 's/  */ /g' | cut -c1-300)
  case $rc in
    0)   res=OK; msg= ;;
    2)   res=FAIL; msg=$(printf '%s' "$msg" | sed 's/ *LOAD-FAIL: dlopen failed: *$//') ;;
    124|137) res=TIMEOUT ;;
    *)   case $msg in *LOAD-OK*) res=EXIT-CRASH; msg="加载成功，进程退出时崩溃 rc=$rc" ;; *) res=CRASH; msg="rc=$rc $msg" ;; esac ;;
  esac
  printf '%s\t%s\t%s\t%s\n' "$c" "$lib" "$res" "$msg"
}
export -f one; export TMO HL
for c in gpu display camera audio xr radio; do
  for lib in $(cat_libs $c); do printf '%s %s\n' "$c" "$lib"; done
done | xargs -P "${SCAN_JOBS:-1}" -L1 bash -c 'one "$0" "$1"' | sort > "$OUT"
# 汇总
awk -F'\t' '{n[$1]++; r[$1","$3]++} END {
  for (c in n) printf "SCAN-SUMMARY %s 总数=%d OK=%d EXIT-CRASH=%d FAIL=%d CRASH=%d TIMEOUT=%d\n", c, n[c], r[c",OK"], r[c",EXIT-CRASH"], r[c",FAIL"], r[c",CRASH"], r[c",TIMEOUT"] }' "$OUT" | sort
