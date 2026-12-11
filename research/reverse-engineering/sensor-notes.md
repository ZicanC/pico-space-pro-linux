# 传感器服务还原笔记

第 1–11 节是本地分析笔记（含函数地址），第 12 节是只含协议结论的「可公开摘要」。
全部来自对 SpaceOS 6.3.1 b19307 的静态分析，没有真机数据。标注：**[确]** = 在二进制里直接读到；**[推]** = 推断。

## 0. 来源

| 侧 | 文件 | 说明 |
|---|---|---|
| Vivian | `usr/bin/ap_sensor_service` | 服务端（剥离，C） |
| Vivian | `usr/bin/ap_sensor_test` | 原厂自测客户端，会打印每种类型的字段，是字段布局的主要依据 |
| Vivian | `usr/lib/libbd_sensor_core.so`、`usr/lib/liblq.so` | 通道 / 队列创建，带导出符号 |
| Vivian | `lib/firmware/sensorhub*.bin` | 传感器 MCU 固件，只看了字符串 |
| AP 内核 | `vendor_dlkm/.../copro_sensor.ko`、`copro_als.ko`、`copro_common.ko` | 带符号 |
| AP 用户态 | `system_ext/lib64/libsensorproviderservice.so` | 打开设备、下发配置 |
| AP 用户态 | `libpvrheadimureaderclient.so`、`libpvrcontrollerreaderclient.so`、`libpvrtrackerreaderclient.so`、`libpvralsmultiimureaderclient.so` | 各类事件的解析 |

反汇编和符号表在 `sensor/`：旧的 `s_*.s`（内核），本轮新增的都以 `n_` 开头
（`n_ap_sensor_test.s`、`n_ap_sensor_service.s`、`n_bdcore.s`、`n_liblq.s`、`n_hir.s`、`n_sps.s`、`n_trkr.s`、`n_alsr.s`、`n_als_*.s`、`n_cc_*.s`）。
小工具：`sensor/n_all.sh`（整段 .text 带注释反汇编）、`sensor/n_plt.py`（PLT 名字）。

## 1. 结构

```
传感器 MCU（sensorhub，Vivian SoC 内的独立核，固件 sensorhub*.bin）
   │ 直接把事件写进 LiteQueue "imu_raw_q"（缓冲区在 sensorhub SRAM，物理地址 0x20400000）
   │ ALS / flicker 的处理结果另走 "flick_data_q"（4992 字节元素，DDR）
Vivian ap_sensor_service ── LiteRPC "sensor_vivian_svr" ── AP copro_sensor.ko / copro_als.ko
   （只负责开通道、配采样率、关通道；不经手数据）
                                         AP 内核线程 lq_read → 按类型分到 mmap 环形缓冲区
              ┌──────────────────────────┬──────────────────────┬───────────────────────┐
     /dev/copro_sensor            /dev/copro_ctrl        /dev/copro_tracker        /dev/copro_als
     类型 1 2 3 10 11 12            类型 6                   类型 7                    类型 13 14
              │ mmap
     libsensorproviderservice 打开设备并下发配置，把 fd 交给各 reader 库；reader 库 mmap 后解析
```

- 硬件 [确，sensorhub 固件字符串]：头显 IMU 是 ICM-42688（另有一版固件带 ICM-56686 驱动），磁力计 AKM09918，
  环境光 / 闪烁是 TCS3448（`sensorhub_jxw*.bin` 里换成 SIP5009）。固件里的事件名：
  `station_imu`、`tracker_imu`、`tracker_intega`、`tracker_ex`、`keyboard_imu`、`keyboard_ex`、`flicker`。
- sensorhub 固件是 nanohub 一类的框架 [推，字符串 "Bad rate 0x%08X for sensor %u"、`osEnqueuePrivateEvt`]，
  所以采样率是 Hz×1024 的定点数（见第 3 节）。
- **没有距离 / 佩戴检测传感器走这条通道** [确，类型表里没有；sensorhub 固件里也没有 proximity 字样]。
  佩戴检测要到别处找（不在本笔记范围）。

## 2. LiteRPC 服务

