# P2 洁净室驱动计划（B1–B5）

范围：替代原厂 `copro_pcie` / `copro_liteipc` / `copro_virtio` / `copro_literpc` / `copro_litequeue` 的自写驱动：GPL-2.0、主线风格、树外构建。第一目标内核 = 主线测试内核 `out/kernel/base`（`6.12.58-stageb`，**需先补 `CONFIG_AUXILIARY_BUS`**，§1.1）；第二目标 = 原厂 GKI Image（经 `stock/modbuild` 路线）。设备行为以 `device-spec.md` 为准。
标记：【确认】= P0 文档 / 日志 / 本文作者核对过的主线源码与原厂导出表；【推断】= 设计判断。

**作者规则（洁净室）**：实现者只读 `device-spec.md`、本文、P0 文档里标为 "(C) 给洁净室驱动作者的行为规格" 的小节、`re/` 笔记里的协议描述，以及公开的主线 / ACK 源码。**不得**打开 `out/dep/**`、`out/critic-binary/**`（标注反汇编与证据摘录）、`re/**/*.s`、任何原厂 `.ko` 的反汇编，也不得把原厂模块里的字符串、结构体或控制流抄进代码。协议常量（偏移、msg_id、位定义）来自规格文档，可以使用。每个源文件头写明依据的文档章节。评审时核对这一点。

---

## 0. 决策摘要

| 问题 | 决定 | 理由 |
|---|---|---|
| 绑定模型 | PCI 驱动按 `1e93:100b` probe，创建 **auxiliary 设备**（`.ipc`、`.virtio`、`.lq`；`.liteipc` 由邮箱驱动创建，§2）给子驱动；**不需要 DT** | 主线惯例是 PCI 父设备 + auxiliary bus。原厂内核 `CONFIG_AUXILIARY_BUS=y`，`__auxiliary_device_add`、`auxiliary_device_init`、`__auxiliary_driver_register` 在允许导入表内且由 vmlinux 导出【确认】；**主线测试内核没有该总线**（config 0 行、System.map / Module.symvers 0 命中）【确认】`logs/critic-completeness-auxbus.log` → 要求 kernel-build 负责人在 `Kconfig.stageb` 加 `select AUXILIARY_BUS` 并重建（见报告）。回退：若不重建，B1 改用 `platform_device_register_full()`（parent = `&pdev->dev`）创建同名子设备、子驱动改为平台驱动；该 API 两个目标都可用【确认】`out/modbuild/stock-permitted-imports.txt`、两份 `Module.symvers`。其余设计不变 |
| 驱动之间的发现与顺序 | B1 在 PCI drvdata 里放 `struct psl_vivian`，带提供者登记槽（mbox、liteipc）；子驱动经 `psl_vivian_get_mbox()` / `psl_vivian_get_liteipc()` 取用，提供者未就绪时返回 **-EPROBE_DEFER**（§2） | `auxiliary_find_device` 在原厂被裁剪【确认】；没有显式规则时子驱动可能先于邮箱绑定 |
| 邮箱 | 主线 mailbox 框架：**每个 ipc 域一个 `mbox_controller`**（域 5 用 `txdone_poll`，其余 `txdone_irq`）；客户端不经 DT，用 `mbox_bind_client()` 绑定 | txdone 方式是控制器级的；域 5 没有 tx-ack 中断【确认】；`mbox_bind_client` 在 6.12 已导出且在原厂允许导入表里【确认】 |
| 内存模式握手与 (4,2)/(2,2) 共用 | 放在邮箱控制器驱动里；控制器**自己**拥有向量、在自己的 (4,2) 处理函数里按首字分流：0x2223130a → 握手状态机，其他 → 绑定的客户端或早期缓冲（§4.1）；握手发送走内部路径；握手完成前 lite_ipc 路由层挂起域 2 的客户端发送（超时 120 s 后退回寄存器模式，同原厂） | 框架里一个通道只能有一个客户端；同一个非共享 MSI 向量 `request_irq` 两次会 -EBUSY；主线 `mbox_chan_received_data()` 不检查 `chan->cl` 就解引用【确认】主线 6.12.58 `drivers/mailbox/mailbox.c:159-164`（`logs/critic-completeness-srccheck.log`） |
| rpmsg 缓冲 1024 vs 512 | 主线目标：自带一份 6.12.58 `virtio_rpmsg_bus.c` 副本 **`psl_virtio_rpmsg_bus`**，补丁 (a)：缓冲大小取自 transport 的 config 空间。原厂目标：用原厂**签名的** `virtio_rpmsg_bus.ko`，transport 设置 `vdev->buf_size = 1024` | 接受 512 不行：远端按 1024 字节切缓冲【推断：依据镜像中的表与 AP 侧行为】，LiteRPC 负载上限也会从 1000 降到 488，原厂用户库与 pico-copro 的 600 / 1000 字节用例失败【推断】。原厂内核上未签名的 VRB 副本会被拒（导出 / 导入受保护符号）【确认】`logs/p0-stock-boot-06-modsig.log` |
| premapped | **两个目标都不调用 `virtqueue_set_dma_premapped`**（评审后修订）：由 DMA API 映射缓冲，dma-direct 下得到的描述符地址 = bufs_dma + 偏移，满足远端的换算要求 | 主线 `virtqueue_set_dma_premapped` 无条件置 premapped，`vring_map_one_sg` 在 premapped 时只取 `sg_dma_address(sg)`，而主线 VRB 的 `rpmsg_sg_init` 只用 `sg_init_one` / `sg_set_page`（`dma_address` 为 0）→ 描述符地址为 0，与是否 dma-direct 无关【确认】主线 6.12.58 `virtio_ring.c:2795–2816`、`:366–372`、`virtio_rpmsg_bus.c:177–186`（本文作者复核）。原厂 VRB 是厂商改版、会预填地址，所以原厂 copro_virtio 能用 premapped【确认】critic-binary [C13]。有 IOMMU 的真机上需要补丁 (b) + premapped（§5.1） |
| rpmsg 通道 | 不用名字公告；transport 在 DRIVER_OK 之后，由 work 找到 VRB 注册的 `rpmsg_ctrl` 子设备，按资源表逐项 `rpmsg_create_channel()`；找不到就重试（§5 第 8 步） | 主线 `rpmsg_create_channel(rpdev, chinfo)` 经 `virtio_rpmsg_ops.create_channel` 走到 VRB 内部的通道创建，**无需打补丁**【确认】主线 `rpmsg_core.c:36`、`virtio_rpmsg_bus.c:259`；VRB probe 无条件注册 `rpmsg_ctrl` 设备【确认】同文件 `:952`。VRB 若晚于 transport 加载，"注册后立即查找"会静默得不到通道 |
| LiteRPC 字符设备 ABI | **内核兼容驱动 `psl_literpc`**，由主线 `rpmsg_char.c` + `rpmsg_ctrl.c` 派生 | 见 §6.2 |
| LiteQueue | 内核驱动 `psl_litequeue`（`/dev/lq` 兼容）；状态页与核心对象在**模块级**分配，跨 aux 解绑 / 链路周期存活（§7.1） | 状态页、mmap 偏移、ioctl 号是用户库的 ABI【确认】；库每个进程只打开 / 映射一次【确认】 |

---

## 1. 目标内核与约束

### 1.1 主线测试内核（第一目标）

