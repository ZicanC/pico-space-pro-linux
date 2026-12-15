# P3 修复阶段：验证发现 → 处置 → 证据（key: fix）

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

状态：2026-12-11（05:55–08:50Z）。输入：三份验证报告 `out/p3-reports/{verify-diff,audit-code,faults}.json`。
标记：【确认】= 本任务运行或核对过，证据在 `logs/p3-fix-*.log`、`out/p3/fix/`、`out/p3/{a,b,c}/`；【推断】= 判断。
编号：V = verify-diff，A = audit-code，F = faults（按报告中的顺序）。

---

## 0. 结论

| 项 | 结果 |
|---|---|
| 最终矩阵 | 9 个运行名 × 3 对（a-b、a-c、b-c）= 27 个比较**全部 PASS**（语义，`difftest/compare.sh`）；连关机拆除在内的不截断比较（`tdiff --no-cut`）27/27 IDENTICAL；三种配置每个运行名两次逐字节相同【确认】`logs/p3-fix-summary.log`、`logs/p3-fix-{b,c}-final.log`、§3 |
| 允许清单 | `qemu/test/tdiff-allow.txt` 6 项（1 条 regs、5 条计数），`difftest/userspace-allow.txt` 11 项（只有 lr16 一处），每项带理由与规格引用；b-c 不需要任何一项 |
| 模型 | 新冻结：overlay 树 `ea10d38f…`，二进制 `dbf349d4…`，volume `psl-stageb-qemu`（`qemu/MODEL_VERSION`，`model-version.sh --check` 通过）。全部 qtest（含新 `qtest-vivian-selfdma` 17/17）、svc-unit 163/163、tools-selftest PASS【确认】`logs/p3-fix-qtest-summary.log`（tools-selftest 最后一次单独运行 107/107，`logs/p3-fix-tools-selftest.log`） |
| 驱动 | B1、B2a、B2b、B3、B4、B5 有改动（§1.1）。mainline base / debug、stock 三套都编过（W=1 C=1 WERROR、KMI_STRICT、check_ko、CRC 自检），换输出根重编逐字节相同【确认】`logs/p3-fix-build-*.log` |
| 主要（major）发现 | 11 条：V1、V2、A1、A2、A3、A4、F1 修复；F2 的错误结论撤回并写明不可测的原因；A5 部分处理并写明原因（§4） |
| 新开放项 | O-1：调试内核 abi-disruptive 中 lr18 失败（时序敏感；主要假设是 mdev 异步建节点的测试竞争，未证实，§4 第 9 条）；base 内核矩阵不受影响。（后续：O-1 已关闭 §6；其后出现的 O-2 按规则关闭 §7） |
| 次要（minor）发现 | 全部修复或写明原因（§2） |
| 新测试 | 故障 / 生命周期 19 个运行：b、c 全部通过，a 的 lr16obs 2 个 FAIL 是原厂行为本身（§3.3）；比较规则的变异自测 24/24 符合预期：compare.sh 现在只放过 3 个按设计的变异（M09、M10、M23），验证时放过 15 个【确认】`logs/p3-fix-mutations.log`、`logs/p3-verify-diff-mutations.log` |

---

## 1. 改动总览

### 1.1 驱动（`drivers/**`）
| 模块 | 改动 | 对应发现 |
|---|---|---|
| B1 `psl_vivian_pci` | remove 顺序改为原厂的设备可见顺序：子设备 → `pci_free_irq_vectors`（MSI 关，模型链路周期结束）→ `pci_clear_master` → 再释放子设备期间交回的 DMA 缓冲（"hold"，释放推迟到 MSI/BME 关闭之后） | V2、A3 |
| B1 | DMA 上下文 `psl_vivian_dctx`（每个 struct device 一个，引用计数）：持有设备引用与 DT 保留内存挂接，直到最后一个活得比绑定长的缓冲（被用户映射拿住的 LQ AP 缓冲）释放；同一设备再 probe 时复用，不重复挂接；`psl_vivian_dctx_free(…, dev_visible)` 在链路仍 up 时把缓冲"收养"到 remove 时再释放，`psl_vivian_dctx_reclaim()` 可交还 | A2、A3 |
| B1 | 新增 `.shutdown`：MSI 使能关 + 清 MSI 消息 + BME 关（不拆子设备，不阻塞） | A4、V10 |
| B1 | 探测错误路径统一走 teardown（取消 `link_work`，修 UAF 窗口） | A6 |
| B1 | `psl_vivian_v2phys()`（整段映射必须落在一个 iATU 窗口内） | A7 |
| B1 | `psl_vivian_peek_provider()`（无 device link 的查表，给热路径） | A13 |
| B2a `psl_vivian_mbox` | 握手：ring info 写出后 1 s 无 tx-ack、SEND(2,2) 仍为 1 → 视为仍挂在设备上，继续等（≤ 120 s，期间的请求按"重复"忽略），SEND 变化或迟到的 tx-ack → 等响应；失败时 ring info 仍挂着则记住，设备之后取走时到来的 0x2223130a 当作响应；tx-ack 中断里直接进入 wait-response | F1、A9 |
| B2a | PCI remove 时不再自己关 BME（由 B1 按原厂顺序做）；只有 mbox 单独解绑时才自己关 | V2 |
| B2a | `mem_ready()` / `wait_mem_ready()` 用 peek（不再每次 device_link_add） | A13 |
| B2b `psl_liteipc` | `psl_liteipc_abort(ctx)`（等握手的发送 100 ms 内返回 -ECANCELED）；`psl_liteipc_tx_ready(ctx)` | A8、V1 |
| B3 `psl_vivian_virtio` | 复位写被拒（stall）时先关 BME 再让总线驱动释放 vring / 缓冲；DRIVER_OK 时对 VRB 私有结构做运行时校验（回指 vdev、缓冲几何） | A3、A15 |
| B4 `psl_literpc` | `cdev_device_add` 与名字服务端点创建在同一把 `ctrl_lock` 下（名字服务总是第一个端点） | A11 |
| B5 `psl_litequeue` | probe 后第一次上线：先注册 `/dev/lq`（COPRO 表），AP 实例被 Vivian 接受后再发布 AP 表；之后的上线（debugfs）仍按原厂顺序（先 AP 实例） | V1 |
| B5 | AP 缓冲：同一 PCI 设备内跨 offline/online、aux 解绑/绑定保留并复用（清零），PCI remove 时交 B1 在 MSI/BME 关闭后释放；被映射拿住时通过 dctx 回到原池；新绑定因内存被拿住没建成 AP 实例时，在旧缓冲释放后自动重试 | A2、A3 |
| B5 | offline 先 `psl_liteipc_abort`（不再可能卡 120 s）；AP 表读：名字 → dma_rmb → 字段 → 再核名字；COPRO mmap 用 B1 的 `v2phys`（删本地窗口表）；debugfs `copro_table/ap_table` 改名 `tbl_copro/tbl_ap`；注释去掉原厂内部函数名与二进制常数 | V1、A7、A8、A10、A19、A5 |
| `drivers/build.sh` | mainline 加 `KCFLAGS=-ffile-prefix-map=<build>/=` | V12 |

### 1.2 设备模型（`qemu/overlay/**`）
- `vivian-vspace.c`：AP DMA 地址落在本设备任一已解码 BAR 内 → 拒绝，`X pci dma-drop why=self-bar`（A1）。
- `vivian-ep.c`：BAR2/BAR4 的 MMIO 恢复 QEMU 重入保护（V 空间区域仍绕过，供 BAR→V 内部访问）；`exit` 停所有模块的定时器（新 `*_stop_timers()`，对未 realize 的模块安全）；迁移阻断（无 VMState）（A1、A16、A17）。
- `vivian-vq.c`：`pop_avail` / `push_used` 每次 DMA 后复查 `running` 与 `num`（不再 `% 0`）（A1）。
- 正常运行的 transcript 不变：P3 运行全部在新二进制上重跑，语义结果与旧模型相同（§3）。

