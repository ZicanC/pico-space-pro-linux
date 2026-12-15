/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian co-processor PCIe endpoint model: the device shell (QOM object,
 * properties, link state, MSI, config-space observation, module dispatch).
 * Owner: CORE. Status: IMPLEMENTED (everything declared here).
 * Specification: docs/device-spec.md sections 1, 1.1, 6.5, 16, 18;
 * interfaces: docs/p1-interfaces.md.
 *
 * Every module holds a VivianEPState pointer and reaches its siblings through
 * the module pointers below (all non-NULL from instance_init until finalize).
 * Module internals are opaque; only the functions of the module headers may
 * be used across modules.
 */

#ifndef HW_MISC_VIVIAN_EP_H
#define HW_MISC_VIVIAN_EP_H

#include "hw/pci/pci_device.h"
#include "chardev/char-fe.h"
#include "qemu/notify.h"
#include "qemu/units.h"
#include "qom/object.h"
#include "vivian-types.h"
#include "vivian-log.h"
#include "vivian-par.h"

#define TYPE_VIVIAN_EP "vivian-ep"
OBJECT_DECLARE_SIMPLE_TYPE(VivianEPState, VIVIAN_EP)

#define VIVIAN_EP_VENDOR_ID     0x1e93
#define VIVIAN_EP_DEVICE_ID     0x100b
#define VIVIAN_EP_SUBSYS_VENDOR 0x1e93
#define VIVIAN_EP_SUBSYS_ID     0x0000
#define VIVIAN_EP_MSI_VECTORS   VIVIAN_MSI_NVEC

/* Capability offsets: the usual layout of a DesignWare endpoint core. */
#define VIVIAN_EP_PM_OFFSET     0x40
#define VIVIAN_EP_MSI_OFFSET    0x50
#define VIVIAN_EP_EXP_OFFSET    0x70

/* BAR sizes (spec 1); APIs name BARs by their PCI number 0, 2 or 4. */
#define VIVIAN_BAR0_SIZE        (64 * KiB)
#define VIVIAN_BAR2_SIZE        (16 * KiB)
#define VIVIAN_BAR4_SIZE        (128 * MiB)
#define VIVIAN_BAR0_MBOX        0x8000      /* PCIe_MAILBOX block in BAR0 */
#define VIVIAN_BAR0_MBOX_SIZE   0x1000

/* Slots in VivianEPState.bar[]; the guest sees them as BAR 0, 2 and 4. */
enum {
    VIVIAN_BAR0,
    VIVIAN_BAR2,
    VIVIAN_BAR4,
    VIVIAN_NUM_BARS,
};

typedef struct VivianEPBar {
    VivianEPState *s;
    int pci_bar;            /* 0, 2 or 4 */
    const char *name;       /* "bar0", "bar2", "bar4" */
    /*
     * The PCI BAR is the container. "mmio" (trapped) covers all of it at
     * priority 0 and dispatches to vivian-dw / vivian-mbox; vivian-dw lays
     * iATU alias subregions (priority 1) over BAR2/BAR4.
     */
    MemoryRegion container;
    MemoryRegion mmio;
} VivianEPBar;