服务名 **`sensor_vivian_svr`**（服务端带 `-l` 本地自测参数时改叫 `sensor_vivian_svr0`）[确，service 0xc14c]。
AP 内核用 `literpc_send_timeout(…, 10000 ms)` 调用。

### 2.1 公共头（16 字节，请求和回复相同）

| 偏移 | 类型 | 值 |
|---|---|---|
| 0x00 | u32 | magic 0x1234abcd |
| 0x04 | u32 | total_len（含头） |
| 0x08 | u16 | 4 |
| 0x0a | u16 | 0x10（头长） |
| 0x0c | u32 | 请求：命令号；回复：结果码 |

服务端把 +0x08 当成一个 u32 = 0x00100004 来比较（日志叫 "node"），magic 或它不对就回 −1 [确，service 0xbf64 / 0xc0a4]。
回复的 +0x10 起 8 字节先清零。

### 2.2 cmd 1 OPEN_CHANNEL（请求 0x60，回复 0x40）

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x10 | u32 | elem_cnt（客户端都填 128） |
| 0x14 | u32 | is_ap（非 0 即真）。copro_sensor 填 0，copro_als 填 1 |
| 0x18 | char[32] | inst_name |
| 0x38 | char[32] | lq_name |
| 0x58 | u32 | e_sz。copro_sensor 填 0xc0，自测工具填 0x98，copro_als 填 0x1380 |
| 0x5c | u8 | is_ddr |
| 0x5d | u8 | is_flick |

[确：service 0xb9c4 按这个顺序打印 `is_ddr=[0x5c] is_flick=[0x5d] is_ap=([0x14]!=0)`；test 0xadd0、copro_sensor sensor_open、copro_als als_sensor_open 0xc7c 的填法一致。]

回复：

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x0c | i32 | 0 成功；−1 没有空闲用户槽（最多 32 个）或拿不到 sensor manager；−2 建通道失败 |
| 0x10 | u32 | chl_id |
| 0x18 | u32 | client_id（之后的 CONFIG / CLOSE 要带） |
| 0x1c | char[32] | LiteQueue 名：is_flick=0 时固定 **"imu_raw_q"**，is_flick=1 时固定 **"flick_data_q"** |

要点：
- 回复里的队列名是服务端写死的，和请求里的 lq_name 无关 [确，service 0xbc58]。
- 普通通道的队列由 `libbd_sensor_core` 固定建成 **元素 152 字节 × 128 个**，请求里的 e_sz / elem_cnt 不影响它 [确，bdcore 0x4d80]。
  多个客户端（AP 内核、Vivian 本地的追踪进程）读的是同一个 "imu_raw_q"。
- is_flick=1 的通道：元素 4992 字节 × 128 个，承载类型 13 / 14 [确，bdcore 0x4c44–0x4cd8]。
- 服务端在 OPEN 时拿唤醒锁 "apSensor"，CLOSE 时释放 [确，service 0xc024 / 0xc05c]。

### 2.3 cmd 2 CONFIG（请求 0x38，回复 0x18）

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x10 | u32 | chl_id |
| 0x14 | u32 | 传感器类型（0–15）；0xffffffff 且 rate=0 表示关掉这个通道上的全部传感器 |
| 0x18 | u32 | client_id |
| 0x20 | u64 | 采样率，Hz×1024；0 = 关闭该类型 |
| 0x28 | u32[4] | 参数，含义随类型（第 3 节） |

回复 +0x0c：0 成功；−1 找不到 client_id 或该类型没有传感器；−2 下发失败 [确，service 0xbcd0]。
副作用 [确，bdcore 0x56b8]：类型 1 / 2 配置时服务端先把出厂标定（bias + 3×3 修正矩阵，共 12 个整数）写给 sensorhub；类型 3 同理。
所以 AP 收到的 acc / gyro / mag 已经是做过出厂标定的值。

### 2.4 cmd 3 CLOSE_CHANNEL（请求 0x20，回复 0x18）

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x10 | u32 | chl_id |
| 0x14 | u32 | 低 8 位 = is_flick（关的是哪种通道）。copro_sensor 填 0 |
| 0x18 | u32 | client_id |

