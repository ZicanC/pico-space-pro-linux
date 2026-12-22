# simulator：PICO Space Simulator 的空间感知与交互模拟（M4）

在电脑上给 `pico_swan` 驱动和 OpenXR 应用喂一段可重复的输入：头显在一个虚拟房间里走动、转头、注视、伸手抓东西，回放同一段录制得到同样的位姿和交互事件。对应[路线图](../ROADMAP.md)的 M4，共同约定见 [docs/simulator/conventions.md](../docs/simulator/conventions.md)。

> **全部是合成测试。** 这里的结果只说明模拟链路自洽，不说明真机行为。Vivian 队列的轴向、单位、关节顺序来自静态分析，仍是假设（见 [monado/pico-swan/README.md](../monado/pico-swan/README.md)）。目录里没有原厂固件、二进制、数据表、标定数据或设备标识。

> **同一目录里后来加的部分（2026-12-15）：** 交互式模拟器（M5.5 快速模式、M5.6 完整模式，2026-12-22 起还有只启动 Arch 和用户空间的调试模式）在 [interactive/](interactive/README.md)。它的 macOS 图形前端 PSLSim（M5.12）在 [macos-app/](macos-app/README.md)：2026-12-17 实际点过一遍，几项键鼠释放没实测。前端和启动器之间的约定见[前端控制接口](../docs/simulator/gui-control.md)。Apple GPU 加速（M5.10 的 Venus 路线，要显式选用，默认仍是 Lavapipe）见 [gpu-venus.md](../docs/simulator/gpu-venus.md)，性能优化（M5.11）见 [M5.11 结果](../docs/simulator/m511-results.md)。

## M4 验收对照（2026-12-12）

路线图的验收标准：“在同一虚拟房间内移动头显、注视和抓取物体，回放相同轨迹可复现位姿、传感器和交互事件。”下面每一项写明在哪个后端、哪个环境里验证到了什么程度。三个环境：

- **容器**：monado-pico 的构建容器（Debian，原生 CPU，null 合成器），后端 copro-sim。`tests/run.sh`。2026-12-14 起默认在 Builder VM 的 SDK 根里跑同一个脚本（Arch，原生 CPU，null 合成器），不用 Docker，见“怎么跑”。
- **客体 + 合成器**：QEMU（TCG）客体，compositor 的测试 rootfs，systemd 带起 Monado，合成器会话上屏（window 和 lease 两条路径），后端 copro-sim。`tests/qemu/run-qemu.sh`，[docs/qemu.md](docs/qemu.md)。
- **客体 + Vivian 模型**：QEMU（TCG）客体，Stage B 的 `emu-hmd` 内核和驱动栈，后端是 QEMU 里的 Vivian 模型，驱动走真设备通路（`PICO_SWAN_SOURCE=device`），null 合成器，没有 systemd。`tests/qemu/run-vivian.sh`，[docs/qemu-vivian.md](docs/qemu-vivian.md)。

**可复现的结论是对按帧推进说的。** 按实时推进时模拟时间跟着墙上时钟走，两次运行本来就不是逐条相同，它的检查是容差检查（`psl-sim check-realtime`），不保证事件逐条相同；已知在高负载下偶发过一次事件顺序不符（见“已知限制”）。

“可复现”在这里的判据是：按帧推进时，同一段录制回放多次，记录下来的 8 条流（头部、视图、注视、手、手柄、交互事件、驱动读到的 IMU、驱动事件）逐条相同。

