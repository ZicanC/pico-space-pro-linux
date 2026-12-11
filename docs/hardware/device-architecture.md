# 设备结构

> 依据：项目发起人提供的设备信息 + SpaceOS 6.3.1 固件分析（[analysis/reports/6.3.1-b19307](../../analysis/reports/6.3.1-b19307/README.md)）。
> 标"推测"的部分还没有直接证据。

## 总览

```
┌──────────────────────────── swanbox（计算单元） ─────────────────────────────┐
│                                                                              │
│  ┌───────────────────────────────┐   PCIe    ┌───────────────────────────┐   │
│  │ 高通 canoe SoC                 │◄────────►│ 字节跳动 Vivian ASIC        │   │
│  │ Android 16 / GKI 6.12          │ copro_*  │ Linux 5.10 / GNU 用户空间   │   │
│  │ 板子：Pico. swan-*             │          │ 8×A55 + NPU + DSP + ISP     │   │
│  │ 应用、渲染、Wi‑Fi、存储、电池  │   DSI    │ + 2×DPU                     │   │
│  │                               │─────────►│ 追踪、透视、显示处理        │   │
│  └───────────────────────────────┘ (推测)   └─────────────┬─────────────┘   │
│                                                           │ SerDes（推测）  │
└───────────────────────────────────────────────────────────┼─────────────────┘
                                                            │ 线缆
┌──────────────────────────── swan（头显） ─────────────────┼─────────────────┐
│  2× OLED 屏  ·  2× RGB 透视摄像头  ·  6× 6DoF 追踪摄像头  ·  4× 眼动摄像头   │
│  dToF / iToF 深度  ·  IMU / 传感器  ·  nRF52833（手柄无线，推测）  ·  按键  │
└──────────────────────────────────────────────────────────────────────────────┘
```

头显不含应用处理器（项目发起人确认）。所有计算在 swanbox 里，而 swanbox 里有**两颗**应用处理器。

## 高通 canoe：主 SoC

| 项 | 值 | 证据 |
|---|---|---|
| 平台代号 | `canoe` / `canoep`，msm-id `0x294` / `0x295` | `ro.board.platform`、设备树 |
| 商品名 | 待核实（公开资料中 canoe 通常对应骁龙 8 Elite Gen 5 / SM8850） | — |
| 板子 | `Pico. swan-evb/evt/dvt/dvt2/pvt/pega/p1-*`，board-id `0x0b xx` | dtbo_064–076 |
| 系统 | Android 16，GKI `6.12.58-android16` | boot.img |
| `ro.product.vendor.device` | `swan` | vendor build.prop |

所以 **`swan` 是 swanbox 里高通主板的代号**，不只是头显的名字。OTA 包是给这块主板的，Vivian 的固件也打包在里面。

## Vivian：XR 协处理器

| 项 | 值 | 证据 |
|---|---|---|
| 设备树 model | `Bytedance Vivian ASIC SWAN Board` | Vivian DTB |
| CPU | 8 × Cortex-A55 | Vivian DTB |
| 加速器 | NPU、DSP、2 × DPU、20+ 路 ISP | Vivian DTB |
| 视频接口 | CSI RX（mono / rgb）、CSI TX、DSI RX、DSI TX | Vivian DTB |
| 系统 | U-Boot FIT → Linux 5.10.162 + 内置 initramfs（glibc、busybox） | `kernel` 分区 |
| 启动链 | `spl` → `sbl` → `uboot` → `kernel`，OTP 防回滚 | `PART_INFO` 分区 |
| 软件 | SLAM、手势追踪、眼动追踪、手柄追踪、视频透视、NPU 运行时 | initramfs |
| 和高通的连接 | PCIe（iATU、HDMA、MSI 心跳），RPC 通道 `brpc_AP_slave` | Vivian DTB + 高通侧 `copro_*` |

**推测**：Vivian 在 swanbox 里。依据是它的设备树里有 SerDes 供电和 `hmd-hotplug`（检测头显是否插上），说明摄像头和屏幕是隔着一条 SerDes 线缆连过来的。

### 可能的数据通路（推测）

- **摄像头**：头显摄像头 → SerDes → Vivian CSI RX → ISP → NPU / DSP 跑追踪 → 位姿结果经 PCIe 送到高通。
- **显示**：高通渲染 → DSI → Vivian DSI RX → DPU（畸变校正、透视合成）→ DSI TX → SerDes → 头显 OLED。

## 头显侧

| 部件 | 数量 | 证据 |
|---|---|---|
| OLED 屏 | 2（推测，每眼一块），BOE | Vivian 的 `oled-*` 供电、2 × DPU；`VstService.cfg` |
| RGB 透视摄像头 | 2 | `rgb0-camera`、`rgb1-camera` |
| 6DoF 追踪摄像头 | 4 HD + 2 SD | `6dofhd0-3`、`6dofsd0-1` |
| 眼动摄像头 | 4 | `et0-3-camera` |
| 深度 | dToF + iToF 结构光 | `dtof-camera`、`itof-structure-camera` |
| 无线 MCU | nRF52833 | `mcu52833-1v8` 供电 |
| 接近传感器 | 有 | `psensor-3v0` 供电 |
| 按键 | 表冠按键 | 高通侧 `bytedance,crownkey` |

## 高通侧和 Vivian / 头显相关的驱动

| 模块 | 推测作用 |
|---|---|
| `copro_pcie`、`copro_boot`、`copro_hdma` | PCIe 链路、给 Vivian 加载固件并启动、DMA |
| `copro_virtio`、`copro_vtty`、`copro_liteipc`、`copro_literpc`、`copro_litequeue` | 和 Vivian 之间的通信通道 |
| `copro_sensor`、`copro_als`、`copro_mesh`、`copro_thermal`、`copro_pm`、`copro_reset`、`copro_ramdump`、`copro_rmtfs`、`copro_nv`、`copro_diag` | 传感器、环境光、网格数据、温控、电源、复位、崩溃转储、远程文件系统、NV 存储、诊断 |
| `vivid`、`vivid_fw_mgr` | 未知；DT 里有 `bytedance,vivid` 和 `vivid-thermal-hub` |
| `lsfpga` | low speed FPGA，可能对应 `lrfpga` 分区 |
| `hmd_pm` | 头显电源管理 |
| `bytegpu` | 未知 |

## 待回答的问题

1. Vivian 的物理位置（swanbox 还是头显）。
2. `canoe` 的商品名，以及上游 Linux 对它的支持情况。
3. 高通和 Vivian 之间显示走 DSI 还是别的通路。
4. `vivid` 是什么。
5. 头显侧有哪些芯片：SerDes 解串器型号、显示驱动 IC、`lrfpga` 对应的 FPGA。
6. `copro_*` 的消息格式和共享内存布局（架构已梳理，见 [docs/protocol/copro.md](../protocol/copro.md)）。
