/* test_host.c - device-independent tests for pico-copro (run on any POSIX host). */
#include "pico_copro.h"
#include "../src/internal.h"

#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int failures, checks;
#define CHECK(c) do { checks++; if (!(c)) { failures++; fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); } } while (0)

static void put64(uint8_t *p, uint64_t v) { pc_put_le32(p, (uint32_t)v); pc_put_le32(p + 4, (uint32_t)(v >> 32)); }
static void putf64(uint8_t *p, double d) { uint64_t u; memcpy(&u, &d, 8); put64(p, u); }
static void putf32(uint8_t *p, float f) { uint32_t u; memcpy(&u, &f, 4); pc_put_le32(p, u); }

static void test_rpc_head(void)
{
    uint8_t b[24] = {0};
    pc_rpc_head_fill(b, 24, PC_ALGO_HEAD_TRACKING, PC_TRK_CMD_START);
    CHECK(pc_get_le32(b) == 0x1234abcd);
    CHECK(pc_get_le32(b + 4) == 24);
    CHECK(pc_get_le32(b + 8) == 0x00200002);
    CHECK(pc_get_le32(b + 12) == 0x0a);
    CHECK(pc_rpc_head_check(b, 24) == 0);
    CHECK(pc_rpc_head_check(b, 20) != 0);   /* total_len > buffer */
    b[0] ^= 1;
    CHECK(pc_rpc_head_check(b, 24) != 0);
}

static void test_lrpc_pack(void)
{
    uint8_t b[64];
    const char msg[] = "brpc_tracking_svr";
    pc_lrpc_pack(b, 0x406, 0x7e, msg, sizeof msg);
    CHECK(pc_get_le32(b) == 0);
    CHECK(pc_get_le32(b + 4) == 0x406);
    CHECK(b[8] == 0x7e);
    for (int i = 9; i < 16; i++)
        CHECK(b[i] == 0);
    CHECK(memcmp(b + 16, msg, sizeof msg) == 0);
}

static void test_litequeue(void)
{
    const uint32_t esz = 16, cnt = 4;
    size_t size = pc_lq_map_size(esz, cnt);
    CHECK(size == 4096);
    uint8_t *mem = aligned_alloc(4096, size);
    memset(mem, 0, size);
    pc_put_le32(mem, 2);                        /* producer already at index 2 */

    void *prod = pc_lq_attach(mem, "TestQueue", esz, cnt);
    void *cons = pc_lq_attach(mem, "TestQueue", esz, cnt);
    CHECK(prod && cons);
    CHECK(lq_get_avail_cnt(cons) == 0);         /* reader starts at the newest element */

    uint64_t in[2 * 6], out[2 * 6];
    for (int i = 0; i < 12; i++)
        in[i] = 0x1000 + i;
    CHECK(lq_write(prod, in, 3) == 3);          /* indices 2,3,0 -> wr = 1 */
    CHECK(pc_get_le32(mem) == 1);
    CHECK(lq_get_avail_cnt(cons) == 3);
    CHECK(lq_read(cons, out, 2) == 2);
    CHECK(out[0] == 0x1000 && out[1] == 0x1001 && out[2] == 0x1002 && out[3] == 0x1003);
    CHECK(lq_read(cons, out, 8) == 1);
    CHECK(out[0] == 0x1004 && out[1] == 0x1005);
    CHECK(lq_read(cons, out, 8) == 0);

    CHECK(lq_write(prod, in + 6, 2) == 2);      /* elements 3 and 4 of in[] */
    uint64_t latest[2];
    CHECK(lq_read_latest(cons, latest) == 1);
    CHECK(latest[0] == 0x1008 && latest[1] == 0x1009);
    CHECK(lq_read_latest(cons, latest) == 0);

    uint8_t raw[1 + 2 * 16];                     /* deliberately misaligned buffers */
    memcpy(raw + 1, in, 16);
    CHECK(lq_write(prod, raw + 1, 1) == 1);
    CHECK(lq_read(cons, raw + 1 + 16, 1) == 1);
    CHECK(memcmp(raw + 1 + 16, in, 16) == 0);

    struct lq_info info;
    CHECK(lq_getinfo(cons, &info) == 0 && info.e_sz == esz && info.e_cnt == cnt);
    pc_put_le32(mem, 99);                       /* corrupt / offline */
    CHECK(lq_get_avail_cnt(cons) < 0);
    lq_close(prod);
    lq_close(cons);
    CHECK(lq_get_avail_cnt(cons) == -1);        /* closed handle: safe, returns -1 */
    CHECK(lq_read(cons, out, 1) == -1);
    CHECK(lq_close(cons) == 0);                 /* vendor: double close returns 0 */
    CHECK(lq_read((void *)&info, out, 1) == -1); /* not a handle at all */
    free(mem);
}

/* Simulates copro_common ring_buffer_put: count++ first, then copy into slot (count-1) % n. */
static void ring_put(uint8_t *mem, uint32_t n, uint32_t esz, const uint8_t *ev)
{
    uint32_t c = pc_get_le32(mem + 0x14) + 1;
    pc_put_le32(mem + 0x14, c);
    memcpy(mem + 0xc0 + (size_t)((c - 1) % n) * esz, ev, esz);
}

