# B8 时间同步行为规格（AP ↔ Vivian）：原厂 `time_sync` 模块、netlink 协议 31、`/dev/copro_ts`、Vivian 侧对端

范围：洁净室拆分里**分析侧**的唯一交付物。实现侧（QEMU 设备模型的 Vivian 对端、主线风格 Linux 驱动、测试）只读本文，不看原厂二进制。
本文只写线协议、ABI 契约和可观测行为；不含代码、反汇编、函数内部结构、作者信息、设备标识或标定数据。文中出现的数值要么是协议常量，要么是本文自拟的合成测试值。

标记：
- **[确·静]** = 由原厂模块 / 固件的静态分析直接读出，本文作者本次复核过；
- **[确·跑]** = 本次在 QEMU 里对**未修改的原厂模块**做黑盒试验得到（§1.8 的配方；日志在分析侧临时目录，未入库，P0 实现者应按配方复跑生成正式日志）；
- **[确·源]** = 公开源码（QEMU 11.1.4、主线 Linux 6.12.58）或本仓库已有文档 / 日志；
- **[推]** = 推断或本文的设计选择（写明"选择"）。

记号：AP = QEMU 客体；`(d,c)` = liteipc 域 d 通道 c；"模型" = `vivian-ep`；配置 a / b / c = 原厂内核 + 原厂模块 / 主线 + 自写驱动 / 原厂内核 + 自写驱动（`README.md`）。
时间量：
- **tick** = AP 的 ARM 通用定时器虚拟计数器 `CNTVCT_EL0` 的原始值（真机上即高通 "QTimer"，19.2 MHz）。
- **qns(tick) = floor(tick × 625 / 12)**（64 位无符号，先乘后除）。原厂模块把它当作"QTimer 纳秒"；只有计数器频率是 19.2 MHz 时它才真的是纳秒 [确·静]。
- **vts** = Vivian 时钟上的纳秒时间戳（u64）。

---

## 0. 结论速览

1. 时间同步的 AP 内核侧只有**一个**原厂模块 `time_sync.ko`（平台驱动，compatible `bytedance,copro-ts`）。它不碰任何硬件：不用 GPIO、中断线、时钟、PCIe 寄存器、PTM；只用 liteipc 收一种消息、读 CPU 计数器、开一个 netlink 内核套接字和一个 misc 设备 [确·静]。
2. 在配置 a 里它**不需要新桩、不需要改 DT**：全部导入符号在现有栈里都有（原厂 Image + `copro_liteipc` + 现有 `psl_ipc_logging_stub`），`virt-copro*.dtb` 里已经有 `time_sync@8` 节点。追加到现有 13 个模块之后加载即可：probe 成功、`/dev/copro_ts` 出现、netlink 31 可登记 [确·跑]。
3. 线协议只有一条单向消息：Vivian 的传感器集线器核（SH）→ AP，liteipc msg_id `0x30530705`，在域 4 通道 5（MSI 16，寄存器模式）到达；AP 从不回发。负载 = 32 位序号 + u64 `vts` + s64 `coproMcuOffset` [确·静]。
4. 偏移不是靠 IPC 往返测出来的：一个外部**同步脉冲**同时被 Vivian 打 `vts`、被 AP 侧（真机上是高通 ADSP 的 "Tsync Sensor"，在内核之外）打 tick；用户态把 tick 写进 `/dev/copro_ts`，内核用 IPC 到达时刻只做**配对**（±15 ms 窗口），算 `offset = qns(tick) − vts`，再经 netlink 单播推给登记者 [确·静 + 确·跑]。
5. 因此用户可见的偏移值**完全由输入决定**（写入的 tick 和线上的 vts），不依赖内核采样时刻；三种配置只要配对结果相同就逐字节相同。依赖采样的只有：`ioctl 0x40016d02` 的返回值、推送到达的时刻、重试次数、内核日志。
6. QEMU 里 AP 侧没有"脉冲捕获"的硬件对应物，必须由模型把脉冲的 tick 经测试通道告诉用户态（§5.3）。B8 的运行建议加 `-cpu max,cntfrq=19200000`，使 qns 真的是纳秒（§1.7）。
7. 没有发现在 QEMU 里运行原厂时间同步的阻塞项。现有模型已有的原始钩子 `x-ipc-v2a` 就足以驱动原厂模块走完全流程（§1.8 已这样做过）。

---

## 1. P0：在配置 a 里加载原厂时间同步模块

### 1.1 模块、依赖、加载顺序

| 项 | 值 | 标记 |
|---|---|---|
| 模块 | `vendor_dlkm/lib/modules/time_sync.ko`，版本 0.1.1，GPL v2，vermagic 与其余原厂 copro 模块相同（`6.12.58-android16-6-maybe-dirty-4k SMP preempt mod_unload modversions aarch64`），未签名 | [确·静] |
| modinfo `depends` | `qcom_ipc_logging`、`copro_liteipc` | [确·静] |
| 平台驱动名 / compatible | `bytedance_time_sync` / `bytedance,copro-ts` | [确·静] |
| 加载位置 | 现有 13 个模块（含两个桩）全部加载之后，作为第 14 个 | [确·跑] |
| 顺序约束 | 必须晚于 `psl_ipc_logging_stub`（符号）与 `copro_liteipc`（符号；且 liteipc 的 `lite_ipc` 设备和域 3、域 4 的 `copro-ipc` 节点必须已 probe，否则本模块 probe 失败返回 -EINVAL，**不是** -EPROBE_DEFER，不会自动重试）。不要求链路已上线、不要求内存模式握手完成 | [确·静]（约束）/ [确·源]（liteipc 条件，`p0-dep-copro_liteipc.md` §1.4） |
| 探测方式 | 驱动声明"优先异步 probe"；实测 insmod 返回前 probe 已完成（在 kworker 里跑） | [确·静] / [确·跑] |

不属于 B8、但依赖本模块导出符号的原厂模块（配置 a 不加载）：`copro_reset`、`msm_drm`、`station_tp`、`vivid` [确·静]。它们是 §4.3 内核内接口的使用者。

### 1.2 导入符号核对（对当前配置 a 的栈）

`time_sync.ko` 共 50 个未定义符号 [确·静]：
- 45 个由原厂 Image 导出，且全部在"未签名模块允许导入表"里（逐个核对 `out/modbuild/stock-permitted-imports.txt`；含 `__netlink_kernel_create`、`netlink_unicast`、`netlink_kernel_release`、`__nlmsg_put`、`__alloc_skb`、`init_net`、`find_task_by_vpid`、`misc_register`、原子通知链三件套、延迟工作队列等）。
- 3 个来自原厂 `copro_liteipc`：`lite_ipc_init`、`lite_ipc_register_msg_cb`、`lite_ipc_deinit`（未签名模块之间的导入，不受保护表限制）。
- 2 个来自 `qcom_ipc_logging`：`ipc_log_context_create`、`ipc_log_string` —— 现有 `psl_ipc_logging_stub` 已按原厂 CRC 导出。
- **没有**任何 `of_*`、`gpio*`、`request_irq`、`clk_*`、`pci_*`、`ioremap`、`msm_pcie_*`、hrtimer、`capable` 类符号。

