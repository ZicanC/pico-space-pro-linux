# M4 回放：在模型里回放模拟器的录制（模型侧）

状态：2026-12-12，**模型侧实现完成并已验证，客体端到端未验证**。`qemu/test/qtest-vivian-replay.py` **82 项检查 0 失败**；全套 23/23 PASS（2801 项）；冻结为 `m4repl-2026-12-12T14:18:38Z`（overlay 50 → **55** 文件）。客体里用 `psl-sim compare` 逐条比两个后端**还没做**（见第 4 节）。

> **现状（2026-12-15）：** 客体端到端已经做了。2026-12-12，同一段录制在 copro-sim 和本模型上 8 条流逐条相同（`drv_imu` 4390 条也相同），模型上重复回放也是 8/8，见 `simulator/docs/qemu-vivian.md`。M4 已在模拟环境通过。2026-12-14 起用原生 QEMU：`tools/workspace.py psl simtest --backend vivian-qemu`，不再用下面 5.1 的 Docker 镜像和卷。下面第 4、5 节是当时的记录。

规则不是这里定的：照 `simulator/docs/backend-replay.md`（模拟器会话的文档）。另一个照它做的后端是 copro-sim（`monado/pico-swan/sim/sim.c` 的 "recording replay"）。本文只写**模型这一侧怎么做的、和 copro-sim 差在哪、哪些还没有**。

**这不是原厂接口。** 播放用的模拟时钟命令借原厂那 16 字节 RPC 头发给 `brpc_tracking_svr`，算法 id 是原厂服务不用的 `0x7f505301`；没有加载录制时模型按**未知 id** 回答（`opRes = -22`，和它回答别的未知 id 一样），真机怎么回答是真机的事。这里没有任何关于真机的证据。

## 1. 开关和入口

| 东西 | 内容 |
|---|---|
| 属性 `sim-replay=<宿主路径>` | 一个 `replay.bin`，realize 时读。**默认空 = 关**，不给就和以前完全一样 |
| 钩子 `replay status` | 加载了没有、推进方式、帧数、当前帧、每条流写到第几条、元素数、步数、OUTPUT 数、当前温度/降频/瞳距/睡眠 |
| 钩子 `replay step [n]` | 模型这边等价于一次 `PSL_SIM_CMD_STEP`，让 qtest 不经过 AP 侧也能驱动回放 |
| 钩子 `replay counts` | 包里每条流的记录条数 |
| RPC 算法 id `0x7f505301` | INFO / STEP / OUTPUT，结构照 `psl_simclock.h` |

加载了录制就**停掉模型自己的固定轨迹**（第 6 节第 4 条）：`pose` 生产者不再写元素。

**算术不在这里。** 真值到队列的换算用模拟器会话的 `psl_replay.h`（`qemu/overlay/hw/misc/vivian/vendor/` 下的只读副本，见 `vendor/SOURCE.txt`），它关掉了浮点乘加融合，正是为了两个后端产出相同的字节。`scripts/replay-vendor.sh check` 比对副本和原件，不一致就失败（进 qtest 套件），免得哪天悄悄分叉。

## 2. 为了承载回放，模型加了什么

这三条**只在加载了录制时生效**，不给录制时队列几何和行为一字不变：

1. **队列宽度**。模型的 `createDataChannel` 解码不认识请求里的元素大小字段（从来没有逆向出来），所以除 `SlamDataQueue`（0x190）以外一律给 0x100。回放的元素装不下：`ConDataQueue` 要 0x300、`HandDataQueue` 要 0x1348、`EyeDataQueue` 要 0x480。加载录制时按这张**实验性**的表建（来源是驱动对格式的读法，和 copro-sim 一致），没有录制就还是 0x100。
2. **按算法 id 分别记 START**。以前模型只有一个全局 `started`；第 3 节要求每条流只在**它自己的服务** START 之后才写，所以现在按算法 id 的低四位分别记（头 0x200002、手柄 0x200003、手势 0x200004、眼动 0x200007），手势还要 DOFAE（手势算法上的命令 0x9002 开、0x9003 关）。
3. **`SimCtrlInput`**。手柄按键走的是模拟器自己的队列，copro-sim 在手柄服务 START 时建它，模型照做——但只在加载了录制时，免得凭空多出一个队列。

