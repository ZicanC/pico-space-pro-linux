# copro 协议栈：静态清单

由 `analysis/scripts/80_copro.py` 生成。只读取符号名、模块元信息和短字符串。

## 模块总览

| 模块 | 描述 | 许可证 | 依赖（modinfo） | 导出符号数 | 函数数 |
|---|---|---|---|---:|---:|
| `copro_als` | Copro als driver | GPL v2 | `copro_common`, `copro_literpc`, `copro_pcie`, `copro_litequeue` | 0 | 23 |
| `copro_boot` | Bytedance Copro Boot drvier | GPL v2 | `copro_hdma` | 4 | 16 |
| `copro_common` | Sensor Coprocessor Common Module | GPL v2 | `copro_litequeue` | 6 | 6 |
| `copro_diag` | Diag service module | GPL v2 | `copro_literpc` | 3 | 75 |
| `copro_hdma` | Co-Processor plus PCIe hdma-pcie; Synopsys DesignWare eDMA controller core driver | GPL v2, GPL v2 | `copro_pcie`, `copro_pm` | 8 | 87 |
| `copro_liteipc` | PCI-based IPC drvier; Lite IPC drvier | GPL v2, GPL v2 | `copro_pcie`, `trace_console`, `copro_pm` | 15 | 80 |
| `copro_litequeue` | copro lq driver | GPL v2 | `copro_pcie`, `copro_pm`, `trace_console`, `copro_liteipc` | 6 | 35 |
| `copro_literpc` | LiteRPC chrdev driver; LiteRPC Driver; LiteRPC name service | GPL v2, GPL v2, GPL v2 | `bd_event`, `trace_console`, `copro_pcie`, `copro_pm` | 18 | 93 |
| `copro_mesh` | copro mesh_transfer driver | GPL v2 | `copro_hdma` | 0 | 9 |
| `copro_nv` | Bytedance non-volatile partition drvier | GPL v2 | `copro_hdma` | 0 | 9 |
| `copro_pcie` | Co-Processor plus PCIe Debug; Co-Processor plus PCIe iATU; Co-Processor plus PCIe MSI; Co-Processor plus PCIe Platform | GPL v2, GPL v2, GPL v2, GPL v2 | `bd_event`, `trace_console`, `qcom_ipc_logging`, `pci-msm-drv`, `copro_pm` | 26 | 73 |
| `copro_pm` | Support for Coprocess power manager | GPL v2 | `bd_event`, `hmd_pm` | 11 | 24 |
| `copro_ramdump` | Support for Coprocess exception handler | GPL v2 | `copro_reset`, `copro_liteipc`, `copro_hdma` | 0 | 25 |
| `copro_reset` | Copro reset driver | GPL v2 | `copro_pcie`, `pci-msm-drv`, `copro_pm`, `copro_liteipc`, `copro_boot`, `time_sync` | 4 | 52 |
| `copro_rmtfs` | Bytedance Remote Filesystem drvier | GPL v2 | `copro_hdma`, `copro_literpc` | 0 | 12 |
| `copro_sensor` | Copro sensor driver | GPL v2 | `copro_common`, `copro_literpc`, `trace_console`, `copro_litequeue` | 0 | 35 |
| `copro_test` | LiteRPC test demo; Co-Processor plus APP Debug; copro test; Co-Processor plus test main | GPL v2, GPL v2, GPL v2, GPL v2 | `bd_event`, `copro_hdma`, `copro_liteipc`, `copro_litequeue`, `copro_literpc`, `copro_pm`, `pci-msm-drv`, `copro_pcie` | 3 | 117 |
| `copro_thermal` | Support for Coprocess Thermal | GPL v2 | `copro_literpc`, `copro_pm`, `thermal_collector` | 0 | 10 |
| `copro_virtio` | Copro virtio driver; Copro master virtio | GPL v2, GPL v2 | `copro_pcie`, `copro_pm`, `copro_liteipc`, `virtio_rpmsg_bus` | 0 | 50 |
| `copro_vtty` | Bytedance Virtual Serial Port driver | GPL | `copro_pcie`, `copro_liteipc`, `copro_pm`, `copro_reset` | 0 | 44 |
| `hmd_pm` | hmd_power_manager driver | GPL | `bd_event` | 7 | 36 |
| `ipclite` | IPCLite Driver | GPL v2 |  | 22 | 56 |
| `ipclite_test` |  | GPL v2 | `ipclite` | 0 | 24 |
| `lsfpga` | low speed fpga manager | GPL v2 | `cable_mngr`, `trace_console`, `hmd_pm` | 10 | 164 |
| `vivid` | vivid device driver | GPL | `pico_offlinelog`, `copro_literpc`, `copro_pcie`, `copro_litequeue`, `time_sync`, `thermal_collector`, `copro_liteipc` | 0 | 188 |
| `vivid_fw_mgr` | vivid fw mgr driver; fpga box; common i2c flash driver; common sspi flash driver; lontium lt7911 driver; vivid norflash driver; vivid sspi flash driver | GPL, GPL v2, GPL v2, GPL v2, GPL v2, GPL v2, GPL v2 | `bd_typec`, `copro_pm` | 1 | 151 |

## 模块之间的依赖（按实际导入的符号）