- `out/kernel/base`（kCFI、SCS/PAC、UBSAN trap、FORTIFY、PANIC_ON_OOPS，配置与原厂对齐）；`out/kernel/debug` 用于 KASAN / lockdep / kmemleak / DMA_API_DEBUG【确认】`p2-kernel-build.md`。
- **前提：`CONFIG_AUXILIARY_BUS=y`**。它是被驱动 `select` 的隐藏 bool，stageb 配置关掉了会选它的子系统，所以现在没有【确认】`logs/critic-completeness-auxbus.log`。要求：`Kconfig.stageb` 增加一个 `def_bool y` + `select AUXILIARY_BUS` 的隐藏项，重建 base / debug，并把 `AUXILIARY_BUS` 加进 stockdiff 的断言表；`kernel/build-ext-module.sh` 在 `KMI_STRICT=1` 时对缺少 auxiliary 符号直接失败（见报告）。
- 构建：`kernel/build-ext-module.sh <src> <out> base W=1 C=1`，环境 `WERROR=1 KMI_STRICT=1`：未定义符号不在原厂 vmlinux 导出表就失败【确认】`p2-kernel-build.md` §5。该检查只认原厂 **vmlinux** 导出，不含原厂 GKI 模块（如 VRB）的导出，会误报这类符号【确认】`p2-kernel-build.md` §8.3。
- 内核本身不带 `MODULE_SIG`、不裁剪导出：在这里能编过不代表在原厂内核上可用 → 一律以 §1.3 的表为准。
- 主线内核同时有内建构建的 `virtio_rpmsg_bus.ko`（`RPMSG_VIRTIO=m`）【确认】`logs/critic-completeness-stageb-config.log`：stageb 目标上**永远不加载**它（initramfs 不做 modalias 自动加载），只加载 `psl_virtio_rpmsg_bus`。

### 1.2 原厂 GKI（第二目标，P3 的"原厂内核 + 自写驱动"组合）

- 构建：`stock/modbuild/build-ext-module.sh [--extra-symbols …] <src> <out>`（ACK r00 + stock-compat 补丁 + 从原厂恢复的 `Module.symvers`），`check_ko.py` 核对 vermagic、`struct module` 布局、导入 CRC、kCFI ID、导入 / 导出保护规则【确认】`p0-module-build.md` §7。
- 保护规则：未签名模块只能导入"允许导入表"（10245 项）或其他未签名模块的符号，不得导出受保护符号（592 项）；违者 EACCES。**与模块名无关**【确认】`p0-module-build.md` §3、`logs/p0-stock-boot-06-modsig.log`。
- 不能同时加载原厂 copro 模块与自写模块（两者绑定同一设备 / 通道名）。
- 原厂内核没有 devtmpfs：设备节点要靠 initramfs 里常驻的 `mdev -d`（现有 init 只在模块加载后跑 `mdev -s`，`/dev/lq` 这类节点在 payload 期间不会出现）【确认】`logs/critic-emu-p10-noicount.log`、`initramfs/init`。

### 1.3 原厂内核上的 API 可用性【确认】`p0-module-build.md` §6、`out/modbuild/api-availability.md`、`logs/critic-completeness-symcheck.log`

不可用、必须避开：`rpmsg_get_mtu`、`rpmsg_set_flow_control`、`rpmsg_send_offchannel`、`rpmsg_ns_register_device`（受保护）、`mbox_flush`、`mbox_client_peek_data`、`devm_mbox_controller_unregister`、`virtio_add_status`、`devm_rproc_add`、`uio_event_notify`、`__devm_uio_register_device`、`pci_msi_vec_count`、`vm_insert_pages`、`auxiliary_find_device`、`icc_node_del/destroy`、`__get_free_pages`、`memcpy_fromio`（用 `__memcpy_fromio`）、`pci_bus_address`（inline；用 `pcibios_resource_to_bus`）。`of_node_put` 在原厂（`OF_DYNAMIC=n`）是空 inline。

在允许导入表内且由原厂 vmlinux 导出（P0 综合与评审核对）：`device_find_child`、`bus_find_device`、`device_for_each_child`、`driver_find_device`、`class_find_device`、`rpmsg_create_channel`、`rpmsg_release_channel`、`rpmsg_create_ept`、`rpmsg_destroy_ept`、`rpmsg_sendto`、`rpmsg_trysendto`、`rpmsg_poll`、`register_virtio_device`、`unregister_virtio_device`、`vring_new_virtqueue`、`vring_del_virtqueue`、`virtqueue_set_dma_premapped`、`vring_interrupt`、`virtio_check_driver_offered_feature`、`devm_mbox_controller_register`、`mbox_controller_register`、`mbox_chan_received_data`、`mbox_chan_txdone`、`mbox_bind_client`、`mbox_send_message`、`mbox_client_txdone`、`mbox_free_channel`、`auxiliary_device_init`、`__auxiliary_device_add`、`__auxiliary_driver_register`、`platform_device_register_full`、`platform_device_unregister`、`__platform_driver_register`、`bus_register_notifier`、`dma_alloc_attrs`、`dma_mmap_attrs`、`remap_pfn_range`、`vm_insert_page`、`misc_register`、`misc_deregister`、`cdev_device_add`、`ida_alloc_range`、`class_create`、`__alloc_skb`、`skb_queue_tail`、`skb_dequeue`、`pci_alloc_irq_vectors`、`pci_free_irq_vectors`、`pci_irq_vector`、`pcibios_resource_to_bus`、`pci_save_state`、`pci_restore_state`、`pci_set_power_state`、`__pm_runtime_resume`、`__pm_runtime_idle`、`pm_runtime_enable`、`__pm_runtime_disable`、`blocking/atomic_notifier_chain_register`、`irq_work_queue`、`hrtimer_init`、`hrtimer_start_range_ns`、`debugfs_create_file`、`__memcpy_fromio`、`__memcpy_toio`、`kthread_create_on_node`。`__rpmsg_create_channel` 由原厂签名 VRB 导出且在允许表内【确认】，本计划不需要它。

### 1.4 两个目标之间的源码差异

只允许集中在一个头文件 `psl_compat.h` 里，以 `CONFIG_PSL_STOCK_GKI`（构建脚本传 `-D`）区分：
1. `vdev->buf_size = 1024`（只有原厂 / ACK+0002 的 `struct virtio_device` 有该成员，偏移 984【确认】）vs 主线经 config 空间报告。
2. 主线加载 `psl_virtio_rpmsg_bus.ko`；原厂加载原厂 `/fwfs/system_dlkm/lib/modules/{rpmsg_ns,virtio_rpmsg_bus}.ko`。
3. （可选，默认关）`PSL_VQ_PREMAPPED`：只在 VRB 会预填 `sg_dma_address` 时才可开（原厂 VRB，或打了补丁 (b) 的 `psl_virtio_rpmsg_bus`），用于有 IOMMU 的真机；QEMU 里两个目标都关。
其余代码完全相同。

---

## 2. 模块划分、发现与顺序

```
psl_vivian_pci (B1)  ── PCI 1e93:100b；BAR / iATU / MSI / DMA / 生命周期；struct psl_vivian（登记槽）
   ├─ aux "psl_vivian.ipc"    → psl_vivian_mbox (B2a) ── 5 个 mbox_controller、寄存器 / 内存模式、握手、(4,2) 分流
   │                              └─ 控制器注册完成后创建 aux "psl_vivian.liteipc"
   │                                   → psl_liteipc (B2b) ── msg_id 路由（mailbox 客户端），导出 psl_liteipc_*()
   ├─ aux "psl_vivian.virtio" → psl_vivian_virtio (B3) ── virtio transport；经 psl_vivian_get_mbox() 取通道
   │                              └─ register_virtio_device → [psl_]virtio_rpmsg_bus → rpmsg 通道
   │                                                           └─ psl_literpc (B4) ── 绑定 "rpmsg_chrdev:A55"
   └─ aux "psl_vivian.lq"     → psl_litequeue (B5) ── /dev/lq；经 psl_vivian_get_liteipc() 发 0x22231308
psl_vivian_testctl（测试辅助，§7）
```

