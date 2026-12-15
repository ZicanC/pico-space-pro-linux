#!/usr/bin/env bash
# Run the QEMU built by build-qemu.sh inside the tool container. Every argument is passed
# to qemu-system-aarch64 unchanged; paths in arguments are container paths:
#
#   /stageb      (rw)  stageb-qemu
#   /fw /fwfs /re /kcache (ro)  as in drun (env.sh)
#   /stagea      (ro)  stageA/out, if present (mainline test kernel: /stagea/test-kernel/Image)
#   /qemu-build  (ro)  docker volume psl-stageb-qemu (install prefix: /qemu-build/install)
#
#   QEMU_TIMEOUT=600          wall-clock limit in seconds, exit status 124 when hit; 0 = no limit
#   QEMU_BIN=NAME             binary in /qemu-build/install/bin (default qemu-system-aarch64)
#   QEMU_DOCKER_ARGS="..."    extra docker-run arguments, e.g. "-p 127.0.0.1:1234:1234"
#   QEMU_CONTAINER_NAME=NAME  container name (default psl-stageb-qemu-run-<pid>-<random>)
#   QEMU_VOLUME=NAME          build volume (default psl-stageb-qemu; private clones
#                             psl-stageb-qemu-* from "build-qemu.sh clone", see build-qemu.sh)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
stageb_docker_gate "out/macos/qemu-system-aarch64（python3 qemu/build-qemu-macos.py 的产物，带 vivian-ep；参数同这个脚本，-accel hvf 或 tcg）" \
  "tools/workspace.py psl emu start --backend vivian-qemu（psl 的虚拟设备，原生 QEMU）"

VOLUME="${QEMU_VOLUME:-psl-stageb-qemu}"
case "$VOLUME" in
  psl-stageb-qemu|psl-stageb-qemu-?*) ;;
  *) die "QEMU_VOLUME 必须是 psl-stageb-qemu 或 psl-stageb-qemu-*: $VOLUME" ;;
esac
: "${QEMU_TIMEOUT:=600}"
: "${QEMU_BIN:=qemu-system-aarch64}"
: "${QEMU_CONTAINER_NAME:=psl-stageb-qemu-run-$$-$RANDOM}"

docker volume inspect "$VOLUME" >/dev/null 2>&1 || die "没有 docker volume ${VOLUME}：先运行 qemu/build-qemu.sh（私有 volume: build-qemu.sh clone ${VOLUME}）"

args=(--name "$QEMU_CONTAINER_NAME" --init -i -v "$VOLUME:/qemu-build:ro")
if [ -t 0 ] && [ -t 1 ]; then args+=(-t); fi
if [ -d "$PSL_WORK/stageA/out" ]; then args+=(-v "$PSL_WORK/stageA/out:/stagea:ro"); fi
if [ -n "${QEMU_DOCKER_ARGS:-}" ]; then
  # shellcheck disable=SC2206  # intentional word splitting
  args+=(${QEMU_DOCKER_ARGS})
fi

cmd=("/qemu-build/install/bin/$QEMU_BIN" "$@")
if [ "$QEMU_TIMEOUT" != 0 ]; then
  # --foreground: QEMU keeps the terminal (serial console on stdio) while being timed
  cmd=(timeout --foreground -k 10 "$QEMU_TIMEOUT" "${cmd[@]}")
fi

drun "${args[@]}" -- "${cmd[@]}"
