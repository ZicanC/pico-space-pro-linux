/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: Vivian address space ("V", spec section 4) and the
 * AP DMA helpers (spec 1 "DMA 规则", 6.2, 9.1).
 * Owner: CORE. Status: IMPLEMENTED (container, RAM regions, I/O
 * registration, vmiss background, V accessors, AP DMA helpers).
 *
 * V is a 64-bit QEMU container. RAM regions are plain RAM (never trapped,
 * never logged). I/O regions are MemoryRegions created and owned by the
 * module that implements them (mbox: PL320 blocks of domains 1/2/3/5, pm:
 * CPUSS page, rsc: resource table, lq: LiteQueue table page) and registered
 * here. Uncovered V addresses read 0, drop writes and log
 * "X iatu vmiss va=0x.. dir=R|W size=N" once per 4 KiB page (background
 * region at priority -1).
 * The model's own services access V RAM through host pointers
 * (vivian_vspace_ram_ptr), not through translation.
 *
 * Re-entrancy: the BAR2/BAR4 fallback MMIO of vivian-dw reaches I/O regions
 * of V through vivian_vspace_read/write() from inside an MMIO callback of the
 * same device. QEMU's per-device re-entrancy guard would block that, so
 * vivian-ep clears the guard on the BAR2/BAR4 fallback regions and
 * vivian_vspace_add_io() sets mr->disable_reentrancy_guard on registered
 * regions (an I/O handler may then itself use vivian_vspace_read/write).
 */

#ifndef HW_MISC_VIVIAN_VSPACE_H
#define HW_MISC_VIVIAN_VSPACE_H

#include "exec/hwaddr.h"
#include "system/memory.h"
#include "vivian-types.h"

/* V map (spec 4). */
#define VIVIAN_V_PLC_SCP        0x40000000ULL   /* 0x1000 I/O, mbox domain 1 */
#define VIVIAN_V_PLC_A55        0x40613000ULL   /* 0x1000 I/O, mbox domain 2 */
#define VIVIAN_V_PLC_SH0        0x40800000ULL   /* 0x1000 I/O, mbox domain 3 */
#define VIVIAN_V_PLC_SH1        0x40801000ULL   /* 0x1000 I/O, mbox domain 5 */
#define VIVIAN_V_PLC_SIZE       0x1000ULL
#define VIVIAN_V_CPUSS          0x40208000ULL   /* 0x1000 I/O, pm */
#define VIVIAN_V_CPUSS_SIZE     0x1000ULL
#define VIVIAN_V_DSP_LOG        0x201c00000ULL  /* 0x200000 RAM */
#define VIVIAN_V_SH_SRAM        0x20400000ULL   /* 0x20000 RAM */
#define VIVIAN_V_SH_DDR         0x27fc00000ULL  /* 0x200000 RAM */
#define VIVIAN_V_HDMA_XFER      0x210b00000ULL  /* 0x1500000 RAM, hdma_transfer (B6) */
#define VIVIAN_V_HDMA_XFER_SIZE 0x1500000ULL
#define VIVIAN_V_DFX            0x212000000ULL  /* 0x400000 RAM */
#define VIVIAN_V_HDMA_LL        0x212400000ULL  /* 0x100000 RAM (WR + RD) */
#define VIVIAN_V_RSC_A55        0x212500000ULL  /* 0x2000 I/O + backing, rsc */
#define VIVIAN_V_RSC_A55_SIZE   0x2000ULL
#define VIVIAN_V_A55_SHM        0x212502000ULL  /* 0xffe000 RAM */
#define VIVIAN_V_A55_SHM_SIZE   0xffe000ULL
#define VIVIAN_V_SH_RSC         0x213500000ULL  /* 0x700000 RAM (SH table + shm) */
#define VIVIAN_V_LQ_TABLE       0x213c00000ULL  /* 0x2000 I/O + backing, lq */
#define VIVIAN_V_LQ_TABLE_SIZE  0x2000ULL
#define VIVIAN_V_LQ_BUF         0x213c02000ULL  /* 0x3fe000 RAM, COPRO queues */
#define VIVIAN_V_LQ_BUF_SIZE    0x3fe000ULL

/* Real-hardware SMMU IOVA window (spec 9.1, informative check). */
#define VIVIAN_IOVA_LO          0xb0000000ULL
#define VIVIAN_IOVA_HI          0xf0000000ULL

VivianVSpace *vivian_vspace_new(VivianEPState *s);
bool vivian_vspace_realize(VivianVSpace *vs, Error **errp);
void vivian_vspace_reset(VivianVSpace *vs);     /* RAM contents are kept */
/* Device exit (unplug or failed realize): destroys the AddressSpace. */
void vivian_vspace_unrealize(VivianVSpace *vs);
void vivian_vspace_free(VivianVSpace *vs);