**发现规则**（评审后补充）：
- B1 把 `struct psl_vivian` 放在 PCI drvdata；结构里有登记槽 `mbox`、`liteipc`（指针 + `struct completion` + 锁）。提供者在自己 probe 成功的最后一步登记、在 remove 的第一步注销。
- 子驱动 probe 时调用 `psl_vivian_get_mbox(adev)` / `psl_vivian_get_liteipc(adev)`（经 `adev->dev.parent` 找到 `struct psl_vivian`），提供者未登记时返回 `-EPROBE_DEFER`；驱动核心在任何驱动绑定成功后重试被推迟的 probe。
- `psl_vivian_mbox` 在 5 个控制器注册完成后创建 aux 设备 `psl_vivian.liteipc`；`psl_liteipc` 绑定它，`mbox_client.dev` = 该设备。
- **B1 remove 顺序**：`lq` → `virtio` → `liteipc`（由 mbox 删除）→ `ipc`，然后 `pci_free_irq_vectors`、disable。删除父设备前子设备必须已解绑，避免子驱动使用已释放的通道。
- **自写栈的加载顺序**（initramfs 模块清单）：`rpmsg_ns`、`[psl_]virtio_rpmsg_bus`、`psl_vivian_pci`、`psl_vivian_mbox`、`psl_liteipc`、`psl_vivian_virtio`、`psl_literpc`、`psl_litequeue`。顺序错了也必须能工作（-EPROBE_DEFER + §5 第 8 步的重试），测试里专门打乱一次。

| 模块 | 约行数【推断】 | 导出 |
|---|---|---|
| psl_vivian_pci | 650 | `psl_vivian_region()`、`psl_vivian_irq()`、`psl_vivian_stalled()`、stall 通知链注册、`psl_vivian_get_mbox/liteipc()`、`psl_vivian_register_provider()` |
| psl_vivian_mbox | 1000 | `psl_vivian_mbox_chan(mbox, domain, ch)`、`psl_vivian_mbox_mem_ready()` |
| psl_liteipc | 450 | `psl_liteipc_open/close/send/…`（只给 B5 与测试） |
| psl_vivian_virtio | 750 | 无 |
| psl_virtio_rpmsg_bus（仅主线） | 主线文件 + ~20 行补丁 (a)（(b) 可选 ~20 行） | 与主线相同（无） |
| psl_literpc | 1000 | 无 |
| psl_litequeue | 650 | 无（原厂的 `lq_*` 内核 API 不需要） |

所有导出名以 `psl_` 开头，不与原厂受保护导出重名【推断：check_ko 会核对】。

---

## 3. B1 `psl_vivian_pci`：PCI / iATU / MSI

**probe 顺序**（外部可观察；对应 `p0-dep-copro_pcie.md` (C)1–8 与 `device-spec.md` §1–3）：
1. `pcim_enable_device`；要求 BAR0/2/4 都是内存 BAR 且长度满足访问范围（BAR0 ≥ 0x9000、BAR2 ≥ 0x4000、BAR4 ≥ 0x8000000），否则 -ENODEV（原厂不检查大小，我们检查【确认原厂行为】critic-binary [C16]）；`pcim_iomap_regions` 整 BAR 映射。
2. `dma_set_mask_and_coherent(32 位)`（同原厂【确认】critic-binary [C17]）；`pci_set_master`。
3. iATU：只清并写参考表的 9 个区域（i = 0…8），每个区域写序：LOWER/UPPER_BASE（= `pcibios_resource_to_bus()` 得到的 BAR 总线地址 + 偏移；virt 上等于 CPU 地址，但用总线地址在有地址转换的主机上也正确）→ LOWER/UPPER_TARGET → CTRL1 置 bit13 → LIMIT / UPPER_LIMIT → CTRL2 清 bit30 置 bit31；写后回读 CTRL2，EN 未置位则 -EIO（原厂不检查；我们检查）。
4. `pci_alloc_irq_vectors(pdev, 32, 32, PCI_IRQ_MSI)`，返回值 ≠ 32 即失败（与原厂一致；`pci_msi_vec_count` 在原厂被裁剪）。原厂内核 + virt ITS 上已实测可拿到 32 个【确认】`logs/critic-emu-p10-noicount.log`。
5. `pci_save_state`；初始化 `struct psl_vivian`；创建 3 个 auxiliary 设备；状态 = online。
6. DMA 内存：子驱动一律用 `dma_alloc_coherent(&pdev->dev, …)`。若 PCI 设备有 of_node 且带 `memory-region`，先 `of_reserved_mem_device_init_by_idx`（原厂 DT 下得到 32 MiB 专属 CMA【确认】`p0-dt.md` §3）；否则依赖全局 CMA。**LiteQueue AP 实例要 16 MiB 连续内存**，主线 / 原厂默认全局 CMA 只有 16 MiB（两份配置都是 `CONFIG_CMA_SIZE_MBYTES=16`【确认】）→ 无 DT 时内核命令行加 `cma=64M`【推断】。设备模型对不在真机 IOVA 窗口 [0xb000_0000, 0xf000_0000) 的地址记 `X dma-outside-iova`（`device-spec.md` §9.1），测试把它当失败处理。

**生命周期与 stall**：
- `remove` / 链路断开：按 §2 的顺序删 auxiliary 设备，再 `pci_free_irq_vectors`、disable。重新 probe（`/sys/bus/pci/rescan`）= 新链路周期，设备侧握手与 0xa55 全部重来（`device-spec.md` §1.1）。
- stall：`psl_vivian_stalled()` + 原子通知链；debugfs `psl_vivian/stall`（0/1）供测试。子驱动在 stall 时：LiteRPC write -EBUSY、LiteQueue ioctl/mmap -EBUSY、状态页 +8 = 1（与原厂可观察行为一致【确认】`p0-dep-literpc-litequeue.md` §4、§6）。
- PM：runtime suspend 时 CPUSS 页 +0x238 写 1、轮询到 3（上限 5 s）、写 0xffffffff、保存配置、D3hot；resume 时 D0、恢复配置、重做 iATU、+0x240 写 0xaabb 回读【确认】`p0-dep-copro_pcie.md` (C)9–10。**P3 范围待定**（见报告）：若 difftest 第 15 步的挂起子步要比较，PM 与 B5 每次 ioctl / mmap 前后的 pm get/put 就是必需的；否则三种配置里都把该子步标 SKIP（§7.2）。

**不复刻**：interconnect 投票、ipc_logging / trace_report、msm_pcie 事件与错误恢复注册、唤醒 GPIO、`pci_lsm_*` dmabuf 接口、`15b3:101f` 别名（可加，无害）。

**差分可见行为**：9 个窗口的最终值（`iatu-ready` 快照）；MSI 32 向量；Command 位顺序不比较。

**测试**：主线 + vivian-ep：probe 成功、`/proc/interrupts` 有 32 个 `ITS-PCI-MSI`、transcript `iatu-ready ref=ok`；设备钩子 `msi-test` 后每个已注册向量计数 +1；BAR 改 32 位 / 拓扑 1/2 各跑一次；remove/rescan 循环 20 次无泄漏（debug 内核 kmemleak）；无 `X dma-outside-iova`。

---

## 4. B2 邮箱与 lite_ipc

### 4.1 B2a `psl_vivian_mbox`（auxiliary 驱动，绑定 `psl_vivian.ipc`）

