# 显示通路还原笔记（仅本地，不发布）

来源：SpaceOS 6.3.1 b19307，纯静态分析。
- AP：`vendor_dlkm/lib/modules/msm_drm.ko`（高通显示驱动 + 字节自研 `bd_display/` 子目录，带符号）、`lsfpga.ko`、`hmd_pm.ko`、`copro_mesh.ko`，
  `vendor/lib64/libbddisplay.so`、`libxrdisplayconfig.so`、`copro_mesh.so`，`product/priv-app/XRRuntime/XRRuntime.apk` 里的 `libpxrcompositor.so` 等，
  swan dtbo（以 `dtbo_074.dts` = swan-pvt 为准），`vendor/build.prop`。
- Vivian：`/usr/bin/VstService`（**未剥离，带完整 C++ 符号**）、`/usr/bin/*_dsi.json`、`*_l.json`/`*_r.json`（DPU 配置）、`/etc/config/VstService.cfg`、`lib/libvivianvst.so`、`usr/lib/libdsi.so`、`vivian_swan.dts`。
- 反汇编和辅助脚本在 `disp/`：`msm_drm.s`（全量）、`bd_disp_all.s`（bd_disp 段，已内联字符串）、`kstr.py`（.ko 重定位字符串内联）。
  从 XRRuntime.apk 解出的 so 放在 `disp/apk/`（仅本地）。

标记：**[确认]** = 直接从代码/配置读到；**[推测]** = 由多处证据推出，未逐条验证。

---

## 0. 结论先行

**AP 不经 PCIe 传画面。画面走一条真正的 MIPI DSI 链路：高通 DPU（SDE）→ 双路 DSI（DSC 压缩）→ Vivian `dsirx` → Vivian 两个 DPU（每眼一个）→ Vivian `dsitx` → SL SerDes（经光纤线缆）→ 头显里两块 BOE 屏。**
PCIe（LiteRPC / LiteQueue / HDMA）只走控制面和"辅助数据"：显示开关命令、背光、屏温、SerDes 寄存器读写、畸变/重投影网格（BMW mesh）、相机通路网格、校准参数。

对 Linux 来说，高通这一侧就是"一个 DSI 视频模式面板（带 DSC，双 DSI）"，`video=vfb:640x400` 只是 recovery/早期的虚拟 framebuffer，与真实通路无关 [推测]。
真正困难的是：
1. 正常（DPU）模式下 AP 必须输出**注视点压缩（DFS）后的 4160×2176 双眼画面**，由 Vivian 展开成 3552×3840；
2. 必须先让 Vivian 的 `VstService` 起来，并由 AP 内核经 LiteRPC 发 "display start"；
3. 头显屏的上电、SerDes、面板 MCU、低速 FPGA 都在私有驱动里。

---

## 1. 端到端示意图

```
 AP（高通 canoe, Android）                                     Vivian 协处理器（Linux 5.10）                       头显 swan
 ───────────────────────────────────────                      ─────────────────────────────────────              ─────────────
 应用(OpenXR) ─► XRRuntime: libpxrcompositor.so
                  · GL 合成, 每眼 2080 宽, 双眼并排 4160×2176
                  · DFS 注视点子采样 (GL_QCOM_texture_foveated_subsampled_layout)
                  · 预乘 alpha 走 alphaLut (ALPHA_MAPPING_FOR_VIVIAN)
                  │ SurfaceFlinger / HWC (SDM, rgba_split)
                  ▼
 msm_drm.ko (SDE) "Swan 3552x3840 DSC" 视频模式面板
   timing@1 = 4160×2176 @90Hz  ← DPU 模式（正常）            MIPI DSI ×2 (DSI0+DSI1)        dsirx (2 port, DSC 解压)
   timing@0 = 3552×3840 @72Hz  ← bypass 模式            ═════════════════════════════►     每 port = 一只眼 2080×2176
   DSC 8bpp/8bpc, 4LM/4DSC/2INTF                                                              │
                                                                                              ▼
                                                                         DPU0 (左眼, /dev/vivian_dpu0) / DPU1 (右眼, /dev/vivian_dpu1)
                                                                           gp: metadecoder → dfs(2080×2176→3552×3840) → [bmw 网格变形] → split → lut1d/mat3x4
                                                                           cp: 相机 YUV420 2720×3056 → bmw(网格) → yuv2rgb → lut   (透视 VST)
                                                                           blend(gp over cp, alpha) → pbp: cac / ouc(均匀性) / pac / gamma / 3dlut
                                                                                              │ 3552×3840 / 眼, 10bpc
                                                                                              ▼
                                                                         dsitx (DSC v1.2, 10bpc, 8bpp, 每链路 1776×3840 [推测 4 条链路])
                                                                                              │
                                                                                              ▼                          光纤线缆
                                                                         SL SerDes ×4 port ═══════════════════════════════════════► 解串 → BOE 3552×3840 ×2
                                                                                                                                 (面板 MCU, 低速 FPGA)
 控制面（全部经 PCIe）：
   msm_drm.ko bd_disp_copro ──LiteRPC "vivian_vst"(域 A55)──► VstService：0x5003 开显示 / 0x5002 关 / 0x5014 背光 / 0x501a 屏温 / 0x501c/d SL 寄存器
   VstService ──LiteRPC "XrDisplay"(AP 侧)──► libxrdisplayconfig.so：VST_READY / MIPI_ABNORMAL / DPU 状态 …
   libpxrcompositor ──copro_mesh.so → /dev/mesh_transfer → copro_hdma_send──► Vivian 内存（BMW 网格，DMA）
   libpxrcompositor ──LiteRPC vst svr + LiteQueue──► VstService（CpMeshQueue、网格 buffer id 队列）
   bootsrv（启动协议 cmd 3 "屏幕配置"）──/dev/bd_display0 ioctl──► msm_drm：copro_boot_display_on → 允许点屏
   lsfpga.ko（GoWin 低速 FPGA，盒端 i2c 0x64 / 头显端 0x65）──extcon "ls_fpga_manager"──► msm_drm HMD 插拔检测
```

