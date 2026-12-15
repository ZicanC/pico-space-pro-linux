# B6 AP 侧驱动：主线 `dw-edma` + glue `psl_vivian_hdma` + 测试客户端 `psl_hdma_test`

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

范围：洁净室拆分里**实现侧**的交付物。规格只有一份：`docs/b6-hdma-spec.md`（下称"规格"，§ 号均指它）。
本文 §1（测试客户端的用户可见结果格式与场景表）**先于实现写出**，供原厂侧测试（`stock/hdma-test/`，调用原厂模块 API）的作者对齐；其余各节是实现完成后的记录。

---

## 1. 测试结果格式与场景表（与原厂侧测试的约定）

### 1.1 图案与校验值

- **图案**：一次传输的 AP 侧缓冲第 `i` 个字节（`i` 从 0 起）是

  ```
  pat(seed, i) = (u8)(((u32)(seed + i) * 0x9E3779B1) >> 24)        /* 32 位无符号回绕 */
  ```

- **校验值**：标准 CRC-32（zlib / IEEE 802.3，`crc32_le(~0, buf, len) ^ ~0`），对**整个 AP 侧缓冲**计算：`h2d` 是发出去的数据，`d2h` 是收到的数据。Python：`zlib.crc32(bytes)`。
- **方向名**：`h2d` = AP → Vivian（原厂 `dir = 1`，引擎**读**通道，dmaengine `DMA_MEM_TO_DEV`）；`d2h` = Vivian → AP（原厂 `dir = 2`，引擎**写**通道，`DMA_DEV_TO_MEM`）。规格 §2.3。
- **Vivian 侧地址**默认 `0x210b00000`（`hdma_transfer` 区，规格 §4.2）。第 `j` 个并发作业用 `remote + j × roundup(len, 0x1000)`。
- **有效种子**：作业 `j`、第 `i` 次迭代用 `seed + (j << 16) + i`。

### 1.2 结果行（稳定输出：不含时间、不含 AP 侧地址、不含通道号）

每次传输一行，一次运行（一条命令）结束一行汇总。两种行都以 `hdma-test: ` 开头，字段顺序固定，字段间一个空格：

```
hdma-test: RESULT tag=<tag> job=<j> iter=<i> dir=<h2d|d2h> len=<十进制> remote=0x<十六进制> seed=<十进制> status=<st> crc=0x<8 位十六进制> verify=<v>
hdma-test: SUMMARY tag=<tag> total=<n> ok=<n> failed=<n>
```

| 字段 | 取值 |
|---|---|
| `tag` | 调用者给的场景名（`[A-Za-z0-9_.-]`，最长 31 字符），缺省 `-` |
| `status` | `ok`；`aborted`（引擎报中止）；`timeout`（等完成超时，缺省 5000 ms，同原厂的 5 s）；`error:<负的 errno 十进制>`（提交前失败：没有通道、映射失败、prep 失败……） |
| `crc` | `status=ok` 时按 §1.1；否则 `0x00000000` |
| `verify` | `d2h` 且要求校验时：`ok` 或 `fail@<第一个不符字节的偏移>`（期望值 = `pat(有效种子, i)`）；其余情形 `skip` |
| `SUMMARY` | `total` = RESULT 行数；`ok` = `status=ok` 且 `verify` ≠ `fail@…` 的行数；`failed` = 其余 |

RESULT 行按 (job, iter) 升序输出（并发作业的结果先收集、全部结束后再按序输出），所以并发场景的输出也是确定的。
其它以 `hdma-test: INFO` 开头的行**不参与比较**：每条 RESULT 前面有一条 `INFO tag= job= iter= dir= chan=<dmaengine 通道名> segs=<sg 段数> buf=kmalloc|vmalloc`，通道名与段数依赖具体实现与调度，不可跨配置比较。

`loop` 操作 = 同一 (job, iter) 先 `h2d` 再 `d2h`（收进另一块缓冲并校验），输出两行 RESULT（先 `h2d` 后 `d2h`）。
`mix` 操作 = 偶数作业做 `h2d`，奇数作业做带校验的 `d2h`（要求该处事先已由同参数的 `h2d` 写入）。

### 1.3 `psl_hdma_test` 的接口（配置 b / c）

debugfs 目录 `/sys/kernel/debug/psl_hdma_test/`：

- `run`（只写）：一行命令 `<op> [key=value ...]`，写操作在整次运行结束后才返回（同步）。`op` ∈ `h2d` `d2h` `loop` `mix`。
- `result`（只读）：最近一次运行的全部 `hdma-test:` 行（RESULT、SUMMARY、INFO）；同样的行也进内核日志。

