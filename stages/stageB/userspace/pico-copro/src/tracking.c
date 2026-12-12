/*
 * tracking.c - client for Vivian's "brpc_tracking_svr" and SLAM pose decoding.
 *
 * Mirrors what libpxrproxyservice (SlamCoproProxyService) does for head tracking:
 *   connect A55/"brpc_tracking_svr" -> createDataChannel(0x9002, "SlamDataQueue", 0, 0x1000)
 *   -> START (0x0a) -> read SlamDataQueue (0x190-byte elements).
 */
#include "pico_copro.h"
#include "internal.h"

#include <errno.h>
#include <stdio.h>
#include <string.h>

#define TRK_CTRL_LEN        0x18u
#define TRK_CHAN_LEN        0x98u
#define TRK_CHAN_NAME_OFF   0x18u
#define TRK_CHAN_NAME_LEN   33u
#define TRK_CHAN_ID_OFF     0x58u
#define TRK_PROP_LEN        0xd0u
#define TRK_PROP_KEY_OFF    0x18u
#define TRK_PROP_VAL_OFF    0x74u
#define TRK_PROP_STR_MAX    91u
#define TRK_PARAM_LEN       0x98u
#define TRK_PARAM_KEY_OFF   0x18u
#define TRK_PARAM_VAL_OFF   0x58u
#define TRK_PARAM_STR_MAX   63u
#define TRK_DEFAULT_TIMEOUT 10000

const struct pc_data_channel pc_data_channels[] = {
    { "SlamDataQueue",       0x9002, 0x1000, "head_data" },
    { "ConDataQueue",        0x9201, 0x1003, "controller_result_data" },
    { "HandDataQueue",       0x9101, 0x1004, "hand_data" },
    { "TrackerDataQueue",    0x9301, 0x1005, "tracker_data" },
    { "TrackerBonesQueue",   0x9302, 0x1007, "bones_data" },
    { "SlamPointCloudQueue", 0x9004, 0x1008, "head_point_cloud" },
    { "EyeDataQueue",        0x9401, 0x1009, "eyetracking_alg_data" },
    { "EppDataQueue",        0x9402, 0x100a, "et_epp_data" },
    { "HeadMarkerDataQueue", 0x9005, 0x100b, "head_marker_data" },
    { "SlamLuxData",         0x9006, 0x100c, "head_ludata" },
    { "KeyboardDataQueue",   0x9501, 0x100c, "keyboard_data" },
};
const size_t pc_data_channel_count = sizeof pc_data_channels / sizeof pc_data_channels[0];

const struct pc_data_channel *pc_data_channel_find(const char *queue)
{
    for (size_t i = 0; queue && i < pc_data_channel_count; i++)
        if (strcmp(pc_data_channels[i].queue, queue) == 0)
            return &pc_data_channels[i];
    return NULL;
}

/* ---------------- connection ---------------- */

int pc_tracking_open(struct pc_tracking *t, uint32_t algo_id, int timeout_ms)
{
    if (!t)
        return -EINVAL;
    memset(t, 0, sizeof *t);
    t->algo_id = algo_id;
    struct literpc_session_config cfg = {
        .timeout_ms = timeout_ms > 0 ? (uint32_t)timeout_ms : TRK_DEFAULT_TIMEOUT,
        .use_timeout = 1,
    };
    t->rpc = literpc_connect_server(LITERPC_DOMAIN_A55, PC_TRACKING_SERVER, 0, &cfg);
    return t->rpc ? 0 : -errno;
}

void pc_tracking_close(struct pc_tracking *t)
{
    if (t && t->rpc) {
        literpc_disconnect_server(t->rpc);
        t->rpc = NULL;
    }
}

