/* SPDX-License-Identifier: MIT */
/*
 * bmini.h - minimal declarations for the bionic (aarch64, LP64) programs of userspace/bionic.
 * No NDK and no system headers: the programs are linked with -nostdlib directly against the
 * bionic libc.so / libdl.so of the stock runtime APEX (link time only, see build-root.sh) and
 * started through userspace/pico-copro/difftest/crt_bionic.c.
 */
#ifndef PSL_BIONIC_BMINI_H
#define PSL_BIONIC_BMINI_H

typedef unsigned long size_t;
typedef long ssize_t;
typedef long off_t;
typedef unsigned char uint8_t;
typedef unsigned short uint16_t;
typedef unsigned int uint32_t;
typedef unsigned long uint64_t;
#define NULL ((void *)0)

int *__errno(void);
#define errno (*__errno())

#define O_RDONLY  0
#define O_WRONLY  1
#define O_CREAT   0100
#define O_APPEND  02000
#define O_CLOEXEC 02000000
#define F_OK      0
#define RTLD_NOW  2
#define CLOCK_MONOTONIC 1
#define AT_PAGESZ 6
#define AT_HWCAP  16

struct timespec { long tv_sec; long tv_nsec; };

/* <link.h> (LP64): only the leading members are used */
struct dl_phdr_info {
    uint64_t dlpi_addr;
    const char *dlpi_name;
    const void *dlpi_phdr;
    uint16_t dlpi_phnum;
};

void *dlopen(const char *, int);
void *dlsym(void *, const char *);
char *dlerror(void);
int dl_iterate_phdr(int (*)(struct dl_phdr_info *, size_t, void *), void *);
int open(const char *, int, ...);
ssize_t read(int, void *, size_t);
ssize_t write(int, const void *, size_t);
int close(int);
int access(const char *, int);
ssize_t readlink(const char *, char *, size_t);
int clock_gettime(int, struct timespec *);
unsigned long getauxval(unsigned long);
char *getenv(const char *);
size_t strlen(const char *);
int strcmp(const char *, const char *);
int strncmp(const char *, const char *, size_t);
char *strerror(int);
void *memcpy(void *, const void *, size_t);
void *memset(void *, int, size_t);
int dprintf(int, const char *, ...);
int snprintf(char *, size_t, const char *, ...);
void exit(int);
int __system_property_get(const char *, char *);

#endif
