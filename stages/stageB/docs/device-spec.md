# vivian-ep 设备模型规格（P1）

范围：QEMU 设备 `vivian-ep`（PCIe 端点 + Vivian 侧远端服务）的完整行为规格。实现者只需读本文，不需要看原厂模块；本文的依据是 P0 各文档（`p0-dep-copro_pcie.md`、`p0-dep-copro_liteipc.md`、`p0-dep-copro_virtio.md`、`p0-dep-literpc-litequeue.md`、`p0-dt.md`、`p1-qemu-build.md`）、RE 笔记（`re/tracking*.md`）和 `pico-copro/difftest/sim.c`（copro-sim）。
标记：【确认】= P0 文档里有直接证据（文档已逐条引证），或本文作者在主线源码 / 日志里核对过；【推断】= 推理所得，或本文的设计选择（写明"选择"）。
记号：AP = QEMU 客体（运行原厂或自写驱动的内核）；`V:0x…` = Vivian 侧物理地址；`ap:<名>` = 设备从协议里学到的 AP DMA 地址（符号名见 §14）；`(d,c)` = liteipc 域 d 通道 c；`环 k` = liteipc 内存模式第 k 个环（1…6）；"模型"= 本设备。
时间一律指 `QEMU_CLOCK_VIRTUAL`。模型不得用主机时间或主机线程驱动任何客体可见行为（`p1-qemu-build.md` §6.3）。

---

## 0. 总体结构

```
 AP（客体）                      vivian-ep
 ─────────                      ─────────────────────────────────────────────────────────────
 cfg space  ───────────────────  PCI 外壳：ID、BAR、PM/MSI/PCIe 能力、命令寄存器（§1）
 BAR0 0x0000-0xffff ──(固定)───  DW 寄存器堆：PORT_LOGIC / HDMA / iATU / PCIe_MAILBOX（§3、§5）
 BAR2 0x0000-0x3fff ──┐
 BAR4 0x0-0x7ffffff ──┴─(iATU)─  Vivian 地址空间 V（§4）：PL320 块、CPUSS、DDR 各区
                                   │
 MSI 0..31 ◄───────────────────  IPC 引擎：寄存器模式 / 内存模式 / 握手（§5、§6）
 AP 内存（DMA）◄──────────────►  资源表 / virtqueue 设备端（§8、§9）
                                   │
                                 rpmsg 路由（§10）→ LiteRPC：名字服务、brpc_tracking_svr、sim_ctl_svr、反向调用（§11、§12）
                                 LiteQueue：COPRO 表、AP 实例、生产者（§13）；PM（§15）；测试钩子（§16）
                                 transcript v2（§14）
```

一条 AP→Vivian 的 LiteRPC 调用穿过：AP 写 vring1 + 门铃 → 模型取 vq1 描述符 → rpmsg 头 → LiteRPC 帧 → 服务 → 回复走 vq0 + 环 2 + MSI 11。【确认（AP 侧路径）/ 推断（模型内部分层）】

**P1–P3 范围外**（评审后明确）：copro-cli `imu`（`/dev/copro_sensor`、ioctl 0x40016d08）与 `timesync`（netlink 31）在 P0 栈和本模型里都没有提供者；HDMA 引擎不实现（§3.2），因此 ROADMAP B6 在本仿真里不可测；SH / SCP 域只做寄存器模式的存储与应答，不实现服务。

---

## 1. PCI 身份与配置空间

| 项 | 值 | 依据 |
|---|---|---|
| Vendor / Device | `1e93:100b` | 原厂驱动 ID 表另有 `15b3:101f`，class/subsystem 不看【确认】 |
| Subsystem | `1e93:0000`（选择；真机未知） | 驱动用任意值匹配【确认】；取值【推断】 |
| Class / Rev | `0x0b4000`（协处理器）/ 0（骨架现值） | 驱动不看【确认】；真值未知 |
| Header | type 0；Interrupt Pin = 0（无 INTx） | 原厂只用 MSI，不回退 INTx【确认】 |
| BAR0 | 64 KiB，64 位，非预取内存 | 驱动**不检查** BAR 大小：只对内存 BAR 整 BAR `pcim_iomap` 并检查映射非 NULL，`get_region` 也不做越界检查【确认】critic-binary [C16]。按访问范围推出的隐含需求：≥ 0x9000（iATU 清除循环到 0x8f04、邮箱 9 × 0x40）【确认 访问偏移】。BAR 偏小时不会 probe 失败，而是越界访问 MMIO。大小 / 64 位 / 预取属性真值未知 |
| BAR2 | 16 KiB，64 位，非预取 | 隐含需求 ≥ 0x4000（4 个 PLC 页）【确认 访问偏移】 |
| BAR4 | 128 MiB，64 位，非预取 | 隐含需求 ≥ 0x8000000（最后一个 iATU 窗口止于此）【确认 访问偏移】 |
| BAR1/3/5、ROM | 无（64 位 BAR 占用奇数号） | — |
| 能力链 | 0x40 PM（v1.2，D0/D3hot，NoSoftReset）→ 0x50 MSI → 0x70 PCIe v2（拓扑 0 下 RCiEP，类型 9；在下行口后为 Endpoint，类型 0）；无 MSI-X、无扩展能力 | 骨架已实现并经两种内核读回【确认】`p1-qemu-build.md` §6.1 |
| MSI | 32 向量（MMC = 5），64 位地址，**每向量屏蔽（PVM）开** | 原厂 `pci_alloc_irq_vectors(pdev, 32, 32, PCI_IRQ_MSI)` 返回值 ≠ 32 即 probe 失败【确认】critic-binary [C1]；原厂内核 + virt ITS 上已实测拿到 32 个（MME = 5，拓扑 0 与拓扑 2）【确认】`logs/critic-emu-p10-noicount.log`。PVM 是模型自管锁存（§6.5）的前提【推断：设计要求】 |

配置空间行为：
- 全部用 QEMU 标准实现（`pci_default_write_config` + `msi_write_config`）。模型挂一个 config 写回调，在标准处理**之后**观察：Command 寄存器的 Memory Space / Bus Master 位、MSI Enable / MME / Mask 位、PM 的 D 状态，变化时记事件（§14），驱动"链路状态"（§1.1），并处理模型自管的 pending 向量（§6.5）。
- **MSI 发送规则（强制）**：QEMU 11.1.4 的 `msi_notify` 对 `vector ≥ 2^MME` 直接 `assert`（QEMU 中止），不检查 MSI Enable 与 Bus Master；pending 补发只发生在 `msi_write_config` 里【确认】`logs/critic-emu-qemu-source.log`。因此模型的唯一发送入口 `vivian_msi(v)` 必须：
  1. `!msi_enabled ∨ !BME ∨ v ≥ 2^MME` → 记 `X msi-drop v=… why=msi-off|bme-off|mme`，丢弃；
  2. 向量 v 被屏蔽 → **不调用** `msi_notify`，置模型自己的 pending 位，记 `D msi v=… pending=1`（§6.5）；
  3. 否则 `msi_notify(v)`，记 `D msi v=…`。
  Linux 在拆除时会解除全部屏蔽并把消息地址清 0（P1-0 transcript 末尾 `W cfg 0x60 = 0`）【确认】，规则 1 保证此后不会有发往地址 0 的写。
- **DMA 规则（强制）**：模型发起的 DMA 一律经 `pci_dma_read/write`（或 §6.4 的定宽辅助函数），检查 `MemTxResult`；失败 → `X dma-fail addr=… len=…`，中止当前协议动作（不继续使用读到的数据）。BME = 0 时不发起 DMA（记 `X dma-drop why=bme-off`）。

### 1.1 链路状态（模型内部）

模型维护 `link = down | up | suspended`，只由 AP 可见动作推导（与内核无关）：
- `up`：Memory Space = 1 且 Bus Master = 1 且 MSI Enable = 1。
- `down`：从 `up` 变为任一位清零，或设备复位（QEMU reset、FLR 不支持）。进入 `down` 时：丢弃 IPC 握手状态、内存模式、AP 侧 DMA 地址（环缓冲、vring、rpmsg 缓冲、LiteQueue AP 实例）、未发出的 V→AP 消息、virtio 运行态；**保留** Vivian 内存内容（COPRO LiteQueue 表与队列、资源表模板）——真机 Vivian 不因 AP 链路重建而重启【推断】。
- `suspended`：PM 能力写 D3hot（§15）。回 D0 → `up`。QEMU 核心在设备不处于 D0 时卸下**全部** BAR（`pci_update_mappings`），客体访问落到 gpex 的 unassigned 区：读全 1、写丢弃、不 abort，**模型看不到这些访问**【确认】`logs/critic-emu-qemu-source.log`。因此 D3hot 期间 transcript 里只有 `pm op=d3hot`，没有 BAR 行；经用户态映射读 LiteQueue COPRO 队列、资源表也得到全 1。
- 每次 `down → up` 视为一个新的"链路周期"：资源表重新发布（§8.4），握手重新开始（§6.6）。

原厂 copro_pcie 在 remove 时会 `pci_free_irq_vectors` + `pci_disable_device`，链路恢复时重新 enable 并恢复配置空间【确认】`p0-dep-copro_pcie.md` §3.1、(A)9。

---

## 2. BAR 布局与 22 项区域表

区域表（AP 驱动的静态表，22 项、20 项有效；`copro_pci_get_region(id)` 返回 `{virt, phys, u32 size}`）【确认】`p0-dep-copro_pcie.md` §3.2、`re/lowlevel-notes.md` §2：

| id | 名字 | BAR+偏移 | 大小 | V 地址（经 iATU） | 模型实现 | AP 使用者（P0 栈） |
|---|---|---|---|---|---|---|
| 0 | PORT_LOGIC | BAR0+0x0700 | 0x594 | （控制器自身） | 陷入 + 存储（§3.1） | 无 |
| 1 | HDMA | BAR0+0x4000 | 0x1000 | （控制器自身） | 陷入 + 存储（§3.2） | copro_hdma（不在 P0 栈） |
| 2 | IATU | BAR0+0x5000 | 0x3000 | （控制器自身） | 陷入 + 语义（§3.3） | copro_pcie probe / resume |
| 3 | PCIe_MAILBOX | BAR0+0x8000 | 0x1000 | （控制器自身；Vivian DT `pl320@42e00000`） | 陷入 + 语义（§5，域 4） | copro_liteipc、copro_virtio |
| 4 | SCP_PLC | BAR2+0x0000 | 0x1000 | V:0x4000_0000 | 陷入 + 语义（§5，域 1） | copro_liteipc |
| 5 | A55_PLC1 | BAR2+0x1000 | 0x1000 | V:0x4061_3000 | 陷入 + 语义（§5，域 2） | copro_liteipc、copro_virtio（kick） |
| 6 | SH_PLC0 | BAR2+0x2000 | 0x1000 | V:0x4080_0000 | 陷入 + 语义（§5，域 3） | copro_liteipc |
| 7 | SH_PLC1 | BAR2+0x3000 | 0x1000 | V:0x4080_1000 | 陷入 + 语义（§5，域 5） | copro_liteipc |
| 8 | DSP_LOG | BAR4+0x000_0000 | 0x20_0000 | V:0x2_01c0_0000 | RAM | 无 |
| 9 | SENSOR_HUB_SRAM | BAR4+0x020_0000 | 0x2_0000 | V:0x2040_0000 | RAM | 无（copro_sensor 不在 P0 栈） |
| 10 | SENSOR_HUB_DDR | BAR4+0x022_0000 | 0x20_0000 | V:0x2_7fc0_0000 | RAM | 同上 |
| 11 | CPUSS_CONTROl_REG | BAR4+0x042_0000 | 0x1000 | V:0x4020_8000 | 陷入 + 存储 + PM 语义（§15） | copro_pcie（挂起 / 恢复握手） |
| 12 | DFX | BAR4+0x600_0000 | 0x40_0000 | V:0x2_1200_0000 | RAM | 无 |
| 13 | HDMA_LL_DESC_WR | BAR4+0x640_0000 | 0x8_0000 | V:0x2_1240_0000 | RAM | 无 |
| 14 | HDMA_LL_DESC_RD | BAR4+0x648_0000 | 0x8_0000 | V:0x2_1248_0000 | RAM | 无 |
| 15 | AP_A55_VIRTIO_RES_TBL | BAR4+0x650_0000 | 0x2000 | V:0x2_1250_0000 | 陷入 + RAM 后备（§8） | copro_virtio |
| 16 | AP_A55_VIRTIO_SM | BAR4+0x650_2000 | 0xffe000 | V:0x2_1250_2000 | RAM（AP 只取映射、不访问） | copro_virtio（只取地址） |
| 17 | AP_SH_VIRTIO_RES_TBL | BAR4+0x750_0000 | 0x2000 | V:0x2_1350_0000 | RAM（SH vdev 在原厂 DT 里 disabled） | 无 |
| 18 | AP_SH_VIRTIO_SM | BAR4+0x750_2000 | 0x6fe000 | V:0x2_1350_2000 | RAM | 无 |
| 19 | AP_SH_LITEQUEUE_SM | BAR4+0x7c0_0000 | 0x40_0000 | V:0x2_13c0_0000 | 前 0x2000：陷入（只记写）+ RAM 后备；其余 RAM（§13） | copro_litequeue、用户态 mmap |
| 20、21 | （空项） | — | — | — | — | — |

