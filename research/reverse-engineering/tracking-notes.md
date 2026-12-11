# 追踪服务还原笔记（仅本地，不发布）

> **更正（2026-12-10，见 `tracking-gaps-notes.md`）**
> 1. netlink 登记消息的 nlmsg_type 是 0，不是 0x6b（0x6b 是负载字符串 "Register callback" 末尾的 'k'）；实现者是 `time_sync.ko`。
> 2. "six_dof 即 OpenXR 约定"只对**预测后**的位姿成立。原厂 `getPredictResult` 会做 `(x,y,z)→(−y,x,z)`、`(w,x,y,z)→(w,−y,x,z)`；
>    SlamDataQueue 里的原始位姿需要这一变换才与应用位姿一致（待真机确认）。
> 3. START 参数 = (追踪模式 3, 旅行模式 0)；START 前只发 setPropertyData `ro.pxr.externalfunc`="0"；头部追踪连接 4 个队列。

来源（AP 用户态，均带 MiniDebugInfo）：
`libpvrheadimureaderclient.so`（头显 IMU 读取客户端）、`libpxrfwcommon.so`（TimeSyncSDK / LiteQueueSDK / LiteRpcSDK）、
`vendor/lib64/time_sync.so`、`libpxrproxyservice.so`（Vivian 追踪数据代理）、`libpvrtrackingservice.so`、`libpvrtrackingcommon.so`。
反汇编在 `track/`；新工具 `xref.py <elf> <funcs> <字符串>…`（列出引用某字符串的函数）。

---

## 一、IMU 数据格式（已确认）

### 1. 元素结构 = 扩展的 Android `sensors_event_t`

类型名 `PXR::SensorProvider::Common::sensors_event_t`，内核环形缓冲区每槽 152 字节（LiteQueue 元素 192 字节，前 152 字节进 mmap 缓冲区）。

| 偏移 | 类型 | 含义 | 依据 |
|---|---|---|---|
| 0x00 | i32 | version（Android 惯例 = sizeof） | Android 布局 |
| 0x04 | i32 | sensor | Android 布局 |
| 0x08 | i32 | **type**（1 acc、2 gyro、3 mag、6 手柄、7 tracker、10 键盘、11 ALS、12 flicker） | copro_sensor 分发 + 解析日志 |
| 0x10 | i64 | **timestamp（Vivian 时钟）** | 所有 parse 函数 |
| 0x18 | float×3 | **acc / gyro / mag 的 x、y、z** | parseImuAcc/Gyro/MagData 日志 "xyz: %f, %f, %f" |
| 0x30 | u64 | **event index（序号）**，内核用来检测丢帧 | 日志 "event index: %lu" |

其他类型：
- 键盘 IMU（10）：整数原始值 gyro×3、acc×3、温度（日志 "keyboard event. timestamp, gyro: %d,%d,%d, acc: %d,%d,%d, temp: %d"）
- ALS（11）：十几个原始整数（日志 "als event. timpstamp: %lu,%d×13, index"）
- flicker（12）：fd_raw、fd_gain、fd_exptime 等
- 手柄（6）：+0x18 u8 手柄号、+0x28 u8 序号、+0x2a u64（见 sensor-notes）

### 2. 读取流程（`MultiNodeHeadImuParse`）

客户端从 sensor provider 拿到 "headimu" 共享内存 fd → mmap 内核环形缓冲区 → `parseDataThread` 读新槽位 →
`parseSensorData` 按 type 查表分发到 `parseImuAccData` 等 → 转成 Android `ASensorEvent` 发给监听者。

### 3. 时间同步（`time_sync.so` / `/dev/copro_ts`）

- **QTimer ns = Vivian 时间戳 + offset**（`copro_to_qcom_ns`：`*out = ts + mgr->offset`，无比例系数）；反向 `qcom_to_copro_ns`。
- offset 由内核推送：`socket(AF_NETLINK, SOCK_RAW, 31)`（私有 netlink 协议 31），bind 后发送类型 0x6b 的登记消息，后台线程接收更新。
- 还有 `mcu_to_qcom_ns`（MCU 时钟，手柄等）、`get_qtimer_ns`、`set_box_timer_clean`。
- 客户端比较延迟用 `CLOCK_BOOTTIME`（7）和 `CLOCK_MONOTONIC`（1）。
- 推测：高通 QTimer 计数即 arch timer，对应 Linux `CLOCK_MONOTONIC_RAW` / BOOTTIME 的底层计数，待真机核对。

---

## 二、位姿数据通路（部分确认）

### 1. 代理层（`libpxrproxyservice.so`）

