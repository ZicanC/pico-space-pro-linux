# 文件系统清单

由 `analysis/scripts/70_inventory.py` 生成。只记录名称，不含文件内容。

## 各分区 / ramdisk

| 来源 | 文件数 | 大小 (MiB) |
|---|---:|---:|
| `system` | 3265 | 11730.8 |
| `product` | 446 | 2799.8 |
| `system_ext` | 1525 | 1928.4 |
| `vendor` | 3323 | 1185.2 |
| `odm` | 99 | 356.9 |
| `vendor_dlkm` | 397 | 120.5 |
| `system_dlkm` | 93 | 96.4 |
| `dsp` | 127 | 62.6 |

## 内核模块（472 个）

<details><summary><code>system_dlkm</code>：85 个</summary>

`6lowpan.ko`, `8021q.ko`, `9pnet.ko`, `9pnet_fd.ko`, `aqc111.ko`, `asix.ko`, `ax88179_178a.ko`, `bluetooth.ko`, `bsd_comp.ko`, `btbcm.ko`, `btqca.ko`, `btsdio.ko`, `can-bcm.ko`, `can-dev.ko`, `can-gw.ko`, `can-raw.ko`, `can.ko`, `cctrng.ko`, `cdc-acm.ko`, `cdc_eem.ko`, `cdc_ether.ko`, `cdc_ncm.ko`, `exynos-hvm.ko`, `ftdi_sio.ko`, `gnss.ko`, `gzvm.ko`, `hci_uart.ko`, `hidp.ko`, `ieee802154.ko`, `ieee802154_6lowpan.ko`, `ieee802154_socket.ko`, `kheaders.ko`, `l2tp_core.ko`, `l2tp_ppp.ko`, `libarc4.ko`, `mac802154.ko`, `macsec.ko`, `mii.ko`, `netfs.ko`, `nfc.ko`, `nhc_dest.ko`, `nhc_fragment.ko`, `nhc_hop.ko`, `nhc_ipv6.ko`, `nhc_mobility.ko`, `nhc_routing.ko`, `nhc_udp.ko`, `open-dice.ko`, `ppp_deflate.ko`, `ppp_generic.ko`, `ppp_mppe.ko`, `pppox.ko`, `pps_core.ko`, `pptp.ko`, `ptp.ko`, `ptp_kvm.ko`, `pwrseq-core.ko`, `r8152.ko`, `r8153_ecm.ko`, `rfcomm.ko`, `rfkill.ko`, `rpmsg_ns.ko`, `rtl8150.ko`, `rust_binder.ko`, `slcan.ko`, `slhc.ko`, `tipc.ko`, `tipc_diag.ko`, `tls.ko`, `usbmon.ko`, `usbnet.ko`, `usbserial.ko`, `vcan.ko`, `vcpu_stall_detector.ko`, `virtio_balloon.ko`, `virtio_blk.ko`, `virtio_console.ko`, `virtio_pci.ko`, `virtio_pci_legacy_dev.ko`, `virtio_pci_modern_dev.ko`, `virtio_rpmsg_bus.ko`, `vmw_vsock_virtio_transport.ko`, `wwan.ko`, `zram.ko`, `zsmalloc.ko`

</details>

<details><summary><code>vendor_dlkm</code>：387 个</summary>

`adsp_loader_dlkm.ko`, `adsp_sleepmon.ko`, `alarm_info.ko`, `alt_task_boost.ko`, `altmode-glink.ko`, `atmel_mxt_ts.ko`, `audio_pkt_dlkm.ko`, `audio_prm_dlkm.ko`, `audpkt_ion_dlkm.ko`, `aw882xx_dlkm.ko`, `bam_dma.ko`, `bcl_pmic5.ko`, `bd_event.ko`, `bd_typec.ko`, `blackbox.ko`, `boot_stats.ko`, `bt_fm_swr.ko`, `btfm_slim_codec.ko`, `btfmcodec.ko`, `btpower.ko`, `bwmon.ko`, `byted_binder_sched_opt.ko`, `byted_d_state_monitor.ko`, `byted_evalock.ko`, `byted_i2c_dev.ko`, `byted_locking_sched_opt.ko`, `byted_sched_dwalt.ko`, `byted_sched_dyndl.ko`, `byted_sched_rt_opt.ko`, `byted_spi_timer.ko`, `bytegpu.ko`, `cable_mngr.ko`, `camcc-chora.ko`, `camera.ko`, `cdsprm.ko`, `cfg80211.ko`, `charger-ulog-glink.ko`, `chg_blackbox.ko`, `cnss2.ko`, `cnss_nl.ko`, `cnss_plat_ipc_qmi_svc.ko`, `cnss_prealloc.ko`, `cnss_utils.ko`, `copro_als.ko`, `copro_boot.ko`, `copro_common.ko`, `copro_diag.ko`, `copro_hdma.ko`, `copro_liteipc.ko`, `copro_litequeue.ko`, `copro_literpc.ko`, `copro_mesh.ko`, `copro_nv.ko`, `copro_pcie.ko`, `copro_pm.ko`, `copro_ramdump.ko`, `copro_reset.ko`, `copro_rmtfs.ko`, `copro_sensor.ko`, `copro_test.ko`, `copro_thermal.ko`, `copro_virtio.ko`, `copro_vtty.ko`, `core_hang_detect.ko`, `coresight-csr.ko`, `coresight-cti.ko`, `coresight-dummy.ko`, `coresight-funnel.ko`, `coresight-qmi.ko`, `coresight-remote-etm.ko`, `coresight-replicator.ko`, `coresight-stm.ko`, `coresight-tgu.ko`, `coresight-tmc-sec.ko`, `coresight-tmc.ko`, `coresight-tpda.ko`, `coresight-tpdm.ko`, `coresight-trace-noc.ko`, `coresight-uetm.ko`, `coresight.ko`, `cpu_hotplug.ko`, `cpu_mpam.ko`, `cpucp_log.ko`, `cpuss_telemetry.ko`, `dcc_v2.ko`, `ddr_cdev.ko`, `debugcc-alor.ko`, `debugcc-chora.ko`, `dmesg_dumper.ko`, `dpin_glink.ko`, `drm_display_helper.ko`, `dwc3-msm.ko`, `dynamic_swappiness.ko`, `eom_driver.ko`, `eud.ko`, `f_fs_ipc_log.ko`, `focaltech_fts.ko`, `freq_boost.ko`, `frpc-adsprpc.ko`, `fsa4480_i2c.ko`, `fsio_shm.ko`, `gh_ctrl.ko`, `gh_irq_lend.ko`, `gh_panic_notifier.ko`, `gh_rm_booster.ko`, `gh_tlmm_vm_mem_access.ko`, `glink_pkt.ko`, `glink_probe.ko`, `goodix_ts.ko`, `governor_gpubw_mon.ko`, `governor_msm_adreno_ro.ko`, `governor_msm_adreno_tz.ko`, `gpr_dlkm.ko`, `gpucc-chora.ko`, `gsim.ko`, `gunyah_trace.ko`, `hdcp_qseecom_dlkm.ko`, `hdmi_dlkm.ko`, `heap_mem_ext_v01.ko`, `hmd_pm.ko`, `hung_task_enh.ko`, `hvc_gunyah.ko`, `hwinfo.ko`, `hwmon.ko`, `i2c-qcom-geni.ko`, `i3c-master-msm-geni.ko`, `icnss2.ko`, `ipa_thermal.ko`, `ipam.ko`, `ipanetm.ko`, `ipclite.ko`, `ipclite_test.ko`, `k_rs_warning.ko`, `kmem_indicators.ko`, `kth5763.ko`, `ktop.ko`, `kwatch.ko`, `leds-qcom-flash.ko`, `leds-qcom-lpg.ko`, `leds-qpnp-vibrator-ldo.ko`, `leds_aw210xx.ko`, `leds_vst.ko`, `ledtrig-pattern.ko`, `llcc_heuristics.ko`, `llt.ko`, `llt_demo.ko`, `lmh_stats.ko`, `lpass_bt_swr_dlkm.ko`, `lpass_cdc_dlkm.ko`, `lpass_cdc_rx_macro_dlkm.ko`, `lpass_cdc_tx_macro_dlkm.ko`, `lpass_cdc_va_macro_dlkm.ko`, `lpass_cdc_wsa2_macro_dlkm.ko`, `lpass_cdc_wsa_macro_dlkm.ko`, `lsfpga.ko`, `lt9611uxc.ko`, `mac80211.ko`, `machine_dlkm.ko`, `max98388_dlkm.ko`, `mbhc_dlkm.ko`, `mcu_fan_driver.ko`, `mem-hooks.ko`, `mem-offline.ko`, `memlat.ko`, `mhi.ko`, `mhi_dev_satellite.ko`, `mhi_dev_uci.ko`, `microdump_collector.ko`, `migration_conflict.ko`, `mpam.ko`, `mpam_msc.ko`, `mpam_msc_slc.ko`, `msm-eva.ko`, `msm-mmrm.ko`, `msm_drm.ko`, `msm_ext_display.ko`, `msm_geni_serial.ko`, `msm_hfi_core.ko`, `msm_hw_fence.ko`, `msm_kgsl.ko`, `msm_memshare.ko`, `msm_performance.ko`, `msm_sharedmem.ko`, `msm_show_epoch.ko`, `msm_show_resume_irq.ko`, `msm_sysstats.ko`, `msm_video.ko`, `mspidev.ko`, `nb7vpq904m.ko`, `nvmem_qfprom.ko`, `nxp-nci.ko`, `panel_event_notifier.ko`, `pci-msm-drv.ko`, `pci_phy_access.ko`, `pcie-pdc.ko`, `pcie_switch.ko`, `pdr_interface.ko`, `perf_mon.ko`, `phy-generic.ko`, `phy-msm-m31-eusb2.ko`, `phy-msm-snps-eusb2.ko`, `phy-msm-snps-hs.ko`, `phy-msm-ssusb-qmp.ko`, `phy-qcom-emu.ko`, `phy-qcom-eusb2-repeater.ko`, `phy-qcom-m31-eusb2.ko`, `phy-qcom-qmp-combo.ko`, `pico_offlinelog.ko`, `pinctrl-spmi-gpio.ko`, `pinctrl-spmi-mpp.ko`, `pinctrl_lpi_dlkm.ko`, `platform_mpam.ko`, `pm8941-pwrkey.ko`, `pmic-glink-debug.ko`, `pmu_dcvs.ko`, `power_debug.ko`, `power_info.ko`, `ptepre.ko`, `pwm_tach_fan.ko`, `q6_dlkm.ko`, `q6_notifier_dlkm.ko`, `q6_pdr_dlkm.ko`, `qbt_handler.ko`, `qca_cld3_kiwi_v2.ko`, `qca_cld3_peach_v2.ko`, `qca_cld3_wcn7750.ko`, `qce50_dlkm.ko`, `qcedev-mod_dlkm.ko`, `qcom-amoled-regulator.ko`, `qcom-cpufreq-hw-debug.ko`, `qcom-hv-haptics.ko`, `qcom-i2c-pmic.ko`, `qcom-pmic-ecid.ko`, `qcom-pon.ko`, `qcom-rng.ko`, `qcom-spmi-adc5-gen3.ko`, `qcom-spmi-temp-alarm.ko`, `qcom-spmi-wled.ko`, `qcom-vadc-common.ko`, `qcom_cache_allocation.ko`, `qcom_cpuss_sleep_stats.ko`, `qcom_cpuss_sleep_stats_v4.ko`, `qcom_dynamic_ramoops.ko`, `qcom_edac.ko`, `qcom_fdcvs.ko`, `qcom_glink.ko`, `qcom_glink_smem.ko`, `qcom_glink_spss.ko`, `qcom_lpm.ko`, `qcom_lpm_monitor.ko`, `qcom_pd_mapper.ko`, `qcom_pdr_msg.ko`, `qcom_pil_info.ko`, `qcom_q6v5.ko`, `qcom_q6v5_pas.ko`, `qcom_ramdump.ko`, `qcom_smd.ko`, `qcom_spss.ko`, `qcom_stats.ko`, `qcom_sysmon.ko`, `qcom_va_minidump.ko`, `qcom_voltage_adj.ko`, `qcrypto-msm_dlkm.ko`, `qmi_helpers.ko`, `qmp_dlkm.ko`, `qpace_drv.ko`, `qpnp-lcdb-regulator.ko`, `qptf.ko`, `qrng_dlkm.ko`, `qrtr-gunyah.ko`, `qrtr-mhi.ko`, `qrtr-smd.ko`, `qsee_ipc_irq_bridge.ko`, `qti-fixed-regulator.ko`, `qti-glink-adc.ko`, `qti-ocp-notifier.ko`, `qti_amoled_ecm.ko`, `qti_battery_charger.ko`, `qti_battery_debug.ko`, `qti_btl.ko`, `qti_cpufreq_cdev.ko`, `qti_devfreq_cdev.ko`, `qti_dynamic_hw_trip.ko`, `qti_pmic_glink.ko`, `qti_power_telemetry.ko`, `qti_ptd_share.ko`, `qti_qmi_cdev.ko`, `qti_qmi_sensor_v2.ko`, `qti_thermal_vendor_hooks.ko`, `qti_userspace_cdev.ko`, `qts.ko`, `radio-i2c-rtc6226-qca.ko`, `rdbg.ko`, `reboot-mode.ko`, `redriver.ko`, `repeater-qti-pmic-eusb2.ko`, `repeater.ko`, `rmnet_aps.ko`, `rmnet_core.ko`, `rmnet_ctl.ko`, `rmnet_mem.ko`, `rmnet_offload.ko`, `rmnet_perf.ko`, `rmnet_perf_tether.ko`, `rmnet_sch.ko`, `rmnet_shs.ko`, `rmnet_wlan.ko`, `rproc_qcom_common.ko`, `rt_watchdog.ko`, `sdca_registers_dlkm.ko`, `simple_amp_dlkm.ko`, `slc_mpam.ko`, `slc_perfmon.ko`, `slim-qcom-ngd-ctrl.ko`, `slimbus.ko`, `smcinvoke_dlkm.ko`, `smem-mailbox.ko`, `smmu_proxy_dlkm.ko`, `smp2p.ko`, `smp2p_sleepstate.ko`, `snd-usb-audio-qmi.ko`, `snd_event_dlkm.ko`, `sopt_spmem.ko`, `spcom.ko`, `spf_core_dlkm.ko`, `spi-geni-qcom.ko`, `spi-msm-geni.ko`, `spmi-pmic-arb-debug.ko`, `spmi-pmic-err-debug.ko`, `sps_drv.ko`, `spss_utils.ko`, `st_fts.ko`, `stabmonitor.ko`, `station_host.ko`, `station_kb.ko`, `station_tp.ko`, `stm_console.ko`, `stm_core.ko`, `stm_ftrace.ko`, `stm_heartbeat.ko`, `stm_nfc_i2c.ko`, `stm_p_ost.ko`, `stm_st54se_gpio.ko`, `stub_dlkm.ko`, `swr_ctrl_dlkm.ko`, `swr_dlkm.ko`, `swr_dmic_dlkm.ko`, `swr_haptics_dlkm.ko`, `sync_fence.ko`, `synx-driver.ko`, `sys_pm_vx.ko`, `sysmon_subsystem_stats.ko`, `template.ko`, `thermal_action.ko`, `thermal_collector.ko`, `thermal_collector_test_drv.ko`, `thermal_config.ko`, `thermal_pause.ko`, `time_sync.ko`, `tmecom-intf_dlkm.ko`, `trace_console.ko`, `tz_log_dlkm.ko`, `ucsi_qti_glink.ko`, `unix_sk_prio_inherit.ko`, `usb_f_ccid.ko`, `usb_f_cdev.ko`, `usb_f_qdss.ko`, `virtual_sensor.ko`, `vivid.ko`, `vivid_fw_mgr.ko`, `wcd9378_dlkm.ko`, `wcd9378_slave_dlkm.ko`, `wcd937x_dlkm.ko`, `wcd937x_slave_dlkm.ko`, `wcd938x_dlkm.ko`, `wcd938x_slave_dlkm.ko`, `wcd939x_dlkm.ko`, `wcd939x_slave_dlkm.ko`, `wcd9xxx_dlkm.ko`, `wcd_core_dlkm.ko`, `wcd_usbss_i2c.ko`, `wlan_firmware_service.ko`, `wsa883x_dlkm.ko`, `wsa884x_dlkm.ko`, `wsa885x_i2c_dlkm.ko`, `zram.ko`, `zsmalloc.ko`

