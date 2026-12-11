#!/bin/bash
# Runs inside psl-stageb-base. Finds out what QEMU's virt machine changes in a user-supplied -dtb.
# Method: build a user DTB with deliberately wrong/marked nodes, let QEMU load it with
# "-machine dumpdtb=..." (the dump is taken after QEMU's fix-ups) and diff user vs. dumped.
set -euo pipefail
T=/stageb/stock/dts
O=/stageb/out/dts/override-test${OUT_SUFFIX:-}
KERNEL=${KERNEL:-/fw/boot/boot/kernel}
QEMU_BIN=${QEMU_BIN:-qemu-system-aarch64}
MACH=${MACH:-virt,gic-version=3}
COMMON=(-cpu max -display none -nic none)
mkdir -p "$O"; cd "$O"
rm -f ./*.dtb ./*.dts

echo "## qemu: $("$QEMU_BIN" --version | head -1) ($QEMU_BIN)"
echo "## machine: $MACH  kernel: $KERNEL"

q() { # q <dump-file> [extra qemu args...]
  local dump=$1; shift
  "$QEMU_BIN" -machine "$MACH,dumpdtb=$dump" "${COMMON[@]}" "$@" 2>&1 | sed 's/^/   qemu: /' || true
}

# 1. reference: machine-generated DTB (-smp 2 -m 2G)
q ref.dtb -smp 2 -m 2G
dtc -q -I dtb -O dts -o ref.dts ref.dtb

# 2. user DTB = ref + marks
cat ref.dts - > user.dts <<'DTS'

/* ---- deliberately wrong / marked content (override test) ---- */
/ {
	psl-marker = "user-dtb";

	memory@40000000 {
		reg = <0x00 0x40000000 0x00 0x10000000>;	/* 256 MiB: wrong on purpose */
		psl-marker;
	};

	memory@90000000 {				/* bogus second bank */
		device_type = "memory";
		reg = <0x00 0x90000000 0x00 0x10000000>;
	};

	memory-controller@1 {				/* name merely starts with "memory" */
		compatible = "psl,not-ram";
	};

	chosen {
		bootargs = "bootargs-from-user-dtb";
		linux,initrd-start = <0x00 0x11110000>;
		linux,initrd-end = <0x00 0x22220000>;
		kaslr-seed = <0x00 0x00>;
		rng-seed = <0x01 0x02>;
		psl-marker;
	};

	psci {
		method = "smc";				/* wrong on purpose (machine uses hvc) */
		cpu_on = <0x1234>;
		psl-marker;
	};

	cpus {
		cpu@1 {
			psl-marker;
		};

		cpu@7 {					/* does not exist in the machine */
			device_type = "cpu";
			compatible = "arm,cortex-a57";
			enable-method = "psci";
			reg = <0x07>;
		};
	};

	reserved-memory {
		#address-cells = <0x02>;
		#size-cells = <0x02>;
		ranges;

		psl-test@50000000 {
			reg = <0x00 0x50000000 0x00 0x100000>;
			no-map;
		};
	};

	psl-extra {
		compatible = "psl,test";
	};
};

/delete-node/ &{/pl031@9010000};			/* does QEMU put machine nodes back? */
/delete-node/ &{/fw-cfg@9020000};
DTS
dtc -q -I dts -O dtb -o user.dtb user.dts
head -c 4096 /dev/zero > initrd.bin

run_case() { # name, description, qemu args...
  local name=$1 desc=$2; shift 2
  echo
  echo "### case $name: $desc"
  echo "    args: $*"
  q "post-$name.dtb" "$@"
  if [ -s "post-$name.dtb" ]; then
    python3 $T/dtdiff.py user.dtb "post-$name.dtb" | sed 's/^/    /' || true
  else
    echo "    (no DTB dumped)"
  fi
}

run_case A "kernel + initrd + append, same -m/-smp as the DTB" \
  -smp 2 -m 2G -dtb user.dtb -kernel "$KERNEL" -initrd initrd.bin -append "append-from-qemu-cmdline"
