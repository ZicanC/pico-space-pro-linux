# B8 传感器通路行为规格（原厂 copro_sensor / copro_als / copro_common 与 Vivian 侧 `sensor_vivian_svr`）

范围：阶段 B8 把传感器通路加进三种配置。本文是洁净室分工里**分析侧**的唯一交付物：实现者（QEMU 设备模型里的传感器服务、主线风格的替代驱动）只看本文，不看原厂二进制。
内容：§1 原厂模块在配置 a 里怎么加载（P0）；§2 模型必须仿真的 Vivian 侧服务与 AP 内核侧可观察行为；§3 用户可见 AP ABI 总表（替代驱动必须复现的东西）；§4 确定性合成数据与测试场景建议；§5 未知项；§6 与旧笔记不一致之处的裁决。

来源：对 SpaceOS 6.3.1 b19307 的静态分析（AP 内核模块 `copro_sensor.ko`、`copro_als.ko`、`copro_common.ko` 本轮逐函数复核；Vivian 侧服务与库沿用 `re/sensor-notes.md` 并抽查了服务的三条命令处理路径）。**没有任何真机数据，也没有在 QEMU 里实际加载过这三个模块**——§1 的"能加载"是符号与依赖层面的结论，需要 P0 实验确认。

标记：
- **[确]** = 在二进制里直接读到；**[推]** = 推断；**[选]** = 本文给模型 / 测试做的设计选择（不是原厂事实）。
- **〔契约〕** = 线上格式或用户态 ABI，互操作必需；**〔附带〕** = 原厂实现的偶然细节，替代驱动不必复现（列出来只是为了解释差分测试里会看到什么，或提示陷阱）。
- 数值小端；偏移十六进制；HZ = 250（1 jiffy = 4 ms）[确]。
- 相关文档：`p0-feasibility.md`（配置 a 的现有模块栈）、`p0-dep-literpc-litequeue.md`（LiteRPC / LiteQueue 内核 API 与表格式）、`device-spec.md` §11（V 侧名字服务）、§13（LiteQueue V 侧）、§16（钩子）。

---

## 1. P0：在配置 a 里加载原厂传感器模块

### 1.1 模块清单与顺序

在现有顺序（`p0-feasibility.md` §3.1，以 `copro_litequeue` 结尾）之后追加三个原厂模块，均取自 `/fwfs/vendor_dlkm/lib/modules/`：

```
… → copro_virtio → copro_literpc → copro_litequeue → copro_common → copro_sensor → copro_als
```

| 模块 | modinfo depends [确] | 作用 |
|---|---|---|
| `copro_common` | `copro_litequeue` | 纯库：环形缓冲区、RPC 头填充、带重试的队列打开。无 init/exit、无设备 |
| `copro_sensor` | `copro_common, copro_literpc, trace_console, copro_litequeue` | 平台驱动 + 3 个 misc 设备 + 1 个内核线程 |
| `copro_als` | `copro_common, copro_literpc, copro_pcie, copro_litequeue` | 平台驱动 + 1 个 misc 设备 + 打开期间的 1 个内核线程。可选：不加载它不影响 copro_sensor |

三者 vermagic 与现有原厂模块相同（`6.12.58-android16-6-maybe-dirty-4k SMP preempt mod_unload modversions aarch64`），均未签名 [确]。

顺序约束 [确]：只有符号依赖（上表）。两个驱动的 probe 不访问硬件、不依赖链路是否已起来，所以放在 `copro_litequeue` 之后任何位置都行；放在 `copro_literpc` 的 rpmsg 通道出现之前或之后都能工作（见 §1.6：首次 `open()` 自己去连服务，不依赖事件）。

### 1.2 未解析导入与桩

对三个模块的全部导入（copro_sensor 56 个、copro_als 49 个、copro_common 9 个）逐个核对 `out/modbuild/stock-module-imports.tsv`：**全部能由"原厂 Image 导出 + 已加载的原厂模块"解析，CRC 一致，且都在无签名模块允许导入的名单里** [确]。**不需要新的桩符号，现有两个桩也不用改。**

非 vmlinux 的导入及提供者 [确]：

| 提供者 | 符号 | 使用者 |
|---|---|---|
| `copro_common` | `fill_rpc_blob_head`、`is_not_empty`、`copro_lq_open_retry`、`copro_sensor_ring_buffer_init` | sensor、als |
| `copro_literpc` | `literpc_connect_server`、`literpc_disconnect_server`、`literpc_send_timeout`、`literpc_bevent_cons_register`、`literpc_bevent_cons_deregister` | sensor、als |
| `copro_litequeue` | `lq_open`（经 copro_common）、`lq_close`、`lq_read`；`lq_getinfo`（仅 sensor） | sensor、als、common |
| `trace_console` | `trace_report` | sensor（只在出错路径上报） |
| `copro_pcie` | `copro_pci_get_pci_dev` | als（只在 probe 里判断"协处理器是否在线"） |

vmlinux 导入都是常规内核 API（platform / misc / kthread / workqueue / mutex / waitqueue / `dma_alloc_attrs` / `dma_free_attrs` / `remap_pfn_range` / `sched_setscheduler` / uaccess / `usleep_range_state` 等）。两个驱动**不导入**任何 `of_*`、sysfs、debugfs、GPIO、中断、时钟、regulator 符号 [确]。`copro_common` 自己导出 6 个符号（上表 4 个加 `ring_buffer_put`、`ring_buffer_deinit`），都不在受保护导出名单里 [确]。

### 1.3 设备树

驱动按 compatible 绑定，**不读任何属性**（没有 `of_*` 导入）[确]。现有 `stock/dts/copro-nodes.dtsi` 的 B 组里已经有这两个节点，三份 `out/dts/virt-copro*.dtb` 里都能找到 `bytedance,copro-sensor` [确]；只要生成 DTB 时没有定义 `PSL_NO_SERVICE_NODES` 就不用改 DT。

所需的最小片段（本文所写，无设备专有值）：

```dts
/ {
	soc {
		/* 两个节点都只需要 compatible；没有 reg、没有中断、没有 memory-region。
		 * 父总线须是会被 of_platform 展开的总线（simple-bus），且不能带把 32 位
		 * DMA 地址排除在外的 dma-ranges：驱动用自己的 platform device 做
		 * 一致性 DMA 分配（§1.4）。 */
		copro_sensor: copro_sensor {
			compatible = "bytedance,copro-sensor";
			status = "okay";
		};

		copro_als: copro_als {
			compatible = "bytedance,copro-als";
			status = "okay";
		};
	};
};
```

平台驱动名：`bytedance_copro_sensor`、`bytedance_copro_als` [确]。

### 1.4 内存需求

- 无 reserved-memory / CMA 专属需求 [确：不读 DT]。
- 环形缓冲区用 `dma_alloc_attrs(本驱动的 platform device, size, GFP_KERNEL)` 分配 [确]：
  - copro_sensor：每个设备节点一个环，152 × 400，分配 0xf000 字节（60 KiB），**在该节点 `open()` 时分配**、`release()` 时释放；
  - copro_als：一个环，4992 × 50，分配 0x3d000 字节（244 KiB），**在 probe 时分配**（失败重试 5 次、间隔 5–7 ms），驱动存在期间一直保留。
- 另各有一个接收暂存区（devm 分配）：sensor 192 字节，als 4992 字节 [确]。
- 在 QEMU virt 上：OF 平台设备默认 32 位一致性 DMA 掩码、dma-direct、无 IOMMU，`-m 2G` 时全部内存在 4 GiB 以下，分配应当成功 [推]。mmap 用"DMA 句柄当物理地址"做 `remap_pfn_range`，在 dma-direct 且无偏移时成立 [推]。

### 1.5 probe 后出现的东西