| key | 缺省 | 含义 |
|---|---|---|
| `tag` | `-` | 场景名 |
| `len` | 4096 | 每次传输的字节数（1 … 16 MiB；`buf=kmalloc` 时上限 4 MiB） |
| `count` | 1 | 每个作业的迭代次数（≤ 1024） |
| `jobs` | 1 | 并发作业数（≤ 16；每个作业一个内核线程，各自申请一个通道；通道不够时等待最多 5 s 而不是立刻失败） |
| `chan` | `any` | `any` 或该方向的通道序号 0…2 |
| `buf` | `kmalloc` | `kmalloc`（连续，≤ 4 MiB）或 `vmalloc`（按页成段） |
| `seg` | 0 | 0 = 自然分段；n > 0 = 把缓冲切成每段 n 字节的 sg（用来做超过 `ll_max` = 1364 段的多 chunk 传输；仅 `buf=kmalloc`） |
| `remote` | `0x210b00000` | Vivian 侧地址 |
| `seed` | 1 | 图案种子 |
| `verify` | 1 | `d2h` 是否与图案比对（0 = 只报 crc，用于 Vivian 侧内容由模型钩子预置的情形） |
| `timeout` | 5000 | 等完成的毫秒数 |

模块参数 `device=<dev_name>`（缺省空 = 任意带 `DMA_SLAVE` 能力且方向匹配的 dmaengine 设备）。

### 1.4 场景表（对应规格 §6.2；b、c 跑同一份，原厂侧测试尽量给出同名同参数的行）

| tag | 规格 | 命令 | 说明 |
|---|---|---|---|
| `h2-h2d-4k` | H2 | `h2d tag=h2-h2d-4k len=4096 seed=1` | 单段 AP→Vivian |
| `h3-d2h-4k` | H3 | `d2h tag=h3-d2h-4k len=4096 seed=1` | 单段 Vivian→AP，读回上一条写入的内容并校验 |
| `h3-d2h-pre` | H3 | `d2h tag=h3-d2h-pre len=4096 remote=0x210c00000 verify=0` | Vivian 侧内容由模型钩子预置（有钩子时）；只比 crc |
| `h4-vmalloc-64k` | H4 | `loop tag=h4-vmalloc-64k len=65536 buf=vmalloc seed=2` | 多段 sg，一次门铃 |
| `h5-multichunk` | H5 | `loop tag=h5-multichunk len=89600 seg=64 seed=3` | 1400 段 > 1364 → 两个 chunk、两次门铃 |
| `odd-1` | — | `loop tag=odd-1 len=1 seed=4` | 最小长度 |
| `odd-4097` | — | `loop tag=odd-4097 len=4097 buf=vmalloc seed=5` | 非对齐长度 |
| `big-1m` | — | `loop tag=big-1m len=1048576 seed=6` | 1 MiB 连续 |
| `rep-16` | H13 | `loop tag=rep-16 len=4096 count=16 seed=7` | 同一通道连续 16 轮 |
| `chan-0/1/2` | — | `loop tag=chan-N len=4096 chan=N seed=8` | 每个通道各一次 |
| `h6-prefill` | H6 | `h2d tag=h6-prefill len=8192 jobs=2 seed=9` | 为 `mix` 预置 |
| `h6-bidir` | H6 | `mix tag=h6-bidir len=8192 jobs=2 seed=9` | 两方向并发 |
| `h7-4jobs` | H7 | `h2d tag=h7-4jobs len=4096 jobs=4 count=4 seed=10` | 同方向 4 个作业、3 个通道 |
| `h7-4jobs-rd` | H7 | `mix`→`d2h tag=h7-4jobs-rd len=4096 jobs=4 count=4 seed=10` | 读回并校验 |
| `h8-abort` | H8 | `h2d tag=h8-abort len=4096 seed=11`（模型钩子先注入中止） | `status=aborted` |

### 1.5 规格 §6.2 里**不**在 b / c 侧跑的场景

