# 非头部追踪服务还原笔记（手柄 / 手势 / tracker / 眼动 / 键盘）（仅本地，不发布）

日期：2026-12-10。纯静态分析，固件 SpaceOS 6.3.1 b19307。
前置：`tracking-notes.md`（公共头、cmd 0x0a/0x0b/0x23 等、数据通道表）、`litequeue-notes.md`、`sensor-notes.md`。
反汇编与中间文件：`work/re/svc/`（`p_*.s` = libpxrproxyservice，`t_*.s` = libpvrtrackingservice，`c_*.s` = libpvrtrackingcommon /
libtrackingclient，`e_*.s` = libpxreyetrackingservice，`r_imu.s` = libpvrcontrollerreaderclient）。
新工具：`svc/fn2.sh <elf> <已排序funcs> <起始地址hex>`（反汇编一个函数到下一个符号）、`svc/djb.py <elf> <hash>…`（反查 djb2 字符串哈希）、
`svc/rd64.py <elf> <vaddr>…`（读 8 字节，用于解虚表，本库虚表槽是 RELR 预填值）。

标记：**[确]** = 指令级直接看到；**[推]** = 推断。地址均为该库内虚拟地址。

---

## 0. 公共部分（所有代理相同）

### 0.1 RPC 头（与头部追踪 / 传感器服务相同）

```c
struct svc_rpc_head {          /* 16 字节 */
    uint32_t magic;            /* 0x00 0x1234abcd */
    uint32_t total_len;        /* 0x04 */
    uint32_t algo_id;          /* 0x08 取自代理对象 +0x64 = settings.algo_id */
    uint32_t cmd;              /* 0x0c */
};
/* 绝大多数命令在 +0x10、+0x14 还有两个 u32 "参数字"（无参数时为 0），真正的负载从 +0x18 开始 */
```
[确] 每个发送函数都是：`ldr d, [rodata]`（= magic + total_len 两个字常量，例如 0xa6e0 = `cdab3412 18000000`）、
`ldr w, [this,#0x64]` 存 +0x08、立即数存 +0x0c。发送统一走 `CoproProxyServiceBase::send(literpc_invoke_params*)`
（PLT 名被错标为 `SlamCoproProxyService::pushData+0xc`，地址 0x16ee0）。回复缓冲区多为 0x18 字节（部分 0x3c0/0x3f0）；
回复 +0x0c 被日志称作 "rsp.command"，若 send 返回 0，函数返回值就是回复 +0x0c（例：`setAiModuleState` 0x205c4）——即回复 +0x0c 实际是结果码 [推]。

### 0.2 设置表（`CoproProxyServiceSettings`，每个 0x80 字节，由 `_GLOBAL__sub_I_AlgorithmTransferBase.cpp` 0x272ec 构造）[确]

| 全局 | 工厂名 → 类 | LiteRPC 服务名 | domain | algo_id | 事件名 | 数据队列 | +0x50 向量（8 字节元素） |
|---|---|---|---|---|---|---|---|
| 0x3c280 | `head_tracking` → SlamCoproProxyService | brpc_tracking_svr | 4 (A55) | 0x00200002 | slam_event | 4 个（Slam* / HeadMarker / PointCloud / SlamLuxData） | {4,0} |
| 0x3c300 | `hand_tracking_co` → HandCoproProxyService | brpc_tracking_svr | 4 | **0x00200004** | hand_event | HandDataQueue | {4,0} |
| 0x3c380 | `controller_tracking` → ControllerCoproProxyService | brpc_tracking_svr | 4 | **0x00200003** | (12 字节短串，推测 controller 事件名) | ConDataQueue | {4,0} |
| 0x3c400 | `swift_tracking` → SwiftCoproProxyService | brpc_tracking_svr | 4 | **0x00200006** | swift_event | TrackerDataQueue, TrackerBonesQueue | {4,0} |
| 0x3c480 | `eye_tracking` → EyeTrackingCoproProxyService | **brpc_eye_tracking_svr** | 4 | **0x00200007** | eye_event [推] | EyeDataQueue, EppDataQueue | {7,0} |
| 0x3c500 | `keyboard_tracking` → KeyboardCoproProxyService | brpc_tracking_svr | 4 | **0x0020000a** | keyboard_event | KeyboardDataQueue | {4,0} |
| — | `hand_tracking_ap` → HandTrackingTransfer | 不经 Vivian（AP 侧手势算法） | | | | | |

