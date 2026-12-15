#!/bin/bash
# 容器级运行时检查（local：用到逆向得来的 pico-copro、psl-copro-sim、monado-pico、psl-emu-copro）。
#
# 在一次性 SDK 容器里以 psl 运行（SDK = 目标 rootfs 的用户空间 + 开发包，只是没有内核和 systemd；systemctl 的
# enable/disable 离线可用）。包来自 /psl/repo（psl-local，只读）+ 锁定快照。
#   1. 不是模拟器（没有 /etc/psl/emulator）：装 psl-emu-guest 只装文件，不启用单元、不设 linger；卸掉后不留东西
#   2. 模拟器（/etc/psl/emulator = copro-sim）：只点名装 psl-devkit psl-emu-guest psl-emu-copro（与
#      psl devkit install --profile emu 相同），依赖带进 pico-copro、psl-copro-sim、monado-pico、vulkan-swrast；
#      文件、单元、安装脚本启用的单元和 linger、pacman 钩子选好的 Monado 环境
#   3. 单元文件（systemd-analyze verify）、ELF（NEEDED ⊆ depends、RELRO + BIND_NOW）、psl-emu-backend、
#      照 psl-copro-sim.service 起 copro-sim、psl-copro-env copro-cli lookup、psl-copro-env 找不到程序时的报错
#   4. 只用选好的环境文件（不再手动加 XRT_NO_STDIN）起 monado-service：monado-ctl、psl-app-run + xr-probe
#      （无头 OpenXR 会话读位姿）、记录不随时间增长、SIGINT / SIGTERM → STOP
#   5. 安装脚本的生命周期：升级时重新启用；卸载只撤销包自己做过的（管理员自己启用的 monado.socket、linger 不动）
#   6. psl-devkit-info、包大小、pacman -Qkk
# 目标 rootfs 自带的东西（2026-12 起阶段 A 的 rootfs 里有合成器的 monado-pico 和 psl-compositor，后者带着
# /var/lib/systemd/linger/psl）：第 0 步把 rootfs 里已经装着的被测包换装成 psl-local 的构建（pacman -S 装依赖时不会
# 换掉已装的包，不换的话测的是 rootfs 那份；psl-local 的版本号可能更低，明确点名 psl-local/<包> 时照装），记成依赖；
# 第 2 步核对被测包的版本都和 psl-local 里的相同。rootfs 的 linger 暂时挪开、测完放回（这个环境用完即弃）。
# 用法（宿主上）：python3 local/pkgs/tests/run-runtime-check.py（默认在 Builder VM 的 SDK 根里，PSL_BUILD_BACKEND=docker 用容器）
set -uo pipefail

FAILED=0
step() { printf '\n=== %s\n' "$*"; }
pass() { printf 'PASS %s\n' "$*"; }
fail() { printf 'FAIL %s\n' "$*"; FAILED=$((FAILED + 1)); }
expect() {   # expect <描述> <命令…>
  local what=$1
  shift
  if "$@"; then pass "$what"; else fail "$what"; fi
}
expect_not() {   # expect_not <描述> <命令…>：命令应当失败
  local what=$1
  shift
  if "$@"; then fail "$what"; else pass "$what"; fi
}

NAMED=(psl-devkit psl-emu-guest psl-emu-copro)
ALL=(psl-devkit pico-copro psl-copro-sim monado-pico psl-emu-guest psl-emu-copro)
SIM_DIR=/run/copro-sim
JOURNAL=/tmp/copro-sim.journal       # copro-sim 的 stdout（服务里是 journald）
MONADO_LOG=/tmp/monado-service.log
WANTS=/etc/systemd/system/multi-user.target.wants
UWANTS=/etc/systemd/user/sockets.target.wants
export XDG_RUNTIME_DIR=/run/user/$(id -u)
pac() { sudo pacman --noconfirm --noprogressbar "$@"; }

