/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: brpc_tracking_svr (docs/device-spec.md section 12).
 * Owner: SERVICES. Status: IMPLEMENTED.
 *
 * LiteRPC server "brpc_tracking_svr" at property svc-addr-tracking (0x406).
 * Header {u32 magic 0x1234abcd, total_len, algo_id, cmd}; reply 24 bytes
 * {magic, 0x18, algo_id echo, cmd, u32 return 0, s32 opRes}. Commands
 * 0x23 createDataChannel -> vivian_lq_create(name, 0x190 for SlamDataQueue
 * else 0x100, 16); 0x0a START / 0x0b STOP / 0x0e DEINIT ->
 * vivian_lq_set_tracking(); 0x25 setPropertyData; 0x20
 * setAlgorithmParameters (both decodings dec=a / dec=b logged).
 * Logs "S rpmsg.v0x406 trk cmd=0x.. algo=0x.. ..." (stream = server stream).
 * Unknown commands (e.g. 0x15 getLogLevel) are answered with opRes = -22
 * (spec 12; copro-sim answers 0); bad magic / < 16 bytes: no reply.
 * createDataChannel reuses an existing queue (copro-sim); START/STOP only
 * set the tracking flag for the pose producer (spec 13.5).
 */

#ifndef HW_MISC_VIVIAN_SVC_TRACKING_H
#define HW_MISC_VIVIAN_SVC_TRACKING_H

#include "vivian-types.h"

#define VIVIAN_TRK_MAGIC            0x1234abcdu
#define VIVIAN_TRK_ALGO_HEAD        0x00200002u
#define VIVIAN_TRK_ALGO_CTRL        0x00200003u
#define VIVIAN_TRK_ALGO_HAND        0x00200004u
#define VIVIAN_TRK_ALGO_EYE         0x00200007u
#define VIVIAN_TRK_HAND_DOFAE_ON    0x9002
#define VIVIAN_TRK_HAND_DOFAE_OFF   0x9003
#define VIVIAN_TRK_CREATE_CHANNEL   0x23
#define VIVIAN_TRK_START            0x0a
#define VIVIAN_TRK_STOP             0x0b
#define VIVIAN_TRK_DEINIT           0x0e
#define VIVIAN_TRK_SET_PROPERTY     0x25
#define VIVIAN_TRK_SET_ALGO_PARAM   0x20

VivianTracking *vivian_trk_new(VivianEPState *s);
bool vivian_trk_realize(VivianTracking *t, Error **errp);
void vivian_trk_reset(VivianTracking *t);
void vivian_trk_free(VivianTracking *t);

/* START received and not followed by STOP / DEINIT. */
bool vivian_trk_started(VivianTracking *t);
/*
 * START received for this algorithm id and not followed by STOP / DEINIT
 * (M4: each recorded stream is written only after its own service started,
 * simulator/docs/backend-replay.md section 3). The model indexes by the low
 * nibble, as the AP-side driver and copro-sim do.
 */
bool vivian_trk_algo_started(VivianTracking *t, uint32_t algo);
/* Hand DOFAE: command 0x9002 on the hand algorithm turned it on (M4). */
bool vivian_trk_hand_dofae(VivianTracking *t);

/* Last value stored by setPropertyData for key, or NULL. */
const char *vivian_trk_property(VivianTracking *t, const char *key);

#endif /* HW_MISC_VIVIAN_SVC_TRACKING_H */
