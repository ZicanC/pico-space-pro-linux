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

/* Same, for any LiteRPC service on the A55 domain (see "Other tracking services"). */
int  pc_service_open(struct pc_tracking *t, const char *server, uint32_t algo_id, int timeout_ms);

/* Raw 24-byte control command (START/STOP/DEINIT/...). */
int pc_tracking_cmd(struct pc_tracking *t, uint32_t cmd, uint32_t arg0, uint32_t arg1,
                    struct pc_rpc_reply *reply);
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

/* Parse one six_dof (PC_SIX_DOF_SIZE bytes) with the current basis. */
int pc_six_dof_parse(const void *six_dof, size_t len, struct pc_pose *out);
/* Parse one SlamDataQueue element (PC_SLAM_ELEM_SIZE bytes). */
int pc_slam_parse(const void *elem, size_t len, struct pc_pose *out);

struct pc_slam_reader {
    void    *lq;
    uint8_t  buf[PC_SLAM_ELEM_SIZE];
    void    *big;          /* scratch slot when the queue's e_sz is larger than the element */
};
int  pc_slam_reader_open(struct pc_slam_reader *r);
/* 1 = new pose, 0 = nothing new, < 0 = error. */
int  pc_slam_reader_latest(struct pc_slam_reader *r, struct pc_pose *out);
void pc_slam_reader_close(struct pc_slam_reader *r);

/* ------------------------------------------------------------------ */
/* Other tracking services: controller, hand, body tracker, eye,       */
/* keyboard (all on the A55 domain)                                    */
/* ------------------------------------------------------------------ */
/*
 * Source: static analysis only (services notes). Tags used below:
 *   [seen]     read directly from the vendor binaries (command numbers, lengths, offsets)
 *   [inferred] guessed from context; must be checked on hardware
 * None of this has run against a real headset.
 *
 * Every service is its own LiteRPC connection with its own algo id. The vendor proxy
 * creates the data channels of the service, sends START, and reads the queues. Messages
 * from Vivian to the AP (the PC_*_CB_* commands) need a registered callback; how the
 * vendor registers it is unknown, so only the payload parsers are provided.
 */

#define PC_EYE_SERVER           "brpc_eye_tracking_svr"
#define PC_ALGO_CONTROLLER      0x00200003u
#define PC_ALGO_HAND            0x00200004u
#define PC_ALGO_TRACKER         0x00200006u   /* "swift" body trackers */
#define PC_ALGO_EYE             0x00200007u
#define PC_ALGO_KEYBOARD        0x0020000au

/* Largest payload pc_service_call() accepts (LiteRPC data limit minus the 24-byte head).
 * Anything above ~488 bytes exceeds the AP rpmsg buffer and may not get through. */
#define PC_SVC_PAYLOAD_MAX      976u

/* Generic command: 16-byte head, arg0 @0x10, arg1 @0x14, payload from +0x18. The reply is
 * copied to rsp when given (>= 24 bytes); last_ret / last_op_res are updated. */
int pc_service_call(struct pc_tracking *t, uint32_t cmd, uint32_t arg0, uint32_t arg1,
                    const void *payload, size_t payload_len, void *rsp, size_t rsp_cap, size_t *rsp_len);
/* createDataChannel for each named queue (pc_data_channels), then START(arg0, arg1). */
int pc_service_start(struct pc_tracking *t, const char *const *queues, size_t n, uint32_t arg0,
                     uint32_t arg1);

/* Head of every data-queue element (0x20 bytes) [seen]. */
#define PC_ELEM_HDR_SIZE        0x20u
struct pc_elem_head {
    int64_t timestamp_vivian;   /* +0x00, Vivian clock */
    int64_t timestamp_ap;       /* +0x08, [inferred] AP-clock arrival time */
};
int pc_elem_head_parse(const void *elem, size_t len, struct pc_elem_head *out);

/* Reads whole elements of any queue; accepts any slot size >= min_e_sz (the exact element
 * sizes of the queues below were not seen, and slots may be padded). */
