/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: sensor_vivian_svr.
 * Specification: docs/b8-sensor-spec.md section 2 (wire format, queues,
 * event layouts), section 4 (synthetic data, hooks, fault names); model
 * notes and transcript records: docs/b8-model.md.
 * Interface: vivian-svc-sensor.h.
 *
 * Clients: up to 32 slots, client_id = 1 + slot (lowest free), chl_id = 1
 * (normal channel, imu_raw_q) or 2 (is_flick channel, flick_data_q). A type
 * is "enabled" while at least one client holds a non-zero rate for it; the
 * rate and the parameter words used for the data are those of the last
 * CONFIG of that type (last non-zero rate). Sample number n and timestamp
 * of every type of a queue restart (n = 0, ts = TS0) when the number of
 * clients of that queue goes 0 -> 1, at device reset and at link down.
 * Link down drops every client and enable state; the queues stay.
 *
 * Transcript (RPC lines on the server stream rpmsg.v0x<svc addr>, data on
 * stream lq; numbers hex, results decimal):
 *   S .. sns op=open len= elem_cnt= is_ap= inst=<esc> lq=<esc> e_sz= is_ddr=
 *        is_flick= chl= client= q=<name|-> res=<d> [fault=<name>]
 *   S .. sns op=config len= chl= type= client= rate= p=[0x..,0x..,0x..,0x..]
 *        res=<d> [fault=<name>]
 *   S .. sns op=close len= chl= is_flick= client= res=<d> [fault=<name>]
 *   S .. sns op=unhandled cmd= len= res=-1
 *   S .. sns op=link-drop clients=
 *   X .. sns-bad-request len= magic= w8= cmd= why=header|short
 *   S lq sns-emit type= n= q=<name> slot=           (hooks, one per event)
 *   B lq sns-emit type= n= q=<name> slot= src=timer (timer mode, n < 4 and
 *                                                    every 1000th)
 *   B lq sns-timer op=start|stop
 * Hooks:
 *   sensor-emit <t>[,<t>..] <rounds>  one event per listed type per round;
 *        "ok <events>" / "not-enabled <t>" / "no-queue" / "too-many" (> 64
 *        events for one queue) / "error" / "unknown"
 *   sensor-burst <t> <count>          one type, count <= 1024; same replies
 *   sensor-fault <name> [value]       "ok" / "unknown"; one-shot faults, used
 *        up by the next matching request:
 *          open-result <v>       OPEN fails: result v, no name, no client
 *          open-result-only <v>  OPEN succeeds but the result word is v
 *          open-client-id <v>    OPEN succeeds, reply carries client_id v
 *          open-name-raw         OPEN reply name without NUL (32 bytes)
 *          imu-esz <n>           imu_raw_q registered with e_sz n
 *          config-result <v>     CONFIG not applied, result v
 *          drop-reply open|config|close   request ignored, no reply
 *        persistent: ns-hide on|off (name removed from / restored to the
 *        V-side name table); "clear" drops every pending one-shot fault
 *   sensor-state                      text dump (clients, enabled types)
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "qemu/bswap.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-literpc.h"
#include "vivian-lq.h"
#include "vivian-svc-sensor.h"

#define MOD "vivian-svc-sensor"

#define SNS_HDR_LEN         16
#define SNS_Q_IMU           0
#define SNS_Q_FLICK         1
#define SNS_TIMER_MIN_NS    100000      /* timer mode: at most 10 kHz/type */
#define SNS_RATE_UNIT       1024000000000ULL    /* ns * (Hz * 1024) */

typedef struct SnsClient {
    bool used;
    bool flick;
    uint64_t rate[VIVIAN_SNS_NTYPES];
} SnsClient;

typedef struct SnsType {
    uint64_t n;                 /* sample number of the next event */
    uint64_t ts;                /* timestamp of the next event */
    uint64_t rate;              /* last non-zero rate (Hz * 1024) */
    uint32_t p[4];              /* parameter words of the last CONFIG */
    int64_t due;                /* timer mode: next production time */
} SnsType;

typedef struct SnsFaults {
    bool open_result, open_result_only, open_client_id, open_name_raw;
    bool imu_esz, config_result;
    bool drop[4];               /* by command number */
    int32_t open_result_val, open_result_only_val, open_client_id_val;
    int32_t config_result_val;
    uint32_t imu_esz_val;
} SnsFaults;

struct VivianSensor {
    VivianEPState *s;
    bool realized;
    bool timer_mode;            /* property sensor-run=timer */
    bool flick_ap;              /* property sensor-flick=ap */
    SnsClient cl[VIVIAN_SNS_MAX_CLIENTS];
    SnsType ty[VIVIAN_SNS_NTYPES];
    bool q_ready[2];            /* queue registered by an OPEN */
    SnsFaults f;
    bool ns_hidden;
    uint32_t ns_saved;
    QEMUTimer *timer;
    bool timer_running;
    Notifier link_notifier;
};

/* ------------------------------------------------------------ helpers */

static const char *sns_stream(VivianSensor *sn, VivianStr *st)
{
    return vivian_log_stream_rpmsg(st, sn->s->cfg.svc_addr_sensor);
}