- 5 个 `mbox_controller`（`devm_mbox_controller_register`），通道数 3/3/3/9/3。域 1/2/3：`txdone_irq = true`；域 5：`txdone_poll = true`，`last_tx_done` = 读 SEND ≠ 1，`txpoll_period` 1 ms；域 4：只收（`send_data` 返回 -EINVAL）。
- 消息类型：`struct psl_ipc_msg { u32 n; u32 w[7]; }`（n ≤ 7）。
- **向量归属**（评审后修订）：控制器在 probe 时、在触发握手之前，一次性为它拥有的全部向量 `request_irq`（rx 11+c 中由它分流的那些、tx-ack 20–28）；通道 `startup` / `shutdown` 只改软件状态，**不**再 `request_irq` / `free_irq`。向量 11 例外：它属于 (4,0)，由 B3 经通道回调使用，同样由控制器持有。
- **接收分流**：
  - 寄存器模式接收：MSI 11+c → 读 DR0…DR6 → **先**写 SEND = 2（无论有没有客户端都写，否则设备在寄存器模式下会一直等 SEND = 2）→ 分发。
  - (4,2)：首字 0x2223130a 的消息交给握手状态机；其他消息若 `chan->cl` 非空则 `mbox_chan_received_data`，否则放进该通道 64 条的早期缓冲，客户端绑定（`startup`）时按顺序回放。
  - 其他通道：`chan->cl` 为空时同样进早期缓冲（主线 `mbox_chan_received_data` 不检查 `chan->cl`【确认】，绝不能在无客户端时调用）。
- 寄存器模式发送（`send_data`）：读 SEND，≠ 1 → 写 DR0…DR(n−1)、写 SEND = 1；= 1（对端没取走）→ 消息留在控制器内部，hrtimer 每 1 ms 重读，最多 1 s，超时 `mbox_chan_txdone(chan, -ETIME)`。tx-ack MSI（20+c / 23+c / 26+c）的硬中断里 `mbox_chan_txdone(chan, 0)`；不写 SEND【确认】`p0-dep-copro_liteipc.md` (C)2。客户端用 `tx_block = true, tx_tout = 1000`。
- `send_data` 对暂时性条件（SEND = 1、环满）一律返回 0 并在内部等待：主线 mailbox 核心在 `send_data` 失败后不会自动重试【确认】主线 6.12.58 `drivers/mailbox/mailbox.c` `msg_submit()`。
- 内存模式（握手成功后，只对 (2,0..2)、(4,0..2)）：
  - 发送 = SEND 写 0 → 写元素到槽 w → `dma_wmb()` → w 推进 → SEND 写 1；随后用 `irq_work` 调 `mbox_chan_txdone`（不能在 `send_data` 里直接调）；环满 → 内部等待（最多 1 s）。设备按"SEND = 1 之前是否有 SEND = 0"判断门铃模式（`device-spec.md` §5.3），所以这个写序是协议的一部分。
  - 接收 = MSI 后读 w → **校验 w < 254**（否则记错误、该通道标记损坏、停止处理到下一个链路周期）→ `dma_rmb()` → 逐元素读出并分发 → `dma_mb()` → 写回 r；无 ack。
  - n（254）与 esz（32）是 AP 自己写进环头的常量，**只用本地常量，绝不从共享内存重读**。
- 通道 `startup`：先回放早期缓冲，再主动排空一次环 / DR（补上解除屏蔽前到达的消息；原厂 copro_virtio 用"上线时同步读一次"做同一件事【确认】）。
- **握手**（设备以"向量 13 解除屏蔽"为触发条件，`device-spec.md` §6.6）：
  - 控制器先准备好握手状态，再 `request_irq` 向量 13。
  - 收到 0x2223130a 请求：若尚未发出 ring info → 分配 0xc000 环缓冲（`dma_alloc_coherent`，清零，6 个环头写 n = 254、esz = 32、r = w = 0）→ 经**内部发送路径**在 (2,2) 以寄存器模式发 `{0x2223130a, 0xc000, lo, hi, 254, 32}` 并等 tx-ack（1 s）→ 等响应（10 s）字 1 = 0 → 6 个通道切内存模式 → `complete(&mem_ready)`。
  - 已发出 ring info 之后到达的请求：只记录、不再发 ring info、不改变状态（原厂在这里会进入不可恢复的 state 4【确认】critic-binary [C5]，我们不复制）。已切内存模式后在寄存器模式通道上又收到 0x2223130a：记录并忽略。
  - 失败（响应字 1 ≠ 0 或超时）：留在寄存器模式并报错；在同一链路周期内收到**新的**请求时重新开始握手【推断：真机 Vivian 是否会再发请求未知】。
  - 客户端在域 2 上的发送在 `mem_ready` 之前由 B2b 挂起（§4.2），握手消息本身不经过客户端通道。
  - **不复制**原厂握手线程里不可停止的 `lite_ipc_init` 重试循环（原厂在每次加载时都会跑一段，期间下线会卡住 `kthread_stop`【确认】`logs/critic-emu-p10-noicount.log`）：握手完全由中断与 work 驱动，remove 时可随时取消。

**差分可见行为**：`lipc.<msg_id>` 流里的消息内容与顺序；握手各步。环 r/w 推进**不**作为差分项（`device-spec.md` §14.3 N12）。

**测试**：device 侧 `ipc-stall on` 时阻塞发送 1 s 后 -ETIMEDOUT；握手拒绝（设备回字 1 = 1）→ 寄存器模式继续；链路周期内握手只做一次；重复请求不导致失败；内存模式 253 条满环；设备写入越界 w（qtest 注入）→ 通道标记损坏、无 KASAN 报告；无客户端的 (4,c) 收到消息 → 不崩溃、客户端绑定后收到回放。

### 4.2 B2b `psl_liteipc`（msg_id 路由，auxiliary 驱动，绑定 `psl_vivian.liteipc`）

- 经 `psl_vivian_get_mbox()` 取得控制器（未就绪 → -EPROBE_DEFER），用 `mbox_bind_client` 绑定 A55 的 (2,1)(2,2)(4,1)(4,2) 与 (4,3…8)、域 1/3/5 的通道（按需）。
- `psl_liteipc_open(msg_id, cb, priv)` 按 msg_id 编码选发送通道 `[31:28]/[27:24]` 与接收通道 `[23:20]`；接收按（接收通道, 字 0 全等）分发；无匹配的消息缓存最多 64 条，`open` 时可选回放【确认】(C)4、`p0-dep-copro_liteipc.md` §5.2。
- 域 2 的发送在 `psl_vivian_mbox_mem_ready()` 完成前阻塞（最多 120 s，之后按寄存器模式继续）。
- 回调在线程上下文（路由层把消息排进 workqueue 再分发）——比原厂的硬中断回调宽松，客户端可以睡眠【推断：差异只在 AP 内部】。
- 收到 0x22131309（Vivian 请求挂起）：交给 B1 的 PM（§3）；无 PM 时只记日志。
- 绑定成功后在 B1 登记 `liteipc` 槽（§2）。
- `/dev/lite-ipc` 兼容节点：P2 不做（只有 bootsrv、cds-service 用【确认】），留作 B2c。

**测试**：LiteQueue 命令在握手前发出时，阻塞到握手完成后以内存模式发出（设备记录按 msg_id 分流比较，不受影响）。

---

## 5. B3 `psl_vivian_virtio`：virtio transport

