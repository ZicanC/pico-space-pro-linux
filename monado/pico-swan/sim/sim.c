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
    return k == SIM_DEV_CTRL ? "ctrl" : k == SIM_DEV_EPT ? "ept" : k == SIM_DEV_LQ ? "lq" : "?";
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

static void sim_trajectory(int64_t t_host, struct sim_pose *o)
{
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

static int q_write_pose(struct queue *q, int64_t t_host)
{
    if (q->e_sz < 0x190)
        return -1;
    uint32_t wr = le32(q->mem);
    pose_encode(q->mem + 0x40 + (size_t)wr * q->e_sz, q->e_sz, t_host, g_pose_prev_t);
    g_pose_prev_t = t_host;
    __atomic_thread_fence(__ATOMIC_RELEASE);
    put32(q->mem, (wr + 1) % q->e_cnt);
    q->produced++;
    if (g_pose_count++ == 0)
        tlog("SIM first-pose %s t_host=%lld", q->name, (long long)t_host);
    return 0;
}

static void pose_tick(void)
{
    if (!g_pose_hz || !g_tracking)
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
 *   +0x10 f32 trigger, +0x14 f32 squeeze, +0x18 f32 stick x, +0x1c f32 stick y, +0x20 u32 battery %. */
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

/* Gaze in a headset-fixed frame (x right, y up, +z forward); as pswan_synth_eye. */
static void eye_encode(uint8_t *el, int64_t t_host)
{
    const double t = (double)t_host * 1e-9;
    double g[3] = { 0.2 * sin(0.5 * t), 0.1 * cos(0.7 * t), 1.0 };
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
            hand_encode(q_slot(q), now, i);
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
            put_algo_result(el + 0x20, now, dt, ctrl_trajectory, 0);
            put_algo_result(el + 0x190, now, dt, ctrl_trajectory, 1);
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
    if (!g_pose_hz)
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
    uint8_t rsp[24 + 0x5e] = {0};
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
        else if (m->a == SIM_DEV_LQ)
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
        if (c->kind == SIM_DEV_LQ && off == LQ_STATE_OFF) {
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

    int lctl = listen_on(SIM_CTL_SOCK), ldata = listen_on(SIM_DATA_SOCK);
    snprintf(p, sizeof p, "%s/ready", g_dir);
    write_file(p, "1\n");

    while (!g_stop) {
        struct pollfd pf[MAX_CONN + 2];
        int map[MAX_CONN + 2], n = 0;
        pf[n] = (struct pollfd){ lctl, POLLIN, 0 }; map[n++] = -1;
        pf[n] = (struct pollfd){ ldata, POLLIN, 0 }; map[n++] = -2;
        for (int i = 0; i < MAX_CONN; i++)
            if (g_conn[i].role) {
                pf[n] = (struct pollfd){ g_conn[i].fd, POLLIN, 0 };
                map[n++] = i;
            }
        int pr = poll(pf, (nfds_t)n, g_pose_hz && (g_tracking || svc_any_on()) ? 1 : 200);
        pose_tick();
        svc_tick();
        if (pr <= 0)
            continue;
        for (int k = 0; k < n; k++) {
            if (!pf[k].revents)
                continue;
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
    tlog("SIM stop (poses written %llu)", (unsigned long long)g_pose_count);
    fclose(g_log);
    return 0;
}
