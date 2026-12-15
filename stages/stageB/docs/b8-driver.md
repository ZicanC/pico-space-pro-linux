# B8 传感器通路的洁净室驱动（psl_copro_sensor / psl_copro_als）

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

范围：阶段 B8 的**实现侧**交付物。按 `docs/b8-sensor-spec.md`（唯一的行为规格）写出替代原厂 `copro_common` + `copro_sensor` + `copro_als` 的主线风格驱动，并给 B4 `psl_literpc`、B5 `psl_litequeue` 加上它需要的内核态接口。
标记：【确认】= 有运行日志或构建日志（路径在同一行）；【推断】= 判断 / 设计选择。路径相对 `S = WORK/stageb-qemu`。

---

## 0. 结论

| 项 | 结果 | 证据 |
|---|---|---|
| 三个目标构建（主线 base / debug：`W=1 C=1`、`WERROR=1`、`KMI_STRICT=1`；原厂 GKI：`check_ko` 0 FAIL；CRC 自检 10/10） | PASS；源码不变重编，15 个 .ko 逐字节相同 | `logs/b8-drivers-mainline.log`、`logs/b8-drivers-mainline-debug.log`、`logs/b8-drivers-stock.log`、`logs/b8-drivers-rebuild.log` |
| checkpatch `--strict` + kernel-doc `-Werror` | 新文件 0 error / 0 warning / 0 check；`psl_literpc.c`、`psl_litequeue.c` 的计数与改动前相同（1 warning + 10 checks、5 checks，都是原有的） | `logs/b8-drv-checkpatch.log` |
| 全部测试结果汇总（最终构建） | | `logs/b8-drv-tests.log` |
| 加载 / probe / 设备节点（b、c） | PASS：11 个模块全部加载，两个平台设备绑定，4 个 misc 节点在 probe 后即存在，open / close 干净，不遗留 LiteRPC 端点 | `logs/b8-b-sensor-load.log`、`logs/b8-c-sensor-load.log`、`out/b8/{b,c}/sensor-load/` |
| ABI 一致性测试 `sensor-abi`（模型作者的测试程序，31 例）b、c | PASS：31/31 ok（3 例按测试自身的门控 SKIP）；b 与 c 的 TAP 输出逐字节相同 | `logs/b8-b-sensor-abi.log`、`logs/b8-c-sensor-abi.log`、`out/b8/{b,c}/sensor-abi/sensor-tap.txt` |
| 同上，b、c，加 `--traps,--multi-open,--strict-errno` | PASS：31/31（含 s23 无结尾队列名 = 干净的错误返回、s24m 第 6 个 fd `EBUSY`、全部 errno 精确相符）；b 与 c 的 TAP 逐字节相同 | `logs/b8-b-full-sensor-abi.log`、`logs/b8-c-full-sensor-abi.log`、`out/b8/b/sensor-abi-full/`、`out/b8/c-full/sensor-abi/` |
| 确定性（`sensor-abi` 各跑两次） | b、c 的原始 transcript（6805 行）与 TAP 两次逐字节相同 | `out/b8/{b,c}/sensor-abi/rerun/` |
| 生命周期 `sensor-cycle`（b、c）：带配置的节点跨 PCI remove / rescan、模块占用、卸载 / 重载两轮 | PASS：21/21（两种配置） | `logs/b8-b-sensor-cycle.log`、`logs/b8-c-sensor-cycle.log` |
| 冒烟测试 `sensor-smoke`（b、c；模型冻结为 `qemu/MODEL_VERSION` build_id b8、二进制 `3810083a…` 之后） | PASS：41/41（两种配置） | `logs/b8-b-sensor-smoke.log`、`logs/b8-c-sensor-smoke.log` |
| **与原厂栈（a）的差分**，同一个 QEMU 二进制、同一个 payload | `sensor-smoke`：a / b / c 都 41/41；设备级 transcript `tdiff --semantic` a-b、a-c **IDENTICAL**（12 个流全部相同，只用到 P3 原有的 4 条允许项），b-c strict IDENTICAL。`sensor-abi`（31 例，含错误路径）：a 的 TAP 输出与 b、c **逐字节相同**；transcript a-b、a-c semantic **IDENTICAL**，b-c strict IDENTICAL。a-b / a-c 的 strict 只差 P3 已知的 D6（LiteQueue AP 实例命令在握手前 / 后），与传感器无关 | `logs/b8-drv-cmp-a-smoke.log`、`logs/b8-drv-cmp-a-abi.log`；a 的运行：`logs/b8-sensor-demo-a.log`（模型作者）、`logs/b8-drv-a-sensor-abi.log`（本阶段用 `run-stock.sh --icount --sensor` 跑的黑盒运行，`out/b8/a/sensor-abi/`） |
| 调试内核（b：KASAN / KFENCE / lockdep / kmemleak / DMA-API / UBSAN） | 见 §6.1 | `logs/b8-b-sensor-abi-debug.log`、`logs/b8-b-sensor-cycle-debug.log` |
| 现有行为不变（默认模块表，不加载传感器模块） | 见 §6 | `logs/b8-regress-*.log`、`logs/b8-drv-regress.log` |

