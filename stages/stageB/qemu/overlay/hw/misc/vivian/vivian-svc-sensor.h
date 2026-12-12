/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: sensor_vivian_svr (docs/b8-sensor-spec.md section 2,
 * synthetic data of section 4; model notes in docs/b8-model.md).
 * Owner: SERVICES. Status: IMPLEMENTED.
 *
 * LiteRPC server "sensor_vivian_svr" at property svc-addr-sensor (0x412).
 * 16-byte header {u32 magic 0x1234abcd, total_len, 0x00100004, cmd/result};
 * commands 1 OPEN_CHANNEL (0x60 -> 0x40), 2 CONFIG (0x38 -> 0x18),
 * 3 CLOSE_CHANNEL (0x20 -> 0x18); anything else, a bad header or a short
 * request is answered with 0x18 bytes, result -1.
 * Queues (registered before the OPEN reply is sent):
 *   imu_raw_q    COPRO table, e_sz 0xc0, e_cnt 128, buffer = sensor-hub SRAM
 *                at V:0x2040_0000 (vivian_lq_create_at)
 *   flick_data_q e_sz 0x1380, e_cnt 128; COPRO table + queue area (default)
 *                or the AP instance (property sensor-flick=ap)
 * Events are produced only by the hooks sensor-emit / sensor-burst (step
 * mode, default) or by a QEMU_CLOCK_VIRTUAL timer at the configured rates
 * (property sensor-run=timer). The module is passive until the first
 * request or hook: no transcript line, no timer, no V memory access.
 * Hooks: sensor-emit, sensor-burst, sensor-fault, sensor-state (usage and
 * replies in vivian-svc-sensor.c).
 */

#ifndef HW_MISC_VIVIAN_SVC_SENSOR_H
#define HW_MISC_VIVIAN_SVC_SENSOR_H

#include "vivian-types.h"

#define VIVIAN_SNS_NAME             "sensor_vivian_svr"
#define VIVIAN_SNS_MAGIC            0x1234abcdu
#define VIVIAN_SNS_WORD8            0x00100004u
#define VIVIAN_SNS_OPEN             1
#define VIVIAN_SNS_CONFIG           2
#define VIVIAN_SNS_CLOSE            3
#define VIVIAN_SNS_OPEN_LEN         0x60
#define VIVIAN_SNS_OPEN_REPLY       0x40
#define VIVIAN_SNS_CONFIG_LEN       0x38
#define VIVIAN_SNS_CLOSE_LEN        0x20
#define VIVIAN_SNS_REPLY_LEN        0x18
#define VIVIAN_SNS_MAX_CLIENTS      32
#define VIVIAN_SNS_NTYPES           16
#define VIVIAN_SNS_TYPE_ALL         0xffffffffu

#define VIVIAN_SNS_IMU_Q            "imu_raw_q"
#define VIVIAN_SNS_IMU_ESZ          0xc0        /* 152-byte event + 40 pad */
#define VIVIAN_SNS_IMU_EVENT        152
#define VIVIAN_SNS_IMU_VA           0x20400000ULL
#define VIVIAN_SNS_FLICK_Q          "flick_data_q"
#define VIVIAN_SNS_FLICK_ESZ        0x1380
#define VIVIAN_SNS_Q_ECNT           128
#define VIVIAN_SNS_CHL_IMU          1
#define VIVIAN_SNS_CHL_FLICK        2

#define VIVIAN_SNS_TS0              1000000000000ULL    /* ns */
#define VIVIAN_SNS_EMIT_MAX         64      /* per queue and sensor-emit */
#define VIVIAN_SNS_BURST_MAX        1024

VivianSensor *vivian_sns_new(VivianEPState *s);
bool vivian_sns_realize(VivianSensor *sn, Error **errp);
void vivian_sns_reset(VivianSensor *sn);
/* unrealize: stop the timer (safe on a never-realized module) */
void vivian_sns_stop_timers(VivianSensor *sn);
void vivian_sns_free(VivianSensor *sn);

/* Number of open clients (both channel kinds). */
unsigned vivian_sns_clients(VivianSensor *sn);

/*
 * M4 replay: one event of type `type` (1 accelerometer, 2 gyroscope) with the
 * given Vivian timestamp, three values and temperature, in the same element
 * layout the synthetic events use (+0x08 type, +0x10 timestamp, +0x18 three
 * floats, +0x24 temperature, +0x30 the per-type sequence). The sequence
 * counts from 0 here, as copro-sim's ring does, not from 1 like the model's
 * own synthetic events - see docs/m4-replay.md. Returns 1, 0 (the AP has
 * not enabled this type, so nothing is written), -ENOENT or -EIO.
 */
int vivian_sns_replay_event(VivianSensor *sn, unsigned type, uint64_t ts,
                            const float v[3], float temp);

#endif /* HW_MISC_VIVIAN_SVC_SENSOR_H */
