# P3 差分测试：最终矩阵（修复阶段之后，key: fix）与历史记录

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

本文 §F 是**当前结论**（2026-12-11 07:10–08:40Z，模型二进制 `dbf349d4…`；O-1 跟进与 O-2 关闭后的现状见 §F.2 脚注 ³、§F.3、§F.4，`docs/p3-fixes.md` §6、§7）。其后保留 p3-ab、p3-c 两个阶段的原文（模型 `2de87fcf`、修复前的驱动与规则），作为历史；其中被修复阶段推翻或改变的说法在 §F.6 列出。逐条发现的处置见 `docs/p3-fixes.md`。
标记：【确认】= 运行或核对过，证据在 `logs/p3-fix-*.log`、`out/p3/{a,b,c}/`、`out/p3/fix/`；【推断】= 判断。

---

## F. 最终矩阵（key: fix）

### F.1 条件
- 模型：`qemu/MODEL_VERSION` overlay `ea10d38f…` / 二进制 `dbf349d4…` / volume `psl-stageb-qemu`（`model-version.sh --check` 通过）。三种配置的全部运行都在这个二进制上【确认】`logs/p3-fix-summary.log` 头、各 `serial.log` 的 `# qemu:` 行。
- 确定性配方不变（icount shift=0、smp 1、seed 42、rtc 固定、norandmaps、固定 initramfs）；payload 共用 `out/p3/a/payload`（`payload.sha256` 107 个文件；driver-native 含 `step15r`，§F.5）。
- (a) 原厂 GKI + 13 个原厂 copro 模块 + testctl；(b) 主线 6.12.58-stageb + B1–B5（`cma=64M`）；(c) 原厂 GKI + B1–B5（ACK 路线，签名 rpmsg_ns / VRB，DT `copro_mem_region`）。
- 判定：`difftest/p3-fix.sh`（不启动 QEMU）。每个运行名、每对：`compare.sh --pair P --name N`（语义：判定依据）、`--strict`（信息）、`tdiff --semantic --no-cut`（含关机拆除的整段记录，信息）。
- N12 计数（2026-12-11 O-2 起，`docs/p3-fixes.md` §7）：三种比较都用批处理容差——通知批处理类（vq0 kick / (2,0) kick 字 0x1、0x3，vq0 notify / (4,0) notify 字，MSI 11）差 ≤ max(1, 5 % × a) 且两侧都非 0 时只列为信息（矩阵行下的 `batching (info)` 行），其余计数（vq-used、vq1 kick、ipc-ack、tx-ack MSI…）与允许清单仍精确比较。

### F.2 矩阵【确认】`logs/p3-fix-summary.log`、`logs/p3-fix-cmp-<pair>-<name>[-strict|-nocut].log`

| 运行名 | 内容 | a-b | a-c | b-c | 不截断（3 对） | 确定性 a/b/c |
|---|---|---|---|---|---|---|
| scenario-static | 15 步 + step15r，driver-native-static | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| scenario-dl | 同上，dlopen libpicocopro.so | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| scenario-vendor | 原厂 bionic `vendor/lib64` literpc.so / lite_queue.so | PASS³ | PASS³ | PASS | IDENTICAL | 是/是/是 |
| scenario-vendor-sysext | 同上，换成 `system_ext/lib64` 那份（V13） | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| abi-common | abi-tests --no-traps + `__END__` | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| cli | copro-cli，pose-producer=on | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| scenario-static-topo2 | 拓扑 2（BAR 在 32 位窗口） | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| abi-disruptive | abi-common + `--disruptive`（lr16 PCI remove/rescan）（V2） | PASS¹ | PASS¹ | PASS | IDENTICAL | 是/是/是 |
| abi-exhaustive | `ulimit -n 4096` + `--exhaustive`（lr19 地址池耗尽，lq17）（V2） | PASS³（O-1 后曾 FAIL²） | PASS | PASS³ | IDENTICAL³ | 是/是/是 |

¹ 用户态允许清单 lr16 一处（§F.3 U-1）。
² 2026-12-11 O-1 跟进（`docs/p3-fixes.md` §6）之后：abi-* 三个运行名用修复后的 abi-tests 在 a、b、c 上各重跑两次，矩阵变为语义 **26/27 PASS**、不截断 26/27 IDENTICAL、strict b-c 9/9 PASS【确认】`logs/p3-o1-summary.log`（= 当时的 `logs/p3-fix-summary.log`，O-2 时另存为 `logs/p3-o2-prev-p3-fix-summary.log`；修复阶段的旧版 `logs/p3-o1-prev-p3-fix-summary.log`）。唯一差异：abi-exhaustive a-b 的 N12 计数 `vq0 kick q=0` 与 `ipc.d2c0 kick-word w=[0x1]` a 25 / b 24（lr14 名字查询处 B4 的回答先于 rx 补缓冲 kick，B3 合并了下一次补缓冲的 kick；R-6 同一机制、方向相反），用户态与其余流全部相同，`tdiff --batch-tolerance` 判 IDENTICAL【确认】`logs/p3-o1-summary.log`、`logs/p3-o1-cmp-a-b-abi-exhaustive-batchtol.log`。开放项 O-2：允许清单的处置待定（已由 ³ 取代）。
³ 2026-12-11 O-2 关闭（`docs/p3-fixes.md` §7，key: o2-close）：编排者决定通知批处理计数不属可观测契约，比较工具对 N12 批处理类统一用容差（只作信息），R-6 的两项精确允许删除；abi-tests lr16 rescan 后另等 `/dev/lq` 节点，abi-* 三个运行名在 a、b、c 各重跑两次、b-debug abi-disruptive 两次。矩阵：语义 **27/27 PASS**、不截断 **27/27 IDENTICAL**、strict b-c 9/9 PASS、确定性 27/27【确认】`logs/p3-fix-summary.log`（副本 `logs/p3-o2-summary.log`；O-1 版 `logs/p3-o2-prev-p3-fix-summary.log`）。被容忍并列出的差值共 4 对：scenario-vendor a-b、a-c（vq0 kick 与 kick 字 0x1：a 18 / b 19，即原 R-6）；abi-exhaustive a-b（a 25 / b 24）与 b-c（b 24 / c 25）；不截断比较里这几对的两侧各多 1（a 19 / b 20、a 26 / b 25…），差值相同【确认】`logs/p3-fix-cmp-<pair>-<name>[-nocut].log`。精确计数时 abi-exhaustive a-b 仍是 2 处差异【确认】`logs/p3-o2-cmp-a-b-abi-exhaustive-exact.log`。
- 每对都：启动 ok（`failed=0`、模块数 = 模块表：a 14、b/c 9）、`payload_rc` 相同、strace 相同（scenario 类）、ABI / cli 结果相同、等待时延在界内（b、c 都比 a 快：例 cli `literpc_ctrl0` a 600 ms / b 390 ms）、transcript 语义 IDENTICAL（scenario 13 流、abi 12、cli 11）。
- strict：b-c 9/9 PASS；a-b、a-c 9/9 FAIL，内容只有 D6 的 `mode=` 与位置（0x22231308 收发 + `lq ap-instance`，6 条）【确认】`logs/p3-fix-cmp-a-b-scenario-static-strict.log`。
- 计数（N12，新比较）：a-b / a-c 每个运行名只有 §F.3 的 3 个允许差值；scenario-vendor 另有 vq0 kick 与其 kick 字 a 18 / b 19（修复阶段：R-6，允许清单；O-2 起：批处理容差，信息）。b-c 修复阶段全部相同；O-2 时 abi-exhaustive b-c 的 vq0 kick / kick 字 b 24 / c 25（批处理容差，信息，见 ³）。
- regs：a 侧 8 条 `cN.DSET`（允许清单），b、c 侧 0 条。
- 生命周期 `stack`（b、c，非矩阵）：115/115、两次逐字节相同【确认】`out/p3/{b,c}/stack/serial.log`、`logs/p3-fix-{b,c}-final.log`。

### F.3 剩余差异与处置（全部）

