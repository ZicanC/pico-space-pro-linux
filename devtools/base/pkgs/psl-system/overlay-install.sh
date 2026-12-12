# shellcheck shell=bash
# 由 PKGBUILD source：按 overlay.files 从 stageA/rootfs/overlay 的只读副本（$PSL_WORK）安装文件。
# psl-filesystem、psl-system、psl-update 三个配方里各有一份，内容必须相同（tests/unit/test_base_manifest.py 核对）。
# 清单格式见 overlay.files 的头部。

# psl_overlay_entries <清单> → 每行 "<路径> <f|d> <权限|-> <divert：0|1>"
psl_overlay_entries() {
  local list=$1 line path kind mode divert opt
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%%#*}
    set -f
    # shellcheck disable=SC2086
    set -- $line
    set +f
    [ $# -gt 0 ] || continue
    path=$1
    shift
    kind=f mode=- divert=0
    case "$path" in
      */) kind=d; path=${path%/} ;;
    esac
    case "/$path/" in
      //*|*/../*|*/./*) echo "overlay.files：路径不对：$path" >&2; return 1 ;;
    esac
    for opt in "$@"; do
      case "$opt" in
        mode=[0-7][0-7][0-7][0-7]) mode=${opt#mode=} ;;
        divert) divert=1 ;;
        *) echo "overlay.files：$path 的选项不认识：$opt" >&2; return 1 ;;
      esac
    done
    if [ "$kind" = d ] && [ "$divert" = 1 ]; then
      echo "overlay.files：目录不能 divert：$path" >&2
      return 1
    fi
    printf '%s %s %s %s\n' "$path" "$kind" "$mode" "$divert"
  done < "$list"
}

# psl_overlay_check <清单> <overlay 目录>：清单里的每一项都在 overlay 里，类型相符，没有重复
psl_overlay_check() {
  local list=$1 ov=$2 entries path kind mode divert rc=0 dup
  entries=$(psl_overlay_entries "$list") || return 1
  [ -n "$entries" ] || { echo "$list 是空的" >&2; return 1; }
  dup=$(cut -d' ' -f1 <<<"$entries" | LC_ALL=C sort | uniq -d)
  [ -z "$dup" ] || { echo "overlay.files 里重复：$dup" >&2; rc=1; }
  while read -r path kind mode divert; do
    if [ "$kind" = d ]; then
      # 空目录不在规范化的副本里；在的话必须是目录
      if [ -e "$ov/$path" ] && [ ! -d "$ov/$path" ]; then echo "$path 在 overlay 里不是目录" >&2; rc=1; fi
    elif [ -L "$ov/$path" ]; then
      if [ "$mode" != - ] || [ "$divert" = 1 ]; then echo "$path 是软链接，不能带 mode= / divert" >&2; rc=1; fi
    elif [ ! -f "$ov/$path" ]; then
      echo "overlay 里没有 ${path}（stageA 删了或改名了：更新 overlay.files）" >&2
      rc=1
    fi
  done <<<"$entries"
  return $rc
}

# psl_overlay_install <清单> <overlay 目录> <pkgdir> <divert 目录（相对 pkgdir）>
psl_overlay_install() {
  local list=$1 ov=$2 dest=$3 ddir=$4 entries path kind mode divert target
  entries=$(psl_overlay_entries "$list") || return 1
  while read -r path kind mode divert; do
    [ "$kind" = f ] || continue
    target=$dest/$path
    [ "$divert" = 0 ] || target=$dest/$ddir/$path
    install -d -m 0755 "${target%/*}"
    if [ -L "$ov/$path" ]; then
      ln -s "$(readlink "$ov/$path")" "$target"
      continue
    fi
    if [ "$mode" = - ]; then
      mode=0644
      [ ! -x "$ov/$path" ] || mode=0755
    fi
    install -m "$mode" "$ov/$path" "$target"
  done <<<"$entries"
  # 目录放在后面：给已经建好的目录定权限
  while read -r path kind mode divert; do
    [ "$kind" = d ] || continue
    [ "$mode" != - ] || mode=0755
    install -d -m "$mode" "$dest/$path"
  done <<<"$entries"
}

# psl_overlay_etc_files <清单> <overlay 目录>：清单里 /etc 下的普通文件（不含 divert 的和软链接）；check() 用它核对 backup=()
psl_overlay_etc_files() {
  local list=$1 ov=$2 entries path kind mode divert
  entries=$(psl_overlay_entries "$list") || return 1
  while read -r path kind mode divert; do
    [ "$kind" = f ] && [ "$divert" = 0 ] && [ ! -L "$ov/$path" ] || continue
    case "$path" in etc/*) printf '%s\n' "$path" ;; esac
  done <<<"$entries"
}

# psl_overlay_check_scripts <清单> <overlay 目录> [清单外允许引用的路径…]：清单里的脚本语法正确；文件里引用的
# /usr/lib/psl/*、/usr/bin/psl-* 都在这个清单里或在允许的路径里（拆包之后不能留下指向别的包的悬空引用）
psl_overlay_check_scripts() {
  local list=$1 ov=$2 entries path kind mode divert f ref rc=0 own ok
  shift 2
  entries=$(psl_overlay_entries "$list") || return 1
  own=$(cut -d' ' -f1 <<<"$entries")
  ok=$(printf '%s\n' "$@")
  while read -r path kind mode divert; do
    f=$ov/$path
    [ "$kind" = f ] && [ -f "$f" ] && [ ! -L "$f" ] || continue
    case "$(head -n 1 "$f" | head -c 64)" in
      '#!/bin/bash'*|'#!/usr/bin/bash'*) bash -n "$f" || rc=1 ;;
      '#!/bin/sh'*|'#!/usr/bin/sh'*) sh -n "$f" || rc=1 ;;
      '#!'*) echo "${path}：没见过的解释器 $(head -n 1 "$f")" >&2; rc=1 ;;
    esac
    while read -r ref; do
      [ -n "$ref" ] || continue
      ref=${ref#/}
      if ! grep -qxF "$ref" <<<"$own" && ! grep -qxF "$ref" <<<"$ok"; then
        echo "$path 引用了 /${ref}，但它不在这个包的清单里（也不在允许的清单外路径里）" >&2
        rc=1
      fi
    done < <(grep -v '^[[:space:]]*#' "$f" | grep -oE '/usr/(lib/psl/[A-Za-z0-9._-]+|bin/psl-[A-Za-z0-9._-]+)' | LC_ALL=C sort -u)
  done <<<"$entries"
  return $rc
}
