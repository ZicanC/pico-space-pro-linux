/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: PL320 channels, register mode, tx-ack, domain-4
 * send queues. Specification: docs/device-spec.md 5.1-5.5 (and 6.6 / 7 for
 * the hand-off to vivian-ipc). Interface and log formats: vivian-mbox.h.
 *
 * Register naming follows the public ARM PL320 IPCM layout (also used by
 * mainline drivers/mailbox/pl320-ipc.c): per 0x40-byte mailbox SOURCE,
 * DSET, DCLEAR, DSTATUS, MODE, MSET, MCLEAR, MSTATUS, SEND, DR0..DR6.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-ipc.h"
#include "vivian-mbox.h"
#include "vivian-vspace.h"

#define MBOX_BLOCK_SIZE     0x1000
#define MBOX_STUCK_MS       1000

typedef struct VivianMboxBlock VivianMboxBlock;

typedef struct VivianMboxChan {
    VivianMboxBlock *blk;           /* back pointers (kept across reset) */
    unsigned idx;
    /* AP->V channels (domains 1/2/3/5) */
    uint8_t dr_written;             /* DRs written since the last doorbell */
    bool send0_seen;                /* SEND=0 since the last doorbell */
    bool stall_pending;             /* doorbell swallowed by ipc-stall (P3) */
    bool stall_send0;               /* ... its SEND=0 flag */
    unsigned stall_n;               /* ... its DR count */
    /* V->AP channels (domain 4) */
    VivianIpcMsg fifo[VIVIAN_MBOX_TXQ_DEPTH];
    unsigned head;
    unsigned count;
    bool in_flight;
    QEMUTimer *stuck_timer;
} VivianMboxChan;

struct VivianMboxBlock {
    VivianMbox *mb;
    int dom;
    unsigned nchan;
    const char *space;
    uint64_t va;                    /* PLC blocks: V address */
    int txack_base;                 /* -1: no tx-ack (domain 5) / RX domain */
    uint8_t regs[MBOX_BLOCK_SIZE];
    VivianMboxChan ch[VIVIAN_PCIE_CHANS];
    MemoryRegion mr;                /* PLC blocks only */
};

struct VivianMbox {
    VivianEPState *s;
    bool realized;
    bool stalled;
    VivianMboxBlock blk[VIVIAN_NUM_DOMS];   /* indexed by domain, 0 unused */
    Notifier link_notifier;
};

static const struct {
    int dom;
    const char *space;
    const char *mr_name;
    uint64_t va;
    unsigned nchan;
    int txack_base;
} vivian_mbox_doms[] = {
    { VIVIAN_DOM_SCP,  "plc.scp", "vivian.plc.scp", VIVIAN_V_PLC_SCP,
      VIVIAN_PLC_CHANS, VIVIAN_MSI_TXACK_SCP },
    { VIVIAN_DOM_A55,  "plc.a55", "vivian.plc.a55", VIVIAN_V_PLC_A55,
      VIVIAN_PLC_CHANS, VIVIAN_MSI_TXACK_A55 },
    { VIVIAN_DOM_SH0,  "plc.sh0", "vivian.plc.sh0", VIVIAN_V_PLC_SH0,
      VIVIAN_PLC_CHANS, VIVIAN_MSI_TXACK_SH0 },
    { VIVIAN_DOM_PCIE, "mbx", NULL, 0, VIVIAN_PCIE_CHANS, -1 },
    { VIVIAN_DOM_SH1,  "plc.sh1", "vivian.plc.sh1", VIVIAN_V_PLC_SH1,
      VIVIAN_PLC_CHANS, -1 },
};

/* ------------------------------------------------------------ helpers */

