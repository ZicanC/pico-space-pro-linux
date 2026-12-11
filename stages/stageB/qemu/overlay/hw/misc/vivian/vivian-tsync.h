/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: time-sync peer (docs/b8-timesync-spec.md sections
 * 2 and 5; model notes in docs/b8-model.md).
 * Owner: SERVICES. Status: IMPLEMENTED.
 *
 * One-way lite_ipc message {0x30530705, seq, vts lo, vts hi, mcu_off lo,
 * mcu_off hi} on (4,5) (register mode, MSI 16), sent tsync-ipc-delay after
 * every sync pulse. A pulse at virtual time T latches
 *   tick = cnt(T) = floor(T / P)            (the guest's CNTVCT_EL0 at T)
 *   Q    = floor(tick * 625 / 12)
 *   vts  = vclock(T) = V0 + Q + sign(ppm) * floor(Q * |ppm| / 10^6)
 * with P = property tsync-cnt-period (ns; 0 = floor(10^9 / cntfrq) of the
 * first CPU). Pulses come only from the hook "tsync" (arm / pulse): the
 * peer is off by default (property tsync=off) and then entirely passive.
 * The test program learns the AP-side pulse tick from the hook replies
 * ("tsync pulse", "tsync get", "tsync last").
 */

#ifndef HW_MISC_VIVIAN_TSYNC_H
#define HW_MISC_VIVIAN_TSYNC_H

#include "vivian-types.h"

#define VIVIAN_STREAM_TSYNC         "tsync"
#define VIVIAN_MSGID_TSYNC          0x30530705u /* V->AP on (4,5) */
#define VIVIAN_TSYNC_CHAN           5
#define VIVIAN_TSYNC_HISTORY        16

VivianTsync *vivian_tsync_new(VivianEPState *s);
bool vivian_tsync_realize(VivianTsync *ts, Error **errp);
void vivian_tsync_reset(VivianTsync *ts);
/* unrealize: stop the timers (safe on a never-realized module) */
void vivian_tsync_stop_timers(VivianTsync *ts);
void vivian_tsync_free(VivianTsync *ts);

/*
 * True and *vts = vclock(T) when the peer is on (the pose producer then
 * stamps with the same clock, spec 5.2); false when it is off.
 */
bool vivian_tsync_vclock(VivianTsync *ts, int64_t t_ns, uint64_t *vts);

#endif /* HW_MISC_VIVIAN_TSYNC_H */