## 3. 和 copro-sim 的差别（第 6 节第 5 条要求写明）

| 项 | copro-sim | 模型 | 后果 |
|---|---|---|---|
| **IMU 传输** | `/dev/copro_sensor` 环，400 个 152 字节槽，头里 +0x14 写计数、+0x18 写指针 | COPRO 队列 `imu_raw_q`，128 个 **0xc0** 字节元素，缓冲在传感器 hub SRAM（V:0x2040_0000） | 环的几何和槽距不同。**槽内字段偏移完全一样**（+0x08 类型、+0x10 Vivian 时间戳、+0x18 三个单精度、+0x24 温度、+0x30 本类型序号），所以驱动记下来的 `drv_imu` 内容应当一致——这一点要在客体里实测，现在还没有 |
| **事件序号** | 从 **0** 起 | 合成事件从 **1** 起（`n+1`）；**回放路径按 copro-sim 从 0 起** | 回放时一致。两种都没有证据支持，如果约定要统一成别的，模型这边改一行 |
| **元素首字** | 不写 | +0x00 写 1（模型合成事件一直这样） | 回放路径保留了这个字，因为模型的 AP 侧测试依赖它。**待确认**：如果 `drv_imu` 因此有差，就去掉 |
| **按实时推进的时钟** | 宿主 `CLOCK_MONOTONIC` | QEMU 的**虚拟时钟** | 模型里只有虚拟时钟是和客体共享的那个；宿主时钟在模拟器里没有意义。所以按实时推进的包在两个后端上不可能逐条相同，这是推进方式本身决定的（模拟器文档也说这种包每次启动只能放一遍） |
| **手势的"同一时刻的头部记录"** | 取时间 ≤ 手势记录时间的**最新一条** head | 同 | 接口文档第 2 节写的是"同一模拟时间的头部记录"；严格读起来在两条流不对齐时无法实现。**建议接口文档写明是"不晚于"**（已报给协调会话） |

## 3.5 qtest 覆盖了什么

`qemu/test/qtest-vivian-replay.py`（82 项，进了 `run-all.sh` 的 `replay` 一行）。期望值不取自模型：包格式由 `userspace/tools/replay-pack.py` 独立写出（它自己的 selftest 23 项 0 失败），`psl_sim_info` / `psl_sim_step` 的字节在测试里按 `psl_simclock.h` 手搭后逐字节比。

| 节 | 查了什么 |
|---|---|
| 1 | 不给 `sim-replay` 时一切如旧：`ConDataQueue` 还是 0x100、算法 id 答 `opRes = -22`、`replay step` 答状态 2（没有录制） |
| 2 | 装载、每条流的记录条数、装载本身不写任何元素（要 AP 先推进）、证据行里有包的 inputs 摘要 |
| 3 | INFO / STEP / OUTPUT：24 字节头 + 结构**逐字节**；推进到尾答状态 1 并停在最后一帧 |
| 4–5 | 头部元素逐字段：RAW 轴位置 (y,−x,z)、四元数 w x y z 且向量部分也换轴、`pose2` 是上一条、速度/加速度换轴、`status40`/置信度、丢跟踪时置信度清零而位置照写 |
| 6 | 手柄：两个结果 (+0x20/+0x190)、`SimCtrlInput` 的按键位图/扳机/握力/摇杆/电量、未跟踪时整个结果为零且置上断连位 |
| 7 | 手势：**要 START 又要 DOFAE**、两只手的 type 0/1、flags 1 对 3（捏合 > 0.9）、手腕姿态相对头部、捏合强度、置信度 |
| 8 | 眼动：方向写成驱动读的 +z 朝前、copro-sim 也写的那几个固定字段 |
| 9 | IMU：每条记录两个事件（加速度后陀螺）、**时刻之前的每一条都要发**而不只是最新一条、温度字段、按类型的序号从 0 起 |
| 10 | scenario：温度进事件、降频**在带事件的那一帧就生效**并跳过刷新、瞳距出现在 STEP 回复里（63500 µm）、睡眠/唤醒记日志、五种码都处理 |
| 11 | 反向 9 条：不是包 / 文件不存在在 realize 时被拒、空属性是默认不是错误、队列太窄时 `X … why=narrow-queue` 且**一个截断的元素都不写**、未知命令只回头部、`replay step 0` 和 `replay nonsense` 答 `err arg` |

