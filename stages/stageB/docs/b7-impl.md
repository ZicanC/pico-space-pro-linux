# B7 实现记录：Vivian 启动（AP 侧软件部分）与 FAKE 引导端点

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

范围：阶段 B7 的**实现侧**交付物。规格只有一份：`docs/b7-boot-spec.md`（下称"规格"，§ 号均指它）。本文记录：容器解析库、合成镜像生成器、AP 侧启动驱动 `psl_vivian_boot`、设备模型里的引导阶段 `vivian-boot`、测试与结果、刻意差异、仍需真机日志才能回答的问题。
**硬件部分是空的**：上电、复位 GPIO、电源轨时序、PMIC、SPI 启动一行都没有实现，只有明确标注的桩（§5）。
标记：【确认】= 有运行日志或构建日志（路径在同一行）；【选择】= 实现侧的设计选择；【未做】。路径相对 `S = WORK/stageb-qemu`。

---

## 0. 结论

RESULTS_TABLE

单一入口：`scripts/b7-run.sh`（`all` = host → model → build → checkpatch → svcunit → qtest → e2e → debug → manual → compare；每步一行写进 `logs/b7-summary.log`）。

---

## 1. 交付物

| 路径 | 内容 |
|---|---|
| `drivers/psl_vivian_boot/psl_part_info.{c,h}` | `PART_INFO` 头、`VERSION_INFO` 尾、`c_misc` 记录、启动信息 16 字节、协议字（请求解码 / 回复编码）、命令行块、镜像表与固件文件名。**同一份源码**编进内核模块，也编进主机工具与单测（`__KERNEL__` 之外只用定宽整数与 `memcpy`） |
| `drivers/psl_vivian_boot/psl_boot_core.c`、`Kbuild` | AP 侧启动驱动（模块 `psl_vivian_boot.ko`） |
| `drivers/psl_vivian_boot/test/` | 主机测试：`run-host-tests.sh`、`test-part-info.py`、`fuzz-part-info.c` |
| `userspace/boot-tools/mk-part-info.py` | 合成镜像集生成器（确定性、无原厂内容） |
| `userspace/boot-tools/psl-part-info.c` | 围绕同一个解析库的主机小工具（打印字段、`--extract`、`--c-misc`、`--head N`） |
| `qemu/overlay/hw/misc/vivian/vivian-boot.{c,h}` | 模型里的引导阶段（状态机、V 内存接收器、校验、钩子） |
| `vivian-hdma.{c,h}`、`vivian-ipc.{c,h}`、`vivian-ep.{c,h}`、`vivian-types.h`、`meson.build` | 接线：HDMA 观察口（tap）、握手闸门与一次"重新判定触发"的入口、(4,c) 应答转发、15 个属性、模块生命周期（§4.6 逐条列出） |
| `qemu/test/qtest-vivian-boot.py` | 引导阶段的 qtest（测试脚本扮演 AP） |
| `qemu/test/svc-unit/test-boot.c`（+ `mock-env.c`、`svcu.h`、`run.sh`、`test-services.c` 的接线） | 引导阶段的主机单测（真 `vivian-boot.c` + 真 `vivian-hdma.c`，ASan + UBSan） |
| `drivers/test/b7/run-boot.sh`、`payload/run.sh`、`check-boot.py` | 端到端：配置 b / c / bd / bm 各一次启动 + 判定 + 比较 |
| `scripts/b7-run.sh` | B7 的单一入口 |
| 共享文件的改动 | `drivers/build.sh`：`BOOT=1` 时多一个模块 `psl_vivian_boot`、多一份 `modules-boot.list`（+19 行，默认路径不变）；`qemu/test/run-all.sh`：qtest 列表加一行 `boot`；`qemu/MODEL_VERSION` 重新冻结 |

没有改 `run-all.sh`、`README.md`、B1–B6 / B8 的任何驱动源码（`psl_vivian_pci` 0 行改动：本模块与 `psl_time_sync`、`psl_vivian_hdma` 一样用 PCI 总线通知器自己挂 auxiliary 设备）。

---

## 2. 容器解析（`psl_part_info`）

### 2.1 接受什么（= 规格 §2.3 的契约）

1. `hdr_size`（0x10，u64）必须是 0xd0（当前版）或 0x30（旧版），否则 `E_HDR_SIZE`。
2. 当前版：0x30 处的 `hdr_version` 必须等于 2，否则 `E_VERSION`。
3. 头部 CRC：CRC-32（zlib）覆盖 `[0, hdr_size)`，与紧随其后的 **u64** 字段按 64 位比较；存的值为 0 也判失败 → `E_CRC`（驱动里映射为 −74）。
4. 取 `blk_size`、`data_start_blk`、`data_size`；payload 偏移 = 两者相乘；**只用 `data_size` 的低 32 位**。
5. **不检查** magic、payload CRC（0xc8 处的值只读出来报告）、尾块。`data_size` = 0 合法（不传数据，照常回复长度 0）。

