# B6 集成：原厂 `copro_hdma` 与主线 `dw-edma` 在同一模型上的差分（H12）（key: b6-int）

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

范围：阶段 B6 的集成侧记录。三份并行交付物——规格（`docs/b6-hdma-spec.md`）、设备模型（`docs/b6-model.md`）、AP 侧驱动（`docs/b6-driver.md`：主线 `dw-edma` 逐字节副本 `psl_dw_edma` + glue `psl_vivian_hdma` + 客户端 `psl_hdma_test`）——合到一起之后：把两边的测试客户端对齐成**同一份场景表与同一种结果行**，在三种配置上各跑两次，比较用户可见结果与设备级 transcript，补上比较工具对 `hdma` 记录的规范化规则，接进 `run-all.sh`，并查清 B8 的 `b8-c` 偶发不确定性。

标记：【确认】= 有运行日志（路径在同一行）；【推断】= 判断。路径相对 `stageb-qemu/`。
配置：**a** = 原厂 GKI + 原厂模块（含原厂 `copro_hdma.ko`）+ 我们按规格 §3.1 写的 API 客户端；**b** = 主线 6.12.58-stageb + 洁净室栈 + **未改动的主线 `dw-edma`** + glue + dmaengine 客户端；**c** = 原厂 GKI + 同样的洁净室模块（ACK 路线）。

---

## 0. 结论

| 项 | 结果 | 证据 |
|---|---|---|
| 4 个公共运行名 × a / b / c × 2 次（a 另有 `stock-pm`）= 26 次运行 | 26/26 `verdict=PASS`、`payload_rc=0`；每个配置每个运行名两次的**原始 transcript 与用户输出逐字节相同** | `logs/b6-final-run-{a,b,c}.log`、`logs/b6-final-{a,b,c}-determinism.log`、`out/b6/final/{a,b,c}/<运行名>/` |
| 用户可见结果（`hdma-test: RESULT/SUMMARY` + 模型校验行） | `xfer`（75 行）、`conc`（48 行）三配置**逐字节相同**；`errors` 的 a↔主线差异**恰好等于**记录在案的 31 行期望差异（`difftest/b6-expect/errors.a-vs-mainline.diff`），b-c 相同；`align` 的 a↔主线差异作信息（见 §4 F6），b-c 相同 | `logs/b6-final-matrix.log` |
| 设备级 transcript（语义，规则 N20） | `xfer`、`conc`、`errors` 三个运行名 **a-b / a-c / b-c 全部 IDENTICAL**（9/9）；`align` 只有 a↔主线差 20 处（上一个客户端二进制下是 12 处），且**全部是 F6 的那几个用例搬错了字节**（`done` 行的 crc 与模型校验回复），编程序列、长度、计数一条不差 | 同上、`logs/b6-final-cmp-*-{xfer,conc,errors,align}.log` |
| strict 模式（只作信息） | b-c：`xfer`、`errors`、`align` PASS，`conc` 不过——strict 比较的是**全局顺序**，真并发场景里两个配置的交错本来就不同（N20 e 只在语义模式里把它当多重集）。a-b / a-c 的 strict 与 P3 / B8 一样只差已知的 D6（`README.md` §4.2 R-5） | `logs/b6-final-cmp-*-*-strict.log` |
| 没有为 B6 新增任何允许清单项 | `qemu/test/tdiff-allow.txt` 仍是 P3 的 4 项；a-b / a-c 用到的就是那 4 项（启动阶段的 D6 与 iATU 清除循环），b-c 一项都不用 | `logs/b6-final-matrix.log` 头部 |
| 比较的变异自测 | 18/18 符合预期（15 个必须被查出，3 个按 N20 设计放过） | `logs/b6-final-mutations.log` |
| 比较工具自测（新增 6 对合成记录） | tools-selftest 141 项检查 / 67 例全过 | `logs/final-qtest-tools-selftest.log` |
| `b8-c` 偶发不确定性 | **定位到根因并修掉**：`-icount … sleep=off` 下主线循环的虚拟时钟 warp 会在 vCPU 执行片段尚未计入指令计数时发生，使 `QEMU_CLOCK_VIRTUAL` 多跳一段依赖宿主时序的量；客体用 `CLOCK_MONOTONIC` 播种的 LiteRPC 随机 seqno 因此变化，其余一切不变。`qemu/patches/0003-*.patch`（15 行）关掉这个窗口 | §6 |

**F5 裁定（规格 §1）在本阶段的位置**：规格把 F5（"Vivian 写 AP 内存走 iATU 直写还是 HDMA"）裁定为"两条路都在用、按用途分工"，B6 只实现并验证 AP 可观测的那一条（AP 远程编程 HDMA 通道 0–2、引擎执行、完成发 MSI）。本阶段没有新的 F5 证据，也不需要：H12 的全部结论都在这条通路上。

---

## 1. 改动一览

