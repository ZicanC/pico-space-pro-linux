# B8 集成：传感器通路与时间同步在 a / b / c 上的矩阵、比较规则、发现（key: b8-int）

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

范围：阶段 B8 的集成侧记录。四份并行交付物——设备模型（`docs/b8-model.md`）、传感器驱动（`docs/b8-driver.md`）、时间同步驱动（`docs/b8-timesync-driver.md`）、用户态（`docs/b8-userspace.md`）——合到一起之后：补上各自列出的缺口，把 5 个 B8 运行名在三种配置上各跑两次，比较用户可见输出与设备级 transcript，接进 `run-all.sh`。
标记：【确认】= 有运行日志（路径在同一行）；【推断】= 判断。路径相对 `stageb-qemu/`。配置：a = 原厂内核 + 原厂模块（含 `copro_common` / `copro_sensor` / `copro_als` / `time_sync`），b = 主线 6.12.58-stageb + 洁净室驱动，c = 原厂内核 + 洁净室驱动。

---

## 0. 结论

| 项 | 结果 | 证据 |
|---|---|---|
| 5 个运行名 × a / b / c × 2 次 | 30/30 `verdict=PASS`、`payload_rc=0`；每个配置 5/5 两次逐字节相同（原始 transcript 与用户输出） | `logs/b8-final-run-{a,b,c}.log`、`logs/b8-final-{a,b,c}-determinism.log`、`out/b8/final/{a,b,c}/<运行名>/` |
| 用户可见输出（TAP / CLI 段）a-b、a-c、b-c | 15/15 逐字节相同 | `logs/b8-final-matrix.log`、`logs/b8-final-cmp-<对>-<运行名>.log` |
| 设备级 transcript（语义）a-b、a-c、b-c | 15/15 IDENTICAL；没有为 B8 新增任何允许清单项；N12 批处理容差一次都没用到 | 同上 |
| strict（信息） | b-c 4/5 PASS；a-b、a-c 只差 P3 已知的 D6（§5 E-1、E-2） | `logs/b8-final-cmp-<对>-<运行名>-strict.log` |
| B8 比较的变异自测 | 17/17 符合预期（15 个必须被查出，2 个按规则放过） | `logs/b8-final-mutations.log` |
| 比较工具自测（新增 8 对合成记录） | tools-selftest 129 项检查 / 61 例全过 | `logs/final-qtest-tools-selftest.log` |
| 时间同步驱动作者的完整测试（common + own + rebind）改用模型对端 | a 118/118；b、c 118/118 + 32/32；`common` 三配置逐字节相同、`own` b-c 相同 | `logs/b8-ts-peer-run-{a,b,c}.log`、`logs/b8-ts-peer-compare.log`、`out/b8/tsync-peer/` |
| 调试内核（b，可选步骤 `b8-debug`） | 5/5 PASS，内核问题扫描 0 行；传感器运行名与 `cli-imu` 的用户输出与 base 内核逐字节相同（§6） | `logs/b8-final-debug.log` |

各运行名的结果（三种配置相同）：`sensor-abi` 31 例里 27 例执行并通过、4 例 SKIP（s16 → 由 `sensor-timer` 覆盖；s23 会让原厂 panic；s24m 多打开者；s26 未实现）；`sensor-timer` 1/1；`cli-imu` 8 条命令 65 行事件、0 条失败；`cli-timesync` 10 条推送正确、0 条错误、1 条 `none`（加载后第一个脉冲不配对，规格 Q1，三配置相同）；`tsync-abi` 118/118。

---

## 1. 改动一览

