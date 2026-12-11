/* SPDX-License-Identifier: GPL-2.0 WITH Linux-syscall-note */
/* ioctl interface of the stage B smoke-test module; shared with hello_test.c */
#ifndef HELLO_STAGEB_UAPI_H
#define HELLO_STAGEB_UAPI_H

#ifdef __KERNEL__
#include <linux/ioctl.h>
#include <linux/types.h>
#else
#include <stdint.h>
#include <sys/ioctl.h>
typedef uint32_t __u32;
typedef uint64_t __u64;
#endif

/* op: 0 = a + b, 1 = a ^ b, 2 = a * b; dispatched through a function-pointer table */
struct hello_xform {
	__u32 op;
	__u32 a;
	__u32 b;
	__u32 result;
};

struct hello_stats {
	__u64 opens;
	__u64 reads;
	__u64 writes;
	__u64 ioctls;
	__u64 works;	/* delayed-work executions */
	__u64 ticks;	/* timer callbacks */
	__u64 probes;	/* platform driver probe() calls */
	__u64 dma_ok;	/* 1 if the DMA API round trip in probe() succeeded */
};

#define HELLO_IOC_XFORM	_IOWR('h', 1, struct hello_xform)
#define HELLO_IOC_STATS	_IOR('h', 2, struct hello_stats)
/* queue the delayed work and arm the timer, wait until both have run */
#define HELLO_IOC_KICK	_IO('h', 3)

#endif
