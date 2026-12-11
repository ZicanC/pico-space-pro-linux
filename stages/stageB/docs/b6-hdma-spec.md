# 阶段 B6：HDMA 行为规格（给 QEMU 模型与 dw-edma glue 的实现者）

范围：Vivian PCIe 端点里的 Synopsys DesignWare HDMA 引擎——AP 能看见的那一部分——以及原厂 AP 侧模块 `copro_hdma.ko` 对它的用法。目的有三个：(1) 让 `vivian-ep` 把现在只有寄存器存储的 HDMA 区（`device-spec.md` §3.2）变成一个真会搬数据的引擎模型；(2) 让同一个模型既能被原厂 `copro_hdma.ko` 驱动，也能被主线 `dw-edma` 驱动；(3) 比较两者。

**本文是互操作规格，不是硬件手册。** 寄存器布局、链表元素格式、中断位、通道状态编码一律**按主线公开定义引用**，不在这里重抄：

- `drivers/dma/dw-edma/dw-hdma-v0-regs.h`：`struct dw_hdma_v0_ch_regs`、`struct dw_hdma_v0_ch`、`struct dw_hdma_v0_regs`、`struct dw_hdma_v0_lli`、`struct dw_hdma_v0_llp`，以及 `HDMA_V0_*` 位定义。
- `drivers/dma/dw-edma/dw-hdma-v0-core.c`：`enum dw_hdma_control`（LL 元素 control 字的位）、启动序列、中断处理、通道配置。
- `drivers/dma/dw-edma/dw-edma-core.h`：`EDMA_LL_SZ`、`enum dw_edma_dir`、`EDMA_ST_*`、`EDMA_REQ_*`。
- `include/linux/dma/edma.h`：`struct dw_edma_chip`、`enum dw_edma_map_format`、`DW_EDMA_CHIP_LOCAL`。

源码取自已验签的主线 6.12.58 tarball（`$WORK/stageA/cache/kernel/linux-6.12.58.tar.xz`）。下文凡说"与主线 X 相同"，即指实现者可以直接照主线那一处的定义写模型，不需要别的资料。

标记：【确】= 由原厂二进制的数据段 / 导入导出表 / 字符串，或由主线源码直接读出；【推】= 推断。

证据来源：原厂 `vendor_dlkm` 下的 `copro_hdma.ko` 及其使用者模块（导出 / 导入表、`.rodata` 里的静态配置结构、字符串）；Vivian 侧 5.10 内核镜像的符号表与设备树（`$WORK/6.3.1-b19307/vivian/`）；`$WORK/re/boot-notes.md`、`re/lowlevel-notes.md`；主线 6.12.58 源码。没有真机，没有运行过原厂模块，本文不含反汇编、函数内部结构或厂商函数地址。

目录：§1 F5 裁定｜§2 模型要实现的引擎行为｜§3 原厂 AP 侧 ABI 与可观测时序｜§4 在配置 a 里加载 `copro_hdma`｜§5 主线 `dw-edma` 适配分析｜§6 原厂 / 主线对比测试场景｜§7 未知项

---

## 1. 对 `open-questions.md` F5 的裁定

**问题**：Vivian 写 AP 实例内存走 outbound iATU 直写，还是走 HDMA？

**裁定：两条路都在用，按用途分工。**【推（分工边界）/ 确（两条路都存在且各有使用者）】

| 用途 | 通路 | 证据 |
|---|---|---|
| IPC 内存模式的 6 个环、virtio vring 与 rpmsg 缓冲、LiteQueue AP 实例、资源表相关的小结构 | Vivian 侧 **outbound iATU 窗口 + CPU 访问**（`ioremap` 该窗口后普通读写） | Vivian 内核有独立的 iATU 驱动（设备树 `compatible = "bytedance,dw_iatu"`，模块 `dw_iatu`），导出"按地址建映射""按 BAR 建映射""解除映射"三个符号；IPC、LiteQueue、virtio/brpc 从端这三条路径各自在收到 AP 给的地址后调用"按地址建映射"申请一个 outbound 区域，再把得到的窗口地址 `ioremap` 成普通内存使用【确】。窗口是从一个固定的 PCIe 从端地址池里按需分配的【确】 |
| 大块数据：启动镜像、ramdump、NV / rmtfs / mesh 的文件数据、日志缓冲搬运 | **HDMA 引擎** | Vivian 侧有独立 HDMA 驱动（设备树 `compatible = "bytedance,dw_hdma"`，模块 `dw_hdma`，16 根本地中断线，字符设备 `/dev/hdma`，用户态 `libhdma.so`，方向名 `HDMA_DIR_H2D` / `HDMA_DIR_D2H`），并有保留内存区 `hdma_transfer`（V:0x2_10b0_0000，0x150_0000）作为搬运暂存区【确】；AP 侧 `copro_hdma.ko` 的使用者是 `copro_boot`、`copro_ramdump`、`copro_nv`、`copro_rmtfs`、`copro_mesh`、`copro_test`，全是大块文件 / 镜像 / 转储通路【确】 |

进一步的分工细节：

1. **AP 远程编程 HDMA 的通道 0–2（写、读各 3 个）**【确】。原厂 `copro_hdma.ko` 内嵌了主线 `dw-edma` 的一个厂商分支，静态配置里寄存器块在 **BAR0+0x4000（0x1000 字节）**、写 / 读通道数各 **3**、映射格式 `EDMA_MF_HDMA_NATIVE`，链表内存在 **BAR4**（见 §2.2）。AP 对这些通道的编程全部是经 BAR0 的 MMIO 写，即主线所说的"remote eDMA/HDMA setup"（`DW_EDMA_CHIP_LOCAL` **不置位**）【确】。
2. **Vivian 本地编程其余通道**【推】。Vivian 的 HDMA 节点声明 16 根中断（8 通道 × 两方向），而 AP 只用到每方向 3 个通道，且 Vivian 自己有完整的 HDMA 驱动 + 字符设备 + 用户态库，说明两侧按通道号分工：AP 用 0–2，Vivian 本地用 3–7。原厂 AP 模块在通道分配时只在 `[0, wr_ch_cnt)` / `[wr_ch_cnt, wr+rd)` 两段里挑空闲通道，从不触碰更高的通道号【确】；它在 PM 恢复时会把"其余通道"标记成不可用而不是去重新编程它们【推】。
3. **Vivian 不用 HDMA 去写 AP 的 virtio / IPC / LiteQueue 结构**【推】。那三条路径在 Vivian 侧只调 iATU 映射，没有一条走 HDMA 提交接口；HDMA 的提交接口只被文件 / 日志 / 转储类代码和 `/dev/hdma` 的用户态使用者调用【确：调用关系；推：覆盖完全】。

