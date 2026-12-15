# P1 接口：设备模型模块拆分、驱动接口、并行开发流程（key: p1-interfaces）

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

状态：2026-12-11。目的：让下一阶段 10 个实现者（设备模型 CORE / VIRTIO / SERVICES 三层 + 驱动 drv-ipc / drv-virtio / drv-literpc / drv-lq 等）**互不改动对方文件**地并行开发。本文是接口契约；行为规格仍以 `device-spec.md`、`driver-plan.md` 为准。
标记：【确认】= 本任务运行过并有日志（`logs/p1-interfaces-*.log`），或直接引自源码；【推断】= 设计选择。

---

## 0. 结论

| 项 | 结果 |
|---|---|
| 设备模型拆分 | `qemu/overlay/hw/misc/vivian/` 按 `device-spec.md` §18 拆成 15 个模块，每模块一个头文件（不透明状态类型 + `_new/_realize/_reset/_free` + 跨模块 API）+ 一个 `.c`；`vivian-types.h` 放前向声明与协议常量 【确认】 |
| 现在就实现的公共部分 | `vivian_msi()`（强制规则 + 模型自管 pending + 过期规则钩子）、config 写观察者、链路状态 / 周期、transcript v2 写入器（行格式、读合并、符号登记、ape 重编号、data/words 格式化）、全部属性（`transcript-config` 默认 off）、钩子分发器（QMP `hook` 属性、场景文件、`echo`/`help`/`msi-test`/`link-down`/`link-up`/`state`）、AP DMA 辅助函数（BME / link-down 检查、`MemTxResult` 检查、定宽索引访问、符号登记 + IOVA 窗口检查）【确认】 |
| 其余模块 | 编译通过的桩：API 返回默认值 / `-ENOSYS`，首次调用记一行 `X model unimplemented mod=… fn=…`；BAR 访问照骨架行为读 0 并记原始行；各模块的钩子命令已按归属注册（回 `unimplemented`）【确认】 |
| 构建 | 默认 volume 增量构建 5.0 s，15 个新文件在 `--enable-werror` 下 0 警告 【确认】`logs/p1-interfaces-qemu-build.log` |
| 并行构建机制 | `build-qemu.sh clone <vol>`（2 s，387 MB）、`QEMU_VOLUME` / `QEMU_OVERLAY`、`build-qemu.sh drop`；两个 volume 并发构建互不影响，同一 volume 并发时第二个被锁拒绝（exit 75）；`run-qemu.sh` 支持 `QEMU_VOLUME` 【确认】`logs/p1-interfaces-clone.log` |
| qtest | `qemu/test/qtestlib.py` + `qtest-skel.py`：默认 volume 119/119、私有 volume（换入 rpmsg mock）129/129，两次运行 transcript 逐字节相同 【确认】`logs/p1-interfaces-qtest.log`、`logs/p1-interfaces-qtest-clone-mock.log` |
| 回归 | 原厂 Image + 13 个原厂模块（P1-0 同一命令，icount `-smp 1`）在新设备上结果与 P1-0 参考一致：copro_pcie probe、`MME=5`、5 域上线、握手 120 s 超时、`psl-init: done: modules ok=13 failed=0`、无 panic；内核日志与参考只差 µs 级时间戳与 `CmaFree` 4 kB 【确认】`logs/p1-interfaces-p10-regress.log` 对比 `logs/critic-emu-p10-icount-a.log` |
| 驱动 | `drivers/include/{psl_vivian,psl_vivian_mbox,psl_liteipc}.h`、`drivers/psl_compat.h`、8 个模块目录（Kbuild + 桩）、`psl_virtio_rpmsg_bus` 为主线 6.12.58 原文件逐字节副本、`drivers/build.sh` 【确认】 |
| 驱动构建 | 主线 base 7/7（`W=1 C=1`、`WERROR=1`、`KMI_STRICT=1`，VRB 副本除外）、主线 debug 7/7、原厂 7/7（`check_ko.py` 0 FAIL，含从原厂 copro_pcie 导入的 testctl）【确认】`logs/p1-interfaces-drivers-{mainline,mainline-debug,stock}.log`；目标防护的 3 个反例全部拒绝 【确认】`logs/p1-interfaces-drivers-negative.log` |
| 主线内核 AUXILIARY_BUS | 构建驱动时 `out/kernel/{base,debug}/config` 已有 `CONFIG_AUXILIARY_BUS=y`（兄弟任务 23:33Z 重建）；桩直接使用 auxiliary bus，`build.sh` 在缺失时直接报错 【确认】 |

---

## 1. 设备模型模块图

文件都在 `qemu/overlay/hw/misc/vivian/`；`meson.build` 已列出全部 `.c`（下一阶段不需要再改它，除非新增文件）。