| 文件 | 内容 | 行数 |
|---|---|---|
| `drivers/test/b6/h12/run.sh` | 新：**一份** payload，两种客户端都能驱动（配置 a 用 `psl_copro_hdma_test`，b / c 用 `psl_hdma_test`）；5 个运行名 | 208 |
| `scripts/b6-run.sh` | 新：B6 矩阵的一次运行（`CFG NAME [REP]`），三配置同一份 payload、同样的设备属性；输出按 `difftest/compare.sh` 的目录布局 | 138 |
| `difftest/b6-matrix.sh` | 新：H12 的比较驱动（用户输出 + 语义 transcript + strict 作信息 + `align` 的断言） | 138 |
| `difftest/b6-expect/errors.a-vs-mainline.diff` | 新：`errors` 运行名上 a↔主线**被允许且被记录**的用户输出差异（§4 F3、F4）；实跑差异必须与它逐字节相同 | 31 |
| `difftest/selftest-b6-mutations.py` | 新：18 个注入缺陷用例（§5） | 324 |
| `qemu/test/tnorm.py` | 规则 **N20**（§3） | +约 230 |
| `qemu/test/tools-selftest/cases/{e19,e20,d26,d27,d28,d29}-hdma-*` | 新：6 对合成记录（§5） | — |
| `stock/hdma-test/psl_copro_hdma_test/psl_copro_hdma_test.c` | 对齐：新增 debugfs `run`（与 `psl_hdma_test` 相同的命令与结果行）、`buf=frag`、`off=`、通道忙时按时间上限等待（§2.2） | +约 420 |
| `drivers/psl_hdma_test/psl_hdma_test.c` | 对齐：`buf=frag`、`off=`、INFO 行加 `a64=`；另修掉 §4 F8（通道等待不能把 `dma_request_channel()` 当 `wait_event` 的条件） | +约 100 |
| `run-all.sh` | 默认步骤 `b6-build`、`b6-a`、`b6-b`、`b6-c`、`b6-compare`，可选 `b6-debug`；总表加 B6 矩阵 | +约 150 |
| `qemu/patches/0003-icount-no-warp-while-a-vcpu-slice-is-unaccounted.patch` | 新：§6 的修复（**不改设备模型**） | 95 |
| `qemu/MODEL_VERSION` | 重新冻结（overlay 未变，二进制因上面的补丁变了） | — |

**没有改设备模型**（`qemu/overlay/` 40 个文件、`overlay_tree_sha256=9b980a50…` 与 B6 模型作者冻结时相同），**没有改驱动与 glue**（`psl_dw_edma`、`psl_vivian_hdma` 一行未动），只改了两个**测试客户端**和比较 / 编排侧。

---

## 2. 矩阵怎么跑

```
scripts/b6-run.sh a|b|c|bd NAME [1|2]        # 一次运行 -> out/b6/final/<配置>/<NAME>/[rerun/]
difftest/b6-matrix.sh                        # 比较（logs/b6-final-matrix.log）
./run-all.sh --only b6-build,b6-a,b6-b,b6-c,b6-compare
./run-all.sh --with-b6-debug --only b6-debug # 可选：调试内核
```

### 2.1 运行名与场景

| 运行名 | 覆盖的规格场景 | 内容 | 比较要求 |
|---|---|---|---|
| `xfer` | H2、H3、H4、H5、H6、H7、H13 | 单段双向、模型预置内容的读出、`vmalloc` 多段 64 KiB、**1400 个互不相邻的页**（> `ll_max` 1364 → 两个 chunk）、长度 1 / 4097 / 1 MiB、同通道连续 16 轮、指定通道 0/1/2、双向并发、4 作业抢 3 通道；6 处模型侧 CRC 校验 | 用户输出与语义 transcript **必须三配置相同** |
| `conc` | H6、H7（真并发） | 同上的并发部分，但设备属性 `hdma-delay-us=2000`：完成在门铃后 2 ms（虚拟时间）才送达，所以 6 个通道真的同时在飞；另加 6 作业 × 2 轮的双向 `loop` | 同上（通道归属按 N20 e 规范化） |
| `errors` | H8、H9 + 不可达 V 地址 | 注入中止（读、写方向各一次）、紧接着同通道再跑一次、Vivian 侧地址落在 V RAM 之外、**完成 MSI 推迟到 600 s**（= 丢中断）后在同通道 / 另一通道 / 另一方向各跑一次 | 用户输出差异必须等于 `difftest/b6-expect/errors.a-vs-mainline.diff`；transcript a-b / a-c / b-c 实测 IDENTICAL |
| `align` | 规格 U11（对齐 / 长度要求） | 5 × 5 的 (长度, 缓冲内偏移) 扫描 + 一个 `vmalloc` 用例，每个用例都用模型 CRC 核对 Vivian 侧 | 主线侧 26/26 必须全对；a 侧按 §4 F6 作信息，但**页对齐的用例必须全对** |
| `stock-pm` | H10、H11（只有配置 a 有这些接口） | `psl_copro_testctl` 的 stall 门禁；模型钩子 `suspend` 触发的挂起 / 恢复；PCI remove / rescan 的链路周期 | 单配置，不参与差分 |

### 2.2 两个客户端怎么对齐（规格 §6 的"同一份场景列表"）

`docs/b6-driver.md` §1 已经约定了结果行格式与图案 / CRC 的定义，但两个客户端的**入口**不同（原厂侧是 `id= op= dir=1|2 …`，主线侧是 `tag= job= iter= dir=h2d|d2h …`）。集成时把原厂侧客户端补了一个 debugfs 入口 `run`，接受**与 `psl_hdma_test` 完全相同的命令与键**（`h2d`/`d2h`/`loop`/`mix`，`tag len count jobs chan buf off remote seed verify`），并输出**完全相同的 `hdma-test: RESULT / SUMMARY` 行**，于是同一份 payload 能驱动两边。原有的 `cmd` 入口（`xfer`/`seg`/`par`/`raw` 与布局探针）保留不动。