结论：**未解析导入 0 个，新桩符号 0 个** [确·静]，加载与 probe 成功 [确·跑]。

### 1.3 桩

不需要新桩。可选：给 `psl_ipc_logging_stub` 传 `echo=1`，它会把原厂模块写进 ipc_logging 上下文 `tsync_copro`（配对过程）和 `tsync_mcu`（到达与偏移）的每行调试文本打到内核日志，诊断配置 a 时很有用 [确·跑]。注意未配对时原厂模块每个 jiffy 写一行（§3.4），日志量大。

### 1.4 设备树

原厂 DT 里该节点在 `/soc` 下，只有 compatible 和 status；有单元地址但没有 `reg`（原样）。模块不读任何属性 [确·静]。等价片段（本文所写）：

```dts
/ {
	soc {
		time_sync@8 {
			compatible = "bytedance,copro-ts";
			status = "okay";
		};
	};
};
```

现有 `stock/dts/copro-nodes.dtsi` 与 `out/dts/virt-copro*.dtb` 已含此节点 [确·源]，P0 不必改 DT。自写驱动可以绑定同一个 compatible（选择）。

### 1.5 硬件资源

| 资源 | 原厂模块是否使用 | QEMU 里怎么提供 |
|---|---|---|
| 同步脉冲 GPIO / 中断线 | 否。AP **内核**不接脉冲；真机上脉冲的 AP 侧时间戳来自高通 Sensing Hub 的 "Tsync Sensor"，经 Android 传感器 HAL 到用户态服务，再 `write(/dev/copro_ts)` [确·静：内核侧；确·源：用户态链路见 `re/tracking-gaps-notes.md` (a)2] | 不需要 GPIO；由模型经测试通道给出 tick（§5.3） |
| PCIe PTM、PCIe / DW 寄存器、共享寄存器 | 否 [确·静] | — |
| 定时器 / 时钟 | 只读 CPU 计数器 `CNTVCT_EL0`（有 ECV 时读自同步变体），按 19.2 MHz **写死**换算；不用 ktime、不问内核计数器频率 [确·静] | virt 自带；频率见 §1.7 |
| IRQ | 自己不申请；消息经 liteipc 已注册的 MSI 16（域 4 通道 5）进来 [确·跑：`/proc/interrupts` 里 MSI 16 计数 = 消息数] | 现有模型 |
| 内存 | 一个 devm 状态块 + 一个 4 KiB 写缓冲 | — |

### 1.6 创建的设备、节点、sysfs / debugfs

| 对象 | 说明 | 标记 |
|---|---|---|
| `/dev/copro_ts` | misc 字符设备，动态 minor（实测 10:271）；模块不设权限模式（devtmpfs 默认 0600 root）；真机由 init 脚本 `chmod 660`、`chown system:system` | [确·静] / [确·跑] / [确·源]（init 脚本） |
| `/sys/class/misc/copro_ts` | misc 类设备；其父设备是 `soc`（平台设备的父节点），不是 `time_sync@8` 自己 | [确·跑]（附带细节，不属契约） |
| `/sys/bus/platform/drivers/bytedance_time_sync/` | 有 `bind` / `unbind`；设备名 `soc:time_sync@8` | [确·跑] |
| netlink 内核套接字 | 协议号 31，`init_net`，无多播组 | [确·静] |
| debugfs | 本模块自己没有；真机的 `/d/ipc_logging/tsync_copro`、`tsync_mcu` 属于 qcom_ipc_logging，桩不提供 | [确·静] |
| PM 回调 | suspend / resume 只打一行日志，不改状态 | [确·静] |

### 1.7 计数器频率：B8 运行用 `cntfrq=19200000`

- 现有运行（`-cpu max`）里客体计数器是 1000 MHz [确·源：各运行日志的 `arch_timer: … running at 1000.00MHz (virt)`]。原厂模块仍按 `×625/12` 换算，于是它的"纳秒"是真实纳秒的 52.08 倍，15 ms 配对窗口只相当于 0.288 ms 客体时间。功能上仍能配对（模型发得够快即可）[推]，但所有数值失去物理意义。
- QEMU 11.1.4 支持 CPU 属性 `cntfrq`。`-cpu max,cntfrq=19200000` 下原厂内核报告 `arch_timer: cp15 timer(s) running at 19.20MHz (virt)`，并能跑完整个原厂 copro 栈 [确·跑]。
- 此时 QEMU 的计数器 = `floor(QEMU_CLOCK_VIRTUAL_ns / 52)`（周期取整为 `floor(10^9 / cntfrq)` = 52 ns，不是 52.083）[确·源：QEMU 11.1.4 `target/arm/cpu.c`、`helper.c`]。后果：客体认为的时间比 QEMU 虚拟时间快约 +1603 ppm；客体内部自洽，只有**模型**从虚拟时间换算 tick 时必须用同一个公式（§5.2）。实测：模型在虚拟时间 T 发消息，原厂模块记录的到达 qns 比 `qns(floor(T/52))` 晚约 1.7 µs [确·跑]。
- 建议（选择）：B8 的三种配置一律加 `cntfrq=19200000`；不改 P3 既有运行。DTB 不含计数器频率，可沿用现有 `virt-copro-smp1.dtb`（运行器对 `-cpu` 字符串的 DTB 匹配检查需要放行这个后缀）[确·跑：沿用该 DTB 启动正常]。

### 1.8 P0 黑盒试验（已做）与复现配方

配方：现有原厂运行的 QEMU 命令行（`-M virt,gic-version=3 -smp 1 -m 2G`、icount 配方、`virt-copro-smp1.dtb`、`vivian-ep`）改 `-cpu max,cntfrq=19200000`；模块表 = 现有 13 个 + `time_sync.ko`（ipc 桩加 `echo=1`）；模型属性 `scenario=` 指向一个场景文件，每行用现有钩子在固定虚拟时间注入一条消息：
`<T ms> x-ipc-v2a 5 0x30530705 <seq> <vts 低 32> <vts 高 32> <off 低 32> <off 高 32>`；
客体里一个静态测试程序做 §4 的 ABI 探测，并在每个 T 之后把 `tick = floor(T_ns / 52)` 写进 `/dev/copro_ts`、收 netlink。

