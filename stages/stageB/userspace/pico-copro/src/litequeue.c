/*
 * litequeue.c - LiteQueue user-space access through the stock copro_litequeue driver.
 *
 * Queue memory (shared with Vivian):
 *   +0x00 u32 wr_idx        producer write index
 *   +0x40 elem[e_cnt]       e_sz bytes each (e_sz multiple of 8)
 * Single producer, any number of readers; every reader keeps its own read index,
 * the producer never waits (old data is overwritten).
 *
 * /dev/lq: ioctl OPEN (0x6c02) with {name[32], e_sz, e_cnt, rsv} returns the
 * byte offset to mmap; mmap size = round_up(e_sz * e_cnt + 0x40, 4096).
 * Offset 0x12345000 maps the driver's state page.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "litequeue.h"
#include "pico_copro.h"
#include "internal.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#define LQ_IOCTL_CREATE  0x6c01u   /* not supported on the AP side */
#define LQ_IOCTL_OPEN    0x6c02u
#define LQ_IOCTL_CLOSE   0x6c04u
#define LQ_IOCTL_WAKEUP  0x6c05u
#define LQ_STATE_OFFSET  0x12345000L
#define LQ_DATA_OFFSET   0x40u

_Static_assert(sizeof(struct lq_info) == 48, "lq_info must be 48 bytes");

struct lq_handle {
    struct lq_info info;     /* first: passed to OPEN / CLOSE */
    volatile uint8_t *map;   /* queue memory; NULL = closed */
    size_t map_size;
    uint32_t rd;             /* this reader's index */
    uint32_t wr;             /* this writer's index */
    int owns_mapping;        /* 0 for attached (test) buffers */
    int in_use;
};

/* Like the vendor library, handles live in a fixed table of LQ_MAX_OPEN slots and
 * are validated on every call, so using a closed handle returns -1 instead of
 * touching freed memory. */
#define LQ_ERR_HANDLE (-1)
static struct lq_handle g_handles[LQ_MAX_OPEN];
static pthread_mutex_t g_hlock = PTHREAD_MUTEX_INITIALIZER;

static struct lq_handle *handle_alloc(void)
{
    struct lq_handle *h = NULL;
    pthread_mutex_lock(&g_hlock);
    for (int i = 0; i < LQ_MAX_OPEN; i++)
        if (!g_handles[i].in_use) {
            h = &g_handles[i];
            memset(h, 0, sizeof *h);
            h->in_use = 1;
            break;
        }
    pthread_mutex_unlock(&g_hlock);
    return h;
}

static void handle_free(struct lq_handle *h)
{
    pthread_mutex_lock(&g_hlock);
    memset(h, 0, sizeof *h);
    pthread_mutex_unlock(&g_hlock);
}

/* The handle if it is a live slot of the table, else NULL. */
static struct lq_handle *handle_check(void *p)
{
    uintptr_t a = (uintptr_t)p, base = (uintptr_t)g_handles;
    if (a < base || a >= base + sizeof g_handles || (a - base) % sizeof g_handles[0])
        return NULL;
    struct lq_handle *h = p;
    return h->in_use && h->map ? h : NULL;
}

static struct {
    pthread_once_t once;
    int fd;
    int err;
    void *state;
} g_mgr = { PTHREAD_ONCE_INIT, -1, 0, NULL };

static void mgr_init(void)
{
    char path[PC_PATH_MAX];
    if (pc_path(path, sizeof path, "%slq", pc_dev_root()) != 0) {
        g_mgr.err = -ENAMETOOLONG;
        return;
    }
    g_mgr.fd = open(path, O_RDWR | O_CLOEXEC);
    if (g_mgr.fd < 0) {
        g_mgr.err = -errno;
        return;
    }
    void *st = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED, g_mgr.fd, LQ_STATE_OFFSET);
    if (st == MAP_FAILED) {
        g_mgr.err = -errno;
        close(g_mgr.fd);
        g_mgr.fd = -1;
        return;
    }
    g_mgr.state = st;
}

/* ---------------- driver state page (same checks as the vendor library) ----------------
 *   +0x00 u32 suspended   -> send WAKEUP before touching the queue (read/write/avail)
 *   +0x04 u32 online      -> 0: operation fails with -1
 *   +0x08 u32 pcie_stall  -> !0: operation fails with -16
 *   +0x0c u32 users       -> incremented around every access
 */
#define LQ_ERR_OFFLINE  (-1)
#define LQ_ERR_STALLED  (-16)

static volatile uint32_t *state_word(int i)
{
    return g_mgr.state ? (volatile uint32_t *)g_mgr.state + i : NULL;
}

static int state_gate(void)
{
    volatile uint32_t *st = state_word(0);
    if (!st)
        return 0;                      /* attached test buffer: no driver */
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    if (st[1] == 0) {
        pc_log("lq: litequeue is not online");
        return LQ_ERR_OFFLINE;
    }
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    if (st[2] != 0) {
        pc_log("lq: litequeue is pcie stalled");
        return LQ_ERR_STALLED;
    }
    return 0;
}

