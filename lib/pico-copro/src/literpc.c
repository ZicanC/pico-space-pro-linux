/*
 * literpc.c - LiteRPC over the stock copro_literpc driver.
 *
 * Endpoint creation mirrors rpmsg_char: open /dev/literpc_ctrlN, ioctl
 * CREATE_EPT with {name[128], src, dst}, then find the new /dev/literpcM via
 * sysfs (.../literpc_ctrlN/literpcM/ept_name) and read/write messages on it.
 *
 * User buffer format (read/write on /dev/literpcM, max 1016 bytes):
 *   u32 src   (filled by the kernel on read)
 *   u32 dst   (target address on write)
 *   u8  seqno (echoed by the server)       <- rpmsg payload starts here
 *   u8  rsv[7]
 *   u8  data[<= 1000]
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "literpc.h"
#include "pico_copro.h"
#include "internal.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

#define LRPC_HDR_SIZE      16u
#define LRPC_BUF_SIZE      (LRPC_HDR_SIZE + LITERPC_MAX_PAYLOAD)   /* 1016 */
#define LRPC_NAME_SIZE     128u
#define LRPC_SEQ_RETRIES   3
#define LRPC_NS_TIMEOUT_MS 5000
#define LRPC_OPEN_RETRIES  1000         /* x 1 ms, waiting for udev */

/* ioctl numbers recovered from literpc.so / copro_literpc.ko */
#define LITERPC_IOCTL_CREATE_EPT  0x4088b501u   /* _IOW(0xb5, 1, 136) */
#define LITERPC_IOCTL_DESTROY_EPT 0x0000b502u   /* _IO(0xb5, 2) */

struct lrpc_ept_info {           /* ioctl argument, 136 bytes */
    char     name[LRPC_NAME_SIZE];
    uint32_t src;
    uint32_t dst;
};
_Static_assert(sizeof(struct lrpc_ept_info) == 136, "ept info must be 136 bytes");

struct lrpc_session {
    struct lrpc_ept_info info;
    enum literpc_domain_id domain;
    int ctrl_id;
    int ept_id;
    int fd;
    int is_server;
    literpc_server_cb cb;
    pthread_t thread;
    int thread_started;
    atomic_int terminate;
    pthread_mutex_t lock;
    uint32_t cfg_timeout_ms;
    int cfg_use_timeout;
    uint8_t seqno;
};

static const char *const domain_names[LITERPC_DOMAIN_MAX] = {
    "local", "sh", "scp", "cam_mcu", "A55", "AP",
};

static atomic_int g_client_counter;
static pthread_once_t g_rand_once = PTHREAD_ONCE_INIT;

static void seed_rand(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    srand48((long)(ts.tv_sec * 1000000L + ts.tv_nsec / 1000) ^ (long)(uintptr_t)pthread_self());
}

/* ---------------- sysfs helpers ---------------- */

static int read_attr(const char *path, char *out, size_t len)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return -errno;
    ssize_t n = read(fd, out, len - 1);
    int err = errno;
    close(fd);
    if (n < 0)
        return -err;
    out[n] = '\0';
    while (n > 0 && (out[n - 1] == '\n' || out[n - 1] == ' '))
        out[--n] = '\0';
    return 0;
}

int pc_lrpc_find_ctrldev_id(enum literpc_domain_id domain)
{
    if ((unsigned)domain >= LITERPC_DOMAIN_MAX)
        return -EINVAL;
    char want[64];
    snprintf(want, sizeof want, "rpmsg_chrdev:%s", domain_names[domain]);

    DIR *d = opendir(pc_sysfs_root());
    if (!d)
        return -errno;
    int id = -ENOENT;
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        if (strncmp(e->d_name, "literpc_ctrl", 12) != 0)
            continue;
        char path[PC_PATH_MAX], val[128];
        if (pc_path(path, sizeof path, "%s%s/device/name", pc_sysfs_root(), e->d_name) != 0 ||
            read_attr(path, val, sizeof val) != 0)
            continue;
        if (strcmp(val, want) == 0 && sscanf(e->d_name, "literpc_ctrl%d", &id) == 1)
            break;
        id = -ENOENT;
    }
    closedir(d);
    return id;
}