# ------------------------------------------------------------------ 0
step "0. psl-local（只读）加进容器的 pacman 配置"
dbpath=$(pacman-conf DBPath)
sudo install -m 0644 /psl/repo/psl-local.db.tar.gz "${dbpath%/}/sync/psl-local.db"
awk '!done && /^\[/ && $0 != "[options]" {
       print "CacheDir    = /psl/repo/"; print ""
       print "[psl-local]"; print "SigLevel = Never"; print "Server = file:///psl/repo"; print ""
       done = 1 }
     { print }' /etc/pacman.conf > /tmp/pacman.conf
sudo install -m 0644 /tmp/pacman.conf /etc/pacman.conf
pacman -Sl psl-local | sed 's/^/  /'
PRE=()                               # 目标 rootfs 里已经装着的被测包
for p in "${ALL[@]}"; do pacman -Q "$p" > /dev/null 2>&1 && PRE+=("$p"); done
echo "  目标 rootfs 里已有的被测包：${PRE[*]-（没有）}"
for p in ${PRE[@]+"${PRE[@]}"}; do   # 换装 psl-local 的构建（否则下面测的是 rootfs 那份），记成依赖
  from=$(pacman -Q "$p" | cut -d' ' -f2)
  if pac -S --asdeps "psl-local/$p" > "/tmp/pacman-0-$p.log" 2>&1; then
    echo "  换装 psl-local 的 ${p}：rootfs 的 ${from} → $(pacman -Q "$p" | cut -d' ' -f2)"
  else
    fail "换装 psl-local/${p}（rootfs 里是 ${from}）"
    sed 's/^/  /' "/tmp/pacman-0-$p.log"
  fi
done
ROOTFS_LINGER=
if [ -e /var/lib/systemd/linger/psl ]; then
  ROOTFS_LINGER=$(pacman -Qoq /var/lib/systemd/linger/psl 2>/dev/null || echo 管理员)
  sudo mv /var/lib/systemd/linger/psl /tmp/rootfs-linger-psl
  echo "  rootfs 自带 psl 的 linger（属于 ${ROOTFS_LINGER}）：暂时挪开，测完放回"
fi

# ------------------------------------------------------------------ 1
step "1. 不是模拟器：装 psl-emu-guest 只装文件"
# 和安装脚本同样的判定（是虚拟机且不在容器里）：Docker Desktop 的虚拟机不算；Builder VM 里 run-runtime-check.py 放了
# /run/systemd/container，算容器
expect_not "这里不算模拟器（systemd-detect-virt：不是虚拟机，或者在容器里）" \
  bash -c 'systemd-detect-virt -q --vm && ! systemd-detect-virt -q --container' 
pac -S psl-emu-guest > /tmp/pacman-1.log 2>&1 || fail "pacman -S psl-emu-guest"
grep -E 'psl-emu-guest:|psl-emu-backend:|hook' /tmp/pacman-1.log | sed 's/^/  /'
expect "安装脚本说明了不是模拟器" grep -q '不是模拟器' /tmp/pacman-1.log
expect_not "没有启用 psl-emu-env.service" test -e "$WANTS/psl-emu-env.service"
expect_not "没有启用 mnt-host.mount" test -e "$WANTS/mnt-host.mount"
expect_not "没有 linger" test -e /var/lib/systemd/linger/psl
expect_not "没有状态文件" test -e /var/lib/psl-emu-guest/enabled
expect "psl-emu-guest 不依赖任何 local 包" bash -c '! pacman -Qi psl-emu-guest | grep -E "^Depends On" | grep -Eq "pico-copro|psl-copro-sim|monado-pico|psl-emu-copro"'
pacman -Qi psl-emu-guest | grep -E '^(Version|Depends On)' | sed 's/^/  /'
pac -Rns psl-emu-guest > /tmp/pacman-1r.log 2>&1 || fail "pacman -Rns psl-emu-guest"
expect "卸掉后不剩 /usr/lib/psl-emu-guest" test ! -e /usr/lib/psl-emu-guest

