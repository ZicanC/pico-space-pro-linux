/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: transcript v2 writer and symbol registry.
 * Specification: docs/device-spec.md section 14 (line format 14.1,
 * vocabulary 14.2, N3/N4/N6 helpers of 14.3). Format: vivian-log.h.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "vivian-log.h"

typedef struct VivianSym {
    char *name;
    uint64_t base;
    uint64_t size;
    uint64_t slot;
} VivianSym;

typedef struct VivianPendingRead {
    bool valid;
    char *stream;
    char *space;
    uint64_t off;
    unsigned size;
    uint64_t value;
    char *sym;
    char *val;
    uint64_t count;
    int64_t ns;         /* virtual time of the first read */
} VivianPendingRead;

struct VivianLog {
    FILE *f;            /* NULL: logging disabled */
    uint64_t seq;
    VivianLogConfig cfg;
    VivianPendingRead pend;
    GArray *syms;               /* VivianSym, newest last */
    GHashTable *ap_unknown;     /* uint64 addr -> k (1-based) */
    unsigned ap_unknown_next;
    GHashTable *apes;           /* uint32 AP endpoint address -> k */
    unsigned ape_next;
    GHashTable *once;           /* char* keys */
};

VivianLog *vivian_log_new(void)
{
    VivianLog *log = g_new0(VivianLog, 1);

    log->syms = g_array_new(false, true, sizeof(VivianSym));
    log->ap_unknown = g_hash_table_new_full(g_int64_hash, g_int64_equal,
                                            g_free, NULL);
    log->ap_unknown_next = 1;
    log->apes = g_hash_table_new(g_direct_hash, g_direct_equal);
    log->ape_next = 1;
    log->once = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
    return log;
}

bool vivian_log_open(VivianLog *log, const char *path,
                     const VivianLogConfig *cfg, Error **errp)
{
    vivian_log_close(log);
    log->seq = 0;
    log->cfg = *cfg;

    if (!path || !*path) {
        return true;
    }
    log->f = fopen(path, "w");
    if (!log->f) {
        error_setg_errno(errp, errno, "vivian-ep: cannot open transcript '%s'",
                         path);
        return false;
    }
    /* One write() per line, so a killed QEMU loses at most the current line. */
    setvbuf(log->f, NULL, _IOLBF, 0);
    fprintf(log->f, "# vivian-ep transcript v2: <seq> <cls> <stream> <event> "
            "[key=value ...] | <seq> A <stream> R|W <space>+<off> <size> "
            "<value> [sym=] [val=] [xN]\n");
    return true;
}

static void pend_clear(VivianPendingRead *p)
{
    g_free(p->stream);
    g_free(p->space);
    g_free(p->sym);
    g_free(p->val);
    memset(p, 0, sizeof(*p));
}

static void end_line(VivianLog *log, int64_t ns)
{
    if (log->cfg.vtime) {
        fprintf(log->f, " @%" PRId64, ns);
    }
    fputc('\n', log->f);
}

static void write_access(VivianLog *log, const char *stream, bool is_write,
                         const char *space, uint64_t off, unsigned size,
                         uint64_t value, const char *sym, const char *val,
                         uint64_t count, int64_t ns)
{
    if (size < 8) {
        value &= (1ULL << (size * 8)) - 1;
    }
    fprintf(log->f, "%" PRIu64 " A %s %c %s+0x%" PRIx64 " %u 0x%0*" PRIx64,
            log->seq++, stream, is_write ? 'W' : 'R', space, off, size,
            (int)(size * 2), value);
    if (sym && *sym) {
        fprintf(log->f, " sym=%s", sym);
    }
    if (val && *val) {
        fprintf(log->f, " val=%s", val);
    }
    if (count > 1) {
        fprintf(log->f, " x%" PRIu64, count);
    }
    end_line(log, ns);
}

void vivian_log_flush(VivianLog *log)
{
    VivianPendingRead *p = &log->pend;

    if (!p->valid) {
        return;
    }
    if (log->f) {
        write_access(log, p->stream, false, p->space, p->off, p->size,
                     p->value, p->sym, p->val, p->count, p->ns);
    }
    pend_clear(p);
}

void vivian_log_close(VivianLog *log)
{
    vivian_log_flush(log);
    if (log->f) {
        fclose(log->f);
        log->f = NULL;
    }
}

void vivian_log_free(VivianLog *log)
{
    guint i;

    if (!log) {
        return;
    }
    vivian_log_close(log);
    for (i = 0; i < log->syms->len; i++) {
        g_free(g_array_index(log->syms, VivianSym, i).name);
    }
    g_array_free(log->syms, true);
    g_hash_table_destroy(log->ap_unknown);
    g_hash_table_destroy(log->apes);
    g_hash_table_destroy(log->once);
    g_free(log);
}

