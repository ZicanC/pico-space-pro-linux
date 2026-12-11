# 路线图

只列要做的事和完成标准，不设时间。勾选状态以 [GitHub Issues](https://github.com/ZicanC/pico-space-linux/issues) 为准。

## 目标

做 PICO Space Pro 的 "Holo Core"：一层开源、可复现、给开发者用的 Linux 基础系统。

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

## 三条移植路线

| 路线 | 内容 | 前提 |
|---|---|---|
| **A** | 在原厂系统支持的环境中验证 Linux 用户空间和工具链（不代表原生启动） | 无 |
| **B** | 在官方支持的启动条件下，复用原厂内核和合法可用的硬件组件，构建独立 RootFS | 可自定义启动 + 可靠恢复 |
| **C** | 评估主线 Linux 支持，逐步替换专有依赖，向上游贡献 | B 跑通 |

### 进入路线 B 前必须确认

- [ ] CPU 架构
- [ ] GPU 型号
- [ ] 固件依赖
- [ ] 内核源码能否获得
- [ ] 自定义内核的启动方式
- [ ] 可靠的恢复方式

**拿不到启动权限，就停在用户空间研究路线，不冒险修改实体设备。**

## 阶段 0：固件来源与校验

- [x] 获取官方完整 OTA 包（SpaceOS 6.3.1 b19307）
- [x] 计算 MD5 和 SHA-256，写入 `manifests/`
- [ ] 建立第二份备份并校验
- [ ] 确认固件的使用权限

完成标准：原始镜像及校验清单；两份备份都可读。

## 阶段 1：只读固件分析

- [x] 解析 payload 分区清单
- [x] 解包全部分区镜像
- [x] 识别每个镜像的文件系统
- [x] 解析内核、cmdline、ramdisk
- [x] 反编译设备树
- [x] 梳理系统服务和 init 脚本
- [ ] 记录 AVB 启动验证结构
- [x] 识别 PICO 专有分区：`kernel`、`uboot`、`spl`、`sbl`、`scp_fw`、`c_ddr` 属于 Vivian
- [ ] 识别剩余专有分区：`lrfpga`、`dcp`、`pdp`

完成标准：分区图、固件报告、可复现的工具记录。

## 阶段 2：硬件识别

- [x] 确认 swanbox 的主 SoC 平台（高通 `canoe`）和 CPU 架构（ARM64）
- [ ] 确认 `canoe` 商品名、GPU 型号，以及上游 Linux / Mesa 的支持情况
- [x] 识别 XR 协处理器 Vivian 及其外设
- [x] 梳理 `copro` 协议架构（分层、服务目录、数据通路）：[docs/protocol/copro.md](docs/protocol/copro.md)
- [ ] 还原 `copro` 的消息格式、共享内存布局和 PCIe BAR 布局
- [ ] 确认 Vivian 与头显之间的连接（SerDes 型号）
- [ ] 识别头显侧显示、摄像头、IMU、眼动等硬件及其数据通路
- [ ] 列出每个组件的驱动与固件依赖
- [ ] 对照上游 Linux / Mesa 的支持情况
- [ ] 整理需要向官方索取的文档

完成标准：[硬件支持矩阵](docs/hardware/support-matrix.md)、官方文档需求清单。

## 阶段 3：最小系统

- [ ] 构建最小 ARM64 RootFS
- [ ] 在 QEMU 中启动到 Shell
- [ ] 评估官方启动途径
- [ ] （有条件）在实体设备上启动原生 Shell

完成标准：QEMU 可启动；原生 Shell 是条件性目标。

## 阶段 4：基础驱动

- [ ] 网络
- [ ] 存储
- [ ] 温控与电源管理
- [ ] 图形与 GPU
- [ ] Vivian 协处理器：PCIe 链路、固件加载、通信通道
- [ ] 显示输出（经 Vivian 到头显）
- [ ] 传感器

完成标准：逐项测试记录。**没有可靠温控，不做佩戴测试。**

## 阶段 5：XR

- [ ] Monado 集成
- [ ] 头部追踪
- [ ] 手柄 / 手部追踪
- [ ] 空间桌面
- [ ] 应用兼容
- [ ] 稳定性

完成标准：基础 OpenXR 应用可运行，构建可复现。

## 贯穿各阶段

- [ ] 向 PICO 提交技术合作咨询，见 [docs/official/requests.md](docs/official/requests.md)
- [ ] 提交 GPL 源码请求：高通侧内核及 `copro_*` 等模块、Vivian 的 Linux 内核、U-Boot、busybox

## 后续考虑

- [ ] 参考 Holo Core 与 SteamOS 的分层关系来组织本项目的系统结构
- [ ] 评估系统底层直接采用 Holo Core（ARM64 Arch Linux）作为 RootFS
- [ ] 对比 Steam Frame 的 XR 栈与 Monado 方案
- [ ] 评估 FEX 转译层，用于运行 x86 应用

依赖阶段 2 确认 SoC 型号。详见 [docs/references/holo-core-steamos.md](docs/references/holo-core-steamos.md)。

## 版本门槛

| 版本 | 发布门槛 |
|---|---|
| v0.0.1–0.0.2 | 研究工具、分区与硬件文档完成 |
| v0.1.0 Bootstrap | 以受支持的方式启动原生 Linux Shell |
| v0.2.0 Graphics | 图形输出及 GPU 加速经验证 |
| v0.3.0–0.4.0 | 基础追踪及 OpenXR 应用可运行 |
| v0.5.0 Alpha | 基础空间桌面及可复现构建 |
| v0.9.0–1.0.0 | 核心硬件、安全、稳定性及恢复机制达到发布要求 |

Alpha 只在实际验收通过后发布。

## 风险与停止条件

- 镜像内容、实际硬件架构和启动权限都还未验证，上面的组件都只是候选规划。
- 缺乏授权、可靠恢复或温控机制时，停止相应的实体实验。
- 未经 PICO 明确确认，不得把研究成果描述为官方支持。
