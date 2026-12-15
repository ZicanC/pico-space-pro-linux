/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: forward declarations and protocol constants shared
 * by every module of the model.
 *
 * Source of every constant: docs/device-spec.md (section numbers given per
 * block). This header has no dependencies besides qemu/osdep.h so that any
 * module header can include it without include cycles.
 *
 * Module map (device-spec section 18; owner layer in the next phase):
 *   vivian-ep        shell, properties, link state, MSI, dispatch   CORE
 *   vivian-log       transcript v2, symbol registry                 CORE
 *   vivian-hooks     test-hook command registry                     CORE
 *   vivian-dw        BAR0 dbi store, iATU                           CORE
 *   vivian-hdma      HDMA register block and DMA engine (stage B6)  CORE
 *   vivian-vspace    Vivian address space, AP DMA helpers           CORE
 *   vivian-mbox      PL320 channels, register mode, tx-ack          CORE
 *   vivian-ipc       memory-mode rings, handshake, msg_id routing   CORE
 *   vivian-pm        CPUSS page, suspend request                    CORE
 *   vivian-rsc       resource table, status sequence, 0xa55         VIRTIO
 *   vivian-vq        split virtqueue device side                    VIRTIO
 *   vivian-rpmsg     rpmsg header, V-side endpoint table            VIRTIO
 *   vivian-literpc   LiteRPC framing, V-side name service, rev call SERVICES
 *   vivian-svc-tracking  brpc_tracking_svr                          SERVICES
 *   vivian-svc-simctl    sim_ctl_svr                                SERVICES
 *   vivian-lq        COPRO LiteQueue table, AP instance, producer   SERVICES
 *   vivian-svc-sensor    sensor_vivian_svr (stage B8)                SERVICES
 *   vivian-tsync     time-sync peer, synthetic V clock (stage B8)   SERVICES
 *   vivian-frame     display frame tap, marker codec (stage B11)     DISPLAY
 *   vivian-eyes      independent CPU eye backend (stage B13)          DISPLAY
 *   vivian-svc-display  display control service, vivian_vst (B12)     SERVICES
 *
 * Context rule for the whole model: every function of every module runs with
 * the BQL held, from a vCPU MMIO / config-space callback, a reset handler, a
 * QEMU_CLOCK_VIRTUAL timer callback or a QOM property setter (QMP). There are
 * no host-clock timers and no locking inside the model, and no model thread
 * runs anything on its own. The one exception is fork-join, not concurrency
 * with the rest of the model: the pixel loops (frame tap conversion, eye
 * fit / DFS unfold, MR camera plane and alpha blend, preview downscale)
 * split a frame into row ranges and run them on the device's worker pool
 * INSIDE one call, which returns only when every range is done (vivian-par.h;
 * the workers touch only their own output rows and read-only inputs, and
 * call no model or QEMU API). With frame-unlock (opt-in) such a call may
 * release the BQL while its ranges run; every way into the model from
 * another thread (MMIO accepts, config space, reset, exit, the frame tap's
 * display callbacks) then waits at the device's gate, so model code still
 * never runs concurrently with model code (vivian-par.h, "frame-unlock").
 * Callbacks registered with another module are invoked synchronously in the
 * caller's context and must not re-enter the caller in a way that recurses
 * without bound (for example a send callback that sends again is fine, a
 * dispatch that dispatches the same message again is not).
 */

#ifndef HW_MISC_VIVIAN_TYPES_H
#define HW_MISC_VIVIAN_TYPES_H

/* ------------------------------------------------------------------ states */
typedef struct VivianEPState VivianEPState;  /* the QOM device, vivian-ep.h */
typedef struct VivianLog VivianLog;
typedef struct VivianHooks VivianHooks;
typedef struct VivianDW VivianDW;
typedef struct VivianVSpace VivianVSpace;
typedef struct VivianMbox VivianMbox;
typedef struct VivianIPC VivianIPC;
typedef struct VivianPM VivianPM;
typedef struct VivianRsc VivianRsc;
typedef struct VivianVQ VivianVQ;
typedef struct VivianRpmsg VivianRpmsg;
typedef struct VivianLiteRPC VivianLiteRPC;
typedef struct VivianTracking VivianTracking;
typedef struct VivianSimctl VivianSimctl;
typedef struct VivianLQ VivianLQ;
typedef struct VivianSensor VivianSensor;
typedef struct VivianTsync VivianTsync;
typedef struct VivianHdma VivianHdma;
typedef struct VivianFrame VivianFrame;
typedef struct VivianEyes VivianEyes;
typedef struct VivianDisplay VivianDisplay;
typedef struct VivianReplay VivianReplay;
typedef struct VivianPreview VivianPreview;
typedef struct VivianTiming VivianTiming;
typedef struct VivianPar VivianPar;