# ------------------------------------------------------------------ 2
step "2. 模拟器（/etc/psl/emulator = copro-sim）：只点名装 ${NAMED[*]}"
sudo install -d -m 0755 /etc/psl
echo copro-sim | sudo tee /etc/psl/emulator > /dev/null
if pac -S "${NAMED[@]}" > /tmp/pacman-2.log 2>&1; then pass "pacman -S ${NAMED[*]}"; else fail "pacman -S ${NAMED[*]}"; fi
grep -E '^(Packages|Total Installed)|psl-emu-guest:|psl-emu-copro:|psl-emu-backend:|monado-env.hook|^warning|^error' /tmp/pacman-2.log | sed 's/^/  /'
for p in "${ALL[@]}" vulkan-swrast; do
  expect "装上了 ${p}（$(pacman -Q "$p" 2>/dev/null | cut -d' ' -f2)）" pacman -Q "$p"
done
expect "被测的 ${#ALL[@]} 个包都是 psl-local 的构建（装的版本 = psl-local 里的版本）" bash -c '
  for p in "$@"; do
    have=$(pacman -Q "$p" 2>/dev/null | cut -d" " -f2); want=$(pacman -Si "psl-local/$p" | sed -n "s/^Version *: //p")
    [ -n "$have" ] && [ "$have" = "$want" ] || { echo "  ${p}：装的是 ${have:-（没装）}，psl-local 里是 $want"; exit 1; }
  done' _ "${ALL[@]}"
expect "pico-copro、psl-copro-sim、monado-pico 是作为依赖装上的（rootfs 里原有的第 0 步换装时记成依赖）" \
  bash -c 'for p in pico-copro psl-copro-sim monado-pico; do pacman -Qdq "$p" > /dev/null || exit 1; done'
missing=0
for f in /usr/bin/psl-app-run /usr/bin/psl-devkit-info /usr/bin/copro-cli /usr/lib/libpicocopro.so.0 \
         /usr/lib/libpicocopro.a /usr/include/pico-copro/pico_copro.h /usr/lib/pkgconfig/pico-copro.pc \
         /usr/bin/copro-sim /usr/lib/psl-copro-sim/shim.so /usr/bin/psl-copro-env \
         /usr/lib/systemd/system/psl-copro-sim.service /usr/bin/monado-service /usr/bin/monado-ctl \
         /usr/lib/libopenxr_monado.so /usr/lib/systemd/user/monado.socket /usr/lib/systemd/user/monado.service \
         /usr/lib/systemd/system/mnt-host.mount /usr/lib/systemd/system/psl-emu-env.service \
         /usr/lib/systemd/user/monado.service.d/psl-emu-guest.conf \
         /usr/lib/systemd/system/psl-copro-sim.service.d/psl-emu-copro.conf \
         /usr/lib/psl-emu-guest/monado-env/copro-sim.env /usr/lib/psl-emu-guest/monado-env/none.env \
         /usr/lib/psl-emu-guest/monado-env/vivian-qemu.env /usr/share/libalpm/hooks/psl-emu-guest-monado-env.hook \
         /usr/share/vulkan/icd.d/lvp_icd.json; do
  [ -e "$f" ] || { fail "缺少 $f"; missing=1; }
done
[ "$missing" = 1 ] || pass "关键文件都在（copro-cli、copro-sim、monado-service、单元、drop-in、环境文件、钩子）"
for l in "$WANTS/psl-emu-env.service" "$WANTS/mnt-host.mount" "$WANTS/psl-copro-sim.service" "$UWANTS/monado.socket"; do
  expect "安装脚本启用了 ${l#/etc/systemd/}" test -L "$l"