| 场景 | 为什么 |
|---|---|
| H1 加载冒烟 | 配置 a 的事（原厂模块表放开 `copro_hdma`）。b / c 侧的等价物是每次运行开头的 `CHECK probe channels=6 device=psl_vivian.hdma.0` 与驱动的 probe 日志 |
| H9 超时 | 需要把完成 MSI 延迟到 5 s 以上（模型钩子 `x-hdma-delay`）。在主线 `dw-edma` 上做这件事会**永久毒化该通道**，之后整个设备的 `dma_request_chan()` 全部失败（§3.2 第 2 条），一次就会毁掉同一次启动里后面的全部场景；因此不列入标准场景表。想单独验证时：`x-hdma-delay 6000000` 后 `run h2d tag=h9 timeout=1000`，结果行是 `status=timeout` |
| H10 stall 门禁 | `psl_copro_testctl` 的 stall 开关是原厂栈（配置 a）的接口；我们的栈里 stall 只影响 B1 的子驱动，`dw-edma` 不查它 |
| H11 链路周期 / PM | 链路周期在 b / c 侧由 `own` 阶段的端点 unbind / bind 覆盖（通道 6 → 0 → 6，之后传输照常）；运行时 PM 不在 P3 范围内（`driver-plan.md`） |
| H12 原厂 vs 主线差分 | 需要配置 a 的结果，由原厂侧测试的作者提供（`stock/hdma-test/`）；本文 §1 的结果格式就是为此约定的，对齐办法见 §1.6 |

### 1.6 与原厂侧测试（`stock/hdma-test/psl_copro_hdma_test`）的对齐

原厂侧的测试模块独立地选了自己的结果行格式（`… id=<n> op=<名> dir=<1\|2> remote=0x… len=0x… seed=<s> buf=k\|v rc=<r> crc=0x… exp=0x… match=0\|1`）。**两边的两个关键定义完全一致**，所以数值可以直接比：

- 图案 `pat(seed, i) = ((seed + i) * 0x9E3779B1) >> 24`（§1.1），
- 校验值 = AP 侧缓冲的 zlib / `crc32_le(~0, …) ^ ~0` CRC-32（§1.1），
- 模型侧 `x-hdma-sum` 的 CRC-32 也是同一个定义（`docs/b6-model.md` §4）。

做 H12 比较时按下表映射（字段名不同、语义相同），比较的是 `(len, seed, 方向, remote)` → `(crc, 成功/失败, 内容是否相符)` 这个函数：

| 本文（b / c） | 原厂侧（a） |
|---|---|
| `dir=h2d` | `dir=1` |
| `dir=d2h` | `dir=2` |
| `len=<十进制>` | `len=0x<十六进制>` |
| `status=ok` | `rc=0` |
| `status=aborted` / `timeout` / `error:<e>` | `rc=<负值>` |
| `crc=0x…` | `crc=0x…`（同定义） |
| `verify=ok` / `fail@<off>` | `match=1` / `match=0`（本文多给第一个不符字节的偏移） |
| `tag=<场景名>` | `op=<名>` + `id=<序号>` |

（实现与实跑结果见 §2 起。）

---

## 2. 交付物

| 路径 | 内容 | 行数 |
|---|---|---|
| `drivers/psl_dw_edma/dw-edma/*`、`dmaengine.h`、`virt-dma.h` | **主线 6.12.58 `drivers/dma/dw-edma` 的逐字节副本**，一行未改（`README.md` 列出每个文件的来源与 sha256） | 3061（主线原样） |
| `drivers/psl_dw_edma/Kbuild` | 把那份副本编成外部模块 `psl_dw_edma.ko`（不编 `dw-edma-pcie.c`） | 21 |
| `drivers/psl_dw_edma/README.md` | 出处、校验和、为什么不带 `virt-dma.c`、为什么不编 PCI 外壳 | — |
| `drivers/psl_vivian_hdma/psl_vivian_hdma.c`、`Kbuild` | **glue**：B1 下面的 auxiliary 子驱动，填 `struct dw_edma_chip` 并调 `dw_edma_probe()` / `dw_edma_remove()` | 388（代码 281）+ 10 |
| `drivers/psl_hdma_test/psl_hdma_test.c`、`Kbuild` | 通用 dmaengine 测试客户端（§1 的 debugfs 接口与结果格式），不含任何 Vivian 专有知识 | 643（代码 534）+ 7 |
| `drivers/test/b6/run-hdma.sh`、`payload/run.sh` | b / c / bd / b1 四种配置各一次启动 + 逐字节比较 | 140 + 144 |
| 共享文件的改动（全部是可选开关，默认行为不变） | `drivers/build.sh`：`HDMA=1` 三个模块进 `ORDER`、依赖链裁剪、`modules-hdma.list`、对**主线副本**不加 `W=1`（`C=1`/`WERROR`/`KMI_STRICT` 照旧） | +31 行 |

**对 B1（`psl_vivian_pci`）的改动：0 行。** glue 不改父驱动，而是照 `psl_time_sync` 的做法用 PCI 总线通知器，在每个绑定到 `psl_vivian_pci` 的端点下面自己加一个 auxiliary 设备 `psl_vivian.hdma.<n>`（`BOUND_DRIVER` 时加、`UNBIND_DRIVER` 时删，加载时扫一遍已绑定的端点），需要的资源全部来自 B1 **已有的导出接口**：

