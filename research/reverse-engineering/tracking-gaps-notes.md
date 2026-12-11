# 头部追踪 / 时间同步：剩余缺口（仅本地，不发布）

接续 `tracking-notes.md`。标记：**【确认】** = 直接由反汇编读出；**【推断】** = 由上下文/命名推出，未逐条验证。
反汇编存放：`tsync/`（time_sync.ko 各函数）、`track/hmd_*.s`、`track/tsu_*.s`、`track/p_globinit.s`、`track/p_sdc.s`、
`track/t_starttracking.s`；新的符号表 `track/{hmd,tsu,st}.funcs`（libpxrhmdservice / vendor time_sync.so / libSlamTools.pxr）。

---

## (a) 时间同步：netlink 协议 31 与 `/dev/copro_ts`

### 1. 实现者

**`vendor_dlkm/lib/modules/time_sync.ko`**（驱动名 `bytedance_time_sync`，compatible `bytedance,copro-ts`，版本 0.1.1，
依赖 `copro_liteipc`、`qcom_ipc_logging`）。【确认】
- 全部模块里引用 `__netlink_kernel_create` 的只有它和 WLAN/调试类模块（cnss2、qca_cld3_*、k_rs_warning、trace_console）。
- `copro_reset.ko` 不是 netlink 端。
- `time_sync_probe`（0x174）：`__netlink_kernel_create(&init_net, 31, cfg)`，input 回调 = `nl_recv_msg`；
  `lite_ipc_init(0x30530705)` + `lite_ipc_register_msg_cb(ts_ipc_callback)`（失败重试 5 次，每次 1–1.5 ms）；
  `misc_register("copro_ts")`；两个 ipc_logging 上下文 `tsync_copro`、`tsync_mcu`（调试：`/d/ipc_logging/tsync_copro/log`）。
- 导出符号（给其他内核模块）：`ts_copro_to_qtimer_ns(u64 *ts)`（`*ts += offset`）、`ts_copro_get_offset(s64 *)`、
  `register/unregister_timesync_event_notifier`（原子通知链，每次算出新 offset 时以 val=1 调用，数据 = 下面 32 字节结构）。【确认】

### 2. 偏移怎么测（原理）【确认 + 部分推断】

两路时间戳配对：

| 来源 | 内容 | 进入方式 |
|---|---|---|
| Vivian（LiteIPC msg_id 0x30530705） | `vts` = 同步事件在 **Vivian 时钟**上的时间（ns）；`coproMcuOffset` | `ts_ipc_callback`（0x1370） |
| AP 用户态写 `/dev/copro_ts` | `box_qts` = 同一事件在 **高通 QTimer** 上的时间（原始 tick，19.2 MHz） | `ts_write`（0x1528） |

- `ts_ipc_callback(data, len)`（len 必须 > 4）：进入时读 `CNTVCT_EL0`，换成 ns（`×625/12`，即 19.2 MHz → ns），
  存入 3 项环 `{vts = *(u64*)(data+8), arrival_qts_ns, idx}`；`data+0x10` = `coproMcuOffset`（s64），
  `mcuToBoxOffset = coproMcuOffset + 当前 offset`，存 devdata+0xe0。【确认】
- `ts_write(buf, len ≤ 4096)`：取 `*(u64*)buf` 作为 QTimer tick，同样 `×625/12` 换成 ns = `box_qts`；同时记录写入时刻
  `AQTS` 和序号，存入 3 项环；然后立即排队 `offset_delay_worker`。【确认】
- `offset_delay_worker`（0xce8，日志名 calculate_offset）：在 Vivian 环里找 `|arrival_qts − box_qts|` 最小且 < 15 ms（0xe4e1c0）的项；
  若最小差 > 33.3 ms（0x1fcac28）或该 Vivian 样本/box 样本已用过 → 1 jiffy / 100 µs 后重试（"Timestamp not found…"）。
  匹配成功：**`offset = box_qts − vts`**（s64 ns），存 devdata+0xc8，然后向所有已登记 PID 单播 netlink，并调用通知链。【确认】
- 也就是说：一个硬件同步脉冲同时被 Vivian 侧打 Vivian 时间戳、被高通侧打 QTimer 时间戳；IPC 到达时间只用来配对（15 ms 窗口），
  不参与 offset 计算。【确认（算法）；“同一脉冲”是推断】

