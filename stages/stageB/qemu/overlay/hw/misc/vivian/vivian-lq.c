/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: COPRO LiteQueue table and queues, AP instance,
 * produce, pose producer. Specification: docs/device-spec.md section 13
 * (13.1 table, 13.2 queues + produce, 13.3 AP instance, 13.5 producer),
 * 16 (hooks produce / create-queue / ap-queue / pose / lq-reply-len),
 * 17 #15 #17-#19 #24 #25; element layout of the SlamDataQueue from
 * re/tracking-notes.md and re/tracking-gaps-notes.md (c).
 * Interface: vivian-lq.h.
 *
 * COPRO table page (V:0x2_13c0_0000, 0x2000, I/O + backing): AP reads are
 * served from the backing and only counted; AP writes are logged
 *   A lq W lqtbl+0x<off> <size> <value> sym=e<i>.<field>[+<n>]
 * and decoded: an entry of a model queue that becomes all-zero (AP ioctl
 * 0x6c03) marks the queue "cleared" ("S lq lq op=destroy ..."), keeping its
 * buffer; a later create of the same name rewrites the entry (wr_idx 3).
 * Queue buffers live in the vspace RAM at V:0x2_13c0_2000.. (page-aligned,
 * round_up(e_sz * e_cnt + 0x40, 4096)), written through
 * vivian_vspace_ram_ptr(): slot contents, smp_wmb(), then wr_idx.
 *
 * Transcript (stream lq; numbers hex):
 *   S lq lq op=create name= idx= e_sz= e_cnt= addr= wr= [reuse=1|rewrite=1] [where=ap]
 *   S lq lq op=destroy name= idx= by=ap
 *   S lq lq op=produce name= n= seq= wr= [where=ap]
 *   S lq lq op=ap-instance addr=ap:lqbuf size= e_cnt= type= ctrl= reply=0x10000021 n=
 *   S lq lq op=ap-instance-drop why=link
 *   B lq pose op=start|stop|elem seq= [wr=]      B lq lqtbl-reads n=
 *   X lq lqtbl-unaligned / lqtbl-write / lq-no-vram / lq-create-invalid /
 *        lq-full / lq-geom / lq-reply-len / lq-reply-fail / lq-ap-short
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "qemu/bswap.h"
#include "qemu/atomic.h"
#include "system/memory.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-ipc.h"
#include "vivian-vspace.h"
#include "vivian-lq.h"
#include "vivian-tsync.h"
#include <math.h>

#define MOD "vivian-lq"

#define LQ_TBL_BYTES    (VIVIAN_LQ_ENTRIES * VIVIAN_LQ_ENTRY_SIZE)  /* 0x1800 */
#define LQ_E_NAME       0
#define LQ_E_ESZ        32
#define LQ_E_ECNT       36
#define LQ_E_ADDR       40
#define LQ_PAGE         4096ULL
#define LQ_AP_TBL_PAGES 0x2000ULL       /* AP queues start after the AP table */

/* SlamDataQueue element (spec 13.5): 0x20 header + algo_result_t (0x170) */
#define POSE_HDR        0x20
#define POSE_SIX_DOF    0x70
#define POSE_ALGO_V     0xe0            /* offsets relative to algo_result_t */
#define POSE_ALGO_A     0xf8
#define POSE_ALGO_W     0x110
#define POSE_ALGO_WA    0x128
#define POSE_TS_LAG_NS  (2 * SCALE_MS)

typedef struct LqQueue {
    bool used;
    bool cleared;               /* entry zeroed by the AP, buffer kept */
    char name[VIVIAN_LQ_NAME_LEN + 1];
    uint32_t e_sz, e_cnt;
    uint64_t va, size;
    uint32_t seq;               /* produce-hook sequence (not the producer's) */
    bool ext;                   /* buffer at a caller-given V address (create_at) */
} LqQueue;

typedef struct LqApQueue {
    char name[VIVIAN_LQ_NAME_LEN + 1];
    uint32_t e_sz, e_cnt;
    uint64_t off, size;         /* inside the AP instance buffer */
    uint32_t seq;
    unsigned index;             /* AP table entry (AP mapping number 128+i) */
} LqApQueue;

struct VivianLQ {
    VivianEPState *s;
    bool realized;

    /* COPRO table + queues (Vivian memory: survives link cycles) */
    MemoryRegion tbl_mr;
    uint8_t tbl[VIVIAN_V_LQ_TABLE_SIZE];
    LqQueue q[VIVIAN_LQ_ENTRIES];
    uint64_t next_va;
    uint64_t tbl_reads, tbl_reads_logged;

    /* AP instance (protocol state of the link cycle) */
    bool ap_present;
    uint64_t ap_base, ap_size;
    uint32_t ap_entries, ap_type, ap_ctrl;
    GArray *apq;                /* LqApQueue */
    uint64_t ap_next_off;
    unsigned reply_len;         /* hook lq-reply-len: next reply length, 0 = default */

    /* SlamDataQueue pose producer */
    bool pose_on;               /* property pose-producer / hook pose */
    bool tracking;              /* brpc_tracking_svr START seen (no STOP since) */
    bool pose_running;
    QEMUTimer *pose_timer;
    int64_t pose_next;
    uint32_t pose_seq;
    bool have_last;
    uint8_t last_pose[POSE_SIX_DOF];

    Notifier link_notifier;
};

/* ------------------------------------------------------------ helpers */

static char *lq_esc(const char *str)
{
    GString *s = g_string_new(NULL);
    size_t i, n = strlen(str);

    for (i = 0; i < n && i < 64; i++) {
        unsigned char c = str[i];
        if (c > 0x20 && c < 0x7f && c != '%') {
            g_string_append_c(s, c);
        } else {
            g_string_append_printf(s, "%%%02X", c);
        }
    }
    if (i < n) {
        g_string_append_c(s, '~');
    }
    if (!s->len) {
        g_string_append_c(s, '-');
    }
    return g_string_free(s, false);
}

static uint64_t lq_le_load(const uint8_t *p, unsigned n)
{
    uint64_t v = 0;
    unsigned i;

    for (i = 0; i < n; i++) {
        v |= (uint64_t)p[i] << (8 * i);
    }
    return v;
}

static void lq_le_store(uint8_t *p, unsigned n, uint64_t v)
{
    unsigned i;

    for (i = 0; i < n; i++) {
        p[i] = v >> (8 * i);
    }
}