static uint32_t ld32(const uint8_t *p)
{
    return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void st32(uint8_t *p, uint32_t v)
{
    p[0] = v;
    p[1] = v >> 8;
    p[2] = v >> 16;
    p[3] = v >> 24;
}

static const char *chan_reg_name(unsigned roff)
{
    static const char *const names[] = {
        "SOURCE", "DSET", "DCLEAR", "DSTATUS", "MODE", "MSET", "MCLEAR",
        "MSTATUS", "SEND", "DR0", "DR1", "DR2", "DR3", "DR4", "DR5", "DR6",
    };

    if (roff & 3 || roff / 4 >= ARRAY_SIZE(names)) {
        return NULL;
    }
    return names[roff / 4];
}

static void log_access(VivianMboxBlock *b, bool is_write, hwaddr off,
                       unsigned size, uint64_t val)
{
    unsigned c = off / VIVIAN_MBOX_CHAN_STRIDE;
    unsigned roff = off % VIVIAN_MBOX_CHAN_STRIDE;
    const char *name = chan_reg_name(roff);
    VivianStr st, sym;

    if (name) {
        g_snprintf(sym.s, sizeof(sym.s), "c%u.%s", c, name);
    } else {
        g_snprintf(sym.s, sizeof(sym.s), "c%u+0x%x", c, roff);
    }
    vivian_log_access(b->mb->s->log, vivian_log_stream_ipc(&st, b->dom, c),
                      is_write, b->space, off, size, val, sym.s, NULL);
}

static uint32_t send_reg(VivianMboxBlock *b, unsigned c)
{
    return ld32(&b->regs[c * VIVIAN_MBOX_CHAN_STRIDE + VIVIAN_MBOX_SEND]);
}

static void set_send(VivianMboxBlock *b, unsigned c, uint32_t v)
{
    st32(&b->regs[c * VIVIAN_MBOX_CHAN_STRIDE + VIVIAN_MBOX_SEND], v);
}

/* ---------------------------------------------- AP -> V (1/2/3/5) */

/* deliver one AP->V doorbell: memory mode or register mode (spec 5.3) */
static void ap_doorbell_deliver(VivianMboxBlock *b, unsigned c, unsigned n,
                                bool send0)
{
    VivianMbox *mb = b->mb;
    VivianEPState *s = mb->s;
    VivianIpcMsg m = { .n = n };
    unsigned i;
    VivianStr st;

    if (b->dom == VIVIAN_DOM_A55 && c < VIVIAN_PLC_CHANS && send0 &&
        vivian_ipc_ring_known(s->ipc)) {
        /* memory-mode doorbell: SEND unchanged, no tx-ack (spec 5.3) */
        vivian_ipc_ap_mem_doorbell(s->ipc, c);
        return;
    }
    for (i = 0; i < m.n; i++) {
        m.w[i] = ld32(&b->regs[c * VIVIAN_MBOX_CHAN_STRIDE + VIVIAN_MBOX_DR0 +
                               4 * i]);
    }
    if (b->dom == VIVIAN_DOM_A55 && c < VIVIAN_PLC_CHANS &&
        vivian_ipc_hs_state(s->ipc) == VIVIAN_HS_MEM) {
        VLOG_X(s->log, vivian_log_stream_ipc(&st, b->dom, c),
               "ipc-reg-after-mem", "d=%d c=%u", b->dom, c);
    }
    set_send(b, c, 2);
    if (b->txack_base >= 0) {
        vivian_msi(s, b->txack_base + c);
    }
    vivian_ipc_ap_message(s->ipc, b->dom, c, &m);
}

static void ap_doorbell(VivianMboxBlock *b, unsigned c)
{
    VivianMbox *mb = b->mb;
    VivianEPState *s = mb->s;
    VivianMboxChan *ch = &b->ch[c];
    bool send0 = ch->send0_seen;
    unsigned i, n = 0;
    VivianStr st;

    for (i = 0; i < VIVIAN_IPC_WORDS; i++) {
        if (ch->dr_written & (1u << i)) {
            n = i + 1;
        }
    }
    ch->send0_seen = false;
    ch->dr_written = 0;

    if (mb->stalled) {
        /*
         * spec 5.3 / 16: SEND stays 1, no MSI, no delivery. P3 choice: the
         * doorbell is remembered and delivered at "ipc-stall off" if SEND is
         * still 1 then (a frozen Vivian services its pending interrupt when
         * it resumes), so the channel is not dead until the next link cycle.
         */
        VLOG_S(s->log, vivian_log_stream_ipc(&st, b->dom, c), "ipc-stalled",
               "d=%d c=%u", b->dom, c);
        ch->stall_pending = true;
        ch->stall_send0 = send0;
        ch->stall_n = n;
        return;
    }
    ap_doorbell_deliver(b, c, n, send0);
}

static void ap_send_write(VivianMboxBlock *b, unsigned c, uint32_t v)
{
    VivianMboxChan *ch = &b->ch[c];
    VivianStr st;

    switch (v) {
    case 0:
        ch->send0_seen = true;
        if (b->dom == VIVIAN_DOM_A55 && c < VIVIAN_PLC_CHANS) {
            vivian_ipc_ap_send0(b->mb->s->ipc, b->dom, c);
        }
        break;
    case 1:
        ap_doorbell(b, c);
        break;
    default:
        VLOG_X(b->mb->s->log, vivian_log_stream_ipc(&st, b->dom, c),
               "ipc-unexpected-send", "d=%d c=%u v=0x%x", b->dom, c, v);
        break;
    }
}

/* ----------------------------------------------------- V -> AP (4) */

static void mbox_tx_next(VivianMbox *mb, unsigned c)
{
    VivianMboxBlock *b = &mb->blk[VIVIAN_DOM_PCIE];
    VivianMboxChan *ch = &b->ch[c];
    VivianEPState *s = mb->s;
    VivianIpcMsg m;
    g_autofree char *words = NULL;
    VivianStr st;
    unsigned i;

    if (ch->in_flight || !ch->count ||
        vivian_link_state(s) != VIVIAN_LINK_UP) {
        return;
    }
    m = ch->fifo[ch->head];
    ch->head = (ch->head + 1) % VIVIAN_MBOX_TXQ_DEPTH;
    ch->count--;
    for (i = 0; i < VIVIAN_IPC_WORDS; i++) {
        st32(&b->regs[c * VIVIAN_MBOX_CHAN_STRIDE + VIVIAN_MBOX_DR0 + 4 * i],
             i < m.n ? m.w[i] : 0);
    }
    set_send(b, c, 1);
    ch->in_flight = true;
    timer_mod(ch->stuck_timer,
              qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + MBOX_STUCK_MS);
    words = vivian_log_fmt_words(m.w, m.n);
    VLOG_S(s->log, c ? vivian_log_stream_lipc(&st, m.w[0])
                     : vivian_log_stream_ipc(&st, VIVIAN_DOM_PCIE, 0),
           "ipc-rx", "d=4 c=%u mode=reg %s", c, words);
    vivian_msi(s, VIVIAN_MSI_RX_BASE + c);
}

static void mbox_stuck(void *opaque)
{
    VivianMboxChan *ch = opaque;
    VivianStr st;

    if (!ch->in_flight) {
        return;
    }
    VLOG_X(ch->blk->mb->s->log,
           vivian_log_stream_ipc(&st, VIVIAN_DOM_PCIE, ch->idx),
           "ipc-rx-stuck", "d=4 c=%u", ch->idx);
}

static void ap_ack_write(VivianMboxBlock *b, unsigned c, uint32_t v)
{
    VivianMbox *mb = b->mb;
    VivianMboxChan *ch = &b->ch[c];
    VivianStr st;

    if (v != 2) {
        return;                         /* stored and logged only */
    }
    if (ch->in_flight) {
        ch->in_flight = false;
        timer_del(ch->stuck_timer);
        VLOG_S(mb->s->log, vivian_log_stream_ipc(&st, VIVIAN_DOM_PCIE, c),
               "ipc-ack", "d=4 c=%u", c);
        vivian_ipc_ap_ack(mb->s->ipc, c, false);
        mbox_tx_next(mb, c);
    } else {
        VLOG_S(mb->s->log, vivian_log_stream_ipc(&st, VIVIAN_DOM_PCIE, c),
               "ipc-ack", "d=4 c=%u spurious=1", c);
        vivian_ipc_ap_ack(mb->s->ipc, c, true);
    }
}

int vivian_mbox_post(VivianMbox *mb, unsigned chan, const VivianIpcMsg *m)
{
    VivianMboxBlock *b = &mb->blk[VIVIAN_DOM_PCIE];
    VivianMboxChan *ch;
    VivianIpcMsg copy;
    VivianStr st;
    unsigned i;

    if (chan >= VIVIAN_PCIE_CHANS || !m || m->n == 0 ||
        m->n > VIVIAN_IPC_WORDS) {
        VLOG_X(mb->s->log, VIVIAN_STREAM_MODEL, "ipc-post-bad", "c=%u n=%u",
               chan, m ? m->n : 0);
        return -EINVAL;
    }
    if (chan && VIVIAN_MSGID_RX_CHAN(m->w[0]) != chan) {
        VLOG_X(mb->s->log, vivian_log_stream_ipc(&st, VIVIAN_DOM_PCIE, chan),
               "ipc-msgid-chan", "c=%u id=0x%08x", chan, m->w[0]);
    }
    ch = &b->ch[chan];
    if (ch->count >= VIVIAN_MBOX_TXQ_DEPTH) {
        VLOG_X(mb->s->log, vivian_log_stream_ipc(&st, VIVIAN_DOM_PCIE, chan),
               "ipc-txq-overflow", "d=4 c=%u id=0x%08x", chan, m->w[0]);
        return -ENOSPC;
    }
    copy = *m;
    for (i = copy.n; i < VIVIAN_IPC_WORDS; i++) {
        copy.w[i] = 0;
    }
    ch->fifo[(ch->head + ch->count) % VIVIAN_MBOX_TXQ_DEPTH] = copy;
    ch->count++;
    mbox_tx_next(mb, chan);
    return 0;
}

unsigned vivian_mbox_pending(VivianMbox *mb, unsigned chan)
{
    VivianMboxChan *ch;

    if (chan >= VIVIAN_PCIE_CHANS) {
        return 0;
    }
    ch = &mb->blk[VIVIAN_DOM_PCIE].ch[chan];
    return ch->count + (ch->in_flight ? 1 : 0);
}

/* ------------------------------------------------- register access */

static uint64_t block_read(VivianMboxBlock *b, hwaddr off, unsigned size)
{
    uint64_t v = 0;
    unsigned i;

    if (off + size > MBOX_BLOCK_SIZE) {
        return 0;
    }
    for (i = 0; i < size; i++) {
        v |= (uint64_t)b->regs[off + i] << (8 * i);
    }
    log_access(b, false, off, size, v);
    return v;
}

static void block_write(VivianMboxBlock *b, hwaddr off, uint64_t val,
                        unsigned size)
{
    unsigned c = off / VIVIAN_MBOX_CHAN_STRIDE;
    unsigned roff = off % VIVIAN_MBOX_CHAN_STRIDE;
    unsigned i;

    if (off + size > MBOX_BLOCK_SIZE) {
        return;
    }
    log_access(b, true, off, size, val);
    for (i = 0; i < size; i++) {
        b->regs[off + i] = val >> (8 * i);
    }
    if (c >= b->nchan || roff + size > VIVIAN_MBOX_CHAN_STRIDE) {
        return;                         /* store only */
    }
    if (b->dom != VIVIAN_DOM_PCIE) {
        for (i = 0; i < VIVIAN_IPC_WORDS; i++) {
            unsigned dr = VIVIAN_MBOX_DR0 + 4 * i;
            if (roff < dr + 4 && dr < roff + size) {
                b->ch[c].dr_written |= 1u << i;
            }
        }
    }
    if (roff <= VIVIAN_MBOX_SEND && VIVIAN_MBOX_SEND < roff + size) {
        uint32_t v = send_reg(b, c);
        if (b->dom == VIVIAN_DOM_PCIE) {
            ap_ack_write(b, c, v);
        } else {
            ap_send_write(b, c, v);
        }
    }
}

uint64_t vivian_mbox_bar0_read(VivianMbox *mb, hwaddr off, unsigned size)
{
    return block_read(&mb->blk[VIVIAN_DOM_PCIE], off, size);
}

void vivian_mbox_bar0_write(VivianMbox *mb, hwaddr off, uint64_t val,
                            unsigned size)
{
    block_write(&mb->blk[VIVIAN_DOM_PCIE], off, val, size);
}

static uint64_t plc_read(void *opaque, hwaddr addr, unsigned size)
{
    return block_read(opaque, addr, size);
}

static void plc_write(void *opaque, hwaddr addr, uint64_t val, unsigned size)
{
    block_write(opaque, addr, val, size);
}

/* frame-unlock gate (vivian-par.h): reached through an iATU alias of a BAR */
static bool plc_accepts(void *opaque, hwaddr addr, unsigned size,
                        bool is_write, MemTxAttrs attrs)
{
    VivianMboxBlock *b = opaque;

    return vivian_ep_mmio_accepts(b->mb->s);
}

static const MemoryRegionOps plc_ops = {
    .read = plc_read,
    .write = plc_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8,
               .accepts = plc_accepts },
    .impl = { .min_access_size = 1, .max_access_size = 8 },
};