| 模块 | 文件 | 下阶段归属 | 现状 | 主要依赖 |
|---|---|---|---|---|
| 公共类型 | `vivian-types.h` | CORE | 完成 | — |
| 外壳 | `vivian-ep.{h,c}` | CORE | **实现** | 全部（分发） |
| transcript | `vivian-log.{h,c}` | CORE | **实现** | — |
| 钩子 | `vivian-hooks.{h,c}` | CORE | **实现**（分发器 / 场景 / QMP） | log |
| Vivian 地址空间 + AP DMA | `vivian-vspace.{h,c}` | CORE | DMA 辅助**实现**；容器 / RAM / I/O 登记为桩 | log |
| DW 寄存器堆 + iATU | `vivian-dw.{h,c}` | CORE | 桩（参考窗口表已在） | vspace |
| PL320 邮箱 | `vivian-mbox.{h,c}` | CORE | 桩 | ipc, vspace |
| IPC 引擎 | `vivian-ipc.{h,c}` | CORE | 桩（登记被记录） | mbox, vspace |
| PM | `vivian-pm.{h,c}` | CORE | 桩 | ipc, vspace |
| 资源表 | `vivian-rsc.{h,c}` | VIRTIO | 桩 | ipc, vq, vspace |
| virtqueue | `vivian-vq.{h,c}` | VIRTIO | 桩 | ipc, rpmsg, vspace(DMA) |
| rpmsg | `vivian-rpmsg.{h,c}` | VIRTIO | 桩（端点表被记录）；mock：`mock/vivian-rpmsg-mock.c` | vq |
| LiteRPC | `vivian-literpc.{h,c}` | SERVICES | 桩（名字表被记录） | rpmsg |
| tracking | `vivian-svc-tracking.{h,c}` | SERVICES | 桩 | literpc, lq |
| sim_ctl | `vivian-svc-simctl.{h,c}` | SERVICES | 桩（`state` 已实现） | literpc, hooks |
| LiteQueue | `vivian-lq.{h,c}` | SERVICES | 桩 | ipc, vspace |

realize 顺序（= 通知链注册顺序）：vspace → dw → mbox → ipc → pm → rsc → vq → rpmsg → literpc → lq → tracking → simctl → hooks（最后：加载场景文件）。ep 自己的钩子在模块 realize 之前注册。

---

## 2. 设备模型约定（所有层必须遵守）

### 2.1 上下文与生命周期
- 全部代码在 BQL 下运行：vCPU 的 MMIO / config 回调、复位、`QEMU_CLOCK_VIRTUAL` 定时器、QMP 属性 setter。**禁止**模型线程、主机时钟定时器、模型内加锁【推断：确定性要求，`p1-qemu-build.md` §6.3】。
- 每模块：`X *vivian_x_new(VivianEPState *s)`（instance_init 时，只分配）→ `bool vivian_x_realize(X *, Error **)`（建 MemoryRegion、定时器、注册通知/钩子/msg_id/端点）→ `void vivian_x_reset(X *)`（QEMU 复位）→ `void vivian_x_free(X *)`（finalize；必须能处理"从未 realize"）。
- 跨模块只走头文件里的函数；兄弟模块经 `s->ipc`、`s->rpmsg` 等指针取得（instance_init 起非 NULL）。
- 回调在调用者上下文同步执行，不得无界递归（例：分派里再分派同一条消息）。

### 2.2 链路与通知（`vivian-ep.h`）
- `link = down|up|suspended`，`cycle` 从 1 起每次 down→up 加 1；`up` ⇔ Memory ∧ BME ∧ MSI Enable（且非 D3hot、非 `link-down`）。进入 down 时 ep 自动：丢弃全部模型 pending MSI（`D pci msi v=… deferred-drop why=link`）、删除全部 `ap:*` 符号。
- 通知链（`Notifier`，按注册顺序同步调用）：`vivian_link_notifier_add`（`VivianLinkEvent{old,new,cycle}`；收到 DOWN 的模块必须清掉 §1.1 列的协议状态，保留 Vivian 内存）、`vivian_msi_mask_notifier_add`（`{vector, masked}`，在 pending 补发之后调用；握手触发看 13、0xa55 门控看 11）、`vivian_bar_notifier_add`（BAR 总线地址变化，dw 用来重建别名）。
- `link-down` 钩子：别名禁用（`vivian_dw_set_aliases_enabled`）、所有 BAR 访问读全 1 / 写丢弃（只在 `link-up` 时记一行 `X pci link-down-access n=…`）、MSI 与 DMA 被拒；`link-up` 之后要等配置位经历一次 down→up 才回到 up（新周期）【确认】qtest-skel。

### 2.3 MSI（唯一入口 `vivian_msi(s, v)`）
- 规则（`device-spec.md` §1、§6.5）：MSI 关 / BME 关 / v ≥ 2^MME / link-down → `X pci msi-drop v=… why=msi-off|bme-off|mme|link-down`；被屏蔽 → 模型 pending + `D pci msi v=… pending=1`（**从不**对被屏蔽向量调 `msi_notify`，QEMU 自己的 pending 寄存器保持 0）；D3hot → pending（`d3=1`）；否则 `msi_notify` + `D pci msi v=…`。config 写回调在向量解除屏蔽时补发 `D pci msi v=… deferred=1`。全部【确认】qtest-skel（含 MME=2 时 v=5 被丢弃而 QEMU 不 abort）。
- 过期规则：`vivian_msi_set_expiry(s, v, fn, opaque)`，`fn` 返回原因字符串则丢弃（VIRTIO / CORE 给向量 11 装"环 2 已消费"规则）。
- 其他：`vivian_msi_can_send()`、`vivian_msi_is_masked()`、`vivian_msi_is_pending()`。任何模块都不得直接调 `msi_notify`。