static char *sns_esc(const uint8_t *p, size_t max)
{
    GString *s = g_string_new(NULL);
    size_t i, n = strnlen((const char *)p, max);

    for (i = 0; i < n; i++) {
        unsigned char c = p[i];
        if (c > 0x20 && c < 0x7f && c != '%') {
            g_string_append_c(s, c);
        } else {
            g_string_append_printf(s, "%%%02X", c);
        }
    }
    if (!s->len) {
        g_string_append_c(s, '-');
    }
    return g_string_free(s, false);
}

static int sns_queue_of(unsigned type)
{
    return type == 13 || type == 14 ? SNS_Q_FLICK : SNS_Q_IMU;
}

static const char *sns_qname(int q)
{
    return q == SNS_Q_FLICK ? VIVIAN_SNS_FLICK_Q : VIVIAN_SNS_IMU_Q;
}

static uint32_t sns_qesz(int q)
{
    return q == SNS_Q_FLICK ? VIVIAN_SNS_FLICK_ESZ : VIVIAN_SNS_IMU_ESZ;
}

static bool sns_enabled(VivianSensor *sn, unsigned type)
{
    unsigned i;

    for (i = 0; i < VIVIAN_SNS_MAX_CLIENTS; i++) {
        if (sn->cl[i].used && sn->cl[i].rate[type]) {
            return true;
        }
    }
    return false;
}

static unsigned sns_count(VivianSensor *sn, int flick)
{
    unsigned i, n = 0;

    for (i = 0; i < VIVIAN_SNS_MAX_CLIENTS; i++) {
        n += sn->cl[i].used && (flick < 0 || sn->cl[i].flick == !!flick);
    }
    return n;
}

unsigned vivian_sns_clients(VivianSensor *sn)
{
    return sns_count(sn, -1);
}

/* New session on queue q: sample numbers and timestamps restart. */
static void sns_restart_types(VivianSensor *sn, int q)
{
    unsigned t;

    for (t = 0; t < VIVIAN_SNS_NTYPES; t++) {
        if (q < 0 || sns_queue_of(t) == q) {
            sn->ty[t].n = 0;
            sn->ty[t].ts = VIVIAN_SNS_TS0;
            if (q < 0) {
                sn->ty[t].rate = 0;
                memset(sn->ty[t].p, 0, sizeof(sn->ty[t].p));
                sn->ty[t].due = 0;
            }
        }
    }
}

static uint64_t sns_period(const SnsType *ty)
{
    return ty->rate ? SNS_RATE_UNIT / ty->rate : 0;
}

/* ------------------------------------------------ synthetic events */

static void sns_f32(uint8_t *p, float v)
{
    uint32_t u;

    memcpy(&u, &v, sizeof(u));
    stl_le_p(p, u);
}

static void sns_s16x3(uint8_t *p, int64_t a, int64_t b, int64_t c)
{
    stw_le_p(p, (uint16_t)a);
    stw_le_p(p + 2, (uint16_t)b);
    stw_le_p(p + 4, (uint16_t)c);
}

/* Layout B (types 6 / 10) from +0x19: gyro, accel, temp, count, frame. */
static void sns_layout_b(uint8_t *e, uint64_t k, uint64_t ts)
{
    stw_le_p(e + 0x25, (uint16_t)(k % 64));
    e[0x27] = k & 0xff;
    e[0x28] = (k + 1) & 0xff;
    e[0x29] = 0;
    stq_le_p(e + 0x2a, ts - 500000);
}

/* One event of type t, sample n, timestamp ts (spec 4.2 / 4.3); e is zeroed
 * and holds sns_qesz(queue) bytes. */
