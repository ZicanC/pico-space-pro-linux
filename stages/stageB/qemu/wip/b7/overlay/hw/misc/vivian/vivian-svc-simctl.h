/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: sim_ctl_svr, the guest-side entry to the test
 * hooks (docs/device-spec.md section 16, copro-sim compatible text).
 * Owner: SERVICES. Status: IMPLEMENTED.
 *
 * LiteRPC server "sim_ctl_svr" at property svc-addr-simctl (0x410). Request
 * = frame data cut at the first NUL (C string, <= 1099 bytes); the command
 * runs through vivian_hooks_exec(VIVIAN_HOOK_SRC_SIMCTL, ...) and the reply
 * (no NUL) is sent with vivian_literpc_reply() when the hook completes
 * (serve callback returns VIVIAN_LRPC_DEFER). copro-sim parsing differences
 * (e.g. "echo" without a space -> "unknown") are handled here before
 * calling the hooks dispatcher (such lines run as "?<line>" -> "unknown").
 * Replies are truncated to 1000 bytes; an empty reply is a header-only
 * frame (copro-sim). Also registers hook "state" -> "unsupported".
 */

#ifndef HW_MISC_VIVIAN_SVC_SIMCTL_H
#define HW_MISC_VIVIAN_SVC_SIMCTL_H

#include "vivian-types.h"

#define VIVIAN_SIMCTL_MAX_CMD   1099

VivianSimctl *vivian_simctl_new(VivianEPState *s);
bool vivian_simctl_realize(VivianSimctl *sc, Error **errp);
void vivian_simctl_reset(VivianSimctl *sc);
void vivian_simctl_free(VivianSimctl *sc);

#endif /* HW_MISC_VIVIAN_SVC_SIMCTL_H */
