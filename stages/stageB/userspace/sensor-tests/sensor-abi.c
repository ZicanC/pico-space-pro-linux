// SPDX-License-Identifier: MIT
/*
 * sensor-abi - kernel ABI conformance tests for the sensor path: the misc devices
 * /dev/copro_sensor, /dev/copro_ctrl, /dev/copro_tracker and /dev/copro_als (configuration
 * ioctls, mmap event rings) of docs/b8-sensor-spec.md.
 *
 * One test case per scenario of section 4.4 of that document (ids s01..s26 = the scenario
 * numbers) plus node and reopen cases. Expected values are taken from the specification text:
 * the ABI table (section 3), the ring layout (2.8), the routing rules (2.9) and the synthetic
 * event formulas of the device model's step mode (4.2, 4.3), which are re-implemented here so
 * that every event byte read from a ring is checked.
 *
 * Talks to the kernel with raw syscalls only. Events are produced on request with the device
 * model's hook commands (sensor-emit, sensor-burst, sensor-fault, sensor-state; 4.1), sent as
 * text to sim_ctl_svr over LiteRPC with a minimal client written here (device-spec.md 16).
 *
 * The same binary runs on the three configurations (stock kernel + stock modules, stage B
 * kernel + clean-room drivers, stock kernel + clean-room drivers) and its stdout is meant to
 * be compared byte for byte:
 *   - stdout carries no times, addresses, pids, kernel names or counters that depend on
 *     scheduling; such information goes to stderr ("sensor-abi: ..." lines);
 *   - "# obs <id> ..." lines record behaviour the specification leaves to the driver (result
 *     codes that the stock driver ignores, 4.4 scenarios 19 and 20): the case passes either
 *     way, the line shows which way;
 *   - errno values the specification marks incidental (failures of open) are only checked
 *     with --strict-errno; without it a different value is reported on stderr;
 *   - inputs that crash the stock driver (4.4 scenario 23) run only with --traps, more than
 *     one opener per node (4.4 scenario 24, fd limit) only with --multi-open, the free-running
 *     producer (scenario 16) only with --timer. No stack auto-detection: the same arguments
 *     give the same case list everywhere.
 *
 * The rings are mapped as device memory by the stock driver: the mapping is only read with
 * naturally aligned 64-bit loads (spec 1.8 R2).
 *
 * Output: TAP version 13. "ok N - <id> <title> [<refs>]"; "#   FAIL (line L) ..." explains a
 * failed check. Exit status 0 = no "not ok", 1 = failures, 2 = usage.
 *
 *   sensor-abi [--wait S] [--only ID[,ID..]] [--timeout S] [--traps] [--multi-open] [--timer]
 *              [--strict-errno] [--list]
 *   sensor-abi --simctl '<command>'     send one hook command, print the reply (payload scripts)
 *
 * Static build: gcc -static -O2 -o sensor-abi sensor-abi.c (userspace/build.sh).
 */
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

/* ------------------------------------------------------------------------------------------
 * ABI constants (b8-sensor-spec.md sections 2.8, 3.1, 3.2)
 * ------------------------------------------------------------------------------------------ */
#define IOC_CFG       0x40016d08ul   /* struct sns_cfg, all four nodes */
#define IOC_SLEEP     0x40016d01ul   /* u32 *: idle sleep of the reader thread (us), sensor nodes */
#define IOC_ALS_INFO  0x80016d02ul   /* 12 bytes out: map size, elem_cnt, elem_size, als node */
#define RING_HDR      0xc0u
#define H_CNT         0x10u          /* u32 elem_cnt */
#define H_WR          0x14u          /* u32 wr_cnt, incremented before a slot is written */
#define H_WPTR        0x18u          /* u64 next slot, updated after the copy */
#define H_BASE        0x20u          /* u64 slot[0]; only (wptr - base) is meaningful */
#define H_ALLOC       0x28u          /* u64 allocation size */
#define H_ESZ         0x40u          /* u32 elem_size */
#define SNS_ESZ       152u
#define ALS_ESZ       4992u
#define LQ_CNT        128u           /* elements of imu_raw_q / flick_data_q */
#define TS0           1000000000000ull
#define HZ(x)         ((uint64_t)(x) << 10)   /* rates are Hz * 1024 */

struct sns_cfg { uint32_t type, pad; uint64_t rate; uint32_t q[4]; };
_Static_assert(sizeof(struct sns_cfg) == 32, "configuration ioctl argument is 32 bytes");

enum { N_SENSOR, N_CTRL, N_TRACKER, N_ALS, N_NODES };
static const struct node_def {
    const char *name, *dev, *sys;
    uint32_t esz, cnt, map;
} NODE[N_NODES] = {
    { "copro_sensor", "/dev/copro_sensor", "/sys/class/misc/copro_sensor", SNS_ESZ, 400, 0xf000 },
    { "copro_ctrl", "/dev/copro_ctrl", "/sys/class/misc/copro_ctrl", SNS_ESZ, 400, 0xf000 },
    { "copro_tracker", "/dev/copro_tracker", "/sys/class/misc/copro_tracker", SNS_ESZ, 400, 0xf000 },
    { "copro_als", "/dev/copro_als", "/sys/class/misc/copro_als", ALS_ESZ, 50, 0x3d000 },
};

/* LiteRPC character device ABI (p0-dep-literpc-litequeue.md section 2), for sim_ctl only */
#define LR_CREATE      0x4088b501u
#define LR_DESTROY     0x0000b502u
#define LR_ADDR_ANY    0xffffffffu
#define LR_HDR         16
#define SYSCLS         "/sys/class/literpc"
struct lr_info { char name[128]; uint32_t src; uint32_t dst; };
_Static_assert(sizeof(struct lr_info) == 136, "LiteRPC ioctl argument is 136 bytes");

/* ------------------------------------------------------------------------------------------
 * configuration, prerequisites, output
 * ------------------------------------------------------------------------------------------ */
static struct {
    int wait_s, case_timeout, list, traps, multi_open, timer, strict_errno;
    const char *only;
} C = { .wait_s = 30, .case_timeout = 120 };

static struct {
    int nodes, als, lr, sc, hooks;
    int ctrl;                  /* id of literpc_ctrl<N> for rpmsg_chrdev:A55 */
    uint32_t sc_addr;
    char sc_why[200];
} P = { .ctrl = -1 };

static int g_fail;             /* failed checks in the current case (child) */
static int g_res_fd = -1;      /* pipe to the parent: skip reason */
static const char *g_case = "";

#define RES_PASS 0
#define RES_SKIP 77

static void note(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void note(const char *fmt, ...)        /* stderr: may differ between configurations */
{
    va_list ap;
    va_start(ap, fmt);
    fputs("sensor-abi: ", stderr);
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
}

static int check_(int ok, const char *expr, int line, const char *fmt, ...) __attribute__((format(printf, 4, 5)));
static int check_(int ok, const char *expr, int line, const char *fmt, ...)
{
    if (ok)
        return 1;
    g_fail++;
    va_list ap;
    va_start(ap, fmt);
    printf("#   FAIL (line %d) %s: ", line, expr);
    vprintf(fmt, ap);
    fputc('\n', stdout);
    va_end(ap);
    fflush(stdout);
    return 0;
}
#define CHECK(c, ...) check_(!!(c), #c, __LINE__, __VA_ARGS__)

static int skip(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static int skip(const char *fmt, ...)
{
    char buf[256];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (g_res_fd >= 0 && write(g_res_fd, buf, strlen(buf)) < 0)
        perror("skip pipe");
    return RES_SKIP;
}

static void obs(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void obs(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    printf("# obs %s ", g_case);
    vprintf(fmt, ap);
    fputc('\n', stdout);
    va_end(ap);
    fflush(stdout);
}

/* errno of a failed open: incidental per spec 3.1 unless --strict-errno */
static void soft_errno(int got, int want, const char *what)
{
    if (got == want)
        return;
    if (C.strict_errno)
        CHECK(got == want, "%s: errno %d (%s), the stock driver gives %d (%s)", what, got, strerror(got), want,
              strerror(want));
    else
        note("%s %s: errno %d (%s), the stock driver gives %d (%s) (incidental)", g_case, what, got,
             strerror(got), want, strerror(want));
}

static const char *esc(const char *s)
{
    static char b[4][256];
    static int k;
    char *o = b[k++ & 3];
    size_t n = 0;
    for (; *s && n < sizeof b[0] - 5; s++) {
        if (*s == '\n') { o[n++] = '\\'; o[n++] = 'n'; }
        else if (isprint((unsigned char)*s)) o[n++] = *s;
        else n += (size_t)snprintf(o + n, 5, "\\x%02x", (unsigned char)*s);
    }
    o[n] = 0;
    return o;
}

static long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000L + ts.tv_nsec / 1000000L;
}

static void msleep(int ms)
{
    struct timespec ts = { ms / 1000, (long)(ms % 1000) * 1000000L };
    while (nanosleep(&ts, &ts) < 0 && errno == EINTR)
        ;
}

static uint32_t get32(const void *p)
{
    const uint8_t *b = p;
    return b[0] | b[1] << 8 | b[2] << 16 | (uint32_t)b[3] << 24;
}

static void put16(void *p, uint32_t v)
{
    uint8_t *b = p;
    b[0] = (uint8_t)v; b[1] = (uint8_t)(v >> 8);
}

static void put32(void *p, uint32_t v)
{
    put16(p, v);
    put16((uint8_t *)p + 2, v >> 16);
}

static void put64(void *p, uint64_t v)
{
    put32(p, (uint32_t)v);
    put32((uint8_t *)p + 4, (uint32_t)(v >> 32));
}

static void putf(void *p, float f)
{
    uint32_t u;
    memcpy(&u, &f, 4);
    put32(p, u);
}

static int read_file(const char *path, char *buf, size_t cap)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return -errno;
    ssize_t n = read(fd, buf, cap - 1);
    int e = errno;
    close(fd);
    if (n < 0)
        return -e;
    buf[n] = 0;
    return (int)n;
}

static int exists(const char *path)
{
    return access(path, F_OK) == 0;
}

static int sys_devt(const char *sysdir, dev_t *devt)
{
    char p[160], v[32];
    unsigned ma, mi;
    snprintf(p, sizeof p, "%s/dev", sysdir);
    if (read_file(p, v, sizeof v) <= 0 || sscanf(v, "%u:%u", &ma, &mi) != 2)
        return -ENOENT;
    *devt = makedev(ma, mi);
    return 0;
}

/* devpath is the character node with the number of sysdir/dev (mdev has caught up) */
static int devnode_ok(const char *devpath, const char *sysdir)
{
    struct stat st;
    dev_t want;
    return sys_devt(sysdir, &want) == 0 && stat(devpath, &st) == 0 && S_ISCHR(st.st_mode) && st.st_rdev == want;
}

static int wait_devnode(const char *devpath, const char *sysdir, int timeout_ms)
{
    long t0 = now_ms();
    while (!devnode_ok(devpath, sysdir)) {
        if (now_ms() - t0 >= timeout_ms)
            return -ETIMEDOUT;
        msleep(10);
    }
    return 0;
}

/* ------------------------------------------------------------------------------------------
 * sim_ctl_svr client (LiteRPC, raw)
 * ------------------------------------------------------------------------------------------ */
static int lr_find_ctrl(void)
{
    DIR *d = opendir(SYSCLS);
    if (!d)
        return -errno;
    int id = -ENOENT, n;
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        char p[300], v[64];
        if (sscanf(e->d_name, "literpc_ctrl%d", &n) != 1)
            continue;
        snprintf(p, sizeof p, SYSCLS "/%s/device/name", e->d_name);
        if (read_file(p, v, sizeof v) > 0 && strcmp(v, "rpmsg_chrdev:A55\n") == 0) {
            id = n;
            break;
        }
    }
    closedir(d);
    return id;
}

