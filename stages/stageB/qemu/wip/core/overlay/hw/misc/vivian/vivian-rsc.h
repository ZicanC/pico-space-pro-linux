/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: A55 resource table, AP write decoding, status
 * sequence and the 0xa55 "table ready" trigger (docs/device-spec.md 8).
 * Owner next phase: VIRTIO. Status: STUB (no table region; nothing
 * published; a55-gate hook replies "unimplemented").
 *
 * Table: V:0x2_1250_0000, 8 KiB, I/O region + backing buffer registered
 * here with vivian_vspace_add_io(); 1/2/4/8-byte accesses, AP writes logged
 * "A rsc W rsc+0x.. size val sym=<field>" and decoded:
 *   status writes -> "S rsc vdev-status from= to=", 0 = "S rsc vdev-reset"
 *   vring[i] dma/num/align -> vivian_dma_register("ap:vring<i>") + "vq-setup"
 *   bufs (0x1c0/0x1d8) -> vivian_dma_register("ap:rpmsgbuf", slot 1024)
 *   DRIVER_OK with vrings + bufs -> "S rsc vdev-ready", vivian_vq_start()
 * 0xa55 (spec 8.5) via vivian_ipc_notify(0xa55) under the a55-gate rule,
 * the MSI-11 expiry rule is installed with vivian_msi_set_expiry() (shared
 * with vivian-vq: a pending MSI 11 expires when ring 2 is consumed).
 * Uses: vivian-ipc (ready notifier, notify, consumed), vivian-ep (msi mask
 * notifier for vector 11, link notifier), vivian-vq (start/stop).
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

/* What the AP configured, valid once vdev-ready was logged. */
typedef struct VivianVdevInfo {
    uint32_t num;               /* vring entries (table 0x174) */
    uint32_t align;             /* vring alignment (table 0x178) */
    uint64_t vring_dma[2];      /* vq0 = AP input, vq1 = AP output */
    uint64_t bufs_dma;
    uint32_t bufs_len;
    unsigned peer_tx_chan;      /* (4, x) used for V->AP notifications */
    unsigned peer_rx_chan;      /* (2, x) used for AP->V kicks */
} VivianVdevInfo;

VivianRsc *vivian_rsc_new(VivianEPState *s);
bool vivian_rsc_realize(VivianRsc *rsc, Error **errp);
void vivian_rsc_reset(VivianRsc *rsc);  /* publishes the template (spec 8.4) */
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

#endif /* HW_MISC_VIVIAN_RSC_H */
