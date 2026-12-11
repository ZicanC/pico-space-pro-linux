# 显示光学参数还原笔记：FOV / 镜片几何 / 畸变 / 眼位（仅本地，不发布）

来源：SpaceOS 6.3.1 b19307，纯静态分析。接 `display-notes.md`。
- `system/etc/pxrconfig/**`（配置服务的 JSON 配置，明文）
- `system/etc/pvr/config/pampas.yaml`（**`is_swan: 1`**，swan 专用）
- `system/etc/pvr/psmvrapi_config.txt`（DES 加密的旧版通用配置）
- `system/lib64/libmeshgen.so`（"Pampas" 网格生成库，Vulkan；DDC 动态畸变、DFS、BMW 网格）
- XRRuntime.apk 里的 `libpxrcompositor.so`、`libpxrruntime.so`（解到 `disp/apk/`，仅本地）
- 反汇编/脚本放在 scratchpad（临时）；关键地址写在下文。

标记：**[确认]** 直接读到；**[推测]** 多处证据推出。
本文**不包含**任何设备个体标定数据；系统分区里的通用默认值（所有机器相同）照录。

---

## 0. 结论先行

1. **FOV（渲染视锥）是固定常量，不来自个体标定**：每眼对称 **水平 95°（±47.5°）× 垂直 86°（±43°）**。
   两处独立来源一致：`SDK_Lens_ConfigFile` 的视锥（near 0.0508，±0.055435751 / ±0.047369664 → tan 1.0913 / 0.9325）和 `pampas.yaml` 的 `eyebuffer_fov_horizontal: 95`、`eyebuffer_fov_vertical: 86`。[确认]
2. **两块屏外倾（cant）5°**：`pampas.yaml cant_left: 5 / cant_right: 5 / pant 0`、`SDK_Display_ConfigFile sdk_display_cant = 5.0`。[确认] 方向（外倾、绕竖轴）及符号 [推测]。
3. **眼位 = ±IPD/2（X 轴）**；IPD 来自头显里的物理 IPD 调节机构（"hard ipd"，经 HMDService `getIPDPosition` / `getGD32IPDPosition`，GD32 MCU），范围 50–80 mm，软 IPD 默认 63 mm。[确认 来源字符串；数值读取路径 推测]
4. **畸变不是多项式，是"动态畸变校正（DDC）"网格查表**：
   - 一张按**入瞳位置（EPP）**索引的 5 维表：`17(x) × 19(y) × 14(z) 个入瞳位置 × 51×51 网格点 × 4 字节`，覆盖 120°×120° 视场；
   - 默认表在系统分区 `/system/etc/pxrconfig/ddc/{left,right}.bin` + `{left,right}.yaml`（所有机器相同）[确认]；
   - 每台设备的工厂标定版本在 factory 分区 `/mnt/vendor/factory/current/pvr/mav0/ddc/` 下（**只存在于设备上**）[推测：路径字符串确认，覆盖顺序推测]；
   - 运行时由眼动追踪给出入瞳位置，Pampas 在 GPU 上生成本帧的畸变+色差网格（`PampasGetGraphicsAugmentedVertexBuffers`：每眼 DDC、CAC 两块顶点缓冲）；没有眼动时退化为固定入瞳 `(0, 0, 15 mm)`（"LDC"）。
5. 旧的"多项式畸变"参数（`sdk_lens_distortionCoefficients*`、`metersPerTanAngleAtCenter` 等）仍在配置里，但属于上一代 GPU 多项式路径，swan 上 `sdk_lens_enable_mesh_distortion = 1`，**大概率不用于实际显示** [推测]。可作为"没有 DDC 表时的粗略回退"。
6. **DFS 帧内元数据格式**已基本还原（§5）：172 个 u16（344 字节）结构，起止标记 0x00F0，CRC32，网格尺寸 111×120；每个 u16 编码成 8 个像素（每像素 2 bit）。
7. Vivian 上的 `gp bmw`（图形网格变形）在默认 DPU json 里**关闭**，图形畸变在 AP 的 GPU 上做；`cp bmw`（相机透视网格）开启。[确认 json；"图形畸变在 AP" 推测]

---

## 1. 参数从哪里来（加载链）