---

## 2. AP 侧

### 2.1 设备树：swan 面板节点 [确认]

`dtbo_074.dts`（swan-pvt），`fragment@227` → `&mdss_mdp`：

`qcom,mdss_dsi_swan_3552x3840_dsc_video`，名字 "Swan 3552x3840 DSC Single Port video mode panel with D-phy"
- 视频模式，`non_burst_sync_event`，4 lane，bpp 24，`qcom,dsi-ctrl-num = <0 1>`、`dsi-phy-num = <0 1>`（双 DSI）
- 刷新率 72–90（`min-refresh-rate 0x48`、`max 0x5a`），`dfps_immediate_porch_mode_vfp`
- `bl-pmic-control-type = "bl_ctrl_bd_disp"`（背光不走 PMIC，走字节代码 → Vivian）
- 两个时序：

| | timing@0（bypass） | timing@1（DPU，正常） |
|---|---|---|
| 分辨率 | 3552×3840 | **4160×2176** |
| 帧率 | 72 | **90** |
| DSC slice | 888×24 | 1040×4 |
| h fp/bp/pw | 16/12/4 | 301/12/4 |
| v fp/bp/pw | 30/18/1 | 28/4/1 |
| 拓扑 | 4 LM / 4 DSC / 2 INTF | 同左 |
| DSC | 8 bpp，8 bpc，block prediction，4 slice/pkt | 同左 |

字节自有属性（由 `bd_display` 解析）：
```
hmd_detect = <&extcon_box>;                 // lsfpga 的 extcon
bd,panel-copro-enabled; bd,panel-liteipc-enabled;
bd,panel-copro-dpu-display-weight/height = 0x1040 / 0x880   (4160×2176)
bd,panel-copro-bypass-display-width/height = 0xde0 / 0xf00  (3552×3840)
bd,panel-copro-send-panel-temp-int-time-ms = 5000
bd,panel-sl-serdes-enabled; bd,panel-sl-serdes-link-status-gpio-0..3 = tlmm 47/75/88/77  (中断 sl-port0..3-irq)
bd,panel-ext-bridge-mode; bd,panel-no-power-supply;
bd,panel-mcu-ctrl-enabled; bd,panel-mcu-ls-protocol;
bd,panel-thermal-enabled; bd,panel-thermal-if-type = "mcu_ctrl"; bd,panel-dev-mntr-enabled;
```
即：AP 认为自己接的是一个"外部桥"（Vivian），**不给面板供电**，面板电源/背光/温度经 MCU 和 Vivian 处理。

`qcom,dsi-display-primary`：`qcom,dsi-default-panel = <&dsi_swan_3552x3840_dsc_video>`，TE gpio 86，pinctrl 带 `sl_state_active`（4 个 SL 链路状态脚设为输入）。
`dsi-display-secondary` 为 disabled。`connectors` 里还有 `sde_dp`（DP 输出，给外接/投屏，与头显无关）和两个 writeback。