| 验收项 | 容器（copro-sim） | 客体 + 合成器（copro-sim） | 客体 + Vivian 模型 |
|---|---|---|---|
| 同一虚拟房间 | 房间文件 `psl-sim room`（5.0 × 4.0 × 2.6 m，4 件家具、4 个可抓物体），录制和每次运行都记它的摘要 | 同一个文件 | 同一个文件 |
| 移动头显 | 1023 帧的 `walk-look-grab`（走动、转头）：观察到的头部位姿对真值最大差 6.4e-8 m / 9.0e-8 rad | 80 帧：1.2e-8 m / 2.6e-8 rad；1023 帧的长录制也在客体里完整跑过（见 [docs/qemu.md](docs/qemu.md) 的“长录制”一节） | 159 帧的 `backend-tour`：1.2e-8 m / 2.6e-8 rad，与 copro-sim 后端逐条相同 |
| 注视 | 注视方向对真值 2.4e-7 rad；`gaze_enter` / `gaze_leave` 事件的帧号与预期一致 | 1.6e-7 rad；截屏里被注视的物体有白框（3 帧截屏中的 1 帧） | 逐条相同（Stage B 镜像 11:20:00Z 起；之前的镜像没有眼动服务名，注视读不到） |
| 抓取 | 手抓（捏合）和手柄抓（握键）：`grab` / `release` 事件的帧号、对象、执行者与预期一致，放下位置对真值 5.7e-8 m | 手抓：事件一致；截屏里被抓着的物体是补色 | 手抓和手柄抓（带震动请求）：事件与 copro-sim 后端逐条相同 |
| 回放可复现：位姿 | 4 次回放逐条相同（其中 3 次换了宿主节奏或编译方式） | 客体里 2 次逐条相同；与“同一用户态、原生”的回放逐条相同。与构建容器的 Monado（另一个构建）有 1e-7 的末位差 | 两次启动 QEMU 逐条相同，与 copro-sim 后端逐条相同；连跑 6 遍都是 8 / 8 |
| 回放可复现：传感器（IMU） | `drv_imu`：个数、顺序、数值（差 4.8e-7）、温度与录制一致，4 次回放逐条相同 | 2196 条，2 次逐条相同 | 4390 条，与 copro-sim 后端逐条相同（含“驱动在第几帧读到”）；6 遍里没有 `imu_incomplete` |
| 回放可复现：交互事件 | 15 个事件逐条相同；`events-tour` 的 44 个事件逐条相同 | 4 个事件逐条相同 | 18 个事件逐条相同 |
| 画面 | 眼图与独立的参考渲染逐像素相同（应用交给运行时之前的像素） | 合成器输出的截屏：短录制 3 帧、长录制 3 帧都过（像素一致率 99.39 % 以上，物体形心偏差 0.39 个眼图像素以内，允许 1）。形心判据在看到长录制按旧量法有 2 帧不过之后改过（期望值改为由眼图双线性放大算出，容差不变），经过和旧结果见 [docs/qemu.md](docs/qemu.md) | 没有上屏 |
| 反向用例 | 改轨迹、改事件、换图、IMU 样本不到，都被检出 | 改轨迹、错帧的截屏、没开帧时钟，都被检出 | 没有单独做（旧镜像上缺注视的差异被判定如实报出） |

**是模拟器自己的构造、不是原厂机制的**（都只说明模拟链路自洽）：

- 模拟时钟的三条命令（INFO / STEP / OUTPUT，算法 id 0x7f505301）和驱动的帧时钟端口；手柄输入队列 `SimCtrlInput`（原厂的按键不走 Vivian）；录制包 `replay.bin` 的格式。
- 温度事件（写成 IMU 事件里的温度值）、降频（追踪队列每 N 帧更新一次）、休眠 / 唤醒（一段时间什么都不追踪）、动态瞳距（随 STEP 应答报告）、震动请求（OUTPUT 命令）：原厂对应的通知格式和机制未知。
- 眼动服务名 `brpc_eye_tracking_svr`、各队列的轴向、单位、关节顺序：来自对原厂库的静态分析，是假设。
- 手的模型（所有关节朝向等于手腕）、IMU 在头显原点且无噪声零偏、房间没有重力和碰撞。

**没做的**：

- 多路相机的传感器流（追踪相机图像、曝光、时间戳）没有模拟；只有给 M3 用的两路相机画面渲染（`psl-sim camera`），没有接进追踪。SLAM 特征 / 点云、深度图没有。头部位姿直接来自录制。
- 断连只有手柄；头显侧各传感器、协处理器链路本身的断开和恢复没有。
- 真机休眠时 AP 自己也停、唤醒后时钟跳变和时间同步重建，没有模拟。
- 按实时推进只在容器里测过，不要求逐条相同；带安排事件的录制没有实时检查。实时检查里的事件顺序在高负载下失败过一次，见“已知限制”。
- Vivian 模型后端上的录制回放没有经过合成器上屏。（后来补充，2026-12-15：`psl simtest --backend vivian-qemu` 在 psl 的虚拟设备里回放，Monado 由 systemd 的套接字激活，但用 null 合成器，见 [docs/devtools-handoff.md](docs/devtools-handoff.md)。交互式模拟器的完整模式里，Monado 在 Vivian 模型上由 systemd 带起、经合成器上屏，但输入是实时键鼠，不是录制回放，不做逐条比较，见 [interactive/README.md](interactive/README.md)。）
- 键鼠工具 `psl-drive` 的窗口没有现场操作过。
- 没有碰真机。

