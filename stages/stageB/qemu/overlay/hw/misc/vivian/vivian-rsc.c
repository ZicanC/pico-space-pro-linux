/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: resource table, status sequence, 0xa55 trigger.
 * Specification: docs/device-spec.md section 8 (8.1 access, 8.2 template,
 * 8.3 write tracking, 8.4 (re)publication, 8.5 0xa55 gate and rules).
 * Interface: vivian-rsc.h.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/timer.h"
#include "system/memory.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-ipc.h"
#include "vivian-rpmsg.h"
#include "vivian-rsc.h"
#include "vivian-vq.h"
#include "vivian-vspace.h"

#define MOD "vivian-rsc"

#define RSC_A55_WORD        0xa55u
#define RSC_A55_RETRY_MS    2000    /* spec 8.5 rule 4 */
#define RSC_A55_RETRY_MAX   30
#define RSC_SEND_RETRY_MS   10      /* vivian_ipc_notify() said -VIV_EAGAIN */
#define RSC_STATUS_ACK      0x01
#define RSC_STATUS_DRIVER   0x02
#define RSC_STATUS_DRIVER_OK 0x04
#define RSC_VRING_DMA(q)    (VIVIAN_RSC_VRING0 + (q) * VIVIAN_RSC_VRING_STRIDE)
#define RSC_VRING_NUM(q)    (RSC_VRING_DMA(q) + 0x18)
#define RSC_VRING_ALIGN(q)  (RSC_VRING_DMA(q) + 0x1c)
#define RSC_TPL_NUM         0x200   /* Vivian DT vring_num */
#define RSC_TPL_ALIGN       0x10    /* Vivian DT align */

typedef enum RscA55State {
    A55_IDLE = 0,       /* not sent in this link cycle */
    A55_SENT,           /* in ring 2, not yet consumed */
    A55_QUIET,          /* consumed, no non-zero status seen yet (rule 5) */
    A55_DONE,           /* ring 2 carries vq notifications (rule 7) */
} RscA55State;

struct VivianRsc {
    VivianEPState *s;
    MemoryRegion io;
    uint8_t tbl[VIVIAN_RSC_SIZE];   /* backing store = what the AP reads */

    bool vdev_ready;
    VivianVdevInfo info;

    bool gate_hs;                   /* a55-gate=hs (property or hook) */
    bool vec11_unmask_seen;         /* masked->unmasked since last link down */
    bool gate_timer_armed;          /* vec11 timeout started this cycle */
    bool gate_timed_out;
    RscA55State a55;
    bool a55_masked_at_send;
    bool a55_unmasked_since_send;
    const char *a55_path;
    unsigned a55_retries;
    bool a55_exhausted_logged;
    QEMUTimer *a55_timer;           /* 2 s MSI retry / 10 ms send retry */
    QEMUTimer *gate_timer;          /* a55-vec11-timeout */

    Notifier link_notifier;
    Notifier mask_notifier;
    Notifier ipc_ready_notifier;
};

/* ------------------------------------------------------- the template */

typedef struct RscChan {
    const char *name;
    uint32_t src, dst;              /* AP view: src = AP address */
} RscChan;

/* spec 8.2: Vivian image template (default) and the DT variant (rsc-chans=dt) */
static const RscChan rsc_chans_template[] = {
    { "rpmsg-tty-channel", 0x401, 0x402 },
    { "brpc_server",       0x403, 0x404 },
    { "brpc_client",       0x405, 0x406 },
    { "rpmsg_chrdev:A55",  0x407, 0x408 },
};
static const RscChan rsc_chans_dt[] = {
    { "rpmsg-tty-channel", 0x401, 0x402 },
    { "brpc_server",       0x405, 0x406 },
    { "brpc_client",       0x403, 0x404 },
    { "rpmsg_chrdev:A55",  0x408, 0x407 },
};