`vendor/build.prop` [确认]：
```
vendor.display.copro.resolution=8320,2176
vendor.display.bypass.resolution=7104,3840
vendor.display.rgba.split.resolution=4160,2176
vendor.display.rgba_split_support=1
vendor.display.mode_check_support=1
ro.pvr.display.dfps.support=1
ro.minui.vr_display_*  (recovery 的 minui 在 VR 画面里画 1000×1000 窗口)
```
copro/bypass 两个值正好是面板宽度的 2 倍，配合 `rgba_split` 和 SDM 的 `SetRGBASplit` / `GetVstResolutionInfo`（`libsdmclient.so`）——推测 HWC 的帧缓冲是 RGBA 的"双倍宽"逻辑尺寸，再由 SDM 拆成 RGB 送 DSI，alpha 用某种方式随帧传给 Vivian 的 `gp split` 块。**alpha 的具体传法没查清**（见 §6）。

### 2.2 `msm_drm.ko` 里的 `bd_display`（源文件 `display-drivers/msm/bd_display/*.c`）[确认]

字符设备 `/dev/bd_display0`，sysfs `/sys/class/bytedance_feature/bd_display0/{info/mode_info,info/refresh_rate,info/vsync,…}`（合成器读这几个文件取 vsync 和当前模式）。
功能块（`bd_disp_feature_init` 按 DT 属性开启）：copro、liteipc、mcu_ctrl、sl_serdes、gowin_fpga、hmd_detect、thermal、info、mntr。

ioctl（名字来自字符串表）：`CDS_STATE_SET`、`CHECK_POWER_STATE`、`COPRO_BOOT_DISPLAY_ON`、`DUMP_VSYNC_HIST`、`FPGA_FW_UPG`、`FPGA_GET_INFO`、`FPS_SWITCH_REQ`、`GET_BYPASS_STATE`、`GET_VFP_INFO`、`REGISTER_EVENT`/`DEREGISTER_EVENT`；`read`/`poll` 用来给用户态推事件（SL、MCU、FPGA、copro 事件，见 `libxrdisplayconfig.so` 的 `BDHWDevice::*EventProcess`）。

#### bypass / DPU 模式判定 [确认]
`bd_disp_copro_set_mode @0x1dad6c`：当前 mode 宽高 == bypass 尺寸 → `bypass=1`；== DPU 尺寸 → `bypass=0`。
即 **timing@0 = bypass，timing@1 = DPU 模式**。日志 "current mode is (%dx%d, %d), bypass: %d"。

#### 发给 Vivian 的 LiteRPC 命令 [确认]
`bd_disp_copro_vst_comm_thread_fn @0x1dbbd8`（内核线程）：
- `literpc_connect_server(4 /*A55*/, "vivian_vst", -1, NULL)`（内核态 LiteRPC 客户端，`copro_literpc.ko` 导出）。
- `rpc_disp_msg_send @0x1db0cc` → `literpc_send_timeout(handle, params, 3500 ms)`，请求和回复共用同一缓冲区。

消息格式（小端）：
```c
struct vst_disp_msg {          /* 24 字节；SL 寄存器读写为 0x98=152 字节 */
    u32 magic;     /* 0x00 = 0x1234abcd */
    u32 len;       /* 0x04 = 0（普通命令）/ 0x21（SL 寄存器命令）[推测为附加负载长度] */
    u32 ver;       /* 0x08 = 0x00200009 [含义未知，固定值] */
    u32 cmd;       /* 0x0c */
    u32 arg0;      /* 0x10 */
    u32 arg1;      /* 0x14 */
};
```
| cmd | 发送方函数 | 参数 |
|---|---|---|
| 0x5003 显示开 | vst_comm_thread | DPU 模式：`arg0 = 1 \| (panel_vendor << 16)`（vendor 从面板 MCU 读，≥2 视为非法放弃）；bypass：`arg0 = 3`，若开机 splash 仍在（ctrl+0x190）则 `0x103`；`arg1 = 90`（fps，代码里写死） |
| 0x5002 显示关 | vst_comm_thread | `arg0 = 0`，splash 状态下 `0x100` |
| 0x5014 背光 | vst_comm_thread | `arg0 = bl_lvl`，`arg1 = max_bl_lvl` |
| 0x501a 屏温 | vst_comm_thread（每 5000 ms） | `arg0 = 左屏温度`，`arg1 = 右屏温度` |
| 0x501c 读 SL 寄存器 | `bd_disp_copro_read_sl_reg @0x1db25c` | +0x10 chip_id(<2)，+0x14 reg_addr，+0x18 u8 len(1..8)，回复里带数据 |
| 0x501d 写 SL 寄存器 | `bd_disp_copro_write_sl_reg @0x1dae50` | 同上，+0x19 起为大端数据 |

