/* SPDX-License-Identifier: GPL-2.0 */
/*
 * psl_vv_rsc.h - layout and validation of the Vivian A55 resource table
 * (region 15, BAR4+0x6500000, 8 KiB) used by psl_vivian_virtio (B3).
 *
 * Specification: docs/p0-dep-copro_virtio.md 3.1-3.4 and (C)2,
 * docs/device-spec.md 8.2-8.3, docs/driver-plan.md 5 step 1.
 *
 * The parser works on a snapshot (plain bytes copied out of the table) so
 * that every check is done on the same values that are used afterwards:
 * the table is device memory and the remote may change it at any time.
 * Pure C without kernel calls: test/rsc_test.c compiles it in userspace
 * (it defines the few types below before including this file).
 */
#ifndef _PSL_VV_RSC_H
#define _PSL_VV_RSC_H

#ifdef __KERNEL__
#include <linux/rpmsg.h>
#include <linux/types.h>
#endif

/* Entry 0 starts at offset 0 (AP stride 0x378; only entry 0 is used). */
#define PSL_VV_RSC_CNT			0x000	/* s32 cvdev_cnt */
#define PSL_VV_RSC_CHAN_NUM		0x008	/* s32 chan_num */
#define PSL_VV_RSC_SHM_PHYS		0x010	/* u64 vdev_shm_phys (log only) */
#define PSL_VV_RSC_SHM_SIZE		0x018	/* u64 shm_size (log only) */
#define PSL_VV_RSC_PEER_DOMAIN		0x020	/* u32 */
#define PSL_VV_RSC_PEER_EP		0x024	/* u32, unused by the AP */
#define PSL_VV_RSC_PEER_TX_CHAN		0x028	/* u32: AP receive channel (4,c) */
#define PSL_VV_RSC_PEER_RX_CHAN		0x02c	/* u32: AP kick channel (2,c) */
#define PSL_VV_RSC_CHANS		0x030	/* {char name[32]; u32 src, dst;} */
#define PSL_VV_RSC_CHAN_STRIDE		0x028
#define PSL_VV_RSC_CHAN_NAME_LEN	32
#define PSL_VV_RSC_STATUS		0x170	/* u8 virtio status, owned by the AP */
#define PSL_VV_RSC_NUM			0x174	/* u32 vring num (read at find_vqs) */
#define PSL_VV_RSC_ALIGN		0x178	/* u32 vring align (read at find_vqs) */
/* vring[i] = {u64 dma, u64 da, u64 va, u32 num, u32 align}, i = 0, 1 */
#define PSL_VV_RSC_VRING_DMA(i)		(0x180 + 0x20 * (i))	/* u64, written */
#define PSL_VV_RSC_VRING_NUM_ALIGN(i)	(0x198 + 0x20 * (i))	/* 2 x u32, one 64-bit store */
#define PSL_VV_RSC_BUFS_DMA		0x1c0	/* u64, written at DRIVER_OK */
#define PSL_VV_RSC_BUFS_LEN		0x1d8	/* u32, written at DRIVER_OK */
#define PSL_VV_RSC_MIN_SIZE		0x1e0	/* region must cover all of the above */

/* Bytes copied out of the table before parsing: header + 8 channels + num/align. */
#define PSL_VV_RSC_SNAP_LEN		0x180

/* Limits (docs/driver-plan.md 5 step 1; stock accepts chan_num 9, which overlaps 0x170). */
#define PSL_VV_MAX_CHANS		8
#define PSL_VV_PEER_DOMAIN_A55		4	/* -> kick domain 2, notify (4, tx_chan) */
#define PSL_VV_PEER_DOMAIN_SH		1	/* SH variant: not supported yet */
#define PSL_VV_MAX_RX_CHAN		2	/* (2,0..2) have memory-mode rings */
#define PSL_VV_MAX_NUM			0x200
#define PSL_VV_MIN_ALIGN		4
/* extra bound (not in the spec): keeps vring_size() far from overflow */
#define PSL_VV_MAX_ALIGN		0x1000

enum psl_vv_rsc_err {
	PSL_VV_RSC_OK = 0,
	PSL_VV_RSC_E_SHORT,		/* snapshot shorter than PSL_VV_RSC_SNAP_LEN */
	PSL_VV_RSC_E_CNT,		/* cvdev_cnt < 1 */
	PSL_VV_RSC_E_CHAN_NUM,		/* chan_num < 0 or > 8 */
	PSL_VV_RSC_E_DOMAIN_SH,		/* peer_domain 1 (SH variant) */
	PSL_VV_RSC_E_DOMAIN,		/* peer_domain not 4 */
	PSL_VV_RSC_E_TX_CHAN,		/* peer_ipc_tx_chan != 0 */
	PSL_VV_RSC_E_RX_CHAN,		/* peer_ipc_rx_chan > 2 */
	PSL_VV_RSC_E_NUM,		/* num not a power of two or > 0x200 */
	PSL_VV_RSC_E_ALIGN,		/* align not a power of two, < 4 or > 4096 */
	PSL_VV_RSC_E_MAX
};

struct psl_vv_rsc {
	s32 cvdev_cnt;
	u32 chan_num;
	u64 shm_phys;
	u64 shm_size;
	u32 peer_domain;
	u32 peer_ep;
	u32 peer_tx_chan;
	u32 peer_rx_chan;
	u32 num;
	u32 align;
	struct rpmsg_channel_info chans[PSL_VV_MAX_CHANS];
};