### 2.2 刻意的加固（规格说原厂不查；这里查，且只多拒绝"会越界"的输入）

| 加固 | 原厂 | 本实现 | 理由 |
|---|---|---|---|
| 交给解析器的缓冲区短于"头 + 8 字节 CRC 字段" | 固定读 4 KiB | `E_SHORT` | 永不越界读（主机工具 / 模糊测试会给短缓冲） |
| `blk_size × data_start_blk` 溢出 64 位 | 不查 | `E_OVERFLOW` | 否则偏移回绕 |
| payload 偏移 + `data_size` 超出容器（文件）大小 | 不查（原厂 mmap 分区，越界读到别的数据或出错） | `E_RANGE`（驱动 −34） | 内核里 `request_firmware` 的缓冲区有确定大小，越界就是越界读 |

另有三种情况**照常接受**，只置标志（驱动打一条 notice）：magic 不是 `PART_INFO`（`F_MAGIC`）、`data_size` 高 32 位非零（`F_SIZE_HIGH`，按契约只用低 32 位）、payload 起点落在头块内（`F_DATA_IN_HDR`，如 `blk_size` = 0x100）。

`VERSION_INFO`：名字与前 0x28 字节的 CRC 都对才认；字符串按缓冲区与 63 字节截断；**缺失或损坏只表示"没有版本"，不是错误**（规格 §2.4 的"替代实现"选择）。`c_misc`：主份查魔数 + CRC，坏了用副份（只查 CRC），都坏 → 失败；内核驱动**不调用**它（规格 §3.4：`c_misc` 的解析留在用户态），只有主机工具与测试用。

### 2.3 主机测试【确认】`logs/b7-host-unit.log`

`drivers/psl_vivian_boot/test/run-host-tests.sh`：在工具镜像里用 gcc（`-Wall -Wextra -Werror -fsanitize=address,undefined`，不恢复）和 clang（同样的警告；镜像里没有 clang 的 compiler-rt，所以 clang 不带 sanitizer）各编一遍，然后：

- `test-part-info.py`（HOST_UNIT_COUNT 项）：生成器跑两遍逐字节相同、换种子不同；12 个镜像逐个与清单比（长度、payload CRC、头 CRC、版本串、MD5、标志为空）；16 个反例 / 边界样本逐个与预期裁定比；头长度从 0 扫到 0xe0（< 0xd8 一律 `E_SHORT`，≥ 0xd8 接受；旧版的界是 0x38）；`--extract` 取出的 payload 与清单一致；`c_misc` 主份 / 副份 / 全坏 / 无魔数 / 过短 / 全零。
- `fuzz-part-info`（每个编译器 2 个种子 × 300000 轮）：从合法头出发做位翻转、字段换成"有趣的值"（带或不带重算 CRC）、截断到随机长度，放进**恰好那么长**的堆缓冲再交给解析器（ASan 能看见任何越界）；尾块与 `c_misc` 同样处理。不变量：被接受的头一定满足 §2.1 全部条件且 payload 在容器内；未变异的样本一定被接受；版本串有结尾且不超过 63 字节。

反例样本与预期（生成器 `corrupt/`，清单里带预期）：

| 样本 | 预期 | 说明 |
|---|---|---|
| `hdr-crc-bit`、`hdr-crc-zero`、`hdr-body-bit`、`v1-crc-bit` | `E_CRC` | 存的 CRC 错一位 / 为 0 / 头内容变了 |
| `hdr-size-40` | `E_HDR_SIZE` | |
| `hdr-version-3` | `E_VERSION` | CRC 是对的 |
| `truncated-header` | `E_SHORT` | 加固 |
| `size-beyond-file` | `E_RANGE` | 加固（原厂会接受） |
| `start-blk-overflow` | `E_OVERFLOW` | 加固 |
| `magic-changed` | 接受 + `F_MAGIC` | 与原厂一致：不查 magic |
| `payload-bit` | 接受 | 与原厂一致：不查 payload；由端点的 CRC 比较发现（qtest、svc-unit 里验证） |
| `size-high-bits` | 接受 + `F_SIZE_HIGH` | 只用低 32 位 |
| `data-in-header` | 接受 + `F_DATA_IN_HDR` | |
| `v1-valid` | 接受（旧版 0x30 头） | 现有镜像里没有实例，按规格的解析路径实现 |
| `no-trailer`、`trailer-crc-bit` | 接受，版本为空 | |

---

## 3. 合成镜像集（`mk-part-info.py`）

`mk-part-info.py --out DIR [--seed N] [--size ID[SLOT]=BYTES] [--cmdline TEXT] [--part-size BYTES] [--check]`，按规格 §5.6 的配方：