static bool lq_is_zero(const uint8_t *p, size_t n)
{
    size_t i;

    for (i = 0; i < n; i++) {
        if (p[i]) {
            return false;
        }
    }
    return true;
}

static uint64_t lq_qsize(uint32_t e_sz, uint32_t e_cnt)
{
    return ROUND_UP((uint64_t)e_sz * e_cnt + VIVIAN_LQ_HDR, LQ_PAGE);
}

static bool lq_name_ok(const char *name)
{
    size_t n = name ? strlen(name) : 0;

    return n >= 1 && n < VIVIAN_LQ_NAME_LEN;    /* AP forces name[31] = 0 */
}

/* Host pointer of a COPRO queue buffer (NULL: vspace RAM unavailable). */
static uint8_t *lq_buf(VivianLQ *lq, const LqQueue *q)
{
    uint8_t *p = vivian_vspace_ram_ptr(lq->s->vspace, q->va, q->size);

    if (!p && vivian_log_once(lq->s->log, "lq-no-vram")) {
        VLOG_X(lq->s->log, VIVIAN_STREAM_LQ, "lq-no-vram",
               "va=0x%" PRIx64 " size=0x%" PRIx64, q->va, q->size);
    }
    return p;
}

/* copro-sim element pattern: byte i = (seq * 7 + i) & 0xff, u32 seq @0x10. */
static void lq_fill_elem(uint8_t *el, uint32_t e_sz, uint32_t seq)
{
    uint32_t i;

    for (i = 0; i < e_sz; i++) {
        el[i] = (uint8_t)(seq * 7 + i);
    }
    if (e_sz >= 0x14) {
        stl_le_p(el + 0x10, seq);
    }
}

static void lq_set_wr(uint8_t *buf, uint32_t wr)
{
    /* single aligned 32-bit store after the payload (spec 13.2) */
    smp_wmb();
    qatomic_set((uint32_t *)buf, cpu_to_le32(wr));
}

static int lq_find(VivianLQ *lq, const char *name, bool live_only)
{
    unsigned i;

    for (i = 0; i < VIVIAN_LQ_ENTRIES; i++) {
        if (lq->q[i].used && (!live_only || !lq->q[i].cleared) &&
            !strcmp(lq->q[i].name, name)) {
            return i;
        }
    }
    return -ENOENT;
}

static LqApQueue *lq_ap_find(VivianLQ *lq, const char *name)
{
    guint i;

    if (!lq->ap_present) {
        return NULL;
    }
    for (i = 0; i < lq->apq->len; i++) {
        LqApQueue *a = &g_array_index(lq->apq, LqApQueue, i);
        if (!strcmp(a->name, name)) {
            return a;
        }
    }
    return NULL;
}

static void lq_flush_reads(VivianLQ *lq)
{
    if (lq->tbl_reads != lq->tbl_reads_logged) {
        VLOG_B(lq->s->log, VIVIAN_STREAM_LQ, "lqtbl-reads", "n=0x%" PRIx64,
               lq->tbl_reads);
        lq->tbl_reads_logged = lq->tbl_reads;
    }
}

static void lq_pose_eval(VivianLQ *lq);

/* ------------------------------------------------- COPRO table page */

static const char *lq_tbl_sym(hwaddr off, VivianStr *b)
{
    unsigned idx, o, base;
    const char *f;

    if (off >= LQ_TBL_BYTES) {
        return NULL;
    }
    idx = off / VIVIAN_LQ_ENTRY_SIZE;
    o = off % VIVIAN_LQ_ENTRY_SIZE;
    if (o < LQ_E_ESZ) {
        f = "name", base = LQ_E_NAME;
    } else if (o < LQ_E_ECNT) {
        f = "e_sz", base = LQ_E_ESZ;
    } else if (o < LQ_E_ADDR) {
        f = "e_cnt", base = LQ_E_ECNT;
    } else {
        f = "addr", base = LQ_E_ADDR;
    }
    if (o == base) {
        g_snprintf(b->s, sizeof(b->s), "e%u.%s", idx, f);
    } else {
        g_snprintf(b->s, sizeof(b->s), "e%u.%s+%u", idx, f, o - base);
    }
    return b->s;
}

static void lq_tbl_entry_written(VivianLQ *lq, unsigned idx, bool nonzero)
{
    LqQueue *q = &lq->q[idx];

    if (q->used && !q->cleared &&
        lq_is_zero(lq->tbl + idx * VIVIAN_LQ_ENTRY_SIZE,
                   VIVIAN_LQ_ENTRY_SIZE)) {
        g_autofree char *en = lq_esc(q->name);

        q->cleared = true;
        VLOG_S(lq->s->log, VIVIAN_STREAM_LQ, "lq",
               "op=destroy name=%s idx=0x%x by=ap", en, idx);
        lq_pose_eval(lq);
    } else if (nonzero) {
        g_autofree char *key = g_strdup_printf("lqtbl-write-%u", idx);

        if (vivian_log_once(lq->s->log, key)) {
            VLOG_X(lq->s->log, VIVIAN_STREAM_LQ, "lqtbl-write",
                   "idx=0x%x why=ap-nonzero-write", idx);
        }
    }
}

static uint64_t lq_tbl_read(void *opaque, hwaddr off, unsigned size)
{
    VivianLQ *lq = opaque;
    unsigned n;

    lq->tbl_reads++;
    if (off % size) {
        g_autofree char *key = g_strdup_printf("lqtbl-unaligned-r-%" PRIx64
                                               "-%u", (uint64_t)off, size);
        if (vivian_log_once(lq->s->log, key)) {
            VLOG_X(lq->s->log, VIVIAN_STREAM_LQ, "lqtbl-unaligned",
                   "op=r off=0x%" PRIx64 " size=%u", (uint64_t)off, size);
        }
    }
    if (off >= sizeof(lq->tbl)) {
        return 0;
    }
    n = MIN(size, sizeof(lq->tbl) - off);
    return lq_le_load(lq->tbl + off, n);
}

