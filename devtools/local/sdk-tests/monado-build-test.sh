#!/bin/bash
# 本地 SDK 自测（只在本地用：要构建逆向得来的 pico_swan 驱动和 pico-copro，所以放在 local/ 下，不随公开部分发布）。
# 证明 SDK 里有 Monado v25.1.0 + pico_swan 驱动构建所需的一切（不带 X11/Wayland/GL）。
# 不是 monado-pico 的 PKGBUILD（那是 psl pkg build 的事），只证明 SDK 的包选得对。
# 在一次性 SDK 容器里以 psl 运行；源码只读挂载，复制到容器的 /tmp 里构建，宿主上不留构建产物：
#   /src/monado     = work/monado-pico/monado（只读）
#   /src/pico-copro = work/pico-copro（只读）
#   /work           = devtools/local/sdk-tests
# 例（在 devtools 下）：
#   W=$(cd .. && pwd); python3 -c "import sys; sys.path.insert(0,'.'); from psl import sdk; \
#     sys.exit(sdk.run_in_sdk(['bash','/work/monado-build-test.sh'], workdir='local/sdk-tests', keys=False, \
#     mounts=[('$W/monado-pico/monado','/src/monado','ro'), ('$W/pico-copro','/src/pico-copro','ro')], check=False).returncode)"
set -euo pipefail
log() { printf '[monado-test %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
B=/tmp/mb
J=${PSL_TEST_JOBS:-4}
rm -rf $B && mkdir -p $B/monado $B/pico-copro
(cd /src/monado && tar --exclude=./.git -cf - .) | tar -xf - -C $B/monado
(cd /src/pico-copro && tar -cf - Makefile include src tests) | tar -xf - -C $B/pico-copro
find $B/pico-copro -name '*.o' -delete

log "配置（工具链文件 /opt/psl-sdk/toolchain.cmake；关掉 X11/Wayland/GL/SDL2）"
cmake -S $B/monado -B $B/out -G Ninja \
  -DCMAKE_TOOLCHAIN_FILE=/opt/psl-sdk/toolchain.cmake \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=ON \
  -DXRT_BUILD_DRIVER_PICO_SWAN=ON -DPICO_COPRO_DIR=$B/pico-copro \
  -DXRT_HAVE_OPENGL=OFF -DXRT_HAVE_OPENGL_GLX=OFF -DXRT_HAVE_OPENGLES=OFF -DXRT_HAVE_EGL=OFF \
  -DXRT_HAVE_WAYLAND=OFF -DXRT_HAVE_WAYLAND_DIRECT=OFF -DXRT_HAVE_XCB=OFF -DXRT_HAVE_XLIB=OFF \
  -DXRT_HAVE_XRANDR=OFF -DXRT_HAVE_SDL2=OFF > $B/configure.log 2>&1 || { tail -60 $B/configure.log; exit 1; }
grep -E 'Found (Python3|Vulkan|Eigen3|udev|Systemd|PkgConfig)|Eigen|C compiler identification|CXX compiler identification' \
  $B/configure.log | sed 's/^/  /' | head -20
# Monado 自己的配置摘要（#####----- Config -----##### 之后的各项开关）
sed -n '/----- Config -----/,$p' $B/configure.log | grep -E '#    (VULKAN|OPENGL|OPENGLES|OPENGL_GLX|EGL|WAYLAND|XCB|XLIB|XRANDR|SDL2|SYSTEMD|DBUS|LIBUSB|LIBBSD|HIDAPI|SYSTEM_CJSON|MODULE_COMPOSITOR_MAIN|MODULE_COMPOSITOR_NULL|MODULE_IPC|FEATURE_OPENXR|FEATURE_SERVICE|FEATURE_SERVICE_SYSTEMD|FEATURE_OPENXR_HEADLESS|DRIVER_PICO_SWAN):|pico_swan' \
  | sed 's/^/  /'
grep -E 'CMake (Warning|Error)' -A3 $B/configure.log | head -20 || true

log "编译（ninja -j${J}）"
T0=$(date +%s)
ninja -C $B/out -j$J > $B/build.log 2>&1 || { grep -E 'error|FAILED' -A5 $B/build.log | head -80; exit 1; }
log "编译完成：$(( $(date +%s) - T0 )) 秒，$(grep -c '^\[' $B/build.log) 步，警告 $(grep -c 'warning:' $B/build.log) 条"
grep 'warning:' $B/build.log | sed -E 's|^/tmp/mb/||; s/^/  /' | cut -c1-200 | sort | uniq -c | sort -rn | head -15
ls -la $B/out/src/xrt/targets/openxr/libopenxr_monado.so $B/out/src/xrt/targets/service/monado-service \
       $B/out/tests/tests_pico_swan 2>&1 | sed 's/^/  /'
file $B/out/src/xrt/targets/service/monado-service | sed 's/^/  /'

log "pico_swan 单元测试"
(cd $B/out && ctest --output-on-failure -R pico_swan) | tail -8
log "Monado + pico_swan 在 SDK 里构建通过"