### 2.4 AP DMA（`vivian-vspace.h`，已实现）
- `vivian_dma_read/write(s, addr, buf, len, who)`、`vivian_dma_ld16/32/64`、`vivian_dma_st16/32/64`：BME 关或 link-down → `X pci dma-drop why=…`，返回 false；`MemTxResult` 失败 → `X pci dma-fail addr=<符号> len=… who=… res=…`，返回 false，调用者必须中止当前协议动作。成功不记录。
- 环 / vring 索引一律用定宽函数，且与负载**分开**调用（§6.2）。
- `vivian_dma_register(s, "ap:vring0", addr, size, slot, who)`：登记符号（必须在打印引入它的那行**之前**，N15）+ IOVA 窗口检查（每个 who 一次 `X pci dma-outside-iova`）。

### 2.5 错误码
int 返回：0 / 正数 = 成功；`-EINVAL` 参数错（被调方记 X）、`-ENOENT` 不存在、`-ENOSPC` 满（已记 X）、`-EAGAIN` 当前链路 / 握手状态不允许（不记错）、`-EIO` DMA 失败（已记 X）、`-ENOSYS` 仍是桩（已记 `unimplemented`）。bool 返回同理。详见 `vivian-types.h` 末尾。

### 2.6 transcript v2（`vivian-log.h`，已实现）
- 行：`<seq> <cls> <stream> <event> [k=v ...] [@ns]`；访问行：`<seq> A <stream> R|W <space>+0x<off> <size> 0x<值，2·size 位> [sym=] [val=] [xN]`。文件首行注释为 `# vivian-ep transcript v2: …`。
- 读合并（`transcript-coalesce=on` 默认）：同 stream/space/偏移/宽度/值/sym/val 的连续读合并为一行 `xN`，**在下一条不同的行写出时才落盘**；测试里要看最后一次读，用 qtestlib `flush()` 或关掉该属性【确认】。
- stream 名用 `VIVIAN_STREAM_*` 常量与 `vivian_log_stream_ipc/lipc/rpmsg()`：`pci`、`pci.mask`、`cfg`、`iatu`、`dbi`、`hdma`、`ipc.d<d>c<c>`、`lipc.0x<id8>`、`hs`、`rsc`、`vq0`、`vq1`、`rpmsg.v0x<vaddr>`、`lq`、`pm`、`hook`、`model`。
- 本阶段已用的事件（ep / hooks）：`S pci reset`、`S pci pci-cmd mem= bme=`、`S pci msi-cfg en= mme= addr=its|v2m|0x… data=`、`S pci.mask msi-mask v= m=`、`S pci link state= cycle=`、`D pci msi v= [pending=1|deferred=1|deferred-drop why=]`、`X pci msi-drop`、`S pm pm op=d3hot|d0`、`S hook hook cmd= src= args=`、`S hook hook-done cmd= src= len= reply=`、`S hook scenario lines=`、`X model unimplemented mod= fn=`、`X model mock mod=`、`X model config …`、`X pci dma-*`、`X pci link-down-access n=`。其余事件名 / 键按 `device-spec.md` §14.2，由各层在自己的模块里打印。
- rpmsg 行的规范格式（VIRTIO 实现与 mock 相同）：`S rpmsg.v0x<vaddr> rpmsg dir=a2v src=ape#<k> dst=0x<vaddr> len=<n> data=<hex> [sha=..] raw=0x<ap>[ drop=1]`；`dir=v2a src=0x<vaddr> dst=ape#<k> …`。
- 辅助：`vivian_log_sym_set/del/del_prefix`、`vivian_log_ap_addr()`（登记符号或 `ap:?k`）、`vivian_log_bus_addr()`（`barN+0x…`，ep 维护 `bar0/2/4` 符号）、`vivian_log_ape()`（N4）、`vivian_log_fmt_words()`（`w=[0x..,..]`）、`vivian_log_fmt_data()`（≤256 字节 + `sha=`）、`vivian_log_once()`、`vivian_log_unimpl()`。
- 原始 BAR 行 `A bar0|bar2|bar4 …` 只是桩阶段的占位（`vivian_ep_log_raw`）；实现后各模块用自己的 stream/space 记录。

