#!/usr/bin/env python3
"""Timing instrumentation for a scratch copy of the Venus QEMU source (gpu-venus.md 8.6, AP output breakdown).

Never applied to the real build: build.sh clones WORK/gpu/venus/build/qemu-vivian/src (QEMU 11.1.4 with the
stage B overlay and patches/qemu-0001..0006) into a scratch directory, runs this script on the clone and builds
it there. The anchors are exact; if the source moved on, the script stops instead of guessing.

With PSL_APOUT_TRACE=<file> in QEMU's environment, one line per event (host QEMU_CLOCK_REALTIME ns, the clock of
the Vivian model's frame-timing records):
  K <t> <t_exit>                         ctrl-queue notify seen (vCPU thread), and when that vCPU left the guest
  P <type> <flags> <fence> <t_kick> <t_pop> <t_start> <t_end>   one ctrl command processed in the main loop
  R <type> <fence> <t_kick> <t_pop> <t>  response pushed to the guest
  X <res> <x> <y> <w> <h> <offset> <iov_cnt> <bytes> <t0> <t1>  the TRANSFER_TO_HOST_2D copy
  F <res> <x> <y> <w> <h> <t0> <t1>      RESOURCE_FLUSH's console update (Vivian tap + model)
  V <cpu> <t_exit> <t_bql>               a vCPU waited > 0.3 ms for the BQL after a VM exit
  M <t0> <t1>                            the main loop held the BQL > 0.3 ms between two polls
  B <name> <t0> <t1>                     a bottom half ran > 0.2 ms
Without the variable nothing is written.
"""
import sys
from pathlib import Path

src = Path(sys.argv[1])
DECL = ("extern int64_t psl_apout_last_kick;\nextern __thread int64_t psl_apout_exit_t;\n"
        "int64_t psl_apout_now(void);\nvoid psl_apout(const char *fmt, ...) G_GNUC_PRINTF(1, 2);\n")


def sub(path, old, new):
    p = src / path
    t = p.read_text()
    if t.count(old) != 1:
        sys.exit("%s: anchor found %d times: %r" % (path, t.count(old), old[:70]))
    p.write_text(t.replace(old, new))


H, C, GL = "include/hw/virtio/virtio-gpu.h", "hw/display/virtio-gpu.c", "hw/display/virtio-gpu-gl.c"
sub(H, "    bool finished;\n    QTAILQ_ENTRY(virtio_gpu_ctrl_command) next;\n};",
    "    bool finished;\n    int64_t psl_t_kick, psl_t_pop;\n    QTAILQ_ENTRY(virtio_gpu_ctrl_command) next;\n};\n" + DECL)
sub(C, '#include "qemu/error-report.h"\n',
    '#include "qemu/error-report.h"\n#include "qemu/timer.h"\n'
    "int64_t psl_apout_last_kick;\n__thread int64_t psl_apout_exit_t;\n"
    "static FILE *psl_apout_f;\nstatic int psl_apout_on = -1;\n"
    "int64_t psl_apout_now(void) { return qemu_clock_get_ns(QEMU_CLOCK_REALTIME); }\n"
    "void psl_apout(const char *fmt, ...)\n{\n    va_list ap;\n\n"
    "    if (psl_apout_on < 0) {\n        const char *p = getenv(\"PSL_APOUT_TRACE\");\n\n"
    "        psl_apout_f = p && *p ? fopen(p, \"w\") : NULL;\n"
    "        if (psl_apout_f) {\n            setvbuf(psl_apout_f, NULL, _IOFBF, 1 << 20);\n        }\n"
    "        psl_apout_on = psl_apout_f != NULL;\n    }\n"
    "    if (!psl_apout_on) {\n        return;\n    }\n"
    "    va_start(ap, fmt);\n    vfprintf(psl_apout_f, fmt, ap);\n    va_end(ap);\n}\n")
sub(C, "    virtqueue_push(cmd->vq, &cmd->elem, s);\n    virtio_notify(VIRTIO_DEVICE(g), cmd->vq);\n    cmd->finished = true;\n",
    "    virtqueue_push(cmd->vq, &cmd->elem, s);\n    virtio_notify(VIRTIO_DEVICE(g), cmd->vq);\n    cmd->finished = true;\n"
    "    psl_apout(\"R %x %\" PRIu64 \" %\" PRId64 \" %\" PRId64 \" %\" PRId64 \"\\n\", cmd->cmd_hdr.type,\n"
    "              (uint64_t)cmd->cmd_hdr.fence_id, cmd->psl_t_kick, cmd->psl_t_pop, psl_apout_now());\n")
sub(C, "    VirtIOGPU *g = VIRTIO_GPU(vdev);\n    qemu_bh_schedule(g->ctrl_bh);\n",
    "    VirtIOGPU *g = VIRTIO_GPU(vdev);\n    psl_apout_last_kick = psl_apout_now();\n"
    "    psl_apout(\"K %\" PRId64 \" %\" PRId64 \"\\n\", psl_apout_last_kick, psl_apout_exit_t);\n"
    "    qemu_bh_schedule(g->ctrl_bh);\n")
sub(C, "        /* process command */\n        vgc->process_cmd(g, cmd);\n",
    "        /* process command */\n        {\n            int64_t t0 = psl_apout_now();\n\n"
    "            vgc->process_cmd(g, cmd);\n"
    "            psl_apout(\"P %x %x %\" PRIu64 \" %\" PRId64 \" %\" PRId64 \" %\" PRId64 \" %\" PRId64 \"\\n\",\n"
    "                      cmd->cmd_hdr.type, cmd->cmd_hdr.flags, (uint64_t)cmd->cmd_hdr.fence_id,\n"
    "                      cmd->psl_t_kick, cmd->psl_t_pop, t0, psl_apout_now());\n        }\n")
