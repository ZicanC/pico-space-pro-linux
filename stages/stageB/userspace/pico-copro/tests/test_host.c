/* test_host.c - device-independent tests for pico-copro (run on any POSIX host). */
#include "pico_copro.h"
#include "../src/internal.h"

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
    test_slam_parse();
    test_sysfs_discovery();
    printf("%d checks, %d failures\n", checks, failures);
    return failures != 0;
}
