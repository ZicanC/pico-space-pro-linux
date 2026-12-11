/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * svc-unit mocks: virtual clock + timers, the parts of vivian-ep, -vspace,
 * -rpmsg and -ipc that the SERVICES modules use, and the test environment.
 * Behaviour follows the contracts in the module headers (vivian-rpmsg.h,
 * vivian-ipc.h, vivian-vspace.h, vivian-ep.h).
 */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/cutils.h"
#include "qemu/bswap.h"
#include "svcu.h"
#include "vivian-hooks.h"
#include "vivian-vspace.h"
#include "vivian-rpmsg.h"
#include "vivian-ipc.h"
#include "vivian-literpc.h"
#include "vivian-lq.h"
#include "vivian-svc-tracking.h"
#include "vivian-svc-simctl.h"
#include "vivian-svc-sensor.h"
#include "vivian-tsync.h"
#include "vivian-hdma.h"
#include "vivian-boot.h"
#include "vivian-dw.h"

VivianEPState *svcu_s;
bool svcu_vram_enabled = true;
int svcu_rpmsg_send_err;

/* ---------------------------------------------------------------- misc */

void error_setg_internal(Error **errp, const char *fmt, ...)
{
    va_list ap;
    char *m;

    va_start(ap, fmt);
    m = g_strdup_vprintf(fmt, ap);
    va_end(ap);
    if (errp && !*errp) {
        *errp = g_new0(Error, 1);
        (*errp)->msg = m;
    } else {
        fprintf(stderr, "error: %s\n", m);
        g_free(m);
    }
}

void error_free(Error *err)
{
    if (err) {
        g_free(err->msg);
        g_free(err);
    }
}

int qemu_strtou64(const char *nptr, const char **endptr, int base,
                  uint64_t *result)
{
    char *end;

    errno = 0;
    *result = strtoull(nptr, &end, base);
    if (endptr) {
        *endptr = end;
    }
    return (errno || end == nptr || (!endptr && *end)) ? -EINVAL : 0;
}

void memory_region_init_io(MemoryRegion *mr, Object *owner,
                           const MemoryRegionOps *ops, void *opaque,
                           const char *name, uint64_t size)
{
    mr->ops = ops;
    mr->opaque = opaque;
    mr->name = name;
    mr->size = size;
}

/* --------------------------------------------------------------- timers */

struct QEMUTimer {
    QEMUTimerCB *cb;
    void *opaque;
    int64_t expire;
    bool pending;
    uint64_t order;             /* FIFO among equal deadlines */
};

static int64_t g_now;
static GPtrArray *g_timers;
static uint64_t g_order;

int64_t qemu_clock_get_ns(QEMUClockType type)
{
    return g_now;
}

QEMUTimer *timer_new_ns(QEMUClockType type, QEMUTimerCB *cb, void *opaque)
{
    QEMUTimer *t = g_new0(QEMUTimer, 1);

    t->cb = cb;
    t->opaque = opaque;
    if (!g_timers) {
        g_timers = g_ptr_array_new();
    }
    g_ptr_array_add(g_timers, t);
    return t;
}

void timer_mod(QEMUTimer *t, int64_t expire)
{
    t->expire = expire;
    t->pending = true;
    t->order = g_order++;
}

void timer_del(QEMUTimer *t)
{
    t->pending = false;
}

void timer_free(QEMUTimer *t)
{
    if (t) {
        g_ptr_array_remove(g_timers, t);
        g_free(t);
    }
}

bool timer_pending(const QEMUTimer *t)
{
    return t->pending;
}

static QEMUTimer *next_due(int64_t limit)
{
    QEMUTimer *best = NULL;
    guint i;

    for (i = 0; g_timers && i < g_timers->len; i++) {
        QEMUTimer *t = g_ptr_array_index(g_timers, i);
        if (t->pending && t->expire <= limit &&
            (!best || t->expire < best->expire ||
             (t->expire == best->expire && t->order < best->order))) {
            best = t;
        }
    }
    return best;
}