`qemu/test/svc-unit/` 里没有录制，三个回放符号在 `mock-env.c` 里有 stub（答"没装载"），所以单元测试查的仍然是默认几何。

## 4. 还没有做的 / 没验证的

- **客体端到端的比较还没做**：验收办法是同一个 `replay.bin` 在客体里跑同一个 `psl-room-app`，再用 `psl-sim compare` 比两个后端的运行目录。房间应用在客体里怎么装、怎么起要等 `simulator/docs/devtools-handoff.md`。现在只有模型侧的 qtest（队列里的字节对不对），**没有**"两边逐条相同"的证据。（已过时，见文首现状。）
- **`drv_imu` 是否一致没有实测**（见上表三项）。（已过时，见文首现状。）
- **按实时推进的包**只做到：INFO 照实回答、第一个 STEP 作为开始、之后按虚拟时钟每帧间隔发布一次。和 copro-sim 逐条相同做不到（上表最后一行）。
- 真机的队列元素格式、轴向、单位**全无证据**：这里照的是驱动的读法和 copro-sim，都是静态分析的结论。
- `EppDataQueue`（copro-sim 在眼动服务里也写它）回放时**没有写**：录制里没有对应的流。
- 震动（OUTPUT 种类 1）只记日志，模型不做任何事。

## 5. 给模拟器测试的对接清单：怎样起一台"后端是 Vivian 模型"的虚拟设备

写给模拟器（M4）会话。目的：让同一个 `psl-room-app` 在**以这个模型为后端**的客体里跑一遍，然后用 `psl-sim compare` 和 copro-sim 的运行目录逐条比。下面的东西照做就行，不用再问我。

> 下面第 5.1–5.5 是**我这边实跑过的**（见 5.6 的结果）；5.7 往后是房间应用那一段，我**没有**跑过，因为客体里还没有 Monado 和房间应用。

### 5.1 QEMU：用哪个二进制

（2026-12-14 起不用下表的两种，`psl simtest --backend vivian-qemu` 用原生构建的 `out/macos/qemu-system-aarch64`，见文首现状。下表是当时的做法。）

两种都行，二者的 `vivian-ep` 是同一份代码：

| | 用什么 | 怎么起 |
|---|---|---|
| **devtools 镜像**（推荐给你们） | `psl-emu-vivian-qemu:1` | 里面是 `/opt/vivian-qemu/bin/qemu-system-aarch64`，配了 slirp/virtfs/vnc，就是 devtools 虚拟设备用的那一个 |
| 本模块的 volume | docker volume `psl-stageb-qemu` 的 `/qemu-build/install/bin/qemu-system-aarch64` | 我的测试脚本用的这个；没有 slirp/virtfs |

当前冻结的身份在 `qemu/MODEL_VERSION`（`build_id`、overlay 和二进制的 sha256）。镜像里也有同样的标记，`docker/compare-emu-qemu.sh` 可以把两个镜像的属性表和行为对比出来。

### 5.2 内核和模块树：`out/export/emu-hmd/`

用 **`emu-hmd`** 变体，不要用 `emu`：MR 的两个链路模式（7104×3840、8320×2176）只在 `emu-hmd` 的补丁里。

