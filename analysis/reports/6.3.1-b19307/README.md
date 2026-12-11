# SpaceOS 6.3.1（b19307）分析结论

固件：`6.3.1-202612040221-RELEASE-user-swan-b19307-8776509601.zip`，SHA-256 `21c79f5c…7bbd8b`。

## 一句话

swanbox 里有**两颗**应用处理器：一颗高通 **canoe** 跑 Android 16，另一颗是字节跳动自研的 **Vivian**，跑一套独立的 GNU/Linux，负责所有摄像头、追踪和头显显示链路。两者通过 PCIe 连接。

## 主要发现

| # | 发现 | 证据 |
|---|---|---|
| 1 | 高通 SoC 平台代号 `canoe`（msm-id `0x294` / `0x295`） | [props.md](props.md) `ro.board.platform=canoe`；[dt.md](dt.md) |
| 2 | 高通主板叫 `Pico. swan-*`，共 13 个板级版本（evb、evt、dvt、dvt2、pvt、pega 等），board-id 高位 `0x0b` | [dt.md](dt.md) dtbo_064–076 |
| 3 | 高通侧内核：GKI `6.12.58-android16`，Clang 19 | [boot.md](boot.md) |
| 4 | 455 MiB 的 `kernel` 分区不是高通内核，而是 **Vivian 的完整系统**：U-Boot FIT 镜像，内含 ARM64 Linux `5.10.162` 和 438 MiB 的内置 initramfs | [vivian.md](vivian.md) |
| 5 | Vivian：8 × Cortex-A55，设备树 model 为 `Bytedance Vivian ASIC SWAN Board`；有 NPU、DSP、两路 DPU、20+ 路 ISP、CSI RX/TX、DSI RX/TX | [vivian.md](vivian.md) |
| 6 | Vivian 连接 14 个摄像头：2 RGB 透视、4 + 2 路 6DoF 追踪、4 路眼动、dToF、iToF；还有 OLED、nRF52833 MCU、SerDes、头显插拔检测 | [vivian.md](vivian.md) |
| 7 | Vivian 用户空间是 glibc + busybox 的 GNU/Linux，跑 SLAM、手势、眼动、手柄追踪、视频透视、NPU 运行时 | [vivian.md](vivian.md) initramfs |
| 8 | Vivian 有自己的启动链：`spl` → `sbl` → `uboot` → `kernel`，带 OTP 防回滚和安全启动；`c_ddr` 是 DDR 初始化，`scp_fw` 是系统控制处理器固件 | [vivian.md](vivian.md) |
| 9 | 高通侧有一整套 `copro_*` 驱动通过 PCIe 启动和管理 Vivian：`copro_pcie`、`copro_boot`、`copro_hdma`、`copro_virtio`、`copro_liteipc`、`copro_literpc`、`copro_sensor`、`copro_pm`、`copro_mesh` 等 | [inventory.md](inventory.md)、[dt.md](dt.md) |
| 10 | 其他 PICO 专有驱动：`vivid.ko`、`vivid_fw_mgr.ko`、`lsfpga.ko`（low speed FPGA，对应 `lrfpga` 分区？）、`hmd_pm.ko`、`bytegpu.ko` | [inventory.md](inventory.md) |
| 11 | Android 侧 XR 服务：`pxrhmdservice`、`pvrtrackingservice`、`pxrseethroughservice`、`pxreyetrackingservice`、`pxrcontrollerservice` 等；还用到高通 `qxr` / `sxrhal` | [inventory.md](inventory.md) |
| 12 | 分区类型：Android 系统分区都是 EROFS；`dsp` 是 ext4；`modem`、`bluetooth`、`dcp`、`soccp` 是 FAT；其余是高通签名的 ELF（含 RISC-V 和 Hexagon） | [images.md](images.md) |

## 对项目的意义

1. **主 SoC 是高通，Linux 移植目标明确**：canoe 是高通较新的平台，上游 Linux 支持情况要专门核实。
2. **追踪和显示被 Vivian 包了**：Linux 系统不需要自己去驱动 14 个摄像头和跑 SLAM，而是要会和 Vivian 说话，也就是重新实现或移植高通侧的 `copro_*` 驱动栈和上层协议。
3. **GPL 杠杆很大**：`copro_*`、`vivid`、`lsfpga`、`hmd_pm` 都是 Linux 内核模块；Vivian 上还有 Linux 5.10 内核、U-Boot、busybox。这些都受 GPL 约束，可以依法向 PICO 请求源码。
4. **Vivian 本身已经是一个 ARM64 GNU/Linux 系统**，说明 PICO 内部就在 Linux 上跑 XR 感知栈。

## 待验证

- Vivian 芯片的物理位置：在 swanbox 里还是头显里。DT 里有 SerDes 供电和 `hmd-hotplug`（头显插拔检测），更像在 swanbox 里。
- `canoe` 对应的商品名。
- `vivid` 是什么：另一颗芯片，还是 Vivian 的某个子系统。
- `bytegpu.ko` 的作用。
- 头显侧到底有哪些芯片（SerDes 解串器、显示驱动、`lrfpga`）。

## 报告

| 报告 | 内容 |
|---|---|
| [images.md](images.md) | 63 个分区镜像的类型、大小、SHA-256 |
| [props.md](props.md) | 构建与硬件相关的系统属性 |
| [boot.md](boot.md) | 启动镜像、内核版本、cmdline、ramdisk |
| [vivian.md](vivian.md) | Vivian 协处理器的固件、设备树、内核、initramfs |
| [dt.md](dt.md) | 高通侧 98 个设备树，668 种 compatible |
| [inventory.md](inventory.md) | 内核模块、固件、HAL、init 服务、APK |
| [copro.md](copro.md) | copro 协议栈的模块、依赖、设备节点；解读见 [docs/protocol/copro.md](../../../docs/protocol/copro.md) |
