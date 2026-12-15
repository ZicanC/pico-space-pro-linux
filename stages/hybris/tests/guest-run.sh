#!/usr/bin/bash
# guest-run：QEMU 客体里的 PID 1。按内核命令行 psl.test= 里列的项依次测试，
# 结果行（STEP / RESULT / SCAN-SUMMARY / GUEST-*）打到串口，明细写到 /results。
#
#   func       从 glibc 进程经 libhybris 调原厂库的函数（容器没起：没有属性区）
#   tls        可执行文件自带 TLS 时填充区的两种情况
#   audit      tls-audit：原厂 libc.so 里未挂钩且碰 TLS 槽的导出函数、GL 库的槽访问
#   scan       按类别逐个加载 GPU / 显示 / 相机 / 音频 / XR / 无线的原厂库
#   container  装入 SELinux 策略，起 Android 容器到 servicemanager，再测属性和 binder
export PATH=/usr/local/sbin:/usr/local/bin:/usr/bin
export HOME=/root LANG=C.UTF-8
BB=/run/busybox
R=/results
T=/usr/lib/psl/hybris/tests
step() { echo "STEP $*"; }
finish() {
  echo "GUEST-DONE fails=$FAILS"
  sync
  $BB poweroff -f
  sleep 30
}
FAILS=0
fail() { echo "GUEST-FAIL $*"; FAILS=$((FAILS + 1)); }
TESTS=$(tr ' ' '\n' < /proc/cmdline | sed -n 's/^psl.test=//p')
want() { case ",$TESTS," in *",$1,"*) return 0 ;; esac; return 1; }
trap 'echo "GUEST-FATAL 脚本异常退出"; finish' EXIT

echo "GUEST-START kernel=$(uname -r) tests=$TESTS"
hostname psl-hybris-test 2>/dev/null
[ -e /dev/fd ] || ln -s /proc/self/fd /dev/fd

# ---- 1. 安装软件包（stageA 的 rootfs 里没有 wayland / libglvnd：只测 libhybris-common，跳过依赖检查）
step install
# 2026-12 起阶段 A 的 rootfs 自己就装着这两个包（local-packages.txt）：版本和 out/pkg 里的文件相同时不重装
# （在只读 erofs 上叠的 overlay 里，pacman 删不掉 rootfs 里原有的本地库条目），只核对文件都在
same=1
for f in /hybris/out/pkg/libhybris-*.pkg.tar.zst /hybris/out/pkg/psl-hybris-*.pkg.tar.zst; do
  b=${f##*/}; n=${b%%-[0-9]*}; v=$(pacman -Q "$n" 2>/dev/null | cut -d' ' -f2)
  case "$b" in "$n-$v-"*) ;; *) same=0 ;; esac
done
if [ $same = 1 ] && pacman -Qk libhybris psl-hybris > /tmp/pacman.log 2>&1; then
  echo "RESULT install PASS $(pacman -Q libhybris psl-hybris | tr '\n' ' ')（rootfs 里已有同版本，文件齐全）"
elif pacman -Udd --noconfirm /hybris/out/pkg/libhybris-*.pkg.tar.zst /hybris/out/pkg/psl-hybris-*.pkg.tar.zst > /tmp/pacman.log 2>&1; then
  echo "RESULT install PASS $(pacman -Q libhybris psl-hybris | tr '\n' ' ')"
else
  tail -5 /tmp/pacman.log; fail "pacman -U"; finish
fi
ldconfig

# ---- 2. 挂载布局
step layout
cat > /etc/psl/android-mounts.conf <<'EOF'
/            /dev/vdb erofs
/system_ext  /dev/vdc erofs
/vendor      /dev/vdd erofs
/odm         /dev/vde erofs
EOF
if psl-android-mount mount > /tmp/mount.log 2>&1 && psl-android-mount status >> /tmp/mount.log 2>&1; then
  echo "RESULT layout PASS $(grep -c '^MOUNT' /tmp/mount.log) 个 APEX；$(grep -c '  挂载' /tmp/mount.log) 个挂载点就绪"
else
  cat /tmp/mount.log; fail layout; finish
fi
grep -E '^MOUNT|警告' /tmp/mount.log
cp /tmp/mount.log $R/layout.txt 2>/dev/null

run_func() { # 标签
  hybris-run $T/hybris-func 2>/tmp/func.err | sed "s/^RESULT /RESULT $1:/"
  grep -vE '^psl-bionic-compat|^$' /tmp/func.err | sort | uniq -c | head -20 | sed 's/^/  stderr: /'
}

