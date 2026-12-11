/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: resource table, status sequence, 0xa55 trigger.
 * Specification: docs/device-spec.md section 8. Interface: vivian-rsc.h.
 * Status: STUB. To be implemented by VIRTIO.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-rsc.h"

#define MOD "vivian-rsc"

struct VivianRsc {
    VivianEPState *s;
    bool gate_hs;
};

VivianRsc *vivian_rsc_new(VivianEPState *s)
{
    VivianRsc *rsc = g_new0(VivianRsc, 1);

    rsc->s = s;
    return rsc;
}

bool vivian_rsc_realize(VivianRsc *rsc, Error **errp)
{
    rsc->gate_hs = rsc->s->cfg.a55_gate_hs;
    vivian_hooks_register(rsc->s->hooks, "a55-gate", vivian_hook_stub,
                          (void *)MOD, "a55-gate vec11|hs: 0xa55 gate");
    return true;
}

void vivian_rsc_reset(VivianRsc *rsc)
{
}

void vivian_rsc_free(VivianRsc *rsc)
{
    g_free(rsc);
}

void vivian_rsc_publish(VivianRsc *rsc)
{
    vivian_log_unimpl(rsc->s->log, MOD, "publish");
}

uint8_t vivian_rsc_status(VivianRsc *rsc)
{
    return 0;
}

bool vivian_rsc_vdev_info(VivianRsc *rsc, VivianVdevInfo *out)
{
    return false;
}

unsigned vivian_rsc_peer_rx_chan(VivianRsc *rsc)
{
    return 0;   /* template value, spec 8.2 */
}

unsigned vivian_rsc_peer_tx_chan(VivianRsc *rsc)
{
    return 0;   /* template value, spec 8.2 */
}

const char *vivian_rsc_a55_path(VivianRsc *rsc)
{
    return NULL;
}

void vivian_rsc_set_a55_gate_hs(VivianRsc *rsc, bool hs)
{
    rsc->gate_hs = hs;
}