</details>

名称疑似 PICO / XR 相关的模块：`pico_offlinelog.ko`

## 固件文件（105 个）

<details><summary>展开</summary>

| 来源 | 路径 | 大小 (KiB) |
|---|---|---:|
| `vendor` | `firmware/CAMERA_ICP.b00` | 1 |
| `vendor` | `firmware/CAMERA_ICP.b01` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b02` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b03` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b04` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b05` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b06` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b07` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b08` | 481 |
| `vendor` | `firmware/CAMERA_ICP.b09` | 32 |
| `vendor` | `firmware/CAMERA_ICP.b10` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b11` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b12` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b13` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b14` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b15` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b16` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b17` | 32 |
| `vendor` | `firmware/CAMERA_ICP.b18` | 29 |
| `vendor` | `firmware/CAMERA_ICP.b19` | 0 |
| `vendor` | `firmware/CAMERA_ICP.b20` | 5 |
| `vendor` | `firmware/CAMERA_ICP.elf` | 3043 |
| `vendor` | `firmware/CAMERA_ICP.mbn` | 589 |
| `vendor` | `firmware/CAMERA_ICP.mdt` | 5 |
| `vendor` | `firmware/CAMERA_ICP_1.b00` | 1 |
| `vendor` | `firmware/CAMERA_ICP_1.b01` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b02` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b03` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b04` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b05` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b06` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b07` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b08` | 368 |
| `vendor` | `firmware/CAMERA_ICP_1.b09` | 30 |
| `vendor` | `firmware/CAMERA_ICP_1.b10` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b11` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b12` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b13` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b14` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b15` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b16` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b17` | 22 |
| `vendor` | `firmware/CAMERA_ICP_1.b18` | 22 |
| `vendor` | `firmware/CAMERA_ICP_1.b19` | 0 |
| `vendor` | `firmware/CAMERA_ICP_1.b20` | 5 |
| `vendor` | `firmware/CAMERA_ICP_1.elf` | 2473 |
| `vendor` | `firmware/CAMERA_ICP_1.mbn` | 457 |
| `vendor` | `firmware/CAMERA_ICP_1.mdt` | 5 |
| `vendor` | `firmware/CAMERA_ICP_170.elf` | 4082 |
| `vendor` | `firmware/aw882xx_acf.bin` | 2 |
| `vendor` | `firmware/evass.b00` | 1 |
| `vendor` | `firmware/evass.b01` | 0 |
| `vendor` | `firmware/evass.b02` | 0 |
| `vendor` | `firmware/evass.b03` | 0 |
| `vendor` | `firmware/evass.b04` | 0 |
| `vendor` | `firmware/evass.b05` | 0 |
| `vendor` | `firmware/evass.b06` | 0 |
| `vendor` | `firmware/evass.b07` | 0 |
| `vendor` | `firmware/evass.b08` | 1023 |
| `vendor` | `firmware/evass.b09` | 13 |
| `vendor` | `firmware/evass.b10` | 0 |
| `vendor` | `firmware/evass.b11` | 0 |
| `vendor` | `firmware/evass.b12` | 0 |
| `vendor` | `firmware/evass.b13` | 0 |
| `vendor` | `firmware/evass.b14` | 0 |
| `vendor` | `firmware/evass.b15` | 0 |
| `vendor` | `firmware/evass.b16` | 0 |
| `vendor` | `firmware/evass.b17` | 0 |
| `vendor` | `firmware/evass.b18` | 4 |
| `vendor` | `firmware/evass.b19` | 5 |
| `vendor` | `firmware/evass.mbn` | 2073 |
| `vendor` | `firmware/evass.mdt` | 5 |
| `vendor` | `firmware/gen5_evb_gw4.bin` | 587 |
| `vendor` | `firmware/gen5_evb_gw5.bin` | 593 |
| `vendor` | `firmware/gen80000_aqe.fw` | 25 |
| `vendor` | `firmware/gen80000_gmu.bin` | 87 |
| `vendor` | `firmware/gen80000_sqe.fw` | 109 |
| `vendor` | `firmware/gen80000_zap.mbn` | 12 |
| `vendor` | `firmware/gen80200_aqe.fw` | 25 |
| `vendor` | `firmware/gen80200_gmu.bin` | 109 |
| `vendor` | `firmware/gen80200_sqe.fw` | 118 |
| `vendor` | `firmware/gen80200_zap.mbn` | 12 |
| `vendor` | `firmware/gen80900_aqe.fw` | 25 |
| `vendor` | `firmware/gen80900_gmu.bin` | 109 |
| `vendor` | `firmware/gen80900_sqe.fw` | 120 |
| `vendor` | `firmware/gen80900_zap.mbn` | 12 |
| `vendor` | `firmware/lsfpga_box_mainline.bin` | 434 |
| `vendor` | `firmware/lt7911.bin` | 64 |
| `vendor` | `firmware/p1_gw2.bin` | 568 |
| `vendor` | `firmware/p1_gw3.bin` | 561 |
| `vendor` | `firmware/usb/usb_msc.img` | 65536 |
| `vendor` | `firmware/venus_unsigned.mbn` | 1817 |
| `vendor` | `firmware/venus_v6.mbn` | 1817 |
| `vendor` | `firmware/venus_v6_rsa.mbn` | 1817 |
| `vendor` | `firmware/venus_v7.mbn` | 1825 |
| `vendor` | `firmware/vpu20_1v.mbn` | 1993 |
| `vendor` | `firmware/vpu20_1v_unsigned.mbn` | 1986 |
| `vendor` | `firmware/vpu30_4v.mbn` | 2269 |
| `vendor` | `firmware/vpu40_1v.mbn` | 2429 |
| `vendor` | `firmware/vpu40_1v_unsigned.mbn` | 2430 |
| `vendor` | `firmware/vpu40_2v.mbn` | 2433 |
| `vendor` | `firmware/vpu40_2v_unsigned.mbn` | 2433 |
| `vendor` | `firmware/vpu40_2v_v1.mbn` | 2409 |
| `vendor` | `firmware/vpu40_2v_v1_unsigned.mbn` | 2408 |
| `vendor` | `firmware/wigig.ini` | 6 |