结构 [确/推]：`+0x00 std::string 服务名; +0x18 u32 domain; +0x1c u32 algo_id; +0x20 std::string 事件名; +0x38 队列名集合; +0x50 vector<8字节>; +0x68 std::string 算法名`。
`domain/algo_id` 来自 rodata 8 字节常量（hand 0xa728、ctrl 0xa788、swift 0xa768、eye 0xa7b0、kb 0xa6c0）。
+0x50 的 {4,0}/{7,0} 含义未知（推测线程优先级 / CPU 亲和或通道参数）。
0x00200005、0x00200008/9 在本库中未出现。

### 0.3 启动序列（通用，见 tracking-notes 的 `CoproProxyServiceBase::processAlgorithm`）

1. LiteRPC connectServer(domain 4, 服务名)。
2. processAlgorithm(1)：对设置里每个队列 `createDataChannel(type, name, 0, channel)`（cmd 0x23，类型码/通道号见 tracking-notes 数据通道表）→ 开 LiteQueueLooper；然后 START（cmd 0x0a）。
3. processAlgorithm(2/6)：STOP（0x0b）。
4. 各服务专有命令（下文）。数据从 LiteQueue 读，交给 pvrtrackingservice / eyetrackingservice 解析。

### 0.4 数据队列元素公共头（0x20 字节）[确]

所有消费者都把 `元素 + 0x20` 当作算法结构体，并：
- 把元素 `+0x00`（u64，Vivian 时钟）原地换成 QTimer ns（见各 latency lambda，如 0xcfea4：`ldr x20,[elem]` → coproToQTimerNs）；
- 把元素 `+0x08`（u64）直接作为 AP 侧时间点交给 `PxrLatencyStatistics::add`（推测是 Vivian 写队列或 PCIe 送达时刻，已是 AP 时钟 [推]）。
- `+0x10..+0x1f` 未见使用。

---

## 1. 手柄 ControllerCoproProxyService（algo_id 0x00200003）

### 1.1 命令 [确]

| 函数（地址） | cmd | total_len | 负载 |
|---|---|---|---|
| `setAiModuleState(int)` 0x203a0 | state>0 → **0x7001**，否则 **0x7002** | 0x18 | 无（+0x10/+0x14 = 0） |
| `sendConnectEvent(spi_event_connect_t const&)` 0x20608 | **0x7003** | 0x44 | +0x10..0x17 = 0；+0x18..0x43 = `spi_event_connect_t`（0x2c 字节原样拷贝） |
| `sendDisconnectEvent(controller_type_t)` 0x207e0 | **0x7004** | 0x1c | +0x18 u32 controller_type |
| `sendStillStatusEvent(type, int still)` 0x209a8 | still≠0 → **0x7005**，still==0 → **0x7006** | 0x20 | +0x18 u32 type，+0x1c u32 still |
| `sendCalibrationEvent(ControllerCalibState const*)` 0x20b80 | **0x7007** | 0x2bc | +0x18..0x2bb = `ControllerCalibState`（0x2a4 字节：先拷 16 字节，再 memcpy 0x294） |
| `sendStationAlgInfoEvent(type, controller_alg_info_t const&)` 0x20d60 | **0x7007** | 0xec | +0x18 u32 = **1**（子类型），+0x1c u32 type，+0x20..0xeb = `controller_alg_info_t`（0xcc 字节） |

注意 0x7007 被两个函数共用：station alg info 在 +0x18 固定写 1；calibration 的 +0x18 是 `ControllerCalibState` 的第一个 u32
→ **推测 0x7007 = "通用事件"，+0x18 为子类型，ControllerCalibState 首字即子类型（标定 = 0 或其他值）** [推]。

`pushData(name, data)` 0x1ff64：用 **djb2**（h=5381; h=h*33+c）对名字哈希分发 [确]；名字在 libpvrtrackingservice 中（`svc/djb.py` 反查）：

| djb2 | 名字 | 去向 |
|---|---|---|
| 0xb2d74e9f | set_ai_module_state | setAiModuleState(*(int*)data) |
| 0x033470f2 | controller_connect | sendConnectEvent |
| 0x9464af52 | controller_disconnect | sendDisconnectEvent(*(u32*)data) |
| 0xd5c81b10 | controller_still_state | sendStillStatusEvent(data[0], data[1]) |
| 0xf529e2b0 | controller_calibration | sendCalibrationEvent |
| 0x98ef0227 | controller_alg_info（库中无此字符串，按哈希拟合）| 内联版 station alg info：data = {u32 type; controller_alg_info_t}，发 0x7007/0xec，子类型 1 |
| 其他 | | 基类 pushData |

