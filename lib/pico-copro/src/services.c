/*
 * services.c - clients for the non-head tracking services on Vivian: controller, hand,
 * body tracker ("swift"), eye and keyboard.
 *
 * Each vendor proxy (libpxrproxyservice) is a LiteRPC connection with its own algo id:
 *   controller 0x00200003, hand 0x00200004, tracker 0x00200006, keyboard 0x0020000a on
 *   "brpc_tracking_svr"; eye 0x00200007 on "brpc_eye_tracking_svr".
 * Commands use the common 16-byte head, two argument words at +0x10 / +0x14 and a payload
 * from +0x18. Results arrive in LiteQueues whose elements start with a 0x20-byte head.
 * See pico_copro.h for which parts were read from the binaries and which are inferred.
 */
#include "pico_copro.h"
#include "internal.h"

#include <errno.h>
#include <string.h>

static int call0(struct pc_tracking *t, uint32_t cmd, uint32_t a0, uint32_t a1, const void *payload,
                 size_t len)
{
    return pc_service_call(t, cmd, a0, a1, payload, len, NULL, 0, NULL);
}

int pc_elem_head_parse(const void *elem, size_t len, struct pc_elem_head *out)
{
    if (!elem || !out || len < PC_ELEM_HDR_SIZE)
        return -EINVAL;
    out->timestamp_vivian = (int64_t)pc_get_le64(elem);
    out->timestamp_ap = (int64_t)pc_get_le64((const uint8_t *)elem + 8);
    return 0;
}

static void get_posef(const uint8_t *p, struct pc_posef *out)
{
    for (int i = 0; i < 4; i++)
        out->rot[i] = pc_get_f32(p + 4 * i);
    for (int i = 0; i < 3; i++)
        out->pos[i] = pc_get_f32(p + 16 + 4 * i);
}

static void get_f32v(const uint8_t *p, float *out, int n)
{
    for (int i = 0; i < n; i++)
        out[i] = pc_get_f32(p + 4 * i);
}

/* ---------------- controller ---------------- */

int pc_ctrl_set_ai_module_state(struct pc_tracking *t, int on)
{
    return call0(t, on > 0 ? PC_CTRL_CMD_AI_MODULE_ON : PC_CTRL_CMD_AI_MODULE_OFF, 0, 0, NULL, 0);
}

int pc_ctrl_send_connect(struct pc_tracking *t, const void *spi_event_connect)
{
    return call0(t, PC_CTRL_CMD_CONNECT, 0, 0, spi_event_connect, PC_CTRL_CONNECT_SIZE);   /* 0x44 */
}

int pc_ctrl_send_disconnect(struct pc_tracking *t, uint32_t controller_type)
{
    uint8_t p[4];
    pc_put_le32(p, controller_type);
    return call0(t, PC_CTRL_CMD_DISCONNECT, 0, 0, p, sizeof p);                           /* 0x1c */
}

int pc_ctrl_send_still(struct pc_tracking *t, uint32_t controller_type, int still)
{
    uint8_t p[8];
    pc_put_le32(p, controller_type);
    pc_put_le32(p + 4, (uint32_t)still);
    return call0(t, still ? PC_CTRL_CMD_STILL : PC_CTRL_CMD_NOT_STILL, 0, 0, p, sizeof p); /* 0x20 */
}

int pc_ctrl_send_calibration(struct pc_tracking *t, const void *calib_state)
{
    return call0(t, PC_CTRL_CMD_EVENT, 0, 0, calib_state, PC_CTRL_CALIB_SIZE);            /* 0x2bc */
}

int pc_ctrl_send_alg_info(struct pc_tracking *t, uint32_t controller_type, const void *alg_info)
{
    if (!alg_info)
        return -EINVAL;
    uint8_t p[8 + PC_CTRL_ALG_INFO_SIZE];
    pc_put_le32(p, 1);                          /* sub-type: station alg info */
    pc_put_le32(p + 4, controller_type);
    memcpy(p + 8, alg_info, PC_CTRL_ALG_INFO_SIZE);
    return call0(t, PC_CTRL_CMD_EVENT, 0, 0, p, sizeof p);                                /* 0xec */
}

int pc_ctrl_start(struct pc_tracking *t)
{
    static const char *const q[] = { "ConDataQueue" };
    return pc_service_start(t, q, 1, 0, 0);
}

