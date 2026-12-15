# monado-pico：PICO Space Pro 的 Monado 驱动（原标“本地，不发布”，已过时，见 SECURITY.md）

基于 pico-copro 的 Monado（OpenXR 运行时）驱动 `pico_swan`：从 Vivian 协处理器的 `SlamDataQueue` 读头部 6DoF 位姿，按原厂运行时的规则预测、换轴、加头部偏移，交给 Monado；显示几何（FOV、外倾、眼位）用原厂配置里的值，畸变可选加载原厂 DDC 表。
另外接了手柄（左右两个设备）、手势（左右两个 hand tracking 设备）和眼动（eye gaze 设备）；键盘和 tracker 只在 pico-copro 里有接口，驱动里没有做设备（原因见“手柄、手势、眼动”一节）。

> **未经真机验证。** 协议和参数全部来自静态分析（`../re/tracking-*.md`、`../re/display-*.md`，以及本轮对原厂库的反汇编核对，见“原厂行为核对”一节）。
> 本目录仅供本地使用。不提交、不推送、不公开。源码和补丁里**没有**固件、原厂代码或原厂表数据（DDC 表只在运行时从用户自己的设备读取）。

## 状态（2026-12-12）

| 项目 | 状态 |
|---|---|
| 驱动在 arm64 Debian 容器内编译 | ✅ gcc 12.2，pico_swan 和 pico-copro 无警告 |
| 不用 Docker：Builder VM 的 SDK 根（`psl monado test`，2026-12-14） | ✅ gcc 16，ctest 23/23，断言数和用例数与下两行相同，`[sim]` 413 个，ASan + UBSan 无报告，pico-copro 232 项；sim 源和合成源的 monado-service 冒烟通过（lavapipe） |
| ctest | ✅ 23/23（`tests_pico_swan` 默认配置 + `tests_pico_swan_monado_dpu`：Monado 自带预测 + dpu 显示模式） |
| 单元测试断言数 | ✅ 默认 2423 个 / monado+dpu 2405 个（34 个用例） |
| ASan + UBSan（Debug） | ✅ 两种配置、`[ddc-real]` 和 `[sim]` 全部通过，无报告（copro-sim 本身也带 ASan/UBSan 编译） |
| copro-sim `[sim]` 隐藏测试 | ✅ 2 个用例 413 个断言（头显；手柄位姿和输入、手势关节、眼动注视方向都与模拟器的真值一致） |
| `monado-service` 冒烟 | ✅ 合成源、sim 源、合成源 + 真实 DDC 表三种都选中 `pico_swan`，列出 6 个设备（头显、左右手柄、左右手势、眼动），运行 6 s，SIGINT 正常退出 |
| 模拟时钟（回放录制） | ✅ `PICO_SWAN_SIM_CLOCK=frame`：按帧推进，头显 / 手柄 / 手势 / 眼动返回当前帧的数据，不预测、不按墙上时钟判过期。整链测试在 `../simulator`（同一录制回放 4 次逐条相同）。只用于模拟后端，默认关闭 |
| 真机数据源 | 已实现，未在真机运行 |
| 头部位姿预测 | 原厂 `getAlgoPredictResult` 的等价实现（插值/外推/45 ms 上限/机体系角速度）；`PICO_SWAN_PREDICT=monado` 可换回 Monado 自带估计 |
| 坐标换轴 | 位置、四元数、速度、加速度、角速度、角加速度全部换轴；`PICO_SWAN_BASIS=raw` 可关闭（推测，待真机核对） |
| 头部偏移 / 颈部模型 | status40==1 用 six_dof +0x60 偏移，==0 用颈部模型 (0, 0.075, −0.0805)，按反汇编在换轴**之后**加（见下） |
| 置信度 | 按原厂规则：confidence==1 才算位置有效，姿态始终有效；低置信度超过 10 s 自动重启追踪 |
| 时钟 | QTimer↔MONOTONIC：夹取窗口 ≤10 µs、最多 20 次、60 s 或挂起恢复后重采；预测时刻偏离当前超过 ±0.5 s 用最新一帧 |
| 显示几何 | FOV 每眼 ±47.5°×±43°【确认】；两屏外倾 5°【数值确认，方向推测】；眼位 ±IPD/2，默认 63 mm，范围 50–80 mm，预留硬件 IPD 接口 |
| 畸变 | 可选：`PICO_SWAN_DDC_DIR` 指向用户自己设备的 DDC 表时启用（元素格式为推测）；否则无畸变 |
| IMU 预测 | 可选（`PICO_SWAN_IMU=1`，仅 Monado 预测模式使用），轴向和单位未核对 |
| 手柄 | 左右两个设备（PICO 4 手柄交互配置）。位姿读 `ConDataQueue`，用头部同一套预测和换轴（不加头部偏移）。**按键 / 摇杆在真机上没有数据来源**（不经过协处理器），只有模拟器和合成源能给；真机上还缺手柄连接 / 标定事件，Vivian 不会开始追踪 |
| 手势 | 左右两个 hand tracking 设备，26 个关节读 `HandDataQueue`；关节布局来自原厂客户端库的换轴函数，关节顺序和坐标系是推测 |
| 眼动 | 一个 eye gaze 设备，读 `EyeDataQueue` 的合成注视方向；“wcs” 坐标系的轴向和单位是推测 |
| 键盘 / tracker | 驱动里不做设备（原因见下）；pico-copro 有命令和队列解析，copro-sim 能回放 |

## 固定的 Monado 版本

- 仓库：`https://gitlab.freedesktop.org/monado/monado.git`
- 标签 **v25.1.0**，提交 **`3b450e37b624f5edea366492ee2d267d673a35aa`**（2025-12-09）
- 本地克隆在 `monado/`（已检出该提交，修改未提交）；全部修改另存为 `patches/0001-pico_swan-driver.patch`（26 个文件，已用 `git apply --check -R` 校验）。

## 目录

| 路径 | 内容 |
|---|---|
| `monado/` | Monado v25.1.0 克隆 + pico_swan 修改（工作区未提交） |
| `patches/0001-pico_swan-driver.patch` | 相对 v25.1.0 的全部修改（新驱动 + 构建集成 + 测试） |
| `apply-patch.sh` | 在全新克隆上检出 v25.1.0 并打补丁 |
| `docker/Dockerfile` | 构建镜像（debian:bookworm arm64，依赖全部 apt 安装） |
| `docker/run.sh` | 在容器里运行命令：`/src` = `work/`（只读），`/build` = docker 卷 `monado-pico-build`；`EXTRA_DOCKER_ARGS` 可加额外参数（如只读挂载 DDC 表） |
| `docker/build.sh` | 容器内：复制 Monado 和 pico-copro 源码 → cmake → ninja → ctest |
| `docker/run-tests.sh` | 容器内：两种配置各跑一遍 `tests_pico_swan`，挂了 `/ddc` 时再跑 `[ddc-real]` |
| `docker/run-service.sh` | 容器内：`monado-cli probe`、启动 `monado-service`、用 `monado-ctl` 查设备、SIGINT 正常退出 |
| `docker/run-sim.sh` | 容器内：编 copro-sim + shim，跑 `tests_pico_swan "[sim]"`，再用 sim 源跑 `run-service.sh` |
| `docker/run-asan.sh` | 容器内：ASan + UBSan 单独编 `tests_pico_swan`，跑两种配置、`[ddc-real]`（挂了 `/ddc` 时）和 `[sim]`，跑完删除构建目录 |
| `docker/run-copro-sim.sh` | 容器内：pico-copro 的 `make check`（普通 + ASan/UBSan），再用 `copro-cli` 经垫片从 copro-sim 读手柄 / 手势 / tracker / 眼动 / 键盘数据 |
| `docker/rebuild.sh` | 容器内：只同步驱动和测试源码并增量编译（不跑 ctest），改代码时用 |
| `sim/` | copro-sim 副本：`sim.c` 加了头部位姿生成器和手柄 / 手势 / 眼动 / tracker / 键盘数据生成器；`shim.c` / `mini.h` / `proto.h` 与 `pico-copro/difftest` 原样相同 |
| `logs/` | 本轮构建、测试、冒烟日志 |