| 文件 | 内容 |
|---|---|
| `scripts/b8-run.sh` | 新：B8 矩阵的一次运行（`CFG NAME [REP]`），三种配置用同一份 payload、内核命令行、设备属性 |
| `drivers/test/p3/run-b.sh`、`run-c.sh` | 新运行名 `cli-imu`、`cli-timesync`、`tsync-abi`、`sensor-timer`；`SENSOR=1` 与 `TSYNC=1` 同时成立时用 `modules-b8.list`；`run-c.sh` 加 `--device-props` |
| `drivers/build.sh` | `TSYNC=1` 构建后另写 `modules-b8.list` = `modules-sensor.list` + `psl_time_sync.ko`（三个目标各一份） |
| `drivers/test/p3/payloads/tsync-abi/run.sh` | 新：`tsync-abi --phase common` 的 UT 段形式 payload（`TSYNC-ENV`、`TSYNC-TAP`、`TSYNC-RC`） |
| `drivers/test/p3/payloads/cli-timesync/run.sh` | 绝对部分不再轮询 `tsync get`：先问一次 `tsync now`、睡到脉冲后 50 ms、再取一次（§4 F-3） |
| `drivers/test/p3/payloads/{cli-imu,sensor-abi}/run.sh` | 第一次会话前等 `psl.ut.settle_ms`（默认 1000 ms，§4 F-1）；`cli-imu` 另把 `copro-cli` 的输出先收进文件、在 simctl 行之后打印（§4 F-4） |
| `userspace/sensor-tests/sensor-abi.c` | s17 的钩子名改成模型实际提供的 `sensor-fault ns-hide on` / `off`（原来自拟的 `no-service 1` / `0` 模型不认，s17 一直 SKIP） |
| `userspace/tsync-tests/tsync-abi.c` | `--vclock peer` 时 `coproMcuOffset` 也按 `--mcu0 + k × --mcustep` 期望（场景文件逐脉冲 `tsync set mcu-off`） |
| `drivers/test/b8/run-tsync.sh` | `PEER=1`：场景加逐脉冲的 `tsync set mcu-off`、属性 `tsync-ipc-delay=0`；`TS_OUT` / `TS_LOGP` 换结果目录与日志前缀 |
| `qemu/test/tnorm.py` | 规则 N19（§3.2） |
| `difftest/payload-norm.py` | 规则 U6（§3.1） |
| `difftest/compare.sh` | 新增用户输出文件 `sensor-tap.txt`、`tsync-tap.txt`（只在运行目录里有时才列出，P3 运行名的报告不变） |
| `difftest/selftest-b8-mutations.py` | 新：B8 比较的变异自测（§3.4） |
| `qemu/test/tools-selftest/cases/{e17,e18,d20–d25}-*` | 新：8 对合成记录（§3.4） |
| `run-all.sh` | 步骤 `b8-build`、`b8-a`、`b8-b`、`b8-c`、`b8-compare`（默认）、`b8-debug`（可选）；`drivers` 步骤带 `TSYNC=1` 构建；总表加 B8 矩阵 |

**没有改设备模型**：时间同步对端已有的钩子（`tsync on` / `arm` / `set` / `now` / `get` / `pulse`）与属性（`tsync-ipc-delay`）够用，`qemu/MODEL_VERSION` 没动。驱动源码也没有改。

---

## 2. 矩阵怎么跑

```
scripts/b8-run.sh a|b|c|bd NAME [1|2]        # 一次运行 -> out/b8/final/<配置>/<NAME>/[rerun/]
./run-all.sh --only b8-build,b8-a,b8-b,b8-c,b8-compare
```

| 运行名 | payload | 内核命令行 / 设备属性（三配置相同） | 比较的用户输出 |
|---|---|---|---|
| `sensor-abi` | `out/userspace/payload/b8`（`sensor-abi`） | `psl.ut.sensor=--strict-errno` | `sensor-tap.txt`（TAP） |
| `sensor-timer` | 同上 | `psl.ut.sensor=--only,s16,--timer`；`sensor-run=timer` | `sensor-tap.txt` |
| `cli-imu` | b8 + `payloads/cli-imu/run.sh`（`copro-cli-b8 imu` / `sensor` 8 条命令） | — | `cli.txt` |
| `cli-timesync` | b8 + `payloads/cli-timesync/run.sh`（`copro-cli-b8 timesync`） | `psl.ut.tsync_t0=20000`（绝对部分：`tsync arm 20000 1000 5`，原值可比；相对部分：6 × `tsync pulse`，`--norm`） | `cli.txt` |
| `tsync-abi` | b8 + `bin/tsync-abi` + `payloads/tsync-abi/run.sh` | `psl.ut.tsync=--t0,30000,--period,1000,--cnt-period,52,--vclock,peer,--mcu0,100000,--mcustep,1`；`scenario=<tsync on / arm 30000 1000 24 / 每个脉冲前 400 ms 的 tsync set mcu-off>`、`tsync-ipc-delay=0` | `tsync-tap.txt`（TAP） |

