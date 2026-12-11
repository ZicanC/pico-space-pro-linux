/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: test-hook registry and dispatcher.
 * Specification: docs/device-spec.md section 16 (entry points, command
 * table); interfaces and conventions: vivian-hooks.h.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"

typedef struct VivianHookCmd {
    char *word;
    VivianHookFn fn;
    void *opaque;
    char *usage;
} VivianHookCmd;

typedef struct VivianScenarioLine {
    int64_t ms;
    char *cmd;
} VivianScenarioLine;

struct VivianHooks {
    VivianEPState *s;
    GHashTable *cmds;           /* word -> VivianHookCmd */
    GArray *scenario;           /* VivianScenarioLine, sorted by time */
    guint next_line;
    QEMUTimer *timer;
};

struct VivianHookCtx {
    VivianHooks *h;
    char *word;
    VivianHookSrc src;
    VivianHookDoneFn done;
    void *opaque;
};

static const char *src_name(VivianHookSrc src)
{
    switch (src) {
    case VIVIAN_HOOK_SRC_SIMCTL: return "simctl";
    case VIVIAN_HOOK_SRC_SCENARIO: return "scenario";
    default: return "qmp";
    }
}

/* %XX-escape, at most 96 output characters of input (then "~"). */
static char *escape(const char *p, size_t len)
{
    GString *s = g_string_new(NULL);
    size_t i;

    for (i = 0; i < len && s->len < 96; i++) {
        unsigned char c = p[i];
        if (c > 0x20 && c < 0x7f && c != '%') {
            g_string_append_c(s, c);
        } else {
            g_string_append_printf(s, "%%%02X", c);
        }
    }
    if (i < len) {
        g_string_append_c(s, '~');
    }
    return g_string_free(s, false);
}

static void cmd_free(gpointer p)
{
    VivianHookCmd *c = p;

    g_free(c->word);
    g_free(c->usage);
    g_free(c);
}

VivianHooks *vivian_hooks_new(VivianEPState *s)
{
    VivianHooks *h = g_new0(VivianHooks, 1);

    h->s = s;
    h->cmds = g_hash_table_new_full(g_str_hash, g_str_equal, NULL, cmd_free);
    h->scenario = g_array_new(false, true, sizeof(VivianScenarioLine));
    return h;
}

void vivian_hooks_register(VivianHooks *h, const char *cmd, VivianHookFn fn,
                           void *opaque, const char *usage)
{
    VivianHookCmd *c = g_new0(VivianHookCmd, 1);

    assert(!g_hash_table_contains(h->cmds, cmd));
    c->word = g_strdup(cmd);
    c->fn = fn;
    c->opaque = opaque;
    c->usage = g_strdup(usage ? usage : "");
    g_hash_table_insert(h->cmds, c->word, c);
}

/* -------------------------------------------------------- completion */

VivianHookSrc vivian_hook_src(const VivianHookCtx *ctx)
{
    return ctx->src;
}

const char *vivian_hook_cmd(const VivianHookCtx *ctx)
{
    return ctx->word;
}

void vivian_hook_reply_data(VivianHookCtx *ctx, const void *data, size_t len)
{
    g_autofree char *esc = escape(data, len);

    VLOG_S(ctx->h->s->log, VIVIAN_STREAM_HOOK, "hook-done",
           "cmd=%s src=%s len=%zu reply=%s", ctx->word, src_name(ctx->src),
           len, esc);
    if (ctx->done) {
        ctx->done(ctx->opaque, data, len);
    }
    g_free(ctx->word);
    g_free(ctx);
}

void vivian_hook_reply(VivianHookCtx *ctx, const char *fmt, ...)
{
    va_list ap;
    g_autofree char *text = NULL;

    va_start(ap, fmt);
    text = g_strdup_vprintf(fmt, ap);
    va_end(ap);
    vivian_hook_reply_data(ctx, text, strlen(text));
}

void vivian_hook_reply_unimpl(VivianHookCtx *ctx, const char *module)
{
    vivian_log_unimpl(ctx->h->s->log, module, ctx->word);
    vivian_hook_reply(ctx, "unimplemented");
}

void vivian_hook_stub(void *opaque, VivianHookCtx *ctx, const char *args)
{
    vivian_hook_reply_unimpl(ctx, opaque ? opaque : "vivian-?");
}

/* ------------------------------------------------------------ dispatch */

void vivian_hooks_exec(VivianHooks *h, VivianHookSrc src, const char *line,
                       VivianHookDoneFn done, void *opaque)
{
    VivianHookCtx *ctx = g_new0(VivianHookCtx, 1);
    const char *sp, *args;
    VivianHookCmd *c;
    g_autofree char *esc = NULL;

    while (*line == ' ') {
        line++;
    }
    sp = strchr(line, ' ');
    ctx->h = h;
    ctx->word = sp ? g_strndup(line, sp - line) : g_strdup(line);
    ctx->src = src;
    ctx->done = done;
    ctx->opaque = opaque;
    args = sp ? sp + 1 : "";

    esc = escape(args, strlen(args));
    VLOG_S(h->s->log, VIVIAN_STREAM_HOOK, "hook", "cmd=%s src=%s args=%s",
           *ctx->word ? ctx->word : "-", src_name(src), esc);

    c = g_hash_table_lookup(h->cmds, ctx->word);
    if (!c) {
        vivian_hook_reply(ctx, "unknown");
        return;
    }
    c->fn(c->opaque, ctx, args);
}

