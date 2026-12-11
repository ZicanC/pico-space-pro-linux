#!/bin/bash
# run.sh - executed inside the arm64 Debian container (see ../README in difftest).
#   /src  pico-copro sources (ro)   /r  SpaceOS chroot (system, vendor, apex mounted ro)
#   /out  results (rw)
set -eu
RT=/r/apex/com.android.runtime/lib64/bionic
BCFLAGS="--target=aarch64-linux-android30 -DTARGET_BIONIC -O2 -nostdinc -ffreestanding -fno-stack-protector -fPIC -fuse-ld=lld -nostdlib"
GCFLAGS="-DTARGET_GLIBC -O2 -nostdinc -ffreestanding -fno-stack-protector -fPIC"

echo "== build"
mkdir -p /build && cp -r /src/. /build/ && cd /build
make -s clean && make -s libpicocopro.so CC=gcc
cd difftest
gcc -O2 -Wall -Wextra -o copro-sim sim.c
clang $GCFLAGS -shared -o shim_glibc.so shim.c -ldl
clang $GCFLAGS -o driver_glibc driver.c -ldl
clang $BCFLAGS -shared -o shim_bionic.so shim.c $RT/libc.so $RT/libdl.so
clang $BCFLAGS -pie -fPIE -Wl,--dynamic-linker=/system/bin/linker64 -Wl,-z,now \
      -o driver_bionic driver.c crt_bionic.c $RT/libc.so $RT/libdl.so

echo "== chroot setup"
mkdir -p /r/dev /r/proc /r/data /r/linkerconfig /r/sys/class/literpc /r/sim-vendor /sim-vendor /sim-mine /data /opt
mountpoint -q /r/dev || mount --bind /dev /r/dev
mountpoint -q /r/proc || mount -t proc proc /r/proc
mountpoint -q /r/sim-vendor || mount --bind /sim-vendor /r/sim-vendor
mountpoint -q /r/sys/class/literpc || mount --bind /sim-vendor/sysfs /r/sys/class/literpc 2>/dev/null || true
cp driver_bionic /r/data/copro-driver && cp shim_bionic.so /r/data/shim.so
cp driver_glibc /data/copro-driver && cp shim_glibc.so /opt/shim.so && cp ../libpicocopro.so /opt/

run_side() {   # name simdir command...
    local name=$1 dir=$2; shift 2
    ./copro-sim "$dir" "/out/$name.transcript" & local pid=$!
    for _ in $(seq 100); do [ -e "$dir/ready" ] && break; sleep 0.05; done
    [ "$name" = vendor ] && { mountpoint -q /r/sys/class/literpc || mount --bind "$dir/sysfs" /r/sys/class/literpc; }
    timeout 60 "$@" > "/out/$name.out" 2> "/out/$name.err" || echo "exit=$?" >> "/out/$name.out"
    kill $pid; wait $pid 2>/dev/null || true
}

echo "== vendor run"
run_side vendor /sim-vendor chroot /r /system/bin/env LD_PRELOAD=/data/shim.so COPRO_SIM_DIR=/sim-vendor \
    LD_LIBRARY_PATH=/vendor/lib64:/system/lib64 /data/copro-driver /vendor/lib64/literpc.so /vendor/lib64/lite_queue.so
echo "== pico-copro run"
run_side mine /sim-mine env LD_PRELOAD=/opt/shim.so COPRO_SIM_DIR=/sim-mine PICO_COPRO_SYSFS=/sim-mine/sysfs/ \
    /data/copro-driver /opt/libpicocopro.so /opt/libpicocopro.so

echo "== compare"
for f in out transcript; do
    if diff -u "/out/vendor.$f" "/out/mine.$f" > "/out/diff.$f"; then echo "$f: IDENTICAL"; else echo "$f: DIFFERENT ($(grep -c '^[-+][^-+]' /out/diff.$f) lines)"; fi
done
