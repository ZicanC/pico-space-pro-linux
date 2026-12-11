/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: time-sync peer.
 * Specification: docs/b8-timesync-spec.md section 2 (message), 5.1 (peer),
 * 5.2 (synthetic clock), 5.3 (hooks); notes: docs/b8-model.md.
 * Interface: vivian-tsync.h.
 *
 * A pulse is "latched" (seq, tick, vts, mcu_off recorded in the 16-entry
 * history, seq incremented) and its message is sent at T + tsync-ipc-delay
 * through vivian_ipc_send() on (4,5). "tsync arm" pulses latch from a timer
 * at their absolute time T_k; "tsync pulse" latches at once for the future
 * time T = now + delay, so that its reply can carry seq and tick. Nothing
 * is sent while the link is not up or after "tsync ipc off". seq survives
 * link cycles; QEMU reset and "tsync reset" clear it.
 *
 * Transcript (stream tsync; numbers hex):
 *   S tsync pulse seq= tick= vts= mcu_off= [src=arm|hook]
 *   S tsync tsync op=on|off|reset|arm t0= period= count=
 *   X tsync tsync-nosend seq= why=link|ipc-off|err<n>
 * The message itself appears as the usual ipc-rx / MSI lines of vivian-ipc.
 * Hook (decimal numbers in arguments and replies):
 *   tsync on|off                         "ok"
 *   tsync arm <t0_ms> <period_ms> <count>  "ok" / "late" / "off"
 *   tsync pulse [delay_us]               "ok <seq> <tick>" / "off"
 *   tsync get <seq> | tsync last         "ok <seq> <tick> <vts> <mcu_off>" /
 *                                        "none"
 *   tsync now                            "ok <cnt(now)>"
 *   tsync set v0|ppm|mcu-off|ipc-delay <value>   "ok"
 *   tsync ipc on|off                     "ok"
 *   tsync reset                          "ok"
 *   anything else                        "unknown"
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "qemu/host-utils.h"
#include "hw/core/cpu.h"
#include "qom/object.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-ipc.h"
#include "vivian-tsync.h"

#define MOD "vivian-tsync"

typedef struct TsPulse {
    uint32_t seq;
    uint64_t tick;
    uint64_t vts;
    int64_t mcu_off;
    int64_t send_at;            /* virtual ns; pending list only */
} TsPulse;

struct VivianTsync {
    VivianEPState *s;
    bool realized;
    bool enabled;
    bool ipc_on;
    uint32_t seq;
    int64_t v0, mcu_off;
    int32_t ppm;
    int64_t ipc_delay_ns;
    uint64_t period;            /* counter period in ns, 0 = not resolved */
    TsPulse hist[VIVIAN_TSYNC_HISTORY];
    unsigned hist_n;            /* pulses latched since the last reset */
    GArray *pending;            /* TsPulse, sorted by send_at */
    QEMUTimer *send_timer;
    /* tsync arm */
    QEMUTimer *arm_timer;
    int64_t arm_t0, arm_period;
    uint32_t arm_count, arm_k;
    bool armed;
};

/* ------------------------------------------------------------- clock */

static uint64_t ts_period(VivianTsync *ts)
{
    if (!ts->period) {
        uint64_t p = ts->s->cfg.tsync_cnt_period;

        if (!p && first_cpu &&
            object_property_find(OBJECT(first_cpu), "cntfrq")) {
            uint64_t hz = object_property_get_uint(OBJECT(first_cpu),
                                                   "cntfrq", NULL);

            /* same rounding as the CPU's generic timer */
            p = hz && hz < NANOSECONDS_PER_SECOND
                ? NANOSECONDS_PER_SECOND / hz : 1;
        }
        ts->period = p ? p : 1;
    }
    return ts->period;
}

static uint64_t ts_cnt(VivianTsync *ts, int64_t t_ns)
{
    return (uint64_t)t_ns / ts_period(ts);
}