### 2.7 钩子（`vivian-hooks.h`，已实现）
- 入口：QMP `qom-set <id> hook "<cmd>"`（`qom-get <id> hook` = 最近一次完成的回复）；场景文件 `scenario=<path>`，每行 `<虚拟 ms> <cmd>`（`#` 注释，按时间稳定排序，绝对虚拟时间，复位不重启）；sim_ctl（SERVICES 调 `vivian_hooks_exec(…, VIVIAN_HOOK_SRC_SIMCTL, …)`）。
- 解析：命令词 = 第一个空格之前；args = 其后原样文本。未知 → `unknown`。处理函数必须对 ctx 恰好回复一次（可延后，例 `call`）。copro-sim 的特例（`echo` 无空格 → `unknown`）由 simctl 自己处理。
- 命令词归属（在各自 realize 里注册；桩现在回 `unimplemented`）：hooks `echo help`；ep `msi-test link-down link-up`（已实现）；mbox `ipc-stall`；ipc `heartbeat`；pm `suspend`；rsc `a55-gate`；lq `produce create-queue ap-queue pose lq-reply-len`；literpc `call ns-query-raw`；simctl `state`（已实现）。
- 测试专用钩子以 `x-` 开头，属于注册它的模块。**契约**（实现必须提供，供其他层测试用）：rpmsg `x-rpmsg-a2v <src> <dst> <hex>`、`x-rpmsg-v2a-last`；ipc `x-ipc-force-mem <ap-ringbuf>`、`x-ipc-a2v <dom> <chan> <w0> [..w6]`（见各头文件）。

### 2.8 属性（`VivianConfig`）
`transcript`、`transcript-config`(off)、`transcript-vtime`(off)、`transcript-coalesce`(on)、`msi-per-vector-mask`(on)、`scenario`、`hs-delay`(500)、`hs-retry`(2000；<2000 只记 X 不拒绝，P1-3 场景 B 要用)、`hs-retry-max`(60)、`hs-resp-delay`(10)、`hs-resp-timeout`(1000)、`hs-post-delay`(1000)、`heartbeat`(off)、`a55-gate`(vec11|hs)、`a55-vec11-timeout`(5000)、`rsc-chans`(template|dt)、`svc-addr-tracking`(0x406)、`svc-addr-simctl`(0x410)、`ns-extra`、`pose-producer`(off)、`slam-rate-hz`(100，1..1000)、`vclock-offset`(1e12)、`pm-ack-delay`(20)，以及运行时属性 `hook`。时间单位 ms。realize 校验枚举类字符串，派生 `cfg.a55_gate_hs`、`cfg.rsc_chans_dt`【确认】`-device vivian-ep,help` 输出见 `logs/p1-interfaces-clone.log`。
PCI 外形变化：Subsystem 改为 `1e93:0000`（§1 的选择）、Interrupt Pin 显式 0【确认】qtest-skel。

---

## 3. 各头文件 API 摘要

完整语义见头文件注释（每个函数都有）。这里只列跨层要点。

| 头文件 | 关键 API |
|---|---|
| `vivian-ep.h` | `vivian_msi`、`vivian_msi_set_expiry`、`vivian_link_state/is_up/cycle`、三个 notifier_add、`vivian_bar_addr/container`、`vivian_link_force_down/up`、`vivian_bus_master`、`VivianConfig`、模块指针 |
| `vivian-log.h` | §2.6 |
| `vivian-hooks.h` | `vivian_hooks_register(h, word, fn, opaque, usage)`、`vivian_hooks_exec(h, src, line, done, opaque)`、`vivian_hook_reply/_data/_unimpl`、`vivian_hook_stub` |
| `vivian-vspace.h` | V 地址常量（§4 全表）、`vivian_vspace_root/as`、`vivian_vspace_add_io(va, mr)`（各 I/O 区由其拥有模块创建后登记）、`vivian_vspace_ram_ptr`（服务直接写 Vivian RAM）、`vivian_vspace_read/write`、§2.4 DMA |
| `vivian-dw.h` | `vivian_dw_bar0_read/write`（BAR0 除邮箱外）、`vivian_dw_fallback_read/write`（BAR2/4 未被别名覆盖处）、`vivian_dw_translate`、`vivian_dw_v_to_bar`、`vivian_dw_iatu_ready` + ready notifier（握手触发条件）、`vivian_dw_set_aliases_enabled`、`vivian_dw_ref_window(i)`（参考表常量，已实现） |
| `vivian-mbox.h` | `vivian_mbox_bar0_read/write`（BAR0 0x8000–0x8fff）、PLC 块自建并登记到 vspace、`vivian_mbox_post(c, msg)`（寄存器模式 V→AP FIFO，仅 ipc 用）、`vivian_mbox_set_stall`；门铃判定与 tx-ack 规则写在头文件注释里 |
| `vivian-ipc.h` | `VivianIpcMsg{w[7], n}`；AP→V：`vivian_ipc_register_msgid(id, fn)`、`vivian_ipc_set_kick_handler(chan, fn)`；V→AP：`vivian_ipc_send(c, w, n)`（自动选模式、排队）、`vivian_ipc_notify(word, coalesce)`（(4,0) 原始字，0xa55 / vq 通知）、`vivian_ipc_consumed(c)`、`vivian_ipc_msi_resend(c)`；状态：`vivian_ipc_hs_state`、`vivian_ipc_mem_ready` + ready notifier、`vivian_ipc_ringbuf`；mbox 专用回调 `vivian_ipc_ap_message/ap_mem_doorbell/ap_send0/ap_ack/ring_known` |
| `vivian-pm.h` | `vivian_pm_suspend_request`、`vivian_pm_is_suspended`；D3hot/D0 由 ep 观察并记 `pm op=` |
| `vivian-rsc.h` | 表字段偏移常量、`VivianVdevInfo`、`vivian_rsc_publish/status/vdev_info/peer_rx_chan/peer_tx_chan/a55_path/set_a55_gate_hs` |
| `vivian-vq.h` | `vivian_vq_start(info)`/`stop`/`running`、`vivian_vq_kick(word)`、`vivian_vq_deliver(src, dst, payload, len)`（无 AP 缓冲 → `-EAGAIN`，由 rpmsg 排队）；vq1 消息 → `vivian_rpmsg_rx`，kick 1 → `vivian_rpmsg_tx_ready` |
| `vivian-rpmsg.h` | 传输层与服务层之间的**唯一**接口：`vivian_rpmsg_ept_add(vaddr, name, rx_fn)`、`vivian_rpmsg_send(src, dst, data, len)`（≤1008，FIFO 512）、`vivian_rpmsg_rx`（vq 调）、`vivian_rpmsg_tx_ready`；规范日志行 §2.6；测试钩子 `x-rpmsg-*` |
| `vivian-literpc.h` | `vivian_literpc_server_add(name, vaddr, serve_fn)`（serve 返回回复长度 / 0 / `VIVIAN_LRPC_DEFER`）、`vivian_literpc_reply(token)`、`vivian_literpc_ns_add/lookup`、`vivian_literpc_call(svc, payload, cb)`、`vivian_literpc_ns_query_raw` |
| `vivian-svc-tracking.h` | 命令常量、`vivian_trk_started`、`vivian_trk_property` |
| `vivian-svc-simctl.h` | 只有生命周期；行为：文本命令 → `vivian_hooks_exec(SIMCTL)` → 延后回复 |
| `vivian-lq.h` | `VivianLqInfo`、`vivian_lq_create/lookup/produce/set_tracking/set_pose/ap_queue` |