**对仿真的后果**：`device-spec.md` §17 第 21 条（"Vivian 写 AP 内存的通路：模型直接 `pci_dma_*`"）对环 / vring / LiteQueue 这些用途**仍然正确**——真机那是 CPU 经 outbound 窗口访问，AP 看不到区别，模型直接 DMA 是等价的。B6 要补的是**另一条**路：AP 远程编程、由引擎执行、完成后发 MSI 的那条，它在 AP 侧是**可观测的寄存器 + MSI 契约**，必须按本文 §2 实现。

---

## 2. 模型要实现的寄存器映射与引擎行为

### 2.1 寄存器块的位置与布局

| 项 | 取值 | 依据 |
|---|---|---|
| 寄存器块位置 | **BAR0 + 0x4000，长 0x1000**，不经 iATU（BAR0 直通） | 原厂区域表 id 1 "HDMA"【确】`re/lowlevel-notes.md` §2、`device-spec.md` §2；原厂模块静态配置里的寄存器块 BAR / 偏移 / 长度与之逐项一致【确】 |
| 块内布局 | **与主线 `struct dw_hdma_v0_regs` 完全一致**：通道 n 占 `n·0x200`，前 0x100 是写方向（`struct dw_hdma_v0_ch_regs` 的 `wr`），后 0x100 是读方向（`rd`）；每个方向的字段偏移、名字、宽度与 `struct dw_hdma_v0_ch_regs` 相同 | 原厂模块按通道号 `<<9`、读方向再 `+0x100` 定址，并用与主线同名的字段偏移访问 `ch_en`/`doorbell`/`llp`/`cycle_sync`/`transfer_size`/`sar`/`dar`/`control1`/`ch_stat`/`int_stat`/`int_setup`/`int_clear`/`msi_stop`/`msi_watermark`/`msi_abort`/`msi_msgdata`【确】；0x1000 / 0x200 = 8 个通道，与主线 `HDMA_V0_MAX_NR_CH` 一致【确】 |
| 位定义 | **与主线 `HDMA_V0_*` 宏一致**（停止 / 中止中断屏蔽位与使能位、`LINKLIST_EN`、消费者 cycle 位与状态位、门铃启动位、通道状态掩码） | 原厂模块写入的常量与主线同名宏的取值一一对应【确】 |
| 通道状态编码 | **与主线 `dw_hdma_v0_core_ch_status()` 一致**：`ch_stat` 低 2 位，1 = 进行中，3 = 完成，其他 = 错误 | 原厂模块的判断分支与主线同形【确】 |
| 相对主线的偏差 | **未发现偏差**。字段集合、偏移、位语义、通道跨距、最大通道数全部相同【确】 | — |
| 复位值 | 不可得；模型取全 0（沿用 `device-spec.md` §3.2 的现状）【推】 | 见 §7 |
| 未列字段（`prefetch`、`handshake`、`watermark_en`、`qos`、`func_num`、`msi_watermark`、填充区） | 原厂 AP 侧从不写（`msi_watermark` 除外，见 §2.5），模型按**存储语义**处理即可：读回 = 最后写入，无副作用，进 transcript | 原厂模块的字段使用集合【确】 |

**AP 可见范围的边界**：8 个通道 × 2 方向的寄存器全都在这 0x1000 里，AP 物理上**能**读写全部 16 组。但按 §1 的分工，通道 3–7 由 Vivian 本地编程；AP 写它们属于越界行为。模型的处理建议【推：设计】：仍按正常引擎语义执行（真机硬件不会按通道号做访问控制），但对 3–7 的任何 AP 写记一行诊断 `X hdma ap-wrote-local-chan ch=n dir=…`，这样 clean-room 驱动一旦误用立刻在差分里现形。

### 2.2 链表内存与数据区

| 项 | 取值 | 依据 |
|---|---|---|
| LL 区（写方向通道 0/1/2） | **BAR4 + 0x640_0000 / 0x640_8000 / 0x641_0000，每个 0x8000** | 原厂模块静态配置【确】。与区域表 id 13 `HDMA_LL_DESC_WR`（BAR4+0x640_0000，0x8_0000，→ V:0x2_1240_0000）一致：表项是 0x8_0000 的大区，三个写通道各取其中一段【确】 |
| LL 区（读方向通道 0/1/2） | **BAR4 + 0x648_0000 / 0x648_8000 / 0x649_0000，每个 0x8000** | 同上；对应区域表 id 14 `HDMA_LL_DESC_RD`（→ V:0x2_1248_0000）【确】 |
| LL 区的归属 | **Vivian 内存**（经 inbound iATU 窗口 4…8 中覆盖 BAR4 的那个翻译到 V:0x2_124x_xxxx），不是 AP 内存 | 区域表与 iATU 参考表【确】`device-spec.md` §2、§3.3。因此 AP 写 LL 元素 = 对 BAR4 的 MMIO 写 → 落到模型 `vspace` 的 RAM（`device-spec.md` §4 已有 `0x2_1240_0000` 起 0x10_0000 的 RAM 区）【确】 |
| 引擎取 LL 的地址 | `llp` 寄存器里是 **Vivian 侧物理地址**（V 地址），不是 AP 总线地址 | 原厂把 LL 区的"paddr"按 PCIe 总线地址换算后写入 `llp`，而该总线地址经 inbound 窗口就是 V:0x2_124x_xxxx；§2.6 给出模型该怎么解释它 |
| 每通道 LL 元素上限 | `0x8000 / EDMA_LL_SZ − 1` = **1364** 个数据元素（第 1365 个槽位留给链接元素），与主线 `dw_edma_channel_setup()` 的 `ll_max` 计算一致 | 主线源码 + 原厂区域大小【确】 |
| 数据区（`dt_region_*`） | 原厂静态配置里残留着主线示例驱动的 BAR2 取值（0x80_0000 起若干 2 KiB 块），**AP 侧代码路径不使用**：真实数据的两端地址来自每次传输的参数（§3） | 原厂静态配置与调用路径【确】。模型**不要**为"数据区"实现任何特殊语义 |
| LL 元素格式 | **与主线 `struct dw_hdma_v0_lli`（数据元素）和 `struct dw_hdma_v0_llp`（链接元素）一致**；control 字的位与 `enum dw_hdma_control` 一致；链表的组织方式（若干数据元素 + 一个带"链接 + 结束"标记的链接元素、chunk 间交替翻转 CB 位）与主线 `dw_hdma_v0_core_write_chunk()` 一致 | 原厂写 LL 的字段顺序、宽度（control 与长度 32 位、两个地址 64 位）、控制位取值与主线同形【确】 |

### 2.3 方向语义（从 AP 看）

HDMA 在端点里，由 AP 远程编程，所以适用主线 `dw_edma_device_transfer()` 注释里的**"inverted logic"**（`DW_EDMA_CHIP_LOCAL` 不置位）。对模型而言只需记住两条：