- 模块表：传感器三个运行名 = 各配置的默认栈 + 传感器模块（a：`modules-a.list` + `copro_common`、`copro_sensor`、`copro_als`，17 个；b、c：`modules-sensor.list`，11 个）；时间同步两个运行名再加时间同步模块（a 18 个，b、c `modules-b8.list` 12 个）并以 `-cpu max,cntfrq=19200000` 运行。传感器运行名不加载 `time_sync`：原厂模块在 icount 下让配置 a 的墙钟慢一个量级（`stock/bringup/README.md`）。
- 确定性配方与 P3 相同（`--icount`、`-smp 1`）。运行目录是 `difftest/compare.sh` 的布局；全部在 `out/b8/` 下，不写 `out/p3`。
- `run-all.sh` 的 `b8-a` / `b8-b` / `b8-c`：5 个运行名 × 2 次（同时最多 4 个 QEMU），判定 = 10 次 `verdict=PASS` 且 `payload_rc=0`，且每个运行名两次的原始 transcript 与用户输出逐字节相同。实测耗时（一键复现，2026-12-11 17:31Z）：a 130 s、b 23 s、c 27 s、比较 24 s【确认】`logs/final-run-all.log`；集成阶段第一次单独跑这五步（与别的运行并行）是 233 / 26 / 60 / 25 s【确认】`logs/b8-int-run-b8.log`。

---

## 3. 比较规则

### 3.1 用户态：U6（`difftest/payload-norm.py`）

B8 的 payload 没有 `driver.out`，`compare.sh` 的 "stdout" 取串口里的整个 payload 段。其中三个段只含配置身份与时间，按 U1 / U3 的同一理由移出比较、并入环境信息（只列出、不计数）：

| 段 | 内容 | 为什么不比 |
|---|---|---|
| `UT SENSOR-ENV`、`UT TSYNC-ENV` | 栈的模块名（`copro_*` 对 `psl_copro_*`）、设备节点、客体 uptime | 配置身份（U1） |
| `UT SENSOR-STDERR` | `sensor-abi` 的计时备注（`prerequisites after N ms`、`s17: open failed after N ms`）与〔附带〕errno 备注 | 时间（U3）；测试作者的约定是 stdout 才是比较面 |

仍然逐字节比较的：`SENSOR-TAP`、`TSYNC-TAP`、`CLI`、`CLI-STDERR`、`*-RC` 段，payload 自己的结果行，`payload_rc`。另把 TAP 段单独提取成 `sensor-tap.txt` / `tsync-tap.txt` 再比一遍（矩阵的 "USER OUTPUT" 列）。

### 3.2 设备级：新记录怎么处理（`qemu/test/tnorm.py`）

| 记录（`docs/b8-model.md` §2.4、§3.3） | 语义比较里的处理 |
|---|---|
| `S rpmsg.v0x412 sns op=open\|config\|close …`、`X … sns-bad-request` | **不加规则，原样比较**（含 `client=`、`chl=`、`res=`、`fault=`）；请求 / 回复帧照 N5 / N14 |
| `S lq sns-emit type= n= q= slot=`（步进模式，每个事件一行） | 原样比较。`lq` 是重试流（N13 折叠连续相同的记录），但每行的 `n=` / `slot=` 不同，不会被折叠 |
| `S lq lq op=create … ext=1 [reuse=1\|rewrite=1]` | 原样比较 |
| `B lq sns-emit … src=timer`、`B lq sns-timer op=` | B 类，N7 丢弃：定时模式下事件数随内核时序变；事件本身由 `sensor-abi` s16 在客体里逐个核对 |
| `S tsync tsync op=on\|off\|reset\|arm …` | 原样比较 |
| `S tsync pulse seq= tick= vts= mcu_off= src=arm` | 原样比较（绝对时间表：与内核无关） |
| `S tsync pulse … src=hook` | **N19**：`tick`、`vts` → `T`；`seq`、`mcu_off`、`src` 照比 |
| `S lipc.0x30530705 ipc-rx … w=[id, seq, vts 低, vts 高, mcu…]` | 该 `seq` 最近一次的脉冲是 `src=hook` 时 **N19**：两个 vts 字 → `T`；否则原样 |
| `S hook hook-done cmd=tsync … reply=` | **N19**：命令是 `pulse`（回复 `ok <seq> <tick>`）或 `now`（`ok <cnt>`），或对 `src=hook` 的脉冲做 `get` / `last` 时，回复里的时间量 → `T`、去掉 `len=`；随后 sim_ctl 的回复帧（负载与该回复逐字节相同的那一条 v2a rpmsg）的正文 → `{…}`、`len=T` |
| `X tsync tsync-nosend` | X 类，按集合比较（本矩阵没有出现） |

