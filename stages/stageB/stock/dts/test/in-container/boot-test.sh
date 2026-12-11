#!/bin/bash
# Runs inside psl-stageb-base (see ../boot-test.sh).  Boots a kernel on QEMU virt with the
# DTB from make-virt-dtb.sh (+ selftest-nodes.dtsi) and checks what the kernel made of it.
#   KIND=stock|stagea|stageb  kernel under test (stageb = out/kernel/base/Image)
#   TOPO=0|1|2         PSL_PCI_TOPO of copro-nodes.dtsi
#   QEMU=debian|pinned EP=testdev|vivian       QEMU binary / PCI function in the Vivian slot
#   MODULES="a b c"    stock modules to insmod at the end (stock kernel only), "" = none
set -uo pipefail
T=/stageb/stock/dts
KIND=${KIND:-stock}
TOPO=${TOPO:-0}
QEMU=${QEMU:-debian}
EP_KIND=${EP:-testdev}
TIMEOUT=${TIMEOUT:-420}
case $QEMU in
  debian) QEMU_BIN=qemu-system-aarch64; SUFFIX="";;
  pinned) QEMU_BIN=/qemu-build/install/bin/qemu-system-aarch64; SUFFIX="-pinned";;
  *) echo "unknown QEMU=$QEMU" >&2; exit 2;;
esac
case $EP_KIND in
  testdev) EP_DEV=pci-testdev; EP_ID=0x1b36:0x0005;;
  vivian)  EP_DEV=vivian-ep;   EP_ID=0x1e93:0x100b; SUFFIX="$SUFFIX-vivian";;
  *) echo "unknown EP=$EP_KIND" >&2; exit 2;;
esac
MODULES=${MODULES-bd_event hmd_pm copro_pm}
O=/stageb/out/dts/test
LOG=/stageb/logs/p0-dt-boot-$KIND-topo$TOPO$SUFFIX.log
mkdir -p "$O"
case $KIND in
  stock)  KERNEL=/fw/boot/boot/kernel;;
  stagea) KERNEL=/stagea/out/test-kernel/Image; MODULES="";;
  stageb) KERNEL=/stageb/out/kernel/base/Image; MODULES="";;
  *) echo "unknown KIND=$KIND" >&2; exit 2;;
esac
[ -f "$KERNEL" ] || { echo "kernel not found: $KERNEL" >&2; exit 2; }
exec > >(tee "$LOG") 2>&1
echo "## p0-dt boot test: kernel=$KIND ($KERNEL) PSL_PCI_TOPO=$TOPO endpoint=$EP_DEV  $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "## $("$QEMU_BIN" --version | head -1) ($QEMU_BIN)"

# ---- 1. DTB
DTB=$O/virt-copro-test-topo$TOPO$SUFFIX.dtb
bash $T/make-virt-dtb.sh --qemu "$QEMU_BIN" -o "$DTB" -i $T/test/selftest-nodes.dtsi -D "PSL_PCI_TOPO=$TOPO" || exit 1
MACH_ARGS=$(cat "$DTB.args")

# ---- 2. initramfs (built in the container's own filesystem: device nodes need mknod)
R=$(mktemp -d /tmp/psl-dt-rootfs.XXXXXX)
mkdir -p "$R"/{bin,sbin,dev,proc,sys,tmp,lib/modules}
cp /bin/busybox "$R/bin/busybox"
for a in $("$R/bin/busybox" --list); do [ "$a" = busybox ] || ln -sf busybox "$R/bin/$a"; done
mknod -m 600 "$R/dev/console" c 5 1
mknod -m 666 "$R/dev/null" c 1 3
mknod -m 600 "$R/dev/kmsg" c 1 11
mknod -m 600 "$R/dev/ttyAMA0" c 204 64
install -m 755 $T/test/initramfs/init "$R/init"
if [ -n "$MODULES" ]; then
  mkdir -p "$R/lib/modules/psl-test"
  for m in $MODULES; do
    cp "/fwfs/vendor_dlkm/lib/modules/$m.ko" "$R/lib/modules/psl-test/" || exit 1
  done
  echo "$MODULES" > "$R/lib/modules/psl-test/order"
fi
INITRD=$O/initramfs-$KIND-topo$TOPO$SUFFIX.cpio.gz
( cd "$R" && find . | LC_ALL=C sort | cpio -o -H newc --quiet | gzip -9 ) > "$INITRD"
rm -rf "$R"
echo "## initramfs: $(stat -c %s "$INITRD") bytes, modules: ${MODULES:-none}"