/* --------------------------------------------------------- link state */

static void mbox_link_event(Notifier *n, void *data)
{
    VivianMbox *mb = container_of(n, VivianMbox, link_notifier);
    const VivianLinkEvent *ev = data;
    unsigned d, c;

    if (ev->new_state == VIVIAN_LINK_UP) {
        for (c = 0; c < VIVIAN_PCIE_CHANS; c++) {
            mbox_tx_next(mb, c);        /* resume after D3hot */
        }
        return;
    }
    if (ev->new_state != VIVIAN_LINK_DOWN) {
        return;                         /* SUSPENDED: hold the FIFOs */
    }
    for (d = 1; d < VIVIAN_NUM_DOMS; d++) {
        VivianMboxBlock *b = &mb->blk[d];
        for (c = 0; c < b->nchan; c++) {
            VivianMboxChan *ch = &b->ch[c];
            ch->dr_written = 0;
            ch->send0_seen = false;
            ch->stall_pending = false;
            ch->count = 0;
            ch->head = 0;
            ch->in_flight = false;
            if (ch->stuck_timer) {
                timer_del(ch->stuck_timer);
            }
            if (d != VIVIAN_DOM_PCIE && send_reg(b, c) == 1) {
                set_send(b, c, 0);
            }
        }
    }
}