三处必须说明的对齐决定：

1. **`status` 的取值**。主线侧能区分 `ok` / `aborted` / `timeout` / `error:<errno>`；原厂 API 只有返回值，中止与丢中断都返回 0（§4 F3、F4），所以原厂侧只会输出 `ok` 或 `error:<errno>`。**这正是要比较的差异**，不做任何掩盖：`errors` 运行名的期望差异文件就是这件事的全部内容。
2. **通道忙时谁等**。原厂 API 没有排队：一个方向的 3 个通道都在用时直接以 `-EIO` 失败（内核日志 `failed to get [n] channel`），而 dmaengine 客户端会在等待队列上等。为了让比较针对**引擎**而不是"谁愿意等"，原厂侧客户端在 `-EIO` 时按与 dmaengine 客户端相同的预算（5000 ms 客体时间，`jiffies` 上限 + `usleep_range`）重试，重试次数只进不参与比较的 `INFO` 行；别的错误（stall、丢中断之后废掉的通道）原样上报。没有这一条时 `conc` 的 a 侧会有 6 行 `error:-5`（实测），而那是客户端差异，不是引擎差异。
3. **多 chunk 怎么构造**。`psl_hdma_test` 原来的 `seg=` 把一块 `kmalloc` 缓冲切成 N 字节的散列段；原厂侧的缓冲是由原厂模块自己映射的，没有等价开关。于是两边都加了 `buf=frag`：按页分配、**保证相邻两页物理上不相邻**，再 `vmap` 起来——无论哪一层映射代码怎么合并，每页都是一个散列表项。`len=5734400`（1400 页）在两边都稳定产生 1400 个数据元素 = 两个 chunk【确认】`out/b6/final/{a,b,c}/xfer/`。

`INFO` 行不参与比较（`chan=`、`segs=`、`a64=`、`retries=` 依赖具体实现与调度）。

---

## 3. 比较规则：N20（`qemu/test/tnorm.py`）

B6 之前 `hdma` 区的 AP 访问走 N7 的"只存储寄存器"汇总（只比每个寄存器的读写**次数**）。引擎有了语义之后这远远不够：要比的是**每次传输的编程序列**。N20 把这一块改成按通道 / 方向的记录流。

### 3.1 记录怎么构造

| 原始记录 | 规范化之后 |
|---|---|
| `A hdma R\|W hdma+0x<off> …` | 流 `hdma.ch<n>.<wr\|rd>` 里的一条 `A W\|R ch= dir= <寄存器名> <值>`（寄存器名取主线 `struct dw_hdma_v0_ch_regs` 的字段名） |
| `S hdma start` / `D hdma xfer` / `D hdma link` / `D hdma done` / `D hdma msi` / `D hdma cancel` / `X hdma *` | 同一个流里，按顺序；`X hdma *` **不进** X 类集合而是留在流里（中止的位置和次数有意义） |
| `D hdma msi`（完成 / 中止 MSI） | **不**按 N12 计数，而是作为记录比较：一次传输对应一次完成通知，规格 §2.5 说它不可丢；它引发的 `D pci msi v=` 仍按 N12 计数 |

### 3.2 六条规范化（每条都带理由）

| # | 规则 | 理由 |
|---|---|---|
| a | 全块的记录按 `hdma.ch<n>.<dir>` 分流，`ch=` 仍留在记录里 | 两个方向 × 8 通道是互不相干的状态机，按流比较才能定位差异 |
| b | `llp` 按它**指向的 Vivian 地址**比较：两半寄存器先拼成 64 位，总线 / BAR 形式按参考 iATU 窗口（`device-spec.md` §3.3）翻译成 V 地址 | 原厂写 V 地址、主线 glue 写 BAR4 的 PCIe 总线地址（§4 F1），两者**指的是同一块链表内存**，规格 §2.6 与 `b7-boot-spec.md` §4.5 都允许，模型两种都接受。BAR 的总线基址不写死：从"AP 写入的值"与"模型在 `start` 行里印出的 `barN+0x…`"这一对里学出来 |
| c | 一个通道的 MSI 配置（`msi_stop`、`msi_abort`、`msi_msgdata`、`msi_watermark`）按**引擎真正会用的值**比较——门铃前一次快照 + 窗口结束时一次——而不是按写入序列；对该块的读也不比较 | multi-MSI 设备上 `get_cached_msi_msg()` 对所有向量返回向量 0 的消息，主线路线必须在 `dw_edma_probe()` 之后读回并改写（§4 F2、`docs/b6-driver.md` §3.1），原厂一次就写对。引擎用的是**值**，读没有副作用 |
| d | 元素记录里 AP 侧地址（`ap:?k`）掩成 `ap:*` | 那是客户端缓冲的 DMA 地址，是分配器与映射层的性质；**搬了什么**由每段的 CRC 和 `done` 行的 `bytes`/`crc` 比较 |
| e | payload 用钩子 `echo b6:<tag>` 宣布场景名，所有块内记录带上 `sc=<tag>`；`~` 开头的 tag 表示**可以任意顺序**的场景（并发作业）：这些记录的通道号掩掉（连同按通道划分的链表区 `llp=ll.*` 与完成 MSI 的向量号），并按流 + tag 当**多重集**比较 | 哪个作业抢到哪个空闲通道是通道分配器的性质，不是引擎契约：原厂的分配器与 dmaengine 的不同，b 与 c 之间也因内核调度不同。方向、长度、CRC、条数、门铃次数、完成通知数仍然精确比较 |
| f | 一次门铃内 Vivian 侧地址**连续**的数据元素合并成一条 `xfer-run`（丢掉元素序号与每段 CRC，保留合并后的总长度）；`done` 行的 `n=`（元素个数）与全块的 `i=` 不比较 | 缓冲怎么切成元素是映射层的性质：原厂模块自己建散列表并**合并物理相邻的页**（64 KiB `vmalloc` 缓冲：a 侧 15 个元素、其中一个 0x2000；b / c 侧 16 个 0x1000），搬的字节完全相同。内容由 `done` 行（总字节数 + 按顺序串起来的 CRC-32）比较，门铃次数与链接元素序列仍精确 |