```
copro_als -> copro_common  (4: copro_lq_open_retry, copro_sensor_ring_buffer_init, fill_rpc_blob_head, is_not_empty)
copro_als -> copro_litequeue  (2: lq_close, lq_read)
copro_als -> copro_literpc  (5: literpc_bevent_cons_deregister, literpc_bevent_cons_register, literpc_connect_server, literpc_disconnect_server, literpc_send_timeout)
copro_als -> copro_pcie  (1: copro_pci_get_pci_dev)
copro_boot -> copro_hdma  (2: copro_hdma_send, copro_hdma_state)
copro_common -> copro_litequeue  (1: lq_open)
copro_diag -> copro_literpc  (6: literpc_bevent_cons_register, literpc_connect_server, literpc_create_server, literpc_destroy_server, literpc_disconnect_server, literpc_send_timeout)
copro_hdma -> copro_pcie  (7: copro_buffer_map, copro_buffer_unmap, copro_cons_deregister, copro_cons_register, copro_pci_get_pci_dev, copro_pci_get_stall …)
copro_hdma -> copro_pm  (2: copro_pm_cons_deregister, copro_pm_cons_register)
copro_liteipc -> copro_pcie  (9: copro_buffer_alloc, copro_buffer_free, copro_cons_deregister, copro_cons_register, copro_pci_get_pci_dev, copro_pci_get_region …)
copro_liteipc -> copro_pm  (4: copro_pm_ipc_deregister, copro_pm_ipc_register, copro_pm_runtime_get_sync, copro_pm_runtime_put_sync)
copro_litequeue -> copro_liteipc  (4: lite_ipc_deinit, lite_ipc_init, lite_ipc_register_msg_cb, lite_ipc_send)
copro_litequeue -> copro_pcie  (9: copro_buffer_alloc, copro_buffer_free, copro_cons_deregister, copro_cons_register, copro_pci_get_dev, copro_pci_get_pci_dev …)
copro_litequeue -> copro_pm  (4: copro_pm_cons_deregister, copro_pm_cons_register, copro_pm_runtime_get_sync, copro_pm_runtime_put_sync)
copro_literpc -> copro_pcie  (1: copro_pci_get_stall)
copro_literpc -> copro_pm  (4: copro_pm_cons_deregister, copro_pm_cons_register, copro_pm_runtime_get_sync, copro_pm_runtime_put_sync)
copro_mesh -> copro_hdma  (1: copro_hdma_send)
copro_nv -> copro_hdma  (1: copro_hdma_send)
copro_pcie -> copro_pm  (3: copro_pm_cons_deregister, copro_pm_cons_register, copro_pm_shutdown)
copro_pm -> hmd_pm  (1: hmd_pm_vote)
copro_ramdump -> copro_hdma  (1: copro_hdma_send)
copro_ramdump -> copro_liteipc  (3: lite_ipc_init, lite_ipc_register_msg_cb, lite_ipc_send)
copro_ramdump -> copro_reset  (2: do_copro_reset, rstevent_notifier_register)
copro_reset -> copro_boot  (2: env_trigger_copro_boot, get_img_version)
copro_reset -> copro_liteipc  (6: lite_ipc_deinit, lite_ipc_dump_msg, lite_ipc_init, lite_ipc_register_msg_cb, lite_ipc_send, lite_ipc_send_with_flags)
copro_reset -> copro_pcie  (8: copro_cons_register, copro_pci_get_pci_dev, copro_pci_get_suspended, copro_pci_msi_free, copro_pci_msi_request, copro_pci_register_reset_callback …)
copro_reset -> copro_pm  (2: copro_pm_cons_register, copro_pm_runtime_set_status)
copro_rmtfs -> copro_hdma  (1: copro_hdma_send)
copro_rmtfs -> copro_literpc  (3: literpc_bevent_cons_deregister, literpc_bevent_cons_register, literpc_is_a55_online)
copro_sensor -> copro_common  (4: copro_lq_open_retry, copro_sensor_ring_buffer_init, fill_rpc_blob_head, is_not_empty)
copro_sensor -> copro_litequeue  (3: lq_close, lq_getinfo, lq_read)
copro_sensor -> copro_literpc  (5: literpc_bevent_cons_deregister, literpc_bevent_cons_register, literpc_connect_server, literpc_disconnect_server, literpc_send_timeout)
copro_test -> copro_hdma  (5: copro_hdma_prepare, copro_hdma_remote_addr_update, copro_hdma_run, copro_hdma_send, copro_hdma_unprepare)
copro_test -> copro_liteipc  (4: lite_ipc_deinit, lite_ipc_init, lite_ipc_register_msg_cb, lite_ipc_send)
copro_test -> copro_litequeue  (4: lq_close, lq_open, lq_read, lq_write)
copro_test -> copro_literpc  (7: literpc_connect_server, literpc_create_server, literpc_destroy_server, literpc_disconnect_server, literpc_send, literpc_send_async …)
copro_test -> copro_pcie  (2: copro_pci_get_region, copro_pci_get_suspended)
copro_test -> copro_pm  (2: copro_pm_runtime_get_sync, copro_pm_runtime_put_sync)
copro_thermal -> copro_literpc  (6: literpc_bevent_cons_deregister, literpc_bevent_cons_register, literpc_connect_server, literpc_disconnect_server, literpc_is_a55_online, literpc_send_timeout)
copro_thermal -> copro_pm  (2: copro_pm_cons_deregister, copro_pm_cons_register)
copro_virtio -> copro_liteipc  (5: copro_ipc_clear_ack, copro_ipc_recv_msg, copro_ipc_send_msg_non_block, release_ipc_channel, request_ipc_channel)
copro_virtio -> copro_pcie  (10: copro_buffer_alloc, copro_buffer_free, copro_cons_deregister, copro_cons_register, copro_pci_get_dev, copro_pci_get_pci_dev …)
copro_virtio -> copro_pm  (2: copro_pm_cons_deregister, copro_pm_cons_register)
copro_vtty -> copro_liteipc  (3: lite_ipc_init, lite_ipc_register_msg_cb, lite_ipc_send)
copro_vtty -> copro_pcie  (5: copro_buffer_alloc, copro_buffer_free, copro_cons_register, copro_pci_get_dev, copro_pci_get_region)
copro_vtty -> copro_pm  (1: copro_pm_cons_register)
copro_vtty -> copro_reset  (2: get_copro_local_time, rstevent_notifier_register)
ipclite_test -> ipclite  (9: get_global_partition_info, ipclite_global_atomic_dec, ipclite_global_atomic_inc, ipclite_global_test_and_clear_bit, ipclite_global_test_and_set_bit, ipclite_hw_mutex_acquire …)
lsfpga -> hmd_pm  (2: hmd_pm_bevent_cons_register, hmd_pm_vote)
vivid -> copro_liteipc  (3: lite_ipc_deinit, lite_ipc_init_with_flags, lite_ipc_register_msg_cb)
vivid -> copro_litequeue  (6: lq_close, lq_get_avail_cnt, lq_getinfo, lq_open, lq_read, lq_write)
vivid -> copro_literpc  (3: literpc_connect_server, literpc_disconnect_server, literpc_send_timeout)
vivid -> copro_pcie  (3: copro_buffer_map, copro_buffer_map_dmabuf, copro_buffer_unmap)
vivid_fw_mgr -> copro_pm  (2: copro_pm_cons_deregister, copro_pm_cons_register)
```

## 每个模块的细节

### `copro_als`