/* Device properties (spec section numbers in brackets). */
typedef struct VivianConfig {
    char *transcript;            /* [14] path, empty = off */
    bool transcript_config;      /* [14.3 N7] raw config cycles, default off */
    bool transcript_vtime;       /* [14.3 N2] " @<ns>" suffix, default off */
    bool transcript_coalesce;    /* [14.3 N6] coalesce identical reads, default on */
    bool msi_pvm;                /* [1] per-vector masking, default on */
    char *scenario;              /* [16] scenario file "<ms> <cmd>" per line */
    uint32_t hs_delay_ms;        /* [6.6] H1 delay after trigger, 500 */
    uint32_t hs_retry_ms;        /* [6.6] request resend interval, 2000 (>= 2000) */
    uint32_t hs_retry_max;       /* [6.6] resend limit, 60 */
    uint32_t hs_resp_delay_ms;   /* [6.6] H2 -> H3 delay, 10 */
    uint32_t hs_resp_timeout_ms; /* [6.6] H3 -> H4 timeout, 1000 */
    uint32_t hs_post_delay_ms;   /* [6.6] H4 quiet period, 1000 */
    bool heartbeat;              /* [7] 0x22231003 every 10 s, default off */
    char *a55_gate;              /* [8.5] "vec11" (default) or "hs" */
    uint32_t a55_vec11_timeout_ms; /* [8.5] fallback to hs gate, 5000 */
    char *rsc_chans;             /* [8.2] "template" (default) or "dt" */
    uint32_t svc_addr_tracking;  /* [10] 0x406 */
    uint32_t svc_addr_eye_tracking; /* [10] 0x407, second name of [10] */
    uint32_t svc_addr_simctl;    /* [10] 0x410 */
    char *ns_extra;              /* [11.1] "name:addr,..." extra V-side names */
    bool pose_producer;          /* [13.5] default off */
    uint32_t slam_rate_hz;       /* [13.5] 100 */
    uint8_t pose_confidence;     /* [13.5] six_dof confidence byte, 3 */
    char *pose_basis;            /* [13.5] "raw" (default) or "app" (B10) */
    uint64_t vclock_offset_ns;   /* [13.5] 1e12 */
    uint32_t pm_ack_delay_ms;    /* [15.1] CPUSS +0x238 ack delay, 20 */
    /* stage B8 (docs/b8-model.md) */
    uint32_t svc_addr_sensor;    /* sensor_vivian_svr, 0x412 */
    char *sensor_run;            /* "step" (default) or "timer" */
    char *sensor_flick;          /* flick_data_q in "copro" (default) or "ap" */
    bool tsync;                  /* time-sync peer on at reset, default off */
    int64_t tsync_v0;            /* V clock offset, 5e9 ns */
    int32_t tsync_ppm;           /* V clock drift, 20 */
    int64_t tsync_mcu_off;       /* coproMcuOffset, 100000 */
    uint32_t tsync_ipc_delay_us; /* pulse -> message, 2000 */
    uint32_t tsync_cnt_period;   /* counter period ns, 0 = from cntfrq */
    /* stage B6 (docs/b6-model.md) */
    uint32_t hdma_ap_chans;      /* channels per direction owned by the AP, 3 */
    uint32_t hdma_delay_us;      /* doorbell -> completion, 0 = synchronous */
    /* stage B11 (docs/b11-frame-interface.md) */
    char *frame_tap;             /* "off" (default) or "console" */
    char *frame_console;         /* "" = first graphic console */
    char *frame_dir;             /* "" = transcript lines only */
    char *frame_mark;            /* "require" (default) | "optional" | "off" */
    uint32_t frame_mark_cell;    /* marker cell size in pixels, 8 */
    char *frame_mark_origin;     /* "tl" (default) or "bl" */
    char *frame_mode;            /* "unknown" (default) | "bypass" | "dpu" */
    uint32_t frame_max;          /* 0 = unlimited */
    bool frame_dup;              /* record a repeated frame number too */
    bool frame_csv_drops;        /* a table row per dropped update as well */
    /* stage B13 (docs/b13-eye-backend.md) */
    char *frame_eyes;            /* "off" (default) or "on" */
    char *frame_eye_split;       /* "lr" (default) | "same" | "tb" (ASSUMED) */
    char *frame_eye_panel;       /* "" = the region's size, or "<w>x<h>" */
    char *frame_eye_fit;         /* "crop" (default) or "nearest" */
    char *frame_eye_tag;         /* "off" (default) or "corner" */
    char *frame_eye_link;        /* "bypass" (default) or "dpu" (B16) */
    char *frame_eye_unfold;      /* "passthrough" (default); "dfs" = B16 */
    char *frame_eye_dfs_row;        /* top | bottom (B16) */
    char *frame_eye_dfs_invalid;    /* preset | refuse | hold (B16) */
    char *frame_alpha;              /* off | split (B18d) */
    char *frame_mr_camera;          /* off | rgb:R/G/B | file:<ppm>
                                     * | dir:<recording> (B18d, B18c) */
    char *frame_mr_inject;          /* off | alpha-invert | cam-stale */
    char *frame_mr_reproject;       /* off | homography (B18c) */
    char *frame_mr_hz;              /* 72 (default) | 90 (B18c, B18f) */
    char *frame_mr_stall;           /* B18f: display frames, "" = 3, 0 = off */
    uint32_t frame_threads;         /* M5.11: threads of the device's pixel
                                     * loops (one pool), 0 = not set; order of
                                     * the sources: vivian-par.h */
    uint32_t frame_mr_threads;      /* M5.11 round 2 name, alias of
                                     * frame_threads (which wins when set) */
    OnOffAuto frame_unlock;         /* M5.11 round 5: pixel jobs with the BQL
                                     * released; auto = VIVIAN_FRAME_UNLOCK,
                                     * else off (vivian-par.h) */
    char *sim_replay;               /* M4: host path of a replay.bin, "" off */
    CharFrontend sim_live;          /* M5.6: live head/controller records (struct sim_live) */
    char *frame_preview;            /* M5.6: on | off (default): the live preview console */
    bool frame_hash;                /* M5.6: sha256 of each frame (default on; off for interactive runs) */
    char *frame_timing;             /* M5.11: on | off (default): host-side stage timing */
    char *frame_preview_size;       /* M5.6: WxH, default 1280x720 */
    char *frame_screen_chroma;      /* B18e: a table file, or off (default) */
    char *frame_screen_uniformity;
    char *frame_screen_gamma;
    char *frame_screen_tonemap;
    char *frame_screen_lut3d;
    char *frame_gate;            /* "off" (default) or "display" (B12) */
    char *frame_inject;          /* "off" (default), "drop:<N>" or "replay:<N>" (B14) */
    /* stage B12 (docs/b12-display-rpc.md) */
    uint32_t svc_addr_display;   /* vivian_vst, 0x414 */
    char *display;               /* "off" (default) or "on" */
    char *display_gate;          /* "none" (default) or "boot" */
    char *display_size_dpu;      /* "" or "<w>x<h>" (no default: ASSUMED) */
    char *display_size_bypass;   /* "" or "<w>x<h>" */
    uint32_t display_ready_ms;
    uint32_t display_boot_timeout_ms;
    uint32_t display_fps_max;
    uint32_t display_vendor_max;
    bool display_report;         /* report to the AP service XrDisplay */
    /* derived at realize */
    bool a55_gate_hs;            /* a55_gate == "hs" */
    bool rsc_chans_dt;           /* rsc_chans == "dt" */
    bool pose_basis_app;         /* pose_basis == "app" */
    unsigned frame_threads_n;    /* frame_threads / frame_mr_threads /
                                  * environment resolved (vivian-par.h),
                                  * checked whatever the frame settings */
    bool frame_unlock_on;        /* frame_unlock / environment resolved */
} VivianConfig;

