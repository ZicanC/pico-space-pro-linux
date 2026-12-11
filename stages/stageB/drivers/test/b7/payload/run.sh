#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# Payload of drivers/test/b7/run-boot.sh: the Vivian boot stage, then the unchanged P3 "cli"
# reference payload (installed next to this file as /payload/run-cli.sh).
#   1. find the psl_vivian_boot device (sysfs attributes of psl_vivian.boot.<n>)
#   2. MODE=manual only: autoboot is off and the loader's first request is waiting in the
#      request slot; try the hardware "reset" (must fail: stubs), choose the slot, set the
#      appended command line through sysfs, write "boot"
#   3. wait for state booted / failed, print the state as section UT B7BOOT (stable text:
#      compared between repetitions and configurations) and the driver's kernel messages as
#      section UT B7KLOG
#   4. run the cli payload: the stack must come up after the handover exactly as without a
#      boot stage
# /payload/b7-params: MODE=auto|manual, SLOT=a|b, CMDLINE='...', WAIT=<seconds>, and for the
# fault phase (step 5) FAULTS=1, FAULT_SCRIPT, FAULT_REQUESTS, FAULT_ITEMS.
. /payload/common.sh
. /payload/b7-params
F=$UT_TMP/b7boot.txt
D=""
i=0
while [ $i -lt 300 ]; do
	D=$(ls -d /sys/bus/auxiliary/devices/psl_vivian.boot.* 2>/dev/null | head -n 1)
	[ -n "$D" ] && [ -e "$D/state" ] && break
	usleep 100000; i=$((i + 1))
done
{
	echo "mode=$MODE"
	echo "device=$(basename "${D:-none}")"
	if [ -n "$D" ] && [ "$MODE" = manual ]; then
		echo "state_before=$(cat "$D/state")"
		echo "hw=$(cat "$D/hw")"
		(echo cold > "$D/reset") 2> /dev/null; echo "reset_cold_rc=$?"
		(echo bogus > "$D/slot") 2> /dev/null; echo "slot_bogus_rc=$?"
		echo "$SLOT" > "$D/slot"; echo "slot_rc=$?"
		printf '%s\n' "$CMDLINE" > "$D/cmdline_append"; echo "cmdline_append_rc=$?"
		(echo 2 > "$D/boot") 2> /dev/null; echo "boot_bogus_rc=$?"
		echo "1 120" > "$D/boot"; echo "boot_rc=$?"
	fi
	i=0
	while [ -n "$D" ] && [ $i -lt $((WAIT * 10)) ]; do
		case "$(cat "$D/state")" in booted|failed) break ;; esac
		usleep 100000; i=$((i + 1))
	done
	if [ -n "$D" ]; then
		for a in state slot slot_used last_error last_status stats boot_info hw; do
			echo "$a=$(cat "$D/$a")"
		done
		echo "cmdline_bytes=$(wc -c < "$D/cmdline")"
		echo "cmdline=$(cat "$D/cmdline")"
		for n in sbl spl c_ddr uboot kernel scp_fw; do
			g=$D/img_$n
			echo "img_$n version=$(cat "$g/version") bytes_sent=$(cat "$g/bytes_sent") requests=$(cat "$g/requests") status=$(cat "$g/status")"
		done
		echo "dma_channels=$(ls /sys/class/dma 2> /dev/null | wc -l)"
	fi
} > "$F" 2>&1
ut_section B7BOOT "$F"
dmesg | grep -E 'psl_vivian\.boot|psl_vivian_boot' | sed 's/^\[[^]]*\] //' > "$UT_TMP/b7klog.txt"
ut_section B7KLOG "$UT_TMP/b7klog.txt"
echo "b7-boot: state=$(cat "$D/state" 2> /dev/null) after $i polls"
sh /payload/run-cli.sh
rc=$?
[ "${FAULTS:-0}" = 1 ] || exit $rc

# 5. FAULTS=1: with the stack up, the loader is started again through sim_ctl (model hook
#    x-boot-restart) with a script that mixes what the driver must refuse or ignore (image 6,
#    an unknown command, command 4, a status other than 1) with a repeated image and DR1 bits
#    25:24; the driver opens a second session by itself. Section UT B7FAULT.
sc() { timeout 15 /payload/bin/p3-simctl "$*" 2>&1 | sed 's/^simctl: //'; }
G=$UT_TMP/b7fault.txt
{
	echo "restart: $(sc "x-boot-restart $FAULT_SCRIPT")"
	i=0
	while [ $i -lt 600 ]; do
		case "$(cat "$D/stats")" in "requests=$FAULT_REQUESTS "*)
			[ "$(cat "$D/state")" = booted ] && break ;;
		esac
		usleep 100000; i=$((i + 1))
	done
	for a in state slot_used last_error last_status stats boot_info; do
		echo "$a=$(cat "$D/$a")"
	done
	for n in uboot kernel scp_fw; do
		g=$D/img_$n
		echo "img_$n bytes_sent=$(cat "$g/bytes_sent") requests=$(cat "$g/requests") status=$(cat "$g/status")"
	done
	usleep 300000
	echo "model: $(sc x-boot-state)"
	k=0
	while [ $k -lt "$FAULT_ITEMS" ]; do
		echo "item $k: $(sc "x-boot-result $k")"
		k=$((k + 1))
	done
} > "$G" 2>&1
ut_section B7FAULT "$G"
exit $rc
