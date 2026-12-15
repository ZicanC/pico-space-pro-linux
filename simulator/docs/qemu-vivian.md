# 后端换成 QEMU 里的 Vivian 模型（M4 第六阶段）

同一个房间应用、同一段录制、同一个 `monado-service`，协处理器后端从 copro-sim 换成 Stage B 的 Vivian 模型（QEMU 设备 `vivian-ep`，`sim-replay=<replay.bin>`），比较两边的运行目录。照 `stages/stageB/docs/m4-replay.md` 第 5 节搭的。全部结论是合成测试。

```bash
tools/workspace.py psl simtest --backend vivian-qemu --scenario backend-tour
```

> **2026-12-14 起，原来的 `simulator/tests/qemu/run-vivian.sh` 退役。** 它要 Docker（monado-pico-build、psl-sim-tools、psl-emu-vivian-qemu 三个镜像），只有
> `PSL_SIM_RUNNER=docker tools/workspace.py run simulator/tests/qemu/run-vivian.sh` 才运行，否则只打印替代命令、退出码 2；`repeat-vivian.sh`、`build-monado-pkg.sh` 也一样。不用 Docker 的做法是
> `tools/workspace.py psl simtest --backend vivian-qemu --scenario backend-tour`：在 psl 的虚拟设备里，Vivian 模型在原生 QEMU 里回放录制，
> 检查项和 copro-sim 后端相同。带当前驱动补丁的 monado-pico 包由 `psl build system` 的 `compositor-pkgs` 一步在 Builder VM 里构建。
> 这里多出来的一项是“同一次运行里和 copro-sim 后端逐条对照”：现在要分两次跑 `psl simtest`（两个后端、同一个场景），再用
> `simulator/tools/psl-sim compare` 比两次的 `devtools/out/simtest/<run_id>/runs/run1`。两次要用同一个 monado-pico 包（同一次
> `compositor-pkgs` 构建）才可比。用已有的 `quick-grab` 运行试过：
> - `20261212-152534`（copro-sim）和 `20261212-153441`（vivian-qemu）：同一个包（r20261212.151557），都带渲染。8 条流全部逐条相同。
> - `20261213-000024`（copro-sim，包 r20261212.151557）和 `20261214-041756`（vivian-qemu，包 r20261212.203906）：输入相同，
>   7 条流逐条相同，`obs_views` 不同。差在单精度的最后几位（眼睛相对头的位姿，最大差 1.49e-7），和 [qemu.md](qemu.md) 里
>   对照甲换了编译器后的差别同类。原因是两次用了不同的包，不是渲染：渲染不改观测流（M4 回放里 run1 和 run-render 的 `obs_views`
>   逐条相同），两个包相同时（上一条）也没有差别。
> 下面是退役前的记录。

产物在构建副本的 `simulator/out/qemu/vivian/`，汇总 `summary.log`。`PASS` / `FAIL` 是必须成立的检查；`DIFF` 是两个后端之间实测到的差异，逐条写明哪条流、第一处不同在哪。末行以 `M4 qemu vivian: CHECKS OK` 开头表示必须成立的检查都过了，后面跟着两项比较（`backends` 两个后端之间、`repeat` 模型上重复回放）各自逐条相同的流数和不同的流；两个后端逐条相同要看到 `backends:8/8:-`。

## 现在的结果（第七阶段，2026-12-12）

新驱动装进客体、纯 `PICO_SWAN_SOURCE=device` 配置。Stage B 的镜像先后用了两版：

| 模型（`psl-emu-vivian-qemu:1` 当时指向的构建） | 两个后端（copro-sim 对 Vivian 模型） | 模型上重复回放（两次启动 QEMU） |
|---|---|---|
| `build_id` m4repl-2026-12-12T10:31:11Z（没有眼动服务名） | 6 / 8 逐条相同；不同的是 `obs_gaze`（模型上 0 / 159 帧有效，第一处在第 1 帧）和 `events`（18 条里少注视的 4 条，第一处在第 14 帧的 `gaze_enter`） | 8 / 8 |
| `build_id` m4repl-2026-12-12T11:20:00Z（加了 `brpc_eye_tracking_svr`） | **8 / 8 逐条相同**：`obs_head`、`obs_views`、`obs_hands`、`obs_controllers`、`obs_gaze` 各 159 条，`events` 18 条，`drv_events` 8 条，`drv_imu` 4390 条 | **8 / 8** |

