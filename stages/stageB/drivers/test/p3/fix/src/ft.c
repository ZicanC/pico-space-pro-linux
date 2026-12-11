// SPDX-License-Identifier: MIT
/*
 * ft - P3 fault-injection helper (key: faults). Raw LiteRPC / LiteQueue syscalls only (no
 * pico-copro), ABI constants from docs/p0-dep-literpc-litequeue.md (C) as used by abi-tests.
 *
 *   ft blockread <secs>          create+open an endpoint, blocking read() (no poll), alarm(secs);
 *                                prints how the read ended
 *   ft nsloop <secs> [svc]       name-service lookups in a loop on one endpoint (re-created after
 *                                errors); prints a summary per outcome
 *   ft lqmap <secs>              /dev/lq: OPEN TestQueue, mmap queue + state page, sample every
 *                                250 ms, report changes, SIGBUS and old-fd ioctl/mmap results
 *   ft lqraw <hexname> [maplen]  /dev/lq ioctl OPEN with a raw 32-byte name (hex, padded with 0),
 *                                then mmap(maplen or computed length) at the returned offset
 *   ft call <dst> <text> <ms>    one request on a fresh endpoint, print reply (dst hex)
 *   ft sink <name> <secs>        endpoint with an exact name, opened, never read
 *   ft destroyrace <n>           DESTROY while a reader and a poller (shared file) block, n times
 *   ft eptstep <name>            (P3 fix) CREATE + open O_NONBLOCK step by step with errno/time
 *   ft apmap <name> <secs>       (P3 fix A2) /dev/lq OPEN <name> (an AP queue), mmap it, close the
 *                                fd, keep the mapping <secs> s (word 0 sampled every 500 ms,
 *                                SIGBUS reported), then munmap; prints the mapping's fate
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define LR_CREATE  0x4088b501u
#define LR_DESTROY 0x0000b502u
#define LR_ANY     0xffffffffu
#define LR_HDR     16
#define LQ_OPEN    0x6c02u
#define LQ_STATE   0x12345000L
#define SYSCLS     "/sys/class/literpc"

struct lr_info { char name[128]; uint32_t src, dst; };
struct lqa { char name[32]; uint32_t e_sz, e_cnt; uint64_t addr; };

static long t0;
static long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000L + ts.tv_nsec / 1000000L;
}
static long el(void) { return now_ms() - t0; }

static int rdfile(const char *p, char *b, size_t cap)
{
    int fd = open(p, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return -errno;
    ssize_t n = read(fd, b, cap - 1);
    int e = errno;
    close(fd);
    if (n < 0)
        return -e;
    b[n] = 0;
    return (int)n;
}

/* create an endpoint device, return its id (literpc<id>) or -errno */
static int ept_create(const char *name)
{
    struct lr_info in;
    memset(&in, 0, sizeof in);
    snprintf(in.name, sizeof in.name, "%s", name);
    in.src = LR_ANY;
    in.dst = LR_ANY;
    int fd = open("/dev/literpc_ctrl0", O_RDWR | O_CLOEXEC);
    if (fd < 0)
        return -errno;
    int r = ioctl(fd, LR_CREATE, &in);
    int e = errno;
    close(fd);
    if (r < 0)
        return -e;
    /* find it by name below literpc_ctrl0 (highest id) */
    for (int tries = 0; tries < 100; tries++) {
        DIR *d = opendir(SYSCLS "/literpc_ctrl0");
        if (!d)
            return -errno;
        struct dirent *de;
        int best = -1, id;
        while ((de = readdir(d))) {
            char p[300], v[160], want[160];
            if (!strncmp(de->d_name, "literpc_ctrl", 12) || sscanf(de->d_name, "literpc%d", &id) != 1)
                continue;
            snprintf(p, sizeof p, SYSCLS "/literpc_ctrl0/%s/ept_name", de->d_name);
            snprintf(want, sizeof want, "%s\n", name);
            if (rdfile(p, v, sizeof v) > 0 && !strcmp(v, want) && id > best)
                best = id;
        }
        closedir(d);
        if (best >= 0) {
            char p[64];
            snprintf(p, sizeof p, "/dev/literpc%d", best);
            for (int w = 0; w < 100 && access(p, F_OK); w++)
                usleep(10000);
            return best;
        }
        usleep(10000);
    }
    return -ENOENT;
}

