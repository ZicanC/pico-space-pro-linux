/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: the display control service (stage B12).
 * Specification: docs/b12-display-rpc.md. Interface: vivian-svc-display.h.
 *
 *   AP  --LiteRPC "vivian_vst"-->  vst_serve()  ->  state machine
 *                                               ->  ready / abnormal report
 *   AP  <--LiteRPC "XrDisplay"---  vivian_literpc_call()
 *
 * A test stand-in, not a reimplementation: the two request codes and the
 * service names are the ones the plan names, everything else (payload,
 * result codes, timing) is this model's own and marked unconfirmed.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "qemu/timer.h"
#include "vivian-ep.h"
#include "vivian-hooks.h"
#include "vivian-literpc.h"
#include "vivian-log.h"
#include "vivian-svc-display.h"

#define MOD "vivian-svc-display"

struct VivianDisplay {
    VivianEPState *s;
    bool realized;
    bool enabled;
    bool report;                /* property display-report */
    bool gate_boot;             /* property display-gate=boot */
    uint32_t ready_ms;
    uint32_t boot_timeout_ms;
    uint32_t fps_max;
    uint32_t vendor_max;
    unsigned want_dpu_w, want_dpu_h;        /* property display-size-dpu */
    unsigned want_byp_w, want_byp_h;        /* display-size-bypass */

    VivianVstState state;
    bool gate_open;
    bool bypass;                /* the mode the last accepted ON asked for */
    uint32_t fps;
    uint32_t vendor;
    uint32_t arg0;              /* the last accepted ON's arg0, verbatim */
    uint32_t backlight;
    int32_t temp;
    bool have_temp;
    uint32_t epoch;             /* ++ on every state change: frame-check key */
    uint32_t shown;             /* frames the panels have shown since ON */

    /* The deferred ON reply while the boot gate is closed. */
    bool pending;
    VivianLrpcToken token;
    QEMUTimer *ready_timer;
    QEMUTimer *gate_timer;

    /* Counters, reported by "vst status". */
    uint64_t n_req, n_on, n_off, n_already, n_reject, n_gate_timeout;
    uint64_t n_report, n_blocked;

    /* The last frame-check key, so one mode logs one line. */
    uint32_t fc_epoch;
    unsigned fc_w, fc_h;
    bool fc_seen;
};

static const char *vst_state_name(VivianVstState st)
{
    switch (st) {
    case VIVIAN_VST_OFF:        return "off";
    case VIVIAN_VST_STARTING:   return "starting";
    case VIVIAN_VST_ON:         return "on";
    case VIVIAN_VST_FAULT:      return "abnormal";
    default:                    return "?";
    }
}

static const char *vst_stream(VivianDisplay *d, VivianStr *b)
{
    return vivian_log_stream_rpmsg(b, d->s->cfg.svc_addr_display);
}

static void vst_set_state(VivianDisplay *d, VivianVstState to, const char *why)
{
    VivianVstState from = d->state;

    if (from == to) {
        return;
    }
    d->state = to;
    d->epoch++;
    d->fc_seen = false;
    if (to == VIVIAN_VST_ON) {
        d->shown = 0;
    }
    VLOG_S(d->s->log, VIVIAN_STREAM_VST, "state", "from=%s to=%s why=%s",
           vst_state_name(from), vst_state_name(to), why);
}

/* ---------------------------------------------------- reports to the AP */

static void vst_report_done(void *opaque, int status, const uint8_t *data,
                            size_t len)
{
    VivianDisplay *d = opaque;

    VLOG_S(d->s->log, VIVIAN_STREAM_VST, "report-done", "status=%d len=%zu",
           status, len);
}

static void vst_report(VivianDisplay *d, const char *msg)
{
    int rc;

    if (!d->report) {
        return;
    }
    rc = vivian_literpc_call(d->s->lrpc, VIVIAN_VST_AP_SVC, msg, strlen(msg),
                             vst_report_done, d);
    if (rc == 0) {
        d->n_report++;
    }
    VLOG_S(d->s->log, VIVIAN_STREAM_VST, "report", "svc=%s msg=%s status=%d",
           VIVIAN_VST_AP_SVC, msg, rc);
}

/* ------------------------------------------------------------- the panels */

