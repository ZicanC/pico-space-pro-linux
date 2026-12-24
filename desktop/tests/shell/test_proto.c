// SPDX-License-Identifier: BSL-1.0
/*
 * test_proto.c - tests of the messages between psl-spaced and psl-shell (desktop/docs/05-shell.md 8.1): writing and reading,
 * packets that are none, and real sockets with somebody at the other end who does not read or goes away. The socket part
 * needs SOCK_SEQPACKET for unix sockets, which macOS does not have; there it is left out.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../src/shell-proto/shell_proto.h"

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#define COUNT(a) ((int)(sizeof(a) / sizeof((a)[0])))

static const char *group;
static int checks, failures;

static void
ok(bool good, const char *what, int line)
{
	checks++;
	if (!good && ++failures <= 30) {
		printf("  %s, line %d: %s (errno: %s)\n", group, line, what, strerror(errno));
	}
}
#define OK(cond) ok(cond, #cond, __LINE__)

// What a message looks like on the wire.
static bool
reads(const struct sm_out *o, const char *want)
{
	return !o->bad && o->len == strlen(want) && !memcmp(o->buf, want, o->len);
}

static bool
parse(struct sm_msg *m, const char *text)
{
	return sm_parse(m, text, strlen(text));
}

/*
 * Writing and reading.
 */

static void
test_text(void)
{
	static struct sm_out o;
	static struct sm_msg m;
	sm_begin(&o, "show");
	sm_str(&o, "id", "library");
	sm_str(&o, "from", "dock");
	OK(reads(&o, "show id=library from=dock"));
	OK(sm_parse(&m, o.buf, o.len) && !strcmp(m.verb, "show") && m.n == 2);
	OK(!strcmp(sm_get(&m, "id"), "library") && !strcmp(sm_get(&m, "from"), "dock") && !sm_get(&m, "fro") && !sm_get(&m, ""));
	OK(!strcmp(sm_get_or(&m, "id", "x"), "library") && !strcmp(sm_get_or(&m, "why", "x"), "x") && !sm_get_or(&m, "why", NULL));
	sm_begin(&o, "regions");
	sm_str(&o, "r", "app 0:button:116,10,76,76");
	sm_str(&o, "text", "50 % = 1/2");
	sm_str(&o, "none", NULL);
	sm_str(&o, "empty", "");
	OK(reads(&o, "regions r=app%200:button:116,10,76,76 text=50%20%25%20%3d%201/2 none= empty="));
	OK(sm_parse(&m, o.buf, o.len) && !strcmp(sm_get(&m, "text"), "50 % = 1/2") && !strcmp(sm_get(&m, "none"), ""));
	sm_begin(&o, "home");
	OK(reads(&o, "home") && sm_parse(&m, o.buf, o.len) && m.n == 0 && !strcmp(m.verb, "home"));
}

// Every byte there is comes back, alone and in between.
static void
test_bytes(void)
{
	static struct sm_out o;
	static struct sm_msg m;
	char all[256 * 3], want[16];
	int n = 0;
	for (int b = 1; b < 256; b++) {
		const char one[] = {(char)b, 0};
		bool plain = b > 32 && b < 127 && b != '%' && b != '=';
		snprintf(want, sizeof(want), plain ? "v k=%c" : "v k=%%%02x", (unsigned)b);
		sm_begin(&o, "v");
		sm_str(&o, "k", one);
		OK(reads(&o, want));
		OK(sm_parse(&m, o.buf, o.len) && m.n == 1 && !strcmp(sm_get(&m, "k"), one));
		all[n++] = (char)b;
		all[n++] = 'a';
	}
	all[n] = 0;
	sm_begin(&o, "v");
	sm_str(&o, "k", all);
	sm_str(&o, "z", "end");
	OK(sm_parse(&m, o.buf, o.len) && m.n == 2 && !strcmp(sm_get(&m, "k"), all) && !strcmp(sm_get(&m, "z"), "end"));
	// Both ways to write the digits are read.
	OK(parse(&m, "v k=%e4%BD%a0") && !strcmp(sm_get(&m, "k"), "\xe4\xbd\xa0"));
}

