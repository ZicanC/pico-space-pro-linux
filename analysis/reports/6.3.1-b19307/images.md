# 分区镜像清单

由 `analysis/scripts/20_identify_images.py` 生成。类型按文件头魔数判断。

| 分区 | 大小 (MiB) | 类型 | SHA-256（前 16 位） |
|---|---:|---|---|
| `system` | 9540.2 | erofs | `3e1f053a4afe0945` |
| `product` | 2296.1 | erofs | `321cf1339338983c` |
| `system_ext` | 1270.0 | erofs | `b36d2193adc48dd0` |
| `vendor` | 630.6 | erofs | `c52dd6db7c52cc28` |
| `kernel` | 455.3 | unknown: Par archive data | `d20b067780a6f5f8` |
| `modem` | 350.0 | unknown: DOS/MBR boot sector, code offset 0x3c+2, OEM-ID "MSWIN4.1",  | `de5487b0a7a3f139` |
| `odm` | 276.9 | erofs | `869c00ccfef1dbce` |
| `recovery` | 100.0 | android-boot | `25ce8c0d3d7e3cef` |
| `boot` | 96.0 | android-boot | `858565d8e34e5310` |
| `vendor_boot` | 96.0 | vendor-boot | `ea4b0ec7c0c7caec` |
| `dsp` | 74.0 | ext4 | `c9e588cdf498c5cc` |
| `system_dlkm` | 50.4 | erofs | `d1e631c45ec28440` |
| `vendor_dlkm` | 46.4 | erofs | `d1ce46b89110e6c3` |
| `dtbo` | 35.0 | dtbo-table | `b80d65688b3b97a7` |
| `bluetooth` | 8.0 | unknown: DOS/MBR boot sector, code offset 0x3c+2, OEM-ID "MSWIN4.1",  | `bb22adccb89a1e5d` |
| `dcp` | 8.0 | unknown: DOS/MBR boot sector, code offset 0x3c+2, OEM-ID "MSWIN4.1",  | `76e92bf7732eb4ee` |
| `init_boot` | 8.0 | android-boot | `29ebc8a47f45d96f` |
| `soccp` | 8.0 | unknown: DOS/MBR boot sector, code offset 0x3c+2, OEM-ID "MSWIN4.1",  | `d27d4a3230e08219` |
| `tz` | 4.0 | elf (aarch64) | `f4e0f309c89d23f3` |
| `keymaster` | 3.0 | elf (aarch64) | `8f3952ce1da2463a` |
| `uefi` | 2.7 | elf (arm32) | `259e13af644b981c` |
| `hyp` | 1.6 | elf (aarch64) | `44913560e6a2b4e2` |
| `xbl` | 1.1 | elf (aarch64) | `01bfa8cf181f2a0b` |
| `secretkeeper` | 1.0 | elf (aarch64) | `b8d81cae1225fbce` |
| `pvmfw` | 0.9 | android-boot | `6fb7945e6c7ee1cc` |
| `xbl_ramdump` | 0.9 | elf (aarch64) | `c57104a900b05447` |
| `secure_ta` | 0.5 | elf (aarch64) | `661d2d461a3e5e69` |
| `c_ddr` | 0.5 | unknown: Par archive data | `71dc05b2ab113aca` |
| `uboot` | 0.5 | unknown: Par archive data | `0a7425bf773d35cd` |
| `cpucp` | 0.4 | elf (riscv) | `5c2d418e710e9a59` |
| `lrfpga` | 0.4 | unknown: Par archive data | `fad08e816593202d` |
| `aop` | 0.4 | elf (riscv) | `7b86a3f08d486c9e` |
| `xbl_config` | 0.4 | elf (machine 0x1) | `3f304ad383f27a31` |
| `pdp` | 0.4 | elf (machine 0x0) | `4843f3ded63b8355` |
| `abl` | 0.2 | elf (arm32) | `c5e42830b8fd5b44` |
| `tme_fw` | 0.2 | elf (riscv) | `4b00a1ea65f82d6b` |
| `uefisecapp` | 0.2 | elf (aarch64) | `55043de626e3744c` |
| `spl` | 0.2 | unknown: Par archive data | `40ffc9d747444a82` |
| `shrm` | 0.2 | elf (riscv) | `74145f6c16df499d` |
| `tz_qti_config` | 0.1 | elf (aarch64) | `274eca99a28e9c48` |
| `sbl` | 0.1 | unknown: Par archive data | `4da4d2ad91aa5b05` |
| `scp_fw` | 0.1 | unknown: Par archive data | `9eff00d215b6351e` |
| `featenabler` | 0.1 | elf (aarch64) | `359741362f133cf0` |
| `spuservice` | 0.1 | elf (aarch64) | `14cfb69d0f70a042` |
| `hyp_ac_config` | 0.1 | elf (aarch64) | `1de9edc95c64b853` |
| `soccp_debug` | 0.1 | elf (riscv) | `49055ae100411d36` |
| `qupfw` | 0.1 | elf (hexagon) | `dd38af86fc911c9e` |
| `tz_ac_config` | 0.1 | elf (aarch64) | `4c3c1a83cc2313c7` |
| `vbmeta` | 0.1 | avb-vbmeta | `69d166e4fe0d9e8e` |
| `vbmeta_system` | 0.1 | avb-vbmeta | `188be23048eafe30` |
| `vbmeta_vendor` | 0.1 | avb-vbmeta | `08207253c170df2b` |
| `devcfg` | 0.1 | elf (aarch64) | `204097d6928deeb7` |
| `tme_config` | 0.0 | elf (riscv) | `b6191a8c941f701f` |
| `xbl_ac_config` | 0.0 | elf (aarch64) | `586e4dbd0b97f23c` |
| `imagefv` | 0.0 | elf (arm32) | `9a98b8cab3d578e8` |
| `aop_config` | 0.0 | elf (riscv) | `398925627775319e` |
| `soccp_dcd` | 0.0 | elf (riscv) | `2d6bddb13594dfe8` |
| `cpucp_dtb` | 0.0 | elf (machine 0x1) | `256e69a0db94413b` |
| `pdp_cdb` | 0.0 | elf (arm32) | `4ef0a8be352baae7` |
| `multiimgoem` | 0.0 | elf (arm32) | `509a5e218b226208` |
| `multiimgqti` | 0.0 | elf (arm32) | `1e9adaf708e9182a` |
| `tme_seq_patch` | 0.0 | elf (machine 0x1) | `35d85544a7938909` |
| `vbmeta_odm` | 0.0 | avb-vbmeta | `5d6d11ace49b7c19` |

## 按类型统计

| 类型 | 数量 |
|---|---:|
| elf | 34 |
| unknown: | 11 |
| erofs | 7 |
| android-boot | 4 |
| avb-vbmeta | 4 |
| vendor-boot | 1 |
| ext4 | 1 |
| dtbo-table | 1 |
