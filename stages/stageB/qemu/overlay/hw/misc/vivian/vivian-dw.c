/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: DesignWare BAR0 register file and inbound iATU.
 * Specification: docs/device-spec.md sections 2, 3 (3.1 dbi store, 3.2 HDMA
 * store, 3.3 iATU layout, activation, commit point, translation, aliases,
 * reference table), 14.1 (spaces dbi/hdma/iatu/bar2/bar4).
 * Interface and log formats: vivian-dw.h.
 *
 * Register layout follows the public DesignWare "unroll" iATU layout of
 * mainline drivers/pci/controller/dwc/pcie-designware.h (region n at
 * 0x200 * n, inbound block at +0x100, CTRL1/CTRL2/LOWER_BASE/UPPER_BASE/
 * LIMIT/LOWER_TARGET/UPPER_TARGET/UPPER_LIMIT at +0x00..+0x20).
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/pci/pci_device.h"
#include "vivian-ep.h"
#include "vivian-dw.h"
#include "vivian-hdma.h"
#include "vivian-vspace.h"

#define DW_HDMA_BASE        0x4000
#define DW_HDMA_END         0x5000
#define DW_IATU_END         (VIVIAN_IATU_BASE + 0x3000)

/* inbound/outbound block register offsets */
#define ATU_CTRL1           0x00
#define ATU_CTRL2           0x04
#define ATU_LOWER_BASE      0x08
#define ATU_UPPER_BASE      0x0c
#define ATU_LIMIT           0x10
#define ATU_LOWER_TARGET    0x14
#define ATU_UPPER_TARGET    0x18
#define ATU_UPPER_LIMIT     0x20

#define ATU_CTRL1_TYPE_MASK     0x1fu
#define ATU_CTRL1_INCREASE_SIZE (1u << 13)
#define ATU_CTRL2_EN            (1u << 31)
#define ATU_CTRL2_BAR_MATCH     (1u << 30)

typedef enum {
    WIN_OFF = 0,        /* REGION_EN clear */
    WIN_ACTIVE,
    WIN_BAD,            /* limit < base */
    WIN_BARMATCH,       /* BAR match mode (not modelled) */
    WIN_TYPE,           /* TYPE != MEM */
} VivianWinStatus;

typedef struct VivianIatuWin {
    VivianWinStatus st;
    uint64_t base;
    uint64_t limit;
    uint64_t target;
} VivianIatuWin;

struct VivianDW {
    VivianEPState *s;
    bool realized;
    uint8_t regs[VIVIAN_BAR0_SIZE];     /* the mailbox block is unused here */
    VivianIatuWin win[VIVIAN_IATU_REGIONS];
    MemoryRegion alias[VIVIAN_IATU_REGIONS];
    bool alias_live[VIVIAN_IATU_REGIONS];
    int alias_bar[VIVIAN_IATU_REGIONS];
    bool aliases_enabled;
    bool ready;
    unsigned gen;                       /* iATU configuration generation */
    NotifierList ready_notifiers;
    Notifier bar_notifier;
};

/* Reference windows (spec 3.3), shared constant data. */
static const VivianIatuRef vivian_iatu_ref[VIVIAN_IATU_REF_WINDOWS] = {
    { 2, 0x0000,   0x40000000ULL,  0x1000 },
    { 2, 0x1000,   0x40613000ULL,  0x1000 },
    { 2, 0x2000,   0x40800000ULL,  0x1000 },
    { 2, 0x3000,   0x40801000ULL,  0x1000 },
    { 4, 0x000000, 0x201c00000ULL, 0x200000 },
    { 4, 0x200000, 0x20400000ULL,  0x20000 },
    { 4, 0x220000, 0x27fc00000ULL, 0x200000 },
    { 4, 0x420000, 0x40208000ULL,  0x1000 },
    { 4, 0x421000, 0x20c421000ULL, 0x7bdf000 },
};