/* highest endpoint device id below the control device whose ept_name is name */
static int lr_last_id(const char *name)
{
    char dir[96];
    snprintf(dir, sizeof dir, SYSCLS "/literpc_ctrl%d", P.ctrl);
    DIR *d = opendir(dir);
    if (!d)
        return -errno;
    int best = -ENOENT, id;
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        char p[400], v[160], want[160];
        if (strncmp(e->d_name, "literpc_ctrl", 12) == 0 || sscanf(e->d_name, "literpc%d", &id) != 1)
            continue;
        snprintf(p, sizeof p, "%s/%s/ept_name", dir, e->d_name);
        snprintf(want, sizeof want, "%s\n", name);
        if (read_file(p, v, sizeof v) > 0 && strcmp(v, want) == 0 && id > best)
            best = id;
    }
    closedir(d);
    return best;
}

static int g_sc_fd = -1;
static uint8_t g_seq = 0x60;

static int sc_open(void)
{
    struct lr_info in;
    char p[64], sd[96];
    if (g_sc_fd >= 0)
        return 0;
    memset(&in, 0, sizeof in);
    snprintf(in.name, sizeof in.name, "sns-%d-clt-sim_ctl_svr", (int)getpid());
    in.src = LR_ADDR_ANY;
    in.dst = LR_ADDR_ANY;
    snprintf(p, sizeof p, "/dev/literpc_ctrl%d", P.ctrl);
    int fd = open(p, O_RDWR | O_CLOEXEC);
    if (fd < 0)
        return -errno;
    int r = ioctl(fd, LR_CREATE, &in), e = errno;
    close(fd);
    if (r < 0)
        return -e;
    int id = lr_last_id(in.name);
    if (id < 0)
        return id;
    snprintf(p, sizeof p, "/dev/literpc%d", id);
    snprintf(sd, sizeof sd, SYSCLS "/literpc%d", id);
    if (wait_devnode(p, sd, 10000) < 0)
        return -ETIMEDOUT;
    fd = open(p, O_RDWR | O_CLOEXEC);
    if (fd < 0)
        return -errno;
    g_sc_fd = fd;
    return 0;
}

static void sc_close(void)
{
    if (g_sc_fd < 0)
        return;
    ioctl(g_sc_fd, LR_DESTROY, 0);
    close(g_sc_fd);
    g_sc_fd = -1;
}

/* request/reply on the client endpoint; payload length of the reply or -errno */
static int lr_call(uint32_t dst, const void *data, size_t len, void *reply, size_t cap, int timeout_ms)
{
    uint8_t seq = ++g_seq, buf[LR_HDR + 1100];
    if (len > 1000)
        return -EINVAL;
    memset(buf, 0, LR_HDR);
    put32(buf + 4, dst);
    buf[8] = seq;
    memcpy(buf + LR_HDR, data, len);
    if (write(g_sc_fd, buf, LR_HDR + len) < 0)
        return -errno;
    long t0 = now_ms();
    for (;;) {
        long left = timeout_ms - (now_ms() - t0);
        struct pollfd pf = { .fd = g_sc_fd, .events = POLLIN };
        int pr = poll(&pf, 1, left > 0 ? (int)left : 0);
        if (pr < 0 && errno == EINTR)
            continue;
        if (pr < 0)
            return -errno;
        if (pr == 0)
            return -ETIMEDOUT;
        ssize_t n = read(g_sc_fd, buf, sizeof buf);
        if (n < 0)
            return -errno;
        if (n < LR_HDR || buf[8] != seq)
            continue;
        size_t pl = (size_t)n - LR_HDR;
        memcpy(reply, buf + LR_HDR, pl < cap ? pl : cap);
        return (int)pl;
    }
}

/* one hook command; reply is NUL-terminated ("" on error); reply length or -errno */
static int sc(const char *cmd, char *reply, size_t cap)
{
    reply[0] = 0;
    int r = sc_open();
    if (r < 0)
        return r;
    int n = lr_call(P.sc_addr, cmd, strlen(cmd), reply, cap - 1, 20000);
    reply[n > 0 ? ((size_t)n < cap - 1 ? (size_t)n : cap - 1) : 0] = 0;
    return n;
}

static int sc_lookup(void)
{
    uint8_t r[16];
    int n = sc_open();
    if (n < 0)
        return n;
    n = lr_call(0, "sim_ctl_svr", sizeof "sim_ctl_svr", r, sizeof r, 5000);
    if (n < 0)
        return n;
    if (n != 4)
        return -EPROTO;
    P.sc_addr = get32(r);
    return P.sc_addr == LR_ADDR_ANY ? -ENOENT : 0;
}

/* ------------------------------------------------------------------------------------------
 * synthetic events of the model's step mode (spec 4.2, 4.3): a function of the per-type
 * sample number, the per-type timestamp accumulator and the last CONFIG of the type
 * ------------------------------------------------------------------------------------------ */
static struct {
    uint64_t n[16], ts[16], rate[16];
    uint32_t p[16][4];         /* parameter words p0..p3 of the last CONFIG */
} G;

static int is_flick(int t) { return t == 13 || t == 14; }

/* a new OPEN session of the queue (client count 0 -> 1) restarts its types */
static void gen_reset(int flick)
{
    for (int t = 0; t < 16; t++)
        if (is_flick(t) == flick) {
            G.n[t] = 0;
            G.ts[t] = TS0;
            G.rate[t] = 0;
            memset(G.p[t], 0, sizeof G.p[t]);
        }
}

static void put_s16x3(uint8_t *p, long a, long b, long c)
{
    put16(p, (uint32_t)a);
    put16(p + 2, (uint32_t)b);
    put16(p + 4, (uint32_t)c);
}