static void lq_tbl_write(void *opaque, hwaddr off, uint64_t val,
                         unsigned size)
{
    VivianLQ *lq = opaque;
    VivianStr b;
    unsigned n, first, last, i;

    lq_flush_reads(lq);
    vivian_log_access(lq->s->log, VIVIAN_STREAM_LQ, true, "lqtbl", off, size,
                      val, lq_tbl_sym(off, &b), NULL);
    if (off % size) {
        VLOG_X(lq->s->log, VIVIAN_STREAM_LQ, "lqtbl-unaligned",
               "op=w off=0x%" PRIx64 " size=%u", (uint64_t)off, size);
    }
    if (off >= sizeof(lq->tbl)) {
        return;
    }
    n = MIN(size, sizeof(lq->tbl) - off);
    lq_le_store(lq->tbl + off, n, val);
    if (off >= LQ_TBL_BYTES) {
        return;
    }
    first = off / VIVIAN_LQ_ENTRY_SIZE;
    last = MIN((off + n - 1) / VIVIAN_LQ_ENTRY_SIZE,
               (hwaddr)VIVIAN_LQ_ENTRIES - 1);
    for (i = first; i <= last; i++) {
        lq_tbl_entry_written(lq, i, val != 0);
    }
}

/* frame-unlock gate (vivian-par.h): reached through an iATU alias of a BAR */
static bool lq_tbl_accepts(void *opaque, hwaddr addr, unsigned size,
                           bool is_write, MemTxAttrs attrs)
{
    VivianLQ *lq = opaque;

    return vivian_ep_mmio_accepts(lq->s);
}

static const MemoryRegionOps lq_tbl_ops = {
    .read = lq_tbl_read,
    .write = lq_tbl_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 1,
        .max_access_size = 8,
        .unaligned = true,
        .accepts = lq_tbl_accepts,
    },
    .impl = {
        .min_access_size = 1,
        .max_access_size = 8,
        .unaligned = true,
    },
};

/* Model-side write of entry idx: geometry/address first, name last. */
static void lq_tbl_put(VivianLQ *lq, unsigned idx, const LqQueue *q)
{
    uint8_t *e = lq->tbl + idx * VIVIAN_LQ_ENTRY_SIZE;

    stl_le_p(e + LQ_E_ESZ, q->e_sz);
    stl_le_p(e + LQ_E_ECNT, q->e_cnt);
    stq_le_p(e + LQ_E_ADDR, q->va);
    memset(e + LQ_E_NAME, 0, VIVIAN_LQ_NAME_LEN);
    memcpy(e + LQ_E_NAME, q->name, strlen(q->name));
}

/* ------------------------------------------------------ COPRO queues */

/*
 * Queue with its buffer at the fixed V address va (RAM outside the COPRO
 * queue area, e.g. the sensor-hub SRAM). Unlike vivian_lq_create() an
 * existing queue of that name is re-registered when geometry or address
 * differ (buffer zeroed, wr_idx 3, entry rewritten).
 */
int vivian_lq_create_at(VivianLQ *lq, const char *name, uint32_t e_sz,
                        uint32_t e_cnt, uint64_t va)
{
    VivianLog *log = lq->s->log;
    g_autofree char *en = lq_esc(name ? name : "");
    uint64_t size = lq_qsize(e_sz, e_cnt);
    bool rewrite = false;
    LqQueue *q;
    uint8_t *buf;
    int idx;

    if (!lq_name_ok(name) || e_sz == 0 || e_cnt == 0 || (va & 0x3f) ||
        !vivian_vspace_ram_ptr(lq->s->vspace, va, size)) {
        VLOG_X(log, VIVIAN_STREAM_LQ, "lq-create-invalid",
               "name=%s e_sz=0x%x e_cnt=0x%x addr=0x%" PRIx64 " ext=1", en,
               e_sz, e_cnt, va);
        return -EINVAL;
    }
    idx = lq_find(lq, name, false);
    if (idx >= 0) {
        q = &lq->q[idx];
        if (q->ext && !q->cleared && q->e_sz == e_sz && q->e_cnt == e_cnt &&
            q->va == va) {
            VLOG_S(log, VIVIAN_STREAM_LQ, "lq", "op=create name=%s idx=0x%x "
                   "e_sz=0x%x e_cnt=0x%x addr=0x%" PRIx64 " reuse=1 ext=1",
                   en, idx, q->e_sz, q->e_cnt, q->va);
            return idx;
        }
        if (!q->ext) {
            /* the name belongs to a queue of the COPRO buffer area */
            VLOG_X(log, VIVIAN_STREAM_LQ, "lq-create-invalid",
                   "name=%s why=not-ext", en);
            return -EINVAL;
        }
        rewrite = true;
    } else {
        for (idx = 0; idx < VIVIAN_LQ_ENTRIES && lq->q[idx].used; idx++) {
            /* first unused entry */
        }
        if (idx == VIVIAN_LQ_ENTRIES) {
            VLOG_X(log, VIVIAN_STREAM_LQ, "lq-full",
                   "name=%s e_sz=0x%x e_cnt=0x%x entries=full", en, e_sz,
                   e_cnt);
            return -ENOSPC;
        }
        q = &lq->q[idx];
        memset(q, 0, sizeof(*q));
        q->used = true;
        q->ext = true;
        g_strlcpy(q->name, name, sizeof(q->name));
    }
    q->e_sz = e_sz;
    q->e_cnt = e_cnt;
    q->va = va;
    q->size = size;
    q->cleared = false;

    buf = lq_buf(lq, q);
    if (buf) {
        memset(buf, 0, size);
        lq_set_wr(buf, VIVIAN_LQ_INIT_WR_IDX);
    }
    smp_wmb();
    lq_tbl_put(lq, idx, q);
    VLOG_S(log, VIVIAN_STREAM_LQ, "lq", "op=create name=%s idx=0x%x e_sz=0x%x "
           "e_cnt=0x%x addr=0x%" PRIx64 " wr=0x%x%s ext=1", en, idx, e_sz,
           e_cnt, q->va, VIVIAN_LQ_INIT_WR_IDX, rewrite ? " rewrite=1" : "");
    lq_pose_eval(lq);
    return idx;
}