| 引擎通道方向 | 数据流向 | `sar`（源） | `dar`（目的） |
|---|---|---|---|
| **写**（`EDMA_DIR_WRITE`，寄存器块每通道的前 0x100） | Vivian → AP（引擎向 PCIe 上游发写事务） | **Vivian 侧地址**（V 地址空间） | **AP 侧总线地址**（AP 给出的 DMA 地址 / IOVA） |
| **读**（`EDMA_DIR_READ`，每通道的后 0x100） | AP → Vivian（引擎向上游发读事务，把数据搬进 Vivian） | **AP 侧总线地址** | **Vivian 侧地址** |

LL 元素里的 `sar`/`dar` 同理。**地址空间不对称是这个模型最容易写错的地方**：同一个链表元素里一个地址属于 `vspace`（模型内部地址空间，`device-spec.md` §4），另一个属于 AP 的 PCI 总线地址空间（QEMU：`pci_dma_*`）。

原厂 ABI 的方向参数与引擎通道的对应（§3.1）：`dir = 1`（AP→Vivian，"写进 Vivian"）用**读**通道；`dir = 2`（Vivian→AP，"从 Vivian 读出"）用**写**通道【确】。这与上表自洽，也与主线 inverted logic 下 `EDMA_DIR_READ ↔ DMA_MEM_TO_DEV`、`EDMA_DIR_WRITE ↔ DMA_DEV_TO_MEM` 的映射一致【确：原厂通道选择范围与 slave 配置的方向取值；确：主线映射】。

### 2.4 一次传输的执行语义

模型对某通道某方向观察到**门铃位被写 1** 时开始执行。启动前 AP 已经写好的状态（序列见 §3.2，与主线 `dw_hdma_v0_core_start()` 的写序列相同）：

1. **取链表**：从 `llp`（V 地址）读第一个 24 字节元素。按 `control` 位解释：数据元素 → 用 `transfer_size`、`sar`、`dar` 搬一段；链接元素 → 跳到它给出的指针继续（主线 `DW_HDMA_V0_LLP`）；带"结束"标记（主线 `DW_HDMA_V0_TCB`）的链接元素表示本 chunk 结束。
2. **搬数据**：按 §2.3 的方向，一端用 `vspace` 访问、另一端用 `pci_dma_*`。建议按元素逐个搬，并对每个元素记一行 `D hdma xfer ch=n dir=wr|rd sar=… dar=… sz=…`（地址按 `device-spec.md` §14 的符号化规则处理），整个传输结束再记一行汇总。
3. **非链表模式**：`control1` 的 `LINKLIST_EN` 位为 0 时，参数直接来自 `transfer_size`/`sar`/`dar` 三组寄存器，不读链表。原厂 AP 路径**只用链表模式**【确】，但模块里同时存在一套非链表的启动实现【确】，是否在某条路径上被启用未定（§7）。模型应**两种都实现**：非链表模式是单元素传输，代价很低，而且 Vivian 本地通道（3–7）很可能用它【推】。
4. **完成**：把该通道该方向的 `ch_stat` 低 2 位置 3（完成），`int_stat` 置"停止 / 完成"位，然后按 §2.5 发 MSI。
5. **错误**：见 §2.7。

**传输大小**：单个 LL 元素的长度字段是 32 位；原厂每次调用上限由调用者决定（启动镜像的分段上限是 0x1900_0000 字节【确】`re/boot-notes.md` §6），`copro_hdma` 自己只拒绝长度为 0 的请求【确】。模型不设上限，但应对"跨出 `vspace` 已定义区域"和"AP 地址不在已知 DMA 范围"按 §2.7 记诊断。

**排队与并发**：每方向 3 个 AP 可用通道可以同时在飞。模型应按通道独立维护状态机（空闲 / 进行中 / 完成 / 错误），互不影响。真机是异步执行；模型在 BQL 下同步完成搬运、随后发 MSI 即可（与模型其它路径的做法一致），这会让完成延迟为 0，差异只体现在时序而非可观测内容【推】。

### 2.5 中断（完成 / 中止）

| 项 | 规格 | 依据 |
|---|---|---|
| 中断条目与掩码 | **与主线一致**：`int_setup` 的屏蔽位与"本地 / 远端 停止 / 中止 中断使能"位、`int_stat` 的停止位与中止位、`int_clear` 写位清除 | 原厂写入的常量与主线 `HDMA_V0_*` 对应【确】 |
| 远端中断使能 | 因为 `DW_EDMA_CHIP_LOCAL` 不置位，原厂在启动时**同时**打开本地与远端的停止 / 中止中断（即主线 `dw_hdma_v0_core_start()` 里非 LOCAL 分支那一支）【确】。"远端"这一支就是经 PCIe 发 MSI 给 AP【推】 | — |
| MSI 的地址与数据从哪来 | 每通道三个寄存器组：`msi_stop`（完成）、`msi_abort`（中止）各是 64 位地址，`msi_msgdata` 是消息数据；AP 在通道配置时写入，取值来自它为该通道申请的那个中断向量的**已缓存 MSI 消息**（主线 `dw_hdma_v0_core_ch_config()` 做同一件事）【确】 | — |
| 模型该怎么发 | **不要**自己去推算向量号。按 AP 写进 `msi_stop` / `msi_abort` / `msi_msgdata` 的地址与数据，向该地址写该数据（QEMU：对 `msi_stop` 地址做一次 4 字节 DMA 写，值为 `msi_msgdata`），并记 `D hdma msi ch=n dir=… kind=stop\|abort addr=… data=…`。这样原厂与主线驱动都自动正确，也顺带验证了它们写的值【推：设计，但这是硬件的真实行为模型】 | — |
| 落到哪个 AP 向量 | 由上面的地址 / 数据决定。原厂为 6 个通道各申请一个独立中断向量：向量索引 0、1、2 对应写通道 0–2，索引 3、4、5 被映射成**向量 5、6、7** 对应读通道 0–2【确：映射规则存在于模块的向量换算中；推：与通道的具体对应】。这些向量取自 `copro_pcie` 已申请的 32 个 MSI，与 `device-spec.md` §5.5 里 11–28 的 IPC 用途**不冲突**（0–10、29、30 原本标为未用）【确】 |
| `msi_watermark` | 原厂会写（与主线 `ch_config` 同形），但不打开 watermark 中断【确】。模型按存储处理 | — |
| 屏蔽与锁存 | 与 IPC 的 MSI 一样走 `device-spec.md` §1 的 MSI 发送规则与 §6.5 的模型自管 pending（HDMA 完成通知**不可丢**，所以不要给它加"过期丢弃"规则）【推：设计】 | — |

### 2.6 `llp` 与 `sar`/`dar` 的地址解释（模型实现要点）

