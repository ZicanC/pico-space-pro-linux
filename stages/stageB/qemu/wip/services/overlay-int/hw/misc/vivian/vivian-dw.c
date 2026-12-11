/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: DesignWare BAR0 register file and inbound iATU.
 * Specification: docs/device-spec.md sections 2, 3. Interface: vivian-dw.h.
 * Status: STUB - BAR accesses are logged raw and read as 0 (the skeleton's
 * behaviour), no translation. To be implemented by CORE.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-dw.h"

#define MOD "vivian-dw"

struct VivianDW {
    VivianEPState *s;
    NotifierList ready_notifiers;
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

VivianDW *vivian_dw_new(VivianEPState *s)
{
    VivianDW *dw = g_new0(VivianDW, 1);

    dw->s = s;
    notifier_list_init(&dw->ready_notifiers);
    return dw;
}

bool vivian_dw_realize(VivianDW *dw, Error **errp)
{
    return true;
}

void vivian_dw_reset(VivianDW *dw)
{
}

void vivian_dw_free(VivianDW *dw)
{
    g_free(dw);
}

uint64_t vivian_dw_bar0_read(VivianDW *dw, hwaddr off, unsigned size)
{
    vivian_log_unimpl(dw->s->log, MOD, "bar0_read");
    vivian_ep_log_raw(dw->s, 0, false, off, size, 0);
    return 0;
}

void vivian_dw_bar0_write(VivianDW *dw, hwaddr off, uint64_t val,
                          unsigned size)
{
    vivian_log_unimpl(dw->s->log, MOD, "bar0_write");
    vivian_ep_log_raw(dw->s, 0, true, off, size, val);
}

uint64_t vivian_dw_fallback_read(VivianDW *dw, int pci_bar, hwaddr off,
                                 unsigned size)
{
    vivian_log_unimpl(dw->s->log, MOD, "fallback_read");
    vivian_ep_log_raw(dw->s, pci_bar, false, off, size, 0);
    return 0;
}

void vivian_dw_fallback_write(VivianDW *dw, int pci_bar, hwaddr off,
                              uint64_t val, unsigned size)
{
    vivian_log_unimpl(dw->s->log, MOD, "fallback_write");
    vivian_ep_log_raw(dw->s, pci_bar, true, off, size, val);
}

bool vivian_dw_translate(VivianDW *dw, int pci_bar, hwaddr off, uint64_t *va)
{
    vivian_log_unimpl(dw->s->log, MOD, "translate");
    return false;
}

bool vivian_dw_v_to_bar(VivianDW *dw, uint64_t va, int *pci_bar, hwaddr *off)
{
    vivian_log_unimpl(dw->s->log, MOD, "v_to_bar");
    return false;
}

bool vivian_dw_iatu_ready(VivianDW *dw)
{
    return false;
}

void vivian_dw_ready_notifier_add(VivianDW *dw, Notifier *n)
{
    notifier_list_add(&dw->ready_notifiers, n);
}

void vivian_dw_set_aliases_enabled(VivianDW *dw, bool enabled)
{
    vivian_log_unimpl(dw->s->log, MOD, "set_aliases_enabled");
}
