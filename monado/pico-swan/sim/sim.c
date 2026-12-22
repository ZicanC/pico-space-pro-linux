/* monado-pico copy of pico-copro/difftest/sim.c, extended with a pose generator.
 *
 * copro-sim - simulates the copro_literpc / copro_litequeue kernel drivers and the
 * Vivian-side services, for differential testing of the vendor libraries against
 * pico-copro. Every device-level operation is written to a normalised transcript.
 *
 * usage: copro-sim <sim-dir> <transcript>
 *   <sim-dir>/ctl.sock, data.sock   sockets for the LD_PRELOAD shim
 *   <sim-dir>/sysfs/                fake /sys/class/literpc
 *   <sim-dir>/shm/                  backing files for mmap
 *
 * Services answered: brpc_tracking_svr (head, controller, hand, tracker, keyboard algo ids)
 * and brpc_eye_tracking_svr; data generators further down.
 *
 * Built with -DCOPRO_SIM_REPLAY (needs simulator/backend/psl_replay.h and psl_simclock.h on the
 * include path) the simulator can also play a recording instead of its fixed trajectories:
 *   COPRO_SIM_REPLAY=<replay.bin>   see "recording replay" below and simulator/docs/backend-replay.md
 * Without the define this file builds on its own as before.
 *
 * Live input (interactive simulator, simulator/interactive/README.md):
 *   COPRO_SIM_LIVE=<socket path>    a datagram socket; an input bridge sends struct sim_live
 *                                   (below) and the head, the gaze and the right controller or
 *                                   the right hand follow it.
 * Without the variable nothing changes.
 */
#define _GNU_SOURCE
#include <ctype.h>
#include <math.h>
#include <time.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#include "proto.h"

#define MAX_CONN   256
#define MAX_EPT    64
#define MAX_Q      24
#define BUF_MAX    1100

#define ADDR_NS      0x000u
#define ADDR_TRK     0x406u
#define ADDR_EYE     0x407u             /* brpc_eye_tracking_svr */
#define ADDR_SIMCTL  0x410u
#define ADDR_CALLER  0x411u
#define ADDR_ANY     0xffffffffu
#define LQ_OFF_BASE  0x100000L          /* OPEN returns (0x100 + index) << 12 */
#define LQ_STATE_OFF 0x12345000L

static const char *g_dir;
static FILE *g_log;
static volatile sig_atomic_t g_stop;

/* ---------------- transcript ---------------- */

static void tlog(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void tlog(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vfprintf(g_log, fmt, ap);
    va_end(ap);
    fputc('\n', g_log);
    fflush(g_log);
}

static void hex(char *out, size_t cap, const uint8_t *p, size_t n)
{
    size_t o = 0;
    for (size_t i = 0; i < n && o + 3 < cap; i++)
        o += (size_t)snprintf(out + o, cap - o, "%02x", p[i]);
    out[o] = 0;
}

static uint32_t le32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }
static void put32(uint8_t *p, uint32_t v) { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24; }

/* Client endpoint names carry the exe path, pid, tid and a counter:
 *   "<exe>-<pid>-<tid>-clt-<what>-<n>"  ->  "<exe>-PID-TID-clt-<what>-<n>"  */
static void norm_name(const char *in, char *out, size_t cap)
{
    const char *clt = strstr(in, "-clt-");
    if (!clt) {
        snprintf(out, cap, "%s", in);
        return;
    }
    /* walk back over "-<pid>-<tid>" */
    const char *p = clt;
    int dashes = 0;
    while (p > in && dashes < 2) {
        p--;
        if (*p == '-')
            dashes++;
    }
    snprintf(out, cap, "%.*s-PID-TID%s", (int)(p - in), in, clt);
}

/* ---------------- state ---------------- */

struct ept {
    int used, destroyed;
    char name[129];
    uint32_t addr, dst;
    int data_fd;
    int seq_set;
    uint8_t seq_base;
};

struct queue {
    int used;
    char name[33];
    uint32_t e_sz, e_cnt;
    size_t size;
    uint8_t *mem;
    char path[600];
    uint32_t produced;
};

enum { C_NONE, C_CTL, C_DATA };
struct conn {
    int fd, role;
    int kind, id;            /* device */
    uint64_t token;
};

static struct ept g_ept[MAX_EPT];
static int g_next_ept;
static uint32_t g_next_addr = 0x420;
static struct queue g_q[MAX_Q];
static struct conn g_conn[MAX_CONN];
static uint64_t g_next_token = 1;
static char g_state_path[480];
static volatile uint32_t *g_state;

struct pending { uint64_t token; int kind, id; };
static struct pending g_pend[MAX_CONN];

static const char *kind_name(int k)
{
    return k == SIM_DEV_CTRL ? "ctrl" : k == SIM_DEV_EPT ? "ept" : k == SIM_DEV_LQ ? "lq" :
           k == SIM_DEV_SENSOR ? "sensor" : "?";
}

static void mkdirs(const char *p)
{
    char tmp[700];
    snprintf(tmp, sizeof tmp, "%s", p);
    for (char *s = tmp + 1; *s; s++)
        if (*s == '/') {
            *s = 0;
            mkdir(tmp, 0755);
            *s = '/';
        }
    mkdir(tmp, 0755);
}

static void write_file(const char *path, const char *content)
{
    FILE *f = fopen(path, "w");
    if (f) {
        fputs(content, f);
        fclose(f);
    }
}

/* ---------------- queues ---------------- */

static struct queue *q_find(const char *name)
{
    for (int i = 0; i < MAX_Q; i++)
        if (g_q[i].used && strcmp(g_q[i].name, name) == 0)
            return &g_q[i];
    return NULL;
}