| # | 差异 | 配置 | 处置 | 依据 / 证据 |
|---|---|---|---|---|
| R-1 | `regs.mbx` 8 条 `c4…c60.DSET`（W=1 R=2 / 周期） | a | 允许清单 `record`（只 a 侧、只这 8 个寄存器） | 原厂清 32 个入站 iATU 区域，24–31 落在邮箱存储寄存器（device-spec §3.3、§5.2）；B1 只编 9 个窗口 |
| R-2 | MSI 22 每周期多 1 | a | 允许清单 `count … delta=1/cycle` | D6：原厂 AP 实例命令走寄存器模式（tx-ack），B2b 等握手后走环（driver-plan 4.2，device-spec §14.3 N8） |
| R-3 | (4,2) ipc-ack 每周期多 1 | a | 同上 | D6：寄存器模式回复的 SEND=2 |
| R-4 | (4,0) 伪应答每周期 1 | a | 同上 | 原厂在域 4 上线时对空通道写 SEND=2（device-spec §5.3、N7） |
| R-5 | `mode=` 与 AP 实例命令的跨流位置 | a | N8（语义不比） | D6；只有 strict 报出 |
| R-6 | vq0 kick 与 (2,0) kick 字 0x1：b/c 多 1（scenario-vendor） | a-b、a-c | 修复阶段：允许清单 `count … side=b delta=1`（2 项）；**O-2 起：N12 批处理容差，列为信息，两项允许已删除**（`docs/p3-fixes.md` §7） | 原厂在接收回调里回答 V 侧的名字查询，紧跟的下一条消息在同一次回调里被消费，rx 只补一次缓冲；B4 用 work item 回答（回调已返回），每个缓冲补一次【推断，依据 transcript 顺序】；逐缓冲的 vq-used 与全部消息相同 |
| R-7 | vq0 kick 与 (2,0) kick 字 0x1：a 25 / b 24、c 25（abi-exhaustive，O-1 修复后出现） | a-b、b-c | N12 批处理容差，列为信息（O-2） | 与 R-6 同一机制、方向相反：lr14 名字查询处 B4 的回答先进 (2,0) 邮箱队列，rx 补缓冲的 vq0 kick 尚未被控制器取走时，下一次补缓冲被 B3 `psl_vv_notify` 合并；随调度变化，不丢通知【推断】（`docs/p3-fixes.md` §6.5、§7） |
| U-1 | lr16：a `not ok 16`（rescan 后名字服务不是 literpc0），b/c `ok 16`；及其摘要行、rc、payload_rc | a | 用户态允许清单（11 项，限 abi-disruptive、限 a-b/a-c） | 原厂观察：rescan 后名字服务端点 id 依次 1、3、2（被移除通道的 id 不释放）`logs/p3-fix-a-lr16obs.log`；B4 释放，仍是 0 |
| E-1 | ENV（内核名、模块表、debugfs 控制路径） | 全部 | U1，只作信息 | 配置身份；`devnodes=lq` 三种配置相同（D6 修复后） |

没有别的差异。原始记录层面的差别（资源表读法、SEND 读、DMA 地址、seqno、LQ 表清零写序、B 类计数）仍按 §6.1 的 N 规则处理，未变。

### F.4 调试内核（b）
`final-b.sh --variant debug`（KASAN、KFENCE、lockdep、kmemleak、DMA-API、UBSAN、DEBUG_OBJECTS…）：scenario-static、scenario-vendor、cli、abi-common、abi-disruptive、stack，各两次，6/6 逐字节确定【确认】`logs/p3-fix-bd-final-debug.log`。
- 与 (a) 比较：scenario-static、scenario-vendor、cli、abi-common **PASS**（`logs/p3-fix-cmp-a-bd-<名字>.log`）；内核问题行只有 abi 类的 lr08 `idr_alloc failed: -28`（原厂同样打印）。
- stack-debug：117/118，kmemleak 0、DMA-API error_count 0、lockdep debug_locks 1；唯一失败是 lr19 在调试内核 + icount 下超过用例的 180 s 时限（bringup-b 已记录的已知限制，`p2-bringup.md` §4.1）。
- **2026-12-11 O-2 关闭（`docs/p3-fixes.md` §7）**：abi-tests 再改（lr16 rescan 后等 `/dev/lq`）后 `abi-disruptive-debug` 两次 39 例 0 not ok、逐字节确定；与 (a) 用 `--pair a-bd` 比较 PASS（用户态允许清单 U-1 现在也覆盖 a-bd）【确认】`logs/p3-o2-bd-final-debug.log`、`logs/p3-o2-cmp-a-bd-abi-disruptive.log`。run-all 的 b-debug 步骤（6 个运行名 × 2）：12/12 PASS、6/6 确定，与 (a) 5/5 PASS（含 abi-disruptive），stack-debug **118/118**【确认】`logs/final-bd-final-debug.log`、`logs/final-cmp-a-bd-*.log`（`docs/p3-fixes.md` §7.6）。
- **2026-12-11 O-1 跟进（`docs/p3-fixes.md` §6）**：根因是测试侧竞争（abi-tests 抢在 `mdev -d` 建出 `/dev/literpc_ctrl0` 之前打开，ENOENT），abi-tests 修复后 `abi-disruptive-debug` 两次 39 例 0 not ok、逐字节确定，与 (a) transcript IDENTICAL、用户态只差 U-1（`--pair a-b` 标签下 PASS）；`abi-common-debug` 与 (a) PASS；`stack-debug` 118/118【确认】`logs/p3-o1-bd-final-debug.log`、`logs/p3-o1-cmp-a-bd-*.log`。下面一条与 stack-debug 117/118 是修复前的记录。
- **abi-disruptive-debug（修复前）：lr18 `not ok`（create/open），两次相同**；失败在 `literpc_ctrl0 ready`（40.398 s）之后、lq02（40.555 s）之前，内核无任何错误输出。同一调试内核上 6 种扰动变体（只跑 lr16+lr18、全部 lr、动态调试、打印 errno 的 abi-tests、修复前的驱动、独立程序逐步新建/打开）**全部通过**；stack-debug 里的 lr16→lr18 与 base 内核 (b)(c) 也都通过。主要假设：`/dev` 节点由 `mdev -d` 异步维护，lr16 只等 sysfs，lr18 撞上旧同名节点刚被删、新节点未建的窗口（测试竞争）【推断】。列为开放项 O-1（`docs/p3-fixes.md` §4 第 9 条）【确认】`out/p3/fix/dbg/`、`logs/p3-fix-bd-lr18*.log`、`logs/p3-fix-{b,bd}-devlag.log`。

### F.5 payload 变化
- `step15r`（V11）：上线后新句柄 open → `produce 2` → 读 2 个（TestQueue，COPRO）；`ap-queue ScnApQ 64 4` → open → `produce 2` → 读 2 个（重建的 AP 实例）。三种配置输出相同：`step15r read=2 [seq=17 …] [seq=18 …]`、`step15r ap read=2 [seq=0 …] [seq=1 …]`。去掉这 9 行后 `driver.out` 仍等于旧 `vendor.out`。
- `abi-lr19` payload = abi-common + `ulimit -n 4096`；`scenario-vendor-sysext` = scenario-vendor 换两份库。
- abi-tests 两次修改（只换 abi-* 启动的 `bin/abi-tests`）：O-1（`docs/p3-fixes.md` §6.3，等 `/dev` 节点与 sysfs 设备号一致）与 O-2（§7.3，lr16 rescan 后另等 `/dev/lq`）。现清单 `payload.sha256` `fe18213e…`、`payload-abi-common.sha256` `ccb0c244…`、`payload-abi-lr19.sha256` `c879c8fb…`，`payload-scenario-vendor-sysext.sha256` 不变【确认】`logs/p3-o2-payload-rebuild.log`、`logs/p3-o2-payload-compare.log`。

### F.6 被修复阶段改变的旧说法（下方历史原文中）
1. D6 / p3-ab key_facts："两边 `/dev/lq` 都早于 `/dev/literpc_ctrl0` 出现"——修复前在 (b)(c) 不成立（verify-diff V1）；现在成立（B5 先注册），且 ENV `devnodes=lq` 三种配置相同。
2. D2 / §7："关机拆除只在 abi-noend 出现、B1 无 `.shutdown`"——每个运行都有；B1 现有 `.shutdown`，不截断比较 27/27 相同。
3. §7："生命周期路径只在 (b) 测过、原厂没有对应"——lr16 / lr19 在原厂上能跑，已进矩阵；remove 顺序曾不同（BME 先于 MSI），已对齐。
4. §5 / §5.1："`tdiff-allow.txt` 0 项""regs 只作信息"——现在 regs 与 N12 计数都比较，允许清单修复阶段 6 项（R-1…R-4、R-6）；O-2 起 4 项（R-6 由批处理容差取代，`docs/p3-fixes.md` §7）。
5. D9 / abi-traps："陷阱 lq20 证明 B5 拒绝超长回复"——前提不成立（模型发不出 > 28 字节的回复，faults F2），已撤回。
6. scenario 类"`driver.out` = `vendor.out`"——现在是"去掉 step15r 后相等"。
7. N13 / N5 / U3 的规则描述（§3、§5）以 `docs/p3-fixes.md` §1.3 为准。