**N19 的理由**：`tsync pulse` 锁存"命令到达模型的那一刻"，这一刻取决于内核的启动与调度时序（规格 §5.4）。被遮住的只有时间量本身；它们的正确性由 `copro-cli timesync --norm` 在客体里逐条核对（`box_qts − vts == copro_offset`、`vts == vclock(box_qts)`、`mcu_offset` 滞后一拍）。绝对时间表（`src=arm`）的脉冲、全部序号、`coproMcuOffset`、消息条数与应答条数（`ipc.d4c5 ipc-ack`、MSI 16 的计数）不受影响。strict 模式同样适用。

### 3.3 没有新增的东西

`qemu/test/tdiff-allow.txt` 仍是 P3 的 4 项，B8 一项都没加；a-b、a-c 用到的就是这 4 项（原厂 iATU 清除循环落在邮箱存储寄存器上、D6 的寄存器模式 AP 实例命令及其应答、域 4 上线时的伪应答——都是启动阶段的事，与传感器 / 时间同步无关），b-c 一项都不用。N12 批处理容差在 15 对里没有一次生效（全部计数精确相同）【确认】`logs/b8-final-cmp-*.log`。

### 3.4 自测

- `qemu/test/tools-selftest/cases/`（进 `qemu/test/run-all.sh`）：`e17-tsync-relative-pulse`（相对脉冲换一个时刻：相同）、`e18-sensor-timer-background`（定时模式事件数不同：相同）、`d20-tsync-relative-mcu`（相对脉冲的 `mcu_off` 不同：查出）、`d21-tsync-arm-vts`（绝对脉冲 vts 差 1：查出）、`d22-tsync-missing-message`、`d23-sensor-config-dropped`、`d24-sensor-config-rate`、`d25-sensor-emit-dropped`（都查出）。每对正反各比一次。
- `difftest/selftest-b8-mutations.py`（`b8-compare` 步骤里运行）：取 `out/b8/final/b/<运行名>` 的副本，注入一处改动，与 a 比较。

| 变异 | 运行名 | 结果 |
|---|---|---|
| B01 少一次 CONFIG 交换 / B02 CONFIG 的采样率改掉 / B03 CONFIG 请求帧末字节改掉 / B04 少一次 CLOSE / B06 少一个步进事件 | sensor-abi | 查出（`rpmsg.v0x412` / `lq` 流） |
| B05 多一次 OPEN（= F-1 的重复会话） | cli-imu | 查出 |
| B07 TAP 里一例变 `not ok` / B08 `copro-cli imu` 一行的样本序号改掉 | sensor-abi / cli-imu | 查出（用户输出） |
| B09 少一行定时模式的背景记录 | sensor-timer | **放过**（N7，按设计） |
| B10 少一条 (4,5) 消息 / B11 一条消息没有应答 / B12 绝对脉冲 vts 差 1 ns / B17 TAP 里一个 `mcu_offset` 改掉 | tsync-abi | 查出 |
| B13 相对脉冲的 `mcu_off` 改掉 / B15 推送的偏移差 1 ns / B16 一个相对脉冲没有推送 | cli-timesync | 查出 |
| B14 相对脉冲晚 0.6 ms 锁存（只改 tick） | cli-timesync | **放过**（N19，按设计） |