const VivianIatuRef *vivian_dw_ref_window(unsigned i)
{
    return i < VIVIAN_IATU_REF_WINDOWS ? &vivian_iatu_ref[i] : NULL;
}

/* ------------------------------------------------------------ helpers */

static uint64_t ld_le(const uint8_t *p, unsigned size)
{
    uint64_t v = 0;
    unsigned i;

    for (i = 0; i < size; i++) {
        v |= (uint64_t)p[i] << (8 * i);
    }
    return v;
}

static void st_le(uint8_t *p, unsigned size, uint64_t v)
{
    unsigned i;

    for (i = 0; i < size; i++) {
        p[i] = v >> (8 * i);
    }
}

static uint64_t ones(unsigned size)
{
    return size >= 8 ? ~0ULL : (1ULL << (size * 8)) - 1;
}

static uint32_t reg32(VivianDW *dw, hwaddr off)
{
    return ld_le(&dw->regs[off], 4);
}

static uint64_t bar_size(int pci_bar)
{
    switch (pci_bar) {
    case 0: return VIVIAN_BAR0_SIZE;
    case 2: return VIVIAN_BAR2_SIZE;
    case 4: return VIVIAN_BAR4_SIZE;
    default: return 0;
    }
}

static const char *atu_reg_name(unsigned roff)
{
    switch (roff) {
    case ATU_CTRL1: return "CTRL1";
    case ATU_CTRL2: return "CTRL2";
    case ATU_LOWER_BASE: return "LOWER_BASE";
    case ATU_UPPER_BASE: return "UPPER_BASE";
    case ATU_LIMIT: return "LIMIT";
    case ATU_LOWER_TARGET: return "LOWER_TARGET";
    case ATU_UPPER_TARGET: return "UPPER_TARGET";
    case ATU_UPPER_LIMIT: return "UPPER_LIMIT";
    default: return NULL;
    }
}

/* space (= stream), space-relative offset and symbol of a BAR0 offset */
static const char *bar0_space(hwaddr off, uint64_t *soff, VivianStr *sym)
{
    sym->s[0] = 0;
    if (off >= DW_HDMA_BASE && off < DW_HDMA_END) {
        *soff = off - DW_HDMA_BASE;
        return VIVIAN_STREAM_HDMA;
    }
    if (off >= VIVIAN_IATU_BASE && off < DW_IATU_END) {
        uint64_t o = off - VIVIAN_IATU_BASE;
        unsigned n = o / VIVIAN_IATU_STRIDE, r = o % VIVIAN_IATU_STRIDE;
        bool ib = r >= VIVIAN_IATU_IB;
        unsigned roff = ib ? r - VIVIAN_IATU_IB : r;
        const char *name = (roff & 3) ? NULL : atu_reg_name(roff);

        *soff = o;
        if (name) {
            g_snprintf(sym->s, sizeof(sym->s), "%s%u.%s", ib ? "ib" : "ob",
                       n, name);
        } else {
            g_snprintf(sym->s, sizeof(sym->s), "%s%u+0x%x", ib ? "ib" : "ob",
                       n, roff);
        }
        return VIVIAN_STREAM_IATU;
    }
    *soff = off;
    return VIVIAN_STREAM_DBI;
}

/* -------------------------------------------------- window evaluation */