static int trk_call_raw(struct pc_tracking *t, void *req, uint32_t len,
                        struct pc_rpc_reply *reply, void *payload, uint32_t cap,
                        uint32_t *got)
{
    uint8_t rsp[256] = {0};
    struct literpc_invoke_params p = { .in = req, .in_len = len, .out = rsp, .out_len = sizeof rsp };
    int r = literpc_send_timeout(t->rpc, &p, TRK_DEFAULT_TIMEOUT);
    if (r < 0)
        return r;
    r = pc_rpc_head_check(rsp, p.out_len);
    if (r < 0 || p.out_len < sizeof(struct pc_rpc_reply))
        return r < 0 ? r : -EPROTO;
    struct pc_rpc_reply rp;
    rp.head.magic = pc_get_le32(rsp + 0);
    rp.head.total_len = pc_get_le32(rsp + 4);
    rp.head.id = pc_get_le32(rsp + 8);
    rp.head.cmd = pc_get_le32(rsp + 12);
    rp.ret = pc_get_le32(rsp + 16);
    rp.op_res = (int32_t)pc_get_le32(rsp + 20);
    t->last_ret = (int)rp.ret;
    t->last_op_res = rp.op_res;
    if (reply)
        *reply = rp;
    /* Anything after the 24-byte reply head, for services that answer with a
     * structure (the simulation clock of the QEMU model, for one). */
    if (payload && cap) {
        uint32_t n = p.out_len > 24 ? p.out_len - 24 : 0;

        if (n > cap)
            n = cap;
        memcpy(payload, rsp + 24, n);
        if (got)
            *got = n;
    } else if (got) {
        *got = 0;
    }
    return 0;
}

static int trk_call(struct pc_tracking *t, void *req, uint32_t len, struct pc_rpc_reply *reply)
{
    return trk_call_raw(t, req, len, reply, NULL, 0, NULL);
}

int pc_tracking_cmd(struct pc_tracking *t, uint32_t cmd, uint32_t arg0, uint32_t arg1,
                    struct pc_rpc_reply *reply)
{
    return pc_tracking_cmd_raw(t, cmd, arg0, arg1, reply, NULL, 0, NULL);
}

int pc_tracking_cmd_raw(struct pc_tracking *t, uint32_t cmd, uint32_t arg0, uint32_t arg1,
                        struct pc_rpc_reply *reply, void *payload, uint32_t cap,
                        uint32_t *got)
{
    if (!t || !t->rpc)
        return -EINVAL;
    uint8_t req[TRK_CTRL_LEN] = {0};
    pc_rpc_head_fill(req, TRK_CTRL_LEN, t->algo_id, cmd);
    pc_put_le32(req + 0x10, arg0);
    pc_put_le32(req + 0x14, arg1);
    return trk_call_raw(t, req, sizeof req, reply, payload, cap, got);
}

int pc_tracking_create_channel(struct pc_tracking *t, const struct pc_data_channel *ch)
{
    if (!t || !t->rpc || !ch)
        return -EINVAL;
    if (strlen(ch->queue) >= TRK_CHAN_NAME_LEN - 1)
        return -ENAMETOOLONG;
    uint8_t req[TRK_CHAN_LEN] = {0};
    pc_rpc_head_fill(req, TRK_CHAN_LEN, t->algo_id, PC_TRK_CMD_CREATE_DATA_CHAN);
    pc_put_le32(req + 0x10, ch->type);
    pc_put_le32(req + 0x14, 0);
    memcpy(req + TRK_CHAN_NAME_OFF, ch->queue, strlen(ch->queue));
    pc_put_le32(req + TRK_CHAN_ID_OFF, ch->channel);
    return trk_call(t, req, sizeof req, NULL);
}

static int kv_call(struct pc_tracking *t, uint32_t cmd, uint32_t len, uint32_t koff, uint32_t voff,
                   uint32_t max, const char *key, const char *value)
{
    if (!t || !t->rpc || !key || !value)
        return -EINVAL;
    if (strlen(key) > max || strlen(value) > max)
        return -E2BIG;
    uint8_t req[TRK_PROP_LEN] = {0};
    pc_rpc_head_fill(req, len, t->algo_id, cmd);
    memcpy(req + koff, key, strlen(key));
    memcpy(req + voff, value, strlen(value));
    return trk_call(t, req, len, NULL);
}

int pc_tracking_set_property(struct pc_tracking *t, const char *key, const char *value)
{
    return kv_call(t, PC_TRK_CMD_SET_PROPERTY, TRK_PROP_LEN, TRK_PROP_KEY_OFF, TRK_PROP_VAL_OFF,
                   TRK_PROP_STR_MAX, key, value);
}

int pc_tracking_set_algo_params(struct pc_tracking *t, const char *key, const char *value)
{
    return kv_call(t, PC_TRK_CMD_SET_ALGO_PARAMS, TRK_PARAM_LEN, TRK_PARAM_KEY_OFF,
                   TRK_PARAM_VAL_OFF, TRK_PARAM_STR_MAX, key, value);
}

