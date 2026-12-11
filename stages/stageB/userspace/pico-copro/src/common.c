/* common.c - paths, logging, time offset, RPC blob header. */
#include "pico_copro.h"
#include "internal.h"

#include <errno.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>

const char *pc_sysfs_root(void)
{
    const char *e = getenv("PICO_COPRO_SYSFS");
    return e && *e ? e : "/sys/class/literpc/";
}

const char *pc_dev_root(void)
{
    const char *e = getenv("PICO_COPRO_DEV");
    return e && *e ? e : "/dev/";
}

int pc_path(char *buf, size_t len, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, len, fmt, ap);
    va_end(ap);
    return (n < 0 || (size_t)n >= len) ? -ENAMETOOLONG : 0;
}

void pc_log(const char *fmt, ...)
{
    static int level = -1;
    if (level < 0) {
        const char *e = getenv("PICO_COPRO_DEBUG");
        level = e && *e && *e != '0';
    }
    if (!level)
        return;
    va_list ap;
    va_start(ap, fmt);
    fputs("[pico-copro] ", stderr);
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
}

/* ---- time ---- */

static _Atomic int64_t g_offset_ns;
static atomic_int g_has_offset;

void pc_time_set_offset(int64_t offset_ns)
{
    atomic_store(&g_offset_ns, offset_ns);
    atomic_store(&g_has_offset, 1);
}

int pc_time_has_offset(void)
{
    return atomic_load(&g_has_offset);
}

int64_t pc_time_vivian_to_host(int64_t vivian_ns)
{
    return vivian_ns + atomic_load(&g_offset_ns);
}

static _Atomic int64_t g_mcu_offset_ns;

void pc_time_set_mcu_offset(int64_t offset_ns)
{
    atomic_store(&g_mcu_offset_ns, offset_ns);
}

int64_t pc_time_mcu_to_host(int64_t mcu_ns)
{
    return mcu_ns + atomic_load(&g_mcu_offset_ns);
}

/* ---- RPC blob header ---- */

void pc_rpc_head_fill(void *buf, uint32_t total_len, uint32_t id, uint32_t cmd)
{
    uint8_t *b = buf;
    pc_put_le32(b + 0x0, PC_RPC_MAGIC);
    pc_put_le32(b + 0x4, total_len);
    pc_put_le32(b + 0x8, id);
    pc_put_le32(b + 0xc, cmd);
}

int pc_rpc_head_check(const void *buf, uint32_t len)
{
    if (len < sizeof(struct pc_rpc_head))
        return -EPROTO;
    if (pc_get_le32(buf) != PC_RPC_MAGIC)
        return -EBADMSG;
    if (pc_get_le32((const uint8_t *)buf + 4) > len)
        return -EMSGSIZE;
    return 0;
}