## 各项明细

| 项目 | 状态 |
|---|---|
| 虚拟房间文件和生成脚本 | ✅ `psl-sim room`，5.0 × 4.0 × 2.6 m，4 件家具、4 个可抓取物体 |
| 录制目录的读写和校验 | ✅ `psl-sim record / validate / info` |
| 脚本轨迹（走动、转头、注视、伸手抓起、移动、放下、手柄按键） | ✅ `scenarios/walk-look-grab.json` |
| 世界模拟：头部 6DoF、IMU、注视、手部 26 关节、手柄位姿和按键 | ✅ 头部和 IMU 用解析导数 |
| copro-sim 回放一段录制（头显、手柄、手势、眼动四条队列） | ✅ 按帧推进和按实时推进 |
| IMU 经协处理器后端回放 | ✅ copro-sim 加了 `copro_sensor` 环形缓冲；驱动把读到的事件写成 `drv_imu` 流，个数、顺序、数值、温度都和录制对上 |
| 驱动的按帧推进模式和帧时钟端口 | ✅ `PICO_SWAN_SIM_CLOCK=frame` |
| 房间应用：记录头部、注视、手、手柄，判定注视命中和抓取 | ✅ 无头方式和渲染方式写出的流逐条相同 |
| 房间应用通过 OpenXR 把房间画出来（`--render`） | ✅ Vulkan 会话，CPU 光线投射；被注视的物体有白框，被抓着的画成补色。画出的图和 Python 另写的参考渲染逐像素比过。只在 null 合成器上跑过 |
| 回放比较：同一录制多次回放逐条相同；与真值按容差比较 | ✅ 4 次回放，其中 3 次换了宿主节奏或编译方式 |
| 按实时推进的回放和按容差的检查 | ✅ `psl-sim check-realtime`；带安排事件的录制还不支持 |
| 反向用例：改动轨迹后比较失败 | ✅ 三种 |
| 键盘 / 鼠标驱动虚拟头显的宿主工具 | ⚠️ `tools/psl-drive`（窗口）和 `psl-sim drive`（输入日志）。日志到录制的转换和回放测过；**窗口里的现场操作没有实测**，窗口代码只在假的 tkinter 上跑过。游戏手柄输入没做 |
| 头部追踪丢失、手或手柄丢失、注视无效、手柄断连 | ✅ `scenarios/events-tour.json`；应用报 `tracking_lost` / `tracking_found` |
| 休眠和唤醒 | ✅ 模拟成“睡着到醒来后 0.4 s 什么都不追踪”，后端日志里有入睡 / 醒来标记。驱动在低置信度超过设定时间后重启追踪，重启落在固定的帧上。**没有模拟**真机休眠时 AP 自己也停、时钟跳变这些 |
| 温度事件 | ✅ 模拟成 IMU 事件里的温度值变化，驱动日志里能看到。**不是**原厂的过热通知（格式未知） |
| 降频 | ✅ 模拟成追踪队列每 N 帧更新一次，应用看到重复的位姿。**不是**原厂的降频机制 |
| 动态 IPD | ✅ 后端随 STEP 应答报告硬件瞳距，驱动换眼位，应用报 `ipd_change`；超出 50–80 mm 的值被驱动夹住 |
| 手柄震动 | ✅ 应用在手柄抓起物体时发震动并记 `haptic` 事件；请求经驱动到后端，驱动日志和后端日志都有 |
| QEMU 里的 Vivian 模型回放同一段录制 | ✅ 同一个房间应用在模型后端上跑通（`tests/qemu/run-vivian.sh`，新驱动、纯 `device` 配置、Stage B 带眼动服务名的镜像）：和 copro-sim 比 8 / 8 条流逐条相同，模型上重复回放 8 / 8 相同（这一版镜像跑了两遍）。没有经过 systemd 和合成器。见 [docs/qemu-vivian.md](docs/qemu-vivian.md) |
| 帧时钟和合成器 | ✅ 推进跟应用的帧走（约定文档现在的写法）；在真正的合成器下实测：合成器重复上屏时模拟时间不动 |
| 虚拟房间的相机渲染（M3 用） | ✅ `psl-sim camera`：按录制的头部运动渲染两路相机帧，写成 Stage B 的相机目录。逐字节可重复，有手算的像素断言。写这一行时还没有接进 Stage B 的模型实跑。后来（2026-12-15）：整链回归生成的 `simulator/out/camera` 是 Stage B 模型的相机来源，M3 的 `psl displaytest --link mr` 和交互式模拟器完整模式的 MR 都从它派生相机目录。M3 在 2026-12-15 通过，见 [b18-mr-plan.md](../stages/stageB/docs/b18-mr-plan.md) 的“现状” |
| SLAM 特征 / 点云、深度图 | ❌ 没做。头部位姿直接来自录制，不经过任何 SLAM 模拟 |
| 在 QEMU 客体里、经过合成器跑 | ✅ `tests/qemu/`：compositor 的测试 rootfs 里，copro-sim 回放录制、Monado 由 systemd 带起、合成器会话上屏（window 和 lease 两条路径），房间应用跑完 80 帧的录制；数据流、截屏、重复回放、反向用例都有判定。见 [docs/qemu.md](docs/qemu.md)。没有打包，程序经共享目录送进客体 |

