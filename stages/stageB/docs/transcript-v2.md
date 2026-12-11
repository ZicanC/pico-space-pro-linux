# transcript v2：解释、规范化与比较工具（key: p1-tools）

状态：2026-12-11。规格是 `device-spec.md` §14（14.1 行格式、14.2 词汇、14.3 N1–N18 与验收自测）。本文只写规格没定死、需要工具和写入端（CORE 的 `vivian-log`，各层模块的打印）对齐的解释，以及工具用法。
标记：【确认】= 本任务运行过并有日志（`logs/p1-tools-*.log`），或直接引自源码；【推断】= 解释 / 设计选择。

| 文件 | 作用 |
|---|---|
| `qemu/test/tnorm.py` | 解析 v2（容忍 v1 与桩阶段 `A barN` 行），按 N1–N18 规范化，输出规范文本；也被 `tdiff.py` 导入 |
| `qemu/test/tdiff.py` | `--semantic`（默认）/ `--raw` / `--strict` 比较，退出码 0 相同 / 1 有差异 / 2 错误 |
| `qemu/test/tdiff-allow.txt` | N18 允许清单（现为空，带格式说明） |
| `qemu/test/tools-selftest/` | `selftest.py` + `cases/`（45 对合成记录）+ `golden/`；`run-selftest.sh`（主机 + 容器）、`run-real.sh`（真实记录）、`run-compare.sh` + `compare-fixtures/`（compare.sh） |
| `difftest/compare.sh` | 两个运行目录的 P3 报告：启动、用户态 stdout、退出码、规范化 strace、ABI / cli、`tdiff --semantic`、总判定 |

---

## 1. 行语法（工具按此解析）

- 头注释 `# vivian-ep transcript v2: …`（`v1` 同理）决定版本；其余 `#` 行与空行忽略。
- 事件行：`<seq> <cls> <stream> <event>[ <tok>…][ @<ns>]`，`cls ∈ D S B X`（`E` 视同 `S`：规格 §3.3 / §5.3 / §8.3 正文写的是 `E iatu-commit`、`E ipc-stalled`、`E vdev-reset`，§14.1 没有 `E` 类，写入端用 `S`）【确认】`vivian-dw.c`、`vivian-mbox.c`、`vivian-rsc.c`。
- 访问行：`<seq> A <stream> R|W <space>+0x<off> <size> 0x<值> [sym=…] [val=…] [xN] [@<ns>]`（值恰好 2·size 位十六进制）【确认】`vivian-log.c`。
- `tok` = `key=value` 或裸词（例：`trk bad-request len=…`）；值内不得有空格：钩子参数与回复、名字服务的名字都 `%XX` 转义【确认】`vivian-hooks.c`、`vivian-literpc.c`。
- 合并读（N6）在下一条不同的行写出时才落盘；QEMU 被杀时最后一条合并读可能丢失（只影响 `xN`）【确认】`vivian-log.c`。
- 解析不了的行列在输出头部（`# unparsed line N`），不中断；一行都解析不了 → 退出码 2。

## 2. stream / space / sym 与寄存器分类

stream 名与 `vivian-log.h` 一致：`pci`、`pci.mask`、`cfg`、`iatu`、`dbi`、`hdma`、`ipc.d<d>c<c>`、`lipc.0x<id8>`、`hs`、`rsc`、`vq0`、`vq1`、`rpmsg.v0x<v>`、`lq`、`pm`、`hook`、`model`；工具另造 `regs.<space>`（N7 汇总）【确认】。

| 访问（space / sym） | 语义比较里的处理 | 规则 |
|---|---|---|
| `cfg` | 丢弃（`--keep-cfg` 保留为 `cfg` 流） | N7 |
| `iatu` + `ib<n>.*` | 丢弃；比 `iatu-ready` 时的窗口快照 | N10 |
| `iatu` + `ob<n>.*`、`dbi`、`hdma` | 存储语义：汇总到 `regs.<space>` | N7 |
| `mbx` / `plc.*` + `c<k>.SEND`、`c<k>.DR0..6`（k < 通道数：plc 3、mbx 9） | 丢弃；比解码后的 `ipc-tx/rx` | N10 |
| `mbx` / `plc.*` 其余（`SOURCE…MSTATUS`、`c<k>+0x..`、k ≥ 通道数，例 iATU 清除循环的 `c4.DSET`…`c60.DSET`） | 存储语义：`regs.<space>` | N7、§5.1 |
| `cpuss` + `SUSPEND`(+0x238) / `RESUME`(+0x240) | 保留为访问记录（去 `xN`） | N6 |
| `cpuss` 其余 | `regs.cpuss` | N7 |
| `rsc` 写 | 字节态；每次写到 status 字节时出一条 `rsc-fields` 快照 | N10 |
| `rsc` 读 | 丢弃（原厂逐字节读名字，clean-room 可能 memcpy）【确认】实测 225 行读 | N10【推断】 |
| `lqtbl` 读 / 写 | 丢弃；比 `lq op=…` 事件 | 【推断】 |
| `bar2` / `bar4`（iATU miss 或桩阶段） | 丢弃；`X iatu-miss` 单独比 | N10 |

