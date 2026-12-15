/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian co-processor PCIe endpoint model: device shell.
 *
 * Specification: docs/device-spec.md sections 1 (PCI identity, MSI and DMA
 * rules), 1.1 (link state), 6.5 (model-side MSI latch), 14 (transcript
 * events of this file: reset, pci-cmd, msi-cfg, msi-mask, msi, msi-drop,
 * link, pm op=d3hot|d0), 16 (hooks msi-test, link-down, link-up), 18.
 * Interfaces: vivian-ep.h, docs/p1-interfaces.md.
 *
 * This file owns the QOM object, the BAR containers, the config-space
 * observer and the single MSI entry point vivian_msi(). Register semantics
 * live in the modules (vivian-dw, vivian-mbox, ...), reached through
 * vivian_ep_bar_read/write().
 */

#include "qemu/osdep.h"
#include "qemu/module.h"
#include "qemu/units.h"
#include "qapi/error.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "hw/pci/msi.h"
#include "hw/pci/pci.h"
#include "hw/pci/pcie.h"
#include "hw/pci/pci_bus.h"
#include "migration/blocker.h"
#include "qemu/main-loop.h"
#include "system/cpus.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-vspace.h"
#include "vivian-dw.h"
#include "vivian-mbox.h"
#include "vivian-ipc.h"
#include "vivian-pm.h"
#include "vivian-rsc.h"
#include "vivian-vq.h"
#include "vivian-rpmsg.h"
#include "vivian-literpc.h"
#include "vivian-lq.h"
#include "vivian-svc-tracking.h"
#include "vivian-svc-simctl.h"
#include "vivian-svc-sensor.h"
#include "vivian-tsync.h"
#include "vivian-eyes.h"
#include "vivian-par.h"
#include "vivian-svc-display.h"
#include "vivian-replay.h"
#include "vivian-preview.h"
#include "vivian-timing.h"
#include "vivian-frame.h"
#include "vivian-hdma.h"

/* virt machine MSI doorbells, for msi-cfg symbolization only */
#define VIRT_GITS_TRANSLATER    0x08090040ULL   /* ITS 0x08080000 + 0x10040 */
#define VIRT_GICV2M_SETSPI      0x08020040ULL

static const struct {
    int pci_bar;
    uint64_t size;
    const char *name;
} vivian_ep_bars[VIVIAN_NUM_BARS] = {
    /* controller registers (port logic, HDMA, iATU) and the PCIe mailbox */
    [VIVIAN_BAR0] = { 0, VIVIAN_BAR0_SIZE, "bar0" },
    /* doorbell pages of the IPC domains (through the iATU) */
    [VIVIAN_BAR2] = { 2, VIVIAN_BAR2_SIZE, "bar2" },
    /* log/SRAM/DDR windows, resource tables and shared memory (iATU) */
    [VIVIAN_BAR4] = { 4, VIVIAN_BAR4_SIZE, "bar4" },
};

static int bar_slot(int pci_bar)
{
    switch (pci_bar) {
    case 0: return VIVIAN_BAR0;
    case 2: return VIVIAN_BAR2;
    case 4: return VIVIAN_BAR4;
    default: return -1;
    }
}

/* ------------------------------------------------------------ accessors */

VivianLinkState vivian_link_state(VivianEPState *s)
{
    return s->link;
}

bool vivian_link_is_up(VivianEPState *s)
{
    return s->link == VIVIAN_LINK_UP;
}

unsigned vivian_link_cycle(VivianEPState *s)
{
    return s->cycle;
}

bool vivian_bus_master(VivianEPState *s)
{
    PCIDevice *pdev = PCI_DEVICE(s);

    return pci_get_word(pdev->config + PCI_COMMAND) & PCI_COMMAND_MASTER;
}

uint64_t vivian_bar_addr(VivianEPState *s, int pci_bar)
{
    if (bar_slot(pci_bar) < 0) {
        return PCI_BAR_UNMAPPED;
    }
    return pci_get_bar_addr(PCI_DEVICE(s), pci_bar);
}

bool vivian_addr_in_own_bar(VivianEPState *s, uint64_t addr, uint64_t len)
{
    unsigned i;

    if (!len || addr + len < addr) {
        return len != 0;            /* wrapping ranges are refused too */
    }
    for (i = 0; i < VIVIAN_NUM_BARS; i++) {
        uint64_t a = pci_get_bar_addr(PCI_DEVICE(s), vivian_ep_bars[i].pci_bar);

        if (a != PCI_BAR_UNMAPPED && addr < a + vivian_ep_bars[i].size &&
            a < addr + len) {
            return true;
        }
    }
    return false;
}

MemoryRegion *vivian_bar_container(VivianEPState *s, int pci_bar)
{
    int i = bar_slot(pci_bar);

    return i < 0 ? NULL : &s->bar[i].container;
}

void vivian_link_notifier_add(VivianEPState *s, Notifier *n)
{
    notifier_list_add(&s->link_notifiers, n);
}

void vivian_msi_mask_notifier_add(VivianEPState *s, Notifier *n)
{
    notifier_list_add(&s->msi_mask_notifiers, n);
}

void vivian_bar_notifier_add(VivianEPState *s, Notifier *n)
{
    notifier_list_add(&s->bar_notifiers, n);
}

bool vivian_link_is_forced_down(VivianEPState *s)
{
    return s->forced_down;
}

void vivian_ep_log_raw(VivianEPState *s, int pci_bar, bool is_write,
                       hwaddr off, unsigned size, uint64_t val)
{
    int i = bar_slot(pci_bar);
    const char *name = i < 0 ? "bar?" : vivian_ep_bars[i].name;

    vivian_log_access(s->log, name, is_write, name, off, size, val, NULL,
                      NULL);
}

/* ------------------------------------------------------------------ MSI */

static uint16_t msi_flags(PCIDevice *pdev)
{
    return pci_get_word(pdev->config + pdev->msi_cap + PCI_MSI_FLAGS);
}

static unsigned msi_mme(uint16_t flags)
{
    return (flags & PCI_MSI_FLAGS_QSIZE) >> 4;
}

static uint32_t msi_mask_reg(PCIDevice *pdev)
{
    uint16_t flags = msi_flags(pdev);

    if (!(flags & PCI_MSI_FLAGS_MASKBIT)) {
        return 0;
    }
    return pci_get_long(pdev->config + pdev->msi_cap +
                        ((flags & PCI_MSI_FLAGS_64BIT) ? PCI_MSI_MASK_64
                                                       : PCI_MSI_MASK_32));
}

bool vivian_msi_can_send(VivianEPState *s, unsigned v, const char **why)
{
    PCIDevice *pdev = PCI_DEVICE(s);
    const char *w = NULL;

    if (v >= VIVIAN_MSI_NVEC) {
        w = "range";
    } else if (s->forced_down) {
        w = "link-down";
    } else if (!msi_enabled(pdev)) {
        w = "msi-off";
    } else if (!vivian_bus_master(s)) {
        w = "bme-off";
    } else if (v >= msi_nr_vectors_allocated(pdev)) {
        w = "mme";
    }
    if (why) {
        *why = w;
    }
    return !w;
}

bool vivian_msi_is_masked(VivianEPState *s, unsigned v)
{
    return v < VIVIAN_MSI_NVEC && msi_is_masked(PCI_DEVICE(s), v);
}

bool vivian_msi_is_pending(VivianEPState *s, unsigned v)
{
    return v < VIVIAN_MSI_NVEC && (s->msi_pending & (1u << v));
}