- `DIR/fw/vivian/<名>_<槽>.img`：12 个 v2 容器（6 个镜像 × a / b），文件名就是驱动 `request_firmware` 用的名字；payload 是以（种子，镜像号，槽）为键的 SHA-256 计数器流——各镜像、各槽内容都不同，送错分区一定被 CRC 发现；头 CRC 若恰为 0 自动换键重来。
- 默认长度：a 槽 1、4095、4096、4097、300001（奇数、中等）、65537；b 槽 2、4097、8192、**0**、4096、1。分段上限在测试里调成 0x10000（驱动参数 `seg_max`），所以 300001 字节的镜像走 5 段。
- `DIR/c_misc.img`（主副两份记录 + 0x1000 处的动态命令行）与 `c_misc-zero.img`。
- `DIR/corrupt/*.img`：§2.3 的 16 个样本。
- `DIR/manifest.json`：每镜像 {槽、号、名、文件、`data_size`、payload CRC-32、MD5、版本串、头 CRC}、命令行文本及其 CRC、每个反例的预期裁定、给模型用的 `bl-manifest` 属性值；`DIR/boot-manifest-<槽>.txt` 是同一个属性值单独一行。
- `--check`：写完后用脚本里**独立于 C 解析器**的解码函数重读全部文件核对。

输出只依赖参数：同参数两次运行逐字节相同（主机测试的第 3 项检查）。

---

## 4. 设备模型：引导阶段（`vivian-boot`）

### 4.1 开关与"默认不变"

属性 `boot-stage=on|off`，缺省 off。off 时本模块**什么都不注册**（没有 msg_id 处理函数、没有钩子、没有通知器、没有 HDMA 观察口），`vivian_boot_hs_allowed()` 恒真；对已有运行可见的差别为零——连 `help` 钩子的回复都不变（B6 加钩子时 `help` 变了，这次没有）。证据：`qtest-vivian-boot` 的 default 段（`help` 无 `x-boot-*`、握手照旧在 hs-delay 后发出、V RAM 之外的 HDMA 目的地仍是 `v-miss`、`0x10630f01` 仍是 `unhandled=1`、没有任何 `boot` 流的行）、svc-unit 的 `boot-off`，以及全量回归里配置 a 的 P3 / B8 transcript 与换模型前相比的结果（§7.4）。

### 4.2 状态机（规格 §5.2）

```
wait ──(链路 up 且 MSI 17 未屏蔽；或 bl-start-delay 到期)──► active：按脚本逐项执行
active：每项 = 发请求 → （期待回复：收到回复并校验 / bl-reply-timeout；不期待回复：等 bl-noreply）→ 关闭
        关闭后隔 bl-req-gap，且 AP 已把 (4,6) 的 SEND 写回 2，才发下一项
脚本走完 ──(bl-handover-delay)──► run（现有模型：握手 → 0xa55）
校验失败且 bl-on-fail=stop ──► fail（不再发请求，不交接）
脚本以 stall 结束 / bl-handover=never ──► stalled
链路掉线（非 run）──► wait，链路恢复后**重发当前这一项**【选择】
QEMU 复位 ──► wait，从脚本第一项重新开始
```

脚本语法（属性 `bl-script`、钩子 `x-boot-restart`；项之间用 `,` 或 `/` 分隔——QEMU 命令行里逗号要写两遍，斜杠不用）：

| 项 | 含义 |
|---|---|
| `[!]<img>@<addr>[+c][+n][+b<N>]` | 下载请求：镜像号、V 目标地址；`+c` = 命令行标志（DR6 bit 15:8 = 1）；`+b<N>` = DR1 bit 25:24 = N；`+n` = 不期待回复（镜像号 ≥ 6 时自动如此）；前缀 `!` = 不等上一条请求关闭，AP 一应答 (4,6) 就发出 |
| `s<值>` | 状态消息 |
| `x<cmd>` | 任意命令值的请求（镜像 0、地址 0），不期待回复 |
| `stall` | 到此为止，什么都不再发 |

缺省脚本 `3@0x240000000,4@0x250000000+c,5@0x260000000,s1`（地址是为测试选的，真机值未知，U1）。请求字：DR0 = `0x10630f01`，DR1 = 命令 | (N << 24)，DR2 = 0x1c，DR3 = 镜像号，DR4 / DR5 = 地址，DR6 = 序号（每条请求加 1）| 标志 << 8。

交接：`bl-handover=keep`（缺省）保持链路与全部 AP 可见状态，只是放开握手闸门并让 `vivian-ipc` 重新判定触发条件（之后与今天完全相同：hs-delay → 握手请求 → … → 0xa55）；`relink` 先把链路强制掉线 `bl-relink-time` 再恢复，AP 重新使能后才开始握手（覆盖 U4 的另一种可能，只在 qtest / svc-unit 里测）；`never` 永不交接。

### 4.3 V 内存接收器与 HDMA 观察口（规格 §5.3）