static uint64_t ts_vclock_of_tick(VivianTsync *ts, uint64_t tick)
{
    uint64_t q = tick * 625 / 12;
    uint64_t d = muldiv64(q, (uint32_t)ABS(ts->ppm), 1000000);

    return (uint64_t)ts->v0 + q + (ts->ppm < 0 ? -d : d);
}

bool vivian_tsync_vclock(VivianTsync *ts, int64_t t_ns, uint64_t *vts)
{
    if (!ts || !ts->realized || !ts->enabled) {
        return false;
    }
    *vts = ts_vclock_of_tick(ts, ts_cnt(ts, t_ns));
    return true;
}

/* ------------------------------------------------------------ pulses */

static void ts_send(VivianTsync *ts, const TsPulse *p)
{
    uint32_t w[6] = {
        VIVIAN_MSGID_TSYNC, p->seq, (uint32_t)p->vts, (uint32_t)(p->vts >> 32),
        (uint32_t)p->mcu_off, (uint32_t)((uint64_t)p->mcu_off >> 32),
    };
    const char *why = NULL;
    g_autofree char *err = NULL;
    int r;

    if (!ts->ipc_on) {
        why = "ipc-off";
    } else if (vivian_link_state(ts->s) != VIVIAN_LINK_UP) {
        why = "link";
    } else {
        r = vivian_ipc_send(ts->s->ipc, VIVIAN_TSYNC_CHAN, w, 6);
        if (r < 0) {
            why = err = g_strdup_printf("err%d", -r);
        }
    }
    if (why) {
        VLOG_X(ts->s->log, VIVIAN_STREAM_TSYNC, "tsync-nosend",
               "seq=0x%x why=%s", p->seq, why);
    }
}

static void ts_send_rearm(VivianTsync *ts)
{
    if (ts->pending->len) {
        timer_mod(ts->send_timer,
                  g_array_index(ts->pending, TsPulse, 0).send_at);
    } else {
        timer_del(ts->send_timer);
    }
}

static void ts_send_tick(void *opaque)
{
    VivianTsync *ts = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    while (ts->pending->len &&
           g_array_index(ts->pending, TsPulse, 0).send_at <= now) {
        TsPulse p = g_array_index(ts->pending, TsPulse, 0);

        g_array_remove_index(ts->pending, 0);
        ts_send(ts, &p);
    }
    ts_send_rearm(ts);
}

/* Latches the pulse of virtual time t and queues its message. */
static const TsPulse *ts_latch(VivianTsync *ts, int64_t t, const char *src)
{
    TsPulse *h = &ts->hist[ts->hist_n % VIVIAN_TSYNC_HISTORY];
    TsPulse p = { .seq = ts->seq++, .mcu_off = ts->mcu_off };
    guint i;

    p.tick = ts_cnt(ts, t);
    p.vts = ts_vclock_of_tick(ts, p.tick);
    p.send_at = t + ts->ipc_delay_ns;
    *h = p;
    ts->hist_n++;
    VLOG_S(ts->s->log, VIVIAN_STREAM_TSYNC, "pulse", "seq=0x%x tick=0x%" PRIx64
           " vts=0x%" PRIx64 " mcu_off=0x%" PRIx64 " src=%s", p.seq, p.tick,
           p.vts, (uint64_t)p.mcu_off, src);
    for (i = 0; i < ts->pending->len &&
         g_array_index(ts->pending, TsPulse, i).send_at <= p.send_at; i++) {
        /* keep the list sorted, equal times in latch order */
    }
    g_array_insert_val(ts->pending, i, p);
    ts_send_rearm(ts);
    return h;
}

static void ts_arm_tick(void *opaque)
{
    VivianTsync *ts = opaque;

    if (!ts->armed || !ts->enabled) {
        return;
    }
    ts_latch(ts, ts->arm_t0 + (int64_t)ts->arm_k * ts->arm_period, "arm");
    if (++ts->arm_k < ts->arm_count) {
        timer_mod(ts->arm_timer,
                  ts->arm_t0 + (int64_t)ts->arm_k * ts->arm_period);
    } else {
        ts->armed = false;
    }
}