## 实测结果（容器内，合成测试，2026-12-12）

一次 `simulator/tests/run.sh` 做下面这些，全部通过：

- **同一录制回放 4 次逐条相同。** `walk-look-grab` 的录制（1023 帧）：正常构建（gcc -O2）；每帧在宿主上多睡 3 ms；copro-sim 和房间应用改用 clang -O1 编译；改用 gcc -O1 加 ASan + UBSan 编译（无报告）。四次用同一份 `monado-service` 和驱动。应用写的 6 条流和驱动写的 2 条流（其中 `drv_imu` 有 28390 条传感器事件）都逐条相同。
- **观察值对真值。** 最大误差：头部位置 6.4e-8 m、姿态 9.0e-8 rad，注视方向 2.4e-7 rad，手部关节 4.4e-7 m，手柄位置 8.6e-8 m，传感器数值 4.8e-7。15 个事件的帧号、类型、对象、执行者与预期一致。
- **安排事件的录制**（`events-tour`，648 帧）回放两次，8 条流逐条相同。44 个事件（追踪丢失 / 恢复、瞳距变化、抓取、震动等）与预期一致；瞳距误差 1.8e-9 m；温度逐条相同；驱动在第 433 帧重启追踪（入睡后正好 1 s，测试里把阈值从 10 s 调成了 1 s）。
- **键鼠输入日志**（`drive-sample.jsonl`，9 s）生成的录制回放后与预期一致。
- **按实时推进**回放 14.2 s 的录制（应用每秒约 160 帧，共 2272 帧）：头部位置最大误差 2.6e-5 m、姿态 0.0027 rad，手柄 0.0023 m，手部关节 0.052 m，注视 0.058 rad，都在写明的容差内；15 个事件的类型、对象、顺序与预期相同。机器负载更高的运行里手柄误差到过 0.017 m（一次约 50 ms 的停顿），仍在容差内；还有一次整个容器停了 1.7 s，那 3 帧按规则不参加数值比较，其余通过。
- **相机帧**：512 帧 320×240，渲染两次、换 clang -O1 的渲染器再渲染一次，三份逐文件相同；Stage B 的 `mr-camgen.py` 能读。
- **渲染方式的回放**：观察流和事件流与无头回放逐条相同。存下的 102 张眼图里 122400 个采样像素 100% 等于参考渲染；看到 28 次被注视（白框）和 28 次被抓着（补色）的物体。把一张图换成另一帧的，检查失败。
- **反向用例 3 个都被检出**：抓取推迟 0.25 s 的轨迹对原运行；该运行对原录制；同一输入但把一个事件挪一帧。

## 目录

