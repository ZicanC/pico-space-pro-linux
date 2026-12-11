/*
 * copro-cli - poke the Vivian coprocessor from the AP using pico-copro.
 *
 *   copro-cli domains                     list literpc control devices per domain
 *   copro-cli lookup <service>            resolve a LiteRPC service address (A55)
 *   copro-cli lq-info <queue>             open a LiteQueue and print its geometry
 *   copro-cli lq-dump <queue> [n]         hex-dump the next n elements
 *   copro-cli imu [n] [hz]                enable acc+gyro on /dev/copro_sensor, print n events
 *   copro-cli pose [n] [--no-start]       start head tracking and print n poses
 *   copro-cli track-cmd <cmd> [a0] [a1]   send a raw tracking control command
 *   copro-cli controller|hand|tracker|eye|keyboard [n] [--no-start]
 *                                         start that service and print n queue elements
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
    int e1 = pc_sensor_config(r, PC_SENSOR_ACC, PC_SENSOR_HZ(rate));
    int e2 = pc_sensor_config(r, PC_SENSOR_GYRO, PC_SENSOR_HZ(rate));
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

/* controller | hand | tracker | eye | keyboard: start the service (unless --no-start) and
 * print n elements of its main queue. */
static int cmd_svc(const char *what, int count, int start)
{
    static const struct {
        const char *name, *server, *queue;
        uint32_t algo, min;
    } tab[] = {
        { "controller", PC_TRACKING_SERVER, "ConDataQueue", PC_ALGO_CONTROLLER, PC_CON_ELEM_MIN },
        { "hand", PC_TRACKING_SERVER, "HandDataQueue", PC_ALGO_HAND, PC_HAND_ELEM_MIN },
        { "tracker", PC_TRACKING_SERVER, "TrackerDataQueue", PC_ALGO_TRACKER, PC_TRACKER_ELEM_MIN },
        { "eye", PC_EYE_SERVER, "EyeDataQueue", PC_ALGO_EYE, PC_EYE_ELEM_MIN },
        { "keyboard", PC_TRACKING_SERVER, "KeyboardDataQueue", PC_ALGO_KEYBOARD, PC_KBD_ELEM_MIN },
    };
    int k = -1;
    for (int i = 0; i < (int)(sizeof tab / sizeof tab[0]); i++)
        if (!strcmp(what, tab[i].name))
            k = i;
    if (k < 0)
        return 2;

    struct pc_tracking t;
    int started = 0, e;
    if (start) {
        e = pc_service_open(&t, tab[k].server, tab[k].algo, 10000);
        if (e < 0) {
            fprintf(stderr, "connect %s: %s\n", tab[k].server, strerror(-e));
            return 1;
        }
        e = k == 0 ? pc_ctrl_start(&t) : k == 1 ? pc_hand_start(&t) : k == 2 ? pc_tracker_start(&t)
          : k == 3 ? pc_eye_start(&t, 0, 0) : pc_keyboard_start(&t);
        printf("start: %s (ret=%d op_res=%d)\n", e < 0 ? strerror(-e) : "ok", t.last_ret,
               t.last_op_res);
        started = e == 0;
    }
    struct pc_queue_reader rd;
    e = pc_queue_reader_open(&rd, tab[k].queue, tab[k].min);
    if (e < 0) {
        fprintf(stderr, "open %s: %s\n", tab[k].queue, strerror(-e));
    } else {
        printf("%s: element size 0x%x\n", tab[k].queue, rd.e_sz);
        for (int got = 0, idle = 0; got < count && idle < 2000;) {
            int n = pc_queue_reader_latest(&rd);
            if (n < 0) {
                fprintf(stderr, "read: %s\n", strerror(-n));
                break;
            }
            if (n == 0) {
                idle++;
                sleep_ms(5);
                continue;
            }
            got++;
            idle = 0;
            if (k == 0 || k == 4) {
                struct pc_controller_data d;
                pc_controller_parse(rd.buf, rd.e_sz, &d);
                for (int i = 0; i < 2; i++)
                    printf("%s[%d] ts=%" PRId64 " pos=(% .4f % .4f % .4f) q(xyzw)=(% .4f % .4f % .4f % .4f) "
                           "conf=%u st=%u\n", tab[k].name, i, d.pose[i].timestamp_vivian,
                           d.pose[i].position[0], d.pose[i].position[1], d.pose[i].position[2],
                           d.pose[i].orientation[0], d.pose[i].orientation[1], d.pose[i].orientation[2],
                           d.pose[i].orientation[3], d.pose[i].confidence, d.pose[i].status);
            } else if (k == 1) {
                struct pc_hand_state h;
                pc_hand_parse(rd.buf, rd.e_sz, &h);
                printf("hand type=%u ts=%" PRId64 " flags=0x%04x conf=%u click=%.2f aim=(% .3f % .3f % .3f) "
                       "joint0=(% .3f % .3f % .3f)\n", h.type, h.sample_ts, h.flags, h.confidence,
                       h.click_strength, h.aim.pos[0], h.aim.pos[1], h.aim.pos[2], h.joint[0].pos[0],
                       h.joint[0].pos[1], h.joint[0].pos[2]);
            } else if (k == 2) {
                struct pc_tracker_data d;
                pc_tracker_parse(rd.buf, rd.e_sz, &d);
                printf("tracker sn=%s ts=%" PRId64 " pos=(% .4f % .4f % .4f) conf=%u\n", d.sn,
                       d.pose.timestamp_vivian, d.pose.position[0], d.pose.position[1],
                       d.pose.position[2], d.pose.confidence);
            } else {
                struct pc_eye_result r;
                pc_eye_parse(rd.buf, rd.e_sz, &r);
                printf("eye ts=%" PRId64 " gaze%s=(% .4f % .4f % .4f) pos%s=(% .3f % .3f % .3f) blink=%u\n",
                       r.timestamp, r.gaze_direction_valid ? "" : "(invalid)", r.gaze_direction[0],
                       r.gaze_direction[1], r.gaze_direction[2], r.eye_position_valid ? "" : "(invalid)",
                       r.eye_position[0], r.eye_position[1], r.eye_position[2], r.blink_status);
            }
        }
        pc_queue_reader_close(&rd);
    }
    if (start) {
        if (started) {
            if (k == 1)
                pc_hand_set_dofae(&t, 0);
            pc_tracking_stop(&t);
        }
        pc_tracking_close(&t);
    }
    return e < 0;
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
          "                 imu [n] [hz] | pose [n] [--no-start] | track-cmd <cmd> [a0] [a1] |\n"
          "                 controller|hand|tracker|eye|keyboard [n] [--no-start]\n",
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
        return cmd_imu(argc > 2 ? atoi(argv[2]) : 20, argc > 3 ? strtoull(argv[3], NULL, 0) : 1000);
    if (!strcmp(c, "controller") || !strcmp(c, "hand") || !strcmp(c, "tracker") || !strcmp(c, "eye") ||
        !strcmp(c, "keyboard"))
        return cmd_svc(c, argc > 2 ? atoi(argv[2]) : 10,
                       !(argc > 3 && !strcmp(argv[3], "--no-start")));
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