static void vst_ready_tick(void *opaque)
{
    VivianDisplay *d = opaque;

    if (d->state != VIVIAN_VST_STARTING) {
        return;
    }
    vst_set_state(d, VIVIAN_VST_ON, "ready");
    vst_report(d, "VST_READY");
}

static void vst_start(VivianDisplay *d)
{
    vst_set_state(d, VIVIAN_VST_STARTING, "req");
    d->n_on++;
    if (d->ready_ms == 0) {
        vst_ready_tick(d);
        return;
    }
    timer_mod(d->ready_timer,
              qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
              (int64_t)d->ready_ms * SCALE_MS);
}

static void vst_reply_now(VivianDisplay *d, const VivianLrpcToken *token,
                          uint32_t op, int32_t res)
{
    uint8_t r[VIVIAN_VST_REPLY_LEN];

    stl_le_p(r + 0, op);
    stl_le_p(r + 4, (uint32_t)res);
    stl_le_p(r + 8, (uint32_t)d->state);
    stl_le_p(r + 12, d->shown);
    vivian_literpc_reply(d->s->lrpc, token, r, sizeof(r));
}

static void vst_gate_tick(void *opaque)
{
    VivianDisplay *d = opaque;

    if (!d->pending) {
        return;
    }
    d->pending = false;
    d->n_gate_timeout++;
    d->n_reject++;
    VLOG_X(d->s->log, VIVIAN_STREAM_VST, "reject", "op=0x%x why=gate-timeout",
           VIVIAN_VST_OP_ON);
    vst_set_state(d, VIVIAN_VST_OFF, "timeout");
    vst_reply_now(d, &d->token, VIVIAN_VST_OP_ON, VIVIAN_VST_NOT_READY);
}

/* The AP's boot-display-on gate (hook "vst gate open"). */
static void vst_gate_set(VivianDisplay *d, bool open)
{
    d->gate_open = open;
    if (!open || !d->pending) {
        return;
    }
    timer_del(d->gate_timer);
    d->pending = false;
    vst_start(d);
    vst_reply_now(d, &d->token, VIVIAN_VST_OP_ON, VIVIAN_VST_OK);
}

/* ------------------------------------------------------------- requests */

static int vst_on(VivianDisplay *d, uint32_t arg0, uint32_t arg1,
                  const VivianLrpcToken *token, int32_t *res)
{
    const bool bypass = (arg0 & VIVIAN_VST_ON_BYPASS) != 0;
    const uint32_t vendor = arg0 >> VIVIAN_VST_ON_VENDOR_SH;

    if (!(arg0 & VIVIAN_VST_ON_BIT) || arg1 == 0 || arg1 > d->fps_max ||
        vendor > d->vendor_max) {
        *res = VIVIAN_VST_BADARG;
        return 0;
    }
    if (d->state == VIVIAN_VST_FAULT) {
        *res = VIVIAN_VST_ABNORMAL;
        return 0;
    }
    /*
     * The mode the AP asked for is recorded even when the request is a
     * repeat, so the evidence always shows what the panels were last told.
     */
    d->arg0 = arg0;
    d->bypass = bypass;
    d->fps = arg1;
    d->vendor = vendor;
    if (d->state == VIVIAN_VST_ON || d->state == VIVIAN_VST_STARTING) {
        /*
         * Also covers a repeat while a deferred ON is waiting for the boot
         * gate: that request is "starting" too, so the second one is
         * answered ALREADY at once and the first keeps the deferred reply.
         */
        d->n_already++;
        *res = VIVIAN_VST_ALREADY;
        return 0;
    }
    if (d->gate_boot && !d->gate_open) {
        /*
         * Wait for the AP's boot-display-on (the deferred LiteRPC reply),
         * at most display-boot-timeout virtual ms. A second ON while one is
         * already waiting is answered NOT_READY right away.
         */
        d->pending = true;
        d->token = *token;
        vst_set_state(d, VIVIAN_VST_STARTING, "gate");
        timer_mod(d->gate_timer,
                  qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                  (int64_t)d->boot_timeout_ms * SCALE_MS);
        return VIVIAN_LRPC_DEFER;
    }
    vst_start(d);
    *res = VIVIAN_VST_OK;
    return 0;
}