- **description**：`Copro als driver`
- **alias**：`of:N*T*Cbytedance,copro-als`；`of:N*T*Cbytedance,copro-alsC*`
- **of compatible**：`bytedance,copro-als`
- **设备 / 通道名候选**：`als_buffer_deinit`, `als_buffer_init`, `als_cfg_cmd`, `als_client_cleanup`, `als_client_setup`, `als_connect_server_retry`, `als_disconnect_server`, `als_ioctl`, `als_mmap`, `als_open`, `als_release`, `als_ring_mmap_check`, `als_sensor_close`, `als_sensor_close_channel`, `als_sensor_config`, `als_sensor_create_thread`, `als_sensor_open`, `als_sensor_open_channel`, `als_sensor_start_stream`, `als_sensor_stop_stream`, `als_sensor_thread`, `als_stop_streaming`, `bd_copro_als`, `bytedance_copro_als`, `copro_als`, `copro_als_bevent_notify`, `copro_als_bevent_register`, `copro_als_cleanup_common`, `copro_als_cleanup_params`, `copro_als_probe`, `copro_als_reconfig`, `copro_als_remove`, `copro_als_resume`, `copro_als_ring_mmap`, `copro_als_shutdown`, `copro_als_suspend`, `copro_als_thread`, `sensor_vivian_svr`

### `copro_boot`

- **description**：`Bytedance Copro Boot drvier`
- **alias**：`of:N*T*Cbytedance,cboot`；`of:N*T*Cbytedance,cbootC*`
- **import_ns**：`ANDROID_GKI_VFS_EXPORT_ONLY`
- **of compatible**：`bytedance,cboot`, `qcom,msm-imem`
- **导出符号（4）**：`copro_screen_config`, `env_trigger_copro_boot`, `get_img_version`, `trigger_copro_boot`
- **设备 / 通道名候选**：`bootsrv`, `cboot`, `copro_boot`, `copro_boot_ioctl`, `copro_bootargs`, `copro_cmdline`, `copro_cmdline_read`, `copro_screen_config`, `env_trigger_copro_boot`, `trigger_copro_boot`
- **文件路径**：`../vendor/bytedance/drivers/cboot/cboot.c`

### `copro_common`

- **description**：`Sensor Coprocessor Common Module`
- **导出符号（6）**：`copro_lq_open_retry`, `copro_sensor_ring_buffer_init`, `fill_rpc_blob_head`, `is_not_empty`, `ring_buffer_deinit`, `ring_buffer_put`
- **设备 / 通道名候选**：`copro_lq_open_retry`, `copro_sensor_ring_buffer_init`, `fill_rpc_blob_head`

### `copro_diag`

- **description**：`Diag service module`
- **alias**：`usbfunc:cpd`
- **导出符号（3）**：`cpdser_disconnect`, `cpdser_resume`, `cpdser_suspend`
- **设备 / 通道名候选**：`copro_ddmsg_debug`, `copro_diag`, `copro_diag_lrpc_notify`, `cpmsg_dlrpc_recvcb`, `cpmsg_handler`, `diag_ap_svr`, `diag_cmdmsg_recvcb`, `diag_debug_report`, `diag_debug_write`, `diag_event`, `diag_genl_write`, `diag_service_init`, `diag_teatracker_write`, `diag_vivian_svr`, `diagmsg_init`, `diagmsg_pack`, `dliterpc_init`, `dliterpc_msg_recvcb_register`, `dliterpc_msg_send`, `dlrpc_factory_msg_handle`, `false`
- **文件路径**：`../vendor/bytedance/drivers/dfx/diag/ddebug.c`, `../vendor/bytedance/drivers/dfx/diag/diagmsg.c`, `../vendor/bytedance/drivers/dfx/diag/msghandle/cpmsghandle.c`, `../vendor/bytedance/drivers/dfx/diag/msghandle/msghandle.c`, `../vendor/bytedance/drivers/dfx/diag/port/f_cpd.c`, `../vendor/bytedance/drivers/dfx/diag/port/u_cpd.c`

### `copro_hdma`

- **description**：`Co-Processor plus PCIe hdma-pcie`；`Synopsys DesignWare eDMA controller core driver`
- **导出符号（8）**：`copro_dw_edma_probe`, `copro_dw_edma_remove`, `copro_hdma_prepare`, `copro_hdma_remote_addr_update`, `copro_hdma_run`, `copro_hdma_send`, `copro_hdma_state`, `copro_hdma_unprepare`
- **设备 / 通道名候选**：`copro-pcie-hdma`, `copro_chan_state_to_invalid`, `copro_dma_probe`, `copro_dw_edma_probe`, `copro_dw_edma_remove`, `copro_hdma`, `copro_hdma_chan_start`, `copro_hdma_prepare`, `copro_hdma_remote_addr_update`, `copro_hdma_run`, `copro_hdma_send`, `copro_hdma_state`, `copro_hdma_unprepare`, `dw_edma_pcie_probe`, `pcie_hdma_bevent`, `pcie_hdma_pm_bevent`
- **文件路径**：`../vendor/bytedance/drivers/hdma/copro_edma_pcie.c`, `../vendor/bytedance/drivers/hdma/dw-edma-core.c`

### `copro_liteipc`

- **description**：`PCI-based IPC drvier`；`Lite IPC drvier`
- **alias**：`of:N*T*Cbytedance,copro-ipc`；`of:N*T*Cbytedance,copro-ipcC*`；`of:N*T*Cbytedance,lite-ipc`；`of:N*T*Cbytedance,lite-ipcC*`
- **of compatible**：`bytedance,copro-ipc`, `bytedance,lite-ipc`
- **导出符号（15）**：`copro_ipc_clear_ack`, `copro_ipc_peek_msgs`, `copro_ipc_recv_msg`, `copro_ipc_send_msg_non_block`, `copro_ipc_trigger`, `lite_ipc_deinit`, `lite_ipc_dump_msg`, `lite_ipc_init`, `lite_ipc_init_with_flags`, `lite_ipc_recv`, `lite_ipc_register_msg_cb`, `lite_ipc_send`, `lite_ipc_send_with_flags`, `release_ipc_channel`, `request_ipc_channel`
- **设备 / 通道名候选**：`copro-ipc`, `copro_ipc`, `copro_ipc_bar_recv`, `copro_ipc_chan_check`, `copro_ipc_clear_ack`, `copro_ipc_init`, `copro_ipc_init_chans`, `copro_ipc_mem_handshake_thread`, `copro_ipc_mem_mode_init`, `copro_ipc_pcie_link_state_notify`, `copro_ipc_peek_msgs`, `copro_ipc_probe`, `copro_ipc_recv_msg`, `copro_ipc_remove`, `copro_ipc_send_msg`, `copro_ipc_send_msg_non_block`, `copro_ipc_set_online`, `copro_ipc_trigger`, `copro_ipc_tx_ack_handler`, `copro_liteipc`, `get_ipc_channel`, `ipc-domain`, `ipc_chan_write`, `ipc_handshake_thread`, `ipc_pcie_notify`, `ipc_register_notifier`, `ipc_unregister_notifier`, `lite-ipc`, `lite-ipc-rx`, `lite-ipc-tx-ack`, `lite_ipc_deinit`, `lite_ipc_dump_msg`, `lite_ipc_earlymsg_cache`, `lite_ipc_earlymsg_free`, `lite_ipc_earlymsg_handle`, `lite_ipc_get_lite_ipc`, `lite_ipc_hdl_msg`, `lite_ipc_init`, `lite_ipc_init_with_flags`, `lite_ipc_ioctl`
- **文件路径**：`../vendor/bytedance/drivers/ipc/copro_ipc.c`, `../vendor/bytedance/drivers/ipc/lite-ipc.c`, `../vendor/bytedance/drivers/ipc/trace_copro_ipc_events.h`, `field "entry->buf" at ../vendor/bytedance/drivers/ipc/trace_copro_ipc_events.h:35`, `field "entry->buf" at ../vendor/bytedance/drivers/ipc/trace_copro_ipc_events.h:60`

