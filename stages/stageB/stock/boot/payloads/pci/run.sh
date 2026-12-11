#!/bin/sh
# Experiment 07 payload: PCI on QEMU virt - enumeration, BAR placement (incl.
# 128 MiB and 512 MiB 64-bit prefetchable BARs of ivshmem-plain), MSI / MSI-X
# capability state and the interrupts the MSI controller delivered.
echo "== kernel messages: host bridge, ECAM, windows, BAR assignment, MSI controller"
dmesg | grep -E 'pci-host-generic|root bus resource|pci 0000:00:0[0-9]\.0: (\[|BAR)|ITS|GICv2m|MSI|xhci_hcd|no space|failed to assign' | cut -c1-200

echo "== devices (vendor:device, class, driver)"
for d in /sys/bus/pci/devices/*; do
	drv=-
	[ -L "$d/driver" ] && drv=$(basename "$(readlink "$d/driver")")
	echo "${d##*/} $(cat "$d/vendor"):$(cat "$d/device") class=$(cat "$d/class") driver=$drv"
done

echo "== capabilities (psl-pci)"
psl-pci

echo "== MSI vectors per device (/sys/bus/pci/devices/*/msi_irqs)"
for d in /sys/bus/pci/devices/*; do
	[ -d "$d/msi_irqs" ] || continue
	v=""
	for i in "$d"/msi_irqs/*; do v="$v ${i##*/}=$(cat "$i")"; done
	echo "${d##*/}: $(ls "$d/msi_irqs" | wc -l) vectors:$v"
done

echo "== /proc/interrupts (MSI / PCI lines)"
grep -E 'CPU0|MSI|xhci|PCI' /proc/interrupts

echo "== BAR sizes (from /sys/bus/pci/devices/*/resource)"
for d in /sys/bus/pci/devices/*; do
	i=0
	while read -r start end flags; do
		if [ "$end" != 0x0000000000000000 ]; then
			size=$(( end - start + 1 ))
			echo "${d##*/} res$i start=$start size=$(printf 0x%x "$size") flags=$flags"
		fi
		i=$((i + 1))
	done < "$d/resource"
done

echo "== /proc/iomem (PCI part)"
grep -E -i 'pci|0000:00' /proc/iomem

echo "== USB (xhci root hubs: proves the controller is operational)"
ls /sys/bus/usb/devices 2>&1
exit 0
