// SPDX-License-Identifier: GPL-2.0
/*
 * Layout probe: one array per structure, its size is sizeof(struct ...).
 * tools/layout-check.py reads the sizes with nm and compares them with the
 * sizes recorded in the BTF of the stock kernel.
 */
#include <linux/module.h>
#include <linux/sched.h>
#include <linux/sched/signal.h>
#include <linux/mm_types.h>
#include <linux/mmzone.h>
#include <linux/fs.h>
#include <linux/dcache.h>
#include <linux/cred.h>
#include <linux/nsproxy.h>
#include <linux/pid_namespace.h>
#include <linux/user_namespace.h>
#include <linux/ipc_namespace.h>
#include <linux/utsname.h>
#include <net/net_namespace.h>
#include <linux/cgroup.h>
#include <linux/memcontrol.h>
#include <linux/device.h>
#include <linux/platform_device.h>
#include <linux/pci.h>
#include <linux/usb.h>
#include <linux/netdevice.h>
#include <linux/skbuff.h>
#include <net/sock.h>
#include <linux/dma-buf.h>
#include <linux/virtio.h>
#include <drm/drm_device.h>
#include <drm/drm_crtc.h>
#include <drm/drm_connector.h>
#include <drm/drm_plane.h>
#include <drm/drm_framebuffer.h>
#include <drm/drm_file.h>
#include <linux/tty.h>
#include <linux/tty_driver.h>
#include <linux/input.h>
#include <linux/i2c.h>
#include <linux/spi/spi.h>
#include <linux/blkdev.h>
#include <linux/blk-mq.h>
#include <linux/bio.h>
#include <linux/power_supply.h>
#include <linux/irq.h>
#include <linux/irqdesc.h>
#include <linux/irqdomain.h>
#include <linux/hrtimer.h>
#include <linux/timer.h>
#include <linux/workqueue.h>
#include <linux/backing-dev-defs.h>
#include <linux/bpf.h>
#include <linux/perf_event.h>
#include <linux/remoteproc.h>
#include <linux/rpmsg.h>
#include <linux/mailbox_controller.h>
#include <linux/thermal.h>
#include <linux/cpufreq.h>
#include <linux/binfmts.h>
#include <linux/shmem_fs.h>
#include <linux/swap.h>
#include <linux/key.h>
#include <sound/core.h>
#include <sound/pcm.h>
#include "sched.h"

#define P(t) char psl_sz__##t[sizeof(struct t)] __used

P(task_struct); P(signal_struct); P(sighand_struct); P(sched_entity); P(sched_rt_entity); P(sched_dl_entity);
P(mm_struct); P(vm_area_struct); P(page); P(folio); P(zone); P(pglist_data); P(swap_info_struct);
P(file); P(inode); P(dentry); P(super_block); P(address_space); P(file_operations); P(kiocb);
P(shmem_inode_info); P(linux_binprm);
P(cred); P(nsproxy); P(pid); P(pid_namespace); P(user_namespace); P(user_struct); P(ipc_namespace);
P(uts_namespace); P(net); P(key);
P(cgroup); P(cgroup_subsys_state); P(css_set); P(cgroup_root); P(mem_cgroup);
P(device); P(device_driver); P(kobject); P(platform_device); P(pci_dev); P(pci_driver); P(usb_device);
P(net_device); P(sk_buff); P(sock); P(socket);
P(module);
P(rq); P(cfs_rq); P(rt_rq); P(dl_rq); P(task_group); P(root_domain);
P(dma_buf); P(virtio_device);
P(drm_device); P(drm_crtc); P(drm_connector); P(drm_plane); P(drm_framebuffer); P(drm_file); P(drm_mode_config);
P(tty_struct); P(tty_driver); P(tty_port); P(input_dev); P(i2c_client); P(i2c_adapter); P(spi_device);
P(gendisk); P(block_device); P(request_queue); P(request); P(bio); P(backing_dev_info);
P(power_supply); P(irq_desc); P(irq_data); P(irq_domain); P(hrtimer); P(timer_list); P(work_struct);
P(delayed_work); P(bpf_prog); P(perf_event); P(rproc); P(rpmsg_device); P(mbox_chan); P(mbox_controller);
P(cpufreq_policy); P(snd_card); P(snd_pcm); P(snd_pcm_substream);

MODULE_LICENSE("GPL");
