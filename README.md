# PICO Space Linux

为 **PICO Space Pro** 做一个开源的 Linux 基础系统

就像 Valve 的 Holo Core 是 SteamOS 下面那层 ARM64 Linux 底座，本项目要提供 PICO Space Pro 上的底层：内核与板级支持、固件加载、硬件驱动、基础 RootFS、镜像构建工具，以及一套标准的 Linux 接口（DRM/KMS、V4L2、IIO、OpenXR）。其他开发者可以在这一层之上做自己的发行版、空间桌面和应用，不必再从固件和驱动开始。

> **状态（2026-12-25）：没有真机，全部在模拟环境里做。M1–M5 在模拟器里通过（合成测试），Mac 原生 QEMU 模拟器能用，本地构建和回归不再需要 Docker。用户空间照原厂系统的样子做：空间外壳（主页、窗口、控制中心、锁屏这些）分四批，都做完了；里面还开不了沉浸式应用和 Android 应用。M6 真机工作需要硬件。路线为 Arch Linux ARM，先原厂内核、后主线驱动（见 [ROADMAP.md](ROADMAP.md)）。**
>
> 2026-12-11 时的状态是：只读固件分析基本完成。

## 设备结构

PICO Space Pro 由头显和计算盒两部分组成，用线缆连接。头显只有屏幕、摄像头和传感器；计算盒里有**两颗**应用处理器：

| 处理器 | 系统 | 职责 |
|---|---|---|
| 高通 `canoe` SoC（主板代号 `swan`） | Android 16 / Linux 6.12 | 应用、渲染、网络、存储、电源 |
| 字节跳动 **Vivian** ASIC（8 × A55 + NPU/ISP/DPU） | Linux 5.10 / GNU 用户空间 | 14 路摄像头、SLAM、手势与眼动追踪、透视、头显显示链路 |

<p align="center"><b>⬇ PICO Space Linux ⬇</b></p>

| 处理器 | 系统 | 职责 |
|---|---|---|
| 高通 `canoe` SoC | **Arch Linux ARM**（systemd）+ 原厂 GKI 6.12.58 内核与 vendor 模块，以后换主线内核；Android 保留为回退 | 自制 initramfs 引导和回退；`pico-copro` 兼容库与 Vivian 通信；Monado 提供 OpenXR；之上是合成器和应用 |
| 字节跳动 **Vivian** ASIC | 不变：原厂 Linux 5.10 固件，当作黑盒 | 职责不变，经 LiteRPC / LiteQueue 向 Linux 提供位姿、传感器数据和显示控制 |

> 目前在 QEMU 和模拟数据上验证，真机要等 bootloader 解锁。

两者通过 PCIe 连接。所以 Linux 移植的主目标是**高通 SoC**，而追踪和显示要通过和 Vivian 通信来实现。详见 [docs/hardware/device-architecture.md](docs/hardware/device-architecture.md)。

## 目前进度

