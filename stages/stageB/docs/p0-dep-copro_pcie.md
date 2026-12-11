# P0 依赖与行为图：copro_pcie 及其支撑模块

范围：`copro_pcie.ko`、`copro_pm.ko`、`hmd_pm.ko`、`bd_event.ko`、`trace_console.ko`、`qcom_ipc_logging.ko`、`pci-msm-drv.ko`（仅 copro_pcie 用到的部分）。固件 6.3.1-b19307。

方法：静态分析（Docker 内 `llvm-objdump-19 -dr` + 自写重定位标注脚本）。没有真机；本文没有任何"在真机上验证"的结论。
标记：【确认】= 有直接证据（模块:函数 .text 偏移 / 字符串 / 数据表 / 日志行）；【推断】= 由证据推出但未直接看到。

证据与工具（均在 `out/dep/p0-dep-copro_pcie/`，由原厂二进制派生，不分发）：
- `tools/regen.sh`：幂等重建全部产物；`ann/<mod>.ann.s` 标注反汇编，`ann/<mod>.data.txt` 数据段，`evidence/tables.txt` 静态表解码，`evidence/copro_pcie.callmap.txt` 外部调用图，`evidence/imports-classified.tsv` 导入符号归属，`evidence/crcs.tsv` 导入/导出 CRC。
- 下文"(.text 0xNNNN)"均指对应模块 `.text` 节内偏移。

参考的公开 GPL 源码：
- 主线 Linux 6.12.58（`/kcache/linux-6.12.58.tar.xz`）：`drivers/interconnect/core.c`、`drivers/iommu/iommu.c`、`drivers/of/of_reserved_mem.c`、`drivers/pci/{ecam.c,msi/msi.c,pci-driver.c}`、`drivers/pci/controller/pci-host-common.c`、`drivers/pci/controller/dwc/pcie-designware.h`、`drivers/irqchip/irq-gic-v3-its-msi-parent.c`、`irq-gic-v2m.c`、`kernel/module/version.c`、`include/linux/interrupt.h`。
- 高通 msm-kernel 公开发布（GitHub `MiCode/Xiaomi_Kernel_OpenSource` 分支 `popsicle-w-oss`，与 `dada-v-oss` 的头文件逐字节相同）：`include/linux/msm_pcie.h`、`drivers/pci/controller/pci-msm.c`、`include/linux/ipc_logging.h`。git.codelinaro.org 的 raw 链接现在要求登录，未用。

被分析文件（vendor_dlkm 与 vendor_boot ramdisk 里的同名文件 sha256 相同【确认】）：`copro_pcie.ko` aea4c132…、`copro_pm.ko` 2f73b5a3…、`hmd_pm.ko` 269eeb18…、`bd_event.ko` a70a2830…、`trace_console.ko` 1c13d4ef…、`pci-msm-drv.ko` 6ce8ea0b…；`qcom_ipc_logging.ko` 8d73e175…（只在 vendor_boot ramdisk）。

---

## 0. 结论速览

1. `copro_pcie.ko` 的 module init 只注册 platform driver（compatible `bytedance,copro-platform`）；**PCI driver 在 platform probe 里才注册**。DT 节点不存在则 PCI 驱动永不注册。【确认】
2. platform 节点的 `reg`（0xf0000000，`smmu_iova_ipa`）**本模块完全不读**；`memory-region` 与 `qcom,iommu-group` 读的是 **PCI 设备自己的 of_node**，不是 platform 节点。【确认】
3. PCI probe 的正常路径对 msm_pcie_* 只有两个硬性要求：`msm_pcie_register_event()` 返回 0、`msm_pcie_err_handler_register()` 返回 0。其余八个函数不在 probe 路径上。【确认】
4. probe 期间**没有任何寄存器读值影响控制流**；设备模型只要：ID 匹配、BAR0/2/4 是内存 BAR、MSI 能力宣告 32 个向量。【确认】
5. "上线"通知 = PCI probe 末尾经 bd_event 异步推送事件 1；不依赖 msm_pcie 的 LINKUP 事件，也不依赖 copro_pm 状态或用户态开关。桩**不需要**主动回调任何东西。【确认】
6. 真 `pci-msm-drv.ko` 不可用：(a) 依赖链在 QEMU 里装不上；(b) 即便装上，`msm_pcie_register_event()` 对通用 ECAM 主桥下的设备返回 -ENODEV，probe 必败；(c) `msm_pcie_config_access()`/`msm_pcie_remove_ep()` 在 RC 未 probe 时解引用空指针。**必须用桩**。【确认】
7. `bd_event`、`trace_console`、`hmd_pm`、`copro_pm` 可原样加载；`qcom_ipc_logging` 必须用桩。【确认】（兄弟任务日志 `logs/p0-stock-boot-b1-vendor-leaf.log`、`logs/p0-stock-boot-b2-ipc-logging.log`）
8. 无 IOMMU 的仿真里，对端访问 AP 内存用的总线地址 = `dma_alloc_attrs()` 返回的 DMA 地址 = guest 物理地址（32 位以内）。【推断】（dma-direct、主桥无 dma-ranges）

---

## 1. copro_pcie.ko 的 module init

顺序（`init_module`，.init.text 0x4–0x88）【确认】：
1. `printk` "copro_init++"。
2. `bevent_mgr_init(&copro_bevent)`（bd_event 提供）：建立名为 `copro_bevent` 的事件管理器，并创建内核线程 `bevent[copro_bevent]`。失败 → init 返回 -ENODEV。
3. `copro_debug_init()`：`ipc_log_context_create(50, "copro-pcie", 0)` 与 `ipc_log_context_create(50, "copro-pcie-long", 0)`。任一返回 NULL 只打日志，**返回值被 init 忽略**（.text 0x2940）。
4. `__platform_driver_register(&copro_platform_driver)`：driver 名 `copro-platform`，of_match 只有一项 `bytedance,copro-platform`（`.rodata` 0x938 起的表，200 字节/项，共 2 项含结束项）；`dev_groups` 带一个 sysfs 属性 `icc_vote_enable`（0644）。
5. platform 注册失败时撤销 2、3，但 **init 仍返回 0**（原厂缺陷，.init.text 0x60–0x88）。

init 阶段**不**注册：PCI driver、字符设备、misc 设备（模块没有 cdev/misc 导入【确认】）。debugfs（`copro_buffer/allocated_buffers`，0400）在 PCI probe 里才建。

PCI ID 表（`.rodata` 0x8c0）【确认】：`1e93:100b`、`15b3:101f`，subvendor/subdevice 任意，class/class_mask = 0/0（不看 class）。PCI driver 名 `copro_pci`，回调 probe / remove / shutdown，`driver.pm` 只填 runtime_suspend / runtime_resume / runtime_idle；静态 `err_handler` 为空（错误恢复走 pci-msm 的私有框架，见 §6）。

DT 节点不存在时【确认】：platform probe 不运行 → PCI driver 不注册 → 设备保持未绑定；全局上下文指针为 NULL，`copro_pci_get_dev/get_pci_dev` 返回 NULL，`copro_pci_get_region/msi_request` 返回 -ENODEV，`copro_buffer_alloc` 返回 NULL；`copro_cons_register` 仍可成功（事件管理器在 init 已建），但永远收不到事件。

## 2. platform probe（`copro_platform_probe`，.text 0x6448）

有序步骤【确认】：
1. `devm_kzalloc` 0x218 字节上下文（下称 ctx）；失败 -ENOMEM。
2. `devm_of_icc_get(dev, "pcie_to_ddr")`，结果存 ctx+0x08。IS_ERR → `dev_err_probe` 并失败返回。主线语义：节点没有 `interconnects` 属性时返回 NULL（不是错误），之后 `icc_set_bw(NULL, …)` 返回 0。
3. ctx+0x10（icc 使能标志）= 1；drvdata = ctx；全局指针 = ctx。
4. `of_get_named_gpio(of_node, "copro_wake-gpio", 0)` → `gpio_to_desc` → `gpiod_to_irq` → `devm_request_threaded_irq(irq, NULL, wakeup_irq_handler, 0x2081, "copro_pci_wakeup", ctx)`。0x2081 = TRIGGER_RISING | SHARED | ONESHOT。**任何一步失败都不致命**：只记日志（其中 "Failed to find wakeup gpio!" 经 `trace_report` 以 KERN_EMERG 级别打印），继续下一步。
5. `__pci_register_driver(&copro_pci_driver, THIS_MODULE, "copro_pcie")`。失败 → `put_device` 并返回错误；成功 → ctx+0x30 = 1，日志 "--: Platform driver probed successfully."。

属性/资源一览：