int vivian_lq_create(VivianLQ *lq, const char *name, uint32_t e_sz,
                     uint32_t e_cnt)
{
    VivianLog *log = lq->s->log;
    g_autofree char *en = lq_esc(name ? name : "");
    uint64_t size;
    LqQueue *q;
    uint8_t *buf;
    int idx;

    if (!lq_name_ok(name) || e_sz == 0 || e_cnt == 0) {
        VLOG_X(log, VIVIAN_STREAM_LQ, "lq-create-invalid",
               "name=%s e_sz=0x%x e_cnt=0x%x", en, e_sz, e_cnt);
        return -EINVAL;
    }
    idx = lq_find(lq, name, false);
    if (idx >= 0) {
        q = &lq->q[idx];
        if (q->e_sz != e_sz || q->e_cnt != e_cnt) {
            /* the existing buffer is kept; its geometry wins */
            VLOG_X(log, VIVIAN_STREAM_LQ, "lq-geom",
                   "name=%s want=0x%x/0x%x have=0x%x/0x%x", en, e_sz, e_cnt,
                   q->e_sz, q->e_cnt);
        }
        if (!q->cleared) {
            VLOG_S(log, VIVIAN_STREAM_LQ, "lq", "op=create name=%s idx=0x%x "
                   "e_sz=0x%x e_cnt=0x%x addr=0x%" PRIx64 " reuse=1", en, idx,
                   q->e_sz, q->e_cnt, q->va);
            return idx;
        }
        /* cleared by the AP: same buffer, wr_idx back to 3, entry rewritten */
        buf = lq_buf(lq, q);
        if (buf) {
            lq_set_wr(buf, VIVIAN_LQ_INIT_WR_IDX);
        }
        smp_wmb();
        lq_tbl_put(lq, idx, q);
        q->cleared = false;
        VLOG_S(log, VIVIAN_STREAM_LQ, "lq", "op=create name=%s idx=0x%x "
               "e_sz=0x%x e_cnt=0x%x addr=0x%" PRIx64 " wr=0x%x rewrite=1",
               en, idx, q->e_sz, q->e_cnt, q->va, VIVIAN_LQ_INIT_WR_IDX);
        lq_pose_eval(lq);
        return idx;
    }

    for (idx = 0; idx < VIVIAN_LQ_ENTRIES && lq->q[idx].used; idx++) {
        /* first unused entry */
    }
    size = lq_qsize(e_sz, e_cnt);
    if (idx == VIVIAN_LQ_ENTRIES ||
        (uint64_t)e_sz * e_cnt > VIVIAN_V_LQ_BUF_SIZE ||
        lq->next_va + size > VIVIAN_V_LQ_BUF + VIVIAN_V_LQ_BUF_SIZE) {
        VLOG_X(log, VIVIAN_STREAM_LQ, "lq-full",
               "name=%s e_sz=0x%x e_cnt=0x%x entries=%s", en, e_sz, e_cnt,
               idx == VIVIAN_LQ_ENTRIES ? "full" : "ok");
        return -ENOSPC;
    }
    q = &lq->q[idx];
    memset(q, 0, sizeof(*q));
    q->used = true;
    g_strlcpy(q->name, name, sizeof(q->name));
    q->e_sz = e_sz;
    q->e_cnt = e_cnt;
    q->va = lq->next_va;
    q->size = size;
    lq->next_va += size;

    buf = lq_buf(lq, q);
    if (buf) {
        memset(buf, 0, size);
        lq_set_wr(buf, VIVIAN_LQ_INIT_WR_IDX);
    }
    smp_wmb();
    lq_tbl_put(lq, idx, q);
    VLOG_S(log, VIVIAN_STREAM_LQ, "lq", "op=create name=%s idx=0x%x e_sz=0x%x "
           "e_cnt=0x%x addr=0x%" PRIx64 " wr=0x%x", en, idx, e_sz, e_cnt,
           q->va, VIVIAN_LQ_INIT_WR_IDX);
    lq_pose_eval(lq);
    return idx;
}

int vivian_lq_lookup(VivianLQ *lq, const char *name, VivianLqInfo *out)
{
    int idx = name ? lq_find(lq, name, true) : -ENOENT;
    LqQueue *q;

    if (idx < 0) {
        return -ENOENT;
    }
    q = &lq->q[idx];
    if (out) {
        memset(out, 0, sizeof(*out));
        g_strlcpy(out->name, q->name, sizeof(out->name));
        out->e_sz = q->e_sz;
        out->e_cnt = q->e_cnt;
        out->va = q->va;
        out->index = idx;
        out->cleared = q->cleared;
    }
    return idx;
}

/*
 * n elements in one go. Producing more than e_cnt overwrites the oldest:
 * only the last min(n, e_cnt) elements are written, the result equals n
 * single writes (copro-sim q_produce).
 */
static int lq_produce_copro(VivianLQ *lq, int idx, uint32_t n)
{
    LqQueue *q = &lq->q[idx];
    uint8_t *buf = lq_buf(lq, q);
    g_autofree char *en = lq_esc(q->name);
    uint32_t wr, seq0 = q->seq;
    uint64_t k, skip;

    if (!buf) {
        return -EIO;
    }
    wr = ldl_le_p(buf);
    if (wr >= q->e_cnt) {
        VLOG_X(lq->s->log, VIVIAN_STREAM_LQ, "lq-wr-idx",
               "name=%s wr=0x%x e_cnt=0x%x", en, wr, q->e_cnt);
        wr %= q->e_cnt;
    }
    skip = n > q->e_cnt ? n - q->e_cnt : 0;
    for (k = skip; k < n; k++) {
        uint64_t slot = (wr + k) % q->e_cnt;

        lq_fill_elem(buf + VIVIAN_LQ_HDR + slot * q->e_sz, q->e_sz,
                     seq0 + (uint32_t)k);
    }
    q->seq += n;
    wr = (uint32_t)((wr + (uint64_t)n) % q->e_cnt);
    lq_set_wr(buf, wr);
    VLOG_S(lq->s->log, VIVIAN_STREAM_LQ, "lq",
           "op=produce name=%s n=0x%x seq=0x%x wr=0x%x", en, n, seq0, wr);
    return n > INT_MAX ? INT_MAX : (int)n;    /* count fits the int API */
}