static void
test_numbers(void)
{
	static struct sm_out o;
	static struct sm_msg m;
	double d = 7;
	sm_begin(&o, "v");
	sm_num(&o, "a", 0.0014302741358760433);
	sm_num(&o, "b", -2.5);
	sm_num(&o, "c", 0);
	sm_num(&o, "d", 1e-7);
	sm_num(&o, "e", 1e20);
	sm_num(&o, "f", 1234567890123.0);
	sm_int(&o, "g", INT_MIN);
	sm_int(&o, "h", 16384);
	OK(reads(&o, "v a=0.001430274136 b=-2.5 c=0 d=1e-07 e=1e+20 f=1.23456789e+12 g=-2147483648 h=16384"));
	OK(sm_parse(&m, o.buf, o.len) && sm_get_num(&m, "a", &d) && fabs(d - 0.0014302741358760433) < 1e-12);
	OK(sm_get_num(&m, "d", &d) && d == 1e-7 && sm_num_or(&m, "b", 1) == -2.5 && sm_num_or(&m, "x", 1) == 1);
	OK(sm_int_or(&m, "g", 1) == INT_MIN && sm_int_or(&m, "h", 1) == 16384 && sm_int_or(&m, "e", 5) == 5 && sm_int_or(&m, "x", 5) == 5);
	// Numbers that are none leave everything as it was.
	static const char *const none[] = {"v a=", "v a=abc", "v a=1x", "v a=1,5", "v a=nan", "v a=inf", "v a=-inf", "v a=1e999", "v a=1%202", "v b=1"};
	d = 7;
	for (int i = 0; i < COUNT(none); i++) {
		OK(parse(&m, none[i]) && !sm_get_num(&m, "a", &d) && d == 7 && sm_num_or(&m, "a", 3) == 3 && sm_int_or(&m, "a", 4) == 4);
	}
	OK(parse(&m, "v a=2.9 b=-2.9 c=2147483648") && sm_int_or(&m, "a", 0) == 2 && sm_int_or(&m, "b", 0) == -2 && sm_int_or(&m, "c", 6) == 6);
	// What is not a number cannot be sent.
	static const double wrong[] = {NAN, INFINITY, -INFINITY};
	for (int i = 0; i < COUNT(wrong); i++) {
		sm_begin(&o, "v");
		sm_num(&o, "a", wrong[i]);
		sm_int(&o, "b", 1);
		OK(o.bad);
	}
}

static void
test_repeated_keys(void)
{
	static struct sm_out o;
	static struct sm_msg m;
	char value[16];
	sm_begin(&o, "regions");
	sm_str(&o, "id", "dock");
	for (int i = 0; i < 72; i++) {
		snprintf(value, sizeof(value), "r %d", i);
		sm_str(&o, "r", value);
	}
	OK(sm_parse(&m, o.buf, o.len) && m.n == 73 && !strcmp(sm_get(&m, "r"), "r 0"));
	for (int i = 0; i < 72; i++) {
		snprintf(value, sizeof(value), "r %d", i);
		OK(!strcmp(m.pair[i + 1].key, "r") && !strcmp(m.pair[i + 1].value, value));
	}
}

static void
test_limits(void)
{
	static struct sm_out o;
	static struct sm_msg m;
	static char big[SM_MAX + 8];
	// "v k=" and as much as there is room for
	memset(big, 'x', sizeof(big));
	big[SM_MAX - 4] = 0;
	sm_begin(&o, "v");
	sm_str(&o, "k", big);
	OK(!o.bad && o.len == SM_MAX && sm_parse(&m, o.buf, o.len) && strlen(sm_get(&m, "k")) == SM_MAX - 4);
	sm_str(&o, "l", "");
	OK(o.bad && o.len <= SM_MAX && sm_send(-1, &o, -1) == -1 && errno == EMSGSIZE);
	big[SM_MAX - 4] = 'x';
	big[SM_MAX - 3] = 0;
	sm_begin(&o, "v");
	OK(!o.bad); // a new message is a new beginning
	sm_str(&o, "k", big);
	OK(o.bad);
	// Written as %XX everything takes three times the room.
	memset(big, ' ', sizeof(big));
	big[(SM_MAX - 4) / 3 + 1] = 0;
	sm_begin(&o, "v");
	sm_str(&o, "k", big);
	OK(o.bad);
	big[(SM_MAX - 4) / 3] = 0;
	sm_begin(&o, "v");
	sm_str(&o, "k", big);
	OK(!o.bad && sm_parse(&m, o.buf, o.len) && !strcmp(sm_get(&m, "k"), big));
	memset(big, 'x', sizeof(big));
	OK(sm_parse(&m, big, SM_MAX) && !sm_parse(&m, big, SM_MAX + 1) && !sm_parse(&m, big, 0));
	// The number of pairs
	for (int n = SM_MAX_PAIRS; n <= SM_MAX_PAIRS + 1; n++) {
		sm_begin(&o, "v");
		for (int i = 0; i < n; i++) {
			sm_int(&o, "k", i);
		}
		OK(!o.bad && sm_parse(&m, o.buf, o.len) == (n == SM_MAX_PAIRS));
	}
	// Names that would be read as something else
	static const char *const wrong[] = {"", "a b", "a=b", "a%b", "a\n", "\xc3\xa4"};
	for (int i = 0; i < COUNT(wrong); i++) {
		sm_begin(&o, wrong[i]);
		OK(o.bad);
		sm_begin(&o, "v");
		sm_str(&o, wrong[i], "x");
		OK(o.bad && sm_send(-1, &o, -1) == -1 && errno == EMSGSIZE);
	}
}

