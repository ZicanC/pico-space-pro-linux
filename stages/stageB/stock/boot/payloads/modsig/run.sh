#!/bin/sh
# Experiment 06 payload: taint state after the signature tests.
echo "== /proc/sys/kernel/tainted: $(cat /proc/sys/kernel/tainted)"
echo "== per-module taint flags (/sys/module/*/taint; empty = none)"
for m in /sys/module/*; do
	[ -e "$m/taint" ] && echo "${m##*/}: '$(cat "$m/taint")'"
done
echo "== sig_enforce: $(cat /sys/module/module/parameters/sig_enforce 2>&1)"
echo "== lockdown: $(cat /sys/kernel/security/lockdown 2>&1)"
exit 0
