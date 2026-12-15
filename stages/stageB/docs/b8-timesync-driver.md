# B8 时间同步驱动 `psl_time_sync`：设计、与原厂的有意差异、洁净室声明、测试结果

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

范围：洁净室拆分里**实现侧**的交付物。原厂 `time_sync` 模块的主线风格替代品，外加用户态 ABI 测试与三配置（a / b / c）比较。
规格只有一份：`docs/b8-timesync-spec.md`（下称"规格"，§ 号均指它）。记号沿用规格：tick、qns、vts、配置 a / b / c。

---

## 1. 交付物

| 路径 | 内容 |
|---|---|
| `drivers/psl_time_sync/psl_time_sync.c`、`Kbuild` | 驱动（一个模块，三种构建目标共用同一份源码，没有 `#ifdef`） |
| `drivers/include/psl_time_sync.h` | 内核内接口（通知链、取偏移、换算） |
| `userspace/tsync-tests/tsync-abi.c`、`build.sh` | 静态 TAP 测试程序及其构建（`userspace/build.sh --tsync-tests`） |
| `drivers/test/b8/run-tsync.sh`、`gen-scenario.py`、`payload/run.sh` | 三配置运行与比较、场景文件生成、客体内载荷 |
| 小改动（全部是可选开关，默认行为不变） | `drivers/build.sh`（`TSYNC=1`）、`drivers/test/p3/run-b.sh` / `run-c.sh`（`TSYNC=1`）、`stock/bringup/lib.sh`（`--cntfrq HZ`）、`stock/bringup/run-stock.sh`（`BR_STOCK_TSYNC=1`）、`userspace/build.sh`（`--tsync-tests`） |

构建与运行：

```sh
TSYNC=1 drivers/build.sh mainline psl_time_sync          # 另有 DEBUG=1、stock 两个目标
userspace/build.sh --tsync-tests                         # -> out/b8/tsync/bin/tsync-abi
drivers/test/b8/run-tsync.sh all                         # a、b、c 各启动一次，然后比较
```

不带 `TSYNC=1` 时 `drivers/build.sh` 完全看不到这个模块（不构建、不进 CRC 自检、不进 `modules.list`）。带 `TSYNC=1` 构建后另写一份 `modules.tsync.list`（= 默认列表 + `psl_time_sync.ko`），默认的 `modules.list` 内容不变。

---

## 2. 设计

### 2.1 结构

```
用户态                         内核 psl_time_sync                               Vivian（模型）
write(/dev/copro_ts, tick) ──► box 样本（最近一次）──┐
ioctl 01 / 02 / 03                                   ├─ 配对（±15 ms，最近 3 条）─► offset = box − vts
netlink 31：登记 / 注销 ◄──── 推送（单播，32 字节）◄─┘        ▲
                               通知链（内核内）                 │ Vivian 样本 {vts, 到达 qns, 序号}
                                                                └── psl_liteipc 上下文 0x30530705 ◄── (4,5) 寄存器模式消息
```