/* next event of type t into e (ALS_ESZ bytes available); returns its size */
static size_t gen_event(int t, uint8_t *e)
{
    const uint64_t n = G.n[t], ts = G.ts[t];
    const size_t len = is_flick(t) ? ALS_ESZ : SNS_ESZ;
    const long k = (long)(t == 6 ? n / 2 : n);
    memset(e, 0, len);
    put32(e + 0x00, 1);
    put32(e + 0x08, (uint32_t)t);
    put64(e + 0x10, ts);
    switch (t) {
    case 1:
        putf(e + 0x18, ((float)(n % 64) - 32.0f) * 0.25f);
        putf(e + 0x1c, 9.75f);
        putf(e + 0x20, -0.5f * (float)(n % 8));
        putf(e + 0x24, 25.0f + 0.125f * (float)(n % 16));
        put64(e + 0x30, n + 1);
        break;
    case 2:
        putf(e + 0x18, ((float)(n % 128) - 64.0f) * 0.015625f);
        putf(e + 0x1c, ((float)((3 * n) % 128) - 64.0f) * 0.0078125f);
        putf(e + 0x20, 0.5f);
        putf(e + 0x24, 25.0f + 0.125f * (float)(n % 16));
        put64(e + 0x30, n + 1);
        break;
    case 3:
        putf(e + 0x18, 20.0f + 0.5f * (float)(n % 32));
        putf(e + 0x1c, -10.0f - 0.25f * (float)(n % 16));
        putf(e + 0x20, 40.0f);
        put64(e + 0x30, n + 1);
        break;
    case 6:
    case 10:
        e[0x18] = t == 6 ? (uint8_t)(1 + n % 2) : 1;
        if (t == 6) {
            put_s16x3(e + 0x19, (3 * k) % 2001 - 1000, -(k % 501), 250);
            put_s16x3(e + 0x1f, k % 257 - 128, 2048, -((5 * k) % 1001));
        } else {
            put_s16x3(e + 0x19, (7 * k) % 2001 - 1000, k % 301, -125);
            put_s16x3(e + 0x1f, -(k % 129), k % 65 - 32, 2048);
        }
        put16(e + 0x25, (uint32_t)(k % 64));
        e[0x27] = (uint8_t)k;
        e[0x28] = (uint8_t)(k + 1);
        put64(e + 0x2a, ts - 500000);
        break;
    case 7:
        e[0x18] = 1;
        e[0x1a] = (uint8_t)(n + 1);
        put64(e + 0x1c, ts - 500000);
        put_s16x3(e + 0x28, (3 * k) % 2001 - 1000, -(k % 501), 250);
        put_s16x3(e + 0x2e, k % 257 - 128, 2048, -((5 * k) % 1001));
        put_s16x3(e + 0x34, 32768 + k % 512, 32768 - k % 256, 33000);
        put16(e + 0x3a, (uint32_t)(k % 64));
        break;
    case 8:
        e[0x18] = 1;
        e[0x28] = (uint8_t)n;
        e[0x29] = (uint8_t)(n >> 8);
        break;
    case 9:
    case 15:
        e[0x18] = 1;
        e[0x19] = (uint8_t)n;
        e[0x1a] = (uint8_t)(n >> 8);
        put64(e + 0x1c, ts);
        break;
    case 11:
        put16(e + 0x18, G.p[t][1]);
        put16(e + 0x1a, G.p[t][1] >> 16);
        put16(e + 0x1c, G.p[t][2]);
        for (uint32_t i = 0; i < 13; i++)
            put16(e + 0x30 + 2 * i, 1000 * (i + 1) + (uint32_t)n);
        break;
    case 12:
        put32(e + 0x0c, 10);
        for (uint32_t j = 0; j < 10; j++) {
            uint64_t s = 10 * n + j;
            uint8_t *q = e + 0x18 + 10 * j;
            put16(q, (uint32_t)(2048 + (37 * s) % 1024));
            put16(q + 2, G.p[t][0]);
            put16(q + 4, G.p[t][0] >> 16);
        }
        break;
    case 13:
        put32(e + 0x18, (uint32_t)(2700 + n % 3800));
        put32(e + 0x1c, (uint32_t)(n % 1000));
        for (uint32_t o = 0x30; o < 0x1364; o++)
            e[o] = (uint8_t)(7 * o + n);
        putf(e + 0x1364, 0.25f);
        putf(e + 0x1368, 0.5f);
        putf(e + 0x136c, 0.75f);
        break;
    case 14:
        put32(e + 0x18, (uint32_t)(n % 2));
        put32(e + 0x1c, (uint32_t)(100 + 20 * (n % 2)));
        putf(e + 0x20, 0.125f * (float)(n % 8));
        put64(e + 0x28, ts - 1000000);
        for (uint32_t o = 0x30; o < 0x1364; o++)
            e[o] = (uint8_t)(11 * o + n);
        break;
    default:
        break;
    }
    G.n[t]++;
    if (G.rate[t])
        G.ts[t] += 1024000000000ull / G.rate[t];
    return len;
}

/* ring that receives type t from the stock reader threads (spec 2.9), or -1 */
static int route(int t)
{
    switch (t) {
    case 1: case 2: case 3: case 10: case 11: case 12: return N_SENSOR;
    case 6: return N_CTRL;
    case 7: return N_TRACKER;
    case 13: case 14: return N_ALS;
    default: return -1;
    }
}

/* ------------------------------------------------------------------------------------------
 * device nodes and rings
 * ------------------------------------------------------------------------------------------ */
struct ring {
    int node, fd;
    const volatile uint64_t *m;     /* whole ring, PROT_READ */
    uint32_t base_cnt, base_slot;   /* wr_cnt and next slot when it was opened */
    uint8_t **log;                  /* expected events since open, in arrival order */
    int nlog, cap;
};
static struct ring *R[N_NODES];
static int g_sns_clients, g_als_clients;

static uint64_t m64(const struct ring *r, uint32_t off)
{
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    return r->m[off / 8];
}

static uint32_t m32(const struct ring *r, uint32_t off)
{
    return (uint32_t)(m64(r, off & ~7u) >> (8 * (off & 7)));
}

static uint32_t ring_slot(const struct ring *r)   /* index of the next slot, from the pointer pair */
{
    return (uint32_t)((m64(r, H_WPTR) - m64(r, H_BASE)) / NODE[r->node].esz);
}

static void slot_copy(const struct ring *r, uint32_t slot, uint8_t *out)
{
    const struct node_def *d = &NODE[r->node];
    const volatile uint64_t *s = r->m + (RING_HDR + (size_t)slot * d->esz) / 8;
    for (uint32_t i = 0; i < d->esz / 8; i++) {
        uint64_t v = s[i];
        memcpy(out + 8 * i, &v, 8);
    }
}

/* open a node and map its ring; NULL with errno on failure */
static struct ring *node_open(int node)
{
    const struct node_def *d = &NODE[node];
    int fd = open(d->dev, O_RDWR | O_CLOEXEC);
    if (fd < 0)
        return NULL;
    void *m = mmap(NULL, d->map, PROT_READ, MAP_SHARED, fd, 0);
    if (m == MAP_FAILED) {
        int e = errno;
        close(fd);
        errno = e;
        return NULL;
    }
    struct ring *r = calloc(1, sizeof *r);
    r->node = node;
    r->fd = fd;
    r->m = m;
    r->base_cnt = m32(r, H_WR);
    r->base_slot = ring_slot(r);
    if (node == N_ALS) {
        if (g_als_clients++ == 0)
            gen_reset(1);
    } else if (g_sns_clients++ == 0) {
        gen_reset(0);
    }
    R[node] = r;
    return r;
}

static void node_close(struct ring *r)
{
    if (!r)
        return;
    munmap((void *)r->m, NODE[r->node].map);
    close(r->fd);
    if (r->node == N_ALS)
        g_als_clients--;
    else
        g_sns_clients--;
    for (int i = 0; i < r->nlog; i++)
        free(r->log[i]);
    free(r->log);
    R[r->node] = NULL;
    free(r);
}

static struct ring *must_open(int node)
{
    struct ring *r = node_open(node);
    CHECK(r != NULL, "open + mmap %s: %s", NODE[node].dev, strerror(errno));
    return r;
}

/* normalised ring header (spec 3.3): geometry and allocation size */
static void check_header(const struct ring *r)
{
    const struct node_def *d = &NODE[r->node];
    CHECK(m32(r, H_CNT) == d->cnt, "%s +0x10 elem_cnt = %u, expected %u", d->name, m32(r, H_CNT), d->cnt);
    CHECK(m32(r, H_ESZ) == d->esz, "%s +0x40 elem_size = %u, expected %u", d->name, m32(r, H_ESZ), d->esz);
    CHECK(m64(r, H_ALLOC) == d->map, "%s +0x28 allocation size = 0x%llx, expected 0x%x", d->name,
          (unsigned long long)m64(r, H_ALLOC), d->map);
    uint64_t diff = m64(r, H_WPTR) - m64(r, H_BASE);
    CHECK(diff % d->esz == 0 && diff / d->esz < d->cnt, "%s (+0x18 - +0x20) = 0x%llx is not a slot offset", d->name,
          (unsigned long long)diff);
}

/* a ring just created by open: nothing written, all slots zero */
static void check_fresh(const struct ring *r)
{
    const struct node_def *d = &NODE[r->node];
    check_header(r);
    CHECK(m32(r, H_WR) == 0, "%s wr_cnt = %u in a new ring", d->name, m32(r, H_WR));
    CHECK(ring_slot(r) == 0, "%s write pointer is %u slots after the base in a new ring", d->name, ring_slot(r));
    uint32_t nz = 0;
    for (uint32_t o = RING_HDR; o < RING_HDR + d->cnt * d->esz; o += 8)
        nz += m64(r, o) != 0;
    CHECK(nz == 0, "%s: %u non-zero 64-bit words in the slots of a new ring", d->name, nz);
}

static void log_add(struct ring *r, const uint8_t *ev, size_t len)
{
    if (r->nlog == r->cap) {
        r->cap = r->cap ? 2 * r->cap : 64;
        r->log = realloc(r->log, (size_t)r->cap * sizeof r->log[0]);
    }
    r->log[r->nlog] = malloc(len);
    memcpy(r->log[r->nlog++], ev, len);
}

/* wait until every logged event has been copied into the ring (count and write pointer) */
static int ring_sync(struct ring *r)
{
    const struct node_def *d = &NODE[r->node];
    const uint32_t want = r->base_cnt + (uint32_t)r->nlog;
    const uint32_t slot = (r->base_slot + (uint32_t)r->nlog) % d->cnt;
    long t0 = now_ms();
    for (;;) {
        uint32_t wr = m32(r, H_WR);
        if (wr == want && ring_slot(r) == slot)
            return 1;
        if (wr - r->base_cnt > (uint32_t)r->nlog || now_ms() - t0 > 30000)
            return CHECK(0, "%s: %u events written since open, expected %d (next slot +%u, expected +%u)", d->name,
                         wr - r->base_cnt, r->nlog, (ring_slot(r) + d->cnt - r->base_slot) % d->cnt,
                         (uint32_t)r->nlog % d->cnt);
        msleep(1);
    }
}

