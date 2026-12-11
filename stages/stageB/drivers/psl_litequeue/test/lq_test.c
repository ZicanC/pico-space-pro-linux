// SPDX-License-Identifier: MIT
/*
 * lq_test - user-space unit test of psl_litequeue (/dev/lq ABI).
 *
 * Runs in a QEMU guest (static aarch64 binary, initramfs payload) with
 * psl_litequeue.ko loaded with test_hooks=1 on top of the B1/B2 stubs and
 * the mock psl_liteipc (drivers/psl_litequeue/test/mock_liteipc). The
 * expected values are the ABI of docs/p0-dep-literpc-litequeue.md (C)
 * LiteQueue 1-10 and docs/driver-plan.md 7.1.
 *
 *   lq_test basic [strict]       full test: ioctl, mmap, state page, stall,
 *                                debugfs offline/online, PCI remove/rescan;
 *                                strict: no AP mapping across the PCI removal
 *   lq_test noap ATTEMPTS RESULT online without AP instance; checks the
 *                                attempt count and result of the command
 *
 * Output: "ok N - text" / "not ok N - text" lines, then
 * "LQ-TEST: PASS|FAIL passed=P failed=F".
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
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

#define DBG		"/sys/kernel/debug/psl_litequeue/"
#define DBG_LINK	"/sys/kernel/debug/copro_litequeue/state"
#define STALL		"/sys/kernel/debug/psl_copro_testctl/stall"
#define MOCKP		"/sys/module/psl_liteipc/parameters/"
#define FAKE_VA		0x213c00000ULL
#define STATE_OFF	0x12345000UL
#define ENTRY		48

struct lq_info {
	char name[32];
	uint32_t e_sz;
	uint32_t e_cnt;
	uint64_t addr;
};

enum { LQ_CREATE = 0x6c01, LQ_OPEN, LQ_DESTROY, LQ_CLOSE, LQ_WAKEUP };

static int npass, nfail, ntest;
static char bdf[260];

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
	if (cond)
		npass++;
	else
		nfail++;
}

static double now(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec + ts.tv_nsec / 1e9;
}

static void msleep(int ms)
{
	struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };

	nanosleep(&ts, NULL);
}

static int write_file(const char *path, const char *s)
{
	int fd = open(path, O_WRONLY);
	ssize_t r;

	if (fd < 0)
		return -errno;
	r = write(fd, s, strlen(s));
	r = r < 0 ? -errno : 0;
	close(fd);
	return (int)r;
}

static int read_file(const char *path, char *buf, size_t len)
{
	int fd = open(path, O_RDONLY);
	ssize_t r;

	if (fd < 0)
		return -errno;
	r = read(fd, buf, len - 1);
	close(fd);
	if (r < 0)
		return -errno;
	buf[r] = 0;
	return (int)r;
}

/* value of "key=" in debugfs psl_litequeue/info */
static int info_get(const char *key, char *out, size_t len)
{
	char buf[1024], *p, *e;
	size_t kl = strlen(key);

	if (read_file(DBG "info", buf, sizeof(buf)) < 0)
		return -1;
	for (p = buf; p && *p; p = e ? e + 1 : NULL) {
		e = strchr(p, '\n');
		if (e)
			*e = 0;
		if (!strncmp(p, key, kl) && p[kl] == '=') {
			snprintf(out, len, "%s", p + kl + 1);
			return 0;
		}
	}
	return -1;
}

static long long info_num(const char *key)
{
	char v[64];

	if (info_get(key, v, sizeof(v)))
		return -999999;
	return strtoll(v, NULL, 0);
}

static int pwrite_file(const char *path, const void *buf, size_t len, off_t off)
{
	int fd = open(path, O_RDWR);
	ssize_t r;

	if (fd < 0)
		return -errno;
	r = pwrite(fd, buf, len, off);
	r = r == (ssize_t)len ? 0 : (r < 0 ? -errno : -EIO);
	close(fd);
	return (int)r;
}

static int pread_file(const char *path, void *buf, size_t len, off_t off)
{
	int fd = open(path, O_RDONLY);
	ssize_t r;

	if (fd < 0)
		return -errno;
	r = pread(fd, buf, len, off);
	r = r == (ssize_t)len ? 0 : (r < 0 ? -errno : -EIO);
	close(fd);
	return (int)r;
}

static void put_entry(const char *path, int idx, const char *name, size_t nlen,
		      uint32_t e_sz, uint32_t e_cnt, uint64_t addr)
{
	unsigned char e[ENTRY] = { 0 };

	memcpy(e, name, nlen > 32 ? 32 : nlen);
	memcpy(e + 32, &e_sz, 4);
	memcpy(e + 36, &e_cnt, 4);
	memcpy(e + 40, &addr, 8);
	if (pwrite_file(path, e, sizeof(e), (off_t)idx * ENTRY))
		check(0, "write table entry %d of %s", idx, path);
}

