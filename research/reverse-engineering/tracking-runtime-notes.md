# 头部追踪运行时行为：置信度规则、时钟、坐标变换覆盖面（仅本地，不发布）

接续 `tracking-notes.md`、`tracking-gaps-notes.md`。**【确认】** = 反汇编直接读出；**【推断】** = 未逐条验证。
新反汇编：`track/t_updshm2.s`（updateShareMemory）、`track/tc_ghtd.s`、`track/tc_build.s`、`track/{pts,tc,libpvrserviceclient}_all.s`。
原厂运行时 `product/priv-app/XRRuntime/XRRuntime.apk` 的 so 已解到 `/Volumes/psl-casefs/6.3.1-b19307/apk/XRRuntime/lib/`；
`com.pico.spatial.runtime_service.apex` 解到 `/Volumes/psl-casefs/6.3.1-b19307/apex/runtime_service/root/`（只是 spatial 引擎，OpenXR 的客户端，
不是运行时；`vendor/etc/openxr/1/active_runtime.json` 指向 `libopenxr_forwardloader.so`，真正的运行时/合成器是 XRRuntime.apk 里的
`libpxrruntime.so` / `libpxrcompositor.so`，看起来是 Monado 派生的——有 "Time_state_monotonic_to_ts_ns" 字样）。

---

## 1. 置信度与追踪状态

### 1.1 取值范围【确认】

原厂代码里 `six_dof.status40`（+0x40）和 `confidence`（+0x41）**只当布尔量用：`== 1` 为真，其余（0）为假**。
所有读取点都是 `cmp w, #1` 或 `cbz/cbnz`，没有任何 >1 的阈值：
- `HeadDataProcessor::onProcess`（libpvrtrackingservice 0x10b950）：`SlamState{ poseValid = (status40==1), confident = (confidence==1), error_type }`
  → `updateSlamState`；`BinaryStateMachine::update(0, confidence==1)`。
- `AlgorithmManager::updateShareMemory`（0x8af24）、`PvrServiceClient::getTrackingDataExt`（libpvrserviceclient 0xb244 起）同样。
`sys.pxr.trackingservice.alg_confidence` 只是把 +0x41 原样写成字符串属性（仅在 AlgorithmManager 状态 +0x190 == 2 即运行中、且值变化时）。

### 1.2 `updateShareMemory` 的规则（libpvrtrackingservice 0x8af24）【确认】

1. 记录 status40 到 this+0x19c；confidence/error_type 有变化就打日志 "[wzs]confidence or error type change"。
2. 若“初始化后首次”标志（this+0x409）置位，且 `status40 == 1 && confidence == 1` → 清标志，调 `onFirstConfidenceHighAfterInit()`。
3. 状态 == 运行中（+0x190 == 2）时：confidence 变化 → `property_set("sys.pxr.trackingservice.alg_confidence", conf)`。
4. **低置信度自动重启**（仅当 this+0x398 = `persist.pxr.trackingservice.restart_tracking_enabled`（默认 true）成立）：
   - 上一帧 confidence == 1、这一帧 == 0 → 日志 "confidence is low"，置 pending（+0x399），记下 `systemTime(SYSTEM_TIME_BOOTTIME)`。
   - 之后每帧：仍然 0 且之前也是 0、pending 中，且 `now − t0 > restart_tracking_sec × 1e9`
     （`persist.pxr.trackingservice.restart_tracking_sec`，默认 **"10"** 秒；在 `startAlgorithm` 0x7f7a8 / `restartTracking` 0x88d1c 读取）
     → 日志 "restart tracking"，清 pending，起线程执行 `AlgorithmManager::restartTracking()`。
   - 任一帧 confidence ≠ 0 → 取消 pending。
5. 最后把整个 algo_result_t（0x170）拷进 this+0x1a0 共享内存。

### 1.3 给应用的状态（`PvrServiceClient::getTrackingDataExt`，libpvrserviceclient 0xb110）【确认】

- 位姿来源：`TrackingSDK::getHeadTrackingData` / `getHeadResetTrackingDataRaw`（经 libtrackingclient，见第 3 节）。
- **PoseData status = (confidence == 1) ? 3 : 1**（`mov w10,#3; cmp conf,#1; csinc w19,w10,wzr,eq`，写 `_trackingDataExt+0x3c`）。
  按 Pico 惯例 bit0 = 旋转有效、bit1 = 位置有效（推断）：置信度高 → 6DoF 全有效；低 → 只有旋转有效。**status40 不参与。**
