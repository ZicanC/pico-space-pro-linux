/* SPDX-License-Identifier: MIT */
/*
 * driver-native.c - the pico-copro difftest scenario (userspace/pico-copro/difftest/driver.c)
 * run natively in the QEMU guest against real kernel drivers (stock copro_literpc /
 * copro_litequeue or the clean-room psl_literpc / psl_litequeue) and the vivian-ep model.
 * Specification: docs/p0-feasibility.md section 8 (c)(d)(g), docs/driver-plan.md 7.2.
 *
 * Differences to driver.c (steps 1-14 are unchanged in behaviour and output):
 *  - before step 1: wait for /dev/literpc_ctrl0 and /sys/class/literpc/literpc_ctrl0/device/name;
 *    before the first lq_* call (step 7): wait for /dev/lq and state page +4 == 1 (30 s each).
 *    pico-copro caches a failed /dev/lq open for the life of the process, so this wait matters.
 *  - step 15: the copro-sim "state <idx> <val>" commands are replaced by real AP-side events:
 *      state 2 1 / 2 0  -> AP stall on/off   (debugfs psl_vivian/stall | psl_copro_testctl/stall)
 *      state 1 0 / 1 1  -> LiteQueue offline/online (debugfs psl_litequeue/state | copro_litequeue/state)
 *      state 0 1 / 0 0  -> suspend: SKIP (runtime PM is out of P3 scope); PSL_DN_SUSPEND=hook sends
 *                          the device hook "suspend" over sim_ctl and waits for state page +0 == 1
 *      state 3 0        -> dropped (copro-sim only)
 *    after each event the runner waits for the state page / /dev/lq to follow (10 s).
 *  - end of step 15 (P3 fix V11): after online a fresh TestQueue handle reads 2 elements
 *    produced after it was opened, then an AP queue (sim_ctl ap-queue ScnApQ 64 4) in the
 *    re-created AP instance the same way (stdout lines step15r ...).
 *  - after step 15: sim_ctl "echo __END__" (transcript truncation marker, device-spec 14.3 N17).
 *  - stdout keeps exactly the format of the earlier vendor.out / mine.out; everything new
 *    (waits, controls, SKIP notes, failures) goes to stderr with the prefix "driver-native:".
 *  - exit status: as driver.c (0, 2 usage, 3 dlopen/symbol, 4 no tracking server, 5 no sim_ctl),
 *    plus 6 = scenario completed but a wait or an AP-side control failed (see stderr).
 *
 * Builds (Makefile): dynamic, resolving the library with dlopen like driver.c
 *   driver-native-dl <literpc-lib> <litequeue-lib>
 * and static, linked against libpicocopro.a (-DDRIVER_STATIC; arguments ignored)
 *   driver-native-static
 * Environment: PSL_DN_WAIT_S (default 30), PSL_DN_EVENT_WAIT_S (10), PSL_DN_STALL_CTL,
 * PSL_DN_LQ_STATE_CTL (override the auto-detected debugfs files), PSL_DN_SUSPEND=skip|hook,
 * PSL_DN_END_MARKER=0 (do not send echo __END__).
 */
#include "native-mini.h"

struct params { void *in; uint32_t in_len; void *out; uint32_t out_len; };
struct cfg { uint32_t timeout_ms; uint8_t use_timeout; };
struct lq_info { char name[32]; uint32_t e_sz, e_cnt, rsv[2]; };

typedef int (*srv_cb)(void *, struct params *);
static void *(*rpc_connect)(int, const char *, uint32_t, const struct cfg *);
static void *(*rpc_create)(int, const char *, uint32_t, srv_cb);
static int (*rpc_send)(void *, struct params *);
static int (*rpc_send_timeout)(void *, struct params *, int);
static int (*rpc_send_async)(void *, struct params *);
static int (*rpc_disconnect)(void *);
static int (*rpc_destroy)(void *);
static void *(*q_open)(const char *);
static int (*q_close)(void *);
static int (*q_read)(void *, void *, uint32_t);
static int (*q_getinfo)(void *, struct lq_info *);
static int (*q_avail)(void *);

#define A55 4
#define OUT(...) dprintf(1, __VA_ARGS__)
#define ERR(...) dprintf(2, "driver-native: " __VA_ARGS__)