规则【推断：设计】：
- BAR0 不经 iATU，任何时候可访问（驱动一上来就关掉全部 inbound 区域再写 BAR0，所以 BAR0 不可能依赖 inbound 窗口）【确认驱动行为】。
- BAR2、BAR4 的**每一次** AP 访问都按当前 iATU 编程翻译成 V 地址（§3.3）；翻译不到 → iATU miss。
- "陷入"= MMIO 回调，每次访问进 transcript；"RAM"= 直接映射，不陷入、不记录（客体轮询 LiteQueue、读日志区时不能刷屏）。
- BAR 内 V 地址落在上表之外（例：BAR4+0x42_1000…0x5ff_ffff 对应 V:0x2_0c42_1000…0x2_11ff_ffff）→ 读 0、写丢弃，记 `X vmiss`（每个 4 KiB 页只记第一次）。

---

## 3. DesignWare 寄存器堆（BAR0）

真机控制器是 Synopsys DesignWare（有 PORT_LOGIC / iATU / HDMA）【确认】`re/lowlevel-notes.md` §1。真实复位值不可得；本节给出模型取值【推断】。

### 3.1 PORT_LOGIC（BAR0+0x700–0xc93）与 BAR0 其余未列区域

- 32 位存储，复位 0，读回 = 最后写入，无副作用；1/2/4 字节访问按字节掩码合并。8 字节访问拆成两个 32 位（记一行，宽度 8）。
- P0 栈从不访问【确认】`p0-dep-copro_pcie.md` §3.5。任何访问都记 transcript（clean-room 驱动若访问，差分可见）。
- BAR0 0x0000–0x06ff、0x0c94–0x3fff、0x9000–0xffff：同样存储语义，空间名 `dbi`。

### 3.2 HDMA（BAR0+0x4000–0x4fff）

- 存储语义，复位 0，空间名 `hdma`。不实现 DMA 引擎：Vivian 访问 AP 内存一律由模型直接 `pci_dma_*`（真机走 Vivian 的 outbound iATU 或 HDMA，AP 不可见）【推断】。

### 3.3 iATU（BAR0+0x5000–0x7fff）

布局（DW "unroll"）【确认】`p0-dep-copro_pcie.md` §3.3：区域 n（n = 0…23，0x3000 / 0x200 = 24 个）占 `0x5000 + n·0x200`：
- `+0x000…+0x0ff`：outbound 块。存储语义，**无翻译语义**（AP 不配 outbound【确认】）。
- `+0x100…+0x1ff`：inbound 块：

| 块内偏移 | 名 | 位 | 复位 |
|---|---|---|---|
| +0x00 | CTRL1 | [4:0] TYPE（0 = MEM）；bit13 INCREASE_REGION_SIZE | 0 |
| +0x04 | CTRL2 | bit31 REGION_EN；bit30 MATCH_MODE（0 = 地址匹配，1 = BAR 匹配）；[10:8] BAR 号（仅 BAR 匹配模式） | 0 |
| +0x08 / +0x0c | LOWER_BASE / UPPER_BASE | | 0 |
| +0x10 | LIMIT（低 32 位） | | 0 |
| +0x14 / +0x18 | LOWER_TARGET / UPPER_TARGET | | 0 |
| +0x20 | UPPER_LIMIT | 仅 CTRL1 bit13 = 1 时有效 | 0 |
| 其余 | 存储 | | 0 |

全部可读写、读回 = 写入（含 REGION_EN）。原厂序列只做读-改-写，不检查读回值、不等待【确认】。

**窗口激活**：区域 n 激活 ⇔ `CTRL2.EN = 1 ∧ CTRL2.MATCH_MODE = 0 ∧ CTRL1.TYPE = 0`。
- base = UPPER_BASE:LOWER_BASE；limit = (CTRL1.bit13 ? UPPER_LIMIT : UPPER_BASE):LIMIT；target = UPPER_TARGET:LOWER_TARGET。limit < base → 不激活，记 `X iatu-bad r=n`。
- BAR 匹配模式（bit30 = 1）不实现：记 `X iatu-barmatch r=n`，不激活【推断：AP 栈不用】。

**提交点**：对区域 n 的任何 inbound 寄存器写之后、若该区域激活状态或参数改变，重新计算翻译表（QEMU：`memory_region_transaction_begin/commit` 内重建别名，见下），记一行 `E iatu-commit`（§14）。

**翻译**：AP 对 BAR b（2 或 4）偏移 o 的访问，总线地址 A = `pci_get_bar_addr(b) + o`（QEMU virt 上 CPU 地址 = 总线地址【确认】`p0-dt.md` §6）。在激活区域里找 `base ≤ A ≤ limit` 的**编号最小**者（多重匹配时 DW 优先级按编号【推断】）；V = target + (A − base)。找不到 → `X iatu-miss bar=b off=o`，读返回全 1（模拟 UR 完成）、写丢弃。
- 拓扑 0 下 BAR 在 0x80_0000_0000 以上，AP 写的 UPPER_BASE = UPPER_LIMIT = 0x80（P1-0 transcript `W bar0 0x510c = 0x80`、`W bar0 0x5120 = 0x80`）；模型必须按 64 位比较【确认】`p0-dt.md` §6、§7、`logs/critic-emu-summary.log`。拓扑 2（下行口后 04:00.0）下 BAR 在 32 位窗口内（`base:0x18010000`、`0x10000000`），与真机数值形态一致，同样拿到 32 个 MSI【确认】同上；P3 需要原始 iATU 数值保真时用拓扑 2 再跑一遍（N3 符号化后两者本来无差别）。
- BAR 被客体重新分配后，旧窗口自然失配（与真机一致）。

**实现建议（别名映射）**【推断：设计】：Vivian 地址空间做成一个 QEMU 容器 `vspace`（§4）；每个激活窗口若完全落在 BAR b 内且 base/target/size 都 4 KiB 对齐，就在 BAR b 的容器上叠一个 `memory_region_init_alias(…, &vspace, target, size)` 子区域（优先级 1）。于是 RAM 区直接映射、I/O 区（PL320、CPUSS、资源表、LQ 表页）仍陷入。不满足对齐 / 跨 BAR 的窗口走 BAR 的兜底 MMIO（优先级 0）逐次翻译并调用 `address_space_rw(vspace_as, V, …)`。兜底 MMIO 本身对未覆盖的偏移产生 `iatu-miss`。

**参考窗口表与校验**：原厂驱动按下表写 9 个窗口（区域号 = i）【确认】：

| i | BAR+偏移 | target（V） | size |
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

每次提交把该区域与参考表比较（base 以"BAR+偏移"符号形式比），`E iatu-commit` 行带 `ref=ok|mismatch|extra`。不一致**不报错**：模型照写入值翻译，后果（miss、错位）自然出现在 transcript 里。"9 个窗口全部 ref=ok"记一行 `E iatu-ready`，作为握手触发条件之一（§6.6）。

**原厂的越界清除**：原厂对 n = 0…31 做"读 CTRL2、清 bit31、写回、再读"，n ≥ 24 的地址 0x8104、0x8304…0x8f04 落在 PCIe_MAILBOX 区【确认】。模型在这些地址按 §5 的邮箱存储语义处理（+0x04 是 PL320 的 DSET 位置，无副作用），不当作 iATU。clean-room 驱动只碰它用的 9 个区域。

---

## 4. Vivian 地址空间（vspace）

容器 `vspace`（64 位地址），子区域如下；未覆盖处读 0 / 写丢弃 / `X vmiss`：

| V 地址 | 大小 | 类型 | 内容 |
|---|---|---|---|
| 0x4000_0000 | 0x1000 | I/O | PL320 块，域 1（SCP） |
| 0x4061_3000 | 0x1000 | I/O | PL320 块，域 2（A55） |
| 0x4080_0000 | 0x1000 | I/O | PL320 块，域 3（SH） |
| 0x4080_1000 | 0x1000 | I/O | PL320 块，域 5（SH1） |
| 0x4020_8000 | 0x1000 | I/O | CPUSS 控制页（§15） |
| 0x2_01c0_0000 | 0x20_0000 | RAM | DSP_LOG |
| 0x2040_0000 | 0x2_0000 | RAM | SENSOR_HUB_SRAM |
| 0x2_7fc0_0000 | 0x20_0000 | RAM | SENSOR_HUB_DDR |
| 0x2_1200_0000 | 0x40_0000 | RAM | DFX（Vivian 日志区） |
| 0x2_1240_0000 | 0x10_0000 | RAM | HDMA LL 描述符（WR + RD） |
| 0x2_1250_0000 | 0x2000 | I/O + 后备 | A55 资源表（§8） |
| 0x2_1250_2000 | 0xffe000 | RAM | A55 virtio 共享内存 |
| 0x2_1350_0000 | 0x70_0000 | RAM | SH 资源表 + 共享内存 |
| 0x2_13c0_0000 | 0x2000 | I/O + 后备 | COPRO LiteQueue 表页（§13.1） |
| 0x2_13c0_2000 | 0x3f_e000 | RAM | COPRO LiteQueue 队列缓冲 |

RAM 用 `memory_region_init_ram`（匿名映射，未触碰的页不占主机内存）；总虚拟 ≈ 37 MiB【推断】。BAR0 的 PCIe_MAILBOX 不在 vspace 里（固定在 BAR0）。模型内部（服务、生产者）读写 Vivian 内存直接用这些 RAM 的主机指针，**不**经过翻译。

---

## 5. IPC 邮箱（寄存器模式）

### 5.1 域、通道、方向、MSI

每个通道是一个 ARM PL320 IPCM 风格的 0x40 字节块：通道 c 基址 = 区块基址 + c·0x40【确认】`p0-dep-copro_liteipc.md` §2。

| 域 | 位置 | 通道数 | 方向 | AP→V 门铃后的 tx-ack MSI | V→AP 的 rx MSI | 内存模式环 |
|---|---|---|---|---|---|---|
| 1 SCP_PLC | V:0x4000_0000（BAR2+0） | 3 | AP→V | 26 + c | — | 无 |
| 2 A55_PLC1 | V:0x4061_3000（BAR2+0x1000） | 3 | AP→V | 20 + c | — | c = 0/1/2 → 环 1/3/5 |
| 3 SH_PLC0 | V:0x4080_0000（BAR2+0x2000） | 3 | AP→V | 23 + c | — | 无 |
| 5 SH_PLC1 | V:0x4080_1000（BAR2+0x3000） | 3 | AP→V | **无**（不等应答） | — | 无 |
| 4 PCIe_MAILBOX | BAR0+0x8000 | 9 | V→AP | — | 11 + c | c = 0/1/2 → 环 2/4/6 |

全部【确认】`p0-dep-copro_liteipc.md` §2.2–2.3、§4.1。块内超出通道数的偏移（PLC 区 0xc0–0xfff、邮箱区 0x240–0xfff）：存储语义。

### 5.2 通道寄存器

| 偏移 | PL320 名 | 模型语义 |
|---|---|---|
| +0x00…+0x1c | SOURCE / DSET / DCLEAR / DSTATUS / MODE / MSET / MCLEAR / MSTATUS | 存储，无副作用（AP 不访问【确认】；原厂 iATU 清除会碰邮箱区 +0x04） |
| +0x20 | SEND | 见下 |
| +0x24 + 4i（i = 0…6） | DR0…DR6 | 存储；模型为每个通道记录"自上次门铃以来 AP 写过哪些 DR"（位图），用于 transcript 去掉陈旧字（§14.3 N9） |

全部复位 0；读回 = 当前值；读无副作用。宽度：AP 只做 32 位访问【确认】；其他宽度照样存储并记录。

### 5.3 AP→V（域 1/2/3/5）

AP 对通道 SEND 写入值 v：
- **门铃模式判定**（评审后修订：以 AP 的行为判定，而不只看模型状态）：AP 内存模式发送总是"SEND 写 0 → 写环元素 → 推进 w → SEND 写 1"，寄存器模式发送从不写 0【确认】critic-binary [C3][C4]。模型为每个通道记"自上次门铃以来是否见过 SEND = 0"。
  - 见过 SEND = 0 且模型已知环基址（握手 H2 之后）→ 内存模式门铃。若此时握手还在 H2 / H3（AP 已提前切到内存模式，§6.6 竞态 2），立即进入 H4 并记 `S hs state=done early=1`。
  - 未见过 SEND = 0 → 寄存器模式门铃，即使模型已在 H4（AP 尚未切换，或 clean-room 驱动只对部分通道切换）；H4 下记 `X ipc-reg-after-mem d c`。
