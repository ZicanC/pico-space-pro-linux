/* SPDX-License-Identifier: GPL-2.0 WITH Linux-syscall-note */
/*
 * Shared between the smoke-test kernel modules and the userspace test program.
 */
#ifndef PSL_TEST_H
#define PSL_TEST_H

#include <linux/ioctl.h>
#include <linux/types.h>

#define PSL_TEST_DEVNAME	"psl_test"

struct psl_test_add {
	__s32 a;
	__s32 b;
	__s32 sum;	/* out */
};

/* Counters: one per kernel->module (or module->module) indirect call type. */
struct psl_test_stats {
	__u32 open;
	__u32 release;
	__u32 read;
	__u32 write;
	__u32 ioctl;
	__u32 mmap;
	__u32 poll;
	__u32 llseek;
	__u32 vm_open;
	__u32 vm_close;
	__u32 vm_fault;
	__u32 probe;
	__u32 remove;
	__u32 work;
	__u32 delayed_work;
	__u32 timer;
	__u32 hrtimer;
	__u32 kthread;
	__u32 tasklet;
	__u32 irq_work;
	__u32 rcu;
	__u32 notifier;
	__u32 sysfs_show;
	__u32 sysfs_store;
	__u32 param_set;
	__u32 param_get;
	__u32 debugfs_show;
	__u32 kernel_fn_ptr;	/* module -> kernel indirect calls */
	__u32 peer_fn_ptr;	/* module B -> module A indirect calls */
	__u32 reserved[3];
};

#define PSL_TEST_IOC_MAGIC	'P'
/* add two numbers through the symbol exported by module A */
#define PSL_TEST_IOC_ADD	_IOWR(PSL_TEST_IOC_MAGIC, 1, struct psl_test_add)
/* copy the counters to userspace */
#define PSL_TEST_IOC_STATS	_IOR(PSL_TEST_IOC_MAGIC, 2, struct psl_test_stats)
/*
 * Run the deferred-execution chain work -> timer -> hrtimer -> tasklet -> irq_work ->
 * kthread -> delayed work -> call_rcu and wait for it.  Returns 0 or -ETIMEDOUT.
 */
#define PSL_TEST_IOC_KICK	_IO(PSL_TEST_IOC_MAGIC, 3)
/* call kernel functions through function pointers (CFI check inside the module) */
#define PSL_TEST_IOC_CALL_KERNEL _IO(PSL_TEST_IOC_MAGIC, 4)
/* run the notifier chain that module B has subscribed to */
#define PSL_TEST_IOC_NOTIFY	_IOW(PSL_TEST_IOC_MAGIC, 5, __u32)

/* mmap offsets (in pages) */
#define PSL_TEST_MMAP_FAULT	0	/* page provided by vm_ops->fault */
#define PSL_TEST_MMAP_REMAP	1	/* page mapped with remap_pfn_range() */

#define PSL_TEST_PAGE_MAGIC	"psl-test-page"

#endif /* PSL_TEST_H */
