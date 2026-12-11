/*
 * sensor.c - IMU events from the stock copro_sensor driver.
 *
 * /dev/copro_sensor (also copro_tracker / copro_ctrl) exposes an mmap ring:
 *   +0x10 u32 elem_cnt    (400 in the stock driver)
 *   +0x14 u32 wr_cnt      monotonic; the kernel increments it BEFORE copying
 *   +0x18 u64 write ptr   kernel VA of the next slot; stored AFTER the copy is done
 *   +0x20 u64 base ptr    kernel VA of slot[0]
 *   +0x28 u64 alloc size  round_up(elem_cnt * elem_size + 0xc0, 4096)
 *   +0x40 u32 elem_size   (152 for sensor events)
 *   +0xc0 slot[elem_cnt]  event for count c lives in slot (c - 1) % elem_cnt
 * The stock reader walks the ring with the two pointers; (write ptr - base) / elem_size
 * tells which puts have completed, so the newest event can be used without waiting
 * for the next one.
 * ioctl 0x40016d08 configures one sensor: {u32 type; u32 pad; u64 rate; u32 p[4]},
 * rate in Q10 Hz. ALS: p[1] = again | atime << 16, p[2] = astep.
 * Flicker: p[3] = fgain | ftime << 16.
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
#define CSR_OFF_WPTR     0x18u
#define CSR_OFF_BASE     0x20u
#define CSR_OFF_ESZ      0x40u
#define CSR_OFF_SLOTS    0xc0u
#define SENSOR_IOCTL_CFG 0x40016d08u

struct sensor_cfg {          /* 32 bytes */
    uint32_t type;
    uint32_t pad;
    uint64_t rate;
    uint32_t param[4];       /* see the header comment */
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

static inline uint64_t ring_load64(const volatile void *p)
{
    return *(const volatile uint64_t *)p;
}

static inline uint16_t get_le16(const uint8_t *p)
{
    return (uint16_t)(p[0] | p[1] << 8);
}

/* Number of events whose copy has finished, given the started count wr. Falls back
 * to wr - 1 (the newest one is not trusted) when the pointers are unusable. */
static uint32_t ring_complete(const struct pc_sensor_ring *r, uint32_t wr)
{
    uint64_t base = ring_load64(r->map + CSR_OFF_BASE);
    uint64_t wptr = ring_load64(r->map + CSR_OFF_WPTR);
    if (!base || wptr < base || (wptr - base) % r->elem_size)
        return wr - 1;
    uint64_t idx = (wptr - base) / r->elem_size;
    return idx == wr % r->elem_cnt ? wr : wr - 1;
}

