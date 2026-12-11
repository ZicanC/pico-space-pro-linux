/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * PRIVATE TEST MOCK (VIRTIO layer, qemu/wip/virtio only; never merged):
 * BAR2/BAR4 accesses are translated with the FIXED reference windows of
 * spec 3.3 (the iATU registers are ignored) and forwarded to the mock
 * vspace; BAR0 is a plain store logged raw. Enough to reach the resource
 * table (BAR4+0x650_0000) and the A55 PL320 block (BAR2+0x1000).
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "../vivian-ep.h"
#include "../vivian-dw.h"
#include "../vivian-vspace.h"

#define MOD "vivian-dw-mock"

struct VivianDW {
    VivianEPState *s;
    NotifierList ready_notifiers;
    uint8_t bar0[0x10000];
};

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

VivianDW *vivian_dw_new(VivianEPState *s)
{
    VivianDW *dw = g_new0(VivianDW, 1);

    dw->s = s;
    notifier_list_init(&dw->ready_notifiers);
    return dw;
}

bool vivian_dw_realize(VivianDW *dw, Error **errp)
{
    VLOG_X(dw->s->log, VIVIAN_STREAM_MODEL, "mock", "mod=vivian-dw");
    return true;
}

void vivian_dw_reset(VivianDW *dw)
{
    memset(dw->bar0, 0, sizeof(dw->bar0));
}

void vivian_dw_free(VivianDW *dw)
{
    g_free(dw);
}

uint64_t vivian_dw_bar0_read(VivianDW *dw, hwaddr off, unsigned size)
{
    uint64_t v = off + size <= sizeof(dw->bar0) ? ldn_le_p(dw->bar0 + off, size)
                                                : 0;

    vivian_ep_log_raw(dw->s, 0, false, off, size, v);
    return v;
}

void vivian_dw_bar0_write(VivianDW *dw, hwaddr off, uint64_t val,
                          unsigned size)
{
    if (off + size <= sizeof(dw->bar0)) {
        stn_le_p(dw->bar0 + off, size, val);
    }
    vivian_ep_log_raw(dw->s, 0, true, off, size, val);
}

bool vivian_dw_translate(VivianDW *dw, int pci_bar, hwaddr off, uint64_t *va)
{
    unsigned i;

    for (i = 0; i < VIVIAN_IATU_REF_WINDOWS; i++) {
        const VivianIatuRef *r = &vivian_iatu_ref[i];

        if (r->pci_bar == pci_bar && off >= r->bar_off &&
            off - r->bar_off < r->size) {
            *va = r->target + (off - r->bar_off);
            return true;
        }
    }
    return false;
}

uint64_t vivian_dw_fallback_read(VivianDW *dw, int pci_bar, hwaddr off,
                                 unsigned size)
{
    uint8_t b[8] = { 0 };
    uint64_t va;

    if (!vivian_dw_translate(dw, pci_bar, off, &va)) {
        VLOG_X(dw->s->log, VIVIAN_STREAM_IATU, "iatu-miss",
               "bar=%d off=0x%" PRIx64, pci_bar, (uint64_t)off);
        return size >= 8 ? ~0ULL : (1ULL << (size * 8)) - 1;
    }
    vivian_vspace_read(dw->s->vspace, va, b, size);
    return ldn_le_p(b, size);
}

void vivian_dw_fallback_write(VivianDW *dw, int pci_bar, hwaddr off,
                              uint64_t val, unsigned size)
{
    uint8_t b[8];
    uint64_t va;

    if (!vivian_dw_translate(dw, pci_bar, off, &va)) {
        VLOG_X(dw->s->log, VIVIAN_STREAM_IATU, "iatu-miss",
               "bar=%d off=0x%" PRIx64, pci_bar, (uint64_t)off);
        return;
    }
    stn_le_p(b, size, val);
    vivian_vspace_write(dw->s->vspace, va, b, size);
}

bool vivian_dw_v_to_bar(VivianDW *dw, uint64_t va, int *pci_bar, hwaddr *off)
{
    unsigned i;

    for (i = 0; i < VIVIAN_IATU_REF_WINDOWS; i++) {
        const VivianIatuRef *r = &vivian_iatu_ref[i];

        if (va >= r->target && va - r->target < r->size) {
            *pci_bar = r->pci_bar;
            *off = r->bar_off + (va - r->target);
            return true;
        }
    }
    return false;
}

bool vivian_dw_iatu_ready(VivianDW *dw)
{
    return true;
}

void vivian_dw_ready_notifier_add(VivianDW *dw, Notifier *n)
{
    notifier_list_add(&dw->ready_notifiers, n);
}

void vivian_dw_set_aliases_enabled(VivianDW *dw, bool enabled)
{
}
