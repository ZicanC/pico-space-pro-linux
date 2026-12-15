# B8 用户态：传感器 / 时间同步通路的库补丁、命令行、ABI 测试与 payload（key: b8-user）

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

范围：阶段 B8 的客体用户态部分——pico-copro 的补丁 0003–0006、`copro-cli imu` / `sensor` / `timesync` 的确定性输出、传感器内核 ABI 测试 `sensor-abi`、三个新的 P3 运行名的 payload 定义、构建接入。依据只有 `docs/b8-sensor-spec.md`、`docs/b8-timesync-spec.md`、本目录自己的代码，以及分析侧给出的一个库补丁提案（`pico-copro-sensor.patch`）。
标记：【确认】= 有构建 / 运行证据（日志路径）；【未跑】= 写完但还没有在客体里执行过；【假设】= 依赖尚未成文的接口（模型文档 `docs/b8-model.md` 在本文完成时还不存在）。

## 0. 状态

| 项 | 状态 |
|---|---|
| 补丁 0003–0006 叠加应用、p0 / p1 两份 pico-copro 0 警告、`test_host` 90 / 123 项通过 | 【确认】`logs/b8-userspace-build.log` |
| `sensor-abi`、`copro-cli-b8` 静态构建（`-Wall -Wextra -Werror`）、无设备自测（n01 / n02 `not ok`，其余 SKIP；用法错 2；CLI 缺设备 1） | 【确认】同上 |
| 三个 payload 定义 `sh -n` 通过、`out/userspace/payload/b8` 组装 | 【确认】同上 |
| 在任何内核配置上实际运行 `sensor-abi` / `cli-imu` / `cli-timesync` | 【未跑】模型的传感器服务、时间同步对端与两套驱动都还没有就绪 |
| `sensor-smoke`（另一位作者的文件） | 构建脚本里已留位置：`userspace/sensor-tests/sensor-smoke.c` 存在就按同样方式编进 `bin/` 与 `payload/b8/bin/`，不存在则跳过 |

没有改动：`out/p3/a/payload`（冻结快照，`scripts/p3-payload.sh check` 仍通过【确认】）、`run-all.sh`、默认运行列表、`qemu/**`、`stock/**`、`drivers/**`（`drivers/test/p3/payloads/` 下新增三个目录除外）。

## 1. 文件

| 路径 | 内容 |
|---|---|
| `userspace/pico-copro-patches/0003-sensor-q10-rate-typed-events.patch` | 分析侧提案原样收入 |
| `userspace/pico-copro-patches/0004-sensor-spec-corrections.patch` | 0003 与规格不一致之处（§2） |
| `userspace/pico-copro-patches/0005-timesync-copro-ts-and-sync-client.patch` | `/dev/copro_ts` 封装 + netlink 31 同步客户端 |
| `userspace/pico-copro-patches/0006-cli-deterministic-sensor-timesync.patch` | 命令行（§3）及其需要的几个库函数 |
| `userspace/pico-copro-patches/README.md` | 每个补丁逐块说明（已更新） |
| `userspace/tools/copy-pico-copro.sh` | `--check` 语义调整（§5） |
| `userspace/sensor-tests/sensor-abi.c` | 传感器内核 ABI 测试（§4） |
| `userspace/build.sh`、`userspace/tools/build-in-container.sh` | B8 段（均以 `# --- B8 sensor path` 注释包住） |
| `drivers/test/p3/payloads/{sensor-abi,cli-imu,cli-timesync}/run.sh` | 新运行名的 payload 定义（§6） |
| `out/userspace/bin/{sensor-abi,copro-cli-b8}`、`out/userspace/payload/b8/` | 构建产物 |

## 2. 库补丁与规格的核对

各补丁改了什么见 `userspace/pico-copro-patches/README.md`。这里只列核对结论。

**提案（0003）与 `b8-sensor-spec.md` 一致的部分**：采样率 Hz × 1024（§2.4、§3.2）；配置结构 32 字节与参数字的放法（q1 = again | atime << 16，q2 = astep，q3 = fgain | ftime << 16）；环头偏移 +0x10 / +0x14 / +0x18 / +0x20 / +0x28 / +0x40 与"先加计数、拷完再动写指针"（§2.8）；对映射只做自然对齐的 32 / 64 位访问（§1.8 R2）；类型 1 / 2 / 3、6、7、11、12 的字段偏移（§2.7）。