### 1.3 比较工具（`qemu/test/**`、`difftest/**`）
| 规则 | 改动 | 发现 |
|---|---|---|
| N13 | 只在重试流（hs、lq、rsc、lipc.*、ipc.*）折叠；块折叠（周期 2–4）只在 hs/rsc；其他流（rpmsg.*、trk、pci、iatu…）不折叠。相同的连续寄存器读到处折叠（轮询，N6） | V3 |
| N12 | 计数进 tnorm `== counts` 段并由 tdiff 比较；允许清单新类 `count <流> <键> side= delta=N[/cycle]`（精确差值、限侧）；a55 msi-retry 的 MSI 11 不计；`--batch-tolerance`（默认关）让依赖批处理的计数（vq0 kick / kick 字、vq0 notify / notify 字、MSI 11）差 max(1, 5 %) 只作信息，供无 icount / -smp 2 的比较用（O-2 起 P3 矩阵也用，且一侧为 0 时不容忍，§7.1） | V4 |
| regs | `--regs info` 仍单独成段，但每个差异都计数，除非允许清单有该侧的 `record` 项；只放行 a 侧的 8 个 `cN.DSET`。侧限定的 record 项只丢"对方没有的"记录 | V5 |
| N5 | seqno 按（AP 地址，时期）计基：a2v 不连续（新进程 / 重新播种 / 重发）开新时期 | V8 |
| U3 | `lq17 online again after N ms` 掩码；被掩的等待值导出，compare.sh §5e 限界：≤ 参考 + 2000 ms 且 < 27000 ms | V6、V7 |
| 启动 | compare.sh 要求 `failed=0` 且模块数 = 该运行的模块表；`payload_rc` 单独成段比较 | V9 |
| 用户态允许清单 | `difftest/uallow.py` + `userspace-allow.txt`（按运行名、文件、侧、可限节、可限 pair） | V2 |
| 矩阵 | 新运行名 `abi-disruptive`、`abi-exhaustive`（lr16、lr19）、`scenario-vendor-sysext`；`difftest/p3-fix.sh` 一次给出语义 / strict / 不截断三种判定 | V2、V13、V10 |

### 1.4 payload / 测试
- `difftest/native/driver-native.c` 第 15 步末尾新增 `step15r`：上线后用新句柄打开 TestQueue、`produce 2`、读 2 个元素；再 `ap-queue ScnApQ` 在重建的 AP 实例里同样读 2 个（V11）。三种变体重编（`qemu/test/p3/build-fix-payload.sh`），`out/p3/a/payload.sha256` 107 个文件。原 `driver.out = vendor.out` 的说法现在改为"去掉 9 行 `step15r` 后 = vendor.out"。
- `qemu/test/p3/build-sysext-payload.sh`：`scenario-vendor-sysext` = scenario-vendor 换成 `system_ext/lib64/{literpc,lite_queue}.so`（V13）。
- `drivers/test/p3/fix/`：运行器 `run-fix.sh` / `queue.sh`（源自 faults 的工具），payload `lr16obs`、`devorder`、`apmap`、`boot`、`ipcstall`，场景文件，`ft` 新子命令 `apmap`。
- `qemu/test/qtest-vivian-selfdma.py`（加入 `run-all.sh`）；`difftest/selftest-mutations.py`（verify-diff 的 24 个变异作为回归）；tools-selftest 新增 3 例、改 6 例。
- `drivers/test/p3/payloads/stack/run.sh`：场景输出比较改为"去掉 step15r 后 = vendor.out"，并检查 step15r 读到 2+2 个元素。

---

## 2. 发现 → 处置 → 证据

### 2.1 verify-diff

| # | 发现（严重度） | 处置 | 证据 |
|---|---|---|---|
| V1 | D6 说法被推翻：(b)(c) 上 `/dev/lq` 不保证早于 `/dev/literpc_ctrl0`（major） | **修复（驱动）**：B5 在 probe 后第一次上线时先注册 `/dev/lq`。现在 b：lq 1.376 s、literpc_ctrl0 2.337 s；c：1.789 s / 2.709 s；三种配置 ENV `devnodes=lq`。新测试 `devorder`（每 1 ms 轮询，`literpc_ctrl0` 一出现就打开 `/dev/lq`，开机与 remove/rescan 后各一次）a/b/c 4/4 PASS。p3-diff 的 D6 说法已改 | `out/p3/{b,c}/scenario-static/serial.log`、`logs/p3-fix-{a,b,c}-devorder.log` |
| V2 | lr16 有原厂对应且不同（major） | (1) `abi-disruptive`、`abi-exhaustive` 进矩阵；(2) **remove 顺序对齐**（驱动 B1/B2a），pci 流现在与原厂逐条相同（4 个链路周期的不截断比较也相同）；(3) lr16 编号差异**按原厂观察解释**：原厂 rescan 后名字服务端点 id 依次为 1、3、2（id 不随通道释放），B4 释放后仍是 0；用户态允许清单 11 项，只覆盖这一处 | `logs/p3-fix-a-lr16obs.log`、`logs/p3-fix-cmp-a-b-abi-disruptive.log`、`tdiff --stream pci` 对 `out/p3/fix/runs/{a,b}-lr16obs` = IDENTICAL |
| V3 | N13 周期 1 折叠作用于所有流（minor） | **修复（工具）**：§1.3 | `logs/p3-fix-mutations.log` M01、M02、M04 FAIL（原 PASS；M03 原来就报） |
| V4 | N12 整个丢掉（minor） | **修复**：计数比较 + 精确允许差值。真实差异只有 D6 的 3 个（a 侧每周期 +1）和 R-6：scenario-vendor 里原厂在接收回调内回答名字查询，下一条消息在同一次回调里被消费，rx 补缓冲 kick 少 1（a 18、b/c 19）；允许清单 2 项限 b 侧、精确差 1，缺 kick 仍然报 | M05–M08 FAIL（原 PASS），`logs/p3-fix-cmp-a-b-scenario-vendor.log` |
| V5 | regs 规则过宽（minor） | **修复**：只放行 a 侧 8 个 DSET（record 项） | M11、M12 FAIL |
| V6 | U3 无界（minor） | **修复**：§5e 限界 | M20、M21 FAIL |
| V7 | lq17 毫秒数未掩（minor） | **修复**：U3 掩码 | `abi-exhaustive` 三对 PASS |
| V8 | N5/N14 计基假失败（minor） | **修复**：按时期计基 | `abi-disruptive` b-c PASS（原假失败） |
| V9 | 启动检查忽略 failed= / payload_rc（minor） | **修复**：§1.3 | M22 FAIL |
| V10 | 所有运行都靠 N17 排除原厂关机拆除（minor） | **修复（驱动）**：B1 `.shutdown`；27 个不截断比较全部 IDENTICAL | `logs/p3-fix-cmp-*-nocut.log` |
| V11 | 第 15 步上线后不读数据（minor） | **修复（payload）**：`step15r` | 9 个 scenario 比较 PASS；`out/p3/*/scenario-static/driver.out` 末 9 行 |
| V12 | mainline 构建不可按路径复现（minor） | **修复**：`-ffile-prefix-map` | 换根重编 7/7 sha256 相同 `logs/p3-fix-build-reproduce-sha.log` |
| V13 | 只跑了 vendor/lib64 那份库（minor） | **修复（测试）**：`scenario-vendor-sysext` 三对 PASS | `logs/p3-fix-cmp-*-scenario-vendor-sysext.log` |

### 2.2 audit-code

