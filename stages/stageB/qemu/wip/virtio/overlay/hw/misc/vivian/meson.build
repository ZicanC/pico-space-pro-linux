# SPDX-License-Identifier: GPL-2.0-or-later
#
# Vivian co-processor PCIe endpoint model (stage B).
# Module map and ownership: docs/p1-interfaces.md. The hook that pulls this
# directory into hw/misc lives in qemu/patches/.
#
# Private (per-layer) builds may swap a module for a mock by replacing its
# file name below in THEIR overlay copy only, e.g.
#   'vivian-rpmsg.c'  ->  'mock/vivian-rpmsg-mock.c'
# (see docs/p1-interfaces.md, "mocks"). The main overlay never lists mocks.

vivian_ss = ss.source_set()
vivian_ss.add(files(
  # CORE
  'vivian-ep.c',
  'vivian-log.c',
  'vivian-hooks.c',
  'mock/core-vspace-mock.c',   # PRIVATE (wip/virtio) mock
  'mock/core-dw-mock.c',       # PRIVATE (wip/virtio) mock
  'mock/core-mbox-mock.c',     # PRIVATE (wip/virtio) mock
  'mock/core-ipc-mock.c',      # PRIVATE (wip/virtio) mock
  'vivian-pm.c',
  # VIRTIO
  'vivian-rsc.c',
  'vivian-vq.c',
  'vivian-rpmsg.c',
  # SERVICES
  'vivian-literpc.c',
  'vivian-svc-tracking.c',
  'vivian-svc-simctl.c',
  'vivian-lq.c',
))

system_ss.add_all(when: 'CONFIG_VIVIAN_EP', if_true: vivian_ss)