驱动源码（`monado/src/xrt/drivers/pico_swan/`）：

| 文件 | 作用 |
|---|---|
| `pico_swan_display_params.h` | **所有显示参数集中在这里**（链路模式、FOV、外倾、IPD、DDC 默认入瞳），每项标【确认】/【推测】 |
| `pico_swan_vendor.h/.c` | 原厂运行时规则的独立实现（纯函数）：原始元素解码、预测、换轴、头部偏移、预测时刻归一化、置信度规则和重启状态机 |
| `pico_swan_convert.h/.c` | 时钟（QTimer/Vivian → CLOCK_MONOTONIC，可注入时钟以便测试）、帧检查、预测结果 → `xrt_space_relation`、IPD 限幅 |
| `pico_swan_ddc.h/.c` | 可选的 DDC 表加载：yaml 解析、大小校验、取固定入瞳那片网格、双线性查表 |
| `pico_swan_services.h/.c` | 手柄 / 手势 / 眼动数据的编解码和到 Monado 类型的转换（纯函数）；每处假设都标了 [inferred] |
| `pico_swan_devices.h/.c` | 手柄、手势、眼动三类设备；数据由头显的读线程推送 |
| `pico_swan_source.h/.c` | 数据源抽象 + 真机源 + 合成源 + 按环境变量创建；重启和硬件 IPD 接口；手柄 / 手势 / 眼动服务的启动和读取 |
| `pico_swan_hmd.c` | HMD 设备：读线程、约 0.5 s 历史、按原厂规则选帧预测、视图位姿（IPD + 外倾）、畸变、状态机 |
| `pico_swan_builder.c` | builder（`pico_swan`），注册在 `targets/common/target_lists.c` |
| `pico_swan_interface.h` | 对外接口 |

测试：`monado/tests/tests_pico_swan.cpp`。

Monado 构建系统的改动：根 `CMakeLists.txt` 加选项 `XRT_BUILD_DRIVER_PICO_SWAN`（默认 OFF）和缓存变量 `PICO_COPRO_DIR`；
`src/xrt/drivers/CMakeLists.txt` 从 `PICO_COPRO_DIR/src/*.c` 编译静态库 `pico_copro` 和 `drv_pico_swan`；
`targets/common` 链接驱动并注册 builder；`tests/CMakeLists.txt` 加测试。pico-copro 源码**不**进 Monado 树，构建时从外部副本编译。

## 设计

### 数据流

```
Vivian SLAM ──LiteQueue "SlamDataQueue"（0x190 字节/元素）──> pc_slam_reader_latest()
   └─ pswan_source.read_sample()：pswan_raw_decode() 解出整条 algo_result_t（原始坐标基）
        读线程（1 ms 轮询）
        ├─ pswan_raw_sane()            NaN / 非单位四元数 → 丢弃
        ├─ pswan_track_sm_update()     置信度状态机（低置信度 > 10 s → 重启追踪）
        ├─ pswan_clock_to_host()       pose 和 pose2 的时间戳 → CLOCK_MONOTONIC
        └─ 历史环（512 帧，约 0.5 s）
Monado get_tracked_pose(t)
   ├─ pswan_normalize_predict_time(t, now)   |t − now| > 0.5 s → t = 0（最新一帧）
   ├─ 选帧：t == 0 或 t ≥ now 用最新帧；否则用时间最近的帧（原厂 findSlot）
   └─ pswan_predict()：插值/外推 → 换轴 → 头部偏移 → 置信度标志 → xrt_space_relation
```

### 追踪启停与重启

- 真机源 `start`：`pc_tracking_open` + `pc_tracking_start_head_ex(mode, travel)`，即 setPropertyData("ro.pxr.externalfunc","0") → 4 次 createDataChannel → START(3, 0)；`stop` 发 STOP 再 close。
- 原厂由 pvrtrackingservice 在置信度从 1 掉到 0 且持续超过 `restart_tracking_sec`（默认 10 s）时调用 `restartTracking()`。Linux 上没有这个服务，所以驱动自己跑同一个状态机（`pswan_track_sm`），到时调用数据源的 `restart`：
  - 真机源：STOP → setPropertyData → START(mode, travel)，数据通道不重建（原厂 `startDataChannel` 在通道已运行时直接返回）。原厂 `restartTracking` 的确切 RPC 序列没逆向，这里是【推测】。
  - 一次掉线只重启一次；之后要重新出现 1→0 才会再计时；任何一帧 confidence ≠ 0 取消计时。`PICO_SWAN_RESTART_MS` 改时长，0 关闭。
  - 计时用 CLOCK_BOOTTIME（与原厂相同，挂起时间也算）。

### 置信度与追踪状态（tracking-runtime-notes §1.2–1.3）

- status40（+0x40）和 confidence（+0x41）都只按 `== 1` 判断。
- 给 Monado 的标志与原厂 `getTrackingDataExt` 的 PoseData status（`confidence == 1 ? 3 : 1`）一致：
  - 姿态 VALID + TRACKED：帧可用（数值有限、四元数模长偏离 1 不超过 5%，这条检查是驱动加的）；
  - 位置 VALID + TRACKED：只有 confidence == 1；status40 不参与。
  - 原 `PICO_SWAN_MIN_CONFIDENCE`（阈值 0）已删除。
- confidence == 0 时另算 `tracking_state`（error_type & 0x10 → 1，视为丢失）和 warning flags（原厂映射表：0x1→0x4、0x2→0x2、0x4→0x1、0x8→0x8、0x20→0x40、0x80→0x100、0x100→0x200、0x200→0x400），放在调试 UI 和日志里。OpenXR 没有对应字段。

### 预测（libSlamTools `getAlgoPredictResult` 的等价实现）

在原始坐标里做，然后整体换轴、加偏移：

1. 目标时刻夹到 `[t2, t2 + 45 ms]`（t2 = pose2 时间戳，即上一帧）。
2. 目标早于本帧：pose2→pose 之间插值，位置线性、姿态 slerp；两帧间隔 ≤ 0.1 ms 时插值系数为 0。
3. 否则外推：`p += v·dt + ½a·dt²`，`v += a·dt`，姿态 `q' = q ⊗ Δq(ω·dt)`（**角速度是机体系**，|ω| ≤ 0.001 rad/s 时不转）。
4. 换轴：向量 (x,y,z)→(−y,x,z)，四元数 (w,x,y,z)→(w,−y,x,z)，作用于位置、四元数、线速度、线加速度、角速度、+0x128（推断为角加速度）；+0x60 偏移原样保留。
5. 头部偏移（在换轴后的坐标里、用换轴后的四元数）：
   - status40 == 1：`p += R(q)·offset`（offset = six_dof +0x60 的 float[3]）；
   - status40 == 0：`p += R(q)·(0, 0.075, −0.0805) − (0, 0.075, 0)`（颈部模型，静止时只剩向前 8.05 cm）；
   - 其它值：位置置 0（原厂就是这样）。
   - 这三种情况在不预测（t = 0）、插值、外推时都执行。
6. 输出给 OpenXR 时四元数归一化，机体系角速度旋转到世界系；位置有效时同时给出线速度。

`PICO_SWAN_PREDICT=monado` 时改为把“不预测”的输出（已换轴、加偏移）放进 `m_relation_history`，由 Monado 自己估计速度（打开 IMU 时用陀螺仪）。

### 时钟（tracking-runtime-notes §2.4）

