# P0 依赖与行为图：copro_liteipc（门铃 / 邮箱 IPC，寄存器模式与内存模式）

范围：`vendor_dlkm/lib/modules/copro_liteipc.ko`（vermagic `6.12.58-android16-6-maybe-dirty-4k`，与 vendor_boot ramdisk 中的副本逐字节相同），
以及它的全部使用者（copro_*.ko、time_sync.ko、hmd_pm.ko、msm_drm.ko、vivid.ko、用户态 `/dev/lite-ipc`）。只做静态分析，没有运行原厂模块。

标记：【确认】= 直接由反汇编 / 数据段 / 字符串读出（给出模块:函数@.text 地址），或由脚本对原厂文件复核；【推断】= 由上下文推出，未逐条验证。

证据文件（都在 `S/out/dep/p0-dep-copro_liteipc/`，由原厂二进制生成，不分发）：
- `liteipc.annot.s`：copro_liteipc 全量带重定位标注的反汇编；`users/<模块>.annot.s`：各使用者模块；`*.strings.txt`、`liteipc.{data,rodata}.txt`。
- `tools/koannot.py`、`kodata.py`、`kostrings.py`、`callsites.py`：生成上述文件的脚本（在 `psl-stageb-base:1` 里跑）。
- `tools/verify_facts.py` + `verify.log`：把本文引用的 113 个常量 / 表项 / 字符串对原厂 .ko 复核一遍，结果 **113 PASS / 0 FAIL**。
  复跑：`drun -- python3 /stageb/out/dep/p0-dep-copro_liteipc/tools/verify_facts.py /fwfs/vendor_dlkm/lib/modules`。

引用缩写：L = copro_liteipc，V = copro_virtio，P = copro_pcie，PM = copro_pm，Q = copro_litequeue，R = copro_reset，T = time_sync，E = bd_event。
`L:func@0x1234` 指该模块 .text 内的地址。

用到的公开资料：主线 Linux 6.12.58 `drivers/mailbox/pl320-ipc.c`、`include/linux/interrupt.h`（/kcache 里的 tarball）；ARM PL320 IPCM 的寄存器命名。

---

## 0. 结论速览

1. 【确认】每个“通道”就是一个 **ARM PL320 IPCM 邮箱**的寄存器块（0x40 字节）：AP 只碰 `+0x20`（SEND）和 `+0x24…+0x3c`（DR0–DR6），
   布局、取值（1 = 发送，2 = 应答）、7 个数据字、1000 ms 应答超时都与主线 `pl320-ipc.c` 一致。Vivian 设备树里对应节点的 compatible 是 `"vivian,pl230"`（节点名 `pl320@…`）。
2. 【确认】方向固定：域 1/2/3/5（BAR2 里的四个 PLC 区）全是 **AP→Vivian 发送通道**；域 4（BAR0+0x8000 的 PCIe_MAILBOX，9 个通道）全是 **Vivian→AP 接收通道**。
3. 【确认】MSI：接收 = `11 + 通道号`（域 4 通道 1–8 → 向量 12–19，由 liteipc 注册；通道 0 → 向量 11，由 copro_virtio 自己注册）；
   tx-ack：域 2（A55）= 20–22，域 3（SH）= 23–25，域 1（SCP）= 26–28；域 5 无 tx-ack。copro_pcie 要求 EP 恰好给出 **32 个 MSI 向量**。
4. 【确认】lite_ipc 的 32 位 msg_id 自带路由：`[31:28]` = 发送域，`[27:24]` = 发送通道，`[23:20]` = 接收通道（永远在域 4），收到的消息按“接收通道 + 首字 == msg_id”分发。
   设备树 `lite_ipc` 节点里的 `tx-chan-idx / rx-chan-idx` **驱动根本不读**。
5. 【确认】内存模式只覆盖 A55 的 3 对通道（域 2 通道 0–2、域 4 通道 0–2），6 个 8 KiB 环放在 AP 分配的一块 0xc000 字节缓冲区里；握手由 **Vivian 先发请求**，走 msg_id `0x2223130a`。
6. 【确认】怪癖：`request_ipc_channel()` 对域 2 / 域 4 的通道**无条件置为内存模式**（不看握手结果）。唯一的调用者是 copro_virtio，
   所以 `rsc_tbl_ready`（0xa55）和 virtqueue 通知在原厂 AP 模块上**只能经内存环送达**；握手不成功则 virtio/rpmsg 起不来【后半句为推断】。
7. 【确认】`rsc_tbl_ready` = 域 4 通道 0、MSI 11、单字 0xa55；vq 通知也是 MSI 11；AP→Vivian 的 kick 通道号来自 Vivian 写的资源表。

---

## 1. 模块 init / probe 模型

### 1.1 模块入口

【确认】`init_module`（L:.init.text@0x4）：先 `copro_ipc_driver_init()`（建 debugfs 根目录 `copro_ipc`，注册 platform driver `copro-ipc`），
再注册 platform driver `lite-ipc`。任一失败经 `trace_report(0x900, NULL, "[liteipc] FAULT:…")` 记录并返回错误。无模块参数。

| platform driver | of_match | probe / remove |
|---|---|---|
| `copro-ipc` | `"bytedance,copro-ipc"`（每个域一个节点） | `copro_ipc_probe` / `copro_ipc_remove` |
| `lite-ipc` | `"bytedance,lite-ipc"` | `lite_ipc_probe` / `lite_ipc_remove` |

### 1.2 `copro_ipc_probe`（L@0x1d8c）消费的设备树属性

| 属性 | 类型 | 必需 | 处理 |
|---|---|---|---|
| `ipc-domain` | u32 | 必需 | 只接受 1–5，否则 `invalid ipc_domain`，返回 -EINVAL；同一域已被占用 → `dmain_ipc %d is busy`，-EBUSY【确认 @0x1ddc–0x1e14, 0x21ec–0x2248】 |
| `channel-count` | u32 | 可选 | 读失败或 ≥ 10 → 警告 `invalid chan_cnt` 并取 3【确认 @0x1e50–0x1e90】。注意：域 1/2/3 的上线代码写死处理 3 个通道，域 4 写死 9 个；该值只决定“通用初始化循环”的次数，所以实际必须 ≥ 3（域 4 必须 9）【确认，见 1.5】 |
| `busy-retry-cnt` | u32 | 可选 | 缺省 5000（缺失时 dev_err 一行日志）【确认 @0x1eb4–0x1ed8】 |
| `busy-retry-interval-min` | u32（µs） | 可选 | 缺省 1000【确认 @0x1ef8–0x1f1c】 |
| `busy-retry-interval-max` | u32（µs） | 可选 | 缺省 1000；若小于 min 则取 min【确认 @0x1f3c–0x1f70】 |

`lite-ipc` 节点：`lite_ipc_probe`（L@0x6cc4）**不读任何属性**。模块里不存在 `tx-chan-idx` / `rx-chan-idx` 字符串【确认：verify.log】。

原厂 AP 设备树（dtbo_064，`a55_ipc`…`lite_ipc`）取值：

| 节点 | ipc-domain | channel-count | busy-retry-cnt | interval min/max |
|---|---|---|---|---|
| scp_ipc | 1 | 3 | 5000 | 1000 / 1000 |
| a55_ipc | 2 | 3 | 5000 | 1000 / 1000 |
| sh_ipc | 3 | 3 | 5000 | 1000 / 1000 |
| pcie_ipc | 4 | 9 | 5000 | 1000 / 1000 |
| sh_ipc1 | 5 | 3 | 100 | 1000 / 1000 |

### 1.3 `copro_ipc_probe` 的步骤【确认】

1. 取 `ipc_devs[domain-1]`（模块内静态数组，5 项，每项 0xba8 字节），记下 `dev`、`domain`，初始化互斥锁，读上表属性。
2. 给每个通道初始化 debugfs 用的锁和链表。
3. 以名字 `"ipc_pcie_notify-<domain>"` 调 `copro_cons_register(name, desc)`，`desc = { u64 mask = 0x43; u32 prio = 1; cb = copro_ipc_pcie_link_state_notify; priv = ipc_dev }`（@0x2160–0x21ac）。
   失败 → `register pcie bevent failed`，清空槽位并把错误码作为 probe 返回值。**没有 -EPROBE_DEFER**。
4. 若 `copro_pci_get_pci_dev() != NULL`，立即 `copro_ipc_set_online(ipc_dev, 1)`；否则只打印 `PCIe not ready during probe for ipc domain %d.`（@0x21b4–0x2290）。
5. `platform_set_drvdata`，打印 `copro IPC driver probed successfully.`，返回 0。

### 1.4 与 copro_pcie / copro_pm 的顺序依赖

- 【确认】`copro_cons_register` 是 bd_event 的 `bevent_comsume_register(&copro_bevent, …)` 的薄包装（P@0x84；E@0xa6c）。它只把消费者按 prio 排进链表，**注册时不回放当前状态**；
  管理器未初始化时返回 -EINVAL。所以 copro_pcie 模块必须已 init（模块依赖保证）。
