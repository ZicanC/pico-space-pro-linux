# B8 设备模型：传感器服务与时间同步对端（实现侧记录）

范围：阶段 B8 在 `vivian-ep` 里新增的两个模块——`vivian-svc-sensor`（`sensor_vivian_svr`，规格 `docs/b8-sensor-spec.md`）与 `vivian-tsync`（时间同步对端，规格 `docs/b8-timesync-spec.md`）——的行为、属性、钩子、新增 transcript 记录；配置 a（原厂内核 + 原厂 `copro_common` / `copro_sensor` / `copro_als`）的首次实验结果，以及与规格的对照。本文由实现侧写，只依据两份规格、本目录源码与运行日志。
标记：【确认】= 有运行日志（路径在同一行）；【选择】= 模型自己的设计选择；【未做】= 没有实验。路径相对 `stageb-qemu/`。

---

## 1. 改动一览

| 文件 | 内容 |
|---|---|
| `qemu/overlay/hw/misc/vivian/vivian-svc-sensor.{c,h}` | 新：LiteRPC 服务 `sensor_vivian_svr`、队列登记、合成事件、钩子 `sensor-*` |
| `qemu/overlay/hw/misc/vivian/vivian-tsync.{c,h}` | 新：时间同步对端、合成 V 时钟、钩子 `tsync` |
| `vivian-lq.{c,h}` | 新增 `vivian_lq_create_at()`（缓冲区在指定 V 地址的 COPRO 队列，日志带 `ext=1`）、`vivian_lq_put()`（写入调用者构造好的元素，不记日志）；位姿生产者在 `tsync` 打开时改用同一个 V 时钟（关闭时公式不变） |
| `vivian-literpc.{c,h}` | 新增 `vivian_literpc_ns_del()`（供 `sensor-fault ns-hide`） |
| `vivian-ep.{c,h}`、`vivian-types.h`、`meson.build` | 模块指针、realize / reset / exit / finalize 调用、9 个新属性、类型前置声明 |
| `qemu/test/qtest-vivian-sensor.py`、`qtest-vivian-tsync.py` | 新 qtest（接入 `qemu/test/run-all.sh`） |
| `qemu/test/svc-unit/test-sensor.c`（+ `mock-env.c`、`svcu.h`、`run.sh`、`test-services.c` 的接线） | 传感器服务的主机单测（ASan + UBSan） |
| `qemu/test/qtest-skel.py` | `EXPECTED_HOOKS` 加入 5 个新命令词 |
| `stock/bringup/run-stock.sh` | 可选项 `--sensor[=noals]`（默认行为不变） |
| `stock/bringup/b8-sensor-demo.sh`、`stock/bringup/payload-sensor/run.sh` | 配置 a 的传感器演示 |
| `userspace/sensor-tests/sensor-smoke.c`、`build-smoke.sh` | 客体里的静态测试程序（产物在 `out/b8/sensor-smoke/`） |
| `qemu/MODEL_VERSION` | 重新冻结（§7） |

**被动性**：没有传感器客户端、没有 `tsync on` 时，两个模块不记任何 transcript 行、不启动定时器、不访问 V 内存，也不改变任何已有事件的内容。能观察到的差别只有三处：V 侧名字表多了 `sensor_vivian_svr`（→ 0x412；此前查这个名字得 0xffffffff）；V 地址 0x412 有了端点；`help` 钩子的回复多了 5 个词（`sensor-burst sensor-emit sensor-fault sensor-state tsync`，于是 `hook-done cmd=help` 行的 `len=` 变大——只有 qtest 用 `help`，P3 矩阵的 payload 不用）。验证见 §6。

---

## 2. 传感器服务（`vivian-svc-sensor`）

### 2.1 行为（规格 §2 的落实）

