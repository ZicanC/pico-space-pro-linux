/* mini.h - minimal libc declarations shared by the bionic and glibc builds of the
 * difftest shim and driver (no system headers, so both builds are identical). */
#ifndef DIFFTEST_MINI_H
#define DIFFTEST_MINI_H

typedef unsigned long size_t;
typedef long ssize_t;
typedef long off_t;
typedef unsigned char uint8_t;
typedef unsigned short uint16_t;
typedef unsigned int uint32_t;
typedef int int32_t;
typedef unsigned long uint64_t;
typedef long int64_t;
typedef __builtin_va_list va_list;
#define va_start(v, l) __builtin_va_start(v, l)
#define va_arg(v, t)   __builtin_va_arg(v, t)
#define va_end(v)      __builtin_va_end(v)
#define NULL ((void *)0)

#ifdef TARGET_BIONIC
int *__errno(void);
#define errno (*__errno())
#else
int *__errno_location(void);
#define errno (*__errno_location())
#endif

#define O_RDONLY 0
#define O_RDWR   2
#define O_CLOEXEC 02000000
#define AT_FDCWD (-100)
#define AF_UNIX 1
#define SOCK_SEQPACKET 5
#define SOCK_CLOEXEC 02000000
#define RTLD_NOW 2
#define RTLD_NEXT ((void *)-1L)
#define MAP_FAILED ((void *)-1)
#define MAP_SHARED 1
#define PROT_READ 1
#define PROT_WRITE 2
#define ENOENT 2
#define EIO 5
#define EBADF 9
#define EINVAL 22
#define ENOSYS 38

struct sockaddr_un { uint16_t sun_family; char sun_path[108]; };

void *dlopen(const char *, int);
void *dlsym(void *, const char *);
char *dlerror(void);
int   socket(int, int, int);
int   connect(int, const void *, unsigned);
ssize_t send(int, const void *, size_t, int);
ssize_t recv(int, void *, size_t, int);
ssize_t read(int, void *, size_t);
ssize_t write(int, const void *, size_t);
int   close(int);
int   usleep(unsigned);
void *memcpy(void *, const void *, size_t);
void *memset(void *, int, size_t);
size_t strlen(const char *);
int   strcmp(const char *, const char *);
int   strncmp(const char *, const char *, size_t);
char *strrchr(const char *, int);
char *getenv(const char *);
int   snprintf(char *, size_t, const char *, ...);
int   dprintf(int, const char *, ...);
void  exit(int);
int   getpid(void);
char *strstr(const char *, const char *);
typedef struct DIR DIR;
#endif
