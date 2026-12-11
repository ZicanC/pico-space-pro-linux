// SPDX-License-Identifier: MIT
/*
 * sensor-smoke - first end-to-end experiment of the B8 sensor path (configuration a: stock
 * kernel + stock copro_common / copro_sensor / copro_als on vivian-ep). Plain C against the
 * user ABI table of docs/b8-sensor-spec.md section 3; the expected event bytes are the
 * formulas of section 4.2 / 4.3. Vivian-side actions (sensor-emit, sensor-state) go through
 * the model's sim_ctl_svr with raw LiteRPC character-device calls (docs/device-spec.md 16).
 *
 *   sensor-smoke [--wait S] [--no-als] [--probe-unaligned]
 *
 * Steps: wait for the device nodes and for sim_ctl; open/close without configuration; one
 * session with types 1 and 2 on /dev/copro_sensor (ring header, 60 events byte for byte,
 * rate 0); the three nodes together (types 6 and 7 routed to copro_ctrl / copro_tracker);
 * /dev/copro_als (ring parameters, types 13 and 14, 4992-byte events). The mmap'ed rings are
 * device memory: they are read ONLY with aligned 64-bit loads (spec R2); --probe-unaligned
 * additionally tries one unaligned load in a child process and reports what happened.
 *
 * Output: TAP-like "ok N - text" / "not ok N - text" lines, "# info:" lines, and a last line
 * "sensor-smoke: N checks, F failed". Exit status 0 when nothing failed, 1 otherwise, 2 when
 * the prerequisites never appeared.
 */
#define _GNU_SOURCE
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
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define SNS_IOC_CONFIG  0x40016d08u
#define SNS_IOC_SLEEP   0x40016d01u
#define ALS_IOC_PARAMS  0x80016d02u
#define RING_HDR        0xc0
#define SNS_MAP         0xf000
#define SNS_ESZ         152
#define SNS_ECNT        400
#define ALS_MAP         0x3d000
#define ALS_ESZ         4992
#define ALS_ECNT        50
#define TS0             1000000000000ULL
#define RATE_1000HZ     0xfa000ULL
#define RATE_10HZ       0x2800ULL

#define LR_CREATE       0x4088b501u
#define LR_DESTROY      0x0000b502u
#define LR_HDR          16
#define SYSCLS          "/sys/class/literpc"

struct sns_cfg {
    uint32_t type;
    uint32_t pad;
    uint64_t rate;
    uint32_t q[4];
};

struct lr_info {
    char name[128];
    uint32_t src;
    uint32_t dst;
};

static int g_n, g_fail;

static void check(int ok, const char *fmt, ...)
{
    va_list ap;

    g_n++;
    g_fail += !ok;
    printf("%s %d - ", ok ? "ok" : "not ok", g_n);
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    printf("\n");
    fflush(stdout);
}

static void info(const char *fmt, ...)
{
    va_list ap;

    printf("# info: ");
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    printf("\n");
    fflush(stdout);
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

    nanosleep(&ts, NULL);
}

static int read_file(const char *path, char *buf, size_t cap)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    ssize_t n;

    if (fd < 0)
        return -errno;
    n = read(fd, buf, cap - 1);
    close(fd);
    if (n < 0)
        return -EIO;
    buf[n] = 0;
    return (int)n;
}

/* ------------------------------------------------------------------ sim_ctl over LiteRPC */

static struct {
    int ctrl;           /* literpc_ctrl<N> of the A55 channel */
    int id;             /* our endpoint device literpc<id> */
    int fd;
    uint32_t addr;      /* V address of sim_ctl_svr */
    uint8_t seq;
    char name[64];
} sc = { .ctrl = -1, .id = -1, .fd = -1, .seq = 0x60 };

