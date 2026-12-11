// SPDX-License-Identifier: GPL-2.0-only
/*
 * kmodload - load one kernel module with finit_module(2), exactly once.
 *
 * Why not busybox insmod: when finit_module() fails, busybox retries with
 * init_module().  A module whose init function fails is therefore initialised
 * twice and logs its errors twice, which corrupts the per-module evidence the
 * stage-B experiments collect.
 *
 * Usage: kmodload FILE.ko [param=value ...]
 * Output (one line on stdout):
 *   OK
 *   FAIL errno=<n> (<strerror>)
 * Exit status: 0 = loaded, 1 = the kernel refused, 2 = usage / cannot open.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	char params[4096] = "";
	size_t used = 0;
	int fd, i, err;

	if (argc < 2) {
		fprintf(stderr, "usage: %s FILE.ko [param=value ...]\n", argv[0]);
		return 2;
	}
	for (i = 2; i < argc; i++) {
		size_t len = strlen(argv[i]);

		if (used + len + 2 > sizeof(params)) {
			fprintf(stderr, "kmodload: parameters too long\n");
			return 2;
		}
		if (used)
			params[used++] = ' ';
		memcpy(params + used, argv[i], len);
		used += len;
		params[used] = '\0';
	}

	fd = open(argv[1], O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		err = errno;
		printf("FAIL errno=%d (%s) [open]\n", err, strerror(err));
		return 2;
	}
	if (syscall(SYS_finit_module, fd, params, 0) != 0) {
		err = errno;
		printf("FAIL errno=%d (%s)\n", err, strerror(err));
		return 1;
	}
	printf("OK\n");
	return 0;
}
