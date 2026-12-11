/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: CPUSS control page and suspend request
 * (docs/device-spec.md section 15).
 * Owner next phase: CORE. Status: STUB (no CPUSS region; "suspend" hook
 * replies "unimplemented").
 *
 * CPUSS page at V:0x4020_8000 (I/O region registered here): +0x238 AP
 * writes 1 -> after pm-ack-delay reads 3, AP writes 0xffffffff -> 0
 * ("S pm pm op=cpuss-238 ..."); +0x240 store ("op=cpuss-240"); rest store.
 * D3hot / D0 are observed by vivian-ep (it logs "S pm pm op=d3hot|d0" and
 * moves the link to SUSPENDED / UP); this module follows the link notifier.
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