static int ept_open(int id)
{
    char p[64];
    snprintf(p, sizeof p, "/dev/literpc%d", id);
    int fd = open(p, O_RDWR | O_CLOEXEC);
    return fd < 0 ? -errno : fd;
}

static void ept_destroy(int fd)
{
    if (fd >= 0) {
        ioctl(fd, LR_DESTROY, 0);
        close(fd);
    }
}

static uint8_t seqno = 0x20;
/* request/reply; reply payload length or -errno */
static int lr_call(int fd, uint32_t dst, const void *d, size_t len, void *rep, size_t cap, int tmo)
{
    uint8_t buf[LR_HDR + 1100];
    uint8_t s = ++seqno;
    memset(buf, 0, LR_HDR);
    memcpy(buf + 4, &dst, 4);
    buf[8] = s;
    memcpy(buf + LR_HDR, d, len);
    if (write(fd, buf, LR_HDR + len) < 0)
        return -errno;
    long st = now_ms();
    for (;;) {
        long left = tmo - (now_ms() - st);
        if (left <= 0)
            return -ETIMEDOUT;
        struct pollfd p = { .fd = fd, .events = POLLIN };
        int r = poll(&p, 1, (int)left);
        if (r < 0)
            return -errno;
        if (r == 0)
            return -ETIMEDOUT;
        if (!(p.revents & POLLIN))
            return p.revents & POLLERR ? -EPIPE : -EIO;
        ssize_t n = read(fd, buf, sizeof buf);
        if (n < 0)
            return -errno;
        if (n < LR_HDR || buf[8] != s)
            continue;           /* stale reply */
        size_t pl = (size_t)n - LR_HDR;
        memcpy(rep, buf + LR_HDR, pl < cap ? pl : cap);
        return (int)pl;
    }
}

static volatile sig_atomic_t alarmed;
static void on_alarm(int s) { (void)s; alarmed = 1; }

static int cmd_blockread(int secs)
{
    char name[64];
    snprintf(name, sizeof name, "ft-br-%d", (int)getpid());
    int id = ept_create(name);
    if (id < 0) {
        printf("ft blockread: create failed: %s\n", strerror(-id));
        return 1;
    }
    int fd = ept_open(id);
    if (fd < 0) {
        printf("ft blockread: open literpc%d failed: %s\n", id, strerror(-fd));
        return 1;
    }
    struct sigaction sa = { .sa_handler = on_alarm };
    sigaction(SIGALRM, &sa, NULL);  /* no SA_RESTART: read returns EINTR */
    alarm((unsigned)secs);
    printf("ft blockread: literpc%d open, blocking read (alarm %d s)\n", id, secs);
    fflush(stdout);
    char buf[1200];
    ssize_t n = read(fd, buf, sizeof buf);
    int e = errno;
    printf("ft blockread: read=%zd errno=%s alarmed=%d t=%ld ms\n", n, n < 0 ? strerror(e) : "-",
           (int)alarmed, el());
    n = write(fd, buf, LR_HDR + 4);
    printf("ft blockread: write after=%zd errno=%s\n", n, n < 0 ? strerror(errno) : "-");
    struct pollfd p = { .fd = fd, .events = POLLIN };
    int r = poll(&p, 1, 0);
    printf("ft blockread: poll after=%d revents=0x%x\n", r, r > 0 ? p.revents : 0);
    int d = ioctl(fd, LR_DESTROY, 0);
    printf("ft blockread: DESTROY after=%d errno=%s\n", d, d < 0 ? strerror(errno) : "-");
    close(fd);
    return 0;
}

#define NOUT 16
static volatile sig_atomic_t stop;
static void on_term(int sg) { (void)sg; stop = 1; }
static int pace_us = 50000;    /* FT_PACE_US: delay between calls (keeps the transcript small) */
/* "first <err>" when calls start failing, "recovered" at the first successful call after
 * failures; endpoint re-creation alone is not a recovery. SIGTERM ends the loop (summary). */
