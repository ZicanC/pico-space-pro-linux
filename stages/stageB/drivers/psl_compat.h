/* SPDX-License-Identifier: GPL-2.0 */
/*
 * psl_compat.h - the ONLY place where the two build targets differ.
 *
 * Targets (docs/driver-plan.md 1.4, docs/p1-interfaces.md):
 *   mainline  stageb test kernel 6.12.58-stageb (kernel/build-ext-module.sh)
 *   stock     unmodified stock GKI 6.12.58-android16-6 (stock/modbuild/...),
 *             built with -DCONFIG_PSL_STOCK_GKI (drivers/build.sh injects it
 *             through the generated psl_target.mk and cross-checks it against
 *             KERNELRELEASE)
 *
 * Differences, all of them:
 *  1. rpmsg buffer size 1024: stock struct virtio_device has "int buf_size"
 *     (ACK + stock-compat 0002, offset 984); mainline reports it through the
 *     transport's config space and the patched psl_virtio_rpmsg_bus reads it.
 *  2. rpmsg bus module: stock loads the signed rpmsg_ns.ko +
 *     virtio_rpmsg_bus.ko from the firmware; mainline loads
 *     psl_virtio_rpmsg_bus.ko (and never the in-tree virtio_rpmsg_bus.ko).
 *  3. PSL_VQ_PREMAPPED (default 0 on both): only allowed with a VRB that
 *     fills sg_dma_address (stock VRB, or psl_virtio_rpmsg_bus with patch b).
 * Everything else in the driver sources must be identical for both targets:
 * do not add #ifdef CONFIG_PSL_STOCK_GKI anywhere else.
 */
#ifndef _PSL_COMPAT_H
#define _PSL_COMPAT_H

#include <linux/build_bug.h>
#include <linux/types.h>
#include <linux/virtio.h>

#define PSL_RPMSG_BUF_SIZE	1024

#ifdef CONFIG_PSL_STOCK_GKI

#define PSL_TARGET_NAME			"stock"
#define PSL_RPMSG_BUS_MODULE		"virtio_rpmsg_bus"
/* config space of the virtio transport carries no buf_size on this target */
#define PSL_VDEV_CONFIG_BUF_SIZE	0

static_assert(sizeof(((struct virtio_device *)0)->buf_size) == 4,
	      "stock struct virtio_device must have int buf_size (ACK 0002)");

static inline void psl_vdev_set_buf_size(struct virtio_device *vdev, u32 size)
{
	vdev->buf_size = size;
}

#else /* mainline */

#define PSL_TARGET_NAME			"mainline"
#define PSL_RPMSG_BUS_MODULE		"psl_virtio_rpmsg_bus"
/* the transport's virtio_config_ops.get() returns { __le32 buf_size } at 0 */
#define PSL_VDEV_CONFIG_BUF_SIZE	1

static inline void psl_vdev_set_buf_size(struct virtio_device *vdev, u32 size)
{
}

#endif /* CONFIG_PSL_STOCK_GKI */

#ifndef PSL_VQ_PREMAPPED
#define PSL_VQ_PREMAPPED	0
#endif

#endif /* _PSL_COMPAT_H */
