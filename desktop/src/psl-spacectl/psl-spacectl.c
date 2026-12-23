// SPDX-License-Identifier: BSL-1.0
/*
 * psl-spacectl - send one command to psl-spaced and print the reply.
 *
 * Usage: psl-spacectl [--socket PATH] COMMAND [ARGUMENT...]
 * The commands are listed in psl-spaced.c (handle_command) and, for the spatial shell, in shell.h.
 * Exit status: 0 if the reply starts with "OK", 1 if it starts with "ERR", 2 if psl-spaced cannot
 * be reached.
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

int
main(int argc, char **argv)
{
	char path[256] = "";
	int first = 1;
	if (argc >= 3 && !strcmp(argv[1], "--socket")) {
		snprintf(path, sizeof(path), "%s", argv[2]);
		first = 3;
	} else {
		const char *rt = getenv("XDG_RUNTIME_DIR");
		const char *home = getenv("HOME");
		if (rt && rt[0]) {
			snprintf(path, sizeof(path), "%s/psl-desktop/control.sock", rt);
		} else {
			snprintf(path, sizeof(path), "%s/.cache/psl-desktop/control.sock", home && home[0] ? home : "/tmp");
		}
	}
	if (first >= argc) {
		fprintf(stderr, "usage: psl-spacectl [--socket PATH] COMMAND [ARGUMENT...]\n");
		return 2;
	}
	char line[4096] = "", at[32];
	size_t len = 0;
	char *worn[] = {argv[first], argc > first + 1 ? argv[first + 1] : "", at};
	if (!strcmp(worn[0], "worn") && (argc == first + 2 || argc == first + 3)) {
		// "worn on|off [SECONDS]", so long ago. psl-spaced may be busy when this comes, so it is told the moment itself.
		char *end = "";
		double ago = argc > first + 2 ? strtod(argv[first + 2], &end) : 0;
		struct timespec now;
		clock_gettime(CLOCK_BOOTTIME, &now);
		long long ns = now.tv_sec * 1000000000LL + now.tv_nsec;
		if (*end || !(ago >= 0 && ago < 1e8)) {
			fprintf(stderr, "psl-spacectl: worn on|off [SECONDS]\n");
			return 2;
		}
		snprintf(at, sizeof(at), "%lld", ago * 1e9 < (double)ns ? ns - (long long)(ago * 1e9) : 0);
		argv = worn;
		argc = 3;
		first = 0;
	}
	// What follows "shell" is one text; everywhere else an argument with a blank would become two.
	const char *never = !strcmp(argv[first], "shell") ? "\r\n" : " \t\r\n";
	for (int i = first; i < argc; i++) {
		size_t n = strlen(argv[i]);
		if (len + n + 2 >= sizeof(line) || strpbrk(argv[i], never)) {
			fprintf(stderr, "psl-spacectl: argument too long or contains a blank\n");
			return 2;
		}
		memcpy(line + len, argv[i], n);
		len += n;
		line[len++] = i + 1 < argc ? ' ' : '\n';
	}
	struct sockaddr_un sa = {.sun_family = AF_UNIX};
	if (strlen(path) >= sizeof(sa.sun_path)) {
		fprintf(stderr, "psl-spacectl: socket path too long\n");
		return 2;
	}
	strcpy(sa.sun_path, path);
	int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
	// The daemon answers between two frames; with software rendering one frame can take a long time.
	struct timeval tv = {120, 0};
	if (fd < 0 || setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv)) != 0 ||
	    connect(fd, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
		fprintf(stderr, "psl-spacectl: cannot reach psl-spaced at %s\n", path);
		return 2;
	}
	if (write(fd, line, len) != (ssize_t)len) {
		fprintf(stderr, "psl-spacectl: cannot send the command\n");
		return 2;
	}
	char buf[8192], start[2] = "";
	size_t got = 0;
	for (ssize_t n; (n = read(fd, buf, sizeof(buf))) > 0; got += (size_t)n) {
		for (size_t i = 0; i < (size_t)n && got + i < sizeof(start); i++) {
			start[got + i] = buf[i];
		}
		fwrite(buf, 1, (size_t)n, stdout);
	}
	close(fd);
	if (got == 0) {
		fprintf(stderr, "psl-spacectl: no reply from psl-spaced\n");
		return 2;
	}
	return !memcmp(start, "OK", 2) ? 0 : 1;
}
