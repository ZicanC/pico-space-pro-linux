#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
make-o1diag.py - derive the O-1 diagnostic copy of abi-tests (docs/p3-fixes.md "O-1 跟进").

  make-o1diag.py BASE.c OUT.c

BASE.c is the abi-tests.c whose behaviour is under investigation (the frozen pre-fix source,
sha256 71939f69..., kept as out/p3/o1/abi-tests.c.orig). OUT.c = BASE.c + guest-side tracing,
switched on only by extra options (the normal code path of every case is unchanged; with no
--o1* option the binary behaves like BASE apart from code size):

  --o1trace     record, around every open of a LiteRPC node during lr16 / lr18 (and on every
                failed open anywhere): the /dev node (lstat major:minor or absent), the sysfs
                'dev' attribute of the same device, the open result / errno, CLOCK_MONOTONIC
                time stamps; lr16 phase times and /dev + sysfs listings; on a failed open, an
                open through a private node made with mknod from the sysfs numbers (shows
                whether the kernel side was ready). Printed as '# o1: ...' TAP comments after
                each case (buffered in memory while the case runs). One /dev/kmsg marker at
                the start of lr16 and lr18 aligns CLOCK_MONOTONIC with the printk clock.
  --o1watch     (needs --o1trace) a watcher process from just before lr16 until after lr18:
                every kernel uevent (NETLINK_KOBJECT_UEVENT group 1, the same multicast mdev -d
                receives: action, devpath, subsystem, devname, major:minor, seqnum) and every
                inotify event on /dev (node created / deleted / attributes, with major:minor),
                time stamped; printed as '# o1w: ...'.
  --o1early     at the end of lr16 (right after its last check) create and open one endpoint
                exactly as lr18 does first, record the outcome, destroy it.
  --o1early=imm the same probe immediately after lr16 sees the sysfs control device again
                (before lr16's own name-service check and before any listing).
  --o1priv=2    on a failed open, continue the case with the private node (default 1: only
                probe it, the case fails as before).
  --o1delay=MS  sleep MS ms at the start of lr18.
"""
import re
import sys

base, out = sys.argv[1], sys.argv[2]
src = open(base).read()


def sub(old, new, count=1):
    global src
    n = src.count(old)
    if n != count:
        sys.exit(f"make-o1diag: expected {count} occurrence(s), found {n}: {old[:70]!r}")
    src = src.replace(old, new)


# ---------------------------------------------------------------- includes
sub('#include <unistd.h>\n',
    '#include <unistd.h>\n'
    '#include <linux/netlink.h>\n#include <sys/inotify.h>\n#include <sys/signalfd.h>\n#include <sys/socket.h>\n')

# ---------------------------------------------------------------- diagnostics core (after wait_path)
CORE = r'''
/* ==========================================================================================
 * O-1 diagnostics (o1diag build only)
 * ========================================================================================== */
static struct { int trace, watch, early, priv, delay_ms, active; pid_t wpid; int wfd; } O1 = { .priv = 1, .wfd = -1 };
static char o1b[512 * 1024];
static size_t o1n;

static void o1ts(char *buf, size_t cap)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    snprintf(buf, cap, "%ld.%06ld", (long)t.tv_sec, t.tv_nsec / 1000);
}

static void o1v(const char *fmt, va_list ap)
{
    char ts[32];
    o1ts(ts, sizeof ts);
    if (o1n + 512 >= sizeof o1b)
        return;
    int k = snprintf(o1b + o1n, sizeof o1b - o1n, "%s [%d] ", ts, (int)getpid());
    if (k < 0 || (size_t)k >= sizeof o1b - o1n)
        return;
    o1n += (size_t)k;
    k = vsnprintf(o1b + o1n, sizeof o1b - o1n - 1, fmt, ap);
    if (k < 0)
        return;
    o1n += (size_t)k < sizeof o1b - o1n - 2 ? (size_t)k : sizeof o1b - o1n - 2;
    o1b[o1n++] = '\n';
}

static void o1(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void o1(const char *fmt, ...)
{
    if (!O1.trace)
        return;
    va_list ap;
    va_start(ap, fmt);
    o1v(fmt, ap);
    va_end(ap);
}

static void o1_print(const char *prefix, const char *b, size_t n)
{
    const char *s = b, *e;
    while (s < b + n && (e = memchr(s, '\n', (size_t)(b + n - s))) != NULL) {
        printf("# %s: %.*s\n", prefix, (int)(e - s), s);
        s = e + 1;
    }
    fflush(stdout);
}

static void o1_flush(void)
{
    if (o1n)
        o1_print("o1", o1b, o1n);
    o1n = 0;
}

static void o1_kmsg(const char *what)
{
    if (!O1.trace)
        return;
    char ts[32], line[160];
    o1ts(ts, sizeof ts);
    int fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
    if (fd >= 0) {
        int k = snprintf(line, sizeof line, "o1: %s mono=%s\n", what, ts);
        if (write(fd, line, (size_t)k) < 0) { /* best effort */ }
        close(fd);
    }
    o1("kmsg marker '%s'", what);
}

/* "MAJ:MIN" of a node, "absent(<errno>)" or "notchr" */
static void o1_node(const char *path, char *out, size_t cap)
{
    struct stat st;
    if (lstat(path, &st) < 0)
        snprintf(out, cap, "absent(%s)", strerror(errno));
    else if (!S_ISCHR(st.st_mode))
        snprintf(out, cap, "notchr(mode %o)", st.st_mode);
    else
        snprintf(out, cap, "%u:%u", major(st.st_rdev), minor(st.st_rdev));
}

static void o1_sysdev(const char *sysdir, char *out, size_t cap)
{
    char p[160], v[32];
    snprintf(p, sizeof p, "%s/dev", sysdir);
    int r = read_file(p, v, sizeof v);
    if (r <= 0) {
        snprintf(out, cap, "absent(%s)", r < 0 ? strerror(-r) : "empty");
        return;
    }
    v[strcspn(v, "\n")] = 0;
    snprintf(out, cap, "%s", v);
}

static void o1_state(const char *what, const char *devpath, const char *sysdir)
{
    if (!O1.trace)
        return;
    char a[64], b[64];
    o1_node(devpath, a, sizeof a);
    o1_sysdev(sysdir, b, sizeof b);
    o1("%s %s node=%s sysfs=%s%s", what, devpath, a, b, strcmp(a, b) == 0 ? "" : "  MISMATCH");
}

/* all /dev/literpc* nodes and all /sys/class/literpc entries with their numbers */
static void o1_list(const char *what)
{
    if (!O1.trace)
        return;
    char line[4096];
    size_t n;
    struct dirent *e;
    DIR *d = opendir("/dev");
    n = 0;
    line[0] = 0;
    while (d && (e = readdir(d)) != NULL) {
        char p[300], v[64];
        if (strncmp(e->d_name, "literpc", 7) != 0)
            continue;
        snprintf(p, sizeof p, "/dev/%s", e->d_name);
        o1_node(p, v, sizeof v);
        n += (size_t)snprintf(line + n, n < sizeof line ? sizeof line - n : 0, " %s=%s", e->d_name, v);
        if (n >= sizeof line)
            break;
    }
    if (d)
        closedir(d);
    o1("%s /dev:%s", what, n ? line : " (no literpc nodes)");
    d = opendir(SYSCLS);
    n = 0;
    line[0] = 0;
    while (d && (e = readdir(d)) != NULL) {
        char p[300], v[64];
        if (e->d_name[0] == '.')
            continue;
        snprintf(p, sizeof p, SYSCLS "/%s", e->d_name);
        o1_sysdev(p, v, sizeof v);
        n += (size_t)snprintf(line + n, n < sizeof line ? sizeof line - n : 0, " %s=%s", e->d_name, v);
        if (n >= sizeof line)
            break;
    }
    if (d)
        closedir(d);
    o1("%s sysfs:%s", what, n ? line : " (empty)");
}

/* after a failed open: open the same device through a private node made from sysfs 'dev' */
static int o1_private(const char *devpath, const char *sysdir, int flags)
{
    char p[160], v[32], np[64];
    unsigned ma, mi;
    snprintf(p, sizeof p, "%s/dev", sysdir);
    if (read_file(p, v, sizeof v) <= 0 || sscanf(v, "%u:%u", &ma, &mi) != 2) {
        o1("private %s: sysfs dev unreadable", devpath);
        return -1;
    }
    snprintf(np, sizeof np, "/tmp/o1node-%d", (int)getpid());
    unlink(np);
    if (mknod(np, S_IFCHR | 0600, makedev(ma, mi)) < 0) {
        o1("private %s: mknod %u:%u: %s", devpath, ma, mi, strerror(errno));
        return -1;
    }
    int fd = open(np, flags);
    int e = errno;
    o1("private open of %s through %s (%u:%u) -> %d %s", devpath, np, ma, mi, fd, fd < 0 ? strerror(e) : "OK");
    unlink(np);
    return fd;
}

/* open() of a LiteRPC node with tracing; returns fd or -1 with errno */
static int o1_open(const char *devpath, const char *sysdir, int flags)
{
    if (O1.trace && O1.active)
        o1_state("pre-open", devpath, sysdir);
    int fd = open(devpath, flags);
    int e = errno;
    if (O1.trace && (O1.active || fd < 0))
        o1("open %s -> %d %s", devpath, fd, fd < 0 ? strerror(e) : "OK");
    if (fd < 0 && O1.trace) {
        o1_state("after-failed-open", devpath, sysdir);
        o1_list("after-failed-open");
        int pf = o1_private(devpath, sysdir, flags);
        if (pf >= 0) {
            if (O1.priv == 2) {
                o1("o1priv=2: continuing with the private node");
                return pf;
            }
            close(pf);
        }
    }
    errno = e;
    return fd;
}

/* uevent + /dev inotify watcher (child process) */
static void o1_watch_main(int outfd, int readyfd)
{
    o1n = 0;
    O1.trace = 1;
    sigset_t ss;
    sigemptyset(&ss);
    sigaddset(&ss, SIGTERM);
    sigprocmask(SIG_BLOCK, &ss, NULL);
    int sfd = signalfd(-1, &ss, SFD_CLOEXEC);
    int nl = socket(AF_NETLINK, SOCK_DGRAM | SOCK_CLOEXEC, NETLINK_KOBJECT_UEVENT);
    int sz = 4 << 20;
    if (nl >= 0)
        setsockopt(nl, SOL_SOCKET, SO_RCVBUFFORCE, &sz, sizeof sz);
    struct sockaddr_nl sa;
    memset(&sa, 0, sizeof sa);
    sa.nl_family = AF_NETLINK;
    sa.nl_groups = 1;
    if (nl >= 0 && bind(nl, (struct sockaddr *)&sa, sizeof sa) < 0)
        o1("watch: netlink bind: %s", strerror(errno));
    int in = inotify_init1(IN_CLOEXEC);
    if (in < 0 || inotify_add_watch(in, "/dev", IN_CREATE | IN_DELETE | IN_ATTRIB | IN_MOVED_TO | IN_MOVED_FROM) < 0)
        o1("watch: inotify: %s", strerror(errno));
    o1("watch: started (netlink fd %d, inotify fd %d)", nl, in);
    if (write(readyfd, "R", 1) < 0) { /* parent sees EOF */ }
    close(readyfd);
    static char buf[64 * 1024];
    for (;;) {
        struct pollfd pf[3] = { { sfd, POLLIN, 0 }, { nl, POLLIN, 0 }, { in, POLLIN, 0 } };
        if (poll(pf, 3, -1) < 0) {
            if (errno == EINTR)
                continue;
            break;
        }
        if (pf[1].revents & POLLIN) {
            ssize_t n = recv(nl, buf, sizeof buf - 1, 0);
            if (n > 0) {
                buf[n] = 0;
                const char *act = buf, *seq = "", *sub = "", *dn = "", *ma = "", *mi = "";
                for (char *s = buf + strlen(buf) + 1; s < buf + n; s += strlen(s) + 1) {
                    if (!strncmp(s, "SEQNUM=", 7)) seq = s + 7;
                    else if (!strncmp(s, "SUBSYSTEM=", 10)) sub = s + 10;
                    else if (!strncmp(s, "DEVNAME=", 8)) dn = s + 8;
                    else if (!strncmp(s, "MAJOR=", 6)) ma = s + 6;
                    else if (!strncmp(s, "MINOR=", 6)) mi = s + 6;
                }
                o1("ue seq=%s %s subsys=%s devname=%s %s%s%s", seq, act, sub, *dn ? dn : "-", ma, *ma ? ":" : "", mi);
            } else if (n < 0) {
                o1("watch: netlink recv: %s", strerror(errno));
            }
        }
        if (pf[2].revents & POLLIN) {
            ssize_t n = read(in, buf, sizeof buf);
            for (char *p = buf; n > 0 && p < buf + n;) {
                struct inotify_event *ev = (struct inotify_event *)p;
                char path[300], v[64] = "";
                snprintf(path, sizeof path, "/dev/%s", ev->len ? ev->name : "");
                if (ev->mask & (IN_CREATE | IN_ATTRIB | IN_MOVED_TO))
                    o1_node(path, v, sizeof v);
                o1("in %s%s%s%s%s %s %s", ev->mask & IN_CREATE ? "CREATE" : "", ev->mask & IN_DELETE ? "DELETE" : "",
                   ev->mask & IN_ATTRIB ? "ATTRIB" : "", ev->mask & IN_MOVED_TO ? "MOVED_TO" : "",
                   ev->mask & IN_Q_OVERFLOW ? "OVERFLOW" : "", ev->len ? ev->name : "-", v);
                p += sizeof *ev + ev->len;
            }
        }
        if (pf[0].revents & POLLIN)
            break;
    }
    o1("watch: stopped");
    for (size_t off = 0; off < o1n;) {
        ssize_t k = write(outfd, o1b + off, o1n - off);
        if (k <= 0)
            break;
        off += (size_t)k;
    }
    _exit(0);
}

static void o1_watch_start(void)
{
    int p[2], r[2];
    if (!O1.watch || O1.wpid > 0 || pipe(p) < 0)
        return;
    if (pipe(r) < 0) {
        close(p[0]);
        close(p[1]);
        return;
    }
    fflush(stdout);
    pid_t pid = fork();
    if (pid == 0) {
        close(p[0]);
        close(r[0]);
        o1_watch_main(p[1], r[1]);
    }
    close(p[1]);
    close(r[1]);
    char c;
    if (read(r[0], &c, 1) != 1)
        o1("watch: no ready byte");
    close(r[0]);
    O1.wpid = pid;
    O1.wfd = p[0];
}

static void o1_watch_stop(void)
{
    if (O1.wpid <= 0)
        return;
    kill(O1.wpid, SIGTERM);
    static char wb[sizeof o1b];
    size_t n = 0;
    ssize_t k;
    while (n < sizeof wb && (k = read(O1.wfd, wb + n, sizeof wb - n)) > 0)
        n += (size_t)k;
    close(O1.wfd);
    waitpid(O1.wpid, NULL, 0);
    O1.wpid = 0;
    o1_print("o1w", wb, n);
}
'''
sub('''/* ------------------------------------------------------------------------------------------
 * LiteRPC helpers
 * ------------------------------------------------------------------------------------------ */
''', CORE + '''/* ------------------------------------------------------------------------------------------
 * LiteRPC helpers
 * ------------------------------------------------------------------------------------------ */
''')

# ---------------------------------------------------------------- lr_ctrl_open / ept_open
sub('''    snprintf(p, sizeof p, "/dev/literpc_ctrl%d", P.ctrl);
    int fd = open(p, O_RDWR | O_CLOEXEC);
    return fd < 0 ? -errno : fd;
}''', '''    snprintf(p, sizeof p, "/dev/literpc_ctrl%d", P.ctrl);
    char sd[96];
    snprintf(sd, sizeof sd, SYSCLS "/literpc_ctrl%d", P.ctrl);
    int fd = o1_open(p, sd, O_RDWR | O_CLOEXEC);
    return fd < 0 ? -errno : fd;
}''')
sub('''    snprintf(p, sizeof p, "/dev/literpc%d", e->id);
    int fd = open(p, O_RDWR | O_CLOEXEC | extra);''', '''    snprintf(p, sizeof p, "/dev/literpc%d", e->id);
    char sd[96];
    snprintf(sd, sizeof sd, SYSCLS "/literpc%d", e->id);
    int fd = o1_open(p, sd, O_RDWR | O_CLOEXEC | extra);''')

# ---------------------------------------------------------------- ept_new
sub('''    int r = lr_create(e->name, src, LR_ADDR_ANY);
    if (r < 0)
        return r;
    int n = lr_ids(e->name, ids, 8);
    if (n < 1)
        return -ENOENT;
    e->id = ids[n - 1];
    char p[64];
    snprintf(p, sizeof p, "/dev/literpc%d", e->id);
    return wait_path(p, 1, 5000);
}''', '''    int r = lr_create(e->name, src, LR_ADDR_ANY);
    if (O1.trace && (O1.active || r < 0))
        o1("ept_new %s: CREATE -> %d %s", e->name, r, r < 0 ? strerror(-r) : "OK");
    if (r < 0)
        return r;
    int n = lr_ids(e->name, ids, 8);
    if (O1.trace && (O1.active || n < 1))
        o1("ept_new %s: sysfs ids n=%d id=%d", e->name, n, n > 0 ? ids[n - 1] : -1);
    if (n < 1)
        return -ENOENT;
    e->id = ids[n - 1];
    char p[64];
    snprintf(p, sizeof p, "/dev/literpc%d", e->id);
    long t0 = now_ms();
    r = wait_path(p, 1, 5000);
    if (O1.trace && (O1.active || r < 0)) {
        char sd[96];
        snprintf(sd, sizeof sd, SYSCLS "/literpc%d", e->id);
        o1("ept_new %s: wait_path(%s) -> %d after %ld ms", e->name, p, r, now_ms() - t0);
        o1_state("ept_new-after-wait", p, sd);
    }
    return r;
}''')

# ---------------------------------------------------------------- lr16
sub('''static int t_lr16(void)
{''', '''/* lr18's first step (create + open one endpoint), recorded; the endpoint is destroyed */
static void o1_early_probe(const char *where)
{
    struct ept x;
    o1("early probe (%s): start", where);
    int xr = ept_new(&x, "o1early", LR_ADDR_ANY);
    int xo = xr == 0 ? ept_open(&x, O_NONBLOCK) : 0;
    o1("early probe (%s): ept_new -> %d (%s), ept_open -> %d (%s)", where, xr, xr < 0 ? strerror(-xr) : "OK", xo,
       xo < 0 ? strerror(-xo) : "OK");
    ept_kill(&x);
    o1_list("after-early-probe");
}

static int t_lr16(void)
{''')
sub('''    int r = ept_new(&e, "lr16", LR_ADDR_ANY);
    CHECK(r == 0, "create: %s", strerror(-r));
    snprintf(p, sizeof p, "/sys/bus/pci/devices/%s/remove", bdf);
    if (!CHECK(write_file(p, "1") == 0, "write %s", p))
        return RES_PASS;
    snprintf(p, sizeof p, SYSCLS "/literpc_ctrl%d", P.ctrl);
    CHECK(wait_path(p, 0, 20000) == 0, "%s still present 20 s after PCI remove", p);''',
'''    O1.active = 1;
    o1_kmsg("lr16 start");
    o1_list("lr16-start");
    int r = ept_new(&e, "lr16", LR_ADDR_ANY);
    CHECK(r == 0, "create: %s", strerror(-r));
    o1_list("lr16-before-remove");
    snprintf(p, sizeof p, "/sys/bus/pci/devices/%s/remove", bdf);
    o1("lr16: writing %s", p);
    if (!CHECK(write_file(p, "1") == 0, "write %s", p))
        return RES_PASS;
    o1("lr16: remove write returned");
    snprintf(p, sizeof p, SYSCLS "/literpc_ctrl%d", P.ctrl);
    CHECK(wait_path(p, 0, 20000) == 0, "%s still present 20 s after PCI remove", p);
    o1("lr16: sysfs %s gone", p);
    o1_list("lr16-after-remove");''')
sub('''    CHECK(write_file("/sys/bus/pci/rescan", "1") == 0, "rescan");
    CHECK(wait_path(p, 1, 60000) == 0, "%s not back 60 s after rescan", p);
    int ids[4];
    CHECK(lr_ids("svr-FIXED_ADDR_0", ids, 4) == 1 && ids[0] == 0, "name service endpoint not literpc0 after rescan");
    if (e.id != 0)
        CHECK(lr_ids(e.name, ids, 4) == 0, "pre-remove endpoint %s survived", e.name);
    return RES_PASS;
}''', '''    o1_list("lr16-before-rescan");
    o1("lr16: writing /sys/bus/pci/rescan");
    CHECK(write_file("/sys/bus/pci/rescan", "1") == 0, "rescan");
    o1("lr16: rescan write returned");
    CHECK(wait_path(p, 1, 60000) == 0, "%s not back 60 s after rescan", p);
    if (O1.early == 2)
        o1_early_probe("immediately after sysfs ctrl is back");
    if (O1.trace) {
        char dp[64];
        snprintf(dp, sizeof dp, "/dev/literpc_ctrl%d", P.ctrl);
        o1("lr16: sysfs %s back", p);
        o1_state("lr16-sysfs-back", dp, p);
        o1_list("lr16-sysfs-back");
    }
    int ids[4];
    CHECK(lr_ids("svr-FIXED_ADDR_0", ids, 4) == 1 && ids[0] == 0, "name service endpoint not literpc0 after rescan");
    if (e.id != 0)
        CHECK(lr_ids(e.name, ids, 4) == 0, "pre-remove endpoint %s survived", e.name);
    if (O1.trace) {
        char dp[64];
        snprintf(dp, sizeof dp, "/dev/literpc_ctrl%d", P.ctrl);
        o1_state("lr16-end", dp, p);
        o1_list("lr16-end");
    }
    if (O1.early == 1)
        o1_early_probe("end of lr16");
    return RES_PASS;
}''')

# ---------------------------------------------------------------- lr18
sub('''    struct ept e, e2;
    uint8_t buf[LR_HDR + 64];
    int r = ept_new(&e, "lr18", LR_ADDR_ANY);''', '''    struct ept e, e2;
    uint8_t buf[LR_HDR + 64];
    O1.active = 1;
    if (O1.delay_ms > 0) {
        o1("lr18: o1delay %d ms", O1.delay_ms);
        msleep(O1.delay_ms);
    }
    o1_kmsg("lr18 start");
    if (O1.trace) {
        char dp[64], sd[96];
        snprintf(dp, sizeof dp, "/dev/literpc_ctrl%d", P.ctrl);
        snprintf(sd, sizeof sd, SYSCLS "/literpc_ctrl%d", P.ctrl);
        o1_state("lr18-start", dp, sd);
        o1_list("lr18-start");
    }
    int r = ept_new(&e, "lr18", LR_ADDR_ANY);''')
sub('''    if (!CHECK(r == 0 && ept_open(&e, O_NONBLOCK) >= 0, "create/open"))
        return RES_PASS;''', '''    if (!CHECK(r == 0 && ept_open(&e, O_NONBLOCK) >= 0, "create/open")) {
        o1("lr18: create/open failed: ept_new r=%d (%s) id=%d", r, r < 0 ? strerror(-r) : "OK", e.id);
        o1_list("lr18-after-failure");
        return RES_PASS;
    }''')

# ---------------------------------------------------------------- runner: flush, watcher
sub('''        alarm((unsigned)tmo);
        int r = t->fn();
        fflush(stdout);''', '''        alarm((unsigned)tmo);
        int r = t->fn();
        o1_flush();
        fflush(stdout);''')
# the watcher is forked before the case's result pipe exists (it must not hold its write end)
sub('''    int pfd[2];
    if (pipe(pfd) < 0) {''', '''    if (O1.trace && !strcmp(t->id, "lr16"))
        o1_watch_start();
    int pfd[2];
    if (pipe(pfd) < 0) {''')
sub('''    fflush(stdout);
    after_case(t);
    return bad;
}''', '''    fflush(stdout);
    after_case(t);
    if (!strcmp(t->id, "lr18"))
        o1_watch_stop();
    return bad;
}''')

# ---------------------------------------------------------------- options
sub('''        else if (!strcmp(a, "--list")) C.list = 1;''', '''        else if (!strcmp(a, "--list")) C.list = 1;
        else if (!strcmp(a, "--o1trace")) O1.trace = 1;
        else if (!strcmp(a, "--o1watch")) O1.watch = 1;
        else if (!strcmp(a, "--o1early")) O1.early = 1;
        else if (!strcmp(a, "--o1early=imm")) O1.early = 2;
        else if (!strncmp(a, "--o1priv=", 9)) O1.priv = atoi(a + 9);
        else if (!strncmp(a, "--o1delay=", 10)) O1.delay_ms = atoi(a + 10);''')
sub('''    diag("info: stall_ctl=%s lq_state_ctl=%s", C.stall_ctl ? C.stall_ctl : "-", C.lqstate_ctl ? C.lqstate_ctl : "-");''',
    '''    diag("info: stall_ctl=%s lq_state_ctl=%s", C.stall_ctl ? C.stall_ctl : "-", C.lqstate_ctl ? C.lqstate_ctl : "-");
    if (O1.trace)
        diag("o1: diagnostics trace=%d watch=%d early=%d priv=%d delay=%d", O1.trace, O1.watch, O1.early, O1.priv, O1.delay_ms);''')
sub('''    diag("summary: %d cases, %d not ok, %d skipped by gate (stack=%s)", k, bad, skipped, C.stack);''',
    '''    o1_watch_stop();
    o1_flush();
    diag("summary: %d cases, %d not ok, %d skipped by gate (stack=%s)", k, bad, skipped, C.stack);''')

src = src.replace(' * Static build: gcc -static -O2 -o abi-tests abi-tests.c (userspace/build.sh).\n',
                  ' * Static build: gcc -static -O2 -o abi-tests abi-tests.c (userspace/build.sh).\n'
                  ' *\n * O-1 DIAGNOSTIC COPY generated by userspace/abi-tests/o1diag/make-o1diag.py: not a test binary\n'
                  ' * of the P3 matrix; the --o1* options are described there.\n', 1)
open(out, 'w').write(src)
print(f"make-o1diag: wrote {out} ({src.count(chr(10))} lines)")