### 1.1 合成器 `libpxrcompositor.so` [确认]
`getConfigFromFile`（调用点 `0x349588`）→ 依次尝试（`0x3989f0`）：
`/sdcard/psmart/phoenix/psmvrapi_config.txt`、`/system/etc/pvr/psmvrapi_config.txt`、`/system/product/etc/psmvrapi_config.txt` 等 6 个路径。
- 文件以 `//phoenix` 开头视为明文，否则视为密文（"file is ciphertext"）。
- 解密：`0x398998` → `0x398834`，**DES-ECB，密钥 ASCII `dphoenix`**，8 字节分组（库里有 DES 的 PC1/S 盒表，`0x46b8b8`、`0x46bc5c`）。
- 解析为 `iXxx = ` / `fXxx = ` 键值（内部变量 `gXxx` / `xrXxx`）。
- 读完后 `getConfigFromService`：从 `pxrconfigurationservice`（`system_ext/bin`，读 `/system/etc/pxrconfig/{config,rule,depend}` + `/data/misc/pxr/configuration/mmkv_for_native`）取 `sdk_*` 键覆盖。

**系统里那份 `psmvrapi_config.txt` 解出来是旧机型的通用配置**（`iWidthPixels 3664 × iHeightPixels 1920`、72 Hz、`fLensSeparation 0.06003`、`fMetersPerTanAngleAtCenter 0.040326`、`fEyeTextureFov 95`、10 阶 `fDistortionC10K*` 等），与 swan 的面板/光学对不上 → 只是兜底默认，随后被配置服务覆盖。[确认 内容；"被覆盖" 推测]
解密结果只放在 scratchpad，不入库。

### 1.2 配置服务 JSON（`/system/etc/pxrconfig/config/*.txt`，明文 JSON）[确认]
格式：`{"versionCode":N, "configData":[{"keyName":..., "keyValue":"字符串", ...}]}`。规则文件 `rule/*.txt` 按条件（刷新率、功耗档、镜片 SN…）联动改值。

与光学相关的键（**通用默认值，照录**）：

`SDK_Lens_ConfigFile.txt`
| 键 | 值 | 说明 |
|---|---|---|
| `sdk_lens_leftFrustumNear/Far` | 0.0508 / 100.0 | 视锥近/远平面（米） |
| `sdk_lens_leftFrustumLeft/Right` | −0.055435751 / +0.055435751 | → tan = ∓1.09126 → **±47.5°** |
| `sdk_lens_leftFrustumTop/Bottom` | +0.047369664 / −0.047369664 | → tan = ±0.93248 → **±43.0°** |
| `sdk_lens_rightFrustum*` | 同左（对称） | |
| `sdk_lens_enable_mesh_distortion` | 1 | 网格畸变 |
| `sdk_lens_Distortion_Separate` | 1 | 左右眼畸变分开 |
| `sdk_lens_distortionMode` | 1 | |
| `sdk_lens_warpMeshCols/Rows` | 50 / 50 | |
| `sdk_lens_lensSeparation` | 0.0635 | 旧多项式路径用 |
| `sdk_lens_FixedLensSeparation` | 0.02324 | 含义不明 |
| `sdk_lens_metersPerTanAngleAtCenter`（左/右） | 0.0172145 | 旧多项式路径 |
| `sdk_lens_distortionEqnType` | 2 | 旧多项式路径 |
| `sdk_lens_distortionCoefficients0..10`（左/右相同） | 1.0022757, 0.732685, 0.852425, −6.487235, 16.6725, −11.075, 0, 0, 0, 0, 0 | 旧多项式路径 |
| `sdk_lens_chromaticAberration0..5` | −0.002894, −0.007057, 0.006197, 0.01459, −0.007586, 0.01529 | 旧色差参数 |
| `sdk_lens_opticalOffsetLeft/RightX/Y` | 0 | |
| `sdk_lens_ipd_mode` | 1（在 Display 文件里） | |

`SDK_Display_ConfigFile.txt`
| 键 | 值 |
|---|---|
| `sdk_display_cant` | **5.0**（度） |
| `sdk_display_pant` | 0.0 |
| `sdk_display_orientation` | 90 |
| `sdk_display_resolutionX/Y` | 4320 / 2160（**旧值，与 swan 3552×3840 不符**） |
| `sdk_display_physicalWidth/Height` | 0.04648 / 0.02512（同样像旧值） |
| `sdk_display_horizontalOffsetMeters` | 0 |