新镜像这一版一共跑了 6 遍（各两次启动 QEMU）：前两遍用标签，后四遍用 `tests/qemu/repeat-vivian.sh 4` 按镜像号（sha256:cadecde2…3555）连跑，每遍都是两个后端 8 / 8、重复回放 8 / 8，驱动没有记 `imu_incomplete`，模型的记录里没有 `imu-not-taken`（后四遍的一行一遍的表在 `out/qemu/vivian-repeat/table.txt`；这四遍跑的时候机器上同时在做实时检查的停顿注入和 CPU 争抢实验，负载 8–40，没有逐遍对应记录）。第二遍固定在不可变标签 `psl-emu-vivian-qemu:m4repl-2026-12-12T11-20-00Z-1087c1bc1c95`（镜像号 sha256:cadecde2…，记在 `base.txt`），六遍里 Vivian 后端的运行对录制真值全部在容差内、18 个事件一致，驱动没有记 `imu_incomplete`。第二遍还打开了模型的记录文件（`transcript=`）：里面没有 `imu-not-taken`，也就是模型一条 IMU 记录都没有拒收。模型的钩子 `replay counts`（`imu_sent=` / `imu_dropped=`）没有调：它是 qtest 一侧的钩子，我没有找到从客体里调它的办法；用记录文件里没有拒收日志、加上驱动读到的 4390 条与 copro-sim 逐条相同来代替。monado-pico 是自己构建的 25.1.0-12（包和 `monado-service` 的 sha256 记在 `base.txt`），rootfs 是 compositor 当时的那一版（摘要 dcf86e81…）。

- `drv_imu` 现在连“驱动在第几帧读到”也相同，最后一帧的样本没有丢；三个运行里驱动都没有记 `imu_incomplete`（0 帧等不到）。
- 旧镜像上剩下的两条流都是眼动服务名这一个原因（下面“差异 1”），Stage B 加了服务名之后消失。`run-vivian.sh` 用环境变量 `QEMU_IMAGE` 换镜像标签。

和第六阶段相比改了三样：

1. **驱动等这一帧的 IMU 样本**（`pico_swan_hmd.c`）。按帧推进并且开了 IMU 时，`step` 之后驱动一直读传感器环，直到加速度计和陀螺仪最新一条事件的时间戳都落在“这一帧的时间戳减一个采样周期”之后才返回——传感器是驱动自己按 `PICO_SWAN_IMU_RATE`（默认 1000 Hz）配置的，所以这就是“这一帧应有的样本都到了”。这样不管后端在应答 `STEP` 之前还是之后把样本送到，读到的帧都一样。等不到（默认 5 秒墙钟时间，`PICO_SWAN_SIM_IMU_WAIT_MS`，0 = 不等）就在 `drv_events` 里记一条 `imu_incomplete`（帧号、两种传感器最新的时间）并打警告，不静默；从开始到现在一条 IMU 事件都没有（录制里没有 IMU 流）时只记这一次，之后不再等。只在按帧推进时生效，实时推进和真机通路（不设 `PICO_SWAN_SIM_CLOCK`）不受影响。录制的 IMU 固定是 1 kHz；驱动的速率设成别的值时条件对不上，会逐帧报 `imu_incomplete`（容器整链里的反向用例就是这样触发的：设成 2000，40 帧里 19 帧被标出）。
2. **新驱动装进了客体**。`tests/qemu/build-monado-pkg.sh` 用 `compositor/pkgs/monado-pico` 的配方（只读）在自己的容器里构建一份包，放 `simulator/out/pkg/`；`run-vivian.sh` 把它解开叠在 rootfs 快照上，copro-sim 一侧的对照叠的是同一份（客体和对照里 `monado-service` 的 sha256 相同，记在日志里）。
3. **纯 `device` 配置**。第六阶段用来代替的 `sim` 运行不再需要。

下面“实测结果（第六阶段）”和“三处差异”是第六阶段的记录，留作对照：差异 2（IMU）和差异 3（手柄输入）由驱动的改动消除，差异 1 由模型的新镜像消除。

## 用的是什么