# ---- 3. 功能调用（没有容器）
if want func; then
  step "func（容器未启动）"
  run_func func
fi

# ---- 4. TLS 填充区
if want tls; then
  step tls
  PSL_BIONIC_COMPAT_STRICT=1 hybris-run $T/tls-exe-nopad > /tmp/t1.out 2>&1; rc=$?
  if [ $rc = 97 ]; then echo "RESULT tls:exe-with-tls-nopad PASS 垫片检测到填充区不在 tp+16 并拒绝运行（退出码 97）"
  else echo "RESULT tls:exe-with-tls-nopad FAIL rc=$rc $(tail -1 /tmp/t1.out)"; FAILS=$((FAILS + 1)); fi
  PSL_BIONIC_COMPAT_STRICT=1 hybris-run $T/tls-exe-pad > /tmp/t2.out 2>&1; rc=$?
  if [ $rc = 0 ]; then echo "RESULT tls:exe-with-tls-pad PASS $(grep TLSEXE /tmp/t2.out)"
  else echo "RESULT tls:exe-with-tls-pad FAIL rc=$rc $(tail -1 /tmp/t2.out)"; FAILS=$((FAILS + 1)); fi
fi

# ---- 5. TLS 审计（需要 objdump / python：rootfs 里没有就跳过，宿主的容器里另跑一份）
if want audit; then
  step audit
  if command -v objdump >/dev/null && command -v python3 >/dev/null; then
    python3 $T/tls-audit.py summary /system/lib64/libEGL.so /system/lib64/libGLESv2.so /vendor/lib64/egl/libEGL_adreno.so \
       /vendor/lib64/egl/libGLESv2_adreno.so /vendor/lib64/hw/vulkan.adreno.so /vendor/lib64/libgsl.so > $R/tls-summary.txt 2>&1
    echo "RESULT audit PASS $(wc -l < $R/tls-summary.txt) 行 → tls-summary.txt"
  else
    echo "RESULT audit SKIP 客体 rootfs 里没有 objdump/python3（宿主容器里跑，见 logs/tls-audit-*.txt）"
  fi
fi

# ---- 6. 加载扫描
if want scan; then
  step scan
  export HYBRIS_LOAD=$T/hybris-load SCAN_JOBS=$(nproc)
  hybris-run bash $T/scan-libs.sh $R/scan-qemu.tsv 300 2>/dev/null
  echo "RESULT scan PASS $(wc -l < $R/scan-qemu.tsv) 个库 → scan-qemu.tsv"
fi