结果摘要 [确·跑]：14/14 模块加载；probe 日志含驱动版本行与回调注册完成行；内存模式握手照常成功；12 条注入消息全部经 MSI 16 送达；§3、§4 所列行为逐条与静态分析一致（参考向量见 §5.6）；无 oops / WARN；正常关机。

### 1.9 会出问题的输入（测试编排须避开，或只在自写栈上测）

| 输入 | 原厂后果 | 标记 |
|---|---|---|
| netlink 消息头里的 `nlmsg_len` 大于实际发送长度 | 模块只信头里的长度，不核对实际数据长度，会越界读（原厂内核开 KASAN 时可能报错） | [确·静] |
| liteipc 未就绪时 probe（见 §1.1） | probe 失败，且失败路径**不释放**已建的 netlink 套接字；之后再绑定会因协议 31 已被占用而失败，直到重启 | [确·静]（不释放）/ [推]（后续失败） |
| `unbind` / `rmmod` 后仍有其他模块调用 §4.3 的导出函数 | 模块不清全局指针，状态块已释放 → 释放后使用 | [确·静] |
| 协议 31 已被别的内核套接字占用（例如同时加载自写驱动与原厂模块） | 后加载者 probe 失败 | [推] |

---

## 2. 线协议（Vivian → AP）

### 2.1 传输

| 项 | 值 | 标记 |
|---|---|---|
| 通道 | liteipc 上层消息，msg_id **`0x30530705`**。按 liteipc 的 msg_id 编码：发送域 3（SH_PLC0）、发送通道 0、接收通道 5（域 4 = PCIe_MAILBOX）、服务号 0x30705 | [确·静] |
| 方向 | 只有 Vivian → AP。AP 侧模块不导入任何发送函数，从不在 (3,0) 上发东西，也不应答内容（只有邮箱层的 SEND = 2 应答） | [确·静] |
| AP 接收路径 | 域 4 通道 5，MSI 向量 16，**寄存器模式**（内存模式只覆盖通道 0–2）：对端写 DR0…DR6、SEND = 1、发 MSI 16；AP 在硬中断里读 7 个字、写 SEND = 2、按"通道 + 字 0 == msg_id"分发给回调（中断上下文） | [确·源]（`p0-dep-copro_liteipc.md`、`device-spec.md` §5.4）/ [确·跑] |
| 发送者 | Vivian SoC 内的传感器集线器 MCU 固件（常量只出现在 `sensorhub*.bin` 三个变体里），不是 A55 上的 Linux，也不是 LiteRPC 服务 `vivian_timer_sync_svr`（那是另一条机制，§7） | [确·静] |
| 不使用 | rpmsg / virtio、LiteRPC、LiteQueue、PCIe PTM、共享寄存器 | [确·静] |

笔记更正：`re/tracking-gaps-notes.md` (a) 写"ipc-domain 3 … 通道 5"、"domain 3 / chan 5"。按二进制与 liteipc 的编码，正确说法是**发送域 3 通道 0（从不使用）、接收在域 4 通道 5**；`p0-dep-copro_liteipc.md` §6.1 的表是对的。

### 2.2 消息格式

一条 liteipc 消息 = 7 个 u32（28 字节），小端：

| 字 | 字节偏移 | 类型 | 含义 | 标记 |
|---|---|---|---|---|
| 0 | 0x00 | u32 | msg_id = `0x30530705` | [确·静] |
| 1 | 0x04 | u32 | **序号**：SH 每发一条加 1。AP 不读它 | [确·静]（SH 固件构造 / AP 不读）；起始值 0 为 [推] |
| 2–3 | 0x08 | u64 | **`vts`**：同步事件在 Vivian 时钟上的时间，ns | [确·静]（位置）/ [推]（"事件发生时刻"而非发送时刻） |
| 4–5 | 0x10 | s64 | **`coproMcuOffset`**：Vivian 时钟与"MCU"时钟的偏移，ns，使 `Vivian_ns = mcu_ns + coproMcuOffset` | [确·静]（位置、AP 的用法）/ [推]（符号约定与"MCU"所指，见 §7） |
| 6 | 0x18 | u32 | 未用，发送方只给出前 6 个字（msg_id + 20 字节负载）；AP 不读 | [确·静] |

AP 回调收到的长度恒为 28；原厂模块对长度 ≤ 4 只打一行错误日志，仍照常解析 [确·静]（附带细节）。

### 2.3 谁发起、周期

- 发起：Vivian 侧。SH 固件在一个 GPIO 中断（一条外部输入线）的事件里取时间、组包、发送；即 SH 是脉冲的**接收者**，每个脉冲发一条消息 [确·静：事件 → 发送的路径；推：该中断线就是同步脉冲]。
- 脉冲源与周期：静态分析拿不到（§7 U1、U2）。AP 模块自身没有任何定时器或周期假设；它只保留最近 3 条消息，配对窗口 ±15 ms，所以设计上脉冲周期显然大于 15 ms [确·静：3 条 / 15 ms；推：周期下限]。
- AP 模块对消息到达不做任何主动动作（不推送、不触发配对）；配对只由写 `/dev/copro_ts` 触发（§3.3）[确·静 + 确·跑]。

### 2.4 错误与超时

线上没有应答、重传、超时或错误码 [确·静]。丢一条消息的后果只是对应脉冲配不上对（没有推送）。邮箱层的行为（AP 未写 SEND = 2 时对端排队等待）沿用 `device-spec.md` §5.4。模块未加载时到达的消息由 liteipc 记为"无匹配上下文"并丢弃，本模块注册回调时**不回放** [确·源：liteipc 对 flags = 0 的上下文不回放]。

---

## 3. 偏移测量算法（在线上与 ABI 上可观测的部分）

### 3.1 两路输入

| 输入 | 来源 | 记录的内容 |
|---|---|---|
| Vivian 样本 | 每条 §2.2 消息 | `vts`（线上值）、**到达时刻** `arr = qns(回调入口处读到的 CNTVCT)`、内部序号（模块加载后从 0 起，每条 +1）；只保留**最近 3 条** |
| box 样本 | 每次成功的 `write(/dev/copro_ts)` | `box = qns(用户写入的 tick)`、内部序号（从 1 起，每次 +1；`ioctl 0x40016d03` 后重新从 1 起）；只有**最近一次写入**参与配对 |

全部 [确·静]，行为 [确·跑]。

### 3.2 配对规则与偏移公式