int pc_lrpc_find_eptdev_id(int ctrl_id, const char *ept_name)
{
    char dir[PC_PATH_MAX];
    if (pc_path(dir, sizeof dir, "%sliterpc_ctrl%d", pc_sysfs_root(), ctrl_id) != 0)
        return -ENAMETOOLONG;
    DIR *d = opendir(dir);
    if (!d)
        return -errno;
    int id = -ENOENT;
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        if (strncmp(e->d_name, "literpc", 7) != 0 || strncmp(e->d_name, "literpc_ctrl", 12) == 0)
            continue;
        char path[PC_PATH_MAX], val[LRPC_NAME_SIZE + 8];
        if (pc_path(path, sizeof path, "%s/%s/ept_name", dir, e->d_name) != 0 ||
            read_attr(path, val, sizeof val) != 0)
            continue;
        if (strcmp(val, ept_name) == 0 && sscanf(e->d_name, "literpc%d", &id) == 1)
            break;
        id = -ENOENT;
    }
    closedir(d);
    return id;
}

/* ---------------- endpoint lifecycle ---------------- */

static int open_eptdev(struct lrpc_session *s)
{
    char path[PC_PATH_MAX];

    s->ept_id = pc_lrpc_find_eptdev_id(s->ctrl_id, s->info.name);
    if (s->ept_id >= 0) {
        /* An endpoint with this name already exists: reuse it if it has an address. */
        char val[32];
        if (pc_path(path, sizeof path, "%sliterpc%d/addr", pc_sysfs_root(), s->ept_id) != 0 ||
            read_attr(path, val, sizeof val) != 0 || atoi(val) == -1) {
            pc_log("literpc: endpoint %s exists but has no address, cannot reuse", s->info.name);
            return -EEXIST;
        }
    }

    /* Vendor order: the control device stays open until the endpoint device is open. */
    int cfd = -1;
    if (s->ept_id < 0) {
        if (pc_path(path, sizeof path, "%sliterpc_ctrl%d", pc_dev_root(), s->ctrl_id) != 0)
            return -ENAMETOOLONG;
        cfd = open(path, O_RDWR | O_CLOEXEC);
        if (cfd < 0)
            return -errno;
        if (ioctl(cfd, LITERPC_IOCTL_CREATE_EPT, &s->info) < 0) {
            int err = errno;
            close(cfd);
            pc_log("literpc: CREATE_EPT %s failed: %s", s->info.name, strerror(err));
            return -err;
        }
        s->ept_id = pc_lrpc_find_eptdev_id(s->ctrl_id, s->info.name);
        if (s->ept_id < 0) {
            close(cfd);
            return s->ept_id;
        }
    }

    int ret = -ENAMETOOLONG;
    if (pc_path(path, sizeof path, "%sliterpc%d", pc_dev_root(), s->ept_id) == 0) {
        for (int i = 0; i < LRPC_OPEN_RETRIES; i++) {
            s->fd = open(path, O_RDWR | O_CLOEXEC);
            if (s->fd >= 0)
                break;
            usleep(1000);
        }
        ret = s->fd >= 0 ? 0 : -errno;
    }
    if (cfd >= 0)
        close(cfd);
    return ret;
}

static void close_eptdev(struct lrpc_session *s)
{
    if (s->fd >= 0) {
        ioctl(s->fd, LITERPC_IOCTL_DESTROY_EPT, 0);
        close(s->fd);
        s->fd = -1;
    }
}

static struct lrpc_session *session_alloc(enum literpc_domain_id domain)
{
    if ((unsigned)domain >= LITERPC_DOMAIN_MAX) {
        errno = EINVAL;
        return NULL;
    }
    struct lrpc_session *s = calloc(1, sizeof *s);
    if (!s)
        return NULL;
    s->domain = domain;
    s->fd = -1;
    s->ctrl_id = -1;
    s->ept_id = -1;
    s->info.src = LITERPC_ADDR_ANY;
    s->info.dst = LITERPC_ADDR_ANY;
    pthread_mutex_init(&s->lock, NULL);
    return s;
}