B6 的引擎只往 V 的 RAM 区写，别处一律丢弃并记 `X hdma v-miss`。引导阶段的目标地址（如 V:0x2_4000_0000）不在任何 RAM 区里，所以给 `vivian-hdma` 加了一个**观察口**（`vivian_hdma_set_tap()`，一个回调表）：观察口"活动"时（= `boot-stage=on` 且尚未交接），

- 读通道每搬一段都把（V 地址，字节）交给观察者；目的地不在 V RAM 的段**照样从 AP 读出来**交给观察者，而不是丢弃（也不记 `v-miss`）；
- 每次门铃被接受、完成、中止、被取消各通知一次（用来判断"回复时是否还有传输在飞"、统计写通道的使用）。

没有观察者或观察口不活动时，引擎逐字节等同于 B6（svc-unit 的 HDMA 56 项与 `qtest-vivian-hdma` 173 项不变）。

接收器按请求记账：以请求地址 A 为基准，保存 `[A, A + 窗口)` 的内容（窗口 = 命令行块 0x80000（带标志时）+ `bl-capture-max`，缺省 64 MiB，按需增长），维护一张合并后的区间表，另记"重叠字节数"、"A 之前或回绕的字节数"、"超出窗口而未保存的字节数"。transcript 里不出现任何 payload 字节，只有长度与 CRC-32。

### 4.4 校验（规格 §5.4）与 transcript

收到 (1,0) 上 tag 相符的回复时逐项检查，第一条不满足的原因写进 `why=`：

| 检查 | `why=` |
|---|---|
| 回复走的是 (1,0) | `reply-chan` |
| DR1 = `0x01000002`、DR2 = 0x1c、DR5 = 0 | `reply-const` |
| DR3 = 请求的镜像号 | `reply-img` |
| DR6 = 请求 DR6 的低 16 位（不符时按"答错了当前请求"处理） | `reply-tag` |
| 回复时没有 HDMA 传输在飞 | `hdma-in-flight` |
| 本次请求期间没有用写通道、没有中止 | `hdma-wr`、`hdma-abort` |
| 写入恰好覆盖 `[A, A + 块 + L)`（L = DR4）：无空洞、无重叠、无区间外 | `coverage`、`overlap`、`outside` |
| 带标志的镜像 4：块首 `0x12345678`、长度 < 0x7fff8、文本内无 NUL、文本之后全 0；清单给了 `c:len:crc` 时内容相符 | `cl-missing`、`cl-magic`、`cl-len`、`cl-nul`、`cl-tail`、`cl-content` |
| 清单里有该镜像：L = `data_size`，收到字节的 CRC-32 = 清单值 | `size`、`crc` |
| 期待回复却超时 / 不期待回复却收到 | `reply-timeout`、`unexpected-reply` |

清单（属性 `bl-manifest`、钩子 `x-boot-manifest`）：`<img>:<size>:<crc>` 与可选的 `c:<len>:<crc>`，`,` 或 `/` 分隔；没给的镜像只记录不判定内容（`exp=none`）。超出 `bl-capture-max` 的部分覆盖关系照查、CRC 跳过（记 `X boot boot-capture-limit`，`crc=0x00000000`）。

流 `boot` 的行：

| 行 | 键 |
|---|---|
| `S boot boot-stage` | `state=wait\|active\|handover\|stalled\|fail\|run i= [why=] [items=]` |
| `S boot boot-req` | `i kind=dl\|status\|raw cmd img dst flags tag [resend]` |
| `S boot boot-img` | `i id dst len crc [cl_len cl_crc] n=<完成的门铃数> exp=manifest\|none verdict=ok\|fail [why]` |
| `S boot boot-noreply` | `i kind verdict [why]` |
| `S boot boot-handover` | `mode=keep\|relink ok= fail=` |
| `X boot boot-unexpected-reply` / `boot-late-reply` / `boot-hdma-unsolicited` / `boot-hdma-wr` / `boot-capture-limit` / `boot-send` | 没有对应请求的回复；交接后的回复；没有未决请求时的 HDMA 活动（规格 §5.4 第 6 条"静默"）；写通道；超出保存上限；发送失败 |

比较工具（`tnorm.py` / `tdiff.py`）没有为 `boot` 流加规则【未做，属集成】：配置 a 没有这些行可比（原厂栈在模型上跑启动不在本阶段范围，见 §8）。

### 4.5 属性与钩子

