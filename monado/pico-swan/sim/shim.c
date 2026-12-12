/*
 * shim.c - LD_PRELOAD interposer that turns the copro device nodes into sockets
 * served by copro-sim. Built twice from this file: for bionic (vendor libraries in
 * the SpaceOS chroot) and for glibc (pico-copro). No system headers are used so
 * both builds behave identically.
 *
 *   open("/dev/literpc_ctrlN" | "/dev/literpcN" | "/dev/lq" | "/dev/copro_sensor")
 *       -> control socket (ioctl / mmap / close requests) + data socket (returned fd;
 *          read/write/poll go straight to the simulator, message boundaries kept)
 */
#include "mini.h"
#include "proto.h"

#define MAX_FDS 1024

static int ctl_of[MAX_FDS];       /* data fd -> control fd + 1 (0 = not ours) */

static int (*real_open)(const char *, int, ...);
static int (*real_openat)(int, const char *, int, ...);
static int (*real_close)(int);
static int (*real_ioctl)(int, unsigned long, ...);
static void *(*real_mmap)(void *, size_t, int, int, int, off_t);
static DIR *(*real_opendir)(const char *);

static void resolve(void)
{
    if (real_open)
        return;
    real_open = (int (*)(const char *, int, ...))dlsym(RTLD_NEXT, "open");
    real_openat = (int (*)(int, const char *, int, ...))dlsym(RTLD_NEXT, "openat");
    real_close = (int (*)(int))dlsym(RTLD_NEXT, "close");
    real_ioctl = (int (*)(int, unsigned long, ...))dlsym(RTLD_NEXT, "ioctl");
    real_mmap = (void *(*)(void *, size_t, int, int, int, off_t))dlsym(RTLD_NEXT, "mmap");
    real_opendir = (DIR *(*)(const char *))dlsym(RTLD_NEXT, "opendir");
}

static const char *sim_dir(void)
{
    const char *d = getenv("COPRO_SIM_DIR");
    return d && *d ? d : "/sim";
}

/* "/dev/literpc_ctrl3" -> kind, id. Returns 0 if the path is one of ours. */
static int classify(const char *path, int *kind, int *id)
{
    if (!path || strncmp(path, "/dev/", 5) != 0)
        return -1;
    const char *b = path + 5;
    int n = 0, k;
    if (strncmp(b, "literpc_ctrl", 12) == 0) {
        k = SIM_DEV_CTRL;
        b += 12;
    } else if (strncmp(b, "literpc", 7) == 0) {
        k = SIM_DEV_EPT;
        b += 7;
    } else if (strcmp(b, "lq") == 0) {
        *kind = SIM_DEV_LQ;
        *id = 0;
        return 0;
    } else if (strcmp(b, "copro_sensor") == 0) {
        *kind = SIM_DEV_SENSOR;
        *id = 0;
        return 0;
    } else {
        return -1;
    }
    if (*b < '0' || *b > '9')
        return -1;
    while (*b >= '0' && *b <= '9')
        n = n * 10 + (*b++ - '0');
    if (*b)
        return -1;
    *kind = k;
    *id = n;
    return 0;
}

static int sim_connect(const char *name)
{
    int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return -1;
    struct sockaddr_un a;
    memset(&a, 0, sizeof a);
    a.sun_family = AF_UNIX;
    snprintf(a.sun_path, sizeof a.sun_path, "%s/%s", sim_dir(), name);
    if (connect(fd, &a, sizeof a) < 0) {
        int e = errno;
        real_close(fd);
        errno = e;
        return -1;
    }
    return fd;
}

static int transact(int ctl, struct sim_msg *m)
{
    if (send(ctl, m, sizeof *m, 0) != (ssize_t)sizeof *m)
        return -EIO;
    if (recv(ctl, m, sizeof *m, 0) != (ssize_t)sizeof *m)
        return -EIO;
    return 0;
}

/* Path relative to the literpc sysfs root, or NULL if outside it. */
static const char *sysfs_rel(const char *path)
{
    if (!path)
        return NULL;
    const char *root = getenv("PICO_COPRO_SYSFS");
    if (root && *root && strncmp(path, root, strlen(root)) == 0)
        return path + strlen(root);
    static const char std[] = "/sys/class/literpc/";
    if (strncmp(path, std, sizeof std - 1) == 0)
        return path + sizeof std - 1;
    if (strcmp(path, "/sys/class/literpc") == 0)
        return "";
    return NULL;
}

/* bionic's opendir() calls the interposable open(); glibc's does not. Ignore
 * opens issued from inside opendir so both libcs log the same events. */
static volatile int g_in_opendir;

static void sim_log_path(const char *what, const char *path)
{
    if (g_in_opendir && what[6] == 'O' && what[10] == 0)   /* "SYSFS-OPEN" */
        return;
    const char *rel = sysfs_rel(path);
    if (!rel)
        return;
    int ctl = sim_connect(SIM_CTL_SOCK);
    if (ctl < 0)
        return;
    struct sim_msg m;
    memset(&m, 0, sizeof m);
    m.type = SIM_LOG;
    snprintf((char *)m.data, sizeof m.data, "%s %s", what, *rel ? rel : ".");
    transact(ctl, &m);
    real_close(ctl);
}