static void
test_not_a_message(void)
{
	static struct sm_msg m;
	static const char *const wrong[] = {"", " ", "=", "a=b", " a", "a ", "a  b=c", "a b", "a =c", "a b=c ", "a b=%", "a b=%1", "a b=%1g",
	                                    "a b=%zz", "a b=%00", "a b=c%", "a b=c d", "a b=%%20"};
	for (int i = 0; i < COUNT(wrong); i++) {
		if (parse(&m, wrong[i])) {
			printf("  taken for a message: \"%s\"\n", wrong[i]);
			OK(false);
		}
		OK(m.n >= 0 && m.n <= SM_MAX_PAIRS && m.verb);
	}
	OK(!sm_parse(&m, "a b=c\0d", 7) && !sm_parse(&m, "\0", 1));
	OK(parse(&m, "a") && parse(&m, "a b=") && parse(&m, "a b=c=d") && !strcmp(sm_get(&m, "b"), "c=d"));
}

// Noise and damaged messages: whatever passes as a message can be used, and says the same when it is sent on.
static void
test_noise(void)
{
	static const char letters[] = "ab= =%% 0123456789abcdefg\n\x80\xff:,.-";
	static struct sm_msg m, again;
	static struct sm_out o;
	uint32_t dice = 2463534242u;
	int good = 0;
	for (int round = 0; round < 100000; round++) {
		char data[64];
		size_t n = 0, len = 1 + round % (sizeof(data) - 1);
		memcpy(data, "v k=", 4);
		for (n = round % 2 ? 4 : 0; n < len; n++) {
			dice ^= dice << 13;
			dice ^= dice >> 17;
			dice ^= dice << 5;
			data[n] = dice % 97 == 0 ? (char)(dice >> 8) : letters[(dice >> 8) % (sizeof(letters) - 1)];
		}
		if (!sm_parse(&m, data, n)) {
			continue;
		}
		good++;
		bool fits = true;
		sm_begin(&o, "v");
		for (int i = 0; i < m.n; i++) {
			fits = fits && m.pair[i].key >= m.buf && m.pair[i].value + strlen(m.pair[i].value) < m.buf + sizeof(m.buf);
			sm_str(&o, "k", m.pair[i].value);
		}
		OK(fits && !o.bad && sm_parse(&again, o.buf, o.len) && again.n == m.n);
		for (int i = 0; i < m.n && i < again.n; i++) {
			OK(!strcmp(again.pair[i].value, m.pair[i].value));
		}
	}
	OK(good > 1000);
}

/*
 * Sockets.
 */

static int here = -1, there = -1; // the two ends of a connection
static char folder[256];

static void
hang_up(void)
{
	if (here >= 0) {
		close(here);
	}
	if (there >= 0) {
		close(there);
	}
	here = there = -1;
}

static bool
call_up(void) // connects here with there
{
	int ends[2];
	hang_up();
	if (socketpair(AF_UNIX, SOCK_SEQPACKET, 0, ends) != 0) {
		return false;
	}
	here = ends[0];
	there = ends[1];
	return fcntl(here, F_SETFL, O_NONBLOCK) == 0 && fcntl(there, F_SETFL, O_NONBLOCK) == 0;
}

static int
open_files(void)
{
	int n = 0;
	for (int i = 0; i < 256; i++) {
		n += fcntl(i, F_GETFD) != -1;
	}
	return n;
}

static int
say(const char *verb, long n, int fd)
{
	static struct sm_out o;
	sm_begin(&o, verb);
	sm_int(&o, "n", n);
	return sm_send(here, &o, fd);
}

