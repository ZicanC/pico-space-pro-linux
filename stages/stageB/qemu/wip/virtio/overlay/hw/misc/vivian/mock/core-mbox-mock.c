/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * PRIVATE TEST MOCK (VIRTIO layer, qemu/wip/virtio only; never merged):
 * only the A55 PL320 block (domain 2, V:0x4061_3000) with the doorbell
 * rule of spec 5.3 (SEND=0 seen + ring known -> memory-mode doorbell, else
 * register mode with SEND := 2 and tx-ack MSI 20+c). Domain 4 (BAR0) is a
 * plain store; register-mode V->AP posting is not mocked.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "system/memory.h"
#include "../vivian-ep.h"
#include "../vivian-hooks.h"
#include "../vivian-ipc.h"
#include "../vivian-mbox.h"
#include "../vivian-vspace.h"

#define MOD "vivian-mbox-mock"

struct VivianMbox {
    VivianEPState *s;
    MemoryRegion plc_a55;
    uint8_t a55[0x1000];
    uint8_t pcie[0x1000];
    bool seen0[VIVIAN_PLC_CHANS];
    uint8_t dr_written[VIVIAN_PLC_CHANS];
};

static uint64_t a55_read(void *opaque, hwaddr off, unsigned size)
{
    VivianMbox *mb = opaque;

    return ldn_le_p(mb->a55 + off, size);
}

static void a55_write(void *opaque, hwaddr off, uint64_t val, unsigned size)
{
    VivianMbox *mb = opaque;
    unsigned c = off / VIVIAN_MBOX_CHAN_STRIDE, reg = off % VIVIAN_MBOX_CHAN_STRIDE;

    stn_le_p(mb->a55 + off, size, val);
    vivian_log_access(mb->s->log, "ipc.d2", true, "plc.a55", off, size, val,
                      NULL, NULL);
    if (c >= VIVIAN_PLC_CHANS) {
        return;
    }
    if (reg >= VIVIAN_MBOX_DR0 && reg < VIVIAN_MBOX_DR0 + 4 * VIVIAN_IPC_WORDS) {
        mb->dr_written[c] |= 1u << ((reg - VIVIAN_MBOX_DR0) / 4);
        return;
    }
    if (reg != VIVIAN_MBOX_SEND) {
        return;
    }
    if (val == 0) {
        mb->seen0[c] = true;
        vivian_ipc_ap_send0(mb->s->ipc, VIVIAN_DOM_A55, c);
    } else if (val == 1) {
        if (mb->seen0[c] && vivian_ipc_ring_known(mb->s->ipc)) {
            mb->seen0[c] = false;
            vivian_ipc_ap_mem_doorbell(mb->s->ipc, c);
        } else {
            VivianIpcMsg m = { .n = 0 };
            unsigned i;

            for (i = 0; i < VIVIAN_IPC_WORDS; i++) {
                m.w[i] = ldl_le_p(mb->a55 + c * VIVIAN_MBOX_CHAN_STRIDE +
                                  VIVIAN_MBOX_DR0 + 4 * i);
                if (mb->dr_written[c] & (1u << i)) {
                    m.n = i + 1;
                }
            }
            mb->dr_written[c] = 0;
            mb->seen0[c] = false;
            stl_le_p(mb->a55 + c * VIVIAN_MBOX_CHAN_STRIDE + VIVIAN_MBOX_SEND,
                     2);
            vivian_msi(mb->s, VIVIAN_MSI_TXACK_A55 + c);
            vivian_ipc_ap_message(mb->s->ipc, VIVIAN_DOM_A55, c, &m);
        }
    }
}

static const MemoryRegionOps a55_ops = {
    .read = a55_read,
    .write = a55_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 8 },
    .impl = { .min_access_size = 1, .max_access_size = 8 },
};

VivianMbox *vivian_mbox_new(VivianEPState *s)
{
    VivianMbox *mb = g_new0(VivianMbox, 1);

    mb->s = s;
    return mb;
}

bool vivian_mbox_realize(VivianMbox *mb, Error **errp)
{
    memory_region_init_io(&mb->plc_a55, OBJECT(mb->s), &a55_ops, mb,
                          "vivian-mbox-mock.a55", sizeof(mb->a55));
    mb->plc_a55.disable_reentrancy_guard = true;
    vivian_vspace_add_io(mb->s->vspace, VIVIAN_V_PLC_A55, &mb->plc_a55);
    vivian_hooks_register(mb->s->hooks, "ipc-stall", vivian_hook_stub,
                          (void *)MOD, "ipc-stall on|off: (mock)");
    VLOG_X(mb->s->log, VIVIAN_STREAM_MODEL, "mock", "mod=vivian-mbox");
    return true;
}

void vivian_mbox_reset(VivianMbox *mb)
{
    memset(mb->a55, 0, sizeof(mb->a55));
    memset(mb->pcie, 0, sizeof(mb->pcie));
    memset(mb->seen0, 0, sizeof(mb->seen0));
    memset(mb->dr_written, 0, sizeof(mb->dr_written));
}

void vivian_mbox_free(VivianMbox *mb)
{
    g_free(mb);
}

uint64_t vivian_mbox_bar0_read(VivianMbox *mb, hwaddr off, unsigned size)
{
    return off + size <= sizeof(mb->pcie) ? ldn_le_p(mb->pcie + off, size) : 0;
}

void vivian_mbox_bar0_write(VivianMbox *mb, hwaddr off, uint64_t val,
                            unsigned size)
{
    if (off + size <= sizeof(mb->pcie)) {
        stn_le_p(mb->pcie + off, size, val);
    }
}

int vivian_mbox_post(VivianMbox *mb, unsigned chan, const VivianIpcMsg *m)
{
    vivian_log_unimpl(mb->s->log, MOD, "post");
    return -ENOSYS;
}

unsigned vivian_mbox_pending(VivianMbox *mb, unsigned chan)
{
    return 0;
}

void vivian_mbox_set_stall(VivianMbox *mb, bool on)
{
}

bool vivian_mbox_stalled(VivianMbox *mb)
{
    return false;
}