static void sns_build(const SnsType *ty, unsigned t, uint8_t *e)
{
    int64_t n = (int64_t)ty->n;     /* formulas use small moduli of n */
    uint64_t un = ty->n, ts = ty->ts;
    unsigned i;

    stl_le_p(e + 0x00, 1);
    stl_le_p(e + 0x08, t);
    stq_le_p(e + 0x10, ts);
    switch (t) {
    case 1:
        sns_f32(e + 0x18, (float)((int)(un % 64) - 32) * 0.25f);
        sns_f32(e + 0x1c, 9.75f);
        sns_f32(e + 0x20, -0.5f * (float)(un % 8));
        sns_f32(e + 0x24, 25.0f + 0.125f * (float)(un % 16));
        stq_le_p(e + 0x30, un + 1);
        break;
    case 2:
        sns_f32(e + 0x18, (float)((int)(un % 128) - 64) * 0.015625f);
        sns_f32(e + 0x1c, (float)((int)((3 * un) % 128) - 64) * 0.0078125f);
        sns_f32(e + 0x20, 0.5f);
        sns_f32(e + 0x24, 25.0f + 0.125f * (float)(un % 16));
        stq_le_p(e + 0x30, un + 1);
        break;
    case 3:
        sns_f32(e + 0x18, 20.0f + 0.5f * (float)(un % 32));
        sns_f32(e + 0x1c, -10.0f - 0.25f * (float)(un % 16));
        sns_f32(e + 0x20, 40.0f);
        stq_le_p(e + 0x30, un + 1);
        break;
    case 6: {
        int64_t k = n / 2;

        e[0x18] = 1 + (un % 2);
        sns_s16x3(e + 0x19, (3 * k) % 2001 - 1000, -(k % 501), 250);
        sns_s16x3(e + 0x1f, k % 257 - 128, 2048, -((5 * k) % 1001));
        sns_layout_b(e, (uint64_t)k, ts);
        break;
    }
    case 10:
        e[0x18] = 1;
        sns_s16x3(e + 0x19, (7 * n) % 2001 - 1000, n % 301, -125);
        sns_s16x3(e + 0x1f, -(n % 129), n % 65 - 32, 2048);
        sns_layout_b(e, un, ts);
        break;
    case 7:
        e[0x18] = 1;
        e[0x1a] = (un + 1) & 0xff;
        stq_le_p(e + 0x1c, ts - 500000);
        sns_s16x3(e + 0x28, (3 * n) % 2001 - 1000, -(n % 501), 250);
        sns_s16x3(e + 0x2e, n % 257 - 128, 2048, -((5 * n) % 1001));
        sns_s16x3(e + 0x34, 32768 + n % 512, 32768 - n % 256, 33000);
        stw_le_p(e + 0x3a, (uint16_t)(un % 64));
        break;
    case 8:
        e[0x18] = 1;
        e[0x28] = un & 0xff;
        e[0x29] = (un >> 8) & 0xff;
        break;
    case 9:
    case 15:
        e[0x18] = 1;
        e[0x19] = un & 0xff;
        e[0x1a] = (un >> 8) & 0xff;
        stq_le_p(e + 0x1c, ts);
        break;
    case 11:
        stw_le_p(e + 0x18, ty->p[1] & 0xffff);
        stw_le_p(e + 0x1a, ty->p[1] >> 16);
        stw_le_p(e + 0x1c, ty->p[2] & 0xffff);
        for (i = 0; i < 13; i++) {
            stw_le_p(e + 0x30 + 2 * i, (uint16_t)(1000 * (i + 1) + un));
        }
        break;
    case 12:
        stl_le_p(e + 0x0c, 10);
        for (i = 0; i < 10; i++) {
            uint8_t *sp = e + 0x18 + 10 * i;
            uint64_t sidx = 10 * un + i;

            stw_le_p(sp + 0, (uint16_t)(2048 + (37 * sidx) % 1024));
            stw_le_p(sp + 2, ty->p[0] & 0xffff);
            stw_le_p(sp + 4, ty->p[0] >> 16);
        }
        break;
    case 13:
        stl_le_p(e + 0x18, (uint32_t)(2700 + un % 3800));
        stl_le_p(e + 0x1c, (uint32_t)(un % 1000));
        for (i = 0x30; i < 0x1364; i++) {
            e[i] = (uint8_t)(7 * i + un);
        }
        sns_f32(e + 0x1364, 0.25f);
        sns_f32(e + 0x1368, 0.5f);
        sns_f32(e + 0x136c, 0.75f);
        break;
    case 14:
        stl_le_p(e + 0x18, (uint32_t)(un % 2));
        stl_le_p(e + 0x1c, (uint32_t)(100 + 20 * (un % 2)));
        sns_f32(e + 0x20, 0.125f * (float)(un % 8));
        stq_le_p(e + 0x28, ts - 1000000);
        for (i = 0x30; i < 0x1364; i++) {
            e[i] = (uint8_t)(11 * i + un);
        }
        break;
    default:
        break;                  /* common header only */
    }
}

typedef struct SnsEmitted {
    uint8_t type;
    uint64_t n;
} SnsEmitted;

/*
 * Produces rounds x types[] events in one go (the guest does not run in
 * between). Returns the event count, -ENOENT (queue missing), -EIO; the
 * caller has checked that every type is enabled.
 */
static int sns_produce(VivianSensor *sn, const unsigned *types,
                       unsigned ntypes, unsigned rounds, bool from_timer)
{
    VivianLQ *lq = sn->s->lq;
    GByteArray *data[2];
    GArray *meta[2];
    bool need[2] = { false, false };
    unsigned r, i, total = 0;
    int q, ret = 0;

    for (i = 0; i < ntypes; i++) {
        need[sns_queue_of(types[i])] = true;
    }
    for (q = 0; q < 2; q++) {
        /* zero-length put = existence probe, before any counter moves */
        if (need[q] && (!sn->q_ready[q] ||
                        vivian_lq_put(lq, sns_qname(q), NULL, sns_qesz(q), 0,
                                      NULL) < 0)) {
            return -ENOENT;
        }
    }
    for (q = 0; q < 2; q++) {
        data[q] = g_byte_array_new();
        meta[q] = g_array_new(false, true, sizeof(SnsEmitted));
    }
    for (r = 0; r < rounds; r++) {
        for (i = 0; i < ntypes; i++) {
            unsigned t = types[i];
            SnsType *ty = &sn->ty[t];
            SnsEmitted m = { .type = t, .n = ty->n };
            guint off;

            q = sns_queue_of(t);
            off = data[q]->len;
            g_byte_array_set_size(data[q], off + sns_qesz(q));
            memset(data[q]->data + off, 0, sns_qesz(q));
            sns_build(ty, t, data[q]->data + off);
            g_array_append_val(meta[q], m);
            ty->n++;
            ty->ts += sns_period(ty);
        }
    }
    for (q = 0; q < 2 && ret >= 0; q++) {
        uint32_t first = 0;

        if (!meta[q]->len) {
            continue;
        }
        ret = vivian_lq_put(lq, sns_qname(q), data[q]->data, sns_qesz(q),
                            meta[q]->len, &first);
        if (ret < 0) {
            ret = ret == -ENOENT ? -ENOENT : -EIO;
            break;
        }
        for (i = 0; i < meta[q]->len; i++) {
            SnsEmitted *m = &g_array_index(meta[q], SnsEmitted, i);
            uint32_t slot = (first + i) % VIVIAN_SNS_Q_ECNT;

            if (!from_timer) {
                VLOG_S(sn->s->log, VIVIAN_STREAM_LQ, "sns-emit",
                       "type=0x%x n=0x%" PRIx64 " q=%s slot=0x%x", m->type,
                       m->n, sns_qname(q), slot);
            } else if (m->n < 4 || m->n % 1000 == 0) {
                VLOG_B(sn->s->log, VIVIAN_STREAM_LQ, "sns-emit",
                       "type=0x%x n=0x%" PRIx64 " q=%s slot=0x%x src=timer",
                       m->type, m->n, sns_qname(q), slot);
            }
        }
        total += meta[q]->len;
    }
    for (q = 0; q < 2; q++) {
        g_byte_array_free(data[q], true);
        g_array_free(meta[q], true);
    }
    return ret < 0 ? ret : (int)total;
}