| 属性（所在节点） | 类型 | 必需？ | 缺省行为 | 证据 |
|---|---|---|---|---|
| `compatible = "bytedance,copro-platform"`（platform 节点） | string | 必需 | 无则不 probe | 【确认】of_match 表 |
| `interconnects` + `interconnect-names = "pcie_to_ddr"`（platform 节点） | phandle | 可选 | 缺省 → 路径为 NULL，全部 icc 调用成为空操作；**有属性但没有 provider 会永久 -EPROBE_DEFER**【推断】 | 【确认】.text 0x64f8；主线 `of_icc_get` |
| `copro_wake-gpio`（platform 节点） | GPIO | 可选 | 缺省 → 不注册唤醒中断（见下"枚举状态机"） | 【确认】.text 0x6564–0x65a4 |
| `reg` / `reg-names = "smmu_iova_ipa"`（platform 节点） | — | **不读** | — | 【确认】模块没有 `platform_get_resource*`/`of_address_to_resource`/`of_iomap` 导入，也不含该字符串；该字符串只出现在 `cnss2.ko`/`icnss2.ko` |
| `pinctrl-0`（platform 节点） | — | 模块不读 | 由 driver core 自动应用 | 【推断】 |
| `memory-region`（**PCI 设备节点**，index 0） | phandle | 可选 | 失败只记日志 "Failed to init reserved mem device" | 【确认】.text 0x4b88，传入的是 `pdev->dev.of_node` |
| `qcom,iommu-group`（**PCI 设备节点**）→ 目标节点的 `qcom,iommu-dma` | phandle / string | 可选 | 缺省只记日志；值为 `"fastmap"` 时注册 IOMMU fault handler（见 §4） | 【确认】.text 0x4c68–0x4ca8、0x51a4 |

interconnect 投票值【确认】（.text 0x4ad4–0x4b00、0x5d0c–0x5d38）：使能时 `icc_set_bw(path, 200000, 1000000)`（avg/peak，kB/s）；suspend、remove、出错回滚时 `icc_set_bw(path, 0, 0)`。sysfs `icc_vote_enable` 可改使能标志（路径为 NULL 时写入返回 -ENODEV）。

dma-buf（`import_ns: DMA_BUF`）用途【确认】：把外部 dma-buf 映射到本 PCI 设备的 DMA 空间，供对端 DMA 访问。两套接口：`copro_buffer_map_dmabuf`（`dma_buf_attach` + `dma_buf_map_attachment_unlocked`，产出带 DMA 地址的 sg_table）；`pci_lsm_dma_buf_attach/detach`（只 attach，挂在 ctx 的链表里，remove 时等待最多 100×100 ms 后强制 detach）。vendor_dlkm 内的使用者：`vivid.ko`（map_dmabuf）；`pci_lsm_*` 在 vendor_dlkm 内无导入者。与 P0 的 virtio/rpmsg 路径无关。

ipc logging 上下文【确认】：`copro-pcie`、`copro-pcie-long`，各 50 页，module init 时创建。模块内几乎每条日志都走同一个辅助函数：按级别 `printk`，并调用 `trace_report(0x80000600|code, NULL, "%s: %pV", func, …)` 与 `ipc_log_string(ctx, "[%s] %s: %pV", caller, func, …)`；会在中断上下文被调用（辅助函数专门区分 "irq"/"soft_irq"）。

向 copro_pm 注册【确认】（在 **PCI probe** 里，不在 platform probe；.text 0x51ec–0x5210）：`copro_pm_cons_register("copro_pcie_pm_bevent", {事件掩码 0x6, 优先级 3, 回调, priv = ctx})`。回调对事件 1 做链路挂起、对事件 2 做链路恢复，其他事件只打日志返回 0（详见 §7）。

枚举状态机（真机）【确认 + 推断】：
- 真机拓扑（`dtbo_064.dts` fragment@33）：RC → QPS615 交换机上行口（bus 1）→ 下行口 `02:02.0` → Vivian `04:00.0`。
- 开机时端点不存在。Vivian 起来后拉 `copro_wake` GPIO（上升沿）→ 线程化中断 `wakeup_irq_handler`（.text 0x6860）：
  1. ctx+0x30 == 0（链路已挂起）→ 忽略；
  2. PCI 设备尚未就绪（无 pdev 或 ready 标志为 0）→ `msm_pcie_rescan_ep(0, 0x100b)`；
  3. 已就绪：若正在 remove（ctx+0x39）或 `msm_pcie_get_link_status()` 返回 0 且链路 up → 忽略；否则 `msm_pcie_do_recovery(pdev, 0x10 /*LINKDOWN*/, NULL)`。
- 即：真机上的枚举由驱动经 `msm_pcie_rescan_ep` 触发（交换机下行口 PERST 翻转 + `pci_rescan_bus`，见 §8），不是内核开机扫描。【确认】
- QEMU 里端点开机即在：`__pci_register_driver` 在 platform probe 内**同步**触发 `copro_pci_probe`。PCI probe 只依赖全局 ctx、icc 路径和使能标志，这些都在注册 PCI driver 之前设好，所以这个顺序驱动能应对。【确认】（.text 0x6548 设全局指针先于 0x672c 注册）

## 3. PCI probe（`copro_pci_probe`，.text 0x4a84）

### 3.1 有序序列【确认】

| # | 动作 | 失败后果 | 偏移 |
|---|---|---|---|
| 1 | `get_device(&pdev->dev)` | — | 0x4acc |
| 2 | icc 投票（§2 的值） | 返回错误 | 0x4b00 |
| 3 | icc active = 1；`pm_runtime_allow(&pdev->dev)` | — | 0x4b3c |
| 4 | `pci_set_drvdata(pdev, ctx)`；ctx->pdev = pdev；初始化 dmabuf 互斥锁/链表 | — | 0x4b54–0x4b6c |
| 5 | 缓冲区子系统初始化：互斥锁、链表、debugfs `copro_buffer/allocated_buffers` | 不致命 | 0x4b70 |
| 6 | ctx+0x30 = 1；`of_reserved_mem_device_init_by_idx(&pdev->dev, pdev->dev.of_node, 0)` | 不致命 | 0x4b88 |
| 7 | 解析 PCI 设备节点的 `qcom,iommu-group`；找到则 `iommu_get_domain_for_dev()` 存 ctx+0x40；若 `qcom,iommu-dma == "fastmap"` 则置标志并 `iommu_set_fault_handler()` | 找不到不致命 | 0x4c68–0x51a8 |
| 8 | 填 `struct msm_pcie_register_event`（§6）并 `msm_pcie_register_event()` | **致命**："Failed to register MSM PCI event" | 0x4d54 |
| 9 | `dma_set_mask(32 位)`，成功再 `dma_set_coherent_mask(32 位)`；返回值忽略 | — | 0x4d88/0x4d98 |
| 10 | `pci_request_selected_regions(pdev, pci_select_bars(pdev, IORESOURCE_MEM), pci_name)` | 致命，-ENODEV | 0x4dd4 |
| 11 | 对 `bars & 0x15`（BAR0/2/4）逐个：记录 `{start, virt, len}`，`pcim_iomap(pdev, bar, 整个 BAR 长度)` | 映射失败致命，-ENOMEM | 0x4ddc–0x4e7c |
| 12 | `copro_pci_get_region(11)`，把 CPUSS_CONTROl_REG 的 virt 存 ctx+0x1d0（PM 握手寄存器基址） | 致命 | 0x4e88 |
| 13 | `pci_enable_device_mem` → `pci_set_master` → inbound iATU 初始化（§3.3，失败只记日志）→ `pci_alloc_irq_vectors(pdev, 32, 32, PCI_IRQ_MSI)` 必须返回 32 → `pci_save_state` | enable 失败 -ENOMEM；MSI 不足返回 -1："copro dev map err" | 0x5078；子函数 0x54a8、0x3a8c |
| 14 | 填 4 个错误恢复回调并 `msm_pcie_err_handler_register(pdev, &ctx->err)` | **致命**（非 0 即失败） | 0x50e8；0x2d48 |
| 15 | `copro_pm_cons_register("copro_pcie_pm_bevent", …)` | 致命 | 0x5210 |
| 16 | `copro_pci_clear_stall()`（初始未 stall，直接返回 0） | 致命 | 0x52bc |
| 17 | ready = 1、removing = 0；**异步推送事件 1（上线）** | — | 0x5328–0x533c |
| 18 | 日志 "copro PCI driver probed successfully."，返回 0 | — | 0x5414 |

失败回滚按逆序做：注销 copro_pm 消费者、err handler、`pci_free_irq_vectors`、`pci_disable_device`、释放 regions、`msm_pcie_deregister_event`、`of_reserved_mem_device_release`、icc 归零、`put_device`。

runtime PM 计数【推断】（主线 `local_pci_probe` + `pm_runtime_allow` 语义）：probe 后 usage_count 仍为 1，设备保持 active；只有有人调 `copro_pci_runtime_put_sync()` 才会进入 runtime_suspend。vendor_dlkm 内没有模块导入 `copro_pci_runtime_get/put_sync`【确认】，实际的挂起由 copro_pm 事件直接调用同一个挂起函数。

### 3.2 BAR