---

## 4. 层间解耦与独立测试

- **SERVICES 不需要 VIRTIO**：服务只经 `vivian-rpmsg.h` 收发帧。私有 overlay 把 `meson.build` 里的 `'vivian-rpmsg.c'` 换成 `'mock/vivian-rpmsg-mock.c'`，用 QMP 钩子 `x-rpmsg-a2v <src> <dst> <hex>` 注入 AP→V 帧，`x-rpmsg-v2a-last` 或 transcript 里的 `rpmsg dir=v2a` 行读回复。mock 的日志格式就是真实模块的格式，测试在集成后不用改【确认】`logs/p1-interfaces-qtest-clone-mock.log`（mock 生效、`src=ape#1 dst=0x0 raw=0x400 drop=1`）。
- **VIRTIO 依赖 CORE 的两处**：BAR4 → 资源表（需要 dw 翻译 + vspace I/O 登记）和 (4,0)/(2,0) 通道（ipc）。CORE 的建议交付顺序【推断】：M1 = vspace（容器、RAM、`add_io`、vmiss）+ dw（iATU 寄存器、翻译、别名）；M2 = mbox 寄存器模式 + ipc 路由 + `x-ipc-a2v`；M3 = 握手 + 内存模式 + `vivian_ipc_notify` + `x-ipc-force-mem`。在 M1 之前 VIRTIO 可在私有 overlay 里写自己的 mock（只放在 `qemu/wip/virtio/`，不进主 overlay）；M3 之后用 `x-ipc-force-mem` 跳过握手，直接测 0xa55 / vq。
- **CORE 不依赖上层**：上层全是桩时 CORE 的 qtest 只看自己的 stream（`pci`、`iatu`、`ipc.*`、`lipc.*`、`hs`）。
- **qtestlib**（`qemu/test/qtestlib.py`，MIT）：`VivianQTest(transcript=, props=)` 启动固定 QEMU（`-accel qtest`、virt + GICv2 + GICv2m、QMP 套接字）；`enumerate()`、`assign_bars(high=False|True)`（True = 0x80_0000_0000，拓扑 0 的 64 位数值）、`enable(mem, bme)`、`msi_enable(mme, mask)`、`msi_mask()`、`msi_counts()`（经 `irq_intercept_out <gicv2m> sysbus-irq` 精确计数每个向量的投递次数；数据基值 INTID 96）、`msi_qemu_pending()`、`readb..q/writeb..q/memread/memwrite/memset`、`alloc()`（客体 RAM 分配器）、`clock_step()/clock_set()/now()`、`qmp()`、`find_type()`、`hook()/hook_reply()`、`events(cls, stream, event, **kv)`、`flush()`、`wait_for(pred)`；AP 侧协议辅助：`iatu_program_reference()`（按驱动写序写 9 个参考窗口）、`bar_of_v(va)`、`mbox_reg/mbox_addr(dom, chan, 'SEND'|'DRi')`、`ipc_ringbuf_init()`、`ring_of(k)`、`vring_layout()`；`ensure_container(__file__)` 让脚本在主机上直接运行（自动进 docker，`QEMU_VOLUME` 选 volume）；`Checker` 收集 PASS/FAIL。
- 新测试命名：`qemu/test/qtest-vivian-<area>.py`（`device-spec.md` §18），日志 `logs/p1-<layer>-*.log`。

