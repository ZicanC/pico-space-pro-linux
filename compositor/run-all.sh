#!/usr/bin/env bash
# 一条命令重建并重跑 compositor/ 的全部验证。日志在 logs/，汇总在 logs/run-all.summary（末尾 PASS / FAIL）。
#   ./run-all.sh            输入没变的构建步骤跳过（内核、包、rootfs），验证步骤总是重跑
#   ./run-all.sh --force    构建步骤也全部重做
#   ./run-all.sh --relock   先重新解析并下载软件包（要联网；平时不需要）
# 前提（只读引用，本脚本不改它们）：stageA 已构建（out/rootfs、out/initramfs、cache/kernel 的源码包、psl-alarm-host 镜像），
# devtools 的 psl-sdk:latest 镜像和 out/repo/psl 里的 psl-copro-sim 包，monado-pico/monado 工作树，pico-copro。
# 资源：并行度 JOBS（默认 3）；同一时间只起一个重的容器 / 一个 QEMU；每个重步骤前负载高于 MAX_LOAD（默认 14）就等。
# 后端（M5.8，PSL_BUILD_BACKEND）：builder（默认）= 包和 rootfs 在 Builder VM 的 SDK 根里构建（psl builder sdk-run），
# QEMU 场景和检查器直接在 Mac 上运行（Homebrew qemu-system-aarch64，TCG）；docker = 原来的容器路径。判据相同。
source "$(dirname "$0")/env.sh"
FORCE=; RELOCK=0
for a in "$@"; do case "$a" in --force) FORCE=--force;; --relock) RELOCK=1;; *) die "未知参数 $a";; esac; done
SUM="$LOG_DIR/run-all.summary"; : > "$SUM"
T0=$(date +%s); FAILS=0
# step <名字> <日志文件名> <命令…>
step() {
  local name=$1 logf="$LOG_DIR/$2" t rc; shift 2
  log "== $name"
  t=$(date +%s); set +e
  "$@" > "$logf" 2>&1; rc=$?
  set -e
  if [ $rc = 0 ]; then printf 'PASS  %-34s %4ds  logs/%s\n' "$name" $(( $(date +%s) - t )) "$(basename "$logf")" | tee -a "$SUM"
  else printf 'FAIL  %-34s %4ds  logs/%s（退出码 %d）\n' "$name" $(( $(date +%s) - t )) "$(basename "$logf")" $rc | tee -a "$SUM"; FAILS=$((FAILS+1)); fi
  return 0
}
kernel() {
  local stamp; stamp=$(cat "$COMP_DIR/kernel/compositor.fragment" "$COMP_DIR/kernel/in-container-build.sh" "$COMP_DIR"/kernel/patches/*.patch \
      "$STAGEA_DIR/kernel-test/gki-like.fragment" | shasum -a 256 | cut -d' ' -f1)
  if [ -z "$FORCE" ] && [ "$(cat "$OUT_DIR/kernel/inputs" 2>/dev/null)" = "$stamp" ] && [ -f "$OUT_DIR/kernel/Image" ]; then
    echo "测试内核：输入没变，跳过（$(cat "$OUT_DIR/kernel/kernelrelease")，sha256 $(cut -c1-16 "$OUT_DIR/kernel/SHA256SUMS")…）"; return 0
  fi
  "$COMP_DIR/kernel/build-kernel.sh" && echo "$stamp" > "$OUT_DIR/kernel/inputs"
}
AP_FILE="${AP_DFS_SAMPLES:-$PSL_WORK/re/b15/ap_dfs_samples.py}"   # AP 侧的样本生成器（只读，只挂这一个文件）
selftest() {
  if [ "$PSL_BUILD_BACKEND" != docker ]; then   # 检查器只用 python 标准库：宿主上直接跑
    AP_DFS_SAMPLES="$AP_FILE" "$HOST_PYTHON" -B "$COMP_DIR/tests/in-container/checks.py" --selftest; return
  fi
  tools_image
  docker run --rm --platform "$DOCKER_PLATFORM" -v "$COMP_DIR/tests/in-container:/t:ro" -v "$AP_FILE:/ap/ap_dfs_samples.py:ro" "$TOOLS_IMAGE" python3 /t/checks.py --selftest
}
dfs_encoder() {   # psl_dfs.h 单独编译，和 AP 侧样本生成器逐字比较（不需要 QEMU）
  if [ "$PSL_BUILD_BACKEND" != docker ]; then   # 在 Builder VM 里编（和容器里一样是 aarch64 Linux 的 gcc）
    builder_run --root --no-caches --name compositor-dfs-encoder -v "$COMP_DIR/tests/in-container:/t:ro" -v "$COMP_DIR/pkgs/monado-pico:/h:ro" \
      -v "$AP_FILE:/ap/ap_dfs_samples.py:ro" -- python3 -B /t/dfs_encoder_test.py /h /ap; return
  fi
  tools_image
  docker run --rm --platform "$DOCKER_PLATFORM" -v "$COMP_DIR/tests/in-container:/t:ro" -v "$COMP_DIR/pkgs/monado-pico:/h:ro" -v "$AP_FILE:/ap/ap_dfs_samples.py:ro" \
    "$TOOLS_IMAGE" python3 -B /t/dfs_encoder_test.py /h /ap
}
static_checks() {   # 不需要容器的检查：脚本语法、锁文件与清单一致、源码目录里没有原厂二进制
  local f rc=0 from_a=""
  for f in "$COMP_DIR"/run-all.sh "$COMP_DIR"/env.sh "$COMP_DIR"/*/*.sh "$COMP_DIR"/*/in-container/*.sh "$COMP_DIR"/tests/guest/run.sh \
           "$COMP_DIR"/pkgs/psl-compositor/psl-* "$COMP_DIR"/pkgs/psl-compositor-tests/comptest-boot; do
    case "$f" in *.service|*.target|*.sysusers|*.tmpfiles) continue;; esac
    bash -n "$f" || { echo "语法错误：$f"; rc=1; }
  done
  echo "bash -n：$(ls "$COMP_DIR"/*/*.sh "$COMP_DIR"/*/in-container/*.sh | wc -l | tr -d ' ') 个脚本 + 包里的脚本"
  for s in session test; do
    for p in $(sed -e 's/#.*//' "$COMP_DIR/rootfs/packages.$s.txt" | xargs); do
      # 每个包要么在本目录的锁里，要么已经由 stageA 的锁提供（stageA 把图形会话的包集成进它的 rootfs 之后就是后者）
      if grep -q "^[a-z]* [a-z]* $p " "$COMP_DIR/rootfs/packages.lock"; then :
      elif grep -q "^[a-z]* $p " "$STAGEA_DIR/rootfs/packages.lock"; then from_a="$from_a $p"
      else echo "packages.$s.txt 里的 $p 既不在本目录的锁里，也不在 stageA 的锁里（要 relock）"; rc=1; fi
    done
  done
  echo "由 stageA 的锁提供的包：${from_a:- （无）}"
  # stageA 预装的本地包（local-packages.txt）里引用本目录的那几行：文件要在，sha256 要对
  while read -r name sum path; do
    case "$path" in compositor/out/repo/*) ;; *) continue;; esac
    if [ -f "$PSL_WORK/$path" ] && [ "$(shasum -a 256 "$PSL_WORK/$path" | cut -d' ' -f1)" = "$sum" ]; then
      echo "stageA 钉住的 ${name}：$(basename "$path") 在，sha256 相符$([ "$(cat "$OUT_DIR/repo/$name.current" 2>/dev/null)" = "$(basename "$path")" ] || echo "（不是当前构建：等 stageA 换到 $(cat "$OUT_DIR/repo/$name.current" 2>/dev/null)）")"
    else echo "stageA 的 local-packages.txt 引用的 $path 不在或 sha256 不符"; rc=1; fi
  done < <(sed -e 's/#.*//' "$STAGEA_DIR/rootfs/local-packages.txt")
  echo "锁文件：$(grep -c '^session ' "$COMP_DIR/rootfs/packages.lock") 个 session 包，$(grep -c '^test ' "$COMP_DIR/rootfs/packages.lock") 个 test 包"
  # 源码目录（out/、cache/、logs/ 之外；__pycache__ 是在宿主上直接跑检查器留下的缓存，不算）不能有二进制文件
  local bins; bins=$(cd "$COMP_DIR" && find . \( -path ./out -o -path ./cache -o -path ./logs -o -name __pycache__ \) -prune -o -type f -print0 | xargs -0 file | grep -vE 'text|JSON|empty' || true)
  [ -z "$bins" ] || { echo "源码目录里有非文本文件："; echo "$bins"; rc=1; }
  echo "源码目录里没有二进制文件"
  return $rc
}

[ "$RELOCK" = 1 ] && step "软件包闭包（relock）" relock.log "$COMP_DIR/rootfs/relock.sh"
step "静态检查" static-checks.log static_checks
step "检查器自测（像素检查能判错）" checker-selftest.log selftest
step "DFS 编码器对 AP 侧样本" dfs-encoder.log dfs_encoder
step "测试内核（virtio-gpu）" kernel-build.log kernel
step "软件包（monado-pico 等 3 个）" pkg-build.log "$COMP_DIR/pkgs/build-pkgs.sh" $FORCE
step "rootfs（stageA + 图形会话）" rootfs-build.log "$COMP_DIR/rootfs/build-rootfs.sh" $FORCE
step "QEMU：window（窗口模式）" run-qemu-window.log "$COMP_DIR/tests/run-qemu.sh" window
step "QEMU：lease（DRM 租约）" run-qemu-lease.log "$COMP_DIR/tests/run-qemu.sh" lease
step "QEMU：nodisplay（没有显示设备）" run-qemu-nodisplay.log "$COMP_DIR/tests/run-qemu.sh" nodisplay
step "QEMU：nopatch（内核不带头显补丁）" run-qemu-nopatch.log "$COMP_DIR/tests/run-qemu.sh" nopatch
step "QEMU：mark-window（帧号标记带，窗口）" run-qemu-mark-window.log "$COMP_DIR/tests/run-qemu.sh" mark-window
step "QEMU：mark-lease（帧号标记带，租约）" run-qemu-mark-lease.log "$COMP_DIR/tests/run-qemu.sh" mark-lease
step "QEMU：dfs-window（DFS 实验格式，窗口）" run-qemu-dfs-window.log "$COMP_DIR/tests/run-qemu.sh" dfs-window
step "QEMU：dfs-lease（DFS 实验格式，租约）" run-qemu-dfs-lease.log "$COMP_DIR/tests/run-qemu.sh" dfs-lease
step "QEMU：mr-window（MR Alpha 载体，窗口）" run-qemu-mr-window.log "$COMP_DIR/tests/run-qemu.sh" mr-window
step "QEMU：mr-lease（MR Alpha 载体，租约）" run-qemu-mr-lease.log "$COMP_DIR/tests/run-qemu.sh" mr-lease
step "QEMU：mrq-window（MR 多图层，窗口）" run-qemu-mrq-window.log "$COMP_DIR/tests/run-qemu.sh" mrq-window
step "QEMU：mrq-lease（MR 多图层，租约）" run-qemu-mrq-lease.log "$COMP_DIR/tests/run-qemu.sh" mrq-lease
step "QEMU：swapchain-lease（运行中建交换链）" run-qemu-swapchain-lease.log "$COMP_DIR/tests/run-qemu.sh" swapchain-lease

{
  echo "---"
  for sc in window lease nodisplay nopatch mark-window mark-lease dfs-window dfs-lease mr-window mr-lease mrq-window mrq-lease swapchain-lease; do tail -n1 "$LOG_DIR/check-$sc.log" 2>/dev/null || echo "RESULT $sc 没有运行"; done
  tail -n1 "$LOG_DIR/checker-selftest.log" 2>/dev/null
  tail -n1 "$LOG_DIR/dfs-encoder.log" 2>/dev/null
  echo "用时 $(( $(date +%s) - T0 )) 秒；磁盘：$(du -sh "$COMP_DIR" | cut -f1)（compositor/）"
  if [ $FAILS = 0 ]; then echo "总结：PASS（全部 $(grep -c '^PASS' "$SUM") 步通过）"; else echo "总结：FAIL（$FAILS 步失败）"; fi
} | tee -a "$SUM"
[ $FAILS = 0 ]