- 只映射 BAR0、BAR2、BAR4（掩码 0x15 是立即数）。三者必须都是**内存 BAR**：若某个不在 `pci_select_bars(IORESOURCE_MEM)` 结果里，驱动静默跳过，之后的区域查询会返回"偏移当指针"，BAR0 缺失时 iATU 初始化直接解引用空指针。【确认】
- 驱动不检查 BAR 大小、32/64 位、prefetchable。只用偶数号 BAR 提示它们是 64 位 BAR。【推断】
- 最小尺寸由区域表与 iATU 表推出：BAR0 ≥ 0x9000（PCIe_MAILBOX 止于 0x9000；iATU 关闭循环会碰到 0x8f04）→ 取 0x10000；BAR2 ≥ 0x4000；BAR4 = 0x8000000（128 MiB：最后一个窗口 0x421000+0x7bdf000 = 0x8000000）。【推断】
- 映射策略：`pcim_iomap` 一次映射整个 BAR（devm 管理），区域 = BAR 映射基址 + 表内偏移。【确认】
- 真机 AP 主桥 `ranges` 只有一个 32 位非预取 MEM 窗口（0x40300000 起 0x23d00000 字节），且 CPU 地址 = 总线地址。【确认】（`dtbo_064.dts` fragment@31）

区域表（`copro_pci_space_info`，22 项×0x30 字节，20 项有效；`evidence/tables.txt`）【确认】：与 `re/lowlevel-notes.md` §2 的表一致（id 0–3 在 BAR0：0x700/0x4000/0x5000/0x8000；id 4–7 在 BAR2：每 0x1000 一个；id 8–19 在 BAR4）。项布局：name 指针 +0x00、id(u32) +0x08、bar(u32) +0x0c、offset(u64) +0x10、size +0x20。

### 3.3 inbound iATU 初始化（`pci_iatu_init`，.text 0x3574）

寄存器基于 BAR0，DesignWare "unroll" 布局：区域 n 的 inbound 块在 `BAR0 + 0x5000 + n*0x200 + 0x100`。块内偏移与主线 `pcie-designware.h` 一致：CTRL1 +0x00、CTRL2 +0x04、LOWER_BASE +0x08、UPPER_BASE +0x0c、LIMIT +0x10、LOWER_TARGET +0x14、UPPER_TARGET +0x18、UPPER_LIMIT +0x20。

步骤【确认】：
1. 对 n = 0…**31**：读 CTRL2[n]，清 bit31（使能），写回，再读一次。即访问 BAR0+0x5104、0x5304、…、**0x8f04**。n ≥ 24 时地址落在区域表声明的 PCIe_MAILBOX（BAR0+0x8000–0x8fff）里。
2. 对表中 9 个窗口 i = 0…8，区域号 = i，`base = BAR 起始物理地址（pci resource start）+ 偏移`，按此顺序写：
   1. LOWER_BASE = base 低 32 位；UPPER_BASE = base 高 32 位
   2. LOWER_TARGET = target 低 32 位；UPPER_TARGET = target 高 32 位
   3. CTRL1：读，或上 bit13（主线名 `PCIE_ATU_INCREASE_REGION_SIZE`），写回
   4. LIMIT = (base + size − 1) 低 32 位；UPPER_LIMIT = 高 32 位
   5. CTRL2：读，清 bit30（BAR match 模式）写回；`dsb`；读，置 bit31（使能）写回；再读一次
3. 恒返回 0。读回值只用于读-改-写，不做任何检查或等待。

窗口表（`copro_iatu` +0x228，32 项×0x20，9 项有效）【确认】：

| i | BAR+偏移 | Vivian 目标地址 | 大小 |
|---|---|---|---|
| 0 | BAR2+0x0000 | 0x4000_0000 | 0x1000 |
| 1 | BAR2+0x1000 | 0x4061_3000 | 0x1000 |
| 2 | BAR2+0x2000 | 0x4080_0000 | 0x1000 |
| 3 | BAR2+0x3000 | 0x4080_1000 | 0x1000 |
| 4 | BAR4+0x00_0000 | 0x2_01c0_0000 | 0x20_0000 |
| 5 | BAR4+0x20_0000 | 0x2040_0000 | 0x2_0000 |
| 6 | BAR4+0x22_0000 | 0x2_7fc0_0000 | 0x20_0000 |
| 7 | BAR4+0x42_0000 | 0x4020_8000 | 0x1000 |
| 8 | BAR4+0x42_1000 | 0x2_0c42_1000 | 0x7bd_f000 |

`copro_iatu` 头部：+0x08 = 0x5000、+0x10 = 0x3000、+0x20 = 0x15；+0x28 起 16 项 outbound 表全 0（AP 不配 outbound）；+0x628 = 0x900（无代码引用）。【确认】

同一函数在链路恢复（§7 的 resume 路径）时会再执行一遍。【确认】（.text 0x49a4）

### 3.4 MSI

- `pci_alloc_irq_vectors(pdev, 32, 32, PCI_IRQ_MSI)`：只要 MSI（不接受 MSI-X、不回退 INTx），min = max = 32。端点 MSI 能力的 Multiple Message Capable 必须 ≥ 5（32 向量），且主机 MSI 域必须支持 multi-MSI，否则返回 -ENOSPC → probe 失败。【确认】（.text 0x3aa0–0x3ab8；主线 `__pci_enable_msi_range`）
- 主线 6.12 的 GICv3 ITS 与 GICv2m MSI parent 都声明 `MSI_FLAG_MULTI_PCI_MSI`。【确认】（主线源码）
- `copro_pci_msi_request(index, handler, name, dev_id)`：`virq = pci_irq_vector(pdev, index)`；`request_threaded_irq(virq, handler, NULL, 0x200001, name, dev_id)`（主线解码：TRIGGER_RISING | IRQF_COND_ONESHOT）。返回值：成功 = virq（正数）；`request_irq` 失败 = **0**（只打 "request irq failed for msi test"）；设备未就绪 = -ENODEV。【确认】（.text 0x38c4）
- `copro_pci_msi_free(index, dev_id)`：`free_irq(pci_irq_vector(pdev, index), dev_id)`，返回 0；未就绪 -ENODEV。【确认】
- 向量号的分配含义由上层决定，不在本模块（见 `docs/p0-dep-copro_liteipc.md` 的 MSI 向量映射一节）。

### 3.5 影响控制流的寄存器读

| 时机 | 位置 | 期望 | 后果 |
|---|---|---|---|
| probe | 无 | — | probe 不依赖任何设备寄存器读值【确认】 |
| 挂起（copro_pm 事件 1 → `copro_pci_runtime_suspend`，.text 0x5900） | CPUSS_CONTROl_REG+0x238（BAR4+0x420238，Vivian 0x4020_8238） | 主机写 1；之后读到 **3**。轮询最多 2000 次，每次睡 2–2.5 ms | 读到 3 → 主机写 0xffffffff 并继续；超时 → 返回 -ENODEV，挂起失败【确认】 |
| 恢复（事件 2 → `copro_pci_runtime_resume`，.text 0x5c7c） | CPUSS_CONTROl_REG+0x240（Vivian 0x4020_8240） | 主机写 0xaabb 后读回 **0xaabb**；不符则每 2–2.5 ms 重写重读，最多 500 次 | 失败只记 "ignore err resume handshake fail"，不致命【确认】 |

其余：probe 期间不访问 PORT_LOGIC、HDMA；本模块没有任何 `pci_read_config_*`/`pci_write_config_*`/`pcie_capability_*` 导入，配置空间只经 PCI core 的标准路径访问（enable、bus master、MSI、PM 状态、save/restore state）。【确认】（导入表）
`msm_pcie_get_link_status` 只在唤醒中断里用；`pci_device_is_present` 只在 `copro_pci_remove_ep` 与链路恢复里用。【确认】

## 4. copro_buffer_alloc / copro_buffer_free

`copro_buffer_alloc(name, size, gfp)`（.text 0x1114）【确认】：
1. `gfp` 不含 `__GFP_DIRECT_RECLAIM` → 记 "atomic alloc is not supported yet." 返回 NULL。
2. PCI 设备未就绪 → NULL。
3. 分配 0x90 字节描述符；名字缺省 "anon"。
4. 设备是**PCI 设备本身**（`&pdev->dev`）。若 `pdev->dev.cma_area` 非空（即 `memory-region` 指向 `shared-dma-pool`+`reusable` 并成功绑定）：`dma_alloc_attrs(dev, size, &dma, gfp, DMA_ATTR_FORCE_CONTIGUOUS)`，池类型记 "cma"；失败或没有专属 CMA：`dma_alloc_attrs(dev, size, &dma, gfp, 0)`，池类型记 "system"。【确认调用与属性值 0x40；"cma_area" 这个字段名是按偏移 dev+0x2c0 与日志串 "allocate failed from cma" 推断】
5. 建单项 sg_table（vmalloc 地址用 `vmalloc_to_page`，否则 `sg_init_one`），把 DMA 地址写进 `sgl->dma_address`；挂到 ctx 的缓冲区链表；记一条含 va/pa/iova 的日志。

描述符布局（调用方直接读字段；copro_virtio 读 +0x30 与 +0x28→sgl→+0x10）【确认】：

| 偏移 | 内容 |
|---|---|
| +0x00 | 原始地址（仅 map 路径） |
| +0x08 | size |
| +0x10 | DMA 方向（map 路径） |
| +0x18 / +0x20 | 页数组 / 页数（map 路径） |
| +0x28 | `struct sg_table *`；**DMA 地址 = sgt->sgl[0].dma_address** |
| +0x30 | CPU 虚拟地址 |
| +0x38 | 用户页标志（map 路径） |
| +0x40 / +0x48 | dma_buf / attachment（dmabuf 路径） |
| +0x50 | `struct device *`（已 get） |
| +0x58 | 池类型：0 vmalloc、1 user、2 cma、3 system、4 dmabuf |
| +0x5c | 名字（32 字节） |
| +0x80 | 链表节点 |