static void users_add(int d)
{
    volatile uint32_t *st = state_word(3);
    if (st)
        __atomic_fetch_add(st, (uint32_t)d, __ATOMIC_ACQ_REL);
}

static void wake_if_suspended(void *handle)
{
    volatile uint32_t *st = state_word(0);
    if (!st)
        return;
    __atomic_thread_fence(__ATOMIC_SEQ_CST);
    if (st[0] != 0 && ioctl(g_mgr.fd, LQ_IOCTL_WAKEUP, handle) < 0)
        pc_log("lq: WAKEUP failed: %s", strerror(errno));
}

size_t pc_lq_map_size(uint32_t e_sz, uint32_t e_cnt)
{
    return ((size_t)e_sz * e_cnt + 0x103f) & ~(size_t)0xfff;
}

/* ---------------- ring logic (device independent) ---------------- */

static int ring_wr_idx(const struct lq_handle *h, uint32_t *out)
{
    uint32_t wr = pc_load32(h->map);
    pc_rmb();
    if (wr >= h->info.e_cnt)
        return -EIO;          /* queue offline or corrupt */
    *out = wr;
    return 0;
}

static uint32_t ring_avail(uint32_t wr, uint32_t rd, uint32_t cnt)
{
    return wr >= rd ? wr - rd : cnt - rd + wr;
}

static const volatile uint8_t *slot(const struct lq_handle *h, uint32_t idx)
{
    return h->map + LQ_DATA_OFFSET + (size_t)idx * h->info.e_sz;
}

int lq_get_avail_cnt(void *lq)
{
    struct lq_handle *h = handle_check(lq);
    if (!h)
        return LQ_ERR_HANDLE;
    int r = state_gate();
    if (r < 0)
        return r;
    users_add(1);
    wake_if_suspended(h);
    uint32_t wr;
    r = ring_wr_idx(h, &wr);
    if (r == 0)
        r = (int)ring_avail(wr, h->rd, h->info.e_cnt);
    users_add(-1);
    return r;
}

static int ring_read(struct lq_handle *h, void *buf, uint32_t cnt);

int lq_read(void *lq, void *buf, uint32_t cnt)
{
    struct lq_handle *h = handle_check(lq);
    if (!h)
        return LQ_ERR_HANDLE;
    if (!buf && cnt)
        return -EINVAL;
    int r = state_gate();
    if (r < 0)
        return r;
    users_add(1);
    wake_if_suspended(h);
    r = ring_read(h, buf, cnt);
    users_add(-1);
    return r;
}

static int ring_read(struct lq_handle *h, void *buf, uint32_t cnt)
{
    uint32_t wr;
    int r = ring_wr_idx(h, &wr);
    if (r < 0)
        return r;
    uint32_t n = ring_avail(wr, h->rd, h->info.e_cnt);
    if (n > cnt)
        n = cnt;
    uint8_t *out = buf;
    for (uint32_t i = 0; i < n; i++) {
        pc_copy_from_shm(out, slot(h, h->rd), h->info.e_sz);
        out += h->info.e_sz;
        h->rd = (h->rd + 1) % h->info.e_cnt;
    }
    return (int)n;
}

int lq_read_latest(void *lq, void *elem)
{
    struct lq_handle *h = handle_check(lq);
    if (!h)
        return LQ_ERR_HANDLE;
    if (!elem)
        return -EINVAL;
    int r = state_gate();
    if (r < 0)
        return r;
    users_add(1);
    wake_if_suspended(h);
    uint32_t wr;
    r = ring_wr_idx(h, &wr);
    if (r == 0 && wr != h->rd) {
        uint32_t newest = (wr + h->info.e_cnt - 1) % h->info.e_cnt;
        pc_copy_from_shm(elem, slot(h, newest), h->info.e_sz);
        h->rd = wr;
        r = 1;
    }
    users_add(-1);
    return r;
}

int lq_write(void *lq, const void *buf, uint32_t cnt)
{
    struct lq_handle *h = handle_check(lq);
    if (!h)
        return LQ_ERR_HANDLE;
    if (!buf && cnt)
        return -EINVAL;
    int r = state_gate();
    if (r < 0)
        return r;
    users_add(1);
    wake_if_suspended(h);
    const uint8_t *in = buf;
    for (uint32_t i = 0; i < cnt; i++) {
        pc_copy_to_shm((volatile void *)slot(h, h->wr), in, h->info.e_sz);
        in += h->info.e_sz;
        h->wr = (h->wr + 1) % h->info.e_cnt;
    }
    pc_wmb();
    pc_store32(h->map, h->wr);
    users_add(-1);
    return (int)cnt;
}

