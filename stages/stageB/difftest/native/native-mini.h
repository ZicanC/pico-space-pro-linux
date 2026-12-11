/* SPDX-License-Identifier: MIT */
/*
 * native-mini.h - declarations driver-native.c needs on top of the difftest mini.h
 * (userspace/pico-copro/difftest/mini.h, unchanged copy). Like mini.h it uses no system
 * headers, so the same source builds for glibc (static or dynamic) and for bionic
 * (-DTARGET_BIONIC, see Makefile target "bionic"). All types are LP64 (aarch64).
 */
#ifndef DIFFTEST_NATIVE_MINI_H
#define DIFFTEST_NATIVE_MINI_H

#include "mini.h"

#define O_WRONLY        1
#define F_OK            0
#define CLOCK_MONOTONIC 1

struct timespec { long tv_sec; long tv_nsec; };

int   open(const char *, int, ...);
int   access(const char *, int);
void *mmap(void *, size_t, int, int, int, off_t);
int   munmap(void *, size_t);
int   clock_gettime(int, struct timespec *);
int   atoi(const char *);

#endif
