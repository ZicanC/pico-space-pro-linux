/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: split virtqueues, device side.
 * Specification: docs/device-spec.md section 9 (9.3 vq1 consumption, 9.4
 * vq0 delivery, 9.5 notifications, 9.6 rpmsg header). Interface: vivian-vq.h.
 *
 * Legacy virtio, little-endian, no EVENT_IDX, no INDIRECT (the AP only
 * negotiates ACCESS_PLATFORM). The ring layout is the standard split ring
 * (the same formula as Linux include/uapi/linux/virtio_ring.h vring_init()).
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/timer.h"
#include "vivian-ep.h"
#include "vivian-ipc.h"
#include "vivian-rpmsg.h"
#include "vivian-rsc.h"
#include "vivian-vq.h"
#include "vivian-vspace.h"

#define MOD "vivian-vq"

/* virtio split ring flags (virtio 1.x spec 2.7, legacy layout) */
#define VRING_DESC_F_NEXT           1
#define VRING_DESC_F_WRITE          2
#define VRING_DESC_F_INDIRECT       4
#define VRING_AVAIL_F_NO_INTERRUPT  1
#define VRING_DESC_SIZE             16
#define VRING_USED_ELEM_SIZE        8

#define VQ_NOTIFY_RETRY_MS          10

typedef struct VivianVring {
    uint64_t desc;              /* AP DMA addresses */
    uint64_t avail;
    uint64_t used;
    uint32_t num;
    uint16_t last_avail;        /* model private, from 0 (spec 9.2) */
    uint16_t used_idx;          /* model private, written to used.idx */
    bool broken;                /* index corruption: stop until vdev reset */
} VivianVring;

typedef struct VivianVdesc {
    uint64_t addr;
    uint32_t len;
    uint16_t flags;
    uint16_t next;
} VivianVdesc;

struct VivianVQ {
    VivianEPState *s;
    bool running;
    VivianVring q[2];
    uint64_t bufs_dma;
    uint32_t bufs_len;
    unsigned batch;             /* batch nesting depth */
    bool used_in_batch[2];      /* used entries written in this batch */
    bool held[2];               /* notification owed to the AP */
    QEMUTimer *retry;
};

static const char *vq_stream(unsigned q)
{
    return q ? VIVIAN_STREAM_VQ1 : VIVIAN_STREAM_VQ0;
}

static bool in_bufs(VivianVQ *vq, uint64_t addr, uint64_t len)
{
    uint64_t off = addr - vq->bufs_dma;

    return vq->bufs_len && addr >= vq->bufs_dma && off < vq->bufs_len &&
           len <= vq->bufs_len - off;
}

/* ------------------------------------------------------ notifications */

static void send_held(VivianVQ *vq)
{
    VivianEPState *s = vq->s;
    int i;

    if (!vq->running) {
        vq->held[0] = vq->held[1] = false;
        return;
    }
    if (!vivian_rsc_vq_notify_allowed(s->rsc)) {
        return;                 /* quiet window: vivian_vq_notify_flush later */
    }
    for (i = 1; i >= 0; i--) {  /* vq1 (completion) before vq0 (reply) */
        int r;

        if (!vq->held[i]) {
            continue;
        }
        r = vivian_ipc_notify(s->ipc, i == 0 ? 1 : 2, true);
        if (r == -VIV_EAGAIN) {
            if (!timer_pending(vq->retry)) {
                timer_mod(vq->retry, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) +
                          VQ_NOTIFY_RETRY_MS);
            }
            return;
        }
        vq->held[i] = false;
        if (r == 0) {
            VLOG_D(s->log, vq_stream(i), "notify", "q=%d", i);
        } else {
            VLOG_X(s->log, vq_stream(i), "vq-notify-fail", "q=%d err=%d", i,
                   r);
        }
    }
}

static void notify_retry_cb(void *opaque)
{
    send_held(opaque);
}

void vivian_vq_notify_flush(VivianVQ *vq)
{
    send_held(vq);
}

static void batch_begin(VivianVQ *vq)
{
    vq->batch++;
}

/*
 * End of a batch: one notification per queue that got used entries, unless
 * the AP set VRING_AVAIL_F_NO_INTERRUPT on that queue (spec 9.3 / 9.4).
 */
