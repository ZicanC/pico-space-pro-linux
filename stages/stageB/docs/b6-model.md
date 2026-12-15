# B6 设备模型：HDMA 引擎（实现侧记录）

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

范围：阶段 B6 在 `vivian-ep` 里新增的模块 `vivian-hdma`（规格 `docs/b6-hdma-spec.md` §2 与 §6.1 的 M1–M4）——寄存器语义、链表执行、中断、错误情形、属性、钩子、transcript 记录——以及配置 a（原厂内核 + 原厂 `copro_hdma.ko`）上的 H1 实验与测试模块。本文由实现侧写，只依据规格、本目录源码、主线 `drivers/dma/dw-edma` 与运行日志。
标记：【确认】= 有运行日志（路径在同一行）；【选择】= 模型自己的设计选择（规格里标为"推：设计"或未规定的地方）；【未做】。路径相对 `stageb-qemu/`。

**给驱动作者的最短说明**：模型二进制已在默认 volume `psl-stageb-qemu`。引擎是被动的：不敲门铃就什么都不发生。按主线 `dw-hdma-v0-core` 的远程（非 `DW_EDMA_CHIP_LOCAL`）序列编程即可；`llp` 写 LL 区的总线地址（BAR4 内）或 V 地址都行；完成 MSI 按你写进 `msi_stop` / `msi_msgdata` 的消息发出（§2.4）；Vivian 侧数据区用 `hdma_transfer`（V:0x2_10b0_0000，0x150_0000 字节，也能经 BAR4+0x4b0_0000 直接读写）；用 §4 的 `x-hdma-fill` / `x-hdma-sum` 校验内容；transcript 记录见 §5。

---

## 1. 改动一览

| 文件 | 内容 |
|---|---|
| `qemu/overlay/hw/misc/vivian/vivian-hdma.{c,h}` | 新：HDMA 寄存器块（BAR0+0x4000，0x1000）与引擎、7 个 `x-hdma-*` 钩子 |
| `vivian-dw.{c,h}` | BAR0+0x4000…0x4fff 的访问转给 `vivian-hdma`（原来是 `vivian-dw` 里的纯存储） |
| `vivian-vspace.{c,h}` | 新 RAM 区 `hdma-xfer`（V:0x2_10b0_0000，0x150_0000，规格 M2）；`vivian_vspace_ram_span()` |
| `vivian-ep.{c,h}`、`vivian-types.h`、`meson.build` | 模块指针与生命周期调用；属性 `hdma-ap-chans`、`hdma-delay-us`；`vivian_msi_lookup()` / `vivian_msi_message()` / `vivian_msi_addr_sym()` |
| `qemu/test/qtest-vivian-hdma.py` | 新 qtest（接入 `qemu/test/run-all.sh`） |
| `qemu/test/qtest-vivian-iatu.py` | 两处检查随 M2 更新（空洞改页 + 新增"`hdma_transfer` 是 RAM"） |
| `qemu/test/svc-unit/test-hdma.c`（+ `mock-env.c`、`svcu.h`、`run.sh`、`test-services.c` 的接线） | 引擎的主机单测（ASan + UBSan） |
| `stock/hdma-test/` | 配置 a 的 GPL-2.0 测试模块 `psl_hdma_test`（调原厂 `copro_hdma` 的导出接口）与 payload |
| `stock/bringup/b6-hdma-demo.sh` | 配置 a 的 H1 / 传输演示（确定性配方） |
| `qemu/MODEL_VERSION` | 重新冻结（§8） |

**被动性**：AP 不碰 BAR0+0x4000 时，模块不记任何 transcript 行、不启动定时器、不访问 AP 或 V 内存。对已有运行可见的差别只有：(1) `help` 钩子回复多了 7 个 `x-hdma-*` 词；(2) V:0x2_10b0_0000…0x2_11ff_ffff 从"未覆盖"（读 0、写丢弃、记 `X iatu vmiss`）变成 RAM——P3 / B8 的 payload 不访问这一段；(3) HDMA 块里 `ch_stat`（+0x80）、`int_stat`（+0x84）变成只读，写 `ch_en` = 0、`int_clear`、`doorbell`、`llp` 有了语义——此前没有任何 AP 侧代码写它们（`qtest-vivian-iatu` 对 `hdma+0x10` 的存储检查仍然通过；该 qtest 里一处"V:0x2_1100_0000 是空洞"的检查因为 (2) 失效，改成了同一个空洞区的另一页，并新增一条"`hdma_transfer` 是 RAM"的检查：103/103 PASS）。AP 访问行（`A hdma R|W hdma+0x<off> …`）的格式与此前逐字相同（不加 `sym=`）。验证见 §7。

---

## 2. 引擎行为（规格 §2 的落实）

### 2.1 寄存器

布局 = 主线 `struct dw_hdma_v0_regs`：通道 n 在 `n × 0x200`，写方向 +0x000，读方向 +0x100；8 个通道 × 2 方向全部实现同样的语义（硬件不按通道号做访问控制）。