```
out/export/emu-hmd/Image                                  # 内核（6.12.58-stageb-emu-hmd）
out/export/emu-hmd/kernelrelease                          # 版本串，modprobe -S 要用
out/export/emu-hmd/lib/modules/<rel>/{extra,kernel}/*.ko  # 模块
out/export/emu-hmd/modules.list                           # 默认 9 个，按依赖顺序
out/export/emu-hmd/modules-b8.list                        # 默认 9 个 + 传感器三个
```

`scripts/b11-hmd-build.sh all` 生成（一次只接一个子命令）。

**加载顺序**（`modules-b8.list` 的顺序，依赖在前，回放要用这一份，因为 IMU 流要 `psl_copro_sensor`）：

```
rpmsg_ns  psl_virtio_rpmsg_bus  psl_vivian_pci  psl_vivian_mbox  psl_liteipc
psl_vivian_virtio  psl_literpc  psl_litequeue  psl_vivian_testctl
psl_copro_sensor  psl_copro_als  psl_time_sync
```

`modprobe -d out/export/emu-hmd -S <rel> <名字>`，或按上面的顺序逐个 `insmod`。

**另外两件容易踩的事**（M4 实跑时踩到了，这里补上）：

1. **`virtio_blk` 在 `emu-hmd` 里是模块**（`CONFIG_VIRTIO_BLK=m`，`lib/modules/<rel>/kernel/virtio_blk.ko`），不在内核里。用 virtio-blk 根文件系统启动的话要自己先加载它；上面那张列表只管协处理器这一摞，不含它。
2. **模块加载完要等 `/dev/literpc_ctrl0` 出现，再去连服务**。这个节点不是 `insmod` 返回时就有的：它在 rpmsg 通道起来之后异步创建（我这次的客体日志 `logs/m4-replay.log`：`psl_literpc.ko` 在内核时间 3.773 s 加载完，`literpc_ctrl0 ready` 在 4.428 s，差 **0.66 s**；这取决于链路握商的快慢，别写死 sleep）。早于它去连服务会拿到 **-2（ENOENT）**。等法：客体里用 `psl-waitfor /dev/literpc_ctrl0 10`（我的 initramfs 自带这个助手），或自己轮询这个路径。

### 5.3 `vivian-ep` 的属性

```
-device vivian-ep,sim-replay=<容器里 replay.bin 的路径>
```

| 属性 | 给什么 |
|---|---|
| `sim-replay=` | `replay.bin` 的路径。**realize 时读一次**，整个 pack 读进内存，之后不再碰那个文件。路径读不了或不是 pack 时 QEMU 直接起不来并说明原因（不是静默忽略） |
| 其它 | 回放不需要别的属性。要同时看 MR 画面再加 `frame-eyes=on frame-alpha=split frame-mr-camera=dir:<相机目录>`（§6 的那一套） |

**宿主上的录制怎样让容器里的 QEMU 读到**：模型用的是**它自己进程**看到的路径，所以录制必须挂进跑 QEMU 的那个容器。我的脚本是把 pack 放在 `out/m4/guest/` 下，容器里 `/stageb` 就是 stageB，于是属性写 `sim-replay=/stageb/out/m4/guest/replay.bin`。你们用 devtools 虚拟设备的话，给容器加一个只读挂载（`-v <宿主录制目录>:/rec:ro`）再写 `sim-replay=/rec/replay.bin` 就行。**一个 QEMU 进程只放它启动时加载的那一段**，换录制要重启 QEMU——和 copro-sim 换录制要重启一样。

### 5.4 客体里驱动的数据源

和 copro-sim 那条路不同：这里有真的 PCIe 设备和真的字符设备，所以 Monado 的 pico_swan 驱动走 **`PICO_SWAN_SOURCE=device`**，不要 `sim`、不要 `LD_PRELOAD` 的垫片、不要 `COPRO_SIM_DIR`。devtools 的 `vivian-qemu.env` 里现成的三行就是这个意思（`PICO_SWAN_SOURCE=device`、`XRT_COMPOSITOR_NULL=1`、`XRT_NO_STDIN=1`）；`PICO_SWAN_BASIS` 保持默认的 `app`（模型取的是 `pose-basis=app`），不需要 `PICO_SWAN_ENABLE=1`。