| # | 发现 | 处置 | 证据 |
|---|---|---|---|
| A1 | 模型：DMA 写到自己的 BAR，投递中途复位，`% 0`（major） | **修复（模型）**：§1.2 | `logs/p3-fix-qtest-selfdma.log` 17/17（PoC 序列现在得到 `X pci dma-drop why=self-bar`，无 vdev 复位、无 vq-used，之后正常投递仍可用） |
| A2 | B5 AP 缓冲在 B1 释放保留内存后走错分配器（major） | **修复（驱动）**：dctx | `apmap`：c 上拿着映射跨 remove/rescan，32 MiB 池放不下第二个 16 MiB → 新绑定暂无 AP 实例（`cmd_result=-12`）；munmap 后自动重试，AP 实例建在**原地址** 0xbdd00000（旧缓冲确实回到了池里）；二次 rescan 正常；无 Bad page / WARNING。b 19/19、c 19/19 `logs/p3-fix-{b,c}-apmap.log` |
| A3 | 释放 Vivian 仍持有地址的内存前不停 DMA（major，uncertain → 核实属实） | **修复**：PCI remove 的释放推迟到 MSI/BME 关闭后；LQ AP 缓冲 offline / aux 解绑时保留复用；模块卸载时交 B1 收养；virtio 复位被拒时关 BME。VRB 的 rpmsg 缓冲在设备复位之后释放（virtio 语义），不另处理 | 全部生命周期运行（stack 115/115 b、c；`ipcstall`、`apmap`）+ 调试内核（§3.4） |
| A4 | B1 无 `.shutdown`（major） | **修复**：§1.1 | V10 |
| A5 | 洁净室流程偏差（major） | **部分处理，写明原因**：B5 注释里的原厂内部函数名、二进制常数（"375 jiffies at HZ=250"、"499 x 20 ms"）与"原厂 BUG()"说法已删；B3/B4/B5 头部仍如实引用当时用过的 P0 图非 (C) 节（来源真实，不改写）。按 (C)+device-spec 重新推导、清理 driver-plan / device-spec 里的原厂函数名不属本任务路径，需编排者决定（放宽规则或另派洁净作者重写）（§4） | `grep` 结果 `logs/p3-fix-checkpatch.log` 同目录；audit 的字符串检查本身已表明代码里无原厂代码、日志串、偏移 |
| A6 | B1 探测错误路径 UAF | **修复** | 代码；编译 |
| A7 | COPRO mmap 只按 BAR 界 | **修复**：B1 `v2phys` | `stack`、abi lq 用例 |
| A8 | B5 remove 可卡 120 s | **修复**：`psl_liteipc_abort` | `ipcstall` S3（握手 stall 中解绑 1–2 s 完成）29/29 |
| A9 | B2a SMP 竞争（uncertain） | **修复**：中断里进入 wait-response；SENDING + 已取走 → 响应 | `boot` 各相位 |
| A10 | B5 AP 表读序（uncertain） | **修复** | 代码 |
| A11 | B4 ctrl 节点早于名字服务（uncertain） | **修复** | lr16obs：rescan 后名字服务总是 literpc0 |
| A12 | B4 接收队列 / CREATE 无界 | **不改，写明**：与原厂、主线 rpmsg_char 相同；CREATE 实际受 1024 个地址的地址池限制（lr19：第 1025 个 -ENOMEM，三种配置一致） | `abi-exhaustive` 三对 PASS |
| A13 | device_link_add 在热路径 | **修复**：peek | 代码 |
| A14 | 域 5 非法消息报成功 | **不改，写明**：B2b 在进入邮箱核心前已校验 n ∈ 1..7（-EINVAL），经 B2b 不可达；邮箱核心的轮询完成路径无法带错误码 | 代码 |
| A15 | B3 读 VRB 私有结构 | **加运行时校验**；显式传几何属长期项 | b、c 两种 VRB 都通过校验（全部运行） |
| A16 | 模型无 vmsd | **修复**：迁移阻断 | qtest 全过 |
| A17 | 模型 exit 不停定时器 | **修复** | qtest 全过 |
| A18 | 静态分析 | 改动文件重跑 checkpatch --strict：0 错误；3 个警告都是原有的（AVOID_EXTERNS、CONSTANT_COMPARISON、块注释）。coccinelle：基础镜像无 spatch（镜像属编排者）→ 未跑 | `logs/p3-fix-checkpatch.log` |
| A19 | debugfs 名复用 | **修复**：`tbl_copro`、`tbl_ap` | — |
| A20 | P3 不覆盖这些失败面 | **补测试**：selfdma qtest、apmap、boot 各相位、devorder、lr16obs、abi-disruptive/exhaustive 进矩阵。未做：-smp 2 的 b 调试周期（§4） | §3.3 |

### 2.3 faults

| # | 发现 | 处置 | 证据 |
|---|---|---|---|
| F1 | B2a 握手 split-brain（major） | **修复**：§1.1 | 开机 stall 在 1.8/2.6/4.6/6 s（b）、1.8/3.2/5.2/6 s（c）结束：8/8 无干预起来；a 2.6 s 对照 PASS；`ipcstall`（含 S3：stall 期间解绑、stall 中绑定）b、c 各 29/29。4.6 s 例：stall 期间到来的重复请求被忽略，stall 结束后取走 ring info → 响应 → 内存模式 | `logs/p3-fix-{b,c}-boot-bootstall*.log`、`logs/p3-fix-{b,c}-ipcstall-stalloff.log` |
| F2 | lq20 陷阱 / "长 LQ 回复"前提被推翻（major，refuted） | **撤回结论，写明限制**：模型一条消息最多 7 字（28 字节），超长回复在当前线上格式里不可表示；B5 的检查是防御性的、不可达；"原厂对 ≥29 字节回复 BUG()"的注释已删；P3 矩阵一直用 `--no-traps`，lq20 不作为证据。要真正测需给 Vivian 消息加长度字段——规格里没有，洁净室下不能自己发明（§4）。device-spec §16 的更正请求转给规格拥有者 | p3-diff D9 已改 |
| F3 | device-spec §16 说法（unbind/bind 也能恢复） | 规格文本请求（不属本任务路径）；记录于此 | — |
| F4 | COPRO 映射不撤销 | **不改，写明**：与原厂一致（BAR 映射） | faults 报告 |
| F5 | 内存模式下看不见断链 | **不改，写明**：与 device-spec §16、原厂一致 | faults 报告 |
| F6 | `x-ipc-ring-w` 对通道 0 经 sim_ctl 不持久 | **写明**：p3-reference §11.3 | — |
| F7 | mem_boost hung-task（原厂内核线程） | **写明**：P3 运行都在 240 s 内结束；更长的原厂内核 payload 应设 `hung_task_timeout_secs=0` 或白名单 | — |

---

## 3. 运行证据

### 3.1 构建
- 模型：`QEMU_VOLUME=psl-stageb-qemu-p3fix qemu/build-qemu.sh`（克隆自共享 volume），通过后把 src/build/install/state 整体拷进 `psl-stageb-qemu`，两处二进制同为 `dbf349d4…`【确认】`logs/p3-fix-qemu-build.log`、§0。
- 驱动：mainline base / debug、stock 各通过（构建偶发 `make: Clock skew detected`——virtiofs 上新生成文件的 mtime 超前亚毫秒，被 WERROR 计为警告；重试即过，不是代码问题）【确认】`logs/p3-fix-build-{mainline,mainline-debug,stock}.log`。

### 3.2 矩阵（详见 `docs/p3-diff.md` §F）
- (a) `qemu/test/p3/ref-a-run.sh NAME 1|2`，(b) `final-b.sh --log-prefix p3-fix-b`，(c) `final-c.sh --log-prefix p3-fix-c`；判定 `difftest/p3-fix.sh`。
- 9 个运行名：scenario-static、scenario-dl、scenario-vendor、scenario-vendor-sysext、abi-common、cli、scenario-static-topo2、abi-disruptive、abi-exhaustive；另 b、c 的 `stack` 生命周期 115/115。

### 3.3 故障 / 生命周期测试（`drivers/test/p3/fix/`，19 个运行 + O-1 诊断）【确认】`logs/p3-fix-tests-summary.log`
| 运行 | 结果 |
|---|---|
| a/b/c devorder | 4/4 ×3 |
| b/c apmap | 19/19 ×2 |
| b/c lr16obs | 3/3 ×2（a 的 2 个 FAIL 是原厂行为本身：rescan 后 `/dev/literpc0` 不再存在，所以 60 s 内"栈起来"判据不成立，见 V2） |
| b boot bootstall1800/2600/4600/6，c 1800/3200/5200/6，a 2600 | 6/6 ×9 |
| b/c ipcstall stalloff | 29/29 ×2 |
| O-1 诊断（调试内核 bd，另 b 对照）：lr18dbg、lr18full ×2、lr18rep、lr18trace（tracefs 不可用，无结果）、devlag；run-b.sh 复跑 abi-disruptive：dyndbg、again、errno 版 abi-tests、修复前驱动 | 只有 "again"（与矩阵同一配置）复现 lr18 失败，其余全部通过（§4 第 9 条）`logs/p3-fix-bd-*.log`、`logs/p3-fix-bd{x,y,z,old}-*`、`out/p3/fix/dbg/` |

### 3.4 调试内核（b）【确认】`logs/p3-fix-bd-final-debug.log`、`docs/p3-diff.md` §F.4
- 6 个运行名 × 2，逐字节确定；scenario-static、scenario-vendor、cli、abi-common 与 (a) PASS；stack-debug 117/118（lr19 超时，已知），kmemleak 0、DMA-API 0、debug_locks 1。
- abi-disruptive-debug：lr18 create/open 失败（两次相同），见 §4 O-1。