void vivian_rsc_publish(VivianRsc *rsc)
{
    const RscChan *ch = rsc->s->cfg.rsc_chans_dt ? rsc_chans_dt
                                                 : rsc_chans_template;
    uint8_t *t = rsc->tbl;
    unsigned i;

    memset(t, 0, sizeof(rsc->tbl));
    stl_le_p(t + VIVIAN_RSC_CVDEV_CNT, 1);
    stl_le_p(t + VIVIAN_RSC_CHAN_NUM, ARRAY_SIZE(rsc_chans_template));
    stq_le_p(t + VIVIAN_RSC_SHM_PHYS, VIVIAN_V_A55_SHM);
    stq_le_p(t + VIVIAN_RSC_SHM_SIZE, VIVIAN_V_A55_SHM_SIZE);
    stl_le_p(t + VIVIAN_RSC_PEER_DOMAIN, VIVIAN_DOM_PCIE);
    stl_le_p(t + VIVIAN_RSC_PEER_IPC_EP, 0);
    stl_le_p(t + VIVIAN_RSC_PEER_TX_CHAN, 0);
    stl_le_p(t + VIVIAN_RSC_PEER_RX_CHAN, 0);
    for (i = 0; i < ARRAY_SIZE(rsc_chans_template); i++) {
        uint8_t *c = t + VIVIAN_RSC_CHANS + i * VIVIAN_RSC_CHAN_STRIDE;

        /* 32-byte NUL-padded name (memset above) */
        memcpy(c, ch[i].name, strlen(ch[i].name));
        stl_le_p(c + 0x20, ch[i].src);
        stl_le_p(c + 0x24, ch[i].dst);
    }
    /* 0x170 status / 0x171 own status stay 0; 0x180..0x1df stay 0 */
    stl_le_p(t + VIVIAN_RSC_NUM, RSC_TPL_NUM);
    stl_le_p(t + VIVIAN_RSC_ALIGN, RSC_TPL_ALIGN);
    VLOG_S(rsc->s->log, VIVIAN_STREAM_RSC, "rsc-publish", "cycle=%u chans=%s",
           vivian_link_cycle(rsc->s),
           rsc->s->cfg.rsc_chans_dt ? "dt" : "template");
}

/* -------------------------------------------------- field names (sym=) */

typedef struct RscField {
    uint16_t off;
    uint16_t size;
    char name[24];
} RscField;

static RscField rsc_fields[96];
static unsigned rsc_nfields;

static void field_add(uint16_t off, uint16_t size, const char *fmt, ...)
    G_GNUC_PRINTF(3, 4);
static void field_add(uint16_t off, uint16_t size, const char *fmt, ...)
{
    RscField *f = &rsc_fields[rsc_nfields++];
    va_list ap;

    assert(rsc_nfields <= ARRAY_SIZE(rsc_fields));
    f->off = off;
    f->size = size;
    va_start(ap, fmt);
    g_vsnprintf(f->name, sizeof(f->name), fmt, ap);
    va_end(ap);
}

/* Field map of entry 0 (spec 8.2, p0-dep-copro_virtio.md 3.1), sorted. */
static void fields_init(void)
{
    unsigned i;

    if (rsc_nfields) {
        return;
    }
    field_add(0x000, 4, "cvdev_cnt");
    field_add(0x004, 4, "rsv004");
    field_add(0x008, 4, "chan_num");
    field_add(0x00c, 4, "rsv00c");
    field_add(0x010, 8, "shm_phys");
    field_add(0x018, 8, "shm_size");
    field_add(0x020, 4, "peer_domain");
    field_add(0x024, 4, "peer_ipc_ep");
    field_add(0x028, 4, "peer_ipc_tx_chan");
    field_add(0x02c, 4, "peer_ipc_rx_chan");
    for (i = 0; i < 8; i++) {           /* chans[8] would overlap 0x170 */
        uint16_t c = VIVIAN_RSC_CHANS + i * VIVIAN_RSC_CHAN_STRIDE;
        field_add(c, 32, "chan%u.name", i);
        field_add(c + 0x20, 4, "chan%u.src", i);
        field_add(c + 0x24, 4, "chan%u.dst", i);
    }
    field_add(0x170, 1, "status");
    field_add(0x171, 1, "vstatus");
    field_add(0x172, 2, "rsv172");
    field_add(0x174, 4, "num");
    field_add(0x178, 4, "align");
    field_add(0x17c, 4, "rsv17c");
    for (i = 0; i < 2; i++) {
        uint16_t v = RSC_VRING_DMA(i);
        field_add(v, 8, "vring%u.dma", i);
        field_add(v + 0x08, 8, "vring%u.da", i);
        field_add(v + 0x10, 8, "vring%u.va", i);
        field_add(v + 0x18, 4, "vring%u.num", i);
        field_add(v + 0x1c, 4, "vring%u.align", i);
    }
    field_add(0x1c0, 8, "bufs_dma");
    field_add(0x1c8, 8, "bufs_da");
    field_add(0x1d0, 8, "bufs_va");
    field_add(0x1d8, 4, "bufs_len");
    field_add(0x1dc, 4, "rsv1dc");
    field_add(0x1e0, 8, "master_shm_dma");
    field_add(0x1e8, 8, "master_shm_size");
    field_add(0x1f0, 8, "slave_shm_dma");
    field_add(0x1f8, 8, "slave_shm_size");
}