- [x] 通过(AmeChanRain/pico_ota_checker)这个项目获取官方完整 OTA 包 SpaceOS 6.3.1（`b19307`，Android 16），已校验 MD5 和 SHA-256：[manifests/](manifests/)
- [x] 只读解析 payload 分区清单（63 个分区）：[docs/firmware/6.3.1-b19307.md](docs/firmware/6.3.1-b19307.md)
- [x] 解包全部分区，识别内核、设备树、系统属性、驱动和服务：[analysis/](analysis/README.md)
- [x] 发现 Vivian 协处理器及其完整的 Linux 系统：[分析结论](analysis/reports/6.3.1-b19307/README.md)
- [ ] 确认 SoC 商品名和上游 Linux 支持，完善硬件支持矩阵：[docs/hardware/support-matrix.md](docs/hardware/support-matrix.md)
- [x] 梳理高通与 Vivian 之间的 `copro` 协议架构：[docs/protocol/copro.md](docs/protocol/copro.md)
- [x] 还原 copro 协议栈各层格式，写出 Linux 侧兼容库，与原厂库差分测试一致：[lib/pico-copro/](lib/pico-copro/)
- [x] Arch Linux ARM rootfs 与 initramfs，可复现构建，QEMU 中 17 个启动场景通过（待真机）：[stages/stageA/](stages/stageA/README.md)
- [x] Monado `pico_swan` 驱动，头部追踪按原厂算法实现，模拟数据上通过：[monado/pico-swan/](monado/pico-swan/README.md)
- [ ] 在 QEMU 中模拟 Vivian、自写 copro 驱动：模拟 Vivian 在 [stages/stageB/](stages/stageB/)；自写驱动 B1–B5 在 QEMU 里与原厂模块对照 27/27 一致，B6、B8 在 2026-12-11 停下，代码归档在分支 `later/stage-b-c`
- [x] Wayland 合成器会话（sway + Monado 显示输出），QEMU 中窗口上屏和 DRM 租约上屏都有像素断言（待真机）：[compositor/](compositor/README.md)
- [x] 模拟环境里从启动到显示的全链路一次跑通：`psl` 虚拟设备 → 模拟 Vivian → copro 驱动 → Monado → 合成器 → 截屏像素断言。用的是主线 6.12.58 的 `emu` 内核变体加自写驱动（源码在分支 `later/stage-b-c`），不是原厂内核加原厂模块；只测了 bypass 链路模式和窗口上屏（2026-12-11 的自测基线；之后的显示测试见下一条）：[devtools/](devtools/README.md)
- [x] 模拟器里的显示链路：M1 Bypass、M2 DPU（DFS 实验格式）、M3 MR 透视，`psl displaytest` 在窗口和 DRM 租约两条路径上通过。合成测试，格式是本项目的约定，原厂兼容性待真机：见 [ROADMAP](ROADMAP.md) 的「当前重点」
- [x] M4 空间输入的录制回放：[simulator/](simulator/README.md)；M5 空间桌面：[desktop/](desktop/README.md)
- [x] 空间外壳：看着、捏一下来操作，也能直接用指尖按。有程序坞、主页、窗口条、控制中心、任务中心、通知中心、设置和能打拼音的屏幕键盘，四周可以换成湖边、云海、夜空、摄影棚，走远了自动露出真的房间。有平行空间、组合窗口、锁屏、首次设置（带眼睛的校准）和教程。照原厂系统的用户空间做，代码和图标自己写：[规则](desktop/docs/05-shell.md)、[结果和限制](desktop/README.md)（§9）
- [x] Mac 原生 QEMU 的交互式模拟器（快速和完整模式），本地构建和回归不再需要 Docker（M5.5–M5.9；释放鼠标靠 QEMU Cocoa，未经真人试）：[simulator/interactive/](simulator/interactive/README.md)、[M5.9 结果](docs/simulator/m59-results.md)
- [x] macOS 虚拟 GPU 研究（Venus，可选，默认仍是 Lavapipe）和模型性能优化（M5.10、M5.11）：[M5.10 结果](docs/simulator/gpu-m510-results.md)、[M5.11 结果](docs/simulator/m511-results.md)
- [x] SwiftUI 管理界面 PSLSim（M5.12）：2026-12-17 界面实际点过一遍，几项键鼠释放没实测：[simulator/macos-app/](simulator/macos-app/README.md)

完整路线见 [ROADMAP.md](ROADMAP.md)。工作记录见 [docs/research-log/](docs/research-log/)（记到 2026-12-13）；之后的结果记在各里程碑的文档里，例如 [docs/simulator/](docs/simulator/) 和 [B18 计划](stages/stageB/docs/b18-mr-plan.md)。

## 运行截图

**空间外壳（2026-12-25）。** 看着东西捏手指：主页、程序坞、控制中心、任务中心、通知中心、键盘都是系统自己画的，窗口里是普通的 Linux 应用。这张是快速模式里 Monado 合成出来的左眼，裁出中间一块，横向拉开到戴上时看到的比例（链路上的画面左右是压窄的）。功能和操作见 [desktop/README.md 第 9 节](desktop/README.md)。