static inline const char *psl_vv_rsc_strerror(int e)
{
	switch (e) {
	case PSL_VV_RSC_OK:		return "ok";
	case PSL_VV_RSC_E_SHORT:	return "table too short";
	case PSL_VV_RSC_E_CNT:		return "cvdev_cnt < 1";
	case PSL_VV_RSC_E_CHAN_NUM:	return "chan_num outside 0..8";
	case PSL_VV_RSC_E_DOMAIN_SH:	return "peer_domain 1 (SH variant) not supported";
	case PSL_VV_RSC_E_DOMAIN:	return "peer_domain is not 4";
	case PSL_VV_RSC_E_TX_CHAN:	return "peer_ipc_tx_chan is not 0";
	case PSL_VV_RSC_E_RX_CHAN:	return "peer_ipc_rx_chan outside 0..2";
	case PSL_VV_RSC_E_NUM:		return "vring num not a power of two <= 0x200";
	case PSL_VV_RSC_E_ALIGN:	return "vring align not a power of two in 4..4096";
	default:			return "unknown";
	}
}

static inline u32 psl_vv_ld32(const u8 *p)
{
	return (u32)p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24;
}

static inline u64 psl_vv_ld64(const u8 *p)
{
	return (u64)psl_vv_ld32(p) | (u64)psl_vv_ld32(p + 4) << 32;
}

static inline int psl_vv_pow2(u32 x)
{
	return x && !(x & (x - 1));
}

/* Vring geometry check; also used at find_vqs time, when num/align are re-read. */
static inline int psl_vv_vring_geom_check(u32 num, u32 align)
{
	if (!psl_vv_pow2(num) || num > PSL_VV_MAX_NUM)
		return PSL_VV_RSC_E_NUM;
	if (!psl_vv_pow2(align) || align < PSL_VV_MIN_ALIGN || align > PSL_VV_MAX_ALIGN)
		return PSL_VV_RSC_E_ALIGN;
	return PSL_VV_RSC_OK;
}

/*
 * Parses and validates entry 0 of a snapshot of len bytes; on success fills
 * *r and returns PSL_VV_RSC_OK, otherwise returns an enum psl_vv_rsc_err and
 * leaves *r partially filled (for the error message). All checks happen
 * before anything is used (p0-dep-copro_virtio.md (C)2): the stock driver
 * traps (panic) on chan_num > 9 and wedges on unusable peer fields, here
 * every case is an error the remote can fix by republishing the table and
 * sending 0xa55 again. Channel names are copied like the stock snprintf
 * ("%s" into 32 bytes): at most 31 bytes up to the first NUL, NUL terminated.
 */
static inline int psl_vv_rsc_parse(const u8 *t, unsigned long len, struct psl_vv_rsc *r)
{
	s32 chan_num;
	u32 i, j;
	int e;

	if (len < PSL_VV_RSC_SNAP_LEN)
		return PSL_VV_RSC_E_SHORT;
	r->cvdev_cnt = (s32)psl_vv_ld32(t + PSL_VV_RSC_CNT);
	chan_num = (s32)psl_vv_ld32(t + PSL_VV_RSC_CHAN_NUM);
	r->chan_num = 0;
	r->shm_phys = psl_vv_ld64(t + PSL_VV_RSC_SHM_PHYS);
	r->shm_size = psl_vv_ld64(t + PSL_VV_RSC_SHM_SIZE);
	r->peer_domain = psl_vv_ld32(t + PSL_VV_RSC_PEER_DOMAIN);
	r->peer_ep = psl_vv_ld32(t + PSL_VV_RSC_PEER_EP);
	r->peer_tx_chan = psl_vv_ld32(t + PSL_VV_RSC_PEER_TX_CHAN);
	r->peer_rx_chan = psl_vv_ld32(t + PSL_VV_RSC_PEER_RX_CHAN);
	r->num = psl_vv_ld32(t + PSL_VV_RSC_NUM);
	r->align = psl_vv_ld32(t + PSL_VV_RSC_ALIGN);

	if (r->cvdev_cnt < 1)
		return PSL_VV_RSC_E_CNT;
	if (chan_num < 0 || chan_num > PSL_VV_MAX_CHANS)
		return PSL_VV_RSC_E_CHAN_NUM;
	if (r->peer_domain == PSL_VV_PEER_DOMAIN_SH)
		return PSL_VV_RSC_E_DOMAIN_SH;
	if (r->peer_domain != PSL_VV_PEER_DOMAIN_A55)
		return PSL_VV_RSC_E_DOMAIN;
	if (r->peer_tx_chan != 0)
		return PSL_VV_RSC_E_TX_CHAN;
	if (r->peer_rx_chan > PSL_VV_MAX_RX_CHAN)
		return PSL_VV_RSC_E_RX_CHAN;
	e = psl_vv_vring_geom_check(r->num, r->align);
	if (e)
		return e;

	r->chan_num = (u32)chan_num;
	for (i = 0; i < r->chan_num; i++) {
		const u8 *c = t + PSL_VV_RSC_CHANS + i * PSL_VV_RSC_CHAN_STRIDE;
		struct rpmsg_channel_info *ci = &r->chans[i];

		for (j = 0; j < sizeof(ci->name); j++)
			ci->name[j] = 0;
		for (j = 0; j < PSL_VV_RSC_CHAN_NAME_LEN - 1 && c[j]; j++)
			ci->name[j] = (char)c[j];
		ci->src = psl_vv_ld32(c + PSL_VV_RSC_CHAN_NAME_LEN);
		ci->dst = psl_vv_ld32(c + PSL_VV_RSC_CHAN_NAME_LEN + 4);
	}
	return PSL_VV_RSC_OK;
}

#endif /* _PSL_VV_RSC_H */