- **`llp`**：AP 写进去的是 LL 区的 **PCIe 总线地址**（AP 侧算法：BAR4 的总线基址 + 区内偏移）。模型有两种等价做法：(a) 直接按当前 iATU 编程把这个总线地址翻译成 V 地址（与 AP 的普通 BAR4 访问走同一条翻译路径，`device-spec.md` §3.3），再去 `vspace` 读；(b) 认出它落在本设备 BAR4 内并直接换算到 `vspace`。**推荐 (a)**：它同时覆盖了"AP 把 `llp` 写错"的情形，错了自然产生 `X iatu-miss` 或读到 0，而不是模型内部断言。注意不能把它当作 AP 内存地址去 `pci_dma_*` 读——那会读到 AP 的 RAM（现有模型对"AP DMA 落在本设备 BAR"已有 `X pci dma-drop why=self-bar` 的保护，见 `p3-fixes.md` §11.1；这里是设备**自己**取描述符，不走那条路）。
- **Vivian 侧的 `sar`/`dar`**：直接是 V 地址，用 `vspace` 访问。落在 `vspace` 未覆盖处 → 按 `device-spec.md` §4 记 `X vmiss`，该元素按"搬了但源为 0 / 目的丢弃"处理【推：设计】。
- **AP 侧的 `sar`/`dar`**：PCI 总线地址，用 `pci_dma_*`。超出 AP RAM 或落在本设备 BAR 内 → 记诊断并丢弃该元素（复用 `self-bar` 那条规则的精神）【推：设计】。

### 2.7 错误情形

| 情形 | 模型行为 | 标记 |
|---|---|---|
| 门铃写 1 但 `ch_en` 为 0 | 不执行，记 `X hdma doorbell-disabled ch=n dir=…` | 【推：设计】真机行为未知（§7） |
| 链表模式但 `llp` 为 0 / 翻译不到 | 不搬数据，置中止状态：`ch_stat` 低 2 位置非 1 非 3，`int_stat` 置中止位，发 `msi_abort` | 【推：设计】 |
| 链表元素数超过 `ll_max` 仍未遇到结束标记，或链接元素指回自身形成环 | 设一个硬上限（建议 4096 个元素）后置中止并记 `X hdma ll-overrun` | 【推：设计】防模型自己死循环 |
| 某元素的地址不可访问（上面两条） | 跳过该元素，继续；整个传输仍按完成处理，但记诊断 | 【推：设计】 |
| 传输中 AP 写 `ch_en` = 0，或链路进入 `down` / `suspended`（`device-spec.md` §1） | 丢弃在飞传输，清通道状态，不发完成 MSI；链路周期结束时清掉该通道的 pending | 【推：设计】与现有链路周期语义一致 |
| AP 读 `ch_stat` / `int_stat` | 按当前状态返回；`int_clear` 写位清 `int_stat` 对应位 | 【确：主线语义】 |
| 中止中断的来源 | 本规格只在上面几种模型内部错误时产生；真机还有总线错误等来源（§7） | 【推】 |

---

## 3. 原厂 AP 侧的 ABI / API 与可观测时序

### 3.1 导出符号与语义

`copro_hdma.ko`（`depends = copro_pcie, copro_pm`）导出 8 个符号【确：导出表】。前 6 个是给其它 copro 模块用的搬运 API，后 2 个是内嵌 `dw-edma` 分支的 probe/remove 入口（只给模块自己的 PCI 上线 / 下线路径用，但也公开导出了）：

| 符号 | 原型（按调用点与用法还原）【推：原型细节】 | 语义 |
|---|---|---|
| `copro_hdma_state` | `int (void)` | 引擎是否已 probe 成功：1 = 可用，0 = 不可用。调用者典型用法是每 50 ms 轮询、最多 1 s【确】 |
| `copro_hdma_prepare` | `int (struct copro_hdma_cfg *)` | 申请一个通道并把 AP 侧缓冲映射好。入参结构里至少有：传输类型、**方向**（1 = AP→Vivian，2 = Vivian→AP）、AP 侧缓冲指针、Vivian 侧远端地址、长度、优先级 / 通道偏好（0xff = 任意）【确：字段集合与方向取值】。返回值 ≥ 0 是**通道令牌**（后续三个函数都用它），< 0 是错误 |
| `copro_hdma_remote_addr_update` | `int (int token, u64 remote_addr)` | 改写该通道的 Vivian 侧地址，用于同一映射下连续搬多段（`copro_test` 的分段测试这样用）【确】 |
| `copro_hdma_run` | `int (int token)` | 真正提交并**同步等待**完成；内部等待上限约 **5 s**【确：等待节拍数与 `CONFIG_HZ=250` 换算】。超时 / 错误时返回负值并停通道 |
| `copro_hdma_unprepare` | `void \| int (int token)` | 解除缓冲映射、释放通道 |
| `copro_hdma_send` | `int (struct copro_hdma_cfg *)` | = `prepare` + `run` + `unprepare` 的**同步**一体化接口。`copro_boot`、`copro_ramdump`、`copro_nv`、`copro_rmtfs`、`copro_mesh` 都只用这一个【确】 |
| `copro_dw_edma_probe` / `copro_dw_edma_remove` | `int (struct dw_edma_chip *)` | 内嵌 `dw-edma` 核心的 probe/remove（对应主线 `dw_edma_probe` / `dw_edma_remove`）【确：签名形态与调用点】 |

要点：

- **全部同步**。没有异步 / 回调形式的公开接口；`send` 返回时数据已搬完（或失败）。模块内部用 dmaengine 的 `tx_submit` + `issue_pending` + 完成等待实现【确】。
- **AP 侧缓冲**：由 `copro_pcie` 的 `copro_buffer_map(addr, size, dir)` 映射（支持内核 / vmalloc / 用户页；用户页用 `pin_user_pages`）【确】`p0-dep-copro_pcie.md` §2。所以 AP 侧的地址是 **sg 表里的 DMA 地址**，一次传输可能是多段 → 多个 LL 元素。
- **stall 门禁**：`prepare`、`run`、`send` 一开始都查 `copro_pci_get_stall()`，为真就直接返回失败并打印"pcie is stalled"【确】。这意味着 `psl_copro_testctl` 的 stall 开关（`driver-plan.md` §对照表）可以用来测失败路径。
- **最大尺寸**：接口本身不限；只拒绝长度 0【确】。
- **使用者与用途**【确：导入关系 + 字符串】：`copro_boot`（`/dev/cboot` 的 DMA ioctl，启动镜像与内核命令行搬运，方向两用）、`copro_ramdump`（Vivian 崩溃转储读出）、`copro_nv`（NV 数据）、`copro_rmtfs`（远端文件系统）、`copro_mesh`（网格数据）、`copro_test`（basic / parallel / performance / stress 四组 HDMA 用例 + `dma_perf`）。摄像头帧、日志这类**没有**走这条 AP 侧 API（Vivian 的日志搬运是它自己本地发起的，见 §1）。

### 3.2 一次 `copro_hdma_send` 在设备侧的可观测时序

下面是模型 / transcript 层面能看到的全部东西（AP 内部的 dmaengine 细节不可观测，不在契约里）。设通道令牌对应写方向通道 c（`dir = 2` 的情形），则按顺序：

