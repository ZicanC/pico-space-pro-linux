# LiteQueue 还原笔记（仅本地，不发布）

来源：`vendor_dlkm/copro_litequeue.ko`、`vendor/lib64/lite_queue.so`（AP 用户态，MiniDebugInfo）、
`system_ext/lib64/libpxrfwcommon.so`（`PXR::common::LiteQueueSDK`，dlopen `lite_queue.so`）、Vivian `liblq.so` 及各服务。
反汇编在 `lq/`（`k_*.s` 内核，`u_*.s` 用户态），工具 `lq/krange.py`（按符号地址区间反汇编 .ko，不会截断）。

注：`vendor/lib64/liblqe.so` 是高通的链路质量估计库（QMI），和 LiteQueue 无关。

## 1. 概念

- **队列只由 Vivian 创建**（AP 侧 `LITE_QUEUE_IOCTL_CREATE` 直接报 "Creating litequeues on the AP side is not supported"）。
- 两个"实例"（两张表，各最多 128 个队列）：
  - **COPRO 实例**：队列缓冲区在 Vivian 内存里。表和缓冲区都在 PCIe 区域 19 `AP_SH_LITEQUEUE_SM`（BAR4+0x7c0_0000，Vivian 0x2_13c0_0000，4 MiB，= Vivian DT `litequeue_buffer`）。
  - **AP 实例**：队列缓冲区在 AP 内存里。AP 上线时 `copro_buffer_alloc(16 MiB)`，用 liteipc 命令把地址告诉 Vivian；Vivian 远程创建队列（`lq_create_remote`），经 PCIe/HDMA 往里写。
- 队列名、元素大小、数量都由 **AP 在服务 RPC 里指定**（例：`ap_sensor_service` 的 open channel 命令带
  `elem_cnt / e_sz / inst_name / lq_name / is_ddr / is_flick / is_ap`），Vivian 创建后 AP 按名字打开。

## 2. 表项格式（两张表相同，每项 0x30 字节）

```c
struct lq_tbl_entry {
    char     name[32];     /* 0x00 */
    uint32_t e_sz;         /* 0x20  元素大小，必须 8 字节对齐 */
    uint32_t e_cnt;        /* 0x24  元素个数 */
    uint64_t addr;         /* 0x28  COPRO 表：Vivian 物理地址（guest_phy）；AP 表：AP 内存 DMA 地址 */
};
```

COPRO 表：AP 用 `copro_pci_target_to_addr` 把 guest_phy 换成 BAR 映射地址。
in-use 位图在 AP 驱动私有结构里（不在共享内存）。

## 3. 队列缓冲区格式

```c
struct lq_buffer {
    uint32_t wr_idx;       /* 0x00  写索引，生产者更新 */
    uint8_t  rsv[0x3c];    /* 0x04 */
    uint8_t  elem[];       /* 0x40  e_cnt 个 e_sz 字节的槽位 */
};
/* 映射大小 = round_up(e_sz * e_cnt + 0x40, 4096) */
```

语义：**单生产者、多消费者、可覆盖的环形队列**。
- 生产者：本地写索引 → memcpy 元素（处理回绕）→ `dmb oshst` → 写回 `wr_idx`。**没有满检查**，旧数据被覆盖。
- 消费者：**读索引在各自句柄里**（不在共享内存），生产者不知道有谁在读，无反压。
  - 可读数 = (wr_idx − rd) mod e_cnt；读 min(可读, 请求) 个，处理回绕，`dmb oshld`。
  - 用户态 `lq_open` 打开时把 rd 设为当前 wr_idx：**从最新开始读，不读历史**。
- 慢读者落后超过 e_cnt 会读到被覆盖的数据，库里没有检测（需要元素里自带时间戳/序号自行判断）。

## 4. AP 用户态接口

设备 `/dev/lq`（misc），ioctl 类型 `'l'`（编号直接比较，不带大小）：

| 命令 | 值 | 说明 |
|---|---|---|
| CREATE | 0x6c01 | AP 侧不支持 |
| OPEN | 0x6c02 | 参数 48 字节：`name[32]` + 返回 e_sz / e_cnt 等；返回值作为 mmap 偏移 |
| (未用) | 0x6c03 | |
| CLOSE | 0x6c04 | |
| WAKEUP | 0x6c05 | 唤醒 / 检查挂起状态 |

mmap：
- 偏移 = 魔数 **0x12345** → 映射一页状态共享内存（online、PCIe stall、计数等，用户库在每次操作前检查）。
- 其他偏移 → 按 OPEN 返回的映射号映射对应队列。COPRO 队列用 `remap_pfn_range` 映射 BAR（设备内存属性），AP 队列用 `dma_mmap_attrs`。

用户库 `lite_queue.so` 导出：`lq_open / lq_close / lq_read / lq_write / lq_getinfo / lq_get_avail_cnt`，
读写完全在用户态对映射内存操作，不进内核。最多 64 个打开的句柄。

内核里同名函数（`lq_open` 等，EXPORT_SYMBOL）给 copro_sensor、copro_als、vivid 等内核模块用，算法相同。

## 5. 控制通道

- liteipc，消息 ID **0x22231308**（liteipc 消息首字 = 服务 ID；其他已知：bootsrv 0x10630f01，断电通知 0x130d）。
- 建 AP 实例命令负载（4 个 u32）：
  `[0..1] = 64 位 IOVA，[2] = 大小 >> 14（16 KiB 单位），[3] = 0x20 | (实例类型 & 3) << 14 | 队列数 << 16`
- 回复：首字为 0x22231308，第 4 字低 4 位 = 1 表示回复，其余为状态码。

## 6. 数据流示例：IMU

```
AP copro_sensor ──LiteRPC──▶ Vivian sensor_vivian_svr: "open channel (lq_name, e_sz, e_cnt, is_ap…)"
Vivian ap_sensor_service: lq_create_remote / lq_create … → 登记到 AP 表或 COPRO 表
AP copro_sensor: lq_open(lq_name)（"lq channel verified: lq_name, e_sz, e_cnt"）→ 内核线程 lq_read
             → 自己的 ring buffer → /dev/copro_sensor、/dev/copro_tracker mmap → libsensorproviderservice
```

位姿 / 手势 / 眼动：`libpxrproxyservice` 经 LiteRPC `createDataChannel` 拿到队列名，用 LiteQueueSDK 直接在用户态读。

## 7. 对基础层的含义

- 格式极简：一张 0x30 字节表 + 每队列一个 u32 写索引 + 定长槽位。在主线 Linux 上：
  - 内核只需要提供"把 BAR4 区域 19 或一块 DMA 内存映射给用户态"的能力（甚至可以用 UIO / 通用 PCI mmap 原型验证）；
  - 读写逻辑可以全部放在用户态库里，几十行代码。
- 真正需要的是**各服务 RPC 的命令格式**（怎么让 Vivian 创建队列、队列元素的结构），这是下一步。

## 8. 未解决

- OPEN 的 48 字节参数中除 name 之外字段的精确偏移
- 状态共享内存页（0x12345）的字段
- AP 实例中 Vivian 怎么写入（HDMA 还是 outbound iATU 直写）
- `is_ddr` / `is_flick` 标志的含义
- 各队列元素结构（IMU、6DoF、手势、眼动）
