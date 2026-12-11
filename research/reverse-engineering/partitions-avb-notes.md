# 剩余分区识别 + AVB 链分析（SpaceOS 6.3.1 b19307）

> 纯静态分析，仅本地。未写入任何校准内容、序列号或设备标识。哈希只给 SHA-256 前 16 位（公钥 blob 给完整摘要，按任务要求）。
> 镜像目录：`work/6.3.1-b19307/images/`；文件系统：`/Volumes/psl-casefs/6.3.1-b19307/fs/`。
> 工具：`work/tools/avb/avbtool.py`；临时 FAT 解析脚本放在 scratchpad（没有进仓库）。从 dcp 解出的两个 .mbn 放在 `work/re/parts/dcp/image/`（只在本地）。

---

## (a) 剩余分区识别

### 总表

| 分区 | 大小 | 容器 | 内容 | 谁加载 | SHA-256 前 16 位 |
|---|---:|---|---|---|---|
| `lrfpga` | 450,560 | PART_INFO（0x230 字节头）+ 原始比特流 | **Gowin GW1N-9C 比特流**，盒子侧（box）低速 FPGA | 见下文“未确定点”：分区用 `copro_block_device` 标签；内容与 `lsfpga.ko` 用 `request_firmware` 加载的 `/vendor/firmware/lsfpga_box_mainline.bin` **逐字节相同** | `fad08e816593202d` |
| `dcp` | 8 MiB | FAT12（扇区 4096 B，2027 个簇，无卷标）| `/image/dcp.mbn`（790,712 B）+ `/image/dcp_dtb.mbn`（69,432 B），高通 **Display Co-Processor** 固件（RISC-V ELF，machine 0xf3）及其 DTB | **XBL**：`FS/FS_FATFS/DCP_BIN_PARTITION/IMAGE_SET_A/0:/image/dcp.mbn`；xbl_config 有 `DCP`/`DCP_CFG`/`DCP_DTB` 条目 | `76e92bf7732eb4ee` |
| `pdp` | 376,832 | 高通 MBN（ELF32，e_machine=0，第 0 段是 hash/签名段，flags 0x7000000）| 高通 **PDP**（CPU 集群电源/DVFS 协处理器）固件，**Zephyr OS**，build `kac-pdp-1.32.11-…`；负责集群冷启动、BCL 降频、OEM 电压调整 | XBL 启动链 + CPUCP（`cpucp` 里有 `DVFS: Cluster not online but pdp loading done`、`AP2PDP_MBOX`、`PDP watchdog bite`）| `4843f3ded63b8355` |
| `pdp_cdb` | 16,384 | 高通 MBN（ELF32 arm，一个 0x5d 字节的 LOAD 段 + hash 段）| PDP 的 **ConfigDB**（配置数据库，PDP 固件里有 `PDP_DDR_CMD_DB`、`…Set from ConfigDB`）| 同 pdp | `4ef0a8be352baae7` |
| `bluetooth` | 8 MiB | FAT | 高通蓝牙固件 | vendor fstab：挂到 `/vendor/bt_firmware`（vfat，ro，slotselect）| `bb22adccb89a1e5d` |
| `modem` | 350 MiB | FAT | 高通 modem/外设固件（firmware_mnt）| vendor fstab：挂到 `/vendor/firmware_mnt` | `de5487b0a7a3f139` |
| `soccp` | 8 MiB | FAT | 高通 SoCCP 固件 `soccp.mbn` + `soccp_dtb.mbn` | XBL：`FS/FS_FATFS/SOCCP_BIN_PARTITION/IMAGE_SET_A/1:/image/soccp.mbn`；Android 侧还会挂到 `/vendor/soccp_firmware` | `d27d4a3230e08219` |
| `kernel`/`uboot`/`spl`/`sbl`/`scp_fw`/`c_ddr` | — | PART_INFO（0xd0 字节头）| Vivian 启动链（已在 vivian.md 里）| `/vendor/bin/bootsrv` 打开 `/dev/block/by-name/{kernel,uboot,spl,sbl,scp_fw,c_ddr}_{a,b}` 和 `c_misc`，再通过 `/dev/cboot`、`/dev/copro_spi` 推给 Vivian | 见 images.md |