void svcu_clock_step(int64_t ns)
{
    int64_t target = g_now + ns;
    QEMUTimer *t;

    while ((t = next_due(target))) {
        if (t->expire > g_now) {
            g_now = t->expire;
        }
        t->pending = false;
        t->cb(t->opaque);
    }
    g_now = target;
}

int64_t svcu_clock(void)
{
    return g_now;
}

/* ----------------------------------------------------------- vivian-ep */

static bool g_bme = true;

void vivian_link_notifier_add(VivianEPState *s, Notifier *n)
{
    notifier_list_add(&s->link_notifiers, n);
}

VivianLinkState vivian_link_state(VivianEPState *s)
{
    return s->link;
}

bool vivian_link_is_up(VivianEPState *s)
{
    return s->link == VIVIAN_LINK_UP;
}

unsigned vivian_link_cycle(VivianEPState *s)
{
    return s->cycle;
}

bool vivian_bus_master(VivianEPState *s)
{
    return g_bme;
}

void svcu_set_bme(bool on)
{
    g_bme = on;
}

void svcu_set_link(VivianLinkState st)
{
    VivianEPState *s = svcu_s;
    VivianLinkEvent ev = { .old_state = s->link, .new_state = st };

    if (st == s->link) {
        return;
    }
    if (st == VIVIAN_LINK_UP && s->link == VIVIAN_LINK_DOWN) {
        s->cycle++;
    }
    ev.cycle = s->cycle;
    s->link = st;
    if (st == VIVIAN_LINK_DOWN) {
        vivian_log_sym_del_prefix(s->log, "ap:");
    }
    VLOG_S(s->log, VIVIAN_STREAM_PCI, "link", "state=%s cycle=%u",
           st == VIVIAN_LINK_UP ? "up" : st == VIVIAN_LINK_DOWN ? "down"
                                                                : "suspended",
           s->cycle);
    notifier_list_notify(&s->link_notifiers, &ev);
}

/*
 * Mocks used by the fake boot stage (stage B7): per-vector MSI mask with its
 * notifier list, the (4,6) in-flight state of vivian-mbox, the handshake
 * kick of vivian-ipc and the forced link state of vivian-ep.
 */
static uint32_t g_msi_mask;
static unsigned g_hs_kicks;
static bool g_forced_down;
static bool g_mbox_manual;
static unsigned g_mbox_pending;

void vivian_msi_mask_notifier_add(VivianEPState *s, Notifier *n)
{
    notifier_list_add(&s->msi_mask_notifiers, n);
}

bool vivian_msi_is_masked(VivianEPState *s, unsigned v)
{
    return v < VIVIAN_MSI_NVEC && (g_msi_mask & (1u << v));
}

void svcu_set_msi_mask(unsigned v, bool masked)
{
    VivianMsiMaskEvent ev = { .vector = v, .masked = masked };

    if (masked == vivian_msi_is_masked(svcu_s, v)) {
        return;
    }
    g_msi_mask ^= 1u << v;
    notifier_list_notify(&svcu_s->msi_mask_notifiers, &ev);
}

unsigned vivian_mbox_pending(VivianMbox *mb, unsigned chan)
{
    return chan == VIVIAN_BOOT_CHAN ? g_mbox_pending : 0;
}

void svcu_mbox_manual(bool on)
{
    g_mbox_manual = on;
    g_mbox_pending = 0;
}

void svcu_mbox_ack(void)
{
    g_mbox_pending = 0;
    vivian_boot_ap_ack(svcu_s->boot, VIVIAN_BOOT_CHAN);
}

void vivian_ipc_hs_kick(VivianIPC *ipc)
{
    g_hs_kicks++;
}

unsigned svcu_hs_kicks(void)
{
    return g_hs_kicks;
}

void vivian_link_force_down(VivianEPState *s)
{
    g_forced_down = true;
    svcu_set_link(VIVIAN_LINK_DOWN);
}

void vivian_link_force_up(VivianEPState *s)
{
    g_forced_down = false;
}

bool vivian_link_is_forced_down(VivianEPState *s)
{
    return g_forced_down;
}