/* ---------------------------------------------------- address space */
/* The V container (target of the iATU aliases built by vivian-dw). */
MemoryRegion *vivian_vspace_root(VivianVSpace *vs);
/* AddressSpace over the container, for translated (fallback) accesses. */
AddressSpace *vivian_vspace_as(VivianVSpace *vs);

/*
 * Registers an I/O region at V address va (size = memory_region_size(mr)).
 * Called by the owning module in its realize; registration before
 * vivian_vspace_realize() is also accepted (the region is added when the
 * container exists). The region must not overlap RAM or another I/O region
 * ("X model vspace-overlap" is logged and the region is added anyway).
 */
void vivian_vspace_add_io(VivianVSpace *vs, uint64_t va, MemoryRegion *mr);

/*
 * Host pointer for [va, va+len) if the whole range lies in ONE RAM region,
 * else NULL. Valid until device finalize. Writers that need ordering
 * against a guest reader use smp_wmb() between payload and index stores.
 */
void *vivian_vspace_ram_ptr(VivianVSpace *vs, uint64_t va, uint64_t len);

/*
 * RAM span at va: returns the host pointer and *span = min(maxlen, bytes to
 * the end of the RAM region) when va lies in a RAM region; otherwise NULL
 * and *span = min(maxlen, bytes to the next RAM region above va). *span is
 * never 0 for maxlen > 0. Used by the HDMA engine (V side = RAM only).
 */
void *vivian_vspace_ram_span(VivianVSpace *vs, uint64_t va, uint64_t maxlen,
                             uint64_t *span);

/*
 * Translated V access through vivian_vspace_as() (RAM, I/O regions and the
 * vmiss background alike). Returns MEMTX_OK or the failure of the access.
 */
MemTxResult vivian_vspace_read(VivianVSpace *vs, uint64_t va, void *buf,
                               uint64_t len);
MemTxResult vivian_vspace_write(VivianVSpace *vs, uint64_t va, const void *buf,
                                uint64_t len);

/* ------------------------------------------- AP DMA (IMPLEMENTED) */
/*
 * Every model-initiated access to AP memory goes through these helpers
 * (spec 1 DMA rule). They:
 *   - refuse when Bus Master is off ("X dma-drop why=bme-off ...") or the
 *     link is forced down ("why=link-down"): return false, no access;
 *   - call pci_dma_read/write (or the fixed-width ld/st helpers) and check
 *     the MemTxResult; on failure log "X dma-fail addr=<sym> len=.. who=.."
 *     and return false: the caller must abort the current protocol action
 *     and not use the buffer contents;
 *   - never log successful transfers (protocol modules log decoded events).
 * who is a short tag for diagnostics (ipcbuf, vring, rpmsgbuf, lqbuf, ...).
 * Multi-byte ring indexes MUST use the fixed-width helpers and be written in
 * a separate call after the payload (spec 6.2).
 */
bool vivian_dma_read(VivianEPState *s, uint64_t addr, void *buf, uint64_t len,
                     const char *who);
bool vivian_dma_write(VivianEPState *s, uint64_t addr, const void *buf,
                      uint64_t len, const char *who);
bool vivian_dma_ld16(VivianEPState *s, uint64_t addr, uint16_t *val,
                     const char *who);
bool vivian_dma_ld32(VivianEPState *s, uint64_t addr, uint32_t *val,
                     const char *who);
bool vivian_dma_ld64(VivianEPState *s, uint64_t addr, uint64_t *val,
                     const char *who);
bool vivian_dma_st16(VivianEPState *s, uint64_t addr, uint16_t val,
                     const char *who);
bool vivian_dma_st32(VivianEPState *s, uint64_t addr, uint32_t val,
                     const char *who);
bool vivian_dma_st64(VivianEPState *s, uint64_t addr, uint64_t val,
                     const char *who);

/*
 * Registers an AP DMA address learnt from the protocol: symbol name
 * ("ap:ipcbuf", "ap:vring0", "ap:vring1", "ap:rpmsgbuf" with slot 1024,
 * "ap:lqbuf") for transcript symbolization (N3/N15), and the informative
 * IOVA-window check: "X dma-outside-iova addr=0x.. who=<who>" once per who
 * when [addr, addr+size) is not inside [0xb000_0000, 0xf000_0000).
 * Call before logging the line that introduces the address.
 */
void vivian_dma_register(VivianEPState *s, const char *sym, uint64_t addr,
                         uint64_t size, uint64_t slot, const char *who);

#endif /* HW_MISC_VIVIAN_VSPACE_H */
