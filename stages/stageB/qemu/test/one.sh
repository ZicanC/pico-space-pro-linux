#!/usr/bin/env bash
# Run a single qtest the way run-all.sh does (python3, cwd = the stage B root),
# for iterating on one test without the whole suite:
#   tools/workspace.py run stageb-qemu/qemu/test/one.sh <script.py> [args]
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$(dirname "$(dirname "$HERE")")"
exec python3 "qemu/test/$1" "${@:2}"
