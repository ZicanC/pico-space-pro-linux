# drv-ipc：B1 `psl_vivian_pci` / B2a `psl_vivian_mbox` / B2b `psl_liteipc`（实现、测试、自查）

状态：2026-12-11（key: drv-ipc）。依据：`docs/driver-plan.md` §2–§4、`docs/device-spec.md` §1–§7、`docs/p0-dep-copro_pcie.md` (C)、`docs/p0-dep-copro_liteipc.md` (C)、`docs/p1-interfaces.md`。
标记：【确认】= 本任务运行过并有日志（`logs/p1-drv-ipc-*.log`）；【推断】= 设计选择。洁净室：只读规格文档与主线 6.12.58 源码（`drivers/mailbox/mailbox.c`）。

## 0. 结论

| 项 | 结果 |
|---|---|
| 构建 | 主线 base（`W=1 C=1`、`WERROR=1`、`KMI_STRICT=1`）、主线 debug、原厂（`check_ko.py` 0 FAIL）三个目标 3/3 【确认】`logs/p1-drv-ipc-build-{mainline,mainline-debug,stock}.log` |
| iATU | 9 个窗口的寄存器写序与值（含回读值）与原厂 copro_pcie 在同一 QEMU 构建上的记录逐项相同（BAR 地址符号化后）；设备记录 9 条 `iatu-commit … ref=ok` + `iatu-ready n=9`；原厂另清 9–31 号区域，按 (C)5 / N10 不复刻 【确认】`logs/p1-drv-ipc-iatu-*.log` |
| 握手 | 与 CORE 的真实设备模型（共享 volume；首次 00:50:31Z 构建，最终证据 00:58:46Z 构建 5bb95c70）跑通：请求 → ring info `{0x2223130a,0xc000,lo,hi,0xfe,0x20}` → 响应 0 → 6 个通道切环 → 0xa55 经环 2 进入 (4,0) 早期缓冲；每个链路周期一次（`retry=0`）；transcript 无 `X` 行 【确认】 |
| 测试 | 主线 base：basic / linkdown / gate / topo2 / ringfull / hsdup；原厂内核 + 自写模块：basic / linkdown；主线 debug（KASAN、lockdep、kmemleak、DMA_API_DEBUG）：basic（20 次 remove/rescan）/ linkdown。结果见 §3 |

## 1. 实现要点

- **B1**：BAR0/2/4 内存 BAR 且 ≥ 0x9000 / 0x4000 / 0x8000000，否则 `-ENODEV`；整 BAR 映射；`dma_set_mask` + `dma_set_coherent_mask` 32 位（原厂允许导入表没有 `dma_set_mask_and_coherent`）；DT 节点带 `memory-region` 时 `of_reserved_mem_device_init_by_idx(…, 0)`（原厂 DTB 上 `rmem 1`）；iATU：先对 0–8 号区域 读 CTRL2 / 清 EN / 回读，再按原厂写序写 9 个窗口，最后回读 CTRL2：EN 未置位 `-EIO`（参数 `iatu_strict=1` 默认），全 1 `-ENODEV`；`pci_alloc_irq_vectors(32,32,MSI)`；`pci_save_state`；debugfs `psl_vivian/{stall,info}`；aux `psl_vivian.{ipc,virtio,lq}`。remove：通知 REMOVE → 删 lq → virtio → ipc → 释放向量（未释放的向量 / 提供者槽 WARN）。新增 API：`psl_vivian_link_down/report_link_down`（全 1 读 → 确认后锁存并在 work 里发 `PSL_VIVIAN_EVT_LINK_DOWN`）、`psl_vivian_dma_quiesce/resume`、`psl_vivian_debugfs`。
- **B2a**：5 个 `mbox_controller`（3/3/3/9/3；域 1–3 `txdone_irq`，域 5 `txdone_poll` 1 ms，域 4 只收）；probe 时一次性申请向量 11–28（tx-ack 先、rx 后，13 在握手状态就绪之后）；每个 AP→V 通道一个发送引擎（客户端槽 + 内部槽，一次一笔，内部优先，1 s 总时限 → `-ETIMEDOUT`，完成经 `irq_work` 交给 mailbox 核心）；寄存器模式发送 读 SEND≠1 → DR0..n-1 → SEND=1；内存模式 SEND 0 → 元素 → `dma_wmb` → w → SEND 1；接收（线程化中断）：SEND 必须读到 1 → DR0..6 → SEND=2 → 分发；环：读 w、`w<254` 否则通道损坏、`dma_rmb`、逐元素、`dma_mb`、写 r；n/esz 只用本地常量；(4,2) 首字 0x2223130a 进握手，其他进客户端或 64 条早期缓冲（startup 时按序回放再主动排空一次）；握手完全由中断 + work 驱动，remove 可随时取消。
- **B2b**：probe 绑定 tx (2,1)(2,2)、rx (4,1..8)，域 1/3/5 的 tx 按需绑定；拒绝 (2,0)/(4,0)；按（接收通道，字 0）分发到全部匹配上下文；无匹配缓存 64 条，`PSL_LITEIPC_F_REPLAY` 回放；回调在有序 workqueue 里；域 2 发送等握手（probe 后 120 s 内，或直到握手失败），每通道一笔在途，结果取自 `tx_done`；0x22131309 → 通知链 `SUSPEND_REQ`；debugfs `psl_vivian/liteipc`（状态 + 未匹配消息）、`psl_vivian/liteipc_send`（测试钩子：`<msg_id> [w..]` 发送并等 1.5 s 回复；`wait <msg_id> <ms>`；`burst <n> <msg_id> [w1]`）。

