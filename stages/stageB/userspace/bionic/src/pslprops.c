/* SPDX-License-Identifier: MIT */
/*
 * pslprops.c - libpslprops.so, an LD_PRELOAD stand-in for bionic's __system_property_get in
 * the bionic root of userspace/bionic (the vendor lite_queue.so imports this function).
 *
 * The stage B guest has no Android property service and no /dev/__properties__ area. Bionic's
 * own __system_property_get then finds nothing and returns 0 with value = "" for every name.
 * This library returns exactly that, unless the name is listed in the file named by
 * PSL_PROPS_FILE ("name=value" lines, '#' comments; the value is cut to PROP_VALUE_MAX - 1 = 91
 * bytes like a real property). With PSL_PROPS_LOG set, every call appends one line
 *   get <name> -> <length> '<value>'
 * to that file, so a run shows which properties a vendor library asks for (black-box: nothing
 * is taken from the library itself). errno is preserved.
 *
 * Interposition: the bionic linker searches the preloaded libraries right after the main
 * program, before libc.so, for every symbol reference of the vendor libraries.
 */
#include "bmini.h"

#define PROP_VALUE_MAX 92
#define PROP_FILE_MAX  8192

/* value of "name" in the props file -> value (NUL-terminated), length; -1 if not listed */
static int lookup(const char *path, const char *name, char *value)
{
    static char buf[PROP_FILE_MAX + 1];
    size_t len = 0, nlen = strlen(name);
    ssize_t r;
    int fd = open(path, O_RDONLY | O_CLOEXEC);

    if (fd < 0)
        return -1;
    while (len < PROP_FILE_MAX && (r = read(fd, buf + len, PROP_FILE_MAX - len)) > 0)
        len += (size_t)r;
    close(fd);
    buf[len] = 0;

    for (char *line = buf; line < buf + len;) {
        char *end = line;
        while (end < buf + len && *end != '\n')
            end++;
        if (*line != '#' && (size_t)(end - line) > nlen && strncmp(line, name, nlen) == 0 &&
            line[nlen] == '=') {
            char *v = line + nlen + 1;
            size_t vlen = (size_t)(end - v);
            if (vlen > PROP_VALUE_MAX - 1)
                vlen = PROP_VALUE_MAX - 1;
            memcpy(value, v, vlen);
            value[vlen] = 0;
            return (int)vlen;
        }
        line = end + 1;
    }
    return -1;
}

static void log_call(const char *name, int len, const char *value)
{
    const char *path = getenv("PSL_PROPS_LOG");
    char line[96 + 2 * PROP_VALUE_MAX];
    int n, fd;

    if (!path || !*path)
        return;
    n = snprintf(line, sizeof line, "get %s -> %d '%s'\n", name, len, value);
    if (n <= 0)
        return;
    if ((size_t)n >= sizeof line)
        n = sizeof line - 1;
    fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (fd < 0)
        return;
    (void)!write(fd, line, (size_t)n);
    close(fd);
}

__attribute__((visibility("default")))
int __system_property_get(const char *name, char *value)
{
    int saved = errno, len = -1;
    const char *file = getenv("PSL_PROPS_FILE");

    if (file && *file && name)
        len = lookup(file, name, value);
    if (len < 0) {
        value[0] = 0;
        len = 0;
    }
    log_call(name ? name : "(null)", len, value);
    errno = saved;
    return len;
}