/* the count stays where it is (nothing more arrives) for settle_ms */
static void ring_quiet(struct ring *r, int settle_ms)
{
    msleep(settle_ms);
    uint32_t wr = m32(r, H_WR) - r->base_cnt;
    CHECK(wr == (uint32_t)r->nlog, "%s: %u events written since open, expected %d", NODE[r->node].name, wr, r->nlog);
}

/* compare the slots with the logged events (the last elem_cnt of them) */
static void ring_verify(struct ring *r)
{
    const struct node_def *d = &NODE[r->node];
    uint8_t *got = malloc(d->esz);
    int bad = 0;
    if (!ring_sync(r)) {
        free(got);
        return;
    }
    for (int i = r->nlog > (int)d->cnt ? r->nlog - (int)d->cnt : 0; i < r->nlog; i++) {
        uint32_t slot = (r->base_slot + (uint32_t)i) % d->cnt, off = 0;
        slot_copy(r, slot, got);
        if (memcmp(got, r->log[i], d->esz) == 0)
            continue;
        while (got[off] == r->log[i][off])
            off++;
        if (bad++ < 4)
            CHECK(0, "%s event %d since open (slot +%u): byte 0x%x is 0x%02x, expected 0x%02x; type %u, expected %u",
                  d->name, i, (uint32_t)i % d->cnt, off, got[off], r->log[i][off], get32(got + 8),
                  get32(r->log[i] + 8));
    }
    if (bad > 4)
        CHECK(0, "%s: %d events differ in total", d->name, bad);
    free(got);
}

static void verify_all(void)
{
    for (int i = 0; i < N_NODES; i++)
        if (R[i])
            ring_verify(R[i]);
}

/* configuration ioctl; 0 or -errno. Mirrors the model state: rate and the parameter words the
 * kernel forwards for this node and type (spec 3.2) */
static int cfg_q(struct ring *r, uint32_t type, uint64_t rate, const uint32_t q[4])
{
    static const uint32_t zero[4];
    struct sns_cfg c = { .type = type, .rate = rate };
    if (!q)
        q = zero;
    memcpy(c.q, q, sizeof c.q);
    if (ioctl(r->fd, IOC_CFG, &c) < 0)
        return -errno;
    if (type < 16) {
        uint32_t *p = G.p[type];
        int full = r->node == N_ALS ? type == 13 : type == 11;
        int flk = r->node == N_ALS ? type == 14 : type == 12;
        p[0] = full ? q[0] : flk ? q[3] : 0;
        p[1] = full ? q[1] : 0;
        p[2] = full ? q[2] : 0;
        p[3] = 0;
        G.rate[type] = rate;
    }
    return 0;
}

static int cfg(struct ring *r, uint32_t type, uint64_t rate)
{
    int e = cfg_q(r, type, rate, NULL);
    CHECK(e == 0, "ioctl 0x40016d08 on %s type %u rate 0x%llx: %s", NODE[r->node].name, type,
          (unsigned long long)rate, strerror(-e));
    return e == 0;
}

static int parse_types(const char *list, int *t, int max)
{
    int n = 0;
    for (const char *s = list; *s && n < max;) {
        t[n++] = atoi(s);
        s += strspn(s, "0123456789");
        s += *s == ',';
    }
    return n;
}

/* "sensor-emit <types> <rounds>": every round one event of each listed type, in list order.
 * The expected events are generated and logged for the rings that are open. */
static int emit(const char *types, int rounds)
{
    static uint8_t ev[ALS_ESZ];
    char cmd[96], reply[128], want[32];
    int t[16], nt = parse_types(types, t, 16);
    snprintf(cmd, sizeof cmd, "sensor-emit %s %d", types, rounds);
    snprintf(want, sizeof want, "ok %d", nt * rounds);
    int r = sc(cmd, reply, sizeof reply);
    if (!CHECK(r >= 0 && strcmp(reply, want) == 0, "hook '%s' replied \"%s\" (%s), expected \"%s\"", cmd, esc(reply),
               r < 0 ? strerror(-r) : "ok", want))
        return 0;
    for (int k = 0; k < rounds; k++)
        for (int i = 0; i < nt; i++) {
            size_t len = gen_event(t[i], ev);
            int node = route(t[i]);
            if (node >= 0 && R[node])
                log_add(R[node], ev, len);
        }
    return 1;
}

/* "sensor-burst <type> <count>" with a drained reader: the queue has 128 elements, the reader
 * sees (count mod 128) readable ones, which by then hold the newest events of the burst */
static int burst(int type, int count)
{
    static uint8_t ev[ALS_ESZ];
    char cmd[96], reply[128], want[32];
    snprintf(cmd, sizeof cmd, "sensor-burst %d %d", type, count);
    snprintf(want, sizeof want, "ok %d", count);
    int r = sc(cmd, reply, sizeof reply);
    if (!CHECK(r >= 0 && strcmp(reply, want) == 0, "hook '%s' replied \"%s\" (%s), expected \"%s\"", cmd, esc(reply),
               r < 0 ? strerror(-r) : "ok", want))
        return 0;
    int node = route(type);
    for (int i = 0; i < count; i++) {
        size_t len = gen_event(type, ev);
        if (i >= count - count % (int)LQ_CNT && node >= 0 && R[node])
            log_add(R[node], ev, len);
    }
    return 1;
}

/* a hook command that must answer exactly want */
static int hook(const char *cmd, const char *want)
{
    char reply[128];
    int r = sc(cmd, reply, sizeof reply);
    return CHECK(r >= 0 && strcmp(reply, want) == 0, "hook '%s' replied \"%s\" (%s), expected \"%s\"", cmd, esc(reply),
                 r < 0 ? strerror(-r) : "ok", want);
}

/* arm a one-shot fault; 0 when the model does not know it (the caller skips) */
static char g_fault_reply[128];
static int fault(const char *cmd)
{
    return sc(cmd, g_fault_reply, sizeof g_fault_reply) >= 0 && strcmp(g_fault_reply, "ok") == 0;
}
#define NEED_FAULT(cmd) \
    do { if (!fault(cmd)) return skip("model: hook '%s' replied \"%s\"", cmd, esc(g_fault_reply)); } while (0)

static void close_all(void)
{
    for (int i = N_NODES - 1; i >= 0; i--)
        node_close(R[i]);
}

/* open a sensor node, expect failure; the errno value is incidental */
static int open_fails(int node, int stock_errno, const char *what)
{
    struct ring *r = node_open(node);
    int e = errno;
    if (r) {
        CHECK(0, "open %s succeeded, expected failure (%s)", NODE[node].dev, what);
        node_close(r);
        return 0;
    }
    soft_errno(e, stock_errno, what);
    return 1;
}

/* the data path works: one type-1 round trip through a fresh /dev/copro_sensor session */
static void session_works(const char *what)
{
    struct ring *r = node_open(N_SENSOR);
    if (!CHECK(r != NULL, "open %s %s: %s", NODE[N_SENSOR].dev, what, strerror(errno)))
        return;
    check_fresh(r);
    if (cfg(r, 1, HZ(1000)) && emit("1", 2))
        ring_verify(r);
    cfg(r, 1, 0);
    node_close(r);
}

/* ------------------------------------------------------------------------------------------
 * cases
 * ------------------------------------------------------------------------------------------ */
static int t_nodes(void)
{
    for (int i = N_SENSOR; i <= N_TRACKER; i++)
        CHECK(devnode_ok(NODE[i].dev, NODE[i].sys), "%s is not the character device of %s/dev", NODE[i].dev,
              NODE[i].sys);
    return RES_PASS;
}

static int t_als_node(void)
{
    CHECK(devnode_ok(NODE[N_ALS].dev, NODE[N_ALS].sys), "%s is not the character device of %s/dev", NODE[N_ALS].dev,
          NODE[N_ALS].sys);
    return RES_PASS;
}

/* 1. open-close: a new ring per open; no read / write; poll always ready */
static int t_s01(void)
{
    for (int i = N_SENSOR; i <= N_TRACKER; i++) {
        struct ring *r = must_open(i);
        if (!r)
            continue;
        check_fresh(r);
        char b[8] = { 0 };
        errno = 0;
        CHECK(read(r->fd, b, sizeof b) < 0 && errno == EINVAL, "read on %s: errno %d, expected EINVAL", NODE[i].name,
              errno);
        errno = 0;
        CHECK(write(r->fd, b, sizeof b) < 0 && errno == EINVAL, "write on %s: errno %d, expected EINVAL", NODE[i].name,
              errno);
        struct pollfd pf = { .fd = r->fd, .events = POLLIN | POLLOUT };
        int pr = poll(&pf, 1, 0);
        CHECK(pr == 1 && (pf.revents & (POLLIN | POLLOUT)) == (POLLIN | POLLOUT),
              "poll on %s: %d revents 0x%x, expected always ready", NODE[i].name, pr, (unsigned)pf.revents);
        node_close(r);
    }
    return RES_PASS;
}

/* 2. single-type */
static int t_s02(void)
{
    struct ring *r = must_open(N_SENSOR);
    if (!r)
        return RES_PASS;
    if (cfg(r, 1, HZ(1000)) && emit("1", 50))
        ring_verify(r);
    cfg(r, 1, 0);
    close_all();
    return RES_PASS;
}

