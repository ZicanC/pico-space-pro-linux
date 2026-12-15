# shellcheck shell=bash
# SPDX-License-Identifier: GPL-2.0-only
#
# lib.sh - shared code of run-stock.sh and run-mainline.sh (sourced, never run directly).
#
# One run = build an initramfs (initramfs/build-initramfs.sh: module list + payload) in a work
# directory, start the pinned QEMU (qemu/run-qemu.sh, docker volume psl-stageb-qemu or
# --qemu-volume) with vivian-ep, keep the serial console in logs/<name>.log, the device
# transcript next to it (or where --transcript says), then check the log.
#
# Log layout: header lines start with "# " (run parameters, sha256 of the inputs), then the
# serial console exactly as QEMU printed it (CR/NUL removed, signing-key ids and e-mail
# addresses masked as in stock/boot/run-qemu.sh), then "[bringup] ..." trailer lines (exit code,
# wall time, checks, verdict). Two runs can be compared with
#   diff <(grep -v -e '^# ' -e '^\[bringup\]' A.log) <(grep -v -e '^# ' -e '^\[bringup\]' B.log)

BR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$BR_DIR/../../env.sh"
stageb_docker_gate          # 原厂内核在 Docker 卷里的固定版本 QEMU 上启动：研究脚本，没有不用 Docker 的版本

BR_ICOUNT=0 BR_TOPO=0 BR_TRANSCRIPT="" BR_PAYLOAD="$BR_DIR/payload" BR_EXTRA_QEMU=()
BR_DEVPROPS="" BR_QEMU_VOLUME=psl-stageb-qemu BR_LOG="" BR_MODULES="" BR_APPEND=""
BR_TIMEOUT=600 BR_WAIT=20 BR_DTB="" BR_SMP="" BR_MEM=2G BR_WORKDIR="" BR_NODEVICE=0
BR_DRYRUN=0 BR_VARIANT=base BR_EXPECT=() BR_KERNEL="" BR_PBIN=()
BR_MACHINE="virt,gic-version=3" BR_CPU=max
BR_CNTFRQ=""   # --cntfrq HZ (opt-in): -cpu $BR_CPU,cntfrq=HZ; the DTB check still compares $BR_CPU
BR_ICOUNT_ARGS=(-icount shift=0,sleep=off -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm)

