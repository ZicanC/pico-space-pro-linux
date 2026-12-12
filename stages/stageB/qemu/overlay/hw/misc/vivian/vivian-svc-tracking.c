/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: brpc_tracking_svr.
 * Specification: docs/device-spec.md section 12 (commands, reply), 13.5
 * (START does not start the pose producer by itself), 17 #13-#16.
 * Interface: vivian-svc-tracking.h.
 *
 * LiteRPC server "brpc_tracking_svr" at property svc-addr-tracking (0x406).
 * Request: 16-byte header {u32 magic 0x1234abcd, total_len, algo_id, cmd},
 * then the command body. Reply (every accepted command): 24 bytes
 * {magic, 0x18, algo_id echo, cmd, u32 return = 0, s32 opRes}; opRes = 0,
 * or -22 for unknown commands / a createDataChannel too short to carry a
 * queue name, or the negative errno of the queue creation. Bad magic or
 * fewer than 16 bytes: no reply.
 *
 * Transcript (stream rpmsg.v0x<svc addr>):
 *   S .. trk cmd=0x.. algo=0x.. len=0x.. [total=0x..] op=<name> <fields> opres=<d>
 *   S .. trk-dec cmd=0x25|0x20 dec=b key=<esc> val=<esc>   (alternative decoding)
 *   S .. trk bad-request len=0x.. magic=0x..
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "vivian-ep.h"
#include "vivian-literpc.h"
#include "vivian-lq.h"
#include "vivian-svc-tracking.h"
#include "vivian-replay.h"

#define MOD "vivian-svc-tracking"

#define TRK_HDR_LEN         16
#define TRK_REPLY_LEN       24
#define TRK_EINVAL          (-22)

/* createDataChannel (0x98): +0x10 type, +0x14 0, +0x18 char[33], +0x58 chan */
#define TRK_CDC_TYPE        0x10
#define TRK_CDC_NAME        0x18
#define TRK_CDC_NAME_LEN    33
#define TRK_CDC_CHAN        0x58
#define TRK_CDC_MIN_LEN     0x5c        /* copro-sim needs the channel word */
#define TRK_SLAM_QUEUE      "SlamDataQueue"
#define TRK_QUEUE_ESZ       0x100
#define TRK_QUEUE_ECNT      16

struct VivianTracking {
    VivianEPState *s;
    bool started;
    uint32_t mode, travel;      /* START +0x10 / +0x14 */
    GHashTable *props;          /* setPropertyData key -> value (dec=a) */
    GHashTable *params;         /* setAlgorithmParameters key -> value */
    bool algo_started[16];      /* START per algorithm id & 15 (M4) */
    bool hand_dofae;            /* hand algorithm command 0x9002 (M4) */
};

/* String field at [off, off+max) of the request, cut at NUL / request end. */
static char *trk_str(const uint8_t *p, size_t n, size_t off, size_t max)
{
    size_t end, len;

    if (off >= n) {
        return g_strdup("");
    }
    end = MIN(n, off + max);
    len = strnlen((const char *)p + off, end - off);
    return g_strndup((const char *)p + off, len);
}

static char *trk_esc(const char *str)
{
    GString *s = g_string_new(NULL);
    size_t i, n = strlen(str);

    for (i = 0; i < n && i < 96; i++) {
        unsigned char c = str[i];
        if (c > 0x20 && c < 0x7f && c != '%') {
            g_string_append_c(s, c);
        } else {
            g_string_append_printf(s, "%%%02X", c);
        }
    }
    if (i < n) {
        g_string_append_c(s, '~');
    }
    if (!s->len) {
        g_string_append_c(s, '-');
    }
    return g_string_free(s, false);
}

static uint32_t trk_word(const uint8_t *p, size_t n, size_t off)
{
    return off + 4 <= n ? ldl_le_p(p + off) : 0;
}

