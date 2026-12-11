/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: COPRO LiteQueue table and queues, AP instance,
 * produce, pose producer. Specification: docs/device-spec.md section 13.
 * Interface: vivian-lq.h.
 * Status: STUB. To be implemented by SERVICES.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-lq.h"

#define MOD "vivian-lq"

struct VivianLQ {
    VivianEPState *s;
};

VivianLQ *vivian_lq_new(VivianEPState *s)
{
    VivianLQ *lq = g_new0(VivianLQ, 1);

    lq->s = s;
    return lq;
}

bool vivian_lq_realize(VivianLQ *lq, Error **errp)
{
    VivianHooks *h = lq->s->hooks;

    vivian_hooks_register(h, "produce", vivian_hook_stub, (void *)MOD,
                          "produce <q> <n>: produce n elements");
    vivian_hooks_register(h, "create-queue", vivian_hook_stub, (void *)MOD,
                          "create-queue <name> <e_sz> <e_cnt>");
    vivian_hooks_register(h, "ap-queue", vivian_hook_stub, (void *)MOD,
                          "ap-queue <name> <e_sz> <e_cnt>: queue in the AP "
                          "instance");
    vivian_hooks_register(h, "pose", vivian_hook_stub, (void *)MOD,
                          "pose on|off: SlamDataQueue pose producer");
    vivian_hooks_register(h, "lq-reply-len", vivian_hook_stub, (void *)MOD,
                          "lq-reply-len <n>: length of the next 0x22231308 "
                          "reply");
    return true;
}

void vivian_lq_reset(VivianLQ *lq)
{
}

void vivian_lq_free(VivianLQ *lq)
{
    g_free(lq);
}

int vivian_lq_create(VivianLQ *lq, const char *name, uint32_t e_sz,
                     uint32_t e_cnt)
{
    vivian_log_unimpl(lq->s->log, MOD, "create");
    return -ENOSYS;
}

int vivian_lq_lookup(VivianLQ *lq, const char *name, VivianLqInfo *out)
{
    return -ENOENT;
}

int vivian_lq_produce(VivianLQ *lq, const char *name, unsigned n)
{
    vivian_log_unimpl(lq->s->log, MOD, "produce");
    return -ENOSYS;
}

void vivian_lq_set_tracking(VivianLQ *lq, bool started)
{
    vivian_log_unimpl(lq->s->log, MOD, "set_tracking");
}

void vivian_lq_set_pose(VivianLQ *lq, bool on)
{
    vivian_log_unimpl(lq->s->log, MOD, "set_pose");
}

int vivian_lq_ap_queue(VivianLQ *lq, const char *name, uint32_t e_sz,
                       uint32_t e_cnt)
{
    vivian_log_unimpl(lq->s->log, MOD, "ap_queue");
    return -ENOSYS;
}
