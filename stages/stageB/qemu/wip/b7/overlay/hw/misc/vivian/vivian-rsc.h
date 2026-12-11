/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: A55 resource table, AP write decoding, status
 * sequence and the 0xa55 "table ready" trigger (docs/device-spec.md 8).
 * Owner: VIRTIO. Status: IMPLEMENTED.
 *
 * Table: V:0x2_1250_0000, 8 KiB, I/O region + backing buffer registered
 * here with vivian_vspace_add_io(); 1/2/4/8-byte accesses (unaligned ones
 * are served and flagged "X rsc rsc-unaligned"). Every AP access is logged
 * "A rsc R|W rsc+0x.. size val sym=<field>[+0xoff][,<field>..] [val=ap:..]"
 * (val= only for the vring/bufs DMA address fields) and writes are decoded:
 *   status (0x170) -> "S rsc vdev-status from= to=", 0 = "S rsc vdev-reset"
 *     (vq stopped, AP addresses forgotten, V->AP FIFO dropped); transitions
 *     outside 0->1->3->7 (+ back to 0, 0->0, 1->1) -> "X rsc vdev-status-seq"
 *   vring[i].dma (high byte written) -> vivian_dma_register("ap:vring<i>")
 *     then "S rsc vq-setup q= ring=ap:vring<i> num= align="; vring[i]
 *     num/align differing from 0x174/0x178 -> "X rsc vq-geom"
 *   bufs_dma (0x1c0, high byte written) -> vivian_dma_register("ap:rpmsgbuf",
 *     size = bufs_len (0x1d8), slot 1024)
 *   DRIVER_OK (bit 2 newly set) with vrings + bufs -> "S rsc vdev-ready bufs=
 *     ap:rpmsgbuf len= num= align=", vivian_vq_start(); otherwise
 *     "X rsc vdev-incomplete missing=..". The model never writes 0x170 except
 *     when (re)publishing the template.
 * Publication (spec 8.4): template written at QEMU reset and at the start of
 * every link cycle ("S rsc rsc-publish cycle= chans=template|dt").
 *
 * 0xa55 (spec 8.5), once per link cycle, through vivian_ipc_notify(0xa55):
 *   gate vec11 (default): handshake memory mode ready AND a masked->unmasked
 *     transition of vector 11 seen since the last link down AND vector 11
 *     unmasked now; if the gate is still closed a55-vec11-timeout ms after
 *     memory mode became ready: "X rsc a55-gate-timeout", hs behaviour.
 *   gate hs: memory mode ready.
 *   -> "S rsc a55 state=sent path=irq|sync" (path by the vector-11 mask at
 *     write time); consumption (ring 2 r == w, vivian_ipc_consumed(0)) is
 *     checked before every later action (table access, mask event, retry)
 *     -> "S rsc a55 state=consumed path=..": irq if the vector was unmasked
 *     by then, sync if it was consumed while still masked; not consumed 2 s
 *     after sending -> MSI 11 re-sent only ("S rsc a55 state=msi-retry n="),
 *     at most 30 times; quiet window: from consumption until a non-zero
 *     status is seen, no MSI 11 and no ring-2 write (vq notifications held,
 *     vivian_rsc_vq_notify_allowed()). The MSI-11 expiry rule (pending
 *     vector 11 dropped when ring 2 is consumed) is installed here with
 *     vivian_msi_set_expiry() and shared with vivian-vq.
 * Uses: vivian-ipc (ready notifier, notify, consumed, msi_resend),
 * vivian-ep (msi mask notifier for vector 11, link notifier, expiry),
 * vivian-vspace (I/O registration, DMA symbol registration),
 * vivian-vq (start/stop/notify_flush), vivian-rpmsg (flush on vdev reset).
 */

#ifndef HW_MISC_VIVIAN_RSC_H
#define HW_MISC_VIVIAN_RSC_H

#include "vivian-types.h"