static int ring_init_from_map(struct pc_sensor_ring *r)
{
    r->elem_cnt = pc_load32(r->map + CSR_OFF_CNT);
    r->elem_size = pc_load32(r->map + CSR_OFF_ESZ);
    if (r->elem_cnt < 2 || r->elem_size < 0x40 || (r->elem_size & 7))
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

static int config_params(struct pc_sensor_ring *r, uint32_t type, uint64_t rate, const uint32_t p[4])
{
    if (!r || r->fd < 0)
        return -EINVAL;
    struct sensor_cfg cfg = { .type = type, .rate = rate };
    memcpy(cfg.param, p, sizeof cfg.param);
    return ioctl(r->fd, SENSOR_IOCTL_CFG, &cfg) < 0 ? -errno : 0;
}

int pc_sensor_config_als(struct pc_sensor_ring *r, uint64_t rate, uint16_t again, uint16_t atime,
                         uint16_t astep)
{
    const uint32_t p[4] = { 0, (uint32_t)again | (uint32_t)atime << 16, astep, 0 };
    return config_params(r, PC_SENSOR_ALS, rate, p);
}

int pc_sensor_config_flicker(struct pc_sensor_ring *r, uint64_t rate, uint16_t fgain, uint16_t ftime)
{
    const uint32_t p[4] = { 0, 0, 0, (uint32_t)fgain | (uint32_t)ftime << 16 };
    return config_params(r, PC_SENSOR_FLICKER, rate, p);
}

uint64_t pc_sensor_dropped(const struct pc_sensor_ring *r)
{
    return r ? r->dropped : 0;
}

/* Raw IMU scale factors used by the stock readers: +-2000 dps and +-16 g over int16,
 * times 2 (and a sign pattern for the controller). */
#define RAW_GYRO_RAD  0.0010652645f
#define RAW_ACC_MS2   0.0047900393f

static void parse_packed_imu(const uint8_t *g, const uint8_t *a, struct pc_sensor_event *ev,
                             const float sign[3])
{
    for (int i = 0; i < 3; i++) {
        ev->raw_gyro[i] = (int16_t)get_le16(g + 2 * i);
        ev->raw_acc[i] = (int16_t)get_le16(a + 2 * i);
        ev->gyro[i] = (float)ev->raw_gyro[i] * RAW_GYRO_RAD * 2.0f * sign[i];
        ev->acc[i] = (float)ev->raw_acc[i] * RAW_ACC_MS2 * 2.0f * sign[i];
    }
}

int pc_sensor_parse(const uint8_t *slot, size_t len, struct pc_sensor_event *ev)
{
    static const float ctrl_sign[3] = { -1.0f, 1.0f, -1.0f }, plain[3] = { 1.0f, 1.0f, 1.0f };

    if (!slot || !ev || len < 0x40)
        return -EINVAL;
    memset(ev, 0, sizeof *ev);
    ev->type = (int32_t)pc_get_le32(slot + 0x08);
    ev->count = pc_get_le32(slot + 0x0c);
    ev->timestamp_vivian = (int64_t)pc_get_le64(slot + 0x10);
    ev->raw = slot;

    switch (ev->type) {
    case PC_SENSOR_CONTROLLER:
    case PC_SENSOR_KEYBOARD:
        /* +0x18 id, +0x19 gyro[3], +0x1f acc[3], +0x25 temp, +0x27 / +0x28 counters, +0x2a device ts */
        ev->source = slot[0x18];
        parse_packed_imu(slot + 0x19, slot + 0x1f, ev,
                         ev->type == PC_SENSOR_CONTROLLER ? ctrl_sign : plain);
        if (ev->type == PC_SENSOR_KEYBOARD) {       /* the stock reader keeps keyboard data raw */
            memset(ev->gyro, 0, sizeof ev->gyro);
            memset(ev->acc, 0, sizeof ev->acc);
        } else {
            ev->temperature = (float)(int16_t)get_le16(slot + 0x25) / 132.48f + 25.0f;
        }
        /* +0x28 is the frame sequence (the stock driver checks it for lost controller frames),
         * +0x27 a separate sample counter the readers use for latency statistics */
        ev->index = slot[0x28];
        ev->counter = slot[0x27];
        ev->flags = slot[0x29];
        ev->timestamp_dev = (int64_t)pc_get_le64(slot + 0x2a);
        break;
    case PC_SENSOR_TRACKER:
        /* +0x18 id, +0x1a seq, +0x1c device ts, +0x28 gyro[3], +0x2e acc[3], +0x34 mag[3], +0x3a temp */
        ev->source = slot[0x18];
        ev->index = slot[0x1a];
        ev->timestamp_dev = (int64_t)pc_get_le64(slot + 0x1c);
        parse_packed_imu(slot + 0x28, slot + 0x2e, ev, plain);
        for (int i = 0; i < 3; i++)
            ev->mag[i] = (float)((int32_t)get_le16(slot + 0x34 + 2 * i) - 0x8000) / 10.24f;
        ev->temperature = (float)(int16_t)get_le16(slot + 0x3a) / 132.48f + 25.0f;
        break;
    case PC_SENSOR_ACC:
    case PC_SENSOR_GYRO:
        ev->temperature = pc_get_f32(slot + 0x24);
        /* fall through */
    case PC_SENSOR_MAG:
        for (int i = 0; i < 3; i++)
            ev->xyz[i] = pc_get_f32(slot + 0x18 + 4 * i);
        ev->index = pc_get_le64(slot + 0x30);
        break;
    default:
        break;                  /* ALS / flicker: use the accessors below; others: raw only */
    }
    return 0;
}

int pc_sensor_als_raw(const struct pc_sensor_event *ev, struct pc_als_raw *out)
{
    if (!ev || !out || !ev->raw || ev->type != PC_SENSOR_ALS)
        return -EINVAL;
    const uint8_t *s = ev->raw;
    out->again = get_le16(s + 0x18);
    out->atime = get_le16(s + 0x1a);
    out->astep = get_le16(s + 0x1c);
    out->value = pc_get_f32(s + 0x20);
    out->aux = pc_get_le64(s + 0x28);
    for (int i = 0; i < 13; i++)
        out->channel[i] = get_le16(s + 0x30 + 2 * i);
    out->status = pc_get_le32(s + 0x4c);
    return 0;
}

int pc_sensor_flicker_sample(const struct pc_sensor_event *ev, unsigned i, struct pc_flicker_sample *out)
{
    if (!ev || !out || !ev->raw || ev->type != PC_SENSOR_FLICKER || i >= ev->count ||
        0x18 + 10 * (size_t)(i + 1) > PC_SENSOR_SLOT_SIZE)
        return -EINVAL;
    const uint8_t *s = ev->raw + 0x18 + 10 * (size_t)i;
    out->raw = get_le16(s);
    out->gain = get_le16(s + 2);
    out->ftime = get_le16(s + 4);
    out->rsv = get_le16(s + 6);
    out->status = s[8];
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
        if ((int32_t)(ring_complete(r, wr) - k) < 0)    /* count k not complete yet */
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
