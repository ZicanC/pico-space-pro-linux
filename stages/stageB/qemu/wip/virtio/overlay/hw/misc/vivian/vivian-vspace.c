/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: Vivian address space and AP DMA helpers.
 * Specification: docs/device-spec.md section 4 (V map), section 1 "DMA
 * 规则" and 6.2 (fixed-width index accesses), 9.1 (IOVA window check),
 * 14.3 N3 (symbol registration).
 *
 * Status: the AP DMA helpers are implemented (shared by every layer);
 * the V container, RAM regions, I/O registration and V accessors are stubs
 * to be implemented by CORE.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/pci/pci_device.h"
#include "vivian-ep.h"
#include "vivian-vspace.h"

#define MOD "vivian-vspace"

struct VivianVSpace {
    VivianEPState *s;
};

VivianVSpace *vivian_vspace_new(VivianEPState *s)
{
    VivianVSpace *vs = g_new0(VivianVSpace, 1);

    vs->s = s;
    return vs;
}

bool vivian_vspace_realize(VivianVSpace *vs, Error **errp)
{
    return true;
}

void vivian_vspace_reset(VivianVSpace *vs)
{
}

void vivian_vspace_free(VivianVSpace *vs)
{
    g_free(vs);
}

/* ------------------------------------------------- address space: STUB */

MemoryRegion *vivian_vspace_root(VivianVSpace *vs)
{
    vivian_log_unimpl(vs->s->log, MOD, "root");
    return NULL;
}

AddressSpace *vivian_vspace_as(VivianVSpace *vs)
{
    vivian_log_unimpl(vs->s->log, MOD, "as");
    return NULL;
}

void vivian_vspace_add_io(VivianVSpace *vs, uint64_t va, MemoryRegion *mr)
{
    vivian_log_unimpl(vs->s->log, MOD, "add_io");
}

void *vivian_vspace_ram_ptr(VivianVSpace *vs, uint64_t va, uint64_t len)
{
    vivian_log_unimpl(vs->s->log, MOD, "ram_ptr");
    return NULL;
}

MemTxResult vivian_vspace_read(VivianVSpace *vs, uint64_t va, void *buf,
                               uint64_t len)
{
    vivian_log_unimpl(vs->s->log, MOD, "read");
    memset(buf, 0, len);
    return MEMTX_DECODE_ERROR;
}

MemTxResult vivian_vspace_write(VivianVSpace *vs, uint64_t va,
                                const void *buf, uint64_t len)
{
    vivian_log_unimpl(vs->s->log, MOD, "write");
    return MEMTX_DECODE_ERROR;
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