void vivian_msi_set_expiry(VivianEPState *s, unsigned v, VivianMsiExpiryFn fn,
                           void *opaque)
{
    assert(v < VIVIAN_MSI_NVEC);
    s->msi_expiry[v] = fn;
    s->msi_expiry_opaque[v] = opaque;
}

void vivian_msi(VivianEPState *s, unsigned v)
{
    PCIDevice *pdev = PCI_DEVICE(s);
    const char *why;

    if (!vivian_msi_can_send(s, v, &why)) {
        VLOG_X(s->log, VIVIAN_STREAM_PCI, "msi-drop", "v=%u why=%s", v, why);
        return;
    }
    if (s->link == VIVIAN_LINK_SUSPENDED) {
        /* spec 15.2: MSIs are deferred to D0 */
        s->msi_pending |= 1u << v;
        VLOG_D(s->log, VIVIAN_STREAM_PCI, "msi", "v=%u pending=1 d3=1", v);
        return;
    }
    if (msi_is_masked(pdev, v)) {
        /* spec 6.5: never msi_notify() a masked vector, latch it here */
        s->msi_pending |= 1u << v;
        VLOG_D(s->log, VIVIAN_STREAM_PCI, "msi", "v=%u pending=1", v);
        return;
    }
    msi_notify(pdev, v);
    VLOG_D(s->log, VIVIAN_STREAM_PCI, "msi", "v=%u", v);
}

int vivian_msi_lookup(VivianEPState *s, uint64_t addr, uint32_t data)
{
    PCIDevice *pdev = PCI_DEVICE(s);
    unsigned v, n = msi_enabled(pdev) ? msi_nr_vectors_allocated(pdev) : 0;

    for (v = 0; v < n && v < VIVIAN_MSI_NVEC; v++) {
        MSIMessage m = msi_get_message(pdev, v);

        if (m.address == addr && m.data == data) {
            return v;
        }
    }
    return -1;
}

void vivian_msi_message(VivianEPState *s, uint64_t addr, uint32_t data)
{
    PCIDevice *pdev = PCI_DEVICE(s);
    int v = vivian_msi_lookup(s, addr, data);
    const char *why = NULL;
    MSIMessage m = { .address = addr, .data = data };

    if (v >= 0) {
        vivian_msi(s, v);
        return;
    }
    if (s->forced_down || s->link != VIVIAN_LINK_UP) {
        why = "link-down";
    } else if (!vivian_bus_master(s)) {
        why = "bme-off";
    } else if (vivian_addr_in_own_bar(s, addr, 4)) {
        why = "self-bar";
    }
    if (why) {
        VLOG_X(s->log, VIVIAN_STREAM_PCI, "msi-drop",
               "raw=1 addr=0x%" PRIx64 " data=0x%x why=%s", addr, data, why);
        return;
    }
    msi_send_message(pdev, m);
}

/* Delivers model-pending vectors that became deliverable (spec 6.5). */
static void vivian_ep_deliver_deferred(VivianEPState *s)
{
    PCIDevice *pdev = PCI_DEVICE(s);
    unsigned v;

    if (!s->msi_pending || s->link != VIVIAN_LINK_UP) {
        return;
    }
    for (v = 0; v < VIVIAN_MSI_NVEC; v++) {
        const char *why;

        if (!(s->msi_pending & (1u << v)) ||
            !vivian_msi_can_send(s, v, NULL) || msi_is_masked(pdev, v)) {
            continue;
        }
        s->msi_pending &= ~(1u << v);
        why = s->msi_expiry[v] ? s->msi_expiry[v](s->msi_expiry_opaque[v], v)
                               : NULL;
        if (why) {
            VLOG_D(s->log, VIVIAN_STREAM_PCI, "msi",
                   "v=%u deferred-drop why=%s", v, why);
            continue;
        }
        msi_notify(pdev, v);
        VLOG_D(s->log, VIVIAN_STREAM_PCI, "msi", "v=%u deferred=1", v);
    }
}

static void vivian_ep_drop_pending(VivianEPState *s, const char *why)
{
    unsigned v;

    for (v = 0; v < VIVIAN_MSI_NVEC; v++) {
        if (s->msi_pending & (1u << v)) {
            VLOG_D(s->log, VIVIAN_STREAM_PCI, "msi",
                   "v=%u deferred-drop why=%s", v, why);
        }
    }
    s->msi_pending = 0;
}

/* ----------------------------------------------------------- link state */

static const char *link_name(VivianLinkState l)
{
    switch (l) {
    case VIVIAN_LINK_UP: return "up";
    case VIVIAN_LINK_SUSPENDED: return "suspended";
    default: return "down";
    }
}

static void vivian_ep_set_link(VivianEPState *s, VivianLinkState nl)
{
    VivianLinkEvent ev = { .old_state = s->link, .new_state = nl };

    if (nl == s->link) {
        return;
    }
    if (s->link == VIVIAN_LINK_DOWN && nl == VIVIAN_LINK_UP) {
        s->cycle++;
    }
    s->link = nl;
    ev.cycle = s->cycle;
    VLOG_S(s->log, VIVIAN_STREAM_PCI, "link", "state=%s cycle=%u",
           link_name(nl), s->cycle);
    if (nl == VIVIAN_LINK_DOWN) {
        vivian_ep_drop_pending(s, "link");
        vivian_log_sym_del_prefix(s->log, "ap:");
    }
    notifier_list_notify(&s->link_notifiers, &ev);
}

const char *vivian_msi_addr_sym(uint64_t addr, VivianStr *b)
{
    if (addr == VIRT_GITS_TRANSLATER) {
        return "its";
    }
    if (addr == VIRT_GICV2M_SETSPI) {
        return "v2m";
    }
    g_snprintf(b->s, sizeof(b->s), "0x%" PRIx64, addr);
    return b->s;
}

/*
 * Config-space observer, run after every standard config write (and with
 * from_reset at device reset, where the reset values are taken silently).
 */