回复 +0x0c：0 / −1 [确，service 0xbe84；test 0xb174]。

其他命令号一律回 −1（"recevied unknown req"）。没有 start / stop 命令：数据流由 CONFIG 的采样率控制。

## 3. 采样率和配置参数

- 采样率单位 **Hz×1024** [推，但证据充分]：自测工具和 AP 服务用的常数是 0xfa000、0xc8000、0x7d000、0x19000，
  除以 1024 正好是 1000、800、500、100；加上 nanohub 的惯例。0x43800 = 270 Hz。
- 原厂 AP 实际下发的配置 [确，libsensorproviderservice 0x2f1cc 起的一组 lambda、0x30208]：

| 设备 | 类型 | 采样率 | 参数 |
|---|---|---|---|
| /dev/copro_sensor | 1 acc | 1000 Hz | |
| | 2 gyro | 1000 Hz | |
| | 3 mag | 100 Hz | |
| | 10 键盘 IMU | 500 Hz | |
| | 11 ALS | 270 Hz | again=512，astep=35970，atime 运行时设 |
| | 12 flicker | 270 Hz | fgain=512，ftime=500 |
| | 13 ALS 处理结果 | 270 Hz | 同 ALS（但内核不转发参数，见下） |
| /dev/copro_ctrl | 6 手柄 IMU | 1000 Hz | |
| /dev/copro_tracker | 7 tracker IMU | 运行时决定（自测工具用 1000 Hz） | |
| /dev/copro_als | 13 / 14 | 运行时决定（自测工具用 270 Hz） | |

- 参数字（RPC +0x28 起的 u32[4]，记作 p0–p3）[确，copro_sensor sensor_cfg_cmd 0x6b0、hmd_ioctl 0x2660]：
  - ALS（类型 11）：p0 = 0；p1 = again | atime<<16；p2 = astep。
  - flicker（类型 12）：p0 = fgain | ftime<<16。
  - 其他类型内核一律填 0。
- AP 的 ioctl（三个设备相同）：`0x40016d08`，32 字节
  `{u32 type; u32 pad; u64 rate; u32 q[4]}`，其中 q1 = again | atime<<16，q2 = astep，q3 = fgain | ftime<<16。
  内核把 ALS 的 q0–q2 搬到 RPC 的 p0–p2，把 flicker 的 q3 搬到 RPC 的 p0。
- `0x40016d01`：设置内核读线程的休眠间隔（u32）。
- 内核允许的类型：1 2 3 6 7 8 9 10 11 12（掩码 0xfe7）[确，sensor_config 0x59c]；13–15 的 CONFIG 也会发出去，只是内核不记状态。

## 4. 传感器类型

依据：自测工具的数据线程 0xa778（跳转表 0xe0b0）+ AP 内核线程 0x1f34 + AP 各 reader。

| 类型 | 名字 | AP 内核去向 | 备注 |
|---|---|---|---|
| 1 | 头显 acc | copro_sensor | |
| 2 | 头显 gyro | copro_sensor | |
| 3 | 头显 mag | copro_sensor | |
| 4、5 | 未使用 | 丢弃 | 自测工具当未知类型打印 |
| 6 | 手柄（"station"）IMU | copro_ctrl | |
| 7 | tracker IMU | copro_tracker | |
| 8 | tracker integrate | **丢弃** | 只在 Vivian 本地用 |
| 9 | tracker exposure | **丢弃** | 同上 |
| 10 | 键盘 IMU | copro_sensor | |
| 11 | ALS 原始通道 | copro_sensor | |
| 12 | flicker 原始采样 | copro_sensor | 一个事件带多个采样 |
| 13 | ALS 处理结果 | copro_als | 4992 字节元素，走 flick_data_q |
| 14 | flicker 处理结果 | copro_als | 同上 |
| 15 | 键盘 exposure | **丢弃** | 只在 Vivian 本地用 |