**`box_qts` 的来源**【确认】：`system_ext/lib64/libpxrhmdservice.so` 的 `PXR::TimeSyncManager`
（`waitForSensor` 0x3d564 按名字找 Android 传感器 **"Tsync Sensor"**；`startSensor` 0x3dd40 建事件队列并 enable；
`receiveEvent` 0x3e1e8 对每个 `ASensorEvent` 取 `timestamp`（结构 +0x10，8 字节）调用 `TimeSyncSDK::send(&ts, 8)` → `write(/dev/copro_ts)`）。
"Tsync Sensor" 由高通 Sensing Hub 提供（`vendor/lib64/sensors.qsh.so` 类 `tsync`，proto `sns_tsync_event`，事件枚举 NEAR/FAR，
日志 "tsync_event: ts=%llu, near_far=%d, distance=%f"，是照 SAR 传感器模板改的）。
推断：这是一个 GPIO 边沿事件传感器；HAL 交上来的 timestamp 是**原始 QTimer tick**（因为内核再乘 52.083）。

**Vivian 端发送者**【推断】：msg_id 0x30530705 的最高 4 位 = 3（`copro_liteipc` `lite_ipc_init_with_flags` 0x5a9c：
`domain = id>>28`、`chan = (id>>20)&0xf`，再 `get_ipc_channel`）→ ipc-domain 3 = `sh_ipc`（SH_PLC0，传感器集线器核），通道 5。
因此是 Vivian 的 sensorhub 固件（`vivian_rootfs/lib/firmware/sensorhub*.bin`，含 "Tsync"、"time_sync_test" 字样）发出，不是 Linux 侧
`vivian_timer_sync_svr`。

**更新节奏**【确认（机制）/ 未知（频率）】：没有定时器；每写一次 `/dev/copro_ts`（每个 Tsync 事件）算一次，配对成功才推送。
脉冲频率由硬件决定，静态分析拿不到。

### 3. netlink 消息格式【确认】

用户态（`vendor/lib64/time_sync.so` `ts_update_offset_netlink` 0x4768）：
`socket(AF_NETLINK=16, SOCK_RAW, 31)`；SO_SNDBUF/SO_RCVBUF = 1 MiB；`bind({nl_family=16, nl_pid=getpid(), groups=0})`。

**登记（用户 → 内核）**：缓冲区 0x410 字节
```c
struct nlmsghdr { u32 len = 0x410; u16 type = 0; u16 flags = 0; u32 seq = 0; u32 pid = getpid(); };
char payload[] = "Register callback";   /* +0x10，17 字符 + NUL */
```
> 更正：`tracking-notes.md` 里的“类型 0x6b 登记消息”是误读——0x6b 是字符串末尾的 `'k'`（`strh 0x006b, [buf+0x20]`），
> nlmsg_type 实际为 0。

内核 `nl_recv_msg`（0x720）：要求 `nlmsg_len − 16 ≥ 16`；用 `nlmsg_pid`（+0x0c）作为 PID；
payload 前 17 字节 = "Register callback" → `add_user`；前 10 字节 = "UNREGISTER" → `remove_user_by_pid`。

**应答（内核 → 用户）** `send_nl_ack`（0xa84）：`nlmsg_put(type=3 NLMSG_DONE, len=strlen+1)`，payload 为字符串
`"REGISTER_ACK"` / `"REGISTER_NACK"` / `"UNKNOWN_MSG"`（注销成功也回 REGISTER_ACK）。用户态 5 秒超时等 `REGISTER_ACK`。

**offset 推送（内核 → 用户）** `offset_delay_worker`：`nlmsg_put(portid 0, seq 0, type=3, len=0x20)`，payload：
```c
struct ts_offset_msg {     /* nlmsg +0x10 */
    int64_t  copro_offset;     /* +0x00  box_qts - vts，ns；QTimer_ns = vivian_ns + copro_offset */
    uint64_t vts;              /* +0x08  配对用的 Vivian 时间戳 */
    uint64_t box_qts;          /* +0x10  配对用的 QTimer 时间（ns） */
    int64_t  mcu_offset;       /* +0x18  mcuToBoxOffset：QTimer_ns = mcu_ns + mcu_offset */
};
```
用户态把 +0x00 存 `ts_mgr+0x48`（`copro_to_qcom_ns`/`qcom_to_copro_ns` 用），+0x18 存 `ts_mgr+0x50`（`mcu_to_qcom_ns` 用），
日志 "Received copro_offset:%lld, mcu_offset:%lld"、"copro_offset_qts:%lld, copro_offset_vts:%lld"。
进程死亡由内核在每次推送前 `find_task_by_vpid` 清理（"PID %d does not exist, del it"）。