**不一致，规格为准（0004）**：
1. 基址为 0 的指针对被当成不可用 → 规格 §3.3 允许任意一对、只有差有意义。不改的话，若替代驱动选择基址 0，步进投放的最后一个事件永远读不出来。
2. 类型 10 的序号取 +0x27 → 规格 §2.7 布局 B 的帧序号在 +0x28（+0x27 是计数）。

**规格没有规定、提案自选而保留的**：类型 7 的温度换算；类型 8 / 9 / 13 / 14 / 15 不做结构化解析。

**时间同步（0005）**：库原有的 netlink 客户端与 `b8-timesync-spec.md` §4.1 逐条一致，行为不用改；缺的是 `/dev/copro_ts` 封装与可逐条取样本的接口，已补。要点：`write` 成功返回 0（库把非 0 当错误，与原厂库相同）；ioctl 号照抄 0x40016d01 / 02 / 03；`pc_time_qns` 先乘 625 后除 12。

## 3. 命令行（`copro-cli-b8` = 打全补丁的 `copro-cli`）

```
copro-cli imu|sensor [n] [hz] [--dev sensor|ctrl|tracker|als|PATH] [--types T,..] [--q Q0,Q1,Q2,Q3]
                     [--raw] [--norm] [--group] [--timeout-ms MS] [--ready FILE] [--keep]
copro-cli timesync [--count N] [--tick T].. [--ticks-stdin] [--timeout-ms MS] [--norm]
                   [--v0 NS] [--ppm P] [--mcu-off NS] [--no-vclock] [--clean] [--ready FILE]
```

传感器：
- `n` = 打印的事件数（固定个数；`--group` 时是每个类型 n 个，按 `--types` 的顺序分组打印——定时模式下各类型交错顺序随内核变，分组后不变）。先收齐再打印。
- 每个事件一行，按类型解码：1 / 2 / 3 → `idx`、`xyz`、（1 / 2）`temp`；6 / 10 / 7 → `src`、`idx`、原始 s16（不打印换算后的浮点）、第二时间戳；11 → again / atime / astep / 13 个通道；12 → 各采样 `raw/gain/ftime/status`；13 / 14 → 几个头字段 + 0x30…0x1363 的 FNV-1a；其他 → +0x18…+0x3f 的十六进制。
- `--raw`：整条事件的前 152 字节十六进制（更长的元素另加整条的 FNV-1a）。
- 输出里没有墙上时间。`ts` 是事件自带的 Vivian 时间戳（步进模式下只是样本序号的函数）；`--norm` 把它换成相对同类型第一条的差 `dts`，第二时间戳换成相对本事件的差。
- `--timeout-ms`：连续这么久没有新事件就退出（状态 3，信息只进 stderr）；`--ready FILE`：配置完成后创建文件，供脚本在此之后再让模型投放。
- 最后一行 `dropped=N`；退出前把启用的类型配成 rate 0（`--keep` 不配）。

时间同步：
- 流程：打开 `/dev/copro_ts`、`ioctl 01` 取初始偏移、netlink 登记（打印 `registered`）、对每个 tick：写入（`write i tick=… ret=0`）→ 等一条推送（默认 1000 ms）→ `push i copro_offset=… vts=… box_qts=… mcu_offset=…` 或 `push i none`；结束时 `offset final=…`、`pushes=N`，注销。不给 tick 时只收 `--count` 条推送。
- tick 的来源：`--tick`（可重复）或 `--ticks-stdin`（每行一个；由脚本从模型的 `tsync pulse` / `tsync get` 回复里取出喂进来）。
- `--norm`（规格 §5.4 的相对模式）：不打印原值，逐条检查并打印 `push i ok` 或 `push i BAD <sum|box|vclock|mcu>`：`sum` = `box_qts − vts == copro_offset`；`box` = `box_qts == qns(写入的 tick)`；`vclock` = `vts == v0 + Q + sign(ppm)·floor(Q·|ppm| / 10^6)`（Q = `box_qts`，参数默认同规格 §5.2：5e9 / 20；写入的 tick 故意带偏差时用 `--no-vclock`）；`mcu` = `mcu_offset == mcu_off + 上一次偏移`（上一次偏移为 0 时保持旧值；初值取自 `ioctl 01`）。`ioctl 02` 的值从不打印。初始 / 最终偏移打印成 `zero|nonzero`、`matches-last-push|differs`。

