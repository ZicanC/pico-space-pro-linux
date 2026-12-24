// SPDX-License-Identifier: BSL-1.0
#ifndef _GNU_SOURCE
#define _GNU_SOURCE // MSG_CMSG_CLOEXEC, accept4
#endif
#include "shell_proto.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

static void
put(struct sm_out *o, char ch)
{
	if (o->len >= SM_MAX) {
		o->bad = true;
		return;
	}
	o->buf[o->len++] = ch;
}

static bool
plain(unsigned char ch)
{
	return ch > ' ' && ch < 0x7f && ch != '%' && ch != '=';
}

void
sm_begin(struct sm_out *o, const char *verb)
{
	o->len = 0;
	o->bad = !verb[0];
	for (const char *p = verb; *p; p++) {
		if (!plain((unsigned char)*p)) {
			o->bad = true;
		}
		put(o, *p);
	}
}

void
sm_str(struct sm_out *o, const char *key, const char *value)
{
	static const char hex[] = "0123456789abcdef";
	put(o, ' ');
	if (!key[0]) {
		o->bad = true;
	}
	for (const char *p = key; *p; p++) {
		if (!plain((unsigned char)*p)) {
			o->bad = true;
		}
		put(o, *p);
	}
	put(o, '=');
	for (const unsigned char *p = (const unsigned char *)(value ? value : ""); *p; p++) {
		if (plain(*p)) {
			put(o, (char)*p);
		} else {
			put(o, '%');
			put(o, hex[*p >> 4]);
			put(o, hex[*p & 15]);
		}
	}
}

void
sm_num(struct sm_out *o, const char *key, double value)
{
	char tmp[40];
	if (!isfinite(value)) {
		o->bad = true;
		value = 0;
	}
	snprintf(tmp, sizeof(tmp), "%.10g", value);
	sm_str(o, key, tmp);
}

void
sm_int(struct sm_out *o, const char *key, long value)
{
	char tmp[32];
	snprintf(tmp, sizeof(tmp), "%ld", value);
	sm_str(o, key, tmp);
}

static int
hexval(char c)
{
	return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
}

// Decodes %XX in place. A decoded zero byte would cut the string short, so it is refused.
static bool
unescape(char *s)
{
	char *w = s;
	for (char *r = s; *r; r++) {
		if (*r != '%') {
			*w++ = *r;
			continue;
		}
		int hi = hexval(r[1]);
		int lo = hi < 0 ? -1 : hexval(r[2]);
		if (lo < 0 || hi * 16 + lo == 0) {
			return false;
		}
		*w++ = (char)(hi * 16 + lo);
		r += 2;
	}
	*w = 0;
	return true;
}

bool
sm_parse(struct sm_msg *m, const char *data, size_t len)
{
	m->n = 0;
	m->verb = "";
	if (len == 0 || len > SM_MAX || memchr(data, 0, len)) {
		return false;
	}
	memcpy(m->buf, data, len);
	m->buf[len] = 0;
	char *p = m->buf;
	char *end = strchr(p, ' ');
	if (end) {
		*end = 0;
	}
	if (!p[0] || strchr(p, '=')) {
		return false;
	}
	m->verb = p;
	while (end) {
		p = end + 1;
		end = strchr(p, ' ');
		if (end) {
			*end = 0;
		}
		char *eq = strchr(p, '=');
		if (!eq || eq == p || m->n >= SM_MAX_PAIRS) {
			return false;
		}
		*eq = 0;
		if (!unescape(eq + 1)) {
			return false;
		}
		m->pair[m->n].key = p;
		m->pair[m->n].value = eq + 1;
		m->n++;
	}
	return true;
}

const char *
sm_get(const struct sm_msg *m, const char *key)
{
	for (int i = 0; i < m->n; i++) {
		if (!strcmp(m->pair[i].key, key)) {
			return m->pair[i].value;
		}
	}
	return NULL;
}

const char *
sm_get_or(const struct sm_msg *m, const char *key, const char *otherwise)
{
	const char *v = sm_get(m, key);
	return v ? v : otherwise;
}

bool
sm_get_num(const struct sm_msg *m, const char *key, double *value)
{
	const char *v = sm_get(m, key);
	if (!v || !v[0]) {
		return false;
	}
	char *end;
	double d = strtod(v, &end);
	if (*end || !isfinite(d)) {
		return false;
	}
	*value = d;
	return true;
}

double
sm_num_or(const struct sm_msg *m, const char *key, double otherwise)
{
	double d;
	return sm_get_num(m, key, &d) ? d : otherwise;
}

int
sm_int_or(const struct sm_msg *m, const char *key, int otherwise)
{
	double d;
	if (!sm_get_num(m, key, &d) || d < INT_MIN || d > INT_MAX) {
		return otherwise;
	}
	return (int)d;
}

static int
address(const char *path, struct sockaddr_un *sa)
{
	memset(sa, 0, sizeof(*sa));
	sa->sun_family = AF_UNIX;
	if (!path[0] || strlen(path) >= sizeof(sa->sun_path)) {
		errno = ENAMETOOLONG;
		return -1;
	}
	memcpy(sa->sun_path, path, strlen(path) + 1);
	return 0;
}