struct pc_queue_reader {
    void    *lq;
    uint32_t e_sz;
    uint8_t *buf;               /* e_sz bytes, holds the last element read */
};
int  pc_queue_reader_open(struct pc_queue_reader *r, const char *queue, uint32_t min_e_sz);
int  pc_queue_reader_latest(struct pc_queue_reader *r);   /* 1 new, 0 none, < 0 error */
int  pc_queue_reader_next(struct pc_queue_reader *r);     /* oldest unread: 1 / 0 / < 0 */
void pc_queue_reader_close(struct pc_queue_reader *r);

/* ---- controller (ConDataQueue) ---- */

enum pc_controller_cmd {                    /* [seen] */
    PC_CTRL_CMD_AI_MODULE_ON   = 0x7001,
    PC_CTRL_CMD_AI_MODULE_OFF  = 0x7002,
    PC_CTRL_CMD_CONNECT        = 0x7003,    /* payload: spi_event_connect_t, 0x2c bytes */
    PC_CTRL_CMD_DISCONNECT     = 0x7004,    /* payload: u32 controller type */
    PC_CTRL_CMD_STILL          = 0x7005,    /* payload: u32 type, u32 still (!= 0) */
    PC_CTRL_CMD_NOT_STILL      = 0x7006,    /* payload: u32 type, u32 0 */
    PC_CTRL_CMD_EVENT          = 0x7007,    /* calibration, or sub-type 1 = station alg info */
};
#define PC_CTRL_CONNECT_SIZE    0x2cu       /* spi_event_connect_t: content unknown */
#define PC_CTRL_CALIB_SIZE      0x2a4u      /* ControllerCalibState: content unknown */
#define PC_CTRL_ALG_INFO_SIZE   0xccu       /* controller_alg_info_t: content unknown */
#define PC_CON_ELEM_MIN         (PC_ELEM_HDR_SIZE + 2 * PC_ALGO_RESULT_SIZE)   /* 0x300 */

int pc_ctrl_set_ai_module_state(struct pc_tracking *t, int on);
/* The three blobs below come from the vendor controller stack (StationSDK); this library
 * only transports them. Without a connect event Vivian does not track a controller. */
int pc_ctrl_send_connect(struct pc_tracking *t, const void *spi_event_connect);
int pc_ctrl_send_disconnect(struct pc_tracking *t, uint32_t controller_type);
int pc_ctrl_send_still(struct pc_tracking *t, uint32_t controller_type, int still);
int pc_ctrl_send_calibration(struct pc_tracking *t, const void *calib_state);
int pc_ctrl_send_alg_info(struct pc_tracking *t, uint32_t controller_type, const void *alg_info);
/* createDataChannel(ConDataQueue) + START(0, 0); the START arguments are [inferred]. */
int pc_ctrl_start(struct pc_tracking *t);

struct pc_controller_data {
    struct pc_elem_head head;
    struct pc_pose pose[2];             /* 0 = left, 1 = right; current basis (pc_slam_set_basis) */
    const uint8_t *result[2];           /* algo_result_t (PC_ALGO_RESULT_SIZE) inside elem */
    uint8_t reserved0[2];               /* six_dof +0x52, logged by the vendor as reserved[0] */
};
/* Element = head + left algo_result_t + right algo_result_t [seen]. That the layout inside
 * algo_result_t (pose2, velocities) matches the head-tracking one is [inferred]. */
int pc_controller_parse(const void *elem, size_t len, struct pc_controller_data *out);

/* ---- keyboard (KeyboardDataQueue): same element shape as the controller [seen];
 *      the meaning of the two results is [inferred] (keyboard pose + a second pose) ---- */

#define PC_KBD_CMD_SET_CAL_DATA 0xd001u     /* [seen] */
#define PC_KBD_CB_STATE         0x2501u     /* Vivian -> AP: key / value strings */
#define PC_KBD_CAL_DATA_MAX     0x398u
#define PC_KBD_ELEM_MIN         PC_CON_ELEM_MIN
/* name: up to 15 chars; data starts unaligned at +0x29 on the wire [seen]. */
int pc_keyboard_set_cal_data(struct pc_tracking *t, const char *name, const void *data, size_t len);
int pc_keyboard_start(struct pc_tracking *t);
#define pc_keyboard_parse pc_controller_parse

