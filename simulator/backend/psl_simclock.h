/* psl_simclock.h - the in-band simulation clock commands a coprocessor back end answers
 * while it plays a recording (simulator/docs/backend-replay.md).
 *
 * These are NOT vendor commands. They travel in the vendor's 16-byte RPC framing to the
 * tracking service ("brpc_tracking_svr") under an algorithm id no vendor service uses, so a
 * real device answers them like any other unknown id and nothing here can be mistaken for
 * part of the coprocessor protocol.
 */
#ifndef PSL_SIMCLOCK_H
#define PSL_SIMCLOCK_H

#include <stdint.h>

#define PSL_SIM_ALGO_ID 0x7f505301u     /* simulator only */
#define PSL_SIM_CMD_INFO 0x5301u        /* -> struct psl_sim_info after the 24-byte reply head */
#define PSL_SIM_CMD_STEP 0x5302u        /* arg0 = frames to advance (>= 1) -> struct psl_sim_step.
                                         * Realtime back end: the first STEP starts the clock
                                         * (simulation time 0 is now), later ones get NOT_FRAME. */
#define PSL_SIM_CMD_OUTPUT 0x5303u      /* arg0 = kind, arg1 = target, payload: psl_sim_output */

enum psl_sim_status {
    PSL_SIM_OK = 0,
    PSL_SIM_END = 1,         /* the recording has no frame left; nothing was published */
    PSL_SIM_NO_RECORDING = 2,
    PSL_SIM_NOT_FRAME = 3,   /* the back end follows the clock and is already running */
};

/* Vivian-clock timestamp written into queue elements for simulation time t. */
#define PSL_SIM_VIVIAN_BASE_NS 1000000000LL

struct psl_sim_info {
    uint32_t status;
    uint32_t advance;            /* 0 frame, 1 realtime */
    uint64_t frame_interval_ns;
    uint64_t frames;
    uint64_t duration_ns;
    uint64_t frame;              /* display frame published last, 0 = none yet */
    int64_t sim_time_ns;         /* of that frame */
    int64_t epoch_host_ns;       /* realtime mode: host CLOCK_MONOTONIC of simulation time 0 (0 = not started) */
    uint8_t inputs_sha256[32];
};

struct psl_sim_step {
    uint32_t status;
    uint32_t ipd_um;             /* hardware IPD in micrometres in effect for this frame, 0 = none reported */
    uint64_t frame;              /* display frame now current (1-based) */
    int64_t sim_time_ns;         /* (frame - 1) * frame interval */
    int64_t vivian_ns;           /* timestamp of the elements published for this frame */
};

/* Something the AP side did that the simulated hardware would have received (haptics ...). */
enum psl_sim_output_kind {
    PSL_SIM_OUT_HAPTIC = 1,      /* target: 0 left, 1 right; value[0] amplitude, [1] duration s, [2] frequency Hz */
};
struct psl_sim_output {
    double value[4];
};

#endif /* PSL_SIMCLOCK_H */