- 【确认】回调原型 `int cb(const char *name, int event, void *priv)`（L@0x3a58）：`event == 1` → 上线；`event == 0` 或 `6` → 下线；其他值只报 `received UNKNOWN pcie bevent`。mask 0x43 = 事件 0、1、6 的位图。
- 【确认】copro_pcie 推送这些事件的位置：`copro_pci_probe` 成功收尾处推 1（P@0x5328–0x533c，sync 参数 = 0）；`copro_pci_remove_common` 推 0 或 6（P@0x6184–0x6198，sync 参数 = 1）。
- 【确认】`bevent_push` 的 sync = 1 路径在调用者上下文里以 10 µs 为步长忙等消费者处理完，**等满 60 s 就 `panic`**（E:bevent_push@0xd0–0x1f4，`sync wait %lu sec timeout`）。
  所以 liteipc 的下线回调必须在 60 s 内返回。正常情况下它很快；唯一的长路径是 `kthread_stop` 等握手线程退出，而线程在“反复 `lite_ipc_init`”阶段不检查停止标志
  （最多 5001 次 × `msleep(10)`，见 4.3 第 1 步）→ `lite-ipc` 设备缺失时拆链路有触发该 panic 的风险【推断，未运行】。
  事件 4/5（stall 置位 / 清除，P@0x3c48、0x3d08）liteipc 不订阅，而是在每次发送 / 接收前直接查 `copro_pci_get_stall()`。
- 【确认】`copro_pci_get_pci_dev()` 只有在 PCI 设备已 probe 且内部“就绪”标志非 0 时才返回非空（P@0x3ba8）。
- 【确认】`lite_ipc_probe` 末尾调用 `copro_pm_ipc_register(lite_ipc_init, 0x22131309, lite_ipc_register_msg_cb, lite_ipc_send)`（L@0x6d8c–0x6dec）。
  copro_pm 里该函数不检查自己的设备指针就写入（PM@0x160–0x168）→ **copro_pm 的 platform 设备（DT `"bytedance,copro-pm"`）必须先 probe**，
  否则是空指针写（配置里 PANIC_ON_OOPS=y）【空指针后果为推断，未运行】。
- 【确认】`lite_ipc_init()` 只要求相关域的 `copro-ipc` 节点已 probe（不要求在线）；`lite_ipc` 设备未 probe 时返回 NULL（`lite_ipc_pdev is NULL.`）。
  使用者（如 time_sync 的 probe，T@0x438–0x460）遇到 NULL 直接以 -EINVAL 失败，不重试。

### 1.5 `copro_ipc_set_online(ipc_dev, 1)` 做什么（L@0x23b4）【确认】

触发：probe 时 PCI 已就绪；或 bevent 1。已在线则只打印 `is already online`。按顺序：

1. `copro_pci_get_region(region_tbl[domain-1], &res)`，把 `res.virt` 记为该域寄存器基址。失败 → `failed to get resoucre of ipchw`，回滚在线标志。
2. 建 debugfs 目录（`/sys/kernel/debug/copro_ipc/<设备名>/`）。
3. 全局环缓冲区尚未分配时 `copro_buffer_alloc("liteipc", 0xc000, GFP_KERNEL)`（所有域共用一块）；失败只报 FAULT `failed to allocate copro ipc ring buffer` 并继续，
   但域 2 / 域 4 随后的环头初始化不检查空指针（L:copro_chan_mode_init@0x417c–0x41e4）→ 这次分配实际上必须成功【后果为推断，未运行】。
4. 通用通道初始化（循环 channel-count 次）：索引、类型 = 4（空闲）、completion、三个 busy-retry 参数、`irq_warn_threshold = 5000`（µs）。
5. 按域建立通道（见第 2 节表）：注册 MSI、把通道标为“可用”、对有环的通道初始化环头并在“环已初始化”位图里置位。
   域 4 通道 0 额外执行一次 `copro_ipc_clear_ack()`，此时为寄存器模式 → **向 PCIe_MAILBOX 通道 0 的 SEND 写 2**（@0x31b0–0x31bc）。
6. 若 6 个环都已初始化（即域 2 和域 4 都上线过）、握手状态为 0、缓冲区存在、线程不存在 → 创建并唤醒内核线程 `ipc_handshake_thread`（@0x35f4–0x3710）。
   否则打印 `rb_chan not all init ready`。
7. 打印 `ipc domain %d set to online successfully.`。

下线（bevent 0/6、remove）：各通道置“不可用”、`copro_pci_msi_free`、清环位图；`kthread_stop` 握手线程、握手状态清 0、**6 个 A55 通道的模式清回寄存器模式**；
最后一个域下线时 `copro_buffer_free`；基址清空（@0x2540–0x2fb8）。重新上线时环头重新初始化（读写索引归零），握手重新开始。

---

## 2. 通道模型

### 2.1 寄存器块

【确认】通道 `c` 的寄存器块 = 该域区域基址 + `c * 0x40`（L:copro_ipc_bar_recv@0x9dc–0x9f0 等）。AP 只访问：

| 偏移 | PL320 名 | AP 的用法 |
|---|---|---|
| +0x00 … +0x1c | SOURCE / DSET / DCLEAR / DSTATUS / MODE / MSET / MCLEAR / MSTATUS | **从不访问**（源 / 目的 / 屏蔽由 Vivian 固件预先配置）【确认：全模块只有 +0x20、+0x24… 的 readl/writel】 |
| +0x20 | SEND | 0 = 空闲，1 = 有消息待取，2 = 已应答 |
| +0x24 + 4·i（i = 0…6） | DR0 … DR6 | 7 个 u32 数据字 |

域 → 区域（`region_tbl`，L:.rodata+0x1a0 = {4,5,6,3,7}；区域表见 P:`copro_pci_space_info`）【确认】：

| ipc-domain | AP 节点 | region id / 名字 | AP 侧地址 | Vivian 侧（经 inbound iATU，见 lowlevel-notes §3） | Vivian DT 节点 |
|---|---|---|---|---|---|
| 1 | scp_ipc | 4 SCP_PLC | BAR2 + 0x0000 | 0x4000_0000 | `pl320@40000000` |
| 2 | a55_ipc | 5 A55_PLC1 | BAR2 + 0x1000 | 0x4061_3000 | `pl320@40613000` |
| 3 | sh_ipc | 6 SH_PLC0 | BAR2 + 0x2000 | 0x4080_0000 | `pl320@40800000` |
| 4 | pcie_ipc | 3 PCIe_MAILBOX | BAR0 + 0x8000 | （EP 控制器自身的寄存器空间） | `pl320@42e00000`【推断，见 6.3】 |
| 5 | sh_ipc1 | 7 SH_PLC1 | BAR2 + 0x3000 | 0x4080_1000 | `sh_pl320@40801000` |

### 2.2 方向与角色【确认】（L:set_online 各域分支；类型值见 debugfs `ipc_read`@0x5278–0x529c：1 = MSG_RX，2 = MSG_TX）

| 域 | 通道 | 类型 | 说明 |
|---|---|---|---|
| 1 / 2 / 3 | 0,1,2 | TX（AP→Vivian） | 每通道一个 tx-ack MSI；发送后等对端应答 |
| 5 | 0…channel-count-1 | TX | 无 MSI（id = -1），通道标志 bit0 = “不等应答”（@0x2874–0x28cc） |
| 4 | 0 | RX（Vivian→AP） | liteipc **不**为它注册 MSI，留给 copro_virtio（MSI 11） |
| 4 | 1…8 | RX | 每通道一个 rx MSI + 一个 tasklet |

- 通道是**单向**的：数据只沿一个方向走，反方向只有“应答”（接收方向 SEND 写 2 → 发送方收到 tx-ack 中断）。
- 没有硬编码的收发配对；配对只存在于 lite_ipc 的 msg_id 里（发送通道 nibble + 接收通道 nibble）。
- 【推断】域 4 的 9 个接收通道按发送者分组：0–2 ← A55，3–5 ← SH（传感器中枢 / 相机 MCU 侧），6–8 ← SCP。
  依据：Vivian DT `pl320@42e00000` 的 9 个五元组第 4 列（源）依次为 0,0,0,6,6,6,8,8,8、第 5 列（目的）全是 5（LiteRPC 域号里 AP = 5）；
  且与 AP 侧各 msg_id 的用法吻合（A55 服务 rx = 1/2，SH 的时间同步 rx = 5，SCP 的启动协议 rx = 6）。

### 2.3 MSI 向量映射【确认】

`copro_pci_msi_request(id, handler, name, data)`（P@0x38c4）= `request_threaded_irq(pci_irq_vector(pdev, id), handler, NULL, IRQF_TRIGGER_RISING | 0x200000, name, data)`，
所以 id 就是 EP 的第 id 个 MSI 向量。成功返回 Linux irq 号（非 0），request 失败返回 0，PCI 设备不存在返回 -ENODEV（调用者把非 0 一律当成功）。