/* ------------------------------------------------------- link (spec 1.1) */
typedef enum VivianLinkState {
    VIVIAN_LINK_DOWN = 0,
    VIVIAN_LINK_UP,
    VIVIAN_LINK_SUSPENDED,      /* PM D3hot while the link was up */
} VivianLinkState;

/* --------------------------------------------- IPC domains (spec 5.1) */
enum {
    VIVIAN_DOM_SCP  = 1,        /* SCP_PLC,   V:0x4000_0000, AP->V, 3 ch */
    VIVIAN_DOM_A55  = 2,        /* A55_PLC1,  V:0x4061_3000, AP->V, 3 ch */
    VIVIAN_DOM_SH0  = 3,        /* SH_PLC0,   V:0x4080_0000, AP->V, 3 ch */
    VIVIAN_DOM_PCIE = 4,        /* PCIe_MAILBOX, BAR0+0x8000, V->AP, 9 ch */
    VIVIAN_DOM_SH1  = 5,        /* SH_PLC1,   V:0x4080_1000, AP->V, 3 ch, no tx-ack */
    VIVIAN_NUM_DOMS = 6,        /* index 0 unused */
};
#define VIVIAN_PLC_CHANS        3
#define VIVIAN_PCIE_CHANS       9
#define VIVIAN_MBOX_CHAN_STRIDE 0x40
#define VIVIAN_MBOX_SEND        0x20    /* PL320 SEND register in a channel */
#define VIVIAN_MBOX_DR0         0x24    /* DR0..DR6 at +0x24 + 4*i */
#define VIVIAN_IPC_WORDS        7       /* one lite_ipc message = <= 7 u32 */

/* ---------------------------------------------- MSI vectors (spec 5.5) */
#define VIVIAN_MSI_NVEC         32
#define VIVIAN_MSI_RX_BASE      11      /* (4,c) rx       -> 11 + c, c = 0..8 */
#define VIVIAN_MSI_VQ           11      /* (4,0): 0xa55, then vq notifications */
#define VIVIAN_MSI_HS           13      /* (4,2): handshake / lite_ipc replies */
#define VIVIAN_MSI_TXACK_A55    20      /* (2,c) tx-ack   -> 20 + c */
#define VIVIAN_MSI_TXACK_SH0    23      /* (3,c) tx-ack   -> 23 + c */
#define VIVIAN_MSI_TXACK_SCP    26      /* (1,c) tx-ack   -> 26 + c */
#define VIVIAN_MSI_HEARTBEAT    31      /* copro_reset, not in the P0 stack */

/* ---------------------------------------- lite_ipc msg_ids (spec 7) */
#define VIVIAN_MSGID_HANDSHAKE  0x2223130au  /* both ways, (2,2) <-> (4,2) */
#define VIVIAN_MSGID_LQ_AP      0x22231308u  /* AP->V, reply on (4,2) */
#define VIVIAN_MSGID_SUSPEND    0x22131309u  /* V->AP on (4,1), hook only */
#define VIVIAN_MSGID_HEARTBEAT  0x22231003u  /* V->AP on (4,2), heartbeat=on */
#define VIVIAN_MSGID_POWEROFF   0x2213130du  /* AP->V, log + ack only */
#define VIVIAN_MSGID_GETLOG     0x2223130cu  /* AP->V, log + ack only */
/* msg_id fields: [31:28] send domain, [27:24] send chan, [23:20] AP rx chan */
#define VIVIAN_MSGID_TX_DOM(id)   (((id) >> 28) & 0xf)
#define VIVIAN_MSGID_TX_CHAN(id)  (((id) >> 24) & 0xf)
#define VIVIAN_MSGID_RX_CHAN(id)  (((id) >> 20) & 0xf)