内核路由 [确，thread 0x1f34–0x2078，掩码常数 0x1c0e 在 0x1758]：类型 ≤12 且在掩码 {1,2,3,10,11,12} 里 → copro_sensor 的环；
6 → copro_ctrl；7 → copro_tracker；其余（含 8、9 和 >12）清零丢弃。

## 5. 事件格式（"imu_raw_q"，152 字节）

### 5.1 公共头 [确]

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x00 | u32 | 自测工具当 "version" 打印，用途不明 |
| 0x08 | i32 | 类型 |
| 0x0c | u32 | 采样个数（只有 flicker 用） |
| 0x10 | u64 | 时间戳，Vivian 时钟，ns |
| 0x18 | | 负载 |

### 5.2 类型 1 / 2 / 3（头显 acc / gyro / mag）[确，test 0xa980、hir 0x2e638 / 0x2e6fc]

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x18 | f32[3] | x、y、z |
| 0x24 | f32 | acc / gyro 才有的第 4 个值；AP 原样放进事件的 data[6]。[推] 温度 |
| 0x30 | u64 | 序号，逐个加 1（内核发现差 ≥2 报 "lost frame"） |

AP 的 reader 对 x / y / z **不做任何换算或换轴**，直接拷进 `ASensorEvent`。单位 [推]：m/s²、rad/s、µT（nanohub 惯例；无法从 AP 侧证实）。

### 5.3 类型 6（手柄 IMU）和类型 10（键盘 IMU）——紧凑、非对齐 [确]

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x18 | u8 | 类型 6：1 = 左，2 = 右；类型 10：设备号 |
| 0x19 | s16[3] | gyro 原始值 |
| 0x1f | s16[3] | acc 原始值 |
| 0x25 | s16 | 温度原始值 |
| 0x27 | u8 | 计数（AP reader 拿它做延迟统计的索引） |
| 0x28 | u8 | 帧序号（内核和自测工具用它查丢帧） |
| 0x29 | u8 | 标志：bit0、其余位（含义不明） |
| 0x2a | u64 | 第二个时间戳（设备侧采样时间），也是 Vivian 时钟 |
| 0x32 | u16 | 不明 |
| 0x34 | u16 | 不明 |

- 手柄的换算 [确，libpvrcontrollerreaderclient 0x21544–0x21600]：gyro = raw × 0.0010652645 × (−2, +2, −2) rad/s；
  acc = raw × 0.0047900393 × (−2, +2, −2) m/s²；温度 = raw / 132.48 + 25 ℃。
  两个系数就是 ±2000 dps、±16 g 的 16 位刻度，再乘 2（即 ±4000 dps、±32 g 量程 [推]）。符号翻转是换到追踪算法的坐标系。
- 键盘 IMU：头显 reader 不换算，把 7 个 s16 原样转成 float 交上去 [确，hir 0x2ea90]。
- 之前笔记里 "+0x28 是序号、+0x2a 是时间戳" 和 "+0x27 是计数" 两种读法并不矛盾：两个字节都在。

### 5.4 类型 7（tracker IMU）[确，trkr 0x1ec7c；自测工具 0xabfc 只打印 acc]

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x18 | u8 | tracker 号 |
| 0x1a | u8 | 帧序号 |
| 0x1c | u64 | 第二个时间戳（非对齐），Vivian 时钟 |
| 0x28 | s16[3] | gyro，× 0.0010652645 × 2 rad/s，不翻符号 |
| 0x2e | s16[3] | acc，× 0.0047900393 × 2 m/s² |
| 0x34 | u16[3] | 磁力计，(raw − 32768) / 10.24 |
| 0x3a | s16 | 温度，raw / 132.48 + 25 ℃ |

### 5.5 类型 8、9、15（只在 Vivian 侧可见）[确，test 0xac34 / 0xac6c / 0xaca4；含义 [推]]

- 类型 8 tracker integrate：+0x18 u8 号；+0x28、+0x29、+0x2a 三个 u8。
- 类型 9 tracker exposure、类型 15 键盘 exposure：+0x18、+0x19、+0x1a、+0x1b 四个 u8；+0x1c u64。