| (域, 通道) | rx 向量 | tx-ack 向量 | 注册者 / irq 名 |
|---|---|---|---|
| (4, 0) | 11 | — | copro_virtio：`a55_rsc_tbl_intr`，之后换成 `a55_rx_vq_intr`（V@0x85c、0x296c） |
| (4, c)，c = 1…8 | 11 + c = 12…19 | — | liteipc `lite-ipc-rx`（L@0x3274–0x3330） |
| (2, c)，c = 0…2 | — | 20 + c | liteipc `lite-ipc-tx-ack`（L@0x28e4、0x2994、0x2a44） |
| (3, c)，c = 0…2 | — | 23 + c | 同上（L@0x2fc0、0x3070、0x3120） |
| (1, c)，c = 0…2 | — | 26 + c | 同上（L@0x3354、0x3404、0x34b4） |
| (5, c) | — | 无 | — |

- liteipc 自己用 17 个向量（12–28）；加上 copro_virtio 的 11 共 18 个。另见：copro_virtio 的 SH vdev 变体用 14（`sh_rx_vq_intr`，与 liteipc 的 (4,3) 冲突，原厂 DT 里 SH vdev 是 disabled）；
  copro_reset 用 31（`hard_heartbeat`）。
- 【确认】copro_pcie 用 `pci_alloc_irq_vectors(pdev, 32, 32, PCI_IRQ_MSI)`（P@0x3aa0–0x3ab8），拿不到恰好 32 个就失败 → EP 必须是 **MSI（不是 MSI-X）且 Multiple Message Capable = 32**，RC 侧 MSI 控制器要支持多向量 MSI。

### 2.4 中断处理函数【确认】

都以 `thread_fn = NULL` 注册 → **硬中断上下文**的 primary handler（除非内核命令行强制 threadirqs）。

**tx-ack：`copro_ipc_tx_ack_handler`（L@0x4238）**
- 校验 irq 号（不符 → `bad irq %d, except %d`，IRQ_NONE）；持通道自旋锁，若“正在等应答”标志为真则 `complete()`；tx-ack 计数 +1；返回 IRQ_HANDLED。
- **不读写任何寄存器**。也就是说 AP 不会像主线 pl320-ipc 那样在应答中断里把 SEND 清 0。

**rx：`copro_ipc_rx_handler`（L@0x3bb0）**
1. rx 中断计数 +1。若该通道 tasklet 正在跑且为内存模式 → 直接返回。
2. 持通道自旋锁；通道不可用 → 返回。
3. 寄存器模式：按 DR0→DR6 顺序**固定读 7 个字**（@0x3c90–0x3cf0）；内存模式：从环里一次最多取 8 条（每条 7 个字）。
4. 调 `copro_ipc_clear_ack()`：寄存器模式下**向本通道 SEND 写 2**；内存模式下什么都不做。**应答先于分发**（@0x3cfc–0x3d0c）。
5. 对每条消息调 `lite_ipc_notifier_call_chain(通道号, 7 个字)`（仍在硬中断里、仍持锁）。
6. rx 消息计数累加；内存模式下循环到环空；单次中断累计 ≥ 16 条时改为调度 tasklet 后返回（@0x3dcc–0x3de0, 0x3ee8）。
- rx handler **不读 SEND**，不检查它是否为 1。

**`copro_ipc_rx_tasklet`（L@0x3f10）**：仅内存模式用。`disable_irq_nosync(rx irq)` → 循环取环并分发直到空 → `enable_irq`。

SEND 寄存器谁写什么（汇总）：

| 场景 | 写入者 | 值 |
|---|---|---|
| AP 发送，寄存器模式 | AP | 1（写完 DR 之后）。之后 AP **不再写 0**；对端应答写 2，下次发送只要求“读到的值 ≠ 1” |
| AP 发送，内存模式 | AP | 先 0，写环、推进写索引后再 1 |
| AP 接收，寄存器模式 | AP | 2（读完 7 个字之后） |
| AP 接收，内存模式 | AP | 不写 |
| 域 4 上线时 | AP | 通道 0 写一次 2 |

---

## 3. 寄存器模式线上协议

### 3.1 AP 发送

**阻塞发送 `copro_ipc_send_msg(chan, data, words, flags)`（L@0xc10，模块内部函数，未导出；`lite_ipc_send*`、debugfs、`copro_ipc_trigger` 用它）**【确认】

1. 参数检查（`copro_ipc_chan_check`，L@0x7c8）：通道非空、类型为 TX、域在线、（flags bit0 = 0 时）`copro_pci_get_stall()` 为假、通道可用、`words ≤ 7`、`words > 0` 时 data 非空。
2. 持通道自旋锁（关中断）。若“正在等应答”为真 → 忙。
3. **读一次** SEND：等于 1 → 忙（@0xd34–0xd50）。
4. 复位 completion；按 DR0、DR1… 顺序写 `words` 个字；向 SEND 写 1（@0xedc–0xf2c）。
5. 通道标志 bit0（域 5）为 0 时置“正在等应答”；tx 计数 +1；解锁。
6. 域 5：直接返回 0。其他域：`wait_for_completion_timeout(250 jiffies)`（HZ=250 → 1000 ms）；清“正在等应答”；
   超时 → `wait chan (%d) for tx_ack timeout`，返回 -ETIMEDOUT（@0xf64–0xfc8）。**超时后 SEND 仍是 1**，后续发送会一直判忙。
7. “忙”的处理：flags bit1（non-block）= 0 时 `usleep_range(interval_min, interval_max)` 后整体重试，最多再试 `busy_retry_cnt` 次（原厂 5000 × 1 ms ≈ 5 s；域 5 为 100 ms）；
   用尽或 bit1 = 1 → `chan %s %u is busy (timeout %llu us), try again!`，返回 -EBUSY（@0xda8–0xed8）。

**非阻塞发送 `copro_ipc_send_msg_non_block(chan, data, words)`（L@0x10dc，导出；copro_virtio 用）**【确认】

1. 同样的参数检查（总是查 stall）。
2. 持锁；**连续最多读 200 次** SEND（无延时），仍为 1 → `chan %d [mode %u] is busy, try again!`，返回 **-EAGAIN**（@0x11bc–0x11f4, 0x12cc–0x1300）。
3. 写 DR、SEND 写 1。**不等 tx-ack**，也不置“正在等应答”（之后到来的 tx-ack 中断只加计数）。

### 3.2 AP 接收

- 中断路径见 2.4。同步读 `copro_ipc_recv_msg(chan, buf, words)`（L@0x130c）：寄存器模式下直接读 DR0…DR(words-1)（不看 SEND），返回 1；调用者自己再调 `copro_ipc_clear_ack()` 写 2。
- `copro_ipc_clear_ack(chan)`（L@0xae4）：通道为内存模式 → 空操作；域基址为空 → `RX-ACK domain %d offline`；类型不是 RX → `chan %d wrong type %d`；否则 SEND 写 2。

### 3.3 返回值 / 超时一览【确认】

| 情况 | 阻塞发送 | 非阻塞发送 | recv |
|---|---|---|---|
| 成功 | 0 | 0 | 收到的条数（寄存器模式恒为 1） |
| 通道空 / 类型不符 / words ≥ 8 / data 空 | -EINVAL | -EINVAL | -EINVAL |
| 域未上线、通道未就绪 | -ENODEV | -ENODEV | -ENODEV（三者在持锁后的二次检查里若发现通道已被释放，分别返回 -ENODEV / -EINVAL / -EINVAL） |
| PCIe stall | -EIO（flags bit0 可跳过检查） | -EIO | -EIO |
| 对端没取走上一条（SEND == 1）/ 环满 | 重试后 -EBUSY | -EAGAIN | — |
| 1000 ms 内没有 tx-ack | -ETIMEDOUT | 不等 | — |
| 内存模式环空 | — | — | -EAGAIN |

### 3.4 由此推出：远端（设备模型 + Vivian 侧服务）在寄存器模式下必须做的事

**AP 敲门（AP 向 PLC 区某通道的 SEND 写 1）时：**
1. 读 DR0…DR6（AP 只写了前 `words` 个，其余是旧值；lite_ipc 消息的 DR0 = msg_id）。
2. 处理完后把该通道 SEND 改成 2（至少要改成“不是 1”，否则 AP 的下一次发送判忙）。
3. 域 1/2/3：**在 AP 写 1 之后 1000 ms（客户机时间）内**发对应的 tx-ack MSI（20+c / 23+c / 26+c）。域 5：不需要 MSI，只需把 SEND 改掉。
   同步在 MMIO 写回调里立刻发 MSI 也安全：AP 写 1 时关着中断并持锁，“正在等应答”在同一临界区里置位【确认 @0xedc–0xf58】。
4. 对 `copro_ipc_send_msg_non_block` 发来的消息同样处理（多发一个 tx-ack 无害）。