/* "field[+0xd][,field..]" for [off, off+size); "" past the known fields. */
static void field_sym(hwaddr off, unsigned size, char *buf, size_t cap)
{
    size_t n = 0;
    unsigned i;

    buf[0] = 0;
    for (i = 0; i < rsc_nfields && n + 1 < cap; i++) {
        const RscField *f = &rsc_fields[i];

        if (off + size <= f->off || off >= f->off + f->size) {
            continue;
        }
        if (n) {
            n += g_snprintf(buf + n, cap - n, ",%s", f->name);
        } else if (off > f->off) {
            n += g_snprintf(buf + n, cap - n, "%s+0x%x", f->name,
                            (unsigned)(off - f->off));
        } else {
            n += g_snprintf(buf + n, cap - n, "%s", f->name);
        }
        n = MIN(n, cap - 1);
    }
}

static bool covers(hwaddr off, unsigned size, hwaddr byte)
{
    return byte >= off && byte < off + size;
}

static bool overlaps(hwaddr off, unsigned size, hwaddr f, unsigned fsize)
{
    return off < f + fsize && f < off + size;
}

/* -------------------------------------------------------- AP addresses */

static uint64_t vring_bytes(uint32_t num, uint32_t align)
{
    uint64_t used;

    if (!num || num > 0x8000 || !align || (align & (align - 1))) {
        return 0;
    }
    used = ((uint64_t)16 * num + 6 + 2ULL * num + align - 1) & ~(align - 1ULL);
    return used + 6 + 8ULL * num;
}

static uint32_t vring_num(VivianRsc *rsc, unsigned q)
{
    uint32_t n = ldl_le_p(rsc->tbl + RSC_VRING_NUM(q));

    return n ? n : ldl_le_p(rsc->tbl + VIVIAN_RSC_NUM);
}

static uint32_t vring_align(VivianRsc *rsc, unsigned q)
{
    uint32_t a = ldl_le_p(rsc->tbl + RSC_VRING_ALIGN(q));

    return a ? a : ldl_le_p(rsc->tbl + VIVIAN_RSC_ALIGN);
}

static void register_vring(VivianRsc *rsc, unsigned q)
{
    uint64_t dma = ldq_le_p(rsc->tbl + RSC_VRING_DMA(q));
    char sym[16];

    g_snprintf(sym, sizeof(sym), "ap:vring%u", q);
    if (dma) {
        vivian_dma_register(rsc->s, sym, dma,
                            vring_bytes(vring_num(rsc, q),
                                        vring_align(rsc, q)), 0, "vring");
    }
}

static void register_bufs(VivianRsc *rsc)
{
    uint64_t dma = ldq_le_p(rsc->tbl + VIVIAN_RSC_BUFS_DMA);

    if (dma) {
        vivian_dma_register(rsc->s, "ap:rpmsgbuf", dma,
                            ldl_le_p(rsc->tbl + VIVIAN_RSC_BUFS_LEN),
                            VIVIAN_RPMSG_BUF_SIZE, "rpmsgbuf");
    }
}

static void forget_ap_addresses(VivianRsc *rsc)
{
    vivian_log_sym_del(rsc->s->log, "ap:vring0");
    vivian_log_sym_del(rsc->s->log, "ap:vring1");
    vivian_log_sym_del(rsc->s->log, "ap:rpmsgbuf");
}

/* ---------------------------------------------------------------- 0xa55 */

static void a55_reset(VivianRsc *rsc)
{
    rsc->a55 = A55_IDLE;
    rsc->a55_masked_at_send = false;
    rsc->a55_unmasked_since_send = false;
    rsc->a55_path = NULL;
    rsc->a55_retries = 0;
    rsc->a55_exhausted_logged = false;
    rsc->vec11_unmask_seen = false;
    rsc->gate_timer_armed = false;
    rsc->gate_timed_out = false;
    if (rsc->a55_timer) {
        timer_del(rsc->a55_timer);
    }
    if (rsc->gate_timer) {
        timer_del(rsc->gate_timer);
    }
}