/* Same for a queue inside the AP instance, through AP DMA. */
static int lq_produce_ap(VivianLQ *lq, LqApQueue *a, uint32_t n)
{
    VivianEPState *s = lq->s;
    uint64_t base = lq->ap_base + a->off, k, skip;
    g_autofree uint8_t *el = g_malloc(a->e_sz);
    g_autofree char *en = lq_esc(a->name);
    uint32_t wr, seq0 = a->seq;

    if (!vivian_dma_ld32(s, base, &wr, "lqbuf")) {
        return -EIO;
    }
    wr %= a->e_cnt;
    skip = n > a->e_cnt ? n - a->e_cnt : 0;
    for (k = skip; k < n; k++) {
        uint64_t slot = (wr + k) % a->e_cnt;

        lq_fill_elem(el, a->e_sz, seq0 + (uint32_t)k);
        if (!vivian_dma_write(s, base + VIVIAN_LQ_HDR + slot * a->e_sz, el,
                              a->e_sz, "lqbuf")) {
            return -EIO;
        }
    }
    a->seq += n;
    wr = (uint32_t)((wr + (uint64_t)n) % a->e_cnt);
    if (!vivian_dma_st32(s, base, wr, "lqbuf")) {
        return -EIO;
    }
    VLOG_S(s->log, VIVIAN_STREAM_LQ, "lq",
           "op=produce name=%s n=0x%x seq=0x%x wr=0x%x where=ap", en, n, seq0,
           wr);
    return n > INT_MAX ? INT_MAX : (int)n;    /* count fits the int API */
}

int vivian_lq_produce(VivianLQ *lq, const char *name, unsigned n)
{
    int idx = name ? lq_find(lq, name, true) : -ENOENT;
    LqApQueue *a;

    if (idx >= 0) {
        return lq_produce_copro(lq, idx, n);
    }
    a = name ? lq_ap_find(lq, name) : NULL;
    if (a) {
        return lq_produce_ap(lq, a, n);
    }
    return -ENOENT;
}

/*
 * Caller-built elements (n images of e_sz bytes each, back to back) written
 * to consecutive slots; wr_idx is stored once, after the last element. Only
 * the last e_cnt images are written when n > e_cnt (same result as n single
 * writes). An image shorter than the queue's element is zero-padded, a
 * longer one cut. No transcript line: the caller logs what it produced.
 */
int vivian_lq_put(VivianLQ *lq, const char *name, const uint8_t *elems,
                  uint32_t e_sz, uint32_t n, uint32_t *first_slot)
{
    int idx = name ? lq_find(lq, name, true) : -ENOENT;
    LqApQueue *a = idx < 0 && name ? lq_ap_find(lq, name) : NULL;
    uint32_t q_esz, q_ecnt, wr, cp;
    uint64_t k, skip, base = 0;
    uint8_t *buf = NULL;
    g_autofree uint8_t *el = NULL;

    if (idx >= 0) {
        q_esz = lq->q[idx].e_sz;
        q_ecnt = lq->q[idx].e_cnt;
        buf = lq_buf(lq, &lq->q[idx]);
        if (!buf) {
            return -EIO;
        }
        wr = ldl_le_p(buf);
    } else if (a) {
        q_esz = a->e_sz;
        q_ecnt = a->e_cnt;
        base = lq->ap_base + a->off;
        if (!vivian_dma_ld32(lq->s, base, &wr, "lqbuf")) {
            return -EIO;
        }
    } else {
        return -ENOENT;
    }
    wr %= q_ecnt;
    if (first_slot) {
        *first_slot = wr;
    }
    cp = MIN(e_sz, q_esz);
    el = g_malloc0(q_esz);
    skip = n > q_ecnt ? n - q_ecnt : 0;
    for (k = skip; k < n; k++) {
        uint64_t slot = (wr + k) % q_ecnt;

        memcpy(el, elems + k * e_sz, cp);
        if (buf) {
            memcpy(buf + VIVIAN_LQ_HDR + slot * q_esz, el, q_esz);
        } else if (!vivian_dma_write(lq->s, base + VIVIAN_LQ_HDR +
                                     slot * q_esz, el, q_esz, "lqbuf")) {
            return -EIO;
        }
    }
    wr = (uint32_t)((wr + (uint64_t)n) % q_ecnt);
    if (buf) {
        lq_set_wr(buf, wr);
    } else if (!vivian_dma_st32(lq->s, base, wr, "lqbuf")) {
        return -EIO;
    }
    return n > INT_MAX ? INT_MAX : (int)n;
}

/* ------------------------------------------------------- AP instance */

static void lq_ap_drop(VivianLQ *lq, const char *why)
{
    if (!lq->ap_present) {
        return;
    }
    lq->ap_present = false;
    g_array_set_size(lq->apq, 0);
    VLOG_S(lq->s->log, VIVIAN_STREAM_LQ, "lq", "op=ap-instance-drop why=%s",
           why);
}

/* AP -> V {0x22231308, dma_lo, dma_hi, size >> 14, ctrl} (spec 13.3) */
static void lq_ap_msg(void *opaque, int dom, int chan, const VivianIpcMsg *m)
{
    VivianLQ *lq = opaque;
    VivianEPState *s = lq->s;
    uint64_t base = (uint64_t)m->w[2] << 32 | m->w[1];
    uint64_t size = (uint64_t)(m->w[3] & 0xffff) << 14;
    uint32_t ctrl = m->w[4];
    uint32_t reply[VIVIAN_IPC_WORDS] = {
        VIVIAN_MSGID_LQ_AP, 0, 0, 0, VIVIAN_LQ_AP_REPLY_W4, 0, 0,
    };
    unsigned nw = 5;
    VivianStr b;
    int r;

    if (!vivian_link_is_up(s)) {
        /* cannot come from a real AP (no doorbells while down); test hooks */
        VLOG_X(s->log, VIVIAN_STREAM_LQ, "lq-ap-link-down", "d=%d c=%d", dom,
               chan);
        return;
    }
    if (m->n < 5) {
        VLOG_X(s->log, VIVIAN_STREAM_LQ, "lq-ap-short", "n=%u d=%d c=%d",
               m->n, dom, chan);
    }
    if (!lq->ap_present || lq->ap_base != base || lq->ap_size != size ||
        lq->ap_ctrl != ctrl) {
        /* new instance (or a different one): register before logging (N15) */
        vivian_dma_register(s, "ap:lqbuf", base, size ? size : 1, 0, "lqbuf");
        lq->ap_present = true;
        lq->ap_base = base;
        lq->ap_size = size;
        lq->ap_ctrl = ctrl;
        lq->ap_entries = (ctrl >> 16) & 0xff;
        lq->ap_type = (ctrl >> 14) & 3;
        g_array_set_size(lq->apq, 0);
        lq->ap_next_off = LQ_AP_TBL_PAGES;
    }
    if (lq->reply_len) {
        /* hook lq-reply-len: words = ceil(n / 4), at most the 7 IPC words */
        nw = MAX(1u, MIN((lq->reply_len + 3) / 4, (unsigned)VIVIAN_IPC_WORDS));
        if (lq->reply_len > 4 * VIVIAN_IPC_WORDS) {
            VLOG_X(s->log, VIVIAN_STREAM_LQ, "lq-reply-len",
                   "want=0x%x sent=0x%x why=max-7-ipc-words", lq->reply_len,
                   4 * nw);
        }
        lq->reply_len = 0;
    }
    /* identical line for every retry of the AP (N13 folds them) */
    VLOG_S(s->log, VIVIAN_STREAM_LQ, "lq", "op=ap-instance addr=%s "
           "size=0x%" PRIx64 " e_cnt=0x%x type=0x%x ctrl=0x%x reply=0x%x "
           "n=0x%x", vivian_log_ap_addr(s->log, base, &b), size,
           lq->ap_entries, lq->ap_type, ctrl, VIVIAN_LQ_AP_REPLY_W4, nw);
    r = vivian_ipc_send(s->ipc, VIVIAN_MSGID_RX_CHAN(VIVIAN_MSGID_LQ_AP),
                        reply, nw);
    if (r < 0) {
        VLOG_X(s->log, VIVIAN_STREAM_LQ, "lq-reply-fail", "err=%d", r);
    }
}