/*
 * MSI and BAR mocks of vivian-ep used by the HDMA engine (stage B6). One
 * fake BAR4 of 0x100000 bytes at SVCU_BAR4_BASE whose first 0x10000 bytes
 * translate to the V RAM region at VIVIAN_V_HDMA_LL, and 32 vectors whose
 * message is (SVCU_MSI_ADDR, SVCU_MSI_DATA0 + v).
 */
static GArray *g_msi;               /* SvcuMsi */

int vivian_msi_lookup(VivianEPState *s, uint64_t addr, uint32_t data)
{
    if (addr != SVCU_MSI_ADDR || data < SVCU_MSI_DATA0 ||
        data >= SVCU_MSI_DATA0 + VIVIAN_MSI_NVEC) {
        return -1;
    }
    return data - SVCU_MSI_DATA0;
}

void vivian_msi_message(VivianEPState *s, uint64_t addr, uint32_t data)
{
    SvcuMsi m = { addr, data, vivian_msi_lookup(s, addr, data) };

    if (s->link != VIVIAN_LINK_UP || !g_bme) {
        VLOG_X(s->log, VIVIAN_STREAM_PCI, "msi-drop", "raw=1 addr=0x%" PRIx64
               " data=0x%x why=%s", addr, data,
               g_bme ? "link-down" : "bme-off");
        return;
    }
    g_array_append_val(g_msi, m);
    if (m.vector >= 0) {
        VLOG_D(s->log, VIVIAN_STREAM_PCI, "msi", "v=%d", m.vector);
    }
}

const char *vivian_msi_addr_sym(uint64_t addr, VivianStr *b)
{
    if (addr == SVCU_MSI_ADDR) {
        return "its";
    }
    g_snprintf(b->s, sizeof(b->s), "0x%" PRIx64, addr);
    return b->s;
}

unsigned svcu_msi_count(void)
{
    return g_msi->len;
}

const SvcuMsi *svcu_msi_last(void)
{
    return g_msi->len ? &g_array_index(g_msi, SvcuMsi, g_msi->len - 1) : NULL;
}

void svcu_msi_clear(void)
{
    g_array_set_size(g_msi, 0);
}

uint64_t vivian_bar_addr(VivianEPState *s, int pci_bar)
{
    return pci_bar == 4 ? SVCU_BAR4_BASE : PCI_BAR_UNMAPPED;
}

bool vivian_addr_in_own_bar(VivianEPState *s, uint64_t addr, uint64_t len)
{
    return addr + len > SVCU_BAR4_BASE && addr < SVCU_BAR4_BASE + 0x100000;
}

bool vivian_dw_translate(VivianDW *dw, int pci_bar, hwaddr off, uint64_t *va)
{
    if (pci_bar != 4 || off >= SVCU_LL_SIZE) {
        return false;
    }
    *va = VIVIAN_V_HDMA_LL + off;
    return true;
}

/* --------------------------------------------------------- vivian-vspace */

struct VivianVSpace {
    uint8_t *lqbuf;             /* VIVIAN_V_LQ_BUF .. + VIVIAN_V_LQ_BUF_SIZE */
    uint8_t *sram;              /* VIVIAN_V_SH_SRAM .. + SVCU_SRAM_SIZE */
    uint8_t *ll;                /* VIVIAN_V_HDMA_LL  .. + SVCU_LL_SIZE */
    uint8_t *xfer;              /* VIVIAN_V_HDMA_XFER .. + SVCU_XFER_SIZE */
    GHashTable *io;             /* va -> MemoryRegion* */
};

static struct VivianVSpace g_vs;
static uint8_t *g_apmem;

void vivian_vspace_add_io(VivianVSpace *vs, uint64_t va, MemoryRegion *mr)
{
    g_hash_table_insert(vs->io, g_memdup2(&va, sizeof(va)), mr);
}

