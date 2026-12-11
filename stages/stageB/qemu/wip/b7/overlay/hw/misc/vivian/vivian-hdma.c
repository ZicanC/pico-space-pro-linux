/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: DesignWare HDMA engine (stage B6).
 * Specification: docs/b6-hdma-spec.md section 2 (2.1 register block, 2.2
 * linked list, 2.3 direction, 2.4 transfer, 2.5 interrupts, 2.6 address
 * interpretation, 2.7 error cases). Interface: vivian-hdma.h; hooks and
 * transcript vocabulary: docs/b6-model.md.
 *
 * Register offsets, bit names and the linked-list element layout follow the
 * public definitions of mainline Linux drivers/dma/dw-edma/
 * dw-hdma-v0-regs.h and dw-hdma-v0-core.c (enum dw_hdma_control).
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "vivian-ep.h"
#include "vivian-dw.h"
#include "vivian-hdma.h"
#include "vivian-hooks.h"
#include "vivian-vspace.h"

/* struct dw_hdma_v0_ch_regs */
#define R_CH_EN             0x00
#define R_DOORBELL          0x04
#define R_LLP_LSB           0x10
#define R_LLP_MSB           0x14
#define R_CYCLE_SYNC        0x18
#define R_TRANSFER_SIZE     0x1c
#define R_SAR_LSB           0x20
#define R_DAR_LSB           0x28
#define R_CONTROL1          0x34
#define R_CH_STAT           0x80
#define R_INT_STAT          0x84
#define R_INT_SETUP         0x88
#define R_INT_CLEAR         0x8c
#define R_MSI_STOP_LSB      0x90
#define R_MSI_ABORT_LSB     0xa0
#define R_MSI_MSGDATA       0xa8
#define DIR_STRIDE          0x100
#define CH_STRIDE           0x200

/* HDMA_V0_* */
#define INT_STOP            (1u << 0)   /* int_stat / int_clear / mask */
#define INT_ABORT           (1u << 2)
#define SETUP_REMOTE_STOP   (1u << 3)
#define SETUP_REMOTE_ABORT  (1u << 5)
#define CONTROL1_LL_EN      (1u << 0)
#define DOORBELL_START      (1u << 0)
#define CH_EN_BIT           (1u << 0)

/* enum dw_hdma_control */
#define LL_CB               (1u << 0)
#define LL_TCB              (1u << 1)
#define LL_LLP              (1u << 2)
#define LL_ELEM_SIZE        24

/* ch_stat values (dw_hdma_v0_core_ch_status: 1 running, 3 done, else error) */
#define ST_IDLE             0
#define ST_RUNNING          1
#define ST_ABORTED          2
#define ST_STOPPED          3

#define BOUNCE_SIZE         0x10000

typedef struct VivianHdmaChan {
    VivianHdma *h;
    uint8_t ch;
    bool rd;
    bool llp_dirty;         /* llp written since the last list walk */
    uint64_t cursor;        /* next list element (address as the AP wrote it) */
    bool busy;              /* completion pending on the timer */
    bool pend_abort;
    const char *pend_why;
    unsigned pend_n;
    uint64_t pend_bytes;
    uint32_t pend_crc;
    QEMUTimer *timer;
    unsigned inject_abort;  /* x-hdma-abort: doorbells left to abort */
    /* statistics (x-hdma-state) */
    uint64_t n_doorbell, n_done, n_abort, bytes;
    uint32_t last_crc;
} VivianHdmaChan;

struct VivianHdma {
    VivianEPState *s;
    bool realized;
    uint8_t regs[VIVIAN_HDMA_SIZE];
    VivianHdmaChan chan[VIVIAN_HDMA_CHANS][2];  /* [ch][0 = wr, 1 = rd] */
    uint32_t delay_us;
    uint32_t crc_table[256];
    uint8_t *bounce;
    Notifier link_notifier;
    const VivianHdmaTap *tap;   /* stage B7 observer, NULL = none */
    void *tap_opaque;
};

/* ------------------------------------------------------------ helpers */