| 属性 | 缺省 | 含义 |
|---|---|---|
| `boot-stage` | off | 总开关 |
| `bl-script` | 见 §4.2 | 请求脚本 |
| `bl-manifest` | 空 | 预期的长度与 CRC |
| `bl-start-delay` | 0 ms | 0 = 等 MSI 17 解除屏蔽；> 0 = 链路 up 后这么久就发（哪怕 AP 驱动还没注册：早到消息） |
| `bl-req-gap` | 1000 µs | 一项关闭到下一条请求 |
| `bl-reply-timeout` | 0 ms | 0 = 一直等（真机的请求超时未知，U2） |
| `bl-on-timeout` | `fail` | 或 `resend`（同一请求换下一个序号重发，至多 `bl-resend-max` = 3 次） |
| `bl-noreply` | 200 ms | 不期待回复的项的观察时间 |
| `bl-handover` / `bl-handover-delay` / `bl-relink-time` | `keep` / 100 ms / 50 ms | §4.2 |
| `bl-on-fail` | `stop` | 或 `continue` |
| `bl-capture-max` | 64 MiB | 每镜像保存的 payload 上限 |
| `bl-pci-id` | 未设 | `alt` = 以 `15b3:101f` 出现（规格 §4.1、U3；整个运行期不变） |

钩子（只在 `boot-stage=on` 时注册）：`x-boot-state`（`ok state= i=<当前>/<总数> req= ok= fail= unsol= late= inflight=`）、`x-boot-result <i>`（该项的裁定、原因、长度、CRC、重发次数）、`x-boot-restart [脚本]`（重新进入引导阶段，可换脚本）、`x-boot-manifest <清单>`。已有钩子可直接配合做故障注入：`x-hdma-abort`、`x-hdma-delay`、`link-down` / `link-up`、`ipc-stall`。

### 4.6 对已有模型文件的改动（全部）

| 文件 | 改动 |
|---|---|
| `vivian-hdma.{c,h}` | 观察口：`VivianHdmaTap` + `vivian_hdma_set_tap()`；`hdma_move()` 里读通道在观察口活动时把非 RAM 目的地读进弹跳缓冲并上交；启动 / 完成 / 取消各一处通知 |
| `vivian-ipc.{c,h}` | 握手触发条件多一项 `vivian_boot_hs_allowed()`；新入口 `vivian_ipc_hs_kick()`；`vivian_ipc_ap_ack()` 开头把 (4,c) 的应答转给 `vivian_boot_ap_ack()` |
| `vivian-ep.{c,h}`、`vivian-types.h` | 模块指针与 new / realize / reset / stop / free；15 个属性；`bl-pci-id=alt` 时改配置空间的 ID |
| `meson.build` | 加 `vivian-boot.c` |

### 4.7 故障注入覆盖（规格 §5.5）

| 规格里的注入 | 怎么做 | 在哪测 |
|---|---|---|
| 不发任何请求 / 永不发状态 | `bl-script=stall`、脚本不含 `s1`、`bl-handover=never` | qtest、svc-unit |
| 镜像号 6 / 未知命令 / 命令 4 | `6@…`、`x9`、`x4` | qtest、svc-unit |
| 回复之前就发第二条请求 | `!` 前缀 | qtest、svc-unit |
| 请求早于 AP 注册 | `bl-start-delay`（向量 17 屏蔽时请求已在寄存器里，解除屏蔽补发 MSI）；端到端里每次启动都是这种情况（请求在 `psl_vivian_boot` 加载前就发出，经 liteipc 的早到缓存回放） | qtest、e2e |
| HDMA 不产生完成中断 / 报 abort | `x-hdma-delay`、`x-hdma-abort` | qtest（abort）、svc-unit |
| 不发 (1,0) 的 tx-ack | `ipc-stall on`（已有钩子） | 未单独测【未做】 |
| 状态值 ≠ 1 / 状态先于镜像 5 | `s2`、`s0`、脚本顺序 | qtest、svc-unit |
| 传输中途链路断开 | `link-down` / `link-up` | qtest、svc-unit |
| DR1 bit 25:24 置位 | `+b3` | qtest、svc-unit |
| 同一镜像请求两次 | 脚本里写两遍 | qtest |
| 目标地址高位非 0 / 不对齐 | `5@0x12345678901`、`3@0xffffffff00000003` | qtest |
| 存储侧反例（坏头、坏 payload、另一槽的镜像、短传） | 测试直接造 | 主机测试、qtest、svc-unit |

---

## 5. AP 侧驱动 `psl_vivian_boot`

### 5.1 结构