| 寄存器（方向块内偏移） | 语义 |
|---|---|
| `ch_en` +0x00 | bit 0 = 使能。写 0：取消"完成尚未送达"的在飞传输（记 `D hdma cancel why=ch-en`，不发 MSI）、`ch_stat` ← 0 |
| `doorbell` +0x04 | 写入值 bit 0 = 1 时启动一次传输（§2.2）；读回 = 最后写入【选择】 |
| `llp` +0x10 / +0x14 | 链表指针；写任一半都会让下一次门铃从寄存器值重新取游标（§2.2） |
| `cycle_sync` +0x18 | 存储；值记在 `start` 行的 `cycle=`，不参与判断（U1） |
| `transfer_size` +0x1c、`sar` +0x20、`dar` +0x28 | 存储；非链表模式的参数 |
| `control1` +0x34 | bit 0 = `LINKLIST_EN` |
| `ch_stat` +0x80 | **只读**：0 空闲、1 进行中、3 已停止（完成）、2 中止 |
| `int_stat` +0x84 | **只读**：bit 0 停止 / 完成，bit 2 中止 |
| `int_setup` +0x88 | 存储；发 MSI 时看屏蔽位（bit 0 / bit 2）与远端使能位（bit 3 / bit 5） |
| `int_clear` +0x8c | 写 1 清 `int_stat` 对应位；读回 = 最后写入【选择】 |
| `msi_stop` +0x90、`msi_abort` +0xa0、`msi_msgdata` +0xa8 | 存储；完成 / 中止时作为 MSI 消息使用（§2.4） |
| 其余（`prefetch`、`handshake`、`watermark_en`、`func_num`、`qos`、`msi_watermark`、填充区） | 纯存储 |

复位值全 0（QEMU 复位清空；链路周期不清寄存器，只取消在飞传输）【选择】。

**通道归属诊断（M4）**：属性 `hdma-ap-chans`（默认 3）以上的通道归 Vivian 本地。AP 对这些通道的写记 `X hdma ap-wrote-local-chan ch= dir= off= val=`，但三种写不记：`ch_en` ← 0、`int_setup` ← 5、`int_clear` ← 5——即主线 `dw_hdma_v0_core_off()`（原厂上线时同形）对 8 个通道做的关引擎循环【选择：按值豁免，不跟踪序列】。读不记。

### 2.2 一次传输

门铃写 1 时依次检查：`ch_en` = 0 → `X hdma doorbell-disabled`，什么都不做；该通道有完成未送达 → `X hdma doorbell-busy`，忽略【选择】；链路不是 up → `X hdma doorbell-link`，忽略【选择】。否则 `ch_stat` ← 1 并执行：

- **链表模式**（`control1` bit 0 = 1）：游标 = `llp` 寄存器值（自上次遍历以来 AP 写过 `llp`，`start` 行 `first=1`）或上一次遍历留下的位置（`first=0`）。从游标逐个读 24 字节元素（主线 `struct dw_hdma_v0_lli` / `dw_hdma_v0_llp`）：
  - 数据元素（control 的 LLP 位 = 0）：搬 `transfer_size` 字节（§2.3），游标 += 24。长度 0 的元素不搬、不逐个记录，只计数（`X hdma elem-zero n=`）【选择】。
  - 链接元素（LLP 位 = 1）：游标 ← 它的指针；带 TCB → 本次门铃结束；不带 TCB → 从新位置继续。
  - 上限：一次门铃最多 4096 个元素（数据 + 链接），超出 → 中止 `why=ll-overrun`；链接元素指向自身立即按同一情形处理。
- **非链表模式**：单元素，参数取自 `transfer_size` / `sar` / `dar` 寄存器。

**U1（cycle / CB 语义）的处理**【选择】：实现成主线 `dw-hdma-v0-core` 所依赖的最小行为，而不是猜硬件：(1) 每次门铃从游标走到带 TCB 的链接元素为止；(2) 链接元素把游标移到它的指针——主线每个 chunk 的链接元素都指回 LL 区起点，后续 chunk（`dw_hdma_v0_core_start(first = false)`）不重写 `llp`，只重写元素、写 `cycle_sync`、哑读、敲门铃，于是下一次门铃正好从区起点开始；(3) CB 位与 `cycle_sync` 只记录（`xfer` 行 `cb=`、`link` 行 `ctl=`、`start` 行 `cycle=`），不检查。后果：一个"CB 写错"的驱动在模型上照样能跑，真机上未必。

**`llp` 的解释**（规格 §2.6 的 (a) + 兼容 V 地址）【选择】：值落在本设备 BAR 里 → 按当前 inbound iATU 翻译成 V 地址（BAR2 / BAR4；BAR0 或没有窗口 → 中止 `why=llp-untranslated`）；否则直接当作 V 地址（`docs/b7-boot-spec.md` §4.5 说原厂写的是 V 地址，B6 规格说是总线地址：两种都接受，transcript 的 `llp=` 原样符号化，从中能看出驱动写的是哪一种）。元素必须整体落在一个 V RAM 区里，否则中止 `why=llp-not-ram`。`llp` = 0 → `why=llp-zero`。

### 2.3 数据搬运与地址

| 通道方向 | 数据流 | `sar` | `dar` |
|---|---|---|---|
| 写（+0x000） | Vivian → AP | V 地址 | AP 总线地址 |
| 读（+0x100） | AP → Vivian | AP 总线地址 | V 地址 |