**帧时钟**：`PICO_SWAN_SIM_CLOCK=frame` 这条路在我这边**没有验证过**。驱动的帧时钟套接字要向后端发 `step`；后端是这个模型时，`step` 要走到模型的模拟时钟上（算法 id `0x7f505301`、`CMD_STEP`，§1）。如果 pico_swan 的 `device` 源还没有这条路径，就是**要补的一处**：驱动需要在 `PICO_SWAN_SOURCE=device` 时也能把 `step` 发成一次 LiteRPC 控制命令。我这边能证明这条命令在客体里走得通——`copro-cli sim-step` 就是这么做的（见 5.6），所以要补的只是驱动里的接线，不是协议。（2026-12-15 注：模拟器会话实测 `step` 这条不用补，真正补的是 `device` 源在设了 `PICO_SWAN_SIM_CLOCK` 时也打开 `SimCtrlInput`，见 `simulator/docs/qemu-vivian.md`。）

### 5.5 一次完整的客体回放（我的脚本，可以照抄）

```bash
scripts/m4-run-replay.sh --frames 6          # 默认用 replay-pack.py demo 现生成一段
scripts/m4-run-replay.sh --pack /路径/replay.bin --frames 20
```

（脚本里也体现了上面第 2 条：payload 先等 `/dev/literpc_ctrl0` 再调 `copro-cli`。）

它做的事：生成或接收 pack → 从 `out/export/emu-hmd/` 组模块列表（`modules-b8.list`）→ 把 `out/userspace/bin/copro-cli` 放进 payload → 起 QEMU（`sim-replay=` 指向容器里的 pack）→ 客体里 `copro-cli sim-info` 看装载情况、一个 `copro-cli pose N` 作为读者占住 START、另一个进程 `copro-cli sim-step 1` 逐帧推进 → 把读出来的位姿打进串口日志。

`copro-cli` 这两条子命令是为这件事加的（`userspace/pico-copro`）：

| 命令 | 做什么 |
|---|---|
| `copro-cli sim-info` | `CMD_INFO`：装载了什么（推进方式、帧间隔、帧数、时长、当前帧、`inputs_sha256`） |
| `copro-cli sim-step [n]` | `CMD_STEP`：推进 n 帧，打印状态、本帧瞳距、帧号、模拟时间、元素的 Vivian 时间戳 |

没装录制时两条都会说 `not answered (op_res=-22)`——模型对未知算法 id 就是这么答的。

### 5.6 我实跑出来的结果（2026-12-12，`logs/m4-replay.log`）

`scripts/m4-run-replay.sh --frames 6`：**verdict=PASS**，38 秒，`psl-init: done: modules ok=12 failed=0 payload_rc=0`，内核 panic 0 行。也就是说：**十二个模块在带 `sim-replay=` 的模型上照常加载，AP 在客体里通过真正的驱动栈读到了录制里的数据。**

客体里的实际输出（录制由 `replay-pack.py write frames=6` 生成，所以每个值都是构造出来的已知量——头部第 i 条记录的位置就是 `[0.01·i, 1.6, -0.02·i]`）：

```
m4-info: status=0 (ok) advance=frame interval=13888889 ns frames=6 duration=83333334 ns frame=0 sim_time=0 ns
m4-info: inputs_sha256=b94884eaf0c44456d517fb1ff51683bf94097646a765547cd62f163df01fd8c3
m4-step1: status=0 (ok) ipd_um=0 frame=1 sim_time=0 ns vivian_ts=1000000000
m4-step6: status=0 (ok) ipd_um=0 frame=6 sim_time=69444445 ns vivian_ts=1069444445
m4-pose: ts=1000000000 pos=( 0.0000  1.6000 -0.0000) q(xyzw)=(0 0 0 1) conf=1 st=1 err=0 reloc=0
m4-pose: ts=1013888889 pos=( 0.0100  1.6000 -0.0200) ...
m4-pose: ts=1069444445 pos=( 0.0500  1.6000 -0.1000) ...
m4: pose lines: 6
```