static void make_event(uint8_t *ev, int32_t type, uint64_t idx, float x)
{
    memset(ev, 0, PC_SENSOR_SLOT_SIZE);
    pc_put_le32(ev + 8, (uint32_t)type);
    put64(ev + 0x10, 1000000 + idx);
    putf32(ev + 0x18, x);
    putf32(ev + 0x1c, -x);
    putf32(ev + 0x20, 9.81f);
    put64(ev + 0x30, idx);
}

/* Same, but also maintains the write pointer the way the kernel does (after the copy). */
static void ring_put_ptr(uint8_t *mem, uint32_t n, uint32_t esz, const uint8_t *ev, uint64_t base)
{
    ring_put(mem, n, esz, ev);
    put64(mem + 0x18, base + (uint64_t)(pc_get_le32(mem + 0x14) % n) * esz);
}

static void test_sensor_ring_ptr(void)
{
    const uint32_t n = 8, esz = PC_SENSOR_SLOT_SIZE;
    const uint64_t base = 0xffffff80123400c0ull;
    uint8_t *mem = aligned_alloc(4096, 4096);
    memset(mem, 0, 4096);
    pc_put_le32(mem + 0x10, n);
    pc_put_le32(mem + 0x40, esz);
    pc_put_le32(mem + 0x14, 5);
    put64(mem + 0x20, base);
    put64(mem + 0x18, base + 5 * (uint64_t)esz);

    struct pc_sensor_ring *r = pc_sensor_attach(mem, 4096);
    CHECK(r != NULL);
    uint8_t slot[PC_SENSOR_SLOT_SIZE], ev[PC_SENSOR_SLOT_SIZE];
    struct pc_sensor_event e;
    CHECK(pc_sensor_next(r, slot, &e) == 0);

    make_event(ev, PC_SENSOR_ACC, 6, 0.5f);
    ring_put_ptr(mem, n, esz, ev, base);
    CHECK(pc_sensor_next(r, slot, &e) == 1);    /* complete: no need to wait for count 7 */
    CHECK(e.type == PC_SENSOR_ACC && e.index == 6);
    CHECK(pc_sensor_next(r, slot, &e) == 0);

    make_event(ev, PC_SENSOR_GYRO, 7, 0.25f);
    ring_put(mem, n, esz, ev);                  /* count bumped, pointer not yet: still copying */
    CHECK(pc_sensor_next(r, slot, &e) == 0);
    put64(mem + 0x18, base + (uint64_t)(7 % n) * esz);
    CHECK(pc_sensor_next(r, slot, &e) == 1 && e.index == 7);

    for (uint64_t i = 8; i < 30; i++) {
        make_event(ev, PC_SENSOR_ACC, i, (float)i);
        ring_put_ptr(mem, n, esz, ev, base);
    }
    uint64_t last = 0;
    while (pc_sensor_next(r, slot, &e) == 1)
        last = e.index;
    CHECK(last == 29 && pc_sensor_dropped(r) > 0);
    pc_sensor_close(r);
    free(mem);
}

static void put16(uint8_t *p, int v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }

