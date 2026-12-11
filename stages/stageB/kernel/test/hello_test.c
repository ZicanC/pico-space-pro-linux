// SPDX-License-Identifier: GPL-2.0
/* User-space half of the stage B smoke test: drives /dev/hello_stageb. Built statically. */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "hello/hello_stageb_uapi.h"

static int checks, failures;

#define CHECK(cond, ...)						\
	do {								\
		checks++;						\
		if (!(cond)) {						\
			failures++;					\
			printf("hello_test: FAIL %s:%d: ", __FILE__, __LINE__); \
			printf(__VA_ARGS__);				\
			printf(" (errno %d)\n", errno);			\
		}							\
	} while (0)

int main(int argc, char **argv)
{
	const char *path = argc > 1 ? argv[1] : "/dev/hello_stageb";
	static const char msg[] = "stage B smoke test";
	static const struct { __u32 op, a, b, want; } xf[] = {
		{ 0, 2, 3, 5 }, { 1, 0xff00, 0x0ff0, 0xf0f0 }, { 2, 6, 7, 42 },
	};
	struct hello_xform x;
	struct hello_stats st;
	char buf[64];
	unsigned int i;
	int fd;

	fd = open(path, O_RDWR);
	CHECK(fd >= 0, "open %s", path);
	if (fd < 0)
		return 1;

	CHECK(write(fd, msg, sizeof(msg)) == sizeof(msg), "write");
	memset(buf, 0, sizeof(buf));
	CHECK(pread(fd, buf, sizeof(buf), 0) == sizeof(msg), "pread length");
	CHECK(!memcmp(buf, msg, sizeof(msg)), "read back '%s'", buf);
	CHECK(write(fd, buf, 0) == 0, "empty write");

	for (i = 0; i < sizeof(xf) / sizeof(xf[0]); i++) {
		x = (struct hello_xform){ .op = xf[i].op, .a = xf[i].a, .b = xf[i].b };
		CHECK(ioctl(fd, HELLO_IOC_XFORM, &x) == 0, "xform op %u", xf[i].op);
		CHECK(x.result == xf[i].want, "xform op %u: %u != %u", xf[i].op, x.result, xf[i].want);
	}
	x = (struct hello_xform){ .op = 3 };
	CHECK(ioctl(fd, HELLO_IOC_XFORM, &x) == -1 && errno == EINVAL, "xform op 3 must be EINVAL");
	CHECK(ioctl(fd, HELLO_IOC_XFORM, NULL) == -1 && errno == EFAULT, "xform NULL must be EFAULT");
	CHECK(ioctl(fd, _IO('h', 99)) == -1 && errno == ENOTTY, "unknown ioctl must be ENOTTY");

	CHECK(ioctl(fd, HELLO_IOC_KICK) == 0, "kick (work + timer)");
	CHECK(ioctl(fd, HELLO_IOC_KICK) == 0, "kick again");
	memset(&st, 0, sizeof(st));
	CHECK(ioctl(fd, HELLO_IOC_STATS, &st) == 0, "stats");
	CHECK(st.opens == 1 && st.writes == 2 && st.reads == 1, "counters opens %llu writes %llu reads %llu",
	      (unsigned long long)st.opens, (unsigned long long)st.writes, (unsigned long long)st.reads);
	CHECK(st.works == 2 && st.ticks == 2, "works %llu ticks %llu",
	      (unsigned long long)st.works, (unsigned long long)st.ticks);
	CHECK(st.probes == 1, "probes %llu", (unsigned long long)st.probes);
	CHECK(st.dma_ok == 1, "dma_ok %llu", (unsigned long long)st.dma_ok);
	CHECK(close(fd) == 0, "close");

	printf("hello_test: %s (%d checks, %d failed)\n", failures ? "FAIL" : "PASS", checks, failures);
	return failures ? 1 : 0;
}