---

## 5. 私有构建流程（每个设备模型实现者）

```
source env.sh                                    # bash
qemu/build-qemu.sh clone psl-stageb-qemu-<layer>  # 一次；约 2 s、387 MB（src+build+install+state）
mkdir -p qemu/wip/<layer> && cp -a qemu/overlay qemu/wip/<layer>/overlay
# 只改自己拥有的文件；需要 mock 时在私有 meson.build 里替换文件名
QEMU_VOLUME=psl-stageb-qemu-<layer> QEMU_OVERLAY=qemu/wip/<layer>/overlay qemu/build-qemu.sh   # 增量 1–5 s
QEMU_VOLUME=psl-stageb-qemu-<layer> python3 qemu/test/qtest-vivian-<area>.py
QEMU_VOLUME=psl-stageb-qemu-<layer> qemu/run-qemu.sh <qemu 参数>   # 带内核的运行
# 合入：只把自己拥有的文件拷回 qemu/overlay/hw/misc/vivian/，然后主构建 + 全部 qtest
cp qemu/wip/<layer>/overlay/hw/misc/vivian/vivian-<mine>.* qemu/overlay/hw/misc/vivian/
qemu/build-qemu.sh && python3 qemu/test/qtest-skel.py
qemu/build-qemu.sh drop psl-stageb-qemu-<layer>  # 阶段结束后删除
```
- 每个 volume 一把锁（`/qemu-build/.lock`）：同一 volume 并发构建时后者 exit 75；不同 volume 并行无干扰【确认】`logs/p1-interfaces-clone.log`（step 5/5b）。`clone` 对源 volume 取共享锁，等待正在进行的默认构建（≤10 min）。
- `QEMU_OVERLAY` 可以是任意主机目录：在 stageb-qemu 之下映射为 `/stageb/...`，否则只读挂到 `/overlay`。patch 始终取 `qemu/patches/`。
- 默认构建日志：默认 volume `logs/qemu-build-last.log`，其他 `logs/qemu-build-last-<volume>.log`（避免并行时互相覆盖）。
- 主 overlay 的合入顺序建议【推断】：CORE 先合（M1/M2/M3），VIRTIO、SERVICES 随后各自合入；合入者负责在合入后跑 `qtest-skel.py` 与自己层的 qtest。磁盘：3 个私有 volume ≈ 1.2 GB，用完即删。

---

## 6. 驱动接口（`S/drivers/`）

### 6.1 模块与绑定
```
psl_vivian_pci (B1)   PCI 1e93:100b，drvdata = struct psl_vivian；建 aux psl_vivian.{ipc,virtio,lq}
psl_vivian_mbox (B2a) aux psl_vivian.ipc；登记槽 MBOX；建 aux psl_vivian.liteipc
psl_liteipc (B2b)     aux psl_vivian.liteipc；psl_vivian_get_mbox()；登记槽 LITEIPC
psl_vivian_virtio(B3) aux psl_vivian.virtio；psl_vivian_get_mbox()
psl_virtio_rpmsg_bus  仅主线：6.12.58 virtio_rpmsg_bus.c 原样 + patches/
psl_literpc (B4)      rpmsg 驱动 "rpmsg_chrdev:A55"（无 .callback）；psl_vivian_from_dev() 查 stall
psl_litequeue (B5)    aux psl_vivian.lq；psl_vivian_get_liteipc()
psl_copro_testctl     仅原厂目标：debugfs psl_copro_testctl/{stall,remove} → 原厂 copro_pcie 的未签名导出
```
- aux 设备一律以 modname `"psl_vivian"` 加入（`__auxiliary_device_add(adev, PSL_VIVIAN_AUX_MODNAME)`），匹配名 `psl_vivian.<name>` 与创建者无关；id = PCI domain<<16 | bus<<8 | devfn。`psl_vivian_aux_create/destroy()` 已实现。
- 发现：`psl_vivian_from_dev(dev)` 沿 parent 链找绑定了 `psl_vivian_pci` 的 PCI 设备（任意上下文）；`psl_vivian_get_mbox(adev)` / `psl_vivian_get_liteipc(adev)` 槽空时返回 `ERR_PTR(-EPROBE_DEFER)`，槽满时加 device link（consumer → provider，`DL_FLAG_AUTOREMOVE_CONSUMER`），驱动核心保证先解绑消费者【推断：主线 device link 语义】。提供者在 probe 末尾登记、remove 开头注销。
- B1 remove 顺序：通知 `PSL_VIVIAN_EVT_REMOVE` → 删 lq → virtio → ipc（liteipc 由 mbox 在自己 remove 时删）。
- 桩现状【确认 编译】：上述绑定 / 发现 / 槽 / device link / aux 创建 / 通知链 / stall 标志 / 向量登记簿 / DMA 封装可用；寄存器、MSI 分配、通道、virtio、字符设备等返回 `-ENOSYS` 或什么都不做。桩**未在 QEMU 里加载过**（本阶段只要求编译）【确认：未运行】。

