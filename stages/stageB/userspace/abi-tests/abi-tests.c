// SPDX-License-Identifier: MIT
/*
 * abi-tests - kernel ABI conformance tests for the LiteRPC character devices
 * (/dev/literpc_ctrlN, /dev/literpcM, /sys/class/literpc) and the LiteQueue device (/dev/lq).
 *
 * One test case per behaviour of docs/p0-dep-literpc-litequeue.md (C) ("LR1".."LR13",
 * "LQ1".."LQ11"), plus the extra behaviours listed in docs/p0-feasibility.md section 8.
 * Expected values are taken from the specification text (reference given per case);
 * values that come from the device model's choices (device-spec.md) are marked "model".
 * The same binary runs on all three P3 configurations: stock kernel + stock modules,
 * stage B kernel + clean-room drivers, stock kernel + clean-room drivers.
 *
 * Talks to the kernel with raw syscalls only (no pico-copro): it is the kernel ABI
 * that is under test. Vivian-side helpers (sim_ctl_svr: echo, produce, create-queue,
 * call, ap-queue, ns-query-raw, lq-reply-len; device-spec.md section 16) are reached over
 * LiteRPC with a minimal client written here.
 *
 * Panic traps (inputs that crash the stock modules, p0-feasibility.md 3.5) only run on the
 * clean-room stack (auto-detected; --traps / --no-traps override).
 *
 * /dev nodes: the P3 initramfs has no devtmpfs; nodes are created and removed asynchronously
 * by the resident 'busybox mdev -d' from uevents (initramfs/init). Before opening a node of a
 * device that was just created (CREATE, PCI rescan, LiteQueue online) the tests wait until the
 * node exists with the major:minor of the device's sysfs 'dev' attribute (wait_devnode, at most
 * 10 s, polled every 10 ms); after the PCI remove, lr16 waits until mdev has removed the old
 * nodes. Without this a test can race mdev: open a missing node (ENOENT) or a stale one
 * (docs/p3-fixes.md, O-1).
 *
 * Output: TAP version 13 on stdout. Result lines "ok N - <id> <title> [<refs>]";
 * "# info:" lines are informational (may differ between configurations), "#   FAIL" lines
 * explain a failed check. Exit status 0 = no "not ok", 1 = failures, 2 = usage.
 *
 *   abi-tests [--wait S] [--only lr|lq|<id>[,<id>..]] [--traps|--no-traps] [--disruptive]
 *             [--exhaustive] [--timeout S] [--stall-ctl PATH] [--lq-state-ctl PATH] [--list]
 *
 * Static build: gcc -static -O2 -o abi-tests abi-tests.c (userspace/build.sh).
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
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/types.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

/* ------------------------------------------------------------------------------------------
 * ABI constants (p0-dep-literpc-litequeue.md sections 2 and 5)
 * ------------------------------------------------------------------------------------------ */
#define LR_CREATE      0x4088b501u    /* _IOW(0xb5, 1, 136), control device */
#define LR_DESTROY     0x0000b502u    /* _IO(0xb5, 2), endpoint device */
#define LR_ADDR_ANY    0xffffffffu
#define LR_HDR         16             /* u32 src, u32 dst, u8 seqno, u8 rsv[7] */
#define LR_MAX_WRITE   1016
#define LQ_CREATE      0x6c01u
#define LQ_OPEN        0x6c02u
#define LQ_DESTROY     0x6c03u
#define LQ_CLOSE       0x6c04u
#define LQ_WAKEUP      0x6c05u
#define LQ_STATE_OFF   0x12345000L
#define ENOTSUPP_K     524            /* kernel-internal ENOTSUPP */
#define SYSCLS         "/sys/class/literpc"

struct lr_info { char name[128]; uint32_t src; uint32_t dst; };
_Static_assert(sizeof(struct lr_info) == 136, "LiteRPC ioctl argument is 136 bytes");
struct lqa { char name[32]; uint32_t e_sz; uint32_t e_cnt; uint64_t addr; };
_Static_assert(sizeof(struct lqa) == 48, "LiteQueue ioctl argument is 48 bytes");

/* ------------------------------------------------------------------------------------------
 * configuration, prerequisites, output
 * ------------------------------------------------------------------------------------------ */
static struct {
    int wait_s, traps, disruptive, exhaustive, case_timeout, list;
    const char *only;
    char stack[16], kernel[128];
    const char *stall_ctl, *lqstate_ctl;
} C = { .wait_s = 30, .traps = -1, .case_timeout = 60 };

static struct {
    int lr, lq, sc, tq;        /* tq: TestQueue in the COPRO table (model, device-spec 13.1) */
    int ctrl;                  /* id of literpc_ctrl<N> for rpmsg_chrdev:A55 */
    uint32_t sc_addr;          /* sim_ctl_svr address (V side) */
    char lr_why[200], lq_why[200], sc_why[200];
} P = { .ctrl = -1 };

static int g_fail;             /* failed checks in the current case (child) */
static int g_res_fd = -1;      /* pipe to the parent: skip reason */
static unsigned g_counter;

#define RES_PASS 0
#define RES_SKIP 77

