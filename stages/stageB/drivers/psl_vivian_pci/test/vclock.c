// SPDX-License-Identifier: GPL-2.0
/*
 * vclock - print the guest's view of QEMU_CLOCK_VIRTUAL in seconds (CNTVCT_EL0 /
 * CNTFRQ_EL0; Linux enables EL0 access for the vDSO). Scenario files of vivian-ep
 * fire at absolute virtual milliseconds, while /proc/uptime starts later (on the
 * debug kernel several seconds later under -icount). Static aarch64 binary for
 * the test payload.
 */
#include <stdint.h>
#include <stdio.h>

int main(void)
{
	uint64_t cnt, frq;

	__asm__ volatile("isb; mrs %0, cntvct_el0" : "=r"(cnt));
	__asm__ volatile("mrs %0, cntfrq_el0" : "=r"(frq));
	if (!frq)
		return 1;
	printf("%llu.%06llu\n", (unsigned long long)(cnt / frq),
	       (unsigned long long)((cnt % frq) * 1000000ULL / frq));
	return 0;
}
