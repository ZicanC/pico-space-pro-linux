# 只有真机或厂商能回答的问题（按层分组）

范围：P0 静态分析与仿真无法裁定、只能靠真机（原厂系统上读寄存器 / 抓 trace）或厂商资料回答的问题。每条给出：为什么重要、仿真里当前的选择（见 `device-spec.md` §17）、在真机上怎么查。最后一节列出**不需要**硬件、P1/P2 自己就能回答的问题，避免混淆。
标记：【确认】= 有证据表明这确实未知 / 有冲突；【推断】= 判断。
"真机查法"假定能在原厂系统上以 root 读 sysfs / debugfs、映射 `/sys/bus/pci/devices/<bdf>/resourceN`；本项目目前没有这个条件。

---

## A. PCIe 端点与链路

| # | 问题 | 为什么重要 | 仿真选择 | 真机查法 |
|---|---|---|---|---|
| A1 | 真实配置空间：class、revision、subsystem、BAR 大小 / 64 位 / 可预取、能力链（MSI 偏移、64 位、是否 PVM）、扩展能力 | 设备模型外形；PVM 决定 A2 | 骨架值；驱动不检查【确认】`p0-dep-copro_pcie.md` §3.2 | `lspci -vvv -xxxx -s 04:00.0` |
| A2 | MSI 向量被屏蔽时是否锁存 pending、解除屏蔽时补发 | 决定 copro_virtio 在 `free_irq(11)` 与重新 `request_irq` 之间到达的通知是丢失还是延后【确认：存在该窗口】 | 锁存；模型自管 pending 并把补发记进 transcript（`device-spec.md` §6.5），不依赖 QEMU 的 pending 位 | 由 A1 得知是否有 PVM；有则按 PCI 规范锁存 |
| A3 | iATU inbound 区域数（24？32？）；原厂清除循环写到 BAR0+0x8104…0x8f04（邮箱区）有无副作用 | 模型寄存器堆范围；clean-room 驱动只碰 9 个 | 24 个；邮箱区按存储处理 | 读 BAR0+0x5104+n·0x200 的复位值；对比清除前后邮箱状态 |
| A4 | 不命中任何 inbound 窗口的 AP 访问的结果（UR → 全 1？SError？） | 错误编程时的可观察后果 | 读全 1、写丢弃 | 故意关掉一个窗口后读（危险，可能触发 SError） |
| A5 | DW 寄存器（PORT_LOGIC、HDMA、iATU）的复位值 | 只影响 transcript 里的读回值 | 全 0 | 链路刚建立时 dump BAR0 |
| A6 | `copro_iatu` 表头 +0x20 = 0x15、+0x628 = 0x900 的含义 | 无代码引用【确认】 | 忽略 | 厂商资料 |
| A7 | 别名 ID `15b3:101f` 的来历（另一版 Vivian？FPGA 原型？） | 模型只用 `1e93:100b` | 不模拟 | 厂商 |
| A8 | Vivian 侧 outbound iATU 覆盖哪段 AP 总线地址（真机应是 SMMU IOVA 0xb000_0000–0xefff_ffff）；AP 分配的 DMA 地址越界时 Vivian 如何反应 | 真机上 clean-room 驱动必须把所有共享缓冲放进这段 IOVA【推断】；有 IOMMU 时 rpmsg 缓冲还必须 premapped（`driver-plan.md` §5.1 (b)） | 无 IOMMU，DMA 地址 = 客体物理地址（< 4 GiB）；窗口外地址记 `X dma-outside-iova`（`-m 2G` 时原厂地址恰在窗口内，属巧合【确认】`logs/critic-emu-p10-noicount.log`） | Vivian 侧 DT `vivian_iatu`、原厂 `/sys/kernel/debug/copro_buffer/allocated_buffers` 里的 iova |
| A9 | `copro_wake-gpio` 上升沿的触发条件（Vivian 启动完成？链路掉了？）与 PERST 时序；QPS615 交换机下行口的复位方式 | 真机上重枚举与错误恢复靠它【确认】`p0-dep-copro_pcie.md` §2 | 不模拟（virt 的 PL061 输入线不能由设备驱动） | 示波器 / GPIO trace；`/proc/interrupts` 的 `copro_pci_wakeup` 计数 |
| A10 | `request_threaded_irq` 标志 0x200000 在原厂内核里是否就是主线 `IRQF_COND_ONESHOT` | 只影响中断线程化细节 | 按主线解码【推断】 | 原厂内核源码（厂商） |

## B. IPC 邮箱（PL320）

