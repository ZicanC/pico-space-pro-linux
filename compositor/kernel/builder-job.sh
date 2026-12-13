#!/bin/bash
# 合成器测试内核在 Builder VM 里的构建作业（M5.8）。由 build-kernel.sh 经 psl builder job 运行，不要直接运行。
# 照 docker run 摆好同样的挂载点（stageA/builder/vrun.sh：每次一个新的挂载命名空间），原样运行 in-container-build.sh；
# 工具链是 Builder VM 自己的（Arch Linux ARM 的 GCC 16），构建树在缓存盘 /var/cache/psl/build/compositor-kbuild
# （相当于 docker 卷 psl-compositor-kbuild）。
set -euo pipefail
: "${PSL_OUT:?由 psl builder job 运行}"
S=/psl/src
trap 'sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true' EXIT   # 删掉的块还给宿主（缓存盘是稀疏文件）
KB=/var/cache/psl/build/compositor-kbuild
mkdir -p "$KB"
STAGEAOUT=$S/stageA/out/test-kernel; [ -d "$STAGEAOUT" ] || STAGEAOUT=$(mktemp -d)
echo "[compositor-kernel] $(gcc --version | head -n1)，$(nproc) CPU，构建树 $KB" >&2
bash "$S/stageA/builder/vrun.sh" -v "$S/compositor/kernel:/src:ro" -v "$S/stageA/kernel-test:/stagea:ro" \
  -v "$S/stageA/cache/kernel:/tar:ro" -v "$STAGEAOUT:/stageaout:ro" -v "$KB:/build" -v "$PSL_OUT:/out" \
  -e JOBS="${JOBS:-$(nproc)}" -- bash /src/in-container-build.sh
{ echo "builder_kernel=$(uname -r)"; gcc --version | head -n1; ld --version | head -n1; } > "$PSL_OUT/toolchain.txt"
