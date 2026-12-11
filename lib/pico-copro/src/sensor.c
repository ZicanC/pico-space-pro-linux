/*
 * sensor.c - IMU events from the stock copro_sensor driver.
 *
 * /dev/copro_sensor (also copro_tracker / copro_ctrl) exposes an mmap ring:
 *   +0x10 u32 elem_cnt
 *   +0x14 u32 wr_cnt      monotonic; the kernel increments it BEFORE copying
 *   +0x40 u32 elem_size   (152 for sensor events)
 *   +0xc0 slot[elem_cnt]  event for count c lives in slot (c - 1) % elem_cnt
 * ioctl 0x40016d08 configures one sensor: {u32 type; u32 pad; u64 rate; u32 p[4]}.
 */
#include "pico_copro.h"
#include "internal.h"

#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#define CSR_OFF_CNT      0x10u
#define CSR_OFF_WR       0x14u
#define CSR_OFF_ESZ      0x40u
#define CSR_OFF_SLOTS    0xc0u
#define SENSOR_IOCTL_CFG 0x40016d08u

struct sensor_cfg {          /* 32 bytes */
    uint32_t type;
    uint32_t pad;
    uint64_t rate;
    uint32_t param[4];       /* ALS: again/atime/astep, FLICKER: fgain/ftime */
};
_Static_assert(sizeof(struct sensor_cfg) == 32, "sensor cfg must be 32 bytes");

struct pc_sensor_ring {
    int fd;
    volatile uint8_t *map;
    size_t map_size;
    uint32_t elem_cnt;
    uint32_t elem_size;
    uint32_t rd_cnt;          /* last count consumed */
    uint64_t dropped;
    int owns_mapping;
};

static int ring_init_from_map(struct pc_sensor_ring *r)
{
    r->elem_cnt = pc_load32(r->map + CSR_OFF_CNT);
    r->elem_size = pc_load32(r->map + CSR_OFF_ESZ);
    if (r->elem_cnt < 2 || r->elem_size < 0x38 || (r->elem_size & 7))
        return -EPROTO;
    uint32_t wr = pc_load32(r->map + CSR_OFF_WR);
    pc_rmb();
    r->rd_cnt = wr;           /* only events produced after open are returned */
    return 0;
}

/* Wrap an existing ring buffer (tests). */
struct pc_sensor_ring *pc_sensor_attach(void *mem, size_t size)
{
    struct pc_sensor_ring *r = calloc(1, sizeof *r);
    if (!r)
        return NULL;
    r->fd = -1;
    r->map = mem;
    r->map_size = size;
    if (ring_init_from_map(r) < 0) {
        free(r);
        errno = EPROTO;
        return NULL;
    }
    return r;
}

struct pc_sensor_ring *pc_sensor_open(const char *dev)
{
    struct pc_sensor_ring *r = calloc(1, sizeof *r);
    if (!r)
        return NULL;
    r->fd = open(dev ? dev : PC_SENSOR_DEV_HMD, O_RDWR | O_CLOEXEC);
    if (r->fd < 0)
        goto fail;

    /* Map one page to learn the geometry, then map the whole ring. */
    void *m = mmap(NULL, 4096, PROT_READ, MAP_SHARED, r->fd, 0);
    if (m == MAP_FAILED)
        goto fail;
    uint32_t cnt = pc_load32((uint8_t *)m + CSR_OFF_CNT);
    uint32_t esz = pc_load32((uint8_t *)m + CSR_OFF_ESZ);
    munmap(m, 4096);
    r->map_size = ((size_t)cnt * esz + CSR_OFF_SLOTS + 0xfff) & ~(size_t)0xfff;
    m = mmap(NULL, r->map_size, PROT_READ, MAP_SHARED, r->fd, 0);
    if (m == MAP_FAILED)
        goto fail;
    r->map = m;
    r->owns_mapping = 1;
    if (ring_init_from_map(r) < 0) {
        errno = EPROTO;
        goto fail;
    }
    return r;
fail:;
    int e = errno;
    pc_sensor_close(r);
    errno = e;
    return NULL;
}

void pc_sensor_close(struct pc_sensor_ring *r)
{
    if (!r)
        return;
    if (r->owns_mapping && r->map)
        munmap((void *)r->map, r->map_size);
    if (r->fd >= 0)
        close(r->fd);
    free(r);
}

int pc_sensor_config(struct pc_sensor_ring *r, enum pc_sensor_type type, uint64_t rate)
{
    if (!r || r->fd < 0)
        return -EINVAL;
    struct sensor_cfg cfg = { .type = (uint32_t)type, .rate = rate };
    return ioctl(r->fd, SENSOR_IOCTL_CFG, &cfg) < 0 ? -errno : 0;
}

uint64_t pc_sensor_dropped(const struct pc_sensor_ring *r)
{
    return r ? r->dropped : 0;
}

int pc_sensor_parse(const uint8_t *slot, size_t len, struct pc_sensor_event *ev)
{
    if (!slot || !ev || len < 0x38)
        return -EINVAL;
    ev->type = (int32_t)pc_get_le32(slot + 0x08);
    ev->timestamp_vivian = (int64_t)pc_get_le64(slot + 0x10);
    for (int i = 0; i < 3; i++)
        ev->xyz[i] = pc_get_f32(slot + 0x18 + 4 * i);
    ev->index = pc_get_le64(slot + 0x30);
    ev->raw = slot;
    return 0;
}

int pc_sensor_next(struct pc_sensor_ring *r, uint8_t *slot, struct pc_sensor_event *ev)
{
    if (!r || !slot || !ev)
        return -EINVAL;
    const uint32_t n = r->elem_cnt, keep = n - 1;   /* slots that are safe to read */
    uint32_t copy_len = r->elem_size < PC_SENSOR_SLOT_SIZE ? r->elem_size : PC_SENSOR_SLOT_SIZE;

    for (;;) {
        uint32_t wr = pc_load32(r->map + CSR_OFF_WR);
        pc_rmb();
        uint32_t k = r->rd_cnt + 1;
        if ((int32_t)(wr - k) <= 0)          /* count k not complete yet (k >= wr) */
            return 0;
        if (wr - k > keep - 1) {             /* reader fell behind: skip to the oldest safe one */
            uint32_t nk = wr - (keep - 1);
            r->dropped += nk - k;
            k = nk;
        }
        pc_copy_from_shm(slot, r->map + CSR_OFF_SLOTS + (size_t)((k - 1) % n) * r->elem_size,
                         copy_len & ~7u);
        pc_rmb();
        uint32_t wr2 = pc_load32(r->map + CSR_OFF_WR);
        r->rd_cnt = k;
        if (wr2 - k > keep - 1) {            /* overwritten while copying */
            r->dropped++;
            continue;
        }
        return pc_sensor_parse(slot, copy_len, ev) < 0 ? -EPROTO : 1;
    }
}
