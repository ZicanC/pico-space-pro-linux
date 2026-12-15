# 硬件支持矩阵

每项记录：芯片型号、设备树节点、驱动来源、固件依赖、测试证据、维护状态。

状态取值：`待识别` → `已识别` → `有上游驱动` / `需移植` / `需自研` → `已验证`

## swanbox（计算单元）

| 组件 | 芯片 / 型号 | 设备树节点 | 驱动来源 | 固件依赖 | 证据 | 状态 |
|---|---|---|---|---|---|---|
| 主 SoC | 高通 `canoe` / `canoep`（msm-id 0x294 / 0x295），商品名待核实 | `qcom,canoe` | 原厂 GKI 6.12 + vendor 模块；上游待查 | 高通启动链、`modem`、`dsp` 等 | props.md、dt.md | 已识别 |
| CPU 架构 | ARM64 | | | | 内核为 ARM64 Image | 已识别 |
| GPU | Adreno（`msm_kgsl`、`msm_drm`）；另有 `bytegpu.ko` 作用未知 | | 原厂 kgsl；上游可能用 Freedreno / Turnip | 待查 | inventory.md | 已识别（型号待查） |
| 内存 / 存储 | | | | | | 待识别 |
| Wi‑Fi / 蓝牙 | | | | `bluetooth` 分区 | | 待识别 |
| 基带 / DSP | | | | `modem`、`dsp` 分区 | | 待识别 |
| USB | | | | | | 待识别 |
| 音频 | | | | | | 待识别 |
| 电池 / 充电 | | | | | | 待识别 |
| 温控 / 散热 | | | | | | 待识别 |

| XR 协处理器 Vivian | 字节跳动 Vivian ASIC，8 × Cortex-A55 + NPU/DSP/ISP/DPU | `bytedance,vivian-asic-swan` | 跑原厂 Linux 5.10，高通侧由 `copro_*` 驱动管理 | `spl`、`sbl`、`uboot`、`kernel`、`scp_fw`、`c_ddr` | vivian.md | 已识别 |
| 高通–Vivian 链路 | PCIe | | `copro_pcie`、`copro_boot`、`copro_hdma` 等（GPL 模块，源码可请求） | Vivian 全套固件 | inventory.md、vivian.md | 已识别 |

## swan（头显）

| 组件 | 芯片 / 型号 | 连接方式 | 驱动来源 | 固件依赖 | 证据 | 状态 |
|---|---|---|---|---|---|---|
| 主机–头显链路 | SerDes（方案代号 "SL"），由 Vivian 端驱动 | 线缆 | Vivian 固件内 | | Vivian DT `serdes-*` 供电、`hmd-hotplug`；`VstService.cfg` | 已识别（型号待查） |
| 显示（双目） | 2 × OLED（推测），面板厂商 BOE | Vivian DSI TX → SerDes（推测） | Vivian DPU | `lrfpga`?、`dcp`? | Vivian DT `oled-*`、2 × DPU；`VstService.cfg` `screen=BOE` | 推测 |
| 光学 / 畸变校正 | | | | | | 待识别 |
| 追踪摄像头 | 4 HD + 2 SD | Vivian CSI | Vivian 固件 | | Vivian DT | 已识别（型号待查） |
| 透视摄像头 | 2 RGB | Vivian CSI | Vivian 固件 | | Vivian DT | 已识别（型号待查） |
| IMU | | | | | | 待识别 |
| 眼动追踪 | 4 路摄像头 | Vivian CSI | Vivian 固件 | | Vivian DT | 已识别（型号待查） |
| 深度 | dToF + iToF 结构光 | Vivian | Vivian 固件 | | Vivian DT | 已识别（型号待查） |
| 手柄连接 | nRF52833（推测） | | | | Vivian DT `mcu52833` 供电 | 推测 |
| 音频 | | | | | | 待识别 |

需要确认的细节：刷新率、分辨率、同步方式、校准数据格式、数据接口。模拟器里用的值（如每眼 3552×3840、标称 72 Hz）见 [B11–B19 显示计划](../../stages/stageB/docs/display-plan.md)，都还没有在真机上确认（M6）。