- 服务名 `sensor_vivian_svr`，V 地址由属性 `svc-addr-sensor`（默认 0x412）决定；与追踪服务同样经 `vivian_literpc_server_add()` 登记端点和名字。
- 公共头 16 字节 `{0x1234abcd, total_len, 0x00100004, 命令号 / 结果码}`。命令 1 OPEN（请求 ≥ 0x60，回复 0x40）、2 CONFIG（≥ 0x38，回复 0x18）、3 CLOSE（≥ 0x20，回复 0x18）。回复 +0x10 起先清零。回复长度严格 0x40 / 0x18 / 0x18。
- magic 或 +0x08 不对、不足 16 字节、或已知命令短于其固定长度：回 0x18 字节、结果 −1，并记 `X … sns-bad-request`【选择，规格 §2.5】。未知命令号：0x18 字节、结果 −1。
- 客户端：32 个槽；`client_id = 1 + 槽号`（取最小空闲）；`chl_id = 1`（普通通道）/ `2`（is_flick）。没有空槽 → 结果 −1；队列登记失败 → −2；两种失败的回复都是 0x40 字节、队列名全 0、id 为 0。
- OPEN 只看 `is_flick`（请求 +0x5d）决定通道种类；`elem_cnt`、`is_ap`、`inst_name`、`lq_name`、`e_sz`、`is_ddr` 只记录不解释。
- 队列在**发出 OPEN 回复之前**登记：
  - `imu_raw_q`：COPRO 表，`e_sz 0xc0`、`e_cnt 128`、缓冲区 = 传感器集线器 SRAM `V:0x2040_0000`（`vivian_lq_create_at`：先清缓冲区、写 `wr_idx = 3`，再写表项、名字最后）。再次 OPEN 复用（`reuse=1`，不清缓冲区、不动 `wr_idx`）。
  - `flick_data_q`：`e_sz 0x1380`、`e_cnt 128`。默认在 COPRO 表、缓冲区取自队列区（区域 19，与 createDataChannel 同一个分配器）；属性 `sensor-flick=ap` 时建在 AP 实例里（`vivian_lq_ap_queue`，没有 AP 实例 → OPEN 结果 −2）。
- CONFIG 按 `client_id` 找客户端（`chl_id` 只记录）。`type = 0xffffffff` 且 `rate = 0`：清掉该客户端的全部采样率。`type > 15`（含 `0xffffffff` 且 `rate ≠ 0`）→ −1。未知 `client_id` → −1。
- "启用"= 至少一个客户端对该类型持有非 0 采样率；数据用的采样率 = 最近一次非 0 的 CONFIG 值；参数字 p0–p3 = 该类型最近一次 CONFIG 的值（不论哪个客户端）。
- CLOSE 释放槽、停掉该客户端启用的类型；队列与表项保留。未知 `client_id` → −1。
- 链路 down：清空全部客户端与启用状态（有客户端时记一行 `op=link-drop`）；COPRO 队列保留；`sensor-flick=ap` 时 `flick_data_q` 随 AP 实例消失。QEMU 复位：全部清空（队列表由 `vivian-lq` 的复位清掉），故障注入与 `ns-hide` 复原。

### 2.2 合成数据（规格 §4.2 / §4.3）

- 每个类型一个样本序号 `n` 与时间戳 `ts`；该类型所属队列的客户端数 0 → 1、链路 down、复位时 `n = 0`、`ts = 1 000 000 000 000`；每产生一个事件 `ts += floor(1 024 000 000 000 / rate)`。
- 各类型字段按规格 §4.3 的表逐项实现；类型 0、4、5 只有公共头【选择】。类型 13 / 14 进 `flick_data_q`，其余进 `imu_raw_q`（槽 192 字节 = 152 字节事件 + 40 字节 0）。
- 一条钩子命令的全部事件先构造、再一次性写入（每个队列一次 `wr_idx` 更新），客体在此期间不运行。
- **步进模式（默认，`sensor-run=step`）**：只有钩子产生事件。
- **定时模式（`sensor-run=timer`）**：`QEMU_CLOCK_VIRTUAL` 定时器按各类型的周期 `max(P, 100 µs)` 产生事件（时间戳仍按 `P` 累加）；链路不在 up、没有启用的类型时停表；落后时不补发。`-icount` 下可复现。事件记为背景类（B）。定时模式下钩子仍可用。

### 2.3 钩子（sim_ctl / 场景文件 / QMP 共用）

| 命令 | 回复 |
|---|---|
| `sensor-emit <t>[,<t>…] <轮数>` | `ok <事件数>`；`not-enabled <t>`（列表中第一个未启用的类型）；`no-queue`（对应队列尚未由 OPEN 登记，或表项被 AP 清掉）；`too-many`（某个队列本次 > 64 个）；`unknown`（参数错）；`error`（写入失败） |
| `sensor-burst <t> <个数>` | 同上，个数上限 1024 |
| `sensor-fault <名字> [值]` | `ok` / `unknown` |
| `sensor-state` | 文本：`run=step|timer clients=<n> imu_q=<0|1> flick_q=<0|1>`，随后每个客户端一行 `client <id> chl=<1|2>`、每个启用或已产生过事件的类型一行 `type <t> en=<0|1> rate=0x… n=<十进制> ts=<十进制>` |