images.md 里标成 “unknown: Par archive data” 的就是 PART_INFO 容器（`file` 把 “PAR” 魔数误判成了 Par 压缩包）；“DOS/MBR … MSWIN4.1” 的就是 FAT 分区。到这一步，images.md 里已经没有没识别的分区了。

### PART_INFO 头（修正 / 补充 vivian.md）

`vivian.md` 里写的 “type 字段 = 0x145bfb21f4c674b” 是把 lrfpga 签名块的头 8 个字节误读成了 type。字段布局如下（全部小端）：

| 偏移 | 0xd0 头（kernel/uboot/spl/sbl/scp_fw/c_ddr）| 0x230 头（lrfpga）|
|---|---|---|
| 0x00 | `"PART_INFO"`，补零到 16 字节 | 同左 |
| 0x10 | u64 hdr_size = 0xd0 | u64 hdr_size = 0x230 |
| 0x18 | u64 data_off = 0x1000 | 同左 |
| 0x20 | u64 = 1（版本？）| u64 = 1 |
| 0x28 | u64 data_size | u64 data_size = 444,430 |
| 0x30 | u64 type = 2，后面填零 | **0x200 字节的高熵块**（0x30–0x22f）|
| 0xc8 | u32 **payload 的 CRC32**（6 个镜像都验证通过）| — |
| hdr_size | u32 **头部 CRC32，覆盖 [0, 0xd0)**（已验证）| 0x230–0xfff 全是零；payload 的 CRC32/SHA-1/SHA-256/SHA-512/MD5 都**不在**头里 |

- 0xd0 头只有 CRC，没有签名；Vivian 侧的安全校验在 payload 里面（spl/sbl/uboot 里有 mbedtls ECDSA/SHA、`VIVIAN_SEC_BIN_HEAD`、`Anti-rollback`、`prim_uboot_key_blob0` 等字符串）。
- lrfpga 的 0x200 字节块大小正好等于 RSA-4096 的签名长度。推测是对 payload 的 RSA-4096 签名（也可能是加密过的摘要）。**没有验证**。

### lrfpga 证据

- payload（0x1000 起，444,430 B）开头是 `FF…FF A5C3`（Gowin 同步字），紧接着是 `06 00 00 00 11 00 48 1B`，也就是“校验 IDCODE”命令 + IDCODE **0x1100481B = Gowin GW1N(R)-9C**。payload 后面 2034 字节全是 0。
- `payload == /vendor/firmware/lsfpga_box_mainline.bin`，逐字节相同（payload 的 SHA-256 前 16 位是 `a2573966839b8fe5`）。
- `lsfpga.ko`（vendor_dlkm，compatible `linux,ls-fpga-manager`）的字符串：`lsfpga_box_mainline.bin`、`lsfpga_box_evba_gy.bin`、`lsfpga_box_evbb_gy.bin`、`gw_i2c_read_version`、`fpga-managed program page %zu/%zu`、`emflash program error`、`box_i2c_jtag_prog`。也就是说驱动通过 I²C-JTAG 编程盒子侧的 Gowin FPGA，固件取自 `/vendor/firmware`。
- `init.picovr.rc` 里为 `/sys/class/lsfpga/{box_i2c_jtag_prog,lsfpga_reset,reg_dump}` 和 `/dev/lsfpga_diag` 设置权限。
- SELinux：`/dev/block/…/by-name/lrfpga_[ab]` 的标签是 `copro_block_device`，和 Vivian 的 kernel/uboot/spl/sbl/scp_fw/c_ddr/nv/otp/c_misc 同一类。能访问这个标签的域有 `bootsrv`、`copronv`、`hal_bootctl`、`update_engine_common`。
- HMD 侧还有一个 FPGA 比特流：`/system/etc/fpgabin/Signed_FPGA_GY_LS_HMD_PVT_…_b97.bin`（517,469 B）。它带 0x141 字节的私有签名头，后面同样是 GW1N-9C 比特流（IDCODE 相同）。由 `system_ext/lib64/libstationopticsservice.so` 处理（字符串里有 `/system/etc/fpgabin`、`fpga need update`、`EraseFpgaFlash`、`/dev/lsfpga_diag`）。
- 在 vendor/system_ext/odm/vendor_dlkm/system_dlkm/Vivian rootfs 的二进制里，以及 Vivian 的 kernel/uboot/spl/sbl/scp_fw/c_ddr、ABL、XBL 镜像里，都**找不到**字符串 `lrfpga`。`bootsrv` 里写死的分区列表也没有 lrfpga。