static struct queue *q_create(const char *name, uint32_t e_sz, uint32_t e_cnt)
{
    struct queue *q = q_find(name);
    if (q)
        return q;
    for (int i = 0; i < MAX_Q; i++) {
        if (g_q[i].used)
            continue;
        q = &g_q[i];
        q->used = 1;
        snprintf(q->name, sizeof q->name, "%s", name);
        q->e_sz = e_sz;
        q->e_cnt = e_cnt;
        q->size = ((size_t)e_sz * e_cnt + 0x103f) & ~(size_t)0xfff;
        snprintf(q->path, sizeof q->path, "%s/shm/q%d", g_dir, i);
        int fd = open(q->path, O_RDWR | O_CREAT | O_TRUNC, 0666);
        if (fd < 0 || ftruncate(fd, (off_t)q->size) != 0) {
            perror("queue file");
            exit(1);
        }
        q->mem = mmap(NULL, q->size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        close(fd);
        put32(q->mem, 3);                 /* producer starts mid-ring */
        tlog("SIM queue-created %s e_sz=%u e_cnt=%u", name, e_sz, e_cnt);
        return q;
    }
    return NULL;
}

static void q_produce(struct queue *q, uint32_t n)
{
    uint32_t wr = le32(q->mem);
    for (uint32_t k = 0; k < n; k++) {
        uint8_t *el = q->mem + 0x40 + (size_t)wr * q->e_sz;
        uint32_t seq = q->produced++;
        for (uint32_t i = 0; i < q->e_sz; i++)
            el[i] = (uint8_t)(seq * 7 + i);
        put32(el + 0x10, seq);
        wr = (wr + 1) % q->e_cnt;
    }
    __atomic_thread_fence(__ATOMIC_RELEASE);
    put32(q->mem, wr);
}

/* ---------------- copro_sensor ring (monado-pico addition) ----------------
 * /dev/copro_sensor as the stock AP driver exposes it (layout: pico-copro src/sensor.c):
 * a header page with element count, write count and the kernel's write / base pointers,
 * then 400 slots of 152 bytes. ioctl 0x40016d08 sets the rate of one sensor type; events
 * of a type are only written while its rate is not 0. Events come from a recording
 * (COPRO_SIM_REPLAY, see "recording replay"); without one the ring stays empty.
 * Event slot, types 1 (accelerometer) and 2 (gyroscope): +0x08 type, +0x10 Vivian ts,
 * +0x18 x y z (float), +0x24 temperature (float), +0x30 sequence (u64). */
#define SENSOR_CNT   400u
#define SENSOR_ESZ   152u
#define SENSOR_SLOTS 0xc0u
#define SENSOR_KVA   0xffffff8012340000ull    /* stands in for the kernel address of the ring */
#define SENSOR_TYPES 16

static uint8_t *g_sensor;
static size_t g_sensor_size;
static char g_sensor_path[480];
static uint64_t g_sensor_rate[SENSOR_TYPES];    /* Q10 Hz as configured, 0 = off */
static uint64_t g_sensor_seq[SENSOR_TYPES];
static uint64_t g_sensor_events;

static void put64(uint8_t *p, uint64_t v);
static void putf32(uint8_t *p, float f);

static void sensor_init(void)
{
    g_sensor_size = ((size_t)SENSOR_CNT * SENSOR_ESZ + SENSOR_SLOTS + 0xfff) & ~(size_t)0xfff;
    snprintf(g_sensor_path, sizeof g_sensor_path, "%s/shm/sensor", g_dir);
    int fd = open(g_sensor_path, O_RDWR | O_CREAT | O_TRUNC, 0666);
    if (fd < 0 || ftruncate(fd, (off_t)g_sensor_size) != 0) {
        perror("sensor ring");
        exit(1);
    }
    g_sensor = mmap(NULL, g_sensor_size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    put32(g_sensor + 0x10, SENSOR_CNT);
    put32(g_sensor + 0x14, 0);
    put64(g_sensor + 0x18, SENSOR_KVA + SENSOR_SLOTS);
    put64(g_sensor + 0x20, SENSOR_KVA + SENSOR_SLOTS);
    put64(g_sensor + 0x28, g_sensor_size);
    put32(g_sensor + 0x40, SENSOR_ESZ);
}

/* One accelerometer / gyroscope event, written the way the kernel does: count first, then
 * the slot, then the write pointer. Returns 0 when the type is not switched on. */
static int sensor_write(uint32_t type, int64_t viv, const float xyz[3], float temperature)
    __attribute__((unused));        /* only a replay writes events */
static int sensor_write(uint32_t type, int64_t viv, const float xyz[3], float temperature)
{
    if (type >= SENSOR_TYPES || !g_sensor_rate[type])
        return 0;
    const uint32_t c = le32(g_sensor + 0x14) + 1;
    put32(g_sensor + 0x14, c);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    uint8_t *slot = g_sensor + SENSOR_SLOTS + (size_t)((c - 1) % SENSOR_CNT) * SENSOR_ESZ;
    memset(slot, 0, SENSOR_ESZ);
    put32(slot + 0x08, type);
    put64(slot + 0x10, (uint64_t)viv);
    for (int i = 0; i < 3; i++)
        putf32(slot + 0x18 + 4 * i, xyz[i]);
    putf32(slot + 0x24, temperature);
    put64(slot + 0x30, g_sensor_seq[type]++);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    put64(g_sensor + 0x18, SENSOR_KVA + SENSOR_SLOTS + (uint64_t)(c % SENSOR_CNT) * SENSOR_ESZ);
    if (g_sensor_events++ == 0)
        tlog("SIM sensor first-event type=%u", type);
    return 1;
}

/* ---------------- pose generator (monado-pico addition) ----------------
 * Writes realistic SlamDataQueue elements (0x20 header + algo_result_t, six_dof at +0x20,
 * quaternion on the wire as w x y z, pose2 = previous element at +0x70, velocity +0xe0,
 * acceleration +0xf8, angular velocity +0x110, angular acceleration +0x128,
 * status40 1 / confidence 1) with the same trajectory
 * as the pico_swan synthetic source (pswan_synth_trajectory), stored in the RAW queue basis
 * (decoding with PC_BASIS_APP gives the trajectory back). Vivian clock = CLOCK_MONOTONIC - offset.
 *   COPRO_SIM_POSE_HZ         automatic generation rate while tracking is STARTed (0 = off)
 *   COPRO_SIM_POSE_OFFSET_NS  host - vivian offset (default 7 s)
 * simctl: "pose <queue> <n>" writes n poses immediately (2 ms apart, ending now). */
static uint32_t g_pose_hz;
static int g_replay_loaded;             /* a recording is being played: the generators are off */
static int64_t g_pose_offset = 7000000000LL;
static int g_tracking;
static int64_t g_pose_next;
static uint64_t g_pose_count;

static int64_t mono_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static void put64(uint8_t *p, uint64_t v) { put32(p, (uint32_t)v); put32(p + 4, (uint32_t)(v >> 32)); }
static void putf64(uint8_t *p, double d) { uint64_t u; memcpy(&u, &d, 8); put64(p, u); }

/* Trajectory in the app basis (OpenXR: +Y up), as pswan_synth_trajectory. */
struct sim_pose { double p[3], q[3], w, v[3], a[3], om[3], al[3]; };

/* ---------------- live input (interactive simulator) ----------------
 * COPRO_SIM_LIVE=<path> binds a UNIX datagram socket. Each datagram is one struct sim_live from an
 * input bridge (simulator/interactive/psl-simdrive.c): the latest head pose, gaze, and right
 * controller or right hand. While live input is on, the fixed head, controller, hand and eye
 * generators return the latest state instead of their trajectories; velocities and accelerations
 * are zero. What the flags do not name is not tracked, and there is never anything on the left. A
 * recording (COPRO_SIM_REPLAY) wins: live input is ignored while one is loaded. Not a vendor
 * mechanism.
 * All poses are in the app basis (OpenXR: +Y up, -Z forward), room frame; the gaze is in the
 * headset frame of eye_encode (x right, y up, +z forward). A hand is sent in the fields of the
 * controller: rctl_p is the point between the tips of thumb and index finger, rctl_q the direction
 * of the hand (-Z along the fingers, +Y out of its back), trigger the pinch (0 open, 1 closed).
 * Little-endian; every field is naturally aligned, so the struct has no padding (160 bytes, checked
 * below). The Vivian model of the QEMU build reads the same message, but only its head and right
 * controller. */
#define SIM_LIVE_MAGIC   0x564c5350u    /* "PSLV" */
#define SIM_LIVE_VERSION 1u
#define SIM_LIVE_HEAD    0x1u           /* flags: head pose valid */
#define SIM_LIVE_RCTL    0x2u           /* right controller tracked */
#define SIM_LIVE_GAZE    0x4u           /* gaze valid */
#define SIM_LIVE_RHAND   0x8u           /* right hand tracked */
struct sim_live {
    uint32_t magic, version, seq, flags;
    double head_p[3], head_q[4];        /* q: x y z w */
    double rctl_p[3], rctl_q[4];
    float trigger, squeeze, stick_x, stick_y;
    uint32_t buttons;                   /* SimCtrlInput bit layout */
    float gaze[3];
};
_Static_assert(sizeof(struct sim_live) == 160, "struct sim_live is a wire format");
static int g_live_fd = -1;
static int g_live_have;
static struct sim_live g_live;
static uint64_t g_live_msgs, g_live_bad;

static int live_on(void) { return g_live_fd >= 0 && g_live_have && !g_replay_loaded; }
/* Whether the controller or hand (flag) of side i, 0 left, 1 right, is tracked. */
static int live_tracked(int i, uint32_t flag) { return i == 1 && (g_live.flags & flag); }

static void live_pose(const double p[3], const double q[4], struct sim_pose *o)
{
    memset(o, 0, sizeof *o);
    for (int i = 0; i < 3; i++) {
        o->p[i] = p[i];
        o->q[i] = q[i];
    }
    o->w = q[3];
}

static void sim_trajectory(int64_t t_host, struct sim_pose *o)
{
    if (live_on()) {
        live_pose(g_live.head_p, g_live.head_q, o);
        return;
    }
    const double t = (double)t_host * 1e-9;
    const double yaw = 0.4 * sin(0.3 * t);
    memset(o, 0, sizeof *o);
    o->p[0] = 0.10 * sin(0.5 * t); o->p[1] = 1.60 + 0.02 * sin(2.0 * t); o->p[2] = -0.10 * cos(0.5 * t);
    o->q[1] = sin(yaw / 2.0); o->w = cos(yaw / 2.0);
    o->v[0] = 0.05 * cos(0.5 * t); o->v[1] = 0.04 * cos(2.0 * t); o->v[2] = 0.05 * sin(0.5 * t);
    o->a[0] = -0.025 * sin(0.5 * t); o->a[1] = -0.08 * sin(2.0 * t); o->a[2] = 0.025 * cos(0.5 * t);
    o->om[1] = 0.12 * cos(0.3 * t);     /* body frame = world frame for a single-axis yaw */
    o->al[1] = -0.036 * sin(0.3 * t);
}

/* The queue holds the RAW basis: app = (-y, x, z) of raw, so raw = (app_y, -app_x, app_z). */
#define TO_RAW(dst, a) do { (dst)[0] = (a)[1]; (dst)[1] = -(a)[0]; (dst)[2] = (a)[2]; } while (0)

static void put_six_dof_pose(uint8_t *p, int64_t viv, const struct sim_pose *s)
{
    double rp[3], rq[3];
    TO_RAW(rp, s->p); TO_RAW(rq, s->q);
    put64(p + 0x00, (uint64_t)viv);
    for (int i = 0; i < 3; i++)
        putf64(p + 0x08 + 8 * i, rp[i]);
    putf64(p + 0x20, s->w);              /* w */
    for (int i = 0; i < 3; i++)
        putf64(p + 0x28 + 8 * i, rq[i]); /* x y z */
}

/* t_prev_host: previous element (pose2), 0 = none yet (pose2 = this pose). */
static void pose_encode(uint8_t *el, uint32_t e_sz, int64_t t_host, int64_t t_prev_host)
{
    struct sim_pose cur, prev;
    if (!t_prev_host)
        t_prev_host = t_host;
    sim_trajectory(t_host, &cur);
    sim_trajectory(t_prev_host, &prev);
    const int64_t viv = t_host - g_pose_offset;
    double rv[3], ra[3], rw[3], ral[3];
    TO_RAW(rv, cur.v); TO_RAW(ra, cur.a); TO_RAW(rw, cur.om); TO_RAW(ral, cur.al);

    memset(el, 0, e_sz);
    put64(el + 0x08, (uint64_t)viv);    /* element header timestamp */
    uint8_t *p = el + 0x20;             /* algo_result_t */
    put_six_dof_pose(p, viv, &cur);
    p[0x40] = 1;                        /* status40: pose valid (+0x60 head offset = 0) */
    p[0x41] = 1;                        /* confidence: boolean, 1 = confident */
    put_six_dof_pose(p + 0x70, t_prev_host - g_pose_offset, &prev); /* pose2 = previous frame */
    for (int i = 0; i < 3; i++) {
        putf64(p + 0xe0 + 8 * i, rv[i]);   /* linear velocity */
        putf64(p + 0xf8 + 8 * i, ra[i]);   /* linear acceleration */
        putf64(p + 0x110 + 8 * i, rw[i]);  /* angular velocity (body frame) */
        putf64(p + 0x128 + 8 * i, ral[i]); /* angular acceleration (inferred) */
    }
}
#undef TO_RAW

static int64_t g_pose_prev_t;
static struct sim_pose g_pose_prev;     /* the head pose written last, at g_pose_prev_t */

static int q_write_pose(struct queue *q, int64_t t_host)
{
    if (q->e_sz < 0x190)
        return -1;
    uint32_t wr = le32(q->mem);
    pose_encode(q->mem + 0x40 + (size_t)wr * q->e_sz, q->e_sz, t_host, g_pose_prev_t);
    g_pose_prev_t = t_host;
    sim_trajectory(t_host, &g_pose_prev);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    put32(q->mem, (wr + 1) % q->e_cnt);
    q->produced++;
    if (g_pose_count++ == 0)
        tlog("SIM first-pose %s t_host=%lld", q->name, (long long)t_host);
    return 0;
}

static void pose_tick(void)
{
    if (!g_pose_hz || !g_tracking || g_replay_loaded)
        return;
    struct queue *q = q_find("SlamDataQueue");
    if (!q)
        return;
    int64_t now = mono_ns(), period = 1000000000LL / g_pose_hz;
    if (now < g_pose_next)
        return;
    q_write_pose(q, now);
    g_pose_next = (g_pose_next && now - g_pose_next < period) ? g_pose_next + period : now + period;
}

/* ---------------- other tracking services (monado-pico addition) ----------------
 * Controller, hand, eye, body tracker and keyboard data, written while the matching service
 * (algo id) is STARTed, at COPRO_SIM_POSE_HZ. Element layouts follow pico-copro's parsers
 * (pico_copro.h says which offsets were seen in the vendor binaries and which are inferred);
 * the element sizes are the minimum ones (head + known struct), the real sizes are unknown.
 * The motion is the same as the pico_swan synthetic source (pswan_synth_*), so the driver's
 * [sim] tests can compare against it.
 *
 * "SimCtrlInput" is NOT a vendor queue: controller buttons / sticks do not travel through
 * Vivian on the real device (the vendor reads them from its controller stack), so the
 * simulator invents a queue to feed the driver's input path:
 *   +0x00 u64 vivian ts, +0x08 u32 hand (0 left, 1 right), +0x0c u32 buttons,
 *   +0x10 f32 trigger, +0x14 f32 squeeze, +0x18 f32 stick x, +0x1c f32 stick y, +0x20 u32 battery %,
 *   +0x24 u32 flags (bit 0: the controller is disconnected, the other fields mean nothing). */
#define ALGO_HEAD  0x00200002u
#define ALGO_CTRL  0x00200003u
#define ALGO_HAND  0x00200004u
#define ALGO_TRKR  0x00200006u
#define ALGO_EYE   0x00200007u
#define ALGO_KBD   0x0020000au

static int g_svc_on[16];                /* indexed by the low nibble of the algo id */
static int g_hand_dofae;
static int64_t g_svc_next;
static uint64_t g_svc_count[16];

static void putf32(uint8_t *p, float f) { uint32_t u; memcpy(&u, &f, 4); put32(p, u); }

static uint8_t *q_slot(struct queue *q)
{
    uint8_t *el = q->mem + 0x40 + (size_t)le32(q->mem) * q->e_sz;
    memset(el, 0, q->e_sz);
    return el;
}

static void q_commit(struct queue *q)
{
    __atomic_thread_fence(__ATOMIC_RELEASE);
    put32(q->mem, (le32(q->mem) + 1) % q->e_cnt);
    q->produced++;
}

#define TO_RAW(dst, a) do { (dst)[0] = (a)[1]; (dst)[1] = -(a)[0]; (dst)[2] = (a)[2]; } while (0)

/* algo_result_t with pose, pose2 (dt earlier) and kinematics, raw basis, status 1 / confidence 1. */
static void put_algo_result(uint8_t *p, int64_t t_host, int64_t dt, void (*traj)(int64_t, int, struct sim_pose *),
                            int which)
{
    struct sim_pose cur, prev;
    traj(t_host, which, &cur);
    traj(t_host - dt, which, &prev);
    double rv[3], ra[3], rw[3], ral[3];
    TO_RAW(rv, cur.v); TO_RAW(ra, cur.a); TO_RAW(rw, cur.om); TO_RAW(ral, cur.al);
    put_six_dof_pose(p, t_host - g_pose_offset, &cur);
    p[0x40] = 1;
    p[0x41] = 1;
    put_six_dof_pose(p + 0x70, t_host - dt - g_pose_offset, &prev);
    for (int i = 0; i < 3; i++) {
        putf64(p + 0xe0 + 8 * i, rv[i]);
        putf64(p + 0xf8 + 8 * i, ra[i]);
        putf64(p + 0x110 + 8 * i, rw[i]);
        putf64(p + 0x128 + 8 * i, ral[i]);
    }
}
#undef TO_RAW

/* Controller i (0 left, 1 right), app basis; as pswan_synth_ctrl_trajectory. */
static void ctrl_trajectory(int64_t t_host, int i, struct sim_pose *o)
{
    if (live_on()) {                    /* called only for the one that is tracked, the right one */
        live_pose(g_live.rctl_p, g_live.rctl_q, o);
        return;
    }
    const double t = (double)t_host * 1e-9, s = i ? 1.0 : -1.0;
    const double th = 0.5 * sin(0.6 * t + i);
    memset(o, 0, sizeof *o);
    o->p[0] = s * 0.20 + 0.05 * sin(0.8 * t); o->p[1] = 1.20 + 0.05 * sin(1.3 * t + i);
    o->p[2] = -0.35 + 0.05 * cos(0.8 * t);
    o->v[0] = 0.04 * cos(0.8 * t); o->v[1] = 0.065 * cos(1.3 * t + i); o->v[2] = -0.04 * sin(0.8 * t);
    o->a[0] = -0.032 * sin(0.8 * t); o->a[1] = -0.0845 * sin(1.3 * t + i); o->a[2] = -0.032 * cos(0.8 * t);
    o->q[0] = sin(th / 2.0); o->w = cos(th / 2.0);      /* pitch about X */
    o->om[0] = 0.3 * cos(0.6 * t + i);
    o->al[0] = -0.18 * sin(0.6 * t + i);
}

/* Keyboard: result 0 = keyboard, result 1 = second pose; both at rest. */
static void kbd_trajectory(int64_t t_host, int i, struct sim_pose *o)
{
    (void)t_host;
    memset(o, 0, sizeof *o);
    o->p[0] = 0.1 * i; o->p[1] = 0.75; o->p[2] = -0.40;
    o->w = 1.0;
}

static void trkr_trajectory(int64_t t_host, int i, struct sim_pose *o)
{
    const double t = (double)t_host * 1e-9;
    (void)i;
    memset(o, 0, sizeof *o);
    o->p[0] = 0.1 * sin(t); o->p[1] = 0.90; o->p[2] = -0.20;
    o->v[0] = 0.1 * cos(t); o->a[0] = -0.1 * sin(t);
    o->w = 1.0;
}

static void put_posef(uint8_t *p, const float q[4], const float pos[3])
{
    for (int i = 0; i < 4; i++)
        putf32(p + 4 * i, q[i]);            /* x y z w */
    for (int i = 0; i < 3; i++)
        putf32(p + 16 + 4 * i, pos[i]);
}

/* Hand i (0 left, 1 right), relative to the headset (x right, y up, -z forward);
 * as pswan_synth_hand. Joint order: OpenXR (palm, wrist, thumb x4, four fingers x5). */
static void hand_encode(uint8_t *el, int64_t t_host, int i)
{
    const double t = (double)t_host * 1e-9;
    const float s = i ? 1.0f : -1.0f;
    const float curl = (float)(0.5 + 0.5 * sin(0.5 * t + i));
    const float wrist[3] = { s * 0.15f + 0.02f * (float)sin(0.9 * t), -0.20f + 0.02f * (float)sin(1.1 * t + i),
                             -0.35f };
    const float rz = s * 0.2f;
    const float q[4] = { 0.0f, 0.0f, sinf(rz / 2.0f), cosf(rz / 2.0f) };
    const int64_t viv = t_host - g_pose_offset;
    uint8_t *h = el + 0x20;

    put64(el, (uint64_t)viv);
    put64(el + 8, (uint64_t)t_host);
    uint16_t flags = 1;                                 /* tracked */
    if (curl > 0.9f)
        flags |= 2;                                     /* clicked */
    h[0] = (uint8_t)flags; h[1] = (uint8_t)(flags >> 8);
    put_posef(h + 0x10, q, wrist);                      /* root */
    for (int j = 0; j < 26; j++) {
        float pos[3] = { wrist[0], wrist[1], wrist[2] };
        if (j == 0) {
            pos[2] -= 0.04f;                            /* palm */
        } else if (j >= 2) {
            const int f = j < 6 ? 0 : (j - 6) / 5 + 1;  /* 0 thumb .. 4 little */
            const int k = j < 6 ? j - 2 : (j - 6) % 5;  /* joint along the finger */
            pos[0] += s * (float)(2 - f) * 0.02f;
            pos[1] -= 0.01f * (float)k * curl;
            pos[2] -= 0.03f + 0.025f * (float)k;
        }
        put_posef(h + 0x38 + 0x28 * j, q, pos);
    }
    putf32(h + 0x458, curl);                            /* clickStrength */
    const float aim[3] = { wrist[0], wrist[1] + 0.02f, wrist[2] - 0.05f };
    const float grip[3] = { wrist[0], wrist[1], wrist[2] - 0.04f };
    put_posef(h + 0x45c, q, aim);                       /* pointer */
    putf32(h + 0x478, 1.0f);
    put32(h + 0x47c, 1);                                /* HandConfidence */
    put64(h + 0x4a0, (uint64_t)viv);
    put64(h + 0x4a8, (uint64_t)viv);
    put32(h + 0x4b4, (uint32_t)i);                      /* type */
    put_posef(h + 0xb30, q, aim);
    put_posef(h + 0xb84, q, grip);
}

/* v turned by q (x y z w). */
static void quat_rotate(const double q[4], const double v[3], double o[3])
{
    const double t[3] = { 2.0 * (q[1] * v[2] - q[2] * v[1]), 2.0 * (q[2] * v[0] - q[0] * v[2]),
                          2.0 * (q[0] * v[1] - q[1] * v[0]) };
    o[0] = v[0] + q[3] * t[0] + q[1] * t[2] - q[2] * t[1];
    o[1] = v[1] + q[3] * t[1] + q[2] * t[0] - q[0] * t[2];
    o[2] = v[2] + q[3] * t[2] + q[0] * t[1] - q[1] * t[0];
}

/* Joints of a right hand (OpenXR order) around its wrist, metres, -Z along the fingers, +Y out of
 * the back; pinch 0 open .. 1 tips of thumb and index finger together. grab: the point between the
 * two tips. The numbers are those of hand_joints_local in simulator/psl_sim/world.py. */
static void live_hand_joints(double pinch, double joint[26][3], double grab[3])
{
    static const double thumb[4][3] = { { -0.022, -0.008, -0.022 }, { -0.045, -0.016, -0.052 },
                                        { -0.058, -0.022, -0.082 }, { -0.064, -0.026, -0.106 } };
    static const struct { double x, len[3]; } finger[4] = { { -0.024, { 0.042, 0.026, 0.022 } },
                                                            { -0.004, { 0.046, 0.030, 0.024 } },
                                                            { 0.016, { 0.042, 0.028, 0.023 } },
                                                            { 0.034, { 0.032, 0.020, 0.020 } } };
    /* how far the joints of thumb and index finger go along with their tips */
    static const double thumb_w[4] = { 0.0, 0.35, 0.7, 1.0 }, index_w[5] = { 0.0, 0.2, 0.5, 0.8, 1.0 };
    memset(joint, 0, 26 * sizeof joint[0]);
    joint[0][2] = -0.05;                                /* palm; joint 1, the wrist, is the origin */
    memcpy(joint[2], thumb, sizeof thumb);
    for (int f = 0; f < 4; f++) {
        double (*j)[3] = joint + 6 + 5 * f;
        const double curl = 0.15 + (f ? 0.35 * pinch : 0.0), x = finger[f].x;
        double y = -0.004, z = -0.092;
        j[0][0] = 0.5 * x; j[0][2] = -0.028;
        j[1][0] = x; j[1][1] = y; j[1][2] = z;
        for (int k = 0; k < 3; k++) {
            y -= finger[f].len[k] * sin(curl * (k + 1));
            z -= finger[f].len[k] * cos(curl * (k + 1));
            j[2 + k][0] = x; j[2 + k][1] = y; j[2 + k][2] = z;
        }
    }
    for (int a = 0; a < 3; a++) {
        const double t = joint[5][a], i = joint[10][a];
        grab[a] = 0.5 * (t + i);
        for (int k = 0; k < 4; k++)
            joint[2 + k][a] += thumb_w[k] * pinch * (grab[a] - t);
        for (int k = 0; k < 5; k++)
            joint[6 + k][a] += index_w[k] * pinch * (grab[a] - i);
    }
}

/* Hand i of the live input. The driver puts a hand into the room with the head pose nearest in
 * time: use the one that was written last, and its time. */
static void live_hand_encode(uint8_t *el, int64_t t_host, int i)
{
    const int64_t t = g_pose_prev_t ? g_pose_prev_t : t_host, viv = t - g_pose_offset;
    uint8_t *h = el + 0x20;
    put64(el, (uint64_t)viv);
    put64(el + 8, (uint64_t)t);
    put64(h + 0x4a0, (uint64_t)viv);
    put64(h + 0x4a8, (uint64_t)viv);
    put32(h + 0x4b4, (uint32_t)i);                      /* type */
    if (!live_tracked(i, SIM_LIVE_RHAND) || !g_pose_prev_t)
        return;

    const double pinch = fmin(fmax(g_live.trigger, 0.0), 1.0);
    const double inv[4] = { -g_pose_prev.q[0], -g_pose_prev.q[1], -g_pose_prev.q[2], g_pose_prev.w };
    const double *r = g_live.rctl_q;
    double joint[26][3], grab[3];
    live_hand_joints(pinch, joint, grab);
    /* inv * r: the direction of the hand as the head sees it */
    const float q[4] = { (float)(inv[3] * r[0] + inv[0] * r[3] + inv[1] * r[2] - inv[2] * r[1]),
                         (float)(inv[3] * r[1] + inv[1] * r[3] + inv[2] * r[0] - inv[0] * r[2]),
                         (float)(inv[3] * r[2] + inv[2] * r[3] + inv[0] * r[1] - inv[1] * r[0]),
                         (float)(inv[3] * r[3] - inv[0] * r[0] - inv[1] * r[1] - inv[2] * r[2]) };
    float pos[26][3];
    for (int j = 0; j < 26; j++) {
        double v[3];
        for (int a = 0; a < 3; a++)
            v[a] = joint[j][a] - grab[a];
        quat_rotate(r, v, v);
        for (int a = 0; a < 3; a++)
            v[a] += g_live.rctl_p[a] - g_pose_prev.p[a];
        quat_rotate(inv, v, v);
        for (int a = 0; a < 3; a++)
            pos[j][a] = (float)v[a];
        put_posef(h + 0x38 + 0x28 * j, q, pos[j]);
    }
    h[0] = pinch > 0.9 ? 3 : 1;                         /* tracked, clicked */
    put_posef(h + 0x10, q, pos[1]);                     /* root */
    putf32(h + 0x458, (float)pinch);                    /* clickStrength */
    put_posef(h + 0x45c, q, pos[0]);                    /* pointer: palm pose (simplification) */
    putf32(h + 0x478, 1.0f);
    put32(h + 0x47c, 1);                                /* HandConfidence */
    put_posef(h + 0xb30, q, pos[0]);
    put_posef(h + 0xb84, q, pos[0]);
}

/* Gaze in a headset-fixed frame (x right, y up, +z forward); as pswan_synth_eye. */
static void eye_encode(uint8_t *el, int64_t t_host)
{
    const double t = (double)t_host * 1e-9;
    double g[3] = { 0.2 * sin(0.5 * t), 0.1 * cos(0.7 * t), 1.0 };
    if (live_on()) {
        if (g_live.flags & SIM_LIVE_GAZE) {
            g[0] = g_live.gaze[0]; g[1] = g_live.gaze[1]; g[2] = g_live.gaze[2];
        } else {
            g[0] = 0.0; g[1] = 0.0; g[2] = 1.0;      /* straight ahead */
        }
        if (g[0] * g[0] + g[1] * g[1] + g[2] * g[2] < 1e-12)
            g[2] = 1.0;
    }
    const double n = sqrt(g[0] * g[0] + g[1] * g[1] + g[2] * g[2]);
    const int64_t viv = t_host - g_pose_offset;
    uint8_t *r = el + 0x20;
    put64(el, (uint64_t)viv);
    put64(el + 8, (uint64_t)t_host);
    put64(r, (uint64_t)viv);
    r[0x20d] = 1;                                       /* eye position valid, (0, 0, 0) */
    r[0x21c] = 1;
    for (int i = 0; i < 3; i++)
        putf32(r + 0x220 + 4 * i, (float)(g[i] / n));
    r[0x370] = 1;
    putf32(r + 0x374, 63.0f);
}

static void svc_write(const char *qname, uint32_t algo, uint32_t min, int64_t now, int64_t dt)
{
    struct queue *q = q_find(qname);
    if (!q || q->e_sz < min)
        return;
    const int64_t viv = now - g_pose_offset;
    uint8_t *el;
    if (!strcmp(qname, "HandDataQueue")) {
        for (int i = 0; i < 2; i++) {
            (live_on() ? live_hand_encode : hand_encode)(q_slot(q), now, i);
            q_commit(q);
        }
    } else if (!strcmp(qname, "SimCtrlInput") && live_on()) {
        for (int i = 0; i < 2; i++) {
            const int r = live_tracked(i, SIM_LIVE_RCTL);
            el = q_slot(q);
            put64(el, (uint64_t)viv);
            put32(el + 0x08, (uint32_t)i);
            put32(el + 0x0c, r ? g_live.buttons & 0x1ffu : 0u);
            putf32(el + 0x10, r ? g_live.trigger : 0.0f);
            putf32(el + 0x14, r ? g_live.squeeze : 0.0f);
            putf32(el + 0x18, r ? g_live.stick_x : 0.0f);
            putf32(el + 0x1c, r ? g_live.stick_y : 0.0f);
            put32(el + 0x20, 100u);
            put32(el + 0x24, r ? 0u : 1u);      /* one that is not tracked reads as disconnected */
            q_commit(q);
        }
    } else if (!strcmp(qname, "SimCtrlInput")) {
        for (int i = 0; i < 2; i++) {
            const double ph = (double)now * 1e-9 + 1.5 * i;
            el = q_slot(q);
            put64(el, (uint64_t)viv);
            put32(el + 0x08, (uint32_t)i);
            put32(el + 0x0c, (uint32_t)((uint64_t)(now / 250000000LL) + (uint64_t)i) & 0x1ffu);
            putf32(el + 0x10, (float)(0.5 + 0.5 * sin(ph)));
            putf32(el + 0x14, (float)(0.5 + 0.5 * cos(0.7 * ph)));
            putf32(el + 0x18, (float)(0.8 * cos(ph)));
            putf32(el + 0x1c, (float)(0.8 * sin(ph)));
            put32(el + 0x20, (uint32_t)(80 - 10 * i));
            q_commit(q);
        }
    } else {
        el = q_slot(q);
        put64(el, (uint64_t)viv);
        put64(el + 8, (uint64_t)now);
        if (!strcmp(qname, "ConDataQueue")) {
            for (int i = 0; i < 2; i++)
                if (!live_on() || live_tracked(i, SIM_LIVE_RCTL))   /* an all-zero result: not tracked */
                    put_algo_result(el + (i ? 0x190 : 0x20), now, dt, ctrl_trajectory, i);
        } else if (!strcmp(qname, "KeyboardDataQueue")) {
            put_algo_result(el + 0x20, now, dt, kbd_trajectory, 0);
            put_algo_result(el + 0x190, now, dt, kbd_trajectory, 1);
        } else if (!strcmp(qname, "TrackerDataQueue")) {
            put_algo_result(el + 0x20, now, dt, trkr_trajectory, 0);
            memset(el + 0x20 + 0xe0, 0, 0x188 - 0xe0);  /* only the six_dof part is known */
            memcpy(el + 0x20 + 0x140, "SIM-TRACKER-0", 13);
        } else if (!strcmp(qname, "TrackerBonesQueue")) {
            for (int i = 0; i < 12; i++)
                put64(el + 0x20 + 0xd8 * i, (uint64_t)viv);
        } else if (!strcmp(qname, "EyeDataQueue")) {
            eye_encode(el, now);
        } else if (!strcmp(qname, "EppDataQueue")) {
            put64(el + 0x20, (uint64_t)viv);
            for (int i = 0; i < 2; i++) {
                uint8_t *y = el + 0x28 + 0x48 * i;
                y[0] = 1;
                putf32(y + 0x04 + 8, 15.0f);
            }
        }
        q_commit(q);
    }
    if (g_svc_count[algo & 15]++ == 0)
        tlog("SIM first-data %s t_host=%lld", qname, (long long)now);
}

static void svc_tick(void)
{
    if (!g_pose_hz || g_replay_loaded)
        return;
    int64_t now = mono_ns(), period = 1000000000LL / g_pose_hz;
    if (now < g_svc_next)
        return;
    g_svc_next = (g_svc_next && now - g_svc_next < period) ? g_svc_next + period : now + period;
    if (g_svc_on[ALGO_CTRL & 15]) {
        svc_write("ConDataQueue", ALGO_CTRL, 0x300, now, period);
        svc_write("SimCtrlInput", ALGO_CTRL, 0x40, now, period);
    }
    if (g_svc_on[ALGO_HAND & 15] && g_hand_dofae)
        svc_write("HandDataQueue", ALGO_HAND, 0x1348, now, period);
    if (g_svc_on[ALGO_TRKR & 15]) {
        svc_write("TrackerDataQueue", ALGO_TRKR, 0x1a8, now, period);
        svc_write("TrackerBonesQueue", ALGO_TRKR, 0xa40, now, period);
    }
    if (g_svc_on[ALGO_EYE & 15]) {
        svc_write("EyeDataQueue", ALGO_EYE, 0x480, now, period);
        svc_write("EppDataQueue", ALGO_EYE, 0xb8, now, period);
    }
    if (g_svc_on[ALGO_KBD & 15])
        svc_write("KeyboardDataQueue", ALGO_KBD, 0x300, now, period);
}

static int svc_any_on(void)
{
    for (int i = 0; i < 16; i++)
        if (g_svc_on[i])
            return 1;
    return 0;
}

static uint32_t queue_elem_size(const char *name)
{
    static const struct { const char *name; uint32_t e_sz; } tab[] = {
        { "SlamDataQueue", 0x190 },   { "ConDataQueue", 0x300 },      { "HandDataQueue", 0x1348 },
        { "TrackerDataQueue", 0x1a8 }, { "TrackerBonesQueue", 0xa40 }, { "EyeDataQueue", 0x480 },
        { "EppDataQueue", 0xb8 },     { "KeyboardDataQueue", 0x300 },
    };
    for (size_t i = 0; i < sizeof tab / sizeof tab[0]; i++)
        if (!strcmp(tab[i].name, name))
            return tab[i].e_sz;
    return 0x100;
}

/* ---------------- recording replay (simulator/docs/backend-replay.md) ----------------
 * COPRO_SIM_REPLAY=<replay.bin> loads the input streams of a recording. The fixed generators
 * above are then off and the head, controller, hand and eye queues carry the recording:
 *   frame-stepped pack: nothing is written until the AP side sends PSL_SIM_CMD_STEP; each step
 *     makes the next display frame current (simulation time (frame - 1) * interval) and writes
 *     every record up to that time that a STARTed service has not written yet.
 *   realtime pack: simulation time 0 is the moment the first PSL_SIM_CMD_STEP arrives (the
 *     AP side says "go"); from then on records are written when the host clock reaches them.
 * Truth -> queue (the arithmetic is shared with other back ends, see psl_replay.h): room
 * frame -> RAW basis; angular velocity and acceleration from the room frame to the body
 * frame; hand poses relative to the head pose of the same simulation time; gaze into the
 * +z-forward frame the driver assumes.
 * IMU samples go to the copro_sensor ring (above) for the sensor types that are switched on. */
#ifdef COPRO_SIM_REPLAY
#define PSL_REPLAY_IMPLEMENTATION
#include "psl_replay.h"
#include "psl_simclock.h"

static struct psl_replay g_rp;
static int g_rp_on;
static uint64_t g_rp_frame;                 /* display frame current (0 = none yet) */
static int64_t g_rp_epoch;                  /* realtime: host time of simulation time 0 */
static uint64_t g_rp_done[PSL_REPLAY_STREAM_MAX]; /* records already written, per stream */
static uint64_t g_rp_steps, g_rp_outputs;
/* Scheduled events (scenario stream), applied when their time is reached. */
static float g_rp_temperature = 30.0f;      /* reported in IMU events, degrees C */
static uint64_t g_rp_throttle = 1;          /* refresh the tracking queues every N-th frame */
static uint32_t g_rp_ipd_um;                /* hardware IPD, 0 = none reported */
static int g_rp_asleep;
static uint64_t g_rp_pub_frame;             /* frame of the last tracking queue refresh */
static int64_t g_rp_pub_time = -1;          /* realtime packs: time of the last refresh */

static int rp_frame_mode(void) { return g_rp_on && g_rp.advance == PSL_REPLAY_ADVANCE_FRAME; }

static int64_t rp_viv(int64_t t)
{
    return rp_frame_mode() ? t + PSL_SIM_VIVIAN_BASE_NS : g_rp_epoch + t - g_pose_offset;
}

/* six_dof pose at p: timestamp, position, quaternion (w x y z), all RAW basis. */
static void rp_six_dof(uint8_t *p, int64_t viv, const struct psl_replay_raw *r)
{
    put64(p, (uint64_t)viv);
    for (int i = 0; i < 3; i++)
        putf64(p + 0x08 + 8 * i, r->pos[i]);
    for (int i = 0; i < 4; i++)
        putf64(p + 0x20 + 8 * i, r->quat_wxyz[i]);
}

static void rp_algo_result(uint8_t *p, const struct psl_replay_raw *cur, int64_t viv,
                           const struct psl_replay_raw *prev, int64_t viv_prev)
{
    rp_six_dof(p, viv, cur);
    p[0x40] = 1;
    p[0x41] = 1;
    rp_six_dof(p + 0x70, viv_prev, prev);
    for (int i = 0; i < 3; i++) {
        putf64(p + 0xe0 + 8 * i, cur->lin_vel[i]);
        putf64(p + 0xf8 + 8 * i, cur->lin_acc[i]);
        putf64(p + 0x110 + 8 * i, cur->ang_vel[i]);
        putf64(p + 0x128 + 8 * i, cur->ang_acc[i]);
    }
}

static void rp_first(const char *qname, int stream, int64_t t)
{
    if (g_rp_done[stream] == 0)
        tlog("SIM replay first-data %s sim_t=%lld", qname, (long long)t);
}

/* Newest head record at or before t, NULL when there is none. */
static const struct psl_replay_head *rp_head_at(int64_t t, uint64_t *n_out)
{
    const uint64_t n = psl_replay_upto(&g_rp, PSL_REPLAY_HEAD, t);
    if (n_out)
        *n_out = n;
    return n ? psl_replay_record(&g_rp, PSL_REPLAY_HEAD, n - 1) : NULL;
}

static void rp_write_head(int64_t t)
{
    uint64_t n;
    const struct psl_replay_head *c = rp_head_at(t, &n);
    struct queue *q = q_find("SlamDataQueue");
    if (!c || n == g_rp_done[PSL_REPLAY_HEAD] || !g_tracking || !q || q->e_sz < 0x190)
        return;
    const struct psl_replay_head *pv = n >= 2 ? psl_replay_record(&g_rp, PSL_REPLAY_HEAD, n - 2) : c;
    struct psl_replay_raw cur, prev;
    psl_replay_to_raw(c->p, c->q, c->v, c->w, c->a, c->dw, &cur);
    psl_replay_to_raw(pv->p, pv->q, pv->v, pv->w, pv->a, pv->dw, &prev);
    uint8_t *el = q_slot(q);
    put64(el + 0x08, (uint64_t)rp_viv(c->t));
    rp_algo_result(el + 0x20, &cur, rp_viv(c->t), &prev, rp_viv(pv->t));
    el[0x20 + 0x41] = c->tracked ? 1 : 0;   /* confidence: 0 while head tracking is lost */
    q_commit(q);
    rp_first(q->name, PSL_REPLAY_HEAD, c->t);
    g_rp_done[PSL_REPLAY_HEAD] = n;
    g_pose_count++;
}

static void rp_write_controllers(int64_t t)
{
    const uint64_t n = psl_replay_upto(&g_rp, PSL_REPLAY_CONTROLLERS, t);
    struct queue *q = q_find("ConDataQueue"), *qi = q_find("SimCtrlInput");
    if (!n || n == g_rp_done[PSL_REPLAY_CONTROLLERS] || !g_svc_on[ALGO_CTRL & 15] || !q || q->e_sz < 0x300)
        return;
    const struct psl_replay_controllers *c = psl_replay_record(&g_rp, PSL_REPLAY_CONTROLLERS, n - 1);
    const struct psl_replay_controllers *pv = n >= 2 ? psl_replay_record(&g_rp, PSL_REPLAY_CONTROLLERS, n - 2) : c;
    const int64_t viv = rp_viv(c->t);
    uint8_t *el = q_slot(q);
    put64(el, (uint64_t)viv);
    put64(el + 8, (uint64_t)viv);
    for (int i = 0; i < 2; i++) {
        if (!(c->ctrl[i].flags & PSL_REPLAY_CTRL_TRACKED))
            continue;                       /* all-zero result: this controller is not tracked */
        const int prev_tracked = (pv->ctrl[i].flags & PSL_REPLAY_CTRL_TRACKED) != 0;
        const struct psl_replay_controller *pc = prev_tracked ? &pv->ctrl[i] : &c->ctrl[i];
        struct psl_replay_raw cur, prev;
        psl_replay_to_raw(c->ctrl[i].p, c->ctrl[i].q, c->ctrl[i].v, c->ctrl[i].w, NULL, NULL, &cur);
        psl_replay_to_raw(pc->p, pc->q, pc->v, pc->w, NULL, NULL, &prev);
        rp_algo_result(el + (i ? 0x190 : 0x20), &cur, viv, &prev, prev_tracked ? rp_viv(pv->t) : viv);
    }
    q_commit(q);
    for (int i = 0; qi && i < 2; i++) {
        el = q_slot(qi);
        put64(el, (uint64_t)viv);
        put32(el + 0x08, (uint32_t)i);
        put32(el + 0x0c, c->ctrl[i].buttons & 0x1ffu);
        putf32(el + 0x10, (float)c->ctrl[i].trigger);
        putf32(el + 0x14, (float)c->ctrl[i].squeeze);
        putf32(el + 0x18, (float)c->ctrl[i].stick[0]);
        putf32(el + 0x1c, (float)c->ctrl[i].stick[1]);
        put32(el + 0x20, 100);
        put32(el + 0x24, (c->ctrl[i].flags & PSL_REPLAY_CTRL_CONNECTED) ? 0u : 1u);   /* bit 0: disconnected */
        q_commit(qi);
    }
    rp_first(q->name, PSL_REPLAY_CONTROLLERS, c->t);
    g_rp_done[PSL_REPLAY_CONTROLLERS] = n;
    g_svc_count[ALGO_CTRL & 15]++;
}

static void rp_rel_posef(uint8_t *out, const struct psl_replay_head *h, const double pose[7])
{
    float q[4], pos[3];
    psl_replay_rel_posef(h, pose, q, pos);
    put_posef(out, q, pos);
}

static void rp_write_hands(int64_t t)
{
    const uint64_t n = psl_replay_upto(&g_rp, PSL_REPLAY_HANDS, t);
    struct queue *q = q_find("HandDataQueue");
    if (!n || n == g_rp_done[PSL_REPLAY_HANDS] || !g_svc_on[ALGO_HAND & 15] || !g_hand_dofae || !q ||
        q->e_sz < 0x1348)
        return;
    const struct psl_replay_hands *c = psl_replay_record(&g_rp, PSL_REPLAY_HANDS, n - 1);
    const struct psl_replay_head *head = rp_head_at(c->t, NULL);
    if (!head)
        return;
    const int64_t viv = rp_viv(c->t);
    for (int i = 0; i < 2; i++) {
        const struct psl_replay_hand *hd = &c->hand[i];
        uint8_t *el = q_slot(q), *h = el + 0x20;
        put64(el, (uint64_t)viv);
        put64(el + 8, (uint64_t)viv);
        put64(h + 0x4a0, (uint64_t)viv);
        put64(h + 0x4a8, (uint64_t)viv);
        put32(h + 0x4b4, (uint32_t)i);              /* type */
        if (hd->tracked) {
            uint16_t flags = 1;                     /* tracked */
            if (hd->pinch > 0.9)
                flags |= 2;                         /* clicked */
            h[0] = (uint8_t)flags;
            h[1] = (uint8_t)(flags >> 8);
            rp_rel_posef(h + 0x10, head, hd->wrist);
            for (int j = 0; j < PSL_REPLAY_HAND_JOINTS; j++)
                rp_rel_posef(h + 0x38 + 0x28 * j, head, hd->joints[j]);
            putf32(h + 0x458, (float)hd->pinch);    /* clickStrength */
            rp_rel_posef(h + 0x45c, head, hd->joints[0]);   /* pointer: palm pose (simplification) */
            putf32(h + 0x478, 1.0f);
            put32(h + 0x47c, 1);                    /* HandConfidence */
            rp_rel_posef(h + 0xb30, head, hd->joints[0]);
            rp_rel_posef(h + 0xb84, head, hd->joints[0]);
        }
        q_commit(q);
    }
    rp_first(q->name, PSL_REPLAY_HANDS, c->t);
    g_rp_done[PSL_REPLAY_HANDS] = n;
    g_svc_count[ALGO_HAND & 15]++;
}

static void rp_write_gaze(int64_t t)
{
    const uint64_t n = psl_replay_upto(&g_rp, PSL_REPLAY_GAZE, t);
    struct queue *q = q_find("EyeDataQueue");
    if (!n || n == g_rp_done[PSL_REPLAY_GAZE] || !g_svc_on[ALGO_EYE & 15] || !q || q->e_sz < 0x480)
        return;
    const struct psl_replay_gaze *c = psl_replay_record(&g_rp, PSL_REPLAY_GAZE, n - 1);
    const int64_t viv = rp_viv(c->t);
    uint8_t *el = q_slot(q), *r = el + 0x20;
    put64(el, (uint64_t)viv);
    put64(el + 8, (uint64_t)viv);
    put64(r, (uint64_t)viv);
    r[0x20d] = 1;                                   /* eye position valid, (0, 0, 0) */
    if (c->valid) {
        r[0x21c] = 1;
        float wire[3];
        psl_replay_gaze_wire(c, wire);              /* +z forward on the wire */
        for (int i = 0; i < 3; i++)
            putf32(r + 0x220 + 4 * i, wire[i]);
    }
    r[0x370] = 1;
    putf32(r + 0x374, 63.0f);
    q_commit(q);
    rp_first(q->name, PSL_REPLAY_GAZE, c->t);
    g_rp_done[PSL_REPLAY_GAZE] = n;
    g_svc_count[ALGO_EYE & 15]++;
}

/* Every IMU record up to t that has not been written yet: one accelerometer and one
 * gyroscope event each (in that order), values as recorded (headset frame, m/s^2 and rad/s:
 * the axes and units of the real sensor events are not known). */
static void rp_write_imu(int64_t t)
{
    const uint64_t n = psl_replay_upto(&g_rp, PSL_REPLAY_IMU, t);
    for (uint64_t i = g_rp_done[PSL_REPLAY_IMU]; i < n; i++) {
        const struct psl_replay_imu *m = psl_replay_record(&g_rp, PSL_REPLAY_IMU, i);
        const float acc[3] = { (float)m->acc[0], (float)m->acc[1], (float)m->acc[2] };
        const float gyro[3] = { (float)m->gyro[0], (float)m->gyro[1], (float)m->gyro[2] };
        sensor_write(1, rp_viv(m->t), acc, g_rp_temperature);
        sensor_write(2, rp_viv(m->t), gyro, g_rp_temperature);
    }
    g_rp_done[PSL_REPLAY_IMU] = n;
}

/* Scheduled events whose time has come. */
static void rp_scenario(int64_t t)
{
    const uint64_t n = psl_replay_upto(&g_rp, PSL_REPLAY_SCENARIO, t);
    for (uint64_t i = g_rp_done[PSL_REPLAY_SCENARIO]; i < n; i++) {
        const struct psl_replay_scenario *e = psl_replay_record(&g_rp, PSL_REPLAY_SCENARIO, i);
        switch (e->code) {
        case PSL_REPLAY_EV_THERMAL: g_rp_temperature = (float)e->value[0]; break;
        case PSL_REPLAY_EV_THROTTLE: g_rp_throttle = e->value[0] >= 1.0 ? (uint64_t)e->value[0] : 1; break;
        case PSL_REPLAY_EV_IPD: g_rp_ipd_um = (uint32_t)(e->value[0] * 1000.0 + 0.5); break;
        case PSL_REPLAY_EV_SLEEP: g_rp_asleep = 1; break;
        case PSL_REPLAY_EV_WAKE: g_rp_asleep = 0; break;
        default: break;
        }
        tlog("SIM replay scenario t=%lld code=%u value=%.9g frame=%llu", (long long)e->t, e->code, e->value[0],
             (unsigned long long)g_rp_frame);
    }
    g_rp_done[PSL_REPLAY_SCENARIO] = n;
}

/* Everything that exists at simulation time t. Scheduled events first, then the sensor ring,
 * then the tracking queues - unless a throttle says this frame brings no new tracking data. */
static void rp_publish(int64_t t)
{
    rp_scenario(t);
    rp_write_imu(t);
    if (rp_frame_mode()) {
        if (g_rp_pub_frame && g_rp_frame - g_rp_pub_frame < g_rp_throttle)
            return;
        g_rp_pub_frame = g_rp_frame;
    } else {
        if (g_rp_pub_time >= 0 && t - g_rp_pub_time < (int64_t)(g_rp_throttle * g_rp.frame_interval_ns))
            return;
        g_rp_pub_time = t;
    }
    rp_write_head(t);                   /* head first: hand poses are relative to it */
    rp_write_controllers(t);
    rp_write_hands(t);
    rp_write_gaze(t);
}

/* Realtime packs: called from the main loop. */
static void rp_tick(void)
{
    if (!g_rp_on || rp_frame_mode() || !g_tracking)
        return;
    const int64_t now = mono_ns();
    if (!g_rp_epoch)
        return;                         /* not started yet */
    if (now - g_rp_epoch <= (int64_t)g_rp.duration_ns)
        rp_publish(now - g_rp_epoch);
}

/* PSL_SIM_CMD_*: fills the reply payload, returns its length. */
static size_t rp_command(uint32_t cmd, uint32_t arg0, uint32_t arg1, const uint8_t *payload, size_t n,
                         uint8_t *out)
{
    if (cmd == PSL_SIM_CMD_INFO) {
        struct psl_sim_info info = { .status = g_rp_on ? PSL_SIM_OK : PSL_SIM_NO_RECORDING };
        if (g_rp_on) {
            info.advance = g_rp.advance;
            info.frame_interval_ns = g_rp.frame_interval_ns;
            info.frames = g_rp.frames;
            info.duration_ns = g_rp.duration_ns;
            info.frame = g_rp_frame;
            info.sim_time_ns = g_rp_frame ? psl_replay_frame_time(&g_rp, g_rp_frame) : 0;
            info.epoch_host_ns = g_rp_epoch;
            memcpy(info.inputs_sha256, g_rp.inputs_sha256, 32);
        }
        memcpy(out, &info, sizeof info);
        tlog("SIM replay info status=%u frame=%llu", info.status, (unsigned long long)info.frame);
        return sizeof info;
    }
    if (cmd == PSL_SIM_CMD_STEP) {
        struct psl_sim_step st = { .status = PSL_SIM_OK };
        if (!g_rp_on) {
            st.status = PSL_SIM_NO_RECORDING;
        } else if (!rp_frame_mode()) {
            /* Realtime: the first step starts the clock, later ones are refused. */
            if (g_rp_epoch) {
                st.status = PSL_SIM_NOT_FRAME;
            } else {
                g_rp_epoch = mono_ns();
                st.vivian_ns = rp_viv(0);
                tlog("SIM replay started (realtime)");
            }
        } else {
            for (uint32_t k = 0; k < (arg0 ? arg0 : 1); k++) {
                if (g_rp_frame >= g_rp.frames) {
                    st.status = PSL_SIM_END;
                    break;
                }
                g_rp_frame++;
                g_rp_steps++;
                rp_publish(psl_replay_frame_time(&g_rp, g_rp_frame));
            }
            st.frame = g_rp_frame;
            st.sim_time_ns = g_rp_frame ? psl_replay_frame_time(&g_rp, g_rp_frame) : 0;
            st.vivian_ns = rp_viv(st.sim_time_ns);
            st.ipd_um = g_rp_ipd_um;
        }
        memcpy(out, &st, sizeof st);
        if (st.status != PSL_SIM_OK || g_rp_frame <= 3 || g_rp_frame == g_rp.frames)
            tlog("SIM replay step n=%u -> status=%u frame=%llu sim_t=%lld", arg0, st.status,
                 (unsigned long long)st.frame, (long long)st.sim_time_ns);
        return sizeof st;
    }
    if (cmd == PSL_SIM_CMD_OUTPUT && n >= sizeof(struct psl_sim_output)) {
        struct psl_sim_output o;
        memcpy(&o, payload, sizeof o);
        g_rp_outputs++;
        tlog("SIM replay output kind=%u target=%u frame=%llu values=%.9g %.9g %.9g %.9g", arg0, arg1,
             (unsigned long long)g_rp_frame, o.value[0], o.value[1], o.value[2], o.value[3]);
        return 0;
    }
    tlog("SIM replay unknown-command 0x%x", cmd);
    return 0;
}

static void rp_load(const char *path)
{
    int e = psl_replay_open(&g_rp, path);
    if (e < 0) {
        fprintf(stderr, "copro-sim: cannot load replay pack %s: %s\n", path, strerror(-e));
        exit(1);
    }
    g_rp_on = 1;
    char h[65];
    hex(h, sizeof h, g_rp.inputs_sha256, 32);
    tlog("SIM replay loaded inputs=%s advance=%s interval=%llu frames=%llu head=%llu ctrl=%llu hands=%llu gaze=%llu",
         h, rp_frame_mode() ? "frame" : "realtime", (unsigned long long)g_rp.frame_interval_ns,
         (unsigned long long)g_rp.frames, (unsigned long long)psl_replay_count(&g_rp, PSL_REPLAY_HEAD),
         (unsigned long long)psl_replay_count(&g_rp, PSL_REPLAY_CONTROLLERS),
         (unsigned long long)psl_replay_count(&g_rp, PSL_REPLAY_HANDS),
         (unsigned long long)psl_replay_count(&g_rp, PSL_REPLAY_GAZE));
}
#define RP_ON() g_rp_on
#else
#define RP_ON() 0
#endif /* COPRO_SIM_REPLAY */

/* ---------------- endpoints ---------------- */

static int ept_by_addr(uint32_t addr)
{
    for (int i = 0; i < g_next_ept; i++)
        if (g_ept[i].used && !g_ept[i].destroyed && g_ept[i].addr == addr)
            return i;
    return -1;
}

static int ept_by_name(const char *name)
{
    for (int i = 0; i < g_next_ept; i++)
        if (g_ept[i].used && !g_ept[i].destroyed && strcmp(g_ept[i].name, name) == 0)
            return i;
    return -1;
}

static void sysfs_ept(int id, int create)
{
    char p[800];
    snprintf(p, sizeof p, "%s/sysfs/literpc_ctrl0/literpc%d", g_dir, id);
    if (create) {
        mkdirs(p);
        char f[900], v[160];
        snprintf(f, sizeof f, "%s/ept_name", p);
        snprintf(v, sizeof v, "%s\n", g_ept[id].name);
        write_file(f, v);
        snprintf(p, sizeof p, "%s/sysfs/literpc%d", g_dir, id);
        mkdirs(p);
        snprintf(f, sizeof f, "%s/addr", p);
        snprintf(v, sizeof v, "%u\n", g_ept[id].addr);
        write_file(f, v);
    } else {
        char f[900];
        snprintf(f, sizeof f, "%s/ept_name", p);
        unlink(f);
        rmdir(p);
        snprintf(p, sizeof p, "%s/sysfs/literpc%d", g_dir, id);
        snprintf(f, sizeof f, "%s/addr", p);
        unlink(f);
        rmdir(p);
    }
}

/* Deliver a message to an endpoint the way copro_literpc does: {src, dst, wire...}. */
static void deliver(int to, uint32_t src, const uint8_t *wire, size_t wlen, const char *why)
{
    uint8_t buf[BUF_MAX];
    put32(buf, src);
    put32(buf + 4, g_ept[to].addr);
    memcpy(buf + 8, wire, wlen);
    char h[200];
    hex(h, sizeof h, wire + 8, wlen > 8 + 64 ? 64 : wlen - 8);
    int seq = g_ept[to].seq_set ? (uint8_t)(wire[0] - g_ept[to].seq_base) : -1;
    tlog("RX ept#%d src=0x%x seq=+%d len=%zu %s data=%s", to, src, seq, wlen - 8, why, h);
    if (g_ept[to].data_fd >= 0)
        send(g_ept[to].data_fd, buf, wlen + 8, MSG_NOSIGNAL);
}

static void reply_from(uint32_t svc, int to, const uint8_t *req_wire, const uint8_t *data, size_t n,
                       const char *why)
{
    uint8_t wire[BUF_MAX];
    memset(wire, 0, 8);
    wire[0] = req_wire[0];              /* echo seqno */
    memcpy(wire + 8, data, n);
    deliver(to, svc, wire, 8 + n, why);
}

static uint32_t ns_lookup(const char *name)
{
    if (!strcmp(name, "brpc_tracking_svr"))
        return ADDR_TRK;
    if (!strcmp(name, "brpc_eye_tracking_svr"))
        return ADDR_EYE;
    if (!strcmp(name, "sim_ctl_svr"))
        return ADDR_SIMCTL;
    char svr[160];
    snprintf(svr, sizeof svr, "svr-%s", name);
    int e = ept_by_name(svr);
    return e >= 0 ? g_ept[e].addr : ADDR_ANY;
}

static void svc_tracking(uint32_t svc, int from, const uint8_t *wire, size_t wlen)
{
    const uint8_t *p = wire + 8;
    size_t n = wlen - 8;
    uint8_t rsp[24 + 0x80] = {0};
    size_t rsp_len = 24;
    if (n < 16 || le32(p) != 0x1234abcd) {
        tlog("TRK bad-request len=%zu", n);
        return;
    }
    uint32_t len = le32(p + 4), id = le32(p + 8), cmd = le32(p + 12);
    char h[700];
    hex(h, sizeof h, p + 16, n > 16 + 160 ? 160 : n - 16);
    tlog("TRK cmd=0x%x len=0x%x id=0x%x body=%s", cmd, len, id, h);
    if (cmd == 0x23 && n >= 0x5c) {
        char qn[34] = {0};
        memcpy(qn, p + 0x18, 33);
        uint32_t type = le32(p + 0x10), chan = le32(p + 0x58);
        tlog("TRK create-data-channel type=0x%x name=%s channel=0x%x", type, qn, chan);
        q_create(qn, queue_elem_size(qn), 16);
    }
    if ((cmd == 0x0a || cmd == 0x0b) && id == ALGO_HEAD) {
        g_tracking = cmd == 0x0a;
        g_pose_next = 0;
        g_pose_prev_t = 0; /* no stale pose2 across STOP/START */
        tlog("TRK tracking %s (poses so far %llu)", g_tracking ? "started" : "stopped",
             (unsigned long long)g_pose_count);
    } else if (cmd == 0x0a || cmd == 0x0b) {
        g_svc_on[id & 15] = cmd == 0x0a;
        if (id == ALGO_CTRL && cmd == 0x0a)
            q_create("SimCtrlInput", 0x40, 32);     /* simulator-only, see above */
        tlog("TRK service 0x%x %s arg0=%u arg1=%u (elements so far %llu)", id,
             cmd == 0x0a ? "started" : "stopped", n >= 0x18 ? le32(p + 0x10) : 0,
             n >= 0x18 ? le32(p + 0x14) : 0, (unsigned long long)g_svc_count[id & 15]);
    }
    if (id == ALGO_HAND && (cmd == 0x9002 || cmd == 0x9003)) {
        g_hand_dofae = cmd == 0x9002;
        tlog("TRK hand dofae %s", g_hand_dofae ? "on" : "off");
    }
    if (id == ALGO_EYE && cmd == 0x24 && n >= 0x18 && le32(p + 0x10) == 3) {
        for (int i = 0; i < 0x5e; i++)              /* lens info: format unknown, made-up bytes */
            rsp[24 + i] = (uint8_t)(0x40 + i);
        rsp_len = 24 + 0x5e;
        tlog("TRK eye lens-info");
    }
#ifdef COPRO_SIM_REPLAY
    if (id == PSL_SIM_ALGO_ID)
        rsp_len = 24 + rp_command(cmd, n >= 0x18 ? le32(p + 0x10) : 0, n >= 0x18 ? le32(p + 0x14) : 0,
                                  p + 0x18, n >= 0x18 ? n - 0x18 : 0, rsp + 24);
#endif
    put32(rsp, 0x1234abcd);
    put32(rsp + 4, (uint32_t)rsp_len);
    put32(rsp + 8, id);
    put32(rsp + 12, rsp_len > 24 ? 0 : cmd);        /* long replies carry a result code here */
    reply_from(svc, from, wire, rsp, rsp_len, "trk-reply");
}

static void svc_simctl(int from, const uint8_t *wire, size_t wlen)
{
    char cmd[1100] = {0};
    size_t n = wlen - 8;
    memcpy(cmd, wire + 8, n < sizeof cmd - 1 ? n : sizeof cmd - 1);
    char out[1100];
    int outlen;
    char a1[64] = {0}, a2[1000] = {0};
    unsigned cnt = 0;

    if (sscanf(cmd, "produce %63s %u", a1, &cnt) == 2) {
        struct queue *q = q_find(a1);
        if (q)
            q_produce(q, cnt);
        outlen = snprintf(out, sizeof out, q ? "ok %u" : "no-queue", cnt);
        tlog("SIMCTL produce %s %u -> %s", a1, cnt, q ? "ok" : "no-queue");
    } else if (sscanf(cmd, "pose %63s %u", a1, &cnt) == 2) {
        struct queue *q = q_find(a1);
        int ok = q != NULL;
        int64_t now = mono_ns();
        for (unsigned k = 0; ok && k < cnt; k++)
            ok = q_write_pose(q, now - (int64_t)(cnt - 1 - k) * 2000000LL) == 0;
        outlen = snprintf(out, sizeof out, ok ? "ok %u" : "fail", cnt);
        tlog("SIMCTL pose %s %u -> %s", a1, cnt, ok ? "ok" : "fail");
    } else if (sscanf(cmd, "call %63s %999[^\n]", a1, a2) == 2) {
        char svr[80];
        snprintf(svr, sizeof svr, "svr-%s", a1);
        int s = ept_by_name(svr);
        outlen = snprintf(out, sizeof out, "no-server");
        if (s >= 0 && g_ept[s].data_fd >= 0) {
            uint8_t req[BUF_MAX] = {0};
            req[0] = 0x33;
            size_t l = strlen(a2);
            memcpy(req + 8, a2, l);
            g_ept[s].seq_set = 1;
            g_ept[s].seq_base = 0x33;
            deliver(s, ADDR_CALLER, req, 8 + l, "sim-call");
            struct pollfd pf = { g_ept[s].data_fd, POLLIN, 0 };
            if (poll(&pf, 1, 3000) == 1) {
                uint8_t r[BUF_MAX];
                ssize_t rn = recv(g_ept[s].data_fd, r, sizeof r, 0);
                if (rn >= 16) {
                    char h[300];
                    hex(h, sizeof h, r + 16, (size_t)rn - 16 > 100 ? 100 : (size_t)rn - 16);
                    tlog("TX ept#%d dst=0x%x seq=+%d rsv=%s len=%zd data=%s", s, le32(r + 4),
                         (uint8_t)(r[8] - 0x33), (le32(r + 9) | le32(r + 12)) ? "nonzero" : "0",
                         rn - 16, h);
                    outlen = snprintf(out, sizeof out, "reply:%.*s", (int)(rn - 16), (char *)r + 16);
                }
            } else {
                tlog("SIMCTL call %s: no reply", a1);
            }
        }
    } else if (sscanf(cmd, "state %63s %u", a1, &cnt) == 2) {
        int idx = atoi(a1);
        if (idx >= 0 && idx < 4)
            g_state[idx] = cnt;
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
        tlog("SIMCTL state[%d]=%u users=%u", idx, cnt, g_state[3]);
        outlen = snprintf(out, sizeof out, "ok");
    } else if (!strncmp(cmd, "echo ", 5)) {
        outlen = snprintf(out, sizeof out, "%s", cmd + 5);
    } else {
        outlen = snprintf(out, sizeof out, "unknown");
    }
    reply_from(ADDR_SIMCTL, from, wire, (uint8_t *)out, (size_t)outlen, "simctl-reply");
}

static void ept_write(int e, const uint8_t *buf, ssize_t n)
{
    if (n < 16) {
        tlog("TX ept#%d short-write %zd", e, n);
        return;
    }
    uint32_t usrc = le32(buf), dst = le32(buf + 4);
    const uint8_t *wire = buf + 8;
    size_t wlen = (size_t)n - 8;
    if (!g_ept[e].seq_set) {
        g_ept[e].seq_set = 1;
        g_ept[e].seq_base = wire[0];
    }
    int rsv = 0;
    for (int i = 1; i < 8; i++)
        rsv |= wire[i];
    char h[300];
    hex(h, sizeof h, wire + 8, wlen - 8 > 100 ? 100 : wlen - 8);
    tlog("TX ept#%d usrc=0x%x dst=0x%x seq=+%u rsv=%s len=%zu data=%s", e, usrc, dst,
         (uint8_t)(wire[0] - g_ept[e].seq_base), rsv ? "nonzero" : "0", wlen - 8, h);

    if (dst == ADDR_NS) {
        char name[64] = {0};
        memcpy(name, wire + 8, wlen - 8 < 63 ? wlen - 8 : 63);
        uint32_t a = ns_lookup(name);
        uint8_t r[4];
        put32(r, a);
        tlog("NS lookup %s -> 0x%x", name, a);
        reply_from(ADDR_NS, e, wire, r, 4, "ns-reply");
    } else if (dst == ADDR_TRK || dst == ADDR_EYE) {
        svc_tracking(dst, e, wire, wlen);
    } else if (dst == ADDR_SIMCTL) {
        svc_simctl(e, wire, wlen);
    } else {
        int t = ept_by_addr(dst);
        if (t >= 0)
            deliver(t, g_ept[e].addr, wire, wlen, "routed");
        else
            tlog("DROP ept#%d dst=0x%x", e, dst);
    }
}

/* ---------------- control requests ---------------- */

static void ctl_request(struct conn *c, struct sim_msg *m)
{
    if (m->type == SIM_OPEN) {
        int ok = 0;
        if (m->a == SIM_DEV_CTRL)
            ok = m->b == 0;
        else if (m->a == SIM_DEV_EPT)
            ok = m->b >= 0 && m->b < g_next_ept && g_ept[m->b].used && !g_ept[m->b].destroyed;
        else if (m->a == SIM_DEV_LQ || m->a == SIM_DEV_SENSOR)
            ok = 1;
        tlog("OPEN %s#%d -> %s", kind_name(m->a), m->b, ok ? "ok" : "ENOENT");
        c->kind = m->a;
        c->id = m->b;
        m->a = ok ? 0 : -ENOENT;
        if (ok) {
            m->u1 = g_next_token++;
            for (int i = 0; i < MAX_CONN; i++)
                if (!g_pend[i].token) {
                    g_pend[i] = (struct pending){ m->u1, c->kind, c->id };
                    break;
                }
        }
        return;
    }
    if (m->type == SIM_LOG) {
        m->data[sizeof m->data - 1] = 0;
        char *t = (char *)m->data;
        size_t L = strlen(t);
        while (L > 0 && t[L - 1] == '/')
            t[--L] = 0;                    /* "dir/" and "dir" are the same directory */
        tlog("%s", t);
        m->a = 0;
        return;
    }
    if (m->type == SIM_CLOSE) {
        tlog("CLOSE %s#%d", kind_name(c->kind), c->id);
        m->a = 0;
        return;
    }
    if (m->type == SIM_MMAP) {
        long off = (long)m->u2;
        m->a = -EINVAL;
        if (c->kind == SIM_DEV_SENSOR) {
            if (off == 0 && m->u1 <= g_sensor_size) {
                snprintf((char *)m->data, sizeof m->data, "%s", g_sensor_path);
                m->u2 = 0;
                m->a = 0;
            }
            tlog("MMAP sensor len=0x%llx -> %s", m->u1, m->a == 0 ? "ok" : "EINVAL");
        } else if (c->kind == SIM_DEV_LQ && off == LQ_STATE_OFF) {
            snprintf((char *)m->data, sizeof m->data, "%s", g_state_path);
            m->u2 = 0;
            m->a = 0;
            tlog("MMAP lq state len=0x%llx", m->u1);
        } else if (c->kind == SIM_DEV_LQ && off >= LQ_OFF_BASE && off < LQ_OFF_BASE + (MAX_Q << 12)) {
            int i = (int)((off - LQ_OFF_BASE) >> 12);
            if (g_q[i].used && m->u1 <= g_q[i].size) {
                snprintf((char *)m->data, sizeof m->data, "%s", g_q[i].path);
                m->u2 = 0;
                m->a = 0;
            }
            tlog("MMAP lq queue=%s len=0x%llx -> %s", g_q[i].used ? g_q[i].name : "?", m->u1,
                 m->a == 0 ? "ok" : "EINVAL");
        } else {
            tlog("MMAP %s off=0x%lx len=0x%llx -> EINVAL", kind_name(c->kind), off, m->u1);
        }
        return;
    }
    /* SIM_IOCTL */
    char h[300];
    m->b = 0;
    if (c->kind == SIM_DEV_CTRL && m->cmd == 0x4088b501 && m->len == 136) {
        char name[129] = {0}, nn[200];
        memcpy(name, m->data, 128);
        int tail = 0;
        for (size_t i = strlen(name); i < 128; i++)
            tail |= m->data[i];
        uint32_t src = le32(m->data + 128), dst = le32(m->data + 132);
        norm_name(name, nn, sizeof nn);
        int id = g_next_ept++;
        struct ept *e = &g_ept[id];
        memset(e, 0, sizeof *e);
        e->used = 1;
        snprintf(e->name, sizeof e->name, "%s", name);
        e->dst = dst;
        e->data_fd = -1;
        e->addr = src != ADDR_ANY ? src : g_next_addr++;
        sysfs_ept(id, 1);
        tlog("IOCTL ctrl CREATE_EPT name=\"%s\" name_tail=%s src=0x%x dst=0x%x -> ept#%d addr=0x%x",
             nn, tail ? "nonzero" : "0", src, dst, id, e->addr);
        m->a = 0;
    } else if (c->kind == SIM_DEV_EPT && m->cmd == 0xb502) {
        tlog("IOCTL ept#%d DESTROY_EPT", c->id);
        g_ept[c->id].destroyed = 1;
        sysfs_ept(c->id, 0);
        if (g_ept[c->id].data_fd >= 0)
            shutdown(g_ept[c->id].data_fd, SHUT_RDWR);
        m->a = 0;
    } else if (c->kind == SIM_DEV_SENSOR && m->cmd == 0x40016d08 && m->len == 32) {
        const uint32_t type = le32(m->data);
        const uint64_t rate = le32(m->data + 8) | (uint64_t)le32(m->data + 12) << 32;
        if (type < SENSOR_TYPES)
            g_sensor_rate[type] = rate;
        tlog("IOCTL sensor CONFIG type=%u rate=%llu (%llu Hz) -> %s", type, (unsigned long long)rate,
             (unsigned long long)(rate >> 10), type < SENSOR_TYPES ? "ok" : "EINVAL");
        m->a = type < SENSOR_TYPES ? 0 : -1;
        m->b = type < SENSOR_TYPES ? 0 : EINVAL;
    } else if (c->kind == SIM_DEV_LQ && (m->cmd == 0x6c02 || m->cmd == 0x6c04 || m->cmd == 0x6c05)) {
        char name[33] = {0};
        memcpy(name, m->data, 32);
        hex(h, sizeof h, m->data + 32, 16);
        const char *op = m->cmd == 0x6c02 ? "OPEN" : m->cmd == 0x6c04 ? "CLOSE" : "WAKEUP";
        if (m->cmd == 0x6c02) {
            struct queue *q = q_find(name);
            if (q) {
                put32(m->data + 32, q->e_sz);
                put32(m->data + 36, q->e_cnt);
                m->a = (int)(LQ_OFF_BASE + ((long)(q - g_q) << 12));
            } else {
                m->a = -1;
                m->b = ENOENT;
            }
            tlog("IOCTL lq OPEN name=%s argtail=%s -> %s", name, h, q ? "ok" : "ENOENT");
        } else {
            m->a = 0;
            tlog("IOCTL lq %s name=%s argtail=%s", op, name, h);
        }
    } else {
        hex(h, sizeof h, m->data, m->len > 64 ? 64 : m->len);
        tlog("IOCTL %s cmd=0x%x len=%u arg=%s -> ENOTTY", kind_name(c->kind), m->cmd, m->len, h);
        m->a = -1;
        m->b = ENOTTY;
    }
}

/* ---------------- main loop ---------------- */

static int listen_on(const char *name)
{
    int fd = socket(AF_UNIX, SOCK_SEQPACKET, 0);
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    snprintf(a.sun_path, sizeof a.sun_path, "%s/%s", g_dir, name);
    unlink(a.sun_path);
    if (fd < 0 || bind(fd, (struct sockaddr *)&a, sizeof a) < 0 || listen(fd, 64) < 0) {
        perror("listen");
        exit(1);
    }
    chmod(a.sun_path, 0777);
    return fd;
}

static struct conn *conn_add(int fd, int role)
{
    for (int i = 0; i < MAX_CONN; i++)
        if (!g_conn[i].role) {
            g_conn[i] = (struct conn){ .fd = fd, .role = role };
            return &g_conn[i];
        }
    close(fd);
    return NULL;
}

static void on_stop(int s) { (void)s; g_stop = 1; }

/* Live input socket (see struct sim_live): bind, and drain whatever has arrived. */
static void live_open(const char *path)
{
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    if (strlen(path) >= sizeof a.sun_path) {
        tlog("SIM live socket path too long, live input off");
        return;
    }
    strcpy(a.sun_path, path);
    unlink(path);
    int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0 || bind(fd, (struct sockaddr *)&a, sizeof a) != 0) {
        tlog("SIM live socket %s: %s, live input off", path, strerror(errno));
        if (fd >= 0)
            close(fd);
        return;
    }
    chmod(path, 0666);
    g_live_fd = fd;
    tlog("SIM live socket %s (message %zu bytes)", path, sizeof(struct sim_live));
}

static void live_drain(void)
{
    struct sim_live m;
    for (;;) {
        ssize_t r = recv(g_live_fd, &m, sizeof m, 0);
        if (r < 0)
            return;
        if (r != (ssize_t)sizeof m || m.magic != SIM_LIVE_MAGIC || m.version != SIM_LIVE_VERSION) {
            if (g_live_bad++ == 0)
                tlog("SIM live bad message (len %zd)", r);
            continue;
        }
        g_live = m;
        if (!g_live_have)
            tlog("SIM live first message seq=%u flags=0x%x", m.seq, m.flags);
        g_live_have = 1;
        g_live_msgs++;
    }
}

int main(int argc, char **argv)
{
    if (argc < 3) {
        fprintf(stderr, "usage: copro-sim <sim-dir> <transcript>\n");
        return 2;
    }
    g_dir = argv[1];
    g_log = fopen(argv[2], "w");
    if (!g_log)
        return 1;
    signal(SIGTERM, on_stop);
    signal(SIGINT, on_stop);
    signal(SIGPIPE, SIG_IGN);

    char p[700];
    snprintf(p, sizeof p, "%s/sysfs/literpc_ctrl0/device", g_dir);
    mkdirs(p);
    snprintf(p, sizeof p, "%s/sysfs/literpc_ctrl0/device/name", g_dir);
    write_file(p, "rpmsg_chrdev:A55\n");
    snprintf(p, sizeof p, "%s/shm", g_dir);
    mkdirs(p);
    snprintf(g_state_path, sizeof g_state_path, "%s/shm/state", g_dir);
    int sfd = open(g_state_path, O_RDWR | O_CREAT | O_TRUNC, 0666);
    if (sfd < 0 || ftruncate(sfd, 4096) != 0) {
        perror("state");
        return 1;
    }
    g_state = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED, sfd, 0);
    close(sfd);
    g_state[1] = 1;                     /* online */
    if (getenv("COPRO_SIM_POSE_HZ"))
        g_pose_hz = (uint32_t)strtoul(getenv("COPRO_SIM_POSE_HZ"), NULL, 0);
    if (getenv("COPRO_SIM_POSE_OFFSET_NS"))
        g_pose_offset = strtoll(getenv("COPRO_SIM_POSE_OFFSET_NS"), NULL, 0);
    q_create("TestQueue", 0x40, 8);
    sensor_init();
#ifdef COPRO_SIM_REPLAY
    if (getenv("COPRO_SIM_REPLAY") && *getenv("COPRO_SIM_REPLAY")) {
        rp_load(getenv("COPRO_SIM_REPLAY"));
        g_replay_loaded = 1;
    }
#endif