### 5.6 类型 11（ALS 原始）[确，hir 0x2e7b8、test 0xad14]

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x18 | u16 | [推] 当前 again |
| 0x1a | u16 | [推] 当前 atime |
| 0x1c | u16 | [推] 当前 astep |
| 0x20 | f32 | 不明 |
| 0x28 | u64 | 不明 |
| 0x30 | u16[13] | 13 个光谱通道原始值 |
| 0x4c | u32 | 状态（自测工具打印为 "sta"） |

AP 把通道 {0,1,3,4,6,8,9,10} 放进 data[0..7]，{2,5,7,11,12} 放进 data[8..12]。哪个通道对应哪个滤光片未知。

### 5.7 类型 12（flicker 原始）[确，hir 0x2e990 / 0x2dcf0、test 0xa9d4]

+0x0c 是采样个数 n；从 +0x18 起每 10 字节一个采样：

| 偏移 | 类型 | 含义 |
|---|---|---|
| +0 | u16 | raw |
| +2 | u16 | gain |
| +4 | u16 | ftime |
| +6 | u16 | 不明（AP 也取了） |
| +8 | u8 | 状态 |

一个事件最多 12 个采样（152 字节放得下的上限）。第 i 个采样的时间 = 事件时间戳 + i × 步长；
**步长有两个说法**：AP reader 用 50 µs，Vivian 自测工具用 500 µs。未定。

### 5.8 类型 13 / 14（处理结果，"flick_data_q"，4992 字节）[确，alsr 0x1ec24 / 0x1ee38、test 0xa864]

公共头相同（+0x08 类型，+0x10 时间戳）。

| 偏移 | 类型 | 类型 13（ALS） | 类型 14（flicker） |
|---|---|---|---|
| 0x18 | i32 | cct（色温） | 是否有闪烁 |
| 0x1c | i32 | luxIdx | 频率 |
| 0x20 | f32 | 不明（自测工具打印） | fmi |
| 0x28 | u64 | | PeakTimeStamp |
| 0x1364 | f32[3] | "axis" 三个值 | |
| 0x1370 | u32 | flags | flags |

0x30–0x1363 之间（约 4.9 KB）没有被 AP 读取，[推] 是原始采样缓存。

## 6. 时间戳、坐标系、校准

- 时间戳 [确]：所有事件的 +0x10（以及类型 6 / 7 / 10 的第二时间戳）都是 Vivian 时钟的 ns；
  AP 的 reader 统一用 `TimeSyncSDK::vivianToQTimeNs` 换到 QTimer 时间（偏移量的来源见 tracking / timesync 笔记）。
- 坐标系：头显 acc / gyro / mag 在 reader 层不换轴 [确]；它们相对头显外壳的朝向、以及追踪算法里用的外参，这一轮没有查到。
  手柄有 (−, +, −) 的符号翻转 [确]，tracker 没有 [确]。
- 校准：出厂 bias / 修正矩阵在 CONFIG 时由 Vivian 写进 sensorhub（2.3 节），文件名模板里是
  `icm4x6xx_{accel,gyro}_platform.*.fac_cal.{bias,corr_mat}`、`akm0991x_*` [确，bdcore 字符串]。在线零偏估计不在这条通道里。
- Vivian 服务端还有一个巡检线程：读 `/sys/kernel/sensorhub_debug/boot_status`，IMU 一直没就绪就对 sensorhub 做 core-only reset [确，service 0xb718–0xb7f8]。

## 7. LiteQueue 元素大小

`liblq.so` 的 `lq_buffer_size(e_sz, cnt)` = round_up(round_up(e_sz, 64) × cnt + 0x40, 4096) [确，0x1be0]。
槽位大小是 e_sz 向上取整到 64：

- "imu_raw_q"：事件 152 字节 → 槽位 **192 字节**。AP 内核 `lq_getinfo` 校验的 0xc0 就是这个数；后 40 字节是填充，不是数据。
- "flick_data_q"：4992 已经是 64 的倍数。

## 8. AP 内核驱动

