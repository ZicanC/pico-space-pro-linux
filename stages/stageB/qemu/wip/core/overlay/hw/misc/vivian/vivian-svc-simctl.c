/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: sim_ctl_svr (guest entry to the test hooks).
 * Specification: docs/device-spec.md section 16.
 * Interface: vivian-svc-simctl.h.
 * Status: STUB (server not registered; hook "state" implemented since it
 * is a constant reply). To be implemented by SERVICES.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-svc-simctl.h"

#define MOD "vivian-svc-simctl"

struct VivianSimctl {
    VivianEPState *s;
};

static void hook_state(void *opaque, VivianHookCtx *ctx, const char *args)
{
    vivian_hook_reply(ctx, "unsupported");
}

VivianSimctl *vivian_simctl_new(VivianEPState *s)
{
    VivianSimctl *sc = g_new0(VivianSimctl, 1);

    sc->s = s;
    return sc;
}

bool vivian_simctl_realize(VivianSimctl *sc, Error **errp)
{
    vivian_hooks_register(sc->s->hooks, "state", hook_state, sc,
                          "state ...: copro-sim only, replies unsupported");
    return true;
}

void vivian_simctl_reset(VivianSimctl *sc)
{
}

void vivian_simctl_free(VivianSimctl *sc)
{
    g_free(sc);
}