| 对象 | 内容 | 标记 |
|---|---|---|
| misc 设备（动态次设备号） | `/dev/copro_sensor`、`/dev/copro_ctrl`、`/dev/copro_tracker`（copro_sensor）；`/dev/copro_als`（copro_als）。**probe 时就注册，与链路 / 在线状态无关**；remove 时注销 | [确]〔契约〕 |
| 文件操作 | 四个节点都只有 `unlocked_ioctl`、`mmap`、`open`、`release`。**没有 read / write / poll / llseek / compat_ioctl** | [确]〔契约〕 |
| sysfs / debugfs | 驱动自己不建任何属性或目录；只有内核核心自动产生的 `/sys/class/misc/<名字>`、`/sys/bus/platform/drivers/bytedance_copro_{sensor,als}`、`/sys/module/*` | [确] |
| 内核线程 | copro_sensor：probe 时创建 `copro_sensor:data_thread`（创建后不唤醒，第一次 `open()` 才唤醒；绑定全部 CPU；运行后把自己设为 SCHED_FIFO 优先级 52）。copro_als：`open()` 时创建 `als_sensor_thread`，`release()` 时停止（SCHED_FIFO 52；默认想绑 CPU 3–7） | [确]〔附带〕 |
| 事件订阅 | 向 literpc 的事件管理器注册消费者 `bd_copro_sensor` / `bd_copro_als`（事件 0 = A55 上线，1 = A55 下线）。注册时不回放当前状态 | [确]〔附带〕 |
| PM | 两个驱动都有 suspend / resume 回调（挂起时停读、恢复时把队列里积压的元素读空丢弃）。不在 B8 范围 | [确]〔附带〕 |
| 日志前缀 | `[COPRO_SENSOR]`、`[COPRO_ALS]`、`[CSR]`（copro_common）；probe 成功各有一行 `Done` / `probe done` | [确] |

客体里要有常驻 `mdev -d`（现有 initramfs 已有），节点才会出现在 `/dev`。

### 1.6 什么触发它们去连 Vivian 服务

**不是 probe，也不是定时线程，而是用户态的第一次 `open()`** [确]：

copro_sensor（三个节点共用一个"会话"和一个客户端计数，上限 5 个同时打开的 fd）：

1. `open()` 任一节点：先给该节点分配新环（§2.8），然后客户端计数 0 → 1 时在调用者上下文里做"建会话"：
   1. 连接：`literpc_connect_server(域 4 = A55, "sensor_vivian_svr", 地址 0 = 按名字)`。失败（返回 NULL）则睡 5–7.2 ms 重试，共 5 次。每次尝试内部先向 **V 地址 0** 做名字查询（默认等 5000 ms，`p0-dep-literpc-litequeue.md` §3）。
   2. OPEN_CHANNEL RPC（§2.3），超时 10000 ms。
   3. 睡 1–1.2 ms；按回复里的队列名 `lq_open`，失败睡 5–7 ms 重试，共 5 次；`lq_getinfo` 核对元素大小必须是 0xc0。
   4. 唤醒数据线程。
2. 客户端计数 > 0 时再 `open()`（同一节点或别的节点）：不发任何 RPC，只分配环、计数加 1。
3. 计数回到 0 的那次 `release()`：发"全部关闭"的 CONFIG（§2.4）、关队列、发 CLOSE_CHANNEL、断开会话。

copro_als（单打开者）：`open()` 时依次连接（同样 5 次、5–7.2 ms）、OPEN_CHANNEL（is_flick 通道）、`lq_open`（5 次、2–3 ms，**不**核对元素大小）、创建并唤醒线程；`release()` 时停线程、"全部关闭"CONFIG、关队列、CLOSE_CHANNEL、断开。

在线事件的作用（〔附带〕，只在链路重建场景里看得到）[确]：
- A55 下线事件：关队列、断开会话、清通道号（fd 和环保留；之后的配置 ioctl 因没有会话而失败）。
- A55 上线事件：100 ms 后跑一次"重配"延迟工作——若有客户端且有节点做过成功的配置，就重新连接 + OPEN_CHANNEL + 开队列，并把**每个节点最后一次成功的配置**重发一遍（每节点只记一条；失败每 1 s 重试，最多 5 次）。没有客户端时直接跳过。copro_als 有对应的重配逻辑。

LiteRPC 通道：就是现有的 `rpmsg_chrdev:A55` 域（域号 4），不需要新的 rpmsg 通道或资源表项 [确]。内核客户端端点和用户态客户端一样会出现在 `/dev/literpc<M>` 与 sysfs 里（`p0-dep-literpc-litequeue.md` §3）。

### 1.7 用户态怎么驱动（细节见 §2、§3）

```
fd = open("/dev/copro_sensor", O_RDWR)        → 名字查询 + OPEN_CHANNEL，开 imu_raw_q
m  = mmap(NULL, 0xf000, PROT_READ, MAP_SHARED, fd, 0)
ioctl(fd, 0x40016d08, &cfg{type, rate})       → CONFIG；第一次成功的配置之后内核线程才开始读队列
… 轮询 m 里的环头，取事件 …
ioctl(fd, 0x40016d08, &cfg{type, rate = 0})   → CONFIG（关一个类型）
close(fd)                                     → CONFIG(type = 0xffffffff, rate = 0) + CLOSE_CHANNEL
```

### 1.8 在 QEMU 里的风险与陷阱（都需要 P0 实验确认）

| # | 项 | 说明 | 标记 |
|---|---|---|---|
| R1 | OPEN_CHANNEL 回复里的队列名不以 NUL 结尾 | copro_sensor 对回复 +0x1c 的 32 字节做长度检查，32 字节内没有 NUL → `__fortify_panic` → 原厂内核 panic。模型必须保证有 NUL。copro_als 同样输入只返回错误，不 panic | [确] |
| R2 | 用户映射是"设备内存"类型 | 两个驱动的 mmap 都把页属性改成 noncached（Device-nGnRnE，同 `/dev/lq` 的 COPRO 队列映射）。真机上对设备内存做非对齐访问会触发对齐异常；较新的 QEMU TCG 也实现了这一点。测试程序读映射时**只能用自然对齐的访问**（建议用 8 字节对齐的 volatile u64 循环把整个槽拷出来再解析，不要直接对映射调 libc `memcpy`，也不要直接取紧凑布局里的非对齐字段）。槽地址总是 8 字节对齐（0xc0 + 152·k、0xc0 + 4992·k） | [确] 页属性；[推] QEMU 行为 |
| R3 | copro_als 线程的 CPU 绑定 | 默认掩码是"CPU 3–7 中存在的那些"；`-smp 1`/`-smp 2` 下掩码为空。预期调度器在唤醒时回退到全部可用 CPU、不报错，线程照常运行 | [确] 掩码逻辑；[推] 回退 |
| R4 | SCHED_FIFO 轮询线程 | 传感器线程队列空时睡 `sleep_us … sleep_us + 200` µs（默认 1000）再查；`-smp 1` + icount 下会明显增加客体定时器事件，但不独占 CPU | [确] |
| R5 | 没有服务时 `open()` 的耗时 | 名字服务回 0xffffffff：5 次 × 约 6 ms 后 `open()` 失败。名字服务**不回复**：5 次 × 5 s ≈ 25 s 后失败。服务不回 OPEN_CHANNEL：10 s 后失败 | [确] 次数与超时 |
| R6 | 日志噪声 | 配置后 1 s 没有数据：传感器线程每秒打一行 `No data read for more than 1 second.`；als 线程同样 1 s 阈值（但文字写的是 10 seconds）。步进式测试（§4）里这些行会出现，属正常 | [确] |

**结论**：没有发现阻止原厂模块在配置 a 里加载、probe 的因素；不需要新桩、不需要改 DT。能否"工作"取决于模型实现 §2 的服务。

---

## 2. Vivian 侧服务与 AP 内核侧行为

### 2.1 角色与总体流程

```
AP 用户态 ──open/ioctl/mmap──▶ AP 内核驱动 ──LiteRPC（3 条命令）──▶ V: sensor_vivian_svr
                                    ▲                                      │ 建/登记 LiteQueue，按配置让事件流入
                                    └──── lq_read（轮询共享内存队列）◀──────┘ imu_raw_q / flick_data_q
AP 内核线程把每个元素按类型分发到各节点的 mmap 环；用户态轮询环头取数据
```

- LiteRPC 服务名 **`sensor_vivian_svr`**，**Vivian 是服务端，AP 是客户端**（copro_sensor 一个会话，copro_als 另一个会话，各有自己的 client_id）[确]〔契约〕。
- RPC 只做开通道 / 配采样率 / 关通道；**事件数据不经 RPC**，由 Vivian 侧写进 LiteQueue [确]〔契约〕。
- 没有 start / stop 命令：数据流由 CONFIG 的采样率控制（0 = 关）[确]。
- 模型要做的事：(1) V 侧名字表加 `sensor_vivian_svr`（V 地址是 [选]，建议 0x412；真机由 Vivian 名字服务动态分配，未知）；(2) 在该地址实现 §2.2–2.5；(3) 按 §2.6 建队列；(4) 按 §2.7 / §4 生产事件。

线上封装：rpmsg 负载 = LiteRPC 帧头 8 字节（`u8 seqno; u8 rsv[7]`）+ 下述消息；回复带回请求的 seqno（`device-spec.md` §11）〔契约〕。三条请求最长 0x60 字节，远小于 488 字节上限。

