/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: the display control service (stage B12,
 * docs/b12-display-rpc.md). Owner: SERVICES. Status: IMPLEMENTED.
 *
 * A LiteRPC server named "vivian_vst" at property svc-addr-display (0x414)
 * that plays the part of the co-processor's display service, and a
 * reverse-call client that reports its state to the AP service "XrDisplay".
 * It is a TEST STAND-IN: the names, the two request codes 0x5003 (display
 * on) / 0x5002 (display off) and the AP-side node /dev/bd_display0 are the
 * ones docs/display-plan.md and docs/protocol/copro.md name; the payload
 * layout, the result codes and every timing below are this model's own and
 * are NOT claimed to match the stock protocol (docs/b12-display-rpc.md 2).
 *
 * Request (16 bytes, little endian): u32 op; u32 arg0; u32 arg1; u32 seq.
 * Reply (16 bytes, little endian): u32 op; i32 result; u32 state; u32 shown.
 * A request of any other length is answered with result BADREQ.
 *
 * Operations: 0x5003 ON (arg0 bit0 on, bit1 bypass, bit8 splash, bits 16..
 * panel vendor; arg1 fps), 0x5002 OFF, 0x5014 BACKLIGHT (arg0 level),
 * 0x501a TEMP (arg0 centi-degrees), 0x5000 QUERY (this model only).
 * States: off, starting, on, abnormal.
 *
 * Default: property display=off, so the device behaves exactly as it did
 * before stage B12 (no server, no name-service entry, no timer, nothing in
 * the transcript).
 *
 * Transcript (stream "rpmsg.v<addr>" for requests, "vst" for the rest):
 *   S rpmsg.v0x414 vst op=0x5003 arg0=0x.. arg1=.. mode=dpu|bypass fps=..
 *         vendor=.. res=<decimal> state=<name>
 *   S vst attach addr=0x.. gate=none|boot ready=<ms> report=0|1
 *   S vst state from=<name> to=<name> why=req|ready|timeout|abnormal|
 *         recover|reset|gate
 *   S vst report svc=XrDisplay msg=<name> status=<decimal>
 *   S vst frame-check mode=<name> fps=<decimal> want=<w>x<h>|unset
 *         got=<w>x<h> match=0|1|-
 *   X vst reject op=0x.. why=badreq|badarg|gate-timeout|not-on
 *   X vst frame-gate n=<decimal>   (the frame tap, property frame-gate)
 *
 * Hook word "vst": status | gate open|close | abnormal <mipi|camera|dpu> |
 * recover. Replies in vivian-svc-display.c.
 */

#ifndef HW_MISC_VIVIAN_SVC_DISPLAY_H
#define HW_MISC_VIVIAN_SVC_DISPLAY_H

#include "vivian-types.h"

#define VIVIAN_VST_NAME         "vivian_vst"
#define VIVIAN_VST_AP_SVC       "XrDisplay"
#define VIVIAN_STREAM_VST       "vst"

#define VIVIAN_VST_REQ_LEN      16
#define VIVIAN_VST_REPLY_LEN    16

/* Request codes: 0x5003 / 0x5002 are named by docs/display-plan.md. */
#define VIVIAN_VST_OP_ON        0x5003u
#define VIVIAN_VST_OP_OFF       0x5002u
#define VIVIAN_VST_OP_BACKLIGHT 0x5014u
#define VIVIAN_VST_OP_TEMP      0x501au
#define VIVIAN_VST_OP_QUERY     0x5000u     /* this model only */

/* ON argument bits (assumption, docs/b12-display-rpc.md 3). */
#define VIVIAN_VST_ON_BIT       (1u << 0)
#define VIVIAN_VST_ON_BYPASS    (1u << 1)
#define VIVIAN_VST_ON_SPLASH    (1u << 8)
#define VIVIAN_VST_ON_VENDOR_SH 16

/* Result codes. UNCONFIRMED: this model's own, see docs/b12-display-rpc.md 5. */
#define VIVIAN_VST_OK           0
#define VIVIAN_VST_ALREADY      1
#define VIVIAN_VST_BADREQ       (-1)
#define VIVIAN_VST_BADARG       (-2)
#define VIVIAN_VST_NOT_READY    (-3)
#define VIVIAN_VST_ABNORMAL     (-4)

typedef enum VivianVstState {
    VIVIAN_VST_OFF = 0,
    VIVIAN_VST_STARTING,
    VIVIAN_VST_ON,
    VIVIAN_VST_FAULT,
} VivianVstState;

VivianDisplay *vivian_display_new(VivianEPState *s);
bool vivian_display_realize(VivianDisplay *d, Error **errp);
void vivian_display_reset(VivianDisplay *d);
/* unrealize: stop the ready / gate timers (safe if never realized) */
void vivian_display_stop_timers(VivianDisplay *d);
void vivian_display_free(VivianDisplay *d);

/*
 * The frame tap (property frame-gate=display) asks before recording a frame
 * that arrived from outside the model: false means the panels are not lit,
 * so a new frame would be a false report. Always true when the service is
 * disabled (property display=off), so the gate changes nothing by itself.
 */
bool vivian_display_frames_allowed(VivianDisplay *d);

/*
 * Records the geometry of a captured input frame against the mode the last
 * ON asked for ("S vst frame-check"). Once per (state epoch, width, height)
 * so a long run logs one line per mode change. No-op when disabled.
 */
void vivian_display_check_frame(VivianDisplay *d, unsigned w, unsigned h);

/*
 * Stage B18f: the camera path found its camera stalled and says so, exactly
 * as the hook word "vst abnormal camera" does (state -> abnormal, one
 * VST_CAMERA_ABNORMAL report). No-op when the service is disabled or already
 * abnormal. Clearing it stays with the AP ("vst recover"): on the device the
 * AP drives recovery, so the model does not silently un-fault the service.
 */
void vivian_display_camera_abnormal(VivianDisplay *d);

#endif /* HW_MISC_VIVIAN_SVC_DISPLAY_H */