### dcp / pdp 证据

- dcp.mbn 的段表：hash 段 + 7 个 LOAD 段（vaddr 0xa00d0000…）+ 末尾签名段（flags 0x2000000），是标准的高通签名 MBN。字符串里有 `dcp-dbg: dcp_init success`、`DSI ROI updated`、`synx_initialize`、`Unsupported UBWC version` 等，说明是给显示控制器（DPU/DSI）做早期显示 / 帧处理的协处理器。
- XBL 字符串：`DCP partition available`/`not available`、`DCP_BIN_PARTITION`、`DCP_DTB`。XBL 里还嵌了 OEM 签名证书链（组织字段是 ByteDance，CN 形如 `Pico.secureboot_keys.swan.secureboot.ca`），说明高通安全启动用的是 OEM 密钥。
- SELinux 把 `dcp_[ab]`、`pdp_[ab]`、`pdp_cdb_[ab]` 标成 `vendor_custom_ab_block_device`，这是普通的 A/B 自定义分区，没有专门的 HLOS 用户。

### (a) 的未确定点

1. **启动时谁读 `lrfpga_[ab]` 分区**：Android 侧找不到直接引用。候选有三个：① 只由 OTA（update_engine）写入、作为备份/恢复用，运行时驱动走 `/vendor/firmware`；② 由 `copronv` 或 Vivian 侧通过 remotefs 读取（没找到证据）；③ 路径名在运行时拼接（`bootsrv` 有 `%s/%s%s_%s` 一类的格式串，但没找到 `lrfpga` 这个片段）。下一步可以反汇编 `bootsrv` / `copro_nvsrv`，看它们怎样打开块设备。
2. lrfpga 的 0x200 字节块到底是什么签名、谁来验签：没确定。
3. 0xd0 头 0x20 处的 u64 = 1 是什么意思（版本？），没确定。

---

## (b) AVB 分析

`avbtool.py info_image` 的完整输出存在 scratchpad（`/private/tmp/claude-501/s/720432452983/scratchpad/avb/vbmeta.txt`、`footers.txt`）。另外跑了 `avbtool.py verify_image --image vbmeta.img --follow_chain_partitions`：**所有签名、hash、hashtree 都验证通过**（boot、recovery、odm、product、system、system_ext、system_dlkm、vendor、vendor_dlkm、dtbo、init_boot、vendor_boot、pvmfw）。

### 公钥（摘要只对 AVB 公钥 blob 计算，blob 长 1032 B，RSA-4096）