static void ts_cancel(VivianTsync *ts)
{
    timer_del(ts->arm_timer);
    timer_del(ts->send_timer);
    ts->armed = false;
    g_array_set_size(ts->pending, 0);
}

static void ts_clear(VivianTsync *ts)
{
    ts->seq = 0;
    ts->hist_n = 0;
    memset(ts->hist, 0, sizeof(ts->hist));
}

static const TsPulse *ts_find(VivianTsync *ts, uint32_t seq)
{
    unsigned i, n = MIN(ts->hist_n, (unsigned)VIVIAN_TSYNC_HISTORY);

    for (i = 0; i < n; i++) {
        if (ts->hist[i].seq == seq) {
            return &ts->hist[i];
        }
    }
    return NULL;
}

/* -------------------------------------------------------------- hook */

static void ts_reply_pulse(VivianHookCtx *ctx, const TsPulse *p)
{
    if (p) {
        vivian_hook_reply(ctx, "ok %u %" PRIu64 " %" PRIu64 " %" PRId64,
                          p->seq, p->tick, p->vts, p->mcu_off);
    } else {
        vivian_hook_reply(ctx, "none");
    }
}

static void hook_tsync(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianTsync *ts = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    char sub[16] = "", a1[32] = "", a2[32] = "", a3[32] = "";
    int n = sscanf(args, "%15s %31s %31s %31s", sub, a1, a2, a3);

    if (n == 1 && (!strcmp(sub, "on") || !strcmp(sub, "off"))) {
        bool on = !strcmp(sub, "on");

        if (on != ts->enabled) {
            ts->enabled = on;
            if (!on) {
                ts_cancel(ts);
            }
            VLOG_S(ts->s->log, VIVIAN_STREAM_TSYNC, "tsync", "op=%s", sub);
        }
        vivian_hook_reply(ctx, "ok");
    } else if (n == 4 && !strcmp(sub, "arm")) {
        int64_t t0 = g_ascii_strtoll(a1, NULL, 10) * SCALE_MS;
        int64_t per = g_ascii_strtoll(a2, NULL, 10) * SCALE_MS;
        uint64_t cnt = g_ascii_strtoull(a3, NULL, 10);

        if (!ts->enabled) {
            vivian_hook_reply(ctx, "off");
        } else if (t0 < 0 || per <= 0 || cnt == 0 || cnt > UINT32_MAX) {
            vivian_hook_reply(ctx, "unknown");
        } else if (t0 <= now) {
            vivian_hook_reply(ctx, "late");
        } else {
            ts->arm_t0 = t0;
            ts->arm_period = per;
            ts->arm_count = cnt;
            ts->arm_k = 0;
            ts->armed = true;
            timer_mod(ts->arm_timer, t0);
            VLOG_S(ts->s->log, VIVIAN_STREAM_TSYNC, "tsync", "op=arm "
                   "t0=0x%" PRIx64 " period=0x%" PRIx64 " count=0x%x",
                   (uint64_t)t0, (uint64_t)per, ts->arm_count);
            vivian_hook_reply(ctx, "ok");
        }
    } else if ((n == 1 || n == 2) && !strcmp(sub, "pulse")) {
        int64_t delay = n == 2 ? g_ascii_strtoll(a1, NULL, 10) : 1000;

        if (!ts->enabled) {
            vivian_hook_reply(ctx, "off");
        } else if (delay < 0 || delay > 60 * 1000000LL) {
            vivian_hook_reply(ctx, "unknown");
        } else {
            const TsPulse *p = ts_latch(ts, now + delay * SCALE_US, "hook");

            vivian_hook_reply(ctx, "ok %u %" PRIu64, p->seq, p->tick);
        }
    } else if (n == 2 && !strcmp(sub, "get")) {
        ts_reply_pulse(ctx, ts_find(ts, g_ascii_strtoull(a1, NULL, 10)));
    } else if (n == 1 && !strcmp(sub, "last")) {
        ts_reply_pulse(ctx, ts->hist_n ? ts_find(ts, ts->seq - 1) : NULL);
    } else if (n == 1 && !strcmp(sub, "now")) {
        vivian_hook_reply(ctx, "ok %" PRIu64, ts_cnt(ts, now));
    } else if (n == 3 && !strcmp(sub, "set")) {
        int64_t v = g_ascii_strtoll(a2, NULL, 10);
        bool ok = true;

        if (!strcmp(a1, "v0")) {
            ts->v0 = v;
        } else if (!strcmp(a1, "ppm") && v >= -1000000 && v <= 1000000) {
            ts->ppm = v;
        } else if (!strcmp(a1, "mcu-off")) {
            ts->mcu_off = v;
        } else if (!strcmp(a1, "ipc-delay") && v >= 0 && v <= 10000000) {
            ts->ipc_delay_ns = v * SCALE_US;
        } else {
            ok = false;
        }
        vivian_hook_reply(ctx, ok ? "ok" : "unknown");
    } else if (n == 2 && !strcmp(sub, "ipc") &&
               (!strcmp(a1, "on") || !strcmp(a1, "off"))) {
        ts->ipc_on = !strcmp(a1, "on");
        vivian_hook_reply(ctx, "ok");
    } else if (n == 1 && !strcmp(sub, "reset")) {
        ts_cancel(ts);
        ts_clear(ts);
        VLOG_S(ts->s->log, VIVIAN_STREAM_TSYNC, "tsync", "op=reset");
        vivian_hook_reply(ctx, "ok");
    } else {
        vivian_hook_reply(ctx, "unknown");
    }
}