- `v = 1`（门铃）：
  - 内存模式门铃（只可能是域 2 通道 0–2）：处理环（§6.3），**不**改 SEND、**不**发 tx-ack【确认】`p0-dep-copro_liteipc.md` §4.2。
  - 寄存器模式门铃：取 DR0…DR6 组成一条 7 字消息，按 §7 交给 V 侧路由；把 SEND 置 2；域 1/2/3 立即（在本次 MMIO 写回调内）发对应 tx-ack MSI，域 5 不发。AP 以关中断 + 持锁写 1 并在同一临界区置"等应答"标志，所以同步发 MSI 安全【确认】`p0-dep-copro_liteipc.md` §3.4。AP 超时 1000 ms（客体时间）【确认】。
  - 钩子 `ipc-stall on`（§16）时：不改 SEND、不发 MSI、不投递，只记 `E ipc-stalled`。
- `v = 0`：存储（内存模式发送的前导写）。记录，无动作。
- `v = 2` 或其他：存储，记 `X ipc-unexpected-send`。

### 5.4 V→AP（域 4）

每个域 4 通道一个发送队列（FIFO，深度 64，溢出记 `X ipc-txq-overflow` 并丢弃最新）。用哪种模式发由握手状态决定（§6.6 末段）。寄存器模式下发一条：写 DR0…DR6（未用字写 0）→ SEND = 1 → `vivian_msi(11 + c)`（§1 规则）。之后**等 AP 把该通道 SEND 写成 2** 才发下一条（AP 在硬中断里读完 7 字后先写 2 再分发【确认】）。等待超过 1 s 记一次 `X ipc-rx-stuck`，继续等。
- 消息首字（lite_ipc 消息）= msg_id，其 [23:20] 必须等于 c【确认】；模型发出前检查，不符记 `X`。
- AP 写 2 之外的值：存储并记录。
- 通道 0 是原始用法（0xa55 / vq 通知，§8–§9），握手后为内存模式。

### 5.5 MSI 向量表

| 向量 | 用途 | AP 注册者（原厂） |
|---|---|---|
| 11 | (4,0)：资源表就绪 0xa55；之后 vq 通知 | copro_virtio：`a55_rsc_tbl_intr` → 释放 → `a55_rx_vq_intr`【确认】 |
| 12…19 | (4,1…8) rx | copro_liteipc `lite-ipc-rx`【确认】 |
| 20…22 | (2,0…2) tx-ack | copro_liteipc `lite-ipc-tx-ack`【确认】 |
| 23…25 | (3,0…2) tx-ack | 同上【确认】 |
| 26…28 | (1,0…2) tx-ack | 同上【确认】 |
| 14 | SH vdev 的 vq 通知（与 (4,3) 冲突；原厂 DT 里 SH vdev disabled） | 不用【确认】 |
| 31 | copro_reset `hard_heartbeat` | 不在 P0 栈【确认】 |
| 0…10、29、30 | 未用 | — |

整张表经评审独立复核（copro_ipc_set_online 各域常量、域 4 循环满足 MSI − 11 = 通道号、域 5 无 tx-ack）【确认】critic-binary [C2]。QEMU 计算消息数据为 `(data & ~(n−1)) | v`，Linux 基值为 0，所以 ITS 事件号 = 向量号【确认】`logs/critic-emu-qemu-source.log`。**端点自己的 MSI 投递尚未跑过**（骨架不能发 MSI），P1-1 先用钩子 `msi-test`（§16）逐向量验证。

---

## 6. 内存模式与握手

### 6.1 覆盖范围

只有 A55 的 6 个通道：(2,0)(2,1)(2,2) 发送、(4,0)(4,1)(4,2) 接收；环 k 位于 AP 缓冲区 `(k−1)·0x2000`：环 1 = (2,0)，2 = (4,0)，3 = (2,1)，4 = (4,1)，5 = (2,2)，6 = (4,2)【确认】`p0-dep-copro_liteipc.md` §4.1。缓冲区由 AP 分配（0xc000 字节），地址经握手告知模型。

### 6.2 环格式（每环 0x2000）

| 偏移 | 内容 | 谁写 |
|---|---|---|
| +0x00 | u32，AP 初始化为 0，含义未知 | AP（初始化） |
| +0x04 | u32 元素个数 n（254） | AP |
| +0x08 | u32 元素大小（32） | AP |
| +0x0c | u32 读索引 r | **消费者** |
| +0x10 | u32 写索引 w | **生产者** |
| +0x40 + 32·i | 元素 i（i < n）：DR0…DR6 的映像，前 `words·4` 字节有效，无长度字段 | 生产者 |

空：`r == w`；满：`(w+1) % n == r`【确认】。所有访问经 PCI DMA（little-endian）。**索引的读写用定宽辅助函数**：读 AP 的索引用 `ldl_le_pci_dma`，写模型的索引用 `stl_le_pci_dma`（16 位 vring 索引用 `lduw/stw_le_pci_dma`），并且总是在写完负载的**另一次**调用里写索引。原因：`pci_dma_*` 每次调用前都有 `dma_barrier()`，所以分开的调用彼此有序；而把多字节索引放在字节缓冲里一起写时走 `memcpy`，在 MTTCG + 弱序主机（Apple M4）上不保证单次拷贝原子性【确认 QEMU 源码】`logs/critic-emu-qemu-source.log`／【推断 风险低】。模型读到的 r 或 w ≥ n → `X ipc-ring-idx`，该环视为损坏，停止处理直到链路周期结束。

### 6.3 AP→V（环 1/3/5）

在 (2,c) 内存模式门铃（SEND = 1）时：DMA 读 w（环头 +0x10），从模型自己保存的 r 起逐个取元素直到 r == w：按 §7 投递，r = (r+1) % n；最后 DMA 写回 r 到 +0x0c（不写回则 253 条后 AP 报 ring is full【确认】）。读取顺序：先读 w，再读元素（`smp_rmb` 等价：QEMU 里 DMA 读本身顺序执行）。DMA 读到的 n、元素大小与握手值不符 → `X ipc-ring-hdr`，仍按握手值处理。

### 6.4 V→AP（环 2/4/6）

发送一条：DMA 读 r；满则把消息留在发送队列，1 ms 后重试（定时器）；否则写元素（7 字，未用字写 0）到槽 w，**再**写 w = (w+1) % n，然后 `vivian_msi(11 + c)`。AP 取走后推进 r；AP 不写 SEND、不应答【确认】critic-binary [C4]。

### 6.5 MSI 屏蔽与锁存（模型自管）

QEMU 11.1.4 的语义：被屏蔽向量上的 `msi_notify` 置配置空间 pending 位，`msi_write_config` 解除屏蔽时补发【确认】`logs/critic-emu-qemu-source.log`。但这样补发的 MSI 模型**看不见**（不经过模型代码，transcript 不记），P1-0 / 评审已观察到同步读路径下的 0xa55 MSI 就是这样被 QEMU 自己补发的【确认】critic-emulation。因此（评审后修订）：
- 模型从不对被屏蔽向量调用 `msi_notify`（§1 规则 2），而是维护自己的 pending 位图（QEMU 的 pending 位保持 0，不会重复补发）。
- config 写回调在标准处理之后检查：某个模型 pending 向量变为未屏蔽且 MSI 仍使能 → 先按"过期规则"判断，未过期则 `msi_notify(v)` 并记 `D msi v=… deferred=1`。
- 过期规则：向量 11 的 pending 若对应的环 2 元素已被 AP 消费（DMA 读环 2 的 r == w），丢弃并记 `D msi v=11 deferred-drop why=consumed`；链路周期结束时清空全部 pending（`why=link`）。其他向量不丢弃。
- 真机是否锁存未知（`open-questions.md` A2）。模型据此保证：在 AP 注册某向量之前发出的通知不会丢失，且每一次实际投递都出现在 transcript 里。

### 6.6 握手（Vivian 发起）

消息全部走 lite_ipc，msg_id **0x2223130a**：AP 收在 (4,2)（MSI 13），AP 发在 (2,2)（tx-ack MSI 22），握手期间两者都是寄存器模式【确认】`p0-dep-copro_liteipc.md` §4.3、critic-binary [C5]。

**AP 侧行为（原厂，模型必须适应）**【确认】critic-binary [C5][R6]：
- 握手线程在 copro_liteipc 全部在线位（掩码 0x3f）凑齐且环缓冲存在时创建，每个链路周期一个，下线时 `kthread_stop`。线程先 `lite_ipc_init`（lite-ipc 平台设备未 probe 时循环重试，P1-0 日志 `lite_ipc_pdev is NULL.`【确认】），再注册回调，状态置 1。
- 回调状态机：state 1 收到任意 0x2223130a 消息 → 2；state 2 且字 1 == 0 → 3，字 1 ≠ 0 → 4；其他状态再收到 → 4。
- 线程等 state == 2 最多 120 s → 在 (2,2) 以寄存器模式发 6 字 ring info、等 tx-ack 1 s → 等 state ∈ {3, 4} 最多 10 s → state == 3 则把 6 个 A55 通道置内存模式并打印 `ipc mem mode handshake successfully`；否则失败，线程空转，**不重试**。
- (4,2) 上到达的消息按 AP 状态分三个窗口：**W0** lite-ipc 上下文未就绪 → 缓存（最多 64 条），注册回调时按 msg_id 回放；**W1** 管理器已建、回调未注册 → 丢弃（`RX callback missing`）；**W2** 回调已注册 → 进状态机。W0 的成因：copro_liteipc 的 init 先注册 copro-ipc 驱动（域 4 在 probe 内上线、向量 13 解除屏蔽），后注册 lite-ipc 驱动。P1-0 实测 W0（域 4 上线 → lite-ipc probe）约 50 ms（非 icount）/ 约 1 ms（icount）【确认 时间戳】`logs/critic-emu-p10-noicount.log`、`-icount-a.log`。
- 后果：W0 内缓存 ≥ 2 份请求 → 回放后 state 为 3 或 4，线程等不到 state 2 → 120 s 超时失败。state ≥ 3 之后（AP 仍在寄存器模式时）再到达任何 0x2223130a 消息 → state 4。

状态机（模型侧，评审后修订）：

| 状态 | 进入条件 / 动作 | 退出 |
|---|---|---|
| H0 idle | 链路周期开始 | 触发条件满足 → H1 |
| H1 请求 | 触发条件：`link = up` ∧ `iatu-ready` ∧ MSI 向量 13 未屏蔽，之后再等 `hs-delay`（默认 500 ms）。在 (4,2) 发 `{0x2223130a, 0, 0, 0, 0, 0, 0}`（寄存器模式）。重发：自上次发送起 `hs-retry`（默认 2 s）内没收到 ring info 才重发，最多 `hs-retry-max`（默认 60）次；**一旦收到 ring info，永不再发请求** | 收到 AP 在 (2,2) 的 ring info → H2；重发用尽 → H5（`X hs-no-ringinfo`） |
| H2 ring info | 期望 6 字 `{0x2223130a, 0xc000, lo, hi, 0xfe, 0x20}`（线上顺序：个数在前、大小在后【确认】critic-binary [C5]）。校验 size = 0xc000、n·esz + 0x40 ≤ 0x2000；记 `ap:ipcbuf` = hi:lo。tx-ack 按 §5.3 已立即发出 | 校验通过 → `hs-resp-delay`（10 ms）后发响应 → H3；不通过 → 发 `{0x2223130a, 1}`（拒绝）→ H5 |
| H3 响应 | 在 (4,2) 发 `{0x2223130a, 0, 0…}`（字 1 = 0 表示成功） | 看到 AP 对 (4,2) 写 SEND = 2，或 `hs-resp-timeout`（默认 1 s）超时，或 AP 在 (2,c≤2) 写 SEND = 0（§5.3，AP 已切换）→ H4 |
| H4 内存模式 | 6 个 A55 通道切内存模式：V→AP 方向由模型决定；AP→V 方向按 §5.3 逐次判定。读写索引以环头为准（AP 初始化为 0）。`hs-post-delay`（默认 1 s）内不往环 2/4/6 写任何东西；H2 起到 post-delay 结束之间产生的 (4,0..2) V→AP 消息排队，post-delay 之后经环发出 | 链路 down → H0 |
| H5 失败 | 记 `X hs-failed`；A55 通道保持寄存器模式；**不**发 0xa55（原厂 copro_virtio 只读内存环，握手失败时 virtio 起不来【确认】critic-binary [C7]） | 链路 down → H0 |

延时默认值改为 1 s 的理由：AP 切换模式时没有任何 MMIO 信号；非 icount 下 MTTCG 在共享 Docker VM 上 vCPU 可能停顿超过 100 ms（P1-0 非 icount 运行里 120 s 超时被拉长约 1.8 s【确认】`logs/critic-emu-p10-noicount.log`）。icount `sleep=off` 下 1 s 虚拟时间几乎不花墙钟。bring-up 一律在 icount 下做（`p0-feasibility.md` §6）。

