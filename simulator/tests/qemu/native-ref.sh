#!/bin/sh
# 在 Builder VM 的 SDK 根（psl builder sdk-run --root --privileged）或 psl-sim-tools 容器（--privileged）里执行，要能挂 loop：把客体用的 rootfs 只读挂上（上面叠一层 tmpfs，
# 镜像文件不会被写），chroot 进去，用客体里那个 monado-service（包里的构建）和同样的三个测试程序、同样的参数
# 回放一遍 —— 原生 CPU、null 合成器。它和 QEMU 客体的差别只剩 TCG 和合成器会话，所以是判定 1 的对照。
#   /r/<rootfs>.ext4（只读）  /out/share/sim（程序和录制）  → /out/native/run
set -eu
mkdir -p /mnt/ro /mnt/up /mnt/root /out/native
mount -o loop,ro,noload "/r/$1" /mnt/ro
mount -t tmpfs tmpfs /mnt/up; mkdir /mnt/up/u /mnt/up/w
mount -t overlay overlay -o lowerdir=/mnt/ro,upperdir=/mnt/up/u,workdir=/mnt/up/w /mnt/root
# 可选：把一份新构建的 monado-pico 包叠上去（/pkg/root，run-vivian.sh 给）；写进的是 tmpfs 那一层
[ ! -d /pkg/root ] || { cp -a /pkg/root/. /mnt/root/; echo "native-ref: monado-pico overlaid from /pkg ($(cat /pkg/pkg.txt 2>/dev/null))"; }
mkdir -p /mnt/root/sim /mnt/root/out; mount --bind /out/share/sim /mnt/root/sim; mount --bind /out/native /mnt/root/out
mount -t proc proc /mnt/root/proc; mount -t tmpfs tmpfs /mnt/root/tmp; mount --bind /dev /mnt/root/dev
cat > /mnt/root/tmp/go.sh <<'E'
set -u
. /sim/plan.env
{ readelf -p .comment /usr/bin/monado-service | grep GCC; /usr/lib/libc.so.6 | head -1; sha256sum /usr/bin/monado-service | cut -c1-16; } > /out/userland.txt 2>&1
D=/tmp/ref; RUN=/out/run; rm -rf $RUN; mkdir -p $D/sim $D/xdg $RUN; chmod 700 $D/xdg
COPRO_SIM_REPLAY=/sim/rec/replay.bin /sim/bin/copro-sim $D/sim $D/transcript & SIMPID=$!
for _ in $(seq 100); do [ -e $D/sim/ready ] && break; sleep 0.05; done
mkfifo $D/stdin
(env XDG_RUNTIME_DIR=$D/xdg XRT_COMPOSITOR_NULL=1 PICO_SWAN_ENABLE=1 PICO_SWAN_SOURCE=sim PICO_SWAN_SIM_CLOCK=frame \
   PICO_SWAN_IMU=1 PICO_SWAN_SIM_LOG_DIR=$RUN COPRO_SIM_DIR=$D/sim PICO_COPRO_SYSFS=$D/sim/sysfs/ \
   LD_PRELOAD=/sim/bin/shim.so /usr/bin/monado-service < $D/stdin > /out/service.log 2>&1) &
exec 9> $D/stdin
for _ in $(seq 200); do [ -S $D/xdg/pico_swan_simclock ] && [ -S $D/xdg/monado_comp_ipc ] && break; sleep 0.05; done
# 这里也经 OpenXR loader 找运行时，和客体里一样
XDG_RUNTIME_DIR=$D/xdg /sim/bin/psl-room-app --room /sim/rec/room.json --out $RUN --render --eye-size "$EYE_SIZE" \
   --shot-frames "$SHOT_FRAMES,$HOLD_FRAMES" > /out/app.log 2>&1
rc=$?
echo >&9; for _ in $(seq 50); do pgrep -x monado-service > /dev/null || break; sleep 0.1; done
kill $SIMPID 2> /dev/null
grep "^psl-room-app" /out/app.log | tail -2; cat /out/userland.txt
exit $rc
E
chroot /mnt/root /bin/bash /tmp/go.sh