/* ---------------------------------------------------------------- hook */

static void hook_ipc_stall(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianMbox *mb = opaque;

    if (!strcmp(args, "on")) {
        vivian_mbox_set_stall(mb, true);
    } else if (!strcmp(args, "off")) {
        vivian_mbox_set_stall(mb, false);
    } else {
        vivian_hook_reply(ctx, "usage: ipc-stall on|off");
        return;
    }
    vivian_hook_reply(ctx, "ok");
}

void vivian_mbox_set_stall(VivianMbox *mb, bool on)
{
    VivianEPState *s = mb->s;
    bool was = mb->stalled;
    unsigned d, c;
    VivianStr st;

    mb->stalled = on;
    if (on || !was) {
        return;
    }
    /* P3: deliver the doorbells swallowed during the stall (SEND still 1) */
    for (d = 1; d < VIVIAN_NUM_DOMS; d++) {
        VivianMboxBlock *b = &mb->blk[d];
        if (d == VIVIAN_DOM_PCIE) {
            continue;
        }
        for (c = 0; c < b->nchan; c++) {
            VivianMboxChan *ch = &b->ch[c];
            if (!ch->stall_pending) {
                continue;
            }
            ch->stall_pending = false;
            if (send_reg(b, c) != 1 || vivian_link_state(s) != VIVIAN_LINK_UP) {
                continue;
            }
            VLOG_S(s->log, vivian_log_stream_ipc(&st, b->dom, c),
                   "ipc-stall-resume", "d=%d c=%u", b->dom, c);
            ap_doorbell_deliver(b, c, ch->stall_n, ch->stall_send0);
            if (mb->stalled) {
                return;                 /* a handler stalled again */
            }
        }
    }
}