必须处理的竞态：
1. **早到的请求**：落在 W1 的请求被丢弃，靠 H1 定时重发补上。落在 W0 的请求被缓存回放：一份 = 正常（state 2）；≥ 2 份 → AP 握手失败（已知失败模式）。默认 `hs-delay` 500 ms 远大于实测 W0，所以默认时序下最多一份落入 W0【推断】。模型看不到 AP 状态，规则：`hs-retry` 不得小于 2 s；若发出请求后 130 s（120 s + 10 s）仍无 ring info，记 `X hs-no-ringinfo hint=ap-replay?`。`p0-feasibility.md` §6 P1-3 场景 B 专门验证这一点。
2. **重发落在 AP 的 state 2**（已收到请求、尚未发出 ring info）：字 1 = 0 的重发会被 AP 当成成功响应 → state 3，AP 提前切内存模式，之后 H3 的响应被 AP 当作内存模式通道上的中断（读空环、不应答）。防护：重发间隔 2 s 远大于 AP 从 state 2 到发出 ring info 的时间（毫秒级）【推断】；H3 不依赖 SEND = 2；§5.3 的 SEND = 0 检测让模型跟上 AP 的提前切换。
3. **H3 之后、AP 切换之前**的短窗口内接收通道仍是寄存器模式：`hs-post-delay` 期间不发任何 V→AP 消息。若 H4 期间仍看到 AP 对 (4,c≤2) 写 SEND = 2，说明 AP 仍在寄存器模式并读了陈旧 DR（陈旧 DR 里正是握手响应 → AP 进 state 4，不可恢复）：记 `X hs-ap-still-reg c=…`，该通道暂停写环，再等一个 `hs-post-delay`。
4. 模型进入 H3 之后**绝不再发** 0x2223130a 消息（任何一条都可能把 AP 推进 state 4）。

V→AP 通道的模式选择（§5.4 的发送路径）：H0 / H1 / H5：寄存器模式；H2 / H3 / H4 的 post-delay 内：(4,0..2) 排队、(4,3..8) 寄存器模式；H4 post-delay 之后：(4,0..2) 内存模式、(4,3..8) 寄存器模式。在 H1–H3 期间 (2,2) 上可能同时到来别的 lite_ipc 消息（例：LiteQueue 建实例命令，§13.3），按 §7 正常处理（它们的回复按上面的规则排队，避免回复与 AP 模式切换赛跑导致 AP 1.5 s 后重发）。

---

## 7. V 侧 IPC 路由

收到一条 AP→V 消息（寄存器模式的 7 字或内存模式的元素）后：

| 来源通道 | 解释 |
|---|---|
| (2, `peer_ipc_rx_chan`)，模板值 = (2,0) | **原始 virtio kick**：首字 = `1 << vq`（1 → vq0 有新空缓冲，2 → vq1 有新消息）；其他值记 `X kick-bad`【确认】`p0-dep-copro_virtio.md` §5.1 |
| (2,1)、(2,2)、域 1/3/5 各通道 | lite_ipc 消息，首字 = msg_id：[31:28] 发送域，[27:24] 发送通道，[23:20] AP 接收通道（域 4），[19:0] 服务号【确认】 |

msg_id 处理表：

| msg_id | 方向 | 模型行为 |
|---|---|---|
| 0x2223130a | 双向 | 握手（§6.6） |
| 0x22231308 | AP→V，回 (4,2) | LiteQueue 建 AP 实例（§13.3） |
| 0x22131309 | V→AP（(4,1)，MSI 12） | 只由钩子 `suspend` 发出（§15.2）；模型不得主动发 |
| 0x22231003 | V→AP（(4,2)） | copro_reset 心跳；默认不发（P0 栈不加载 copro_reset）；属性 `heartbeat=on` 时每 10 s 发 `{id, 2, 0, 0, 0, 0, 0}`【推断：AP 判心跳只看字 1 = 2 且字 3 = 0【确认】】 |
| 0x2213130d | AP→V | 断电通知：记录、应答，无动作 |
| 0x2223130c | AP→V | 取日志缓冲：记录、应答，不回复内容 |
| 其他 | | 记 `E ipc-tx … unhandled`；寄存器模式照常应答（SEND = 2 + tx-ack） |

---

## 8. 资源表与就绪握手

### 8.1 位置与访问

V:0x2_1250_0000，8 KiB（区域 15）。I/O 区域 + 8 KiB 后备缓冲：AP 读返回后备内容，写更新后备并逐次记 transcript（偏移、宽度、值，并解码为字段名）。支持 1/2/4/8 字节对齐访问（AP 用 `ldrb/strb`、32/64 位 load/store、一条 8 字节 store 写两个 u32）【确认】`p0-dep-copro_virtio.md` (A)2。非对齐访问照做并记 `X rsc-unaligned`。

### 8.2 发布内容（字节级，小端；未列出的字节全 0）

条目 0 起于偏移 0，AP 步长 0x378；只放 **1 个**条目（多条目时最后一个生效，且 AP/Vivian 步长不同）【确认】`p0-dep-copro_virtio.md` §3.1–3.3。

| 偏移 | 宽 | 字段 | 值 | 依据 |
|---|---|---|---|---|
| 0x000 | s32 | cvdev_cnt | 1 | Vivian 镜像模板【确认（镜像静态数据）】 |
| 0x008 | s32 | chan_num | 4（AP 上限 9；> 9 触发 UBSAN trap → panic【确认】critic-binary [R10]） | 同上 |
| 0x010 | u64 | vdev_shm_phys | 0x0000_0002_1250_2000 | 同上（AP 只打印） |
| 0x018 | u64 | shm_size | 0x0000_0000_00ff_e000 | 同上 |
| 0x020 | u32 | peer_domain | 4（→ AP kick 域 2，rx 通道 (4, peer_ipc_tx_chan)，vq MSI 11）。kick 域按 `[3,1,0,2][peer_domain−1]` 查表，越界取 0；只有 1、2、4 能申请到通道，其余值（含 0 与 ≥ 5）都在 `master_vdev_probe` 之前以 `failed to request ipc %d tx_kick_chan` 返回 -19，**不 panic**（旧文"0 = 本地路径、≥ 7 panic"的两条路径不可达） | 同上；映射与失败路径【确认】critic-binary [R10] |
| 0x024 | u32 | peer_ipc_ep | 0（AP 不用） | 同上 |
| 0x028 | u32 | peer_ipc_tx_chan | 0（AP 接收通道 (4,0)；必须 0：vq 中断写死 MSI 11） | 同上 |
| 0x02c | u32 | peer_ipc_rx_chan | 0（AP kick 通道 (2,0) → 环 1） | 同上 |
| 0x030 | 32+4+4 | chans[0] | `"rpmsg-tty-channel"`, src 0x401, dst 0x402 | 同上（AP 视角：src = AP 地址） |
| 0x058 | | chans[1] | `"brpc_server"`, 0x403, 0x404 | 同上 |
| 0x080 | | chans[2] | `"brpc_client"`, 0x405, 0x406 | 同上 |
| 0x0a8 | | chans[3] | `"rpmsg_chrdev:A55"`, 0x407, 0x408 | 同上；名字必须精确（copro_literpc 只认它）【确认】 |
| 0x170 | u8 | status | 0（**AP 拥有**，模型永不写） | 【确认】 |
| 0x171 | u8 | Vivian 自身状态 | 0（AP 不访问） | 【确认】 |
| 0x174 | u32 | num | 0x200（2 的幂；AP 在 find_vqs 时读） | Vivian DT `vring_num`【确认】 |
| 0x178 | u32 | align | 0x10 | Vivian DT `align`【确认】 |
| 0x180…0x1bf | | vring[0]/[1] {u64 dma, u64 da, u64 va, u32 num, u32 align} | 0（AP 写 dma/num/align） | 【确认】 |
| 0x1c0 | u64 | bufs_dma | 0（AP 在 DRIVER_OK 时写） | 【确认】 |
| 0x1d8 | u32 | bufs_len | 0（同上） | 【确认】 |
| 0x1f0 | u64 | slave_brpc_shm_dma_addr | 0（AP 只打印；真值未知） | 【推断】 |

通道名字段 32 字节、NUL 填充。通道地址的另一套来源（Vivian DT 交换 src/dst）与模板对 3 个通道不一致（`p0-dep-copro_virtio.md` §7.8）；AP 上这些地址无人监听，只影响 rpmsg 设备名【确认】。默认用模板；属性 `rsc-chans=dt` 切到 DT 版本：tty 0x401/0x402、brpc_server 0x405/0x406、brpc_client 0x403/0x404、rpmsg_chrdev:A55 0x408/0x407【推断：备选】。

### 8.3 AP 写入的跟踪

模型按字段解码每次写，并维护：
- 状态序列：期望 0 → 1 → 3 → 7（legacy，无 FEATURES_OK）【确认】。写 0 = 设备复位：立即停止 virtqueue 处理、忘记 vring 与缓冲地址，记 `E vdev-reset`。
- vring：写 `vring[i].num/align`（常为一条 8 字节 store）与 `vring[i].dma`；DMA 地址登记为 `ap:vring<i>`。num/align 与表中 0x174/0x178 不一致 → `X vq-geom`。
- 缓冲：0x1d8（u32 总长，原厂 0x80000）与 0x1c0（u64 基址，登记为 `ap:rpmsgbuf`），在 status = 7 之前写【确认】critic-binary [C8]。
- status 写入含 DRIVER_OK（bit 2）且 vring[0/1].dma 与 bufs 都非 0 → virtqueue 激活（§9），记 `E vdev-ready`。缺任一项 → `X vdev-incomplete`，不激活。
- 状态字节必须是纯存储：读回 = 上次写入；模型若自己置 bit 2，原厂 VRB probe 触发 `virtio_device_ready` 里的 **WARN_ON**（污点 W，继续执行，不 panic；原厂 CMDLINE 无 `panic_on_warn`）【确认】critic-binary [R12]。模型仍然永不写 0x170。
- 链路断开（`link-down` 钩子）或 D3hot 期间 AP 读到的是全 1（status = 0xff，原厂 copro_virtio 视为"PCIe 已死"），模型看不到这些读（§1.1、§16）【确认 QEMU 行为】。

### 8.4 发布与重新发布

- QEMU 复位时写入 §8.2 的内容。
- 每个新链路周期开始时（§1.1）重新发布：把 0x170、0x180–0x1df 清零，其余按 §8.2 重写。真机 Vivian 是否这样做未知（`open-questions.md`）【推断】。

### 8.5 0xa55 触发（就绪握手）

AP 侧事实【确认】critic-binary [C7]、`p0-dep-copro_virtio.md` §2.1–2.2：copro_virtio 上线时先申请 (4,0)（域 4 被强制为内存模式），**先同步读一次**环 2，读到 0xa55 就直接解析表（同步路径，不注册 MSI 11）；否则才注册 MSI 11（`a55_rsc_tbl_intr`）+ work（中断路径，每次 work 只取一个元素）。哪条路径取决于 0xa55 写入时刻与 copro_virtio 加载时刻的先后：P1-0 实测"域 4 上线 → copro_virtio 注册 MSI 11"在非 icount `-smp 2` 下 1.19 s、icount `-smp 1` 下 0.45 s，旧规格的时序（向量 13 解除屏蔽后约 0.61 s 写 0xa55）在两种模式下会走不同路径【确认】`logs/critic-emu-summary.log`。

**门控（评审后修订）**：属性 `a55-gate=vec11|hs`，默认 `vec11`。
- `vec11`（默认，参考运行用）：前提 = 握手到 H4 且 `hs-post-delay` 已过 **且** 观察到向量 11 由屏蔽变为未屏蔽（MSI 使能、`link = up`）。因为原厂的同步读在注册 MSI 11 之前，这样 0xa55 必然走中断路径，与内核调度、模块顺序无关【推断：由 AP 代码顺序推出】。clean-room 驱动若从不解除向量 11 的屏蔽（例：只用一个通道回调），模型在 H4 + post-delay 之后再等 `a55-vec11-timeout`（默认 5 s）仍未看到解除屏蔽时退回 `hs` 行为，记 `X a55-gate-timeout`。
- `hs`：前提只有握手到 H4 且 `hs-post-delay` 已过。copro_virtio 晚加载时走同步路径，用于专门覆盖同步路径的场景。