/* ---- hand (HandDataQueue) ---- */

enum pc_hand_cmd {                          /* [seen] */
    PC_HAND_CMD_DOFAE_START = 0x9002,
    PC_HAND_CMD_DOFAE_STOP  = 0x9003,
};
#define PC_HAND_CB_CAL_STATUS   0x2601u     /* Vivian -> AP: +0x10 u32 calibration status */
#define PC_HAND_STATE_SIZE      0x1328u     /* [seen] */
#define PC_HAND_ELEM_MIN        (PC_ELEM_HDR_SIZE + PC_HAND_STATE_SIZE)        /* 0x1348 */
#define PC_HAND_JOINT_COUNT     26

int pc_hand_set_dofae(struct pc_tracking *t, int start);
/* createDataChannel(HandDataQueue) + START(0, 0) [inferred args] + DOFAE start. */
int pc_hand_start(struct pc_tracking *t);
int pc_hand_parse_cal_status(const void *msg, size_t len, uint32_t *status);

struct pc_posef {
    float rot[4];               /* x y z w (w last on the wire) */
    float pos[3];
};

struct pc_hand_state {
    struct pc_elem_head head;
    uint16_t flags;             /* +0x000 */
    uint8_t  tracked, clicked, system_gesture, fist, release;   /* bits 0, 1, 6, 12, 13 [seen] */
    float    click_strength;    /* +0x458 [seen] */
    uint32_t confidence;        /* +0x47c [seen] */
    int64_t  sample_ts;         /* +0x4a0, Vivian clock [seen] */
    int64_t  output_ts;         /* +0x4a8, Vivian clock [seen] */
    uint32_t type;              /* +0x4b4, left / right; which value is which is unknown */
    struct pc_posef aim;        /* +0xb30 [seen] */
    struct pc_posef grip;       /* +0xb84 "grip surface" [seen] */
    /* The fields below come from the pose list the vendor client library converts when it
     * changes the coordinate frame of a hand state: one pose at +0x10, 26 poses of stride
     * 0x28 from +0x38, one pose at +0x45c. Their names are [inferred]. */
    struct pc_posef root;                       /* +0x010 */
    struct pc_posef joint[PC_HAND_JOINT_COUNT]; /* +0x038 + 0x28 * i; joint order [inferred]: OpenXR */
    uint8_t  joint_extra[PC_HAND_JOINT_COUNT][12]; /* bytes after each joint pose, meaning unknown */
    struct pc_posef pointer;                    /* +0x45c */
    float    hand_scale;                        /* +0x478 [inferred] */
};
/* Poses are returned exactly as stored (floats, no basis change). The vendor client
 * multiplies them with head poses before use, so they are [inferred] relative to the
 * headset, not to the world. */
int pc_hand_parse(const void *elem, size_t len, struct pc_hand_state *out);

/* ---- body tracker (TrackerDataQueue, TrackerBonesQueue) ---- */

enum pc_tracker_cmd {                       /* [seen] */
    PC_TRACKER_CMD_SET_CAL_STATE = 0xa000,
    PC_TRACKER_CMD_SET_MODE      = 0xa003,
    PC_TRACKER_CMD_SET_CAL_DATA  = 0xa004,
    PC_TRACKER_CMD_CONNECT       = 0xa005,
    PC_TRACKER_CMD_DISCONNECT    = 0xa006,
};
enum pc_tracker_cb {                        /* Vivian -> AP [seen] */
    PC_TRACKER_CB_WEAR_CALIB_STATE = 0x2200,
    PC_TRACKER_CB_CALIB_RESULT     = 0x2201,
    PC_TRACKER_CB_DIST_CALIB_PARAM = 0x2202,
    PC_TRACKER_CB_HMD_POS          = 0x2203,
};
#define PC_TRACKER_SN_LEN       0x40u
#define PC_TRACKER_CAL_DATA_MAX 0x368u
#define PC_TRACKER_RESULT_SIZE  0x188u      /* [inferred] */
#define PC_TRACKER_ELEM_MIN     (PC_ELEM_HDR_SIZE + PC_TRACKER_RESULT_SIZE)    /* 0x1a8 */
#define PC_BONES_COUNT          12
#define PC_BONES_ENTRY_SIZE     0xd8u
#define PC_BONES_ELEM_MIN       (PC_ELEM_HDR_SIZE + PC_BONES_COUNT * PC_BONES_ENTRY_SIZE)  /* 0xa40 */
#define PC_TRACKER_CALIB_MAX    13