static void vivian_ep_observe(VivianEPState *s, bool from_reset)
{
    PCIDevice *pdev = PCI_DEVICE(s);
    uint8_t *cfg = pdev->config;
    uint16_t cmd = pci_get_word(cfg + PCI_COMMAND);
    uint16_t flags = msi_flags(pdev);
    bool m64 = flags & PCI_MSI_FLAGS_64BIT;
    uint64_t addr = pci_get_long(cfg + pdev->msi_cap + PCI_MSI_ADDRESS_LO);
    uint16_t data;
    uint32_t mask = msi_mask_reg(pdev), mchg;
    uint16_t pmcsr = pci_get_word(cfg + VIVIAN_EP_PM_OFFSET + PCI_PM_CTRL);
    bool mem, bme, msien, bits_up, d3;
    VivianLinkState target;
    VivianMsiMaskEvent mev[VIVIAN_MSI_NVEC];
    unsigned nmev = 0, v, i;
    VivianStr b;

    if (m64) {
        addr |= (uint64_t)pci_get_long(cfg + pdev->msi_cap +
                                       PCI_MSI_ADDRESS_HI) << 32;
        data = pci_get_word(cfg + pdev->msi_cap + PCI_MSI_DATA_64);
    } else {
        data = pci_get_word(cfg + pdev->msi_cap + PCI_MSI_DATA_32);
    }

    if (from_reset) {
        /*
         * Take the architectural reset values rather than reading config
         * space: the PCI core may reset it after this hold phase runs.
         */
        s->last_cmd = 0;
        s->last_msi_flags = flags & ~(PCI_MSI_FLAGS_ENABLE |
                                      PCI_MSI_FLAGS_QSIZE);
        s->last_msi_addr = 0;
        s->last_msi_data = 0;
        s->last_msi_mask = 0;
        s->last_pmcsr = pmcsr & ~PCI_PM_CTRL_STATE_MASK;
        for (i = 0; i < VIVIAN_NUM_BARS; i++) {
            if (s->last_bar_addr[i] != PCI_BAR_UNMAPPED) {
                vivian_log_sym_del(s->log, vivian_ep_bars[i].name);
            }
            s->last_bar_addr[i] = PCI_BAR_UNMAPPED;
        }
        vivian_ep_set_link(s, VIVIAN_LINK_DOWN);
        return;
    }

    if ((cmd ^ s->last_cmd) & (PCI_COMMAND_MEMORY | PCI_COMMAND_MASTER)) {
        VLOG_S(s->log, VIVIAN_STREAM_PCI, "pci-cmd", "mem=%d bme=%d",
               !!(cmd & PCI_COMMAND_MEMORY), !!(cmd & PCI_COMMAND_MASTER));
    }
    s->last_cmd = cmd;

    if (((flags ^ s->last_msi_flags) &
         (PCI_MSI_FLAGS_ENABLE | PCI_MSI_FLAGS_QSIZE)) ||
        addr != s->last_msi_addr || data != s->last_msi_data) {
        VLOG_S(s->log, VIVIAN_STREAM_PCI, "msi-cfg",
               "en=%d mme=%u addr=%s data=0x%x",
               !!(flags & PCI_MSI_FLAGS_ENABLE), msi_mme(flags),
               vivian_msi_addr_sym(addr, &b), data);
    }
    s->last_msi_flags = flags;
    s->last_msi_addr = addr;
    s->last_msi_data = data;

    mchg = mask ^ s->last_msi_mask;
    for (v = 0; v < VIVIAN_MSI_NVEC; v++) {
        if (mchg & (1u << v)) {
            bool m = mask & (1u << v);
            VLOG_S(s->log, VIVIAN_STREAM_PCI_MASK, "msi-mask", "v=%u m=%d",
                   v, m);
            mev[nmev++] = (VivianMsiMaskEvent){ .vector = v, .masked = m };
        }
    }
    s->last_msi_mask = mask;

    if ((pmcsr ^ s->last_pmcsr) & PCI_PM_CTRL_STATE_MASK) {
        unsigned st = pmcsr & PCI_PM_CTRL_STATE_MASK;
        if (st == 3) {
            VLOG_S(s->log, VIVIAN_STREAM_PM, "pm", "op=d3hot");
        } else if (st == 0) {
            VLOG_S(s->log, VIVIAN_STREAM_PM, "pm", "op=d0");
        } else {
            VLOG_S(s->log, VIVIAN_STREAM_PM, "pm", "op=d%u", st);
        }
    }
    s->last_pmcsr = pmcsr;

    for (i = 0; i < VIVIAN_NUM_BARS; i++) {
        uint64_t a = pci_get_bar_addr(pdev, vivian_ep_bars[i].pci_bar);
        if (a != s->last_bar_addr[i]) {
            VivianBarEvent bev = {
                .pci_bar = vivian_ep_bars[i].pci_bar,
                .old_addr = s->last_bar_addr[i], .new_addr = a,
            };
            s->last_bar_addr[i] = a;
            if (a == PCI_BAR_UNMAPPED) {
                vivian_log_sym_del(s->log, vivian_ep_bars[i].name);
            } else {
                vivian_log_sym_set(s->log, vivian_ep_bars[i].name, a,
                                   vivian_ep_bars[i].size, 0);
            }
            notifier_list_notify(&s->bar_notifiers, &bev);
        }
    }

    mem = cmd & PCI_COMMAND_MEMORY;
    bme = cmd & PCI_COMMAND_MASTER;
    msien = flags & PCI_MSI_FLAGS_ENABLE;
    bits_up = mem && bme && msien;
    d3 = (pmcsr & PCI_PM_CTRL_STATE_MASK) == 3;
    if (s->rearm_wait_down && !bits_up) {
        s->rearm_wait_down = false;
    }
    if (s->forced_down || s->rearm_wait_down || !bits_up) {
        target = VIVIAN_LINK_DOWN;
    } else if (d3) {
        target = s->link == VIVIAN_LINK_DOWN ? VIVIAN_LINK_DOWN
                                             : VIVIAN_LINK_SUSPENDED;
    } else {
        target = VIVIAN_LINK_UP;
    }
    vivian_ep_set_link(s, target);

    vivian_ep_deliver_deferred(s);

    for (i = 0; i < nmev; i++) {
        notifier_list_notify(&s->msi_mask_notifiers, &mev[i]);
    }
}

void vivian_link_force_down(VivianEPState *s)
{
    if (s->forced_down) {
        return;
    }
    s->forced_down = true;
    s->forced_accesses = 0;
    vivian_dw_set_aliases_enabled(s->dw, false);
    vivian_ep_set_link(s, VIVIAN_LINK_DOWN);
}

void vivian_link_force_up(VivianEPState *s)
{
    if (!s->forced_down) {
        return;
    }
    s->forced_down = false;
    if (s->forced_accesses) {
        VLOG_X(s->log, VIVIAN_STREAM_PCI, "link-down-access",
               "n=%" PRIu64, s->forced_accesses);
    }
    vivian_dw_set_aliases_enabled(s->dw, true);
    /* a new link cycle only starts with a config-bit down -> up transition */
    s->rearm_wait_down = true;
    vivian_ep_observe(s, false);
}

/* ------------------------------------------------------------- BAR MMIO */

static uint64_t ones(unsigned size)
{
    return size >= 8 ? ~0ULL : (1ULL << (size * 8)) - 1;
}

static uint64_t vivian_ep_bar_read(void *opaque, hwaddr addr, unsigned size)
{
    VivianEPBar *bar = opaque;
    VivianEPState *s = bar->s;

    if (s->forced_down) {
        s->forced_accesses++;
        return ones(size);
    }
    if (bar->pci_bar == 0) {
        if (addr >= VIVIAN_BAR0_MBOX &&
            addr < VIVIAN_BAR0_MBOX + VIVIAN_BAR0_MBOX_SIZE) {
            return vivian_mbox_bar0_read(s->mbox, addr - VIVIAN_BAR0_MBOX,
                                         size);
        }
        return vivian_dw_bar0_read(s->dw, addr, size);
    }
    return vivian_dw_fallback_read(s->dw, bar->pci_bar, addr, size);
}

static void vivian_ep_bar_write(void *opaque, hwaddr addr, uint64_t val,
                                unsigned size)
{
    VivianEPBar *bar = opaque;
    VivianEPState *s = bar->s;

    if (s->forced_down) {
        s->forced_accesses++;
        return;
    }
    if (bar->pci_bar == 0) {
        if (addr >= VIVIAN_BAR0_MBOX &&
            addr < VIVIAN_BAR0_MBOX + VIVIAN_BAR0_MBOX_SIZE) {
            vivian_mbox_bar0_write(s->mbox, addr - VIVIAN_BAR0_MBOX, val,
                                   size);
            return;
        }
        vivian_dw_bar0_write(s->dw, addr, val, size);
        return;
    }
    vivian_dw_fallback_write(s->dw, bar->pci_bar, addr, val, size);
}