`copro_buffer_free(buf)`【确认】：从链表摘下后 `dma_free_attrs(dev, size, va, dma, DMA_ATTR_FORCE_CONTIGUOUS)`（无论池类型都传 0x40）、释放 sg_table、`put_device`、清零并释放描述符。不在链表里只记 "invaild buffer to free"。

IOMMU【确认】：
- domain **不是必需的**。本模块只在 PCI 设备节点有 `qcom,iommu-group` 时才取 domain，取到的指针只用于 `iommu_set_fault_handler`（且仅当组节点 `qcom,iommu-dma = "fastmap"`）。
- 危险组合：有 `qcom,iommu-group` 且 `"fastmap"` 但 `iommu_get_domain_for_dev()` 返回 NULL → 主线 `iommu_set_fault_handler` 是 `BUG_ON(!domain)` → 内核 panic。QEMU（无 SMMU 驱动）里**不要**给 PCI 设备节点配这个组合。
- fault handler 只打一条 "SMMU fault happened with IOVA" 日志并返回 -ENOSYS（交回默认处理）。

0xf0000000 窗口的含义【确认 DT 事实；用途为推断】：
- 真机 PCI 设备节点的 `iommu-addresses` 把 IOVA `[0, 0xb0000000)` 和 `[0xf0000000, 0x1_40000000)` 标为保留，iommu 组几何为基址 0xb0000000、大小 0x40000000。所以真机上本设备可用的 DMA IOVA 窗口是 **0xb0000000–0xefffffff**（1 GiB，32 位以内，与 32 位 DMA mask 一致）。
- platform 节点的 `reg = <0 0xf0000000 0 0x10000>` 紧接该窗口之后，名字 `smmu_iova_ipa` 来自高通 WLAN（cnss）的 DT 模板；copro_pcie.ko 不读它。

对端该用哪个总线地址【推断】：对端（Vivian，经它自己的 outbound iATU）访问 AP 内存时用的是 AP 侧的 **DMA 地址**（即 `sgl->dma_address`，上层把它写进资源表/握手消息）。真机上它是 SMMU IOVA（0xb0000000 起）；在没有 IOMMU 的 QEMU virt 上走 dma-direct，主桥无 `dma-ranges`，DMA 地址 = guest 物理地址，且受 32 位 mask 约束落在 4 GiB 以下（virt 的 RAM 从 0x40000000 起，`-m 2G` 全部满足）。

## 5. 导出符号与消费者通知机制

### 5.1 copro_pcie.ko 导出（26 个；`__ksymtab` 24 个 + `__ksymtab_gpl` 2 个）【确认名单；原型为推断，返回值语义为确认】

| 符号 | 推断原型 | 语义 |
|---|---|---|
| `copro_cons_register` | `int (const char *name, struct bevent_cons *desc)` | 向 `copro_bevent` 注册消费者；同名重复注册返回 0 |
| `copro_cons_deregister` | `void (const char *name)` | 注销 |
| `copro_buffer_alloc` / `copro_buffer_free` | `struct copro_buffer *(const char *, size_t, gfp_t)` / `void (struct copro_buffer *)` | §4 |
| `copro_buffer_map` | `struct copro_buffer *(void *addr, size_t size, int dir)` | addr 为 NULL 时等价 alloc("anon")；否则把用户页（`pin_user_pages`）或内核/vmalloc 页做成 sg_table 并 `dma_map_sgtable` |
| `copro_buffer_map_dmabuf` | `struct copro_buffer *(const char *, struct dma_buf *, int dir)` | §2 |
| `copro_buffer_unmap` | `(struct copro_buffer *)` | 撤销 map / map_dmabuf |
| `copro_pci_buffer_dumpall` | `void (ctx *)` | 打印所有缓冲区 |
| `copro_pci_get_region` | `int (u32 id, struct { void *virt; u64 phys; u32 size; } *out)` | 0 成功；无设备 -ENODEV；id ≥ 22 返回**正** 22 |
| `copro_pci_target_to_addr` | `int (u64 vivian_addr, struct { u64 phys; void *virt; } *out)` | 在 inbound 表里反查 Vivian 地址所在窗口，给出 AP 侧 BAR 物理/虚拟地址；找不到 -ENOMEM |
| `copro_pci_msi_request` / `copro_pci_msi_free` | §3.4 | §3.4 |
| `copro_pci_get_dev` | `struct device *(void)` | ready 后返回 `&pdev->dev`，否则 NULL |
| `copro_pci_get_pci_dev` | `struct pci_dev *(void)` | ready 后返回 pdev，否则 NULL |
| `copro_pci_set_stall` / `copro_pci_clear_stall` | `int (void)` | 置/清 stall 标志并**同步**推送事件 4 / 5；重复调用只记日志返回 0；无 ctx 返回 -EINVAL |
| `copro_pci_get_stall` | `bool (void)` | stall 标志；无 ctx 返回 true |
| `copro_pci_get_suspended` | `bool (void)` | "正在处理 pm 挂起" 或 ctx+0x30 == 0；无 ctx 返回 true |
| `copro_pci_config_access` | `(bool allow)` | 转调 `msm_pcie_config_access(0, 0x100b, allow)` |
| `copro_pci_remove_ep` | `int (void)` | 置 removing、`set_stall`、若设备还在则 clear master / disable / D3hot / 睡 10 ms，然后 `msm_pcie_remove_ep(0, 0x100b)` |
| `copro_pci_register_reset_callback`（GPL） | `int (int (*cb)(void))` | 登记唯一的复位回调（frozen / linkdown 错误时被调用）；NULL → -EINVAL |
| `copro_pci_unregister_reset_callback`（GPL） | `void (void)` | 清除 |
| `copro_pci_runtime_get_sync` / `copro_pci_runtime_put_sync` | `void (void)` | 对 PCI 设备 `pm_runtime_get_sync` / `pm_runtime_put_sync` |
| `pci_lsm_dma_buf_attach` / `pci_lsm_dma_buf_detach` | `struct dma_buf_attachment *(struct dma_buf *)` / `(struct dma_buf *, struct dma_buf_attachment *)` | §2 |

CRC 相同的导出原型相同（本内核用 gendwarfksyms，CRC 只取决于类型）：`set_stall`/`clear_stall`/`remove_ep` 同类；`get_stall`/`get_suspended` 同类；`runtime_get_sync`/`runtime_put_sync`/`unregister_reset_callback` 同类。【确认】（`evidence/crcs.tsv`）

vendor_dlkm 内的使用者【确认】：`copro_cons_register` ← copro_hdma、copro_liteipc、copro_litequeue、copro_reset、copro_virtio、copro_vtty；`copro_pci_get_region` ← liteipc、litequeue、virtio、vtty、test；`copro_pci_msi_request/free` ← liteipc、reset、virtio；`copro_buffer_alloc/free` ← liteipc、litequeue、virtio、vtty；`copro_pci_get_stall` ← hdma、liteipc、litequeue、literpc、virtio；`copro_pci_remove_ep`、`copro_pci_register_reset_callback` ← copro_reset。

### 5.2 通知机制（bd_event）

注册描述符【确认】（bd_event `bevent_comsume_register`，.text 0xa6c）：`{ u64 event_mask; u32 priority; int (*cb)(const char *name, u32 event, void *priv); void *priv; }`，名字最长 31 字节。消费者按 priority 升序排在链表里。

推送【确认】（`bevent_push(mgr, event, sync)`，.text 0x4）：
- 事件进 32 项 FIFO，由该管理器的内核线程逐个派发；每个事件按映射表里的顺序标志遍历消费者：0 = 优先级升序，1 = 降序；只调用 `event_mask` 含该事件位的消费者。
- `sync == 1`：推送方以 10 µs 步长忙等结果，**60 秒无结果直接 `panic()`**；回调返回值汇总后回传（-EAGAIN/-EBUSY、取消、其他错误各有区分）。`sync == 0`：立即返回 0。
- FIFO 满、事件号越界、管理器未初始化 → -EINVAL。

`copro_bevent` 的事件【确认推送点；名称为本文所起】：

| 事件 | 顺序 | 推送点 | sync | 含义 |
|---|---|---|---|---|
| 0 | 降序 | PCI remove（`copro_pci_remove_common`，非 shutdown） | 是 | 下线 |
| 1 | 升序 | **PCI probe 成功末尾** | **否** | 上线 |
| 2、3 | 降序 / 升序 | 本模块从不推送 | — | 保留【推断】 |
| 4 | 降序 | `copro_pci_set_stall` | 是 | 暂停 IO |
| 5 | 升序 | `copro_pci_clear_stall` | 是 | 恢复 IO |
| 6 | 降序 | PCI shutdown | 是 | 关机 |

消费者侧的印证【确认】：copro_liteipc 以掩码 0x43（事件 0、1、6）、优先级 1 注册；事件 1 → 置 online，事件 0/6 → 置 offline；并且注册后立刻用 `copro_pci_get_pci_dev()` 查询当前状态（已就绪则不等事件）。