bool vivian_log_enabled(const VivianLog *log)
{
    return log && log->f;
}

static int64_t now_ns(void)
{
    return qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
}

static bool same_str(const char *a, const char *b)
{
    return g_strcmp0(a && *a ? a : NULL, b && *b ? b : NULL) == 0;
}

void vivian_log_access(VivianLog *log, const char *stream, bool is_write,
                       const char *space, uint64_t off, unsigned size,
                       uint64_t value, const char *sym, const char *val)
{
    VivianPendingRead *p = &log->pend;

    if (!log->f) {
        return;
    }
    if (size < 8) {
        value &= (1ULL << (size * 8)) - 1;
    }
    if (!is_write && log->cfg.coalesce) {
        if (p->valid && p->off == off && p->size == size &&
            p->value == value && same_str(p->stream, stream) &&
            same_str(p->space, space) && same_str(p->sym, sym) &&
            same_str(p->val, val)) {
            p->count++;
            return;
        }
        vivian_log_flush(log);
        p->valid = true;
        p->stream = g_strdup(stream);
        p->space = g_strdup(space);
        p->off = off;
        p->size = size;
        p->value = value;
        p->sym = g_strdup(sym);
        p->val = g_strdup(val);
        p->count = 1;
        p->ns = log->cfg.vtime ? now_ns() : 0;
        return;
    }
    vivian_log_flush(log);
    write_access(log, stream, is_write, space, off, size, value, sym, val, 1,
                 log->cfg.vtime ? now_ns() : 0);
}

void vivian_log_eventv(VivianLog *log, char cls, const char *stream,
                       const char *event, const char *fmt, va_list ap)
{
    if (!log->f) {
        return;
    }
    vivian_log_flush(log);
    fprintf(log->f, "%" PRIu64 " %c %s %s", log->seq++, cls, stream, event);
    if (fmt && *fmt) {
        fputc(' ', log->f);
        vfprintf(log->f, fmt, ap);
    }
    end_line(log, log->cfg.vtime ? now_ns() : 0);
}

void vivian_log_event(VivianLog *log, char cls, const char *stream,
                      const char *event, const char *fmt, ...)
{
    va_list ap;

    va_start(ap, fmt);
    vivian_log_eventv(log, cls, stream, event, fmt, ap);
    va_end(ap);
}

bool vivian_log_once(VivianLog *log, const char *key)
{
    if (g_hash_table_contains(log->once, key)) {
        return false;
    }
    g_hash_table_add(log->once, g_strdup(key));
    return true;
}

void vivian_log_unimpl(VivianLog *log, const char *module, const char *what)
{
    g_autofree char *key = g_strdup_printf("unimpl:%s:%s", module, what);

    if (vivian_log_once(log, key)) {
        VLOG_X(log, VIVIAN_STREAM_MODEL, "unimplemented", "mod=%s fn=%s",
               module, what);
    }
}

const char *vivian_log_stream_ipc(VivianStr *b, int dom, int chan)
{
    g_snprintf(b->s, sizeof(b->s), "ipc.d%dc%d", dom, chan);
    return b->s;
}

const char *vivian_log_stream_lipc(VivianStr *b, uint32_t msg_id)
{
    g_snprintf(b->s, sizeof(b->s), "lipc.0x%08x", msg_id);
    return b->s;
}

const char *vivian_log_stream_rpmsg(VivianStr *b, uint32_t vaddr)
{
    g_snprintf(b->s, sizeof(b->s), "rpmsg.v0x%x", vaddr);
    return b->s;
}

/* ------------------------------------------------------------- symbols */

void vivian_log_sym_del(VivianLog *log, const char *name)
{
    guint i;

    for (i = 0; i < log->syms->len; i++) {
        VivianSym *s = &g_array_index(log->syms, VivianSym, i);
        if (!strcmp(s->name, name)) {
            g_free(s->name);
            g_array_remove_index(log->syms, i);
            return;
        }
    }
}

void vivian_log_sym_set(VivianLog *log, const char *name, uint64_t base,
                        uint64_t size, uint64_t slot)
{
    VivianSym s = {
        .name = g_strdup(name), .base = base, .size = size, .slot = slot,
    };

    vivian_log_sym_del(log, name);
    g_array_append_val(log->syms, s);
}

