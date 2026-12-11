# P0 依赖与行为图：copro_virtio + GKI rpmsg 总线（virtio_rpmsg_bus / rpmsg_ns）

范围：`vendor_dlkm/copro_virtio.ko`（AP 侧 virtio transport，"master"），`system_dlkm/virtio_rpmsg_bus.ko`、`system_dlkm/rpmsg_ns.ko`（原厂 GKI 构建）。
方法：静态分析（llvm-objdump-19 -dr + 重定位标注、readelf、modinfo、pahole/BTF），对照主线 6.12.58 与 ACK `android16-6.12.58_r00` 公开源码，
以及 Vivian 内核镜像（`/fw/vivian/vivian_Image`）里的对端实现做交叉印证。只描述行为，不含反汇编。

引用缩写：CV = copro_virtio.ko，VRB = 原厂 virtio_rpmsg_bus.ko，NS = rpmsg_ns.ko，L = copro_liteipc.ko，P = copro_pcie.ko，PM = copro_pm.ko，
VIV = vivian_Image（地址为镜像内偏移）。`[CV:函数@0xNNNN]` 中的地址是该模块 `.text` 内偏移（函数起始 + 偏移，与 llvm-objdump 输出一致）。
证据：`out/dep/p0-dep-copro_virtio/evidence.log`（由同目录 `evidence.sh` 幂等重建；含模块指令摘录，因此只放在 out/ 下）、`btf.log`。
相关文档：`p0-dep-copro_pcie.md`（BAR/区域/MSI/bevent）、`p0-dep-copro_liteipc.md`（通道、内存环、握手）、`p0-dep-literpc-litequeue.md`（LiteRPC、1024 字节缓冲）。
本文只在这些文档之上补充 copro_virtio 一侧，并逐条确认/更正。

---

## 0. 结论速览

1. 【确认】copro_virtio 是**平台驱动**（compatible `bytedance,copro-virtio`），只读一个 DT 属性 `label`；13 个 swan dtbo 全部只启用 `a55_master_vdev`。`label` 缺失会在第一次 0xa55 到达时空指针崩溃（PANIC_ON_OOPS）。
2. 【确认】握手：上线时 `request_ipc_channel(4, 0, RX)`（L 强制为内存模式）→ 同步读环 2 一次；若不是 0xa55 就注册 **MSI 11**（`a55_rsc_tbl_intr`）等中断。**没有任何轮询或超时**。
3. 【确认】0xa55 处理完毕后 copro_virtio **释放 MSI 11 与 (4,0)**，按资源表重新申请 rx (4, `peer_ipc_tx_chan`) / tx (2, `peer_ipc_rx_chan`)，virtio 注册完毕后在 `master_work` 里把 MSI 11 **重新注册**为 vq 通知中断（`a55_rx_vq_intr`）。
4. 【确认 + 推断】**崩溃窗口**：rsc_tbl_ready 的 work 正在执行时若再来一次 MSI 11，work 会被再次排队，第二次运行时通道指针已清零，`copro_ipc_clear_ack(NULL)` 空指针 → panic。设备模型在 0xa55 被消费后、AP 写出状态字节 ACK 之前**绝不能**再发 MSI 11（§2.4、§2.6）。
5. 【确认】资源表 = region 15（BAR4+0x650_0000，8 KiB，Vivian 0x2_1250_0000）。条目 0x378 字节；条目 0 的首字是条目数；**所有条目共用同一个 pdata，最后一个条目生效**。`chan_cnt > 9` 或 `peer_domain ≥ 7` 触发 UBSAN trap → panic。virtio-notes §4 的布局基本正确，vring 描述的精确字段见 §3.1。
6. 【确认】`get_features` 恒返回 `1<<33` = **VIRTIO_F_ACCESS_PLATFORM**（不是 VERSION_1，**笔记更正**）。因此设备是 legacy virtio：无 FEATURES_OK，状态字节序列 0→1→3→7；`use_dma_api` 为真；rpmsg 头按小端。
7. 【确认】`find_vqs`：2 个 vq（0 = "input" = AP 收，1 = "output" = AP 发），num/align 在 find_vqs 时从表里读；每个 vring 单独 `copro_buffer_alloc(PAGE_ALIGN(vring_size))` 并清零；对每个 vq 先写 `{num, align}` 再写 64 位 ring DMA 地址；`vring_new_virtqueue(weak_barriers=false, context=info.ctx)` + `virtqueue_set_dma_premapped`。
8. 【确认】DRIVER_OK 时先写 `+0x68`（u32 缓冲总长 = num_bufs×buf_size）、`+0x50`（u64 缓冲 DMA 地址），最后写状态字节。vdev 偏移 0x3d8 写 0x400（BTF 名 `buf_size`）。
9. 【确认】通知：AP→Vivian = 在 (2, `peer_ipc_rx_chan`) 发 1 个字 `1 << vq 序号`（非阻塞，-EAGAIN 立即重试至多 500 次，失败只打日志）；Vivian→AP = MSI 11 + 环中的字 1（vq0）/ 2（vq1），处理函数排空环。
10. 【确认】原厂 virtio_rpmsg_bus **不是** ACK r00 源码构建：ACK r00 的 rpmsg/virtio 源码与主线逐字节相同；原厂模块多出可配置缓冲大小（读 `vdev->buf_size`）、`rpmsg_sg_init` 预填 DMA 地址、导出 `__rpmsg_create_channel`、3 条日志文本。模块**已签名**，`__rpmsg_create_channel` 在原厂“允许未签名模块导入”名单里，未签名重建版因导入受保护符号 `rpmsg_ns_register_device` 被拒（实测）。
11. 【确认】缓冲：vring num 0x200 → 512 个 × 1024 字节 = 0x80000，`dma_alloc_coherent(&pci_dev->dev)`；前一半 256 个在 probe 时挂到 vq0，后一半给发送；MTU 1008。
12. 【确认（Vivian 镜像静态数据）】Vivian 给 AP 的表模板：1 个条目、4 个通道、`peer_domain = 4`、`peer_ipc_ep/tx/rx = 0/0/0`、num 0x200、align 0x10 → kick 走 (2,0)/环 1，通知走 (4,0)/环 2 + MSI 11，与 liteipc 文档的推断一致。

---

## 1. 平台驱动 `bytedance,copro-virtio`

### 1.1 模块身份与依赖【确认】（evidence §1、§2、§4 imports）

- modinfo：`depends: copro_pcie,copro_pm,copro_liteipc,virtio_rpmsg_bus`；`alias of:N*T*Cbytedance,copro-virtio`；vermagic 与 Image 同为 `6.12.58-android16-6-maybe-dirty-4k`；**未签名**（vendor_dlkm）。
- 无导出符号。导入：L 的 `request_ipc_channel / release_ipc_channel / copro_ipc_recv_msg / copro_ipc_send_msg_non_block / copro_ipc_clear_ack`；
  P 的 `copro_cons_register/deregister / copro_pci_get_dev / copro_pci_get_pci_dev / copro_pci_get_region / copro_pci_get_stall / copro_pci_msi_request/free / copro_buffer_alloc/free`；
  PM 的 `copro_pm_cons_register/deregister`；VRB 的 `__rpmsg_create_channel`；内核的 `register_virtio_device / unregister_virtio_device / vring_new_virtqueue / vring_del_virtqueue / vring_interrupt / virtqueue_set_dma_premapped / virtqueue_get_vring_size / rpmsg_unregister_device / iommu_get_domain_for_dev` 等。
- 实测：在原厂内核 QEMU 启动里，copro_virtio 只因 `copro_*` / `*ipc*` 符号缺失而失败，`__rpmsg_create_channel` 等已能从已加载的原厂 VRB 解析（evidence §3d，引用 `logs/p0-stock-boot-d-copro-real.log`）。

### 1.2 设备树【确认】

- 驱动只读 `label`（`.rodata.str1.1` 里与 DT 有关的字符串只有 `label`、`a55_master_vdev`、`sh_slave_vdev`），**`type` 不读**（virtio-notes §2 的 `type = <0>` 无作用）。
- 读取时机不在 probe，而在 0xa55 到达后的 `set_rsc_tbl_ready`（[CV:set_rsc_tbl_ready@0xbc0、@0x11fc]）。映射：
  `"a55_master_vdev"` → 资源表 region 15、共享内存 region 16；`"sh_slave_vdev"` → region 17 / 18；**其他任何字符串 → 15 / 16**。
- `label` 缺失：`of_property_read_string` 失败、指针保持 NULL，随后直接 `strcmp(NULL, …)` → 空指针 oops → panic【确认路径 / 推断后果】。
- 13 个 dtbo（`dtbo_064`…`dtbo_076`）同一内容：fragment 目标 `&soc`，3 个节点 `copro,virtio_a55_vdev`（label `a55_master_vdev`，启用）、`copro,virtio_sh_vdev`（`sh_slave_vdev`，disabled）、`copro,virtio_scp_vdev`（`scp_slave_vdev`，disabled）。
- 节点无 `reg`、无中断、无 `memory-region`；平台数据为空时 probe 自己分配 0x68 字节零化 pdata（打印 `platform data is NULL.`）。