/* ------------------------------------------------------- timer mode */

static int64_t sns_timer_period(const SnsType *ty)
{
    return MAX((int64_t)sns_period(ty), (int64_t)SNS_TIMER_MIN_NS);
}

static void sns_timer_eval(VivianSensor *sn)
{
    int64_t next = INT64_MAX;
    bool run = false;
    unsigned t;

    if (!sn->realized || !sn->timer_mode) {
        return;
    }
    if (vivian_link_state(sn->s) == VIVIAN_LINK_UP) {
        for (t = 0; t < VIVIAN_SNS_NTYPES; t++) {
            if (sns_enabled(sn, t) && sn->q_ready[sns_queue_of(t)]) {
                run = true;
                next = MIN(next, sn->ty[t].due);
            }
        }
    }
    if (run) {
        timer_mod(sn->timer, next);
        if (!sn->timer_running) {
            sn->timer_running = true;
            VLOG_B(sn->s->log, VIVIAN_STREAM_LQ, "sns-timer", "op=start");
        }
    } else if (sn->timer_running) {
        sn->timer_running = false;
        timer_del(sn->timer);
        VLOG_B(sn->s->log, VIVIAN_STREAM_LQ, "sns-timer", "op=stop");
    }
}

static void sns_timer_tick(void *opaque)
{
    VivianSensor *sn = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    unsigned t;

    if (!sn->timer_running) {
        return;
    }
    if (vivian_link_state(sn->s) == VIVIAN_LINK_UP) {
        for (t = 0; t < VIVIAN_SNS_NTYPES; t++) {
            SnsType *ty = &sn->ty[t];

            if (!sns_enabled(sn, t) || !sn->q_ready[sns_queue_of(t)] ||
                ty->due > now) {
                continue;
            }
            sns_produce(sn, &t, 1, 1, true);
            ty->due += sns_timer_period(ty);
            if (ty->due <= now) {
                ty->due = now + sns_timer_period(ty);   /* no catch-up burst */
            }
        }
    }
    sns_timer_eval(sn);
}

/* ---------------------------------------------------------- service */

static void sns_drop_client(VivianSensor *sn, unsigned slot)
{
    memset(&sn->cl[slot], 0, sizeof(sn->cl[slot]));
}

static int sns_reply_short(uint8_t *reply, int32_t res)
{
    memset(reply, 0, VIVIAN_SNS_REPLY_LEN);
    stl_le_p(reply + 0x00, VIVIAN_SNS_MAGIC);
    stl_le_p(reply + 0x04, VIVIAN_SNS_REPLY_LEN);
    stl_le_p(reply + 0x08, VIVIAN_SNS_WORD8);
    stl_le_p(reply + 0x0c, (uint32_t)res);
    return VIVIAN_SNS_REPLY_LEN;
}

/* Registers the queue of an OPEN; 0 or a negative errno. */
static int sns_open_queue(VivianSensor *sn, bool flick)
{
    VivianLQ *lq = sn->s->lq;
    int r;

    if (!flick) {
        uint32_t esz = VIVIAN_SNS_IMU_ESZ;

        if (sn->f.imu_esz) {
            sn->f.imu_esz = false;
            esz = sn->f.imu_esz_val;
        }
        r = vivian_lq_create_at(lq, VIVIAN_SNS_IMU_Q, esz, VIVIAN_SNS_Q_ECNT,
                                VIVIAN_SNS_IMU_VA);
    } else if (sn->flick_ap) {
        r = vivian_lq_ap_queue(lq, VIVIAN_SNS_FLICK_Q, VIVIAN_SNS_FLICK_ESZ,
                               VIVIAN_SNS_Q_ECNT);
    } else {
        r = vivian_lq_create(lq, VIVIAN_SNS_FLICK_Q, VIVIAN_SNS_FLICK_ESZ,
                             VIVIAN_SNS_Q_ECNT);
    }
    if (r >= 0) {
        sn->q_ready[flick ? SNS_Q_FLICK : SNS_Q_IMU] = true;
    }
    return r < 0 ? r : 0;
}

