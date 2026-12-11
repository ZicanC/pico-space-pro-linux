# copro 协议：高通 ↔ Vivian

> 状态：**静态分析 v0**（SpaceOS 6.3.1 b19307）。只依据固件里的符号名、模块元信息、字符串和少量反汇编，还没有在真机上验证。
> 证据清单：[analysis/reports/6.3.1-b19307/copro.md](../../analysis/reports/6.3.1-b19307/copro.md)，脚本 `analysis/scripts/80_copro.py`。

copro = co-processor。高通 canoe（运行 Android，下称 **AP**）通过 PCIe 管理字节跳动 Vivian 协处理器（运行 Linux，下称 **Vivian**）。所有摄像头、追踪、透视和头显显示数据都经过这套协议。

## 结论先行

1. **中间层是 Linux 主线框架**：PCIe 共享内存上跑标准 **virtio** + **rpmsg**，LiteRPC 是 rpmsg 的一个客户端，用户态接口沿用 `rpmsg_char` 的 ioctl 编号（魔数 `0xb5`）。
2. **私有部分集中在两头**：最底层的 PCIe 链路、门铃和共享内存（`copro_pcie`、`copro_liteipc`、`copro_virtio`），以及最上层的服务名和消息格式。
3. **大数据走 LiteQueue**：IMU、位姿、手势、眼动、点云这类高频数据不走 RPC，而是走共享内存环形队列（LiteQueue）。RPC 只用来协商队列名和控制。
4. **Vivian 的系统镜像由 AP 每次开机加载**：`bootsrv` 从 AP 的分区读出 Vivian 的启动链，通过 PCIe（默认）或 SPI 送过去。

对基础层（Holo Core）来说，这意味着高通侧 Linux 要做的是：**重新实现最底下三个模块，复用主线的 virtio / rpmsg，再在上面实现 LiteRPC 和 LiteQueue 的协议**。上层服务（追踪、透视）可以继续由原厂 Vivian 固件提供。

## 分层

```
 AP（高通，Android）                                         Vivian（Linux 5.10）
 ─────────────────────────────────────────────────────────────────────────────────
 Android 服务                                               Vivian 服务
 libpxrproxyservice / libsensorproviderservice …           TrackingService / VstService …
        │ LiteRpcSDK / LiteQueueSDK（libpxrfwcommon）               │ liblite_rpc / liblq
 ───────┼──────────────────────────────────────────────────────────┼───────────────
 /dev/literpc  /dev/copro_sensor  /dev/copro_tracker …     （Vivian 内核对应驱动）
        │                                                          │
 L4  服务驱动   copro_sensor  copro_als  copro_thermal  copro_diag  copro_rmtfs
               copro_nv  copro_mesh  copro_vtty  copro_ramdump  vivid（相机）
 L3  LiteRPC   copro_literpc ── rpmsg 客户端 + 字符设备 + 名字服务
     LiteQueue copro_litequeue ── 共享内存环形队列（lq_open/read/write）
 L2  主线      virtio_rpmsg_bus（内核自带）
     virtio    copro_virtio ── 在 PCIe 共享内存上注册 virtio 设备和 vring
 L1  IPC       copro_liteipc ── 门铃 / 消息通道（request_ipc_channel、lite_ipc_send）
     DMA       copro_hdma ── 大块数据搬运（启动镜像、mesh、NV、ramdump）
 L0  链路      copro_pcie ── PCIe 设备、BAR / iATU、MSI、共享缓冲区、dma-buf
     电源      copro_pm ── runtime PM；依赖 hmd_pm（头显电源投票）
 ─────────────────────────────────────────────────────────────────────────────────
 物理          PCIe（Vivian 为 endpoint；PCI ID 1e93:100b，另有 15b3:101f）
```

### 依赖关系（按实际导入的符号）

- `copro_pcie` ← 几乎所有模块
- `copro_liteipc` ← `copro_litequeue`、`copro_virtio`、`copro_vtty`、`copro_reset`、`copro_ramdump`、`vivid`
- `copro_literpc` ← `copro_sensor`、`copro_als`、`copro_thermal`、`copro_diag`、`copro_rmtfs`、`vivid`
- `copro_litequeue` ← `copro_sensor`、`copro_als`、`vivid`（经 `copro_common`）
- `copro_hdma` ← `copro_boot`、`copro_mesh`、`copro_nv`、`copro_rmtfs`、`copro_ramdump`
- `copro_pm` → `hmd_pm`：Vivian 的电源状态跟着头显插拔走