**远端要给 AP 发消息时（PCIe_MAILBOX 通道 c）：**
1. 写 DR0…DR6（lite_ipc 消息：DR0 = 完整的 32 位 msg_id，且 c 必须等于 msg_id 的 `[23:20]`）。
2. SEND 置 1（AP 不读它，但为了与真机一致应当置）。
3. 发 MSI `11 + c`。
4. AP 在硬中断里读 7 个字后向该通道 SEND 写 2 —— 这就是“AP 已取走”的信号；**在看到 2 之前不要覆盖 DR 发下一条**【推断：AP 自己作为发送方就是这么做的】。

---

## 4. 内存模式

### 4.1 哪些通道、环在哪【确认】

- 表 `chan_map_ring[域][通道]`（L:.rodata+0x1b4，6×9 个 u32）：域 2 通道 0/1/2 → 环 1/3/5；域 4 通道 0/1/2 → 环 2/4/6；其余全 0（无环）。
  **只有 A55 的 3 个发送通道和 3 个接收通道有内存模式**；域 1/3/5 和域 4 通道 3–8 永远是寄存器模式。
- 一块缓冲区：`copro_buffer_alloc("liteipc", 0xc000, GFP_KERNEL)`，由 **AP 分配**（AP 内存，经 PCIe DMA 地址暴露给 Vivian）。环 k（1…6）位于 `(k-1) * 0x2000`：

| 缓冲区偏移 | 环 | 通道 | 生产者 / 消费者 |
|---|---|---|---|
| 0x0000 | 1 | (2,0) | AP 写 / Vivian 读 |
| 0x2000 | 2 | (4,0) | Vivian 写 / AP 读 |
| 0x4000 | 3 | (2,1) | AP 写 / Vivian 读 |
| 0x6000 | 4 | (4,1) | Vivian 写 / AP 读 |
| 0x8000 | 5 | (2,2) | AP 写 / Vivian 读 |
| 0xa000 | 6 | (4,2) | Vivian 写 / AP 读 |

### 4.2 环布局（每个 0x2000 字节）【确认】（初始化：L:copro_chan_mode_init@0x4124、set_online@0x3228–0x3240；读写：@0xc90–0xd10、0x1c00–0x1d60；debugfs 列 `mem(r/w/n)`）

| 偏移 | 类型 | 含义 |
|---|---|---|
| +0x00 | u32 | AP 初始化为 0，之后不访问（含义未知；**没有 magic / 版本**） |
| +0x04 | u32 | 元素个数 n = 254（0xfe） |
| +0x08 | u32 | 元素大小 = 32 |
| +0x0c | u32 | 读索引 r（**消费者**更新） |
| +0x10 | u32 | 写索引 w（**生产者**更新） |
| +0x14 … +0x3f | — | AP 不访问 |
| +0x40 + 32·i | 32 字节 | 第 i 个元素，i = 0…253（0x40 + 254×32 = 0x2000） |

- 元素格式：就是寄存器模式的 DR0…DR6 —— 前 `words*4` 字节是数据字（lite_ipc 消息首字 = msg_id），**没有长度字段、没有序号**；
  AP 写入时只拷贝 `words*4` 字节，槽位其余部分是旧数据；AP 读出时 lite_ipc 路径固定取 28 字节，copro_virtio 取 4 字节。
- 空：`r == w`。满：`(w + 1) % n == r`（最多同时存 253 条）。
- AP 生产（`__copro_ipc_xmit_mem`）：判满 → 向该通道 SEND **写 0** → 把数据拷进槽 w → 内存屏障 → `w = (w+1) % n` 写回 → 向 SEND **写 1**。不等任何应答，立即返回 0。
  满：阻塞版按 busy-retry 重试后 -EBUSY；非阻塞版立即 -EAGAIN。
- AP 消费（`copro_ipc_mem_recv`）：`r != w` 时逐条拷出、`r = (r+1) % n`，直到追上 w 或达到上限（中断路径 8 条 / 次，`copro_ipc_recv_msg` 1 条 / 次），最后把 r 写回 +0x0c。
- 门铃：AP→Vivian 仍是 SEND 写 1（前面多一次写 0）；Vivian→AP 仍是 rx MSI（11 + c）。AP 在内存模式下**不向 SEND 写 2**，也**不等 tx-ack**。

### 4.3 握手【确认】（L:copro_ipc_mem_handshake_thread@0x42f8、liteipc_init_msgcb@0x475c）

线程何时启动：见 1.5 第 6 步（域 2 与域 4 都上线之后，原厂 DT 顺序下是 pcie_ipc 上线那一刻）。全程走 lite_ipc，msg_id = **0x2223130a** → 发送 (2,2)，接收 (4,2)，此时都是寄存器模式。

状态变量（握手状态）：0 = 空闲，1 = 等对端请求，2 = 已收到请求，3 = 成功，4 = 失败。

1. 线程置状态 1；循环 `lite_ipc_init(0x2223130a)`，失败则每 10 ms 重试，最多 5001 次（每 100 次报一行错），用尽 → FAULT `failed to create liteipc mgr for handshake`，线程空转。成功后注册回调。
2. **等 Vivian 先发请求**：可中断等待，超时 30000 jiffies（120 s）。回调规则：收到首字为 0x2223130a 的消息且状态为 1 → 状态 2（**不检查其余字**）。
   超时 → FAULT `wait for copro handshake request timeout`，注销，线程空转。
3. AP 发 6 个字（24 字节）到 (2,2)，阻塞发送（要 tx-ack MSI 22，1 s）：

| 字 | 值 |
|---|---|
| 0 | 0x2223130a |
| 1 | 0xc000（缓冲区总大小，日志名 mem_size） |
| 2, 3 | 缓冲区的 64 位 DMA 地址，低字在前（日志名 ipc_chan_addr）= 缓冲区 scatterlist 第一项的 dma_address |
| 4 | 0xfe（元素个数） |
| 5 | 0x20（元素大小） |

   注意线上顺序是“个数在前、大小在后”，与日志打印顺序相反（@0x4434–0x443c）。发送失败 → `send ipc memory data to copro failed, ret = %d`，注销，线程空转。
   报文里**不带通道↔环的对应关系**，远端必须按 4.1 的固定约定去算。
4. 等 Vivian 的应答：超时 2500 jiffies（10 s）。回调规则：状态 2 时再收到首字 0x2223130a 的消息 → **字 1 == 0 → 状态 3（成功）**，否则状态 4；其他状态下收到 → 状态 4。
   超时 → FAULT `wait for copro response timeout (ipc mem data handshake)`；状态 4 → FAULT `bad state for copro %d expect 3`。两者都注销并空转。
5. 状态 3：注销 lite_ipc 上下文，把 (2,0)(2,1)(2,2)(4,0)(4,1)(4,2) 六个通道置为内存模式，打印 `ipc mem mode handshake successfully`（@0x46f4–0x4734）。

失败后果：
- 【确认】握手失败 / 超时后线程一直空转，**不重试**，直到某个域下线再上线（下线时 kthread_stop 并把状态清 0）。之后才到的请求会落入“无匹配上下文”（只有一行错误日志）。
- 【确认】握手用 `lite_ipc_init`（flags = 0）→ 线程注册回调**之前**到达的请求不会被回放，等于丢失（见 5.2 的 early message）。
- 【确认】等请求 / 等应答两处等待的唤醒条件都包含“线程被要求停止”。若下线发生在“等请求”阶段，线程被唤醒后**仍会先把第 3 步的环信息发出去一次**再退出
  （域 2 还在线时远端会看到一条没有前因的环信息；域 2 已下线则发送以 -ENODEV 失败）（@0x44ac–0x4550）。
- 【确认】经 `get_ipc_channel` 的 lite_ipc 用户在握手失败时继续用寄存器模式，功能不受影响。
- 【确认 + 推断】经 `request_ipc_channel` 的 copro_virtio 通道不看握手结果、总是内存模式（见 4.4）→ 握手不成功时远端不知道环地址，`rsc_tbl_ready` 送不进来，virtio / rpmsg / LiteRPC 起不来。

### 4.4 `request_ipc_channel` 强制内存模式【确认】

`request_ipc_channel(domain, chan, type)` 在登记类型、置“可用”之后，**若 domain 是 2 或 4 就把该通道模式置 1（内存模式）**（L@0x14b8–0x14dc），与握手状态无关；`release_ipc_channel` 不恢复。
- 域 4 通道 ≥ 3 或域 2 通道 ≥ 3 没有环（环指针为空），被这样请求后一收发就是空指针 → 调用者只能请求通道 0–2。
- 唯一调用者是 copro_virtio（全部模块的未定义符号扫描结果）。因此 (4,0) 从 copro_virtio 上线那一刻起就是内存模式；
  此时若远端用寄存器方式送 0xa55（写 DR0 + SEND=1 + MSI 11），AP 读的是空环，打印 `UNKNOWN recv_data: 0`，`copro_ipc_clear_ack` 也是空操作 → 消息被忽略（V:rsc_tbl_ready_work@0x15bc–0x1644）。

---

## 5. 导出 API

