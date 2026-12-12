/*
 * pico_copro.h - higher-level helpers on top of LiteRPC / LiteQueue:
 * the common RPC blob header, the Vivian tracking service client, SLAM pose
 * parsing, IMU ring-buffer reading (stock copro_sensor driver) and time offsets.
 *
 * Everything here is derived from static analysis of SpaceOS 6.3.1 b19307 and
 * has NOT been verified on hardware. Local research code, do not publish.
 */
#ifndef PICO_COPRO_H
#define PICO_COPRO_H

#include <stddef.h>
#include <stdint.h>

#include "literpc.h"
#include "litequeue.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ------------------------------------------------------------------ */
/* Common RPC blob header (copro_common fill_rpc_blob_head)            */
/* ------------------------------------------------------------------ */

#define PC_RPC_MAGIC 0x1234abcdu

struct pc_rpc_head {
    uint32_t magic;      /* PC_RPC_MAGIC */
    uint32_t total_len;  /* whole payload, header included */
    uint32_t id;         /* service / algorithm id */
    uint32_t cmd;
};

/* Reply to the 24-byte control commands ("return = %u, opRes = %d"). */
struct pc_rpc_reply {
    struct pc_rpc_head head;
    uint32_t ret;
    int32_t  op_res;
};

void pc_rpc_head_fill(void *buf, uint32_t total_len, uint32_t id, uint32_t cmd);
/* 0 if buf holds a valid header of at most len bytes. */
int  pc_rpc_head_check(const void *buf, uint32_t len);

/* ------------------------------------------------------------------ */
/* Tracking service (Vivian "brpc_tracking_svr")                       */
/* ------------------------------------------------------------------ */

#define PC_TRACKING_SERVER      "brpc_tracking_svr"
#define PC_ALGO_HEAD_TRACKING   0x00200002u  /* id used by SlamCoproProxyService */

enum pc_tracking_cmd {
    PC_TRK_CMD_START              = 0x0a,
    PC_TRK_CMD_STOP               = 0x0b,
    PC_TRK_CMD_DEINIT             = 0x0e,
    PC_TRK_CMD_GET_LOG_LEVEL      = 0x15,
    PC_TRK_CMD_SET_ALGO_PARAMS    = 0x20,
    PC_TRK_CMD_CREATE_DATA_CHAN   = 0x23,
    PC_TRK_CMD_SET_COMMON_DATA    = 0x24,
    PC_TRK_CMD_SET_PROPERTY       = 0x25,
    PC_TRK_CMD_GET_RELOC_MAP_INFO = 0x2005,
    PC_TRK_CMD_GET_IMPORT_MAP     = 0x2006,
    PC_TRK_CMD_GET_EXPORT_MAP     = 0x2007,
    PC_TRK_CMD_GET_SAFETY_AREA    = 0x200c,
};

/* One row of the vendor data-channel table. */
struct pc_data_channel {
    const char *queue;     /* LiteQueue name */
    uint32_t    type;      /* data type code sent in createDataChannel */
    uint32_t    channel;   /* channel id */
    const char *transfer;  /* vendor transfer name, informational */
};

extern const struct pc_data_channel pc_data_channels[];
extern const size_t pc_data_channel_count;
const struct pc_data_channel *pc_data_channel_find(const char *queue);

struct pc_tracking {
    void    *rpc;          /* literpc session */
    uint32_t algo_id;
    int      last_ret;
    int      last_op_res;
};

/* Connect to brpc_tracking_svr on the A55 domain. algo_id: PC_ALGO_HEAD_TRACKING. */
int  pc_tracking_open(struct pc_tracking *t, uint32_t algo_id, int timeout_ms);
void pc_tracking_close(struct pc_tracking *t);

/* Raw 24-byte control command (START/STOP/DEINIT/...). */
int pc_tracking_cmd(struct pc_tracking *t, uint32_t cmd, uint32_t arg0, uint32_t arg1,
                    struct pc_rpc_reply *reply);
/* Same, but also copies up to `cap` bytes of the reply after the 24-byte head
 * into `payload` (*got = how many). For services that answer with a structure;
 * the stock tracking commands answer with the head alone. */