- **用户 ABI 部分是模块生命周期的单例**（netlink 内核套接字、misc 设备、测量状态）：协议号 31 和设备名 `copro_ts` 在系统里本来就只能有一个；它不依赖链路，所以链路周期（PCI remove / rescan、unbind / bind）前后 `/dev/copro_ts`、当前偏移、登记表都保持，和原厂"probe 不要求链路已上线"的可观测行为一致（§1.1）。
- **liteipc 一侧挂在设备模型上**：模块在每个绑定到 `psl_vivian_pci` 的端点下面加一个辅助设备 `psl_vivian.tsync.<n>`，自己的辅助驱动在 probe 里取 liteipc 提供者（照常建立 device link，没有就 `-EPROBE_DEFER`）并以 `flags = 0`（不回放）打开 `0x30530705` 的上下文，remove 里关闭。这样 `psl_liteipc` 解绑之前驱动核心会先解绑我们，不会留下"上下文还开着"的悬空状态（原厂 §1.9 的释放后使用问题在结构上不存在）。
- 辅助设备由本模块自己创建，而不是去改 `psl_vivian_pci` / `psl_liteipc`：时间同步是可选模块，既有驱动的二进制与默认运行必须逐字节不变。做法是 PCI 总线通知器：`BOUND_DRIVER`（且该设备确实是 `psl_vivian_pci` 的端点）时创建，`UNBIND_DRIVER`（先于端点驱动的 remove）时删除；模块加载时把已绑定的端点扫一遍。两条路径都在端点的 device lock 下、再取本模块的链表锁，顺序一致。
- 不绑定 DT 节点 `bytedance,copro-ts`：配置 b 用 QEMU 内建 DT，没有这个节点；模块不读任何 DT 属性，绑不绑都不影响 ABI。配置 c 的 DTB 里该节点保持未绑定（与 P3 的 `dtcheck` 约定一致）。

### 2.2 算法（规格 §3 的落实）

- `qns(tick) = floor(tick × 625 / 12)`，64 位无符号，先乘后除（乘积按 64 位回绕）。
- Vivian 样本：接收回调入口先读计数器得到到达 qns，再记 `vts`、内部序号（从 0 起），环形保留 3 条。消息字 1（序号）不读。
- box 样本：每次成功的 write 记 `qns(tick)`，序号从 1 起；`ioctl 03` 把 box 值与序号清零，其余不动。
- 配对：在有效的 Vivian 样本里取 `|到达 − box|` 最小且 < 15 000 000 者；若它的序号等于上次配对用过的 Vivian 序号，或当前 box 序号等于上次配对用过的 box 序号，则不出结果；否则 `offset = box − vts`，记下两个序号，推送，再调通知链。
- `mcu_offset`：每条消息到达时，若当前偏移 ≠ 0，则 `mcuToBox = coproMcuOffset + 当前偏移`；推送里带配对那一刻的 `mcuToBox`。
- **事件驱动**：每次 write 之后、每条消息到达之后各尝试一次（只有这两种事件能改变配对结果），没有定时轮询。"先写后到"由到达时的那次尝试完成。尝试直接在 write 的进程上下文 / liteipc 的投递工作队列里做，用一把互斥锁串行化，所以推送顺序 = 配对顺序。

### 2.3 用户 ABI

逐项照规格 §4.1、§4.2：

- netlink 31：`init_net`、无组、只有输入回调；请求只看 `nlmsg_len`（≥ 33）与负载前缀（`Register callback` 17 字节 / `UNREGISTER` 10 字节），`type / flags / seq` 不看；应答与推送都是 `NLMSG_DONE`、`flags = seq = pid = 0` 的单播，发往**请求头里的 `nlmsg_pid`**；文本应答带结尾 NUL（`nlmsg_len` 29 / 30 / 28）；推送负载 32 字节小端。登记时不推送。推送前逐个做存活检查（在初始 PID 命名空间里按 `nlmsg_pid` 查任务），任务不在了就删登记。
- `/dev/copro_ts`：misc 动态 minor，不设 mode。`write` 成功返回 **0**；> 4096 字节 `-EMSGSIZE`；缓冲区任何一段不可读 `-EINVAL`；前 8 字节小端为 tick，不足补 0。`ioctl 0x40016d01 / 02 / 03` 按规格，其他命令 `-EINVAL`；不提供 `read / poll / mmap / llseek / compat_ioctl`（VFS 默认值就是规格列的返回值）。

### 2.4 内核内接口

`include/psl_time_sync.h`：`psl_timesync_register_notifier` / `psl_timesync_unregister_notifier`（原子通知链，事件值 1，数据 = 与推送相同的 4 个 64 位字段）、`psl_timesync_copro_to_qtimer_ns`、`psl_timesync_get_offset`。语义同规格 §4.3 的四个函数；名字见 §3 第 9 条。