1. **（上线时，一次性）** 读 / 写 `int_setup`、`int_clear`、`ch_en` 把 8 个通道两方向全部关掉——与主线 `dw_hdma_v0_core_off()` 的写序列完全相同【确】。注意它**对全部 8 个通道**做，包括 Vivian 本地的 3–7【确】，这是 §2.1 那条诊断规则要容忍的已知情形（原厂行为，不是错误）。
2. **（上线时，每通道一次）** 写 `msi_stop.lsb/.msb`、`msi_abort.lsb/.msb`、`msi_msgdata`——与主线 `dw_hdma_v0_core_ch_config()` 相同的 5 次写、相同顺序【确】。
3. **（每次传输，首个 chunk）** 往该方向的 LL 区（BAR4）写若干 24 字节数据元素 + 1 个链接元素；随后：`ch_en` ← 使能位；读 `int_setup`、改位、写回（打开本地 + 远端的停止 / 中止中断）；`control1` ← `LINKLIST_EN`；`llp.lsb`、`llp.msb` ← LL 区总线地址；`cycle_sync` ← 消费者 cycle 状态位 + cycle 位；**读一次 LL 区首字**（主线的 `dw_hdma_v0_sync_ll_data()` 哑读，用于把写刷到对端）；`doorbell` ← 启动位。顺序与主线 `dw_hdma_v0_core_start(first = true)` 完全一致【确】。
4. **（后续 chunk，仅当元素数 > `ll_max`）** 只写 LL 元素 + `cycle_sync` + 哑读 + `doorbell`（主线 `first = false` 分支）【确】。
5. **设备侧**：按 §2.4 搬数据 → 置状态 → 发完成 MSI。
6. **AP 中断处理**：读该通道该方向 `int_stat`；若停止 / 完成位置位 → 写 `int_clear` 清该位；若中止位置位 → 写 `int_clear` 清中止位。与主线 `dw_hdma_v0_core_handle_int()` 相同【确】。中断处理是线程化的（`request_threaded_irq`）【确】。
7. **失败 / 超时路径**：AP 会调 dmaengine 的 pause / terminate。在寄存器层面，主线 `dw-edma` 的 pause/terminate **只改驱动内部状态**、不写寄存器（下一次中断到来时才落实），所以这一步在 transcript 里**看不到额外的寄存器写**【确：主线实现】。原厂同形【推】。
8. **可选**：`ch_stat` 的读取。主线只在 terminate 的"假忙"判断里读它；原厂另有 dump / debugfs 路径会整块读通道寄存器【确】，但那要用户态去触发。

### 3.3 PM 与链路事件（会在 transcript 里出现的额外流量）

`copro_hdma` 向两个事件管理器注册消费者【确：注册名与掩码】：

| 注册名 | 管理器 | 掩码 / 优先级 | 行为 |
|---|---|---|---|
| `pcie_hdma_bevent` | `copro_bevent`（`copro_pcie`） | 事件 0、1、6；优先级 3 | 事件 1（上线）→ 跑内嵌 `dw-edma` 的 probe（即 §3.2 第 1–2 步的全部寄存器流量）；事件 0 / 6（下线）→ 等所有通道空闲后 remove |
| `pcie_hdma_pm_bevent` | `copro_pm_bevent`（`copro_pm`） | 事件 0、3；优先级 3 | 事件 0（挂起）→ 等通道空闲；事件 3（恢复）→ 重新下发每通道的 MSI 配置（§3.2 第 2 步）并把通道标回可用 |

因此：**加载 `copro_hdma` 会在 `copro_pcie` 上线事件之后产生一轮 HDMA 寄存器初始化流量**（第 1 步对 8 个通道 × 2 方向共 48 次写 + 第 2 步每通道 5 次写），这是配置 a 的 transcript 里最容易认出的 HDMA 指纹【推：条数由主线序列推算，未实跑】。挂起 / 恢复会再产生一轮第 2 步的流量【确：代码路径】。

---

## 4. 在配置 a 里加载 `copro_hdma`

### 4.1 依赖与前置

| 项 | 结论 | 依据 |
|---|---|---|
| 模块依赖 | `depends = copro_pcie, copro_pm`——两者**都已在配置 a 的模块表里**（`stock/boot/copro-modules.order`），且 `copro_hdma` 已经以 `#OPT` 形式列在表中（`copro_litequeue` 之后、`copro_virtio` 之前）【确】 | 模块表与 modinfo |
| **需要新写的桩** | **没有**。该模块的 80 个导入全部能解析：74 个来自原厂 Image 的导出，5 个来自 `copro_pcie`（`copro_buffer_map/unmap`、`copro_cons_register/deregister`、`copro_pci_get_pci_dev`、`copro_pci_get_stall`、`copro_pci_get_suspended`），2 个来自 `copro_pm`（`copro_pm_cons_register/deregister`）。拿 `out/modbuild/Module.symvers` 对全部导入做差集，结果为空【确】 | 导入表 × `Module.symvers` |
| 内核配置 | 需要 dmaengine 核心 + 虚拟通道（`dma_async_device_register`、`vchan_*`、`dma_get_slave_caps`、`dma_sync_wait`、`__dma_request_channel`）与 `pci_find_vsec_capability`、`get_cached_msi_msg`、`irq_get_irq_data`、`pcim_iomap_table`、`pcibios_resource_to_bus`、debugfs——原厂 GKI 全部具备【确】。主线侧内核（配置 b/c）已经打开 `CONFIG_DMA_ENGINE` / `CONFIG_DMA_VIRTUAL_CHANNELS`（`kernel/config.expect`、`kernel/stageb.fragment`）【确】 |
| **设备树** | **不需要任何 DT 片段**。模块 init 自己 `platform_device_register` + `platform_driver_register` 一对同名的 platform 设备 / 驱动（名字 `copro-pcie-hdma`），按**名字**匹配，不走 OF；modinfo 里没有 `alias=of:…`，模块也不读任何 DT 属性（没有 `of_*` 导入）【确】 |
| PCI 设备来自哪里 | 不自己注册 PCI 驱动，而是在 `copro_pcie` 的"上线"事件里向它要 `struct pci_dev`（`copro_pci_get_pci_dev`）【确】。所以**必须在 `copro_pcie` probe 成功之后加载**（或加载后等它上线；模块两种时序都能处理：probe 时若还没上线就只注册消费者，等事件 1）【确】 |
| BAR 映射 | 直接用 `pcim_iomap_table(pdev)`——复用 `copro_pcie` 已经做过的 `pcim_iomap`【确】。所以 BAR0 / BAR4 的映射已经存在，模型侧无需额外准备 |
| VSEC | 会调 `pci_find_vsec_capability(Synopsys, DMA)`。模型**没有**这个扩展能力（`device-spec.md` §1 的能力链里没有扩展能力）→ 模块打印"没找到 DMA 的 VSEC"并**继续使用静态默认值**（BAR0+0x4000、3+3 通道、HDMA native）【确：代码路径与默认值】。**这正是我们想要的**，不需要给模型加 VSEC |
| 加载到 QEMU 里实跑过吗 | **没有**。`p0-feasibility.md` §2 把 `copro_hdma` 标为"未测"【确】。本节是静态分析得出的加载方案 |