- 真机源默认启动 netlink 31（time_sync.ko），元素时间戳 = Vivian + copro_offset，单位 QTimer ns。
- QTimer ns 用 `CNTVCT_EL0 × 1e9 / CNTFRQ_EL0` 计算，与原厂 `sensors_timeutil` 一致【确认】。
- QTimer→CLOCK_MONOTONIC 的采样照原厂 `update_qtimer_to_realtime_offset`：读 q0、读时钟、读 q1，`offset = 时钟 − q0`，`q1 − q0 ≤ 10 µs` 即接受，最多 20 次，都不满足时保留最后一次（原厂行为）。
- 原厂是 QTimer→BOOTTIME（60 s 刷新）再加每次重采的 BOOTTIME→MONOTONIC；驱动直接映射到 MONOTONIC，所以除了每 60 s 重采，还在 `BOOTTIME − MONOTONIC` 变化超过 1 ms（即发生过挂起/恢复）时立即重采。
- `PICO_SWAN_HOST_CLOCK=qtimer|monotonic`：真机源默认 qtimer；sim 和合成源默认 monotonic。
- 没有偏移时（netlink 不可用）用“收到时刻 − Vivian 时间戳”的历史最小值估计偏移（驱动自己的回退，原厂总有 time_sync）。
- 预测时刻偏离当前超过 ±0.5 s（> 499 999 999 ns）或为 0 时，用最新一帧、不预测（原厂 `normalizePredictTime`）。

### 显示几何

- FOV：每眼对称 左 −47.5°、右 +47.5°、上 +43°、下 −43°，正切 1.09126 / 0.93248，直接取自 `SDK_Lens_ConfigFile` 视锥（near 0.0508、半宽 0.055435751、半高 0.047369664）【确认】；Monado 侧覆盖了 side-by-side 辅助函数算出的 FOV。
- 外倾：左眼视图绕 +Y 转 +5°（向左看），右眼 −5°【数值确认，方向推测】；视锥定义在外倾后的坐标系里【推测】。`PICO_SWAN_CANT_DEG` 可改（调试用，例如 −5 或 0）。
- 眼位：左 (−IPD/2, 0, 0)、右 (+IPD/2, 0, 0)。默认 63 mm（软 IPD），`PICO_SWAN_IPD_MM` 可改，限幅 50–80 mm。数据源的 `read_ipd` 是硬件 IPD 接口（读线程每秒查一次，有值就优先用，同样限幅）；真机的物理 IPD 来自头显 MCU（GD32）经原厂 HMDService，这条链路没逆向，真机源暂时总是返回“无”。调用方传入的 `default_eye_relation` 被忽略。
- 推荐渲染尺寸：原厂运行时推荐 3104×2880（只记录在 `display_params.h`，Monado 按每眼视口推导推荐尺寸）。
- 链路模式（bypass 3552×3840@72 默认 / dpu 4160×2176@90）同上一轮，来自设备树【确认】；链路帧怎么分给两只眼仍是【推测】。

### 畸变：可选的 DDC 表

原厂用 DDC 查表做畸变（pampas / libmeshgen），表按入瞳位置（EPP）索引；没有眼动时退化为固定入瞳 (0, 0, 15 mm)（LDC）。驱动里**没有任何表数据**：

- `PICO_SWAN_DDC_DIR=<目录>`，目录里放 `left.yaml/left.bin/right.yaml/right.bin`（从**自己的设备**复制：系统默认表在 `/system/etc/pxrconfig/ddc/`，工厂标定版在 `/mnt/vendor/factory/current/pvr/mav0/ddc/`）。不设时无畸变，日志说明原因；表不可用（缺文件、大小不对、入瞳不在采样点上）时报错并退回无畸变，设备照常创建。
- 原厂旧的多项式参数（`sdk_lens_distortionCoefficients*` 等）公式和单位都不明，笔记也判断 swan 不用，所以**不作为回退**；没有表就是无畸变。
- 格式：
  - yaml 键和 bin 大小（`mesh_w × mesh_h × num_x × num_y × num_z × 4`、无文件头）【确认】；
  - 元素布局和含义【推测，依据是对本机系统默认表做的统计（只看汇总数字，没有复制数据）】：两个 u16 平面（先平面 0 再平面 1），每个平面按 `[z][y][行][x][列]` 排列（列 = mesh_width，最快）；网格均匀覆盖该眼的显示区域；平面 0 是水平方向的视线正切、平面 1 是垂直方向，值/65535 线性映射到 `[−tan(fov/2), +tan(fov/2)]`（yaml 的 fov 为 120°）；0xFFFF = 无效。平面 0 沿行增大、平面 1 沿列减小，即眼睛的水平方向沿网格的行（与面板转 90° 安装一致）。
  - 核对结果：按这个解释，固定入瞳那片网格的中心正切 ≈ (0, 0)，中心行覆盖 −47.27°..+47.32°、中心列 +42.65°..−43.15°，与原厂视锥 ±47.5°×±43° 吻合（隐藏测试 `[ddc-real]`）。
- 映射到 Monado：`compute_distortion(u, v)` 的 u 沿网格的行、v 沿列，双线性插值得正切，再按 FOV 换成眼缓冲 UV；周围有无效节点时输出图像外（黑）。三个颜色通道相同（原厂的色差表另放，本固件里没有）。符号/朝向用 `PICO_SWAN_DDC_TRANSPOSE` / `PICO_SWAN_DDC_FLIP_U` / `PICO_SWAN_DDC_FLIP_V` 切换，入瞳用 `PICO_SWAN_DDC_EPP=x,y,z`（mm，必须是采样点）。

### 数据源

| `PICO_SWAN_SOURCE` | 实现 | 用途 |
|---|---|---|
| `device`（默认） | pico-copro：`/dev/literpc*`、`/dev/lq`、`/dev/copro_sensor` | 真机 |
| `sim` | 同 `device`（只是名字不同），设备由 copro-sim 的 LD_PRELOAD 垫片伪造 | copro-sim |
| `synthetic` | `pc_lq_attach` 在内存里建 LiteQueue，生成线程按固定轨迹写 0x190 字节元素；读端走同一个 `pc_slam_reader_latest` 路径 | 无硬件测试 |

合成源轨迹：站立高度 1.6 m 附近绕圈 + 上下轻微起伏 + 绕 +Y 偏航 ±0.4 rad；按原厂语义写元素：status40 1、confidence 1、+0x60 偏移 0、pose2 = 上一次写入、线速度/线加速度/角速度/角加速度用解析导数；按原始坐标基写入（app→raw 逆变换）。Vivian 时钟 = 主机时钟 − 7 s，并通过 `pc_time_set_offset` 登记（`PICO_SWAN_SYNTH_NO_OFFSET=1` 可测偏移估计）。合成源可配置硬件 IPD（测试接口用），`restart` 只计数。

### builder 选择

`pico_swan` builder 只在 `PICO_SWAN_ENABLE=1` 或 `<pc_dev_root()>/lq`（默认 `/dev/lq`）存在时参与自动选择，排在 simulated 之前；参与时报告“确定能创建头显”。

### 环境变量

HMD 相关的变量在每次创建设备时读取（不缓存）；数据源相关的变量进程内只读一次。

