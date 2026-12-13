# shellcheck shell=bash
# SPDX-License-Identifier: MIT
#
# builder-env.sh - the stage B environment inside the Builder VM (M5.8). b10k-build.sh and
# b11-hmd-build.sh source it instead of ../env.sh when PSL_IN_BUILDER=1, and hand it on to the
# restored kernel/driver scripts through PSL_ENV_SH. It is env.sh plus a "drun" that runs the
# command directly: builder-job.sh has already put the docker mount points in place (/stageb,
# /kbuild, /kcache - same paths, so host path == container path), in a mount namespace of its own.
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/env.sh"

ensure_base_image() { :; }

# The scripts still say "docker volume inspect", "docker ps", "docker rm" around their builds:
# in the VM there are no containers or volumes, so those are no-ops; anything else is a bug.
docker() {
  case "${1:-}" in
    volume|rm|ps) return 0 ;;
    *) die "docker $* is not available in the Builder VM" ;;
  esac
}

# drun [docker run options…] -- command…: -e NAME=VALUE is honoured, the rest (--name, --cpus,
# -v volume:path[:ro]) is already in place or meaningless here.
drun() {
  local envs=()
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do
    case "$1" in
      -e) envs+=("$2"); shift 2 ;;
      -v|--name|--cpus|--platform) shift 2 ;;
      *) shift ;;
    esac
  done
  [ "${1:-}" = "--" ] && shift
  ( export JOBS ${envs[@]+"${envs[@]}"}; exec "$@" )
}