---

# 历史 1：P3 差分测试：配置 (a) 对 (b)（key: p3-ab，修复前）

状态：2026-12-11（04:44–04:55Z）。(a) = 原厂 GKI 6.12.58-android16-6 + 13 个原厂 copro 模块 + `psl_copro_testctl`；(b) = 主线 6.12.58-stageb + clean-room 驱动 B1–B5（+ VRB、`psl_vivian_testctl`）。两者都跑在同一个冻结设备模型上。
标记：【确认】= 本任务运行或核对过，证据在 `logs/p3-ab-*.log` 与 `out/p3/ab/`；【推断】= 判断。

---

## 0. 结论

| 项 | 结果 |
|---|---|
| 判定 | P3 矩阵 6 个运行名**全部 PASS**（`difftest/compare.sh --pair a-b`，语义模式）：用户态 stdout、退出码、规范化 strace、ABI / cli 结果、设备 transcript（`tdiff --semantic`）都相同；`tdiff-allow.txt` **0 项**【确认】`logs/p3-ab-summary.log` |
| 模型 | 冻结模型未改动：`qemu/MODEL_VERSION` 树 `79949e20…`、二进制 `2de87fcf…`、volume `psl-stageb-qemu`，`model-version.sh --check` 通过。所有 (a)(b) 运行目录的串口头都是这个二进制【确认】`logs/p3-ab-summary.log` 头 |
| 驱动 | **没有改驱动源码**：没有发现需要修的驱动行为偏差。所有剩余差异要么已由 N 规则排除，要么是 driver-plan / device-spec 规定的有意差异（§4）【确认】 |
| (b) 重跑 | (b) 全部运行在共享冻结模型上重跑（8 个名字 × 2 次，`logs/p3-ab-b-*.log`），8/8 两次逐字节相同；与 bringup-b 的同名产物 47/47 逐字节相同（transcript、driver.out、strace.norm、abi.results、cli.txt、串口正文）【确认】`logs/p3-ab-b-final.log`、`logs/p3-ab-b-repro.log`。`psl-stageb-qemu-b` 已不存在（bringup-b 已删，`docker volume ls` 核对）【确认】 |
| 修正的比较缺口 | (1) abi 运行改为两边同一个 payload：`abi-common` = `abi-tests --no-traps` + `echo __END__`（N17 截断）；(2) `compare.sh` 的 stdout 回退（PSL PAYLOAD 段）与 `cli.txt` 加了规范化 U1–U5（`difftest/payload-norm.py`）：只去掉配置身份与时间原点。自测 14/14 证明真差异仍被报出（§3）【确认】`logs/p3-ab-selftest.log` |
| regs.mbx 决定 | ref-a 的 tnorm 规则（`--regs info`）核对后**维持**：这 8 条恰好是原厂 iATU 清除循环中落在邮箱存储寄存器上的那部分（区域 24–31 → `c4…c60.DSET`），B1 的存储型寄存器访问为 0（§5.1）【确认】 |
| 原始 transcript | 6 个运行名在原始模式下都不同。差异全部能归到 15 类，每类都有对应的 N 规则或 spec 条款（§6）。扣掉原厂 iATU 清除循环（69 条）与资源表读法（212 / 43 条）这两类，scenario 剩 a 独有 23 条、b 独有 33 条【确认】`logs/p3-ab-rawcat.log` |

---

## 1. 方法

- 运行条件（两边相同）【确认】各运行目录 `serial.log` 头、`run.args` / `inputs.txt`：
  - 确定性配方：`-icount shift=0,sleep=off -smp 1 -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm`，`norandmaps`，initramfs `SOURCE_DATE_EPOCH=1700000000`。
  - 设备默认属性：a55-gate=vec11、握手 1 s、拓扑 0；pose-producer 只在 cli 打开。
  - payload 来自同一份冻结快照 `out/p3/a/payload/`（`PICO_PATCHES=0`），`psl.ut.*` 参数相同。
  - (b) 另加 `cma=64M`（主线内建 DT 没有 memory-region，p1-merge §8）。
- 运行器：
  - (a) `qemu/test/p3/ref-a-run.sh NAME REP`（新增 `LOG_PREFIX`、运行名 `abi-common`）；
  - (b) `drivers/test/p3/final-b.sh` / `run-b.sh`（新增 `--log-prefix`、运行名 `abi-common`）。
  - 运行目录：`out/p3/{a,b}/<名字>/`，第 2 次在 `rerun/`。
- 判定：`difftest/p3-ab.sh --all`（不启动 QEMU，只比较运行目录）。每个运行名做三件事：
  1. `compare.sh --pair a-b`：语义模式，**这是判定依据**；
  2. `compare.sh --strict`：全局顺序，保留 `mode=` 与 regs，只作信息；
  3. `tdiff.py --raw` + `difftest/p3-rawcat.py`：按类计数原始差异。

  输出：`logs/p3-ab-cmp-<名字>[-strict].log`、`out/p3/ab/<名字>/{semantic,strict}/`（报告 + 规范化输入）、`out/p3/ab/<名字>/{raw-tdiff,rawcat}.txt`、汇总 `logs/p3-ab-summary.log`、`logs/p3-ab-rawcat.log`。
- compare.sh 比较的节：
  - 启动：`psl-init: done`、无 panic、QEMU 二进制相同；
  - 用户态 stdout：`driver.out`，没有时用 PSL PAYLOAD 段并经 U1–U5；
  - `driver.rc`、`strace.norm`（ref-a 决定：同一程序之间不掩码）、`abi.results`、`cli.txt`（经 U5）；
  - env：只作信息；
  - transcript：`tdiff --semantic`，N1–N18 + regs 规则 + 允许清单。

## 2. 运行矩阵与判定

### 2.1 P3 矩阵（判定）【确认】`logs/p3-ab-summary.log`、`logs/p3-ab-cmp-<名字>.log`

| 运行名 | (a) 目录 | (b) 目录 | stdout | rc | strace | ABI / cli | transcript（语义） | 判定 | strict | 原始变化行 a / b |
|---|---|---|---|---|---|---|---|---|---|---|
| scenario-static | scenario-static | scenario-static | 相同 36 行 | 相同 | 相同 270 行 | — | 13 流相同 | **PASS** | 16 条不同 | 346 / 118 |
| scenario-dlopen | scenario-dl | scenario-dl | 相同 36 | 相同 | 相同 270 | — | 13 流相同 | **PASS** | 16 | 346 / 118 |
| scenario-vendor（原厂 bionic `literpc.so` / `lite_queue.so`） | scenario-vendor | scenario-vendor | 相同 36 | 相同 | 相同 269 | — | 13 流相同 | **PASS** | 16 | 346 / 118 |
| abi（公共子集） | abi-common | abi-common | 相同 64（U1–U4） | — | — | abi.results 39 行相同（33 ok / 0 not ok / 6 skip） | 12 流相同 | **PASS** | 16 | 327 / 108 |
| cli | cli | cli | 相同 77（U1–U5） | — | — | cli.txt 73 行相同（U5） | 11 流相同 | **PASS** | 14 | 340 / 106 |
| scenario-static-topo2 | scenario-static-topo2 | scenario-static-topo2 | 相同 36 | 相同 | 相同 270 | — | 13 流相同 | **PASS** | 16 | 346 / 118 |

- 每一行的 env 都是"不同（只作信息）"，内容是配置身份加 `devnodes=`（§4 D6）。
- regs 每一行都是 a 8 条、b 0 条，只作信息（§5.1）。
- 比较的流（scenario）：`hook hs iatu ipc.d4c0 lipc.0x22231308 lipc.0x2223130a lq pci rpmsg.v0x0 rpmsg.v0x406 rpmsg.v0x410 rpmsg.v0x411 rsc`，另有 X 类按集合比较（两边都是 0 条）。
- 四个 scenario 运行名的原始差异分类与计数完全相同（§6）。也就是说，原厂 bionic 库在两种内核上产生的设备侧行为与 pico-copro 相同。

### 2.2 补充比较（不计入判定）