int vivian_lq_ap_queue(VivianLQ *lq, const char *name, uint32_t e_sz,
                       uint32_t e_cnt)
{
    VivianEPState *s = lq->s;
    g_autofree char *en = lq_esc(name ? name : "");
    uint8_t ent[VIVIAN_LQ_ENTRY_SIZE] = { 0 };
    LqApQueue a = { 0 };
    uint64_t size, addr, eaddr;
    VivianStr b;

    if (!lq->ap_present) {
        return -ENODEV;
    }
    if (!lq_name_ok(name) || e_sz == 0 || e_cnt == 0) {
        VLOG_X(s->log, VIVIAN_STREAM_LQ, "lq-create-invalid",
               "name=%s e_sz=0x%x e_cnt=0x%x where=ap", en, e_sz, e_cnt);
        return -EINVAL;
    }
    if (lq_ap_find(lq, name)) {
        VLOG_S(s->log, VIVIAN_STREAM_LQ, "lq", "op=create name=%s reuse=1 "
               "where=ap", en);
        return 0;
    }
    size = lq_qsize(e_sz, e_cnt);
    if (lq->apq->len >= MIN(lq->ap_entries, (uint32_t)VIVIAN_LQ_ENTRIES) ||
        (uint64_t)e_sz * e_cnt > lq->ap_size ||
        lq->ap_next_off + size > lq->ap_size) {
        VLOG_X(s->log, VIVIAN_STREAM_LQ, "lq-full", "name=%s where=ap", en);
        return -ENOSPC;
    }
    a.index = lq->apq->len;
    g_strlcpy(a.name, name, sizeof(a.name));
    a.e_sz = e_sz;
    a.e_cnt = e_cnt;
    a.off = lq->ap_next_off;
    a.size = size;
    addr = lq->ap_base + a.off;
    eaddr = lq->ap_base + (uint64_t)a.index * VIVIAN_LQ_ENTRY_SIZE;

    /* buffer header first, then the entry with its name last (spec 13.1) */
    stl_le_p(ent + LQ_E_ESZ, e_sz);
    stl_le_p(ent + LQ_E_ECNT, e_cnt);
    stq_le_p(ent + LQ_E_ADDR, addr);
    memcpy(ent + LQ_E_NAME, name, strlen(name));
    if (!vivian_dma_st32(s, addr, VIVIAN_LQ_INIT_WR_IDX, "lqbuf") ||
        !vivian_dma_write(s, eaddr + LQ_E_ESZ, ent + LQ_E_ESZ,
                          VIVIAN_LQ_ENTRY_SIZE - LQ_E_ESZ, "lqbuf") ||
        !vivian_dma_write(s, eaddr, ent, VIVIAN_LQ_NAME_LEN, "lqbuf")) {
        return -EIO;
    }
    g_array_append_val(lq->apq, a);
    lq->ap_next_off += size;
    VLOG_S(s->log, VIVIAN_STREAM_LQ, "lq", "op=create name=%s idx=0x%x "
           "e_sz=0x%x e_cnt=0x%x addr=%s wr=0x%x where=ap", en, a.index, e_sz,
           e_cnt, vivian_log_ap_addr(s->log, addr, &b),
           VIVIAN_LQ_INIT_WR_IDX);
    return 0;
}

/* ------------------------------------------------- pose producer */

static void lq_st_f64(uint8_t *p, double d)
{
    uint64_t u;

    memcpy(&u, &d, sizeof(u));
    stq_le_p(p, u);
}

/*
 * Vector of the trajectory, in the basis the queue is written in (spec 13.5,
 * property pose-basis).
 *
 * "raw" (default, unchanged behaviour): the components go out as given.
 * "app": the inverse of the consumer-side axis swap (x,y,z) -> (-y,x,z) is
 * applied here, so that after the consumer swaps, the application sees exactly
 * the trajectory the "raw" basis writes. The inverse of that swap is
 * (x,y,z) -> (y,-x,z) (docs/b9-devtools-backend.md 5.4).
 */
static void lq_st_vec3(uint8_t *p, double x, double y, double z, bool app)
{
    lq_st_f64(p + 0x00, app ? y : x);
    lq_st_f64(p + 0x08, app ? -x : y);
    lq_st_f64(p + 0x10, z);
}

/* Quaternion (w,x,y,z); the vector part follows the same swap as a vector. */
static void lq_st_quat(uint8_t *p, double w, double x, double y, double z,
                       bool app)
{
    lq_st_f64(p + 0x00, w);
    lq_st_vec3(p + 0x08, x, y, z, app);
}

/*
 * Deterministic trajectory (spec 13.5): t = seq * T; yaw 0.5 rad/s about +Y;
 * position (0.1 sin t, 1.6, 0.1 cos t) m in the application basis.
 */
