/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef SVCU_ATOMIC_H
#define SVCU_ATOMIC_H
#define smp_wmb() __atomic_thread_fence(__ATOMIC_RELEASE)
#define smp_rmb() __atomic_thread_fence(__ATOMIC_ACQUIRE)
#define qatomic_set(ptr, i) __atomic_store_n(ptr, i, __ATOMIC_RELAXED)
#define qatomic_read(ptr) __atomic_load_n(ptr, __ATOMIC_RELAXED)
#endif
