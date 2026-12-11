/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: transcript v2 (docs/device-spec.md section 14).
 * Owner: CORE. Status: IMPLEMENTED (writer, coalescing, symbol
 * registry, AP endpoint renumbering, data/word formatting).
 *
 * One line per event, appended to the file named by the device property
 * "transcript" (truncated at realize; NULL/empty = logging off):
 *
 *   <seq> <cls> <stream> <event> [key=value ...] [@<ns>]
 *   <seq> A <stream> R|W <space>+0x<off> <size> 0x<value> [sym=..] [val=..] [xN] [@<ns>]
 *
 * seq   decimal line number, from 0 (header comment line excluded)
 * cls   A access (trapped MMIO / config cycle), D device action (MSI, DMA,
 *       message sent), S protocol decode, B background (not compared),
 *       X diagnostic (compared separately)
 * @ns   QEMU_CLOCK_VIRTUAL, only with transcript-vtime=on
 *
 * Numbers are hex with 0x. Values of an access line have exactly 2*size hex
 * digits. Consecutive identical reads (same stream, space, offset, size and
 * value, nothing else logged in between) are coalesced into one line with
 * " xN" (N >= 2) when transcript-coalesce=on (default, spec N6).
 *
 * Streams (spec 14.1): pci, pci.mask, cfg, iatu, dbi, hdma, ipc.d<d>c<c>,
 * lipc.0x<msg_id>, hs, rsc, vq0, vq1, rpmsg.v0x<vaddr>, lq, pm, hook, model.
 * Use the VIVIAN_STREAM_* names and the vivian_log_stream_*() helpers so
 * that every module spells them identically.
 *
 * Context: BQL held (see vivian-types.h). Strings passed in are copied or
 * consumed before return; nothing is retained. Every function accepts a
 * log that is not open (logging disabled) and then does nothing cheap.
 */

#ifndef HW_MISC_VIVIAN_LOG_H
#define HW_MISC_VIVIAN_LOG_H

#include "vivian-types.h"

/* stream names */
#define VIVIAN_STREAM_PCI       "pci"       /* reset, pci-cmd, msi-cfg, msi, link */
#define VIVIAN_STREAM_PCI_MASK  "pci.mask"  /* msi-mask (excluded by N7) */
#define VIVIAN_STREAM_CFG       "cfg"       /* raw config cycles (transcript-config) */
#define VIVIAN_STREAM_IATU      "iatu"
#define VIVIAN_STREAM_DBI       "dbi"
#define VIVIAN_STREAM_HDMA      "hdma"
#define VIVIAN_STREAM_HS        "hs"
#define VIVIAN_STREAM_RSC       "rsc"
#define VIVIAN_STREAM_VQ0       "vq0"
#define VIVIAN_STREAM_VQ1       "vq1"
#define VIVIAN_STREAM_LQ        "lq"
#define VIVIAN_STREAM_PM        "pm"
#define VIVIAN_STREAM_HOOK      "hook"
#define VIVIAN_STREAM_MODEL     "model"     /* model diagnostics (unimplemented, ...) */

typedef struct VivianLogConfig {
    bool vtime;         /* transcript-vtime: append " @<ns>" */
    bool coalesce;      /* transcript-coalesce: N6 read coalescing */
} VivianLogConfig;

/* Scratch buffer for formatted fragments (stream names, symbols). */
typedef struct VivianStr {
    char s[96];
} VivianStr;

/* ------------------------------------------------------------ lifecycle */
VivianLog *vivian_log_new(void);
/* NULL or empty path: logging disabled, returns true. */
bool vivian_log_open(VivianLog *log, const char *path,
                     const VivianLogConfig *cfg, Error **errp);
/* Flushes a pending coalesced read, closes the file. Idempotent. */
void vivian_log_close(VivianLog *log);
void vivian_log_free(VivianLog *log);
bool vivian_log_enabled(const VivianLog *log);
/* Writes out a pending coalesced read now. */
void vivian_log_flush(VivianLog *log);

/* ---------------------------------------------------------------- lines */
/*
 * Access line (cls A). space: cfg dbi hdma iatu mbx plc.scp plc.a55 plc.sh0
 * plc.sh1 cpuss rsc lqtbl bar0 bar2 bar4 (spec 14.1). sym/val may be NULL.
 */
void vivian_log_access(VivianLog *log, const char *stream, bool is_write,
                       const char *space, uint64_t off, unsigned size,
                       uint64_t value, const char *sym, const char *val);

/*
 * Event line: "<seq> <cls> <stream> <event>" followed by " " and the
 * formatted key=value tail when fmt is non-NULL and non-empty.
 * cls is one of 'D', 'S', 'B', 'X' ('A' is reserved for vivian_log_access).
 */
