/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: row-parallel helper for the pixel loops (M5.11).
 * Owner: DISPLAY. Status: IMPLEMENTED.
 *
 * What it is for: the model's per-pixel loops over a whole frame or panel in
 * which every output row depends only on read-only inputs. They are split
 * into contiguous row ranges and run on a small pool of worker threads, the
 * calling thread taking the first range itself. The users (M5.11 rounds 2
 * and 3):
 *   - the frame tap's surface conversion (vivian-frame.c fr_surface_rgb);
 *   - the eye backend's bypass fit (crop and nearest) and the DFS unfold,
 *     for the picture and the MR alpha half (vivian-eyes.c,
 *     vivian-eyes-dfs.c);
 *   - the MR camera plane (reprojection, the reproject=off scaler, the
 *     constant and still cameras) and the alpha blend (vivian-eyes-cam.c,
 *     vivian-eyes-mr.c);
 *   - the preview console's downscale (vivian-preview.c pv_blit).
 *
 * ONE pool per device: it belongs to the device state (vivian_ep_par() in
 * vivian-ep.c creates it on the first call, after realize has resolved the
 * thread count) and every user borrows it for the duration of one call. All
 * users run in model code with the BQL held (vivian-types.h), so two jobs
 * can never overlap on the pool; vivian_par_rows() asserts both (BQL held
 * on entry, no job in flight on this pool).
 *
 * The rules that keep the output independent of the thread count:
 *   - vivian_par_rows() returns only when every range is done (fork-join):
 *     nothing runs in the background between two calls, and the caller
 *     holds the BQL again when it returns (see "frame-unlock" below for
 *     what happens to the BQL during the call);
 *   - a range function writes only the rows it was given (disjoint output),
 *     reads only inputs that nobody writes during the call, and calls no QEMU
 *     or model API (no log, no transcript, no timing, no allocation shared
 *     with others, nothing that needs the BQL);
 *   - whatever a range counts goes into its own slot (the range index), and
 *     the caller adds the slots up after the call, in index order;
 *   - every row is computed with exactly the code of the single-threaded
 *     loop, so the bytes are the same for 1 thread and for N.
 *
 * Thread count (resolved once, at device realize, whether or not any user is
 * configured), first match wins:
 *   1. the property frame-threads, when non-zero;
 *   2. the property frame-mr-threads, when non-zero (the round-2 name, kept
 *      as an alias: it now sets the one pool of the whole device);
 *   3. the environment variable VIVIAN_FRAME_THREADS, when set;
 *   4. the environment variable VIVIAN_MR_THREADS, when set (alias of 3);
 *   5. min(4, online host CPUs).
 * Both properties must be 0 or 1..VIVIAN_PAR_MAX, and the environment
 * variable that is used must be a number in 1..VIVIAN_PAR_MAX; otherwise the
 * device is refused. A source further down the list is not looked at once
 * one above it has matched. 1 runs everything in the calling thread and
 * creates no thread at all, which keeps the single-threaded path testable
 * (VIVIAN_MR_THREADS=1 or VIVIAN_FRAME_THREADS=1 applies to every QEMU a test
 * runner starts).
 *
 * The workers are started on the first call that needs them, so a device
 * that never converts a pixel creates none, and are joined by
 * vivian_par_free() (device exit, including a failed realize, and finalize).
 *
 * frame-unlock (M5.11 round 5): a job may run with the BQL RELEASED, so that
 * the guest's vCPUs (which take the BQL on every exit under HVF, and for
 * every MMIO under TCG) keep running while the pixels are computed instead
 * of standing still for the whole frame. OFF BY DEFAULT (opt-in, see the
 * open corners at the end). The caller publishes the job, opens the
 * device's gate (VivianParGate: open = true), drops the BQL, runs range 0
 * (or the single range inline), waits for the join, takes the BQL back and
 * closes the gate. That stretch is the "window". The rules:
 *   - inside the window the calling thread and the workers run only range
 *     functions (the rule above: no QEMU or model API), so nothing the
 *     window owner does needs the BQL;
 *   - every way into the model from ANOTHER thread waits at the gate while
 *     it is open (vivian_par_gate_wait(), BQL released while waiting): the
 *     BAR MMIO (from MemoryRegionOps.valid.accepts, before the access is
 *     dispatched), the PCI config read/write callbacks, device reset, device
 *     exit, and the frame tap's display listener callbacks. So no model code
 *     at all runs during a window except the job, every model state a range
 *     function reads is stable, and every guest action the model sees lands
 *     either before or after the whole frame, as it did with the BQL held:
 *     the bytes, the transcript and the order of events are those of the
 *     locked run;
 *   - a window opens only on the thread that runs the main loop (recorded
 *     by a QEMU_CLOCK_REALTIME timer of the main loop's timer list, which
 *     nothing else runs; until it has fired, jobs stay locked). Any thread
 *     holding the BQL may dispatch bottom halves of the main AioContext
 *     (AIO_WAIT_WHILE: a vCPU draining a block device on a reset, the cocoa
 *     UI thread in vm_stop), but the model's own ungated ways in (timers of
 *     the main loop's timer lists, QMP property setters, the sim-live
 *     chardev, machine-init notifiers) run only on the main loop thread,
 *     which is the one inside the window, so none of them runs during it;
 *   - a window opens only from a way in that allows it (vivian_par_gate_
 *     allow()): a QMP hook command, and the frame tap's update when it
 *     comes from the display adapter's own guarded bottom half (virtio-gpu)
 *     or from an adapter outside virtio (ramfb, bochs-display: the console
 *     refresh, a screendump). Everything else stays locked, in particular
 *     every QEMU_CLOCK_VIRTUAL timer callback (the model's own, a hook
 *     scenario, virtio-gpu-gl's fence poll): pause_all_vcpus() waits for the
 *     running virtual-clock timer callbacks with the BQL held (cocoa's Pause
 *     menu does it from its own thread), so a window inside one would
 *     deadlock against it;
 *   - the re-entrancy guards of the adapter chain (the console's device and
 *     every device above it) that are engaged when a window opens, i.e. the
 *     virtio transport's guard set by virtio-gpu's guarded bottom half, are
 *     handed off for the window (cleared on open, set again after the BQL is
 *     back), and a thread that waits at the tap's gate hands off the engaged
 *     ones likewise: otherwise the memory core would refuse every guest
 *     access to the adapter meanwhile (the queue notify: a lost kick under
 *     HVF, an external abort under TCG);
 *   - never on a vCPU thread, never while the device's own MMIO dispatch is
 *     in progress (its re-entrancy guard would turn the other vCPUs' BAR
 *     accesses into errors), never with -icount (the vCPU thread then runs
 *     the QEMU_CLOCK_VIRTUAL timers, i.e. model code that does not pass the
 *     gate), never while a veto is held (the frame tap holds one while it
 *     serves an update of an adapter on a hot-pluggable bus, which the guest
 *     could unplug from a vCPU while the adapter's code is suspended under
 *     the tap), and never unless the device itself sits on a root bus
 *     (realize): behind a bridge the guest could reset it (secondary bus
 *     reset) or unplug it (slot power-off) from a vCPU, and those would have
 *     to wait inside another component's reset or unplug walk; on a root bus
 *     nothing from a vCPU resets or unplugs it, so device reset and exit
 *     never meet an open window (their gate calls stay as a backstop);
 *   - the busy check stays: a second job on the pool during a window would
 *     need model code on another thread, which the gate makes impossible.
 * What the gate does not cover is the code of OTHER devices: during a window
 * the vCPUs run every other device's MMIO and config code as usual, among
 * them the registers of the display adapter whose command is suspended under
 * the frame tap (virtio-gpu: queue notify, device status, the common config;
 * this is what the guard hand-off lets through), so such an access can now
 * land in the middle of the adapter's command instead of before or after it,
 * as a concurrent access to real hardware could. A queue notify only
 * schedules the control bottom half; a reset from a vCPU waits for the reset
 * bottom half, which reaches the tap's gfx_switch (scanouts set to NULL)
 * after the resources it destroys have dropped their scanouts, so it waits
 * at the gate before any surface memory goes. A guest that resets a single
 * queue (VIRTIO_F_RING_RESET) or disables it while the command that holds
 * one of its elements is suspended can break its own device (virtio marks it
 * broken; Linux's driver never does that). Also, a BQL holder in
 * AIO_WAIT_WHILE (a vCPU draining virtio-blk on its reset, cocoa's vm_stop)
 * may run the adapter's bottom halves again on its thread while the main
 * thread is suspended in one of them (QEMU without frame-unlock never does
 * that across threads); virtio-gpu's command processing refuses to re-enter
 * (processing_cmdq) and reaches the model only through the gated listener
 * callbacks, but its fence poll and cursor code do run. Open corners (why
 * the default is off): a virtual-clock timer callback can still open a
 * window when the adapter's guard happens to be engaged by another thread
 * (a vCPU waiting for virtio-gpu's reset bottom half), and the cross-thread
 * bottom-half dispatch above has only been reasoned about, not tested. The
 * model's host-clock timing (frame-timing) of a job in a window includes the
 * wait to take the BQL back.
 * frame-unlock=on|off (property; or VIVIAN_FRAME_UNLOCK=on|off when the
 * property is left at auto; neither set = off) is resolved and validated at
 * realize. Off never opens a window: the BQL is held for every job exactly
 * as before, the gate stays closed and every wait returns at once. With the
 * qtest accelerator there is no vCPU, so a window changes nothing there
 * except that the BQL is free.
 * docs: stages/stageB/docs/b18-mr-model.md ("frame-unlock").
 */

#ifndef HW_MISC_VIVIAN_PAR_H
#define HW_MISC_VIVIAN_PAR_H

#include "qapi/qapi-types-common.h"
#include "qemu/mem-reentrancy.h"
#include "qemu/thread.h"
#include "qemu/timer.h"
#include "vivian-types.h"

#define VIVIAN_PAR_MAX 64u          /* threads, the caller included */
#define VIVIAN_PAR_LEND_MAX 8u      /* guards handed off per window */

/*
 * The frame-unlock gate of one device (embedded in VivianEPState; its own
 * lifetime is the device object's, so a waiter never sleeps on a freed
 * condition variable even when the pool goes away at device exit). Every
 * field is read and written with the BQL held, except main_thread, which is
 * written once (main loop, BQL held) before main_known is set.
 */
typedef struct VivianParGate {
    DeviceState *dev;               /* its re-entrancy guard vetoes a window */
    bool enabled;                   /* frame-unlock resolved on (realize) */
    bool pinned;                    /* the device sits on a root bus (realize):
                                     * no vCPU can reset or unplug it */
    bool open;                      /* a window is open */
    unsigned veto;                  /* > 0: no window (vivian_par_gate_veto) */
    unsigned allow;                 /* > 0: the current way in may open
                                     * windows (vivian_par_gate_allow) */
    bool main_known;                /* main_thread recorded */
    QemuThread main_thread;         /* the thread that runs the main loop */
    QEMUTimer *probe;               /* records main_thread (realize .. exit) */
    MemReentrancyGuard *const *lend;    /* handed off during each window */
    unsigned n_lend;
    uint32_t lent;                  /* which of lend[] the open window cleared */
    QemuCond cond;                  /* broadcast when a window closes */
    uint64_t n_window;              /* windows opened */
    uint64_t n_locked;              /* jobs run locked although enabled */
    uint64_t n_wait;                /* waits at the gate */
} VivianParGate;

void vivian_par_gate_init(VivianParGate *g, DeviceState *dev);
void vivian_par_gate_destroy(VivianParGate *g);

/*
 * Realize (after enabled is resolved): pinned as above; with frame-unlock on
 * it arms the main-loop probe (a QEMU_CLOCK_REALTIME timer of the main
 * loop's timer list, expiring at once). Exit / finalize: stop frees it.
 */
void vivian_par_gate_start(VivianParGate *g, bool pinned);
void vivian_par_gate_stop(VivianParGate *g);

/*
 * Called at the top of a way into the model, BQL held. Returns at once
 * (false) when no window is open; otherwise waits until none is (the BQL is
 * released while waiting and held again on return) and returns true: the
 * caller must then re-check whatever may have changed meanwhile (the device
 * may have been unplugged). own[0 .. n_own - 1]: re-entrancy guards that
 * are engaged on the CALLING THREAD's way here (an MMIO dispatch, a guarded
 * bottom half); the engaged ones are cleared while waiting and set again
 * before returning, so that other threads' accesses through the same
 * regions are not refused as re-entrant meanwhile.
 */
bool vivian_par_gate_wait(VivianParGate *g, MemReentrancyGuard *const *own,
                          unsigned n_own);

/* Held around a stretch of model code during which no window may open. */
void vivian_par_gate_veto(VivianParGate *g, bool on);

/*
 * Held around a way into the model from which a window may open (a QMP
 * hook command, a frame tap update from an allowed context: vivian-par.h
 * frame-unlock); a veto wins over it.
 */
void vivian_par_gate_allow(VivianParGate *g, bool on);

/*
 * The re-entrancy guards to hand off during every window opened until the
 * next call (n at most VIVIAN_PAR_LEND_MAX; NULL, 0 to end): each one that
 * is engaged when a window opens is cleared for the window and set again
 * once the BQL is back. The array stays the caller's and must live until
 * the call that ends it.
 */
void vivian_par_gate_lend(VivianParGate *g, MemReentrancyGuard *const *guards,
                          unsigned n);

/*
 * frame-unlock: the property value (on / off; auto = not set) and the
 * environment variable VIVIAN_FRAME_UNLOCK (on | off), consulted only for
 * auto; neither set = off. False with errp set for a bad value of the
 * variable.
 */
bool vivian_par_unlock(OnOffAuto prop, bool *out, Error **errp);

/*
 * One row range [y0, y1) of a call; idx is the range number, 0 ..
 * vivian_par_ranges() - 1, the slot for whatever the range counts.
 */
typedef void VivianParFn(void *opaque, unsigned y0, unsigned y1,
                         unsigned idx);

/*
 * The thread count from the two property values (frame-threads,
 * frame-mr-threads; 0 = not set) and the environment, in the order above.
 * False with errp set for a property out of range, or an unusable value of
 * the environment variable that was consulted.
 */
bool vivian_par_threads(uint32_t prop, uint32_t prop_mr, unsigned *out,
                        Error **errp);

/*
 * gate: the device's frame-unlock gate, or NULL for a pool whose jobs always
 * keep the BQL. A pool of 1 thread creates no worker; with an enabled gate
 * it still runs its one range in a window.
 */
VivianPar *vivian_par_new(unsigned threads, VivianParGate *gate);
void vivian_par_free(VivianPar *p);

/* How many ranges a call over `rows` rows uses: min(threads, rows), >= 1. */
unsigned vivian_par_ranges(VivianPar *p, unsigned rows);

/* Runs fn over rows 0 .. rows - 1 split into vivian_par_ranges() ranges and
 * returns when all of them are done, with the BQL held as on entry (in a
 * window it is released in between: see frame-unlock above). p may be
 * NULL: one range, inline, BQL kept. */
void vivian_par_rows(VivianPar *p, unsigned rows, VivianParFn *fn,
                     void *opaque);

#endif /* HW_MISC_VIVIAN_PAR_H */