/*
 * frame-unlock gate for the BARs (vivian-par.h). memory_region_access_valid()
 * calls this before the access is dispatched, i.e. before the memory core
 * engages the device's re-entrancy guard: a vCPU that waits here holds no
 * guard, so the other vCPUs' accesses to the BARs wait here too instead of
 * being refused as re-entrant. Without the BQL (a DMA validity check from a
 * thread that does not hold it) nothing is dispatched yet and nothing waits.
 * False only when the device exited while the access waited: the access is
 * then refused like one to an unmapped address, as if it had arrived after
 * the unplug.
 */
bool vivian_ep_mmio_accepts(VivianEPState *s)
{
    if (!bql_locked() || !s->gate.open) {
        return true;
    }
    return vivian_ep_gate(s, NULL, 0);
}

static bool vivian_ep_bar_accepts(void *opaque, hwaddr addr, unsigned size,
                                  bool is_write, MemTxAttrs attrs)
{
    VivianEPBar *bar = opaque;

    return vivian_ep_mmio_accepts(bar->s);
}

/*
 * impl sizes equal valid sizes: the callbacks (and the transcript) see each
 * guest access with its real width instead of split or widened accesses.
 */
static const MemoryRegionOps vivian_ep_bar_ops = {
    .read = vivian_ep_bar_read,
    .write = vivian_ep_bar_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 1,
        .max_access_size = 8,
        .accepts = vivian_ep_bar_accepts,
    },
    .impl = {
        .min_access_size = 1,
        .max_access_size = 8,
    },
};

/* --------------------------------------------------------- config space */

/*
 * frame-unlock gate for config space and for what a config write triggers
 * (vivian-par.h): the config read/write callbacks, a reset from a secondary
 * bus reset of a bridge above the device, an unplug from a slot power-off.
 * On a vCPU all of these come from a guest config access through the PCI
 * host bridge's ECAM region, whose dispatch engaged the HOST BRIDGE's
 * re-entrancy guard on this thread (the memory core refuses the access
 * instead when the guard is already engaged, so an engaged guard seen here
 * with the BQL held is this thread's: the guest has no other way to reach
 * these callbacks from a vCPU on this machine). It is cleared while the
 * thread waits, so that the other vCPUs' config accesses to any function
 * behind that host bridge are not refused meanwhile. False when the device
 * exited while the thread waited (its config space is gone then).
 */
static bool vivian_ep_config_gate(VivianEPState *s)
{
    PCIBus *root;
    DeviceState *host;
    MemReentrancyGuard *own = NULL;

    if (!s->gate.open) {
        return true;
    }
    root = pci_device_root_bus(PCI_DEVICE(s));
    host = root ? BUS(root)->parent : NULL;
    if (host && qemu_in_vcpu_thread() &&
        host->mem_reentrancy_guard.engaged_in_io) {
        own = &host->mem_reentrancy_guard;
    }
    return vivian_ep_gate(s, &own, 1);
}

static uint32_t vivian_ep_config_read(PCIDevice *pdev, uint32_t addr, int len)
{
    VivianEPState *s = VIVIAN_EP(pdev);
    uint32_t val;

    if (!vivian_ep_config_gate(s)) {
        return ~0u;
    }
    val = pci_default_read_config(pdev, addr, len);

    if (s->cfg.transcript_config) {
        vivian_log_access(s->log, VIVIAN_STREAM_CFG, false, "cfg", addr, len,
                          val, NULL, NULL);
    }
    return val;
}

static void vivian_ep_config_write(PCIDevice *pdev, uint32_t addr,
                                   uint32_t val, int len)
{
    VivianEPState *s = VIVIAN_EP(pdev);

    if (!vivian_ep_config_gate(s)) {
        return;
    }
    if (s->cfg.transcript_config) {
        vivian_log_access(s->log, VIVIAN_STREAM_CFG, true, "cfg", addr, len,
                          val, NULL, NULL);
    }
    pci_default_write_config(pdev, addr, val, len);
    vivian_ep_observe(s, false);
}

/* ---------------------------------------------------------------- hooks */

static void hook_msi_test(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianEPState *s = opaque;
    unsigned v, n = 0;

    if (!vivian_link_is_up(s)) {
        vivian_hook_reply(ctx, "ok 0");
        return;
    }
    if (args && *args) {
        char *end;
        unsigned long one = strtoul(args, &end, 0);
        if (end == args || one >= VIVIAN_MSI_NVEC) {
            vivian_hook_reply(ctx, "bad-vector");
            return;
        }
        vivian_msi(s, one);
        vivian_hook_reply(ctx, "ok 1");
        return;
    }
    for (v = 0; v < VIVIAN_MSI_NVEC; v++) {
        vivian_msi(s, v);
        n++;
    }
    vivian_hook_reply(ctx, "ok %u", n);
}

static void hook_link_down(void *opaque, VivianHookCtx *ctx, const char *args)
{
    vivian_link_force_down(opaque);
    vivian_hook_reply(ctx, "ok");
}

static void hook_link_up(void *opaque, VivianHookCtx *ctx, const char *args)
{
    vivian_link_force_up(opaque);
    vivian_hook_reply(ctx, "ok");
}

static char *vivian_ep_get_hook(Object *obj, Error **errp)
{
    VivianEPState *s = VIVIAN_EP(obj);

    return g_strdup(s->hook_last_reply ? s->hook_last_reply : "");
}

/* qom-get frame-unlock-stats: counters of the gate (vivian-par.h), no transcript */
static char *vivian_ep_get_unlock_stats(Object *obj, Error **errp)
{
    VivianEPState *s = VIVIAN_EP(obj);

    return g_strdup_printf("enabled=%d threads=%u windows=%" PRIu64
                           " locked=%" PRIu64 " waits=%" PRIu64,
                           s->gate.enabled ? 1 : 0, s->cfg.frame_threads_n,
                           s->gate.n_window, s->gate.n_locked,
                           s->gate.n_wait);
}

static void vivian_ep_qmp_hook_done(void *opaque, const char *reply,
                                    size_t len)
{
    VivianEPState *s = opaque;

    g_free(s->hook_last_reply);
    s->hook_last_reply = g_strndup(reply, len);
}

static void vivian_ep_set_hook(Object *obj, const char *value, Error **errp)
{
    VivianEPState *s = VIVIAN_EP(obj);

    if (!DEVICE(obj)->realized) {
        error_setg(errp, "vivian-ep: 'hook' can only be set on a realized "
                   "device (use scenario= for start-up commands)");
        return;
    }
    /*
     * frame-unlock: a QMP command runs in the main loop thread from the
     * iohandler context's bottom half, not from a timer, so the pixel jobs
     * it runs synchronously may open windows (vivian-par.h). What it defers
     * to a timer runs locked.
     */
    vivian_par_gate_allow(&s->gate, true);
    vivian_hooks_exec(s->hooks, VIVIAN_HOOK_SRC_QMP, value,
                      vivian_ep_qmp_hook_done, s);
    vivian_par_gate_allow(&s->gate, false);
}

/* -------------------------------------------------------- reset / life */

