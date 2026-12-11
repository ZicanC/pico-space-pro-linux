/*
 * driver.c - runs one fixed scenario against a LiteRPC + LiteQueue implementation
 * loaded with dlopen. Built for bionic (vendor literpc.so / lite_queue.so) and for
 * glibc (pico-copro's libpicocopro.so) from this single file.
 *
 * usage: copro-driver <literpc-lib> <litequeue-lib>
 */
#include "mini.h"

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

static void *sym(void *h, const char *n)
{
    void *p = dlsym(h, n);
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

int main(int argc, char **argv)
{
    if (argc < 3) {
        OUT("usage: copro-driver <literpc-lib> <litequeue-lib>\n");
        return 2;
    }
    void *hr = dlopen(argv[1], RTLD_NOW), *hq = dlopen(argv[2], RTLD_NOW);
    if (!hr || !hq) {
        OUT("dlopen failed: %s\n", dlerror());
        return 3;
    }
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

    uint8_t req[1100], rsp[1100];
    char reply[1100];
    struct params p;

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

    /* 5./6. server endpoint, called back by the simulator */
    void *srv = rpc_create(A55, "drv_echo", 0, echo_cb);
    OUT("step5 create_server drv_echo: %s\n", srv ? "ok" : "NULL");
    void *ctl = rpc_connect(A55, "sim_ctl_svr", 0, NULL);
    OUT("step6 connect sim_ctl_svr: %s\n", ctl ? "ok" : "NULL");
    if (!ctl)
        return 5;
    usleep(100000);                      /* let the server thread start */
    r = ctl_call(ctl, "call drv_echo hello-from-sim", reply, sizeof reply);
    OUT("step6 call ret=%d reply=%s\n", r, reply);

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

    /* 15. driver state page: stalled / offline / suspended */
    q = q_open("TestQueue");
    OUT("step15 lq_open TestQueue: %s\n", q ? "ok" : "NULL");
    if (q) {
        uint8_t el[0x40 * 16];
        ctl_call(ctl, "state 2 1", reply, sizeof reply);                 /* pcie stalled */
        int av = q_avail(q), rd = q_read(q, el, 1);
        OUT("step15 stalled: avail=%d read=%d\n", av, rd);
        void *q2 = q_open("TestQueue");
        OUT("step15 stalled: open=%s\n", q2 ? "ok" : "NULL");
        if (q2)
            q_close(q2);
        ctl_call(ctl, "state 2 0", reply, sizeof reply);
        ctl_call(ctl, "state 1 0", reply, sizeof reply);                 /* offline */
        av = q_avail(q);
        rd = q_read(q, el, 1);
        int cl = q_close(q);
        OUT("step15 offline: avail=%d read=%d close=%d\n", av, rd, cl);
        q2 = q_open("TestQueue");
        OUT("step15 offline: open=%s\n", q2 ? "ok" : "NULL");
        ctl_call(ctl, "state 1 1", reply, sizeof reply);
        ctl_call(ctl, "state 0 1", reply, sizeof reply);                 /* suspended */
        ctl_call(ctl, "produce TestQueue 2", reply, sizeof reply);
        OUT("step15 suspended: avail=%d\n", q_avail(q));
        read_all(q, "step15", 0x40);
        ctl_call(ctl, "state 0 0", reply, sizeof reply);
        ctl_call(ctl, "state 3 0", reply, sizeof reply);                 /* show users count in log */
        OUT("step15 close=%d\n", q_close(q));
    }

    /* vendor disconnect/destroy end in a tail call to the logger: their return values are not meaningful */
    rpc_disconnect(ctl);
    rpc_disconnect(trk);
    if (srv)
        rpc_destroy(srv);
    OUT("step14 disconnect/destroy called\n");
    OUT("done\n");
    return 0;
}