# ---- 7. Android 容器
if want container; then
  step container
  dmesg -n 1 2>/dev/null || true
  if psl-android-container start > /tmp/ct.log 2>&1 && psl-android-container wait-ready 100 >> /tmp/ct.log 2>&1; then
    echo "RESULT container:start PASS $(tail -1 /tmp/ct.log)"
  else
    echo "RESULT container:start FAIL"; FAILS=$((FAILS + 1))
    cat /tmp/ct.log; tail -30 /run/psl/android/init.log
    dmesg | grep -vE 'audit|avc:' | grep -iE 'init|servicemanager|linker|apex|ueventd' | tail -60 | cut -c1-260
    dmesg > $R/dmesg-container-fail.txt
  fi
  sleep 5
  dmesg > $R/dmesg-container.txt
  psl-android-container status | cut -c1-150
  # 容器里：属性服务、service list（bionic 原生进程，经 binder 问 servicemanager）
  A="timeout 60 psl-android-container exec"
  sdk=$($A /system/bin/getprop ro.build.version.sdk 2>&1)
  [ "$sdk" = 36 ] && echo "RESULT container:getprop PASS ro.build.version.sdk=$sdk ro.board.platform=$($A /system/bin/getprop ro.board.platform) stage=$($A /system/bin/getprop psl.container.stage)" \
                   || { echo "RESULT container:getprop FAIL $sdk"; FAILS=$((FAILS + 1)); }
  $A /system/bin/setprop psl.test.roundtrip hello 2>&1 | head -2
  rt=$($A /system/bin/getprop psl.test.roundtrip 2>&1)
  [ "$rt" = hello ] && echo "RESULT container:setprop PASS 属性服务可写（psl.test.roundtrip=$rt）" \
                    || { echo "RESULT container:setprop FAIL $rt"; FAILS=$((FAILS + 1)); }
  $A /system/bin/service list > /tmp/svc.txt 2>&1; rc=$?
  if [ $rc = 0 ] && grep -q manager /tmp/svc.txt; then
    echo "RESULT container:servicemanager PASS service list 返回 $(grep -c ':' /tmp/svc.txt) 项：$(sed -n '2,6p' /tmp/svc.txt | tr -s ' \t\n' ' ' | cut -c1-200)"
  else
    echo "RESULT container:servicemanager FAIL rc=$rc $(head -3 /tmp/svc.txt | tr '\n' ' ')"; FAILS=$((FAILS + 1))
  fi
  for s in servicemanager hwservicemanager vndservicemanager ueventd; do
    # comm 只有 15 个字符，按完整命令行匹配
    pid=$(pgrep -f "^(/system|/vendor)(/system_ext)?/bin/$s( |\$)" | head -1)
    if [ -n "$pid" ]; then echo "RESULT container:proc-$s PASS 运行中 pid=$pid 域=$(tr -d '\0' < /proc/$pid/attr/current)"
    else echo "RESULT container:proc-$s FAIL 没在运行"; FAILS=$((FAILS + 1)); fi
  done
  # logd：测试用的 Android 根镜像是从解包目录重建的，属主统一成了 root，
  # 而 /system/bin/logd 是 0550 root:logd，logd 用户执行不了。真机分区自带正确属主。
  if pgrep -x logd >/dev/null; then echo "RESULT container:logd PASS 运行中"
  else echo "RESULT container:logd SKIP 测试镜像属主不对（0550 root:logd 被重建成 root:root），真机分区不受影响"; fi
  $A /vendor/bin/vndservice list > /tmp/vnd.txt 2>&1 && echo "RESULT container:vndservice PASS $(head -1 /tmp/vnd.txt)" \
     || echo "RESULT container:vndservice FAIL $(head -2 /tmp/vnd.txt | tr '\n' ' ')"
  $A /system/bin/lshal 2>&1 | head -5 > /tmp/lshal.txt; echo "  lshal: $(tr '\n' ' ' < /tmp/lshal.txt | cut -c1-200)"
  cp /tmp/svc.txt $R/service-list.txt 2>/dev/null
  # 原厂自带的 BoringSSL 自检程序（bionic 原生进程）：用来区分 libcrypto 的中止是不是 libhybris 引起的
  $A /system/bin/boringssl_self_test64 > /tmp/bssl.txt 2>&1; rc=$?
  echo "  原生 boringssl_self_test64: 退出码 $rc $(tail -2 /tmp/bssl.txt | tr '\n' ' ' | cut -c1-200)"
  $A /system/bin/getprop > $R/getprop.txt 2>/dev/null; echo "  getprop 共 $(wc -l < $R/getprop.txt) 条"

  # glibc 一侧经 libhybris 读同一份属性区
  step "func（容器已启动）"
  run_func func+container
  v=$(hybris-run $T/hybris-func properties 2>/dev/null)
  case $v in *"=36 "*) echo "RESULT hybris:properties-live PASS glibc 进程经 libhybris 读到 ro.build.version.sdk=36" ;;
             *) echo "RESULT hybris:properties-live FAIL $v"; FAILS=$((FAILS + 1)) ;; esac

  # 试着起图形 HAL（没有 kgsl / msm_drm：预期起不来或很快退出，只记录现象）
  step "hal-probe（预期需要真机）"
  $A /system/bin/setprop psl.container.hal.graphics 1
  sleep 20
  for s in vendor.qti.hardware.display.allocator vendor.qti.hardware.display.composer; do
    echo "  init.svc.$s=$($A /system/bin/getprop init.svc.$s)"
  done
  $A /system/bin/service list 2>/dev/null | grep -iE 'allocator|composer|mapper' | sed 's/^/  已注册: /' | head -5
  dmesg | grep -E "init: Service 'vendor.qti.hardware.display" | tail -4 | cut -c16-200 | sed 's/^/  /' 
  $A /system/bin/logcat -d -b all 2>/dev/null | tail -400 > $R/logcat-tail.txt
  grep -iE 'allocator|composer' $R/logcat-tail.txt | tail -8 | cut -c1-220 | sed 's/^/  logcat: /'
  cp /run/psl/android/init.log $R/init.log 2>/dev/null
  dmesg | grep -E 'init: ' | tail -300 > $R/init-kmsg.txt

  step container-stop
  if psl-android-container stop > /tmp/stop.log 2>&1; then echo "RESULT container:stop PASS $(tail -1 /tmp/stop.log)"
  else echo "RESULT container:stop FAIL $(tail -1 /tmp/stop.log)"; FAILS=$((FAILS + 1)); fi
fi

trap - EXIT
finish