static VivianIatuWin dw_eval(VivianDW *dw, unsigned n)
{
    hwaddr ib = VIVIAN_IATU_BASE + n * VIVIAN_IATU_STRIDE + VIVIAN_IATU_IB;
    uint32_t ctrl1 = reg32(dw, ib + ATU_CTRL1);
    uint32_t ctrl2 = reg32(dw, ib + ATU_CTRL2);
    uint32_t up_lim = (ctrl1 & ATU_CTRL1_INCREASE_SIZE)
                      ? reg32(dw, ib + ATU_UPPER_LIMIT)
                      : reg32(dw, ib + ATU_UPPER_BASE);
    VivianIatuWin w = {
        .base = ((uint64_t)reg32(dw, ib + ATU_UPPER_BASE) << 32) |
                reg32(dw, ib + ATU_LOWER_BASE),
        .limit = ((uint64_t)up_lim << 32) | reg32(dw, ib + ATU_LIMIT),
        .target = ((uint64_t)reg32(dw, ib + ATU_UPPER_TARGET) << 32) |
                  reg32(dw, ib + ATU_LOWER_TARGET),
    };

    if (!(ctrl2 & ATU_CTRL2_EN)) {
        w.st = WIN_OFF;
    } else if (ctrl2 & ATU_CTRL2_BAR_MATCH) {
        w.st = WIN_BARMATCH;
    } else if (ctrl1 & ATU_CTRL1_TYPE_MASK) {
        w.st = WIN_TYPE;
    } else if (w.limit < w.base) {
        w.st = WIN_BAD;
    } else {
        w.st = WIN_ACTIVE;
    }
    return w;
}

/* reference comparison of region n: "ok", "mismatch", "extra" */
static const char *dw_ref(VivianDW *dw, unsigned n)
{
    const VivianIatuWin *w = &dw->win[n];
    const VivianIatuRef *r = vivian_dw_ref_window(n);
    uint64_t ba;

    if (!r) {
        return "extra";
    }
    ba = vivian_bar_addr(dw->s, r->pci_bar);
    if (w->st == WIN_ACTIVE && ba != PCI_BAR_UNMAPPED &&
        w->base == ba + r->bar_off && w->target == r->target &&
        w->limit - w->base + 1 == r->size) {
        return "ok";
    }
    return "mismatch";
}

/* BAR (2 or 4) wholly containing [base, limit], else -1 */
static int dw_win_bar(VivianDW *dw, const VivianIatuWin *w, hwaddr *off)
{
    static const int bars[] = { 2, 4 };
    unsigned i;

    for (i = 0; i < ARRAY_SIZE(bars); i++) {
        uint64_t ba = vivian_bar_addr(dw->s, bars[i]);
        if (ba == PCI_BAR_UNMAPPED) {
            continue;
        }
        if (w->base >= ba && w->limit <= ba + bar_size(bars[i]) - 1) {
            *off = w->base - ba;
            return bars[i];
        }
    }
    return -1;
}

static bool dw_aliasable(VivianDW *dw, unsigned n, int *bar, hwaddr *off)
{
    const VivianIatuWin *w = &dw->win[n];
    uint64_t size = w->limit - w->base + 1;

    if (w->st != WIN_ACTIVE || size == 0) {
        return false;
    }
    *bar = dw_win_bar(dw, w, off);
    return *bar >= 0 && !(w->base & 0xfff) && !(w->target & 0xfff) &&
           !(size & 0xfff);
}

static void dw_rebuild_aliases(VivianDW *dw)
{
    MemoryRegion *root = vivian_vspace_root(dw->s->vspace);
    bool aliased[VIVIAN_IATU_REGIONS] = { false };
    unsigned n, m;

    if (!dw->realized) {
        return;
    }
    memory_region_transaction_begin();
    for (n = 0; n < VIVIAN_IATU_REGIONS; n++) {
        if (dw->alias_live[n]) {
            memory_region_del_subregion(
                vivian_bar_container(dw->s, dw->alias_bar[n]),
                &dw->alias[n]);
            object_unparent(OBJECT(&dw->alias[n]));
            dw->alias_live[n] = false;
        }
    }
    for (n = 0; root && n < VIVIAN_IATU_REGIONS; n++) {
        const VivianIatuWin *w = &dw->win[n];
        g_autofree char *name = NULL;
        bool shadowed = false;
        hwaddr off;
        int bar;

        if (!dw_aliasable(dw, n, &bar, &off)) {
            continue;
        }
        /*
         * A lower-numbered active window that goes through the fallback and
         * overlaps this one must win: leave this one to the fallback too.
         */
        for (m = 0; m < n; m++) {
            const VivianIatuWin *o = &dw->win[m];
            if (o->st == WIN_ACTIVE && !aliased[m] &&
                o->base <= w->limit && w->base <= o->limit) {
                shadowed = true;
                break;
            }
        }
        if (shadowed) {
            continue;
        }
        name = g_strdup_printf("vivian-iatu-ib%u", n);
        memory_region_init_alias(&dw->alias[n], OBJECT(dw->s), name, root,
                                 w->target, w->limit - w->base + 1);
        memory_region_set_enabled(&dw->alias[n], dw->aliases_enabled);
        memory_region_add_subregion_overlap(vivian_bar_container(dw->s, bar),
                                            off, &dw->alias[n],
                                            1 + VIVIAN_IATU_REGIONS - n);
        dw->alias_live[n] = true;
        dw->alias_bar[n] = bar;
        aliased[n] = true;
    }
    memory_region_transaction_commit();
}

