/* SPDX-License-Identifier: GPL-2.0-or-later */
/* svc-unit: the re-entrancy guard type vivian-par.h names (frame-unlock gate). */
#ifndef SVCU_MEM_REENTRANCY_H
#define SVCU_MEM_REENTRANCY_H
#include <stdbool.h>
typedef struct MemReentrancyGuard {
    bool engaged_in_io;
} MemReentrancyGuard;
#endif
