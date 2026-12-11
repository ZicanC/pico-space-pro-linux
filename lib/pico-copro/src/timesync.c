/*
 * timesync.c - host <-> Vivian clock offset from the stock time_sync.ko.
 *
 * Netlink protocol 31 (bytedance_time_sync):
 *   user -> kernel  nlmsghdr{len=0x410, type=0, pid=getpid()} + "Register callback\0"
 *                   ... "UNREGISTER" to stop
 *   kernel -> user  type 3, "REGISTER_ACK" / "REGISTER_NACK" / "UNKNOWN_MSG"
 *                   type 3, 32-byte payload {s64 copro_offset, u64 vts, u64 box_qts, s64 mcu_offset}
 *   host QTimer ns = vivian ns + copro_offset;  = mcu ns + mcu_offset
 */
#include "pico_copro.h"
#include "internal.h"

#include <errno.h>
#include <string.h>

int pc_time_parse_offset_msg(const void *payload, size_t len, int64_t *copro, int64_t *mcu)
{
    if (!payload || len < 32)
        return -EINVAL;
    const uint8_t *p = payload;
    if (copro)
        *copro = (int64_t)pc_get_le64(p + 0x00);
    if (mcu)
        *mcu = (int64_t)pc_get_le64(p + 0x18);
    return 0;
}

#ifdef __linux__
#include <linux/netlink.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <sys/socket.h>
#include <unistd.h>

#define TS_NETLINK_PROTO 31
#define TS_MSG_SIZE      0x410

static int g_ts_fd = -1;
static pthread_t g_ts_thread;
static atomic_int g_ts_stop;

static int ts_send_text(int fd, const char *text)
{
    uint8_t buf[TS_MSG_SIZE];
    memset(buf, 0, sizeof buf);
    struct nlmsghdr *h = (struct nlmsghdr *)buf;
    h->nlmsg_len = TS_MSG_SIZE;
    h->nlmsg_type = 0;
    h->nlmsg_pid = (uint32_t)getpid();
    memcpy(buf + NLMSG_HDRLEN, text, strlen(text) + 1);
    struct sockaddr_nl to = { .nl_family = AF_NETLINK };   /* kernel */
    return sendto(fd, buf, sizeof buf, 0, (struct sockaddr *)&to, sizeof to) == (ssize_t)sizeof buf
               ? 0 : -errno;
}

/* 1 = registered, 0 = offset message handled, -1 = nack/unknown, -2 = nothing useful */
static int ts_handle(const uint8_t *buf, ssize_t n)
{
    for (const struct nlmsghdr *h = (const void *)buf; NLMSG_OK(h, (unsigned)n); h = NLMSG_NEXT(h, n)) {
        const uint8_t *pl = NLMSG_DATA(h);
        size_t plen = h->nlmsg_len - NLMSG_HDRLEN;
        if (plen == 32) {
            int64_t copro, mcu;
            pc_time_parse_offset_msg(pl, plen, &copro, &mcu);
            pc_time_set_offset(copro);
            pc_time_set_mcu_offset(mcu);
            return 0;
        }
        if (plen >= 12 && memcmp(pl, "REGISTER_ACK", 12) == 0)
            return 1;
        if (plen >= 11)
            pc_log("timesync: kernel replied %.*s", (int)plen, (const char *)pl);
        return -1;
    }
    return -2;
}

static void *ts_thread(void *arg)
{
    (void)arg;
    uint8_t buf[4096];
    while (!atomic_load(&g_ts_stop)) {
        struct pollfd p = { .fd = g_ts_fd, .events = POLLIN };
        if (poll(&p, 1, 200) <= 0)
            continue;
        ssize_t n = recv(g_ts_fd, buf, sizeof buf, 0);
        if (n > 0)
            ts_handle(buf, n);
    }
    return NULL;
}

int pc_time_netlink_start(int timeout_ms)
{
    if (g_ts_fd >= 0)
        return 0;
    int fd = socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC, TS_NETLINK_PROTO);
    if (fd < 0)
        return -errno;
    struct sockaddr_nl me = { .nl_family = AF_NETLINK, .nl_pid = (uint32_t)getpid() };
    if (bind(fd, (struct sockaddr *)&me, sizeof me) < 0 || ts_send_text(fd, "Register callback") < 0) {
        int e = -errno;
        close(fd);
        return e;
    }
    uint8_t buf[4096];
    int r = -ETIMEDOUT;
    for (int waited = 0; waited < (timeout_ms > 0 ? timeout_ms : 5000); waited += 100) {
        struct pollfd p = { .fd = fd, .events = POLLIN };
        if (poll(&p, 1, 100) <= 0)
            continue;
        ssize_t n = recv(fd, buf, sizeof buf, 0);
        int h = n > 0 ? ts_handle(buf, n) : -2;
        if (h == 1) { r = 0; break; }
        if (h == -1) { r = -ECONNREFUSED; break; }
    }
    if (r < 0) {
        close(fd);
        return r;
    }
    g_ts_fd = fd;
    atomic_store(&g_ts_stop, 0);
    if (pthread_create(&g_ts_thread, NULL, ts_thread, NULL) != 0) {
        close(fd);
        g_ts_fd = -1;
        return -EAGAIN;
    }
    return 0;
}

void pc_time_netlink_stop(void)
{
    if (g_ts_fd < 0)
        return;
    atomic_store(&g_ts_stop, 1);
    pthread_join(g_ts_thread, NULL);
    ts_send_text(g_ts_fd, "UNREGISTER");
    close(g_ts_fd);
    g_ts_fd = -1;
}

#else  /* !__linux__ */

int pc_time_netlink_start(int timeout_ms)
{
    (void)timeout_ms;
    return -ENOSYS;
}

void pc_time_netlink_stop(void) {}

#endif