### 使用的主线内核接口

| 模块 | 主线接口 |
|---|---|
| `copro_virtio` | `register_virtio_device`、`vring_new_virtqueue`、`vring_interrupt`、`virtqueue_set_dma_premapped` |
| `copro_literpc` | `rpmsg_create_ept`、`rpmsg_destroy_ept`、`rpmsg_sendto`、`rpmsg_trysendto`、`rpmsg_poll`、`cdev_*` |
| `copro_liteipc`、`copro_litequeue` | `misc_register` |
| `copro_pcie` | PCI 子系统、IOMMU、`DMA_BUF` 命名空间 |

## 用户态接口

| 设备节点 | 驱动 | 使用者（AP 侧） |
|---|---|---|
| `/dev/literpc`、`/dev/literpc_ctrl` | `copro_literpc` | `literpc.so`（所有 RPC 用户） |
| `/dev/copro_sensor`、`/dev/copro_tracker`、`/dev/copro_ctrl` | `copro_sensor` | `libsensorproviderservice.so` |
| `/dev/copro_als` | `copro_als` | `libsensorproviderservice.so` |
| `/dev/copro_ts` | 时间同步 | `time_sync.so`、`libpxrfwcommon.so` |
| `/dev/copro_nv` | `copro_nv` | `copro_nvsrv` |
| `/dev/rmtfs` | `copro_rmtfs` | `copro_remotefs` |
| `/dev/mesh_transfer` | `copro_mesh` | `copro_mesh.so` |
| `/dev/cboot`、`/dev/copro_spi` | `copro_boot` 等 | `bootsrv` |
| `/dev/vivid_*` | `vivid` | `CdpMonitor` 等相机工具 |
| `/dev/hmd_pm_cdev`、`/dev/stationbox_hmd1` | `hmd_pm` | `libpxrhmdservice.so` |
| `/dev/lsfpga_diag` | `lsfpga` | `libstationopticsservice.so` |

### LiteRPC ioctl

从 `literpc.so` 和 `copro_literpc.ko` 反汇编得到：

| 命令 | 值 | 解码 | 对照上游 rpmsg_char |
|---|---|---|---|
| 创建端点 | `0x4088b501` | `_IOW(0xb5, 1, 136 字节)` | `RPMSG_CREATE_EPT_IOCTL = _IOW(0xb5, 1, struct rpmsg_endpoint_info)`，上游结构 40 字节 |
| 销毁端点 | `0xb502` | `_IO(0xb5, 2)` | `RPMSG_DESTROY_EPT_IOCTL = _IO(0xb5, 2)` |

创建端点后，数据通过端点设备的 `read` / `write` 收发（`literpc_eptdev_read_iter` / `write_iter`），模式与上游 `rpmsg_char` 相同。136 字节结构的具体字段待分析。

### 用户态 API

| 侧 | 库 | 函数 |
|---|---|---|
| AP | `literpc.so` | `literpc_create_server`、`literpc_connect_server`、`literpc_send`、`literpc_send_async`、`literpc_send_timeout`、`literpc_disconnect_server`、`literpc_destroy_server`、`literpc_wait_for_domain_ready` |
| AP | `libpxrfwcommon.so` | C++ 封装 `PXR::common::LiteRpcSDK`（参数含 `literpc_domain_id`、服务名、`literpc_session_config`、`literpc_invoke_params`）和 `LiteQueueSDK`（`open`、`getInfo` → `lq_info`） |
| Vivian | `liblite_rpc.so` | `lite_rpc_create_named_server`、`lite_rpc_connect_named_server`、`lite_rpc_invoke`、`lite_rpc_invoke_async`、`lite_rpc_invoke_timeout` … |
| Vivian | `liblq.so`、`liblq_channel.so` | `lq_create`、`lq_create_remote`、`lq_channel_create`、`lq_channel_send_data` … |

## 服务目录