static void test_sensor_types(void)
{
    uint8_t ev[PC_SENSOR_SLOT_SIZE];
    struct pc_sensor_event e;

    make_event(ev, PC_SENSOR_GYRO, 3, 1.0f);
    putf32(ev + 0x24, 31.5f);
    CHECK(pc_sensor_parse(ev, sizeof ev, &e) == 0 && fabsf(e.temperature - 31.5f) < 1e-6f);

    memset(ev, 0, sizeof ev);                   /* controller: packed from +0x18 */
    pc_put_le32(ev + 8, PC_SENSOR_CONTROLLER);
    put64(ev + 0x10, 5000);
    ev[0x18] = 2;
    put16(ev + 0x19, 1000); put16(ev + 0x1b, -1000); put16(ev + 0x1d, 10);
    put16(ev + 0x1f, 1024); put16(ev + 0x21, 0); put16(ev + 0x23, -1024);
    put16(ev + 0x25, 1325);
    ev[0x28] = 77;
    put64(ev + 0x2a, 4990);
    CHECK(pc_sensor_parse(ev, sizeof ev, &e) == 0);
    CHECK(e.source == 2 && e.index == 77 && e.timestamp_dev == 4990 && e.timestamp_vivian == 5000);
    CHECK(e.raw_gyro[1] == -1000 && e.raw_acc[2] == -1024);
    CHECK(fabsf(e.gyro[0] + 2.130529f) < 1e-4f && fabsf(e.gyro[1] + 2.130529f) < 1e-4f);
    CHECK(fabsf(e.acc[0] + 9.81f) < 0.01f && fabsf(e.acc[2] - 9.81f) < 0.01f);
    CHECK(fabsf(e.temperature - 35.0f) < 0.01f);

    memset(ev, 0, sizeof ev);                   /* tracker */
    pc_put_le32(ev + 8, PC_SENSOR_TRACKER);
    ev[0x18] = 3; ev[0x1a] = 9;
    put64(ev + 0x1c, 123456);
    put16(ev + 0x28, 100); put16(ev + 0x2e, 1024); put16(ev + 0x34, 0x8000 + 1024);
    put16(ev + 0x3a, 0);
    CHECK(pc_sensor_parse(ev, sizeof ev, &e) == 0);
    CHECK(e.source == 3 && e.index == 9 && e.timestamp_dev == 123456);
    CHECK(fabsf(e.gyro[0] - 0.2130529f) < 1e-5f && fabsf(e.acc[0] - 9.81f) < 0.01f);
    CHECK(fabsf(e.mag[0] - 100.0f) < 1e-3f && fabsf(e.temperature - 25.0f) < 1e-6f);

    memset(ev, 0, sizeof ev);                   /* flicker: 2 samples of 10 bytes */
    pc_put_le32(ev + 8, PC_SENSOR_FLICKER);
    pc_put_le32(ev + 0xc, 2);
    put16(ev + 0x18 + 10, 321); put16(ev + 0x18 + 12, 512); put16(ev + 0x18 + 14, 500);
    ev[0x18 + 18] = 1;
    struct pc_flicker_sample fs;
    CHECK(pc_sensor_parse(ev, sizeof ev, &e) == 0 && e.count == 2);
    CHECK(pc_sensor_flicker_sample(&e, 1, &fs) == 0 && fs.raw == 321 && fs.gain == 512 &&
          fs.ftime == 500 && fs.status == 1);
    CHECK(pc_sensor_flicker_sample(&e, 2, &fs) < 0);

    memset(ev, 0, sizeof ev);                   /* ALS raw */
    pc_put_le32(ev + 8, PC_SENSOR_ALS);
    put16(ev + 0x18, 512); put16(ev + 0x1c, 35970); put16(ev + 0x30 + 2 * 12, 4242);
    pc_put_le32(ev + 0x4c, 7);
    struct pc_als_raw als;
    CHECK(pc_sensor_parse(ev, sizeof ev, &e) == 0 && pc_sensor_als_raw(&e, &als) == 0);
    CHECK(als.again == 512 && als.astep == 35970 && als.channel[12] == 4242 && als.status == 7);
    CHECK(PC_SENSOR_HZ(1000) == 0xfa000 && PC_SENSOR_HZ(100) == 0x19000);
}

static void test_sensor_ring(void)
{
    const uint32_t n = 8, esz = PC_SENSOR_SLOT_SIZE;
    size_t size = 0xc0 + (size_t)n * esz;
    uint8_t *mem = aligned_alloc(4096, 4096);
    memset(mem, 0, 4096);
    CHECK(size <= 4096);
    pc_put_le32(mem + 0x10, n);
    pc_put_le32(mem + 0x40, esz);
    pc_put_le32(mem + 0x14, 5);                 /* writer already produced 5 events */

    struct pc_sensor_ring *r = pc_sensor_attach(mem, 4096);
    CHECK(r != NULL);
    uint8_t slot[PC_SENSOR_SLOT_SIZE], ev[PC_SENSOR_SLOT_SIZE];
    struct pc_sensor_event e;
    CHECK(pc_sensor_next(r, slot, &e) == 0);    /* nothing new, newest is not trusted */

    make_event(ev, PC_SENSOR_ACC, 6, 0.5f);
    ring_put(mem, n, esz, ev);
    CHECK(pc_sensor_next(r, slot, &e) == 0);    /* count 6 may still be being copied */
    make_event(ev, PC_SENSOR_GYRO, 7, 0.25f);
    ring_put(mem, n, esz, ev);
    CHECK(pc_sensor_next(r, slot, &e) == 1);    /* count 6 now complete */
    CHECK(e.type == PC_SENSOR_ACC && e.index == 6 && fabsf(e.xyz[0] - 0.5f) < 1e-6f);
    CHECK(fabsf(e.xyz[2] - 9.81f) < 1e-5f && e.timestamp_vivian == 1000006);
    CHECK(pc_sensor_next(r, slot, &e) == 0);

    for (uint64_t i = 8; i < 30; i++) {         /* reader falls far behind */
        make_event(ev, PC_SENSOR_ACC, i, (float)i);
        ring_put(mem, n, esz, ev);
    }
    uint64_t last = 0;
    int got = 0;
    while (pc_sensor_next(r, slot, &e) == 1) {
        CHECK(e.index > last);
        last = e.index;
        got++;
    }
    CHECK(last == 28);                          /* 29 is the newest, not yet trusted */
    CHECK(got <= (int)n - 2);
    CHECK(pc_sensor_dropped(r) > 0);
    pc_sensor_close(r);
    free(mem);
}

