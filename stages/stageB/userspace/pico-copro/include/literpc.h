/*
 * literpc.h - LiteRPC client/server API, compatible with the vendor literpc.so.
 *
 * Talks to the stock copro_literpc kernel driver through /dev/literpc_ctrlN and
 * /dev/literpcN (an rpmsg_char-style interface). See NOTES.md for the wire format.
 *
 * Local research code. Not affiliated with or endorsed by PICO / ByteDance.
 */
#ifndef PICO_LITERPC_H
#define PICO_LITERPC_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Values match the vendor domain table: local, sh, scp, cam_mcu, A55, AP. */
enum literpc_domain_id {
    LITERPC_DOMAIN_LOCAL   = 0,
    LITERPC_DOMAIN_SH      = 1,   /* sensor hub */
    LITERPC_DOMAIN_SCP     = 2,
    LITERPC_DOMAIN_CAM_MCU = 3,
    LITERPC_DOMAIN_A55     = 4,   /* Vivian main CPU (Linux) */
    LITERPC_DOMAIN_AP      = 5,   /* Qualcomm application processor */
    LITERPC_DOMAIN_MAX
};

/* Same layout as the vendor struct (32 bytes on LP64). */
struct literpc_invoke_params {
    void     *in;
    uint32_t  in_len;     /* <= LITERPC_MAX_PAYLOAD */
    void     *out;
    uint32_t  out_len;    /* in: capacity of out; out: bytes received */
};

struct literpc_session_config {
    uint32_t timeout_ms;
    uint8_t  use_timeout; /* bit0: timeout_ms overrides literpc_send_timeout() */
};

/*
 * Server callback. p->in/p->in_len hold the request; write the reply into
 * p->out (capacity LITERPC_MAX_PAYLOAD) and set p->out_len. A non-zero return
 * is logged; the reply is sent anyway (vendor behaviour).
 */
typedef int (*literpc_server_cb)(void *session, struct literpc_invoke_params *p);

/* API-level limit of the vendor library. The stock AP rpmsg bus uses 512-byte
 * buffers, so the real limit on the wire is LITERPC_WIRE_MAX_PAYLOAD. */
#define LITERPC_MAX_PAYLOAD       1000u
#define LITERPC_WIRE_MAX_PAYLOAD  488u
#define LITERPC_MAX_NAME          27u   /* service name length (excluding NUL) */
#define LITERPC_ADDR_ANY          0xffffffffu
#define LITERPC_FIXED_ADDR_LIMIT  0x400u

/*
 * Create a server. name != NULL: endpoint "svr-<name>" at any address;
 * name == NULL: endpoint "svr-FIXED_ADDR_<addr>" at a fixed addr < 0x400.
 * Returns a session handle or NULL (errno set).
 */
void *literpc_create_server(enum literpc_domain_id domain, const char *name,
                            uint32_t addr, literpc_server_cb cb);
int   literpc_destroy_server(void *session);

/*
 * Connect to a server by name (resolved through the name service at fixed
 * address 0 of the same domain) or, with name == NULL, by fixed address.
 * cfg may be NULL. Returns a session handle or NULL (errno set; EAGAIN if the
 * named server does not exist yet).
 */
void *literpc_connect_server(enum literpc_domain_id domain, const char *name,
                             uint32_t addr, const struct literpc_session_config *cfg);
int   literpc_disconnect_server(void *session);

/* Synchronous call, waits forever. Returns 0 or a negative errno. */
int literpc_send(void *session, struct literpc_invoke_params *p);
/* Synchronous call with timeout (ms; -1 = forever). */
int literpc_send_timeout(void *session, struct literpc_invoke_params *p, int timeout_ms);
/* Fire and forget: no reply is read. */
int literpc_send_async(void *session, struct literpc_invoke_params *p);

/* Wait until the control device of a domain shows up (timeout ms, -1 = forever). */
int literpc_wait_for_domain_ready(enum literpc_domain_id domain, int timeout_ms);

/* Remote address of a connected session, or LITERPC_ADDR_ANY. (Extension.) */
uint32_t literpc_session_remote_addr(void *session);

#ifdef __cplusplus
}
#endif
#endif