</details>

## VINTF HAL（293 个）

`android.frameworks.cameraservice.service`, `android.frameworks.devicestate`, `android.frameworks.displayservice`, `android.frameworks.location.altitude`, `android.frameworks.schedulerservice`, `android.frameworks.sensorservice`, `android.frameworks.stats`, `android.frameworks.vibrator`, `android.hardware.atrace`, `android.hardware.audio`, `android.hardware.audio.core`, `android.hardware.audio.effect`, `android.hardware.audio.sounddose`, `android.hardware.authsecret`, `android.hardware.authsecret.qti.spu`, `android.hardware.automotive.audiocontrol`, `android.hardware.automotive.can`, `android.hardware.automotive.evs`, `android.hardware.automotive.ivn`, `android.hardware.automotive.occupant_awareness`, `android.hardware.automotive.remoteaccess`, `android.hardware.automotive.sv`, `android.hardware.automotive.vehicle`, `android.hardware.biometrics.face`, `android.hardware.biometrics.fingerprint`, `android.hardware.bluetooth`, `android.hardware.bluetooth.audio`, `android.hardware.bluetooth.finder`, `android.hardware.bluetooth.lmp_event`, `android.hardware.bluetooth.ranging`, `android.hardware.bluetooth.socket`, `android.hardware.boot`, `android.hardware.broadcastradio`, `android.hardware.camera.provider`, `android.hardware.cas`, `android.hardware.confirmationui`, `android.hardware.contexthub`, `android.hardware.drm`, `android.hardware.dumpstate`, `android.hardware.gatekeeper`, `android.hardware.gnss`, `android.hardware.graphics.allocator`, `android.hardware.graphics.composer`, `android.hardware.graphics.composer3`, `android.hardware.graphics.mapper`, `android.hardware.health`, `android.hardware.health.storage`, `android.hardware.identity`, `android.hardware.input.classifier`, `android.hardware.input.processor`, `android.hardware.ir`, `android.hardware.keymaster`, `android.hardware.light`, `android.hardware.macsec`, `android.hardware.media.c2`, `android.hardware.media.omx`, `android.hardware.memtrack`, `android.hardware.net.nlinterceptor`, `android.hardware.neuralnetworks`, `android.hardware.nfc`, `android.hardware.oemlock`, `android.hardware.power`, `android.hardware.power.stats`, `android.hardware.radio`, `android.hardware.radio.config`, `android.hardware.radio.data`, `android.hardware.radio.ims`, `android.hardware.radio.ims.media`, `android.hardware.radio.messaging`, `android.hardware.radio.modem`, `android.hardware.radio.network`, `android.hardware.radio.sap`, `android.hardware.radio.sim`, `android.hardware.radio.voice`, `android.hardware.rebootescrow`, `android.hardware.renderscript`, `android.hardware.secure_element`, `android.hardware.security.authgraph`, `android.hardware.security.keymint`, `android.hardware.security.secretkeeper`, `android.hardware.security.secureclock`, `android.hardware.security.see.authmgr`, `android.hardware.security.see.hwcrypto`, `android.hardware.security.see.storage`, `android.hardware.security.sharedsecret`, `android.hardware.sensors`, `android.hardware.soundtrigger`, `android.hardware.soundtrigger3`, `android.hardware.tetheroffload`, `android.hardware.tetheroffload.config`, `android.hardware.tetheroffload.control`, `android.hardware.thermal`, `android.hardware.threadnetwork`, `android.hardware.tv.cec`, `android.hardware.tv.hdmi.cec`, `android.hardware.tv.hdmi.connection`, `android.hardware.tv.hdmi.earc`, `android.hardware.tv.input`, `android.hardware.tv.mediaquality`, `android.hardware.tv.tuner`, `android.hardware.usb`, `android.hardware.usb.gadget`, `android.hardware.uwb`, `android.hardware.vibrator`, `android.hardware.virtualization.capabilities`, `android.hardware.vr`, `android.hardware.weaver`, `android.hardware.wifi`, `android.hardware.wifi.hostapd`, `android.hardware.wifi.supplicant`, `android.hidl.allocator`, `android.hidl.manager`, `android.hidl.memory`, `android.hidl.token`, `android.se.omapi`, `android.system.keystore2`, `android.system.net.netd`, `android.system.suspend`, `android.system.vold`, `android.system.wifi.keystore`, `com.dsi.ant`, `com.qualcomm.qti.dpm.api`, `com.qualcomm.qti.imscmservice`, `com.qualcomm.qti.uceservice`, `com.quicinc.cne.api`, `com.quicinc.cne.server`, `mapper`, `netutils-wrapper`, `system.bytedance.hardware.keymanager`, `system.bytedance.hardware.platformkey`, `system.bytedance.hardware.secretdata`, `vendor.aks.gamepad`, `vendor.bytedance.hardware.eventtrackproxy`, `vendor.bytedance.hardware.keyderive`, `vendor.bytedance.hardware.keymanager`, `vendor.bytedance.hardware.platformkey`, `vendor.bytedance.hardware.secretdata`, `vendor.bytedance.hardware.thermal`, `vendor.display.color`, `vendor.display.config`, `vendor.display.postproc`, `vendor.dolby.dvs`, `vendor.nxp.hardware.nfc`, `vendor.nxp.nxpnfc_aidl`, `vendor.nxp.nxpnfclegacy`, `vendor.pico.factory`, `vendor.pico.hardware.camera.cdpmonitor`, `vendor.pico.hardware.cds`, `vendor.pico.hardware.display.config`, `vendor.picoxr.services.miscproxy`, `vendor.qti.AvfQcvmManager`, `vendor.qti.ImsRtpService`, `vendor.qti.MemHal`, `vendor.qti.automotive.qcarcam`, `vendor.qti.data.dmapconsent`, `vendor.qti.data.factory`, `vendor.qti.data.factoryservice`, `vendor.qti.data.ntn`, `vendor.qti.data.txpwrservice`, `vendor.qti.diaghal`, `vendor.qti.esepowermanager`, `vendor.qti.gnss`, `vendor.qti.hardware.AGMIPC`, `vendor.qti.hardware.ListenSoundModel`, `vendor.qti.hardware.ListenSoundModelAidl`, `vendor.qti.hardware.agm`, `vendor.qti.hardware.alarm`, `vendor.qti.hardware.bluetooth.btavsprovider`, `vendor.qti.hardware.bluetooth.xpanprovider`, `vendor.qti.hardware.bluetooth_audio`, `vendor.qti.hardware.bluetooth_fmd`, `vendor.qti.hardware.bluetooth_sar`, `vendor.qti.hardware.btconfigstore`, `vendor.qti.hardware.bttpi`, `vendor.qti.hardware.c2pa`, `vendor.qti.hardware.cacert`, `vendor.qti.hardware.cacertaidlservice`, `vendor.qti.hardware.camera.aon`, `vendor.qti.hardware.camera.offlinecamera`, `vendor.qti.hardware.camera.postproc`, `vendor.qti.hardware.capabilityconfigstore`, `vendor.qti.hardware.cryptfshw`, `vendor.qti.hardware.cvp`, `vendor.qti.hardware.data.connection`, `vendor.qti.hardware.data.connectionaidl`, `vendor.qti.hardware.data.connectionfactory`, `vendor.qti.hardware.data.iwlan`, `vendor.qti.hardware.data.iwlandata`, `vendor.qti.hardware.data.latency`, `vendor.qti.hardware.debugutils`, `vendor.qti.hardware.display.aiqe`, `vendor.qti.hardware.display.allocator`, `vendor.qti.hardware.display.color`, `vendor.qti.hardware.display.composer`, `vendor.qti.hardware.display.composer3`, `vendor.qti.hardware.display.config`, `vendor.qti.hardware.display.demura`, `vendor.qti.hardware.display.mapper`, `vendor.qti.hardware.display.postproc`, `vendor.qti.hardware.display.snapallocext`, `vendor.qti.hardware.dpmaidlservice`, `vendor.qti.hardware.dpmservice`, `vendor.qti.hardware.dsp`, `vendor.qti.hardware.eid`, `vendor.qti.hardware.embmssl`, `vendor.qti.hardware.factory`, `vendor.qti.hardware.fingerprint`, `vendor.qti.hardware.fm`, `vendor.qti.hardware.fstman`, `vendor.qti.hardware.hexlp`, `vendor.qti.hardware.improvetouch.touchcompanion`, `vendor.qti.hardware.iop`, `vendor.qti.hardware.limits`, `vendor.qti.hardware.minkipcbinder`, `vendor.qti.hardware.mwqemadapter`, `vendor.qti.hardware.mwqemadapteraidlservice`, `vendor.qti.hardware.pal`, `vendor.qti.hardware.paleventnotifier`, `vendor.qti.hardware.perf`, `vendor.qti.hardware.perf2`, `vendor.qti.hardware.power.powermodule`, `vendor.qti.hardware.qasr`, `vendor.qti.hardware.qccsyshal`, `vendor.qti.hardware.qccvndhal`, `vendor.qti.hardware.qconfig`, `vendor.qti.hardware.qdutils_disp`, `vendor.qti.hardware.qseecom`, `vendor.qti.hardware.qspa`, `vendor.qti.hardware.qteeconnector`, `vendor.qti.hardware.qxr`, `vendor.qti.hardware.radio.am`, `vendor.qti.hardware.radio.atcmdfwd`, `vendor.qti.hardware.radio.atfwd`, `vendor.qti.hardware.radio.ims`, `vendor.qti.hardware.radio.internal.deviceinfo`, `vendor.qti.hardware.radio.lpa`, `vendor.qti.hardware.radio.qcrilhook`, `vendor.qti.hardware.radio.qtiradio`, `vendor.qti.hardware.radio.qtiradioconfig`, `vendor.qti.hardware.radio.uim`, `vendor.qti.hardware.radio.uim_remote_client`, `vendor.qti.hardware.radio.uim_remote_server`, `vendor.qti.hardware.scve.objecttracker`, `vendor.qti.hardware.scve.panorama`, `vendor.qti.hardware.seccam`, `vendor.qti.hardware.secureprocessor.device`, `vendor.qti.hardware.sensorscalibrate`, `vendor.qti.hardware.servicetracker`, `vendor.qti.hardware.servicetrackeraidl`, `vendor.qti.hardware.sigma_miracast`, `vendor.qti.hardware.sigma_miracast_aidl`, `vendor.qti.hardware.slmadapter`, `vendor.qti.hardware.soter`, `vendor.qti.hardware.sxrhal`, `vendor.qti.hardware.systemhelper`, `vendor.qti.hardware.systemhelperaidl`, `vendor.qti.hardware.trustedui`, `vendor.qti.hardware.tui_comm`, `vendor.qti.hardware.uwbtpi`, `vendor.qti.hardware.vpp`, `vendor.qti.hardware.wifi.hostapd`, `vendor.qti.hardware.wifi.supplicant`, `vendor.qti.hardware.wifi.wificfr`, `vendor.qti.hardware.wifi.wifilearner`, `vendor.qti.hardware.wifi.wifimyftm`, `vendor.qti.hardware.wifidisplaysession`, `vendor.qti.hardware.wifidisplaysession_aidl`, `vendor.qti.hardware.wigig.netperftuner`, `vendor.qti.hardware.wigig.supptunnel`, `vendor.qti.hardware.wipower`, `vendor.qti.ims.callinfo`, `vendor.qti.ims.datachannelservice`, `vendor.qti.ims.factory`, `vendor.qti.ims.factoryaidlservice`, `vendor.qti.ims.imscmaidlservice`, `vendor.qti.ims.uceaidlservice`, `vendor.qti.imsrtpservice`, `vendor.qti.memory.pasrmanager`, `vendor.qti.mstatservice`, `vendor.qti.power.pasrmanager`, `vendor.qti.qccsyshal_aidl`, `vendor.qti.qccvndhal_aidl`, `vendor.qti.qepi`, `vendor.qti.qesdhal`, `vendor.qti.qesdhalaidl`, `vendor.qti.qesdsys`, `vendor.qti.qspmhal`, `vendor.qti.qvirt`, `vendor.qti.qvirtvendor`, `vendor.qti.snapdragonServices`, `vendor.qti.snapdragonServices.qape`, `vendor.qti.snapdragonServices.sanityService`, `vendor.qti.syshealthmon`