static void vivian_ep_reset_hold(Object *obj, ResetType type)
{
    VivianEPState *s = VIVIAN_EP(obj);

    /*
     * frame-unlock: a reset from a vCPU (secondary bus reset of a bridge
     * above the device) would wait until no pixel job runs unlocked (the
     * frame and eye buffers it frees may be in use by one); windows open
     * only on a root bus, where no vCPU can reset the device, so this is a
     * backstop (vivian-par.h).
     */
    if (!vivian_ep_config_gate(s)) {
        return;
    }
    VLOG_S(s->log, VIVIAN_STREAM_PCI, "reset", NULL);
    s->forced_down = false;
    s->rearm_wait_down = false;
    vivian_ep_observe(s, true);
    s->msi_pending = 0;

    vivian_vspace_reset(s->vspace);
    vivian_dw_reset(s->dw);
    vivian_hdma_reset(s->hdma);
    vivian_mbox_reset(s->mbox);
    vivian_ipc_reset(s->ipc);
    vivian_pm_reset(s->pm);
    vivian_rsc_reset(s->rsc);
    vivian_vq_reset(s->vq);
    vivian_rpmsg_reset(s->rpmsg);
    vivian_literpc_reset(s->lrpc);
    vivian_lq_reset(s->lq);
    vivian_trk_reset(s->trk);
    vivian_simctl_reset(s->simctl);
    vivian_sns_reset(s->sns);
    vivian_tsync_reset(s->tsync);
    vivian_frame_reset(s->frame);
    vivian_eyes_reset(s->eyes);
    vivian_display_reset(s->display);
    vivian_replay_reset(s->replay);
    vivian_hooks_reset(s->hooks);
}

static void vivian_ep_exit(PCIDevice *pdev)
{
    VivianEPState *s = VIVIAN_EP(pdev);

    /*
     * frame-unlock: windows open only while the device sits on a root bus,
     * from which no vCPU can unplug it (vivian-par.h), so exit never meets
     * an open window; the wait stays as a backstop. If it did wait and the
     * device was torn down meanwhile by a second unplug path, this one does
     * nothing more. Ways in that waited at the gate see "dead" and touch
     * nothing.
     */
    if (!vivian_ep_config_gate(s)) {
        return;
    }
    s->dead = true;
    vivian_par_gate_stop(&s->gate);

    /*
     * Stop every module's timers before the V address space and the log go
     * (unplug / realize failure); finalize only frees them. CORE modules by
     * their reset, the others by timer-only helpers that are safe on a
     * module whose realize never ran (no logging, no V accesses).
     */
    vivian_mbox_reset(s->mbox);
    vivian_ipc_reset(s->ipc);
    vivian_pm_reset(s->pm);
    vivian_rsc_stop_timers(s->rsc);
    vivian_vq_stop(s->vq);
    vivian_literpc_stop_timers(s->lrpc);
    vivian_lq_stop_timers(s->lq);
    vivian_sns_stop_timers(s->sns);
    vivian_tsync_stop_timers(s->tsync);
    vivian_hdma_stop_timers(s->hdma);
    vivian_frame_unrealize(s->frame);
    vivian_display_stop_timers(s->display);
    vivian_hooks_stop_timers(s->hooks);
    /*
     * No pixel job can be in flight: every one runs inside one call of model
     * code, and an unlocked one holds the gate open, which was waited for.
     */
    vivian_par_free(s->par);
    s->par = NULL;
    if (s->migration_blocker) {
        migrate_del_blocker(&s->migration_blocker);
    }
    vivian_vspace_unrealize(s->vspace);
    if (pci_is_express(pdev) && pdev->exp.exp_cap) {
        pcie_cap_exit(pdev);
    }
    msi_uninit(pdev);
    vivian_log_close(s->log);
}

static bool vivian_ep_check_config(VivianEPState *s, Error **errp)
{
    VivianConfig *c = &s->cfg;

    if (!c->a55_gate || !strcmp(c->a55_gate, "vec11")) {
        c->a55_gate_hs = false;
    } else if (!strcmp(c->a55_gate, "hs")) {
        c->a55_gate_hs = true;
    } else {
        error_setg(errp, "vivian-ep: a55-gate must be 'vec11' or 'hs'");
        return false;
    }
    if (!c->rsc_chans || !strcmp(c->rsc_chans, "template")) {
        c->rsc_chans_dt = false;
    } else if (!strcmp(c->rsc_chans, "dt")) {
        c->rsc_chans_dt = true;
    } else {
        error_setg(errp, "vivian-ep: rsc-chans must be 'template' or 'dt'");
        return false;
    }
    if (c->slam_rate_hz == 0 || c->slam_rate_hz > 1000) {
        error_setg(errp, "vivian-ep: slam-rate-hz must be 1..1000");
        return false;
    }
    if (!c->pose_basis || !strcmp(c->pose_basis, "raw")) {
        c->pose_basis_app = false;
    } else if (!strcmp(c->pose_basis, "app")) {
        c->pose_basis_app = true;
    } else {
        error_setg(errp, "vivian-ep: pose-basis must be 'raw' or 'app'");
        return false;
    }
    /*
     * frame-threads, frame-mr-threads and the environment are checked here
     * and not only when a pixel loop is configured, so a bad value is refused
     * whatever the frame settings; vivian_ep_par() uses the resolved count.
     */
    if (!vivian_par_threads(c->frame_threads, c->frame_mr_threads,
                            &c->frame_threads_n, errp)) {
        return false;
    }
    /* frame-unlock and VIVIAN_FRAME_UNLOCK, likewise checked in any case */
    if (!vivian_par_unlock(c->frame_unlock, &c->frame_unlock_on, errp)) {
        return false;
    }
    s->gate.enabled = c->frame_unlock_on;
    return true;
}

/*
 * frame-unlock=off (the default) with one thread keeps the pre-round-5 NULL
 * pool (inline, BQL held); with frame-unlock on even one thread gets a pool,
 * so that its single range can run in a window.
 */
VivianPar *vivian_ep_par(VivianEPState *s)
{
    if (s->cfg.frame_threads_n <= 1 && !s->cfg.frame_unlock_on) {
        return NULL;
    }
    if (!s->par) {
        s->par = vivian_par_new(s->cfg.frame_threads_n,
                                s->cfg.frame_unlock_on ? &s->gate : NULL);
    }
    return s->par;
}

/* a reference vivian_ep_gate() could not drop on the spot (see there) */
static void vivian_ep_unref_bh(void *opaque)
{
    object_unref(OBJECT(opaque));
}

bool vivian_ep_gate(VivianEPState *s, MemReentrancyGuard *const *own,
                    unsigned n_own)
{
    if (!s->gate.open) {
        return true;                /* no wait: exactly the locked behaviour */
    }
    /*
     * The reference keeps the object (and the gate inside it) alive while
     * this thread sleeps, whatever happens to the device meanwhile; "dead"
     * is read before it is dropped.
     */
    object_ref(OBJECT(s));
    vivian_par_gate_wait(&s->gate, own, n_own);
    if (!s->dead) {
        /* realized: the parent's reference remains, this is not the last */
        object_unref(OBJECT(s));
        return true;
    }
    /*
     * The device exited (unplug) while this thread waited, so the reference
     * may be the last one. Dropping it here would finalize the object under
     * the caller, whose way in is still on the stack (a console walking its
     * listeners, one of them the frame tap's inside this object; the reset
     * code); the main loop drops it once that has unwound.
     */
    aio_bh_schedule_oneshot(qemu_get_aio_context(), vivian_ep_unref_bh, s);
    return false;
}

void vivian_ep_gate_veto(VivianEPState *s, bool on)
{
    vivian_par_gate_veto(&s->gate, on);
}

