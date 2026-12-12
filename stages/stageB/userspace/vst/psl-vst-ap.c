// SPDX-License-Identifier: MIT
/*
 * psl-vst-ap - the AP side of the stage B12 display path (docs/b12-display-rpc.md).
 *
 * Sends the display requests the model's "vivian_vst" service answers, and
 * optionally forwards the two /dev/bd_display0 calls that gate them:
 *
 *   psl-vst-ap on [fps] [--bypass] [--vendor <n>] [--splash]
 *   psl-vst-ap off
 *   psl-vst-ap backlight <level>
 *   psl-vst-ap temp <centi-degrees>
 *   psl-vst-ap query
 *   psl-vst-ap serve [<n>] [--node <path>]   read n events from the node and
 *                                            send ON after boot-display-on
 *
 * It speaks LiteRPC with raw syscalls on /dev/literpc* (the same kernel ABI
 * the P0 tests use), so it needs the clean-room psl_literpc module and a
 * model whose display service is attached (device property display=on).
 *
 * TEST SCAFFOLDING: this is not the vendor control path. The request layout
 * and the result codes are the model's own; see the document.
 *
 * Every line it prints starts with "[vst] " so a run script can grep it.
 * Exit status: 0 everything asked for succeeded, 1 a request failed or was
 * refused by the model, 2 usage, 3 no LiteRPC endpoint or no service.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <time.h>
#include <unistd.h>

#define SYSCLS      "/sys/class/literpc"
#define LR_CREATE   0x4088b501u
#define LR_DESTROY  0x0000b502u
#define LR_HDR      16
#define SVC         "vivian_vst"

#define OP_ON       0x5003u
#define OP_OFF      0x5002u
#define OP_BL       0x5014u
#define OP_TEMP     0x501au
#define OP_QUERY    0x5000u

struct lr_info {
    char name[128];
    uint32_t src;
    uint32_t dst;
};

static struct {
    int ctrl, id, fd;
    uint32_t addr;
    uint8_t seq;
    char name[64];
} L = { -1, -1, -1, 0, 0x70, { 0 } };

static long now_ms(void)
{
    struct timespec ts;

    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000L + ts.tv_nsec / 1000000L;
}

static void msleep(long ms)
{
    struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };

    nanosleep(&ts, NULL);
}

static int read_file(const char *path, char *buf, size_t cap)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    ssize_t n;

    if (fd < 0) {
        return -errno;
    }
    n = read(fd, buf, cap - 1);
    close(fd);
    if (n < 0) {
        return -EIO;
    }
    buf[n] = 0;
    return (int)n;
}

static int lr_find_ctrl(void)
{
    DIR *d = opendir(SYSCLS);
    struct dirent *e;
    int id = -ENOENT, n;

    if (!d) {
        return -errno;
    }
    while ((e = readdir(d)) != NULL) {
        char p[300], v[64];

        if (sscanf(e->d_name, "literpc_ctrl%d", &n) != 1) {
            continue;
        }
        snprintf(p, sizeof p, SYSCLS "/%s/device/name", e->d_name);
        if (read_file(p, v, sizeof v) > 0 &&
            strcmp(v, "rpmsg_chrdev:A55\n") == 0) {
            id = n;
            break;
        }
    }
    closedir(d);
    return id;
}

static int lr_find_ept(const char *name)
{
    char dir[96], want[160];
    DIR *d;
    struct dirent *e;
    int id, found = -ENOENT;

    snprintf(dir, sizeof dir, SYSCLS "/literpc_ctrl%d", L.ctrl);
    snprintf(want, sizeof want, "%s\n", name);
    d = opendir(dir);
    if (!d) {
        return -errno;
    }
    while ((e = readdir(d)) != NULL) {
        char p[400], v[160];

        if (strncmp(e->d_name, "literpc_ctrl", 12) == 0 ||
            sscanf(e->d_name, "literpc%d", &id) != 1) {
            continue;
        }
        snprintf(p, sizeof p, "%s/%s/ept_name", dir, e->d_name);
        if (read_file(p, v, sizeof v) > 0 && strcmp(v, want) == 0 &&
            id > found) {
            found = id;
        }
    }
    closedir(d);
    return found;
}

static int lr_call(uint32_t dst, const void *data, size_t len, void *reply,
                   size_t cap, int timeout_ms)
{
    uint8_t buf[LR_HDR + 1100];
    uint8_t seq = ++L.seq;
    long t0 = now_ms();

    memset(buf, 0, LR_HDR);
    memcpy(buf + 4, &dst, 4);
    buf[8] = seq;
    memcpy(buf + LR_HDR, data, len);
    if (write(L.fd, buf, LR_HDR + len) < 0) {
        return -errno;
    }
    for (;;) {
        struct pollfd p = { .fd = L.fd, .events = POLLIN };
        long left = timeout_ms - (now_ms() - t0);
        ssize_t n;

        if (left <= 0 || poll(&p, 1, (int)left) <= 0) {
            return -ETIMEDOUT;
        }
        n = read(L.fd, buf, sizeof buf);
        if (n < 0) {
            return -errno;
        }
        if (n < LR_HDR || buf[8] != seq) {
            continue;
        }
        n -= LR_HDR;
        memcpy(reply, buf + LR_HDR, (size_t)n < cap ? (size_t)n : cap);
        return (int)n;
    }
}

/* 0, or a negative errno; prints the reason itself */
static int vst_open(void)
{
    struct lr_info in;
    char p[64], sd[96], v[32];
    uint8_t r[16];
    int fd, n;
    long t0;

    L.ctrl = lr_find_ctrl();
    if (L.ctrl < 0) {
        printf("[vst] no LiteRPC A55 control device (%s): is psl_literpc loaded?\n",
               strerror(-L.ctrl));
        return L.ctrl;
    }
    memset(&in, 0, sizeof in);
    snprintf(L.name, sizeof L.name, "vst-ap-%d", (int)getpid());
    snprintf(in.name, sizeof in.name, "%s", L.name);
    in.src = in.dst = 0xffffffffu;
    snprintf(p, sizeof p, "/dev/literpc_ctrl%d", L.ctrl);
    fd = open(p, O_RDWR | O_CLOEXEC);
    if (fd < 0) {
        printf("[vst] open %s: %s\n", p, strerror(errno));
        return -errno;
    }
    n = ioctl(fd, LR_CREATE, &in);
    close(fd);
    if (n < 0) {
        printf("[vst] create endpoint: %s\n", strerror(errno));
        return -errno;
    }
    L.id = lr_find_ept(L.name);
    if (L.id < 0) {
        printf("[vst] the endpoint did not appear in sysfs\n");
        return L.id;
    }
    snprintf(p, sizeof p, "/dev/literpc%d", L.id);
    snprintf(sd, sizeof sd, SYSCLS "/literpc%d/dev", L.id);
    for (t0 = now_ms();; msleep(10)) {
        struct stat st;
        unsigned ma, mi;

        if (read_file(sd, v, sizeof v) > 0 &&
            sscanf(v, "%u:%u", &ma, &mi) == 2 && stat(p, &st) == 0 &&
            S_ISCHR(st.st_mode) && major(st.st_rdev) == ma &&
            minor(st.st_rdev) == mi) {
            break;
        }
        if (now_ms() - t0 > 10000) {
            printf("[vst] %s did not appear\n", p);
            return -ETIMEDOUT;
        }
    }
    L.fd = open(p, O_RDWR | O_CLOEXEC);
    if (L.fd < 0) {
        printf("[vst] open %s: %s\n", p, strerror(errno));
        return -errno;
    }
    n = lr_call(0, SVC, strlen(SVC) + 1, r, sizeof r, 5000);
    if (n != 4) {
        printf("[vst] name lookup of %s failed (%d)\n", SVC, n);
        return n < 0 ? n : -EIO;
    }
    memcpy(&L.addr, r, 4);
    if (L.addr == 0xffffffffu) {
        printf("[vst] the co-processor has no %s service "
               "(device property display=on?)\n", SVC);
        return -ENOENT;
    }
    printf("[vst] %s at 0x%x via /dev/literpc%d\n", SVC, L.addr, L.id);
    return 0;
}

