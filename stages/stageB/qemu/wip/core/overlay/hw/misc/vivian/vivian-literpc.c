/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: LiteRPC framing, V-side name service, reverse
 * calls. Specification: docs/device-spec.md section 11.
 * Interface: vivian-literpc.h.
 * Status: STUB (name table recorded, nothing served). To be implemented
 * by SERVICES.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-literpc.h"

#define MOD "vivian-literpc"

struct VivianLiteRPC {
    VivianEPState *s;
    GHashTable *names;          /* char* name -> vaddr */
};

VivianLiteRPC *vivian_literpc_new(VivianEPState *s)
{
    VivianLiteRPC *lr = g_new0(VivianLiteRPC, 1);

    lr->s = s;
    lr->names = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
    return lr;
}

bool vivian_literpc_realize(VivianLiteRPC *lr, Error **errp)
{
    vivian_hooks_register(lr->s->hooks, "call", vivian_hook_stub, (void *)MOD,
                          "call <svr> <payload>: reverse call of an AP service");
    vivian_hooks_register(lr->s->hooks, "ns-query-raw", vivian_hook_stub,
                          (void *)MOD, "ns-query-raw <hex>: raw AP name query");
    return true;
}

void vivian_literpc_reset(VivianLiteRPC *lr)
{
}

void vivian_literpc_free(VivianLiteRPC *lr)
{
    if (!lr) {
        return;
    }
    g_hash_table_destroy(lr->names);
    g_free(lr);
}

int vivian_literpc_server_add(VivianLiteRPC *lr, const char *name,
                              uint32_t vaddr, VivianLrpcServeFn fn,
                              void *opaque)
{
    vivian_log_unimpl(lr->s->log, MOD, "server_add");
    vivian_literpc_ns_add(lr, name, vaddr);
    return 0;
}

int vivian_literpc_reply(VivianLiteRPC *lr, const VivianLrpcToken *token,
                         const void *data, size_t len)
{
    vivian_log_unimpl(lr->s->log, MOD, "reply");
    return -ENOSYS;
}

void vivian_literpc_ns_add(VivianLiteRPC *lr, const char *name,
                           uint32_t vaddr)
{
    g_hash_table_insert(lr->names, g_strdup(name), GUINT_TO_POINTER(vaddr));
}

int vivian_literpc_ns_lookup(VivianLiteRPC *lr, const char *name,
                             uint32_t *vaddr)
{
    gpointer key, val;

    if (!g_hash_table_lookup_extended(lr->names, name, &key, &val)) {
        return -ENOENT;
    }
    *vaddr = GPOINTER_TO_UINT(val);
    return 0;
}

int vivian_literpc_call(VivianLiteRPC *lr, const char *svc,
                        const void *payload, size_t len,
                        VivianLrpcCallDone cb, void *opaque)
{
    vivian_log_unimpl(lr->s->log, MOD, "call");
    return -ENOSYS;
}

int vivian_literpc_ns_query_raw(VivianLiteRPC *lr, const uint8_t *name,
                                size_t len, VivianLrpcCallDone cb,
                                void *opaque)
{
    vivian_log_unimpl(lr->s->log, MOD, "ns_query_raw");
    return -ENOSYS;
}