static int lr_find_ctrl(void)
{
    DIR *d = opendir(SYSCLS);
    struct dirent *e;
    int id = -ENOENT, n;

    if (!d)
        return -errno;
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

static int lr_find_ept(const char *name)
{
    char dir[96], want[160];
    DIR *d;
    struct dirent *e;
    int id, found = -ENOENT;

    snprintf(dir, sizeof dir, SYSCLS "/literpc_ctrl%d", sc.ctrl);
    snprintf(want, sizeof want, "%s\n", name);
    d = opendir(dir);
    if (!d)
        return -errno;
    while ((e = readdir(d)) != NULL) {
        char p[400], v[160];

        if (strncmp(e->d_name, "literpc_ctrl", 12) == 0 || sscanf(e->d_name, "literpc%d", &id) != 1)
            continue;
        snprintf(p, sizeof p, "%s/%s/ept_name", dir, e->d_name);
        if (read_file(p, v, sizeof v) > 0 && strcmp(v, want) == 0 && id > found)
            found = id;
    }
    closedir(d);
    return found;
}

static int lr_call(uint32_t dst, const void *data, size_t len, void *reply, size_t cap, int timeout_ms)
{
    uint8_t buf[LR_HDR + 1100], seq = ++sc.seq;
    long t0 = now_ms();

    memset(buf, 0, LR_HDR);
    memcpy(buf + 4, &dst, 4);
    buf[8] = seq;
    memcpy(buf + LR_HDR, data, len);
    if (write(sc.fd, buf, LR_HDR + len) < 0)
        return -errno;
    for (;;) {
        struct pollfd p = { .fd = sc.fd, .events = POLLIN };
        long left = timeout_ms - (now_ms() - t0);
        ssize_t n;

        if (left <= 0 || poll(&p, 1, (int)left) <= 0)
            return -ETIMEDOUT;
        n = read(sc.fd, buf, sizeof buf);
        if (n < 0)
            return -errno;
        if (n < LR_HDR || buf[8] != seq)
            continue;
        n -= LR_HDR;
        memcpy(reply, buf + LR_HDR, (size_t)n < cap ? (size_t)n : cap);
        return (int)n;
    }
}

/* endpoint device + name lookup of sim_ctl_svr; 0 or a negative errno */
static int sc_open(void)
{
    struct lr_info in;
    char p[64], sd[96], v[32];
    uint8_t r[16];
    int fd, n;
    long t0;

    if (sc.fd >= 0)
        return 0;
    sc.ctrl = lr_find_ctrl();
    if (sc.ctrl < 0)
        return sc.ctrl;
    if (sc.id < 0) {
        memset(&in, 0, sizeof in);
        snprintf(sc.name, sizeof sc.name, "sns-smoke-%d", (int)getpid());
        strcpy(in.name, sc.name);
        in.src = in.dst = 0xffffffffu;
        snprintf(p, sizeof p, "/dev/literpc_ctrl%d", sc.ctrl);
        fd = open(p, O_RDWR | O_CLOEXEC);
        if (fd < 0)
            return -errno;
        n = ioctl(fd, LR_CREATE, &in);
        close(fd);
        if (n < 0)
            return -errno;
        sc.id = lr_find_ept(sc.name);
        if (sc.id < 0)
            return sc.id;
    }
    /* the /dev node appears when mdev has handled the uevent: wait for the right number */
    snprintf(p, sizeof p, "/dev/literpc%d", sc.id);
    snprintf(sd, sizeof sd, SYSCLS "/literpc%d/dev", sc.id);
    for (t0 = now_ms();; msleep(10)) {
        struct stat st;
        unsigned ma, mi;

        if (read_file(sd, v, sizeof v) > 0 && sscanf(v, "%u:%u", &ma, &mi) == 2 && stat(p, &st) == 0 &&
            S_ISCHR(st.st_mode) && major(st.st_rdev) == ma && minor(st.st_rdev) == mi)
            break;
        if (now_ms() - t0 > 10000)
            return -ETIMEDOUT;
    }
    fd = open(p, O_RDWR | O_CLOEXEC);
    if (fd < 0)
        return -errno;
    sc.fd = fd;
    n = lr_call(0, "sim_ctl_svr", 12, r, sizeof r, 5000);
    if (n == 4)
        memcpy(&sc.addr, r, 4);
    if (n != 4 || sc.addr == 0xffffffffu) {
        close(sc.fd);
        sc.fd = -1;
        return n < 0 ? n : -ENOENT;
    }
    return 0;
}

static void sc_close(void)
{
    if (sc.fd >= 0) {
        ioctl(sc.fd, LR_DESTROY, 0);
        close(sc.fd);
    }
    sc.fd = -1;
    sc.id = -1;
}

/* one hook command; reply text (NUL-terminated here) */
static const char *simctl(const char *cmd)
{
    static char reply[1024];
    int n = lr_call(sc.addr, cmd, strlen(cmd), reply, sizeof reply - 1, 6000);

    if (n < 0)
        snprintf(reply, sizeof reply, "<error %d>", n);
    else
        reply[(size_t)n < sizeof reply - 1 ? (size_t)n : sizeof reply - 1] = 0;
    return reply;
}

/* --------------------------------------------------------- ring access (aligned u64 only) */

static uint64_t rd64(const void *map, size_t off)
{
    return *(const volatile uint64_t *)((const char *)map + off);
}

struct ring_hdr {
    uint32_t elem_cnt, wr_cnt, elem_size;
    uint64_t wptr, base, size;
};

static void ring_hdr(const void *map, struct ring_hdr *h)
{
    uint64_t w = rd64(map, 0x10);

    h->elem_cnt = (uint32_t)w;
    h->wr_cnt = (uint32_t)(w >> 32);
    h->wptr = rd64(map, 0x18);
    h->base = rd64(map, 0x20);
    h->size = rd64(map, 0x28);
    h->elem_size = (uint32_t)rd64(map, 0x40);
}

/* copy slot i (elem_size is a multiple of 8, slots are 8-byte aligned) */
static void ring_slot(const void *map, unsigned i, size_t esz, uint8_t *out)
{
    size_t off = RING_HDR + (size_t)i * esz, k;

    for (k = 0; k < esz; k += 8) {
        uint64_t w = rd64(map, off + k);

        memcpy(out + k, &w, 8);
    }
}

static int wait_wr_cnt(const void *map, uint32_t want, int timeout_ms)
{
    long t0 = now_ms();
    struct ring_hdr h;

    for (;;) {
        ring_hdr(map, &h);
        if (h.wr_cnt == want)
            return 0;
        if (now_ms() - t0 > timeout_ms)
            return -ETIMEDOUT;
        msleep(2);
    }
}

/* ------------------------------------------------------------ expected events (spec 4.3) */

static void put16(uint8_t *p, int v)   { uint16_t x = (uint16_t)v; memcpy(p, &x, 2); }
static void put32(uint8_t *p, uint32_t v) { memcpy(p, &v, 4); }
static void put64(uint8_t *p, uint64_t v) { memcpy(p, &v, 8); }
static void putf(uint8_t *p, float v)  { memcpy(p, &v, 4); }

static void expect(uint8_t *e, size_t esz, unsigned t, uint64_t n, uint64_t ts)
{
    int64_t k = (int64_t)n;
    unsigned o;

    memset(e, 0, esz);
    put32(e, 1);
    put32(e + 8, t);
    put64(e + 0x10, ts);
    switch (t) {
    case 1:
        putf(e + 0x18, (float)((int)(n % 64) - 32) * 0.25f);
        putf(e + 0x1c, 9.75f);
        putf(e + 0x20, -0.5f * (float)(n % 8));
        putf(e + 0x24, 25.0f + 0.125f * (float)(n % 16));
        put64(e + 0x30, n + 1);
        break;
    case 2:
        putf(e + 0x18, (float)((int)(n % 128) - 64) * 0.015625f);
        putf(e + 0x1c, (float)((int)(3 * n % 128) - 64) * 0.0078125f);
        putf(e + 0x20, 0.5f);
        putf(e + 0x24, 25.0f + 0.125f * (float)(n % 16));
        put64(e + 0x30, n + 1);
        break;
    case 6:
        k = (int64_t)(n / 2);
        e[0x18] = (uint8_t)(1 + n % 2);
        put16(e + 0x19, (int)(3 * k % 2001 - 1000));
        put16(e + 0x1b, (int)-(k % 501));
        put16(e + 0x1d, 250);
        put16(e + 0x1f, (int)(k % 257 - 128));
        put16(e + 0x21, 2048);
        put16(e + 0x23, (int)-(5 * k % 1001));
        put16(e + 0x25, (int)(k % 64));
        e[0x27] = (uint8_t)k;
        e[0x28] = (uint8_t)(k + 1);
        put64(e + 0x2a, ts - 500000);
        break;
    case 7:
        e[0x18] = 1;
        e[0x1a] = (uint8_t)(n + 1);
        put64(e + 0x1c, ts - 500000);
        put16(e + 0x28, (int)(3 * k % 2001 - 1000));
        put16(e + 0x2a, (int)-(k % 501));
        put16(e + 0x2c, 250);
        put16(e + 0x2e, (int)(k % 257 - 128));
        put16(e + 0x30, 2048);
        put16(e + 0x32, (int)-(5 * k % 1001));
        put16(e + 0x34, (int)(32768 + k % 512));
        put16(e + 0x36, (int)(32768 - k % 256));
        put16(e + 0x38, 33000);
        put16(e + 0x3a, (int)(k % 64));
        break;
    case 13:
        put32(e + 0x18, (uint32_t)(2700 + n % 3800));
        put32(e + 0x1c, (uint32_t)(n % 1000));
        for (o = 0x30; o < 0x1364; o++)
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
        for (o = 0x30; o < 0x1364; o++)
            e[o] = (uint8_t)(11 * o + n);
        break;
    }
}

static int cfg(int fd, uint32_t type, uint64_t rate, uint32_t q0, uint32_t q1, uint32_t q2, uint32_t q3)
{
    struct sns_cfg c = { .type = type, .rate = rate, .q = { q0, q1, q2, q3 } };

    return ioctl(fd, SNS_IOC_CONFIG, &c) < 0 ? -errno : 0;
}

/* ------------------------------------------------------------------------------- steps */

static int wait_prereq(int wait_s, int want_als)
{
    long t0 = now_ms();
    int r = -1;

    for (;;) {
        if (access("/dev/copro_sensor", F_OK) == 0 && access("/dev/copro_ctrl", F_OK) == 0 &&
            access("/dev/copro_tracker", F_OK) == 0 && (!want_als || access("/dev/copro_als", F_OK) == 0)) {
            r = sc_open();
            if (r == 0 && strcmp(simctl("echo smoke"), "smoke") == 0)
                return 0;
        }
        if (now_ms() - t0 > wait_s * 1000L) {
            info("prerequisites missing after %d s: copro_sensor=%d copro_ctrl=%d copro_tracker=%d copro_als=%d "
                 "sim_ctl=%d", wait_s, access("/dev/copro_sensor", F_OK) == 0, access("/dev/copro_ctrl", F_OK) == 0,
                 access("/dev/copro_tracker", F_OK) == 0, access("/dev/copro_als", F_OK) == 0, r);
            return -1;
        }
        msleep(100);
    }
}

/* scheduling facts of a kernel thread whose comm starts with prefix (information only) */
static void thread_info(const char *prefix)
{
    DIR *d = opendir("/proc");
    struct dirent *e;
    int found = 0;

    while (d && (e = readdir(d)) != NULL) {
        char p[64], v[2048], *a, *q;
        int pid = atoi(e->d_name);

        if (pid <= 0)
            continue;
        snprintf(p, sizeof p, "/proc/%d/comm", pid);
        if (read_file(p, v, sizeof v) <= 0 || strncmp(v, prefix, strlen(prefix)) != 0)
            continue;
        v[strcspn(v, "\n")] = 0;
        printf("# info: kernel thread %d '%s'", pid, v);
        snprintf(p, sizeof p, "/proc/%d/status", pid);
        if (read_file(p, v, sizeof v) > 0 && (a = strstr(v, "Cpus_allowed_list:")) != NULL) {
            a += 18;
            a += strspn(a, " \t");
            a[strcspn(a, "\n")] = 0;
            printf(" Cpus_allowed_list=%s", a);
        }
        snprintf(p, sizeof p, "/proc/%d/stat", pid);
        if (read_file(p, v, sizeof v) > 0 && (q = strrchr(v, ')')) != NULL) {
            int k, prio = 0, policy = -1;
            char st = '?';

            /* fields after comm: state(3) ... priority(18) ... policy(41) */
            st = q[2];
            for (k = 3, a = q + 2; a && k < 41; k++) {
                a = strchr(a + 1, ' ');
                if (a && k + 1 == 18)
                    prio = atoi(a + 1);
                if (a && k + 1 == 41)
                    policy = atoi(a + 1);
            }
            printf(" state=%c priority=%d policy=%d", st, prio, policy);
        }
        printf("\n");
        found = 1;
    }
    if (d)
        closedir(d);
    if (!found)
        info("kernel thread '%s*' not found", prefix);
    fflush(stdout);
}

static void step_open_close(void)
{
    struct ring_hdr h;
    long t0 = now_ms();
    int fd = open("/dev/copro_sensor", O_RDWR);
    void *m;

    check(fd >= 0, "open(/dev/copro_sensor) without configuration (errno %d, %ld ms)", fd < 0 ? errno : 0,
          now_ms() - t0);
    if (fd < 0)
        return;
    m = mmap(NULL, SNS_MAP, PROT_READ, MAP_SHARED, fd, 0);
    check(m != MAP_FAILED, "mmap(0xf000, PROT_READ, MAP_SHARED) (errno %d)", m == MAP_FAILED ? errno : 0);
    if (m != MAP_FAILED) {
        ring_hdr(m, &h);
        check(h.elem_cnt == SNS_ECNT && h.elem_size == SNS_ESZ && h.wr_cnt == 0 && h.wptr == h.base &&
              h.size == SNS_MAP, "new ring header: elem_cnt %u elem_size %u wr_cnt %u wptr-base %lld size 0x%llx",
              h.elem_cnt, h.elem_size, h.wr_cnt, (long long)(h.wptr - h.base), (unsigned long long)h.size);
        info("ring header +0x00 %#llx +0x08 %#llx +0x30 %#llx +0x38 %#llx (kernel internal)",
             (unsigned long long)rd64(m, 0), (unsigned long long)rd64(m, 8), (unsigned long long)rd64(m, 0x30),
             (unsigned long long)rd64(m, 0x38));
        munmap(m, SNS_MAP);
    }
    check(close(fd) == 0, "close without configuration");
}

static void probe_unaligned(const void *m)
{
    pid_t pid = fork();
    int st = 0;

    if (pid == 0) {
        volatile uint32_t v = *(const volatile uint32_t *)((const char *)m + RING_HDR + 1);

        _exit(v == 0 ? 0 : 1);
    }
    waitpid(pid, &st, 0);
    if (WIFSIGNALED(st))
        info("unaligned 32-bit load from the mapping: child killed by signal %d (%s)", WTERMSIG(st),
             strsignal(WTERMSIG(st)));
    else
        info("unaligned 32-bit load from the mapping: no fault (exit %d)", WEXITSTATUS(st));
}

static void step_sensor(int probe)
{
    static uint8_t got[SNS_ESZ], want[SNS_ESZ];
    struct ring_hdr h;
    uint32_t us;
    int fd = open("/dev/copro_sensor", O_RDWR), r, bad = 0;
    unsigned i;
    void *m;

    check(fd >= 0, "open(/dev/copro_sensor) (errno %d)", fd < 0 ? errno : 0);
    if (fd < 0)
        return;
    m = mmap(NULL, SNS_MAP, PROT_READ, MAP_SHARED, fd, 0);
    check(m != MAP_FAILED, "mmap ring");
    if (m == MAP_FAILED) {
        close(fd);
        return;
    }
    check(strcmp(simctl("sensor-emit 1 1"), "not-enabled 1") == 0, "sensor-emit before CONFIG -> not-enabled 1 (%s)",
          simctl("sensor-emit 1 1"));
    r = cfg(fd, 1, RATE_1000HZ, 0, 0, 0, 0);
    check(r == 0, "ioctl 0x40016d08 {type 1, 1000 Hz} = %d", r);
    check(strcmp(simctl("sensor-emit 1 50"), "ok 50") == 0, "sim_ctl sensor-emit 1 50 -> ok 50");
    r = wait_wr_cnt(m, 50, 3000);
    ring_hdr(m, &h);
    check(r == 0 && h.wptr - h.base == 50 * SNS_ESZ, "ring wr_cnt 50, wptr-base = 50 * 152 (wr_cnt %u, diff %lld)",
          h.wr_cnt, (long long)(h.wptr - h.base));
    for (i = 0; i < 50; i++) {
        ring_slot(m, i, SNS_ESZ, got);
        expect(want, SNS_ESZ, 1, i, TS0 + i * 1000000ULL);
        bad += memcmp(got, want, SNS_ESZ) != 0;
    }
    check(bad == 0, "50 type-1 events byte-identical to the formulas (%d differ)", bad);

    r = cfg(fd, 2, RATE_1000HZ / 2, 0, 0, 0, 0);
    check(r == 0, "ioctl {type 2, 500 Hz} = %d", r);
    check(strcmp(simctl("sensor-emit 1,2 5"), "ok 10") == 0, "sensor-emit 1,2 5 -> ok 10");
    r = wait_wr_cnt(m, 60, 3000);
    for (i = 0, bad = 0; i < 10; i++) {
        unsigned t = 1 + i % 2, k = i / 2;

        ring_slot(m, 50 + i, SNS_ESZ, got);
        expect(want, SNS_ESZ, t, t == 1 ? 50 + k : k, TS0 + (t == 1 ? (50 + k) * 1000000ULL : k * 2000000ULL));
        bad += memcmp(got, want, SNS_ESZ) != 0;
    }
    check(r == 0 && bad == 0, "types 1 and 2 interleaved in emit order, type 2 with 2 000 000 ns steps (%d differ)", bad);

    thread_info("copro_sensor:da");
    us = 5000;
    r = ioctl(fd, SNS_IOC_SLEEP, &us);
    us = 1000;
    check(r == 0 && ioctl(fd, SNS_IOC_SLEEP, &us) == 0, "ioctl 0x40016d01 (sleep 5000, back to 1000)");
    errno = 0;
    check(ioctl(fd, 0x40016d77u, &us) == -1 && errno == EINVAL, "unknown ioctl -> EINVAL (errno %d)", errno);
    errno = 0;
    check(mmap(NULL, 0x10000, PROT_READ, MAP_SHARED, fd, 0) == MAP_FAILED && errno == EINVAL,
          "mmap 0x10000 -> EINVAL (errno %d)", errno);
    errno = 0;
    check(mmap(NULL, 0x1000, PROT_READ | PROT_WRITE, MAP_PRIVATE, fd, 0) == MAP_FAILED && errno == EINVAL,
          "mmap PROT_WRITE | MAP_PRIVATE -> EINVAL (errno %d)", errno);
    if (probe)
        probe_unaligned(m);

    r = cfg(fd, 1, 0, 0, 0, 0, 0);
    check(r == 0 && strcmp(simctl("sensor-emit 1 1"), "not-enabled 1") == 0, "rate 0 disables type 1");
    info("sensor-state: %s", simctl("sensor-state"));
    munmap(m, SNS_MAP);
    check(close(fd) == 0, "close");
    check(strstr(simctl("sensor-state"), "clients=0") != NULL, "after close the service has no client (%s)",
          simctl("sensor-state"));
}

static void step_three_nodes(void)
{
    static const char *const node[3] = { "/dev/copro_sensor", "/dev/copro_ctrl", "/dev/copro_tracker" };
    static const unsigned type_of[3] = { 1, 6, 7 };
    static uint8_t got[SNS_ESZ], want[SNS_ESZ];
    int fd[3], i, r, bad;
    void *m[3];
    unsigned k;

    for (i = 0; i < 3; i++) {
        fd[i] = open(node[i], O_RDWR);
        m[i] = fd[i] >= 0 ? mmap(NULL, SNS_MAP, PROT_READ, MAP_SHARED, fd[i], 0) : MAP_FAILED;
    }
    check(m[0] != MAP_FAILED && m[1] != MAP_FAILED && m[2] != MAP_FAILED, "three nodes opened and mapped");
    if (m[0] == MAP_FAILED || m[1] == MAP_FAILED || m[2] == MAP_FAILED)
        goto out;
    check(strstr(simctl("sensor-state"), "clients=1") != NULL, "one service client for three open nodes");
    /* any node accepts any type: configure everything through the ctrl fd */
    r = cfg(fd[1], 1, RATE_1000HZ, 0, 0, 0, 0) | cfg(fd[1], 6, RATE_1000HZ, 0, 0, 0, 0) |
        cfg(fd[1], 7, RATE_1000HZ, 0, 0, 0, 0);
    check(r == 0, "types 1, 6, 7 configured through /dev/copro_ctrl");
    check(strcmp(simctl("sensor-emit 1,6,7 8"), "ok 24") == 0, "sensor-emit 1,6,7 8 -> ok 24");
    for (i = 0; i < 3; i++) {
        r = wait_wr_cnt(m[i], 8, 3000);
        for (k = 0, bad = 0; k < 8; k++) {
            ring_slot(m[i], k, SNS_ESZ, got);
            expect(want, SNS_ESZ, type_of[i], k, TS0 + k * 1000000ULL);
            bad += memcmp(got, want, SNS_ESZ) != 0;
        }
        check(r == 0 && bad == 0, "%s ring: 8 events of type %u only (%d differ)", node[i], type_of[i], bad);
    }
out:
    for (i = 2; i >= 0; i--) {
        if (m[i] != MAP_FAILED)
            munmap(m[i], SNS_MAP);
        if (fd[i] >= 0)
            close(fd[i]);
    }
    check(strstr(simctl("sensor-state"), "clients=0") != NULL, "all closed: no service client");
}

static void step_als(void)
{
    static uint8_t got[ALS_ESZ], want[ALS_ESZ];
    uint32_t par[3] = { 0, 0, 0 };
    struct ring_hdr h;
    uint64_t P = 1024000000000ULL / RATE_10HZ;
    uint32_t wr0;
    unsigned first, i;
    long t0 = now_ms();
    int fd = open("/dev/copro_als", O_RDWR), r, bad = 0;
    void *m;

    check(fd >= 0, "open(/dev/copro_als) (errno %d, %ld ms)", fd < 0 ? errno : 0, now_ms() - t0);
    if (fd < 0)
        return;
    errno = 0;
    check(open("/dev/copro_als", O_RDWR) < 0 && errno == EBUSY, "second open -> EBUSY (errno %d)", errno);
    r = ioctl(fd, ALS_IOC_PARAMS, par);
    check(r == 0 && par[0] == ALS_MAP && par[1] == ALS_ECNT && par[2] == ALS_ESZ,
          "ioctl 0x80016d02 -> {0x%x, %u, %u}", par[0], par[1], par[2]);
    m = mmap(NULL, ALS_MAP, PROT_READ, MAP_SHARED, fd, 0);
    check(m != MAP_FAILED, "mmap(0x3d000) (errno %d)", m == MAP_FAILED ? errno : 0);
    if (m == MAP_FAILED) {
        close(fd);
        return;
    }
    ring_hdr(m, &h);
    wr0 = h.wr_cnt;
    first = (unsigned)((h.wptr - h.base) / ALS_ESZ);
    check(h.elem_cnt == ALS_ECNT && h.elem_size == ALS_ESZ && h.size == ALS_MAP,
          "ALS ring header: elem_cnt %u elem_size %u size 0x%llx (wr_cnt %u at open)", h.elem_cnt, h.elem_size,
          (unsigned long long)h.size, h.wr_cnt);
    errno = 0;
    check(cfg(fd, 1, RATE_10HZ, 0, 0, 0, 0) == -EINVAL, "type 1 on /dev/copro_als -> EINVAL");
    r = cfg(fd, 13, RATE_10HZ, 7, 512 | 77u << 16, 35970, 0) | cfg(fd, 14, RATE_10HZ, 0, 0, 0, 512 | 500u << 16);
    check(r == 0, "types 13 and 14 @ 10 Hz configured (%d)", r);
    thread_info("als_sensor_thre");
    check(strcmp(simctl("sensor-emit 13,14 5"), "ok 10") == 0, "sensor-emit 13,14 5 -> ok 10");
    r = wait_wr_cnt(m, wr0 + 10, 5000);
    ring_hdr(m, &h);
    check(r == 0, "ALS ring wr_cnt advanced by 10 (%u -> %u)", wr0, h.wr_cnt);
    for (i = 0; i < 10 && r == 0; i++) {
        ring_slot(m, (first + i) % ALS_ECNT, ALS_ESZ, got);
        expect(want, ALS_ESZ, 13 + i % 2, i / 2, TS0 + (i / 2) * P);
        bad += memcmp(got, want, ALS_ESZ) != 0;
    }
    check(r == 0 && bad == 0, "10 events of 4992 bytes byte-identical to the formulas (%d differ)", bad);
    munmap(m, ALS_MAP);
    check(close(fd) == 0, "close /dev/copro_als");
    check(strstr(simctl("sensor-state"), "clients=0") != NULL, "after close the service has no client");
}

int main(int argc, char **argv)
{
    int wait_s = 60, als = 1, probe = 0, i;

    for (i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--wait") && i + 1 < argc)
            wait_s = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--no-als"))
            als = 0;
        else if (!strcmp(argv[i], "--probe-unaligned"))
            probe = 1;
        else {
            fprintf(stderr, "usage: sensor-smoke [--wait S] [--no-als] [--probe-unaligned]\n");
            return 2;
        }
    }
    if (als && access("/sys/module/copro_als", F_OK) != 0 && access("/sys/module/psl_copro_als", F_OK) != 0 &&
        access("/dev/copro_als", F_OK) != 0)
        info("no ALS driver loaded: /dev/copro_als is expected to be missing");
    if (wait_prereq(wait_s, als) < 0) {
        printf("sensor-smoke: prerequisites missing\n");
        return 2;
    }
    info("prerequisites ready (sim_ctl_svr at %#x)", sc.addr);
    step_open_close();
    step_sensor(probe);
    step_three_nodes();
    if (als)
        step_als();
    sc_close();
    printf("sensor-smoke: %d checks, %d failed\n", g_n, g_fail);
    return g_fail ? 1 : 0;
}