### 2.2 公共头（16 字节，请求与回复相同）〔契约〕

| 偏移 | 类型 | 请求 | 回复 |
|---|---|---|---|
| 0x00 | u32 | magic = 0x1234abcd | 同 |
| 0x04 | u32 | total_len（含头）| 回复的 total_len |
| 0x08 | u32 | 0x00100004（可看成 u16 4 + u16 0x10；服务端按一个 u32 比较）| 同 |
| 0x0c | u32 / i32 | 命令号 1 / 2 / 3 | 结果码：0 成功，负数失败 |

[确] AP 侧由 copro_common 统一填头：magic、total_len、0x00100004，并把 +0x10 起 8 字节清零；命令号由调用者写。
[确] 服务端：magic 或 +0x08 不对 → 不处理（见 §2.5 的回复规则）；回复头同样格式，+0x10 起 8 字节先清零。

**AP 内核对回复的检查很少** [确]：
- 三条命令都**不看回复头的 magic / total_len**，也**不看结果码**（+0x0c）。唯一决定成败的是 `literpc_send_timeout` 的返回值（0 = 收到了 seqno 匹配的回复）。
- OPEN_CHANNEL 另外读回复的 +0x10、+0x18、+0x1c（见下）。CONFIG、CLOSE_CHANNEL 的回复内容完全不读。
- 接收缓冲容量：OPEN 0x40，CONFIG 0x20，CLOSE 0x18。模型的回复不得超过这些长度（超过时 AP 的行为未核实）。

### 2.3 命令 1：OPEN_CHANNEL（请求 0x60 字节，回复 0x40 字节）〔契约〕

请求：

| 偏移 | 类型 | 含义 | copro_sensor 填的值 [确] | copro_als 填的值 [确] |
|---|---|---|---|---|
| 0x10 | u32 | elem_cnt | 128 | 128 |
| 0x14 | u32 | is_ap（非 0 即真）| 0 | 1 |
| 0x18 | char[32] | inst_name（NUL 填充）| `"sensor_vivian_svr"` | `"sensor_vivian_svr"` |
| 0x38 | char[32] | lq_name（NUL 填充）| `"sensor_vivian_svr"` | `"sensor_vivian_svr"` |
| 0x58 | u32 | e_sz | 0xc0 | 0x1380 |
| 0x5c | u8 | is_ddr | 0 | 1 |
| 0x5d | u8 | is_flick | 0 | 1 |
| 0x5e | u8[2] | 填充 0 | | |

服务端语义：
- [确] **决定通道种类的只有 is_flick**。请求里的 lq_name / inst_name **不决定**实际队列名；elem_cnt、e_sz 被传给下层库，但普通通道的队列参数是库里写死的（§2.6）。
- [确] 最多 32 个并存的客户端（"sensor user"）。
- [推] is_ap 表示"请求方在 AP 上"，对 is_flick 通道决定结果队列建在哪个 LiteQueue 实例里；is_ddr 的效果未知（§5 U6）。

回复：

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x04 | u32 | 0x40 |
| 0x0c | i32 | 0 成功；−1 没有空闲客户端槽，或取不到传感器管理器；−2 建通道失败 [确] |
| 0x10 | u32 | chl_id（通道号）|
| 0x14 | u32 | 0 |
| 0x18 | u32 / i32 | client_id（之后的 CONFIG / CLOSE 要带）|
| 0x1c | char[32] | 实际队列名：is_flick = 0 → **`"imu_raw_q"`**；is_flick = 1 → **`"flick_data_q"`**（`strncpy` 到 32 字节，其余为 0）[确] |
| 0x3c | u8[4] | 0 |

- [确] 失败时回复仍是 0x40 字节，结果码为负，队列名为空（全 0）。
- chl_id / client_id 的真实取值由 Vivian 内核的传感器核心驱动分配，**数值未知**（§5 U1）。AP 侧只要求：client_id 作为 i32 ≥ 0（copro_sensor 见到负数只打错误日志、不保存、继续往下走；copro_als 见到负数则 `open()` 失败）[确]。
- [选] 模型取值：client_id = 1 + 槽号（槽号 0–31，取最小空闲）；chl_id = 1（普通通道）/ 2（is_flick 通道）。

AP 对回复的处理 [确]：
1. 保存 chl_id、client_id（client_id 为负时的处理见上）。
2. 队列名首字节为 0 → 视为失败（copro_sensor 的 `open()` 返回 −EINVAL）。**这是 AP 发现"开通道失败"的唯一途径**（它不看结果码）。
3. 队列名必须在 32 字节内以 NUL 结尾（R1）。
4. 成功后 1–1.2 ms 就去按名字开队列——**模型必须在发出 OPEN 回复之前把队列登记进表**（§2.6）。

### 2.4 命令 2：CONFIG（请求 0x38 字节，回复 0x18 字节）〔契约〕

请求：

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x10 | u32 | chl_id（OPEN 回复里的值；服务端只打印、不用它查找 [确]）|
| 0x14 | u32 | 传感器类型 0–15（§2.7）；0xffffffff 且 rate = 0 → 关掉该客户端通道上的全部传感器 |
| 0x18 | u32 | client_id |
| 0x1c | u32 | 填充 0 |
| 0x20 | u64 | 采样率，**Hz × 1024** 定点数；0 = 关闭该类型 |
| 0x28 | u32[4] | 参数 p0–p3，含义随类型（下）|

回复：0x18 字节，+0x04 = 0x18，+0x0c 结果码：0 成功；−1 找不到 client_id，或该类型没有对应的传感器；−2 下发失败 [确]。"全部关闭"形式的结果码来自下层库的返回值，成功时为 0 [推]。

- 服务端按 **client_id** 找客户端 [确]。类型号没有范围检查（原厂对 > 15 的类型是越界访问）；[选] 模型对 > 15（且不是 0xffffffff）的类型回 −1。
- 采样率单位 [推，证据充分]：原厂两侧用到的常数 0xfa000、0xc8000、0x7d000、0x19000、0x43800 除以 1024 正好是 1000、800、500、100、270；传感器 MCU 固件是 nanohub 一类框架，惯例如此。
- 参数字（AP 内核怎么从 ioctl 结构搬过来见 §3.2）[确]：
  - 类型 11（ALS 原始）与经 `/dev/copro_als` 配的类型 13：p0 = ioctl 的 q0（原厂用户态填 0），p1 = again | atime << 16，p2 = astep（低 16 位；高 16 位保留）；p3 = 0。
  - 类型 12（flicker 原始）与经 `/dev/copro_als` 配的类型 14：p0 = fgain | ftime << 16；其余 0。
  - 其他类型：全 0。经 `/dev/copro_sensor` 等三个节点配类型 13–15 时参数也是全 0。
- 副作用 [确，Vivian 库]：配置类型 1 / 2 / 3 时服务端先把出厂标定（零偏 + 3×3 修正矩阵）写给传感器 MCU，所以 AP 收到的值是标定后的。模型不需要仿真。
- AP 侧发送时机 [确]：
  - 用户的配置 ioctl：每次一条 CONFIG，同步等回复（10000 ms）。
  - 最后一个客户端关闭：一条 `type = 0xffffffff, rate = 0, 参数全 0` 的 CONFIG。
  - 链路重建后的重配（§1.6）。

### 2.5 命令 3：CLOSE_CHANNEL（请求 0x20 字节，回复 0x18 字节）与其他情况〔契约〕

请求：

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x10 | u32 | chl_id |
| 0x14 | u32 | is_flick（关的是哪种通道）：copro_sensor 填 0，copro_als 填 1 [确] |
| 0x18 | u32 | client_id |
| 0x1c | u32 | 填充 0 |

回复：0x18 字节，结果码 0；找不到 client_id → −1 [确]。成功后该客户端槽释放，它启用的类型全部停掉。

其他：
- 未知命令号：回 0x18 字节、结果码 −1 [确]。
- magic 或 +0x08 不对：服务回调直接返回错误、没有填回复体 [确]；这时线上到底回什么取决于 Vivian 的 LiteRPC 服务端库，未核实。[选] 模型回 0x18 字节、结果码 −1，并在 transcript 里记一行异常。
- [选] 请求长度短于该命令的固定长度：同上处理。
- [确] 服务在 OPEN 时取唤醒锁、CLOSE 时释放——只影响 Vivian 自己的电源管理，模型不仿真。