- **V 侧只认 RAM 区**（`vivian-vspace` 的 RAM 表：`dsp-log`、`sh-sram`、`sh-ddr`、`hdma-xfer`、`dfx`、`hdma-ll`、`a55-shm`、`sh-rsc`、`lq-buf`），不触发 V 里的 I/O 区（邮箱、资源表、CPUSS、LQ 表页）【选择：避免引擎经寄存器页产生副作用】。不在 RAM 里的部分：写通道按"源读到 0"搬给 AP，读通道按"目的丢弃"（不读 AP）；记 `X hdma v-miss ch= dir= i= va= len=`，`xfer` 行带 `partial=1`（读通道）。
- **AP 侧**走 `vivian_dma_read/write(…, "hdma")`：Bus Master 关、链路被强制 down、地址落在本设备 BAR（`X pci dma-drop why=bme-off|link-down|self-bar … who=hdma`）或访问失败（`X pci dma-fail`）时，该元素到此为止，记 `X hdma elem-skip ch= dir= i= why=ap moved=`，传输继续、整体仍按完成处理（规格 §2.7）。
- 不设长度上限、不要求对齐（U11）。

### 2.4 完成、中断

- 完成：`ch_stat` ← 3、`int_stat` |= 停止位，记 `D hdma done … st=done`；中止：`ch_stat` ← 2、`int_stat` |= 中止位，记 `X hdma abort … why=` 与 `D hdma done … st=abort`。
- 之后发 MSI：`int_setup` 的对应屏蔽位为 1 → 不发（`D hdma msi-skip … why=masked`）；远端使能位为 0 → 不发（`why=remote-off`）；否则取 `msi_stop`（或 `msi_abort`）的 64 位地址与 `msi_msgdata`：
  - 若这对（地址，数据）等于本功能 MSI capability 当前配置下某个向量 v 的消息（QEMU `msi_get_message(v)`：地址相同、数据 = 基值的低位换成 v），走已有的 `vivian_msi(v)`——屏蔽时进模型 pending、解除屏蔽补发、D3hot 推迟、链路 down 丢弃，全部沿用 `device-spec.md` §1 / §6.5；HDMA 向量没有"过期丢弃"规则。transcript：`D hdma msi … addr=its|v2m data=+v v=v`，随后是 `D pci msi v=…`。
  - 否则按硬件的真实做法对该地址做一次 4 字节写（带本功能的 requester id），`D hdma msi … data=0x… raw=1`；链路不是 up、Bus Master 关、地址在本设备 BAR 内时不写，记 `X pci msi-drop raw=1 … why=`。
- **完成时刻**【选择】：默认与门铃写同步（规格 §2.4）。属性 `hdma-delay-us` / 钩子 `x-hdma-delay` 给出延迟时，数据在门铃时刻搬完，`ch_stat` 保持 1，状态与 MSI 在延迟到期时给出（`QEMU_CLOCK_VIRTUAL`）。延迟期间 `ch_en` ← 0 或链路离开 up（down / D3hot）→ 取消（`D hdma cancel why=ch-en|link`）、不发 MSI、`ch_stat` ← 0。
- 每个通道 × 方向独立；6 个 AP 通道可以同时在飞。

### 2.5 错误情形对照（规格 §2.7）

| 情形 | 模型 | 备注 |
|---|---|---|
| 门铃但 `ch_en` = 0 | `X hdma doorbell-disabled`，不执行，状态不变 | 同规格 |
| `llp` = 0 / 翻译不到 / 不在 V RAM | 中止（`llp-zero` / `llp-untranslated` / `llp-not-ram`），发中止 MSI | 同规格 |
| 没有结束标记 / 自环 | 4096 个元素后中止 `ll-overrun`，`X hdma ll-overrun n=…[ loop=1]` | 同规格 |
| 元素地址不可访问 | 跳过该元素，继续，整体完成，记诊断 | 同规格 |
| 在飞时 `ch_en` ← 0、链路 down / suspended | 取消，不发 MSI | 同规格；只有配置了延迟才存在"在飞" |
| `int_clear` | 写位清除 | 主线语义 |
| 钩子注入 | `x-hdma-abort`：下 n 次门铃直接中止（`why=inject`，不搬数据） | M3 |
| 门铃时该通道还有未送达的完成 | `X hdma doorbell-busy`，忽略 | 规格未规定【选择】 |

---

## 3. 属性

| 属性 | 默认 | 含义 |
|---|---|---|
| `hdma-ap-chans` | 3 | 每方向归 AP 的通道数（0…8）；只影响 §2.1 的诊断 |
| `hdma-delay-us` | 0 | 门铃到完成的虚拟时间（0 = 同步）；QEMU 复位时钩子改过的值回到它 |

## 4. 钩子（M3）

全部经 `sim_ctl_svr`、场景文件、QMP 三个入口可用（`device-spec.md` §16）；数值接受十进制或 `0x` 十六进制。