### 2.5 计数器频率的决定

**保持 `×625/12` 写死，不按真实频率换算。** 理由：

1. tick 的单位是用户 ABI 的一部分：用户态写原始计数、读回"QTimer 纳秒"，并用它和 Vivian 纳秒相加减；内核若改用真实频率，同一组输入的推送值就和原厂不同（规格 §6 把这个公式列为契约）。
2. `arch_timer_get_rate()` 在两种内核上都没有导出（规格 §6）；可用的只有 `arch_timer_read_counter`（两边都导出，原厂允许导入表里也有）。
3. 真机计数器就是 19.2 MHz；QEMU 用 `-cpu max,cntfrq=19200000` 对齐。

模块加载时读一次 `CNTFRQ_EL0`，不是 19 200 000 就打一行警告（"qtimer ns 不是纳秒"），仅此而已。上游化时这应当变成 DT / 时钟框架给出的频率加一个版本化的新 ABI，不在本阶段。

---

## 3. 与原厂的有意差异

用户可见结果在测试覆盖范围内逐字节相同（§5）。下面是全部已知的不同点。

| # | 差异 | 用户可见？ | 依据 |
|---|---|---|---|
| 1 | 不做每 jiffy 的无限轮询（Q5），改事件驱动 | 否（只少了唤醒与日志。配置 a 的两次运行墙钟 287 s / 204 s，b / c 为 5–36 s；推测与原厂的轮询有关，未单独验证） | 规格 §6"不要复现" |
| 2 | 校验 `nlmsg_len`：小于头长或大于实际数据报长度的请求直接丢弃、无应答 | 只对畸形请求；原厂此时越界读 | 规格 §1.9、§6 |
| 3 | 样本表、box、偏移、登记表都有锁；并发 write 不会互相破坏 | 否（Q7 本来是竞态） | 规格 §6 |
| 4 | 配对在 write / 到达的上下文里同步完成，不经工作队列 | 只在"两次 write 之间不等推送"的竞态里可见：我们每次 write 都确定地按当时的样本评估一次，原厂取决于工作队列何时运行 | 设计选择 |
| 5 | 到达时刻在 `psl_liteipc` 的投递回调（进程上下文）里取，原厂在硬中断里取 | 只影响配对窗口的边界：到达时刻偏晚几十微秒量级；±10 / −14 ms（配对）与 +20 / −16 ms（不配对）在 a / b / c 上结果相同 | `psl_liteipc` 的既有接口；偏移值本身不含到达时刻 |
| 6 | 空的样本槽不参与配对 | 仅当收到的消息不足 3 条、且写入的 tick 换算后距 0 不到 15 ms 时才可能不同；规格没有描述原厂此时的行为 | 规格 §3.1"保留最近 3 条" |
| 7 | 登记表上限 64 项，满了回 `REGISTER_NACK`（原厂只在分配失败时 NACK） | 只在第 65 个登记者 | 防止无特权进程无限占用内核内存 |
| 8 | 存活检查固定在初始 PID 命名空间里查，且把僵尸任务也算作已死 | 否（僵尸的套接字早已关闭） | 规格 §6 实现提示 |
| 9 | 内核内接口用本驱动自己的符号名（`psl_timesync_*`），不用原厂的 4 个名字 | 只对想直接加载在我们之上的原厂使用者模块 | 见下 |
| 10 | 不绑定 `bytedance,copro-ts` 平台设备；sysfs 里是 `/sys/bus/auxiliary/drivers/psl_time_sync/psl_vivian.tsync.0`，没有 `bytedance_time_sync` 平台驱动；misc 设备没有父设备 | 规格 §5.4 列为"可规范化" | §2.1 |
| 11 | 模块卸载 / 解绑路径完整（关闭上下文、注销 netlink、释放登记表）；netlink 31 被占用时加载失败并返回 `-EBUSY`，不留半初始化状态 | 否 | 规格 §1.9 |
| 12 | 没有 PM 回调（原厂的只打日志）；没有 ipc_logging 输出 | 否 | 规格 §1.6 |

