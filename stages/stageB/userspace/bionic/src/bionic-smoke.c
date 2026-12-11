/* SPDX-License-Identifier: MIT */
/*
 * bionic-smoke.c - smoke test of the bionic root (userspace/bionic/build-root.sh).
 *
 * Runs under the stock linker64 + bionic libc of the root, dlopens the vendor LiteRPC and
 * LiteQueue libraries, resolves the twelve entry points the difftest driver uses and calls the
 * ones that must fail gracefully while no LiteRPC / LiteQueue service exists:
 *   literpc_connect_server(A55, "brpc_tracking_svr"), lq_open("TestQueue"), lq_open("NoSuchQueue")
 * (a handle that does come back is queried with lq_getinfo / lq_get_avail_cnt and closed).
 * It also reports what the process sees: program path (/proc/self/exe, used by the vendor
 * LiteRPC library for client endpoint names), page size, presence of the copro device nodes,
 * the shared objects the linker loaded (dl_iterate_phdr) and one __system_property_get call.
 *
 * usage: bionic-smoke [literpc-lib [litequeue-lib]]
 *        (defaults /vendor/lib64/literpc.so /vendor/lib64/lite_queue.so)
 * Environment: PSL_SMOKE_CONNECT=0 skips literpc_connect_server, PSL_SMOKE_LQ=0 skips lq_*.
 * Exit status: 0 = both libraries loaded and every symbol resolved (the API results are only
 * reported), 3 = dlopen / dlsym failure.
 */
#include "bmini.h"

#define OUT(...) dprintf(1, "smoke: " __VA_ARGS__)
#define A55 4

struct cfg { uint32_t timeout_ms; uint8_t use_timeout; };
struct lq_info { char name[32]; uint32_t e_sz, e_cnt, rsv[2]; };

static const char *const rpc_syms[] = {
    "literpc_connect_server", "literpc_create_server", "literpc_send", "literpc_send_timeout",
    "literpc_send_async", "literpc_disconnect_server", "literpc_destroy_server",
};
static const char *const lq_syms[] = {
    "lq_open", "lq_close", "lq_read", "lq_getinfo", "lq_get_avail_cnt",
};

static long now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static int show_object(struct dl_phdr_info *info, size_t size, void *arg)
{
    (void)size;
    (void)arg;
    OUT("loaded %s\n", info->dlpi_name && info->dlpi_name[0] ? info->dlpi_name : "(main program)");
    return 0;
}

static int resolve(void *h, const char *const *names, unsigned n, void **out)
{
    int bad = 0;
    for (unsigned i = 0; i < n; i++) {
        out[i] = dlsym(h, names[i]);
        OUT("dlsym %s %s\n", names[i], out[i] ? "ok" : "MISSING");
        bad |= !out[i];
    }
    return bad;
}

static int enabled(const char *var)
{
    const char *v = getenv(var);
    return !v || strcmp(v, "0") != 0;
}

int main(int argc, char **argv)
{
    const char *rpc_lib = argc > 1 ? argv[1] : "/vendor/lib64/literpc.so";
    const char *lq_lib = argc > 2 ? argv[2] : "/vendor/lib64/lite_queue.so";
    static const char *const nodes[] = {
        "/dev/literpc_ctrl0", "/sys/class/literpc", "/dev/lq", "/sys/class/misc/lq",
    };
    char buf[256];
    ssize_t n;

    n = readlink("/proc/self/exe", buf, sizeof buf - 1);
    buf[n > 0 ? n : 0] = 0;
    OUT("start exe=%s pagesize=%lu\n", n > 0 ? buf : "(unreadable)", getauxval(AT_PAGESZ));
    n = __system_property_get("ro.build.version.sdk", buf);
    OUT("property ro.build.version.sdk -> %d '%s'\n", (int)n, buf);
    for (unsigned i = 0; i < sizeof nodes / sizeof nodes[0]; i++)
        OUT("node %s %s\n", nodes[i], access(nodes[i], F_OK) == 0 ? "present" : "absent");

    void *hr = dlopen(rpc_lib, RTLD_NOW);
    OUT("dlopen %s %s%s\n", rpc_lib, hr ? "ok" : "FAILED: ", hr ? "" : dlerror());
    void *hq = dlopen(lq_lib, RTLD_NOW);
    OUT("dlopen %s %s%s\n", lq_lib, hq ? "ok" : "FAILED: ", hq ? "" : dlerror());
    if (!hr || !hq)
        return 3;
    dl_iterate_phdr(show_object, NULL);

    void *rpc[7], *lq[5];
    if (resolve(hr, rpc_syms, 7, rpc) | resolve(hq, lq_syms, 5, lq))
        return 3;

    if (enabled("PSL_SMOKE_CONNECT")) {
        void *(*connect)(int, const char *, uint32_t, const struct cfg *) = rpc[0];
        struct cfg cfg = { 1000, 1 };
        long t0 = now_ms();
        errno = 0;
        void *s = connect(A55, "brpc_tracking_svr", 0, &cfg);
        int e = errno;
        OUT("literpc_connect_server(A55, brpc_tracking_svr) = %s errno=%d (%s) after %ld ms\n",
            s ? "handle" : "NULL", e, strerror(e), now_ms() - t0);
        if (s)
            OUT("literpc_disconnect_server = %d\n", ((int (*)(void *))rpc[5])(s));
    }

    if (enabled("PSL_SMOKE_LQ")) {
        void *(*q_open)(const char *) = lq[0];
        int (*q_close)(void *) = lq[1];
        int (*q_getinfo)(void *, struct lq_info *) = lq[3];
        int (*q_avail)(void *) = lq[4];
        static const char *const queues[] = { "TestQueue", "NoSuchQueue" };
        for (unsigned i = 0; i < 2; i++) {
            long t0 = now_ms();
            errno = 0;
            void *q = q_open(queues[i]);
            int e = errno;
            OUT("lq_open(%s) = %s errno=%d (%s) after %ld ms\n", queues[i], q ? "handle" : "NULL",
                e, strerror(e), now_ms() - t0);
            if (q) {
                struct lq_info info;
                memset(&info, 0, sizeof info);
                int r = q_getinfo(q, &info);
                info.name[31] = 0;
                OUT("lq_getinfo = %d name=%s e_sz=0x%x e_cnt=%u avail=%d\n", r, info.name, info.e_sz,
                    info.e_cnt, q_avail(q));
                OUT("lq_close = %d\n", q_close(q));
            }
        }
    }
    OUT("done\n");
    return 0;
}