所以"上线"的唯一触发是 **PCI probe 完成**；`copro_pci_event_cb`（msm_pcie 事件回调）只对 LINKDOWN 打一条日志，其他事件打 "Received invalid PCI event"，**不改任何状态**【确认】（.text 0x4450）。桩不需要调用任何回调，上层就会启动。

## 6. msm_pcie_* 桩规格

原型来源：前三个见公开 `msm_pcie.h`；其余七个**不在**公开头文件与公开 `pci-msm.c` 里（已核对两处），是本机 `pci-msm-drv.ko` 的私有扩展，原型由二进制与调用点推断。

公开头文件里的相关定义【确认】：`enum msm_pcie_pm_opt`：DRV_SUSPEND=1、SUSPEND=2、RESUME=4、DISABLE_PC=8、ENABLE_PC=0x10、HANDLE_LINKDOWN=0x20、DRV_PC_CTRL=0x40。`enum msm_pcie_event`：LINKDOWN=1、LINKUP=2、WAKEUP=4、L1SS_TIMEOUT=8、DRV_CONNECT=0x10、DRV_DISCONNECT=0x20、LINK_RECOVER=0x40。`struct msm_pcie_register_event { struct list_head node; u32 events; void *user; enum msm_pcie_trigger mode; void (*callback)(struct msm_pcie_notify *); struct msm_pcie_notify notify; struct completion *completion; u32 options; }`；`struct msm_pcie_notify { enum msm_pcie_event event; void *user; void *data; u32 options; }`。二进制里的字段偏移（events +0x10、user +0x18、mode +0x20、callback +0x28、options +0x58）与此布局吻合。

| # | 函数（原型） | copro_pcie 的调用点 / 参数 / 上下文 | 保持正常路径的返回值 | 期望的回调 |
|---|---|---|---|---|
| 1 | `int msm_pcie_register_event(struct msm_pcie_register_event *reg)` | PCI probe（进程上下文）。events = 0x45（LINKDOWN\|WAKEUP\|LINK_RECOVER）、user = pdev、mode = 0（CALLBACK）、callback = 只打日志的函数、options = 2（公开头文件里是 `MSM_PCIE_CONFIG_NO_RECOVERY`） | **0**（非 0 → probe 失败） | 无必需。若要注入事件：先填 `reg->notify.event`、`reg->notify.user = reg->user`，再调 `reg->callback(&reg->notify)`；回调对 notify 或 user 为空直接返回 |
| 2 | `int msm_pcie_deregister_event(struct msm_pcie_register_event *reg)` | probe 回滚、remove | 返回值被忽略 | — |
| 3 | `int msm_pcie_pm_control(enum msm_pcie_pm_opt, u32 busnr, void *user, void *data, u32 options)` | 仅链路挂起/恢复：`(2 或 4, pdev->bus->number, pdev, NULL, 0)`，进程上下文（copro_pm 的 bevent 线程） | 0。挂起非 0 → 驱动回滚并上报错误；恢复非 0 → -EAGAIN "fatal" | 恢复返回后驱动立即 `pci_device_is_present()`，必须为真 |
| 4 | `int msm_pcie_err_handler_register(struct pci_dev *, struct msm_pcie_err_handler *)` | PCI probe，在 MSI 分配之后 | **0**（非 0 → probe 失败） | 仅由 `msm_pcie_do_recovery` 调用 |
| 5 | `void msm_pcie_err_handler_unregister(struct pci_dev *)` | probe 回滚、remove | — | — |
| 6 | `(…) msm_pcie_config_access(u32 rc_idx, u32 dev_id, bool allow)` | `copro_pci_config_access(allow)` 与 PCI shutdown：`(0, 0x100b, 0)` | 返回值不用 | — |
| 7 | `int msm_pcie_get_link_status(struct pci_dev *, bool *link_up)` | 仅唤醒中断线程 | 0 且 `*link_up = true` → 忽略该中断 | — |
| 8 | `pci_ers_result_t msm_pcie_do_recovery(struct pci_dev *, u32 state, pci_ers_result_t (*reset_subordinates)(struct pci_dev *))` | 仅唤醒中断线程、链路已断时：`(pdev, 0x10, NULL)` | 返回值不用 | 见下 |
| 9 | `int msm_pcie_remove_ep(u32 rc_idx, u32 dev_id)` | `copro_pci_remove_ep()`：`(0, 0x100b)` | 0 | 真实现最终对端点做 `pci_stop_and_remove_bus_device_locked()`，从而触发 copro_pcie 的 remove |
| 10 | `int msm_pcie_rescan_ep(u32 rc_idx, u32 dev_id)` | 仅唤醒中断线程、PCI 设备未就绪时：`(0, 0x100b)` | 返回值不用 | 真实现做 `pci_rescan_bus()`，从而触发 probe |

私有错误恢复结构（由 `msm_pcie_err_handler_register` 的行为推出）【确认偏移】：`{ struct list_head node; struct pci_dev *dev /* 由注册函数写入 */; error_detected(pdev, state) +0x18; mmio_enabled(pdev) +0x20; slot_reset(pdev) +0x28; resume(pdev) +0x30 }`，共 0x38 字节，内嵌在 ctx 里。通道状态沿用 `pci_channel_state_t`（1 normal、2 frozen、3 perm_failure），另加私有值 **0x10 = LINKDOWN**。copro_pcie 的 `error_detected`：normal → CAN_RECOVER(2)；frozen / LINKDOWN → 调已登记的复位回调，返回 NEED_RESET(3)；perm_failure → DISCONNECT(4)；其他 → NONE(1)。`mmio_enabled` 与 `slot_reset` 都返回 RECOVERED(5)。【确认】（.text 0x2e08–0x3204）

kCFI 类型哈希（原厂模块间接调用前会校验；桩若自己做间接调用且开 kCFI，原型必须产生相同哈希）【确认】：bevent 消费者回调 0x104ec378；msm_pcie 事件回调 0x10b64712；`error_detected` 0xeb30011f；`mmio_enabled`/`slot_reset`/`reset_subordinates` 0xe32794da；`void (*)(struct pci_dev *)` 0xb24c9d29；`int (*)(void)`（module init、复位回调）0x6fbb3035。copro_pcie 对桩的调用全部是直接调用（无 CFI 校验）。

copro_pcie 期望的导入 CRC（桩若带 CRC 必须相同；不带 CRC 也可通过主线 `check_version` 的 "exporter 无 CRC" 分支）【确认】：`msm_pcie_register_event`/`deregister_event` 0x7eabc06f；`pm_control` 0x5df79c99；`err_handler_register` 0xa10e827c；`err_handler_unregister` 0x5c54a68b；`config_access` 0x3b0f26fa；`get_link_status` 0xdac9fc43；`do_recovery` 0x36286860；`remove_ep`/`rescan_ep` 0x5c0037fa；`ipc_log_context_create` 0x946a038b；`ipc_log_context_destroy` 0x059e503c；`ipc_log_string` 0x5feed93c；`trace_report` 0x0e94877a。

## 7. 支撑模块

### 7.1 bd_event.ko
- 纯软件库："ByteDance Event Library"。导出 `bevent_mgr_init/deinit`、`bevent_push`、`bevent_cancel`、`bevent_comsume_register/deregister`。【确认】
- init 只建 debugfs `bevent/debug`；`debugfs_create_dir` 失败会让 init 失败。无 DT、无硬件。【确认】
- 可原样加载。【确认】（`logs/p0-stock-boot-b1-vendor-leaf.log`："bd_event Load!"，rc=0）

### 7.2 trace_console.ko
- 故障上报 + 日志环形缓冲。copro 栈只用 `trace_report(u32 code, struct { void *data; size_t len; } *raw, const char *fmt, …)`：code 的 bit31..29 是级别（0 = FATAL → KERN_EMERG 打印），bit25..18 是组件号；函数用 GFP_ATOMIC 分配工作项丢给自己的 workqueue，再经 netlink（协议号 27）广播。【确认】（.text 0x32c4；init 0x4）
- init 需要：netlink（失败则继续）、workqueue、debugfs（失败则继续）、两个 misc 设备、内核 tracepoint `android_vh_trace_report`（原厂内核镜像里有这个符号【确认，镜像字符串】）。无 DT、无硬件。
- 可原样加载。【确认】（同上日志："Trace console module loaded ok"）

### 7.3 hmd_pm.ko
- platform driver `hmd_power_manager`（compatible 同名）：头显电源投票 + 唤醒 GPIO + 字符设备。客户端编号表：0 display、1 audio、2 camera、**3 copro**、4 station_mcu …【确认】
- `hmd_pm_vote(client, vote)`：vote 0/1 = 同步 put/get，2/3 = 异步 put/get（对它自己的 platform 设备做 runtime PM）。**设备未 probe 时只把票数记在静态数组里并返回 -ENODEV**。【确认】（.text 0xd40）
- copro_pm 调用 `hmd_pm_vote(3, 1)`（resume）与 `hmd_pm_vote(3, 2)`（suspend），**不检查返回值**。【确认】
- 可原样加载，且不需要 DT 节点。【确认】（同上日志）

