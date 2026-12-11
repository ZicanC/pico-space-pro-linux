/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: CPUSS control page and suspend request
 * (docs/device-spec.md section 15).
 * Owner: CORE. Status: IMPLEMENTED (minimal: PM is out of P3 scope, but
 * the stock driver maps the CPUSS page at probe and uses it on suspend).
 *
 * CPUSS page at V:0x4020_8000 (I/O region registered here, space "cpuss",
 * stream "pm", every AP access logged "A pm R|W cpuss+0x.. sym=SUSPEND|
 * RESUME"): all offsets 32-bit store, reset 0, except
 *   +0x238 AP writes 1 -> "S pm pm op=cpuss-238 val=0x1"; after pm-ack-delay
 *          the register reads 3 ("S pm pm op=cpuss-238 ack=0x3");
 *          AP writes 0xffffffff -> register 0, "S pm pm op=suspend-ack-done";
 *          other values: stored, "S pm pm op=cpuss-238 val=.."
 *   +0x240 store, "S pm pm op=cpuss-240 val=0x.." (AP writes 0xaabb, reads it)
 * The page is Vivian state: kept across link cycles, cleared on reset.
 * D3hot / D0 are observed by vivian-ep (it logs "S pm pm op=d3hot|d0" and
 * moves the link to SUSPENDED / UP).
 * Hook "suspend" -> vivian_pm_suspend_request(): "S pm pm op=suspend-req",
 * reply "ok" (or "err <errno>").
 */

#ifndef HW_MISC_VIVIAN_PM_H
#define HW_MISC_VIVIAN_PM_H

#include "vivian-types.h"

#define VIVIAN_CPUSS_SUSPEND    0x238
#define VIVIAN_CPUSS_RESUME     0x240

VivianPM *vivian_pm_new(VivianEPState *s);
bool vivian_pm_realize(VivianPM *pm, Error **errp);
void vivian_pm_reset(VivianPM *pm);
void vivian_pm_free(VivianPM *pm);

/*
 * Hook "suspend": sends {0x22131309, 0...} on (4,1) via vivian_ipc_send().
 * The model never sends it on its own. Returns the vivian_ipc_send() result.
 */
int vivian_pm_suspend_request(VivianPM *pm);
/* Link is SUSPENDED (D3hot): producers pause, V->AP traffic is deferred. */
bool vivian_pm_is_suspended(VivianPM *pm);

#endif /* HW_MISC_VIVIAN_PM_H */
