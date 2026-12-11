/*
 * copro-cli - poke the Vivian coprocessor from the AP using pico-copro.
 *
 *   copro-cli domains                     list literpc control devices per domain
 *   copro-cli lookup <service>            resolve a LiteRPC service address (A55)
 *   copro-cli lq-info <queue>             open a LiteQueue and print its geometry
 *   copro-cli lq-dump <queue> [n]         hex-dump the next n elements
 *   copro-cli imu [n] [rate]              enable acc+gyro on /dev/copro_sensor, print n events
 *   copro-cli pose [n] [--no-start]       start head tracking and print n poses
 *   copro-cli track-cmd <cmd> [a0] [a1]   send a raw tracking control command
 *
 * Read-only by default except "imu", "pose" and "track-cmd", which send commands
 * to Vivian. Requires the stock kernel modules and a running Vivian.
 */
#include "pico_copro.h"

#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

extern int pc_lrpc_find_ctrldev_id(enum literpc_domain_id domain);

static const char *dom_name[] = { "local", "sh", "scp", "cam_mcu", "A55", "AP" };

static void sleep_ms(int ms)
{
    struct timespec ts = { ms / 1000, (long)(ms % 1000) * 1000000L };
    nanosleep(&ts, NULL);
}

static int cmd_domains(void)
{
    for (int d = 0; d < LITERPC_DOMAIN_MAX; d++) {
        int id = pc_lrpc_find_ctrldev_id((enum literpc_domain_id)d);
        if (id >= 0)
            printf("%-8s literpc_ctrl%d\n", dom_name[d], id);
        else
            printf("%-8s -\n", dom_name[d]);
    }
    return 0;
}

static int cmd_lookup(const char *svc)
{
    void *s = literpc_connect_server(LITERPC_DOMAIN_A55, svc, 0, NULL);
    if (!s) {
        fprintf(stderr, "lookup %s: %s\n", svc, strerror(errno));
        return 1;
    }
    printf("%s -> addr 0x%x\n", svc, literpc_session_remote_addr(s));
    literpc_disconnect_server(s);
    return 0;
}

static void hexdump(const uint8_t *p, size_t n)
{
    for (size_t i = 0; i < n; i += 16) {
        printf("  %04zx:", i);
        for (size_t j = i; j < i + 16 && j < n; j++)
            printf(" %02x", p[j]);
        putchar('\n');
    }
}

static int cmd_lq(const char *name, int dump, int count)
{
    void *q = lq_open(name);
    if (!q) {
        fprintf(stderr, "lq_open %s: %s\n", name, strerror(errno));
        return 1;
    }
    struct lq_info info;
    lq_getinfo(q, &info);
    uint32_t wr = 0;
    lq_peek_wr_idx(q, &wr);
    printf("%s: e_sz=%u e_cnt=%u wr_idx=%u\n", info.name, info.e_sz, info.e_cnt, wr);
    if (dump) {
        uint8_t *buf = malloc(info.e_sz);
        for (int got = 0; got < count;) {
            int n = lq_read(q, buf, 1);
            if (n < 0) {
                fprintf(stderr, "lq_read: %s\n", strerror(-n));
                break;
            }
            if (n == 0) {
                sleep_ms(5);
                continue;
            }
            printf("element %d:\n", got++);
            hexdump(buf, info.e_sz);
        }
        free(buf);
    }
    lq_close(q);
    return 0;
}

static int cmd_imu(int count, uint64_t rate)
{
    struct pc_sensor_ring *r = pc_sensor_open(PC_SENSOR_DEV_HMD);
    if (!r) {
        fprintf(stderr, "open %s: %s\n", PC_SENSOR_DEV_HMD, strerror(errno));
        return 1;
    }
    int e1 = pc_sensor_config(r, PC_SENSOR_ACC, rate);
    int e2 = pc_sensor_config(r, PC_SENSOR_GYRO, rate);
    if (e1 < 0 || e2 < 0)
        fprintf(stderr, "sensor config: %s / %s\n", strerror(-e1), strerror(-e2));
    uint8_t slot[PC_SENSOR_SLOT_SIZE];
    for (int got = 0; got < count;) {
        struct pc_sensor_event ev;
        int n = pc_sensor_next(r, slot, &ev);
        if (n < 0) {
            fprintf(stderr, "read: %s\n", strerror(-n));
            break;
        }
        if (n == 0) {
            sleep_ms(1);
            continue;
        }
        got++;
        printf("type=%2d idx=%" PRIu64 " ts=%" PRId64 " xyz=% .5f % .5f % .5f\n", ev.type, ev.index,
               ev.timestamp_vivian, ev.xyz[0], ev.xyz[1], ev.xyz[2]);
    }
    printf("dropped=%" PRIu64 "\n", pc_sensor_dropped(r));
    pc_sensor_config(r, PC_SENSOR_ACC, 0);
    pc_sensor_config(r, PC_SENSOR_GYRO, 0);
    pc_sensor_close(r);
    return 0;
}

