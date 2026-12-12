/* proto.h - shim <-> copro-sim control protocol (fixed-size SOCK_SEQPACKET messages). */
#ifndef DIFFTEST_PROTO_H
#define DIFFTEST_PROTO_H

#define SIM_CTL_SOCK  "ctl.sock"
#define SIM_DATA_SOCK "data.sock"

enum { SIM_DEV_CTRL = 1, SIM_DEV_EPT = 2, SIM_DEV_LQ = 3, SIM_DEV_SENSOR = 4 };
enum { SIM_OPEN = 1, SIM_IOCTL = 2, SIM_MMAP = 3, SIM_CLOSE = 4, SIM_LOG = 5 };

struct sim_msg {
    unsigned int type;
    int a;                    /* OPEN: kind -> reply: 0 / -errno; IOCTL reply: return value */
    int b;                    /* OPEN: device id; IOCTL reply: errno */
    unsigned int cmd;         /* IOCTL command */
    unsigned int pid;
    unsigned int len;         /* bytes used in data */
    unsigned long long u1;    /* OPEN reply: token; MMAP: length; IOCTL: raw arg */
    unsigned long long u2;    /* MMAP: offset -> reply: offset inside the backing file */
    unsigned char data[512];  /* OPEN: path; IOCTL: argument; MMAP reply: backing file path */
};

#endif