| 名字 | (a) | (b) | 语义判定 | 内容 |
|---|---|---|---|---|
| abi-noend | abi | abi-notraps | FAIL | 用例集相同、无 `__END__`：abi.results 相同；stdout 只差命令行（`--no-traps`）；transcript 差 6 条，全部是原厂关机拆除（D2）【确认】`logs/p3-ab-cmp-abi-noend.log` |
| abi-traps | abi | abi | FAIL | (b) 跑陷阱 lr15 / lq20（ok），(a) SKIP；多出 `ns-query-raw`、`lq-reply-len 29`、`AbiTrapQ`、第二次 `ap-instance n=0x7`，X 1 条（`lq-reply-len`，模型一条消息最多 7 字），以及 D2（D9）【确认】`logs/p3-ab-cmp-abi-traps.log` |
| scenario-static / dlopen / vendor -debug | scenario-* | scenario-*-debug（bringup-b，2de87fcf） | PASS ×3 | debug 内核（KASAN、lockdep、kmemleak、DMA-API…）上同样相同【确认】 |
| cli-debug | cli | cli-debug | PASS | 同上 |
| abi-traps-debug | abi | abi-debug | FAIL | 与 abi-traps 相同的差异 |

## 3. 用户态规范化（`difftest/payload-norm.py`，由 `compare.sh` 调用）

问题【确认】`logs/p3-bringup-b-cmp-a-b-{abi,cli}.log`：没有 `driver.out` 的运行（abi、cli）用的是整段 PSL PAYLOAD，其中有 UT ENV 段（内核名、栈名、模块表、debugfs 控制路径、payload 文件哈希、`devnodes=`）、各段的 `ut: sha256` 行、等待时长，以及 abi-tests TAP 诊断里的内核 / 栈名与控制路径。这些按定义就随配置而变，所以 a-b 永远不同。scenario 运行的 ENV 本来就进 `env.txt`、不比较，两种运行的处理不一致。另外 cli 的位姿 `ts=` 是设备 V 时钟，两边 START 时刻不同，形成常数偏移 1 402 870 682 ns。

规则（只去掉"哪个内核 / 栈在跑"与"设备何时就绪"）：

| 规则 | 作用范围 | 内容 | 依据 |
|---|---|---|---|
| U1 | stdout 回退 | 去掉 UT ENV 段，改在"5d env（信息，不计数）"节逐行列出 | 配置身份；`devnodes=` 是 payload 开始等待设备**之前**的快照。与 `driver.out` 运行的处理一致 |
| U2 | stdout 回退 | 去掉 `ut: sha256 <段> <hex> <字节>` | 完整性摘要，它覆盖的段本身逐行比较 |
| U3 | stdout 回退 | `psl-waitfor: <dev> present after <N> s` → `T`；TAP `prerequisites after <N> ms:` → `T` | 时序（N2 的用户态对应）；其后的就绪状态保留 |
| U4 | stdout 回退 | TAP 诊断里 `kernel=K stack=S`、`stall_ctl=` / `lq_state_ctl=` 路径、`(stack=S)` 掩码 | 配置身份；debugfs 布局属允许差异（driver-plan §8 第 3 条） |
| U5 | stdout 回退 + `cli.txt` | 每个 `$ copro-cli pose` 块内 `ts=<N>` → `ts=+<N−N0>` | 只去掉时间原点；条数、顺序、10 ms 间隔仍比较 |

`--no-payload-norm` 可关掉这些规则。
自测：`difftest/selftest-p3ab.sh`，14/14 PASS【确认】`logs/p3-ab-selftest.log`。做法：在真实 (b) 运行目录的副本里注入一处改动（`serial.log` 与提取文件同时改），再与 (a) 比较。
- 未改动的副本 → PASS（cli、abi 各 1 例）。
- 下列改动都报 DIFFERENT：第 10 条位姿晚 1 ms；一个位姿值变化；少一条位姿；`/dev/lq not present`；`litequeue=missing`；一条 `ok` 变 `not ok`；TAP 头 `traps=on`；stderr 多一行；transcript 少一条 lq 记录。
- 只在 env 里的改动 → PASS，但 env 节报 DIFFERENT。
- 全部位姿加 5 s 常数偏移 → PASS。
- 真实 a-b 对加 `--no-payload-norm` → FAIL（说明这些规则确实是让结果通过的原因）。

回归：
- `qemu/test/tools-selftest/run-compare.sh` 9/9 PASS【确认】`logs/p3-ab-tools-compare.log`。它的 `--out` 用例改为可用 `COMPARE_OUT` 指定输出目录。第一次运行写到了 `out/p1-tools/compare-ref-ref/report.txt`，已用改动前的 compare.sh 重新生成恢复。
- tnorm / tdiff 自测 104/104 PASS（tnorm / tdiff 未改）【确认】`logs/p3-ab-tools-selftest.log`。

## 4. 发现的差异与处置

| # | 差异 | 根因 | 处置 / 类别 | 证据 |
|---|---|---|---|---|
| D1 | abi：lr15、lq20 在 (a) SKIP、(b) ok；stdout 与 transcript 随之不同 | abi-tests 默认只在 clean-room 栈跑 panic 陷阱（p0-feasibility §8） | **测试定义**：P3 的 "abi（公共子集）" = `abi-common` payload，两边都用 `--no-traps`、同一命令行。原厂上 `--no-traps` 与默认相同：abi.tap 只差等待毫秒数；transcript 只多 `echo __END__` 那一次 simctl 调用【确认】§2.2、`tdiff a/abi a/abi-common --no-cut` | `logs/p3-ab-cmp-abi.log` |
| D2 | abi：(a) 末尾多出 `msi-cfg en=0`、`link state=down`、`hs state=idle why=link`、`lq ap-instance-drop why=link`、`pci-cmd bme=0` | abi-tests 不发 `echo __END__`，关机流量进入比较。原厂 copro_pci 的 `.shutdown` 走完整 remove，B1 没有 `.shutdown` | **N17 截断**：`abi-common` 在 abi-tests 之后发 `p3-simctl 'echo __END__'`，两边 12 流相同。行为差异本身属 driver-plan §8 第 3 条（"关机 / 拆除流量（N17 截断之后）"）；device-spec §14.3 也写明 clean-room 计划没有定义同样的关机路径。不改驱动，列入 §7 | `logs/p3-ab-cmp-abi-noend.log`（6 条） |
| D3 | abi / cli 的 stdout：ENV、sha 行、等待时长、TAP 诊断身份字段不同 | 比较工具缺口（§3） | **规范化**：U1–U4 + 自测 | `logs/p3-ab-selftest.log` |
| D4 | cli：50 个位姿 `ts=` 常数偏移 1 402 870 682 ns | V 时钟原点（启动耗时不同） | **规范化**：U5 + 自测 | `logs/p3-ab-cmp-cli.log` |
| D5 | `regs.mbx` 8 条（a 有、b 无） | 原厂 iATU 清除循环的区域 24–31 落在 PCIe_MAILBOX `cN.DSET` 上 | **既有 tnorm 规则**（ref-a，`--regs info`），核对后维持（§5.1） | 每个报告的 `regs:` 行 |
| D6 | LQ 建实例命令 0x22231308：(a) 在握手**前**以寄存器模式发出并收到回复，(b) 在 `hs state=done` **后**以内存模式发出。用户态可见：payload 开始时 `/dev/lq` 在 (a) 已存在、在 (b) 还没有（`devnodes=`） | B2b 在握手完成前挂起域 2 的客户端发送（driver-plan §0、§4.2"测试：LiteQueue 命令在握手前发出时，阻塞到握手完成后以内存模式发出"）。原厂按通道当前模式直接发 | **规格允许的有意差异**：device-spec §14.3 N8 明确写"`mode=reg/mem` 是传输细节，语义比较不比（原厂 LiteQueue 建实例命令可能在握手前以寄存器模式发出，clean-room 驱动可能在握手后以内存模式发出）"，跨流顺序也不比。lq 流记录相同；`/dev/literpc_ctrl0` 出现时两边 `/dev/lq` 都已存在（cli 的 `psl-waitfor: /dev/lq present after 0.00 s` 两边相同）。语义模式下没有差异，不需要允许清单项。strict 模式报出（§6.2） | `logs/p3-ab-cmp-*-strict.log`、`out/p3/ab/*/rawcat.txt`（lipc-msg / msi / ipc-ack / mbox-access 各类） |
| D7 | (b) 每次 (4,c) 接收都先读一次 SEND（内存模式也读），(a) 不读 | B2a 的接收路径：读 SEND 判断是否有寄存器模式消息（跨模式切换的在途消息）以及链路丢失（全 1） | **原始层面，无设备影响**：device-spec §5.2"读无副作用"；N10 只比较解码后的消息 | rawcat `mbox-access` b-only |
| D8 | LiteQueue 表项删除时的清零写序：原厂 `e_sz, addr, name+16, name+24, name, name+8`，B5 `name…name+24, e_sz, addr` | memset 实现不同 | **原始层面**：模型把它解码成同一个 `lq op=destroy name=AbiDestroyQ idx=0x3 by=ap`（语义 lq 流相同） | `out/p3/ab/abi/raw-tdiff.txt`（other-access moved 4） |
| D9 | （补充）陷阱用例在 (b) 上通过 | 修正原厂崩溃路径（名字不以 NUL 结尾、超长 LQ 回复） | **有意差异**：driver-plan §8 第 3 条；只在补充比较 abi-traps 中出现 | `logs/p3-ab-cmp-abi-traps.log` |