static void a55_arm(QEMUTimer *t, uint32_t ms)
{
    timer_mod(t, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + ms);
}

/* Quiet window over: ring 2 may carry vq notifications (rule 7). */
static void a55_done(VivianRsc *rsc)
{
    rsc->a55 = A55_DONE;
    vivian_vq_notify_flush(rsc->s->vq);
}

/*
 * Consumption check (rule 3), run before every later action. Returns true
 * once ring 2 has been consumed (state QUIET or DONE).
 */
static bool a55_check_consumed(VivianRsc *rsc)
{
    if (rsc->a55 != A55_SENT) {
        return rsc->a55 >= A55_QUIET;
    }
    if (!vivian_ipc_consumed(rsc->s->ipc, 0)) {
        return false;
    }
    rsc->a55_path = (rsc->a55_masked_at_send &&
                     !rsc->a55_unmasked_since_send) ? "sync" : "irq";
    rsc->a55 = A55_QUIET;
    timer_del(rsc->a55_timer);
    VLOG_S(rsc->s->log, VIVIAN_STREAM_RSC, "a55", "state=consumed path=%s",
           rsc->a55_path);
    return true;
}

static bool a55_gate_open(VivianRsc *rsc)
{
    VivianEPState *s = rsc->s;

    if (rsc->a55 != A55_IDLE || rsc->vdev_ready || !vivian_link_is_up(s) ||
        !vivian_ipc_mem_ready(s->ipc)) {
        return false;
    }
    if (rsc->gate_hs || rsc->gate_timed_out) {
        return true;
    }
    return rsc->vec11_unmask_seen && !vivian_msi_is_masked(s, VIVIAN_MSI_VQ);
}

static void a55_send(VivianRsc *rsc)
{
    VivianEPState *s = rsc->s;
    bool masked = vivian_msi_is_masked(s, VIVIAN_MSI_VQ);
    int r;

    /* rule 2: exactly one element {0xa55}, w advanced, MSI 11 (in ipc) */
    r = vivian_ipc_notify(s->ipc, RSC_A55_WORD, false);
    if (r < 0) {
        VLOG_X(s->log, VIVIAN_STREAM_RSC, "a55-send-fail", "err=%d", r);
        a55_arm(rsc->a55_timer, RSC_SEND_RETRY_MS);
        return;
    }
    timer_del(rsc->gate_timer);
    rsc->a55 = A55_SENT;
    rsc->a55_masked_at_send = masked;
    rsc->a55_unmasked_since_send = false;
    rsc->a55_path = masked ? "sync" : "irq";
    rsc->a55_retries = 0;
    VLOG_S(s->log, VIVIAN_STREAM_RSC, "a55", "state=sent path=%s",
           rsc->a55_path);
    a55_arm(rsc->a55_timer, RSC_A55_RETRY_MS);
}

static void a55_evaluate(VivianRsc *rsc)
{
    VivianEPState *s = rsc->s;

    if (rsc->a55 != A55_IDLE || rsc->vdev_ready) {
        return;
    }
    if (!rsc->gate_hs && !rsc->gate_timer_armed && vivian_link_is_up(s) &&
        vivian_ipc_mem_ready(s->ipc)) {
        /* vec11 gate: fall back to hs a55-vec11-timeout ms after mem ready */
        rsc->gate_timer_armed = true;
        a55_arm(rsc->gate_timer, s->cfg.a55_vec11_timeout_ms);
    }
    if (a55_gate_open(rsc)) {
        a55_send(rsc);
    }
}