- 每类数据一个代理：`SlamCoproProxyService`、`ControllerCoproProxyService`、`HandCoproProxyService`、`EyeTrackingCoproProxyService`、
  `SwiftCoproProxyService`、`KeyboardCoproProxyService`，基类 `CoproProxyServiceBase`（类名前缀日志 "SwanCoproProxyService"）。
- 连接 Vivian 的 `brpc_tracking_svr` / `brpc_eye_tracking_svr`（LiteRPC）。
- 已知队列名：`SlamDataQueue`、`SlamPointCloudQueue`、`ConDataQueue`、`HandDataQueue`、`EyeDataQueue`、`EppDataQueue`、
  `HeadMarkerDataQueue`、`KeyboardDataQueue`、`TrackerDataQueue`、`TrackerBonesQueue`。
- `LiteQueueLooper`：线程循环 `lq_read`，把（队列名, 原始字节, 长度）交给回调 → `IPxrTransferListener`。**代理不解析数据**。

### 2. RPC：createDataChannel

`CoproProxyServiceBase::createDataChannel(u32 a, const char *name, u32 b, u32 c)`，与传感器服务**同一公共头**：

| 偏移 | 内容 |
|---|---|
| 0x00 | magic 0x1234abcd |
| 0x04 | total_len = 0x98（152） |
| 0x08 | u32，取自对象 +0x64（会话/客户端字段，待查） |
| 0x0c | **cmd = 0x23** |
| 0x10 | u32 a |
| 0x14 | u32 b |
| 0x18 | char[33] 队列名 |
| 0x58 | u32 c |

回复 24 字节，日志 "createDataChannel, ret %d, rsp.command = %d, queuename %s"。
注意：本库中没有直接调用 createDataChannel 的地方，追踪通道可能由 Vivian TrackingService 自行创建，AP 只 `connectDataChannel(name)`。
还有 `pushAndReceiveData(name, …)` 一组命令（命令号 0x1000、0x1003–0x1008 等，对应名字表在共用头文件的静态初始化里），
用于 reloc map、safety area、hand box、hand id 等控制。

### 3. 解析层（`libpvrtrackingservice.so`）

- `PriorEngineAlgorithm` 的回调把原始字节以键名 `"slam_data"` 原样转给下一层 → 说明 **SlamDataQueue 元素 = `PXR::common::algo_result_t`**。
- `HeadDataProcessor::onProcess(const algo_result_t &)`：取出头部位姿，`newTracker::setShareMemoryData` 写入给应用的共享内存，
  `updateSlamState`、延迟统计、状态机。

### 4. `six_dof` 结构（`LoggingHelper::toString(const six_dof &)`，libpvrtrackingcommon）

```c
struct six_dof {           /* 至少 0x48 字节；algo_result_t 中间隔 0x70 */
    int64_t  timestamp;    /* 0x00 */
    double   pos[3];       /* 0x08 0x10 0x18  x y z */
    double   rot[4];       /* 0x20 0x28 0x30 0x38  四元数，顺序（wxyz / xyzw）待确认 */
    uint8_t  flag40;       /* 0x40  状态（HeadDataProcessor 判断 == 1） */
    uint8_t  flag41;       /* 0x41  状态（== 1 时更新状态机） */
    uint32_t state44;      /* 0x44  SLAM 状态 */
};
```

`algo_result_t`：+0x00 一个 six_dof，+0x70 另一个 six_dof（其 timestamp 单独打印为 %ld），其余字段待查。

---

## 三、对基础层（Monado 驱动）的含义

- **IMU**：已经足够写驱动：type + Vivian 时间戳 + float xyz + 序号；时间换算 = 加 offset（offset 来自 netlink 31，或自己经 LiteRPC `vivian_timer_sync_svr` 计算）。
- **头部位姿**：Vivian 已经算好 6DoF（double 位置 + 四元数 + 时间戳），Monado 只需读 `SlamDataQueue` 并做时间换算和预测，不需要自己跑 SLAM。
- 剩余关键未知：四元数顺序、坐标系约定、`algo_result_t` 完整布局和大小、怎么让 Vivian 开始输出 SLAM（追踪服务启动命令）。

## 四、未解决

- 四元数顺序与坐标系（真机上开机单位位姿可直接判断）
- `algo_result_t` 完整结构与元素大小（可从 LiteQueueLooper 的元素大小、或 Vivian TrackingService 写入处查）
- 谁、用什么命令让 Vivian 启动 6DoF（pvrtrackingservice → brpc_tracking_svr 的启动命令）
- netlink 31 的消息格式
- `six_dof` 中 0x48–0x70 的字段（推测速度/角速度）