手柄代理没有自己的 literpc 回调（无 Vivian→AP 事件）。

### 1.2 ConDataQueue 元素（类型码 0x9201，通道 0x1003，传输名 controller_result_data）

消费者 `AlgorithmDataListener::initDataProcessorMap` 的 `$_5`（0xcfc6c，键 "controller_result_data"）[确]：

```c
struct con_queue_elem {                     /* ≥ 0x20 + 0x2e0 */
    struct svc_elem_head head;              /* 0x000 */
    struct controller_tracking_data_t {     /* 0x020 */
        algo_result_t left;                 /* +0x000 (0x170)，six_dof 见 tracking-notes */
        algo_result_t right;                /* +0x170 (0x170) */
        /* 之后是否还有字段未知 */
    } data;
};
```
证据：
- `$_5` 原地转换 elem+0x20、+0x90、+0x190、+0x200 四个时间戳 = left.pose.ts、left.pose2.ts、right.pose.ts、right.pose2.ts；
  再调用 `AlgorithmManager::onControllerDataAvailable(controller_tracking_data_t&)`（参数 = elem+0x20）[确]。
- `ControllerDataProcessor::onProcess` 0x10d3f8：`logDebugControllerPose(p, p+0x170)` [确]；日志 "left confidence %d, pose %s, reserved[0] %d"
  读 `+0x41`（confidence）和 **`+0x52`（six_dof.reserved[0]）** [确]。
- latency lambda 取 `max(left.ts, right.ts)` [确]。
- 元素总大小未直接看到（LiteQueue OPEN 回复里有 e_sz，可真机核对）。

### 1.3 controller 相关结构（只知道大小）

- `spi_event_connect_t` 0x2c、`controller_alg_info_t` 0xcc、`ControllerCalibState` 0x2a4、`CV3_calibration_t`（来自 StationSDK）——
  字段未展开；来源是 `StationSDK`（libpvrtrackingservice 里 `SPIController::getControllerInfoForAlg`、
  `ControllerSlamSwan::updateCalib(type, CV3_calibration_t*, spi_event_connect_t*, protocol, controller_alg_info_t&)`）。

### 1.4 手柄 IMU（传感器类型 6，`/dev/copro_ctrl`）—— `libpvrcontrollerreaderclient.so`

解析函数 `MultiNodeControllerImuParse::parseSensorData(sensors_event_t const*)`（0x20fb4–0x21838，符号被裁，靠日志定位）[确]：

| 偏移（152 字节 sensors_event_t） | 类型 | 含义 / 换算 |
|---|---|---|
| 0x08 | u32 | type，必须 == 6 |
| 0x10 | u64 | 时间戳（Vivian 时钟 → `vivianToQTimeNs`） |
| 0x18 | u8 | 手柄号：1 / 2（日志 "left"/"right"；1 = left [推]） |
| 0x19 | s16×3 | **陀螺 x,y,z**：`raw × 0.0010652645 × (−2, +2, −2)` rad/s |
| 0x1f | s16×3 | **加速度 x,y,z**：`raw × 0.0047900393 × (−2, +2, −2)` m/s² |
| 0x25 | s16 | 温度：`raw / 132.48 + 25` °C（与 TDK ICM-426xx 温度公式一致） |
| 0x27 | u8 | imu 计数（日志 "imu cnt"） |
| 0x29 | u8 | 标志：bit0、bit1 各转成 float 输出（含义未知） |
| 0x32 | u16 | 未知（转 float 输出） |

说明：0.0010653 = 2000 dps/32768 的 rad/s，0.00479 = 16 g/32768 的 m/s²；再乘 2 → 实际满量程等效 4000 dps / 32 g，
x、z 轴取反（坐标系转换）[确：常量取自 rodata 0xc310 / 0xc3f0，0xc468 = 132.48]。
输出给监听者的事件（0x68 字节，sensor type 1）：6 个 float（gyro×3, acc×3）、温度、bit0、bit1、u16、cnt。
与 sensor-notes 的差异：内核侧把类型 6 的 +0x28 当序号、+0x2a 当 u64；用户态解析用 +0x27 为计数。二者以用户态为准 [推]，
需真机核对（可能内核读的是 +0x27 起不同字段）。