### 3.5 工具自测
- tools-selftest 107/107（50 例）`logs/p3-fix-tools-selftest.log`；compare 自测 9/9 `logs/p3-fix-tools-compare.log`；用户态规范化自测 14/14 `logs/p3-fix-selftest-p3ab.log`；变异 24/24 `logs/p3-fix-mutations.log`。

---

## 4. 已知限制（有原因、未修）

1. **A5 洁净室流程**（2026-12-11 编排者决定：本阶段保留代码，按 README §5 写明边界；上游 / 对外发布前另派只看 (C)+device-spec 的作者重写 B3/B4/B5）：只能清理注释；重新推导 B3/B4/B5、清理 driver-plan / device-spec 中的原厂函数名属规格 / 编排层面。需要编排者二选一：正式放宽"只用 (C) 节"规则，或另派只看 (C)+device-spec 的作者重写这三个模块。代码里没有原厂代码、日志串、偏移（audit 字符串检查）。
2. **F2 超长 LiteQueue 回复**：在 7 字 IPC 消息里不可表示，不可测；B5 的检查保留为防御性代码。
3. **AP 映射跨 PCI remove 的代价**（A2 修复的取舍）：旧缓冲留到 munmap，原厂 DT 池只有 32 MiB，期间新绑定没有 AP 实例（COPRO 队列不受影响）；munmap 后自动补建。原厂是直接释放仍被映射的内存（新实例恰好落在同一地址时"看起来能用"）。另：DMA-API 调试会把"解绑时仍有未释放的分配"报一次（这是设计：缓冲故意比绑定活得长）。
4. **lr16 编号**：不复制原厂"名字服务 id 不随通道释放"的行为（那是 id 泄漏），用允许清单写明（V2）。
5. **R-6 计数允许项**：b 侧多 1 个 vq0 kick（及其 kick 字）在所有运行名上都被放行（允许清单没有按运行名限定的能力）；所以 b/c 多出恰好 1 个 rx 补缓冲 kick 查不出。缺 kick、多 2 个以上、a 侧多都会报。（O-2 起由批处理容差取代，限制改为 §7.2：两个方向各差 1 个批处理通知都查不出。）
6. **未测**：-smp 2 的 b 调试周期（A20）；原厂内核没有调试变体（c 的 KASAN 证据只能间接引用 b）；PM / 挂起（编排决定在 P3 外）；拓扑 1。
7. **驱动单元测试替身**（`drivers/*/test`，P1 时代的 B1 桩快照在别的组件目录里）未随新 B1 API 更新；B3 的 fake 已补 `psl_vivian_dma_quiesce`。P3 的证据是真实模型上的运行，不依赖这些替身。
8. **coccinelle** 未跑（镜像无 spatch）。
9. **开放项 O-1（本阶段新发现，根因未证实）**：调试内核上的 `abi-disruptive` 运行里，lr16（PCI remove/rescan）之后的 lr18 新建/打开端点失败（`not ok 18`，create/open），两次相同。事实【确认】：内核没有任何错误输出（地址池耗尽、VRB idr 冲突、地址冲突都会打印）；失败发生在 `literpc_ctrl0 ready`（40.398 s）与下一个用例 lq02 的内核日志（40.555 s）之间，即不是 5 s 等待超时；同一调试内核上 6 种变体都通过（`--only lr16,lr18`、`--only lr`、`psl_literpc.dyndbg=+p`、只多打印 errno 的 abi-tests 副本、修复前的驱动、lr16 之后由独立程序 `ft eptstep` 逐步新建/打开，每步 errno 0）；stack-debug 里同样的 lr16→lr18 也通过；base 内核 (b)(c) 的矩阵运行都通过；在 icount 下任何改变 initramfs 或命令行的诊断都会移动时序使它消失，拿不到 errno。
   主要假设【推断】：测试环境竞争，不是驱动缺陷。initramfs 没有 devtmpfs，`/dev` 节点由常驻 `mdev -d` 按 uevent 异步创建 / 删除（`initramfs/init` 头注释）；lr16 rescan 后只等 sysfs（`/sys/class/literpc/literpc_ctrl0` 与 ns 子目录），lr18 随后用 `/dev/literpc_ctrl0`、`/dev/literpc1`。mdev 若还在处理 remove 积压，旧 `/dev/literpc1`（lr16 自己的端点，同名）可能刚被删、新节点还没建，open 得到 ENOENT；调试内核里一切更慢，窗口更大。佐证：调试内核 rescan 后 sysfs ctrl0 → ns 子目录相隔 0.27 s（base 0 s）`logs/p3-fix-bd-devlag.log`、`logs/p3-fix-b-devlag.log`。
   证据：`out/p3/b/abi-disruptive-debug/`、`out/p3/fix/dbg/`、`logs/p3-fix-bd-lr18{dbg,full-lr,full-lr15,rep,trace}.log`、`logs/p3-fix-bd{x,y,z,old}-*`。建议（`userspace/` 不属本任务路径）：abi-tests 在 rescan 后与 `ept_new` 里等 `/dev` 节点的 major:minor 与 sysfs `dev` 一致后再打开；然后在调试内核上复跑 `abi-disruptive`。

## 5. 复现
```
source env.sh                                              # bash
qemu/build-qemu.sh && qemu/test/p3/model-version.sh --check
QEMU_VOLUME=psl-stageb-qemu qemu/test/run-all.sh p3-fix-qtest 2
drivers/build.sh mainline && DEBUG=1 drivers/build.sh mainline && drivers/build.sh stock
qemu/test/p3/build-fix-payload.sh                          # driver-native ×3、abi-lr19、sysext、清单
for n in scenario-static scenario-dl scenario-vendor scenario-vendor-sysext abi-common cli \
         scenario-static-topo2 abi-disruptive abi-exhaustive; do
  LOG_PREFIX=p3-fix-a qemu/test/p3/ref-a-run.sh $n 1; LOG_PREFIX=p3-fix-a qemu/test/p3/ref-a-run.sh $n 2; done
drivers/test/p3/final-b.sh --log-prefix p3-fix-b --qemu-volume psl-stageb-qemu --payload-root out/p3/a/payload <names> stack
drivers/test/p3/final-c.sh --log-prefix p3-fix-c --qemu-volume psl-stageb-qemu <names> stack
drivers/test/p3/final-b.sh --variant debug --log-prefix p3-fix-bd --timeout 2400 --payload-root out/p3/a/payload \
  scenario-static scenario-vendor cli abi-common abi-disruptive stack
difftest/p3-fix.sh                                         # → logs/p3-fix-summary.log
drivers/test/p3/fix/build-ft.sh && QEMU_VOLUME=psl-stageb-qemu drivers/test/p3/fix/queue.sh -j 5 \
  "b boot bootstall2600" "c boot bootstall3200" "b apmap" "c apmap" "a devorder" ...   # §3.3
python3 difftest/selftest-mutations.py; python3 qemu/test/tools-selftest/selftest.py
```

---

## 6. O-1 跟进（2026-12-11 09:55–10:45Z，key: o1-fix）

标记同上；本节证据在 `logs/p3-o1-*.log`、`out/p3/o1/`（诊断运行 `out/p3/o1/runs/`、修复前的运行目录与清单 `out/p3/o1/before-fix/`）。