| 变量 | 默认 | 含义 |
|---|---|---|
| `PICO_SWAN_ENABLE` | 0 | 强制让 builder 参与自动选择 |
| `PICO_SWAN_SOURCE` | `device` | `device` / `sim` / `synthetic` |
| `PICO_SWAN_NO_START` | 0 | 不发 setProperty/createDataChannel/START/STOP，只读队列（此时也不会自动重启） |
| `PICO_SWAN_TRK_MODE` / `PICO_SWAN_TRAVEL` | 3 / 0 | START 参数（原厂默认 3；1 推测为 3DoF） |
| `PICO_SWAN_BASIS` | `app` | `app` = 原厂给应用的坐标基；`raw` = 不换轴 |
| `PICO_SWAN_PREDICT` | `vendor` | `vendor` = 原厂预测算法；`monado` = Monado 自带估计 |
| `PICO_SWAN_RESTART_MS` | 10000 | 低置信度自动重启的等待时间；0 = 关闭 |
| `PICO_SWAN_TIMESYNC` | device 开，sim 关 | 是否启动 netlink 31 时间同步 |
| `PICO_SWAN_HOST_CLOCK` | device `qtimer`，sim `monotonic` | 元素主机时间戳的时钟 |
| `PICO_SWAN_TIME_OFFSET_NS` | 无 | 手动 Vivian→主机时钟偏移（主机 = Vivian + 偏移），此时不启动 netlink |
| `PICO_SWAN_DISPLAY_MODE` | `bypass` | `bypass`（3552×3840@72）或 `dpu`（4160×2176@90） |
| `PICO_SWAN_IPD_MM` | 63 | 软 IPD（毫米，限幅 50–80）；有硬件 IPD 时以硬件为准 |
| `PICO_SWAN_CANT_DEG` | 5 | 外倾角（调试用；正值 = 向外） |
| `PICO_SWAN_DDC_DIR` | 无 | DDC 表目录；不设 = 无畸变 |
| `PICO_SWAN_DDC_EPP` | `0,0,15` | 固定入瞳（mm） |
| `PICO_SWAN_DDC_TRANSPOSE` / `_FLIP_U` / `_FLIP_V` | 1 / 0 / 0 | DDC 网格朝向（推测，真机调试用） |
| `PICO_SWAN_IMU` | 0 | 打开 copro_sensor 读加速度计/陀螺仪（**会下发传感器配置**） |
| `PICO_SWAN_IMU_RATE` | 1000 | IMU 采样率（Hz；下发时换成传感器服务的单位 Hz×1024） |
| `PICO_SWAN_CONTROLLERS` / `PICO_SWAN_HANDS` / `PICO_SWAN_EYES` | 1 / 1 / 1 | 是否启动手柄 / 手势 / 眼动服务并创建对应设备（**真机上会多发 createDataChannel 和 START**） |
| `PICO_SWAN_HAND_FRAME` | `head` | 手势位姿的参考系：`head` = 相对头显（推测）；`world` = 已经在追踪空间里 |
| `PICO_SWAN_EYE_Z_FORWARD` | 1 | 眼动 “wcs” 的 z 轴是否朝前（推测） |
| `PICO_SWAN_EYE_POS_SCALE` | 0.001 | 眼位置到米的换算（推测单位是毫米） |
| `PICO_SWAN_EYE_MODE` / `PICO_SWAN_EYE_TIMEOUT_MS` | 0 / 0 | 眼动 START 的两个参数（原厂取值未知） |
| `PICO_SWAN_SIM_CLOCK` | `off` | 模拟时钟：`frame` 按帧推进，`realtime` 只开端口回答 INFO。后端没有对应的时钟时驱动拒绝创建。见“模拟时钟”一节 |
| `PICO_SWAN_SIM_CLOCK_SOCKET` | `$XDG_RUNTIME_DIR/pico_swan_simclock` | 帧时钟端口的 unix 套接字路径 |
| `PICO_SWAN_SIM_LOG_DIR` | — | 按帧推进时把 `drv_imu.jsonl` 和 `drv_events.jsonl` 写到这个目录 |
| `PICO_SWAN_SIM_IMU_WAIT_MS` | `5000` | 按帧推进并开了 IMU 时，每次推进后最多等这么久（墙钟时间）读齐这一帧的 IMU 样本；等不到在 `drv_events.jsonl` 里记 `imu_incomplete`。`0` = 不等 |
| `PICO_SWAN_SYNTH_FRAMES` / `PICO_SWAN_SYNTH_FRAME_NS` | 0 / 13888889 | 合成源在 `PICO_SWAN_SIM_CLOCK=frame` 时的帧数（0 = 不限）和帧间隔 |
| `PICO_SWAN_SYNTH_RATE` | 500 | 合成源生成频率（Hz） |
| `PICO_SWAN_SYNTH_NO_OFFSET` | 0 | 合成源不登记时钟偏移 |
| `PICO_SWAN_LOG` | info | 驱动日志级别 |
| `PICO_COPRO_DEV` / `PICO_COPRO_SYSFS` / `PICO_COPRO_DEBUG` | — | pico-copro 自身的设备路径覆盖和调试日志 |

已删除：`PICO_SWAN_MIN_CONFIDENCE`（改为原厂的布尔规则）、`PICO_SWAN_DEVICE_MOTION`（设备速度现在是默认的原厂预测）。

### 模拟时钟（只用于模拟后端）

回放一段录制时，模拟后端（copro-sim 加 `COPRO_SIM_REPLAY`，或 QEMU 里的 Vivian 模型；M4 起两个后端上同一段录制 8 条流逐条相同，见 [simulator/](../../simulator/README.md)）自己不走时间，等 AP 侧说“下一帧”。接口和约定写在 [`../../simulator/docs/backend-replay.md`](../../simulator/docs/backend-replay.md)，这里只说驱动一侧。真机上不设置 `PICO_SWAN_SIM_CLOCK`，下面这些都不存在。

- **命令**：借用原厂 RPC 头发给 `brpc_tracking_svr`，算法 id `0x7f505301`（原厂不用），INFO / STEP / OUTPUT 三条。不是原厂接口。客户端在驱动自己的 `pico_swan_simproto.c`（`pswan_sim_*`），经 pico-copro 的通用服务调用发出，pico-copro 本身没有为它改动。
- **`PICO_SWAN_SIM_CLOCK=frame`**：不起读取线程。`pico_swan_hmd_sim_step()` 向后端发 STEP，然后在同一个调用里把 `SlamDataQueue`、手柄、按键、手势、眼动队列各读一遍。之后所有设备返回这一帧的数据：
  - 头部和手柄不做预测（等价于预测时刻为 0），不走 Monado 预测模式；
  - 手柄、手势、眼动不按墙上时钟判过期（平时是 500 ms）；手柄未追踪（全 0 结果）立即报未追踪；
  - 元素时间戳直接当时钟用：跟踪状态机的低置信度计时也用它，所以重启发生在哪一帧是确定的；
  - IPD 在每次推进时读一次。
- **帧时钟端口**（`pico_swan_simclock.c`）：unix 流式套接字，一行一个请求，`info` 和 `step [n]`。谁拥有帧谁发 `step`，现在是 `psl-room-app`。
- **`PICO_SWAN_SIM_CLOCK=realtime`**：后端跟着时钟放录制，驱动和真机上一样工作。端口上的第一个 `step` 让后端开始计时；`info` 给出模拟时间 0 在 `CLOCK_MONOTONIC` 上的位置。
- **震动**：`set_output` 收到 PICO 4 的震动输出时用 OUTPUT 告诉后端（幅度、时长、频率），后端记进日志。真机上照旧丢弃。
- **IMU**：`PICO_SWAN_IMU=1` 时每次推进把传感器环形缓冲里新的事件全读出来。copro-sim 现在有 `/dev/copro_sensor`（垫片也认这个节点；它的配置 ioctl `0x40016d08` 编码的参数长度是 1，实际是 32 字节的结构，垫片按 32 字节传）。
- **观察日志**：再设 `PICO_SWAN_SIM_LOG_DIR=<目录>`，驱动写 `drv_imu.jsonl`（读到的加速度计 / 陀螺仪事件）和 `drv_events.jsonl`（手柄找到 / 丢失、置信度变低 / 恢复、追踪重启、瞳距变化、震动），每行带模拟时间和帧号。
- **瞳距**：模拟后端随 STEP 的应答报告硬件瞳距（微米），驱动照硬件瞳距处理（夹在 50–80 mm）。真机的硬件瞳距来自头显 MCU，那条路仍然没有。
- **手柄断连**：模拟器的 `SimCtrlInput` 元素多了一个标志（+0x24 位 0）。置位时这个手柄的输入全部变成不活动。
- **合成源**也能按帧推进（`PICO_SWAN_SOURCE=synthetic PICO_SWAN_SIM_CLOCK=frame`），每步写出固定轨迹在该帧时刻的值，单元测试用它。