---

## 2. 手势 HandCoproProxyService（algo_id 0x00200004）

### 2.1 命令 [确]

| 函数 | cmd | len | 负载 |
|---|---|---|---|
| `setDofaeState(bool start)` 0x1f4b8 | start → **0x9002**，否则 **0x9003** | 0x18 | 无 |

（cmd 号与 SlamDataQueue 的类型码 0x9002 同值，纯属巧合 / 不同命名空间。）
基类 `AlgorithmTransferBase::setDofaeState` 0x173fc 是空实现入口。

### 2.2 Vivian → AP 回调 [确]（`literpc_callback_handler` 0x1f294）

| cmd（请求 +0x0c） | 负载 | 转发名 |
|---|---|---|
| **0x2601** | +0x10 u32 标定状态（日志 "ht cal status %d"） | `hand_cal_status_data` |

### 2.3 HandDataQueue 元素（类型码 0x9101，通道 0x1004，传输名 hand_data）

消费者 `HandAlgorithmListener::initDataProcessorMap` `$_0`（0xbfdd4）[确]：elem+0x20 = `PicoHandTracking::HandState_alg`，
**sizeof(HandState_alg) = 0x1328**（`onHandTrackingDataAvailable` 里 `LocalNotification::notify("hand_data", p, 0x1328)`，0xbf114）
→ **元素 = 0x20 + 0x1328 = 0x1348** [确/推：头部 0x20 已确认，元素末尾是否有填充未知]。

`HandState_alg` 已知字段（`LoggingHelper::toString(HandState_alg)`，libpvrtrackingcommon 0x8e30）[确]：

| 偏移 | 类型 | 名字 |
|---|---|---|
| 0x000 | u16 位域 | bit0 tracked，bit1 clicked，bit6 SystemGestureInProgress，bit12 FistGesture，bit13 ReleaseGesture |
| 0x458 | float | clickStrength |
| 0x47c | u32 | HandConfidence |
| 0x498 | i64 | （无标签，紧跟手势位后打印） |
| 0x4a0 | u64 | SampleTimeStamp（Vivian 时钟，AP 收到后原地 → QTimer） |
| 0x4a8 | u64 | OutputTimeStamp（同上） |
| 0x4b4 | u32 | type（左右手） |
| 0xab8 | float | （"aim pose:" 之前打印的一个值） |
| 0xb30 | float×4 | aim pose 四元数 x,y,z,w（打印顺序 0xb3c 先 → w 在 +0xb3c）[推] |
| 0xb40 | float×3 | aim pose 位置 |
| 0xb84 | float×4 | grip surface pose 四元数 x,y,z,w [推] |
| 0xb94 | float×3 | grip surface pose 位置 |
| 0x12c8–0x12e7 | | AP 侧写入的延迟统计时间戳（元素 +0x12e8..+0x1300 被 `$_0` 改写）[确] |

关节数组（26 关节）推测在 0x008–0x458 区间，未展开。另外两个键：`hand_cal_status_data`（$_1，来自 RPC 回调）、`hand_id_data`（$_2）。

---

## 3. 追踪器 SwiftCoproProxyService（algo_id 0x00200006）

### 3.1 命令 [确]

| 函数 | cmd | total_len | 负载 |
|---|---|---|---|
| `setCalState(TrackerCalState const*)` 0x22744 | **0xa000** | 0x18 | +0x10 = option（结构 +0），+0x14 = calib state（结构 +4）（日志 "calib state %d, option %d"） |
| `setTrackerMode(TrakerModeData const*)` 0x22564 | **0xa003** | 0x64（invoke 长度传 0x68） | +0x10/+0x14 = 0；+0x18..0x63 = `TrakerModeData`（0x4c）：+0x00 tracker mode，+0x04 app mode，+0x08 pelvis mode，+0x0c char sn[0x40] |
| `setCalData(TrackerCalData const*)` 0x228d4 | **0xa004** | 0x58 + 4n | +0x10 u32 n（= 数据字节/4），+0x18 char name[0x40]（strncpy 63），+0x58 数据（vector 内容，≤0x368 字节） |
| `setTrackerConnectStatus(bool, TrackerConnectStatus const*)` 0x22af8 | connect → **0xa005**，disconnect → **0xa006** | 0x58 | +0x10 u32 id，+0x18 char sn[0x40] |