对"当前 box 样本"（最近一次写入）：
1. 在保留的 3 个 Vivian 样本里选 `|arr − box|` 最小者，且要求 `|arr − box| < 15 000 000`（qns 单位，严格小于；`arr` 早于或晚于 `box` 都可以）。
2. 没有候选 → 本次不出结果（进入 §3.4 的重试）。
3. 有候选，但该 Vivian 样本的内部序号等于**上一次成功配对**所用的 Vivian 序号，或当前 box 序号等于上一次成功配对所用的 box 序号 → 不出结果（同样重试）。即同一对样本不会连续推两次。
4. 否则配对成功：
   - **`copro_offset = box − vts`**（s64，按 64 位回绕相减）。含义：`qns = vts + copro_offset`。
   - 保存为"当前偏移"，记下两个已用序号，然后推送（§4.1.4）并调用内核内通知链（§4.3）。

`arr` 只用来配对，不进入偏移值 [确·静 + 确·跑]：把写入的 tick 人为偏移 +10 ms / −14 ms 仍配对成功，推送的偏移恰好带上同样的偏移；+20 ms / −16 ms 不配对。

没有滤波、平均或斜率估计：每次推送就是单次配对的原始差值 [确·静]。

### 3.3 `mcu_offset`

- 每条消息到达时：若"当前偏移"≠ 0，则 `mcuToBox = coproMcuOffset(该消息) + 当前偏移(到达那一刻的值)`；若当前偏移 = 0，不更新（保持旧值，初值 0）。
- 推送里的 `mcu_offset` = 配对成功那一刻的 `mcuToBox`。

后果 [确·静 + 确·跑]：`mcu_offset` 用的是**上一次**配对的偏移，不是本次的；模块加载后第一次推送的 `mcu_offset` 恒为 0；偏移恰好等于 0 时被当作"还没有偏移"。含义（当它有效时）：`qns ≈ mcu_ns + mcu_offset`。

### 3.4 触发与重试

- 每次成功的 write 立即安排一次配对尝试（工作队列，进程上下文）。
- 尝试没有结果时，原厂模块每个 jiffy（原厂内核 HZ = 250 → 4 ms）重试一次，**没有次数上限**，直到某次成功；每次都用"当时最近一次写入"的 box 样本和当时的 3 个 Vivian 样本 [确·静]；实测一次约 12 s 的运行里重试约 1200 次 [确·跑]。
- 可观测后果：(1) 先写 tick、消息后到（到达时刻仍在窗口内）也能配对成功 [确·跑]；(2) 一次配不上的写入会让模块一直轮询到下一次成功配对，除 CPU 唤醒和调试日志外不可见。
- 消息到达本身不触发尝试；只有"此前有一次未果的写入还在轮询"时，新消息才会被用上。

### 3.5 原厂怪癖（全部 [确·静]，标 ★ 的另有 [确·跑]）

| # | 行为 | 用户可见？ |
|---|---|---|
| Q1 ★ | 模块加载后的**第一条** Vivian 消息永远配不上（它的内部序号 0 与"上次已用序号"的初值 0 相同） | 是：第一个脉冲没有推送 |
| Q2 ★ | `mcu_offset` 滞后一次；首次推送为 0（§3.3） | 是 |
| Q3 ★ | 写入一个**较早**脉冲的 tick（其 Vivian 样本仍在 3 条之内、且不是上一次用过的那条）会再次配对并推送旧的一对；"当前偏移"随之回到旧值 | 是 |
| Q4 | `ioctl 0x40016d03` 之后 box 序号从 1 重新计；若上一次成功配对用的 box 序号恰好是 1，清空后的第一次写入配不上 | 是（边角） |
| Q5 | 未果的写入导致无限期每 jiffy 轮询 | 否（除日志 / 功耗） |
| Q6 | 偏移恰为 0 时不更新 `mcuToBox` | 是（边角） |
| Q7 | 写缓冲、样本表没有锁；并发 write 互相覆盖 | 竞态，不测 |

---

## 4. 用户可见 ABI

### 4.1 netlink 协议 31

#### 4.1.1 套接字

- `socket(AF_NETLINK, SOCK_RAW, 31)`；内核端只在 `init_net`，配置为：无多播组（`groups = 0`）、标志 0、只有输入回调 [确·静]。
- 模块未加载时该 `socket()` 失败（主线行为：`EPROTONOSUPPORT`）[确·源]；加载后成功 [确·跑]。
- 权限：模块不做任何 capability 检查；向内核（目的端口 0、组 0）发送不需要特权 [确·静 + 确·源]。真机上另受 SELinux 约束（策略未分析）。
- 客户端须 `bind` 一个端口号，并把**同一个值**填进每条请求的 `nlmsg_pid`。内核**只看消息头里的 `nlmsg_pid`**（不看套接字的实际端口号），把它既当作应答 / 推送的目的端口，又当作进程号做存活检查（§4.1.4）。因此该值必须同时是：已绑定的 netlink 端口号、初始 PID 命名空间里一个存活任务的 ID。原厂库与 pico-copro 都用 `getpid()` [确·静]。

#### 4.1.2 请求（用户 → 内核）

```c
struct nlmsghdr {            /* 16 字节 */
    __u32 nlmsg_len;         /* 头 + 负载；负载长度必须 >= 17（即 nlmsg_len >= 33） */
    __u16 nlmsg_type;        /* 不检查；原厂库填 0 */
    __u16 nlmsg_flags;       /* 不检查；填 0 */
    __u32 nlmsg_seq;         /* 不检查；填 0 */
    __u32 nlmsg_pid;         /* 见 4.1.1 */
};
char payload[];              /* ASCII 命令，按前缀比较 */
```

| 负载（前缀比较） | 动作 | 应答文本 |
|---|---|---|
| 前 17 字节 = `Register callback` | 登记 `nlmsg_pid`；已登记则不变 | `REGISTER_ACK`（重复登记也是 ACK）；仅当内存分配失败时 `REGISTER_NACK` |
| 前 10 字节 = `UNREGISTER` | 注销 `nlmsg_pid` | 原已登记 → `REGISTER_ACK`；未登记 → `REGISTER_NACK` |
| 其他 | 无 | `UNKNOWN_MSG` |
| 负载长度 ≤ 16 | 只打错误日志 | **无应答** |

全部 [确·静 + 确·跑]。要点：
- 长度门槛对所有命令一视同仁，所以 `UNREGISTER` 也必须填充到负载 ≥ 17 字节。原厂库与 pico-copro 总是发 0x410 字节（头 + 0x400，命令后补 0）。
- 比较是前缀比较：`Register callbackXYZ` 也算登记 [确·跑]。
- 不走标准 netlink 应答机制：`NLM_F_ACK` 等标志被忽略，没有 `NLMSG_ERROR`。
- 登记时**不**立即推送当前偏移；客户端用 `ioctl 0x40016d01` 取初值（原厂库在打开设备时就这么做）[确·静]。
- 应答发往 `nlmsg_pid`；发不出去（该端口没有套接字）只打日志，登记照样生效 [确·静]。

#### 4.1.3 应答（内核 → 用户）