### 4. `/dev/copro_ts`（misc，`chmod 660 system:system`，init.picovr.rc）【确认】

| 操作 | 值 | 作用 | 用户态封装 |
|---|---|---|---|
| write | ≤4096 字节，取首 u64 | 提交 box QTimer tick（见上） | `ts_send` / `TimeSyncSDK::send` |
| ioctl | `0x40016d01` | 读当前 offset（s64 ns，copy_to_user 8 字节），"Get offset %lld" | — |
| ioctl | `0x40016d02` | 读当前 QTimer（`CNTVCT×625/12` ns，8 字节） | `get_qtimer_ns` |
| ioctl | `0x40016d03` | 清空 box 时间戳环（"set box ts array clean"） | `set_box_timer_clean` / `TimeSyncSDK::cleanBoxTimer` |

（编码按 `_IOW('m', n, 1字节)` 却用作读，原样记录。）

### 5. 对基础层

主线 Linux 下最简单：AP 与 Vivian 都用 ns；需要 (1) Vivian sensorhub 的 LiteIPC 消息（domain 3 / chan 5）拿 `vts`，
(2) 高通侧的同一脉冲 QTimer 时间（原厂靠 ADSP Sensing Hub 的 tsync 传感器，主线没有；替代：直接用 IPC 到达时刻，误差为 IPC 延迟，
或找该 GPIO 能否接到 AP 侧 GPIO 中断）。

---

## (b) START(0x0a) / STOP(0x0b) 参数与启动前推送

### 1. `CoproProxyServiceBase::start/stop`（libpxrproxyservice）【确认】

`start`（0x2b818）构造 24 字节：`{0x1234abcd, 0x18, algo_id(this+0x64), 0x0a, value0=0, value1=0}`
（rodata 0xa6e0、0xa770）；`stop`（0x2bb54）同样，cmd = 0x0b（rodata 0xa718）。
若 optional 有值（+0x50 == 1），按 variant 下标（+0x48）查跳表 0x38c00（relr，值直接在文件里）：

| variant 下标 | 类型 | 动作 |
|---|---|---|
| 0 | int | value0(+0x10) = v（0x2ec78；stop 0x2fa50） |
| 3 | vector\<int\> | value0 = v[0]，value1(+0x14) = v[1]（0x2efbc；stop 0x2fdc8） |
| 其余 | float/double/其他 vector/reloc_map_info_t/nullptr/string/LogLevelSetting | 日志 "not support type"，保持 0 |

`processAlgorithm`（0x2a3cc）：status 1 → `startDataChannel()`（vtable+0x38）再 `start(arg)`（+0x58）；status 2 → `stop(arg)`（+0x60）；
arg 原样透传。`SlamCoproProxyService` 不覆盖 start/stop/startDataChannel（vtable 0x38008 经 APS2 解出均指向基类）。

### 2. pvrtrackingservice 头部追踪传什么【确认】

`AlgorithmManager::startTracking(int)`（0x7fa60）与其重试 lambda `$_0`（0x967b4）：
1. `sys.pxr.travel.mode` → `travelMode = (值 != 0)`（存 AlgorithmManager+0x28+0x2c）。
2. `processAlgorithm(0 /*INIT*/, nullopt)`（vtable+0x10）。
3. `mode = ConfigManager::getTrackingMode()`（0x80bc0）= `getConfigInt("pxr.trackingservice.trackingmode", 3) == 1 ? 1 : 3`，存 +0x180。
4. **pushData("property_data", {key="ro.pxr.externalfunc", value=property_get(…, "0")})**（0x7fec0）。
5. 重试执行 `processAlgorithm(1 /*START*/, vector<int>{mode, travelMode})`（lambda 0x96828–0x96870，variant 下标 3）。
   → **START：value0 = 追踪模式（3 = 默认，1 = 另一模式；推断 3 = 6DoF、1 = 3DoF），value1 = 旅行模式 0/1。**
6. START 成功后才逐个 `setSlamParam(key, value)`（0x80e78 → pushData("set_param") → setAlgorithmParameters 0x20）：
   `bigRoom`（配置 `sys_tracking_service_big_room`）、`dynamic_marker`（`sys_tracking_enable_dynamic_marker`）、
   `force_marker_reloc`（`sys_tracking_force_marker_reloc`）、`psensor_status`、`detect_marker`、`loop_correct`
   （`sys_tracking_enable_loop_correct`），值均为整数转字符串。

