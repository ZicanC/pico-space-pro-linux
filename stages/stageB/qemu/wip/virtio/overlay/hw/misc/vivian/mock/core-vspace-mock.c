/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * PRIVATE TEST MOCK (VIRTIO layer, qemu/wip/virtio only; never merged):
 * minimal Vivian address space so the resource table I/O region can be
 * reached through BAR4. Container + vmiss background + AddressSpace; no RAM
 * regions. The AP DMA helpers below are a verbatim copy of the main
 * overlay's vivian-vspace.c (owned by CORE).
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/pci/pci_device.h"
#include "../vivian-ep.h"
#include "../vivian-vspace.h"

#define MOD "vivian-vspace-mock"

struct VivianVSpace {
    VivianEPState *s;
    MemoryRegion root;
    MemoryRegion bg;
    AddressSpace as;
    bool ready;
};

VivianVSpace *vivian_vspace_new(VivianEPState *s)
{
    VivianVSpace *vs = g_new0(VivianVSpace, 1);

    vs->s = s;
    return vs;
}

static uint64_t bg_read(void *opaque, hwaddr addr, unsigned size)
{
    VivianVSpace *vs = opaque;

    VLOG_X(vs->s->log, VIVIAN_STREAM_MODEL, "vmiss", "va=0x%" PRIx64, addr);
    return 0;
}

static void bg_write(void *opaque, hwaddr addr, uint64_t val, unsigned size)
{
    VivianVSpace *vs = opaque;

    VLOG_X(vs->s->log, VIVIAN_STREAM_MODEL, "vmiss", "va=0x%" PRIx64, addr);
}

static const MemoryRegionOps bg_ops = {
    .read = bg_read,
    .write = bg_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
    .impl = { .min_access_size = 1, .max_access_size = 8, .unaligned = true },
};

bool vivian_vspace_realize(VivianVSpace *vs, Error **errp)
{
    memory_region_init(&vs->root, OBJECT(vs->s), "vivian-vspace-mock",
                       UINT64_MAX);
    memory_region_init_io(&vs->bg, OBJECT(vs->s), &bg_ops, vs,
                          "vivian-vspace-mock.bg", UINT64_MAX);
    memory_region_add_subregion_overlap(&vs->root, 0, &vs->bg, -1);
    address_space_init(&vs->as, &vs->root, "vivian-vspace-mock");
    vs->ready = true;
    VLOG_X(vs->s->log, VIVIAN_STREAM_MODEL, "mock", "mod=vivian-vspace");
    return true;
}

void vivian_vspace_reset(VivianVSpace *vs)
{
}

void vivian_vspace_free(VivianVSpace *vs)
{
    g_free(vs);     /* mock: the AddressSpace is leaked at exit */
}

MemoryRegion *vivian_vspace_root(VivianVSpace *vs)
{
    return &vs->root;
}

AddressSpace *vivian_vspace_as(VivianVSpace *vs)
{
    return &vs->as;
}

void vivian_vspace_add_io(VivianVSpace *vs, uint64_t va, MemoryRegion *mr)
{
    memory_region_add_subregion(&vs->root, va, mr);
}

void *vivian_vspace_ram_ptr(VivianVSpace *vs, uint64_t va, uint64_t len)
{
    return NULL;
}

MemTxResult vivian_vspace_read(VivianVSpace *vs, uint64_t va, void *buf,
                               uint64_t len)
{
    return address_space_read(&vs->as, va, MEMTXATTRS_UNSPECIFIED, buf, len);
}

MemTxResult vivian_vspace_write(VivianVSpace *vs, uint64_t va,
                                const void *buf, uint64_t len)
{
    return address_space_write(&vs->as, va, MEMTXATTRS_UNSPECIFIED, buf, len);
}

/* ------------------------------------------------- AP DMA: IMPLEMENTED */

static bool dma_allowed(VivianEPState *s, uint64_t addr, uint64_t len,
                        const char *who)
{
    const char *why = NULL;
    VivianStr b;

    if (s->forced_down) {
        why = "link-down";
    } else if (!vivian_bus_master(s)) {
        why = "bme-off";
    }
    if (why) {
        VLOG_X(s->log, VIVIAN_STREAM_PCI, "dma-drop",
               "why=%s addr=%s len=0x%" PRIx64 " who=%s", why,
               vivian_log_ap_addr(s->log, addr, &b), len, who ? who : "-");
        return false;
    }
    return true;
}

static bool dma_check(VivianEPState *s, MemTxResult r, uint64_t addr,
                      uint64_t len, const char *who)
{
    VivianStr b;

    if (r == MEMTX_OK) {
        return true;
    }
    VLOG_X(s->log, VIVIAN_STREAM_PCI, "dma-fail",
           "addr=%s len=0x%" PRIx64 " who=%s res=0x%x",
           vivian_log_ap_addr(s->log, addr, &b), len, who ? who : "-", r);
    return false;
}

bool vivian_dma_read(VivianEPState *s, uint64_t addr, void *buf, uint64_t len,
                     const char *who)
{
    if (!dma_allowed(s, addr, len, who)) {
        return false;
    }
    return dma_check(s, pci_dma_read(PCI_DEVICE(s), addr, buf, len), addr,
                     len, who);
}

bool vivian_dma_write(VivianEPState *s, uint64_t addr, const void *buf,
                      uint64_t len, const char *who)
{
    if (!dma_allowed(s, addr, len, who)) {
        return false;
    }
    return dma_check(s, pci_dma_write(PCI_DEVICE(s), addr, buf, len), addr,
                     len, who);
}

#define VIVIAN_DMA_LDST(bits, ldf, stf)                                     \
bool vivian_dma_ld##bits(VivianEPState *s, uint64_t addr,                  \
                         uint##bits##_t *val, const char *who)             \
{                                                                          \
    *val = 0;                                                              \
    if (!dma_allowed(s, addr, bits / 8, who)) {                            \
        return false;                                                      \
    }                                                                      \
    return dma_check(s, ldf(PCI_DEVICE(s), addr, val,                      \
                            MEMTXATTRS_UNSPECIFIED), addr, bits / 8, who); \
}                                                                          \
bool vivian_dma_st##bits(VivianEPState *s, uint64_t addr,                  \
                         uint##bits##_t val, const char *who)              \
{                                                                          \
    if (!dma_allowed(s, addr, bits / 8, who)) {                            \
        return false;                                                      \
    }                                                                      \
    return dma_check(s, stf(PCI_DEVICE(s), addr, val,                      \
                            MEMTXATTRS_UNSPECIFIED), addr, bits / 8, who); \
}

VIVIAN_DMA_LDST(16, lduw_le_pci_dma, stw_le_pci_dma)
VIVIAN_DMA_LDST(32, ldl_le_pci_dma, stl_le_pci_dma)
VIVIAN_DMA_LDST(64, ldq_le_pci_dma, stq_le_pci_dma)

void vivian_dma_register(VivianEPState *s, const char *sym, uint64_t addr,
                         uint64_t size, uint64_t slot, const char *who)
{
    if (sym && *sym) {
        vivian_log_sym_set(s->log, sym, addr, size, slot);
    }
    if (addr < VIVIAN_IOVA_LO || addr + size > VIVIAN_IOVA_HI ||
        addr + size < addr) {
        g_autofree char *key = g_strdup_printf("iova:%s", who ? who : "-");
        if (vivian_log_once(s->log, key)) {
            VLOG_X(s->log, VIVIAN_STREAM_PCI, "dma-outside-iova",
                   "addr=0x%" PRIx64 " size=0x%" PRIx64 " who=%s", addr, size,
                   who ? who : "-");
        }
    }
}