| 路径 | 内容 |
|---|---|
| `psl_sim/` | Python 包（只用标准库）：房间、录制、世界模拟、交互规则参考实现、录制包、比较、截屏检查 |
| `tools/psl-sim` | 命令行入口 |
| `tools/psl-drive` | 键盘和鼠标驱动虚拟头显的窗口工具（要显示器和 tkinter） |
| `scenarios/` | 轨迹脚本和一份键鼠输入日志 |
| `render/` | 确定性的房间渲染器 `psl_roomrender.h` 和相机渲染工具 `psl-camrender.c` |
| `backend/psl_replay.h` | 协处理器后端读录制包的 C 头文件（单文件） |
| `backend/psl_simclock.h` | 后端要回答的模拟时钟命令 |
| `app/` | 房间应用 `psl-room-app`（OpenXR，C） |
| `tests/` | Python 单元测试、容器内的整链测试 |
| `tests/qemu/` | QEMU 客体里经合成器回放的测试：宿主脚本、客体脚本、判定 |
| `interactive/` | 交互式模拟器（M5.5、M5.6）：启动器 `launch.py`、输入桥 `psl-simdrive.c`、分段计时 `segtiming.py`，见 [interactive/README.md](interactive/README.md) |
| `macos-app/` | 交互式模拟器的 macOS 应用 PSLSim 和命令行工具 `pslsim`（M5.12），见 [macos-app/README.md](macos-app/README.md) |
| `gpu/` | M5.10 的 GPU 路线：`venus/`（构建、`profile-gpu.py`、AP 输出的分解）、`gfxstream/`、客体样例 `samples/`（[说明](gpu/samples/README.md)） |
| `docs/` | 各种格式和接口的说明 |

文档：[房间文件](docs/room-format.md)、[录制目录](docs/recording-format.md)、[轨迹脚本](docs/scenario-format.md)、[后端回放接口](docs/backend-replay.md)、[房间应用和交互规则](docs/room-app.md)、[键鼠驱动](docs/drive.md)、[相机帧](docs/camera.md)、[QEMU 客体里回放](docs/qemu.md)、[Vivian 模型作后端](docs/qemu-vivian.md)、[给 devtools 的对接说明](docs/devtools-handoff.md)。交互式模拟器：[说明](interactive/README.md)、[PSLSim](macos-app/README.md)、[前端控制接口](../docs/simulator/gui-control.md)。

## 数据怎么流

```
轨迹脚本 ──psl-sim record──► 录制目录（head / imu / gaze / hands / controllers + 预期事件）
                                  │  replay.bin（同一份输入的定长二进制）
                                  ▼
                    协处理器后端（copro-sim，或 QEMU 里的 Vivian 模型）
                                  │  Vivian 队列格式，换成原始轴
                                  ▼
                    pico-copro ► pico_swan 驱动（按帧推进）► monado-service
                                  ▲ step                         │ OpenXR
                                  │                              ▼
                              帧时钟端口 ◄──────────────── psl-room-app
                                                                 │
                                           obs_head / obs_gaze / obs_hands / obs_controllers / events
                                                                 ▼
                                              psl-sim seal ► compare（两次回放）/ check（对真值）
```

## 怎么跑

从仓库根执行（会先更新构建副本）：

```bash
tools/workspace.py run simulator/tests/run.sh
```

第一次或改过驱动之后加 `build`，先增量编 Monado：

```bash
tools/workspace.py run simulator/tests/run.sh build
```

默认不用 Docker（2026-12-14 起）：`run.sh` 调 `psl monado replay`，在 Builder VM 的 SDK 根里原样运行 `tests/in-container.sh`。
挂载和原来的容器相同：`/src` 是构建副本（只读），`/build` 是 `psl monado test` 用的构建目录（虚拟机里的 vol `monado-pico-build`），
`/out` 是构建副本的 `simulator/out/`。前提是 `psl builder init` 过一次、`psl monado test` 编好过 Monado（见 [monado/pico-swan/README.md](../monado/pico-swan/README.md)）。
`PSL_SIM_RUNNER=docker` 还走原来的 `monado-pico-build` 容器。

SDK 根里没有 clang（SDK 刻意不装）。“换一种编译方式再回放一次”在容器里是 clang -O1，在 SDK 根里换成 gcc -O0，运行目录叫 `run-gcc-O0`
（容器里叫 `run-clang-O1`）；垫片 `shim.so` 用 gcc 编。别的步骤完全相同。