/*
 * Key/value command with two candidate layouts (spec 12: decoding a is the
 * pico-copro layout, b the older reading; both are logged until verified).
 */
static void trk_kv(VivianTracking *t, GHashTable *store, const char *stream,
                   uint32_t cmd, const uint8_t *p, size_t n, GString *f,
                   size_t ka, size_t kmax_a, size_t va, size_t vmax_a,
                   size_t kb, size_t kmax_b, size_t vb, size_t vmax_b)
{
    g_autofree char *key_a = trk_str(p, n, ka, kmax_a);
    g_autofree char *val_a = trk_str(p, n, va, vmax_a);
    g_autofree char *key_b = trk_str(p, n, kb, kmax_b);
    g_autofree char *val_b = trk_str(p, n, vb, vmax_b);
    g_autofree char *eka = trk_esc(key_a), *eva = trk_esc(val_a);
    g_autofree char *ekb = trk_esc(key_b), *evb = trk_esc(val_b);

    g_string_append_printf(f, " dec=a key=%s val=%s", eka, eva);
    if (*key_a) {
        g_hash_table_insert(store, g_strdup(key_a), g_strdup(val_a));
    }
    VLOG_S(t->s->log, stream, "trk-dec", "cmd=0x%x dec=b key=%s val=%s", cmd,
           ekb, evb);
}