导出符号共 15 个【确认：`__ksymtab_strings`】：`request_ipc_channel`、`release_ipc_channel`、`copro_ipc_send_msg_non_block`、`copro_ipc_recv_msg`、`copro_ipc_clear_ack`、
`copro_ipc_trigger`、`copro_ipc_peek_msgs`、`lite_ipc_init`、`lite_ipc_init_with_flags`、`lite_ipc_register_msg_cb`、`lite_ipc_send`、`lite_ipc_send_with_flags`、
`lite_ipc_recv`、`lite_ipc_deinit`、`lite_ipc_dump_msg`。
**`copro_ipc_send_msg`、`get_ipc_channel`、`ipc_register_notifier` 是全局符号但没有导出**，其他模块调不到。

### 5.1 原始通道 API（原型为推断出的等价写法，语义为确认）

```c
struct ipc_chan *request_ipc_channel(int domain, int chan, int type);   /* type: 1 = RX, 2 = TX */
void             release_ipc_channel(struct ipc_chan *chan);
int  copro_ipc_send_msg_non_block(struct ipc_chan *chan, const u32 *data, u32 words);
int  copro_ipc_recv_msg(struct ipc_chan *chan, u32 *buf, u32 words);
void copro_ipc_clear_ack(struct ipc_chan *chan);
int  copro_ipc_trigger(struct ipc_chan *chan);                           /* = 阻塞发送 0 个字，只敲门 */
int  copro_ipc_peek_msgs(struct ipc_chan *chan, u32 *buf, u32 words, u32 max);
```

- `request_ipc_channel`（L@0x13dc）：domain 1–5、chan ≤ 8、type < 4，否则 `invalid args`，返回 NULL；域未 probe / 未上线 / `try_module_get` 失败 → `ipc_domain %d is not available`，NULL；
  通道已在用且类型不同 → `chan %d is busy and type error`，NULL。成功：写入类型、置可用、（域 2/4）置内存模式，返回通道指针。
  注意域上线时各通道已被预置为“可用 + 类型”，所以 lite_ipc 不 request 也能直接用。
- `release_ipc_channel`（L@0x1834）：通道可用时把类型改回 4、清“可用”，`module_put`。
- `copro_ipc_peek_msgs`（L@0x6dc）：调试用；内存模式下从写索引往回拷最近 `max` 条，寄存器模式下读一次 DR，返回条数。
- 消息没有专门的结构体：就是 ≤ 7 个 u32；lite_ipc 约定字 0 = msg_id。

### 5.2 上层 lite_ipc

```c
struct lite_ipc_mgr *lite_ipc_init(u32 msg_id);                              /* = _with_flags(msg_id, 0) */
struct lite_ipc_mgr *lite_ipc_init_with_flags(u32 msg_id, unsigned long flags);
int  lite_ipc_register_msg_cb(struct lite_ipc_mgr *mgr, int (*cb)(void *msg, int len));
int  lite_ipc_send(struct lite_ipc_mgr *mgr, const void *data, size_t len);  /* len 字节，按 len/4 个字发送 */
int  lite_ipc_send_with_flags(struct lite_ipc_mgr *mgr, const void *data, size_t len, u32 flags);
int  lite_ipc_recv(struct lite_ipc_mgr *mgr, void *buf, size_t len);         /* 取一条排队消息，返回拷贝的字节数（≤ 28），无则 0 */
void lite_ipc_deinit(struct lite_ipc_mgr *mgr);
int  lite_ipc_dump_msg(struct lite_ipc_mgr *mgr, u32 max);                   /* 调试：打印最近的收发消息 */
```

**msg_id 编码【确认】**（L:lite_ipc_init_with_flags@0x5b14–0x5b7c）：

| 位 | 含义 |
|---|---|
| [31:28] | 发送域（ipc-domain 1–5） |
| [27:24] | 发送通道（在发送域里，≤ 8） |
| [23:20] | 接收通道（**固定在域 4**，≤ 8） |
| [19:0] | 服务 / 消息编号（liteipc 不解释；已见的值里 [19:16] 都是 3） |

任一通道取不到 → `lite_ipc_init failed, msg_id: 0x%x`，返回 NULL。每次 init 建一个上下文挂进全局链表；同一 msg_id 可以建多个。

**发送**：`lite_ipc_send` = `copro_pm_runtime_get_sync()` → 阻塞发送（flags = 0）→ `copro_pm_runtime_put_sync()`（L@0x5604）。**不自动加 msg_id**，调用者自己把它放在字 0。
`_with_flags` 的 flags：bit0 = 跳过 stall 检查，bit1 = 忙时不重试，bit2 = 不做 copro_pm get/put（L@0x56a8）。

**接收与分发【确认】**（L:lite_ipc_notifier_call_chain@0x576c、lite_ipc_hdl_msg@0x6964）：
- 域 4 通道 1–8 的每条消息：遍历上下文链表，找 `接收通道 == 来源通道 && msg_id == 字 0（32 位全等）` 的上下文，命中的都投递。
- 内核态上下文：在**硬中断 / tasklet 里**直接调 `cb(msg, 28)`（返回值忽略）；耗时超过 5000 µs 打印 `RX callback slow`。
  用户态上下文（经 `/dev/lite-ipc` 建的）：把 28 字节排进该上下文的队列并唤醒 poll。
- 上下文存在但还没注册回调 → `RX callback missing`；上下文 flags bit0 = 1 时把消息缓存起来。
- 没有任何匹配上下文 → 记入一个 kfifo，由工作队列打印 `msg received but no matching context found! chan_idx, msg_id`，并缓存到“early message”表（最多 64 条）。
- `lite_ipc_register_msg_cb` 时，若上下文 flags bit0 = 1，就把缓存里同（通道, msg_id）的消息回放给它（`earlymsg: processing …`）。flags = 0 的上下文**不回放**。
- **没有请求 / 应答匹配**：没有序号，liteipc 只按 msg_id 分发；每个服务自己在负载里定义命令 / 应答位，因此每个服务同一时刻只能有一个未决请求。

**`/dev/lite-ipc`（misc 设备，动态 minor）【确认】**（L:lite_ipc_fops；用户态 `vendor/lib64/lite_ipc.so`、`bootsrv`、`cds-service` 使用）

| 操作 | 语义 |
|---|---|
| open | 每个 fd 至多绑定一个 mgr |
| ioctl `0x40104900`（_IOW('I',0,16)，用户库叫 IPC_IOCTL_CONF） | 参数 `{ u32 msg_id; u32 pad; u64 flags; }` → `lite_ipc_init_with_flags`，标记为用户态上下文；重复配置 / 失败 → -EINVAL |
| ioctl `0x40044901`（_IOW('I',1,4)） | 注册接收（回调为空 → 消息进队列） |
| ioctl `0x4902`（_IO('I',2)，IPC_IOCTL_STOP_POLLING） | 停止轮询并唤醒等待者 |
| read | 取一条消息，至多 28 字节；队列空 → -EAGAIN |
| write | 至多 28 字节，按 `len/4` 个字阻塞发送；成功返回 **0**（不是字节数），失败返回负 errno |
| poll | 有消息 → POLLIN\|POLLRDNORM；上下文已停止 → POLLERR |
| release | `lite_ipc_deinit` |

**debugfs**（`/sys/kernel/debug/copro_ipc/<域设备>/`）【确认】：`ipc`（通道状态表）、`busy_retry_*`、`ipc-chan<N>-<rx|tx>/{data, tx_msg_cnt, rx_irq_cnt, rx_msg_cnt, rx_tasklet_cnt, irq_warn_threshold}`。
向发送通道的 `data` 写 1–7 个十六进制字会直接调用阻塞发送（L:ipc_chan_write@0x5054）—— 可用来在差分测试里注入原始消息。

### 5.3 其他模块依赖的内部布局（ABI 耦合）【确认】

copro_virtio 直接读写通道结构体的字段（V@0x16a0–0x16b8、0x324c–0x32b8），所以“原厂 copro_virtio + 自写 liteipc”的混搭要求这些偏移一致：

| 通道结构体偏移 | 含义 |
|---|---|
| +0x00 u8 | 通道号 |
| +0x01 u8 | 类型（1 RX / 2 TX / 4 空闲） |
| +0x02 u8 | 可用 |
| +0x20 u64 | rx 中断计数（copro_virtio 自增） |
| +0x30 u64 | rx 消息计数（copro_virtio 自增） |
| +0xd0 u32 | 模式（0 = 寄存器，非 0 = 内存；copro_virtio 用它决定是否继续取环） |
| +0xd8 ptr | 环指针 |

（通道结构体 0x140 字节，每域 9 个，从域结构体 +0x18 起；域结构体 0xba8 字节。）

---

## 6. IPC 通道图

### 6.1 总表

“TX (d,c)” = AP→Vivian，域 d 通道 c；“RX c” = Vivian→AP，域 4 通道 c。消息 ≤ 7 个 u32，字 0 = msg_id（原始通道用户除外）。