static int vst_serve(void *opaque, const VivianLrpcReq *req, uint8_t *reply,
                     size_t cap, const VivianLrpcToken *token)
{
    VivianDisplay *d = opaque;
    VivianStr sb;
    uint32_t op = 0, arg0 = 0, arg1 = 0, seq = 0;
    int32_t res = VIVIAN_VST_OK;
    const char *mode = "-";

    assert(cap >= VIVIAN_VST_REPLY_LEN);
    d->n_req++;
    if (req->len != VIVIAN_VST_REQ_LEN) {
        d->n_reject++;
        VLOG_X(d->s->log, VIVIAN_STREAM_VST, "reject",
               "op=0x0 why=badreq len=0x%zx", req->len);
        res = VIVIAN_VST_BADREQ;
        goto out;
    }
    op = ldl_le_p(req->data + 0);
    arg0 = ldl_le_p(req->data + 4);
    arg1 = ldl_le_p(req->data + 8);
    seq = ldl_le_p(req->data + 12);

    switch (op) {
    case VIVIAN_VST_OP_ON:
        if (vst_on(d, arg0, arg1, token, &res) == VIVIAN_LRPC_DEFER) {
            VLOG_S(d->s->log, vst_stream(d, &sb), "vst",
                   "op=0x%x arg0=0x%x arg1=%u mode=%s fps=%u vendor=%u "
                   "res=defer state=%s seq=%u", op, arg0, arg1,
                   (arg0 & VIVIAN_VST_ON_BYPASS) ? "bypass" : "dpu", arg1,
                   arg0 >> VIVIAN_VST_ON_VENDOR_SH, vst_state_name(d->state),
                   seq);
            return VIVIAN_LRPC_DEFER;
        }
        mode = (arg0 & VIVIAN_VST_ON_BYPASS) ? "bypass" : "dpu";
        break;
    case VIVIAN_VST_OP_OFF:
        if (d->state == VIVIAN_VST_OFF) {
            d->n_already++;
            res = VIVIAN_VST_ALREADY;
            break;
        }
        timer_del(d->ready_timer);
        vst_set_state(d, VIVIAN_VST_OFF, "req");
        d->n_off++;
        break;
    case VIVIAN_VST_OP_BACKLIGHT:
        if (arg0 > 255) {
            res = VIVIAN_VST_BADARG;
            break;
        }
        if (d->state != VIVIAN_VST_ON) {
            d->n_reject++;
            VLOG_X(d->s->log, VIVIAN_STREAM_VST, "reject",
                   "op=0x%x why=not-on", op);
            res = VIVIAN_VST_NOT_READY;
            break;
        }
        d->backlight = arg0;
        break;
    case VIVIAN_VST_OP_TEMP:
        d->temp = (int32_t)arg0;
        d->have_temp = true;
        break;
    case VIVIAN_VST_OP_QUERY:
        break;
    default:
        d->n_reject++;
        VLOG_X(d->s->log, VIVIAN_STREAM_VST, "reject", "op=0x%x why=badreq",
               op);
        res = VIVIAN_VST_BADREQ;
        break;
    }
    if (res == VIVIAN_VST_BADARG) {
        d->n_reject++;
        VLOG_X(d->s->log, VIVIAN_STREAM_VST, "reject", "op=0x%x why=badarg",
               op);
    }

out:
    VLOG_S(d->s->log, vst_stream(d, &sb), "vst",
           "op=0x%x arg0=0x%x arg1=%u mode=%s fps=%u vendor=%u res=%d "
           "state=%s seq=%u", op, arg0, arg1, mode, d->fps, d->vendor, res,
           vst_state_name(d->state), seq);

    stl_le_p(reply + 0, op);
    stl_le_p(reply + 4, (uint32_t)res);
    stl_le_p(reply + 8, (uint32_t)d->state);
    stl_le_p(reply + 12, d->shown);
    return VIVIAN_VST_REPLY_LEN;
}

/* ------------------------------------------------------- the frame side */

bool vivian_display_frames_allowed(VivianDisplay *d)
{
    if (!d || !d->enabled) {
        return true;
    }
    if (d->state == VIVIAN_VST_ON || d->state == VIVIAN_VST_STARTING) {
        return true;
    }
    d->n_blocked++;
    VLOG_X(d->s->log, VIVIAN_STREAM_VST, "frame-gate", "n=%" PRIu64,
           d->n_blocked);
    return false;
}

