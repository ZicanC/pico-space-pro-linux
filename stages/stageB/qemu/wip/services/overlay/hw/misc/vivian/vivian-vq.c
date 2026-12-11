/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: split virtqueues, device side.
 * Specification: docs/device-spec.md section 9. Interface: vivian-vq.h.
 * Status: STUB (never running). To be implemented by VIRTIO.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-vq.h"

#define MOD "vivian-vq"

struct VivianVQ {
    VivianEPState *s;
};

VivianVQ *vivian_vq_new(VivianEPState *s)
{
    VivianVQ *vq = g_new0(VivianVQ, 1);

    vq->s = s;
    return vq;
}

bool vivian_vq_realize(VivianVQ *vq, Error **errp)
{
    return true;
}

void vivian_vq_reset(VivianVQ *vq)
{
}

void vivian_vq_free(VivianVQ *vq)
{
    g_free(vq);
}

void vivian_vq_start(VivianVQ *vq, const VivianVdevInfo *info)
{
    vivian_log_unimpl(vq->s->log, MOD, "start");
}

void vivian_vq_stop(VivianVQ *vq)
{
}

bool vivian_vq_running(VivianVQ *vq)
{
    return false;
}

void vivian_vq_kick(VivianVQ *vq, uint32_t word)
{
    vivian_log_unimpl(vq->s->log, MOD, "kick");
}

int vivian_vq_deliver(VivianVQ *vq, uint32_t src, uint32_t dst,
                      const void *payload, size_t len)
{
    vivian_log_unimpl(vq->s->log, MOD, "deliver");
    return -EAGAIN;
}