故障（除注明外一次性，被下一条匹配的请求用掉；**默认全部关闭**）：

| 名字 | 效果 |
|---|---|
| `open-result <v>` | OPEN 失败：结果 v、无队列名、不分配客户端 |
| `open-result-only <v>` | OPEN 成功但结果码为 v（队列名与 id 照常） |
| `open-client-id <v>` | OPEN 成功，回复里的 client_id 改为 v（槽照常分配） |
| `open-name-raw` | OPEN 回复的队列名 32 字节内没有 NUL（**原厂 copro_sensor 会 panic**，规格 R1；只用于自写驱动） |
| `imu-esz <n>` | 这次 OPEN 把 `imu_raw_q` 的表项 `e_sz` 登记成 n（1…0xc0）；下一次 OPEN 恢复 0xc0（表项重写，`rewrite=1`） |
| `config-result <v>` | CONFIG 不生效，结果 v |
| `drop-reply open\|config\|close` | 该请求被忽略（不处理、不回复） |
| `ns-hide on\|off` | **持续**：从 V 侧名字表去掉 / 恢复 `sensor_vivian_svr`（端点仍在） |
| `clear` | 清掉全部未用掉的一次性故障 |

### 2.4 新增 transcript 记录

RPC 行在服务端流 `rpmsg.v0x<svc 地址>` 上（与 `trk` 同样的惯例），数据行在 `lq` 流上。数值十六进制，结果码十进制。规格建议的 `E` 类按本项目惯例写成 `S`。

```
S rpmsg.v0x412 sns op=open len= elem_cnt= is_ap= inst=<转义> lq=<转义> e_sz= is_ddr= is_flick= chl= client= q=<队列名|-> res=<d> [fault=<名字>]
S rpmsg.v0x412 sns op=config len= chl= type= client= rate= p=[0x..,0x..,0x..,0x..] res=<d> [fault=<名字>]
S rpmsg.v0x412 sns op=close len= chl= is_flick= client= res=<d>
S rpmsg.v0x412 sns op=<open|config|close> len= fault=drop-reply
S rpmsg.v0x412 sns op=unhandled cmd= len= res=-1
S rpmsg.v0x412 sns op=link-drop clients=
X rpmsg.v0x412 sns-bad-request len= magic= w8= cmd= why=header|short
S lq sns-emit type= n= q=<队列名> slot=                 步进模式，每个事件一行（可比较）
B lq sns-emit type= n= q=<队列名> slot= src=timer       定时模式，只记 n < 4 与每第 1000 个
B lq sns-timer op=start|stop
S lq lq op=create name= idx= e_sz= e_cnt= addr= [wr=0x3] [reuse=1|rewrite=1] ext=1    vivian_lq_create_at
```

`slot` 是该事件写入的队列槽号（写入前的 `wr_idx` 起算）。名字查询与 RPC 的原始帧照旧出现在 `ns` / `rpmsg` 行里。比较工具（`tnorm.py`）未改：新行按普通事件行处理；`client` / `chl` / `slot` 由模型决定，同一场景下三种配置应相同。

---

## 3. 时间同步对端（`vivian-tsync`）

### 3.1 行为（规格 §2、§5.1–5.3）

- 默认关闭（属性 `tsync=off`）。关闭时：不发任何消息、不记任何行；钩子 `tsync now` / `get` / `last` / `set` / `ipc` 仍可用，`tsync pulse` / `arm` 回 `off`。
- 脉冲在虚拟时间 T 锁存：`tick = floor(T / P)`、`Q = floor(tick × 625 / 12)`、`vts = V0 + Q + sign(ppm) × floor(Q × |ppm| / 10^6)`，连同当时的 `mcu_off` 与序号记入 16 项历史，序号加 1。
- `T + tsync-ipc-delay` 时经 `vivian_ipc_send()` 在 (4,5) 发 6 个字 `{0x30530705, seq, vts 低, vts 高, mcu_off 低, mcu_off 高}`（寄存器模式、MSI 16；AP 写 SEND = 2 之前下一条排队，沿用 `device-spec.md` §5.4）。链路不在 up 或 `tsync ipc off` 时不发，记 `X tsync tsync-nosend`。
- `P` = 属性 `tsync-cnt-period`（ns）；0（默认）= 第一次用到时读第一个 CPU 的 QOM 属性 `cntfrq`，取 `floor(10^9 / cntfrq)`（与 QEMU 通用定时器同一取整）。`-cpu max,cntfrq=19200000` 下为 52。注意 qtest 加速器下 `-cpu max` 的 `cntfrq` 是 62 500 000（P = 16）【确认】`logs/b8-qtest-tsync.log`，所以 qtest 显式给 `tsync-cnt-period=52`。
- 序号跨链路周期保持；QEMU 复位与 `tsync reset` 清零。`tsync off` 取消尚未发生的 `arm` 时间表与尚未发出的消息。
- `tsync` 打开时，位姿生产者的 V 时间戳改为 `vclock(T)`（规格 §5.2 的建议）；关闭时仍是 `T + vclock-offset`。