### 7.4 copro_pm.ko
- module init：`bevent_mgr_init(copro_pm_bevent)`（线程 `bevent[copro_pm_bevent]`）+ 注册 platform driver `copro-pm`（compatible `bytedance,copro-pm`）。【确认】
- probe **不读任何 DT 属性**（真机节点也只有 compatible 与 status）：分配上下文、rwsem、置 wakeup capable、初始化一个 work；若 cmdline 含 `off_mode_charge=1` 则跳过 runtime PM；否则 `pm_runtime_enable` + `pm_runtime_get_sync`，后者触发自己的 runtime_resume：`pm_stay_awake`、`hmd_pm_vote(3,1)`、同步推送事件 2、再同步推送事件 3。【确认】（.text 0x724、0xb40）
- `copro_pm_bevent` 事件【确认推送点；名称为本文所起】：0 挂起（降序）、1 挂起后段（降序）、2 恢复前段（升序）、3 恢复（升序）、4 准备挂起（降序）、5 恢复完成（升序）、6 失败/请求复位（升序）。挂起：0 → 1 → 睡 1 s → `hmd_pm_vote(3,2)`；恢复：2 → 3。挂起某步失败时：回调汇总结果为 -EAGAIN/-EBUSY → 推送 3 回滚并返回该错误；被取消 → 返回 -EAGAIN；其他错误 → 推送 6。恢复失败 → 推送 6。（.text 0x9d8、0xb40）
- copro_pcie 订阅 1 与 2：PCIe 链路最后挂起、最先恢复。

copro 栈用到的函数【确认】：

| 函数 | 语义 | 没有 `bytedance,copro-pm` 设备时 |
|---|---|---|
| `copro_pm_cons_register(name, desc)` / `copro_pm_cons_deregister(name)` | 直接转 bd_event；管理器在 module init 就建好 | **照常返回 0** |
| `copro_pm_runtime_get_sync()` | 已处于 active → 返回设备的 runtime_error（正常 0）；否则 `pm_runtime_get_sync` 并在成功后同步推送事件 5 | 返回 -ENODEV |
| `copro_pm_runtime_put_sync()` / `put_async()` | **空操作**，返回 0 | 返回 -ENODEV |
| `copro_pm_ipc_register(open_fn, msg_id, reg_cb_fn, arg)` | 调 `open_fn(msg_id)` 得句柄，再 `reg_cb_fn(句柄, 内部回调)`；内部回调把挂起 work 排入 system_wq（work：同步推送事件 4 → `pm_runtime_put_sync`） | **解引用空指针**（无 NULL 检查，.text 0x160–0x168）→ oops；本内核 `PANIC_ON_OOPS=y` |
| `copro_pm_state_get()` | 设备的 runtime_status | -1 |
| `copro_pm_runtime_set_status(0 或 2)` | 仅在 runtime_error 非 0 时用来清错 | -ENODEV |
| `copro_pm_shutdown()` | 取消 work、关闭 runtime PM | 空操作 |

门控结论【确认】：
- copro_pcie 自己 probe **不需要** copro-pm 的 platform 设备（只用到 cons_register）。
- 上层需要：`copro_liteipc` 的 `lite_ipc_probe` 调 `copro_pm_ipc_register`（没有设备就崩）；liteipc/litequeue/literpc 的发送路径调 `copro_pm_runtime_get_sync`（没有设备返回 -ENODEV）。所以 DT 里要有 `bytedance,copro-pm` 节点，且 copro_pm 要先于 copro_liteipc 加载。
- 没有用户态开关、sysfs 旋钮或"copro on"标志需要先设置；probe 后 copro_pm 设备保持 active（它在 probe 里取的那次引用不释放），只有对端经 IPC 请求挂起才会改变。
- 可原样加载。【确认】（同上日志："copro_pm Load!"，platform driver `copro-pm` 已注册；该次运行 DT 里没有节点，probe 未执行）

### 7.5 qcom_ipc_logging.ko
- 高通 ipc_logging（公开源码 `kernel/trace/ipc_logging.c`）。导入 `msm_minidump_add_region`、`msm_minidump_enabled`（来自 `minidump.ko`），后者的依赖闭包含 smem、qcom_dma_heaps、mem_buf_dev、gh_*（Gunyah）、qcom-scm 等。【确认】（vendor_boot `modules.dep`）
- QEMU 里装不上：`gh_rm_heap_manager.ko` init 返回 -EINVAL，之后 `mem_buf_dev`、`qcom_dma_heaps`、`minidump` 逐级 "Unknown symbol"，最终 `qcom_ipc_logging: Unknown symbol msm_minidump_enabled / msm_minidump_add_region`。【确认】（`logs/p0-stock-boot-b2-ipc-logging.log`）
- **必须用桩**。copro_pcie 只用三个函数（原型见公开 `ipc_logging.h`）：`void *ipc_log_context_create(int max_num_pages, const char *modname, uint32_t feature_version)`、`int ipc_log_context_destroy(void *ctxt)`、`int ipc_log_string(void *ilctxt, const char *fmt, ...)`。

### 7.6 pci-msm-drv.ko
见 §8。

## 8. 真 pci-msm-drv.ko 能否只当符号提供者

加载层面【确认】：
- 它从其他模块导入 13 个符号：crm-v2（5 个 `crm_*`）、pinctrl-msm（`msm_gpio_mpm_wake_set`）、pcie-pdc（`pcie_pdc_cfg_irq`）、clk-qcom（`qcom_clk_dump`）、rproc_qcom_common（`qcom_register_early_ssr_notifier`、`qcom_unregister_ssr_notifier`）、qcom_ipc_logging（3 个）。其中 crm-v2、clk-qcom、rproc_qcom_common 都再依赖 qcom_ipc_logging → minidump → …，而这条链在 QEMU 里已证实装不上（§7.5）。
- init 本身不碰硬件（除非给了模块参数 `pcie_sm_regs`）：建 debugfs `pci-msm/*`、注册 PCI driver `pci-msm-rc`、建 workqueue、注册 platform driver（compatible `qcom,pci-msm`）。注意它的 PCI ID 表是"**任意厂商、class = 0x060400**"，即匹配所有 PCI-PCI 桥；probe 发现总线没有 msm 私有数据就打 "Skip probe as platform device not registered." 返回 -ENODEV。

调用层面：设备在 QEMU 通用 ECAM 主桥下时，`bus->sysdata` 是 `struct pci_config_window`，其 `priv` 为 NULL（主线 `pci_generic_ecam_ops` 没有 `.init`）；原厂模块用 `pdev->bus->sysdata->priv` 找 RC（偏移 +0x10 → +0xe8 → +0xc8），或用全局指针数组 `msm_pcie_dev[rc_idx]`（5 项，RC probe 前全是 NULL）。逐个结果【确认】：

| 函数 | 在通用 ECAM 主桥 + RC 未 probe 时的行为 |
|---|---|
| `msm_pcie_register_event` | 打 "PCIe: did not find RC for pci endpoint device." 返回 **-ENODEV** → copro_pci_probe 失败（.text 0xe00c、0xe118） |
| `msm_pcie_deregister_event` | 同样找不到 RC，返回 -ENODEV（无害） |
| `msm_pcie_pm_control` | 返回 -ENODEV（.text 0xc434 → 0xc728） |
| `msm_pcie_err_handler_register` / `unregister` | 只操作全局链表，**正常工作**，返回 0 |
| `msm_pcie_get_link_status` | 与 RC 无关：读上游桥 `PCI_EXP_LNKSTA` 的 bit13（DLLLA）；没有上游桥或读到 0xffff → -ENODEV |
| `msm_pcie_do_recovery` | 取恢复锁时找不到 RC → 立刻返回 4（DISCONNECT），不调任何回调 |
| `msm_pcie_config_access(0, 0x100b, x)` | `msm_pcie_dev[0]` 为 NULL，直接对 NULL+0x424 取自旋锁 → **空指针 oops** |
| `msm_pcie_remove_ep(0, 0x100b)` | 日志宏对 NULL 做了判断，但随后仍读 NULL+0x15d0 → **空指针 oops** |
| `msm_pcie_rescan_ep(0, 0x100b)` | 有 NULL 检查：打 "RC0: has not been successfully probed yet" 返回 -ENODEV |

结论：**用桩**。真模块既装不上，装上也会让 probe 失败，并在 shutdown 路径（`copro_pci_shutdown` 必调 `msm_pcie_config_access`）崩溃。

真模块里与仿真设计有关的事实【确认】：`msm_pcie_rescan_ep` 把设备号 0x100b 映射到交换机下行口 `02:02.0`（0x110e → `02:01.0`，WLAN），经交换机 I2C ops 翻转该口 PERST、等待 100 ms、打开下行链路，然后 `pci_rescan_bus()`；`msm_pcie_remove_ep` 反向操作并 `pci_stop_and_remove_bus_device_locked()`；`msm_pcie_config_access` 只是置一个"允许对 copro 做配置访问"的标志。

## 9. 汇总：在 QEMU virt（通用 ECAM 主桥）上让 copro_pcie probe 成功的最小环境