LiteRPC 用字符串名字寻址，Vivian 上有名字服务 `lite_rpc_ns`（开机脚本 `S21literpcns` 启动）。

### Vivian 提供、AP 连接

| 服务名 | Vivian 服务端 | AP 客户端 | 用途 |
|---|---|---|---|
| `sensor_vivian_svr` | `ap_sensor_service` | `copro_sensor.ko`、`copro_als.ko` | 传感器流：协商 LiteQueue 名，开始 / 停止 IMU 流 |
| `brpc_tracking_svr` | `TrackingService` 等 | `libpxrproxyservice.so` | SLAM、手柄、手势：创建数据通道，返回队列名 |
| `brpc_eye_tracking_svr` | `EyeTrackingService` | `libpxrproxyservice.so` | 眼动追踪 |
| `lrpc_power_svr` | `PowerManagerService` | `copro_thermal.ko`、`CdpMonitor`、`copro_test.ko` | 电源与温控 |
| `diag_vivian_svr` | `vivian_diag_server` | `copro_diag.ko`、`copro_sec` | 诊断、安全 |
| `vivian_timer_sync_svr` | `timer_sync_server` | （时间同步，经 `/dev/copro_ts`） | AP 与 Vivian 时钟对齐 |
| `station_vivian_mgr_svr` | `station_server` | 待查 | 盒子（station）管理 |

### AP 提供、Vivian 连接

| 服务名 | AP 服务端 | Vivian 客户端 | 用途 |
|---|---|---|---|
| `remote_fs` | `copro_remotefs` | `remote_fs_mount`（FUSE） | Vivian 的持久存储实际放在 AP 的 `/data/vendor/remotefs_srv_root` |
| `nv_service` | `copro_nvsrv` | `nv_client` | NV 参数存储 |
| `diag_ap_svr` | `copro_diag.ko` | `vivian_diag_server` | 诊断 |
| `copro_exception_server` | `libpxrhmdservice.so` | `TrackingService`、`EyeTrackingService` | Vivian 侧异常上报 |
| `XrDisplay` / `XrDisplayConfig` | `libxrdisplayconfig.so` | 待查（可能是 `VstService`） | 显示配置 |
| `station_ap_mgr_svr` | 待查 | `station_server` | 盒子管理 |

### 共享的状态模型

两侧共用一组枚举（出现在 `libcds.so`、`CdpMonitor` 等处）：

- 对象：`CPOBJ_CHIP`、`CPOBJ_POWER`、`CPOBJ_CAMERA`、`CPOBJ_CDP`、`CPOBJ_DISPLAY`、`CPOBJ_TRACKING`、`CPOBJ_EYETRACKING`、`CPOBJ_SENSOR`、`CPOBJ_NPU`、`CPOBJ_DIAG`
- 状态：`CPSTATUS_READY`、`CPSTATUS_RUNNING`、`CPSTATUS_ERROR`、`CPSTATUS_SHUTDOWN`
- 透视：`VST_READY`、`VST_NOTREADY`、`VST_ABNORMAL`、`VST_CAMERA_ABNORMAL`、`VST_MIPI_ABNORMAL`、`VST_ALGO_ABNORMAL`、`VST_START_CP_SUCCESS` …

AP 侧对应的 HAL 是 `vendor.pico.hardware.cds`（CDS，推测为 Co-processor Device Status）。

## 数据通路

### 1. 启动 Vivian

1. AP `early-init` 启动 `bootsrv auto`。
2. `bootsrv` 通过 I2C（`/dev/copmic_iic0`、`/dev/copmic_iic1`）检查 Vivian 的 3 颗 PMIC 供电状态。
3. 从 A/B 分区读取 `spl`、`sbl`、`uboot`、`kernel`、`scp_fw`、`c_ddr`，并读取分区尾部的版本信息。
4. 默认 **PCIe 启动**：经 `/dev/cboot`（`copro_boot`）用 HDMA 把镜像写进 Vivian；也支持 **SPI 启动**（`/dev/copro_spi`，frame / gpio 两种模式）。
5. `copro_boot` 还会追加 Vivian 的内核命令行、下发屏幕配置（`copro_screen_config`）和环境参数；用到高通 IMEM（`qcom,msm-imem`）。
6. Vivian 起来后，`copro_reset` 维护心跳；异常时由 `copro_ramdump` 收集转储，`copro_reset` 负责重启。