const char *const pc_head_tracking_queues[4] = {
    "SlamDataQueue", "SlamLuxData", "HeadMarkerDataQueue", "SlamPointCloudQueue",
};

int pc_tracking_start_head_ex(struct pc_tracking *t, uint32_t mode, uint32_t travel_mode)
{
    int r = pc_tracking_set_property(t, "ro.pxr.externalfunc", "0");
    if (r < 0)
        return r;
    for (size_t i = 0; i < 4; i++) {
        r = pc_tracking_create_channel(t, pc_data_channel_find(pc_head_tracking_queues[i]));
        if (r < 0)
            return r;
    }
    return pc_tracking_cmd(t, PC_TRK_CMD_START, mode, travel_mode, NULL);
}

int pc_tracking_start_head(struct pc_tracking *t)
{
    return pc_tracking_start_head_ex(t, PC_TRK_MODE_DEFAULT, 0);
}

int pc_tracking_stop(struct pc_tracking *t)
{
    return pc_tracking_cmd(t, PC_TRK_CMD_STOP, 0, 0, NULL);
}

/* ---------------- pose decoding ---------------- */

_Static_assert(sizeof(struct pc_six_dof_raw) == PC_SIX_DOF_SIZE, "six_dof size");
_Static_assert(sizeof(struct pc_algo_result_raw) == PC_ALGO_RESULT_SIZE, "algo_result size");

static int g_basis = PC_BASIS_APP;

void pc_slam_set_basis(enum pc_basis b)
{
    g_basis = b;
}

int pc_slam_parse(const void *elem, size_t len, struct pc_pose *out)
{
    if (!elem || !out || len < PC_SLAM_ELEM_SIZE)
        return -EINVAL;
    const uint8_t *p = (const uint8_t *)elem + PC_SLAM_HDR_SIZE;   /* algo_result_t.pose */
    memset(out, 0, sizeof *out);
    out->timestamp_vivian = (int64_t)pc_get_le64(p + 0x00);
    double px = pc_get_f64(p + 0x08), py = pc_get_f64(p + 0x10), pz = pc_get_f64(p + 0x18);
    double w = pc_get_f64(p + 0x20), x = pc_get_f64(p + 0x28);
    double y = pc_get_f64(p + 0x30), z = pc_get_f64(p + 0x38);
    if (g_basis == PC_BASIS_APP) {     /* vendor getPredictResult basis change */
        double t1 = px; px = -py; py = t1;
        double t2 = x; x = -y; y = t2;
    }
    out->position[0] = px;
    out->position[1] = py;
    out->position[2] = pz;
    out->orientation[0] = x;    /* OpenXR order x y z w */
    out->orientation[1] = y;
    out->orientation[2] = z;
    out->orientation[3] = w;
    out->status = p[0x40];
    out->confidence = p[0x41];
    out->error_type = pc_get_le32(p + 0x44);
    out->plane_height = pc_get_f64(p + 0x48);
    out->plane_status = p[0x50];
    out->relocation = p[0x51];
    if (pc_time_has_offset())
        out->timestamp_host = pc_time_vivian_to_host(out->timestamp_vivian);
    return 0;
}

int pc_slam_reader_open(struct pc_slam_reader *r)
{
    if (!r)
        return -EINVAL;
    memset(r, 0, sizeof *r);
    r->lq = lq_open("SlamDataQueue");
    if (!r->lq)
        return -errno;
    struct lq_info info;
    lq_getinfo(r->lq, &info);
    if (info.e_sz != PC_SLAM_ELEM_SIZE) {
        pc_log("slam: unexpected element size %u (expected %u)", info.e_sz, PC_SLAM_ELEM_SIZE);
        lq_close(r->lq);
        r->lq = NULL;
        return -EPROTO;
    }
    return 0;
}

int pc_slam_reader_latest(struct pc_slam_reader *r, struct pc_pose *out)
{
    if (!r || !r->lq)
        return -EINVAL;
    int n = lq_read_latest(r->lq, r->buf);
    if (n <= 0)
        return n;
    int e = pc_slam_parse(r->buf, sizeof r->buf, out);
    return e < 0 ? e : 1;
}

void pc_slam_reader_close(struct pc_slam_reader *r)
{
    if (r && r->lq) {
        lq_close(r->lq);
        r->lq = NULL;
    }
}