static void session_free(struct lrpc_session *s)
{
    if (!s)
        return;
    close_eptdev(s);
    pthread_mutex_destroy(&s->lock);
    free(s);
}

static int session_attach(struct lrpc_session *s)
{
    s->ctrl_id = pc_lrpc_find_ctrldev_id(s->domain);
    if (s->ctrl_id < 0)
        return s->ctrl_id;
    return open_eptdev(s);
}

/* ---------------- message helpers ---------------- */

void pc_lrpc_pack(uint8_t *buf, uint32_t dst, uint8_t seqno, const void *data, uint32_t len)
{
    memset(buf, 0, LRPC_HDR_SIZE);
    pc_put_le32(buf + 0, 0);
    pc_put_le32(buf + 4, dst);
    buf[8] = seqno;
    if (len)
        memcpy(buf + LRPC_HDR_SIZE, data, len);
}

static int wait_readable(int fd, int timeout_ms)
{
    struct pollfd p = { .fd = fd, .events = POLLIN };
    for (;;) {
        int r = poll(&p, 1, timeout_ms);
        if (r < 0 && errno == EINTR)
            continue;
        if (r < 0)
            return -errno;
        if (r == 0)
            return -ETIMEDOUT;
        if (p.revents & POLLIN)
            return 0;
        return -EIO;
    }
}

static int64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int do_send(struct lrpc_session *s, struct literpc_invoke_params *p, int wait, int timeout_ms)
{
    if (!s || !p)
        return -EINVAL;
    if (s->is_server)
        return -EINVAL;
    if (p->in_len > LITERPC_MAX_PAYLOAD || (p->in_len && !p->in))
        return -EINVAL;
    if (p->in_len > LITERPC_WIRE_MAX_PAYLOAD)
        pc_log("literpc: warning: %u-byte payload exceeds the 512-byte rpmsg buffer limit",
               p->in_len);

    uint8_t buf[LRPC_BUF_SIZE];
    uint32_t out_cap = p->out ? p->out_len : 0;
    int ret = 0;

    pthread_mutex_lock(&s->lock);
    uint8_t seq = s->seqno++;
    pc_lrpc_pack(buf, s->info.dst, seq, p->in, p->in_len);
    ssize_t want = LRPC_HDR_SIZE + p->in_len;
    if (write(s->fd, buf, (size_t)want) != want) {
        ret = -EIO;
        goto out;
    }
    if (!wait)
        goto out;

    int64_t deadline = timeout_ms < 0 ? -1 : now_ms() + timeout_ms;
    for (int tries = 0;;) {
        int left = -1;
        if (deadline >= 0) {
            int64_t l = deadline - now_ms();
            if (l <= 0) {
                ret = -ETIMEDOUT;
                goto out;
            }
            left = (int)l;
        }
        ret = wait_readable(s->fd, left);
        if (ret < 0)
            goto out;
        ssize_t n = read(s->fd, buf, sizeof buf);
        if (n < (ssize_t)LRPC_HDR_SIZE) {
            ret = n < 0 ? -errno : -EIO;
            goto out;
        }
        if (buf[8] != seq) {
            pc_log("literpc: seqno mismatch, expect %u got %u", seq, buf[8]);
            if (++tries >= LRPC_SEQ_RETRIES) {
                ret = -EPIPE;
                goto out;
            }
            continue;
        }
        uint32_t rlen = (uint32_t)n - LRPC_HDR_SIZE;
        uint32_t copy = rlen;
        if (copy > out_cap) {
            pc_log("literpc: reply %u bytes > buffer %u, truncated", rlen, out_cap);
            copy = out_cap;
        }
        if (copy)
            memcpy(p->out, buf + LRPC_HDR_SIZE, copy);
        p->out_len = copy;
        ret = 0;
        break;
    }
out:
    pthread_mutex_unlock(&s->lock);
    return ret;
}

int literpc_send(void *session, struct literpc_invoke_params *p)
{
    return do_send(session, p, 1, -1);
}