int pc_tracking_cmd_raw(struct pc_tracking *t, uint32_t cmd, uint32_t arg0, uint32_t arg1,
                        struct pc_rpc_reply *reply, void *payload, uint32_t cap,
                        uint32_t *got);
int pc_tracking_create_channel(struct pc_tracking *t, const struct pc_data_channel *ch);
int pc_tracking_set_property(struct pc_tracking *t, const char *key, const char *value);
int pc_tracking_set_algo_params(struct pc_tracking *t, const char *key, const char *value);

/* Head tracking start, same sequence as the vendor stack:
 *   setPropertyData("ro.pxr.externalfunc", "0")
 *   createDataChannel for SlamDataQueue, SlamLuxData, HeadMarkerDataQueue, SlamPointCloudQueue
 *   START(mode = PC_TRK_MODE_DEFAULT, travel = 0)                                       */
#define PC_TRK_MODE_DEFAULT 3u      /* vendor default; 1 = other mode (presumably 3DoF) */
int pc_tracking_start_head(struct pc_tracking *t);
int pc_tracking_start_head_ex(struct pc_tracking *t, uint32_t mode, uint32_t travel_mode);
int pc_tracking_stop(struct pc_tracking *t);
extern const char *const pc_head_tracking_queues[4];

/* ------------------------------------------------------------------ */
/* SLAM head pose (SlamDataQueue element = 0x20 header + algo_result_t) */
/* ------------------------------------------------------------------ */

#define PC_SLAM_ELEM_SIZE       0x190u
#define PC_SLAM_HDR_SIZE        0x20u
#define PC_ALGO_RESULT_SIZE     0x170u
#define PC_SIX_DOF_SIZE         0x70u

/* Raw on-wire layout (little endian, natural alignment). */
struct pc_six_dof_raw {
    int64_t  timestamp;     /* Vivian clock */
    double   pos[3];        /* x y z */
    double   rot[4];        /* w x y z */
    uint8_t  status;        /* 0x40 */
    uint8_t  confidence;    /* 0x41 */
    uint8_t  pad42[2];
    uint32_t error_type;    /* 0x44 */
    double   plane_height;  /* 0x48 */
    uint8_t  plane_status;  /* 0x50 */
    uint8_t  relocation;    /* 0x51 */
    uint8_t  unknown52[0x1e];
};

struct pc_algo_result_raw {
    struct pc_six_dof_raw pose;
    struct pc_six_dof_raw pose2;
    uint8_t unknown_e0[PC_ALGO_RESULT_SIZE - 2 * PC_SIX_DOF_SIZE];
};

/* Decoded pose in OpenXR convention (right-handed, +Y up, -Z forward). */
struct pc_pose {
    int64_t  timestamp_vivian;  /* raw device timestamp */
    int64_t  timestamp_host;    /* after pc_time offset, 0 if unknown */
    double   position[3];       /* x y z, presumably metres */
    double   orientation[4];    /* x y z w (OpenXR order) */
    uint8_t  status;
    uint8_t  confidence;
    uint32_t error_type;
    double   plane_height;
    uint8_t  plane_status;
    uint8_t  relocation;
};

/* Basis of the decoded pose. The vendor prediction path (libSlamTools getPredictResult)
 * maps raw vectors (x,y,z) -> (-y,x,z) and quaternions (w,x,y,z) -> (w,-y,x,z) before
 * apps see them; PC_BASIS_APP (default) applies the same change so the result matches
 * the app-facing pose. PC_BASIS_RAW returns the queue values untouched. Unverified on
 * hardware. */
enum pc_basis { PC_BASIS_APP = 0, PC_BASIS_RAW = 1 };
void pc_slam_set_basis(enum pc_basis b);

/* Parse one SlamDataQueue element (PC_SLAM_ELEM_SIZE bytes). */
int pc_slam_parse(const void *elem, size_t len, struct pc_pose *out);