| # | 问题 | 为什么重要 | 仿真选择 | 真机查法 |
|---|---|---|---|---|
| B1 | PL320 中断输出如何变成 MSI 11–28（EP 侧硬件 / 固件逻辑）；AP 从不清 SEND 时 Vivian 侧源中断线的行为 | 模型直接发 MSI，无影响【确认】`p0-dep-copro_liteipc.md` 未解决 | 直接 `msi_notify` | Vivian 侧 DT / 固件 |
| B2 | 域 3（SH_PLC0）：Vivian DT 里 AP→SH 的邮箱号是 10–14，AP 用通道 0–2 | 域 3 通道语义（P0 栈不用域 3 发送）【确认：冲突存在】 | 按 AP 侧通道 0–2 | 真机抓 time_sync 等 SH 流量 |
| B3 | 域 4 通道 3–8 的发送者分组（推断 3–5 = SH、6–8 = SCP） | 只影响非 A55 服务 | 按推断 | ftrace `copro_ipc:copro_ipc_recv` |
| B4 | Vivian DT `ipc-channels` 五元组第 1 列的含义 | 同上 | 忽略 | 厂商 |
| B5 | Vivian 收到寄存器模式消息后多快写 SEND = 2、发 tx-ack（AP 等 1 s） | 时序；模型同步应答 | 0 延迟 | ftrace 两端时间戳 |

## C. 内存模式握手

| # | 问题 | 为什么重要 | 仿真选择 | 真机查法 |
|---|---|---|---|---|
| C1 | Vivian 请求报文除首字 0x2223130a 外的内容；是否周期重发、间隔多少；AP 不回时是否退回寄存器模式 | 握手鲁棒性；AP 只看首字【确认】。原厂 AP 会缓存 lite-ipc 就绪前到达的请求并在注册回调时回放，缓存 ≥ 2 份即握手失败【确认】critic-binary [R6]，所以真机 Vivian 若在 AP 加载早期快速重发，原厂系统自己也会失败——这暗示真机要么不重发、要么间隔很长、要么总在 AP 就绪后才首发【推断】 | 其余字 0；未收到 ring info 才每 2 s 重发（`device-spec.md` §6.6） | debugfs `copro_ipc/*/ipc-chan2-rx/data`、ftrace；原厂日志里 `RX before LiteIPC ready; cache msg` / `earlymsg: processing msg_id` 出现的次数 |
| C2 | Vivian 是否会在握手前用寄存器模式发 0xa55（原厂 AP 会忽略，virtio 起不来）【确认 AP 侧行为】 | 若会，原厂系统一定有别的同步手段，或者握手总在前 | 不发 | ftrace (4,0) |
| C3 | 链路断开 / AP 模块重载后 Vivian 是否重新发起握手 | 决定 clean-room 驱动的恢复路径 | 是（新链路周期） | 真机 rmmod / insmod 原厂模块后看日志（若可行） |
| C4 | 环头 +0x00 字、+0x14…+0x3f 的含义（AP 只写 0 / 不访问） | 可能是 Vivian 自己的状态 | 不读不写 | 握手后 dump 0xc000 缓冲 |

## D. 资源表与 virtio

| # | 问题 | 为什么重要 | 仿真选择 | 真机查法 |
|---|---|---|---|---|
| D1 | Vivian 运行时写进 V:0x2_1250_0000 的是否就是镜像里的静态模板（通道地址 0x401…0x408 的 AP 视角配对、peer_ipc_* = 0/0/0），还是按 Vivian DT 改写（DT 交换后有 3 个通道地址不同）【确认：两套数据冲突】`p0-dep-copro_virtio.md` §7.8 | rpmsg 设备名；`peer_ipc_rx_chan` 决定 kick 通道 | 模板（属性可切 DT 版） | 映射 resource4，读偏移 0x650_0000 起 0x200 字节；或原厂 `rsc_tbl_dump` 日志 |
| D2 | 链路重建 / AP 模块重载后 Vivian 是否重新发布表并重发 0xa55 | clean-room 恢复路径 | 是 | 同 C3 |
| D3 | AP 发送侧（vq1）used.len 的填法、回收时机；Vivian 投递侧（vq0）used.len 是否为 buf_size（1024）；Vivian 是否检查 AP 写的 bufs_len / num | AP 两种写法都接受【确认】；影响模型保真度。Vivian 镜像暗示 vq0 填某结构里的长度字段，是否 buf_size 未独立验证（critic-binary [U23]）——这一半可以靠更深的镜像静态分析回答，见文末 | vq1：描述符长度；vq0：1024【推断】 | 真机 dump vring（debugfs `copro_virtio/vring_*`） |
| D4 | `slave_brpc_shm_dma_addr`（表 +0x1f0）的含义与取值 | AP 只打印【确认】 | 0 | 同 D1 |
| D5 | AP 步长 0x378 与 Vivian 步长 0x360 不一致：多条目 / SH 变体是否从未用过 | 只放 1 个条目即可回避【确认】 | 1 个条目 | 厂商 |
| D6 | Vivian 资源表 0x171（Vivian 自身状态）的取值语义 | AP 不访问 | 0 | 同 D1 |