int pc_controller_parse(const void *elem, size_t len, struct pc_controller_data *out)
{
    if (!elem || !out || len < PC_CON_ELEM_MIN)
        return -EINVAL;
    const uint8_t *e = elem;
    memset(out, 0, sizeof *out);
    pc_elem_head_parse(e, len, &out->head);
    for (int i = 0; i < 2; i++) {
        out->result[i] = e + PC_ELEM_HDR_SIZE + (size_t)i * PC_ALGO_RESULT_SIZE;
        pc_six_dof_parse(out->result[i], PC_SIX_DOF_SIZE, &out->pose[i]);
        out->reserved0[i] = out->result[i][0x52];
    }
    return 0;
}

/* ---------------- keyboard ---------------- */

int pc_keyboard_set_cal_data(struct pc_tracking *t, const char *name, const void *data, size_t len)
{
    if (!name || strlen(name) > 15 || len > PC_KBD_CAL_DATA_MAX || (len && !data))
        return -EINVAL;
    uint8_t p[17 + PC_KBD_CAL_DATA_MAX] = {0};  /* +0x18 name[16], +0x28 = 0, data from +0x29 */
    memcpy(p, name, strlen(name));
    if (len)
        memcpy(p + 17, data, len);
    return call0(t, PC_KBD_CMD_SET_CAL_DATA, (uint32_t)(len / 4), 0, p, 17 + len);        /* 0x29 + len */
}

int pc_keyboard_start(struct pc_tracking *t)
{
    static const char *const q[] = { "KeyboardDataQueue" };
    return pc_service_start(t, q, 1, 0, 0);
}

/* ---------------- hand ---------------- */

int pc_hand_set_dofae(struct pc_tracking *t, int start)
{
    return call0(t, start ? PC_HAND_CMD_DOFAE_START : PC_HAND_CMD_DOFAE_STOP, 0, 0, NULL, 0);
}

int pc_hand_start(struct pc_tracking *t)
{
    static const char *const q[] = { "HandDataQueue" };
    int r = pc_service_start(t, q, 1, 0, 0);
    return r < 0 ? r : pc_hand_set_dofae(t, 1);
}

int pc_hand_parse_cal_status(const void *msg, size_t len, uint32_t *status)
{
    if (!msg || !status || len < 0x14 || pc_rpc_head_check(msg, (uint32_t)len) < 0 ||
        pc_get_le32((const uint8_t *)msg + 0xc) != PC_HAND_CB_CAL_STATUS)
        return -EINVAL;
    *status = pc_get_le32((const uint8_t *)msg + 0x10);
    return 0;
}

int pc_hand_parse(const void *elem, size_t len, struct pc_hand_state *out)
{
    if (!elem || !out || len < PC_HAND_ELEM_MIN)
        return -EINVAL;
    const uint8_t *e = elem, *h = e + PC_ELEM_HDR_SIZE;
    memset(out, 0, sizeof *out);
    pc_elem_head_parse(e, len, &out->head);
    out->flags = (uint16_t)(h[0] | h[1] << 8);
    out->tracked = out->flags & 1;
    out->clicked = (out->flags >> 1) & 1;
    out->system_gesture = (out->flags >> 6) & 1;
    out->fist = (out->flags >> 12) & 1;
    out->release = (out->flags >> 13) & 1;
    out->click_strength = pc_get_f32(h + 0x458);
    out->confidence = pc_get_le32(h + 0x47c);
    out->sample_ts = (int64_t)pc_get_le64(h + 0x4a0);
    out->output_ts = (int64_t)pc_get_le64(h + 0x4a8);
    out->type = pc_get_le32(h + 0x4b4);
    get_posef(h + 0xb30, &out->aim);
    get_posef(h + 0xb84, &out->grip);
    get_posef(h + 0x010, &out->root);
    for (int i = 0; i < PC_HAND_JOINT_COUNT; i++) {
        get_posef(h + 0x038 + 0x28 * (size_t)i, &out->joint[i]);
        memcpy(out->joint_extra[i], h + 0x038 + 0x28 * (size_t)i + 0x1c, 12);
    }
    get_posef(h + 0x45c, &out->pointer);
    out->hand_scale = pc_get_f32(h + 0x478);
    return 0;
}

/* ---------------- body tracker ---------------- */