**模块表改法**：把 `copro-modules.order` 里的 `#OPT /fwfs/vendor_dlkm/lib/modules/copro_hdma.ko` 一行按既有约定去掉 `#OPT ` 前缀即可（该文件头部已经写明 `#OPT` 行由调用者重写）【确】。位置不用动：它已经在 `copro_pcie`、`copro_pm` 之后。

### 4.2 怎么从测试里触发一次传输

三条路，建议按这个顺序试：

1. **自写 GPL 测试模块（推荐）**。仿 `psl_copro_testctl` 的做法（未签名、只导入许可符号 + 未签名 vendor 模块的导出，`driver-plan.md` §对照表）：用 debugfs 或 sysfs 开一个写入口，收到参数后 `kmalloc`/`vmalloc` 一块 AP 缓冲，填好方向（1 或 2）、Vivian 侧地址、长度，调 **`copro_hdma_send()`**，把返回值打出来。Vivian 侧地址建议用 `hdma_transfer` 区（V:0x2_10b0_0000 起）——真机那就是搬运暂存区【确】；但要先确认模型的 `vspace` 覆盖了它（**当前不覆盖**，见 §7 与 §6.1）。先调一次 `copro_hdma_state()` 确认引擎已 probe。
   - 这是最小面：一个导出函数、一个缓冲、一个地址，就能跑完 §3.2 的整条时序。
   - 双向各跑一次（`dir = 1` 用读通道、`dir = 2` 用写通道），再跑一次分段的（`prepare` → 多次 `remote_addr_update` + `run` → `unprepare`）覆盖多 chunk / 多元素路径。
2. **借原厂的薄使用者**。`copro_nv`、`copro_mesh` 只依赖 `copro_hdma`（不依赖别的 copro 模块），各自提供一个字符设备 ioctl，把用户态给的地址 / 长度转成一次 `copro_hdma_send`；用户态缓冲走 `copro_buffer_map` 的 `pin_user_pages` 路径【确】。好处是完全不写新内核代码、走的是真实原厂路径；代价是要先搞清它们的 ioctl 号与参数结构（本任务没分析）。
3. **`copro_test`**。里面现成有 basic / parallel / performance / stress 四组 HDMA 用例和 `dma_perf`，由 debugfs 触发【确】。覆盖面最大，但它还依赖 PCIe 链路训练、ASPM、L1ss 等在 QEMU 里不存在的东西（字符串里有"EP not include L1ss cap"之类的检查），很可能大部分用例直接失败；并且它导入 `copro_pci_get_region` 等更多符号。**不建议作为第一步**。

**验收点**（不依赖 payload 内容，看 transcript 即可）：加载后出现 §3.2 第 1–2 步的初始化流量 → 触发一次传输后出现 LL 区写入 + 启动序列 + `doorbell` → 模型发完成 MSI → AP 读 `int_stat` 并写 `int_clear`。再加一条：AP 侧返回值为 0 且搬运的数据内容正确（测试模块自己校验，或在 Vivian 侧用现有的 `vspace` 读回钩子比对）。

---

## 5. 主线 `dw-edma` 适配分析

### 5.1 `dw-edma` 核心（`dw-edma-core.c` + `dw-hdma-v0-core.c`）

**结论：可以直接用，不需要改核心。** Vivian 的 HDMA 从 AP 看就是一个标准的、远程编程的 HDMA v0 native 实例（§2.1 没有发现任何偏离主线定义的地方）。原厂模块本身就是这套核心的一个厂商分支，连启动序列、中断处理、通道配置的寄存器写序列都与主线逐条相同（§3.2）【确】。

### 5.2 `dw-edma-pcie.c`（PCI 外壳）：期望 vs 现实

| `dw-edma-pcie` 的期望 | Vivian / 配置 a-c 的现实 | 满足？ |
|---|---|---|
| PCI ID 匹配 `PCI_DEVICE_DATA(SYNOPSYS, EDDA)` | 端点是 `1e93:100b`（另有别名 `15b3:101f`）【确】 | **否**，要加 ID 表项 + 自己的 `dw_edma_pcie_data` |
| 自己 `pcim_enable_device` + `pci_set_master` + `pcim_iomap_regions` 并成为该 PCI 功能的驱动 | 该功能已经被 `copro_pcie`（配置 a）/ `psl_vivian_pci`（配置 b、c）绑定，一个 PCI 功能只能有一个驱动【确】 | **否**，这是最硬的障碍：`dw-edma-pcie` 作为独立 PCI 驱动**永远绑不上** |
| 静态 `snps_edda_data`：寄存器 BAR0+0x1000/0x2000、`EDMA_MF_EDMA_UNROLL`、1 个中断、2+2 通道、LL 与数据区在 BAR2 | 实际：BAR0+**0x4000**/0x1000、`EDMA_MF_HDMA_NATIVE`、3+3 通道、LL 在 **BAR4**（§2.1、§2.2）【确】 | **否**，需要一份自己的数据结构（内容就是 §2.1 / §2.2 两张表） |
| 可以从 Synopsys DMA VSEC 自动获得布局 | 模型没有该扩展能力；真机是否有未知（§7）。**而且**：`dw_edma_pcie_get_vsec_dma_data()` 只接受 legacy / unroll / **HDMA compat** 三种 map 值，**不接受 HDMA native**【确：主线源码】——所以 `EDMA_MF_HDMA_NATIVE` 只能来自静态 `driver_data`，VSEC 这条路本身就走不通 | **否**（不影响：静态给） |
| `pci_alloc_irq_vectors(pdev, 1, irqs, MSI\|MSIX)` 自己申请中断 | 32 个 MSI 已由父驱动一次性申请（min = max = 32）【确】`p0-dep-copro_pcie.md` §3.4；再申请一次会失败 | **否**，glue 必须复用父驱动的向量，不自己申请 |
| `chip->ops->irq_vector(dev, nr)` 把 eDMA 内部编号映射到 Linux irq | 可以满足：配置 b/c 的 B1 已经有 MSI 向量的所有权与分配接口（`psl_vivian_pci` 的 `..._msi_request`）【确】`driver-plan.md`；配置 a 的 `copro_pcie` 也有 `copro_pci_msi_request` | **是**（由 glue 实现这个回调） |
| `chip->ops->pci_address(dev, cpu_addr)` 把 CPU 地址换成 PCI 总线地址（给 LL 区的 `paddr` 用） | 可以满足；在 QEMU virt 上 CPU 地址 = 总线地址【确】`p0-dt.md` §6，但仍应老实用 `pci_bus_address()` / `pcibios_resource_to_bus()` | **是** |
| `nr_irqs ≥ 1`，且 `dw_edma_irq_request()` 会按通道数分摊中断 | 可满足。最省的做法是**只给 1 个向量**：主线在 `nr_irqs == 1` 时把全部通道挂到一个共用处理函数上【确：主线源码】，这样 glue 只需要向父驱动要 1 个向量 | **是** |
| `DW_EDMA_CHIP_LOCAL` 不置位（远程编程） | 正是如此（§1、§2.3）【确】 | **是** |
| LL 区可写、可读（哑读） | 是：BAR4 的那两块经 iATU 落到 Vivian RAM（§2.2）【确】 | **是** |
| dmaengine / virt-dma 可用 | 配置 b/c 的主线内核已打开；配置 a 的原厂 GKI 也有（§4.1）【确】 | **是** |