---

## 4. 集成中的发现

### F-1 原厂 `copro_sensor`：开机后第一个"上线"事件 100 ms 内若已有配置过的客户端，会建第二个会话、第一个泄漏

- 现象【确认】`out/b8/race/a-cli-imu/`（不带等待的 `cli-imu`，配置 a；比较 `logs/b8-int-race-cmp-a-b-cli-imu.log`）：`copro-cli` 的第一条命令 `imu 20 1000` 打开节点并配置类型 1、2（服务端 client 1）；约 90 ms 后原厂内核线程又发了一次名字查询 + OPEN（client 2）+ 类型 2 的 CONFIG；命令结束时只关掉 client 2。client 1 及其启用的类型留在服务端直到断链（关机时模型记 `sns op=link-drop clients=0x1`）。之后每条命令看到的样本序号接着上一条走（模型的规则是队列客户端数 0 → 1 才从 0 重计），于是 `cli.txt` 与 b、c 差 36 行、transcript 差 202 处。`sensor-timer` 同样（`out/b8/race/a-sensor-timer/`）。
- 原因【确认，原厂内核日志 `out/b8/race/a-cli-imu/serial.log`】：`copro_sensor` 在 2.95 s 加载并登记事件；rpmsg 通道在 3.71 s 才上线，此时它收到开机后的**第一个**上线事件并排定 "reconfig (+100 ms)"；payload 在 3.72 s 打开节点并配置；3.81 s 重配工作运行，看到"有客户端、有配置"就重新 OPEN，而没有先关掉已经存在的会话。规格 §1.6 把重配写成"只在链路重建场景里看得到"——开机时序下同样看得到，条件是第一次带配置的打开落在第一个上线事件之后 100 ms 之内。
- 洁净室驱动【确认 + 推断】：同样的时序（b：模块 1.62 s 加载，通道 2.31 s 上线，随即打开）下只有一个会话（`out/b8/race/{b,c}-cli-imu/`）。代码上 `psl_sns_hub_link_up()` 在已有活动会话时直接返回（`psl_sns_session_active()`）。这是与原厂的一处**刻意不同**：不复现泄漏。
- 处置：`cli-imu` 与 `sensor-abi` 的 payload 在第一次会话前等 `psl.ut.settle_ms`（默认 1000 ms），矩阵比较的是稳态；`psl.ut.settle_ms=0` 可复现。等待之后三配置 15/15 相同。`sensor-abi` 的默认用例顺序（s01 是不带配置的 open / close）本来就躲开了这个窗口，所以驱动作者当时的 a-b 比较没有碰到。
- 对真机的含义【推断】：原厂系统里传感器守护进程如果在协处理器上线后 100 ms 内完成第一次配置，Vivian 侧会多一个永远不关的客户端（其类型保持启用）。是否真的发生取决于启动时序，仿真回答不了。

### F-2 配对窗口与"脉冲到消息"的延迟

`tsync-abi` 的 k10（写入"脉冲 − 14 ms"的 tick，期望配对）在对端默认的 `tsync-ipc-delay=2000`（2 ms）下不配对：到达时刻 = 脉冲 + 2 ms，与 box 样本相距 16 ms，超出 ±15 ms。三种配置的结果相同：117 ok + `not ok 86 - k10: no push`，三份 TAP 逐字节相同【确认】`B8_TS_IPC_DELAY=2000` 的运行 `out/b8/delay2ms/{a,b,c}/tsync-abi/tsync-tap.txt`、`logs/b8-int-delay2ms-{a,b,c}-tsync-abi.log`。也就是说原厂与洁净室驱动都按**到达时刻**算窗口，这不是驱动差异，而是测试对"消息在脉冲时刻发出"的假定；矩阵里 `tsync-abi` 用 `tsync-ipc-delay=0`，`cli-timesync` 用默认的 2 ms。真机上这个延迟未知（§7）。

### F-3 `tsync get` 轮询会进 transcript