void vivian_ep_gate_allow(VivianEPState *s, bool on)
{
    vivian_par_gate_allow(&s->gate, on);
}

void vivian_ep_gate_lend(VivianEPState *s, MemReentrancyGuard *const *guards,
                         unsigned n)
{
    vivian_par_gate_lend(&s->gate, guards, n);
}

bool vivian_ep_gate_open(VivianEPState *s)
{
    return s->gate.open;
}

static void vivian_ep_realize(PCIDevice *pdev, Error **errp)
{
    VivianEPState *s = VIVIAN_EP(pdev);
    VivianLogConfig lc = {
        .vtime = s->cfg.transcript_vtime,
        .coalesce = s->cfg.transcript_coalesce,
    };
    int i, pos;

    s->dead = false;
    if (!vivian_ep_check_config(s, errp)) {
        return;
    }
    /* frame-unlock: windows only on a root bus (vivian-par.h) */
    vivian_par_gate_start(&s->gate, pci_bus_is_root(pci_get_bus(pdev)));
    if (!vivian_log_open(s->log, s->cfg.transcript, &lc, errp)) {
        return;
    }
    if (s->cfg.hs_retry_ms < 2000) {
        VLOG_X(s->log, VIVIAN_STREAM_MODEL, "config",
               "hs-retry=%u below-2000ms=1", s->cfg.hs_retry_ms);
    }

    pci_config_set_interrupt_pin(pdev->config, 0);   /* MSI only, no INTx */

    /*
     * pci_add_capability() puts each new capability at the head of the
     * list, so add them in reverse to get the chain PM -> MSI -> PCIe.
     */
    if (pci_bus_is_express(pci_get_bus(pdev)) &&
        pcie_endpoint_cap_init(pdev, VIVIAN_EP_EXP_OFFSET) < 0) {
        error_setg(errp, "vivian-ep: cannot add the PCI Express capability");
        goto fail;
    }
    if (msi_init(pdev, VIVIAN_EP_MSI_OFFSET, VIVIAN_EP_MSI_VECTORS, true,
                 s->cfg.msi_pvm, errp) < 0) {
        goto fail;
    }
    pos = pci_pm_init(pdev, VIVIAN_EP_PM_OFFSET, errp);
    if (pos < 0) {
        goto fail;
    }
    pci_set_word(pdev->config + pos + PCI_PM_PMC, PCI_PM_CAP_VER_1_2);
    pci_set_word(pdev->config + pos + PCI_PM_CTRL, PCI_PM_CTRL_NO_SOFT_RESET);
    pci_set_word(pdev->wmask + pos + PCI_PM_CTRL, PCI_PM_CTRL_STATE_MASK);

    for (i = 0; i < VIVIAN_NUM_BARS; i++) {
        VivianEPBar *bar = &s->bar[i];
        g_autofree char *name = g_strdup_printf("vivian-ep.%s",
                                                vivian_ep_bars[i].name);
        g_autofree char *mmio_name = g_strdup_printf("%s.mmio", name);

        bar->s = s;
        bar->pci_bar = vivian_ep_bars[i].pci_bar;
        bar->name = vivian_ep_bars[i].name;
        memory_region_init(&bar->container, OBJECT(s), name,
                           vivian_ep_bars[i].size);
        memory_region_init_io(&bar->mmio, OBJECT(s), &vivian_ep_bar_ops, bar,
                              mmio_name, vivian_ep_bars[i].size);
        /*
         * The re-entrancy guard stays on for every BAR: the BAR2/BAR4
         * fallback translates into V and reaches I/O regions of this same
         * device, and those V regions (vivian-vspace.c) are the ones that
         * bypass the guard. AP DMA into the own BARs is refused separately
         * (vivian_addr_in_own_bar).
         */
        memory_region_add_subregion(&bar->container, 0, &bar->mmio);
        pci_register_bar(pdev, vivian_ep_bars[i].pci_bar,
                         PCI_BASE_ADDRESS_SPACE_MEMORY |
                         PCI_BASE_ADDRESS_MEM_TYPE_64,
                         &bar->container);
        s->last_bar_addr[i] = PCI_BAR_UNMAPPED;
    }

    /* no VMState for the model's protocol state: refuse migration/savevm */
    error_setg(&s->migration_blocker,
               "vivian-ep: device model state is not migratable");
    if (migrate_add_blocker(&s->migration_blocker, errp) < 0) {
        return;
    }

    vivian_hooks_register(s->hooks, "msi-test", hook_msi_test, s,
                          "msi-test [v]: send vector v (default 0..31)");
    vivian_hooks_register(s->hooks, "link-down", hook_link_down, s,
                          "link-down: BARs read all-ones, no MSI/DMA");
    vivian_hooks_register(s->hooks, "link-up", hook_link_up, s,
                          "link-up: restore BARs (new cycle after re-enable)");

    /* module realize order = notifier order (see vivian-types.h) */
    if (!vivian_vspace_realize(s->vspace, errp) ||
        !vivian_dw_realize(s->dw, errp) ||
        !vivian_mbox_realize(s->mbox, errp) ||
        !vivian_ipc_realize(s->ipc, errp) ||
        !vivian_pm_realize(s->pm, errp) ||
        !vivian_rsc_realize(s->rsc, errp) ||
        !vivian_vq_realize(s->vq, errp) ||
        !vivian_rpmsg_realize(s->rpmsg, errp) ||
        !vivian_literpc_realize(s->lrpc, errp) ||
        !vivian_lq_realize(s->lq, errp) ||
        !vivian_trk_realize(s->trk, errp) ||
        !vivian_simctl_realize(s->simctl, errp) ||
        !vivian_sns_realize(s->sns, errp) ||
        !vivian_tsync_realize(s->tsync, errp) ||
        !vivian_hdma_realize(s->hdma, errp) ||
        !vivian_timing_realize(s, errp) ||
        !vivian_frame_realize(s->frame, errp) ||
        !vivian_display_realize(s->display, errp) ||
        !vivian_eyes_realize(s->eyes, errp) ||
        !vivian_replay_realize(s->replay, errp) ||
        !vivian_preview_realize(s->preview, errp) ||
        !vivian_hooks_realize(s->hooks, errp)) {
        goto fail;
    }
    return;

fail:
    vivian_ep_exit(pdev);
}

static void vivian_ep_instance_init(Object *obj)
{
    VivianEPState *s = VIVIAN_EP(obj);

    s->log = vivian_log_new();
    vivian_par_gate_init(&s->gate, DEVICE(s));
    notifier_list_init(&s->link_notifiers);
    notifier_list_init(&s->msi_mask_notifiers);
    notifier_list_init(&s->bar_notifiers);
    s->hooks = vivian_hooks_new(s);
    s->vspace = vivian_vspace_new(s);
    s->dw = vivian_dw_new(s);
    s->mbox = vivian_mbox_new(s);
    s->ipc = vivian_ipc_new(s);
    s->pm = vivian_pm_new(s);
    s->rsc = vivian_rsc_new(s);
    s->vq = vivian_vq_new(s);
    s->rpmsg = vivian_rpmsg_new(s);
    s->lrpc = vivian_literpc_new(s);
    s->lq = vivian_lq_new(s);
    s->trk = vivian_trk_new(s);
    s->simctl = vivian_simctl_new(s);
    s->sns = vivian_sns_new(s);
    s->tsync = vivian_tsync_new(s);
    s->hdma = vivian_hdma_new(s);
    s->frame = vivian_frame_new(s);
    s->eyes = vivian_eyes_new(s);
    s->display = vivian_display_new(s);
    s->replay = vivian_replay_new(s);
    s->preview = vivian_preview_new(s);
}

