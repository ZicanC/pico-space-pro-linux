// SPDX-License-Identifier: MIT
/*
 * knob_test - checks the difftest step-15 AP-side knobs on whichever copro
 * stack is loaded (stock: psl_copro_testctl.ko + stock copro_litequeue;
 * psl: psl_vivian_testctl.ko + psl_litequeue), through the SAME paths:
 *
 *   /sys/kernel/debug/psl_copro_testctl/stall   1 / 0
 *   /sys/kernel/debug/copro_litequeue/state     offline / online
 *
 * and their effect on the /dev/lq state page (+4 online, +8 pcie_stall)
 * and on ioctl gating (-EBUSY while stalled). Prints "ok"/"not ok" lines
 * and "KNOB-TEST: PASS|FAIL".
 *
 *   knob_test [wait_s]   wait_s: how long /dev/lq may take to (re)appear
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define STALL	"/sys/kernel/debug/psl_copro_testctl/stall"
#define LQSTATE	"/sys/kernel/debug/copro_litequeue/state"

static int npass, nfail, ntest;
static volatile uint32_t *st;

static void check(int cond, const char *fmt, ...)
{
	va_list ap;

	ntest++;
	printf("%s %d - ", cond ? "ok" : "not ok", ntest);
	va_start(ap, fmt);
	vprintf(fmt, ap);
	va_end(ap);
	printf("\n");
	fflush(stdout);
	cond ? npass++ : nfail++;
}

static double now(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec + ts.tv_nsec / 1e9;
}

static int wr(const char *path, const char *s)
{
	int fd = open(path, O_WRONLY), r;

	if (fd < 0)
		return -errno;
	r = write(fd, s, strlen(s)) < 0 ? -errno : 0;
	close(fd);
	return r;
}

static void rd(const char *path, char *b, size_t n)
{
	int fd = open(path, O_RDONLY);
	ssize_t r = fd < 0 ? -1 : read(fd, b, n - 1);

	b[r > 0 ? r : 0] = 0;
	if (fd >= 0)
		close(fd);
	b[strcspn(b, "\n")] = 0;
}

static int present(void)
{
	struct stat s;

	return stat("/dev/lq", &s) == 0;
}

static int until(int (*f)(void), int want, double tmo)
{
	double t0 = now();
	struct timespec ts = { 0, 50000000 };

	while (f() != want) {
		if (now() - t0 > tmo)
			return 0;
		nanosleep(&ts, NULL);
	}
	return 1;
}

static int w1(void) { return st[1]; }
static int w2(void) { return st[2]; }

static long lq_open(int fd, const char *name, int *err)
{
	struct { char name[32]; uint32_t e_sz, e_cnt; uint64_t addr; } in;
	long r;

	memset(&in, 0, sizeof(in));
	snprintf(in.name, sizeof(in.name), "%s", name);
	errno = 0;
	r = ioctl(fd, 0x6c02, &in);
	*err = r < 0 ? errno : 0;
	return r;
}

int main(int argc, char **argv)
{
	double wait_s = argc > 1 ? atof(argv[1]) : 150, t0;
	char b[64];
	int fd, err, r;
	long ret;

	setvbuf(stdout, NULL, _IOLBF, 0);
	t0 = now();
	check(until(present, 1, wait_s), "/dev/lq present (%.1f s)", now() - t0);
	fd = open("/dev/lq", O_RDWR);
	check(fd >= 0, "open /dev/lq");
	if (fd < 0)
		goto out;
	st = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0x12345000);
	check(st != MAP_FAILED, "map state page");
	if (st == MAP_FAILED)
		goto out;
	check(st[1] == 1 && st[2] == 0, "state online=1 stall=0 (%u %u)", st[1], st[2]);

	r = wr(STALL, "1");
	check(r == 0 && until(w2, 1, 5), "stall 1 -> +8 = 1 (r %d)", r);
	rd(STALL, b, sizeof(b));
	check(!strcmp(b, "1"), "stall reads 1 (%s)", b);
	ret = lq_open(fd, "TestQueue", &err);
	check(ret == -1 && err == EBUSY, "stalled: ioctl -> EBUSY (ret %ld errno %d)", ret, err);
	r = wr(STALL, "0");
	check(r == 0 && until(w2, 0, 5), "stall 0 -> +8 = 0 (r %d)", r);
	rd(STALL, b, sizeof(b));
	check(!strcmp(b, "0"), "stall reads 0 (%s)", b);
	ret = lq_open(fd, "TestQueue", &err);
	check(err != EBUSY, "unstalled: ioctl not EBUSY (ret %ld errno %d; queue present = %s)",
	      ret, err, ret >= 0 ? "yes" : "no");

	rd(LQSTATE, b, sizeof(b));
	check(!strcmp(b, "online"), "LQ state reads online (%s)", b);
	r = wr(LQSTATE, "offline");
	check(r == 0 && until(w1, 0, 15), "LQ offline -> +4 = 0 (r %d)", r);
	check(until(present, 0, 10), "/dev/lq gone");
	rd(LQSTATE, b, sizeof(b));
	check(!strcmp(b, "offline"), "LQ state reads offline (%s)", b);
	ret = lq_open(fd, "TestQueue", &err);
	check(ret == -1 && err == EPERM, "offline: old fd ioctl -> -1 EPERM (errno %d)", err);
	t0 = now();
	r = wr(LQSTATE, "online");
	check(r == 0 && until(w1, 1, wait_s), "LQ online -> +4 = 1 (r %d, %.1f s)", r, now() - t0);
	check(until(present, 1, 10), "/dev/lq back");
	check(st[0] == 0 && st[2] == 0 && st[3] == 0, "state {0,1,0,0} (%u,%u,%u,%u)",
	      st[0], st[1], st[2], st[3]);
out:
	printf("KNOB-TEST: %s passed=%d failed=%d\n", nfail || !npass ? "FAIL" : "PASS",
	       npass, nfail);
	return nfail ? 1 : 0;
}