static uint32_t hdma_crc32(VivianHdma *h, uint32_t crc, const uint8_t *p,
                           uint64_t len)
{
    crc = ~crc;
    while (len--) {
        crc = h->crc_table[(crc ^ *p++) & 0xff] ^ (crc >> 8);
    }
    return ~crc;
}

static void hdma_crc_init(VivianHdma *h)
{
    unsigned i, k;

    for (i = 0; i < 256; i++) {
        uint32_t c = i;
        for (k = 0; k < 8; k++) {
            c = (c & 1) ? 0xedb88320u ^ (c >> 1) : c >> 1;
        }
        h->crc_table[i] = c;
    }
}

static uint32_t ld32(const uint8_t *p)
{
    return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint64_t ld64(const uint8_t *p)
{
    return ld32(p) | ((uint64_t)ld32(p + 4) << 32);
}

static void st32(uint8_t *p, uint32_t v)
{
    p[0] = v;
    p[1] = v >> 8;
    p[2] = v >> 16;
    p[3] = v >> 24;
}

static unsigned chan_base(const VivianHdmaChan *c)
{
    return c->ch * CH_STRIDE + (c->rd ? DIR_STRIDE : 0);
}

static uint32_t creg(const VivianHdmaChan *c, unsigned r)
{
    return ld32(&c->h->regs[chan_base(c) + r]);
}

static uint64_t creg64(const VivianHdmaChan *c, unsigned r)
{
    return ld64(&c->h->regs[chan_base(c) + r]);
}

static void creg_set(VivianHdmaChan *c, unsigned r, uint32_t v)
{
    st32(&c->h->regs[chan_base(c) + r], v);
}

static const char *dir_name(const VivianHdmaChan *c)
{
    return c->rd ? "rd" : "wr";
}

#define HLOG(c, cls, ev, fmt, ...)                                         \
    vivian_log_event((c)->h->s->log, cls, VIVIAN_STREAM_HDMA, ev,          \
                     "ch=%u dir=%s" fmt, (c)->ch, dir_name(c), ##__VA_ARGS__)

/* ------------------------------------------------- observer (stage B7) */

void vivian_hdma_set_tap(VivianHdma *h, const VivianHdmaTap *tap,
                         void *opaque)
{
    h->tap = tap;
    h->tap_opaque = opaque;
}

static bool hdma_tap_active(VivianHdma *h)
{
    return h->tap && h->tap->active(h->tap_opaque);
}

static void hdma_tap_event(VivianHdmaChan *c, VivianHdmaTapEvent ev)
{
    if (hdma_tap_active(c->h)) {
        c->h->tap->event(c->h->tap_opaque, c->ch, c->rd, ev);
    }
}

/* ------------------------------------------------------- completion */

static void hdma_msi(VivianHdmaChan *c, bool abort)
{
    VivianEPState *s = c->h->s;
    uint32_t setup = creg(c, R_INT_SETUP);
    uint64_t addr = creg64(c, abort ? R_MSI_ABORT_LSB : R_MSI_STOP_LSB);
    uint32_t data = creg(c, R_MSI_MSGDATA);
    const char *kind = abort ? "abort" : "stop";
    const char *why = NULL;
    VivianStr b;
    int v;

    if (setup & (abort ? INT_ABORT : INT_STOP)) {
        why = "masked";
    } else if (!(setup & (abort ? SETUP_REMOTE_ABORT : SETUP_REMOTE_STOP))) {
        why = "remote-off";
    }
    if (why) {
        HLOG(c, 'D', "msi-skip", " kind=%s why=%s", kind, why);
        return;
    }
    v = vivian_msi_lookup(s, addr, data);
    if (v >= 0) {
        HLOG(c, 'D', "msi", " kind=%s addr=%s data=+%d v=%d", kind,
             vivian_msi_addr_sym(addr, &b), v, v);
    } else {
        HLOG(c, 'D', "msi", " kind=%s addr=%s data=0x%x raw=1", kind,
             vivian_msi_addr_sym(addr, &b), data);
    }
    vivian_msi_message(s, addr, data);
}

static void hdma_finish(VivianHdmaChan *c)
{
    bool abort = c->pend_abort;

    c->busy = false;
    creg_set(c, R_CH_STAT, abort ? ST_ABORTED : ST_STOPPED);
    creg_set(c, R_INT_STAT,
             creg(c, R_INT_STAT) | (abort ? INT_ABORT : INT_STOP));
    if (abort) {
        c->n_abort++;
        HLOG(c, 'X', "abort", " why=%s", c->pend_why);
    } else {
        c->n_done++;
    }
    c->bytes += c->pend_bytes;
    c->last_crc = c->pend_crc;
    HLOG(c, 'D', "done", " st=%s n=%u bytes=0x%" PRIx64 " crc=0x%08x",
         abort ? "abort" : "done", c->pend_n, c->pend_bytes, c->pend_crc);
    hdma_tap_event(c, abort ? VIVIAN_HDMA_TAP_ABORT : VIVIAN_HDMA_TAP_DONE);
    hdma_msi(c, abort);
}

static void hdma_timer(void *opaque)
{
    VivianHdmaChan *c = opaque;

    if (c->busy) {
        hdma_finish(c);
    }
}

static void hdma_complete(VivianHdmaChan *c, const char *abort_why,
                          unsigned n, uint64_t bytes, uint32_t crc)
{
    c->pend_abort = abort_why != NULL;
    c->pend_why = abort_why;
    c->pend_n = n;
    c->pend_bytes = bytes;
    c->pend_crc = crc;
    c->busy = true;
    if (c->h->delay_us && c->timer) {
        timer_mod(c->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                            (int64_t)c->h->delay_us * 1000);
    } else {
        hdma_finish(c);
    }
}

static void hdma_cancel(VivianHdmaChan *c, const char *why)
{
    if (!c->busy) {
        return;
    }
    if (c->timer) {
        timer_del(c->timer);
    }
    c->busy = false;
    HLOG(c, 'D', "cancel", " why=%s", why);
    hdma_tap_event(c, VIVIAN_HDMA_TAP_CANCEL);
}

/* ------------------------------------------------------- data movement */

/*
 * One element. Returns the number of bytes moved; *crc is updated over the
 * moved bytes in order. V side: RAM only; a piece outside V RAM reads as
 * zeros (write channel) or is dropped (read channel). An AP-side failure
 * ends the element.
 */
static uint64_t hdma_move(VivianHdmaChan *c, unsigned i, uint32_t ctl,
                          uint64_t sz, uint64_t sar, uint64_t dar,
                          uint32_t *crc)
{
    VivianHdma *h = c->h;
    VivianEPState *s = h->s;
    uint64_t va = c->rd ? dar : sar, ap = c->rd ? sar : dar;
    uint64_t off = 0, moved = 0, miss_len = 0, miss_va = 0;
    uint32_t ecrc = 0;
    bool ap_fail = false, tap = c->rd && hdma_tap_active(h);
    VivianStr b;

    while (off < sz) {
        uint64_t span;
        uint8_t *p = vivian_vspace_ram_span(s->vspace, va + off, sz - off,
                                            &span);

        if (!p && tap) {
            /* captured by the observer instead of dropped */
            span = MIN(span, BOUNCE_SIZE);
            p = h->bounce;
        } else if (!p) {
            if (!miss_len) {
                miss_va = va + off;
            }
            miss_len += span;
            if (c->rd) {
                off += span;            /* destination dropped */
                continue;
            }
            span = MIN(span, BOUNCE_SIZE);
            memset(h->bounce, 0, span); /* source reads as zeros */
            p = h->bounce;
        }
        if (c->rd ? !vivian_dma_read(s, ap + off, p, span, "hdma")
                  : !vivian_dma_write(s, ap + off, p, span, "hdma")) {
            ap_fail = true;
            break;
        }
        ecrc = hdma_crc32(h, ecrc, p, span);
        *crc = hdma_crc32(h, *crc, p, span);
        if (tap) {
            h->tap->rd_data(h->tap_opaque, c->ch, va + off, p, span);
        }
        moved += span;
        off += span;
    }
    if (c->rd) {
        HLOG(c, 'D', "xfer", " i=%u sar=%s dar=V:0x%" PRIx64 " sz=0x%" PRIx64
             " cb=%u crc=0x%08x%s", i, vivian_log_ap_addr(s->log, sar, &b),
             dar, sz, ctl & LL_CB, ecrc, moved != sz ? " partial=1" : "");
    } else {
        HLOG(c, 'D', "xfer", " i=%u sar=V:0x%" PRIx64 " dar=%s sz=0x%" PRIx64
             " cb=%u crc=0x%08x%s", i, sar,
             vivian_log_ap_addr(s->log, dar, &b), sz, ctl & LL_CB, ecrc,
             moved != sz ? " partial=1" : "");
    }
    if (miss_len) {
        HLOG(c, 'X', "v-miss", " i=%u va=0x%" PRIx64 " len=0x%" PRIx64, i,
             miss_va, miss_len);
    }
    if (ap_fail) {
        HLOG(c, 'X', "elem-skip", " i=%u why=ap moved=0x%" PRIx64, i, moved);
    }
    return moved;
}

/* list element address as written by the AP -> host pointer (V RAM) */
static uint8_t *hdma_ll_ptr(VivianHdmaChan *c, uint64_t addr,
                            const char **why)
{
    VivianEPState *s = c->h->s;
    uint64_t va = addr;
    uint8_t *p;

    if (vivian_addr_in_own_bar(s, addr, LL_ELEM_SIZE)) {
        static const int bars[] = { 2, 4 };
        bool ok = false;
        unsigned i;

        for (i = 0; i < ARRAY_SIZE(bars) && !ok; i++) {
            uint64_t ba = vivian_bar_addr(s, bars[i]);

            if (ba != PCI_BAR_UNMAPPED && addr >= ba) {
                ok = vivian_dw_translate(s->dw, bars[i], addr - ba, &va);
            }
        }
        if (!ok) {
            *why = "llp-untranslated";
            return NULL;
        }
    }
    p = vivian_vspace_ram_ptr(s->vspace, va, LL_ELEM_SIZE);
    if (!p) {
        *why = "llp-not-ram";
    }
    return p;
}

static void hdma_start(VivianHdmaChan *c)
{
    VivianHdma *h = c->h;
    VivianEPState *s = h->s;
    uint32_t crc = 0, cycle = creg(c, R_CYCLE_SYNC);
    uint64_t bytes = 0;
    const char *why = NULL;
    unsigned n = 0, zero = 0;
    VivianStr b;

    c->n_doorbell++;
    if (!(creg(c, R_CH_EN) & CH_EN_BIT)) {
        HLOG(c, 'X', "doorbell-disabled", "%s", "");
        return;
    }
    if (c->busy) {
        HLOG(c, 'X', "doorbell-busy", "%s", "");
        return;
    }
    if (!vivian_link_is_up(s)) {
        HLOG(c, 'X', "doorbell-link", "%s", "");
        return;
    }
    creg_set(c, R_CH_STAT, ST_RUNNING);
    hdma_tap_event(c, VIVIAN_HDMA_TAP_START);

    if (creg(c, R_CONTROL1) & CONTROL1_LL_EN) {
        bool first = c->llp_dirty;

        if (first) {
            c->cursor = creg64(c, R_LLP_LSB);
            c->llp_dirty = false;
        }
        HLOG(c, 'S', "start", " mode=ll llp=%s first=%u cycle=0x%x",
             vivian_log_bus_addr(s->log, c->cursor, &b), first, cycle);
        if (c->inject_abort) {
            c->inject_abort--;
            why = "inject";
        } else if (!c->cursor) {
            why = "llp-zero";
        }
        while (!why) {
            uint64_t at = c->cursor;
            uint8_t *e;
            uint32_t ctl;

            if (n + zero >= VIVIAN_HDMA_LL_MAX) {
                HLOG(c, 'X', "ll-overrun", " n=%u", n + zero);
                why = "ll-overrun";
                break;
            }
            e = hdma_ll_ptr(c, at, &why);
            if (!e) {
                break;
            }
            ctl = ld32(e);
            if (ctl & LL_LLP) {
                c->cursor = ld64(e + 8);
                HLOG(c, 'D', "link", " i=%u ctl=0x%x llp=%s", n + zero, ctl,
                     vivian_log_bus_addr(s->log, c->cursor, &b));
                if (ctl & LL_TCB) {
                    break;
                }
                if (c->cursor == at) {
                    HLOG(c, 'X', "ll-overrun", " n=%u loop=1", n + zero);
                    why = "ll-overrun";
                }
                continue;
            }
            c->cursor = at + LL_ELEM_SIZE;
            if (!ld32(e + 4)) {
                zero++;                 /* counted, not logged one by one */
                continue;
            }
            bytes += hdma_move(c, n, ctl, ld32(e + 4), ld64(e + 8),
                               ld64(e + 16), &crc);
            n++;
        }
        if (zero) {
            HLOG(c, 'X', "elem-zero", " n=%u", zero);
        }
    } else {
        uint32_t sz = creg(c, R_TRANSFER_SIZE);

        HLOG(c, 'S', "start", " mode=single cycle=0x%x", cycle);
        if (c->inject_abort) {
            c->inject_abort--;
            why = "inject";
        } else if (!sz) {
            HLOG(c, 'X', "elem-zero", " n=1");
        } else {
            bytes = hdma_move(c, 0, 0, sz, creg64(c, R_SAR_LSB),
                              creg64(c, R_DAR_LSB), &crc);
            n = 1;
        }
    }
    hdma_complete(c, why, n, bytes, crc);
}

/* ------------------------------------------------- register semantics */

/* side effects of a write that touched the 32-bit register at roff */
static void hdma_reg_written(VivianHdmaChan *c, unsigned roff, uint32_t old,
                             bool from_ap)
{
    VivianHdma *h = c->h;
    uint32_t val = creg(c, roff);

    if (from_ap && c->ch >= h->s->cfg.hdma_ap_chans) {
        /* the engine-off loop of the AP driver touches all 8 channels */
        bool off_seq = (roff == R_CH_EN && val == 0) ||
                       ((roff == R_INT_SETUP || roff == R_INT_CLEAR) &&
                        val == (INT_STOP | INT_ABORT));
        if (!off_seq) {
            HLOG(c, 'X', "ap-wrote-local-chan", " off=0x%x val=0x%x", roff,
                 val);
        }
    }
    switch (roff) {
    case R_CH_STAT:
    case R_INT_STAT:
        creg_set(c, roff, old);         /* read-only status */
        break;
    case R_INT_CLEAR:
        creg_set(c, R_INT_STAT, creg(c, R_INT_STAT) & ~val);
        break;
    case R_LLP_LSB:
    case R_LLP_MSB:
        c->llp_dirty = true;
        break;
    case R_CH_EN:
        if (!(val & CH_EN_BIT)) {
            hdma_cancel(c, "ch-en");
            creg_set(c, R_CH_STAT, ST_IDLE);
        }
        break;
    case R_DOORBELL:
        if (val & DOORBELL_START) {
            hdma_start(c);
        }
        break;
    default:
        break;
    }
}

static void hdma_store(VivianHdma *h, hwaddr off, uint64_t val,
                       unsigned size, bool from_ap)
{
    hwaddr first = off & ~3ULL, last = (off + size - 1) & ~3ULL, r;
    uint32_t old[2] = { 0, 0 };
    unsigned i;

    for (r = first, i = 0; r <= last && i < 2; r += 4, i++) {
        old[i] = ld32(&h->regs[r]);
    }
    for (i = 0; i < size; i++) {
        h->regs[off + i] = val >> (8 * i);
    }
    for (r = first, i = 0; r <= last && i < 2; r += 4, i++) {
        VivianHdmaChan *c = &h->chan[r / CH_STRIDE]
                                    [(r % CH_STRIDE) / DIR_STRIDE];
        hdma_reg_written(c, r % DIR_STRIDE, old[i], from_ap);
    }
}

uint64_t vivian_hdma_read(VivianHdma *h, hwaddr off, unsigned size)
{
    uint64_t val = 0;
    unsigned i;

    for (i = 0; i < size; i++) {
        val |= (uint64_t)h->regs[off + i] << (8 * i);
    }
    vivian_log_access(h->s->log, VIVIAN_STREAM_HDMA, false,
                      VIVIAN_STREAM_HDMA, off, size, val, NULL, NULL);
    return val;
}

void vivian_hdma_write(VivianHdma *h, hwaddr off, uint64_t val,
                       unsigned size)
{
    vivian_log_access(h->s->log, VIVIAN_STREAM_HDMA, true,
                      VIVIAN_STREAM_HDMA, off, size, val, NULL, NULL);
    hdma_store(h, off, val, size, true);
}

/* ---------------------------------------------------------------- link */

static void hdma_link_changed(Notifier *n, void *data)
{
    VivianHdma *h = container_of(n, VivianHdma, link_notifier);
    const VivianLinkEvent *ev = data;
    unsigned ch, d;

    if (ev->new_state == VIVIAN_LINK_UP) {
        return;
    }
    for (ch = 0; ch < VIVIAN_HDMA_CHANS; ch++) {
        for (d = 0; d < 2; d++) {
            VivianHdmaChan *c = &h->chan[ch][d];

            if (c->busy) {
                hdma_cancel(c, "link");
                creg_set(c, R_CH_STAT, ST_IDLE);
            }
        }
    }
}

/* --------------------------------------------------------------- hooks */

static bool parse_u64(const char *w, uint64_t *v)
{
    char *end;

    if (!w || !*w) {
        return false;
    }
    *v = g_ascii_strtoull(w, &end, 0);
    return *end == 0;
}

static VivianHdmaChan *parse_chan(VivianHdma *h, char **w)
{
    uint64_t ch;

    if (!w[0] || !w[1] || !parse_u64(w[0], &ch) || ch >= VIVIAN_HDMA_CHANS ||
        (strcmp(w[1], "wr") && strcmp(w[1], "rd"))) {
        return NULL;
    }
    return &h->chan[ch][!strcmp(w[1], "rd")];
}

/* pattern byte i for a seed: shared with the guest-side test module */
static uint8_t hdma_pattern(uint32_t seed, uint32_t i)
{
    return (uint32_t)((i + seed) * 0x9e3779b1u) >> 24;
}

static void hook_fill(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianHdma *h = opaque;
    g_auto(GStrv) w = g_strsplit(args ? args : "", " ", 3);
    uint64_t va, len, seed, i;
    uint8_t *p;

    if (g_strv_length(w) != 3 || !parse_u64(w[0], &va) ||
        !parse_u64(w[1], &len) || !parse_u64(w[2], &seed) || !len) {
        vivian_hook_reply(ctx, "err usage");
        return;
    }
    p = vivian_vspace_ram_ptr(h->s->vspace, va, len);
    if (!p) {
        vivian_hook_reply(ctx, "err not-ram");
        return;
    }
    for (i = 0; i < len; i++) {
        p[i] = hdma_pattern(seed, i);
    }
    vivian_hook_reply(ctx, "ok len=0x%" PRIx64 " crc=0x%08x", len,
                      hdma_crc32(h, 0, p, len));
}

static void hook_sum(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianHdma *h = opaque;
    g_auto(GStrv) w = g_strsplit(args ? args : "", " ", 2);
    uint64_t va, len;
    uint8_t *p;

    if (g_strv_length(w) != 2 || !parse_u64(w[0], &va) ||
        !parse_u64(w[1], &len) || !len) {
        vivian_hook_reply(ctx, "err usage");
        return;
    }
    p = vivian_vspace_ram_ptr(h->s->vspace, va, len);
    if (!p) {
        vivian_hook_reply(ctx, "err not-ram");
        return;
    }
    vivian_hook_reply(ctx, "ok len=0x%" PRIx64 " crc=0x%08x", len,
                      hdma_crc32(h, 0, p, len));
}

static void hook_peek(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianHdma *h = opaque;
    g_auto(GStrv) w = g_strsplit(args ? args : "", " ", 2);
    uint64_t va, len, i;
    char hex[2 * 64 + 1];
    uint8_t *p;

    if (g_strv_length(w) != 2 || !parse_u64(w[0], &va) ||
        !parse_u64(w[1], &len) || !len || len > 64) {
        vivian_hook_reply(ctx, "err usage");
        return;
    }
    p = vivian_vspace_ram_ptr(h->s->vspace, va, len);
    if (!p) {
        vivian_hook_reply(ctx, "err not-ram");
        return;
    }
    for (i = 0; i < len; i++) {
        g_snprintf(hex + 2 * i, 3, "%02x", p[i]);
    }
    vivian_hook_reply(ctx, "ok %s", hex);
}

static void hook_reg(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianHdma *h = opaque;
    g_auto(GStrv) w = g_strsplit(args ? args : "", " ", 4);
    VivianHdmaChan *c = parse_chan(h, w);
    uint64_t off, val;

    if (!c || !parse_u64(w[2], &off) || off > DIR_STRIDE - 4 || (off & 3) ||
        (w[3] && !parse_u64(w[3], &val))) {
        vivian_hook_reply(ctx, "err usage");
        return;
    }
    if (w[3]) {
        /* Vivian-local programming: same semantics, no AP access line */
        hdma_store(h, chan_base(c) + off, (uint32_t)val, 4, false);
    }
    vivian_hook_reply(ctx, "ok 0x%x", creg(c, off));
}

static void hook_abort(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianHdma *h = opaque;
    g_auto(GStrv) w = g_strsplit(args ? args : "", " ", 3);
    VivianHdmaChan *c = parse_chan(h, w);
    uint64_t n = 1;

    if (!c || (w[2] && !parse_u64(w[2], &n)) || n > 1000000) {
        vivian_hook_reply(ctx, "err usage");
        return;
    }
    c->inject_abort = n;
    vivian_hook_reply(ctx, "ok %u", c->inject_abort);
}

static void hook_delay(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianHdma *h = opaque;
    uint64_t us;

    if (args && *args) {
        if (!parse_u64(args, &us) || us > 3600u * 1000 * 1000) {
            vivian_hook_reply(ctx, "err usage");
            return;
        }
        h->delay_us = us;
    }
    vivian_hook_reply(ctx, "ok %u", h->delay_us);
}

static void hook_state(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianHdma *h = opaque;
    g_auto(GStrv) w = g_strsplit(args ? args : "", " ", 2);
    VivianHdmaChan *c = parse_chan(h, w);

    if (!c) {
        g_autoptr(GString) out = g_string_new("ok");
        unsigned ch, d;

        if (args && *args) {
            vivian_hook_reply(ctx, "err usage");
            return;
        }
        for (ch = 0; ch < VIVIAN_HDMA_CHANS; ch++) {
            for (d = 0; d < 2; d++) {
                c = &h->chan[ch][d];
                if (c->n_doorbell) {
                    g_string_append_printf(out, " %s%u:%" PRIu64 "/%" PRIu64
                                           "/%" PRIu64, dir_name(c), ch,
                                           c->n_doorbell, c->n_done,
                                           c->n_abort);
                }
            }
        }
        vivian_hook_reply(ctx, "%s", out->str);
        return;
    }
    vivian_hook_reply(ctx, "ok en=%u stat=%u int=0x%x busy=%u db=%" PRIu64
                      " done=%" PRIu64 " abort=%" PRIu64 " bytes=0x%" PRIx64
                      " crc=0x%08x", creg(c, R_CH_EN) & 1,
                      creg(c, R_CH_STAT) & 3, creg(c, R_INT_STAT), c->busy,
                      c->n_doorbell, c->n_done, c->n_abort, c->bytes,
                      c->last_crc);
}

/* ------------------------------------------------------------ lifecycle */

VivianHdma *vivian_hdma_new(VivianEPState *s)
{
    VivianHdma *h = g_new0(VivianHdma, 1);
    unsigned ch, d;

    h->s = s;
    hdma_crc_init(h);
    h->bounce = g_malloc0(BOUNCE_SIZE);
    for (ch = 0; ch < VIVIAN_HDMA_CHANS; ch++) {
        for (d = 0; d < 2; d++) {
            h->chan[ch][d].h = h;
            h->chan[ch][d].ch = ch;
            h->chan[ch][d].rd = d;
        }
    }
    return h;
}

bool vivian_hdma_realize(VivianHdma *h, Error **errp)
{
    VivianEPState *s = h->s;
    unsigned ch, d;

    if (s->cfg.hdma_ap_chans > VIVIAN_HDMA_CHANS) {
        error_setg(errp, "vivian-ep: hdma-ap-chans must be 0..%u",
                   VIVIAN_HDMA_CHANS);
        return false;
    }
    for (ch = 0; ch < VIVIAN_HDMA_CHANS; ch++) {
        for (d = 0; d < 2; d++) {
            h->chan[ch][d].timer = timer_new_ns(QEMU_CLOCK_VIRTUAL,
                                                hdma_timer, &h->chan[ch][d]);
        }
    }
    h->delay_us = s->cfg.hdma_delay_us;
    h->link_notifier.notify = hdma_link_changed;
    vivian_link_notifier_add(s, &h->link_notifier);
    vivian_hooks_register(s->hooks, "x-hdma-fill", hook_fill, h,
                          "x-hdma-fill <va> <len> <seed>: pattern into V RAM");
    vivian_hooks_register(s->hooks, "x-hdma-sum", hook_sum, h,
                          "x-hdma-sum <va> <len>: crc32 of V RAM");
    vivian_hooks_register(s->hooks, "x-hdma-peek", hook_peek, h,
                          "x-hdma-peek <va> <len<=64>: hex bytes of V RAM");
    vivian_hooks_register(s->hooks, "x-hdma-reg", hook_reg, h,
                          "x-hdma-reg <ch> wr|rd <off> [val]: channel register"
                          " (write = Vivian-local programming)");
    vivian_hooks_register(s->hooks, "x-hdma-abort", hook_abort, h,
                          "x-hdma-abort <ch> wr|rd [n]: abort the next n"
                          " doorbells");
    vivian_hooks_register(s->hooks, "x-hdma-delay", hook_delay, h,
                          "x-hdma-delay [us]: completion delay");
    vivian_hooks_register(s->hooks, "x-hdma-state", hook_state, h,
                          "x-hdma-state [<ch> wr|rd]: channel state/counters");
    h->realized = true;
    return true;
}

void vivian_hdma_stop_timers(VivianHdma *h)
{
    unsigned ch, d;

    if (!h) {
        return;
    }
    for (ch = 0; ch < VIVIAN_HDMA_CHANS; ch++) {
        for (d = 0; d < 2; d++) {
            if (h->chan[ch][d].timer) {
                timer_del(h->chan[ch][d].timer);
            }
            h->chan[ch][d].busy = false;
        }
    }
}

void vivian_hdma_reset(VivianHdma *h)
{
    unsigned ch, d;

    vivian_hdma_stop_timers(h);
    memset(h->regs, 0, sizeof(h->regs));
    for (ch = 0; ch < VIVIAN_HDMA_CHANS; ch++) {
        for (d = 0; d < 2; d++) {
            VivianHdmaChan *c = &h->chan[ch][d];

            c->llp_dirty = false;
            c->cursor = 0;
            c->inject_abort = 0;
            c->n_doorbell = c->n_done = c->n_abort = c->bytes = 0;
            c->last_crc = 0;
        }
    }
    h->delay_us = h->s->cfg.hdma_delay_us;
}

void vivian_hdma_free(VivianHdma *h)
{
    unsigned ch, d;

    if (!h) {
        return;
    }
    for (ch = 0; ch < VIVIAN_HDMA_CHANS; ch++) {
        for (d = 0; d < 2; d++) {
            if (h->chan[ch][d].timer) {
                timer_free(h->chan[ch][d].timer);
            }
        }
    }
    g_free(h->bounce);
    g_free(h);
}