单元测试 “frame-stepped simulation clock” 检查：推进前什么都不追踪；推进一帧后等 700 ms、换不同的查询时刻，返回值逐个相同；两个驱动实例以不同节奏推进得到相同数据；录制结束后不再变化；套接字协议；震动请求到达后端。

本轮顺带修了一个旧问题：手势和眼动设备没有实现 `begin_feature` / `end_feature`，OpenXR 应用一用手势追踪或眼动，`monado-service` 就会因空指针崩溃（之前的冒烟测试没有真正的 OpenXR 客户端，所以没碰到）。现在三种设备都接受这两个调用。

### 手柄、手势、眼动（services-notes）

每类服务和原厂代理一样，各用一条 LiteRPC 连接和自己的 algo id：connectServer → 对该服务的队列发 createDataChannel → START；销毁时 STOP。
哪一类启动失败，驱动只打一条警告并跳过那一类设备，头显不受影响。`PICO_SWAN_CONTROLLERS` / `PICO_SWAN_HANDS` / `PICO_SWAN_EYES` 设 0 可以分别关掉。

```
读线程（头显设备持有数据源）每 1 ms：
  ConDataQueue  最新一条 → 左右各一个 algo_result_t → 时间戳换到 CLOCK_MONOTONIC → 手柄设备
  SimCtrlInput  逐条     → 按键 / 摇杆 → 手柄设备（只有模拟器和合成源有这个队列；`device` 源只在设了
                           `PICO_SWAN_SIM_CLOCK` 时才打开它，即后端是回放录制的 Vivian 模型时，真机上不打开）
  HandDataQueue 逐条     → 取采样时刻的头部位姿，把 26 个关节合成到追踪空间 → 手势设备
  EyeDataQueue  最新一条 → 头显坐标系下的注视位姿 → 眼动设备（查询时再乘当时的头部位姿）
```

设备之间的关系：手柄 / 手势 / 眼动设备向头显设备登记，头显先销毁或它们先销毁都可以（有测试）。超过 0.5 s 没有新数据就报“未追踪”。

| 类别 | 做到哪一步 | 依据 | 仍是推测 |
|---|---|---|---|
| 手柄位姿 | 左右设备，`XRT_DEVICE_PICO4_CONTROLLER`，grip / aim 位姿；预测用头部的插值 / 外推和换轴，不加头部偏移和颈部模型；confidence==1 才算位置有效 | 元素 = 0x20 头 + 左右两个 `algo_result_t`【确】 | `algo_result_t` 内部的 pose2 / 速度布局和头部相同；置信度规则和头部相同；追踪到的是 grip 位姿（aim 现在和 grip 相同，偏移未知）；START 参数 (0, 0)；Space Pro 手柄的按键是否与 PICO 4 配置一致 |
| 手柄按键 / 摇杆 | 设备有全套 PICO 4 输入（X/Y/A/B/菜单/系统键、扳机、握键、摇杆及触摸）和到 simple controller 的绑定；数据只来自模拟器队列 `SimCtrlInput` 或合成源 | 原厂从自己的手柄服务（StationSDK / SPIController，经 AIDL）拿按键，不走 Vivian【确：追踪服务库里没有按键路径】 | 真机来源完全未逆向。`SimCtrlInput` 是模拟器自己定的格式，**不是原厂格式** |
| 手柄震动、电量 | 震动请求接受后丢弃；电量只有模拟输入时才有 | 同上 | 同上 |
| 手势 | 左右设备，`XRT_INPUT_HT_UNOBSTRUCTED_LEFT/RIGHT`，26 个关节 + 手腕位姿；tracked 位为 0 时不激活 | `HandState` 0x1328 字节、tracked / click 位、时间戳、aim / grip 位姿【确】；26 个关节在 +0x38、步长 0x28，四元数 x y z w 在前、位置在后（来自原厂客户端库换坐标系的函数，它正好处理 +0x10 一个、+0x38 起 26 个、+0x45c 一个、+0xac0 起 8 个位姿） | 关节顺序 = OpenXR 顺序；位姿相对头显（原厂客户端拿它们去乘头部位姿），轴向按 app 坐标基（x 右、y 上、−z 前）；type 0 = 左手；关节半径（位姿后面 12 字节含义未知，驱动用固定的典型值）；START 参数 |
| 眼动 | 一个设备，`XRT_INPUT_GENERIC_EYE_GAZE_POSE`：−Z 沿合成注视方向，原点 = 合成眼位置 | `et_result_v2_t` 的字段偏移【确】 | “wcs” = 固定在头显上、x 右 y 上 **+z 向前**（`PICO_SWAN_EYE_Z_FORWARD=0` 改成 −z 向前）；眼位置单位毫米（`PICO_SWAN_EYE_POS_SCALE`）；START 的 mode / timeout 取值（默认 0 / 0）；注视方向是否要先做眼动标定 |
| 键盘 | **不做设备** | 队列元素和手柄同构【确】 | — |
| tracker | **不做设备** | `six_dof` + 序列号【确】 | — |

键盘和 tracker 不做设备的原因：

- 键盘：Monado 没有“被追踪的键盘”这种设备或 OpenXR 路径可以对应；两个 `algo_result_t` 各是什么也只是推测；它的数据通道号 0x100c 和头部追踪已经创建的 `SlamLuxData` 相同，在真机上再建一次会不会冲突还不清楚；另外要先下发标定数据（0xd001），内容未知。
- tracker：Vivian 要先收到连接事件和序列号（0xa005）、模式（0xa003）和标定（0xa004）才会输出，这些来自原厂的配对链路（底座 / StationSDK），Linux 上没有；`algo_result_tracker` 的 0x70–0x140 和 12 条骨骼数据的内部布局未知；全身追踪还需要原厂的姿态 AI。只暴露一个位姿、又没法配对的设备没有用处。
- 两者在 pico-copro 里都有命令封装和队列解析，copro-sim 能回放，`copro-cli tracker|keyboard` 能读出来，之后要接时不用再改库。

## 构建与测试

本地默认不用 Docker（2026-12-14 起）。`psl monado test` 在 Builder VM 的 SDK 根里原样运行 `docker/` 下的脚本。
SDK 根是 Arch Linux ARM，gcc 16。挂载点和 `docker/run.sh` 相同：

- `/src/monado-pico`、`/src/pico-copro`：只读。
- `/build`：虚拟机缓存盘上留着的目录 `monado-pico-build`，相当于原来的命名卷。第二次起增量编译。

前提：`psl builder init` 过一次；`monado/` 已由 `apply-patch.sh` 克隆并打好补丁。克隆要联网，用宿主上的 git，不用 Docker。
在仓库根目录运行：

```bash
tools/workspace.py psl monado test           # build.sh（cmake + ninja + ctest）+ run-tests.sh（两种配置）
tools/workspace.py psl monado test --sim     # 再跑 run-sim.sh：[sim] 隐藏测试 + sim 源的 monado-service
tools/workspace.py psl monado test --service # 再跑 run-service.sh：合成源的 monado-service 冒烟
tools/workspace.py psl monado test --asan    # 再跑 run-asan.sh（ASan + UBSan）
tools/workspace.py psl monado test --copro   # 再跑 run-copro-sim.sh（pico-copro 的检查）
tools/workspace.py psl monado test --all     # 以上全部
tools/workspace.py psl monado test --ddc <ddc 目录>   # 加 [ddc-real]：只读挂到 /ddc，只打印汇总数字
```

`--clean` 先清空构建目录，`--no-build` 不重新构建，`--jobs N` 改 ninja 的并行数。
默认按虚拟机内存定并行数：4 CPU、4096 MB 时是 `-j2`。`-j4` 会在 Eigen 的文件上被 OOM 杀掉（实测）。
`--ddc` 给的目录在 WORK 之外，运行期间会临时复制到 `builder/jobs/` 里，结束后删掉。

和 Docker 路径的差别：