static void a55_timer_cb(void *opaque)
{
    VivianRsc *rsc = opaque;
    VivianEPState *s = rsc->s;

    if (rsc->a55 == A55_IDLE) {
        a55_evaluate(rsc);          /* previous send attempt failed */
        return;
    }
    if (rsc->a55 != A55_SENT || a55_check_consumed(rsc)) {
        return;
    }
    if (!vivian_link_is_up(s) || vivian_msi_is_pending(s, VIVIAN_MSI_VQ)) {
        /* D3hot, or vector 11 masked and already latched: nothing to add */
        a55_arm(rsc->a55_timer, RSC_A55_RETRY_MS);
        return;
    }
    if (rsc->a55_retries >= RSC_A55_RETRY_MAX) {
        if (!rsc->a55_exhausted_logged) {
            rsc->a55_exhausted_logged = true;
            VLOG_X(s->log, VIVIAN_STREAM_RSC, "a55-retry-exhausted", "n=%u",
                   rsc->a55_retries);
        }
        return;
    }
    /* rule 4: only the MSI is re-sent, no new element */
    rsc->a55_retries++;
    vivian_ipc_msi_resend(s->ipc, 0);
    VLOG_S(s->log, VIVIAN_STREAM_RSC, "a55", "state=msi-retry n=%u",
           rsc->a55_retries);
    a55_arm(rsc->a55_timer, RSC_A55_RETRY_MS);
}

static void gate_timer_cb(void *opaque)
{
    VivianRsc *rsc = opaque;

    if (rsc->a55 != A55_IDLE || rsc->gate_hs || a55_gate_open(rsc)) {
        return;
    }
    rsc->gate_timed_out = true;
    VLOG_X(rsc->s->log, VIVIAN_STREAM_RSC, "a55-gate-timeout",
           "ms=%u unmask-seen=%d masked=%d", rsc->s->cfg.a55_vec11_timeout_ms,
           rsc->vec11_unmask_seen,
           vivian_msi_is_masked(rsc->s, VIVIAN_MSI_VQ));
    a55_evaluate(rsc);
}

/* Expiry of a model-pending MSI 11 (spec 6.5): ring 2 already consumed. */
static const char *msi11_expiry(void *opaque, unsigned vector)
{
    VivianRsc *rsc = opaque;

    return vivian_ipc_consumed(rsc->s->ipc, 0) ? "consumed" : NULL;
}

bool vivian_rsc_vq_notify_allowed(VivianRsc *rsc)
{
    return rsc->a55 == A55_IDLE || rsc->a55 == A55_DONE;
}

const char *vivian_rsc_a55_path(VivianRsc *rsc)
{
    return rsc->a55 == A55_IDLE ? NULL : rsc->a55_path;
}

void vivian_rsc_set_a55_gate_hs(VivianRsc *rsc, bool hs)
{
    rsc->gate_hs = hs;
    a55_evaluate(rsc);
}

/* ------------------------------------------------------- write decoding */

static void vdev_reset(VivianRsc *rsc)
{
    VLOG_S(rsc->s->log, VIVIAN_STREAM_RSC, "vdev-reset", NULL);
    rsc->vdev_ready = false;
    memset(&rsc->info, 0, sizeof(rsc->info));
    vivian_vq_stop(rsc->s->vq);
    vivian_rpmsg_flush(rsc->s->rpmsg, "vdev-reset");
    forget_ap_addresses(rsc);
}

static void driver_ok(VivianRsc *rsc)
{
    VivianLog *log = rsc->s->log;
    VivianVdevInfo *in = &rsc->info;
    g_autoptr(GString) missing = g_string_new(NULL);
    unsigned q;

    memset(in, 0, sizeof(*in));
    in->num = vring_num(rsc, 0);
    in->align = vring_align(rsc, 0);
    in->bufs_dma = ldq_le_p(rsc->tbl + VIVIAN_RSC_BUFS_DMA);
    in->bufs_len = ldl_le_p(rsc->tbl + VIVIAN_RSC_BUFS_LEN);
    in->peer_tx_chan = vivian_rsc_peer_tx_chan(rsc);
    in->peer_rx_chan = vivian_rsc_peer_rx_chan(rsc);
    for (q = 0; q < 2; q++) {
        in->vring_dma[q] = ldq_le_p(rsc->tbl + RSC_VRING_DMA(q));
        if (!in->vring_dma[q]) {
            g_string_append_printf(missing, "%svring%u",
                                   missing->len ? "," : "", q);
        }
    }
    if (!in->bufs_dma || !in->bufs_len) {
        g_string_append_printf(missing, "%sbufs", missing->len ? "," : "");
    }
    if (!vring_bytes(in->num, in->align) ||
        (in->num & (in->num - 1)) ||
        vring_num(rsc, 1) != in->num || vring_align(rsc, 1) != in->align) {
        g_string_append_printf(missing, "%sgeom", missing->len ? "," : "");
    }
    if (missing->len) {
        VLOG_X(log, VIVIAN_STREAM_RSC, "vdev-incomplete", "missing=%s",
               missing->str);
        return;
    }
    /* N15: symbols first (covers unusual write orders) */
    register_vring(rsc, 0);
    register_vring(rsc, 1);
    register_bufs(rsc);
    rsc->vdev_ready = true;
    VLOG_S(log, VIVIAN_STREAM_RSC, "vdev-ready",
           "bufs=ap:rpmsgbuf len=0x%x num=0x%x align=0x%x", in->bufs_len,
           in->num, in->align);
    if (rsc->a55 == A55_IDLE) {
        /* the AP did not wait for 0xa55: ring 2 is for vq notifications now */
        VLOG_X(log, VIVIAN_STREAM_RSC, "a55-not-sent", NULL);
        timer_del(rsc->gate_timer);
        rsc->a55 = A55_DONE;
    }
    vivian_vq_start(rsc->s->vq, in);
}