### 1.3 probe 序列（[CV:copro_virtio_probe@0x2dc]）【确认】

| # | 动作 | 失败处理 |
|---|---|---|
| 1 | `devm_kzalloc(0x620)` 私有结构 cvdev；序号 = 静态计数器（每 probe 加 1），名字 `cvdev%d`；内嵌 `struct device` 名为 `<pdev 名>#cvdevN`，parent = 平台设备 | -ENOMEM |
| 2 | debugfs `copro_virtio/…`（失败不致命）；`device_register(cvdev->dev)` | put_device，返回错误 |
| 3 | pdata = `pdev->dev.platform_data`，为空则分配 0x68 字节并挂上 | -EINVAL "No platform data" |
| 4 | `copro_cons_register("virtio_pcie_notify-N", {mask 0x43, prio 5, copro_virtio_pcie_notify, pdev})` | 注销设备，返回错误 |
| 5 | `copro_pm_cons_register("virtio_pm_notify-N", {mask 0x9, prio 5, copro_virtio_pm_notify, pdev})` | 注销 4，返回错误 |
| 6 | `copro_pci_get_pci_dev()`：NULL → 打印 `PCIe not ready during probe for virtio domain %u.`，返回 0（等 bevent 1）；非空 → `copro_virtio_set_online(pdev, 1)` | — |

bevent 描述符布局 `{u64 mask; u32 prio; cb; priv}` 与 P 文档 §5 一致。prio 5 → 在 liteipc（prio 1）之后被通知（升序事件）。

### 1.4 事件回调【确认】

| 来源 | 事件 | copro_virtio 行为 | 引用 |
|---|---|---|---|
| copro_bevent（P） | 1 上线 | 若 rsc_tbl 中断已注册或已 ready → 只打日志 `received pcie link up bevent, but rsc_tbl_irq is %d, rsc_tbl_ready is %d`；否则 `set_online(1)` | [CV:copro_virtio_pcie_notify@0x914–0xa00] |
| copro_bevent | 0 下线、6 关机 | 若 rsc_tbl 中断已注册：`cancel_delayed_work_sync` + `copro_pci_msi_free(11)`；`set_rsc_tbl_ready(0)`（完整拆除 virtio，见 1.5）；清 suspended 标志；释放 (4,0) | [CV:…@0x958–0x9b8] |
| copro_bevent | 4/5（stall）| 不订阅（mask 0x43）；stall 只在状态读写时经 `copro_pci_get_stall()` 查询 | — |
| copro_pm_bevent（PM） | 0 挂起 | 置 suspended（cvdev+0x602 = 1）：此后 get_status 返回 0、set_status/reset 拒绝并打日志 | [CV:copro_virtio_pm_notify@0xa94–0xab4] |
| copro_pm_bevent | 3 恢复 | 清 suspended | [CV:…@0xabc] |
| 其他 | — | `UNKNOWN … bevent` 日志，返回 0 | |

挂起/恢复**不**重建 vring、不重发握手、不动 IPC 通道；平台驱动没有 dev_pm_ops（`.data` 里驱动结构只有 probe/remove/name/of_match 四个重定位）。

### 1.5 拆除路径（下线、remove）【确认】

`set_rsc_tbl_ready(pdev, 0)` → `master_vdev_remove`（[CV:@0x2468]）：取消 master_work；若通道已建（cvdev+0x601）：释放 vq MSI（11 或 14）、取消 rx/tx work、销毁工作队列、对资源表里每个通道 `rpmsg_unregister_device`；`unregister_virtio_device`（virtio 核心 → `rpmsg_remove` → reset 写状态字节 0、`del_vqs` 释放 vring；之后核心再写 ACK = 1）；`kfree(vdev)`；清 `shm_info[peer_domain]`。随后释放 rx/tx IPC 通道、释放通道数组、ready 标志清 0。
平台 remove（[CV:copro_virtio_remove@0x5a4]）= 同样的下线处理 + 注销两个 bevent 消费者 + 注销 debugfs 与内嵌设备。
注意：下线时状态字节/vring 字段**不会被清回模板值**——AP 最后写进表的是状态 1（ACK）和旧的 vring/缓冲地址【确认路径；数值按主线 `virtio_dev_remove` 推断】。

### 1.6 私有结构关键偏移（排错用）【确认】

cvdev（0x620）：+0x08 master_work；+0x70 pdata；+0x80 vdev；+0x88 内嵌 device；+0x430 序号；+0x438 rx 通道（vq 通知）；+0x440 tx 通道（kick）；+0x448 rsc_tbl_ready 通道；+0x4b8 rsc_tbl_ready work；+0x520 / +0x588 rx / tx work；+0x5f0 工作队列；+0x5f8 vq MSI 返回值；+0x5fc rsc MSI 返回值；+0x600 ready；+0x601 通道已建；+0x602 suspended。
pdata（0x68）：+0x08 virtio_intf 指针（表内 +0x170）；+0x20/+0x48 shm_phys；+0x28/+0x30 region 16 物理/虚拟地址；+0x38 shm_size；+0x40 peer_domain；+0x50 peer_ipc_tx_chan；+0x54 peer_ipc_rx_chan；+0x58 通道数组；+0x60 chan_cnt。

---

## 2. rsc_tbl_ready 握手（copro_virtio 一侧）

### 2.1 `copro_virtio_set_online(pdev, 1)`（[CV:@0x700]）【确认】

1. 清 suspended；`ch = request_ipc_channel(4, 0, 1 /*MSG_RX*/)`。失败 → 打印 `failed to request rsc_tbl_ready ipc channel.` 返回（之后只有下线再上线才会重试）。L 对域 4 无条件置内存模式（L 文档 4.4）。
2. **同步读一次**：`copro_ipc_recv_msg(ch, &w, 1)`（w 预置 0，返回值不看）。内存模式下就是从环 2 取 1 个元素的首字。
3. w == 0xa55 → 直接 `set_rsc_tbl_ready(pdev, 1)`，之后释放 (4,0)、指针清零（不注册 MSI）。
4. 否则：初始化 delayed work（`rsc_tbl_ready_work`），`copro_pci_msi_request(11, rsc_tbl_ready_irq_handler, "a55_rsc_tbl_intr", pdev)`；返回值（virq，0 = 失败）存 cvdev+0x5fc。失败 → `Failed to request rsc_tbl_ready irq during virtio probe.` 并释放 (4,0)。
   中断名与向量号都是常量，与 label 无关（SH 变体同样用 11 + `a55_rsc_tbl_intr`）。

`set_online(pdev, 0)`：若 rsc MSI 已注册 → `cancel_delayed_work_sync` + `msi_free(11)`；`set_rsc_tbl_ready(0)`；清 suspended；释放 (4,0)。

### 2.2 中断与 work【确认】

- `rsc_tbl_ready_irq_handler`（[CV:@0x1668]）：打印 `RX rsc_tbl ready IRQ`，把通道结构的 +0x20（中断计数）、+0x30（消息计数）各加 1（与 L 的通道结构 ABI 耦合），`queue_delayed_work_on(WORK_CPU_UNBOUND, system_wq, work, 0)`，返回 IRQ_HANDLED。**不读环**。
- `rsc_tbl_ready_work`（[CV:@0x1580]）：若 ready 已为 1 → 打印 `got a repeat rsc_tbl irq, retry virtio init.` 后**照常继续**；读 1 个字 → `copro_ipc_clear_ack(ch)`（内存模式下是空操作）→ 等于 0xa55 则 `set_rsc_tbl_ready(1)`，返回非 0 打印 `Failed to set rsc_tbl ready.`；否则打印 `UNKNOWN recv_data: %u.`。
- 每次 work 只取**一个**元素；多次 MSI 在 work 未运行前会合并成一次。

### 2.3 表“早已有效”时【确认】

copro_virtio 从不主动检查资源表：不读 magic、不轮询、没有定时器；表只在 0xa55 到达后才被读。唯一的“已就绪”捷径是 2.1 第 2 步那次同步读环。
仿真里设备虽然先“启动”，但环 2 的地址要等 liteipc 内存模式握手（AP 上线后由远端发起）完成才知道。0xa55 写入早于 copro_virtio 上线 → 同步读直接消费；晚于 MSI 11 注册 → 走中断路径（L 文档 §7 表第 2、3、7 行）。**走哪条路径取决于时序**，见下面的更正。