| msg_id / 用法 | TX | RX（MSI） | 使用者：函数 | 用途 | 消息格式 | 标记 |
|---|---|---|---|---|---|---|
| 原始：`rsc_tbl_ready` | — | 0（11） | copro_virtio：`copro_virtio_set_online`@0x700、`rsc_tbl_ready_work`@0x1580 | Vivian 通知资源表就绪 | 1 个字 = 0xa55 | 确认 |
| 原始：vq 通知 | — | 资源表 +0x28（见 6.2）（11） | copro_virtio：`copro_virtio_master_pcie_irq_handler`@0x31ec | Vivian→AP virtqueue 通知 | 1 个字：1 → 处理 vq0（rx），2 → 处理 vq1（tx） | 确认 |
| 原始：vq kick | (2, 资源表 +0x2c) | — | copro_virtio：`master_virtio_notify`@0x2f18 | AP→Vivian virtqueue kick | 1 个字 = `1 << vq 序号`；非阻塞发送，-EAGAIN 时立即重试至多 500 次 | 确认 |
| 0x2223130a | (2,2) | 2（13） | liteipc：握手线程 | 内存模式握手 | 见 4.3 | 确认 |
| 0x22131309 | (2,2) | 1（12） | copro_pm（经 `copro_pm_ipc_register`）：`copro_pm_ipcmsg_cb`@0x1d4 | Vivian→AP：收到即排入 AP 的挂起工作 | 只看 msg_id；本版本 copro_pm 从不发送 | 确认 |
| 0x22231308 | (2,2) | 2（13） | copro_litequeue：`lq_send_create_instance_cmd`@0x2afc、`lq_handle_resp`@0x2e6c | LiteQueue 建 AP 实例 | 发 5 字 `{id, 地址低, 地址高, size>>14, ctrl}`，ctrl = `0x20 \| (type&3)<<14 \| count<<16`；应答：字 0 = id，字 4 低 4 位 = 1（应答），字 4 高 4 位 = 结果（1 = 成功）。每次等 1.5 s，失败重试至多 51 次 | 确认 |
| 0x22231003 | (2,2) | 2（13） | copro_reset：`cphb_ipcmsg_callback`@0x28c0、`ktm_sync_worker`@0x25f0 | A55 心跳 / “all ready”；AP 回时间同步 | 收 7 字：字 1 = 2 且字 3 = 0 → 心跳；字 1 = 5 → all-ready（字 2/3/4 = datalen/cpobj/status）。AP 发：`{id, 3, u64 ktime_ns, u64 偏移}`（6 字）和 `{id, 4, 0, u64 实时钟 ns, u64 偏移}`（7 字） | 确认 |
| 0x2213130d | (2,2) | 1（12） | copro_reset：`do_copro_powerdown_seq`@0xd74 | 断电通知 | 发 7 字 `{id, 1, 0…}`，flags = 跳过 stall 检查；发完等 2 s | 确认 |
| 0x2223130c | (2,2) | 2（13） | copro_vtty：`copro_get_logbuf_worker`@0x1184 | 取 Vivian 日志缓冲 | 发 7 字 `{id, 1, u64 地址, 0x600000, …}` | 确认 |
| 0x2223130b | (2,2) | 2（13） | msm_drm：`bd_disp_liteipc_*` | 显示帧率切换通知（A55） | 28 字节 | 确认（id）/ 负载未展开 |
| 0x5243030c | (5,2) | 4（15） | msm_drm：`bd_disp_liteipc_*` | 显示帧率切换通知（相机 MCU） | 28 字节；域 5 不等应答 | 确认（id） |
| 0x22230000 \| n（n ≤ 0x3ff） | (2,2) | 2（13） | vivid：`camera_liteipc_init`@0x13174（flags = 1，回放 early message） | 相机 | 未展开 | 确认（id 构造） |
| 0x30530705 | (3,0)（从不发送） | 5（16） | time_sync：`ts_ipc_callback` | SH 发来的同步时间戳 | 只收：+8 = u64 vts，+0x10 = s64 偏移（见 tracking-gaps-notes） | 确认（id / 通道） |
| 0x10630f02 | (1,0) | 6（17） | copro_ramdump：`ramdump_liteipc_worker` | ramdump 协商（SCP） | 7 字，字 1 = 2 或 6 … | 确认（id） |
| 0x10630f01 | (1,0) | 6（17） | 用户态 bootsrv 经 `/dev/lite-ipc` | PCIe 启动协议 | 7 字，见 boot-notes §6 | 推断（id 取自 boot-notes，未重新核对用户态二进制） |
| 0x22231300 等 | (2,2) | 2 | copro_test（调试用例） | 测试 | — | 确认（id） |

【确认】hmd_pm.ko 不使用任何 liteipc 符号（未定义符号表里没有）。copro_boot、copro_hdma、copro_literpc、copro_sensor、copro_als、copro_rmtfs、copro_nv、copro_diag、copro_thermal、copro_mesh 也不直接调用 liteipc API。

小结：A55 的三对通道分工是 **0 = virtio（原始用法），1 = 电源管理类 lite_ipc，2 = 通用 lite_ipc 服务**。

### 6.2 copro_virtio 的三个问题

1. **`rsc_tbl_ready`（0xa55）**【确认】：`request_ipc_channel(4, 0, RX)` → 域 4（PCIe_MAILBOX）**通道 0**，中断 = **MSI 11**（irq 名 `a55_rsc_tbl_intr`）。
   上线时先同步读一次（环里已有 0xa55 就直接初始化，不用中断），否则注册 MSI 11，中断里排工作 → 读 1 个字 → `copro_ipc_clear_ack` → 等于 0xa55 则初始化 virtio，否则 `UNKNOWN recv_data`。
   因 4.4，这个通道此时是内存模式 → 0xa55 必须写进**环 2（缓冲区偏移 0x2000）**。
2. **AP→Vivian kick**【确认机制 / 推断数值】：域 = 表 `{sh→3, scp→1, cam_mcu→无, A55→2}`[资源表 `peer_domain`]（V:.rodata.cst16 = {3,1,0,2}），A55 为域 2；
   通道 = 资源表条目 **+0x2c**（`peer_ipc_rx_chan`），以 TX 类型 request（V@0x1448–0x1478）。数值是 Vivian 运行时写的，静态看不到；只能是 0–2（要有环），
   2 被 lite_ipc 服务占用，所以应为 0 或 1【推断】。仿真的资源表由我们自己写，建议填 0 → 环 1（偏移 0）。
3. **Vivian→AP vq 通知**【确认机制 / 推断数值】：域 4，通道 = 资源表条目 **+0x28**（`peer_ipc_tx_chan`；`peer_domain == 1` 时再 +1），以 RX 类型 request（V@0x137c–0x13ec）；
   但中断处理函数**写死注册在 MSI 11**（V@0x295c–0x298c）→ 该值必须是 0 才自洽。消息 1 个字：1 → vq0，2 → vq1；内存模式下处理函数循环取到环空。
   初始化 virtio 时 copro_virtio 先释放 `rsc_tbl_ready` 的 MSI 11 和通道，再重新 request（所以两种用途共用 (4,0) / MSI 11）。

### 6.3 与 Vivian 设备树的对照【推断】

Vivian DT 的 `vivian,pl230` 节点有 `ipc-channels = <a b c src dst> …` 五元组。按“第 2/3 列 = 邮箱号，第 4 列 = 源核，第 5 列 = 目的核，核号 0 = A55、5 = AP、6 = SH、8 = SCP”解读：
- `pl320@40613000`（A55_PLC1）：邮箱 0,1,2 的源 = 5、目的 = 0 → AP→A55，与 AP 域 2 通道 0–2 一致。
- `pl320@40000000`（SCP_PLC）：邮箱 0,1,2 的源 = 5、目的 = 8 → AP→SCP，与域 1 一致。
- `pl320@42e00000`：9 个邮箱目的全是 5（AP），源 = 0,0,0,6,6,6,8,8,8 → 就是 PCIe_MAILBOX 的 9 个接收通道。
- **不一致**：`pl320@40800000`（SH_PLC0）里源 = 5 的是邮箱 10–14，而 AP 的域 3 用的是通道 0–2（按该解读是 A55→SH 的邮箱）。A55 的设备树对非 A55 通道的描述未必准确，无法静态裁定（见“未解决”）。

---

## 7. 上线后无条件发生的交互

按“原厂模块全部加载、PCIe EP probe 成功、bevent 1 发出”之后的时间顺序。