br_common_usage() {
  cat <<'EOF'
common options:
  --icount              determinism recipe: -icount shift=0,sleep=off -smp 1 -seed 42
                        -rtc base=2026-01-01T00:00:00,clock=vm, an -smp 1 DTB, kernel option
                        norandmaps (userspace ASLR off)
  --topo 0|2            endpoint topology (docs/p0-dt.md section 6): 0 = vivian-ep at
                        0000:00:02.0 on the root bus (default); 2 = root port + switch,
                        vivian-ep at 0000:04:00.0
  --transcript FILE     vivian-ep transcript (host path below stageb-qemu);
                        default <workdir>/<name>.transcript; "none" = no transcript
  --payload DIR         payload directory (/payload/run.sh); default stock/bringup/payload
                        (state dump, waits --wait guest seconds); "none" = no payload
  --modules FILE        module list (initramfs/build-initramfs.sh -m format); "none" = no modules
  --payload-bin ELF     copy ELF to /payload/bin and its glibc loader + libraries to /payload/lib
                        (build-initramfs.sh -B; host path below stageb-qemu or container path,
                        e.g. /usr/bin/strace); repeatable
  --extra-qemu ARGS     extra QEMU arguments (word-split; repeatable; paths as container
                        paths, /stageb/...)
  --device-props P      extra vivian-ep properties, 'k=v,k=v'
  --qemu-volume NAME    docker volume with the QEMU build (default psl-stageb-qemu; private
                        device-model builds: psl-stageb-qemu-<x>, see qemu/build-qemu.sh)
  --log NAME            logs/<NAME>.log (default p1-bringup-<kind>); also names the work dir
  --workdir DIR         work directory for initramfs/module list/transcript
                        (default out/bringup/<NAME>; must be below out/: may hold stock modules)
  --append STR          extra kernel command line
  --wait S              guest seconds the default payload waits before its final dump (default 20)
  --timeout S           wall-clock limit of the QEMU run (default 600; exit 124 when hit)
  --dtb FILE            DTB instead of the default (run-mainline.sh: "builtin" = QEMU's own DT)
  --smp N               cpus without --icount (default 2)
  --cntfrq HZ           guest counter frequency (-cpu max,cntfrq=HZ; B8 time sync runs use
                        19200000, docs/b8-timesync-spec.md 1.7); default: QEMU's (1 GHz).
                        The DTB carries no counter frequency, so the DTB check ignores it
  --no-device           do not add vivian-ep (control runs)
  --expect REGEX        extended regex that must match a log line for verdict PASS (repeatable)
  --dry-run             build everything, print the QEMU command, do not run it
  -h, --help
exit status: 0 PASS (psl-init: done, no Kernel panic, QEMU exit 0, every --expect matched),
             3 FAIL, 124 QEMU timeout, 2 usage error
EOF
}

# br_parse "$@": common options; unknown ones go to br_parse_extra (defined by the runner)
br_parse() {
  local tmp
  while [ $# -gt 0 ]; do
    case "$1" in
      --icount) BR_ICOUNT=1; shift ;;
      --topo) BR_TOPO=$2; shift 2 ;;
      --transcript) BR_TRANSCRIPT=$2; shift 2 ;;
      --payload) BR_PAYLOAD=$2; shift 2 ;;
      --modules) BR_MODULES=$2; shift 2 ;;
      --payload-bin) BR_PBIN+=("$2"); shift 2 ;;
      --extra-qemu) read -r -a tmp <<< "$2"; BR_EXTRA_QEMU+=(${tmp[@]+"${tmp[@]}"}); shift 2 ;;
      --device-props) BR_DEVPROPS=$2; shift 2 ;;
      --qemu-volume) BR_QEMU_VOLUME=$2; shift 2 ;;
      --log) BR_LOG=$2; shift 2 ;;
      --workdir) BR_WORKDIR=$2; shift 2 ;;
      --append) BR_APPEND="${BR_APPEND:+$BR_APPEND }$2"; shift 2 ;;
      --wait) BR_WAIT=$2; shift 2 ;;
      --timeout) BR_TIMEOUT=$2; shift 2 ;;
      --dtb) BR_DTB=$2; shift 2 ;;
      --smp) BR_SMP=$2; shift 2 ;;
      --cntfrq) BR_CNTFRQ=$2; shift 2 ;;
      --no-device) BR_NODEVICE=1; shift ;;
      --expect) BR_EXPECT+=("$2"); shift 2 ;;
      --dry-run) BR_DRYRUN=1; shift ;;
      -h|--help) br_usage; exit 0 ;;
      *) if declare -F br_parse_extra >/dev/null && br_parse_extra "$@"; then shift "$BR_SHIFT"
         else br_usage >&2; echo "unknown option: $1" >&2; exit 2; fi ;;
    esac
  done
  case "$BR_TOPO" in 0|2) ;; *) echo "--topo must be 0 or 2" >&2; exit 2 ;; esac
  [[ "$BR_WAIT" =~ ^[0-9]+$ ]] || { echo "--wait needs seconds" >&2; exit 2; }
}