与规格 §5.3 提案的两处出入【选择】：
1. `tsync pulse [delay_us]` **立即**锁存"将来时刻 `T = now + delay`"的脉冲（序号在命令执行时分配），这样回复 `ok <seq> <tick>` 能带上该脉冲的 tick；消息仍在 `T + ipc-delay` 发出。`tsync arm` 的脉冲则在各自的 `T_k` 由定时器锁存。两种来源混用时序号按锁存顺序而不是按 T 排。
2. `tsync arm` 在对端关闭时回 `off`；`t0 ≤ now` 回 `late`；参数不合法回 `unknown`。同一时刻只有一张时间表，新的 `arm` 替换旧的。

### 3.2 钩子 `tsync`（参数与回复里的数值一律十进制）

| 命令 | 回复 |
|---|---|
| `tsync on` / `tsync off` | `ok` |
| `tsync arm <t0_ms> <period_ms> <count>` | `ok` / `late` / `off` / `unknown` |
| `tsync pulse [delay_us]`（默认 1000，上限 60 s） | `ok <seq> <tick>` / `off` |
| `tsync get <seq>`、`tsync last` | `ok <seq> <tick> <vts> <mcu_off>` / `none` |
| `tsync now` | `ok <cnt(now)>` |
| `tsync set v0\|ppm\|mcu-off\|ipc-delay <值>` | `ok` / `unknown`（ppm 限 ±10^6，ipc-delay 单位 µs、上限 10 s；对之后的脉冲生效） |
| `tsync ipc on\|off` | `ok` |
| `tsync reset` | `ok` |

AP 侧"脉冲捕获"的替身：测试程序从 `tsync pulse` 的回复（或 `tsync get` / `tsync last`）取 `tick`，再 `write(/dev/copro_ts)`。

### 3.3 新增 transcript 记录（新流 `tsync`，数值十六进制）

```
S tsync pulse seq= tick= vts= mcu_off= src=hook|arm
S tsync tsync op=on|off|reset
S tsync tsync op=arm t0=<ns> period=<ns> count=
X tsync tsync-nosend seq= why=link|ipc-off|err<errno>
```

消息本身照旧表现为 `S lipc.0x30530705 ipc-rx d=4 c=5 mode=reg w=[…]` 与 `D pci msi v=0x10`。相对触发（`tsync pulse`）下 `tick` / `vts` 取决于命令到达模型的时刻，跨内核会不同（规格 §5.4）；比较工具对这些键的规范化规则尚未添加【未做】。

---

## 4. 属性

| 属性 | 默认 | 含义 |
|---|---|---|
| `svc-addr-sensor` | 0x412 | `sensor_vivian_svr` 的 V 地址 |
| `sensor-run` | `step` | `step` / `timer`（§2.2）；其他值 realize 失败 |
| `sensor-flick` | `copro` | `flick_data_q` 建在 COPRO 表（`copro`）还是 AP 实例（`ap`） |
| `tsync` | off | 复位时对端是否打开 |
| `tsync-v0` | 5 000 000 000 | V0（ns，有符号） |
| `tsync-ppm` | 20 | 漂移（±10^6 以内） |
| `tsync-mcu-off` | 100 000 | `coproMcuOffset`（ns，有符号） |
| `tsync-ipc-delay` | 2000 | 脉冲到消息的延迟（µs） |
| `tsync-cnt-period` | 0 | 计数器周期（ns）；0 = 按第一个 CPU 的 `cntfrq` |

---

## 5. 配置 a 的首次实验（原厂传感器模块）

### 5.1 怎么跑

```
stock/bringup/b8-sensor-demo.sh                      # 日志 logs/b8-sensor-demo-a.log，transcript out/bringup/b8-sensor-demo-a/
stock/bringup/b8-sensor-demo.sh --noals              # 不加载 copro_als
stock/bringup/b8-sensor-demo.sh --log NAME --device-props sensor-flick=ap
stock/bringup/run-stock.sh --icount --sensor …       # 只要模块：默认 13 个之后追加 copro_common、copro_sensor、copro_als
```

