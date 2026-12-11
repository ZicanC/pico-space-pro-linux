# psl_litequeue（B5）与测试控制模块（key: drv-lq）

状态：2026-12-11。依据：`docs/driver-plan.md` §7.1–7.2、`docs/p0-dep-literpc-litequeue.md` 第 II 部分 §5–9 与 (C) LiteQueue 1–10、`docs/device-spec.md` §3.3、§13。洁净室：只按上述规格与主线 6.12.58 源码实现。
标记：【确认】= 有本任务的运行日志（`logs/p1-drv-lq-*.log`）或构建日志；【推断】= 设计选择 / 未运行。

## 1. 模块

| 模块 | 源码 | 目标 | 作用 |
|---|---|---|---|
| `psl_litequeue.ko` | `psl_litequeue.c` | 主线 + 原厂 | aux 驱动 `psl_vivian.lq`；`/dev/lq`（misc，只在上线期间存在）；debugfs `psl_litequeue/{state,info,tbl_copro,tbl_ap}`（P3 修复阶段由 `copro_table/ap_table` 改名），加符号链接 `copro_litequeue -> psl_litequeue`（与原厂同路径）；`test_hooks=1`（仅测试）时另有 `test_copro`、`test_ap`、`test_v2phys` |
| `psl_vivian_testctl.ko` | `psl_vivian_testctl.c` | 主线 + 原厂 | 自写栈的 AP 侧测试控制：debugfs `psl_copro_testctl/stall`（经 B1 `psl_vivian_set_stall()`）。放在本目录是因为 `drivers/build.sh` 只为原厂目标编 `drivers/psl_copro_testctl/` |
| `psl_copro_testctl.ko` | `../psl_copro_testctl/` | 仅原厂 | 原厂栈的测试控制：debugfs `psl_copro_testctl/{stall,remove}`（原厂 copro_pcie 的未签名导出 `copro_pci_set_stall/clear_stall/get_stall/remove_ep`） |

构建：`drivers/build.sh mainline|stock psl_litequeue`（一次产出两个 .ko），`drivers/build.sh stock psl_copro_testctl`。主线 base / debug：W=1 C=1、WERROR、KMI_STRICT=1，0 警告、导入全部可被未签名模块导入【确认】`logs/p1-drv-lq-build-mainline{,-debug}.log`；原厂：`check_ko.py` 3 个模块 0 FAIL【确认】`logs/p1-drv-lq-build-stock.log`。

## 2. 差分第 15 步的 AP 侧旋钮（三种配置路径相同）

| 动作 | (a) 原厂内核 + 原厂模块 | (b)(c) 自写驱动 | 运行器随后等待 |
|---|---|---|---|
| PCIe stall 开 / 关 | `/sys/kernel/debug/psl_copro_testctl/stall` 写 1 / 0（`psl_copro_testctl.ko`） | 同一路径（`psl_vivian_testctl.ko`）；B1 自己的 `psl_vivian/stall` 落地后两者等价 | 状态页 +8 = 1 / 0 |
| LiteQueue 离线 / 上线 | `/sys/kernel/debug/copro_litequeue/state` 写 `offline` / `online`（原厂 debugfs） | 同一路径（符号链接到 `psl_litequeue/state`） | +4 变化；`/dev/lq` 消失 / 出现（上线是异步的） |
| PCI 移除 / 重扫 | `/sys/bus/pci/devices/<bdf>/remove`、`/sys/bus/pci/rescan` | 同左 | — |
| 挂起 `state 0 x` | P3 范围外（SKIP） | 同左 | — |

- stall 读回：两模块都给 `1`/`0`；自写栈无绑定端点时读 `-`、写返回 -ENODEV【确认】`logs/p1-drv-lq-base-basic.log` 的 "removed: testctl stall" 两项。
- `psl_copro_testctl/remove` 调原厂 `copro_pci_remove_ep()`；P0 的 msm_pcie 桩不会真的移除端点，设备停在 stall + 关闭状态，P3 不要用【推断：按 `p0-dep-copro_pcie.md` §5.1】。
- 两套模块不能同时加载（目录同名、绑定同一设备）。

## 3. 已实现的 ABI（与原厂一致的部分全部有测试项）