行为（`p0-dep-copro_virtio.md` (C)1–9，`device-spec.md` §8–9）：
1. 经 `psl_vivian_get_mbox()` 取控制器，绑定 (4,0) 接收（`mbox_bind_client`）。收到字 0xa55 → 读区域 15 资源表；**所有校验在使用之前完成**：cvdev_cnt ≥ 1（只用条目 0）、chan_num 0…8、peer_domain == 4（1 = SH 变体，暂不支持）、peer_ipc_tx_chan == 0、peer_ipc_rx_chan 0…2、num 为 2 的幂且 ≤ 0x200、align 为 2 的幂且 ≥ 4；任一不满足 → 报错并保持等待（设备可修表后重发）。原厂在 chan_num > 9 时 UBSAN trap → panic，peer_domain ∉ {1,2,4} 时以 -19 失败且之后卡住到下一个链路周期【确认原厂行为】critic-binary [R10]；我们一律返回错误且可重试。
2. 重复的 0xa55、或 ready 之后的 0xa55：忽略并计数（原厂在 work 运行期间再来 MSI 11 会 NULL 解引用 panic【确认】，我们必须没有这个窗口：0xa55 处理与 vq 通知走同一个通道回调，按字值分派，不释放 / 重新申请中断）。注意：设备默认在握手完成且看到向量 11 解除屏蔽后才发 0xa55（`device-spec.md` §8.5 `a55-gate=vec11`）。控制器在 probe 时就持有并解除向量 11 的屏蔽（§4.1），所以 0xa55 可能在 B3 绑定 (4,0) 之前到达：控制器把它放进 (4,0) 的早期缓冲，B3 绑定时回放，不会丢失。
3. `virtio_device`：id = VIRTIO_ID_RPMSG（7）；`dev.parent = &pdev->dev`（DMA 设备）；config ops：`get_features` 只返回 bit 33（ACCESS_PLATFORM；VERSION_1 是 bit 32【确认】主线头文件），`finalize_features` 返回 0，`get_status/set_status/reset` 读写表 +0x170 单字节（`readb/writeb`），stall / 挂起时 get 返回 0、set 拒绝；`get`（config 空间）：主线目标返回 `{u32 buf_size = 1024}`，原厂目标不提供。
4. `find_vqs`：2 个 vq（0 = input，1 = output），num / align 读表；每个 vring 单独 `dma_alloc_coherent(PAGE_ALIGN(vring_size))` 并清零；写表：先一条 64 位写 `{num, align}`（+0x198 / +0x1b8），再 64 位写 DMA 地址（+0x180 / +0x1a0）【确认原厂顺序】critic-binary [C8]；`vring_new_virtqueue(i, num, align, vdev, weak_barriers = false, context, ring, notify, cb, name)`。**不调用** `virtqueue_set_dma_premapped`（除非 `PSL_VQ_PREMAPPED`，§1.4）：ACCESS_PLATFORM 已协商，virtio_ring 走 DMA API（dma 设备 = `vdev->dev.parent`），dma-direct 下描述符地址 = 缓冲物理地址 = bufs_dma + 偏移。
5. DRIVER_OK：`set_status` 带 bit 2 时先写 +0x1d8（u32 = num_bufs × buf_size）、+0x1c0（u64 bufs_dma），最后写状态；用 `writel/writeq` 保证顺序。num_bufs / buf_size / bufs_dma 取自 VRB 的 `struct virtproc_info`（`vdev->priv`）：两个目标上该结构布局都与主线 6.12.58 相同（rvq 0x08、svq 0x10、rbufs 0x18、num_bufs 0x28、buf_size 0x2c、bufs_dma 0x38）【确认】critic-binary [C13]；代码里放一份私有定义并由 `abi-check.sh` 在原厂 BTF 上回归检查【推断：耦合点，见 §9】。
6. kick（notify）：经 (2, peer_ipc_rx_chan) 发 1 字 `1 << vq->index`；环满 → 退避重试（最多 10 ms，超时报错并返回 false 让 vq 标记 broken——比原厂"忙重试 500 次后丢弃"更显式）【推断】。
7. 通知接收：(4, peer_ipc_tx_chan) 的回调里字 1 → `vring_interrupt(vq0)`，字 2 → vq1，其他记录；在 workqueue 里调（同原厂，避免硬中断里跑 rpmsg 回调）。
8. **通道创建**（评审后修订）：`set_status(DRIVER_OK)` 排一个 work；另在 rpmsg 总线上注册 `BUS_NOTIFY_BOUND_DRIVER` / `BUS_NOTIFY_ADD_DEVICE` 通知。work 用 `device_find_child(&vdev->dev, …)` 找名为 `rpmsg_ctrl` 的 rpmsg 设备，找到就按表顺序对每项 `rpmsg_create_channel(ctrl, &chinfo)`，之后再处理一次通知通道（补上期间到达的通知）；找不到则在通知到来或 100 ms 后重试，最多 30 s，超时报错。原因：B3 不导入任何 VRB 符号（用私有 `virtproc_info` 副本），modules.dep 无法保证 VRB 先加载；VRB 未绑定时 DRIVER_OK 不会到来，设备保持沉默（`device-spec.md` §8.5）【确认】critic-completeness。原厂 copro_virtio 是 5 s 轮询后放弃【确认】`p0-dep-copro_virtio.md` §6.1。
9. 拆除：`rpmsg_release_channel` 每项 → `unregister_virtio_device` → 释放 vring → 解绑通道；新链路周期整套重来。

### 5.1 `psl_virtio_rpmsg_bus`（只用于主线目标）

主线 6.12.58 `drivers/rpmsg/virtio_rpmsg_bus.c` 原样复制（GPL-2.0，保留版权头），模块名改为 `psl_virtio_rpmsg_bus`，补丁：
- (a) **必需**：probe 时若 `vdev->config->get` 非空，`virtio_cread_le` 读 config 偏移 0 的 u32 作 `buf_size`（合法范围 512…4096 且为 2 的幂，否则 512）。主线固定 `MAX_RPMSG_BUF_SIZE = 512`【确认】`virtio_rpmsg_bus.c:131`。
- (b) **可选（真机 / IOMMU 才需要）**：`rpmsg_sg_init` 额外设置 `sg_dma_address = bufs_dma + (va − rbufs)`、`sg_dma_len`（主线只设 page/offset【确认】`:177–186`），发送路径同理；只有打了 (b) 才允许开 `PSL_VQ_PREMAPPED`。理由：有 IOMMU 时 DMA API 会给每个缓冲另起一个 IOVA，违反远端"描述符地址落在 [bufs_dma, bufs_dma + len)"的要求（`device-spec.md` §9.1）；无 IOMMU 的 QEMU 里不需要。
- 测试只加载 `psl_` 版本，不加载内建的 `virtio_rpmsg_bus.ko`（§1.1）。
- 上游化方向（P2 之后）：把 (a) 做成 virtio-rpmsg config 空间里的可选字段（需要新特性位），(b) 做成 VRB 对 premapped vq 的通用支持【推断】。

**差分可见行为**：状态序列 0,1,3,7；vring / 缓冲字段写入值（符号化）；`vq-setup`；rpmsg 消息内容。kick / notify 条数不比较（`device-spec.md` §14.3 N12）。

**测试**：0xa55 补发与 MSI 重复不崩溃（`device-spec.md` §8.5 的补发路径人为触发）；表错误（chan_num 10 → 原厂会 panic；peer_domain 7 → 原厂 -19 后卡住；num 非 2 的幂）→ 报错不 panic，设备修表重发后成功；**每个 vq1 描述符地址都落在 [bufs_dma, bufs_dma + bufs_len)**（设备记录无 `X vq-addr`）；VRB 在 B3 之后加载 → 通道照样出现；拆除 / 重建 20 次；debug 内核 DMA_API_DEBUG 无告警。

---

## 6. B4 rpmsg 与 LiteRPC 字符设备

### 6.1 rpmsg

- 总线：主线 = `psl_virtio_rpmsg_bus`；原厂 = 原厂签名 VRB（需先加载原厂签名的 `rpmsg_ns.ko`，它是 VRB 的依赖【确认】）。
- 通道来自资源表（§5 第 8 步），不发名字公告（F_NS 未协商）；VRB 自己的动态地址从 1024 起，与 LiteRPC 自分配池 0x400…0x7ff 重叠，冲突时 open 失败重试（同原厂）【确认】。
- `/sys/bus/rpmsg/devices/` 下有 5 项：4 个资源表通道 + VRB 的 `rpmsg_ctrl`【确认】主线 `virtio_rpmsg_bus.c:952`。