static int sns_open(VivianSensor *sn, const char *stream, const uint8_t *p,
                    size_t n, uint8_t *reply)
{
    uint32_t elem_cnt = ldl_le_p(p + 0x10), is_ap = ldl_le_p(p + 0x14);
    uint32_t e_sz = ldl_le_p(p + 0x58);
    bool flick = p[0x5d] != 0;
    g_autofree char *inst = sns_esc(p + 0x18, 32);
    g_autofree char *lqn = sns_esc(p + 0x38, 32);
    const char *qname = flick ? VIVIAN_SNS_FLICK_Q : VIVIAN_SNS_IMU_Q;
    const char *fault = NULL;
    uint32_t chl = 0;
    int32_t res = 0, client = 0;
    unsigned slot = VIVIAN_SNS_MAX_CLIENTS;
    bool named = false;

    if (sn->f.open_result) {
        sn->f.open_result = false;
        res = sn->f.open_result_val;
        fault = "open-result";
    } else {
        for (slot = 0; slot < VIVIAN_SNS_MAX_CLIENTS && sn->cl[slot].used;
             slot++) {
            /* lowest free slot */
        }
        if (slot == VIVIAN_SNS_MAX_CLIENTS) {
            res = -1;
        } else if (sns_open_queue(sn, flick) < 0) {
            res = -2;
        } else {
            if (sns_count(sn, flick) == 0) {
                sns_restart_types(sn, flick ? SNS_Q_FLICK : SNS_Q_IMU);
            }
            sn->cl[slot].used = true;
            sn->cl[slot].flick = flick;
            chl = flick ? VIVIAN_SNS_CHL_FLICK : VIVIAN_SNS_CHL_IMU;
            client = 1 + (int32_t)slot;
            named = true;
        }
    }

    memset(reply, 0, VIVIAN_SNS_OPEN_REPLY);
    stl_le_p(reply + 0x00, VIVIAN_SNS_MAGIC);
    stl_le_p(reply + 0x04, VIVIAN_SNS_OPEN_REPLY);
    stl_le_p(reply + 0x08, VIVIAN_SNS_WORD8);
    if (named) {
        if (sn->f.open_result_only) {
            sn->f.open_result_only = false;
            res = sn->f.open_result_only_val;
            fault = "open-result-only";
        }
        if (sn->f.open_client_id) {
            sn->f.open_client_id = false;
            client = sn->f.open_client_id_val;
            fault = "open-client-id";
        }
        /* strncpy semantics: name, then zeros up to 32 bytes */
        memcpy(reply + 0x1c, qname, strlen(qname));
        if (sn->f.open_name_raw) {
            sn->f.open_name_raw = false;
            memset(reply + 0x1c + strlen(qname), 'X', 32 - strlen(qname));
            fault = "open-name-raw";
        }
    }
    stl_le_p(reply + 0x0c, (uint32_t)res);
    stl_le_p(reply + 0x10, chl);
    stl_le_p(reply + 0x18, (uint32_t)client);

    VLOG_S(sn->s->log, stream, "sns", "op=open len=0x%zx elem_cnt=0x%x "
           "is_ap=0x%x inst=%s lq=%s e_sz=0x%x is_ddr=0x%x is_flick=0x%x "
           "chl=0x%x client=0x%x q=%s res=%d%s%s", n, elem_cnt, is_ap, inst,
           lqn, e_sz, p[0x5c], p[0x5d], chl, (uint32_t)client,
           named ? qname : "-", res, fault ? " fault=" : "",
           fault ? fault : "");
    sns_timer_eval(sn);
    return VIVIAN_SNS_OPEN_REPLY;
}

/* Client slot of a client_id, or -1. */
static int sns_find(VivianSensor *sn, uint32_t client)
{
    return client >= 1 && client <= VIVIAN_SNS_MAX_CLIENTS &&
           sn->cl[client - 1].used ? (int)client - 1 : -1;
}

static int sns_config(VivianSensor *sn, const char *stream, const uint8_t *p,
                      size_t n, uint8_t *reply)
{
    uint32_t chl = ldl_le_p(p + 0x10), type = ldl_le_p(p + 0x14);
    uint32_t client = ldl_le_p(p + 0x18), pw[4];
    uint64_t rate = ldq_le_p(p + 0x20);
    int slot = sns_find(sn, client);
    const char *fault = NULL;
    int32_t res = 0;
    unsigned i;

    for (i = 0; i < 4; i++) {
        pw[i] = ldl_le_p(p + 0x28 + 4 * i);
    }
    if (sn->f.config_result) {
        sn->f.config_result = false;
        res = sn->f.config_result_val;
        fault = "config-result";
    } else if (slot < 0) {
        res = -1;
    } else if (type == VIVIAN_SNS_TYPE_ALL && rate == 0) {
        memset(sn->cl[slot].rate, 0, sizeof(sn->cl[slot].rate));
    } else if (type >= VIVIAN_SNS_NTYPES) {
        res = -1;
    } else {
        SnsType *ty = &sn->ty[type];
        bool was = sns_enabled(sn, type);

        sn->cl[slot].rate[type] = rate;
        memcpy(ty->p, pw, sizeof(ty->p));
        if (rate) {
            ty->rate = rate;
            if (!was || !sn->timer_running) {
                ty->due = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                          sns_timer_period(ty);
            }
        }
    }
    VLOG_S(sn->s->log, stream, "sns", "op=config len=0x%zx chl=0x%x type=0x%x "
           "client=0x%x rate=0x%" PRIx64 " p=[0x%x,0x%x,0x%x,0x%x] res=%d%s%s",
           n, chl, type, client, rate, pw[0], pw[1], pw[2], pw[3], res,
           fault ? " fault=" : "", fault ? fault : "");
    sns_timer_eval(sn);
    return sns_reply_short(reply, res);
}