### `copro_litequeue`

- **description**：`copro lq driver`
- **alias**：`of:N*T*Cbytedance,copro-lite_queue`；`of:N*T*Cbytedance,copro-lite_queueC*`
- **of compatible**：`bytedance,copro-lite_queue`
- **导出符号（6）**：`lq_close`, `lq_get_avail_cnt`, `lq_getinfo`, `lq_open`, `lq_read`, `lq_write`
- **设备 / 通道名候选**：`copro-lite_queque`, `copro_litequeue`, `copro_table`, `litequeue`, `liteuqeue_pcie_notify`, `liteuqeue_pm_notify`
- **文件路径**：`../vendor/bytedance/drivers/lite_queue/copro_lite_queue.c`, `../vendor/bytedance/drivers/lite_queue/litequeue_cmd.c`

### `copro_literpc`

- **description**：`LiteRPC chrdev driver`；`LiteRPC Driver`；`LiteRPC name service`
- **alias**：`rpmsg:rpmsg_chrdev:A55`
- **导出符号（18）**：`literpc_allocate_addr`, `literpc_bevent_cons_deregister`, `literpc_bevent_cons_register`, `literpc_connect_server`, `literpc_create_server`, `literpc_destroy_server`, `literpc_disconnect_server`, `literpc_ept_cb`, `literpc_eptdev_create`, `literpc_eptdev_destroy`, `literpc_find_eptdev`, `literpc_is_a55_online`, `literpc_ns_create`, `literpc_ns_destroy`, `literpc_release_addr`, `literpc_send`, `literpc_send_async`, `literpc_send_timeout`
- **设备 / 通道名候选**：`copro_literpc`, `literpc`, `literpc_addr_allocator_exit`, `literpc_addr_allocator_init`, `literpc_alloc_session`, `literpc_allocate_addr`, `literpc_bevent`, `literpc_bevent_cons_deregister`, `literpc_bevent_cons_register`, `literpc_chrdev`, `literpc_chrdev_probe`, `literpc_connect_server`, `literpc_create_ept`, `literpc_create_server`, `literpc_destroy_ept`, `literpc_destroy_server`, `literpc_disconnect_server`, `literpc_ept_cb`, `literpc_ept_write_msg`, `literpc_eptdev_create`, `literpc_eptdev_destroy`, `literpc_eptdev_open`, `literpc_eptdev_read_iter`, `literpc_eptdev_write_iter`, `literpc_fill_clt_eptinfo`, `literpc_fill_svr_eptinfo`, `literpc_find_eptdev`, `literpc_get_remote_server_addr`, `literpc_is_a55_online`, `literpc_ns_cb`, `literpc_ns_create`, `literpc_ns_destroy`, `literpc_pm_notify`, `literpc_receive_thread`, `literpc_release_addr`, `literpc_send`, `literpc_send_async`, `literpc_send_timeout`, `pcie_stall_cnt`, `queue_depth`
- **文件路径**：`../vendor/bytedance/drivers/literpc/literpc_char.c`, `../vendor/bytedance/drivers/literpc/literpc_lib.c`

### `copro_mesh`

- **description**：`copro mesh_transfer driver`
- **of compatible**：`bytedance,copro-mesh_transfer`
- **设备 / 通道名候选**：`copro-mesh_transfer`, `mesh_transfer`, `mesh_transfer_ioctl`, `mesh_transfer_probe`

### `copro_nv`

- **description**：`Bytedance non-volatile partition drvier`
- **alias**：`of:N*T*Cbytedance,nv`；`of:N*T*Cbytedance,nvC*`
- **of compatible**：`bytedance,nv`
- **设备 / 通道名候选**：`copro_nv`, `nv_ioctl`

### `copro_pcie`

- **description**：`Co-Processor plus PCIe Debug`；`Co-Processor plus PCIe iATU`；`Co-Processor plus PCIe MSI`；`Co-Processor plus PCIe Platform`
- **alias**：`pci:v00001E93d0000100Bsv*sd*bc*sc*i*`；`pci:v000015B3d0000101Fsv*sd*bc*sc*i*`
- **import_ns**：`DMA_BUF`
- **of compatible**：`bytedance,copro-platform`, `qcom,iommu-dma`, `qcom,iommu-group`
- **导出符号（26）**：`copro_buffer_alloc`, `copro_buffer_free`, `copro_buffer_map`, `copro_buffer_map_dmabuf`, `copro_buffer_unmap`, `copro_cons_deregister`, `copro_cons_register`, `copro_pci_buffer_dumpall`, `copro_pci_clear_stall`, `copro_pci_config_access`, `copro_pci_get_dev`, `copro_pci_get_pci_dev`, `copro_pci_get_region`, `copro_pci_get_stall`, `copro_pci_get_suspended`, `copro_pci_msi_free`, `copro_pci_msi_request`, `copro_pci_register_reset_callback`, `copro_pci_remove_ep`, `copro_pci_runtime_get_sync`, `copro_pci_runtime_put_sync`, `copro_pci_set_stall`, `copro_pci_target_to_addr`, `copro_pci_unregister_reset_callback`, `pci_lsm_dma_buf_attach`, `pci_lsm_dma_buf_detach`
- **设备 / 通道名候选**：`copro-pcie`, `copro-pcie-long`, `copro-platform`, `copro_bevent`, `copro_buffer`, `copro_buffer_alloc`, `copro_buffer_free`, `copro_buffer_map`, `copro_buffer_map_dmabuf`, `copro_buffer_sgl_init`, `copro_buffer_unmap`, `copro_buffer_unmap_dmabuf`, `copro_cons_deregister`, `copro_cons_register`, `copro_device_init`, `copro_dma_buffer_init`, `copro_init`, `copro_init_kernel_pages`, `copro_init_user_pages`, `copro_ipc_logging_init`, `copro_pci`, `copro_pci_buffer_deinit`, `copro_pci_buffer_dumpall`, `copro_pci_buffer_init`, `copro_pci_clear_stall`, `copro_pci_config_access`, `copro_pci_dev_resume`, `copro_pci_dev_suspend`, `copro_pci_enable`, `copro_pci_err_handler_exit`, `copro_pci_err_handler_init`, `copro_pci_error_detected`, `copro_pci_event_cb`, `copro_pci_get_dev`, `copro_pci_get_pci_dev`, `copro_pci_get_region`, `copro_pci_get_stall`, `copro_pci_get_suspended`, `copro_pci_icc_vote`, `copro_pci_init_smmu`
- **文件路径**：`../vendor/bytedance/drivers/pci/copro_buffer.c`, `../vendor/bytedance/drivers/pci/pci.c`