static void test_slam_parse(void)
{
    uint8_t el[PC_SLAM_ELEM_SIZE] = {0};
    uint8_t *p = el + PC_SLAM_HDR_SIZE;
    put64(p + 0x00, 123456789);
    putf64(p + 0x08, 0.1); putf64(p + 0x10, 1.6); putf64(p + 0x18, -0.3);
    putf64(p + 0x20, 0.7071); putf64(p + 0x28, 0.0); putf64(p + 0x30, 0.7071); putf64(p + 0x38, 0.0);
    p[0x40] = 1; p[0x41] = 3; pc_put_le32(p + 0x44, 7);
    putf64(p + 0x48, -1.55); p[0x50] = 2; p[0x51] = 1;

    struct pc_pose pose;
    pc_slam_set_basis(PC_BASIS_RAW);
    CHECK(pc_slam_parse(el, sizeof el, &pose) == 0);
    CHECK(pose.timestamp_vivian == 123456789);
    CHECK(fabs(pose.position[1] - 1.6) < 1e-12);
    CHECK(fabs(pose.orientation[3] - 0.7071) < 1e-12);   /* w last (OpenXR order) */
    CHECK(fabs(pose.orientation[1] - 0.7071) < 1e-12);   /* y */
    CHECK(pose.confidence == 3 && pose.status == 1 && pose.error_type == 7);
    CHECK(fabs(pose.plane_height + 1.55) < 1e-12 && pose.plane_status == 2 && pose.relocation == 1);
    CHECK(pose.timestamp_host == 0);
    pc_time_set_offset(1000);
    CHECK(pc_slam_parse(el, sizeof el, &pose) == 0 && pose.timestamp_host == 123457789);
    CHECK(pc_slam_parse(el, 10, &pose) != 0);
    /* vendor app basis: (x,y,z) -> (-y,x,z), (w,x,y,z) -> (w,-y,x,z) */
    pc_slam_set_basis(PC_BASIS_APP);
    CHECK(pc_slam_parse(el, sizeof el, &pose) == 0);
    CHECK(fabs(pose.position[0] + 1.6) < 1e-12 && fabs(pose.position[1] - 0.1) < 1e-12);
    CHECK(fabs(pose.position[2] + 0.3) < 1e-12);
    CHECK(fabs(pose.orientation[0] + 0.7071) < 1e-12 && fabs(pose.orientation[1]) < 1e-12);
    CHECK(fabs(pose.orientation[3] - 0.7071) < 1e-12);
    /* time-sync offset message */
    uint8_t tm[32] = {0};
    put64(tm, (uint64_t)-12345); put64(tm + 0x18, 777);
    int64_t co = 0, mc = 0;
    CHECK(pc_time_parse_offset_msg(tm, 32, &co, &mc) == 0 && co == -12345 && mc == 777);
    CHECK(pc_time_parse_offset_msg(tm, 16, &co, &mc) != 0);
    CHECK(strcmp(pc_head_tracking_queues[3], "SlamPointCloudQueue") == 0);
    CHECK(pc_data_channel_find("SlamDataQueue")->type == 0x9002);
    CHECK(pc_data_channel_find("SlamDataQueue")->channel == 0x1000);
    CHECK(pc_data_channel_find("nope") == NULL);
}

static void write_file(const char *path, const char *s)
{
    FILE *f = fopen(path, "w");
    if (f) { fputs(s, f); fclose(f); }
}

/* ---- service clients: capture the request, answer with a 24-byte reply ---- */

static uint8_t g_req[1100];
static uint32_t g_req_len;
static uint8_t g_extra[200];
static uint32_t g_extra_len;

static int fake_transport(const uint8_t *req, uint32_t len, uint8_t *rsp, uint32_t *rsp_len)
{
    memcpy(g_req, req, len);
    g_req_len = len;
    uint32_t n = 24 + g_extra_len;
    if (*rsp_len < n)
        return -90;
    memset(rsp, 0, n);
    pc_rpc_head_fill(rsp, n, pc_get_le32(req + 8), 0);     /* +0x0c = result code 0 */
    memcpy(rsp + 24, g_extra, g_extra_len);
    *rsp_len = n;
    return 0;
}

#define REQ32(off) pc_get_le32(g_req + (off))
/* head: magic, total_len == bytes sent, algo id, cmd */
#define CHECK_REQ(id, cmd, len) CHECK(REQ32(0) == 0x1234abcd && REQ32(4) == (len) && g_req_len == (len) && \
                                      REQ32(8) == (id) && REQ32(12) == (cmd))