int pc_tracker_set_cal_state(struct pc_tracking *t, uint32_t option, uint32_t state);
int pc_tracker_set_mode(struct pc_tracking *t, uint32_t tracker_mode, uint32_t app_mode,
                        uint32_t pelvis_mode, const char *sn);
int pc_tracker_set_cal_data(struct pc_tracking *t, const char *name, const void *data, size_t len);
int pc_tracker_set_connected(struct pc_tracking *t, int connected, uint32_t id, const char *sn);
/* createDataChannel(TrackerDataQueue, TrackerBonesQueue) + START(0, 0) [inferred args]. */
int pc_tracker_start(struct pc_tracking *t);

struct pc_tracker_data {
    struct pc_elem_head head;
    struct pc_pose pose;        /* six_dof at +0 [seen] */
    char     sn[25];            /* +0x140, NUL terminated here; field length [inferred] */
    uint8_t  b158, b159;        /* +0x158 / +0x159: [inferred] tracker number / index */
    const uint8_t *raw;         /* algo_result_tracker inside elem */
};
int pc_tracker_parse(const void *elem, size_t len, struct pc_tracker_data *out);

struct pc_bones_data {
    struct pc_elem_head head;
    int64_t timestamp[PC_BONES_COUNT];          /* first 8 bytes of each entry [seen] */
    const uint8_t *entry[PC_BONES_COUNT];       /* PC_BONES_ENTRY_SIZE bytes each, content unknown */
};
int pc_bones_parse(const void *elem, size_t len, struct pc_bones_data *out);

struct pc_tracker_calib_result {
    uint32_t error;
    uint32_t count;
    struct { uint32_t role; char sn[PC_TRACKER_SN_LEN + 1]; } item[PC_TRACKER_CALIB_MAX];
};
int pc_tracker_parse_calib_result(const void *msg, size_t len, struct pc_tracker_calib_result *out);

/* ---- eye (EyeDataQueue, EppDataQueue), service PC_EYE_SERVER ---- */

#define PC_EYE_CMD_SET_EVAL_PARAM 0xc001u   /* [seen] */
#define PC_EYE_COMMON_KEY_LENS    3u        /* cmd 0x24 key: lens info */
#define PC_EYE_LENS_INFO_SIZE     0x5eu     /* reply +0x18, format unknown */
enum pc_eye_cb {                            /* Vivian -> AP, payload from +0x18 [seen] */
    PC_EYE_CB_CALIB_STATE = 0x2401,
    PC_EYE_CB_IPD_STATE   = 0x2402,
    PC_EYE_CB_EYE_ID      = 0x2403,
    PC_EYE_CB_EYE_EVENT   = 0x2404,
};
#define PC_EYE_RESULT_SIZE      0x460u      /* fields are known up to +0x45f */
#define PC_EYE_ELEM_MIN         (PC_ELEM_HDR_SIZE + PC_EYE_RESULT_SIZE)        /* 0x480 */
#define PC_EPP_RESULT_SIZE      0x98u
#define PC_EPP_ELEM_MIN         (PC_ELEM_HDR_SIZE + PC_EPP_RESULT_SIZE)        /* 0xb8 */

/* createDataChannel(EyeDataQueue, EppDataQueue) + START(mode, timeout_ms). */
int pc_eye_start(struct pc_tracking *t, uint32_t mode, uint32_t timeout_ms);
int pc_eye_stop(struct pc_tracking *t, uint32_t mode, uint32_t by_sleep);
/* out: PC_EYE_LENS_INFO_SIZE bytes. Returns the vendor result code (>= 0) or < 0. */
int pc_eye_get_lens_info(struct pc_tracking *t, uint8_t *out);
int pc_eye_set_eval_param(struct pc_tracking *t, uint32_t first, const void *data, size_t len);

