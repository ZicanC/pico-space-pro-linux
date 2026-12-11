// SPDX-License-Identifier: GPL-2.0
/*
 * rpmsg_echo - TEST ONLY: writes SIZE-byte messages to an rpmsg_char endpoint
 * device (/dev/rpmsgN of the "rpmsg-raw" channel the psl_vvfake remote
 * echoes) and checks that each one comes back unchanged.
 *
 *   rpmsg_echo DEV SIZE [COUNT [EXPECTED_ERRNO]]
 *
 * With EXPECTED_ERRNO the first write must fail with that errno (e.g. 90 =
 * EMSGSIZE for SIZE > MTU). Exit 0 on success. Static binary for the payload.
 */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv)
{
	static unsigned char wbuf[4096], rbuf[4096];
	int size, count, experr, fd, i, j;
	struct pollfd pfd;
	ssize_t n;

	if (argc < 3) {
		fprintf(stderr, "usage: %s DEV SIZE [COUNT [EXPECTED_ERRNO]]\n", argv[0]);
		return 2;
	}
	size = atoi(argv[2]);
	count = argc > 3 ? atoi(argv[3]) : 1;
	experr = argc > 4 ? atoi(argv[4]) : 0;
	if (size <= 0 || size > (int)sizeof(wbuf) || count <= 0) {
		fprintf(stderr, "bad SIZE / COUNT\n");
		return 2;
	}
	fd = open(argv[1], O_RDWR);
	if (fd < 0) {
		printf("ECHO-FAIL open %s: %s\n", argv[1], strerror(errno));
		return 1;
	}
	for (i = 0; i < count; i++) {
		for (j = 0; j < size; j++)
			wbuf[j] = (unsigned char)(i * 31 + j * 7 + 1);
		n = write(fd, wbuf, size);
		if (experr) {
			if (n < 0 && errno == experr) {
				printf("ECHO-OK %s size=%d write failed with errno %d as expected\n",
				       argv[1], size, experr);
				return 0;
			}
			printf("ECHO-FAIL %s size=%d: write returned %zd errno %d, want errno %d\n",
			       argv[1], size, n, n < 0 ? errno : 0, experr);
			return 1;
		}
		if (n != size) {
			printf("ECHO-FAIL %s size=%d msg %d: write returned %zd (%s)\n", argv[1], size,
			       i, n, n < 0 ? strerror(errno) : "short");
			return 1;
		}
		pfd.fd = fd;
		pfd.events = POLLIN;
		if (poll(&pfd, 1, 10000) != 1) {
			printf("ECHO-FAIL %s size=%d msg %d: no reply within 10 s\n", argv[1], size, i);
			return 1;
		}
		n = read(fd, rbuf, sizeof(rbuf));
		if (n != size || memcmp(wbuf, rbuf, size)) {
			printf("ECHO-FAIL %s size=%d msg %d: read returned %zd%s\n", argv[1], size, i, n,
			       n == size ? " with different content" : "");
			return 1;
		}
	}
	printf("ECHO-OK %s size=%d count=%d\n", argv[1], size, count);
	close(fd);
	return 0;
}
