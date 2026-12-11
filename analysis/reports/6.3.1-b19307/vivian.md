# Vivian 协处理器

由 `analysis/scripts/55_vivian.py` 生成。

OTA 里有一组分区不属于高通启动链，而是字节跳动自研芯片 **Vivian** 的固件。它们都使用自定义的 `PART_INFO` 容器头。

## PART_INFO 容器

| 分区 | 头大小 | 数据偏移 | 数据大小 | type 字段 | 密钥 blob 名 |
|---|---:|---:|---:|---:|---|
| `kernel` | 0xd0 | 0x1000 | 477,449,407 | 2 | `` |
| `uboot` | 0xd0 | 0x1000 | 483,376 | 2 | `` |
| `spl` | 0xd0 | 0x1000 | 199,824 | 2 | `` |
| `sbl` | 0xd0 | 0x1000 | 119,728 | 2 | `` |
| `scp_fw` | 0xd0 | 0x1000 | 111,452 | 2 | `` |
| `c_ddr` | 0xd0 | 0x1000 | 517,132 | 2 | `` |
| `lrfpga` | 0x230 | 0x1000 | 444,430 | 0x145bfb21f4c674b | `` |

大多数镜像 type=2，数据区开头 4 字节等于数据大小；`lrfpga` 的头更大（0x230），格式不同。熵值显示这些数据不是整体加密的（约 6.2–6.9 bit/byte）。

## 启动链字符串

- `spl`：`Anti-rollback`；`Chip Life Cycle`；`VIVIAN.BOOT.%s`
- `sbl`：`Anti-rollback`；`Chip Life Cycle`；`VIVIAN.BOOT.%s`；`VIVIAN_OPCODE_SCREEN_CONFIG`；`VIVIAN_SEC_BIN_HEAD`；`VIVIAN_SPIBOOT_MAXLENGTH`
- `uboot`：`Anti-rollback`；`Bytedance Vivian ASIC Board`；`Chip Life Cycle`；`VIVIAN.BOOT.%s`；`jenkins-Daily-vendor-swan-rls-w-mol-6.3.0-20261102-swan-VKSA+user-Ofull-41`

## `kernel` 分区里的 FIT 镜像

- 偏移：0x2000，大小：477,445,311 字节
- description：`Bytedance Vivian SWAN FIT Image`

| 子镜像 | description | type | arch | compression | load | 大小 |
|---|---|---|---|---|---|---:|
| `kernel` | Kernel | kernel | arm64 | none | 0x280000000 | 477,366,280 |
| `fdt@0` | SWAN DTB | flat_dt | arm64 | none | 0x27fe00000 | 77,318 |

## Vivian 设备树

- model：`Bytedance Vivian ASIC SWAN Board`
- compatible：`bytedance,vivian-asic-swan`
- CPU：8 × `arm,cortex-a55`
- bootargs：`earlycon=uart8250,mmio32,0x40d02000 console=ttyS0,115200n8 nokaslr clk_ignore_unused no_console_suspend`
- 设备树源码行数：4497

### 摄像头节点（14 个）

`rgb0-camera`, `rgb1-camera`, `6dofhd0-camera`, `6dofhd1-camera`, `6dofhd2-camera`, `6dofhd3-camera`, `6dofsd0-camera`, `6dofsd1-camera`, `et0-camera`, `et1-camera`, `et2-camera`, `et3-camera`, `dtof-camera`, `itof-structure-camera`

### 供电域（从 regulator 名推断外设）

`6dof0-avdd`, `6dof0-dovdd`, `6dof0-dvdd`, `dtof-avdd`, `dtof-dovdd`, `dtof-dvdd`, `dtof-ldr-xclr`, `dtof-vrld`, `et01-avdd`, `et01-dovdd`, `et01-dvdd`, `itof-avdd`, `itof-dovdd`, `itof-dvdd`, `mcu52833-1v8`, `oled-avdd`, `oled-iovcc`, `oled-vdcom`, `oled-vss`, `psensor-3v0`, `rgb0-vana1`, `rgb0-vana2`, `rgb0-vdig`, `rgb0-vif`, `sensor-1v8`, `sensor-3v3`, `serdes-1v2`, `serdes-1v8`