run_case B "kernel only: no -initrd, no -append" \
  -smp 2 -m 2G -dtb user.dtb -kernel "$KERNEL"
run_case C "different machine size than the DTB describes (-m 1G -smp 1)" \
  -smp 1 -m 1G -dtb user.dtb -kernel "$KERNEL" -append "x"
run_case D "no -kernel at all" \
  -smp 2 -m 2G -dtb user.dtb
run_case E "extra PCI devices on the command line (root port + nvme-less test device)" \
  -smp 2 -m 2G -dtb user.dtb -kernel "$KERNEL" -append "x" \
  -device pcie-root-port,id=rp0,chassis=1 -device pci-testdev,bus=rp0

echo
echo "### case F: the DTB as the guest sees it (CPU stopped at reset, guest RAM dumped with pmemsave)"
echo "    dumpdtb is taken before machine reset; seeds are refreshed by a reset hook, so look at guest RAM"
# HMP parses the size argument as an expression: an absolute path would be read as a division
printf 'pmemsave 0x48000000 0x800000 ram.bin\nquit\n' | \
  "$QEMU_BIN" -machine "$MACH" "${COMMON[@]}" -smp 2 -m 2G -S -monitor stdio -serial none \
    -dtb user.dtb -kernel "$KERNEL" -initrd initrd.bin -append "append-from-qemu-cmdline" >/dev/null 2>&1 || true
python3 - "$O/ram.bin" user.dtb <<'PY'
import struct, sys
sys.path.insert(0, "/stageb/stock/dts")
from fdtlib import Tree, fmt_value
ram = open(sys.argv[1], "rb").read()
user = Tree(open(sys.argv[2], "rb").read())
off = ram.find(b"\xd0\x0d\xfe\xed")
if off < 0:
    print("    no FDT found in the dumped range"); sys.exit(0)
size = struct.unpack(">I", ram[off + 4:off + 8])[0]
g = Tree(ram[off:off + size])
print("    FDT found at guest address 0x%x, totalsize %d" % (0x48000000 + off, size))
for prop in ("kaslr-seed", "rng-seed", "bootargs", "linux,initrd-start", "linux,initrd-end"):
    u = user.find("/chosen").props.get(prop); v = g.find("/chosen").props.get(prop)
    print("    /chosen/%s: user %s -> guest %s%s" % (prop, fmt_value(u) if u is not None else "(absent)",
          fmt_value(v) if v is not None else "(absent)", "" if u != v else "   (unchanged)"))
PY
rm -f "$O/ram.bin"

echo
echo "### machine-generated DTB: what changes with machine options (ref = virt,gic-version=3 -smp 2 -m 2G)"
for v in "its=off" "highmem=off" "virtualization=on" "secure=on" "mte=on" "acpi=off" "gic-version=2"; do
  case $v in gic-version=2) m="virt,$v";; *) m="$MACH,$v";; esac
  echo "--- -machine $m"
  "$QEMU_BIN" -machine "$m,dumpdtb=alt.dtb" "${COMMON[@]}" -smp 2 -m 2G 2>&1 | sed 's/^/   qemu: /' || true
  python3 $T/dtdiff.py ref.dtb alt.dtb | grep -v -E 'kaslr-seed|rng-seed' | cut -c1-260 | sed 's/^/    /' || true
done
echo "--- -smp 4 -m 4G"
q alt.dtb -smp 4 -m 4G
python3 $T/dtdiff.py ref.dtb alt.dtb | grep -v -E 'kaslr-seed|rng-seed' | cut -c1-260 | sed 's/^/    /' || true
echo "--- two dumps of the same machine (seeds)"
q ref2.dtb -smp 2 -m 2G
python3 $T/dtdiff.py ref.dtb ref2.dtb | cut -c1-200 | sed 's/^/    /' || true
rm -f alt.dtb
echo "## done"