没有做 / 没有验证的内容见 §8。

---

## 1. 模块划分

| 模块 | 源文件 | 内容 | 替代的原厂模块 |
|---|---|---|---|
| `psl_copro_sensor.ko` | `drivers/psl_copro_sensor/psl_sns_core.c` | 环（ring）、会话（session）、链路事件（link）三组辅助函数，`EXPORT_SYMBOL_GPL` 给 ALS 模块 | `copro_common`（纯库） |
| | `drivers/psl_copro_sensor/psl_sns_hub.c` | 平台驱动 + `/dev/copro_sensor`、`/dev/copro_ctrl`、`/dev/copro_tracker` + 读线程 | `copro_sensor` |
| `psl_copro_als.ko` | `drivers/psl_copro_als/psl_copro_als.c` | 平台驱动 + `/dev/copro_als` + 打开期间的读线程 | `copro_als` |
| 公共头 | `drivers/include/psl_sensor.h` | 用户 ABI 常量与结构、事件里内核要看的偏移、上述辅助函数的声明 | |

为什么是两个模块而不是三个或一个【推断】：
- **ALS 独立成模块**：规格 §1.1 写明 ALS 是可选的（"不加载它不影响 copro_sensor"），它有自己的会话、自己的队列、自己的线程和不同的节拍（每 6 ms 取一个）；它与传感器三节点之间没有共享状态。分开后不需要 ALS 的系统少一个线程入口和一个 244 KiB 的环。
- **公共库并进 `psl_copro_sensor.ko`**：库只有这两个使用者，没有 init / exit、没有设备。单独成模块只会多一个加载步骤和一份 modversion 链；原厂把它单列是它自己的构建组织，不是用户可见的契约。代价是 ALS 依赖 `psl_copro_sensor.ko`（原厂 ALS 只依赖 common）——加载顺序 `… psl_literpc → psl_litequeue → psl_copro_sensor → psl_copro_als`。
- **不并成一个模块**：那样 ALS 的可选性只能靠模块参数表达，不如模块边界清楚。

绑定方式【推断】：两个驱动都是平台驱动，各自在模块 init 里用 `platform_device_register_simple()` 建一个同名平台设备（`psl_copro_sensor`、`psl_copro_als`）。理由：
- 这条通路没有任何硬件资源（无寄存器、无中断、无 DMA），只用 LiteRPC 与 LiteQueue 的内核接口；设备节点必须"probe 起就存在、与链路状态无关"（规格 §1.5），所以不能挂在随链路出现 / 消失的 rpmsg 或 auxiliary 设备下面。
- 配置 b 用 QEMU 内置设备树，没有 `bytedance,copro-sensor` 节点；配置 c 的原厂 DTB 里有，但自写栈一贯不绑原厂 DT 节点（`run-c.sh dtcheck`）。自建平台设备让两种配置走同一条路径。
- 不改 B1 去建 auxiliary 子设备：那会改动 B1 的 probe 路径，违背"现有 P3 行为不变"。
- 两个驱动都设 `suppress_bind_attrs`：打开的文件引用驱动数据，手工 unbind 会留下悬空指针；模块引用计数保证有文件打开时模块卸不掉，所以 remove 只在模块退出时发生。

---

## 2. 设计

### 2.1 环（规格 §2.8、§3.3）

- 内存：`vmalloc_user()`（清零），`mmap` 用 `remap_vmalloc_range()` 逐页插入。映射持有页引用，所以**环释放后旧映射仍指向有效内存**（只是不再有数据写入）。
- 头 0xc0 字节，按规格 §3.3 的建议填：`+0x00`、`+0x08`、`+0x30`、`+0x38` 为 0（不向用户态暴露内核指针）；`+0x20` 基址 = 0xc0，`+0x18` 写位置 = 0xc0 + 下一个要写的槽的字节偏移（只有两者之差有意义，原厂 reader 的算法照常工作）；`+0x10` elem_cnt、`+0x14` wr_cnt、`+0x28` 可映射大小、`+0x40` elem_size。
- 写入顺序与规格相同：先把 wr_cnt 加 1，拷完整个槽，`smp_wmb()`，再更新写位置。
- **写者状态（已写个数、下一个槽）保存在内核私有结构里，从不回读共享头**。用户即使以 `PROT_WRITE | MAP_SHARED` 映射并改写环头，也只能弄坏自己看到的数据。
- 传感器三节点：152 × 400，映射 0xf000；每次 `open()` 新建一个环并成为该节点的"当前环"，`mmap` 映射当前环。ALS：4992 × 50，映射 0x3d000，probe 时建，写位置跨 open 延续。

### 2.2 会话（规格 §2.2–§2.6）

`struct psl_sns_session` = 一个 LiteRPC 客户端 + OPEN 回复里的通道号 / client_id + 服务指定的 LiteQueue 句柄。