### 6.2 头文件
| 头文件 | 内容 |
|---|---|
| `include/psl_vivian.h` | ID / 向量号宏、`enum psl_vivian_region_id`（20 项，id 与原厂一致）+ `struct psl_vivian_region{virt, phys, vaddr, size, bar, bar_off}`、`psl_vivian_from_dev/from_adev/pdev/dma_dev`、`psl_vivian_region()`、`psl_vivian_v2virt()`、`psl_vivian_irq_claim(v, vec, owner)`（一个向量一个拥有者，否则 `-EBUSY`）/`irq_release`/`irq`、`psl_vivian_dma_alloc/free`（PCI 设备上 `dma_alloc_attrs`，32 位掩码）、`psl_vivian_stalled/set_stall`、原子通知链（`STALL/UNSTALL/SUSPEND_REQ/REMOVE`）、提供者槽 API、aux 创建 |
| `include/psl_vivian_mbox.h` | 域号 `PSL_IPC_DOM_*`、`struct psl_ipc_msg{u32 n; u32 w[7];}`、msg_id 位段宏、`psl_vivian_mbox_chan(adev, domain, chan)` → `struct mbox_chan *`（客户端随后 `mbox_bind_client`）、`psl_vivian_mbox_mem_ready()`、`psl_vivian_mbox_wait_mem_ready()`；消息生存期规则（发送：直到发送完成；接收：只在回调内有效） |
| `include/psl_liteipc.h` | `psl_liteipc_open(li, msg_id, cb, priv, PSL_LITEIPC_F_REPLAY)`、`close`、`send(ctx, words, n, timeout_ms)`（字 0 必须 = msg_id）、`recv(ctx, msg, timeout)`（cb 为 NULL 时排队）；回调在进程上下文 |
| `psl_compat.h` | 两目标的**唯一**差异：`CONFIG_PSL_STOCK_GKI` 下 `psl_vdev_set_buf_size()` 写 `vdev->buf_size`（并 `static_assert` 原厂结构有该成员）、`PSL_RPMSG_BUS_MODULE`、`PSL_VDEV_CONFIG_BUF_SIZE`、`PSL_TARGET_NAME`；`PSL_VQ_PREMAPPED` 默认 0 |

向量归属【推断：按 `driver-plan.md` §4.1】：11–28 全部归 `psl_vivian_mbox`（向量 11 由它持有、经 (4,0) 通道回调交给 B3）；29–31 不用；`psl_vivian_irq_claim` 强制唯一拥有者。

### 6.3 `drivers/build.sh`
```
drivers/build.sh mainline            # base；DEBUG=1 → debug 变体，输出 out/drivers/mainline-debug/
drivers/build.sh stock
drivers/build.sh mainline psl_liteipc [-- V=1]    # 只编指定模块（依赖须已编过）
```
- 每个模块先暂存到 `out/drivers/.stage/<target>/<module>/`：模块目录 + `include/` + `psl_compat.h` + 生成的 `psl_target.mk` + 按名字顺序打上 `patches/*.patch`（`-p1 -F0`）。`psl_target.mk` 设 `PSL_TARGET`、原厂目标加 `-DCONFIG_PSL_STOCK_GKI=1`，并用 `KERNELRELEASE` 是否含 `android` 交叉核对目标；Kbuild 在缺 `psl_target.mk` 时 `$(error)`【确认】反例 2、3。
- 依赖顺序：pci → mbox → liteipc → (virtio_rpmsg_bus) → virtio → literpc → litequeue → (copro_testctl)；每个模块的 `KBUILD_EXTRA_SYMBOLS` / `--extra-symbols` = 之前所有已编模块的 `Module.symvers`。原厂 testctl 另加由 `out/modbuild/stock-module-exports.tsv` 生成的 `out/drivers/stock/.extsyms/copro_pcie.symvers`（原厂 CRC）。
- 主线：`kernel/build-ext-module.sh <stage> <out> base|debug W=1 C=1`，`WERROR=1 KMI_STRICT=1`（该脚本现已把 `KBUILD_EXTRA_SYMBOLS` 计入允许集合）；`psl_virtio_rpmsg_bus` 用 `KMI_STRICT=0`：它导入原厂受保护的 `rpmsg_ns_register_device`，只在主线加载【确认】日志 `rpmsg_ns_register_device(protected)`。缺 `CONFIG_AUXILIARY_BUS=y` 直接报错。
- 原厂：`stock/modbuild/build-ext-module.sh`，`check.txt` 必须 0 FAIL。
- 结果：主线 base 7 个 .ko（8.3–36.8 kB，导入全部可被未签名模块导入）、debug 7 个、原厂 7 个（imports CRC / kCFI init/exit / this_module 布局全部 OK）【确认】。

---

## 7. 下一阶段的文件归属