`pushData` 0x22e1c 按名字查 `initDataMap`（0x21fd4）建立的哈希表 [确]：
`tracker_mode_data`→setTrackerMode、`tracker_cal_state`→setCalState、`tracker_cal_data`→setCalData、
`tracker_connect_data`→setTrackerConnectStatus(true)、`tracker_disconnect_data`→setTrackerConnectStatus(false)。

### 3.2 Vivian → AP 回调 [确]（0x2153c）

| cmd | 负载 | 转发名 |
|---|---|---|
| **0x2200** | +0x10 8 字节（两个 u32） | `Wear_Calib_State` |
| **0x2201** | +0x10 u32 错误码，+0x14 u32 条目数 n（≤13），+0x18 起 n × 0x44 字节 `{u32 role; char sn[0x40]}` | `tracker_calib_res`（组装成 map） |
| **0x2202** | +0x18 起负载 | `dist_calib_param_data`（"tracker dist calib param"） |
| **0x2203** | +0x18 起负载 | `hmd_pos_data`（"tracker pos data"） |

### 3.3 TrackerDataQueue 元素（类型码 0x9301，通道 0x1005，tracker_data）

消费者 `MCUTracker` 构造函数里注册的 `$_1`（0xfe384）[确]：elem+0x20 = `Tracking::algo_result_tracker`，只换算 +0x20 处时间戳，
然后 `MCUTracker::handleAlgorithmTrackerResultCallback`。

```c
struct algo_result_tracker {        /* ≈ 0x188 字节（libtrackingclient getBodyTrackerData 清零 0x188）[推] */
    six_dof  pose;                  /* 0x000  ts / pos / quat(wxyz) / +0x41 confidence（日志 "trackerData.pose.confidence"） */
    uint8_t  unk[0x140 - 0x70];
    char     sn[24?];               /* 0x140  追踪器序列号（toString 用 strlen 打印；按 sn 查已连接 tracker） */
    uint8_t  b158, b159;            /* 0x158、0x159 被读（推测 tracker 序号 / index，日志 "tracker %d, index %d"）*/
    ...
};
```

### 3.4 TrackerBonesQueue 元素（类型码 0x9302，通道 0x1007，bones_data）

消费者 `$_2`（0xfe444）[确]：elem+0x20 起是 **12 个 0xd8 字节条目**，每个条目首 8 字节是 Vivian 时间戳
（原地换算 +0x20、+0xf8、…、+0x968，步长 0xd8），整体作为 `six_dof_ai_input` 交给 `BodyTrackingSDK` 的 AIF（全身姿态 AI）输入。
→ 元素 ≥ 0x20 + 12×0xd8 = 0xa40。条目内部（推测为 six_dof + 额外 IMU/状态）未展开。

---

## 4. 眼动 EyeTrackingCoproProxyService（服务 brpc_eye_tracking_svr，algo_id 0x00200007）

### 4.1 命令 [确]

| 入口 | cmd | len | 负载 |
|---|---|---|---|
| `getLensInfo` 0x244f4（`pushAndReceiveData` 某名字分支） | **0x24**（getCommonData），+0x10 = **3**（key） | 0x18 | 回复缓冲 0x3c0；回复 +0x0c = 结果，回复 **+0x18 起 0x5e（94）字节** = 镜片信息，作为 vector<uint8_t> 返回 |
| `setEvalParam(EtEvalParam const&)` 0x24138 | **0xc001** | 0x18 + 字节数（≤0x3c0） | +0x10 u32 = EtEvalParam 首字段，+0x14 u32 = 数据字节/4，+0x18 数据（vector 内容） |
| pushData `et_eye_id_param`（0x248b4） | start → **START 0x0a**（+0x10 mode，+0x14 timeoutMs）；否则 **STOP 0x0b**（+0x10 mode，+0x14 bySleep） | 0x18 | 结构 `{u8 start; u32 mode @4; u32 timeoutMs @8; u8 bySleep @0xc}`，经 vtable+0x58/+0x60 把 vector<int>{a,b} 写进参数字 |
| pushData `et_eval_param` | → setEvalParam | | |

`processAlgorithm`（0x23eb0）：status 2 → 直接 STOP（不停数据通道）；status 6 → vtable+0x40（停数据通道）+ 析构类收尾；其他走基类（1 → 建通道 + START）。

### 4.2 Vivian → AP 回调 [确]（0x23968；负载均从请求 +0x18 起转发）

