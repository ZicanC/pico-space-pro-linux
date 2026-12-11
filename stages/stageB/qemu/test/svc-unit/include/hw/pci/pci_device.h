/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef SVCU_PCI_DEVICE_H
#define SVCU_PCI_DEVICE_H
#include "qom/object.h"
#include "system/memory.h"
typedef struct PCIDevice {
    Object qdev;
} PCIDevice;
#define PCI_BAR_UNMAPPED (~(uint64_t)0)
#endif
