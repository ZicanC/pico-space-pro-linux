# copro_pcie / copro_liteipc 还原笔记（仅本地，不发布）

来源：`vendor_dlkm/copro_pcie.ko`、`copro_liteipc.ko`（AP 侧，带符号）。反汇编在 `low/`。

## 1. PCIe 设备

- Vivian 是 PCIe endpoint，ID `1e93:100b`（另有 `15b3:101f` 别名），控制器为 Synopsys DesignWare（有 PORT_LOGIC / iATU / HDMA）。
- AP 侧挂在高通 `msm_pcie` 根端口上（用到 `msm_pcie_pm_control`、`msm_pcie_register_event`、`msm_pcie_do_recovery` 等）。
- AP 设备树 `copro_pcie_dev`：`reg = <0 0xf0000000 0 0x10000>`（`smmu_iova_ipa`），`copro_wake-gpio = <&tlmm 0x40 1>`，interconnect `pcie_to_ddr`。

## 2. BAR 区域表（`copro_pci_space_info`，静态 22 项，用 `copro_pci_get_region(id)` 取）

返回 `{ void *virt; u64 phys; u32 size; }`，virt/phys = BAR 映射基址 + 偏移。

| id | 名字 | BAR | 偏移 | 大小 | Vivian 侧地址（经 inbound iATU） |
|---|---|---|---|---|---|
| 0 | PORT_LOGIC | 0 | 0x700 | 0x594 | DW 控制器寄存器 |
| 1 | HDMA | 0 | 0x4000 | 0x1000 | DW HDMA 寄存器 |
| 2 | IATU | 0 | 0x5000 | 0x3000 | DW iATU 寄存器 |
| 3 | PCIe_MAILBOX | 0 | 0x8000 | 0x1000 | |
| 4 | SCP_PLC | 2 | 0x0 | 0x1000 | 0x4000_0000 |
| 5 | A55_PLC1 | 2 | 0x1000 | 0x1000 | 0x4061_3000 |
| 6 | SH_PLC0 | 2 | 0x2000 | 0x1000 | 0x4080_0000 |
| 7 | SH_PLC1 | 2 | 0x3000 | 0x1000 | 0x4080_1000 |
| 8 | DSP_LOG | 4 | 0x0 | 0x20_0000 | 0x2_01c0_0000 |
| 9 | SENSOR_HUB_SRAM | 4 | 0x20_0000 | 0x2_0000 | 0x2040_0000 |
| 10 | SENSOR_HUB_DDR | 4 | 0x22_0000 | 0x20_0000 | 0x2_7fc0_0000 |
| 11 | CPUSS_CONTROl_REG | 4 | 0x42_0000 | 0x1000 | 0x4020_8000 |
| 12 | DFX | 4 | 0x600_0000 | 0x40_0000 | 0x2_1200_0000 |
| 13 | HDMA_LL_DESC_WR | 4 | 0x640_0000 | 0x8_0000 | 0x2_1240_0000 |
| 14 | HDMA_LL_DESC_RD | 4 | 0x648_0000 | 0x8_0000 | 0x2_1248_0000 |
| 15 | AP_A55_VIRTIO_RES_TBL | 4 | 0x650_0000 | 0x2000 | 0x2_1250_0000（= Vivian DT `vivian_pcie_rsc_tbl`） |
| 16 | AP_A55_VIRTIO_SM | 4 | 0x650_2000 | 0xffe000 | 0x2_1250_2000 |
| 17 | AP_SH_VIRTIO_RES_TBL | 4 | 0x750_0000 | 0x2000 | 0x2_1350_0000（= `sh_brpc_rsc_tbl`） |
| 18 | AP_SH_VIRTIO_SM | 4 | 0x750_2000 | 0x6fe000 | 0x2_1350_2000 |
| 19 | AP_SH_LITEQUEUE_SM | 4 | 0x7c0_0000 | 0x40_0000 | 0x2_13c0_0000（= `litequeue_buffer`） |

（id 12–19 由 inbound[8] 一个大窗口覆盖：BAR4+0x42_1000 → 0x2_0c42_1000，大小 0x7bd_f000，即 BAR4 基址对应 0x2_0c00_0000。
 DFX 0x2_1200_0000 正好是 Vivian 的 `v_uboot_shell`… `v_a55_console` 一串日志区；HDMA_LL_DESC_WR 落在 `ap_pcie` 区域。）

## 3. inbound iATU（`copro_iatu`，AP 经 BAR0+0x5000 直接写 endpoint 的 iATU）

`pci_iatu_init`：先把 16 个 region（寄存器 0x5104 + i*0x200）的使能位清掉，再按表写 9 个 inbound 窗口：
lower/upper base = BAR 物理地址 + 偏移，lower/upper target = Vivian 地址，limit = base + size − 1，
CTRL2 置 bit13（BAR match 模式之外的地址匹配）后置 bit31 使能（DW unroll iATU 布局）。

