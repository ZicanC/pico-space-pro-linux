/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: row-parallel helper for the pixel loops (M5.11).
 * Interface and rules: vivian-par.h.
 *
 * A fork-join pool: the caller publishes one job (function, rows, ranges)
 * under the lock, bumps the generation and wakes the workers; worker k runs
 * range k (k >= 1) when there is one, the caller runs range 0, and the caller
 * returns only after every worker has reported the generation done. The lock
 * hand-over is what orders the job's inputs before the workers' reads and the
 * workers' output (pixels, count slots) before the caller's reads.
 *
 * frame-unlock: the same job, run in a window with the BQL released (rules
 * in vivian-par.h). The BQL hand-over orders the model state written before
 * the window before any other BQL holder's reads, and the job's output
 * before the model code that runs after it; the gate makes every other way
 * into the model wait for the window to close.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/main-loop.h"
#include "qemu/thread.h"
#include "exec/icount.h"
#include "hw/core/qdev.h"
#include "system/cpus.h"
#include "vivian-par.h"

typedef struct VivianParWorker {
    VivianPar *p;
    unsigned idx;                   /* 1 .. n - 1: the range it runs */
    QemuThread th;
} VivianParWorker;

struct VivianPar {
    unsigned n;                     /* threads, the caller included */
    bool started;                   /* workers created (on first use) */
    VivianParWorker *w;             /* n - 1 of them */
    QemuMutex lock;
    QemuCond go;                    /* a new generation, or quit */
    QemuCond done;                  /* pending reached 0 */
    uint64_t gen;                   /* job number, bumped per call */
    unsigned pending;               /* workers not yet done with gen */
    bool quit;
    /*
     * A job is in flight (caller side only, set and cleared with the BQL
     * held): catches a second job on the same pool, which the BQL rule and,
     * during a window, the gate make impossible.
     */
    bool busy;
    VivianParGate *gate;            /* NULL: never a window */
    /* the current job; written by the caller under the lock, before gen++ */
    VivianParFn *fn;
    void *opaque;
    unsigned rows, ranges;
};

/* One environment variable: false when it is not set (or empty). */
static bool par_env(const char *name, unsigned *out, bool *bad)
{
    const char *env = g_getenv(name);
    char *end = NULL;
    unsigned long v;

    *bad = false;
    if (!env || !env[0]) {
        return false;
    }
    v = strtoul(env, &end, 10);
    if (!end || *end || v < 1 || v > VIVIAN_PAR_MAX) {
        *bad = true;
        return true;
    }
    *out = (unsigned)v;
    return true;
}

bool vivian_par_threads(uint32_t prop, uint32_t prop_mr, unsigned *out,
                        Error **errp)
{
    static const char *const envs[] = {
        "VIVIAN_FRAME_THREADS",         /* M5.11 round 3, device-wide */
        "VIVIAN_MR_THREADS",            /* round 2 name, alias */
    };
    long ncpu = 1;
    unsigned i;

    if (prop > VIVIAN_PAR_MAX) {
        error_setg(errp, "vivian-ep: frame-threads must be 0 (default) "
                   "or 1..%u", VIVIAN_PAR_MAX);
        return false;
    }
    if (prop_mr > VIVIAN_PAR_MAX) {
        error_setg(errp, "vivian-ep: frame-mr-threads must be 0 (default) "
                   "or 1..%u", VIVIAN_PAR_MAX);
        return false;
    }
    if (prop || prop_mr) {
        *out = prop ? prop : prop_mr;
        return true;
    }
    for (i = 0; i < ARRAY_SIZE(envs); i++) {
        bool bad;

        if (par_env(envs[i], out, &bad)) {
            if (bad) {
                error_setg(errp, "vivian-ep: %s must be 1..%u, got '%s'",
                           envs[i], VIVIAN_PAR_MAX, g_getenv(envs[i]));
                return false;
            }
            return true;
        }
    }
#ifdef _SC_NPROCESSORS_ONLN
    ncpu = sysconf(_SC_NPROCESSORS_ONLN);
#endif
    *out = ncpu < 1 ? 1 : ncpu > 4 ? 4 : (unsigned)ncpu;
    return true;
}

bool vivian_par_unlock(OnOffAuto prop, bool *out, Error **errp)
{
    const char *env;

    if (prop != ON_OFF_AUTO_AUTO) {
        *out = prop == ON_OFF_AUTO_ON;
        return true;
    }
    env = g_getenv("VIVIAN_FRAME_UNLOCK");
    if (!env || !env[0] || !strcmp(env, "off")) {
        *out = false;               /* the default: opt-in (vivian-par.h) */
        return true;
    }
    if (!strcmp(env, "on")) {
        *out = true;
        return true;
    }
    error_setg(errp, "vivian-ep: VIVIAN_FRAME_UNLOCK must be on or off, "
               "got '%s'", env);
    return false;
}