bool vivian_mbox_stalled(VivianMbox *mb)
{
    return mb->stalled;
}

/* ------------------------------------------------------------ lifecycle */

VivianMbox *vivian_mbox_new(VivianEPState *s)
{
    VivianMbox *mb = g_new0(VivianMbox, 1);
    unsigned i;

    mb->s = s;
    for (i = 0; i < ARRAY_SIZE(vivian_mbox_doms); i++) {
        VivianMboxBlock *b = &mb->blk[vivian_mbox_doms[i].dom];
        b->mb = mb;
        b->dom = vivian_mbox_doms[i].dom;
        b->space = vivian_mbox_doms[i].space;
        b->va = vivian_mbox_doms[i].va;
        b->nchan = vivian_mbox_doms[i].nchan;
        b->txack_base = vivian_mbox_doms[i].txack_base;
    }
    for (i = 1; i < VIVIAN_NUM_DOMS; i++) {
        unsigned c;
        for (c = 0; c < VIVIAN_PCIE_CHANS; c++) {
            mb->blk[i].ch[c].blk = &mb->blk[i];
            mb->blk[i].ch[c].idx = c;
        }
    }
    return mb;
}

bool vivian_mbox_realize(VivianMbox *mb, Error **errp)
{
    VivianEPState *s = mb->s;
    VivianMboxBlock *b4 = &mb->blk[VIVIAN_DOM_PCIE];
    unsigned i, c;

    for (i = 0; i < ARRAY_SIZE(vivian_mbox_doms); i++) {
        VivianMboxBlock *b = &mb->blk[vivian_mbox_doms[i].dom];
        if (!vivian_mbox_doms[i].mr_name) {
            continue;
        }
        memory_region_init_io(&b->mr, OBJECT(s), &plc_ops, b,
                              vivian_mbox_doms[i].mr_name, MBOX_BLOCK_SIZE);
        vivian_vspace_add_io(s->vspace, b->va, &b->mr);
    }
    for (c = 0; c < VIVIAN_PCIE_CHANS; c++) {
        b4->ch[c].stuck_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, mbox_stuck,
                                             &b4->ch[c]);
    }
    mb->link_notifier.notify = mbox_link_event;
    vivian_link_notifier_add(s, &mb->link_notifier);
    vivian_hooks_register(s->hooks, "ipc-stall", hook_ipc_stall, mb,
                          "ipc-stall on|off: AP doorbells get no SEND=2 / "
                          "tx-ack / delivery");
    mb->realized = true;
    return true;
}

void vivian_mbox_reset(VivianMbox *mb)
{
    unsigned d, c;

    mb->stalled = false;
    for (d = 1; d < VIVIAN_NUM_DOMS; d++) {
        VivianMboxBlock *b = &mb->blk[d];
        memset(b->regs, 0, sizeof(b->regs));
        for (c = 0; c < VIVIAN_PCIE_CHANS; c++) {
            VivianMboxChan *ch = &b->ch[c];
            QEMUTimer *t = ch->stuck_timer;
            if (t) {
                timer_del(t);
            }
            memset(ch, 0, sizeof(*ch));
            ch->stuck_timer = t;
            ch->blk = b;
            ch->idx = c;
        }
    }
}

void vivian_mbox_free(VivianMbox *mb)
{
    unsigned c;

    if (!mb) {
        return;
    }
    for (c = 0; c < VIVIAN_PCIE_CHANS; c++) {
        if (mb->blk[VIVIAN_DOM_PCIE].ch[c].stuck_timer) {
            timer_free(mb->blk[VIVIAN_DOM_PCIE].ch[c].stuck_timer);
        }
    }
    g_free(mb);
}