static int cmd_nsloop(int secs, const char *svc)
{
    char name[64];
    int ecount[NOUT] = { 0 }, eval[NOUT], ne = 0, ok = 0, recreate = 0, fd = -1, failing = 0;
    long end, tfail = 0;
    struct sigaction sa = { .sa_handler = on_term };
    sigaction(SIGTERM, &sa, NULL);
    snprintf(name, sizeof name, "ft-ns-%d", (int)getpid());
    end = now_ms() + secs * 1000L;
    while (now_ms() < end && !stop) {
        int r;
        if (fd < 0) {
            int id = ept_create(name);
            r = id < 0 ? id : ept_open(id);
            if (r >= 0) {
                fd = r;
                recreate++;
                continue;
            }
        } else {
            uint8_t rep[16];
            r = lr_call(fd, 0, svc, strlen(svc) + 1, rep, sizeof rep, 3000);
            if (r == 4) {
                ok++;
                if (failing) {
                    printf("ft nsloop: t=%ld recovered after %ld ms of failures (ok=%d)\n", el(),
                           el() - tfail, ok);
                    failing = 0;
                }
                usleep(pace_us);
                continue;
            }
            if (r >= 0)
                r = -EPROTO;
        }
        int i;
        for (i = 0; i < ne && eval[i] != -r; i++)
            ;
        if (i == ne && ne < NOUT)
            eval[ne++] = -r;
        if (i < NOUT)
            ecount[i]++;
        if (!failing) {
            printf("ft nsloop: t=%ld first %s after %d ok\n", el(), strerror(-r), ok);
            failing = 1;
            tfail = el();
        }
        if (fd >= 0) {
            ept_destroy(fd);
            fd = -1;
        }
        usleep(100000);
    }
    ept_destroy(fd);
    printf("ft nsloop: summary ok=%d endpoints=%d failing_at_end=%d", ok, recreate, failing);
    for (int i = 0; i < ne; i++)
        printf(" %s=%d", strerror(eval[i]), ecount[i]);
    printf("\n");
    return ok > 0 ? 0 : 1;
}

static sigjmp_buf jb;
static volatile sig_atomic_t sigbus;
static void on_bus(int s) { (void)s; sigbus++; siglongjmp(jb, 1); }

static int cmd_lqmap(int secs)
{
    int fd = open("/dev/lq", O_RDWR | O_CLOEXEC);
    if (fd < 0) {
        printf("ft lqmap: open /dev/lq: %s\n", strerror(errno));
        return 1;
    }
    struct lqa a;
    memset(&a, 0, sizeof a);
    strcpy(a.name, "TestQueue");
    int m = ioctl(fd, LQ_OPEN, &a);
    if (m < 0) {
        printf("ft lqmap: OPEN TestQueue: %s\n", strerror(errno));
        return 1;
    }
    size_t len = ((size_t)a.e_sz * a.e_cnt + 0x40 + 4095) & ~(size_t)4095;
    volatile uint32_t *q = mmap(NULL, len, PROT_READ, MAP_SHARED, fd, (off_t)m);
    volatile uint32_t *st = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED, fd, LQ_STATE);
    printf("ft lqmap: TestQueue map=0x%x e_sz=%u e_cnt=%u len=%zu q=%s st=%s\n", m, a.e_sz, a.e_cnt,
           len, q == MAP_FAILED ? strerror(errno) : "ok", st == MAP_FAILED ? "fail" : "ok");
    if (q == MAP_FAILED || st == MAP_FAILED)
        return 1;
    struct sigaction sa = { .sa_handler = on_bus };
    sigaction(SIGBUS, &sa, NULL);
    sigaction(SIGSEGV, &sa, NULL);
    uint32_t pw = 0xdeadbeef, ps[4] = { 9, 9, 9, 9 };
    int qdead = 0, lastop = 999;
    long end = now_ms() + secs * 1000L;
    fflush(stdout);
    while (now_ms() < end) {
        uint32_t s[4] = { st[0], st[1], st[2], st[3] };
        if (memcmp(s, ps, sizeof s)) {
            printf("ft lqmap: t=%ld state=%u,%u,%u,%u\n", el(), s[0], s[1], s[2], s[3]);
            memcpy(ps, s, sizeof s);
        }
        if (!qdead) {
            if (sigsetjmp(jb, 1) == 0) {
                uint32_t w = q[0];
                if (w != pw) {
                    printf("ft lqmap: t=%ld queue word0=0x%x\n", el(), w);
                    pw = w;
                }
            } else {
                printf("ft lqmap: t=%ld SIGBUS/SEGV reading the old queue mapping\n", el());
                qdead = 1;
            }
        }
        struct lqa b;
        memset(&b, 0, sizeof b);
        strcpy(b.name, "TestQueue");
        int r = ioctl(fd, LQ_OPEN, &b);
        int op = r < 0 ? -errno : r;
        if (op != lastop) {
            printf("ft lqmap: t=%ld old-fd OPEN -> %d%s%s\n", el(), r, r < 0 ? " " : "",
                   r < 0 ? strerror(errno) : "");
            if (r >= 0) {
                void *q2 = mmap(NULL, len, PROT_READ, MAP_SHARED, fd, (off_t)r);
                printf("ft lqmap: t=%ld old-fd mmap queue -> %s\n", el(),
                       q2 == MAP_FAILED ? strerror(errno) : "ok");
                if (q2 != MAP_FAILED)
                    munmap(q2, len);
            }
            lastop = op;
        }
        fflush(stdout);
        usleep(250000);
    }
    printf("ft lqmap: end sigbus=%d\n", (int)sigbus);
    return 0;
}