- `psl_sns_session_start()`：连接（`psl_literpc_connect("A55", "sensor_vivian_svr")`，失败睡 5–7.2 ms，共 5 次；每次都重新向 V 地址 0 查名字）→ OPEN_CHANNEL（0x60 字节，等回复 10 s）→ 睡 1–1.2 ms → 按回复里的名字开队列（5 次，间隔由驱动给：传感器 5–7 ms，ALS 2–3 ms）→ 核对槽大小（传感器必须 0xc0）。失败原因以枚举返回，由两个驱动各自映射成规格 §3.1 的 errno。
- `psl_sns_session_config()`：CONFIG（0x38 字节），等回复 10 s。
- `psl_sns_session_stop()`：CONFIG(0xffffffff, 0) → 关队列 → CLOSE_CHANNEL → 断开。
- `psl_sns_session_drop()`：域下线时用，不发任何 RPC，只丢弃队列句柄与连接、清通道号。
- 线上格式用 `__le32` / `__le64` 结构描述，`static_assert` 固定长度（0x60 / 0x40 / 0x38 / 0x20）。
- 与原厂相同、刻意保留的行为（规格 §2.2、§4.4 场景 19 / 20）：**只以"收到了回复"判定 RPC 成功，不解释回复头里的结果码**；OPEN 的失败靠"队列名首字节为 0"发现。结果码非 0 时只打一条 `dev_dbg`。

### 2.3 链路事件（规格 §1.6）

`struct psl_sns_link` 订阅 `psl_literpc` 的上线 / 下线通知：
- 下线：通知回调里只置 `down` 标志并排一个 work；work 里调驱动的 `down`（= `psl_sns_session_drop`）。文件和环保留；之后的配置 ioctl 因没有会话返回 `EINVAL`。通知回调不拿驱动的锁，所以正在等回复的 RPC 不会卡住通道的移除（端点被销毁后该 RPC 以 `-EPIPE` 结束）。
- 上线：100 ms 后的 delayed work 调驱动的 `up`：有客户端且有记住的配置时重新建会话并把每个节点最后一条成功的配置重发；失败每 1 s 重试，共 5 次。没有客户端或没有记住的配置时什么都不做（与原厂一样，此后会话要等最后一个客户端关闭后重新打开才会重建）。

### 2.4 传感器三节点（`psl_sns_hub.c`，规格 §2.9、§3.1、§3.2）

- 三个节点共用一个会话、一个客户端计数（上限 5）和一个读线程。计数 0 → 1 的 `open()` 建会话，回到 0 的 `close()` 拆会话。
- 配置 ioctl `0x40016d08`：任何节点接受任何类型；参数搬运按规格 §3.2 的表（类型 11：q0 / q1 / q2；类型 12：q3；其余全 0）。成功后，类型属于 {1, 2, 3, 6, 7, 8, 9, 10, 11, 12} 时打开读线程的闸门并记下这条配置（1–3、10–12 → sensor，6 → ctrl，7–9 → tracker，每节点只留最后一条）。
- ioctl `0x40016d01`：设置读线程在队列空时的睡眠（µs），全局一个值。
- 读线程（`psl_sns_reader`，probe 时创建，`sched_set_fifo()`）：闸门 = "本会话内有过一次成功的路由类型配置"且域未下线。开闸后一次读一个 192 字节元素直到队列空，按 `+0x08` 的类型分发：{1, 2, 3, 10, 11, 12} → sensor 环，6 → ctrl 环，7 → tracker 环，其余丢弃；只拷前 152 字节；目标节点没有当前环时丢弃。队列空时睡 `睡眠值 + 200 µs`（`schedule_hrtimeout`，可被闸门变化与停止请求唤醒）。
- 丢帧检查（类型 1 / 2 的序号、类型 6 每只手的帧序号）只计数并打限速日志，不影响数据。
- 锁：`hub->lock`（会话、计数、配置；跨 RPC 持有，等价于规格里的"会话锁"）→ `hub->ring_lock`（各节点当前环、序号跟踪）；`hub->lock` → 会话的 `data_lock`（队列句柄）。读线程只拿后两把，且不同时拿。`mmap` 只拿 `ring_lock`（`mmap_lock` → `ring_lock`，没有反向路径：所有 `copy_from_user` 都在拿锁之前）。

### 2.5 ALS 节点（`psl_copro_als.c`）

- 单打开者；`open()`：建会话（is_flick 通道）→ 起线程；`close()`：停线程 → 拆会话。
- ioctl `0x80016d02` 返回 `{0x3d000, 50, 4992}`；`0x40016d08` 只接受类型 13 / 14（参数：13 → q0 / q1 / q2，14 → q3）；RPC 失败时把 LiteRPC 层的错误码原样返回（超时 `ETIMEDOUT`）。
- 读线程（`psl_als_reader`）：有过一次成功配置后，每个周期取一个 4992 字节元素，类型 13 / 14 整个放进环，其余丢弃；不管有没有取到都睡一个周期（6.2 ms）。

---