### 6.0 结论
| 项 | 结果 |
|---|---|
| O-1 根因 | **测试侧竞争，不是驱动缺陷**【确认】：调试内核上 lr16 rescan 之后，sysfs 里 `literpc_ctrl0`（`dev` = 244:0）与名字服务 `literpc0` 已经出现，而常驻 `mdev -d` 要在收到 uevent 后 44–72 ms 才 `mknod` 出 `/dev/literpc_ctrl0`；lr18 的第一步 `ept_new` → `lr_create` 在这段时间里打开 `/dev/literpc_ctrl0` 得到 ENOENT（`ept_new` 返回 -2，在任何 ioctl 之前，所以内核没有任何输出）。同一时刻用 sysfs 的设备号 `mknod` 的私有节点打开成功、继续 CREATE / 打开端点也成功 → 内核侧已经就绪（§6.2） |
| 修复 | `userspace/abi-tests/abi-tests.c`（sha256 `5a336b4f…`，二进制 `fe8f3f12…`）：打开新建设备的节点之前等节点出现且 major:minor = sysfs `dev`（≤ 10 s，每 10 ms 查一次）；lr16 在 remove 后等旧节点全部被 mdev 删掉、rescan 后等控制设备与名字服务节点；lr19 提高 RLIMIT_NOFILE 到 2048、不再逐个读 `ept_name` 定位新端点（§6.3）。驱动、设备模型、比较工具未改 |
| 调试内核 | `abi-disruptive-debug` 两次 39 例 **0 not ok**（34 ok + 5 skip），逐字节确定；与 (a) 比较 transcript IDENTICAL，用户态只差 U-1（lr16）。另 `abi-common-debug` 与 (a) PASS；`stack-debug` **118/118**（原 117/118：lr19 现在在调试内核 + icount 下 180 s 内完成，墙钟 752 s，原 1448 s），kmemleak 0、DMA-API 0、debug_locks 1【确认】`logs/p3-o1-bd-final-debug.log`、`logs/p3-o1-cmp-a-bd-*.log` |
| 矩阵 | 只有 abi-* 三个运行名启动的文件变了（§6.4），三种配置各两次复跑：全部 verdict=PASS、逐字节确定，9 个 `abi.results` 与修复前逐字节相同；b、c `stack` 115/115 ×2。`difftest/p3-fix.sh`：语义 **26/27 PASS**，唯一 FAIL 是 **abi-exhaustive a-b 的 N12 计数**（vq0 kick 与 (2,0) kick 字 0x1：a 25 / b 24），其余全部相同（§6.5）——新开放项 **O-2**，处置需比较规则拥有者决定 |

### 6.1 复现（修复前，矩阵同一配方）
`run-b.sh --variant debug --payload-root out/p3/a/payload abi-disruptive`（只换 `--log-prefix p3-o1-repro`、`--out out/p3/o1/repro`）：`not ok 18`（`FAIL (line 1051) r == 0 && ept_open(&e, O_NONBLOCK) >= 0: create/open`），串口正文与 transcript 与矩阵运行 `out/p3/b/abi-disruptive-debug`（04:26Z）逐字节相同【确认】`logs/p3-o1-repro-abi-disruptive-debug.log`、`logs/p3-o1-diag-summary.log` 头。

### 6.2 诊断（只在客体用户态观测）
工具 `userspace/abi-tests/o1diag/`（README 同目录）：由修复前的 abi-tests.c 生成的诊断副本，只有加 `--o1*` 选项才多做事；payload = 冻结的 abi-common payload 只换 `bin/abi-tests`，选项经 `psl.ut.abi` 传入，其余与矩阵配方相同。`--o1trace` 记录 lr16 / lr18 中每次打开前的 `/dev` 节点（lstat）与 sysfs `dev`、errno、`/dev` 与 sysfs 列表，打开失败时用 sysfs 设备号的私有节点再开一次；`--o1watch` 记录全部 uevent（与 `mdev -d` 同一 netlink 组播）与 `/dev` 的 inotify 事件；`--o1early[=imm]` 在 lr16 末尾 / 一看到 sysfs 控制设备回来就做 lr18 的第一步。时钟：CLOCK_MONOTONIC，`/dev/kmsg` 标记表明 printk 时间 ≈ mono + 0.07 s。

| 运行（日志 `logs/p3-o1-diag-<名>.log`） | lr18 | 关键记录（mono 秒） |
|---|---|---|
| `o1trace-debug`（只 trace） | ok | lr16 看到 sysfs `literpc_ctrl0` 回来 40.4347；40.4425 `/dev/literpc_ctrl0` **不存在**、sysfs 244:0（MISMATCH），40.4508 `/dev` 里没有任何 literpc 节点、sysfs 已有 `literpc_ctrl0=244:0 literpc0=244:1`；40.4890 节点已在；lr18 的打开在 40.558（trace 本身把 lr18 推到窗口之后）。端点节点也滞后：`wait_path(/dev/literpc1)` 等了 11 ms |
| `o1watch-debug`（+ 观察进程） | ok | uevent `add …/literpc_ctrl0`（seq 578）40.4891 收到，mdev 的 `CREATE literpc_ctrl0 244:0` 40.5336：**比 uevent 晚 44 ms、比 lr16 看到 sysfs（40.4670）晚 66 ms**；`/dev/lq` 同样 53 ms（38.988 → 39.041）。remove 的 DELETE 在 uevent 后 4–8 ms 内；rescan 时旧节点早已删完（`lr16-after-remove /dev: (no literpc nodes)`），这次没有"旧同名节点"的情形 |
| `o1earlyb`（base 内核，对照） | ok | uevent 4.235865 → `CREATE literpc_ctrl0` 4.235948（0.08 ms）；lr16 4.2397 才看到 sysfs，此时节点早已存在：没有窗口 |
| `o1imm-debug`、`o1immw-debug`（`--o1early=imm`） | ok | 一看到 sysfs 就做 lr18 第一步：`open /dev/literpc_ctrl0 -> -1 No such file or directory`（40.4215 / 40.4934），节点不存在、`/dev` 无 literpc 节点、sysfs `literpc_ctrl0=244:0`；**私有节点 244:0 打开 OK**；`ept_new: CREATE -> -2`（与 lr18 失败时同一返回值）。o1immw 里 mdev 在 40.5287 才建出节点（uevent 40.4568 之后 72 ms） |
| `o1immp-debug`（同上 + `--o1priv=2`） | ok | 同样 ENOENT；改用私有节点后 CREATE 0、端点 `literpc1` 出现、`ept_open` OK——驱动对这一步的全部响应都正常 |
| `o1early-debug`（lr16 末尾探测） | ok | 探测时（40.638）节点已在，全部 OK |
| `o1strace-debug`（strace -f） | ok | strace 下时序整体变慢，不复现；无额外信息 |

【推断】原二进制为什么正好落进窗口：从 lr16 看到 sysfs 到 lr18 打开控制节点之间只有 lr16 的名字服务检查、两个 fork（lr17、lr18），比 mdev 处理 uevent 的 44–72 ms 短；诊断副本多出的 trace（lstat、列表）把打开推后几十毫秒，所以只有"一看到 sysfs 就打开"的探测能稳定撞上。修复阶段 6 种扰动变体都通过也是这个原因：任何改变指令数的扰动都会移动打开时刻相对这个窗口的位置（§4 第 9 条）。原失败运行里 lr18 失败处在 `literpc_ctrl0 ready`（40.398）与 lq02（40.555）之间、无内核输出，与"CREATE 之前的 ENOENT"一致。

### 6.3 修复（`userspace/abi-tests/abi-tests.c`，diff `out/p3/o1/abi-tests-o1-fix.diff`）
- 新 `wait_devnode(devpath, sysdir, 10000)`：节点存在、是字符设备且 `st_rdev` = sysfs `dev` 才返回（每 10 ms 查一次，超时 -ETIMEDOUT）；头注释写明原因（无 devtmpfs、`mdev -d` 异步）。
- `ept_new`：原来只等节点存在（5 s）→ 改为 `wait_devnode`；用于全部新建端点（含 sim_ctl 客户端）。
- lr16：remove 后先等 `/dev/literpc*` 全部消失（mdev 处理完 remove，不会有旧同名节点被当成新设备），rescan 后等 `/dev/literpc_ctrl<N>` 与名字服务节点的 major:minor 与 sysfs 一致；新加的检查只在超时时才输出。U-1 那条检查的表达式文字未改（允许清单按文字匹配，行号用 `\d+`）。
- lr03、lr04、lq17（上线后的 `/dev/lq`）、`after_case`、lq20：同样改用 `wait_devnode`。
- lr19（p2-bringup §4.1 的建议）：`RLIMIT_NOFILE` 软限 < 2048 时提到 2048（只升不降；abi-exhaustive / stack 的 `ulimit -n 4096` 不受影响）；新端点按 id 表定位（最小未用 id → 最大 id + 1 → 退回全扫描），不再每建一个就把全部 `ept_name` 读一遍。
- 通过路径上 TAP 输出不变（没有加任何与时序有关的输出）。无设备自测：`--wait 1` 仍恰好 lr01 / lq01 两项 not ok【确认】`logs/p3-o1-userspace-build.log`。