### `copro_pm`

- **description**：`Support for Coprocess power manager`
- **of compatible**：`bytedance,copro-pm`
- **导出符号（11）**：`copro_pm_cons_deregister`, `copro_pm_cons_register`, `copro_pm_ipc_deregister`, `copro_pm_ipc_register`, `copro_pm_runtime_get_async`, `copro_pm_runtime_get_sync`, `copro_pm_runtime_put_async`, `copro_pm_runtime_put_sync`, `copro_pm_runtime_set_status`, `copro_pm_shutdown`, `copro_pm_state_get`
- **设备 / 通道名候选**：`copro-pm`, `copro_pm_bevent`, `copro_pm_cons_deregister`, `copro_pm_cons_register`, `copro_pm_ipc_deregister`, `copro_pm_ipc_register`, `copro_pm_runtime_get_async`, `copro_pm_runtime_get_sync`, `copro_pm_runtime_put_async`, `copro_pm_runtime_put_sync`, `copro_pm_runtime_set_status`, `copro_pm_shutdown`, `copro_pm_state_get`

### `copro_ramdump`

- **description**：`Support for Coprocess exception handler`
- **import_ns**：`VFS_internal_I_am_really_a_filesystem_and_am_NOT_a_driver`
- **of compatible**：`bytedance,copro-ramdump`
- **设备 / 通道名候选**：`copro-ramdump`, `copro_ramdump`, `ramdump_close_file`, `ramdump_create_file`, `ramdump_disable_irq`, `ramdump_enable_irq`, `ramdump_exception_handler`, `ramdump_files_init`, `ramdump_handle_field_trans_req`, `ramdump_handle_prepare_req`, `ramdump_handle_struct_trans_req`, `ramdump_handle_trans_finish`, `ramdump_ipcmgr_init`, `ramdump_ipcwq`, `ramdump_irq_init`, `ramdump_liteipc`, `ramdump_liteipc_init`, `ramdump_liteipc_msgcb`, `ramdump_liteipc_msglist_clean`, `ramdump_liteipc_worker`, `ramdump_local_addr_alloc`, `ramdump_log_files_finish`, `ramdump_log_files_prepare`, `ramdump_log_files_write`, `ramdump_path_init`, `ramdump_probe`, `ramdump_receive_and_write_file`, `ramdump_record_exceinfo_to_file`, `ramdump_remove_file`, `ramdump_write_file`, `vivian_log`
- **文件路径**：`%s-%s-%08lld-%d.bin`, `../vendor/bytedance/drivers/dfx/ramdump/rdp_liteipc.c`, `.bin`, `/data/copro/ramdump/`, `/data/copro/ramdump/exception_info`

### `copro_reset`

- **description**：`Copro reset driver`
- **of compatible**：`bytedance,copro-reset`
- **导出符号（4）**：`do_copro_reset`, `get_copro_local_time`, `rstevent_notifier_register`, `rstevent_notifier_unregister`
- **设备 / 通道名候选**：`copro`, `copro-reset`, `copro_hbtimer_callback`, `copro_heartbeat_init`, `copro_heartbeat_pm`, `copro_heartbeat_pm_notify`, `copro_logtime_sync_init`, `copro_pevent_pcie_notify`, `copro_power_notify_init`, `copro_reset`, `copro_reset_charger_mode`, `copro_reset_config_init`, `copro_reset_exit`, `copro_reset_gpio_init`, `copro_reset_init`, `copro_reset_log_battery`, `copro_reset_prop_init`, `copro_reset_recovery_mode`, `cphb_ipc_worker`, `cphb_ipcmsg_callback`, `do_copro_clkdisable`, `do_copro_clkenable`, `do_copro_powerdown_seq`, `do_copro_poweron`, `do_copro_reset`, `do_copro_warmrst`, `get_copro_local_time`, `hard_hb_copro_pm`, `hard_hb_copro_pm_notify`, `hard_hb_pcie`, `hard_hb_pcie_notify`, `pevent_pcie_notify`, `pmic_gpio`, `prepare_copro_powerdown`, `reset_copro_task`, `reset_reboot_notifier_call`, `show_copro_img_version`

### `copro_rmtfs`

- **description**：`Bytedance Remote Filesystem drvier`
- **alias**：`of:N*T*Cbytedance,rmtfs`；`of:N*T*Cbytedance,rmtfsC*`
- **of compatible**：`bytedance,rmtfs`
- **设备 / 通道名候选**：`copro_rmtfs`, `rmtfs`, `rmtfs_ioctl`, `rmtfs_literpc_bevent`, `rmtfs_probe`
- **文件路径**：`../vendor/bytedance/drivers/remotefs/remotefs.c`

### `copro_sensor`

- **description**：`Copro sensor driver`
- **alias**：`of:N*T*Cbytedance,copro-sensor`；`of:N*T*Cbytedance,copro-sensorC*`
- **of compatible**：`bytedance,copro-sensor`
- **设备 / 通道名候选**：`bd_copro_sensor`, `bytedance_copro_sensor`, `copro_ctrl`, `copro_sensor`, `copro_sensor_bevent_notify`, `copro_sensor_bevent_register`, `copro_sensor_bevent_unregister`, `copro_sensor_cleanup_params`, `copro_sensor_connect_server_retry`, `copro_sensor_probe`, `copro_sensor_reconfig`, `copro_sensor_reconfig_do_setup`, `copro_sensor_reconfig_replay`, `copro_sensor_remove`, `copro_sensor_resume`, `copro_sensor_ring_mmap`, `copro_sensor_suspend`, `copro_sensor_thread`, `copro_tracker`, `hmd_ioctl`, `hmd_mmap`, `hmd_open`, `hmd_release`, `sensor_cfg_cmd`, `sensor_close`, `sensor_close_channel`, `sensor_config`, `sensor_dec_client`, `sensor_inc_client`, `sensor_open`, `sensor_open_channel`, `sensor_ring_mmap_check`, `sensor_setup_session_unlocked`, `sensor_start_stream`, `sensor_stop_stream`, `sensor_teardown_session_unlocked`, `sensor_thread_drain_lq`, `sensor_thread_log_stats`, `sensor_thread_setup`, `sensor_thread_wait_gates`