**时序规则** 〔契约〕：
1. OPEN 成功后才有 client_id；CONFIG / CLOSE 带未知 client_id → −1。
2. 同一个 AP 可以有多个客户端（copro_sensor 与 copro_als 各一个；测试工具可再开）。
3. 普通通道的所有客户端读**同一个** `imu_raw_q`：任一客户端启用的类型，所有读者都看得到。[选] 模型里某类型"启用" = 至少一个客户端给了非 0 采样率；采样率取最后一次 CONFIG 的值。
4. CLOSE 不删除队列（真机上还有 Vivian 本地的读者）[推]；[选] 模型保留表项与缓冲区，之后的 OPEN 复用。
5. AP 不发 CLOSE 就消失（进程被杀不会——驱动的 release 会发；但链路断开会）：[选] 模型在链路周期结束时清空全部客户端与启用状态。

AP 侧一次完整会话在线上的顺序（规范化后三种配置应当一致）[确]：
`名字查询("sensor_vivian_svr\0") → OPEN → { CONFIG }* → CONFIG(0xffffffff, 0) → CLOSE`。
每条都等到回复才发下一条；内核里所有 RPC 由一把会话锁串行化。

### 2.6 LiteQueue：谁建、叫什么、多大 〔契约〕

| 项 | `imu_raw_q`（普通通道）| `flick_data_q`（is_flick 通道）|
|---|---|---|
| 谁创建 | Vivian 侧（传感器核心库）；AP 只按名字打开 [确] | Vivian 侧 [确 AP 只打开]；具体由哪一层创建未看清 [推] |
| 承载的类型 | 1–12、15（AP 内核只转发其中一部分，§2.9）| 13、14 |
| 事件（有效数据）大小 | 152 字节 | 4992 字节 |
| 表项 e_sz（= 槽位步长）| **0xc0（192）**：事件大小向上取整到 64；每个槽后 40 字节是填充。AP 内核用 `lq_getinfo` 核对必须等于 0xc0，否则 `open()` 失败（−EPROTO）[确] | 0x1380（4992，已是 64 的倍数）[推]；AP 不核对 |
| 表项 e_cnt | 128 [确，Vivian 库] | 128 [推] |
| 缓冲区大小 | round_up(192 × 128 + 0x40, 4096) = 0x7000 | round_up(4992 × 128 + 0x40, 4096) = 0x9d000 |
| 实例 / 位置 | **COPRO 表**；缓冲区是外部缓冲，位于传感器 MCU 的 SRAM：**V 物理地址 0x2040_0000**（即区域 9 `SENSOR_HUB_SRAM`，AP 经 BAR4+0x20_0000 的 inbound 窗口访问）[确，Vivian 库] | 未确定：请求带 is_ap = 1，[推] 建在 **AP 实例**（AP 分配的 16 MiB 缓冲区）里。AP 内核按名字查找时先 AP 表后 COPRO 表，两种放法对 AP 驱动的读取行为等价 |
| 队列格式 | 同所有 LiteQueue：`+0x00 u32 wr_idx`，`+0x40` 起 e_cnt 个槽；单生产者覆盖写、无满检查；读者各自持有读索引，打开时读索引 = 当时的 wr_idx（只读新数据）；可读数 = (wr_idx − rd) mod e_cnt（`p0-dep-literpc-litequeue.md` §7、§9）| 同左 |

说明：
- 同一块 SRAM 里紧接着（V:0x2040_7000）还有一个 Vivian 内部用的 `flick_raw_q`（152 × 128）[确，Vivian 库]；AP 从不打开它，模型可以不建。
- [选] 模型的做法：
  - `imu_raw_q`：第一次 OPEN（is_flick = 0）时，在 COPRO 表里登记 `{name = "imu_raw_q", e_sz = 0xc0, e_cnt = 128, addr = 0x2040_0000}`，缓冲区就是区域 9 的 RAM（先清零缓冲区、写 wr_idx，再写表项，名字最后写，同 `device-spec.md` §13.1 的顺序）。
  - `flick_data_q`：默认登记在 COPRO 表、缓冲区从区域 19 按页分配（与现有 createDataChannel 同一个分配器），`e_sz = 0x1380, e_cnt = 128`；另留一个属性把它改放到 AP 实例（复用现有 `ap-queue` 的 DMA 写入路径），用来覆盖 [推] 的真机放法。
  - 初始 wr_idx 沿用模型现有惯例（`device-spec.md` §13.1）；AP 从打开时的 wr_idx 开始读，初值本身不可观察。
- 一个槽的写入：先写 192（或 4992）字节内容（事件 152 字节 + 40 字节 0），内存屏障，再更新 wr_idx。

### 2.7 事件格式

本节字段布局的依据是 Vivian 自测客户端的打印代码与 AP 用户态各 reader 库的解析代码（`re/sensor-notes.md` §5）；AP 内核本轮复核过的只有：类型字段在 +0x08、类型 1 / 2 的 +0x30 序号、类型 6 的 +0x18 / +0x28 / +0x2a。整节属〔契约〕（用户态解析依赖它），AP 内核只透传。

**公共头** [确]：

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x00 | u32 | 自测工具当 "version" 打印；用途不明 |
| 0x04 | u32 | 未见使用 |
| 0x08 | i32 | 传感器类型 |
| 0x0c | u32 | 采样个数（只有类型 12 用）|
| 0x10 | u64 | 时间戳，ns，**Vivian 时钟域**（AP 用户态再经时间同步换算到 AP 时钟；换算不在本通路里）|
| 0x18 | … | 负载 |

**类型表**（"AP 去向"= 原厂 AP 内核把它放进哪个节点的环 [确]）：

| 类型 | 名字 | 队列 | AP 去向 | 负载布局 |
|---|---|---|---|---|
| 0 | （无）| — | 丢弃 | — |
| 1 | 头显加速度 | imu_raw_q | copro_sensor | A |
| 2 | 头显陀螺仪 | imu_raw_q | copro_sensor | A |
| 3 | 头显磁力计 | imu_raw_q | copro_sensor | A（无 +0x24）|
| 4、5 | 未使用 | — | 丢弃 | — |
| 6 | 手柄（"station"）IMU | imu_raw_q | copro_ctrl | B |
| 7 | tracker IMU | imu_raw_q | copro_tracker | C |
| 8 | tracker integrate | imu_raw_q | **丢弃** | D |
| 9 | tracker exposure | imu_raw_q | **丢弃** | E |
| 10 | 键盘 IMU | imu_raw_q | copro_sensor | B |
| 11 | ALS 原始光谱 | imu_raw_q | copro_sensor | F |
| 12 | flicker 原始采样 | imu_raw_q | copro_sensor | G |
| 13 | ALS 处理结果 | flick_data_q | copro_als | H |
| 14 | flicker 处理结果 | flick_data_q | copro_als | H |
| 15 | 键盘 exposure | imu_raw_q | **丢弃**（> 12）| E |

**A：类型 1 / 2 / 3** [确]

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x18 | f32[3] | x、y、z。AP reader 不换算、不换轴。单位 [推] m/s²、rad/s、µT |
| 0x24 | f32 | 仅类型 1 / 2：第 4 个值，[推] 温度 |
| 0x30 | u64 | 序号，逐个加 1（AP 内核对类型 1 / 2 做丢帧检查，§2.9）|

**B：类型 6 / 10**（紧凑、非对齐）[确]

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x18 | u8 | 类型 6：1 = 左，2 = 右；类型 10：设备号 |
| 0x19 | s16[3] | 陀螺仪原始值 |
| 0x1f | s16[3] | 加速度原始值 |
| 0x25 | s16 | 温度原始值 |
| 0x27 | u8 | 计数 |
| 0x28 | u8 | 帧序号（AP 内核对类型 6 按左右手分别做丢帧检查）|
| 0x29 | u8 | 标志（含义不明）|
| 0x2a | u64 | 第二时间戳（设备侧采样时间，V 时钟 ns）|
| 0x32 | u16 | 不明 |
| 0x34 | u16 | 不明 |

换算（用户态；手柄）[确]：陀螺仪 raw × 0.0010652645 × 2 rad/s，加速度 raw × 0.0047900393 × 2 m/s²，三轴符号 (−, +, −)；温度 raw / 132.48 + 25 ℃。键盘 IMU 不换算。

**C：类型 7** [确]

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x18 | u8 | tracker 号 |
| 0x1a | u8 | 帧序号 |
| 0x1c | u64 | 第二时间戳（非对齐）|
| 0x28 | s16[3] | 陀螺仪（系数同上，不翻符号）|
| 0x2e | s16[3] | 加速度 |
| 0x34 | u16[3] | 磁力计，(raw − 32768) / 10.24 |
| 0x3a | s16 | 温度 |