static int hexval(int c)
{
    return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
}

static int cmd_lqraw(const char *hex, long maplen)
{
    struct lqa a;
    memset(&a, 0, sizeof a);
    size_t n = strlen(hex) / 2;
    if (n > 32)
        n = 32;
    for (size_t i = 0; i < n; i++)
        ((uint8_t *)a.name)[i] = (uint8_t)(hexval(hex[2 * i]) << 4 | hexval(hex[2 * i + 1]));
    int fd = open("/dev/lq", O_RDWR | O_CLOEXEC);
    if (fd < 0) {
        printf("ft lqraw: open /dev/lq: %s\n", strerror(errno));
        return 1;
    }
    int m = ioctl(fd, LQ_OPEN, &a);
    printf("ft lqraw: OPEN -> %d %s e_sz=0x%x e_cnt=0x%x addr=0x%llx\n", m, m < 0 ? strerror(errno) : "",
           a.e_sz, a.e_cnt, (unsigned long long)a.addr);
    if (m >= 0) {
        size_t len = maplen > 0 ? (size_t)maplen
                                : ((size_t)((uint32_t)(a.e_sz * a.e_cnt) + 0x103f) & 0xfffff000u);
        if (!len)
            len = 4096;
        void *q = mmap(NULL, len, PROT_READ, MAP_SHARED, fd, (off_t)m);
        printf("ft lqraw: mmap len=0x%zx -> %s\n", len, q == MAP_FAILED ? strerror(errno) : "MAPPED");
    }
    close(fd);
    return 0;
}

static sigjmp_buf apmap_jb;
static void apmap_bus(int s) { (void)s; siglongjmp(apmap_jb, 1); }

static int cmd_apmap(const char *name, int secs)
{
    struct lqa a;
    memset(&a, 0, sizeof a);
    snprintf(a.name, sizeof a.name, "%s", name);
    int fd = open("/dev/lq", O_RDWR | O_CLOEXEC);
    if (fd < 0) {
        printf("ft apmap: open /dev/lq: %s\n", strerror(errno));
        return 1;
    }
    int m = ioctl(fd, LQ_OPEN, &a);
    if (m < 0) {
        printf("ft apmap: OPEN %s: %s\n", name, strerror(errno));
        close(fd);
        return 1;
    }
    size_t len = (size_t)((uint32_t)(a.e_sz * a.e_cnt) + 0x103f) & 0xfffff000u;
    volatile uint32_t *q = mmap(NULL, len, PROT_READ, MAP_SHARED, fd, (off_t)m);
    close(fd);
    if (q == MAP_FAILED) {
        printf("ft apmap: mmap: %s\n", strerror(errno));
        return 1;
    }
    printf("ft apmap: %s map=%d (AP queue: %s) len=0x%zx word0=0x%x mapped, fd closed\n", name,
           m >> 12, (m >> 12) >= 128 ? "yes" : "no", len, q[0]);
    signal(SIGBUS, apmap_bus);
    uint32_t last = q[0];
    int samples = 0, changes = 0, bus = 0;
    for (long end = now_ms() + secs * 1000L; now_ms() < end; ) {
        usleep(500000);
        if (sigsetjmp(apmap_jb, 1)) {
            bus = 1;
            break;
        }
        uint32_t v = q[0];
        samples++;
        if (v != last) {
            changes++;
            last = v;
        }
    }
    signal(SIGBUS, SIG_DFL);
    int r = munmap((void *)q, len);
    printf("ft apmap: held %d s: %d samples, %d changes, sigbus=%d, last word0=0x%x, munmap=%d\n",
           secs, samples, changes, bus, last, r);
    return 0;
}