- **绑定**：PCI 总线通知器，在每个绑定到 `psl_vivian_pci` 的端点下面加 auxiliary 设备 `psl_vivian.boot.<n>`；probe 里经 B2b 的 `psl_liteipc_open(…, 0x10630f01, …, PSL_LITEIPC_F_REPLAY)` 注册（早到的请求在 open 里回放）。
- **控制面**：接收回调只把 7 个字放进**一个**请求槽并调度工作项；槽被占时新请求丢弃并计数（原厂也只有一个槽）。工作项里解码（DR1 先清 bit 25:24）：命令 1 = 下载，3 = 状态，4 = 忽略【选择：规格 §4.3 说原厂会把上一条下载重做一遍，多半不是有意的】，其他 = 记"不支持"，不回复。
- **下载**（规格 §4.4）：镜像号 ≥ 6 → −22；按槽取固件文件；解析头（§2）；镜像 4 且带命令行标志 → 先送 0x80000 字节的命令行块到 A，A += 0x80000；payload 按 `seg_max`（缺省 0x1900_0000，向下取整到页，测试里 0x10000）分段，每段一次同步的 dmaengine 事务；全部成功才回复 `{0x10630f01, 0x01000002, 0x1c, 镜像号, data_size, 0, DR6 低 16 位}`（`psl_liteipc_send`，应答超时 1000 ms）。任何一步失败：记 `last_error`，**不回复、不重试、不换槽**（规格 §4.7）。回复发送失败只记录。
- **数据面**：`dma_request_channel()` 过滤出"端点的 dmaengine 设备 + 支持 `DMA_MEM_TO_DEV`"的通道（即 dw-edma 的读通道）→ `dmaengine_slave_config(dst_addr = Vivian 地址)` → 把缓冲区的页（vmalloc 或线性映射）做成散列表 → `dma_map_sgtable` → `dmaengine_prep_slave_sg` → 等 `callback_result`（缺省 5000 ms，同原厂的 1250 tick；参数 `xfer_timeout_ms`）。每段申请 / 释放一次通道；没有空闲通道时每 50 ms 重试、最多 `hdma_wait_ms`（1000）。固件缓冲区的页**直接**交给引擎，不拷贝。引擎报中止 → −5；超时 → `dmaengine_terminate_sync()`、−110，并把回调上下文泄漏、把模块钉住（迟到的回调不会落到已释放的内存或已卸载的代码上；B6 记录过主线 dw-edma 在丢中断后该通道不可再用）。
- **会话**：下载请求只在"会话"内处理。会话由写 `boot` / `reset` 开始，或（`autoboot=1`，缺省）由第一条下载请求隐式开始；以"状态 = 1 且最后请求的镜像 = 5"结束（`booted`），或到时（缺省 260 s）结束（`failed`，−110）。`autoboot=0` 时请求留在槽里等会话开始。

### 5.2 镜像来源【选择，规格 §3.4 的方案】

`request_firmware("vivian/<名>_<槽>.img")`，文件内容就是整分区的 `PART_INFO` 容器（头块 + payload + 尾块）。镜像放在裸分区的系统，由用户态把分区以固件文件的形式提供（符号链接、`firmware_class.path`、或 firmware fallback）；内核不按分区名打开块设备。

**与规格建议的一处不同**：规格建议大镜像用 `request_partial_firmware_into_buf()` 分段读。这个符号**不在原厂 GKI 的导出 / 允许导入名单里**（`out/modbuild/stock-permitted-imports.txt` 里没有），而 `psl_compat.h` 规定两个目标的驱动源码必须相同，所以两个目标都用 `request_firmware()` 把整个文件读进内存、把页零拷贝交给引擎。后果：0.44 GiB 的内核镜像会占等量的 vmalloc 内存直到该镜像送完；要改成分段读，需要 (a) 只面向主线，或 (b) 改成块设备 / 文件读取接口。【未做】

### 5.3 接口（sysfs，在 `psl_vivian.boot.<n>` 上）

| 属性 | 读 / 写 | 内容 |
|---|---|---|
| `state` | r | `offline` / `waiting` / `loading:<名>` / `booted` / `failed`；每次变化发 `KOBJ_CHANGE` uevent，带 `PSL_BOOT_STATE=` |
| `slot` | rw | `a` / `b`（缺省来自模块参数 `slot`，缺省 a）：下一个镜像取哪个槽。**没有隐式回退** |
| `slot_used` | r | 最近一次成功送出的镜像所用的槽，没有则 `-` |
| `boot` | w | `1` 或 `1 <秒>`：开始一个 PCIe 段会话（已在会话中 → −EBUSY） |
| `reset` | w | `cold` / `warm`：硬件序列（全是桩，§5.4）+ 两个 SPI 段 + PCIe 段 |
| `last_error` | r | `<errno> <步骤>`（`image id` / `open` / `header` / `cmdline` / `transfer` / `reply` / `command` / `session`），无错为 `0` |
| `last_status`、`stats` | r | 最近的状态值；计数器一行 |
| `boot_info` | r | 16 字节启动信息的十六进制（规格 §2.6 的布局；驱动里的变量，不是 IMEM） |
| `hw` | r | `none` / `simulated` |
| `cmdline_append` | rw（二进制属性，≤ 0x19000） | 追加命令行；偏移 0 的写 = 替换，接着写 = 续写；结尾的换行不算 |
| `cmdline` | r（二进制属性） | 实际送出的命令行 = 设备树 `/chosen/copro_bootargs` + 一个空格 + 追加串（分隔符是【选择】，U11） |
| `img_<名>/version`、`bytes_sent`、`requests`、`status` | r | 每镜像：尾块里的版本串（没有则空）、累计送出字节、请求次数、最近一次的 errno |