int pc_tracker_set_cal_state(struct pc_tracking *t, uint32_t option, uint32_t state)
{
    return call0(t, PC_TRACKER_CMD_SET_CAL_STATE, option, state, NULL, 0);                /* 0x18 */
}

int pc_tracker_set_mode(struct pc_tracking *t, uint32_t tracker_mode, uint32_t app_mode,
                        uint32_t pelvis_mode, const char *sn)
{
    if (sn && strlen(sn) >= PC_TRACKER_SN_LEN)
        return -EINVAL;
    uint8_t p[0x4c] = {0};                      /* TrakerModeData */
    pc_put_le32(p + 0, tracker_mode);
    pc_put_le32(p + 4, app_mode);
    pc_put_le32(p + 8, pelvis_mode);
    if (sn)
        memcpy(p + 0xc, sn, strlen(sn));
    return call0(t, PC_TRACKER_CMD_SET_MODE, 0, 0, p, sizeof p);                          /* 0x64 */
}

int pc_tracker_set_cal_data(struct pc_tracking *t, const char *name, const void *data, size_t len)
{
    if (!name || strlen(name) >= PC_TRACKER_SN_LEN || len > PC_TRACKER_CAL_DATA_MAX || (len && !data))
        return -EINVAL;
    uint8_t p[PC_TRACKER_SN_LEN + PC_TRACKER_CAL_DATA_MAX] = {0};
    memcpy(p, name, strlen(name));
    if (len)
        memcpy(p + PC_TRACKER_SN_LEN, data, len);
    return call0(t, PC_TRACKER_CMD_SET_CAL_DATA, (uint32_t)(len / 4), 0, p, PC_TRACKER_SN_LEN + len);
}

int pc_tracker_set_connected(struct pc_tracking *t, int connected, uint32_t id, const char *sn)
{
    if (sn && strlen(sn) >= PC_TRACKER_SN_LEN)
        return -EINVAL;
    uint8_t p[PC_TRACKER_SN_LEN] = {0};
    if (sn)
        memcpy(p, sn, strlen(sn));
    return call0(t, connected ? PC_TRACKER_CMD_CONNECT : PC_TRACKER_CMD_DISCONNECT, id, 0, p,
                 sizeof p);                                                               /* 0x58 */
}

int pc_tracker_start(struct pc_tracking *t)
{
    static const char *const q[] = { "TrackerDataQueue", "TrackerBonesQueue" };
    return pc_service_start(t, q, 2, 0, 0);
}

int pc_tracker_parse(const void *elem, size_t len, struct pc_tracker_data *out)
{
    if (!elem || !out || len < PC_TRACKER_ELEM_MIN)
        return -EINVAL;
    const uint8_t *e = elem, *r = e + PC_ELEM_HDR_SIZE;
    memset(out, 0, sizeof *out);
    pc_elem_head_parse(e, len, &out->head);
    pc_six_dof_parse(r, PC_SIX_DOF_SIZE, &out->pose);
    memcpy(out->sn, r + 0x140, 24);
    out->b158 = r[0x158];
    out->b159 = r[0x159];
    out->raw = r;
    return 0;
}

int pc_bones_parse(const void *elem, size_t len, struct pc_bones_data *out)
{
    if (!elem || !out || len < PC_BONES_ELEM_MIN)
        return -EINVAL;
    const uint8_t *e = elem;
    memset(out, 0, sizeof *out);
    pc_elem_head_parse(e, len, &out->head);
    for (int i = 0; i < PC_BONES_COUNT; i++) {
        out->entry[i] = e + PC_ELEM_HDR_SIZE + (size_t)i * PC_BONES_ENTRY_SIZE;
        out->timestamp[i] = (int64_t)pc_get_le64(out->entry[i]);
    }
    return 0;
}

int pc_tracker_parse_calib_result(const void *msg, size_t len, struct pc_tracker_calib_result *out)
{
    const uint8_t *m = msg;
    if (!m || !out || len < 0x18 || pc_rpc_head_check(m, (uint32_t)len) < 0 ||
        pc_get_le32(m + 0xc) != PC_TRACKER_CB_CALIB_RESULT)
        return -EINVAL;
    memset(out, 0, sizeof *out);
    out->error = pc_get_le32(m + 0x10);
    out->count = pc_get_le32(m + 0x14);
    if (out->count > PC_TRACKER_CALIB_MAX || len < 0x18 + (size_t)out->count * 0x44)
        return -EPROTO;
    for (uint32_t i = 0; i < out->count; i++) {
        const uint8_t *it = m + 0x18 + (size_t)i * 0x44;
        out->item[i].role = pc_get_le32(it);
        memcpy(out->item[i].sn, it + 4, PC_TRACKER_SN_LEN);
    }
    return 0;
}