| 类别 | 项 | 要求 | 标记 |
|---|---|---|---|
| DT | platform 节点 | `compatible = "bytedance,copro-platform"`，挂在能生成 platform 设备的总线下；别的属性都不需要 | 【确认】 |
| DT | `interconnects` | **不要写**（没有 provider） | 【推断】 |
| DT | `copro_wake-gpio` | 可省（代价：每次开机一条 KERN_EMERG "Failed to find wakeup gpio!"） | 【确认】 |
| DT | PCI 设备子节点 | 可省。若写：`memory-region` 指向 `shared-dma-pool`+`reusable`（真机 32 MiB、4 MiB 对齐、4 GiB 以下）可得到专属 CMA；**不要**写指向 `qcom,iommu-dma = "fastmap"` 节点的 `qcom,iommu-group` | 【确认】 |
| DT | `bytedance,copro-pm` 节点 | copro_pcie 不需要；上层（copro_liteipc 等）需要 | 【确认】 |
| DT | `hmd_power_manager` 节点 | 不需要 | 【确认】 |
| 真模块 | bd_event、trace_console、hmd_pm、copro_pm | 原样加载，顺序在 copro_pcie 之前 | 【确认】 |
| 桩 | qcom_ipc_logging | `ipc_log_context_create` 返回任意非 NULL 句柄；`ipc_log_string` 不可睡眠（会在中断上下文被调用）、要容忍 NULL 句柄；`ipc_log_context_destroy` 返回 0 | 【确认 + 推断】 |
| 桩 | pci-msm-drv | 十个函数按 §6；最低要求：`register_event` 与 `err_handler_register` 返回 0，`config_access` 不崩溃 | 【确认】 |
| 桩构建 | — | 必须带 kCFI 前导（module init 由内核间接调用并校验，`CFI_PERMISSIVE` 关闭）、vermagic 与导入 CRC 匹配原厂内核 | 【推断】（属模块构建任务） |
| 主机 | 中断控制器 | MSI 域支持 multi-MSI：GICv3+ITS 或 GICv2m 均可 | 【确认】（主线源码；原厂内核两种配置都能启动见 `logs/p0-stock-boot-01-matrix.log`） |
| 端点 | ID | `1e93:100b`（或 `15b3:101f`）；class 任意 | 【确认】 |
| 端点 | BAR0 | 内存 BAR，≥ 0x9000（建议 0x10000）；建议 64 位 | 【确认下限；类型为推断】 |
| 端点 | BAR2 | 内存 BAR，≥ 0x4000 | 同上 |
| 端点 | BAR4 | 内存 BAR，0x8000000（128 MiB） | 同上 |
| 端点 | MSI 能力 | Multiple Message Capable = 5（32 向量）；不需要 MSI-X | 【确认】 |
| 端点 | 其他能力 | PM 能力（D3hot/D0，驱动忽略失败）、PCIe 能力：可选 | 【推断】 |
| 寄存器 | BAR0+0x5100+n*0x200（n=0…31）处的 8 个 iATU 寄存器 | 可读写存储，读回 = 上次写入；复位值任意（驱动先清使能位） | 【确认】 |
| 寄存器 | BAR0+0x8104、0x8304、…、0x8f04 | 容忍"读、清 bit31、写回、再读" | 【确认】 |
| 寄存器 | BAR4+0x420238 / +0x420240 | 仅 PM 测试需要：见 §3.5 | 【确认】 |

probe 成功时可在内核日志里看到的标志串（验收用）【确认字符串存在；出现顺序按代码路径推断】："copro_init++"、"Mapping BAR 0/2/4"、"BAR %u: phys …"、9 条 "inbound region[i] (base:…, target:…, sz:…)"、"Copro PCI error recovery initialized"、"early return, pcie is not stalled"、"copro PCI driver probed successfully."、"--: Platform driver probed successfully."，以及 bd_event 线程的 "bevent_mgr[copro_bevent] map event order 1 1 0"。
最小环境下预期出现、但**不致命**的告警【确认字符串与路径】："Failed to find wakeup gpio!"（无 `copro_wake-gpio`，KERN_EMERG）、"Failed to init reserved mem device, err = -22"（PCI 设备没有 of_node 时主线函数返回 -EINVAL；有节点但无 `memory-region` 时是 -19）、"pdev device of_node is NULL!"（没有 `qcom,iommu-group`）。
失败特征串："Failed to register MSM PCI event, err = %d"、"Failed to get enough MSI vectors (32), available vectors = %d"、"fail to alloc IRQ vector"、"copro dev map err[%d]"、"copro dev init err handler err[%d]"、"copro dev register copro pm err[%d]"。

### 附：ctx（0x218 字节，platform probe 分配）的字段偏移

供对照反汇编用【确认偏移；字段名为本文所起】：

| 偏移 | 内容 |
|---|---|
| +0x000 | platform `struct device *` |
| +0x008 | icc 路径 |
| +0x010 / +0x011 | icc 使能（缺省 1）/ icc 已投票 |
| +0x014 / +0x018 | wake GPIO 号 / 其 IRQ |
| +0x020 | `struct pci_dev *`（remove 时清 0） |
| +0x028 | 挂起时保存的 `pci_saved_state` |
| +0x030 | 链路状态：1 = 可用，0 = 已挂起 |
| +0x034 | ready：PCI probe 完成置 1，remove 置 0 |
| +0x038 / +0x039 | 正在处理 pm 挂起 / 正在 remove_ep |
| +0x040 / +0x048 | iommu domain 指针 / "S1 已启用"标志 |
| +0x050、+0x060 | `pci_lsm` dmabuf 链表、其互斥锁 |
| +0x090、+0x0a0 | 缓冲区链表、其互斥锁；+0x0d0 debugfs 目录 |
| +0x0d8 | `struct msm_pcie_register_event`（0x60 字节） |
| +0x138 | BAR 信息数组，每项 0x18：{物理起始, 虚拟基址, 长度}，下标 = BAR 号 |
| +0x1d0 | PM 握手寄存器基址（区域 11 的虚拟地址） |
| +0x1d8 | stall 标志 |
| +0x1e0 | 私有错误恢复结构（0x38 字节，§6） |

---

## 笔记更正（`re/lowlevel-notes.md`）

1. §3 "先把 16 个 region 的使能位清掉"：实际是 **32 个**（循环步长 0x200、总跨度 0x4000，.text 0x35ac–0x35d0），因此会越过区域表声明的 IATU 区（0x5000–0x7fff）碰到 PCIe_MAILBOX 区内的 0x8104…0x8f04。
2. §3 "CTRL2 置 bit13 后置 bit31"：bit13 是或进 **CTRL1**（+0x100）；CTRL2（+0x104）是先清 bit30、再置 bit31。另外还写了 UPPER_LIMIT（+0x120）。（.text 0x3690–0x36f0）
3. §1 把 `reg`（`smmu_iova_ipa`）列为 copro_pcie_dev 的资源：copro_pcie.ko 不读它；`memory-region`/`qcom,iommu-group` 在 PCI 设备节点上。
4. §3 末"经 SMMU 得到 IOVA"：分配走 `dma_alloc_attrs(&pdev->dev, …)`，DMA mask 32 位；有 IOMMU DMA 域时才是 IOVA，否则是物理地址。
5. §4 "MSI…pci_alloc_irq_vectors"：精确值是 min = max = 32、仅 MSI。
6. 任务说明里"reg 被描述为 SMMU IOVA 区、由 probe 消费"的假设不成立（同第 3 条）。

区域表（§2）与 9 个窗口的数值（§3 表）核对无误。

---

## (A) 设备模型必须满足的条件

按驱动访问顺序：
1. 配置空间：ID `1e93:100b`；BAR0/2/4 为内存 BAR（尺寸见 §9）；MSI 能力宣告 32 向量。【确认】
2. 接受标准使能序列：memory space enable、bus master enable；之后 PCI core 保存配置空间。模型的 DMA 与 MSI 应以 bus master 为前提（QEMU 的 `pci_dma_*`/`msi_notify` 本来如此【推断】）。
3. BAR0 始终可访问，且不依赖 inbound iATU 0–31（驱动一上来就把这 32 个都关掉）。【确认驱动行为；"始终可访问"为推断】
4. BAR0+0x5000 起实现 DW unroll iATU inbound 寄存器堆（至少 32 个区域的 CTRL1/CTRL2/LOWER_BASE/UPPER_BASE/LIMIT/LOWER_TARGET/UPPER_TARGET/UPPER_LIMIT），可读写、读回即写入值。【确认】
5. 容忍 BAR0+0x8104…0x8f04 的读-改-写（清 bit31）。【确认】若 PCIe_MAILBOX 是 PL320 邮箱（见 `docs/p0-dep-copro_liteipc.md`），0x8104 即 4 号邮箱的 DSET，回写已置位的值没有效果；模型在这些偏移上不要产生副作用即可。【推断】
6. 按写入的 base/limit/target 实现"地址匹配"翻译：落在 `[base, limit]` 的总线地址 A → Vivian 地址 `target + (A − base)`；CTRL2 bit31 = 0 的区域不翻译。base 是 BAR 的总线地址加偏移（真机与 QEMU virt 上 CPU 地址 = 总线地址）。9 个窗口的最终内容见 §3.3。想省事可直接按 BAR 内偏移硬编码该表，但那样无法发现 clean-room 驱动写错寄存器。【推断：设计建议】
7. probe 不读任何设备寄存器做判断，不需要"就绪"握手。【确认】
8. probe 结束后上层开始工作（MSI 申请、门铃、资源表等，见其他文档）。对端访问 AP 内存时使用 AP 写给它的 DMA 地址；无 IOMMU 时即 guest 物理地址，全部在 4 GiB 以下。【推断】
9. 仅当要测 PM：Vivian 0x4020_8238 —— 主机写 1 后在约 4 s 内读到 3，随后主机写 0xffffffff；Vivian 0x4020_8240 —— 可读写暂存寄存器（主机写 0xaabb 并期望读回）。链路恢复后配置空间必须可读（`pci_device_is_present`），驱动会重新 enable、恢复保存的配置空间（MSI 配置随之恢复，不重新申请向量）、开 bus master，并把第 4–6 步的 iATU 编程重做一遍。【确认】（.text 0x48b8）
10. 仅当要测唤醒/重枚举：需要一条接到 `copro_wake-gpio` 的上升沿中断，以及会 `pci_rescan_bus` 的 `msm_pcie_rescan_ep` 桩；P0 不需要。【确认】