static void batch_end(VivianVQ *vq)
{
    int i;

    assert(vq->batch > 0);
    if (--vq->batch) {
        return;
    }
    for (i = 1; i >= 0; i--) {
        uint16_t flags;

        if (!vq->used_in_batch[i]) {
            continue;
        }
        vq->used_in_batch[i] = false;
        if (!vq->running ||
            !vivian_dma_ld16(vq->s, vq->q[i].avail, &flags, "vring")) {
            continue;
        }
        if (!(flags & VRING_AVAIL_F_NO_INTERRUPT)) {
            vq->held[i] = true;
        }
    }
    send_held(vq);
}

/* ---------------------------------------------------------- ring access */

/*
 * Takes the next available head of queue q. Returns 1 (*head set), 0 (ring
 * empty), -EIO (DMA failure) or -EINVAL (ring broken, X logged).
 */
static int pop_avail(VivianVQ *vq, unsigned q, uint16_t *head)
{
    VivianVring *r = &vq->q[q];
    uint16_t aidx;

    if (r->broken) {
        return -EINVAL;
    }
    if (!vq->running || !r->num) {
        return 0;                   /* stopped meanwhile (device reset) */
    }
    if (!vivian_dma_ld16(vq->s, r->avail + 2, &aidx, "vring")) {
        return -EIO;
    }
    if (aidx == r->last_avail) {
        return 0;
    }
    if ((uint16_t)(aidx - r->last_avail) > r->num) {
        VLOG_X(vq->s->log, vq_stream(q), "vq-avail",
               "q=%u idx=0x%x last=0x%x num=0x%x", q, aidx, r->last_avail,
               r->num);
        r->broken = true;
        return -EINVAL;
    }
    if (!vivian_dma_ld16(vq->s, r->avail + 4 + 2 * (r->last_avail % r->num),
                         head, "vring")) {
        return -EIO;
    }
    r->last_avail++;
    if (*head >= r->num) {
        VLOG_X(vq->s->log, vq_stream(q), "vq-head", "q=%u head=0x%x num=0x%x",
               q, *head, r->num);
        r->broken = true;
        return -EINVAL;
    }
    return 1;
}

static bool read_desc(VivianVQ *vq, unsigned q, uint16_t head, VivianVdesc *d)
{
    uint8_t b[VRING_DESC_SIZE];

    if (!vivian_dma_read(vq->s, vq->q[q].desc + VRING_DESC_SIZE * head, b,
                         sizeof(b), "vring")) {
        return false;
    }
    d->addr = ldq_le_p(b);
    d->len = ldl_le_p(b + 8);
    d->flags = lduw_le_p(b + 12);
    d->next = lduw_le_p(b + 14);
    return true;
}

/* used element first, then used.idx in a separate DMA call (spec 6.2, 9.3) */
static bool push_used(VivianVQ *vq, unsigned q, uint16_t head, uint32_t len)
{
    VivianVring *r = &vq->q[q];
    uint8_t e[VRING_USED_ELEM_SIZE];

    /*
     * Every DMA may have reset the device (e.g. the buffer write of a
     * delivery): never touch a stopped ring (num is 0 then).
     */
    if (!vq->running || !r->num) {
        return false;
    }
    stl_le_p(e, head);
    stl_le_p(e + 4, len);
    if (!vivian_dma_write(vq->s, r->used + 4 +
                          VRING_USED_ELEM_SIZE * (r->used_idx % r->num),
                          e, sizeof(e), "vring")) {
        return false;
    }
    r->used_idx++;
    if (!vq->running) {
        return false;
    }
    if (!vivian_dma_st16(vq->s, r->used + 2, r->used_idx, "vring")) {
        return false;
    }
    vq->used_in_batch[q] = true;
    return true;
}

static void log_used(VivianVQ *vq, unsigned q, uint16_t head, uint64_t addr,
                     uint32_t len)
{
    VivianStr b;

    VLOG_D(vq->s->log, vq_stream(q), "vq-used",
           "q=%u head=0x%x buf=%s len=0x%x", q, head,
           vivian_log_ap_addr(vq->s->log, addr, &b), len);
}

/* --------------------------------------------- vq1: AP -> V (spec 9.3) */