### SoC 外设节点（去掉地址后）

`aonss_reset`, `bd_console`, `bd_log_buffer`, `brpc_AP_slave_vdev`, `brpc_SH_master_vdev`, `camera_mcu`, `camera_mcu_debug_ss`, `cpu-mon`, `cpu_reboot`, `cpudma-mon`, `cpuss_crg`, `cpuss_reset`, `csimono_ss`, `csirgb_ss`, `csitx_ss`, `ddr-devfreq`, `ddr-mon`, `ddr_opp-table0`, `ddrc-mon`, `dpu`, `dpu-mon`, `dsirx_ss`, `dsitx_ss`, `dsp`, `dsp_opp-table0`, `dspdam-mon`, `gen-pools-dev`, `global-timer`, `gpio`, `i2c`, `i3c`, `im_ipc_0`, `im_ipc_1`, `im_pm_ctrl_0`, `im_pm_ctrl_1`, `ioss_crg`, `ioss_io_contol_reset`, `isp`, `isp-mon`, `isp-wrapper-mon`, `lite_queue`, `literpc_local_master_vdev`, `literpc_local_slave_vdev`, `noc-mon`, `npu-mon`, `pl320`, `power-domains`, `power-domains-test-dev`, `sca`, `sca-mon`, `sdhci`, `sensorhub`, `serial`, `sh_pl320`, `sh_station_dev`, `sh_sys_reg0_reset`, `sh_sys_reg1_reset`, `spi`, `syscon`, `te600`, `top_crg`, `top_reset`, `vivian-edac-cpu`, `vivian-edac-noc`, `vivian-edac-sca`, `vivian-power-device`, `vivian-ramdump`, `vivian-shdata`, `vivian_firewall`, `vivian_hdma`, `vivian_iatu`, `vivian_ipc`, `vivian_msi_heartbeat`, `vivian_npu`, `watchdog`

## Vivian 内核

- `Linux version 5.10.162-00594-gf1f19d1bffa (smartcm@dc01-pc-t82e-n045) (aarch64-none-linux-gnu-gcc (GCC) 12.3.1 20230626 [ revision ], GNU ld (GNU Binutils) 2.40.0.20230627) #2 SMP PREEMPT Fri Dec 4 02:44:01 CST 2026`
- Image 大小：477,366,280 字节（未压缩，内含 initramfs）

### initramfs @ 0xd0f40c

3048 个条目，2380 个普通文件，合计 438.4 MiB。

| 目录 | 大小 (MiB) |
|---|---:|
| `sdcard/HandTracking` | 69.6 |
| `usr/bin` | 61.6 |
| `sdcard/sensor` | 41.8 |
| `lib/libpico_controller_tracking.pxr.so` | 24.9 |
| `usr/share` | 24.1 |
| `lib/firmware` | 24.0 |
| `system/etc` | 19.4 |
| `lib/libSlamTravel.so` | 17.5 |
| `lib/libstdc++.so.6.0.30` | 17.5 |
| `data/eyetracking` | 17.4 |
| `lib/libSlamV2.so` | 17.4 |
| `data/local` | 15.2 |
| `lib/libvsim.so` | 15.1 |
| `lib/libHandTracking.so` | 13.3 |
| `usr/lib` | 12.4 |
| `lib/libpxreyetracking.phoenix.so` | 11.9 |
| `lib/libc.so.6` | 11.0 |
| `lib/libvivian_npu_runtime.so` | 6.6 |
| `lib/libcommon.so` | 3.1 |
| `lib/libDofAeAlgo.so` | 2.4 |
| `lib/modules` | 2.2 |
| `etc/config` | 1.3 |
| `lib/libvivianvst.so` | 0.7 |
| `bin/busybox` | 0.7 |
| `usr/sbin` | 0.6 |