单播；`nlmsghdr`：`nlmsg_type = 3`（NLMSG_DONE）、`nlmsg_flags = 0`、`nlmsg_seq = 0`、`nlmsg_pid = 0`；负载 = 文本加结尾 NUL，`nlmsg_len = 16 + strlen + 1`：`REGISTER_ACK` → 29，`REGISTER_NACK` → 30，`UNKNOWN_MSG` → 28。源地址端口 0、组 0。接收到的数据报长度按 4 对齐（32 / 32 / 28）[确·静 + 确·跑]。
原厂库判定：负载前 12 字节等于 `REGISTER_ACK` 即登记成功，等待上限 5 s，失败重连 [确·静]。

#### 4.1.4 偏移推送（内核 → 用户）

时机：每次配对成功（§3.2 第 4 步）一次；对每个登记的端口各发一条单播，非阻塞。没有周期性推送，没有多播。
`nlmsghdr`：`nlmsg_len = 48`、`type = 3`、`flags = 0`、`seq = 0`、`pid = 0`。负载 32 字节，小端：

```c
struct ts_offset_msg {
    __s64 copro_offset;   /* +0x00  box_qts - vts；qns = vts + copro_offset */
    __u64 vts;            /* +0x08  配对所用的线上 vts */
    __u64 box_qts;        /* +0x10  配对所用的 qns(写入的 tick) */
    __s64 mcu_offset;     /* +0x18  见 3.3；qns ≈ mcu_ns + mcu_offset */
};
```

[确·静 + 确·跑]。客户端按"负载长度 = 32"与文本应答区分（pico-copro 的做法）。
存活检查：每次推送前，内核对每个登记的 ID 查任务；任务不存在或已死 → 打一行日志并删除该登记，不发送 [确·静]。发送失败（接收缓冲满、端口无套接字）只打日志，登记保留 [确·静]。多个登记者之间的发送顺序不属契约。

### 4.2 `/dev/copro_ts`

没有按文件描述符的状态；可多次打开；`open` / `release` 只打日志 [确·静]。

| 操作 | 语义 | 返回 | 标记 |
|---|---|---|---|
| `write(buf, n)` | 取 `buf` 的前 8 字节为 u64 小端 **tick**（脉冲在 AP 计数器上的原始计数）；不足 8 字节的部分按 0 补；其余字节忽略；文件位置无意义。记录 box 样本并触发配对（§3） | 成功返回 **0**（不是 n）；`n > 4096` → `-EMSGSIZE`；用户缓冲不可读 → **`-EINVAL`**（不是 EFAULT） | [确·静 + 确·跑] |
| `ioctl(0x40016d01, s64 *)` | 把"当前偏移"（最近一次配对的 `copro_offset`，初值 0）写到用户指针，8 字节 | 0；指针无效 `-EFAULT` | [确·静 + 确·跑] |
| `ioctl(0x40016d02, u64 *)` | 把 `qns(当前 CNTVCT)` 写到用户指针，8 字节 | 0；`-EFAULT` | [确·静 + 确·跑] |
| `ioctl(0x40016d03)` | 清空 box 样本并把 box 序号归零；**不**清当前偏移、不清 Vivian 样本、不清登记表；参数忽略 | 0 | [确·静 + 确·跑] |
| 其他 ioctl 命令 | 打错误日志 | **`-EINVAL`**（不是 ENOTTY） | [确·静 + 确·跑] |
| 32 位兼容 ioctl | 无处理函数 | `-ENOTTY`（内核默认） | [确·静] / [确·源] |
| `read` | 无处理函数 | `-EINVAL` | [确·跑] |
| `poll` | 无处理函数 → 内核默认：总是可读可写（请求 IN\|OUT 得到 IN\|OUT） | — | [确·跑] |
| `mmap` | 无处理函数 | `-ENODEV` | [确·跑] |
| `lseek` | 无处理函数 | `-ESPIPE` | [确·跑] |

ioctl 号按 `_IOW('m', n, 1 字节)` 编码（方向位 = 写、大小 = 1），实际却向用户写 8 字节；原样照搬，不要"修正"。
**write 返回 0 是契约**：原厂库把非 0 返回值一律当错误报 [确·静]；按惯例返回字节数会让原厂用户态报错。
原厂库的用法 [确·静]：`O_RDWR` 打开；打开后先 `ioctl 01` 取初始偏移；`ts_send` = write 8 字节；`get_qtimer_ns` = `ioctl 02`；`set_box_timer_clean` = `ioctl 03`；换算函数是简单加减：`qcom_ns = copro_ns + copro_offset`、`qcom_ns = mcu_ns + mcu_offset` 及其逆。

### 4.3 内核内接口（供其他模块；配置 a / b / c 的 B8 测试不涉及）

原厂模块导出 4 个符号 [确·静]（原型为等价写法）：

```c
int register_timesync_event_notifier(struct notifier_block *nb);    /* 原子通知链 */
int unregister_timesync_event_notifier(struct notifier_block *nb);
int ts_copro_to_qtimer_ns(u64 *ts);    /* *ts += 当前偏移；未 probe 时 -EINVAL */
int ts_copro_get_offset(s64 *offset);  /* 取当前偏移；未 probe 时 -EINVAL */
```

通知链：每次配对成功、在 netlink 推送**之后**调用一次，`val = 1`，`data` 指向与 §4.1.4 相同的 32 字节结构（使用者按偏移 +0x08、+0x10 取 `vts`、`box_qts`）[确·静]。只有将来要在自写驱动之上加载原厂使用者模块时才需要按原名、原 CRC 导出，不在 B8 范围。

### 4.4 pico-copro 现状（供实现侧对照）

- `src/timesync.c`：netlink 31 客户端，行为与 §4.1 一致（绑定 `getpid()`、0x410 字节请求、负载长度 32 判推送、`UNREGISTER` 同样填充到 0x410）；`pc_time_vivian_to_host(v) = v + copro_offset` 用于位姿时间戳 [确·源]。
- **没有** `/dev/copro_ts` 的封装（写 tick、三个 ioctl），`copro-cli` 也**没有** `timesync` 子命令 [确·源]。B8 的用户态测试需要补这两样（或单独的测试程序）。

---

## 5. 模型的 Vivian 对端、合成时钟、三配置比较

本节是设计提案（选择），实现侧可调整接口名字，但公式与可观测量请保持。

### 5.1 对端状态机

状态：`enabled`（默认 **off**，保证 P3 既有 transcript 不变）、`seq`（u32，初值 0）、`mcu_off`（s64）、最近 16 个脉冲的历史 `{seq, tick, vts, mcu_off}`。