```bash
tools/workspace.py psl simulator start
```

<p align="center"><img src="docs/images/shell-control.png" width="560" alt="空间外壳：前面是控制中心，后面的文件管理器窗口和程序坞变得半透明"></p>

四周可以换成一片风景，转头显上的旋钮从正前方慢慢张开。屏幕键盘能打拼音。这两张是[调试模式](desktop/README.md#93-改界面)的画面：湖边张开了一半，外面是一间画出来的房间；终端里正在打“你好世界”。

<p align="center"><img src="docs/images/shell-scenery.png" width="640" alt="湖边的风景从正前方张开了一半，四边是房间的墙，前面是文件管理器的窗口和程序坞"></p>

<p align="center"><img src="docs/images/shell-typing.png" width="520" alt="终端的窗口，下面是屏幕键盘，键盘上面一行小字是拼音 ni hao shi jie，拼音下面一排是候选的词，第一个是“你好世界”"></p>

应用可以分到几个平行空间里，两三个窗口也能组合在一起。设了密码，开机先开锁；第一次用，先走一遍首次设置（模拟器平时跳过它，要看就在启动命令后面加 `--setup`）。这四张也是调试模式的画面。

| 平行空间 | 组合窗口 |
|---|---|
| <img src="docs/images/shell-spaces.png" width="420" alt="湖边的风景前面是平行空间的面板，一排四个空间和一个加号，空间里有开着的应用的图标"> | <img src="docs/images/shell-group.png" width="420" alt="云海前面两个窗口并排，左边是终端，右边是文件管理器，下面只有一条窗口条，上面有两个应用的图标"> |
| **锁屏** | **首次设置** |
| <img src="docs/images/shell-pin.png" width="420" alt="湖边的风景前面只有数字盘，上面写着输入锁屏密码，四个圆点亮了两个"> | <img src="docs/images/shell-setup.png" width="420" alt="首次设置的第一页，写着你好和选择语言，两个按钮是中文和 English"> |

下面三张是 2026-12-14 在 Mac（Apple M4）的原生 QEMU 里截的，用的是模拟设备，不是真机，界面是空间外壳之前的。现在默认先出现主页，应用从主页打开；要得到图里的三个窗口，在下面的命令后面加 `--classic`。客体是本仓库构建的 Arch Linux ARM 空间桌面，窗口里是桌面自带的测试页、终端和文件管理器。

**快速模式：空间桌面。** 浏览器、终端和文件管理器作为三维空间里的窗口，由 Monado 渲染出左右两眼的画面。鼠标转头，WASD 移动，这张是往前走了大约 0.8 米之后截的。

```bash
tools/workspace.py psl simulator start
```

<p align="center"><img src="docs/images/sim-fast-desktop.png" width="600" alt="快速模式：空间桌面的左右眼画面，上面是浏览器，下面是终端和文件管理器"></p>

**完整模式，MR 链路。** 桌面的输出经过模拟的 Vivian 设备模型，和虚拟房间的相机画面按透明度混合，再送到左右眼。

```bash
tools/workspace.py psl simulator start --mode full --link mr
```

<p align="center"><img src="docs/images/sim-full-mr-eyes.png" width="600" alt="完整模式 MR 链路：左右眼里，桌面窗口叠在相机拍到的房间上"></p>

**完整模式，DPU 链路。** Monado 按 DFS 实验格式编码输出，Vivian 模型解码，每眼重建为 3552×3840。画面在面板上是横着的，因为按 AP 侧的推测，面板相对画面转了 90 度，方向还要真机确认（见 [B15 比对](stages/stageB/docs/b15-comparison.md)）。

```bash
tools/workspace.py psl simulator start --mode full --link dpu
```

<p align="center"><img src="docs/images/sim-full-dpu-eyes.png" width="600" alt="完整模式 DPU 链路：模型解码后的左右眼画面，画面相对面板转了 90 度"></p>

只想看界面、改界面时用调试模式：只启动 Arch 和用户空间，开一个窗口，鼠标当眼睛和手，改了代码自动换上。

```bash
tools/workspace.py psl simulator debug
```

<p align="center"><img src="docs/images/shell-debug.png" width="620" alt="调试模式的窗口：文件管理器的窗口在正前方，鼠标指着程序坞上的终端，它亮起了一圈蓝边"></p>

怎么操作、各模式的帧率和延迟，见 [simulator/interactive/README.md](simulator/interactive/README.md)。图形界面 PSLSim 见 [simulator/macos-app/README.md](simulator/macos-app/README.md)（2026-12-17 实际点过一遍，几项键鼠释放没实测），它和启动器之间的约定见 [前端控制接口](docs/simulator/gui-control.md)。选用 Venus（`--gpu venus`）时的帧率见 [M5.11 结果](docs/simulator/m511-results.md) 第 12 节。

## 仓库结构

```
analysis/      固件分析区：可复现脚本 + 生成的报告
research/      逆向笔记与分析脚本
lib/           pico-copro：Linux 侧 copro 兼容库
stages/        各阶段的构建、测试与验证记录（stageA、stageB、hybris）
devtools/      psl 开发工具：SDK、虚拟设备、部署调试、打包
docs/          文档：固件、硬件、协议、模拟器（docs/simulator/）、CI 和工作区说明、研究日志
tools/         自研分析工具（MIT）
manifests/     固件校验清单（只有哈希，不含固件）
kernel/        占位（阶段 A 用原厂内核；emu 内核由 stages/stageB 构建，见 kernel/README.md）
drivers/       占位（自写驱动在分支 later/stage-b-c，见 drivers/README.md）
rootfs/        占位（RootFS 在 stages/stageA/，见 rootfs/README.md）
monado/        OpenXR Runtime 集成：pico-swan 驱动
compositor/    合成器会话与显示链路：sway、Monado 显示输出、QEMU 出图测试
desktop/       空间桌面（M5）：psl-desktop、空间窗口、空间外壳（主页、程序坞、控制中心、键盘）
simulator/     模拟器：M4 空间输入、交互式模拟器（M5.5–M5.6）、PSLSim 应用（M5.12）、GPU 研究
tests/         tools/workspace.py 的单元测试（各模块的测试在各自目录）
```

只在主仓库编辑源码。从仓库根运行 `tools/workspace.py psl doctor` 检查环境。目录分工、构建入口和迁移说明见 [工作区指南](docs/workspace.md)。
CI 工作流做什么、怎么本地复现，见 [docs/ci.md](docs/ci.md)。

## 工具

```bash
# 只读查看 OTA 包的元数据和分区清单（不解包）
python3 tools/ota_inspect.py path/to/ota.zip
python3 tools/ota_inspect.py path/to/ota.zip --markdown
```

更多见 [tools/README.md](tools/README.md)。

## 参考项目

- [Holo Core / SteamOS](docs/references/holo-core-steamos.md)：Valve 为骁龙 XR 头显 Steam Frame 做的 ARM64 Linux 系统，后续可能作为本项目的系统底层参考。
- [Monado](https://monado.freedesktop.org/)、[postmarketOS](https://postmarketos.org/)、[Asahi Linux](https://asahilinux.org/)、[Mesa](https://mesa3d.org/)

## 原则

1. **先只读，后动手**：所有分析先在镜像副本上进行；确认有可靠的恢复手段之前，不对实体设备做任何写入。
2. **复用开源组件**：不从零写内核，优先 postmarketOS、Monado、Mesa 等已有成果。
3. **温控先于佩戴**：没有可靠的温控和电源管理，不做佩戴测试。

## 许可证

本仓库中自研的工具和文档使用 [MIT](LICENSE)。内核修改及第三方组件遵循各自原有的许可证。