#ifdef DRIVER_STATIC
/* pico-copro linked statically: the same entry points driver.c resolves with dlsym */
void *literpc_connect_server(int, const char *, uint32_t, const struct cfg *);
void *literpc_create_server(int, const char *, uint32_t, srv_cb);
int literpc_send(void *, struct params *);
int literpc_send_timeout(void *, struct params *, int);
int literpc_send_async(void *, struct params *);
int literpc_disconnect_server(void *);
int literpc_destroy_server(void *);
void *lq_open(const char *);
int lq_close(void *);
int lq_read(void *, void *, uint32_t);
int lq_getinfo(void *, struct lq_info *);
int lq_get_avail_cnt(void *);

static const struct { const char *name; void *addr; } static_syms[] = {
    { "literpc_connect_server", (void *)literpc_connect_server },
    { "literpc_create_server", (void *)literpc_create_server },
    { "literpc_send", (void *)literpc_send },
    { "literpc_send_timeout", (void *)literpc_send_timeout },
    { "literpc_send_async", (void *)literpc_send_async },
    { "literpc_disconnect_server", (void *)literpc_disconnect_server },
    { "literpc_destroy_server", (void *)literpc_destroy_server },
    { "lq_open", (void *)lq_open },
    { "lq_close", (void *)lq_close },
    { "lq_read", (void *)lq_read },
    { "lq_getinfo", (void *)lq_getinfo },
    { "lq_get_avail_cnt", (void *)lq_get_avail_cnt },
};

static void *lookup(void *h, const char *n)
{
    (void)h;
    for (unsigned i = 0; i < sizeof static_syms / sizeof static_syms[0]; i++)
        if (strcmp(static_syms[i].name, n) == 0)
            return static_syms[i].addr;
    return NULL;
}
#else
#define lookup dlsym
#endif

static void *sym(void *h, const char *n)
{
    void *p = lookup(h, n);
    if (!p) {
        OUT("missing symbol %s\n", n);
        exit(3);
    }
    return p;
}

static void put32(uint8_t *p, uint32_t v) { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24; }
static uint32_t get32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }

static void hexout(const char *label, const uint8_t *p, uint32_t n)
{
    OUT("%s(%u):", label, n);
    for (uint32_t i = 0; i < n && i < 64; i++)
        OUT("%02x", p[i]);
    OUT("\n");
}

static void head(uint8_t *b, uint32_t len, uint32_t id, uint32_t cmd)
{
    put32(b, 0x1234abcd); put32(b + 4, len); put32(b + 8, id); put32(b + 12, cmd);
}

static int echo_cb(void *session, struct params *p)
{
    static const char pre[] = "echo:";
    uint8_t *o = p->out;
    (void)session;
    memcpy(o, pre, 5);
    for (uint32_t i = 0; i < p->in_len; i++)
        o[5 + i] = ((uint8_t *)p->in)[p->in_len - 1 - i];
    p->out_len = 5 + p->in_len;
    return 0;
}

static int ctl_call(void *ctl, const char *cmd, char *reply, uint32_t cap)
{
    struct params p = { (void *)cmd, (uint32_t)strlen(cmd), reply, cap - 1 };
    int r = rpc_send(ctl, &p);
    reply[r == 0 ? p.out_len : 0] = 0;
    return r;
}

static void read_all(void *q, const char *label, uint32_t esz)
{
    uint8_t buf[0x190 * 16];
    int n = q_read(q, buf, 16);
    OUT("%s read=%d", label, n);
    for (int i = 0; i < n; i++) {
        uint32_t sum = 0;
        for (uint32_t j = 0; j < esz; j++)
            sum = sum * 31 + buf[i * esz + j];
        OUT(" [seq=%u sum=%08x]", get32(buf + i * esz + 0x10), sum);
    }
    OUT("\n");
}

/* ------------------------------------------------------------------------------------------
 * native additions: waits, AP-side controls (stderr only)
 * ------------------------------------------------------------------------------------------ */

#define DEV_CTRL   "/dev/literpc_ctrl0"
#define SYS_CTRL   "/sys/class/literpc/literpc_ctrl0/device/name"
#define DEV_LQ     "/dev/lq"
#define LQ_STATE_PGOFF 0x12345000L

static int g_failures;              /* waits / controls that failed -> exit 6 */
static int g_wait_ms = 30000, g_event_ms = 10000;
static volatile uint32_t *g_state;  /* our own mapping of the LiteQueue state page */

static long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int env_int(const char *name, int def)
{
    const char *v = getenv(name);
    return v && *v ? atoi(v) : def;
}