static void lq_six_dof(uint8_t *p, double t, int64_t ts, bool app,
                       uint8_t confidence)
{
    double half = 0.25 * t;     /* half of the yaw angle 0.5 t */

    memset(p, 0, POSE_SIX_DOF);
    stq_le_p(p + 0x00, ts);
    lq_st_vec3(p + 0x08, 0.1 * sin(t), 1.6, 0.1 * cos(t), app);
    lq_st_quat(p + 0x20, cos(half), 0.0, sin(half), 0.0, app);
    p[0x40] = 1;                            /* status40 */
    p[0x41] = confidence;                   /* confidence */
    /* error_type, plane_height, plane_status, relocation, head_offset: 0 */
}

static int lq_slam_idx(VivianLQ *lq)
{
    int idx = lq_find(lq, VIVIAN_LQ_SLAM_NAME, true);

    return idx >= 0 && lq->q[idx].e_sz >= VIVIAN_LQ_SLAM_ESZ ? idx : -ENOENT;
}

static int64_t lq_pose_period(VivianLQ *lq)
{
    return NANOSECONDS_PER_SECOND / MAX(1u, lq->s->cfg.slam_rate_hz);
}

static void lq_pose_write(VivianLQ *lq, LqQueue *q, uint8_t *buf)
{
    int64_t period = lq_pose_period(lq);
    double T = (double)period / NANOSECONDS_PER_SECOND;
    int64_t tnow = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    int64_t vns = tnow + (int64_t)lq->s->cfg.vclock_offset_ns;
    int64_t ts;
    uint32_t seq = lq->pose_seq++;
    double t = seq * T;
    g_autofree uint8_t *el = g_malloc0(q->e_sz);
    uint8_t *algo = el + POSE_HDR;
    uint32_t wr = ldl_le_p(buf) % q->e_cnt;
    bool app = lq->s->cfg.pose_basis_app;
    uint8_t conf = lq->s->cfg.pose_confidence;
    uint64_t tsv;

    /* time-sync peer on: one V clock for sync messages and pose stamps */
    if (vivian_tsync_vclock(lq->s->tsync, tnow, &tsv)) {
        vns = (int64_t)tsv;
    }
    ts = vns - POSE_TS_LAG_NS;
    stl_le_p(el + 0x00, seq);
    stq_le_p(el + 0x08, vns);
    lq_six_dof(algo, t, ts, app, conf);
    if (lq->have_last) {
        memcpy(algo + POSE_SIX_DOF, lq->last_pose, POSE_SIX_DOF);
    } else {
        lq_six_dof(algo + POSE_SIX_DOF, t - T, ts - period, app, conf);
    }
    lq_st_vec3(algo + POSE_ALGO_V, 0.1 * cos(t), 0.0, -0.1 * sin(t), app);
    lq_st_vec3(algo + POSE_ALGO_A, -0.1 * sin(t), 0.0, -0.1 * cos(t), app);
    lq_st_vec3(algo + POSE_ALGO_W, 0.0, 0.5, 0.0, app);
    /* angular acceleration (+0x128) stays 0 */
    memcpy(lq->last_pose, algo, POSE_SIX_DOF);
    lq->have_last = true;

    memcpy(buf + VIVIAN_LQ_HDR + (uint64_t)wr * q->e_sz, el, q->e_sz);
    wr = (wr + 1) % q->e_cnt;
    lq_set_wr(buf, wr);
    if (seq < 4 || seq % 100 == 0) {
        VLOG_B(lq->s->log, VIVIAN_STREAM_LQ, "pose", "op=elem seq=0x%x wr=0x%x",
               seq, wr);
    }
}

static bool lq_pose_can_run(VivianLQ *lq)
{
    return lq->realized && lq->pose_on && lq->tracking &&
           vivian_link_state(lq->s) == VIVIAN_LINK_UP && lq_slam_idx(lq) >= 0;
}

static void lq_pose_eval(VivianLQ *lq)
{
    bool run = lq_pose_can_run(lq);

    if (run && !lq->pose_running) {
        lq->pose_running = true;
        lq->pose_next = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                        lq_pose_period(lq);
        timer_mod(lq->pose_timer, lq->pose_next);
        VLOG_B(lq->s->log, VIVIAN_STREAM_LQ, "pose", "op=start seq=0x%x",
               lq->pose_seq);
    } else if (!run && lq->pose_running) {
        lq->pose_running = false;
        timer_del(lq->pose_timer);
        VLOG_B(lq->s->log, VIVIAN_STREAM_LQ, "pose", "op=stop seq=0x%x",
               lq->pose_seq);
    }
}

static void lq_pose_tick(void *opaque)
{
    VivianLQ *lq = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    int idx;
    uint8_t *buf;

    if (!lq->pose_running) {
        return;
    }
    if (!lq_pose_can_run(lq)) {
        lq_pose_eval(lq);
        return;
    }
    idx = lq_slam_idx(lq);
    buf = lq_buf(lq, &lq->q[idx]);
    if (buf) {
        lq_pose_write(lq, &lq->q[idx], buf);
    }
    lq->pose_next += lq_pose_period(lq);
    if (lq->pose_next <= now) {
        lq->pose_next = now + lq_pose_period(lq);
    }
    timer_mod(lq->pose_timer, lq->pose_next);
}

void vivian_lq_set_tracking(VivianLQ *lq, bool started)
{
    lq->tracking = started;
    lq_pose_eval(lq);
}

void vivian_lq_set_pose(VivianLQ *lq, bool on)
{
    lq->pose_on = on;
    lq_pose_eval(lq);
}

/* -------------------------------------------------------------- hooks */

static void hook_produce(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianLQ *lq = opaque;
    char q[64];
    unsigned cnt;
    int r;

    /* copro-sim "produce %63s %u" */
    if (sscanf(args, "%63s %u", q, &cnt) != 2) {
        vivian_hook_reply(ctx, "unknown");
        return;
    }
    r = vivian_lq_produce(lq, q, cnt);
    if (r >= 0) {
        vivian_hook_reply(ctx, "ok %u", cnt);
    } else if (r == -ENOENT) {
        vivian_hook_reply(ctx, "no-queue");
    } else {
        vivian_hook_reply(ctx, "error");
    }
}

