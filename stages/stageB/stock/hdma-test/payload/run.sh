#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# Payload of stock/bringup/b6-hdma-demo.sh (stage B6, configuration a): state of the stock
# copro_hdma module, then the test script /payload/script against
# /sys/kernel/debug/psl_copro_hdma_test (stock/hdma-test/psl_copro_hdma_test), then the result
# lines and the kernel messages of the HDMA modules.
# Script lines ('#' comments and blank lines ignored):
#   cmd <text>     write <text> to psl_copro_hdma_test/cmd (in a child process)
#   at <seconds>   wait until the guest uptime is at least <seconds>
#   stall 0|1      psl_copro_testctl/stall (only when that module is loaded)
#   say <text>     print a marker line
say() { echo "b6-hdma: $*"; }
up() { cut -d' ' -f1 /proc/uptime; }
T=/sys/kernel/debug/psl_copro_hdma_test

say "start uptime=$(up) cpus=$(grep -c ^processor /proc/cpuinfo)"
for m in copro_pcie copro_pm copro_hdma psl_copro_hdma_test; do
	[ -d /sys/module/$m ] && say "module $m loaded" || say "module $m NOT loaded"
done
say "platform driver copro-pcie-hdma: $(ls /sys/bus/platform/drivers/copro-pcie-hdma 2>/dev/null | grep -v -e bind -e uevent | tr '\n' ' ')"
say "dma devices: $(ls /sys/class/dma 2>/dev/null | tr '\n' ' ')"
say "interrupts:"
grep -e 'dw-edma' /proc/interrupts | sed 's/^/b6-hdma:   /'
if [ ! -e $T/cmd ]; then
	say "no $T/cmd: only the load state is reported"
else
	say "copro_hdma_state=$(cat $T/state)"
	[ -f /payload/script ] && while read -r op rest; do
		case "$op" in
		''|'#'*) ;;
		cmd)
			sh -c 'echo "$1" > "$2"' sh "$rest" $T/cmd 2>/tmp/b6-err
			say "cmd [$rest] rc=$? $(tr '\n' ' ' < /tmp/b6-err)"
			;;
		at)
			while [ "$(cut -d. -f1 /proc/uptime)" -lt "$rest" ]; do sleep 1; done
			say "at $rest"
			;;
		stall)
			echo "$rest" > /sys/kernel/debug/psl_copro_testctl/stall 2>/dev/null
			say "stall $rest rc=$?"
			;;
		say) say "$rest" ;;
		*) say "unknown script line: $op $rest" ;;
		esac
	done < /payload/script
	say "results:"
	cat $T/result
fi
say "interrupts after:"
grep -e 'dw-edma' /proc/interrupts | sed 's/^/b6-hdma:   /'
say "kernel messages of the HDMA modules:"
dmesg | grep -a -i -e hdma -e edma -e 'copro_dma' -e 'Unable to handle' -e 'CFI failure' -e 'stalled' | grep -v psl_copro_hdma_test: | tail -n 80
say "done uptime=$(up)"
exit 0