## 2. 与 driver-plan 的偏差 / 新增（全部【推断：设计选择】，理由见代码注释）

1. 寄存器模式接收先检查 SEND == 1：否则视为假 MSI（例 `msi-test`），不写 2、不分发（规格只说"读 DR → 写 2"；原厂会把陈旧 DR 当新消息）。
2. 控制器内部超时报 `-ETIMEDOUT` 而不是 `-ETIME`：mailbox 核心对 `-ETIME` 不 `complete()`，阻塞的发送者会一直等到自己的 `tx_tout`。客户端 `tx_tout` 用 ≥ 1100 ms（plan 写 1000），保证控制器的 1 s 时限先到。tx-ack 硬中断里只记完成，`mbox_chan_txdone` 在紧随其后的 `irq_work` 里调（避免与 `send_data` 的锁嵌套）。
3. 发送 1 s 时限从该笔传输开始计（含等 SEND≠1 与等 tx-ack 两段），不是两段各 1 s。
4. 环满时每 100 ms 再敲一次门铃（SEND 0→1，不加元素）：设备只在门铃时取环，丢过门铃（例 `ipc-stall`）后双方都不会动；只在环满时可见 【确认】ringfull。
5. `psl_vivian_mbox` 解绑而 PCI 设备仍绑定时（rmmod / sysfs unbind），释放环缓冲之前关 BME（`psl_vivian_dma_quiesce`），下次 probe 再开（`psl_vivian_dma_resume`）：否则设备仍在内存模式、持有已释放内存的地址；对模型而言 BME 下→上 = 新链路周期，握手重来 【确认】basic 的 mbox unbind/bind。
6. iATU 回读检查可用模块参数 `iatu_strict=0` 关掉（为没有 iATU 语义的模型桩）；默认开。
7. 增加 15b3:101f 别名（plan："可加，无害"）。
8. 不做：runtime PM / 挂起（编排者决定不在 P3 范围），`pci_driver.shutdown`（N17 截断之后不比较），`/dev/lite-ipc`（plan：留作 B2c）。

## 3. 测试

```
source env.sh                      # bash
drivers/build.sh mainline psl_vivian_pci psl_vivian_mbox psl_liteipc
DEBUG=1 drivers/build.sh mainline psl_vivian_pci psl_vivian_mbox psl_liteipc
drivers/build.sh stock psl_vivian_pci psl_vivian_mbox psl_liteipc
drivers/psl_vivian_pci/test/run-tests.sh base|debug|stock basic|linkdown|gate|topo2|ringfull|hsdup
```
`run-tests.sh` 调 `stock/bringup/run-{mainline,stock}.sh --icount`（确定性配方），写场景文件（设备钩子按 QEMU 虚拟时间触发），payload = `test/payload/run.sh`（每项 `drvipc: PASS|FAIL`，末行 `drvipc: RESULT pass= fail=`），之后用 `iatu-compare.py` 把 iATU 访问与 `logs/p1-drv-ipc-stock-ref.transcript`（原厂栈，同一 QEMU 构建 5bb95c70 / 00:58:46Z）比较。
payload 用静态小程序 `vclock`（`vclock.c`，读 `CNTVCT_EL0/CNTFRQ_EL0`，由 `run-tests.sh` 编出并经 `--payload-bin` 放进 initramfs）按虚拟时间等待场景事件：debug 内核在 icount 下 `/proc/uptime` 比虚拟时钟晚若干秒（KASAN 早期启动按指令计时），按 uptime 等会错过事件【确认】`logs/p1-drv-ipc-debug-basic-uptime-skew.log`（该次 5 项时序检查失败，其余 29 项含 20 次 remove/rescan、kmemleak 0 通过）。