## 4. `sensor-abi`

静态、无依赖、只用原始系统调用；TAP 13。事件由模型的步进钩子产生（`sensor-emit` / `sensor-burst` / `sensor-fault` / `sensor-state`，规格 §4.1），经 `sim_ctl_svr`（LiteRPC，测试里自带最小客户端）下发；规格 §4.2–4.3 的合成数据公式在测试里重新实现，从环里读到的**每个字节**都与期望比较（环头按 §3.3 规范化：只看 elem_cnt、wr_cnt、指针差、分配大小、elem_size）。读映射只用对齐的 64 位访问。

```
sensor-abi [--wait S] [--only ID[,ID..]] [--timeout S] [--traps] [--multi-open] [--timer] [--strict-errno] [--list]
sensor-abi [--wait S] --simctl '<钩子命令>'       # 发一条钩子命令、打印回复（payload 脚本用）
```

输出稳定性（同一个二进制在三种配置上逐字节比较 stdout）：
- stdout 不含时间、地址、pid、内核名、与调度有关的计数；这些只进 stderr（`sensor-abi: …`）。
- 不做栈自动识别：同样的参数在三种配置上得到同样的用例列表。会让原厂驱动 panic 的输入（s23）只在 `--traps` 下跑；同一节点多个打开者（s24m）只在 `--multi-open` 下跑；定时模式（s16）只在 `--timer` 下跑。
- 规格标为〔附带〕的 `open()` 失败 errno 只在 `--strict-errno` 下判定，否则有出入时只在 stderr 记一行。
- 原厂不看、替代驱动可以选择看的结果码（场景 19、20）：用例两种行为都算通过，stdout 用一行 `# obs <id> …: accepted|rejected` 记录实际行为——替代驱动若更严格，这一行就是逐字节比较里唯一的差异，须进允许清单。
- 每个用例在 fork 的子进程里跑，默认 120 s 上限（慢用例 ×3）；失败行 `#   FAIL (line L) …` 里的数值都是相对量。