`run-stock.sh` 不带 `--sensor` 时模块表、命令行、日志与原来相同。演示用确定性配方（`--icount`、`-smp 1`），payload = `sensor-smoke --wait 60 --probe-unaligned`；判定 PASS 需要 `sensor-smoke: N checks, 0 failed` 与 `psl-init: done`。

### 5.2 结果【确认】`logs/b8-sensor-demo-a.log`（复跑 `logs/b8-sensor-demo-a-r2.log`，对比 `logs/b8-sensor-demo-determinism.log`）

- 16/16 模块加载（13 + 3），无新桩、未改 DT；`copro_sensor`（驱动版本 1.4.0）与 `copro_als` probe 成功；`/dev/copro_sensor`、`copro_ctrl`、`copro_tracker`、`copro_als` 在加载后即出现（misc 10:271–274）。
- `sensor-smoke` 41/41：不配置的 open / close；类型 1、2 的 60 个事件经环形缓冲区逐字节等于公式；三个节点同时打开只有一次 OPEN，类型 1 / 6 / 7 分别进 sensor / ctrl / tracker 环；`/dev/copro_als` 的环参数、类型 13 / 14 的 10 个 4992 字节事件逐字节相同；关闭后服务端没有残留客户端。无 oops / WARN / panic，正常关机。
- 线上顺序与规格 §2.5 一致：`名字查询 → OPEN → {CONFIG}* → CONFIG(0xffffffff, 0) → CLOSE`；每次建会话都重新查名字；`copro_als` 的 OPEN 带 `is_ap=1 is_ddr=1 is_flick=1 e_sz=0x1380`，CONFIG 参数 `p=[q0, again|atime<<16, astep, 0]`（类型 13）与 `p=[fgain|ftime<<16, 0, 0, 0]`（类型 14）。

### 5.3 规格列出的首次实验风险

| 规格项 | 观察到的行为 |
|---|---|
| R1 OPEN 回复队列名的 NUL | 模型默认回复带 NUL 填充，原厂两个驱动都正常打开。无 NUL 的回复只能由 `sensor-fault open-name-raw` 产生，没有对原厂内核试（规格说会 panic）【未做】 |
| R2 / U10 映射是设备内存 | 原厂 mmap 成功（`remap_pfn_range success`）。对映射做**非对齐** 32 位读：子进程被 SIGBUS（信号 7）杀死——QEMU TCG 确实报对齐异常。只用对齐的 64 位读时全部数据正确。测试程序必须遵守 R2 |
| R3 / U11 `-smp 1` 下 ALS 线程的 CPU 掩码 | 驱动日志 `cpu_affinity is empty, bind to CPU3-7 by default`、`CPU affinity:`（空）；线程 `als_sensor_thread` 照常创建并运行，`Cpus_allowed_list=0`，SCHED_FIFO（policy 1，rt 优先级 52）；数据正常到达。回退成立 |
| R4 传感器线程 | `copro_sensor:data_thread`：`Cpus_allowed_list=0`、SCHED_FIFO 52；icount 下运行未见异常 |
| R5 没有服务时 open 的耗时 | 【未做】（`sensor-fault ns-hide on` 可做） |
| R6 "1 秒无数据"日志 | 本次场景每步间隔远小于 1 s，没有出现该日志；也没有 `lost frame`、`Unkown EVENT Type` |
| U13 三个模块加载并跑通一次会话 | 通过（§5.2） |

其他观察：
- 首次 `open()`（含名字查询、OPEN、开队列）约 5 ms 客体时间；`/dev/copro_als` 约 2 ms。
- 传感器环头 +0x30 是低于 4 GiB 的 DMA 地址，+0x00 / +0x08 / +0x38 是内核指针（规格 §2.8 标为附带）。
- 原厂 `lq_close` 关内核队列时不写 COPRO 表（transcript 里没有 `A lq W lqtbl…`，也没有 `op=destroy`）；之后的 OPEN 走 `reuse=1`。
- `sensor-flick=ap`（`flick_data_q` 在 AP 实例里）在原厂栈上的结果见 `logs/b8-sensor-demo-a-flickap.log`（§6 的表）。

### 5.4 与规格不符之处