- 编译器是 gcc 16，Docker 镜像是 Debian 的 gcc 12。
- SDK 根没有 clang，垫片 `shim.so` 用 gcc 编（脚本里 `SHIM_CC` 自动退到 gcc；devtools 的 psl-copro-sim 包也这样编）。
- monado-service 的 null 合成器要 Vulkan 驱动。SDK 根建在阶段 A 的 rootfs 上，rootfs 里本来就有 `vulkan-swrast`（Mesa 26.3.1 的 lavapipe）
  和 `vulkan-icd-loader`，所以 SDK 根里也有，设备名 `llvmpipe (LLVM 23.1.5, 128 bits)`。SDK 的锁不用改。
  12-14 早些时候以为 SDK 根里没有，`--sim` 先只跑了 `[sim]`；当天查清后两部分都跑。

各脚本不用 Docker 的做法：

| 脚本 | 做法 |
|---|---|
| `build.sh`、`run-tests.sh` | `psl monado test` |
| `run-asan.sh` | `psl monado test --asan` |
| `run-copro-sim.sh` | `psl monado test --copro` |
| `run-sim.sh` | `psl monado test --sim`：`[sim]` 隐藏测试 + sim 源的 monado-service 跑 6 秒（和 CI 的 `monado-ci.sh sim` 相同） |
| `run-service.sh` | `psl monado test --service`：合成源的 monado-service 冒烟（`monado-cli probe`、`monado-ctl`、SIGINT 后正常退出；CI 的 `monado-ci.sh service`） |
| `rebuild.sh` | 不需要单独的做法：`psl monado test` 本身就是增量的。要只编一个目标时：`psl builder sdk-run --root --no-caches -v <WORK>/monado-pico:/src/monado-pico:ro -v <WORK>/pico-copro:/src/pico-copro:ro -v monado-pico-build:/build:vol -w /build -e NINJA_JOBS=2 -- sh /src/monado-pico/docker/rebuild.sh`（实测约 9 秒，含虚拟机开关机） |

`psl test all` 里有一步 `monado-pico`（`psl monado test --sim`，含 sim 源的 monado-service）。没有 `monado/` 工作树时这一步记为跳过。

M4 的 `simulator/tests/run.sh` 也用这个构建目录：默认经 `psl monado replay` 在同一个 SDK 根里跑（见 [simulator/README.md](../../simulator/README.md)），
`PSL_SIM_RUNNER=docker` 才走 `docker/run.sh`。

不用 Docker 的实测（2026-12-14，Apple M4，Builder VM 4 CPU、4096 MB，`-j2`；`docker` 换成只记录、返回失败的替身，
`DOCKER_HOST` 指向不存在的套接字，Docker 调用 0 次）：

| 运行 | 用时 | 结果 |
|---|---|---|
| `psl monado test --all --clean`（从零编 Monado 510 个目标） | 173 秒（含虚拟机开关机）：build 102、tests 7、sim 2、asan 51、copro 3 | ctest 23/23；默认 2423 个断言、monado+dpu 2405 个（各 34 个用例）；`[sim]` 413 个断言（2 个用例）；ASan + UBSan 下同样三组无报告；pico-copro `make check` 232 项（普通和 ASan/UBSan 各一遍），copro-cli 五个服务都读到数据 |
| `psl monado test --sim`（接着上一次的构建） | 31 秒（`psl test all` 里的 `monado-pico` 一步；含虚拟机开关机，SDK 根里 22 秒） | ctest 23/23；2423 / 2405 个断言；`[sim]` 413 个（这次不跑 ASan、copro；这时 sim 步骤还不起 monado-service） |
| `psl monado test --sim --service`（增量，monado-service 补上之后） | 63 秒（含虚拟机开关机）：build 13、tests 8、sim 18、service 16 | ctest 23/23；2423 / 2405 个断言；`[sim]` 413 个；sim 源和合成源的 monado-service 都是 `service still running after 6s: OK`、`service exited after SIGINT`，Vulkan 设备 `llvmpipe` |

同一天用现有的 `monado-pico-build` 镜像做了一次 Docker 对照（`docker run --rm`，只用绑定挂载，构建目录是临时目录，不用命名卷）：`build.sh` + `run-tests.sh` + `run-sim.sh` 共 82 秒，ctest 23/23，2423 / 2405 个断言（各 34 个用例），`[sim]` 413 个，sim 源的 monado-service 冒烟通过。两边的数字相同，也和本文件开头的状态表相同。两边编进去的其它驱动略有不同（Docker 镜像有 hidapi，多 psvr、xreal_air；SDK 根多 vive），和 pico_swan 无关。`[ddc-real]` 要用户自己的 DDC 表，这次没有跑。

### Docker（可选）

CI（`.github/scripts/monado-ci.sh`）用同一批脚本。本地也还能用，但不是必需的。

前提：Docker Desktop（arm64）。本机 docker 一律用一个只含 `{}` 的 `config.json` 的 `DOCKER_CONFIG`，避免 macOS 钥匙串弹窗（`docker/run.sh` 未设置时会自动建临时目录）。

```bash
cd ../pico-space-linux-build.nosync/work/monado-pico   # 从仓库根出发；构建副本见 docs/workspace.md
export DOCKER_CONFIG=$(mktemp -d) && echo '{}' > "$DOCKER_CONFIG/config.json"
```

```bash
docker build --platform linux/arm64 -t monado-pico-build docker/
```

编译 + ctest（首次 3–5 分钟，之后增量几秒；pico-copro 从 `work/pico-copro` 复制到容器内，原目录不改）：

```bash
docker/run.sh sh /src/monado-pico/docker/build.sh
```

两种配置各跑一遍驱动测试（看断言数）：

```bash
docker/run.sh sh /src/monado-pico/docker/run-tests.sh
```

另外用自己设备的 DDC 表核对格式（只读挂载，只打印汇总数字）：

```bash
EXTRA_DOCKER_ARGS="-v <ddc 目录>:/ddc:ro" docker/run.sh sh /src/monado-pico/docker/run-tests.sh
```

用合成数据源启动 `monado-service`（null 合成器，无显示，默认运行 6 秒）：

```bash
docker/run.sh sh /src/monado-pico/docker/run-service.sh 6
```

预期输出包含 `Selected pico_swan because it was certain it could create a head`、`created with synthetic source: ... FOV 95.0x86.0 deg, cant 5.0 deg, IPD 63.0 mm (soft), prediction vendor ...`、
`monado-ctl` 列出 `"PICO Space Pro (synthetic)"`、`service still running after 6s: OK`、`service exited after SIGINT`。
加 `EXTRA_DOCKER_ARGS="-v <ddc 目录>:/ddc:ro -e PICO_SWAN_DDC_DIR=/ddc"` 时还会看到 `EXPERIMENTAL DDC distortion from /ddc: 51x51 mesh at EPP (0, 0, 15) mm (index 8,9,11)`。

注意：`monado-service` 会对 stdin 做 epoll，后台运行时 stdin 不能是 `/dev/null`（脚本里接了一个管道）。

### 日志（`logs/`）

下表是 2026-12-11 入库的日志，数字是当时的（单测 1993 / 1975 个断言）。2026-12-12 加了模拟时钟和观察日志之后重跑的结果见本文件开头的状态表；pico-copro 没有改动，仍是 232 项。新日志在构建副本里（`monado-pico/logs/2026-12-12/` 和 `simulator/out/`），没有入库。

| 文件 | 内容 |
|---|---|
| `build-ctest.log` | 构建 + ctest 23/23 |
| `unit-tests.log` | 默认 1993 个断言、monado+dpu 1975 个、`[ddc-real]` 27 个（含左右眼汇总数字） |
| `asan-ubsan.log` | ASan + UBSan 下同样三组加 `[sim]`，无报告 |
| `sim-test-and-service.log` | copro-sim：`[sim]` 413 个断言、sim 源的 `monado-service`（6 个设备）、模拟器记录 |
| `pico-copro-sim.log` | pico-copro `make check` 232 项（普通 + ASan/UBSan）；`copro-cli` 从 copro-sim 读手柄 / 手势 / tracker / 眼动 / 键盘 |
| `service-synthetic.log` | 合成源 `monado-service` 冒烟（6 个设备） |
| `service-synthetic-ddc.log` | 合成源 + 真实 DDC 表的 `monado-service` 冒烟 |