/* existence polling with access(): not in the strace recorder's syscall set, so the number of
 * polls (timing dependent) never shows up in the userspace record */
static int wait_path(const char *path, int present, int timeout_ms)
{
    long t0 = now_ms();
    for (;;) {
        if ((access(path, F_OK) == 0) == present) {
            ERR("%s %s after %ld ms\n", path, present ? "present" : "gone", now_ms() - t0);
            return 0;
        }
        if (now_ms() - t0 >= timeout_ms) {
            ERR("wait %s %s: TIMEOUT after %d ms\n", path, present ? "present" : "gone", timeout_ms);
            return -1;
        }
        usleep(10000);
    }
}

static void show_file(const char *path)
{
    char buf[128];
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        ERR("%s: open failed (errno %d)\n", path, errno);
        return;
    }
    ssize_t n = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (n < 0)
        n = 0;
    while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == ' '))
        n--;
    buf[n] = 0;
    ERR("%s = \"%s\"\n", path, buf);
}

static int map_state(void)
{
    if (g_state)
        return 0;
    int fd = open(DEV_LQ, O_RDWR | O_CLOEXEC);
    if (fd < 0) {
        ERR("open %s failed (errno %d)\n", DEV_LQ, errno);
        return -1;
    }
    void *m = mmap(NULL, 4096, PROT_READ, MAP_SHARED, fd, LQ_STATE_PGOFF);
    if (m == MAP_FAILED) {
        ERR("mmap state page failed (errno %d)\n", errno);
        close(fd);
        return -1;
    }
    g_state = m;                    /* fd stays open for the whole run (like pico-copro's own) */
    return 0;
}

static const char *const state_name[4] = { "suspended", "online", "pcie_stall", "user_count" };

static int wait_state(int idx, uint32_t want, int timeout_ms)
{
    if (!g_state) {
        ERR("wait state +0x%x == %u: no state page mapping\n", idx * 4, want);
        return -1;
    }
    long t0 = now_ms();
    for (;;) {
        __atomic_thread_fence(__ATOMIC_SEQ_CST);
        uint32_t v = g_state[idx];
        if (v == want) {
            ERR("state +0x%x (%s) == %u after %ld ms\n", idx * 4, state_name[idx], want, now_ms() - t0);
            return 0;
        }
        if (now_ms() - t0 >= timeout_ms) {
            ERR("wait state +0x%x (%s) == %u: TIMEOUT after %d ms (value %u)\n",
                idx * 4, state_name[idx], want, timeout_ms, v);
            return -1;
        }
        usleep(10000);
    }
}

static void wait_literpc(void)
{
    int a = wait_path(DEV_CTRL, 1, g_wait_ms);
    int b = wait_path(SYS_CTRL, 1, a == 0 ? g_wait_ms : 0);
    if (a || b)
        g_failures++;
    else
        show_file(SYS_CTRL);
}

static void wait_litequeue(void)
{
    long t0 = now_ms();
    if (wait_path(DEV_LQ, 1, g_wait_ms) || map_state()) {
        g_failures++;
        return;
    }
    long left = g_wait_ms - (now_ms() - t0);
    if (wait_state(1, 1, left > 0 ? (int)left : 0))
        g_failures++;
}

/* first existing file of a NULL-terminated list, or the environment override */
static const char *pick(const char *env, const char *const *cands)
{
    const char *e = getenv(env);
    if (e && *e)
        return e;
    for (; *cands; cands++)
        if (access(*cands, F_OK) == 0)
            return *cands;
    return NULL;
}

static const char *const stall_cands[] = {
    "/sys/kernel/debug/psl_vivian/stall",           /* clean-room B1 */
    "/sys/kernel/debug/psl_copro_testctl/stall",    /* stock copro_pcie via psl_copro_testctl.ko */
    NULL,
};
static const char *const lqstate_cands[] = {
    "/sys/kernel/debug/psl_litequeue/state",        /* clean-room B5 */
    "/sys/kernel/debug/copro_litequeue/state",      /* stock copro_litequeue */
    NULL,
};