```
            tsync on                     脉冲时刻 T_k（场景 / 命令 / 周期定时器）
  OFF ───────────────► IDLE ───────────────────────────────────────────► 锁存
   ▲                    ▲   锁存：tick_k = cnt(T_k)，vts_k = vclock(T_k)，记入历史，seq 取当前值后 +1
   │ tsync off          │   T_k + ipc-delay：链路 up → 在 (4,5) 发 {0x30530705, seq, vts 低, vts 高, mcu_off 低, mcu_off 高}（6 个字，字 6 = 0）
   └────────────────────┘                    链路 down / 被 `tsync ipc off` 抑制 → 不发，记一条 X / S
```

- 发送走现有 `device-spec.md` §5.4 的 V→AP 队列（寄存器模式、MSI 16、等 AP 写 SEND = 2 再发下一条）；MSI 16 被屏蔽时按现有 §6.5 规则挂起。
- 对端**从不**期待 AP 在 (3,0) 上发任何东西；AP→V 的 `0x30530705` 若出现，按现有"unhandled"处理并记 `X`。
- `seq` 在同一次 QEMU 运行里跨链路周期保持（SH 不随 AP 重新枚举而重启）[推，选择]；`tsync reset` 清零。
- 对端不知道 AP 有没有登记者、有没有配对成功；没有任何反馈路径。

### 5.2 确定性的合成时钟

设 `T` = `QEMU_CLOCK_VIRTUAL`（ns），`P` = QEMU 计数器周期（ns）= `floor(10^9 / cntfrq)`（`cntfrq = 19200000` 时 P = 52；1 GHz 时 P = 1）。

```
cnt(T)    = floor(T / P)                         /* 必须等于客体此刻读到的 CNTVCT_EL0 */
Q(T)      = floor(cnt(T) × 625 / 12)             /* = qns(cnt(T))，AP 的"QTimer 纳秒" */
vclock(T) = V0 + Q(T) + sign(ppm) × floor(Q(T) × |ppm| / 10^6)
```

- 参数（模型属性 + 钩子可改）：`tsync-v0`（s64，默认 5 000 000 000）、`tsync-ppm`（s32，默认 20）、`tsync-mcu-off`（s64，默认 100 000）、`tsync-ipc-delay`（µs，默认 2000，须远小于 15 ms）、`cnt-period-ns`（默认按首个 CPU 的计数器频率自动取，须与 QEMU 一致）。
- 对任一脉冲 k 的**期望值**（只由 T_k 和参数决定）：
  `box_qts = Q(T_k)`，`vts = vclock(T_k)`，`copro_offset = Q(T_k) − vclock(T_k) = −(V0 + sign(ppm) × floor(Q(T_k) × |ppm| / 10^6))`。
- 把时钟定义在 Q 上而不是直接定义在 T 上，是为了让期望偏移可以用整数精确算出，且与 P 的取整无关。
- 与现有位姿时间戳的关系：现有模型的 V 时钟是 `T + vclock-offset`（`device-spec.md` §13.5）。建议 `tsync` 打开时位姿生产者改用同一个 `vclock(T)`，这样"位姿时间戳 + copro_offset ≈ 生产时刻的 qns"可以端到端验证（§5.5 S12）；`tsync` 关闭时保持旧公式。
- 校准自检（必须做，[推] 的部分靠它变成 [确]）：钩子 `tsync now` 返回模型算的 `cnt(now)`；客体在其前后各做一次 `ioctl 0x40016d02`，要求 `q_before ≤ qns(cnt) ≤ q_after`。

### 5.3 AP 侧"脉冲捕获"的替身与测试钩子

真机上 tick 来自内核之外（ADSP）。QEMU 里由模型把 `tick_k` 告诉测试程序，测试程序再 `write(/dev/copro_ts)`。建议的钩子（sim_ctl / 场景文件 / QMP 共用词汇，沿用 `device-spec.md` §16 的文本约定）：

| 命令 | 效果 | 回复 |
|---|---|---|
| `tsync on\|off` | 开关对端 | `ok` |
| `tsync arm <t0_ms> <period_ms> <count>` | **绝对**虚拟时间表：`T_k = (t0 + k × period) ms`，k = 0…count−1；t0 已过去则不排 | `ok` / `late` |
| `tsync pulse [delay_us]` | 相对触发：`T = now + delay`（默认 1000 µs） | `ok <seq> <tick>` |
| `tsync get <seq>` / `tsync last` | 查历史 | `ok <seq> <tick> <vts> <mcu_off>` / `none` |
| `tsync now` | 校准用 | `ok <cnt(now)>` |
| `tsync set v0\|ppm\|mcu-off\|ipc-delay <值>` | 改参数（对之后的脉冲生效） | `ok` |
| `tsync ipc on\|off` | off：脉冲照常锁存、可查，但不发 IPC（模拟丢消息） | `ok` |
| `tsync reset` | `seq` 与历史清零 | `ok` |

数值一律十进制。transcript：每个脉冲记一条 `S tsync pulse seq= tick= vts=`，其余沿用现有 ipc / MSI 事件。
在对端实现之前，配置 a 可以用**现有**钩子 `x-ipc-v2a 5 0x30530705 …` 加场景文件达到同样效果（§1.8）。

### 5.4 哪些值在不同内核间会合理地不同，怎么规范化

| 量 | 是否随内核变 | 处理 |
|---|---|---|
| 推送的 32 字节（`copro_offset`、`vts`、`box_qts`、`mcu_offset`） | **绝对时间表**（`tsync arm` / 场景文件）下不变：只由 T_k、参数、配对结果决定。相对触发（`tsync pulse`）下 T_k 取决于命令到达模型的时刻，会变 | 严格模式：用绝对时间表，逐字节比较。相对模式：不比较原值，改为逐条检查不变式：(i) `box_qts − vts == copro_offset`；(ii) `vts == vclock` 公式代入 `box_qts`；(iii) `mcu_offset` 满足 §3.3（首条为 0，其后 = 最近到达消息的 `mcu_off` + 当时的当前偏移）；输出规范化为"第 n 条：ok / 违反哪条" |
| `ioctl 0x40016d01` 的值 | 同上（等于最近一次推送的 `copro_offset`） | 同上 |
| `ioctl 0x40016d02` 的值 | **总是变**（采样时刻） | 只检查单调不减、以及 §5.2 的夹逼关系；不进比较 |
| 推送到达用户态的时刻、write 到推送的延迟 | 变（工作队列调度、原厂 jiffy 轮询 vs 自写驱动事件驱动） | 测试只用"在超时内收到 / 没收到"，超时取 ≥ 300 ms 客体时间 |
| 重试次数、内核日志文本、ipc_logging 内容 | 变 | 不比较 |
| netlink 应答 / 推送的头字段、文本、长度 | 不变（§4.1.3、§4.1.4） | 逐字段比较 |
| `nlmsg_pid`、进程号、misc minor、sysfs 路径、驱动名 | 可能变 | 规范化掉 |
| 各操作的 errno（§4.2 表） | 应不变 | 逐项比较；自写驱动若有意偏离须进允许清单 |
| 设备级 transcript：(4,5) 上的 7 字消息、MSI 16 次数、AP 写 SEND = 2 | 绝对时间表下内容与次数不变；时间戳本来就被 N2 去掉 | 相对模式下需新增一条规范化规则去掉 `tick` / `vts` / 消息字 2–3 |
| 怪癖 Q1–Q4、Q6 引起的"有没有推送" | 取决于自写驱动是否复现 | 见 §6 |

