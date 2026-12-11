/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: sim_ctl_svr (guest entry to the test hooks).
 * Specification: docs/device-spec.md section 16 ("sim_ctl 文本语义", copro-sim
 * difftest/sim.c behaviour) and 13.4 (state -> unsupported).
 * Interface: vivian-svc-simctl.h.
 *
 * Request: LiteRPC data cut at the first NUL (C string, <= 1099 bytes).
 * The command runs through vivian_hooks_exec(VIVIAN_HOOK_SRC_SIMCTL) - the
 * dispatcher logs "S hook hook ..." / "S hook hook-done ..." - and its
 * reply bytes go back WITHOUT a NUL as the LiteRPC reply data (truncated to
 * 1000 bytes, the LiteRPC maximum). An empty result is sent as a
 * header-only frame, as copro-sim does.
 *
 * copro-sim parse differences handled here: copro-sim only matches
 * "produce %63s %u", "call %63s %999[^\n]", "state %63s %u" and the prefix
 * "echo "; so a bare "echo" and a command with leading white space reply
 * "unknown" although the dispatcher would accept them. Such lines are passed
 * to the dispatcher with a '?' prefix: the transcript keeps the original
 * text ("cmd=?echo") and the reply is "unknown".
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-literpc.h"
#include "vivian-svc-simctl.h"

#define MOD "vivian-svc-simctl"

struct VivianSimctl {
    VivianEPState *s;
    unsigned pending;           /* commands whose reply is still deferred */
};

typedef struct SimctlPending {
    VivianSimctl *sc;
    VivianLrpcToken tok;
} SimctlPending;

static void hook_state(void *opaque, VivianHookCtx *ctx, const char *args)
{
    vivian_hook_reply(ctx, "unsupported");
}

static void simctl_done(void *opaque, const char *reply, size_t len)
{
    SimctlPending *p = opaque;

    vivian_literpc_reply(p->sc->s->lrpc, &p->tok, reply,
                         MIN(len, (size_t)VIVIAN_LRPC_MAX_DATA));
    p->sc->pending--;
    g_free(p);
}

static int simctl_serve(void *opaque, const VivianLrpcReq *req,
                        uint8_t *reply, size_t cap,
                        const VivianLrpcToken *token)
{
    VivianSimctl *sc = opaque;
    size_t n = strnlen((const char *)req->data,
                       MIN(req->len, (size_t)VIVIAN_SIMCTL_MAX_CMD));
    g_autofree char *cmd = g_strndup((const char *)req->data, n);
    g_autofree char *alt = NULL;
    SimctlPending *p = g_new0(SimctlPending, 1);

    p->sc = sc;
    p->tok = *token;
    sc->pending++;
    if (!strcmp(cmd, "echo") || g_ascii_isspace(cmd[0])) {
        alt = g_strconcat("?", cmd, NULL);
    }
    /* the completion may run before vivian_hooks_exec returns */
    vivian_hooks_exec(sc->s->hooks, VIVIAN_HOOK_SRC_SIMCTL, alt ? alt : cmd,
                      simctl_done, p);
    return VIVIAN_LRPC_DEFER;
}

VivianSimctl *vivian_simctl_new(VivianEPState *s)
{
    VivianSimctl *sc = g_new0(VivianSimctl, 1);

    sc->s = s;
    return sc;
}

bool vivian_simctl_realize(VivianSimctl *sc, Error **errp)
{
    int r;

    vivian_hooks_register(sc->s->hooks, "state", hook_state, sc,
                          "state ...: copro-sim only, replies unsupported");
    r = vivian_literpc_server_add(sc->s->lrpc, "sim_ctl_svr",
                                  sc->s->cfg.svc_addr_simctl, simctl_serve,
                                  sc);
    if (r < 0) {
        error_setg(errp, "vivian-ep: sim_ctl_svr at 0x%x: %s",
                   sc->s->cfg.svc_addr_simctl, strerror(-r));
        return false;
    }
    return true;
}

void vivian_simctl_reset(VivianSimctl *sc)
{
    /* deferred replies complete through vivian-literpc (reset cancels calls) */
}

void vivian_simctl_free(VivianSimctl *sc)
{
    g_free(sc);
}
