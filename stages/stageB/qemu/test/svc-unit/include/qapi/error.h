/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef SVCU_ERROR_H
#define SVCU_ERROR_H
#include "qemu/osdep.h"
struct Error {
    char *msg;
};
void error_setg_internal(Error **errp, const char *fmt, ...) G_GNUC_PRINTF(2, 3);
#define error_setg(errp, ...) error_setg_internal(errp, __VA_ARGS__)
#define error_setg_errno(errp, err, fmt, ...) \
    error_setg_internal(errp, fmt ": %s", ##__VA_ARGS__, strerror(err))
void error_free(Error *err);
#endif