/* Returns false when processing must stop (DMA failure). */
static bool vq1_one(VivianVQ *vq, uint16_t head)
{
    VivianLog *log = vq->s->log;
    g_autofree uint8_t *msg = NULL;
    uint32_t used_len = 0;
    VivianVdesc d;
    VivianStr b;
    bool ok = false;

    if (!read_desc(vq, 1, head, &d)) {
        return false;
    }
    if (d.flags & VRING_DESC_F_NEXT) {
        /* next is a free-list leftover; only the first descriptor counts */
        VLOG_X(log, VIVIAN_STREAM_VQ1, "vq-chain", "q=1 head=0x%x next=0x%x",
               head, d.next);
    }
    if (d.flags & (VRING_DESC_F_WRITE | VRING_DESC_F_INDIRECT)) {
        VLOG_X(log, VIVIAN_STREAM_VQ1, "vq-flags", "q=1 head=0x%x flags=0x%x",
               head, d.flags);
    } else if (d.len < VIVIAN_RPMSG_HDR_LEN || d.len > VIVIAN_RPMSG_BUF_SIZE) {
        VLOG_X(log, VIVIAN_STREAM_VQ1, "vq-len", "q=1 head=0x%x len=0x%x",
               head, d.len);
    } else if (!in_bufs(vq, d.addr, d.len)) {
        VLOG_X(log, VIVIAN_STREAM_VQ1, "vq-addr",
               "q=1 head=0x%x addr=%s len=0x%x", head,
               vivian_log_ap_addr(log, d.addr, &b), d.len);
    } else {
        ok = true;
    }
    if (ok) {
        uint32_t src, dst;
        uint16_t hlen;

        msg = g_malloc(d.len);
        if (!vivian_dma_read(vq->s, d.addr, msg, d.len, "rpmsgbuf")) {
            return false;
        }
        src = ldl_le_p(msg);
        dst = ldl_le_p(msg + 4);
        hlen = lduw_le_p(msg + 12);
        if (hlen > d.len - VIVIAN_RPMSG_HDR_LEN) {
            VLOG_X(log, VIVIAN_STREAM_VQ1, "vq-hdr",
                   "q=1 head=0x%x hdr-len=0x%x len=0x%x", head, hlen, d.len);
        } else {
            used_len = d.len;
            vivian_rpmsg_rx(vq->s->rpmsg, src, dst,
                            msg + VIVIAN_RPMSG_HDR_LEN, hlen);
            if (!vq->running) {
                return false;   /* the endpoint reset the device meanwhile */
            }
        }
    }
    if (!push_used(vq, 1, head, used_len)) {
        return false;
    }
    log_used(vq, 1, head, d.addr, used_len);
    return true;
}

static void vq1_process(VivianVQ *vq)
{
    for (;;) {
        uint16_t head;
        int r = pop_avail(vq, 1, &head);

        if (r <= 0 || !vq1_one(vq, head) || !vq->running) {
            return;
        }
    }
}

/* --------------------------------------------- vq0: V -> AP (spec 9.4) */

int vivian_vq_deliver(VivianVQ *vq, uint32_t src, uint32_t dst,
                      const void *payload, size_t len)
{
    VivianLog *log = vq->s->log;
    g_autofree uint8_t *buf = NULL;
    uint16_t head;
    VivianVdesc d;
    VivianStr b;
    int r;

    if (len > VIVIAN_RPMSG_MTU) {
        VLOG_X(log, VIVIAN_STREAM_VQ0, "vq-len", "q=0 payload=0x%zx", len);
        return -EINVAL;
    }
    if (!vq->running) {
        return -VIV_EAGAIN;
    }
    r = pop_avail(vq, 0, &head);
    if (r == 0 || r == -EINVAL) {
        return -VIV_EAGAIN;         /* no buffer (or broken ring: wait for reset) */
    }
    if (r < 0 || !read_desc(vq, 0, head, &d)) {
        return -EIO;
    }
    if (!(d.flags & VRING_DESC_F_WRITE) ||
        (d.flags & (VRING_DESC_F_NEXT | VRING_DESC_F_INDIRECT))) {
        VLOG_X(log, VIVIAN_STREAM_VQ0, "vq-flags", "q=0 head=0x%x flags=0x%x",
               head, d.flags);
        if (!(d.flags & VRING_DESC_F_WRITE)) {
            return -EINVAL;
        }
    }
    if (d.len < VIVIAN_RPMSG_HDR_LEN + len) {
        VLOG_X(log, VIVIAN_STREAM_VQ0, "vq-len",
               "q=0 head=0x%x len=0x%x need=0x%zx", head, d.len,
               VIVIAN_RPMSG_HDR_LEN + len);
        return -EINVAL;
    }
    if (!in_bufs(vq, d.addr, d.len)) {
        VLOG_X(log, VIVIAN_STREAM_VQ0, "vq-addr",
               "q=0 head=0x%x addr=%s len=0x%x", head,
               vivian_log_ap_addr(log, d.addr, &b), d.len);
        return -EINVAL;
    }
    /* struct rpmsg_hdr, little-endian (spec 9.6) */
    buf = g_malloc0(VIVIAN_RPMSG_HDR_LEN + len);
    stl_le_p(buf, src);
    stl_le_p(buf + 4, dst);
    stl_le_p(buf + 8, 0);
    stw_le_p(buf + 12, len);
    stw_le_p(buf + 14, 0);
    if (len) {
        memcpy(buf + VIVIAN_RPMSG_HDR_LEN, payload, len);
    }
    batch_begin(vq);
    if (!vivian_dma_write(vq->s, d.addr, buf, VIVIAN_RPMSG_HDR_LEN + len,
                          "rpmsgbuf") ||
        !push_used(vq, 0, head, d.len)) {
        batch_end(vq);
        return -EIO;
    }
    log_used(vq, 0, head, d.addr, d.len);
    batch_end(vq);
    return 0;
}