- `tracking_state`（u16）与 `tracking_warning_flags`（u16）组成 +0x9c：每次先清零；**只有 confidence == 0 时**计算：
  - `error_type & 0x10` → `tracking_state = 1`
  - `warning_flags` = 下表映射的按位或（静态表 rodata 0x63c0，由 `_GLOBAL__sub_I_PvrServiceClient.cpp` 0xd008 建成 std::map）：

| error_type 位 | 0x1 | 0x2 | 0x4 | 0x8 | 0x20 | 0x80 | 0x100 | 0x200 |
|---|---|---|---|---|---|---|---|---|
| warning flag | 0x4 | 0x2 | 0x1 | 0x8 | 0x40 | 0x100 | 0x200 | 0x400 |

  （0x10、0x40 不进 flag；0x10 改为 tracking_state = 1。各位的名字未在字符串里出现。）
- 取位姿失败时（`TrackingClient::getHeadTrackingData` 0x2fd28）：输出单位位姿（rot w=1），**error_type = 0x200**，返回 −1 或 0x66（共享内存未就绪）。

### 1.4 原厂运行时/合成器【推断】

`libpxrcompositor.so` 日志 "GetHeadTrackingData qvrReturn:%d type:%d confidence:%d … errorType=%d"，以及
"global/local data invalid"、"is nan"——说明合成器自己也检查 NaN 和无效四元数；它对 confidence 的具体判定未反汇编。
建议驱动采用与 getTrackingDataExt 相同的规则：
`orientation_valid = tracked_orientation = 有数据且四元数非 NaN`；`position_valid = position_tracked = (confidence == 1)`；
`error_type & 0x10` 视为丢失；confidence 持续 0 超过 10 s 由服务端自动重启（驱动端无需做）。

---

## 2. 时钟

### 2.1 QTimer 怎么读【确认】

- `libtrackingclient.pxr.so` 内置 Qualcomm `sensors_timeutil`：构造（0x3e66c）存 `CNTFRQ_EL0` 和 1e9；
  `qtimer_ns = (double)CNTVCT_EL0 × 1e9 / CNTFRQ_EL0`（0x3c6f4、0x4e160）。
- `vendor/lib64/time_sync.so get_qtimer_ns` = `ioctl(/dev/copro_ts, 0x40016d02)` → 内核 `time_sync.ko ts_ioctl` 读 `CNTVCT_EL0` 后
  `×625/12`（固定按 19.2 MHz）。两者在 CNTFRQ = 19.2 MHz 时一致。没有 /dev/qtimer。
- **结论：驱动假设“QTimer ns = CNTVCT_EL0 按 CNTFRQ_EL0 换算”与原厂完全一致。**

### 2.2 原厂的换算链（libtrackingclient，取头部位姿时）【确认】

`newTrackerClient::getResetTrackingResultRaw`（0x4e044）/ 批量版（0x4e30c）：
1. 调用方给的预测时刻 **t 是 CLOCK_MONOTONIC ns**：`normalizePredictTime(t, systemTime(SYSTEM_TIME_MONOTONIC))`（0x4aec8）——
   `t == 0` 或 `|t − now| > 499 999 999 ns`（约 0.5 s）则当作 0（“用最新一帧”）。
2. `boot = t + TrackingUtils::getMonoToBoottimeOffset()`（0x3c5c8：连续 3 次夹取 `MONO, BOOT, MONO`，取窗口最小那次的
   `BOOT − (MONO1+MONO2)/2`）。
3. `sensors_timeutil::update_qtimer_to_realtime_offset(boot, false)`（0x3c688）：距上次 ≥ 60 s（0x19d60 = 60e9）才重采；
   采样 = `CNTVCT → qtimer_ns`、`clock_gettime(CLOCK_BOOTTIME)`、再读一次 CNTVCT，夹取 ≤ 10 µs（10000 ns）才接受，最多 20 次；
   `offset = BOOTTIME_ns − qtimer_ns`（存 +0x30）。