done
expect "安装脚本设了 psl 的 linger（/var/lib/systemd/linger/psl，不是包里的文件）" test -e /var/lib/systemd/linger/psl
expect_not "linger 文件不属于 psl-emu-* 包（rootfs 的 ${ROOTFS_LINGER:-没有}）" \
  bash -c 'pacman -Qoq /var/lib/systemd/linger/psl 2>/dev/null | grep -q "^psl-emu-"'
echo "  /var/lib/psl-emu-guest/enabled: $(tr '\n' ';' < /var/lib/psl-emu-guest/enabled)"
echo "  /var/lib/psl-emu-copro/enabled: $(tr '\n' ';' < /var/lib/psl-emu-copro/enabled)"
expect "pacman 钩子选好了环境：/run/psl-emu-guest/monado.env → copro-sim.env" \
  test "$(readlink /run/psl-emu-guest/monado.env)" = /usr/lib/psl-emu-guest/monado-env/copro-sim.env
expect "active_runtime.json → openxr_monado.json" \
  test "$(readlink /etc/xdg/openxr/1/active_runtime.json)" = /usr/share/openxr/1/openxr_monado.json
expect "pkg-config pico-copro" pkg-config --exists pico-copro

# ------------------------------------------------------------------ 3
step "3a. systemd-analyze verify（离线检查单元和 drop-in；没有任何输出才算通过）"
for u in psl-copro-sim.service psl-emu-env.service mnt-host.mount; do
  out=$(sudo systemd-analyze verify "/usr/lib/systemd/system/$u" 2>&1)
  rc=$?
  [ -z "$out" ] || echo "$out" | sed 's/^/  /'
  expect "verify $u" test "$rc" = 0 -a -z "$out"
done
sudo install -d -o psl -g psl -m 0700 "$XDG_RUNTIME_DIR"
for u in monado.socket monado.service; do
  out=$(systemd-analyze --user verify "/usr/lib/systemd/user/$u" 2>&1)
  rc=$?
  [ -z "$out" ] || echo "$out" | sed 's/^/  /'
  expect "verify --user ${u}（含 psl-emu-guest 的 drop-in）" test "$rc" = 0 -a -z "$out"
done
sudo systemctl cat psl-copro-sim.service 2>/dev/null | grep -E '^# /|^(User|ExecStart|ExecCondition|Environment)=' | sed 's/^/  /'
systemctl --user cat monado.service 2>/dev/null | grep -E '^# /|^(ExecStart|EnvironmentFile|Environment)=' | sed 's/^/  /'

step "3b. ELF（可执行文件和共享库）：NEEDED 都由 depends（或包自己）提供；全部 RELRO + BIND_NOW"
for p in pico-copro psl-copro-sim monado-pico; do
  deps=" $(pacman -Qi "$p" | sed -n 's/^Depends On *: //p') $p "
  bad=0
  hard=0
  n=0
  while read -r f; do
    [ -f "$f" ] && readelf -h "$f" > /dev/null 2>&1 || continue
    # 只看可执行文件和共享库（静态库 .a 里是可重定位目标文件，RELRO/BIND_NOW 在最终链接时才有）
    readelf -h "$f" 2>/dev/null | grep -Eq 'Type:[[:space:]]+(EXEC|DYN)' || continue
    n=$((n + 1))
    for lib in $(readelf -d "$f" | sed -n 's/.*Shared library: \[\(.*\)\]/\1/p'); do
      owner=$(pacman -Qoq "/usr/lib/$lib" 2>/dev/null | head -n1)
      case "$deps" in
        *" ${owner:-?} "*) ;;
        *) echo "  $p: $f 需要 ${lib}（属于 ${owner:-?}），不在 depends 里"; bad=1 ;;
      esac
    done
    readelf -lW "$f" | grep -q GNU_RELRO || { echo "  $p: $f 没有 GNU_RELRO"; hard=1; }
    readelf -dW "$f" | grep -Eq 'BIND_NOW|FLAGS_1.*NOW' || { echo "  $p: $f 没有 BIND_NOW"; hard=1; }
  done < <(pacman -Qlq "$p")
  if [ "$bad" = 0 ]; then pass "$p 的 NEEDED ⊆ depends（$(echo $deps)）"; else fail "$p 的 depends 不全"; fi
  if [ "$hard" = 0 ]; then pass "$p 的 $n 个 ELF 都有 GNU_RELRO 和 BIND_NOW"; else fail "$p 有 ELF 缺 RELRO/BIND_NOW"; fi