---

# 补充：三个缺口的结论（2026-12-10）

新增工具：`stackemu.py` / `stackemu2.py`（还原用立即数和只读常量拼在栈上的结构）、`aps2.py`（解 Android APS2 压缩重定位，用来解虚表）。

## 1. 四元数顺序与坐标系

**四元数顺序：w, x, y, z（rot[0] = w）——已确认。**
证据：`TrackingClient::getFakePose(algo_result_t*)`、`TrackingClient::getHeadTrackingData(long, six_dof*, int)`（libtrackingclient.pxr）
都是先把结构清零，再 `mov x8, #0x3ff0000000000000; str x8, [x?, #0x20]`，即只在 +0x20 写 1.0 构造单位四元数。
全库扫描：1.0 写入 six_dof 偏移 0x20 共 7 处（trackingclient 4、trackingservice 3），写入 0x38 为 0 处。

**坐标系：与应用 API（PICO 原生 / OpenXR）相同——强推断。**
证据：`PvrServiceClient::getTrackingDataExt`（libpvrserviceclient）把 six_dof 转成给应用的 float 位姿时：
- 四元数 [w,x,y,z] → `ext #4` 旋转成 [x,y,z,w] 存 +0x20（即 XrQuaternionf 顺序）
- 位置 x,y,z 原样存 +0x30
- 没有任何 `fneg` 或轴交换
因此 six_dof 就是 OpenXR 约定：右手系，+Y 上，-Z 前，位置单位推测为米。原点由追踪系统定义；
另有 `getHeadResetTrackingDataRaw`（"Raw"/reset 两种原点）。原点和单位仍需真机核对。

## 2. algo_result_t 完整布局与大小

**sizeof(algo_result_t) = 0x170（368 字节）——已确认**
（`LocalNotification::notify("head_data", p, 0x170)`、`AlgorithmManager::updateShareMemory` 里 `memcpy(..., 0x170)`）。

**SlamDataQueue 元素 = 0x20 字节头 + algo_result_t = 0x190（400 字节）**
（`AlgorithmDataListener` 的 head_data 处理器：把原始缓冲区 +0x20、+0x90 的两个时间戳原地 `coproToQTimerNs` 换算，再把 +0x20 当 algo_result_t）。
头部 +0x08 是一个时间戳（用于延迟统计），其余字段未知。

```c
struct six_dof {                 /* 0x70 bytes */
    int64_t  timestamp;          /* 0x00  Vivian 时钟（AP 收到后原地换成 QTimer ns） */
    double   pos[3];             /* 0x08  x y z */
    double   rot[4];             /* 0x20  w x y z */
    uint8_t  status40;           /* 0x40  状态（HeadDataProcessor 判断 ==1；updateShareMemory 存档） */
    uint8_t  confidence;         /* 0x41  置信度（-> sys.pxr.trackingservice.alg_confidence） */
    uint8_t  pad42[2];
    uint32_t error_type;         /* 0x44  错误类型 */
    double   plane_height;       /* 0x48  地面/平面高度 */
    uint8_t  plane_status;       /* 0x50 */
    uint8_t  relocation;         /* 0x51  重定位标志 */
    uint8_t  rest[0x1e];         /* 0x52–0x6f 未知（推测速度/角速度等） */
};

struct algo_result_t {           /* 0x170 bytes */
    struct six_dof pose;         /* 0x000  头部位姿 */
    struct six_dof pose2;        /* 0x070  第二个位姿（时间戳单独打印；推测为预测/另一参考系） */
    uint8_t  rest[0x170 - 0xe0]; /* 0x0e0  未知 0x90 字节 */
};
```
字段名依据：`LoggingHelper::toString(six_dof)` 的输出顺序；updateShareMemory 日志
"confidence or error type change [%d,%d=>%d,%d]"（新值取 +0x41、+0x44）；HeadDataBatchUtils::buildResult 日志
"in headpose:%ld,%ld,%f×7,%d,%d,palne_staus %d,plane_height %f, relocation %d"（+0x00,+0x70, rot, pos, +0x41,+0x40, +0x50, +0x48, +0x51）。

## 3. 让 Vivian 输出 6DoF 的命令

### 调用链（AP）