static bool status_step_ok(uint8_t from, uint8_t to)
{
    return to == 0 || to == from ||
           (from == 0 && to == RSC_STATUS_ACK) ||
           (from == RSC_STATUS_ACK &&
            to == (RSC_STATUS_ACK | RSC_STATUS_DRIVER)) ||
           (from == (RSC_STATUS_ACK | RSC_STATUS_DRIVER) &&
            to == (RSC_STATUS_ACK | RSC_STATUS_DRIVER | RSC_STATUS_DRIVER_OK));
}

static void status_written(VivianRsc *rsc, uint8_t from, uint8_t to)
{
    VivianLog *log = rsc->s->log;

    VLOG_S(log, VIVIAN_STREAM_RSC, "vdev-status", "from=0x%x to=0x%x", from,
           to);
    if (!status_step_ok(from, to)) {
        VLOG_X(log, VIVIAN_STREAM_RSC, "vdev-status-seq", "from=0x%x to=0x%x",
               from, to);
    }
    if (rsc->a55 == A55_QUIET && to != 0) {
        a55_done(rsc);          /* rule 5: quiet window ends */
    }
    if (to == 0) {
        vdev_reset(rsc);
    } else if ((to & RSC_STATUS_DRIVER_OK) && !(from & RSC_STATUS_DRIVER_OK)) {
        driver_ok(rsc);
    }
}

static void check_geometry(VivianRsc *rsc, unsigned q)
{
    uint32_t num = ldl_le_p(rsc->tbl + RSC_VRING_NUM(q));
    uint32_t align = ldl_le_p(rsc->tbl + RSC_VRING_ALIGN(q));
    uint32_t tnum = ldl_le_p(rsc->tbl + VIVIAN_RSC_NUM);
    uint32_t talign = ldl_le_p(rsc->tbl + VIVIAN_RSC_ALIGN);

    if (num != tnum || align != talign) {
        VLOG_X(rsc->s->log, VIVIAN_STREAM_RSC, "vq-geom",
               "q=%u num=0x%x align=0x%x tbl-num=0x%x tbl-align=0x%x", q, num,
               align, tnum, talign);
    }
}

/* ------------------------------------------------------------- MMIO */

static void log_access(VivianRsc *rsc, bool is_write, hwaddr off,
                       unsigned size, uint64_t val)
{
    char sym[96];
    const char *v = NULL;
    VivianStr b;

    field_sym(off, size, sym, sizeof(sym));
    if (size == 8 && (off == RSC_VRING_DMA(0) || off == RSC_VRING_DMA(1) ||
                      off == VIVIAN_RSC_BUFS_DMA)) {
        v = vivian_log_ap_addr(rsc->s->log, val, &b);
    }
    vivian_log_access(rsc->s->log, VIVIAN_STREAM_RSC, is_write, "rsc", off,
                      size, val, sym[0] ? sym : NULL, v);
    if (off & (size - 1)) {
        VLOG_X(rsc->s->log, VIVIAN_STREAM_RSC, "rsc-unaligned",
               "off=0x%x size=%u", (unsigned)off, size);
    }
}