/* Notifier payloads (Notifier.notify(n, data) receives a pointer to these). */
typedef struct VivianLinkEvent {
    VivianLinkState old_state;
    VivianLinkState new_state;
    unsigned cycle;              /* cycle number of the new state (1-based once up) */
} VivianLinkEvent;

typedef struct VivianMsiMaskEvent {
    unsigned vector;
    bool masked;                 /* new value of the per-vector mask bit */
} VivianMsiMaskEvent;

typedef struct VivianBarEvent {
    int pci_bar;                 /* 0, 2 or 4 */
    uint64_t old_addr;           /* PCI_BAR_UNMAPPED when it was unmapped */
    uint64_t new_addr;           /* PCI_BAR_UNMAPPED when now unmapped */
} VivianBarEvent;

/*
 * Expiry rule for a model-pending vector (spec 6.5): called just before a
 * deferred MSI would be delivered. Return NULL to deliver, or a short reason
 * ("consumed") to drop it (logged as "D msi v=.. deferred-drop why=<reason>").
 */
typedef const char *(*VivianMsiExpiryFn)(void *opaque, unsigned vector);

struct VivianEPState {
    PCIDevice parent_obj;

    VivianEPBar bar[VIVIAN_NUM_BARS];
    VivianConfig cfg;
    VivianLog *log;

    /* modules (created in instance_init, realized in vivian_ep_realize) */
    VivianHooks *hooks;
    VivianVSpace *vspace;
    VivianDW *dw;
    VivianMbox *mbox;
    VivianIPC *ipc;
    VivianPM *pm;
    VivianRsc *rsc;
    VivianVQ *vq;
    VivianRpmsg *rpmsg;
    VivianLiteRPC *lrpc;
    VivianLQ *lq;
    VivianTracking *trk;
    VivianSimctl *simctl;
    VivianSensor *sns;
    VivianTsync *tsync;
    VivianHdma *hdma;
    VivianFrame *frame;
    VivianEyes *eyes;
    VivianDisplay *display;
    VivianReplay *replay;
    VivianPreview *preview;
    VivianTiming *timing;        /* NULL unless frame-timing=on (M5.11) */

