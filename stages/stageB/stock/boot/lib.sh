# shellcheck shell=bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Common helpers of the stock-boot experiments (sourced by the NN-*.sh scripts).
# shellcheck source=../../env.sh
source "$(dirname "${BASH_SOURCE[0]}")/../../env.sh"
stageb_docker_gate   # 原厂内核的启动实验，没有不用 Docker 的版本（drun 有的在管道里：开头就拦）
B="$STAGEB_DIR/stock/boot"         # these scripts
I="$STAGEB_DIR/initramfs"          # common initramfs builder
O="$OUT_DIR/stock-boot"            # build output (may contain stock modules: never distributed)
mkdir -p "$O/lists"

# run_exp NAME LIST PAYLOAD_DIR APPEND [extra qemu args ...]
#   builds out/stock-boot/NAME.cpio.gz from LIST (may be "") and PAYLOAD_DIR (may
#   be ""), boots the kernel with it, keeps logs/p0-stock-boot-NAME.log and
#   prints the per-module result table.
#   Environment: EXP_TIMEOUT (seconds, default 300), EXP_KERNEL (default: the
#   stock GKI Image), EXP_MACHINE (default: run-qemu.sh's virt,gic-version=3).
run_exp() {
  local name=$1 list=$2 payload=$3 append=$4
  shift 4
  local args=(-o "$O/$name.cpio.gz")
  [ -n "$list" ] && args+=(-m "$list")
  [ -n "$payload" ] && args+=(-p "$payload")
  "$I/build-initramfs.sh" "${args[@]}"
  local log="$LOG_DIR/p0-stock-boot-$name.log" ropt=()
  [ -n "${EXP_KERNEL:-}" ] && ropt+=(-k "$EXP_KERNEL")
  [ -n "${EXP_MACHINE:-}" ] && ropt+=(-M "$EXP_MACHINE")
  "$B/run-qemu.sh" ${ropt[@]+"${ropt[@]}"} -i "$O/$name.cpio.gz" -l "$log" -t "${EXP_TIMEOUT:-300}" -a "$append" -- "$@" || true
  report "$log"
}

# report LOG: one line per module, or the tail of the log if init did not finish
report() {
  local log=$1
  echo "== $(basename "$log"): $(tail -1 "$log")"
  if grep -aq 'psl-init: done' "$log"; then
    "$I/psl-section.sh" "$log" SUMMARY | tr '\n' ' '
    echo
    "$I/psl-section.sh" "$log" MODULES | awk -F'\t' '{ printf "  %2s %-26s %8s rc=%s %s\n", $1, $2, $3, $5, $6 }'
  else
    echo "  !! init did not finish (panic or timeout); last lines:"
    tail -25 "$log" | cut -c1-220
  fi
}

# closure_list OUT_NAME MODULE...: load order (modinfo depends= closure) of the
# given stock modules, written to out/stock-boot/lists/OUT_NAME.list
closure_list() {
  local out=$1
  shift
  drun -- python3 /stageb/stock/boot/modclosure.py --order-file "/stageb/out/stock-boot/lists/$out.list" "$@" > /dev/null
  echo "$O/lists/$out.list"
}

# virtio_io_files PREFIX: host side files for the virtio I/O payload
# (payloads/a-gki-virtio): PREFIX-in.img = read-only disk holding a tar archive,
# PREFIX-out.img = empty writable disk, PREFIX-hvc0.txt / PREFIX-vport.txt =
# virtconsole / virtserialport output.  Prints the matching QEMU arguments
# (one per line) on stdout.
virtio_io_files() {
  local p=$1
  drun -- bash -ec "
    cd /stageb/out/stock-boot
    rm -rf $p-in && mkdir $p-in
    echo 'hello from the host: file passed through virtio-blk as a tar archive' > $p-in/hello.txt
    tar -C $p-in -cf $p-in.img hello.txt && truncate -s 1M $p-in.img
    rm -rf $p-in
    truncate -s 0 $p-out.img && truncate -s 1M $p-out.img
    : > $p-hvc0.txt; : > $p-vport.txt
  " >&2
  printf '%s\n' \
    -drive "if=none,id=din,format=raw,readonly=on,file=$O/$p-in.img" -device virtio-blk-pci,drive=din,serial=pslin \
    -drive "if=none,id=dout,format=raw,file=$O/$p-out.img" -device virtio-blk-pci,drive=dout,serial=pslout \
    -device virtio-serial-pci \
    -chardev "file,id=vc0,path=$O/$p-hvc0.txt" -device virtconsole,chardev=vc0 \
    -chardev "file,id=vp0,path=$O/$p-vport.txt" -device virtserialport,chardev=vp0,name=psl.out
}

# virtio_io_check PREFIX LOG: append what the guest wrote to the host files to LOG
virtio_io_check() {
  local p=$1 log=$2
  {
    echo "-----BEGIN HOST CHECK-----"
    drun -- bash -c "
      cd /stageb/out/stock-boot
      echo '$p-out.img as tar:'; tar -tvf $p-out.img 2>&1; tar -xOf $p-out.img result.txt 2>&1
      echo '$p-hvc0.txt:'; cat $p-hvc0.txt
      echo '$p-vport.txt:'; cat $p-vport.txt
    " | tr -d '\r'
    echo "-----END HOST CHECK-----"
  } >> "$log"
  sed -n '/-----BEGIN HOST CHECK-----/,$p' "$log"
}
