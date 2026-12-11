/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: LiteQueue on the V side - COPRO table and queues,
 * AP instance (msg_id 0x22231308), produce, SlamDataQueue pose producer
 * (docs/device-spec.md section 13).
 * Owner: SERVICES. Status: IMPLEMENTED (table page, queues, produce, AP
 * instance + ap-queue, pose producer, hooks).
 *
 * COPRO table: V:0x2_13c0_0000, 128 x 48 bytes {char name[32]; u32 e_sz;
 * u32 e_cnt; u64 addr (V address)}; I/O region + backing registered here
 * (AP reads counted, AP writes logged "A lq W lqtbl+0x.. sym=e<i>.<field>").
 * Queue buffers from V:0x2_13c0_2000, page-aligned, round_up(e_sz*e_cnt +
 * 0x40, 4096); +0 u32 wr_idx (initially 3), slots from +0x40. Writes go
 * through vivian_vspace_ram_ptr() with smp_wmb() between slot and wr_idx.
 * AP instance: handler for 0x22231308 registered with
 * vivian_ipc_register_msgid(); reply {0x22231308, 0, 0, 0, 0x10000021} on
 * (4,2) with vivian_ipc_send() (length per hook lq-reply-len).
 * Logs "S lq lq op=create|destroy|ap-instance|produce name= e_sz= e_cnt=
 * addr= wr=", producer events as cls B (full list in vivian-lq.c).
 * Hook replies: produce "ok <n>" / "no-queue" / "unknown" (copro-sim
 * "produce %63s %u"); create-queue "ok" / "full" / "invalid"; ap-queue
 * "ok" / "no-instance" / "full" / "invalid" / "error"; pose on|off "ok";
 * lq-reply-len <n> "ok": the next reply carries ceil(n/4) words (1..7; the
 * IPC transport cannot carry more than 28 bytes, n > 28 sends 7 words and
 * logs X lq-reply-len).
 * Link down drops the AP instance (and its queue list); COPRO table and
 * queues are Vivian memory and survive. QEMU reset empties everything and
 * re-creates TestQueue.
 */

#ifndef HW_MISC_VIVIAN_LQ_H
#define HW_MISC_VIVIAN_LQ_H

#include "vivian-types.h"

#define VIVIAN_LQ_ENTRIES       128
#define VIVIAN_LQ_ENTRY_SIZE    48
#define VIVIAN_LQ_NAME_LEN      32
#define VIVIAN_LQ_HDR           0x40
#define VIVIAN_LQ_INIT_WR_IDX   3
#define VIVIAN_LQ_SLAM_ESZ      0x190
#define VIVIAN_LQ_SLAM_NAME     "SlamDataQueue"
#define VIVIAN_LQ_TEST_NAME     "TestQueue"     /* pre-created at reset */
#define VIVIAN_LQ_TEST_ESZ      0x40
#define VIVIAN_LQ_TEST_ECNT     8
#define VIVIAN_LQ_AP_REPLY_W4   0x10000021u     /* result 1, cmd 2, type reply */

typedef struct VivianLqInfo {
    char name[VIVIAN_LQ_NAME_LEN + 1];
    uint32_t e_sz;
    uint32_t e_cnt;
    uint64_t va;                /* V address of the queue buffer */
    unsigned index;             /* COPRO table entry */
    bool cleared;               /* entry zeroed by the AP (ioctl 0x6c03) */
} VivianLqInfo;

VivianLQ *vivian_lq_new(VivianEPState *s);
bool vivian_lq_realize(VivianLQ *lq, Error **errp);
void vivian_lq_reset(VivianLQ *lq);     /* pre-creates TestQueue (0x40 x 8) */
/* unrealize: stop the pose producer timer (safe on a never-realized module) */
void vivian_lq_stop_timers(VivianLQ *lq);
void vivian_lq_free(VivianLQ *lq);

/*
 * Creates COPRO queue name (or reuses / rewrites the entry of an existing
 * or cleared one; wr_idx reset to 3). Returns the table index, -ENOSPC
 * (table or buffer space full, hook reply "full"), -EINVAL.
 */
int vivian_lq_create(VivianLQ *lq, const char *name, uint32_t e_sz,
                     uint32_t e_cnt);
/*
 * COPRO-table queue whose buffer is RAM at the fixed V address va (64-byte
 * aligned, outside the queue area; the sensor-hub SRAM of imu_raw_q). Logs
 * "op=create ... ext=1" (reuse=1 / rewrite=1). An existing ext queue of the
 * same name with another geometry or address is re-registered (buffer
 * zeroed, wr_idx 3). Table index, -EINVAL (no RAM there, name of a non-ext
 * queue), -ENOSPC (table full).
 */
int vivian_lq_create_at(VivianLQ *lq, const char *name, uint32_t e_sz,
                        uint32_t e_cnt, uint64_t va);
/*
 * Writes n caller-built element images (e_sz bytes each, back to back in
 * elems) to consecutive slots of COPRO queue name (else of the queue of that
 * name in the AP instance) and stores wr_idx once at the end; *first_slot
 * (may be NULL) = slot of image 0. Logs nothing. n, -ENOENT, -EIO.
 */
int vivian_lq_put(VivianLQ *lq, const char *name, const uint8_t *elems,
                  uint32_t e_sz, uint32_t n, uint32_t *first_slot);
/* Index and *out (may be NULL), or -ENOENT (also for cleared entries). */
int vivian_lq_lookup(VivianLQ *lq, const char *name, VivianLqInfo *out);
/*
 * Produces n copro-sim pattern elements (COPRO queue first, then a queue of
 * the AP instance); n (capped at INT_MAX), -ENOENT ("no-queue"), -EIO (no V
 * RAM / DMA failure).
 */
int vivian_lq_produce(VivianLQ *lq, const char *name, unsigned n);
/* Tracking START (true) / STOP, DEINIT (false), from brpc_tracking_svr. */
void vivian_lq_set_tracking(VivianLQ *lq, bool started);
/* Hook "pose on|off" / property pose-producer. */
void vivian_lq_set_pose(VivianLQ *lq, bool on);
/*
 * Hook "ap-queue": queue inside the AP instance (buffer page-aligned after
 * the AP table at +0x2000, entry index = next free, addr = AP DMA address,
 * wr_idx 3, written by DMA); 0, -ENODEV (no instance), -ENOSPC, -EINVAL,
 * -EIO.
 */
int vivian_lq_ap_queue(VivianLQ *lq, const char *name, uint32_t e_sz,
                       uint32_t e_cnt);

#endif /* HW_MISC_VIVIAN_LQ_H */