`SDK_Basic_ConfigFile.txt`：`sdk_basic_ipd_min 0.050`、`ipd_max 0.080`、`softipd_enable 0`、`softipd_value 0.063`、颈部模型 `neck_Model X/Y/Z = 0 / 0.075 / 0.0805`。
`SDK_Performance_ConfigFile.txt`：`sdk_refreshRate 90`、`sdk_eyebufferX/Y 2592 × 2400`（默认眼缓冲），`max_device_eyebuffer 4896 × 4032`，`sdk_EyeTextureFov0/1 = 95`。
`libpxrruntime.so` 日志里另有 `target_eyebuffer=(3104,2880)`（推荐渲染尺寸）。

`rule/SDK_Lens_Distortion_MatchConfigFile.txt`：按 `lens_sn` 选一组 `sdk_distortion_para`（12 个数，首项 0.02735，SN 形如 `m0C_h1_d20220727`，日期 2022）——属于上一代镜片多项式，[推测] swan 不用。

### 1.3 Pampas（`libmeshgen.so`）[确认]
`pampas::CalibFiles`（`0x32c31f8` 起）初始化顺序：左/右相机标定（`cam5/sensor.yaml`、`cam4/sensor.yaml`）→ 头部配置（`imu0/sensor.yaml`）→ **左/右显示标定（`left.bin` / `right.bin`）** → 模组外参（`module/et_imu.yaml`）→ `/system/etc/pvr/config/pampas.yaml`。
- 每个文件经路径拼接函数 `0x32c4860`：`<目录> + <文件名>`，`pie::IsRegularFile` 不存在则打印 "Fallback to default calib files" 换默认目录。
- 库里的目录字符串：`/mnt/vendor/factory/current/pvr/mav0/`、`/mnt/vendor/factory/current/pvr/mav0/ddc/`（工厂个体标定，EuRoC 风格 `mav0/` 布局）和 `/system/etc/pvr/config/calib/`（本固件里不存在）、`/system/etc/pxrconfig/ddc/`（存在）。
- [推测] 显示标定优先读 `/mnt/vendor/factory/current/pvr/mav0/ddc/{left,right}.bin`（+同名 yaml），不存在时用 `/system/etc/pxrconfig/ddc/{left,right}.bin`。目录变量是全局 std::string（`0x33f9778`），赋值处未追到。
- 另有按屏厂商区分的色差表路径 `/system/etc/pxrconfig/ddc/{left,right}_{red,blue}_{boe,seeya}.bin`，**本固件里不存在**（只有 `left.bin/right.bin`）。

Vivian 侧另从 AP 导出的 `/mnt/fuse/calibration/...` 读**颜色**类标定（增益图、gamma、`vivian_dpu_algo_cfg.json`），见 `display-notes.md` §3.2；与几何无关。
合成器读的 `/mnt/vendor/persist/pvr/OpticalCalibrationData.json`、`OpticalModuleColorData.json` 也是**颜色**标定（色域坐标、白点），不是几何（`0x2ca2a8` 附近全是 `[ColorManage]` 日志）。[确认]

---

## 2. 畸变：DDC 表

### 2.1 元数据 yaml（`/system/etc/pxrconfig/ddc/left.yaml`，左右相同）[确认]
```yaml
mesh_height: 51
mesh_width: 51
fov_horizontal: 120     # 网格覆盖的视场（度）
fov_vertical: 120
x_skip: 4
y_skip: 3
z_skip: 4
epp_collection:          # 入瞳位置采样网格（单位推测为 mm，相对镜片）
  num_x: 17   x_start: -8   x_end: 8
  num_y: 19   y_start: 9    y_end: -9
  num_z: 14   z_start: 26   z_end: 13
```
解析：`pampas::DisplayCorrectionMetadata::DisplayCorrectionMetadata @0x330335c`（读 `epp_collection`、`mesh_width`、`mesh_height`、`fov_horizontal`、`fov_vertical`、`module_name`）。
三轴步长都是 1（mm）：x −8..8、y +9..−9、z 26..13（z 推测是出瞳距/眼距）。