| glue 要的东西 | 用的 B1 接口（已存在） |
|---|---|
| 寄存器块 BAR0+0x4000 | `psl_vivian_region(PSL_VIVIAN_RGN_HDMA)` → `virt` |
| 每通道 LL 区（BAR4 两块，映射 + 总线地址） | `psl_vivian_region(PSL_VIVIAN_RGN_HDMA_LL_WR/_RD)` + `pcibios_resource_to_bus()` |
| MSI 向量（0–2 写、5–7 读；或 1 个共用） | `psl_vivian_irq_claim()` / `psl_vivian_irq_release()` / `psl_vivian_irq()` |
| dmaengine 设备、DMA 掩码、辅助设备生命周期 | `psl_vivian_pdev()`、`psl_vivian_aux_create/destroy()`、`psl_vivian_from_dev()` |

构建与运行：

```sh
HDMA=1 drivers/build.sh mainline psl_dw_edma      # 另有 DEBUG=1、stock 两个目标
drivers/test/b6/run-hdma.sh b c compare           # 另有 bd（debug 内核）、b1（单向量）
```

不带 `HDMA=1` 时 `drivers/build.sh` 完全看不到这三个模块；带 `HDMA=1` 另写一份 `modules-hdma.list`（= 默认列表 + 三个模块），`modules.list`、`modules-sensor.list`、`modules.tsync.list`、`modules-b8.list` 以及其它模块的 `.ko` **逐字节不变**（见 §7）。

---

## 3. 裁定：主线 `dw-edma` 能不能直接用？

**能。对主线代码的改动是 0 行**（既没有 patch 目录，也没有 `#ifdef`），全部适配都在 glue 里，一共 **281 行有效 C 代码**（含 100 多行注释的文件共 388 行）——规格 §5.3 估的"200–300 行"落在区间内。清单：

| 适配项 | 做法 | 行数量级 |
|---|---|---|
| 不用 `dw-edma-pcie.c`（PCI 功能已被 B1 绑定） | 自己做 auxiliary 子驱动，直接调 `dw_edma_probe()` | 样板 ~70 行（auxiliary 驱动 + 通知器 + 链表） |
| 布局（寄存器 BAR0+0x4000、3+3 通道、LL 在 BAR4、`EDMA_MF_HDMA_NATIVE`、远端即 `flags = 0`） | probe 里填 `struct dw_edma_chip` | ~45 行 |
| 中断（不能自己 `pci_alloc_irq_vectors`） | `ops->irq_vector` 回调 + 向量表 `{0,1,2,5,6,7}` + 向 B1 申领 | ~30 行 |
| `ops->pci_address` | **不需要**：数据两端的地址都来自 dmaengine 客户端（`dma_slave_config` 给 Vivian 侧，sg 表给 AP 侧），`ll_region_*.paddr` 由 glue 自己算 | 0 |
| VSEC | 不需要（主线的 VSEC 路径也不接受 HDMA native，规格 §5.2） | 0 |
| **多 MSI 的消息修正**（下面 §3.1，这是唯一一处"主线假设与本平台不符"） | probe 之后把每通道的 `msi_msgdata` 改成 `base \| 向量号` | 代码 12 行（+ 20 行注释说明） |
| `devm` 归属 | `dw_edma_probe()` 用 PCI 设备做 devm 分配（dmaengine 设备必须是 PCI 设备），所以 glue 用 `devres_open_group()`/`devres_release_group()` 把它圈起来，解绑时释放 | 6 行 |

另外两项**不需要**的东西，验证了规格的推断：

- **内核不用重编**：`CONFIG_DW_EDMA` 在 `out/kernel/{base,debug}/config` 里仍然是 `is not set`，三个目标都把那份主线副本当外部模块编（`ccflags-y += -DCONFIG_DW_EDMA_MODULE=1`，这样 `<linux/dma/edma.h>` 的 `IS_REACHABLE(CONFIG_DW_EDMA)` 分支给出真原型而不是 `-ENODEV` 桩）。**内核与所有既有结果的输入戳没有变化**（`input_stamp=b1c7451e…`、`image_sha256=08bb4f0f…` 照旧），P0–P3 / B8 的产物一个都没有失效。
- **不需要带 `drivers/dma/virt-dma.c`**：原厂 GKI 的 `Module.symvers` 里 `vchan_init`、`vchan_tx_submit`、`vchan_tx_desc_free`、`vchan_find_desc`、`vchan_dma_desc_free_list`、`dma_async_device_register/unregister`、`dma_async_tx_descriptor_init`、`dma_get_any_slave_channel`、`get_cached_msi_msg` **全部存在且在允许导入名单里**；`check_ko.py` 对 `psl_dw_edma.ko` 的判定是 `imports 42/42 resolve with matching CRC and are permitted`，导出 `dw_edma_probe` / `dw_edma_remove` 也正常。配置 c 不需要任何桩或补丁（规格 §5.3 的 U10 关闭）。

