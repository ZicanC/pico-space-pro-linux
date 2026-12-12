/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: LiteRPC framing, the V-side name service at V
 * address 0 and the reverse-call client at 0x411 (docs/device-spec.md 11).
 * Owner: SERVICES. Status: IMPLEMENTED (name service, servers, deferred
 * replies, reverse-call client, hooks "call" / "ns-query-raw").
 *
 * Frame (rpmsg payload): u8 seqno; u8 rsv[7]; u8 data[1..1000]. Replies
 * carry the request seqno, rsv = 0, non-empty data.
 * Name service (V addr 0): request data = NUL-terminated name, <= 28 bytes
 * incl. NUL, reply u32 LE address or 0xffffffff; table: brpc_tracking_svr,
 * sim_ctl_svr (from their server_add) + property ns-extra. Logs
 * "S rpmsg.v0x0 ns side=v name=<n> addr=0x..".
 * Reverse call (spec 11.2): src 0x411 -> AP name service (AP addr 0) with
 * "<name>\0" (checked <= 28 bytes BEFORE sending), 3 s timeout, then the
 * request to the resolved address, 3 s timeout, seqno checked; one call
 * outstanding at a time (-EBUSY otherwise). Logs "ns side=ap name= addr=ape#k".
 * Uses only vivian-rpmsg (endpoints + send) and QEMU_CLOCK_VIRTUAL timers.
 */

#ifndef HW_MISC_VIVIAN_LITERPC_H
#define HW_MISC_VIVIAN_LITERPC_H

#include "vivian-types.h"

/* One received request (valid only during the serve callback). */
typedef struct VivianLrpcReq {
    uint32_t ap_addr;           /* rpmsg src (AP endpoint) */
    uint32_t v_addr;            /* rpmsg dst (this server) */
    uint8_t seqno;
    const uint8_t *data;        /* frame data after the 8-byte header */
    size_t len;                 /* >= 1 */
} VivianLrpcReq;

/* Identifies a request for a deferred reply (copy by value). */
typedef struct VivianLrpcToken {
    uint32_t ap_addr;
    uint32_t v_addr;
    uint8_t seqno;
} VivianLrpcToken;

#define VIVIAN_LRPC_DEFER   (-VIV_EINPROGRESS)

/* Reverse-call client (spec 11.2): reply timeout per step, first seqno. */
#define VIVIAN_LRPC_CLIENT_TIMEOUT_MS   3000
#define VIVIAN_LRPC_CLIENT_SEQ_INIT     0x33

/*
 * Server callback. Write the reply data (<= cap = 1000 bytes) to reply and
 * return its length (>= 1); return 0 to send no reply; return
 * VIVIAN_LRPC_DEFER and answer later with vivian_literpc_reply(*token)
 * (sim_ctl "call"). Other negative values: no reply, "X lrpc-serve err=".
 */
typedef int (*VivianLrpcServeFn)(void *opaque, const VivianLrpcReq *req,
                                 uint8_t *reply, size_t cap,
                                 const VivianLrpcToken *token);

/* Reverse-call completion: status 0 (data = reply data), -ENOENT
 * ("no-server": name service said 0xffffffff), -VIV_ETIMEDOUT, -EIO. */
typedef void (*VivianLrpcCallDone)(void *opaque, int status,
                                   const uint8_t *data, size_t len);

VivianLiteRPC *vivian_literpc_new(VivianEPState *s);
bool vivian_literpc_realize(VivianLiteRPC *lr, Error **errp);
void vivian_literpc_reset(VivianLiteRPC *lr);
/* unrealize: stop the call timer (safe on a never-realized module) */
void vivian_literpc_stop_timers(VivianLiteRPC *lr);
void vivian_literpc_free(VivianLiteRPC *lr);

/*
 * Registers a server: rpmsg endpoint at vaddr + name-service entry name.
 * Returns 0, -EEXIST, -EINVAL (name too long).
 */
int vivian_literpc_server_add(VivianLiteRPC *lr, const char *name,
                              uint32_t vaddr, VivianLrpcServeFn fn,
                              void *opaque);
/* Deferred reply for a request whose serve callback returned DEFER. */
int vivian_literpc_reply(VivianLiteRPC *lr, const VivianLrpcToken *token,
                         const void *data, size_t len);
/* Extra V-side name (property ns-extra uses it). */
void vivian_literpc_ns_add(VivianLiteRPC *lr, const char *name,
                           uint32_t vaddr);
/* Removes a V-side name (the server endpoint stays): sensor "ns-hide". */
void vivian_literpc_ns_del(VivianLiteRPC *lr, const char *name);
/* V-side name table lookup: 0 and *vaddr, or -ENOENT. */
int vivian_literpc_ns_lookup(VivianLiteRPC *lr, const char *name,
                             uint32_t *vaddr);

/*
 * Reverse call of AP service svc (spec 11.2). 0 started, -EBUSY, -EINVAL
 * (name with NUL > 28 bytes - never sent -, len 0 or > 1000). cb runs
 * exactly once, never from inside this function: from the rx path, the
 * 3 s timeout timer, or (link down / send failure / reset) with -EIO.
 * Seqnos: query s, request s+1; s starts at 0x33 and increments per frame.
 * Hook "call <svr> <payload>" (copro-sim "call %63s %999[^\n]"): replies
 * "reply:<data up to its first NUL>" / "no-server" / "busy" / "unknown".
 */
int vivian_literpc_call(VivianLiteRPC *lr, const char *svc,
                        const void *payload, size_t len,
                        VivianLrpcCallDone cb, void *opaque);
/*
 * Hook ns-query-raw: sends name bytes as-is (no NUL check) from 0x411 to
 * AP address 0; cb gets the raw reply data (status 0) or -VIV_ETIMEDOUT / -EIO.
 * 0 started, -EBUSY, -EINVAL (len 0 or > 1000). Shares the client (and its
 * one-outstanding-request rule and seqno sequence) with vivian_literpc_call.
 * Hook replies: hex of the reply data, "ok" (sent, no reply in 3 s),
 * "busy", "error", "unknown" (bad hex).
 */
int vivian_literpc_ns_query_raw(VivianLiteRPC *lr, const uint8_t *name,
                                size_t len, VivianLrpcCallDone cb,
                                void *opaque);

#endif /* HW_MISC_VIVIAN_LITERPC_H */