## (B) 桩 / 环境需求

DT：见 §9 表。原厂内核 `CONFIG_OF_OVERLAY` 未开，节点必须在启动 DTB 里。【确认】（stock config）

桩 pci-msm-drv（语义）：
- `msm_pcie_register_event(reg)`：记下指针，返回 0。不必调用回调。
- `msm_pcie_deregister_event(reg)`：返回 0。
- `msm_pcie_err_handler_register(pdev, h)`：`h->dev = pdev`（真实现如此），记下，返回 0。
- `msm_pcie_err_handler_unregister(pdev)`：删除记录。
- `msm_pcie_pm_control(opt, busnr, user, data, options)`：返回 0（P0 不会被调用）。
- `msm_pcie_config_access(rc, id, allow)`：空操作（shutdown 路径必经，不能崩）。
- `msm_pcie_get_link_status(pdev, &up)`：`*up = true`，返回 0。
- `msm_pcie_do_recovery(pdev, state, cb)`：空操作，返回 4；要做故障注入时再按 §6 调 `h->error_detected` 等。
- `msm_pcie_remove_ep(rc, id)`：P0 返回 0 即可；要测复位流程时对该端点 `pci_stop_and_remove_bus_device_locked()`。
- `msm_pcie_rescan_ep(rc, id)`：P0 返回 0 即可；要测重枚举时 `pci_rescan_bus()`。
- 调用上下文：`register_event`、`err_handler_register`（probe）、`deregister_event`、`err_handler_unregister`、`pm_control`、`config_access`、`remove_ep` 在进程上下文；`get_link_status`、`do_recovery`、`rescan_ep` 在线程化中断里。都允许睡眠。【确认】

桩 qcom_ipc_logging：见 §9。`ipc_log_string` 的调用频率 = copro_pcie 的全部日志；会来自原子上下文。

原样加载的真模块：bd_event → trace_console → hmd_pm → copro_pm（原厂顺序 bd_event、hmd_pm、…、copro_pm、trace_console、copro_pcie，见 `stageA/logs/stock-dryrun-order.txt`）。

内核设施（原厂 config 均已具备）【确认】：`PCI_MSI`、`ARM_GIC_V3_ITS`/`ARM_GIC_V2M`、`PCI_HOST_GENERIC`、`DEBUG_FS`、`PM`、`INTERCONNECT`、`OF_RESERVED_MEM`、`DMA_CMA`（默认 16 MiB）、`IOMMU_API`（无 SMMU 驱动）、`GPIOLIB`/`GPIO_PL061`、`HOTPLUG_PCI_PCIE`。

需要知道的陷阱【确认】：
- `PANIC_ON_OOPS=y` + kCFI 非 permissive：任何空指针或 CFI 不匹配都是 panic。
- 同步 bevent 推送 60 s 无结果即 `panic()`（set_stall、remove、shutdown、copro_pm 的挂起/恢复都走同步推送）；消费者回调不能长时间阻塞。
- copro_pcie 的 module init 即使 platform driver 注册失败也返回 0。
- 关机/重启时 `pci_driver.shutdown` 会依次：`set_stall`（同步事件 4）→ `copro_pm_shutdown()` → `msm_pcie_config_access(0, 0x100b, 0)` → 同步事件 6 → 完整的 remove 流程。

## (C) 给洁净室驱动作者的行为规格

只描述外部可观察的行为。

设备识别与资源
1. 绑定 `1e93:100b`（原厂另认 `15b3:101f`）。
2. 打开 memory decoding 与 bus master；DMA mask 与 coherent mask 都是 32 位。
3. 使用 BAR0（控制寄存器）、BAR2（4 个 4 KiB 门铃页）、BAR4（128 MiB 共享窗口），整 BAR 映射。子区域划分见 `re/lowlevel-notes.md` §2（已核对）。

inbound 地址翻译（主机经 BAR0 直接编程端点的 iATU）
4. 寄存器位置：区域 n 的 inbound 块在 BAR0 + 0x5100 + n×0x200；块内 CTRL1 +0x00、CTRL2 +0x04、LOWER_BASE +0x08、UPPER_BASE +0x0c、LIMIT +0x10、LOWER_TARGET +0x14、UPPER_TARGET +0x18、UPPER_LIMIT +0x20。
5. 初始化与每次链路恢复后：先清除所有将要使用的区域的 CTRL2 bit31；再对 §3.3 表中的 9 个窗口写入 base（= BAR 总线地址 + 偏移）、target、limit（= base + size − 1），CTRL1 置 bit13，CTRL2 清 bit30 后置 bit31。原厂清 32 个区域；洁净室实现只需清它自己用的 9 个（清 24–31 号会写到邮箱区，没有必要）。【推断】
6. 主机不配置 outbound；端点访问主机内存的映射由端点固件自己负责。

中断
7. 只用 MSI，一次申请 32 个连续向量；每个向量的用途由上层协议定义。

主机内存共享
8. 供端点访问的缓冲区必须用该 PCI 设备做 DMA 分配/映射，交给端点的地址是 DMA 地址（32 位以内）。

电源握手（端点 CPUSS 控制页，经窗口 7 可见，Vivian 0x4020_8000）
9. 挂起前：向 +0x238 写 1，等待读到 3（原厂上限约 4–5 s），再写 0xffffffff；然后停 bus master、保存配置空间、进 D3hot、请求主桥断链。
10. 恢复：请求主桥建链 → 确认设备在线 → enable、恢复配置空间、开 bus master、重做第 5 步 → 向 +0x240 写 0xaabb 并读回校验（原厂失败不致命）。

生命周期事件（给子驱动）
11. 需要向子驱动广播：上线（probe 完成后）、下线（remove）、暂停 IO / 恢复 IO、关机。原厂的顺序约定：上线与恢复 IO 按优先级升序通知，下线、暂停 IO、关机按降序通知；子驱动也可在自己初始化时直接查询"设备是否已就绪"。
12. 链路异常：原厂靠一条独立的 wake GPIO 上升沿发现"端点重新起来/链路掉了"，再触发重枚举或错误恢复；frozen / linkdown 时调用一个由复位模块登记的回调。主线实现可用标准 AER / 热插拔 / `pci_error_handlers` 取代。【推断】

不需要复刻的原厂细节：interconnect 投票数值（200000/1000000 kB/s，平台相关）、ipc_logging/trace_console 日志通道、msm_pcie 私有事件注册、`pci_lsm_*` dmabuf 接口。

## 未解决

1. 真端点的配置空间细节：class code、revision、BAR 的真实大小与 32/64 位/prefetchable 属性、MSI 是否 64 位/带 per-vector mask、还有哪些能力。驱动不检查，静态分析得不到；需要真机 `lspci -vvv`。
2. iATU 是否真有 32 个 inbound 区域，以及 BAR0+0x8104…0x8f04（邮箱区内）被清 bit31 在真机上有无副作用（按 PL320 的 DSET 语义推断无副作用，未证实）。
3. `copro_iatu` 头部 +0x20 = 0x15（疑为 BAR 掩码）与 +0x628 = 0x900 的含义：无代码引用。
4. `copro_bevent` 事件 2、3 的本意（表里有、本模块不推送）。
5. `request_threaded_irq` 标志 0x200000 在原厂内核里是否就是主线的 `IRQF_COND_ONESHOT`（按主线头文件解码）。
6. `copro_pm_runtime_get_sync/put_sync` 的参数类型（CRC 0xbac0dc35 与 `int(void)` 的 0x7851be11 不同，函数体不使用参数）；`copro_buffer_unmap`、`copro_pci_config_access`、`msm_pcie_config_access`、`msm_pcie_err_handler_unregister` 的返回类型。
7. Vivian 侧 outbound iATU 覆盖的 AP 总线地址范围（真机应覆盖 IOVA 0xb0000000–0xefffffff；仿真模型如何映射属 P1 设计）。
8. `15b3:101f` 这个别名 ID 的来历。
9. 本文所有"可原样加载"的运行期证据来自兄弟任务的日志，且那次运行 DT 里没有 copro 节点：`copro_pm` 的 probe 路径、`copro_pcie` + 桩的整条 probe 路径尚无任何运行证据，需 P0 后续步骤实测。