## 3. 给 B4 / B5 加的内核态接口

原厂传感器模块是原厂 LiteRPC 与 LiteQueue 内核 API 的使用者；B4 / B5 当初没有做这部分（`driver-plan.md` §6.3、§7.1 的"不做"）。本阶段各加一组**最小**接口，用自己的名字和原型（不是原厂符号的复刻）。两组接口都只在被别的模块调用时才执行：**probe / remove / 文件操作 / 名字服务这些现有路径上没有新增任何一条语句**，没有新消息，用户 ABI 与线上行为不变。

### 3.1 `psl_literpc`：内核客户端（`drivers/include/psl_literpc.h`）

| 函数 | 行为 |
|---|---|
| `psl_literpc_connect(domain, service)` | 用 `class_find_device()` 在 class `literpc` 里找通道名为 `rpmsg_chrdev:<domain>` 的控制设备（不需要 probe 时登记任何东西）。先建一个临时客户端端点（端点名 `<comm>-<tgid>-<pid>-clt-FIXED_ADDR_0-<n>`）向对端地址 0 发名字查询（服务名含 NUL，≤ 28 字节，等 5000 ms，期望 4 字节回复），销毁它；回复 0xffffffff → `-EAGAIN`。再建会话端点 `…-clt-<服务名>-<n>`，目的地址 = 查到的地址 |
| `psl_literpc_call(clt, req, len, rsp, size, timeout_ms)` | 帧 = `u8 seqno + 7 × 0 + 负载`（seqno 随机起始、每次调用加 1）；发送前与用户 write 一样先查 stall（`-EBUSY`）；等回复：seqno 不符的帧丢弃重等，第 5 个不符时放弃（`-EPIPE`）；超时 `-ETIMEDOUT`；rpmsg 层拒绝 `-EIO`；端点已消失 `-EPIPE`。回复超过缓冲区时**截断**（不越界） |
| `psl_literpc_disconnect(clt)` | 销毁端点设备（幂等：通道移除可能已先销毁它）并释放句柄 |
| `psl_literpc_register_notifier()` / `_unregister_notifier()` | 上线 / 下线事件（数据 = 域名）。来源是驱动核心对本驱动的总线通知（`BUS_NOTIFY_BOUND_DRIVER` / `BUS_NOTIFY_UNBIND_DRIVER`）；**总线通知器只在有订阅者时才注册**，所以没有内核客户端时连总线通知回调都不存在。注册时不回放当前状态 |

- 内核客户端的端点与用户端点走同一套代码：`psl_lrpc_eptdev_create()`（`kernel_ept = 1`，出现在 `/dev/literpc<M>` 与 sysfs）、同一个地址池（0x400…，按 open 顺序轮转）、同一组统计属性。因此在设备看来，内核客户端与用用户库写的客户端没有区别：名字查询来自一个端点地址，随后的请求来自下一个地址。
- 接收回调复用用户端点的回调（消息带 8 字节地址前缀进同一个队列），另加一次 `wake_up()`（内核调用者是不可中断等待）。
- 没有做：原厂符号名、内核服务端 API、异步发送、`literpc_is_a55_online`、内核 API 的计时统计属性。

### 3.2 `psl_litequeue`：内核读者（`drivers/include/psl_litequeue.h`）

| 函数 | 行为 |
|---|---|
| `psl_litequeue_open(name)` | 与 `/dev/lq` 的 OPEN ioctl 相同的查找（AP 表优先，再 COPRO 表）；要求已上线、未 stall；校验表项（e_sz、e_cnt 非 0；COPRO 队列整段落在同一个 iATU 窗口内，AP 队列整段落在 AP 缓冲区内）；读索引 = 当时的 wr_idx（越界则按 0）；置 in-use 位 |
| `psl_litequeue_info(h, &info)` | open 时读到的 `{name, e_sz, e_cnt, addr}` |
| `psl_litequeue_read(h, buf, size)` | 最多读 `size / e_sz` 个元素；返回读到的个数；stall `-EBUSY`；实例已不在 `-ENODEV`；wr_idx ≥ e_cnt（例如断链后读到全 1）`-EIO` |
| `psl_litequeue_close(h)` | 清 in-use 位（实例仍在时），释放句柄 |

- 句柄只是一个游标：**每次读都在 `lq.lock` 下核对"打开它的那个实例仍是当前发布的实例"**（在线、同一个绑定、同一张 COPRO 表或同一个 AP 缓冲区），所以绝不会访问已经解除的 BAR 映射；AP 队列的句柄另持有 AP 缓冲区的引用。为此不需要在上线 / 下线路径上加任何记账代码。
- **三个函数对 `lq.lock` 只 trylock，从不睡眠等待**（`psl_lq_klock()`）：open 最多试 20 次（间隔 0.5–1 ms），拿不到返回 `-EAGAIN`（调用者本来就有重试）；read 拿不到返回 0（元素留在队列里，下一个轮询周期再读）；close 拿不到就不清 in-use 位（该位只供 debugfs 显示）。原因是调试内核上 lockdep 报出的真实环（§6.1）：B5 在 `lq.lock` 之下注册 / 注销 `/dev/lq`（`lq.lock → misc_mtx`），而任何 misc 设备的 `open()` 都在 `misc_mtx` 之下运行（`misc_mtx → 驱动的锁 → lq.lock`）。不改 B5 现有的上线 / 下线路径而消除这个环，只能让新接口不在 `lq.lock` 上阻塞。
- 没有做：原厂符号名、写接口、`avail` 查询、每次调用的 runtime PM get / put（P3 范围不含 PM；读者每毫秒调用一次）。