| 记号 | SHA-1 | SHA-256 | 用于 |
|---|---|---|---|
| K_boot | `5d0296186fe81755ba9c45ddc527841c68060f9a` | `861f0cbe1134b9c2e2fa9a61bd298c79e81e7a51df90f7c4515891003b25f70d` | 顶层 `vbmeta`、`boot`、`recovery` |
| K_sys | `f746e496a6b85952815098105b2880bde796b481` | `5d5c2461dadd8fe994419fbd14791c4c4be1440101944a9c1259467d6ce4bc58` | `vbmeta_system`、`vbmeta_vendor`、`vbmeta_odm` |
| K_test | `2597c218aae470a130f61162feaae70afd97f011` | `7728e30f50bfa5cea165f473175a08803f6a8346642b5aa10913e9d9e6defef6` | `pvmfw` 的 footer。**等于 AOSP 公开测试密钥 `testkey_rsa4096`**（用 avbtool `extract_public_key` 比对过）|

K_boot 和 K_sys 都不是 AOSP 测试密钥（`testkey_rsa2048` / `testkey_rsa4096` 都比对过）。顶层 vbmeta 由 K_boot 签名，信任根是 ABL/TEE 里的 OEM 密钥（锁定状态下 ABL 用它验证顶层 vbmeta）。

### 链结构

```
vbmeta  (SHA256_RSA4096, K_boot, RI=0, flags=0)
├─ chain boot          loc=3  K_boot   → boot.img footer：已签名，RI=1793491200，hash 描述符(boot)
├─ chain recovery      loc=1  K_boot   → recovery.img footer：已签名，RI=1，hash(recovery)
├─ chain vbmeta_system loc=2  K_sys    → RI=1793491200
│     hash(pvmfw) + hashtree(system, system_ext, product)
├─ chain vbmeta_vendor loc=5  K_sys    → RI=1793491200
│     hashtree(vendor, vendor_dlkm, system_dlkm)
├─ chain vbmeta_odm    loc=6  K_sys    → RI=1793491200
│     hashtree(odm)
├─ hash dtbo           （直接内嵌在顶层 vbmeta）
├─ hash init_boot      （直接内嵌）
└─ hash vendor_boot    （直接内嵌）
```

- 算法：所有签名都是 SHA256_RSA4096；hash/hashtree 都用 sha256；dm-verity v1，数据块和哈希块都是 4096，FEC roots = 2。
- **Flags**：所有 vbmeta 头和所有描述符的 flags 都是 **0**。也就是 `HASHTREE_DISABLED`(1) 和 `VERIFICATION_DISABLED`(2) 都没有置位，没有 `DO_NOT_USE_AB` 一类的标志。
- **回滚索引**：1793491200 = 2026-11-01 00:00 UTC 的 Unix 时间戳，等于安全补丁日期（这是 Android 常见做法）。占用的位置：0（顶层 vbmeta，RI=0）、1（recovery，RI=1）、2（system）、3（boot）、5（vendor）、6（odm）。位置 4 没用。
- `init_boot`、`vendor_boot`、`dtbo`、`system*`、`vendor*`、`product`、`odm` 的 footer 都是**未签名的**（Algorithm NONE），只是给构建工具用的描述，真正的信任来自上一级 vbmeta 里的描述符。
- `boot`、`recovery`、`pvmfw` 的 footer 带签名。
- `dsp`（ext4，挂到 `/vendor/dsp`）和 `secretkeeper` **没有 AVB footer**，也没有被任何 vbmeta 引用。dsp 是 Android 侧的数据分区，不在 AVB 保护范围内（以后分析时要注意这一点）。
- 高通固件分区（xbl/abl/tz/hyp/aop/dcp/pdp/…）不归 AVB 管，由高通安全启动（MBN hash 段 + OEM 证书链）验证。Vivian 分区（kernel/uboot/spl/sbl/scp_fw/c_ddr/lrfpga）也不归 AVB 管，由 Vivian 自己的 ROM/SPL 链校验（ECDSA + OTP 防回滚，见 vivian.md）。

### ABL 里和 AVB / 解锁有关的证据（abl.img 偏移 0x1078 处有 LZMA 压缩的 FV，解压后 671,944 B，只放在 scratchpad）