static void
test_socket(void)
{
	static struct sm_msg m;
	int fd = 5;
	OK(call_up());
	OK(sm_recv(there, &m, &fd) == 0 && fd == -1); // nothing yet, and no waiting
	OK(say("one", 1, -1) == 0 && say("two", 2, -1) == 0);
	OK(sm_recv(there, &m, &fd) == 1 && fd == -1 && !strcmp(m.verb, "one") && sm_int_or(&m, "n", 0) == 1);
	OK(sm_recv(there, &m, &fd) == 1 && fd == -1 && !strcmp(m.verb, "two") && sm_int_or(&m, "n", 0) == 2);
	OK(sm_recv(there, &m, &fd) == 0);
	// The longest one
	static struct sm_out o;
	static char big[SM_MAX];
	memset(big, 'x', sizeof(big));
	big[SM_MAX - 4] = 0;
	sm_begin(&o, "v");
	sm_str(&o, "k", big);
	OK(o.len == SM_MAX && sm_send(here, &o, -1) == 0 && sm_recv(there, &m, &fd) == 1 && !strcmp(sm_get(&m, "k"), big));
	hang_up();
}

static void
test_file_descriptor(void)
{
	static struct sm_msg m;
	int pipes[2], fd = -1, files = open_files();
	char text[8] = "";
	OK(call_up() && pipe(pipes) == 0);
	OK(say("panel", 1, pipes[0]) == 0 && say("commit", 2, -1) == 0);
	close(pipes[0]);
	OK(sm_recv(there, &m, &fd) == 1 && fd >= 0 && !strcmp(m.verb, "panel"));
	OK(fcntl(fd, F_GETFD) == FD_CLOEXEC); // programs that the shell starts must not get it
	OK(write(pipes[1], "hello", 5) == 5 && read(fd, text, sizeof(text)) == 5 && !memcmp(text, "hello", 5));
	close(fd);
	OK(sm_recv(there, &m, &fd) == 1 && fd == -1);
	// Several at once: one is kept, nothing leaks. A damaged message, or a packet that is too long: none is kept.
	int three[3] = {dup(pipes[1]), dup(pipes[1]), dup(pipes[1])};
	static char big[SM_MAX + 1];
	memset(big, 'x', sizeof(big));
	const struct
	{
		const char *data;
		size_t len;
		int count, result;
	} t[] = {{"panel id=a", 10, 3, 1}, {"panel id", 8, 1, -2}, {"panel id", 8, 3, -2}, {big, sizeof(big), 1, -2}, {big, sizeof(big), 0, -2}};
	for (int i = 0; i < COUNT(t); i++) {
		union
		{
			struct cmsghdr align;
			char buf[CMSG_SPACE(sizeof(three))];
		} ctl = {0};
		struct iovec iov = {.iov_base = (void *)(uintptr_t)t[i].data, .iov_len = t[i].len};
		struct msghdr mh = {.msg_iov = &iov, .msg_iovlen = 1};
		if (t[i].count > 0) {
			mh.msg_control = ctl.buf;
			mh.msg_controllen = CMSG_SPACE((size_t)t[i].count * sizeof(int));
			struct cmsghdr *cm = CMSG_FIRSTHDR(&mh);
			cm->cmsg_level = SOL_SOCKET;
			cm->cmsg_type = SCM_RIGHTS;
			cm->cmsg_len = CMSG_LEN((size_t)t[i].count * sizeof(int));
			memcpy(CMSG_DATA(cm), three, (size_t)t[i].count * sizeof(int));
		}
		int before = open_files();
		OK(sendmsg(here, &mh, 0) == (ssize_t)t[i].len && say("next", i, -1) == 0);
		OK(sm_recv(there, &m, &fd) == t[i].result && (fd >= 0) == (t[i].result == 1));
		if (fd >= 0) {
			close(fd);
		}
		OK(open_files() == before);
		OK(sm_recv(there, &m, &fd) == 1 && !strcmp(m.verb, "next") && sm_int_or(&m, "n", -1) == i); // and it goes on
	}
	for (int i = 0; i < 3; i++) {
		close(three[i]);
	}
	close(pipes[1]);
	hang_up();
	OK(open_files() == files);
}

static void
test_does_not_read(void)
{
	static struct sm_msg m;
	int fd;
	long n = 0;
	OK(call_up());
	errno = 0;
	while (n < 1000000 && say("n", n, -1) == 0) {
		n++;
	}
	OK(n > 10 && n < 1000000 && (errno == EAGAIN || errno == EWOULDBLOCK));
	// Everything that was accepted arrives, in order, and then there is room again.
	bool order = true;
	for (long i = 0; i < n; i++) {
		order = order && sm_recv(there, &m, &fd) == 1 && sm_int_or(&m, "n", -1) == i;
	}
	OK(order && sm_recv(there, &m, &fd) == 0);
	OK(say("n", 7, -1) == 0 && sm_recv(there, &m, &fd) == 1 && sm_int_or(&m, "n", -1) == 7);
	hang_up();
}