struct pc_eye_result {                      /* et_result_v2_t, offsets [seen] */
    struct pc_elem_head head;
    int64_t  timestamp;                     /* +0x000 */
    uint8_t  result_type;                   /* +0x008 */
    uint8_t  blink_status;                  /* +0x20c */
    uint8_t  eye_position_valid;            /* +0x20d filtered combined eye position */
    float    eye_position[3];               /* +0x210 "wcs"; frame and unit unknown */
    uint8_t  gaze_direction_valid;          /* +0x21c filtered combined gaze direction */
    float    gaze_direction[3];             /* +0x220 "wcs" */
    uint8_t  convergence_valid;             /* +0x22c */
    float    convergence_distance;          /* +0x230 */
    uint8_t  ipd_measured_valid;            /* +0x234 inter_pupil_distance_valid */
    float    ipd_measured;                  /* +0x238 */
    uint8_t  eye_movement_type;             /* +0x260 */
    uint8_t  ipd_status;                    /* +0x269 */
    uint8_t  eye_detect_result;             /* +0x360 */
    uint8_t  glass_type;                    /* +0x361 */
    uint8_t  ipd_offset_valid;              /* +0x368 */
    float    ipd_offset;                    /* +0x36c */
    uint8_t  ipd_valid;                     /* +0x370 */
    float    ipd;                           /* +0x374; unit unknown */
};
int pc_eye_parse(const void *elem, size_t len, struct pc_eye_result *out);

struct pc_epp_result {                      /* epp_result_t [seen] */
    struct pc_elem_head head;
    int64_t timestamp;
    struct {
        uint8_t position_valid;             /* entrance pupil position, "tcs" */
        float   position[3];
        uint8_t confidence_valid;
        float   confidence;
        uint8_t forward_valid;
        float   forward_position[3];
    } eye[2];                               /* +0x08, +0x50; [inferred] left, right */
};
int pc_epp_parse(const void *elem, size_t len, struct pc_epp_result *out);

/* ------------------------------------------------------------------ */
/* IMU via the stock copro_sensor driver (/dev/copro_sensor etc.)      */
/* ------------------------------------------------------------------ */

enum pc_sensor_type {
    PC_SENSOR_ACC           = 1,
    PC_SENSOR_GYRO          = 2,
    PC_SENSOR_MAG           = 3,
    PC_SENSOR_CONTROLLER    = 6,    /* controller IMU (raw int16), /dev/copro_ctrl */
    PC_SENSOR_TRACKER       = 7,    /* body tracker IMU (raw int16), /dev/copro_tracker */
    PC_SENSOR_TRACKER_INTEG = 8,    /* dropped by the stock AP driver */
    PC_SENSOR_TRACKER_EXPO  = 9,    /* dropped by the stock AP driver */
    PC_SENSOR_KEYBOARD      = 10,   /* keyboard IMU (raw int16) */
    PC_SENSOR_ALS           = 11,   /* ALS raw channels */
    PC_SENSOR_FLICKER       = 12,   /* flicker raw, several samples per event */
    PC_SENSOR_ALS_PROC      = 13,   /* processed ALS, /dev/copro_als only (4992-byte events) */
    PC_SENSOR_FLICKER_PROC  = 14,   /* processed flicker, /dev/copro_als only */
    PC_SENSOR_KEYBOARD_EXPO = 15,   /* dropped by the stock AP driver */
};

#define PC_SENSOR_DEV_HMD      "/dev/copro_sensor"
#define PC_SENSOR_DEV_TRACKER  "/dev/copro_tracker"
#define PC_SENSOR_DEV_CTRL     "/dev/copro_ctrl"
#define PC_SENSOR_SLOT_SIZE    152u   /* bytes copied into the mmap ring per event */