结果和日志写到构建副本的 `simulator/out/`，不入库；汇总在 `simulator/out/m4-replay.log`，里面有一行 `M4 replay: ALL OK` 才算通过（默认的 Builder VM 方式下，这行后面还有 psl 自己的几行状态，例如虚拟机关机和退出码）。

不用 Docker 的实测（2026-12-14，Apple M4，Builder VM 4 CPU、4096 MB；`docker` 换成只记录、返回失败的替身，Docker 调用 0 次）：
`tools/workspace.py run simulator/tests/run.sh` 151 秒（含虚拟机开关机），`M4 replay: ALL OK`。59 个 Python 单元测试通过；
同一段 1023 帧的录制回放 4 次（正常、每帧多睡 3 ms、gcc -O0、ASan + UBSan）8 条流逐条相同，`drv_imu` 28390 条；
渲染回放的 102 张眼图 122400 个采样像素 100% 等于参考；相机帧两次渲染、gcc -O2 和 gcc -O0 渲染器三份相同，`mr-camgen.py` 能读；
实时回放 2218 帧在容差内；驱动在第 433 帧重启追踪；5 个反向用例都被检出。

只跑 Python 单元测试（不需要容器）：

```bash
python3 -m unittest discover -s simulator/tests
```

单独使用命令行：

```bash
simulator/tools/psl-sim room /tmp/room.json
simulator/tools/psl-sim record /tmp/room.json simulator/scenarios/walk-look-grab.json /tmp/rec
simulator/tools/psl-sim validate /tmp/rec
simulator/tools/psl-sim expect /tmp/rec
```

回放之后：

```bash
simulator/tools/psl-sim seal <运行目录> /tmp/rec --backend copro-sim
simulator/tools/psl-sim compare <运行目录 1> <运行目录 2>
simulator/tools/psl-sim check /tmp/rec <运行目录>
```

`compare` 是按帧推进的判定：两次回放的每条输出流逐条相同。`check` 把应用观察到的值和录制真值比，默认容差是位置 1e-4 m、角度 1e-4 rad。`check-realtime` 是按实时推进的判定，容差见 [recording-format.md](docs/recording-format.md)。这些命令在不一致时返回 1，用法或文件有问题时返回 2。

用键盘和鼠标录一段（要显示器），或者把一份输入日志变成录制：

```bash
simulator/tools/psl-drive /tmp/room.json /tmp/drive
```

```bash
simulator/tools/psl-sim drive /tmp/room.json simulator/scenarios/drive-sample.jsonl /tmp/drive
```

QEMU 客体里的回放：

```bash
tools/workspace.py run simulator/tests/qemu/run-qemu.sh sim-window
tools/workspace.py run simulator/tests/qemu/run-qemu.sh sim-lease
```

末行 `M4 qemu <场景>: ALL OK`。需要 compositor 和 stageA 已经构建好的内核、rootfs、initramfs。默认不用 Docker（2026-12-14 起）：
准备程序和录制、两个对照回放在 Builder VM 的 SDK 根里，QEMU 是宿主上原生的 `qemu-system-aarch64`（TCG，和容器里同样的参数）。
`PSL_SIM_RUNNER=docker` 还走原来的容器。用时和结果见 [docs/qemu.md](docs/qemu.md)。

后端换成 Vivian 模型：`tests/qemu/run-vivian.sh` 2026-12-14 起退役，默认只打印替代命令。不用 Docker 的做法是

```bash
tools/workspace.py psl simtest --backend vivian-qemu --scenario backend-tour
```

它在 psl 的虚拟设备里做同一件事（原生 QEMU 里的 Vivian 模型回放录制）。要和 copro-sim 后端逐条对照，同一个场景再跑一次
`psl simtest --scenario backend-tour`，用 `psl-sim compare` 比两次的 `runs/run1`。原来的容器版仍可以 `PSL_SIM_RUNNER=docker` 运行，
见 [docs/qemu-vivian.md](docs/qemu-vivian.md)。

## 已知限制