int lq_peek_wr_idx(void *lq, uint32_t *wr_idx)
{
    struct lq_handle *h = handle_check(lq);
    if (!h)
        return LQ_ERR_HANDLE;
    if (!wr_idx)
        return -EINVAL;
    return ring_wr_idx(h, wr_idx);
}

int lq_getinfo(void *lq, struct lq_info *info)
{
    struct lq_handle *h = handle_check(lq);
    if (!h)
        return LQ_ERR_HANDLE;
    if (!info)
        return -EINVAL;
    *info = h->info;
    return 0;
}

/* Wrap an existing buffer (tests, or a mapping obtained elsewhere, e.g. a
 * future mainline driver or UIO). The buffer must stay valid. */
void *pc_lq_attach(void *mem, const char *name, uint32_t e_sz, uint32_t e_cnt)
{
    if (!mem || !e_sz || !e_cnt || (e_sz & 7)) {
        errno = EINVAL;
        return NULL;
    }
    struct lq_handle *h = handle_alloc();
    if (!h) {
        errno = EMFILE;
        return NULL;
    }
    snprintf(h->info.name, sizeof h->info.name, "%s", name ? name : "");
    h->info.e_sz = e_sz;
    h->info.e_cnt = e_cnt;
    h->map = mem;
    h->map_size = pc_lq_map_size(e_sz, e_cnt);
    uint32_t wr = pc_load32(h->map);
    h->rd = h->wr = wr < e_cnt ? wr : 0;
    return h;
}

/* ---------------- device access ---------------- */

void *lq_open(const char *name)
{
    if (!name || !*name) {
        errno = EINVAL;
        return NULL;
    }
    if (strlen(name) >= LQ_NAME_LEN) {
        errno = ENAMETOOLONG;
        return NULL;
    }
    pthread_once(&g_mgr.once, mgr_init);
    if (g_mgr.fd < 0) {
        errno = -g_mgr.err;
        return NULL;
    }

    int g = state_gate();
    if (g < 0) {
        errno = g == LQ_ERR_STALLED ? EBUSY : ENODEV;
        return NULL;
    }
    struct lq_handle *h = handle_alloc();
    if (!h) {
        pc_log("lq: only %d lite queues are supported", LQ_MAX_OPEN);
        errno = EMFILE;
        return NULL;
    }
    strncpy(h->info.name, name, LQ_NAME_LEN - 1);

    users_add(1);
    long off = ioctl(g_mgr.fd, LQ_IOCTL_OPEN, &h->info);
    if (off < 0) {
        int e = errno;
        pc_log("lq: OPEN %s failed: %s", name, strerror(e));
        users_add(-1);
        handle_free(h);
        errno = e;
        return NULL;
    }
    if (!h->info.e_sz || !h->info.e_cnt || (h->info.e_sz & 7)) {
        pc_log("lq: %s has bad geometry e_sz=%u e_cnt=%u", name, h->info.e_sz, h->info.e_cnt);
        ioctl(g_mgr.fd, LQ_IOCTL_CLOSE, &h->info);
        users_add(-1);
        handle_free(h);
        errno = EPROTO;
        return NULL;
    }
    h->map_size = pc_lq_map_size(h->info.e_sz, h->info.e_cnt);
    void *m = mmap(NULL, h->map_size, PROT_READ | PROT_WRITE, MAP_SHARED, g_mgr.fd, off);
    if (m == MAP_FAILED) {
        int e = errno;
        pc_log("lq: mmap %s failed: %s", name, strerror(e));
        ioctl(g_mgr.fd, LQ_IOCTL_CLOSE, &h->info);
        users_add(-1);
        handle_free(h);
        errno = e;
        return NULL;
    }
    h->map = m;
    h->owns_mapping = 1;
    uint32_t wr = pc_load32(h->map);
    h->rd = h->wr = wr < h->info.e_cnt ? wr : 0;   /* start at the newest element */
    users_add(-1);
    return h;
}

int lq_close(void *lq)
{
    /* Mirrors the vendor library exactly, quirks included: the pointer only has to
     * be a slot of the table; the mapping is dropped first; CLOSE is sent whenever
     * the driver is usable (on an already closed slot this sends a zeroed name,
     * which the driver rejects harmlessly); the slot is released and 0 returned. */
    uintptr_t a = (uintptr_t)lq, base = (uintptr_t)g_handles;
    if (a < base || a >= base + sizeof g_handles || (a - base) % sizeof g_handles[0])
        return LQ_ERR_HANDLE;
    struct lq_handle *h = lq;
    if (h->map && h->owns_mapping)
        munmap((void *)h->map, h->map_size);
    h->map = NULL;
    if (g_mgr.fd >= 0 && (h->owns_mapping || !h->in_use) && state_gate() == 0) {
        users_add(1);
        if (ioctl(g_mgr.fd, LQ_IOCTL_CLOSE, &h->info) < 0)
            pc_log("lq: CLOSE %s failed: %s", h->info.name, strerror(errno));
        users_add(-1);
    }
    handle_free(h);
    return 0;
}