- ioctl（`_IO('l', 1..5)`，48 字节 `{name[32], u32 e_sz, u32 e_cnt, u64 addr}`）：公共前置顺序 stall → `copy_from_user` → `name[31]=0` → `mutex_lock_interruptible` → PM get/put 包住命令；`0x6c01` → -524；`0x6c02` → 回填三字段并返回 `映射号<<12`（COPRO i → i，AP i → 128+i，未命中 -1/EPERM，回拷失败清 in-use 位并 -1）；`0x6c03` 清 48 字节表项；`0x6c04` 0 / -EINVAL；`0x6c05` 0；其他 -EINVAL；查找先 AP 表后 COPRO 表、32 字节比较（空名字命中第一个空名字项）；COPRO 队列 `e_sz` 非 8 的倍数只打印。无 compat_ioctl / read / write / poll，open/release 无副作用【确认】basic 的 ioctl 段。
- mmap：页偏移 0x12345 → 状态页（`vm_insert_page`，1 页，不受 stall 门控）；队列：stall → -EBUSY，`pgoff >= copro_cnt + ap_cnt` → -EINVAL，长度必须等于 `(e_sz*e_cnt + 0x103f) & 0xfffff000`（32 位运算）否则 -EINVAL；COPRO：按 iATU 参考窗口把 Vivian 地址换成 BAR 物理地址，`pgprot_noncached` + `remap_pfn_range`，找不到窗口 -ENOMEM；AP：`vm_pgoff = (addr − dma_base) >> 12` 后 `dma_mmap_attrs` 整个 16 MiB 缓冲区（越界 -ENXIO）【确认】basic 的 mmap 段。
- 状态页：模块 init 时分配，整个模块生命周期不变；+0 / +4 / +8 内核写（每次写后 `smp_wmb`），+0xc 用户写；上线写 `{0,1,0,0}`；下线先清 +4，再等 +0xc 归零（499 × `msleep(20)`，HZ=250 实测 11.98 s），超时照样下线【确认】basic 的离线 / 上线段。
- AP 实例：先 `psl_liteipc_open(0x22231308)`，再 16 MiB `dma_alloc_attrs`（B1 的 DMA 设备），发 `{0x22231308, lo, hi, 0x400, 0x00800020}`；每次 `psl_liteipc_send`（1 s 发送超时）+ 1.5 s 等回复，发送失败等 500 ms，共 51 次；回复须字 0 = msg_id、字 4 低 4 位 = 1，高 4 位 = 1 才成功；失败则不带 AP 实例上线【确认】`noap-*` 各例：无回复 76.4 s / 51 次、发送失败 25.8 s / 51 次、类型错 / msg_id 错 / 4 字回复都被忽略、结果码 2 → -EIO 不再重试、无 `cma=64M` → -ENOMEM、接口阶段 liteipc 桩 → -ENOSYS。
- 上线 / 下线：aux probe = linkup（排队上线工作）；aux remove = linkdown（下线）；debugfs `state` 写 `online`（异步）/ `offline`（同步）；B1 原子通知链 STALL / UNSTALL → +8。

## 4. 与原厂的偏差（都是有意的）

1. **AP 缓冲区按用户映射计数**：下线时若用户仍映射着 AP 队列，16 MiB 缓冲区延后到最后一个映射解除时才释放（原厂直接释放，旧映射指向已释放内存）。代价：若用户跨 PCI 移除一直映射着 AP 队列，释放发生在 PCI 驱动解绑之后（持有 `get_device`），DMA-API 调试报一次 "device driver has pending DMA allocations while released from device"（WARNING，不是内存错误）【确认】`logs/p1-drv-lq-debug-basic.log`。彻底消除需要在设备移除时撤销用户映射（缺页式映射 + `unmap_mapping_range`），与"AP 队列用 `dma_mmap_attrs`"冲突，本阶段不做。
2. COPRO 映射多查一项：整段映射必须落在 BAR 内，否则 -ENOMEM（原厂只查起始地址在窗口内）。
3. 回复少于 5 字被丢弃（原厂会读到旧的字 4）；多于 7 字在本接口里不可能（`struct psl_ipc_msg`），回调仍防御性拒绝。
4. 回复结果码 ≠ 1 时立刻结束、不再重试（规格未写，见报告 spec_gaps）。
5. 状态页 +0（suspended）只在上线时清 0，从不置 1：PM 不在 P3 范围；每次 ioctl / 队列 mmap 前后对 PCI 设备做 `pm_runtime_get_sync` / `pm_runtime_put`（当前 B1 不用运行时 PM，等于空操作）。
6. stall 只在有绑定实例时检查（无实例 = 不 stall，于是 ioctl 得到"找不到"）；原厂 `copro_pci_get_stall()` 在没有上下文时返回真。
7. COPRO 物理地址用 B1 的 `psl_vivian_v2phys()`（P3 修复阶段起；整段映射必须落在一个 iATU 窗口内，原来本模块的窗口表已删）。
8. misc 设备的父设备是 aux 设备；debugfs 多出 `info`、`test_*`；内核日志文本不同（均属允许差异）。
9. 不提供原厂的 `lq_*` 内核 API（使用者都是原厂模块）。

## 5. 依赖与集成要求