---

## 4. 用户可见 ABI 对照（规格 §3.1）

| 对象 / 操作 | 实现 | 与规格的关系 |
|---|---|---|
| 节点名 `copro_sensor` / `copro_ctrl` / `copro_tracker` / `copro_als`，misc 动态次设备号，probe 起存在 | 相同 | 〔契约〕 |
| 文件操作只有 open / release / unlocked_ioctl / mmap（无 read / write / poll / llseek / compat_ioctl） | 相同 | 〔契约〕 |
| 传感器 `open`：≤ 5 个 fd，第 6 个 `EBUSY`；连不上服务 `EPERM`；RPC 失败 / 无队列名 / 队列打不开 `EINVAL`；槽大小不是 0xc0 → `EPROTO`；`ENOMEM`；`EINTR` | 相同 | errno 数值〔附带〕，照做 |
| 传感器 `ioctl 0x40016d08`：0 / `EPERM`（RPC 无回复）/ `EINVAL`（无会话）/ `EFAULT` | 相同 | 〔契约〕 |
| 传感器 `ioctl 0x40016d01`：0 / `EFAULT`，不做范围检查 | 相同 | 〔契约〕 |
| 其他 ioctl `EINVAL` | 相同 | |
| `mmap`：长度 ≤ 映射大小、偏移 + 长度不越界，否则 `EINVAL`；私有可写映射 `EINVAL` | 相同 | 〔契约〕；页属性见 §5 D3 |
| `close`：最后一个 → CONFIG(全关) → 关队列 → CLOSE → 断开 | 相同 | 〔契约〕 |
| ALS `open`：单打开者 `EBUSY`；连不上 `EINVAL`；RPC 失败 `EIO`；无队列名 / client_id 为负 `EINVAL`；队列打不开 `EACCES` | 相同 | |
| ALS `ioctl 0x80016d02`（12 字节）、`0x40016d08`（仅 13 / 14，否则 `EINVAL`；RPC 失败 = 发送层错误码） | 相同 | 〔契约〕 |
| 环头与槽布局 | §2.1 | 〔契约〕字段相同；〔附带〕字段填 0 |
| sysfs / debugfs | 驱动不建任何属性 | 相同 |

线上（设备级）顺序【确认】`out/b8/b/sensor-load/sensor-load.transcript`：`名字查询("sensor_vivian_svr\0")`（来自临时端点）→ `OPEN`（0x60 字节，字段与规格 §2.3 的表逐项相同）→ `{CONFIG}*` → `CONFIG(0xffffffff, 0)` → `CLOSE`，每条等到回复才发下一条。

---

## 5. 与原厂的刻意差异

规格把下面这些原厂行为标成缺陷 / 隐患或〔附带〕。原则：线上格式和用户 ABI 不变，内存安全优先。