static void dw_update_ready(VivianDW *dw)
{
    unsigned n, active = 0;
    bool ready = true;

    for (n = 0; n < VIVIAN_IATU_REGIONS; n++) {
        if (dw->win[n].st == WIN_ACTIVE) {
            active++;
        }
    }
    for (n = 0; n < VIVIAN_IATU_REF_WINDOWS; n++) {
        if (strcmp(dw_ref(dw, n), "ok")) {
            ready = false;
            break;
        }
    }
    if (ready && !dw->ready) {
        dw->ready = true;
        VLOG_S(dw->s->log, VIVIAN_STREAM_IATU, "iatu-ready", "n=%u", active);
        notifier_list_notify(&dw->ready_notifiers, NULL);
    } else if (!ready) {
        dw->ready = false;
    }
}

/* commit point of region n (spec 3.3) */
static void dw_commit(VivianDW *dw, unsigned n)
{
    VivianIatuWin nw = dw_eval(dw, n), *ow = &dw->win[n];
    VivianLog *log = dw->s->log;
    bool effective;

    if (nw.st == ow->st && (nw.st != WIN_ACTIVE ||
        (nw.base == ow->base && nw.limit == ow->limit &&
         nw.target == ow->target))) {
        /* parameters of an inactive window are not "effective" */
        *ow = nw;
        return;
    }
    effective = nw.st == WIN_ACTIVE || ow->st == WIN_ACTIVE;
    *ow = nw;
    switch (nw.st) {
    case WIN_BAD:
        VLOG_X(log, VIVIAN_STREAM_IATU, "iatu-bad",
               "r=%u base=0x%" PRIx64 " limit=0x%" PRIx64, n, nw.base,
               nw.limit);
        break;
    case WIN_BARMATCH:
        VLOG_X(log, VIVIAN_STREAM_IATU, "iatu-barmatch", "r=%u", n);
        break;
    case WIN_TYPE: {
        hwaddr ib = VIVIAN_IATU_BASE + n * VIVIAN_IATU_STRIDE +
                    VIVIAN_IATU_IB;
        VLOG_X(log, VIVIAN_STREAM_IATU, "iatu-type", "r=%u type=0x%x", n,
               reg32(dw, ib + ATU_CTRL1) & ATU_CTRL1_TYPE_MASK);
        break;
    }
    default:
        break;
    }
    if (!effective) {
        return;
    }
    dw->gen++;
    if (nw.st == WIN_ACTIVE) {
        VivianStr b1, b2;
        VLOG_S(log, VIVIAN_STREAM_IATU, "iatu-commit",
               "r=%u en=1 base=%s limit=%s target=V:0x%" PRIx64
               " size=0x%" PRIx64 " ref=%s", n,
               vivian_log_bus_addr(log, nw.base, &b1),
               vivian_log_bus_addr(log, nw.limit, &b2), nw.target,
               nw.limit - nw.base + 1, dw_ref(dw, n));
    } else {
        VLOG_S(log, VIVIAN_STREAM_IATU, "iatu-commit", "r=%u en=0 ref=off",
               n);
    }
    dw_rebuild_aliases(dw);
    dw_update_ready(dw);
}