static void vst_close(void)
{
    if (L.fd >= 0) {
        ioctl(L.fd, LR_DESTROY, 0);
        close(L.fd);
        L.fd = -1;
    }
}

static const char *res_name(int32_t res)
{
    switch (res) {
    case 0:  return "ok";
    case 1:  return "already";
    case -1: return "badreq";
    case -2: return "badarg";
    case -3: return "not-ready";
    case -4: return "abnormal";
    default: return "?";
    }
}

static const char *state_name(uint32_t st)
{
    static const char *n[] = { "off", "starting", "on", "abnormal" };

    return st < 4 ? n[st] : "?";
}

/* one request; returns the result code, or a negative errno beyond -4 */
static int vst_req(const char *what, uint32_t op, uint32_t a0, uint32_t a1)
{
    uint8_t req[16], rep[32];
    uint32_t v[4] = { op, a0, a1, 0 };
    int32_t res;
    uint32_t st, shown;
    int n;

    memcpy(req, v, sizeof req);
    n = lr_call(L.addr, req, sizeof req, rep, sizeof rep, 5000);
    if (n < 0) {
        printf("[vst] %s: no reply (%s)\n", what, strerror(-n));
        return -100;
    }
    if (n != 16) {
        printf("[vst] %s: reply of %d bytes, want 16\n", what, n);
        return -101;
    }
    memcpy(&res, rep + 4, 4);
    memcpy(&st, rep + 8, 4);
    memcpy(&shown, rep + 12, 4);
    printf("[vst] %s op=0x%x arg0=0x%x arg1=%u -> res=%d (%s) state=%s shown=%u\n",
           what, op, a0, a1, res, res_name(res), state_name(st), shown);
    return res;
}

