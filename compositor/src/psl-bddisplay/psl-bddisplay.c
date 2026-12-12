// SPDX-License-Identifier: BSL-1.0
/*
 * psl-bddisplay - the two /dev/bd_display0 calls that gate the head-mounted display on the
 * PICO Space Pro application processor (see compositor/docs/05-hmd-output.md, section 5).
 *
 *   psl-bddisplay check-power <a> <b>    ioctl(_IOW('D', 6, struct { u32 a, b; }))
 *   psl-bddisplay boot-display-on        ioctl(_IO('D', 7))
 *
 * Both are issued by the service that speaks the co-processor boot protocol when it receives
 * "screen configuration" (command 3): first check-power, then boot-display-on, which lets the
 * kernel's display-on path proceed. Request numbers and argument layout come from static
 * analysis and have NOT been exercised on hardware; the meaning of <a>/<b> is unknown.
 *
 * Nothing is sent unless --commit is given: without it the tool only reports what it would
 * do and whether the device node exists.
 *
 * Exit status: 0 done (or dry run on an existing node), 1 ioctl failed, 2 usage,
 *              3 device node missing.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

struct bd_power_state
{
	uint32_t a;
	uint32_t b;
};

#define BD_DISPLAY_CHECK_POWER_STATE _IOW('D', 6, struct bd_power_state) /* 0x40084406 */
#define BD_DISPLAY_COPRO_BOOT_DISPLAY_ON _IO('D', 7)                     /* 0x4407 */

static int
usage(void)
{
	fprintf(stderr, "usage: psl-bddisplay [--device PATH] [--commit] check-power <a> <b>\n"
	                "       psl-bddisplay [--device PATH] [--commit] boot-display-on\n"
	                "       psl-bddisplay --print-requests\n");
	return 2;
}

int
main(int argc, char **argv)
{
	const char *dev = "/dev/bd_display0";
	int commit = 0, i = 1;

	for (; i < argc; i++) {
		if (!strcmp(argv[i], "--device") && i + 1 < argc) {
			dev = argv[++i];
		} else if (!strcmp(argv[i], "--commit")) {
			commit = 1;
		} else if (!strcmp(argv[i], "--print-requests")) {
			printf("check-power 0x%08lx\nboot-display-on 0x%08lx\n",
			       (unsigned long)BD_DISPLAY_CHECK_POWER_STATE,
			       (unsigned long)BD_DISPLAY_COPRO_BOOT_DISPLAY_ON);
			return 0;
		} else {
			break;
		}
	}
	if (i >= argc) {
		return usage();
	}

	unsigned long req;
	struct bd_power_state ps = {0, 0};
	void *arg = NULL;
	if (!strcmp(argv[i], "check-power") && i + 2 < argc) {
		ps.a = (uint32_t)strtoul(argv[i + 1], NULL, 0);
		ps.b = (uint32_t)strtoul(argv[i + 2], NULL, 0);
		req = BD_DISPLAY_CHECK_POWER_STATE;
		arg = &ps;
	} else if (!strcmp(argv[i], "boot-display-on") && i + 1 == argc) {
		req = BD_DISPLAY_COPRO_BOOT_DISPLAY_ON;
	} else {
		return usage();
	}

	if (access(dev, F_OK) != 0) {
		fprintf(stderr, "psl-bddisplay: %s: %s (display driver not loaded?)\n", dev, strerror(errno));
		return 3;
	}
	if (!commit) {
		printf("psl-bddisplay: dry run: would send %s (request 0x%08lx", argv[i], req);
		if (arg != NULL) {
			printf(", a=%u b=%u", ps.a, ps.b);
		}
		printf(") to %s; add --commit to send\n", dev);
		return 0;
	}
	int fd = open(dev, O_RDWR | O_CLOEXEC);
	if (fd < 0) {
		fprintf(stderr, "psl-bddisplay: open %s: %s\n", dev, strerror(errno));
		return 1;
	}
	int r = arg != NULL ? ioctl(fd, req, arg) : ioctl(fd, req);
	if (r < 0) {
		fprintf(stderr, "psl-bddisplay: %s: ioctl 0x%08lx: %s\n", argv[i], req, strerror(errno));
		close(fd);
		return 1;
	}
	printf("psl-bddisplay: %s: ok (returned %d)\n", argv[i], r);
	close(fd);
	return 0;
}