done
readelf -lW /usr/bin/monado-service | grep GNU_RELRO | sed 's/^/  monado-service: /'
readelf -dW /usr/bin/monado-service | grep -E 'NEEDED|FLAGS' | sed 's/^/  monado-service: /'

step "3c. psl-emu-backend：按 /etc/psl/emulator 选择 Monado 的环境；ExecCondition"
echo none | sudo tee /etc/psl/emulator > /dev/null
sudo /usr/lib/psl-emu-guest/psl-emu-backend --select-monado-env
expect "后端 none → none.env" test "$(readlink /run/psl-emu-guest/monado.env)" = /usr/lib/psl-emu-guest/monado-env/none.env
expect_not "none 后端：copro-sim 的 ExecCondition 退出码 1（跳过）" /usr/lib/psl-emu-guest/psl-emu-backend --is copro-sim
echo some-other-backend | sudo tee /etc/psl/emulator > /dev/null
sudo /usr/lib/psl-emu-guest/psl-emu-backend --select-monado-env
expect "没有环境文件的后端 → 不设环境（删掉链接）" test ! -e /run/psl-emu-guest/monado.env
echo copro-sim | sudo tee /etc/psl/emulator > /dev/null
sudo /usr/lib/psl-emu-guest/psl-emu-backend --select-monado-env
expect "后端 copro-sim → copro-sim.env" test "$(readlink /run/psl-emu-guest/monado.env)" = /usr/lib/psl-emu-guest/monado-env/copro-sim.env
expect "copro-sim 后端：ExecCondition 放行" /usr/lib/psl-emu-guest/psl-emu-backend --is copro-sim
expect "每个 Monado 环境文件都有 XRT_NO_STDIN=1" \
  bash -c 'for f in /usr/lib/psl-emu-guest/monado-env/*.env; do grep -qx XRT_NO_STDIN=1 "$f" || exit 1; done'

step "3d. copro-sim（照 psl-copro-sim.service + drop-in：ExecCondition、User=psl、RuntimeDirectory、Environment、ExecStart、ExecStartPost）"
unit=/usr/lib/systemd/system/psl-copro-sim.service
dropin=/usr/lib/systemd/system/psl-copro-sim.service.d/psl-emu-copro.conf
grep -E '^(User|Group|RuntimeDirectory|Environment|ExecStart|ExecStartPost)=' "$unit" | sed 's/^/  /'
grep -E '^ExecCondition=' "$dropin" | sed 's/^/  /'
read -r -a cond_cmd <<< "$(sed -n 's/^ExecCondition=//p' "$dropin")"
expect "drop-in 的 ExecCondition 放行（copro-sim 后端）" "${cond_cmd[@]}"
sudo install -d -o psl -g psl -m 0755 "$SIM_DIR"
read -r -a sim_cmd <<< "$(sed -n 's/^ExecStart=//p' "$unit")"
read -r -a sim_env <<< "$(sed -n 's/^Environment=//p' "$unit" | tr '\n' ' ')"
read -r -a post_cmd <<< "$(sed -n 's/^ExecStartPost=//p' "$unit")"
env "${sim_env[@]}" "${sim_cmd[@]}" > "$JOURNAL" 2>&1 &
SIMPID=$!
expect "ExecStartPost（copro-sim-wait-ready）" "${post_cmd[@]}"