| 命令 | 回复 | 作用 |
|---|---|---|
| `x-hdma-fill <va> <len> <seed>` | `ok len=0x… crc=0x…` / `err not-ram` | 往 V RAM 填图案：第 i 字节 = `(((i + seed) × 0x9e3779b1) mod 2^32) >> 24` |
| `x-hdma-sum <va> <len>` | `ok len=0x… crc=0x…` | V RAM 一段的 CRC-32（zlib / 内核 `crc32_le(~0, …) ^ ~0` 同值） |
| `x-hdma-peek <va> <len ≤ 64>` | `ok <hex>` | 读 V RAM |
| `x-hdma-reg <ch> wr\|rd <off> [val]` | `ok 0x<值>` | 读 / 写一个通道寄存器（方向块内偏移，4 字节对齐）。写 = "Vivian 本地编程"：语义与 AP 写相同，但不记 `A` 行、不记 `ap-wrote-local-chan`（门铃照样启动传输） |
| `x-hdma-abort <ch> wr\|rd [n]` | `ok <n>` | 该通道接下来 n 次（默认 1）门铃直接中止 |
| `x-hdma-delay [us]` | `ok <us>` | 设 / 查完成延迟 |
| `x-hdma-state [<ch> wr\|rd]` | 单通道：`ok en= stat= int= busy= db= done= abort= bytes= crc=`；无参数：`ok wr0:<门铃>/<完成>/<中止> …`（只列敲过门铃的通道） | 状态与计数器（QEMU 复位清零） |

`fill` / `sum` / `peek` 要求整段在同一个 V RAM 区内。

## 5. transcript 记录

流 `hdma`。AP 的寄存器访问仍是 `A hdma R|W hdma+0x<off> <size> <value>`（off 相对 BAR0+0x4000）。LL 区在 BAR4 的 RAM 别名里，AP 写元素不陷入、不记录；元素内容在门铃时由下面的行给出。数据内容不进 transcript，只有长度与 CRC-32。

| 行 | 键 | 含义 |
|---|---|---|
| `S hdma start` | `ch dir mode=ll llp=<barN+0x…\|0x…> first=0\|1 cycle=0x…` / `mode=single cycle=` | 门铃被接受。`llp` = 本次遍历的起点（AP 写入的形式）；`first=1` = 自上次遍历后 AP 写过 `llp` |
| `D hdma xfer` | `ch dir i sar dar sz cb crc [partial=1]` | 一个数据元素。AP 侧地址按 `vivian_log_ap_addr` 符号化（未登记 → `ap:?k`），V 侧地址写 `V:0x…`；`cb` = 元素 control 的 CB 位；`crc` = 该元素实际搬动字节的 CRC-32；`partial=1` = 搬动字节数 ≠ `sz` |
| `D hdma link` | `ch dir i ctl llp` | 链接元素（`ctl` = control 字；bit 1 TCB、bit 0 CB） |
| `D hdma done` | `ch dir st=done\|abort n bytes crc` | 一次门铃的汇总：数据元素个数、实际搬动的总字节数、按元素顺序串起来的 CRC-32 |
| `D hdma msi` | `ch dir kind=stop\|abort addr data=+v v` / `… data=0x… raw=1` | 发完成 / 中止 MSI（§2.4） |
| `D hdma msi-skip` | `ch dir kind why=masked\|remote-off` | `int_setup` 不允许发 |
| `D hdma cancel` | `ch dir why=ch-en\|link` | 在飞传输被取消 |
| `X hdma abort` | `ch dir why=inject\|llp-zero\|llp-untranslated\|llp-not-ram\|ll-overrun` | 中止原因（紧接着是 `done st=abort`） |
| `X hdma doorbell-disabled` / `doorbell-busy` / `doorbell-link` | `ch dir` | 门铃被忽略 |
| `X hdma ll-overrun` | `ch dir n [loop=1]` | |
| `X hdma elem-zero` | `ch dir n` | 本次门铃里长度 0 的数据元素个数 |
| `X hdma v-miss` | `ch dir i va len` | 元素的 V 侧有 `len` 字节不在 RAM 里（`va` = 第一处） |
| `X hdma elem-skip` | `ch dir i why=ap moved` | AP 侧访问被拒绝 / 失败（同时有 `X pci dma-drop` 或 `dma-fail … who=hdma`） |
| `X hdma ap-wrote-local-chan` | `ch dir off val` | §2.1 |

比较工具（`tnorm.py` / `tdiff.py`）没有为这些行加规则【未做，属集成】；建议见规格 §6.3：`ap:?k` 的编号随 AP 侧缓冲区的页布局变化，`xfer` 的元素边界随散列表切法变化，稳定的是 `done` 行的 `bytes` / `crc` 与门铃次数。

---

## 6. 配置 a：原厂 `copro_hdma.ko` 与测试模块

### 6.1 H1：加载与 probe（规格 §4、§6.2 H1）

`stock/bringup/run-stock.sh --icount --hdma`（新增 opt-in 开关，把 `copro-modules.order` 里 `copro_hdma.ko` 的 `#OPT` 行放开；默认行为不变）。**结论：原厂 `copro_hdma.ko` 在模型上加载并 probe 成功，不需要任何新桩、不需要设备树片段**【确认】`logs/b6-a-h1-probe.log`（14/14 模块，verdict=PASS，7 s 墙钟）。观察到的事实与规格 §4.1 的静态推断逐条一致：