### 6.2 为什么是内核兼容驱动而不是用户态

1. 原厂 `literpc.so`（以及 pico-copro、difftest 驱动程序）直接打开 `/dev/literpc_ctrl<N>`、`/dev/literpc<M>`，用 136 字节 ioctl、读写带 8 字节地址头的缓冲、读 sysfs `ept_name` / `addr`（`%u`，未打开时 4294967295）【确认】`p0-dep-literpc-litequeue.md` (C)、critic-binary [C19]；不改库就必须由内核提供同样的 ABI。用户态库实际用到的路径与调用经评审逐项核对，与 (C) 一致（只差 pico-copro 已知偏差，15 步场景不触发）【确认】critic-completeness。
2. AP 地址 0 的名字服务要随时应答 Vivian 侧客户端（`device-spec.md` §11.2），不能依赖某个守护进程先起来；原厂就是内核端点 `svr-FIXED_ADDR_0`【确认】critic-binary [C22]。
3. 主线 `rpmsg_char`：端点的 dst 在创建时固定，没有"每次写指定目的地址"；需要 `rpmsg_ctrl` 才能动态建端点，而原厂配置没有 `RPMSG_CTRL`【确认】；端点名只有 32 字节（LiteRPC 用 128）。用户态方案需要 LD_PRELOAD 垫片，原厂二进制库无法改。
结论：`psl_literpc` = 主线 `rpmsg_char.c` + `rpmsg_ctrl.c` 派生（GPL-2.0，保留版权），按下表改。

### 6.3 `psl_literpc` 规格（全部【确认】自 `p0-dep-literpc-litequeue.md` (C)1–12，除标注外）

| 项 | 行为 |
|---|---|
| 绑定 | rpmsg id 表 `"rpmsg_chrdev:A55"`（以后可加 sh/scp/cam_mcu）；**无** `.callback`（不建默认端点） |
| 设备号 / class | `alloc_chrdev_region(…, "literpc")`；class `literpc`；控制设备与端点设备共用一个 minor ida |
| 控制设备 | `literpc_ctrl<N>`（ctrl ida 从 0），父设备 = rpmsg 设备（因此 `device/name` = `rpmsg_chrdev:A55\n` 来自 rpmsg 核心）；属性 `addr_used_count`、`addr_released_list_count` |
| CREATE | ioctl `0x4088b501`，136 字节 `{name[128], u32 src, u32 dst}`；先判命令号（其他命令 -EINVAL，不是 -ENOTTY），再拷参数（失败 -EFAULT）；**不查重**，建端点设备 `literpc<M>`（父 = 控制设备，class 设备直接挂在 class 父设备目录下【确认】主线 `core.c:3262`），返回 0 |
| 端点 open | 已打开 → -EBUSY；src = 0xffffffff → 从 0x400…0x7ff 分配（循环递增，回绕后取最低空闲且跳过最近释放的 ≤100 个），耗尽 -ENOMEM；`rpmsg_create_ept` 失败（地址冲突）→ 归还地址，-EINVAL |
| close | 销毁 rpmsg 端点、归还自动地址、清空队列；**保留**端点设备（`addr` 变回 4294967295） |
| DESTROY | 端点设备上 ioctl `0xb502`：销毁端点与设备节点，返回 0；该 fd 之后 read/write -EPIPE、poll EPOLLERR；其他命令 -EINVAL |
| read | 一次一条：`u32 对端地址, u32 本端地址, rpmsg 负载`；缓冲不够截断并丢弃余下；空队列阻塞或 -EAGAIN；端点消失 -EPIPE；队列无上限 |
| write | 总长 17…1016，否则 -EINVAL；stall → -EBUSY（最先判断）；`+4` 处 u32 = 目的地址，`+8` 起为负载；`O_NONBLOCK` → `rpmsg_trysendto`，否则 `rpmsg_sendto`；成功返回总长 |
| poll | 有消息 EPOLLIN\|EPOLLRDNORM；端点消失 EPOLLERR；从不 EPOLLOUT |
| sysfs（端点） | 必需：`ept_name`（全名 + `\n`）、`addr`（`%u`）；两个库只读 `literpc_ctrlN/device/name`、`literpc_ctrlN/literpcM/ept_name`、`literpcM/addr`【确认】critic-completeness（vendor.transcript、`pico-copro/src/literpc.c:102-169`）。建议另有 `name`、`src`、`dst`、`kernel_ept`；统计类属性可省 |
| 编号 | 端点设备名集合与顺序必须与原厂一致：`literpc0` = 名字服务；控制设备 / 端点的 ida 号在通道移除时释放，使每个链路周期（PCI remove / rescan 之后）重新得到 `literpc_ctrl0` / `literpc0` |
| AP 名字服务 | probe 时建内核端点 `svr-FIXED_ADDR_0`（地址 0），并为它建端点设备（使 `literpc0` = 名字服务）；请求 = 服务名（长度 1…28 且 28 字节内有 NUL，否则回 0xffffffff；**必须**防住不以 NUL 结尾的输入——原厂在此 `__fortify_panic`【确认】critic-binary [C22]）；查本控制设备下 `ept_name == "svr-"+名字` 且已打开的端点，回 u32 地址或 0xffffffff；回复带回请求 seqno，在 workqueue 里发（不在 rx 回调里阻塞） |
| 通道移除 | 销毁全部端点设备，释放 ida |
| MTU | 1008（不调用被裁剪的 `rpmsg_get_mtu`，常量 = buf_size − 16） |

不做：原厂内核 API `literpc_*`（只有其他原厂模块用）、bevent、PM 回调、统计计时属性。

**测试**（评审后修订：pico-copro 的测试不碰内核，原文引用的"pico-copro LiteRPC 测试"并不存在）：
- `S/userspace/abi-tests/` 的 LiteRPC 用例（`p0-feasibility.md` §8：13 条，含第二次 open -EBUSY、未知 ioctl -EINVAL、write 16 / 1017 字节 -EINVAL、DESTROY 后 -EPIPE / EPOLLERR、read 截断、`addr` 4294967295、close 后重开、stall 下 -EBUSY）；
- 设备钩子 `ns-query-raw` 注入 28 字节无 NUL 的名字 → 不崩溃、回 0xffffffff；
- difftest 15 步经原生运行器（`p0-feasibility.md` §8）在客体里跑，对照原厂栈的用户态输出逐字节比较。

---

## 7. B5 `psl_litequeue` 与测试辅助

### 7.1 `psl_litequeue`（auxiliary 驱动，绑定 `psl_vivian.lq`）

行为【确认】自 `p0-dep-literpc-litequeue.md` (C) LiteQueue 1–10、critic-binary [C20][C21]：
- **对象生命周期**（评审后补充）：
  - 状态页（1 页）与 LiteQueue 核心对象在**模块 init** 时分配（或由打开的文件引用计数），跨 aux 解绑与链路周期存活；同一物理页一直不变（原厂在平台 probe 时分配、跨离线 / 上线不变，旧映射一直有效【确认】`p0-dep-literpc-litequeue.md` §6）。
  - 状态页用 `vm_insert_page`（带页引用）映射，不用对可释放页的 `remap_pfn_range`。
  - aux 设备 remove 等于"下线"（同原厂 `lq_set_online(false)`）：清 online、`misc_deregister`、释放 AP 实例与 COPRO 映射信息；不释放状态页与核心对象。
  - fops 从不解引用每个 aux 实例的数据，只通过核心对象（带锁）访问当前实例；下线期间旧 fd 上的 ioctl 返回 -1（找不到）、mmap 失败，重新上线后照常工作。
  - 测试：打开 `/dev/lq` 并映射状态页 → PCI remove / rescan → 在旧 fd 上 ioctl / mmap、读旧映射，debug 内核（KASAN）零报告。
