// SPDX-License-Identifier: GPL-2.0-only
/*
 * tsync-abi - user ABI test of the AP <-> Vivian time synchronisation:
 * netlink protocol 31 and /dev/copro_ts (docs/b8-timesync-spec.md 4, 5.5).
 *
 * The same binary runs on the stock module and on psl_time_sync; its
 * output is TAP with every kernel-dependent value left out (pids, device
 * numbers, counter readings, timing), so the outputs of the three
 * configurations can be compared byte by byte (spec 5.4, strict mode).
 *
 * Pulses: the test needs, for pulse k, the virtual time T_k of the pulse
 * and the vts / coproMcuOffset words the Vivian side sends for it. They
 * come from a "pulse source". The only one implemented is the absolute
 * schedule ("sched"): T_k = t0 + k * period, with the message injected at
 * T_k by a model scenario file (raw x-ipc-v2a hook; see
 * drivers/test/b8/run-tsync.sh) or, later, by the model's time sync peer
 * armed with "tsync arm <t0> <period> <count>" (spec 5.3). For the peer
 * select --vclock peer (spec 5.2 clock). A source that asks the model for
 * each pulse ("tsync pulse" / "tsync get" through sim_ctl) only has to
 * fill struct pulse in pulse_get().
 *
 * Phases (--phase):
 *   common  ABI of the device and of the socket, then pulses 0..21: the
 *           scenarios S1 S2 S4-S11 S13 S15 of the spec and its reference
 *           vector (5.6). Identical on all configurations.
 *   own     only for psl_time_sync: malformed requests, parallel writes,
 *           pulse --first.
 *   rebind  only for psl_time_sync, after the caller has unbound and
 *           bound a driver again: pulses --first and --first + 1.
 *
 * Exit status: 0 all ok, 1 a check failed, 2 usage / bail out.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <poll.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <linux/netlink.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/wait.h>

#define NETLINK_TSYNC	31
#define IOC_OFFSET	0x40016d01u
#define IOC_QNS		0x40016d02u
#define IOC_CLEAR	0x40016d03u
#define REQ_LEN		0x410		/* what the known clients send */
#define MS		1000000ull	/* ns */
#define SETTLE_MS	100		/* act this long after a pulse */
#define QUIET_MS	300		/* "no message" = none for this long */

struct pulse {
	uint64_t t_ns;		/* virtual time of the pulse */
	uint64_t tick;		/* AP counter at the pulse */
	uint64_t q;		/* qns(tick) */
	uint64_t vts;		/* word 2-3 of the message */
	int64_t mcu;		/* word 4-5 of the message */
};

struct rx {
	ssize_t len;		/* datagram length */
	struct nlmsghdr h;
	unsigned char data[64];	/* payload (truncated) */
	uint32_t src_pid, src_groups;
};

static struct {
	uint64_t t0_ms, period_ms, cnt_period;
	int64_t v0, vstep, ppm, mcu0, mcustep;
	int peer;
	const char *dev, *phase;
	unsigned int first;
} cfg = {
	.t0_ms = 30000, .period_ms = 1000, .cnt_period = 52,
	.v0 = 5000000000ll, .vstep = 1000, .ppm = 20,
	.mcu0 = 100000, .mcustep = 1,
	.dev = "/dev/copro_ts", .phase = "common", .first = 22,
};

static int tests, fails, fd = -1;
static int64_t exp_cur, exp_mcu;	/* model of spec 3.2 / 3.3 */
static unsigned int arrived;		/* pulses the model has seen */

/* ------------------------------------------------------------------ TAP */

__attribute__((format(printf, 2, 3)))
static void check(int ok, const char *fmt, ...)
{
	va_list ap;

	tests++;
	if (!ok)
		fails++;
	printf("%sok %d - ", ok ? "" : "not ", tests);
	va_start(ap, fmt);
	vprintf(fmt, ap);
	va_end(ap);
	putchar('\n');
	fflush(stdout);
}

__attribute__((format(printf, 1, 2), noreturn))
static void bail(const char *fmt, ...)
{
	va_list ap;

	printf("Bail out! ");
	va_start(ap, fmt);
	vprintf(fmt, ap);
	va_end(ap);
	putchar('\n');
	fflush(stdout);
	exit(2);
}