`cli-timesync` 绝对部分原来每 100 ms 轮询一次 `tsync get <k>` 直到脉冲出现；轮询次数随内核的启动时刻变，a 与 b / c 的 `hook`、`rpmsg.v0x410`、`rpmsg.v0x0` 流相差上千条记录（用户输出相同）。改成确定次数的命令序列（每个脉冲一次 `tsync now` + 一次 `tsync get`）后三配置相同；`tsync now` 的回复由 N19 遮住。原先的窗口（约 10 s）也不够等到 T0 = 20 s 的第一个脉冲。

### F-4 其他

- `cli-imu` 的输出顺序：`copro-cli`（后台）与脚本的 `$ simctl … -> ok N` 行原来同时写同一个段，谁先谁后取决于时序。a、b、c 的 base 内核上碰巧一致，调试内核上顺序反了（事件行先于 simctl 行；内容相同）【确认】第一次 `b8-debug` 运行。payload 改为先收集再按固定顺序打印；`cli-timesync` 本来就是这样做的。
- s17（去掉服务名）现在在三配置上都执行：`open()` 失败 `EPERM`（`--strict-errno` 下精确相符），恢复后正常；原厂的 5 次名字查询共约 39 ms【确认】`out/b8/final/a/sensor-abi/sensor-stderr.txt`。
- `--strict-errno`（规格标为〔附带〕的 errno）在原厂上全部相符——规格 §3.1 的 errno 表与原厂行为一致【确认】`out/b8/final/a/sensor-abi/sensor-tap.txt`。
- 原厂 `time_sync.ko` 对模型对端：`tsync-abi` common 118/118，`cli-timesync` 的 Q1（首个脉冲不配对）、Q2（`mcu_offset` 滞后一拍、首次为 0）与洁净室驱动逐字节相同【确认】`out/b8/final/{a,b,c}/cli-timesync/cli.txt`。

---

## 5. 被解释的差异（全部）

| # | 差异 | 出现在 | 处置 | 依据 |
|---|---|---|---|---|
| E-1 | `regs.mbx` 8 个 `cN.DSET`、MSI 22 / (4,2) ipc-ack / (4,0) 伪应答各多 1 | a-b、a-c，全部 5 个运行名（a 侧） | P3 允许清单原有的 4 项（R-1…R-4） | `README.md` §4.2；与 B8 的模块无关 |
| E-2 | strict：AP 实例命令的 `mode=` 与跨流位置 | a-b、a-c | N8（语义不比，strict 只作信息） | D6，`README.md` §4.2 R-5 |
| E-3 | strict：场景文件在虚拟时间 1000 ms 执行的 `tsync on` / `tsync arm` 落在启动序列的不同位置 | b-c `tsync-abi`（b 启动比 c 快：b 上落在第一次链路周期之前，c 上之后） | strict 只作信息；语义（按流）相同 | 场景时间是绝对虚拟时间，启动进度随内核不同（N8 不比跨流顺序） |
| E-4 | `SENSOR-ENV` / `TSYNC-ENV` / `SENSOR-STDERR` 段 | 全部对 | U6，信息 | §3.1 |
| E-5 | 相对脉冲的 `tick` / `vts`、`tsync now` 的读数 | `cli-timesync` 全部对 | N19 | §3.2 |
| E-6 | F-1 的重复会话 | 只在 `psl.ut.settle_ms=0` 时，a 对 b / c | 矩阵等过窗口；不带等待的运行留作证据 | §4 F-1 |

矩阵里不存在"用允许清单压下去的失败用例"：15 对的用户输出相同，SKIP 的 4 例 `sensor-abi` 用例在三配置上是同样的 4 例。

---

## 6. 调试内核（可选步骤 `b8-debug`）

`./run-all.sh --only b8-debug`：5 个运行名在主线 debug 内核（KASAN / KFENCE / lockdep / kmemleak / DMA-API / UBSAN）上各跑一次（`scripts/b8-run.sh bd …`，时间同步的 T0 推后：`tsync-abi` 90 s、`cli-timesync` 60 s）。判定：`verdict=PASS`、`payload_rc=0`、`run-b.sh` 的内核问题扫描 0 行；传感器运行名与 `cli-imu` 的用户输出另与 base 内核的结果逐字节比较（信息）。