static void test_service_commands(void)
{
    struct pc_tracking t = { .rpc = (void *)1, .algo_id = PC_ALGO_CONTROLLER };
    uint8_t blob[0x400];
    for (size_t i = 0; i < sizeof blob; i++)
        blob[i] = (uint8_t)(i * 3 + 1);
    pc_service_set_test_transport(fake_transport);

    /* controller */
    CHECK(pc_ctrl_set_ai_module_state(&t, 1) == 0);
    CHECK_REQ(0x00200003, 0x7001, 0x18);
    CHECK(REQ32(0x10) == 0 && REQ32(0x14) == 0);
    CHECK(pc_ctrl_set_ai_module_state(&t, 0) == 0);
    CHECK_REQ(0x00200003, 0x7002, 0x18);
    CHECK(pc_ctrl_send_connect(&t, blob) == 0);
    CHECK_REQ(0x00200003, 0x7003, 0x44);
    CHECK(REQ32(0x10) == 0 && REQ32(0x14) == 0 && memcmp(g_req + 0x18, blob, 0x2c) == 0);
    CHECK(pc_ctrl_send_disconnect(&t, 2) == 0);
    CHECK_REQ(0x00200003, 0x7004, 0x1c);
    CHECK(REQ32(0x18) == 2);
    CHECK(pc_ctrl_send_still(&t, 1, 1) == 0);
    CHECK_REQ(0x00200003, 0x7005, 0x20);
    CHECK(REQ32(0x18) == 1 && REQ32(0x1c) == 1);
    CHECK(pc_ctrl_send_still(&t, 2, 0) == 0);
    CHECK_REQ(0x00200003, 0x7006, 0x20);
    CHECK(REQ32(0x18) == 2 && REQ32(0x1c) == 0);
    CHECK(pc_ctrl_send_calibration(&t, blob) == 0);
    CHECK_REQ(0x00200003, 0x7007, 0x2bc);
    CHECK(memcmp(g_req + 0x18, blob, 0x2a4) == 0);
    CHECK(pc_ctrl_send_alg_info(&t, 2, blob) == 0);
    CHECK_REQ(0x00200003, 0x7007, 0xec);
    CHECK(REQ32(0x18) == 1 && REQ32(0x1c) == 2 && memcmp(g_req + 0x20, blob, 0xcc) == 0);
    CHECK(pc_ctrl_send_connect(&t, NULL) < 0);
    CHECK(pc_ctrl_start(&t) == 0);              /* last request is START */
    CHECK_REQ(0x00200003, 0x0a, 0x18);

    /* hand */
    t.algo_id = PC_ALGO_HAND;
    CHECK(pc_hand_set_dofae(&t, 1) == 0);
    CHECK_REQ(0x00200004, 0x9002, 0x18);
    CHECK(pc_hand_set_dofae(&t, 0) == 0);
    CHECK_REQ(0x00200004, 0x9003, 0x18);
    CHECK(pc_hand_start(&t) == 0);              /* channel, START, then DOFAE start */
    CHECK_REQ(0x00200004, 0x9002, 0x18);

    /* tracker */
    t.algo_id = PC_ALGO_TRACKER;
    CHECK(pc_tracker_set_cal_state(&t, 7, 9) == 0);
    CHECK_REQ(0x00200006, 0xa000, 0x18);
    CHECK(REQ32(0x10) == 7 && REQ32(0x14) == 9);
    CHECK(pc_tracker_set_mode(&t, 1, 2, 3, "SN-TRACKER-1") == 0);
    CHECK_REQ(0x00200006, 0xa003, 0x64);
    CHECK(REQ32(0x10) == 0 && REQ32(0x18) == 1 && REQ32(0x1c) == 2 && REQ32(0x20) == 3);
    CHECK(strcmp((char *)g_req + 0x24, "SN-TRACKER-1") == 0);
    CHECK(pc_tracker_set_cal_data(&t, "calib-name", blob, 40) == 0);
    CHECK_REQ(0x00200006, 0xa004, 0x58 + 40);
    CHECK(REQ32(0x10) == 10 && strcmp((char *)g_req + 0x18, "calib-name") == 0);
    CHECK(memcmp(g_req + 0x58, blob, 40) == 0);
    CHECK(pc_tracker_set_cal_data(&t, "x", blob, PC_TRACKER_CAL_DATA_MAX + 4) < 0);
    CHECK(pc_tracker_set_connected(&t, 1, 5, "SN5") == 0);
    CHECK_REQ(0x00200006, 0xa005, 0x58);
    CHECK(REQ32(0x10) == 5 && strcmp((char *)g_req + 0x18, "SN5") == 0);
    CHECK(pc_tracker_set_connected(&t, 0, 5, "SN5") == 0);
    CHECK_REQ(0x00200006, 0xa006, 0x58);

    /* eye */
    t.algo_id = PC_ALGO_EYE;
    CHECK(pc_eye_start(&t, 2, 3000) == 0);
    CHECK_REQ(0x00200007, 0x0a, 0x18);
    CHECK(REQ32(0x10) == 2 && REQ32(0x14) == 3000);
    CHECK(pc_eye_stop(&t, 2, 1) == 0);
    CHECK_REQ(0x00200007, 0x0b, 0x18);
    CHECK(REQ32(0x10) == 2 && REQ32(0x14) == 1);
    CHECK(pc_eye_set_eval_param(&t, 4, blob, 16) == 0);
    CHECK_REQ(0x00200007, 0xc001, 0x18 + 16);
    CHECK(REQ32(0x10) == 4 && REQ32(0x14) == 4 && memcmp(g_req + 0x18, blob, 16) == 0);
    uint8_t lens[PC_EYE_LENS_INFO_SIZE];
    CHECK(pc_eye_get_lens_info(&t, lens) == -EPROTO);     /* short reply */
    g_extra_len = PC_EYE_LENS_INFO_SIZE;
    for (uint32_t i = 0; i < g_extra_len; i++)
        g_extra[i] = (uint8_t)(0xa0 + i);
    CHECK(pc_eye_get_lens_info(&t, lens) == 0);
    CHECK_REQ(0x00200007, 0x24, 0x18);
    CHECK(REQ32(0x10) == 3 && lens[0] == 0xa0 && lens[0x5d] == (uint8_t)(0xa0 + 0x5d));
    g_extra_len = 0;

    /* keyboard: name at +0x18, a zero at +0x28, data from the unaligned +0x29 */
    t.algo_id = PC_ALGO_KEYBOARD;
    CHECK(pc_keyboard_set_cal_data(&t, "kb", blob, 8) == 0);
    CHECK_REQ(0x0020000a, 0xd001, 0x29 + 8);
    CHECK(REQ32(0x10) == 2 && strcmp((char *)g_req + 0x18, "kb") == 0 && g_req[0x28] == 0);
    CHECK(memcmp(g_req + 0x29, blob, 8) == 0);
    CHECK(pc_keyboard_set_cal_data(&t, "a-name-that-is-too-long", blob, 8) < 0);

    /* generic */
    CHECK(pc_service_call(&t, 0x1234, 1, 2, blob, PC_SVC_PAYLOAD_MAX + 1, NULL, 0, NULL) < 0);
    CHECK(pc_data_channel_find("ConDataQueue")->type == 0x9201 &&
          pc_data_channel_find("HandDataQueue")->channel == 0x1004 &&
          pc_data_channel_find("EyeDataQueue")->type == 0x9401);
    pc_service_set_test_transport(NULL);
}