被 N20 掩掉的东西**只有上面这些**；没有为 B6 新增 `tdiff-allow.txt` 条目，也没有给任何 B6 记录加"只作信息"的例外。

### 3.3 payload 侧配合比较的两件事

- 结束时发 N17 标记（`sim_ctl "echo __END__"`）：关机与驱动卸载的流量不进比较（P3 的既有约定）。`x-hdma-state`（每通道计数器）**在标记之后**才读，于是它的回复不会把被 N20 e 掩掉的通道归属从后门带回比较面。
- 每个场景前的 `echo b6:<tag>` 既是 N20 e 的 tag，也让 `logs/b6-final-cmp-*.log` 里的差异能直接定位到场景。

---

## 4. 发现：原厂与主线**真实**的差异（H12 的结果）

下表是全部。每条都写明：怎么发现的、是规范化掉了（带理由）还是留在比较面上。

| # | 差异 | 观察 | 处置 |
|---|---|---|---|
| **F1** | **`llp` 的形式**：原厂写 Vivian 物理地址（`0x2_1248_0000` 等），主线 glue 写 BAR4 的 PCIe 总线地址（`0x80_0648_0000`，模型按 iATU 翻译成 `bar4+0x648_0000`） | `xfer` 的 150 次 `llp` 写，两侧形式各自一致【确认】`out/b6/final/{a,b}/xfer/hdma-events.txt` | **规范化**（N20 b）：指向同一块链表内存；规格 §2.2/§2.6 与 `b7-boot-spec.md` §4.5 对此本来就有矛盾，两种都合法（见 §7 勘误 2） |
| **F2** | **多 MSI 的 `msi_msgdata` 修正写**：主线 `dw_edma_probe()` 给 6 个通道都写 `0`（`get_cached_msi_msg()` 对 multi-MSI 的所有向量返回向量 0 的消息），glue 随后读回一次并改写成 `base \| 向量号`；原厂一次就写 0、1、2、5、6、7 | 主线侧每次 probe 多 6 次写 + 1 次读；**最终寄存器内容两侧完全相同**，完成 MSI 落到的向量也相同（写 0–2 / 读 5–7）【确认】同上 | **规范化**（N20 c）：按引擎会用的值比较。这 12 行 glue 代码是"主线能否直接用"的唯一真实代价（`docs/b6-driver.md` §3.1） |
| **F3** | **中止在 AP 侧的可见性**：注入中止后原厂 `copro_hdma_send()` 返回 **0**（调用者看不出来，数据没搬，d2h 的内容仍是旧的 → 我们的校验报 `verify=fail@0`）；主线 dmaengine 客户端收到 `DMA_TRANS_*` 错误，报 `status=aborted` | `errors` 运行名；原因在主线核心（`dw_edma_abort_interrupt()` 也会 `vchan_cookie_complete()`，`docs/b6-model.md` §6.4 ①） | **列入期望差异**（`difftest/b6-expect/errors.a-vs-mainline.diff` 的前两段）。设备级流量两侧相同 |
| **F4** | **丢失的完成中断**：完成 MSI 推迟到 600 s 后，原厂在 5 s 等待超时后返回 **0**（并打印 `DMA completion busy status`），该通道在本链路周期内不再可用；主线报 `status=timeout`，之后同一通道上的传输也 `timeout`，别的通道 / 方向照常 | `errors` 运行名的 h9-* 四个用例 | **列入期望差异**（同一文件的后两段）。注意主线侧还有一个更严重的后果：`docs/b6-driver.md` §3.2 第 2 条记录的"一次丢失的完成会永久毒化整个设备的 `dma_request_chan()`"——本场景里没触发（超时之后只用了别的通道） |
| **F5** | **通道分配与排队**：原厂 API 没有排队，一个方向的 3 个通道占满时立即失败；dmaengine 客户端在等待队列上等 | `conc` 运行名，不加 §2.2 第 2 条的重试时 a 侧 6 行 `error:-5` | **在客户端层抹平**（两边都等 5 s），差异写在这里。引擎侧无差异 |
| **F6** | **小 / 非页对齐 AP 缓冲**：原厂通路在部分情形下**搬错地址的字节却返回成功**；主线 `dw-edma` 26/26 全对 | `align` 的 5×5 扫描（长度 1 / 8 / 63 / 64 / 4096 × 缓冲内偏移 0 / 1 / 8 / 32 / 64，外加一个 `vmalloc`）：a 侧 26 个用例里本次有 **5 个**（`al-l1-o8`、`al-l8-o8`、`al-l8-o64`、`al-l63-o32`、`al-l64-o1`）的 Vivian 侧内容与 AP 缓冲不符（模型 CRC 与客户端 CRC 都对不上），d2h 回读 `verify=fail@0`；**所有页对齐的用例（`len=4096` 的 5 个、`vmalloc`）两侧都对**。失败与 `len`、`off`、地址模 64 都不是简单对应，取决于 `kmalloc` 返回的具体地址（`INFO` 行的 `a64=` 记录了它）：换一次客户端二进制，失败的用例集合就变（上一个二进制下是另外 3 个用例）【确认】`out/b6/final/a/align/`、`logs/b6-final-cmp-a-b-align.log` | **留在比较面上作信息**：`align` 运行名的 a↔主线比较不作判定（失败集合不可长期稳定），但要求"主线侧 26/26 全对"与"a 侧页对齐的用例全对"。设备级差异**只有那几个用例的 `done` 行 CRC**（以及模型校验回复）——编程序列、长度、元素数一模一样，即原厂把**同样的程序**下给引擎，只是给了错的 AP 地址。真实原因（未定）与影响见 §8 U13 |
| **F7** | **初始化流量的位置**：原厂挂在 `copro_pcie` 的上线事件上，glue 挂在 auxiliary probe 上 | 两侧都在链路 up 之后、payload 之前完成；关引擎循环（8 通道 × 2 方向）与每通道 5 次 MSI 配置写两侧**逐条相同**，连通道 3–7 都一样（规格 §2.1 的诊断豁免对两边都适用） | 无需处置：在比较窗口里位置相同。规格 §5.3 第 2 条预期的"位置不同"**没有出现** |
| **F8**（不是原厂 / 主线的差异，而是**我们的测试客户端**的缺陷，由调试内核查出） | `psl_hdma_test` 用 `dma_request_channel()` 当 `wait_event_timeout()` 的条件，而它会取互斥锁 → 调试内核报 `do not call blocking ops when !TASK_RUNNING`（`__might_sleep` WARNING，调用链 `__dma_request_channel` → `mutex_lock_nested`） | 只在通道真被占满时才走到，所以直到本阶段新增 `conc`（完成延迟 2 ms）与 `xfer` 的 4 作业抢 3 通道才暴露；两次运行的**结果全部正确**（`xfer` 75/75、`conc` 48/48），是内核 API 用法错误而不是数据错误【确认】`out/b6/final/bd/{xfer,conc}/kernel.txt`（修复前） | **修掉**（`drivers/psl_hdma_test`，约 12 行）：在 `TASK_RUNNING` 下申请通道，改成等"通道释放计数器"变化；`b6-debug` 的判定（内核问题扫描 0 行）因此是真的 0 |