〔2026-12-10 P1 infra 更正〕原文“所以 0xa55 一般在 copro_virtio 注册 MSI 11 之后才能送达 → 走中断路径”不成立：
- 从 liteipc 域 4 上线（向量 13 解除屏蔽）到 copro_virtio 注册 MSI 11，实测非 icount、`-smp 2` 为 1.19 s（6.160 → 7.349 s），icount、`-smp 1` 为 0.45 s（1.671 → 2.124 s）【确认】`logs/critic-emu-summary.log` 时间表（critic 的模块顺序）。
- 按规格旧默认时序（解除屏蔽后约 0.61 s 写 0xa55），critic 顺序下非 icount 运行会在 copro_virtio 加载之前写入 → 同步读；icount 运行在注册之后写入 → 中断路径（含 §2.4 的崩溃窗口）【推断：由上述时间与 AP 代码顺序】。
- 换成 `stock/boot/copro-modules.order`（liteipc 第 11 个、copro_virtio 第 13 个加载）间隔反而更短：icount 基线 2.147 → 2.444 s（0.30 s），非 icount `-smp 2` 一次 3.746 → 4.210 s（0.46 s），都早于 0.61 s → 中断路径【确认 时间戳】`logs/p1-infra-p10-summary-skeleton.log`（骨架设备）、`logs/p1-infra-p10-baseline.log`（重建后的模型，时间戳相同）、`logs/p1-infra-p10-noicount.log`（骨架）；这几次运行都没有真正发 0xa55。critic 报告里“该顺序下两种模式都走同步读”的推断因此不成立；间隔随顺序与负载变化，这正是要门控的原因。
- 同步读路径上，向量 11 仍被屏蔽时发出的 MSI 11 由 QEMU 的逐向量 pending 位锁存，在 `master_work` 申请 `a55_rx_vq_intr`（解除屏蔽）时由 QEMU 自己补发，设备模型看不到【确认 QEMU 源码】`logs/critic-emu-qemu-source.log`（`msi_notify` 屏蔽时置 pending、`msi_write_config` 解除屏蔽时回放）。
- 结论：设备模型默认以“向量 11 解除屏蔽”门控 0xa55（`device-spec.md` §8.5，`a55-gate=vec11`），参考运行固定走中断路径；同步读路径用 `a55-gate=hs` 专门覆盖；P3 只比较走同一路径的运行（`p0-feasibility.md` §5 #13）。

### 2.4 重复消息与崩溃窗口【确认路径 / 推断时序】

`set_rsc_tbl_ready(1)` 在解析完表后、申请新通道前，就释放 MSI 11 并把 (4,0) 指针清零（[CV:set_rsc_tbl_ready@0x1328–0x134c]）。由此：
- 0xa55 已被 work 取走、work 尚未执行到 `msi_free(11)` 时再来一次 MSI 11 → 中断处理函数把 work 重新排队（work 正在运行，不算 pending）→ 第一次运行结束（ready = 1 或失败）后 work 再跑一次：`copro_ipc_recv_msg(NULL)` 因通道检查返回错误（[L:copro_ipc_chan_check@0x7dc]），紧接着 `copro_ipc_clear_ack(NULL)` 的第一条指令就解引用（[L:copro_ipc_clear_ack@0xae4]）→ oops → `PANIC_ON_OOPS=y` → panic。
- MSI 11 在 `msi_free` 之后、`master_work` 重新注册之前到达：没有处理函数，按主线 `free_irq`/MSI 屏蔽语义被屏蔽或丢弃【推断】；若设备模型的 MSI 能力支持逐向量屏蔽并锁存 pending，则在 `a55_rx_vq_intr` 注册（解除屏蔽）时补发【推断，QEMU `msi_notify` 语义】。
- MSI 11 在 vq 处理函数注册之后到达、环里是 0xa55：被当作 vq 字，打印 `RX invalid vq index 2645`，无害。
- 没有“重复 0xa55 → 重新初始化”的路径（virtio-notes §3 的说法是错的）：`set_rsc_tbl_ready(1)` 在 ready 已为 1 时直接返回 `rsc_tbl is already ready`。

### 2.5 错误路径（`set_rsc_tbl_ready(1)`，[CV:@0xb14]）【确认】

| 阶段 | 条件 | 结果 | MSI 11 / (4,0) 是否还在 |
|---|---|---|---|
| 解析前 | ready 已为 1 | 打印 already ready，返回 0 | 不变 |
| 取表 | region 15 无映射 | `No resource` → `get_rsc_tbl failed`，-ENOMEM | 在（可再发 0xa55 重试） |
| 打印表 | 条目 0 的 chan_cnt > 9 | `rsc_tbl_dump` 内 UBSAN trap（`brk #0x5512`，`UBSAN_TRAP=y`）→ panic | — |
| 每条目 | chan_cnt < 0（乘法溢出检查） | `Failed to handle cvdev rsc %d` / `handle_copro_rscs failed`，-ENOMEM | 在 |
| 每条目 | chan_cnt > 9（条目 ≥ 1） | UBSAN trap → panic | — |
| 每条目 | region 16（或 18）无映射 | `No share memory resource`，-ENOMEM | 在 |
| 条目数 < 1 | 跳过解析 | 继续往下，pdata 全 0 → tx 域 0 申请失败（下一行） | **已释放** |
| 申请 rx | `request_ipc_channel(4, chan, RX)` 失败 | `failed to request ipc %d rx_intr_chan %d: -19`，-ENODEV | **已释放** → 卡死到下线再上线 |
| 申请 tx | `request_ipc_channel(dom, chan, TX)` 失败 | `… tx_kick_chan …: -19`，释放 rx，-ENODEV | **已释放** |
| virtio | `master_vdev_probe` 失败 | `master_vdev_probe or slave_vdev_probe failed`，-ENOMEM；rx/tx 通道**不释放**（泄漏） | **已释放** |
| 成功 | — | `init completed successfully`，ready = 1，`Set cvdev … to ready state successfully. ret: 0.` | 释放；MSI 11 稍后由 master_work 改作 vq 通知 |

结论：凡是“表内容错误”都在释放 MSI 11 之前报错（可重试），凡是“表字段指向不可用通道/域”都在之后（不可重试），UBSAN 类越界直接 panic。

### 2.6 设备模型的 0xa55 触发方案（建议）【推断：设计】

前提：liteipc 内存模式握手已完成（远端知道 0xc000 环缓冲的 DMA 地址；L 文档 4.3）。环 2 = 缓冲 +0x2000，头部 `r` 在 +0x0c（AP 写）、`w` 在 +0x10（远端写）。

1. **先发布表，再发 0xa55**：写完整个条目（§3.1、(A)），状态字节写 0，vring/缓冲字段清 0（链路重建后 AP 留下的是状态 1 和旧地址）。
2. 向环 2 写入**恰好一个**元素 `{0xa55}`，`w = (w+1) % 254`，然后发一次 MSI 11。
3. 消费判据：环 2 的 `r == w`（AP 的 `copro_ipc_mem_recv` 写回 r）。之后 AP 侧的可见进展：状态字节 0 → 1 → 3、vring 字段、`+0x68/+0x50`、状态 7。
4. 补发规则：若 T（建议 2 s 虚拟时间）内 `r` 未追上 `w`，**只重发 MSI 11，不再写新元素**；work 未运行时多次 MSI 会合并，安全。
5. 静默窗口：从观察到 `r == w` 起，到观察到状态字节变为非 0（`register_virtio_device` 的 ACK，发生在 `msi_free(11)` 之后）为止，**不发任何 MSI 11**（§2.4 的崩溃窗口）。可选的仿真内加固：同时要求 QEMU 看到向量 11 处于屏蔽状态（需要 MSI 能力带逐向量屏蔽）。
6. 之后的 vq 通知（§5.2）：写字到环 2 + MSI 11；若环 2 中有字超过 T 未被消费（vq 处理函数可能还没注册），只重发 MSI 11。
7. 链路下线/上线后（L 会重建环、重新握手），从第 1 步重来；同一链路周期内**不要**写第二个 0xa55。

---

## 3. 资源表解析

### 3.1 布局（AP 视角，偏移相对条目起点；条目 0 位于 region 15 起点）【确认】

依据：[CV:set_rsc_tbl_ready@0xd04–0x12ac]、[CV:rsc_tbl_dump]、[CV:master_virtio_find_vqs]、[CV:master_virtio_set_status]、[CV:master_vdev_probe]；名字取自 VIV 启动时打印的结构体偏移（VIV@0x837c28 起的打印函数：`brpc_vdev_rsc` 0x358 字节，`brpc_virtio_intf` 0x1f0 字节，`vivian_vring_info` 0x20 字节）。