| 角色 | 拥有（可写） |
|---|---|
| CORE | `vivian-{types,ep,log,hooks,vspace,dw,mbox,ipc,pm}.{h,c}`、`meson.build`、`Kconfig`；`qemu/test/qtest-vivian-{msi,iatu,mbox}.py`；`qemu/wip/core/` |
| VIRTIO | `vivian-{rsc,vq,rpmsg}.{h,c}`、`mock/vivian-rpmsg-mock.c`；`qemu/test/qtest-vivian-virtio.py`；`qemu/wip/virtio/` |
| SERVICES | `vivian-{literpc,svc-tracking,svc-simctl,lq}.{h,c}`；`qemu/test/qtest-vivian-{literpc,lq}.py`；`qemu/wip/services/` |
| drv-ipc | `drivers/psl_vivian_pci/`、`drivers/psl_vivian_mbox/`、`drivers/psl_liteipc/`、`drivers/include/*.h`、`drivers/psl_compat.h` |
| drv-virtio | `drivers/psl_vivian_virtio/`、`drivers/psl_virtio_rpmsg_bus/`（只改 `patches/`，原文件不动） |
| drv-literpc | `drivers/psl_literpc/` |
| drv-lq | `drivers/psl_litequeue/`、`drivers/psl_copro_testctl/` |
| （待定，建议 CORE 或编排者） | `qemu/build-qemu.sh`、`in-container-build.sh`、`run-qemu.sh`、`qemu/test/qtestlib.py`、`qtest-skel.py`、`drivers/build.sh`、本文 |

规则：
1. 实现者**只能在自己拥有的模块头文件里新增声明**；不得删除或改变已有声明的语义。需要别人头文件里的新函数 → 经编排者向拥有者提出；拥有者新增后再用。
2. 不改别人的 `.c`；mock 只放在自己的 `qemu/wip/<layer>/`（主 overlay 里只有 VIRTIO 拥有的 `mock/vivian-rpmsg-mock.c`，它必须和 `vivian-rpmsg.h` 一起保持同步）。
3. 保留桩阶段已有的外部可观察行为直到实现替换它：钩子命令词、`x-` 测试钩子契约、日志格式、属性名与默认值。
4. 驱动侧：`#ifdef CONFIG_PSL_STOCK_GKI` 只能出现在 `psl_compat.h`；导出名以 `psl_` 开头；不得导入受保护符号（`KMI_STRICT=1` / `check_ko.py` 会拦）。
5. 每次合入后：`qemu/build-qemu.sh`、`python3 qemu/test/qtest-skel.py`、`drivers/build.sh mainline`、`drivers/build.sh stock` 全部通过；证据日志写到自己的前缀下。

---

## 8. 已知问题、偏差与对编排者的建议

1. `qemu/test/qtest-smoke.py`（qemu-build 任务的旧测试）按 transcript **v1** 格式与 `transcript-config` 默认 on 写死了期望，现在必然失败；由 `qtest-skel.py` 取代。建议其拥有者删除或改写；`smoke-test.sh` 的 qtest 用例同理【推断：未运行】。
2. transcript 默认不再记录 cfg 行（N7）；P1-0 的旧 transcript 与新 transcript 不可直接比较（格式 v1 → v2）【确认】。
3. 桩阶段 BAR 访问仍以 `A bar0|bar2|bar4` 原始行记录（读 0），与骨架等价；dw / mbox 实现后改为 `dbi`/`iatu`/`mbx`/`plc.*` 等 space。
4. `drivers/build.sh` 默认日志 `logs/drivers-build-<target>.log` 不带任务前缀；实现者用 `DRV_LOG=logs/<prefix>-….log`。
5. `kernel/build-ext-module.sh` 在本任务进行中被其拥有者更新（KMI 检查计入 `KBUILD_EXTRA_SYMBOLS` 与允许导入表）；`drivers/build.sh` 已按新行为使用 `KMI_STRICT=1`【确认】。
6. 驱动桩没有在 QEMU 里加载；第一次加载测试属于 drv-ipc（B1 的 probe 现在只 enable 设备并建 aux 设备）。
7. 私有 volume 每个约 387 MB；本任务的验证 volume `psl-stageb-qemu-p1if` 已删除。
8. `env.sh` 无需修改。建议 `README.md` 增加一节指向本文（编排者拥有）。

---

## 9. 证据

| 日志 | 内容 |
|---|---|
| `logs/p1-interfaces-qemu-build.log` | 默认 volume 构建（33 个 overlay 文件，0 警告） |
| `logs/p1-interfaces-clone.log` | clone、拒绝非法名、私有 overlay + mock 构建、两 volume 并发、同 volume 锁、clone 上 `run-qemu.sh -device vivian-ep,help` |
| `logs/qemu-build-last-psl-stageb-qemu-p1if.log`、`logs/p1-interfaces-qemu-build-par-*.log` | 私有 volume / 并发构建的完整日志 |
| `logs/p1-interfaces-qtest.log` | qtest-skel 默认 volume，119/119 |
| `logs/p1-interfaces-qtest-clone-mock.log` | qtest-skel 私有 volume + rpmsg mock，129/129 |
| `logs/p1-interfaces-p10-regress.log` | 原厂栈回归（transcript `out/p1-interfaces/p10-icount.transcript`） |
| `logs/p1-interfaces-drivers-{mainline,mainline-debug,stock}.log` | 驱动构建；每模块完整日志在 `out/drivers/<target>/<module>.log` |
| `logs/p1-interfaces-drivers-negative.log` | 目标防护反例 |
