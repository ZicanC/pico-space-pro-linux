# 传感器服务还原笔记（仅本地，不发布）

来源：AP `vendor_dlkm/copro_sensor.ko`、`copro_common.ko`（带符号）、`system_ext/lib64/libsensorproviderservice.so`（MiniDebugInfo）；
Vivian `ap_sensor_service`（剥离，仅字符串）。反汇编在 `sensor/`（`s_*.s`）。

## 1. 结构

```
Vivian ap_sensor_service  ── LiteRPC 服务名 "sensor_vivian_svr" ──  AP copro_sensor.ko（内核里直接调用 literpc_*）
        │ 产生传感器元素（192 字节）                                       │
        └──────────── LiteQueue（名字由 OPEN 回复给出）──────────────▶  内核线程 lq_read
                                                                          │ 按类型分发，每元素取前 152 字节
                                       ┌──────────────────────────────────┼──────────────────────┐
                                /dev/copro_sensor (hmd)          /dev/copro_tracker        /dev/copro_ctrl
                                头显 acc/gyro/mag/als/flicker…    tracker IMU（类型 7）       手柄 IMU（类型 6）
                                       │ mmap 环形缓冲区
                     libsensorproviderservice：配置 + pushShmFd("headimu"...) 把 fd 交给客户端（追踪服务）mmap
```

copro_als.ko 是同一套模式（同样用 `fill_rpc_blob_head`）。

## 2. RPC 公共头（copro_common `fill_rpc_blob_head`）

```c
struct rpc_blob_head {        /* 16 bytes */
    uint32_t magic;           /* 0x00  0x1234abcd */
    uint32_t total_len;       /* 0x04  整个负载长度 */
    uint16_t ver;             /* 0x08  4 */
    uint16_t hdr_len;         /* 0x0a  0x10 */
    uint32_t cmd;             /* 0x0c */
};
```

所有请求经 `literpc_send_timeout(session, params, 10000 ms)` 发给 `sensor_vivian_svr`（domain A55）。

## 3. 命令

### cmd 1 OPEN_CHANNEL（请求 96 字节，回复 64 字节）

| 偏移 | 类型 | 值 / 含义 |
|---|---|---|
| 0x00 | head | cmd = 1 |
| 0x10 | u32 | elem_cnt = 128 |
| 0x14 | u32 | 0 |
| 0x18 | char[32] | inst_name = "sensor_vivian_svr" |
| 0x38 | char[32] | lq_name = "sensor_vivian_svr" |
| 0x58 | u32 | e_sz = 0xc0（192） |
| 0x5c | u16 | 标志 = 0（对应 Vivian 日志里的 is_ddr / is_flick / is_ap，位分配待查） |

回复：+0x10 u32 通道号（存 devdata+0x448），+0x18 u32 client_id（存 +0x44c，校验有效性），回复里还带实际的 LiteQueue 名（≤32 字节，存 +0x414）。
Vivian 日志对照："recevied open channel command: elem_cnt=%d, e_sz=%d inst_name=%s lq_name=%s is_ddr=%d is_flick=%d is_ap=%d"。

### cmd 2 CONFIG（请求 56 字节，回复 32 字节）

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x10 | u32 | 通道号 |
| 0x14 | u32 | 传感器类型（见下表） |
| 0x18 | u32 | client_id |
| 0x20 | u64 | 采样率（0 = 关闭） |
| 0x28 | u32×3 | ALS：again / atime / astep；FLICKER：fgain / ftime（rsvd0–2） |

### cmd 3 CLOSE_CHANNEL（请求 32 字节，回复 24 字节）

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x10 | u32 | 通道号 |
| 0x14 | u32 | 0 |
| 0x18 | u32 | client_id |

start / stop stream 不发 RPC：只是 `copro_lq_open_retry(lq_name, 5 次, 5000–7000 µs)`、`lq_getinfo` 校验 **e_sz == 0xc0**，然后启停读取线程。

## 4. 传感器类型（元素 +0x08）

由读取线程的分发逻辑、各类型计数器（速率变量 = 计数器偏移 + 0x48）和速率打印名对上：