- 用的是高通 edk2 `QcomModulePkg/Library/avb/libavb`。字符串：`Device is unlocked, Skipping boot verification`、`State: Unlocked, AvbSlotVerify returned %a, continue boot`、`chained vbmeta image has non-zero flags`、`The boot loader is unlocked and software integrity cannot be guaranteed…`，以及完整的 `androidboot.vbmeta.{device_state,digest,hash_alg,public_key_digest,avb_version}` cmdline 参数。
- fastboot 命令：有 `flashing lock`、`flashing lock_critical`、`flashing get_unlock_ability`、`flashing avb_custom_key`、`oem flashing-lock`、**`oem unlock-token`**、`GenerateToken`（随机数 + Base64）、`KmCertStatus`、`IsAllowUnlock is %d`、`Error Reading FRP partition`。
- **ABL 里找不到 `flashing unlock`、`flashing unlock_critical`、`oem unlock` 这几个字符串**（直接扫原始字节确认过）。推测解锁要走厂商的挑战-应答流程：设备生成 token → 厂商签名 → `oem unlock-token`，而且前提是 FRP 里的 “OEM 解锁” 开关允许（`get_unlock_ability`）。**这是推断，没有反汇编确认**。

### 对“启动自定义 boot / vendor_boot / init_boot”意味着什么

| 想改的镜像 | 由谁背书 | 锁定设备上 | 解锁设备上 |
|---|---|---|---|
| `boot`（GKI 内核）| boot 自己的签名 footer（K_boot），并被顶层 vbmeta 的 chain 描述符（loc 3）固定公钥 | 必须用 K_boot 私钥重签，做不到 → 验证失败，**拒绝启动** | ABL 允许继续启动（只是验证错误）；可以用自己的密钥签 footer 或者不签 |
| `init_boot` | 顶层 vbmeta 里的 hash 描述符 | 改了 digest 就要重签**顶层 vbmeta**（K_boot），做不到 → 拒绝 | 可以启动；推荐同时刷一个设了 `--flags 2`（关闭验证）的顶层 vbmeta，或者用自己的密钥重做顶层 vbmeta |
| `vendor_boot` | 同上（顶层 vbmeta 的 hash 描述符）| 拒绝 | 同上 |
| `dtbo` | 同上 | 拒绝 | 同上 |
| `system`/`vendor`/`odm`/…（dm-verity）| vbmeta_system / vendor / odm（K_sys）| 拒绝（hashtree 或签名不匹配）| 可以；改顶层 vbmeta 的 flags=1/2 就能关掉 verity。注意 ABL 会拒绝 flags 非零的 **chained** vbmeta，所以只能在顶层 vbmeta 上关闭 |
| 降级到更老的固件 | 回滚索引（位置 2/3/5/6 = 2026-11-01）| RI 比设备里存的值小就会被拒绝 | 解锁后通常不强制回滚检查 |

结论：
1. 锁定状态下，任何自定义 boot/init_boot/vendor_boot/dtbo 都会被 AVB 拒绝。所有路径最终都依赖 K_boot（OEM 私钥），没有可替换的入口。`avb_custom_key` 命令虽然存在，但按 AOSP 的规则，只有**解锁之后**才允许刷自定义根密钥。
2. **一定要先解锁 bootloader**。解锁之后：最省事的做法是刷 自定义 boot/vendor_boot/init_boot + 一个用 `avbtool make_vbmeta_image --flags 2 …` 生成的顶层 vbmeta（关闭验证）；更干净的做法是用自己的密钥重签顶层 vbmeta 和 boot footer，然后通过 `flashing avb_custom_key` 刷入（这样有可能得到 yellow 状态，具体要看 ABL 实现，**没验证**）。
3. 真正的障碍是能不能解锁：ABL 看起来只有 token 解锁（`oem unlock-token`），没有标准的 `flashing unlock`。如果没有厂商发的 token，上面这些都做不到。这一点需要在真机上确认 `fastboot flashing get_unlock_ability` 和 `oem unlock-token` 的行为（**本任务禁止碰真机**，只列为待确认）。
4. 不管解没解锁，Vivian 侧的镜像都不归 AVB 管，由 Vivian 自己的 SPL/SBL/uboot 链（ECDSA + OTP 防回滚）把关；替换它们和 Android 的解锁状态无关。

