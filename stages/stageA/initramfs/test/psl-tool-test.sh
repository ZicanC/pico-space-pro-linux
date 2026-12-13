#!/usr/bin/env bash
# psl-tool 单元测试（需要先构建 rootfs 和 initramfs）：在 PSL rootfs 的可写副本里 chroot 运行，日志写 logs/psl-tool-test.log
# 后端（env.sh）：默认 Builder VM（builder/job.sh alarm；veritymap 的 6 项设备测试要挂 erofs，Builder VM 的内核没有 EROFS，
# 改在阶段 A 测试内核的设备虚拟机里跑，需要先有测试内核），PSL_BUILD_BACKEND=docker 用 psl-alarm-host 容器；脚本相同。
source "$(dirname "$0")/../../env.sh"
INNER='
    cp --sparse=always /h/rootfs/psl-rootfs-aarch64.ext4 /tmp/tools.ext4
    P=/psl; mkdir -p $P; mount -o loop /tmp/tools.ext4 $P
    for d in src initramfs; do mkdir -p $P/$d; mount --bind /h/$d $P/$d; done
    mount -t proc proc $P/proc; mount -t sysfs sys $P/sys; mount --rbind /dev $P/dev; mount -t tmpfs t $P/tmp
    [ -z "${PSL_VDT_DIR:-}" ] || { mkdir -p $P/xout; mount --bind /xout $P/xout; }
    chroot $P /src/in-container/psl-tool-test.sh
    [ -z "${PSL_VDT_DIR:-}" ] || { umount $P/xout; bash /h/rsrc/in-container/erofs-vm-pack.sh $PSL_VDT_DIR $P /kern /h/src/in-container/verity-vm-check.sh; }
  '
if [ "$PSL_BUILD_BACKEND" = builder ]; then
  # 1) 容器部分（26 项，和 Docker 一样）；veritymap 的 6 项设备测试要挂 erofs（Builder VM 的内核没有 EROFS），
  #    容器里只把输入（v.erofs、v.env、psl-tool、verity-dev-tests.sh）放到 /xout/vdt，再打一个设备虚拟机启动包
  ST=$OUT_DIR/.psl-tool-test; rm -rf "$ST"; L=$LOG_DIR/psl-tool-test.log
  vjob --name stagea-psl-tool-test alarm -v "$(wrel "$STAGEA_DIR/initramfs/test"):/h/src:ro" \
    -v "$(wrel "$OUT_DIR/initramfs"):/h/initramfs:ro" -v "$(wrel "$OUT_DIR/rootfs"):/h/rootfs:ro" \
    -v "$(wrel "$STAGEA_DIR/rootfs"):/h/rsrc:ro" -v "$(wrel "$OUT_DIR/test-kernel"):/kern:ro" --out /xout -e PSL_VDT_DIR=/xout/vdt \
    -- bash -euc "$INNER" 2>&1 | tee "$L"
  rc=${PIPESTATUS[0]}
  vfetch stagea-psl-tool-test "$ST" 2>/dev/null || true
  # 2) 设备虚拟机：阶段 A 的测试内核（EROFS、dm-verity、loop 都编进了内核），vda = 被测 ext4（snapshot=on），vdb = ctl 盘
  p2=0 f2=1
  if [ "$rc" = 0 ] && [ -s "$ST/vdt/initrd.cpio" ] && [ -s "$ST/vdt/ctl.img" ]; then
    devvm "$LOG_DIR/psl-tool-test-vdtvm.log" "$ST/vdt" "$OUT_DIR/rootfs/psl-rootfs-aarch64.ext4:snap" | tee -a "$L"
    sed -n '/^PSL-EROFSVM start/,/^PSL-EROFSVM end/p' "$LOG_DIR/psl-tool-test-vdtvm.log" | tee -a "$L" > "$ST/v.log"
    p2=$(grep -c '^PASS: ' "$ST/v.log" || true); f2=$(grep -c '^FAIL: ' "$ST/v.log" || true)
    grep -q '^== veritymap 设备测试: PASS=6 FAIL=0$' "$ST/v.log" || { echo "FAIL: veritymap 设备测试没有跑完 6 项" | tee -a "$L"; f2=$((f2 + 1)); }
  else
    echo "FAIL: 没有设备虚拟机启动包（容器部分没跑完）" | tee -a "$L"
  fi
  # 3) 合计
  p1=$(sed -n 's/^== psl-tool 测试: PASS=\([0-9]*\).*/\1/p' "$L"); f1=$(sed -n 's/^== psl-tool 测试: PASS=[0-9]* FAIL=\([0-9]*\).*/\1/p' "$L")
  echo "== 合计（容器 + 设备虚拟机）: PASS=$(( ${p1:-0} + p2 )) FAIL=$(( ${f1:-1} + f2 ))" | tee -a "$L"
  [ "$rc" = 0 ] && [ "$f2" = 0 ] || exit 1
  rm -rf "$ST"; exit 0
fi
HOST_IMG=$("$STAGEA_DIR/rootfs/fetch-bootstrap.sh" 2>/dev/null | tail -1)
"${DOCKER[@]}" run --rm --privileged --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs/test:/h/src:ro" \
  -v "$OUT_DIR/initramfs:/h/initramfs:ro" -v "$OUT_DIR/rootfs:/h/rootfs:ro" \
  "$HOST_IMG" bash -euc "$INNER" 2>&1 | tee "$LOG_DIR/psl-tool-test.log"
exit "${PIPESTATUS[0]}"