int literpc_send_timeout(void *session, struct literpc_invoke_params *p, int timeout_ms)
{
    struct lrpc_session *s = session;
    if (s && s->cfg_use_timeout)
        timeout_ms = (int)s->cfg_timeout_ms;
    return do_send(s, p, 1, timeout_ms);
}

int literpc_send_async(void *session, struct literpc_invoke_params *p)
{
    return do_send(session, p, 0, -1);
}

/* ---------------- client ---------------- */

/* Same as the vendor library: the full executable path (first 64 chars are used). */
static void exe_path(char *out, size_t len)
{
    ssize_t n = readlink("/proc/self/exe", out, len - 1);
    if (n <= 0)
        n = (ssize_t)strlen(strncpy(out, "pico-copro", len - 1));
    out[n] = '\0';
}

static long current_tid(void)
{
#ifdef __linux__
    return (long)gettid();
#else
    return (long)getpid();
#endif
}

static uint32_t ns_lookup(enum literpc_domain_id domain, const char *name, int timeout_ms, int *err)
{
    struct lrpc_session *ns = literpc_connect_server(domain, NULL, 0, NULL);
    if (!ns) {
        *err = -errno;
        return LITERPC_ADDR_ANY;
    }
    char req[LITERPC_MAX_NAME + 1];
    uint32_t addr = LITERPC_ADDR_ANY;
    snprintf(req, sizeof req, "%s", name);
    struct literpc_invoke_params p = {
        .in = req, .in_len = (uint32_t)strlen(req) + 1, .out = &addr, .out_len = sizeof addr,
    };
    int r = do_send(ns, &p, 1, timeout_ms);
    literpc_disconnect_server(ns);
    if (r < 0) {
        *err = r;
        return LITERPC_ADDR_ANY;
    }
    if (p.out_len != sizeof addr) {
        *err = -EPROTO;
        return LITERPC_ADDR_ANY;
    }
    addr = pc_get_le32(&addr);
    *err = addr == LITERPC_ADDR_ANY ? -EAGAIN : 0;
    return addr;
}

void *literpc_connect_server(enum literpc_domain_id domain, const char *name, uint32_t addr,
                             const struct literpc_session_config *cfg)
{
    pthread_once(&g_rand_once, seed_rand);
    struct lrpc_session *s = session_alloc(domain);
    if (!s)
        return NULL;
    s->seqno = (uint8_t)lrand48();
    if (cfg) {
        s->cfg_timeout_ms = cfg->timeout_ms;
        s->cfg_use_timeout = cfg->use_timeout & 1;
    }

    char exe[128];
    exe_path(exe, sizeof exe);
    int counter = atomic_fetch_add(&g_client_counter, 1);
    int err = 0;

    if (name) {
        if (strlen(name) > LITERPC_MAX_NAME) {
            err = -ENAMETOOLONG;
            goto fail;
        }
        snprintf(s->info.name, sizeof s->info.name, "%.64s-%d-%ld-clt-%s-%d",
                 exe, (int)getpid(), current_tid(), name, counter);
        int to = s->cfg_use_timeout ? (int)s->cfg_timeout_ms : LRPC_NS_TIMEOUT_MS;
        uint32_t remote = ns_lookup(domain, name, to, &err);
        if (err < 0)
            goto fail;
        s->info.dst = remote;
    } else {
        if (addr >= LITERPC_FIXED_ADDR_LIMIT) {
            err = -EINVAL;
            goto fail;
        }
        snprintf(s->info.name, sizeof s->info.name, "%.64s-%d-%ld-clt-FIXED_ADDR_%u-%d",
                 exe, (int)getpid(), current_tid(), addr, counter);
        s->info.dst = addr;
    }
    s->info.src = LITERPC_ADDR_ANY;

    err = session_attach(s);
    if (err < 0)
        goto fail;
    return s;
fail:
    session_free(s);
    errno = -err;
    return NULL;
}

int literpc_disconnect_server(void *session)
{
    struct lrpc_session *s = session;
    if (!s || s->is_server)
        return -EINVAL;
    session_free(s);
    return 0;
}

