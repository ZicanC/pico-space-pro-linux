// SPDX-License-Identifier: MIT
/*
 * psl-logd.c - minimal stand-in for Android logd's write socket in the stage B guest, so that
 * liblog messages of the bionic programs of userspace/bionic (e.g. the vendor literpc.so,
 * which logs with __android_log_print) become visible. Static glibc program.
 *
 *   psl-logd SOCKET OUTFILE
 *
 * Binds a SOCK_DGRAM unix socket at SOCKET (liblog writes to /dev/socket/logdw) and appends
 * one line per text record to OUTFILE:
 *     <buffer> <P>/<tag>: <message>
 * (P = V D I W E F; no time stamp and no thread id, so equivalent runs give equal output;
 * a message with several lines gives one output line per line). Binary (event) records are
 * printed as "<buffer> event <hex>". Record layout, as written by AOSP liblog: a packed header
 * { u8 log id; u16 tid; u32 tv_sec; u32 tv_nsec } followed by the payload; a text payload is
 * u8 priority, NUL-terminated tag, NUL-terminated message.
 * Ends on SIGTERM or when its parent exits (PR_SET_PDEATHSIG); the caller removes SOCKET.
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#define HDR_LEN 11 /* 1 + 2 + 4 + 4, packed */

static int out_fd = -1;

static void emit(const char *s, size_t n)
{
    while (n > 0) {
        ssize_t w = write(out_fd, s, n);
        if (w < 0 && errno == EINTR)
            continue;
        if (w <= 0)
            return;
        s += w;
        n -= (size_t)w;
    }
}

static const char *buffer_name(unsigned id)
{
    static const char *const names[] = { "main", "radio", "events", "system", "crash", "stats",
                                         "security", "kernel" };
    return id < sizeof names / sizeof names[0] ? names[id] : "unknown";
}

static void text_record(const char *buf, const unsigned char *p, size_t len)
{
    static const char prio_char[] = "??VDIWEFS";
    char line[256];
    const char *tag, *msg, *end = (const char *)p + len;
    unsigned prio = p[0];

    tag = (const char *)p + 1;
    msg = memchr(tag, 0, (size_t)(end - tag));
    msg = msg ? msg + 1 : end;
    if (msg > end)
        msg = end;
    /* split the message into lines; strip the final NUL / newline */
    const char *m = msg;
    do {
        const char *eol = m;
        while (eol < end && *eol != '\n' && *eol != 0)
            eol++;
        int n = snprintf(line, sizeof line, "%s %c/%.*s: ", buf,
                         prio < sizeof prio_char - 1 ? prio_char[prio] : '?',
                         (int)strnlen(tag, (size_t)(end - tag)), tag);
        if (n > 0)
            emit(line, (size_t)n < sizeof line ? (size_t)n : sizeof line - 1);
        emit(m, (size_t)(eol - m));
        emit("\n", 1);
        if (eol >= end || *eol == 0)
            break;
        m = eol + 1;
    } while (m < end && *m != 0);
}

static void binary_record(const char *buf, const unsigned char *p, size_t len)
{
    char line[16 + 2 * 64 + 8];
    int n = snprintf(line, sizeof line, "%s event ", buf);
    for (size_t i = 0; i < len && i < 64 && n > 0 && (size_t)n + 3 < sizeof line; i++)
        n += snprintf(line + n, sizeof line - (size_t)n, "%02x", p[i]);
    if (n > 0) {
        emit(line, (size_t)n < sizeof line ? (size_t)n : sizeof line - 1);
        emit("\n", 1);
    }
}

int main(int argc, char **argv)
{
    struct sockaddr_un sa;
    unsigned char rec[5 * 1024 + 1];
    int s;

    if (argc != 3) {
        fprintf(stderr, "usage: psl-logd SOCKET OUTFILE\n");
        return 2;
    }
    prctl(PR_SET_PDEATHSIG, SIGTERM);
    out_fd = open(argv[2], O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (out_fd < 0) {
        perror(argv[2]);
        return 1;
    }
    s = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (s < 0) {
        perror("socket");
        return 1;
    }
    memset(&sa, 0, sizeof sa);
    sa.sun_family = AF_UNIX;
    if (strlen(argv[1]) >= sizeof sa.sun_path) {
        fprintf(stderr, "psl-logd: socket path too long\n");
        return 2;
    }
    strcpy(sa.sun_path, argv[1]);
    unlink(argv[1]);
    if (bind(s, (struct sockaddr *)&sa, sizeof sa) < 0) {
        perror("bind");
        return 1;
    }
    chmod(argv[1], 0666);
    for (;;) {
        ssize_t n = recv(s, rec, sizeof rec - 1, 0);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            perror("recv");
            return 1;
        }
        if (n <= HDR_LEN)
            continue;
        const char *buf = buffer_name(rec[0]);
        const unsigned char *p = rec + HDR_LEN;
        size_t len = (size_t)n - HDR_LEN;
        /* events (2), stats (5) and security (6) carry binary payloads */
        if (rec[0] == 2 || rec[0] == 5 || rec[0] == 6)
            binary_record(buf, p, len);
        else
            text_record(buf, p, len);
    }
}
