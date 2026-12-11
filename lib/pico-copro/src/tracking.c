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
#include <stdlib.h>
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

int pc_service_open(struct pc_tracking *t, const char *server, uint32_t algo_id, int timeout_ms)
{
    if (!t || !server)
        return -EINVAL;
    memset(t, 0, sizeof *t);
    t->algo_id = algo_id;
    struct literpc_session_config cfg = {
        .timeout_ms = timeout_ms > 0 ? (uint32_t)timeout_ms : TRK_DEFAULT_TIMEOUT,
        .use_timeout = 1,
    };
    t->rpc = literpc_connect_server(LITERPC_DOMAIN_A55, server, 0, &cfg);
    return t->rpc ? 0 : -errno;
}

int pc_tracking_open(struct pc_tracking *t, uint32_t algo_id, int timeout_ms)
{
    return pc_service_open(t, PC_TRACKING_SERVER, algo_id, timeout_ms);
}

void pc_tracking_close(struct pc_tracking *t)
{
    if (t && t->rpc) {
        literpc_disconnect_server(t->rpc);
        t->rpc = NULL;
    }
}

static pc_test_transport_fn g_test_transport;

void pc_service_set_test_transport(pc_test_transport_fn fn)
{
    g_test_transport = fn;
}

/* Send req, receive into rsp (at least 24 bytes); *rsp_len = bytes received. */
static int trk_call_buf(struct pc_tracking *t, void *req, uint32_t len, uint8_t *rsp, uint32_t rsp_cap,
                        uint32_t *rsp_len, struct pc_rpc_reply *reply)
{
    struct literpc_invoke_params p = { .in = req, .in_len = len, .out = rsp, .out_len = rsp_cap };
    int r = g_test_transport ? g_test_transport(req, len, rsp, &p.out_len)
                             : literpc_send_timeout(t->rpc, &p, TRK_DEFAULT_TIMEOUT);
    if (r < 0)
        return r;
    if (rsp_len)
        *rsp_len = p.out_len;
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
    return 0;
}

static int trk_call(struct pc_tracking *t, void *req, uint32_t len, struct pc_rpc_reply *reply)
{
    uint8_t rsp[64] = {0};
    return trk_call_buf(t, req, len, rsp, sizeof rsp, NULL, reply);
}

int pc_service_call(struct pc_tracking *t, uint32_t cmd, uint32_t arg0, uint32_t arg1,
                    const void *payload, size_t payload_len, void *rsp, size_t rsp_cap, size_t *rsp_len)
{
    if (!t || !t->rpc || (payload_len && !payload) || payload_len > PC_SVC_PAYLOAD_MAX)
        return -EINVAL;
    uint8_t req[TRK_CTRL_LEN + PC_SVC_PAYLOAD_MAX] = {0};
    uint8_t small[64] = {0};
    const uint32_t len = TRK_CTRL_LEN + (uint32_t)payload_len;
    pc_rpc_head_fill(req, len, t->algo_id, cmd);
    pc_put_le32(req + 0x10, arg0);
    pc_put_le32(req + 0x14, arg1);
    if (payload_len)
        memcpy(req + TRK_CTRL_LEN, payload, payload_len);
    uint8_t *out = rsp && rsp_cap >= sizeof(struct pc_rpc_reply) ? rsp : small;
    uint32_t cap = out == small ? (uint32_t)sizeof small : (uint32_t)rsp_cap, got = 0;
    int r = trk_call_buf(t, req, len, out, cap, &got, NULL);
    if (rsp_len)
        *rsp_len = r < 0 ? 0 : got;
    return r;
}

int pc_service_start(struct pc_tracking *t, const char *const *queues, size_t n, uint32_t arg0,
                     uint32_t arg1)
{
    for (size_t i = 0; i < n; i++) {
        const struct pc_data_channel *ch = pc_data_channel_find(queues[i]);
        if (!ch)
            return -ENOENT;
        int r = pc_tracking_create_channel(t, ch);
        if (r < 0)
            return r;
    }
    return pc_tracking_cmd(t, PC_TRK_CMD_START, arg0, arg1, NULL);
}

