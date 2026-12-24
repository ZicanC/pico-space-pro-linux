// SPDX-License-Identifier: BSL-1.0
// util.c - small helpers (shell.h).
#define _GNU_SOURCE
#include "shell.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

void
copy_str(char *dst, size_t size, const char *src)
{
	size_t n = strlen(src);
	if (n >= size) {
		n = size - 1;
		// Not in the middle of a character.
		while (n > 0 && ((unsigned char)src[n] & 0xc0) == 0x80) {
			n--;
		}
	}
	memmove(dst, src, n);
	dst[n] = 0;
}

// The place of item in a comma separated list, or NULL.
static char *
list_place(const char *list, const char *item)
{
	size_t n = strlen(item);
	for (const char *p = list; n && *p;) {
		size_t len = strcspn(p, ",");
		if (len == n && !strncmp(p, item, n)) {
			return (char *)p;
		}
		p += len;
		p += *p == ',';
	}
	return NULL;
}

bool
list_has(const char *list, const char *item)
{
	return list_place(list, item) != NULL;
}

void
list_add(char *list, size_t size, const char *item)
{
	size_t have = strlen(list), n = strlen(item);
	if (!n || list_has(list, item) || have + n + 2 > size) {
		return;
	}
	if (have) {
		list[have++] = ',';
	}
	memcpy(list + have, item, n + 1);
}

void
list_remove(char *list, const char *item)
{
	char *p = list_place(list, item);
	if (!p) {
		return;
	}
	char *end = p + strlen(item);
	if (*end == ',') {
		end++;
	} else if (p > list) {
		p--; // the last one: the comma in front of it goes too
	}
	memmove(p, end, strlen(end) + 1);
}

void
config_path(char *out, size_t size, const char *name)
{
	const char *dir = getenv("XDG_CONFIG_HOME"), *home = getenv("HOME");
	out[0] = 0;
	if (dir && dir[0] == '/') {
		snprintf(out, size, "%s/psl-desktop/%s", dir, name);
	} else if (home && home[0] == '/') {
		snprintf(out, size, "%s/.config/psl-desktop/%s", home, name);
	}
}

char *
read_file(const char *path, size_t max)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		return NULL;
	}
	char *buf = malloc(max + 1);
	size_t n = 0;
	while (buf && n < max) {
		ssize_t got = read(fd, buf + n, max - n);
		if (got < 0 && errno == EINTR) {
			continue;
		}
		if (got <= 0) {
			if (got < 0) {
				free(buf);
				buf = NULL;
			}
			break;
		}
		n += (size_t)got;
	}
	close(fd);
	if (buf) {
		buf[n] = 0;
	}
	return buf;
}

// Without fsync: with a busy disk that takes seconds, in which the shell would do nothing else, not even give a key back that
// it has taken. After a power cut the file is the old one or the new one all the same: ext4 writes what is in a file that
// replaces another one before the rename (auto_da_alloc, the default).
bool
write_file(const char *path, const char *text)
{
	char tmp[512];
	if (snprintf(tmp, sizeof(tmp), "%s.new", path) >= (int)sizeof(tmp)) {
		return false;
	}
	// The directories above it.
	for (char *p = tmp + 1; (p = strchr(p, '/')); p++) {
		*p = 0;
		mkdir(tmp, 0755);
		*p = '/';
	}
	int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
	if (fd < 0) {
		return false;
	}
	size_t n = strlen(text), done = 0;
	while (done < n) {
		ssize_t got = write(fd, text + done, n - done);
		if (got < 0 && errno == EINTR) {
			continue;
		}
		if (got <= 0) {
			break;
		}
		done += (size_t)got;
	}
	bool ok = close(fd) == 0 && done == n;
	ok = ok && rename(tmp, path) == 0;
	if (!ok) {
		unlink(tmp);
	}
	return ok;
}