**照原样复现的原厂怪癖**（规格 §6 留了选择余地的，按"用户可见结果与原厂逐字节相同"取舍）：Q1（加载后第一条消息不配对）、Q2（`mcu_offset` 滞后一次、首次为 0）、Q3（写较早脉冲的 tick 会再次配对并推送，当前偏移随之回退）、Q4（清空后 box 序号从 1 重计，可能撞上"上次用过的序号"）、Q6（偏移恰为 0 时不更新 `mcuToBox`）。它们全部来自同一条规则的字面实现（两个序号与"上次用过的序号"比较，初值都是 0），没有为任何一个单独写代码。Q1、Q2、Q3 在三配置比较里实测一致；Q4、Q6 没有测试覆盖。

**第 9 条的说明**：`stock/modbuild` 的静态检查要求"与原厂模块同名的导出符号，CRC 必须等于原厂导入者期望的值"。按规格 §4.3 的等价原型写出来，通知链两个函数的 CRC 恰好一致，另外两个（取偏移、换算）不一致——规格给的是等价写法，不保证参数名与类型拼写相同。在洁净室规则下不去反推原厂原型，所以改用自己的名字；将来若要在本驱动之上加载原厂使用者模块（`copro_reset`、`msm_drm` 等，不在 B8 范围），需要另写一个按原名、原 CRC 导出的垫片模块转调这四个函数。

---

## 4. 洁净室声明

- 本驱动、测试程序与脚本的作者只读过：`docs/` 下的规格与设计文档、本仓库自己的源码 / 脚本 / 日志 / 构建产物清单（符号名与 CRC 表）、主线 Linux 6.12.58 与 ACK 的公开源码。
- 没有读过分析侧的逆向材料目录、分析侧的临时目录、pico-copro 源码；没有反汇编、转储或以其他方式查看任何原厂二进制。
- 对原厂模块的唯一接触是**黑盒运行**：把未修改的 `time_sync.ko` 按规格 §1 的配方加载进 QEMU（配置 a），用本仓库自己的测试程序观察它的用户态 ABI 输出，作为比较基准。
- 代码里没有原厂代码、原厂日志字符串或原厂内部符号名；出现的常量都是规格列出的协议 / ABI 常量（msg_id、协议号、ioctl 号、命令与应答文本、15 ms、3 条、625 / 12）。

---

## 5. 测试

### 5.1 构建

| 目标 | 结果 | 日志 |
|---|---|---|
| 主线 6.12.58-stageb base（`W=1 C=1`、`WERROR=1`、`KMI_STRICT=1`） | 通过：0 条警告；57 个未定义符号全部可被原厂 GKI 上的未签名模块导入；CRC 自检通过 | `logs/b8-ts-build-mainline.log` |
| 主线 debug（KASAN / lockdep 等） | 通过：0 条警告（KMI 检查对 debug 变体只报告，与其他模块相同） | `logs/b8-ts-build-mainline-debug.log` |
| 原厂 GKI（ACK 路线，配置 c） | 通过：`check_ko.py` 0 项失败（vermagic、导入 57 / 57、kCFI、导出） | `logs/b8-ts-build-stock.log` |
| `checkpatch.pl --strict`、`kernel-doc -Wall` | 0 error / 0 warning / 0 check | `logs/b8-ts-checkpatch.log` |
| `tsync-abi`（`-Wall -Wextra -Werror`，静态） | 通过；无设备时按预期 bail out | `logs/b8-ts-userspace-build.log` |

### 5.2 测试方法