/* the mock V RAM regions, in ascending order of address */
static const struct { uint64_t va, size; size_t off; } g_vram[] = {
    { VIVIAN_V_HDMA_LL,   SVCU_LL_SIZE,        offsetof(VivianVSpace, ll) },
    { VIVIAN_V_HDMA_XFER, SVCU_XFER_SIZE,      offsetof(VivianVSpace, xfer) },
    { VIVIAN_V_SH_SRAM,   SVCU_SRAM_SIZE,      offsetof(VivianVSpace, sram) },
    { VIVIAN_V_LQ_BUF,    VIVIAN_V_LQ_BUF_SIZE, offsetof(VivianVSpace, lqbuf) },
};

void *vivian_vspace_ram_ptr(VivianVSpace *vs, uint64_t va, uint64_t len)
{
    unsigned i;

    if (!svcu_vram_enabled) {
        return NULL;
    }
    for (i = 0; i < ARRAY_SIZE(g_vram); i++) {
        if (va >= g_vram[i].va && len <= g_vram[i].size &&
            va - g_vram[i].va <= g_vram[i].size - len) {
            return *(uint8_t **)((char *)vs + g_vram[i].off) +
                   (va - g_vram[i].va);
        }
    }
    return NULL;
}

void *vivian_vspace_ram_span(VivianVSpace *vs, uint64_t va, uint64_t maxlen,
                             uint64_t *span)
{
    uint64_t gap = UINT64_MAX - va;
    unsigned i;

    for (i = 0; i < ARRAY_SIZE(g_vram); i++) {
        if (va >= g_vram[i].va && va - g_vram[i].va < g_vram[i].size) {
            *span = MIN(maxlen, g_vram[i].size - (va - g_vram[i].va));
            return *(uint8_t **)((char *)vs + g_vram[i].off) +
                   (va - g_vram[i].va);
        }
        if (g_vram[i].va > va) {
            gap = MIN(gap, g_vram[i].va - va);
        }
    }
    *span = MIN(maxlen, MAX(gap, 1));
    return NULL;
}

/* vivian-tsync is not part of svc-unit: the peer is always off here */
bool vivian_tsync_vclock(VivianTsync *ts, int64_t t_ns, uint64_t *vts)
{
    return false;
}

uint8_t *svcu_vram(uint64_t va, uint64_t len)
{
    bool en = svcu_vram_enabled;
    uint8_t *p;

    svcu_vram_enabled = true;
    p = vivian_vspace_ram_ptr(&g_vs, va, len);
    svcu_vram_enabled = en;
    assert(p);
    return p;
}

MemoryRegion *svcu_io(uint64_t va)
{
    GHashTableIter it;
    gpointer k, v;

    g_hash_table_iter_init(&it, g_vs.io);
    while (g_hash_table_iter_next(&it, &k, &v)) {
        uint64_t base = *(uint64_t *)k;
        MemoryRegion *mr = v;
        if (va >= base && va < base + mr->size) {
            return mr;
        }
    }
    return NULL;
}

uint64_t svcu_io_read(uint64_t va, unsigned size)
{
    GHashTableIter it;
    gpointer k, v;

    g_hash_table_iter_init(&it, g_vs.io);
    while (g_hash_table_iter_next(&it, &k, &v)) {
        uint64_t base = *(uint64_t *)k;
        MemoryRegion *mr = v;
        if (va >= base && va < base + mr->size) {
            return mr->ops->read(mr->opaque, va - base, size);
        }
    }
    assert(!"no I/O region");
    return 0;
}

void svcu_io_write(uint64_t va, uint64_t val, unsigned size)
{
    GHashTableIter it;
    gpointer k, v;

    g_hash_table_iter_init(&it, g_vs.io);
    while (g_hash_table_iter_next(&it, &k, &v)) {
        uint64_t base = *(uint64_t *)k;
        MemoryRegion *mr = v;
        if (va >= base && va < base + mr->size) {
            mr->ops->write(mr->opaque, va - base, val, size);
            return;
        }
    }
    assert(!"no I/O region");
}

uint8_t *svcu_ap(uint64_t addr, uint64_t len)
{
    assert(addr >= SVCU_AP_BASE && addr + len <= SVCU_AP_BASE + SVCU_AP_SIZE);
    return g_apmem + (addr - SVCU_AP_BASE);
}