### 2.2 数据文件（`left.bin` / `right.bin`）[确认 大小与读取；元素语义 推测]
`pampas::DisplayCorrectionCalibration::ReadFile @0x32f25b4`：
- `lseek(END)` 得文件大小，要求 **== mesh_w × mesh_h × num_x × num_y × num_z × 4**，否则抛 "size error"；
- **没有文件头**，整块读入。
- 校验：51×51×17×19×14×4 = 47,046,888 字节 = 系统里 `left.bin` 的实际大小。✔
- 每个元素 4 字节，看起来是两个 u16（数值多在 7000–60000，`0xFFFF,0xFFFF` 表示无效/镜片外）。**分量含义（是否为 eye-buffer UV、定点比例）和 5 维的排列顺序还没确定**——需要分析消费它的 Vulkan 着色器（SPIR-V 嵌在 libmeshgen 里）。
- 要在 Linux 上复刻：读同一文件、同一 yaml，按上面的大小公式校验；元素解码待补（见 §7）。

### 2.3 运行时怎么用 [推测，依据函数名/日志]
- `PampasPushEntrancePupilPositions`、`pie::EppPolicy`、`EntrancePupil*`（眨眼、扫视、稳定性滤波）→ 得到本帧左右眼入瞳位置 `lepp/repp`；
- `pampas::DisplayCorrectionPipeline::Encode(..., EntrancePupilPosition, ...)` 在 GPU 上按入瞳位置在表里插值出当前网格；
- `PampasGetGraphicsAugmentedVertexBuffers` 输出每眼 `DDC` 和 `CAC` 两块顶点缓冲（dmabuf fd，合成器日志 `leftDDCFD … leftCACFD …`），合成器 GPU 用它做最终变形；
- 没有可靠眼动时走 "LDC"（`GetDDCToLDCTransitionOutput`），即固定入瞳。`pampas.yaml`：`enable_ddc: true`、`enable_epp_policy: true`、`override_epp: false`、默认 `eppx 0, eppy 0, eppz 15`、`eppx/y/z_offset 0`。

**给 Linux 的回退方案** [推测]：没有眼动时，取表中入瞳 `(x=0, y=0, z=15)` 那一片 51×51 网格（x 索引 8、y 索引 9、z 索引 11）作为静态畸变网格。

---

## 3. FOV、眼位、IPD

### 3.1 FOV [确认]
- 每眼渲染视锥：**左 −47.5°、右 +47.5°、上 +43°、下 −43°**（tan：1.09126 / 0.93248）。
- 文件：`SDK_Lens_ConfigFile` 视锥 + `pampas.yaml eyebuffer_fov_horizontal/vertical`。
- 运行时还可被 `OXR_OVERRIDE_LFOV_{LEFT,RIGHT,UP,DOWN}` 覆盖（调试用），`XR_PICO_view_frustum` 扩展也能改。
- DDC 网格本身覆盖 120°×120°（比眼缓冲大，留给重投影余量）。
- Vivian DPU 的 DFS / 显示坐标里，眼缓冲"水平"对应面板 3840 方向、"垂直"对应 3552 方向（§5.2 的分块数推出），即**面板转了 90° 安装** [推测]，与 `sdk_display_orientation = 90` 一致。

### 3.2 外倾（cant）[确认 数值，推测 方向]
`pampas.yaml`：`cant_left: 5`、`cant_right: 5`、`pant_left/right: 0`、`cant_before_pant: 1`、`use_module_extrinsics: 0`；`SDK_Display_ConfigFile sdk_display_cant = 5.0`。合成器有 `anti_cant_pant` 与 `[reproj] eye=%d cant=%.3f pant=%.3f` 日志。
→ 每只眼的视图坐标系绕竖轴外转 5°（左眼向左、右眼向右）[推测]。在 Monado 里就是每眼 `eye_relation` 之外再加一个 ±5° 的 yaw（`pose.orientation`）。