疑似 PICO / XR 相关：`system.bytedance.hardware.keymanager`, `system.bytedance.hardware.platformkey`, `system.bytedance.hardware.secretdata`, `vendor.bytedance.hardware.eventtrackproxy`, `vendor.bytedance.hardware.keyderive`, `vendor.bytedance.hardware.keymanager`, `vendor.bytedance.hardware.platformkey`, `vendor.bytedance.hardware.secretdata`, `vendor.bytedance.hardware.thermal`, `vendor.pico.factory`, `vendor.pico.hardware.camera.cdpmonitor`, `vendor.pico.hardware.cds`, `vendor.pico.hardware.display.config`, `vendor.picoxr.services.miscproxy`, `vendor.qti.hardware.qxr`, `vendor.qti.hardware.sxrhal`

## init 服务（396 个）

<details><summary>展开</summary>

| 来源 | 服务 | 可执行文件 |
|---|---|---|
| `product` | `vendor.qvirtservice` | `/product/bin/vendor.qti.qvirt-service` |
| `product` | `vendor.qvirtservice_rs` | `/product/bin/vendor.qti.qvirt-service_rs` |
| `product` | `vendor_sys_qti_display` | `/product/bin/init.qti.display.sh` |
| `system` | `AntiAging` | `/system/bin/AntiAgingService` |
| `system` | `adbd` | `/system/bin/adbd` |
| `system` | `apexd` | `/system/bin/apexd` |
| `system` | `apexd-bootstrap` | `/system/bin/apexd` |
| `system` | `apexd-snapshotde` | `/system/bin/apexd` |
| `system` | `aplog` | `/system/bin/sh` |
| `system` | `atoCameraService` | `/system/bin/atoCameraService` |
| `system` | `audioserver` | `/system/bin/audioserver` |
| `system` | `blank_screen` | `/system/bin/blank_screen` |
| `system` | `bootanim` | `/system/bin/bootanimation` |
| `system` | `bootlog` | `/system/bin/sh` |
| `system` | `bootlog` | `/system/bin/sysoptservice` |
| `system` | `boottrace` | `/system/bin/atrace` |
| `system` | `boringssl_self_test32` | `/system/bin/boringssl_self_test32` |
| `system` | `boringssl_self_test64` | `/system/bin/boringssl_self_test64` |
| `system` | `boringssl_self_test_apex32` | `/apex/com.android.conscrypt/bin/boringssl_self_test32` |
| `system` | `boringssl_self_test_apex64` | `/apex/com.android.conscrypt/bin/boringssl_self_test64` |
| `system` | `bpfloader` | `/system/bin/false` |
| `system` | `bugreportd` | `/system/bin/dumpstate` |
| `system` | `byteos_bpfloader` | `/system/bin/byteos_bpfloader` |
| `system` | `byteos_stab_bpfloader` | `/system/bin/byteos_bpfloader` |
| `system` | `caed` | `/system/bin/caed` |
| `system` | `cameraserver` | `/system/bin/cameraserver` |
| `system` | `cleanlog` | `/system/bin/sh` |
| `system` | `clear-bcb` | `/system/bin/uncrypt` |
| `system` | `console` | `/system/bin/sh` |
| `system` | `cppreopts` | `/system/bin/cppreopts.sh` |
| `system` | `ddaemon` | `/system/bin/ddaemon` |
| `system` | `dmesgd` | `/system/bin/dmesgd` |
| `system` | `drm` | `/system/bin/drmserver` |
| `system` | `dumpstate` | `/system/bin/dumpstate` |
| `system` | `dumpstate_pico` | `/system/bin/dumpstate` |
| `system` | `dumpstatez` | `/system/bin/dumpstate` |
| `system` | `event_trackerd` | `/system/bin/event_trackerd` |
| `system` | `eventslog` | `/system/bin/sh` |
| `system` | `fsio_srv_d_q` | `/system/bin/fsio_srv_q` |
| `system` | `fsio_srv_f_q` | `/system/bin/fsio_srv_f` |
| `system` | `fsio_srv_i` | `/system/bin/fsio_srv_f` |
| `system` | `fsio_srv_m` | `/system/bin/fsio_srv_f` |
| `system` | `gatekeeperd` | `/system/bin/gatekeeperd` |
| `system` | `gpu` | `/system/bin/gpuservice` |
| `system` | `gsid` | `/system/bin/gsid` |
| `system` | `heapprofd` | `/system/bin/heapprofd` |
| `system` | `heapprofd_secondary` | `/system/bin/heapprofd` |
| `system` | `idmap2d` | `/system/bin/idmap2d` |
| `system` | `incidentd` | `/system/bin/incidentd` |
| `system` | `installd` | `/system/bin/installd` |
| `system` | `kdaservice` | `/system/bin/kdaservice` |
| `system` | `keyservice` | `/system/bin/keyservice` |
| `system` | `keystore2` | `/system/bin/keystore2` |
| `system` | `klog` | `/system/bin/sh` |
| `system` | `lmkd` | `/system/bin/lmkd` |
| `system` | `logcatch` | `/system/bin/logcatch` |
| `system` | `logd` | `/system/bin/logd` |
| `system` | `logd-auditctl` | `/system/bin/auditctl` |
| `system` | `logd-reinit` | `/system/bin/logd` |
| `system` | `lpdumpd` | `/system/bin/lpdumpd` |
| `system` | `mdnsd` | `/system/bin/mdnsd` |
| `system` | `media` | `/system/bin/mediaserver` |
| `system` | `mediaextractor` | `/system/bin/mediaextractor` |
| `system` | `mediametrics` | `/system/bin/mediametrics` |
| `system` | `misctrl` | `/system/bin/misctrl` |
| `system` | `netd` | `/system/bin/netd` |
| `system` | `nurm_service` | `/system_ext/bin/nurm_service` |
| `system` | `odsign` | `/system/bin/odsign` |
| `system` | `perfetto_persistent_sysui_tracing_for_bugreport` | `/system/bin/perfetto` |
| `system` | `perfetto_trace_on_boot` | `/system/bin/perfetto` |
| `system` | `prefetch_record` | `/system/bin/prefetch` |
| `system` | `prefetch_replay` | `/system/bin/prefetch` |
| `system` | `prng_seeder` | `/system/bin/prng_seeder` |
| `system` | `reboot_logcatcher` | `/system/bin/sysoptservice` |
| `system` | `rss_hwm_reset` | `/system/bin/rss_hwm_reset` |
| `system` | `servicemanager` | `/system/bin/servicemanager` |
| `system` | `setup-bcb` | `/system/bin/uncrypt` |
| `system` | `snapuserd` | `/system/bin/snapuserd` |
| `system` | `snapuserd_proxy` | `/system/bin/snapuserd` |
| `system` | `stabd` | `/system/bin/stabd` |
| `system` | `storaged` | `/system/bin/storaged` |
| `system` | `surfaceflinger` | `/system/bin/surfaceflinger` |
| `system` | `sysoptserver` | `/system/bin/sysoptservice` |
| `system` | `system_aconfigd_mainline_init` | `/system/bin/aconfigd-system` |
| `system` | `system_aconfigd_platform_init` | `/system/bin/aconfigd-system` |
| `system` | `system_aconfigd_socket_service` | `/system/bin/aconfigd-system` |
| `system` | `system_suspend` | `/system/bin/hw/android.system.suspend-service` |
| `system` | `tombstoned` | `/system/bin/tombstoned` |
| `system` | `traced` | `/system/bin/traced` |
| `system` | `traced_perf` | `/system/bin/traced_perf` |
| `system` | `traced_probes` | `/system/bin/traced_probes` |
| `system` | `traced_relay` | `/system/bin/traced_relay` |
| `system` | `ueventd` | `/system/bin/ueventd` |
| `system` | `uncrypt` | `/system/bin/uncrypt` |
| `system` | `update_engine` | `/system/bin/update_engine` |
| `system` | `update_verifier` | `/system/bin/update_verifier` |
| `system` | `usbd` | `/system/bin/usbd` |
| `system` | `vendor.gppservice` | `/system/bin/gppservice` |
| `system` | `virtual_camera` | `/system/bin/virtual_camera` |
| `system` | `vold` | `/system/bin/vold` |
| `system` | `wificond` | `/system/bin/wificond` |
| `system` | `zygote` | `/system/bin/app_process` |
| `system` | `zygote` | `/system/bin/app_process64` |
| `system_ext` | `VirtualCameraClient` | `system_ext/bin/VirtualCamera` |
| `system_ext` | `cypressmediametrics` | `/system_ext/bin/cypressmediametrics` |
| `system_ext` | `dpmd` | `/system/system_ext/bin/dpmd` |
| `system_ext` | `freeze_kernel_helper` | `/system_ext/bin/freeze_kernel_helper` |
| `system_ext` | `hidl_memory` | `/system/system_ext/bin/hw/android.hidl.allocator@1.0-service` |
| `system_ext` | `hwservicemanager` | `/system/system_ext/bin/hwservicemanager` |
| `system_ext` | `iqservice` | `system/system_ext/bin/iqservice` |
| `system_ext` | `logstatdumpd` | `/system_ext/bin/logstatdumpd` |
| `system_ext` | `pvrtrackingservice` | `/system_ext/bin/pvrtrackingservice` |
| `system_ext` | `pxr_init_service` | `/system_ext/bin/Pxr_Init_Service` |
| `system_ext` | `pxraikernelservice` | `/system_ext/bin/pxraikernelservice` |
| `system_ext` | `pxrcaptureservice` | `/system_ext/bin/pxrcaptureservice` |
| `system_ext` | `pxrconfigurationservice` | `/system_ext/bin/pxrconfigurationservice` |
| `system_ext` | `pxrcontrollerservice` | `/system_ext/bin/pxrcontrollerservice` |
| `system_ext` | `pxreyetrackingservice` | `/system_ext/bin/pxreyetrackingservice` |
| `system_ext` | `pxrhmdservice` | `/system_ext/bin/pxrhmdservice` |
| `system_ext` | `pxrmediacopyservice` | `/system_ext/bin/pxr.res.init.sh` |
| `system_ext` | `pxrmemoryboxservice` | `/system_ext/bin/pxrmemoryboxservice` |
| `system_ext` | `pxrmrsystemservice` | `/system_ext/bin/pxrmrsystemservice` |
| `system_ext` | `pxrnotificationservice` | `/system_ext/bin/pxrnotificationservice` |
| `system_ext` | `pxrseethroughservice` | `/system_ext/bin/pxrseethroughservice` |
| `system_ext` | `qccsyshal@1.2-service` | `/system/system_ext/bin/qccsyshal@1.2-service` |
| `system_ext` | `qccsyshal_aidl-service` | `/system_ext/bin/qccsyshal_aidl-service` |
| `system_ext` | `qsguard` | `/system_ext/bin/qsguard` |
| `system_ext` | `resmanagerservice` | `/system_ext/bin/resmanagerserver` |
| `system_ext` | `sensorproviderservice` | `/system_ext/bin/sensorproviderservice` |
| `system_ext` | `sigmahal` | `/system_ext/bin/sigma_miracasthalservice` |
| `system_ext` | `sigmahal64` | `/system_ext/bin/sigma_miracasthalservice64` |
| `system_ext` | `sigmahal_aidl` | `/system_ext/bin/sigma_miracasthalservice_aidl` |
| `system_ext` | `stationservice` | `/system_ext/bin/stationservice` |
| `system_ext` | `swap_quota_service` | `/system_ext/bin/swap_quota_service` |
| `system_ext` | `tcmd` | `/system/system_ext/bin/tcmd` |
| `system_ext` | `vendor.perfservice` | `/system_ext/bin/perfservice` |
| `system_ext` | `vendor.qspmsvc` | `/system_ext/bin/qspmsvc` |
| `system_ext` | `vendor.sxrauxd` | `/system_ext/bin/qxrsplitauxservice` |
| `system_ext` | `vendor.usbudev` | `/system_ext/bin/usbudev` |
| `system_ext` | `virtual_input` | `/system_ext/bin/virtual_input` |
| `system_ext` | `wfdservice` | `/system_ext/bin/wfdservice` |
| `system_ext` | `wfdservice64` | `/system_ext/bin/wfdservice64` |
| `vendor` | `CamRemotefsCopy` | `/vendor/bin/pico.camera.remotefs.copy.sh` |
| `vendor` | `CdpMonitorService` | `/vendor/bin/CdpMonitor` |
| `vendor` | `FormatOTP` | `/vendor/bin/FormatOTP` |
| `vendor` | `MemHal-1-0` | `/vendor/bin/hw/vendor.qti.MemHal-service` |
| `vendor` | `SkinTemperatureService` | `/vendor/bin/SkinTemperature` |
| `vendor` | `ThermalCollectorService` | `/vendor/bin/ThermalCollector` |
| `vendor` | `aging_crc_check` | `/vendor/bin/aging_mem_test` |
| `vendor` | `aging_ddr_test` | `/vendor/bin/aging_mem_test` |
| `vendor` | `aging_ro_init` | `/vendor/bin/aging_mem_test` |
| `vendor` | `aging_rw_init` | `/vendor/bin/aging_mem_test` |
| `vendor` | `battery_monitor` | `/system/bin/battery_monitor` |
| `vendor` | `boringssl_self_test32_vendor` | `/vendor/bin/boringssl_self_test32` |
| `vendor` | `boringssl_self_test64_vendor` | `/vendor/bin/boringssl_self_test64` |
| `vendor` | `bugreport` | `/system/bin/dumpstate` |
| `vendor` | `chre` | `/vendor/bin/chre` |
| `vendor` | `cnss-daemon` | `/system/vendor/bin/cnss-daemon` |
| `vendor` | `cnv_srv` | `/vendor/bin/copro_nvsrv` |
| `vendor` | `copro_bootsrv` | `/vendor/bin/bootsrv` |
| `vendor` | `copro_secsrv` | `/vendor/bin/copro_sec` |
| `vendor` | `devrot_provision_tool` | `/vendor/bin/devrot_provision_tool` |
| `vendor` | `diag_debug` | `/vendor/bin/sh` |
| `vendor` | `diag_mdlog_start` | `/system/vendor/bin/diag_mdlog` |
| `vendor` | `diag_mdlog_stop` | `/system/vendor/bin/diag_mdlog` |
| `vendor` | `dvs-aidl-service` | `/vendor/bin/hw/dvs-aidl-service` |
| `vendor` | `esepmdaemon` | `/system/vendor/bin/esepmdaemon` |
| `vendor` | `fastmmi` | `/system_ext/bin/mmi` |
| `vendor` | `feature_enabler_client` | `/vendor/bin/feature_enabler_client` |
| `vendor` | `fm_dl` | `/vendor/bin/init.qti.fm.sh` |
| `vendor` | `gki.modprobe` | `/vendor/bin/system_dlkm_modprobe.sh` |
| `vendor` | `gnss_service` | `/vendor/bin/hw/android.hardware.gnss-aidl-service-qti` |
| `vendor` | `gnss_service` | `/vendor/bin/hw/android.hardware.gnss-aidl-service-qti` |
| `vendor` | `hal_keymanager_service` | `/vendor/bin/hw/vendor.bytedance.hardware.keymanager@1.0-service` |
| `vendor` | `hostapd` | `/vendor/bin/hw/hostapd` |
| `vendor` | `hostapd_fst` | `/vendor/bin/hw/hostapd` |
| `vendor` | `iop` | `/system/vendor/bin/iop` |
| `vendor` | `irsc_util` | `/vendor/bin/irsc_util` |
| `vendor` | `isp_logger` | `/vendor/bin/isp_logger` |
| `vendor` | `kernel-boot` | `/vendor/bin/sh` |
| `vendor` | `kernel-post-boot` | `/vendor/bin/sh` |
| `vendor` | `loc_launcher` | `/vendor/bin/loc_launcher` |
| `vendor` | `loc_launcher` | `/vendor/bin/loc_launcher` |
| `vendor` | `lowi-server` | `/vendor/bin/lowi-server` |
| `vendor` | `memory-init-boot` | `/vendor/bin/sh` |
| `vendor` | `memory-post-boot` | `/vendor/bin/sh` |
| `vendor` | `minkipcbinder-service` | `/vendor/bin/hw/vendor.qti.hardware.minkipcbinder@1.0-service` |
| `vendor` | `mlid` | `/vendor/bin/mlid` |
| `vendor` | `mmi_diag` | `/system_ext/bin/mmi_diag` |
| `vendor` | `nds` | `/vendor/bin/nds` |
| `vendor` | `nfc_hal_service` | `/vendor/bin/hw/android.hardware.nfc-service-st` |
| `vendor` | `nqnfcinfo` | `/system/vendor/bin/nqnfcinfo` |
| `vendor` | `pasr-hal` | `/vendor/bin/hw/vendor.qti.memory.pasrmanager-service` |
| `vendor` | `perf2-hal-1-0` | `/vendor/bin/hw/vendor.qti.hardware.perf2-hal-service` |
| `vendor` | `perf_mon-boot` | `/vendor/bin/sh` |
| `vendor` | `pico_offlinelogd` | `/vendor/bin/pico_offlinelogd` |
| `vendor` | `picoinithmd` | `/vendor/bin/sh` |
| `vendor` | `picoinitservice` | `/vendor/bin/sh` |
| `vendor` | `poweroffhandler` | `/system/vendor/bin/poweroffhandler` |
| `vendor` | `poweropt-service` | `/vendor/bin/poweropt-service` |
| `vendor` | `profiler_daemon` | `/system/bin/profiler_daemon` |
| `vendor` | `psiclient` | `/vendor/bin/hw/vendor.qti.psiclient@1.0-service` |
| `vendor` | `ptt_ffbm` | `/system/vendor/bin/ptt_socket_app` |
| `vendor` | `ptt_socket_app` | `/system/vendor/bin/ptt_socket_app` |
| `vendor` | `qcom-c_core-sh` | `/vendor/bin/init.qcom.class_core.sh` |
| `vendor` | `qcom-c_main-sh` | `/vendor/bin/init.class_main.sh` |
| `vendor` | `qcom-post-boot` | `/vendor/bin/init.qcom.post_boot.sh` |
| `vendor` | `qcom-sh` | `/vendor/bin/init.qcom.sh` |
| `vendor` | `qcomsysd` | `/system/vendor/bin/qcom-system-daemon` |
| `vendor` | `qdcmss` | `/vendor/bin/qdcmss` |
| `vendor` | `qfp-daemon` | `/vendor/bin/hw/qfp-daemon` |
| `vendor` | `qguard` | `/vendor/bin/qguard` |
| `vendor` | `qmiproxy` | `/system/bin/qmiproxy` |
| `vendor` | `qseeproxydaemon` | `/system/vendor/bin/qseeproxydaemon` |
| `vendor` | `qspmhal` | `/vendor/bin/vendor.qti.qspmhal-service` |
| `vendor` | `qti-media` | `/vendor/bin/init.qti.media.sh` |
| `vendor` | `qti-testscripts` | `/system/bin/sh` |
| `vendor` | `qti_display_boot` | `/vendor/bin/init.qti.display_boot.sh` |
| `vendor` | `qttestservice` | `/vendor/bin/qttestservice` |
| `vendor` | `quicksleep` | `/vendor/bin/sh` |
| `vendor` | `qvop-daemon` | `/vendor/bin/qvop-daemon` |
| `vendor` | `rdump_full` | `/vendor/bin/dumpsrv` |
| `vendor` | `rdump_simp` | `/vendor/bin/dumpsrv` |
| `vendor` | `remotefs_srv` | `/vendor/bin/copro_remotefs` |
| `vendor` | `rmtfs_dir_map` | `/vendor/bin/sh` |
| `vendor` | `setfanspeed` | `/system_ext/bin/gd32ipdclient_test` |
| `vendor` | `shut_down_logcat` | `/system/bin/logcat` |
| `vendor` | `ssgqmigd` | `/vendor/bin/ssgqmigd` |
| `vendor` | `start-subsys` | `/vendor/bin/sh` |
| `vendor` | `syshealthmon-service` | `/vendor/bin/vendor.qti.syshealthmon-service` |
| `vendor` | `thermal-engine` | `/vendor/bin/thermal-engine-v2` |
| `vendor` | `thermal_snapshot_dump` | `/vendor/bin/thermal_snapshot_dump` |
| `vendor` | `time_daemon` | `/vendor/bin/time_daemon` |
| `vendor` | `trace_reportd` | `/vendor/bin/trace_reportd` |
| `vendor` | `typec_diag` | `/vendor/bin/typec_diag` |
| `vendor` | `vendor-qti-media-c2-hal-1-0` | `/vendor/bin/hw/vendor.qti.media.c2@1.0-service` |
| `vendor` | `vendor-qti-media-c2audio-hal-1-0` | `/vendor/bin/hw/vendor.qti.media.c2audio@1.0-service` |
| `vendor` | `vendor-sensor-sh` | `/vendor/bin/init.qcom.sensors.sh` |
| `vendor` | `vendor.C2PAInternetService` | `/vendor/bin/C2PAInternetService` |
| `vendor` | `vendor.LKCore-dbg` | `/vendor/bin/LKCore` |
| `vendor` | `vendor.LKCore-rel` | `/vendor/bin/LKCore` |
| `vendor` | `vendor.adsprpcd` | `/vendor/bin/adsprpcd` |
| `vendor` | `vendor.atfwd` | `/vendor/bin/ATFWD-daemon` |
| `vendor` | `vendor.audio-hal-aidl` | `/vendor/bin/hw/audiohalservice.qti` |
| `vendor` | `vendor.audio_tc1` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc101` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc102` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc103` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc104` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc11` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc2` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc20` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc21` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc222` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc225` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc228` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc229` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc230` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc246` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc247` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc250` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc251` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc252` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc253` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc3` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc334` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc337` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc338` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc4` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc51` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc53` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audio_tc56` | `/vendor/bin/mm-audio-ftm` |
| `vendor` | `vendor.audioadsprpcd_audiopd` | `/vendor/bin/audioadsprpcd` |
| `vendor` | `vendor.bluetooth-aidl-qti` | `/vendor/bin/hw/android.hardware.bluetooth@aidl-service-qti` |
| `vendor` | `vendor.boot-qti` | `/vendor/bin/hw/android.hardware.boot-service.qti` |
| `vendor` | `vendor.bytedance.hardware.eventtrack-service` | `/vendor/bin/hw/vendor.bytedance.hardware.eventtrack-service` |
| `vendor` | `vendor.c2pa` | `/vendor/bin/hw/vendor.qti.hardware.c2pa-aidl-service-qti` |
| `vendor` | `vendor.c2pa_optimized` | `/vendor/bin/hw/vendor.qti.hardware.c2pa-aidl-service-qti` |
| `vendor` | `vendor.camera-provider` | `/vendor/bin/hw/vendor.qti.camera.provider-service_64` |
| `vendor` | `vendor.capabilityconfigstore` | `/vendor/bin/hw/vendor.qti.hardware.capabilityconfigstore-service` |
| `vendor` | `vendor.cdsprpcd` | `/vendor/bin/cdsprpcd` |
| `vendor` | `vendor.cdsprpcd` | `/vendor/bin/cdsprpcd` |
| `vendor` | `vendor.charger` | `/vendor/bin/hw/android.hardware.health-service.qti` |
| `vendor` | `vendor.cnd` | `/system/vendor/bin/cnd` |
| `vendor` | `vendor.cnss_diag` | `/system/vendor/bin/cnss_diag` |
| `vendor` | `vendor.dataadpl` | `/system/vendor/bin/adpl` |
| `vendor` | `vendor.dataqti` | `/system/vendor/bin/qti` |
| `vendor` | `vendor.diag-router` | `/vendor/bin/diag-router` |
| `vendor` | `vendor.dlsc` | `/system/vendor/bin/dlsc` |
| `vendor` | `vendor.dolby.media.c2-service-vision` | `/vendor/bin/hw/vendor.dolby.media.c2-service-vision` |
| `vendor` | `vendor.dpmd` | `/vendor/bin/vendor.dpmd` |
| `vendor` | `vendor.drm-clearkey-service` | `/vendor/bin/hw/android.hardware.drm-service.clearkey` |
| `vendor` | `vendor.dspservice` | `/vendor/bin/dspservice` |
| `vendor` | `vendor.embmsslServer` | `/vendor/bin/embmsslServer` |
| `vendor` | `vendor.gatekeeper_default` | `/vendor/bin/hw/android.hardware.gatekeeper-rust-service-qti` |
| `vendor` | `vendor.gpu-snapshot-collector` | `/vendor/bin/gpu_snapshot_collector` |
| `vendor` | `vendor.hbtp` | `/vendor/bin/hbtp_daemon` |
| `vendor` | `vendor.health-default` | `/vendor/bin/hw/android.hardware.health-service.qti` |
| `vendor` | `vendor.hexlpservice` | `/vendor/bin/hexlpservice` |
| `vendor` | `vendor.ims-dataservice-daemon` | `/vendor/bin/ims-dataservice-daemon` |
| `vendor` | `vendor.ims_rtp_daemon` | `/vendor/bin/ims_rtp_daemon` |
| `vendor` | `vendor.imsdaemon` | `/vendor/bin/imsdaemon` |
| `vendor` | `vendor.ipacm` | `/system/vendor/bin/ipacm` |
| `vendor` | `vendor.ipacm-diag` | `/system/vendor/bin/ipacm-diag` |
| `vendor` | `vendor.keymint` | `/vendor/bin/hw/android.hardware.security.onekeymint-service-qti` |
| `vendor` | `vendor.keymint` | `/vendor/bin/hw/android.hardware.security.onekeymint-service-qti` |
| `vendor` | `vendor.minkdaemon` | `/vendor/bin/hlosminkdaemon` |
| `vendor` | `vendor.mmid` | `/vendor/bin/mmid` |
| `vendor` | `vendor.modprobe` | `/vendor/bin/vendor_modprobe.sh` |
| `vendor` | `vendor.msm_irqbal_lb` | `/vendor/bin/msm_irqbalance` |
| `vendor` | `vendor.msm_irqbalance` | `/vendor/bin/msm_irqbalance` |
| `vendor` | `vendor.msm_irqbalance` | `/vendor/bin/msm_irqbalance` |
| `vendor` | `vendor.msm_irqbl_sdm630` | `/vendor/bin/msm_irqbalance` |
| `vendor` | `vendor.nicmd` | `/system/vendor/bin/nicmd` |
| `vendor` | `vendor.pd_mapper` | `/vendor/bin/pd-mapper` |
| `vendor` | `vendor.per_mgr` | `/vendor/bin/pm-service` |
| `vendor` | `vendor.per_proxy` | `/vendor/bin/pm-proxy` |
| `vendor` | `vendor.pico.camera-provider` | `/vendor/bin/hw/vendor.pico.camera.provider-service_64` |
| `vendor` | `vendor.pico.factory_service` | `/vendor/bin/vendor_pico_factory_service` |
| `vendor` | `vendor.pico.hardware.cds-service` | `/vendor/bin/hw/vendor.pico.hardware.cds-service` |
| `vendor` | `vendor.port-bridge` | `/system/vendor/bin/port-bridge` |
| `vendor` | `vendor.power` | `/vendor/bin/hw/android.hardware.power-service` |
| `vendor` | `vendor.power_off_alarm` | `/vendor/bin/power_off_alarm` |
| `vendor` | `vendor.powerstats-hal` | `/vendor/bin/hw/android.hardware.powerstats-service.qti` |
| `vendor` | `vendor.qcc-vendor` | `/system/vendor/bin/qcc-vendor` |
| `vendor` | `vendor.qconfig` | `/vendor/bin/hw/qconfigservice` |
| `vendor` | `vendor.qcrild` | `/vendor/bin/hw/qcrilNrd` |
| `vendor` | `vendor.qcrild2` | `/vendor/bin/hw/qcrilNrd` |
| `vendor` | `vendor.qcrild3` | `/vendor/bin/hw/qcrilNrd` |
| `vendor` | `vendor.qcrild_bootservice-sh` | `/vendor/bin/init.qcrild.sh` |
| `vendor` | `vendor.qcrild_service-sh` | `/vendor/bin/init.qcrild.sh` |
| `vendor` | `vendor.qesdk-mgr` | `/vendor/bin/qesdk-manager` |
| `vendor` | `vendor.qesdk-securitymgr` | `/vendor/bin/qesdk-secmanager` |
| `vendor` | `vendor.qmipriod` | `/system/vendor/bin/qmipriod` |
| `vendor` | `vendor.qms` | `/vendor/bin/qms` |
| `vendor` | `vendor.qsap.dcfd` | `/vendor/bin/qsap_dcfd` |
| `vendor` | `vendor.qsap.mpamsvc` | `/vendor/bin/qsap_mpamsvc` |
| `vendor` | `vendor.qsap.qapeservice` | `/vendor/bin/qsap_qapeservice` |
| `vendor` | `vendor.qseecomd` | `/vendor/bin/qseecomd` |
| `vendor` | `vendor.qspa-service` | `/vendor/bin/vendor.qti.qspa-service` |
| `vendor` | `vendor.qti.AvfQcvmManager` | `/vendor/bin/avf_qcvm_manager` |
| `vendor` | `vendor.qti.hardware.alarm-service` | `/vendor/bin/hw/vendor.qti.hardware.alarm-service` |
| `vendor` | `vendor.qti.hardware.display.allocator` | `/vendor/bin/hw/vendor.qti.hardware.display.allocator-service` |
| `vendor` | `vendor.qti.hardware.display.color-service` | `/vendor/bin/hw/vendor.qti.hardware.display.color-service` |
| `vendor` | `vendor.qti.hardware.display.composer` | `/vendor/bin/hw/vendor.qti.hardware.display.composer-service` |
| `vendor` | `vendor.qti.hardware.display.demura` | `/vendor/bin/hw/vendor.qti.hardware.display.demura-service` |
| `vendor` | `vendor.qti.hardware.memtrack` | `/vendor/bin/hw/vendor.qti.hardware.memtrack-service` |
| `vendor` | `vendor.qti.hardware.sensorscalibrate-service` | `/vendor/bin/hw/vendor.qti.hardware.sensorscalibrate-service` |
| `vendor` | `vendor.qti.light` | `/vendor/bin/hw/vendor.qti.hardware.lights.service` |
| `vendor` | `vendor.qti.snapdragonServices` | `/vendor/bin/snapdragon_services` |
| `vendor` | `vendor.qtvm.proxyclient-service` | `/vendor/bin/vendor.qti.qtvm.proxyclient-service` |
| `vendor` | `vendor.qwesd` | `/vendor/bin/qwesd` |
| `vendor` | `vendor.ril-daemon2` | `/vendor/bin/hw/rild` |
| `vendor` | `vendor.ril-daemon3` | `/vendor/bin/hw/rild` |
| `vendor` | `vendor.rmt_storage` | `/vendor/bin/rmt_storage` |
| `vendor` | `vendor.secretkeeper` | `/vendor/bin/hw/android.hardware.security.secretkeeper-service-qti` |
| `vendor` | `vendor.secureprocessor` | `/vendor/bin/hw/vendor.qti.hardware.secureprocessor` |
| `vendor` | `vendor.secureprocessor_optimized` | `/vendor/bin/hw/vendor.qti.hardware.secureprocessor` |
| `vendor` | `vendor.sensingdaemon` | `/vendor/bin/sensingdaemon` |
| `vendor` | `vendor.sensors` | `/vendor/bin/sscrpcd` |
| `vendor` | `vendor.sensors-hal-multihal` | `/vendor/bin/hw/android.hardware.sensors-service.multihal` |
| `vendor` | `vendor.sensors.debug` | `/vendor/bin/sensors.debug` |
| `vendor` | `vendor.servicetrackeraidl` | `/vendor/bin/hw/vendor.qti.hardware.servicetrackeraidl-service` |
| `vendor` | `vendor.shsusrd` | `/system/vendor/bin/shsusrd` |
| `vendor` | `vendor.soccp_diag_mdlog_start` | `/vendor/bin/diag_mdlog` |
| `vendor` | `vendor.soccp_diag_mdlog_stop` | `/vendor/bin/diag_mdlog` |
| `vendor` | `vendor.soter` | `/vendor/bin/hw/vendor.qti.hardware.soter-service` |
| `vendor` | `vendor.ss_ramdump` | `/system/vendor/bin/subsystem_ramdump` |
| `vendor` | `vendor.ssr_diag` | `/system/vendor/bin/ssr_diag` |
| `vendor` | `vendor.ssr_setup` | `/system/vendor/bin/ssr_setup` |
| `vendor` | `vendor.tftp_server` | `/vendor/bin/tftp_server` |
| `vendor` | `vendor.thermal-hal` | `/vendor/bin/hw/android.hardware.thermal-service.qti` |
| `vendor` | `vendor.tlpd` | `/system/vendor/bin/tlpd` |
| `vendor` | `vendor.trusteduilistener` | `/vendor/bin/trusteduilistener` |
| `vendor` | `vendor.unsignedhexlpservice` | `/vendor/bin/hexlpservice` |
| `vendor` | `vendor.usb-hal` | `/vendor/bin/hw/android.hardware.usb-service.qti` |
| `vendor` | `vendor.usbgadget-hal` | `/vendor/bin/hw/android.hardware.usb.gadget-service.qti` |
| `vendor` | `vendor.vppservice` | `/vendor/bin/vppservice` |
| `vendor` | `vendor.wifi_hal_legacy` | `/vendor/bin/hw/android.hardware.wifi-service` |
| `vendor` | `vendor.wifilearner` | `/system/vendor/bin/wifilearner` |
| `vendor` | `vendor_audio_diag_mdlog` | `/vendor/bin/diag_mdlog` |
| `vendor` | `vendor_audio_diag_mdlog_stop` | `/vendor/bin/diag_mdlog` |
| `vendor` | `vm_bms` | `/vendor/bin/vm_bms` |
| `vendor` | `vndservicemanager` | `/vendor/bin/vndservicemanager` |
| `vendor` | `wfdhdcphalservice` | `/vendor/bin/wfdhdcphalservice` |
| `vendor` | `wfdvndservice` | `/vendor/bin/wfdvndservice` |
| `vendor` | `wifi-crda` | `/vendor/bin/init.crda.sh` |
| `vendor` | `wifi-sdio-on` | `/vendor/bin/init.qcom.sdio.sh` |
| `vendor` | `wifi_3rd_ant` | `/vendor/bin/wifi_3rd_ant_switch.sh` |
| `vendor` | `wifi_ftmd` | `/system/vendor/bin/wifi_ftmd` |
| `vendor` | `wifi_qos_daemon` | `/vendor/bin/wifi_qos_daemon` |
| `vendor` | `wifidisplayhalservice` | `/vendor/bin/wifidisplayhalservice` |
| `vendor` | `wigignpt` | `/vendor/bin/wigignpt` |
| `vendor` | `wpa_supplicant` | `/vendor/bin/hw/wpa_supplicant` |
| `vendor` | `xtra-daemon` | `/vendor/bin/xtra-daemon` |
| `vendor` | `xtra-daemon` | `/vendor/bin/xtra-daemon` |

</details>

疑似 PICO / XR 相关服务：

- `CamRemotefsCopy` → `/vendor/bin/pico.camera.remotefs.copy.sh`
- `dumpstate_pico` → `/system/bin/dumpstate`
- `hal_keymanager_service` → `/vendor/bin/hw/vendor.bytedance.hardware.keymanager@1.0-service`
- `pico_offlinelogd` → `/vendor/bin/pico_offlinelogd`
- `picoinithmd` → `/vendor/bin/sh`
- `picoinitservice` → `/vendor/bin/sh`
- `pvrtrackingservice` → `/system_ext/bin/pvrtrackingservice`
- `pxr_init_service` → `/system_ext/bin/Pxr_Init_Service`
- `pxraikernelservice` → `/system_ext/bin/pxraikernelservice`
- `pxrcaptureservice` → `/system_ext/bin/pxrcaptureservice`
- `pxrconfigurationservice` → `/system_ext/bin/pxrconfigurationservice`
- `pxrcontrollerservice` → `/system_ext/bin/pxrcontrollerservice`
- `pxreyetrackingservice` → `/system_ext/bin/pxreyetrackingservice`
- `pxrhmdservice` → `/system_ext/bin/pxrhmdservice`
- `pxrmediacopyservice` → `/system_ext/bin/pxr.res.init.sh`
- `pxrmemoryboxservice` → `/system_ext/bin/pxrmemoryboxservice`
- `pxrmrsystemservice` → `/system_ext/bin/pxrmrsystemservice`
- `pxrnotificationservice` → `/system_ext/bin/pxrnotificationservice`
- `pxrseethroughservice` → `/system_ext/bin/pxrseethroughservice`
- `vendor.bytedance.hardware.eventtrack-service` → `/vendor/bin/hw/vendor.bytedance.hardware.eventtrack-service`
- `vendor.pico.camera-provider` → `/vendor/bin/hw/vendor.pico.camera.provider-service_64`
- `vendor.pico.factory_service` → `/vendor/bin/vendor_pico_factory_service`
- `vendor.pico.hardware.cds-service` → `/vendor/bin/hw/vendor.pico.hardware.cds-service`
- `vendor.sxrauxd` → `/system_ext/bin/qxrsplitauxservice`

## APK（216 个）

<details><summary>展开</summary>

- `product/app/DeviceStatisticsService/DeviceStatisticsService.apk`
- `product/app/LatinIME/LatinIME.apk`
- `product/app/ModuleMetadata/ModuleMetadata.apk`
- `product/app/SlardarOsClient/SlardarOsClient.apk`
- `product/app/SnapdragonDeskClock/SnapdragonDeskClock.apk`
- `product/app/remotesimlockservice/remotesimlockservice.apk`
- `product/app/uimgbaservice/uimgbaservice.apk`
- `product/app/uimlpaservice/uimlpaservice.apk`
- `product/app/webview/webview.apk`
- `product/overlay/CaeResCommon_Sys.apk`
- `product/overlay/CarrierConfigResCommon_Sys.apk`
- `product/overlay/CellBroadcastReceiverResCommon_Sys.apk`
- `product/overlay/CompanionDeviceManager__nosdcard__auto_generated_characteristics_rro.apk`
- `product/overlay/ConnectivityResCommon_Sys.apk`
- `product/overlay/DisplayCutoutEmulationCorner/DisplayCutoutEmulationCornerOverlay.apk`
- `product/overlay/DisplayCutoutEmulationDouble/DisplayCutoutEmulationDoubleOverlay.apk`
- `product/overlay/DisplayCutoutEmulationHole/DisplayCutoutEmulationHoleOverlay.apk`
- `product/overlay/DisplayCutoutEmulationTall/DisplayCutoutEmulationTallOverlay.apk`
- `product/overlay/DisplayCutoutEmulationWaterfall/DisplayCutoutEmulationWaterfallOverlay.apk`
- `product/overlay/FontNotoSerifSource/FontNotoSerifSourceOverlay.apk`
- `product/overlay/FrameworksResCommonQva_Sys.apk`
- `product/overlay/FrameworksResCommon_Sys.apk`
- `product/overlay/FrameworksResNonModem_Sys.apk`
- `product/overlay/NavigationBarMode3Button/NavigationBarMode3ButtonOverlay.apk`
- `product/overlay/NavigationBarModeGestural/NavigationBarModeGesturalOverlay.apk`
- `product/overlay/NcmTetheringResCommonGMS_Sys.apk`
- `product/overlay/NcmTetheringResCommon_Sys.apk`
- `product/overlay/NfcResCommon_Sys.apk`
- `product/overlay/NotesRoleEnabled/NotesRoleEnabledOverlay.apk`
- `product/overlay/SettingsResCommon_Sys.apk`
- `product/overlay/SystemUIResCommon_Sys.apk`
- `product/overlay/TelecommResCommon_Sys.apk`
- `product/overlay/TelephonyResCommon_Sys.apk`
- `product/overlay/TransparentNavigationBar/TransparentNavigationBarOverlay.apk`
- `product/overlay/UwbResCommonMainline_Sys.apk`
- `product/overlay/UwbResCommon_Sys.apk`
- `product/overlay/WifiResCommonMainline_Sys.apk`
- `product/overlay/WifiResCommon_Sys.apk`
- `product/overlay/framework-res__nosdcard__auto_generated_characteristics_rro.apk`
- `product/priv-app/MRService/MRService.apk`
- `product/priv-app/OpenMR/OpenMR.apk`
- `product/priv-app/OsTeaTracker/OsTeaTracker.apk`
- `product/priv-app/PicoKeyguard/PicoKeyguard.apk`
- `product/priv-app/ResourceUpdater/ResourceUpdater.apk`
- `product/priv-app/SSMR_Backend/SSMR_Backend.apk`
- `product/priv-app/SettingsIntelligence/SettingsIntelligence.apk`
- `product/priv-app/XRRuntime/XRRuntime.apk`
- `system/system/app/AvatarEditor/AvatarEditor.apk`
- `system/system/app/BluetoothMidiService/BluetoothMidiService.apk`
- `system/system/app/BookmarkProvider/BookmarkProvider.apk`
- `system/system/app/BusinessConnect3/BusinessConnect3.apk`
- `system/system/app/CameraExtensionsProxy/CameraExtensionsProxy.apk`
- `system/system/app/CaptivePortalLogin/CaptivePortalLogin.apk`
- `system/system/app/CertInstaller/CertInstaller.apk`
- `system/system/app/CompanionDeviceManager/CompanionDeviceManager.apk`
- `system/system/app/DeveloperHubService/DeveloperHubService.apk`
- `system/system/app/DolbyVisionService/DolbyVisionService.apk`
- `system/system/app/EasterEgg/EasterEgg.apk`
- `system/system/app/ExtShared/ExtShared.apk`
- `system/system/app/GroupPlay/GroupPlay.apk`
- `system/system/app/HTMLViewer/HTMLViewer.apk`
- `system/system/app/KeyChain/KeyChain.apk`
- `system/system/app/Matrix/Matrix.apk`
- `system/system/app/PICOConnect/PICOConnect.apk`
- `system/system/app/PUIShare/PUIShare.apk`
- `system/system/app/PacProcessor/PacProcessor.apk`
- `system/system/app/PicoCloudService/PicoCloudService.apk`
- `system/system/app/PicoCoreService/PicoCoreService.apk`
- `system/system/app/PicoUserCenter/PicoUserCenter.apk`
- `system/system/app/PrintRecommendationService/PrintRecommendationService.apk`
- `system/system/app/SimAppDialog/SimAppDialog.apk`
- `system/system/app/SpaceOSFwkApiTestsPrebuilt/SpaceOSFwkApiTestsPrebuilt.apk`
- `system/system/app/Traceur/Traceur.apk`
- `system/system/app/WallpaperBackup/WallpaperBackup.apk`
- `system/system/etc/security/fsverity/BuildManifest.apk`
- `system/system/framework/framework-res.apk`
- `system/system/priv-app/BackupRestoreConfirmation/BackupRestoreConfirmation.apk`
- `system/system/priv-app/BlockedNumberProvider/BlockedNumberProvider.apk`
- `system/system/priv-app/BuiltInPrintService/BuiltInPrintService.apk`
- `system/system/priv-app/Cae/Cae.apk`
- `system/system/priv-app/CalendarProvider/CalendarProvider.apk`
- `system/system/priv-app/ContactsProvider/ContactsProvider.apk`
- `system/system/priv-app/CredentialManager/CredentialManager.apk`
- `system/system/priv-app/DeviceAsWebcam/DeviceAsWebcam.apk`
- `system/system/priv-app/DeviceDiagnostics/DeviceDiagnostics.apk`
- `system/system/priv-app/DocumentsUI/DocumentsUI.apk`
- `system/system/priv-app/DownloadProvider/DownloadProvider.apk`
- `system/system/priv-app/DynamicSystemInstallationService/DynamicSystemInstallationService.apk`
- `system/system/priv-app/E2eeContactKeysProvider/E2eeContactKeysProvider.apk`
- `system/system/priv-app/EnterpriseAssistant-HMD/EnterpriseAssistant-HMD.apk`
- `system/system/priv-app/ExternalStorageProvider/ExternalStorageProvider.apk`
- `system/system/priv-app/FirmwareUpdate/FirmwareUpdate.apk`
- `system/system/priv-app/FusedLocation/FusedLocation.apk`
- `system/system/priv-app/Glow/Glow.apk`
- `system/system/priv-app/IconService/IconService.apk`
- `system/system/priv-app/InputDevices/InputDevices.apk`
- `system/system/priv-app/IntentResolver/IntentResolver.apk`
- `system/system/priv-app/LSpace/LSpace.apk`
- `system/system/priv-app/LocalTransport/LocalTransport.apk`
- `system/system/priv-app/ManagedProvisioning/ManagedProvisioning.apk`
- `system/system/priv-app/MediaCenter/MediaCenter.apk`
- `system/system/priv-app/MediaProviderLegacy/MediaProviderLegacy.apk`
- `system/system/priv-app/MtpService/MtpService.apk`
- `system/system/priv-app/MusicFX/MusicFX.apk`
- `system/system/priv-app/NetworkStack/NetworkStack.apk`
- `system/system/priv-app/PVRVerify/PVRVerify.apk`
- `system/system/priv-app/Performance_Tuner/Performance_Tuner.apk`
- `system/system/priv-app/PeripheralService/PeripheralService.apk`
- `system/system/priv-app/PicoAssistant/PicoAssistant.apk`
- `system/system/priv-app/PicoCamera/PicoCamera.apk`
- `system/system/priv-app/PicoCast/PicoCast.apk`
- `system/system/priv-app/PicoFactoryTest4/PicoFactoryTest4.apk`
- `system/system/priv-app/PicoFeedback/PicoFeedback.apk`
- `system/system/priv-app/PicoGallery/PicoGallery.apk`
- `system/system/priv-app/PicoIME/PicoIME.apk`
- `system/system/priv-app/PicoKeyboard/PicoKeyboard.apk`
- `system/system/priv-app/PicoMirrorCast/PicoMirrorCast.apk`
- `system/system/priv-app/PicoPackageInstaller/PicoPackageInstaller.apk`
- `system/system/priv-app/PicoQrCode/PicoQrCode.apk`
- `system/system/priv-app/PicoVideoPlayer/PicoVideoPlayer.apk`
- `system/system/priv-app/PicoViewer/PicoViewer.apk`
- `system/system/priv-app/ProxyHandler/ProxyHandler.apk`
- `system/system/priv-app/PvrMdm/PvrMdm.apk`
- `system/system/priv-app/PvrSwift/PvrSwift.apk`
- `system/system/priv-app/RoomCapture/RoomCapture.apk`
- `system/system/priv-app/SettingsProvider/SettingsProvider.apk`
- `system/system/priv-app/SharedStorageBackup/SharedStorageBackup.apk`
- `system/system/priv-app/Shell/Shell.apk`
- `system/system/priv-app/SoundPicker/SoundPicker.apk`
- `system/system/priv-app/SpaceBrowser/SpaceBrowser.apk`
- `system/system/priv-app/SpaceFiles/SpaceFiles.apk`
- `system/system/priv-app/SpaceLauncher/SpaceLauncher.apk`
- `system/system/priv-app/SpaceWebAppRuntime/SpaceWebAppRuntime.apk`
- `system/system/priv-app/SpatialAvatarService/SpatialAvatarService.apk`
- `system/system/priv-app/SpatialCalibration/SpatialCalibration.apk`
- `system/system/priv-app/SpatialGuide/SpatialGuide.apk`
- `system/system/priv-app/SpatialIPD/SpatialIPD.apk`
- `system/system/priv-app/SpatialProvision/SpatialProvision.apk`
- `system/system/priv-app/SpatialSeller/SpatialSeller.apk`
- `system/system/priv-app/SpatialSystemEnv/SpatialSystemEnv.apk`
- `system/system/priv-app/SpatialSystemUI/SpatialSystemUI.apk`
- `system/system/priv-app/SyncSpace/SyncSpace.apk`
- `system/system/priv-app/SystemUpdate2/SystemUpdate2.apk`
- `system/system/priv-app/Tag/Tag.apk`
- `system/system/priv-app/Talkback/Talkback.apk`
- `system/system/priv-app/UserDictionaryProvider/UserDictionaryProvider.apk`
- `system/system/priv-app/VpnDialogs/VpnDialogs.apk`
- `system/system/priv-app/WakeUpService/WakeUpService.apk`
- `system/system/priv-app/WifiAuthorize/WifiAuthorize.apk`
- `system/system/priv-app/WorldSpace/WorldSpace.apk`
- `system/system/priv-app/XRGuardianService/XRGuardianService.apk`
- `system/system/priv-app/XRRuntimeExtService/XRRuntimeExtService.apk`
- `system/system/priv-app/pvrfit/pvrfit.apk`
- `system/system/priv-app/seethroughsetting2/seethroughsetting2.apk`
- `system/system/priv-app/settings/settings.apk`
- `system/system/priv-app/store2d/store2d.apk`
- `system/system/priv-app/tobActivate/tobActivate.apk`
- `system/system/priv-app/tobMDM/tobMDM.apk`
- `system/system/priv-app/tobPicoShowHub/tobPicoShowHub.apk`
- `system/system/priv-app/tobSettings/tobSettings.apk`
- `system_ext/app/AccessibilityMenu/AccessibilityMenu.apk`
- `system_ext/app/DynamicDDSService/DynamicDDSService.apk`
- `system_ext/app/FrameworksUtilsSysService/FrameworksUtilsSysService.apk`
- `system_ext/app/ImsDataChannelService/ImsDataChannelService.apk`
- `system_ext/app/ImsRcsService/ImsRcsService.apk`
- `system_ext/app/NtnSatApp/NtnSatApp.apk`
- `system_ext/app/PowerOffAlarm/PowerOffAlarm.apk`
- `system_ext/app/PowerSaveMode/PowerSaveMode.apk`
- `system_ext/app/PvrManager/PvrManager.apk`
- `system_ext/app/QCC/QCC.apk`
- `system_ext/app/QColor/QColor.apk`
- `system_ext/app/QdcmFF/QdcmFF.apk`
- `system_ext/app/SimContact/SimContact.apk`
- `system_ext/app/WakeupService/WakeupService.apk`
- `system_ext/app/WigigTetheringRRO/WigigTetheringRRO.apk`
- `system_ext/app/aptxacu/aptxacu.apk`
- `system_ext/app/colorservice/colorservice.apk`
- `system_ext/app/uceShimService/uceShimService.apk`
- `system_ext/app/workloadclassifier/workloadclassifier.apk`
- `system_ext/etc/security/fsverity/BuildManifestSystemExt.apk`
- `system_ext/priv-app/AvatarPicker/AvatarPicker.apk`
- `system_ext/priv-app/EmergencyInfo/EmergencyInfo.apk`
- `system_ext/priv-app/QAS_DVC_MSP/QAS_DVC_MSP.apk`
- `system_ext/priv-app/QtiWifiService/QtiWifiService.apk`
- `system_ext/priv-app/QualcommSpeechService/QualcommSpeechService.apk`
- `system_ext/priv-app/Settings/Settings.apk`
- `system_ext/priv-app/StatementService/StatementService.apk`
- `system_ext/priv-app/StorageManager/StorageManager.apk`
- `system_ext/priv-app/WallpaperCropper/WallpaperCropper.apk`
- `system_ext/priv-app/WfdService/WfdService.apk`
- `system_ext/priv-app/aptxals/aptxals.apk`
- `system_ext/priv-app/com.qualcomm.qti.services.systemhelper/com.qualcomm.qti.services.systemhelper.apk`
- `system_ext/priv-app/dcf/dcf.apk`
- `system_ext/priv-app/dpmserviceapp/dpmserviceapp.apk`
- `system_ext/priv-app/xrcbservice/xrcbservice.apk`
- `system_ext/priv-app/xrvdservice/xrvdservice.apk`
- `system_ext/priv-app/xrwifiservice/xrwifiservice.apk`
- `vendor/app/CACertService/CACertService.apk`
- `vendor/app/CneApp/CneApp.apk`
- `vendor/app/ConnectionSecurityService/ConnectionSecurityService.apk`
- `vendor/app/IWlanService/IWlanService.apk`
- `vendor/app/QCC-TR-UI/QCC-TR-UI.apk`
- `vendor/app/QFingerprintService/QFingerprintService.apk`
- `vendor/app/TimeService/TimeService.apk`
- `vendor/app/TrustZoneAccessService/TrustZoneAccessService.apk`
- `vendor/app/TxPwrAdmin/TxPwrAdmin.apk`
- `vendor/app/com.qualcomm.qti.gpudrivers.canoe.api36/com.qualcomm.qti.gpudrivers.canoe.api36.apk`
- `vendor/overlay/FrameworksResTarget_Vendor.apk`
- `vendor/overlay/NfcResTarget.apk`
- `vendor/overlay/SecureElementResTarget_Vendor.apk`
- `vendor/overlay/UwbResTarget_Vendor.apk`
- `vendor/overlay/WifiResMainlineTarget.apk`
- `vendor/overlay/WifiResMainlineTarget_spf.apk`
- `vendor/overlay/WifiResTarget.apk`
- `vendor/overlay/WifiResTarget_spf.apk`
- `vendor/overlay/XpanResTarget_Vendor.apk`

</details>
