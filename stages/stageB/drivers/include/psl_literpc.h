/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * psl_literpc.h - in-kernel LiteRPC client API of psl_literpc (B4).
 *
 * Specification: docs/b8-driver.md section 3 (this API), docs/b8-sensor-spec.md
 * 1.6 and 2.1 (what a kernel client does on the wire), docs/device-spec.md 11
 * (frame format, name service at Vivian address 0).
 *
 * A kernel client talks to a service on the remote side of a LiteRPC domain
 * (the rpmsg channel "rpmsg_chrdev:<domain>"):
 *
 *	clt = psl_literpc_connect(PSL_LITERPC_DOMAIN_A55, "some_svr");
 *	n = psl_literpc_call(clt, req, req_len, rsp, sizeof(rsp), 10000);
 *	psl_literpc_disconnect(clt);
 *
 * Every client owns an endpoint device literpc<M> (kernel_ept = 1) with an
 * address from the domain's pool, exactly like a user-space client, so it is
 * visible in /dev and sysfs and to the remote side. When the channel goes
 * away the endpoint is destroyed; the client handle stays valid, calls fail
 * with -EPIPE and the owner still has to call psl_literpc_disconnect().
 *
 * All functions sleep. Nothing here is called by psl_literpc itself: without
 * a kernel client the module behaves exactly as before this API existed.
 */
#ifndef _PSL_LITERPC_H
#define _PSL_LITERPC_H

#include <linux/notifier.h>
#include <linux/types.h>

#define PSL_LITERPC_DOMAIN_A55		"A55"
/* largest request / reply payload (rpmsg MTU 1008 - 8-byte frame header) */
#define PSL_LITERPC_MAX_PAYLOAD		1000
/* a service name with its NUL must fit the 28-byte name query */
#define PSL_LITERPC_NAME_MAX		28
/* wait for the answer of the remote name service */
#define PSL_LITERPC_NS_TIMEOUT_MS	5000

/* Events of psl_literpc_register_notifier() (data: domain name string). */
enum psl_literpc_event {
	PSL_LITERPC_EVT_ONLINE = 1,	/* the domain's channel was bound */
	PSL_LITERPC_EVT_OFFLINE,	/* ... is about to be removed */
};

struct psl_literpc_client;

/**
 * psl_literpc_connect() - connect to a remote service by name
 * @domain:	domain name, e.g. PSL_LITERPC_DOMAIN_A55
 * @service:	service name (1..27 characters)
 *
 * Asks the name service at remote address 0 (from a temporary client
 * endpoint, waiting up to PSL_LITERPC_NS_TIMEOUT_MS) and creates the
 * client endpoint for the address it returned.
 *
 * Return: the client or an ERR_PTR: -EINVAL (name), -ENODEV (no such
 * domain / channel gone), -EAGAIN (service unknown to the name service),
 * -EPROTO (malformed answer), or an error of psl_literpc_call().
 */
struct psl_literpc_client *psl_literpc_connect(const char *domain,
					       const char *service);

/**
 * psl_literpc_disconnect() - destroy a client and its endpoint device
 * @clt:	client; NULL and ERR_PTR values are ignored
 */
void psl_literpc_disconnect(struct psl_literpc_client *clt);

/**
 * psl_literpc_call() - send a request and wait for its reply
 * @clt:	client
 * @req:	request payload (without the 8-byte frame header)
 * @req_len:	its length, 1..PSL_LITERPC_MAX_PAYLOAD
 * @rsp:	reply buffer
 * @rsp_size:	its size; a longer reply is truncated
 * @timeout_ms:	wait for the reply
 *
 * Calls on one client are serialised. Frames whose sequence number is not
 * the request's are dropped; the call gives up at the fifth one.
 *
 * Return: number of reply bytes copied to @rsp, or -EINVAL (length),
 * -EBUSY (link stalled), -EPIPE (endpoint gone, or sequence numbers do not
 * match), -EIO (the rpmsg layer refused the frame), -ETIMEDOUT, -ENOMEM.
 */
int psl_literpc_call(struct psl_literpc_client *clt, const void *req,
		     size_t req_len, void *rsp, size_t rsp_size,
		     unsigned int timeout_ms);

/**
 * psl_literpc_register_notifier() - subscribe to domain online / offline
 * @nb:		notifier block; called in process context with an
 *		enum psl_literpc_event; must not call back into this API
 *		other than psl_literpc_disconnect()
 *
 * The current state is not replayed. OFFLINE is delivered before the
 * endpoints of the channel are destroyed.
 *
 * Return: 0 or a negative errno.
 */
int psl_literpc_register_notifier(struct notifier_block *nb);
int psl_literpc_unregister_notifier(struct notifier_block *nb);

#endif /* _PSL_LITERPC_H */
