/* SPDX-License-Identifier: GPL-2.0-or-later */
/* svc-unit: the thread types vivian-par.h names; the service tests run single-threaded and create none. */
#ifndef SVCU_THREAD_H
#define SVCU_THREAD_H
typedef struct QemuMutex { int dummy; } QemuMutex;
typedef struct QemuCond { int dummy; } QemuCond;
typedef struct QemuThread { int dummy; } QemuThread;
#endif