static bool ap_ok(VivianEPState *s, uint64_t addr, uint64_t len,
                  const char *who)
{
    VivianStr b;

    if (!g_bme || s->link == VIVIAN_LINK_DOWN) {
        VLOG_X(s->log, VIVIAN_STREAM_PCI, "dma-drop", "why=%s addr=%s who=%s",
               g_bme ? "link-down" : "bme-off",
               vivian_log_ap_addr(s->log, addr, &b), who);
        return false;
    }
    if (addr < SVCU_AP_BASE || len > SVCU_AP_SIZE ||
        addr - SVCU_AP_BASE > SVCU_AP_SIZE - len) {
        VLOG_X(s->log, VIVIAN_STREAM_PCI, "dma-fail", "addr=%s len=0x%" PRIx64
               " who=%s", vivian_log_ap_addr(s->log, addr, &b), len, who);
        return false;
    }
    return true;
}

bool vivian_dma_read(VivianEPState *s, uint64_t addr, void *buf, uint64_t len,
                     const char *who)
{
    if (!ap_ok(s, addr, len, who)) {
        return false;
    }
    memcpy(buf, svcu_ap(addr, len), len);
    return true;
}

bool vivian_dma_write(VivianEPState *s, uint64_t addr, const void *buf,
                      uint64_t len, const char *who)
{
    if (!ap_ok(s, addr, len, who)) {
        return false;
    }
    memcpy(svcu_ap(addr, len), buf, len);
    return true;
}

bool vivian_dma_ld32(VivianEPState *s, uint64_t addr, uint32_t *val,
                     const char *who)
{
    *val = 0;
    if (!ap_ok(s, addr, 4, who)) {
        return false;
    }
    *val = ldl_le_p(svcu_ap(addr, 4));
    return true;
}

bool vivian_dma_st32(VivianEPState *s, uint64_t addr, uint32_t val,
                     const char *who)
{
    if (!ap_ok(s, addr, 4, who)) {
        return false;
    }
    stl_le_p(svcu_ap(addr, 4), val);
    return true;
}

void vivian_dma_register(VivianEPState *s, const char *sym, uint64_t addr,
                         uint64_t size, uint64_t slot, const char *who)
{
    if (sym && *sym) {
        vivian_log_sym_set(s->log, sym, addr, size, slot);
    }
    if (addr < VIVIAN_IOVA_LO || addr + size > VIVIAN_IOVA_HI) {
        g_autofree char *key = g_strdup_printf("iova:%s", who);
        if (vivian_log_once(s->log, key)) {
            VLOG_X(s->log, VIVIAN_STREAM_PCI, "dma-outside-iova",
                   "addr=0x%" PRIx64 " size=0x%" PRIx64 " who=%s", addr, size,
                   who);
        }
    }
}

/* ---------------------------------------------------------- vivian-rpmsg */

typedef struct Ept {
    VivianRpmsgRxFn fn;
    void *opaque;
} Ept;

struct VivianRpmsg {
    GHashTable *epts;
    GArray *v2a;                /* SvcuFrame */
};

static struct VivianRpmsg g_rp;

int vivian_rpmsg_ept_add(VivianRpmsg *rp, uint32_t vaddr, const char *name,
                         VivianRpmsgRxFn fn, void *opaque)
{
    Ept *e;

    if (g_hash_table_contains(rp->epts, GUINT_TO_POINTER(vaddr))) {
        return -EEXIST;
    }
    e = g_new0(Ept, 1);
    e->fn = fn;
    e->opaque = opaque;
    g_hash_table_insert(rp->epts, GUINT_TO_POINTER(vaddr), e);
    return 0;
}

void vivian_rpmsg_ept_del(VivianRpmsg *rp, uint32_t vaddr)
{
    g_hash_table_remove(rp->epts, GUINT_TO_POINTER(vaddr));
}