static uint64_t rsc_read(void *opaque, hwaddr off, unsigned size)
{
    VivianRsc *rsc = opaque;
    uint64_t val;

    if (off + size > VIVIAN_RSC_SIZE) {
        return 0;               /* the memory core never splits like this */
    }
    a55_check_consumed(rsc);
    val = ldn_le_p(rsc->tbl + off, size);
    log_access(rsc, false, off, size, val);
    return val;
}

static void rsc_write(void *opaque, hwaddr off, uint64_t val, unsigned size)
{
    VivianRsc *rsc = opaque;
    uint8_t old_status = rsc->tbl[VIVIAN_RSC_STATUS];
    bool setup[2] = { false, false };
    unsigned q;

    if (off + size > VIVIAN_RSC_SIZE) {
        return;
    }
    a55_check_consumed(rsc);
    stn_le_p(rsc->tbl + off, size, val);

    /* N15: register the AP addresses before the line that carries them */
    for (q = 0; q < 2; q++) {
        if (covers(off, size, RSC_VRING_DMA(q) + 7)) {
            register_vring(rsc, q);
            setup[q] = true;
        }
    }
    if (covers(off, size, VIVIAN_RSC_BUFS_DMA + 7) ||
        (overlaps(off, size, VIVIAN_RSC_BUFS_LEN, 4) &&
         ldq_le_p(rsc->tbl + VIVIAN_RSC_BUFS_DMA))) {
        register_bufs(rsc);
    }
    log_access(rsc, true, off, size, val);

    for (q = 0; q < 2; q++) {
        if (overlaps(off, size, RSC_VRING_NUM(q), 8)) {
            check_geometry(rsc, q);
        }
        if (setup[q]) {
            VivianStr b;
            uint64_t dma = ldq_le_p(rsc->tbl + RSC_VRING_DMA(q));

            VLOG_S(rsc->s->log, VIVIAN_STREAM_RSC, "vq-setup",
                   "q=%u ring=%s num=0x%x align=0x%x", q,
                   vivian_log_ap_addr(rsc->s->log, dma, &b),
                   ldl_le_p(rsc->tbl + RSC_VRING_NUM(q)),
                   ldl_le_p(rsc->tbl + RSC_VRING_ALIGN(q)));
        }
    }
    if (covers(off, size, VIVIAN_RSC_STATUS)) {
        status_written(rsc, old_status, rsc->tbl[VIVIAN_RSC_STATUS]);
    }
}

/*
 * impl sizes equal valid sizes and unaligned accesses are accepted, so the
 * callbacks (and the transcript) see every AP access with its real width
 * (spec 8.1: ldrb/strb, 32/64-bit, one 8-byte store for two u32).
 */
/* frame-unlock gate (vivian-par.h): reached through an iATU alias of a BAR */
static bool rsc_accepts(void *opaque, hwaddr addr, unsigned size,
                        bool is_write, MemTxAttrs attrs)
{
    VivianRsc *rsc = opaque;

    return vivian_ep_mmio_accepts(rsc->s);
}

static const MemoryRegionOps rsc_ops = {
    .read = rsc_read,
    .write = rsc_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 1,
        .max_access_size = 8,
        .unaligned = true,
        .accepts = rsc_accepts,
    },
    .impl = {
        .min_access_size = 1,
        .max_access_size = 8,
        .unaligned = true,
    },
};

/* ---------------------------------------------------------- notifiers */

static void rsc_link_changed(Notifier *n, void *data)
{
    VivianRsc *rsc = container_of(n, VivianRsc, link_notifier);
    const VivianLinkEvent *ev = data;

    if (ev->new_state == VIVIAN_LINK_DOWN) {
        /* spec 1.1: virtio run state and AP addresses go, the table stays */
        rsc->vdev_ready = false;
        memset(&rsc->info, 0, sizeof(rsc->info));
        vivian_vq_stop(rsc->s->vq);
        a55_reset(rsc);
    } else if (ev->new_state == VIVIAN_LINK_UP &&
               ev->old_state == VIVIAN_LINK_DOWN) {
        vivian_rsc_publish(rsc);    /* spec 8.4: new link cycle */
        a55_evaluate(rsc);
    } else if (ev->new_state == VIVIAN_LINK_UP) {
        a55_evaluate(rsc);
    }
}