- B1（drv-ipc）：`psl_vivian_region(PSL_VIVIAN_RGN_SH_LITEQUEUE_SM)` 必须返回 BAR4+0x7c0_0000 的映射（≥ 0x1800 字节）；接口阶段的桩返回 -ENOSYS，此时本驱动**不上线**（`test_hooks=1` 才用内存替身）【确认】日志里 `region 19 unavailable (-38)`。B1 必须按参考表编程 iATU（本驱动的窗口表与之相同）。
- B2b（drv-ipc）：`psl_liteipc_open/send/close`；回调在进程上下文；0x22231308 的回复要路由到该上下文。
- 内核命令行要 `cma=64M`（两个内核默认 CMA 都是 16 MiB，16 MiB 连续分配失败 → 不带 AP 实例上线；分配带 `__GFP_NOWARN`，只留驱动自己的一行告警）【确认】`noap-nocma`（`CmaTotal: 16384 kB`，-12）。
- 加载顺序：`psl_vivian_pci`、`psl_vivian_mbox`、`psl_liteipc`、`psl_litequeue`、`psl_vivian_testctl`；`psl_litequeue` 在 liteipc 提供者登记前返回 -EPROBE_DEFER。

## 6. 单元测试（`test/`）

- `test/build-test.sh [base|debug|stock|all]`：用接口阶段 B1/B2 桩的快照（`out/p1-drv-lq/stubs/src`，与 drv-ipc 的进行中版本无关）+ `test/mock_liteipc`（B2b 的测试替身，同名同导出、CRC 与桩一致，扮演 Vivian 回复 0x22231308）+ 本目录驱动，编出 `out/p1-drv-lq/build/<变体>/`、静态测试程序 `out/p1-drv-lq/payload/bin/lq_test`、模块清单。
- `test/run-test.sh [--variant base|debug|stock] CASE`：经 `stock/bringup/run-{mainline,stock}.sh --icount` 跑一次，日志 `logs/p1-drv-lq-<变体>-<CASE>.log`，判定要求 `LQ-TEST: PASS`、`lqtest: done`，以及（debug 内核的 basic 例外）`lqtest: kernel-log problems: 0`。
- 测试驱动方式：`test_hooks=1` 时，B1 桩没有区域 19 → COPRO 表用 256 KiB 内存窗口（Vivian 地址 0x2_13c0_0000 起），`test_copro` / `test_ap` 让测试程序扮演 Vivian 写表项与队列，`test_v2phys` 单独检查参考窗口换算（用真实 BAR 地址）；AP 路径是真实的（16 MiB `dma_alloc_attrs` + mock 回复 + `dma_mmap_attrs`）。
- `basic` 的 113 项：状态页、ioctl 全部命令与错误路径、mmap 各种长度 / 偏移 / 越界、16 个参考窗口换算向量、stall 门控、debugfs 离线 / 上线（含 user_count 等待、旧 fd、旧映射、同一物理页）、PCI remove / rescan（旧 fd 与 AP 映射跨链路周期）、模块卸载 / 重载。`basic-strict` 相同，但 PCI 移除前先解除 AP 映射，并要求内核日志无任何问题行。
- `test/run-all.sh`：构建 + 全矩阵（主线 base 10 例、原厂内核 7 例、主线 debug 2 例）+ 同一例跑两次比较串口日志；汇总 `logs/p1-drv-lq-summary.log`。
- 旋钮测试 `../psl_copro_testctl/test/run-knobs.sh a|b|c`：同一个静态程序 `knob_test` 在三种配置上用**同一组路径**做 stall 开关与 LiteQueue 离线 / 上线，检查状态页 +4 / +8、stall 期间 ioctl -EBUSY、离线时旧 fd -1/EPERM。

## 7. 结果（2026-12-11）

| 运行 | 结果 |
|---|---|
| 主线 base：basic / basic-strict | 113/113、112/112（少"移除后 AP 映射仍有效"一项），内核日志 0 问题行【确认】`logs/p1-drv-lq-base-basic{,-strict}.log` |
| 主线 base：noap-none / badtype / badid / short | 各 11/11；51 次尝试、-110、上线时刻 76.4 s【确认】 |
| 主线 base：noap-fail / sendfail / stub / nocma | 11/11（1 次、-5）、11/11（51 次、-11、25.8 s）、10/10（0 次、-38）、10/10（0 次、-12）【确认】 |
| 原厂 GKI 内核 + 原厂目标构建的同一套模块 | basic 113/113 等 7 例全部通过【确认】`logs/p1-drv-lq-stock-*.log` |
| 主线 debug（KASAN、lockdep、kmemleak、DMA-API debug） | basic-strict 112/112 且内核日志 0 问题行、kmemleak 0；basic 113/113，唯一报告是第 4 节偏差 1 预期的 DMA-API "pending DMA allocations"（测试故意跨 PCI 移除保留 AP 映射）【确认】`logs/p1-drv-lq-debug-basic{,-strict}.log` |
| 旋钮 a（原厂内核 + 13 个原厂 copro 模块 + psl_copro_testctl） | 18/18：原厂 `/dev/lq` 76.2 s 出现（模型不回复建实例命令），stall → +8、ioctl -EBUSY，离线 / 上线（76.7 s）【确认】`logs/p1-drv-lq-knobs-a.log` |
| 旋钮 b（主线 + psl 栈）/ c（原厂内核 + psl 栈） | 18/18 / 18/18【确认】`logs/p1-drv-lq-knobs-{b,c}.log` |

