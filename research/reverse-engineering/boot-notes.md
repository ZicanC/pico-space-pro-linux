# Vivian 启动流程还原笔记（仅本地，不发布）

来源：`vendor/bin/bootsrv`（剥离，但 MiniDebugInfo 可恢复 94 个函数名）、`copro_boot.ko`、`copro_reset.ko`、AP 设备树。
反汇编在 `boot/`（`bs_*.s` = bootsrv，`kb_*.s` = copro_boot，`kr_*.s` = copro_reset），工具 `boot/mdi.py`、`boot/fn.sh`。

## 1. 参与者

| 部件 | 作用 |
|---|---|
| `copro_reset.ko` | 上电/断电/复位时序（GPIO）、心跳、复位任务、时间同步 |
| `copro_boot.ko`（`/dev/cboot`） | 给 bootsrv 提供：PCIe DMA、GPIO、IMEM 启动信息、内核命令行；用信号把"去启动"交给 bootsrv |
| `copro_hdma.ko` | PCIe HDMA 实际搬运 |
| `bootsrv`（`init.copro.rc`：`/vendor/bin/bootsrv auto`，early-init 启动） | 读分区、按 Vivian 的请求发送镜像（SPI 或 PCIe） |
| `/dev/copro_spi` | SPI 启动通道（ioctl 类型 `'k'`：`0x40206b00`、`0x40016b01`） |
| `/dev/copmic_iic0`、`/dev/copmic_iic1` | 访问 Vivian 侧 PMIC（上电自检） |

## 2. 硬件连线（AP 设备树）

```
copro_reset {
    reset_gpio      = <&pmh0110_f_gpios 14 0>;   // PMH0110F_GPIO14_AP2V_RESET
    pmic_gpio       = <&pmh0110_f_gpios 13 0>;   // PMH0110F_GPIO13_PMIC_SHDN
    vph_gpio        = <&pmih010x_gpios 2 0>;     // PMIH0108_GPIO2_VPH_EN（主电源）
    ap2max77851_en0 = <&tlmm 98 0>;              // Vivian 侧 PMIC（MAX77851）使能
    hard_reset_enable = "enable";
};
copro_boot   { ap2v_err_gpio = <&tlmm 156 0>; copmic_i2c_switch_io = <&tlmm 201 0>; };
copro_ramdump{ v2ap_err_gpio = <&tlmm 158 1>; };
copro_pcie_dev { copro_wake-gpio = <&tlmm 64 1>; };
```

PMIC（bootsrv 帮助文本）：
- `/dev/copmic_iic0`（I2CHUB）：PMIC1 @0x3c，PMIC3 @0x60
- `/dev/copmic_iic1`（qup2）：PMIC2 @0x3c
- PMIC1 BUCK_STAT0(0xD0)：MIPI_0V75 / DDR_VDDQ_0V5 / DDR_1V05 / LDOIN_1V32 / LDOIN_0V85 全部 POK 才算正常
- PMIC2 LDO_STAT0(0xB9)：LCD1_1V8 / LCD2_1V8 / AON_VDDIO_1V8 / LDO_1V2 / DDR_VDD1_1V8 / MIPI_1V2 / LDO_1V8
- `copmic_i2c_switch_io` 推测是 PMIC I2C 总线在 AP 和 Vivian 之间的切换开关

## 3. 冷启动时序（`do_copro_poweron`）

1. 打开时钟（`do_copro_clkenable`）。
2. `vph_gpio` = 1（主电源）。
3. `pmic_gpio` = 1（解除 PMIC 关断）。
4. `ap2max77851_en0` = 1，**msleep(50)**，再 = 0（使能脉冲）。
5. `env_trigger_copro_boot(...)` 三次，每次等 bootsrv 完成：
   - 第一次 SPI 启动（超时参数 60）
   - 第二次 SPI 启动（60）
   - PCIe 启动（参数 1, 260）
6. 任一阶段失败打印 `trigger copro ... boot error` 并进入错误处理。

**推测**：Vivian BootROM 在 DDR 和 PCIe endpoint 准备好之前只能走 SPI，所以前两级（很可能是 spl、c_ddr/sbl）经 SPI，
DDR 初始化后 PCIe 可用，其余镜像（uboot、kernel + cmdline、scp_fw）经 PCIe。具体哪一级走哪条路由 Vivian 的请求决定，待真机日志确认。

断电（`do_copro_powerdown_seq`）：先经 liteipc（msg id 0x130d）发断电通知，等 2 秒，再关时钟和 GPIO。
热复位（`do_copro_warmrst`）：复位 GPIO 拉高 → 约 10 次短延时 → 拉低 → 延时 → 拉高。
复位任务（`reset_copro_task`）：移除 PCIe EP → 断电 → 重新上电启动；会记录电池电量和电压。

## 4. 内核 ↔ bootsrv：用信号做调用

- bootsrv 启动后用 ioctl 6 登记自己的 PID（内核检查进程名必须是 `bootsrv`）。
- 内核 `trigger_copro_boot` / `env_trigger_copro_boot`：结果占位写 0x5a5a，`find_task_by_vpid` → `send_sig_info` 把命令发给 bootsrv，然后等待。
- bootsrv 做完后用 ioctl 7 交回结果。

## 5. `/dev/cboot` ioctl