static void vivian_ep_instance_finalize(Object *obj)
{
    VivianEPState *s = VIVIAN_EP(obj);

    /* reverse creation order; every _free handles a never-realized module */
    vivian_timing_free(s->timing);
    vivian_preview_free(s->preview);
    vivian_replay_free(s->replay);
    vivian_display_free(s->display);
    vivian_eyes_free(s->eyes);
    vivian_frame_free(s->frame);
    vivian_hdma_free(s->hdma);
    vivian_tsync_free(s->tsync);
    vivian_sns_free(s->sns);
    vivian_simctl_free(s->simctl);
    vivian_trk_free(s->trk);
    vivian_lq_free(s->lq);
    vivian_literpc_free(s->lrpc);
    vivian_rpmsg_free(s->rpmsg);
    vivian_vq_free(s->vq);
    vivian_rsc_free(s->rsc);
    vivian_pm_free(s->pm);
    vivian_ipc_free(s->ipc);
    vivian_mbox_free(s->mbox);
    vivian_dw_free(s->dw);
    vivian_vspace_free(s->vspace);
    vivian_hooks_free(s->hooks);
    vivian_log_free(s->log);
    vivian_par_free(s->par);        /* NULL after a device exit */
    vivian_par_gate_destroy(&s->gate);
    g_free(s->hook_last_reply);
}

static const Property vivian_ep_properties[] = {
    DEFINE_PROP_STRING("transcript", VivianEPState, cfg.transcript),
    DEFINE_PROP_BOOL("transcript-config", VivianEPState,
                     cfg.transcript_config, false),
    DEFINE_PROP_BOOL("transcript-vtime", VivianEPState, cfg.transcript_vtime,
                     false),
    DEFINE_PROP_BOOL("transcript-coalesce", VivianEPState,
                     cfg.transcript_coalesce, true),
    DEFINE_PROP_BOOL("msi-per-vector-mask", VivianEPState, cfg.msi_pvm, true),
    DEFINE_PROP_STRING("scenario", VivianEPState, cfg.scenario),
    DEFINE_PROP_UINT32("hs-delay", VivianEPState, cfg.hs_delay_ms, 500),
    DEFINE_PROP_UINT32("hs-retry", VivianEPState, cfg.hs_retry_ms, 2000),
    DEFINE_PROP_UINT32("hs-retry-max", VivianEPState, cfg.hs_retry_max, 60),
    DEFINE_PROP_UINT32("hs-resp-delay", VivianEPState, cfg.hs_resp_delay_ms,
                       10),
    DEFINE_PROP_UINT32("hs-resp-timeout", VivianEPState,
                       cfg.hs_resp_timeout_ms, 1000),
    DEFINE_PROP_UINT32("hs-post-delay", VivianEPState, cfg.hs_post_delay_ms,
                       1000),
    DEFINE_PROP_BOOL("heartbeat", VivianEPState, cfg.heartbeat, false),
    DEFINE_PROP_STRING("a55-gate", VivianEPState, cfg.a55_gate),
    DEFINE_PROP_UINT32("a55-vec11-timeout", VivianEPState,
                       cfg.a55_vec11_timeout_ms, 5000),
    DEFINE_PROP_STRING("rsc-chans", VivianEPState, cfg.rsc_chans),
    DEFINE_PROP_UINT32("svc-addr-tracking", VivianEPState,
                       cfg.svc_addr_tracking, VIVIAN_RPMSG_ADDR_TRACKING),
    DEFINE_PROP_UINT32("svc-addr-eye-tracking", VivianEPState,
                       cfg.svc_addr_eye_tracking, VIVIAN_RPMSG_ADDR_EYE_TRK),
    DEFINE_PROP_UINT32("svc-addr-simctl", VivianEPState, cfg.svc_addr_simctl,
                       VIVIAN_RPMSG_ADDR_SIMCTL),
    DEFINE_PROP_STRING("ns-extra", VivianEPState, cfg.ns_extra),
    DEFINE_PROP_BOOL("pose-producer", VivianEPState, cfg.pose_producer, false),
    DEFINE_PROP_UINT32("slam-rate-hz", VivianEPState, cfg.slam_rate_hz, 100),
    DEFINE_PROP_UINT8("pose-confidence", VivianEPState, cfg.pose_confidence, 3),
    DEFINE_PROP_STRING("pose-basis", VivianEPState, cfg.pose_basis),
    DEFINE_PROP_UINT64("vclock-offset", VivianEPState, cfg.vclock_offset_ns,
                       1000000000000ULL),
    DEFINE_PROP_UINT32("pm-ack-delay", VivianEPState, cfg.pm_ack_delay_ms,
                       20),
    /* stage B8: sensor service and time-sync peer (docs/b8-model.md) */
    DEFINE_PROP_UINT32("svc-addr-sensor", VivianEPState, cfg.svc_addr_sensor,
                       VIVIAN_RPMSG_ADDR_SENSOR),
    DEFINE_PROP_STRING("sensor-run", VivianEPState, cfg.sensor_run),
    DEFINE_PROP_STRING("sensor-flick", VivianEPState, cfg.sensor_flick),
    DEFINE_PROP_BOOL("tsync", VivianEPState, cfg.tsync, false),
    DEFINE_PROP_INT64("tsync-v0", VivianEPState, cfg.tsync_v0, 5000000000LL),
    DEFINE_PROP_INT32("tsync-ppm", VivianEPState, cfg.tsync_ppm, 20),
    DEFINE_PROP_INT64("tsync-mcu-off", VivianEPState, cfg.tsync_mcu_off,
                      100000),
    DEFINE_PROP_UINT32("tsync-ipc-delay", VivianEPState,
                       cfg.tsync_ipc_delay_us, 2000),
    DEFINE_PROP_UINT32("tsync-cnt-period", VivianEPState,
                       cfg.tsync_cnt_period, 0),
    /* stage B6: HDMA engine (docs/b6-model.md) */
    DEFINE_PROP_UINT32("hdma-ap-chans", VivianEPState, cfg.hdma_ap_chans, 3),
    DEFINE_PROP_UINT32("hdma-delay-us", VivianEPState, cfg.hdma_delay_us, 0),
    /* stage B11 (docs/b11-frame-interface.md) */
    DEFINE_PROP_STRING("frame-tap", VivianEPState, cfg.frame_tap),
    DEFINE_PROP_STRING("frame-console", VivianEPState, cfg.frame_console),
    DEFINE_PROP_STRING("frame-dir", VivianEPState, cfg.frame_dir),
    DEFINE_PROP_STRING("frame-mark", VivianEPState, cfg.frame_mark),
    DEFINE_PROP_UINT32("frame-mark-cell", VivianEPState, cfg.frame_mark_cell,
                       VIVIAN_FRAME_MARK_CELL_DEF),
    DEFINE_PROP_STRING("frame-mark-origin", VivianEPState,
                       cfg.frame_mark_origin),
    DEFINE_PROP_STRING("frame-mode", VivianEPState, cfg.frame_mode),
    DEFINE_PROP_UINT32("frame-max", VivianEPState, cfg.frame_max, 0),
    DEFINE_PROP_BOOL("frame-dup", VivianEPState, cfg.frame_dup, false),
    /* stage B13 (docs/b13-eye-backend.md) */
    DEFINE_PROP_STRING("frame-eyes", VivianEPState, cfg.frame_eyes),
    DEFINE_PROP_STRING("frame-eye-split", VivianEPState, cfg.frame_eye_split),
    DEFINE_PROP_STRING("frame-eye-panel", VivianEPState, cfg.frame_eye_panel),
    DEFINE_PROP_STRING("frame-eye-fit", VivianEPState, cfg.frame_eye_fit),
    DEFINE_PROP_STRING("frame-eye-tag", VivianEPState, cfg.frame_eye_tag),
    DEFINE_PROP_STRING("frame-eye-link", VivianEPState, cfg.frame_eye_link),
    DEFINE_PROP_STRING("frame-eye-unfold", VivianEPState,
                       cfg.frame_eye_unfold),
    DEFINE_PROP_STRING("frame-eye-dfs-row", VivianEPState,
                       cfg.frame_eye_dfs_row),
    DEFINE_PROP_STRING("frame-eye-dfs-invalid", VivianEPState,
                       cfg.frame_eye_dfs_invalid),
    /* stage B18: MR passthrough (docs/b18-mr-plan.md) */
    DEFINE_PROP_STRING("frame-alpha", VivianEPState, cfg.frame_alpha),
    DEFINE_PROP_STRING("frame-mr-camera", VivianEPState, cfg.frame_mr_camera),
    DEFINE_PROP_STRING("frame-mr-inject", VivianEPState, cfg.frame_mr_inject),
    DEFINE_PROP_STRING("frame-mr-reproject", VivianEPState,
                       cfg.frame_mr_reproject),
    DEFINE_PROP_STRING("frame-mr-hz", VivianEPState, cfg.frame_mr_hz),
    DEFINE_PROP_STRING("frame-mr-stall", VivianEPState, cfg.frame_mr_stall),
    /*
     * M5.11: threads of the device's pixel loops, one pool (vivian-par.h);
     * frame-mr-threads is the round-2 name, kept as an alias
     */
    DEFINE_PROP_UINT32("frame-threads", VivianEPState, cfg.frame_threads, 0),
    DEFINE_PROP_UINT32("frame-mr-threads", VivianEPState,
                       cfg.frame_mr_threads, 0),
    /* M5.11 round 5: pixel jobs with the BQL released (vivian-par.h) */
    DEFINE_PROP_ON_OFF_AUTO("frame-unlock", VivianEPState, cfg.frame_unlock,
                            ON_OFF_AUTO_AUTO),
    DEFINE_PROP_STRING("sim-replay", VivianEPState, cfg.sim_replay),
    DEFINE_PROP_CHR("sim-live", VivianEPState, cfg.sim_live),
    DEFINE_PROP_STRING("frame-preview", VivianEPState, cfg.frame_preview),
    DEFINE_PROP_BOOL("frame-hash", VivianEPState, cfg.frame_hash, true),
    DEFINE_PROP_STRING("frame-timing", VivianEPState, cfg.frame_timing),
    DEFINE_PROP_STRING("frame-preview-size", VivianEPState, cfg.frame_preview_size),
    DEFINE_PROP_STRING("frame-screen-chroma", VivianEPState,
                       cfg.frame_screen_chroma),
    DEFINE_PROP_STRING("frame-screen-uniformity", VivianEPState,
                       cfg.frame_screen_uniformity),
    DEFINE_PROP_STRING("frame-screen-gamma", VivianEPState,
                       cfg.frame_screen_gamma),
    DEFINE_PROP_STRING("frame-screen-tonemap", VivianEPState,
                       cfg.frame_screen_tonemap),
    DEFINE_PROP_STRING("frame-screen-lut3d", VivianEPState,
                       cfg.frame_screen_lut3d),
    DEFINE_PROP_STRING("frame-gate", VivianEPState, cfg.frame_gate),
    DEFINE_PROP_STRING("frame-inject", VivianEPState, cfg.frame_inject),
    /* stage B12: display control service (docs/b12-display-rpc.md) */
    DEFINE_PROP_UINT32("svc-addr-display", VivianEPState, cfg.svc_addr_display,
                       VIVIAN_RPMSG_ADDR_DISPLAY),
    DEFINE_PROP_STRING("display", VivianEPState, cfg.display),
    DEFINE_PROP_STRING("display-gate", VivianEPState, cfg.display_gate),
    DEFINE_PROP_STRING("display-size-dpu", VivianEPState,
                       cfg.display_size_dpu),
    DEFINE_PROP_STRING("display-size-bypass", VivianEPState,
                       cfg.display_size_bypass),
    DEFINE_PROP_UINT32("display-ready", VivianEPState, cfg.display_ready_ms,
                       20),
    DEFINE_PROP_UINT32("display-boot-timeout", VivianEPState,
                       cfg.display_boot_timeout_ms, 1250),
    DEFINE_PROP_UINT32("display-fps-max", VivianEPState, cfg.display_fps_max,
                       240),
    DEFINE_PROP_UINT32("display-vendor-max", VivianEPState,
                       cfg.display_vendor_max, 2),
    DEFINE_PROP_BOOL("display-report", VivianEPState, cfg.display_report,
                     true),
    DEFINE_PROP_BOOL("frame-csv-drops", VivianEPState, cfg.frame_csv_drops,
                     false),
};