step "3e. psl-copro-env"
out=$(psl-copro-env copro-cli lookup brpc_tracking_svr 2>&1)
echo "  $out"
expect "psl-copro-env copro-cli lookup brpc_tracking_svr 返回地址" grep -qE 'brpc_tracking_svr -> addr 0x[0-9a-f]+' <<< "$out"
psl-copro-env copro-cli domains 2>&1 | sed 's/^/  /'
err=$(psl-copro-env no-such-program-psl 2>&1)
rc=$?
echo "  $err"
expect "程序找不到：退出码 127（实际 ${rc}）并说明原因" test "$rc" = 127 -a -n "$(grep "找不到要运行的程序 'no-such-program-psl'" <<< "$err")"
err=$(PATH=/nonexistent /usr/bin/psl-copro-env copro-cli 2>&1)
rc=$?
echo "  $err"
expect "copro-cli 找不到时提示它在 pico-copro 包里（退出码 ${rc}）" test "$rc" = 127 -a -n "$(grep 'copro-cli 在 pico-copro 包里' <<< "$err")"

# ------------------------------------------------------------------ 4
step "4. monado-service：只用 monado.service 的 Environment= 和选好的环境文件（XRT_NO_STDIN=1 来自环境文件）"
svc_unit=/usr/lib/systemd/user/monado.service
read -r -a svc_env <<< "$(sed -n 's/^Environment=//p' "$svc_unit" | tr -d '"')"
read -r -a svc_cmd <<< "$(sed -n 's/^ExecStart=//p' "$svc_unit")"
# 作业控制：后台进程不继承“忽略 SIGINT”（非交互 bash 默认让后台命令忽略 SIGINT，那样测的就不是 Ctrl-C 了）
set -m
start_monado() {
  rm -f "$XDG_RUNTIME_DIR/monado_comp_ipc"     # 上一次没有正常退出时留下的（正常退出会自己删掉）
  (
    # 与 systemd 相同的顺序：先单元的 Environment=，再 drop-in 的 EnvironmentFile=（后者覆盖前者）
    export "${svc_env[@]}"
    set -a
    # shellcheck disable=SC1091
    . /run/psl-emu-guest/monado.env
    set +a
    export PICO_SWAN_LOG=info
    exec "${svc_cmd[@]}" < /dev/null
  ) >> "$MONADO_LOG" 2>&1 &
  MPID=$!
  for _ in $(seq 100); do [ -S "$XDG_RUNTIME_DIR/monado_comp_ipc" ] && break; sleep 0.2; done
  expect "monado-service（pid ${MPID}，stdin = /dev/null）在 $XDG_RUNTIME_DIR/monado_comp_ipc 监听" test -S "$XDG_RUNTIME_DIR/monado_comp_ipc"
  sleep 1
}
stop_monado() {   # stop_monado <信号>：monado-service 应正常退出，并让 pico_swan 发 STOP
  local sig=$1 before after rc
  before=$(grep -c 'TRK tracking stopped' "$JOURNAL")
  kill "-$sig" "$MPID"
  for _ in $(seq 100); do kill -0 "$MPID" 2>/dev/null || break; sleep 0.1; done
  if kill -0 "$MPID" 2>/dev/null; then
    fail "monado-service 10 秒内没有在 SIG$sig 后退出"
    kill -9 "$MPID"
  fi
  wait "$MPID" 2>/dev/null
  rc=$?
  sleep 0.3
  after=$(grep -c 'TRK tracking stopped' "$JOURNAL")
  expect "SIG${sig}：monado-service 正常退出（退出码 ${rc}）" test "$rc" = 0
  expect "SIG${sig}：copro-sim 收到 STOP（tracking stopped $before → ${after}）" test "$after" -gt "$before"
  expect "SIG${sig}：IPC 套接字已删除（正常关闭）" test ! -e "$XDG_RUNTIME_DIR/monado_comp_ipc"
}
: > "$MONADO_LOG"
start_monado
ctl=$(monado-ctl 2>&1)
echo "$ctl" | sed 's/^/  /' | tail -12
expect "monado-ctl 列出 PICO 设备" grep -q 'PICO Space Pro' <<< "$ctl"
grep -E 'Selected|starting up|head:|created with' "$MONADO_LOG" | head -6 | sed 's/^/  /'
expect "日志里 Monado 选中了 pico_swan（Selected pico_swan…）" grep -q 'Selected pico_swan' "$MONADO_LOG"
expect_not "启动行的版本串里不再有驱动名（selftest 不会被版本串误判）" bash -c "grep 'starting up' '$MONADO_LOG' | grep -q pico_swan"