# ---- 3. PCI topology: same shape as copro-nodes.dtsi PSL_PCI_TOPO (defaults PSL_RP_DEV=1,
#         PSL_EP_DEV=2); $EP_DEV plays the Vivian function
case $TOPO in
  2) PCI=(-device pcie-root-port,id=rp0,bus=pcie.0,addr=1.0,chassis=1
          -device x3130-upstream,id=usp0,bus=rp0
          -device xio3130-downstream,id=dsp1,bus=usp0,addr=1.0,chassis=2,slot=1
          -device xio3130-downstream,id=dsp2,bus=usp0,addr=2.0,chassis=3,slot=2
          -device $EP_DEV,bus=dsp2,addr=0.0); EP=0000:04:00.0;;
  1) PCI=(-device pcie-root-port,id=rp0,bus=pcie.0,addr=1.0,chassis=1
          -device $EP_DEV,bus=rp0,addr=0.0); EP=0000:01:00.0;;
  0) PCI=(-device $EP_DEV,bus=pcie.0,addr=0x2); EP=0000:00:02.0;;
esac
APPEND="console=ttyAMA0 earlycon kasan=off panic=-1 psl.dt-test=1"
# shellcheck disable=SC2086
set -- "$QEMU_BIN" $MACH_ARGS -accel tcg,thread=multi -display none -nic none -no-reboot \
  -serial stdio -monitor none -kernel "$KERNEL" -initrd "$INITRD" -dtb "$DTB" -append "$APPEND" "${PCI[@]}"
echo "## run: $*"
echo "## ---------------- serial console ----------------"
t0=$(date +%s)
timeout "$TIMEOUT" "$@" < /dev/null
rc=$?
rm -f "$INITRD"   # holds copies of stock modules; rebuilt on every run
echo
echo "## ---------------- end of serial console (qemu rc=$rc, $(( $(date +%s) - t0 )) s) ----------------"

# ---- 4. checks on the captured log
python3 - "$LOG" "$EP" "$APPEND" "$KIND" "$MODULES" "$EP_ID" "$TOPO" <<'PY'
import re, sys
log, ep, append, kind, modules, ep_id, topo = sys.argv[1:8]
txt = open(log, errors="replace").read().replace("\r", "")
res = []
def check(name, ok, detail=""):
    res.append(ok)
    print("CHECK %-44s %s%s" % (name, "PASS" if ok else "FAIL", "  " + detail if detail else ""))
def val(key):
    m = re.search(r"^%s: (.*)$" % re.escape(key), txt, re.M)
    return m.group(1).strip() if m else None

check("guest reached end of core checks", "PSL-DT-TEST: core-done" in txt)
check("QEMU replaced /chosen/bootargs by -append", val("chosen/bootargs") == append, repr(val("chosen/bootargs")))
check("/chosen/copro_bootargs kept", val("chosen/copro_bootargs") == "dev_w cdt=0xB", repr(val("chosen/copro_bootargs")))
check("QEMU set initrd start/end", (val("chosen/linux,initrd-start") or "(absent)") != "(absent)",
      "%s..%s" % (val("chosen/linux,initrd-start"), val("chosen/linux,initrd-end")))
check("/memory@40000000 = 2 GiB", val("memory@40000000/reg") == "00000000400000000000000080000000", repr(val("memory@40000000/reg")))
check("psci method hvc", val("psci/method") == "hvc")

nodes = re.findall(r"^DTNODE (\S+) compatible=\[(.*?)\] status=\[(.*?)\]$", txt, re.M)
pdevs = {m[1]: (m[0], m[2]) for m in re.findall(r"^PDEV (\S+) of_node=(\S+) driver=(\S+)$", txt, re.M)}
soc = [n for n in nodes if n[0].startswith("/soc/")]
check("copro nodes visible under /soc", len(soc) >= 20, "%d nodes" % len(soc))
want = [n for n in nodes if n[1].strip() not in ("", "(absent)") and n[2].strip() != "disabled"
        and not n[0].startswith("/reserved-memory/")]
missing = [n[0] for n in want if n[0] not in pdevs]
check("platform device for every enabled node", not missing and len(want) > 0,
      "%d/%d%s" % (len(want) - len(missing), len(want), " missing: " + " ".join(missing) if missing else ""))