## E. LiteRPC

| # | 问题 | 为什么重要 | 仿真选择 | 真机查法 |
|---|---|---|---|---|
| E1 | Vivian 侧名字服务（`lite_rpc_ns`）如何得知本地服务地址；`brpc_tracking_svr` 等服务的真实 V 地址 | 模型名字表；只要 AP 经名字服务解析就无所谓【推断】 | tracking = 0x406（沿用 copro-sim） | 真机 AP 端点 sysfs（`dst`）或 ftrace rpmsg |
| E2 | Vivian 侧有哪些服务、各自命令格式（sensor、eye tracking、timer sync…） | P1 只模拟 tracking | 只有 tracking、sim_ctl | 原厂用户态库静态分析可部分回答（不需真机）；完整列表需厂商 |
| E3 | tracking 回复的 `return` / `opRes` 取值语义；`algo_id` 的分配规则 | 模型回 0 / 0 | 0 / 0 | 真机抓回复 |
| E4 | Vivian 侧是否会主动调用 AP 服务（反向调用）；若会，用哪些名字 | 测试钩子 `call` 只是模拟 | 只在钩子里发 | ftrace rpmsg dst=0 的 V→AP 消息 |

## F. 追踪服务与 LiteQueue

| # | 问题 | 为什么重要 | 仿真选择 | 真机查法 |
|---|---|---|---|---|
| F1 | START 参数（模式 3 / 1、旅行模式）的确切语义；STOP 是否带参数；INIT 阶段发什么 | 正确启动 6DoF | 只记录 | 真机抓 `brpc_tracking_svr` 请求 |
| F2 | `SlamDataQueue` 的 e_cnt、生产速率；`SlamLuxData`、`HeadMarkerDataQueue`、`SlamPointCloudQueue` 的元素大小 | 模型队列参数 | e_cnt 16、100 Hz、非 Slam 0x100 | 原厂 debugfs `copro_litequeue/copro_table` |
| F3 | `algo_result_t` 未知字段（+0x140–0x16f）、six_dof 0x52–0x5f / 0x6c、元素头 +0x00 / +0x0c–0x1f | 位姿保真度 | 0 | dump 队列内容 |
| F4 | 原始队列坐标系与应用位姿是否差绕 Z 90°；原点与单位 | Monado 驱动正确性（不影响 P1–P3） | 不处理 | 真机静止 / 转头对比 |
| F5 | Vivian 如何写 AP 实例内存（outbound iATU 直写还是 HDMA），是否检查建实例命令的 size / entries；回复字 1–3 与字 4 中间位段 | AP 只看字 0 与字 4 的高低 4 位【确认】 | 回复 0x10000021 | 真机抓 (4,2) 回复 |
| F6 | copro（PCIe）bevent 事件 2、3、6 的名字与本意 | AP 内部 | — | 厂商 |

## G. 电源、复位、启动、时间同步

| # | 问题 | 为什么重要 | 仿真选择 | 真机查法 |
|---|---|---|---|---|
| G1 | CPUSS 页 +0x238（AP 写 1、等 3、写 0xffffffff）与 +0x240（0xaabb 回读）在 Vivian 侧的含义与时延 | PM 路径 | 20 ms 后回 3 | 真机挂起时读 resource4+0x420238 |
| G2 | Vivian 何时发 0x22131309（请求 AP 挂起） | PM 触发 | 只在钩子里发 | ftrace (4,1) |
| G3 | copro_reset 心跳的完整语义（字 1 = 5 的 all-ready、复位序列的 GPIO / PMIC 步骤） | 加载 copro_reset 时必需 | 默认不发 | 厂商 / 真机 |
| G4 | Vivian 启动流程（copro_boot / bootsrv：经 HDMA 写镜像、PMIC 上电、复位 GPIO、IMEM 启动信息） | 真机上一切的前提；仿真里设备"开机即在" | 不模拟 | 厂商；`re/boot-notes.md` 有部分 |
| G5 | Tsync 脉冲频率与物理来源；netlink 31 消息格式 | 时间换算（不影响 P1–P3） | 固定 V 时钟偏移 | 真机 |

## H. 厂商 / 平台

| # | 问题 | 为什么重要 |
|---|---|---|
| H1 | 是否存在协议文档（PL320 通道分配、资源表、握手、LiteRPC / LiteQueue 规范）可以合法获得 | 可替代大部分 A–F 的推断 |
| H2 | 原厂 Image 内的 virtio 核心 / virtio_ring 与 ACK 是否完全一致（只在源码与 BTF 层面核对过【确认】） | 原厂行为基线；P1 跑原厂栈时可间接验证 |
| H3 | 量产机使用哪个 SoC 变体 / 板型（copro 节点不受影响【确认】`p0-dt.md` §1） | RC 与其他节点 |