static void rp_log(bool a2v, uint32_t src, uint32_t dst, const void *data,
                   size_t len, bool drop)
{
    VivianLog *log = svcu_s->log;
    uint32_t v = a2v ? dst : src, ap = a2v ? src : dst;
    unsigned k = vivian_log_ape(log, ap);
    g_autofree char *d = vivian_log_fmt_data(data, len);
    VivianStr st;

    if (a2v) {
        VLOG_S(log, vivian_log_stream_rpmsg(&st, v), "rpmsg",
               "dir=a2v src=ape#%u dst=0x%x len=%zu %s raw=0x%x%s", k, v, len,
               d, ap, drop ? " drop=1" : "");
    } else {
        VLOG_S(log, vivian_log_stream_rpmsg(&st, v), "rpmsg",
               "dir=v2a src=0x%x dst=ape#%u len=%zu %s raw=0x%x", v, k, len, d,
               ap);
    }
}

int vivian_rpmsg_send(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                      const void *data, size_t len)
{
    SvcuFrame f = { .src = src, .dst = dst, .len = len };

    if (len > VIVIAN_RPMSG_MTU) {
        return -EINVAL;
    }
    if (svcu_rpmsg_send_err) {
        return svcu_rpmsg_send_err;
    }
    memcpy(f.data, data, len);
    g_array_append_val(rp->v2a, f);
    rp_log(false, src, dst, data, len, false);
    return 0;
}

void vivian_rpmsg_rx(VivianRpmsg *rp, uint32_t src, uint32_t dst,
                     const uint8_t *data, size_t len)
{
    Ept *e = g_hash_table_lookup(rp->epts, GUINT_TO_POINTER(dst));

    rp_log(true, src, dst, data, len, !e);
    if (e) {
        e->fn(e->opaque, src, dst, data, len);
    }
}

bool svcu_a2v(uint32_t src, uint32_t dst, const void *data, size_t len)
{
    bool known = g_hash_table_contains(g_rp.epts, GUINT_TO_POINTER(dst));
    g_autofree uint8_t *copy = g_memdup2(data, len ? len : 1);

    vivian_rpmsg_rx(&g_rp, src, dst, copy, len);
    return known;
}

unsigned svcu_v2a_count(void)
{
    return g_rp.v2a->len;
}

const SvcuFrame *svcu_v2a_last(void)
{
    return g_rp.v2a->len ? &g_array_index(g_rp.v2a, SvcuFrame,
                                          g_rp.v2a->len - 1) : NULL;
}

/* ------------------------------------------------------------ vivian-ipc */

typedef struct IpcH {
    VivianIpcMsgFn fn;
    void *opaque;
} IpcH;

struct VivianIPC {
    GHashTable *h;
    GArray *v2a;                /* SvcuIpc */
};

static struct VivianIPC g_ipc;

void vivian_ipc_register_msgid(VivianIPC *ipc, uint32_t msg_id,
                               VivianIpcMsgFn fn, void *opaque)
{
    IpcH *h = g_new0(IpcH, 1);

    h->fn = fn;
    h->opaque = opaque;
    g_hash_table_insert(ipc->h, GUINT_TO_POINTER(msg_id), h);
}

int vivian_ipc_send(VivianIPC *ipc, unsigned chan, const uint32_t *w,
                    unsigned n)
{
    SvcuIpc m = { .chan = chan, .n = n };
    g_autofree char *words = NULL;
    VivianStr st;

    assert(n >= 1 && n <= VIVIAN_IPC_WORDS);
    if (VIVIAN_MSGID_RX_CHAN(w[0]) != chan || chan < 1 || chan > 8) {
        return -EINVAL;
    }
    if (svcu_s->link != VIVIAN_LINK_UP) {
        return -EAGAIN;
    }
    memcpy(m.w, w, n * 4);
    g_array_append_val(ipc->v2a, m);
    if (chan == VIVIAN_BOOT_CHAN && g_mbox_manual) {
        g_mbox_pending++;
    }
    words = vivian_log_fmt_words(w, n);
    VLOG_S(svcu_s->log, vivian_log_stream_lipc(&st, w[0]), "ipc-rx",
           "d=4 c=%u mode=reg %s", chan, words);
    return 0;
}