| 东西 | 来源 |
|---|---|
| QEMU | 镜像 `psl-emu-vivian-qemu:m4repl-2026-12-12T11-20-00Z-1087c1bc1c95`（不可变标签，`QEMU_IMAGE` 可换；第六阶段用的是 `:1`）里的 `/opt/vivian-qemu/bin/qemu-system-aarch64`（QEMU 11.1.4，模型 `build_id` 记在 `base.txt`）。对接清单 5.1 写的路径是 `/opt/qemu/bin/…`，镜像里实际是 `/opt/vivian-qemu/bin/…` |
| 内核和模块 | `stageb-qemu/out/export/emu-hmd/`（只读）：`Image`（6.12.58-stageb-emu-hmd）和 `modules-b8.list` 的 12 个模块，另加 `virtio_blk`（这个内核里它是模块） |
| initramfs | 自己做的（`tests/qemu/vivian/`，busybox-static）：按顺序 `insmod`，等 `/dev/vda`、`/dev/lq`、`/dev/literpc_ctrl0` 出现，挂 rootfs 和 9p 共享目录，chroot 进 rootfs 跑 `guest/vivian.sh` |
| 根文件系统 | compositor 的测试 rootfs（只读，snapshot），只当用户态用：没有 systemd，直接起包里的 `monado-service`（`XRT_COMPOSITOR_NULL=1`，Stage B 的内核没有测试用的头显输出）和 `psl-room-app --render`。systemd 单元和合成器上屏是第五阶段测的 |
| QEMU 命令行 | `-M virt,gic-version=3 -cpu max -smp 4 -m 4096 -accel tcg,thread=multi -nodefaults`，`-device vivian-ep,bus=pcie.0,addr=0x2,sim-replay=/out/share/sim/rec/replay.bin`，virtio-blk、virtio-9p |
| 驱动的数据源 | 没有垫片，没有 copro-sim，没有 `COPRO_SIM_DIR`：pico-copro 直接开 `/dev/literpc*`、`/dev/lq`、`/dev/copro_sensor`。`PICO_SWAN_SIM_CLOCK=frame`、`PICO_SWAN_IMU=1` |
| 录制 | `scenarios/backend-tour.json`：159 帧（2.19 s），注视杯子、手抓起并搬动、手柄扳机 / 按键 / 摇杆、手柄抓书（带震动）、头部丢失、眨眼、手柄断开、温度、瞳距；预期 18 个事件 |
| copro-sim 一侧的对照 | 同一个 rootfs 用户态里原生回放（`native-ref.sh`，第五阶段证明过它和 QEMU 客体里的 copro-sim 运行逐条相同）。所以两边的 `monado-service`、房间应用是同一个二进制文件，差别只在后端和它下面的通路 |

一个 QEMU 进程只放它启动时加载的那一段录制、只能放一遍，所以每个运行启动一次 QEMU。第六阶段的三个运行（现在是 `device`、`device2` 两个，都用新驱动）：

| 运行 | 驱动的配置 |
|---|---|
| `device` | `PICO_SWAN_SOURCE=device`，对接清单 5.4 写的配置，用 rootfs 里包好的驱动（monado-pico 25.1.0-10） |
| `sim` | `PICO_SWAN_SOURCE=sim` 但没有垫片，并设 `PICO_SWAN_HOST_CLOCK=qtimer`、`PICO_SWAN_TIMESYNC=on`。这样驱动的配置和 `device` 只差一项：多读手柄输入的队列 `SimCtrlInput`。它代替“打了当前补丁的驱动的 `device` 源”（见下面“驱动里补的一处”） |
| `sim2` | 同 `sim`，再启动一次，看重复性 |

## 实测结果（第六阶段，2026-12-12；包里的旧驱动）

整套跑了两遍（各三次启动 QEMU），两遍的结论相同；下面是第二遍的数字。三个运行里 13 个模块都加载成功，房间应用都跑完 159 帧、退出码 0，内核日志没有 oops / panic，必须成立的检查全部通过（`CHECKS OK`）。

两个后端之间，按流：