| cmd | 转发名 |
|---|---|
| **0x2401** | `et_calib_state` |
| **0x2402** | `ipd_state` |
| **0x2403** | `et_eye_id_data` |
| **0x2404** | `et_eye_event_data` |

### 4.3 EyeDataQueue 元素（类型码 0x9401，通道 0x1009，eyetracking_alg_data）

消费者 libpxreyetrackingservice `EtTransferListener::initDataProcessorMap` `$_0`（0x6b518）[确]：elem+0x20 = `et_result_v2_t`。
**时间换算不同于其他服务**：`vivianToQTimeNs` 后再加 `sensors_timeutil` 的 qtimer→realtime 偏移；换算后写回
et+0x448（结果时间戳）、et+0x450（元素头时间戳）、et+0x458（`systemTime(BOOTTIME)`）、et+0x440（常量 double）。

`et_result_v2_t` 已知字段（静态 `toString(et_result_v2_t)` 0x556xx）[确]：

| 偏移 | 类型 | 名字 |
|---|---|---|
| 0x000 | u64 | timestamp |
| 0x008 | u8 | result_type |
| 0x0cc / 0x1bc | u8 | is_glasses_valid（左 / 右）[推左右] |
| 0x0cd / 0x1bd | u8 | is_glasses（左 / 右） |
| 0x20c | u8 | blink_status |
| 0x20d | u8 | filtered_combined_eye_position_valid |
| 0x210 | float×3 | filtered_combined_eye_position_wcs |
| 0x21c | u8 | filtered_combined_gaze_direction_valid |
| 0x220 | float×3 | filtered_combined_gaze_direction_wcs |
| 0x22c / 0x230 | u8 / float | convergence_distance_3d_valid / convergence_distance_3d |
| 0x234 / 0x238 | u8 / float | inter_pupil_distance_valid / inter_pupil_distance |
| 0x249 / 0x24c | u8 / float | combined_eye_position_confidence_valid / … |
| 0x250 / 0x254 | u8 / float | combined_gaze_direction_confidence_valid / … |
| 0x258 / 0x25c | u8 / float | convergence_distance_confidence_valid / … |
| 0x260 | u8 | eye_movement_type |
| 0x261 / 0x264 | u8 / float | eye_movement_speed_valid / eye_movement_speed |
| 0x269 | u8 | ipd_status |
| 0x278 / 0x279 / 0x27a | u8 | timeout / calib / points_valid |
| 0x2ac / 0x2b0 | u8 / u32×3 | eval_valid / eval |
| 0x360 / 0x361 / 0x362 | u8 | eye_detect_result / glass_type / cur_tube_distance_valid |
| 0x364 | float | cur_tube_distance |
| 0x368 / 0x36c | u8 / float | ipd_offset_valid / ipd_offset |
| 0x370 / 0x374 | u8 / float | ipd_valid / ipd |
| 0x378 | u8 | combined_is_glasses_valid |
| 0x440–0x45f | | AP 侧写入（见上） |

每眼的 valid / openness / gaze（日志 "leftValid, leftOpenness, rightValid, rightOpenness, combinedGazeValid"）在 0x10–0x20c 的左右眼块中，偏移未确定。

### 4.4 EppDataQueue 元素（类型码 0x9402，通道 0x100a，et_epp_data）

消费者 `$_1`（0x6bf84）[确]：elem+0x20 = `epp_result_t`，时间戳换算同 4.3，调用 `EyeAlgorithmHandler::onEppResult`。

```c
struct epp_eye {                        /* 0x48 */
    uint8_t entrance_pupil_position_tcs_valid;      /* +0x00 */
    float   entrance_pupil_position_tcs[3];         /* +0x04 */
    uint8_t entrance_pupil_position_confidence_valid;/* +0x10 */
    float   entrance_pupil_position_confidence;     /* +0x14 */
    uint8_t forward_entrance_pupil_position_tcs_valid;/* +0x18 */
    float   forward_entrance_pupil_position_tcs[3]; /* +0x1c */
    uint8_t rest[0x48 - 0x28];                      /* 未知 */
};
struct epp_result_t {
    uint64_t timestamp;                 /* 0x00 */
    struct epp_eye eye[2];              /* 0x08、0x50（打印顺序：先 0x08 后 0x50，推测左、右） */
};
```
证据：`toString(epp_result_t)` 0x565d8 [确]。

---

## 5. 键盘 KeyboardCoproProxyService（algo_id 0x0020000a）