/* queue buffer: wr_idx at +0, elements from +0x40 with byte pattern */
static void put_queue(const char *path, off_t off, uint32_t wr, uint32_t bytes,
		      unsigned char seed)
{
	unsigned char *b = calloc(1, 0x40 + bytes);
	uint32_t i;

	memcpy(b, &wr, 4);
	for (i = 0; i < bytes; i++)
		b[0x40 + i] = (unsigned char)(seed + i * 7);
	if (pwrite_file(path, b, 0x40 + bytes, off))
		check(0, "write queue at %s+0x%lx", path, (long)off);
	free(b);
}

static int queue_ok(const unsigned char *m, uint32_t wr, uint32_t bytes,
		    unsigned char seed)
{
	uint32_t i, w;

	memcpy(&w, m, 4);
	if (w != wr)
		return 0;
	for (i = 0; i < bytes; i++)
		if (m[0x40 + i] != (unsigned char)(seed + i * 7))
			return 0;
	return 1;
}

static long lq_ioctl(int fd, unsigned long cmd, struct lq_info *in, int *err)
{
	long r;

	errno = 0;
	r = ioctl(fd, cmd, in);
	*err = r < 0 ? errno : 0;
	return r;
}

static long lq_cmd(int fd, unsigned long cmd, const char *name, struct lq_info *out,
		   int *err)
{
	struct lq_info in;

	memset(&in, 0, sizeof(in));
	snprintf(in.name, sizeof(in.name), "%s", name);
	if (!out)
		out = &in;
	else
		*out = in;
	return lq_ioctl(fd, cmd, out, err);
}

static void *map(int fd, size_t len, unsigned long off, int *err)
{
	void *p;

	errno = 0;
	p = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_SHARED, fd, (off_t)off);
	*err = p == MAP_FAILED ? errno : 0;
	return p;
}

static int wait_for(int (*cond)(void), double timeout_s)
{
	double t0 = now();

	while (!cond()) {
		if (now() - t0 > timeout_s)
			return 0;
		msleep(50);
	}
	return 1;
}

static int dev_lq_present(void)
{
	struct stat st;

	return stat("/dev/lq", &st) == 0;
}

static int dev_lq_absent(void)
{
	return !dev_lq_present();
}

static volatile uint32_t *g_state;

static int state_online(void)
{
	return g_state[1] == 1;
}

static int info_online(void)
{
	return info_num("online") == 1;
}

static void find_bdf(void)
{
	DIR *d = opendir("/sys/bus/pci/devices");
	struct dirent *de;
	char p[320], v[32], dv[32];

	bdf[0] = 0;
	if (!d)
		return;
	while ((de = readdir(d))) {
		if (de->d_name[0] == '.')
			continue;
		snprintf(p, sizeof(p), "/sys/bus/pci/devices/%.255s/vendor", de->d_name);
		if (read_file(p, v, sizeof(v)) < 0)
			continue;
		snprintf(p, sizeof(p), "/sys/bus/pci/devices/%.255s/device", de->d_name);
		if (read_file(p, dv, sizeof(dv)) < 0)
			continue;
		if (!strncmp(v, "0x1e93", 6) && !strncmp(dv, "0x100b", 6)) {
			snprintf(bdf, sizeof(bdf), "%.255s", de->d_name);
			break;
		}
	}
	closedir(d);
}

static void mock_req(unsigned long w[7], int *n, unsigned long *nsends)
{
	char buf[256], *p = buf;
	int i;

	*n = 0;
	*nsends = 0;
	if (read_file(MOCKP "nsends", buf, sizeof(buf)) > 0)
		*nsends = strtoul(buf, NULL, 0);
	if (read_file(MOCKP "last_req", buf, sizeof(buf)) <= 0)
		return;
	for (i = 0; i < 7 && *p; i++) {
		w[i] = strtoul(p, &p, 0);
		(*n)++;
		if (*p == ',')
			p++;
		else
			break;
	}
}

static uint64_t g_dma;

