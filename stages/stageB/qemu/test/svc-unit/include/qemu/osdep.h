/* SPDX-License-Identifier: GPL-2.0-or-later */
/* svc-unit: minimal stand-in for QEMU's qemu/osdep.h (host unit tests only). */
#ifndef SVCU_OSDEP_H
#define SVCU_OSDEP_H
#include <stdarg.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <inttypes.h>
#include <limits.h>
#include <unistd.h>
#include <errno.h>
#include <assert.h>
#include <glib.h>

typedef struct Error Error;
typedef struct DeviceState DeviceState;  /* named by vivian-par.h; the tests never build one */

#ifndef ROUND_UP
#define ROUND_DOWN(n, d) ((n) & -(0 ? (n) : (d)))
#define ROUND_UP(n, d) ROUND_DOWN((n) + (d) - 1, (d))
#endif
#ifndef MIN
#define MIN(a, b) ((a) < (b) ? (a) : (b))
#define MAX(a, b) ((a) > (b) ? (a) : (b))
#endif
#define DIV_ROUND_UP(n, d) (((n) + (d) - 1) / (d))
#ifndef ARRAY_SIZE
#define ARRAY_SIZE(x) (sizeof(x) / sizeof((x)[0]))
#endif
#define container_of(ptr, type, member) \
    ((type *)((char *)(ptr) - offsetof(type, member)))
#define QEMU_BUILD_BUG_ON(x) _Static_assert(!(x), "build bug")

#include "qemu/atomic.h"
#endif