模块参数：`autoboot`（1）、`boot_timeout`（260 s）、`seg_max`、`xfer_timeout_ms`（5000）、`hdma_wait_ms`（1000）、`slot`、`cmdline_append`（初值）、`hw`（`none` / `simulated`）。

### 5.4 硬件部分：只有桩

```c
struct psl_vivian_boot_hw_ops {
	const char *name;
	int (*power_on)(struct device *dev);
	int (*power_off)(struct device *dev);
	int (*assert_reset)(struct device *dev);
	int (*deassert_reset)(struct device *dev);
	int (*spi_boot)(struct device *dev, unsigned int stage);
};
```

只有两个实例：`psl_boot_hw_none`（缺省，每一步返回 `-EOPNOTSUPP`）与 `psl_boot_hw_simulated`（`hw=simulated`，每一步只打一行日志并返回 0，给 QEMU 用）。**没有任何代码驱动 GPIO、regulator、PMIC 寄存器或 SPI 总线。** `reset` 属性按规格 §1.2 / §1.3 的软件顺序调用它们（cold：断电 → 上电；warm：复位置位 → 释放；然后 SPI 段 0、SPI 段 1、PCIe 段），缺省配置下第一步就以 `-EOPNOTSUPP` 结束（端到端的 bm 运行里验证：`reset_cold_rc` ≠ 0）。

要把桩填实，需要（规格 §1.3、§6、U16）：四个 GPIO 之间除"PMIC 使能脉冲 50 ms"以外的全部间隔与上电完成判据、PMIC 的寄存器配置、PCIe 链路由谁在哪一步拉起、I2C 切换 GPIO 的时机、SPI 帧格式与两次 SPI 触发各送哪些镜像——**只能来自厂商文档或真机内核日志**，不应在真机上试。

### 5.5 没有实现的原厂接口（原厂用户态服务兼容不在范围内）

| 没实现 | 要实现它需要什么 |
|---|---|
| `/dev/cboot` 的 11 个 ioctl（88 字节万能结构） | 一个 misc 设备：nr 0 / 1 直接映射到本驱动的 DMA 写（读方向要加写通道路径）；nr 3 / 4 读写 §5.3 的 `boot_info` 变量；nr 5 存版本表；nr 9 / 10 对应 `cmdline` / `cmdline_append`；nr 2（GPIO）、IMEM 属于硬件部分 |
| 实时信号 64 上调 + ioctl 6 / 7 / 8 | PID 登记、`si_int` 编码、结果占位值与（超时 + 10）秒轮询；把本驱动的"会话"换成"交给用户态" |
| 用户态 liteipc 设备 `/dev/lite-ipc` | B2b 目前没有这个字符设备（规格 §3.4） |
| `c_misc` 的读取、成功后回写槽位 | 留在用户态（解析函数在 `psl_part_info.c` 里，供工具用） |
| SPI 段、故障转储、显示相关 | 硬件 / 不在范围 |

### 5.6 构建与静态检查

`BOOT=1 HDMA=1 drivers/build.sh {mainline|stock} psl_dw_edma`（`DEBUG=1` 另有调试内核一档）：主线 `W=1 C=1`、`WERROR=1`、`KMI_STRICT=1`；原厂 GKI 经 ACK 路线，`check_ko` 0 FAIL。BUILD_RESULTS

---

## 6. 与原厂行为的刻意差异

| # | 原厂（规格） | 本实现 | 理由 |
|---|---|---|---|
| D1 | 策略全在用户态服务，内核只给机制；信号 + 轮询 | 内核工作项直接应答，sysfs 状态，不需要常驻进程 | 规格 §3.4 的建议方案 |
| D2 | 按分区名读块设备（mmap） | `request_firmware` 读整文件 | §5.2 |
| D3 | 槽位来自 IMEM 启动信息 | `slot` 属性 / 模块参数，缺省 a；启动信息是驱动里的变量 | 规格 §2.2、§2.6 的"替代实现"选择；IMEM 是硬件部分 |
| D4 | 一段启动最多处理 `超时 ÷ 5 + 1` 次"请求或 5 s 超时" | 只有一个总时限（缺省 260 s），不数请求次数 | 线上不可见；原厂的计数是轮询实现的副产品 |
| D5 | 命令 4 = 重做上一条下载 | 忽略并计数 | 规格 §4.3 的建议 |
| D6 | 头部不查 payload 是否在分区内 | 查（§2.2 三条加固） | 内核里不能越界读 |
| D7 | 初始化时读 6 个尾块，读不到则服务初始化失败 | 送某个镜像时顺带读它的尾块，读不到 = 版本为空 | 规格 §2.4 的"替代实现"选择 |
| D8 | 命令行 = `copro_bootargs` 接 `c_misc` 的动态串（拼接细节未知） | `copro_bootargs` + 空格 + `cmdline_append`；`c_misc` 由用户态读了写进属性 | U11 |
| D9 | 传输超时后的行为未知 | 终止、泄漏回调上下文、钉住模块 | 主线 dw-edma 的限制（`docs/b6-driver.md` §3.2） |
| D10 | 上一条请求未被取走时新请求被丢弃 | 相同（一个槽）。注意：请求**正在被处理**时到达的下一条会留在槽里、随后被处理——规格 §5.5 表里"第二条被丢弃"只在第一条还没被取走时成立 | 与原厂的单槽机制一致 |