在已经跑过的范围内（§5.2、§5.3），**没有发现规格与原厂行为不符的地方**。没有覆盖、因而没有结论的部分：规格 §4.4 的 `gate`、`queue-lap`、`ring-wrap`、`als-slow-reader`、全部错误路径（17–25）、`link-cycle`、定时模式在原厂栈上的表现、U9（ALS 270 Hz）。

---

## 6. 测试与回归

| 测试 | 结果 | 日志 |
|---|---|---|
| svc-unit（含 `test-sensor.c`：被动性、三条命令、32 个槽、11 个 imu 类型与 13 / 14 的逐字节公式、采样率变化、限额、套圈、两种 flick 放法、全部故障、链路 / 复位、定时模式、确定性） | 见日志末行 | `logs/b8-svcunit.log`、`logs/final-qtest-svcunit.log` |
| `qtest-vivian-sensor.py`（经 BAR4 / iATU 读表与 SRAM；RPC、数据、故障、链路周期、定时模式、坏属性、两次运行逐字节相同） | 见日志末行 | `logs/b8-qtest-sensor.log`、`logs/final-qtest-sensor.log` |
| `qtest-vivian-tsync.py`（默认关闭、时钟公式、pulse / arm / get / last / set / ipc / reset、(4,5) 寄存器模式 + MSI 16、未应答时排队、链路 down、属性、两次运行逐字节相同） | 见日志末行 | `logs/b8-qtest-tsync.log`、`logs/final-qtest-tsync.log` |
| 全部 qtest + svc-unit + tools-selftest、P0 | 见汇总 | `logs/final-qtest-summary.log`、`logs/final-p0-stock.log`、`logs/b8-run-all.log` |
| run-a `scenario-static`、`cli` 与冻结结果比较 | 见日志 | `logs/b8-ref-a-reproduction.log` |
| 配置 a 传感器演示 ×2（确定性） | 见日志 | `logs/b8-sensor-demo-a.log`、`-r2.log`、`logs/b8-sensor-demo-determinism.log` |

已有 qtest 的改动只有 `qtest-skel.py` 的 `EXPECTED_HOOKS`（`help` 的词表检查）。

---

## 7. 模型版本

> B10 注（2026-12-11）：位姿生产者又加了两个属性 `pose-confidence`（UINT8，默认 3）与 `pose-basis`（`raw` 默认 / `app`），都给"保持现状"的默认值，模型因此重新冻结为 `build_id=b10-…`；行为、证据与给 devtools 的用法见 `docs/b10-devtools-qemu.md` §2，规格见 `docs/device-spec.md` §13.5。本节下文记的是 B8 当时的冻结。

`qemu/MODEL_VERSION` 由 `MODEL_BUILD_TAG=b8 qemu/test/p3/model-version.sh --write` 重写：overlay 38 个文件；哈希见该文件（`overlay_tree_sha256`、`qemu_binary_sha256`）。上一版（P3 冻结）：overlay `ea10d38f…`、二进制 `dbf349d4…`。`out/p3/a/*/qemu.txt` 与 `model.txt` 记的仍是旧二进制——P3 的运行目录没有重跑（只做了 §6 的对比后恢复原状）。

---

## 8. 未做 / 遗留

> 集成注（b8-int，`docs/b8-integration.md`）：下面第 1、2 条已由集成阶段补上——比较规则 U6 / N19（§3）、原厂 `time_sync.ko` 对模型对端的联跑（`tsync-abi` 118/118、`cli-timesync`，三配置相同）；第 3 条里 R5（去掉服务名）现在由 `sensor-abi` s17 用 `sensor-fault ns-hide` 在三配置上覆盖。另：§5.4 "没有发现规格与原厂行为不符"之外，集成阶段在原厂栈上观察到一处规格没有写到的行为（开机后第一个上线事件触发的重配与已有会话并存，`docs/b8-integration.md` §4 F-1）。

- 比较工具（`tnorm.py` / `tdiff.py` / 允许清单）没有为 `sns` / `sns-emit` / `tsync` 行加专门规则；`tsync pulse` 相对模式的 `tick` / `vts` 规范化（规格 §5.4）未加。
- 时间同步对端没有在配置 a 上与原厂 `time_sync.ko` 联跑（模块的可选加载由另一位作者接入 `stock/bringup`）；目前只有 qtest 证据。
- 规格 §4.4 的大部分场景（见 §5.4）与 R1 / R5 尚无原厂实测。
- `run-stock.sh --sensor` 只扩展默认模块表，不与 `--modules` 合用。
