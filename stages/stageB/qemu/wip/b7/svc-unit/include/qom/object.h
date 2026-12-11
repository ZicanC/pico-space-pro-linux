/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef SVCU_OBJECT_H
#define SVCU_OBJECT_H
typedef struct Object {
    int dummy;
} Object;
#define OBJECT(o) ((Object *)(o))
#define OBJECT_DECLARE_SIMPLE_TYPE(T, M) \
    static inline T *M(void *o) { return (T *)o; }
#endif
