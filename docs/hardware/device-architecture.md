# 设备结构：swan 与 swanbox

## 已知

| 部件 | 代号 | 内容 | 来源 |
|---|---|---|---|
| 头显 | `swan` | 显示与追踪硬件，**不含计算单元** | 项目发起人确认 |
| 主机盒 | `swanbox` | 计算单元 | 项目发起人确认 |

FCC 文件中两部分都使用型号 **B3110**，并标注为组合设备（composite device）。据媒体报道，头显本身没有 Wi‑Fi，无线模块都在主机盒里。

## 从 OTA 包中观察到的（6.3.1 / b19307）

- 构建指纹为 `Pico/swan/swan:16/...`，`pre-device=swan`。
- 包里有完整的高通启动链和基带：`xbl`、`abl`、`tz`、`hyp`、`aop`、`uefi`、`modem`、`dsp` 等，还有完整的 Android 系统（`system`、`vendor`、`product` …）。

既然头显不含计算单元，这些分区只能运行在 **swanbox 的 SoC** 上。所以推测：

> **推测（待验证）**：OTA 中的代号 `swan` 指的是整个产品，而不只是头显；这个包是写入 swanbox 的系统固件。

旁证：一个第三方 OTA 查询工具在推导 build type 时同时判断了 `swan` 和 `swanbox` 两个 product 名，说明 `swanbox` 作为 product 名在原厂代码里存在。

## 头显侧可能的固件

头显里虽然没有应用处理器，但显示和追踪链路通常有自己的控制器（FPGA、显示桥接芯片、传感器 MCU）。包里有几个分区名可能和它们有关：

| 分区 | 大小 | 猜测 | 状态 |
|---|---|---|---|
| `lrfpga` | 0.4 MiB | 左右眼（L/R）显示链路的 FPGA 比特流？ | 待验证 |
| `dcp` | 8 MiB | Display Co‑Processor？ | 待验证 |
| `pdp` / `pdp_cdb` | 0.4 MiB | 未知 | 待验证 |
| `soccp` / `soccp_dcd` / `soccp_debug` | 8 MiB | 高通 SoC 协处理器（较新平台常见） | 待验证 |
| `cpucp` / `cpucp_dtb` | 0.4 MiB | 高通 CPU 控制处理器（较新平台常见） | 待验证 |

这些只是根据名字的猜测，需要解包后看内容、看设备树和 init 脚本里谁在加载它们。

## 待回答的问题

1. swanbox 上的 `ro.product.device` / `ro.product.name` 是 `swan` 还是 `swanbox`？（解包 `vendor` / `odm` 后查 `build.prop`）
2. SoC 具体型号？（设备树 `compatible`、`vendor` 中的平台名、内核 config）
3. 头显和主机盒之间的线缆走什么协议？（DisplayPort / MIPI 桥接 / USB / 私有协议）
4. 头显上的传感器（摄像头、IMU、眼动）由谁采集：头显内的控制器聚合后上传，还是直接挂在 SoC 上？
5. 头显侧的固件是由 swanbox 在开机时下发，还是固化在头显里？