| 偏移 | 宽度 | 名字（Vivian） | AP 访问 | 说明 |
|---|---|---|---|---|
| 0x000 | s32 | cvdev_cnt | 读（只看条目 0） | 条目数；< 1 跳过解析 |
| 0x008 | s32 | chan_num | 读 | ≤ 9 |
| 0x010 | u64 | vdev_shm_phys | 读 → pdata、日志 | 数据路径不用 |
| 0x018 | u64 | shm_size | 读 → pdata、shm_info | 数据路径不用 |
| 0x020 | u32 | peer_domain | 读 | 见 3.4 |
| 0x024 | u32 | ipc_cfg.peer_ipc_ep | 只在 dump 里打印 | AP 不用 |
| 0x028 | u32 | ipc_cfg.peer_ipc_tx_chan | 读 | AP 接收通道号 |
| 0x02c | u32 | ipc_cfg.peer_ipc_rx_chan | 读 | AP 发送（kick）通道号 |
| 0x030 + 0x28·i | 32+4+4 | rpmsg_chans[i] {name, src, dst} | 读并拷贝 | 与 `struct rpmsg_channel_info` 同构（BTF 0x28 字节）；i = 8 时覆盖 0x170–0x197 |
| 0x170 | u8 | virtio_intf.master_status | **读写**（virtio 状态） | AP 拥有 |
| 0x171 | u8 | （Vivian 自己的状态） | 不访问 | VIV 侧轮询它（§7.9） |
| 0x174 | u32 | num | 读（find_vqs、dump） | Vivian 由 DT `vring_num` 写入 |
| 0x178 | u32 | align | 读 | Vivian 由 DT `align` 写入 |
| 0x180 | u64 | vring[0].dma | **写** | vq0 ring 的 DMA 地址（peer_domain ≠ 0） |
| 0x188 / 0x190 | u64 | vring[0].da / .va | 不写（.va 仅 peer_domain 0 路径写 CPU 地址） | |
| 0x198 / 0x19c | u32 / u32 | vring[0].num / .align | **写** | 同一条 8 字节 store 写出 |
| 0x1a0 / 0x1b8 / 0x1bc | u64 / u32 / u32 | vring[1].dma / .num / .align | **写** | vq1 |
| 0x1c0 | u64 | bufs_dma_addr | **写**（DRIVER_OK 时） | rpmsg 缓冲 DMA 地址 |
| 0x1c8 / 0x1d0 | u64 | bufs_da / bufs_va | 不访问 | Vivian 内部 |
| 0x1d8 | u32 | bufs_len | **写**（DRIVER_OK 时） | num_bufs × buf_size = 0x80000 |
| 0x1e0 / 0x1e8 | u64 | master_brpc_shm_dma_addr / size | 不访问 | |
| 0x1f0 | u64 | slave_brpc_shm_dma_addr | 读（日志、`shm_info`） | Vivian 写 |
| 0x200 起 | | slave_virtio_inited(+0x90)、kick 位图(+0x9c)、work/mutex(+0xa0…+0xe0) | 仅 peer_domain == 0 的“本地”路径读写 | A55 不走（3.4） |

步长：AP 按 0x378 前进；VIV 的 `brpc_vdev_rsc` 从 AP 条目 +0x8 开始、长 0x358，即 VIV 的条目步长是 0x360。**两侧步长不同**，多于 1 个条目时第 2 个条目对不上【确认数值 / 推断后果】；Vivian 模板与本板都只有 1 个条目。

### 3.2 校验与极限【确认】

- 只做了两类检查：`chan_cnt × 0x28` 乘法溢出（负数会命中）→ 错误返回；数组越界由编译器插桩 → UBSAN trap（chan_cnt > 9 在 `rsc_tbl_dump` 与拷贝循环里，peer_domain ≥ 7 在 `master_vdev_probe` 的 `shm_info[]` 下标）。没有 magic、版本、长度、对齐检查。
- 条目数没有上限：循环按 `cnt × 0x378` 走，`cnt ≥ 10` 会读出 8 KiB 之外（仍在已映射的 BAR4 里）的垃圾 chan_cnt，大概率 trap【推断】。`rsc_tbl_dump` 会把条目 0 打印 cnt 次。
- `chan_cnt == 0`：`kmalloc(0)` 返回 ZERO_SIZE_PTR（非空），不建任何通道。
- 通道名用 `snprintf("%s")` 拷进 32 字节（截断到 31 字节）；源串若无 NUL 会继续读到 src/dst 中的 0 字节为止，无害。
- num/align 不在解析时读，而在 `find_vqs` 时读（3.1 表中 0x174/0x178），中间远端改动会被采纳。驱动不检查 num 是否为 2 的幂或 align 是否合法；vring 下标用 `& (num−1)`，非 2 的幂会坏【推断，主线 virtio_ring】。

### 3.3 条目选择【确认】

每个条目都写进**同一个** pdata（不是按条目分开），通道数组也是每条目新分配并覆盖指针（前一个泄漏）→ **最后一个条目生效**。条目号不参与选择 region，region 只由 `label` 决定。仿真表应只放 1 个条目。

### 3.4 peer_* 字段的用法【确认】（[CV:set_rsc_tbl_ready@0x137c–0x1478]、[CV:master_work@0x2944–0x298c]、[CV:master_vdev_probe@0x2228]）

| 字段 | 用途 |
|---|---|
| peer_domain | ① tx 域 = `{1→3, 2→1, 3→0, 4→2}[peer_domain]`（`.rodata.cst16` = 3,1,0,2），其他值 → 0；② rx 通道号修正：1 → `peer_ipc_tx_chan + 1`，4 → `peer_ipc_tx_chan`，其他 → 0；③ vq MSI：4 → MSI 11 `a55_rx_vq_intr`，1 → MSI 14 `sh_rx_vq_intr`，其他 → 不注册；④ 0 = 同 SoC 本地路径（不发 IPC，改写表内 mutex/work 指针），**仿真必须用 4**；≥ 7 → panic |
| peer_ipc_ep | 不用 |
| peer_ipc_tx_chan | AP 接收通道：`request_ipc_channel(4, chan, RX)`。必须为 0：vq 通知中断写死在 MSI 11（= 11 + 通道号的通道 0），且域 4 只有通道 0–2 有内存环（L 4.4） |
| peer_ipc_rx_chan | AP 发送通道：`request_ipc_channel(tx 域, chan, TX)`，A55 即 (2, chan)。只能 0–2；2 是通用 lite_ipc 通道，会与 LiteQueue/心跳等争用；Vivian 模板为 0 → 环 1 |

---

## 4. virtio config ops

### 4.1 ops 表（`.rodata+0x470`，主线 6.12 槽位顺序）【确认】（evidence §4 config_ops）

get / set = 空函数（不支持配置空间）；generation = NULL；get_status、set_status、reset、find_vqs、del_vqs = 见下；synchronize_cbs = NULL；get_features = 常量；finalize_features = 返回 0；其余 NULL。vdev：`id = {device 7 (VIRTIO_ID_RPMSG), vendor 0}`，`dev.parent = copro_pci_get_dev()`（= `&pci_dev->dev`），release 为空释放函数。

### 4.2 features【确认】

- `get_features` 返回 `0x2_0000_0000` = bit 33 = **VIRTIO_F_ACCESS_PLATFORM**（[CV:master_virtio_get_features@0x2f00]；ACK `virtio_config.h`：VERSION_1 = 32，ACCESS_PLATFORM = 33）。
- virtio 核心（ACK = 主线）：rpmsg 驱动特性表只有 F_NS（bit 0），与设备特性相与为 0；bit 28–41 的 transport 位原样保留 → `dev->features = 1<<33`。
- 后果：① 无 VERSION_1 → legacy：`virtio_features_ok` 直接返回 0，**不写 FEATURES_OK**；字节序按 legacy 小端；② 有 ACCESS_PLATFORM → `vring_use_dma_api()` 为真；③ 无 F_NS → 不发名字公告、不注册 rpmsg_ns 设备；④ 无 EVENT_IDX（bit 29）、无 INDIRECT_DESC（bit 28）。

### 4.3 状态字节【确认】

- 位置：表 +0x170，单字节读写（`ldrb/strb`）。
- `get_status`：suspended 或 stall → 打日志并**返回 0**；否则读字节。
- `set_status`：suspended → 拒绝；stall → 拒绝；`status == 0xff` → `PCIe died, not setting.` 拒绝；含 DRIVER_OK 且 `vdev->priv`（VRB 的 virtproc_info）非空 → 先写 +0x68、+0x50（4.6），再写字节。
- `reset`：同样的 suspended/stall 门控，写 0。没有等待设备确认 reset 完成。
- 正常 bring-up 序列（AP 写出的值）：0（register 时 reset）→ 1（ACK）→ 3（DRIVER）→ 7（DRIVER_OK，由 VRB probe 的 `virtio_device_ready` 写）。拆除：0（rpmsg_remove 的 reset）→ 1（核心 ACK）。【确认代码 / 序列按 ACK `virtio.c` 推出】
- 设备必须把它当普通存储：读回必须等于上次写入。若设备自己把 bit 2 置上，VRB probe 在 `virtio_device_ready` 前的检查会 BUG（[VRB:rpmsg_probe@0x2d4] 的 BUG 分支）→ panic。

### 4.4 find_vqs（[CV:master_virtio_find_vqs@0x2bc0]）【确认】

