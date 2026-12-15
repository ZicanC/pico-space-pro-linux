/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: Vivian address space and AP DMA helpers.
 * Specification: docs/device-spec.md section 4 (V map), section 1 "DMA
 * 规则" and 6.2 (fixed-width index accesses), 9.1 (IOVA window check),
 * 14.3 N3 (symbol registration). Interface: vivian-vspace.h.
 *
 * V is a 2^64 container ("vivian.v") holding the RAM regions of spec 4
 * (priority 0), the I/O regions registered by their owning modules
 * (priority 0) and a background I/O region (priority -1) that reads 0,
 * drops writes and reports "vmiss" once per 4 KiB page.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/pci/pci_device.h"
#include "vivian-ep.h"
#include "vivian-vspace.h"


typedef struct VivianVRamDesc {
    const char *name;
    uint64_t va;
    uint64_t size;
} VivianVRamDesc;

/* RAM regions of spec 4 (the I/O regions belong to mbox, pm, rsc and lq). */
static const VivianVRamDesc vivian_vram[] = {
    { "dsp-log",  VIVIAN_V_DSP_LOG,  0x200000 },
    { "sh-sram",  VIVIAN_V_SH_SRAM,  0x20000 },
    { "sh-ddr",   VIVIAN_V_SH_DDR,   0x200000 },
    { "hdma-xfer", VIVIAN_V_HDMA_XFER, VIVIAN_V_HDMA_XFER_SIZE },
    { "dfx",      VIVIAN_V_DFX,      0x400000 },
    { "hdma-ll",  VIVIAN_V_HDMA_LL,  0x100000 },
    { "a55-shm",  VIVIAN_V_A55_SHM,  VIVIAN_V_A55_SHM_SIZE },
    { "sh-rsc",   VIVIAN_V_SH_RSC,   0x700000 },
    { "lq-buf",   VIVIAN_V_LQ_BUF,   VIVIAN_V_LQ_BUF_SIZE },
};
#define VIVIAN_NUM_VRAM ARRAY_SIZE(vivian_vram)

typedef struct VivianVIo {
    uint64_t va;
    MemoryRegion *mr;
} VivianVIo;

struct VivianVSpace {
    VivianEPState *s;
    bool realized;
    MemoryRegion root;                  /* "vivian.v", 2^64 container */
    MemoryRegion background;            /* vmiss, priority -1 */
    MemoryRegion ram[VIVIAN_NUM_VRAM];
    AddressSpace *as;                   /* over root, g_new'd (RCU destroy) */
    GArray *io;                         /* VivianVIo: registered I/O regions */
    GArray *io_early;                   /* VivianVIo: registered before realize */
};

VivianVSpace *vivian_vspace_new(VivianEPState *s)
{
    VivianVSpace *vs = g_new0(VivianVSpace, 1);

    vs->s = s;
    vs->io = g_array_new(false, true, sizeof(VivianVIo));
    vs->io_early = g_array_new(false, true, sizeof(VivianVIo));
    return vs;
}

/* ------------------------------------------------- vmiss background */

static void vmiss(VivianVSpace *vs, hwaddr va, unsigned size, bool is_write)
{
    g_autofree char *key = g_strdup_printf("vmiss:%" PRIx64,
                                           (uint64_t)va >> 12);

    if (vivian_log_once(vs->s->log, key)) {
        VLOG_X(vs->s->log, VIVIAN_STREAM_IATU, "vmiss",
               "va=0x%" PRIx64 " dir=%c size=%u", (uint64_t)va,
               is_write ? 'W' : 'R', size);
    }
}

static uint64_t vmiss_read(void *opaque, hwaddr addr, unsigned size)
{
    vmiss(opaque, addr, size, false);
    return 0;
}

static void vmiss_write(void *opaque, hwaddr addr, uint64_t val,
                        unsigned size)
{
    vmiss(opaque, addr, size, true);
}

/* frame-unlock gate (vivian-par.h): reached through an iATU alias of a BAR */
static bool vmiss_accepts(void *opaque, hwaddr addr, unsigned size,
                          bool is_write, MemTxAttrs attrs)
{
    VivianVSpace *vs = opaque;

    return vivian_ep_mmio_accepts(vs->s);
}

static const MemoryRegionOps vmiss_ops = {
    .read = vmiss_read,
    .write = vmiss_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8,
               .unaligned = true, .accepts = vmiss_accepts },
    .impl = { .min_access_size = 1, .max_access_size = 8 },
};

/* ------------------------------------------------------- lifecycle */

static bool ranges_overlap64(uint64_t a, uint64_t alen, uint64_t b,
                             uint64_t blen)
{
    return a < b + blen && b < a + alen;
}

static void vspace_map_io(VivianVSpace *vs, uint64_t va, MemoryRegion *mr)
{
    uint64_t size = memory_region_size(mr);
    VivianVIo e = { .va = va, .mr = mr };
    unsigned i;

    for (i = 0; i < VIVIAN_NUM_VRAM; i++) {
        if (ranges_overlap64(va, size, vivian_vram[i].va,
                             vivian_vram[i].size)) {
            VLOG_X(vs->s->log, VIVIAN_STREAM_MODEL, "vspace-overlap",
                   "va=0x%" PRIx64 " size=0x%" PRIx64 " with=%s", va, size,
                   vivian_vram[i].name);
        }
    }
    for (i = 0; i < vs->io->len; i++) {
        VivianVIo *o = &g_array_index(vs->io, VivianVIo, i);
        if (ranges_overlap64(va, size, o->va, memory_region_size(o->mr))) {
            VLOG_X(vs->s->log, VIVIAN_STREAM_MODEL, "vspace-overlap",
                   "va=0x%" PRIx64 " size=0x%" PRIx64 " with=0x%" PRIx64,
                   va, size, o->va);
        }
    }
    /* reached from the BAR fallback MMIO of the same device, see header */
    mr->disable_reentrancy_guard = true;
    memory_region_add_subregion(&vs->root, va, mr);
    g_array_append_val(vs->io, e);
}