static int open_dev(const char *path)
{
    int kind, id;
    if (classify(path, &kind, &id) != 0)
        return -2;                      /* not ours */
    int ctl = sim_connect(SIM_CTL_SOCK);
    if (ctl < 0)
        return -1;
    struct sim_msg m;
    memset(&m, 0, sizeof m);
    m.type = SIM_OPEN;
    m.a = kind;
    m.b = id;
    m.pid = (uint32_t)getpid();
    snprintf((char *)m.data, sizeof m.data, "%s", path);
    if (transact(ctl, &m) != 0 || m.a < 0) {
        int e = m.a < 0 ? -m.a : EIO;
        real_close(ctl);
        errno = e;
        return -1;
    }
    uint64_t token = m.u1;
    int data = sim_connect(SIM_DATA_SOCK);
    if (data < 0 || data >= MAX_FDS) {
        real_close(ctl);
        if (data >= 0)
            real_close(data);
        errno = EIO;
        return -1;
    }
    if (send(data, &token, sizeof token, 0) != (ssize_t)sizeof token) {
        real_close(ctl);
        real_close(data);
        errno = EIO;
        return -1;
    }
    ctl_of[data] = ctl + 1;
    return data;
}

int open(const char *path, int flags, ...)
{
    resolve();
    sim_log_path("SYSFS-OPEN", path);
    int r = open_dev(path);
    if (r != -2)
        return r;
    va_list ap;
    va_start(ap, flags);
    int mode = va_arg(ap, int);
    va_end(ap);
    return real_open(path, flags, mode);
}

int open64(const char *path, int flags, ...)
{
    resolve();
    sim_log_path("SYSFS-OPEN", path);
    int r = open_dev(path);
    if (r != -2)
        return r;
    va_list ap;
    va_start(ap, flags);
    int mode = va_arg(ap, int);
    va_end(ap);
    return real_open(path, flags, mode);
}

int __open_2(const char *path, int flags)
{
    resolve();
    sim_log_path("SYSFS-OPEN", path);
    int r = open_dev(path);
    return r != -2 ? r : real_open(path, flags, 0);
}

int openat(int dirfd, const char *path, int flags, ...)
{
    resolve();
    sim_log_path("SYSFS-OPEN", path);
    int r = open_dev(path);
    if (r != -2)
        return r;
    va_list ap;
    va_start(ap, flags);
    int mode = va_arg(ap, int);
    va_end(ap);
    return real_openat(dirfd, path, flags, mode);
}

int __openat_2(int dirfd, const char *path, int flags)
{
    resolve();
    sim_log_path("SYSFS-OPEN", path);
    int r = open_dev(path);
    return r != -2 ? r : real_openat(dirfd, path, flags, 0);
}

int close(int fd)
{
    resolve();
    if (fd >= 0 && fd < MAX_FDS && ctl_of[fd]) {
        int ctl = ctl_of[fd] - 1;
        struct sim_msg m;
        memset(&m, 0, sizeof m);
        m.type = SIM_CLOSE;
        transact(ctl, &m);
        real_close(ctl);
        ctl_of[fd] = 0;
    }
    return real_close(fd);
}

/* Argument size per command: _IOC size field, or 48 for the LiteQueue commands. The sensor
 * configuration command encodes a size of 1 but takes a 32-byte structure. */
static uint32_t ioctl_size(unsigned long cmd)
{
    if ((cmd & 0xff00) == 0x6c00 && (cmd >> 16) == 0)
        return 48;
    if (cmd == 0x40016d08)
        return 32;
    uint32_t dir = (uint32_t)(cmd >> 30) & 3, sz = (uint32_t)(cmd >> 16) & 0x3fff;
    return dir ? sz : 0;
}

int ioctl(int fd, unsigned long cmd, ...)
{
    resolve();
    va_list ap;
    va_start(ap, cmd);
    void *arg = va_arg(ap, void *);
    va_end(ap);
    if (fd < 0 || fd >= MAX_FDS || !ctl_of[fd])
        return real_ioctl(fd, cmd, arg);

    struct sim_msg m;
    memset(&m, 0, sizeof m);
    m.type = SIM_IOCTL;
    m.cmd = (uint32_t)cmd;
    m.len = ioctl_size(cmd);
    if (m.len > sizeof m.data) {
        errno = EINVAL;
        return -1;
    }
    if (m.len && arg)
        memcpy(m.data, arg, m.len);
    m.u1 = (uint64_t)arg;               /* informational: value when not a pointer */
    if (transact(ctl_of[fd] - 1, &m) != 0) {
        errno = EIO;
        return -1;
    }
    if (m.len && arg)
        memcpy(arg, m.data, m.len);
    if (m.a < 0) {
        errno = m.b;
        return -1;
    }
    return m.a;
}

static void *map_dev(void *addr, size_t len, int prot, int flags, int fd, off_t off)
{
    struct sim_msg m;
    memset(&m, 0, sizeof m);
    m.type = SIM_MMAP;
    m.u1 = len;
    m.u2 = (uint64_t)off;
    if (transact(ctl_of[fd] - 1, &m) != 0 || m.a < 0) {
        errno = m.a < 0 ? -m.a : EIO;
        return MAP_FAILED;
    }
    int bfd = real_open((const char *)m.data, O_RDWR | O_CLOEXEC, 0);
    if (bfd < 0)
        return MAP_FAILED;
    void *p = real_mmap(addr, len, prot, flags, bfd, (off_t)m.u2);
    int e = errno;
    real_close(bfd);
    errno = e;
    return p;
}

void *mmap(void *addr, size_t len, int prot, int flags, int fd, off_t off)
{
    resolve();
    if (fd >= 0 && fd < MAX_FDS && ctl_of[fd])
        return map_dev(addr, len, prot, flags, fd, off);
    return real_mmap(addr, len, prot, flags, fd, off);
}

void *mmap64(void *addr, size_t len, int prot, int flags, int fd, off_t off)
{
    return mmap(addr, len, prot, flags, fd, off);
}

DIR *opendir(const char *path)
{
    resolve();
    sim_log_path("SYSFS-OPENDIR", path);
    g_in_opendir = 1;
    DIR *d = real_opendir(path);
    g_in_opendir = 0;
    return d;
}