开显示流程 `bd_disp_copro_display_on @0x1da790`：
1. 若设置了"等待启动配置"，先等 `boot_config_done`（completion，最多 1250 jiffies）——由 `bd_disp_copro_boot_display_on`（ioctl `COPRO_BOOT_DISPLAY_ON`）`complete_all`。
2. 递增 seq，唤醒 vst_comm 线程发 0x5003；同时启动屏温定时发送。
3. 等线程完成（875 jiffies），超时则检查 VST 服务状态并上报 `PWR v=1 stage=copro_wait`。
4. `bd_gowin_fpga_set_reconfig(1)`（经 `lsfpga_set_hmd_disp_reconfig` 拉 `disp_reconfig_gpio` = tlmm 91）。

还有：`bd_disp_liteipc_*`（经 liteipc 向 A55 / 相机 MCU 发 FPS 切换起止通知，`IPC_MSG_ID_DISP_A55`/`IPC_MSG_ID_DISP_CAMERA`），
`bd_disp_mcu_ctrl_*`（面板 MCU：上电、刷新率、背光、温度、序列号、SL 寄存器，经"LS 协议"走低速 FPGA 链路 [推测]），
`bd_disp_sl_serdes_*`（4 个链路状态 GPIO 的中断，掉线即上报"SL link disconnect"），
`ap_ts_to_copro_ts` / `copro_time_sync_notifier`（AP↔Vivian 时间换算，用于 VRR/FPS 切换对齐）。

### 2.3 `libbddisplay.so` [确认]
只是两个 ioctl 包装，打开 `/dev/bd_display0`：
- `bddisplay_check_power_state(a, b)` → `ioctl(0x40084406, {u32 a, u32 b})`（`_IOW('D', 6, 8)`）
- `bddisplay_copro_boot_display_on()` → `ioctl(0x4407)`（`_IO('D', 7)`）

bootsrv 收到 Vivian 启动协议 **cmd 3（屏幕配置）** 时调用它们（见 `boot-notes.md`）：也就是 Vivian 的 SBL/U-Boot 早期点屏（开机 logo，`sbl_cont_splash`）时，AP 先确认电源再放行显示。

### 2.4 `libxrdisplayconfig.so`（AIDL `vendor.pico.hardware.display.config.IXrDisplayConfig`）[确认]
- `xrdisp::BDHWDevice`：打开 `/dev/bd_display0`，线程 `BDDevEventThread` 读事件（SL / MCU ESD / FPGA / copro），`getVFrontPorch`、`dumpVsyncHist`、`IsDisplayBypassMode`。
- `xrdisp::CoproDisplay`：`literpc_create_server("XrDisplay")`，接收 VstService 的状态上报（`VST_READY`、`VST_ABNORMAL`、`VST_MIPI_ABNORMAL`、`VST_CAMERA_ABNORMAL`、`VST_ALGO_*`、`VST_START_CP_SUCCESS/FAIL`、DPU 状态）。
- AIDL 接口：`requestFpsChange/End`、`configDynamicVPorch`、`getLineTimeNs`、`getCoproDisplayState`、`setBridgeBufferId/updateBridgeBuffer/getBridgeSharedMemoryFd`（帧 id 与共享内存桥）、`setXrDisplayLayerType`、`NotifyDisplayDead/Recovery` 等。
- 它本身**不传画面**，是显示状态/帧率/恢复的管家，给合成器和 SurfaceFlinger 用。

### 2.5 合成器 `libpxrcompositor.so`（XRRuntime.apk）[确认 / 部分推测]
- 着色器里 `gl_FragCoord.xy + vec2(-float(eye) * 2080.0 + dfs_offset[0], …)` → 双眼并排，每眼 2080 像素宽 [确认]。
- DFS：`GL_QCOM_texture_foveated_subsampled_layout`、`DFSOption`、`EncodeDFS`、`MSP_GEN_DFS_MESH`、`F_USE_LDC_DFS` → GPU 直接按注视点子采样布局输出，Vivian `gp_pip.dfs` 再按 5×5 分区展开 [推测其参数需一致]。
- 元数据：`DBG_AADT_FRAME_CONFIG … metadata_present … metaVer …`、`uniform MetaData`；Vivian 侧 `GpMdDec`（metadecoder）、日志 "DPU%d mesh index %d, metadata is invalid! magic: … prd ts"。→ **每帧随画面嵌入一段元数据**（含预测显示时间、网格索引），Vivian 用它选择对应的 BMW 网格并做时间校验 [推测：元数据嵌在像素里]。
- 网格：`TinyBMWMesh`、`BMWMeshTx*`、`BMW_DMA_SEND`、`pampasSendBMWMesh`，加载 `copro_mesh.so`（`copro_mesh_send` → `/dev/mesh_transfer` ioctl `0x6c0f` → `copro_hdma_send`），以及 LiteQueue `lq_queueMeshBufferId/lq_dequeueMeshBufferId` → **每帧生成左右眼重投影/畸变网格，HDMA 写进 Vivian 内存，再用 LiteQueue 告诉 Vivian buffer id**。
- 读 `/sys/class/bytedance_feature/bd_display0/info/{mode_info,refresh_rate,vsync}`、`/sys/class/drm/card0-sde-crtc-0/vsync_event`、`/dev/copro_ts`（Vivian 时间）。
- `lrpc_vst_svr_connect`、`InitVSTLiteRPC`：直接连 VstService 做 VST（透视）控制。