存储语义汇总：每个寄存器一条 `A reg <sym> W=<写行数> R=<读行数>`，按出现顺序；合并读算 1 行（N6）。次数参与比较【推断：同一内核三种时序下次数不变；跨内核由 N18 允许清单处理】。

## 3. 词汇实现现状与易变键

已在 overlay 里出现的事件（2026-12-11）：`pci`: `reset pci-cmd msi-cfg link msi(D)`；`pci.mask`: `msi-mask`；`iatu`: `iatu-commit iatu-ready`；`ipc.*` / `lipc.*`: `ipc-tx ipc-rx ipc-ack ipc-stalled`；`hs`: `hs state=req|ringinfo|resp|done|ready|failed|idle`；`rsc`: `rsc-publish a55 vdev-status vdev-reset vq-setup vdev-ready`；`vq0/vq1`: `kick notify(D) vq-used(D)`；`rpmsg.*`: `rpmsg ns lrpc-call lrpc-call-done ns-query-raw[-done] trk trk-dec`；`lq`: `lq op=create|destroy|produce|ap-instance|ap-instance-drop`、`B lqtbl-reads`、`B pose`；`pm`: `pm op=…`；`hook`: `hook hook-done scenario`【确认】grep overlay 与 `qemu/wip/services`。

语义模式丢掉的键：全部事件的 `raw`（N4）；`hs` 的 `retry`（N7）；`ipc-tx` 的 `mode`、`n`、`len`（`len=?`），`ipc-rx` 的 `mode`（N8；`--strict` 保留 `mode`、`n`）；`a55` 的 `n`。X 类另丢：`link-down-access n`、`rpmsg-v2a-flush n`、`hs-req-skipped retry pending`、`hs-no-ringinfo retry`、`dma-outside-iova addr size`（原始 AP 地址）、`iatu-bad base limit`（原始总线地址）、`a55-retry-exhausted n`。表在 `tnorm.py` 顶部（`SEM_DROP_KEYS`、`X_DROP_KEYS`）。

## 4. N1–N18 的落实与解释

> finalize 注（2026-12-11）：本节是 P1 时的落实。P3 修复阶段改了 N5（seqno 按 AP 地址 + 时期计基）、N7（`regs.*` 单独成段且差异计数，只放行允许清单的 `record` 项）、N12（条数进 `== counts` 段并比较，允许清单新类 `count`）、N13（只在重试流折叠）、新增用户态规范化 U1–U5 与启动检查；现行规则以 `docs/p3-fixes.md` §1.3 为准，新事件键（`lsha=`、`burst=`、`reject=1`、`hs-inject`、`ipc-stall-resume`）见 `docs/p3-reference.md` §2。