**规格 §5.3 第 3 条的预期成立**：除上表之外，关引擎序列、通道配置序列、启动序列（`ch_en` → 读改写 `int_setup` → `control1` → `llp` → `cycle_sync` → 哑读 → `doorbell`）、中断处理序列（读 `int_stat` → 写 `int_clear`）、多 chunk 的后续门铃、完成 MSI 的向量分配**逐条相同**。规格 §5.3 第 1 条担心的"中断数不同"也没有发生：glue 默认申请 6 个向量，与原厂一致（单向量档位 `nr_irqs=1` 由驱动作者单独验证过，不在本矩阵里）。

### 4.1 配置 a 上补跑的场景（规格 §6.2，模型作者未在 a 上跑的）

| 场景 | 结果 |
|---|---|
| H5 多 chunk | **跑了**：`buf=frag` 的 1400 页缓冲在 a 上也产生 1400 个元素 / 两个 chunk，内容正确【确认】`out/b6/final/a/xfer/` |
| H6 双向并发、H7 通道占满 | **跑了**：同步完成下（`xfer`）与真并发下（`conc`，完成延迟 2 ms）都跑；`conc` 的 48 次传输在 a 上分布在 6 个通道上，结果与主线逐字节相同 |
| H10 stall 门禁 | **跑了**（`stock-pm`）：stall 置位后 `send` 立即返回 `-EBUSY`，**该场景内没有任何 HDMA 寄存器流量**；清除后立刻恢复正常【确认】`out/b6/final/a/stock-pm/` |
| H11 PM / 链路周期 | **跑了**（`stock-pm`）：钩子 `suspend` → 原厂挂起 → 下一次传输触发恢复，恢复后出现一轮关引擎循环 + **6 个通道各 5 次 MSI 配置写**（规格 §3.3 预期的那一轮），之后传输正常；PCI remove 期间 `copro_hdma_state=0`、`send` 返回 `-EIO`，rescan 后状态回 1、传输正常 |
| H9 超时、H8 中止 | 模型作者已在 a 上做过（`docs/b6-model.md` §6.4）；本阶段在 `errors` 运行名里与主线对照（F3、F4） |

---

## 5. 自测：比较真的能发现"少了一次传输"吗

两层：

**`difftest/selftest-b6-mutations.py`**（在 `b6-compare` 步骤里跑）：取 `out/b6/final/b/<运行名>` 的副本，注入**一处**改动，与 a 的同名运行比较（`errors` 与未改动的 b 自己比，以免把 §4 的既有差异算进来）。18/18 符合预期【确认】`logs/b6-final-mutations.log`：