    /* --- private to vivian-ep.c: use the accessors below --- */
    VivianPar *par;              /* M5.11: the pixel worker pool, created by
                                  * vivian_ep_par() on first use */
    VivianParGate gate;          /* frame-unlock gate (vivian-par.h), from
                                  * instance_init to finalize */
    bool dead;                   /* device exit has run (unplug, failed
                                  * realize): a way in that waited at the
                                  * gate must not touch the device */
    VivianLinkState link;
    unsigned cycle;
    bool forced_down;            /* hook link-down active */
    bool rearm_wait_down;        /* link-up seen, wait for a config down first */
    uint64_t forced_accesses;
    uint16_t last_cmd;
    uint16_t last_msi_flags;
    uint32_t last_msi_mask;
    uint64_t last_msi_addr;
    uint16_t last_msi_data;
    uint16_t last_pmcsr;
    uint64_t last_bar_addr[VIVIAN_NUM_BARS];
    uint32_t msi_pending;        /* model-side pending bitmap (spec 6.5) */
    char *hook_last_reply;       /* last completed QMP hook reply (qom-get hook) */
    VivianMsiExpiryFn msi_expiry[VIVIAN_MSI_NVEC];
    void *msi_expiry_opaque[VIVIAN_MSI_NVEC];
    NotifierList link_notifiers;
    NotifierList msi_mask_notifiers;
    NotifierList bar_notifiers;
    Error *migration_blocker;    /* no VMState: migration and savevm refused */
};

/* ------------------------------------------------------------------ MSI */
/*
 * The ONLY way any module may raise an MSI (spec 1 "MSI 发送规则", 6.5):
 *  1. MSI disabled, Bus Master off, v >= 2^MME or link forced down
 *     -> "X msi-drop v=.. why=msi-off|bme-off|mme|link-down", dropped;
 *  2. vector masked -> model pending bit set (msi_notify is NOT called),
 *     "D msi v=.. pending=1"; delivered by the config-write hook when the
 *     vector is unmasked ("D msi v=.. deferred=1") unless the expiry rule
 *     says otherwise; all pending bits are dropped when the link goes down;
 *  3. otherwise msi_notify(v), "D msi v=..".
 * Never call msi_notify() directly anywhere else in the model.
 */
void vivian_msi(VivianEPState *s, unsigned v);
/*
 * MSI message programmed by the AP into an engine register (HDMA msi_stop /
 * msi_abort + msi_msgdata). vivian_msi_lookup() returns the vector whose
 * current MSI capability message equals (addr, data), or -1.
 * vivian_msi_message() sends it: through vivian_msi(v) when it is one of
 * the function's own vectors (mask, pending and D3 rules apply), otherwise
 * as a raw 4-byte write of data to addr with the function's requester id
 * ("X pci msi-drop raw=1 ... why=" when the link is not up, Bus Master is
 * off or addr lies in the function's own BARs).
 */
int vivian_msi_lookup(VivianEPState *s, uint64_t addr, uint32_t data);
void vivian_msi_message(VivianEPState *s, uint64_t addr, uint32_t data);
/* "its" / "v2m" for the virt machine's MSI doorbells, else raw hex. */
const char *vivian_msi_addr_sym(uint64_t addr, VivianStr *b);
/* Rule-1 check only: true if vivian_msi(v) would not drop; *why on false. */
bool vivian_msi_can_send(VivianEPState *s, unsigned v, const char **why);
bool vivian_msi_is_masked(VivianEPState *s, unsigned v);
bool vivian_msi_is_pending(VivianEPState *s, unsigned v);
/* Install (fn != NULL) or remove the expiry rule of vector v. One per vector. */
void vivian_msi_set_expiry(VivianEPState *s, unsigned v, VivianMsiExpiryFn fn,
                           void *opaque);

/* ------------------------------------------------------- pixel workers */
/*
 * The device's one worker pool for the row-parallel pixel loops
 * (vivian-par.h), created on the first call with the thread count resolved
 * at realize; NULL when that count is 1 and frame-unlock is off
 * (vivian_par_rows() then runs inline with the BQL held). A count of 1 never
 * creates a thread; with frame-unlock on it still gets a pool, whose one
 * range runs in a window. BQL held, like every caller.
 * Joined and freed at device exit (also on a failed realize) and finalize.
 */
VivianPar *vivian_ep_par(VivianEPState *s);