/* 3. three-nodes: routing by type, order within a ring = emission order */
static int t_s03(void)
{
    static const int types[] = { 1, 2, 3, 6, 7, 10 };
    struct ring *s = must_open(N_SENSOR), *c = must_open(N_CTRL), *t = must_open(N_TRACKER);
    if (!s || !c || !t) {
        close_all();
        return RES_PASS;
    }
    check_fresh(c);
    check_fresh(t);
    for (unsigned i = 0; i < 6; i++)
        cfg(i < 3 ? s : i == 3 ? c : i == 4 ? t : s, (uint32_t)types[i], HZ(types[i] == 3 ? 100 : 1000));
    for (int b = 0; b < 3; b++) {            /* 60 events per call: at most 64 per queue */
        if (!emit("1,2,3,6,7,10", 10))
            break;
        verify_all();
    }
    CHECK(s->nlog == 120 && c->nlog == 30 && t->nlog == 30, "events routed: sensor %d ctrl %d tracker %d", s->nlog,
          c->nlog, t->nlog);
    node_close(t);                            /* reverse order; the session ends with the last one */
    node_close(c);
    node_close(s);
    return RES_PASS;
}

/* 4. als: ring parameters, 4992-byte events, counters continue across opens */
static int t_s04(void)
{
    static const uint32_t q[4] = { 0, 512 | 3u << 16, 35970, 512 | 500u << 16 };
    struct ring *a = must_open(N_ALS);
    if (!a)
        return RES_PASS;
    uint32_t info[3] = { 0, 0, 0 };
    int r = ioctl(a->fd, IOC_ALS_INFO, info);
    CHECK(r == 0 && info[0] == 0x3d000 && info[1] == 50 && info[2] == 4992,
          "ioctl 0x80016d02: %d {0x%x, %u, %u}, expected 0 {0x3d000, 50, 4992}", r, info[0], info[1], info[2]);
    check_header(a);
    CHECK(a->base_cnt % 50 == a->base_slot, "als ring: wr_cnt and write pointer disagree about the next slot");
    int e1 = cfg_q(a, 13, HZ(10), q), e2 = cfg_q(a, 14, HZ(10), q);
    CHECK(e1 == 0 && e2 == 0, "configure types 13 / 14 at 10 Hz: %d / %d", e1, e2);
    if (emit("13,14", 10))
        ring_verify(a);
    uint32_t end_cnt = a->base_cnt + (uint32_t)a->nlog, end_slot = (a->base_slot + (uint32_t)a->nlog) % 50;
    node_close(a);
    a = must_open(N_ALS);                     /* the ring and its counters outlive the fd */
    if (a) {
        CHECK(a->base_cnt == end_cnt && a->base_slot == end_slot,
              "als ring after reopen: wr_cnt moved by %d, next slot by %d (expected 0, 0)",
              (int)(a->base_cnt - end_cnt), (int)(a->base_slot - end_slot));
        e1 = cfg_q(a, 13, HZ(10), q);
        CHECK(e1 == 0, "configure type 13 after reopen: %d", e1);
        if (emit("13", 3))                    /* new session: sample numbers restart */
            ring_verify(a);
    }
    close_all();
    return RES_PASS;
}

/* 5. sensor + als: two independent clients, both closing orders */
static int t_s05(void)
{
    for (int order = 0; order < 2; order++) {
        struct ring *s = must_open(N_SENSOR), *a = must_open(N_ALS);
        if (s && a) {
            cfg(s, 1, HZ(1000));
            cfg(a, 13, HZ(10));
            if (emit("1,13", 5))
                verify_all();
            node_close(order ? s : a);        /* the other client keeps working */
            if (emit(order ? "13" : "1", 3))
                verify_all();
        }
        close_all();
    }
    return RES_PASS;
}

/* 6. rate-change: the timestamp step follows the rate, sample numbers continue */
static int t_s06(void)
{
    struct ring *r = must_open(N_SENSOR);
    if (!r)
        return RES_PASS;
    if (cfg(r, 2, HZ(1000)) && emit("2", 10) && cfg(r, 2, HZ(500)) && emit("2", 10))
        ring_verify(r);
    close_all();
    return RES_PASS;
}

/* 7. disable-enable */
static int t_s07(void)
{
    struct ring *r = must_open(N_SENSOR);
    if (!r)
        return RES_PASS;
    if (cfg(r, 1, HZ(1000)) && emit("1", 3) && cfg(r, 1, 0)) {
        hook("sensor-emit 1 1", "not-enabled 1");
        if (cfg(r, 1, HZ(1000)) && emit("1", 2))
            ring_verify(r);
    }
    close_all();
    return RES_PASS;
}

/* 8. als-params / flicker-params: the parameter words reach the service (echoed in the events) */
static int t_s08(void)
{
    static const uint32_t q1[4] = { 0x11, 512 | 7u << 16, 35970, 300 | 500u << 16 };
    static const uint32_t q2[4] = { 0x22, 64 | 9u << 16, 999, 128 | 250u << 16 };
    struct ring *r = must_open(N_SENSOR);
    if (!r)
        return RES_PASS;
    int e1 = cfg_q(r, 11, HZ(270), q1), e2 = cfg_q(r, 12, HZ(270), q1);
    CHECK(e1 == 0 && e2 == 0, "configure types 11 / 12 with parameters: %d / %d", e1, e2);
    if (emit("11,12", 4)) {
        e1 = cfg_q(r, 11, HZ(270), q2);
        e2 = cfg_q(r, 12, HZ(270), q2);
        CHECK(e1 == 0 && e2 == 0, "reconfigure types 11 / 12: %d / %d", e1, e2);
        if (emit("11,12", 4))
            ring_verify(r);
    }
    close_all();
    return RES_PASS;
}

/* 9. cross-node-config: any node accepts any type; routing is by type */
static int t_s09(void)
{
    struct ring *s = must_open(N_SENSOR), *c = must_open(N_CTRL);
    if (s && c && cfg(c, 1, HZ(1000)) && emit("1", 5)) {
        ring_verify(s);
        ring_quiet(c, 20);
    }
    close_all();
    return RES_PASS;
}

/* 10. unrouted-types: 8, 9, 15 are configured and produced but reach no ring */
static int t_s10(void)
{
    struct ring *s = must_open(N_SENSOR), *c = must_open(N_CTRL), *t = must_open(N_TRACKER);
    if (s && c && t && cfg(s, 1, HZ(1000))) {
        cfg(s, 8, HZ(100));
        cfg(t, 9, HZ(100));
        cfg(c, 15, HZ(100));
        cfg(s, 13, HZ(10));                   /* accepted on a sensor node, parameters not forwarded */
        if (emit("8,9,15", 5) && emit("1", 1)) {
            verify_all();                     /* the type-1 marker is the only event anywhere */
            ring_quiet(s, 20);
            ring_quiet(c, 0);
            ring_quiet(t, 0);
        }
    }
    close_all();
    return RES_PASS;
}

/* 11. gate: the reader thread starts with the first configuration of a routed type; the
 * backlog of unrouted events is dropped */
static int t_s11(void)
{
    struct ring *r = must_open(N_SENSOR);
    if (!r)
        return RES_PASS;
    hook("sensor-emit 1 1", "not-enabled 1");
    if (cfg(r, 15, HZ(100)) && emit("15", 10)) {
        ring_quiet(r, 20);
        if (cfg(r, 1, HZ(1000)) && emit("1", 1)) {
            ring_verify(r);
            ring_quiet(r, 20);
        }
    }
    close_all();
    return RES_PASS;
}

/* 12. sleep-ioctl */
static int t_s12(void)
{
    struct ring *r = must_open(N_SENSOR);
    if (!r)
        return RES_PASS;
    uint32_t us = 5000;
    int a = ioctl(r->fd, IOC_SLEEP, &us);
    us = 1000;
    int b = ioctl(r->fd, IOC_SLEEP, &us);
    CHECK(a == 0 && b == 0, "ioctl 0x40016d01 5000 / 1000: %d / %d, expected 0 / 0", a, b);
    errno = 0;
    CHECK(ioctl(r->fd, IOC_SLEEP, 0) < 0 && errno == EFAULT, "ioctl 0x40016d01 NULL: errno %d, expected EFAULT", errno);
    if (cfg(r, 1, HZ(1000)) && emit("1", 2))
        ring_verify(r);
    close_all();
    return RES_PASS;
}

/* 13. ring-wrap: 450 events into 400 slots */
static int t_s13(void)
{
    struct ring *r = must_open(N_SENSOR);
    if (!r)
        return RES_PASS;
    if (cfg(r, 1, HZ(1000))) {
        for (int b = 0; b < 9; b++)
            if (!emit("1", 50) || !ring_sync(r))
                break;
        ring_verify(r);
        CHECK(m32(r, H_WR) == 450 && ring_slot(r) == 50, "after 450 events: wr_cnt %u, next slot %u (expected 450, 50)",
              m32(r, H_WR), ring_slot(r));
    }
    close_all();
    return RES_PASS;
}

/* 14. queue-lap: the producer laps the 128-element queue */
static int t_s14(void)
{
    struct ring *r = must_open(N_SENSOR);
    if (!r)
        return RES_PASS;
    if (cfg(r, 1, HZ(1000)) && emit("1", 1) && ring_sync(r) && burst(1, 200)) {
        ring_verify(r);                       /* 72 events: numbers 128..199 of the burst */
        if (burst(1, 128)) {                  /* a full lap looks like an empty queue */
            ring_quiet(r, 50);
            if (emit("1", 1)) {
                ring_verify(r);
                ring_quiet(r, 20);
            }
        }
    }
    close_all();
    return RES_PASS;
}

/* 15. als-slow-reader */
static int t_s15(void)
{
    struct ring *a = must_open(N_ALS);
    if (!a)
        return RES_PASS;
    if (cfg(a, 13, HZ(100)) && emit("13", 64)) {
        ring_verify(a);
        if (burst(13, 200))
            ring_verify(a);
    }
    close_all();
    return RES_PASS;
}