### 2.6 `copro_mesh.ko` [确认]
misc 设备 `/dev/mesh_transfer`（compatible `bytedance,copro-mesh_transfer`），唯一 ioctl `0x6c0f`，参数 32 字节：
```c
struct mesh_transfer_req { u32 a; u32 b; u64 user_buf; u64 len; u64 copro_addr; };
```
→ `copro_hdma_send({a, b, user_buf, len?, copro_addr}, dir = AP→Vivian)`。即用户态把整块网格经 PCIe HDMA 直接写到 Vivian 物理地址（地址由 `rpcVstGetCpMeshAddr` 0x5001 之类查询得到 [推测]）。

### 2.7 `lsfpga.ko`（`vendor/bytedance/drivers/lsfpga/`）[确认]
- DT `ls_fpga_manager`（`extcon_box`）：两颗 GoWin 低速 FPGA，**盒端** i2c `0x64`、**头显端** i2c `0x65`（都挂在 `qupv3_se23_i2c`）。
  GPIO：`disp_reconfig_gpio` tlmm 91、`fpga_status` 32、`fpga_sync` 57、`fpga_int` 55、`fpga_reconfig` PMH0110-I GPIO12、`hmd_key` PMH0110-I GPIO13，VCCIO 1.2/2.5 V 切换 tlmm 92/93。
- 作用：盒端↔头显端的低速通道（I2C/SPI 隧道，"box/hmd i2c channel"、"spi speed"、sync/CRC 计数、power loss），HMD 插拔状态机
  （`INITIAL/WORKING/PLUG_OUT/SUSPEND/RECOVERY/FIRMWARE_UPGRADE/HMD_POWER_ERROR/FACTORY_TEST`），extcon 通知 HMD 插入（msm_drm 的 `hmd_detect` 用它）。
- 固件 `vendor/firmware/lsfpga_box_mainline.bin`，按 board-id 选择；经 I2C 转 JTAG 烧写。
- 导出 `lsfpga_set_hmd_disp_reconfig`、`lsfpga_set_reset_enable`（msm_drm 调用）。
- 旁边 `fiber_cable_manager`：**线缆是光纤**（`id-gpio` tlmm 152、`hot-plug-det` tlmm 133、`hmd_power_err` tlmm 151、HMD 供电限流 4 A / 0.2 A pinctrl）。

### 2.8 `hmd_pm.ko` [确认]
HMD 电源投票（`hmd_pm_vote(client, vote)`，msm_drm / lsfpga 都调用）、插拔、runtime suspend/resume、唤醒中断（`hmd_wake_irq`），字符设备 + bevent 给用户态。属于"头显上电"的一部分。

---

## 3. Vivian 侧

### 3.1 DSI 配置（`/usr/bin/<mipi-path>_dsi.json`）[确认]
`VstService.cfg`：`mipi-path=default-SL-SYBOE`、`serdes=SL`、`screen=BOE`。`default-SL-SYBOE_dsi.json`：

| | DsiRx（来自 AP） | DsiTx（去 SerDes/屏） |
|---|---|---|
| 分辨率 | 4160×2176，`port_num 2` | 3552×3840 |
| datarate | 2030 Mbps | 1360 Mbps（`default-SYBOE` 为 1300） |
| mode | 3 | 1 |
| timing | hsa/hbp/hfp/htotal/vfp = 1/997/997/2515/2 | hsa/hbp/hfp/vbp/vfp = 18/18/745/17/35 |
| DSC PPS | v1.1，8 bpc，8 bpp，**pic 2080×2176**，slice 1040×4（每 port 一只眼） | v1.2，**10 bpc**，8 bpp，**pic 1776×3840**，slice 888×24 |
| 其他 | `ipi_tx_delay 1085` | `sof_delay 6518`，`bpc 10`，`feature 112` |