| id | 规格场景 | 检查（摘要） | 需要 |
|---|---|---|---|
| n01 / n02 | §1.5、§3.1 | 三个传感器节点 / `copro_als` 是 `/sys/class/misc/<名>/dev` 对应的字符设备 | — |
| s01 | 1 open-close | 三个节点逐个：新环 elem_cnt 400、elem_size 152、wr_cnt 0、指针差 0、分配 0xf000、槽全 0；`read` / `write` → EINVAL；`poll` 恒就绪 | 节点 |
| s02 | 2 single-type | 类型 1 @ 1000 Hz，50 个事件逐字节；rate 0 | 钩子 |
| s03 | 3 three-nodes | 1、2、3、10 → sensor 环（顺序 = 投放顺序），6 → ctrl，7 → tracker；3 批 × 60 个；逆序关闭 | 钩子 |
| s04 | 4 als | `ioctl 0x80016d02` = {0x3d000, 50, 4992}；13 / 14 各 10 个 4992 字节事件逐字节；重新打开后 wr_cnt 与写指针延续、样本序号重新从 0 | als、钩子 |
| s05 | 5 sensor+als | 两个客户端互不影响，两种关闭顺序 | als、钩子 |
| s06 | 6 rate-change | 类型 2：1000 Hz → 500 Hz，时间戳步长 1 000 000 → 2 000 000，序号连续 | 钩子 |
| s07 | 7 disable-enable | rate 0 后 `sensor-emit` 回 `not-enabled 1`；重新启用后序号接着走 | 钩子 |
| s08 | 8 参数 | 类型 11 / 12 的参数字经 CONFIG 到达服务（事件里的回显字段），改参数后跟着变 | 钩子 |
| s09 | 9 cross-node-config | 经 ctrl 的 fd 配类型 1，事件进 sensor 环，ctrl 环不动 | 钩子 |
| s10 | 10 unrouted-types | 8、9、15 配置并投放，随后一个类型 1 作标记：三个环里只有这一个事件 | 钩子 |
| s11 | 11 gate | 未配置时 `not-enabled`；只配 15 并投 10 个 → 环不动；配 1 投 1 个 → 环里只有它 | 钩子 |
| s12 | 12 sleep-ioctl | `0x40016d01` 5000 / 1000 → 0，NULL → EFAULT，之后功能正常 | 钩子 |
| s13 | 13 ring-wrap | 9 × 50 个：wr_cnt 450、下一个槽 50、最后 400 个逐字节 | 钩子 |
| s14 | 14 queue-lap | `sensor-burst 1 200` → 只到最后 72 个；`sensor-burst 1 128` → 一个都不到；再投 1 个 → 到 1 个 | 钩子 |
| s15 | 15 als-slow-reader | 13 × 64 全部按序到达（环 50 槽，核对最后 50 个）；`sensor-burst 13 200` → 72 个 | als、钩子 |
| s16 | 16 timer-stress | 2 s 内各类型序号严格递增、每个事件与其序号自洽；计数不进 stdout | `--timer` |
| s17 | 17 no-service | `open` 失败（原厂 EPERM，附带）；恢复后正常 | 钩子【假设】 |
| s18 | 18 open-fail | 结果码 −1 / −2 且无队列名 → `open` 失败；之后新会话正常 | 钩子 |
| s19 | 19 open-result-ignored | 记录 accepted / rejected；之后新会话正常 | 钩子 |
| s20 | 20 config-result-ignored | 记录 ioctl 返回 0 / 失败；之后功能正常 | 钩子 |
| s21 | 21 rpc-timeout | 不回 CONFIG → ioctl −1 EPERM，用时 9–20 s；不回 OPEN → `open` 失败，9–25 s；之后都能恢复 | 钩子 |
| s23 | 23 name-not-terminated | `open` 干净失败、之后正常 | `--traps` |
| s24 | 24 limits | 传感器节点未知 ioctl → EINVAL、坏指针 → EFAULT；als 第二次打开 → EBUSY、非 13 / 14 类型 → EINVAL、`0x40016d01` → EINVAL、NULL → EFAULT | 节点（als 部分在有 als 时） |
| s24m | 24（第 6 个 fd） | 5 个 fd 分布在三个节点上，第 6 个失败（原厂 EBUSY，附带） | `--multi-open` |
| s25 | 25 mmap-args | 0xf000 / 0x1000 / 偏移 0xe000 + 0x1000 / 可写共享 → 成功；0x10000、偏移越界、可写私有 → EINVAL；偏移映射内容与整环一致；als 0x3d000 成功、0x3e000 与可写私有 → EINVAL | 钩子（内容比较） |
| s26 | 26 link-cycle | 恒 SKIP（〔附带〕，未实现） | — |
| x01 | — | 关闭 / 重开 3 轮：每次新环、新会话（序号从 0） | 钩子 |
| x02 | §2.9 | 没人打开的节点的事件被丢弃；之后打开者只看到新事件 | 钩子 |
| s22 | 22 bad-esz | e_sz 登记成 152 → `open` 失败（原厂 EPROTO，附带）；之后正常。排在最后：故障若在模型里残留，只影响它自己 | 钩子 |

有意没做的：场景 24 里"第 6 个 fd"默认不跑（规格 §2.8 说明同节点多打开在原厂上有缺陷，差分场景限定每节点一个打开者）；对传感器节点配类型 > 15（原厂服务端越界，AP 侧行为未写明）；只读私有映射（规格措辞没有覆盖）。

**对模型钩子的假设**【假设】（`docs/b8-model.md` 出来后须对照，不符就改 `sensor-abi.c` 里对应的字符串）：
- 命令与回复文本照规格 §4.1 / §4.4：`sensor-emit <t1,t2,…> <轮数>` → `ok <总数>` / `not-enabled <类型>`；`sensor-burst <类型> <个数>` → `ok <个数>`；`sensor-state` 的回复不是 `unknown`（用来判断模型有没有传感器钩子）；`sensor-fault open-result -1|-2`、`open-result-only -1`、`config-result -1`、`drop-reply config|open`、`imu-esz 152`、`open-name-raw` → `ok`。
- 规格没有给"去掉服务名"的钩子名字。s17 用的是自拟的 `sensor-fault no-service 1` / `sensor-fault no-service 0`（持续开关，不是一次性：原厂会重试 5 次名字查询）。模型不认识时回复不是 `ok`，s17 自动 SKIP（SKIP 原因里带模型的回复文本）。
- 故障钩子若回复不是 `ok`，对应用例同样 SKIP，不算失败。

