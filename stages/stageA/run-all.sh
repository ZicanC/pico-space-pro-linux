#!/usr/bin/env bash
# 阶段 A 全链路验证：rootfs 构建两次比对 → 容器验证 → initramfs（含 SHA-256 与 ash 自检）→ psl-tool 单元测试
# → QEMU 素材 → 全部 QEMU 场景（含 A/B 更新、回退）→（有原厂提取物时）交给真实原厂 init → 产物完好性。日志写 logs/，总结写 logs/run-all.summary。
# 需要先有测试内核（kernel-test/build-test-kernel.sh）。约 40~70 分钟。
cd "$(dirname "$0")" || exit 1
source ./env.sh
set +e   # env.sh 打开了 errexit：这里要在某一步失败后照样记下退出码、写出总结（构建步骤失败时显式退出）
T=$(mktemp -d)
step() { echo "[run-all $(date +%H:%M:%S)] $*"; }
step "rootfs 构建 A";  rootfs/build-rootfs.sh > logs/rootfs-build-A.log 2>&1 || { echo "rootfs 构建 A 失败"; exit 1; }
cp out/rootfs/tree.sha256 "$T/tree"; grep psl-rootfs out/rootfs/SHA256SUMS > "$T/img"
# 回归（镜像不再被原地改写）：记下构建 A 发布的两个镜像的 inode 和修改时间。构建 B 的内容相同，所以这两个文件必须原封不动
# （同一个 inode、同一个 mtime）——以前每次构建都会把它们截断重写
imgstat() { stat -f '%i %m' out/rootfs/psl-rootfs-aarch64.ext4 out/rootfs/psl-rootfs-aarch64.erofs 2>/dev/null || stat -c '%i %Y' out/rootfs/psl-rootfs-aarch64.ext4 out/rootfs/psl-rootfs-aarch64.erofs; }
imgstat > "$T/stat"
step "rootfs 构建 B";  rootfs/build-rootfs.sh > logs/rootfs-build-B.log 2>&1 || { echo "rootfs 构建 B 失败"; exit 1; }
{ cmp -s "$T/tree" out/rootfs/tree.sha256 && echo TREE-SAME || echo TREE-DIFF; cat "$T/img"; grep psl-rootfs out/rootfs/SHA256SUMS
  [ "$(cat "$T/stat")" = "$(imgstat)" ] && echo "IMAGES-UNTOUCHED（内容相同的重建没有动已发布的镜像：inode、mtime 不变）" || echo "IMAGES-REWRITTEN（内容相同的重建改动了已发布的镜像）"
} > logs/rootfs-repro.log
step "rootfs 验证";    rootfs/verify-rootfs.sh > logs/verify-rootfs.log 2>&1; echo "EXIT=$?" >> logs/verify-rootfs.log
step "initramfs";      initramfs/build-initramfs.sh > logs/initramfs-build.log 2>&1 || { echo "initramfs 构建失败"; exit 1; }
step "psl-tool 单元测试"; initramfs/test/psl-tool-test.sh > /dev/null 2>&1; echo "EXIT=$?" >> logs/psl-tool-test.log
step "QEMU 素材";      initramfs/test/make-assets.sh > logs/qemu-assets.log 2>&1 || { echo "QEMU 素材失败"; exit 1; }
step "QEMU 场景";      initramfs/test/run-tests.sh > logs/qemu-all.log 2>&1; echo "EXIT=$?" >> logs/qemu-all.log
if [ -f "$OUT_DIR/local-only/init_boot-ramdisk.psl+stock.cpio.lz4" ]; then
  step "交给原厂 init（仅本地）"; mkdir -p logs/local-only
  initramfs/test/local-stock-handoff.sh > logs/local-only/local-stock-handoff.log 2>&1; echo "EXIT=$?" >> logs/local-only/local-stock-handoff.log
fi
# 回归（使用之后输出不变）：验证、素材、全部 QEMU 场景都跑完之后，镜像仍和 SHA256SUMS 一致、仍是构建 B 之后的那两个文件
step "产物完好性"
{ (cd out/rootfs && shasum -a 256 -c SHA256SUMS 2>&1); [ "$(cat "$T/stat")" = "$(imgstat)" ] && echo "OUTPUT-INTACT（全部测试跑完后镜像没有被改动）" || echo "OUTPUT-CHANGED"; } > logs/rootfs-output-intact.log
rm -rf "$T"
{
  echo "== rootfs 可复现";   cat logs/rootfs-repro.log
  echo "== rootfs 验证";     grep -E "^(FAIL|==)|EXIT" logs/verify-rootfs.log
  echo "== initramfs";       grep -E "selftest|ash 单元测试:|PSL ramdisk|余量" logs/initramfs-build.log
  echo "== psl-tool";        grep -E "^(FAIL|==)|EXIT" logs/psl-tool-test.log
  echo "== QEMU";            grep -E "^(PASS|FAIL)|QEMU 结果" logs/qemu-all.log
  [ -f logs/local-only/local-stock-handoff.log ] && { echo "== 原厂 init 交接"; grep -E "^(PASS|FAIL)" logs/local-only/local-stock-handoff.log; }
  echo "== 产物完好性";    cat logs/rootfs-output-intact.log
} | tee logs/run-all.summary