void vivian_log_event(VivianLog *log, char cls, const char *stream,
                      const char *event, const char *fmt, ...)
    G_GNUC_PRINTF(5, 6);
void vivian_log_eventv(VivianLog *log, char cls, const char *stream,
                       const char *event, const char *fmt, va_list ap)
    G_GNUC_PRINTF(5, 0);

#define VLOG_D(log, stream, ev, ...) \
    vivian_log_event((log), 'D', (stream), (ev), __VA_ARGS__)
#define VLOG_S(log, stream, ev, ...) \
    vivian_log_event((log), 'S', (stream), (ev), __VA_ARGS__)
#define VLOG_B(log, stream, ev, ...) \
    vivian_log_event((log), 'B', (stream), (ev), __VA_ARGS__)
#define VLOG_X(log, stream, ev, ...) \
    vivian_log_event((log), 'X', (stream), (ev), __VA_ARGS__)

/*
 * Stub marker: logs "X model unimplemented mod=<module> fn=<what>" the
 * first time a (module, what) pair is seen during the run, then never again.
 */
void vivian_log_unimpl(VivianLog *log, const char *module, const char *what);

/*
 * Rate limiter for diagnostics that must appear once per key per run
 * (X vmiss per 4 KiB page, X dma-outside-iova per user, ...): returns true
 * the first time key is seen, false afterwards. Works with logging off.
 */
bool vivian_log_once(VivianLog *log, const char *key);

/* -------------------------------------------------- stream name helpers */
const char *vivian_log_stream_ipc(VivianStr *b, int dom, int chan);  /* ipc.d4c2 */
const char *vivian_log_stream_lipc(VivianStr *b, uint32_t msg_id);   /* lipc.0x2223130a */
const char *vivian_log_stream_rpmsg(VivianStr *b, uint32_t vaddr);   /* rpmsg.v0x406 */

/* ------------------------------------------------ symbol registry (N3) */
/*
 * Registers (or replaces, by name) a named address range [base, base+size).
 * slot == 0: addresses format as "<name>+0x<off>" ("<name>" when off == 0).
 * slot  > 0: as "<name>[i]+0x<off>" with i = off / slot (rpmsgbuf, 1024).
 * Names in use: bar0 bar2 bar4 (BAR bus addresses, kept current by
 * vivian-ep), ap:ipcbuf ap:vring0 ap:vring1 ap:rpmsgbuf ap:lqbuf (AP DMA
 * addresses learnt from the protocol; register BEFORE printing the line
 * that introduces them, N15). Lookup prefers the most recently set match.
 */
void vivian_log_sym_set(VivianLog *log, const char *name, uint64_t base,
                        uint64_t size, uint64_t slot);
void vivian_log_sym_del(VivianLog *log, const char *name);
/* Removes every symbol whose name starts with prefix (e.g. "ap:" at link down). */
void vivian_log_sym_del_prefix(VivianLog *log, const char *prefix);

/*
 * AP DMA address -> registered "ap:*" symbol, else "ap:?k" (k = first-
 * appearance order of the exact address, run-global), "0x0" for 0.
 */
const char *vivian_log_ap_addr(VivianLog *log, uint64_t addr, VivianStr *b);
/* PCI bus address -> "barN+0x<off>" if inside a bar symbol, else raw hex. */
const char *vivian_log_bus_addr(VivianLog *log, uint64_t addr, VivianStr *b);

/*
 * N4: AP rpmsg endpoint address -> k for "ape#k"; AP address 0 is always 0,
 * others are numbered 1, 2, ... in first-appearance order (run-global).
 */
unsigned vivian_log_ape(VivianLog *log, uint32_t ap_addr);

/* ----------------------------------------------------- formatting tails */
/* "w=[0x..,0x..]" for n words (no spaces). Caller frees with g_free(). */
char *vivian_log_fmt_words(const uint32_t *w, unsigned n);
/*
 * "data=<hex>" of at most 256 bytes; longer buffers print the first 256
 * bytes followed by " sha=<first 8 hex digits of sha256 over the whole
 * buffer>". len == 0 gives "data=". Caller frees with g_free().
 */
char *vivian_log_fmt_data(const void *buf, size_t len);
/*
 * " lsha=<first 8 hex digits of sha256 over buf[8..len)>" when len > 256,
 * "" otherwise (P3: tools request, docs/transcript-v2.md 9 item 1). The
 * hash covers the LiteRPC payload only, without the 8-byte LiteRPC header
 * that holds the random-start seqno byte (N5/N14), so it is comparable
 * across kernels where sha= is not. Caller frees with g_free().
 */
char *vivian_log_fmt_lsha(const void *buf, size_t len);

#endif /* HW_MISC_VIVIAN_LOG_H */