# host path (absolute or relative to $PWD) -> absolute host path
br_abs() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s/%s' "$PWD" "$1" ;; esac; }
# host path below stageb-qemu -> container path /stageb/...
br_c() {
  local p; p=$(br_abs "$1")
  p="$(cd "$(dirname "$p")" && pwd -P)/$(basename "$p")"
  case "$p" in
    "$(cd "$STAGEB_DIR" && pwd -P)"/*) printf '/stageb/%s' "${p#"$(cd "$STAGEB_DIR" && pwd -P)"/}" ;;
    *) die "path must be below $STAGEB_DIR: $1" ;;
  esac
}
br_sha() { shasum -a 256 "$1" | cut -c1-16; }

# br_topo_devices: QEMU -device arguments of the topology + the endpoint (BR_QDEV), and BR_BDF
br_topo_devices() {
  local ep="vivian-ep"
  BR_QDEV=()
  case "$BR_TOPO" in
    0) ep+=",bus=pcie.0,addr=0x2"; BR_BDF=0000:00:02.0 ;;
    2) BR_QDEV+=(-device pcie-root-port,id=rp0,bus=pcie.0,addr=1.0,chassis=1
                 -device x3130-upstream,id=usp0,bus=rp0
                 -device xio3130-downstream,id=dsp1,bus=usp0,addr=1.0,chassis=2,slot=1
                 -device xio3130-downstream,id=dsp2,bus=usp0,addr=2.0,chassis=3,slot=2)
       ep+=",bus=dsp2,addr=0.0"; BR_BDF=0000:04:00.0 ;;
  esac
  [ "$BR_TRANSCRIPT" = none ] || ep+=",transcript=$(br_c "$BR_TRANSCRIPT")"
  [ -z "$BR_DEVPROPS" ] || ep+=",$BR_DEVPROPS"
  [ "$BR_NODEVICE" = 1 ] || BR_QDEV+=(-device "$ep")
}

# br_check_dtb FILE: the DTB must have been dumped for exactly this machine
br_check_dtb() {
  local d=$1 want="-machine $BR_MACHINE -cpu $BR_CPU -smp $BR_SMPN -m $BR_MEM"
  [ -f "$d" ] || die "DTB not found: $d"
  if [ -f "$d.args" ]; then
    [ "$(cat "$d.args")" = "$want" ] || die "DTB $d was made for '$(cat "$d.args")', this run is '$want'"
  else
    log "WARNING: $d has no .args file; cannot check that it matches '$want'"
  fi
}

# br_topo2_dtb SMP: topology-2 DTB for the stock kernel, generated once into out/bringup/dts/
br_topo2_dtb() {
  local d=$OUT_DIR/bringup/dts/virt-copro-topo2-smp$1.dtb
  if [ ! -f "$d" ] || [ ! -f "$d.args" ]; then
    mkdir -p "$(dirname "$d")"
    log "generating $d (stock/dts/make-virt-dtb.sh -P -D PSL_PCI_TOPO=2 -s $1)"
    bash "$STAGEB_DIR/stock/dts/make-virt-dtb.sh" -P -D PSL_PCI_TOPO=2 -s "$1" -m "$BR_MEM" -o "$d" >&2
  fi
  printf '%s' "$d"
}

# br_run KIND KERNEL_CONTAINER_PATH KERNEL_HOST_PATH DEFAULT_CMDLINE CHECKS...
#   CHECKS: "label|regex" pairs, reported as info lines (not part of the verdict)
br_run() {
  local kind=$1 kc=$2 kh=$3 cmdbase=$4; shift 4
  local name=${BR_LOG:-p1-bringup-$kind}
  local logf=$LOG_DIR/$name.log
  local work=${BR_WORKDIR:-$OUT_DIR/bringup/$name}
  work=$(br_abs "$work")
  case "$work" in "$OUT_DIR"/*) ;; *) die "--workdir must be below $OUT_DIR (it may hold stock modules)" ;; esac
  mkdir -p "$work"
  case "$(br_c "$work/.")" in /stageb/out/*) ;; *) die "--workdir must be below $OUT_DIR (it may hold stock modules)" ;; esac
  [ -n "$BR_TRANSCRIPT" ] || BR_TRANSCRIPT=$work/$name.transcript
  [ "$BR_TRANSCRIPT" = none ] || { mkdir -p "$(dirname "$(br_abs "$BR_TRANSCRIPT")")"; rm -f "$BR_TRANSCRIPT"; }

  # cpus
  if [ "$BR_ICOUNT" = 1 ]; then
    [ -z "$BR_SMP" ] || [ "$BR_SMP" = 1 ] || die "--icount runs with -smp 1 (got --smp $BR_SMP)"
    BR_SMPN=1
  else
    BR_SMPN=${BR_SMP:-2}
  fi

  # DTB (br_default_dtb defined by the runner: prints a path, or "builtin")
  local dtb=${BR_DTB:-} dtbargs=()
  [ -n "$dtb" ] || dtb=$(br_default_dtb)
  if [ "$dtb" != builtin ]; then
    dtb=$(br_abs "$dtb")
    br_check_dtb "$dtb"
    dtbargs=(-dtb "$(br_c "$dtb")")
  fi

  # module list -> work/modules.list
  local ml=$work/modules.list
  if [ "$BR_MODULES" = none ]; then
    : > "$ml"
  elif [ -n "$BR_MODULES" ]; then
    [ -f "$BR_MODULES" ] || die "module list not found: $BR_MODULES"
    [ "$(br_abs "$BR_MODULES")" = "$ml" ] || cp "$BR_MODULES" "$ml"
  else
    br_default_modules > "$ml"     # runner-specific
  fi

  # payload
  local pargs=()
  if [ "$BR_PAYLOAD" != none ]; then
    [ -f "$BR_PAYLOAD/run.sh" ] || die "payload directory without run.sh: $BR_PAYLOAD"
    pargs=(-p "$BR_PAYLOAD")
  fi
  local e
  for e in ${BR_PBIN[@]+"${BR_PBIN[@]}"}; do pargs+=(-B "$e"); done

  # initramfs
  local initrd=$work/initramfs.cpio.gz iolog=$work/initramfs.log
  bash "$STAGEB_DIR/initramfs/build-initramfs.sh" -o "$initrd" -m "$ml" ${pargs[@]+"${pargs[@]}"} 2> "$iolog" ||
    { cat "$iolog" >&2; die "initramfs build failed"; }

  # kernel command line
  br_topo_devices
  local cmdline="$cmdbase bringup.wait=$BR_WAIT bringup.bdf=$BR_BDF"
  [ "$BR_ICOUNT" = 1 ] && cmdline+=" norandmaps"
  [ -z "$BR_APPEND" ] || cmdline+=" $BR_APPEND"

  local q=(-M "$BR_MACHINE" -cpu "$BR_CPU${BR_CNTFRQ:+,cntfrq=$BR_CNTFRQ}" -smp "$BR_SMPN" -m "$BR_MEM"
           -nodefaults -display none -serial stdio -no-reboot
           -kernel "$kc" -initrd "$(br_c "$initrd")" ${dtbargs[@]+"${dtbargs[@]}"} -append "$cmdline")
  [ "$BR_ICOUNT" = 1 ] && q+=("${BR_ICOUNT_ARGS[@]}")
  q+=(${BR_QDEV[@]+"${BR_QDEV[@]}"} ${BR_EXTRA_QEMU[@]+"${BR_EXTRA_QEMU[@]}"})

  # QEMU identity: version line + sha256 and mtime of the binary. The shared volume is rebuilt
  # whenever the device model changes, so every log names the exact build it ran on.
  local qver qbin
  docker volume inspect "$BR_QEMU_VOLUME" >/dev/null 2>&1 || die "cannot run QEMU from volume $BR_QEMU_VOLUME (no such docker volume)"
  qbin=$(drun -v "$BR_QEMU_VOLUME:/qemu-build:ro" -- sh -c \
         'b=/qemu-build/install/bin/qemu-system-aarch64; echo "$(sha256sum "$b" | cut -c1-16) built $(date -u -r "$b" +%FT%TZ)"; "$b" --version | head -n1' 2>/dev/null) ||
    die "cannot run QEMU from volume $BR_QEMU_VOLUME"
  qver=$(printf '%s\n' "$qbin" | sed -n 2p | tr -d '\r')
  qbin=$(printf '%s\n' "$qbin" | sed -n 1p)
  if [ "$dtb" != builtin ] && [ -f "$dtb.qemu" ] && [ "$(cat "$dtb.qemu")" != "$qver" ]; then
    log "WARNING: DTB dumped with '$(cat "$dtb.qemu")', running '$qver'"
  fi

  {
    echo "# bringup run $name ($kind)  $(date -u +%FT%TZ)"
    echo "# runner: stock/bringup/run-$kind.sh (lib.sh sha256 $(br_sha "$BR_DIR/lib.sh"))"
    echo "# kernel: $kc sha256 $(br_sha "$kh")"
    echo "# dtb: $([ "$dtb" = builtin ] && echo "QEMU built-in" || echo "$(br_c "$dtb") sha256 $(br_sha "$dtb")")"
    echo "# initramfs: $(br_c "$initrd") $(tail -n1 "$iolog" | sed 's/^\[initramfs\] //')"
    echo "# modules: $(grep -Evc '^[[:space:]]*(#|$)' "$ml" || true) ($(br_c "$ml"))"
    echo "# payload: ${BR_PAYLOAD/#$STAGEB_DIR\//}  transcript: $([ "$BR_TRANSCRIPT" = none ] && echo none || br_c "$BR_TRANSCRIPT")"
    echo "# qemu: $qver (volume $BR_QEMU_VOLUME, binary sha256 $qbin)  icount=$BR_ICOUNT topo=$BR_TOPO bdf=$BR_BDF smp=$BR_SMPN"
    printf '# cmd: qemu-system-aarch64'
    for a in "${q[@]}"; do case "$a" in *' '*) printf " '%s'" "$a" ;; *) printf ' %s' "$a" ;; esac; done; echo
  } > "$logf"
  if [ "$BR_DRYRUN" = 1 ]; then
    cat "$logf"; log "dry run: nothing started (log header in $logf)"; return 0
  fi

  log "run $name: $kind kernel, topo $BR_TOPO, icount=$BR_ICOUNT, timeout ${BR_TIMEOUT}s -> $logf"
  local t0 rc
  t0=$(date +%s)
  set +e
  QEMU_TIMEOUT="$BR_TIMEOUT" QEMU_VOLUME="$BR_QEMU_VOLUME" QEMU_CONTAINER_NAME="psl-stageb-br-$kind-$$" \
    bash "$STAGEB_DIR/qemu/run-qemu.sh" "${q[@]}" < /dev/null 2>&1 \
    | tr -d '\r\000' \
    | sed -u -E -e 's/(X\.509 cert .*: )[0-9a-f]{40}/\1<key-id>/' -e 's/<[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+>/<email>/g' >> "$logf"
  rc=${PIPESTATUS[0]}
  set -e
  br_verdict "$logf" "$rc" $(( $(date +%s) - t0 )) "$@"
}

# br_verdict LOG QEMU_RC WALL CHECKS...
br_verdict() {
  local logf=$1 rc=$2 wall=$3 c label re ok=1 done_line panic n
  shift 3
  {
    echo "[bringup] exit=$rc wall=${wall}s"
    done_line=$(grep -a -m1 '^psl-init: done' "$logf" || true)
    panic=$(grep -a -c 'Kernel panic' "$logf" || true)
    echo "[bringup] init: ${done_line:-NO 'psl-init: done' line}"
    echo "[bringup] kernel panic lines: $panic"
    [ -n "$done_line" ] && [ "$panic" = 0 ] && [ "$rc" = 0 ] || ok=0
    for c in "$@"; do
      label=${c%%|*}; re=${c#*|}
      n=$(grep -a -E -c -- "$re" "$logf" || true)
      echo "[bringup] info $label: $([ "$n" -gt 0 ] && echo "yes ($n lines)" || echo no)"
    done
    for re in ${BR_EXPECT[@]+"${BR_EXPECT[@]}"}; do
      n=$(grep -a -E -c -- "$re" "$logf" || true)
      if [ "$n" -gt 0 ]; then echo "[bringup] expect OK ($n lines): $re"; else echo "[bringup] expect MISSING: $re"; ok=0; fi
    done
    if [ "$BR_TRANSCRIPT" != none ] && [ -f "$BR_TRANSCRIPT" ]; then
      echo "[bringup] transcript: $(br_c "$BR_TRANSCRIPT") $(wc -l < "$BR_TRANSCRIPT" | tr -d ' ') lines sha256 $(shasum -a 256 "$BR_TRANSCRIPT" | cut -d' ' -f1)"
    elif [ "$BR_TRANSCRIPT" != none ]; then
      echo "[bringup] transcript: missing ($BR_TRANSCRIPT)"
    fi
    echo "[bringup] verdict=$([ "$ok" = 1 ] && echo PASS || echo FAIL)"
  } >> "$logf"
  grep -a '^\[bringup\]' "$logf" >&2
  [ "$rc" = 124 ] && return 124
  [ "$ok" = 1 ] || return 3
  return 0
}