其余原始层面的差异（B 类 `lqtbl-reads` 计数、vector 11 屏蔽、资源表读法、DMA 地址、seqno）见 §6。它们都不进入语义记录。
模型侧：没有发现模型缺陷或不确定性。(a)(b) 各自两次运行逐字节相同，模型的行为与 spec 一致，所以模型未改，也就不需要重跑 (a) 与 qtest【确认】`logs/p3-ab-b-final.log`、`out/p3/a/INDEX.txt`、§0。

## 5. 允许清单与依赖的 N 规则

`qemu/test/tdiff-allow.txt`：**0 项**，文件里只加了说明 P3 a-b 结果的注释。没有一项差异需要靠允许清单通过。语义判定依赖的既有规则如下：

| 规则 | 吸收的 a-b 差异 |
|---|---|
| N3 / N15 地址符号化 | vring / bufs / ipcbuf / lqbuf 的 DMA 地址不同（如 `vring0.dma` 0xbdc0c000 / 0xb9a8c000） |
| N5 / N14 seqno | LiteRPC seqno 字节（pico-copro 以 `CLOCK_MONOTONIC ^ pthread_self()` 播种，随内核时序变化） |
| N7 | `regs.*`（P3 规则）、`pci.mask`（vector 11 在原厂 virtio 建立期间多屏蔽 / 解除一次）、`ipc-ack spurious=1`（原厂在域 4 上线时对 (4,0) 写 2）、B 类 |
| N8 | LQ 命令 `mode=` 与跨流位置（D6） |
| N10 | iATU 按 `iatu-ready` 快照比较（原厂另碰 15 个未用区域，共 45 次访问：info 表 iATU 访问 189 / 144）；资源表按 status 写入时的字段比较（读法不同）；邮箱按解码消息比较 |
| N12 | `msi`（a 多 1 次 v=22 tx-ack）、`ipc-ack`（a 多 1 次寄存器模式回复应答）计数 |
| N13 | (b) 两次内存模式的 0x22231308 收发相同，被折叠（strict 下才可见） |
| N17 | 关机拆除（D2） |

### 5.1 regs.mbx 决定的核对【确认】
- 8 条 = `c4/c12/c20/c28/c36/c44/c52/c60.DSET` 各 W=1 R=2，共 24 次访问（info 表 "N7 store-only access a 24 / b 0"）。原始分类 `iatu-clear-loop` 的 69 条 = 15 个未用 iATU 区域（9–23）× 3 + 8 个邮箱别名 × 3。B1 的存储型寄存器访问为 0。
- device-spec §5.2：+0x00…+0x1c 是"存储，无副作用"，原文还注明"原厂 iATU 清除会碰邮箱区 +0x04"。driver-plan §8 第 3 条把"存储型寄存器的访问"列为允许差异。
- 可见性仍在：每个报告都逐条列出这 8 条；strict（`--regs compare`）把它们计为差异（§6.2）。
- 结论：维持 tnorm 规则。不用 `side=a` 允许清单项的理由同 p3-reference §3。

## 6. 原始（非语义）transcript 差异

### 6.1 分类计数（`tdiff --raw` 的规范化 = N1/N2/N7 cfg/N17；`difftest/p3-rawcat.py`）【确认】`logs/p3-ab-rawcat.log`

scenario-static、scenario-dlopen、scenario-vendor、scenario-static-topo2 四者的计数**逐项相同**：原始记录 a 860 / b 632，对齐后相同 514，变化 a 346 / b 118。

列的含义：
- a 独有 / b 独有：只在一侧出现的记录条数；
- 换位：两侧都有、只是位置不同；
- seqno：掩去 seqno 字节后相同；
- 地址：掩去已被符号化的 DMA 地址后相同。

| 类别 | a 独有 | b 独有 | 换位 | seqno | 地址 | 说明 / 依据 |
|---|---|---|---|---|---|---|
| iatu-clear-loop | 69 | 0 | 0 | 0 | 0 | 原厂清 32 个入站区域的 CTRL2。区域 9–23 是未用槽，24–31 是邮箱 DSET 别名；B1 只碰 9 个窗口（N10 / N7 regs）。**9 个窗口的编程序列两边逐行相同**（`iatu-access` 类计数为 0；topo2 也是） |
| rsc-read | 212 | 43 | 4 | 0 | 0 | 原厂按字段 4 / 8 字节读、轮询 status；B3 按 8 字节读（N10：rsc read 丢弃） |
| rsc-write | 0 | 0 | 0 | 0 | 3 | `vring0.dma` / `vring1.dma` / `bufs_dma` 的地址值（N3） |
| mbox-access | 16 | 31 | 2 | 0 | 0 | a：寄存器模式 LQ 发送（读 SEND、写 DR0–4、写 SEND=1）、LQ 回复接收（读 DR0–6、写 SEND=2）、(4,0) 伪应答、握手 DR2 地址；b：内存模式发送 SEND=0、各 (4,c) 读 SEND 共 29 次（D7）、握手 DR2 地址 |
| msi-mask | 2 | 0 | 4 | 0 | 0 | 原厂 virtio 建立期间多一对 v=11 屏蔽 / 解除；解除屏蔽顺序不同（N7） |
| msi | 1 | 0 | 1 | 0 | 0 | v=22：寄存器模式 LQ 发送的 tx-ack（N12） |
| ipc-ack | 2 | 0 | 0 | 0 | 0 | (4,0) `spurious=1`（N7）+ (4,2) 寄存器模式回复的应答（N12） |
| lipc-msg | 2 | 2 | 0 | 0 | 0 | 0x22231308 收发 `mode=reg` 对 `mode=mem`（N8，D6） |
| lq | 0 | 0 | 1 | 0 | 0 | `lq op=ap-instance` 的跨流位置（N8） |
| rpmsg | 0 | 0 | 0 | 27 | 0 | seqno 字节与覆盖它的 `sha=`（N14） |
| **合计** | 304 | 76 | 12 | 27 | 3 | |

其余运行名与上表的不同之处：
- abi（abi-common）：变化 a 327 / b 108。rpmsg seqno 只有 3（abi-tests 的报文在两边多数相同）；mbox-access b 40（接收次数更多）。另有两项：
  - D8 的 LQ 表清零写序（other-access 换位 4）；
  - B 类 `lq lqtbl-reads` 累计值 0x1e3 / 0x6e8（other 各 1）：B5 在这一时刻之前读 COPRO 队列表 1768 次，原厂 483 次；读无副作用，B 类按 N7 不比较。
- cli：变化 a 340 / b 106。mbox-access b 25；rpmsg seqno 21。其余与 scenario 相同。
- topo2 内部：b-topo0 对 b-topo2 只差 iATU 数值 36 / 36 + seqno；a-topo2 对 b-topo2 的 iATU 数值逐行相同（BAR 在 32 位窗口，`0x18010000`）。

扣掉 iatu-clear-loop 与 rsc-read 两类，scenario 剩 a 23 / b 33 条。

### 6.2 strict 模式（全局顺序 + `mode=` + regs compare）【确认】`logs/p3-ab-cmp-*-strict.log`
6 个运行名都 FAIL，内容都是同一类：
- `lipc.0x22231308` 收发（scenario / abi 3 + 3，cli 2 + 2）：D6 的 `mode=` 与位置，加上 N13 折叠的后果；
- `lq ap-instance` 位置 2；
- `regs.mbx` 8。

scenario / abi 共 16 条，cli 14 条。没有别的流出现在 strict 差异里。

## 7. 本比较**不能**证明什么