static int sns_close(VivianSensor *sn, const char *stream, const uint8_t *p,
                     size_t n, uint8_t *reply)
{
    uint32_t chl = ldl_le_p(p + 0x10), is_flick = ldl_le_p(p + 0x14);
    uint32_t client = ldl_le_p(p + 0x18);
    int slot = sns_find(sn, client);
    int32_t res = slot < 0 ? -1 : 0;

    if (slot >= 0) {
        sns_drop_client(sn, slot);
    }
    VLOG_S(sn->s->log, stream, "sns", "op=close len=0x%zx chl=0x%x "
           "is_flick=0x%x client=0x%x res=%d", n, chl, is_flick, client, res);
    sns_timer_eval(sn);
    return sns_reply_short(reply, res);
}

static int sns_serve(void *opaque, const VivianLrpcReq *req, uint8_t *reply,
                     size_t cap, const VivianLrpcToken *token)
{
    static const size_t min_len[4] = {
        0, VIVIAN_SNS_OPEN_LEN, VIVIAN_SNS_CONFIG_LEN, VIVIAN_SNS_CLOSE_LEN,
    };
    static const char *const cmd_name[4] = { "", "open", "config", "close" };
    VivianSensor *sn = opaque;
    const uint8_t *p = req->data;
    size_t n = req->len;
    VivianStr st;
    const char *stream = vivian_log_stream_rpmsg(&st, req->v_addr);
    uint32_t magic = n >= 4 ? ldl_le_p(p) : 0;
    uint32_t w8 = n >= 12 ? ldl_le_p(p + 8) : 0;
    uint32_t cmd = n >= 16 ? ldl_le_p(p + 12) : 0;
    bool known = cmd >= VIVIAN_SNS_OPEN && cmd <= VIVIAN_SNS_CLOSE;

    if (n < SNS_HDR_LEN || magic != VIVIAN_SNS_MAGIC ||
        w8 != VIVIAN_SNS_WORD8 || (known && n < min_len[cmd])) {
        VLOG_X(sn->s->log, stream, "sns-bad-request", "len=0x%zx magic=0x%x "
               "w8=0x%x cmd=0x%x why=%s", n, magic, w8, cmd,
               n >= SNS_HDR_LEN && magic == VIVIAN_SNS_MAGIC &&
               w8 == VIVIAN_SNS_WORD8 ? "short" : "header");
        return sns_reply_short(reply, -1);
    }
    if (!known) {
        VLOG_S(sn->s->log, stream, "sns", "op=unhandled cmd=0x%x len=0x%zx "
               "res=-1", cmd, n);
        return sns_reply_short(reply, -1);
    }
    if (sn->f.drop[cmd]) {
        sn->f.drop[cmd] = false;
        VLOG_S(sn->s->log, stream, "sns", "op=%s len=0x%zx fault=drop-reply",
               cmd_name[cmd], n);
        return 0;                       /* request lost: no reply */
    }
    switch (cmd) {
    case VIVIAN_SNS_OPEN:
        return sns_open(sn, stream, p, n, reply);
    case VIVIAN_SNS_CONFIG:
        return sns_config(sn, stream, p, n, reply);
    default:
        return sns_close(sn, stream, p, n, reply);
    }
}

/* -------------------------------------------------------------- hooks */

static void sns_emit_reply(VivianHookCtx *ctx, int r)
{
    if (r >= 0) {
        vivian_hook_reply(ctx, "ok %d", r);
    } else if (r == -ENOENT) {
        vivian_hook_reply(ctx, "no-queue");
    } else {
        vivian_hook_reply(ctx, "error");
    }
}

static void hook_emit(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianSensor *sn = opaque;
    unsigned types[VIVIAN_SNS_EMIT_MAX], ntypes = 0, rounds, i, per_q[2] = { 0 };
    char list[128], tail;
    g_auto(GStrv) tok = NULL;

    if (sscanf(args, "%127s %u %c", list, &rounds, &tail) != 2) {
        vivian_hook_reply(ctx, "unknown");
        return;
    }
    tok = g_strsplit(list, ",", -1);
    for (i = 0; tok[i]; i++) {
        char *end;
        unsigned long t = strtoul(tok[i], &end, 0);

        if (!*tok[i] || *end || t >= VIVIAN_SNS_NTYPES ||
            ntypes == VIVIAN_SNS_EMIT_MAX) {
            vivian_hook_reply(ctx, "unknown");
            return;
        }
        types[ntypes++] = t;
    }
    for (i = 0; i < ntypes; i++) {
        if (!sns_enabled(sn, types[i])) {
            vivian_hook_reply(ctx, "not-enabled %u", types[i]);
            return;
        }
        per_q[sns_queue_of(types[i])]++;
    }
    if (!ntypes || (uint64_t)per_q[0] * rounds > VIVIAN_SNS_EMIT_MAX ||
        (uint64_t)per_q[1] * rounds > VIVIAN_SNS_EMIT_MAX) {
        vivian_hook_reply(ctx, ntypes ? "too-many" : "unknown");
        return;
    }
    sns_emit_reply(ctx, sns_produce(sn, types, ntypes, rounds, false));
}