| 项 | 观察 |
|---|---|
| 加载 | `insmod 14 copro_hdma.ko rc=0 OK`，无 Unknown symbol、无 CRC 不符、无 CFI 失败 |
| VSEC | `No PCIe Vendor-Specific Extended Capability for DMA found` → 继续用静态默认值（规格 §4.1 预期的分支） |
| probe | `copro_dma_probe done`、`[STARTUP.Kernel.ModuleLoad] copro_hdma Load!`；platform 设备与驱动 `copro-pcie-hdma` 都在（按名字匹配，不走 OF） |
| dmaengine | 出现 `/sys/class/dma/dma0chan0 … dma0chan5`，即 **3 写 + 3 读 = 6 个通道** |
| 中断 | `/proc/interrupts` 里 6 条 `dw-edma-core:0000:00:02.0`，MSI 索引 **0、1、2、5、6、7** |
| 对其余模块的影响 | 其余 13 个模块的行为与现有配置 a 基线相同（copro_pcie probe、32 MSI、5 个 liteipc 域上线、握手超时等信息行不变） |

### 6.2 观察到的寄存器 / MSI 时序 vs 规格 §3.2

上线阶段的 HDMA 流量正好 **78 次 BAR0 访问**（77 写 + 1 读），与规格 §3.3 的预估"48 + 6×5"完全相符【确认】`out/bringup/b6-a-h1-probe/b6-a-h1-probe.transcript`：

| 规格 §3.2 的步骤 | 观察（方向块内偏移 → 值 × 次数） | 一致？ |
|---|---|---|
| 1 关引擎（8 通道 × 2 方向） | `int_setup`(+0x88) ← 5 ×16、`int_clear`(+0x8c) ← 5 ×16、`ch_en`(+0x00) ← 0 ×16 | 是，顺序也与主线 `dw_hdma_v0_core_off()` 相同 |
| 2 每通道 MSI 配置 | `msi_stop.lsb`(+0x90) / `.msb`(+0x94) ← `0x08090040` / 0 ×6、`msi_abort.lsb`(+0xa0) / `.msb`(+0xa4) ← 同值 ×6、`msi_msgdata`(+0xa8) ← **0、1、2（写通道 0–2）与 5、6、7（读通道 0–2）** | 是；而且**把规格 §2.5 里"向量 3/4/5 被映射成 5/6/7"的推断变成了确认**：读通道 0–2 确实用向量 5、6、7 |
| 3 启动序列（首个 chunk） | `ch_en` ← 1、读 `int_setup` → 5、`int_setup` ← **0x78**、`control1`(+0x34) ← 1、`llp.lsb` / `.msb`、`cycle_sync`(+0x18) ← 3、`doorbell`(+0x04) ← 1 | 是，顺序逐条等于主线 `dw_hdma_v0_core_start(first = true)` |
| 3 的"哑读 LL 区首字" | **在 transcript 里看不到**：LL 区经 inbound 窗口 8 落在 BAR4 的 RAM 别名上，读不陷入。不是没做，而是不可观测 | 规格可补一句 |
| 4 后续 chunk | 本次没有出现：最大的一次传输（6 MiB vmalloc）只有 55 个元素，远小于 `ll_max`；要覆盖多 chunk 需要 > 1364 段的缓冲（qtest 覆盖，见 §7） | — |
| 6 中断处理 | 读 `int_stat`(+0x84) → 1，写 `int_clear` ← 1 | 是 |
| 8 `ch_stat` 读取 | **一次也没有**（主线只在 terminate 的"假忙"判断里读） | 与规格一致 |

**与规格不符的两处**（都很小）：

1. **`msi_watermark` 从不写**。规格 §2.5 / §3.2 第 2 步说原厂"会写 `msi_watermark`（与主线 `ch_config` 同形）"；实际 6 个通道的方向块里偏移 0x98 / 0x9c 一次都没被写过——与主线 6.12 的 `dw_hdma_v0_core_ch_config()` 相同（它也只写 5 个寄存器）【确认】。规格那半句应删。
2. **`llp` 里是 Vivian 物理地址，不是 PCIe 总线地址**。观察值 `0x2_1248_0000`（读通道 0 的 LL 区 V 地址），而 BAR4 的总线基址是 `0x80_0000_0000`。规格 §2.2 / §2.6 说"AP 写的是总线地址，模型应按 iATU 翻译"，`docs/b7-boot-spec.md` §4.5 说是 V 地址——**后者正确**。模型两种都接受（§2.2），所以这一点不影响运行；规格 §2.6 的"推荐做法 (a)"应改成"先按本设备 BAR 判断，否则当 V 地址"。

### 6.3 测试模块与传输实验（规格 §4.2 第 1 条）

`stock/hdma-test/psl_copro_hdma_test/`（GPL-2.0，约 480 行 C），经既有 ACK 路线构建：`stock/hdma-test/build.sh` → `out/b6/hdma-test/psl_copro_hdma_test/psl_copro_hdma_test.ko`，`check_ko` 0 FAIL（vermagic、`struct module` 布局、44/44 导入 CRC、kCFI id 全部与原厂模块一致）【确认】`logs/b6-hdma-test-build.log`。只按规格 §3.1 声明原型（`copro_hdma_state/prepare/remote_addr_update/run/unprepare/send`），不含任何厂商头文件。