- VRB 调用 `find_vqs(vdev, 2, vqs, vqs_info, NULL)`；`vqs_info[0] = {"input", rpmsg_recv_done, ctx 0}`，`[1] = {"output", rpmsg_xmit_done, ctx 0}`（evidence §5）。名字为 NULL 的项跳过且不占序号；序号 ≥ 3 → UBSAN trap。
- 每个 vq：从表读 num（+0x174）、align（+0x178）；`size = PAGE_ALIGN(vring_size(num, align))`（含 avail/used event 字段的标准公式）；num 0x200、align 0x10 → vring_size 0x3416，分配 0x4000（desc @0、avail @0x2000、used @0x2410）。
- `copro_buffer_alloc("virtio-vring", size, GFP_KERNEL)`：**每个 vring 单独一块**，在 PCI 设备上 `dma_alloc_attrs`（P 文档 §4）；copro_virtio 再 `memset(0)`。
- 写表（peer_domain ≠ 0）：先一条 8 字节 store 写 `vring[i].num`、`.align`（+0x198/+0x19c 或 +0x1b8/+0x1bc），再写 64 位 `vring[i].dma` = `sgt->sgl[0].dma_address`（+0x180 或 +0x1a0）。peer_domain == 0 时改写 CPU 虚拟地址到 `.va`。
- `vring_new_virtqueue(index, num, align, vdev, weak_barriers = false, context = info.ctx, pages = ring CPU 地址, notify = master_virtio_notify, callback = info.callback, name)`。6.12 的该接口没有 may_reduce_num：ring 大小完全由表决定。ring 的 DMA 设备 = `vdev->dev.parent`（主线 `vring_new_virtqueue`）。
- `vq->priv` = copro_buffer 描述符；`virtqueue_set_dma_premapped(vq)`（返回值不看；刚建好的 vq 满足 `num_free == num`，成功）。premapped 后描述符地址直接取 `sg_dma_address(sg)`（主线 `vring_map_one_sg`），由原厂 VRB 的 `rpmsg_sg_init` 预先填好（§6.2）。
- 失败：`copro_buffer_alloc failed` 或 `vring_new_virtqueue %s failed` → 删除已建 vq、释放 ring，返回 -EINVAL。

### 4.5 del_vqs【确认】

遍历 `vdev->vqs`：`copro_buffer_free(vq->priv)`、删除 debugfs、`vring_del_virtqueue`。不清表里的 vring 字段。

### 4.6 DRIVER_OK 时的写入（[CV:master_virtio_set_status@0x2b1c–0x2b48]）【确认】

读 `vrp->num_bufs`（+0x28）、`vrp->buf_size`（+0x2c）、`vrp->bufs_dma`（+0x38）（BTF 确认 virtproc_info 布局与主线相同），按顺序写：
`+0x68`（表绝对 0x1d8）u32 = num_bufs × buf_size → `+0x50`（0x1c0）u64 = bufs_dma → `+0x00`（0x170）u8 = 状态。virtio-notes §4/§5 的偏移与宽度正确。

### 4.7 缓冲大小覆盖【确认】

`master_vdev_probe` 分配 0x3e0 字节 vdev 后写 `vdev+0x3d8 = 0x400`（[CV:@0x232c–0x2338]）。原厂 BTF：`struct virtio_device` 大小 992，最后一个成员 `int buf_size` @984（0x3d8）；ACK r00 源码里没有该成员（evidence §3、§3b）。VRB probe：`buf_size = vdev->buf_size ? vdev->buf_size : 512`，并以 `dev_err` 级别打印 `buf size: %d`（[VRB:rpmsg_probe@0x16c–0x188]）。

---

## 5. 通知路径

### 5.1 AP → Vivian（kick）（[CV:master_virtio_notify@0x2f18]）【确认】

- 消息：1 个字 = `1 << vq->index`（vq0 → 1，vq1 → 2），经 `copro_ipc_send_msg_non_block(tx 通道, &w, 1)`。A55：通道 (2, `peer_ipc_rx_chan`)，内存模式 → 写入环 1（缓冲 +0x0000，当通道为 0），门铃 = A55_PLC1 该通道 SEND 寄存器（BAR2+0x1000+chan·0x40+0x20）先写 0、更新环后写 1（L 文档 4.2）。
- 忙处理：返回 -EAGAIN（环满）时**不睡眠**立即重试，共至多 500 次；仍失败打印 `notify virtqueue:%s timeout!`；其他错误静默丢弃。**总是返回 true**（vq 不会被标记 broken）。
- 触发点（VRB）：probe 末尾 kick vq0（挂好 256 个接收缓冲后）；每次发送后 kick vq1；`rpmsg_recv_done` 回收了缓冲后 kick vq0。是否真正 notify 由 `virtqueue_kick_prepare` 决定：无 EVENT_IDX → 看设备写的 `used->flags & VRING_USED_F_NO_NOTIFY`【推断，主线 split ring】。

### 5.2 Vivian → AP【确认】

- 中断：MSI 11，处理函数 `copro_virtio_master_pcie_irq_handler`（[CV:@0x31ec]，dev_id = virtproc_info），在 `master_work` 末尾注册。
- 处理：循环 `copro_ipc_recv_msg(rx 通道, &w, 1)`，返回 < 0 即退出；每条 `clear_ack`（内存模式空操作）、消息计数 +1；`w == 1` → 把 `master_rx_work` 排到私有工作队列（`copro_virtio_d%u`，WQ_UNBOUND|WQ_HIGHPRI），work 调 `vring_interrupt(vrp->rvq)`（vq0）；`w == 2` → `master_tx_work` → `vring_interrupt(vrp->svq)`（vq1）；其他 → `RX invalid vq index %u`。内存模式下排空环才退出；寄存器模式只处理一条。退出时中断计数 +1，返回 IRQ_HANDLED。
- 应答：没有任何 ACK 写回（内存模式下 `clear_ack` 什么也不做）；“已消费”只体现为环 2 的 `r` 前进。
- 抑制：AP 对 vq1 调了 `virtqueue_disable_cb` → vq1 的 `avail->flags = 1`（NO_INTERRUPT），只在发送方等缓冲时才打开；vq0 回调常开。远端可以忽略这些提示照样通知（多余通知只导致一次空的 `vring_interrupt`）【推断，主线语义】。

---

## 6. 通道创建与 GKI rpmsg 总线

### 6.1 `__rpmsg_create_channel` 的调用【确认】

- 时机：`set_rsc_tbl_ready` → `master_vdev_probe` → `register_virtio_device`（同步触发 VRB `rpmsg_probe`：find_vqs、分配/挂缓冲、DRIVER_OK、首个 kick）→ 返回后 `queue_delayed_work(system_wq, master_work, 0)`。
- `master_work`（[CV:@0x26c0]）：最多 5000 次检查状态字节 bit 2（每次间隔 1–1.1 ms；suspended/stall 时打印并继续等），超时打印 `wait for copro vdev ready timeout.` 后**直接返回**（不建通道、不注册 vq MSI）。正常情况下 VRB 已同步写过 DRIVER_OK，第一次就通过。
- 然后按表里的顺序对每个通道调用 `__rpmsg_create_channel(vrp, &chans[i])`（参数就是 `{name[32], src, dst}`）；失败（同名同地址已存在等）只打印 `Failed to create %s` 并继续。
- 之后才：分配工作队列、初始化 rx/tx work、注册 MSI 11（`a55_rx_vq_intr`）、对 rx 通道 `clear_ack`、置“通道已建”、打印 `registered %s (type 7), timeout_cnt %d`。
- 原厂 `__rpmsg_create_channel` 与主线 static 版本逻辑相同：查重（`channel %s:%x:%x already exist`）、`announce = (src != RPMSG_ADDR_ANY)`、`little_endian = 1`（legacy 小端常量折叠）、名字 strscpy、`rpmsg_register_device`（[VRB:__rpmsg_create_channel]）。通道注册即触发同名 rpmsg 驱动 probe；不发任何线上消息（无 F_NS）。
- virtio_rpmsg_bus 未加载时：DRIVER_OK 永远不来 → 5 s 后放弃，之后即使加载 VRB 也不会补建通道【推断】（modules.dep 保证它先加载）。

### 6.2 原厂 VRB vs 主线 6.12.58 vs ACK r00【确认】（evidence §2、§3、§3b、§3c、§5）