| # | 原厂行为（规格出处） | 本实现 | 可观察的差别 |
|---|---|---|---|
| D1 | OPEN 回复的队列名 32 字节内无 NUL → `__fortify_panic`（§1.8 R1） | 当作"开通道失败"：发 CLOSE 释放服务端的客户端槽、断开，`open()` 返回 `EINVAL` | 只在服务端发出畸形回复时；`sensor-abi s23`（`--traps`）在自写栈上 PASS |
| D2 | 环头含内核指针（两个函数指针、内核虚拟地址的写指针 / 基址、DMA 地址、设备指针），写者从共享头里取写指针（§2.8） | 头里只有偏移与几何参数，`+0x00–0x0f`、`+0x30–0x3f` 为 0；写者状态在内核私有内存 | `+0x18` / `+0x20` 的绝对值不同（规格规定只有差值有意义） |
| D3 | 环用 DMA 一致性内存，`remap_pfn_range` + noncached（设备内存属性，§1.8 R2） | 普通内核内存、普通缓存属性 | 用户态非对齐访问在本实现上不会异常；按规格只做对齐访问的程序两边都正确 |
| D4 | `close()` 释放节点的当前环，而映射可能还在；同一节点多次打开时旧环泄漏、任一 fd 关闭都释放当前环（§2.8） | 每个文件拥有自己的环；最新打开的是当前环；关闭时只有"自己的环正是当前环"才摘掉；映射持有页引用，关闭后仍可读 | 多打开者场景（规格声明不属差分范围）：关闭非当前 fd 不影响当前环 |
| D5 | 三条 RPC 的回复不看 magic / 长度 / 结果码（§2.2） | **保留**（规格 §4.4 场景 19 / 20 的原厂行为）；回复缓冲先清零，短回复按 0 解析，长回复截断 | 无（`sensor-abi` 的 `# obs s19 … accepted`、`# obs s20 … returned 0` 与原厂预期相同） |
| D6 | client_id 为负：copro_sensor 只打日志、不保存、继续（§2.3） | **保留**（继续使用上一次保存的 client_id，初值 0）；ALS 同原厂：`open()` 失败 | 无 |
| D7 | ALS 不核对队列槽大小，按 4992 字节读（§1.6） | 槽大于 4992 → `open()` 失败（`EACCES`，并发 CLOSE）；小于 4992 → 元素其余部分补 0 | 只在服务登记了非 0x1380 槽的队列时 |
| D8 | 读线程 SCHED_FIFO 优先级 52、绑全部 CPU；ALS 线程想绑 CPU 3–7（§1.5、R3） | `sched_set_fifo()`（主线不再允许模块自选实时优先级）；不设亲和性 | 调度细节，〔附带〕 |
| D9 | 线程睡眠 `usleep_range(x, x + 200)` | `schedule_hrtimeout(x + 200 µs)`，取区间上界（空闲系统上 `usleep_range` 的常见实际值）；可被停止 / 闸门变化提前唤醒，所以 `0x40016d01` 写入任意大的值也不会让 `close()` 或卸载卡住 | 轮询相位，〔附带〕 |
| D10 | 运行条件满足但 1 s 没数据时每秒一行错误日志；各类型速率统计日志（§1.8 R6、§2.9） | 不打 | 只影响内核日志 |
| D11 | 平台驱动名 `bytedance_copro_sensor` / `bytedance_copro_als`，按 DT compatible 绑定（§1.3） | 驱动 / 设备名 `psl_copro_sensor` / `psl_copro_als`，模块自建平台设备，不读 DT | `/sys/bus/platform/drivers/` 下的名字；规格 §1.5 说明这不是驱动自己的 ABI |
| D12 | suspend / resume 回调（§1.5，规格写明不在 B8 范围） | 没有 | PM 不在范围 |
| D13 | 出错时向 `trace_console` 上报 | 没有（自写栈没有这个设施） | 无 |
| D14 | 会话建立中途失败的清理顺序：规格只给出"槽大小不符 → 能看到随后的 CLOSE"（§4.4 场景 22） | 统一规则：OPEN 回复带了非空队列名之后的任何失败（名字无结尾、队列打不开、槽大小不符）都只发 CLOSE 再断开；队列名为空（服务端拒绝）或 ALS 的 client_id 为负时只断开、不发 CLOSE | 规格未定的几种情况见 §8 |
| D15 | 原厂 LiteRPC 内核客户端在同名端点已存在且未打开时复用它（`p0-dep-literpc-litequeue.md` §3） | 端点名带全局递增计数，不会重名，没有复用逻辑；断开时端点设备被销毁 | `literpc<M>` 的编号与 `ept_name` 里的计数值 |

---

## 6. 现有行为不变的证明

改动范围：`psl_literpc.c` 只在文件末尾（`module_init` 之前）加了 §3.1 的函数与 4 个头文件引用；`psl_litequeue.c` 只在 "AP instance command" 一节之前加了 §3.2 的函数与 1 个头文件引用。两处都没有改动任何现有函数体（`diff` 对照改动前的副本）。两个模块原先没有导出符号，现在各导出 5 / 4 个；没有改用户 ABI。

实验（默认模块表、不加载传感器模块；同一个 QEMU 二进制 `3810083a…` = B8 冻结模型；P3 的 9 个运行名 × b、c，各跑"改动前的 .ko"（取自 `out/p3/{b,c}/<名字>/modules.list` 指向的内容寻址快照）与"改动后的 .ko"（最终构建））：18 对全部 SAME【确认】`logs/b8-drv-regress.log`（逐对结果），运行目录 `out/b8/regress/{b,c}-{old,new}/`，各次运行的串口日志 `logs/b8-regress-{b,c}-{old,new}-<名字>.log`。