| 流 | `device`（包里的驱动） | `sim`（等同于新驱动的 `device`） |
|---|---|---|
| `obs_head`（159 条） | 逐条相同 | 逐条相同 |
| `obs_views`（159 条） | 逐条相同 | 逐条相同 |
| `obs_hands`（159 条） | 逐条相同 | 逐条相同 |
| `obs_controllers`（159 条） | **不同**：74 条，只在按键 / 扳机 / 握力 / 摇杆上；位姿和追踪标志 0 条不同。第一处在第 41 帧（右手柄扳机） | 逐条相同 |
| `drv_events`（8 条：瞳距、震动等） | **不同**：2 条（第 110 帧的震动请求没有发生） | 逐条相同 |
| `obs_gaze`（159 条） | **不同**：148 条；模型上 0 帧有效，copro-sim 上 148 帧 | **不同**：同左 |
| `events`（copro-sim 18 条） | **不同**：模型上 11 条，少 4 条注视的和 3 条手柄抓取的 | **不同**：模型上 14 条，只少 4 条注视的（`gaze_enter`@14、`gaze_leave`@48、注视的 `tracking_lost`@73 / `tracking_found`@84）；其余 14 条逐条相同 |
| `drv_imu`（4390 条） | **不同**：内容和顺序相同，读到的帧晚 0 帧的 2944 条、晚 1 帧的 1418 条，最后一帧的 28 条没读到 | **不同**：内容和顺序相同，晚 0 帧的 2282 条、晚 1 帧的 2080 条，最后一帧的 28 条没读到（`sim2` 和第一遍的 `sim` 里 4390 条全读到） |
| 逐条相同的流数 | 3 / 8 | 5 / 8 |

按帧推进的目标是逐条相同，**没有达到**：`sim` 配置下 8 条流里 5 条相同，3 条不同。

对录制真值（`psl-sim check`，按容差）：头部位置最大差 1.2e-8 m、朝向 2.6e-8 rad，手部关节 2.7e-7 m，手柄位置 6.5e-8 m，瞳距 4e-10 m，传感器数值 1.3e-7、温度 0，都在容差内，和 copro-sim 后端上的数字相同；`sim` 配置下手柄模拟量 2.8e-8、按键全部一致。不过的项目是注视有效标志（148 处）、事件（缺注视的）、传感器事件条数（4362 / 4390，缺最后一帧的），`device` 配置下再加手柄按键和模拟量。

模型上重复回放（`sim` 和 `sim2`，两次启动 QEMU）：`obs_head`、`obs_views`、`obs_hands`、`obs_controllers`、`obs_gaze`、`events`、`drv_events` 七条流逐条相同；`drv_imu` 不是（读到的帧随时序变，条数 4362 / 4390）。

## 三处差异和原因

**1. 注视（`obs_gaze`，以及依赖它的 4 个事件）：模型后端上整段都无效。**
驱动日志：`pico_swan: eye tracking not available (-11), continuing without`。驱动连的是 LiteRPC 服务 `brpc_eye_tracking_svr`（算法 id 0x200007），copro-sim 提供这个服务；模型只注册了 `brpc_tracking_svr`、`sensor_vivian_svr`、`sim_ctl_svr`（`stages/stageB/qemu/overlay/hw/misc/vivian/` 里只有这三处 `vivian_literpc_server_add`），眼动是按算法 id 挂在 `brpc_tracking_svr` 下面的（m4-replay.md 第 28 行）。所以名字服务查不到，驱动放弃眼动。眼动服务在真机上用哪个服务名来自对原厂库的静态分析，是假设；驱动和 copro-sim 都按这个假设做，模型没有。**要改的是模型**（注册 `brpc_eye_tracking_svr`，眼动的 START 和 `EyeDataQueue` 走它）。驱动没有改。

**2. IMU（`drv_imu`）：内容和顺序相同，“驱动在第几帧读到”不同，而且每次运行不一样。**
去掉 `frame` 这一项之后，模型后端上读到的事件与 copro-sim 逐条相同（时间戳、类型、数值、温度、序号），对录制真值的误差也一样（1.3e-7）。不同的是每条事件被驱动读到的那一帧：copro-sim 在回答 `STEP` 之前就把这一帧的事件写进了环，驱动推进后立刻读到；模型把事件交给传感器 hub 的队列，经内核的 `psl_copro_sensor` 才到 `/dev/copro_sensor`，这一段和 `STEP` 的应答不同步，驱动在这一帧读不到的就落到下一帧（晚 0 或 1 帧，两种情况大约各占一半，随时序变）。最后一帧的事件如果来不及送到，运行结束时就没读到（六次运行里三次少了最后一帧的 28 条）。
这是通路本身的差别，不是数值错误。要做到逐条相同有两个办法，都没有做：模型在应答 `STEP` 之前确认 AP 一侧的环已经更新（要内核驱动配合）；或者比较时不比 `frame` 这一项。Stage B 提到的“元素首字仍写 1”没有造成差异。

