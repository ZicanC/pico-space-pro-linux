/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * psl_sensor.h - sensor path of the Vivian coprocessor (stage B8): user ABI
 * constants, the service protocol and the helpers psl_copro_sensor.ko
 * exports to psl_copro_als.ko.
 *
 * Specification (clean room): docs/b8-sensor-spec.md sections 2 and 3;
 * design: docs/b8-driver.md.
 *
 * Three building blocks, shared by the sensor nodes and the ALS node:
 *  - ring:    the memory a device node hands to user space with mmap(): a
 *             0xc0-byte header and elem_cnt slots, overwritten in a circle
 *             by one kernel writer, polled by user space.
 *  - session: one client of the remote service "sensor_vivian_svr": LiteRPC
 *             connection, OPEN_CHANNEL / CONFIG / CLOSE_CHANNEL, and the
 *             LiteQueue the service names in its OPEN reply.
 *  - link:    online / offline of the LiteRPC domain, turned into "drop the
 *             session" and "set it up again 100 ms later".
 */
#ifndef _PSL_SENSOR_H
#define _PSL_SENSOR_H

#include <linux/build_bug.h>
#include <linux/mutex.h>
#include <linux/notifier.h>
#include <linux/types.h>
#include <linux/workqueue.h>

struct device;
struct vm_area_struct;
struct psl_literpc_client;
struct psl_lq_handle;

/* ------------------------------------------------------------ user ABI */

/*
 * ioctl numbers are compared as plain values (spec 3.1): the size field of
 * the encoding does not match the argument size.
 */
#define PSL_SNS_IOC_SET_POLL_US	0x40016d01U	/* arg: __u32 *, microseconds */
#define PSL_SNS_IOC_GET_RING	0x80016d02U	/* arg: struct psl_sns_ring_info * */
#define PSL_SNS_IOC_CONFIG	0x40016d08U	/* arg: struct psl_sns_config * */

/**
 * struct psl_sns_config - argument of PSL_SNS_IOC_CONFIG
 * @type:	sensor type
 * @pad:	unused
 * @rate:	sampling rate in Hz * 1024; 0 switches the type off
 * @q:		type specific parameters
 */
struct psl_sns_config {
	__u32 type;
	__u32 pad;
	__u64 rate;
	__u32 q[4];
};

/**
 * struct psl_sns_ring_info - result of PSL_SNS_IOC_GET_RING
 * @map_size:	bytes that can be mapped
 * @elem_cnt:	number of slots
 * @elem_size:	bytes per slot
 */
struct psl_sns_ring_info {
	__u32 map_size;
	__u32 elem_cnt;
	__u32 elem_size;
};

/**
 * struct psl_sns_ring_hdr - start of the mapped ring (0xc0 bytes)
 * @rsv0:	always 0
 * @elem_cnt:	number of slots
 * @wr_cnt:	slots written so far; incremented before a slot is written
 * @wr_pos:	position of the next slot to write; updated after a slot was
 *		copied completely. Only @wr_pos - @base is meaningful: the byte
 *		offset of that slot from the first one
 * @base:	position of slot 0
 * @map_size:	size of the whole mapping
 * @rsv1:	always 0
 * @elem_size:	bytes per slot
 * @rsv2:	always 0
 */
struct psl_sns_ring_hdr {
	__u64 rsv0[2];
	__u32 elem_cnt;
	__u32 wr_cnt;
	__u64 wr_pos;
	__u64 base;
	__u64 map_size;
	__u64 rsv1[2];
	__u32 elem_size;
	__u8 rsv2[0x7c];
};

static_assert(sizeof(struct psl_sns_config) == 32);
static_assert(sizeof(struct psl_sns_ring_info) == 12);
static_assert(sizeof(struct psl_sns_ring_hdr) == 0xc0);

/* sensor types (spec 2.7) the drivers treat specially */
#define PSL_SNS_TYPE_ACCEL		1
#define PSL_SNS_TYPE_GYRO		2
#define PSL_SNS_TYPE_MAG		3
#define PSL_SNS_TYPE_CTRL_IMU		6
#define PSL_SNS_TYPE_TRACKER_IMU	7
#define PSL_SNS_TYPE_TRACKER_LAST	9
#define PSL_SNS_TYPE_KBD_IMU		10
#define PSL_SNS_TYPE_ALS_RAW		11
#define PSL_SNS_TYPE_FLICKER_RAW	12
#define PSL_SNS_TYPE_ALS		13
#define PSL_SNS_TYPE_FLICKER		14
#define PSL_SNS_TYPE_ALL		0xffffffffU	/* with rate 0: all off */

/* event layout: only what the kernel looks at */
#define PSL_SNS_EVT_TYPE_OFF		0x08
#define PSL_SNS_EVT_SIZE		152	/* imu_raw_q payload */
#define PSL_SNS_EVT_SLOT		0xc0	/* ... and its queue slot */
#define PSL_SNS_ALS_EVT_SIZE		4992	/* flick_data_q payload and slot */

/* ------------------------------------------------------------------ ring */

struct psl_sns_ring;

struct psl_sns_ring *psl_sns_ring_alloc(u32 elem_size, u32 elem_cnt);
void psl_sns_ring_free(struct psl_sns_ring *ring);
/* One writer at a time (caller's lock); elem holds elem_size bytes. */
void psl_sns_ring_push(struct psl_sns_ring *ring, const void *elem);
void psl_sns_ring_info(const struct psl_sns_ring *ring,
		       struct psl_sns_ring_info *info);