/* DESTROY on an endpoint while another process (sharing the open file) is blocked in read()
 * and a third one in poll(): both must return (EPIPE / POLLERR), n times */
static int cmd_destroyrace(int n)
{
    int bad = 0;
    for (int i = 0; i < n; i++) {
        char name[64];
        snprintf(name, sizeof name, "ft-dr-%d-%d", (int)getpid(), i);
        int id = ept_create(name);
        int fd = id < 0 ? id : ept_open(id);
        if (fd < 0) {
            printf("ft destroyrace: endpoint: %s\n", strerror(-fd));
            return 1;
        }
        pid_t r = fork();
        if (r == 0) {
            char b[1200];
            alarm(20);
            ssize_t k = read(fd, b, sizeof b);
            _exit(k < 0 && errno == EPIPE ? 0 : 10 + (k < 0 ? errno % 100 : 99));
        }
        pid_t p = fork();
        if (p == 0) {
            struct pollfd pf = { .fd = fd, .events = POLLIN };
            alarm(20);
            int k = poll(&pf, 1, 20000);
            _exit(k == 1 && (pf.revents & (POLLERR | POLLHUP)) ? 0 : 50);
        }
        usleep(200000 + (i % 5) * 37000);
        int d = ioctl(fd, LR_DESTROY, 0);
        int st1 = 0, st2 = 0;
        waitpid(r, &st1, 0);
        waitpid(p, &st2, 0);
        int ok = d == 0 && WIFEXITED(st1) && WEXITSTATUS(st1) == 0 && WIFEXITED(st2) && WEXITSTATUS(st2) == 0;
        if (!ok) {
            bad++;
            printf("ft destroyrace: iter %d DESTROY=%d reader=%s/%d poller=%s/%d\n", i, d,
                   WIFEXITED(st1) ? "exit" : "signal", WIFEXITED(st1) ? WEXITSTATUS(st1) : WTERMSIG(st1),
                   WIFEXITED(st2) ? "exit" : "signal", WIFEXITED(st2) ? WEXITSTATUS(st2) : WTERMSIG(st2));
        }
        close(fd);
    }
    printf("ft destroyrace: %d iterations, %d bad\n", n, bad);
    return bad != 0;
}

/* an AP endpoint with an exact name that never reads (calls to it time out) */
static int cmd_sink(const char *name, int secs)
{
    int id = ept_create(name);
    int fd = id < 0 ? id : ept_open(id);
    if (fd < 0) {
        printf("ft sink: %s: %s\n", name, strerror(-fd));
        return 1;
    }
    printf("ft sink: %s = literpc%d open\n", name, id);
    fflush(stdout);
    sleep((unsigned)secs);
    ept_destroy(fd);
    return 0;
}