/* ----------------------------------------------------------- the gate */

/*
 * Set on the thread that owns an open window, for the window's duration:
 * a gate wait on that thread would be model code inside a window, which the
 * range-function rule forbids, and would wait for itself.
 */
static __thread bool par_in_window;

void vivian_par_gate_init(VivianParGate *g, DeviceState *dev)
{
    memset(g, 0, sizeof(*g));
    g->dev = dev;
    qemu_cond_init(&g->cond);
}

void vivian_par_gate_destroy(VivianParGate *g)
{
    assert(!g->open);
    vivian_par_gate_stop(g);
    qemu_cond_destroy(&g->cond);
}

/*
 * The main-loop probe: timers of main_loop_tlg run only in main_loop_wait(),
 * i.e. on the thread that runs the main loop (with cocoa that is not the
 * thread that ran realize, so it cannot be recorded there).
 */
static void par_probe(void *opaque)
{
    VivianParGate *g = opaque;

    qemu_thread_get_self(&g->main_thread);
    g->main_known = true;
}

void vivian_par_gate_start(VivianParGate *g, bool pinned)
{
    g->pinned = pinned;
    if (g->enabled && !g->probe) {
        g->probe = timer_new_ns(QEMU_CLOCK_REALTIME, par_probe, g);
        timer_mod(g->probe, 0);
    }
}

void vivian_par_gate_stop(VivianParGate *g)
{
    if (g->probe) {
        timer_free(g->probe);
        g->probe = NULL;
    }
}

bool vivian_par_gate_wait(VivianParGate *g, MemReentrancyGuard *const *own,
                          unsigned n_own)
{
    uint32_t cleared = 0;
    unsigned i;

    assert(bql_locked());
    if (!g->open) {
        return false;
    }
    assert(!par_in_window);
    assert(n_own <= 32);
    for (i = 0; i < n_own; i++) {
        if (own[i] && own[i]->engaged_in_io) {
            own[i]->engaged_in_io = false;
            cleared |= 1u << i;
        }
    }
    g->n_wait++;
    do {
        qemu_cond_wait_bql(&g->cond);
    } while (g->open);
    for (i = 0; i < n_own; i++) {
        if (cleared & (1u << i)) {
            own[i]->engaged_in_io = true;
        }
    }
    return true;
}

void vivian_par_gate_veto(VivianParGate *g, bool on)
{
    assert(bql_locked());
    if (on) {
        g->veto++;
    } else {
        assert(g->veto);
        g->veto--;
    }
}

void vivian_par_gate_allow(VivianParGate *g, bool on)
{
    assert(bql_locked());
    if (on) {
        g->allow++;
    } else {
        assert(g->allow);
        g->allow--;
    }
}

void vivian_par_gate_lend(VivianParGate *g, MemReentrancyGuard *const *guards,
                          unsigned n)
{
    assert(bql_locked());
    assert(!g->open);
    assert(n <= VIVIAN_PAR_LEND_MAX);
    assert(!n || !g->n_lend);       /* no nesting: one tap update at a time */
    g->lend = n ? guards : NULL;
    g->n_lend = n;
}

/* Whether the job about to run may run in a window (BQL held). */
static bool par_window_ok(VivianParGate *g)
{
    if (!g || !g->enabled) {
        return false;
    }
    if (!g->allow || g->veto || !g->pinned || !g->main_known ||
        !qemu_thread_is_self(&g->main_thread) || icount_enabled() ||
        qemu_in_vcpu_thread() ||
        (g->dev && g->dev->mem_reentrancy_guard.engaged_in_io)) {
        g->n_locked++;
        return false;
    }
    return true;
}

static void par_window_open(VivianParGate *g)
{
    unsigned i;

    /* hand off the engaged guards of the caller's chain (vivian-par.h) */
    g->lent = 0;
    for (i = 0; i < g->n_lend; i++) {
        if (g->lend[i]->engaged_in_io) {
            g->lend[i]->engaged_in_io = false;
            g->lent |= 1u << i;
        }
    }
    g->open = true;
    g->n_window++;
    par_in_window = true;
    bql_unlock();
}

static void par_window_close(VivianParGate *g)
{
    unsigned i;

    bql_lock();
    par_in_window = false;
    for (i = 0; i < g->n_lend; i++) {
        if (g->lent & (1u << i)) {
            g->lend[i]->engaged_in_io = true;
        }
    }
    g->lent = 0;
    g->open = false;
    qemu_cond_broadcast(&g->cond);
}