static void populate_ap(void)
{
	const char *t = DBG "test_ap";

	put_entry(t, 0, "ApQueue", 7, 0x100, 16, g_dma + 0x10000);
	put_queue(t, 0x10000, 5, 0x100 * 16, 0x31);
	put_entry(t, 1, "Dup", 3, 0x40, 8, g_dma + 0x20000);
	put_entry(t, 3, "ApOut", 5, 0x40, 8, g_dma + 0x1000000);
	put_entry(t, 4, "ApEnd", 5, 0x1000, 15, g_dma + 0xff0000);
	put_queue(t, 0xff0000, 9, 0x1000 * 15, 0x55);
	put_entry(t, 5, "ApLow", 5, 0x40, 8, g_dma - 0x1000);
	put_entry(t, 6, "ApUnal", 6, 0x40, 8, g_dma + 0x30010);
	put_queue(t, 0x30010, 2, 0x40 * 8, 0x77);
}

static void populate_copro(void)
{
	const char *t = DBG "test_copro";

	put_entry(t, 0, "TestQueue", 9, 0x40, 8, FAKE_VA + 0x2000);
	put_queue(t, 0x2000, 3, 0x40 * 8, 0x11);
	put_entry(t, 1, "OddQueue", 8, 12, 10, FAKE_VA + 0x4000);
	put_entry(t, 2, "Dup", 3, 0x40, 4, FAKE_VA + 0x5000);
	put_entry(t, 3, "BadAddr", 7, 8, 8, 0x12345000ULL);
	put_entry(t, 4, "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", 32, 8, 8, FAKE_VA + 0x6000);
	put_entry(t, 5, "BigQueue", 8, 0x1000, 0x40, FAKE_VA + 0x8000);
}

static int all_zero(const char *path, off_t off, size_t len)
{
	unsigned char b[ENTRY];
	size_t i;

	if (pread_file(path, b, len, off))
		return 0;
	for (i = 0; i < len; i++)
		if (b[i])
			return 0;
	return 1;
}

static uint64_t bar_start[6], bar_len[6];

static void read_bars(void)
{
	char path[320], buf[1024], *p = buf;
	unsigned long long st, en, fl;
	int i;

	snprintf(path, sizeof(path), "/sys/bus/pci/devices/%s/resource", bdf);
	if (read_file(path, buf, sizeof(buf)) <= 0)
		return;
	for (i = 0; i < 6 && sscanf(p, "%llx %llx %llx", &st, &en, &fl) == 3; i++) {
		bar_start[i] = st;
		bar_len[i] = en > st ? en - st + 1 : 0;
		p = strchr(p, '\n');
		if (!p)
			break;
		p++;
	}
}

/* reference-window translation (debugfs test_v2phys) vs. expectation */
static void v2phys(uint64_t va, uint64_t len, int bar, uint64_t off)
{
	char cmd[64], res[64], want[64];

	snprintf(cmd, sizeof(cmd), "0x%llx 0x%llx", (unsigned long long)va,
		 (unsigned long long)len);
	write_file(DBG "test_v2phys", cmd);
	read_file(DBG "test_v2phys", res, sizeof(res));
	if (bar < 0)
		snprintf(want, sizeof(want), "err=-12\n");
	else
		snprintf(want, sizeof(want), "phys=0x%016llx\n",
			 (unsigned long long)(bar_start[bar] + off));
	check(!strcmp(res, want), "iATU window V:0x%llx+0x%llx -> %s (got %.*s)",
	      (unsigned long long)va, (unsigned long long)len,
	      bar < 0 ? "ENOMEM" : (bar == 2 ? "BAR2" : "BAR4"),
	      (int)strcspn(res, "\n"), res);
}