bool vivian_vspace_realize(VivianVSpace *vs, Error **errp)
{
    Object *owner = OBJECT(vs->s);
    unsigned i;

    memory_region_init(&vs->root, owner, "vivian.v", UINT64_MAX);
    memory_region_init_io(&vs->background, owner, &vmiss_ops, vs,
                          "vivian.v.vmiss", UINT64_MAX);
    vs->background.disable_reentrancy_guard = true;
    memory_region_add_subregion_overlap(&vs->root, 0, &vs->background, -1);
    for (i = 0; i < VIVIAN_NUM_VRAM; i++) {
        g_autofree char *name = g_strdup_printf("vivian.v.%s",
                                                vivian_vram[i].name);
        if (!memory_region_init_ram(&vs->ram[i], owner, name,
                                    vivian_vram[i].size, errp)) {
            return false;
        }
        memory_region_add_subregion(&vs->root, vivian_vram[i].va,
                                    &vs->ram[i]);
    }
    vs->as = g_new0(AddressSpace, 1);
    address_space_init(vs->as, &vs->root, "vivian-v");
    vs->realized = true;
    for (i = 0; i < vs->io_early->len; i++) {
        VivianVIo *e = &g_array_index(vs->io_early, VivianVIo, i);
        vspace_map_io(vs, e->va, e->mr);
    }
    g_array_set_size(vs->io_early, 0);
    return true;
}

void vivian_vspace_reset(VivianVSpace *vs)
{
    /* Vivian memory survives AP resets and link cycles (spec 1.1) */
}

void vivian_vspace_unrealize(VivianVSpace *vs)
{
    if (vs && vs->as) {
        address_space_destroy_free(vs->as);
        vs->as = NULL;
    }
}

void vivian_vspace_free(VivianVSpace *vs)
{
    if (!vs) {
        return;
    }
    /* the MemoryRegions are QOM children of the device, already finalized */
    vivian_vspace_unrealize(vs);
    g_array_free(vs->io, true);
    g_array_free(vs->io_early, true);
    g_free(vs);
}

/* --------------------------------------------------- address space */

MemoryRegion *vivian_vspace_root(VivianVSpace *vs)
{
    return vs->realized ? &vs->root : NULL;
}

AddressSpace *vivian_vspace_as(VivianVSpace *vs)
{
    return vs->as;
}

void vivian_vspace_add_io(VivianVSpace *vs, uint64_t va, MemoryRegion *mr)
{
    if (!vs->realized) {
        VivianVIo e = { .va = va, .mr = mr };
        g_array_append_val(vs->io_early, e);
        return;
    }
    vspace_map_io(vs, va, mr);
}

void *vivian_vspace_ram_ptr(VivianVSpace *vs, uint64_t va, uint64_t len)
{
    unsigned i;

    if (!vs->realized) {
        return NULL;
    }
    for (i = 0; i < VIVIAN_NUM_VRAM; i++) {
        const VivianVRamDesc *d = &vivian_vram[i];
        if (va >= d->va && len <= d->size && va - d->va <= d->size - len) {
            return (uint8_t *)memory_region_get_ram_ptr(&vs->ram[i]) +
                   (va - d->va);
        }
    }
    return NULL;
}

void *vivian_vspace_ram_span(VivianVSpace *vs, uint64_t va, uint64_t maxlen,
                             uint64_t *span)
{
    uint64_t gap = UINT64_MAX - va;     /* bytes to the next region above */
    unsigned i;

    for (i = 0; vs->realized && i < VIVIAN_NUM_VRAM; i++) {
        const VivianVRamDesc *d = &vivian_vram[i];

        if (va >= d->va && va - d->va < d->size) {
            *span = MIN(maxlen, d->size - (va - d->va));
            return (uint8_t *)memory_region_get_ram_ptr(&vs->ram[i]) +
                   (va - d->va);
        }
        if (d->va > va) {
            gap = MIN(gap, d->va - va);
        }
    }
    *span = MIN(maxlen, MAX(gap, 1));
    return NULL;
}

MemTxResult vivian_vspace_read(VivianVSpace *vs, uint64_t va, void *buf,
                               uint64_t len)
{
    if (!vs->as) {
        memset(buf, 0, len);
        return MEMTX_DECODE_ERROR;
    }
    return address_space_read(vs->as, va, MEMTXATTRS_UNSPECIFIED, buf, len);
}

MemTxResult vivian_vspace_write(VivianVSpace *vs, uint64_t va,
                                const void *buf, uint64_t len)
{
    if (!vs->as) {
        return MEMTX_DECODE_ERROR;
    }
    return address_space_write(vs->as, va, MEMTXATTRS_UNSPECIFIED, buf, len);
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
    } else if (vivian_addr_in_own_bar(s, addr, len)) {
        why = "self-bar";           /* would re-enter the model (fix A1) */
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
