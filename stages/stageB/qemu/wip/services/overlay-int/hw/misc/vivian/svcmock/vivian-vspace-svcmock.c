/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: PRIVATE MOCK of vivian-vspace for the SERVICES
 * layer tests (qemu/wip/services only; never part of the main overlay).
 *
 * Minimal working V address space so that vivian-lq can be tested before
 * CORE delivers the real module: a 64-bit container with the RAM regions of
 * docs/device-spec.md section 4, add_io(), ram_ptr(), translated read/write.
 * No vmiss background, no iATU (vivian-dw stays a stub), so the AP cannot
 * reach V through the BARs: tests read and write V with the mock-only hooks
 *   x-vspace-rd <va> <len>     -> hex of len bytes (address_space_read)
 *   x-vspace-wr <va> <hex>     -> "ok" (address_space_write)
 * which go through the same MemoryRegions (I/O ops included) the BAR
 * aliases will use. The AP DMA helpers below are a verbatim copy of the
 * implemented part of vivian-vspace.c (CORE).
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/pci/pci_device.h"
#include "../vivian-ep.h"
#include "../vivian-hooks.h"
#include "../vivian-vspace.h"

#define MOD "vivian-vspace-svcmock"

static const struct {
    uint64_t va, size;
    const char *name;
} svcmock_ram[] = {
    { VIVIAN_V_DSP_LOG, 0x200000, "dsp-log" },
    { VIVIAN_V_SH_SRAM, 0x20000, "sh-sram" },
    { VIVIAN_V_SH_DDR, 0x200000, "sh-ddr" },
    { VIVIAN_V_DFX, 0x400000, "dfx" },
    { VIVIAN_V_HDMA_LL, 0x100000, "hdma-ll" },
    { VIVIAN_V_A55_SHM, VIVIAN_V_A55_SHM_SIZE, "a55-shm" },
    { VIVIAN_V_SH_RSC, 0x700000, "sh-rsc" },
    { VIVIAN_V_LQ_BUF, VIVIAN_V_LQ_BUF_SIZE, "lq-buf" },
};
#define SVCMOCK_NRAM ARRAY_SIZE(svcmock_ram)

struct VivianVSpace {
    VivianEPState *s;
    bool realized;
    MemoryRegion root;
    AddressSpace as;
    MemoryRegion ram[SVCMOCK_NRAM];
};

static void hook_rd(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianVSpace *vs = opaque;
    unsigned long long va, len;
    g_autofree uint8_t *buf = NULL;
    GString *s;
    uint64_t i;

    if (sscanf(args, "%llx %llx", &va, &len) != 2 || !len || len > 4096) {
        vivian_hook_reply(ctx, "usage: x-vspace-rd <va hex> <len hex <= 0x1000>");
        return;
    }
    buf = g_malloc0(len);
    if (vivian_vspace_read(vs, va, buf, len) != MEMTX_OK) {
        vivian_hook_reply(ctx, "error");
        return;
    }
    s = g_string_new(NULL);
    for (i = 0; i < len; i++) {
        g_string_append_printf(s, "%02x", buf[i]);
    }
    vivian_hook_reply_data(ctx, s->str, s->len);
    g_string_free(s, true);
}

static void hook_wr(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianVSpace *vs = opaque;
    unsigned long long va;
    char hex[2 * 4096 + 1];
    size_t hl, i;
    uint8_t buf[4096];

    if (sscanf(args, "%llx %8192s", &va, hex) != 2) {
        vivian_hook_reply(ctx, "usage: x-vspace-wr <va hex> <hex bytes>");
        return;
    }
    hl = strlen(hex);
    if (hl % 2) {
        vivian_hook_reply(ctx, "bad-hex");
        return;
    }
    for (i = 0; i < hl / 2; i++) {
        int hi = g_ascii_xdigit_value(hex[2 * i]);
        int lo = g_ascii_xdigit_value(hex[2 * i + 1]);
        if (hi < 0 || lo < 0) {
            vivian_hook_reply(ctx, "bad-hex");
            return;
        }
        buf[i] = hi << 4 | lo;
    }
    vivian_hook_reply(ctx, "%s", vivian_vspace_write(vs, va, buf, hl / 2) ==
                      MEMTX_OK ? "ok" : "error");
}

VivianVSpace *vivian_vspace_new(VivianEPState *s)
{
    VivianVSpace *vs = g_new0(VivianVSpace, 1);

    vs->s = s;
    return vs;
}

bool vivian_vspace_realize(VivianVSpace *vs, Error **errp)
{
    Object *owner = OBJECT(vs->s);
    unsigned i;

    memory_region_init(&vs->root, owner, "vivian-vspace", UINT64_MAX);
    for (i = 0; i < SVCMOCK_NRAM; i++) {
        g_autofree char *n = g_strdup_printf("vivian-vspace.%s",
                                             svcmock_ram[i].name);
        if (!memory_region_init_ram(&vs->ram[i], owner, n, svcmock_ram[i].size,
                                    errp)) {
            return false;
        }
        memory_region_add_subregion(&vs->root, svcmock_ram[i].va, &vs->ram[i]);
    }
    address_space_init(&vs->as, &vs->root, "vivian-vspace");
    vivian_hooks_register(vs->s->hooks, "x-vspace-rd", hook_rd, vs,
                          "x-vspace-rd <va> <len>: read V (svcmock)");
    vivian_hooks_register(vs->s->hooks, "x-vspace-wr", hook_wr, vs,
                          "x-vspace-wr <va> <hex>: write V (svcmock)");
    VLOG_X(vs->s->log, VIVIAN_STREAM_MODEL, "mock", "mod=vivian-vspace");
    vs->realized = true;
    return true;
}

void vivian_vspace_reset(VivianVSpace *vs)
{
}

void vivian_vspace_free(VivianVSpace *vs)
{
    g_free(vs);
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
    unsigned i;

    for (i = 0; vs->realized && i < SVCMOCK_NRAM; i++) {
        if (va >= svcmock_ram[i].va && len <= svcmock_ram[i].size &&
            va - svcmock_ram[i].va <= svcmock_ram[i].size - len) {
            return (uint8_t *)memory_region_get_ram_ptr(&vs->ram[i]) +
                   (va - svcmock_ram[i].va);
        }
    }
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