static int test_basic(int strict)
{
	char path[320], buf[256];
	struct lq_info out;
	unsigned long w[7], nsends;
	unsigned char *tq, *apq, *p;
	volatile uint32_t *st2;
	int fd, err, n, r;
	long ret;
	double t0, dt;
	uint64_t old_dma;

	check(wait_for(dev_lq_present, 60), "/dev/lq appears");
	check(wait_for(info_online, 60), "debugfs info online=1");
	fd = open("/dev/lq", O_RDWR);
	check(fd >= 0, "open /dev/lq (errno %d)", fd < 0 ? errno : 0);
	if (fd < 0)
		return 1;

	/* ---------------------------------------------------- state page */
	g_state = map(fd, 4096, STATE_OFF, &err);
	check(err == 0, "mmap state page at 0x12345000 (errno %d)", err);
	if (err)
		return 1;
	check(g_state[0] == 0 && g_state[1] == 1 && g_state[2] == 0 && g_state[3] == 0,
	      "state page = {0,1,0,0} (got %u,%u,%u,%u)", g_state[0], g_state[1],
	      g_state[2], g_state[3]);
	p = map(fd, 8192, STATE_OFF, &err);
	check(err == 0, "state page mmap of 8192 bytes accepted (stock maps 1 page) errno %d", err);
	if (!err)
		munmap(p, 8192);
	errno = 0;
	p = mmap(NULL, 4096, PROT_READ, MAP_PRIVATE, fd, STATE_OFF);
	check(p != MAP_FAILED && ((uint32_t *)p)[1] == 1, "private read-only state mapping");
	if (p != MAP_FAILED)
		munmap(p, 4096);

	check(info_num("copro_fake") == 1, "COPRO table = test_hooks RAM window");
	check(info_num("ap_cnt") == 128 && info_num("copro_cnt") == 128,
	      "AP instance present (ap_cnt %lld copro_cnt %lld)", info_num("ap_cnt"),
	      info_num("copro_cnt"));
	check(info_num("cmd_attempts") == 1 && info_num("cmd_result") == 0,
	      "AP command: 1 attempt, result 0 (got %lld, %lld)", info_num("cmd_attempts"),
	      info_num("cmd_result"));
	g_dma = (uint64_t)info_num("ap_dma");
	mock_req(w, &n, &nsends);
	check(nsends == 1 && n == 5 && w[0] == 0x22231308 && w[1] == (g_dma & 0xffffffff) &&
	      w[2] == (g_dma >> 32) && w[3] == 0x400 && w[4] == 0x00800020,
	      "create request {0x22231308, lo, hi, 0x400, 0x00800020} (n=%d sends=%lu w=%#lx,%#lx,%#lx,%#lx,%#lx dma=%#" PRIx64 ")",
	      n, nsends, w[0], w[1], w[2], w[3], w[4], g_dma);

	populate_copro();
	populate_ap();

	/* ---------------------------------------------------------- ioctl */
	ret = lq_cmd(fd, LQ_CREATE, "TestQueue", NULL, &err);
	check(ret == -1 && err == 524, "0x6c01 CREATE -> -1 errno 524 (ret %ld errno %d)", ret, err);
	ret = lq_cmd(fd, LQ_OPEN, "TestQueue", &out, &err);
	check(ret == 0 && out.e_sz == 0x40 && out.e_cnt == 8 && out.addr == FAKE_VA + 0x2000,
	      "OPEN TestQueue -> 0, e_sz 0x40 e_cnt 8 addr V:0x213c02000 (ret %ld %#x %u %#" PRIx64 ")",
	      ret, out.e_sz, out.e_cnt, out.addr);
	ret = lq_cmd(fd, LQ_OPEN, "ApQueue", &out, &err);
	check(ret == 128L << 12 && out.e_sz == 0x100 && out.e_cnt == 16 && out.addr == g_dma + 0x10000,
	      "OPEN ApQueue -> 128<<12, addr = AP DMA (ret %#lx addr %#" PRIx64 ")", ret, out.addr);
	ret = lq_cmd(fd, LQ_OPEN, "Dup", &out, &err);
	check(ret == 129L << 12 && out.e_cnt == 8, "OPEN Dup -> AP table first (129<<12) (ret %#lx)", ret);
	ret = lq_cmd(fd, LQ_OPEN, "OddQueue", &out, &err);
	check(ret == 1L << 12 && out.e_sz == 12, "OPEN OddQueue (e_sz 12) still succeeds (ret %#lx)", ret);
	ret = lq_cmd(fd, LQ_OPEN, "nonexist", &out, &err);
	check(ret == -1 && err == EPERM, "OPEN unknown -> -1 errno EPERM (ret %ld errno %d)", ret, err);
	memset(&out, 'X', sizeof(out));
	memcpy(out.name, "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", 32);
	ret = lq_ioctl(fd, LQ_OPEN, &out, &err);
	check(ret == -1 && err == EPERM, "OPEN 32-char name (name[31] forced 0) -> EPERM (ret %ld)", ret);
	ret = lq_cmd(fd, LQ_OPEN, "", &out, &err);
	check(ret == 130L << 12, "OPEN \"\" matches the first empty AP entry (130<<12) (ret %#lx)", ret);
	memset(&out, 0, sizeof(out));
	memcpy(out.name, "TestQueue\0garbage-garbage-garbag", 32);
	ret = lq_ioctl(fd, LQ_OPEN, &out, &err);
	check(ret == 0 && !memcmp(out.name, "TestQueue\0garbage-garbage-garba\0", 32),
	      "OPEN copies back the 48 bytes with name[31] = 0 (ret %ld)", ret);
	ret = lq_ioctl(fd, LQ_OPEN, (struct lq_info *)16, &err);
	check(ret == -1 && err == EFAULT, "OPEN bad pointer -> EFAULT (errno %d)", err);
	ret = lq_cmd(fd, 0x6c06, "TestQueue", NULL, &err);
	check(ret == -1 && err == EINVAL, "cmd 0x6c06 -> EINVAL (errno %d)", err);
	ret = lq_cmd(fd, 0x40306c02, "TestQueue", NULL, &err);
	check(ret == -1 && err == EINVAL, "cmd _IOW('l',2,48) -> EINVAL (errno %d)", err);
	ret = lq_ioctl(fd, 0x6c06, (struct lq_info *)16, &err);
	check(ret == -1 && err == EFAULT, "unknown cmd copies the argument first -> EFAULT (errno %d)", err);
	ret = lq_cmd(fd, LQ_CLOSE, "TestQueue", NULL, &err);
	check(ret == 0, "CLOSE TestQueue -> 0 (ret %ld errno %d)", ret, err);
	ret = lq_cmd(fd, LQ_CLOSE, "nonexist", NULL, &err);
	check(ret == -1 && err == EINVAL, "CLOSE unknown -> EINVAL (errno %d)", err);
	ret = lq_cmd(fd, LQ_WAKEUP, "whatever", NULL, &err);
	check(ret == 0, "WAKEUP -> 0 (ret %ld errno %d)", ret, err);
	ret = lq_ioctl(fd, LQ_WAKEUP, (struct lq_info *)16, &err);
	check(ret == -1 && err == EFAULT, "WAKEUP bad pointer -> EFAULT (errno %d)", err);
	ret = lq_cmd(fd, LQ_DESTROY, "OddQueue", NULL, &err);
	check(ret == 0 && all_zero(DBG "test_copro", 1 * ENTRY, ENTRY),
	      "DESTROY OddQueue clears COPRO entry 1 (ret %ld)", ret);
	ret = lq_cmd(fd, LQ_OPEN, "OddQueue", &out, &err);
	check(ret == -1 && err == EPERM, "OPEN after DESTROY -> EPERM");
	ret = lq_cmd(fd, LQ_DESTROY, "nonexist", NULL, &err);
	check(ret == -1 && err == EINVAL, "DESTROY unknown -> EINVAL (errno %d)", err);
	ret = lq_cmd(fd, LQ_DESTROY, "Dup", NULL, &err);
	check(ret == 0 && all_zero(DBG "test_ap", 1 * ENTRY, ENTRY), "DESTROY Dup clears AP entry 1");
	ret = lq_cmd(fd, LQ_OPEN, "Dup", &out, &err);
	check(ret == 2L << 12 && out.e_cnt == 4, "OPEN Dup now finds COPRO entry 2 (ret %#lx)", ret);
	r = read_file(DBG "copro_table", buf, sizeof(buf));
	check(r > 0 && strstr(buf, "name=TestQueue"), "debugfs copro_table lists TestQueue");

	/* ----------------------------------------------------------- mmap */
	tq = map(fd, 0x1000, 0 << 12, &err);
	check(err == 0 && queue_ok(tq, 3, 0x200, 0x11), "mmap TestQueue (BAR path, 0x1000) data ok (errno %d)", err);
	if (!err) {
		uint32_t v = 0xdeadbeef, back = 0;

		memcpy(tq + 0x40, &v, 4);
		pread_file(DBG "test_copro", &back, 4, 0x2040);
		check(back == v, "write through the COPRO mapping reaches the window");
		/* restore the first element bytes of the pattern */
		back = (uint32_t)(0x11) | (uint32_t)(0x18) << 8 | (uint32_t)(0x1f) << 16 |
		       (uint32_t)(0x26) << 24;
		memcpy(tq + 0x40, &back, 4);
	}
	p = map(fd, 0x2000, 0 << 12, &err);
	check(err == EINVAL, "mmap TestQueue with 0x2000 -> EINVAL (errno %d)", err);
	p = map(fd, 0x1000, 3 << 12, &err);
	check(err == ENOMEM, "mmap BadAddr (no iATU window) -> ENOMEM (errno %d)", err);
	p = map(fd, 0x41000, 5 << 12, &err);
	check(err == ENOMEM, "mmap BigQueue beyond the window -> ENOMEM (errno %d)", err);
	p = map(fd, 0x1000, 200UL << 12, &err);
	check(err == ENXIO, "mmap empty AP entry (addr 0) -> ENXIO (errno %d)", err);
	p = map(fd, 0x1000, 256UL << 12, &err);
	check(err == EINVAL, "mmap map 256 -> EINVAL (errno %d)", err);
	p = map(fd, 0x1000, 0x12344UL << 12, &err);
	check(err == EINVAL, "mmap pgoff 0x12344 -> EINVAL (errno %d)", err);
	apq = map(fd, 0x2000, 128UL << 12, &err);
	check(err == 0 && queue_ok(apq, 5, 0x1000, 0x31), "mmap ApQueue (dma_mmap_attrs, 0x2000) data ok (errno %d)", err);
	p = map(fd, 0x1000, 131UL << 12, &err);
	check(err == ENXIO, "mmap ApOut (dma+16M) -> ENXIO (errno %d)", err);
	p = map(fd, 0x1000, 133UL << 12, &err);
	check(err == ENXIO, "mmap ApLow (dma-4K) -> ENXIO (errno %d)", err);
	p = map(fd, 0x10000, 132UL << 12, &err);
	check(err == 0 && queue_ok(p, 9, 0xf000 - 0x40, 0x55), "mmap ApEnd (last 64 KiB of the buffer) ok (errno %d)", err);
	if (!err)
		munmap(p, 0x10000);
	p = map(fd, 0x1000, 134UL << 12, &err);
	check(err == 0 && queue_ok(p + 0x10, 2, 0x200 - 0x50, 0x77), "mmap ApUnal maps the page holding addr (errno %d)", err);
	if (!err)
		munmap(p, 0x1000);

	/* ----------------------------- reference iATU windows (device-spec 3.3) */
	find_bdf();
	read_bars();
	check(bar_len[2] == 0x4000 && bar_len[4] == 0x8000000,
	      "endpoint %s BAR2 %#llx+%#llx BAR4 %#llx+%#llx", bdf,
	      (unsigned long long)bar_start[2], (unsigned long long)bar_len[2],
	      (unsigned long long)bar_start[4], (unsigned long long)bar_len[4]);
	v2phys(0x213c02000ULL, 0x1000, 4, 0x7c02000);
	v2phys(0x213c02010ULL, 0x1000, 4, 0x7c02000);
	v2phys(0x40208000ULL, 0x1000, 4, 0x420000);
	v2phys(0x40000000ULL, 0x1000, 2, 0x0);
	v2phys(0x40613000ULL, 0x1000, 2, 0x1000);
	v2phys(0x40801000ULL, 0x1000, 2, 0x3000);
	v2phys(0x40801000ULL, 0x2000, -1, 0);
	v2phys(0x201c00000ULL, 0x1000, 4, 0x0);
	v2phys(0x20400000ULL, 0x1000, 4, 0x200000);
	v2phys(0x27fdff000ULL, 0x1000, 4, 0x41f000);
	v2phys(0x20c421000ULL, 0x1000, 4, 0x421000);
	v2phys(0x213fff000ULL, 0x1000, 4, 0x7fff000);
	v2phys(0x213fff000ULL, 0x2000, -1, 0);
	v2phys(0x20c420fffULL, 0x1000, -1, 0);
	v2phys(0x214000000ULL, 0x1000, -1, 0);
	v2phys(0x0ULL, 0x1000, -1, 0);

	/* ---------------------------------------------------------- stall */
	r = write_file(STALL, "1");
	check(r == 0 && g_state[2] == 1, "testctl stall=1 -> state page +8 = 1 (r %d, +8 %u)", r, g_state[2]);
	read_file(STALL, buf, sizeof(buf));
	check(buf[0] == '1', "testctl stall reads 1");
	ret = lq_cmd(fd, LQ_OPEN, "TestQueue", &out, &err);
	check(ret == -1 && err == EBUSY, "stalled: OPEN -> EBUSY (errno %d)", err);
	ret = lq_ioctl(fd, LQ_OPEN, (struct lq_info *)16, &err);
	check(ret == -1 && err == EBUSY, "stalled: stall check precedes the copy (EBUSY, errno %d)", err);
	ret = lq_cmd(fd, 0x6c06, "x", NULL, &err);
	check(ret == -1 && err == EBUSY, "stalled: unknown cmd -> EBUSY (errno %d)", err);
	p = map(fd, 0x1000, 0, &err);
	check(err == EBUSY, "stalled: queue mmap -> EBUSY (errno %d)", err);
	p = map(fd, 4096, STATE_OFF, &err);
	check(err == 0, "stalled: state page mmap still allowed (errno %d)", err);
	if (!err)
		munmap(p, 4096);
	r = write_file(STALL, "0");
	check(r == 0 && g_state[2] == 0, "testctl stall=0 -> +8 = 0");
	ret = lq_cmd(fd, LQ_OPEN, "TestQueue", &out, &err);
	check(ret == 0, "unstalled: OPEN works again");

	/* ------------------------------------------- debugfs offline/online */
	g_state[3] = 2;		/* user count: offline waits <= 10 s */
	t0 = now();
	r = write_file(DBG_LINK, "offline");
	dt = now() - t0;
	check(r == 0 && g_state[1] == 0, "copro_litequeue/state (symlink) offline -> +4 = 0 (r %d)", r);
	check(dt > 9.5 && dt < 13.0, "offline waited for the user count (%.2f s; 499 x msleep(20), HZ 250)", dt);
	check(g_state[3] == 2, "user count untouched by offline (%u)", g_state[3]);
	read_file(DBG "state", buf, sizeof(buf));
	check(!strcmp(buf, "offline\n"), "debugfs state reads offline");
	check(wait_for(dev_lq_absent, 10), "/dev/lq removed");
	ret = lq_cmd(fd, LQ_OPEN, "TestQueue", &out, &err);
	check(ret == -1 && err == EPERM, "offline, old fd: OPEN -> -1 EPERM (ret %ld errno %d)", ret, err);
	ret = lq_cmd(fd, LQ_CLOSE, "TestQueue", NULL, &err);
	check(ret == -1 && err == EINVAL, "offline, old fd: CLOSE -> EINVAL");
	ret = lq_cmd(fd, LQ_DESTROY, "TestQueue", NULL, &err);
	check(ret == -1 && err == EINVAL, "offline, old fd: DESTROY -> EINVAL");
	ret = lq_cmd(fd, LQ_CREATE, "TestQueue", NULL, &err);
	check(ret == -1 && err == 524, "offline, old fd: CREATE -> 524");
	ret = lq_cmd(fd, LQ_WAKEUP, "TestQueue", NULL, &err);
	check(ret == 0, "offline, old fd: WAKEUP -> 0");
	p = map(fd, 0x1000, 0, &err);
	check(err == EINVAL, "offline, old fd: queue mmap -> EINVAL (errno %d)", err);
	st2 = map(fd, 4096, STATE_OFF, &err);
	check(err == 0, "offline, old fd: state page mmap ok");
	if (!err) {
		st2[4] = 0xabcd1234;
		check(g_state[4] == 0xabcd1234, "same physical state page through both mappings");
		munmap((void *)st2, 4096);
	}
	check(tq && queue_ok(tq, 3, 0x200, 0x11), "old COPRO mapping still readable");
	check(apq && queue_ok(apq, 5, 0x1000, 0x31), "old AP mapping still valid (buffer kept by the mapping)");
	r = pread_file(DBG "test_ap", buf, 4, 0);
	check(r == -ENODEV, "no AP instance while offline (test_ap %d)", r);
	old_dma = g_dma;
	r = write_file(DBG_LINK, "bogus");
	check(r == -EINVAL, "state write 'bogus' -> EINVAL (%d)", r);
	r = write_file(DBG "state", "online");
	check(r == 0, "debugfs state online (r %d)", r);
	check(wait_for(state_online, 30) && wait_for(dev_lq_present, 10), "online again: +4 = 1, /dev/lq back");
	check(g_state[0] == 0 && g_state[2] == 0 && g_state[3] == 0, "state reset to {0,1,0,0} (user count cleared: %u)", g_state[3]);
	g_dma = (uint64_t)info_num("ap_dma");
	mock_req(w, &n, &nsends);
	check(nsends == 2 && g_dma != old_dma && w[1] == (g_dma & 0xffffffff),
	      "new AP instance with a new buffer (sends %lu, old %#" PRIx64 " new %#" PRIx64 ")",
	      nsends, old_dma, g_dma);
	ret = lq_cmd(fd, LQ_OPEN, "TestQueue", &out, &err);
	check(ret == 0, "old fd works again: OPEN TestQueue -> 0 (ret %ld)", ret);
	ret = lq_cmd(fd, LQ_OPEN, "ApQueue", &out, &err);
	check(ret == -1 && err == EPERM, "new AP table is empty: OPEN ApQueue -> EPERM");
	check(queue_ok(apq, 5, 0x1000, 0x31), "old AP mapping still holds the old buffer");
	munmap(apq, 0x2000);
	r = write_file(DBG "state", "online");
	check(r == 0 && g_state[1] == 1, "online while online is a no-op");

	/* ------------------------------------------- PCI remove / rescan */
	find_bdf();
	check(bdf[0] != 0, "endpoint %s found", bdf);
	populate_ap();
	apq = map(fd, 0x2000, 128UL << 12, &err);
	check(err == 0 && queue_ok(apq, 5, 0x1000, 0x31), "AP queue in the new buffer mapped");
	if (strict) {
		/* no AP mapping across the removal: no DMA-API "pending" report */
		munmap(apq, 0x2000);
		apq = NULL;
	}
	snprintf(path, sizeof(path), "/sys/bus/pci/devices/%s/remove", bdf);
	r = write_file(path, "1");
	check(r == 0 && g_state[1] == 0 && info_num("bound") == 0, "PCI remove -> offline, unbound (r %d)", r);
	check(wait_for(dev_lq_absent, 10), "/dev/lq removed after PCI remove");
	ret = lq_cmd(fd, LQ_OPEN, "TestQueue", &out, &err);
	check(ret == -1 && err == EPERM, "removed: OPEN -> EPERM");
	p = map(fd, 0x1000, 0, &err);
	check(err == EINVAL, "removed: queue mmap -> EINVAL");
	r = write_file(STALL, "1");
	check(r == -ENODEV, "removed: testctl stall -> ENODEV (%d)", r);
	read_file(STALL, buf, sizeof(buf));
	check(buf[0] == '-', "removed: testctl stall reads '-'");
	if (apq)
		check(queue_ok(apq, 5, 0x1000, 0x31), "removed: AP mapping still valid");
	r = write_file(DBG "state", "online");
	check(r == -ENODEV, "removed: state online -> ENODEV (%d)", r);
	r = write_file("/sys/bus/pci/rescan", "1");
	check(r == 0, "PCI rescan (r %d)", r);
	check(wait_for(state_online, 30) && wait_for(dev_lq_present, 10), "online after rescan");
	ret = lq_cmd(fd, LQ_OPEN, "TestQueue", &out, &err);
	check(ret == 0, "old fd after rescan: OPEN TestQueue -> 0 (Vivian memory kept)");
	mock_req(w, &n, &nsends);
	check(nsends == 3, "third AP instance command after rescan (sends %lu)", nsends);
	if (apq)
		munmap(apq, 0x2000);	/* frees the buffer of the removed device */
	check(queue_ok(tq, 3, 0x200, 0x11), "COPRO mapping survived the link cycle");
	munmap(tq, 0x1000);
	munmap((void *)g_state, 4096);
	close(fd);
	return 0;
}