**D：类型 8** [确 位置；推 含义]：+0x18 u8 号；+0x28、+0x29、+0x2a 三个 u8。
**E：类型 9 / 15** [确 位置；推 含义]：+0x18、+0x19、+0x1a、+0x1b 四个 u8；+0x1c u64。

**F：类型 11** [确 位置]

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x18 | u16 | [推] 当前 again |
| 0x1a | u16 | [推] 当前 atime |
| 0x1c | u16 | [推] 当前 astep |
| 0x20 | f32 | 不明 |
| 0x28 | u64 | 不明 |
| 0x30 | u16[13] | 13 个光谱通道原始值 |
| 0x4c | u32 | 状态 |

**G：类型 12** [确]：+0x0c = 采样个数 n（≤ 12）；从 +0x18 起每 10 字节一个采样：`u16 raw; u16 gain; u16 ftime; u16 不明; u8 状态; u8 填充`。第 i 个采样的时间 = 事件时间戳 + i × 步长；步长两侧说法不同（AP 50 µs，Vivian 自测工具 500 µs），未定。

**H：类型 13 / 14**（4992 字节）[确 位置]

| 偏移 | 类型 | 类型 13 | 类型 14 |
|---|---|---|---|
| 0x18 | i32 | 色温 cct | 是否有闪烁 |
| 0x1c | i32 | 照度索引 | 频率 |
| 0x20 | f32 | 不明 | 调制指数 |
| 0x28 | u64 | — | 峰值时间戳 |
| 0x30 – 0x1363 | | AP 不读；[推] 原始采样缓存 | 同左 |
| 0x1364 | f32[3] | "axis" 三个值 | — |
| 0x1370 | u32 | flags | flags |

### 2.8 AP 内核侧：mmap 环形缓冲区

每个设备节点一个环；头 0xc0 字节，其后是槽数组。头的布局 [确]：

| 偏移 | 类型 | 含义 | 标记 |
|---|---|---|---|
| 0x00 | u64[2] | 内核内部（两个内核函数指针）| 〔附带〕用户不得解释 |
| 0x10 | u32 | elem_cnt（槽数）| 〔契约〕 |
| 0x14 | u32 | wr_cnt：累计写入次数，**开始写一个槽之前**原子加 1；32 位回绕 | 〔契约〕 |
| 0x18 | u64 | 写指针：下一个要写的槽的**内核虚拟地址**，**一个槽拷贝完成之后**才更新 | 〔契约〕只有 (+0x18 − +0x20) 这个差有意义 |
| 0x20 | u64 | 基址：slot[0] 的内核虚拟地址（= 头的内核地址 + 0xc0），创建后不变 | 〔契约〕同上 |
| 0x28 | u64 | 分配大小 = round_up(elem_cnt × elem_size + 0xc0, 4096) | 〔契约〕 |
| 0x30 | u64 | DMA / 物理地址 | 〔附带〕 |
| 0x38 | u64 | 内核内部（设备指针）| 〔附带〕 |
| 0x40 | u32 | elem_size | 〔契约〕 |
| 0x44 – 0xbf | | 0 [推：分配时清零，之后无人写] | |
| 0xc0 | | slot[0 … elem_cnt − 1]，每个 elem_size 字节 | 〔契约〕 |

写入规则 [确]：第 c 次写入（c = 加 1 之后的 wr_cnt，从 1 起）落在 slot[(c − 1) mod elem_cnt]；拷贝 elem_size 字节（传感器环 152，ALS 环 4992）；拷完把写指针设为 slot[c mod elem_cnt] 的地址。写者从不等待读者，环满即覆盖最旧的。新环：wr_cnt = 0，写指针 = 基址，槽内容全 0。

各环参数 [确]：

| 节点 | elem_size | elem_cnt | 分配 / 可映射大小 | 生命周期 |
|---|---|---|---|---|
| `/dev/copro_sensor` | 152 | 400 | 0xf000 | 每次 `open()` 新建一个并成为"当前环"；该节点任一 fd `release()` 时释放当前环 |
| `/dev/copro_ctrl` | 152 | 400 | 0xf000 | 同上 |
| `/dev/copro_tracker` | 152 | 400 | 0xf000 | 同上 |
| `/dev/copro_als` | 4992 | 50 | 0x3d000 | probe 时建，一直存在；**wr_cnt 与写指针跨 open 延续**，读者必须在 open 后先取快照 |

读者算法（原厂 reader 的做法 [确]，也是推荐做法）：自己保存"读位置"（初值 = 头里的基址；对 ALS 环初值 = 打开时的写指针）；循环比较读位置与 +0x18：不等就从 `映射起点 + 0xc0 + (读位置 − 基址)` 取一个槽，读位置前进一个槽、到末尾回绕。因为写指针在拷贝完成后才更新，这样不会读到写了一半的槽。wr_cnt 可用来发现被套圈（两次观察的差 > elem_cnt）。内核不提供通知：没有 poll，只能轮询。

同一节点多次打开（〔附带〕，原厂行为有缺陷，替代驱动不必照搬、测试不要依赖）[确]：每次 `open()` 都分配新环并替换"当前环"，旧环不释放、也不再有数据写入，但旧的映射仍指向它；任一 fd 关闭都会释放当前环。B8 的差分场景限定为**每个节点同时只有一个打开者**。

### 2.9 AP 内核侧：读队列并分发的线程

**copro_sensor**（一个线程服务三个节点）[确]：

- 运行条件（全部满足才读队列，否则睡眠等唤醒）：客户端计数 ≥ 1；**至少有一次成功的配置 ioctl**（类型属于 {1, 2, 3, 6, 7, 8, 9, 10, 11, 12}）；未挂起；未收到 A55 下线事件；队列已打开。
  后果：只配置过类型 13–15、或还没配置时，线程不读队列，事件留在 `imu_raw_q` 里（积压超过 128 个会被生产者覆盖）。
- 循环：每次 `lq_read` 一个元素（192 字节）；读到就处理，然后**立即**读下一个，直到队列空；队列空时睡 `sleep_us … sleep_us + 200` µs（`sleep_us` 默认 1000，可由 ioctl 改，§3.2）。
- 分发：取元素 +0x08 的类型——
  - {1, 2, 3, 10, 11, 12} → `/dev/copro_sensor` 的当前环；6 → `/dev/copro_ctrl`；7 → `/dev/copro_tracker`。只拷元素的前 152 字节。目标节点没有环（没人打开）→ 静默跳过。
  - 其余（0、4、5、8、9、≥ 13）→ 丢弃，限速打印一行 `Unkown EVENT Type`。
  - **与配置无关**：只要线程在跑，队列里出现的类型就按上表分发，不管是哪个 fd、哪个节点配的。
- 丢帧检查（只打日志和计数，不影响数据）〔附带〕：
  - 类型 1、2：+0x30 的序号与上一个之差（32 位有符号）≥ 2 → `acc/gyro lost frame`；上一个序号为 0 时不查；`open("/dev/copro_sensor")` 时清零。
  - 类型 6：按 +0x18（1 / 2）分左右手，+0x28 帧序号与上一个之差（模 256）不是 0 或 1 → `Ctrl%d lost frame`（不限速）；`open("/dev/copro_ctrl")` 时上一个帧序号清为 0。
- 统计（〔附带〕）：限速打印各类型的事件速率；运行条件满足但超过 1 s 没读到数据 → 每秒一行错误日志。

**copro_als** [确]：

- 运行条件：至少有一次成功的配置 ioctl（类型 13 或 14）；未挂起；协处理器未下线。
- 循环：每次 `lq_read` 一个元素（4992 字节）；类型 13 / 14 → 整个 4992 字节放进环；其他类型 → 丢弃并限速打印。**每处理完一个元素（或没读到）都固定睡 6000–6200 µs**，没有"读到空为止"的内层循环。
  后果：吞吐上限约 160 个元素 / 秒；生产速率更高时积压会增长，超过 128 个即被覆盖。原厂配的 270 Hz 在这个实现下看起来会持续丢数据——是原厂行为，不是要复现的契约（§5 U9）。
- 超过 1 s 没数据：错误日志（文字写 "10 seconds"）。

---

## 3. 用户可见的 AP ABI（替代驱动必须复现）

### 3.1 总表