static const char *ename(int e)
{
	switch (e) {
	case 0: return "0";
	case EINVAL: return "EINVAL";
	case EFAULT: return "EFAULT";
	case ENOTTY: return "ENOTTY";
	case EMSGSIZE: return "EMSGSIZE";
	case ESPIPE: return "ESPIPE";
	case ENODEV: return "ENODEV";
	case EBADF: return "EBADF";
	case EPROTONOSUPPORT: return "EPROTONOSUPPORT";
	case ENOENT: return "ENOENT";
	default: return "E?";
	}
}

/* result of a call as text: its value, or the errno name */
static const char *res(long r)
{
	static char b[4][32];
	static int i;
	char *s = b[i++ & 3];

	if (r < 0)
		snprintf(s, 32, "-%s", ename(errno));
	else
		snprintf(s, 32, "%ld", r);
	return s;
}

/* --------------------------------------------------------- pulse source */

static uint64_t qns(uint64_t tick)
{
	return tick * 625 / 12;
}

/* "sched" source: absolute schedule and synthetic words (spec 5.2, 5.6) */
static void pulse_get(unsigned int k, struct pulse *p)
{
	uint64_t a;

	p->t_ns = (cfg.t0_ms + (uint64_t)k * cfg.period_ms) * MS;
	p->tick = p->t_ns / cfg.cnt_period;
	p->q = qns(p->tick);
	if (cfg.peer) {
		a = cfg.ppm < 0 ? -cfg.ppm : cfg.ppm;
		a = p->q * a / 1000000;
		p->vts = cfg.v0 + p->q + (cfg.ppm < 0 ? -a : a);
		/* the peer's coproMcuOffset is a setting: the scenario steps it
		 * before every pulse ("tsync set mcu-off"), --mcustep 0 if not */
		p->mcu = cfg.mcu0 + cfg.mcustep * k;
	} else {
		p->vts = p->q + cfg.v0 + cfg.vstep * k;
		p->mcu = cfg.mcu0 + cfg.mcustep * k;
	}
}

/* ---------------------------------------------------------------- clock */

static uint64_t now_qns(void)
{
	uint64_t q = 0;

	if (ioctl(fd, IOC_QNS, &q))
		bail("ioctl 02: %s", strerror(errno));
	return q;
}

static void sleep_ns(uint64_t ns)
{
	struct timespec ts = { ns / 1000000000, ns % 1000000000 };

	while (nanosleep(&ts, &ts) && errno == EINTR)
		;
}

/* sleeps until the AP counter (as qns) has reached q */
static void wait_qns(uint64_t q)
{
	uint64_t n;

	while ((n = now_qns()) < q)
		sleep_ns(q - n);
}

/* the model: message k arrived (spec 3.3) */
static void model_arrive(unsigned int k)
{
	struct pulse p;

	for (; arrived <= k; arrived++) {
		pulse_get(arrived, &p);
		if (exp_cur)
			exp_mcu = p.mcu + exp_cur;
	}
}

/* waits until pulse k has arrived and settled; fails if it is long gone */
static void wait_pulse(unsigned int k, struct pulse *p)
{
	pulse_get(k, p);
	if (now_qns() > p->q + SETTLE_MS * MS)
		bail("pulse %u is in the past (start earlier or raise --t0)", k);
	wait_qns(p->q + SETTLE_MS * MS);
	model_arrive(k);
}

/* -------------------------------------------------------------- netlink */

static int nl_open(uint32_t port)
{
	struct sockaddr_nl a = { .nl_family = AF_NETLINK, .nl_pid = port };
	int s = socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC, NETLINK_TSYNC);

	if (s < 0)
		return -1;
	if (bind(s, (struct sockaddr *)&a, sizeof(a))) {
		close(s);
		return -1;
	}
	return s;
}

/*
 * Sends one request: header with nlmsg_len hdr_len and nlmsg_pid pid, the
 * command, zero padding; send_len bytes go out.
 */
static long nl_send(int s, uint32_t pid, const char *cmd, uint32_t hdr_len,
		    size_t send_len, uint16_t type, uint16_t flags, uint32_t seq)
{
	struct sockaddr_nl a = { .nl_family = AF_NETLINK };
	unsigned char buf[REQ_LEN + 64] = { 0 };
	struct nlmsghdr h = {
		.nlmsg_len = hdr_len, .nlmsg_type = type, .nlmsg_flags = flags,
		.nlmsg_seq = seq, .nlmsg_pid = pid,
	};

	memcpy(buf, &h, sizeof(h));
	memcpy(buf + sizeof(h), cmd, strlen(cmd));
	return sendto(s, buf, send_len, 0, (struct sockaddr *)&a, sizeof(a));
}

