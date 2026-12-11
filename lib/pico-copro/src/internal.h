/* internal.h - shared helpers, not part of the public API. */
#ifndef PICO_COPRO_INTERNAL_H
#define PICO_COPRO_INTERNAL_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "literpc.h"

void pc_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

static inline void pc_put_le32(void *p, uint32_t v)
{
    uint8_t *b = p;
    b[0] = (uint8_t)v; b[1] = (uint8_t)(v >> 8); b[2] = (uint8_t)(v >> 16); b[3] = (uint8_t)(v >> 24);
}

static inline uint32_t pc_get_le32(const void *p)
{
    const uint8_t *b = p;
    return (uint32_t)b[0] | (uint32_t)b[1] << 8 | (uint32_t)b[2] << 16 | (uint32_t)b[3] << 24;
}

static inline uint64_t pc_get_le64(const void *p)
{
    return (uint64_t)pc_get_le32(p) | (uint64_t)pc_get_le32((const uint8_t *)p + 4) << 32;
}

static inline double pc_get_f64(const void *p)
{
    uint64_t u = pc_get_le64(p);
    double d;
    memcpy(&d, &u, sizeof d);
    return d;
}

static inline float pc_get_f32(const void *p)
{
    uint32_t u = pc_get_le32(p);
    float f;
    memcpy(&f, &u, sizeof f);
    return f;
}

/* Barriers matching the vendor code (dmb oshld / dmb oshst): the producer is a
 * different SoC behind PCIe, so outer-shareable barriers are used on arm64. */
static inline void pc_rmb(void)
{
#if defined(__aarch64__)
    __asm__ __volatile__("dmb oshld" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
#endif
}

static inline void pc_wmb(void)
{
#if defined(__aarch64__)
    __asm__ __volatile__("dmb oshst" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
}

static inline uint32_t pc_load32(const volatile void *p)
{
    return *(const volatile uint32_t *)p;
}

static inline void pc_store32(volatile void *p, uint32_t v)
{
    *(volatile uint32_t *)p = v;
}

/* Copy from/to shared memory with aligned 64-bit accesses only. COPRO queues are
 * mapped as device memory, where unaligned or pair accesses may fault, so plain
 * memcpy is avoided on that side. len and the shared pointer must be 8-byte aligned. */
static inline void pc_copy_from_shm(void *dst, const volatile void *src, size_t len)
{
    const volatile uint64_t *s = src;        /* shared side: aligned 64-bit loads only */
    uint8_t *d = dst;                        /* caller side: any alignment */
    for (size_t i = 0; i < len / 8; i++) {
        uint64_t v = s[i];
        memcpy(d + 8 * i, &v, 8);
    }
}

static inline void pc_copy_to_shm(volatile void *dst, const void *src, size_t len)
{
    volatile uint64_t *d = dst;              /* shared side: aligned 64-bit stores only */
    const uint8_t *s = src;                  /* caller side: any alignment */
    for (size_t i = 0; i < len / 8; i++) {
        uint64_t v;
        memcpy(&v, s + 8 * i, 8);
        d[i] = v;
    }
}

/* literpc internals exposed for tests */
int  pc_lrpc_find_ctrldev_id(enum literpc_domain_id domain);
int  pc_lrpc_find_eptdev_id(int ctrl_id, const char *ept_name);
void pc_lrpc_pack(uint8_t *buf, uint32_t dst, uint8_t seqno, const void *data, uint32_t len);

/* test / advanced helpers */
void  *pc_lq_attach(void *mem, const char *name, uint32_t e_sz, uint32_t e_cnt);
size_t pc_lq_map_size(uint32_t e_sz, uint32_t e_cnt);
struct pc_sensor_ring;
struct pc_sensor_ring *pc_sensor_attach(void *mem, size_t size);

/* Tests: replace the LiteRPC transport of the tracking / service clients. The function gets
 * the request and fills the reply (*rsp_len = capacity on entry, bytes written on return). */
typedef int (*pc_test_transport_fn)(const uint8_t *req, uint32_t len, uint8_t *rsp, uint32_t *rsp_len);
void pc_service_set_test_transport(pc_test_transport_fn fn);

/* Path building with truncation check: 0 on success, -ENAMETOOLONG if it did not fit. */
#define PC_PATH_MAX 1024
int pc_path(char *buf, size_t len, const char *fmt, ...) __attribute__((format(printf, 3, 4)));

#endif