static int trk_serve(void *opaque, const VivianLrpcReq *req, uint8_t *reply,
                     size_t cap, const VivianLrpcToken *token)
{
    VivianTracking *t = opaque;
    VivianLQ *lq = t->s->lq;
    const uint8_t *p = req->data;
    size_t n = req->len;
    uint32_t total, algo, cmd;
    int32_t opres = 0;
    g_autoptr(GString) f = g_string_new(NULL);
    VivianStr st;
    const char *stream = vivian_log_stream_rpmsg(&st, req->v_addr);
    g_autofree char *tot = NULL;

    if (n < TRK_HDR_LEN || ldl_le_p(p) != VIVIAN_TRK_MAGIC) {
        VLOG_S(t->s->log, stream, "trk", "bad-request len=0x%zx magic=0x%x",
               n, n >= 4 ? ldl_le_p(p) : 0);
        return 0;                       /* no reply (copro-sim, spec 12) */
    }
    total = ldl_le_p(p + 4);
    algo = ldl_le_p(p + 8);
    cmd = ldl_le_p(p + 12);

    /*
     * The simulation-clock commands of the recording replay (M4). NOT a
     * vendor interface: they borrow this framing under an algorithm id no
     * vendor service uses, so without a recording the model answers them
     * like any other unknown id (opRes -22) and a real device does as it
     * likes. simulator/docs/backend-replay.md section 4.
     */
    if (algo == VIVIAN_REPLAY_ALGO_ID &&
        vivian_replay_loaded(t->s->replay)) {
        uint8_t pl[VIVIAN_REPLAY_MAX_REPLY];
        int len = vivian_replay_command(t->s->replay, cmd,
                                        n >= 0x18 ? ldl_le_p(p + 0x10) : 0,
                                        n >= 0x18 ? ldl_le_p(p + 0x14) : 0,
                                        p + 0x18, n >= 0x18 ? n - 0x18 : 0,
                                        pl);

        if (len > 0 && (size_t)(TRK_REPLY_LEN + len) <= cap) {
            memcpy(reply + TRK_REPLY_LEN, pl, (size_t)len);
        } else {
            len = 0;
        }
        stl_le_p(reply + 0, VIVIAN_TRK_MAGIC);
        stl_le_p(reply + 4, TRK_REPLY_LEN + (uint32_t)len);
        stl_le_p(reply + 8, algo);
        stl_le_p(reply + 12, cmd);
        stl_le_p(reply + 16, 0);
        stl_le_p(reply + 20, 0);
        return TRK_REPLY_LEN + len;
    }

    switch (cmd) {
    case VIVIAN_TRK_CREATE_CHANNEL: {
        char name[TRK_CDC_NAME_LEN + 1] = "";
        g_autofree char *ename = NULL;
        int r;

        if (n < TRK_CDC_MIN_LEN) {
            g_string_append(f, " op=create-data-channel short=1");
            opres = TRK_EINVAL;
            break;
        }
        memcpy(name, p + TRK_CDC_NAME, TRK_CDC_NAME_LEN);
        ename = trk_esc(name);
        /*
         * The request's own element-size field has never been decoded, so the
         * model uses 0x100 for everything but the SLAM queue. While a
         * recording is loaded the replayed elements need more than that, and
         * vivian_replay_queue_esz() supplies the (experimental) widths; with
         * no recording the geometry is exactly as before.
         */
        r = vivian_lq_create(lq, name,
                             vivian_replay_queue_esz(
                                 t->s->replay, name,
                                 strcmp(name, TRK_SLAM_QUEUE)
                                     ? TRK_QUEUE_ESZ : VIVIAN_LQ_SLAM_ESZ),
                             TRK_QUEUE_ECNT);
        g_string_append_printf(f, " op=create-data-channel type=0x%x name=%s "
                               "chan=0x%x", trk_word(p, n, TRK_CDC_TYPE),
                               ename, trk_word(p, n, TRK_CDC_CHAN));
        if (r >= 0) {
            g_string_append_printf(f, " idx=0x%x", r);
        } else {
            opres = r;
        }
        break;
    }
    case VIVIAN_TRK_START:
        t->mode = trk_word(p, n, 0x10);
        t->travel = trk_word(p, n, 0x14);
        t->started = true;
        t->algo_started[algo & 15] = true;
        g_string_append_printf(f, " op=start mode=0x%x travel=0x%x", t->mode,
                               t->travel);
        vivian_lq_set_tracking(lq, true);
        /*
         * The controller buttons travel in a queue of the simulator's own
         * (SimCtrlInput, not a vendor format): copro-sim creates it when the
         * controller service starts, so the model does the same - but only
         * while a recording is loaded, so nothing new appears by default.
         */
        if (algo == VIVIAN_TRK_ALGO_CTRL &&
            vivian_replay_loaded(t->s->replay)) {
            vivian_lq_create(lq, "SimCtrlInput", 0x40, 32);
        }
        break;
    case VIVIAN_TRK_STOP:
    case VIVIAN_TRK_DEINIT:
        t->started = false;
        t->algo_started[algo & 15] = false;
        g_string_append_printf(f, " op=%s p0=0x%x p1=0x%x",
                               cmd == VIVIAN_TRK_STOP ? "stop" : "deinit",
                               trk_word(p, n, 0x10), trk_word(p, n, 0x14));
        vivian_lq_set_tracking(lq, false);
        break;
    case VIVIAN_TRK_SET_PROPERTY:
        /* a: key +0x18 / value +0x74 (92 bytes each, total 0xd0);
         * b: key +0x10 / value +0x6b (91 bytes each, total 0xc6) */
        g_string_append(f, " op=set-property");
        trk_kv(t, t->props, stream, cmd, p, n, f, 0x18, 92, 0x74, 92,
               0x10, 91, 0x6b, 91);
        break;
    case VIVIAN_TRK_SET_ALGO_PARAM:
        /* a: key +0x18 (64) / value +0x58 (<= 63 + NUL);
         * b: key +0x10 (64) / value +0x50 (72): choice, spec 12 gives no b */
        g_string_append(f, " op=set-algo-param");
        /* fall through to the key/value decodings */
        trk_kv(t, t->params, stream, cmd, p, n, f, 0x18, 64, 0x58, 64,
               0x10, 64, 0x50, 72);
        break;
    default:
        if (algo == VIVIAN_TRK_ALGO_HAND &&
            (cmd == VIVIAN_TRK_HAND_DOFAE_ON ||
             cmd == VIVIAN_TRK_HAND_DOFAE_OFF)) {
            t->hand_dofae = cmd == VIVIAN_TRK_HAND_DOFAE_ON;
            g_string_append_printf(f, " op=hand-dofae on=%d",
                                   t->hand_dofae ? 1 : 0);
            break;
        }
        g_string_append(f, " op=unhandled");
        opres = TRK_EINVAL;
        break;
    }

    if (total != n) {
        tot = g_strdup_printf(" total=0x%x", total);
    }
    VLOG_S(t->s->log, stream, "trk", "cmd=0x%x algo=0x%x len=0x%zx%s%s "
           "opres=%d", cmd, algo, n, tot ? tot : "", f->str, opres);

    stl_le_p(reply + 0, VIVIAN_TRK_MAGIC);
    stl_le_p(reply + 4, TRK_REPLY_LEN);
    stl_le_p(reply + 8, algo);
    stl_le_p(reply + 12, cmd);
    stl_le_p(reply + 16, 0);                    /* return */
    stl_le_p(reply + 20, (uint32_t)opres);      /* opRes */
    return TRK_REPLY_LEN;
}