static long nl_req(int s, uint32_t pid, const char *cmd)
{
	return nl_send(s, pid, cmd, REQ_LEN, REQ_LEN, 0, 0, 0);
}

/* 1: a datagram arrived within ms; 0: none */
static int nl_recv(int s, int ms, struct rx *r)
{
	struct pollfd p = { .fd = s, .events = POLLIN };
	struct sockaddr_nl a = { 0 };
	socklen_t al = sizeof(a);
	unsigned char buf[256];

	memset(r, 0, sizeof(*r));
	if (poll(&p, 1, ms) <= 0)
		return 0;
	r->len = recvfrom(s, buf, sizeof(buf), 0, (struct sockaddr *)&a, &al);
	if (r->len < 0)
		bail("recvfrom: %s", strerror(errno));
	if (r->len >= (ssize_t)sizeof(r->h)) {
		memcpy(&r->h, buf, sizeof(r->h));
		memcpy(r->data, buf + sizeof(r->h),
		       r->len - sizeof(r->h) > sizeof(r->data) ?
		       sizeof(r->data) : r->len - sizeof(r->h));
	}
	r->src_pid = a.nl_pid;
	r->src_groups = a.nl_groups;
	return 1;
}

/* header of a kernel message, without the payload length */
static int hdr_ok(const struct rx *r)
{
	return r->h.nlmsg_type == NLMSG_DONE && !r->h.nlmsg_flags &&
	       !r->h.nlmsg_seq && !r->h.nlmsg_pid && !r->src_pid &&
	       !r->src_groups;
}

/* expects the text reply want ("" = no reply at all) */
static void expect_reply(int s, const char *name, const char *want)
{
	struct rx r;
	size_t n = strlen(want);

	if (!nl_recv(s, QUIET_MS, &r)) {
		check(!n, "%s: no reply", name);
		return;
	}
	r.data[sizeof(r.data) - 1] = 0;
	check(n && hdr_ok(&r) && r.h.nlmsg_len == 16 + n + 1 &&
	      r.len == (ssize_t)NLMSG_ALIGN(16 + n + 1) &&
	      !memcmp(r.data, want, n + 1),
	      "%s: reply \"%s\" nlmsg_len=%u type=%u flags=%u seq=%u pid=%u dgram=%zd src=%u/%u",
	      name, (char *)r.data, r.h.nlmsg_len, r.h.nlmsg_type,
	      r.h.nlmsg_flags, r.h.nlmsg_seq, r.h.nlmsg_pid, r.len, r.src_pid,
	      r.src_groups);
}

static void expect_none(int s, const char *name)
{
	struct rx r;

	check(!nl_recv(s, QUIET_MS, &r), "%s: no message", name);
}

/*
 * Expects the push of a pair (pulse p, written tick): the four values are
 * printed and compared with the model; then updates the model.
 */
static void expect_push(int s, const char *name, const struct pulse *p,
			uint64_t tick)
{
	int64_t off = (int64_t)(qns(tick) - p->vts);
	uint64_t v[4];
	struct rx r;

	if (!nl_recv(s, QUIET_MS, &r)) {
		check(0, "%s: no push", name);
		return;
	}
	memcpy(v, r.data, sizeof(v));
	check(hdr_ok(&r) && r.h.nlmsg_len == 48 && r.len == 48 &&
	      (int64_t)v[0] == off && v[1] == p->vts && v[2] == qns(tick) &&
	      (int64_t)v[3] == exp_mcu,
	      "%s: push copro_offset=%" PRId64 " vts=%" PRIu64 " box_qts=%" PRIu64
	      " mcu_offset=%" PRId64 " nlmsg_len=%u type=%u flags=%u seq=%u pid=%u dgram=%zd src=%u/%u",
	      name, (int64_t)v[0], v[1], v[2], (int64_t)v[3], r.h.nlmsg_len,
	      r.h.nlmsg_type, r.h.nlmsg_flags, r.h.nlmsg_seq, r.h.nlmsg_pid,
	      r.len, r.src_pid, r.src_groups);
	exp_cur = off;
}

/* ------------------------------------------------------------- the device */

static long wr_tick(uint64_t tick)
{
	return write(fd, &tick, sizeof(tick));
}