结果【确认】`logs/b8-final-debug.log`、`logs/b8-final-bd-<运行名>-debug.log`（2026-12-11，519 s）：5/5 PASS；内核问题行 0（没有 KASAN / KFENCE / lockdep / UBSAN / DMA-API 报告）；`sensor-abi` 27 例通过 + 4 SKIP、`sensor-timer` 1/1，TAP 与 base 相同；`cli-imu` 65 行、CLI 段与 base 相同；`cli-timesync` 10 条推送正确、1 条 `none`；`tsync-abi` 118/118。这些 payload 不触发 kmemleak 扫描（串口里出现 kmemleak 报告才会被扫到）；kmemleak 的证据在驱动作者的 `sensor-cycle-debug` 与 `run-tsync.sh bd`。第一次运行（集成阶段，payload 修改前）除 `cli-imu` 的行序外结果相同（§4 F-4）。

---

## 7. 没有做 / 没有验证

- **链路周期与模块重载不在三配置矩阵里**：`sensor-cycle`（驱动作者）、`tsync-abi` 的 `own` / `rebind` 阶段只在 b、c 上跑（原厂模块不能卸载、多打开者行为有缺陷）。
- F-1 的窗口只观察了"第一个上线事件"这一种触发；洁净室驱动在该窗口里的行为靠代码与一次运行判断，没有专门的测试用例。
- `sensor-abi` 的 s23（无结尾队列名）、s24m（第 6 个 fd）、s26（链路周期）不在矩阵里（前两个在 b、c 上由驱动作者用 `--traps,--multi-open` 跑过，`docs/b8-driver.md` §0）。
- 定时模式只跑了 s16（2 s，类型 1–3 @ 1000 Hz）；ALS 270 Hz（规格 U9）、定时模式下的套圈没有跑。
- 时间同步：S3（漂移，对端固定 20 ppm，没有扫别的值）、S12（位姿端到端）、S16（断链期间的脉冲）、Q4、Q6 没有覆盖；`tsync-ipc-delay` 只用了 0 与 2 ms 两个值。
- a-b / a-c 只在确定性配方（icount、`-smp 1`）下比较；`-smp 2`、非 icount 没有跑。
- 真机未知量（仿真里是模型的选择）：同步脉冲的来源与周期、脉冲到 (4,5) 消息的延迟、`coproMcuOffset` 的含义与变化规律、Vivian 时钟的漂移；头显 IMU 等各传感器类型的单位、量程、坐标轴与事件字段的真实取值；真实采样率下的队列压力；Vivian 侧服务对 CONFIG 参数的校验。

---

## 8. 洁净室声明（集成）

集成作者读过：`docs/` 下的 B8 文档（两份规格与四份实现侧记录）、`README.md`、本目录的脚本 / 测试程序 / 驱动源码（`drivers/psl_copro_sensor/` 的链路事件处理，用于判断 F-1）、运行日志与 transcript（含配置 a 里原厂模块作为黑盒运行时打印的内核日志）。没有读 `WORK/re/**`、`WORK/pico-copro`，没有打开或反汇编任何原厂二进制。本阶段没有改驱动与设备模型的源码。

---

## 停工说明（2026-12-11 20:45Z）

按方向调整（链路优先：本地只保留设备模型 + 配置 a），B8 的自写驱动与 a / b / c 对照测试在此停工，不再扩展。**本文记录的结果都已跑过**：B8 的 5 个运行名 × a / b / c 的矩阵最后一次执行是 2026-12-11 19:42–19:47Z（`logs/b8-final-*`、`out/run-all/status/b8-*`，全部 PASS）；20:41Z 那次只跑比较步骤的复核在 `b8-compare` 开始时被有意停掉，没有产生新结论，半写文件已删除。模型侧的传感器服务与时间同步对端留在本地（链路要用），自写驱动 `psl_copro_sensor` / `psl_copro_als` / `psl_time_sync` 及其测试属于"以后"。§本文其余各节的"没做 / 没验证"不变。