step "4b. psl-app-run + xr-probe（无头 OpenXR 会话：loader → 激活运行时 → IPC → 位姿）"
gcc -O2 -Wall -o /tmp/xr-probe /psl/tests/xr-probe.c $(pkg-config --cflags --libs openxr) -lm
env -u XR_RUNTIME_JSON psl-app-run --print-env | sed 's/^/  /'
if env -u XR_RUNTIME_JSON psl-app-run /tmp/xr-probe 30 > /tmp/xr-probe.log 2>&1; then
  pass "xr-probe：会话建立，位姿 VALID+TRACKED 且在变化"
else
  fail "xr-probe"
fi
grep -E '^(runtime|system|base space):|^pose (0|10|20|29) |^tracked' /tmp/xr-probe.log | sed 's/^/  /'

step "4c. 记录在 500 Hz 下不随时间增长（位姿不写记录）"
s1=$(stat -c %s "$JOURNAL"); sleep 10; s2=$(stat -c %s "$JOURNAL")
echo "  记录大小：$s1 → $s2 字节（10 秒，期间 copro-sim 以 500 Hz 写位姿，monado-service 在运行）"
expect "10 秒内记录没有增长" test "$s1" = "$s2"

step "4d. SIGINT（Ctrl-C）和 SIGTERM（systemctl --user stop 发的信号）→ 正常退出，pico_swan 发 STOP"
stop_monado INT
start_monado
stop_monado TERM
kill -TERM "$SIMPID"
wait "$SIMPID"
echo "  copro-sim 退出码 $?"
grep -E 'create-data-channel|TRK cmd=0x(a|b) |TRK tracking (started|stopped)|SIM stop' "$JOURNAL" | sed 's/^/  /'
expect "记录：createDataChannel → START → STOP 的顺序" \
  awk '/create-data-channel .*SlamDataQueue/ {c=1} /TRK tracking started/ && c {s=1} /TRK tracking stopped/ && s {ok=1} END {exit !ok}' "$JOURNAL"
expect "记录：SIM stop" grep -q '^SIM stop' "$JOURNAL"
set +m

# ------------------------------------------------------------------ 5
step "5a. 升级：post_upgrade 重新启用（先手动 disable，再重装 psl-emu-copro）"
sudo systemctl disable psl-copro-sim.service > /dev/null 2>&1
expect_not "（手动 disable 之后）psl-copro-sim.service 没启用" test -e "$WANTS/psl-copro-sim.service"
pac -S psl-emu-copro > /tmp/pacman-5a.log 2>&1 || fail "pacman -S psl-emu-copro（重装 = 升级）"
grep -E 'reinstalling|monado-env.hook|psl-emu-backend:' /tmp/pacman-5a.log | sed 's/^/  /'
expect "post_upgrade 重新启用了 psl-copro-sim.service" test -L "$WANTS/psl-copro-sim.service"
expect "状态文件没有重复记录" test "$(sort /var/lib/psl-emu-copro/enabled | uniq -d | wc -l)" = 0

step "5b. 卸载 psl-emu-copro：撤销它启用的；钩子删掉环境链接"
pac -R psl-emu-copro > /tmp/pacman-5b.log 2>&1 || fail "pacman -R psl-emu-copro"
expect_not "psl-copro-sim.service 已 disable" test -e "$WANTS/psl-copro-sim.service"
expect_not "全局 monado.socket 已 disable" test -e "$UWANTS/monado.socket"
expect_not "/run/psl-emu-guest/monado.env 已删除（没有 copro-sim.env 了）" test -e /run/psl-emu-guest/monado.env
expect "psl-emu-guest 启用的单元还在" test -L "$WANTS/psl-emu-env.service"

