# 路线图

只列要做的事，不设时间。勾选状态以 [GitHub Issues](https://github.com/ZicanC/pico-space-linux/issues) 为准。（2026-12-15 注：Issues 只有早期的 11 条（固件分析、RootFS 测试环境、基础层边界等），M1–M8 没有对应的 issue，下面的勾选是在本文件里直接改的；以哪边为准由维护者决定。）

## 目标

做 PICO Space Pro 的 "Holo Core"：一层开源、可复现、给开发者用的 Linux 基础系统。用户空间采用 **Arch Linux ARM**；内核**先用原厂内核，后迁移到主线**。

| 本项目提供（基础层） | 可由上层开发者替换或扩展 |
|---|---|
| 内核与板级支持（设备树、配置、补丁） | 发行版与软件包选择 |
| 固件加载与 Vivian 协处理器驱动 | 空间桌面 / 合成器 |
| 标准接口：DRM/KMS、V4L2、IIO、输入、电源、温控 | XR 应用 |
| OpenXR Runtime（Monado 驱动） | 游戏与内容 |
| 基础 ARM64 RootFS 与镜像构建工具 | |
| 刷写、恢复工具和开发者文档 | |

## 架构上的关键点

固件分析发现，swanbox 里除了高通 SoC，还有一颗字节跳动 Vivian 协处理器负责全部摄像头、追踪和头显显示链路，它自己跑一套 Linux。所以基础层有两条路：

1. **把 Vivian 当黑盒**：继续运行原厂 Vivian 固件，在高通侧的 Linux 上重新实现 `copro_*` 驱动和通信协议，拿到位姿和透视画面。工作量最小，最先尝试。
2. **接管 Vivian**：给 Vivian 也换成开源系统。受安全启动和防回滚限制，可行性很低，只作为远期研究。

## 总体路线

| 阶段 | 内容 |
|---|---|
| **A** | 原厂内核 + Arch 用户空间（类似 Halium / Droidian 的做法） |
| **B** | 逐层把 copro 协议栈换成自己写的主线风格驱动（仍跑在原厂内核上） |
| **C** | 迁移到主线内核（需要 canoe 的主线支持就绪） |

整体原则：

- 每一步都先保证能退回原厂系统。
- 不发布原厂固件、密钥和专有代码。

## 交付里程碑 M1–M8

阶段 A–C 描述内核和驱动的迁移路线，M1–M8 描述用户和开发者能实际验证的功能。长期维护两个可独立使用的成果：

- **PICO Space Linux** 在真机上运行，提供 Linux 基础系统、可替换的参考空间桌面和可恢复的发行镜像。
- **PICO Space Simulator** 在电脑上运行，用于无真机开发、故障复现和自动化回归。真机可用后，继续用实测结果校正模型。

| 里程碑 | 交付目标 | 验收标准 |
|---|---|---|
| **M1** | Bypass 双目显示（B11–B14） | 窗口和 DRM 租约均能将同一帧的 AP 输出、开屏 RPC、模型输入和左右眼输出对齐，并检出断链、重放、丢帧和错眼 |
| **M2** | DPU Mode 与 DFS 编解码（B15–B17） | Monado 输出 4160×2176 链路帧，独立解码器重建每眼 3552×3840 图像。两条上屏路径均按区域检查误差并检出错误元数据 |
| **M3** | MR 透视与显示处理（扩展 B18） | 透明背景的 OpenXR 应用能同时显示相机画面和虚拟窗口。相机断流、刷新率切换和服务重启后能恢复 |
| **M4** | Vivian 空间感知与交互模拟（扩展 B8） | 在同一虚拟房间内移动头显、注视和抓取物体，回放相同轨迹可复现位姿、传感器和交互事件 |
| **M5** | Linux 空间桌面（扩展 A5、A6） | 同时运行浏览器、终端和文件管理器，能在空间中操作多个窗口，重启会话后恢复布局 |
| **M5.5** | 原生 QEMU 快速模式（完成；释放鼠标靠 QEMU Cocoa，未经真人试） | 在 Mac 上一条命令启动 Linux 空间桌面，用鼠标键盘控制视角和窗口，能退出和重新启动 |
| **M5.6** | 原生 QEMU 完整模式 | 在 macOS 版 QEMU 中运行 Vivian 模型，同一次启动中对照 AP 输出与左右眼画面，分别验证 Bypass、DPU 和 MR |
| **M5.7** | Linux 构建虚拟机 | 在 Mac 上从校验过的基础镜像初始化 Arch Linux ARM，构建一个软件包并交给设备虚拟机安装验证 |
| **M5.8** | 迁移本地构建与测试 | 用构建虚拟机重建系统、SDK 和交互组件，在原生设备虚拟机中复跑现有测试并与迁移前对照 |
| **M5.9** | 无 Docker 全量验收 | 在没有 Docker 和旧构建缓存的 Mac 环境中，从干净检出完成构建、两种模式启动和全量回归 |
| **M5.10** | macOS 虚拟 GPU 加速研究 | 用 Vulkan 样例和 Monado 验证候选路径，记录 Apple GPU 执行证据、兼容性、性能与限制 |
| **M5.11** | DFS 与 MR 性能优化 | 同场景对比优化前后的双眼输出帧率、延迟和丢帧，保留图像正确性检查 |
| **M5.12** | SwiftUI 模拟器管理界面 | 从图形界面启动和停止设备、切换预览、操作空间桌面并查看性能 |
| **M6** | 真机启动与验证（阶段 0、A、B19） | 真机从 Arch Shell 逐步跑到双目 OpenXR、MR 和空间桌面，逐项记录硬件支持范围并验证可恢复到原厂系统 |
| **M7** | 主线 Linux 迁移（阶段 C） | 在主线内核上复测启动、图形、追踪、外设和休眠唤醒，列明仍需的固件、专有组件和补丁 |
| **M8** | 可日常使用的发行版 | 在支持的设备上验证安装、更新、回滚和恢复，发布可复现镜像、软件包、SDK、模拟器及文档，并满足下方版本门槛 |

### M2 之后的并行开发

M2 完成后，**M3、M4、M5 并行推进**。先约定帧号、时间戳和空间坐标系，让同一段录制输入可以复现相机画面、头部运动和窗口交互。桌面可先使用合成位姿和鼠标键盘，随后接入手势和眼动。

- **M3 · MR 显示**。接入虚拟 RGB 摄像头，完成相机标定、几何变换和透视重投影，再验证 Alpha 传输与混合。逐项加入色差校正（CAC）、亮度均匀性补偿（OUC）、Gamma、色调映射和 3D LUT。用虚拟时钟验证 VSYNC、72/90 Hz 切换与掉帧恢复，另行报告实际吞吐和延迟。
- **M4 · 空间模拟**。构建带真实尺寸、深度和平面网格的虚拟房间，用鼠标、键盘或手柄驱动虚拟头显。按需提供 6DoF、IMU、多路相机、SLAM 轨迹回放、注视点、手部骨骼、控制器输入与震动、动态 IPD。覆盖温度事件、降频响应、断连和休眠唤醒。优先模拟应用能观察到的行为。
- **M5 · 空间桌面**。将 Wayland 二维窗口放进三维空间，支持拖动、缩放、固定、多虚拟显示器和布局持久化。补齐启动器、虚拟键盘、蓝牙外设、手势与眼动、设置和通知。分别验证 Linux 原生应用和 Android 兼容层。
  - **空间外壳**（2026-12-22 起）。功能、操作和布局照原厂系统的用户空间，代码和图标自己写。第一批做完了：看着捏一下来操作，程序坞、主页、窗口条、控制中心、任务中心、通知中心、电源、屏幕键盘，界面和应用默认是中文，见 [desktop/README.md](desktop/README.md) §9。第二批也做完了：直接用指尖碰、两只手缩放、淡入淡出、设置应用、中文输入、虚拟环境、走远了露出房间、整个视野的截屏。第三批也做完了：平行空间、组合窗口、锁屏、首次设置和眼睛的校准、教程。第四批（2026-12-25）把和原厂系统不一样的小地方改过来了：窗口跟着手走的办法、面板后面的窗口变成半透明、窗口条、键盘、设置、应用的对话框等。沉浸式应用、Android 应用和外壳共存先不做。分批的表和还不一样的地方在 [05-shell.md](desktop/docs/05-shell.md) 第 11 节。
  - **模拟器的调试模式**（2026-12-22）。`tools/workspace.py psl simulator debug` 只启动 Arch 和用户空间，开一个窗口直接看界面，鼠标当眼睛和手，改了代码几秒后自动换上。PSLSim 里也有。见[调试模式](simulator/interactive/README.md#调试模式)。

### M5.5 · 交互式模拟器快速模式

**状态（2026-12-15）：完成，验收的四步在快速和完整模式上都做到了**，见 [交互式模拟器的对照表](simulator/interactive/README.md)（“对照验收步骤”）。只有“释放鼠标回到 macOS”没有真人试过（靠 QEMU Cocoa 自己的 Ctrl+Option+G，自测都是无窗口的；M5.6 也是同一步，同样处理）；PSLSim 的「对照验收步骤」里也有这一项。

快速模式已有初版。仓库根目录运行 `tools/workspace.py psl simulator start` 打开 Cocoa 窗口，运行 `tools/workspace.py psl simulator smoke` 做无窗口自测。客体程序（copro-sim、垫片、输入桥）源码变了之后，默认在 Builder VM 里重编（`simulator/interactive/build-guest.sh`，`48a8ccd`），需要先 `psl builder init` 一次，整个启动过程不再调用 Docker；设 `PSL_GUEST_BUILD=docker` 时仍用原来的容器。

把 [M4 空间输入](simulator/README.md)、[M5 空间桌面](desktop/README.md) 和 [Vivian 显示模型](stages/stageB/docs/display-plan.md) 接到同一个可持续操作的会话里。先用快速模式打通实时交互，再接入完整模式。保留现有无窗口自动化测试和按帧回放，方便复现交互中发现的问题。

| 模式 | 启动命令与状态 | 输入与显示路径 |
|---|---|---|
| 快速预览 | 已有 `psl simulator start --mode fast` | 鼠标键盘驱动模拟位姿，经 copro-sim 送入 Monado。Mac 窗口持续显示虚拟显卡的低分辨率输出 |
| 完整设备模拟 | 已有 `psl simulator start --mode full --link bypass\|dpu\|mr`（`e5ea6b4`） | 输入经 Vivian PCIe 模型、Linux copro 驱动和 Monado 进入空间桌面。桌面合成帧经 Vivian 显示模型送到左右眼预览。`--display cocoa` 或 `--display none` 选择窗口或无窗口运行，`--accel hvf\|tcg` 选择加速方式，`--no-tap` 模拟模型不接取帧 |

**交互验收步骤（M5.5–M5.6）**

1. **启动和退出**。从 Mac 启动 QEMU，自动进入 Arch Linux ARM 空间桌面，持续显示浏览器、终端和文件管理器（2026-12-22 起默认是空间外壳：先出现主页，应用从主页打开。三个窗口的桌面用 `start --classic`）。关闭会话后释放输入和模拟器资源，可再次启动。
2. **实时操作**。鼠标转头，WASD 移动，Q/E 升降。能在视角控制和应用输入之间切换，选中并拖动窗口、在终端输入文字，释放鼠标后回到 macOS。
3. **核对显示链路**。完整模式先验收 Bypass，再分别验证 M2 的 DPU 和 M3 的 MR。支持切换 AP 输出、左眼、右眼和双眼并排预览。以帧号关联输入和面板画面，断开模型时明确提示面板无输出。
4. **记录性能和回归结果**。快速模式从 1280×720 试起，完整模式保留各链路原始分辨率。分别报告启动耗时、实测帧率、输入到画面更新的延迟和丢帧数。回放同一段操作，复核窗口位置与交互事件。标称刷新率和实测帧率分开记录。

### M5.6–M5.9 · 本地开发迁移到 macOS 原生 QEMU

目标是让本地构建、交互和测试都能脱离 Docker Desktop。macOS 直接启动两类并列的 ARM64 虚拟机，按需运行，无需嵌套虚拟化。已有镜像时可单独启动设备虚拟机。Docker 保留为可选 CI 后端。

```text
macOS 宿主机 · psl
├── 原生 QEMU · Builder VM（Arch Linux ARM）
│   └── 编译内核、驱动、SDK、软件包和 RootFS，运行 Linux 单元测试
└── 原生 QEMU · Device VM（PICO Space Linux）
    └── 加载构建产物，运行 Monado、空间桌面、设备模拟和端到端测试
```

宿主机管理源码、构建产物和测试报告。Builder VM 通过共享目录接收源码并导出带版本及校验值的内核、initramfs、镜像和软件包。Device VM 校验后加载，使用独立写入层保存测试期间的修改。macOS 版 QEMU 由宿主机原生构建。交互运行优先用 HVF 加速 CPU，依赖确定性执行或指令计数的测试保留原生 TCG 路径。图形初期沿用软件渲染，Apple GPU 加速单独评估（M5.10 已评估：Venus 路线可选，默认仍是 Lavapipe）。

#### M5.6 · 移植 Vivian 模型并接通完整模式

**状态（2026-12-13）：三项都完成。** QEMU 11.1.4 按 sha256 和签名固定（`qemu/VERSION`），`build-qemu-macos.py` 原生构建并核对 `vivian-ep` 可用；Linux 专用接口、errno、HVF 内存对齐和 MSI 中断的核对见 [m56-macos-qemu.md](stages/stageB/docs/m56-macos-qemu.md)（`e5ea6b4`）。`qemu/MODEL_VERSION` 已按 M5.10、M5.11 改过的模型重新生成，记下原生构建的二进制，`model-version.sh --check` 通过（`4334d8d`）；之后 M5.11 每一轮都重新生成过，现在是 `m511e`（`069fdf4`）。完整模式三条链路在 M5.9 无 Docker 回归里全部通过。第 2 项：五个方面在 HVF 和原生 TCG 下都在客体里实测过，对照表见 m56-macos-qemu.md 的"HVF 与 TCG 对照"。TCG 下完整模式原来起不来（`-M virt` 分不出 Vivian 驱动要的 32 个 MSI 向量），现在也用 GICv3 加 ITS；客体里的追踪回放在两种加速下都通过，输入摘要相同。TCG 下完整模式只有约 0.1 帧/秒；预览切换检查改成等到新的一帧再截图后，完整模式 Bypass 在 TCG 和 HVF 下都全部通过。

- [x] 固定 QEMU 源码版本和 [Vivian 设备模型](stages/stageB/qemu/overlay/hw/misc/vivian/)，提供 macOS 构建配方，核对 Linux 专用 API、共享内存、文件访问及中断处理。验证定制的 `qemu-system-aarch64` 能加载 `vivian-ep`。
- [x] 分别用 HVF 和 TCG 检查 PCIe 枚举、中断、LiteRPC、LiteQueue 与追踪回放。对照现有 Linux QEMU 测试结果，记录平台差异。
- [x] 在同一次设备启动中接通键鼠输入、Vivian、Linux copro 驱动、Monado 和空间桌面，完成上面的完整模式显示验收。记录各模式的性能和限制。

#### M5.7 · 建立 Builder VM

**状态（2026-12-13）：完成**（`5756b98`，见 [builder-vm.md](devtools/docs/builder-vm.md)）。`psl builder init` 不用 Docker，基础镜像按 sha256 和签名固定，全部包按 `packages.lock` 离线安装；启动、停止、重建和三个共享目录已实现，重建后产物 sha256 不变，psl-copro-sim 跑通构建、导出、校验，并在设备虚拟机里安装核对。Arch Linux ARM 没有历史快照，镜像站换版本后只能用本机留存的包文件，或用 `psl builder lock` 换新锁。

- [x] 提供无需 Docker 的初始化流程，固定 Arch Linux ARM 基础镜像、校验值、软件源和工具链版本。配置 GCC、LLVM、pacman、makepkg 及 ext4、EROFS 镜像工具。
- [x] 实现启动、停止、重建和共享目录管理。验证重启后能复用缓存，清空缓存后仍能从固定输入构建。用一个软件包跑通构建、导出、校验和安装。

#### M5.8 · 迁移构建与测试脚本

**状态（2026-12-14）：三项都完成。** 内核与 Vivian 驱动、阶段 A rootfs 和 initramfs、SDK 根、Monado、合成器和桌面的包与 rootfs、交互客体程序默认都在 Builder VM 里构建，设备测试在原生 QEMU 的设备虚拟机里跑，`psl doctor` 在原生后端下不要求 Docker（`48a8ccd`、`0d788ed`、`369da7e`、`354eca2`）；M5.9 从干净检出构建 16 步、回归 22 步通过，Docker 调用 0 次。原来仍只走 Docker 的 `psl sdk build --relock` 和 monado/pico-swan 的独立驱动测试，2026-12-14 起也在 Builder VM 里跑：relock 在 SDK 底座上原样运行 `build-sdk.sh relock`，约 7 秒，输入没变时锁文件逐字节不变；`psl monado test` 在 SDK 根里原样运行 `monado-pico/docker/` 的脚本，从零编译加全部测试 173 秒，ctest 23/23，两种配置 2423/2405 个断言，和 Docker 的结果相同。两项都在禁用 Docker 时跑过，调用 0 次。所以本地的默认路径（`psl build system`、`psl test all`、`psl sdk build [--relock]`、`psl monado test`）都不用 Docker。当时还直接调用 Docker 的几个可选工具（不在默认构建和回归里），同一天也逐个处理了，都在禁用 Docker 时跑过，调用 0 次：monado-service 的冒烟（`run-sim.sh` 的 service 部分和 `run-service.sh`）在 SDK 根里跑，`psl monado test --sim --service` 增量 63 秒通过。原来说 SDK 根里没有 Vulkan 驱动是错的：SDK 根建在阶段 A 的 rootfs 上，里面本来就有 vulkan-swrast（lavapipe），SDK 的锁不用改。M4 的 `simulator/tests/run.sh` 默认经新的 `psl monado replay` 在 SDK 根里跑，151 秒 `M4 replay: ALL OK`（SDK 根没有 clang，“换编译器再回放”一项换成 gcc -O0）；`simulator/tests/qemu/run-qemu.sh` 的准备和对照在 SDK 根里、QEMU 在宿主上原生运行（TCG），sim-window 384 秒 `ALL OK`；provision 的 `lp-crosscheck.sh`（35 项，14 秒）、`qemu-e2e.sh`（49 项，102 秒）和 `run-all.sh` 换成 Builder VM 加宿主 QEMU；`run-vivian.sh`、`repeat-vivian.sh`、`build-monado-pkg.sh` 退役，默认只打印替代命令（`psl simtest --backend vivian-qemu`、`psl build system --only compositor-pkgs`）。原来的容器路径用 `PSL_SIM_RUNNER=docker`、`PSL_PROVISION_RUNNER=docker` 还能选。同一天把剩下直接调用 Docker 的地方（`.github/` 之外）逐个处理完，都在禁用 Docker 时跑过，调用 0 次（分类表见 [CI 文档](docs/ci.md)“本地还调用 Docker 的地方”）：改成不用 Docker 的有 `psl install` 生成空白 var/home/meta 镜像（默认宿主的 e2fsprogs 1.47.4，不行时 Builder VM；同一版本在 macOS 和 Linux 上只差超级块里的目录哈希符号和写入统计，生成后统一改写（目录哈希取 Linux arm64 的无符号，写入统计清零），宿主和 Builder VM 的镜像逐字节相同，完整大小的模拟设备上不给镜像装、还原都通过，读回的分区和镜像逐字节相同）、`devtools/base/tests/` 和 `psl image build --from-repo`（基础层 5 个默认阶段和镜像启动通过）、`run-runtime-check.py`（82 项；阶段 A 的 rootfs 预装了合成器的 monado-pico，先换装成 psl-local 的构建再测）、`build-semantics.sh`（顺带修了 Builder VM 后端中断 `psl pkg build` 后虚拟机里的作业还在跑）、compositor 和 desktop 的 `relock.sh`（包条目与入库的相同；desktop 入库锁的 `#base-packages` 行因合成器 rootfs 的包集合变了而过时）、hybris 的 QEMU 测试（40 个结果和 Docker 的记录相比只差进程号和 install 一行的说明）、`make-virt-dtb.sh -P`（DTB 与容器里生成的逐字节相同）；阶段 B 按 Docker 卷和容器做的研究、旧 QEMU 脚本默认只打印原生的对应（`build-qemu-macos.py`、`test/run-native.py`、`psl build system`），`PSL_STAGEB_RUNNER=docker` 才运行（SERVICES 主机单测 svc-unit 和一部分只经 `drun` 的旧构建、测试没有原生的对应）；`devtools/sdk/tests/` 的四个容器测试和 `stages/stageB/docker/` 测的就是 Docker 镜像，保留并标明。仍只走 Docker 的是 `lib/pico-copro/difftest/difftest.sh`（要约 14 GB 用户自己解包的原厂分区，原因见它的 README）和 hybris 的包、原厂镜像生成（原厂文件树在 WORK 之外，产物已由阶段 A 按 sha256 锁定），都不在默认构建和回归里（2026-12-15 补记：阶段 A 只在本地用的 `stock-dryrun.sh`、`probe-mkinitcpio.sh` 也还用 Docker，见 [CI 文档](docs/ci.md)的分类表）。CI 仍用 Docker 后端。`simulator/tests/qemu/run-qemu.sh sim-lease` 在默认的 builder 方式下禁用 Docker 复跑，约 7 分钟 `ALL OK`。第 3 项已对照的：内核、阶段 A 镜像、基础仓库、SDK、合成器和桌面的产物，simtest 回放和 displaytest Bypass 窗口路径的协议记录与图像，差异都写了原因和复现命令。2026-12-14 补上剩下的：交互客体程序、psl-vst-ap、DFS 参考解码器在 Builder VM 和 Docker 里各编一份，二进制因工具链不同而不同，功能对照一致；displaytest 的租约、DPU 窗口、DPU 租约、MR 窗口、MR 租约五条路径，原生和 Docker 运行器都全部通过，检查点结论逐项相同，和迁移前的 Docker 记录相比结论也相同。对照中找到一处平台差异：gcc 默认把乘加融合成 FMA，macOS 的 clang 不跨语句融合，MR 相机重投影和 3D LUT 因此舍入不同，少数眼像素取到相邻的相机像素。这两段现在关掉融合，模型重建、MODEL_VERSION 重新生成后复跑，输入、相机帧和位姿都相同时两个运行器的眼输出逐字节相同（198/198、146/146，修之前各有 12、16 个不同）。详见 [M5.8 对照](docs/simulator/m58-comparison.md)。

- [x] 逐项迁移内核与 Vivian 驱动、RootFS、initramfs、SDK、Monado、合成器、桌面及交互输入程序。优先移除快速模式缓存失效时对 `monado-pico-build` 容器的依赖。
- [x] 由宿主机调度两台虚拟机。Linux 编译与单元测试在 Builder VM 运行，设备测试在 Device VM 运行。迁移 `psl doctor` 的依赖检查，原生后端不要求 Docker。
- [x] 保留原有测试判据，逐项比较产物清单、校验值、协议记录和图像结果。无法逐字节复现的差异要有解释和复现步骤。

#### M5.9 · 无 Docker 全量回归

**2026-12-13：M5.9 完成。从干净检出开始，在同一个提交 `3536be1` 上构建 16 步、回归 22 步全部一次通过，Docker 调用 0 次，跳过项 0。** 之前在 `a520b66` 上的一轮里，compositor 的 nopatch 场景截到全黑画面（截屏前只固定等 3 秒，`47c0b10` 改成等到画面非黑再截，判据不变）；模拟器 6 步的客体也都没有正常关机，是启动器超时后结束 QEMU（`0d29016` 修 QMP 连接没关掉，`3536be1` 给阶段 B 内核补电源键驱动）。最终一轮之后又修了启动器的一处测量竞态（`211a814`）和快速模式关机要 36 秒的问题（`5eb6f98`），补跑模拟器 6 步全部通过，两种模式都在关机请求后约 2 秒退出。前两轮漏掉的 DPU 参考解码器对照现在单列成一项，两条路径都通过。默认的 Lavapipe 路径按原来的严格判据判。本机仍装着 Docker，回归时 PATH 最前面放一个替身，`DOCKER_HOST` 也指向不存在的套接字；代码里没有绕过这两处的调用方式。原生 QEMU 是本地默认后端，Docker 只作为 CI 的可选后端。验收之后：`psl build system` 改成整次只开一次 Builder VM（`f743ef6`），内核构建固定了版本串里的构建计数（`d6b201a`），什么都不改的构建从 275 秒降到 193 秒，产物逐字节相同；回归报告留档后删掉了干净树和旧的参照、测试输出，磁盘可用空间从 19 GB 回到 58 GB。数字和限制见 [M5.9 结果](docs/simulator/m59-results.md)。

- [x] 在未安装 Docker 的环境中，从干净检出和明确列出的输入开始，验证初始化、全量构建、快速与完整模式启动、退出和重启。修改客体源码触发增量编译，确认不会回退调用 Docker。
- [x] 复跑设备模型测试、`psl selftest`、`psl simtest`、`psl displaytest`、合成器与空间桌面回归。覆盖窗口和 DRM 租约、故障注入、录制回放；跳过项单列，不计入通过。
- [x] 记录宿主机资源占用、构建耗时、启动时间、帧率和输入延迟，更新开发文档。全量验收通过后将原生 QEMU 设为本地默认后端。

**命令**（都已实现）

```bash
psl builder init
psl builder start
psl build system
psl simulator start --mode full
psl test all
```

### 模拟器下一阶段优先级（M5.8–M5.12）

Mac 原生 QEMU 已能启动带 Vivian 模型的虚拟设备并运行 Bypass、DPU 和 MR。[M4 Mac 实测](simulator/interactive/README.md)中，完整 DPU 模式下 Monado 每秒合成约 0.84 帧，左右眼每秒输出约 0.79 对（这是 M5.10、M5.11 之前的数；现在的数见下面 M5.10–M5.11 一节）。**M5.10 的 GPU 可行性研究与 M5.8 构建迁移并行启动。** M5.11 可同步测量耗时和改进采样。开发期间按改动范围跑小规模验证，在稳定候选版本上集中跑全量回归。具体命令、对照方法和验收条件见 [模拟器 GPU 加速与回归测试策略](docs/simulator/acceleration-and-testing.md)。

**现状（2026-12-17）：1–4 完成（M5.12 的界面 12-17 实际点过一遍，见下面 M5.12）。**

1. **M5.8–M5.9：解除本地开发对 Docker 的强制依赖。** 保存可复现的 CPU 软件渲染基线，构建迁移完成后独立执行无缓存全量回归，无需等待 GPU 研究。Docker 可保留为 CI 的可选后端。
2. **M5.10：研究 macOS 原生虚拟 GPU 加速。** 先验证 Linux 客体的 Vulkan 工作能否交给 Apple GPU 执行，再评估接入 Monado 的成本和收益。
3. **M5.11：优化 DFS 和 MR 图像处理。** 优先处理实测耗时最高的步骤，在相同画质下提升双眼输出帧率、降低输入延迟。
4. **M5.12：开发 SwiftUI 原生管理界面。** 让用户可以在 Mac 上直接配置、启动、观察和操作虚拟设备。

#### M5.10–M5.11 · GPU 可行性与性能验收

**M5.10 完成（研究里程碑，2026-12-14）。** 两条候选路线都做了：Venus（客体 Mesa Venus → virglrenderer → MoltenVK → Metal）接通了 Monado 和空间桌面；rutabaga / gfxstream 停在跨进程共享图像（导入后读到空白）。Venus 下 `psl displaytest --gpu venus` 的六格全部通过：Bypass 窗口 / 租约、DPU 窗口 / 租约（租约 9/9，`20261215-002434-display`）、MR 窗口 / 租约。性能（窗口路径，交替 3 轮）：M5.10 时眼对吞吐是 Lavapipe 的 4.6–4.8 倍（MR 2.8 倍），输入到画面 P50 约降到三分之一，QEMU 的 CPU 从约 350% 降到约 100%；加上 M5.11 第三、四轮的模型优化后，Venus 上 Bypass 约 57、DPU 约 56（第三轮）、MR 约 30（第四轮）对/秒（3 轮中位数；按平均是约 59、58、30）；升级到 macOS 27.3 后，第五轮量到约 71、60、28（[M5.11 结果](docs/simulator/m511-results.md)第 12 节）。**不是整条链路都在 GPU 上**：窗口内容由 sway 的 pixman（CPU）合成，psl-spaced 经共享内存上传；上屏经 CPU（窗口路径是 Venus WSI 的 GPU 拷贝再加一次 CPU 拷贝到共享内存、再由 sway 合成，租约路径每帧读回到 dumb buffer），再经 virtio-gpu 2D 整帧拷贝（约 55 MB，MR 约 109 MB）交给 Vivian 模型。macOS 宿主没有 dma-buf 和 blob 扫描输出，这几步现在去不掉。其他限制：Apple GPU 执行证据用注入的 Metal 命令缓冲记录代替 Metal System Trace（M5.10 时本机没装 Xcode；12-15 已装，但 `xcode-select` 仍指向命令行工具，没有补录）；窗口路径的共享内存拷贝和租约路径的 dumb 读回都没有单独计时（12-15 注：窗口路径各段后来在同一时钟上量过，见 [Venus 路线记录](docs/simulator/gpu-venus.md) 8.6 的“AP 输出的分解”，真正贵的是模型在全局锁里运行时客体整个停住；租约路径的 dumb 读回仍没有单独计时），链路级性能只测了窗口路径；跨进程共享的交换链只能是单层、无深度的线性图像。Venus 只在显式选用时生效，日常运行和回归仍用 Lavapipe；Venus 的宿主后端、QEMU、客体驱动包和客体内核都在 `psl build system` 里（五步，输入按 `simulator/gpu/venus/host.lock` 和各自的输入记录核对，没变时五步共约 3–6 秒；只在设了 `PSL_VENUS=1` 或以前建过宿主后端的 Mac 上跑）。是否把 Venus 设为某些运行的默认后端不属于 M5.10，按[加速与测试策略](docs/simulator/acceleration-and-testing.md)第 6 节另行决定。

**2026-12-13：M5.11 的分段计时、三项模型优化和正确性复跑已完成。** 同一台 Mac 交替 3 轮共 27 次运行：DPU 的模型耗时 25.2 → 17.4 ms/帧，合成 6.59 → 6.91 帧/秒，输入到画面 P50 279 → 248 ms；Bypass 和 MR 的变化在轮间波动以内。最大的耗时在客体的 Lavapipe 合成（DPU 的 DFS 编码每帧约 51 ms），要靠 GPU 路线解决。最终二进制上 qtest 21/21、六条 displaytest 全部通过，M2 误差不变。详见 [M5.11 结果](docs/simulator/m511-results.md)。

**2026-12-14：M5.11 第二轮，MR 的相机平面和 Alpha 混合。** 相机重投影按列、按行提取（同样的表达式和求和顺序），混合查表，两段按行分给模型里的小线程池（`frame-mr-threads`，默认最多 4 个），输出逐字节不变（qtest 21/21、转写 109/110 相同，余下一份是宿主时钟；13 种 MR 配置在 1–7 个线程下面板完整 sha256 相同；默认路径和 `--gpu venus` 的 MR displaytest 都是 14/14）。模型每对眼帧 78.5 → 36.5 ms。交替 3 轮：Venus 上 MR 双眼 10.1 → 17.6 对/秒，输入到画面 P50 约 194 → 113 ms；Lavapipe 3.6 → 4.4 对/秒，约 540 → 366 ms，瓶颈仍是客体的软件合成。代价是 QEMU 多用 50–70 个百分点的 CPU。详见 [M5.11 结果第 9 节](docs/simulator/m511-results.md)。

**2026-12-14：M5.11 第三轮，整台设备一个线程池。** 取帧拷贝（显示面转 RGB，每种像素格式）、Bypass 裁切、DFS 展开、MR 相机和混合、预览缩小都按行分给同一个线程池（新属性 `frame-threads`，`frame-mr-threads` 保留为别名），纯色和图片相机的平面每个尺寸只算一次。输出逐字节不变（qtest 21/21、转写 109/110 相同；37 种情况的差分，包括经 ramfb 和 bochs-display 真正走控制台的 6 种像素格式，在 6 种线程设置下完整 sha256 相同）；另用 gcc 14.2 加 `-Werror` 在一次性容器里编过，0 个警告。Venus 上交替 3 轮：模型每帧 bypass 10.6 → 3.2 ms、dpu 17.3 → 5.1 ms、mr 36.4 → 21.2 ms；双眼帧对每秒（3 轮平均）bypass 43 → 59、dpu 36 → 58、mr 17.6 → 25.0，输入到画面 P50 分别约 54 → 32、78 → 39、111 → 87 ms。Lavapipe 上 MR 只从 4.4 到 4.7，瓶颈仍是客体软件合成。代价是 QEMU 多用 30–80 个百分点的 CPU。默认路径六条和 `--gpu venus` 三条 displaytest 都通过。详见 [M5.11 结果第 10 节](docs/simulator/m511-results.md)。

**2026-12-14：M5.11 第四轮，MR 目录相机。** 先量：读盘只占约 0.1 ms，时间都在重投影里；第一轮的平面复用在两路相机的录制上从来没有命中。相机现在按内容识别图像（最多留 4 张，其余合计不超过 64 MiB），平面复用改用内容编号，读盘时机不变。输出逐字节不变（qtest 21/21、转写 109/110；25 种目录相机情况在 1/4/7 个线程下完整 sha256 相同）。头不动时相机段 7.4 → 0.2 ms，头在动时不变；Venus 上 MR 双眼 24.2 → 29.7 对/秒，模型每帧 20.5 → 13.7 ms。详见 [M5.11 结果第 11 节](docs/simulator/m511-results.md)。

**2026-12-15：M5.11 第五轮，模型计算时放开全局锁（`frame-unlock`，默认关）。** 同一时钟上量出模型持锁期间客体整个停住（MR 约 14 ms/帧），于是让像素计算可以在放开全局锁的窗口里做，其他进入模型的路径在闸门前等。输出逐字节不变，打开时九条 displaytest 都通过；评审中发现并修掉了一个会让客体卡死的问题（适配器的重入保护没有借出）。但同一二进制开和关交替 3 轮，三条链路的吞吐差别都在波动以内（bypass 约 71、dpu 约 60、mr 约 28 对/秒），所以保留为可选开关、默认关。同时修正了 Venus 上“AP 输出”段的统计口径。详见 [M5.11 结果第 12 节](docs/simulator/m511-results.md)。

**2026-12-13：M5.10 的 Venus 路线让空间桌面的 XR 合成跑在 Apple GPU 上，链路端到端正确**（`a520b66`）：Monado 的图层合成、畸变网格、DFS 编码和元数据行由 Apple GPU 执行（Metal 命令缓冲记录确认在 Apple M4 上完成），Vivian 取帧点拿到的每一帧帧号、眼别、像素区域、左右配对都对。displaytest 的现场采集改成按模型帧号定段、由模型在指定帧上施加故障以后，`psl displaytest --gpu venus` 的窗口、DRM 租约、DPU 三条全部通过，反向用例都检出；默认路径（`--gpu none`）的判据和原来一样严。同一 QEMU 和内核交替 3 轮：Bypass 双眼 38.5 对/秒（Lavapipe 8.31），DPU 33.6 对/秒（Lavapipe 7.07），输入到画面 P50 56 / 67 ms（Lavapipe 约 200 ms），QEMU 的 CPU 占用从约 350% 降到约 100%。限制：GPU 速度下 AP 侧只截到段内 3–4 帧，其余帧没有独立观察；租约的 dumb 读回没有计时；日常运行和回归仍用 Lavapipe，Venus 要显式选用。12-13 晚在最新代码上重编 Venus 的内核变体后，三条 `--gpu venus` 复核全部通过。12-14 起 Venus 的两个内核变体和 Venus 版 QEMU 进了 `psl build system`（`venus-kernel-emu`、`venus-kernel-hmd`、`venus-qemu`）：按输入判断，阶段 B 的内核配置、补丁或 QEMU overlay 变了才重编（输入不变、ccache 全部命中时内核每个约 86 秒，配置真变了会更久），没变时不重编、不开虚拟机（只跑这三步共约 1 秒；完整构建时阶段 B 每次重写导出目录，两个内核步骤在宿主上重写一次导出文件，不到 1 秒）。这三步排在构建最后，只在已经建好 Venus 宿主后端的 Mac 上跑，别的机器上跳过并写原因；宿主后端和客体 Mesa 仍要手动构建（已被取代：宿主后端和客体 Mesa 后来也成了 `psl build system` 的增量步骤，按 `simulator/gpu/venus/host.lock` 核对，`1b44918`；现在共五步，见上面 M5.10 一段）。详见 [M5.10 结果](docs/simulator/gpu-m510-results.md) 和 [Venus 路线记录](docs/simulator/gpu-venus.md)。

**2026-12-14：MR 也在 Venus 上通过。** `psl displaytest --link mr --gpu venus` 的窗口和租约都是 14/14（6 个现场用例、8 个重放用例，反向用例都在该失败的检查点检出，多图层最大偏差 0）。第一次跑两条都是 0/14：模型的时钟跟着帧号走，Venus 下约 5 秒就到了相机目录排好的第 22 帧断流，MR 的现场采集和 6 秒的相机录制都是按软件渲染的速度设计的。改的是 harness，模型没动：GPU 路线的相机目录来回折返延长到 900 秒，断流排在第 490 帧，MR 每段按模型帧号定，svc-reset 等时钟不会再锚回断流段才发；默认路径的采集和判据不变。MR 吞吐 Venus 10.4 对/秒，Lavapipe 3.7 对/秒，输入到画面 P50 194 / 520 ms。MR 在 Venus 下的瓶颈是双倍宽链路帧的整帧 CPU 拷贝和模型的相机重投影、Alpha 混合（每帧 77 ms），不在客体 GPU。（这是 12-14 当时的分析，已被取代：之后 M5.11 第二到第四轮把模型降到约 14 ms/帧；同一时钟上的分解显示四次整帧拷贝合计约 12 ms，主要代价是模型在全局锁里运行时客体整个停住，见 [Venus 路线记录](docs/simulator/gpu-venus.md) 8.6 的“AP 输出的分解”。）交互模拟器的相机录制也从 6 秒改成折返 30 分钟，Venus 下 MR 不再几秒后断流。详见 [Venus 路线记录 8.5b](docs/simulator/gpu-venus.md)。

```text
现有路径    Linux → Vulkan → Lavapipe → CPU 软件渲染
候选路径    Linux → Vulkan → 虚拟 GPU → Metal → Apple GPU
```

- [x] 在 Linux 客体运行最小 Vulkan 样例，核对驱动、扩展和同步能力。在宿主侧追踪对应的 Metal 命令，区分客体渲染与 Mac 窗口呈现。记录不支持的能力和阻塞点，保留 Lavapipe 回退路径。
- [x] 在同一台 Mac 上固定录制、分辨率、虚拟 CPU 数和内存，分别测量 Monado 合成、DFS 编解码、相机重投影、Alpha 混合、屏端校正与帧拷贝耗时。按测量结果减少重复计算和拷贝，评估哪些步骤适合交给 GPU。
- [x] 对 Bypass、DPU、MR 分别报告优化前后的实际合成帧率、双眼每秒输出对数、输入到画面更新的延迟和丢帧数。复跑 M2 分区误差、M3 透明度与故障恢复检查，确认性能提升没有牺牲画面正确性。

#### M5.12 · SwiftUI 模拟器管理界面

- [x] SwiftUI 界面复用模拟器控制接口，提供快速模式与完整模式、Bypass / DPU / MR 选择、分辨率设置、启动与停止、键鼠捕获与释放。完整模式支持 AP、左眼、右眼和双眼预览，显示实际帧率、延迟和错误信息。

**现状（2026-12-17）：完成。** 界面用电脑控制工具实际点过一遍：快速和完整模式、Bypass / DPU / MR 都能从界面启动和停止，四个预览能切，性能页的数字和「测一次性能」对得上 `report.md`，拒绝同步、锁冲突、运行中退出都按预期；查出并修了三个界面问题。限制：QEMU 窗口里的键鼠捕获、前台 ⌃⌥G / ⌘⇥ 释放和锁屏释放没有实测，QEMU 窗口模式的变慢（疑似 App Nap）还没查实；快速模式用 QEMU 窗口时客体桌面是 640×480，2026-12-22 修了。详见 [PSLSim 的 2026-12-17 实测](simulator/macos-app/README.md)。

2026-12-15 时的状态：应用已经写好，核心对真 QEMU 跑通，还差真人点一遍界面，所以当时没打勾。 应用是 [PSLSim](simulator/macos-app/README.md)，启动器和它之间的约定见 [前端控制接口](docs/simulator/gui-control.md)。`pslsim selftest --real` 用应用的同一套代码对真 QEMU 跑了快速模式和完整模式 Bypass、DPU、MR，QEMU 窗口和内嵌画面两种画面：就绪（完整模式 13–17 秒，快速模式约 21 秒）、四个预览都能切且截图跟着变、F1 和转头进入客体、性能页的数字都有值、第二个任务退出码 4、准备中 / 启动中 / 就绪后都能停（0.1 秒、7–9 秒、2–12 秒）、关标准输入会停、只杀 QEMU 时记下 `qemu-exit` 并退出码 6、模型断开时报面板无输出。快速模式加 QEMU 窗口有一项不过：客体桌面是 640×480，不是选的分辨率（2026-12-22 修了）。开销对照（完整模式 MR，交替 3 轮）：内嵌画面的截图让左右眼对/秒从 6.08 降到 5.88（−3.3%），在 10% 的预算以内。QEMU 窗口模式下就绪约 15 秒后掉到 1.53，QEMU 的调度优先级同时降到后台，很可能是 macOS 的 App Nap，没有修。回归里加了 `sim-app-fast` 和 `sim-app-full-bypass` 两步。还要真人做的：从访达打开（「文稿」权限提示）、点击捕获和 ⌃⌥G / ⌘⇥ / 失焦 / 锁屏释放、在客体里打字不卡键、运行中退出应用时 QEMU 不留下、QEMU 窗口在前面时是否还变慢，清单见 PSLSim 说明的「对照验收步骤」。Venus 开关是可选的后续项。

### 真机、主线与发布

- **M6 可提前启动**。满足阶段 0 前提后即可并行采证，无需等待模拟器性能优化或 SwiftUI 管理界面完成。先记录原厂行为、验证恢复，再依次检查原厂内核启动 Arch、USB/网络/存储、GPU、Vivian 通信、IMU 和追踪。先点亮 Bypass，再验证 DPU 双目、OpenXR、MR 和空间桌面。把真机与模型的差异整理成脱敏回归用例。
- **M7 逐项替换驱动**。沿用阶段 C 的板级支持计划，以 M6 的实测结果为对照，补齐音频、无线连接、电源管理和休眠恢复。Vivian 可继续运行原厂固件。
- **M8 验证完整使用周期**。维护 pacman 仓库、安装器和恢复环境，用 CI 自动构建镜像并执行模拟回归。真机单独记录 GPU 性能、帧延迟、稳定性、续航与温控，发布硬件支持矩阵、安装指南和开发者文档。

## 当前重点

**现状（2026-12-25）：M1–M5 在模拟环境通过（合成测试），空间外壳的四批也做完了（见上面的 M5）；M5.5–M5.12 完成（释放鼠标等几项没有真人试过，见各节）。下一步是 M6 真机工作（阶段 0 的解锁、恢复手段等），需要硬件。**

**2026-12-15：M1、M2、M3、M4 已在模拟环境通过，M5 的验收项已通过并在补后续项。** 结论等级都是合成测试。M3（2026-12-15）：透明背景的测试应用 `psl-xr-bars` 选 Alpha 混合，同一帧里透明处是虚拟房间的相机画面，窗口处是图形，半透明处按公式混合。`psl displaytest --link mr` 的 14 个用例在窗口和 DRM 租约两条路径、默认和 Venus 两条 GPU 路线上都通过（`20261215-160433`、`20261215-153904`、`20261215-065428`、`20261215-071313`），包括相机断流、72 → 90 Hz 切换、Monado 重启和模型显示服务复位后的恢复、多图层、五级屏端处理，三个反向用例都在预期的检查点检出。DPU 尺寸的 MR 帧（`--link mr-dpu`）在两条路径上通过（`20261215-152945`、`20261215-153424`），只跑了同屏这一个用例。限制：Alpha 载体、混合、相机标定和重投影、屏端处理、断流判定都是本项目的约定，没有原厂证据；断流后的恢复由测试工具代替 AP 驱动触发；刷新率切换只改模型的虚拟时钟，合成器输出模式只在窗口路径上切换，租约路径上运行中没法换模式；“显示服务复位”只是模型钩子，不重启客体里的 Vivian 服务；屏端处理和反向用例重放链路帧，不经过合成器。原厂兼容性要等原厂样本或真机（M6），详见 [B18 计划的现状一节](stages/stageB/docs/b18-mr-plan.md)。M4：同一段录制在 copro-sim 和 QEMU 里的 Vivian 模型两个后端上 8 条流逐条相同，并在 QEMU 客体里经合成器跑通；可复现的结论只对按帧推进成立，详见 [simulator/](simulator/README.md)。M5：浏览器、终端、文件管理器同时运行，在空间中操作窗口，重启后恢复布局，窗口和 DRM 租约两条路径都通过，详见 [desktop/](desktop/README.md)。M1：独立的 `psl displaytest` 在窗口和 DRM 租约路径上完成了 Bypass 验证，两种分眼布局仍是假设。M2：合成器照 AP 侧记录写的 DFS 编码，和 Stage B 照 Vivian 侧记录写的独立解码器对接成功，两条路径各 8 个用例通过，每眼重建为 3552×3840，按中心、分区边界、外围三类区域检查误差，并检出错眼、旧帧、错分区和四种损坏的元数据。限制：最大误差正好等于上限 2，没有余量；像素载体两侧同源，不算独立验证；格式是实验格式，原厂兼容性待独立样本或真机确认。两份格式记录的对照见 [B15 比对](stages/stageB/docs/b15-comparison.md)。M3、M4、M5 的共同约定见 [模拟器的共同约定](docs/simulator/conventions.md)，进展分别记在 [B18 计划](stages/stageB/docs/b18-mr-plan.md)、[simulator/](simulator/README.md) 和 [desktop/](desktop/README.md)。

### 启动到显示的回归基线

**2026-12-11：这条链路在模拟环境里一次跑通。** `psl` 的完整自测（21 步）里的端到端步骤：虚拟设备启动 Arch 用户空间 → 模拟的 Vivian 经 copro 驱动给出位姿（150/150 帧有效且在追踪）→ Monado（`pico_swan`）→ 合成器全屏窗口 → QEMU 截屏 3552×3840，两个视口的象限颜色逐区域符合。输入是阶段 A 冻结的 rootfs 和 initramfs。

和上面写的链路有一处不同：端到端用的是主线 6.12.58 的 `emu` 内核变体加自写的洁净室驱动，不是原厂内核配置加原厂 copro 模块。原厂 GKI 配置没有 virtio 网络和 9p，起不了 `psl` 的虚拟设备。`emu` 内核和驱动由 `stages/stageB/scripts/b10k-build.sh` 从分支 `later/stage-b-c` 的源码构建；原厂内核加原厂模块在模拟 Vivian 上的运行（配置 a）仍在，但没有接到 Monado 和合成器。

这次 `psl selftest` 的端到端基线只覆盖 Bypass 窗口上屏，未接入 libhybris 和 Android 容器。M1 的模型侧检查由独立的 `psl displaytest` 执行。

模拟器里验证不了的部分（原厂显示和 GPU 驱动、真实的 Vivian）留到真机。

## 已完成：只读固件分析

- [x] 获取官方完整 OTA 包（SpaceOS 6.3.1 b19307），校验 MD5 / SHA-256，写入 `manifests/`
- [x] 解包全部分区，识别文件系统，解析内核、cmdline、ramdisk、设备树
- [x] 梳理系统服务和 init 脚本
- [x] 确认主 SoC 平台（高通 `canoe`，ARM64），识别 Vivian 协处理器及其分区（`kernel`、`uboot`、`spl`、`sbl`、`scp_fw`、`c_ddr`）
- [x] 梳理 `copro` 协议架构：[docs/protocol/copro.md](docs/protocol/copro.md)
- [x] 还原 copro 协议栈各层格式（LiteRPC、virtio、PCIe / IPC、Vivian 启动流程、LiteQueue）：[research/reverse-engineering/](research/reverse-engineering/)
- [ ] 还原各服务的命令和数据格式（已整理：头部追踪、手柄、手势、眼动、键盘服务的连接参数；进行中：传感器服务）
- [ ] 建立第二份固件备份并校验；确认固件的使用权限
- [x] 记录 AVB 启动验证结构：[docs/firmware/partitions-avb.md](docs/firmware/partitions-avb.md)
- [x] 识别剩余专有分区：`lrfpga`（Gowin FPGA 比特流）、`dcp` / `pdp`（高通协处理器固件）
- [ ] 确认 `canoe` 商品名、GPU 型号，以及上游 Linux / Mesa 的支持情况
- [ ] 确认 Vivian 与头显之间的连接（SerDes 型号），识别头显侧显示、摄像头、IMU、眼动硬件

## 阶段 0：前提条件

任一项不满足，就不进入真机实验。

- [ ] 确认能否解锁 bootloader、引导自定义 boot / vendor_boot。AVB 结构已确认锁定设备会拒绝任何自定义启动镜像；ABL 只见 `oem unlock-token` 类命令，未见标准 `flashing unlock`，解锁很可能需要厂商 token
- [ ] 确认恢复手段：A/B 回滚、fastboot、高通 EDL（9008），以及有没有可用的官方刷机包
- [ ] 备份原厂分区的 hash 和必要镜像（只存本地）
- [ ] 准备串口或 adb 等调试手段；`video=vfb`、`qcom_geni_serial` 等 cmdline 线索需要再查
- [ ] 制定温控和电源安全规则：不自行驱动 Vivian 的上电 GPIO

## 阶段 A：原厂内核 + Arch Linux ARM

### A1. 内核

- [ ] 用原厂 GKI 6.12.58 镜像，加上原厂 `vendor_dlkm` / `system_dlkm` 模块
- [ ] 改动范围只限于 cmdline 和 initramfs，尽量不动内核二进制

### A2. 启动链

- [x] 自制 initramfs：加载 vendor 模块，挂载 Arch rootfs（super 里的逻辑分区、userdata 里的镜像文件或 USB）。QEMU 验证，待真机：[stages/stageA/](stages/stageA/README.md)
- [x] 保留 Android 双启动或回退路径（QEMU 验证，含交给真实的原厂第一阶段 init）
- [x] 让 Arch 的 init（systemd）接管（QEMU 验证）

### A3. Arch 用户空间

- [x] 制作 Arch Linux ARM（aarch64）rootfs，写成可复现的构建脚本（两次构建逐位相同）
- [ ] 安装 libhybris 和 Android vendor 库容器（bionic 链接器、`/vendor`、`/odm`），桥接 GPU、相机等专有用户态（进行中：三个软件包可复现构建；QEMU 里原厂库能加载，原厂 init 和 servicemanager 能在容器里运行；GPU 渲染和各 HAL 待真机）：[stages/hybris/](stages/hybris/README.md)
- [ ] 基础硬件：USB / adb、Wi-Fi、蓝牙、存储、电源和电池、温控

### A4. Vivian 与 copro（复用原厂）

- [ ] 在 Linux 下运行原厂 `bootsrv` 把 Vivian 启动起来，或者先从原厂 Android 热切换过来
- [ ] 验证 `/dev/literpc`、`/dev/copro_*`、LiteQueue 可用
- [x] 写一个 Linux 侧的 LiteRPC / LiteQueue 兼容库，读出 IMU 和位姿（与原厂库差分测试一致，待真机）：[lib/pico-copro/](lib/pico-copro/)

### A5. 显示与 XR

- [ ] 头显显示链路：经 Vivian / DPU / SerDes 的输出路径，以及 `libbddisplay` 的作用
- [ ] 跑通 Wayland 合成器（GPU 走 libhybris 或 Freedreno）（进行中：sway 会话加 Monado 显示输出，QEMU 里软件渲染，窗口上屏和 DRM 租约上屏都有像素断言；GPU 待真机）：[compositor/](compositor/README.md)
- [ ] 接入 Monado：位姿来自 LiteQueue，手柄、手势、眼动按服务逐个接入（进行中：头部追踪的 `pico_swan` 驱动已按原厂算法实现，模拟数据上通过：[monado/pico-swan/](monado/pico-swan/README.md)）
- [ ] 透视画面（VstService）放到后续

### A6. 基础层（Holo Core 化）

- [ ] 定义基础层边界：内核 + 驱动 + copro 用户态库 + Monado 驱动 + 合成器
- [ ] 打成 Arch 软件包仓库（如 `linux-pico-swan`、`pico-copro`、`monado-pico`），系统镜像可复现构建（进行中：`psl` 已能构建 6 个目标包，含 `pico-copro`、`monado-pico`；2026-12-12 的自测里是 8 个包，多了 `psl-emu-vivian`、`psl-simulator`）
- [x] 开发工具 `psl`：SDK 镜像、QEMU 虚拟设备、部署和调试、打包，18 步自测通过（2026-12-10/11；之后加到 21 步，2026-12-11 起完整自测 21 步全部通过，记录见 devtools/README 第 5 节）；刷写、解锁、恢复命令硬禁用：[devtools/](devtools/README.md)
- [ ] 参考 SteamOS：只读根分区 + A/B 系统更新（见 [docs/references/holo-core-steamos.md](docs/references/holo-core-steamos.md)）

## 阶段 B：把 copro 协议栈逐层改写成主线风格驱动

在原厂内核上逐个替换，每替换一层就和原厂模块做对照测试。

B1–B5 已在 QEMU 里完成：自建 Vivian endpoint 模型，自写驱动在主线 6.12.58 和原厂内核上都能运行，与原厂模块对照 27/27 一致。只在模拟环境验证，模型本身的错误两边会一起错；B3–B5 公开或提交上游前需要另一位作者重写。见 [stages/stageB/](stages/stageB/README.md)。

自写驱动的代码、对照测试，以及 B6、B8 的进展（没有独立复核）归档在分支 `later/stage-b-c`。main 上的 `stages/stageB/` 只留当前链路要用的部分：模拟 Vivian，和原厂内核加原厂 copro 驱动在它上面的运行。

- [x] B1 PCI 驱动（QEMU 验证，待真机）：识别 Vivian endpoint，映射 BAR，配置 inbound iATU 窗口，申请 MSI
- [x] B2 门铃（QEMU 验证，待真机）：按主线 mailbox 框架写控制器驱动（寄存器模式和内存模式）
- [x] B3 virtio 传输层（QEMU 验证，待真机）：解析资源表，处理就绪握手，分配 vring，读写状态字节（参考 remoteproc_virtio）
- [x] B4 rpmsg（QEMU 验证，待真机）：直接用主线 `virtio_rpmsg_bus` 和 `rpmsg_char`，端点名长度的差异用小补丁或在用户态处理
- [x] B5 LiteQueue（QEMU 验证，待真机）：内核驱动，或纯用户态 mmap 实现
- [ ] B6 HDMA：评估复用主线 `dw-edma`
- [ ] B7 Vivian 启动：自写用户态加载器替代 `bootsrv`（A/B 分区、PART_INFO、SPI 和 PCIe 协议）。上电时序必须等官方资料或真机日志确认后再接管
- [ ] B8 服务驱动：传感器、温控、时间同步、vtty、remotefs、nv 按需实现
- [ ] 每一层都保持可以切回原厂模块

### Vivian 显示与 XR 验证

详见 [B11–B19 计划](stages/stageB/docs/display-plan.md)。B11–B17 对应 M1、M2，B18 对应 M3 的显示与时序工作，B19 对应 M6 的真机显示验证。合成测试、原厂样本对照和真机实测分别记录。

## 阶段 C：迁移到主线内核

- [ ] 自己编译同版本内核，开启 Linux 需要的配置（如 VT、DRM_FBDEV、namespaces、cgroups v2）。从阶段 A 移到这里：阶段 A 只用原厂内核。摸底已做（QEMU）：能编、两次构建一致、能启动阶段 A 的用户空间；原厂内核比公开源码多 553 个导出符号，自编内核带不动原厂的显示、GPU、USB、存储和 copro 驱动。归档在分支 `later/stage-b-c` 的 `stages/kernel/`
- [ ] 跟踪 canoe（可能是 SM8850）的主线支持：时钟、电源域、PCIe 根端口、UFS、USB、显示、Adreno（Freedreno / Turnip）
- [ ] 编写 swan 设备树（参考原厂 DT 的硬件描述，用主线绑定方式重写）
- [ ] 把阶段 B 的驱动整理成可提交上游的形式，同时维护 out-of-tree 版本
- [ ] 与 postmarketOS 等高通主线社区协作
- [ ] 最终目标：Arch Linux ARM + 主线内核 + 自有 copro 驱动，不依赖 Android 二进制（GPU 固件这类 blob 除外）

## 版本门槛

| 版本 | 发布门槛 |
|---|---|
| v0.0.x | 研究工具、分区与硬件文档、协议文档 |
| v0.1.0 Bootstrap | 原厂内核上启动 Arch 用户空间并进入 Shell，可退回原厂系统 |
| v0.2.0 Copro | Linux 下 Vivian 可用，读出 IMU 和位姿 |
| v0.3.0 Graphics | 头显显示输出及 GPU 加速经验证 |
| v0.4.0 XR | Monado 头部追踪，基础 OpenXR 应用可运行 |
| v0.5.0 Alpha | 基础层软件包仓库、可复现镜像、基础空间桌面 |
| v0.9.0–1.0.0 | 核心硬件、安全、稳定性及恢复机制达到发布要求 |

Alpha 只在实际验收通过后发布。

## 风险与停止条件

| 风险 | 应对 |
|---|---|
| bootloader 无法解锁 | 只做静态研究和原厂系统内的验证 |
| 没有可靠的恢复手段 | 不刷写任何分区 |
| Vivian 上电时序错误损坏硬件 | 阶段 A 不自行驱动上电 GPIO，B7 需要资料确认 |
| 原厂内核版本被锁死 | 尽快拿到 GPL 源码，自己编译同版本内核 |
| 主线 canoe 支持迟迟不就绪 | 阶段 B 的成果在原厂内核上也能用，不白做 |
| 专有组件授权 | 只在本地使用原厂库，不再分发 |

另外：缺乏授权、可靠恢复或温控机制时，停止相应的实体实验；没有可靠温控，不做佩戴测试。

## 和现有工作的衔接

- 已完成：固件盘点、copro 架构；LiteRPC、virtio、PCIe / IPC、启动流程、LiteQueue 的协议还原（本地笔记，未发布）
- 已完成（模拟环境，待真机）：阶段 A 的 rootfs 和 initramfs、`pico-copro`、Monado `pico_swan` 驱动、阶段 B 的 B1–B5、开发工具 `psl`
- 已完成（模拟环境，待真机）：合成器会话与显示输出；从启动到显示的端到端自测
- 已完成（模拟环境，合成测试）：M1 Bypass、M2 DPU、M3 MR 的显示链路，M4 空间输入回放，M5 空间桌面；本地构建和回归脱离 Docker（M5.5–M5.9）；Venus GPU 研究（M5.10）和模型性能优化（M5.11）
- 已完成：SwiftUI 管理界面 PSLSim（M5.12，2026-12-17 界面实测；QEMU 窗口里的捕获、前台快捷键释放和锁屏释放未实测）
- 已整理、有未确认项：传感器服务（2026-12-11；原记“进行中”）
- 下一步：M6 真机（需要硬件）
- 待确认：可用的内核源码和 bootloader 解锁方式