- AP 时序 timing@1 的 DSC（slice 1040×4、8bpc）与 DsiRx PPS 一一对应 [确认]。
- `3552x3840_RGB-bypass_dsi.json` 对应 bypass：DsiRx 3552×3840 2 port，DsiTx mode 2 [确认]。bypass 下双眼是否显示同一画面 [未知]。
- DsiTx PPS 的 pic_width = 1776 = 3552/2，AP 侧 SL 链路状态有 4 个 port → **推测 4 条 DSI-TX 链路 / 4 路串行器，每眼 2 路，每路半屏 1776×3840** [推测]。
- Vivian DT 里 `dsirx_ss@43880000`、`dsitx_ss@43900000`、`csitx_ss@43840000`、`dpu@50200000`(id 0)、`dpu@50360000`(id 1)。DT 里的默认值（4440×2292 等）是旧配置，运行时由 VstService 从 json 重设。
- 用户态接口：`libdsi.so`（V4L2 节点 `mipi.dsirx` / `mipi.dsitx`：`dsi_mode_setting`、`dsitx_send_pps`、`dsitx_send_packet`、`dsi_read_from_peripheral`、`dsi_reset_ddic` …）；DPU 用 `/dev/vivian_dpu0`、`/dev/vivian_dpu1`（`libvivianvst.so`，`VIVIAN_DPU_IOC_*`）。驱动都编进 Vivian 内核，不是模块。

### 3.2 DPU 管线（`default_l.json` / `default_r.json`，每眼一份）[确认]
- `gp_pip`（图形）：metadecoder（2080×2176，元数据 172 字节）→ **dfs**（`in 2080×2176 → out 3552×3840`，`fs_mode 2`，5×5 分区边界 `xo = 0/632/1068/2484/2920/3552`、`yo = 0/800/1220/2620/3040/3840`，32×32 tile LUT，Lanczos/bicubic）→ bmw（默认 json 里关闭，网格 111×120，`mesh_lut_3552x3840_111x120_gpddc_ymin.bin`）→ split（RGBA→RGB+alpha）→ lut1d / mat3x4。
- `cp_pip`（相机透视）：YUV420 2720×3056 → bmw（网格 222×(240)，`left_bmw_mesh223x241.bin`）→ yuv2rgb → lut1d → clut。
- `blend`：gp 与 cp 按 alpha 混合（这就是 MR 透视合成在 Vivian 上做，**不占 AP GPU**）。
- `pbp_pip`：mat3x4 / mat3x11 / tone map / engamma / 3D LUT / scaler / **cac（色差校正，逐行列系数）** / **ouc（亮度均匀性增益图 224×240）** / **pac（老化/温度补偿，增益图 222×240）**。
- `exception`：TPG/logo（`tpg_or_logo`、`logo_addr_*`）、`hblank/vblank` 和 72fps 变体 → 无输入时 DPU 可自己出画面。
- 校准数据来自 AP 导出的 `/mnt/fuse/calibration/...`（`L/R_gain_map.bin`、`L/R_gamma.bin`、`vivian_dpu_algo_cfg.json`、`vst_lut_17x17x17.bin` 等）——属于设备个体校准，**不得复制**。

### 3.3 `VstService`（未剥离）[确认]
- LiteRPC 服务端 `vivian_vst`（`ltrpc_vst_svr_init` → `lite_rpc_create_named_server` ×3），回调 `lite_rpc_vst_cb` → `brpc_vst_execCommand`：校验 magic `0x1234abcd`，按 `cmd` 查 `std::map<u32, std::function> mapRPCVst`（在 `VstInitRpcCommand @0x64ed0` 填表）：

| cmd | 处理函数 |
|---|---|
| 0x5001 | rpcVstGetCpMeshAddr |
| 0x5002 | rpcVstStopVst（**AP 内核"显示关"**） |
| 0x5003 | rpcVstStartVst（**AP 内核"显示开"**） |
| 0x5007 | rpcVstStartCp |
| 0x5009 / 0x500a | rpcVstQueueCpMesh / rpcVstDequeueCpMesh |
| 0x500b | rpcVstUpdateCfg |
| 0x500c | rpcVstUpdateCp3Dlut |
| 0x500d | rpcVstInitVst |
| 0x500e / 0x5010 / 0x5011 | rpcVstDump / DdrDump / DumpCpMesh |
| 0x500f | rpcVstUpdateCac |
| 0x5012 | rpcVstSetCm |
| 0x5013 | rpcDpuTestModule |
| 0x5014 | rpcVstSetBl（**AP 内核背光**） |
| 0x5015 | rpcVstUpdateDac |
| 0x5016 | rpcVstReportFakeStatus |
| 0x5017 | rpcVstEnableEyeTracking |
| 0x501a | rpcVstSendPanelTemp（**AP 内核屏温**） |
| 0x501c / 0x501d | rpvVstReadSLReg / rpvVstWriteSLReg（**AP 内核 SL 寄存器**） |
| 0x501e | rpcVstNotifyDpState |
| 0x501f | rpcVstNotifyChangeVsyncSource |
| ? | rpcVstStop、rpcVstSetLog（id 未解出） |

