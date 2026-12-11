// SPDX-License-Identifier: MIT
/*
 * p3-simctl - send one text command to the device model's sim_ctl_svr (device-spec 16)
 * through the system under test (pico-copro LiteRPC client -> AP kernel -> vivian-ep) and
 * print the reply. Used by the P3 cli reference payload for the transcript cut marker
 * "echo __END__" (device-spec 14.3 N17; driver-native sends the same after its scenario).
 *
 *   p3-simctl '<command>'      prints "simctl: <command> -> ret=<r> reply=<text>"
 * Exit status 0 when the call returned 0, 1 otherwise, 2 usage.
 * Build: qemu/test/p3/build-p3-payload.sh (static, against pico-copro without patches).
 */
#include <stdio.h>
#include <string.h>
#include "literpc.h"

int main(int argc, char **argv)
{
    char reply[1024];
    struct literpc_invoke_params p;
    void *ctl;
    int r;

    if (argc != 2) {
        fprintf(stderr, "usage: p3-simctl '<command>'\n");
        return 2;
    }
    ctl = literpc_connect_server(LITERPC_DOMAIN_A55, "sim_ctl_svr", 0, NULL);
    if (!ctl) {
        printf("simctl: %s -> connect sim_ctl_svr failed\n", argv[1]);
        return 1;
    }
    memset(&p, 0, sizeof(p));
    p.in = argv[1];
    p.in_len = (unsigned)strlen(argv[1]);
    p.out = reply;
    p.out_len = sizeof(reply) - 1;
    r = literpc_send_timeout(ctl, &p, 10000);
    reply[r == 0 ? p.out_len : 0] = 0;
    printf("simctl: %s -> ret=%d reply=%s\n", argv[1], r, reply);
    literpc_disconnect_server(ctl);
    return r == 0 ? 0 : 1;
}