static void vivian_ep_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    ResettableClass *rc = RESETTABLE_CLASS(klass);
    PCIDeviceClass *k = PCI_DEVICE_CLASS(klass);

    k->realize = vivian_ep_realize;
    k->exit = vivian_ep_exit;
    k->config_read = vivian_ep_config_read;
    k->config_write = vivian_ep_config_write;
    k->vendor_id = VIVIAN_EP_VENDOR_ID;
    k->device_id = VIVIAN_EP_DEVICE_ID;
    k->subsystem_vendor_id = VIVIAN_EP_SUBSYS_VENDOR;
    k->subsystem_id = VIVIAN_EP_SUBSYS_ID;
    k->revision = 0;
    k->class_id = PCI_CLASS_PROCESSOR_CO;

    rc->phases.hold = vivian_ep_reset_hold;

    dc->desc = "Vivian co-processor PCIe endpoint (stage B model)";
    device_class_set_props(dc, vivian_ep_properties);
    object_class_property_add_str(klass, "hook", vivian_ep_get_hook,
                                  vivian_ep_set_hook);
    object_class_property_set_description(klass, "hook",
        "set: run a test-hook command (spec 16); get: last completed reply");
    object_class_property_add_str(klass, "frame-unlock-stats",
                                  vivian_ep_get_unlock_stats, NULL);
    object_class_property_set_description(klass, "frame-unlock-stats",
        "get: frame-unlock gate counters (windows opened, jobs kept locked, "
        "waits at the gate)");
    set_bit(DEVICE_CATEGORY_MISC, dc->categories);
}

static const TypeInfo vivian_ep_types[] = {
    {
        .name          = TYPE_VIVIAN_EP,
        .parent        = TYPE_PCI_DEVICE,
        .instance_size = sizeof(VivianEPState),
        .instance_init = vivian_ep_instance_init,
        .instance_finalize = vivian_ep_instance_finalize,
        .class_init    = vivian_ep_class_init,
        .interfaces    = (const InterfaceInfo[]) {
            { INTERFACE_PCIE_DEVICE },
            { },
        },
    },
};

DEFINE_TYPES(vivian_ep_types)
