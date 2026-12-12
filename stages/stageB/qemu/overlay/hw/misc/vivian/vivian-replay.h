/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: replay of a simulator recording (M4).
 * Owner: SERVICES. Status: IN PROGRESS.
 *
 * What this is: the model standing in for the coprocessor while a recording
 * made by the simulator session plays. The rules are not ours - they are
 * simulator/docs/backend-replay.md, and copro-sim (monado/pico-swan/sim/sim.c,
 * "recording replay") is the other back end that follows them. The point of
 * following them exactly is that the same replay.bin, played in the guest
 * against the same room application, must produce the same run directory on
 * both back ends ("psl-sim compare", element for element).
 *
 * NOT a vendor interface. The simulation-clock commands borrow the vendor's
 * 16-byte RPC framing to brpc_tracking_svr under algorithm id 0x7f505301,
 * which no vendor service uses; a real device answers them as it answers any
 * unknown id. Nothing here is evidence about the real device.
 *
 * Off by default: with no replay property the model behaves exactly as before
 * (its own fixed-trajectory pose producer, its own synthetic sensor events).
 * Loading a recording stops the fixed trajectory (backend-replay.md section 6
 * item 4).
 *
 * Property (vivian-ep):
 *   sim-replay=<path>    a replay.bin on the HOST, read at realize; refused
 *                        with the reader's own reason when it is not a pack
 *
 * Hooks ("replay ..."):
 *   replay status        loaded, advance mode, frames, the current frame, the
 *                        per-stream write counters, temperature / throttle /
 *                        IPD / asleep, and the step and output counters
 *   replay step [n]      the model's own side of PSL_SIM_CMD_STEP, so a qtest
 *                        can drive a replay without the AP side
 *
 * Arithmetic: none of it is here. The truth-to-queue conversions come from
 * the simulator session's psl_replay.h (vendored read-only under vendor/,
 * see vendor/SOURCE.txt), which disables floating-point contraction so that
 * both back ends produce identical bytes.
 */

#ifndef HW_MISC_VIVIAN_REPLAY_H
#define HW_MISC_VIVIAN_REPLAY_H

#include "vivian-types.h"

/* Algorithm id and commands: vendor/psl_simclock.h (simulator only). */
#define VIVIAN_REPLAY_ALGO_ID       0x7f505301u

VivianReplay *vivian_replay_new(VivianEPState *s);
/* Loads cfg.sim_replay when it is set; false + errp when it cannot be read. */
bool vivian_replay_realize(VivianReplay *rp, Error **errp);
void vivian_replay_reset(VivianReplay *rp);
void vivian_replay_free(VivianReplay *rp);

/* A recording is loaded, so the model's own generators must stay quiet. */
bool vivian_replay_loaded(VivianReplay *rp);
/*
 * A recording is loaded or live input is attached (sim-live): the input queues get the
 * replayed widths and SimCtrlInput is created. The simulation-clock commands stay with
 * vivian_replay_loaded(): live input has no simulation clock to step.
 */
bool vivian_replay_active(VivianReplay *rp);

/*
 * One simulation-clock command from brpc_tracking_svr: fills the reply
 * payload (at most VIVIAN_REPLAY_MAX_REPLY bytes) and returns its length,
 * or -1 when the command is not one of ours.
 */
#define VIVIAN_REPLAY_MAX_REPLY     88
int vivian_replay_command(VivianReplay *rp, uint32_t cmd, uint32_t arg0,
                          uint32_t arg1, const uint8_t *payload, size_t n,
                          uint8_t *out);

/* Element sizes the five queues need to hold a replayed element (experimental:
 * taken from the driver's reading of the formats, see backend-replay.md). Used
 * only while a recording is loaded, so the default geometry does not change. */
uint32_t vivian_replay_queue_esz(VivianReplay *rp, const char *name,
                                 uint32_t dflt);

#endif /* HW_MISC_VIVIAN_REPLAY_H */