- 三种配置都用 `-cpu max,cntfrq=19200000`、`--icount` 确定性配方、`virt-copro-smp1.dtb`（a、c）/ 内建 DT（b）。`stock/bringup/lib.sh` 新增的 `--cntfrq` 只改 QEMU 的 `-cpu` 参数，DTB 与机器的匹配检查仍按 `-cpu max` 比较（DTB 不含计数器频率）。
- Vivian 一侧目前是模型的**原始钩子**：场景文件每个脉冲一行 `<T_k ms> x-ipc-v2a 5 0x30530705 <k> <vts 低> <vts 高> <mcu 低> <mcu 高>`，`T_k = 30000 + 1000k` ms，`vts_k = Q(T_k) + 5 000 000 000 + 1000k`，`mcu_k = 100000 + k`——正是规格 §5.6 参考向量的设置。
- `tsync-abi` 按同一张绝对时间表算出 `tick_k = floor(T_k / 52)`，用 `ioctl 02` 等到 `Q(T_k) + 100 ms` 再动作，"没有消息"= 300 ms 内收不到。输出是 TAP，按规格 §5.4 规范化：不打印 pid / 端口号、minor、`ioctl 02` 的读数和任何时刻；推送的 4 个值、头字段、数据报长度、应答文本、各 errno 都原样打印并与模型（规格 §3.2、§3.3 的公式）比对。
- 阶段：`common`（118 项，三配置相同）；`own`（只在自写栈上：畸形 `nlmsg_len`、4 进程 × 500 次并发 write / clear、之后脉冲照常）；`rebind` ×2（解绑再绑定本驱动的辅助驱动；解绑再绑定端点 = 新的链路周期，辅助设备消失又出现；之后偏移保持、脉冲照常）。
- 覆盖的规格场景：S1、S2、S4、S5、S6、S7、S8、S9、S10、S11、S13、S15、S17，以及 §5.6 的 k = 0…11 全部参考值、Q3。S0 只做了"单调、10 ms 睡眠量得 10–40 ms"。未覆盖：S3（漂移）、S12（位姿端到端）、S16（链路 down 期间的脉冲）——需要模型对端；S14 的"加载前"一半（载荷在模块加载之后才运行）。

### 5.3 结果

| 配置 | 内容 | 结果 | 日志 |
|---|---|---|---|
| a | 原厂内核 + 原厂栈 + 原厂 `time_sync.ko`（第 14 个模块，14 / 14 加载） | `common` 118 / 118 ok；runner PASS；内核问题行 0 | `logs/b8-ts-run-a.log` |
| b | 主线 base + 自写栈 + `psl_time_sync` | `common` 118 / 118、`own` + `rebind` 32 / 32 ok；PASS；内核问题行 0 | `logs/b8-ts-run-b.log` |
| c | 原厂内核 + 自写栈 + `psl_time_sync` | 同 b；PASS；内核问题行 0 | `logs/b8-ts-run-c.log` |
| bd | 主线 debug（KASAN、lockdep、kmemleak 等），自己的时间表（T0 = 90 s），不参与比较 | `common` 118 / 118、`own` + `rebind` 32 / 32 ok；PASS；KASAN / lockdep / UBSAN 无报告，结尾两次 kmemleak 扫描报告 0 行 | `logs/b8-ts-run-bd.log` |

比较（`out/b8/tsync/compare.txt`，副本 `logs/b8-ts-compare.log`）：

- `common`：a、b、c 三份输出的 sha256 相同（`f9074c85…`），**a vs b、a vs c、b vs c 均逐字节相同**。
- `own`：b vs c 逐字节相同（`51528dcb…`）。
- 整套（a、b、c、比较）跑了两遍，两遍的 sha256 完全相同（icount 配方下可复现）。
- 原厂模块的 118 项与规格的描述全部吻合，包括 §5.6 的参考向量（例如 k = 1：−5 000 001 000 / 0；k = 2：−5 000 002 000 / −4 999 900 998；k = 9 先写后到：−5 000 009 000 / −4 999 906 991），以及规格没有明说、这次补测的两点：缓冲区后半段不可读的 write 也返回 `-EINVAL`；从另一个套接字发出的请求，应答到达 `nlmsg_pid` 指的那个端口而发送者收不到。
- 设备级 transcript：三种配置里注入的消息全部送达并被应答（a 22 条，b / c 35 条——后者多跑了 `own` 阶段）；(4,5) 上的消息内容相同。a 与 b / c 的寄存器访问序列不同（自写邮箱控制器先读 SEND 再读数据字），这是既有邮箱层的差异，与本驱动无关；打开 `0x30530705` 的上下文没有产生任何域 3 的设备访问。