### 6.4 构建与 payload 快照
- `userspace/build.sh`：BUILD OK；32 个产物里只有 `bin/abi-tests` 与 `payload/abi/bin/abi-tests` 变了，其余 30 个逐字节相同【确认】`logs/p3-o1-userspace-build.log`、`out/p3/o1/before-fix/userspace.sha256` 对 `out/p3/o1/userspace-after.sha256`。
- `scripts/p3-payload.sh rebuild`：107 个文件里 103 个相同；变的是 3 个启动文件 `abi/`、`abi-common/`、`abi-lr19/` 的 `bin/abi-tests` 与说明文件 `BUILDINFO.userspace.txt`。新清单：`payload.sha256` `ba9d56f3…`、`payload-abi-common.sha256` `a374436c…`、`payload-abi-lr19.sha256` `aa5059b7…`，`payload-scenario-vendor-sysext.sha256` 不变（`6d92581a…`）；`check` 150 行通过【确认】`logs/p3-o1-payload-rebuild.log`、`logs/p3-o1-payload-compare.log`。scenario 类与 cli 启动的文件逐字节不变，不需重跑；`stack`（b、c）与 b-debug 也用 abi-tests，一并重跑。

### 6.5 复跑与矩阵
- 复跑（`out/p3/o1/rerun.sh`，日志 `logs/p3-o1-reruns.log`）：(a) `ref-a-run.sh` abi-common / abi-disruptive / abi-exhaustive ×2（`LOG_PREFIX=p3-o1-a`）；(b) `final-b.sh --log-prefix p3-o1-b … abi-common abi-disruptive abi-exhaustive stack`；(c) `final-c.sh --log-prefix p3-o1-c …` 同上；(b-debug) `final-b.sh --variant debug --log-prefix p3-o1-bd --timeout 2400 … abi-disruptive abi-common stack`。全部 verdict=PASS、每个运行名两次逐字节相同【确认】`logs/p3-o1-{b-final,c-final,bd-final-debug}.log`，(a) 的确定性见 `logs/p3-fix-summary.log` 最后一列。
- 用户态结果：9 个 `abi.results` 与修复前逐字节相同；(a) abi-disruptive 的 TAP 除 FAIL 行行号（1040 → 1186）外相同（仍是 U-1 的 lr16）；abi-exhaustive 三种配置 `lr19 1024 endpoints opened before exhaustion`。b、c `stack` 115/115。
- 比较：`difftest/p3-fix.sh` → `logs/p3-fix-summary.log`（副本 `logs/p3-o1-summary.log`；修复阶段的旧版保存为 `logs/p3-o1-prev-p3-fix-summary.log`）：语义 **26/27 PASS**，不截断 26/27 IDENTICAL，strict b-c 9/9 PASS，确定性 27/27。
- **唯一的 FAIL：abi-exhaustive a-b**，只有 N12 计数 `vq0 kick q=0` 与 `ipc.d2c0 kick-word w=[0x1]`：a 25 / b 24（c 25；修复前 a = b = c = 25）；用户态 65 行、ABI 结果、其余 11 个计数与全部 12 个流相同；`tdiff --batch-tolerance` 判 IDENTICAL【确认】`logs/p3-fix-cmp-a-b-abi-exhaustive.log`、`logs/p3-o1-cmp-a-b-abi-exhaustive-batchtol.log`。位置在 lr14（Vivian 经 AP 名字服务查 `abi_nothere`）：修复前 b 先补 rx 缓冲并 kick vq0、再由 B4 的 work item 回答（vq1 kick）；修复后 B4 的回答先进了 (2,0) 邮箱队列，rx 补缓冲的 vq0 kick 排在它后面还没被控制器取走时，下一条消息的补缓冲 kick 被 B3 合并（`psl_vv_notify`："a kick for this vq that the controller has not taken yet covers this one"），两次补缓冲一次 kick【确认】`out/p3/b/abi-exhaustive/abi-exhaustive.transcript` 第 608–639 行对 `out/p3/o1/before-fix/b/abi-exhaustive/`。这是与 R-6 同一机制（名字查询的回答与 rx 补缓冲 kick 谁先），方向相反；随用户态指令数变化的调度结果，不丢通知（合并的 kick 随后送达，之后的消息全部送达）【推断】。允许清单（`qemu/test/tdiff-allow.txt`）与 `compare.sh` 不属本任务路径，未改：需要比较规则拥有者决定，例如给 R-6 的两项补对称的 `side=a delta=1`，或对 vq0 kick / kick 字按运行名放行，或在 icount 运行里也对这两个键用 batch tolerance。
- 比较规则自测在新运行目录上：用户态规范化 14/14 PASS、变异 24/24 符合预期【确认】`logs/p3-o1-selftest-p3ab.log`、`logs/p3-o1-mutations.log`（`logs/p3-fix-mutations.log` 保留修复阶段原文）。
- 调试内核：见 §6.0；`abi-disruptive-debug` 与 (a) 用 `--pair a-bd` 比较只差 U-1（允许清单 U-1 只写了 a-b、a-c）；按 `--pair a-b` 标签应用 U-1 后 PASS【确认】`logs/p3-o1-cmp-a-bd-abi-disruptive.log`、`logs/p3-o1-cmp-a-bd-abi-disruptive-u1.log`。

### 6.6 状态变化
- **O-1 关闭**（§4 第 9 条的假设成立，修法如其建议）。§0、§3.4 与 §4 第 9 条保留原文作历史。
- **O-2（新）**：abi-exhaustive a-b 的 vq0 kick / kick 字计数差 1（批处理，§6.5），待比较规则拥有者决定；不是驱动或测试缺陷【推断】。
- 注意：`run-all.sh` 的 run-a / run-b / run-c 输入戳含 payload 清单与 `out/userspace/bin/abi-tests`，下次 `./run-all.sh` 会重跑这三步（`logs/final-*` 是 finalize 阶段的记录，本节没有改动它们）。

复现：
```
source env.sh                                                         # bash
# 修复前的复现：abi-common payload 的 bin/abi-tests 换回 out/p3/o1/before-fix/abi-tests（0ef97d80…，由 out/p3/o1/abi-tests.c.orig 按原路径重编，与冻结的二进制逐字节相同）后
drivers/test/p3/run-b.sh --variant debug --payload-root out/p3/a/payload --log-prefix p3-o1-repro --out out/p3/o1/repro abi-disruptive
userspace/abi-tests/o1diag/build.sh && out/p3/o1/run-diag.sh o1imm debug $PWD/out/p3/o1/diag/payload --disruptive,--o1trace,--o1early=imm
userspace/build.sh && scripts/p3-payload.sh rebuild
bash out/p3/o1/rerun.sh && difftest/p3-fix.sh
```

---

## 7. O-2（2026-12-11 11:05Z 起，key: o2-close）

标记同上；本节证据在 `logs/p3-o2-*.log`、`out/p3/o2/`（修改前的清单、abi-tests 二进制与运行目录指纹 `out/p3/o2/before/`，修改后的指纹 `out/p3/o2/after/`，比较工具修改前的副本 `out/p3/o2/tools-before/`）。