## 5. 构建与基线副本

```
export DOCKER_CONFIG=…; UT_LOG=$PWD/logs/b8-userspace-build.log userspace/build.sh
```
- `bin/copro-cli`、`lib/libpicocopro.so`、`payload/{abi,cli,scenario}` 仍是 `--patches` 选中的构建（默认基线），B8 不改它们；`bin/copro-cli-b8` 总是取 p1（全部补丁）构建。
- 基线副本 `userspace/pico-copro/` 没有动（`copy-pico-copro.sh --check`：19 个文件与 `SOURCE.txt` 一致【确认】）。
- **`--check` 语义调整**：来源 `WORK/pico-copro` 在本阶段开始前刚被别的会话继续开发（8 个文件已不同于副本），原来的 `--check` 因此失败，`run-all.sh` 的 `userspace` 步骤会跟着失败。副本是 P3 冻结基线，不能跟着来源变；现在 `--check` 只在"副本 ≠ `SOURCE.txt`"时失败，来源的变化只打印 `note:`；`--check-origin` 保留旧的严格行为。这是对一个既有检查的放宽，请集成者确认是否接受（另一个选择是重新拷贝并重建冻结 payload、重跑 a / b / c）。
- 观察到的既有情况（非本次改动造成）：当前基线构建出的 `copro-cli`、`test_host`、`libpicocopro.so`、`driver-native-static` 与冻结 payload 里的不再逐字节相同（大小相同、哈希不同）；冻结 payload 的 BUILDINFO 记的 `SOURCE.txt` 哈希是 `8c6c98e3…`，现在是 `7c695e06…`【确认】`out/p3/a/payload/BUILDINFO.userspace.txt` 对 `out/userspace/BUILDINFO.txt`。【推断】原因是冻结之后副本的头部注释行被有意删改，带 `-g` 的二进制随行号变化。`run-all.sh` 的这项比较只是信息行，不判失败。

## 6. payload 定义与运行办法

基础 payload：`out/userspace/payload/b8/`（`run.sh` = sensor-abi 的定义、`common.sh`、`bin/{sensor-abi,copro-cli-b8[,sensor-smoke]}`）。脚本里用的是 `/payload/bin/copro-cli-b8` 这个名字，所以 `run-b.sh` / `run-c.sh` 的 COMPOSE 逻辑再往 `bin/` 里拷基线 `copro-cli` 也不冲突。冻结快照里没有 `b8`，所以运行时要让运行器从构建输出取 payload。

给 `drivers/test/p3/run-b.sh` / `run-c.sh` 的运行名映射（由集成者添加，不进默认列表）：
```
sensor-abi)   PAYLOAD=$UP/b8 ;;
cli-imu)      PAYLOAD=$UP/b8; COMPOSE=cli-imu ;;
cli-timesync) PAYLOAD=$UP/b8; COMPOSE=cli-timesync ;;
```
然后（驱动与模型就绪后）：
```
drivers/test/p3/run-b.sh --payload-root out/userspace/payload sensor-abi
drivers/test/p3/run-b.sh --payload-root out/userspace/payload cli-imu
drivers/test/p3/run-b.sh --payload-root out/userspace/payload cli-timesync      # QEMU 另加 -cpu max,cntfrq=19200000
```
`run-c.sh` 同样三条。配置 a（`run-stock.sh` 的传感器模式开关名待其作者确定；模块表须追加 `copro_common`、`copro_sensor`、`copro_als`，时间同步另加 `time_sync`）：
```
stock/bringup/run-stock.sh --icount --payload out/userspace/payload/b8 --log b8-a-sensor-abi \
    --transcript logs/b8-a-sensor-abi.transcript --timeout 1800 [传感器模式开关]
# cli-imu / cli-timesync：先组装再跑
rm -rf out/userspace/work/b8-cli-imu && cp -a out/userspace/payload/b8 out/userspace/work/b8-cli-imu && \
    cp drivers/test/p3/payloads/cli-imu/run.sh out/userspace/work/b8-cli-imu/run.sh
stock/bringup/run-stock.sh --icount --payload out/userspace/work/b8-cli-imu --log b8-a-cli-imu [传感器模式开关]
# cli-timesync 同法，另加 --extra-qemu '-cpu max,cntfrq=19200000'
```