| 项 | 主线 6.12.58 | ACK android16-6.12.58_r00 | 原厂 VRB（system_dlkm） |
|---|---|---|---|
| `virtio_rpmsg_bus.c` / `rpmsg_ns.c` / `rpmsg_core.c` / `virtio.c` | — | 与主线**逐字节相同**（gitiles 取回件与本地已验证 tarball 一致） | 行为不同（下列各行） |
| `virtio_ring.c` / `virtio.h` | — | 只多一个导出 `virtqueue_disable_dma_api_for_buffers`（copro_virtio 不用） | — |
| `struct virtio_device` | 无 buf_size | 无 buf_size | 多 `int buf_size` @0x3d8，sizeof 0x3e0（BTF） |
| buf_size | 固定 512 | 固定 512 | `vdev->buf_size` 非 0 用它，否则 512；打印 `buf size: %d` |
| `rpmsg_sg_init` | `(sg, va, len)`，不设 DMA 地址 | 同主线 | 多一个 vrp 参数，并设 `sg_dma_address = bufs_dma + (va − rbufs)`（收、发两条路径都用）|
| `__rpmsg_create_channel` | static | static | 导出（CRC 0xc42bbc63），且在原厂“未签名模块可导入”名单里 |
| 日志文本 | — | — | `msg received with no recipient. dst:%d`、`timeout or interrupted waiting for a tx buffer, err %d` |
| num_bufs、MAX_RPMSG_NUM_BUFS、RPMSG_RESERVED_ADDRESSES、15 s 发送等待、端点 ops 表 | — | 同主线 | 同主线（512；1024；3750 jiffies @HZ=250；ops 槽位一致） |

结论：原厂 VRB 来自厂商**自己修改过的内核树**（vermagic 带 `-maybe-dirty`，不是 Google 发布的 GKI），与 Image 同批构建；`buf_size` 覆盖与 `__rpmsg_create_channel` 导出都不是 ACK 的改动。
签名：VRB 与 NS 都附有模块签名，system_dlkm 全部模块只有一个签名密钥；copro_virtio 无签名（evidence §3c）。在原厂内核上，未签名重建的 virtio_rpmsg_bus 因导入受保护符号 `rpmsg_ns_register_device` 被拒（`Protected symbol … (err -13)`，`logs/p0-stock-boot-06-modsig.log`）。

### 6.3 缓冲、DMA 设备与总线地址【确认 / 推断如注】

- vring num 0x200 ≥ 256 → num_bufs = 512；buf_size = 1024；总 0x80000；`dma_alloc_coherent(vdev->dev.parent = &pci_dev->dev, …)` 一整块。前一半（256 个）= 接收（probe 时全部挂到 vq0，desc `{addr = bufs_dma + i·0x400, len 0x400, flags WRITE}`），后一半 = 发送（前 256 次发送依次用新缓冲，之后回收 vq1 的 used）。
- 远端看到的地址都是 **PCI 设备的 DMA 地址**：缓冲基址写在表 +0x1c0，描述符地址 = 基址 + 偏移；vring 地址是各自 `copro_buffer_alloc` 的 DMA 地址。真机经 SMMU 是 IOVA（P 文档：0xb000_0000–0xefff_ffff）；QEMU virt 无 IOMMU 走 dma-direct = guest 物理地址，受 32 位 DMA 掩码约束 < 4 GiB【推断，同 P 文档 §4】。
- MTU = 1024 − 16 = 1008；发送超长 → -EMSGSIZE；`dst == RPMSG_ADDR_ANY` → -EINVAL。

### 6.4 名字服务、rpmsg_ns、rpmsg_ctrl【确认】

- F_NS 未协商：VRB 不调用 `rpmsg_ns_register_device`，地址 53 上没有 NS 端点；`announce_create/destroy` 因特性检查直接返回。NS 模块只是 VRB 的加载依赖。
- VRB probe 照主线注册一个名为 `rpmsg_ctrl` 的 rpmsg 设备；原厂配置没有 `RPMSG_CTRL`，无驱动绑定，无副作用。
- LiteRPC 自己的名字服务在 AP 地址 0（内核 `svr-FIXED_ADDR_0`），与 rpmsg NS 无关（literpc 文档 §3）。

---

## 7. 远端（Vivian）算法：AP 侧所隐含的要求

### 7.1 何时可以动 vring【确认 AP 侧 / VIV 印证】

只有在状态字节（0x170）出现 DRIVER_OK（bit 2）之后：此前 vring 地址、缓冲地址都可能还没写（vring 在 3 → 7 之间写入，缓冲地址紧挨着 7 写入）。VIV 的从端 worker 发出 0xa55 后正是以约 1 ms 间隔轮询该字节的 bit 2、无超时（VIV@0x5047c0–0x5047d4）。

### 7.2 地址来源【确认】

vq0 ring = 表 0x180（u64），vq1 ring = 0x1a0；ring 布局由表里的 num/align 按标准 split ring 计算；缓冲区基址 0x1c0、总长 0x1d8；每个缓冲 1024 字节（总长 / 512）。仿真设备直接把描述符地址当作 PCI DMA 地址读写即可；VIV 的实现是用 `va = bufs_va + (desc.addr − bufs_dma)` 换算（VIV@0x513a74–0x513a88），因此**描述符地址必须落在 [bufs_dma, bufs_dma + len) 内**（原厂 premapped 方案保证这一点）。

### 7.3 哪个 vq 是哪个【确认】

| ring | AP 名 | AP 角色 | 远端角色 | 通知字 |
|---|---|---|---|---|
| 0 | input（rvq） | AP 收：AP 往 avail 放空缓冲（WRITE） | 远端从 avail 取缓冲、写入消息、放进 used | AP→远端 1 = “vq0 有新空缓冲”；远端→AP 1 = “vq0 有 used” |
| 1 | output（svq） | AP 发：AP 往 avail 放已填好的消息 | 远端从 avail 取消息、处理后放进 used | AP→远端 2 = “vq1 有新消息”；远端→AP 2 = “vq1 有 used（发送完成）” |

VIV 侧对应：从端角色交换 rvq/svq（VIV@0x6f1c10–0x6f1c28），收到字 1 → 处理其 svq（ring 0），字 2 → rvq（ring 1）（VIV@0x50456c–0x5045d0）；发通知用 `1 << ring 序号`（VIV@0x504ef4–0x504f00）。

### 7.4 消费 AP→Vivian 消息（ring 1）【确认 AP 侧要求】

读 ring 1 `avail->idx`，按 `last_avail % num` 取 head，读描述符（单个描述符，NEXT 标志清零；`next` 字段里是空闲链残值，必须忽略），从 `desc.addr` 读 `desc.len` 字节（= 16 + 负载）。处理后在 ring 1 的 used 里写 `{id = head, len}`（AP 不看发送侧的 used.len），`used->idx++`；然后按需通知字 2。AP 只有在发送缓冲耗尽（256 个都发出且未回收）时才真的依赖这条通知，阻塞发送最多等 15 s 后 -ERESTARTSYS。

### 7.5 投递 Vivian→AP 消息（ring 0）【确认 AP 侧要求】

从 ring 0 avail 取一个 AP 预挂的缓冲，写 `rpmsg_hdr + 负载`，used 写 `{id = head, len}`，`used->idx++`，然后往环 2 写字 1 并发 MSI 11。AP 的检查：`used.len ≤ buf_size(1024)` 且 `hdr.len ≤ used.len − 16`，否则 `inbound msg too big` 且该缓冲**不再回收**、本批剩余 used 也不处理（主线 `rpmsg_recv_done` 遇错即停）【推断：原厂与主线同逻辑】。VIV 投递时 used.len 填的是 buf_size（1024）（VIV@0x6f16fc–0x6f1708），两种写法 AP 都接受。目的地址无端点 → `msg received with no recipient. dst:%d`，缓冲照常回收。AP 每处理完一批就把缓冲重新挂回 ring 0 并 kick（字 1）。

### 7.6 何时通知【确认 + 推断】

AP 不协商 EVENT_IDX，所以远端每次放了 used 就可以通知；AP 的 `avail->flags` NO_INTERRUPT 只是提示。远端若想减少 AP kick，可在自己负责的 `used->flags` 置 NO_NOTIFY（VIV 不这样做：其 kick_prepare 恒为真）。

### 7.7 `struct rpmsg_hdr`【确认】（BTF；[VRB:rpmsg_send_offchannel_raw]）

小端，16 字节：`u32 src @0, u32 dst @4, u32 reserved @8 (AP 写 0), u16 len @0xc, u16 flags @0xe (AP 写 0), u8 data[] @0x10`。

### 7.8 rpmsg 地址【确认 / 推断如注】

- 表里的通道（AP 视角 src = AP 本端，dst = 远端）。VIV 镜像中给 AP 的静态模板：`rpmsg-tty-channel 0x401→0x402`、`brpc_server 0x403→0x404`、`brpc_client 0x405→0x406`、`rpmsg_chrdev:A55 0x407→0x408`（evidence §7）。
  Vivian DT（Vivian 视角）交换 src/dst 后得到的是 `0x401→0x402`、`0x405→0x406`、`0x403→0x404`、`0x408→0x407`——后三项与模板不一致；模板的配对（AP 的 server ↔ Vivian 的 client）是自洽的。真机运行时 AP 拿到哪一套未证实（见“未解决”）。