线上可见的部分（请求的解释、回复 7 个字、命令行块的布局与位置、分段的地址递增、失败时保持沉默）与规格逐条相同；由端点侧的校验（§4.4）在每次端到端运行里核对。

---

## 7. 测试与结果

TEST_RESULTS

---

## 8. 原厂启动模块对着 FAKE 端点跑（可选项，没做）

规格 §1.1：引导阶段用的就是运行期那套 PCI / liteipc / HDMA 原厂模块，B6 已确认 `copro_hdma.ko` 在模型上能加载并传输（`docs/b6-model.md` §6）。要让原厂的**启动路径**对着本端点跑，还缺：(1) 原厂 `copro_boot.ko` 与 `copro_reset.ko` 的加载（设备树 `bytedance,cboot` 节点、IMEM 节点、四个 GPIO、时钟——都要打桩）；(2) 一个扮演原厂用户态服务的程序：原厂服务本身依赖显示库、属性服务和厂商库，不能直接用，得另写一个只走 `/dev/cboot` ioctl 0 + liteipc 用户设备的小程序，镜像仍用本文的合成集；(3) 配置 a 的 payload 与模块表开关。端点一侧不需要改：它只看线上行为。工作量主要在 (1) 的桩，属于"硬件相关"的灰色地带，本阶段没有做。

---

## 9. 仍然未知、需要真机日志或厂商文档的问题

沿用规格 §7 的编号，只列实现时确实做了假设的：

| # | 实现里的假设 | 若真机不同，改哪里 |
|---|---|---|
| U1 | 脚本 3 → 4 → 5、测试地址 | 只是 FAKE 端点的脚本；驱动不依赖顺序与地址 |
| U2 | 请求不重发（`bl-reply-timeout=0`）；DR6 低字节当序号 | 端点属性；驱动只原样带回 DR6 低 16 位 |
| U3 | 引导阶段 ID = 运行期 ID | `bl-pci-id=alt`；B1 两个 ID 都认 |
| U4 | 交接时链路不掉 | `bl-handover=relink` 已能模拟另一种；AP 侧走已有的链路周期逻辑（端到端只测了 keep） |
| U5 | 非 1 的状态值只记录 | `psl_boot_status()` |
| U11 | `copro_bootargs` 与追加串之间一个空格；命令行块由谁消费未知 | `psl_boot_cmdline()` |
| U12 | 5 s 传输超时够用；读通道完成向量 5–7 | `xfer_timeout_ms`；向量由 B6 的 glue 决定 |
| U13 | SMMU 后面的 DMA 地址对端点 HDMA 没有额外限制 | 散列表按设备的 `max_seg_size` 切，其余交给 DMA API |
| U16 | 全部硬件时序 | §5.4 的桩 |

实现中新发现、规格没写到的两点：

1. **多段镜像的 5 s 超时是每段的**：`seg_max` 调小后一个镜像是多次 dmaengine 事务，每次各有 5 s；与原厂"每次 ioctl 0 各 5 s"一致，但真机上 400 MiB 一段是否来得及仍是 U12。
2. **设备树的 `copro_bootargs` 在配置 c 上存在**（`stock/dts` 生成的 DTB 里有），配置 b 用 QEMU 内置设备树所以没有：两种配置送出的命令行不同（c 多一个前缀），端点各自按收到的文本算 CRC，主机侧检查"端点收到的文本 = 客体 `cmdline` 属性的文本"且以清单里的追加串结尾。

---

## 10. 洁净室声明

本文与 B7 全部代码的作者只读过：`docs/b7-boot-spec.md`（本阶段规格）、`docs/b6-*.md`、`docs/b8-*.md`、`docs/device-spec.md`、`README.md`、本仓库 `S/` 下自己的源码、脚本与运行日志，以及公开的主线 Linux 6.12.58 源码与 QEMU 源码。没有反汇编或检视任何原厂二进制，没有读 `$WORK/re/**`、原厂协处理器镜像集（`$WORK/6.3.1-b19307/copro*`）或规格作者的工作目录。测试用的镜像全部由 `mk-part-info.py` 合成，不含原厂内容。文中凡涉及原厂行为的说法，一律转述规格的结论并标注 § 号，不含本作者的独立判断。