VivianTracking *vivian_trk_new(VivianEPState *s)
{
    VivianTracking *t = g_new0(VivianTracking, 1);

    t->s = s;
    t->props = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
    t->params = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
    return t;
}

bool vivian_trk_realize(VivianTracking *t, Error **errp)
{
    int r = vivian_literpc_server_add(t->s->lrpc, "brpc_tracking_svr",
                                      t->s->cfg.svc_addr_tracking, trk_serve,
                                      t);

    if (r < 0) {
        error_setg(errp, "vivian-ep: brpc_tracking_svr at 0x%x: %s",
                   t->s->cfg.svc_addr_tracking, strerror(-r));
        return false;
    }
    /*
     * The same service under its eye-tracking name, on its own address: the
     * AP driver looks up "brpc_eye_tracking_svr", and with no answer it logs
     * -ENODEV and drops eye tracking for the whole run (reported from the M4
     * room-application run, where the gaze stream stayed empty). The commands
     * are the ones the tracking service already serves - createDataChannel
     * for the eye algorithms, START / STOP - so the same handler serves both
     * names and a channel created on either reaches the same queues.
     * ASSUMPTION: the name and the address are the AP side's and copro-sim's,
     * not the Vivian side's (docs/m4-replay.md section 5.8).
     */
    r = vivian_literpc_server_add(t->s->lrpc, "brpc_eye_tracking_svr",
                                  t->s->cfg.svc_addr_eye_tracking, trk_serve,
                                  t);
    if (r < 0) {
        error_setg(errp, "vivian-ep: brpc_eye_tracking_svr at 0x%x: %s",
                   t->s->cfg.svc_addr_eye_tracking, strerror(-r));
        return false;
    }
    return true;
}

void vivian_trk_reset(VivianTracking *t)
{
    t->started = false;
    t->mode = t->travel = 0;
    memset(t->algo_started, 0, sizeof(t->algo_started));
    t->hand_dofae = false;
    g_hash_table_remove_all(t->props);
    g_hash_table_remove_all(t->params);
}

void vivian_trk_free(VivianTracking *t)
{
    if (!t) {
        return;
    }
    g_hash_table_destroy(t->props);
    g_hash_table_destroy(t->params);
    g_free(t);
}

bool vivian_trk_started(VivianTracking *t)
{
    return t->started;
}

bool vivian_trk_algo_started(VivianTracking *t, uint32_t algo)
{
    return t && t->algo_started[algo & 15];
}

bool vivian_trk_hand_dofae(VivianTracking *t)
{
    return t && t->hand_dofae;
}

const char *vivian_trk_property(VivianTracking *t, const char *key)
{
    return g_hash_table_lookup(t->props, key);
}