static void hook_burst(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianSensor *sn = opaque;
    unsigned type, count;
    char tail;

    if (sscanf(args, "%u %u %c", &type, &count, &tail) != 2 ||
        type >= VIVIAN_SNS_NTYPES) {
        vivian_hook_reply(ctx, "unknown");
        return;
    }
    if (!sns_enabled(sn, type)) {
        vivian_hook_reply(ctx, "not-enabled %u", type);
        return;
    }
    if (count > VIVIAN_SNS_BURST_MAX) {
        vivian_hook_reply(ctx, "too-many");
        return;
    }
    sns_emit_reply(ctx, sns_produce(sn, &type, 1, count, false));
}

static void sns_ns_hide(VivianSensor *sn, bool hide)
{
    VivianLiteRPC *lr = sn->s->lrpc;

    if (hide && !sn->ns_hidden &&
        vivian_literpc_ns_lookup(lr, VIVIAN_SNS_NAME, &sn->ns_saved) == 0) {
        vivian_literpc_ns_del(lr, VIVIAN_SNS_NAME);
        sn->ns_hidden = true;
    } else if (!hide && sn->ns_hidden) {
        vivian_literpc_ns_add(lr, VIVIAN_SNS_NAME, sn->ns_saved);
        sn->ns_hidden = false;
    }
}

static void hook_fault(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianSensor *sn = opaque;
    SnsFaults *f = &sn->f;
    char name[32] = "", val[32] = "";
    int nf = sscanf(args, "%31s %31s", name, val);
    long v = nf == 2 ? strtol(val, NULL, 0) : 0;
    bool ok = true;

    if (nf == 2 && !strcmp(name, "open-result")) {
        f->open_result = true;
        f->open_result_val = v;
    } else if (nf == 2 && !strcmp(name, "open-result-only")) {
        f->open_result_only = true;
        f->open_result_only_val = v;
    } else if (nf == 2 && !strcmp(name, "open-client-id")) {
        f->open_client_id = true;
        f->open_client_id_val = v;
    } else if (nf == 1 && !strcmp(name, "open-name-raw")) {
        f->open_name_raw = true;
    } else if (nf == 2 && !strcmp(name, "imu-esz") && v > 0 && v <= 0xc0) {
        f->imu_esz = true;
        f->imu_esz_val = v;
    } else if (nf == 2 && !strcmp(name, "config-result")) {
        f->config_result = true;
        f->config_result_val = v;
    } else if (nf == 2 && !strcmp(name, "drop-reply") &&
               (!strcmp(val, "open") || !strcmp(val, "config") ||
                !strcmp(val, "close"))) {
        f->drop[val[0] == 'o' ? VIVIAN_SNS_OPEN :
                val[1] == 'o' ? VIVIAN_SNS_CONFIG : VIVIAN_SNS_CLOSE] = true;
    } else if (nf == 2 && !strcmp(name, "ns-hide") &&
               (!strcmp(val, "on") || !strcmp(val, "off"))) {
        sns_ns_hide(sn, !strcmp(val, "on"));
    } else if (nf == 1 && !strcmp(name, "clear")) {
        memset(f, 0, sizeof(*f));
    } else {
        ok = false;
    }
    vivian_hook_reply(ctx, ok ? "ok" : "unknown");
}

static void hook_state(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianSensor *sn = opaque;
    g_autoptr(GString) o = g_string_new(NULL);
    unsigned i, t;

    g_string_append_printf(o, "run=%s clients=%u imu_q=%d flick_q=%d",
                           sn->timer_mode ? "timer" : "step",
                           sns_count(sn, -1), sn->q_ready[SNS_Q_IMU],
                           sn->q_ready[SNS_Q_FLICK]);
    for (i = 0; i < VIVIAN_SNS_MAX_CLIENTS; i++) {
        if (sn->cl[i].used) {
            g_string_append_printf(o, "\nclient %u chl=%d", i + 1,
                                   sn->cl[i].flick ? VIVIAN_SNS_CHL_FLICK
                                                   : VIVIAN_SNS_CHL_IMU);
        }
    }
    for (t = 0; t < VIVIAN_SNS_NTYPES; t++) {
        bool en = sns_enabled(sn, t);

        if (en || sn->ty[t].n) {
            g_string_append_printf(o, "\ntype %u en=%d rate=0x%" PRIx64
                                   " n=%" PRIu64 " ts=%" PRIu64, t, en,
                                   sn->ty[t].rate, sn->ty[t].n, sn->ty[t].ts);
        }
    }
    vivian_hook_reply_data(ctx, o->str, o->len);
}