### 3.1 唯一的真实不兼容：多 MSI 下 `get_cached_msi_msg()` 对所有向量返回同一条消息

端点的 32 个向量来自**一个 PCI MSI 能力**（multi-MSI，不是 MSI-X），Linux 对这种设备只保留**一个** `struct msi_desc`，`pci_msi_domain_write_msg()` 只为第一个向量写消息。`dw_edma_irq_request()` 对每个 IRQ 调 `get_cached_msi_msg()`，拿回的因此都是**向量 0 的**地址与数据，于是 `dw_hdma_v0_core_ch_config()` 把同一个 `msi_msgdata` 写进全部 6 个通道。

实测确认（第一次运行，修正前）：transcript 里 6 个通道的 `msi_msgdata`（`hdma+0xa8/0x1a8/0x2a8/…`）全是 `0x00000000`、地址全是 `0x08090040`；读通道完成时模型发的是 `D hdma msi ch=0 dir=rd … v=0`，落到向量 0——而向量 0 挂的是 `dw_edma_interrupt_write`，只查写通道，于是**读方向（AP→Vivian）的传输永远等不到完成**（`status=timeout`），虽然数据已经搬对了（模型校验和与 AP 侧图案一致）。那次运行的日志已被修正后的同名运行覆盖（`logs/b6-drv-run-b.log`、`out/b6/b/`），现象与数值记录在本节。

多 MSI 的硬件约定是**设备自己**按 `data = base_data | n` 形成向量 n 的消息（低位由 `pci_alloc_irq_vectors()` 的对齐保证为 0），而 HDMA 引擎是照 `msi_msgdata` 原样发，所以这件事必须由软件做。glue 的做法（`psl_hdma_fix_msi_data()`）：`dw_edma_probe()` 返回后读回写通道 0 的 `msi_msgdata` 当 base，再给 6 个通道各写一次 `base | 向量号`。

- 代价：12 行代码、每次 probe 多 6 次寄存器写（transcript 里能看到，紧跟在规格 §3.2 第 2 步那轮通道配置流量之后）。
- 替代方案（已实测）：`nr_irqs=1`。主线在只有一个向量时把所有通道挂到 `dw_edma_interrupt_common`（两个方向都查），**不需要任何修正**。配置 b1 就是这一档，结果与 6 向量档**逐字节相同**（§6）。
- 还有一种做法是给主线加一个"平台提供 MSI 消息"的回调（约 10 行 patch）。**没有采用**：那就不再是"主线原样"了，而 glue 侧 12 行能等价解决。
- 这条与原厂的关系：原厂模块按规格 §2.5 为 6 个通道申请**各自**的向量并写入"该向量的已缓存 MSI 消息"。在同样是 multi-MSI 的真机上，它要么也要做同样的修正，要么依赖别的途径拿到正确数据——本任务没有、也不会去反汇编它来确认；这里只记录：**主线路线在本平台需要这 12 行，否则读方向不可用**。

### 3.2 顺带读出的主线缺陷（未修，不影响本阶段）

1. `dw_hdma_v0_core_ch_status()` 调用 `GET_CH_32(dw, chan->id, chan->dir, ch_stat)`，而宏的形参是 `(dw, dir, ch, name)`——**两个参数颠倒**，读到的是另一个通道/方向的 `ch_stat`。只有 `device_terminate_all()` 的"假忙"判断会走到它，我们没有改，也没有触发（没有丢中断的情形了）。
2. **一次丢失的完成中断会永久毒化一个通道**：`dw_edma_device_terminate_all()` 在 `status == EDMA_ST_BUSY` 时只置 `request = EDMA_REQ_STOP`（要靠下一次中断落实），`dw_edma_free_chan_resources()` 自旋 5 秒后放弃，通道停在 `EDMA_ST_BUSY`，之后 `dw_edma_alloc_chan_resources()` 一直返回 `-EBUSY`；又因为 `__dma_request_channel()` 遇到 `alloc` 失败就整体失败，**整个设备的后续 `dma_request_chan()` 全部失败**（修正前那次运行里，所有后续 `h2d` 都是 `error:-16`）。属于主线行为，记录在此供对比分析使用。
3. `W=1` 下 clang 对主线副本报两处 `unused function`（`dchan2dev`、`chan2dev`，`dw-edma-core.c` 里的 `static inline`）。因为是原样副本，`drivers/build.sh` 对 `psl_dw_edma` **不加 `W=1`**（`C=1` 稀疏检查、`WERROR=1`、`KMI_STRICT=1` 仍然开着，0 警告 0 错误）。