### `copro_test`

- **description**：`LiteRPC test demo`；`Co-Processor plus APP Debug`；`copro test`；`Co-Processor plus test main`
- **import_ns**：`VFS_internal_I_am_really_a_filesystem_and_am_NOT_a_driver`
- **导出符号（3）**：`literpc_demo`, `literpc_demod_exit`, `literpc_demod_init`
- **设备 / 通道名候选**：`copro-app`, `copro_hdma_stress_test_thread`, `copro_hdma_test_thread`, `copro_test`, `create_queue`, `hdma`, `hdma_basic_test`, `hdma_parallel_test`, `hdma_performance_test`, `hdma_wr_rd_chan_test`, `ipc_callback`, `lite_queue_read`, `lite_queue_write`, `liteipc`, `litequeue`, `literpc`, `literpc_demo`, `literpc_demod_exit`, `literpc_demod_init`, `lrpc_power_svr`, `pcie`, `pcie_aspm_disable`, `pcie_aspm_enable`, `pcie_bar_read_performance`, `pcie_bar_write_performance`, `pcie_bw_stat`, `pcie_deenumerate`, `pcie_enumerate`, `pcie_eq_disable`, `pcie_eq_redo`, `pcie_lpm_stat`, `pcie_pm`, `pcie_resume`, `pcie_retrain_link`, `pcie_speed_change`, `pcie_speed_change_2_5g`, `pcie_speed_change_5g`, `pcie_speed_change_8g`, `pcie_suspend`, `pm_runtime_get`
- **文件路径**：`../vendor/bytedance/drivers/test/cases/hdma/copro_hdma_cases.c`, `../vendor/bytedance/drivers/test/cases/liteipc/liteipc_cases.c`, `../vendor/bytedance/drivers/test/cases/literpc/literpc_cases.c`, `../vendor/bytedance/drivers/test/src/copro-app-debugfs.c`, `/data/cotest_k.log`, `/data/cotest_k.perf`, `field "&arg->recv_msg" at ../vendor/bytedance/drivers/test/cases/liteipc/liteipc_cases.c:121`

### `copro_thermal`

- **description**：`Support for Coprocess Thermal`
- **of compatible**：`bytedance,copro-themal`
- **设备 / 通道名候选**：`copro-themal`, `copro_temp_get`, `copro_thermal`, `copro_thermal_literpc_bevent`, `copro_thermal_pm_bevent`, `copro_thermal_release_session`, `copro_thermal_unregister_collector`, `copro_thermal_unregister_literpc`, `copro_thermal_unregister_pm`, `lrpc_power_svr`
- **文件路径**：`../vendor/bytedance/drivers/thermal_ddk/copro_thermal.c`

### `copro_virtio`

- **description**：`Copro virtio driver`；`Copro master virtio`
- **alias**：`of:N*T*Cbytedance,copro-virtio`；`of:N*T*Cbytedance,copro-virtioC*`
- **of compatible**：`bytedance,copro-virtio`
- **设备 / 通道名候选**：`copro_vdev_release`, `copro_virtio`, `copro_virtio_debugfs_create_vring`, `copro_virtio_debugfs_init`, `copro_virtio_device_exit`, `copro_virtio_device_init`, `copro_virtio_init`, `copro_virtio_master_pcie_irq_handler`, `copro_virtio_pcie_notify`, `copro_virtio_probe`, `copro_virtio_set_online`, `get_ipc_dev_id`, `master_virtio_find_vq`, `master_virtio_get_status`, `master_virtio_notify`, `master_virtio_reset`, `master_virtio_set_status`, `master_virtio_vq_notify_handler_work`, `virtio-vring`, `virtio_pcie_notify`, `virtio_pm_notify`
- **文件路径**：`../vendor/bytedance/drivers/virtio/virtio.c`, `../vendor/bytedance/drivers/virtio/virtio_debug.c`, `../vendor/bytedance/drivers/virtio/virtio_master.c`

### `copro_vtty`

- **description**：`Bytedance Virtual Serial Port driver`
- **alias**：`of:N*T*Cbytedance,virt-tty`；`of:N*T*Cbytedance,virt-ttyC*`
- **import_ns**：`VFS_internal_I_am_really_a_filesystem_and_am_NOT_a_driver`
- **of compatible**：`bytedance,virt-tty`
- **设备 / 通道名候选**：`copro-virt-tty`, `copro_get_logbuf_worker`, `copro_vtty`, `copro_vtty_debugfs_init`, `copro_vtty_driver_register`, `copro_vtty_exit`, `copro_vtty_init`, `copro_vtty_ipcmgr_init`, `copro_vtty_liteipc_init`, `copro_vtty_liteipc_msgcb`, `copro_vtty_logbuf_init`, `copro_vtty_pcie_notify`, `copro_vtty_pm`, `copro_vtty_pm_pcie_notify`, `copro_vtty_rxwq`, `copro_vtty_shm_init`, `copro_write_log_worker`, `cpt_pcie_linkup_handle`, `vtty`, `vtty_reset_event_notify`
- **文件路径**：`../vendor/bytedance/drivers/dfx/vtty/vtty_log.c`, `/data/copro/logs/`, `field "vlfp->vname" at ../vendor/bytedance/drivers/dfx/vtty/vtty_log.c:181`

### `hmd_pm`

- **description**：`hmd_power_manager driver`
- **alias**：`of:N*T*Chmd_power_manager`；`of:N*T*Chmd_power_managerC*`；`platform:hmd_power_manager`
- **导出符号（7）**：`hmd_pm_bevent_cons_deregister`, `hmd_pm_bevent_cons_register`, `hmd_pm_get_runtime_state`, `hmd_pm_plug_in`, `hmd_pm_plug_out`, `hmd_pm_sleep_cmd_cb`, `hmd_pm_vote`
- **设备 / 通道名候选**：`copro`, `debug_unvote`, `hmd_key`, `hmd_pm`, `hmd_pm_bevent`, `hmd_pm_bevent_cons_deregister`, `hmd_pm_bevent_cons_register`, `hmd_pm_cdev`, `hmd_pm_get_runtime_state`, `hmd_pm_plug_in`, `hmd_pm_plug_out`, `hmd_pm_sleep_cmd_cb`, `hmd_pm_vote`, `hmd_pm_wakeup`, `hmd_power_manager`, `hmd_wakeup_irq`, `hmd_wakeup_test`, `lsfpga`, `station_hmd`