static void check_write(const char *name, uint64_t tick)
{
	long r = wr_tick(tick);

	check(r == 0, "%s: write 8 bytes = %s", name, res(r));
}

static void check_offset(const char *name)
{
	int64_t off = 0x5a5a5a5a5a5a5a5all;
	long r = ioctl(fd, IOC_OFFSET, &off);

	check(r == 0 && off == exp_cur, "%s: ioctl 01 = %s offset=%" PRId64,
	      name, res(r), off);
}

static void test_device(void)
{
	static unsigned char zero[4100];
	struct pollfd p = { .events = POLLIN | POLLOUT };
	void *volatile badp = (void *)1;	/* not for the compiler to see */
	uint64_t q0, q1, q2;
	unsigned char *pg;
	char b[8];
	long r;
	void *m;
	int f2;

	check_offset("dev.initial");
	q0 = now_qns();
	q1 = now_qns();
	sleep_ns(10 * MS);
	q2 = now_qns();
	check(q1 >= q0 && q2 > q1, "dev.ioctl02: monotonic");
	check(q2 - q1 >= 10 * MS && q2 - q1 < 40 * MS,
	      "dev.ioctl02: 10 ms sleep measures 10..40 ms");
	r = ioctl(fd, IOC_OFFSET, badp);
	check(r < 0 && errno == EFAULT, "dev.ioctl01 bad pointer = %s", res(r));
	r = ioctl(fd, IOC_QNS, badp);
	check(r < 0 && errno == EFAULT, "dev.ioctl02 bad pointer = %s", res(r));
	r = ioctl(fd, IOC_CLEAR, badp);
	check(r == 0, "dev.ioctl03 (argument ignored) = %s", res(r));
	r = ioctl(fd, 0x40016d04u, &q0);
	check(r < 0 && errno == EINVAL, "dev.ioctl 0x40016d04 = %s", res(r));
	r = ioctl(fd, 0x80016d01u, &q0);
	check(r < 0 && errno == EINVAL, "dev.ioctl 0x80016d01 = %s", res(r));
	r = ioctl(fd, 0x40086d01u, &q0);
	check(r < 0 && errno == EINVAL, "dev.ioctl 0x40086d01 = %s", res(r));
	r = ioctl(fd, 0x5401u, &q0);
	check(r < 0 && errno == EINVAL, "dev.ioctl TCGETS = %s", res(r));
	r = read(fd, b, sizeof(b));
	check(r < 0 && errno == EINVAL, "dev.read = %s", res(r));
	r = lseek(fd, 0, SEEK_SET);
	check(r < 0 && errno == ESPIPE, "dev.lseek = %s", res(r));
	m = mmap(NULL, 4096, PROT_READ, MAP_SHARED, fd, 0);
	check(m == MAP_FAILED && errno == ENODEV, "dev.mmap = %s",
	      res(m == MAP_FAILED ? -1 : 0));
	p.fd = fd;
	r = poll(&p, 1, 0);
	check(r == 1 && p.revents == (POLLIN | POLLOUT),
	      "dev.poll = %s revents=0x%x", res(r), (unsigned int)p.revents);

	/* all ticks 0: nothing can pair with them */
	r = write(fd, zero, 0);
	check(r == 0, "dev.write 0 bytes = %s", res(r));
	r = write(fd, zero, 4);
	check(r == 0, "dev.write 4 bytes = %s", res(r));
	r = write(fd, zero, 8);
	check(r == 0, "dev.write 8 bytes = %s", res(r));
	r = write(fd, zero, 16);
	check(r == 0, "dev.write 16 bytes = %s", res(r));
	r = write(fd, zero, 4096);
	check(r == 0, "dev.write 4096 bytes = %s", res(r));
	r = write(fd, zero, 4097);
	check(r < 0 && errno == EMSGSIZE, "dev.write 4097 bytes = %s", res(r));
	r = write(fd, badp, 8);
	check(r < 0 && errno == EINVAL, "dev.write bad pointer = %s", res(r));
	pg = mmap(NULL, 8192, PROT_READ | PROT_WRITE,
		  MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (pg == MAP_FAILED || mprotect(pg + 4096, 4096, PROT_NONE))
		bail("mmap: %s", strerror(errno));
	r = write(fd, pg + 4096 - 8, 16);
	check(r < 0 && errno == EINVAL,
	      "dev.write 16 bytes, last 8 unreadable = %s", res(r));
	r = write(fd, pg + 4096 - 4, 8);
	check(r < 0 && errno == EINVAL,
	      "dev.write 8 bytes, last 4 unreadable = %s", res(r));
	munmap(pg, 8192);

	f2 = open(cfg.dev, O_RDWR | O_CLOEXEC);
	check(f2 >= 0, "dev.second open = %s", res(f2 < 0 ? -1 : 0));
	if (f2 >= 0) {
		r = write(f2, zero, 8);
		check(r == 0, "dev.write on the second open = %s", res(r));
		close(f2);
	}
	check_offset("dev.after the probes");
}

static void test_socket(int s, uint32_t me)
{
	struct sockaddr_nl a = { .nl_family = AF_NETLINK };
	socklen_t al = sizeof(a);
	int s2;

	nl_send(s, me, "Register callback", 16 + 16, 16 + 16, 0, 0, 0);
	expect_reply(s, "nl.register, payload 16", "");
	nl_send(s, me, "UNREGISTER", 16 + 10, 16 + 10, 0, 0, 0);
	expect_reply(s, "nl.unregister, payload 10", "");
	nl_req(s, me, "UNREGISTER");
	expect_reply(s, "nl.unregister, not registered", "REGISTER_NACK");
	nl_send(s, me, "Register callback", 16 + 17, 16 + 17, 0, 0, 0);
	expect_reply(s, "nl.register, payload 17", "REGISTER_ACK");
	nl_req(s, me, "Register callback");
	expect_reply(s, "nl.register again", "REGISTER_ACK");
	nl_req(s, me, "UNREGISTER");
	expect_reply(s, "nl.unregister", "REGISTER_ACK");
	nl_req(s, me, "UNREGISTER");
	expect_reply(s, "nl.unregister again", "REGISTER_NACK");
	nl_req(s, me, "Register callbackXYZ");
	expect_reply(s, "nl.register, longer command", "REGISTER_ACK");
	nl_req(s, me, "UNREGISTERXYZ");
	expect_reply(s, "nl.unregister, longer command", "REGISTER_ACK");
	nl_req(s, me, "register callback");
	expect_reply(s, "nl.lower case", "UNKNOWN_MSG");
	nl_req(s, me, "HELLO");
	expect_reply(s, "nl.unknown command", "UNKNOWN_MSG");
	nl_req(s, me, "");
	expect_reply(s, "nl.empty command", "UNKNOWN_MSG");
	nl_send(s, me, "Register callback", REQ_LEN, REQ_LEN, 0x10,
		NLM_F_REQUEST | NLM_F_ACK, 7);
	expect_reply(s, "nl.register, type 16 flags REQUEST|ACK seq 7",
		     "REGISTER_ACK");
	expect_none(s, "nl.no netlink ack after it");
	nl_req(s, me, "UNREGISTER");
	expect_reply(s, "nl.unregister (clean up)", "REGISTER_ACK");

	/* the reply goes to nlmsg_pid, not to the sending socket */
	s2 = nl_open(0);
	if (s2 < 0 || getsockname(s2, (struct sockaddr *)&a, &al))
		bail("second socket: %s", strerror(errno));
	check(a.nl_pid != me, "nl.second socket has another port");
	nl_req(s2, me, "HELLO");
	expect_reply(s, "nl.request from another socket, reply on nlmsg_pid",
		     "UNKNOWN_MSG");
	expect_none(s2, "nl.the sending socket");
	close(s2);
}

/* S11 helper: a second registered process; reports through the pipe */
static pid_t listener(int wfd)
{
	pid_t c = fork();
	struct rx r;
	char line[160];
	uint64_t v[4];
	int s;

	if (c)
		return c;
	s = nl_open(getpid());
	if (s < 0)
		_exit(3);
	nl_req(s, getpid(), "Register callback");
	if (!nl_recv(s, 2000, &r) || memcmp(r.data, "REGISTER_ACK", 13))
		_exit(4);
	if (write(wfd, "R", 1) != 1)
		_exit(5);
	if (!nl_recv(s, 5000, &r))
		_exit(6);
	memcpy(v, r.data, sizeof(v));
	snprintf(line, sizeof(line),
		 "copro_offset=%" PRId64 " vts=%" PRIu64 " box_qts=%" PRIu64
		 " mcu_offset=%" PRId64 " nlmsg_len=%u dgram=%zd",
		 (int64_t)v[0], v[1], v[2], (int64_t)v[3], r.h.nlmsg_len, r.len);
	if (write(wfd, line, strlen(line) + 1) < 0)
		_exit(7);
	_exit(0);
}

static void test_pulses(int s, uint32_t me)
{
	struct sockaddr_nl a = { .nl_family = AF_NETLINK };
	socklen_t al = sizeof(a);
	struct pulse p, p7, old;
	char line[160], want[160];
	int pfd[2], st, s3;
	pid_t c;
	long r;

	nl_req(s, me, "Register callback");
	expect_reply(s, "nl.register for the pulses", "REGISTER_ACK");

	/* S1: the first message after load never pairs */
	wait_pulse(0, &p);
	check_write("k00 first pulse", p.tick);
	expect_none(s, "k00");
	check_offset("k00");

	/* S2: plain pulses; the first push has mcu_offset 0 */
	wait_pulse(1, &p);
	check_write("k01", p.tick);
	expect_push(s, "k01", &p, p.tick);
	check_offset("k01");
	wait_pulse(2, &p);
	check_write("k02", p.tick);
	expect_push(s, "k02", &p, p.tick);
	check_offset("k02");

	/* S4: a pulse without a write */
	wait_pulse(3, &p);
	expect_none(s, "k03 pulse without write");
	check_offset("k03");

	/* S6: tick off by +10 ms pairs, by +20 ms does not */
	wait_pulse(4, &p);
	check_write("k04 tick +10 ms", p.tick + 192000);
	expect_push(s, "k04", &p, p.tick + 192000);
	check_offset("k04");
	wait_pulse(5, &p);
	check_write("k05 tick +20 ms", p.tick + 384000);
	expect_none(s, "k05");
	check_offset("k05");

	/* S7: the same tick twice */
	wait_pulse(6, &p);
	check_write("k06", p.tick);
	expect_push(s, "k06", &p, p.tick);
	check_write("k06 same tick again", p.tick);
	expect_none(s, "k06 second write");
	check_offset("k06");

	/* S9: clearing the tick keeps the offset; the next pulse pairs */
	wait_pulse(7, &p7);
	r = ioctl(fd, IOC_CLEAR, 0);
	check(r == 0, "k07: ioctl 03 = %s", res(r));
	check_offset("k07 after ioctl 03");
	check_write("k07", p7.tick);
	expect_push(s, "k07", &p7, p7.tick);
	check_offset("k07");

	/* the tick of an older pulse pairs again and moves the offset back */
	wait_pulse(8, &p);
	check_write("k08", p.tick);
	expect_push(s, "k08", &p, p.tick);
	check_offset("k08");
	check_write("k08 tick of pulse 7", p7.tick);
	expect_push(s, "k08 pulse 7 again", &p7, p7.tick);
	check_offset("k08 pulse 7 again");

	/* S8: tick written 30 ms before its message arrives */
	pulse_get(9, &p);
	wait_qns(p.q - 30 * MS);
	check_write("k09 30 ms before the pulse", p.tick);
	{
		struct rx rx;

		check(!nl_recv(s, 15, &rx), "k09: no message before the pulse");
	}
	wait_pulse(9, &p);
	expect_push(s, "k09 after the pulse", &p, p.tick);
	check_offset("k09");

	/* S6: tick off by -14 ms pairs, by -16 ms does not */
	wait_pulse(10, &p);
	check_write("k10 tick -14 ms", p.tick - 268800);
	expect_push(s, "k10", &p, p.tick - 268800);
	check_offset("k10");
	wait_pulse(11, &p);
	check_write("k11 tick -16 ms", p.tick - 307200);
	expect_none(s, "k11");
	check_offset("k11");

	/* S15: only the last three messages are kept */
	wait_pulse(12, &old);
	wait_pulse(15, &p);
	check_write("k15 tick of pulse 12", old.tick);
	expect_none(s, "k15 pulse 12 is forgotten");
	check_offset("k15");

	/* S5: a tick without a message, then a normal pulse */
	wait_pulse(16, &p);
	wait_qns(p.q + 500 * MS);
	check_write("k16 tick 500 ms after the pulse",
		    p.tick + 500 * MS / cfg.cnt_period);
	expect_none(s, "k16");
	wait_pulse(17, &p);
	check_write("k17", p.tick);
	expect_push(s, "k17", &p, p.tick);
	check_offset("k17");

	/* S11: two registered processes and a socket that is not registered */
	s3 = nl_open(0);
	if (s3 < 0 || getsockname(s3, (struct sockaddr *)&a, &al) || pipe(pfd))
		bail("S11 setup: %s", strerror(errno));
	c = listener(pfd[1]);
	close(pfd[1]);
	check(c > 0 && read(pfd[0], line, 1) == 1 && line[0] == 'R',
	      "k18: second process registered");
	wait_pulse(18, &p);
	snprintf(want, sizeof(want),
		 "copro_offset=%" PRId64 " vts=%" PRIu64 " box_qts=%" PRIu64
		 " mcu_offset=%" PRId64 " nlmsg_len=48 dgram=48",
		 (int64_t)(p.q - p.vts), p.vts, p.q, exp_mcu);
	check_write("k18", p.tick);
	expect_push(s, "k18", &p, p.tick);
	memset(line, 0, sizeof(line));
	r = read(pfd[0], line, sizeof(line) - 1);
	check(r > 0 && !strcmp(line, want), "k18 second process: push %s", line);
	expect_none(s3, "k18 unregistered socket");
	st = -1;
	waitpid(c, &st, 0);
	check(WIFEXITED(st) && !WEXITSTATUS(st), "k18: second process exited");
	close(pfd[0]);
	close(s3);
	wait_pulse(19, &p);
	check_write("k19 after the second process is gone", p.tick);
	expect_push(s, "k19", &p, p.tick);
	expect_none(s, "k19 exactly one push");
	check_offset("k19");

	/* unregistered: the pair is still made, but not pushed */
	nl_req(s, me, "UNREGISTER");
	expect_reply(s, "k20 unregister", "REGISTER_ACK");
	wait_pulse(20, &p);
	check_write("k20 unregistered", p.tick);
	expect_none(s, "k20");
	exp_cur = (int64_t)(p.q - p.vts);
	check_offset("k20 offset moved anyway");
	nl_req(s, me, "Register callback");
	expect_reply(s, "k21 register", "REGISTER_ACK");
	expect_none(s, "k21 no push at registration");
	wait_pulse(21, &p);
	check_write("k21", p.tick);
	expect_push(s, "k21", &p, p.tick);
	check_offset("k21");
	nl_req(s, me, "UNREGISTER");
	expect_reply(s, "nl.unregister at the end", "REGISTER_ACK");
}

/* S17, psl_time_sync only: input the stock module must not be given */
static void test_own(int s, uint32_t me)
{
	struct pulse p;
	int i, j, st, bad = 0;
	pid_t c[4];

	nl_send(s, me, "Register callback", REQ_LEN, 16 + 24, 0, 0, 0);
	expect_reply(s, "own.nlmsg_len beyond the datagram", "");
	nl_send(s, me, "Register callback", 8, REQ_LEN, 0, 0, 0);
	expect_reply(s, "own.nlmsg_len 8", "");
	nl_send(s, me, "Register callback", 0xffffffffu, REQ_LEN, 0, 0, 0);
	expect_reply(s, "own.nlmsg_len 0xffffffff", "");
	nl_send(s, me, "Register callback", REQ_LEN, REQ_LEN + 32, 0, 0, 0);
	expect_reply(s, "own.datagram longer than nlmsg_len", "REGISTER_ACK");

	for (i = 0; i < 4; i++) {
		c[i] = fork();
		if (!c[i]) {
			for (j = 0; j < 500; j++)
				if (wr_tick(j & 1 ? 0 : 1000) ||
				    (j % 50 == 0 && ioctl(fd, IOC_CLEAR, 0)))
					_exit(1);
			_exit(0);
		}
	}
	for (i = 0; i < 4; i++) {
		st = -1;
		waitpid(c[i], &st, 0);
		bad |= !WIFEXITED(st) || WEXITSTATUS(st);
	}
	check(!bad, "own.4 processes x 500 writes and clears");
	expect_none(s, "own.no push from them");
	wait_pulse(cfg.first, &p);
	check_write("own.pulse", p.tick);
	expect_push(s, "own.pulse", &p, p.tick);
	check_offset("own.pulse");
	nl_req(s, me, "UNREGISTER");
	expect_reply(s, "own.unregister", "REGISTER_ACK");
}

/* psl_time_sync only: after a driver was unbound and bound again */
static void test_rebind(int s, uint32_t me)
{
	struct pulse p;

	check_offset("rebind.offset kept");
	nl_req(s, me, "Register callback");
	expect_reply(s, "rebind.register", "REGISTER_ACK");
	wait_pulse(cfg.first, &p);
	check_write("rebind.pulse a", p.tick);
	expect_push(s, "rebind.pulse a", &p, p.tick);
	wait_pulse(cfg.first + 1, &p);
	check_write("rebind.pulse b", p.tick);
	expect_push(s, "rebind.pulse b", &p, p.tick);
	check_offset("rebind.pulse b");
	nl_req(s, me, "UNREGISTER");
	expect_reply(s, "rebind.unregister", "REGISTER_ACK");
}

/* -------------------------------------------------------------------- main */

static int64_t num(const char *s)
{
	char *e;
	long long v = strtoll(s, &e, 0);

	if (!*s || *e) {
		fprintf(stderr, "tsync-abi: bad number %s\n", s);
		exit(2);
	}
	return v;
}

int main(int argc, char **argv)
{
	static const char usage[] =
		"usage: tsync-abi [--phase common|own|rebind] [--first K]\n"
		"  [--t0 MS] [--period MS] [--cnt-period NS] [--dev PATH]\n"
		"  [--vclock raw|peer] [--v0 NS] [--vstep NS] [--ppm N]\n"
		"  [--mcu0 NS] [--mcustep NS]\n";
	uint32_t me = getpid();
	int i, s;

	for (i = 1; i < argc; i++) {
		const char *o = argv[i], *v = i + 1 < argc ? argv[i + 1] : NULL;

		if (!v) {
			fputs(usage, stderr);
			return 2;
		}
		i++;
		if (!strcmp(o, "--phase"))
			cfg.phase = v;
		else if (!strcmp(o, "--dev"))
			cfg.dev = v;
		else if (!strcmp(o, "--vclock"))
			cfg.peer = !strcmp(v, "peer");
		else if (!strcmp(o, "--first"))
			cfg.first = num(v);
		else if (!strcmp(o, "--t0"))
			cfg.t0_ms = num(v);
		else if (!strcmp(o, "--period"))
			cfg.period_ms = num(v);
		else if (!strcmp(o, "--cnt-period"))
			cfg.cnt_period = num(v);
		else if (!strcmp(o, "--v0"))
			cfg.v0 = num(v);
		else if (!strcmp(o, "--vstep"))
			cfg.vstep = num(v);
		else if (!strcmp(o, "--ppm"))
			cfg.ppm = num(v);
		else if (!strcmp(o, "--mcu0"))
			cfg.mcu0 = num(v);
		else if (!strcmp(o, "--mcustep"))
			cfg.mcustep = num(v);
		else {
			fputs(usage, stderr);
			return 2;
		}
	}
	if (!cfg.cnt_period || !cfg.period_ms) {
		fputs(usage, stderr);
		return 2;
	}

	printf("TAP version 13\n");
	printf("# tsync-abi phase=%s source=sched t0=%" PRIu64 "ms period=%" PRIu64
	       "ms cnt-period=%" PRIu64 "ns vclock=%s\n", cfg.phase, cfg.t0_ms,
	       cfg.period_ms, cfg.cnt_period, cfg.peer ? "peer" : "raw");
	fd = open(cfg.dev, O_RDWR | O_CLOEXEC);
	check(fd >= 0, "open %s O_RDWR = %s", cfg.dev, res(fd < 0 ? -1 : 0));
	s = nl_open(me);
	check(s >= 0, "netlink socket protocol %d, bound to getpid() = %s",
	      NETLINK_TSYNC, res(s < 0 ? -1 : 0));
	if (fd < 0 || s < 0)
		bail("no time sync ABI");

	if (!strcmp(cfg.phase, "common")) {
		test_device();
		test_socket(s, me);
		test_pulses(s, me);
	} else {
		/* the model continues from the kernel's state */
		if (ioctl(fd, IOC_OFFSET, &exp_cur))
			bail("ioctl 01: %s", strerror(errno));
		arrived = cfg.first;
		if (!strcmp(cfg.phase, "own"))
			test_own(s, me);
		else if (!strcmp(cfg.phase, "rebind"))
			test_rebind(s, me);
		else
			bail("unknown phase %s", cfg.phase);
	}
	printf("1..%d\n# %s: %d checks, %d failed\n", tests, cfg.phase, tests,
	       fails);
	return fails ? 1 : 0;
}