---

## 4. glue 的设计要点

- **绑定**：PCI 总线通知器 + 自建 auxiliary 设备（与 `psl_time_sync` 同形），所以默认模块表、既有驱动二进制与 P3/B8 的 transcript 完全不受影响；不加载就等于不存在。
- **dmaengine 设备 = PCI 设备**（`chip->dev = &pdev->dev`），与 `dw-edma-pcie` 一致：客户端用 `chan->device->dev` 映射缓冲，拿到的是端点的 32 位 DMA 掩码与同一个 iommu 域。副作用是 `dw_edma_probe()` 的 `devm_*` 挂在 PCI 设备上，所以 glue 用 devres group 圈起来，`remove` 里 `dw_edma_remove()` 之后立刻释放——auxiliary 驱动反复解绑 / 绑定不会泄漏（配置 bd 的 kmemleak 报告为空，§6）。
- **向量**：默认 6 个（写 0–2、读 5–7，与规格 §2.5 的原厂向量一致），`nr_irqs=1` 可切到单向量。向量向 B1 申领（`vec_owner` 里能看到 `psl_vivian_hdma`），remove 时按逆序释放。
- **`ll_region_*`**：`vaddr.io` = BAR4 映射 + 区内偏移，`paddr` = **BAR4 的 PCIe 总线基址** + 偏移（`pcibios_resource_to_bus()`），每通道 0x8000 → `ll_max = 1364`，与规格 §2.2 一致。实测 `llp` 写入 `0x80_0640_0000` / `0x80_0648_0000`，模型按 iATU 翻译成 `bar4+0x6400000`（transcript `S hdma start … llp=bar4+0x6400000`）。
- **`dt_region_*` 不填**（全 0）：规格 §2.2 说 AP 侧不用数据区；主线只把它塞进 `chan->vc.chan.private`，我们的客户端不读。
- **没有设备树**：按 PCI 身份与 auxiliary 名字匹配，和其它 B 驱动一样。

---

## 5. 测试客户端的实现要点

`psl_hdma_test` 是**通用** dmaengine 客户端（没有一行 Vivian 专有知识，连寄存器都不碰）：`dma_request_channel()`（过滤器：可选 dmaengine 设备名 + 方向能力 + 该方向内的通道序号）→ `dmaengine_slave_config()`（远端地址写 `dst_addr` 或 `src_addr`）→ `dma_map_sgtable()` → `dmaengine_prep_slave_sg()` → `dmaengine_submit()` + `dma_async_issue_pending()` → 等 `callback_result`。方向按主线 remote（inverted）语义：`h2d` = `DMA_MEM_TO_DEV`（读通道），`d2h` = `DMA_DEV_TO_MEM`（写通道）。

- 通道被占满时在等待队列上等（最多 5 s）而不是立刻失败（场景 H7）。
- 超时（默认 5000 ms，与原厂的 5 s 等待一致）会 `dmaengine_terminate_sync()`，然后**故意泄漏**缓冲、映射与回调上下文并 `__module_get()` 把模块钉住：引擎或迟到的中断可能还会碰它们。
- 多段：`buf=vmalloc` 每页一段，`seg=N` 把 `kmalloc` 缓冲切成 N 字节的段（`seg=64`、89600 字节 → 1400 段 > `ll_max` 1364 → 两个 chunk、两次门铃，实测如此）。
- 输出：并发作业的结果先收集，全部结束后按 (job, iter) 升序打印，所以并发场景的输出也是确定的。
- checkpatch `--strict` 的结果：glue **0 errors 0 warnings 0 checks**；测试客户端 0 errors 0 warnings **3 checks**，三条都是"结果行的格式字符串超过 100 列"——格式字符串按内核惯例不折行（否则 `grep` 不到完整的行格式），有意保留。

---

## 6. 运行结果

六次启动（`drivers/test/b6/run-hdma.sh`：b、c、b1、bd 各一次，b 与 c 各再跑一遍 `REP=2`），模型 = `qemu/MODEL_VERSION` 的 B6 引擎（`x-hdma-*` 钩子齐备），每次都是确定性配方（`-icount`）：

