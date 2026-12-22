// SPDX-License-Identifier: BSL-1.0
/*
 * shell_proto - the messages between psl-spaced and psl-shell (desktop/docs/05-shell.md 8).
 *
 * One message is one packet of a SOCK_SEQPACKET unix socket: a verb and key=value pairs, separated
 * by single spaces. Bytes that are not printable ASCII, and space, '%' and '=' inside a value, are
 * written as %XX. A key may appear more than once. A packet may carry one file descriptor.
 */
#ifndef PSL_SHELL_PROTO_H
#define PSL_SHELL_PROTO_H

#include <stdbool.h>
#include <stddef.h>

#define SM_VERSION 1
#define SM_MAX 16384 // longest message, in bytes
#define SM_MAX_PAIRS 128

// Writing. A message that does not fit is marked bad, and sm_send() refuses it.
struct sm_out
{
	char buf[SM_MAX];
	size_t len;
	bool bad;
};
void sm_begin(struct sm_out *o, const char *verb);
void sm_str(struct sm_out *o, const char *key, const char *value);
void sm_num(struct sm_out *o, const char *key, double value);
void sm_int(struct sm_out *o, const char *key, long value);

// Reading. The pairs point into buf.
struct sm_msg
{
	char buf[SM_MAX + 1];
	const char *verb;
	int n;
	struct
	{
		const char *key, *value;
	} pair[SM_MAX_PAIRS];
};
bool sm_parse(struct sm_msg *m, const char *data, size_t len); // false: not a message
const char *sm_get(const struct sm_msg *m, const char *key);   // the first value of key, or NULL
const char *sm_get_or(const struct sm_msg *m, const char *key, const char *otherwise);
bool sm_get_num(const struct sm_msg *m, const char *key, double *value); // false: missing or not a finite number
double sm_num_or(const struct sm_msg *m, const char *key, double otherwise);
int sm_int_or(const struct sm_msg *m, const char *key, int otherwise);

// Sockets. Both calls never block when the socket is non-blocking.
int sm_listen(const char *path);  // a non-blocking listening socket, mode 0600; -1: errno says why
int sm_connect(const char *path); // a non-blocking connected socket; -1: errno says why
// Sends one message, with a file descriptor unless fd is -1. Returns 0, or -1 (errno; EAGAIN: the other side does not read).
int sm_send(int sock, const struct sm_out *o, int fd);
// Receives one message. Returns 1: *m is filled, *fd is a new descriptor or -1; 0: nothing to read now;
// -1: the connection has ended or failed; -2: a packet that is not a message was dropped.
int sm_recv(int sock, struct sm_msg *m, int *fd);

#endif