- **真机行为**：参考是原厂模块在**我们的设备模型**上的行为。模型按 spec 写，spec 里【推断】的部分（握手重发、0xa55 门控、LQ 服务、iATU 复位值等）两边共用，模型错误两边一起错，比较看不出来。
- **只覆盖跑到的路径**：15 步场景、39 个 ABI 用例（6 个 SKIP：lr15 / lq20 陷阱、lr16 PCI remove/rescan、lr19 地址池耗尽、lr17 / lq19 内核导出）、copro-cli 5 条命令。不在 a-b 对比中的有：
  - PM / 挂起（step 15 挂起子步两边 SKIP，编排决定）；
  - 链路重建与模块重载（只在 (b) 的 stack 运行里测过，原厂没有对应运行）；
  - 错误注入钩子（ipc-stall 钩子、握手拒绝、burst）；
  - 拓扑 1。
- **关机 / kexec**：N17 之后不比较。已知 B1 没有 `.shutdown`，原厂在关机时会关 MSI、BME 并下线握手（D2）。kexec 场景下 (b) 不会让设备停止 DMA【推断】。
- **时序与并发**：确定性配方下只有一种交错（icount、smp 1）。(b) 没有做 smp2 / 非 icount 的 a-b 比较；14.3 验收只在原厂内核上做过（p3-reference §6）。不同交错下的竞争（例如模式切换窗口）没有覆盖。
- **语义规则会故意丢掉一部分内容**，下列项**不比较**，对应的偏差查不出来：
  - kick / notify / msi / ack 的**条数**（N12）；
  - 寄存器的访问顺序与宽度（N10）；
  - 资源表读（N10）；
  - 跨流顺序与 `mode=`（N8）；
  - B 类与存储型寄存器（N7）。
- **用户态比较的范围**：
  - stdout / strace 只覆盖 payload 调用的库函数与系统调用；
  - sysfs 只覆盖库实际读的文件（driver-plan §8 第 2 条）；
  - U1 把 ENV（模块表、debugfs 路径、payload 开始时的 `/dev` 快照）移出判定；
  - U3 把等待时长移出判定。所以"设备出现得早或晚"只要程序会等，就不会判为差异（D6 正是这种情况）。
- **内核日志、debugfs 布局、中断名**：允许差异，不比较（driver-plan §8 第 3 条）。抽查结果：两边内核问题行都只有 lr08 引起的 `idr_alloc failed: -28` 一行（原厂由 `literpc_chrdev` 打印，b 由 `psl_literpc` 打印）。
- **性能与资源**：不比较。例如 (b) 读 LQ 表次数更多（§6.1），也不比较内存占用。
- **配置 (c)** 不在本任务范围。

## 8. 复现

```
source env.sh                                              # bash
qemu/test/p3/model-version.sh --check
qemu/test/p3/build-abi-common.sh                           # out/p3/a/payload/abi-common（只拷贝，不编译）
LOG_PREFIX=p3-ab-a qemu/test/p3/ref-a-run.sh abi-common 1 && LOG_PREFIX=p3-ab-a qemu/test/p3/ref-a-run.sh abi-common 2
drivers/test/p3/final-b.sh --log-prefix p3-ab-b --qemu-volume psl-stageb-qemu --payload-root out/p3/a/payload \
  scenario-static scenario-dl scenario-vendor abi-common cli scenario-static-topo2 abi abi-notraps   # 约 4 分钟
difftest/selftest-p3ab.sh                                  # 规范化自测 14/14
difftest/p3-ab.sh --all                                    # 判定 + strict + 原始分类
```
(a) 的其他 5 个运行名沿用 ref-a 的冻结参考（`out/p3/a/`，p3-reference §4）。

## 9. 改动文件、磁盘、开放问题

改动（全部在本任务的路径内）：
- 新增：`difftest/payload-norm.py`、`difftest/p3-rawcat.py`、`difftest/p3-ab.sh`、`difftest/selftest-p3ab.sh`、`qemu/test/p3/payload-abi-common.sh`、`qemu/test/p3/build-abi-common.sh`。
- 修改：
  - `difftest/compare.sh`：U1–U5、env 信息节、`--no-payload-norm`；
  - `qemu/test/p3/ref-a-run.sh`：`LOG_PREFIX`、`abi-common`；
  - `drivers/test/p3/run-b.sh`、`final-b.sh`：`--log-prefix`、`abi-common`；
  - `qemu/test/tools-selftest/run-compare.sh`：`COMPARE_OUT`；
  - `qemu/test/tdiff-allow.txt`：只加注释。
- 驱动源码、`qemu/overlay/**`、tnorm / tdiff 未改。

数据：
- `out/p3/a/payload/abi-common`（清单 `out/p3/a/payload-abi-common.sha256`；ref-a 的 `payload.sha256` 未改）；
- `out/p3/a/abi-common/`（+ `rerun/`）；
- `out/p3/b/{abi-common,abi-notraps}/` 新增 / 重跑，其余 (b) 目录重跑（内容与之前逐字节相同）；
- `out/p3/ab/`。

磁盘：`out/p3/ab` 约 5 MB，`out/p3/a/abi-common` 0.6 MB，`out/p3/b` 18 MB；initramfs 运行后都已删。没有新建 docker 对象。

开放问题：
1. B1 是否加 `pci_driver.shutdown`（关 MSI、清 BME，kexec 安全）？spec 允许不加（D2），但真机上值得做。加了以后需要重跑 (b)(c)。
2. abi-tests 本身仍不发 `__END__`。P3 通过 `abi-common` 包装解决；如果 userspace 拥有者愿意，可以把结束标记并入 abi payload。
3. (c) 与 b-c 比较应使用同一个 `abi-common` payload，以及新的 compare.sh（U1–U5）。

---

# 历史 2：配置 (c)：原厂 GKI + clean-room 驱动（ACK 路线），a-c 与 b-c（key: p3-c，修复前）

状态：2026-12-11（05:00–05:15Z）。(c) = 原厂 GKI 6.12.58-android16-6 Image + 原厂签名 `rpmsg_ns.ko` / `virtio_rpmsg_bus.ko`（/fwfs）+ 按 ACK 路线编译的 clean-room 模块（`drivers/build.sh stock`：`psl_vivian_pci`、`psl_vivian_mbox`、`psl_liteipc`、`psl_vivian_virtio`、`psl_literpc`、`psl_litequeue`、`psl_vivian_testctl`），**不加载**任何原厂 copro 模块，也不加载 msm / ipc-logging 桩。设备模型、payload、内核命令行与 (a) 相同。
标记：【确认】= 本任务运行或核对过，证据在 `logs/p3-c-*.log` 与 `out/p3/c/`；【推断】= 判断。

## C0. 结论

| 项 | 结果 |
|---|---|
| 判定 | a-c 与 b-c 各 6 个运行名**全部 PASS**（`difftest/compare.sh`，语义模式）：stdout、退出码、规范化 strace、ABI / cli 结果、设备 transcript 都相同。`tdiff-allow.txt` **0 项**【确认】`logs/p3-c-summary.log` |
| b-c strict | 6/6 **也 PASS**（全局顺序、`mode=`、regs 都比较）。b、c 两边的原始 transcript 只差 DMA 地址值与 LiteRPC seqno 字节（C3、C4）【确认】`logs/p3-c-cmp-b-c-*-strict.log`、`logs/p3-c-rawcat.log` |
| a-c 与 a-b 的关系 | 12 份 a-c 报告（6 个语义 + 6 个 strict）与对应的 a-b 报告逐行相同，只差配置身份（内核名、ENV 模块表）。a-b 的差异 D1–D9 与处置原样适用于 a-c（C1）【确认】§C3 |
| 驱动 | **源码未改**。`drivers/build.sh stock` 重编：8 个 .ko 与已发布的逐字节相同；`check_ko` 7× `RESULT: OK (0 failures)`，导入全部 "resolve with matching CRC and are permitted"；CRC 自检 PASS【确认】`logs/p3-c-build-stock.log`、`out/p3/c/drivers-stock-{before,after}.sha256` |
| 模型 | 冻结模型未改：`model-version.sh --check` 通过，所有 (c) 运行的串口头都是二进制 `2de87fcf`【确认】`logs/p3-c-summary.log` 头、`logs/p3-c-final.log` |
| 确定性 | 8 个名字 × 2 次，8/8 两次逐字节相同（串口正文、原始 transcript、全部结果文件）；补充的 stack、dtcheck × 2 也一样【确认】`logs/p3-c-final.log`、`logs/p3-c-extra-final.log` |
| DT 节点 | 35 个 copro 类平台设备（`bytedance,*`、`hmd_power_manager`）全部无驱动；PCI 端点由 `psl_vivian_pci` 驱动；`/proc/modules` 只有 9 个模块（2 个签名 rpmsg + 7 个 psl）【确认】`logs/p3-c-extra-run-dtcheck.log`（UT DTCHECK 段） |
| 内核命令行 | 与 (a) 完全相同，**不加 `cma=64M`**：B1 在原厂 DTB 上给端点挂上 DT memory-region `copro_mem_region`（与原厂 copro_pci 用的是同一个 CMA 池），所以 (c) 的 DMA 地址与 (a) **逐个相同**（`vring0` 0xbdc0c000、`vring1` 0xbdc10000、rpmsg 缓冲 0xbdc80000、ipcbuf 0xbdc00000、LQ AP 实例 0xbdd00000）【确认】`out/p3/c/scenario-static/serial.log`（`assigned reserved memory node copro_mem_region`）、两边 transcript 的 `rsc W` 记录 |
| 生命周期（补充） | (c) 上 stack payload **114/114**（全部重载 ×3、换序加载、部分重载含原厂签名 VRB、PCI unbind/bind ×3 + 持有文件、remove/rescan ×3、`abi-tests --disruptive --exhaustive` 含 lr16、lr19、陷阱）；与 (b) 的同一 payload 相比，整个 7438 条原始 transcript 只差 DMA 地址与 seqno【确认】`logs/p3-c-stack-bc.log` |
| pico-copro 补丁 | 0001/0002 不需要：payload 是 `PICO_PATCHES=0` 的冻结快照，三个 scenario 变体 stdout = `vendor.out`、0 控制失败【确认】 |