## 用 copro-sim 测试

copro-sim（原版在 `work/pico-copro/difftest/`，那一份只用于和原厂库做差分，保持不动）用 LD_PRELOAD 垫片 `shim.so` 把 `/dev/literpc*`、`/dev/lq` 转到模拟器，
模拟名字服务、`brpc_tracking_svr`、`brpc_eye_tracking_svr`（cmd 0x23 会建队列）和驱动状态页。
驱动这边不用改：`sim` 源就是真机源。

原版 copro-sim 的 `produce` 只写测试图案，不是位姿，所以 `sim/sim.c` 是加了数据生成器的副本：

| 增加 | 说明 |
|---|---|
| `COPRO_SIM_POSE_HZ` | 收到 START（0x0a）后按此频率写位姿，STOP（0x0b）后停；0 = 关（默认，和原版行为一致） |
| `COPRO_SIM_POSE_OFFSET_NS` | Vivian 时钟 = CLOCK_MONOTONIC − 偏移（默认 7 s） |
| simctl `pose <queue> <n>` | 立即写 n 个位姿（间隔 2 ms，最后一个为当前时刻） |
| 其它服务 | 按 algo id 记录各服务的 START / STOP：0x00200003 手柄、0x00200004 手势（还要收到 DOFAE 开始 0x9002）、0x00200006 tracker、0x00200007 眼动、0x0020000a 键盘；启动后按 `COPRO_SIM_POSE_HZ` 写对应队列 |
| `brpc_eye_tracking_svr` | 名字服务能查到（地址 0x407）；cmd 0x24 key 3 回 94 字节的“镜片信息”（内容是编的，格式未知） |
| `SimCtrlInput` 队列 | **模拟器自己定的**手柄按键 / 摇杆队列（真机没有），手柄服务 START 时创建 |

各队列的元素大小（真机上没看到，模拟器取“0x20 头 + 已知结构”的最小值）：`ConDataQueue` / `KeyboardDataQueue` 0x300、`HandDataQueue` 0x1348、`TrackerDataQueue` 0x1a8、`TrackerBonesQueue` 0xa40、`EyeDataQueue` 0x480、`EppDataQueue` 0xb8。
驱动和 pico-copro 的读取端接受任何不小于这个值的大小（Vivian 侧的队列库会把槽位向上取整到 64 字节，所以真机上多半更大）。
模拟器里手柄默认“已连接”：不需要先收到连接事件就输出位姿，这一点和真机不同。

位姿轨迹与合成源 `pswan_synth_trajectory` 相同，元素按原厂语义写（status40 1、confidence 1、pose2 = 上一个元素、+0xe0/+0xf8/+0x110/+0x128 写线速度、线加速度、角速度、角加速度），**按原始队列坐标基写入**；每次 START 时清掉“上一帧”，避免重启后 pose2 指向很久以前。
测试里**不**登记时钟偏移，驱动走“最小延迟估计偏移”的路径。

一键运行（需要先跑过 `docker/build.sh`）：

```bash
docker/run.sh sh /src/monado-pico/docker/run-sim.sh
```

`run-sim.sh` 做的事：

1. 编译：`gcc -O2 -o copro-sim sim.c -lm`；`clang -DTARGET_GLIBC -O2 -nostdinc -ffreestanding -fno-stack-protector -fPIC -shared -o shim.so shim.c -ldl`
2. `COPRO_SIM_POSE_HZ=500 copro-sim /tmp/simdir /tmp/sim.transcript &`，等 `/tmp/simdir/ready`
3. 环境：`LD_PRELOAD=shim.so COPRO_SIM_DIR=/tmp/simdir PICO_COPRO_SYSFS=/tmp/simdir/sysfs/ PICO_SWAN_SOURCE=sim PICO_SWAN_ENABLE=1`
4. `tests_pico_swan "[sim]"`：两个隐藏用例（ctest 不跑）。头显：建 HMD → 等 300 ms → 5 轮，每轮对当前时刻和 +20 ms 各查一次，与真值比较（位置/四元数误差 < 0.01）→ 销毁。其它设备：建全部 6 个设备 → 4 轮，手柄位姿（当前和 +10 ms）、扳机 / 握键 / 摇杆 / 按键 / 电量、手势关节、注视方向都与模拟器的运动公式比较（误差 < 0.012）
5. `run-service.sh 6`：probe、`monado-service`、`monado-ctl`、SIGINT 退出
6. 打印模拟器记录里和追踪相关的行

2026-12-11 结果：

- 测试：`All tests passed (413 assertions in 2 test cases)`，日志里有 “first confident pose after tracking start”。
- 服务：`monado-service` 选中 `pico_swan`（sim 源），角色里有 head、left、right、eyes 和左右 hand tracking，`monado-ctl` 列出 6 个设备，SIGINT 后正常退出。
- 模拟器记录：头部每次都是 setPropertyData(`ro.pxr.externalfunc`) → 4 次 createDataChannel（0x9002/0x9006/0x9005/0x9004）→ START(3,0)；然后手柄 createDataChannel(0x9201) → START，手势 createDataChannel(0x9101) → START → 0x9002，眼动连 `brpc_eye_tracking_svr`、createDataChannel(0x9401、0x9402) → START；退出时每个服务都有 STOP，START 和 STOP 成对。

说明：

- builder 是靠 `PICO_SWAN_ENABLE=1` 参与选择的，因为 shim 不拦截 `access("/dev/lq")`。
- 要测 IMU 路径，还需要 copro-sim 模拟 `/dev/copro_sensor`，目前没有。
- 也可以手动设 `PICO_SWAN_TIME_OFFSET_NS=7000000000` 测“已知偏移”的路径。

## 原厂行为核对（本轮反汇编，结果补充 research/reverse-engineering/ 笔记）

为了把预测和时钟做成与原厂一致，本轮用 `llvm-objdump` 核对了几个函数（反汇编只放在临时目录，没有进仓库）。和现有笔记有出入或笔记没写到的地方：

| 函数 | 结论 |
|---|---|
| libSlamTools `getAlgoPredictResult`（0x1290） | 目标时刻夹到 `[pose2.ts, pose2.ts + 0.045 s]`（常量 0x910 = 0.045）；插值分母 ≤ 1e-4 s（0x8f8）时系数取 0；slerp 退化阈值是 `|dot| ≥ 0x3fefffffffffffe`（≈1−2.2e−16，不是笔记里的 0.9999999）；dot < 0 时只把第二个系数取负；外推时 `v += a·dt`；`|ω| ≤ 0.001`（0x928）不转；增量四元数右乘 `q ⊗ Δq`（掩码 0x960 = (−0, +0)），**角速度是机体系** |
| 同上，头部偏移 | 在输出段里做，用的是**换轴后**的位置和四元数（偏移向量在 app 坐标系）：status40==1 加 `R(q)·(+0x60)`；==0 加 `R(q)·(0, 0.075, −0.0805)`（常量 0x940/0x948、0x908）再减 (0, 0.075, 0)；其它值位置置 0。t == 0、插值、外推三种情况都执行。`tracking-runtime-notes.md` §3.4 说“加在换轴之前的原始坐标里”，与反汇编不符（在原始坐标里等价于偏移 (oy, −ox, oz)）。驱动按反汇编实现，测试里也写了两种读法结果不同 |
| libtrackingclient `update_qtimer_to_realtime_offset`（0x3c688） | 每次尝试都先存 `offset = BOOTTIME − q0`（取第一次读的 QTimer），`q1 − q0 ≤ 10 µs` 才停；20 次都不满足时保留最后一次；更新时间戳无论成败都写 |
| libtrackingclient `normalizePredictTime`（0x4aec8） | `t == 0` 返回 0；`|t − now| ≤ 499 999 999` 保留，否则 0 |
| libtrackingclient `findSlot`（0x4b000） | `t == 0` 或 `t ≥ now`：最新槽；过去的时刻：按“1 ms 一槽”估算后在 500 槽环里往前后找时间最近的槽（差 < 1 ms 就停）。驱动保留 512 帧历史，二分找最近帧 |

