#!/bin/bash
# 在 Vivian 后端的客体里运行（root，compositor 测试 rootfs 的 chroot，没有 systemd；由 tests/qemu/vivian/init 调用）。
# 后端是 QEMU 里的 Vivian 模型（-device vivian-ep,sim-replay=…），Monado 的 pico_swan 驱动经真正的内核驱动
# （/dev/literpc*、/dev/lq、/dev/copro_sensor）读它，没有垫片，没有 copro-sim。null 合成器。
# monado-service 是共享目录里 pkgroot/ 那一份（带当前驱动补丁的包），叠在 rootfs 快照上。
# 内核命令行 psl.sim=<运行名>:<PICO_SWAN_SOURCE>。一个 QEMU 进程只放一遍录制，所以每次启动只跑一次。
set -u
SHARE=/run/share; SIM=$SHARE/sim; RES=$SHARE/results; mkdir -p "$RES"
arg=$(sed -n 's/.*\bpsl\.sim=\([^ ]*\).*/\1/p' /proc/cmdline); NAME=${arg%%:*}; SRC=${arg#*:}
say() { echo "PSL-SIM $*"; }
. "$SIM/plan.env"
say "start $NAME source=$SRC kernel=$(uname -r)"
D=/tmp/v; RUN=/tmp/run; mkdir -p $D/xdg $RUN /opt/psl-sim; chmod 700 $D/xdg
cp "$SIM/bin/psl-room-app" /opt/psl-sim/; chmod 755 /opt/psl-sim/psl-room-app
ls -l /dev/lq /dev/literpc_ctrl0 /dev/copro_sensor 2>&1 | sed 's/^/PSL-SIM dev: /'
# The monado-pico package built from the current driver patch (tests/qemu/build-monado-pkg.sh),
# laid over the root file system snapshot.
if [ -d "$SHARE/pkgroot" ]; then cp -a "$SHARE/pkgroot/." /; ldconfig 2>/dev/null; fi
say "monado-service $(sha256sum /usr/bin/monado-service | cut -c1-16)"
EXTRA=""
mkfifo $D/stdin
(env XDG_RUNTIME_DIR=$D/xdg XRT_COMPOSITOR_NULL=1 PICO_SWAN_SOURCE="$SRC" PICO_SWAN_ENABLE=1 PICO_SWAN_SIM_CLOCK=frame \
   PICO_SWAN_IMU=1 PICO_SWAN_SIM_LOG_DIR=$RUN $EXTRA /usr/bin/monado-service < $D/stdin > "$RES/service-$NAME.log" 2>&1) &
exec 9> $D/stdin
i=0; while [ $i -lt 600 ] && pgrep -x monado-service > /dev/null && ! { [ -S $D/xdg/pico_swan_simclock ] && [ -S $D/xdg/monado_comp_ipc ]; }; do sleep 1; i=$((i+1)); done
say "monado sockets after ${i}s: $(ls $D/xdg | tr '\n' ' ')"
XDG_RUNTIME_DIR=$D/xdg /opt/psl-sim/psl-room-app --room "$SIM/rec/room.json" --out $RUN --render --eye-size "$EYE_SIZE" \
   --shot-frames "$SHOT_FRAMES,$HOLD_FRAMES" > "$RES/app-$NAME.log" 2>&1
say "app $NAME rc=$?"
echo >&9; i=0; while [ $i -lt 120 ] && pgrep -x monado-service > /dev/null; do sleep 1; i=$((i+1)); done
grep -E "^psl-room-app" "$RES/app-$NAME.log" | tail -3 | sed 's/^/PSL-SIM /'
grep -E "pico_swan|ERROR" "$RES/service-$NAME.log" | head -12 | cut -c1-240 | sed 's/^/PSL-SIM svc: /'
mkdir -p "$RES/runs"; rm -rf "$RES/runs/$NAME"; cp -R $RUN "$RES/runs/$NAME"
dmesg | grep -iE "oops|panic|BUG|literpc|litequeue|copro" | tail -20 > "$RES/dmesg-$NAME.txt"
say "end $NAME"