bool svcu_ipc_a2v(int dom, int chan, const uint32_t *w, unsigned n)
{
    IpcH *h = g_hash_table_lookup(g_ipc.h, GUINT_TO_POINTER(w[0]));
    VivianIpcMsg m = { .n = n };

    memcpy(m.w, w, n * 4);
    if (!h) {
        return false;
    }
    h->fn(h->opaque, dom, chan, &m);
    return true;
}

unsigned svcu_ipc_count(void)
{
    return g_ipc.v2a->len;
}

const SvcuIpc *svcu_ipc_last(void)
{
    return g_ipc.v2a->len ? &g_array_index(g_ipc.v2a, SvcuIpc,
                                           g_ipc.v2a->len - 1) : NULL;
}

/* ----------------------------------------------------------- environment */

static char *g_log_path;
static char *g_hook_reply;

static void qmp_done(void *opaque, const char *reply, size_t len)
{
    g_free(g_hook_reply);
    g_hook_reply = g_strndup(reply, len);
}

const char *svcu_hook(const char *line)
{
    vivian_hooks_exec(svcu_s->hooks, VIVIAN_HOOK_SRC_QMP, line, qmp_done,
                      NULL);
    return g_hook_reply ? g_hook_reply : "";
}

const char *svcu_hook_last(void)
{
    return g_hook_reply ? g_hook_reply : "";
}

void svcu_init(const char *log_path, void (*cfg_fn)(VivianConfig *c))
{
    VivianEPState *s = g_new0(VivianEPState, 1);
    VivianLogConfig lc = { .vtime = false, .coalesce = true };
    Error *err = NULL;

    g_now = 0;
    g_bme = true;
    svcu_vram_enabled = true;
    svcu_rpmsg_send_err = 0;
    svcu_s = s;
    s->cfg.svc_addr_tracking = VIVIAN_RPMSG_ADDR_TRACKING;
    s->cfg.svc_addr_simctl = VIVIAN_RPMSG_ADDR_SIMCTL;
    s->cfg.slam_rate_hz = 100;
    s->cfg.svc_addr_sensor = VIVIAN_RPMSG_ADDR_SENSOR;
    s->cfg.vclock_offset_ns = 1000000000000ULL;
    s->cfg.hdma_ap_chans = 3;
    s->cfg.bl_req_gap_us = 1000;
    s->cfg.bl_resend_max = 3;
    s->cfg.bl_noreply_ms = 200;
    s->cfg.bl_handover_delay_ms = 100;
    s->cfg.bl_relink_ms = 50;
    s->cfg.bl_capture_max = 0x100000;
    g_msi_mask = 0;
    g_hs_kicks = 0;
    g_forced_down = false;
    g_mbox_manual = false;
    g_mbox_pending = 0;
    if (cfg_fn) {
        cfg_fn(&s->cfg);
    }
    notifier_list_init(&s->link_notifiers);
    notifier_list_init(&s->msi_mask_notifiers);
    s->link = VIVIAN_LINK_DOWN;

    g_vs.lqbuf = g_malloc0(VIVIAN_V_LQ_BUF_SIZE);
    g_vs.sram = g_malloc0(SVCU_SRAM_SIZE);
    g_vs.ll = g_malloc0(SVCU_LL_SIZE);
    g_vs.xfer = g_malloc0(SVCU_XFER_SIZE);
    g_msi = g_array_new(false, true, sizeof(SvcuMsi));
    g_vs.io = g_hash_table_new_full(g_int64_hash, g_int64_equal, g_free, NULL);
    g_apmem = g_malloc0(SVCU_AP_SIZE);
    g_rp.epts = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL,
                                      g_free);
    g_rp.v2a = g_array_new(false, true, sizeof(SvcuFrame));
    g_ipc.h = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL,
                                    g_free);
    g_ipc.v2a = g_array_new(false, true, sizeof(SvcuIpc));

    s->log = vivian_log_new();
    g_free(g_log_path);
    g_log_path = g_strdup(log_path);
    if (!vivian_log_open(s->log, log_path, &lc, &err)) {
        fprintf(stderr, "log: %s\n", err->msg);
        exit(2);
    }
    s->hooks = vivian_hooks_new(s);
    s->vspace = &g_vs;
    s->rpmsg = &g_rp;
    s->ipc = &g_ipc;
    s->lrpc = vivian_literpc_new(s);
    s->lq = vivian_lq_new(s);
    s->trk = vivian_trk_new(s);
    s->simctl = vivian_simctl_new(s);
    s->sns = vivian_sns_new(s);
    s->hdma = vivian_hdma_new(s);
    s->boot = vivian_boot_new(s);
    if (!vivian_literpc_realize(s->lrpc, &err) ||
        !vivian_hdma_realize(s->hdma, &err) ||
        !vivian_boot_realize(s->boot, &err) ||
        !vivian_lq_realize(s->lq, &err) ||
        !vivian_trk_realize(s->trk, &err) ||
        !vivian_simctl_realize(s->simctl, &err) ||
        !vivian_sns_realize(s->sns, &err) ||
        !vivian_hooks_realize(s->hooks, &err)) {
        fprintf(stderr, "realize: %s\n", err ? err->msg : "?");
        exit(2);
    }
    svcu_reset();
}