手势关节布局的依据（2026-12-11）：`libpico_hand_tracking.client.so` 的 `getHandStateNewAxis` 把一个手部状态换到新坐标系，它依次处理 +0x10 处一个位姿、+0x38 起步长 0x28 的 26 个位姿、+0x45c 处一个位姿、+0xac0 起步长 0x1c 的 8 个位姿（其中 +0xb30、+0xb84 就是笔记里的 aim 和 grip surface）。每个位姿是 4 个 float 的四元数（w 在最后）加 3 个 float 的位置。函数的输入是两个头部位姿（double，位置在 +8，四元数 w x y z 在 +0x20），所有位姿都被乘上由它们组成的矩阵，所以推测手部位姿是相对头显的。队列里的 `HandState_alg` 和客户端的 `HandState` 是同一个布局这一点，依据是已知偏移（0x45c、0xb30、0xb84）都对得上。

DDC 元素布局的统计依据：在 u16 粒度上，前半个文件沿步长 867（= 51×17）变化大、沿步长 1 变化小，后半个文件相反；步长 44217（= 51×17×51）在每 19 个一组的边界上跳变（y 有 19 个采样）→ 两个平面、每平面 `[z][y][行][x][列]`。

## 真机运行（之后）

前提同 pico-copro README（原厂内核模块已加载、Vivian 已启动、root）。建议顺序：

1. 先用 `copro-cli pose 50 --no-start` 确认队列和位姿格式；
2. `PICO_SWAN_ENABLE=1 PICO_SWAN_NO_START=1 monado-cli probe`（只读）；
3. 去掉 `PICO_SWAN_NO_START`，确认 START/STOP；静止和转头各录一段，核对换轴和角速度坐标系；
4. 再试 `PICO_SWAN_IMU=1`、`PICO_SWAN_DDC_DIR`；
5. 手柄 / 手势 / 眼动：头几步先设 `PICO_SWAN_CONTROLLERS=0 PICO_SWAN_HANDS=0 PICO_SWAN_EYES=0`，只测头显。之后一类一类打开，先用 `copro-cli controller|hand|eye 5 --no-start` 在原厂系统运行时只读队列，核对元素大小和内容。
真机上还需要真正的显示输出（main 合成器 + 正确的链路布局），这部分等显示调研结果。

## 已知限制：仍是推测、或要真机才能确认的项

显示：
- 外倾 5° 的方向和符号（按笔记取“向外、绕竖轴”，左眼 +5°）；95°×86° 视锥是否定义在外倾后的坐标系里。
- bypass 模式下链路帧怎么分给两只眼（驱动假设左右并排、每眼 1776×3840）；面板转 90° 安装后视图是否需要旋转（目前视图不旋转）。
- dpu 模式需要 DFS 注视点压缩和每帧元数据，本目录的补丁里没有，画面不会正常。合成器的 `monado-pico` 包在这份驱动之上加了实验格式的 DFS 编码
  （`dfs-encode.patch`，见 [compositor/docs/07-dfs-encode.md](../../compositor/docs/07-dfs-encode.md)），只在模拟环境里验证过（M2），真机上仍不保证正常。
- DT 里的 92×46 mm 只是 DSI 链路“虚拟面板”的尺寸。
- 硬件 IPD 的读取链路（GD32 MCU ↔ HMDService）未逆向，真机上只能用软 IPD；IPD 变化是否也改变 DDC 查表的入瞳 x 也不清楚。
- DDC：元素布局、u16 → 正切的线性映射（/65535）、正负号和网格相对帧缓冲的朝向都是推测（虽然与视锥对得上）；网格覆盖的是整块面板还是链路图像、与 DFS 怎么组合都不清楚；没有色差数据；只用固定入瞳 (0,0,15)，不跟眼动。
- 原厂旧多项式畸变参数的公式不明，没有实现。

追踪：
- 原始队列坐标与 app 坐标之间的 (x,y,z)→(−y,x,z) 是否就是 Linux 上该用的约定（原厂给应用前还会再做复位/原点偏移 `getResetResult`，驱动没做，由 Monado 的空间处理）。
- six_dof +0x60 偏移的含义（推断为头部中心杠杆臂）和坐标系；颈部模型在 status40==0 时才用，真机上 status40 的实际取值分布未知。
- +0x128 是否为角加速度（只被原厂复制和换轴，预测不用）。
- `restartTracking()` 的确切 RPC 序列（驱动用 STOP → setProperty → START）。
- error_type 各位、warning flag 各位、tracking_state = 1 的官方含义。
- 预测在 Linux 上算法等价，但浮点运算顺序和编译器融合乘加可能导致末位不同。

时钟：
- QTimer↔MONOTONIC 每 60 s 才重采：CLOCK_MONOTONIC 被 NTP 调速时，两次重采之间可能累积毫秒级误差（原厂映射到 BOOTTIME 也有同样的问题）。
- 挂起/恢复只能通过 BOOTTIME−MONOTONIC 的跳变发现（阈值 1 ms），真机上要实测；容器里只有模拟时钟测试。
- 没有 time_sync 时的偏移估计没有漂移处理。

手柄：
- **按键、摇杆、震动、电量在真机上没有数据来源**：原厂从自己的手柄服务拿，这条链路没逆向。真机上手柄设备只有位姿，输入全部是“未激活”。
- **Vivian 要先收到手柄连接事件（0x7003）和标定（0x7007）才会追踪手柄**，内容来自原厂手柄服务（`spi_event_connect_t`、`ControllerCalibState`、`controller_alg_info_t` 只知道大小）。驱动现在只发 createDataChannel 和 START，真机上多半拿不到有效位姿。
- 手柄 `algo_result_t` 内部（pose2、速度、加速度、角速度的偏移，confidence 的含义）按头部的布局处理，是推测。
- grip 和 aim 现在是同一个位姿；真机上追踪点相对握持位置的偏移未知。
- 用的是 PICO 4 手柄的交互配置，Space Pro 手柄的实际按键没有核对。
- 各服务 START 的两个参数（手柄、手势 0/0；眼动 mode/timeout 0/0）是推测。

手势：
- 26 个关节的顺序（按 OpenXR 顺序用）、位姿相对头显且轴向为 app 坐标基、type 0 = 左手，都是推测；关节半径用固定值。
- 没有用原厂的 aim / pinch 数据做手势交互配置（`ext/hand_interaction`），只提供关节。
- 没有预测：返回最新一帧。
- 原厂另有一条不经 Vivian 的 AP 侧手势算法（`hand_tracking_ap`），哪一条是实际在用的不清楚。
- Vivian → AP 的标定状态回调（0x2601）收不到：回调怎么注册到连接上还不知道。

眼动：
- “wcs” 的轴向、原点和单位，START 的 mode / timeout，都是推测；每只眼的开合度和单眼注视的偏移没解出来，只用合成注视方向。
- 眼动标定流程（0xc001、回调 0x2401–0x2404）没有做；没有把眼动测到的 IPD 用到显示上（单位未知）。

其它：
- IMU：轴向、单位（rad/s）未核对；加速度计未使用；合成源没有 IMU；copro-sim 不模拟 `/dev/copro_sensor`。
- 读线程 1 ms 轮询（LiteQueue 的通知机制未知）。
- 各队列元素的真实大小没见过；读取端只要求不小于已知结构。
- 键盘和 tracker 没有设备（见“手柄、手势、眼动”一节）。