## C1. 方法

- 构建：`drivers/build.sh stock`（`DRV_LOG=logs/p3-c-build-stock.log`）。重编前后 sha256 相同，说明 bringup-b 以后 `out/drivers/stock` 一直有效。
- 运行器：`drivers/test/p3/run-c.sh [--rep N] NAME`（新增）。它调用 `stock/bringup/run-stock.sh --icount`，参数取自 `out/p3/a/<NAME>/run.args`，只把 `--modules` 换成 (c) 的模块表：
  - payload 根默认是 `out/p3/a/payload`（与 (a) 同一份冻结快照，直接引用，不拷贝）；
  - 模块表是 `out/drivers/stock/modules.list` 的快照：/fwfs 签名模块按路径引用，clean-room 模块按内容寻址放到 `out/p3/c/.ko/<sha256>/`（initramfs 可复现）；
  - 若模块表含原厂 copro 模块或桩，脚本拒绝运行；
  - 运行目录 `out/p3/c/<NAME>/`（rep 2 在 `rerun/`），布局与 `out/p3/a` 相同。另有 `run.args`、`inputs.txt`、`modules.list`、`qemu.txt`、`model.txt`、`kernel.txt`；initramfs 运行后删除。
- 运行名：P3 矩阵 6 个（`scenario-static`、`scenario-dl`、`scenario-vendor`、`abi-common`、`cli`、`scenario-static-topo2`），加补充的 `abi`（默认参数，自写栈上自动跑陷阱）、`abi-notraps`、`dtcheck`、`stack`。
- `drivers/test/p3/final-c.sh`（新增）：每个名字跑两次并做确定性检查，汇总 `logs/p3-c-final.log`。8 个名字共约 75 s 墙钟（每次启动 6–11 s）。
- 判定：`difftest/p3-c.sh --all`（新增，以 `p3-ab.sh` 为模板，不启动 QEMU）。每个 (pair, 名字) 做三件事：
  1. `compare.sh --pair a-c|b-c`，语义模式，**这是判定依据**；
  2. `--strict`，只作信息；
  3. `tdiff --raw` + `p3-rawcat.py`。

  输出：`logs/p3-c-cmp-<pair>-<名字>[-strict].log`、`out/p3/c/cmp/<pair>/<名字>/`、`logs/p3-c-summary.log`、`logs/p3-c-rawcat.log`。参考侧放在前面：a-c 是 a，b-c 是 b。
- compare.sh、payload-norm.py、tnorm / tdiff 都未改，用的是 p3-ab 的版本（`compare.sh` ab22a8c9、`payload-norm.py` b403fa01）。

## C2. 运行矩阵与判定【确认】`logs/p3-c-summary.log`、`logs/p3-c-cmp-<pair>-<名字>.log`

| 运行名 | (a) / (b) / (c) 目录 | stdout | rc | strace | ABI / cli | a-c transcript（语义） | a-c | a-c strict | b-c transcript | b-c | b-c strict | 原始变化行 a-c / b-c |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| scenario-static | scenario-static | 相同 36 | 相同 | 相同 270 | — | 13 流相同 | **PASS** | 16 条 | 13 流相同 | **PASS** | PASS | 342/114 ／ 31/31 |
| scenario-dlopen | scenario-dl | 相同 36 | 相同 | 相同 270 | — | 13 | **PASS** | 16 | 13 | **PASS** | PASS | 342/114 ／ 31/31 |
| scenario-vendor | scenario-vendor | 相同 36 | 相同 | 相同 269 | — | 13 | **PASS** | 16 | 13 | **PASS** | PASS | 342/114 ／ 31/31 |
| abi（公共子集） | abi-common | 相同 64（U1–U4） | — | — | abi.results 39 行相同（33 ok / 6 skip） | 12 | **PASS** | 16 | 12 | **PASS** | PASS | 323/104 ／ 7/7 |
| cli | cli | 相同 77（U1–U5） | — | — | cli.txt 73 行相同 | 11 | **PASS** | 14 | 11 | **PASS** | PASS | 336/102 ／ 25/25 |
| scenario-static-topo2 | scenario-static-topo2 | 相同 36 | 相同 | 相同 270 | — | 13 | **PASS** | 16 | 13 | **PASS** | PASS | 342/114 ／ 31/31 |

- stdout、rc、strace、ABI / cli 这几列 a-c 与 b-c 相同（三个配置两两相同）。
- env 每一行都是"不同（只作信息）"：
  - a-c：内核名、模块表、`devnodes=`（a 是 `lq`，c 为空，即 D6）；
  - b-c：只差 `kernel=` 和 `module=psl_virtio_rpmsg_bus`（c 用原厂签名 `virtio_rpmsg_bus`，它不在 ENV 的 psl/copro 模块表里）。b、c 的 `devnodes=` 都为空。
- regs：a-c 是 a 8 条、c 0 条，只作信息（D5）；b-c 两边都是 0。
- 内核日志：(c) 的问题行只有 abi 类运行里 lr08 的 `psl_literpc … idr_alloc failed: -28`，(a)(b) 也打印这一行；其余运行 0 行【确认】`out/p3/c/*/kernel.txt`。
- 里程碑（`out/p3/c/scenario-static/serial.log`）：
  - B1 绑定（stock target）：32 MSI、9 个 iATU 窗口、DT memory-region；
  - 1.70 s 握手进入内存模式；
  - 2.70 s `LiteQueue online (with AP instance)`；
  - 2.704 s 原厂 VRB 打印 `virtio_rpmsg_bus virtio0: buf size: 1024`，说明 `psl_compat.h` 设的 `vdev->buf_size` 生效；
  - 2.705 s `4/4 rpmsg channels created`，`literpc_ctrl0 ready`；
  - transcript 0 X；
  - 只有 out-of-tree 污染（`tainted=4096`），与 (a) 相同。

### C2.1 补充比较（不计入判定）【确认】

| pair | 名字 | 运行 | 语义 | 内容 |
|---|---|---|---|---|
| a-c | abi-noend | a/abi 对 c/abi-notraps | FAIL | 与 a-b 的 abi-noend 报告逐行相同（只差身份）：transcript 差 6 条原厂关机拆除记录（D2） |
| a-c | abi-traps | a/abi 对 c/abi | FAIL | 与 a-b 的 abi-traps 相同：lr15 / lq20 在 a 上 SKIP、c 上 ok，另有陷阱流量与 D2（D9） |
| b-c | abi-traps | b/abi 对 c/abi | **PASS**（strict 也 PASS） | 陷阱用例在两种内核上逐行相同（35 ok / 4 skip，`abi.results` 逐字节相同）；X 1 条 `lq-reply-len` 两边相同，连 transcript 行号都相同 |
| b-c | abi-notraps | b/abi-notraps 对 c/abi-notraps | **PASS**（strict 也 PASS） | 无 `__END__`、整段到关机：两边都没有 `.shutdown`，关机后的 transcript 也相同 |
| b-c | stack | out/p3/c/b-recheck/stack 对 c/stack | stdout 只差身份 / 地址 | §C4 C6；`logs/p3-c-stack-bc.log` |
| — | dtcheck | c/dtcheck（×2） | — | DT copro 节点不绑定（§C0） |

## C3. 原始 transcript 差异【确认】`logs/p3-c-rawcat.log`

