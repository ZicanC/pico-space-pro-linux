// SPDX-License-Identifier: GPL-2.0-only
/*
 * sns-hold - B8 life-cycle helper: keeps /dev/copro_sensor open and configured across a link
 * cycle of the endpoint (PCI remove + rescan) and checks what docs/b8-sensor-spec.md 1.6
 * describes for the domain events: configuration fails while the domain is offline, the
 * session comes back by itself about 100 ms after it is online again (the last configuration
 * is sent again, so the device model produces the type again) and the events land in the same
 * ring. Hook commands go through "sensor-abi --simctl" (userspace/sensor-tests).
 *
 *   sns-hold <pci bdf>      prints "sns-hold: PASS|FAIL <check>" lines, exit status 0 / 1
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#define IOC_CONFIG	0x40016d08ul
#define MAP_SIZE	0xf000
#define H_WR_CNT	0x14
#define RATE_1KHZ	(1000ull << 10)

struct cfg {
	uint32_t type, pad;
	uint64_t rate;
	uint32_t q[4];
};

static int nfail;
static const volatile uint64_t *ring;

static void check(int ok, const char *what)
{
	printf("sns-hold: %s %s\n", ok ? "PASS" : "FAIL", what);
	fflush(stdout);
	nfail += !ok;
}

/* the ring may be device memory on the stock stack: aligned 64-bit loads only */
static uint32_t wr_cnt(void)
{
	return (uint32_t)(ring[H_WR_CNT / 8] >> 32);
}

static int wait_cnt(uint32_t want, int ms)
{
	for (; ms > 0 && wr_cnt() != want; ms -= 10)
		usleep(10000);
	return wr_cnt() == want;
}

/* hook command; 1 if the reply starts with expect */
static int hook(const char *cmd, const char *expect)
{
	char line[256], buf[128] = "";
	FILE *p;

	snprintf(line, sizeof(line), "/payload/bin/sensor-abi --wait 20 --simctl '%s' 2>/dev/null", cmd);
	p = popen(line, "r");
	if (!p)
		return 0;
	if (!fgets(buf, sizeof(buf), p))
		buf[0] = '\0';
	pclose(p);
	printf("sns-hold: hook '%s' -> %s%s", cmd, buf, strchr(buf, '\n') ? "" : "\n");
	return !strncmp(buf, expect, strlen(expect));
}

static int sysfs_write(const char *path, const char *val)
{
	int fd = open(path, O_WRONLY), ok;

	if (fd < 0)
		return 0;
	ok = write(fd, val, strlen(val)) == (ssize_t)strlen(val);
	close(fd);
	return ok;
}

static int exists(const char *path)
{
	return access(path, F_OK) == 0;
}

static int wait_path(const char *path, int present, int ms)
{
	for (; ms > 0 && exists(path) != present; ms -= 20)
		usleep(20000);
	return exists(path) == present;
}

int main(int argc, char **argv)
{
	struct cfg c = { .type = 1, .rate = RATE_1KHZ };
	char path[128];
	int fd, i, r = 0;

	if (argc != 2) {
		fprintf(stderr, "usage: sns-hold <pci bdf>\n");
		return 2;
	}
	fd = open("/dev/copro_sensor", O_RDWR);
	check(fd >= 0, "open /dev/copro_sensor");
	if (fd < 0)
		return 1;
	ring = mmap(NULL, MAP_SIZE, PROT_READ, MAP_SHARED, fd, 0);
	check(ring != MAP_FAILED, "mmap");
	if (ring == MAP_FAILED)
		return 1;
	check(!ioctl(fd, IOC_CONFIG, &c), "configure type 1 at 1000 Hz");
	check(hook("sensor-emit 1 5", "ok 5") && wait_cnt(5, 2000), "5 events before the link cycle");

	snprintf(path, sizeof(path), "/sys/bus/pci/devices/%s/remove", argv[1]);
	check(sysfs_write(path, "1"), "PCI remove");
	check(wait_path("/sys/class/literpc/literpc_ctrl0", 0, 5000), "LiteRPC control device gone");
	/* the session is dropped from a work item: allow it a moment */
	for (i = 0; i < 100; i++) {
		r = ioctl(fd, IOC_CONFIG, &c);
		if (r < 0 && errno == EINVAL)
			break;
		usleep(20000);
	}
	check(r < 0 && errno == EINVAL, "configuration while offline fails with EINVAL");

	check(sysfs_write("/sys/bus/pci/rescan", "1"), "PCI rescan");
	check(wait_path("/sys/class/literpc/literpc_ctrl0", 1, 30000), "LiteRPC control device back");
	/* 100 ms after online the driver reconnects and repeats the configuration by itself */
	for (i = 0; i < 150 && ioctl(fd, IOC_CONFIG, &c); i++)
		usleep(20000);
	check(i < 150, "session back without reopening");
	check(hook("sensor-emit 1 3", "ok 3"), "type 1 enabled again on the device");
	check(wait_cnt(8, 2000), "3 more events in the same ring (wr_cnt 8)");

	c.rate = 0;
	check(!ioctl(fd, IOC_CONFIG, &c), "rate 0");
	close(fd);
	check(wr_cnt() == 8, "mapping still readable after close");
	printf("sns-hold: RESULT fail=%d\n", nfail);
	return nfail != 0;
}