对得上的地方，逐条说：

| 查的东西 | 结果 |
|---|---|
| 模块加载 | 12 个全部 ok，0 失败（`modules-b8.list`，带 `sim-replay=` 的设备上） |
| 装载的录制 | 推进方式、帧间隔、帧数、时长都是 pack 里的；`inputs_sha256` 是 pack 头里那一份 |
| 模拟时钟 | AP 发 `CMD_STEP` 六次，帧号 1→6、模拟时间 0→69444445（正好每帧 13888889），每帧的元素时间戳 = 1e9 + 模拟时间 |
| **AP 读到的位姿** | 六条，时间戳**精确等于** 1e9+i·13888889；位置**精确等于**录制里的 `[0.01·i, 1.6, -0.02·i]`，也就是说"录制 → 模型的 RAW 轴 → 驱动 → 库的 app 轴 → `copro-cli`"整条链把房间坐标**原样还回来了** |
| 置信度/状态 | `conf=1 st=1`（录制里 `tracked` 为真） |

**这证明了什么、没证明什么**：证明了模拟时钟这条命令在客体里走得通（所以 5.4 要补的只是 pico_swan 里的接线）、队列元素经真驱动读出来数值正确、模块加载不受影响。**没有**证明两个后端逐条相同——那要房间应用和 `psl-sim compare`（第 4 节、5.7）。IMU 这一路**这次没查**：`copro-cli pose` 只读 SlamDataQueue；下一步该查的就是 `copro-cli imu` 读出来的事件和录制的 imu 流对不对（5.8 的那一行）。

### 5.7 房间应用那一段：还缺什么

- 客体里要有 Monado（`monado-pico` 包）、OpenXR runtime 和 `psl-room-app`。按 `simulator/docs/devtools-handoff.md` 的 1.1 装，但**后端不是 copro-sim**，所以 1.2 的 copro-sim 改动和 2.2 的 `COPRO_SIM_REPLAY` 环境变量这边都不需要；录制交给 QEMU 的 `sim-replay=`（5.3）。
- `PICO_SWAN_SIM_CLOCK=frame` 在 `device` 源下是否可用，见 5.4 —— 这是目前**唯一挡住端到端比较的接口缺口**。（已过时，见文首现状。）
- 比较本身：两边各跑一次同一个 `replay.bin`，`psl-sim seal <运行目录> <录制> --backend vivian-qemu`（后端名字你们定），再 `psl-sim compare <copro-sim 的运行> <模型的运行>`。

### 5.8 哪几条流不可能逐条相同（先说清楚，免得比较时当成 bug）