各运行名的输出与比较办法：

| 运行名 | 段 | 三配置比较 |
|---|---|---|
| `sensor-abi` | `UT SENSOR-TAP`（stdout）、`UT SENSOR-STDERR`、`UT SENSOR-ENV`、`UT SENSOR-RC` | `SENSOR-TAP` 逐字节；其余不比较。命令行：`psl.ut.sensor=--only,s02`、`=--strict-errno`、`=--traps`（只在自写栈上）、`=--multi-open`、`=--timer`（模型须 `sensor-run=timer`） |
| `cli-imu` | `UT CLI`、`UT CLI-STDERR` | `CLI` 逐字节（步进模式；8 条命令各是一次新会话，事件只是样本序号的函数）。末行 `cli-imu: N event line(s), M command(s) failed`，全部成功时 N = 20 + 8 + 15 + 6 + 4 + 4 + 4 + 4 = 65（没有 `copro_als` 时 61） |
| `cli-timesync` | `UT CLI`、`UT CLI-STDERR` | "relative" 部分用 `--norm`，逐字节可比（首个脉冲在原厂上不配对：`push 0 none`，替代驱动不复现 Q1 时这一行不同）；给了 `psl.ut.tsync_t0=<虚拟 ms>` 时另跑 "absolute" 部分（`tsync reset` + `tsync arm T0 1000 5`，原值逐字节可比；T0 须晚于三种配置各自跑到这里的时刻，否则模型回 `late`）。末行 `cli-timesync: N push(es) ok, M bad, K none`；通过条件：N ≥ 3、M = 0、copro-cli 退出 0 |

`cli-timesync` 用到的钩子（规格 §5.3，属设计提案，模型实现后须对照）【假设】：`tsync on|off`、`tsync reset`、`tsync pulse` → `ok <seq> <tick>`、`tsync arm <t0> <period> <count>` → `ok|late`、`tsync get <seq>` → `ok <seq> <tick> <vts> <mcu_off>`。脚本经 `sensor-abi --simctl` 发送。

## 7. 未验证与已知风险

> 集成注（b8-int，`docs/b8-integration.md`）：三个 payload 与 `sensor-abi` 全部用例已在 a / b / c 上执行并比较（§0 的"未跑"不再成立）。对照模型后的改动：s17 的钩子名改为 `sensor-fault ns-hide on|off`；`cli-timesync` 的绝对部分不再轮询 `tsync get`（改为一次 `tsync now` + 睡眠 + 一次 `tsync get`）；`cli-imu` / `sensor-abi` 在第一次会话前等 `psl.ut.settle_ms`（默认 1000，原厂的开机重配窗口，F-1）；运行名映射按 §6 接进 `run-b.sh` / `run-c.sh`，三配置的统一入口是 `scripts/b8-run.sh`。`copy-pico-copro.sh --check` 的放宽（§5）按现状接受：来源漂移只作 `note:`，见 `README.md` §11 的请求列表。

- 【未跑】全部用例与 payload 脚本没有在客体里执行过；`sensor-abi.c` 的合成数据生成器只对照规格文本写成，没有与模型输出互相核对过。第一次能跑时先在配置 a 上跑 `sensor-abi`，预期需要按模型的实际钩子文本做小修。
- 【假设】§4 末尾与 §6 末尾列出的钩子名字和回复文本。
- s14 / s15 依赖"钩子一次写完、客体期间不运行"（规格 §4.1）；s15 另依赖 ALS 线程把 64 个事件读完之前不被套圈（规格的反压约定）。
- s21 的时间窗（9–20 s / 9–25 s）按原厂的 10 s 超时取；替代驱动若用不同的超时，这是一条需要判定的差异。
- `cli-timesync` 的 relative 部分每个脉冲间隔约 1.3 s 客体时间、写入在脉冲后约 0.1 s；`copro-cli` 每个 tick 最多等 1 s，未配对的写入会让后面的 tick 晚写（仍在"最近 3 条"之内，不影响配对）。