判定口径【确认 + 推断】：
- 用户态可见结果（`driver.out`、`driver.rc`、`strace.norm`、`abi.results`）逐字节相同；cli 的输出除位姿时间戳（虚拟时间）外相同。
- `tdiff --semantic`（P3 的判定形）、`--strict`、`--no-cut` 都是 IDENTICAL，参数与 `difftest/compare.sh` 的默认相同（含 `--batch-tolerance`）。18 对里只有 b 的 `abi-exhaustive` 用到了容差：`vq0 kick` 与 kick 字各 24 / 25——正是 README §1 记录的 O-2 批处理计数（该运行名在 P3 的 a-b、b-c 之间本来就是 24 / 25），不是新现象；其余 17 对计数精确相同。
- **原始 transcript 不是逐字节相同**。去掉行号、LiteRPC seqno 字节与时间戳后，17 对 0 行差异，b `abi-exhaustive` 4 行（上面那一次多出的通知批处理）。差别只在与驱动行为无关的内容：用户库的 LiteRPC seqno 起始值（库用时间做种子）和 cli 位姿的虚拟时间戳。原因：`.ko` 变大后加载（拷贝、重定位、符号表）多执行了指令，在 icount 下此后所有虚拟时刻整体平移。只要模块二进制有任何变化（哪怕只多一个导出符号）这一点就无法避免；P3 的规范化规则 N1 / N5 / N14 与 O-2 容差正是为此而设。
- 冻结模型下的正式矩阵（`./run-all.sh --only drivers,run-b,run-c,compare`）本阶段**没有跑**：它会用新模型（B8）重写 `out/p3/{b,c}` 的运行目录，而 `out/p3/a` 的参考是否已随 B8 模型重跑由模型作者 / 编排者掌握（任务要求不覆盖 `out/p3` 的结果）；上面的 18 对实验是它的等价物（同一批运行名、同一判定工具），只是输出在 `out/b8/regress/`。

### 6.1 调试内核

第一次在调试内核上跑 `sensor-abi` 时功能全部通过，但 lockdep 报了一条 "possible circular locking dependency"：`lq.lock → misc_mtx`（B5 的上线 work 在 `lq.lock` 下 `misc_register`）、`misc_mtx → hub->lock`（`misc_open` 持 `misc_mtx` 调驱动的 open）、`hub->lock → lq.lock`（open 里开队列）。这是真实的死锁可能（LiteQueue 上线与应用打开传感器节点同时发生），不是误报。修法见 §3.2（读者接口对 `lq.lock` 只 trylock）；B5 现有路径没有改。

修复后（最终构建）【确认】`logs/b8-drv-tests.log` 末尾：
- `sensor-abi --traps,--multi-open,--strict-errno`：31/31 ok，内核问题扫描 0 行（无 lockdep / KASAN / KFENCE / UBSAN / DMA-API 报告）`logs/b8-b-sensor-abi-debug.log`；
- `sensor-cycle`：22/22（多出的一项是 kmemleak：两次扫描 0 个 unreferenced object），内核日志干净 `logs/b8-b-sensor-cycle-debug.log`。

---

## 7. 构建与运行

```
drivers/build.sh mainline            # base；DEBUG=1 为 debug 变体
drivers/build.sh stock               # 原厂 GKI（ACK 路线）
```
- `ORDER` 里新增 `psl_copro_sensor psl_copro_als`（在 `psl_litequeue` 之后）。两者随整套一起构建、过 CRC 自检、发布，但**不进默认加载表** `modules.list`；另生成 `modules-sensor.list` = 默认表 + 这两个模块（三个目标各一份）。
- `SENSOR=1 drivers/test/p3/run-b.sh <名字>` / `run-c.sh <名字>`：改用 `modules-sensor.list`，运行目录改到 `out/b8/{b,c}/<名字>/`，日志前缀 `b8-b` / `b8-c`。不设 `SENSOR` 时两个脚本的行为与改动前相同。新增运行名（自动带 `SENSOR=1`）：
  - `sensor-load`：模块加载、平台设备绑定、4 个节点、open / close、不遗留端点（`drivers/test/p3/payloads/sensor-load/run.sh`）；
  - `sensor-abi`：模型作者的 `out/userspace/payload/b8`（`sensor-abi`，参数用 `--append psl.ut.sensor=…`）；
  - `sensor-smoke`：`out/b8/sensor-smoke/payload`；
  - `sensor-cycle`：生命周期（`drivers/test/p3/payloads/sensor-cycle/`：`sns-hold.c` + `run.sh`，先跑同目录的 `build.sh`）。
- `run-c.sh` 另加了 `--out-root DIR`（回归实验用，默认不变）。
- `drivers/test/p3/b8-regress.sh run [--configs "b c"] [名字…]` / `report`：§6 的新旧模块对照实验与报告（输出在 `out/b8/regress/`，不写 `out/p3`）。
- 复现本文的结果：三个 `drivers/build.sh` 目标 → `drivers/test/p3/payloads/sensor-cycle/build.sh` → `run-b.sh` / `run-c.sh` 的 `sensor-load`、`sensor-abi`、`sensor-smoke`、`sensor-cycle` → `b8-regress.sh run && b8-regress.sh report`。

---

## 8. 没有做 / 需要别人确认的事

> 集成注（b8-int，`docs/b8-integration.md`）：s17 现在执行（测试改用模型的 `sensor-fault ns-hide on|off`），s16 由运行名 `sensor-timer` 覆盖，两者三配置相同；`sensor-abi` 的矩阵运行带 `--strict-errno`，原厂全部相符。三配置的正式矩阵（含 `cli-imu`）在 `out/b8/final/`，本文 §0 引用的 `out/b8/{a,b,c}/` 是本阶段的运行、保留作证据。另一处与原厂的差异应加入 §5 的表：**D16** 上线事件到来时已有活动会话——原厂照样重配（再 OPEN 一次，原会话的服务端客户端泄漏），本实现不动（`psl_sns_hub_link_up()` 检查 `psl_sns_session_active()`）；只在"开机后第一个上线事件之后 100 ms 内完成第一次配置"时可见（`docs/b8-integration.md` §4 F-1）。