| 变异 | 结果 |
|---|---|
| M01 整次传输（门铃…完成 MSI）消失 / M02 只少一次门铃写 / M03 `done` 行 CRC 改掉 / M04 一个元素长度改掉 / M05 少一个散列元素 / M06 `llp` 指向别的链表区 / M07 完成 MSI 落到别的向量 / M08 `msi_msgdata` 配成别的向量号 / M09 `int_setup` 的中断掩码改掉 / M10 `cycle_sync` 改掉 / M11 中止诊断行消失 | **全部查出** |
| M12 少一行 RESULT / M13 结果行 CRC 改掉 / M14 回读校验变 `fail` / M15 模型侧校验变 MISMATCH | **全部查出**（用户输出） |
| M16 多一次随后被改正的 `msi_msgdata` 写 | **放过**（N20 c，按设计） |
| M17 元素的 AP 侧地址重编号 | **放过**（N20 d，按设计） |
| M18 并发场景里两次传输交换通道 | **放过**（N20 e，按设计） |

**`qemu/test/tools-selftest/cases/`**（在 `tests` 步骤里跑，合成记录、不需要运行 QEMU）：`e19-hdma-stock-vs-mainline`（同一次传输的两种写法：V 地址 vs 总线地址、带 / 不带修正写、合并 / 不合并页 → 相同）、`e20-hdma-concurrent-channels`（并发场景里两次传输换通道 → 相同）、`d26-hdma-dropped-element`、`d27-hdma-llp-region`、`d28-hdma-msi-vector`、`d29-hdma-concurrent-content`（并发场景里一次传输搬了别的字节 → 查出：N20 e 掩的是通道，不是内容）。

---

## 6. `b8-c` 偶发不确定性：根因与修复

**现象**（模型作者报告，`docs/b6-model.md` §9）：`./run-all.sh` 的 `b8-c` 步骤有一次判定不确定——配置 c 的 `sensor-abi` 两遍**原始** transcript 不同，差异只在"用户态 LiteRPC 帧的随机起始 seqno 字节"，用户可见输出（TAP）逐字节相同；立刻重跑 5/5 确定。`-icount shift=0,sleep=off -smp 1 -seed 42` 的配方下这本不该发生。

### 6.1 排查

1. **客体侧的随机来源只有一个**：`pico-copro` 的 `literpc.c` 用 `srand48(CLOCK_MONOTONIC 微秒 ^ pthread_self())` 播种 seqno（`device-spec.md` §14.3 N11 已经记着这件事，N5 / N14 就是为它准备的掩码）。`norandmaps` 下 `pthread_self()` 确定，`getrandom` / `AT_RANDOM` 走 `-seed 42` 的确定路径（启动日志里 `random: crng init done` 在 0.000000 s）。所以变的只能是**客体读到的 `CLOCK_MONOTONIC`**，即 `QEMU_CLOCK_VIRTUAL`。
2. **设备模型不碰宿主时钟**：`qemu/overlay/hw/misc/vivian/*.c` 的 35 处时钟引用**全部**是 `QEMU_CLOCK_VIRTUAL`【确认】。
3. **`QEMU_CLOCK_VIRTUAL` 在这个配方下的两个成分**：指令计数（确定）与 `qemu_icount_bias`。bias 只在主线循环的 `icount_start_warp_timer()` 里增加（`sleep=off` 分支）；它把时钟**跳到下一个虚拟定时器的到期点**，所以跳的结果与"什么时候跳"无关——**除非计数是旧的**。
4. **就是这里有一个竞态**：ARM 的 WFI 在 `tcg_cpu_exec()` 内部（不持 BQL）置 `cpu->halted`，而这一片段执行过的指令要到之后的 `icount_process_data()` 才计入计数器。主线循环（持 BQL）这时若恰好醒来，`all_cpu_threads_idle()` 为真、计数器却偏小，于是 `bias += deadline` 之后再把片段的指令加上去——时钟**多跳了一段取决于宿主调度的量**，而指令流一个不差。
5. **这个窗口有多窄**：插了计数的诊断构建测下来，一次完整启动里主线循环只尝试 warp **3 次**，其中碰上"片段未计入"的 0 次【确认】`logs/b6-diag-c-xfer.log`、`logs/b6-diag-c-sensor-abi.log`。与"几十次运行里出现一次"吻合【确认】`logs/b6-int-flake-evidence.txt` 第 1 条。

### 6.2 因果验证（关键一步）

光有机理不够，要证明"bias 多跳一点 ⇒ 正好是报告的那个现象"。做法：在一个**私有** volume 的诊断构建里，让第 2 次 warp 人为多跳 7919 ns（环境变量 `PSL_DIAG_WARP_SKEW`），其余一切不变，跑同一个 `b8-run.sh c sensor-abi`：

- TAP（用户可见输出）**逐字节相同**；
- 原始 transcript 7031 行里 **466 行不同，且每一行的唯一差异都是 `data=` 的第 0 字节**（LiteRPC seqno），差异只出现在两个用户态端点流 `rpmsg.v0x0`、`rpmsg.v0x412` 上【确认】`logs/b6-int-flake-evidence.txt`（含 1.–4. 的全部数据）、`logs/b6-skew0-c-sensor-abi.log`、`logs/b6-skew7919-c-sensor-abi.log`。

这与报告的现象**完全同形**（"只差用户态 LiteRPC 随机 seqno 字节，用户输出相同"）。即：虚拟时钟的一次常量偏移，正好只改变那一个客体自己故意随机化的种子。

### 6.3 修复