dis = [n[0] for n in nodes if n[2].strip() == "disabled"]
check("no platform device for disabled nodes", all(d not in pdevs for d in dis) and len(dis) == 2, " ".join(dis))
names = {v[0] for v in pdevs.values()}
for expect in ("f0000000.bytedance,copro_pcie_dev", "soc:copro,virtio_a55_vdev", "soc:a55_ipc", "soc:copro,lite_queue",
               "soc:copro_pm", "soc:hmd_power_manager"):
    check("device name %s" % expect, expect in names)

pci = {m[0]: m for m in re.findall(r"^PCIDEV (\S+) id=(\S+) class=(\S+) of_node=(\S+) driver=(\S+)$", txt, re.M)}
e = pci.get(ep)
want_node = {"0": "/pcie@10000000/pcie_0x400@2,0", "1": "/pcie@10000000/pcie_rp/pcie_0x400@0,0",
             "2": "/pcie@10000000/pcie_rp/pcie_0x100@0,0/pcie_0x210@2,0/pcie_0x400@0,0"}[topo]
check("endpoint %s is %s" % (ep, ep_id), bool(e) and e[1] == ep_id, e[1] if e else "device not found")
check("endpoint %s has of_node %s" % (ep, want_node), bool(e) and e[3] == want_node,
      e[3] if e else "device not found; have: " + " ".join(sorted(pci)))
check("endpoint node has memory-region, no qcom,iommu-group",
      bool(re.search(r"^EPNODE props: .*\bmemory-region\b", txt, re.M)) and
      not re.search(r"^EPNODE props: .*qcom,iommu-group", txt, re.M),
      (re.search(r"^EPNODE props: .*$", txt, re.M) or ["no EPNODE line"])[0])
check("CMA pool for copro_mem_region created", bool(re.search(r"created CMA memory pool at .*size 32 MiB", txt)),
      (re.search(r"DMESG .*created CMA memory pool.*", txt) or [""])[0] if re.search(r"created CMA memory pool", txt) else "")
check("stub pinctrl probed (pinctrl-single)", bool(re.search(r"^PINCTRL-DEV .*pinctrl", txt, re.M)))
check("stub pinctrl state applied (reg 0x7c = 0x5a)", bool(re.search(r"^PINS pin 31 .* 0000005a", txt, re.M)),
      (re.search(r"^PINS pin 31 .*$", txt, re.M) or [""])[0])
check("stub gpio line driven by regulator-fixed", bool(re.search(r"^GPIO .*psl-selftest.*out\s+hi", txt, re.M)),
      (re.search(r"^GPIO .*psl-selftest.*$", txt, re.M) or [""])[0])
check("virt PL061 registered as gpiochip", bool(re.search(r"^GPIO gpiochip\d+: .*9030000\.pl061", txt, re.M)))
defer = re.findall(r"^DEFERRED (.*)$", txt, re.M)
check("no deferred platform devices", not defer, "; ".join(defer))
links = re.findall(r"^DEVLINK (\S+) status=(\S*)$", txt, re.M)
check("supplier device links of copro consumers exist", len(links) >= 3, "%d links" % len(links))
if ep != "0000:00:02.0":   # PSL_PCI_TOPO=0 has no PCIe port, hence no MSI user in this test
    check("PCI MSI through the ITS in use (port services)", bool(re.search(r"^IRQ-MSI .*ITS-PCI-MSI", txt, re.M)),
          (re.search(r"^IRQ-MSI .*ITS-PCI-MSI.*$", txt, re.M) or [""])[0][:110])
check("no kernel oops/panic", not re.search(r"Kernel panic|Internal error|Unable to handle kernel|BUG:", txt))
if modules.strip():
    for m in modules.split():
        check("insmod %s" % m, ("INSMOD %s ok" % m) in txt)
    for dev, drv in (("soc:hmd_power_manager", "hmd_pm"), ("soc:copro_pm", "copro_pm")):
        b = re.search(r"^BIND %s driver=(\S+)$" % re.escape(dev), txt, re.M)
        if drv in modules.split():
            check("stock driver bound to %s" % dev, bool(b) and b.group(1) != "-", b.group(1) if b else "no BIND line")
print("RESULT %s: %d/%d checks passed" % (kind, sum(res), len(res)))
sys.exit(0 if all(res) else 1)
PY