### 5.3 glue 的形态与工作量估计

**形态：不要用 `dw-edma-pcie`，写一个自己的小驱动调 `dw_edma_probe()`。** 两种挂法：

- **配置 b/c（主线驱动栈，推荐）**：在 `psl_vivian_pci`（B1）下再加一个 auxiliary 子设备 `…​.hdma`，子驱动在 probe 里填 `struct dw_edma_chip`（`dev`、`ops`、`nr_irqs`、`reg_base` = BAR0 映射 + 0x4000、`ll_wr_cnt`/`ll_rd_cnt` = 3、`ll_region_wr[0..2]` / `ll_region_rd[0..2]`（`vaddr.io` = BAR4 映射 + 偏移，`paddr` = BAR4 总线地址 + 偏移，`sz` = 0x8000）、`mf = EDMA_MF_HDMA_NATIVE`、`flags = 0`），然后 `dw_edma_probe(chip)`；remove 里 `dw_edma_remove()`。这完全贴合 B1 已有的"PCI 父设备 + auxiliary 子设备 + 提供者槽"结构（`driver-plan.md` §0、§2）【确】。
  - **估计：约 200–300 行 C**（数据结构 + 两个 `dw_edma_plat_ops` 回调 + auxiliary 样板 + 一个 dmaengine 客户端小壳子来发测试传输）。不需要改主线文件。
  - 依赖：内核要有 `CONFIG_DW_EDMA`（`dw_edma_probe` / `dw_edma_remove` 是 `EXPORT_SYMBOL_GPL`）。主线测试内核加一个 fragment 即可。
- **配置 c（原厂内核 + 自写模块）**：原厂 Image 的 `Module.symvers` 里**没有** `dw_edma_probe` / `dw_edma_remove`（只有原厂模块自己的 `copro_dw_edma_probe`）【确】，所以要把主线 `drivers/dma/dw-edma` 按外部模块从 ACK 源码编一份出来。它的导入集合与 `copro_hdma` 的那一部分相同（`vchan_*`、`dma_async_device_register/unregister`、`dma_async_tx_descriptor_init`、`tasklet_*`、debugfs、`devm_kmalloc`…），这些都在许可导入名单里【确：逐项在 `Module.symvers` 中可见】，所以未签名的 `dw_edma.ko` 应该能加载【推：未实际构建验证】。
  - **额外估计：`stock/modbuild` 里加一条外部模块构建**（源码是主线的，照 `p0-module-build.md` §的流程走），没有新代码。
- **"不可能"的情形**：没有。AP 完全能到达寄存器（BAR0 直通）、LL 区（BAR4 经 iATU）和中断（父驱动的 MSI 池），三样齐全。唯一被排除的是"直接用上游 `dw-edma-pcie` 模块原封不动地跑"。

**与原厂的行为差异预期**（给 §6 的比较打底）【推】：
1. 中断数不同（原厂 6 个向量，glue 建议 1 个）→ AP 侧写入 `msi_*` 寄存器的值不同、完成 MSI 落到的向量不同。这是**配置差异，不是协议差异**，比较时应按"MSI 向量号可映射"处理，或干脆让 glue 也申请 6 个向量以求逐位可比。
2. 上线 / 下线时机不同：原厂挂在 `copro_bevent` 事件 1/0/6 上，glue 挂在 auxiliary probe/remove 上 → 初始化流量在 transcript 里的位置不同。
3. 其余（关引擎序列、通道配置序列、启动序列、中断处理序列）应当**逐条相同**，因为原厂就是这套核心的分支（§3.2）。这正是 B6 值得做的地方：差异应该极少，一旦出现就说明某处理解错了。

---

## 6. 原厂 / 主线对比测试场景（同一个模型）

前置改动（都很小，但必须先做）：

### 6.1 模型侧前置

| # | 改动 | 理由 |
|---|---|---|
| M1 | 实现 §2 的引擎（HDMA 区从"存储"升级为"存储 + 语义"），新增 transcript 事件 `D hdma xfer`、`D hdma msi`、`X hdma *` | 本文主体 |
| M2 | 给 `vspace` 补上 Vivian 侧的搬运目标区。至少 `hdma_transfer`（V:0x2_10b0_0000，0x150_0000）要变成 RAM；LL 区（V:0x2_1240_0000 起 0x10_0000）**已经是 RAM**，不用动 | §4.2 要用；现有 `vspace` 表（`device-spec.md` §4）不含 `0x2_10b0_0000` |
| M3 | 新增钩子 `x-hdma-*`：读 / 写某通道寄存器、注入中止、把完成 MSI 延迟 N 毫秒、校验某段 Vivian 内存的内容 | 让测试能检查数据正确性与错误路径，而不只看寄存器 |
| M4 | 决定并写死"通道 3–7 由谁负责"的诊断规则（§2.1），并把原厂关引擎循环对 3–7 的写**排除**在诊断之外 | 否则配置 a 一上线就刷 10 行 `X` |

### 6.2 场景表

