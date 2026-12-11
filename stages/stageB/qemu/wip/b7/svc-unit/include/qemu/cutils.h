/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef SVCU_CUTILS_H
#define SVCU_CUTILS_H
int qemu_strtou64(const char *nptr, const char **endptr, int base, uint64_t *result);
#endif