### 7.0 结论
| 项 | 结果 |
|---|---|
| O-2 处置 | **按规则关闭**（编排者决定，§7.1）：通知批处理计数不属可观测契约（virtio 允许驱动合并 kick / 通知），P3 比较对 §1.3 N12 已定义的批处理类统一用容差 max(1, 5 %)，每个被容忍的差值列为信息行；逐缓冲（vq-used）与逐消息（vq1 kick、ipc-ack、tx-ack MSI…）计数仍精确。R-6 的两项精确允许删除（被取代，`qemu/test/tdiff-allow.txt` 留注释），允许清单 6 → 4 项 |
| 矩阵 | `difftest/p3-fix.sh`：语义 **27/27 PASS**、不截断 **27/27 IDENTICAL**、strict b-c **9/9 PASS**、确定性 **27/27**；用到批处理容差（信息）的 4 对：scenario-vendor a-b、a-c（vq0 kick 与 (2,0) kick 字 0x1：a 18 / b 19，即原 R-6）、abi-exhaustive a-b（a 25 / b 24）、abi-exhaustive b-c（b 24 / c 25）【确认】`logs/p3-fix-summary.log`（副本 `logs/p3-o2-summary.log`，O-1 版保存为 `logs/p3-o2-prev-p3-fix-summary.log`） |
| 自测 | tools-selftest 113/113（53 例，新 3 例）；compare.sh 用例 12 PASS + 1 SKIP（新 4 例；SKIP 见 §7.5）；变异自测 27/27 符合预期（M06、M08 现在按设计放过，新 M25–M27 都被查出）；用户态规范化 14/14【确认】`logs/p3-o2-tools-selftest.log`、`logs/p3-o2-tools-compare.log`、`logs/p3-o2-mutations.log`、`logs/p3-o2-selftest-p3ab.log` |
| o1-check 的同类潜在竞争 | 已关：abi-tests lr16 在 rescan 后另等 `/dev/lq`（§7.3）。用户态重编只有 abi-tests 变；payload 快照只有 abi-* 的 3 个 `bin/abi-tests` 变；abi-* 在 a、b、c 各两次、b、c `stack` 两次、b-debug `abi-disruptive` 两次：全部 verdict=PASS、逐字节确定，`abi.results` 与修改前逐字节相同 |
| 一键复现 | `./run-all.sh` 默认 16 步全部通过（7 分 2 秒，a/b/c 运行目录与组件脚本复跑逐字节相同）；可选 b-debug 12/12 PASS、与 a 比较 5/5 PASS、stack-debug 118/118，faults 与 finalize 相同（§7.6） |

### 7.1 规则（O-2）
- **批处理类**（`qemu/test/tdiff.py` `BATCH_COUNT_RE`，即 §1.3 N12 / V4 定义的那一类，本阶段没有扩大）：`vq0 kick q=0`、`ipc.d2c0 kick-word w=[0x1]`、`w=[0x3]`（vq0 的 kick 字，0x3 = vq0+vq1 合并）、`vq0 notify q=0`、`ipc.d4c0 notify-word w=[0x1]`、`[0x2]`、`[0x3]`、`pci msi v=11`。这些计数取决于 AP 每次中断 / 每次接收回调处理多少事件、以及还没被邮箱控制器取走的 kick 是否覆盖下一次（B3 `psl_vv_notify`），即取决于调度，不取决于协议结果【推断，依据 §6.5 与 R-6 的 transcript】。
- **容差**：差值 ≤ max(1, ⌈5 % × a 侧计数⌉)，而且**两侧都非 0**（新加的护栏：合并只会把多次通知并成更少次，不会把有事件的运行变成零次；0 对 N 一律计数）。目前矩阵里的值：scenario 类 a 18–19 → 容差 1；abi-exhaustive a 25 → 2。
- **仍精确**：批处理类以外的全部计数——`vq0/vq1 vq-used`（逐缓冲）、`vq1 kick` 与 kick 字 0x2（逐消息）、`ipc-ack`、MSI 22（tx-ack）、MSI 13 等；允许清单的 `count` 项（R-2…R-4，按链路周期精确）不变，允许清单项优先于容差。
- **在哪里用**：`difftest/compare.sh` 默认给 tdiff 加 `--batch-tolerance`（语义与 `--strict` 都是；`--exact-counts` 恢复精确）；`difftest/p3-fix.sh` 与 `run-all.sh` compare 步骤的不截断比较（直接调 tdiff）显式加 `--batch-tolerance`。`tdiff.py` 本身默认仍精确（低层工具；14.3 验收脚本自己选）。
- **输出**：tdiff 在第 6 节每个被容忍的差值一行 `count <键>: a N, b M - within the batching tolerance T (info)`，计数汇总写 `N within batching tolerance`；不被容忍的批处理类差异标注 `[batching class, beyond the tolerance T]` 或 `[batching class, but 0 on one side: not tolerated]`。compare.sh 汇总多一行 `batching (info)  K tolerated: <键> a N / b M; …`。p3-fix.sh 与 `run-all.sh` 的矩阵在该对的行下打印 `batching (info): …`（strict / 不截断的被容忍集合与语义不同时另起一行），末行统计用到容差的对数。
- **R-6**：两项 `count … side=b delta=1` 删除；理由与原文以注释留在 `tdiff-allow.txt`（"SUPERSEDED"）。scenario-vendor 的那 1 个 kick 现在作为批处理信息列出（`logs/p3-fix-cmp-a-b-scenario-vendor.log`）。
- 不截断比较里被容忍的几对两侧各多 1（scenario-vendor a 19 / b 20、abi-exhaustive a 26 / b 25…），差值与语义比较相同【确认】`logs/p3-fix-cmp-*-nocut.log`；多出的 1 个在 `__END__` 之后（关机前最后一次补缓冲）【推断】。

### 7.2 盲点（已知限制，取代 §4 第 5 条）
- 批处理类里**差 1 个**（scenario 类）或差 ≤ 5 %（计数大时）的缺失 / 多出查不出：变异 M06（少 1 个 vq0 kick）、M08（少 1 个 MSI 11 + vq0 notify）现在按设计 PASS，并在报告里列为 `batching (info)`。修复阶段只放过 b 侧多 1（R-6），现在两个方向都放过。
- 仍能查出：超出容差（M07 多 5 个 kick → `a 19, b 24 [batching class, beyond the tolerance 1]`；新 M25 少 3 个 kick）；一侧为 0（compare 用例 kick0、tools-selftest e06f）；批处理类以外差 1（M05 ipc-ack、新 M26 少 1 个 vq0 vq-used、新 M27 少 1 个 vq1 kick、e06g、msgkick）【确认】`logs/p3-o2-mutations.log`、`logs/p3-o2-tools-compare.log`、`logs/p3-o2-tools-selftest.log`。
- 真正丢掉的通知不会只表现为计数差：rx kick 丢失会让设备停止投递（后续消息、vq-used 与 rpmsg 流不同），通知丢失会让 AP 不消费（用户态结果与流不同）——这些都精确比较【推断】。

### 7.3 abi-tests：lr16 rescan 后等 `/dev/lq`（o1-check 的潜在竞争）
- o1-check 指出：lr16 rescan 后 lq01 直接 `stat("/dev/lq")`，只是因为 LiteQueue 的 add uevent 早于 `literpc_ctrl0` 的、`mdev -d` 按 FIFO 处理才安全（用旧二进制在加宽的窗口里 lq01 会失败，`logs/p3-o1-check-summary.log` V1d）。
- 修改（`userspace/abi-tests/abi-tests.c`，sha256 `79fc43c9…`，diff `out/p3/o2/abi-tests-o2.diff`，修改前 `5a336b4f…` 即 o1-fix 版）：lr16 在名字服务节点之后，若 LiteQueue 开始时在线（`P.lq`），`wait_devnode("/dev/lq", "/sys/class/misc/lq", 10 s)`，超时才输出 FAIL。通过路径上 TAP 不变；无设备自测仍恰好 lr01 / lq01 两项 not ok【确认】`logs/p3-o2-userspace-build.log`。
- 构建：`userspace/build.sh` BUILD OK；`out/userspace` 里只有 `bin/abi-tests`、`payload/abi/bin/abi-tests`（`fe8f3f12…` → `c3f565f1…`）、`BUILDINFO.txt` 与无设备自测输出（FAIL 行行号）变了【确认】`out/p3/o2/before/userspace.sha256` 对 `out/p3/o2/userspace-after.sha256`。`scripts/p3-payload.sh rebuild`：107 个文件 103 个相同，变的是 `abi/`、`abi-common/`、`abi-lr19/` 的 `bin/abi-tests` 与说明文件 `BUILDINFO.userspace.txt`；新清单 `payload.sha256` `fe18213e…`、`payload-abi-common.sha256` `ccb0c244…`、`payload-abi-lr19.sha256` `c879c8fb…`，sysext 清单不变（`6d92581a…`）【确认】`logs/p3-o2-payload-rebuild.log`、`logs/p3-o2-payload-compare.log`。
- 复跑（`out/p3/o2/rerun.sh`，11:11–11:15Z，`logs/p3-o2-reruns.log`）：(a) abi-common / abi-disruptive / abi-exhaustive ×2（`LOG_PREFIX=p3-o2-a`）；(b)、(c) 同三个 + `stack` ×2（`logs/p3-o2-{b,c}-final.log`，全部 DETERMINISTIC，stack 115/115）；(b-debug) abi-disruptive ×2（`logs/p3-o2-bd-final-debug.log`，DETERMINISTIC，39 例 0 not ok = 34 ok + 5 skip）。与修改前的指纹比：变的只有串口、transcript、`env.txt`（payload 哈希）、`kernel.txt` 与 `abi.tap`（`# info:` 行里的毫秒数），**全部 `abi.results` 逐字节相同**【确认】`logs/p3-o2-rerun-fingerprint.log`。abi-exhaustive a-b 的 vq0 kick 仍是 a 25 / b 24（批处理容差内）。
- b-debug abi-disruptive 与 (a)：`compare.sh --pair a-bd` PASS（transcript IDENTICAL，用户态只差 U-1）【确认】`logs/p3-o2-cmp-a-bd-abi-disruptive.log`；为此 `difftest/userspace-allow.txt` U-1 的 11 项 `pair=` 加上 `a-bd`（同一原厂行为，a 对调试内核上的 b）。