static int
new_socket(void)
{
	int s = socket(AF_UNIX, SOCK_SEQPACKET, 0);
	if (s < 0) {
		return -1;
	}
	int fl = fcntl(s, F_GETFL);
	if (fcntl(s, F_SETFD, FD_CLOEXEC) != 0 || fl < 0 || fcntl(s, F_SETFL, fl | O_NONBLOCK) != 0) {
		int e = errno;
		close(s);
		errno = e;
		return -1;
	}
	// Room for a burst of messages; the default is enough when this is refused.
	int size = 32 * SM_MAX;
	(void)setsockopt(s, SOL_SOCKET, SO_SNDBUF, &size, sizeof(size));
	return s;
}

int
sm_listen(const char *path)
{
	struct sockaddr_un sa;
	if (address(path, &sa) != 0) {
		return -1;
	}
	int s = new_socket();
	if (s < 0) {
		return -1;
	}
	unlink(path);
	mode_t old = umask(0177);
	int rc = bind(s, (struct sockaddr *)&sa, sizeof(sa));
	int e = errno;
	umask(old);
	if (rc != 0 || listen(s, 4) != 0) {
		e = rc != 0 ? e : errno;
		close(s);
		errno = e;
		return -1;
	}
	return s;
}

int
sm_connect(const char *path)
{
	struct sockaddr_un sa;
	if (address(path, &sa) != 0) {
		return -1;
	}
	int s = new_socket();
	if (s < 0) {
		return -1;
	}
	if (connect(s, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
		int e = errno;
		close(s);
		errno = e;
		return -1;
	}
	return s;
}

int
sm_send(int sock, const struct sm_out *o, int fd)
{
	if (o->bad || o->len == 0) {
		errno = EMSGSIZE;
		return -1;
	}
	struct iovec iov = {.iov_base = (void *)o->buf, .iov_len = o->len};
	union
	{
		struct cmsghdr align;
		char buf[CMSG_SPACE(sizeof(int))];
	} ctl = {0};
	struct msghdr mh = {.msg_iov = &iov, .msg_iovlen = 1};
	if (fd >= 0) {
		mh.msg_control = ctl.buf;
		mh.msg_controllen = sizeof(ctl.buf);
		struct cmsghdr *cm = CMSG_FIRSTHDR(&mh);
		cm->cmsg_level = SOL_SOCKET;
		cm->cmsg_type = SCM_RIGHTS;
		cm->cmsg_len = CMSG_LEN(sizeof(int));
		memcpy(CMSG_DATA(cm), &fd, sizeof(int));
	}
	int flags = 0;
#ifdef MSG_NOSIGNAL
	flags = MSG_NOSIGNAL;
#endif
	for (;;) {
		if (sendmsg(sock, &mh, flags) >= 0) {
			return 0;
		}
		if (errno != EINTR) {
			return -1;
		}
	}
}

int
sm_recv(int sock, struct sm_msg *m, int *fd)
{
	char data[SM_MAX + 1]; // one more than allowed, so that a packet that is too long shows
	struct iovec iov = {.iov_base = data, .iov_len = sizeof(data)};
	union
	{
		struct cmsghdr align;
		char buf[CMSG_SPACE(8 * sizeof(int))];
	} ctl;
	struct msghdr mh = {.msg_iov = &iov, .msg_iovlen = 1, .msg_control = ctl.buf, .msg_controllen = sizeof(ctl.buf)};
	int flags = 0;
#ifdef MSG_CMSG_CLOEXEC
	flags = MSG_CMSG_CLOEXEC;
#endif
	*fd = -1;
	ssize_t n;
	do {
		n = recvmsg(sock, &mh, flags);
		// ECONNRESET is said once, before anything else: the other side has gone and has not read everything. What it has
		// said itself is still there.
	} while (n < 0 && (errno == EINTR || errno == ECONNRESET));
	if (n < 0) {
		return errno == EAGAIN || errno == EWOULDBLOCK ? 0 : -1;
	}
	for (struct cmsghdr *cm = CMSG_FIRSTHDR(&mh); cm; cm = CMSG_NXTHDR(&mh, cm)) {
		if (cm->cmsg_level != SOL_SOCKET || cm->cmsg_type != SCM_RIGHTS) {
			continue;
		}
		size_t count = (cm->cmsg_len - CMSG_LEN(0)) / sizeof(int);
		for (size_t i = 0; i < count; i++) {
			int got;
			memcpy(&got, CMSG_DATA(cm) + i * sizeof(int), sizeof(int));
			if (*fd < 0) {
				*fd = got;
			} else {
				close(got);
			}
		}
	}
	if (n == 0) {
		if (*fd >= 0) {
			close(*fd);
			*fd = -1;
		}
		return -1;
	}
	if ((mh.msg_flags & (MSG_TRUNC | MSG_CTRUNC)) || !sm_parse(m, data, (size_t)n)) {
		if (*fd >= 0) {
			close(*fd);
			*fd = -1;
		}
		return -2;
	}
	return 1;
}