### 5.1 命令 [确]

| 函数 | cmd | total_len | 负载 |
|---|---|---|---|
| `setCalData(TrackerCalData const*)` 0x340cc（pushData `keyboard_cal_data`） | **0xd001** | 0x29 + 字节数（字节数 ≤ 0x398） | +0x10 u32 n（字节/4），+0x18 char name[16]（+0x28 = 0），**+0x29** 起数据（非对齐！） |

`processAlgorithm` 0x33cc0：status 6 先调 vtable 收尾再走基类。

### 5.2 Vivian → AP 回调 [确]（`keyboard_rpc_callback_handler` 0x335d0）

| cmd | 负载 | 动作 |
|---|---|---|
| **0x2501** | key / value 两个字符串（日志 "keyboard state, key %s, value %s"） | `NotificationSDK::sendNotificationMessage("sys_action_keyboard_tracking_state", …)` |

### 5.3 KeyboardDataQueue 元素（类型码 0x9501，通道 0x100c，keyboard_data）

消费者 `AlgorithmDataListener` `$_15`（0xd1b28）[确]：与手柄完全同构——换算 elem+0x20/+0x90/+0x190/+0x200，
latency 取 max(+0x00, +0x170)，调用 `AlgorithmManager::onKeyboardTrackingDataAvailable(keyboard_tracking_data_t&)`。
→ `keyboard_tracking_data_t` 前 0x2e0 字节 = 两个 `algo_result_t`（推测键盘位姿 + 第二参考 / 预测）[推]。
注意：KeyboardDataQueue 与 SlamLuxData 在静态表中通道号都是 0x100c（tracking-notes 已记），实际是否冲突待查。

键盘 IMU 走传感器类型 10（sensor-notes / tracking-notes）。

---

## 6. 对基础层（Monado 驱动）的意义

- **手柄**：位姿直接读 ConDataQueue（left/right 两个 algo_result_t，six_dof = double 位置 + wxyz 四元数）；
  但 Vivian 要先知道手柄已连接：需要 AP 侧把蓝牙/2.4G（StationSDK）连接事件 0x7003、标定 0x7007 推给 Vivian，
  这部分依赖 `spi_event_connect_t` / `controller_alg_info_t` / `ControllerCalibState` 的内容，**是手柄追踪最大的缺口**。
  手柄 IMU 自身已能直接从类型 6 元素解码。
- **手势**：START 后 setDofaeState(0x9002)，读 HandDataQueue，取 HandState_alg 的 aim/grip 位姿和手势位；关节需继续解。
- **眼动**：独立服务 brpc_eye_tracking_svr；START（带 mode/timeout）后读 EyeDataQueue；可以先用 filtered_combined_gaze_direction_wcs。
- **tracker / 键盘**：可后置。

---

## 7. 剩余未知

1. `spi_event_connect_t`（0x2c）、`controller_alg_info_t`（0xcc）、`ControllerCalibState`（0x2a4）、`CV3_calibration_t` 的字段；
   0x7007 子类型的完整取值（calibration 的子类型号）。来源：libpvrtrackingservice 中 StationSDK / SPIController / ControllerSlamSwan。
2. 各队列元素的精确大小（e_sz）和元素头 +0x10..+0x1f；建议真机看 `lq` 表（0x30 字节表项含 e_sz）。
3. HandState_alg 关节数组布局（0x008–0x458、0x4b8–0xab8、0xba0–0x12c8）。
4. algo_result_tracker 0x70–0x140；six_dof_ai_input 条目内部；TrakerModeData 各 mode 的取值。
5. et_result_v2_t 左右眼块（openness / per-eye gaze）偏移；镜片信息 94 字节格式；EtEvalParam 结构。
6. 设置表 +0x50 的 {4,0}/{7,0} 含义；手柄事件名字符串。
7. 各回调负载（hmd_pos_data、dist_calib_param_data、ipd_state、et_eye_event_data 等）的结构。
8. 手柄 IMU：bit0/bit1 标志、+0x32 u16 含义；手柄号 1/2 与左右的对应；内核 copro_sensor 对类型 6 的 +0x28/+0x2a 解释与用户态不一致。
9. 0x00200005/8/9 未在 AP 代理中使用（可能是 AP 不直接访问的算法）。
10. 回调的注册方式（各 `literpc_callback_handler` 如何挂到连接上，基类构造里未看到直接引用）。