### 5.5 测试场景

约定：`cntfrq=19200000`；脉冲周期 ≥ 500 ms；测试程序先登记 netlink、再开始脉冲；每个脉冲后等 `ioctl 02 ≥ Q(T_k) + 100 ms` 再动作，然后收 netlink 300 ms。

| # | 场景 | 期望（原厂） |
|---|---|---|
| S0 | 校准：`tsync now` 夹逼；10 ms 睡眠前后 `ioctl 02` 之差 ≈ 10 ms | 通过 |
| S1 | 预热脉冲：模块加载后第一个脉冲，写 tick | **无推送**（Q1）；`ioctl 01` = 0 |
| S2 | 正常脉冲 ×N，逐个写 tick | 每个一条推送；`copro_offset` = §5.2 期望值；首条 `mcu_offset` = 0，其后按 §3.3；`ioctl 01` 跟随 |
| S3 | 漂移：ppm = +20 / −20 / 0，N 个脉冲 | 偏移按 `floor(Q × ppm / 10^6)` 逐步变化；ppm = 0 且 V0 = 0 时触发 Q6（偏移 0） |
| S4 | 有脉冲不写 | 无推送 |
| S5 | 有写无 IPC（`tsync ipc off`） | 无推送；之后的正常脉冲照常 |
| S6 | tick 偏差：+10 ms、−14 ms（配对，偏移带同样偏差）；+20 ms、−16 ms（不配对） | 如括号 |
| S7 | 同一 tick 连写两次 | 只有一条推送 |
| S8 | 先写后到：在 `T_k − 30 ms` 写 `tick_k`（绝对时间表下可预知） | 消息到达后出推送 |
| S9 | `ioctl 03` 后 `ioctl 01` 不变；下一个脉冲照常推送 | 如左（避开 Q4：清空前至少成功配对过两次） |
| S10 | 登记状态机：短消息（负载 16）无应答；登记 / 重复登记 / 注销 / 重复注销 / 未知命令 / 前缀命令；头字段与长度 | §4.1.2、§4.1.3 |
| S11 | 多登记者（两个进程）；其中一个退出后下一次推送只到存活者；未登记进程收不到 | 如左 |
| S12 | 端到端：打开位姿生产者，位姿时间戳 + `copro_offset` 与读取时刻的 `ioctl 02` 之差在几十 ms 内（依赖 §5.2 的时钟统一） | 通过 |
| S13 | `/dev/copro_ts` 各操作的返回值与 errno（§4.2 表）；write 0 / 4 / 8 / 4096 / 4097 字节 | §4.2 |
| S14 | 模块未加载时 `socket(…, 31)` 失败、`/dev/copro_ts` 不存在；加载后出现 | 如左 |
| S15 | 3 条窗口：连续 4 个脉冲不写，再写第 1 个的 tick | 无推送（样本已被挤出） |
| S16 | 链路 down 期间的脉冲（模型丢弃）；恢复后照常 | 无推送 → 恢复 |
| S17（只在自写栈上） | `nlmsg_len` 大于实际长度的畸形请求；并发 write；unbind / rebind 后功能恢复 | 自写驱动须安全处理（§1.9） |

不进三配置比较、只作原厂行为记录的：Q3（写旧 tick 重推旧对）。

### 5.6 参考向量（合成数据，§1.8 的原厂实测）[确·跑]

设置：P = 52；脉冲 k 在 `T_k = (30000 + 1000k) ms`；注入的 `vts_k = Q(T_k) + 5 000 000 000 + 1000k`、`coproMcuOffset_k = 100000 + k`；消息在 T_k 即刻发出。`Q(T_0) = 30 048 076 875`，`Q(T_1) = 31 049 679 479`，`Q(T_2) = 32 051 282 031`。

| k | 用户动作 | 推送（copro_offset / mcu_offset） |
|---|---|---|
| 0 | 写 `tick_0` | 无（Q1） |
| 1 | 写 `tick_1` | −5 000 001 000 / 0 |
| 2 | 写 `tick_2` | −5 000 002 000 / −4 999 900 998（= 100002 + (−5 000 001 000)） |
| 3 | 不写 | 无 |
| 4 | 写 `tick_4 + 192000`（+10 ms） | −4 990 004 000 / −4 999 901 996（= 100004 + 脉冲 2 的偏移） |
| 5 | 写 `tick_5 + 384000`（+20 ms） | 无 |
| 6 | 写 `tick_6`；再写一次 | −5 000 006 000 / −4 989 903 994；第二次无 |
| 7 | `ioctl 03`（之后 `ioctl 01` 仍为 −5 000 006 000）；写 `tick_7` | −5 000 007 000 / −4 999 905 993 |
| 8 | 写 `tick_8`；再写 `tick_7` | −5 000 008 000 / −4 999 906 992；随后**又推**脉冲 7 的一对（−5 000 007 000，Q3），`ioctl 01` 回到 −5 000 007 000 |
| 9 | 在 `Q(T_9) − 30 ms` 写 `tick_9` | 到达前无；到达后 −5 000 009 000 / −4 999 906 991 |
| 10 | 写 `tick_10 − 268800`（−14 ms） | −5 014 010 000 / −4 999 908 990 |
| 11 | 写 `tick_11 − 307200`（−16 ms） | 无 |

每条推送的 `vts`、`box_qts` 等于注入的 `vts_k` 与 `qns(写入的 tick)`。

---

## 6. 给自写驱动的契约与取舍

**必须照做（契约）**：
- 接收 `0x30530705`（域 4 通道 5），字段偏移按 §2.2；到达时刻在接收回调入口读计数器。
- `qns = floor(tick × 625 / 12)`，计数器用 CPU 虚拟计数器。说明：`arch_timer_read_counter` 在原厂内核（且在允许导入表里）和主线测试内核上都有导出；`arch_timer_get_rate` 两边都**没有**导出，所以写死 19.2 MHz 是现实的做法，QEMU 里靠 `cntfrq` 对齐 [确·源：两份 `Module.symvers`]。
- 配对规则、±15 ms 窗口、`copro_offset = box − vts`、只用最近一次写入、Vivian 样本保留 3 条（§3.1、§3.2）。
- netlink 31 的全部细节（§4.1）与 `/dev/copro_ts` 的全部细节（§4.2），包括 write 返回 0、各 errno、ioctl 号、应答文本与长度、推送结构。
- "先写后到也能配对"（§3.4 的可观测后果）。