sub(C, "    img_data = pixman_image_get_data(res->image);\n\n    if (t2d.r.x || t2d.r.width != pixman_image_get_width(res->image)) {",
    "    img_data = pixman_image_get_data(res->image);\n    int64_t psl_x0 = psl_apout_now();\n\n"
    "    if (t2d.r.x || t2d.r.width != pixman_image_get_width(res->image)) {")
sub(C, "        iov_to_buf(res->iov, res->iov_cnt, src_offset,\n                   (uint8_t *)img_data + dst_offset,\n"
       "                   stride * t2d.r.height);\n    }\n}\n",
    "        iov_to_buf(res->iov, res->iov_cnt, src_offset,\n                   (uint8_t *)img_data + dst_offset,\n"
    "                   stride * t2d.r.height);\n    }\n"
    "    psl_apout(\"X %u %u %u %u %u %\" PRIu64 \" %u %u %\" PRId64 \" %\" PRId64 \"\\n\", t2d.resource_id,\n"
    "              t2d.r.x, t2d.r.y, t2d.r.width, t2d.r.height, (uint64_t)t2d.offset, res->iov_cnt,\n"
    "              t2d.r.width * bpp * t2d.r.height, psl_x0, psl_apout_now());\n}\n")
sub(C, "    qemu_rect_init(&flush_rect, rf.r.x, rf.r.y, rf.r.width, rf.r.height);\n",
    "    int64_t psl_f0 = psl_apout_now();\n    qemu_rect_init(&flush_rect, rf.r.x, rf.r.y, rf.r.width, rf.r.height);\n")
sub(C, "            qemu_console_update(g->parent_obj.scanout[i].con,\n"
       "                                rect.x, rect.y, rect.width, rect.height);\n        }\n    }\n}\n",
    "            qemu_console_update(g->parent_obj.scanout[i].con,\n"
    "                                rect.x, rect.y, rect.width, rect.height);\n        }\n    }\n"
    "    psl_apout(\"F %u %u %u %u %u %\" PRId64 \" %\" PRId64 \"\\n\", rf.resource_id, rf.r.x, rf.r.y,\n"
    "              rf.r.width, rf.r.height, psl_f0, psl_apout_now());\n}\n")
POP = "        cmd->finished = false;\n        QTAILQ_INSERT_TAIL(&g->cmdq, cmd, next);\n"
POP_NEW = ("        cmd->finished = false;\n        cmd->psl_t_kick = psl_apout_last_kick;\n"
           "        cmd->psl_t_pop = psl_apout_now();\n        QTAILQ_INSERT_TAIL(&g->cmdq, cmd, next);\n")
sub(GL, POP, POP_NEW)
sub(C, POP, POP_NEW)
# vCPU: when it left the guest and how long it waited for the BQL
sub("target/arm/hvf/hvf.c", "        r = hv_vcpu_run(cpu->accel->fd);\n        cpu_exec_end(cpu);\n        bql_lock();\n",
    "        r = hv_vcpu_run(cpu->accel->fd);\n        cpu_exec_end(cpu);\n"
    "        {\n            extern __thread int64_t psl_apout_exit_t;\n            extern int64_t psl_apout_now(void);\n"
    "            extern void psl_apout(const char *fmt, ...);\n            int64_t psl_tl;\n\n"
    "            psl_apout_exit_t = psl_apout_now();\n            bql_lock();\n            psl_tl = psl_apout_now();\n"
    "            if (psl_tl - psl_apout_exit_t > 300000) {\n"
    "                psl_apout(\"V %d %\" PRId64 \" %\" PRId64 \"\\n\", cpu->cpu_index, psl_apout_exit_t, psl_tl);\n"
    "            }\n        }\n")
# main loop: BQL held between two polls
ML = "util/main-loop.c"
sub(ML, '#include "qemu/osdep.h"\n', '#include "qemu/osdep.h"\n'
    "extern int64_t psl_apout_now(void);\nextern void psl_apout(const char *fmt, ...);\nstatic int64_t psl_ml_t0;\n")
sub(ML, "    glib_pollfds_fill(&timeout);\n\n    bql_unlock();\n    replay_mutex_unlock();\n",
    "    glib_pollfds_fill(&timeout);\n\n    if (psl_ml_t0) {\n        int64_t t1 = psl_apout_now();\n\n"
    "        if (t1 - psl_ml_t0 > 300000) {\n"
    "            psl_apout(\"M %\" PRId64 \" %\" PRId64 \"\\n\", psl_ml_t0, t1);\n        }\n    }\n"
    "    bql_unlock();\n    replay_mutex_unlock();\n")
sub(ML, "    replay_mutex_lock();\n    bql_lock();\n\n    glib_pollfds_poll();\n",
    "    replay_mutex_lock();\n    bql_lock();\n    psl_ml_t0 = psl_apout_now();\n\n    glib_pollfds_poll();\n")
sub("util/async.c", "    bh->cb(bh->opaque);\n\n    if (reentrancy_guard) {",
    "    {\n        extern int64_t psl_apout_now(void);\n        extern void psl_apout(const char *fmt, ...);\n"
    "        const char *nm = bh->name;\n        int64_t t0 = psl_apout_now(), t1;\n\n"
    "        bh->cb(bh->opaque);\n        t1 = psl_apout_now();\n        if (t1 - t0 > 200000) {\n"
    "            psl_apout(\"B %s %\" PRId64 \" %\" PRId64 \"\\n\", nm ? nm : \"?\", t0, t1);\n        }\n    }\n\n"
    "    if (reentrancy_guard) {")
print("instrumented %s" % src)