---

## 不需要硬件、P1/P2 自己能回答的问题

这些是 P0 留下的**仿真内**未决项（评审后更新；状态以日志为准）。（finalize 注，P1–P3 之后的状态：第 4、10 条已回答——`docs/p3-reference.md` §6 的 14.3 验收，smp1 icount / smp2 icount / smp2 非 icount 语义相同；第 7 条：icount 运行中 0xa55 走中断路径（`docs/p1-merge.md` §4.1）；第 5 条：常驻 `mdev -d` 能建出节点（全部 P3 运行），但它的异步性是开放项 O-1 的主要假设（`docs/p3-fixes.md` §4 第 9 条）；第 9 条（挂起）在 P3 范围外，未回答；其余各条以 P1 各报告为准。本节保留 P0 原文。）
1. ~~原厂内核 + ITS 上 `pci_alloc_irq_vectors(pdev, 32, 32, PCI_IRQ_MSI)` 能否成功~~ → **能**（MME = 5，拓扑 0 与拓扑 2）【确认】`logs/critic-emu-p10-noicount.log`、`-p10-topo2-icount.log`。
2. ~~带桩的 copro_pcie 完整 probe~~ → **通过**：`assigned reserved memory node copro_mem_region`、`copro_pci_wakeup` / `hmd_wakeup_irq` 挂在 PL061、无 `qcom,iommu-group` 时只打印 `pdev device of_node is NULL!`（正常现象）【确认】同上。
3. `register_virtio_device` 在原厂内核上是否同步触发 VRB probe（copro_virtio 的 5 s 轮询依赖它）——P1-4 回答。
4. 原厂栈在 `-icount -smp 1` 下的完整 transcript 是否逐位可复现 → 骨架端点下**是**（串口日志差 0 行、transcript sha256 相同）【确认】`logs/critic-emu-summary.log`；有协议语义与用户态 LiteRPC 时需另加 `norandmaps`，P1-10 回答。
5. ~~没有 devtmpfs 时节点是否会出现~~ → `/dev/lq` 在 payload 期间**不出现**（只在之后的 `mdev -s` 才建）【确认】`logs/critic-emu-p10-noicount.log`；常驻 `mdev -d` 能否及时建出 `/dev/literpc<M>`（CREATE 之后库立即 open）仍待 P1-6 回答。
6. `-icount -smp 2` 不确定性的原因（`p1-qemu-build.md` §8）。
7. 门控 `a55-gate=vec11` 下 0xa55 是否在所有模块顺序、icount / 非 icount 下都走中断路径（`device-spec.md` §8.5）——P1-4 回答。
8. AP 早期缓存回放导致握手失败的模型是否与原厂实际一致（`device-spec.md` §6.6 竞态 1）——P1-3 场景 B 回答。
9. `-smp 1` 下挂起路径上的同步 bevent 推送是否会触发 60 s busy-wait panic（关机路径的事件 4/6 在 `-smp 1` 下已完成【确认】`logs/critic-emu-p10-icount-a.log`）——P1-9 回答。
10. 语义比较规则（`device-spec.md` §14.3 N12–N18）能否让同一内核的 `-smp 1` / `-smp 2` / 非 icount 运行之间 0 差异——P1-10 回答。
11. 端点自己的 MSI 经 ITS 投递（事件号 = 向量号）是否逐向量正确——P1-1 `msi-test` 回答。

另有两项**靠静态分析**即可回答（不需要硬件，也不需要仿真），评审时未做：
- Vivian 镜像中投递路径填 used.len 的字段是否就是 buf_size、描述符地址换算用的基址是否就是 bufs_dma（需要第二人复核 `p0-dep-copro_virtio.md` §5 所引 VIV 偏移）。
- 原厂用户态 `literpc.so` 的名字查询路径（critic-binary [C22] 只核对了内核客户端）。

---

## 评审后修订（2026-12-10）

依据：`out/p0-reports/critic-binary-evidence.json`、`critic-emulation-feasibility.json`、`critic-completeness.json`。
- A2：仿真选择改为模型自管锁存。A8：补充 IOVA 窗口检查与 IOMMU 下 premapped 的要求。
- C1：补充原厂 AP 早期缓存回放导致握手失败的事实，以及它对真机重发策略的暗示。
- D3：vq0 used.len = 1024 降为【推断】，并指出可由静态分析回答。
- 末节：第 1、2、5 条已由 P1-0 回答，第 4 条部分回答；新增第 7–11 条仿真内问题与两项静态分析问题。