static void par_run(VivianParFn *fn, void *opaque, unsigned rows,
                    unsigned ranges, unsigned i)
{
    unsigned y0 = (unsigned)((uint64_t)rows * i / ranges);
    unsigned y1 = (unsigned)((uint64_t)rows * (i + 1) / ranges);

    fn(opaque, y0, y1, i);
}

static void *par_worker(void *arg)
{
    VivianParWorker *w = arg;
    VivianPar *p = w->p;
    uint64_t seen = 0;              /* workers start before the first job */

    qemu_mutex_lock(&p->lock);
    for (;;) {
        while (!p->quit && p->gen == seen) {
            qemu_cond_wait(&p->go, &p->lock);
        }
        if (p->quit) {
            break;
        }
        seen = p->gen;
        if (w->idx < p->ranges) {
            VivianParFn *fn = p->fn;
            void *opaque = p->opaque;
            unsigned rows = p->rows, ranges = p->ranges;

            qemu_mutex_unlock(&p->lock);
            par_run(fn, opaque, rows, ranges, w->idx);
            qemu_mutex_lock(&p->lock);
        }
        if (--p->pending == 0) {
            qemu_cond_signal(&p->done);
        }
    }
    qemu_mutex_unlock(&p->lock);
    return NULL;
}

VivianPar *vivian_par_new(unsigned threads, VivianParGate *gate)
{
    VivianPar *p = g_new0(VivianPar, 1);

    p->n = threads < 1 ? 1 : threads > VIVIAN_PAR_MAX ? VIVIAN_PAR_MAX
                                                       : threads;
    p->gate = gate;
    qemu_mutex_init(&p->lock);
    qemu_cond_init(&p->go);
    qemu_cond_init(&p->done);
    return p;
}

static void par_start(VivianPar *p)
{
    unsigned i;

    p->w = g_new0(VivianParWorker, p->n - 1);
    for (i = 0; i < p->n - 1; i++) {
        g_autofree char *name = g_strdup_printf("vivian-par/%u", i + 1);

        p->w[i].p = p;
        p->w[i].idx = i + 1;
        qemu_thread_create(&p->w[i].th, name, par_worker, &p->w[i],
                           QEMU_THREAD_JOINABLE);
    }
    p->started = true;
}

void vivian_par_free(VivianPar *p)
{
    unsigned i;

    if (!p) {
        return;
    }
    if (p->started) {
        qemu_mutex_lock(&p->lock);
        p->quit = true;
        qemu_cond_broadcast(&p->go);
        qemu_mutex_unlock(&p->lock);
        for (i = 0; i < p->n - 1; i++) {
            qemu_thread_join(&p->w[i].th);
        }
        g_free(p->w);
    }
    qemu_cond_destroy(&p->done);
    qemu_cond_destroy(&p->go);
    qemu_mutex_destroy(&p->lock);
    g_free(p);
}

unsigned vivian_par_ranges(VivianPar *p, unsigned rows)
{
    unsigned n = p ? p->n : 1;

    if (rows < n) {
        n = rows;
    }
    return n ? n : 1;
}

void vivian_par_rows(VivianPar *p, unsigned rows, VivianParFn *fn,
                     void *opaque)
{
    unsigned ranges = vivian_par_ranges(p, rows);
    bool window;

    /* every user is model code with the BQL held (vivian-types.h) */
    assert(bql_locked());
    if (!p) {
        fn(opaque, 0, rows, 0);
        return;
    }
    assert(!p->busy);
    p->busy = true;
    if (ranges > 1 && !p->started) {
        par_start(p);
    }
    window = par_window_ok(p->gate);
    if (window) {
        par_window_open(p->gate);
    }
    if (ranges == 1) {
        fn(opaque, 0, rows, 0);
    } else {
        qemu_mutex_lock(&p->lock);
        p->fn = fn;
        p->opaque = opaque;
        p->rows = rows;
        p->ranges = ranges;
        p->pending = p->n - 1;
        p->gen++;
        qemu_cond_broadcast(&p->go);
        qemu_mutex_unlock(&p->lock);

        par_run(fn, opaque, rows, ranges, 0);

        qemu_mutex_lock(&p->lock);
        while (p->pending) {
            qemu_cond_wait(&p->done, &p->lock);
        }
        qemu_mutex_unlock(&p->lock);
    }
    if (window) {
        par_window_close(p->gate);
    }
    p->busy = false;
}
