# 系统属性

由 `analysis/scripts/40_collect_props.py` 生成，只摘录与硬件和构建相关的属性。

## 属性文件

| 文件 | 属性数 |
|---|---:|
| `fs/odm/etc/build.prop` | 20 |
| `fs/product/etc/build.prop` | 54 |
| `fs/system/system/build.prop` | 239 |
| `fs/system/system/system_dlkm/etc/build.prop` | 16 |
| `fs/system_dlkm/etc/build.prop` | 16 |
| `fs/system_ext/etc/build.prop` | 42 |
| `fs/vendor/build.prop` | 328 |
| `fs/vendor/odm_dlkm/etc/build.prop` | 16 |
| `fs/vendor_dlkm/etc/build.prop` | 16 |

## 关键属性

| 属性 | 值 | 来源 |
|---|---|---|
| `persist.pvr.is_single_display` | `1` | fs/system/system/build.prop |
| `persist.pvr.is_space_os` | `1` | fs/system/system/build.prop |
| `persist.pvr.systemdowngrade.allowed` | `0` | fs/vendor/build.prop |
| `ro.board.api_frozen` | `true` | fs/vendor/build.prop |
| `ro.board.api_level` | `202504` | fs/vendor/build.prop |
| `ro.board.first_api_level` | `202504` | fs/vendor/build.prop |
| `ro.board.platform` | `canoe` | fs/vendor/build.prop |
| `ro.boot.dynamic_partitions` | `true` | fs/vendor/build.prop |
| `ro.build.display.id` | `6.3.1` | fs/system/system/build.prop |
| `ro.build.tags` | `release-keys` | fs/system/system/build.prop |
| `ro.build.type` | `user` | fs/system/system/build.prop |
| `ro.build.version.incremental` | `20261204022939` | fs/system/system/build.prop |
| `ro.build.version.release` | `16` | fs/system/system/build.prop |
| `ro.build.version.sdk` | `36` | fs/system/system/build.prop |
| `ro.build.version.security_patch` | `2026-11-01` | fs/system/system/build.prop |
| `ro.crypto.metadata_init_delete_all_keys.enabled` | `true` | fs/vendor/build.prop |
| `ro.hardware.egl` | `adreno` | fs/vendor/build.prop |
| `ro.hardware.keystore_desede` | `true` | fs/vendor/build.prop |
| `ro.hardware.vulkan` | `adreno` | fs/vendor/build.prop |
| `ro.kernel.qemu.gles` | `0` | fs/system/system/build.prop |
| `ro.opengles.version` | `196610` | fs/system/system/build.prop |
| `ro.opengles.version` | `196610` | fs/vendor/build.prop |
| `ro.pico.ota.version` | `6.3.1-202612040221-RELEASE-user-swan-b19307` | fs/vendor/build.prop |
| `ro.pico.tag` | `k` | fs/system/system/build.prop |
| `ro.product.board` | `swan` | fs/vendor/build.prop |
| `ro.product.first_api_level` | `36` | fs/vendor/build.prop |
| `ro.product.odm.brand` | `Pico` | fs/odm/etc/build.prop |
| `ro.product.odm.device` | `swan` | fs/odm/etc/build.prop |
| `ro.product.odm.manufacturer` | `Pico` | fs/odm/etc/build.prop |
| `ro.product.odm.model` | `B3110` | fs/odm/etc/build.prop |
| `ro.product.odm.name` | `swan` | fs/odm/etc/build.prop |
| `ro.product.odm_dlkm.brand` | `Pico` | fs/vendor/odm_dlkm/etc/build.prop |
| `ro.product.odm_dlkm.device` | `swan` | fs/vendor/odm_dlkm/etc/build.prop |
| `ro.product.odm_dlkm.manufacturer` | `Pico` | fs/vendor/odm_dlkm/etc/build.prop |
| `ro.product.odm_dlkm.model` | `B3110` | fs/vendor/odm_dlkm/etc/build.prop |
| `ro.product.odm_dlkm.name` | `swan` | fs/vendor/odm_dlkm/etc/build.prop |
| `ro.product.product.brand` | `qti` | fs/product/etc/build.prop |
| `ro.product.product.device` | `qssi_64` | fs/product/etc/build.prop |
| `ro.product.product.manufacturer` | `QUALCOMM` | fs/product/etc/build.prop |
| `ro.product.product.model` | `qssi system image for arm64` | fs/product/etc/build.prop |
| `ro.product.product.name` | `qssi_64` | fs/product/etc/build.prop |
| `ro.product.system.brand` | `qti` | fs/system/system/build.prop |
| `ro.product.system.device` | `qssi_64` | fs/system/system/build.prop |
| `ro.product.system.manufacturer` | `QUALCOMM` | fs/system/system/build.prop |
| `ro.product.system.model` | `qssi system image for arm64` | fs/system/system/build.prop |
| `ro.product.system.name` | `qssi_64` | fs/system/system/build.prop |
| `ro.product.system_dlkm.brand` | `qti` | fs/system/system/system_dlkm/etc/build.prop |
| `ro.product.system_dlkm.brand` | `Pico` | fs/system_dlkm/etc/build.prop |
| `ro.product.system_dlkm.device` | `qssi_64` | fs/system/system/system_dlkm/etc/build.prop |
| `ro.product.system_dlkm.device` | `swan` | fs/system_dlkm/etc/build.prop |
| `ro.product.system_dlkm.manufacturer` | `QUALCOMM` | fs/system/system/system_dlkm/etc/build.prop |
| `ro.product.system_dlkm.manufacturer` | `Pico` | fs/system_dlkm/etc/build.prop |
| `ro.product.system_dlkm.model` | `qssi system image for arm64` | fs/system/system/system_dlkm/etc/build.prop |
| `ro.product.system_dlkm.model` | `B3110` | fs/system_dlkm/etc/build.prop |
| `ro.product.system_dlkm.name` | `qssi_64` | fs/system/system/system_dlkm/etc/build.prop |
| `ro.product.system_dlkm.name` | `swan` | fs/system_dlkm/etc/build.prop |
| `ro.product.system_ext.brand` | `qti` | fs/system_ext/etc/build.prop |
| `ro.product.system_ext.device` | `qssi_64` | fs/system_ext/etc/build.prop |
| `ro.product.system_ext.manufacturer` | `QUALCOMM` | fs/system_ext/etc/build.prop |
| `ro.product.system_ext.model` | `qssi system image for arm64` | fs/system_ext/etc/build.prop |
| `ro.product.system_ext.name` | `qssi_64` | fs/system_ext/etc/build.prop |
| `ro.product.vendor.brand` | `Pico` | fs/vendor/build.prop |
| `ro.product.vendor.device` | `swan` | fs/vendor/build.prop |
| `ro.product.vendor.manufacturer` | `Pico` | fs/vendor/build.prop |
| `ro.product.vendor.model` | `B3110` | fs/vendor/build.prop |
| `ro.product.vendor.name` | `swan` | fs/vendor/build.prop |
| `ro.product.vendor_dlkm.brand` | `Pico` | fs/vendor_dlkm/etc/build.prop |
| `ro.product.vendor_dlkm.device` | `swan` | fs/vendor_dlkm/etc/build.prop |
| `ro.product.vendor_dlkm.manufacturer` | `Pico` | fs/vendor_dlkm/etc/build.prop |
| `ro.product.vendor_dlkm.model` | `B3110` | fs/vendor_dlkm/etc/build.prop |
| `ro.product.vendor_dlkm.name` | `swan` | fs/vendor_dlkm/etc/build.prop |
| `ro.pui.build.version` | `6.3.1` | fs/system/system/build.prop |
| `ro.pvr.display.dfps.support` | `1` | fs/vendor/build.prop |
| `ro.pvr.internal.version` | `c000_rf01_bv1.0.1_sv6.3.1_202612040221_swan_b19307_user` | fs/vendor/build.prop |
| `ro.soc.manufacturer` | `QTI` | fs/vendor/build.prop |
| `ro.surface_flinger.clear_slots_with_set_layer_buffer` | `false` | fs/vendor/build.prop |
| `ro.surface_flinger.force_hwc_copy_for_virtual_displays` | `true` | fs/vendor/build.prop |
| `ro.surface_flinger.game_default_frame_rate_override` | `60` | fs/system/system/build.prop |
| `ro.surface_flinger.game_default_frame_rate_override` | `60` | fs/vendor/build.prop |
| `ro.surface_flinger.has_HDR_display` | `true` | fs/vendor/build.prop |
| `ro.surface_flinger.has_wide_color_display` | `true` | fs/vendor/build.prop |
| `ro.surface_flinger.max_frame_buffer_acquired_buffers` | `3` | fs/vendor/build.prop |
| `ro.surface_flinger.max_virtual_display_dimension` | `4096` | fs/vendor/build.prop |
| `ro.surface_flinger.protected_contents` | `true` | fs/vendor/build.prop |
| `ro.surface_flinger.set_touch_timer_ms` | `200` | fs/vendor/build.prop |
| `ro.surface_flinger.supports_background_blur` | `1` | fs/vendor/build.prop |
| `ro.surface_flinger.use_color_management` | `true` | fs/vendor/build.prop |
| `ro.surface_flinger.use_content_detection_for_refresh_rate` | `true` | fs/vendor/build.prop |
| `ro.surface_flinger.wcg_composition_dataspace` | `143261696` | fs/vendor/build.prop |
| `ro.vendor.build.fingerprint` | `Pico/swan/swan:16/BQ2A.260122.002-BP2A.250705.008/20261204025008:user/release-keys` | fs/vendor/build.prop |
| `ro.vendor.build.security_patch` | `2026-11-01` | fs/vendor/build.prop |
| `ro.virtual_ab.batch_writes` | `true` | fs/vendor/build.prop |
| `ro.virtual_ab.compression.enabled` | `true` | fs/vendor/build.prop |
| `ro.virtual_ab.compression.threads` | `true` | fs/vendor/build.prop |
| `ro.virtual_ab.compression.xor.enabled` | `true` | fs/vendor/build.prop |
| `ro.virtual_ab.enabled` | `true` | fs/vendor/build.prop |
| `ro.virtual_ab.io_uring.enabled` | `true` | fs/vendor/build.prop |
| `ro.virtual_ab.userspace.snapshots.enabled` | `true` | fs/vendor/build.prop |
| `ro.zygote` | `zygote64` | fs/vendor/build.prop |