4. `qtimer_t = boot − offset`；`now_q = CNTVCT 换算`；`findSlot(共享内存索引, now_q, qtimer_t)` → `loadSnapshot` →
   `buildResult` → `HeadClientSDK::getPredictResult(algo, qtimer_t, out)`（= libSlamTools `getAlgoPredictResult`）。
   即预测在 **QTimer 时间域**里做；共享内存中的 algo_result_t 时间戳已由服务端从 Vivian 时间换成 QTimer（`coproToQTimerNs`）。
5. `buildResult` 里另有 `qtimer + offset` 换回 BOOTTIME 的地方（0x4b9ec、0x4bd54 等），推断用于输出时间戳/延迟统计。

### 2.3 运行时/合成器用什么时钟【确认（调用统计）/ 推断（语义）】

- `libpxrruntime.so` 里 `clock_gettime` 的时钟号：CLOCK_MONOTONIC 280 处、CLOCK_BOOTTIME 37 处；`libpxrcompositor.so`：MONOTONIC 125、BOOTTIME 70、
  MONOTONIC_RAW 1。运行时有 Monado 风格的 `Time_state_monotonic_to_ts_ns`。
- 运行时/合成器通过 `libtrackingclient` 导出的 C 接口 `GetHeadTrackingData(long t, six_dof*, int type)`（0x4f6b4）取位姿；由 2.2，**t 必须是 CLOCK_MONOTONIC ns**。
- 合成器还有 "PVR_SERVICE Set Fixed QTimer Android offset value: %lld" 和 `TimeSyncSDK` 构造日志——另有一条固定 offset 路径，未分析。

### 2.4 对驱动的结论

- 驱动的做法（CNTVCT/CNTFRQ 得 QTimer ns，再采样映射到 CLOCK_MONOTONIC）**与原厂等价**。差别只在原厂分两段：QTimer↔BOOTTIME
  （≤10 µs 夹取窗口、≤20 次、最少 60 s 刷新一次）+ BOOTTIME↔MONOTONIC（每次调用都重采，3 次取最小窗口）。
  因此挂起/恢复后 MONOTONIC 和 BOOTTIME 的差会每次刷新，QTimer↔BOOTTIME 的 offset 不依赖挂起。
  若驱动直接做 QTimer↔MONOTONIC，**挂起恢复后必须重采**（QTimer 在挂起期间继续走，MONOTONIC 不走）。建议照抄：夹取窗口 ≤10 µs、挂起恢复或 60 s 刷新一次。
- 预测时刻相对“现在”超过 ±0.5 s 时，原厂改为“用最新一帧”，驱动可以照做。
- Vivian → QTimer：`qtimer_ns = vivian_ns + copro_offset`（netlink 31，见 `tracking-gaps-notes.md`）。

---

## 3. 坐标变换 (x,y,z)→(−y,x,z) 的覆盖面

### 3.1 所有面向应用的头部位姿路径都经过 `getAlgoPredictResult`【确认】

| 入口 | 路径 |
|---|---|
| `GetHeadTrackingData`（运行时、合成器、libsense_client 用；C 导出 0x4f6b4） | `TrackingClient::getHeadTrackingData` 0x2fc00 → `newTrackerClient::getTrackingResultExt` 0x4dfd8 → `getResetTrackingResultRaw(…HeadDataOutputs)` 0x4e044 → `HeadDataBatchUtils::buildResult` 0x4b8e8（x4 = NULL）→ `HeadClientSDK::getPredictResult(algo,t,algo)` 0x4bb08 → libpvrtrackingcommon 0xdfa4 → 函数指针 +0x68 = dlsym("getAlgoPredictResult") @ libSlamTools.pxr.so |
| `GetHeadData` / `GetHeadRawData` / `GetHeadResetTrackingDataRaw`（0x4f6ec/0x4f750/0x4f6cc） | 都跳到 `TrackingClient::GetHeadResetTrackingDataRaw` → 同一个 `getResetTrackingResultRaw` |
| `GetHeadDataExt`（0x4f734） | `TrackingClient::GetHeadDataExt` 0x32c58 → 同上 |
| `GetHeadDataBatch`（0x4f704） | `getResetTrackingResultRawBatch` 0x4e30c → `predictBatch` 0x4b85c → `HeadClientSDK::getPredictResultBatch` → libSlamTools `getPredictResultBatch` 0x17f4 → 逐个 `getAlgoPredictResult`；`buildResults` 0x4ccf8 再调 `buildResult`（x4 = NULL） |
| `PvrServiceClient::getTrackingDataExt`（Pico 原生 SDK） | `TrackingSDK::getHeadTrackingData` / `getHeadResetTrackingDataRaw` → 以上路径 |
| `GetHeadTrackingDataRaw`（0x50de0） | 空桩，直接返回 100，不提供数据 |