规则（避开原厂 copro_virtio 的重入崩溃窗口）【确认路径 / 推断时序】`p0-dep-copro_virtio.md` §2.4、§2.6：
1. 表已按 §8.4 发布。
2. 往环 2 写**恰好一个**元素 `{0xa55}`，推进 w，`vivian_msi(11)`；向量 11 被屏蔽时按 §6.5 进模型 pending（同步路径下，解除屏蔽时该元素已被消费 → `deferred-drop why=consumed`）。
3. 消费判据：环 2 的 r 追上 w（模型在每次后续动作前 DMA 读 r，或每 10 ms 轮询一次，直到消费）。
4. 补发：2 s 内未消费 → 只重发 MSI 11，不写新元素（AP 的 work 未运行时多次中断会合并，安全）。
5. **静默窗口**：从观察到消费（r == w）到观察到 status 变为非 0 之前，模型不得发任何 MSI 11，也不得往环 2 写任何东西。
6. 同一链路周期内不发第二个 0xa55。
7. status 出现 DRIVER_OK 之后，环 2 用于 vq 通知（§9.5）。
8. transcript 记 `S a55 state=sent path=irq|sync`：`irq` = 写入时向量 11 未屏蔽，`sync` = 写入时被屏蔽且随后在解除屏蔽前被消费。P3 只在两边 `path` 相同时比较 0xa55 之后的流（§14.3 N16）。

---

## 9. virtqueue（设备端）

### 9.1 基本参数

- legacy split ring，little-endian；无 EVENT_IDX、无 INDIRECT（AP 的特性只有 ACCESS_PLATFORM，bit 33；VERSION_1 是 bit 32）【确认】主线 `include/uapi/linux/virtio_config.h`、`p0-dep-copro_virtio.md` §4.2。
- 两个队列：vq0 = AP 的 "input"（AP 收；AP 往 avail 放空缓冲）；vq1 = AP 的 "output"（AP 发）【确认】。
- 布局按表中 num、align 计算：desc @ ring + 0；avail @ ring + 16·num；used @ align_up(avail + 6 + 2·num, align)。num 0x200、align 0x10 → avail 0x2000、used 0x2410、总 0x3416【确认】。
- 所有 vring 与缓冲访问经 PCI DMA（索引用 §6.4 的定宽辅助函数）；地址即 AP 写进表的 DMA 地址：原厂在 PCI 设备上设 32 位 DMA 掩码，`dma_alloc_attrs` 的句柄直接作为 `sg_dma_address`，握手 lo/hi、vring、LiteQueue 实例都取它；VRB 缓冲也在 `&pci_dev->dev` 上分配【确认】critic-binary [C17]。无 IOMMU 时 = 客体物理地址，< 4 GiB。
- **IOVA 窗口检查**（信息性）：AP 交给模型的任何 DMA 地址不在 [0xb000_0000, 0xf000_0000)（真机 SMMU IOVA 窗口，`open-questions.md` A8）时记一次 `X dma-outside-iova addr=… who=<ipcbuf|vring|rpmsgbuf|lqbuf>`，照常服务。`-m 2G` 时原厂地址恰好落在窗口内（`pa: 0xbdc00000`）【确认】`logs/critic-emu-p10-noicount.log`；这条用来抓住在错误设备上分配、仿真能过真机会挂的 clean-room 驱动。
- 缓冲：bufs_len / 512 = 每个 1024 字节；AP 收用前一半、发用后一半【确认】。描述符地址必须落在 [bufs_dma, bufs_dma + bufs_len)，否则 `X vq-addr` 并跳过该描述符。依据：Vivian 镜像里取 avail 描述符的函数把 `desc.addr` 减去一个基址再加到一个 va 基址上（VIV@0x513a74–0x513a88，本修订作者复看，与 `p0-dep-copro_virtio.md` §5 的描述一致）【确认（镜像，单人复核；基址即 bufs_dma 属【推断】）】。原厂 AP 靠 premapped + 厂商 VRB 预填地址保证这一点；主线 VRB 不设 premapped 时由 DMA API（dma-direct）得到同样的地址（`driver-plan.md` §5）。

### 9.2 状态

每个 vq：`last_avail`（模型私有，从 0 起）、`used_idx`（模型私有，写进 used.idx）。vdev 复位或链路 down 时清零。

### 9.3 vq1：消费 AP 消息（AP kick 字 2 时触发；激活时也扫一次）

```
loop:
  avail_idx = dma_read16(avail + 2)
  if last_avail == avail_idx: break
  head = dma_read16(avail + 4 + 2*(last_avail % num)); last_avail++
  desc = dma_read(desc_base + 16*head)            # {u64 addr, u32 len, u16 flags, u16 next}
  if desc.flags & NEXT: X vq-chain（只处理第一个描述符；AP 用单描述符）   # next 字段是空闲链残值，忽略
  check: addr 在缓冲区内, 16 <= len <= 1024, !(flags & WRITE)
  msg = dma_read(desc.addr, desc.len); hdr = msg[0:16]
  check: hdr.len <= len - 16
  rpmsg_dispatch(hdr.src, hdr.dst, msg[16:16+hdr.len])          # §10
  dma_write(used + 4 + 8*(used_idx % num), {u32 id = head, u32 len = desc.len})
  used_idx++; dma_write16(used + 2, used_idx)                    # 元素先于 idx
if 本轮处理了 ≥1 条 and !(dma_read16(avail) & VRING_AVAIL_F_NO_INTERRUPT): notify(vq1)
```
AP 对 vq1 关回调（avail.flags = 1），只在等发送缓冲时打开【确认】；模型遵守该提示（标准 virtio 设备行为）。

### 9.4 vq0：投递 V→AP 消息

```
send(src, dst, payload):            # len(payload) <= 1008
  if 无可用 AP 缓冲 (last_avail0 == avail0.idx): 放进待发队列（深度 512，溢出 X rpmsg-v2a-overflow）; return
  取 head、desc（同上），要求 flags & WRITE 且 desc.len >= 16 + len
  dma_write(desc.addr, rpmsg_hdr{src, dst, reserved 0, len, flags 0} + payload)
  used 元素 {id = head, len = 1024}                # 选择；真机 Vivian 疑似填 buf_size【推断】；AP 接受 ≤1024 且 hdr.len ≤ len−16
  used_idx++ 写 idx; notify(vq0)                    # vq0 的 avail.flags 照样检查
```
AP kick 字 1（vq0 有新空缓冲）时重试待发队列。

used.len 的依据：Vivian 镜像在投递路径（VIV@0x6f16fc 附近）把某个结构 +0x2c 处的字段作为长度传给“写 used”一类函数；该字段是否就是 buf_size 未经独立验证（critic-binary [U23]），所以 1024 是【推断】。AP 两种写法（`16 + hdr.len` 或 1024）都接受【确认】`p0-dep-copro_virtio.md` §5，模型取值不影响 AP 行为。

### 9.5 通知

- notify(q)：往环 2 写一个元素 `{q == 0 ? 1 : 2}`、推进 w、`vivian_msi(11)`【确认】`p0-dep-copro_virtio.md` §5.2。环满 → 按 §6.4 重试。
- 合并：若环 2 中尚未被消费的最后一个元素与本次相同，不再写新元素，只在它超过 2 s 未被消费时重发 MSI 11【推断：设计，AP 处理函数会排空整环并对整个 vq 调 `vring_interrupt`】。
- AP→V kick：环 1 元素首字（§7）；模型必须及时消费环 1（AP 满时只忙重试 500 次即丢 kick【确认】）——模型在门铃回调里同步处理，天然满足。

### 9.6 rpmsg 头

小端 16 字节：`u32 src @0, u32 dst @4, u32 reserved @8, u16 len @0xc, u16 flags @0xe`，数据 @0x10【确认】。MTU = 1024 − 16 = 1008【确认】。

---

## 10. rpmsg 路由（V 侧端点表）

| V 地址 | 端点 | 说明 |
|---|---|---|
| 0x000 | LiteRPC 名字服务（V 侧） | §11.1 |
| 0x406 | `brpc_tracking_svr` | 地址是**选择**：沿用 copro-sim（`sim.c` `ADDR_TRK`）；真机由 Vivian 名字服务分配，未知【推断】 |
| 0x407 | `brpc_eye_tracking_svr` | **同一个跟踪服务的第二个名字**，命令和队列都一样。名字和地址都是**假设**：来自 AP 侧驱动和 copro-sim 垫片（`monado/pico-swan`，那边名字服务也答 0x407），不是 Vivian 侧的证据【假设】。不注册这个名字的后果是驱动拿到 -11 后整个运行放弃眼动（M4 房间应用实测） |
| 0x410 | `sim_ctl_svr`（测试控制服务） | §16.1；沿用 copro-sim |
| 0x411 | 反向调用客户端（V 侧调用 AP 服务时用作 src） | §11.2；沿用 copro-sim |
| 0x402、0x404、0x406、0x408 | 资源表通道的 V 侧地址 | AP 不往这些地址发 LiteRPC 消息；收到时按目的地址分派（0x406 恰为 tracking），其余记 `E rpmsg … drop` |

属性 `svc-addr-tracking=`、`svc-addr-eye-tracking=`、`svc-addr-simctl=` 可改地址。未知目的地址 → `E rpmsg dir=a2v … drop`。
AP→V 消息的 src 是 AP 端点地址（LiteRPC 用户端点 0x400…0x7ff，AP 内核名字服务 = AP 地址 0）【确认】。V 侧回复的 dst = 请求的 src，src = 服务地址。

---

## 11. LiteRPC（V 侧）

帧格式（rpmsg 负载）【确认】`p0-dep-literpc-litequeue.md` §2：`u8 seqno; u8 rsv[7]; u8 data[1..1000]`。回复带回请求的 seqno，rsv 写 0，data 非空（协议里没有空负载：AP 写长度下限 17）。

### 11.1 V 侧名字服务（V 地址 0）

AP 客户端按名字连接时向**对端地址 0** 发服务名【确认】`p0-dep-literpc-litequeue.md` §3：
- 请求 data = 服务名，NUL 结尾，含 NUL ≤ 28 字节；不满足 → 回 0xffffffff。
- 回复 data = u32 小端：名字表命中 → 地址；否则 0xffffffff（AP 客户端据此返回 -EAGAIN）。
- 名字表（默认）：`brpc_tracking_svr` → 0x406，`sim_ctl_svr` → 0x410。属性 `ns-extra=name:addr,…` 追加。
- **不**解析 AP 本地的 `svr-*` 端点（copro-sim 会，真实系统不会：AP 发往地址 0 的查询只到 Vivian）【确认】`p0-dep-literpc-litequeue.md` §10.B。

### 11.2 V 侧调用 AP 服务（反向调用）

AP 侧名字服务在 **AP 地址 0**，由 AP 内核（原厂 copro_literpc 的 `svr-FIXED_ADDR_0`）实现：按端点名 `svr-<名字>` 查已打开的端点，回 u32 地址或 0xffffffff【确认】。V 侧客户端流程：
1. src = 0x411，dst = AP 0，seqno = s（初值 0x33，沿用 copro-sim），data = `"<名字>\0"`（含 NUL ≤ 28 字节：**超长会让 AP 内核 fortify BUG → panic**【确认】，模型必须先检查）。
2. 等回复（3 s）：0xffffffff → 调用失败 `no-server`。
3. 向得到的地址发请求（seqno s+1，data = 负载），等回复（3 s），校验 seqno。
4. 不要向 AP 上刚创建、尚未 open 完成的端点发消息（AP 接收回调可能解引用未赋值指针【推断】）——只向经名字服务解析到的地址发。

### 11.3 消息超时与并发

每个 V 侧客户端同一时刻只有一个未决请求（LiteRPC 无请求号，只有 seqno）。V 侧服务对 AP 请求同步处理、立即回复（tracking 的 START 也立即回复）。

---

## 12. brpc_tracking_svr

公共头（16 字节，小端）【确认】`re/tracking-notes.md`、`sim.c`：`u32 magic = 0x1234abcd; u32 total_len; u32 algo_id; u32 cmd`。头部追踪的 algo_id = 0x00200002（模型不校验，回显）。

| cmd | 名 | 请求长度 | 请求字段 | 模型行为 |
|---|---|---|---|---|
| 0x23 | createDataChannel | 0x98 | +0x10 数据类型码；+0x14 0；+0x18 char[33] 队列名；+0x58 通道号 | 在 COPRO 表建队列（已存在则复用）：名字 = 请求名；e_sz = 0x190（`SlamDataQueue`）否则 0x100；e_cnt = 16（沿用 copro-sim）；记 `E trk create-data-channel` |
| 0x0a | START | 0x18 | +0x10 追踪模式（原厂 3）；+0x14 旅行模式（0） | 记录参数；**不**自动启动位姿生产者（评审后修订，§13.5）：只有 `pose-producer=on` 时，START 且 `SlamDataQueue` 存在才启动 |
| 0x0b | STOP | 0x18 | 同上（通常 0,0） | 停止生产者 |
| 0x0e | DEINIT | 0x18 | | 停止生产者 |
| 0x25 | setPropertyData | 0xd0 | +0x18 key（≤ 92 字节）；+0x74 value（≤ 92 字节）：0x18 + 92 + 92 = 0xd0，与 createDataChannel 名字在 +0x18 一致，也是 pico-copro 的取法（`tracking.c:21-22`）【推断】 | 存入属性表（原厂 START 前只发 `ro.pxr.externalfunc` = "0"【确认】）。旧取法（key +0x10 / value +0x6b，合计只有 0xc6）作废；验证前 transcript 同时给出两种解码（`dec=a` / `dec=b`） |
| 0x20 | setAlgorithmParameters | 0x98 | +0x18 key；+0x58 value（≤ 63 字节），pico-copro 取法（`tracking.c:25-26`）【推断】 | 记录；同上给出两种解码 |
| 其他 | | | | 记 `E trk unhandled`，opRes = −22 |

