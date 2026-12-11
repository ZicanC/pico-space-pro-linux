# PICO Space Linux

为 **PICO Space Pro** 研究原生 GNU/Linux 移植的可行性，并逐步实现硬件驱动、OpenXR Runtime 和空间计算桌面。

> **状态：阶段 0 / 1（固件盘点与只读分析）**
> 本项目是独立的社区研究项目，**不是** PICO 官方项目，也未获得 PICO 官方支持或认可。

## 设备结构

PICO Space Pro 由两部分组成，用线缆连接：

| 部件 | 代号 | 内容 |
|---|---|---|
| 头显 | `swan` | 显示与追踪硬件（屏幕、光学、摄像头、IMU 等），**不含计算单元** |
| 主机盒 | `swanbox` | 计算单元（SoC、内存、存储、网络、电池等） |

所以 Linux 移植的目标是 **swanbox 上的 SoC**，头显是它的外设，需要驱动它的显示与追踪链路。详见 [docs/hardware/device-architecture.md](docs/hardware/device-architecture.md)。

## 目前进度

- [x] 获取官方完整 OTA 包 SpaceOS 6.3.1（`b19307`，Android 16），已校验 MD5 和 SHA-256：[manifests/](manifests/)
- [x] 只读解析 payload 分区清单（63 个分区）：[docs/firmware/6.3.1-b19307.md](docs/firmware/6.3.1-b19307.md)
- [ ] 解包分区镜像，识别内核、设备树、build.prop
- [ ] 确认 SoC / GPU 型号，建立硬件支持矩阵：[docs/hardware/support-matrix.md](docs/hardware/support-matrix.md)
- [ ] 最小 RootFS 在 QEMU 中启动

完整路线见 [ROADMAP.md](ROADMAP.md)，每天的工作记录见 [docs/research-log/](docs/research-log/)。

## 仓库结构

```
docs/          研究文档：固件报告、硬件矩阵、研究日志、官方合作
tools/         自研分析工具（MIT）
manifests/     固件校验清单（只有哈希，不含固件）
kernel/        内核配置与补丁（阶段 3 起）
drivers/       驱动（阶段 4 起）
rootfs/        RootFS 构建（阶段 3 起）
monado/        OpenXR Runtime 集成（阶段 5 起）
compositor/    空间桌面 / 合成器（阶段 5 起）
tests/         测试与验证记录
```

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
3. **不发布专有内容**：原厂固件、专有二进制、密钥、设备序列号和校准数据都不进仓库。见 [SECURITY.md](SECURITY.md)。
4. **温控先于佩戴**：没有可靠的温控和电源管理，不做佩戴测试。

## 许可证

本仓库中自研的工具和文档使用 [MIT](LICENSE)。内核修改及第三方组件遵循各自原有的许可证。