struct pc_slam_reader {
    void    *lq;
    uint8_t  buf[PC_SLAM_ELEM_SIZE];
};
int  pc_slam_reader_open(struct pc_slam_reader *r);
/* 1 = new pose, 0 = nothing new, < 0 = error. */
int  pc_slam_reader_latest(struct pc_slam_reader *r, struct pc_pose *out);
void pc_slam_reader_close(struct pc_slam_reader *r);

/* ------------------------------------------------------------------ */
/* IMU via the stock copro_sensor driver (/dev/copro_sensor etc.)      */
/* ------------------------------------------------------------------ */

enum pc_sensor_type {
    PC_SENSOR_ACC        = 1,
    PC_SENSOR_GYRO       = 2,
    PC_SENSOR_MAG        = 3,
    PC_SENSOR_CONTROLLER = 6,
    PC_SENSOR_TRACKER    = 7,
    PC_SENSOR_KEYBOARD   = 10,
    PC_SENSOR_ALS        = 11,
    PC_SENSOR_FLICKER    = 12,
};

#define PC_SENSOR_DEV_HMD      "/dev/copro_sensor"
#define PC_SENSOR_DEV_TRACKER  "/dev/copro_tracker"
#define PC_SENSOR_DEV_CTRL     "/dev/copro_ctrl"
#define PC_SENSOR_SLOT_SIZE    152u   /* bytes copied into the mmap ring per event */

/* Sensor event as delivered in the ring (extended Android sensors_event_t). */
struct pc_sensor_event {
    int32_t  type;
    int64_t  timestamp_vivian;
    float    xyz[3];          /* acc / gyro / mag */
    uint64_t index;           /* event sequence number */
    const uint8_t *raw;       /* points into the caller's slot copy */
};

struct pc_sensor_ring;        /* opaque */

/* Open a copro_sensor device and mmap its ring. */
struct pc_sensor_ring *pc_sensor_open(const char *dev);
void pc_sensor_close(struct pc_sensor_ring *r);
/* Enable a sensor at rate (vendor units, presumably Hz; 0 disables). */
int  pc_sensor_config(struct pc_sensor_ring *r, enum pc_sensor_type type, uint64_t rate);
/* Fetch the next unread event. 1 = got one, 0 = none, < 0 = error.
 * slot must hold PC_SENSOR_SLOT_SIZE bytes; ev->raw points into it. */
int  pc_sensor_next(struct pc_sensor_ring *r, uint8_t *slot, struct pc_sensor_event *ev);
/* Number of events dropped because the reader fell behind. */
uint64_t pc_sensor_dropped(const struct pc_sensor_ring *r);

/* Parse a raw slot (exposed for tests). */
int pc_sensor_parse(const uint8_t *slot, size_t len, struct pc_sensor_event *ev);

/* ------------------------------------------------------------------ */
/* Time: host QTimer ns = Vivian timestamp + offset                    */
/* ------------------------------------------------------------------ */

/* Offsets are pushed by the stock time_sync.ko over netlink protocol 31
 * (register with "Register callback", ack "REGISTER_ACK", then 32-byte messages
 * {s64 copro_offset, u64 vts, u64 box_qts, s64 mcu_offset}). pc_time_netlink_start()
 * runs a background listener that keeps the offsets current (Linux only). */
void    pc_time_set_offset(int64_t offset_ns);
void    pc_time_set_mcu_offset(int64_t offset_ns);
int64_t pc_time_mcu_to_host(int64_t mcu_ns);
int     pc_time_netlink_start(int timeout_ms);   /* 0 once registered, < 0 on error */
void    pc_time_netlink_stop(void);
/* Parse one offset message payload (exposed for tests). */
int     pc_time_parse_offset_msg(const void *payload, size_t len, int64_t *copro, int64_t *mcu);
int     pc_time_has_offset(void);
int64_t pc_time_vivian_to_host(int64_t vivian_ns);

/* ------------------------------------------------------------------ */
/* Paths (overridable for tests): PICO_COPRO_SYSFS, PICO_COPRO_DEV     */
/* ------------------------------------------------------------------ */
const char *pc_sysfs_root(void);   /* default "/sys/class/literpc/" */
const char *pc_dev_root(void);     /* default "/dev/" */

#ifdef __cplusplus
}
#endif
#endif