| 模式 | 内容 |
|---|---|
| basic | probe、32 MSI、iATU 回读、向量归属、握手、0xa55 早期缓冲、6 通道切环、`msi-test`（11–28 各 +1）、(2,0) 拒绝、域 1/3 寄存器模式（tx-ack）、域 5 轮询、(2,1)/(2,2) 内存模式、AP stall → `-EBUSY`、设备 `ipc-stall` → 1 s 后 `-ETIMEDOUT`、`suspend`（0x22131309 经环 4 → liteipc 未匹配 + 通知链）、心跳（0x22231003 经环 6 → `wait` 上下文回放 / 投递）、remove/rescan N 次且每个周期重新握手、PCI unbind/bind、mbox unbind（BME 关）/bind（新周期）、rmmod ×3 / 重新加载（`iatu_strict=1`）、kmemleak |
| linkdown | 握手后设备 `link-down` → 发送立即 `-EIO`、B1 锁存 link_down、再发 `-ENODEV`、链路断开时 PCI remove、`link-up` → rescan → 新周期握手、发送恢复 |
| gate | 设备 `hs-delay=20000`：握手前发出的域 2 消息等到握手完成后以内存模式发出 |
| topo2 | basic 在拓扑 2（04:00.0，32 位 BAR 0x10000000 / 0x18010000） |
| ringfull | 设备 `ipc-stall` 期间向环 3 连发 254 条：253 条进环、第 254 条 1 s 后 `-ETIMEDOUT`；stall 解除后（门铃重敲）设备取完 253 条、后续发送正常；设备记录 255 条 `ipc-tx` |
| hsdup | 设备 `hs-retry=1`：握手照常完成（注意：AP 在约 0.5 ms 内就回 ring info，小于 1 ms 的最小重发间隔，所以**没有**真正产生重复请求） |

结果（最终代码、最终 payload，QEMU 共享构建 5bb95c70）【确认】`logs/p1-drv-ipc-<variant>-<mode>.log` + `logs/p1-drv-ipc-iatu-<variant>-<mode>.log`：

| 运行 | 结果 | iATU |
|---|---|---|
| base basic | 34/34 PASS，内核告警 0 | PASS |
| base linkdown | 14/14 | PASS |
| base gate | 7/7（域 2 发送等了约 19.6 s 后以内存模式发出） | PASS |
| base topo2 | 34/34 | PASS |
| base ringfull | 8/8（设备记录 255 条 `ipc-tx`） | PASS |
| base hsdup | 8/8（未产生重复请求，见上） | PASS |
| stock basic（原厂 GKI + 自写未签名模块） | 35/35（含 DT memory-region 挂上） | PASS |
| stock linkdown | 15/15 | PASS |
| debug basic | 34/34，20 次 remove/rescan，24 次握手 | PASS |
| debug linkdown | 14/14 | PASS |

另：握手 / 0xa55 流（`S hs`、`S lipc.0x2223130a`、`S rsc`，去掉 seq）与原厂栈在同一模型上逐行相同；最终 transcript 里除 linkdown 运行的 `X pci link-down-access n=146`（断链期间的 146 次 BAR 访问：一次发送、一次确认读、两次 debugfs info 各 72 次 iATU 读；PCI remove 本身不访问 BAR）外没有 `X` 行【确认】`logs/p1-drv-ipc-{base-basic,base-linkdown,base-ringfull,stock-basic}.transcript`。

### 3.1 debug 内核（KASAN、lockdep、kmemleak、DMA_API_DEBUG）

【确认】`logs/p1-drv-ipc-debug-basic.log`（墙钟 540 s）、`logs/p1-drv-ipc-debug-linkdown.log`（180 s）：basic 34/34、linkdown 14/14；20 次 PCI remove/rescan 全部回来且每个新链路周期都重新握手（设备记录 24 次 `hs state=done`：首次 + 20 + PCI 重绑 + mbox 重绑 + 重新加载）；kmemleak 循环前后 0 个未引用对象；内核日志里 WARNING / BUG / KASAN / lockdep（possible circular、inconsistent lock）/ UBSAN / DMA-API 错误 0 条；transcript 无 `X` 行。