static void test_service_elements(void)
{
    static uint8_t el[0x1400];
    pc_slam_set_basis(PC_BASIS_RAW);

    /* controller / keyboard: head + two algo_result_t */
    memset(el, 0, sizeof el);
    put64(el, 111); put64(el + 8, 222);
    put64(el + 0x20, 1000); putf64(el + 0x28, 0.1); putf64(el + 0x40, 1.0);
    el[0x20 + 0x41] = 1; el[0x20 + 0x52] = 9;
    put64(el + 0x190, 2000); putf64(el + 0x198 + 16, -0.3); putf64(el + 0x1b0 + 8, 1.0);
    el[0x190 + 0x40] = 1;
    struct pc_controller_data cd;
    CHECK(pc_controller_parse(el, PC_CON_ELEM_MIN - 1, &cd) < 0);
    CHECK(pc_controller_parse(el, PC_CON_ELEM_MIN, &cd) == 0);
    CHECK(cd.head.timestamp_vivian == 111 && cd.head.timestamp_ap == 222);
    CHECK(cd.pose[0].timestamp_vivian == 1000 && fabs(cd.pose[0].position[0] - 0.1) < 1e-12);
    CHECK(cd.pose[0].orientation[3] == 1.0 && cd.pose[0].confidence == 1 && cd.reserved0[0] == 9);
    CHECK(cd.pose[1].timestamp_vivian == 2000 && fabs(cd.pose[1].position[2] + 0.3) < 1e-12);
    CHECK(cd.pose[1].orientation[0] == 1.0 && cd.pose[1].status == 1 && cd.pose[1].confidence == 0);
    CHECK(cd.result[1] == el + 0x190);

    /* hand */
    memset(el, 0, sizeof el);
    uint8_t *h = el + 0x20;
    put64(el, 5);
    h[0] = 0x43; h[1] = 0x30;                   /* tracked, clicked, system gesture, fist, release */
    putf32(h + 0x458, 0.75f);
    pc_put_le32(h + 0x47c, 3);
    put64(h + 0x4a0, 7000); put64(h + 0x4a8, 7100);
    pc_put_le32(h + 0x4b4, 1);
    putf32(h + 0xb30 + 12, 1.0f); putf32(h + 0xb40, 0.5f);         /* aim: w, pos.x */
    putf32(h + 0xb84 + 4, 1.0f); putf32(h + 0xb94 + 8, -0.25f);    /* grip: y, pos.z */
    putf32(h + 0x10 + 12, 1.0f); putf32(h + 0x20, 0.01f);          /* root */
    for (int i = 0; i < 26; i++) {
        putf32(h + 0x38 + 0x28 * i + 12, 1.0f);
        putf32(h + 0x38 + 0x28 * i + 16, (float)i);
        h[0x38 + 0x28 * i + 0x1c] = (uint8_t)(i + 1);
    }
    putf32(h + 0x45c + 12, 1.0f); putf32(h + 0x46c + 4, 2.0f);     /* pointer */
    putf32(h + 0x478, 1.1f);
    struct pc_hand_state hs;
    CHECK(pc_hand_parse(el, PC_HAND_ELEM_MIN - 8, &hs) < 0);
    CHECK(pc_hand_parse(el, PC_HAND_ELEM_MIN, &hs) == 0);
    CHECK(hs.head.timestamp_vivian == 5 && hs.flags == 0x3043);
    CHECK(hs.tracked && hs.clicked && hs.system_gesture && hs.fist && hs.release);
    CHECK(hs.click_strength == 0.75f && hs.confidence == 3 && hs.type == 1);
    CHECK(hs.sample_ts == 7000 && hs.output_ts == 7100);
    CHECK(hs.aim.rot[3] == 1.0f && hs.aim.pos[0] == 0.5f);
    CHECK(hs.grip.rot[1] == 1.0f && hs.grip.pos[2] == -0.25f);
    CHECK(hs.root.rot[3] == 1.0f && hs.root.pos[0] == 0.01f);
    CHECK(hs.joint[0].pos[0] == 0.0f && hs.joint[25].pos[0] == 25.0f && hs.joint[25].rot[3] == 1.0f);
    CHECK(hs.joint_extra[25][0] == 26);
    CHECK(hs.pointer.pos[1] == 2.0f && hs.hand_scale == 1.1f);
    h[0] = 0; h[1] = 0;
    CHECK(pc_hand_parse(el, sizeof el, &hs) == 0 && !hs.tracked && !hs.fist);

    uint8_t msg[0x18] = {0};
    uint32_t st = 0;
    pc_rpc_head_fill(msg, sizeof msg, PC_ALGO_HAND, PC_HAND_CB_CAL_STATUS);
    pc_put_le32(msg + 0x10, 4);
    CHECK(pc_hand_parse_cal_status(msg, sizeof msg, &st) == 0 && st == 4);
    pc_put_le32(msg + 0xc, 0x2602);
    CHECK(pc_hand_parse_cal_status(msg, sizeof msg, &st) < 0);

    /* tracker + bones */
    memset(el, 0, sizeof el);
    put64(el + 0x20, 4242); putf64(el + 0x28 + 8, 0.9); putf64(el + 0x40, 1.0);
    el[0x20 + 0x41] = 1;
    memcpy(el + 0x20 + 0x140, "PT0123456789", 12);
    el[0x20 + 0x158] = 3; el[0x20 + 0x159] = 1;
    struct pc_tracker_data td;
    CHECK(pc_tracker_parse(el, PC_TRACKER_ELEM_MIN - 1, &td) < 0);
    CHECK(pc_tracker_parse(el, PC_TRACKER_ELEM_MIN, &td) == 0);
    CHECK(td.pose.timestamp_vivian == 4242 && fabs(td.pose.position[1] - 0.9) < 1e-12 && td.pose.confidence == 1);
    CHECK(strcmp(td.sn, "PT0123456789") == 0 && td.b158 == 3 && td.b159 == 1);

    memset(el, 0, sizeof el);
    for (int i = 0; i < 12; i++)
        put64(el + 0x20 + 0xd8 * i, 100 + (uint64_t)i);
    struct pc_bones_data bd;
    CHECK(pc_bones_parse(el, PC_BONES_ELEM_MIN - 1, &bd) < 0);
    CHECK(pc_bones_parse(el, PC_BONES_ELEM_MIN, &bd) == 0);
    CHECK(bd.timestamp[0] == 100 && bd.timestamp[11] == 111 && bd.entry[11] == el + 0x20 + 0xd8 * 11);

    static uint8_t cal[0x18 + 2 * 0x44];
    memset(cal, 0, sizeof cal);
    struct pc_tracker_calib_result cr;
    pc_rpc_head_fill(cal, sizeof cal, PC_ALGO_TRACKER, PC_TRACKER_CB_CALIB_RESULT);
    pc_put_le32(cal + 0x10, 0); pc_put_le32(cal + 0x14, 2);
    pc_put_le32(cal + 0x18, 6); memcpy(cal + 0x1c, "SN-A", 4);
    pc_put_le32(cal + 0x18 + 0x44, 7); memcpy(cal + 0x1c + 0x44, "SN-B", 4);
    CHECK(pc_tracker_parse_calib_result(cal, sizeof cal, &cr) == 0 && cr.count == 2);
    CHECK(cr.item[0].role == 6 && strcmp(cr.item[1].sn, "SN-B") == 0);
    pc_put_le32(cal + 0x14, 14);
    CHECK(pc_tracker_parse_calib_result(cal, sizeof cal, &cr) < 0);

    /* eye + epp */
    memset(el, 0, sizeof el);
    uint8_t *r = el + 0x20;
    put64(r, 31337); r[8] = 2; r[0x20c] = 1; r[0x20d] = 1; r[0x21c] = 1;
    putf32(r + 0x210, 1.5f); putf32(r + 0x220 + 8, 1.0f);
    r[0x22c] = 1; putf32(r + 0x230, 0.6f);
    r[0x234] = 1; putf32(r + 0x238, 63.5f);
    r[0x260] = 2; r[0x269] = 1; r[0x360] = 1; r[0x361] = 2;
    r[0x368] = 1; putf32(r + 0x36c, -0.5f); r[0x370] = 1; putf32(r + 0x374, 64.0f);
    struct pc_eye_result er;
    CHECK(pc_eye_parse(el, PC_EYE_ELEM_MIN - 1, &er) < 0);
    CHECK(pc_eye_parse(el, PC_EYE_ELEM_MIN, &er) == 0);
    CHECK(er.timestamp == 31337 && er.result_type == 2 && er.blink_status == 1);
    CHECK(er.eye_position_valid && er.eye_position[0] == 1.5f);
    CHECK(er.gaze_direction_valid && er.gaze_direction[2] == 1.0f);
    CHECK(er.convergence_valid && er.convergence_distance == 0.6f);
    CHECK(er.ipd_measured_valid && er.ipd_measured == 63.5f && er.eye_movement_type == 2);
    CHECK(er.ipd_status == 1 && er.eye_detect_result == 1 && er.glass_type == 2);
    CHECK(er.ipd_offset_valid && er.ipd_offset == -0.5f && er.ipd_valid && er.ipd == 64.0f);

    memset(el, 0, sizeof el);
    put64(el + 0x20, 77);
    el[0x28] = 1; putf32(el + 0x2c, 0.1f); el[0x38] = 1; putf32(el + 0x3c, 0.9f);
    el[0x40] = 1; putf32(el + 0x44 + 8, 0.3f);
    el[0x70] = 1; putf32(el + 0x74 + 4, -0.2f);
    struct pc_epp_result ep;
    CHECK(pc_epp_parse(el, PC_EPP_ELEM_MIN - 1, &ep) < 0);
    CHECK(pc_epp_parse(el, PC_EPP_ELEM_MIN, &ep) == 0 && ep.timestamp == 77);
    CHECK(ep.eye[0].position_valid && ep.eye[0].position[0] == 0.1f && ep.eye[0].confidence == 0.9f);
    CHECK(ep.eye[0].forward_valid && ep.eye[0].forward_position[2] == 0.3f);
    CHECK(ep.eye[1].position_valid && ep.eye[1].position[1] == -0.2f && !ep.eye[1].forward_valid);

    /* generic reader on an in-memory queue whose slots are larger than the element */
    struct pc_elem_head eh;
    CHECK(pc_elem_head_parse(el, 0x1f, &eh) < 0);
    pc_slam_set_basis(PC_BASIS_APP);
}