void vivian_display_check_frame(VivianDisplay *d, unsigned w, unsigned h)
{
    unsigned want_w, want_h;
    char want[32];
    const char *match;

    if (!d || !d->enabled) {
        return;
    }
    d->shown++;
    if (d->fc_seen && d->fc_epoch == d->epoch && d->fc_w == w &&
        d->fc_h == h) {
        return;
    }
    d->fc_seen = true;
    d->fc_epoch = d->epoch;
    d->fc_w = w;
    d->fc_h = h;

    want_w = d->bypass ? d->want_byp_w : d->want_dpu_w;
    want_h = d->bypass ? d->want_byp_h : d->want_dpu_h;
    if (want_w) {
        snprintf(want, sizeof(want), "%ux%u", want_w, want_h);
        match = (want_w == w && want_h == h) ? "1" : "0";
    } else {
        snprintf(want, sizeof(want), "unset");
        match = "-";
    }
    VLOG_S(d->s->log, VIVIAN_STREAM_VST, "frame-check",
           "mode=%s fps=%u want=%s got=%ux%u match=%s",
           d->state == VIVIAN_VST_OFF ? "off" :
           (d->bypass ? "bypass" : "dpu"), d->fps, want, w, h, match);
}

/* ---------------------------------------------------------------- hooks */

static void vst_hook(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianDisplay *d = opaque;
    g_autofree char *dup = g_strdup(args ? args : "");
    char *sp = strchr(dup, ' ');
    const char *rest = "";

    if (sp) {
        *sp = '\0';
        rest = sp + 1;
    }
    if (g_str_equal(dup, "status")) {
        vivian_hook_reply(ctx, "ok on=%d state=%s gate=%s mode=%s fps=%u "
                          "vendor=%u arg0=0x%x bl=%u temp=%s shown=%u "
                          "req=%" PRIu64 " on_n=%" PRIu64 " off_n=%" PRIu64
                          " already=%" PRIu64 " reject=%" PRIu64
                          " gate_timeout=%" PRIu64 " blocked=%" PRIu64,
                          d->enabled, vst_state_name(d->state),
                          d->gate_boot ? (d->gate_open ? "open" : "closed")
                                       : "none",
                          d->bypass ? "bypass" : "dpu", d->fps, d->vendor,
                          d->arg0, d->backlight,
                          d->have_temp ? "set" : "unset", d->shown,
                          d->n_req, d->n_on, d->n_off, d->n_already,
                          d->n_reject, d->n_gate_timeout, d->n_blocked);
    } else if (!d->enabled) {
        vivian_hook_reply(ctx, "error: display=off");
    } else if (g_str_equal(dup, "gate")) {
        if (g_str_equal(rest, "open")) {
            vst_gate_set(d, true);
            vivian_hook_reply(ctx, "ok");
        } else if (g_str_equal(rest, "close")) {
            vst_gate_set(d, false);
            vivian_hook_reply(ctx, "ok");
        } else {
            vivian_hook_reply(ctx, "unknown");
        }
    } else if (g_str_equal(dup, "abnormal")) {
        const char *msg;

        if (g_str_equal(rest, "mipi")) {
            msg = "VST_MIPI_ABNORMAL";
        } else if (g_str_equal(rest, "camera")) {
            msg = "VST_CAMERA_ABNORMAL";
        } else if (g_str_equal(rest, "dpu")) {
            msg = "VST_ABNORMAL";
        } else {
            vivian_hook_reply(ctx, "unknown");
            return;
        }
        timer_del(d->ready_timer);
        vst_set_state(d, VIVIAN_VST_FAULT, "abnormal");
        vst_report(d, msg);
        vivian_hook_reply(ctx, "ok");
    } else if (g_str_equal(dup, "recover")) {
        if (d->state != VIVIAN_VST_FAULT) {
            vivian_hook_reply(ctx, "error: not abnormal");
            return;
        }
        vst_set_state(d, VIVIAN_VST_OFF, "recover");
        vivian_hook_reply(ctx, "ok");
    } else {
        vivian_hook_reply(ctx, "unknown");
    }
}

void vivian_display_camera_abnormal(VivianDisplay *d)
{
    if (!d || !d->enabled || d->state == VIVIAN_VST_FAULT) {
        return;
    }
    timer_del(d->ready_timer);
    vst_set_state(d, VIVIAN_VST_FAULT, "abnormal");
    vst_report(d, "VST_CAMERA_ABNORMAL");
}

/* ------------------------------------------------------------ lifecycle */

