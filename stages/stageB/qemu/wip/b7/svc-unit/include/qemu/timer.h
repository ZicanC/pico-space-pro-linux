/* SPDX-License-Identifier: GPL-2.0-or-later */
/* svc-unit: virtual clock + timers driven by svcu_clock_step() (mock-env.c). */
#ifndef SVCU_TIMER_H
#define SVCU_TIMER_H
#include <stdint.h>
#include <stdbool.h>
#define NANOSECONDS_PER_SECOND 1000000000LL
#define SCALE_MS 1000000
#define SCALE_US 1000
typedef enum { QEMU_CLOCK_REALTIME, QEMU_CLOCK_VIRTUAL } QEMUClockType;
typedef void QEMUTimerCB(void *opaque);
typedef struct QEMUTimer QEMUTimer;
int64_t qemu_clock_get_ns(QEMUClockType type);
QEMUTimer *timer_new_ns(QEMUClockType type, QEMUTimerCB *cb, void *opaque);
void timer_mod(QEMUTimer *ts, int64_t expire_time);
void timer_del(QEMUTimer *ts);
void timer_free(QEMUTimer *ts);
bool timer_pending(const QEMUTimer *ts);
#endif