- **帧时钟由房间应用推进。** 应用每帧自己发一次 `step`，合成器不推进。在真正的合成器下实测过两种情况（[docs/qemu.md](docs/qemu.md)）：应用停住、合成器重复上屏时模拟时间不动；合成器比应用慢、漏掉应用的帧时应用记录的东西不变。屏上是哪一个应用帧，不停住应用的话从截屏查不到。
- **实时检查里的事件顺序对几毫秒的数据延迟敏感。** 整链回归失败过一次（2026-12-12，机器负载约 15）：实时回放的第 4 个事件应是 `gaze_enter book`，实际是 `gaze_enter cup`，数值项全部在容差内；那次运行的流没有留下。之后查到的：
  - 复现不了（一共 62 遍）。正常负载（8–10）下单独连跑 25 遍，0 次失败。注入停顿（把 copro-sim、Monado、应用分别每隔 0.2–0.7 秒停 30–80 毫秒）和 CPU 争抢（40 个空转进程，负载到 40）共 37 遍，失败的都是数值超容差或停顿规则，没有一次是事件顺序。所以它不是“整个进程停住”这一类，现有的“帧间隔超过 100 毫秒的帧不参加比较”管不到它。
  - 用录制的真值离线推：只让注视样本在某一帧比其它数据旧两个采样间隔（约 28 毫秒），1023 帧里有 6 帧会改变事件顺序，其中第 302、303 帧（注视刚离开杯子时）得到的正是那次失败的现象；旧一个间隔（14 毫秒）时没有任何一帧会。手的样本旧两个间隔时有 2 帧会，头部不会。
  - 正常运行里应用拿到的注视样本本来就有 10–20 毫秒旧（注视不做预测，每 13.9 毫秒一个样本），离 28 毫秒只差 8 毫秒左右。所以结论是：实时方式下，注视线正好扫过物体边缘的那一两帧里，数据通路多延迟 8 毫秒以上就会多出一对进出事件；这是实时比较本身对时序敏感，不是回放的数值错了。**这是推断：和那次失败的现象吻合，但那次的数据没有留下，没有直接证据。**
  - 判定规则没有改。现在实时检查在事件不符时会报出那一帧前后的帧间隔和注视样本的年龄，整链回归失败时会把那次实时运行留下（`out/run-realtime-failed-<时间>`），下次出现能直接看。按帧推进的回放不受这件事影响。
- **截屏检查只适用于 bypass 档位**（眼图只是被放大到视口里），只在客体里截了三帧。其余帧存下的图是应用交给运行时之前的像素。
- **无头会话没有帧循环。** Monado 的无头会话里 `xrWaitFrame` 立即返回且不给显示时间，`xrBeginFrame` 报错。房间应用因此不调用 `xrBeginFrame` / `xrEndFrame`，取位姿用当前时间（按帧推进时驱动不看这个时间）。
- **逐条相同靠的是关掉浮点乘加融合。** 第一次用不同优化级别编译时，放下位置和个别手部关节的最后一位不同，原因是编译器把乘法和加法合成了一条指令。现在“真值到队列”的换算放在 `backend/psl_replay.h` 里并关掉了融合，房间应用整个文件也关掉了。驱动和 Monado 没有这样处理：构建容器里编的 `monado-service`（GCC 12）和客体包里的（GCC 16）在注视方向和视图位姿上有 1e-7 量级的末位差异（实测，[docs/qemu.md](docs/qemu.md)）；同一个构建之间才逐条相同。
- **观察值和真值不是逐位相同**，只是在容差内：队列里手部关节、注视方向、按键模拟量是单精度，运行时的位姿也是单精度。两次回放之间才要求逐条相同。
- **录制不能跨平台逐位重现。** 轨迹用到 `sin`、`cos`，不同 libm 的最后一位可能不同，所以同一个脚本在 macOS 和 Linux 上生成的录制摘要可以不同。每次运行都记下它回放的输入摘要，比较只在回放同一份录制的运行之间做。
- **手的模型很简单**：所有关节的朝向都等于手腕朝向，只有拇指和食指随捏合移动，其余手指略微弯曲。够用来测关节数据的通路和捏合判定，不是真实的手。
- **IMU 在头显原点**，没有安装偏移（杠杆臂）、噪声和零偏。
- **房间里没有重力和碰撞。** 放下的物体停在放下的位置；手可以穿过家具。