/* mmap() rules of spec 3.1; the mapping stays valid after psl_sns_ring_free(). */
int psl_sns_ring_mmap(struct psl_sns_ring *ring, struct vm_area_struct *vma);

/* --------------------------------------------------------------- session */

/**
 * struct psl_sns_chan_cfg - what kind of channel a driver opens
 * @flick:		the "flick" channel (processed ALS / flicker results)
 * @is_ap:		is_ap word of the OPEN request
 * @is_ddr:		is_ddr byte of the OPEN request
 * @e_sz:		element size announced in the OPEN request
 * @strict_client_id:	a negative client id in the OPEN reply fails the start
 * @lq_e_sz:		slot size the queue must have (0: any up to @lq_e_sz_max)
 * @lq_e_sz_max:	largest slot the driver's element buffer can take
 * @lq_retry_min_us:	sleep between attempts to open the queue, lower bound
 * @lq_retry_max_us:	... and upper bound
 */
struct psl_sns_chan_cfg {
	bool flick;
	u32 is_ap;
	u8 is_ddr;
	u32 e_sz;
	bool strict_client_id;
	u32 lq_e_sz;
	u32 lq_e_sz_max;
	unsigned int lq_retry_min_us;
	unsigned int lq_retry_max_us;
};

/* Why psl_sns_session_start() failed; the drivers map these to errno values. */
enum psl_sns_start_res {
	PSL_SNS_START_OK = 0,
	PSL_SNS_START_NO_SERVICE,	/* could not connect to the service */
	PSL_SNS_START_RPC,		/* OPEN_CHANNEL: no reply */
	PSL_SNS_START_NO_QUEUE_NAME,	/* reply without a (terminated) queue name */
	PSL_SNS_START_CLIENT_ID,	/* negative client id (strict_client_id) */
	PSL_SNS_START_QUEUE,		/* the named queue cannot be opened / used */
	PSL_SNS_START_ELEM_SIZE,	/* its slot size is not lq_e_sz */
};

/**
 * struct psl_sns_session - one client of the sensor service
 * @dev:	for messages
 * @cfg:	channel kind
 * @clt:	LiteRPC connection; NULL: no session (owner's lock)
 * @chl_id:	channel id of the last OPEN reply (owner's lock)
 * @client_id:	client id of the last OPEN reply that carried a valid one
 * @data_lock:	protects @lq against the reader
 * @lq:		the service's queue; NULL: none
 *
 * The owner serialises start / config / stop / drop with its own lock;
 * psl_sns_session_read() may run concurrently with all of them.
 */
struct psl_sns_session {
	struct device *dev;
	const struct psl_sns_chan_cfg *cfg;
	struct psl_literpc_client *clt;
	u32 chl_id;
	u32 client_id;
	struct mutex data_lock;		/* lq against the reader */
	struct psl_lq_handle *lq;
};

void psl_sns_session_init(struct psl_sns_session *s, struct device *dev,
			  const struct psl_sns_chan_cfg *cfg);
/* Connect, OPEN_CHANNEL, open the queue. Nothing is left behind on failure. */
enum psl_sns_start_res psl_sns_session_start(struct psl_sns_session *s);
/* CONFIG. 0 when the service replied, -ENOTCONN without session, else the RPC error. */
int psl_sns_session_config(struct psl_sns_session *s, u32 type, u64 rate,
			   const u32 p[4]);
/* CONFIG(all off), close the queue, CLOSE_CHANNEL, disconnect. */
void psl_sns_session_stop(struct psl_sns_session *s);
/* The domain went offline: forget queue and connection without any RPC. */
void psl_sns_session_drop(struct psl_sns_session *s);
/* Whole elements read into buf, 0 if none, negative errno (-ENOTCONN: no queue). */
int psl_sns_session_read(struct psl_sns_session *s, void *buf, size_t size);

static inline bool psl_sns_session_active(const struct psl_sns_session *s)
{
	return !!s->clt;
}

/* ------------------------------------------------------------------ link */

/**
 * struct psl_sns_link_ops - what a driver does on domain events
 * @down:	the domain went offline (process context, no RPC possible)
 * @up:		100 ms after it came online: set the session up again if the
 *		driver needs one; a non-zero result is retried every second,
 *		five attempts in all
 */
struct psl_sns_link_ops {
	void (*down)(void *priv);
	int (*up)(void *priv);
};

/**
 * struct psl_sns_link - domain event handling of one driver
 * @nb:		LiteRPC notifier
 * @down_work:	runs @ops->down
 * @up_work:	runs @ops->up
 * @ops:	driver callbacks
 * @priv:	their argument
 * @tries:	@ops->up attempts since the last online event
 * @down:	offline event seen and no online event since
 */
struct psl_sns_link {
	struct notifier_block nb;
	struct work_struct down_work;
	struct delayed_work up_work;
	const struct psl_sns_link_ops *ops;
	void *priv;
	unsigned int tries;
	bool down;
};

int psl_sns_link_init(struct psl_sns_link *link,
		      const struct psl_sns_link_ops *ops, void *priv);
void psl_sns_link_exit(struct psl_sns_link *link);

static inline bool psl_sns_link_down(const struct psl_sns_link *link)
{
	return READ_ONCE(link->down);
}

#endif /* _PSL_SENSOR_H */