| 配置 | 内核 / 模块表 | 结果 | 日志 |
|---|---|---|---|
| **b**（另有 `REP=2` 的重跑） | 6.12.58-stageb + `mainline/base/modules-hdma.list` | probe：6 条 dmaengine 通道（`dma0chan0..5`）、6 个 MSI（irq 17/18/19/22/23/24，`vector 0/1/2/5/6/7 owner psl_vivian_hdma`）；common **75/75 ok**、6 条模型校验和全部 `match`；own 20 条（含 2 条故意注入的 `aborted`）、4 条生命周期检查；**内核问题行 0** | `logs/b6-drv-run-b.log`、`out/b6/b/` |
| **c**（另有 `REP=2` 的重跑） | 原厂 GKI + `stock/modules-hdma.list` | 与 b 相同（75/75、20、0 问题行） | `logs/b6-drv-run-c.log`、`out/b6/c/` |
| **b1** | 同 b，但 `psl_vivian_hdma nr_irqs=1` | 与 b 相同（75/75、20、0 问题行）。transcript 对比：b 的完成 MSI 分布在 `v=0/1/2/5/6/7` 六个向量上、probe 里写 39 次 `msi_msgdata`（dw-edma 的 6 次 + §3.1 修正的 6 次 × 链路周期数）；b1 全部是 `v=0`、写 18 次，`/proc/interrupts` 只有 irq 17 在计数 | `logs/b6-drv-run-b1.log`、`out/b6/b1/` |
| **bd** | debug 内核（KASAN / lockdep / DMA-API debug / kmemleak）+ `mainline/debug/modules-hdma.list` | 75/75、20、**0 问题行**、kmemleak 0 行；详见 §6.2 | `logs/b6-drv-run-bd.log`、`out/b6/bd/` |

### 6.1 比较（`out/b6/drv-compare.txt`、`logs/b6-drv-compare.log`）

```
common b vs c: IDENTICAL          own b vs c: IDENTICAL
common b vs b1: IDENTICAL         own b vs b1: IDENTICAL
common b vs bd: IDENTICAL         own b vs bd: IDENTICAL
common b vs b-rep2: IDENTICAL     own b vs b-rep2: IDENTICAL
common c vs c-rep2: IDENTICAL     own c vs c-rep2: IDENTICAL
transcript b vs b-rep2: IDENTICAL transcript c vs c-rep2: IDENTICAL
COMPARE: PASS
```

即：**用户可见结果在 b、c、b1、bd 四种配置上逐字节相同**（`common` 75 行结果 + 汇总，sha256 `cd3a7d72…`；`own` 20 行，sha256 `9ffdcfff…`），而且同一配置重跑两遍连**设备级 transcript 都逐字节相同**（场景 H13）。

场景覆盖（§1.4 全部跑到）：单段双向、模型预置内容的读出、`vmalloc` 多段 64 KiB、1400 段双 chunk、长度 1 / 4097 / 1 MiB、同通道连续 16 轮、指定通道 0/1/2、双向并发、4 作业抢 3 通道（排队而非失败）、注入中止后同一通道继续可用、auxiliary 解绑 / 绑定、端点解绑 / 绑定（通道数 6 → 0 → 6，之后传输照常）。6 条 `CHECK … vram … match` 是模型侧 `x-hdma-sum` 的 CRC-32 与 AP 侧缓冲 CRC-32 的逐项相符（4 KiB、64 KiB、89600、1 MiB，以及模型 `x-hdma-fill` 预置内容的读回）。

### 6.2 debug 内核（bd）

`out/drivers/mainline/debug/modules-hdma.list`（KASAN、lockdep、DMA-API debug、kmemleak、`DEBUG_OBJECTS` 等）上跑同一份 payload：

- common **75/75 ok**、6 条模型校验和 `match`；own 20 条（2 条注入中止）、4 条生命周期检查——与 b 的稳定输出相同。
- **内核问题扫描 0 行**：没有 KASAN / UBSAN 报告、没有 lockdep 的死锁或不一致、没有 `DMA-API:` 投诉（映射全部配对解除，`dma_map_sgtable` / `dma_unmap_sgtable` 成对）、没有 `WARNING` / `BUG` / `refcount_t` / `Call trace`。
- **kmemleak 两轮扫描后报告 0 行**：`dw_edma_probe()` 的 devm 分配经 devres group 在 auxiliary 解绑时释放，auxiliary 与端点各一轮 unbind / bind 之后没有残留。
- 时间：debug 内核上每个传输慢得多（整个 payload 约 78 秒客体时间，b 是 2.8 秒），并发作业的通道选择因此与 b 不同（`x-hdma-state` 里 b 是 `rd0` 做了 43 次，bd 分散成 `rd0` 35 次、`rd1` 6 次、`rd2` 4 次），但**用户可见结果（`common.txt`、`own.txt`）仍然逐字节相同**——差别只在 `INFO` 行的通道名，§1.2 已把它排除在比较之外。