int pc_tracking_cmd(struct pc_tracking *t, uint32_t cmd, uint32_t arg0, uint32_t arg1,
                    struct pc_rpc_reply *reply)
{
    if (!t || !t->rpc)
        return -EINVAL;
    uint8_t req[TRK_CTRL_LEN] = {0};
    pc_rpc_head_fill(req, TRK_CTRL_LEN, t->algo_id, cmd);
    pc_put_le32(req + 0x10, arg0);
    pc_put_le32(req + 0x14, arg1);
    return trk_call(t, req, sizeof req, reply);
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

int pc_six_dof_parse(const void *six_dof, size_t len, struct pc_pose *out)
{
    if (!six_dof || !out || len < PC_SIX_DOF_SIZE)
        return -EINVAL;
    const uint8_t *p = six_dof;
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

int pc_slam_parse(const void *elem, size_t len, struct pc_pose *out)
{
    if (!elem || !out || len < PC_SLAM_ELEM_SIZE)
        return -EINVAL;
    return pc_six_dof_parse((const uint8_t *)elem + PC_SLAM_HDR_SIZE, PC_SIX_DOF_SIZE, out);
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
    /* The element is 0x190 bytes; the queue slot may be larger (liblq rounds slots up to a
     * multiple of 64 on the Vivian side), so anything at least that big is accepted. */
    if (info.e_sz < PC_SLAM_ELEM_SIZE) {
        pc_log("slam: unexpected element size %u (expected >= %u)", info.e_sz, PC_SLAM_ELEM_SIZE);
        lq_close(r->lq);
        r->lq = NULL;
        return -EPROTO;
    }
    if (info.e_sz > PC_SLAM_ELEM_SIZE) {
        r->big = calloc(1, info.e_sz);
        if (!r->big) {
            lq_close(r->lq);
            r->lq = NULL;
            return -ENOMEM;
        }
    }
    return 0;
}

int pc_slam_reader_latest(struct pc_slam_reader *r, struct pc_pose *out)
{
    if (!r || !r->lq)
        return -EINVAL;
    int n = lq_read_latest(r->lq, r->big ? r->big : (void *)r->buf);
    if (n <= 0)
        return n;
    if (r->big)
        memcpy(r->buf, r->big, sizeof r->buf);
    int e = pc_slam_parse(r->buf, sizeof r->buf, out);
    return e < 0 ? e : 1;
}

void pc_slam_reader_close(struct pc_slam_reader *r)
{
    if (r && r->lq) {
        lq_close(r->lq);
        r->lq = NULL;
    }
    if (r) {
        free(r->big);
        r->big = NULL;
    }
}

/* ---------------- generic queue reader ---------------- */

int pc_queue_reader_open(struct pc_queue_reader *r, const char *queue, uint32_t min_e_sz)
{
    if (!r || !queue)
        return -EINVAL;
    memset(r, 0, sizeof *r);
    r->lq = lq_open(queue);
    if (!r->lq)
        return -errno;
    struct lq_info info;
    lq_getinfo(r->lq, &info);
    r->e_sz = info.e_sz;
    r->buf = info.e_sz >= min_e_sz ? calloc(1, info.e_sz) : NULL;
    if (!r->buf) {
        int e = info.e_sz >= min_e_sz ? -ENOMEM : -EPROTO;
        if (e == -EPROTO)
            pc_log("%s: element size %u, expected >= %u", queue, info.e_sz, min_e_sz);
        lq_close(r->lq);
        r->lq = NULL;
        return e;
    }
    return 0;
}

int pc_queue_reader_latest(struct pc_queue_reader *r)
{
    if (!r || !r->lq)
        return -EINVAL;
    return lq_read_latest(r->lq, r->buf);
}

int pc_queue_reader_next(struct pc_queue_reader *r)
{
    if (!r || !r->lq)
        return -EINVAL;
    return lq_read(r->lq, r->buf, 1);
}

void pc_queue_reader_close(struct pc_queue_reader *r)
{
    if (!r)
        return;
    if (r->lq)
        lq_close(r->lq);
    free(r->buf);
    r->lq = NULL;
    r->buf = NULL;
}