## 4. 未测 / 已知问题

- 未测（模型无对应钩子）：握手被拒（响应字 1 ≠ 0）、设备写越界 w、W0 窗口里多份请求、真正的重复请求。
- 设备 `ipc-stall` 期间的寄存器模式门铃：模型保持 SEND = 1 且不再处理，所以该通道之后的每次发送都在 1 s 后 `-ETIMEDOUT`（原厂同样会卡住）；测试只断言其他通道正常 【确认】basic。
- 早期的意外压力运行（payload 变量冲突导致无限循环）：5266 次 remove/rescan，0 条 WARNING/BUG 【确认】`logs/p1-drv-ipc-base-stress-rescan.log`（已截断）。

## 5. 自查（规格 MUST / 【确认】项逐条对代码）

| 规格条目 | 状态 |
|---|---|
| plan §3.1 BAR 类型与长度检查、整 BAR 映射 | 已实现 |
| plan §3.2 / (C)2 DMA 32 位（流式 + 一致性）、bus master | 已实现（两次调用代替 `dma_set_mask_and_coherent`，后者不在原厂允许导入表） |
| plan §3.3 / (C)4–5 只清并写 9 个区域、写序、base = `pcibios_resource_to_bus`、回读 EN | 已实现；与原厂逐项相同【确认】iatu-compare |
| plan §3.4 / (C)7 恰好 32 个 MSI，否则失败 | 已实现 |
| plan §3.5 `pci_save_state`、3 个 aux 设备 | 已实现 |
| plan §3.6 DT `memory-region` → 专属 CMA | 已实现【确认】stock basic `rmem 1` |
| plan §2 remove 顺序 lq → virtio → (liteipc) → ipc → 释放向量 | 已实现 |
| plan §3 stall + 原子通知链 + debugfs `psl_vivian/stall` | 已实现 |
| plan §3 PM（CPUSS 握手、D3hot） | 未实现：编排者决定 P3 范围外 |
| plan §4.1 5 个控制器、通道数、txdone 方式、域 4 只收 | 已实现（`mbox_controller_register/unregister`，非 devm：便于控制拆除顺序） |
| plan §4.1 向量 probe 时一次申请、startup/shutdown 只改软件状态、13 在状态就绪后 | 已实现 |
| plan §4.1 寄存器模式接收先写 2 再分发、无客户端也写 | 已实现（加 SEND == 1 检查，§2.1） |
| plan §4.1 (4,2) 分流、64 条早期缓冲、startup 回放 + 主动排空 | 已实现【确认】0xa55 早期缓冲 |
| plan §4.1 / (C)2 寄存器模式发送（SEND≠1 → DR → SEND=1；忙则 1 ms 重读 ≤1 s；ack 后不写 SEND）、`send_data` 对暂时性条件返回 0 | 已实现（§2.2–2.3 的错误码 / 计时偏差） |
| plan §4.1 / (C)6 内存模式发送写序 SEND0 → 元素 → `dma_wmb` → w → SEND1；完成用 `irq_work`；环满内部等 ≤1 s | 已实现（加门铃重敲，§2.4） |
| plan §4.1 内存模式接收校验 w<254、`dma_rmb`/`dma_mb`、写回 r；n/esz 只用本地常量 | 已实现（越界 w 未能测试：模型无注入钩子） |
| plan §4.1 / (C)5 握手：分配 0xc000、6 个环头、内部路径在 (2,2) 寄存器模式发 6 字、等 ack 1 s、等响应 10 s、切 6 通道、`mem_ready` | 已实现【确认】与原厂流逐行相同 |
| plan §4.1 握手：ring info 之后的请求只记录；切换后再来的 0x2223130a 忽略；失败留寄存器模式、新请求重来；无不可停止循环 | 已实现（拒绝 / 重复请求未能在模型上触发） |
| plan §4.2 绑定通道、按需绑定域 1/3/5、按（接收通道，字 0）分发、64 条缓存 + 回放、域 2 门控 120 s、线程上下文回调、0x22131309 → 通知链、登记 LITEIPC 槽 | 已实现【确认】gate、suspend、心跳 |
| device-spec §5.2 / (C)1 只做 32 位访问、不写 +0x00…+0x1c | 符合 |
| p1-interfaces 规则 4：`CONFIG_PSL_STOCK_GKI` 只在 `psl_compat.h`、导出名 `psl_` 开头、无受保护导入 | 符合【确认】KMI_STRICT / check_ko |