- 上线（经 `psl_vivian_get_liteipc()` 拿到 lite_ipc，未就绪 → -EPROBE_DEFER）：分配 16 MiB DMA 内存 → 发 `{0x22231308, lo, hi, size>>14, 0x20 | type<<14 | entries<<16}`（原厂值 0x00800020）→ 等回复（字 4 低 4 位 = 1，高 4 位 = 1 成功），每次 1.5 s、最多 51 次；失败则不带 AP 实例上线。回调必须拒绝 ≥ 29 字节的回复（原厂在此 `__fortify_panic`）。
- COPRO 表 = 区域 19 偏移 0（128 × 48），不初始化、不写（除 0x6c03 清项）；`addr` 经 iATU 参考表换算到 BAR4 偏移（`addr − 0x2_0c00_0000`，仅窗口 8 内；其他窗口按表换算）。
- `/dev/lq` misc：只在上线期间存在；ioctl 统一先拷 48 字节 `{name[32], e_sz, e_cnt, u64 addr}`，stall → -EBUSY；`0x6c01` → −524；`0x6c02` → 回填三字段、返回 `映射号 << 12`（COPRO 第 i 项 = i，AP 第 i 项 = 128 + i；找不到 −1）；`0x6c03` → 清表项；`0x6c04` → 0 / 找不到 -EINVAL；`0x6c05` → 唤醒链路（`pm_runtime_get_sync/put`），0；其他 -EINVAL。查找先 AP 表后 COPRO 表，名字按 32 字节比较。若 PM 在 P3 范围内：每次 ioctl / mmap 前后 `pm_runtime_get_sync/put`（原厂如此【确认】critic-completeness）。
- mmap：pgoff 0x12345 → 状态页（1 页，可写）；pgoff = 映射号 → 长度必须等于 `round_up(e_sz·e_cnt + 0x40, 4096)`；COPRO 队列 `remap_pfn_range` + `pgprot_noncached` 映射 BAR；AP 队列 `dma_mmap_attrs`。
- 状态页：`+0 suspended`、`+4 online`、`+8 pcie_stall`（内核写，每次写后 `smp_wmb`），`+0xc user_count`（用户写，上线清 0）；下线时先清 online，等计数归零（≤ 10 s）。
- 内核里任何读队列 `wr_idx` 的代码都要校验 `wr_idx < e_cnt`（共享内存不可信）。
- **debugfs `psl_litequeue/state`（必需）**：写 `offline` / `online`，语义与原厂 debugfs `copro_litequeue/state` 相同：misc 注销 / 注册、AP 实例重建、状态页复位为 `{0,1,0,0}`。差分第 15 步的离线子步依赖它（§7.2）。
- 原厂 `lq_*` 内核 API 不做（使用者都是原厂模块）。

### 7.2 测试辅助与差分第 15 步的映射（不属 B1–B5，P3 两边都要有）

设备侧钩子见 `device-spec.md` §16。AP 侧的 stall / 离线 / 挂起必须由 AP 内核触发，两边各一个等价的小工具：
- 原厂栈：`psl_copro_testctl.ko`（未签名，依赖原厂 `copro_pcie` 的**未签名**导出 `copro_pci_set_stall/clear_stall/remove_ep`，导入合法【确认：未签名模块之间可互相导入】），debugfs `psl_copro_testctl/{stall,remove}`；LiteQueue 离线用原厂 debugfs `copro_litequeue/state`；PCI 离线另可用 `/sys/bus/pci/devices/<bdf>/remove` + `/sys/bus/pci/rescan`。
- 自写栈：B1 的 debugfs `psl_vivian/stall`；B5 的 debugfs `psl_litequeue/state`；PCI 离线同样用 sysfs。

difftest 第 15 步（`pico-copro/difftest/driver.c:212-239`）的 copro-sim 命令 → 原生运行器（`p0-feasibility.md` §8 (c)）里的等价动作【确认 copro-sim 语义】/【推断：映射】：

| copro-sim 命令 | 原厂栈 | 自写栈 | 运行器随后等待 |
|---|---|---|---|
| `state 2 1` / `state 2 0`（pcie stall） | `psl_copro_testctl/stall` 写 1 / 0（原厂 stall 也会让 LiteRPC write 返回 -EBUSY） | `psl_vivian/stall` 写 1 / 0 | 状态页 +8 变为 1 / 0；stall 期间不发任何 LiteRPC 调用 |
| `state 1 0` / `state 1 1`（离线 / 上线） | debugfs `copro_litequeue/state` 写 `offline` / `online` | debugfs `psl_litequeue/state` 写 `offline` / `online` | 状态页 +4 变化；`/dev/lq` 消失 / 重新出现 |
| `state 0 1` / `state 0 0`（挂起） | 设备钩子 `suspend`（经 sim_ctl），原厂 copro_pm 挂起 | 同上；需要 B1 PM + B5 pm get/put（§3），否则三种配置都标 SKIP | 状态页 +0 == 1，超时 10 s |
| `state 3 0` | 删除（copro-sim 专有的 user_count 复位） | 删除 | — |

---

## 8. 需要复刻的外部可观察行为（P3 差分基准）

1. **设备记录**（`device-spec.md` §14，语义比较模式 N1–N18）：iATU 窗口快照；lite_ipc 消息（按 msg_id，折叠重发）；握手各步与参数；资源表字段与状态序列；vring 与缓冲登记；每条 rpmsg 消息（含名字查询、tracking 命令、反向调用；seqno 字节掩码）；LiteQueue 建实例与表写入；PM 握手。kick / notify / msi / ipc-ack / 环索引 / vq-used 只比条数（信息性）。
2. **用户态可见**：设备节点名与出现 / 消失时机；库实际读取的 sysfs 文件（`literpc_ctrlN/device/name`、`literpc_ctrlN/literpcM/ept_name`、`literpcM/addr`）的内容，以及 `/sys/class/literpc/` 下 `literpc*` 子项的名字集合与编号（kernfs 目录顺序由名字哈希决定，名字相同则顺序相同）——包括 PCI remove / rescan 之后的编号；统计类 sysfs 文件不要求存在（评审后修订：垫片只记录 `/sys/class/literpc` 下的打开与目录遍历，两个库都不读统计文件【确认】critic-completeness）；ioctl 返回值与 errno；read/write/poll 语义；mmap 偏移与长度检查；状态页字段。
3. **允许的差异**（不得出现在语义记录里）：内核日志文本、debugfs 布局、ipc_logging / trace 上报、中断名、请求了哪些 MSI 向量、Command 寄存器写序、存储型寄存器的访问、关机 / 拆除流量（N17 截断之后）；以及修正原厂崩溃路径（重复 MSI 11、表越界、名字不以 NUL 结尾、超长 LQ 回复）——原厂在这些输入下 panic，我们返回错误。

---

## 9. 风险与耦合点