/* 16. timer-stress: free-running producer, invariants only (no text depends on the counts) */
static int t_s16(void)
{
    struct ring *r = must_open(N_SENSOR);
    if (!r)
        return RES_PASS;
    uint8_t got[SNS_ESZ], want[ALS_ESZ];
    uint64_t last[4] = { 0, 0, 0, 0 };
    uint32_t rd = 0, seen = 0, bad_seq = 0, bad_ev = 0, bad_type = 0;
    cfg(r, 1, HZ(1000));
    cfg(r, 2, HZ(1000));
    cfg(r, 3, HZ(1000));
    for (long t0 = now_ms(); now_ms() - t0 < 2000;) {
        uint32_t wr = m32(r, H_WR), done = ring_slot(r) == wr % 400 ? wr : wr - 1;
        if (done - rd > 300)                  /* fell behind: resynchronise */
            rd = done;
        while (rd != done) {
            slot_copy(r, rd++ % 400, got);
            uint32_t t = get32(got + 8);
            uint64_t seq = (uint64_t)get32(got + 0x30) | (uint64_t)get32(got + 0x34) << 32;
            if (t < 1 || t > 3 || seq == 0) {
                bad_type++;
                continue;
            }
            bad_seq += seq <= last[t];
            last[t] = seq;
            G.n[t] = seq - 1;                 /* the event is a function of its sample number ... */
            G.ts[t] = (uint64_t)get32(got + 0x10) | (uint64_t)get32(got + 0x14) << 32;   /* ... and time */
            gen_event((int)t, want);
            bad_ev += memcmp(got, want, SNS_ESZ) != 0;
            seen++;
        }
        msleep(1);
    }
    CHECK(seen > 0, "no events in 2 s of timer mode (run with the device property sensor-run=timer)");
    CHECK(bad_type == 0 && bad_seq == 0 && bad_ev == 0,
          "timer mode: %u slots of an unexpected type, %u sequence steps backwards, %u events not self-consistent",
          bad_type, bad_seq, bad_ev);
    note("s16: %u events checked", seen);
    close_all();
    return RES_PASS;
}

/* 17. no-service */
static int t_s17(void)
{
    NEED_FAULT("sensor-fault ns-hide on");
    long t0 = now_ms();
    open_fails(N_SENSOR, EPERM, "open without sensor_vivian_svr");
    note("s17: open failed after %ld ms", now_ms() - t0);
    hook("sensor-fault ns-hide off", "ok");
    session_works("after the service is back");
    return RES_PASS;
}

/* 18. open-fail: negative result, no queue name */
static int t_s18(void)
{
    NEED_FAULT("sensor-fault open-result -1");
    open_fails(N_SENSOR, EINVAL, "open with OPEN_CHANNEL result -1 and no queue name");
    session_works("after a failed open (result -1)");
    NEED_FAULT("sensor-fault open-result -2");
    open_fails(N_SENSOR, EINVAL, "open with OPEN_CHANNEL result -2 and no queue name");
    session_works("after a failed open (result -2)");
    return RES_PASS;
}

/* 19. open-result-ignored: negative result but a valid queue name and ids */
static int t_s19(void)
{
    NEED_FAULT("sensor-fault open-result-only -1");
    struct ring *r = node_open(N_SENSOR);
    obs("open with result code -1 and a valid reply: %s", r ? "accepted" : "rejected");
    if (r) {
        if (cfg(r, 1, HZ(1000)) && emit("1", 2))
            ring_verify(r);
        node_close(r);
    }
    session_works("after the open with result code -1");
    return RES_PASS;
}

/* 20. config-result-ignored */
static int t_s20(void)
{
    struct ring *r = must_open(N_SENSOR);
    if (!r)
        return RES_PASS;
    if (!fault("sensor-fault config-result -1")) {
        close_all();
        return skip("model: hook 'sensor-fault config-result -1' replied \"%s\"", esc(g_fault_reply));
    }
    int e = cfg_q(r, 1, HZ(1000), NULL);
    obs("configuration with result code -1: %s", e == 0 ? "ioctl returned 0" : "ioctl failed");
    if (cfg(r, 1, HZ(1000)) && emit("1", 2))
        ring_verify(r);
    close_all();
    return RES_PASS;
}

/* 21. rpc-timeout: 10 s per request */
static int t_s21(void)
{
    struct ring *r = must_open(N_SENSOR);
    if (!r)
        return RES_PASS;
    if (!fault("sensor-fault drop-reply config")) {
        close_all();
        return skip("model: hook 'sensor-fault drop-reply config' replied \"%s\"", esc(g_fault_reply));
    }
    struct sns_cfg c = { .type = 1, .rate = HZ(1000) };
    long t0 = now_ms();
    errno = 0;
    int rc = ioctl(r->fd, IOC_CFG, &c), e = errno;
    long el = now_ms() - t0;
    CHECK(rc < 0 && e == EPERM, "configuration without a reply: %d errno %d, expected -1 EPERM", rc, e);
    CHECK(el >= 9000 && el <= 20000, "configuration without a reply returned after %ld ms, expected about 10 s", el);
    close_all();
    session_works("after a configuration timeout");
    NEED_FAULT("sensor-fault drop-reply open");
    t0 = now_ms();
    if (open_fails(N_SENSOR, EINVAL, "open without an OPEN_CHANNEL reply")) {
        el = now_ms() - t0;
        CHECK(el >= 9000 && el <= 25000, "open without a reply failed after %ld ms, expected about 10 s", el);
    }
    session_works("after an open timeout");
    return RES_PASS;
}

/* 22. bad-esz: queue registered with element size 152 */
static int t_s22(void)
{
    NEED_FAULT("sensor-fault imu-esz 152");
    open_fails(N_SENSOR, EPROTO, "open with an imu_raw_q element size of 152");
    session_works("after the element size fault");
    return RES_PASS;
}

/* 23. name-not-terminated (crashes the stock driver: --traps) */
static int t_s23(void)
{
    NEED_FAULT("sensor-fault open-name-raw");
    open_fails(N_SENSOR, EINVAL, "open with an unterminated queue name");
    session_works("after the unterminated queue name");
    return RES_PASS;
}

/* 24. limits and argument errors (one opener per node) */
static int t_s24(void)
{
    static const unsigned long unk[] = { 0, 0x40016d00ul, 0x40016d02ul, 0x40016d09ul, 0x80016d08ul, IOC_ALS_INFO, 0x6c02ul };
    struct ring *r = must_open(N_SENSOR);
    if (r) {
        struct sns_cfg c = { .type = 1 };
        for (unsigned i = 0; i < sizeof unk / sizeof unk[0]; i++) {
            errno = 0;
            int rc = ioctl(r->fd, unk[i], &c);
            CHECK(rc < 0 && errno == EINVAL, "sensor node ioctl 0x%lx: %d errno %d, expected -1 EINVAL", unk[i], rc, errno);
        }
        errno = 0;
        CHECK(ioctl(r->fd, IOC_CFG, 0) < 0 && errno == EFAULT, "ioctl 0x40016d08 NULL: errno %d, expected EFAULT", errno);
        errno = 0;
        CHECK(ioctl(r->fd, IOC_CFG, (void *)8) < 0 && errno == EFAULT, "ioctl 0x40016d08 bad pointer: errno %d, expected EFAULT",
              errno);
    }
    close_all();
    if (!P.als)
        return RES_PASS;
    struct ring *a = must_open(N_ALS);
    if (a) {
        errno = 0;
        int fd2 = open(NODE[N_ALS].dev, O_RDWR | O_CLOEXEC);
        CHECK(fd2 < 0 && errno == EBUSY, "second open of %s: %d errno %d, expected -1 EBUSY", NODE[N_ALS].dev, fd2, errno);
        if (fd2 >= 0)
            close(fd2);
        for (uint32_t t = 0; t < 17; t += t == 12 ? 3 : 1) {     /* everything but 13, 14 */
            int e = cfg_q(a, t == 16 ? 0xffffffffu : t, HZ(10), NULL);
            CHECK(e == -EINVAL, "als node configuration of type %u: %d, expected -EINVAL", t, e);
        }
        uint32_t us = 1000;
        errno = 0;
        CHECK(ioctl(a->fd, IOC_SLEEP, &us) < 0 && errno == EINVAL, "als node ioctl 0x40016d01: errno %d, expected EINVAL",
              errno);
        errno = 0;
        CHECK(ioctl(a->fd, 0x40016d09ul, &us) < 0 && errno == EINVAL, "als node ioctl 0x40016d09: errno %d, expected EINVAL",
              errno);
        errno = 0;
        CHECK(ioctl(a->fd, IOC_ALS_INFO, 0) < 0 && errno == EFAULT, "als node ioctl 0x80016d02 NULL: errno %d, expected EFAULT",
              errno);
        errno = 0;
        CHECK(ioctl(a->fd, IOC_CFG, 0) < 0 && errno == EFAULT, "als node ioctl 0x40016d08 NULL: errno %d, expected EFAULT",
              errno);
    }
    close_all();
    return RES_PASS;
}

/* 24 (fd limit): 5 descriptors over the three nodes, the 6th open fails. Needs two openers on
 * a node, which the specification excludes from the differential scenarios: --multi-open */