VivianDisplay *vivian_display_new(VivianEPState *s)
{
    VivianDisplay *d = g_new0(VivianDisplay, 1);

    d->s = s;
    return d;
}

static bool vst_parse_size(const char *v, unsigned *w, unsigned *h)
{
    char tail = 0;

    if (sscanf(v, "%ux%u%c", w, h, &tail) != 2 || *w < 1 || *h < 1 ||
        *w > 65535 || *h > 65535) {
        return false;
    }
    return true;
}

bool vivian_display_realize(VivianDisplay *d, Error **errp)
{
    VivianConfig *c = &d->s->cfg;
    int r;

    if (!c->display || g_str_equal(c->display, "off")) {
        d->enabled = false;
    } else if (g_str_equal(c->display, "on")) {
        d->enabled = true;
    } else {
        error_setg(errp, "vivian-ep: display must be 'off' or 'on'");
        return false;
    }
    if (!c->display_gate || !c->display_gate[0] ||
        g_str_equal(c->display_gate, "none")) {
        d->gate_boot = false;
    } else if (g_str_equal(c->display_gate, "boot")) {
        d->gate_boot = true;
    } else {
        error_setg(errp, "vivian-ep: display-gate must be 'none' or 'boot'");
        return false;
    }
    if (c->display_size_dpu && c->display_size_dpu[0] &&
        !vst_parse_size(c->display_size_dpu, &d->want_dpu_w, &d->want_dpu_h)) {
        error_setg(errp, "vivian-ep: display-size-dpu must be \"<w>x<h>\"");
        return false;
    }
    if (c->display_size_bypass && c->display_size_bypass[0] &&
        !vst_parse_size(c->display_size_bypass, &d->want_byp_w,
                        &d->want_byp_h)) {
        error_setg(errp, "vivian-ep: display-size-bypass must be \"<w>x<h>\"");
        return false;
    }
    if (c->display_fps_max == 0) {
        error_setg(errp, "vivian-ep: display-fps-max must be 1 or more");
        return false;
    }
    d->report = c->display_report;
    d->ready_ms = c->display_ready_ms;
    d->boot_timeout_ms = c->display_boot_timeout_ms;
    d->fps_max = c->display_fps_max;
    d->vendor_max = c->display_vendor_max;

    vivian_hooks_register(d->s->hooks, "vst", vst_hook, d,
                          "vst status|gate <open|close>|abnormal "
                          "<mipi|camera|dpu>|recover: display service "
                          "(docs/b12-display-rpc.md)");
    if (!d->enabled) {
        d->realized = true;
        return true;
    }
    r = vivian_literpc_server_add(d->s->lrpc, VIVIAN_VST_NAME,
                                  c->svc_addr_display, vst_serve, d);
    if (r < 0) {
        error_setg(errp, "vivian-ep: " VIVIAN_VST_NAME " at 0x%x: %s",
                   c->svc_addr_display, strerror(-r));
        return false;
    }
    d->ready_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, vst_ready_tick, d);
    d->gate_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, vst_gate_tick, d);
    VLOG_S(d->s->log, VIVIAN_STREAM_VST, "attach",
           "addr=0x%x gate=%s ready=%u report=%d", c->svc_addr_display,
           d->gate_boot ? "boot" : "none", d->ready_ms, d->report);
    d->realized = true;
    return true;
}

void vivian_display_reset(VivianDisplay *d)
{
    if (!d) {
        return;
    }
    if (d->ready_timer) {
        timer_del(d->ready_timer);
    }
    if (d->gate_timer) {
        timer_del(d->gate_timer);
    }
    d->pending = false;
    d->gate_open = false;
    d->shown = 0;
    d->backlight = 0;
    d->have_temp = false;
    d->fc_seen = false;
    vst_set_state(d, VIVIAN_VST_OFF, "reset");
}

void vivian_display_stop_timers(VivianDisplay *d)
{
    if (!d) {
        return;
    }
    if (d->ready_timer) {
        timer_del(d->ready_timer);
    }
    if (d->gate_timer) {
        timer_del(d->gate_timer);
    }
}

void vivian_display_free(VivianDisplay *d)
{
    if (!d) {
        return;
    }
    if (d->ready_timer) {
        timer_free(d->ready_timer);
    }
    if (d->gate_timer) {
        timer_free(d->gate_timer);
    }
    g_free(d);
}
