/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: CPUSS control page and suspend request.
 * Specification: docs/device-spec.md section 15. Interface: vivian-pm.h.
 * Status: STUB. To be implemented by CORE.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-pm.h"

#define MOD "vivian-pm"

struct VivianPM {
    VivianEPState *s;
};

VivianPM *vivian_pm_new(VivianEPState *s)
{
    VivianPM *pm = g_new0(VivianPM, 1);

    pm->s = s;
    return pm;
}

bool vivian_pm_realize(VivianPM *pm, Error **errp)
{
    vivian_hooks_register(pm->s->hooks, "suspend", vivian_hook_stub,
                          (void *)MOD, "suspend: send 0x22131309 on (4,1)");
    return true;
}

void vivian_pm_reset(VivianPM *pm)
{
}

void vivian_pm_free(VivianPM *pm)
{
    g_free(pm);
}

int vivian_pm_suspend_request(VivianPM *pm)
{
    vivian_log_unimpl(pm->s->log, MOD, "suspend_request");
    return -ENOSYS;
}

bool vivian_pm_is_suspended(VivianPM *pm)
{
    return vivian_link_state(pm->s) == VIVIAN_LINK_SUSPENDED;
}