| 场景 | 配置 | 做什么 | 判定 |
|---|---|---|---|
| H1 加载冒烟 | a | 模块表放开 `copro_hdma`，启动，等上线 | 模块加载成功、probe 成功（日志有 probe 完成串）、transcript 出现 §3.2 第 1–2 步的初始化流量；其余模块的行为与现有 a 基线**无差异**（这是关键回归点：HDMA 上线不能扰动 IPC / virtio） |
| H2 单段写（AP→Vivian） | a / b | 测试模块对一块 4 KiB 连续 AP 缓冲、`dir = 1`、目标 `hdma_transfer` 调一次 `send`（b 用等价的 dmaengine 客户端） | 返回 0；transcript 有 1 个 LL 数据元素 + 1 个链接元素 + 启动序列 + `doorbell` + 完成 MSI + `int_clear`；用 M3 的校验钩子确认 Vivian 侧内容等于源 |
| H3 单段读（Vivian→AP） | a / b | 先用 M3 钩子把 Vivian 侧填成已知图案，再 `dir = 2` 搬回 AP，测试模块自己比对 | 同上，方向相反；确认 `sar`/`dar` 的地址空间没搞反（§2.3） |
| H4 多段（sg）传输 | a / b | 用 `vmalloc` 缓冲（必然多段）搬 64 KiB | LL 元素个数 = sg 段数 + 1；一次 `doorbell` 搬完；内容正确 |
| H5 多 chunk | a / b | 搬一块段数 > `ll_max`（1364）的缓冲 | 出现 ≥ 2 次 `doorbell`，每次之前都有 `cycle_sync` 写和哑读；CB 位按 chunk 交替（§2.2）；内容正确 |
| H6 双向并发 | a / b | 两个线程同时跑 H2 和 H3，各自占不同通道 | 两个通道独立完成，各发自己的 MSI；无交叉污染 |
| H7 三通道占满 + 排队 | a / b | 同方向起 4 个并发请求（只有 3 个通道） | 第 4 个等待而不是失败；全部完成 |
| H8 中止 / 错误路径 | a / b | M3 注入中止；另跑一次 `llp` 被改坏的传输 | AP 收到中止 MSI、读到中止位、写 `int_clear`；上层返回负值；不挂死 |
| H9 超时 | a | M3 把完成 MSI 延迟到 > 5 s | 原厂的 5 s 等待超时（§3.1）→ 返回负值 + 停通道；模型不残留在飞状态 |
| H10 stall 门禁 | a | 用 `psl_copro_testctl` 置 stall 后再 `send` | 立即失败，**没有任何** HDMA 寄存器流量 |
| H11 链路周期 / PM | a | 挂起 → 恢复；以及链路 down → up | 恢复后出现一轮通道配置流量（§3.3）；之后 H2 仍能成功 |
| H12 **原厂 vs 主线差分** | a vs b（同一模型、同一 payload 语义） | H2–H8 各跑一遍，按 `difftest/compare.sh` 的规则比较 transcript | 预期：寄存器写序列逐条相同（§5.3 第 3 条）；允许的差异只有 MSI 向量映射与初始化流量的位置（§5.3 第 1、2 条），每条都要进允许清单并写明理由 |
| H13 确定性 | a、b | H2–H5 各跑两遍 | 两遍逐字节相同（`-icount` 配方下） |

### 6.3 比较规则的建议

- `D hdma xfer` 行里的地址按现有 N3 符号化规则处理（AP 侧地址符号化成 DMA 池内偏移，Vivian 侧符号化成区域名 + 偏移），否则 `vmalloc` 的段地址会让两次运行不可比。
- `D hdma msi` 行把 `addr`/`data` 符号化（`addr` → `its`/`v2m`，`data` → 基值 + 向量号），与现有 `msi-cfg` 的处理一致（`device-spec.md` §14）。
- LL 元素个数、`doorbell` 次数按 N12 的计数类比较（允许批处理容差的那一类**不适用**：HDMA 的 chunk 数是确定的，应精确）。

---

## 7. 未知项

| # | 未知 | 影响 | 现在怎么办 | 怎么才能定 |
|---|---|---|---|---|
| U1 | **链表 cycle 位的真实语义**【确：这是未知】。主线每次启动都把消费者 cycle 状态位与 cycle 位一起写 1，LL 元素的 CB 位按 chunk 交替；硬件究竟如何用这两者判断"这条链表是新的"，公开资料没说清 | 多 chunk 传输（H5）的正确性。单 chunk 不受影响 | 模型实现成"门铃一响就从 `llp` 走到结束标记为止"，**不检查** CB / cycle 位，只把它们当存储；在 transcript 里记下读到的值 | 厂商资料；或真机上故意写错 CB 位看是否卡住 |
| U2 | 真机端点**是否有** Synopsys DMA VSEC，以及它报的 map 值 | 只影响"原厂会不会走 VSEC 分支"。模型无 VSEC → 走静态默认值，而默认值与真机一致（§4.1），所以行为相同 | 模型不实现 VSEC | 真机 `lspci -vvv -xxxx` |
| U3 | 通道 3–7 的实际归属，以及 Vivian 本地通道用链表还是非链表模式 | 模型要不要为 3–7 实现别的行为；§2.1 的诊断规则是否正确 | 按 §1 第 2 条的推断（AP 用 0–2，Vivian 用 3–7），两种模式都实现 | 真机 dump 整个 HDMA 块；或 Vivian 侧资料 |
| U4 | **Vivian 本地发起的 HDMA 用的 AP 侧地址从哪来**（谁告诉 Vivian 一个 AP 的 DMA 地址，经哪条消息） | 不影响 AP 侧契约（AP 看不到这些通道的编程）。但影响"Vivian 主动推数据给 AP"的建模 | 不建模；Vivian→AP 的数据推送仍按现有做法（模型直接 `pci_dma_*`） | Vivian 侧更深的静态分析；或真机抓 IPC |
| U5 | 全部 HDMA 寄存器的**复位值** | 只影响 transcript 里的读回值 | 全 0（沿用 `device-spec.md` §3.2） | 链路刚建立时 dump BAR0+0x4000 |
| U6 | 门铃写 1 但 `ch_en` = 0、`llp` = 0、长度 0、地址不可达时的**真实硬件行为** | §2.7 的错误语义是设计选择，不是观测 | 按 §2.7 实现，每条都记诊断，便于日后替换 | 真机故意错误编程（有风险） |
| U7 | `prefetch`、`handshake`、`watermark_en`、`qos`、`func_num`、`ch_arb_weight` 等 AP 不写的字段的作用 | 无（AP 不写，clean-room 驱动也不该写） | 存储语义 | 厂商资料 |
| U8 | 完成 MSI 的**真实延迟**与是否合并（同通道连续完成是否只发一次） | 时序保真度；H9 超时测试的真实边界 | 同步完成、每次都发 | 真机 trace |
| U9 | `copro_hdma` 在 QEMU 里**实际能否加载并 probe** | §4 的方案全部是静态推断 | 按 §4 试 H1；失败就从日志找缺口 | 跑 H1 |
| U10 | 未签名的主线 `dw_edma.ko` 在原厂内核上能否加载（配置 c） | 只影响配置 c 是否能参与 H12 | 先在配置 b 上做 H12；c 作为可选 | 按 `p0-module-build.md` 编一次试 |
| U11 | 单次传输的真实长度上限、对齐要求（Vivian 用户态库里有"架构 DMA 对齐"之类的查询接口【确：存在这样的接口名】，具体值未知） | 极大 / 非对齐传输的行为 | 不设限、不要求对齐 | 厂商资料；真机 |

---

## 8. 给实现者的最短路径

1. 先做 M1（只做链表模式 + 完成 MSI）+ M2 + 最小的 M3（内存校验钩子）。
2. 跑 H1：把 `copro_hdma` 放进配置 a 的模块表，确认能加载、probe、出初始化流量。**这一步会一次性验证本文 §2.1、§3.2、§4.1 的大部分推断**；如果这里就对不上，先别往下做。
3. 写 §4.2 第 1 条的 GPL 测试模块，跑 H2、H3，确认方向语义（§2.3）没反。
4. 补非链表模式与错误路径（§2.4 第 3 条、§2.7），跑 H4、H5、H8。
5. 再写 §5.3 的 glue，跑 H12。