| # | BAR + 偏移 | → Vivian | 大小 |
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

outbound（Vivian → AP 内存）表为空：由 Vivian 自己配置（Vivian DT `vivian_iatu`）。
AP 给 Vivian 用的内存（vring、rpmsg 缓冲区、IPC 环）由 `copro_buffer_alloc` 从 AP 内存分配，经 SMMU 得到 IOVA。

## 4. IPC（copro_liteipc）

### 域 → 门铃区域（`.rodata+0x1a0`）

| ipc-domain（AP DT） | 节点 | PCIe 区域 |
|---|---|---|
| 1 | scp_ipc | 4 SCP_PLC |
| 2 | a55_ipc | 5 A55_PLC1 |
| 3 | sh_ipc | 6 SH_PLC0 |
| 4 | pcie_ipc（9 通道） | 3 PCIe_MAILBOX |
| 5 | sh_ipc1 | 7 SH_PLC1 |

### 寄存器模式（每通道 0x40 字节，基址 = 区域 virt + chan * 0x40）

| 偏移 | 含义 |
|---|---|
| +0x20 | 控制/状态：0 = 空闲，1 = 有消息（门铃），2 = 已 ACK |
| +0x24 … +0x3c | 7 个 u32 数据寄存器 |

发送（`copro_ipc_send_msg_non_block`）：
1. 读 +0x20，等于 1 表示对端没取走，最多重读 200 次，仍忙则返回忙（DT `busy-retry-*` 控制上层重试）。
2. 依次写数据到 +0x24…（最多 7 个 u32）。
3. 写 1 到 +0x20。

接收（MSI 中断 → `copro_ipc_rx_handler` → `copro_ipc_bar_recv`）：读 +0x24…，处理后 `copro_ipc_clear_ack` 写 2 到 +0x20；
发送方收到 tx-ack MSI（`copro_ipc_tx_ack_handler`）。

MSI：Vivian → AP 用普通 PCIe MSI（`pci_alloc_irq_vectors`），`copro_ipc_set_online` 给各通道分配 rx / tx-ack 向量，
常量里出现 20–28（每个域 3 个通道一组），其余由计算得出，精确对应关系待核。

### 内存模式（握手后切换）

- `copro_ipc_set_online` 用 `copro_buffer_alloc(0xc000)` 分配环形缓冲区，`copro_ipc_mem_handshake_thread` 通过寄存器模式把
  `msg_id / mem_size / ipc_chan_addr / element_size / element_cnt` 告诉对端，成功后打印 "ipc mem mode handshake successfully"。
- 环：头部 +0x04 element_cnt，+0x0c 读索引，+0x10 写索引；元素从 +0x40 开始，每个 32 字节。
- 发送：满（(w+1) % cnt == r）则失败；写 0 到 +0x20 → memcpy 到槽位 → dmb → w++ → 写 1 到 +0x20（门铃）。

## 5. 一次 LiteRPC 调用穿过的全部层

```
用户态 literpc_send
  → write(/dev/literpcN)                      [copro_literpc：去掉 8 字节地址头]
  → rpmsg_sendto(dst)                         [GKI virtio_rpmsg_bus：放入 512B 缓冲区，挂到 svq]
  → virtqueue_notify → master_virtio_notify   [copro_virtio]
  → copro_ipc_send_msg_non_block(tx_kick)     [copro_liteipc：写 A55_PLC1 通道寄存器 / 内存环 + 门铃]
  → PCIe 写 BAR2+0x1000+chan*0x40             [经 inbound iATU → Vivian 0x4061_3000]
  → Vivian 中断，从 AP 内存（经 Vivian outbound iATU）读 vring 和缓冲区
回程：Vivian 写回 rvq → 写 PLC + 发 MSI → copro_ipc_rx_handler → vring_interrupt → rpmsg 回调 → literpc_ept_cb → read()
```

## 6. 对基础层的含义

主线 Linux 上需要自己写的东西已经很具体：
1. 一个 PCI 驱动：认 `1e93:100b`，映射 BAR0/2/4，按上表写 9 个 inbound iATU 窗口，申请 MSI。（< 500 行）
2. 门铃/邮箱：可以写成主线 **mailbox 框架**的控制器驱动（每通道 0x40 字节寄存器，语义很简单）。
3. virtio transport：解析资源表、分配 vring、状态字节、用 mailbox 发通知。（可参考 remoteproc_virtio）
4. 其余（virtio_rpmsg_bus、rpmsg_char）用主线。

尚未覆盖、但启动前提必需的：
- Vivian 启动（`copro_boot` / `bootsrv`：经 HDMA 把镜像写进 Vivian、PMIC 上电、复位 GPIO）。没有这一步 Vivian 不会跑起来，上面的一切都无从谈起。
- PCIe 链路训练、电源（`copro_pm`、`hmd_pm`）、高通根端口的 PM 控制。