### 3.3 IPD [确认 来源，推测 细节]
- 合成器字符串：`hard ipd notify msg.hardipd.ipd = %f`、`hard ipd Service Callback gear %s, ipd %d`、`HMDService_getIPDPosition`、`getGD32IPDPosition`、广播 `com.pxr.ipdstatus.change` → **IPD 由头显物理调节机构报告**（档位 + 数值），软件跟随。
- 运行时 `oxr_get_ipd_from_configservice_or_property`、`persist.pxr.softipd.enable`、`sdk_basic_softipd_value 0.063`：没有硬件值时用软 IPD 63 mm。范围 `sdk_basic_ipd_min/max = 0.050 / 0.080`。
- 着色器 `uniform float half_ipd`、`p.x … + quadEyeSign * half_ipd / winSize.x`、`%s:ipd decenter:%f,%f`：IPD 变化时对视图做水平平移（decenter）。
- 眼位：左眼 `(−IPD/2, 0, 0)`、右眼 `(+IPD/2, 0, 0)`（相对头中心）[推测，标准做法]；颈部模型 `(0, 0.075, 0.0805)`。
- 物理 IPD 怎么读：经头显 MCU（GD32）→ HMDService（Android 服务）。Linux 上需要这条低速链路（`display-notes.md` 的 lsfpga / 面板 MCU 通道），**细节未还原**。

### 3.4 眼到头/IMU 外参 [推测]
`pampas::CalibFiles::InitModuleExtrinsics` 读 `module/et_imu.yaml`（键 `module2imu_quat`、`module2imu_tvec`），在工厂标定目录 `mav0/` 下——个体标定，只在设备上。`pampas.yaml use_module_extrinsics: 0` → 默认不用。

---

## 4. 其他默认常量（通用，照录）

`pampas.yaml`（swan）里的显示相关项：
```
eyebuffer_fov_horizontal: 95   eyebuffer_fov_vertical: 86
cant_left: 5  cant_right: 5  pant_left: 0  pant_right: 0  cant_before_pant: 1
mesh_width: 223  mesh_height: 241            # 与 Vivian cp_pip bmw 网格 223×241 一致
fake_camera_fov_horizontal/vertical: 120
vst_fov_horizontal: 102  vst_fov_vertical: 96  # 透视渲染视场
x_tile_size: 32  x_time1_tiles: 36  x_half_time2_tiles: 11  x_half_time4_tiles: 5  x_border: 1
y_tile_size: 32  y_time1_tiles: 35  y_half_time2_tiles: 11  y_half_time4_tiles: 4  y_border: 1
near: 0.1  far: 5
enable_ddc: true  enable_epp_policy: true  eppz: 15
```

---

## 5. DFS 与帧内元数据

### 5.1 DFS 分块（`pampas.yaml`）[确认 数值；换算 推测]
按 32 像素分块，中心 1× 区、两侧各一段 2× 区、最外各一段 4× 区：
- x：输入 (36 + 2·11 + 2·5) × 32 = **2176**，输出 36·32 + 2·11·64 + 2·5·128 = **3840**；
- y：输入 (35 + 2·11 + 2·4) × 32 = **2080**，输出 35·32 + 2·11·64 + 2·4·128 = **3552**。
→ 与每眼链路图 2080×2176、面板 3552×3840 完全吻合（x/y 与面板扫描方向互换，说明面板转了 90°）。Vivian json 里 `xo/yo` 边界是测试数据，运行时边界由元数据给出 [推测]。

### 5.2 元数据结构（`pampas::DfsMetaComputer`，`0x3300b38` 起）[确认 布局，部分字段含义推测]
原始结构 0x158 = **344 字节 = 172 个 u16**（正好是 Vivian DPU json 里 `metadecoder.preset_metadata` 的 172 项）：

| 偏移 | 内容 |
|---|---|
| 0x000 u16 | **0x00F0**（起始标记） |
| 0x004 u32 | **CRC32**（标准 CRC32 表，初值 −1，结果取反；覆盖 0x008..0x150，`UpdateMetadata @0x3300e88`） |
| 0x008 u32 | 0x00010001（版本？） |
| 0x00C u16 | 2 |
| 0x018..0x01E 4×u16 | 由分块数 × 块大小算出的尺寸（顶点数−1 × 块大小、块数 × 块大小，x/y 各一） |
| 0x020..0x037 | 常量（未解读） |
| 0x038 u32 | (120 << 16) \| 111 → **网格 111×120**（= Vivian `gp bmw` 网格 111×120） |
| 0x03C..0x058、0x090..0x098 | `UpdateMetadata(array<Vector2i,5> a, array<Vector2i,5> b)` 写入的 2×5 组分区边界（每帧更新，注视点移动时变化） |
| 0x0D0 / 0x110 | 两组常量，各带 u16 1024 |
| 0x150 u16 | **0x00F0**（结束标记） |