### `ipclite`

- **description**：`IPCLite Driver`
- **alias**：`of:N*T*Cqcom,ipclite`；`of:N*T*Cqcom,ipcliteC*`
- **softdep**：`pre: qcom_hwspinlock`
- **of compatible**：`qcom,ipclite`, `qcom,remote-pid`
- **导出符号（22）**：`get_global_partition_info`, `get_ipclite_feature`, `ipclite_atomic_init_i32`, `ipclite_atomic_init_u32`, `ipclite_global_atomic_dec`, `ipclite_global_atomic_inc`, `ipclite_global_atomic_load_i32`, `ipclite_global_atomic_load_u32`, `ipclite_global_atomic_store_i32`, `ipclite_global_atomic_store_u32`, `ipclite_global_spin_bust`, `ipclite_global_spin_lock_timeout`, `ipclite_global_spin_unlock`, `ipclite_global_test_and_clear_bit`, `ipclite_global_test_and_set_bit`, `ipclite_hw_mutex_acquire`, `ipclite_hw_mutex_release`, `ipclite_msg_send`, `ipclite_recover`, `ipclite_register_client`, `ipclite_register_test_client`, `ipclite_test_msg_send`
- **设备 / 通道名候选**：`get_ipclite_feature`, `ipclite`, `ipclite_atomic_init_i32`, `ipclite_atomic_init_u32`, `ipclite_channel_init`, `ipclite_channel_irq_init`, `ipclite_dbg_ctrl_write`, `ipclite_dbg_dump_write`, `ipclite_dbg_lvl_write`, `ipclite_debug_control`, `ipclite_debug_dump`, `ipclite_debug_level`, `ipclite_debug_mem_setup`, `ipclite_debug_setup`, `ipclite_debug_sysfs_setup`, `ipclite_device_release`, `ipclite_driver_freeze`, `ipclite_driver_restore`, `ipclite_driver_resume`, `ipclite_driver_suspend`, `ipclite_dump_debug_struct`, `ipclite_dump_inmem_logs`, `ipclite_feature_setup`, `ipclite_global_atomic_dec`, `ipclite_global_atomic_inc`, `ipclite_global_atomic_load_i32`, `ipclite_global_atomic_load_u32`, `ipclite_global_atomic_store_i32`, `ipclite_global_atomic_store_u32`, `ipclite_global_spin_bust`, `ipclite_global_spin_lock_timeout`, `ipclite_global_spin_unlock`, `ipclite_global_test_and_clear_bit`, `ipclite_global_test_and_set_bit`, `ipclite_hw_mutex_acquire`, `ipclite_hw_mutex_release`, `ipclite_init`, `ipclite_init_update`, `ipclite_init_v0`, `ipclite_inmem_log`
- **文件路径**：`../vendor/qcom/opensource/synx-kernel/msm/synx/ipclite.c`

### `ipclite_test`

- **设备 / 通道名候选**：`ipclite_test`, `ipclite_test_callback_fn`, `ipclite_test_exit`, `ipclite_test_init`, `ipclite_test_params`, `ipclite_test_params_write`, `ipclite_test_set_receivers`, `ipclite_test_set_senders`, `ipclite_test_set_test`, `ipclite_test_sysfs_node_setup`
- **文件路径**：`../vendor/qcom/opensource/synx-kernel/msm/synx/test/ipclite_test.c`

### `lsfpga`

- **description**：`low speed fpga manager`
- **alias**：`of:N*T*Clinux,ls-fpga-manager`；`of:N*T*Clinux,ls-fpga-managerC*`；`platform:ls-fpga-manager`
- **parm**：`fpga_status:FPGA Upgrade Status from UEFI`
- **of compatible**：`linux,ls-fpga-manager`, `qcom,board-id`
- **导出符号（10）**：`lsfpga_factory_test`, `lsfpga_get_state`, `lsfpga_recovery_replug_trigger`, `lsfpga_register_state_notifier`, `lsfpga_resume`, `lsfpga_set_hmd_disp_reconfig`, `lsfpga_set_reset_enable`, `lsfpga_set_spi_speed`, `lsfpga_suspend`, `lsfpga_unregister_state_notifier`
- **设备 / 通道名候选**：`fpga-managed`, `fpga_1v2`, `fpga_1v8`, `fpga_3v3`, `fpga_box_i2c_dev_phandle`, `fpga_hmd_i2c_dev_phandle`, `fpga_int_gpio`, `fpga_int_irq`, `fpga_io_1v2`, `fpga_io_3v3`, `fpga_reconfig_gpio`, `fpga_status`, `fpga_status_gpio`, `fpga_sync_gpio`, `hmd_key_gpio`, `hmd_plug_out`, `hmd_power_error`, `hmd_reconfig`, `hmd_reg_addr`, `hmd_reg_data`, `ls-fpga-manager`, `lsfpga`, `lsfpga-version`, `lsfpga_box_i2c_read`, `lsfpga_box_i2c_write`, `lsfpga_check_status`, `lsfpga_diag`, `lsfpga_emflash_i2c_program`, `lsfpga_enable_i2c_to_jtag`, `lsfpga_factory_test`, `lsfpga_get_state`, `lsfpga_main_thread`, `lsfpga_reconfig`, `lsfpga_recovery_replug_trigger`, `lsfpga_register_state_notifier`, `lsfpga_reset`, `lsfpga_reset_enable`, `lsfpga_resume`, `lsfpga_set_event`, `lsfpga_set_hmd_disp_reconfig`
- **文件路径**：`../vendor/bytedance/drivers/lsfpga/lsfpga_hw.c`, `../vendor/bytedance/drivers/lsfpga/lsfpga_state.c`, `lsfpga_box_evba_gy.bin`, `lsfpga_box_evbb_gy.bin`, `lsfpga_box_mainline.bin`, `lsfpga_box_p1_gy.bin`

### `vivid`