/* Sample rates are Q10 fixed point: Hz * 1024 (the stock service uses 1000 Hz for
 * acc / gyro / controller, 100 Hz for mag, 500 Hz for keyboard, 270 Hz for ALS / flicker). */
#define PC_SENSOR_HZ(hz)       ((uint64_t)(hz) << 10)

/* Sensor event as delivered in the ring. Common head: +0x08 type, +0x0c sample count
 * (flicker), +0x10 Vivian timestamp (ns), payload from +0x18. */
struct pc_sensor_event {
    int32_t  type;
    int64_t  timestamp_vivian;
    float    xyz[3];          /* types 1-3: acc / gyro / mag, passed through unchanged */
    uint64_t index;           /* sequence: types 1-3 u64 @0x30, 6 / 10 u8 @0x28, 7 u8 @0x1a */
    const uint8_t *raw;       /* points into the caller's slot copy */
    /* Fields below are only meaningful for the types named; 0 otherwise. */
    uint32_t count;           /* type 12: number of flicker samples in this event */
    float    temperature;     /* types 1, 2: 4th float (presumably degC); 6, 7: degC */
    uint8_t  source;          /* type 6: 1 = left, 2 = right; types 7, 10: device id */
    uint8_t  counter;         /* types 6, 10: sample counter @0x27 */
    uint8_t  flags;           /* types 6, 10: flag byte @0x29 (meaning unknown) */
    int16_t  raw_gyro[3];     /* types 6, 7, 10 */
    int16_t  raw_acc[3];      /* types 6, 7, 10 */
    float    gyro[3];         /* types 6, 7: rad/s, scaled the way the stock readers do */
    float    acc[3];          /* types 6, 7: m/s^2 */
    float    mag[3];          /* type 7: (raw - 32768) / 10.24 */
    int64_t  timestamp_dev;   /* types 6, 7, 10: second (device) timestamp, Vivian ns */
};

struct pc_als_raw {           /* type 11 */
    uint16_t again, atime, astep;   /* @0x18 / 0x1a / 0x1c (presumably the active settings) */
    float    value;                 /* @0x20 */
    uint64_t aux;                   /* @0x28 */
    uint16_t channel[13];           /* @0x30 */
    uint32_t status;                /* @0x4c */
};

struct pc_flicker_sample {    /* type 12, 10 bytes each from +0x18 */
    uint16_t raw, gain, ftime, rsv;
    uint8_t  status;
};

struct pc_sensor_ring;        /* opaque */

/* Open a copro_sensor device and mmap its ring. */
struct pc_sensor_ring *pc_sensor_open(const char *dev);
void pc_sensor_close(struct pc_sensor_ring *r);
/* Enable a sensor at rate (Q10 Hz, see PC_SENSOR_HZ; 0 disables). */
int  pc_sensor_config(struct pc_sensor_ring *r, enum pc_sensor_type type, uint64_t rate);
/* ALS (type 11) / flicker (type 12) need their analog settings in the same request. */
int  pc_sensor_config_als(struct pc_sensor_ring *r, uint64_t rate, uint16_t again, uint16_t atime,
                          uint16_t astep);
int  pc_sensor_config_flicker(struct pc_sensor_ring *r, uint64_t rate, uint16_t fgain, uint16_t ftime);
/* Fetch the next unread event. 1 = got one, 0 = none, < 0 = error.
 * slot must hold PC_SENSOR_SLOT_SIZE bytes; ev->raw points into it. */
int  pc_sensor_next(struct pc_sensor_ring *r, uint8_t *slot, struct pc_sensor_event *ev);
/* Number of events dropped because the reader fell behind. */
uint64_t pc_sensor_dropped(const struct pc_sensor_ring *r);

/* Parse a raw slot (exposed for tests). */
int pc_sensor_parse(const uint8_t *slot, size_t len, struct pc_sensor_event *ev);
/* Decode the payload of an ALS event / the i-th sample of a flicker event. 0 or -EINVAL. */
int pc_sensor_als_raw(const struct pc_sensor_event *ev, struct pc_als_raw *out);
int pc_sensor_flicker_sample(const struct pc_sensor_event *ev, unsigned i, struct pc_flicker_sample *out);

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