### 7.4 比较工具的改动
| 文件 | 改动 |
|---|---|
| `qemu/test/tdiff.py` | `--batch-tolerance`：一侧为 0 不容忍；不容忍的批处理类差异带原因标注；帮助文字写明类、容差、仍精确的计数与 O-2 |
| `qemu/test/tdiff-allow.txt` | R-6 两项删除（SUPERSEDED 注释），4 项 |
| `difftest/compare.sh` | 默认 `--batch-tolerance`，新选项 `--exact-counts`；第 6 节标题注明规则；汇总 `batching (info)` 行 |
| `difftest/p3-fix.sh` | 不截断比较加 `--batch-tolerance`；矩阵行下的 `batching (info)` 行；末行统计（语义 / 不截断 / strict b-c / 确定性 / 用到容差的对数）；**修正退出码**：原来 `{ …; } \| tee` 里设置的 `fail` 在子 shell 中，脚本总是退出 0，现在用管道左侧的状态 |
| `run-all.sh` | compare 步骤同上（矩阵头注明规则、info 行、detail 统计）；tests 步骤 detail 报 SKIP 数；b-debug 步骤另比较 abi-disruptive（U-1 覆盖 a-bd）、要求 5 个比较都 PASS 且 stack-debug fail=0，detail 不再写"open item O-1" |
| `difftest/userspace-allow.txt` | U-1 的 `pair=` 加 `a-bd` |
| `qemu/test/tools-selftest/` | 新例 e06e（超出容差）、e06f（一侧为 0）、e06g（类外计数精确）；e06c、e06d 说明更新；`run-compare.sh` 新增 `GREP` 检查与 4 个用例（fixtures `batch`、`kick0`、`msgkick`，见 `compare-fixtures/README`） |
| `difftest/selftest-mutations.py` | M06、M08 移入"按设计放过"（附规则）；新 M25（少 3 个 kick）、M26（少 1 个 vq-used）、M27（少 1 个 vq1 kick）；日志附 `batching (info)` 与计数行；`--log` 选项 |

### 7.5 顺带发现并处理
- `run-compare.sh` 的 P1 真实用例 "m0 scenario vs its rerun" 依赖串口日志里指向 `out/userspace/work/` 的 transcript；那是中间产物，finalize 清理（09:10Z，在最后一次 tests 步骤 09:09Z 之后）已删掉它【确认】`logs/final-cleanup.log`；用例因此以 exit 2 失败，会让 run-all 的 tests 步骤失败（之后 tests 步骤一直按输入戳跳过，没暴露；本阶段改了比较工具，戳变了才跑到）。现在显式传 `--transcript-a/-b`，transcript 不在时按已有的 SKIP 规则跳过并写明路径【确认】`logs/p3-o2-tools-compare.log`。
- `p3-fix.sh` 退出码（§7.4）。
- 日志覆盖说明：`difftest/p3-fix.sh` 写固定文件名，§6.5 引用的 `logs/p3-fix-summary.log` 与 `logs/p3-fix-cmp-*.log` 现在是本阶段（O-2 规则）的版本；O-1 时的总表另存为 `logs/p3-o1-summary.log` / `logs/p3-o2-prev-p3-fix-summary.log`，abi-exhaustive a-b 的同一计数差异在精确计数下的报告见 `logs/p3-o2-cmp-a-b-abi-exhaustive-exact.log`（与 O-1 时相同：a 25 / b 24，2 处）。

### 7.6 一键复现（`./run-all.sh`）
- 默认步骤：`./run-all.sh`（不加 `--force`，2026-12-11 11:18:35–11:25:36Z）16 步全部通过，7 分 2 秒：image、kernel、drivers、dtb、p0 UP-TO-DATE；inputs、qemu、ack、payload（按清单校验 150 行）PASS；userspace 重编（abi-tests.c 比 bionic 清单新），9/9 个二进制与冻结 payload 相同；tests 重跑（比较工具变了）12/12 PASS、1553 项检查，compare.sh 用例 12 PASS + 1 SKIP；run-a / run-b / run-c 重跑（payload 清单变了）全部 verdict=PASS、确定，运行目录与 §7.3 的组件脚本复跑**逐字节相同**（a 164/164、b 170/170、c 190/190）；compare：语义 27/27 PASS、不截断 27/27 IDENTICAL、strict b-c 9/9、批处理容差用于 4/27 对（信息），用户态规范化 14/14、变异 27/27【确认】`logs/final-run-all.log`、`logs/final-matrix.log`、`logs/final-{a,b,c}-reproduction.log`、`logs/final-mutations.log`。上一次（finalize）的控制台与总表存为 `logs/final-run-all.2026-12-11T0856Z.log`、`logs/final-summary.2026-12-11T0956Z.log`、`logs/final-matrix.2026-12-11T0908Z.log`。
- 可选步骤：`./run-all.sh --only b-debug,faults,summary --log final-run-all-b-debug`（11:32:33–12:05:38Z，33 分 6 秒）。b-debug（32 分 18 秒）：12/12 verdict=PASS、6/6 确定；与 (a) 比较 scenario-static、scenario-vendor、cli、abi-common、abi-disruptive **5/5 PASS**；stack-debug **118/118**（kmemleak 0、DMA-API 0、debug_locks 1）；abi-disruptive-debug 0 not ok；与 finalize 的 b-debug 运行目录 76/92 个文件相同——不同的 16 个是 abi-common-debug 与 stack-debug 的串口 / transcript / `env.txt` / `kernel.txt` / `abi.tap`（abi-tests 二进制变了），`abi.results` 相同【确认】`logs/final-bd-final-debug.log`、`logs/final-cmp-a-bd-*.log`、`logs/final-bd-reproduction.log`。faults：19 个运行，结果表与 finalize 逐行相同【确认】`logs/final-faults-summary.log`。总表 `logs/final-summary.log`（含可选步骤；"run time" 行是可选步骤那次调用）。
- 磁盘：`S` 1.0 GB（out 529 MB、logs 127 MB、cache 401 MB），主机剩余 40 GiB；docker：volume `psl-stageb-ack` 1.413 GB、`psl-stageb-kbuild` 1.513 GB、`psl-stageb-qemu` 362.8 MB，镜像 `psl-stageb-base:1` 1.77 GB【确认】`logs/final-summary.log` 末行、`du`。本阶段新增的 `out/p3/o2/` 1.5 MB。

### 7.7 状态变化
- **O-2 关闭（按规则）**：不是驱动或测试缺陷；比较规则改为批处理容差（信息），盲点见 §7.2。
- o1-check 的 lq01 潜在竞争已关（§7.3）。
- 剩余开放项（与 README §1 一致）：A5 洁净室边界（上游前重写 B3/B4/B5，README §5）；PM / 挂起不在 P3 范围；`-smp 2` 调试周期未跑；原厂内核无调试变体；coccinelle 未跑；B1 全局 CMA 回退在原厂内核上未测。

复现：
```
source env.sh                                                       # bash
userspace/build.sh && scripts/p3-payload.sh rebuild                 # abi-tests 变，3 个启动文件
bash out/p3/o2/rerun.sh                                             # abi-* ×2（a/b/c）、stack ×2（b/c）、b-debug abi-disruptive ×2
difftest/p3-fix.sh                                                  # → logs/p3-fix-summary.log（27/27）
python3 qemu/test/tools-selftest/selftest.py; qemu/test/tools-selftest/run-compare.sh --log p3-o2-tools-compare
python3 difftest/selftest-mutations.py --log logs/p3-o2-mutations.log
./run-all.sh                                                        # 一键复现
```