所有命令的回复：24 字节 `{0x1234abcd, 0x18, algo_id(回显请求 +0x08), cmd, u32 return = 0, s32 opRes = 0}`（原厂日志 "return = %u, opRes = %d"【确认】；copro-sim 回 8 字节 0，与此相同）。magic 错或长度 < 16 → 不回复，记 `E trk bad-request`（与 copro-sim 一致）。total_len 与实际长度不符只记录。

---

## 13. LiteQueue（V 侧）

### 13.1 COPRO 表（区域 19 偏移 0）

V:0x2_13c0_0000，128 项 × 48 字节，无头部、无魔数【确认】`p0-dep-literpc-litequeue.md` §7：`char name[32]; u32 e_sz; u32 e_cnt; u64 addr`（addr = 队列缓冲的 **V 物理地址**，必须落在某个 inbound 窗口里）。
- 表页（0x2000）是 I/O + 后备：AP 读不记录（只计数），AP 写记录并解码（`ioctl 0x6c03` 会把一项清 0【确认】）；模型据此更新内部登记。访问宽度同 §8.1：支持 1/2/4/8 字节对齐访问，非对齐照做并记 `X lqtbl-unaligned`。
- 被 AP 清 0 的项：模型把该队列标为"已清除"、保留其缓冲；之后对同名队列的 createDataChannel 重新写回该项（同一缓冲、wr_idx 重置为 3）；清除期间 `produce <该队列>` 回 `no-queue`【推断：选择】。
- 队列缓冲从 V:0x2_13c0_2000 起按页分配，大小 `round_up(e_sz·e_cnt + 0x40, 4096)`（= AP mmap 要求的长度【确认】）。
- 复位时预建 `TestQueue`（e_sz 0x40，e_cnt 8），沿用 copro-sim 以复用 difftest 场景【推断：选择】。
- **模型建的每个队列**（预建、createDataChannel、`create-queue` 钩子）初始 wr_idx = 3，与 copro-sim 一致（`sim.c:190` 对所有队列都这样做）【确认 copro-sim 行为】/【推断：选择】。
- 新项写入顺序：先写缓冲内容与 wr_idx，再写表项（name 最后写，避免 AP 看到半个表项）。

### 13.2 队列格式与生产

`+0x00 u32 wr_idx`，`+0x40` 起 e_cnt 个 e_sz 字节槽；单生产者覆盖写，不查满；读者自持读索引【确认】。模型生产一个元素：写槽 wr_idx 的内容 → `smp_wmb()` → wr_idx = (wr_idx+1) % e_cnt。
- `produce <q> <n>`（钩子，§16）：元素内容沿用 copro-sim：字节 i = (seq·7 + i) & 0xff，`+0x10` 处 u32 = seq（seq 每队列从 0 递增）【确认】`sim.c`。钩子用的 seq 计数器与位姿生产者（§13.5）的计数器**分开**。

### 13.3 AP 实例（msg_id 0x22231308）

AP 在 (2,2) 发 5 字 `{0x22231308, dma_lo, dma_hi, size>>14, ctrl}`，原厂 ctrl = 0x00800020（类型 0、128 项），size>>14 = 0x400（16 MiB）【确认】。
- 模型：登记 `ap:lqbuf` = hi:lo、大小、项数；在 (4,2) 回 `{0x22231308, 0, 0, 0, 0x10000021}`。AP 只检查字 0、字 4 低 4 位 = 1（应答）、字 4 高 4 位 = 1（成功）；回复不得超过 28 字节（≥ 29 字节 → AP `__fortify_panic`）【确认】critic-binary [C21]。字 4 中间的 0x20 = 回显命令位段【推断：选择】。
- AP 重试（每 1.5 s，最多 51 次）时每次都回复（幂等）。
- AP 表在该缓冲偏移 0（128 × 48）。模型默认**不**建 AP 队列；钩子 `ap-queue <name> <e_sz> <e_cnt>` 经 DMA 在缓冲内页对齐处建队列并写表项（addr = AP DMA 地址）【推断：可选】。

### 13.4 状态页

`/dev/lq` 的状态页（mmap 偏移 0x12345000）是 **AP 内核内存**，由 AP 驱动按事件写；模型不能也不应写它【确认】。copro-sim 的 `state <idx> <val>` 命令在真实系统里没有对应物；要测 stall / 离线 / 挂起，用 §16 的钩子触发 AP 侧的真实事件。

### 13.5 SlamDataQueue 位姿生产者

- 元素 0x190 字节 = 0x20 字节头 + `algo_result_t`（0x170）【确认】`re/tracking-notes.md`。
- 头：`+0x00 u32 seq`、`+0x04 u32 0`、`+0x08 i64 发布时刻（V 时钟）`、其余 0【推断：AP 只读 +0x08】。
- `algo_result_t`（偏移相对元素 +0x20）：`pose`（+0x00，six_dof 0x70）、`pose2`（+0x70，上一帧位姿）、+0xe0 线速度 double[3]、+0xf8 线加速度、+0x110 角速度、+0x128 角加速度、其余 0【确认（布局）】`re/tracking-gaps-notes.md` (c)。six_dof：`i64 timestamp; double pos[3]; double rot[4]（w,x,y,z）; u8 status40 = 1; u8 confidence = 3; u16 0; u32 error_type = 0; double plane_height = 0; u8 plane_status = 0; u8 relocation = 0; …; float head_offset[3] @0x60 = 0`。
- 轨迹（确定性，只依赖 seq 与周期 T）：t = seq·T；绕 +Y 匀速 0.5 rad/s 偏航；位置 (0.1·sin t, 1.6, 0.1·cos t) m；速度 / 角速度取解析导数。数值不代表真机坐标约定（原始队列与应用位姿可能差绕 Z 90°，未定【推断】）。
- V 时钟：`v_ns = QEMU_CLOCK_VIRTUAL + vclock-offset`（默认 1 000 000 000 000 ns）；pose.timestamp = v_ns − 2 ms，头 +0x08 = v_ns。
- **默认关**（评审后修订）：属性 `pose-producer=off|on`（默认 off），或钩子 `pose on|off`。原因：difftest 第 2 步建 `SlamDataQueue`、第 3 步发 START、第 7 步读 avail 并 `produce SlamDataQueue 3`，若 START 自动起 100 Hz 生产者，读到的元素数取决于客体速度，两种内核之间（即使在 icount 下）都对不上，copro-sim 也从不生产位姿【确认】`pico-copro/difftest/driver.c:126-176`、`difftest/out/vendor.out`（`step7 read=3 [seq=0..2]`）。
- 速率：属性 `slam-rate-hz`（默认 100；TCG 下 1000 Hz 会显著拖慢客体）。开启时只在 START 有效、队列存在、`link = up` 时运行；生产者自己的 seq 从 0 起，与 `produce` 钩子的 seq 无关。
- `confidence` 字节：属性 `pose-confidence`（UINT8，默认 3 = 上文的值）。消费端（`pico_swan`）只把 `confidence == 1` 当作"位置有效"，所以给应用用的仿真要写 `pose-confidence=1`（阶段 B10，`docs/b10-devtools-qemu.md`）。
- 坐标基：属性 `pose-basis=raw|app`（默认 `raw` = 上文的写法，原始队列基）。`app` 时位置、四元数矢量部、线速度、线加速度、角速度一律按消费端换轴 `(x,y,z)→(−y,x,z)` 的**逆变换** `(x,y,z)→(y,−x,z)` 写入，于是消费端换轴之后应用看到的恰好是上文的轨迹（站立高度 y = 1.6 m、直径 0.2 m 的圆）：`app` 下写入的位置是 `(1.6, −0.1·sin t, 0.1·cos t)`、四元数 `(cos(t/4), sin(t/4), 0, 0)`。头部偏移为 0，不受影响；仍然只依赖 `seq` 与 T，无随机数、无宿主时间（阶段 B10）。
- 生产者事件在 transcript 里属背景类（`B`），比较时默认排除（§14.3）。

---

## 14. transcript v2（规范化记录）

### 14.1 行格式

```
<seq> <cls> <stream> <event> [key=value ...]
```
- `seq`：十进制行号（比较时去掉）。可选 ` @<ns>`（`transcript-vtime=on`）放行尾。
- `cls`：`A` = AP 发起的访问（陷入的 MMIO / 配置写）；`D` = 设备发起（MSI、DMA 写摘要、消息发送）；`S` = 协议级解码事件（握手、IPC 消息、rpmsg、服务）；`B` = 背景（生产者、轮询计数），默认不比较；`X` = 诊断（异常、错误配置），单独比较。
- `stream`：流键，用于分流比较（§14.3 N8）：`pci`、`iatu`、`dbi`、`ipc.d<d>c<c>`（原始访问与 virtio 原始字）、`lipc.<msg_id>`（解码后的 lite_ipc 消息按 msg_id 分流，不按通道）、`hs`、`rsc`、`vq0`、`vq1`、`rpmsg.v<addr>`、`lq`、`pm`、`hook`。
- 数值一律十六进制带 `0x`；地址与 AP DMA 地址按 §14.2 符号化。

原始访问行（`cls = A`）：
```
<seq> A <stream> R|W <space>+0x<off> <size> <value> [sym=<字段名>] [val=<符号值>] [xN]
```
`space` ∈ `cfg dbi hdma iatu mbx plc.scp plc.a55 plc.sh0 plc.sh1 cpuss rsc lqtbl bar2 bar4`（后两者仅用于 iATU miss）。`sym` 例：`ib3.LOWER_BASE`、`c2.SEND`、`c0.DR0`、`vring0.dma`、`status`、`e5.name`。

### 14.2 事件词汇（`cls ∈ D S X B` 与配置观察）

| 事件 | 键 | 含义 |
|---|---|---|
| `reset` | | QEMU 复位 |
| `pci-cmd` | mem bme | Command 位变化 |
| `msi-cfg` | en mme addr=sym data=base | MSI 配置变化（addr 符号化为 `its`/`v2m`，data 只记"基值"符号） |
| `msi-mask` | v m=0/1 | 单个向量屏蔽变化 |
| `msi` | v [pending=1 \| deferred=1 \| deferred-drop why=…] | 设备发 MSI；被屏蔽时进模型 pending，解除屏蔽时补发或按过期规则丢弃（§6.5） |
| `link` | state=up/down/suspended cycle=N | §1.1 |
| `iatu-commit` | r en base=barN+off limit=… target=V:… size ref=ok/mismatch/extra | §3.3 |
| `iatu-ready` / `iatu-miss` | | 9 窗口齐 / 翻译失败（`X`） |
| `ipc-tx` | d c mode=reg/mem n w=[…] | AP→V 消息（只列本次写过的 DR / 按 msg_id 已知长度截断，N9） |
| `ipc-rx` | d c mode=reg/mem w=[…] | V→AP 消息 |
| `ipc-ack` | d c | AP 对 (4,c) 写 2 |
| `hs` | state=req/ringinfo/resp/done/failed base=ap:ipcbuf size n esz retry=K [early=1] | 握手（`early=1`：由 AP 的 SEND = 0 提前进入 H4，§5.3） |
| `rsc-publish` / `vdev-status` / `vq-setup` / `vdev-ready` / `vdev-reset` | from to / q ring=ap:vringQ num align / bufs=ap:rpmsgbuf len | §8 |
| `a55` | state=sent/consumed/msi-retry path=irq/sync | 0xa55（§8.5） |
| `kick` / `notify` | q | AP→V kick / V→AP 通知 |
| `vq-used` | q head buf=rpmsgbuf[i] len | 每个被处理的描述符 |
| `rpmsg` | dir=a2v/v2a src dst len [seq=+k] data=<hex…> [sha=<8 位>] | 每条 rpmsg 消息（data 最多 256 字节，超出给 sha256 前 8 位） |
| `ns` | side=v/ap name addr | 名字解析 |
| `trk` | cmd algo … | tracking 命令 / 回复 |
| `lq` | op=create/destroy/ap-instance/produce name e_sz e_cnt addr wr | LiteQueue |
| `pm` | op=cpuss-238/cpuss-240/d3hot/d0/suspend-req | §15 |
| `hook` | cmd=… src=simctl/scenario/qmp | 测试钩子 |

