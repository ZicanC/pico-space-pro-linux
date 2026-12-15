/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: CPUSS control page and suspend request.
 * Specification: docs/device-spec.md section 15 (15.1 CPUSS page, 15.2
 * suspend request / D states). Interface and log formats: vivian-pm.h.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-ipc.h"
#include "vivian-pm.h"
#include "vivian-vspace.h"

#define CPUSS_ACK_VALUE     3
#define CPUSS_ACK_DONE      0xffffffffu

struct VivianPM {
    VivianEPState *s;
    bool realized;
    uint8_t regs[VIVIAN_V_CPUSS_SIZE];
    MemoryRegion mr;
    QEMUTimer *ack_timer;
};

static uint32_t ld32(const uint8_t *p)
{
    return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void st32(uint8_t *p, uint32_t v)
{
    p[0] = v;
    p[1] = v >> 8;
    p[2] = v >> 16;
    p[3] = v >> 24;
}

static const char *cpuss_sym(hwaddr off)
{
    switch (off) {
    case VIVIAN_CPUSS_SUSPEND: return "SUSPEND";
    case VIVIAN_CPUSS_RESUME: return "RESUME";
    default: return NULL;
    }
}

static uint64_t cpuss_read(void *opaque, hwaddr off, unsigned size)
{
    VivianPM *pm = opaque;
    uint64_t v = 0;
    unsigned i;

    for (i = 0; i < size && off + i < sizeof(pm->regs); i++) {
        v |= (uint64_t)pm->regs[off + i] << (8 * i);
    }
    vivian_log_access(pm->s->log, VIVIAN_STREAM_PM, false, "cpuss", off, size,
                      v, cpuss_sym(off), NULL);
    return v;
}

static void cpuss_ack(void *opaque)
{
    VivianPM *pm = opaque;

    if (ld32(&pm->regs[VIVIAN_CPUSS_SUSPEND]) != 1) {
        return;                         /* withdrawn meanwhile */
    }
    st32(&pm->regs[VIVIAN_CPUSS_SUSPEND], CPUSS_ACK_VALUE);
    VLOG_S(pm->s->log, VIVIAN_STREAM_PM, "pm", "op=cpuss-238 ack=0x%x",
           CPUSS_ACK_VALUE);
}

static void cpuss_write(void *opaque, hwaddr off, uint64_t val, unsigned size)
{
    VivianPM *pm = opaque;
    unsigned i;

    vivian_log_access(pm->s->log, VIVIAN_STREAM_PM, true, "cpuss", off, size,
                      val, cpuss_sym(off), NULL);
    for (i = 0; i < size && off + i < sizeof(pm->regs); i++) {
        pm->regs[off + i] = val >> (8 * i);
    }
    if (off == VIVIAN_CPUSS_SUSPEND && size == 4) {
        uint32_t v = val;
        if (v == CPUSS_ACK_DONE) {
            timer_del(pm->ack_timer);
            st32(&pm->regs[VIVIAN_CPUSS_SUSPEND], 0);
            VLOG_S(pm->s->log, VIVIAN_STREAM_PM, "pm", "op=suspend-ack-done");
        } else {
            VLOG_S(pm->s->log, VIVIAN_STREAM_PM, "pm", "op=cpuss-238 val=0x%x",
                   v);
            if (v == 1) {
                timer_mod(pm->ack_timer,
                          qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) +
                          pm->s->cfg.pm_ack_delay_ms);
            } else {
                timer_del(pm->ack_timer);
            }
        }
    } else if (off == VIVIAN_CPUSS_RESUME && size == 4) {
        VLOG_S(pm->s->log, VIVIAN_STREAM_PM, "pm", "op=cpuss-240 val=0x%x",
               (uint32_t)val);
    }
}

/* frame-unlock gate (vivian-par.h): reached through an iATU alias of a BAR */
static bool cpuss_accepts(void *opaque, hwaddr addr, unsigned size,
                          bool is_write, MemTxAttrs attrs)
{
    VivianPM *pm = opaque;

    return vivian_ep_mmio_accepts(pm->s);
}

static const MemoryRegionOps cpuss_ops = {
    .read = cpuss_read,
    .write = cpuss_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8,
               .accepts = cpuss_accepts },
    .impl = { .min_access_size = 1, .max_access_size = 8 },
};

int vivian_pm_suspend_request(VivianPM *pm)
{
    static const uint32_t w[VIVIAN_IPC_WORDS] = { VIVIAN_MSGID_SUSPEND };

    VLOG_S(pm->s->log, VIVIAN_STREAM_PM, "pm", "op=suspend-req");
    return vivian_ipc_send(pm->s->ipc, VIVIAN_MSGID_RX_CHAN(w[0]), w,
                           VIVIAN_IPC_WORDS);
}

bool vivian_pm_is_suspended(VivianPM *pm)
{
    return vivian_link_state(pm->s) == VIVIAN_LINK_SUSPENDED;
}

static void hook_suspend(void *opaque, VivianHookCtx *ctx, const char *args)
{
    int r = vivian_pm_suspend_request(opaque);

    if (r < 0) {
        vivian_hook_reply(ctx, "err %d", r);
    } else {
        vivian_hook_reply(ctx, "ok");
    }
}

VivianPM *vivian_pm_new(VivianEPState *s)
{
    VivianPM *pm = g_new0(VivianPM, 1);

    pm->s = s;
    return pm;
}

bool vivian_pm_realize(VivianPM *pm, Error **errp)
{
    VivianEPState *s = pm->s;

    memory_region_init_io(&pm->mr, OBJECT(s), &cpuss_ops, pm, "vivian.cpuss",
                          VIVIAN_V_CPUSS_SIZE);
    vivian_vspace_add_io(s->vspace, VIVIAN_V_CPUSS, &pm->mr);
    pm->ack_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, cpuss_ack, pm);
    vivian_hooks_register(s->hooks, "suspend", hook_suspend, pm,
                          "suspend: send 0x22131309 on (4,1)");
    pm->realized = true;
    return true;
}

void vivian_pm_reset(VivianPM *pm)
{
    memset(pm->regs, 0, sizeof(pm->regs));
    if (pm->ack_timer) {
        timer_del(pm->ack_timer);
    }
}

void vivian_pm_free(VivianPM *pm)
{
    if (!pm) {
        return;
    }
    if (pm->ack_timer) {
        timer_free(pm->ack_timer);
    }
    g_free(pm);
}
