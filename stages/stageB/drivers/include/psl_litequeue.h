/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * psl_litequeue.h - in-kernel LiteQueue reader API of psl_litequeue (B5).
 *
 * Specification: docs/b8-driver.md section 3 (this API),
 * docs/b8-sensor-spec.md 2.6 (queue format as seen by a reader),
 * docs/device-spec.md 13.
 *
 *	h = psl_litequeue_open("some_q");
 *	psl_litequeue_info(h, &info);
 *	n = psl_litequeue_read(h, buf, sizeof(buf));	// whole elements
 *	psl_litequeue_close(h);
 *
 * A handle reads the elements produced after it was opened (its read index
 * starts at the queue's write index). It never keeps the queue memory
 * alive by itself: once the LiteQueue instance it was opened on is gone
 * (offline, link down, driver unbound) reads return -ENODEV and the owner
 * closes the handle. Process context; the functions never wait for the
 * driver's table lock (they try it), so they can be called with the
 * caller's own locks held, also from the open() of a misc device. Nothing
 * here is called by psl_litequeue itself.
 */
#ifndef _PSL_LITEQUEUE_H
#define _PSL_LITEQUEUE_H

#include <linux/types.h>

#define PSL_LITEQUEUE_NAME_LEN	32

struct psl_lq_handle;

/**
 * struct psl_litequeue_info - table entry of an open queue
 * @name:	queue name
 * @e_sz:	element (slot) size in bytes
 * @e_cnt:	number of slots
 * @addr:	raw address of the entry (Vivian physical or AP DMA address)
 */
struct psl_litequeue_info {
	char name[PSL_LITEQUEUE_NAME_LEN];
	u32 e_sz;
	u32 e_cnt;
	u64 addr;
};

/**
 * psl_litequeue_open() - open a queue by name for reading
 * @name:	queue name (at most 31 characters)
 *
 * Looks the name up like the OPEN ioctl of /dev/lq (AP table first, then
 * the COPRO table).
 *
 * Return: the handle or an ERR_PTR: -EINVAL (name), -ENODEV (LiteQueue
 * offline), -EBUSY (link stalled), -EAGAIN (the tables are busy, e.g. an
 * online / offline transition: try again), -ENOENT (no such queue), -ERANGE
 * (the entry's geometry or address is not usable), -ENOMEM.
 */
struct psl_lq_handle *psl_litequeue_open(const char *name);

/**
 * psl_litequeue_close() - close a handle
 * @h:		handle; NULL and ERR_PTR values are ignored
 */
void psl_litequeue_close(struct psl_lq_handle *h);

/**
 * psl_litequeue_info() - geometry of an open queue (as read at open)
 * @h:		handle
 * @info:	result
 */
void psl_litequeue_info(const struct psl_lq_handle *h,
			struct psl_litequeue_info *info);

/**
 * psl_litequeue_read() - copy unread elements out of the queue
 * @h:		handle
 * @buf:	destination
 * @size:	its size in bytes; size / e_sz elements are read at most
 *
 * Return: number of elements copied (0: nothing unread, or the tables are
 * busy right now: the elements stay queued), or -ENODEV (the instance the
 * handle was opened on is gone), -EBUSY (link stalled), -EIO (the queue's
 * write index is out of range, e.g. link down).
 */
int psl_litequeue_read(struct psl_lq_handle *h, void *buf, size_t size);

#endif /* _PSL_LITEQUEUE_H */