`qemu/patches/0003-icount-no-warp-while-a-vcpu-slice-is-unaccounted.patch`（15 行有效改动，upstream 11.1.4 `-p1` 可应用）：从 `icount_prepare_for_run()` 到 `icount_process_data()` 把片段标为"未计入"，`icount_start_warp_timer()` 在此期间不跳（vCPU 线程回到自己的循环后会再通知主线循环，warp 不会丢）。补丁里写了完整的机理说明，便于以后上游或替换。

- **中性**：打补丁前后各跑同一配置（输入相同）16 / 12 次，逐个下标的 transcript 哈希两组**完全相同**；换上打了补丁的二进制之后的全量 `./run-all.sh` 里，**配置 b 的 170 个结果文件与上一次（旧二进制）逐字节相同**，配置 a / c 只有 `qemu.txt`（二进制身份）不同【确认】`logs/final-{a,b,c}-reproduction.log`。
- **没能"修复前后对照"**：忠实地说，原始现象在本阶段**没能复现**——完全照 `run-all.sh` 的做法（同一结果根目录下 rep1 / rep2 同时跑，另跑一个运行名加载宿主）循环 52 次，52/52 两遍逐字节相同。所以这条修复是"机理 + 因果注入实验 + 关掉唯一的宿主时序入口"，不是"观察到修好了"。
- **确定性判定没有放宽**：B6 的两遍判定仍然是**原始 transcript 逐字节相同**（加上用户输出逐字节相同），没有给 seqno 字节加掩码。如果以后还出现同形的偶发，诊断路径是：先确认差异是否只在 LiteRPC 帧第 0 字节（N5 / N14 的那一个字节）、用户输出是否相同——是的话就是客体自己的随机播种遇上了虚拟时钟偏移，再查还有没有别的 bias 入口；不是的话就是真的有新问题。

**副作用**：QEMU 二进制变了（`831d5d9d…`），`qemu/MODEL_VERSION` 重新冻结（overlay 未变）。P3 / B8 的运行目录因此只有 `qemu.txt`（二进制身份）不同，transcript 与用户输出不变（README §1 的复现行）。

---

## 7. 规格勘误（实验得出，**不改** `docs/b6-hdma-spec.md`）

下面两条是模型作者在配置 a 上实跑后发现、本阶段在 b / c 上复核过的，建议规格作者据此修订：

1. **`msi_watermark` 从不被写**。规格 §2.5 的表格与 §3.2 第 2 步说原厂"会写 `msi_watermark`（与主线 `ch_config` 同形）"。实测：配置 a 的 6 个通道在方向块内偏移 0x98 / 0x9c 上**一次写都没有**；主线 `dw_hdma_v0_core_ch_config()` 也只写 5 个寄存器（`msi_stop.lsb/msb`、`msi_abort.lsb/msb`、`msi_msgdata`）。两条路线一致【确认】`out/b6/final/{a,b,c}/xfer/hdma-events.txt`。规格 §2.5 该行的"原厂会写"应删，§3.2 第 2 步的"5 次写"保留（它是对的）。
2. **`llp` 里是 Vivian 物理地址，不是 PCIe 总线地址**。规格 §2.2 的"引擎取 LL 的地址"一行与 §2.6 的推荐做法 (a) 说 AP 写的是总线地址、模型应按 iATU 翻译；实测原厂写的是 V 地址（`0x2_1240_0000` 系列），`docs/b7-boot-spec.md` §4.5 的说法才对。**但两种都要支持**：我们的 glue 按主线 `dw-edma` 的惯例写 BAR4 的总线地址（`pcibios_resource_to_bus()`），模型两种都接受（`docs/b6-model.md` §2.2），比较时按 N20 b 归一到同一个 V 地址（§4 F1）。建议规格 §2.6 改成"先判断是否落在本设备 BAR 内，否则当 V 地址"，并明说两种形式都合法。

另外两条措辞建议（不影响实现）：

3. 规格 §3.2 第 3 步的"哑读 LL 区首字"在 transcript 里**不可观测**（LL 区经 inbound 窗口落在 BAR4 的 RAM 别名上，读不陷入），模型作者已记在 `docs/b6-model.md` §6.2；规格可加一句。
4. 规格 §6.2 H7 的判定"第 4 个等待而不是失败"**只对 dmaengine 客户端成立**：原厂 API 在通道占满时立即失败（§4 F5），"等待"是调用者的责任。

---

## 8. 开放项 / 未知（接着规格 §7 的 U1–U11 编号）