### 8.1 mmap 环形缓冲区（copro_common）[确，ring_buffer_put 0x3c、copro_sensor_ring_buffer_init 0x178]

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x00 | u64[2] | 内核内部 |
| 0x10 | u32 | elem_cnt |
| 0x14 | u32 | wr_cnt：开始写之前原子加 1 |
| 0x18 | u64 | 写指针：下一个要写的槽位的内核虚拟地址，**拷贝完成后**才更新 |
| 0x20 | u64 | 基址：slot[0] 的内核虚拟地址 |
| 0x28 | u64 | 分配大小 = round_up(cnt × size + 0xc0, 4096) |
| 0x30 | u64 | 物理地址 |
| 0x38 | u64 | 内核内部 |
| 0x40 | u32 | elem_size |
| 0xc0 | | slot[elem_cnt]，第 c 次写入落在 slot[(c−1) % cnt] |

- copro_sensor 的三个环：152 × 400，映射大小 0xf000 [确，三处 init 调用 (152, 400)]。
- copro_als 的环：4992 × 50 [确]。
- mmap 允许映射长度 ≤ 分配大小，必须页对齐 [确，copro_sensor_ring_mmap 0x2dc0]。
- **原厂 reader 的读法** [确，hir parseDataThread 0x2be3c]：固定 mmap 0xf000，要求 elem_size == 152；自己保存一个"读位置"（初值 = 基址），
  循环比较读位置和 +0x18 的写指针，不相等就从 `映射 + 0xc0 + (读位置 − 基址)` 拷 152 字节、读位置前进一格（到末尾回绕）。
  也就是说它把头里的两个内核指针当游标用，不看 wr_cnt。因为写指针在拷贝完成后才更新，这种读法不会读到写了一半的槽位。
- 轮询间隔由属性 `persist.pxr.sensor_provider_service.head_imu_sleep_us` 控制，另有 epoll 模式。

### 8.2 copro_als.ko [确，als_sensor_open 0xc7c、copro_als_thread 0x23bc]

同一个 RPC 服务的第二个客户端：OPEN 填 elem_cnt=128、is_ap=1、e_sz=0x1380、is_ddr=1、is_flick=1，得到 "flick_data_q"；
线程每次 lq_read 一个 4992 字节元素，只接受类型 13 / 14，整块放进自己的环（`/dev/copro_als`，ioctl 和 mmap 同上）。
10 秒收不到数据会报错。

## 9. AP 用户态

- `libsensorproviderservice`：四个设备类各开一个节点（`/dev/copro_sensor`、`copro_ctrl`、`copro_tracker`、`copro_als`），按第 3 节的表发 ioctl，
  再把 fd 交给客户端进程。
- reader 产出 `ASensorEvent`（104 字节）[确，hir 0x2de5c]：sensor 字段固定 1000；type 字段：gyro=1、acc=2、mag=4、ALS=0x1000、flicker=0x1001、键盘 IMU=0x1002；
  timestamp = 换算后的 QTimer ns。mag 的 data[3] 固定写 −9.0。
- 头显 reader 认识的类型只有 1、2、3、10、11、12 [确，分发表 0x36b30]。

## 10. 和 pico-copro/src/sensor.c 的对照

一致的部分：ioctl 号和 32 字节结构、环头的 +0x10 / +0x14 / +0x40 / +0xc0、事件 152 字节、类型号 1 2 3 6 7 10 11 12、+0x10 时间戳、类型 1–3 的 float xyz 和 +0x30 序号。

不一致或缺失：

