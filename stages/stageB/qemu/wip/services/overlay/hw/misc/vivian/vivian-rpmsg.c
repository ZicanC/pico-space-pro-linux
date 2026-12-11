/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: V-side rpmsg endpoint table, routing, pending
 * queue. Specification: docs/device-spec.md sections 9.6, 10.
 * Interface: vivian-rpmsg.h.
 * Status: STUB (endpoints recorded, nothing routed or sent). To be
 * implemented by VIRTIO. SERVICES tests can link mock/vivian-rpmsg-mock.c
 * instead (docs/p1-interfaces.md).
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-rpmsg.h"

#define MOD "vivian-rpmsg"

typedef struct VivianRpmsgEpt {
    char *name;
    VivianRpmsgRxFn fn;
    void *opaque;
} VivianRpmsgEpt;

struct VivianRpmsg {
    VivianEPState *s;
    GHashTable *epts;           /* vaddr -> VivianRpmsgEpt */
};

static void ept_free(gpointer p)
{
    VivianRpmsgEpt *e = p;

    g_free(e->name);
    g_free(e);
}

VivianRpmsg *vivian_rpmsg_new(VivianEPState *s)
{
    VivianRpmsg *rp = g_new0(VivianRpmsg, 1);

    rp->s = s;
    rp->epts = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL,
                                     ept_free);
    return rp;
}

bool vivian_rpmsg_realize(VivianRpmsg *rp, Error **errp)
{
    return true;
}

void vivian_rpmsg_reset(VivianRpmsg *rp)
{
}

void vivian_rpmsg_free(VivianRpmsg *rp)
{
    if (!rp) {
        return;
    }
    g_hash_table_destroy(rp->epts);
    g_free(rp);
}

int vivian_rpmsg_ept_add(VivianRpmsg *rp, uint32_t vaddr, const char *name,
                         VivianRpmsgRxFn fn, void *opaque)
{
    VivianRpmsgEpt *e;

    if (g_hash_table_contains(rp->epts, GUINT_TO_POINTER(vaddr))) {
        return -EEXIST;
    }
    e = g_new0(VivianRpmsgEpt, 1);
    e->name = g_strdup(name);
    e->fn = fn;
    e->opaque = opaque;
    g_hash_table_insert(rp->epts, GUINT_TO_POINTER(vaddr), e);
    return 0;
}

void vivian_rpmsg_ept_del(VivianRpmsg *rp, uint32_t vaddr)
{
    g_hash_table_remove(rp->epts, GUINT_TO_POINTER(vaddr));
}

int vivian_rpmsg_send(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                      const void *data, size_t len)
{
    vivian_log_unimpl(rp->s->log, MOD, "send");
    return -ENOSYS;
}

void vivian_rpmsg_rx(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                     const uint8_t *data, size_t len)
{
    vivian_log_unimpl(rp->s->log, MOD, "rx");
}

void vivian_rpmsg_tx_ready(VivianRpmsg *rp)
{
}