接口：debugfs `psl_copro_hdma_test/{state,cmd,result}`，命令 `xfer`（一次 `copro_hdma_send`）、`seg`（`prepare` + N×(`remote_addr_update` + `run`) + `unprepare`）、`par`（N 个内核线程并发）、`raw`（配置块布局探针）。每次调用输出一行稳定格式（`id= op= dir= remote= len= seed= buf= rc= crc= exp= match=`），图案字节 `(((i + seed) × 0x9e3779b1) mod 2^32) >> 24` 与模型钩子 `x-hdma-fill` / `x-hdma-sum` 用的是同一条公式与同一个 CRC-32，所以两侧可以直接比校验和。

**配置块的布局**（规格 §3.1 只给了字段集合，没给偏移）：先用 `raw` 命令按候选布局试，最小的一组可用取值是——块 64 字节，`type` @0（u32，0）、`dir` @4（u32，1 / 2）、AP 缓冲指针 @8（u64）、Vivian 远端地址 @16（u64）、长度 @24（u64）、通道偏好 @32（u8，0xff = 任意）【确认】`logs/b6-probe-p1.log`、`logs/b6-probe-p2.log`。证据（都来自 `raw` 探针的返回值与模型 transcript）：

- `dir = 1` 用**读**通道（数据 AP → Vivian），`dir = 2` 用**写**通道（Vivian → AP）：与规格 §2.3 的表一致【确认】。`dir = 3` 与长度 0 都被模块拒绝（返回 −5，没有任何 HDMA 寄存器流量）。
- 通道偏好字段真的被采纳：偏好 0 / 1 / 2 分别让传输落在通道 0 / 1 / 2，0xff 落在最小空闲通道【确认】`logs/b6-probe-p2.log`（transcript 的 `ch=` 与之一一对应）。
- 这组偏移是**可用的一组**，不是"原厂结构体的定义"：其它偏移（如把长度放 @24 但宽度 4）也可能可用，模块把它们做成模块参数，便于以后修正。

**演示脚本** `stock/bringup/b6-hdma-demo.sh`（配置 a，`--icount` 确定性配方；不改 `run-all.sh`）：场景文件先用 `x-hdma-fill` 把 Vivian 侧两段填成图案，然后测试模块跑 14 次传输——单元素双向、散列表双向（64 KiB / 32 KiB vmalloc）、6 MiB vmalloc（55 个 LL 元素）、同一通道 3 段（`seg`）、6 个并发请求双向交替（`par 6 3`）。运行后脚本自己核对：客户端 14 条结果全部 `rc=0 match=1`，且**客户端报的 14 个 CRC 与模型 `D hdma done` 行的 14 个 CRC 作为多重集相等**（= 引擎搬的字节正好是 AP 看到的字节），没有多余的 `X hdma` 行【确认】`logs/b6-hdma-demo-a.log`、`logs/b6-hdma-demo-a.check.txt`。两遍运行（`--rep2`）的 transcript **逐字节相同**（sha256 `3d97dcc6…`）【确认】`logs/b6-hdma-demo-a-rep2.log`。

**并发**：模型默认同步完成，所以 `par` 的 6 个线程在原厂的通道分配器里依次拿到同一个通道（transcript 全是 `ch=0`）；把完成延迟打开（`--device-props hdma-delay-us=…`）才会真正同时在飞。3+3 通道同时在飞的覆盖在 qtest 里（§7）。

### 6.4 原厂侧的两处行为观察（规格没有写到）

1. **中止在 AP 侧看起来像成功**。注入中止（`x-hdma-abort`）后，模型发的是中止 MSI、没搬数据，但 `copro_hdma_send()` 仍然返回 **0**【确认】`logs/b6-probe-abort.log`（id=1 rc=0，transcript 里是 `st=abort n=0`）。原因在主线：`dw_edma_abort_interrupt()` 也会 `vchan_cookie_complete()`，封装层的等待因此被唤醒并当作完成。**后果：调用者无法从返回值发现中止，只能自己校验数据**——这也是 §6.3 的脚本比较 CRC（而不是只看 `rc`）的原因。
2. **5 s 等待超时后通道不会被放回去**。把完成 MSI 推迟到 6 s（`hdma-delay-us=6000000`）：第一次 `send` 在 5 s 后打印 `copro_hdma_chan_start: DMA completion busy status` 并返回 0，之后的 `send` 直接失败——`copro hdma failed to get [1] channel`、`copro_hdma_chan_init err -22`、`hdma run failed`，返回 −22【确认】`logs/b6-probe-timeout.log`。这证实了规格 §3.1 的 5 s 等待上限，并补上一条：超时之后该通道在本次链路周期里不再可用。（该运行里延迟到期的完成落在了关机拆除之后，AP 已经清空 MSI 配置，模型按 §2.4 记 `D hdma msi … raw=1` 并做了一次裸写——这是实验安排造成的，不是模型缺陷。）
3. 另外两条错误路径的原厂反应：Vivian 侧地址不在 V RAM 映射里（`0x3_0000_0000`）→ 模型记 `X hdma v-miss`、按完成处理，AP 侧返回 0【确认】同上日志；下一次传输不受影响。