### (b) 的未确定点

- ABL 的解锁流程（token 格式、签名方、是否需要联网）没有反汇编。
- `flashing avb_custom_key` 是否真的可用、自定义密钥是否会被 KeyMint 作为 yellow 状态接受，没确认。
- 回滚索引存在哪里（RPMB 还是 TEE），没确认。
- `recovery` 是独立分区（RI=1，loc 1），在 A/B 设备上是否真的被用到没确认（file_contexts 里有 `recovery_[ab]`）。

---

## 可公开摘要（待主会话审核）

> 只含结构性事实，不含密钥材料、校准数据、设备标识或固件内容。本会话**没有**发布任何内容。

- `lrfpga` 分区 = PICO 私有 `PART_INFO` 容器（0x230 字节头：魔数 `PART_INFO`，hdr_size 0x230，data_off 0x1000，data_size；0x30–0x22f 是 512 字节的签名样数据块），payload 是 **Gowin GW1N-9C**（IDCODE 0x1100481B）的 FPGA 比特流，和 `/vendor/firmware/lsfpga_box_mainline.bin` 完全相同。这个文件由 `lsfpga.ko`（低速 FPGA 管理器，通过 I²C-JTAG 编程盒子侧 FPGA）加载。
- 普通 `PART_INFO` 头（0xd0 字节，Vivian 的 kernel/uboot/spl/sbl/scp_fw/c_ddr）：0x28 处是 data_size，0x30 处是 type=2，0xc8 处是 payload 的 CRC32，0xd0 处是头部 [0,0xd0) 的 CRC32。
- `dcp` = FAT12（4 KiB 扇区），装着高通 Display Co-Processor 固件 `image/dcp.mbn` + `image/dcp_dtb.mbn`（RISC-V），由 XBL 加载。
- `pdp` / `pdp_cdb` = 高通 PDP（CPU 电源/DVFS 协处理器，Zephyr 固件）及其 ConfigDB，属于高通平台组件，不是 PICO 私有的。
- `bluetooth` / `modem` / `soccp` = 标准高通 FAT 固件分区。
- AVB：顶层 `vbmeta`（SHA256_RSA4096）链接 `boot`(loc 3)、`recovery`(loc 1)、`vbmeta_system`(loc 2)、`vbmeta_vendor`(loc 5)、`vbmeta_odm`(loc 6)，并直接内嵌 `dtbo`、`init_boot`、`vendor_boot` 的 hash 描述符。system/system_ext/product/vendor/vendor_dlkm/system_dlkm/odm 都用 dm-verity（sha256，4K 块，FEC）。所有 flags 都是 0（验证全部开启）。回滚索引用安全补丁日期的时间戳。
- 两把 OEM AVB 密钥（RSA-4096）：一把签顶层 vbmeta/boot/recovery，另一把签 vbmeta_system/vendor/odm。`pvmfw` 的 footer 用 AOSP 公开测试密钥签名，但它的 hash 被固定在 vbmeta_system 里。
- 结论：锁定设备上无法启动自定义 boot/init_boot/vendor_boot/dtbo（都要用 OEM 密钥重签）。必须先解锁 bootloader；解锁后可以用关闭验证的 vbmeta 或自己的密钥。ABL 里能看到 `oem unlock-token` 一类的 token 解锁命令，看不到标准的 `flashing unlock` 字符串，解锁能不能做到还没确认。
- Vivian 协处理器的镜像和 FPGA 比特流都不在 AVB 保护范围内，有各自独立的校验机制。