- **description**：`vivid device driver`
- **alias**：`of:N*T*Cbytedance,vivid`；`of:N*T*Cbytedance,vividC*`
- **import_ns**：`DMA_BUF`
- **of compatible**：`bytedance,vivid`
- **设备 / 通道名候选**：`cam_event_queue_notify_error`, `cam_liteipc_callback_handle`, `cam_sensor_deinit`, `cam_sensor_init`, `cam_sensor_subdev_close`, `cam_sensor_subdev_ioctl`, `cam_sensor_subdev_open`, `camera_liteipc_init`, `check_liteq_valid`, `cmd_sensor_snr_spec_set`, `destroy_existing_sensor_resources`, `disconnect_literpc_cmd_handle`, `litequeue_flush`, `map_vivid_type_to_ap_type`, `prepare_rpc_msg`, `rpc-thermal-name`, `vid_fpga_`, `vivid`, `vivid-thermal-hub`, `vivid_buffer_cleanup`, `vivid_debug`, `vivid_exit`, `vivid_init`, `vivid_platform_shutdown`, `vivid_probe`, `vivid_qbuf_ioctl`, `vivid_register_devices`, `vivid_remove`, `vivid_stop`, `vivid_syscore_shutdown`, `vivid_thermal`, `vivid_thermal_channel_register`, `vivid_thermal_channel_unregister`, `vivid_thermal_ioctl`, `vivid_thermal_parse_external_isp_config`, `vivid_thermal_register_external_isp_all`, `vivid_thermal_register_fpga_all`, `vivid_thermal_release`, `vivid_thermal_unregister_external_isp_all`, `vivid_thermal_unregister_fpga_all`
- **文件路径**：`../vendor/picoxr/camera/vivid/module/sensor_core.c`, `../vendor/picoxr/camera/vivid/module/sensor_dev.c`, `../vendor/picoxr/camera/vivid/protocol/pcie/protocol_core.c`, `../vendor/picoxr/camera/vivid/thermal/vivid_thermal.c`, `../vendor/picoxr/camera/vivid/vivid_main.c`

### `vivid_fw_mgr`

- **description**：`vivid fw mgr driver`；`fpga box`；`common i2c flash driver`；`common sspi flash driver`；`lontium lt7911 driver`；`vivid norflash driver`；`vivid sspi flash driver`
- **alias**：`of:N*T*Cbd,cam_subdevice`；`of:N*T*Cbd,cam_subdeviceC*`；`of:N*T*Cbd,i2c_ctrl`；`of:N*T*Cbd,i2c_ctrlC*`；`of:N*T*Cbd,fpga_fwx`；`of:N*T*Cbd,fpga_fwxC*`；`of:N*T*Cbd,lt7911`；`of:N*T*Cbd,lt7911C*`；`of:N*T*Cbd,fw_norflash`；`of:N*T*Cbd,fw_norflashC*`；`of:N*T*Cbd,fw_sspi`；`of:N*T*Cbd,fw_sspiC*`
- **softdep**：`pre: i2c-msm-geni`
- **of compatible**：`bd,cam_subdevice`, `bd,fpga_fwx`, `bd,fw_norflash`, `bd,fw_sspi`, `bd,i2c_ctrl`, `bd,logic_fpga`, `bd,lt7911`
- **导出符号（1）**：`vivid_fw_nodule_probe`
- **设备 / 通道名候选**：`cam-copro`, `cam_copro`, `copro-pm`, `copro_pm_bevent_deinit`, `copro_pm_bevent_init`, `copro_pm_bevent_register`, `copro_pm_notify`, `fpga_guard`, `fpga_reconfig`, `fw_header_crc_verify`, `fw_header_crc_verify_lontium`, `fw_header_dump`, `fw_name_update`, `fw_path`, `fw_update_lt7911`, `hub_fw_name_update`, `hub_fw_update`, `hub_fw_version`, `logic_fpga_capability_merge`, `logic_fpga_driver_probe`, `logic_fpga_driver_remove`, `logic_fpga_parse_dt`, `norflash_env_exit`, `norflash_env_setup`, `norflash_fw_name_update`, `norflash_fw_update`, `sensor_group`, `vivid_fw_mgr`, `vivid_fw_mgr_init`, `vivid_fw_nodule_probe`, `vivid_public_ioctl`
- **文件路径**：`../vendor/picoxr/camera/cam_fw_manager/src/assembly/box_fpga_device.c`, `../vendor/picoxr/camera/cam_fw_manager/src/components/common_i2c_device.c`, `../vendor/picoxr/camera/cam_fw_manager/src/components/common_spi_device.c`, `../vendor/picoxr/camera/cam_fw_manager/src/components/extend_i2c_lontium.c`, `../vendor/picoxr/camera/cam_fw_manager/src/components/extend_mspi_gowin.c`, `../vendor/picoxr/camera/cam_fw_manager/src/components/extend_sspi_gowin.c`, `../vendor/picoxr/camera/cam_fw_manager/src/load_firmware.c`, `../vendor/picoxr/camera/cam_fw_manager/src/rsa_verify.c`

## Android 用户空间里引用的设备节点

| 文件 | 设备节点 |
|---|---|
| `vendor/bin/CameraNativeTest` | `/dev/copro_ts` |
| `vendor/bin/CdpMonitor` | `/dev/vivid_gw2`, `/dev/vivid_gw3`, `/dev/vivid_gw4`, `/dev/vivid_gw5`, `/dev/vivid_i2c_3`, `/dev/vivid_thermal` |
| `vendor/bin/FpgaPowerTest` | `/dev/vivid_gw2`, `/dev/vivid_gw3`, `/dev/vivid_gw4`, `/dev/vivid_gw5`, `/dev/vivid_i2c_3` |
| `vendor/bin/bootsrv` | `/dev/copro_spi` |
| `vendor/bin/copro_nvsrv` | `/dev/copro_nv` |
| `vendor/bin/copro_remotefs` | `/dev/rmtfs` |
| `vendor/bin/ts_test` | `/dev/copro_ts` |
| `vendor/lib64/copro_mesh.so` | `/dev/mesh_transfer` |
| `vendor/lib64/literpc.so` | `/dev/literpc`, `/dev/literpc_ctrl` |
| `vendor/lib64/time_sync.so` | `/dev/copro_ts` |
| `system_ext/lib64/copro_mesh.so` | `/dev/mesh_transfer` |
| `system_ext/lib64/libpxrfwcommon.so` | `/dev/copro_ts` |
| `system_ext/lib64/libpxrhmdservice.so` | `/dev/hmd_pm_cdev`, `/dev/stationbox_hmd1` |
| `system_ext/lib64/libsensorproviderservice.so` | `/dev/copro_als`, `/dev/copro_ctrl`, `/dev/copro_sensor`, `/dev/copro_tracker` |
| `system_ext/lib64/libstationopticsservice.so` | `/dev/lsfpga_diag` |
| `system_ext/lib64/literpc.so` | `/dev/literpc`, `/dev/literpc_ctrl` |
| `system_ext/lib64/time_sync.so` | `/dev/copro_ts` |