| 对象 | 操作 | 语义 | 返回 / 错误 | 标记 |
|---|---|---|---|---|
| `/dev/copro_sensor`、`/dev/copro_ctrl`、`/dev/copro_tracker` | 存在性 | misc 字符设备，驱动 probe 起就存在 | | [确]〔契约〕 |
| 同上 | `open` | 给该节点建新环；全局客户端计数 0 → 1 时建会话（名字查询 + OPEN_CHANNEL + 开队列）。三个节点合计最多 5 个同时打开的 fd | 0；第 6 个 → `EBUSY`；连不上服务 → `EPERM`（−1）；RPC 失败或回复无队列名 → `EINVAL`；队列打不开 → `EINVAL`；队列元素大小不是 0xc0 → `EPROTO`；环分配失败 → `ENOMEM`；等锁被信号打断 → `EINTR` | [确]；错误码的具体数值属〔附带〕，但"失败即 open 失败、不留会话"属〔契约〕 |
| 同上 | `ioctl 0x40016d08` | 配置一个传感器类型（§3.2）。**三个节点接受任意类型**，不按节点限制 | 0（RPC 有回复即成功，**不看服务端结果码**）；RPC 超时 / 发送失败 → `EPERM`（−1）；没有会话 → `EINVAL`；用户指针坏 → `EFAULT` | [确]〔契约〕 |
| 同上 | `ioctl 0x40016d01` | 参数是指向 u32 的指针：设置内核线程队列空时的睡眠间隔（µs）。全局一个值，三个节点改的是同一个；不做范围检查 | 0；`EFAULT` | [确]〔契约〕（数值效果只影响延迟）|
| 同上 | 其他 ioctl | | `EINVAL` | [确] |
| 同上 | `mmap` | 映射该节点的当前环（头 + 槽，§2.8）。长度须页对齐、1 … 0xf000；`偏移 + 长度 ≤ 0xf000`；`PROT_WRITE` 只允许与 `MAP_SHARED` 同用（私有可写映射被拒）。原厂 reader 固定用 `mmap(0xf000, 偏移 0)`。页属性为 noncached（R2）| 0；参数不合规 → `EINVAL`；`remap` 失败 → `EFAULT` | [确]〔契约〕（noncached 属〔附带〕）|
| 同上 | `close` | 计数减 1；回到 0 时：CONFIG(0xffffffff, 0) → 关队列 → CLOSE_CHANNEL → 断开会话。然后释放该节点的当前环 | 0 | [确]〔契约〕 |
| 同上 | `read` / `write` / `poll` | 不支持（没有这些文件操作）| `read`/`write` → `EINVAL`；`poll` 按内核默认恒就绪 | [确] |
| `/dev/copro_als` | 存在性 | misc 字符设备，probe 起就存在 | | [确]〔契约〕 |
| 同上 | `open` | **单打开者**。连接 + OPEN_CHANNEL(is_flick) + 开 `flick_data_q` + 起线程 | 0；已被打开 → `EBUSY`；连不上服务 → `EINVAL`；RPC 失败 → `EIO`（−5）；回复无队列名 / client_id 为负 → `EINVAL`；队列打不开 → `EACCES`（−13）| [确] |
| 同上 | `ioctl 0x80016d02` | 取环参数：向用户写 12 字节 `{u32 map_size = 0x3d000; u32 elem_cnt = 50; u32 elem_size = 4992}` | 0；`EFAULT` | [确]〔契约〕 |
| 同上 | `ioctl 0x40016d08` | 同一个 32 字节配置结构；**type 只能是 13 或 14** | 0；其他类型 → `EINVAL`；没有会话 → `EINVAL`；RPC 失败 → 负的发送错误码（如超时 `ETIMEDOUT`）；`EFAULT` | [确]〔契约〕 |
| 同上 | 其他 ioctl（含 0x40016d01）| 不支持 | `EINVAL` | [确] |
| 同上 | `mmap` | 映射 ALS 环；规则同上，上限 0x3d000 | 同上 | [确]〔契约〕 |
| 同上 | `close` | 停线程 → CONFIG(0xffffffff, 0) → 关队列 → CLOSE_CHANNEL(is_flick = 1) → 断开；环保留 | 0 | [确]〔契约〕 |
| sysfs / debugfs / procfs | — | 驱动没有自定义属性 | | [确] |

说明：ioctl 号是按数值直接比较的常数（0x40016d08 = 方向"写"、大小字段 1、类型 `'m'`、序号 8；大小字段与实际结构大小不符，照抄数值即可）。

### 3.2 配置结构（`ioctl 0x40016d08` 的参数，32 字节）〔契约〕

```c
struct copro_sensor_cfg {
    uint32_t type;      /* 0x00  传感器类型（§2.7）*/
    uint32_t pad;       /* 0x04 */
    uint64_t rate;      /* 0x08  Hz × 1024；0 = 关闭该类型。原样放进 CONFIG 的 +0x20 */
    uint32_t q[4];      /* 0x10  q0；q1 = again | atime << 16；q2 = astep；q3 = fgain | ftime << 16 */
};
```

内核怎么把 q 搬进 CONFIG 的参数 p0–p3 [确]：

| 节点 | type | p0 | p1 | p2 | p3 |
|---|---|---|---|---|---|
| sensor / ctrl / tracker | 11 | q0 | q1 | q2 | 0 |
| 同上 | 12 | q3 | 0 | 0 | 0 |
| 同上 | 其他（含 13–15）| 0 | 0 | 0 | 0 |
| als | 13 | q0 | q1 | q2 | 0 |
| als | 14 | q3 | 0 | 0 | 0 |

配置成功后内核的附带动作 [确]：传感器三节点——类型属于 {1, 2, 3, 6, 7, 8, 9, 10, 11, 12} 时标记"已配置"并唤醒线程（这就是线程开始读队列的开关），同时记下这条配置供链路重建后重发（按类型归到三个节点之一：1–3、10–12 → sensor，6 → ctrl，7–9 → tracker；每节点只留最后一条）。als——标记"已配置"并唤醒线程。rate = 0 的配置同样算"成功的配置"。

原厂用户态实际下发的配置（供设定测试参数；[确] 出自 AP 用户态库）：加速度、陀螺仪 1000 Hz（rate = 0xfa000）；磁力计 100 Hz；手柄 IMU 1000 Hz；键盘 IMU 500 Hz；ALS 原始 / flicker 原始 270 Hz（again = 512、astep = 35970、fgain = 512、ftime = 500）。

### 3.3 mmap 布局

见 §2.8 的头表与各环参数。替代驱动的建议（[选]）：+0x00、+0x08、+0x30、+0x38 填 0（不向用户态泄露内核指针）；+0x18 / +0x20 可以填任意一对满足"差 = 下一个写入槽的字节偏移"的值（例如基址填 0xc0、写指针填 0xc0 + 偏移）。差分比较时对环头做规范化：比较 +0x10、+0x14、(+0x18 − +0x20)、+0x28、+0x40 和全部槽内容，忽略 +0x00–0x0f、+0x30–0x3f。

---

## 4. 确定性合成数据与测试场景（建议）

目标：同一个场景脚本在三种配置上跑，用户态从环里读到的字节（规范化环头之后）逐字节相同。所以**事件内容和时间戳都必须只是"样本序号"的函数**，不能依赖虚拟时间；事件的投放要由场景显式触发，而不是自由运行的定时器（不同内核的轮询相位不同，自由运行必然导致丢失位置不同）。

### 4.1 模型的生产方式 [选]

- **步进模式（默认，用于差分）**：CONFIG 只改"启用 / 采样率 / 参数"状态，不自动产生事件。事件由钩子命令产生（入口同 `device-spec.md` §16：`sim_ctl_svr`、场景文件、QMP）：

  | 命令 | 效果 | 回复 |
  |---|---|---|
  | `sensor-emit <类型列表> <轮数>` | 每轮按列表顺序各产生 1 个事件，写进对应队列（类型 13 / 14 → `flick_data_q`，其余 → `imu_raw_q`）。列表里的类型必须都处于启用状态；每个队列单次调用最多 64 个事件 | `ok <事件总数>` / `not-enabled <类型>` / `no-queue` / `too-many` |
  | `sensor-burst <类型> <个数>` | 同上但只一个类型、个数上限放宽到 1024，专用于套圈场景 | 同上 |
  | `sensor-fault <名字> [值]` | 注入故障（§4.4）；一次性，下一条匹配的请求用掉 | `ok` |
  | `sensor-state` | 文本转储：客户端、各类型的启用 / 采样率 / 样本序号 | 文本 |

  一条钩子命令里的全部事件在模型里一次写完（客体在此期间不运行），所以"读者落后多少"是确定的。