static int ctl_write(const char *what, const char *path, const char *val)
{
    if (!path) {
        ERR("%s: no control file (looked for the clean-room and the stock debugfs file)\n", what);
        return -1;
    }
    int fd = open(path, O_WRONLY | O_CLOEXEC);
    if (fd < 0) {
        ERR("%s: open %s failed (errno %d)\n", what, path, errno);
        return -1;
    }
    size_t len = strlen(val);
    ssize_t n = write(fd, val, len);
    int e = errno;
    close(fd);
    if (n != (ssize_t)len) {
        ERR("%s: write \"%s\" to %s failed (ret %ld errno %d)\n", what, val, path, (long)n, e);
        return -1;
    }
    ERR("%s: wrote \"%s\" to %s\n", what, val, path);
    return 0;
}

/* state 2 <on>: PCIe stall seen by the AP driver -> state page +8 follows */
static void ap_stall(int on)
{
    const char *p = pick("PSL_DN_STALL_CTL", stall_cands);
    if (ctl_write(on ? "step15 stall on" : "step15 stall off", p, on ? "1" : "0") ||
        wait_state(2, on ? 1 : 0, g_event_ms))
        g_failures++;
}

/* state 1 <on>: LiteQueue offline/online -> state page +4 and /dev/lq follow */
static void lq_set_online(int on)
{
    const char *p = pick("PSL_DN_LQ_STATE_CTL", lqstate_cands);
    if (ctl_write(on ? "step15 lq online" : "step15 lq offline", p, on ? "online" : "offline")) {
        g_failures++;
        return;
    }
    int a = wait_state(1, on ? 1 : 0, g_event_ms);
    int b = wait_path(DEV_LQ, on, g_event_ms);
    if (a || b)
        g_failures++;
}

/* state 0 <on>: suspend. Runtime PM is out of P3 scope: SKIP unless PSL_DN_SUSPEND=hook. */
static void suspend_step(void *ctl, int on)
{
    const char *mode = getenv("PSL_DN_SUSPEND");
    if (!mode || strcmp(mode, "hook") != 0) {
        ERR("step15 suspend sub-step (state 0 %d): SKIP (runtime PM out of P3 scope)\n", on);
        return;
    }
    if (!on) {
        ERR("step15 suspend sub-step (state 0 0): nothing to do (resume follows the next access)\n");
        return;
    }
    char reply[64];
    int r = ctl_call(ctl, "suspend", reply, sizeof reply);
    ERR("step15 suspend hook: ret=%d reply=%s\n", r, reply);
    if (r != 0 || wait_state(0, 1, g_event_ms))
        g_failures++;
}