/* Field offsets of entry 0 (spec 8.2), little-endian. */
#define VIVIAN_RSC_CVDEV_CNT        0x000   /* s32 = 1 */
#define VIVIAN_RSC_CHAN_NUM         0x008   /* s32 = 4 (AP limit 9) */
#define VIVIAN_RSC_SHM_PHYS         0x010   /* u64 */
#define VIVIAN_RSC_SHM_SIZE         0x018   /* u64 */
#define VIVIAN_RSC_PEER_DOMAIN      0x020   /* u32 = 4 */
#define VIVIAN_RSC_PEER_IPC_EP      0x024
#define VIVIAN_RSC_PEER_TX_CHAN     0x028   /* u32 = 0: AP rx (4,0) */
#define VIVIAN_RSC_PEER_RX_CHAN     0x02c   /* u32 = 0: AP kick (2,0) */
#define VIVIAN_RSC_CHANS            0x030   /* 4 x {char name[32]; u32 src, dst} */
#define VIVIAN_RSC_CHAN_STRIDE      0x28
#define VIVIAN_RSC_STATUS           0x170   /* u8, AP owned, never written by the model */
#define VIVIAN_RSC_VIVIAN_STATUS    0x171
#define VIVIAN_RSC_NUM              0x174   /* u32 = 0x200 */
#define VIVIAN_RSC_ALIGN            0x178   /* u32 = 0x10 */
#define VIVIAN_RSC_VRING0           0x180   /* {u64 dma, da, va; u32 num, align} */
#define VIVIAN_RSC_VRING_STRIDE     0x20
#define VIVIAN_RSC_BUFS_DMA         0x1c0   /* u64 */
#define VIVIAN_RSC_BUFS_LEN         0x1d8   /* u32 */
#define VIVIAN_RSC_SLAVE_BRPC_SHM   0x1f0   /* u64 */
#define VIVIAN_RSC_ENTRY_STRIDE_AP  0x378
#define VIVIAN_RSC_SIZE             0x2000

/* What the AP configured, valid once vdev-ready was logged. */
typedef struct VivianVdevInfo {
    uint32_t num;               /* vring entries (as written to vring[i].num) */
    uint32_t align;             /* vring alignment (vring[i].align) */
    uint64_t vring_dma[2];      /* vq0 = AP input, vq1 = AP output */
    uint64_t bufs_dma;
    uint32_t bufs_len;
    unsigned peer_tx_chan;      /* (4, x) used for V->AP notifications */
    unsigned peer_rx_chan;      /* (2, x) used for AP->V kicks */
} VivianVdevInfo;

VivianRsc *vivian_rsc_new(VivianEPState *s);
bool vivian_rsc_realize(VivianRsc *rsc, Error **errp);
void vivian_rsc_reset(VivianRsc *rsc);  /* publishes the template (spec 8.4) */
/* unrealize: stop the 0xa55 / gate timers (safe on a never-realized module) */
void vivian_rsc_stop_timers(VivianRsc *rsc);
void vivian_rsc_free(VivianRsc *rsc);

/* (Re)publish: template fields rewritten, 0x170 and 0x180..0x1df zeroed. */
void vivian_rsc_publish(VivianRsc *rsc);
/* Current status byte as last written by the AP. */
uint8_t vivian_rsc_status(VivianRsc *rsc);
/* true and *out filled when the vdev is ready (DRIVER_OK accepted). */
bool vivian_rsc_vdev_info(VivianRsc *rsc, VivianVdevInfo *out);
/* Template channel numbers (kick / notify), valid at any time. */
unsigned vivian_rsc_peer_rx_chan(VivianRsc *rsc);
unsigned vivian_rsc_peer_tx_chan(VivianRsc *rsc);
/* "irq", "sync" or NULL (0xa55 not sent in this cycle). */
const char *vivian_rsc_a55_path(VivianRsc *rsc);
/* Hook "a55-gate vec11|hs" (registered here): must precede the link cycle. */
void vivian_rsc_set_a55_gate_hs(VivianRsc *rsc, bool hs);
/*
 * false while ring 2 must stay silent: 0xa55 sent but the quiet window not
 * yet over (spec 8.5 rules 5 and 7). vivian-vq holds its notifications and
 * is flushed (vivian_vq_notify_flush) when the window ends.
 */
bool vivian_rsc_vq_notify_allowed(VivianRsc *rsc);

#endif /* HW_MISC_VIVIAN_RSC_H */