    if (getenv("COPRO_SIM_LIVE") && *getenv("COPRO_SIM_LIVE"))
        live_open(getenv("COPRO_SIM_LIVE"));
    int lctl = listen_on(SIM_CTL_SOCK), ldata = listen_on(SIM_DATA_SOCK);
    snprintf(p, sizeof p, "%s/ready", g_dir);
    write_file(p, "1\n");

    while (!g_stop) {
        struct pollfd pf[MAX_CONN + 3];
        int map[MAX_CONN + 3], n = 0;
        pf[n] = (struct pollfd){ lctl, POLLIN, 0 }; map[n++] = -1;
        pf[n] = (struct pollfd){ ldata, POLLIN, 0 }; map[n++] = -2;
        if (g_live_fd >= 0) {
            pf[n] = (struct pollfd){ g_live_fd, POLLIN, 0 }; map[n++] = -3;
        }
        for (int i = 0; i < MAX_CONN; i++)
            if (g_conn[i].role) {
                pf[n] = (struct pollfd){ g_conn[i].fd, POLLIN, 0 };
                map[n++] = i;
            }
        int pr = poll(pf, (nfds_t)n, (g_pose_hz || RP_ON()) && (g_tracking || svc_any_on()) ? 1 : 200);
        pose_tick();
        svc_tick();
#ifdef COPRO_SIM_REPLAY
        rp_tick();
#endif
        if (pr <= 0)
            continue;
        for (int k = 0; k < n; k++) {
            if (!pf[k].revents)
                continue;
            if (map[k] == -3) {
                live_drain();
                continue;
            }
            if (map[k] == -1 || map[k] == -2) {
                int fd = accept(pf[k].fd, NULL, NULL);
                if (fd < 0)
                    continue;
                struct conn *c = conn_add(fd, map[k] == -1 ? C_CTL : C_DATA);
                if (c && c->role == C_DATA) {
                    uint64_t tok = 0;
                    if (recv(fd, &tok, sizeof tok, 0) == sizeof tok) {
                        for (int i = 0; i < MAX_CONN; i++)
                            if (g_pend[i].token == tok) {
                                c->kind = g_pend[i].kind;
                                c->id = g_pend[i].id;
                                g_pend[i].token = 0;
                                if (c->kind == SIM_DEV_EPT)
                                    g_ept[c->id].data_fd = fd;
                                break;
                            }
                    }
                }
                continue;
            }
            struct conn *c = &g_conn[map[k]];
            if (c->role == C_CTL) {
                struct sim_msg m;
                ssize_t r = recv(c->fd, &m, sizeof m, 0);
                if (r != (ssize_t)sizeof m) {
                    close(c->fd);
                    c->role = C_NONE;
                    continue;
                }
                ctl_request(c, &m);
                send(c->fd, &m, sizeof m, MSG_NOSIGNAL);
            } else {
                uint8_t buf[BUF_MAX];
                ssize_t r = recv(c->fd, buf, sizeof buf, 0);
                if (r <= 0) {
                    if (c->kind == SIM_DEV_EPT && g_ept[c->id].data_fd == c->fd)
                        g_ept[c->id].data_fd = -1;
                    close(c->fd);
                    c->role = C_NONE;
                    continue;
                }
                if (c->kind == SIM_DEV_EPT)
                    ept_write(c->id, buf, r);
                else
                    tlog("TX %s unexpected-write len=%zd", kind_name(c->kind), r);
            }
        }
    }
#ifdef COPRO_SIM_REPLAY
    if (g_rp_on)
        tlog("SIM replay stop (steps %llu, frame %llu of %llu, outputs %llu)", (unsigned long long)g_rp_steps,
             (unsigned long long)g_rp_frame, (unsigned long long)g_rp.frames, (unsigned long long)g_rp_outputs);
#endif
    if (g_sensor_events)
        tlog("SIM sensor stop (events %llu)", (unsigned long long)g_sensor_events);
    if (g_live_fd >= 0)
        tlog("SIM live stop (messages %llu, bad %llu)", (unsigned long long)g_live_msgs,
             (unsigned long long)g_live_bad);
    tlog("SIM stop (poses written %llu)", (unsigned long long)g_pose_count);
    fclose(g_log);
    return 0;
}