- **定时模式（可选，`sensor-run=timer`）**：按虚拟时间以配置的采样率生产，事件属背景类；只做不变量检查（序号单调、无半写槽），不做逐字节比较。
- 反压约定：队列 128 槽，读者看到的可读数是 (wr − rd) mod 128——**一次投放 128 个会被看成 0 个**。步进场景每次每队列投放 ≤ 64 个，投放后测试程序等到对应环的 wr_cnt 增加了预期个数再继续（传感器线程每约 1 ms 清空一次；ALS 线程每约 6 ms 取 1 个，64 个约需 0.4 s 客体时间）。

### 4.2 样本序号、时间戳、公共字段 [选]

- 每个类型一个样本序号 n（u64，从 0 起，每产生一个事件加 1）和一个时间戳累加器 ts。
- 复位时机：该类型所属队列的客户端数 0 → 1（即一次新的 OPEN 会话开始）时，n = 0、ts = TS0；设备复位 / 链路周期同样复位。会话内改采样率、关了再开都**不**复位。
- TS0 = 1 000 000 000 000 ns。每产生一个类型 t 的事件：先用当前 ts 填事件，然后 `ts += P`，`P = floor(1 024 000 000 000 / rate)`（rate 是该类型当前的 Hz × 1024 值；例：1000 Hz → 1 000 000，270 Hz → 3 703 703）。这样采样率的变化能从相邻事件的时间戳差里看出来。
- 公共头：+0x00 = 1，+0x04 = 0，+0x08 = 类型，+0x0c = 0（类型 12 例外），+0x10 = ts。
- 下文没写到的字节一律为 0（含 152 之后的 40 字节槽填充）。
- f32 均为下式的精确值（都能被 binary32 精确表示）；`%` 是非负取模，`/` 向下取整；s16 / u16 / u8 截断到各自宽度。

### 4.3 各类型的公式 [选]

| 类型 | 字段 = 公式 |
|---|---|
| 1 | +0x18 f32 x = (n % 64 − 32) × 0.25；y = 9.75；z = −0.5 × (n % 8)；+0x24 f32 = 25 + 0.125 × (n % 16)；+0x30 u64 = n + 1 |
| 2 | x = (n % 128 − 64) × 0.015625；y = ((3n) % 128 − 64) × 0.0078125；z = 0.5；+0x24 = 25 + 0.125 × (n % 16)；+0x30 = n + 1 |
| 3 | x = 20 + 0.5 × (n % 32)；y = −10 − 0.25 × (n % 16)；z = 40；+0x30 = n + 1 |
| 6 | 左右手交替：+0x18 = 1 + n % 2；k = n / 2。+0x19 s16[3] = ((3k) % 2001 − 1000, −(k % 501), 250)；+0x1f s16[3] = (k % 257 − 128, 2048, −((5k) % 1001))；+0x25 s16 = k % 64；+0x27 = k & 0xff；+0x28 = (k + 1) & 0xff；+0x29 = 0；+0x2a u64 = ts − 500 000；+0x32 = +0x34 = 0 |
| 10 | +0x18 = 1；其余同类型 6 但 k = n，且陀螺仪 = ((7k) % 2001 − 1000, k % 301, −125)，加速度 = (−(k % 129), (k % 65) − 32, 2048) |
| 7 | +0x18 = 1；+0x1a = (n + 1) & 0xff；+0x1c u64 = ts − 500 000；+0x28 s16[3] = ((3n) % 2001 − 1000, −(n % 501), 250)；+0x2e s16[3] = (n % 257 − 128, 2048, −((5n) % 1001))；+0x34 u16[3] = (32768 + n % 512, 32768 − n % 256, 33000)；+0x3a s16 = n % 64 |
| 8 | +0x18 = 1；+0x28 = n & 0xff；+0x29 = (n >> 8) & 0xff；+0x2a = 0 |
| 9、15 | +0x18 = 1；+0x19 = n & 0xff；+0x1a = (n >> 8) & 0xff；+0x1b = 0；+0x1c u64 = ts |
| 11 | +0x18 u16 = p1 & 0xffff；+0x1a u16 = p1 >> 16；+0x1c u16 = p2 & 0xffff（p1、p2 取最近一次对类型 11 的 CONFIG）；+0x20 f32 = 0；+0x28 u64 = 0；+0x30 u16[i]（i = 0…12）= (1000 × (i + 1) + n) & 0xffff；+0x4c u32 = 0 |
| 12 | +0x0c = 10；采样 j（j = 0…9）位于 +0x18 + 10j：s = 10n + j；u16 raw = 2048 + (37s) % 1024；u16 gain = p0 & 0xffff；u16 ftime = p0 >> 16（p0 取最近一次对类型 12 的 CONFIG）；u16 = 0；u8 状态 = 0；u8 = 0 |
| 13 | +0x18 i32 = 2700 + n % 3800；+0x1c i32 = n % 1000；+0x20 f32 = 0；+0x28 u64 = 0；偏移 o ∈ [0x30, 0x1364) 的字节 = (7o + n) & 0xff；+0x1364 f32[3] = (0.25, 0.5, 0.75)；+0x1370 u32 = 0 |
| 14 | +0x18 i32 = n % 2；+0x1c i32 = 100 + 20 × (n % 2)；+0x20 f32 = 0.125 × (n % 8)；+0x28 u64 = ts − 1 000 000；偏移 o ∈ [0x30, 0x1364) 的字节 = (11o + n) & 0xff；+0x1370 u32 = 0 |

设计上的考虑：类型 1 / 2 的序号从 1 起、逐个加 1，类型 6 每只手的帧序号从 1 起逐个加 1——原厂内核的丢帧检查在步进场景里不会报错（套圈场景里会报，属预期）。类型 13 / 14 的大段填充让"4992 字节是否完整拷进环"可检验。

### 4.4 测试场景清单 [选]

每个场景都限定"每个节点同时一个打开者"，全部在 icount 下跑；除注明外三种配置的用户态结果应逐字节相同，设备级 transcript 规范化后的 RPC 序列应相同。

**基本生命周期**
1. `open-close`：打开 `/dev/copro_sensor` 再关闭，不配置。期望线上：名字查询、OPEN、CONFIG(0xffffffff, 0)、CLOSE；环头：elem_cnt 400、elem_size 152、wr_cnt 0、写指针差 0、分配大小 0xf000。
2. `single-type`：打开、mmap、配类型 1 @ 1000 Hz、`sensor-emit 1 50`、读 50 个槽逐字节核对、配 rate = 0、关闭。
3. `three-nodes`：依次打开三个节点（只应有一次 OPEN）；配 1、2、3、6、7、10；`sensor-emit 1,2,3,6,7,10 30`；核对三个环各自收到的类型与顺序（sensor 环里 1、2、3、10 交错的顺序 = 投放顺序）。按相反顺序关闭，只有最后一次关闭发 CONFIG(全关) + CLOSE。
4. `als`：打开 `/dev/copro_als`、`ioctl 0x80016d02` 核对三个数、mmap 0x3d000、配类型 13 @ 10 Hz 与 14 @ 10 Hz（带参数）、`sensor-emit 13,14 10`、核对 4992 字节内容与 CONFIG 里的 p0–p2。
5. `sensor+als`：两个驱动同时各有一个客户端（两个 client_id）；互不影响；关闭顺序两种都测。

**配置语义**
6. `rate-change`：类型 2 先 1000 Hz 投 10 个，再改 500 Hz 投 10 个：时间戳步长由 1 000 000 变为 2 000 000（按 §4.2 公式核对）；样本序号连续。
7. `disable-enable`：配 rate = 0 后 `sensor-emit` 该类型应回 `not-enabled`；重新启用后序号接着走。
8. `als-params` / `flicker-params`：类型 11 带 again / atime / astep、类型 12 带 fgain / ftime；核对 CONFIG 请求里的 p0–p3（transcript）和事件里的回显字段。
9. `cross-node-config`：经 `/dev/copro_ctrl` 的 fd 配类型 1——应被接受，事件进 `/dev/copro_sensor` 的环（若该节点已打开）。
10. `unrouted-types`：配并投放类型 8、9、15（以及经三节点配 13）：CONFIG 照发，事件不进任何环（wr_cnt 不变）。
11. `gate`：打开后不配置就直接 `sensor-emit 1 1`——应回 `not-enabled`；然后只配类型 15（不在"开闸"集合里）并投放 10 个，再配类型 1 并投放 1 个：原厂行为是线程此时才开闸，把积压的 10 个类型 15 丢弃、类型 1 进环。替代驱动结果应相同（环里只有类型 1 的那一个）。
12. `sleep-ioctl`：`0x40016d01` 设 5000、再设回 1000；只核对返回值与功能不受影响（延迟不比较）。

