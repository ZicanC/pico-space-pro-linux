# 参考：Holo Core 与 SteamOS

> 状态：**后续考虑**。目前只做记录，不影响阶段 0–2 的固件和硬件研究。

## 是什么

- **Holo Core**：Valve 与 Collabora 为 Steam Frame 做的 **ARM64（aarch64）版 Arch Linux**，作为 Steam Frame 系统的底座。2026 年 7 月发布了预览，提供源码、二进制包和 Docker 容器。源码在 Valve 的 SteamOS GitLab，二进制包在 SteamOS 的软件包服务器上。
- **SteamOS**：基于 Arch Linux 快照加 Valve 自己的补丁。Holo Core 在下面，SteamOS 在上面。
- 预览版的范围有限：只覆盖 Steam Frame 开发和制作系统镜像所需的软件包，不是完整的 Arch ARM 发行版，也不是可以直接装的 SteamOS 镜像。

## 为什么和本项目相关

| 方面 | Steam Frame | PICO Space Pro（swanbox） |
|---|---|---|
| SoC | 高通骁龙（具体型号各方说法不一） | 高通（从 OTA 分区推断，型号待确认） |
| 设备类型 | XR 头显 | XR 头显 + 计算盒 |
| 系统 | SteamOS on Holo Core（Linux） | Android 16（SpaceOS） |

两者都是**跑在骁龙上的 XR 设备**。Valve 已经在骁龙上解决了很多本项目将来要面对的问题：ARM64 软件包、内核、图形栈、XR 合成、x86 应用转译（FEX）。

## 可以参考的地方

- **分层关系**：Holo Core（底座）和 SteamOS（上层）的划分方式，可以对应本项目的 RootFS 和空间桌面 / XR 层。
- **系统底层直接用 Holo Core**：如果 SoC 兼容，可以考虑把 Holo Core 作为 RootFS，替代计划书里的 Buildroot / Debian 方案。
- **软件包与构建**：他们怎么做 aarch64 软件包、怎么构建系统镜像。
- **XR 栈**：Steam Frame 上的合成器、追踪和 OpenXR 实现，与本项目计划的 Monado 方案做对比。
- **x86 兼容**：FEX 转译层。

## 决定之前要先确认

- [ ] swanbox 的 SoC 型号，以及和 Steam Frame 的 SoC 差多远（同代还是跨代）
- [ ] Holo Core 的内核是否接近主线，有多少骁龙专有补丁
- [ ] Holo Core 的许可证和再分发条件
- [ ] Holo Core 的 GPU 驱动是开源的 Mesa（Freedreno / Turnip）还是高通专有驱动

这些依赖阶段 2 的硬件识别结果。

## 资料

- [Phoronix：Holo Core 实验性 ARM64 构建发布](https://phoronix.com/news/Holo-Core-Experimental-ARM64)
- [Hackster：Collabora 发布首批 64 位 ARM Arch Linux 软件包](https://www.hackster.io/news/collabora-releases-first-64-bit-arm-arch-linux-packages-as-it-prepares-for-valve-s-steam-frame-vr-ae78c23fa883)
- [The Register：Steam Frame 推动 Arch Linux 官方支持 ARM64](https://theregister.com/os-platforms/2026/07/21/valves-steam-frame-pushes-arch-linux-toward-official-arm64-support/5275459)
- [Tom's Hardware：Steam Frame 上手与 FEX](https://www.tomshardware.com/peripherals/gaming-headsets/hands-on-with-valves-new-steam-frame-headset-arm-powered-mixed-mode-device-uses-new-fex-translation-layer-for-traditional-x86-games)