static void rsc_mask_changed(Notifier *n, void *data)
{
    VivianRsc *rsc = container_of(n, VivianRsc, mask_notifier);
    const VivianMsiMaskEvent *ev = data;

    if (ev->vector != VIVIAN_MSI_VQ || ev->masked) {
        return;
    }
    if (rsc->a55 == A55_SENT && !a55_check_consumed(rsc)) {
        rsc->a55_unmasked_since_send = true;
    }
    rsc->vec11_unmask_seen = true;
    a55_evaluate(rsc);
}

static void rsc_ipc_ready(Notifier *n, void *data)
{
    a55_evaluate(container_of(n, VivianRsc, ipc_ready_notifier));
}

/* ---------------------------------------------------------------- hook */

static void hook_a55_gate(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianRsc *rsc = opaque;

    if (!args || !*args) {
        vivian_hook_reply(ctx, "%s", rsc->gate_hs ? "hs" : "vec11");
    } else if (!strcmp(args, "vec11") || !strcmp(args, "hs")) {
        vivian_rsc_set_a55_gate_hs(rsc, !strcmp(args, "hs"));
        vivian_hook_reply(ctx, "ok");
    } else {
        vivian_hook_reply(ctx, "usage: a55-gate vec11|hs");
    }
}

/* ----------------------------------------------------------- lifecycle */

VivianRsc *vivian_rsc_new(VivianEPState *s)
{
    VivianRsc *rsc = g_new0(VivianRsc, 1);

    rsc->s = s;
    return rsc;
}

bool vivian_rsc_realize(VivianRsc *rsc, Error **errp)
{
    VivianEPState *s = rsc->s;

    fields_init();
    rsc->gate_hs = s->cfg.a55_gate_hs;
    memory_region_init_io(&rsc->io, OBJECT(s), &rsc_ops, rsc, "vivian-rsc",
                          VIVIAN_RSC_SIZE);
    /*
     * Reached from the device's own BAR fallback MMIO through the vspace
     * AddressSpace (translated accesses, spec 3.3): same owner device, so
     * QEMU's MMIO re-entrancy guard would reject the nested dispatch.
     */
    rsc->io.disable_reentrancy_guard = true;
    vivian_vspace_add_io(s->vspace, VIVIAN_V_RSC_A55, &rsc->io);
    rsc->a55_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, a55_timer_cb, rsc);
    rsc->gate_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, gate_timer_cb, rsc);
    rsc->link_notifier.notify = rsc_link_changed;
    vivian_link_notifier_add(s, &rsc->link_notifier);
    rsc->mask_notifier.notify = rsc_mask_changed;
    vivian_msi_mask_notifier_add(s, &rsc->mask_notifier);
    rsc->ipc_ready_notifier.notify = rsc_ipc_ready;
    vivian_ipc_ready_notifier_add(s->ipc, &rsc->ipc_ready_notifier);
    vivian_msi_set_expiry(s, VIVIAN_MSI_VQ, msi11_expiry, rsc);
    vivian_hooks_register(s->hooks, "a55-gate", hook_a55_gate, rsc,
                          "a55-gate [vec11|hs]: 0xa55 gate (spec 8.5)");
    return true;
}

void vivian_rsc_stop_timers(VivianRsc *rsc)
{
    if (rsc && rsc->a55_timer) {
        timer_del(rsc->a55_timer);
    }
    if (rsc && rsc->gate_timer) {
        timer_del(rsc->gate_timer);
    }
}

void vivian_rsc_reset(VivianRsc *rsc)
{
    rsc->vdev_ready = false;
    memset(&rsc->info, 0, sizeof(rsc->info));
    a55_reset(rsc);
    vivian_rsc_publish(rsc);
}

void vivian_rsc_free(VivianRsc *rsc)
{
    if (!rsc) {
        return;
    }
    timer_free(rsc->a55_timer);
    timer_free(rsc->gate_timer);
    g_free(rsc);
}

uint8_t vivian_rsc_status(VivianRsc *rsc)
{
    return rsc->tbl[VIVIAN_RSC_STATUS];
}

bool vivian_rsc_vdev_info(VivianRsc *rsc, VivianVdevInfo *out)
{
    if (!rsc->vdev_ready) {
        return false;
    }
    *out = rsc->info;
    return true;
}

unsigned vivian_rsc_peer_rx_chan(VivianRsc *rsc)
{
    return 0;   /* template value, spec 8.2 */
}

unsigned vivian_rsc_peer_tx_chan(VivianRsc *rsc)
{
    return 0;   /* template value, spec 8.2 */
}