（矩阵的最终数字以 `logs/p1-drv-lq-summary.log` 为准。）

## 8. 自检（driver-plan §7.1 / (C) LiteQueue 逐条）

| 条目 | 状态 |
|---|---|
| 状态页与核心对象在模块 init 分配、跨 aux 解绑 / 链路周期不变；`vm_insert_page` | 符合【确认】basic 的 "same physical state page"、"COPRO mapping survived the link cycle" |
| aux remove = 下线（清 online、`misc_deregister`、释放 AP / COPRO 信息），不释放状态页 | 符合【确认】basic 的 "PCI remove" / "removed:" 各项 |
| fops 只经核心对象（`lq.lock` / `vlock`）访问实例；下线时旧 fd：ioctl -1 / -EINVAL、队列 mmap -EINVAL；重新上线后照常 | 符合【确认】basic 的 "offline, old fd" / "old fd works again" / "old fd after rescan" 各项 |
| 上线：`psl_vivian_get_liteipc()` 未就绪 → -EPROBE_DEFER；16 MiB；5 字请求；字 4 低 4 位 = 1 / 高 4 位 = 1；1.5 s × 51；失败不带 AP 上线；拒绝 ≥ 29 字节回复 | 符合（≥ 29 字节在接口上不可能，仍检查）【确认】noap-* 各例 |
| COPRO 表 = 区域 19 偏移 0，128 × 48，不初始化、只在 0x6c03 写；addr 经参考窗口换算 | 符合；真实 BAR 路径待 B1 区域实现【确认 换算】basic 的 "iATU window" 16 项 /【未运行 真实 BAR】 |
| `/dev/lq` 只在上线期间存在；ioctl 前置顺序；0x6c01..0x6c05 与其他命令的返回值；查找顺序与 32 字节比较 | 符合【确认】basic 的 ioctl 段 |
| mmap：0x12345 状态页；长度恰等于 `round_up(e_sz*e_cnt+0x40, 4096)`；COPRO `pgprot_noncached` + `remap_pfn_range`；AP `dma_mmap_attrs` | 符合【确认】basic 的 mmap 段 |
| 状态页四字语义、`smp_wmb`、上线清 +0xc、下线先清 +4 再等计数 ≤ 约 10 s | 符合（循环与原厂相同：499 × `msleep(20)`，HZ=250 实测 11.98 s）【确认】basic 的 "offline waited for the user count" |
| 读 `wr_idx` 的内核代码须校验 | 本驱动没有读 `wr_idx` 的代码（不提供 `lq_*` API） |
| debugfs `psl_litequeue/state`（必需） | 符合，另有 `copro_litequeue` 同路径符号链接【确认】旋钮 a/b/c |
| stall → ioctl / 队列 mmap -EBUSY，+8 | 符合【确认】basic 的 "stalled:" 各项；状态页 mmap 不门控（按原厂代码偏移推断）【推断】 |

## 7. P3 修复阶段的改动（`docs/p3-fixes.md`）

- 上线：probe 后第一次上线先注册 `/dev/lq`（COPRO 表），AP 实例被接受后再发布 AP 表（`/dev/lq` 早于 `/dev/literpc_ctrl0`，与原厂相同）；debugfs 触发的上线仍先建 AP 实例。
- AP 缓冲：经 B1 的 DMA 上下文分配；同一 PCI 设备内跨 offline/online 与 aux 解绑/绑定保留并复用（清零）；PCI remove 时交 B1 在 MSI/BME 关闭后释放；被映射拿住时在最后一次 munmap 回到原池；新绑定因内存被拿住没建成 AP 实例时，旧缓冲释放后自动重试。§4 第 1 条的 DMA-API 提示仍然存在（设计如此）。
- offline 先 `psl_liteipc_abort()`：等握手的 AP 命令不再能让 offline / remove 卡住。
- AP 表读：名字 → `dma_rmb()` → 字段 → 再核名字。
- 注释里不再出现原厂内部函数名与由二进制推出的常数。
- 单元测试（`test/`）用的是 P1 的 B1 桩快照，没有新 B1 API（`psl_vivian_dctx_*`、`psl_vivian_v2phys`），未随之更新；P3 的证据是真实模型上的运行（`docs/p3-fixes.md` §4 第 7 条）。