| 规则 | tnorm 做法 | 解释 / 偏差 |
|---|---|---|
| N1 / N2 | 去 `seq`、行尾 ` @<ns>` | — |
| N3 / N15 | 写入端负责符号化；工具做"先用后登记"：按链路周期（`S pci link state=up` 分段）从 `val=ap:*`（8 字节写）、`vq-setup ring=`、`vdev-ready bufs=` 反查原始值 → 符号，用于 `rsc-fields` 里 4 字节分两次写、没有 `val=` 的 DMA 字段 | `ap:rpmsgbuf[0]` 规整为 `ap:rpmsgbuf`（槽 0 偏移 0 即基址）。未登记的地址记 `ap:?R<hex>`，再按流重编号 |
| N4 | `raw=` 不比；`ape#k` 与 `ap:?k` **按流**以首次出现顺序重编号（`--ape global` 保留模型编号） | 偏差【推断】：模型按全运行首次出现编号，跨流交错（N8 不比）会改变编号；按流重编号与 N8 一致。合成例 `e14` / `d14b` |
| N5 | 每个 AP 端点（模型的全局 k）以它第一条 rpmsg 的 seqno 为基，记 `seq=+k`（放在 `len=` 后）并参与比较 | 种子不同但每次调用 +1 的库下增量相同【推断】；多消耗一个 seqno 会被报出（`d17`） |
| N6 | `xN` 不比 | 原始模式保留 `xN` |
| N7 | cfg、B、`pci.mask` 丢弃；X 单独比；`hs retry` 去掉；`ipc-ack`（含 `spurious=1`）随 N12 丢弃；存储语义寄存器汇总（§2） | — |
| N8 | 按流比顺序；流间交错不比；`mode` 不比；`--strict` 比全局顺序与 `mode` | — |
| N9 | 写入端截断；工具另把 `w=[…]` 末尾的 0 字去掉（保留字 0） | 扩展【推断】：clean-room 寄存器模式可能写满 7 个 DR；未知 msg_id 内存模式记 7 字 |
| N10 | iATU：`iatu-commit` 折入窗口表，每个 `iatu-ready` 后出 `win r=… base=barN+… limit target size ref` 快照（QEMU `reset` 清表）；资源表：每次 status 写出 `rsc-fields status=… <本链路周期 AP 写过的字段>`（`rsc-publish` 清字节态）；邮箱：只比解码消息 | 快照里字段顺序按偏移；名字字段按 NUL 截断 |
| N11 | `--raw`：同一内核两次运行必须逐行相同 | — |
| N12 | 丢 `kick`、`notify`、`msi`、`ipc-ack`、`vq-used`；另丢 `ipc.*` 流里 `w=[0x1]/[0x2]/[0x3]` 的 `ipc-tx`（kick 字）与 `ipc.d4c0` 上 `w=[0x1]/[0x2]` 的 `ipc-rx`（通知字，同一信息的另一份）；`a55 state=msi-retry` | `msi-retry` 规格放在 N13，但单独一条重试不是"连续相同"，按 §8.5 规则 4（只重发 MSI、不写新元素）当 N12 处理【推断】。索引写回若将来记录，请用事件名 `ring-wb`/`ring-idx`/`vring-idx`/`used-idx`/`avail-idx`（已在丢弃表里）或 `B` 类 |
| N13 | 所有流：连续相同记录折叠；重试型流（`hs`、`lq`、`rsc`、`lipc.*`、`ipc.*`）另折叠长度 ≤ 4 的重复块（吸收 0x22231308 命令 / 回复交替重发） | 其他流不折叠块，避免把两次合法的相同调用并成一次（例：两次相同的 `produce` 钩子）【推断】 |
| N14 | `data=` 首字节 → `??`；AP 名字服务回复（`dir=a2v src=ape#0`、len 12）字节 8–11 的 u32（≠ 0xffffffff）→ `{ape#k}`（k 由全部带 `raw=` 的行学来，没见过的地址续编号） | 长度 > 256 时写入端的 `sha=` 覆盖整个缓冲（含 seqno），语义模式改写成 `sha=masked`，256 字节之后的负载因此不比；见 §9 请求 1 |
| N16 | 两份记录都有 `a55 state=sent`，且同一链路周期的 `path` 不同 → 报一条"路径不同"（计为 1 个差异），跳过 `rsc`、`vq0`、`vq1`、`rpmsg.*` 流与这些流的 X 记录；只有一侧有 0xa55 时按普通差异逐流报告 | 真实记录验证：`p1-dm-virtio-stock-int`(irq) vs `-sync`(sync)【确认】`logs/p1-tools-real.log` |
| N17 | 截断在第一条 `S hook hook cmd=echo … args=__END__` 处（该行及之后都不比）；只一侧有标记 → 报差异 | `--no-cut` 关闭 |
| N18 | 一侧独有的流、X 记录、字段 → 差异，除非允许清单命中；清单每项必须有 `reason=` 与 `ref=`（§N.M 或 docs/*.md），否则 exit 2 | 字段级：`field` 项把该键从两侧删掉再比 |

X 类：按 (stream, 规范化行) 的**集合**比较（重复次数是信息），`--x info` 只报不计，`--x ignore` 不比【推断】。

> B8 注（2026-12-11，`docs/b8-integration.md` §3）：新增规则 **N19**（时间同步）——stream `tsync` 的 `pulse … src=hook`（相对客体时间触发的脉冲）把 `tick`、`vts` 换成 `T`；`lipc.0x30530705` 的 `ipc-rx` 在该序号的脉冲是 `src=hook` 时把两个 vts 字换成 `T`；`hook-done cmd=tsync` 对 `pulse` / `now`（以及对这类脉冲的 `get` / `last`）的回复把时间量换成 `T`、去掉 `len=`，紧随其后的 sim_ctl 回复帧同样处理。绝对时间表（`src=arm`）的脉冲、序号、`mcu_off` 与条数照常比较。传感器的新记录（`sns op=…`、`S lq sns-emit`、`lq op=create … ext=1`）不加规则、原样比较；定时模式的 `B lq sns-emit … src=timer` / `sns-timer` 是 B 类（N7）。用户态新增 **U6**（`SENSOR-ENV`、`TSYNC-ENV`、`SENSOR-STDERR` 段只作信息）；`compare.sh` 另比较 `sensor-tap.txt`、`tsync-tap.txt`。合成用例 `e17`、`e18`、`d20`–`d25`；变异自测 `difftest/selftest-b8-mutations.py`。
> B6 注（2026-12-11，`docs/b6-integration.md` §3）：新增规则 **N20**（HDMA 引擎）——`hdma` 区的 AP 访问不再走 N7 的只存储汇总，而是按 `hdma.ch<n>.<wr|rd>` 分流成带寄存器名的记录（一次传输的编程序列）；六条规范化：(a) 分流，(b) `llp` 两半拼成 64 位并把总线 / BAR 形式按参考 iATU 窗口归一到它指向的 V 地址，(c) 一个通道的 MSI 配置（`msi_stop`/`msi_abort`/`msi_msgdata`/`msi_watermark`）按引擎会用的值做快照比较、对该块的读不比较，(d) 元素记录里 AP 侧地址 `ap:?k` 掩成 `ap:*`，(e) 钩子 `echo b6:<tag>` 给块内记录打上 `sc=<tag>`，`~` 开头的 tag（并发场景）掩掉通道号、链表区与完成 MSI 的向量号并按多重集比较，(f) Vivian 侧地址连续的数据元素合并成 `xfer-run`、`done` 的 `n=` 与全块的 `i=` 不比较。完成 / 中止 MSI（`D hdma msi`）**不**按 N12 计数而是作为记录比较（一次传输一次通知，不可丢）；它引发的 `D pci msi` 仍计数，在并发场景里按"不带向量号"计。合成用例 `e19`、`e20`、`d26`–`d29`；变异自测 `difftest/selftest-b6-mutations.py`。没有为 B6 新增允许清单条目。

## 5. 规范输出（`tnorm.py`，语义模式）

```
# tnorm 1 mode=semantic src=<文件> format=v2 lines=<源行数>
# N17 cut at source line 175: S hook hook cmd=echo src=simctl args=__END__
# N16 a55 path: irq
== <stream>            （按流名排序；流内保持记录顺序）
<cls> <event> <k=v…>
== X (compared as a set)
<stream> X <event> <k=v…>
== info (not compared)
<计数项>: <n>
```
`--global-order` / `--strict` 按原顺序、首列为 stream；`--raw` 输出 `<cls> <v2 行主体>`。选择项：`--stream GLOB`（可重复）、`--cls LETTERS`、`--include-b`、`--include-mask`、`--keep-cfg`、`--no-cut`、`--ape`、`--no-info`、`-o`。

v1 / 桩阶段兼容【推断：选择】：`R|W bar0` 按偏移分到 `hdma`/`iatu`/`mbx`/`dbi`；`bar2`/`bar4` 按参考窗口（§3.3 表）分到 `plc.*`/`cpuss`/`rsc`/`lqtbl`，其余记 `bar4` 访问；没有解码事件时，工具从原始写**重建** `iatu-commit`/`iatu-ready`（BAR 地址取自 cfg 写，即 v1 的 `transcript-config=on`）与寄存器模式门铃 `ipc-tx`（N9、N15 同写入端）。

## 6. 允许清单 `tdiff-allow.txt`

```
stream <stream-glob> [side=a|b|any] reason="…" ref="§x.y"
field  <stream-glob> <event-glob> <key> reason="…" ref="§x.y"
record <stream-glob> <python-regex> [side=a|b|any] reason="…" ref="§x.y"
xevent <stream-glob> <event-glob> [side=a|b|any] reason="…" ref="§x.y"
```
`side`：a = tdiff 的第一个参数（P3 里放原厂参考 a 配置）。tdiff 报告每项的使用次数并列出未用项。目前为空（finalize 注：P3 结束时有 6 项，R-1…R-4、R-6，见 `docs/p3-diff.md` §F.3；O-2 注（2026-12-11）：R-6 的两项删除、现 4 项——N12 批处理类计数改由 `tdiff --batch-tolerance` 处理，见 §7 与 `docs/p3-fixes.md` §7）：只有 P3 实测出差异、且差异能由规格解释（不是驱动缺陷）时才加。预计第一项：原厂 iATU 清除循环（区域 24–31 落到邮箱存储寄存器）只在原厂侧产生 `regs.mbx`（`§3.3`、N7），文件里有注释掉的示例。

## 7. `difftest/compare.sh`

`difftest/compare.sh [--pair a-b|a-c|b-c] [--allow F] [--strict] [--transcript-a F --transcript-b F] [--no-transcript] [--out DIR] [--max-lines N] RUN_A RUN_B`

- RUN = 运行目录（`out/userspace/runs/<名>`，`difftest/native/run-native.sh` + `ut-results.py extract` 的产物）或串口日志（`logs/<名>.log`）。发现顺序见脚本头注释；transcript 默认从串口日志的 `[bringup] transcript: /stageb/…` 行找（运行目录里没有 transcript）【确认】`stock/bringup/lib.sh`。
- 节：1 启动（`psl-init: done`、`Kernel panic` 行数、`[bringup] verdict`、内核 / 栈、QEMU 二进制 sha256，不同则警告并计差异）；2 用户态 stdout（`driver.out`，否则串口 `PSL PAYLOAD` 段去掉 printk 行）；3 `driver.rc`；4 strace（`strace.norm`，否则用 `difftest/native/strace-norm.py` 规范化 `strace.raw`）；5 `abi.results`、`cli.txt`、`test_host.txt`；6 `tdiff --semantic`（或 `--strict`）；汇总。
- 退出码：0 PASS；1 FAIL（任一节不同、一侧独有、启动失败、QEMU 二进制不同）；2 INCOMPLETE / 错误（缺 transcript、两侧都没有用户态输出、运行不存在）。
- P3 用法：`compare.sh --pair a-b runs/<a> runs/<b>`、`--pair a-c`、`--pair b-c`；三对都 PASS 即 `p0-feasibility.md` §8 (h)。
- O-2 注（2026-12-11，`docs/p3-fixes.md` §7）：compare.sh 现在默认给 tdiff 加 `--batch-tolerance`（`--semantic` 与 `--strict` 都是）：N12 通知批处理类（`vq0 kick q=0`、`vq0 notify q=0`、`ipc.d2c0 kick-word w=[0x1]`/`[0x3]`、`ipc.d4c0 notify-word w=[0x1]`/`[0x2]`/`[0x3]`、`pci msi v=11`）差 ≤ max(1, 5 % × a) 且两侧都非 0 时不计数，每个被容忍的差值在第 6 节以 `count …: within the batching tolerance N (info)` 列出、汇总里加一行 `batching (info)`；其余计数与允许清单仍精确。`--exact-counts` 恢复精确比较。tdiff 本身的默认仍是精确比较。另有选项 `--name`、`--uallow`/`--no-uallow`、`--no-payload-norm`、`--no-wait-bound`（见脚本头注释）。

## 8. 验证

| 项 | 结果 | 证据 |
|---|---|---|
| 合成自测：45 对（18 必须相同、22 必须不同、5 必须报错；39 对另按 b-a 反向再跑一次，期望不变）+ 18 项 tnorm 单元检查（golden、CLI 选项、原始模式、各规则事实） | 102/102，主机 Python 3.14 与容器 Python 3.13 都通过 | 【确认】`logs/p1-tools-selftest.log` |
| P1-0（v1，骨架端点）`p10-icount-a` vs `-b` | `--raw` 相同（700 行；含 cfg 1001 行），`--semantic` 相同 | 【确认】`logs/p1-tools-real.log` |
| `p10-icount-a` vs `p10-noicount` | 原始与语义都相同（三份文件本来逐字节相同，骨架无时序行为） | 同上 |
| `p10-icount-a` vs `p10-topo2-icount`（拓扑 0 vs 2） | 原始不同（iATU 基址 0x80_0801_0000 vs 0x1801_0000，且拓扑 2 运行更短：LiteQueue 命令 14 次 vs 51 次）；语义**相同**：重建的窗口快照符号化后一致，重复命令被 N13 吸收 | 同上 |
| v2 同命令重跑（`p1-infra-p10-baseline`、`p1-dm-core-stock-handshake`、`p1-dm-virtio-stock-int-ns`、`qtest-skel-mock`） | 原始、语义都相同 | 同上 |
| v2 icount `-smp 1` vs 非 icount `-smp 2`（CORE 的 `p1-dm-core-stock-handshake` vs `-noicount`） | 6 个流全部相同；X 只差 2 条 `vmiss`：非 icount 运行 `bringup.wait=30`（icount 为 100）且是另一个模型构建，没跑到 LiteQueue 读表（≈78 s），属运行长度差异，不是规则缺口 | 同上 + 两份串口日志头 |
| N16 实例：`p1-dm-virtio-stock-int`（irq）vs `-sync`（sync） | 报"路径不同"，`rsc` 跳过，其余 7 个流相同 | 同上 |
| compare.sh：合成 ref/same → PASS（strace 规范化 pid/fd/指针/seqno、transcript 语义相同）；ref/changed → FAIL（stdout 一行、多一个 ioctl、一个负载字节）；缺目录 / 无输入 → 2；真实运行 m0 vs m0-b → PASS，a vs m0 → FAIL，ABI a vs m0 → FAIL，P1-0 基线串口日志 vs 重跑 → PASS | 全部符合预期 | 【确认】`logs/p1-tools-compare.log` |

**尚未验证**：规格要求的验收自测（同一内核 `-smp 1` icount / `-smp 2` icount / `-smp 2` 非 icount 的完整 difftest 场景 0 差异）要等设备模型与 difftest 运行器能跑完整场景（P1-10）；届时用 `tdiff --semantic` 比三份 transcript，任何差异先改规则（本文 + tnorm），不能先加允许清单。跨内核比较（P3）同样未跑过。

## 9. 对写入端的请求（需要 CORE / VIRTIO / SERVICES 对齐）

1. **VIRTIO（`vivian-rpmsg.c`）**：len > 256 时另打 `lsha=<8 位>` = sha256(data[8:len]) 的前 8 位（LiteRPC 负载，不含 8 字节帧头）。现在的 `sha=` 覆盖 seqno 字节，跨内核必然不同，tnorm 只能改写成 `sha=masked`，256 字节之后的负载差异看不到。tnorm 已支持：有 `lsha=` 时比 `lsha` 并丢 `sha`。
2. 任何带 `ape#k` 的行请同时保留 `raw=0x<AP 地址>`（N14 改写名字服务回复依赖 raw→k 映射；现有 rpmsg、`ns side=ap` 行已满足）。
3. 环 / vring 索引写回若要记录，用 §4 N12 里的事件名或 `B` 类。
4. 规格正文的 `E` 类（§3.3、§5.3、§8.3）建议改为 `S`，与 §14.1 和写入端一致；tnorm 两者都收。
5. `vivian-rsc.c` 的 `val=` 对 bufs 基址打 `ap:rpmsgbuf[0]`，`vdev-ready` 打 `bufs=ap:rpmsgbuf`；tnorm 已规整，写入端可选择统一。
6. `hs state=done why=` 的取值（ack / timeout / early）目前参与比较；若完整场景的三种时序下出现不同，再改为只比 `state`。

## 10. 已知限制

- 存储语义寄存器的次数、`seq=+k`、`hs why=` 是否跨三种时序稳定，只在合成数据和部分真实栈（握手前）上验证过。
- v1 的 BAR2/BAR4 分类假定原厂参考窗口；不同窗口编程的 v1 记录会被错分（只影响旧日志）。
- `tdiff` 的差异块用 `difflib.SequenceMatcher`，长流（> 数千条）时较慢；P1/P3 的记录在千行级。
- compare.sh 的启动判据只看 `psl-init: done` 与 `Kernel panic`，与运行器一致；WARN / 污点不在判据里（见串口日志）。