**3. 手柄输入（`obs_controllers` 的按键 / 扳机 / 握力 / 摇杆，以及靠它的手柄抓取、震动）：只在 `device` 运行里不同。**
`SimCtrlInput` 是模拟器自己定的队列，真机没有。包里的驱动只在 `sim` 源打开它，`device` 源下不读，所以手柄位姿相同而输入全是 0，手柄抓书、震动、放下这 3 个事件没有发生。`sim` 运行里这条流和 `drv_events`（瞳距变化、震动请求）逐条相同。

## 驱动里补的一处（`monado/pico-swan/`）

对接清单说要补的是“`device` 源下把 `step` 发成 LiteRPC 控制命令”。实测这一条**不用补**：驱动的 `sim` 源和 `device` 源是同一段代码，帧时钟的 `INFO` / `STEP` / `OUTPUT` 一直是经 pico-copro 的通用服务调用（`pc_service_open` / `pc_service_call`）发的，包里的驱动在 `device` 源下直接就走通了（159 帧，帧号、模拟时间、瞳距应答都对）。`lib/pico-copro/` 不需要加接口，零改动。

真正缺的是上面第 3 条。改动（`patches/0001-pico_swan-driver.patch` 里的 `pico_swan_source.c`，6 行）：`device` 源在设了 `PICO_SWAN_SIM_CLOCK`（`frame` 或 `realtime`）时也打开 `SimCtrlInput`；不设时和原来一样，真机上不会去开这个队列。验证到的程度：

- 构建容器里重编，`tests_pico_swan` 2423 个断言通过，`ctest -R pico_swan` 通过；compositor 和 devtools 各自的 8 个补丁在新树上都能打上。
- 第六阶段时新驱动没有装进客体（第七阶段已经装进去实跑，见最上面一节）。当时客体里用 `sim` 运行代替：它和新驱动的 `device` 源在驱动配置上相同（数据源代码相同，主机时钟、时间同步、输入队列三项都一致），只有日志里的源名字不同。

## 每帧耗时

TCG、null 合成器、每只眼 222×480：159 帧用 110–158 秒（两遍六次运行），每帧 0.7–1.0 秒，和第五阶段经合成器时差不多；机器负载 11–17。模块加载后 2 秒内 `/dev/literpc_ctrl0` 出现，`monado-service` 启动后 1 秒内两个套接字就绪。

## 对 Stage B 对接清单的几点

1. 5.1 的 QEMU 路径：镜像里是 `/opt/vivian-qemu/bin/qemu-system-aarch64`，不是 `/opt/qemu/bin/…`。
2. 5.2：`emu-hmd` 内核的 `virtio_blk` 是模块（在导出树的 `kernel/` 下），要挂块设备的话得自己加载，清单里没提。
3. 5.2 / 5.5：模块加载完到 `/dev/literpc_ctrl0` 出现有一两秒，不等它的话驱动连 `brpc_tracking_svr` 得到 -2（ENOENT）。
4. 5.4：帧时钟不需要补，需要补的是手柄输入队列（已补，见上）。`PICO_SWAN_ENABLE=1` 确实不需要也无害。
5. 5.8：“眼动应该可以”不成立，原因见差异 1；IMU 一行说的“内容应当一致”成立，但“驱动在第几帧读到”不一致，见差异 2。
6. 模型和 rootfs 在这次工作期间都重建过（模型 `build_id` 从 09:55 变到 10:31，rootfs 摘要也变了）；每次运行用的版本记在 `base.txt`。

## 没有覆盖的

- 模型后端上没有经过合成器上屏，没有 systemd 单元（这个内核没有测试用的头显输出；第五阶段在 copro-sim 后端上测过）。后来补充（2026-12-15）：`psl simtest --backend vivian-qemu` 里 Monado 由 systemd 的套接字激活，仍是 null 合成器（`devtools/psl/simtest_vivian.py`）。交互式模拟器的完整模式（M5.6）在模型上经过了 systemd 和合成器，但那是实时输入，不是录制回放，见 [interactive/README.md](../interactive/README.md)。
- 降频（`throttle`）、睡眠 / 唤醒没有放进这段录制。
- 按实时推进没有跑（模型用 QEMU 的虚拟时钟，Stage B 已说明不可能逐条相同）。