static void hook_create_queue(void *opaque, VivianHookCtx *ctx,
                              const char *args)
{
    VivianLQ *lq = opaque;
    char q[64];
    unsigned e_sz, e_cnt;
    int r;

    if (sscanf(args, "%63s %u %u", q, &e_sz, &e_cnt) != 3) {
        vivian_hook_reply(ctx, "unknown");
        return;
    }
    r = vivian_lq_create(lq, q, e_sz, e_cnt);
    vivian_hook_reply(ctx, "%s", r >= 0 ? "ok" : r == -ENOSPC ? "full"
                                         : r == -EINVAL ? "invalid" : "error");
}

static void hook_ap_queue(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianLQ *lq = opaque;
    char q[64];
    unsigned e_sz, e_cnt;
    int r;

    if (sscanf(args, "%63s %u %u", q, &e_sz, &e_cnt) != 3) {
        vivian_hook_reply(ctx, "unknown");
        return;
    }
    r = vivian_lq_ap_queue(lq, q, e_sz, e_cnt);
    vivian_hook_reply(ctx, "%s", r >= 0 ? "ok" : r == -ENODEV ? "no-instance"
                                         : r == -ENOSPC ? "full"
                                         : r == -EINVAL ? "invalid" : "error");
}

static void hook_pose(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianLQ *lq = opaque;
    char w[8] = "";

    if (sscanf(args, "%7s", w) == 1 && (!strcmp(w, "on") || !strcmp(w, "off"))) {
        vivian_lq_set_pose(lq, !strcmp(w, "on"));
        vivian_hook_reply(ctx, "ok");
    } else {
        vivian_hook_reply(ctx, "unknown");
    }
}

static void hook_lq_reply_len(void *opaque, VivianHookCtx *ctx,
                              const char *args)
{
    VivianLQ *lq = opaque;
    unsigned n;

    if (sscanf(args, "%u", &n) != 1 || n == 0) {
        vivian_hook_reply(ctx, "unknown");
        return;
    }
    lq->reply_len = n;
    vivian_hook_reply(ctx, "ok");
}

/* ---------------------------------------------------------- lifecycle */

static void lq_link_event(Notifier *n, void *data)
{
    VivianLQ *lq = container_of(n, VivianLQ, link_notifier);
    VivianLinkEvent *ev = data;

    if (ev->new_state == VIVIAN_LINK_DOWN) {
        lq_flush_reads(lq);
        lq_ap_drop(lq, "link");         /* spec 1.1: AP instance is cycle state */
    }
    lq_pose_eval(lq);                   /* suspended / down: pause; up: resume */
}

VivianLQ *vivian_lq_new(VivianEPState *s)
{
    VivianLQ *lq = g_new0(VivianLQ, 1);

    lq->s = s;
    lq->apq = g_array_new(false, true, sizeof(LqApQueue));
    lq->next_va = VIVIAN_V_LQ_BUF;
    return lq;
}

bool vivian_lq_realize(VivianLQ *lq, Error **errp)
{
    VivianEPState *s = lq->s;
    VivianHooks *h = s->hooks;

    memory_region_init_io(&lq->tbl_mr, OBJECT(s), &lq_tbl_ops, lq,
                          "vivian-lq.table", VIVIAN_V_LQ_TABLE_SIZE);
    /*
     * Reached from the device's own BAR fallback MMIO through the vspace
     * AddressSpace (unaligned iATU windows): without this QEMU blocks the
     * nested access as re-entrant I/O. The ops touch only lq state.
     */
    lq->tbl_mr.disable_reentrancy_guard = true;
    vivian_vspace_add_io(s->vspace, VIVIAN_V_LQ_TABLE, &lq->tbl_mr);
    vivian_ipc_register_msgid(s->ipc, VIVIAN_MSGID_LQ_AP, lq_ap_msg, lq);
    lq->pose_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, lq_pose_tick, lq);
    lq->link_notifier.notify = lq_link_event;
    vivian_link_notifier_add(s, &lq->link_notifier);

    vivian_hooks_register(h, "produce", hook_produce, lq,
                          "produce <q> <n>: produce n elements");
    vivian_hooks_register(h, "create-queue", hook_create_queue, lq,
                          "create-queue <name> <e_sz> <e_cnt>");
    vivian_hooks_register(h, "ap-queue", hook_ap_queue, lq,
                          "ap-queue <name> <e_sz> <e_cnt>: queue in the AP "
                          "instance");
    vivian_hooks_register(h, "pose", hook_pose, lq,
                          "pose on|off: SlamDataQueue pose producer");
    vivian_hooks_register(h, "lq-reply-len", hook_lq_reply_len, lq,
                          "lq-reply-len <n>: length of the next 0x22231308 "
                          "reply");
    lq->realized = true;
    return true;
}

void vivian_lq_stop_timers(VivianLQ *lq)
{
    if (lq && lq->realized && lq->pose_timer) {
        timer_del(lq->pose_timer);
        lq->pose_running = false;
    }
}

void vivian_lq_reset(VivianLQ *lq)
{
    uint8_t *used;

    if (!lq->realized) {
        return;
    }
    timer_del(lq->pose_timer);
    lq->pose_running = false;
    lq->pose_seq = 0;
    lq->have_last = false;
    lq->pose_on = lq->s->cfg.pose_producer;
    lq->tracking = false;

    /* reset = power-on: empty table and buffers, then the pre-built queue */
    if (lq->next_va > VIVIAN_V_LQ_BUF) {
        used = vivian_vspace_ram_ptr(lq->s->vspace, VIVIAN_V_LQ_BUF,
                                     lq->next_va - VIVIAN_V_LQ_BUF);
        if (used) {
            memset(used, 0, lq->next_va - VIVIAN_V_LQ_BUF);
        }
    }
    memset(lq->tbl, 0, sizeof(lq->tbl));
    memset(lq->q, 0, sizeof(lq->q));
    lq->next_va = VIVIAN_V_LQ_BUF;
    lq->tbl_reads = lq->tbl_reads_logged = 0;
    lq->ap_present = false;
    g_array_set_size(lq->apq, 0);
    lq->reply_len = 0;

    vivian_lq_create(lq, VIVIAN_LQ_TEST_NAME, VIVIAN_LQ_TEST_ESZ,
                     VIVIAN_LQ_TEST_ECNT);
}

void vivian_lq_free(VivianLQ *lq)
{
    if (!lq) {
        return;
    }
    if (lq->pose_timer) {
        timer_free(lq->pose_timer);
    }
    g_array_free(lq->apq, true);
    g_free(lq);
}
