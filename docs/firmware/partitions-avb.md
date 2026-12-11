# 专有分区与 AVB 启动验证（SpaceOS 6.3.1 b19307）

> 只含结构性事实：不含密钥材料、校准数据、设备标识或固件内容。依据为固件静态分析，未经实机验证。
> 对应 issue #4（剩余专有分区）、#5（AVB）。

## 剩余分区

| 分区 | 结论 | 由谁加载 |
|---|---|---|
| `lrfpga` | PICO 私有 `PART_INFO` 容器（见下），payload 是 **Gowin GW1N-9C**（IDCODE `0x1100481B`）FPGA 比特流，与 `/vendor/firmware/lsfpga_box_mainline.bin` 相同 | `lsfpga.ko`（低速 FPGA 管理器，经 I²C-JTAG 给盒子侧 FPGA 编程） |
| `dcp` | FAT12（4 KiB 扇区），高通 Display Co-Processor 固件 `image/dcp.mbn`、`image/dcp_dtb.mbn`（RISC-V） | XBL |
| `pdp` / `pdp_cdb` | 高通 PDP（CPU 电源 / DVFS 协处理器，Zephyr 固件）及其 ConfigDB；高通平台组件，不是 PICO 私有 | 高通启动链 |
| `bluetooth` / `modem` / `soccp` | 标准高通 FAT 固件分区 | 高通 |

### PART_INFO 容器头

| 类型 | 头长 | 布局 |
|---|---|---|
| 普通（Vivian 的 `kernel`、`uboot`、`spl`、`sbl`、`scp_fw`、`c_ddr`） | 0xd0 | 魔数 `PART_INFO`；0x10 hdr_size；0x28 data_size；0x30 type = 2；0xc8 payload 的 CRC32；0xd0 头部 [0, 0xd0) 的 CRC32；数据从 0x1000 开始 |
| `lrfpga` | 0x230 | 魔数 `PART_INFO`，hdr_size 0x230，data_off 0x1000，data_size；0x30–0x22f 为 512 字节签名样数据块 |

## AVB 链

```
vbmeta（SHA256_RSA4096，OEM 密钥 A）
├── chain → boot           (rollback loc 3, 密钥 A)
├── chain → recovery       (loc 1, 密钥 A)
├── chain → vbmeta_system  (loc 2, OEM 密钥 B) → system, system_ext, product, system_dlkm（dm-verity）, pvmfw（hash）
├── chain → vbmeta_vendor  (loc 5, 密钥 B)     → vendor, vendor_dlkm（dm-verity）
├── chain → vbmeta_odm     (loc 6, 密钥 B)     → odm（dm-verity）
└── hash 描述符：dtbo, init_boot, vendor_boot
```

- dm-verity：sha256，4 KiB 块，带 FEC。
- 所有 vbmeta 的 flags 都是 0：验证和 hashtree 全部开启。
- 回滚索引使用安全补丁日期的时间戳。
- 两把 OEM AVB 密钥（RSA-4096）：A 签顶层 vbmeta / boot / recovery，B 签 vbmeta_system / vendor / odm。`pvmfw` 的 footer 用 AOSP 公开测试密钥签名，但它的 hash 被固定在 vbmeta_system 里。

## 对启动自定义镜像意味着什么

| 想改的镜像 | 锁定设备 | 解锁设备 |
|---|---|---|
| `boot` | 需要密钥 A 重签 → 拒绝 | 可以 |
| `init_boot` / `vendor_boot` / `dtbo` | 需要重签顶层 vbmeta（密钥 A）→ 拒绝 | 可以，建议配合关闭验证的 vbmeta（`avbtool make_vbmeta_image --flags 2`）或自己的密钥 |
| `system` / `vendor` / `odm` 等 | hashtree / 签名不匹配 → 拒绝 | 可以，顶层 vbmeta flags 关闭 verity |
| 降级到更老固件 | 回滚索引更小 → 拒绝 | 通常不强制 |

结论：

1. **锁定状态下无法启动任何自定义 boot / init_boot / vendor_boot / dtbo**，所有路径都依赖 OEM 私钥。
2. **必须先解锁 bootloader。** ABL 里能看到 `oem unlock-token` 一类的 token 解锁命令，**看不到标准的 `flashing unlock` 字符串**——解锁很可能需要厂商提供的 token，能否做到尚未确认（已列入官方咨询）。
3. Vivian 协处理器的镜像和 FPGA 比特流不在 AVB 保护范围内，有各自独立的校验机制；替换它们与 Android 的解锁状态无关。