| # | 现状 | 应该是 | 影响 |
|---|---|---|---|
| 1 | 采样率注释写"大概是 Hz"；`copro-cli imu` 默认直接传 500 | Hz×1024；原厂用 1000 Hz | 现在等于请求 0.49 Hz，很可能被 sensorhub 拒绝或给出极低速率 |
| 2 | `pc_sensor_parse` 对所有类型都按 float xyz 解 | 只有 1–3 是 float；6 / 7 / 10 是紧凑的 s16，11 / 12 另有布局 | 手柄、tracker、键盘、ALS、flicker 的值全错 |
| 3 | 配置只能传 type 和 rate，参数恒为 0 | ALS 要 again / atime / astep，flicker 要 fgain / ftime | ALS / flicker 配不出有效设置 |
| 4 | 读环只看 wr_cnt，最新一条要等下一条开始写才放行 | 用 +0x18 写指针可以判断最新一条是否拷完 | 每条多等一个事件间隔；环里只有一路低频数据时（比如只连一只手柄、或只开 mag）最后一条会一直压着 |
| 5 | 类型枚举缺 8、9、13、14、15 | 补上，并注明 8 / 9 / 15 原厂内核不转发 | 文档性 |
| 6 | 最小长度检查 0x38 | tracker 字段到 +0x3b，取 0x40 | 边界 |
| 7 | 没有 `/dev/copro_als` 支持 | 4992 字节事件，槽缓冲区 152 不够 | 拿不到 ALS / flicker 处理结果（未放进 patch） |
| 8 | 只支持经原厂内核驱动的路径 | 阶段 B 需要自己发 OPEN / CONFIG / CLOSE 并读 "imu_raw_q"（槽位 192，取前 152） | 未放进 patch，协议见第 2、7 节 |

建议改动在 **`sensor/pico-copro-sensor.patch`**（对 pico-copro 目录 `patch -p1`），覆盖上表 1–6：

- `PC_SENSOR_HZ(hz)` 宏；`copro-cli imu [n] [hz]` 改成按 Hz 传、默认 1000。
- `struct pc_sensor_event` 增加 count、temperature、source、raw_gyro / raw_acc、gyro / acc（按原厂 reader 的系数和符号）、mag、timestamp_dev；
  `pc_sensor_parse` 按类型解析；新增 `pc_sensor_als_raw()`、`pc_sensor_flicker_sample()`。
- 新增 `pc_sensor_config_als()`、`pc_sensor_config_flicker()`。
- 读环时用写指针判断"已拷完的条数"；指针不可用（为 0 或不成整数格）时退回原来的保守行为，所以旧测试不变。
- 测试新增 `test_sensor_ring_ptr`、`test_sensor_types`。

验证情况：在 pico-copro 的临时副本上打了 patch，`make check` 通过（115 项，原来 90 项），无编译警告；`patch -p1 --dry-run` 对当前 pico-copro 能干净应用。
**没有改动 pico-copro 本身。** 新字段的数值正确性只和本笔记的静态结论一致，没有真机数据核对。

## 11. 未确认

1. 头显 acc / gyro / mag 的单位和轴向（reader 不换算；推测是 SI 单位、已做出厂标定）。+0x24 是否是温度。
2. flicker 采样间隔：50 µs（AP）还是 500 µs（Vivian 自测工具）。
3. ALS 原始事件里 13 个通道和滤光片的对应关系，+0x20 / +0x28 的含义；类型 13 的 "axis" 三个值是什么。
4. 类型 6 / 10 的 +0x29 标志位、+0x32 / +0x34 两个 u16；类型 8 / 9 / 15 各字节的含义。
5. 手柄、tracker 原始值"再乘 2"对应的真实量程（推测 ±4000 dps / ±32 g）。
6. tracker（类型 7）和 ALS 处理结果（13 / 14）在 AP 上实际配的采样率（运行时由 feature mode 决定）。
7. 事件 +0x00 的 "version" 字段。
8. is_ap / is_ddr 两个标志在 Vivian 内核 sensor_core 驱动里的具体效果（该驱动编进内核，没有单独的模块可看）。
9. 佩戴检测 / 距离传感器不在这条通道上，来源另查。
10. 以上全部没有真机抓包验证。

## 12. 可公开摘要

以下只描述线上协议，可以单独拿出去用。

**通道**：AP 通过名为 `sensor_vivian_svr` 的 RPC 服务向协处理器申请传感器数据通道；数据本身经共享内存队列传输，RPC 只做开通道、配采样率、关通道。

**RPC 消息头**（16 字节，小端）：`u32 magic = 0x1234abcd; u32 total_len; u16 4; u16 0x10; u32 cmd`。回复用同样的头，最后一个字段是结果码（0 成功，负数失败）。

**命令**