/* ---------------------------------------------------------- lifecycle */

VivianTsync *vivian_tsync_new(VivianEPState *s)
{
    VivianTsync *ts = g_new0(VivianTsync, 1);

    ts->s = s;
    ts->pending = g_array_new(false, true, sizeof(TsPulse));
    return ts;
}

bool vivian_tsync_realize(VivianTsync *ts, Error **errp)
{
    VivianConfig *c = &ts->s->cfg;

    if (c->tsync_ppm < -1000000 || c->tsync_ppm > 1000000 ||
        c->tsync_ipc_delay_us > 10000000) {
        error_setg(errp, "vivian-ep: tsync-ppm must be within +-1000000 and "
                   "tsync-ipc-delay <= 10000000 us");
        return false;
    }
    ts->send_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, ts_send_tick, ts);
    ts->arm_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, ts_arm_tick, ts);
    vivian_hooks_register(ts->s->hooks, "tsync", hook_tsync, ts,
                          "tsync on|off|arm|pulse|get|last|now|set|ipc|reset: "
                          "time-sync peer");
    ts->realized = true;
    return true;
}

void vivian_tsync_stop_timers(VivianTsync *ts)
{
    if (ts && ts->realized) {
        timer_del(ts->arm_timer);
        timer_del(ts->send_timer);
    }
}

void vivian_tsync_reset(VivianTsync *ts)
{
    VivianConfig *c = &ts->s->cfg;

    if (!ts->realized) {
        return;
    }
    ts_cancel(ts);
    ts_clear(ts);
    ts->enabled = c->tsync;
    ts->ipc_on = true;
    ts->v0 = c->tsync_v0;
    ts->ppm = c->tsync_ppm;
    ts->mcu_off = c->tsync_mcu_off;
    ts->ipc_delay_ns = (int64_t)c->tsync_ipc_delay_us * SCALE_US;
}

void vivian_tsync_free(VivianTsync *ts)
{
    if (!ts) {
        return;
    }
    if (ts->send_timer) {
        timer_free(ts->send_timer);
        timer_free(ts->arm_timer);
    }
    g_array_free(ts->pending, true);
    g_free(ts);
}