/* --------------------------------------------------------- built-ins */

static void hook_echo(void *opaque, VivianHookCtx *ctx, const char *args)
{
    vivian_hook_reply_data(ctx, args, strlen(args));
}

static int cmp_word(gconstpointer a, gconstpointer b)
{
    return strcmp(*(char *const *)a, *(char *const *)b);
}

static void hook_help(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianHooks *h = opaque;
    g_autofree gpointer *keys = NULL;
    guint n, i;
    GString *s = g_string_new(NULL);

    keys = g_hash_table_get_keys_as_array(h->cmds, &n);
    qsort(keys, n, sizeof(*keys), cmp_word);
    for (i = 0; i < n; i++) {
        g_string_append_printf(s, "%s%s", i ? " " : "", (char *)keys[i]);
    }
    vivian_hook_reply_data(ctx, s->str, s->len);
    g_string_free(s, true);
}

/* --------------------------------------------------------- scenario */

static void scenario_arm(VivianHooks *h)
{
    VivianScenarioLine *l;

    if (h->next_line >= h->scenario->len) {
        return;
    }
    l = &g_array_index(h->scenario, VivianScenarioLine, h->next_line);
    timer_mod(h->timer, l->ms * SCALE_MS);
}

static void scenario_tick(void *opaque)
{
    VivianHooks *h = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    while (h->next_line < h->scenario->len) {
        VivianScenarioLine *l = &g_array_index(h->scenario,
                                               VivianScenarioLine,
                                               h->next_line);
        if (l->ms * SCALE_MS > now) {
            break;
        }
        h->next_line++;
        vivian_hooks_exec(h, VIVIAN_HOOK_SRC_SCENARIO, l->cmd, NULL, NULL);
    }
    scenario_arm(h);
}

static int cmp_line(gconstpointer a, gconstpointer b)
{
    const VivianScenarioLine *x = a, *y = b;

    return x->ms < y->ms ? -1 : x->ms > y->ms;
}

static bool scenario_load(VivianHooks *h, const char *path, Error **errp)
{
    g_autofree char *text = NULL;
    g_auto(GStrv) lines = NULL;
    GError *gerr = NULL;
    unsigned i;

    if (!g_file_get_contents(path, &text, NULL, &gerr)) {
        error_setg(errp, "vivian-ep: scenario '%s': %s", path, gerr->message);
        g_error_free(gerr);
        return false;
    }
    lines = g_strsplit(text, "\n", -1);
    for (i = 0; lines[i]; i++) {
        char *p = g_strstrip(lines[i]), *end;
        VivianScenarioLine l;
        long long ms;

        if (!*p || *p == '#') {
            continue;
        }
        ms = strtoll(p, &end, 10);
        if (end == p || ms < 0 || (*end != ' ' && *end != '\t')) {
            error_setg(errp, "vivian-ep: scenario '%s' line %u: expected "
                       "'<virtual ms> <command>'", path, i + 1);
            return false;
        }
        while (*end == ' ' || *end == '\t') {
            end++;
        }
        l.ms = ms;
        l.cmd = g_strdup(end);
        g_array_append_val(h->scenario, l);
    }
    /* stable: g_array_sort is not guaranteed stable, so sort an index */
    {
        guint n = h->scenario->len, j;
        GArray *sorted = g_array_sized_new(false, true,
                                           sizeof(VivianScenarioLine), n);
        for (j = 0; j < n; j++) {
            VivianScenarioLine *x = &g_array_index(h->scenario,
                                                   VivianScenarioLine, j);
            guint k = sorted->len;
            while (k > 0 && cmp_line(&g_array_index(sorted,
                                     VivianScenarioLine, k - 1), x) > 0) {
                k--;
            }
            g_array_insert_val(sorted, k, *x);
        }
        g_array_free(h->scenario, true);
        h->scenario = sorted;
    }
    return true;
}

bool vivian_hooks_realize(VivianHooks *h, Error **errp)
{
    vivian_hooks_register(h, "echo", hook_echo, h, "echo <text>: reply <text>");
    vivian_hooks_register(h, "help", hook_help, h, "help: list command words");

    h->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, scenario_tick, h);
    if (h->s->cfg.scenario && *h->s->cfg.scenario) {
        if (!scenario_load(h, h->s->cfg.scenario, errp)) {
            return false;
        }
        VLOG_S(h->s->log, VIVIAN_STREAM_HOOK, "scenario", "lines=%u",
               h->scenario->len);
        scenario_arm(h);
    }
    return true;
}

void vivian_hooks_reset(VivianHooks *h)
{
    /* the scenario runs on absolute virtual time and is not restarted */
}

void vivian_hooks_stop_timers(VivianHooks *h)
{
    if (h && h->timer) {
        timer_del(h->timer);
    }
}

void vivian_hooks_free(VivianHooks *h)
{
    guint i;

    if (!h) {
        return;
    }
    if (h->timer) {
        timer_free(h->timer);
    }
    for (i = 0; i < h->scenario->len; i++) {
        g_free(g_array_index(h->scenario, VivianScenarioLine, i).cmd);
    }
    g_array_free(h->scenario, true);
    g_hash_table_destroy(h->cmds);
    g_free(h);
}