---

## 7. 默认行为不变的证明

- `drivers/build.sh` 之外没有改动任何既有文件；B1（`psl_vivian_pci`）**0 行改动**。
- 构建前后对全部已发布产物做 sha256 对照（45 个文件 → 57 个文件）：**原有 45 个条目一条不变**，新增的 12 个全部是 B6 自己的（三个模块 × 三个目标的 `.ko`，三个 `modules-hdma.list`）。只构建 B6 三个模块时 `modules.list` / `modules-sensor.list` / `modules.tsync.list` / `modules-b8.list` 的 sha256 与改动前**完全一致**。
- 另外跑了一次默认路径的构建（`drivers/build.sh mainline psl_copro_als`，不带 `HDMA=1`，`logs/b6-drv-build-default-check.log`）：`psl_copro_als.ko` 的 sha256 与改动前**逐字节相同**（`6999b7d9…`，说明构建仍然可复现），重新生成的 `modules.list`（9 个模块）与 `modules-sensor.list`（11 个模块）**除首行的生成时间戳注释外内容相同**（时间戳本来每次构建都会变，是既有行为）；`modules-hdma.list` = 默认列表的 9 行 + B6 的 3 行。
- `drivers/build.sh` 里只构建 HDMA 三个模块时（`mods[0]` 属于 `HDMA_MODS`）跳过全部列表生成，所以 B6 的构建不可能动到别的列表；CRC 自检覆盖全套 13 个模块（`CRC-CHECK: PASS 13 module(s)`）。
- 最后一次核对（本文写完时）：12 个既有列表文件（三个目标 × `modules` / `-sensor` / `.tsync` / `-b8`）里 `psl_dw_edma` / `psl_vivian_hdma` / `psl_hdma_test` 的条目数**全部是 0**，模块个数仍是 9 / 11 / 10 / 12；全部既有 `.ko` 的 sha256 与 B6 开工前一致。期间有并行会话重新生成过这些列表（首行时间戳变了，内容未变）并在跑 stock 启动，所以此后没有再重建任何已发布的 `.ko`。
- `HDMA` 未置 1 时三个模块不构建、不进 CRC 自检、不进任何列表。
- 内核配置、内核镜像、输入戳未变（§3）。

## 8. 洁净室声明

本文与 `drivers/psl_vivian_hdma`、`drivers/psl_hdma_test` 的作者只读过：`docs/b6-hdma-spec.md`（本阶段规格）、本仓库 `S/` 下自己的源码与脚本、以及**公开的主线 Linux 6.12.58 源码**（`drivers/dma/dw-edma`、`drivers/dma/{dmaengine,virt-dma}.h`、`include/linux/dma/edma.h`、`include/linux/dmaengine.h`）。没有反汇编或检视任何原厂二进制，没有读 `$WORK/re/**`，没有读规格作者的工作目录。`psl_dw_edma` 是主线源码的逐字节副本（出处与校验和见该目录的 `README.md`）。文中凡涉及原厂行为的说法，一律转述规格的结论并标注出处（§号），不含本作者的独立判断。

---

## 9. 集成注（集成作者补，2026-12-11；原文保留）

- **§1.5 列为"不在 b / c 侧跑"的场景**在集成阶段大部分跑了：H9（丢完成）在 `errors` 运行名里跑——确实如 §3.2 第 2 条所述会毒化通道，所以它排在该运行名的最后；H10（stall）与 H11（PM / 链路周期）在配置 a 的 `stock-pm` 运行名里跑（那是原厂栈的接口）。
- **§1.6 的对齐**落实为：原厂侧客户端加了一个与 `psl_hdma_test` **命令与结果行完全相同**的 debugfs 入口 `run`，于是 H12 用的是**同一份 payload**而不是字段映射表。本文 §1 约定的结果行格式即两边共用的格式。两个客户端另加了 `buf=frag`（互不相邻的页，稳定构造多 chunk）与 `off=`（缓冲内偏移，用于对齐探测）。
- **H12 的结果**：`xfer`（75 行结果）与 `conc`（48 行）的用户可见输出在 a / b / c 上**逐字节相同**，语义 transcript 在 `xfer` / `conc` / `errors` 上 9/9 IDENTICAL；真实差异 7 条见 `docs/b6-integration.md` §4。本文 §3.1 的多 MSI 修正是其中的 F2（规范化时按"引擎会用的值"比较，理由写在 N20 c）。
- **§3.2 的两处主线缺陷**原样收进 README §12.1 与 `docs/b6-integration.md`，表述为"对公开主线源码的阅读结论，建议上游核实"，未修改主线副本。
