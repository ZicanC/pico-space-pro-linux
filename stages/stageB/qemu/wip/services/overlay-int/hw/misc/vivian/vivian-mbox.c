/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: PL320 channels, register mode, tx-ack, domain-4
 * send queues. Specification: docs/device-spec.md 5.1-5.5.
 * Interface: vivian-mbox.h.
 * Status: STUB - domain-4 accesses logged raw, read 0. To be implemented
 * by CORE.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-mbox.h"

#define MOD "vivian-mbox"

struct VivianMbox {
    VivianEPState *s;
    bool stalled;
};

VivianMbox *vivian_mbox_new(VivianEPState *s)
{
    VivianMbox *mb = g_new0(VivianMbox, 1);

    mb->s = s;
    return mb;
}

bool vivian_mbox_realize(VivianMbox *mb, Error **errp)
{
    vivian_hooks_register(mb->s->hooks, "ipc-stall", vivian_hook_stub,
                          (void *)MOD, "ipc-stall on|off: AP doorbells "
                          "get no SEND=2 / tx-ack");
    return true;
}

void vivian_mbox_reset(VivianMbox *mb)
{
}

void vivian_mbox_free(VivianMbox *mb)
{
    g_free(mb);
}

uint64_t vivian_mbox_bar0_read(VivianMbox *mb, hwaddr off, unsigned size)
{
    vivian_log_unimpl(mb->s->log, MOD, "bar0_read");
    vivian_ep_log_raw(mb->s, 0, false, VIVIAN_BAR0_MBOX + off, size, 0);
    return 0;
}

void vivian_mbox_bar0_write(VivianMbox *mb, hwaddr off, uint64_t val,
                            unsigned size)
{
    vivian_log_unimpl(mb->s->log, MOD, "bar0_write");
    vivian_ep_log_raw(mb->s, 0, true, VIVIAN_BAR0_MBOX + off, size, val);
}

int vivian_mbox_post(VivianMbox *mb, unsigned chan, const VivianIpcMsg *m)
{
    vivian_log_unimpl(mb->s->log, MOD, "post");
    return -ENOSYS;
}

unsigned vivian_mbox_pending(VivianMbox *mb, unsigned chan)
{
    return 0;
}

void vivian_mbox_set_stall(VivianMbox *mb, bool on)
{
    vivian_log_unimpl(mb->s->log, MOD, "set_stall");
    mb->stalled = on;
}

bool vivian_mbox_stalled(VivianMbox *mb)
{
    return mb->stalled;
}