### 5.4 没有做的

- `drivers/test/p3/run-b.sh` / `run-c.sh` 的 `TSYNC=1` 开关只做了语法检查，没有实跑：这两个脚本的模块快照固定写到 `out/p3/{b,c}/.ko`，而本任务不得触碰 `out/p3`。三配置运行走的是 `drivers/test/b8/run-tsync.sh`（直接调用 bring-up 运行器，输出全在 `out/b8/tsync/`）。
- 相对触发模式（`tsync pulse`，规格 §5.4 的不变式检查）没有实现，现在只有绝对时间表的严格模式。

---

## 6. 切换到模型的时间同步对端

> 集成注（b8-int，`docs/b8-integration.md`）：已切换并跑通。`PEER=1 TS_OUT=$PWD/out/b8/tsync-peer TS_LOGP=b8-ts-peer drivers/test/b8/run-tsync.sh b c a compare`：a 118/118，b、c 118/118 + 32/32，`common` 三配置逐字节相同（`logs/b8-ts-peer-compare.log`）。下面第 2 点的落实：对端默认关闭、场景里 `tsync on` + `tsync arm`；`tsync-ipc-delay=0`（默认的 2 ms 会让 k10 "脉冲 − 14 ms" 落到窗口外，§4 F-2）；`coproMcuOffset` 由场景在每个脉冲前 `tsync set mcu-off` 逐个改（`tsync-abi` 的 peer 模式相应按 `--mcustep` 期望）。三配置矩阵里的运行名 `tsync-abi` 只跑 `common` 阶段；原始钩子（`x-ipc-v2a`）的结果仍在 `out/b8/tsync/`。相对触发模式由 `cli-timesync` 覆盖（规则 N19）。S3、S12、S16 仍未做。

测试程序里脉冲的来源集中在 `pulse_get()`（给出脉冲 k 的 T、tick、期望的 `vts` 与 `coproMcuOffset`），其余代码不关心消息是谁发的。对端就绪后：

1. `PEER=1 drivers/test/b8/run-tsync.sh …`：场景文件改成 `tsync on` + `tsync arm <T0> <PERIOD> <COUNT>` 两行，`tsync-abi` 以 `--vclock peer` 运行（期望值改用规格 §5.2 的 `vclock` 公式，参数 `--v0 --ppm --mcu0`），测试流程与输出格式不变。
2. 需要模型作者确认 / 提供的东西：
   - 场景文件里能用 `tsync on`、`tsync arm`（绝对虚拟时间表），且对端默认关闭；
   - `tsync-ipc-delay` 可设为 0 或一个已知值：现在的流程假定消息在 `T_k` 即刻发出（`k = 9` 在 `T_k − 30 ms` 写入并检查"到达前 15 ms 内无推送"；默认 2 ms 的延迟不影响结果，但要小于 15 ms）；
   - `coproMcuOffset` 是否每个脉冲不同（现在的原始注入用 `100000 + k`，能分辨"用的是哪一条消息的值"；对端若是常数，Q2 的检查会弱一些，建议允许场景里 `tsync set mcu-off` 逐脉冲改）；
   - S0 的夹逼自检（`tsync now`）、S3、S5、S16 需要客体到模型的命令通道（sim_ctl 的 `tsync …` 词汇）；到时在 `tsync-abi` 里加一个经 LiteRPC 发命令的脉冲来源即可；
   - S12 需要位姿生产者改用同一个 `vclock`。
