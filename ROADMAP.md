# 路线图

只列要做的事，不设时间。勾选状态以 [GitHub Issues](https://github.com/ZicanC/pico-space-linux/issues) 为准。

## 目标

做 PICO Space Pro 的 "Holo Core"：一层开源、可复现、给开发者用的 Linux 基础系统。用户空间采用 **Arch Linux ARM**；内核**先用原厂内核，后迁移到主线**。

| 本项目提供（基础层） | 留给上层开发者 |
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

## 当前重点

在模拟环境里跑通**从启动到显示的全链路**：原厂内核配置下启动 → Arch 用户空间 → 模拟的 Vivian 经 copro 驱动给出追踪数据 → Monado → 合成器 → 虚拟屏幕出图。不在这条链路上的工作（自编内核等）放到阶段 C，代码归档在分支 `later/stage-b-c`，不留在 main 上。

**2026-12-11：这条链路在模拟环境里一次跑通。** `psl` 的完整自测（21 步）里的端到端步骤：虚拟设备启动 Arch 用户空间 → 模拟的 Vivian 经 copro 驱动给出位姿（150/150 帧有效且在追踪）→ Monado（`pico_swan`）→ 合成器全屏窗口 → QEMU 截屏 3552×3840，两个视口的象限颜色逐区域符合。输入是阶段 A 冻结的 rootfs 和 initramfs。

和上面写的链路有一处不同：端到端用的是主线 6.12.58 的 `emu` 内核变体加自写的洁净室驱动，不是原厂内核配置加原厂 copro 模块。原厂 GKI 配置没有 virtio 网络和 9p，起不了 `psl` 的虚拟设备。`emu` 内核和驱动由 `stages/stageB/scripts/b10k-build.sh` 从分支 `later/stage-b-c` 的源码构建；原厂内核加原厂模块在模拟 Vivian 上的运行（配置 a）仍在，但没有接到 Monado 和合成器。

还没覆盖的：端到端只测了 bypass 链路模式和窗口上屏（DPU 模式和 DRM 租约上屏只在合成器自己的测试里通过）；libhybris 和 Android 容器没有在这条链路里运行。

模拟器里验证不了的部分（原厂显示和 GPU 驱动、真实的 Vivian）留到真机。

## 已完成：只读固件分析

- [x] 获取官方完整 OTA 包（SpaceOS 6.3.1 b19307），校验 MD5 / SHA-256，写入 `manifests/`
- [x] 解包全部分区，识别文件系统，解析内核、cmdline、ramdisk、设备树
- [x] 梳理系统服务和 init 脚本
- [x] 确认主 SoC 平台（高通 `canoe`，ARM64），识别 Vivian 协处理器及其分区（`kernel`、`uboot`、`spl`、`sbl`、`scp_fw`、`c_ddr`）
- [x] 梳理 `copro` 协议架构：[docs/protocol/copro.md](docs/protocol/copro.md)
- [x] 还原 copro 协议栈各层格式（LiteRPC、virtio、PCIe / IPC、Vivian 启动流程、LiteQueue）：[research/reverse-engineering/](research/reverse-engineering/)（私有）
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
- [ ] 打成 Arch 软件包仓库（如 `linux-pico-swan`、`pico-copro`、`monado-pico`），系统镜像可复现构建（进行中：`psl` 已能构建 6 个目标包，含 `pico-copro`、`monado-pico`）
- [x] 开发工具 `psl`：SDK 镜像、QEMU 虚拟设备、部署和调试、打包，18 步自测通过；刷写、解锁、恢复命令硬禁用：[devtools/](devtools/README.md)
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

### Vivian 显示与 XR 验证（规划中）

按 [B11–B19 计划](stages/stageB/docs/display-plan.md)推进。先让 Bypass 测试能检查模型处理后的左右眼输出，再接入 DFS 编解码、MR 和时序测试。真机采证可并行开展，模拟结果单独记录。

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
- 进行中：传感器服务
- 待确认：可用的内核源码和 bootloader 解锁方式