| # | 未知 | 现在怎么办 | 怎么才能定 |
|---|---|---|---|
| U12 | 真机上 multi-MSI 的 `msi_msgdata` 由谁修正：原厂模块按规格 §2.5 为 6 个通道各申请向量并写"该向量的已缓存 MSI 消息"，在同样是 multi-MSI 的真机上它要么也得做 §4 F2 那样的修正，要么另有途径拿到正确数据。本阶段没有、也不会去反汇编它来确认 | 记录现象：**主线路线在本平台需要那 12 行 glue，否则读方向收不到完成** | 真机：看 6 个通道的 `msi_msgdata` 实际内容；或厂商资料 |
| U13 | **F6 的真实原因**：原厂通路对小 / 非页对齐 AP 缓冲为什么会搬错地址。失败集合取决于 `kmalloc` 返回的地址，与长度、偏移、64 字节对齐都不是简单对应。可能是一条未写进规格的对齐要求（规格 §7 U11 提到 Vivian 用户态库里有"架构 DMA 对齐"查询接口），也可能是映射路径的别的性质。我们的调用只按规格 §3.1 传指针与长度 | `align` 运行名把现象固定下来（a 侧只作信息，主线侧必须全对）；H2–H7 用页对齐或按页构造的缓冲 | 真机 + 厂商资料；或在模型上继续黑箱扫描（本阶段只扫了 5×5 + 1 个用例） |
| U14 | 丢失完成之后原厂通道的恢复条件：实测"本链路周期内不再可用"，链路周期之后是否恢复没单独验证（`errors` 之后就结束了运行） | 不依赖它 | 在 `errors` 之后接一次链路周期 |
| U15 | 真机上 HDMA 完成的实际延迟与是否合并（规格 U8）：`conc` 用的 2 ms 是模型属性，不是观测 | 两个值（0 与 2 ms）都跑过，用户输出相同 | 真机 trace |
| U16 | 规格 §2.4 第 3 条的非链表模式在 AP 侧**仍未被任何真实路径使用**：原厂与主线都只用链表模式 | 模型两种都实现，非链表模式只有 qtest 覆盖 | 真机 dump Vivian 本地通道（3–7） |

规格 §7 的 U1（cycle / CB 位的真实语义）、U5（复位值）、U6（真实硬件的错误行为）、U7、U9（`copro_hdma` 能否在 QEMU 里加载——**已关闭**，H1 通过）、U10（未签名的主线 `dw_edma.ko` 在原厂内核上能否加载——**已关闭**，配置 c 全绿）在本阶段没有新信息或已关闭。

**仿真证明不了的**（接 README §6）：真机 HDMA 的时序与并发行为、总线错误 / 对齐错误的真实反应、Vivian 本地通道 3–7 的实际用法、真机上 `copro_hdma` 的那些错误路径（F3、F4、F6）会不会表现得不一样。**需要真机**的最小清单：(1) 6 个通道的 `msi_msgdata` 实际内容（U12）；(2) 一次非页对齐小缓冲的传输是否真的搬错（U13 —— 如果是真机上也错，那是原厂栈的一个真实缺陷）；(3) 完成延迟与合并（U15）；(4) 整块 HDMA 寄存器的复位值（规格 U5）。

---

## 9. 洁净室声明（集成）

集成作者读过：`docs/` 下的 B6 文档（规格 `b6-hdma-spec.md` 与两份实现侧记录 `b6-model.md`、`b6-driver.md`）、B8 的集成文档与 `README.md`、本仓库 `S/` 下的脚本 / 测试程序 / 驱动与模型源码、运行日志与 transcript（含配置 a 里原厂模块作为黑盒运行时打印的内核日志）、以及**公开的** QEMU 11.1.4 与主线 Linux 6.12.58 源码（`accel/tcg/icount*`、`drivers/dma/dw-edma`）。**没有**读 `WORK/re/**`、`WORK/pico-copro`、规格作者或模型作者的工作目录，**没有**打开或反汇编任何原厂二进制。文中凡涉及原厂内部实现的说法，一律只写"从外部观察到的行为"（返回值、寄存器流量、搬到的字节），不含对原厂代码结构的推断。本阶段没有改设备模型与驱动源码，只改了两个测试客户端、比较工具与编排。

---

## 10. 没做 / 没验证

- `b6-debug`（调试内核上的 4 个运行名）是**可选**步骤，不在默认 `run-all.sh` 里。跑过两次：第一次查出 §4 F8（我们的测试客户端在通道等待里用错了内核 API，`xfer`、`conc` 各 4 行 WARNING，结果全部正确），修掉之后再跑一次（结果见 README §12.3）。
- 单向量档位（`psl_vivian_hdma nr_irqs=1`）与 auxiliary / 端点解绑重绑在驱动作者的 `drivers/test/b6/run-hdma.sh` 里覆盖，不在本矩阵里（本矩阵的 5 个运行名都不卸载模块）。
- `align` 的扫描只有 5 个长度 × 5 个偏移 + 1 个 `vmalloc`；没有扫 64 字节以上的偏移、没有扫 `vmap` 的非页对齐起点。
- `conc` 只用了一个完成延迟（2 ms）；没有扫别的值，也没有构造"完成与下一次门铃竞争"的时序。
- a 与 b / c 只在确定性配方（`-icount`、`-smp 1`）下比较；`-smp 2`、非 icount 没跑。
- 规格 §6.2 的 H12 只比较了本文 §2.1 的 4 个公共运行名；H1（加载冒烟）是配置 a 独有的，由模型作者覆盖。
- §6 的修复没有做"修复前后复现对照"（现象未能复现，52 次尝试），见 §6.3。

---

## 停工说明（2026-12-11 20:45Z）

按方向调整（链路优先：本地只保留设备模型 + 配置 a），B6 在此停工，不再扩展。**本文记录的结果都已跑过**：最后一次完整的一键复现是 2026-12-11 19:23–19:49Z，25 个默认步骤 + `summary` 全部通过【确认】`logs/b6-int-run-all.log`、`out/run-all/status/`。之后的两次重复性复核在 `b8-compare` 处被有意停掉（详见 `README.md` §1 的当前状态块），`b6-compare` 没有重跑，19:49Z 的 PASS 记录仍然有效。半写文件已删除，无残留进程 / 容器。§10 的"没做 / 没验证"清单不变。