void vivian_log_sym_del_prefix(VivianLog *log, const char *prefix)
{
    guint i = 0;

    while (i < log->syms->len) {
        VivianSym *s = &g_array_index(log->syms, VivianSym, i);
        if (g_str_has_prefix(s->name, prefix)) {
            g_free(s->name);
            g_array_remove_index(log->syms, i);
        } else {
            i++;
        }
    }
}

/* newest matching symbol whose name starts with prefix, or NULL */
static const VivianSym *sym_find(VivianLog *log, const char *prefix,
                                 uint64_t addr)
{
    guint i;

    for (i = log->syms->len; i-- > 0;) {
        const VivianSym *s = &g_array_index(log->syms, VivianSym, i);
        if (g_str_has_prefix(s->name, prefix) && s->size &&
            addr >= s->base && addr - s->base < s->size) {
            return s;
        }
    }
    return NULL;
}

static const char *sym_fmt(const VivianSym *s, uint64_t addr, VivianStr *b)
{
    uint64_t off = addr - s->base;

    if (s->slot) {
        uint64_t idx = off / s->slot, rem = off % s->slot;
        if (rem) {
            g_snprintf(b->s, sizeof(b->s), "%s[%" PRIu64 "]+0x%" PRIx64,
                       s->name, idx, rem);
        } else {
            g_snprintf(b->s, sizeof(b->s), "%s[%" PRIu64 "]", s->name, idx);
        }
    } else if (off) {
        g_snprintf(b->s, sizeof(b->s), "%s+0x%" PRIx64, s->name, off);
    } else {
        g_snprintf(b->s, sizeof(b->s), "%s", s->name);
    }
    return b->s;
}

const char *vivian_log_ap_addr(VivianLog *log, uint64_t addr, VivianStr *b)
{
    const VivianSym *s;
    gpointer v;

    if (!addr) {
        g_snprintf(b->s, sizeof(b->s), "0x0");
        return b->s;
    }
    s = sym_find(log, "ap:", addr);
    if (s) {
        return sym_fmt(s, addr, b);
    }
    v = g_hash_table_lookup(log->ap_unknown, &addr);
    if (!v) {
        uint64_t *key = g_new(uint64_t, 1);
        *key = addr;
        v = GUINT_TO_POINTER(log->ap_unknown_next++);
        g_hash_table_insert(log->ap_unknown, key, v);
    }
    g_snprintf(b->s, sizeof(b->s), "ap:?%u", GPOINTER_TO_UINT(v));
    return b->s;
}

const char *vivian_log_bus_addr(VivianLog *log, uint64_t addr, VivianStr *b)
{
    const VivianSym *s = sym_find(log, "bar", addr);

    if (s) {
        return sym_fmt(s, addr, b);
    }
    g_snprintf(b->s, sizeof(b->s), "0x%" PRIx64, addr);
    return b->s;
}

unsigned vivian_log_ape(VivianLog *log, uint32_t ap_addr)
{
    gpointer v;

    if (ap_addr == 0) {
        return 0;
    }
    v = g_hash_table_lookup(log->apes, GUINT_TO_POINTER(ap_addr));
    if (!v) {
        v = GUINT_TO_POINTER(log->ape_next++);
        g_hash_table_insert(log->apes, GUINT_TO_POINTER(ap_addr), v);
    }
    return GPOINTER_TO_UINT(v);
}

/* -------------------------------------------------------- formatting */

char *vivian_log_fmt_words(const uint32_t *w, unsigned n)
{
    GString *s = g_string_new("w=[");
    unsigned i;

    for (i = 0; i < n; i++) {
        g_string_append_printf(s, "%s0x%x", i ? "," : "", w[i]);
    }
    g_string_append_c(s, ']');
    return g_string_free(s, false);
}

char *vivian_log_fmt_data(const void *buf, size_t len)
{
    const uint8_t *p = buf;
    size_t shown = MIN(len, (size_t)256), i;
    GString *s = g_string_sized_new(8 + 2 * shown + 16);

    g_string_append(s, "data=");
    for (i = 0; i < shown; i++) {
        g_string_append_printf(s, "%02x", p[i]);
    }
    if (len > shown) {
        g_autofree char *hex = g_compute_checksum_for_data(G_CHECKSUM_SHA256,
                                                           p, len);
        g_string_append_printf(s, " sha=%.8s", hex);
    }
    return g_string_free(s, false);
}

char *vivian_log_fmt_lsha(const void *buf, size_t len)
{
    const uint8_t *p = buf;
    g_autofree char *hex = NULL;

    if (len <= 256) {
        return g_strdup("");
    }
    hex = g_compute_checksum_for_data(G_CHECKSUM_SHA256, p + 8, len - 8);
    return g_strdup_printf(" lsha=%.8s", hex);
}