/*
 * frame-unlock gate (vivian-par.h). vivian_ep_gate(): call at the top of a
 * way into the model that may run on a thread other than the main loop
 * (BQL held); waits while a pixel job runs with the BQL released. Returns
 * false only when it waited and the device exited meanwhile: the caller
 * must then return without touching it (true at once when nothing was
 * open). own, n_own: see vivian_par_gate_wait(). vivian_ep_gate_veto():
 * no window while held (counted, BQL held). vivian_ep_gate_allow(),
 * vivian_ep_gate_lend(): see vivian_par_gate_allow() / _lend().
 * vivian_ep_gate_open(): a window is open (BQL held).
 */
bool vivian_ep_gate(VivianEPState *s, MemReentrancyGuard *const *own,
                    unsigned n_own);
/*
 * The gate as MemoryRegionOps.valid.accepts of every model MMIO region (the
 * BARs and the V-space I/O regions an iATU alias puts into a BAR): runs
 * before the access is dispatched, i.e. before any re-entrancy guard is
 * engaged; waits only with the BQL held. False only when the device exited
 * while the access waited (the access then fails like an unmapped one).
 */
bool vivian_ep_mmio_accepts(VivianEPState *s);
void vivian_ep_gate_veto(VivianEPState *s, bool on);
void vivian_ep_gate_allow(VivianEPState *s, bool on);
void vivian_ep_gate_lend(VivianEPState *s, MemReentrancyGuard *const *guards,
                         unsigned n);
bool vivian_ep_gate_open(VivianEPState *s);

/* ------------------------------------------------------- link and PCI */
VivianLinkState vivian_link_state(VivianEPState *s);
bool vivian_link_is_up(VivianEPState *s);
/* Link cycle counter: incremented on every down -> up (spec 1.1), from 1. */
unsigned vivian_link_cycle(VivianEPState *s);
bool vivian_bus_master(VivianEPState *s);
/* Current bus address of BAR 0/2/4, PCI_BAR_UNMAPPED when not decoded. */
uint64_t vivian_bar_addr(VivianEPState *s, int pci_bar);
/*
 * True if [addr, addr + len) overlaps one of this device's decoded BARs.
 * AP DMA into the endpoint's own BARs is refused (spec 14 / P3 fix A1): it
 * would re-enter the device model from inside one of its own operations.
 */
bool vivian_addr_in_own_bar(VivianEPState *s, uint64_t addr, uint64_t len);
/* Container MemoryRegion of BAR 0/2/4 (vivian-dw adds alias subregions). */
MemoryRegion *vivian_bar_container(VivianEPState *s, int pci_bar);

/*
 * Notifiers, invoked synchronously from the config-write hook (or reset /
 * link hooks) in registration order (= module realize order). Register in
 * the module's realize function; never removed (the device is not hot-
 * unplugged during a test). Payloads: VivianLinkEvent, VivianMsiMaskEvent,
 * VivianBarEvent.
 * Link notifiers: a module must, on new_state == DOWN, drop the protocol
 * state listed in spec 1.1 (AP DMA addresses, handshake, queued V->AP
 * messages, virtio run state) and keep Vivian memory contents.
 */
void vivian_link_notifier_add(VivianEPState *s, Notifier *n);
void vivian_msi_mask_notifier_add(VivianEPState *s, Notifier *n);
void vivian_bar_notifier_add(VivianEPState *s, Notifier *n);

/*
 * Hooks link-down / link-up (spec 16). Down: link -> DOWN (notifiers run),
 * iATU aliases disabled, every BAR access reads all-ones / drops writes,
 * MSIs and DMA dropped. Up: aliases restored; the link becomes UP again only
 * after the config bits go through a down -> up transition (new cycle).
 */
void vivian_link_force_down(VivianEPState *s);
void vivian_link_force_up(VivianEPState *s);
bool vivian_link_is_forced_down(VivianEPState *s);

/*
 * Stub-phase helper: logs a raw BAR access "A <bar> R|W <bar>+0x.. ..." for
 * modules whose register semantics are not implemented yet, so transcripts
 * stay as informative as the skeleton's. Real implementations log with their
 * own stream/space names instead.
 */
void vivian_ep_log_raw(VivianEPState *s, int pci_bar, bool is_write,
                       hwaddr off, unsigned size, uint64_t val);

#endif /* HW_MISC_VIVIAN_EP_H */