- **与配置 a 的差分范围**：`sensor-smoke` 与默认参数的 `sensor-abi`（§0）。内核客户端的端点用法（名字查询与会话各用一个端点、地址连续分配）当初是按 `p0-dep-literpc-litequeue.md` §3 的文字与现有用户库的 transcript 推出来的，差分结果（a-b、a-c semantic IDENTICAL，含 `seq=+k`）表明与原厂一致【确认】。没有与 a 比过的：`--traps`（原厂会 panic，不能比）、`--multi-open`（规格声明原厂多打开者行为有缺陷，不属差分范围）、链路周期（`sensor-cycle` 只在 b、c 上跑）。
- **规格没有写明的清理序列**（D14）：差分覆盖到的两种——OPEN 回复无队列名（s18：只断开、不发 CLOSE）与槽大小不符（s22：只发 CLOSE）——与原厂 transcript 相同【确认】。仍只有推断的：(1) 队列打不开（按名字 5 次都找不到）时原厂是否发 CLOSE；(2) ALS 在 client_id 为负、名字无结尾时线上发什么（模型目前没有能触发这两种情况的钩子）。
- **连接重试的睡眠**：5 次尝试每次失败后都睡 5–7.2 ms（含最后一次），按规格 R5 "5 次 × 约 6 ms"实现；最后一次之后是否睡未写明（不影响线上）。
- `sensor-abi` 的 s16（定时模式，需要 `sensor-run=timer` 设备属性）、s17（模型当前不认 `sensor-fault no-service`，测试自己 SKIP）、s26（测试自己 SKIP；链路周期由 `sensor-cycle` 覆盖）没有跑。
- 构建环境的一个偶发问题（与源码无关）：本阶段末尾的几次重编被 `WERROR=1` 判失败，原因是 make 的 "Clock skew detected"（bind mount 上的文件时间比 Docker VM 时钟快约 1 ms）；重试后通过，产物逐字节相同（`logs/b8-drivers-rebuild.log`）。
- 原厂目标没有为新模块写 `kcfi-expect.txt`（`check_ko` 只核对了 init / exit 的 kCFI id）；配置 c 在开着 kCFI 的原厂内核上跑通了全部回调路径（文件操作、通知器、work、线程、平台 probe / remove），没有 CFI 失败。
- PM（suspend / resume）、`-smp 2`、coccinelle 没有做。
- B4 / B5 的 README 没有改（接口说明在头文件 kernel-doc 与本文 §3）。

---

## 9. 洁净室声明

本阶段作者读过的材料：
- `S/README.md`；`S/docs/b8-sensor-spec.md`（全文）、`driver-plan.md`、`p2-bringup.md`、`p0-dep-literpc-litequeue.md`（全文，其中 Part I §3 的内核 API 小节与 Part II §9 的内核 API 表用于确定内核客户端 / 读者的可观察行为）、`device-spec.md` §10–§13、§16、`transcript-v2.md`、`p3-fixes.md` 的个别条目；
- `S/drivers/` 现有源码与脚本（`psl_literpc`、`psl_litequeue`、`psl_vivian_testctl`、`psl_compat.h`、`include/`、`build.sh`、`test/p3/`），并行作者的 `psl_time_sync`（只看了它是否改动 B4 / B5）；
- `S/kernel/build-ext-module.sh`、`S/stock/bringup/run-mainline.sh`、`S/initramfs/init` 的说明部分；`out/modbuild/stock-permitted-imports.txt`（查某个内核符号能否被未签名模块导入）；
- `S/logs/`、`S/out/p3/`、`S/out/b8/` 里的运行日志与 transcript（设备模型的输出）；
- 模型作者的测试程序 `S/userspace/sensor-tests/sensor-abi.c`、`sensor-smoke.c` 的文件头说明与 `build-smoke.sh`，以及 `out/userspace/payload/b8/run.sh`（为了运行它们）；`S/docs/b8-model.md` §5（配置 a 的实验怎么跑、结果）；
- 配置 a 的运行产物（原厂模块作为黑盒在 QEMU 里运行后，设备模型写出的 transcript 与测试程序的输出）：`out/bringup/b8-sensor-demo-a/`、`out/b8/a/sensor-abi/`。后者是本阶段用现成的 `stock/bringup/run-stock.sh --icount --sensor` 启动的；没有打开、反汇编或以其他方式查看任何原厂模块文件；
- 主线 Linux 6.12.58 的公开接口（头文件语义）。

没有读：`WORK/re/**`、`WORK/pico-copro`（包括 `S/userspace/pico-copro` 里的副本）、任何原厂二进制或其反汇编。代码里没有原厂函数名、日志文本或内部符号；`bytedance,*` compatible 没有使用。