/* ---------------------------------------------------------------- kick */

void vivian_vq_kick(VivianVQ *vq, uint32_t word)
{
    VivianLog *log = vq->s->log;

    if (!word || (word & ~3u)) {
        VLOG_X(log, VIVIAN_STREAM_VQ0, "vq-kick-bad", "word=0x%x", word);
        return;
    }
    batch_begin(vq);
    if (word & 1) {
        VLOG_S(log, VIVIAN_STREAM_VQ0, "kick", "q=0");
        if (vq->running) {
            vivian_rpmsg_tx_ready(vq->s->rpmsg);
        } else {
            VLOG_X(log, VIVIAN_STREAM_VQ0, "vq-kick-idle", "q=0");
        }
    }
    if (word & 2) {
        VLOG_S(log, VIVIAN_STREAM_VQ1, "kick", "q=1");
        if (vq->running) {
            vq1_process(vq);
        } else {
            VLOG_X(log, VIVIAN_STREAM_VQ1, "vq-kick-idle", "q=1");
        }
    }
    batch_end(vq);
}

static void kick_cb(void *opaque, uint32_t word)
{
    vivian_vq_kick(opaque, word);
}

/* ------------------------------------------------------------ start/stop */

void vivian_vq_start(VivianVQ *vq, const VivianVdevInfo *info)
{
    unsigned q;

    vivian_vq_stop(vq);
    for (q = 0; q < 2; q++) {
        VivianVring *r = &vq->q[q];
        uint64_t align = info->align;

        r->num = info->num;
        r->desc = info->vring_dma[q];
        r->avail = r->desc + (uint64_t)VRING_DESC_SIZE * r->num;
        r->used = (r->avail + 6 + 2ULL * r->num + align - 1) & ~(align - 1);
    }
    vq->bufs_dma = info->bufs_dma;
    vq->bufs_len = info->bufs_len;
    vq->running = true;
    batch_begin(vq);
    vq1_process(vq);            /* spec 9.3: scan once at activation */
    if (vq->running) {
        vivian_rpmsg_tx_ready(vq->s->rpmsg);
    }
    batch_end(vq);
}

void vivian_vq_stop(VivianVQ *vq)
{
    vq->running = false;
    memset(vq->q, 0, sizeof(vq->q));
    vq->bufs_dma = 0;
    vq->bufs_len = 0;
    vq->used_in_batch[0] = vq->used_in_batch[1] = false;
    vq->held[0] = vq->held[1] = false;
    if (vq->retry) {
        timer_del(vq->retry);
    }
}

bool vivian_vq_running(VivianVQ *vq)
{
    return vq->running;
}

/* ------------------------------------------------------------ lifecycle */

VivianVQ *vivian_vq_new(VivianEPState *s)
{
    VivianVQ *vq = g_new0(VivianVQ, 1);

    vq->s = s;
    return vq;
}

bool vivian_vq_realize(VivianVQ *vq, Error **errp)
{
    vq->retry = timer_new_ms(QEMU_CLOCK_VIRTUAL, notify_retry_cb, vq);
    vivian_ipc_set_kick_handler(vq->s->ipc,
                                vivian_rsc_peer_rx_chan(vq->s->rsc), kick_cb,
                                vq);
    return true;
}

void vivian_vq_reset(VivianVQ *vq)
{
    vivian_vq_stop(vq);
}

void vivian_vq_free(VivianVQ *vq)
{
    if (!vq) {
        return;
    }
    timer_free(vq->retry);
    g_free(vq);
}