static int cmd_serve(int n_events, const char *node)
{
    int fd = open(node, O_RDONLY | O_CLOEXEC);
    int rc = 0, i;

    if (fd < 0) {
        printf("[vst] open %s: %s (is psl_bddisplay loaded?)\n", node,
               strerror(errno));
        return 3;
    }
    printf("[vst] serving %s, %d event(s)\n", node, n_events);
    for (i = 0; i < n_events; i++) {
        char line[128];
        ssize_t got;
        struct pollfd p = { .fd = fd, .events = POLLIN };

        if (poll(&p, 1, 10000) <= 0) {
            printf("[vst] no event within 10 s\n");
            rc = 1;
            break;
        }
        got = read(fd, line, sizeof line - 1);
        if (got <= 0) {
            printf("[vst] read %s: %s\n", node, strerror(errno));
            rc = 1;
            break;
        }
        line[got] = 0;
        while (got > 0 && line[got - 1] == '\n') {
            line[--got] = 0;
        }
        printf("[vst] node event: %s\n", line);
        if (strcmp(line, "boot-display-on") == 0) {
            if (vst_req("display-on (after boot-display-on)", OP_ON, 1, 90)
                != 0) {
                rc = 1;
            }
        }
    }
    close(fd);
    return rc;
}

static int usage(void)
{
    fputs("usage: psl-vst-ap on [fps] [--bypass] [--vendor <n>] [--splash]\n"
          "       psl-vst-ap off | query | backlight <level> | temp <value>\n"
          "       psl-vst-ap serve [<events>] [--node <path>]\n", stderr);
    return 2;
}

int main(int argc, char **argv)
{
    const char *node = "/dev/bd_display0";
    const char *cmd;
    uint32_t a0 = 1, a1 = 90;
    int nev = 1;
    int i, rc, res;

    if (argc < 2) {
        return usage();
    }
    cmd = argv[1];
    setvbuf(stdout, NULL, _IOLBF, 0);

    if (strcmp(cmd, "on") == 0) {
        for (i = 2; i < argc; i++) {
            if (strcmp(argv[i], "--bypass") == 0) {
                a0 |= 2;
            } else if (strcmp(argv[i], "--splash") == 0) {
                a0 |= 0x100;
            } else if (strcmp(argv[i], "--vendor") == 0 && i + 1 < argc) {
                a0 |= (uint32_t)strtoul(argv[++i], NULL, 0) << 16;
            } else if (argv[i][0] != '-') {
                a1 = (uint32_t)strtoul(argv[i], NULL, 0);
            } else {
                return usage();
            }
        }
    } else if (strcmp(cmd, "serve") == 0) {
        for (i = 2; i < argc; i++) {
            if (strcmp(argv[i], "--node") == 0 && i + 1 < argc) {
                node = argv[++i];
            } else if (argv[i][0] != '-') {
                nev = atoi(argv[i]);
            } else {
                return usage();
            }
        }
    } else if (strcmp(cmd, "backlight") == 0 || strcmp(cmd, "temp") == 0) {
        if (argc < 3) {
            return usage();
        }
        a0 = (uint32_t)strtoul(argv[2], NULL, 0);
    } else if (strcmp(cmd, "off") != 0 && strcmp(cmd, "query") != 0) {
        return usage();
    }

    rc = vst_open();
    if (rc < 0) {
        vst_close();
        return 3;
    }
    if (strcmp(cmd, "on") == 0) {
        res = vst_req("display-on", OP_ON, a0, a1);
    } else if (strcmp(cmd, "off") == 0) {
        res = vst_req("display-off", OP_OFF, 0, 0);
    } else if (strcmp(cmd, "backlight") == 0) {
        res = vst_req("backlight", OP_BL, a0, 0);
    } else if (strcmp(cmd, "temp") == 0) {
        res = vst_req("panel-temp", OP_TEMP, a0, 0);
    } else if (strcmp(cmd, "query") == 0) {
        res = vst_req("query", OP_QUERY, 0, 0);
    } else {
        rc = cmd_serve(nev < 1 ? 1 : nev, node);
        vst_close();
        return rc;
    }
    vst_close();
    /* "already" is not a failure: the panels are in the state we asked for. */
    return (res == 0 || res == 1) ? 0 : 1;
}