编码到像素（`InitEncoded @0x3300e10`、`EncodePair @0x33012c0`）：每个 u16 拆成 8 个 2-bit，每个 2-bit 写成一个 RGBA 像素：`R = bit0`、`G = bit1`、`B = (两位都为 1)`、`A = 0`（值 0/1，推测着色器再放大到 0/255）。172 个 u16 → **1376 个像素**，存放在 0x158 开始的编码区（86 次 × 64 字节）。
放在帧里的哪一行/哪个位置 [未确认，推测是每眼图像的首行]；Vivian `GpMdDec` 校验 magic 和预测显示时间（`display-notes.md`）。

### 5.3 能否关闭 DFS / BMW [确认 json；运行时 推测]
- Vivian `default_l.json`：`gp_pip.dfs.enable = 1`、`metadecoder.enable = 1`、`gp_pip.bmw.enable = 0`、`cp_pip.bmw.enable = 1`。都是 json 开关，VstService 在 `initProps` 里读取；AP 可经 LiteRPC `0x500b rpcVstUpdateCfg` 更新配置。
- bypass 模式（AP 直接送 3552×3840）对应 `3552x3840_RGB-bypass_dsi.json`，**不需要 DFS/元数据**，是 Linux 首次点屏最省事的路径（同 `display-notes.md` 结论）。
- `pampas.yaml` 没有直接的 DFS 开关；`sdk_basic_ffr_enableFoveationSubsampled = 0` 是应用侧固定注视点渲染开关，与 Vivian DFS 不是一回事。

---

## 6. 给 Monado 驱动的建议值

| 项 | 建议 | 依据 |
|---|---|---|
| 每眼 FOV | angle_left −47.5°、right +47.5°、up +43°、down −43° | §3.1 [确认] |
| 每眼姿态 | 位置 (∓IPD/2, 0, 0)；朝向绕 +Y 轴，左眼 +5°、右眼 −5°（外倾） | §3.2 [数值确认，符号推测] |
| IPD | 默认 0.063 m，范围 0.050–0.080；以后接硬件 IPD | §3.3 |
| 推荐渲染尺寸 | 3104×2880（运行时推荐值）或 2592×2400（配置默认） | §1.2 |
| 畸变 | 正确做法：读 `ddc/{left,right}.bin` + yaml，取入瞳 (0,0,15) 的 51×51 网格做静态网格；在解码格式确定前先用"无畸变" | §2 |
| 色差 | DDC 的 CAC 部分同样来自 Pampas；旧的 `chromaticAberration0..5` 只作参考 | §1.2 |
| 颈部模型 | (0, 0.075, 0.0805) | §1.2 |

---

## 7. 未解决

1. **DDC `.bin` 元素语义**（两个 u16 是什么、定点比例、5 维排列顺序、0xFFFF 的处理）——需要反汇编/反编译 libmeshgen 里的 Vulkan 计算着色器（SPIR-V）或 `DisplayCorrectionPipeline::Encode` 上传纹理的格式。
2. 工厂标定目录变量（`0x33f9778`）的确切值和"设备优先/系统回退"顺序。
3. cant 5° 的旋转方向/符号；95×86 视锥是否定义在外倾后的坐标系里（推测是）。
4. 硬件 IPD 的读取链路（GD32 MCU ↔ HMDService），以及 IPD 变化是否也改变 DDC 查表位置（入瞳 x 坐标）。
5. 元数据在帧中的位置、0x020–0x037 / 0x0D0 / 0x110 常量的含义、边界坐标的单位。
6. `SDK_Display_ConfigFile` 里 4320×2160 等旧值是否在 swan 上被别处覆盖（规则文件没看到覆盖项）。
7. `sdk_lens_FixedLensSeparation = 0.02324` 的含义。