---

## 7. 验证

| 测试 | 结果 | 日志 |
|---|---|---|
| `qemu/test/qtest-vivian-iatu.py`（既有，改了 2 处检查，见 §1） | **103/103 PASS** | `logs/final-qtest-iatu.log` |
| `qemu/test/qtest-vivian-hdma.py`（新，接入 `qemu/test/run-all.sh`）：寄存器块与只读状态、关引擎循环不报诊断、本地通道诊断、双向单元素、5 元素链表、多 chunk（`first=0` 游标续走、CB 交替只记录）、`llp` 为 V 地址、无 TCB 的链接元素、非链表模式、经 `x-hdma-reg` 的 Vivian 本地通道、§2.7 全部错误情形（`ch_en`=0、`llp`=0 / 翻译不到 / 不在 RAM、4096 元素上限、自环、AP 地址无内存 / 落在本设备 BAR、V 地址不在 RAM）、注入中止、中断门控（屏蔽位、远端使能位、向量被屏蔽后补发、非本功能向量的裸写）、延迟完成与两种取消、**3+3 个 AP 通道同时在飞**、钩子与用法错误、两遍逐字节相同 | **173/173 PASS** | `logs/final-qtest-hdma.log` |
| `qemu/test/svc-unit`（新增 `test-hdma.c`，gcc + ASan + UBSan，主机、无 QEMU）：同样的语义面 + 字节 / 半字 / 64 位访问、复位、钩子解析的异常输入 | **355/355 PASS**（其中 HDMA 56 项） | `logs/final-qtest-svcunit.log` |
| 配置 a H1（加载冒烟） | PASS | `logs/b6-a-h1-probe.log` |
| 配置 a 传输演示 + 确定性（两遍逐字节相同） | PASS | `logs/b6-hdma-demo-a.log`、`-rep2.log`、`logs/b6-hdma-demo-a.check.txt` |
| 配置 a 布局探针 / 中止 / 超时 | 见 §6.3、§6.4 | `logs/b6-probe-p1.log`、`-p2.log`、`-abort.log`、`-timeout.log` |
| 全量回归 `./run-all.sh`（P0–P3 + B8 + 新 qtest） | 21/21 步骤 PASS（`b8-c` 一次偶发后重跑，§9） | `logs/b6-run-all.log`、`logs/b6-run-all-rest.log`、`logs/final-summary.log` |

**被动性（§1）的证据**：配置 a 的 P3 参考运行与 B8 的运行在新模型上重跑，结果见 §9；H1 之前的任何运行里 HDMA 流都只有 `A hdma` 行（原厂在加载 `copro_hdma` 之前从不碰这个块），没有一条 `S/D/X hdma`。

## 8. MODEL_VERSION

`MODEL_BUILD_TAG=b6 qemu/test/p3/model-version.sh --write` 重写：overlay 40 个文件，`overlay_tree_sha256=9b980a506f951939cff38c8bef4f1d03212792acf6416c76adaf402daadcbb83`，`qemu_binary_sha256=d8e9f10304c0eec3d8d8b74332061822ba926ac445259bc911ba34759532c4ab`（volume `psl-stageb-qemu`，构建 2026-12-11T18:02:55Z）。上一版（B8）：overlay `99bace79…`、二进制 `3810083a…`。

## 9. 全量回归

`./run-all.sh --log b6-run-all`（不加 `--force`，2026-12-11 18:22–18:37Z，14 分 43 秒），21 个默认步骤在新模型（二进制 `d8e9f103…`）上执行【确认】`logs/b6-run-all.log`、总表 `logs/final-summary.log`：

| 步骤 | 结果 |
|---|---|
| image / inputs / kernel / ack / drivers / dtb / userspace / payload | UP-TO-DATE 或 PASS（输入没变） |
| qemu | PASS：二进制 `d8e9f103…` = `qemu/MODEL_VERSION` |
| **tests** | **PASS：15/15，2122 项检查**（13 个 qtest + svc-unit + tools-selftest；含新 hdma 173 项与 svc-unit 的 56 项 HDMA） |
| p0 | PASS：13/13 模块加载、5/5 期望命中 |
| **run-a**（配置 a，P3 参考） | **PASS：9 个运行名 × 2 遍全部 verdict=PASS，9/9 逐字节确定**；与换模型之前的运行目录相比 **164 个结果文件里只有 18 个 `qemu.txt` 不同**（QEMU 二进制身份），transcript 与用户态输出全部相同——**B6 的模型改动对配置 a 的 P3 参考 transcript 没有影响**【确认】`logs/final-a-reproduction.log` |
| run-b | PASS：10 × 2 全 PASS、10/10 确定；170/170 个文件与上次**逐字节相同** |
| run-c | PASS：10 × 2 全 PASS、10/10 确定；190 个文件里 20 个 `qemu.txt` 不同，其余相同 |
| **compare**（P3 矩阵） | **PASS：语义 27/27、不截断 27/27 IDENTICAL、strict b-c 9/9**；批处理容差（O-2）在 4/27 对里作信息出现——与 B8 冻结时相同 |
| b8-build / b8-a / b8-b | UP-TO-DATE / PASS（5 × 2 全 PASS，5/5 确定） |
| b8-c | 第一次 FAIL：配置 c 的 `sensor-abi` 两遍 raw transcript 不同；差异**只是用户态 LiteRPC 帧的第 0 字节（随机起始 seqno，N5 / N14 掩码的那一个字节）**，用户可见输出（`sensor-tap.txt`）逐字节相同【确认】第一次的 `logs/b8-final-run-c.log`。重跑同一步骤（`./run-all.sh --from b8-c`）得到 5/5 DETERMINISTIC【确认】`logs/b8-final-c-determinism.log`、`logs/b6-run-all-rest.log`——**偶发**，与 HDMA 无关（该步骤的模块表与 payload 都不碰 HDMA 块；seqno 由客体用户态 `CLOCK_MONOTONIC ^ pthread_self()` 播种，见 `device-spec.md` §14.3 N11） |
| **b8-compare**（B8 矩阵） | **PASS：用户输出 15/15 IDENTICAL、语义 15/15 PASS、strict b-c 4/5**——与 B8 冻结时相同 |
| summary | PASS |