uint32_t literpc_session_remote_addr(void *session)
{
    struct lrpc_session *s = session;
    return s ? s->info.dst : LITERPC_ADDR_ANY;
}

/* ---------------- server ---------------- */

static void *server_thread(void *arg)
{
    struct lrpc_session *s = arg;
    uint8_t req[LRPC_BUF_SIZE], rsp[LRPC_BUF_SIZE];

    while (!atomic_load(&s->terminate)) {
        int r = wait_readable(s->fd, 200);
        if (r == -ETIMEDOUT)
            continue;
        if (r < 0)
            break;
        ssize_t n = read(s->fd, req, sizeof req);
        if (n < (ssize_t)LRPC_HDR_SIZE) {
            if (atomic_load(&s->terminate) || (n < 0 && errno == EPIPE))
                break;
            continue;
        }
        struct literpc_invoke_params p = {
            .in = req + LRPC_HDR_SIZE,
            .in_len = (uint32_t)n - LRPC_HDR_SIZE,
            .out = rsp + LRPC_HDR_SIZE,
            .out_len = 0,
        };
        int cr = s->cb(s, &p);
        if (cr != 0)
            pc_log("literpc: server %s callback returned %d, replying anyway", s->info.name, cr);
        if (p.out_len > LITERPC_MAX_PAYLOAD) {
            pc_log("literpc: server %s reply too long (%u), dropped", s->info.name, p.out_len);
            continue;
        }
        uint32_t src = pc_get_le32(req + 0);
        memset(rsp, 0, LRPC_HDR_SIZE);
        pc_put_le32(rsp + 4, src);
        rsp[8] = req[8];
        ssize_t want = LRPC_HDR_SIZE + p.out_len;
        if (write(s->fd, rsp, (size_t)want) != want)
            pc_log("literpc: server %s reply write failed: %s", s->info.name, strerror(errno));
    }
    return NULL;
}

void *literpc_create_server(enum literpc_domain_id domain, const char *name, uint32_t addr,
                            literpc_server_cb cb)
{
    if (!cb) {
        errno = EINVAL;
        return NULL;
    }
    struct lrpc_session *s = session_alloc(domain);
    if (!s)
        return NULL;
    s->is_server = 1;
    s->cb = cb;
    int err;

    if (name) {
        if (strlen(name) > LITERPC_MAX_NAME) {
            err = -ENAMETOOLONG;
            goto fail;
        }
        snprintf(s->info.name, sizeof s->info.name, "svr-%s", name);
        s->info.src = LITERPC_ADDR_ANY;
    } else {
        if (addr >= LITERPC_FIXED_ADDR_LIMIT) {
            err = -EINVAL;
            goto fail;
        }
        snprintf(s->info.name, sizeof s->info.name, "svr-FIXED_ADDR_%u", addr);
        s->info.src = addr;
    }

    err = session_attach(s);
    if (err < 0)
        goto fail;
    if (pthread_create(&s->thread, NULL, server_thread, s) != 0) {
        err = -EAGAIN;
        goto fail;
    }
    s->thread_started = 1;
    return s;
fail:
    session_free(s);
    errno = -err;
    return NULL;
}

int literpc_destroy_server(void *session)
{
    struct lrpc_session *s = session;
    if (!s || !s->is_server)
        return -EINVAL;
    /* vendor order: flag, destroy + close the endpoint (wakes the reader), join, free */
    atomic_store(&s->terminate, 1);
    close_eptdev(s);
    if (s->thread_started)
        pthread_join(s->thread, NULL);
    session_free(s);
    return 0;
}

int literpc_wait_for_domain_ready(enum literpc_domain_id domain, int timeout_ms)
{
    int64_t deadline = timeout_ms < 0 ? -1 : now_ms() + timeout_ms;
    for (;;) {
        int id = pc_lrpc_find_ctrldev_id(domain);
        if (id >= 0)
            return 0;
        if (id == -EINVAL)
            return id;
        if (deadline >= 0 && now_ms() >= deadline)
            return -ETIMEDOUT;
        usleep(10000);
    }
}