- `VstService::StartVst(power, fps) @0x253a0`：按屏类型建 `BoeScreen`（"BOE-screen"）或 `SeeyaScreen`（"SY-screen"）→ `VstMipiDevice::VstMipiUpdatePPS` / `VstStartMipi` → `VstDpuDevice::VstDpuPwrCtl` / `updateScreenType` / `VstStartDpu` → 相机 vsync → 经 `lite_rpc_invoke_async` 向 AP 的 `XrDisplay` 报告 "VST status"。也有 "Start display without hardware initial"（splash 已点亮时跳过初始化）。
- 屏类：`BoeScreen::{init,powerOn,getPpsTable,deinit}`、`SeeyaScreen::{…}`；SerDes：`SlSerdes::{init,powerOn,powerOff,reset,read_reg,write_reg}`（"Detect B3 SL chip, set PLL-BW!"），I2C 用 `/dev/i2c-2` [推测是 SerDes 所在总线]。
- 网格：`VstBufferQueue`、`CpMeshQueue`、`VstDpuDevice::{GetCpMeshAddr,GetCpMeshInfo,updateCpMeshProps,validateCpMesh}`、`ProcessFirstMesh`；DPU 中断事件 `DqEvent`。
- 帧率：`FramerateIpcMsgCb`、`VstMipiModule::updateFps`。
- Vivian DT 里的 SerDes / OLED 电源：`serdes-1v8`、`serdes-1v2`、`oled-vss1-vss2`、`oled-iovcc`、`oled-avdd`、`oled-vdcom`（regulator-output），`sl_pwr_rst` pinctrl（IOSS_SPI_CS/DATA0/DATA1 复用）。→ **SerDes 和屏的电源由 Vivian 控制**，AP 只看链路状态。

---

## 4. 时序 / 分辨率 / 刷新率汇总

| 段 | 分辨率 | 帧率 | 格式 | 证据 |
|---|---|---|---|---|
| AP 渲染（每眼） | 2080×2176（DFS 子采样后） | 72/90 | RGBA→RGB888 | 合成器着色器、DPU json |
| AP→Vivian DSI（DPU 模式） | 4160×2176（双眼并排） | 90（72–90 dfps） | DSC 8bpp 8bpc，2 链路 | DT timing@1、DsiRx json |
| AP→Vivian DSI（bypass） | 3552×3840 | 72 | DSC 8bpp 8bpc | DT timing@0、bypass json |
| Vivian DFS 输出 / 每眼 | 3552×3840 | — | 10bpc 内部 | gp dfs |
| Vivian→屏 | 3552×3840 / 眼，[推测] 每眼 2×1776 | 72/90 | DSC v1.2 10bpc 8bpp | DsiTx json |
| 物理尺寸（DT） | 92×46 mm（双眼合计？） | | | `physical-width/height-dimension` |

---

## 5. Linux 栈需要什么

### 内核（AP）
1. **高通 DPU/DSI**：上游 `drm/msm` 的 DPU + DSI + DSC 已支持双 DSI、DSC 1.1、视频模式。需要：
   - canoe 的 DPU/DSI/DSI-PHY 硬件目录（catalog）——上游是否已有这一代 SoC 需另查；
   - 一个 `drm_panel`（或 `drm_bridge`）驱动"swan 外桥"：只提供 timing@1（4160×2176@90，DSC 1040×4，参数照 §2.1 表）和可选的 timing@0，**无电源、无初始化命令**（`bd,panel-no-power-supply`，DSI on 命令集可能为空——需从 msm_drm 的面板 cmd 解析确认）。
2. **控制面驱动**（替代 `bd_display` 的最小子集）：经 LiteRPC 连 Vivian `vivian_vst`，DSI 视频流起来后发 `0x5003`（`arg0 = 1 | vendor<<16`，`arg1 = fps`），关屏发 `0x5002`；背光 `0x5014`。可以在用户态做（rpmsg_char + 自写 LiteRPC 库，见 `literpc-notes.md`），不一定要进内核，但时序上要配合 DRM 的 enable/disable。
3. **HMD 检测/上电**：lsfpga（GoWin FPGA 状态机、extcon）、hmd_pm、光纤线缆管理（GPIO、供电限流）。最低要求是能判断"头显已插入并上电"。**这些直接控制头显供电，风险高，未拿到可靠资料前不应自己驱动**（同 `boot-notes.md` 的建议：先让原厂流程把链路拉起来）。
4. SL 链路状态 4 个 GPIO 中断（可选，用于掉线恢复）。
5. PCIe 通道：copro_pcie / liteipc / virtio-rpmsg（其他笔记已覆盖），HDMA（`dw-edma`）用于网格上传。