### 14.3 规范化规则（让两个不同内核的记录可比）

由离线工具（建议 `S/qemu/test/tnorm.py` + `tdiff.py`）执行；模型写原始 v2 记录，规范化不在模型里做（除 N1、N2 的开关）。
- **N1** 去掉 `seq`。**N2** 去掉时间戳（默认 `transcript-vtime=off`）。
- **N3 地址符号化**：模型维护登记表，把值或地址落在已知区间者写成 `<符号>+off`：`barN`（BAR 总线地址）、`ap:ipcbuf`、`ap:vring0/1`、`ap:rpmsgbuf`（再细化为 `rpmsgbuf[i]+off`，i = (addr − base)/1024）、`ap:lqbuf`；未登记的 AP 地址按首次出现顺序记 `ap:?k`。iATU 的 base/limit 写成 `barN+off`。
- **N4 AP 端点地址**：rpmsg 的 AP 侧地址按首次出现顺序重编号为 `ape#k`（AP 内核名字服务固定为 `ape0`=地址 0）；原值放在 `raw=` 里不参与比较。
- **N5 seqno**：LiteRPC seqno 记为相对每个 AP 端点首个 seqno 的增量 `+k`（原厂 seqno 随机起始）。
- **N6 轮询合并**：同一空间 / 偏移 / 值的连续读（中间无对该对象的写）合并为一行，次数 `xN` 不比较。适用于 SEND、status、CPUSS +0x238 等。
- **N7 排除**：`cfg` 空间原始访问（tnorm 默认丢弃；骨架 `vivian-ep.c` 目前 `transcript-config` 默认为 true，P1-0 transcript 有 228 行 cfg，且随拓扑与内核的枚举过程变化【确认】；MSI 的使能 / 屏蔽变化改由解码事件 `msi-cfg` / `msi-mask` 记录）、`B` 类、`X` 类（单独比较）、`hs` 的 `retry` 计数、`msi-mask`（单独流，不进语义比较）、`ipc-ack spurious=1`（AP 对没有未决消息的 (4,c) 写 2：原厂 liteipc 在域 4 上线时对 (4,0) 写一次【确认】）。只有存储语义的寄存器（dbi、hdma、iATU outbound 块、邮箱 +0x00…+0x1c、CPUSS 其余偏移）的访问在语义比较里只按"访问过的寄存器集合 + 次数"汇总一行，不逐行比（原厂 iATU 清除循环会写邮箱区 +0x04）。
- **N8 分流比较**：按 `stream` 拆分，各流内比顺序；流之间的交错不比较（例：LiteQueue 建实例与握手、kick 与名字查询的相对顺序随内核调度变化）。lite_ipc 消息的 `mode=reg/mem` 是传输细节，语义比较不比（原厂 LiteQueue 建实例命令可能在握手前以寄存器模式发出，clean-room 驱动可能在握手后以内存模式发出）。`--strict` 时比全局顺序与 mode。
- **N9 去陈旧字**：寄存器模式 `ipc-tx` 只列本次门铃前 AP 写过的 DR；内存模式元素按 msg_id 已知长度截断（0x2223130a 握手 6 字、0x22231308 5 字、kick 1 字；未知 msg_id 记 7 字并标 `len=?`）。
- **N10 寄存器堆按提交点比较**（`--semantic`，默认）：iATU 比较每个 `iatu-ready` 时刻的激活窗口集合快照（不比单次 commit、原始写的宽度和次序；原厂会先关 32 个区域，clean-room 只碰 9 个）；资源表比较每次 status 写入时的字段值；邮箱比较解码后的消息。原始 `A` 行保留用于排错（`--raw`）。
- **N11 确定性**：参考记录用 `-icount shift=0,sleep=off -smp 1 -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm`，内核命令行加 `norandmaps`，initramfs 固定（`SOURCE_DATE_EPOCH`），模型 `pose-producer=off`；在这些条件下同一内核两次运行原始记录必须逐字节相同（原厂栈 + 骨架已实测成立【确认】`logs/critic-emu-summary.log`；带用户态 LiteRPC 时还依赖 `norandmaps`：pico-copro 用 `CLOCK_MONOTONIC ^ pthread_self()` 播种 seqno【确认】`pico-copro/src/literpc.c:77-82`）。〔B6 注 2026-12-11：那个 seqno 种子还依赖"虚拟时钟本身是确定的"。QEMU 11.1.4 在 `-icount … sleep=off` 下有一个窗口会让 `QEMU_CLOCK_VIRTUAL` 多跳一段取决于宿主调度的量（主线循环在 vCPU 执行片段尚未计入指令计数时 warp），于是**只有**这个 seqno 会变、其余记录与用户输出不变；`qemu/patches/0003-*.patch` 关掉了该窗口，机理、因果验证与残留风险见 `docs/b6-integration.md` §6。〕不同内核之间只比 N1–N18 之后的语义结果。

**语义比较（`tdiff --semantic`，评审后补充）**：N1–N11 不足以让两种内核的记录可比，下列与时序相关的内容会留下差异【确认】critic-completeness：vq0 kick 跟随 AP 批处理、通知合并取决于 AP 消费速度；`msi` 行；`ipc-ack` 只在寄存器模式出现；环 r/w 写回随批处理变化；握手请求重发次数取决于 AP 注册回调的时刻；与模式切换赛跑的 0x22231308 回复导致 AP 1.5 s 后重发；`a55 state=msi-retry`；LiteRPC seqno 字节以原样出现在 `data=` 里；AP 名字服务回复里的 u32 AP 端点地址未重编号；关机时原厂跑事件 6 拆除（status 0/1 写、liteipc 下线）而 clean-room 计划没有定义同样的关机路径。因此语义比较按流把记录看成"不同协议消息的序列"：
- **N12** 丢弃 `kick`、`notify`、`msi`、`ipc-ack`、环 / vring 索引写回、`vq-used` 行（只把各自的条数作为信息输出）。（finalize 注：P3 修复阶段起这些条数也比较，允许清单可放行精确差值；N13 只在重试流折叠；N5 按时期计基——现行规则见 `docs/p3-fixes.md` §1.3。）
- **N13** 同一流内连续相同的消息折叠成一条（吸收重发与重试：握手请求、0x22231308 命令 / 回复、`a55 msi-retry`）。
- **N14** `rpmsg` 行 `data=` 中 LiteRPC 帧的第 0 字节（seqno）掩码为 `??`；AP 名字服务回复（src = AP 地址 0）里的 u32 地址按 N4 的 `ape#k` 映射改写。
- **N15** 引入 `ap:*` 符号的值（握手字 2–3、0x22231308 字 1–2）在打印该行**之前**登记，使该行本身就是符号化的。
- **N16** 0xa55 两边 `path` 不同时，`rsc` / `vq*` / `rpmsg` 流的比较只报告"路径不同"并跳过（门控默认保证相同，§8.5）。
- **N17** 两份记录都截断在运行器的 `hook cmd=echo __END__`（`p0-feasibility.md` §8 (g)）处；之后的关机 / 拆除流量不比较。
- **N18** 只在一侧出现的流或字段必须列在显式的允许清单文件 `S/qemu/test/tdiff-allow.txt`（每项写明理由）里，否则报差异。

**验收自测**：同一内核的 `-smp 1` icount、`-smp 2` icount、`-smp 2` 非 icount 三种运行之间，`tdiff --semantic` 必须为 0 差异；做不到就说明规则还不够，不能拿去比两种内核。

### 14.4 记录内容清单

全部陷入访问（BAR0、PL320、CPUSS、资源表、LQ 表页写）；全部 MSI（含被屏蔽）；全部 IPC 消息（两向、两模式）；握手各步；资源表字段写与状态序列；vring 激活；每个被处理的描述符；每条 rpmsg 消息（两向）；名字解析；tracking 命令与回复；LiteQueue 控制消息（建实例、建 / 删队列）；PM 握手；钩子动作；链路状态变化。

---

## 15. PM：CPUSS 控制页与挂起请求

### 15.1 CPUSS 页（V:0x4020_8000，经窗口 7）

| 偏移 | 语义 | 依据 |
|---|---|---|
| +0x238 | AP 写 1 → `pm-ack-delay`（默认 20 ms）后读回 3；AP 写 0xffffffff → 复位为 0，记 `pm op=suspend-ack-done` | 原厂挂起：写 1，每 2–2.5 ms 读一次直到 3（最多 2000 次），然后写 0xffffffff；超时则挂起失败【确认】`p0-dep-copro_pcie.md` §3.5 |
| +0x240 | 存储（AP 写 0xaabb 并期望读回） | 恢复握手，失败不致命【确认】 |
| 其余 | 存储，复位 0 | |

### 15.2 挂起请求与 D 状态

- 钩子 `suspend`：在 (4,1) 发 `{0x22131309, 0…}`（MSI 12）。原厂 AP 收到后走 copro_pm 挂起流程（事件 4 → runtime suspend → copro_pcie 链路挂起：CPUSS 握手、保存配置、D3hot、`msm_pcie_pm_control` 桩）【确认 AP 侧路径】。模型不得主动发此消息。
- PM 能力写 D3hot → `link = suspended`：暂停生产者，V→AP 消息与 MSI 延后到 D0；写 D0 → 恢复。原厂恢复后会重做 iATU 编程（提交点照常记录）并写 +0x240【确认】。
- D3hot 期间 QEMU 核心卸下全部 BAR：AP 的 BAR 访问读全 1、写丢弃且不进模型，transcript 只有 `pm op=d3hot`（§1.1）【确认】`logs/critic-emu-qemu-source.log`。原厂挂起流程在 D3hot 之前完成 CPUSS 握手，恢复时先回 D0 再访问 BAR【确认 AP 侧顺序】`p0-dep-copro_pcie.md` (C)9–10。

---

## 16. 测试钩子（确定性场景）

三种入口，命令词汇相同；全部记 `S hook`：
1. **`sim_ctl_svr`**（V 地址 0x410，可经名字服务解析）：客体用户态经 LiteRPC 发文本命令，模型回文本结果（与 copro-sim 兼容的子集）。走被测栈本身，因此与内核无关。
2. **场景文件**：属性 `scenario=/stageb/<path>`，每行 `<虚拟时间 ms> <命令>`，由 `QEMU_CLOCK_VIRTUAL` 定时器执行。
3. **QMP**：`qom-set <dev> hook "<命令>"`（交互调试用，时序不可复现）。

**sim_ctl 文本语义**（照 copro-sim `sim.c:321-378`，评审后补充；difftest 的逐字节输出依赖它）【确认 copro-sim 行为】：
- 请求 = LiteRPC 负载（帧头 8 字节之后），在第一个 NUL 处或负载结尾处截断，当作 C 字符串（最长 1099 字节）。
- 回复 = 结果字符串的字节，**不带** NUL（例：600 字节的 `echo` 请求得到 595 字节回复，`vendor.out` 的 `step11 send600 ret=0 out_len=595`）。
- 解析：`produce %63s %u`、`call %63s %999[^\n]`、`echo ` 前缀取其后全部；其他无法解析的命令回 `unknown`。
- `call` 在 3 s 内没有拿到回复（含名字服务回 0xffffffff）一律回 `no-server`（不另设 `timeout`，与 copro-sim 一致）。

| 命令 | 效果 | 回复 |
|---|---|---|
| `echo <s>` | 无 | `<s>` |
| `produce <q> <n>` | 按 §13.2 生产 n 个元素 | `ok <n>` / `no-queue` |
| `create-queue <name> <e_sz> <e_cnt>` | 建 COPRO 队列（wr_idx = 3） | `ok` / `full` |
| `call <svr> <payload>` | §11.2 反向调用 AP 服务 `<svr>`；sim_ctl 的回复延后到调用完成（最多 3 s） | `reply:<data>` / `no-server` |
| `suspend` | §15.2 | `ok` |
| `ipc-stall on\|off` | §5.3：AP→V 门铃不应答（模拟 Vivian 卡死，测 AP 超时） | `ok` |
| `link-down` / `link-up` | 见下 | `ok` |
| `heartbeat on\|off` | §7 | `ok` |
| `ap-queue <name> <e_sz> <e_cnt>` | §13.3 | `ok` / `no-instance` |
| `pose on\|off` | 位姿生产者开关（§13.5，默认关） | `ok` |
| `msi-test [v]` | 链路 up 时把向量 v（缺省 = 0…31 全部）各发一次，走 §1 的发送规则（未注册的被屏蔽向量进 pending） | `ok <n>` |
| `ns-query-raw <hex>` | V 侧客户端（0x411）把 `<hex>` 原样作为名字查询发往 AP 地址 0（**不**做 §11.2 的 NUL 检查），用于 ABI 测试的 panic 陷阱输入；只在自写栈上用 | `ok` / AP 回复的十六进制 |
| `lq-reply-len <n>` | 下一次 0x22231308 回复改为 n 字节（n > 28 触发原厂 fortify panic）；只在自写栈上用（finalize 注：一条 IPC 消息最多 7 字 = 28 字节，n > 28 时模型只发 28 字节并记 `X lq lq-reply-len … why=max-7-ipc-words`，原厂实测不 panic，这个陷阱不可达，见 `docs/p3-fixes.md` F2） | `ok` |
| `a55-gate vec11\|hs` | 等同属性（§8.5），必须在链路周期开始前设置 | `ok` |
| `state …` | copro-sim 专有（直接改状态页），真实系统无对应；P3 运行器把它映射为 AP 侧真实事件（`driver-plan.md` §7.2） | `unsupported` |

