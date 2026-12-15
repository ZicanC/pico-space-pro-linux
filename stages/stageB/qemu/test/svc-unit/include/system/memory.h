/* SPDX-License-Identifier: GPL-2.0-or-later */
/* svc-unit: just enough of the memory API for an I/O region the test can call. */
#ifndef SVCU_MEMORY_H
#define SVCU_MEMORY_H
#include "exec/hwaddr.h"
#include "qom/object.h"
typedef enum { DEVICE_NATIVE_ENDIAN, DEVICE_BIG_ENDIAN, DEVICE_LITTLE_ENDIAN } device_endian;
typedef uint32_t MemTxResult;
typedef struct MemTxAttrs { unsigned int unspecified:1; } MemTxAttrs;
#define MEMTX_OK 0
#define MEMTX_ERROR (1U << 0)
#define MEMTX_DECODE_ERROR (1U << 1)
typedef struct MemoryRegionOps {
    uint64_t (*read)(void *opaque, hwaddr addr, unsigned size);
    void (*write)(void *opaque, hwaddr addr, uint64_t data, unsigned size);
    device_endian endianness;
    struct {
        unsigned min_access_size, max_access_size;
        bool unaligned;
        /* frame-unlock gate (vivian-par.h); the tests call read/write directly */
        bool (*accepts)(void *opaque, hwaddr addr, unsigned size, bool is_write,
                        MemTxAttrs attrs);
    } valid, impl;
} MemoryRegionOps;
typedef struct MemoryRegion {
    const MemoryRegionOps *ops;
    void *opaque;
    uint64_t size;
    const char *name;
    bool disable_reentrancy_guard;
} MemoryRegion;
typedef struct AddressSpace {
    int dummy;
} AddressSpace;
void memory_region_init_io(MemoryRegion *mr, Object *owner,
                           const MemoryRegionOps *ops, void *opaque,
                           const char *name, uint64_t size);
#endif