| # | 谁 | 交互 | 远端不配合的后果 | 必需性 |
|---|---|---|---|---|
| 1 | liteipc | 各域上线：注册 MSI 12–28；向 PCIe_MAILBOX 通道 0 的 SEND 写 2 | 无（只是 MMIO 写） | 设备模型只需接受写入【确认】 |
| 2 | copro_virtio | request (4,0)（→ 内存模式），同步读环 2，注册 MSI 11 | 无 | 环缓冲区必须已分配（liteipc 在线）【确认】 |
| 3 | liteipc | 握手线程等远端请求（120 s） | FAULT 日志；握手永不重试（直到链路重建）；因 4.4，virtio 无法建立 | **必需**（要 virtio / LiteRPC 就必须做）【确认 + 推断】 |
| 4 | liteipc | AP 在 (2,2) 发环信息（寄存器模式） | 1 s 无 tx-ack（MSI 22）→ -ETIMEDOUT → 握手失败 | **必需**【确认】 |
| 5 | liteipc | 等远端应答（10 s，字 1 = 0） | FAULT 日志，握手失败 | **必需**【确认】 |
| 6 | copro_litequeue | 上线工作在 (2,2) 发建实例命令并等应答 | 每次 1 s tx-ack 超时 + 500 ms，或 1.5 s 等应答超时，重试 51 次后 FAULT `lq failed to create AP instance`；不阻塞其他模块，但占着工作队列线程 | 要 LiteQueue 就必需；否则只是错误日志【确认】 |
| 7 | copro_virtio | 等 0xa55（环 2 + MSI 11），然后 kick / 通知 | 不发则 virtio 不初始化（无超时、无日志） | 要 rpmsg 就必需【确认】 |
| 8 | copro_reset（若加载） | probe 时启动心跳定时器（90 s，之后每次心跳续 16 s）；等 0x22231003 心跳 | 超时 → `HEARTBEAT Timer Expired … Start Reset COPRO`，触发复位任务（拆 EP、断电上电） | 仅当加载 copro_reset；加载了就**必需**周期心跳【确认定时器 / 推断复位后果】 |
| 9 | copro_pm | 只收 0x22131309 | 远端**不要**发，除非想让 AP 进入挂起流程 | 可选【确认】 |
| 10 | time_sync、vivid、msm_drm、copro_vtty、copro_ramdump、bootsrv | 只在各自事件发生时收发 | 无 | 可选 |

---

## (A) 设备模型必须满足的条件

按原厂 AP 模块走正常路径所需，顺序排列。标【推断】的是设计建议。

1. **PCI 层（细节归 copro_pcie 文档）**：MSI 能力，32 个向量；BAR0 含 0x8000–0x8fff（PCIe_MAILBOX），BAR2 含 0x0000–0x3fff（四个 PLC 区）。
2. **寄存器模型**：5 个区、每通道 0x40 字节的 PL320 风格邮箱。最小实现只需 `+0x20`（SEND）和 `+0x24…+0x3c`（DR0–6）可读可写、读回最后写入值、无读副作用；复位值 0。
   需要通道数：PLC 区各 3 个（偏移 0x00/0x40/0x80），PCIe_MAILBOX 9 个。AP 不碰 +0x00…+0x1c。
3. **AP 写 PLC 区 SEND = 1（寄存器模式消息）**：把 (域, 通道, DR0–6) 交给远端服务；远端取走后把 SEND 置 2，并对域 1/2/3 在 1 s（客户机时间）内发 tx-ack MSI（域 2：20+c；域 3：23+c；域 1：26+c）。域 5 不发 MSI。
4. **远端发寄存器模式消息**：写 PCIe_MAILBOX 通道 c 的 DR0–6、SEND = 1，发 MSI 11+c；等 AP 把 SEND 写成 2 再发下一条。
5. **握手（A55 角色）**：
   a. 在 PCIe_MAILBOX 通道 2 发请求：DR0 = 0x2223130a，DR1 = 0（其余字 0），SEND = 1，MSI 13。AP 只在握手线程“已注册回调且状态为 1”时才认这条请求；
      更早到的请求会被 AP 应答（SEND = 2）但随即丢弃（不回放）。EP 在模块加载时就已存在的话，握手线程甚至会先于 `lite-ipc` probe 启动（每 10 ms 重试一次建上下文）。
      所以【推断】：以“AP 向 BAR0+0x8020 写 2”（域 4 上线的标志，握手线程紧接着启动）为起点，留出余量（例如 ≥ 500 ms 客户机时间）再发请求；
      发出后约 2 s 内没收到 c 步的环信息就重发一次同样的请求。
   b. AP 对请求的应答（SEND = 2）只代表中断已处理，不代表握手线程已收到。
   c. 收到 AP 在 (2,2) 的 6 字消息 `{0x2223130a, 0xc000, 地址低, 地址高, 0xfe, 0x20}`：置 SEND = 2 并发 MSI 22（1 s 内，否则 AP 判握手失败且不再重试）；
      记下 DMA 地址（设备模型从 EP 的 bus master 地址空间访问 AP 内存）。
   d. 在通道 2 回 `{0x2223130a, 0}`，MSI 13（AP 发出 c 之后 10 s 内）。非 0 的字 1 = 拒绝。
   e. 之后六个通道进入内存模式。两个要避开的竞态【推断，由 4.3 的状态机推出】：
      - AP 从收到 d 到真正切换有一个很短的窗口，窗口内接收通道仍是寄存器模式：远端若此时在通道 2 发 MSI 13，AP 会把 DR 里的旧值（即 d 本身）再分发一次，
        握手状态可能被打成 4 → 握手失败；在通道 1 发 MSI 12 则会把该通道 DR 的旧值当成一条新消息。
        做法：发完 d、看到 AP 把 SEND 写成 2 之后，再留出余量（例如 ≥ 100 ms 客户机时间）才发第一条环消息。
      - 若 a 的重发恰好落在 AP 的状态 2 上，它会被当成“成功”应答（字 1 = 0），AP 提前切到内存模式，此后 d 不会再被 AP 应答（内存模式不写 2）。
        所以远端发完 d 后不要无限期等它的 SEND = 2：等一小段时间后一律按内存模式继续。
6. **内存模式**：
   - AP→远端：AP 写 SEND = 0、再写 1。收到“写 1”时从对应环（1/3/5）的读索引取到写索引，逐条处理并**把读索引写回 +0x0c**（否则 253 条后 AP 报 `ring is full`）。不需要写 2，也不需要 tx-ack MSI。
   - 稳妥做法：每次收到 SEND = 1，若握手已完成且该通道环非空 → 按内存模式处理；否则按寄存器模式处理（握手前后可能各有一条在途消息）【推断】。
   - 远端→AP：把元素（数据字从槽位起始处放）写进环 2/4/6 的写索引位置，推进 +0x10 的写索引，然后发 MSI 11+c。AP 取走后推进 +0x0c 的读索引；满（`(w+1)%254 == r`）时等待。
7. **virtio**：握手成功后，向环 2 写一条 `{0xa55}` 并发 MSI 11（资源表须先写好，见 copro_virtio 文档；`peer_domain = 4`，建议 `peer_ipc_tx_chan = 0`、`peer_ipc_rx_chan = 0`）。
   之后：环 1 收到的元素字 0 = `1 << vq 序号` 是 AP 的 kick；要通知 AP 就向环 2 写 `{1}`（vq0）或 `{2}`（vq1）并发 MSI 11。
8. **LiteQueue**：环 5（或握手前的寄存器模式）收到 `{0x22231308, …}` → 经环 6 / 通道 2（MSI 13）回 `{0x22231308, x, x, x, (1<<28) | 1}`。
9. **若加载 copro_reset**：周期性地在通道 2 发 7 字心跳 `{0x22231003, 2, 0, 0, …}`（首条 90 s 内，之后间隔 < 16 s）。
10. **不要主动发** 0x22131309（会触发 AP 挂起流程）。
11. **链路重建**：AP 下线时会把六个通道切回寄存器模式并可能释放缓冲区；远端也必须丢弃旧环地址，握手重来。

## (B) 桩 / 环境需求

**设备树节点**
- 5 个 `compatible = "bytedance,copro-ipc"`：`ipc-domain = <1…5>`（必需），`channel-count = <3>`（域 4 为 `<9>`），`busy-retry-cnt / -interval-min / -interval-max`（可选，缺省 5000/1000/1000）。
  握手线程需要域 2 和域 4 都上线；lite_ipc 的各 msg_id 需要对应域已 probe（time_sync 要域 3；显示要域 5；启动 / ramdump 要域 1）。
- 1 个 `compatible = "bytedance,lite-ipc"`（属性可无）。
- 1 个 `compatible = "bytedance,copro-pm"`，且 copro_pm.ko 先于 copro_liteipc 加载并 probe（否则 `lite_ipc_probe` 里空指针写）。

**符号提供者及其语义（若用桩代替原厂 copro_pcie / copro_pm / trace_console）**