step "5c. 管理员自己启用的 monado.socket：psl-emu-copro 装上又卸掉，它仍然启用"
sudo systemctl --global enable monado.socket > /dev/null 2>&1
pac -S psl-emu-copro > /tmp/pacman-5c.log 2>&1 || fail "pacman -S psl-emu-copro"
echo "  /var/lib/psl-emu-copro/enabled: $(tr '\n' ';' < /var/lib/psl-emu-copro/enabled)"
expect_not "没有把管理员启用的 monado.socket 记成自己的" grep -q monado.socket /var/lib/psl-emu-copro/enabled
pac -R psl-emu-copro > /tmp/pacman-5c2.log 2>&1 || fail "pacman -R psl-emu-copro"
expect "卸掉 psl-emu-copro 后 monado.socket 仍然启用" test -L "$UWANTS/monado.socket"
expect_not "psl-copro-sim.service（包启用的）已 disable" test -e "$WANTS/psl-copro-sim.service"

step "5d. 卸载 psl-emu-guest：撤销它启用的单元和它设的 linger；管理员自己设的 linger 不动"
pac -R psl-emu-guest > /tmp/pacman-5d.log 2>&1 || fail "pacman -R psl-emu-guest"
expect_not "psl-emu-env.service 已 disable" test -e "$WANTS/psl-emu-env.service"
expect_not "mnt-host.mount 已 disable" test -e "$WANTS/mnt-host.mount"
expect_not "包设的 linger 已撤销" test -e /var/lib/systemd/linger/psl
expect_not "状态文件已删除" test -e /var/lib/psl-emu-guest/enabled
sudo install -d /var/lib/systemd/linger
sudo touch /var/lib/systemd/linger/psl
pac -S psl-emu-guest > /tmp/pacman-5e.log 2>&1 || fail "pacman -S psl-emu-guest"
pac -R psl-emu-guest > /tmp/pacman-5e2.log 2>&1 || fail "pacman -R psl-emu-guest"
expect "管理员自己设的 linger 卸载后仍在" test -e /var/lib/systemd/linger/psl

# ------------------------------------------------------------------ 6
step "6. psl-devkit-info、包大小、pacman -Qkk"
pac -S psl-emu-guest psl-emu-copro > /tmp/pacman-6.log 2>&1 || fail "重新装上 psl-emu-guest psl-emu-copro"
psl-devkit-info | sed 's/^/  /'
for p in "${ALL[@]}" vulkan-swrast; do
  printf '  %-15s %-32s 安装后 %s\n' "$p" "$(pacman -Q "$p" | cut -d' ' -f2)" "$(pacman -Qi "$p" | sed -n 's/^Installed Size *: //p')"
done
ls -la /psl/repo/*.pkg.tar.zst | awk '{printf "  %-72s %8d 字节\n", $NF, $5}'
out=$(sudo pacman -Qkk "${ALL[@]}" 2>&1 | tail -n "${#ALL[@]}")
echo "$out" | sed 's/^/  /'
expect "pacman -Qkk：没有被改过的文件" bash -c "! grep -E '[1-9][0-9]* altered' <<< '$out'"
if [ -n "$ROOTFS_LINGER" ]; then
  sudo mv -f /tmp/rootfs-linger-psl /var/lib/systemd/linger/psl
  expect "rootfs 自带的 linger 放回原处" test -e /var/lib/systemd/linger/psl
fi

printf '\n=== 结果：%s（失败 %d 项）\n' "$([ "$FAILED" = 0 ] && echo 全部通过 || echo 有失败)" "$FAILED"
[ "$FAILED" = 0 ]