int main(int argc, char **argv)
{
#ifdef DRIVER_STATIC
    void *hr = (void *)1, *hq = (void *)1;
    (void)argc; (void)argv;
#else
    if (argc < 3) {
        OUT("usage: copro-driver <literpc-lib> <litequeue-lib>\n");
        return 2;
    }
    void *hr = dlopen(argv[1], RTLD_NOW), *hq = dlopen(argv[2], RTLD_NOW);
    if (!hr || !hq) {
        OUT("dlopen failed: %s\n", dlerror());
        return 3;
    }
#endif
    rpc_connect = sym(hr, "literpc_connect_server");
    rpc_create = sym(hr, "literpc_create_server");
    rpc_send = sym(hr, "literpc_send");
    rpc_send_timeout = sym(hr, "literpc_send_timeout");
    rpc_send_async = sym(hr, "literpc_send_async");
    rpc_disconnect = sym(hr, "literpc_disconnect_server");
    rpc_destroy = sym(hr, "literpc_destroy_server");
    q_open = sym(hq, "lq_open");
    q_close = sym(hq, "lq_close");
    q_read = sym(hq, "lq_read");
    q_getinfo = sym(hq, "lq_getinfo");
    q_avail = sym(hq, "lq_get_avail_cnt");

    g_wait_ms = env_int("PSL_DN_WAIT_S", 30) * 1000;
    g_event_ms = env_int("PSL_DN_EVENT_WAIT_S", 10) * 1000;
    ERR("start (%s build), wait %d s, event wait %d s\n",
#ifdef DRIVER_STATIC
        "static",
#else
        "dlopen",
#endif
        g_wait_ms / 1000, g_event_ms / 1000);

    uint8_t req[1100], rsp[1100];
    char reply[1100];
    struct params p;

    /* native: the LiteRPC control device must exist before step 1 */
    wait_literpc();

    /* 1. connect by name with a session config */
    struct cfg cfg = { 3000, 1 };
    void *trk = rpc_connect(A55, "brpc_tracking_svr", 0, &cfg);
    OUT("step1 connect brpc_tracking_svr: %s\n", trk ? "ok" : "NULL");
    if (!trk)
        return 4;

    /* 2. createDataChannel (0x98 bytes) */
    memset(req, 0, sizeof req);
    head(req, 0x98, 0x00200002, 0x23);
    put32(req + 0x10, 0x9002);
    memcpy(req + 0x18, "SlamDataQueue", 13);
    put32(req + 0x58, 0x1000);
    p = (struct params){ req, 0x98, rsp, sizeof rsp };
    int r = rpc_send_timeout(trk, &p, 3000);
    OUT("step2 createDataChannel ret=%d\n", r);
    hexout("step2 reply", rsp, r == 0 ? p.out_len : 0);

    /* 3. START (24 bytes) */
    memset(req, 0, 24);
    head(req, 24, 0x00200002, 0x0a);
    p = (struct params){ req, 24, rsp, sizeof rsp };
    r = rpc_send(trk, &p);
    OUT("step3 START ret=%d\n", r);
    hexout("step3 reply", rsp, r == 0 ? p.out_len : 0);

    /* 4. async send (no reply read) */
    memset(req, 0, 24);
    head(req, 24, 0x00200002, 0x15);
    p = (struct params){ req, 24, NULL, 0 };
    r = rpc_send_async(trk, &p);
    OUT("step4 async ret=%d\n", r);

    /* 5./6. server endpoint, called back by the device model's sim_ctl_svr */
    void *srv = rpc_create(A55, "drv_echo", 0, echo_cb);
    OUT("step5 create_server drv_echo: %s\n", srv ? "ok" : "NULL");
    void *ctl = rpc_connect(A55, "sim_ctl_svr", 0, NULL);
    OUT("step6 connect sim_ctl_svr: %s\n", ctl ? "ok" : "NULL");
    if (!ctl)
        return 5;
    usleep(100000);                      /* let the server thread start */
    r = ctl_call(ctl, "call drv_echo hello-from-sim", reply, sizeof reply);
    OUT("step6 call ret=%d reply=%s\n", r, reply);

    /* native: /dev/lq must exist and be online before the first lq_* call */
    wait_litequeue();

    /* 7. LiteQueue created by createDataChannel */
    void *q = q_open("SlamDataQueue");
    OUT("step7 lq_open SlamDataQueue: %s\n", q ? "ok" : "NULL");
    if (q) {
        struct lq_info info;
        memset(&info, 0, sizeof info);
        r = q_getinfo(q, &info);
        OUT("step7 getinfo ret=%d name=%s e_sz=0x%x e_cnt=%u\n", r, info.name, info.e_sz, info.e_cnt);
        OUT("step7 avail=%d\n", q_avail(q));
        ctl_call(ctl, "produce SlamDataQueue 3", reply, sizeof reply);
        OUT("step7 produce=%s avail=%d\n", reply, q_avail(q));
        read_all(q, "step7", info.e_sz);
        OUT("step7 avail-after=%d\n", q_avail(q));
        OUT("step7 close ret=%d\n", q_close(q));
    }

    /* 8. overrun: produce more than the ring holds */
    q = q_open("TestQueue");
    OUT("step8 lq_open TestQueue: %s\n", q ? "ok" : "NULL");
    if (q) {
        ctl_call(ctl, "produce TestQueue 5", reply, sizeof reply);
        OUT("step8 avail=%d\n", q_avail(q));
        read_all(q, "step8a", 0x40);
        ctl_call(ctl, "produce TestQueue 10", reply, sizeof reply);
        OUT("step8 avail-after-overrun=%d\n", q_avail(q));
        read_all(q, "step8b", 0x40);
        q_close(q);
    }

    /* 9./10. failures */
    q = q_open("NoSuchQueue");
    OUT("step9 lq_open NoSuchQueue: %s\n", q ? "ok" : "NULL");
    void *miss = rpc_connect(A55, "missing_svr", 0, NULL);
    OUT("step10 connect missing_svr: %s\n", miss ? "ok" : "NULL");

    /* 11. large payload and 12. oversize payload */
    memset(req, 'x', sizeof req);
    memcpy(req, "echo ", 5);
    p = (struct params){ req, 600, rsp, sizeof rsp };
    r = rpc_send(ctl, &p);
    OUT("step11 send600 ret=%d out_len=%u\n", r, r == 0 ? p.out_len : 0);
    p = (struct params){ req, 1001, rsp, sizeof rsp };
    r = rpc_send(ctl, &p);
    OUT("step12 send1001 ret=%d\n", r);

    /* 13. small reply buffer */
    p = (struct params){ (void *)"echo 0123456789", 15, rsp, 4 };
    r = rpc_send(ctl, &p);
    OUT("step13 smallbuf ret=%d out_len=%u\n", r, p.out_len);

    /* 15. driver state page: stalled / offline / suspended, as real AP-side events
     * (docs/driver-plan.md 7.2); output lines are those of driver.c */
    q = q_open("TestQueue");
    OUT("step15 lq_open TestQueue: %s\n", q ? "ok" : "NULL");
    if (q) {
        uint8_t el[0x40 * 16];
        ap_stall(1);                                             /* was: state 2 1 */
        int av = q_avail(q), rd = q_read(q, el, 1);
        OUT("step15 stalled: avail=%d read=%d\n", av, rd);
        void *q2 = q_open("TestQueue");
        OUT("step15 stalled: open=%s\n", q2 ? "ok" : "NULL");
        if (q2)
            q_close(q2);
        ap_stall(0);                                             /* was: state 2 0 */
        lq_set_online(0);                                        /* was: state 1 0 */
        av = q_avail(q);
        rd = q_read(q, el, 1);
        int cl = q_close(q);
        OUT("step15 offline: avail=%d read=%d close=%d\n", av, rd, cl);
        q2 = q_open("TestQueue");
        OUT("step15 offline: open=%s\n", q2 ? "ok" : "NULL");
        lq_set_online(1);                                        /* was: state 1 1 */
        suspend_step(ctl, 1);                                    /* was: state 0 1 */
        ctl_call(ctl, "produce TestQueue 2", reply, sizeof reply);
        OUT("step15 suspended: avail=%d\n", q_avail(q));
        read_all(q, "step15", 0x40);
        suspend_step(ctl, 0);                                    /* was: state 0 0 */
        /* was: state 3 0 (copro-sim only: user count reset) - dropped */
        OUT("step15 close=%d\n", q_close(q));

        /*
         * native (P3 fix V11): the data path after offline -> online. The handle above was
         * closed in the offline sub-step, so the "suspended" lines read nothing. A fresh
         * handle only sees elements produced after it was opened (pico-copro starts reading
         * at the current write index): open, produce 2, read - for TestQueue (COPRO) and for
         * an AP queue in the re-created AP instance (sim_ctl hook ap-queue, device-spec 13/16).
         */
        q = q_open("TestQueue");
        OUT("step15r lq_open TestQueue: %s\n", q ? "ok" : "NULL");
        if (q) {
            r = ctl_call(ctl, "produce TestQueue 2", reply, sizeof reply);
            OUT("step15r produce TestQueue ret=%d reply=%s avail=%d\n", r, reply, q_avail(q));
            read_all(q, "step15r", 0x40);
            OUT("step15r close=%d\n", q_close(q));
        }
        r = ctl_call(ctl, "ap-queue ScnApQ 64 4", reply, sizeof reply);
        OUT("step15r ap-queue ScnApQ ret=%d reply=%s\n", r, reply);
        q = q_open("ScnApQ");
        OUT("step15r lq_open ScnApQ: %s\n", q ? "ok" : "NULL");
        if (q) {
            r = ctl_call(ctl, "produce ScnApQ 2", reply, sizeof reply);
            OUT("step15r produce ScnApQ ret=%d reply=%s avail=%d\n", r, reply, q_avail(q));
            read_all(q, "step15r ap", 0x40);
            OUT("step15r ap close=%d\n", q_close(q));
        }
    }

    /* native: transcript truncation marker (device-spec 14.3 N17), before the teardown */
    if (env_int("PSL_DN_END_MARKER", 1)) {
        r = ctl_call(ctl, "echo __END__", reply, sizeof reply);
        ERR("end marker: echo __END__ ret=%d reply=%s\n", r, reply);
        if (r != 0 || strcmp(reply, "__END__") != 0)
            g_failures++;
    }

    /* vendor disconnect/destroy end in a tail call to the logger: their return values are not meaningful */
    rpc_disconnect(ctl);
    rpc_disconnect(trk);
    if (srv)
        rpc_destroy(srv);
    OUT("step14 disconnect/destroy called\n");
    OUT("done\n");
    ERR("finished, %d wait/control failure(s)\n", g_failures);
    return g_failures ? 6 : 0;
}