### 2. IMU 和传感器

1. `copro_sensor` 连接 `sensor_vivian_svr`，用 RPC 要到一个 LiteQueue 名字和元素大小、数量（`e_sz`、`e_cnt`）。
2. `lq_open` 打开该队列，内核线程不断读取，放进可 `mmap` 的环形缓冲区。
3. 用户态通过 `/dev/copro_sensor`、`/dev/copro_tracker` 映射读取。`libsensorproviderservice.so` 区分头显 IMU、盒子 IMU、手柄 IMU、tracker IMU 和 ALS。

### 3. 位姿、手势、眼动

1. `libpxrproxyservice.so` 里的 `SlamCoproProxyService`、`ControllerCoproProxyService`、`HandCoproProxyService`、`EyeTrackingCoproProxyService` 连接 `brpc_tracking_svr` / `brpc_eye_tracking_svr`。
2. 发送 `createDataChannel`，Vivian 返回队列名（日志格式 `rsp.command = %d, queuename %s`）。
3. 打开 LiteQueue：`SlamDataQueue`、`SlamPointCloudQueue`、`HandDataQueue`、`EyeDataQueue`，持续接收结果。

### 4. 相机与透视

`vivid.ko`（PICO 相机团队）通过 LiteIPC、LiteQueue 和 LiteRPC 与 Vivian 交互，用 `copro_buffer_map_dmabuf` 把帧缓冲以 dma-buf 共享，对上提供相机设备（`camera.vivid.so`、`camvivid.provider`）。细节待分析。

### 5. 其他

- **远程文件系统**：Vivian 的 `daemon` 开机时等待 `remote_fs_mount` 挂好；数据存在 AP 侧。
- **NV**：Vivian 的参数存在 AP 侧，经 `nv_service` 读写。
- **时间同步**：`/dev/copro_ts` + `vivian_timer_sync_svr`，追踪数据的时间戳依赖它。
- **控制台**：`copro_vtty` 提供 Vivian 的虚拟串口。

## 对基础层的意义

| 层 | 在主线 Linux 上怎么做 |
|---|---|
| L0 `copro_pcie`、`copro_pm` | 需要重新实现（或通过 GPL 拿到源码后移植）：Vivian PCIe endpoint 的 BAR、iATU、MSI、共享内存布局 |
| L1 `copro_liteipc`、`copro_hdma` | 同上：门铃 / 通道协议、DMA |
| L2 `copro_virtio` | 自己写一个 virtio transport（结构上类似 remoteproc 的 virtio 实现） |
| L2 virtio_rpmsg_bus | **直接复用主线** |
| L3 LiteRPC | rpmsg 客户端 + 名字服务；用户态可参考上游 `rpmsg_char` |
| L3 LiteQueue | 重新实现共享内存队列 |
| L4 服务 | 按需实现：先做启动、传感器、追踪通道；位姿接入 Monado |
| 启动 | 用户态加载器替代 `bootsrv`：读分区、PCIe 写入、下发 cmdline |

**GPL**：上面所有 `copro_*` 模块都声明了 GPL 许可证，源码可以依法请求，这会省掉大部分 L0–L3 的逆向工作（见 [docs/official/requests.md](../official/requests.md)）。

## 待分析

- [ ] LiteRPC 136 字节端点结构的字段
- [ ] LiteRPC 消息头格式（`fill_rpc_blob_head`、`literpc_invoke_params`）
- [ ] `literpc_domain_id` 的取值（`A55`、`SH` 等）
- [ ] LiteQueue 的共享内存布局和 `lq_info` 结构
- [ ] `SlamDataQueue` 的元素格式（位姿结构）
- [ ] `copro_liteipc` 的通道表和门铃机制
- [ ] `copro_virtio` 的 vring 布局（在 PCIe BAR 的哪里）
- [ ] PCIe BAR 布局和 iATU 窗口
- [ ] `copro_boot` 的 ioctl 和镜像传输格式
- [ ] `vivid` 相机帧通路