static int t_s24m(void)
{
    static const int nodes[5] = { N_SENSOR, N_CTRL, N_TRACKER, N_CTRL, N_TRACKER };
    int fd[6];
    for (int i = 0; i < 5; i++) {
        fd[i] = open(NODE[nodes[i]].dev, O_RDWR | O_CLOEXEC);
        CHECK(fd[i] >= 0, "open %d (%s): %s", i + 1, NODE[nodes[i]].name, strerror(errno));
    }
    errno = 0;
    fd[5] = open(NODE[N_SENSOR].dev, O_RDWR | O_CLOEXEC);
    int e = errno;
    CHECK(fd[5] < 0, "the 6th open succeeded, expected failure");
    if (fd[5] < 0)
        soft_errno(e, EBUSY, "6th open");
    for (int i = 5; i >= 0; i--)
        if (fd[i] >= 0)
            close(fd[i]);
    session_works("after the fd limit");
    return RES_PASS;
}

static void try_map(int fd, const char *name, size_t len, int prot, int flags, off_t off, int ok)
{
    errno = 0;
    void *m = mmap(NULL, len, prot, flags, fd, off);
    int e = errno;
    if (ok)
        CHECK(m != MAP_FAILED, "%s mmap len 0x%zx off 0x%lx prot %d flags %d: errno %d, expected success", name, len,
              (long)off, prot, flags, e);
    else
        CHECK(m == MAP_FAILED && e == EINVAL, "%s mmap len 0x%zx off 0x%lx prot %d flags %d: %s errno %d, expected EINVAL",
              name, len, (long)off, prot, flags, m == MAP_FAILED ? "failed" : "succeeded", e);
    if (m != MAP_FAILED)
        munmap(m, len);
}

/* 25. mmap-args */
static int t_s25(void)
{
    struct ring *r = must_open(N_SENSOR);
    if (r) {
        const char *n = NODE[N_SENSOR].name;
        try_map(r->fd, n, 0xf000, PROT_READ, MAP_SHARED, 0, 1);
        try_map(r->fd, n, 0x1000, PROT_READ, MAP_SHARED, 0, 1);
        try_map(r->fd, n, 0x1000, PROT_READ, MAP_SHARED, 0xe000, 1);
        try_map(r->fd, n, 0xf000, PROT_READ | PROT_WRITE, MAP_SHARED, 0, 1);
        try_map(r->fd, n, 0x10000, PROT_READ, MAP_SHARED, 0, 0);
        try_map(r->fd, n, 0xf000, PROT_READ, MAP_SHARED, 0x1000, 0);
        try_map(r->fd, n, 0x1000, PROT_READ, MAP_SHARED, 0xf000, 0);
        try_map(r->fd, n, 0xf000, PROT_READ | PROT_WRITE, MAP_PRIVATE, 0, 0);
        /* a partial mapping at an offset shows the same ring bytes */
        if (cfg(r, 1, HZ(1000)) && emit("1", 30) && ring_sync(r)) {
            const volatile uint64_t *m = mmap(NULL, 0x1000, PROT_READ, MAP_SHARED, r->fd, 0x1000);
            if (CHECK(m != MAP_FAILED, "mmap at offset 0x1000: %s", strerror(errno))) {
                uint32_t diff = 0;
                for (uint32_t i = 0; i < 0x1000 / 8; i++)
                    diff += m[i] != r->m[0x1000 / 8 + i];
                CHECK(diff == 0, "mapping at offset 0x1000: %u words differ from the full mapping", diff);
                munmap((void *)m, 0x1000);
            }
        }
    }
    close_all();
    if (!P.als)
        return RES_PASS;
    struct ring *a = must_open(N_ALS);
    if (a) {
        try_map(a->fd, NODE[N_ALS].name, 0x3d000, PROT_READ, MAP_SHARED, 0, 1);
        try_map(a->fd, NODE[N_ALS].name, 0x1000, PROT_READ, MAP_SHARED, 0x3c000, 1);
        try_map(a->fd, NODE[N_ALS].name, 0x3e000, PROT_READ, MAP_SHARED, 0, 0);
        try_map(a->fd, NODE[N_ALS].name, 0x3d000, PROT_READ | PROT_WRITE, MAP_PRIVATE, 0, 0);
    }
    close_all();
    return RES_PASS;
}

static int t_s26(void)
{
    return skip("link cycle with automatic reconfiguration is incidental behaviour (spec 4.4 #26): not tested");
}

/* close / reopen: a new ring and a new session (sample numbers restart) */
static int t_x01(void)
{
    for (int round = 0; round < 3; round++) {
        struct ring *r = must_open(N_SENSOR);
        if (!r)
            break;
        check_fresh(r);
        if (cfg(r, 1, HZ(1000)) && cfg(r, 2, HZ(500)) && emit("1,2", 3 + round))
            ring_verify(r);
        if (round == 1)                       /* with and without switching the types off first */
            cfg(r, 1, 0);
        close_all();
    }
    return RES_PASS;
}

/* events for a node nobody has open are dropped; a later opener only sees new ones */
static int t_x02(void)
{
    struct ring *s = must_open(N_SENSOR);
    if (!s)
        return RES_PASS;
    if (cfg(s, 1, HZ(1000)) && cfg(s, 6, HZ(1000)) && emit("6,1", 4)) {
        ring_verify(s);
        struct ring *c = must_open(N_CTRL);
        if (c) {
            check_fresh(c);
            if (emit("6,1", 4))
                verify_all();
        }
    }
    close_all();
    return RES_PASS;
}

/* ------------------------------------------------------------------------------------------
 * case table and runner
 * ------------------------------------------------------------------------------------------ */
#define F_FIRST  0x001u   /* prerequisite check itself */
#define F_NODES  0x002u   /* needs the three sensor nodes */
#define F_ALS    0x004u   /* needs /dev/copro_als */
#define F_EMIT   0x008u   /* needs sim_ctl_svr with the sensor hooks */
#define F_TRAP   0x010u
#define F_MULTI  0x020u
#define F_TIMER  0x040u
#define F_SLOW   0x080u

struct tcase { const char *id, *title, *ref; unsigned flags; int (*fn)(void); };

static const struct tcase cases[] = {
    { "n01", "misc nodes copro_sensor, copro_ctrl, copro_tracker", "1.5 3.1", F_FIRST, t_nodes },
    { "n02", "misc node copro_als", "1.5 3.1", F_FIRST, t_als_node },
    { "s01", "open-close: new ring geometry, no read/write, poll always ready", "4.4#1 2.8 3.1", F_NODES, t_s01 },
    { "s02", "single-type: 50 events of type 1 byte for byte", "4.4#2 4.3", F_NODES | F_EMIT, t_s02 },
    { "s03", "three-nodes: types 1,2,3,10 / 6 / 7 routed to their rings in order", "4.4#3 2.9", F_NODES | F_EMIT, t_s03 },
    { "s04", "als: ring parameters ioctl, 4992-byte events, counters continue across opens", "4.4#4 2.8", F_ALS | F_EMIT, t_s04 },
    { "s05", "sensor+als: independent clients, both closing orders", "4.4#5", F_NODES | F_ALS | F_EMIT, t_s05 },
    { "s06", "rate-change: timestamp step follows the rate (Hz*1024)", "4.4#6 4.2", F_NODES | F_EMIT, t_s06 },
    { "s07", "disable-enable: rate 0 stops a type, sample numbers continue", "4.4#7", F_NODES | F_EMIT, t_s07 },
    { "s08", "als-params/flicker-params forwarded for types 11 and 12", "4.4#8 3.2", F_NODES | F_EMIT, t_s08 },
    { "s09", "cross-node-config: type 1 configured through copro_ctrl", "4.4#9", F_NODES | F_EMIT, t_s09 },
    { "s10", "unrouted-types: 8, 9, 15 reach no ring", "4.4#10 2.9", F_NODES | F_EMIT, t_s10 },
    { "s11", "gate: reader starts with the first routed type, backlog dropped", "4.4#11 2.9", F_NODES | F_EMIT, t_s11 },
    { "s12", "sleep-ioctl 0x40016d01", "4.4#12 3.1", F_NODES | F_EMIT, t_s12 },
    { "s13", "ring-wrap: 450 events into 400 slots", "4.4#13 2.8", F_NODES | F_EMIT, t_s13 },
    { "s14", "queue-lap: bursts of 200 and 128 into the 128-element queue", "4.4#14 2.6", F_NODES | F_EMIT, t_s14 },
    { "s15", "als-slow-reader: 64 events in order, burst of 200", "4.4#15 2.9", F_ALS | F_EMIT | F_SLOW, t_s15 },
    { "s16", "timer-stress: invariants with the free-running producer", "4.4#16", F_NODES | F_TIMER, t_s16 },
    { "s17", "no-service: open fails, works again when the service is back", "4.4#17", F_NODES | F_EMIT | F_SLOW, t_s17 },
    { "s18", "open-fail: result -1 / -2 without queue name", "4.4#18", F_NODES | F_EMIT, t_s18 },
    { "s19", "open-result-ignored: result -1 with a valid reply", "4.4#19", F_NODES | F_EMIT, t_s19 },
    { "s20", "config-result-ignored: result -1", "4.4#20", F_NODES | F_EMIT, t_s20 },
    { "s21", "rpc-timeout: configuration and open without a reply", "4.4#21", F_NODES | F_EMIT | F_SLOW, t_s21 },
    { "s23", "name-not-terminated: clean failure", "4.4#23 trap", F_NODES | F_EMIT | F_TRAP, t_s23 },
    { "s24", "limits: unknown ioctl, bad pointers, als single opener and types", "4.4#24 3.1", F_NODES, t_s24 },
    { "s24m", "limits: the 6th descriptor is refused", "4.4#24 3.1", F_NODES | F_EMIT | F_MULTI, t_s24m },
    { "s25", "mmap-args: length, offset, private writable", "4.4#25 3.1", F_NODES | F_EMIT, t_s25 },
    { "s26", "link-cycle", "4.4#26", 0, t_s26 },
    { "x01", "close/reopen: new ring, new session", "2.8 4.2", F_NODES | F_EMIT, t_x01 },
    { "x02", "events for an unopened node are dropped", "2.9", F_NODES | F_EMIT, t_x02 },
    { "s22", "bad-esz: queue element size 152 refused", "4.4#22", F_NODES | F_EMIT, t_s22 },
};
#define NCASES (int)(sizeof cases / sizeof cases[0])