static int test_noap(int attempts, int result)
{
	unsigned long w[7], nsends;
	struct lq_info out;
	void *p;
	int fd, err, n;
	long ret;

	check(wait_for(dev_lq_present, 200), "/dev/lq appears without AP instance");
	check(wait_for(info_online, 10), "online");
	check(info_num("ap_cnt") == 0, "no AP instance (ap_cnt %lld)", info_num("ap_cnt"));
	check(info_num("cmd_attempts") == attempts && info_num("cmd_result") == result,
	      "command attempts %lld (expect %d) result %lld (expect %d)",
	      info_num("cmd_attempts"), attempts, info_num("cmd_result"), result);
	mock_req(w, &n, &nsends);
	if (attempts > 0 && access(MOCKP "nsends", R_OK) == 0)
		check((int)nsends == attempts, "mock saw %lu sends", nsends);
	fd = open("/dev/lq", O_RDWR);
	check(fd >= 0, "open /dev/lq");
	if (fd < 0)
		return 1;
	g_state = map(fd, 4096, STATE_OFF, &err);
	check(!err && g_state[1] == 1, "state page online");
	put_entry(DBG "test_copro", 0, "TestQueue", 9, 0x40, 8, FAKE_VA + 0x2000);
	put_queue(DBG "test_copro", 0x2000, 3, 0x200, 0x11);
	ret = lq_cmd(fd, LQ_OPEN, "TestQueue", &out, &err);
	check(ret == 0, "COPRO lookup works without AP table");
	ret = lq_cmd(fd, LQ_OPEN, "", &out, &err);
	check(ret == 1L << 12, "OPEN \"\" -> first empty COPRO entry (ret %#lx)", ret);
	p = map(fd, 0x1000, 128UL << 12, &err);
	check(err == EINVAL, "mmap map 128 without AP instance -> EINVAL (errno %d)", err);
	p = map(fd, 0x1000, 0, &err);
	check(!err && queue_ok(p, 3, 0x200, 0x11), "COPRO queue mmap ok");
	close(fd);
	return 0;
}

int main(int argc, char **argv)
{
	const char *mode = argc > 1 ? argv[1] : "basic";
	double t0 = now();

	setvbuf(stdout, NULL, _IOLBF, 0);
	if (!strcmp(mode, "basic"))
		test_basic(argc > 2 && !strcmp(argv[2], "strict"));
	else if (!strcmp(mode, "noap") && argc > 3)
		test_noap(atoi(argv[2]), atoi(argv[3]));
	else {
		fprintf(stderr, "usage: lq_test basic [strict] | noap ATTEMPTS RESULT\n");
		return 2;
	}
	printf("LQ-TEST: %s mode=%s passed=%d failed=%d (%.1f s)\n",
	       nfail || !npass ? "FAIL" : "PASS", mode, npass, nfail, now() - t0);
	return nfail ? 1 : 0;
}