| 符号 | liteipc 期望的语义 |
|---|---|
| `copro_cons_register(name, desc)` / `copro_cons_deregister(name)` | desc = `{u64 mask; u32 prio; int (*cb)(const char *name, int event, void *priv); void *priv}`；返回 0 成功。PCI EP 就绪时（进程上下文）以 event = 1 调 cb；EP 移除时以 0 或 6 调 cb |
| `copro_pci_get_pci_dev()` | EP 就绪返回非空，否则 NULL（liteipc probe 时用它决定是否立即上线） |
| `copro_pci_get_region(id, out)` | 成功返回 0，`out = { void *virt; u64 phys; u32 size; }`；id 3/4/5/6/7 = PCIe_MAILBOX / SCP_PLC / A55_PLC1 / SH_PLC0 / SH_PLC1（已 ioremap） |
| `copro_pci_get_stall()` | 正常返回 0；返回 1 时所有收发以 -EIO 失败 |
| `copro_pci_msi_request(id, handler, name, data)` | 把 handler 作为**硬中断**处理函数挂到第 id 个 MSI 向量；成功返回 irq 号（非 0），失败返回 0 |
| `copro_pci_msi_free(id, data)` | 对应的 free_irq |
| `copro_buffer_alloc(name, size, gfp)` / `copro_buffer_free(buf)` | 返回的对象里 liteipc 只用两个字段：+0x30 = CPU 虚拟地址，+0x28 = `struct sg_table *`（取 `sgl[0].dma_address` 作为告诉对端的总线地址）。内存须清零、DMA 连续、EP 可按该总线地址读写 |
| `copro_pm_ipc_register(init, msg_id, register_cb, send)` / `copro_pm_ipc_deregister(deinit)` | 最小桩：什么都不做返回 0（原厂实现会用 0x22131309 建一个上下文） |
| `copro_pm_runtime_get_sync(x)` / `copro_pm_runtime_put_sync(x)` | 返回 0 |
| `trace_report(code, raw, fmt, …)` | printf 风格的故障上报，返回值不用；liteipc 一律用 code = 0x900 |

**内核设施**：PCI MSI 多向量（32 个）；`CONFIG_DEBUG_FS`、misc 设备、kthread、tasklet、kfifo、swait / completion、原子通知链、tracepoint（`copro_ipc:copro_ipc_send/recv`）、`log_*_mmio`（CONFIG_TRACE_MMIO_ACCESS，GKI 已导出）。
HZ = 250（原厂配置）决定了 1 s / 10 s / 120 s 这三个超时的 jiffies 常量。没有 devtmpfs 时 `/dev/lite-ipc` 需由用户态按 misc 的动态 minor 自建。

## (C) 给洁净室驱动作者的行为规格

只描述对端可观察到的协议，不涉及原厂代码结构。

1. **邮箱寄存器**：通道 c 在区域基址 + c·0x40；SEND 在 +0x20，DR0–DR6 在 +0x24 起。五个区域及方向见 2.1 / 2.2。不要写 +0x00…+0x1c。
2. **发送（寄存器模式）**：确认 SEND ≠ 1 → 写 DR0…DR(n-1)（n ≤ 7）→ SEND = 1 → 等该通道的 tx-ack MSI（域 2：20+c；域 3：23+c；域 1：26+c），建议超时 1 s；域 5 无应答中断，靠 SEND ≠ 1 判断对端已取走。
   同一通道在上一条被应答前不得发下一条。应答到来后**不需要**再写 SEND。
3. **接收（寄存器模式）**：MSI 11+c → 读 PCIe_MAILBOX 通道 c 的 DR0–DR6 → SEND = 2 → 再做上层分发。
4. **消息路由**：消息 ≤ 28 字节，字 0 是 32 位 msg_id：`[31:28]` 发送域、`[27:24]` 发送通道、`[23:20]` 接收通道（在 PCIe_MAILBOX）。按（接收通道, 字 0）分发；应答与请求用同一个 msg_id，没有序号。
5. **内存模式握手**（只对 A55 的通道 0–2）：对端在接收通道 2 发首字 0x2223130a 的请求 → 本端在 (A55, 通道 2) 发 `{0x2223130a, 总大小, 地址低, 地址高, 元素数, 元素大小}`（原厂值 0xc000 / 254 / 32）→ 对端回 `{0x2223130a, 状态}`，状态 0 = 成功 → 双方把六个通道切到环。
   缓冲区由本端分配并清零，6 个等长环依次为：TX0、RX0、TX1、RX1、TX2、RX2；环头：+4 元素数，+8 元素大小，+0xc 读索引，+0x10 写索引，元素从 +0x40 起。
6. **内存模式收发**：发送 = SEND 写 0 → 写元素 → 写索引 +1（模元素数）→ SEND 写 1；接收 = MSI 后从读索引取到写索引并回写读索引。无应答、无 tx-ack。
7. **A55 通道的约定用途**：对 0 = virtio（单字消息：0xa55 = 资源表就绪；`1 << vq` = virtqueue 通知 / kick），对 1 = 电源管理，对 2 = 通用服务（握手、LiteQueue 0x22231308、心跳 0x22231003 …）。
8. **实现建议**【推断】：底层适合写成主线 mailbox 框架的控制器驱动（可对照 `drivers/mailbox/pl320-ipc.c` 的寄存器用法，但每通道独立 MSI、不读 IPCMMIS、应答后不清 SEND）；
   lite_ipc 的分发是很薄的一层。与真机 Vivian 对接时是否可以不做内存模式握手，取决于 Vivian 侧行为（见“未解决”）；与本项目的设备模型对接时两种都可以，由模型决定。

---

## 笔记更正

1. **lowlevel-notes §4**：“发送时最多重读 200 次”只适用于 `copro_ipc_send_msg_non_block`；阻塞版只读一次，靠 `usleep_range` + `busy-retry-cnt` 重试。
   “处理后 `copro_ipc_clear_ack` 写 2”应为：rx handler 读完 7 个字**先写 2，再分发**。“MSI 20–28 精确对应关系待核”→ 见 2.3，已解决。
   另：寄存器块就是 PL320 IPCM 邮箱；tx-ack handler 不碰寄存器。
2. **lowlevel-notes §4 内存模式**：环头 +0x04 元素数、+0x0c 读、+0x10 写正确；补充 +0x08 = 元素大小、+0x00 = 0；握手报文里元素数在前、元素大小在后；握手由 Vivian 发起。
3. **tracking-gaps-notes (a)**：“msg_id 0x30530705 → ipc-domain 3 通道 5”不准确。`[27:24]` = 发送通道 0（域 3），`[23:20]` = **接收通道 5，在域 4（PCIe_MAILBOX），MSI 16**。time_sync 从不发送。
4. **boot-notes §3、litequeue-notes §5**：断电通知的 msg_id 不是 0x130d，而是 **0x2213130d**（发 (2,2)，收通道 1）。
5. **virtio-notes §8**：“`rsc_tbl_ready` 用哪个 IPC 域 / 通道”→ 域 4 通道 0，MSI 11，且被强制为内存模式；`request_ipc_channel(domain, chan, type)` 的参数含义见 5.1。
6. **virtio-notes §2 / AP 设备树**：`lite_ipc` 节点的 `tx-chan-idx = <2>; rx-chan-idx = <2>` 在本版本驱动里不被读取，路由完全由 msg_id 决定（数值上恰好等于常用的 0x2223xxxx 的两个通道 nibble）。
7. **litequeue-notes §5**：应答判定更精确的说法：字 4（从 msg_id 起数第 5 个字）低 4 位 = 1 表示应答，**高 4 位**（bit 31:28）= 结果码，1 = 成功。
8. 任务描述把 `copro_ipc_send_msg` 列为导出 API：它**没有导出**；外部模块只能用 `copro_ipc_send_msg_non_block`、`copro_ipc_trigger` 或 `lite_ipc_send*`。

## 未解决

- 环头 +0x00 字的含义（AP 只写 0）；Vivian 是否使用 +0x14…+0x3f。
- 真机 Vivian 的握手行为：请求报文除首字外的内容、是否周期重发、AP 不应答时是否退回寄存器模式、它在握手前会不会用寄存器模式发 0xa55。只能看 Vivian 侧固件 / 内核才能定。
- 资源表里 `peer_ipc_tx_chan` / `peer_ipc_rx_chan` 的真机取值（6.2 的推断是 0 / 0 或 0 / 1）。
- Vivian DT `ipc-channels` 五元组第 1 列的含义，以及 SH_PLC0 中 AP→SH 邮箱号与 AP 侧“域 3 通道 0–2”的不一致（6.3）。
- 域 4 通道 3–8 的发送者分组（SH / SCP）是按 Vivian DT 和 msg_id 用法推断的，没有 Vivian 侧代码佐证。
- 真机上 PL320 的中断输出如何变成 MSI 11–28（EP 侧硬件 / 固件逻辑），以及 AP 不清 SEND 时源侧中断线的行为；对仿真无影响（模型按 2.3 直接发 MSI）。
- copro_reset 的复位任务在仿真里会做什么（GPIO、拆 EP），以及心跳“all ready”（字 1 = 5）的完整语义：不在本任务范围，只确认了定时器和报文判定。
- msm_drm、vivid、copro_ramdump、bootsrv 的负载字段没有逐字展开（只确认了 msg_id 与通道）。
- 本文全部来自静态分析；没有任何一条是在 QEMU 里跑原厂模块验证的（P0 的 copro_pcie 目前还加载不起来，见 `S/logs/p0-stock-boot-d-copro-real.log`）。