void svcu_reset(void)
{
    VivianEPState *s = svcu_s;

    VLOG_S(s->log, VIVIAN_STREAM_PCI, "reset", NULL);
    s->link = VIVIAN_LINK_DOWN;
    vivian_literpc_reset(s->lrpc);
    vivian_lq_reset(s->lq);
    vivian_trk_reset(s->trk);
    vivian_simctl_reset(s->simctl);
    vivian_sns_reset(s->sns);
    vivian_hdma_reset(s->hdma);
    vivian_boot_reset(s->boot);
    vivian_hooks_reset(s->hooks);
    svcu_msi_clear();
}

void svcu_fini(void)
{
    VivianEPState *s = svcu_s;

    vivian_boot_stop_timers(s->boot);
    vivian_boot_free(s->boot);
    vivian_hdma_free(s->hdma);
    vivian_sns_free(s->sns);
    vivian_simctl_free(s->simctl);
    vivian_trk_free(s->trk);
    vivian_lq_free(s->lq);
    vivian_literpc_free(s->lrpc);
    vivian_hooks_free(s->hooks);
    vivian_log_close(s->log);
    vivian_log_free(s->log);
    g_free(g_vs.lqbuf);
    g_free(g_vs.sram);
    g_free(g_vs.ll);
    g_free(g_vs.xfer);
    g_array_free(g_msi, true);
    g_hash_table_destroy(g_vs.io);
    g_free(g_apmem);
    g_hash_table_destroy(g_rp.epts);
    g_array_free(g_rp.v2a, true);
    g_hash_table_destroy(g_ipc.h);
    g_array_free(g_ipc.v2a, true);
    g_clear_pointer(&g_hook_reply, g_free);
    if (g_timers && g_timers->len) {
        fprintf(stderr, "svcu: %u timers not freed\n", g_timers->len);
        exit(3);
    }
    g_free(s);
    svcu_s = NULL;
}

char *svcu_log_text(void)
{
    char *t = NULL;

    vivian_log_flush(svcu_s->log);
    if (!g_file_get_contents(g_log_path, &t, NULL, NULL)) {
        return g_strdup("");
    }
    return t;
}

int svcu_log_count(const char *substr)
{
    g_autofree char *t = svcu_log_text();
    g_auto(GStrv) lines = g_strsplit(t, "\n", -1);
    int n = 0, i;

    for (i = 0; lines[i]; i++) {
        if (lines[i][0] != '#' && strstr(lines[i], substr)) {
            n++;
        }
    }
    return n;
}

const char *svcu_log_last(const char *substr)
{
    static char buf[4096];
    g_autofree char *t = svcu_log_text();
    g_auto(GStrv) lines = g_strsplit(t, "\n", -1);
    int i;

    buf[0] = 0;
    for (i = 0; lines[i]; i++) {
        if (lines[i][0] != '#' && strstr(lines[i], substr)) {
            const char *p = strchr(lines[i], ' ');      /* drop the seq */
            g_strlcpy(buf, p ? p + 1 : lines[i], sizeof(buf));
        }
    }
    return buf;
}