static void
test_disappears(void)
{
	static struct sm_msg m;
	int fd;
	OK(call_up() && say("last", 1, -1) == 0);
	close(here); // what was sent before is still to be read
	here = -1;
	OK(sm_recv(there, &m, &fd) == 1 && !strcmp(m.verb, "last"));
	OK(sm_recv(there, &m, &fd) == -1 && fd == -1);
	here = there; // sending now: an error and not a signal that ends the program
	there = -1;
	OK(say("anybody", 1, -1) == -1 && errno == EPIPE);
	hang_up();
	// It goes with something unread.
	OK(call_up() && say("unread", 1, -1) == 0);
	close(there);
	there = -1;
	OK(say("anybody", 1, -1) == -1);
	OK(sm_recv(here, &m, &fd) == -1);
	hang_up();
	// What it has said before counts then as well.
	static struct sm_out o;
	sm_begin(&o, "unread");
	OK(call_up() && say("last", 1, -1) == 0 && sm_send(there, &o, -1) == 0);
	close(here);
	here = -1;
	OK(sm_recv(there, &m, &fd) == 1 && !strcmp(m.verb, "last"));
	OK(sm_recv(there, &m, &fd) == -1);
	hang_up();
	OK(sm_recv(-1, &m, &fd) == -1 && say("x", 1, -1) == -1);
}

static void
test_connect(void)
{
	static struct sm_msg m;
	char path[sizeof(folder) + 16], too_long[200];
	struct stat st;
	int fd;
	snprintf(path, sizeof(path), "%s/s", folder);
	OK(sm_connect(path) == -1 && errno == ENOENT);
	mode_t mask = umask(0);
	int listening = sm_listen(path);
	OK(listening >= 0 && umask(mask) == 0); // the mask of the program is as it was
	OK(stat(path, &st) == 0 && (st.st_mode & 0777) == 0600);
	OK(accept(listening, NULL, NULL) == -1 && (errno == EAGAIN || errno == EWOULDBLOCK) && fcntl(listening, F_GETFD) == FD_CLOEXEC);
	here = sm_connect(path);
	OK(here >= 0 && (fcntl(here, F_GETFL) & O_NONBLOCK) && fcntl(here, F_GETFD) == FD_CLOEXEC);
	there = accept(listening, NULL, NULL);
	OK(there >= 0 && say("hello", 1, -1) == 0 && sm_recv(there, &m, &fd) == 1 && !strcmp(m.verb, "hello"));
	hang_up();
	// Whoever starts later takes over the name; nobody listens at the old one.
	int second = sm_listen(path);
	OK(second >= 0);
	close(listening);
	here = sm_connect(path);
	OK(here >= 0);
	hang_up();
	close(second);
	OK(sm_connect(path) == -1 && errno == ECONNREFUSED);
	unlink(path);
	memset(too_long, 'x', sizeof(too_long) - 1);
	too_long[sizeof(too_long) - 1] = 0;
	OK(sm_listen(too_long) == -1 && errno == ENAMETOOLONG && sm_connect(too_long) == -1 && errno == ENAMETOOLONG);
	OK(sm_listen("") == -1 && sm_connect("") == -1);
	snprintf(path, sizeof(path), "%s/no/s", folder);
	OK(sm_listen(path) == -1 && errno == ENOENT);
}

static const struct
{
	const char *name;
	void (*run)(void);
	bool sockets;
} groups[] = {
    {"messages", test_text, false},
    {"every byte", test_bytes, false},
    {"numbers", test_numbers, false},
    {"repeated keys", test_repeated_keys, false},
    {"limits", test_limits, false},
    {"not a message", test_not_a_message, false},
    {"noise", test_noise, false},
    {"socket", test_socket, true},
    {"file descriptors", test_file_descriptor, true},
    {"somebody who does not read", test_does_not_read, true},
    {"somebody who disappears", test_disappears, true},
    {"listen and connect", test_connect, true},
};

int
main(int argc, char *argv[])
{
	snprintf(folder, sizeof(folder), "%s", argc > 1 ? argv[1] : "."); // where a socket may be made
	bool sockets = call_up();
	int left_out = 0;
	hang_up();
	for (int i = 0; i < COUNT(groups); i++) {
		int before = failures, done = checks;
		group = groups[i].name;
		if (groups[i].sockets && !sockets) {
			printf("SKIP: %s (no SOCK_SEQPACKET on this system)\n", group);
			left_out++;
			continue;
		}
		groups[i].run();
		printf("%s: %s (%d checks)\n", failures == before ? "PASS" : "FAIL", group, checks - done);
	}
	printf("messages: %d checks, %d failed, %d groups left out\n", checks, failures, left_out);
	return failures > 0;
}