**`link-down` / `link-up`**（评审后补充）：
- `link-down`：把 BAR 容器上的全部 vspace 别名子区域 `memory_region_set_enabled(false)`，BAR 兜底 MMIO 返回全 1、写丢弃（只记一行 `X link-down-access` 计数，不逐次记录）；不发 MSI、不做 DMA；`link` 置 down，协议状态按 §1.1 清空。
- `link-up`：恢复别名映射；**不**自行增加 `cycle`，链路周期只由配置位的 `down → up` 转换推进（§1.1）。
- AP 自己不会发现断链（没有唤醒 GPIO），所以 `link-up` 之后 AP 会一直卡住，直到 sysfs remove / rescan（finalize 注：clean-room 栈上 unbind/bind 也会开始新的链路周期并恢复，原厂栈两者都不能恢复，见 `docs/p3-fixes.md` F3）。运行器流程固定为：`link-down` → `echo 1 > /sys/bus/pci/devices/<bdf>/remove` → `link-up` → `echo 1 > /sys/bus/pci/rescan`。
- 断链期间原厂代码若读 BAR 会得到全 1（status 0xff、表字段全 1），可能踩到 `p0-feasibility.md` §3.5 的陷阱；P1-9 必须保证断链期间没有原厂代码解析 BAR 数据，或把 panic 记为预期结果【推断】。
- 拓扑 1/2 下另可用 QMP `device_del` / `device_add` 做真正的热拔插。

D3hot 与 `link-down` 不同：D3hot 下 BAR 由 QEMU 核心卸下（§1.1），模型只记 `pm op=d3hot`。

AP 侧的 stall / 离线 / 移除（原厂 `copro_pci_set_stall`、LiteQueue debugfs、PCI remove/rescan）不由设备触发，属于驱动侧测试辅助（`driver-plan.md` §7.2）。原厂唤醒 GPIO（`copro_wake-gpio` 上升沿）需要模型驱动 virt 的 PL061 输入线，现有机器代码不支持（`open-questions.md` A9）。

---

## 17. 假设、未知与选择的回退

| # | 项 | 选择 / 回退 | 标记 |
|---|---|---|---|
| 1 | BAR 预取属性、真实大小、class/rev、能力偏移 | 骨架现值（64 位非预取，64 KiB / 16 KiB / 128 MiB，PM/MSI/PCIe @0x40/0x50/0x70） | 【推断】驱动不检查（含 BAR 大小）【确认】critic-binary [C16] |
| 2 | DW 寄存器复位值 | 全 0，存储语义 | 【推断】 |
| 3 | iATU 区域数 | 24（0x3000 / 0x200）；原厂清 32 个，越界部分落邮箱存储 | 【推断】 |
| 4 | iATU 未匹配访问的结果 | 读全 1、写丢弃、`X iatu-miss` | 【推断】 |
| 5 | MSI 被屏蔽时是否锁存 | 锁存，由模型自管 pending 实现（§6.5），不依赖 QEMU 的 pending 位 | 【推断】真机未知 |
| 6 | 寄存器模式 tx-ack 时延 | 0（同步） | 【推断】，AP 要求 ≤ 1 s【确认】 |
| 7 | 握手触发时刻、重发策略、各段延时 | 向量 13 解除屏蔽 + 500 ms；未收到 ring info 才每 2 s 重发（≤ 60 次），收到后永不再发；H3 超时与 post-delay 各 1 s；AP 早期缓存 ≥ 2 份请求导致握手失败是已知失败模式（§6.6） | 【推断】真机行为未知；AP 侧缓存 / 状态机【确认】critic-binary [R6][C5] |
| 8 | 握手请求除首字外的内容 | 全 0 | 【推断】AP 不检查【确认】 |
| 9 | 环头 +0x00、+0x14…+0x3f | 不读不写 | 【推断】 |
| 10 | 资源表内容 | Vivian 镜像模板；通道地址模板版（属性可切 DT 版） | 【确认（镜像静态数据）】/ 运行时改写与否【推断】 |
| 11 | 链路重建后是否重新发布表并重发 0xa55 | 是 | 【推断】 |
| 12 | used.len 填法 | 1024 | 【推断】（Vivian 侧未独立验证，critic-binary [U23]）；AP 两种都接受【确认】 |
| 13 | brpc_tracking_svr 的 V 地址 | 0x406（copro-sim） | 【推断：选择】 |
| 14 | tracking 回复的 return / opRes | 0 / 0 | 【推断】 |
| 15 | createDataChannel 建的队列 e_cnt、非 Slam 队列 e_sz | 16、0x100（copro-sim） | 【推断：选择】 |
| 16 | setPropertyData / setAlgorithmParameters 的字段偏移 | key 0x18 / value 0x74；key 0x18 / value 0x58（pico-copro 取法）；transcript 给出两种解码 | 【推断】 |
| 17 | LiteQueue AP 实例回复字 4 | 0x10000021 | 【推断】，AP 只看低 4 位与高 4 位【确认】 |
| 18 | SlamDataQueue 头 +0x00/+0x0c…、algo_result_t 未知字段 | 0 | 【推断】 |
| 19 | 位姿速率、轨迹、V 时钟偏移 | 100 Hz、§13.5、1e12 ns | 【推断：选择】 |
| 20 | CPUSS +0x238 应答时延 | 20 ms | 【推断】，AP 上限约 4–5 s【确认】 |
| 21 | Vivian 写 AP 内存的通路 | 模型直接 `pci_dma_*` | 【推断】真机走 outbound iATU / HDMA |
| 22 | 0x22131309、心跳 | 默认不发；仅钩子 | 【推断】 |
| 23 | 0xa55 门控 | `a55-gate=vec11`（等向量 11 解除屏蔽 → 中断路径）；`hs` 用于覆盖同步路径 | 【推断：选择】，路径依赖时序【确认】 |
| 24 | 位姿生产者 | 默认关；`pose-producer=on` / 钩子 `pose on` 开启；seq 与 `produce` 分开 | 【推断：选择】 |
| 25 | 模型建的队列初始 wr_idx | 3（全部队列，同 copro-sim） | 【推断：选择】 |
| 26 | AP DMA 地址不在真机 IOVA 窗口 | 照常服务，记 `X dma-outside-iova` | 【推断：选择】 |
| 27 | `link-down` 期间的 BAR 行为 | 别名禁用、兜底全 1；`link-up` 不推进 cycle | 【推断：选择】 |

---

## 18. 源码布局（`S/qemu/overlay/hw/misc/vivian/`，在骨架之上）

骨架已有 `vivian-ep.{c,h}`（PCI 外形、BAR 容器 + 兜底 MMIO、MSI、复位、属性）与 `vivian-log.{c,h}`（v1 记录）【确认】`p1-qemu-build.md` §5–6。建议新增（每个 `.c` 加进 `meson.build`）：

| 文件 | 内容 | 依赖 |
|---|---|---|
| `vivian-ep.c/.h`（扩展） | 链路状态机、config 写观察、属性、子模块初始化 / 复位分发 | 全部 |
| `vivian-dw.c` | BAR0：dbi/hdma 存储、iATU 寄存器堆、翻译表、别名重建、参考表校验 | vspace、log |
| `vivian-vspace.c` | Vivian 地址空间容器、RAM 区、I/O 区注册、AP DMA 辅助（带符号登记） | log |
| `vivian-mbox.c` | PL320 通道寄存器、寄存器模式收发、tx-ack、域 4 发送队列 | ipc |
| `vivian-ipc.c` | 内存模式环、握手状态机、V 侧 IPC 路由（msg_id 表） | mbox、vspace |
| `vivian-rsc.c` | 资源表模板 / 发布、AP 写解码、状态序列、0xa55 触发 | ipc、vq |
| `vivian-vq.c` | split ring 设备端（vq0 投递 / vq1 消费、通知合并） | rsc、ipc |
| `vivian-rpmsg.c` | rpmsg 头、V 侧端点表、路由、待发队列 | vq |
| `vivian-literpc.c` | LiteRPC 帧、V 侧名字服务、反向调用客户端 | rpmsg |
| `vivian-svc-tracking.c` | brpc_tracking_svr | literpc、lq |
| `vivian-svc-simctl.c` | sim_ctl_svr + 钩子命令解析（与场景文件 / QMP 共用） | literpc、hooks |
| `vivian-lq.c` | COPRO 表与队列、AP 实例、`produce`、位姿生产者 | vspace、ipc |
| `vivian-pm.c` | CPUSS 页、挂起请求、D 状态 | ipc |
| `vivian-hooks.c` | 场景文件定时器、QMP `hook` 属性 | 全部 |
| `vivian-log.c/.h`（扩展为 v2） | 行格式、cls/stream、符号登记表、轮询合并开关 | — |

测试（`S/qemu/test/`）：qtest 脚本可以不启动内核、直接扮演 AP（写 ECAM、写 BAR、在客体 RAM 里布置环和 vring、读回 MSI 计数），按层做单元测试：`qtest-vivian-msi.py`（§1 发送规则、§6.5 模型 pending 与过期规则、`msi-test`）、`qtest-vivian-iatu.py`、`-mbox.py`（寄存器模式 + 握手 + 内存模式）、`-virtio.py`（资源表、0xa55 规则、vq0/vq1、rpmsg 往返）、`-literpc.py`（名字服务、tracking、反向调用）、`-lq.py`。再加 `tnorm.py` / `tdiff.py` / `tdiff-allow.txt`（§14.3，含验收自测）。之后才上原厂内核（`p0-feasibility.md` §6 的分步计划）。

---

## 19. 评审后修订（2026-12-10）

依据：`out/p0-reports/critic-binary-evidence.json`、`critic-emulation-feasibility.json`、`critic-completeness.json`；本修订作者复核了对应日志（`logs/critic-binary-evidence.log`、`logs/critic-emu-*.log`、`logs/critic-completeness-*.log`），并复看了 Vivian 镜像 VIV@0x513a74–0x513a88 与 VIV@0x6f16fc 附近（只描述行为，不引用反汇编）。
- §0：明确 imu / timesync / HDMA（B6）在 P1–P3 范围外。
- §1：BAR 大小改为"驱动不检查，隐含需求"；MSI 32 已在原厂内核实测；新增强制的 MSI 发送规则（`msi_notify` 断言、不查 MSI Enable / BME）与 DMA 结果检查。§1.1：D3hot 时 QEMU 卸下全部 BAR。
- §3.3：拓扑 0 的 64 位 iATU 值与拓扑 2 的 32 位值都已实测。
- §5.3：门铃模式改为按 AP 的 SEND = 0 前导判定，AP 提前切换时模型跟进。§5.5：向量表经复核；端点 MSI 投递待 `msi-test` 验证。
- §6.4：索引用定宽 DMA 辅助函数、与负载分开写；越界索引视为环损坏。§6.5：改为模型自管 MSI 锁存，补发进 transcript。
- §6.6：补充 AP 侧早期缓存 / 回放与状态机；重发只在未收到 ring info 时进行；H3 超时、post-delay 改为 1 s；AP 提前切换检测；H2–H4 期间 (4,0..2) 消息排队；H3 之后绝不再发 0x2223130a。
- §8.2：peer_domain 失败路径改为 -19（不 panic）。§8.3：status bit 2 是 WARN。§8.5：0xa55 门控 `a55-gate=vec11|hs`，transcript 记 `path`。
- §9.1：DMA 地址来源升为【确认】；新增 IOVA 窗口检查；描述符地址换算改为单人复核的【确认（镜像）】。§9.4：used.len 1024 降为【推断】。
- §12：START 不再自动起生产者；0x25 / 0x20 字段偏移改为 0x18 起。§13：所有模型队列 wr_idx = 3；清除项的处理；表页访问宽度；位姿生产者默认关、seq 分开。
- §14.2–14.3：新增事件键；N7 cfg 行由 tnorm 丢弃；N11 加 `norandmaps` 等条件；新增语义比较规则 N12–N18 与验收自测。
- §15.2、§16：D3hot 说明；sim_ctl 文本语义；新钩子 `pose`、`msi-test`、`ns-query-raw`、`lq-reply-len`、`a55-gate`；`link-down` / `link-up` 的精确行为与运行器流程；`call` 超时回 `no-server`。
- §17：更新 #1、#5、#7、#12、#16，新增 #23–#27。