| 风险 | 处理 |
|---|---|
| 主线测试内核缺 `AUXILIARY_BUS` | 重建（§1.1，见报告）；回退为平台子设备（§0） |
| `struct virtproc_info` 私有布局（B3 读 num_bufs/buf_size/bufs_dma） | 两目标都与主线相同【确认】critic-binary [C13]；`abi-check.sh` 在原厂 BTF 上回归；主线目标可改为 `psl_virtio_rpmsg_bus` 导出访问函数，消除耦合 |
| 不设 premapped 依赖 dma-direct 地址等于缓冲物理地址 | QEMU 无 IOMMU，成立；B3 测试断言描述符地址在缓冲区内；真机 / IOMMU 用补丁 (b) + `PSL_VQ_PREMAPPED` |
| 原厂内核上 32 向量 MSI | **已解除**【确认】`logs/critic-emu-p10-noicount.log` |
| 16 MiB 连续 DMA | DT `memory-region` 或 `cma=64M`；`-m 2G` 时地址恰在真机 IOVA 窗口内（巧合），模型对窗口外地址记 `X dma-outside-iova` |
| VRB 晚于 B3 加载 | §5 第 8 步的 work + 总线通知 + 重试；测试打乱加载顺序 |
| `rpmsg_create_channel` 依赖 VRB 注册的 `rpmsg_ctrl` 设备 | 两个 VRB 都无条件注册【确认 主线源码；原厂按 `p0-dep-copro_virtio.md` §6.4】 |
| 握手挂起导致 LiteQueue 上线晚于原厂 | 设备记录按 msg_id 分流比较；运行器等 `/dev/lq` 出现与状态页 online（`p0-feasibility.md` §8 (d)） |
| kCFI：回调原型必须与内核期望一致 | `check_ko.py` + `kcfi_hash.py`；debug 内核跑一遍 |
| mailbox 框架队列长度 20（`MBOX_TX_QUEUE_LEN`【确认】）、`tx_block` 超时 | 客户端按需重试；lite_ipc 每个服务同一时刻只有一个未决请求，压力小【推断】 |
| `/dev/lq` 旧 fd / 旧映射在链路周期之间失效 | §7.1 的生命周期规则 + KASAN 测试 |

---

## 10. 目录、构建与测试计划

```
S/drivers/
  psl_compat.h                 # 两个目标之间的唯一差异点
  psl_vivian_pci/  psl_vivian_mbox/  psl_liteipc/  psl_vivian_virtio/
  psl_virtio_rpmsg_bus/        # 仅主线：主线文件副本 + patches/*.patch（(a) 必需，(b) 可选）
  psl_literpc/  psl_litequeue/  psl_copro_testctl/
  build.sh {mainline|stock} [module…]
  test/  payloads/  scenarios/
S/userspace/abi-tests/         # 内核 ABI 一致性测试（p0-feasibility.md §8）
S/difftest/native/             # 原生差分运行器（p0-feasibility.md §8）
```
- 主线：`kernel/build-ext-module.sh S/drivers/<m> out/drivers/mainline/<m> base W=1 C=1`（`WERROR=1 KMI_STRICT=1`）；debug 变体同一源码再编一次。前提：重建后的 base / debug 内核带 `AUXILIARY_BUS`。
- 原厂：`stock/modbuild/build-ext-module.sh --extra-symbols <依赖模块的 Module.symvers> S/drivers/<m> out/drivers/stock/<m>`，加 `-DCONFIG_PSL_STOCK_GKI`；`check.txt` 不得有 FAIL；`kcfi-expect.txt` 列出全部回调。
- 用户态 payload 一律静态链接（客体 initramfs 没有动态加载器【确认】）；需要动态链接的 difftest 驱动按 `p0-feasibility.md` §8 (a) 带上加载器。

测试阶段（每步都在 `logs/p2-*.log` 留证据，判定看日志关键行而不是 QEMU 退出码【确认】`p0-stock-boot.md` §1；全部在 icount 下跑，`p0-feasibility.md` §6）：
1. B1 单独：probe、32 MSI、`msi-test`、`iatu-ready ref=ok`、remove/rescan。
2. + B2a/B2b：握手成功（设备记录 `hs state=done`）、寄存器 / 内存模式往返、`ipc-stall` 超时路径、无客户端通道的早期缓冲回放。
3. + B3 + VRB：状态 0,1,3,7、两个 vq、`/sys/bus/rpmsg/devices` 5 项（4 通道 + `rpmsg_ctrl`）、描述符地址断言；VRB 晚加载一次。
4. + B4：`/dev/literpc_ctrl0`、`literpc0` = 名字服务；ABI 一致性测试（LiteRPC 部分）；反向调用（设备钩子 `call`）；`ns-query-raw` 陷阱输入。
5. + B5：`/dev/lq`、COPRO 队列读、AP 实例、`psl_litequeue/state` 离线 / 上线、旧 fd 生命周期测试；ABI 一致性测试（LiteQueue 部分）；`lq-reply-len 29` 陷阱输入；`pose-producer=on` 时的 `SlamDataQueue` 位姿（结构比较）。
6. 整套：原生运行器跑 difftest 15 步（第 15 步按 §7.2 映射）、静态 copro-cli；debug 内核再跑一遍（KASAN / lockdep / kmemleak / DMA_API_DEBUG 零报告）；打乱模块加载顺序再跑一遍。
7. 故障：`link-down` / `link-up`（按 `device-spec.md` §16 的运行器流程）、sysfs remove/rescan、`suspend`、表错误、重复 0xa55、握手拒绝、LQ 不回复。
8. P3：同一 QEMU + vivian-ep + 场景，(a) 原厂内核 + 原厂模块（参考）、(b) stageb 内核 + 自写驱动、(c) 原厂内核 + 自写驱动；比较 stdout、规范化 strace、规范化设备记录（`tdiff.py --semantic`，先通过 `device-spec.md` §14.3 的验收自测）。

---

## 11. 评审后修订（2026-12-10）

依据：`out/p0-reports/critic-binary-evidence.json`、`critic-completeness.json`、`critic-emulation-feasibility.json`；本修订作者复核了主线 6.12.58 `virtio_ring.c` 的 `virtqueue_set_dma_premapped` / `vring_map_one_sg` 与 `virtio_rpmsg_bus.c` 的 `rpmsg_sg_init`、`out/kernel/base/config`（`AUXILIARY` 0 行）、`logs/critic-completeness-*.log`，并在 `out/modbuild/stock-permitted-imports.txt` 与两份 `Module.symvers` 里核对了 `platform_device_register_full`、`vm_insert_page`、`pcibios_resource_to_bus`、`bus_register_notifier` 两个目标都可用。
- §0 / §1.1 / §9：主线测试内核缺 auxiliary bus（阻塞），要求重建，给出平台子设备回退。
- §0 / §1.4 / §5 第 4 步 / §5.1：**撤销"一律 premapped"**：两个目标默认都不设 premapped；补丁 (b) 改为可选（仅 IOMMU / 真机）；B3 测试断言描述符地址。
- §2：新增驱动间发现规则（登记槽 + -EPROBE_DEFER）、`psl_vivian.liteipc` aux 设备、remove 顺序、自写栈加载顺序。
- §3：iATU base 用 `pcibios_resource_to_bus`；检查 BAR 长度；PM 在 P3 的范围待定。
- §4.1：向量一次性由控制器持有；(4,2) 分流与早期缓冲；寄存器模式接收无客户端也应答；内存模式接收校验 w、加 `dma_rmb` / `dma_mb`、n / esz 只用本地常量；握手对重复请求的处理；不复制原厂不可停止的重试循环。
- §5：peer_domain 的原厂行为改为 -19（不是 panic）；通道创建改为 DRIVER_OK work + 总线通知 + 重试；向量 11 与设备 `a55-gate=vec11` 的配合。
- §6：rpmsg 设备 5 项；sysfs 必需项按库实际读取的文件；ida 在通道移除时释放；测试改为 ABI 一致性测试 + 原生运行器（删去不存在的"pico-copro LiteRPC 测试"）。
- §7.1：`/dev/lq` 状态页与核心对象的生命周期、`vm_insert_page`、wr_idx 校验、必需的 `psl_litequeue/state` debugfs。§7.2：difftest 第 15 步的映射表。
- §8：sysfs 一致性要求改正；比较规则对齐 `device-spec.md` §14.3 N12–N18。§10：新增目录、静态 payload、各阶段测试项。