/* BAR addresses changed: windows keep their bus addresses (spec 3.3) */
static void dw_bar_changed(Notifier *n, void *data)
{
    VivianDW *dw = container_of(n, VivianDW, bar_notifier);
    const VivianBarEvent *ev = data;

    if (ev->pci_bar == 0) {
        return;
    }
    dw->gen++;
    dw_rebuild_aliases(dw);
    dw_update_ready(dw);
}

/* ------------------------------------------------------------ lifecycle */

VivianDW *vivian_dw_new(VivianEPState *s)
{
    VivianDW *dw = g_new0(VivianDW, 1);

    dw->s = s;
    dw->aliases_enabled = true;
    notifier_list_init(&dw->ready_notifiers);
    return dw;
}

bool vivian_dw_realize(VivianDW *dw, Error **errp)
{
    dw->realized = true;
    dw->bar_notifier.notify = dw_bar_changed;
    vivian_bar_notifier_add(dw->s, &dw->bar_notifier);
    return true;
}

void vivian_dw_reset(VivianDW *dw)
{
    memset(dw->regs, 0, sizeof(dw->regs));
    memset(dw->win, 0, sizeof(dw->win));
    dw->ready = false;
    dw->gen++;
    dw_rebuild_aliases(dw);
}

void vivian_dw_free(VivianDW *dw)
{
    /* the alias MemoryRegions are QOM children of the device: finalized */
    g_free(dw);
}

/* -------------------------------------------------------------- BAR0 */

uint64_t vivian_dw_bar0_read(VivianDW *dw, hwaddr off, unsigned size)
{
    uint64_t soff, val;
    VivianStr sym;
    const char *space;

    if (off + size > VIVIAN_BAR0_SIZE) {
        return ones(size);
    }
    if (off >= DW_HDMA_BASE && off + size <= DW_HDMA_END) {
        return vivian_hdma_read(dw->s->hdma, off - DW_HDMA_BASE, size);
    }
    val = ld_le(&dw->regs[off], size);
    space = bar0_space(off, &soff, &sym);
    vivian_log_access(dw->s->log, space, false, space, soff, size, val,
                      sym.s, NULL);
    return val;
}

void vivian_dw_bar0_write(VivianDW *dw, hwaddr off, uint64_t val,
                          unsigned size)
{
    uint64_t soff;
    VivianStr sym;
    const char *space;

    if (off + size > VIVIAN_BAR0_SIZE) {
        return;
    }
    if (off >= DW_HDMA_BASE && off + size <= DW_HDMA_END) {
        vivian_hdma_write(dw->s->hdma, off - DW_HDMA_BASE, val, size);
        return;
    }
    space = bar0_space(off, &soff, &sym);
    vivian_log_access(dw->s->log, space, true, space, soff, size, val,
                      sym.s, NULL);
    st_le(&dw->regs[off], size, val);
    if (off >= VIVIAN_IATU_BASE && off < DW_IATU_END &&
        (off - VIVIAN_IATU_BASE) % VIVIAN_IATU_STRIDE >= VIVIAN_IATU_IB) {
        dw_commit(dw, (off - VIVIAN_IATU_BASE) / VIVIAN_IATU_STRIDE);
    }
}

/* ------------------------------------------------------ translation */

static int dw_lookup(VivianDW *dw, uint64_t a)
{
    unsigned n;

    for (n = 0; n < VIVIAN_IATU_REGIONS; n++) {
        const VivianIatuWin *w = &dw->win[n];
        if (w->st == WIN_ACTIVE && a >= w->base && a <= w->limit) {
            return n;
        }
    }
    return -1;
}

bool vivian_dw_translate(VivianDW *dw, int pci_bar, hwaddr off, uint64_t *va)
{
    uint64_t ba = vivian_bar_addr(dw->s, pci_bar);
    int n;

    if ((pci_bar != 2 && pci_bar != 4) || ba == PCI_BAR_UNMAPPED ||
        off >= bar_size(pci_bar)) {
        return false;
    }
    n = dw_lookup(dw, ba + off);
    if (n < 0) {
        return false;
    }
    *va = dw->win[n].target + (ba + off - dw->win[n].base);
    return true;
}