pushData 分派（`CoproProxyServiceBase::pushData` 0x2a954）：`"set_param"` → vtable+0x48 `setAlgorithmParameters`（0x20），
`"common_data"` → +0xa0 `setCommonData`（0x24），`"property_data"` → +0xa8 `setPropertyData`（0x25）。【确认】

**结论**：正常流程在 START 之前只发 **一条 setPropertyData(0x25)：`ro.pxr.externalfunc` = 属性值（默认 "0"）**；
startTracking 里没有 setCommonData；setAlgorithmParameters 在 START 之后。【确认（startTracking 路径）】
STOP：`stopTracking` 未逐条看，按同一 variant 规则；推断通常不带参数（0,0）。

（另：失败/收尾路径里对 AlgorithmManager+0xc0 对象调用 vtable+0x70("slam_library", travelMode) —— 不是 proxy 对象，推断为 AP 本地库，与 Vivian RPC 无关。）

---

## (c) `algo_result_t` 其余字段、`pose2`、队列元素头

主要证据：**`system_ext/lib64/libSlamTools.pxr.so`**（头部预测库，`HeadClientSDK` 经 dlsym 调用）
`getPredictResult(algo_result_t *in, int64 t, six_dof *out)`（0xdc4）、`getAlgoPredictResult`（0x1290）。

### 1. `pose2`（+0x70）= 上一帧位姿【确认】

`getPredictResult`：目标时刻 t（ns，×1e-9 → s）若早于 `pose.timestamp`，就在 `pose2`（ts +0x70、pos +0x78、rot +0x90）与 `pose`
之间插值，因子 `(t − t2)/(t0 − t2)`，四元数用 slerp（acos/sin，点积 > 0.9999999 时退化为线性）；
若晚于 `pose.timestamp`，用下面的速度/加速度外推。

### 2. 运动学字段（algo_result_t +0xe0 起）

| 偏移 | 类型 | 含义 | 证据 |
|---|---|---|---|
| 0x0e0 | double[3] | 线速度 v（m/s） | 外推 `p += v·dt + ½a·dt²`；`getAlgoPredictResult` 输出 `v += a·dt` 【确认】 |
| 0x0f8 | double[3] | 线加速度 a | 同上 【确认】 |
| 0x110 | double[3] | 角速度 ω（rad/s） | `|ω|`、轴角 → 增量四元数 `(cos(|ω|dt/2), ω̂ sin(…))` 【确认】 |
| 0x128 | double[3] | 推断为角加速度 | 只被拷贝并做同样的轴变换 【推断】 |
| 0x140–0x16f | — | 未知（0x30 字节） | |

### 3. `six_dof` 0x52–0x6f【部分确认】

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x50 / 0x51 | u8 / u8 | plane_status / relocation（预测时作为一个 u16 原样拷贝）【确认】 |
| 0x52–0x5f | — | 未见任何访问（推断为填充/保留） |
| 0x60 | float[3] | **头部中心偏移（杠杆臂，头部坐标系，m）**：`status40 == 1` 时用它；`status40 == 0` 时改用常量 (0, 0.075, −0.0805)（经典颈部模型）；`p_out = p + R(q)·offset`。预测输出也把 +0x60..0x6b 原样拷给 out。【确认（用法）；“头中心”是推断】 |
| 0x6c | u32 | 未知 |

### 4. 坐标轴变换（重要）【确认（libSlamTools 内）/ 推断（是否作用于应用位姿）】

`getPredictResult` / `getAlgoPredictResult` 输出时把所有向量做 `(x, y, z) → (−y, x, z)`，四元数 `(w, x, y, z) → (w, −y, x, z)`
（绕 Z 轴 90° 的基变换；位置 0x1764–0x17d0、0x10cc–0x126c）。
因此 **SlamDataQueue 里的原始位姿与给应用的位姿可能差一个绕 Z 的 90°**。`tracking-notes.md` 中“six_dof 即 OpenXR 约定”的结论
是基于 `PvrServiceClient::getTrackingDataExt`（输入已是预测后的 six_dof），对原始队列数据不一定成立——真机核对前按“需要这一变换”处理。

### 5. 队列元素 0x20 字节头【部分确认】

`AlgorithmDataListener` 的 head_data 处理（libpvrtrackingservice 0xceb48）：仅当 listener+0x54 标志 == 1 时，
把 +0x20（pose.ts）与 +0x90（pose2.ts）原地 `coproToQTimerNs`（为 0 则保持 0）；**头部 +0x08 的 i64 作为时间戳**交给
`PxrLatencyStatistics::add`（延迟统计）；其余 0x00、0x0c–0x1f 在 AP 侧无人读取。【确认】
推断：+0x08 是 Vivian 写入/发布时刻（Vivian 时钟，未被换算），+0x00 可能是序号或类型字段。

