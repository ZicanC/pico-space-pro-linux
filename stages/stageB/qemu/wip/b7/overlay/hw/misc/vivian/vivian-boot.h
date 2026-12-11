/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: FAKE boot stage (stage B7).
 * Owner: CORE. Status: IMPLEMENTED.
 * Specification: docs/b7-boot-spec.md section 5 (5.2 state machine, 5.3 V
 * memory receiver, 5.4 checks, 5.5 fault injection); implementation record,
 * properties, hooks and transcript vocabulary: docs/b7-impl.md.
 *
 * Opt-in: property boot-stage=on. With boot-stage=off (default) this module
 * registers nothing (no msg_id handler, no hooks, no notifiers, no HDMA tap)
 * and vivian_boot_hs_allowed() is always true: the device behaves exactly
 * as without this module.
 *
 * With boot-stage=on the endpoint starts, after every QEMU reset, as a boot
 * loader that asks the AP for images instead of as the running system:
 *   - requests are register-mode lite_ipc messages on (4,6), msg_id
 *     0x10630f01 {id, cmd, 0x1c, image, addr.lo, addr.hi, flags|seq},
 *     taken from a script (property bl-script, hook x-boot-restart);
 *   - the bytes arrive through the HDMA engine's read channels (vivian-hdma
 *     calls the tap below), at any V address: destinations outside the V RAM
 *     regions are captured here instead of being dropped;
 *   - the AP's reply on (1,0) {id, 0x01000002, 0x1c, image, len, 0, tag}
 *     closes a request: order, coverage, size and CRC-32 are checked against
 *     the manifest (property bl-manifest, hook x-boot-manifest) and logged
 *     "S boot boot-img ... verdict=ok|fail";
 *   - after the script the model hands over to the running system: the
 *     handshake of vivian-ipc is held back until then (bl-handover=keep), or
 *     the link is cycled first (bl-handover=relink).
 * The loader is a test fixture: request order, addresses and timing are
 * choices of the test, not knowledge about the real boot chain.
 */

#ifndef HW_MISC_VIVIAN_BOOT_H
#define HW_MISC_VIVIAN_BOOT_H

#include "vivian-types.h"

#define VIVIAN_MSGID_BOOT       0x10630f01u /* V->AP (4,6), AP->V (1,0) */
#define VIVIAN_BOOT_CHAN        6
#define VIVIAN_BOOT_MAX_ITEMS   32
#define VIVIAN_BOOT_CMDLINE_BLK 0x80000u
#define VIVIAN_BOOT_DEF_SCRIPT  \
    "3@0x240000000,4@0x250000000+c,5@0x260000000,s1"

VivianBoot *vivian_boot_new(VivianEPState *s);
bool vivian_boot_realize(VivianBoot *b, Error **errp);
void vivian_boot_reset(VivianBoot *b);      /* back to the start of the stage */
void vivian_boot_stop_timers(VivianBoot *b);
void vivian_boot_free(VivianBoot *b);

/* False while the boot stage runs: vivian-ipc must not start the handshake. */
bool vivian_boot_hs_allowed(VivianBoot *b);
/* vivian-ipc: the AP acknowledged a register-mode message on (4,chan). */
void vivian_boot_ap_ack(VivianBoot *b, unsigned chan);

#endif /* HW_MISC_VIVIAN_BOOT_H */