全部是 `_IOW('I', nr, 88 字节)` = `0x40584900 + nr`。

| nr | 作用 |
|---|---|
| 0 | DMA 写入 Vivian：`{.., void *buf @+0x08, u64 copro_addr @+0x10, u64 len @+0x18, ..}` → `copro_hdma_send(dir=1)` |
| 1 | DMA 从 Vivian 读出（dir=2） |
| 2 | 设置 GPIO（按 DT 属性名，如 `spi_iosync_gpio`） |
| 3 | 读启动信息：高通 IMEM（`qcom,msm-imem`）+0x70，16 字节 |
| 4 | 写启动信息：同上 |
| 5 | 保存镜像版本 / 触发 |
| 6 | 登记 bootsrv PID |
| 7 | bootsrv 交回命令执行结果 |
| 8 | 触发启动 |
| 9 | 取 Vivian 内核命令行 |
| 10 | 追加命令行（≤ 0x19000 字节） |

DMA 前内核会等 HDMA 就绪（每 50 ms 查一次，最多 1 秒）。用户缓冲区直接传入（bootsrv 传的是 mmap 分区得到的地址）。

## 6. PCIe 启动协议（bootsrv `vbpcie_*`，经 liteipc）

请求和回复都是 **7 个 u32**（正好一个 liteipc 通道的数据寄存器）。

Vivian → AP 请求：
| 字 | 含义 |
|---|---|
| 0 | 命令（低位）+ 标志（bit24–25） |
| 2 | 镜像编号 |
| 3–4 | 64 位目标地址（Vivian 物理地址） |
| 5（低 16 位） | 序号 |

命令：`1` = 下载镜像，`3` = 屏幕配置，`4` = 空操作；其他值报 "not support cmd"。等待请求超时 5 秒（500 × 10 ms）。

AP → Vivian 回复：`{0x10630f01, u64（全局值，待查）, 镜像编号, 结果, 0, 序号}`。

镜像编号（`/dev/block/by-name/` 表）：

| id | A 槽 | B 槽（id+6） |
|---|---|---|
| 0 | sbl_a | sbl_b |
| 1 | spl_a | spl_b |
| 2 | c_ddr_a | c_ddr_b |
| 3 | uboot_a | uboot_b |
| 4 | kernel_a | kernel_b |
| 5 | scp_fw_a | scp_fw_b |

发送一个镜像（`cdev_pcieboot_img_process`）：
1. 镜像 4（kernel）之前先处理命令行：从 `c_misc` 分区读动态命令行 → ioctl 10 追加 → ioctl 9 取回完整命令行 → DMA 给 Vivian。
2. 打开分区，`get_rawpart_info` 解析 PART_INFO 头（"partition header check success"）。
3. mmap 数据区，按每段最多 0x1900_0000 字节，经 ioctl 0 DMA 到 **请求里给的目标地址**（加已发送偏移）。
4. 回复结果。

## 7. SPI 启动协议（`vbspi_*`、`*_iosync`）

- 帧带 CRC32（`copro_crc32`），标记字节 0x5a / 0xa5，状态 0x5a5a。
- 用 GPIO（`spi_iosync_gpio`，经 cboot ioctl 2）做收发节拍同步。
- 操作：`_get_status`、`_download_img`、`_go`；对应测试用例 `spi_boot_tc0001…0006`。
- 支持 frame 和 gpio 两种模式（日志 "SPI Boot frame mode" / "SPI Boot gpio mode"）。
- SPI 路径还会对比镜像 MD5（`is_img_change`）、读写 `c_misc`、读 NV。

## 8. 其他

- 启动模式（SPI / PCIe）来自 IMEM 启动信息（ioctl 3），由更早的引导程序（XBL/UEFI）写入。
- 屏幕配置请求时，bootsrv 调用 `libbddisplay`：`bddisplay_check_power_state`、`bddisplay_copro_boot_display_on`。
- 失败时 bootsrv 会做 SPI DFX 转储到 `/data/copro/spidfx`。

## 9. 对基础层的含义

要在主线 Linux 上把 Vivian 启动起来，需要：
1. 上电时序：4 个 GPIO 按上面的顺序和延时操作（主线 gpio/regulator 即可）。
2. SPI 启动：一个 SPI 控制器 + 上面的帧协议（用户态即可实现，前提是有 spidev 类接口和同步 GPIO）。
3. PCIe 链路建立后：HDMA（DesignWare eDMA/HDMA，主线有 `dw-edma` 驱动，可评估复用）+ liteipc 门铃。
4. 一个用户态加载器替代 bootsrv：读 A/B 分区、解析 PART_INFO、响应 Vivian 的请求。

**真机风险**：上电时序直接控制 Vivian 的 PMIC 供电。顺序或延时出错可能损坏硬件。
在拿到官方资料或确认时序之前，基础层**不应该自己驱动这几个 GPIO**；更稳妥的做法是先让原厂系统把 Vivian 启动起来，
只研究启动之后的通信。

## 10. 未解决

- 两个 SPI 阶段各送哪些镜像（需要真机日志）
- `env_trigger_copro_boot` 参数（60、260）的确切含义（超时？阶段号？）
- PCIe 回复里的 u64 全局值
- PART_INFO 头被 bootsrv 校验的字段
- SPI 帧格式细节