---

## (d) head_tracking 设置对象（0x3c280）与实际连接的队列【确认】

`_GLOBAL__sub_I_AlgorithmTransferBase.cpp`（0x272ec，0x2775c 起），结构由 `CoproProxyServiceSettings::~` （0x26f28）和
`CoproProxyServiceBase` 构造（0x28284）对照得出：

```c
struct CoproProxyServiceSettings {        /* 0x80 */
    std::string name;            /* +0x00 "brpc_tracking_svr"  → ProxyService(name, domain) */
    uint32_t    domain;          /* +0x18 4（A55） */
    uint32_t    algo_id;         /* +0x1c 0x00200002 → RPC 头 +0x08 */
    std::string callback;        /* +0x20 "slam_event"（日志 "callback %s"） */
    std::vector<std::string> queues; /* +0x38 → this+0x80 */
    std::vector<int> cds_types;  /* +0x50 {4, 0} → this+0x98，initCdsClient 用作 CDS（vendor.pico.hardware.cds）对象类型键 */
    std::string transfer_name;   /* +0x68 "head_tracking"；另拼出属性名 "sys.pxr.tracking.status.head_tracking" */
};
```
（+0x18 的 8 字节来自 rodata 0xa798 = `04 00 00 00 02 00 20 00`；+0x50 的元素来自 0xa7d0 = `{4, 0}`；
队列名从 rodata 0xe4b7 及立即数拼出。）

**queues = { "SlamDataQueue", "SlamLuxData", "HeadMarkerDataQueue", "SlamPointCloudQueue" }**（按此顺序）。

`startDataChannel`（0x2dff4，`p_sdc.s`）：若 `this+0x100`（mDataLoopers）已启动则直接返回；否则遍历 this+0x80 的每个名字调用
vtable+0x80 `connectDataChannel(name)`，**无条件全部连接**，任一失败即返回错误。
各队列的数据类型码/通道号见 `tracking-notes.md` 静态表：SlamDataQueue 0x9002/0x1000、SlamLuxData 0x9006/0x100c、
HeadMarkerDataQueue 0x9005/0x100b、SlamPointCloudQueue 0x9004/0x1008。

---

## 最小启动序列（更新版，推导）

1. LiteRPC 连接 A55 域 `brpc_tracking_svr`
2. INIT（processAlgorithm 0 → 基类 vtable+0x00，具体 RPC 未核）
3. setPropertyData 0x25：`ro.pxr.externalfunc` = "0"
4. createDataChannel 0x23 × 4（SlamDataQueue 必需，其余三个原厂也会建）
5. START 0x0a：value0 = 3（追踪模式），value1 = 0（非旅行模式）
6. （可选）setAlgorithmParameters 0x20：bigRoom / dynamic_marker / force_marker_reloc / psensor_status / detect_marker / loop_correct
7. 读 SlamDataQueue，元素 0x190：+0x20 起 algo_result_t；时间 + copro_offset；按需做 (x,y,z)→(−y,x,z) 变换

---

## 剩余未知

- Tsync 脉冲的频率、物理来源（哪根 GPIO、是否相机帧同步）；Sensing Hub tsync 传感器的配置在 ADSP 固件里，未分析。
- Vivian sensorhub 发出的 IPC 消息前 8 字节（+0x00..0x07）含义；`coproMcuOffset` 中 “MCU” 指哪颗芯片（推断手柄/外设 MCU）。
- tsync HAL 交给 Android 的 timestamp 是原始 tick 这一点只由内核换算反推，未在 sensors.qsh.so 里核对。
- START value0 = 1 / 3 的确切语义（推断 3DoF / 6DoF）；STOP 实际是否带参数（stopTracking 未逐条分析）；INIT（status 0）发什么 RPC。
- algo_result_t 0x140–0x16f；six_dof 0x52–0x5f、0x6c–0x6f；+0x128 是否确为角加速度。
- 元素头 0x20 字节中除 +0x08 外的字段（AP 侧无人读，需 Vivian `TrackingService` 写入处）。
- 原始队列坐标系与应用坐标系之间的 90° 绕 Z 变换是否作用于所有消费路径——需真机静止/转头核对。
- CDS 对象类型 {4, 0} 的含义。