即：`b8-c` 一次偶发之后，`./run-all.sh --from b8-c` 的三个剩余步骤全部通过（"done, all selected steps passed"）。配置 a 的 P3 与 B8 transcript 除二进制身份外没有变化。

## 10. 未做 / 遗留

- 比较工具（`tnorm.py` / `tdiff.py`、`tdiff-allow.txt`）没有为 `hdma` 流的新 `S/D/X` 行加规范化规则（规格 §6.3 的建议）：这属于集成阶段，B6 的差分场景 H12（配置 a vs b）还不能跑。
- 没有把任何步骤加进 `run-all.sh`（按分工由集成方接入）；`stock/bringup/b6-hdma-demo.sh` 与 `--hdma[-test]` 开关都是 opt-in。
- 规格 §6.2 的 H5（多 chunk）、H6 / H7（并发、排队）在 **qtest** 里覆盖，在**配置 a 上没有**：原厂路径要 > 1364 个散列表段（> 5 MiB 的高度碎片化 vmalloc 缓冲）才会分 chunk，而并发要打开完成延迟才能真正重叠。H9（5 s 超时）与 H8（中止）在配置 a 上做了（§6.4），H10（stall 门禁）、H11（PM / 链路周期）没做——需要同时加载 `psl_copro_testctl`，而 `--hdma-test` 目前只接一个模块。
- 配置 b（主线 `dw-edma` + clean-room glue）由另一位作者进行；本文只保证模型侧接口（§2–§5）。
- U1（cycle / CB 的真实语义）、U5（复位值）、U6（真实硬件的错误行为）、U8（完成延迟与合并）仍是未知；模型的选择见 §2.2、§2.4、§2.5。

---

## 11. 集成注（集成作者补，2026-12-11；原文保留）

§10 的"未做 / 遗留"在集成阶段已处理，细节在 `docs/b6-integration.md`：

- **比较工具的 `hdma` 规则**：`qemu/test/tnorm.py` 新增规则 **N20**（六条规范化，每条带理由：按通道 / 方向分流、`llp` 归一到它指向的 V 地址、MSI 配置按"引擎会用的值"比较、AP 侧元素地址掩码、`b6:<tag>` 场景标记与 `~` 并发场景的多重集语义、连续元素合并）。H12 因此可以跑：`xfer`、`conc`、`errors` 三个运行名在 a-b / a-c / b-c 上**语义 9/9 IDENTICAL**，没有新增任何 `tdiff-allow.txt` 条目。
- **接进 `run-all.sh`**：默认步骤 `b6-build`、`b6-a`、`b6-b`、`b6-c`、`b6-compare`（每个运行名跑两遍判定确定性），可选 `b6-debug`；运行目录 `out/b6/final/`。
- **配置 a 上补跑的场景**：H5（多 chunk，用"互不相邻的页"构造，不再依赖高度碎片化的 `vmalloc`）、H6 / H7（同步与真并发两种）、**H10（stall 门禁）**、**H11（挂起 / 恢复与链路周期）**——即 §10 列为"在配置 a 上没有"的那几项，结果见 `docs/b6-integration.md` §4.1。
- §6.4 的两条原厂观察在与主线的对照里成了 **F3 / F4**（中止与丢中断在 AP 侧都报成功），另外新发现 **F6**：原厂通路对小 / 非页对齐的 AP 缓冲会搬错地址却返回成功（主线 `dw-edma` 在同样的 26 个用例上全对）。
- §9 记的 `b8-c` 偶发不确定性**已定位到 QEMU 的 icount 时钟 warp 竞态并修掉**（`qemu/patches/0003-*.patch`），与 HDMA 无关：`docs/b6-integration.md` §6。`qemu/MODEL_VERSION` 因此重新冻结（overlay 未变，二进制 `831d5d9d…`）。
- 模型的**被动性**在本阶段又验证了一次：换上新二进制后配置 b 的 170 个 P3 结果文件逐字节不变，a / c 只有 `qemu.txt` 不同。