```
pvrtrackingservice AlgorithmManager::startTracking(int)
  → 算法对象 processAlgorithm(AlgorithmStatus=1)
  → libpxrproxyservice  createAlgorithmTransfer("head_tracking", listener) → SlamCoproProxyService
       CoproProxyServiceBase::connect()          LiteRPC connectServer(domain=A55(4), "brpc_tracking_svr")
       processAlgorithm(1):
         vtable+0x38 startDataChannel()          对每个配置队列 connectDataChannel(name)
            → vtable+0x88 createDataChannel(type, queueName, 0, channelId)     RPC cmd 0x23
            → 启动 LiteQueueLooper 读队列
         vtable+0x58 start()                     RPC cmd 0x0a
       processAlgorithm(2 或 6) → vtable+0x60 stop()   RPC cmd 0x0b
       vtable+0xb0 setStatusProp(status)
```

工厂 `createAlgorithmTransfer` 的名字：`head_tracking`(Slam)、`hand_tracking_co`(Hand)、`controller_tracking`、`swift_tracking`、
`eye_tracking`、`keyboard_tracking`、`hand_tracking_ap`(AP 侧手势，不经 Vivian)。

### 头部追踪的连接参数（全局 CoproProxyServiceSettings，0x3c280）

- LiteRPC 服务名 **`brpc_tracking_svr`**，domain **4（A55）**
- 算法 ID **0x00200002**（写在每个 RPC 公共头 +0x08）
  （同表其他常量：0x00200003/4/6/7/a，对应其他追踪类型；传感器服务对应位置是 0x00100004）

### RPC 格式（公共头同传感器服务）

```c
struct rpc_head { uint32_t magic /*0x1234abcd*/, total_len, algo_id /*0x00200002*/, cmd; };
```

| cmd | 名称 | 负载长度 | 内容 |
|---|---|---|---|
| 0x0a | START | 0x18 | head + u32 参数(+0x10) + u32(+0x14)，可选参数改写这两个字 |
| 0x0b | STOP | 0x18 | 同上 |
| 0x0e | DEINIT | 0x18 | 同上 |
| 0x15 | getLogLevel | 0x18 | |
| 0x20 | setAlgorithmParameters | 0x98 | 键值字符串 |
| 0x23 | createDataChannel | 0x98 | +0x10 数据类型码，+0x14 0，+0x18 char[33] 队列名，+0x58 通道号 |
| 0x24 | setCommonData | 变长 ≤0x3a8 | key(int) + size + data |
| 0x25 | setPropertyData | 0xd0 | key[91] + value[91] |
| 0x2005 / 0x2006 / 0x2007 / 0x200c | SLAM：reloc map info / import map available / export map files / safety area | 0x18 | |
| 0xa003 | swift setTrackerMode | 0x64 | |

回复均为 24 字节（"return = %u, opRes = %d"）。

### 数据通道配置（静态表，SlamCoproProxyService.cpp 等共用）

| 队列名 | 数据类型码 | 通道号 | 传输名 |
|---|---|---|---|
| **SlamDataQueue** | **0x9002** | **0x1000** | head_data |
| ConDataQueue | 0x9201 | 0x1003 | controller_result_data |
| HandDataQueue | 0x9101 | 0x1004 | hand_data |
| TrackerDataQueue | 0x9301 | 0x1005 | tracker_data |
| TrackerBonesQueue | 0x9302 | 0x1007 | bones_data |
| SlamPointCloudQueue | 0x9004 | 0x1008 | head_point_cloud |
| EyeDataQueue | 0x9401 | 0x1009 | eyetracking_alg_data |
| EppDataQueue | 0x9402 | 0x100a | et_epp_data |
| HeadMarkerDataQueue | 0x9005 | 0x100b | head_marker_data |
| SlamLuxData | 0x9006 | 0x100c | head_ludata |
| KeyboardDataQueue | 0x9501 | 0x100c | keyboard_data |

### 最小启动序列（推导，未验证）

1. LiteRPC 连接 A55 域的 `brpc_tracking_svr`
2. （可选）setPropertyData（0x25）：原厂会先推 property_data（如 `ro.pxr.externalfunc`、`sys.pxr.travel.mode`）
3. createDataChannel（0x23）：`{type=0x9002, name="SlamDataQueue", 0, channel=0x1000}`
4. START（0x0a）
5. 打开 LiteQueue `SlamDataQueue`，按 0x190 字节读元素，取 +0x20 起的 algo_result_t

## 仍未确定

- STOP/START 的 +0x10/+0x14 参数含义；是否必须先发 setPropertyData / setCommonData
- 头部追踪的 startDataChannel 实际连接哪几个队列（设置对象里的队列列表只部分还原）
- algo_result_t 0xe0–0x170、six_dof 0x52–0x70、元素头 0x20 字节的其余字段
- pose2（+0x70）的确切含义
- 原点、单位（米）需真机核对