- AP 侧这些通道地址目前**没有监听者**：绑定 `rpmsg_chrdev:A55` 的 copro_literpc 没有 `.callback`，其他三个名字在 AP 上无驱动（literpc 文档 §1）。所以通道地址只影响 rpmsg 设备命名，不影响 LiteRPC。
- LiteRPC：AP 地址 0 = 内核名字服务；AP 用户端点从 0x400..0x7ff 自分配；VRB 自己的动态地址从 1024（0x400）起 `idr_alloc`（[VRB:virtio_rpmsg_create_ept]），两者可能撞号（literpc 文档 §2）。远端发往 AP 的报文 dst 应是这些地址之一。

### 7.9 VIV 镜像里的从端流程（印证，非规格）【确认（镜像）】

parse_dt：peer = 5（AP）→ 表在 0x2_1250_0000（8 KiB），把 DT `vring_num`、`align` 直接写进表 0x174/0x178，`vring_buf_sz` 存私有数据（VIV@0x502c48–0x502d24）；从端 probe 写 `slave_brpc_shm_dma_addr`（表 0x1f0/0x1f8）（VIV@0x505334–0x50534c）；worker：发 0xa55 → 轮询 0x170 bit 2 → 注册自己的 vdev → 轮询自己的状态（0x171）→ 建通道 → 注册 IPC 通知回调（VIV@0x504780–0x504880）；find_vqs 读 0x1c0/0x1d8 与每个 vring 的 num/align/dma（VIV@0x504a48–0x504b78）。

---

## 8. AP bring-up 写出/发送的有序清单（stock 与 clean-room transcript 对比基准）

前提：P、L 在线，liteipc 握手成功（L 文档 §7 第 1–5 行）；表已由设备发布；peer_domain 4、tx/rx chan 0。“表+X”= region 15 内偏移；“环 k”= liteipc 0xc000 缓冲中的环；“AP 内存”= 远端经 DMA 可见的 AP 内存。

| # | 时机 | 写/发 | 位置 | 宽度 | 值 |
|---|---|---|---|---|---|
| 1 | set_online | — | `request_ipc_channel(4,0,RX)`、同步读环 2 | — | 只读（环空时无写） |
| 2 | 0xa55 到达后 work | 写 | 环 2 头 +0x0c（r） | u32 | r+1 |
| 3 | 同上 | — | `clear_ack` | — | 内存模式无写（寄存器模式会写 BAR0+0x8020 = 2） |
| 4 | 解析 | 读 | 表 0x000–0x1d8 区（条目 0 全部字段、通道名逐字节） | — | 只读 |
| 5 | register_virtio_device | 写 | 表+0x170 | u8 | 0（reset） |
| 6 | | 写 | 表+0x170 | u8 | 1（ACK；先读后写，下同） |
| 7 | virtio_dev_probe | 写 | 表+0x170 | u8 | 3（DRIVER） |
| 8 | find_vqs vq0 | 写 | AP 内存 ring0（0x4000） | — | 全 0 |
| 9 | | 写 | 表+0x198 / +0x19c | 2×u32（一条 8 字节 store） | num 0x200 / align 0x10（读自 0x174/0x178） |
| 10 | | 写 | 表+0x180 | u64 | ring0 DMA 地址 |
| 11 | find_vqs vq1 | 写 | AP 内存 ring1 | — | 全 0 |
| 12 | | 写 | 表+0x1b8 / +0x1bc | 2×u32 | num / align |
| 13 | | 写 | 表+0x1a0 | u64 | ring1 DMA 地址 |
| 14 | rpmsg_probe | 写 | AP 内存 rpmsg 缓冲 | — | dma_alloc_coherent 清零（0x80000） |
| 15 | 挂接收缓冲 ×256 | 写 | ring0 desc[i] = {bufs_dma + i·0x400, 0x400, WRITE, next = 空闲链残值}；avail.ring[i] = i；avail.idx 每次 +1（最终 256） | — | i = 0…255 |
| 16 | disable_cb(vq1) | 写 | ring1 avail.flags | u16 | 1 |
| 17 | virtio_device_ready | 写 | 表+0x1d8 | u32 | 0x80000 |
| 18 | | 写 | 表+0x1c0 | u64 | bufs_dma |
| 19 | | 写 | 表+0x170 | u8 | 7（DRIVER_OK） |
| 20 | 首个 kick | 写 | A55_PLC1 通道 0 SEND（BAR2+0x1020） | u32 | 0 |
| 21 | | 写 | 环 1 槽 w 的前 4 字节；随后环 1 头 +0x10（w） | u32；u32 | 0x00000001；w+1 |
| 22 | | 写 | BAR2+0x1020 | u32 | 1（门铃） |
| 23 | master_work | 读 | 表+0x170 | u8 | 检查 bit 2 |
| 24 | | — | 按表顺序 `__rpmsg_create_channel` ×chan_cnt | — | 无线上流量 |
| 25 | | — | 注册 MSI 11、`clear_ack(4,0)` | — | 内存模式无写 |

稳态：AP 发送 = ring1 desc[k]（`{bufs_dma + 0x40000 + k·0x400, 16+len, 0}`）+ 缓冲内容（rpmsg_hdr+负载）+ avail.ring/idx，然后 #20–22（字 2）；AP 收完一批 = ring0 avail.ring/idx 追加回收的 head，然后 #20–22（字 1）；每处理一条环 2 消息写一次环 2 的 r。
拆除（下线）：表+0x170 = 0（若未 suspended/stall），然后 = 1；不清 vring/缓冲字段。

---

## (A) 设备模型必须满足的条件

1. PCIe EP 满足 P 文档 (A)（32 个 MSI、BAR0/2/4、BAR4 128 MiB）。建议 MSI 能力带逐向量屏蔽，使 free/request_irq 之间触发的 MSI 被锁存（§2.4）。
2. region 15（BAR4+0x650_0000，8 KiB）是**可读写、读回即写入**的存储，支持 1/4/8 字节的对齐访问（AP 只用对齐的 `ldrb/strb`、32/64 位 load/store 和成对 32 位 store）。region 16（BAR4+0x650_2000）必须在 BAR 内（AP 只取映射，不访问）。为了 transcript，建议用 MMIO 回调 + 后备缓冲并记录每次写（偏移、宽度、值）。
3. 表内容（推荐 = VIV 模板）：`cvdev_cnt = 1`；`chan_num = 4`（≤ 8，不要用 9）；`shm_phys = 0x2_1250_2000`、`shm_size = 0xffe000`（AP 只打印）；`peer_domain = 4`；`peer_ipc_ep = 0`；`peer_ipc_tx_chan = 0`；`peer_ipc_rx_chan = 0`；通道 `{name ≤ 31 字节 + NUL, src, dst}`，其中必须有 `rpmsg_chrdev:A55`（literpc 需要）；`status = 0`；`num = 0x200`（2 的幂）；`align = 0x10`（2 的幂、≥ 4）；其余全 0。
4. 永不写状态字节 0x170（AP 拥有）；可以用 0x171 作自己的状态。重发布表时把 0x170 与 vring/缓冲字段清零。
5. 按 §2.6 发送 0xa55：握手完成后写入环 2 一个元素 + MSI 11；只在未被消费时重发 MSI；消费到 ACK 出现之间静默。
6. 在看到 0x170 bit 2 之前不碰 vring；之后按 §7 操作 ring0/ring1，地址一律当作 PCI DMA 地址（`pci_dma_read/write`）。
7. 消费环 1（AP kick）：读元素首字（只有前 4 字节有效），推进环 1 的 r（写 AP 内存 +0x0c）；必须及时消费（AP 满了只重试 500 次就丢 kick）。字 1/2 分别表示 ring0/ring1 有新 avail。
8. 通知 AP：往环 2 写字 1（ring0 有 used）或 2（ring1 有 used），推进 w，发 MSI 11；used.len 取 `16 + hdr.len` 或 1024，必须 ≤ 1024 且 ≥ 16 + hdr.len。
9. rpmsg_hdr 小端；投递的 dst 必须是 AP 上存在的端点（LiteRPC：0 或 0x400..0x7ff 中已打开者），否则 AP 丢弃。
10. 处理链路下线/上线：上线后 L 重建环并重新握手，设备从 §2.6 第 1 步重来；旧 vring/缓冲地址作废（AP 已释放）。

## (B) 桩 / 环境需求