- **b-c**：每个运行名只有三类差异：
  - `rsc-write` 地址 3 条：`vring0.dma`、`vring1.dma`、`bufs_dma`；
  - `mbox-access` 1 / 1 条：握手 DR2 = ipcbuf 地址；
  - rpmsg seqno：scenario 27 条，abi 3，cli 21。

  除此之外，记录的条数、顺序和取值逐条相同。scenario 是 632 / 632 条原始记录，对齐后相同 601 条。也就是说，同一套驱动在两种内核上对设备的访问序列完全一样。
- **a-c**：分类计数与 a-b（§6.1）相同，只少两项：a-b 有 `rsc-write` 地址 3 条，以及 `mbox-access` 中 DR2 地址那一条；a-c 没有，因为两边的 DMA 地址相同。scenario 是 a 860 / c 632，对齐后相同 518，变化 342 / 114，合计 a 独有 303、c 独有 75、换位 12、seqno 27。iATU 的 9 个窗口编程两边逐行相同，拓扑 2 也一样。
- 生命周期（`stack`，不截断）：b 与 c 各 7438 条原始记录，变化 187 / 187，分别是：
  - `rsc-write` 地址 45 条；
  - DR2 地址 14 / 14 条（14 个链路周期）；
  - seqno 124 条，另有换位 4 条。

  掩去 seqno 字节、`sha=` 和 DMA 地址值以后，两边的变化行集合相同【确认】`logs/p3-c-stack-bc.log`。

## C4. 差异与处置

| # | 差异 | 根因 | 处置 / 类别 | 证据 |
|---|---|---|---|---|
| C1 | a-c：与 a-b 相同的全部差异，即 D2（关机拆除，只在 abi-noend 出现）、D5 `regs.mbx`、D6 LQ 建实例命令的 `mode=` / 位置及 `devnodes=`、D7 SEND 读、D8 LQ 表清零写序、B 类 `lqtbl-reads`（a 0x1e3 / c 0x6e8，与 b 相同）、D9 陷阱 | 驱动行为（与内核无关） | 处置与 a-b 相同（§4、§5）：N 规则或 spec 规定的有意差异，不需要允许清单 | a-b 与 a-c 报告对照：12 份残差 0 行 |
| C2 | b-c：ENV 的 `kernel=`、`module=psl_virtio_rpmsg_bus` | 配置身份：原厂签名 VRB 替代 `psl_virtio_rpmsg_bus` | 只作信息（U1） | `logs/p3-c-cmp-b-c-*.log` §5d |
| C3 | b-c：DMA 地址值（b：全局 CMA，`cma=64M`，如 vring0 0xb9a8c000；c：DT `copro_mem_region`，如 0xbdc0c000） | b 用 QEMU 内建 DT，端点没有 memory-region；c 在原厂 DTB 上有 | N3 / N15 符号化，语义相同。c 的地址与 a 相同 | rawcat `rsc-write` / `mbox-access` |
| C4 | b-c：LiteRPC seqno 字节 | pico-copro 用 `CLOCK_MONOTONIC ^ pthread_self()` 播种，两种内核的时序不同 | N5 / N14 | rawcat `rpmsg` |
| C5 | stack payload 写死了 `psl_virtio_rpmsg_bus`，在 c 上不能用 | 测试侧（b 专用 payload） | **测试修正**：`drivers/test/p3/payloads/stack/run.sh` 改为自动识别 VRB 模块（有 `virtio_rpmsg_bus`、没有 `psl_virtio_rpmsg_bus` 时用前者），开始行加 `vrb=`。b 在冻结模型上重跑：114/114，`p3b:` 输出与 bringup-b 的原运行逐行相同（只差开始行）【确认】`logs/p3-c-stack-bc.log`、`logs/p3-c-b-stack.log` | 同左 |
| C6 | （工具观察）不截断比较 stack 时，`tdiff --semantic --no-cut` 在 3 个 rpmsg 流里报 112 处差异 | N14 把 seqno 改写为"相对本流第一条"的 `seq=+N`。一个流里有多个进程各自重新播种时，相对值就带上随机性 | **不影响 P3 判定**：矩阵运行在 `__END__` 处截断，6 个名字都 PASS。原始比较掩去 seqno 后相同（§C3）。记录给 tnorm 拥有者：可考虑按端点或进程重新计基 | `out/p3/c/cmp/b-c/stack/semantic-nocut.txt` |

没有发现驱动缺陷或模型缺陷。因此驱动未改，也就不需要按规则重跑 (b) 的矩阵运行；C5 只改测试 payload，已重跑 (b) 的 stack 运行。

## C5. 本比较**不能**证明什么（在 §7 之外，(c) 特有的部分）

- **只覆盖这一个原厂 Image**（`/fw/boot/boot/kernel`）以及 /fwfs 的签名 rpmsg 模块。`check_ko` 用原厂 ABI dump 核对导入（CRC、许可、kCFI）；运行时只证明加载和所跑的路径没问题，其他 GKI 构建的 KMI 兼容性没有验证。
- **DT memory-region**：(c) 的 DMA 来自原厂 DTB 端点节点的 `copro_mem_region`。没有这个节点时，B1 退回全局 CMA，代码里有 `dev_warn` 分支。这个回退在原厂内核上没有测过：原厂默认 CMA 只有 16 MiB（`cma: Reserved 16 MiB`），而 LQ AP 实例要 16 MiB，回退时可能不够【推断】。
- **没有 debug 内核**：原厂 GKI 没有 KASAN / lockdep 变体。(c) 上的内存与锁正确性只能间接引用 (b) debug 内核的结果（同一份源码、不同编译选项）【推断】。
- **ACK 编译路线与原厂编译器、配置的差别**：`check_ko` 检查 vermagic、`this_module` 布局、kCFI id、gnu.property。运行时只能覆盖到实际执行的路径。
- **DT copro 节点不绑定**只在 virt-copro DTB 上核对过。真机 DTB 节点更多，还有原厂其他模块可能加载（例如 hmd_pm、bd_event），它们与 clean-room 栈能否共存没有测试。
- 其余（PM、kexec / `.shutdown`、时序、语义规则丢掉的内容）与 §7 相同。

## C6. 复现

```
source env.sh                                              # bash
qemu/test/p3/model-version.sh --check
DRV_LOG=logs/p3-c-build-stock.log drivers/build.sh stock   # 与已发布的逐字节相同
drivers/test/p3/final-c.sh                                 # 8 个名字 × 2 + 确定性，约 75 s → logs/p3-c-final.log
drivers/test/p3/final-c.sh --log-prefix p3-c-extra stack dtcheck   # 补充 ×2 → logs/p3-c-extra-final.log
difftest/p3-c.sh --all                                     # a-c、b-c 判定 + strict + 原始分类 → logs/p3-c-summary.log
mkdir -p out/p3/c/b-recheck && drivers/test/p3/run-b.sh --qemu-volume psl-stageb-qemu --payload-root out/p3/a/payload \
  --log-prefix p3-c-b --out "$PWD/out/p3/c/b-recheck/stack" stack            # b 的 stack 对照（C5）
```

## C7. 改动文件、磁盘、开放问题

改动（全部在本任务的路径内）：
- 新增：
  - `drivers/test/p3/run-c.sh`、`drivers/test/p3/final-c.sh`；
  - `drivers/test/p3/payloads/c-dtcheck/run.sh`；
  - `difftest/p3-c.sh`。
- 修改：
  - `drivers/test/p3/payloads/stack/run.sh`：VRB 自动识别（C5）；
  - `qemu/test/tdiff-allow.txt`：只加注释；
  - 本文追加本节。
- 驱动源码、`drivers/build.sh`、`difftest/compare.sh`、`payload-norm.py`、`qemu/overlay/**`、tnorm / tdiff 未改。`out/drivers/stock` 重编后内容不变。

磁盘：
- `out/p3/c` 13 MB：运行目录、比较输出、`.ko/` 快照 2.5 MB 只含 clean-room 模块；initramfs 都已删。
- `logs/p3-c-*` 约 4.5 MB。
- 没有新建 docker 对象。主机剩余约 41 GiB。

开放问题：
1. B1 `.shutdown`（§9 开放问题 1）在 (c) 上同样适用。加了以后需要重跑 (b)(c)：`final-b.sh`、`final-c.sh` 各约 1–4 分钟。
2. N14 在一个流有多个播种进程时的计基方式（C6），归 tnorm 拥有者。
3. 真机 DTB 上 clean-room 栈与其他原厂模块共存（§C5 第 5 条），P3 范围外。