static void test_sysfs_discovery(void)
{
    char root[] = "/tmp/pico-copro-test-XXXXXX";
    if (!mkdtemp(root)) { CHECK(0); return; }
    char p[512];
    snprintf(p, sizeof p, "%s/literpc_ctrl0", root); mkdir(p, 0755);
    snprintf(p, sizeof p, "%s/literpc_ctrl0/device", root); mkdir(p, 0755);
    snprintf(p, sizeof p, "%s/literpc_ctrl0/device/name", root); write_file(p, "rpmsg_chrdev:A55\n");
    snprintf(p, sizeof p, "%s/literpc_ctrl1", root); mkdir(p, 0755);
    snprintf(p, sizeof p, "%s/literpc_ctrl1/device", root); mkdir(p, 0755);
    snprintf(p, sizeof p, "%s/literpc_ctrl1/device/name", root); write_file(p, "rpmsg_chrdev:sh\n");
    snprintf(p, sizeof p, "%s/literpc_ctrl0/literpc3", root); mkdir(p, 0755);
    snprintf(p, sizeof p, "%s/literpc_ctrl0/literpc3/ept_name", root); write_file(p, "svr-foo\n");
    snprintf(p, sizeof p, "%s/literpc_ctrl0/literpc7", root); mkdir(p, 0755);
    snprintf(p, sizeof p, "%s/literpc_ctrl0/literpc7/ept_name", root); write_file(p, "svr-bar\n");

    snprintf(p, sizeof p, "%s/", root);
    setenv("PICO_COPRO_SYSFS", p, 1);
    CHECK(pc_lrpc_find_ctrldev_id(LITERPC_DOMAIN_A55) == 0);
    CHECK(pc_lrpc_find_ctrldev_id(LITERPC_DOMAIN_SH) == 1);
    CHECK(pc_lrpc_find_ctrldev_id(LITERPC_DOMAIN_SCP) < 0);
    CHECK(pc_lrpc_find_eptdev_id(0, "svr-bar") == 7);
    CHECK(pc_lrpc_find_eptdev_id(0, "svr-foo") == 3);
    CHECK(pc_lrpc_find_eptdev_id(0, "svr-baz") < 0);
    CHECK(literpc_wait_for_domain_ready(LITERPC_DOMAIN_A55, 0) == 0);
    CHECK(literpc_wait_for_domain_ready(LITERPC_DOMAIN_CAM_MCU, 20) < 0);
    char longroot[1500];
    memset(longroot, 'a', sizeof longroot - 2);
    longroot[0] = '/'; longroot[sizeof longroot - 2] = '/'; longroot[sizeof longroot - 1] = 0;
    setenv("PICO_COPRO_SYSFS", longroot, 1);              /* paths would overflow PC_PATH_MAX */
    CHECK(pc_lrpc_find_eptdev_id(0, "svr-foo") < 0);
    CHECK(pc_lrpc_find_ctrldev_id(LITERPC_DOMAIN_A55) < 0);
    unsetenv("PICO_COPRO_SYSFS");

    char cmd[600];
    snprintf(cmd, sizeof cmd, "rm -rf '%s'", root);
    if (system(cmd) != 0)
        fprintf(stderr, "warning: could not remove %s\n", root);
}

int main(void)
{
    test_rpc_head();
    test_lrpc_pack();
    test_litequeue();
    test_sensor_ring();
    test_sensor_ring_ptr();
    test_sensor_types();
    test_slam_parse();
    test_service_commands();
    test_service_elements();
    test_sysfs_discovery();
    printf("%d checks, %d failures\n", checks, failures);
    return failures != 0;
}
