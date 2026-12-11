/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: brpc_tracking_svr.
 * Specification: docs/device-spec.md section 12.
 * Interface: vivian-svc-tracking.h.
 * Status: STUB (server not registered). To be implemented by SERVICES.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-svc-tracking.h"

#define MOD "vivian-svc-tracking"

struct VivianTracking {
    VivianEPState *s;
};

VivianTracking *vivian_trk_new(VivianEPState *s)
{
    VivianTracking *t = g_new0(VivianTracking, 1);

    t->s = s;
    return t;
}

bool vivian_trk_realize(VivianTracking *t, Error **errp)
{
    return true;
}

void vivian_trk_reset(VivianTracking *t)
{
}

void vivian_trk_free(VivianTracking *t)
{
    g_free(t);
}

bool vivian_trk_started(VivianTracking *t)
{
    return false;
}

const char *vivian_trk_property(VivianTracking *t, const char *key)
{
    return NULL;
}