bool vivian_dw_v_to_bar(VivianDW *dw, uint64_t va, int *pci_bar, hwaddr *off)
{
    unsigned n;

    for (n = 0; n < VIVIAN_IATU_REGIONS; n++) {
        const VivianIatuWin *w = &dw->win[n];
        uint64_t size = w->limit - w->base + 1, a;
        hwaddr boff;
        int bar;

        if (w->st != WIN_ACTIVE || va < w->target ||
            va - w->target >= size) {
            continue;
        }
        a = w->base + (va - w->target);
        bar = dw_win_bar(dw, w, &boff);
        /* the inverse must also be the forward translation of a */
        if (bar < 0 || dw_lookup(dw, a) != (int)n) {
            continue;
        }
        *pci_bar = bar;
        *off = a - vivian_bar_addr(dw->s, bar);
        return true;
    }
    return false;
}

static void dw_miss(VivianDW *dw, int pci_bar, hwaddr off, unsigned size,
                    bool is_write, uint64_t val)
{
    g_autofree char *key = g_strdup_printf("iatu-miss:%u:%d:%" PRIx64,
                                           dw->gen, pci_bar,
                                           (uint64_t)off >> 12);

    vivian_log_access(dw->s->log, VIVIAN_STREAM_IATU, is_write,
                      pci_bar == 2 ? "bar2" : "bar4", off, size, val, NULL,
                      NULL);
    if (vivian_log_once(dw->s->log, key)) {
        VLOG_X(dw->s->log, VIVIAN_STREAM_IATU, "iatu-miss",
               "bar=%d off=0x%" PRIx64 " dir=%c", pci_bar, (uint64_t)off,
               is_write ? 'W' : 'R');
    }
}

uint64_t vivian_dw_fallback_read(VivianDW *dw, int pci_bar, hwaddr off,
                                 unsigned size)
{
    uint8_t buf[8] = { 0 };
    uint64_t va;

    if (vivian_dw_translate(dw, pci_bar, off, &va)) {
        if (vivian_vspace_read(dw->s->vspace, va, buf, size) != MEMTX_OK) {
            VLOG_X(dw->s->log, VIVIAN_STREAM_IATU, "vspace-fail",
                   "va=0x%" PRIx64 " size=%u dir=R", va, size);
            return ones(size);
        }
        return ld_le(buf, size);
    }
    dw_miss(dw, pci_bar, off, size, false, ones(size));
    return ones(size);
}

void vivian_dw_fallback_write(VivianDW *dw, int pci_bar, hwaddr off,
                              uint64_t val, unsigned size)
{
    uint8_t buf[8];
    uint64_t va;

    if (vivian_dw_translate(dw, pci_bar, off, &va)) {
        st_le(buf, size, val);
        if (vivian_vspace_write(dw->s->vspace, va, buf, size) != MEMTX_OK) {
            VLOG_X(dw->s->log, VIVIAN_STREAM_IATU, "vspace-fail",
                   "va=0x%" PRIx64 " size=%u dir=W", va, size);
        }
        return;
    }
    dw_miss(dw, pci_bar, off, size, true, val);
}

/* ------------------------------------------------------------ status */

bool vivian_dw_iatu_ready(VivianDW *dw)
{
    return dw->ready;
}

void vivian_dw_ready_notifier_add(VivianDW *dw, Notifier *n)
{
    notifier_list_add(&dw->ready_notifiers, n);
}

void vivian_dw_set_aliases_enabled(VivianDW *dw, bool enabled)
{
    unsigned n;

    dw->aliases_enabled = enabled;
    memory_region_transaction_begin();
    for (n = 0; n < VIVIAN_IATU_REGIONS; n++) {
        if (dw->alias_live[n]) {
            memory_region_set_enabled(&dw->alias[n], enabled);
        }
    }
    memory_region_transaction_commit();
}