| cmd | 请求 | 回复 |
|---|---|---|
| 1 开通道 | 0x60 字节：+0x10 u32 元素个数；+0x14 u32 is_ap；+0x18 char[32] 实例名；+0x38 char[32] 队列名；+0x58 u32 元素大小；+0x5c u8 is_ddr；+0x5d u8 is_flick | 0x40 字节：+0x10 u32 通道号；+0x18 u32 客户端号；+0x1c char[32] 实际队列名 |
| 2 配置 | 0x38 字节：+0x10 u32 通道号；+0x14 u32 传感器类型；+0x18 u32 客户端号；+0x20 u64 采样率；+0x28 u32[4] 参数 | 0x18 字节 |
| 3 关通道 | 0x20 字节：+0x10 u32 通道号；+0x14 u32 is_flick；+0x18 u32 客户端号 | 0x18 字节 |

- 普通通道的队列名固定是 `imu_raw_q`，事件 152 字节，队列槽位 192 字节（按 64 字节对齐），128 个槽位。
- is_flick 通道的队列名固定是 `flick_data_q`，事件 4992 字节。
- 采样率是 Hz×1024 的定点数，0 表示关闭；类型填 0xffffffff 且采样率 0 表示全部关闭。
- ALS 的参数：p1 = 增益 | 积分次数<<16，p2 = 积分步长。flicker 的参数：p0 = 增益 | 采样时间<<16。

**传感器类型**：1 加速度，2 陀螺仪，3 磁力计，6 手柄 IMU，7 tracker IMU，8 tracker integrate，9 tracker exposure，10 键盘 IMU，11 环境光原始值，12 闪烁原始值，13 环境光处理结果，14 闪烁处理结果，15 键盘 exposure。

**事件公共头**：+0x08 i32 类型；+0x0c u32 采样个数（仅类型 12）；+0x10 u64 时间戳（协处理器时钟，纳秒）；+0x18 起为负载。

**负载**

| 类型 | 布局 |
|---|---|
| 1、2 | +0x18 f32 x、y、z；+0x24 f32（附加值）；+0x30 u64 序号 |
| 3 | +0x18 f32 x、y、z；+0x30 u64 序号 |
| 6、10 | +0x18 u8 设备号（手柄：1 左 2 右）；+0x19 s16[3] 陀螺仪；+0x1f s16[3] 加速度；+0x25 s16 温度；+0x27 u8 计数；+0x28 u8 帧序号；+0x29 u8 标志；+0x2a u64 设备时间戳 |
| 7 | +0x18 u8 设备号；+0x1a u8 帧序号；+0x1c u64 设备时间戳；+0x28 s16[3] 陀螺仪；+0x2e s16[3] 加速度；+0x34 u16[3] 磁力计；+0x3a s16 温度 |
| 11 | +0x18 u16[3] 设置回显；+0x30 u16[13] 光谱通道；+0x4c u32 状态 |
| 12 | 从 +0x18 起每 10 字节一个采样：u16 原始值、u16 增益、u16 采样时间、u16 保留、u8 状态、u8 填充 |
| 13 | +0x18 i32 色温；+0x1c i32 照度索引；+0x1370 u32 标志 |
| 14 | +0x18 i32 闪烁标志；+0x1c i32 频率；+0x20 f32 调制指数；+0x28 u64 峰值时间；+0x1370 u32 标志 |

**原始 IMU 的换算**（类型 6、7）：陀螺仪 raw × 0.0010652645 × 2 rad/s，加速度 raw × 0.0047900393 × 2 m/s²，温度 raw / 132.48 + 25 ℃，
tracker 磁力计 (raw − 32768) / 10.24。手柄的三轴符号为 (−, +, −)。

**原厂配置**：头显加速度和陀螺仪 1000 Hz，磁力计 100 Hz，手柄 IMU 1000 Hz，键盘 IMU 500 Hz，环境光和闪烁 270 Hz。

**尚未验证**：以上均为静态分析结论，未经真机核对；头显 IMU 的单位和轴向、闪烁采样间隔、光谱通道的定义仍不确定。