/* ---------------------------------------------- rpmsg (spec 9.6, 10) */
#define VIVIAN_RPMSG_HDR_LEN    16
#define VIVIAN_RPMSG_BUF_SIZE   1024
#define VIVIAN_RPMSG_MTU        (VIVIAN_RPMSG_BUF_SIZE - VIVIAN_RPMSG_HDR_LEN)
#define VIVIAN_RPMSG_ADDR_NS        0x000   /* V-side LiteRPC name service */
#define VIVIAN_RPMSG_ADDR_TRACKING  0x406   /* default, property svc-addr-tracking */
/*
 * The eye tracker is a SECOND NAME of the same tracking service, at its own
 * address; the AP driver looks up "brpc_eye_tracking_svr" and gives up on eye
 * tracking when the name service does not answer. Both the name and the
 * address 0x407 are an ASSUMPTION - they come from the AP-side driver and from
 * the copro-sim shim (monado/pico-swan), not from the Vivian side.
 */
#define VIVIAN_RPMSG_ADDR_EYE_TRK   0x407   /* default, property svc-addr-eye-tracking */
#define VIVIAN_RPMSG_ADDR_SIMCTL    0x410   /* default, property svc-addr-simctl */
#define VIVIAN_RPMSG_ADDR_REVCALL   0x411   /* V-side reverse-call client */
#define VIVIAN_RPMSG_ADDR_SENSOR    0x412   /* default, property svc-addr-sensor */
#define VIVIAN_RPMSG_ADDR_DISPLAY   0x414   /* default, property svc-addr-display */
#define VIVIAN_RPMSG_ADDR_AP_NS     0x000   /* AP-side name service (AP address 0) */

/* ----------------------------------------------- LiteRPC (spec 11) */
#define VIVIAN_LRPC_HDR_LEN     8       /* u8 seqno; u8 rsv[7] */
#define VIVIAN_LRPC_MAX_DATA    1000
#define VIVIAN_LRPC_NAME_MAX    28      /* service name incl. NUL */
#define VIVIAN_LRPC_NOT_FOUND   0xffffffffu

/* ------------------------------------------------------ hooks (spec 16) */
typedef enum VivianHookSrc {
    VIVIAN_HOOK_SRC_SIMCTL = 0,     /* sim_ctl_svr text command (guest) */
    VIVIAN_HOOK_SRC_SCENARIO,       /* scenario file line (virtual time) */
    VIVIAN_HOOK_SRC_QMP,            /* qom-set <dev> hook "<cmd>" */
} VivianHookSrc;

/*
 * Error convention for every int-returning model API: 0 or a positive count
 * on success, a negative errno on failure. The errno values used across
 * module boundaries are:
 *   -EINVAL      malformed argument (logged as an X line by the callee)
 *   -ENOENT      no such object (queue, endpoint, service)
 *   -ENOSPC      table/queue full (message dropped, X line logged)
 *   -VIV_EAGAIN      not possible in the current link/handshake state; the
 *                caller may retry later (nothing was logged as an error)
 *   -EIO         a DMA transfer failed (X dma-fail already logged)
 *   -VIV_ENOSYS      the function is still a stub (X ... unimplemented logged)
 * bool-returning APIs return true on success with the same logging rules.
 */

/*
 * Error numbers the model reports (hook replies, transcripts, statuses it hands back) are the
 * Linux ones, whatever the host. Four of the ones the model uses have other values on macOS
 * (EAGAIN 35, ETIMEDOUT 60, ENOSYS 78, EINPROGRESS 36), which made the macOS build's transcripts
 * and replies differ from the Linux build's (M5.6). The model uses these names for its own
 * results only; it never compares them with errno or with a QEMU API's return value.
 */
#define VIV_EAGAIN       11
#define VIV_ETIMEDOUT    110
#define VIV_ENOSYS       38
#define VIV_EINPROGRESS  115

#endif /* HW_MISC_VIVIAN_TYPES_H */
