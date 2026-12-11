/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * psl_time_sync.h - in-kernel interface of the AP <-> Vivian time
 * synchronisation driver (psl_time_sync).
 *
 * Specification (clean room): docs/b8-timesync-spec.md 4.3 and 4.1.4.
 * Design: docs/b8-timesync-driver.md.
 *
 * Time bases: "qtimer ns" is the AP counter scaled by 625/12 (nanoseconds
 * when the counter runs at 19.2 MHz), "copro ns" is the Vivian clock.
 *
 *	qtimer_ns = copro_ns + copro_offset
 *	qtimer_ns = mcu_ns + mcu_offset		(valid once it is not 0)
 *
 * The functions are the four of the interface described in the
 * specification under names of this driver's own: a module built against
 * the other names needs a shim that exports those (with their symbol
 * versions) on top of these.
 */
#ifndef _PSL_TIME_SYNC_H
#define _PSL_TIME_SYNC_H

#include <linux/notifier.h>
#include <linux/types.h>

/* Notifier event: a new offset was measured; data is the struct below. */
#define PSL_TIMESYNC_EVT_OFFSET	1

/*
 * One measurement: the 32-byte payload of the netlink push (little endian
 * on the wire) and the data of PSL_TIMESYNC_EVT_OFFSET.
 */
struct psl_timesync_offset {
	s64 copro_offset;	/* box_qts - vts */
	u64 vts;		/* pulse on the Vivian clock, ns */
	u64 box_qts;		/* pulse on the AP counter, qtimer ns */
	s64 mcu_offset;		/* see docs/b8-timesync-spec.md 3.3 */
};

/*
 * Atomic notifier chain, called once per measurement after the netlink
 * push with PSL_TIMESYNC_EVT_OFFSET and a const struct psl_timesync_offset
 * that is valid only during the call. Process context, but the callbacks
 * run under rcu_read_lock() and must not sleep.
 */
int psl_timesync_register_notifier(struct notifier_block *nb);
int psl_timesync_unregister_notifier(struct notifier_block *nb);

/* *ts (copro ns) += current offset. 0, or -EINVAL for a NULL pointer. */
int psl_timesync_copro_to_qtimer_ns(u64 *ts);
/* Current offset (0 before the first measurement). 0 or -EINVAL. */
int psl_timesync_get_offset(s64 *offset);

#endif /* _PSL_TIME_SYNC_H */