<details><summary>关键文件（内核模块、固件、程序）</summary>

- `bin/busybox`
- `bin/chattr`
- `bin/compile_et`
- `bin/lsattr`
- `bin/mk_cmds`
- `data/eyetracking/models/centerdet_swanp06_s96nf8_with_radius_nonorm_regscore_formula_triple_head_ptq_260112.bdmodel`
- `data/eyetracking/models/jointseg_bin_glint_combine_swanp05_c280s96_w8a8_qat_v1_0606.bdmodel`
- `etc/config/vivian_dpu_algo_cfg.json`
- `etc/init.d/S01syslogd`
- `etc/init.d/S02klogd`
- `etc/init.d/S02sysctl`
- `etc/init.d/S21literpcns`
- `etc/init.d/S31coredump`
- `etc/init.d/S32daemon`
- `etc/init.d/S33ddrdaemon`
- `etc/init.d/rcK`
- `etc/init.d/rcS`
- `etc/inittab`
- `init`
- `lib/firmware/cameraFirmware-0x0.bin`
- `lib/firmware/cameraFirmware-0x8.bin`
- `lib/firmware/cameraFirmware-0xa.bin`
- `lib/firmware/component_info.json`
- `lib/firmware/configData-0x0.bin`
- `lib/firmware/configData-0x8.bin`
- `lib/firmware/configData-0xa.bin`
- `lib/firmware/dsp0_fw.elf`
- `lib/firmware/dsp1_fw.elf`
- `lib/firmware/dsp2_fw.elf`
- `lib/firmware/dsp3_fw.elf`
- `lib/firmware/sensorhub.bin`
- `lib/firmware/sensorhub_jxw.bin`
- `lib/firmware/sensorhub_jxw_imu56686.bin`
- `lib/libpico_controller_tracking.pxr.so`
- `lib/libvivian_npu_runtime.so`
- `lib/libvivianvst.so`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/crypto/aes_generic.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/crypto/cbc.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/crypto/ctr.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/crypto/ecb.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/crypto/md5.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/crypto/sha1_generic.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/crypto/sha512_generic.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/crypto/xts.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/clocksource/timer-bytedance-test.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/crypto/te/te_crypto.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/dma/dmatest.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/media/platform/imvision_aiisp/linux-ext/ai_isp_pmctrl/pmctrl_gpiod.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/media/platform/imvision_aiisp/linux-ext/ipc/im_ipc.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/media/platform/imvision_aiisp/linux-ext/socbridge/socbridge_core/socbridge_core.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/media/platform/imvision_aiisp/linux-ext/socbridge/socbridge_lsbus/socbridge_lsbus.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/mtd/chips/chipreg.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/mtd/mtd.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/mtd/nand/nandcore.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/mtd/nand/spi/spinand.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/mtd/parsers/ofpart.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/mtd/spi-nor/spi-nor.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/soc/bytedance/vivian_power/vivian_ddr_devfreq.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/soc/bytedance/vivian_power/vivian_mini_ipc.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/soc/bytedance/vivian_power/vivian_pmstub.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/soc/bytedance/vivian_power/vivian_pmu.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/drivers/spi/spi-cadence-xspi.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/lib/crypto/libaes.ko`
- `lib/modules/5.10.162-00594-gf1f19d1bffa/kernel/lib/crypto/libdes.ko`
- `sbin/badblocks`
- `sbin/dumpe2fs`
- `sbin/e2freefrag`
- `sbin/e2fsck`
- `sbin/e2undo`
- `sbin/e4crypt`
- `sbin/filefrag`
- `sbin/fsck`
- `sbin/logsave`
- `sbin/mke2fs`
- `sbin/mklost+found`
- `sbin/resize2fs`
- `sbin/tune2fs`
- `usr/bin/1952x2112_vr_dfs_l.json`
- `usr/bin/1952x2112_vr_dfs_r.json`
- `usr/bin/1952x2112_vr_l.json`
- `usr/bin/1952x2112_vr_r.json`
- `usr/bin/2220_2292_split_dfs_l.json`
- `usr/bin/2220_2292_split_dfs_r.json`
- `usr/bin/2220_2292_split_l.json`
- `usr/bin/2220_2292_split_r.json`
- `usr/bin/2220x2292-P04_dsi.json`
- `usr/bin/2220x2292-P05EVB_dsi.json`
- `usr/bin/2220x2292_dsi.json`
- `usr/bin/3552x3840_RGB-bypass_dsi.json`
- `usr/bin/3552x3840_RGB_dsi.json`
- `usr/bin/DofAeService`
- `usr/bin/DofAeShow`
- `usr/bin/DofDump`
- `usr/bin/EyeTrackingClient`
- `usr/bin/EyeTrackingService`
- `usr/bin/PowerManagerService`
- `usr/bin/RPCClient`
- `usr/bin/RPCServer`
- `usr/bin/TrackingClientControllerTracking`
- `usr/bin/TrackingClientHandTracking`
- `usr/bin/TrackingClientSensor`
- `usr/bin/TrackingClientSlam`
- `usr/bin/TrackingClientSwift`
- `usr/bin/TrackingService`
- `usr/bin/VstCtl`
- `usr/bin/VstService`
- `usr/bin/ap_sensor_service`
- `usr/bin/ap_sensor_test`
- `usr/bin/ap_station_test_main`
- `usr/bin/ap_timer_sync_test`
- `usr/bin/atool`
- `usr/bin/atrace`
- `usr/bin/autoswitch_l.json`
- `usr/bin/autoswitch_mode6_l.json`
- `usr/bin/autoswitch_mode6_r.json`
- `usr/bin/autoswitch_r.json`
- `usr/bin/autoswitch_rgb_nonsplit_l.json`
- `usr/bin/autoswitch_rgb_nonsplit_r.json`
- `usr/bin/bist12_gamma_off_l.json`
- `usr/bin/bist12_gamma_off_r.json`
- `usr/bin/bist12_l.json`
- `usr/bin/bist12_r.json`
- `usr/bin/bist7_gamma_off_l.json`
- `usr/bin/bist7_gamma_off_r.json`
- `usr/bin/bist7_gamma_on_bpc12_l.json`
- `usr/bin/bist7_gamma_on_bpc12_r.json`
- `usr/bin/bist7_gamma_on_l.json`
- `usr/bin/bist7_gamma_on_r.json`
- `usr/bin/brp_test`
- `usr/bin/bytetime_test`
- `usr/bin/cac_reverse_l.json`
- `usr/bin/cac_reverse_r.json`
- `usr/bin/cameraManService`
- `usr/bin/cameraUnitTest`
- `usr/bin/cdpService`
- `usr/bin/cdpUnitTest`
- `usr/bin/cdps`
- `usr/bin/cds_test`
- `usr/bin/cds_watchdog`
- `usr/bin/cifsiostat`
- `usr/bin/clut_l.json`
- `usr/bin/clut_r.json`
- `usr/bin/cmTest`
- `usr/bin/coredump.gdb`
- `usr/bin/coredump_fault.gdb`
- `usr/bin/cotest`
- `usr/bin/daemon`
- `usr/bin/dat2elf`
- `usr/bin/ddr_daemon`
- `usr/bin/default-P04_dsi.json`
- `usr/bin/default-P05EVB_dsi.json`
- `usr/bin/default-SL-SYBOE_dsi.json`
- `usr/bin/default-SL_dsi.json`
- `usr/bin/default-SYBOE_dsi.json`
- `usr/bin/default_dsi.json`
- `usr/bin/default_l.json`
- `usr/bin/default_r.json`
- `usr/bin/device_manager`
- `usr/bin/display_manager`
- `usr/bin/dsitool`
- `usr/bin/dsptool`
- `usr/bin/dump_threads.sh`
- `usr/bin/dvfs_test`
- `usr/bin/efuseinfo.sh`
- `usr/bin/flick_data_service`
- `usr/bin/flicker_test.sh`
- `usr/bin/fusermount`
- `usr/bin/gcore`
- `usr/bin/gdb`
- `usr/bin/gdb-add-index`
- `usr/bin/gen_mem_cache`
- `usr/bin/gen_mem_demo`
- `usr/bin/gpiodetect`
- `usr/bin/gpiofind`
- `usr/bin/gpioget`
- `usr/bin/gpioinfo`
- `usr/bin/gpiomon`
- `usr/bin/gpioset`
- `usr/bin/hotplugtest`
- `usr/bin/imvision_test`
- `usr/bin/iostat`
- `usr/bin/ipc_test`
- `usr/bin/ipcrm`
- `usr/bin/ipcs`
- `usr/bin/ldd`
- `usr/bin/libvivianvst_test`
- `usr/bin/lite_rpc_clt`
- `usr/bin/lite_rpc_ns`
- `usr/bin/lite_rpc_svr`
- `usr/bin/log_manager`
- `usr/bin/logsync_service`
- `usr/bin/lq_client`
- `usr/bin/lq_oc`
- `usr/bin/lq_server`
- `usr/bin/mcu_log`
- `usr/bin/memtester`
- `usr/bin/mmc`
- `usr/bin/mode11_l.json`
- `usr/bin/mode11_r.json`
- `usr/bin/mode5_l.json`
- `usr/bin/mode5_r.json`
- `usr/bin/mode9_l.json`
- `usr/bin/mode9_r.json`
- `usr/bin/mpstat`
- `usr/bin/mr.sh`
- `usr/bin/mts_dsitxperf_dsi.json`
- `usr/bin/mts_dsitxperf_l.json`
- `usr/bin/mts_dsitxperf_r.json`
- `usr/bin/mts_loopback_0_l.json`
- `usr/bin/mts_loopback_0_r.json`
- `usr/bin/mts_loopback_cphy_dsi.json`
- `usr/bin/mts_loopback_dsi.json`
- `usr/bin/nv_client`
- `usr/bin/nv_client.sh`
- `usr/bin/nv_client_test.sh`
- `usr/bin/pd_test`
- `usr/bin/perf`
- `usr/bin/pidstat`
- `usr/bin/power_manager`
- `usr/bin/prepare_alg_cfg.sh`
- `usr/bin/process_coredump.sh`
- `usr/bin/process_manager`
- `usr/bin/reg_dump`
- `usr/bin/remote_fs.sh`
- `usr/bin/remote_fs_mount`
- `usr/bin/remote_fs_tools`
- `usr/bin/ring_buffer_ipc_clt`
- `usr/bin/ring_buffer_ipc_svr`
- `usr/bin/rpmsg_test`
- `usr/bin/rz`
- `usr/bin/sadf`
- `usr/bin/sar`
- `usr/bin/sched.sh`
- `usr/bin/sched_demo`
- `usr/bin/sensor_reader_example`
- `usr/bin/sensorhub_tool`
- `usr/bin/service_ctrl`
- `usr/bin/service_log`
- `usr/bin/sh_spi4_test.sh`
- `usr/bin/shmfifo_demo`
- `usr/bin/slsh`
- `usr/bin/smartring_client`
- `usr/bin/smartring_server`
- `usr/bin/station_local_test`
- `usr/bin/station_server`
- `usr/bin/strace`
- `usr/bin/strace-log-merge`
- `usr/bin/sz`
- `usr/bin/tapestat`
- `usr/bin/test_brp.sh`
- `usr/bin/test_ht.sh`
- `usr/bin/test_slam_demo.sh`
- `usr/bin/test_stream.sh`
- `usr/bin/timer_sync_server`
- `usr/bin/tmf_0.txt`
- `usr/bin/tombstone_observer`
- `usr/bin/trace`
- `usr/bin/trace_demo`
- `usr/bin/vivian3DLUTJson.json`
- `usr/bin/vivian_diag_server`
- `usr/bin/vivian_diag_test`
- `usr/bin/vivian_npu_firmware_daemon`
- `usr/bin/vivian_npu_monitor`
- `usr/bin/vivian_npu_peak_power`
- `usr/bin/vivian_npu_profiling_data_parser`
- `usr/bin/vivian_npu_runtime_regression`
- `usr/bin/vivian_npu_trigger_model`
- `usr/bin/vr_no_dfs_l.json`
- `usr/bin/vr_no_dfs_r.json`
- `usr/bin/wakelock_hand`
- `usr/bin/wakelock_slam`
- `usr/bin/xrp-test`
- `usr/bin/zip`
- `usr/bin/zip_alg_metrics`
- `usr/bin/zipcloak`
- `usr/bin/zipnote`
- `usr/bin/zipsplit`
- `usr/lib/libvivian_property.so`
- `usr/sbin/flash_erase`
- `usr/sbin/flash_lock`
- `usr/sbin/flash_unlock`
- `usr/sbin/flashcp`
- `usr/sbin/mtd_debug`
- `usr/sbin/mtdinfo`
- `usr/sbin/mtdpart`
- `usr/sbin/nanddump`
- `usr/sbin/nandtest`
- `usr/sbin/nandwrite`
- `usr/sbin/spidev_test`
- `usr/sbin/ubiattach`
- `usr/sbin/ubiblock`
- `usr/sbin/ubicrc32`
- `usr/sbin/ubidetach`
- `usr/sbin/ubiformat`
- `usr/sbin/ubihealthd`
- `usr/sbin/ubimkvol`
- `usr/sbin/ubinfo`
- `usr/sbin/ubinize`
- `usr/sbin/ubirename`
- `usr/sbin/ubirmvol`
- `usr/sbin/ubirsvol`
- `usr/sbin/ubiupdatevol`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_config.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_rtos.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_1.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_10.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_2.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_4.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_4_5_6_7.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_5.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_5_6_7.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_6.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_7.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_8.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_8_9_10.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_imx906_left_0_9.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_ov50e_left_1_1.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_ov50e_left_1_2.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_ov50e_left_1_5.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/aiisp_tuning_ov50e_left_1_6.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/swan_imx906_left_10.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/swan_imx906_left_4.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/swan_imx906_left_5.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/swan_imx906_left_6.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/swan_imx906_left_7.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/swan_imx906_left_8.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/swan_imx906_left_9.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/swan_ov50e_left_5.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip0/swan_ov50e_left_6.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_config.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_rtos.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_1.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_10.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_2.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_4.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_4_5_6_7.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_5.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_5_6_7.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_6.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_7.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_8.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_8_9_10.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_imx906_right_0_9.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_ov50e_right_1_1.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_ov50e_right_1_2.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_ov50e_right_1_5.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/aiisp_tuning_ov50e_right_1_6.bin`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/swan_imx906_right_10.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/swan_imx906_right_4.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/swan_imx906_right_5.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/swan_imx906_right_6.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/swan_imx906_right_7.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/swan_imx906_right_8.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/swan_imx906_right_9.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/swan_ov50e_right_5.tlf`
- `usr/share/camera/tests/config/externISP/A200/firmware/chip1/swan_ov50e_right_6.tlf`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_C3DNRFirmwareFilter_01.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_C3DNRFirmwareFilter_02.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_C3DNRFirmwareFilter_03.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_C3DNRFirmwareFilter_04.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_C3DNRFirmwareFilter_05.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_CBPCFirmwareFilter.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_CColorMatrixFirmwareFilter.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_CDemosaicFirmwareFilter.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_CDigitalGainFirmwareFilter.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_CEEFirmwareFilter.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_CHNRFirmwareFilter.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_CLTMFirmwareFilter.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_CRGB2YUVFirmwareFilter.cfg`
- `usr/share/camera/tests/config/rgb/memory/modules/out_random_CRawDenoiseFirmwareFilter.cfg`

</details>