/* ---------------------------------------------------------- lifecycle */

static void sns_link_event(Notifier *n, void *data)
{
    VivianSensor *sn = container_of(n, VivianSensor, link_notifier);
    VivianLinkEvent *ev = data;

    if (ev->new_state == VIVIAN_LINK_DOWN) {
        unsigned cnt = sns_count(sn, -1);

        if (cnt) {
            VivianStr st;

            VLOG_S(sn->s->log, sns_stream(sn, &st), "sns",
                   "op=link-drop clients=0x%x", cnt);
        }
        memset(sn->cl, 0, sizeof(sn->cl));
        sns_restart_types(sn, -1);
        if (sn->flick_ap) {
            sn->q_ready[SNS_Q_FLICK] = false;   /* gone with the AP instance */
        }
    }
    sns_timer_eval(sn);
}

VivianSensor *vivian_sns_new(VivianEPState *s)
{
    VivianSensor *sn = g_new0(VivianSensor, 1);

    sn->s = s;
    sns_restart_types(sn, -1);
    return sn;
}

bool vivian_sns_realize(VivianSensor *sn, Error **errp)
{
    VivianEPState *s = sn->s;
    VivianHooks *h = s->hooks;
    const char *run = s->cfg.sensor_run, *flick = s->cfg.sensor_flick;
    int r;

    if (run && *run && strcmp(run, "step") && strcmp(run, "timer")) {
        error_setg(errp, "vivian-ep: sensor-run must be step or timer");
        return false;
    }
    if (flick && *flick && strcmp(flick, "copro") && strcmp(flick, "ap")) {
        error_setg(errp, "vivian-ep: sensor-flick must be copro or ap");
        return false;
    }
    sn->timer_mode = run && !strcmp(run, "timer");
    sn->flick_ap = flick && !strcmp(flick, "ap");

    r = vivian_literpc_server_add(s->lrpc, VIVIAN_SNS_NAME,
                                  s->cfg.svc_addr_sensor, sns_serve, sn);
    if (r < 0) {
        error_setg(errp, "vivian-ep: " VIVIAN_SNS_NAME " at 0x%x: %s",
                   s->cfg.svc_addr_sensor, strerror(-r));
        return false;
    }
    sn->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, sns_timer_tick, sn);
    sn->link_notifier.notify = sns_link_event;
    vivian_link_notifier_add(s, &sn->link_notifier);
    vivian_hooks_register(h, "sensor-emit", hook_emit, sn,
                          "sensor-emit <type>[,<type>..] <rounds>");
    vivian_hooks_register(h, "sensor-burst", hook_burst, sn,
                          "sensor-burst <type> <count>");
    vivian_hooks_register(h, "sensor-fault", hook_fault, sn,
                          "sensor-fault <name> [value]: fault injection");
    vivian_hooks_register(h, "sensor-state", hook_state, sn,
                          "sensor-state: clients and enabled types");
    sn->realized = true;
    return true;
}

void vivian_sns_stop_timers(VivianSensor *sn)
{
    if (sn && sn->realized && sn->timer) {
        timer_del(sn->timer);
        sn->timer_running = false;
    }
}

void vivian_sns_reset(VivianSensor *sn)
{
    if (!sn->realized) {
        return;
    }
    timer_del(sn->timer);
    sn->timer_running = false;
    memset(sn->cl, 0, sizeof(sn->cl));
    sns_restart_types(sn, -1);
    sn->q_ready[SNS_Q_IMU] = sn->q_ready[SNS_Q_FLICK] = false;
    memset(&sn->f, 0, sizeof(sn->f));
    sns_ns_hide(sn, false);
}

void vivian_sns_free(VivianSensor *sn)
{
    if (!sn) {
        return;
    }
    if (sn->timer) {
        timer_free(sn->timer);
    }
    g_free(sn);
}

/*
 * M4 replay: one recorded event, same slot layout as the synthetic ones. The
 * per-type sequence counts from 0 (copro-sim's ring), while the synthetic
 * path keeps its n + 1; docs/m4-replay.md says so and why. Nothing is
 * written for a type the AP has not enabled, as with any event here.
 */
int vivian_sns_replay_event(VivianSensor *sn, unsigned type, uint64_t ts,
                            const float v[3], float temp)
{
    int q = sns_queue_of(type);
    uint32_t esz = sns_qesz(q);
    g_autofree uint8_t *e = NULL;
    unsigned i;
    int r;

    if (!sn || type >= VIVIAN_SNS_NTYPES || !sns_enabled(sn, type) ||
        !sn->q_ready[q]) {
        return 0;
    }
    e = g_malloc0(esz);
    stl_le_p(e + 0x00, 1);
    stl_le_p(e + 0x08, type);
    stq_le_p(e + 0x10, ts);
    for (i = 0; i < 3; i++) {
        sns_f32(e + 0x18 + 4 * i, v[i]);
    }
    sns_f32(e + 0x24, temp);
    stq_le_p(e + 0x30, sn->ty[type].n);
    r = vivian_lq_put(sn->s->lq, sns_qname(q), e, esz, 1, NULL);
    if (r < 0) {
        return r == -ENOENT ? -ENOENT : -EIO;
    }
    sn->ty[type].n++;
    sn->ty[type].ts = ts;
    return 1;
}