`HeadClientSDK` 的映射已核对：`init`（0xcbd4）把 dlsym("getPredictResult") 存 +0x60、dlsym("getAlgoPredictResult") 存 +0x68；
six_dof 版 `getPredictResult`（0xde18）调 +0x60，algo_result 版（0xdfa4）调 +0x68，batch（0xe130）调 +0x70。动态库名 "libSlamTools.pxr.so"。

### 3.2 变换作用到哪些字段【确认】

`getAlgoPredictResult`（libSlamTools 0x1290，输出段 0x1740–0x17d0）：
- 位置、四元数（w 不变，向量部分同样换轴）；
- 线速度 +0xe0、线加速度 +0xf8、角速度 +0x110、+0x128（推断为角加速度）全部 `(x,y,z) → (−y,x,z)`；
- six_dof +0x60 偏移（float[3]）**原样拷贝，不换轴**。
- t == 0（不预测）时同样走输出段，变换照样执行（`getPredictResult` 中 t==0 分支跳到 0x10cc 后的输出段，已核对；`getAlgoPredictResult` 结构相同，推断一致）。
- 预测后再由 `HeadClientSDK::getResetResult` 施加复位/原点偏移（buildResult 0x4bce4、0x4c280、0x4c2dc），作用于已换轴的位姿。

### 3.3 哪里用的是原始 SlamDataQueue 坐标【确认】

只有服务端内部：`HeadDataProcessor::onProcess` → `newTracker::setShareMemoryData`、`AlgorithmManager::updateShareMemory` 写入共享内存的是
**未变换的原始 algo_result_t**（只换了时间戳）；pvrtrackingservice 内部另用 six_dof 版 `HeadClientSDK::getPredictResult`（同样会变换）。
**没有任何面向应用的接口直接给出原始坐标。**

### 3.4 结论

驱动应当：从 SlamDataQueue 读原始数据 → 时间换算 → （外推）→ 统一做 `(x,y,z)→(−y,x,z)`、`q=(w,−y,x,z)`，速度、加速度、角速度同样处理；
这样在所有路径上都与原厂给应用的“app 坐标系”一致。另：原厂在外推时把位置加上 `R(q)·offset`（status40 == 1 时用 +0x60 的 float3，
否则用颈部模型 (0, 0.075, −0.0805)）——见 `tracking-gaps-notes.md` (c)；驱动若要逐位一致也应照做（offset 加在换轴之前的原始坐标里，再整体换轴）。

---

> **更正（2026-12-10，A5 驱动会话反汇编 libSlamTools `getAlgoPredictResult` 输出段）**：头部偏移是在**换轴之后**、用换轴后的位置和四元数加的（偏移向量在 app 坐标系）：status40==1 加 `R(q)·(+0x60)`；==0 加 `R(q)·(0, 0.075, −0.0805) − (0, 0.075, 0)`；其它值位置置 0；t==0、插值、外推都执行。上面“加在换轴之前的原始坐标里”不对。常量已核对：0x908 = −0.0805、0x948 = 0.075、0x910 = 0.045（预测上限）、0x8f8 = 1e-4、0x928 = 0.001。详见 `monado-pico/README.md`“原厂行为核对”。

## 剩余未知

- error_type 各位、warning flag 各位、tracking_state = 1 的官方名称。
- 合成器对 confidence/errorType 的自身处理，以及 "Set Fixed QTimer Android offset" 那条路径的用途。
- `buildResult` 的 x4（外部注入的 algo_result）在哪些调用方非空（注入时跳过预测，因而也跳过换轴；目前只见到 0x4caf4 一处转发）。
- `getAlgoPredictResult` 的 t == 0 分支是否与 `getPredictResult` 完全相同（推断相同）。