static int selected(const struct tcase *t)
{
    if (!C.only)
        return 1;
    char buf[512], *s, *save = NULL;
    snprintf(buf, sizeof buf, "%s", C.only);
    for (s = strtok_r(buf, ",", &save); s; s = strtok_r(NULL, ",", &save))
        if (!strcmp(s, t->id))
            return 1;
    return 0;
}

static const char *gate(const struct tcase *t)
{
    static char why[300];
    if ((t->flags & F_TRAP) && !C.traps)
        return "crashes the stock driver (spec 1.8 R1): run with --traps on the clean-room stack";
    if ((t->flags & F_MULTI) && !C.multi_open)
        return "needs two openers on one node: run with --multi-open";
    if ((t->flags & F_TIMER) && !C.timer)
        return "needs the device property sensor-run=timer: run with --timer";
    if (t->flags & F_FIRST)
        return NULL;
    if ((t->flags & F_NODES) && !P.nodes)
        return "prereq: sensor device nodes missing (n01)";
    if ((t->flags & F_ALS) && !P.als)
        return "prereq: /dev/copro_als missing (n02)";
    if ((t->flags & F_EMIT) && !P.sc) {
        snprintf(why, sizeof why, "prereq: sim_ctl_svr unavailable (%s)", P.sc_why);
        return why;
    }
    if ((t->flags & F_EMIT) && !P.hooks)
        return "prereq: the device model has no sensor hooks (sensor-state)";
    return NULL;
}

static int run_case(int n, const struct tcase *t)
{
    const char *why = gate(t);
    if (why) {
        printf("ok %d - %s %s [%s] # SKIP %s\n", n, t->id, t->title, t->ref, why);
        fflush(stdout);
        return 0;
    }
    int pfd[2];
    if (pipe(pfd) < 0) {
        printf("not ok %d - %s %s [%s] # pipe: %s\n", n, t->id, t->title, t->ref, strerror(errno));
        return 1;
    }
    fflush(stdout);
    int tmo = t->flags & (F_SLOW | F_TRAP) ? 3 * C.case_timeout : C.case_timeout;
    pid_t pid = fork();
    if (pid == 0) {
        close(pfd[0]);
        g_res_fd = pfd[1];
        g_fail = 0;
        g_case = t->id;
        alarm((unsigned)tmo);
        int r = t->fn();
        close_all();
        sc_close();
        fflush(stdout);
        _exit(r == RES_SKIP ? RES_SKIP : (g_fail ? 1 : 0));
    }
    close(pfd[1]);
    int status = 0;
    char reason[300] = "";
    ssize_t k = read(pfd[0], reason, sizeof reason - 1);   /* returns when the child exits */
    reason[k > 0 ? k : 0] = 0;
    close(pfd[0]);
    waitpid(pid, &status, 0);
    int bad = 0;
    if (WIFSIGNALED(status)) {
        printf("not ok %d - %s %s [%s]\n# %s\n", n, t->id, t->title, t->ref,
               WTERMSIG(status) == SIGALRM ? "timeout" : strsignal(WTERMSIG(status)));
        if (WTERMSIG(status) == SIGALRM)
            printf("#   FAIL case did not finish within %d s\n", tmo);
        bad = 1;
    } else if (WEXITSTATUS(status) == RES_SKIP) {
        printf("ok %d - %s %s [%s] # SKIP %s\n", n, t->id, t->title, t->ref, reason);
    } else if (WEXITSTATUS(status) == 0) {
        printf("ok %d - %s %s [%s]\n", n, t->id, t->title, t->ref);
    } else {
        printf("not ok %d - %s %s [%s]\n", n, t->id, t->title, t->ref);
        bad = 1;
    }
    fflush(stdout);
    return bad;
}

/* LiteRPC + sim_ctl_svr; fills P.sc / P.sc_why */
static void probe_simctl(int wait_ms)
{
    long t0 = now_ms();
    for (;;) {
        P.ctrl = lr_find_ctrl();
        char p[64];
        snprintf(p, sizeof p, "/dev/literpc_ctrl%d", P.ctrl);
        P.lr = P.ctrl >= 0 && exists(p);
        if (P.lr || now_ms() - t0 >= wait_ms)
            break;
        msleep(50);
    }
    if (!P.lr) {
        snprintf(P.sc_why, sizeof P.sc_why, "no LiteRPC control device");
        return;
    }
    char reply[64] = "";
    int r = sc_lookup();
    if (r < 0)
        snprintf(P.sc_why, sizeof P.sc_why, "name service: %s", r == -ENOENT ? "sim_ctl_svr not found" : strerror(-r));
    else if ((r = sc("echo sns-probe", reply, sizeof reply)) < 0 || strcmp(reply, "sns-probe") != 0)
        snprintf(P.sc_why, sizeof P.sc_why, "echo probe failed");
    else
        P.sc = 1;
}

static void prerequisites(void)
{
    long t0 = now_ms(), lim = C.wait_s * 1000L;
    for (;;) {
        P.nodes = devnode_ok(NODE[0].dev, NODE[0].sys) && devnode_ok(NODE[1].dev, NODE[1].sys) &&
                  devnode_ok(NODE[2].dev, NODE[2].sys);
        P.als = devnode_ok(NODE[N_ALS].dev, NODE[N_ALS].sys);
        if ((P.nodes && P.als) || now_ms() - t0 >= lim)
            break;
        msleep(50);
    }
    long left = lim - (now_ms() - t0);
    probe_simctl(left > 0 ? (int)left : 0);
    if (P.sc) {
        char reply[1024];
        int r = sc("sensor-state", reply, sizeof reply);
        P.hooks = r >= 0 && strcmp(reply, "unknown") != 0;
    }
    sc_close();
    note("prerequisites after %ld ms: nodes=%d als=%d literpc=%d sim_ctl=%d (0x%x) hooks=%d%s%s", now_ms() - t0, P.nodes,
         P.als, P.lr, P.sc, P.sc_addr, P.hooks, P.sc ? "" : ": ", P.sc ? "" : P.sc_why);
}

static void usage(void)
{
    fputs("usage: sensor-abi [--wait S] [--only ID[,ID..]] [--timeout S] [--traps] [--multi-open] [--timer]\n"
          "                  [--strict-errno] [--list]\n"
          "       sensor-abi [--wait S] --simctl '<hook command>'\n",
          stderr);
}

int main(int argc, char **argv)
{
    const char *simctl = NULL;
    setvbuf(stdout, NULL, _IOLBF, 0);
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (!strcmp(a, "--wait") && i + 1 < argc) C.wait_s = atoi(argv[++i]);
        else if (!strcmp(a, "--only") && i + 1 < argc) C.only = argv[++i];
        else if (!strcmp(a, "--timeout") && i + 1 < argc) C.case_timeout = atoi(argv[++i]);
        else if (!strcmp(a, "--traps")) C.traps = 1;
        else if (!strcmp(a, "--multi-open")) C.multi_open = 1;
        else if (!strcmp(a, "--timer")) C.timer = 1;
        else if (!strcmp(a, "--strict-errno")) C.strict_errno = 1;
        else if (!strcmp(a, "--simctl") && i + 1 < argc) simctl = argv[++i];
        else if (!strcmp(a, "--list")) C.list = 1;
        else { usage(); return 2; }
    }
    if (C.list) {
        for (int i = 0; i < NCASES; i++)
            printf("%s\t%-14s\t%s%s%s%s%s%s\t%s\n", cases[i].id, cases[i].ref, cases[i].flags & F_EMIT ? "hooks " : "",
                   cases[i].flags & F_ALS ? "als " : "", cases[i].flags & F_TRAP ? "trap " : "",
                   cases[i].flags & F_MULTI ? "multi-open " : "", cases[i].flags & F_TIMER ? "timer " : "",
                   cases[i].flags & F_SLOW ? "slow " : "", cases[i].title);
        return 0;
    }
    signal(SIGPIPE, SIG_IGN);
    if (simctl) {
        char reply[1024];
        probe_simctl(C.wait_s * 1000);
        if (!P.sc) {
            fprintf(stderr, "sensor-abi: sim_ctl_svr unavailable (%s)\n", P.sc_why);
            return 1;
        }
        int r = sc(simctl, reply, sizeof reply);
        sc_close();
        if (r < 0) {
            fprintf(stderr, "sensor-abi: '%s': %s\n", simctl, strerror(-r));
            return 1;
        }
        puts(reply);
        return 0;
    }
    int n = 0;
    for (int i = 0; i < NCASES; i++)
        n += selected(&cases[i]);
    printf("TAP version 13\n1..%d\n", n);
    prerequisites();
    int k = 0, bad = 0, skipped = 0;
    for (int i = 0; i < NCASES; i++) {
        if (!selected(&cases[i]))
            continue;
        if (gate(&cases[i]))
            skipped++;
        bad += run_case(++k, &cases[i]);
    }
    printf("# summary: %d cases, %d not ok, %d skipped by gate\n", k, bad, skipped);
    return bad ? 1 : 0;
}