**溢出 / 反压**
13. `ring-wrap`：不读环，分 9 批 × 50 个投放类型 1（每批等 wr_cnt 到位）：最终 wr_cnt = 450，写指针差 = 50 × 152，slot[i] 里是样本 400 + i（i < 50）或样本 i（i ≥ 50）。
14. `queue-lap`：读者清空后 `sensor-burst 1 200`：AP 只应收到这次投放里的第 128…199 个（从 0 数）共 72 个，原厂内核打一行 `lost frame`。再 `sensor-burst 1 128`：一个都收不到（可读数被看成 0），之后 `sensor-emit 1 1` 收到 1 个。
15. `als-slow-reader`：`sensor-emit 13 64`，核对 64 个全部到达且顺序正确（耗时约 0.4 s 客体时间）；`sensor-burst 13 200` 的套圈结果按同样的模 128 规则核对。
16. `timer-stress`（仅不变量）：定时模式下 1000 Hz × 3 个类型跑 2 s，核对每个环里各类型序号严格递增、每个槽自洽。

**错误路径**
17. `no-service`：模型名字表去掉 `sensor_vivian_svr`（名字服务回 0xffffffff）：`open()` 在约 30 ms 内失败；之后恢复名字再开应成功。
18. `open-fail`：`sensor-fault open-result -1`（回复结果码 −1、无队列名）→ `open()` 失败，随后线上不应再有 CONFIG / CLOSE 以外的残留会话；`sensor-fault open-result -2` 同。
19. `open-result-ignored`：`sensor-fault open-result-only -1`（结果码 −1 但队列名和 id 照常给）→ 原厂 `open()` **成功**（它不看结果码）。替代驱动若选择更严格（看结果码），这是一条有依据的允许差异，须写进允许清单。
20. `config-result-ignored`：`sensor-fault config-result -1` → ioctl 仍返回 0。同上，属可讨论的差异点。
21. `rpc-timeout`：`sensor-fault drop-reply config`（不回 CONFIG）→ ioctl 在 10 s（客体时间）后失败；`drop-reply open` → `open()` 10 s 后失败。
22. `bad-esz`：`sensor-fault imu-esz 152`（表项 e_sz 登记成 152）→ `open()` 失败（原厂 `EPROTO`），且线上能看到随后的 CLOSE。
23. `name-not-terminated`：`sensor-fault open-name-raw`（32 字节无 NUL）——**原厂内核会 panic**，只在自写驱动上跑，期望干净的错误返回。
24. `limits`：第 6 个 fd → `EBUSY`；`/dev/copro_als` 第二次打开 → `EBUSY`；als 配类型 1 → `EINVAL`；未知 ioctl → `EINVAL`；坏指针 → `EFAULT`。
25. `mmap-args`：长度 0xf000 / 0x1000 成功；0x10000（超过分配）、偏移 + 长度越界、`PROT_WRITE | MAP_PRIVATE` → `EINVAL`；ALS 0x3d000 成功、0x3e000 失败。
26. `link-cycle`（可选）：配置后做 link-down / remove / link-up / rescan：下线期间配置 ioctl 失败；上线约 100 ms 后原厂自动重连并重发每节点最后一条配置。替代驱动是否复现"自动重配"由驱动计划决定，本文把它标为〔附带〕。

建议模型为传感器服务记的 transcript 行：`E sns open …`、`E sns config …`、`E sns close …`（带解码后的全部字段与回复的 chl_id / client_id / 结果码）、`E sns emit type= n= q= slot=`（步进模式，可比较）、定时模式的事件记为背景类。

---

## 5. 未知项与待确认

| # | 问题 | 现状 | 对 B8 的影响 |
|---|---|---|---|
| U1 | chl_id / client_id 的真实取值范围 | 由 Vivian 内核驱动分配，未知；AP 只要求 client_id ≥ 0 [确] | 模型自选（§2.3）；不影响互操作 |
| U2 | 采样率单位 | Hz × 1024 [推，证据充分]，无真机验证 | 只影响合成数据的时间戳步长 |
| U3 | 服务端对坏 magic / 坏长度请求在线上回什么 | 回调返回错误且不填回复体 [确]；库层行为未看 | 模型自选（§2.5）；AP 原厂驱动不会发坏请求 |
| U4 | `flick_data_q` 建在哪个实例、由哪一层创建、e_cnt | [推] AP 实例、4992 × 128 | 模型两种放法都支持（§2.6）；AP 驱动行为等价 |
| U5 | 事件 +0x00 "version" 的真实值；类型 6 / 10 的标志与两个 u16；类型 8 / 9 / 15、类型 11 的 +0x20 / +0x28、类型 13 的 "axis" 的含义 | 位置 [确]，含义未知 | 合成数据自选；AP 内核只透传 |
| U6 | is_ap / is_ddr 在 Vivian 侧的效果 | 未知（Vivian 内核内建驱动）| 模型只记录不解释 |
| U7 | 头显 IMU 的单位与轴向、+0x24 是否温度；flicker 采样步长（50 µs 还是 500 µs）；光谱通道与滤光片的对应 | 未定 | 不影响 B8（内核不解释数据）|
| U8 | 真机上 CLOSE 后队列是否仍在表里；AP 异常消失后服务端如何回收客户端 | 未知 | 模型自选（§2.5 规则 4、5）|
| U9 | copro_als 每 6 ms 只取 1 个元素，而原厂配 270 Hz | 代码路径 [确]；真机上是否真的持续丢数据未验证（也可能类型 13 / 14 的实际产出率远低于配置值）| 测试把 ALS 速率 / 批量控制在不丢的范围内 |
| U10 | QEMU TCG 对"设备内存"映射的非对齐访问是否报对齐异常 | [推] 会 | 测试程序一律用对齐访问（R2），两种情况下都正确 |
| U11 | `-smp` < 4 时 als 线程空 CPU 掩码的回退 | [推] 能运行 | P0 实验确认；失败时 copro_als 降级为"不在 B8 差分范围" |
| U12 | AP 收到超过接收缓冲容量的回复时的行为 | 未核实 | 模型严格按 0x40 / 0x18 / 0x18 回复 |
| U13 | 三个原厂模块在配置 a 里实际加载、probe、跑通一次会话 | 未做（本文只做了静态核对）| B8 的第一步实验 |
| U14 | 全部协议结论没有真机抓包验证 | — | 与此前各阶段相同 |

---

## 6. 与 `re/sensor-notes.md` 不一致或需补充之处（以本轮对 AP 内核模块的复核为准）

| # | 笔记的说法 | 二进制 | 结论 |
|---|---|---|---|
| 1 | copro_als "ioctl 和 mmap 同上" | als 的 ioctl 是 `0x80016d02`（取环参数）和 `0x40016d08`（只收类型 13 / 14）；**没有** `0x40016d01` | 以二进制为准（§3.1）|
| 2 | als "10 秒收不到数据会报错" | 阈值常数是 1 s（日志文字写 10 seconds）| 以二进制为准（§2.9）|
| 3 | "类型 13 的参数内核不转发" | 仅对 copro_sensor 三节点成立；经 `/dev/copro_als` 配类型 13 / 14 时参数照 11 / 12 的规则转发 | 两者都对，范围不同（§3.2）|
| 4 | 未提 AP 在 OPEN 请求里填的名字 | inst_name 与 lq_name 都填 `"sensor_vivian_svr"`（两个驱动相同）| 补充（§2.3）|
| 5 | 未提 AP 是否检查结果码 | 三条命令的结果码 AP 都不看；OPEN 的失败靠"队列名为空"发现 | 补充（§2.2、§2.3）|
| 6 | "13–15 的 CONFIG 也会发出去，只是内核不记状态" | 正确；补充后果：只配这些类型时读线程不会开始读队列 | 补充（§2.9）|
| 7 | 环头 +0x00 "内核内部"、读者"不看 wr_cnt" | 正确；补充：copro_sensor 的环在 `open()` 时新建，als 的环在 probe 时建且计数跨 open 延续 | 补充（§2.8）|
| 8 | CLOSE 的 +0x14 "低 8 位 = is_flick" | AP 两个驱动分别写 u32 0 / 1；服务端按 u32 读出后当布尔用 | 无实质差异 |
| 9 | 未提 als 线程的读取节奏 | 每个元素后固定睡 6 ms，无内层清空循环 | 补充（§2.9、U9）|
| 10 | 未提 copro_sensor 的运行门控与多打开者行为 | 见 §2.8、§2.9 | 补充 |

其余内容（公共头、三条命令的字段偏移、服务端错误码、队列名、`imu_raw_q` 的 152 / 192 / 128、采样率常数、类型路由掩码、事件布局）与笔记一致。
