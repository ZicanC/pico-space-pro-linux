/* SPDX-License-Identifier: GPL-2.0-or-later */
/* svc-unit: little-endian host-memory accessors (byte-wise, host independent). */
#ifndef SVCU_BSWAP_H
#define SVCU_BSWAP_H
#include <stdint.h>
static inline int lduw_le_p(const void *p)
{
    const uint8_t *b = p;
    return b[0] | b[1] << 8;
}
static inline int ldl_le_p(const void *p)
{
    const uint8_t *b = p;
    return (int)((uint32_t)b[0] | (uint32_t)b[1] << 8 | (uint32_t)b[2] << 16 |
                 (uint32_t)b[3] << 24);
}
static inline uint64_t ldq_le_p(const void *p)
{
    return (uint32_t)ldl_le_p(p) | (uint64_t)(uint32_t)ldl_le_p((const uint8_t *)p + 4) << 32;
}
static inline void stw_le_p(void *p, uint16_t v)
{
    uint8_t *b = p;
    b[0] = v; b[1] = v >> 8;
}
static inline void stl_le_p(void *p, uint32_t v)
{
    uint8_t *b = p;
    b[0] = v; b[1] = v >> 8; b[2] = v >> 16; b[3] = v >> 24;
}
static inline void stq_le_p(void *p, uint64_t v)
{
    stl_le_p(p, (uint32_t)v);
    stl_le_p((uint8_t *)p + 4, (uint32_t)(v >> 32));
}
static inline uint32_t cpu_to_le32(uint32_t v)
{
#if __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
    return v;
#else
    return __builtin_bswap32(v);
#endif
}
#endif