### 用户态
1. **Vivian 必须运行原厂固件和 `VstService`**（DPU、DSI-RX/TX、SerDes、屏都由它初始化）。基础层不重写 Vivian。
2. 合成器（Wayland 合成器 / Monado）输出必须匹配 DPU 模式输入：
   - 4160×2176，左右眼各 2080 宽；
   - **DFS 注视点布局**：DPU 的 `gp dfs` 是否能关掉（`dfs.enable` 在 json 里）或配置成 1:1 未知；若不能关，就要按 5×5 分区（xo/yo 表）在 GPU 上把每眼 3552×3840 等效画面"压"成 2080×2176——相当于固定注视点渲染的逆变换，可以在 Monado 的 distortion 着色器里做；
   - **畸变**：DPU 的 `gp bmw` 在默认 json 里关闭，原厂合成器每帧上传 BMW 网格（`copro_mesh`）。最简单的起步方式可能是：关闭 BMW，在 AP GPU 上做镜片畸变（Monado 正常做法），只让 Vivian 做 DFS 展开 + CAC/均匀性等屏端校正 [推测，需验证 CAC 是否会和 GPU 畸变重复]；
   - **帧内元数据**：metadecoder 校验 magic 和预测时间，元数据无效时行为未知（可能丢帧或沿用上一帧网格）。必须先搞清楚元数据格式或能否关闭（`metadecoder.enable`）。
3. **bypass 模式**（3552×3840@72）作为"最小可行点屏"候选：AP 直接给屏分辨率，不需要 DFS/元数据/网格。原厂用于开机 splash/低功耗场景（`bypass power on`、`Bypass mode, skip set backlight`）。双眼是否同图、是否经过 Vivian 的校正未知，但**它是 Linux 首次点亮头显最可能的路径** [推测]。
4. 帧率/vsync：从 DRM vblank 取；原厂还用 `/dev/copro_ts` 做 AP↔Vivian 时间对齐（重投影需要）。
5. 校准数据：Vivian 从 AP 导出的 `/mnt/fuse/calibration` 读（remote fs 服务），Linux 侧要提供同样的文件服务（用设备自己分区里的数据，不复制出设备）。

---

## 6. 未解决

1. **alpha 怎么随画面传**：`rgba_split`、`vendor.display.copro.resolution=8320,2176`（双倍宽）与 DSI 24bpp/4160 宽的关系；Vivian `gp split` 的输入格式。需要看 SDM `SetRGBASplit` 的实现（`libsdmclient.so` / HWC）。
2. **帧内元数据格式**：位置（首行/某几行像素？）、172 字节内容、magic 值、`metaVer`；`EncodeDFS` 的具体输出。
3. **DFS 能否关闭 / 参数从哪来**：json 默认 `dfs.enable 1`；运行时 `rpcVstUpdateCfg` 是否会改；AP 合成器的 DFS 参数与 Vivian 的 xo/yo/LUT 如何同步。
4. **bypass 模式细节**：双眼是否同图；Vivian 是否仍做 CAC/均匀性；什么时候原厂进入 bypass。
5. 0x5003 的 `arg0` 各位含义（bit0 = 开？bit1 = bypass？bit8 = splash？bit16+ = 屏厂商 BOE/Seeya 的编号映射），`0x00200009` 字段含义。
6. `rpcVstStop`、`rpcVstSetLog` 的命令号。
7. DSI-TX 到底几条链路、SerDes 拓扑（4 个 SL port 的对应关系），SerDes 芯片型号（"B3 SL chip"）。
8. 面板 MCU 的"LS 协议"与 GoWin FPGA 的 I2C 隧道细节（上电、刷新率切换都要用）。
9. msm_drm 里该面板的 DSI on/off 命令集（若有）——需要解析面板 DT 的 `qcom,mdss-dsi-on-command`（本 dtbo 未见，可能为空）。
10. canoe 的 DPU 版本（`/vendor/etc/display/DPU13__.xml` 等）与上游 drm/msm catalog 的对应。
11. `video=vfb:640x400` 的来源和用途（本次在 boot 镜像里没搜到这串，可能来自 vendor_boot 头或 bootconfig 拼接；推测仅 recovery/早期用）。
