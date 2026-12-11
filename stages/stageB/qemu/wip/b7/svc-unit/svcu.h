/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * svc-unit: host-side unit-test environment for the SERVICES modules of the
 * vivian-ep model (vivian-literpc, -svc-tracking, -svc-simctl, -lq).
 * The real vivian-log.c and vivian-hooks.c are linked; vivian-ep, -vspace,
 * -rpmsg and -ipc are replaced by the small mocks of mock-env.c, controlled
 * through the functions below. No QEMU, no threads, virtual clock only.
 */
#ifndef SVCU_H
#define SVCU_H

#include "qemu/osdep.h"
#include "qemu/timer.h"
#include "system/memory.h"
#include "vivian-ep.h"

#define SVCU_AP_BASE    0x40000000ULL   /* fake AP RAM for DMA */
#define SVCU_AP_SIZE    (64ULL << 20)
#define SVCU_SRAM_SIZE  0x20000ULL      /* sensor-hub SRAM at VIVIAN_V_SH_SRAM */
#define SVCU_LL_SIZE    0x10000ULL      /* V RAM at VIVIAN_V_HDMA_LL (stage B6) */
#define SVCU_XFER_SIZE  0x20000ULL      /* V RAM at VIVIAN_V_HDMA_XFER (stage B6) */
#define SVCU_BAR4_BASE  0x9000000000ULL /* fake bus address of BAR4 (stage B6) */
#define SVCU_MSI_ADDR   0x8080040ULL    /* fake MSI doorbell (stage B6) */
#define SVCU_MSI_DATA0  96              /* vector v message data = DATA0 + v */

typedef struct SvcuFrame {
    uint32_t src, dst;
    size_t len;
    uint8_t data[1100];
} SvcuFrame;

typedef struct SvcuIpc {
    unsigned chan, n;
    uint32_t w[7];
} SvcuIpc;

extern VivianEPState *svcu_s;
extern bool svcu_vram_enabled;          /* false: vivian_vspace_ram_ptr() -> NULL (CORE stub) */
extern int svcu_rpmsg_send_err;         /* != 0: vivian_rpmsg_send() fails with it */

/* environment: cfg_fn (may be NULL) edits the defaults before realize */
void svcu_init(const char *log_path, void (*cfg_fn)(VivianConfig *c));
void svcu_fini(void);
void svcu_reset(void);                  /* QEMU reset of the services */

/* clock */
void svcu_clock_step(int64_t ns);
int64_t svcu_clock(void);

/* link (runs the link notifiers like vivian-ep) */
void svcu_set_link(VivianLinkState st);
void svcu_set_bme(bool on);

/* rpmsg mock */
bool svcu_a2v(uint32_t src, uint32_t dst, const void *data, size_t len);
unsigned svcu_v2a_count(void);
const SvcuFrame *svcu_v2a_last(void);

/* ipc mock */
bool svcu_ipc_a2v(int dom, int chan, const uint32_t *w, unsigned n);
unsigned svcu_ipc_count(void);
const SvcuIpc *svcu_ipc_last(void);

/* vspace mock: V RAM (LQ buffers), I/O regions, fake AP memory */
uint8_t *svcu_vram(uint64_t va, uint64_t len);
MemoryRegion *svcu_io(uint64_t va);
uint64_t svcu_io_read(uint64_t va, unsigned size);
void svcu_io_write(uint64_t va, uint64_t val, unsigned size);
uint8_t *svcu_ap(uint64_t addr, uint64_t len);

/* MSI messages the HDMA engine asked for (stage B6) */
typedef struct SvcuMsi {
    uint64_t addr;
    uint32_t data;
    int vector;                         /* -1: no vector has this message */
} SvcuMsi;
unsigned svcu_msi_count(void);
const SvcuMsi *svcu_msi_last(void);
void svcu_msi_clear(void);

/* fake boot stage (stage B7) */
void svcu_set_msi_mask(unsigned v, bool masked);    /* runs the mask notifiers */
void svcu_mbox_manual(bool on);         /* on: a (4,6) message stays in flight ... */
void svcu_mbox_ack(void);               /* ... until the AP acknowledges it */
unsigned svcu_hs_kicks(void);           /* vivian_ipc_hs_kick() calls */

/* transcript helpers (re-read the file every call) */
int svcu_log_count(const char *substr);
/* last line containing substr (static buffer, "" if none) */
const char *svcu_log_last(const char *substr);
char *svcu_log_text(void);              /* whole file, g_free() */

/* hooks: run a command through the QMP entry; returns the reply (static) */
const char *svcu_hook(const char *line);
const char *svcu_hook_last(void);       /* last completed QMP hook reply */

#endif