1. 原厂路径：P、L、PM、bd_event 原厂模块（P 需 msm_pcie 与 ipc_logging 桩，见 P 文档 (B)）或提供**同名同 CRC**导出且结构体布局兼容的替身：copro_virtio 直接读 L 通道结构 +0x20/+0x30/+0xd0、copro_buffer 描述符 +0x28（sgt）/+0x30（va）、region 结构 `{virt, phys, u32 size}`。
2. 原厂签名的 `virtio_rpmsg_bus.ko` 与 `rpmsg_ns.ko` 先于 copro_virtio 加载（modules.dep 已保证）；不能用未签名重建版替代（实测被拒）。
3. DT：`&soc`（simple-bus）下一个节点 `compatible = "bytedance,copro-virtio"; label = "a55_master_vdev";`，无需其他属性。**不要**省略 label（否则 panic）。
4. 内核配置事实：`UBSAN_TRAP=y`、`FORTIFY_SOURCE=y`、`PANIC_ON_OOPS=y`（表错误 = panic），`HZ=250`，`DEBUG_INFO_BTF=y`，`VIRTIO=y`、`RPMSG=y`、`RPMSG_CHAR=y`、`RPMSG_VIRTIO=m`、`RPMSG_NS=m`、无 `RPMSG_CTRL`。
5. 32 位 DMA 掩码下 512 KiB 连续一致性内存 + 2×16 KiB ring + 48 KiB liteipc 环：`-m 2G` 的 virt 足够，无需 CMA/`memory-region`。不要给 PCI 节点配 `qcom,iommu-group` + fastmap（P 文档 §4）。
6. 在 clean-room 驱动跑原厂内核时：未签名模块可以导入 `__rpmsg_create_channel`、`register_virtio_device`、`vring_new_virtqueue`、`virtqueue_set_dma_premapped`、`vring_interrupt`、`rpmsg_unregister_device`（都在原厂允许名单），不能导入 `rpmsg_ns_register_device`，也不能导出 `__rpmsg_create_channel`（evidence §3c）。

## (C) 给洁净室驱动作者的行为规格

线协议上必须一致（否则真 Vivian 不工作）：
1. 握手：在 (4,0) 接收 0xa55（内存环 2 + MSI 11）；上线时先同步检查一次；收到后读 region 15 资源表；之后把 (4, peer_ipc_tx_chan) 用作 vq 通知接收、(peer_domain 映射域, peer_ipc_rx_chan) 用作 kick 发送。
2. 资源表语义按 §3.1；只支持 peer_domain = 4（以及将来的 1），拒绝 0 与 ≥ 7；chan_cnt 0–8；条目数取 1（或明确只用第一个/最后一个并记录）；所有检查都返回错误而不是 trap；在释放 rsc 中断之前完成全部表校验，使远端能修表重试。
3. 特性：只提供 ACCESS_PLATFORM（bit 33）——即 legacy 设备、无 FEATURES_OK、无 EVENT_IDX、无 INDIRECT、无 F_NS。状态字节单字节读写，序列 0,1,3,7；状态 0xff 视为链路已死。
4. vring：2 个；num/align 取自表；每个 ring 单独一致性 DMA 分配并清零；先写 `{num, align}` 再写 64 位 DMA 地址；全部在 DRIVER_OK 之前。DRIVER_OK 时先写缓冲总长（u32 @0x1d8）、缓冲 DMA 地址（u64 @0x1c0），最后写状态；用带顺序保证的 MMIO 写。
5. rpmsg 缓冲 1024 字节（512 个），描述符地址 = 缓冲基址 + 偏移（远端按此换算）。在原厂内核上可直接设 `vdev->buf_size = 1024`（原厂 VRB 读它）并 `virtqueue_set_dma_premapped`；在主线测试内核上，主线 VRB 固定 512 且不预填 DMA 地址——需要一个带缓冲大小参数的 VRB（或补丁），且**不要**设 premapped，让 DMA API 映射（dma-direct 下与一致性 DMA 地址相同；有 IOMMU 时会得到另一个 IOVA，违反远端换算假设）。
6. kick：字 `1 << vq 序号`，非阻塞；环满时应有退避/重试上限并上报（原厂是 500 次忙重试后丢弃）。
7. 通知接收：MSI 11 中断里排空环 2，字 1 → `vring_interrupt(vq0)`，字 2 → vq1，其他忽略；不需要 ACK。
8. 通道：DRIVER_OK 之后按表顺序为每项创建 rpmsg 通道（原厂内核：`__rpmsg_create_channel(vrp, info)`；主线：`rpmsg_create_channel()` 经 VRB 的 `create_channel` op）；之后再开 vq 通知中断，并在开中断后主动处理一次环 2（补上期间到达的通知）。
9. 拆除：先注销通道，再 `unregister_virtio_device`，再释放 IPC 通道与中断；链路上线时整套重来。

不必复刻（原厂缺陷或无用细节）：peer_domain 0 的本地路径（表内 mutex/work 指针）；`rsc_tbl_dump` 只打印条目 0；master_work 的 5 s 轮询（同步 probe 已足够，可改为直接检查）；`shm_info[]` 全局表与 slave shm 地址（只打印）；`buf size` 的 err 级日志；debugfs 布局（`copro_virtio/vring_%s/{desc,avail_*,used_*,size}`、`num_bufs`、`buf_size`、`bufs_dma`、`rbufs_va`、`sbufs_va`）；中断名与向量号写死 11/14。必须**修正**：重复 MSI 时的 NULL 解引用、失败后通道/中断泄漏导致只能靠链路重建恢复。

---

## 笔记更正

1. virtio-notes §5：`get_features` 返回的 `1<<33` 是 **VIRTIO_F_ACCESS_PLATFORM**，不是 VIRTIO_F_VERSION_1；设备工作在 legacy 模式（无 FEATURES_OK），并因此走 DMA API + premapped。
2. virtio-notes §6 / §7：原厂 `virtio_rpmsg_bus.ko` 不是 GKI 原版——`buf_size` 由 `vdev->buf_size`（copro_virtio 写 0x400）决定，`rpmsg_sg_init` 预填 DMA 地址，导出 `__rpmsg_create_channel`；这些改动也不在 ACK r00 里（厂商内核树）。“主线 virtio_rpmsg_bus 直接可用，不用改”不成立（缓冲大小与描述符地址两处）。（缓冲大小一项 literpc 文档已更正，此处补充来源与 DMA 地址一项。）
3. virtio-notes §3：“重复收到则重新初始化 virtio”错误：重复 0xa55 只会打印，且在 work 运行期间再来 MSI 11 会空指针 panic；ready 后的 0xa55 被 vq 处理函数当作无效 vq 字。
4. virtio-notes §4：vring 描述精确为 `{u64 dma, u64 da, u64 va, u32 num, u32 align}`（0x20 字节，位于 virtio_intf +0x10 / +0x30），AP 只写 dma、num、align；chan_cnt 上限 9 时第 9 项与状态/num/align/vring0.dma 重叠，chan_cnt > 9 不是“拒绝”而是 UBSAN trap（panic）；多条目时最后一个生效，AP/Vivian 条目步长不同（0x378 vs 0x360）。
5. virtio-notes §5：“接收：… → `master_virtio_vq_notify_handler_work` → `vring_interrupt`”只适用于 peer_domain == 0 的本地路径；A55 路径是 `copro_virtio_master_pcie_irq_handler`（MSI 11）→ `master_rx_work` / `master_tx_work` → `vring_interrupt`。
6. virtio-notes §2：`type` 属性驱动不读；未知 label 默认按 a55 处理（region 15/16），缺失 label 会 panic。
7. p0-dep-literpc-litequeue.md §1/§6、“未解决”：0x3d8 字段在 ACK r00 中**不存在**；原厂 BTF 名为 `int buf_size`（厂商扩展）。该文档给出的通道 AP 视角地址（chrdev src 0x408、brpc_server 0x405、brpc_client 0x403）是由 Vivian DT 交换得来，与 Vivian 镜像中的 AP 表模板（0x407 / 0x403 / 0x405）不一致，需标为【推断】（对现有 AP 驱动无功能影响）。
8. p0-dep-copro_liteipc.md §6.2：kick 通道“应为 0 或 1【推断】”→ Vivian 镜像的 AP 表模板为 `peer_ipc_rx_chan = 0`、`peer_ipc_tx_chan = 0`、`peer_domain = 4`（静态数据已确认，运行时是否改写未证实）；rx 通道号在 peer_domain 既非 1 也非 4 时为 0。MSI 11 的重新注册发生在 `master_work`（建完通道之后），不是紧接着释放之后。

## 未解决

1. 真机 Vivian 是否原样把镜像里的 AP 表模板写进 0x2_1250_0000（通道地址与 peer_ipc_* 值），还是运行时按 DT 改写；镜像里 parse_dt 只确认写了 num/align。
2. Vivian 在 AP 链路下线/上线、AP 模块重载后是否会重新发布表并重发 0xa55；是否会在 liteipc 握手前用寄存器模式发 0xa55（那样会被 AP 忽略，L 文档 4.4）。
3. 原厂 Image 内的 virtio 核心 / virtio_ring 是否与 ACK 完全一致（只做了源码与 BTF 层面的对照：BTF 上 `struct virtio_device` 只多 `buf_size`；`register_virtio_device` 的同步 probe 也按主线推断，未在原厂内核上实跑 copro_virtio）。
4. 真 EP 在 MSI 被屏蔽期间是否锁存 pending（决定 §2.4 第二种情形下通知是丢失还是补发）。
5. Vivian 对 AP 发送侧 used.len、ring1 回收时机的具体约定（AP 不依赖）。
6. AP 与 Vivian 资源表条目步长不一致（0x378 vs 0x360）是否意味着 SH 变体或多条目从未被使用。