static void diag(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void diag(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    fputs("# ", stdout);
    vprintf(fmt, ap);
    fputc('\n', stdout);
    va_end(ap);
    fflush(stdout);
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

static void put32(void *p, uint32_t v)
{
    uint8_t *b = p;
    b[0] = (uint8_t)v; b[1] = (uint8_t)(v >> 8); b[2] = (uint8_t)(v >> 16); b[3] = (uint8_t)(v >> 24);
}

/* whole small file into buf (NUL-terminated); bytes read or -errno */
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

static int write_file(const char *path, const char *val)
{
    int fd = open(path, O_WRONLY | O_CLOEXEC);
    if (fd < 0)
        return -errno;
    ssize_t n = write(fd, val, strlen(val));
    int e = errno;
    close(fd);
    return n == (ssize_t)strlen(val) ? 0 : (n < 0 ? -e : -EIO);
}

static int exists(const char *path)
{
    return access(path, F_OK) == 0;
}

/* wait until path exists (present=1) or is gone (present=0); 0 or -ETIMEDOUT */
static int wait_path(const char *path, int present, int timeout_ms)
{
    long t0 = now_ms();
    while (exists(path) != present) {
        if (now_ms() - t0 >= timeout_ms)
            return -ETIMEDOUT;
        msleep(10);
    }
    return 0;
}

/* device number in the sysfs 'dev' attribute of the class device directory sysdir */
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

/* wait until devpath is a character node with the number of sysdir/dev (mdev has caught up
 * with the uevent of that device); 0 or -ETIMEDOUT */
#define DEVNODE_WAIT_MS 10000
static int wait_devnode(const char *devpath, const char *sysdir, int timeout_ms)
{
    long t0 = now_ms();
    for (;;) {
        struct stat st;
        dev_t want;
        if (sys_devt(sysdir, &want) == 0 && stat(devpath, &st) == 0 && S_ISCHR(st.st_mode) && st.st_rdev == want)
            return 0;
        if (now_ms() - t0 >= timeout_ms)
            return -ETIMEDOUT;
        msleep(10);
    }
}

/* number of /dev entries whose name starts with prefix */
static int count_devnodes(const char *prefix)
{
    DIR *d = opendir("/dev");
    if (!d)
        return -errno;
    int n = 0;
    struct dirent *e;
    while ((e = readdir(d)) != NULL)
        n += strncmp(e->d_name, prefix, strlen(prefix)) == 0;
    closedir(d);
    return n;
}

/* wait until no /dev node named prefix* is left (mdev has processed the remove uevents) */
static int wait_no_devnodes(const char *prefix, int timeout_ms)
{
    long t0 = now_ms();
    while (count_devnodes(prefix) != 0) {
        if (now_ms() - t0 >= timeout_ms)
            return -ETIMEDOUT;
        msleep(10);
    }
    return 0;
}

/* ------------------------------------------------------------------------------------------
 * LiteRPC helpers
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

static int lr_ctrl_open(void)
{
    char p[64];
    snprintf(p, sizeof p, "/dev/literpc_ctrl%d", P.ctrl);
    int fd = open(p, O_RDWR | O_CLOEXEC);
    return fd < 0 ? -errno : fd;
}

static int lr_create(const char *name, uint32_t src, uint32_t dst)
{
    struct lr_info in;
    memset(&in, 0, sizeof in);
    strncpy(in.name, name, sizeof in.name - 1);
    in.src = src;
    in.dst = dst;
    int fd = lr_ctrl_open();
    if (fd < 0)
        return fd;
    int r = ioctl(fd, LR_CREATE, &in);
    int e = errno;
    close(fd);
    return r < 0 ? -e : r;
}

static int cmp_int(const void *a, const void *b) { return *(const int *)a - *(const int *)b; }

/* endpoint device ids below literpc_ctrl<P.ctrl> whose ept_name is name (ascending) */
static int lr_ids(const char *name, int *ids, int max)
{
    char dir[96];
    snprintf(dir, sizeof dir, SYSCLS "/literpc_ctrl%d", P.ctrl);
    DIR *d = opendir(dir);
    if (!d)
        return -errno;
    int cnt = 0, id;
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        char p[400], v[160], want[160];
        if (strncmp(e->d_name, "literpc_ctrl", 12) == 0 || sscanf(e->d_name, "literpc%d", &id) != 1)
            continue;
        snprintf(p, sizeof p, "%s/%s/ept_name", dir, e->d_name);
        snprintf(want, sizeof want, "%s\n", name);
        if (read_file(p, v, sizeof v) > 0 && strcmp(v, want) == 0 && cnt < max)
            ids[cnt++] = id;
    }
    closedir(d);
    qsort(ids, (size_t)cnt, sizeof ids[0], cmp_int);
    return cnt;
}

static int lr_attr(int id, const char *attr, char *buf, size_t cap)
{
    char p[128];
    snprintf(p, sizeof p, SYSCLS "/literpc%d/%s", id, attr);
    return read_file(p, buf, cap);
}

/* addr attribute as a number; 0xfffffffe if unreadable */
static uint32_t lr_addr(int id)
{
    char v[32];
    if (lr_attr(id, "addr", v, sizeof v) <= 0)
        return 0xfffffffeu;
    return (uint32_t)strtoul(v, NULL, 10);
}

struct ept { int id; int fd; char name[128]; };

/* ids of the endpoint devices that exist (lr19: locate a new device without reading every
 * ept_name, docs/p2-bringup.md 4.1) */
#define IDMAP_MAX 4096
struct idmap { unsigned char used[IDMAP_MAX]; int max; };

static void idmap_init(struct idmap *m)
{
    char dir[96];
    memset(m, 0, sizeof *m);
    m->max = -1;
    snprintf(dir, sizeof dir, SYSCLS "/literpc_ctrl%d", P.ctrl);
    DIR *d = opendir(dir);
    struct dirent *e;
    int id;
    while (d && (e = readdir(d)) != NULL)
        if (strncmp(e->d_name, "literpc_ctrl", 12) != 0 && sscanf(e->d_name, "literpc%d", &id) == 1 &&
            id >= 0 && id < IDMAP_MAX) {
            m->used[id] = 1;
            if (id > m->max)
                m->max = id;
        }
    if (d)
        closedir(d);
}

/* does endpoint device literpc<id> exist and carry ept_name name? */
static int ept_is(int id, const char *name)
{
    char v[160], want[160];
    snprintf(want, sizeof want, "%s\n", name);
    return id >= 0 && lr_attr(id, "ept_name", v, sizeof v) > 0 && strcmp(v, want) == 0;
}

/* id of the device just created with the unique name: the lowest unused id, then max + 1, then
 * a full scan */
static int idmap_locate(struct idmap *m, const char *name)
{
    int ids[8], lo = 0, id;
    while (lo < IDMAP_MAX && m->used[lo])
        lo++;
    if (ept_is(lo, name))
        id = lo;
    else if (ept_is(m->max + 1, name))
        id = m->max + 1;
    else {
        int n = lr_ids(name, ids, 8);
        if (n < 1)
            return -ENOENT;
        id = ids[n - 1];
    }
    if (id < IDMAP_MAX) {
        m->used[id] = 1;
        if (id > m->max)
            m->max = id;
    }
    return id;
}

/* create an endpoint device with a unique name ("abi-<pid>-<tag>-<n>" unless tag starts
 * with '=' : then tag+1 is the exact name), wait for its /dev node (the number of its sysfs
 * 'dev'); not opened. m: optional id map (lr19) */
static int ept_new_m(struct ept *e, const char *tag, uint32_t src, struct idmap *m)
{
    int ids[8];
    memset(e, 0, sizeof *e);
    e->id = -1;
    e->fd = -1;
    if (tag[0] == '=')
        snprintf(e->name, sizeof e->name, "%s", tag + 1);
    else
        snprintf(e->name, sizeof e->name, "abi-%d-%s-%u", (int)getpid(), tag, g_counter++);
    int r = lr_create(e->name, src, LR_ADDR_ANY);
    if (r < 0)
        return r;
    if (m) {
        if ((e->id = idmap_locate(m, e->name)) < 0)
            return e->id;
    } else {
        int n = lr_ids(e->name, ids, 8);
        if (n < 1)
            return -ENOENT;
        e->id = ids[n - 1];
    }
    char p[64], sd[96];
    snprintf(p, sizeof p, "/dev/literpc%d", e->id);
    snprintf(sd, sizeof sd, SYSCLS "/literpc%d", e->id);
    return wait_devnode(p, sd, DEVNODE_WAIT_MS);
}

static int ept_new(struct ept *e, const char *tag, uint32_t src)
{
    return ept_new_m(e, tag, src, NULL);
}

static int ept_open(struct ept *e, int extra)
{
    char p[64];
    snprintf(p, sizeof p, "/dev/literpc%d", e->id);
    int fd = open(p, O_RDWR | O_CLOEXEC | extra);
    if (fd < 0)
        return -errno;
    if (e->fd < 0)
        e->fd = fd;
    return fd;
}

/* destroy the endpoint device (opens it if needed) */
static void ept_kill(struct ept *e)
{
    if (e->id < 0)
        return;
    if (e->fd < 0)
        ept_open(e, 0);
    if (e->fd >= 0) {
        ioctl(e->fd, LR_DESTROY, 0);
        close(e->fd);
    }
    e->fd = -1;
    e->id = -1;
}

static uint8_t g_seq = 0x40;

static ssize_t lr_write(int fd, uint32_t srcfield, uint32_t dst, uint8_t seq, const void *data, size_t len)
{
    uint8_t buf[LR_HDR + 1100];
    if (len > 1100)
        return -EINVAL;
    memset(buf, 0, LR_HDR);
    put32(buf, srcfield);
    put32(buf + 4, dst);
    buf[8] = seq;
    memcpy(buf + LR_HDR, data, len);
    ssize_t n = write(fd, buf, LR_HDR + len);
    return n < 0 ? -errno : n;
}

static int wait_in(int fd, int timeout_ms)
{
    struct pollfd p = { .fd = fd, .events = POLLIN };
    int r = poll(&p, 1, timeout_ms);
    if (r < 0)
        return -errno;
    if (r == 0)
        return -ETIMEDOUT;
    return (p.revents & POLLIN) ? 0 : -EIO;
}

static ssize_t lr_read(int fd, void *buf, size_t cap, int timeout_ms)
{
    int r = wait_in(fd, timeout_ms);
    if (r < 0)
        return r;
    ssize_t n = read(fd, buf, cap);
    return n < 0 ? -errno : n;
}

/* request/reply: payload of the reply copied to reply (cap bytes); payload length or -errno */
static int lr_call(int fd, uint32_t dst, const void *data, size_t len, void *reply, size_t cap,
                   int timeout_ms)
{
    uint8_t seq = ++g_seq, buf[LR_HDR + 1100];
    ssize_t w = lr_write(fd, 0, dst, seq, data, len);
    if (w < 0)
        return (int)w;
    long t0 = now_ms();
    for (int tries = 0; tries < 5; tries++) {
        long left = timeout_ms - (now_ms() - t0);
        ssize_t n = lr_read(fd, buf, sizeof buf, left > 0 ? (int)left : 0);
        if (n < 0)
            return (int)n;
        if (n < LR_HDR || buf[8] != seq)
            continue;
        size_t pl = (size_t)n - LR_HDR;
        memcpy(reply, buf + LR_HDR, pl < cap ? pl : cap);
        return (int)pl;
    }
    return -EPIPE;
}

static int ns_lookup(int fd, const char *name, uint32_t *addr)
{
    uint8_t r[16];
    int n = lr_call(fd, 0, name, strlen(name) + 1, r, sizeof r, 5000);
    if (n < 0)
        return n;
    if (n != 4)
        return -EPROTO;
    *addr = get32(r);
    return 0;
}

/* sim_ctl_svr client */
struct simctl { struct ept e; };

static int sc_open(struct simctl *s)
{
    int r = ept_new(&s->e, "clt-sim_ctl_svr", LR_ADDR_ANY);
    if (r < 0)
        return r;
    r = ept_open(&s->e, 0);
    return r < 0 ? r : 0;
}

static int sc_cmd(struct simctl *s, const char *cmd, char *reply, size_t cap, int timeout_ms)
{
    int n = lr_call(s->e.fd, P.sc_addr, cmd, strlen(cmd), reply, cap - 1, timeout_ms);
    reply[n > 0 ? ((size_t)n < cap - 1 ? (size_t)n : cap - 1) : 0] = 0;
    return n;
}

static void sc_close(struct simctl *s)
{
    ept_kill(&s->e);
}

/* one sim_ctl command with a temporary client; reply string, or "" on error */
static int simctl1(const char *cmd, char *reply, size_t cap, int timeout_ms)
{
    struct simctl s;
    reply[0] = 0;
    int r = sc_open(&s);
    if (r == 0)
        r = sc_cmd(&s, cmd, reply, cap, timeout_ms);
    sc_close(&s);
    return r;
}

/* ------------------------------------------------------------------------------------------
 * LiteQueue helpers
 * ------------------------------------------------------------------------------------------ */
static int lq_fd(void)
{
    int fd = open("/dev/lq", O_RDWR | O_CLOEXEC);
    return fd < 0 ? -errno : fd;
}

/* ioctl with a 48-byte argument; name copied with up to 32 bytes; returns ioctl() */
static int lq_cmd(int fd, unsigned long cmd, const char *name, struct lqa *a)
{
    struct lqa tmp;
    if (!a)
        a = &tmp;
    memset(a, 0, sizeof *a);
    if (name)
        for (size_t i = 0; i < sizeof a->name && name[i]; i++)
            a->name[i] = name[i];
    return ioctl(fd, cmd, a);
}

/* mmap length the kernel requires for a queue (32-bit arithmetic as in the driver) */
static size_t lq_want(uint32_t e_sz, uint32_t e_cnt)
{
    return (uint32_t)(e_sz * e_cnt + 0x103fu) & 0xfffff000u;
}

static volatile uint32_t *lq_map_state(int fd, int prot)
{
    void *m = mmap(NULL, 4096, prot, MAP_SHARED, fd, LQ_STATE_OFF);
    return m == MAP_FAILED ? NULL : (volatile uint32_t *)m;
}

static int wait_state(volatile uint32_t *st, int idx, uint32_t want, int timeout_ms)
{
    long t0 = now_ms();
    for (;;) {
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
        if (st[idx] == want)
            return 0;
        if (now_ms() - t0 >= timeout_ms)
            return -ETIMEDOUT;
        msleep(10);
    }
}

static int lq_set_state(const char *val)
{
    return C.lqstate_ctl ? write_file(C.lqstate_ctl, val) : -ENOENT;
}

static int ap_stall(int on)
{
    return C.stall_ctl ? write_file(C.stall_ctl, on ? "1" : "0") : -ENOENT;
}

/* ------------------------------------------------------------------------------------------
 * LiteRPC cases
 * ------------------------------------------------------------------------------------------ */
static int t_lr01(void)
{
    struct stat st;
    char p[128], v[128];
    CHECK(stat(SYSCLS, &st) == 0 && S_ISDIR(st.st_mode), "class directory %s missing", SYSCLS);
    if (!P.lr) {
        CHECK(0, "LiteRPC control device: %s", P.lr_why);
        return RES_PASS;
    }
    snprintf(p, sizeof p, SYSCLS "/literpc_ctrl%d/device/name", P.ctrl);
    int n = read_file(p, v, sizeof v);
    CHECK(n > 0 && strcmp(v, "rpmsg_chrdev:A55\n") == 0, "%s = \"%s\", expected \"rpmsg_chrdev:A55\\n\"", p, n > 0 ? esc(v) : "?");
    CHECK(P.ctrl == 0, "control device is literpc_ctrl%d, expected literpc_ctrl0", P.ctrl);
    snprintf(p, sizeof p, SYSCLS "/literpc_ctrl%d/dev", P.ctrl);
    unsigned ma = 0, mi = 0;
    CHECK(read_file(p, v, sizeof v) > 0 && sscanf(v, "%u:%u", &ma, &mi) == 2, "%s unreadable", p);
    snprintf(p, sizeof p, "/dev/literpc_ctrl%d", P.ctrl);
    CHECK(stat(p, &st) == 0 && S_ISCHR(st.st_mode) && major(st.st_rdev) == ma && minor(st.st_rdev) == mi,
          "%s is not the character device %u:%u", p, ma, mi);
    int fd = open(p, O_RDWR | O_CLOEXEC);
    CHECK(fd >= 0, "open %s: %s", p, strerror(errno));
    if (fd >= 0)
        close(fd);
    return RES_PASS;
}

static int t_lr02(void)
{
    int ids[4];
    char v[160];
    int n = lr_ids("svr-FIXED_ADDR_0", ids, 4);
    if (!CHECK(n == 1, "%d endpoint devices named svr-FIXED_ADDR_0, expected 1", n))
        return RES_PASS;
    CHECK(ids[0] == 0, "name service endpoint is literpc%d, expected literpc0 (spec: created first in probe)", ids[0]);
    CHECK(lr_attr(ids[0], "addr", v, sizeof v) > 0 && strcmp(v, "0\n") == 0, "addr = \"%s\", expected \"0\\n\"", esc(v));
    CHECK(lr_attr(ids[0], "ept_name", v, sizeof v) > 0 && strcmp(v, "svr-FIXED_ADDR_0\n") == 0, "ept_name = \"%s\"", esc(v));
    return RES_PASS;
}

static int t_lr03(void)
{
    char name[128], v[200], p[128];
    int ids[4];
    int k = snprintf(name, sizeof name, "abi-%d-lr03-", (int)getpid());
    memset(name + k, 'n', 100 - (size_t)k);       /* 100-character name: longer than 31 */
    name[100] = 0;
    int r = lr_create(name, LR_ADDR_ANY, LR_ADDR_ANY);
    if (!CHECK(r == 0, "CREATE returned %d (%s)", r, strerror(-r)))
        return RES_PASS;
    int n = lr_ids(name, ids, 4);
    if (!CHECK(n == 1, "%d child devices of literpc_ctrl%d with this ept_name, expected 1", n, P.ctrl))
        return RES_PASS;
    struct ept e = { .id = ids[0], .fd = -1 };
    snprintf(p, sizeof p, SYSCLS "/literpc%d", e.id);
    CHECK(exists(p), "%s missing (class view)", p);
    snprintf(p, sizeof p, SYSCLS "/literpc_ctrl%d/literpc%d", P.ctrl, e.id);
    CHECK(exists(p), "%s missing (child of the control device)", p);
    snprintf(v, sizeof v, "%s\n", name);
    char got[200];
    CHECK(lr_attr(e.id, "ept_name", got, sizeof got) > 0 && strcmp(got, v) == 0,
          "ept_name = \"%s\", expected the full 100-character name", esc(got));
    CHECK(lr_attr(e.id, "addr", got, sizeof got) > 0 && strcmp(got, "4294967295\n") == 0,
          "addr before open = \"%s\", expected \"4294967295\\n\"", esc(got));
    char sd[96];
    snprintf(p, sizeof p, "/dev/literpc%d", e.id);
    snprintf(sd, sizeof sd, SYSCLS "/literpc%d", e.id);
    struct stat st;
    CHECK(wait_devnode(p, sd, DEVNODE_WAIT_MS) == 0 && stat(p, &st) == 0 && S_ISCHR(st.st_mode),
          "%s did not appear with the number of %s/dev", p, sd);
    ept_kill(&e);
    return RES_PASS;
}

static int t_lr04(void)
{
    char name[64];
    int ids[4];
    snprintf(name, sizeof name, "abi-%d-lr04-dup", (int)getpid());
    int r1 = lr_create(name, LR_ADDR_ANY, LR_ADDR_ANY), r2 = lr_create(name, LR_ADDR_ANY, LR_ADDR_ANY);
    CHECK(r1 == 0 && r2 == 0, "CREATE twice: %d, %d (no duplicate check expected)", r1, r2);
    int n = lr_ids(name, ids, 4);
    CHECK(n == 2 && ids[0] != ids[1], "%d devices with the same ept_name, expected 2", n);
    for (int i = 0; i < n; i++) {
        struct ept e = { .id = ids[i], .fd = -1 };
        char p[64], sd[96];
        snprintf(p, sizeof p, "/dev/literpc%d", e.id);
        snprintf(sd, sizeof sd, SYSCLS "/literpc%d", e.id);
        wait_devnode(p, sd, DEVNODE_WAIT_MS);
        ept_kill(&e);
    }
    return RES_PASS;
}

static int t_lr05(void)
{
    static const unsigned long bad[] = { 0x4028b501, 0x0000b502, 0x0000b503, 0x4088b502, 0xc088b501, 0 };
    int fd = lr_ctrl_open();
    if (!CHECK(fd >= 0, "open control device: %s", strerror(-fd)))
        return RES_PASS;
    for (unsigned i = 0; i < sizeof bad / sizeof bad[0]; i++) {
        errno = 0;
        int r = ioctl(fd, bad[i], NULL);
        CHECK(r == -1 && errno == EINVAL, "ioctl(ctrl, 0x%lx, NULL) = %d errno %d (%s), expected -1 EINVAL",
              bad[i], r, errno, strerror(errno));
    }
    errno = 0;
    int r = ioctl(fd, LR_CREATE, NULL);
    CHECK(r == -1 && errno == EFAULT, "ioctl(ctrl, CREATE, NULL) = %d errno %d, expected -1 EFAULT", r, errno);
    close(fd);
    return RES_PASS;
}

static int t_lr06(void)
{
    struct ept e;
    int r = ept_new(&e, "lr06", LR_ADDR_ANY);
    if (!CHECK(r == 0, "create: %s", strerror(-r)))
        return RES_PASS;
    r = ept_open(&e, 0);
    CHECK(r >= 0, "open: %s", strerror(-r));
    uint32_t a = lr_addr(e.id);
    CHECK(a >= 0x400 && a <= 0x7ff, "allocated address %u, expected 0x400..0x7ff", a);
    diag("info: lr06 allocated address 0x%x", a);
    ept_kill(&e);
    return RES_PASS;
}

static int t_lr07(void)
{
    struct ept e;
    int r = ept_new(&e, "lr07", LR_ADDR_ANY);
    if (!CHECK(r == 0, "create: %s", strerror(-r)))
        return RES_PASS;
    r = ept_open(&e, 0);
    CHECK(r >= 0, "first open: %s", strerror(-r));
    uint32_t a = lr_addr(e.id);
    char p[64];
    snprintf(p, sizeof p, "/dev/literpc%d", e.id);
    errno = 0;
    int fd2 = open(p, O_RDWR | O_CLOEXEC);
    CHECK(fd2 == -1 && errno == EBUSY, "second open = %d errno %d (%s), expected -1 EBUSY", fd2, errno, strerror(errno));
    if (fd2 >= 0)
        close(fd2);
    CHECK(lr_addr(e.id) == a, "address changed by the failed open");
    ept_kill(&e);
    return RES_PASS;
}

static int t_lr08(void)
{
    struct ept a, b;
    int r = ept_new(&a, "lr08a", 0x3f0);
    int r2 = ept_new(&b, "lr08b", 0x3f0);
    if (!CHECK(r == 0 && r2 == 0, "create: %d %d", r, r2))
        return RES_PASS;
    r = ept_open(&a, 0);
    CHECK(r >= 0 && lr_addr(a.id) == 0x3f0, "fixed src 0x3f0: open %d, addr %u", r, lr_addr(a.id));
    r2 = ept_open(&b, 0);
    CHECK(r2 == -EINVAL, "second endpoint with the same fixed src: open %d (%s), expected -EINVAL", r2, strerror(-r2));
    if (a.fd >= 0) {
        close(a.fd);
        a.fd = -1;
    }
    r2 = ept_open(&b, 0);
    CHECK(r2 >= 0 && lr_addr(b.id) == 0x3f0, "after close of the first: open %d, addr %u", r2, lr_addr(b.id));
    ept_kill(&b);
    ept_kill(&a);
    return RES_PASS;
}

static int t_lr09(void)
{
    struct ept e;
    char v[64], p[64];
    int r = ept_new(&e, "lr09", LR_ADDR_ANY);
    if (!CHECK(r == 0, "create: %s", strerror(-r)))
        return RES_PASS;
    r = ept_open(&e, O_NONBLOCK);
    CHECK(r >= 0, "open: %s", strerror(-r));
    int sent = 0;
    if (P.sc && e.fd >= 0) {
        CHECK(lr_write(e.fd, 0, P.sc_addr, ++g_seq, "echo lr09", 9) == LR_HDR + 9, "write to sim_ctl");
        sent = CHECK(wait_in(e.fd, 3000) == 0, "no reply queued within 3 s");
    } else {
        diag("info: lr09 without sim_ctl: unread-message discard not checked");
    }
    close(e.fd);
    e.fd = -1;
    CHECK(lr_attr(e.id, "addr", v, sizeof v) > 0 && strcmp(v, "4294967295\n") == 0, "addr after close = \"%s\"", esc(v));
    snprintf(p, sizeof p, SYSCLS "/literpc%d", e.id);
    CHECK(exists(p), "endpoint device removed by close (must be kept)");
    snprintf(p, sizeof p, "/dev/literpc%d", e.id);
    CHECK(exists(p), "%s removed by close", p);
    r = ept_open(&e, O_NONBLOCK);
    CHECK(r >= 0, "reopen: %s", strerror(-r));
    uint32_t a = lr_addr(e.id);
    CHECK(a >= 0x400 && a <= 0x7ff, "address after reopen %u", a);
    if (sent && e.fd >= 0) {
        struct pollfd pf = { .fd = e.fd, .events = POLLIN };
        CHECK(poll(&pf, 1, 300) == 0, "message received before close still readable after reopen");
    }
    ept_kill(&e);
    return RES_PASS;
}

static int t_lr10(void)
{
    struct ept e;
    char p[64], buf[64];
    int r = ept_new(&e, "lr10", LR_ADDR_ANY);
    if (!CHECK(r == 0, "create: %s", strerror(-r)))
        return RES_PASS;
    r = ept_open(&e, O_NONBLOCK);
    if (!CHECK(r >= 0, "open: %s", strerror(-r)))
        return RES_PASS;
    static const unsigned long bad[] = { 0x0000b503, 0x4088b501, 0 };
    struct lr_info dummy;
    memset(&dummy, 0, sizeof dummy);
    for (unsigned i = 0; i < 3; i++) {
        errno = 0;
        int x = ioctl(e.fd, bad[i], &dummy);
        CHECK(x == -1 && errno == EINVAL, "ioctl(ept, 0x%lx) = %d errno %d, expected -1 EINVAL", bad[i], x, errno);
    }
    r = ioctl(e.fd, LR_DESTROY, 0);
    CHECK(r == 0, "DESTROY = %d errno %d", r, errno);
    snprintf(p, sizeof p, SYSCLS "/literpc%d", e.id);
    CHECK(!exists(p), "%s still present after DESTROY", p);
    snprintf(p, sizeof p, "/dev/literpc%d", e.id);
    CHECK(wait_path(p, 0, 5000) == 0, "%s still present 5 s after DESTROY", p);
    errno = 0;
    ssize_t n = read(e.fd, buf, sizeof buf);
    CHECK(n == -1 && errno == EPIPE, "read after DESTROY = %zd errno %d, expected -1 EPIPE", n, errno);
    memset(buf, 0, sizeof buf);
    errno = 0;
    n = write(e.fd, buf, 24);
    CHECK(n == -1 && errno == EPIPE, "write after DESTROY = %zd errno %d, expected -1 EPIPE", n, errno);
    struct pollfd pf = { .fd = e.fd, .events = POLLIN };
    int pr = poll(&pf, 1, 0);
    CHECK(pr == 1 && (pf.revents & POLLERR), "poll after DESTROY = %d revents 0x%x, expected POLLERR", pr, pf.revents);
    close(e.fd);
    return RES_PASS;
}

static int t_lr11(void)
{
    struct ept e;
    uint8_t buf[LR_HDR + 1100];
    int r = ept_new(&e, "lr11", LR_ADDR_ANY);
    if (!CHECK(r == 0, "create: %s", strerror(-r)))
        return RES_PASS;
    r = ept_open(&e, O_NONBLOCK);
    if (!CHECK(r >= 0, "open: %s", strerror(-r)))
        return RES_PASS;
    uint32_t own = lr_addr(e.id);
    errno = 0;
    ssize_t n = read(e.fd, buf, sizeof buf);
    CHECK(n == -1 && errno == EAGAIN, "read on empty queue (O_NONBLOCK) = %zd errno %d, expected EAGAIN", n, errno);
    uint8_t s = ++g_seq;
    CHECK(lr_write(e.fd, 0, P.sc_addr, s, "echo 0123456789abcdef", 21) == LR_HDR + 21, "write echo");
    CHECK(wait_in(e.fd, 3000) == 0, "no reply within 3 s");
    n = read(e.fd, buf, 20);
    CHECK(n == 20, "truncating read returned %zd, expected 20", n);
    if (n == 20) {
        CHECK(get32(buf) == P.sc_addr, "header src 0x%x, expected the sim_ctl address 0x%x", get32(buf), P.sc_addr);
        CHECK(get32(buf + 4) == own, "header dst 0x%x, expected own address 0x%x", get32(buf + 4), own);
        CHECK(buf[8] == s, "seqno 0x%02x, expected 0x%02x echoed", buf[8], s);
        int z = 1;
        for (int i = 9; i < 16; i++)
            z &= buf[i] == 0;
        CHECK(z, "reserved frame bytes not zero");
        CHECK(memcmp(buf + 16, "0123", 4) == 0, "payload start \"%.4s\"", (char *)buf + 16);
    }
    errno = 0;
    n = read(e.fd, buf, sizeof buf);
    CHECK(n == -1 && errno == EAGAIN, "rest of a truncated message still readable: %zd errno %d", n, errno);
    CHECK(lr_write(e.fd, 0, P.sc_addr, ++g_seq, "echo A", 6) == LR_HDR + 6, "write echo A");
    CHECK(lr_write(e.fd, 0, P.sc_addr, ++g_seq, "echo BB", 7) == LR_HDR + 7, "write echo BB");
    n = lr_read(e.fd, buf, sizeof buf, 3000);
    CHECK(n == LR_HDR + 1 && buf[16] == 'A', "first read = %zd, expected one message of %d bytes", n, LR_HDR + 1);
    n = lr_read(e.fd, buf, sizeof buf, 3000);
    CHECK(n == LR_HDR + 2 && memcmp(buf + 16, "BB", 2) == 0, "second read = %zd, expected %d", n, LR_HDR + 2);
    ept_kill(&e);
    return RES_PASS;
}

static int t_lr12(void)
{
    struct ept e;
    uint8_t buf[LR_HDR + 1100];
    int r = ept_new(&e, "lr12", LR_ADDR_ANY);
    if (!CHECK(r == 0, "create: %s", strerror(-r)))
        return RES_PASS;
    r = ept_open(&e, O_NONBLOCK);
    if (!CHECK(r >= 0, "open: %s", strerror(-r)))
        return RES_PASS;
    memset(buf, 0, sizeof buf);
    put32(buf + 4, P.sc ? P.sc_addr : 0x410);
    static const size_t badlen[] = { 16, 1017, 1100 };
    for (unsigned i = 0; i < 3; i++) {
        errno = 0;
        ssize_t n = write(e.fd, buf, badlen[i]);
        CHECK(n == -1 && errno == EINVAL, "write of %zu bytes = %zd errno %d, expected -1 EINVAL", badlen[i], n, errno);
    }
    memset(buf + LR_HDR, 0, 8);
    put32(buf + 4, LR_ADDR_ANY);
    errno = 0;
    ssize_t n = write(e.fd, buf, 24);
    CHECK(n == -1 && errno == EINVAL, "write to dst 0xffffffff = %zd errno %d, expected -1 EINVAL", n, errno);
    if (!P.sc) {
        ept_kill(&e);
        diag("info: lr12 without sim_ctl: 17- and 1016-byte writes not checked");
        return RES_PASS;
    }
    /* 17 bytes = 16-byte header + 1 data byte ("e" -> sim_ctl "unknown") */
    put32(buf, 0);
    put32(buf + 4, P.sc_addr);
    buf[8] = ++g_seq;
    buf[16] = 'e';
    n = write(e.fd, buf, 17);
    CHECK(n == 17, "write of 17 bytes = %zd errno %d, expected 17", n, errno);
    if (n == 17)
        CHECK(lr_read(e.fd, buf, sizeof buf, 3000) > LR_HDR, "no reply to the 17-byte write");
    /* 1016 bytes: rpmsg payload 1008 = 8-byte frame header + "echo " + 995 bytes; first 4 bytes ignored */
    memset(buf, 0, LR_HDR);
    put32(buf, 0xdeadbeef);
    put32(buf + 4, P.sc_addr);
    uint8_t s = ++g_seq;
    buf[8] = s;
    memcpy(buf + LR_HDR, "echo ", 5);
    memset(buf + LR_HDR + 5, 'y', LR_MAX_WRITE - LR_HDR - 5);
    n = write(e.fd, buf, LR_MAX_WRITE);
    CHECK(n == LR_MAX_WRITE, "write of 1016 bytes (garbage in the src field) = %zd errno %d", n, errno);
    if (n == LR_MAX_WRITE) {
        n = lr_read(e.fd, buf, sizeof buf, 3000);
        int all = n == LR_HDR + 995 && buf[8] == s;
        for (int i = LR_HDR; all && i < n; i++)
            all = buf[i] == 'y';
        CHECK(all, "reply to the 1008-byte payload: %zd bytes, expected %d bytes of 'y'", n, LR_HDR + 995);
    }
    ept_kill(&e);
    return RES_PASS;
}

static int t_lr13(void)
{
    struct ept e;
    uint8_t buf[LR_HDR + 64];
    int r = ept_new(&e, "lr13", LR_ADDR_ANY);
    if (!CHECK(r == 0, "create: %s", strerror(-r)))
        return RES_PASS;
    r = ept_open(&e, O_NONBLOCK);
    if (!CHECK(r >= 0, "open: %s", strerror(-r)))
        return RES_PASS;
    struct pollfd pf = { .fd = e.fd, .events = POLLIN | POLLRDNORM | POLLOUT };
    int pr = poll(&pf, 1, 0);
    CHECK(pr == 0 && pf.revents == 0, "poll with no message = %d revents 0x%x, expected 0 (never POLLOUT)", pr, pf.revents);
    CHECK(lr_write(e.fd, 0, P.sc_addr, ++g_seq, "echo lr13", 9) == LR_HDR + 9, "write echo");
    pf.revents = 0;
    pr = poll(&pf, 1, 3000);
    CHECK(pr == 1 && pf.revents == (POLLIN | POLLRDNORM), "poll with a message = %d revents 0x%x, expected POLLIN|POLLRDNORM (0x%x)",
          pr, pf.revents, POLLIN | POLLRDNORM);
    CHECK(read(e.fd, buf, sizeof buf) == LR_HDR + 4, "drain");
    ept_kill(&e);
    return RES_PASS;
}

static int t_lr14(void)
{
    struct ept srv, closed;
    uint8_t buf[LR_HDR + 1100];
    char reply[256];
    int r = ept_new(&srv, "=svr-abi_echo", LR_ADDR_ANY);
    if (!CHECK(r == 0, "create svr-abi_echo: %s", strerror(-r)))
        return RES_PASS;
    r = ept_open(&srv, O_NONBLOCK);
    if (!CHECK(r >= 0, "open svr-abi_echo: %s", strerror(-r)))
        return RES_PASS;
    uint32_t own = lr_addr(srv.id);
    int pfd[2];
    if (pipe(pfd) < 0)
        return skip("pipe: %s", strerror(errno));
    pid_t pid = fork();
    if (pid == 0) {                  /* the caller: sim_ctl "call abi_echo ping" */
        close(pfd[0]);
        simctl1("call abi_echo ping", reply, sizeof reply, 6000);
        if (write(pfd[1], reply, strlen(reply) + 1) < 0)
            _exit(1);
        _exit(0);
    }
    close(pfd[1]);
    ssize_t n = lr_read(srv.fd, buf, sizeof buf, 5000);
    if (CHECK(n == LR_HDR + 4, "request at the server = %zd bytes, expected %d (\"ping\")", n, LR_HDR + 4)) {
        uint32_t src = get32(buf);
        CHECK(get32(buf + 4) == own, "request dst 0x%x, expected own 0x%x", get32(buf + 4), own);
        CHECK(memcmp(buf + 16, "ping", 4) == 0, "request payload");
        diag("info: lr14 reverse call from V address 0x%x", src);
        CHECK(lr_write(srv.fd, 0, src, buf[8], "pong:ping", 9) == LR_HDR + 9, "reply write");
    }
    memset(reply, 0, sizeof reply);
    n = read(pfd[0], reply, sizeof reply - 1);
    close(pfd[0]);
    waitpid(pid, NULL, 0);
    CHECK(strcmp(reply, "reply:pong:ping") == 0, "sim_ctl call reply \"%s\", expected \"reply:pong:ping\"", esc(reply));
    /* created but never opened: the AP name service answers 0xffffffff */
    r = ept_new(&closed, "=svr-abi_closed", LR_ADDR_ANY);
    CHECK(r == 0, "create svr-abi_closed: %s", strerror(-r));
    simctl1("call abi_closed x", reply, sizeof reply, 6000);
    CHECK(strcmp(reply, "no-server") == 0, "call to an unopened server: \"%s\", expected \"no-server\"", esc(reply));
    simctl1("call abi_nothere x", reply, sizeof reply, 6000);
    CHECK(strcmp(reply, "no-server") == 0, "call to a missing server: \"%s\", expected \"no-server\"", esc(reply));
    ept_kill(&closed);
    ept_kill(&srv);
    return RES_PASS;
}

static void hexstr(char *o, const void *d, size_t n)
{
    const uint8_t *b = d;
    for (size_t i = 0; i < n; i++)
        sprintf(o + 2 * i, "%02x", b[i]);
    o[2 * n] = 0;
}

static int t_lr15(void)
{
    char cmd[256], reply[128], name[32];
    struct ept srv;
    /* 28 bytes without NUL: stock copro_literpc hits __fortify_panic here */
    memset(name, 'A', 28);
    strcpy(cmd, "ns-query-raw ");
    hexstr(cmd + strlen(cmd), name, 28);
    simctl1(cmd, reply, sizeof reply, 6000);
    CHECK(strcasecmp(reply, "ffffffff") == 0, "28-byte unterminated name: reply \"%s\", expected ffffffff", esc(reply));
    /* 29 bytes including NUL: longer than 28 -> 0xffffffff */
    memset(name, 'B', 28);
    name[28] = 0;
    strcpy(cmd, "ns-query-raw ");
    hexstr(cmd + strlen(cmd), name, 29);
    simctl1(cmd, reply, sizeof reply, 6000);
    CHECK(strcasecmp(reply, "ffffffff") == 0, "29-byte name: reply \"%s\", expected ffffffff", esc(reply));
    /* a valid query still resolves after the malformed ones */
    int r = ept_new(&srv, "=svr-abi_raw", LR_ADDR_ANY);
    if (r == 0 && ept_open(&srv, 0) >= 0) {
        uint32_t a = lr_addr(srv.id);
        uint8_t le[4];
        char h1[16], h2[16];
        put32(le, a);
        hexstr(h1, le, 4);
        snprintf(h2, sizeof h2, "%08x", a);
        strcpy(cmd, "ns-query-raw ");
        hexstr(cmd + strlen(cmd), "abi_raw", 8);
        simctl1(cmd, reply, sizeof reply, 6000);
        CHECK(strcasecmp(reply, h1) == 0 || strcasecmp(reply, h2) == 0,
              "valid query: reply \"%s\", expected the address 0x%x (%s or %s)", esc(reply), a, h1, h2);
    } else {
        CHECK(0, "create/open svr-abi_raw failed");
    }
    ept_kill(&srv);
    return RES_PASS;
}

static int find_ep_bdf(char *bdf, size_t cap)
{
    DIR *d = opendir("/sys/bus/pci/devices");
    if (!d)
        return -errno;
    struct dirent *e;
    int found = -ENOENT;
    while ((e = readdir(d)) != NULL) {
        char p[300], v[32], w[32];
        if (e->d_name[0] == '.')
            continue;
        snprintf(p, sizeof p, "/sys/bus/pci/devices/%s/vendor", e->d_name);
        if (read_file(p, v, sizeof v) <= 0 || strncmp(v, "0x1e93", 6) != 0)
            continue;
        snprintf(p, sizeof p, "/sys/bus/pci/devices/%s/device", e->d_name);
        if (read_file(p, w, sizeof w) > 0 && strncmp(w, "0x100b", 6) == 0) {
            snprintf(bdf, cap, "%.*s", (int)cap - 1, e->d_name);
            found = 0;
            break;
        }
    }
    closedir(d);
    return found;
}

static int t_lr16(void)
{
    char bdf[64], p[160];
    struct ept e;
    if (find_ep_bdf(bdf, sizeof bdf) < 0)
        return skip("endpoint 1e93:100b not found on the PCI bus");
    int r = ept_new(&e, "lr16", LR_ADDR_ANY);
    CHECK(r == 0, "create: %s", strerror(-r));
    snprintf(p, sizeof p, "/sys/bus/pci/devices/%s/remove", bdf);
    if (!CHECK(write_file(p, "1") == 0, "write %s", p))
        return RES_PASS;
    snprintf(p, sizeof p, SYSCLS "/literpc_ctrl%d", P.ctrl);
    CHECK(wait_path(p, 0, 20000) == 0, "%s still present 20 s after PCI remove", p);
    DIR *d = opendir(SYSCLS);
    int left = 0;
    struct dirent *de;
    while (d && (de = readdir(d)) != NULL)
        left += strncmp(de->d_name, "literpc", 7) == 0;
    if (d)
        closedir(d);
    CHECK(left == 0, "%d literpc* devices left after the channel was removed", left);
    /* mdev removes the old nodes asynchronously: none may be left over to be taken for a new
     * device of the same name after the rescan */
    CHECK(wait_no_devnodes("literpc", DEVNODE_WAIT_MS) == 0, "/dev/literpc* still present %d s after the devices were removed",
          DEVNODE_WAIT_MS / 1000);
    CHECK(write_file("/sys/bus/pci/rescan", "1") == 0, "rescan");
    CHECK(wait_path(p, 1, 60000) == 0, "%s not back 60 s after rescan", p);
    char dp[64];
    snprintf(dp, sizeof dp, "/dev/literpc_ctrl%d", P.ctrl);
    CHECK(wait_devnode(dp, p, DEVNODE_WAIT_MS) == 0, "%s not created with the number of %s/dev within %d s", dp, p,
          DEVNODE_WAIT_MS / 1000);
    int ids[4];
    CHECK(lr_ids("svr-FIXED_ADDR_0", ids, 4) == 1 && ids[0] == 0, "name service endpoint not literpc0 after rescan");
    if (e.id != 0)
        CHECK(lr_ids(e.name, ids, 4) == 0, "pre-remove endpoint %s survived", e.name);
    int nns = lr_ids("svr-FIXED_ADDR_0", ids, 4);
    for (int i = 0; i < nns; i++) {
        char np[64], sd[96];
        snprintf(np, sizeof np, "/dev/literpc%d", ids[i]);
        snprintf(sd, sizeof sd, SYSCLS "/literpc%d", ids[i]);
        CHECK(wait_devnode(np, sd, DEVNODE_WAIT_MS) == 0, "%s not created with the number of %s/dev within %d s", np, sd,
              DEVNODE_WAIT_MS / 1000);
    }
    /* the rescan re-creates the LiteQueue misc device too; the following lq cases (lq01 first)
     * use /dev/lq directly, so wait until mdev has re-created it with the new number (same race
     * as above; docs/p3-fixes.md section 7, o1-check) */
    if (P.lq)
        CHECK(wait_devnode("/dev/lq", "/sys/class/misc/lq", DEVNODE_WAIT_MS) == 0,
              "/dev/lq not created with the number of /sys/class/misc/lq/dev within %d s after the rescan",
              DEVNODE_WAIT_MS / 1000);
    return RES_PASS;
}

static int t_lr18(void)
{
    struct ept e, e2;
    uint8_t buf[LR_HDR + 64];
    int r = ept_new(&e, "lr18", LR_ADDR_ANY);
    if (!CHECK(r == 0 && ept_open(&e, O_NONBLOCK) >= 0, "create/open"))
        return RES_PASS;
    r = ap_stall(1);
    if (!CHECK(r == 0, "stall on via %s: %s", C.stall_ctl, strerror(-r)))
        return RES_PASS;
    msleep(50);
    ssize_t n = lr_write(e.fd, 0, P.sc_addr, ++g_seq, "echo lr18", 9);
    CHECK(n == -EBUSY, "write while stalled = %zd (%s), expected -EBUSY", n, strerror((int)-n));
    errno = 0;
    n = read(e.fd, buf, sizeof buf);
    CHECK(n == -1 && errno == EAGAIN, "read while stalled = %zd errno %d, expected EAGAIN (read is not gated)", n, errno);
    r = ept_new(&e2, "lr18b", LR_ADDR_ANY);
    CHECK(r == 0 && ept_open(&e2, 0) >= 0, "create/open while stalled must work");
    r = ap_stall(0);
    CHECK(r == 0, "stall off: %s", strerror(-r));
    msleep(50);
    n = lr_write(e.fd, 0, P.sc_addr, ++g_seq, "echo lr18", 9);
    CHECK(n == LR_HDR + 9, "write after stall off = %zd", n);
    if (n > 0)
        CHECK(lr_read(e.fd, buf, sizeof buf, 3000) == LR_HDR + 4, "reply after stall off");
    ept_kill(&e2);
    ept_kill(&e);
    return RES_PASS;
}

static int t_lr19(void)
{
    static struct ept e[1100];
    static struct idmap m;
    int n = 0, last = 0;
    /* 1024 endpoint fds + stdio + the control fd do not fit the usual soft limit of 1024: raise
     * it (never lower it; an EMFILE would show up below as a create or open failure) */
    struct rlimit rl;
    if (getrlimit(RLIMIT_NOFILE, &rl) == 0 && rl.rlim_cur < 2048) {
        rl.rlim_cur = 2048;
        if (rl.rlim_max < rl.rlim_cur)
            rl.rlim_max = rl.rlim_cur;
        if (setrlimit(RLIMIT_NOFILE, &rl) < 0) { /* EMFILE below */ }
    }
    idmap_init(&m);
    for (; n < 1100; n++) {
        int r = ept_new_m(&e[n], "lr19", LR_ADDR_ANY, &m);
        if (r < 0) {
            CHECK(0, "create #%d: %s", n, strerror(-r));
            break;
        }
        last = ept_open(&e[n], 0);
        if (last < 0)
            break;
    }
    CHECK(last == -ENOMEM, "open #%d returned %d (%s), expected -ENOMEM when 0x400..0x7ff is exhausted", n, last, strerror(-last));
    diag("info: lr19 %d endpoints opened before exhaustion", n);
    for (int i = 0; i <= n && i < 1100; i++)
        ept_kill(&e[i]);
    return RES_PASS;
}

static int t_skip_exports(void)
{
    return skip("kernel-internal ABI (exported literpc_* / lq_* symbols): not observable from user space");
}

/* ------------------------------------------------------------------------------------------
 * LiteQueue cases
 * ------------------------------------------------------------------------------------------ */
static int t_lq01(void)
{
    struct stat st;
    char v[32];
    unsigned ma = 0, mi = 0;
    if (!P.lq) {
        CHECK(0, "LiteQueue device: %s", P.lq_why);
        return RES_PASS;
    }
    CHECK(read_file("/sys/class/misc/lq/dev", v, sizeof v) > 0 && sscanf(v, "%u:%u", &ma, &mi) == 2,
          "/sys/class/misc/lq/dev unreadable");
    CHECK(stat("/dev/lq", &st) == 0 && S_ISCHR(st.st_mode) && major(st.st_rdev) == ma && minor(st.st_rdev) == mi,
          "/dev/lq is not the misc device %u:%u", ma, mi);
    int fd = lq_fd();
    CHECK(fd >= 0, "open: %s", strerror(-fd));
    volatile uint32_t *st0 = fd >= 0 ? lq_map_state(fd, PROT_READ) : NULL;
    uint32_t before[4] = { 0 };
    if (CHECK(st0, "state page mmap: %s", strerror(errno)))
        for (int i = 0; i < 4; i++)
            before[i] = st0[i];
    if (fd >= 0)
        close(fd);
    for (int i = 0; i < 3; i++) {
        fd = lq_fd();
        CHECK(fd >= 0, "re-open #%d: %s", i, strerror(-fd));
        if (fd >= 0)
            close(fd);
    }
    if (st0) {
        CHECK(st0[1] == 1, "state +4 (online) = %u, expected 1", st0[1]);
        for (int i = 0; i < 4; i++)
            CHECK(st0[i] == before[i], "open/close changed state word +0x%x", i * 4);
        munmap((void *)st0, 4096);
    }
    return RES_PASS;
}

static int t_lq02(void)
{
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    errno = 0;
    int r = lq_cmd(fd, LQ_CREATE, "AbiCreate", NULL);
    CHECK(r == -1 && errno == ENOTSUPP_K, "CREATE = %d errno %d, expected -1 errno 524", r, errno);
    close(fd);
    return RES_PASS;
}

static int t_lq03(void)
{
    struct lqa a;
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    int r = lq_cmd(fd, LQ_OPEN, "TestQueue", &a);
    if (CHECK(r >= 0, "OPEN TestQueue = %d errno %d", r, errno)) {
        CHECK((r & 0xfff) == 0 && (r >> 12) < 128, "return 0x%x is not a COPRO map index << 12", r);
        CHECK(r == 0, "TestQueue map index %d, expected 0 (model: pre-created as COPRO entry 0, device-spec 13.1)", r >> 12);
        CHECK(a.e_sz == 0x40 && a.e_cnt == 8, "geometry e_sz=0x%x e_cnt=%u, expected 0x40/8 (model)", a.e_sz, a.e_cnt);
        CHECK((a.addr & 0xfff) == 0 && a.addr >= 0x213c02000ull && a.addr < 0x214000000ull,
              "addr 0x%llx, expected a page-aligned Vivian address in region 19 [0x2_13c0_2000, 0x2_1400_0000)",
              (unsigned long long)a.addr);
        CHECK(strcmp(a.name, "TestQueue") == 0, "name written back as \"%s\"", esc(a.name));
        CHECK(lq_cmd(fd, LQ_CLOSE, "TestQueue", NULL) == 0, "CLOSE");
    }
    close(fd);
    return RES_PASS;
}

static int t_lq04(void)
{
    struct lqa a;
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    memset(&a, 0xa5, sizeof a);
    memset(a.name, 0, sizeof a.name);
    strcpy(a.name, "NoSuchQueue");
    errno = 0;
    int r = ioctl(fd, LQ_OPEN, &a);
    CHECK(r == -1 && errno == EPERM, "OPEN NoSuchQueue = %d errno %d, expected -1 EPERM", r, errno);
    CHECK(a.e_sz == 0xa5a5a5a5u && a.e_cnt == 0xa5a5a5a5u && a.addr == 0xa5a5a5a5a5a5a5a5ull,
          "argument modified by a failed OPEN");
    close(fd);
    return RES_PASS;
}

static int t_lq05(void)
{
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    if (P.tq) {
        int r1 = lq_cmd(fd, LQ_OPEN, "TestQueue", NULL), r2 = lq_cmd(fd, LQ_OPEN, "TestQueue", NULL);
        CHECK(r1 >= 0 && r2 == r1, "OPEN twice = %d, %d (in-use bit is not exclusive)", r1, r2);
        int c1 = lq_cmd(fd, LQ_CLOSE, "TestQueue", NULL), c2 = lq_cmd(fd, LQ_CLOSE, "TestQueue", NULL);
        CHECK(c1 == 0 && c2 == 0, "CLOSE twice = %d, %d, expected 0, 0", c1, c2);
    } else {
        diag("info: lq05 without TestQueue: repeated OPEN/CLOSE of a hit not checked");
    }
    errno = 0;
    int r = lq_cmd(fd, LQ_CLOSE, "NoSuchQueue", NULL);
    CHECK(r == -1 && errno == EINVAL, "CLOSE NoSuchQueue = %d errno %d, expected -1 EINVAL", r, errno);
    close(fd);
    return RES_PASS;
}

static int t_lq06(void)
{
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    int r1 = lq_cmd(fd, LQ_WAKEUP, "TestQueue", NULL), r2 = lq_cmd(fd, LQ_WAKEUP, "NoSuchQueue", NULL);
    CHECK(r1 == 0 && r2 == 0, "WAKEUP = %d (TestQueue), %d (NoSuchQueue), expected 0, 0", r1, r2);
    close(fd);
    return RES_PASS;
}

static int t_lq07(void)
{
    static const unsigned long bad[] = { 0x6c00, 0x6c06, 0x6cff, 0xc0306c02, 0x4088b501 };
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    for (unsigned i = 0; i < sizeof bad / sizeof bad[0]; i++) {
        errno = 0;
        int r = lq_cmd(fd, bad[i], "TestQueue", NULL);
        CHECK(r == -1 && errno == EINVAL, "ioctl 0x%lx = %d errno %d, expected -1 EINVAL", bad[i], r, errno);
    }
    close(fd);
    return RES_PASS;
}

static int t_lq08(void)
{
    static const unsigned long cmds[] = { LQ_CREATE, LQ_OPEN, LQ_DESTROY, LQ_CLOSE, LQ_WAKEUP, 0x6c06 };
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    uint8_t *m = mmap(NULL, 8192, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (m == MAP_FAILED || mprotect(m + 4096, 4096, PROT_NONE) < 0)
        return skip("guard page setup: %s", strerror(errno));
    char *arg = (char *)m + 4096 - 32;              /* name readable, bytes 32..47 not */
    memset(arg, 0, 32);
    strcpy(arg, "TestQueue");
    for (unsigned i = 0; i < sizeof cmds / sizeof cmds[0]; i++) {
        errno = 0;
        int r = ioctl(fd, cmds[i], arg);
        CHECK(r == -1 && errno == EFAULT, "ioctl 0x%lx with only 32 readable bytes = %d errno %d, expected -1 EFAULT "
              "(all commands copy 48 bytes first)", cmds[i], r, errno);
    }
    munmap(m, 8192);
    close(fd);
    return RES_PASS;
}

static int t_lq09(void)
{
    static const char q31[] = "AbiQueueNameWith31Characters_01";   /* 31 characters */
    char reply[64], cmd[96];
    struct lqa a;
    _Static_assert(sizeof q31 == 32, "31-character name");
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    snprintf(cmd, sizeof cmd, "create-queue %s 64 4", q31);
    simctl1(cmd, reply, sizeof reply, 3000);
    CHECK(strcmp(reply, "ok") == 0, "sim_ctl %s: \"%s\"", cmd, esc(reply));
    memset(&a, 0, sizeof a);
    memcpy(a.name, q31, 31);
    a.name[31] = 'Z';                                  /* no NUL in 32 bytes: the kernel forces name[31] = 0 */
    int r = ioctl(fd, LQ_OPEN, &a);
    CHECK(r >= 0, "OPEN with 32 non-NUL bytes = %d errno %d, expected the 31-character queue", r, errno);
    memset(&a, 0, sizeof a);
    memcpy(a.name, "TestQueue\0garbage-after-nul", 27);
    int t = lq_cmd(fd, LQ_OPEN, "TestQueue", NULL);
    r = ioctl(fd, LQ_OPEN, &a);
    CHECK(r == t && r >= 0, "OPEN \"TestQueue\\0garbage\" = %d, expected %d (compare stops at NUL)", r, t);
    errno = 0;
    r = lq_cmd(fd, LQ_OPEN, "TestQueueX", NULL);
    CHECK(r == -1 && errno == EPERM, "OPEN TestQueueX = %d errno %d, expected -1 EPERM", r, errno);
    close(fd);
    return RES_PASS;
}

static int t_lq10(void)
{
    struct lqa a;
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    int r = lq_cmd(fd, LQ_OPEN, "", &a);
    if (CHECK(r >= 0 && (r & 0xfff) == 0, "OPEN \"\" = %d errno %d, expected a hit on the first all-zero entry", r, errno)) {
        CHECK(a.e_sz == 0 && a.e_cnt == 0 && a.addr == 0, "empty entry fields %u/%u/0x%llx", a.e_sz, a.e_cnt,
              (unsigned long long)a.addr);
        if (P.sc)        /* full device model: it answers 0x22231308, so the AP table exists */
            CHECK((r >> 12) == 128, "map index %d, expected 128: AP table searched first, empty by default "
                  "(model replies to 0x22231308, device-spec 13.3)", r >> 12);
        else
            diag("info: lq10 without the model services: map index %d (128 = AP table present)", r >> 12);
    }
    r = lq_cmd(fd, LQ_CLOSE, "", NULL);
    CHECK(r == 0, "CLOSE \"\" = %d errno %d, expected 0", r, errno);
    close(fd);
    return RES_PASS;
}

static int t_lq11(void)
{
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    volatile uint32_t *a = lq_map_state(fd, PROT_READ | PROT_WRITE), *b = lq_map_state(fd, PROT_READ);
    if (!CHECK(a && b, "mmap(4096, offset 0x12345000): %s", strerror(errno)))
        return RES_PASS;
    CHECK(a[0] == 0 && a[1] == 1 && a[2] == 0, "state words suspended=%u online=%u pcie_stall=%u, expected 0/1/0",
          a[0], a[1], a[2]);
    a[4] = 0x5a5a5a5au;                                /* +0x10: unused by the kernel */
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    CHECK(b[4] == 0x5a5a5a5au, "second mapping does not see the write: not the same page");
    a[4] = 0;
    munmap((void *)a, 4096);
    munmap((void *)b, 4096);
    close(fd);
    return RES_PASS;
}

static int t_lq12(void)
{
    struct lqa a;
    char reply[64];
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    if (!P.tq && !P.sc) {
        close(fd);
        return skip("prereq: neither TestQueue nor sim_ctl (create-queue) available");
    }
    int r = P.tq ? lq_cmd(fd, LQ_OPEN, "TestQueue", &a) : -1;
    if (P.tq && CHECK(r >= 0, "OPEN TestQueue = %d errno %d", r, errno)) {
        size_t want = lq_want(a.e_sz, a.e_cnt);
        void *m = mmap(NULL, want, PROT_READ, MAP_SHARED, fd, r);
        CHECK(m != MAP_FAILED, "mmap(%zu) = %s, expected success", want, strerror(errno));
        if (m != MAP_FAILED)
            munmap(m, want);
        errno = 0;
        m = mmap(NULL, want + 4096, PROT_READ, MAP_SHARED, fd, r);
        CHECK(m == MAP_FAILED && errno == EINVAL, "mmap(%zu) = %s, expected EINVAL", want + 4096, strerror(errno));
        if (m != MAP_FAILED)
            munmap(m, want + 4096);
    }
    if (!P.sc) {
        diag("info: lq12 without sim_ctl: multi-page queue not checked");
        close(fd);
        return RES_PASS;
    }
    simctl1("create-queue AbiBigQ 256 32", reply, sizeof reply, 3000);
    CHECK(strcmp(reply, "ok") == 0, "sim_ctl create-queue AbiBigQ 256 32: \"%s\"", esc(reply));
    r = lq_cmd(fd, LQ_OPEN, "AbiBigQ", &a);
    if (CHECK(r >= 0 && a.e_sz == 256 && a.e_cnt == 32, "OPEN AbiBigQ = %d (%u/%u)", r, a.e_sz, a.e_cnt)) {
        static const size_t len[] = { 12288, 8192, 16384 };
        for (int i = 0; i < 3; i++) {
            errno = 0;
            void *m = mmap(NULL, len[i], PROT_READ, MAP_SHARED, fd, r);
            if (i == 0)
                CHECK(m != MAP_FAILED, "mmap(12288) = %s, expected success (round_up(256*32+0x40, 4096))", strerror(errno));
            else
                CHECK(m == MAP_FAILED && errno == EINVAL, "mmap(%zu) = %s, expected EINVAL", len[i], strerror(errno));
            if (m != MAP_FAILED)
                munmap(m, len[i]);
        }
    }
    close(fd);
    return RES_PASS;
}

static int t_lq13(void)
{
    static const long offs[] = { 256L << 12, 0x12344000L, 0x12346000L };
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    for (int i = 0; i < 3; i++) {
        errno = 0;
        void *m = mmap(NULL, 4096, PROT_READ, MAP_SHARED, fd, offs[i]);
        CHECK(m == MAP_FAILED && errno == EINVAL, "mmap at offset 0x%lx = %s, expected EINVAL", offs[i], strerror(errno));
        if (m != MAP_FAILED)
            munmap(m, 4096);
    }
    close(fd);
    return RES_PASS;
}

/* aligned 32-bit reads only: COPRO queues are mapped as device memory */
static uint8_t byte_at(volatile const uint32_t *base, size_t off)
{
    return (uint8_t)(base[off / 4] >> (8 * (off % 4)));
}

static int t_lq14(void)
{
    struct lqa a;
    char reply[64];
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    int r = lq_cmd(fd, LQ_OPEN, "TestQueue", &a);
    if (!CHECK(r >= 0 && a.e_cnt > 0 && a.e_sz >= 0x14, "OPEN TestQueue = %d", r))
        return RES_PASS;
    size_t want = lq_want(a.e_sz, a.e_cnt);
    volatile uint32_t *m = mmap(NULL, want, PROT_READ, MAP_SHARED, fd, r);
    if (!CHECK(m != MAP_FAILED, "mmap: %s", strerror(errno)))
        return RES_PASS;
    uint32_t wr0 = m[0];
    CHECK(wr0 < a.e_cnt, "wr_idx %u >= e_cnt %u", wr0, a.e_cnt);
    simctl1("produce TestQueue 1", reply, sizeof reply, 3000);
    CHECK(strcmp(reply, "ok 1") == 0, "sim_ctl produce TestQueue 1: \"%s\"", esc(reply));
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    uint32_t wr1 = m[0];
    CHECK(wr1 == (wr0 + 1) % a.e_cnt, "wr_idx %u -> %u, expected +1 mod e_cnt", wr0, wr1);
    size_t slot = 0x40 + (size_t)(wr0 % a.e_cnt) * a.e_sz;
    uint32_t seq = m[(slot + 0x10) / 4];
    int okp = 1;
    for (size_t i = 0; i < a.e_sz; i++) {
        if (i >= 0x10 && i < 0x14)
            continue;
        okp &= byte_at(m, slot + i) == (uint8_t)((seq * 7 + i) & 0xff);
    }
    CHECK(okp, "element at slot %u does not hold the produce pattern (seq %u)", wr0, seq);
    diag("info: lq14 wr_idx %u -> %u, seq %u", wr0, wr1, seq);
    munmap((void *)m, want);
    close(fd);
    return RES_PASS;
}

static int t_lq15(void)
{
    char reply[64];
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    simctl1("create-queue AbiDestroyQ 64 4", reply, sizeof reply, 3000);
    CHECK(strcmp(reply, "ok") == 0, "sim_ctl create-queue AbiDestroyQ: \"%s\"", esc(reply));
    int r = lq_cmd(fd, LQ_OPEN, "AbiDestroyQ", NULL);
    CHECK(r >= 0, "OPEN AbiDestroyQ = %d errno %d", r, errno);
    r = lq_cmd(fd, LQ_DESTROY, "AbiDestroyQ", NULL);
    CHECK(r == 0, "DESTROY = %d errno %d, expected 0", r, errno);
    errno = 0;
    r = lq_cmd(fd, LQ_OPEN, "AbiDestroyQ", NULL);
    CHECK(r == -1 && errno == EPERM, "OPEN after DESTROY = %d errno %d, expected -1 EPERM (entry cleared)", r, errno);
    errno = 0;
    r = lq_cmd(fd, LQ_DESTROY, "AbiDestroyQ", NULL);
    CHECK(r == -1 && errno == EINVAL, "second DESTROY = %d errno %d, expected -1 EINVAL", r, errno);
    close(fd);
    return RES_PASS;
}

static int t_lq16(void)
{
    char reply[64];
    struct lqa a;
    simctl1("ap-queue AbiApQ 64 8", reply, sizeof reply, 5000);
    if (strcmp(reply, "ok") != 0)
        return skip("sim_ctl ap-queue AbiApQ 64 8 replied \"%s\" (no AP instance or hook missing)", esc(reply));
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    int r = lq_cmd(fd, LQ_OPEN, "AbiApQ", &a);
    if (CHECK(r >= 0 && (r >> 12) >= 128 && (r >> 12) < 256 && (r & 0xfff) == 0, "OPEN AbiApQ = %d, expected (128 + i) << 12", r)) {
        CHECK(a.e_sz == 64 && a.e_cnt == 8, "geometry %u/%u", a.e_sz, a.e_cnt);
        CHECK(a.addr != 0 && (a.addr & 0xfff) == 0, "addr 0x%llx: expected a page-aligned AP DMA address", (unsigned long long)a.addr);
        size_t want = lq_want(a.e_sz, a.e_cnt);
        volatile uint32_t *m = mmap(NULL, want, PROT_READ, MAP_SHARED, fd, r);
        if (CHECK(m != MAP_FAILED, "mmap AP queue: %s", strerror(errno))) {
            CHECK(m[0] < a.e_cnt, "wr_idx %u", m[0]);
            munmap((void *)m, want);
        }
    }
    simctl1("create-queue AbiApQ 64 8", reply, sizeof reply, 3000);
    CHECK(strcmp(reply, "ok") == 0, "sim_ctl create-queue AbiApQ (same name in the COPRO table): \"%s\"", esc(reply));
    int r2 = lq_cmd(fd, LQ_OPEN, "AbiApQ", NULL);
    CHECK(r2 == r, "OPEN AbiApQ with a COPRO entry of the same name = %d, expected %d (AP table first)", r2, r);
    close(fd);
    return RES_PASS;
}

static int t_lq17(void)
{
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    volatile uint32_t *st = lq_map_state(fd, PROT_READ | PROT_WRITE);
    if (!CHECK(st, "state mmap: %s", strerror(errno)))
        return RES_PASS;
    int r = lq_set_state("offline");
    if (!CHECK(r == 0, "write offline to %s: %s", C.lqstate_ctl, strerror(-r)))
        return RES_PASS;
    CHECK(wait_state(st, 1, 0, 10000) == 0, "state +4 still %u 10 s after offline", st[1]);
    CHECK(wait_path("/dev/lq", 0, 10000) == 0, "/dev/lq still present 10 s after offline");
    errno = 0;
    r = lq_cmd(fd, LQ_OPEN, "TestQueue", NULL);
    CHECK(r == -1, "OPEN on an old fd while offline = %d errno %d, expected -1", r, errno);
    errno = 0;
    void *m = mmap(NULL, 4096, PROT_READ, MAP_SHARED, fd, 0);
    CHECK(m == MAP_FAILED && errno == EINVAL, "queue mmap while offline = %s, expected EINVAL", strerror(errno));
    if (m != MAP_FAILED)
        munmap(m, 4096);
    st[3] = 7;                                         /* user_count: cleared when going online */
    r = lq_set_state("online");
    CHECK(r == 0, "write online: %s", strerror(-r));
    /* going online re-creates the AP instance: up to 51 x 1.5 s if Vivian does not answer */
    long t0 = now_ms();
    CHECK(wait_devnode("/dev/lq", "/sys/class/misc/lq", 90000) == 0, "/dev/lq not back 90 s after online");
    CHECK(wait_state(st, 1, 1, 10000) == 0, "state +4 = %u after online", st[1]);
    diag("info: lq17 online again after %ld ms", now_ms() - t0);
    CHECK(st[0] == 0 && st[2] == 0 && st[3] == 0, "state after online %u/%u/%u/%u, expected {0,1,0,0}", st[0], st[1], st[2], st[3]);
    errno = 0;
    r = lq_cmd(fd, LQ_OPEN, P.tq ? "TestQueue" : "NoSuchQueue", NULL);
    if (P.tq)
        CHECK(r >= 0, "OPEN TestQueue on the old fd after online = %d errno %d", r, errno);
    else          /* the ioctl path of the old fd works again: a plain miss, not an error */
        CHECK(r == -1 && errno == EPERM, "OPEN NoSuchQueue on the old fd after online = %d errno %d, expected -1 EPERM", r, errno);
    munmap((void *)st, 4096);
    close(fd);
    return RES_PASS;
}

static int t_lq18(void)
{
    static const unsigned long cmds[] = { LQ_CREATE, LQ_OPEN, LQ_DESTROY, LQ_CLOSE, LQ_WAKEUP, 0x6c06 };
    int fd = lq_fd();
    if (!CHECK(fd >= 0, "open: %s", strerror(-fd)))
        return RES_PASS;
    volatile uint32_t *st = lq_map_state(fd, PROT_READ);
    int q = P.tq ? lq_cmd(fd, LQ_OPEN, "TestQueue", NULL) : -1;
    if (P.tq)
        CHECK(q >= 0, "OPEN TestQueue before the stall = %d", q);
    else
        diag("info: lq18 without TestQueue: queue mmap under stall not checked");
    int r = ap_stall(1);
    if (!CHECK(r == 0, "stall on via %s: %s", C.stall_ctl, strerror(-r)))
        return RES_PASS;
    if (st)
        CHECK(wait_state(st, 2, 1, 10000) == 0, "state +8 (pcie_stall) = %u 10 s after stall on", st[2]);
    for (unsigned i = 0; i < sizeof cmds / sizeof cmds[0]; i++) {
        errno = 0;
        int x = lq_cmd(fd, cmds[i], "NoSuchQueue", NULL);   /* name irrelevant: the stall check comes first */
        CHECK(x == -1 && errno == EBUSY, "ioctl 0x%lx while stalled = %d errno %d, expected -1 EBUSY", cmds[i], x, errno);
    }
    if (q >= 0) {
        errno = 0;
        void *m = mmap(NULL, 4096, PROT_READ, MAP_SHARED, fd, q);
        CHECK(m == MAP_FAILED && errno == EBUSY, "queue mmap while stalled = %s, expected EBUSY", strerror(errno));
        if (m != MAP_FAILED)
            munmap(m, 4096);
    }
    r = ap_stall(0);
    CHECK(r == 0, "stall off: %s", strerror(-r));
    if (st)
        CHECK(wait_state(st, 2, 0, 10000) == 0, "state +8 = %u 10 s after stall off", st[2]);
    r = lq_cmd(fd, LQ_OPEN, "TestQueue", NULL);
    CHECK(r == q, "OPEN after stall off = %d, expected %d", r, q);
    close(fd);
    return RES_PASS;
}

static int t_lq20(void)
{
    char reply[64];
    simctl1("lq-reply-len 29", reply, sizeof reply, 3000);
    if (strcmp(reply, "ok") != 0)
        return skip("sim_ctl lq-reply-len 29 replied \"%s\"", esc(reply));
    int fd = lq_fd();
    volatile uint32_t *st = fd >= 0 ? lq_map_state(fd, PROT_READ) : NULL;
    if (!CHECK(st, "state mapping"))
        return RES_PASS;
    int r = lq_set_state("offline");
    CHECK(r == 0, "offline: %s", strerror(-r));
    CHECK(wait_state(st, 1, 0, 10000) == 0, "offline not reached");
    r = lq_set_state("online");                    /* AP instance re-created: first reply is 29 bytes */
    CHECK(r == 0, "online: %s", strerror(-r));
    CHECK(wait_state(st, 1, 1, 30000) == 0, "not online 30 s after the 29-byte reply");
    CHECK(wait_devnode("/dev/lq", "/sys/class/misc/lq", DEVNODE_WAIT_MS) == 0, "/dev/lq missing");
    simctl1("ap-queue AbiTrapQ 64 8", reply, sizeof reply, 5000);
    CHECK(strcmp(reply, "ok") == 0, "ap-queue after the oversized reply: \"%s\" (AP instance expected from the retry)", esc(reply));
    int q = lq_cmd(fd, LQ_OPEN, "AbiTrapQ", NULL);
    CHECK(q >= (128 << 12), "OPEN AbiTrapQ = %d, expected an AP-table index", q);
    close(fd);
    return RES_PASS;
}

/* ------------------------------------------------------------------------------------------
 * registry and runner
 * ------------------------------------------------------------------------------------------ */
#define F_LR      0x001     /* needs the LiteRPC control device */
#define F_LQ      0x002     /* needs /dev/lq online */
#define F_SC      0x004     /* needs sim_ctl_svr */
#define F_TRAP    0x008     /* panics the stock modules: clean-room stack only */
#define F_DISRUPT 0x010     /* PCI remove/rescan: --disruptive */
#define F_STALL   0x020     /* needs the AP stall control */
#define F_LQSTATE 0x040     /* needs the LiteQueue online/offline control */
#define F_EXHAUST 0x080     /* slow: --exhaustive */
#define F_FIRST   0x100     /* reports the missing prerequisite itself */
#define F_SLOW    0x200     /* may legitimately take minutes: 3 x --timeout */
#define F_TQ      0x400     /* needs the model's pre-created TestQueue (device-spec 13.1) */

struct tcase { const char *id, *title, *ref; unsigned flags; int (*fn)(void); };

static const struct tcase cases[] = {
    { "lr01", "control device, class, device/name", "LR1", F_LR | F_FIRST, t_lr01 },
    { "lr02", "literpc0 is the AP name service svr-FIXED_ADDR_0 at address 0", "LR11 PartI-1", F_LR, t_lr02 },
    { "lr03", "CREATE: child device, full ept_name, addr 4294967295 before open", "LR2 LR3", F_LR, t_lr03 },
    { "lr04", "CREATE does not check for duplicate names", "LR2", F_LR, t_lr04 },
    { "lr05", "control device: unknown ioctl -EINVAL, bad pointer -EFAULT", "LR2 PartI-2", F_LR, t_lr05 },
    { "lr06", "open allocates an address in 0x400..0x7ff", "LR4", F_LR, t_lr06 },
    { "lr07", "second open -EBUSY", "LR4", F_LR, t_lr07 },
    { "lr08", "fixed src; address conflict -EINVAL", "LR4", F_LR, t_lr08 },
    { "lr09", "close keeps the device, resets addr, drops unread messages; reopen works", "LR5 LR3", F_LR, t_lr09 },
    { "lr10", "endpoint ioctl: unknown -EINVAL; DESTROY removes the device, then EPIPE/POLLERR", "LR6", F_LR, t_lr10 },
    { "lr11", "read: one message, src/dst header, truncation drops the rest, EAGAIN", "LR7", F_LR | F_SC, t_lr11 },
    { "lr12", "write: 17..1016 bytes, src ignored, dst 0xffffffff -EINVAL, 1008-byte payload", "LR8 LR10", F_LR, t_lr12 },
    { "lr13", "poll: POLLIN|POLLRDNORM, never POLLOUT", "LR9", F_LR | F_SC, t_lr13 },
    { "lr14", "AP name service resolves opened svr-<name> endpoints for Vivian", "LR11", F_LR | F_SC, t_lr14 },
    { "lr15", "AP name service: unterminated / 29-byte names answer 0xffffffff", "LR11 trap", F_LR | F_SC | F_TRAP, t_lr15 },
    { "lr16", "channel removal destroys all endpoint devices (PCI remove/rescan)", "LR12", F_LR | F_DISRUPT, t_lr16 },
    { "lr17", "exported literpc_* kernel API", "LR13", 0, t_skip_exports },
    { "lr18", "write while stalled -EBUSY; read/open not gated", "LR8 PartI-4", F_LR | F_SC | F_STALL, t_lr18 },
    { "lr19", "address pool exhaustion -ENOMEM", "LR4", F_LR | F_EXHAUST, t_lr19 },
    { "lq01", "/dev/lq: misc device present while online, open/close without side effects", "LQ1", F_LQ | F_FIRST, t_lq01 },
    { "lq02", "CREATE (0x6c01) -> errno 524", "LQ2", F_LQ, t_lq02 },
    { "lq03", "OPEN hit: map index << 12, e_sz/e_cnt/addr written back", "LQ2 LQ4 LQ7", F_LQ | F_TQ, t_lq03 },
    { "lq04", "OPEN miss: -1 EPERM, argument untouched", "LQ2", F_LQ, t_lq04 },
    { "lq05", "CLOSE: 0 (repeatable), miss -EINVAL; OPEN not exclusive", "LQ2", F_LQ, t_lq05 },
    { "lq06", "WAKEUP (0x6c05) returns 0", "LQ2", F_LQ, t_lq06 },
    { "lq07", "unknown ioctl -EINVAL", "LQ2", F_LQ, t_lq07 },
    { "lq08", "every command copies 48 bytes first (-EFAULT)", "LQ2", F_LQ, t_lq08 },
    { "lq09", "name[31] forced to NUL, 32-byte compare", "LQ2 LQ3", F_LQ | F_SC | F_TQ, t_lq09 },
    { "lq10", "empty name hits the first all-zero entry", "LQ3 PartIII-9", F_LQ, t_lq10 },
    { "lq11", "state page: mmap offset 0x12345000, 1 shared page, words 0/1/0", "LQ5 LQ6", F_LQ, t_lq11 },
    { "lq12", "queue mmap length must equal round_up(e_sz*e_cnt+0x40, 4096)", "LQ5", F_LQ, t_lq12 },
    { "lq13", "mmap at an invalid page offset -EINVAL", "LQ5 PartII-7", F_LQ, t_lq13 },
    { "lq14", "queue memory: +0 wr_idx, elements from +0x40", "LQ9", F_LQ | F_SC | F_TQ, t_lq14 },
    { "lq15", "DESTROY (0x6c03) clears the table entry; miss -EINVAL", "LQ2", F_LQ | F_SC, t_lq15 },
    { "lq16", "AP queue: index 128+i, AP table searched before the COPRO table", "LQ3 LQ4 LQ8", F_LQ | F_SC, t_lq16 },
    { "lq17", "offline/online: /dev/lq removed and back, state +4, user_count cleared", "LQ10 LQ1 LQ6", F_LQ | F_LQSTATE | F_SLOW, t_lq17 },
    { "lq18", "stall: every ioctl and queue mmap -EBUSY, state +8", "LQ2 LQ5 LQ6", F_LQ | F_STALL, t_lq18 },
    { "lq19", "exported lq_* kernel API", "LQ11", 0, t_skip_exports },
    { "lq20", "29-byte AP-instance reply rejected without a crash", "LQ8 trap", F_LQ | F_SC | F_LQSTATE | F_TRAP, t_lq20 },
};
#define NCASES (int)(sizeof cases / sizeof cases[0])

static int selected(const struct tcase *t)
{
    if (!C.only)
        return 1;
    if (!strcmp(C.only, "lr") || !strcmp(C.only, "lq"))
        return !strncmp(t->id, C.only, 2);
    char buf[512], *s, *save = NULL;
    snprintf(buf, sizeof buf, "%s", C.only);
    for (s = strtok_r(buf, ",", &save); s; s = strtok_r(NULL, ",", &save))
        if (!strcmp(s, t->id))
            return 1;
    return 0;
}

/* why a case is not run (NULL = run it) */
static const char *gate(const struct tcase *t)
{
    static char why[300];
    if ((t->flags & F_TRAP) && !C.traps)
        return "panic trap for the stock modules (p0-feasibility.md 3.5): clean-room stack only (--traps forces)";
    if ((t->flags & F_DISRUPT) && !C.disruptive)
        return "disruptive (PCI remove/rescan): run with --disruptive";
    if ((t->flags & F_EXHAUST) && !C.exhaustive)
        return "slow (1024 endpoints): run with --exhaustive";
    if (t->flags & F_FIRST)
        return NULL;
    if ((t->flags & F_LR) && !P.lr) {
        snprintf(why, sizeof why, "prereq: LiteRPC control device missing (lr01)");
        return why;
    }
    if ((t->flags & F_LQ) && !P.lq) {
        snprintf(why, sizeof why, "prereq: /dev/lq not online (lq01)");
        return why;
    }
    if ((t->flags & F_SC) && !P.sc) {
        snprintf(why, sizeof why, "prereq: sim_ctl_svr unavailable (%s)", P.sc_why);
        return why;
    }
    if ((t->flags & F_TQ) && !P.tq)
        return "prereq: TestQueue not in the COPRO table (device model, device-spec 13.1)";
    if ((t->flags & F_STALL) && !C.stall_ctl)
        return "prereq: no AP stall control (debugfs psl_vivian/stall or psl_copro_testctl/stall)";
    if ((t->flags & F_LQSTATE) && !C.lqstate_ctl)
        return "prereq: no LiteQueue state control (debugfs psl_litequeue/state or copro_litequeue/state)";
    return NULL;
}

/* restore global state a failed disruptive case may have left behind */
static void after_case(const struct tcase *t)
{
    if ((t->flags & F_STALL) && C.stall_ctl)
        ap_stall(0);
    if ((t->flags & F_LQSTATE) && C.lqstate_ctl && !exists("/dev/lq")) {
        lq_set_state("online");
        wait_devnode("/dev/lq", "/sys/class/misc/lq", DEVNODE_WAIT_MS);
    }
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
    int tmo = t->flags & (F_DISRUPT | F_EXHAUST | F_TRAP | F_SLOW) ? 3 * C.case_timeout : C.case_timeout;
    pid_t pid = fork();
    if (pid == 0) {
        close(pfd[0]);
        g_res_fd = pfd[1];
        g_fail = 0;
        alarm((unsigned)tmo);
        int r = t->fn();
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
    after_case(t);
    return bad;
}

static const char *first_existing(const char *a, const char *b)
{
    return exists(a) ? a : exists(b) ? b : NULL;
}

static void detect(void)
{
    struct utsname u;
    if (uname(&u) == 0)
        snprintf(C.kernel, sizeof C.kernel, "%s", u.release);
    if (exists("/sys/module/psl_literpc") || exists("/sys/module/psl_litequeue") || exists("/sys/module/psl_vivian_pci"))
        strcpy(C.stack, "psl");
    else if (exists("/sys/module/copro_literpc") || exists("/sys/module/copro_litequeue") || exists("/sys/module/copro_pcie"))
        strcpy(C.stack, "stock");
    else
        strcpy(C.stack, "none");
    if (C.traps < 0)
        C.traps = strcmp(C.stack, "psl") == 0;
    if (!C.stall_ctl)
        C.stall_ctl = first_existing("/sys/kernel/debug/psl_vivian/stall", "/sys/kernel/debug/psl_copro_testctl/stall");
    if (!C.lqstate_ctl)
        C.lqstate_ctl = first_existing("/sys/kernel/debug/psl_litequeue/state", "/sys/kernel/debug/copro_litequeue/state");
}

/* wait (up to --wait s, both devices concurrently) and probe sim_ctl */
static void prerequisites(void)
{
    long t0 = now_ms(), lim = C.wait_s * 1000L;
    int need_lr = 0, need_lq = 0;
    for (int i = 0; i < NCASES; i++)
        if (selected(&cases[i])) {
            need_lr |= !!(cases[i].flags & (F_LR | F_SC));
            need_lq |= !!(cases[i].flags & F_LQ);
        }
    for (;;) {
        if (!P.lr) {
            P.ctrl = lr_find_ctrl();
            char p[64];
            snprintf(p, sizeof p, "/dev/literpc_ctrl%d", P.ctrl);
            P.lr = P.ctrl >= 0 && exists(p);
        }
        if (!P.lq && exists("/dev/lq")) {
            int fd = lq_fd();
            volatile uint32_t *st = fd >= 0 ? lq_map_state(fd, PROT_READ) : NULL;
            P.lq = st && st[1] == 1;
            if (st)
                munmap((void *)st, 4096);
            if (fd >= 0)
                close(fd);
        }
        if ((P.lr || !need_lr) && (P.lq || !need_lq))
            break;
        if (now_ms() - t0 >= lim)
            break;
        msleep(50);
    }
    long waited = now_ms() - t0;
    if (!P.lr)
        snprintf(P.lr_why, sizeof P.lr_why, "%s not present after %d s (no rpmsg_chrdev:A55 channel bound)",
                 P.ctrl >= 0 ? "/dev/literpc_ctrlN" : SYSCLS "/literpc_ctrl*/device/name", C.wait_s);
    if (!P.lq)
        snprintf(P.lq_why, sizeof P.lq_why, "%s after %d s", exists("/dev/lq") ? "state page +4 != 1" : "/dev/lq not present",
                 C.wait_s);
    if (P.lq) {
        int fd = lq_fd();
        if (fd >= 0 && lq_cmd(fd, LQ_OPEN, "TestQueue", NULL) >= 0) {
            P.tq = 1;
            lq_cmd(fd, LQ_CLOSE, "TestQueue", NULL);
        }
        if (fd >= 0)
            close(fd);
    }
    if (P.lr) {
        struct simctl s;
        char reply[64] = "";
        int r = sc_open(&s);
        if (r == 0)
            r = ns_lookup(s.e.fd, "sim_ctl_svr", &P.sc_addr);
        if (r == 0 && P.sc_addr == LR_ADDR_ANY)
            snprintf(P.sc_why, sizeof P.sc_why, "name service: sim_ctl_svr not found");
        else if (r < 0)
            snprintf(P.sc_why, sizeof P.sc_why, "name service query failed: %s", strerror(-r));
        else if ((r = sc_cmd(&s, "echo abi-probe", reply, sizeof reply, 3000)) < 0 || strcmp(reply, "abi-probe") != 0)
            snprintf(P.sc_why, sizeof P.sc_why, "echo probe: %d \"%s\"", r, esc(reply));
        else
            P.sc = 1;
        sc_close(&s);
    } else {
        snprintf(P.sc_why, sizeof P.sc_why, "no LiteRPC");
    }
    diag("info: prerequisites after %ld ms: literpc=%s litequeue=%s sim_ctl=%s TestQueue=%s", waited,
         P.lr ? "ready" : "MISSING", P.lq ? "ready" : "MISSING", P.sc ? "ready" : "MISSING",
         P.tq ? "present" : "MISSING");
    if (!P.lr)
        diag("info:   literpc: %s", P.lr_why);
    if (!P.lq)
        diag("info:   litequeue: %s", P.lq_why);
    if (!P.sc)
        diag("info:   sim_ctl: %s", P.sc_why);
    else
        diag("info:   sim_ctl_svr at V address 0x%x", P.sc_addr);
}

static void usage(void)
{
    fputs("usage: abi-tests [--wait S] [--only lr|lq|ID[,ID..]] [--traps|--no-traps] [--disruptive]\n"
          "                 [--exhaustive] [--timeout S] [--stall-ctl PATH] [--lq-state-ctl PATH] [--list]\n",
          stderr);
}

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (!strcmp(a, "--wait") && i + 1 < argc) C.wait_s = atoi(argv[++i]);
        else if (!strcmp(a, "--only") && i + 1 < argc) C.only = argv[++i];
        else if (!strcmp(a, "--traps")) C.traps = 1;
        else if (!strcmp(a, "--no-traps")) C.traps = 0;
        else if (!strcmp(a, "--disruptive")) C.disruptive = 1;
        else if (!strcmp(a, "--exhaustive")) C.exhaustive = 1;
        else if (!strcmp(a, "--timeout") && i + 1 < argc) C.case_timeout = atoi(argv[++i]);
        else if (!strcmp(a, "--stall-ctl") && i + 1 < argc) C.stall_ctl = argv[++i];
        else if (!strcmp(a, "--lq-state-ctl") && i + 1 < argc) C.lqstate_ctl = argv[++i];
        else if (!strcmp(a, "--list")) C.list = 1;
        else { usage(); return 2; }
    }
    if (C.list) {
        for (int i = 0; i < NCASES; i++)
            printf("%s\t%-14s\t%s%s%s%s%s%s%s%s\t%s\n", cases[i].id, cases[i].ref,
                   cases[i].flags & F_SC ? "simctl " : "", cases[i].flags & F_TQ ? "testqueue " : "",
                   cases[i].flags & F_TRAP ? "trap " : "",
                   cases[i].flags & F_DISRUPT ? "disruptive " : "", cases[i].flags & F_STALL ? "stall " : "",
                   cases[i].flags & F_LQSTATE ? "lq-state " : "", cases[i].flags & F_EXHAUST ? "exhaustive " : "",
                   cases[i].flags & (F_LR | F_LQ) ? "" : "n/a ", cases[i].title);
        return 0;
    }
    signal(SIGPIPE, SIG_IGN);
    int n = 0;
    for (int i = 0; i < NCASES; i++)
        n += selected(&cases[i]);
    printf("TAP version 13\n1..%d\n", n);
    detect();
    diag("info: abi-tests kernel=%s stack=%s traps=%s disruptive=%d exhaustive=%d", C.kernel, C.stack,
         C.traps ? "on" : "off", C.disruptive, C.exhaustive);
    diag("info: stall_ctl=%s lq_state_ctl=%s", C.stall_ctl ? C.stall_ctl : "-", C.lqstate_ctl ? C.lqstate_ctl : "-");
    prerequisites();
    int k = 0, bad = 0, skipped = 0;
    for (int i = 0; i < NCASES; i++) {
        if (!selected(&cases[i]))
            continue;
        if (gate(&cases[i]))
            skipped++;
        bad += run_case(++k, &cases[i]);
    }
    diag("summary: %d cases, %d not ok, %d skipped by gate (stack=%s)", k, bad, skipped, C.stack);
    return bad ? 1 : 0;
}
