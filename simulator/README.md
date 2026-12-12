# simulator：PICO Space Simulator 的空间感知与交互模拟（M4）

在电脑上给 `pico_swan` 驱动和 OpenXR 应用喂一段可重复的输入：头显在一个虚拟房间里走动、转头、注视、伸手抓东西，回放同一段录制得到同样的位姿和交互事件。对应[路线图](../ROADMAP.md)的 M4，共同约定见 [docs/simulator/conventions.md](../docs/simulator/conventions.md)。

> **全部是合成测试。** 这里的结果只说明模拟链路自洽，不说明真机行为。Vivian 队列的轴向、单位、关节顺序来自静态分析，仍是假设（见 [monado/pico-swan/README.md](../monado/pico-swan/README.md)）。目录里没有原厂固件、二进制、数据表、标定数据或设备标识。

## 状态（2026-12-12，七个阶段都已完成）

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
| QEMU 里的 Vivian 模型回放同一段录制 | ✅ 同一个房间应用在模型后端上跑通（`tests/qemu/run-vivian.sh`，新驱动、纯 `device` 配置、Stage B 带眼动服务名的镜像）：和 copro-sim 比 8 / 8 条流逐条相同，模型上重复回放 8 / 8 相同（这一版镜像跑了一遍）。没有经过 systemd 和合成器。见 [docs/qemu-vivian.md](docs/qemu-vivian.md) |
| 帧时钟和合成器 | ✅ 推进跟应用的帧走（约定文档现在的写法）；在真正的合成器下实测：合成器重复上屏时模拟时间不动 |
| 虚拟房间的相机渲染（M3 用） | ✅ `psl-sim camera`：按录制的头部运动渲染两路相机帧，写成 Stage B 的相机目录。逐字节可重复，有手算的像素断言。没有接进 Stage B 的模型实跑 |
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
| `docs/` | 各种格式和接口的说明 |

文档：[房间文件](docs/room-format.md)、[录制目录](docs/recording-format.md)、[轨迹脚本](docs/scenario-format.md)、[后端回放接口](docs/backend-replay.md)、[房间应用和交互规则](docs/room-app.md)、[键鼠驱动](docs/drive.md)、[相机帧](docs/camera.md)、[QEMU 客体里回放](docs/qemu.md)、[Vivian 模型作后端](docs/qemu-vivian.md)、[给 devtools 的对接说明](docs/devtools-handoff.md)。

## 数据怎么流

```
轨迹脚本 ──psl-sim record──► 录制目录（head / imu / gaze / hands / controllers + 预期事件）
                                  │  replay.bin（同一份输入的定长二进制）
                                  ▼
                    协处理器后端（copro-sim；以后是 QEMU 里的 Vivian 模型）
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

第一次或改过驱动之后加 `build`，在容器里重新编 Monado：

```bash
tools/workspace.py run simulator/tests/run.sh build
```

前提是 `monado-pico` 的构建镜像和构建卷已经有了（见 [monado/pico-swan/README.md](../monado/pico-swan/README.md)）。结果和日志写到构建副本的 `simulator/out/`，不入库；汇总在 `simulator/out/m4-replay.log`，最后一行是 `M4 replay: ALL OK` 才算通过。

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

QEMU 客体里的回放（每个场景约 12 分钟，机器忙时更久）：

```bash
tools/workspace.py run simulator/tests/qemu/run-qemu.sh sim-window
tools/workspace.py run simulator/tests/qemu/run-qemu.sh sim-lease
```

末行 `M4 qemu <场景>: ALL OK`。需要 compositor 和 stageA 已经构建好的内核、rootfs、initramfs。

后端换成 Vivian 模型（三次启动 QEMU，约 8 分钟；需要 Stage B 导出的 `emu-hmd` 内核和模块、镜像 `psl-emu-vivian-qemu:1`）：

```bash
tools/workspace.py run simulator/tests/qemu/run-vivian.sh
```

末行以 `M4 qemu vivian: CHECKS OK` 开头，后面列出两个后端之间不同的流。

## 已知限制

- **帧时钟由房间应用推进。** 应用每帧自己发一次 `step`，合成器不推进。在真正的合成器下实测过两种情况（[docs/qemu.md](docs/qemu.md)）：应用停住、合成器重复上屏时模拟时间不动；合成器比应用慢、漏掉应用的帧时应用记录的东西不变。屏上是哪一个应用帧，不停住应用的话从截屏查不到。
- **截屏检查只适用于 bypass 档位**（眼图只是被放大到视口里），只在客体里截了三帧。其余帧存下的图是应用交给运行时之前的像素。
- **无头会话没有帧循环。** Monado 的无头会话里 `xrWaitFrame` 立即返回且不给显示时间，`xrBeginFrame` 报错。房间应用因此不调用 `xrBeginFrame` / `xrEndFrame`，取位姿用当前时间（按帧推进时驱动不看这个时间）。
- **逐条相同靠的是关掉浮点乘加融合。** 第一次用不同优化级别编译时，放下位置和个别手部关节的最后一位不同，原因是编译器把乘法和加法合成了一条指令。现在“真值到队列”的换算放在 `backend/psl_replay.h` 里并关掉了融合，房间应用整个文件也关掉了。驱动和 Monado 没有这样处理：构建容器里编的 `monado-service`（GCC 12）和客体包里的（GCC 16）在注视方向和视图位姿上有 1e-7 量级的末位差异（实测，[docs/qemu.md](docs/qemu.md)）；同一个构建之间才逐条相同。
- **观察值和真值不是逐位相同**，只是在容差内：队列里手部关节、注视方向、按键模拟量是单精度，运行时的位姿也是单精度。两次回放之间才要求逐条相同。
- **录制不能跨平台逐位重现。** 轨迹用到 `sin`、`cos`，不同 libm 的最后一位可能不同，所以同一个脚本在 macOS 和 Linux 上生成的录制摘要可以不同。每次运行都记下它回放的输入摘要，比较只在回放同一份录制的运行之间做。
- **手的模型很简单**：所有关节的朝向都等于手腕朝向，只有拇指和食指随捏合移动，其余手指略微弯曲。够用来测关节数据的通路和捏合判定，不是真实的手。
- **IMU 在头显原点**，没有安装偏移（杠杆臂）、噪声和零偏。
- **房间里没有重力和碰撞。** 放下的物体停在放下的位置；手可以穿过家具。