/* ---------------- eye ---------------- */

int pc_eye_start(struct pc_tracking *t, uint32_t mode, uint32_t timeout_ms)
{
    static const char *const q[] = { "EyeDataQueue", "EppDataQueue" };
    return pc_service_start(t, q, 2, mode, timeout_ms);
}

int pc_eye_stop(struct pc_tracking *t, uint32_t mode, uint32_t by_sleep)
{
    return pc_tracking_cmd(t, PC_TRK_CMD_STOP, mode, by_sleep, NULL);
}

int pc_eye_get_lens_info(struct pc_tracking *t, uint8_t *out)
{
    if (!out)
        return -EINVAL;
    uint8_t rsp[0x3c0] = {0};
    size_t got = 0;
    int r = pc_service_call(t, PC_TRK_CMD_SET_COMMON_DATA, PC_EYE_COMMON_KEY_LENS, 0, NULL, 0, rsp,
                            sizeof rsp, &got);
    if (r < 0)
        return r;
    if (got < 0x18 + PC_EYE_LENS_INFO_SIZE)
        return -EPROTO;
    memcpy(out, rsp + 0x18, PC_EYE_LENS_INFO_SIZE);
    return (int)pc_get_le32(rsp + 0xc) < 0 ? -EIO : (int)pc_get_le32(rsp + 0xc);
}

int pc_eye_set_eval_param(struct pc_tracking *t, uint32_t first, const void *data, size_t len)
{
    if (len > 0x3c0 - 0x18 || (len && !data))
        return -EINVAL;
    return call0(t, PC_EYE_CMD_SET_EVAL_PARAM, first, (uint32_t)(len / 4), data, len);
}

int pc_eye_parse(const void *elem, size_t len, struct pc_eye_result *out)
{
    if (!elem || !out || len < PC_EYE_ELEM_MIN)
        return -EINVAL;
    const uint8_t *e = elem, *r = e + PC_ELEM_HDR_SIZE;
    memset(out, 0, sizeof *out);
    pc_elem_head_parse(e, len, &out->head);
    out->timestamp = (int64_t)pc_get_le64(r);
    out->result_type = r[0x008];
    out->blink_status = r[0x20c];
    out->eye_position_valid = r[0x20d];
    get_f32v(r + 0x210, out->eye_position, 3);
    out->gaze_direction_valid = r[0x21c];
    get_f32v(r + 0x220, out->gaze_direction, 3);
    out->convergence_valid = r[0x22c];
    out->convergence_distance = pc_get_f32(r + 0x230);
    out->ipd_measured_valid = r[0x234];
    out->ipd_measured = pc_get_f32(r + 0x238);
    out->eye_movement_type = r[0x260];
    out->ipd_status = r[0x269];
    out->eye_detect_result = r[0x360];
    out->glass_type = r[0x361];
    out->ipd_offset_valid = r[0x368];
    out->ipd_offset = pc_get_f32(r + 0x36c);
    out->ipd_valid = r[0x370];
    out->ipd = pc_get_f32(r + 0x374);
    return 0;
}

int pc_epp_parse(const void *elem, size_t len, struct pc_epp_result *out)
{
    if (!elem || !out || len < PC_EPP_ELEM_MIN)
        return -EINVAL;
    const uint8_t *e = elem, *r = e + PC_ELEM_HDR_SIZE;
    memset(out, 0, sizeof *out);
    pc_elem_head_parse(e, len, &out->head);
    out->timestamp = (int64_t)pc_get_le64(r);
    for (int i = 0; i < 2; i++) {
        const uint8_t *y = r + 0x08 + 0x48 * (size_t)i;
        out->eye[i].position_valid = y[0x00];
        get_f32v(y + 0x04, out->eye[i].position, 3);
        out->eye[i].confidence_valid = y[0x10];
        out->eye[i].confidence = pc_get_f32(y + 0x14);
        out->eye[i].forward_valid = y[0x18];
        get_f32v(y + 0x1c, out->eye[i].forward_position, 3);
    }
    return 0;
}
