# shellcheck shell=bash
# base/tests 里“一次性 SDK 容器”的两种运行方式（source 进来用；调用方先 cd 到 devtools 目录）。
#
#   sdkctr [--root] [-v 宿主路径:容器里的路径[:ro]]… -- 命令…
#
# 后端 PSL_BUILD_BACKEND（和 psl repo / psl sdk 相同）：
#   builder（默认，不用 Docker）  Builder VM 的 SDK 根上的一次性 chroot（psl builder sdk-run --no-caches：没有网络，
#                                  不挂包缓存，和 docker run --network none 一样）。可写的 -v（不带 :ro）按 docker 的
#                                  绑定挂载处理（sdk-run 的 bind：只把改过、新建、删掉的东西写回宿主目录）
#   docker                        ${IMAGE:-psl-sdk:latest} 的一次性容器（--rm --init --pull never --network none）
#
#   sdkctr_vm_begin / sdkctr_vm_end   builder 时脚本开始先开 Builder VM（之后多次运行共用一次开机），结束时关掉自己开的
#   sdkctr_desc                      一行说明（日志用）
SDKCTR_BACKEND=${PSL_BUILD_BACKEND:-builder}
case "$SDKCTR_BACKEND" in
  builder|docker) ;;
  *) echo "PSL_BUILD_BACKEND=${SDKCTR_BACKEND}：只能是 builder 或 docker" >&2; exit 2 ;;
esac
export PSL_BUILD_BACKEND=$SDKCTR_BACKEND
SDKCTR_PSL=${SDKCTR_PSL:-$(pwd)/bin/psl}
SDKCTR_STARTED_VM=0

sdkctr_desc() {
  if [ "$SDKCTR_BACKEND" = docker ]; then echo "SDK 镜像 ${IMAGE:-psl-sdk:latest}（docker）"
  else echo "Builder VM 的 SDK 根（psl builder sdk-run）"; fi
}

sdkctr_vm_begin() {
  [ "$SDKCTR_BACKEND" = builder ] || return 0
  python3 "$SDKCTR_PSL" builder status 2>/dev/null | grep -q '运行 *是' && return 0
  python3 "$SDKCTR_PSL" builder start > /dev/null || { echo "Builder VM 起不来（先 psl builder init）" >&2; return 1; }
  SDKCTR_STARTED_VM=1
}

sdkctr_vm_end() {
  [ "$SDKCTR_STARTED_VM" = 1 ] || return 0
  python3 "$SDKCTR_PSL" builder stop > /dev/null
  SDKCTR_STARTED_VM=0
}

sdkctr() {
  local root=0 vols=() args=() v
  while [ $# -gt 0 ]; do
    case "$1" in
      --root) root=1; shift ;;
      -v) vols+=("$2"); shift 2 ;;
      --) shift; break ;;
      *) echo "sdkctr: 不认识的参数 $1" >&2; return 2 ;;
    esac
  done
  if [ "$SDKCTR_BACKEND" = docker ]; then
    for v in ${vols[@]+"${vols[@]}"}; do args+=(-v "$v"); done
    [ "$root" = 0 ] || args+=(-u 0:0)
    docker run --rm --init --pull never --platform linux/arm64 --network none ${args[@]+"${args[@]}"} \
      "${IMAGE:-psl-sdk:latest}" "$@"
  else
    for v in ${vols[@]+"${vols[@]}"}; do
      case "$v" in *:ro) args+=(-v "$v") ;; *) args+=(-v "$v:bind") ;; esac
    done
    [ "$root" = 0 ] || args+=(--root)
    python3 "$SDKCTR_PSL" builder sdk-run --no-caches -w / ${args[@]+"${args[@]}"} -- "$@"
  fi
}