| 流 | 能不能逐条相同 | 为什么 |
|---|---|---|
| 头、视图、手柄、按键、手势 | **可以，已实测** | M4 的房间应用跑下来这几条逐条相同（`simulator/docs/qemu-vivian.md`）。换算全用你们的 `psl_replay.h`（关了浮点乘加融合），队列元素字段逐一对过（§3.5） |
| 眼动 | **2026-12-12 之前根本走不通**，现在应该可以，但**没实测** | 驱动查的是服务名 `brpc_eye_tracking_svr`，模型以前只注册了 `brpc_tracking_svr`，于是驱动拿到 -11、整个运行放弃眼动，注视流 0 帧有效。现在这个名字注册在**地址 0x407**（属性 `svc-addr-eye-tracking`），是同一个跟踪服务的第二个名字，createDataChannel / START 照旧。**名字和地址都是假设**：来自 AP 侧驱动和 copro-sim 垫片（`monado/pico-swan`），不是 Vivian 侧的证据。队列内容没变，元素应当和以前一样对得上——请 M4 复跑确认 |
| `imu` | **内容和顺序相同（M4 已实测），但"第几帧读到"不可能保证** | 内容部分成立：模型写 COPRO 队列 `imu_raw_q`（0xc0 字节元素 ×128），copro-sim 写 `/dev/copro_sensor`（152 字节槽 ×400），**槽内偏移完全相同**，M4 实测内容和顺序一致。时序部分**不成立**，原因见下面两段，是结构性的：不要把"晚 0 或 1 帧"当成模型的 bug，也不要期望它稳定 |
| `scenario` | 温度/降频/瞳距**可以**；睡眠/唤醒只记日志 | 模型没有睡眠状态机 |
| 按实时推进的录制（`--advance realtime`） | **不可能** | 模型用的是 QEMU 虚拟时钟，不是宿主 `CLOCK_MONOTONIC`；推进方式本身决定两边时间轴不同。客体里请只用按帧推进 |
| 显示帧号 ↔ 应用帧号 | 不一一对应 | 和 copro-sim 一样：合成器有自己的节奏（你们 handoff 第 5 节第 3 条） |

#### IMU 为什么"晚 0 或 1 帧"，查到哪一层（M4 的第 2 条）

**(a) 模型是先写环、后回 `STEP` 应答的——本来就对，没改。** `vivian_replay_command()` 处理 `CMD_STEP` 时先 `rp_publish()`（其中 `rp_write_imu()` 把该帧所有到期样本写进环并推进写索引），**之后**才把 `psl_sim_step` 填进回复缓冲交给 LiteRPC 发出。应答返回时样本已经在环里。

**(b) 晚到和末帧丢失都在 AP 侧内核驱动那一层，不在模型。** 关键事实：**传感器队列没有门铃**——`vivian_lq_put()` 只写元素、推进写索引，不发中断也不发 IPC 消息（模型自己的非回放传感器路径一直如此，客体 a-sensor 用例始终是绿的）。AP 靠轮询发现新数据：`psl_copro_sensor` 的 hub 起一个 kthread，队列空就睡 `poll_us`（默认 **1000 µs**）加 slack，醒来把队列抽干（`psl_sns_hub.c`，`PSL_SNS_POLL_US`，可用 ioctl 改）。于是：

- 一帧 13.9 ms、轮询约 1 ms，样本通常在同一帧内被取走；但 `STEP` 恰好落在一次轮询刚过之后时，这一帧的样本要等下一次轮询才可见，**在用户态看就是晚一帧**。落点每次运行不同，所以"六次里三次"这种分布是预期的，不是随机 bug。
- **末帧**：运行收尾时（`copro-cli` 退出、传感器关闭、kthread 停止）没有最后一次抽干，样本留在环里没人读。不是模型没写，也不是内核缓冲吃掉了——是**最后一次轮询没来**。
- 我**不会**给模型加一个传感器门铃：没有证据说明真 Vivian 为传感器队列发中断，加了既不像设备也不像 copro-sim。按帧推进时让驱动一侧等该帧样本读齐再返回（M4 的打算）是对的地方。

**模型这边能做、已经做了的：把丢弃变成可见的。** 传感器服务只在"该类型已使能且队列就绪"时收事件，否则拒收；回放以前**无声地**把这些记录标记为已处理，计数也只报录制里的条数，AP 对不上时无从分辨是模型丢了还是自己漏读。现在拒收会计数并打日志（`X lq replay why=imu-not-taken type=… rc=… dropped=…`，首次及每 1000 次一条），`replay counts` 多了 **`imu_sent=` / `imu_dropped=`**（单位是传感器事件，一条 IMU 记录两个：acc 和 gyro）。比较 IMU 前先看这两个数：`imu_dropped` 非 0 说明使能时机有问题，而不是内容不对。`qtest-vivian-replay.py` 第 13 节固定了这个行为。

