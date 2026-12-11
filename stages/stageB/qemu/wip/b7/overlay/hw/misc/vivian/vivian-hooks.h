/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: test hooks (docs/device-spec.md section 16).
 * Owner: CORE. Status: IMPLEMENTED (registry, dispatcher, QMP property
 * "hook", scenario file timer, built-ins "echo" and "help"; the CORE words
 * msi-test, link-down, link-up, ipc-stall, heartbeat, suspend and the x-ipc-*
 * test words are implemented by their modules).
 *
 * One command vocabulary, three entry points:
 *   sim_ctl_svr (guest, via LiteRPC)  -> vivian-svc-simctl calls vivian_hooks_exec()
 *   scenario file (property scenario=, "<virtual ms> <command>" per line)
 *   QMP: qom-set <dev-id> hook "<command>"   (reply only in the transcript)
 *
 * Parsing: the command word is the text up to the first space; args is the
 * text after that space, verbatim (may contain spaces, may be empty). An
 * unknown command word replies "unknown". Every execution logs
 *   S hook hook cmd=<word> src=simctl|scenario|qmp args=<escaped, <= 96 chars>
 * and every completion
 *   S hook hook-done cmd=<word> len=<reply bytes> reply=<escaped, <= 96 chars>
 * (escaping: bytes outside 0x21..0x7e and '%' become %XX).
 *
 * Ownership of the command words (each module registers its own in realize):
 *   vivian-hooks : echo, help
 *   vivian-ep    : msi-test, link-down, link-up
 *   vivian-mbox  : ipc-stall
 *   vivian-ipc   : heartbeat
 *   vivian-pm    : suspend
 *   vivian-rsc   : a55-gate
 *   vivian-lq    : produce, create-queue, ap-queue, pose, lq-reply-len
 *   vivian-literpc : call, ns-query-raw
 *   vivian-svc-simctl : state (replies "unsupported")
 * Test-only commands start with "x-" and belong to the module that
 * registers them (documented in docs/p1-interfaces.md and the module
 * header): vivian-ipc x-ipc-force-mem, x-ipc-a2v, x-ipc-v2a, x-ipc-notify,
 * x-ipc-state.
 * Scenario file: one "<virtual ms> <command>" per line ('#' comments, blank
 * lines ignored, space or tab after the time), stably sorted by time, run
 * at absolute QEMU_CLOCK_VIRTUAL time, not restarted by a system reset; a
 * malformed line makes realize fail.
 */

#ifndef HW_MISC_VIVIAN_HOOKS_H
#define HW_MISC_VIVIAN_HOOKS_H

#include "vivian-types.h"

typedef struct VivianHookCtx VivianHookCtx;

/*
 * Command handler. args is valid only during the call (copy it if the reply
 * is deferred). The handler must complete ctx exactly once, synchronously
 * or later from a timer/callback, with vivian_hook_reply*(); after that ctx
 * is freed and must not be used.
 */
typedef void (*VivianHookFn)(void *opaque, VivianHookCtx *ctx,
                             const char *args);

/*
 * Completion sink of vivian_hooks_exec(): reply bytes (not NUL-terminated,
 * len may be 0), valid only during the call.
 */
typedef void (*VivianHookDoneFn)(void *opaque, const char *reply, size_t len);

VivianHooks *vivian_hooks_new(VivianEPState *s);
bool vivian_hooks_realize(VivianHooks *h, Error **errp); /* loads the scenario */
void vivian_hooks_reset(VivianHooks *h);
/* unrealize: stop the scenario timer (safe on a never-realized module) */
void vivian_hooks_stop_timers(VivianHooks *h);
void vivian_hooks_free(VivianHooks *h);

/*
 * Registers a command word. Registering the same word twice is a
 * programming error (asserts). usage is a one-line help text.
 */
void vivian_hooks_register(VivianHooks *h, const char *cmd, VivianHookFn fn,
                           void *opaque, const char *usage);

/*
 * Runs one command line. done (may be NULL) is called exactly once with the
 * reply, possibly after this function returned (deferred commands such as
 * "call"). Commands from different sources may be pending concurrently.
 */
void vivian_hooks_exec(VivianHooks *h, VivianHookSrc src, const char *line,
                       VivianHookDoneFn done, void *opaque);

/* Completion (exactly one per ctx). */
void vivian_hook_reply(VivianHookCtx *ctx, const char *fmt, ...)
    G_GNUC_PRINTF(2, 3);
void vivian_hook_reply_data(VivianHookCtx *ctx, const void *data, size_t len);
/* Standard reply of a stub: "unimplemented" (and the X line, once). */
void vivian_hook_reply_unimpl(VivianHookCtx *ctx, const char *module);

VivianHookSrc vivian_hook_src(const VivianHookCtx *ctx);
const char *vivian_hook_cmd(const VivianHookCtx *ctx);

/* Generic stub handler: replies "unimplemented"; opaque = module name. */
void vivian_hook_stub(void *opaque, VivianHookCtx *ctx, const char *args);

#endif /* HW_MISC_VIVIAN_HOOKS_H */