static int cmd_pose(int count, int start)
{
    struct pc_tracking t;
    int started = 0;
    if (start) {
        int e = pc_tracking_open(&t, PC_ALGO_HEAD_TRACKING, 10000);
        if (e < 0) {
            fprintf(stderr, "connect %s: %s\n", PC_TRACKING_SERVER, strerror(-e));
            return 1;
        }
        e = pc_tracking_start_head(&t);
        printf("start: %s (ret=%d op_res=%d)\n", e < 0 ? strerror(-e) : "ok", t.last_ret,
               t.last_op_res);
        started = e == 0;
    }
    struct pc_slam_reader rd;
    int e = pc_slam_reader_open(&rd);
    if (e < 0) {
        fprintf(stderr, "open SlamDataQueue: %s\n", strerror(-e));
    } else {
        for (int got = 0; got < count;) {
            struct pc_pose p;
            int n = pc_slam_reader_latest(&rd, &p);
            if (n < 0) {
                fprintf(stderr, "read: %s\n", strerror(-n));
                break;
            }
            if (n == 0) {
                sleep_ms(5);
                continue;
            }
            got++;
            printf("ts=%" PRId64 " pos=(% .4f % .4f % .4f) q(xyzw)=(% .4f % .4f % .4f % .4f) "
                   "conf=%u st=%u err=%u reloc=%u\n",
                   p.timestamp_vivian, p.position[0], p.position[1], p.position[2],
                   p.orientation[0], p.orientation[1], p.orientation[2], p.orientation[3],
                   p.confidence, p.status, p.error_type, p.relocation);
        }
        pc_slam_reader_close(&rd);
    }
    if (start) {
        if (started)
            pc_tracking_stop(&t);
        pc_tracking_close(&t);
    }
    return 0;
}

static int cmd_track(uint32_t cmd, uint32_t a0, uint32_t a1)
{
    struct pc_tracking t;
    int e = pc_tracking_open(&t, PC_ALGO_HEAD_TRACKING, 10000);
    if (e < 0) {
        fprintf(stderr, "connect: %s\n", strerror(-e));
        return 1;
    }
    struct pc_rpc_reply rp;
    e = pc_tracking_cmd(&t, cmd, a0, a1, &rp);
    if (e < 0)
        fprintf(stderr, "cmd 0x%x: %s\n", cmd, strerror(-e));
    else
        printf("cmd 0x%x -> reply cmd=0x%x ret=%u op_res=%d\n", cmd, rp.head.cmd, rp.ret, rp.op_res);
    pc_tracking_close(&t);
    return e < 0;
}

static void usage(void)
{
    fputs("usage: copro-cli domains | lookup <svc> | lq-info <q> | lq-dump <q> [n] |\n"
          "                 imu [n] [rate] | pose [n] [--no-start] | track-cmd <cmd> [a0] [a1]\n",
          stderr);
}

int main(int argc, char **argv)
{
    if (argc < 2) {
        usage();
        return 2;
    }
    const char *c = argv[1];
    if (!strcmp(c, "domains"))
        return cmd_domains();
    if (!strcmp(c, "lookup") && argc > 2)
        return cmd_lookup(argv[2]);
    if (!strcmp(c, "lq-info") && argc > 2)
        return cmd_lq(argv[2], 0, 0);
    if (!strcmp(c, "lq-dump") && argc > 2)
        return cmd_lq(argv[2], 1, argc > 3 ? atoi(argv[3]) : 1);
    if (!strcmp(c, "imu"))
        return cmd_imu(argc > 2 ? atoi(argv[2]) : 20, argc > 3 ? strtoull(argv[3], NULL, 0) : 500);
    if (!strcmp(c, "pose"))
        return cmd_pose(argc > 2 ? atoi(argv[2]) : 20,
                        !(argc > 3 && !strcmp(argv[3], "--no-start")));
    if (!strcmp(c, "track-cmd") && argc > 2)
        return cmd_track((uint32_t)strtoul(argv[2], NULL, 0),
                         argc > 3 ? (uint32_t)strtoul(argv[3], NULL, 0) : 0,
                         argc > 4 ? (uint32_t)strtoul(argv[4], NULL, 0) : 0);
    usage();
    return 2;
}
