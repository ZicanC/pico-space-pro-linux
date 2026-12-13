#!/usr/bin/env bash
# A3 验证：在 arm64 容器里对 rootfs 镜像做 chroot 检查、pacman 联网检查和 systemd-nspawn 启动。
# 后端（env.sh）：默认 Builder VM（builder/job.sh alarm：引导 tarball 解开的目录代替 psl-alarm-host 容器，
# 产物目录复制到虚拟机的缓存盘上挂进去；要挂 erofs 的两项在阶段 A 测试内核的设备虚拟机里跑，见下），
# PSL_BUILD_BACKEND=docker 用容器；verify.sh 相同。需要先有测试内核（kernel-test/build-test-kernel.sh）。
source "$(dirname "$0")/../env.sh"
if [ "$PSL_BUILD_BACKEND" = builder ]; then
  # 1) 容器部分：/out 是 out/rootfs 复制到虚拟机缓存盘上的可写副本（9p 上的文件做 loop 设备读出来不对）；nspawn 用私有网络
  #    （容器和虚拟机共用网络命名空间）；要挂 erofs 的两项（Builder VM 的内核没有 EROFS）改成打一个设备虚拟机启动包
  ST=$OUT_DIR/.verify-rootfs; rm -rf "$ST"; T=$(mktemp -d)
  vjob --name stagea-verify-rootfs alarm -v "$(wrel "$STAGEA_DIR/rootfs"):/src:ro" --copy "$(wrel "$OUT_DIR/rootfs"):/out" \
    -v "$(wrel "$OUT_DIR/test-kernel"):/kern:ro" --out /xout -e PSL_NSPAWN_NET=--private-network -e PSL_VERIFY_EROFS_DIR=/xout/erofsvm \
    -- /src/in-container/verify.sh 2>&1 | tee "$T/c.log" || true   # 结果从 c.log 里读
  vfetch stagea-verify-rootfs "$ST"
  [ ! -f "$ST/nspawn-boot.log" ] || cp "$ST/nspawn-boot.log" "$OUT_DIR/rootfs/nspawn-boot.log"
  # 2) 设备虚拟机：阶段 A 的测试内核（EROFS、loop、ext4 都编进了内核），Mac 上的原生 QEMU。vda = 被测 ext4（snapshot=on），
  #    vdb = 被测 erofs（只读），vdc = ctl 盘；同一个 updtest、同一条逐文件比较（in-container/erofs-vm-check.sh）
  for d in /opt/homebrew/opt/coreutils/libexec/gnubin /usr/local/opt/coreutils/libexec/gnubin; do [ -d $d ] && PATH=$d:$PATH; done
  case "${PSL_QEMU_ACCEL:-hvf}" in hvf) MACH=(-M virt,gic-version=3 -cpu host -accel hvf) ;; *) MACH=(-M virt -cpu max -accel tcg,thread=multi) ;; esac
  E=$ST/erofsvm; mkdir -p "$LOG_DIR"
  if [ -s "$E/initrd.cpio" ] && [ -s "$E/ctl.img" ]; then
    echo "== 设备虚拟机：$(head -1 "$OUT_DIR/test-kernel/kernelrelease") 测试内核，QEMU $(qemu-system-aarch64 --version | head -1 | awk '{print $4}')（${PSL_QEMU_ACCEL:-hvf}）"
    timeout 900 qemu-system-aarch64 "${MACH[@]}" -smp 4 -m 2048 -display none -serial stdio -monitor none -nic none -no-reboot \
      -kernel "$OUT_DIR/test-kernel/Image" -initrd "$E/initrd.cpio" -append "console=ttyAMA0 panic=-1" \
      -drive "file=$OUT_DIR/rootfs/psl-rootfs-aarch64.ext4,format=raw,if=none,snapshot=on,id=d0" -device virtio-blk-pci,drive=d0,romfile= \
      -drive "file=$OUT_DIR/rootfs/psl-rootfs-aarch64.erofs,format=raw,if=none,readonly=on,id=d1" -device virtio-blk-pci,drive=d1,romfile= \
      -drive "file=$E/ctl.img,format=raw,if=none,readonly=on,id=d2" -device virtio-blk-pci,drive=d2,romfile= \
      < /dev/null 2>&1 | tr -d '\r' > "$LOG_DIR/verify-rootfs-erofsvm.log" || true
    grep -aE "^(PASS|FAIL|    |== )" "$LOG_DIR/verify-rootfs-erofsvm.log" | tee "$T/v.log" || true
  else
    echo "FAIL: 没有设备虚拟机启动包（容器部分没跑完）" | tee "$T/v.log"
  fi
  # 3) 合计：容器里跑的 + 设备虚拟机里跑的；被推迟的两项必须在设备虚拟机里各出现一次
  p1=$(sed -n 's/^== 结果: PASS=\([0-9]*\).*/\1/p' "$T/c.log"); f1=$(sed -n 's/^== 结果: PASS=[0-9]* FAIL=\([0-9]*\).*/\1/p' "$T/c.log")
  dn=$(sed -n 's/^== 结果: .*DEFER=\([0-9]*\).*/\1/p' "$T/c.log")
  p2=$(grep -c '^PASS: ' "$T/v.log" || true); f2=$(grep -c '^FAIL: ' "$T/v.log" || true)
  [ "$((p2 + f2))" = "${dn:-x}" ] || { echo "FAIL: 推迟到设备虚拟机的 ${dn:-?} 项，只得到 $((p2 + f2)) 个结果"; f2=$((f2 + 1)); }
  rm -rf "$T"
  [ "${f1:-1}" != 0 ] || [ "$f2" != 0 ] || rm -rf "$ST"     # 失败时留着启动包和作业输出，方便查
  echo "== 合计（容器 + 设备虚拟机）: PASS=$(( ${p1:-0} + p2 )) FAIL=$(( ${f1:-1} + f2 ))"
  [ "${f1:-1}" = 0 ] && [ "$f2" = 0 ]
  exit $?
fi
HOST_IMG=$("$STAGEA_DIR/rootfs/fetch-bootstrap.sh" 2>/dev/null | tail -1)
"${DOCKER[@]}" run --rm --privileged --platform "$DOCKER_PLATFORM" \
  -v "$STAGEA_DIR/rootfs:/src:ro" -v "$OUT_DIR/rootfs:/out" "$HOST_IMG" /src/in-container/verify.sh