**建议复现的原厂怪癖**（便宜，且否则三配置比较要加允许清单）：Q1（首条消息不配对）、Q2（`mcu_offset` 滞后）、Q6。若决定不复现 Q1，测试须把预热脉冲的结果列入允许差异。

**不要复现**：
- 无限期每 jiffy 轮询（Q5）：改为事件驱动——每次写入和每次消息到达时，对"尚未配对的最近一次写入"尝试一次即可，可观测结果相同。
- 不校验 `nlmsg_len`（§1.9）：必须按实际长度校验。
- probe 失败路径不释放 netlink 套接字、remove 后留悬空状态（§1.9）。
- 无锁的样本表（Q7）。
- Q3、Q4 属于未定义边角：测试不依赖；自写驱动可以选择"已配对过的 Vivian 样本不再配对"。

**实现提示**（非契约）：
- 存活检查：`find_task_by_vpid` 在主线测试内核里没有导出（原厂 GKI 有）；可用 `find_vpid` + `pid_task`，或用 netlink 的端口释放通知清理登记（两者在两种内核上都有导出）[确·源]。后者与原厂的差别（套接字关闭即注销 vs 进程死亡才注销）只在 S11 的边角可见。
- 协议号 31 是原厂私有用法（主线 `MAX_LINKS` = 32，31 未分配）[确·源]；这是兼容 ABI，上游化时需另行设计。
- liteipc 的接收回调在硬中断上下文；推送与通知放到进程上下文。

---

## 7. 相邻机制（不在 B8 范围，列出以免混淆）

| 机制 | 说明 | 标记 |
|---|---|---|
| `copro_reset` 的时间下发 | 它订阅 §4.3 的通知链，记下最近一对 `(vts, box_qts)`，在心跳处理里经 liteipc `0x22231003`（命令 3、4）把 AP 的单调 / 实时时钟及其对应的 Vivian 时间发给 A55。配置 a 不加载 `copro_reset` | [确·静]（订阅与取值）/ [确·源]（消息格式见 `p0-dep-copro_liteipc.md` §6.1） |
| LiteRPC 服务 `vivian_timer_sync_svr` | Vivian A55 Linux 上的 `timer_sync_server`，接收 AP 发来的一个偏移并写入 Vivian 的全局定时器偏移寄存器；AP 侧调用者未分析 | [确·静]（字符串级）/ 其余未知 |
| 显示、相机、扩展坞模块 | `msm_drm`、`vivid`、`station_tp` 通过 §4.3 的导出符号取偏移 | [确·静] |
| 真机 AP 侧的脉冲捕获 | 高通 Sensing Hub 的 "Tsync Sensor" → 传感器 HAL → 系统服务 → `write(/dev/copro_ts)` | [确·源]（笔记）；主线上没有对应物，属真机开放问题 |

---

## 8. 未知与置信度

| # | 未知 | 现状 | 对 B8 的影响 |
|---|---|---|---|
| U1 | 同步脉冲的物理来源与连线 | [推]：SH 固件里处理该中断的任务同时负责与一颗无线 MCU 通信，脉冲可能由那颗 MCU 发出并同时接到 Vivian SH 与高通 Sensing Hub；未证实 | 无（模型自己定脉冲） |
| U2 | 脉冲周期 | 未知。AP 模块的常量只说明周期应明显大于 15 ms；SH 固件每约 300 条消息打一行统计 | 测试周期自选（≥ 500 ms）；真机软件对周期的假设未知 |
| U3 | `vts` 是硬件在脉冲沿锁存的，还是任务里读的 | 未知（影响真机精度，不影响协议） | 无 |
| U4 | 字 1 序号的起始值、何时复位 | [推] 上电从 0 起；AP 不读 | 无 |
| U5 | `coproMcuOffset` 的精确定义、"MCU"指哪颗芯片、无 MCU 时的取值 | [推]：SH 把它加到 MCU 侧数据包的时间戳上再转发，所以 `Vivian_ns = mcu_ns + coproMcuOffset`；"MCU" 很可能是 U1 的无线 MCU | 模型用常数即可 |
| U6 | 真机上传感器 HAL 交出的时间戳单位（原始 tick） | [推]：由内核的 `×625/12` 反推，未在 HAL 里核对 | 无（测试程序直接写 tick） |
| U7 | `lite_ipc_register_msg_cb` 何时失败（原厂模块为此重试 5 次，每次间隔 1–1.5 ms） | 未知；实测一次成功 | 无 |
| U8 | 1 GHz 计数器下原厂模块的表现 | [推] 能工作但单位失真（§1.7）；未实测 | 建议统一用 19.2 MHz |
| U9 | 虚拟计数器偏移（CNTVOFF）在 virt 上恒为 0 | [推]；§1.8 的实测（到达 qns 与 `qns(floor(T/52))` 只差微秒）与之相符 | §5.2 的校准自检覆盖 |
| U10 | Android 上 netlink 31 与 `/dev/copro_ts` 的 SELinux 策略 | 未分析 | 无 |
| U11 | 挂起 / 恢复期间的行为（脉冲是否继续、偏移是否失效） | 模块的 PM 回调是空的；计数器是否在挂起中停走取决于平台 | PM 不在范围 |
| U12 | 原厂用户态对推送频率、丢失、`mcu_offset = 0` 的容忍度 | 未分析 | 无 |

笔记与二进制的出入（本次复核的裁决）：
1. 通道说法：见 §2.1 的更正（二进制 / liteipc 文档为准）。
2. 笔记写"内核要求负载 ≥ 16 字节"：实际要求 **≥ 17**（负载恰为 16 时只打日志、无应答）[确·静 + 确·跑]。
3. 笔记写回调"len 必须 > 4"：实际只打日志，不拒绝 [确·静]。
4. 笔记写"最小差 > 33.3 ms 或样本已用过 → 重试"：33.3 ms 那个比较在实际取值范围内等价于"15 ms 内没有候选"；两条重试路径的间隔实际都是 1 个 jiffy（文本里的"100 us""1 ms"只是日志措辞）[确·静]。
5. 笔记未提、本次新增：消息字 1 是序号；首条消息不可配对（Q1）；`mcu_offset` 滞后（Q2）；write 返回 0 且原厂库依赖这一点；各操作的 errno；`UNREGISTER` 也受长度门槛约束；`nlmsg_pid` 兼作端口号与进程号；QEMU 计数器周期取整。