| 类型 | 名字 | 去向 | 备注 |
|---|---|---|---|
| 1 | acc | hmd | +0x30 序号，差 ≥2 报 "acc lost frame" |
| 2 | gyro | hmd | 同上 "gyro lost frame" |
| 3 | mag | hmd | |
| 4、5 | ? | 由掩码决定 | 无计数器 |
| 6 | 手柄 IMU | ctrl | +0x18 u8 手柄号（1 / 2），+0x28 u8 序号，+0x2a u64（推测时间戳） |
| 7 | trk_imu | tracker | |
| 8 | ? | | 只计数 |
| 9 | ? | | 只计数 |
| 10 | kb_imu | | 键盘 IMU（TrackingService 有键盘红外追踪） |
| 11 | als | hmd | ioctl 里有 again/atime/astep 特殊处理 |
| 12 | flicker | hmd | ioctl 里有 fgain/ftime 特殊处理 |

## 5. 元素（LiteQueue，192 字节）

| 偏移 | 含义 |
|---|---|
| 0x08 | u32 类型 |
| 0x18 | u8 子来源（手柄号） |
| 0x28 | u8 序号（类型 6） |
| 0x2a | u64（类型 6，推测时间戳） |
| 0x30 | u64 序号 / 帧号（类型 1、2） |
| … | 数据字段（三轴值、时间戳单位）待查 |

前 152 字节被拷进 mmap 环形缓冲区，后 40 字节不出内核。

## 6. mmap 环形缓冲区（copro_common `copro_sensor_ring_buffer_init` / `ring_buffer_put`）

```c
struct csr_ring {                   /* dma_alloc_coherent，大小 = round_up(cnt*sz + 0xc0, 4096) */
    uint64_t rsv0[2];               /* 0x00  内核内部 */
    uint32_t elem_cnt;              /* 0x10 */
    uint32_t wr_cnt;                /* 0x14  单调递增写计数（原子加，先加后拷贝） */
    uint64_t kernel_ptrs[4];        /* 0x18  内核内部（下一槽位指针、大小、物理地址、dev） */
    uint32_t elem_size;             /* 0x40 */
    uint8_t  pad[0x7c];
    uint8_t  slot[];                /* 0xc0  slot[(wr_cnt-1) % elem_cnt] 为最新 */
};
```

注意：写计数先加再拷贝，读者读最新槽位可能读到写了一半的数据，需要用元素里的序号/时间戳校验。

## 7. 字符设备

- `/dev/copro_sensor`（hmd_misc）、`/dev/copro_tracker`（tracker_misc）、`/dev/copro_ctrl`（ctrl_misc），三者 ioctl 处理相同。
- ioctl：
  - `0x40016d08`：传感器配置，从用户拷 32 字节 `{type, rate(u64), ALS/FLICKER 参数}` → `sensor_config` → cmd 2
  - `0x40016d01`：设置休眠间隔 / sleep_ts
- mmap：映射对应的环形缓冲区。
- 用户态：`libsensorproviderservice` 的 `MultiNodeHeadImuDevice` / `MultiNodeTrackerImuDevice` / `MultiNodeControllerImuDevice`
  打开设备、下发配置，再用 `pushShmFd("headimu", fd, …)` 把 fd 交给共享内存注册表，由追踪服务等客户端 mmap 读取。
  （旧的 `SpiHeadImuDevice` 是另一条直接走 SPI 的路径。）

## 8. 对基础层的含义

在 Linux 上拿 IMU 的最短路径（阶段 A，复用原厂内核模块时）：
1. 直接打开 `/dev/copro_sensor`，ioctl 0x40016d08 配置 acc / gyro 采样率；
2. mmap 环形缓冲区，按 wr_cnt 读最新槽位，按类型字段分 acc / gyro。

阶段 B（自写驱动）时：用 LiteRPC 发 cmd 1 / 2 / 3，LiteQueue 读 192 字节元素即可，不需要原厂的 copro_sensor。

## 9. 未解决

- 元素数据字段（三轴数值类型和单位、时间戳时钟源）：需要看追踪服务（pvrtrackingservice / 追踪库）如何解析 "headimu" 共享内存，或真机数据
- 类型 4、5、8、9 的含义
- OPEN 标志位（is_ddr / is_flick / is_ap）的位分配，回复其余字段
- 采样率单位（Hz 还是周期）