/* create + open (O_NONBLOCK) like abi-tests lr18, every step with its errno and time */
static int cmd_eptstep(const char *name)
{
    struct lr_info in;
    memset(&in, 0, sizeof in);
    snprintf(in.name, sizeof in.name, "%s", name);
    in.src = LR_ANY;
    in.dst = LR_ANY;
    int cfd = open("/dev/literpc_ctrl0", O_RDWR | O_CLOEXEC);
    printf("ft eptstep: +%ld ms open ctrl0 -> %d %s\n", el(), cfd, cfd < 0 ? strerror(errno) : "");
    if (cfd < 0)
        return 1;
    int r = ioctl(cfd, LR_CREATE, &in);
    printf("ft eptstep: +%ld ms CREATE -> %d %s\n", el(), r, r < 0 ? strerror(errno) : "");
    close(cfd);
    if (r < 0)
        return 1;
    int id = -1;
    for (int t = 0; t < 500 && id < 0; t++) {
        DIR *d = opendir(SYSCLS "/literpc_ctrl0");
        struct dirent *de;
        int k;
        while (d && (de = readdir(d))) {
            char p[300], v[160], want[160];
            if (!strncmp(de->d_name, "literpc_ctrl", 12) || sscanf(de->d_name, "literpc%d", &k) != 1)
                continue;
            snprintf(p, sizeof p, SYSCLS "/literpc_ctrl0/%s/ept_name", de->d_name);
            snprintf(want, sizeof want, "%s\n", name);
            if (rdfile(p, v, sizeof v) > 0 && !strcmp(v, want))
                id = k;
        }
        if (d)
            closedir(d);
        if (id < 0)
            usleep(10000);
    }
    printf("ft eptstep: +%ld ms sysfs id %d\n", el(), id);
    if (id < 0)
        return 1;
    char p[64];
    snprintf(p, sizeof p, "/dev/literpc%d", id);
    int w = 0;
    while (access(p, F_OK) && w < 500) {
        usleep(10000);
        w++;
    }
    printf("ft eptstep: +%ld ms %s %s after %d polls\n", el(), p, access(p, F_OK) ? "ABSENT" : "present", w);
    int fd = open(p, O_RDWR | O_CLOEXEC | O_NONBLOCK);
    printf("ft eptstep: +%ld ms open %s -> %d %s\n", el(), p, fd, fd < 0 ? strerror(errno) : "");
    if (fd >= 0) {
        char a[32];
        snprintf(p, sizeof p, SYSCLS "/literpc%d/addr", id);
        printf("ft eptstep: addr %s", rdfile(p, a, sizeof a) > 0 ? a : "?\n");
        ept_destroy(fd);
    }
    return fd < 0;
}

static int cmd_call(uint32_t dst, const char *text, int tmo)
{
    char name[64], rep[1100];
    snprintf(name, sizeof name, "ft-call-%d", (int)getpid());
    int id = ept_create(name);
    int fd = id < 0 ? id : ept_open(id);
    if (fd < 0) {
        printf("ft call: endpoint: %s\n", strerror(-fd));
        return 1;
    }
    int r = lr_call(fd, dst, text, strlen(text), rep, sizeof rep - 1, tmo);
    if (r >= 0)
        rep[r] = 0;
    printf("ft call: dst=0x%x '%s' -> %d %s t=%ld\n", dst, text, r, r < 0 ? strerror(-r) : rep, el());
    ept_destroy(fd);
    return r < 0;
}

int main(int argc, char **argv)
{
    t0 = now_ms();
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc >= 3 && !strcmp(argv[1], "blockread"))
        return cmd_blockread(atoi(argv[2]));
    if (argc >= 3 && !strcmp(argv[1], "nsloop"))
        return cmd_nsloop(atoi(argv[2]), argc > 3 ? argv[3] : "brpc_tracking_svr");
    if (argc >= 3 && !strcmp(argv[1], "lqmap"))
        return cmd_lqmap(atoi(argv[2]));
    if (argc >= 3 && !strcmp(argv[1], "lqraw"))
        return cmd_lqraw(argv[2], argc > 3 ? strtol(argv[3], NULL, 0) : 0);
    if (getenv("FT_PACE_US"))
        pace_us = atoi(getenv("FT_PACE_US"));
    if (argc >= 3 && !strcmp(argv[1], "destroyrace"))
        return cmd_destroyrace(atoi(argv[2]));
    if (argc >= 4 && !strcmp(argv[1], "sink"))
        return cmd_sink(argv[2], atoi(argv[3]));
    if (argc >= 3 && !strcmp(argv[1], "eptstep"))
        return cmd_eptstep(argv[2]);
    if (argc >= 4 && !strcmp(argv[1], "apmap"))
        return cmd_apmap(argv[2], atoi(argv[3]));
    if (argc >= 5 && !strcmp(argv[1], "call"))
        return cmd_call((uint32_t)strtoul(argv[2], NULL, 16), argv[3], atoi(argv[4]));
    fprintf(stderr, "usage: ft blockread S | nsloop S [svc] | lqmap S | lqraw HEX [len] | call DST TEXT MS\n");
    return 2;
}
