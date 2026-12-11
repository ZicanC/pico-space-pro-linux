# copro_virtio 还原笔记（仅本地，不发布）

来源：`vendor_dlkm/copro_virtio.ko`（AP 侧）、`system_dlkm/virtio_rpmsg_bus.ko`（GKI 原版）、Vivian 设备树。
反汇编：本目录 `virtio/*.s`，工具 `virtio/kannot.py`（.ko 重定位标注）。

## 1. 角色

- AP = virtio **driver（master）**：跑 GKI 原版 `virtio_rpmsg_bus`，分配 vring 和 rpmsg 缓冲区。
- Vivian = virtio **device（slave）**：准备资源表，消费 AP 分配的 vring。
- 结构上和 remoteproc 很像，只是传输走 PCIe，资源表格式是私有的。

## 2. 设备树

AP（dtbo_064 等，`Pico. swan-*` 板）：
```
copro,virtio_a55_vdev { compatible = "bytedance,copro-virtio"; label = "a55_master_vdev"; type = <0>; }   // 启用
copro,virtio_sh_vdev  { label = "sh_slave_vdev";  status = "disabled"; }
copro,virtio_scp_vdev { label = "scp_slave_vdev"; status = "disabled"; }
a55_ipc  { compatible = "bytedance,copro-ipc"; ipc-domain = <2>; channel-count = <3>; busy-retry-cnt = <5000>; ... }
scp_ipc  { ipc-domain = <1>; channel-count = <3>; }
sh_ipc   { ipc-domain = <3>; channel-count = <3>; }
pcie_ipc { ipc-domain = <4>; channel-count = <9>; }
sh_ipc1  { ipc-domain = <5>; channel-count = <3>; busy-retry-cnt = <100>; }
lite_ipc { compatible = "bytedance,lite-ipc"; tx-chan-idx = <2>; rx-chan-idx = <2>; }
```

Vivian（`vivian_swan.dts`）：
```
brpc_AP_slave_vdev {
    compatible = "bytedance,byterpc_vdev"; label = "AP_slv_vdev";
    type = <1>;            /* slave */
    vring_num = <0x200>;   vring_buf_sz = <0x400>;   align = <0x10>;
    peer = <5>;            /* = AP，和 LiteRPC 域 ID 一致 */
    rpmsg_chans {          /* 地址是 Vivian 视角；AP 视角 src/dst 互换 */
        tty_ctrl          { chan_name = "rpmsg-tty-channel"; src = <0x402>; dst = <0x401>; };  // copro_vtty
        server_ctrl       { chan_name = "brpc_server";       src = <0x406>; dst = <0x405>; };
        clnt_ctrl         { chan_name = "brpc_client";       src = <0x404>; dst = <0x403>; };
        rpmsg_chrdev_ctrl { chan_name = "rpmsg_chrdev:A55";  src = <0x407>; dst = <0x408>; };  // LiteRPC
    };
};
```

Vivian 物理内存中与 AP 相关的区域：

| 名字 | 地址 | 大小 |
|---|---|---|
| `ap_pcie` | 0x2_1240_0000 | 1 MiB |
| `vivian_pcie_rsc_tbl` | 0x2_1250_0000 | 8 KiB（资源表） |
| `sh_brpc_rsc_tbl` | 0x2_1350_0000 | 8 KiB |
| `litequeue_buffer` | 0x2_13c0_0000 | 4 MiB |
| `v_a55_log` / `v_a55_console` | 0x2_1207_0000 / 0x2_122f_0000 | 2 MiB / 128 KiB |

## 3. 启动握手

1. AP 的 copro_virtio probe 时申请一个 IPC 通道（"rsc_tbl_ready"），注册中断。
2. Vivian 准备好资源表后，经该 IPC 通道发送 **0xa55**。
3. AP 的 `rsc_tbl_ready_work`：`copro_ipc_recv_msg` 读到 0xa55 → `copro_ipc_clear_ack` → `set_rsc_tbl_ready(1)`。
   收到别的值打印 "UNKNOWN recv_data"；重复收到则重新初始化 virtio。
4. `set_rsc_tbl_ready` 用 `copro_pci_get_region(15)`（a55；sh 为 17）拿到资源表在 PCIe BAR 中的映射，解析后 `register_virtio_device`。
5. PCIe link down/up、PM suspend/resume 会触发反初始化/重新初始化（`copro_virtio_pcie_notify`、`copro_virtio_pm_notify`）。

## 4. 资源表格式

表 = 若干个 0x378（888）字节的条目，条目 0 的首字段是条目总数。

```c
struct cvdev_rsc {                     /* 0x378 bytes */
    uint32_t cvdev_cnt;                /* 0x000  条目数（看条目 0） */
    uint32_t rsv0;                     /* 0x004 */
    int32_t  chan_cnt;                 /* 0x008  rpmsg 通道数，<= 9 */
    uint32_t rsv1;                     /* 0x00c */
    uint64_t shm_phys;                 /* 0x010 */
    uint64_t shm_size;                 /* 0x018 */
    uint32_t peer_domain;              /* 0x020 */
    uint32_t peer_ipc_ep;              /* 0x024 */
    uint32_t peer_ipc_tx_chan;         /* 0x028 */
    uint32_t peer_ipc_rx_chan;         /* 0x02c */
    struct {                           /* 0x030 起，每个 0x28 */
        char     name[32];
        uint32_t src;
        uint32_t dst;
    } chans[];                         /* 到 0x170 为止可放 8 个；第 9 个会和下面重叠 */
    /* 0x170: vdev 资源（AP 保存其指针） */
};

struct cvdev_vdev_rsc {                /* 位于条目 + 0x170 */
    uint8_t  status;                   /* +0x00  virtio 状态字节，AP 直接读写 */
    uint32_t num;                      /* +0x04  vring 描述符数 */
    uint32_t align;                    /* +0x08 */
    /* +0x10 起：每个 vring 0x20 字节的描述（AP 写入 vring 的 DMA 地址、num、align） */
    /* +0x50: uint64 rpmsg 缓冲区 DMA 地址（AP 在 DRIVER_OK 时写入） */
    /* +0x68: uint32 rpmsg 缓冲区总大小 = num_bufs * buf_size（同上） */
};
```

注：`rsc_tbl_dump` 在循环里没有移动指针，永远打印条目 0（原厂代码的小 bug）。
`+0x10` 之后 vring 描述的精确字段还需要再核对（`master_virtio_find_vqs`）。

## 5. virtio 层

- `get_features` 固定返回 `1 << 33`（`VIRTIO_F_VERSION_1`），**没有 `VIRTIO_RPMSG_F_NS`**：通道全部来自资源表，不用 rpmsg 名字公告。
- `finalize_features` 空实现；`get/set_status`、`reset` 直接读写资源表里的状态字节（PCIe 挂起或断开时拒绝访问）。
- `set_status` 带 `DRIVER_OK` 时，从 `vdev->priv`（即 `virtio_rpmsg_bus` 的 `struct virtproc_info`）读取
  `num_bufs`（+0x28）、`buf_size`（+0x2c）、`bufs_dma`（+0x38），写回资源表 +0x50 / +0x68。
- vring 内存：`copro_buffer_alloc`（copro_pcie 提供，AP 内存，经 PCIe 映射给 Vivian），`vring_new_virtqueue` + `virtqueue_set_dma_premapped`。
- 通知：`master_virtio_notify` → `copro_ipc_send_msg_non_block`（发往对端的 tx_kick 通道）；
  接收：对端经 IPC rx 通道 / PCIe 中断 → `master_virtio_vq_notify_handler_work` → `vring_interrupt`。
- 通道创建：遍历资源表的 chans，`__rpmsg_create_channel(name, src, dst)`。

## 6. rpmsg 总线：GKI 原版

`system_dlkm/virtio_rpmsg_bus.ko`（vermagic `6.12.58-android16-6`）是**谷歌 GKI 原版**：
- `buf_size = 512`（`MAX_RPMSG_BUF_SIZE`），`num_bufs = min(rvq + svq vring 大小, 512)`。
- 所以 AP 侧 rpmsg 负载上限 = 512 − 16 = **496 字节**。

对 LiteRPC 的影响（修正之前的推测）：
- LiteRPC 用户态检查的上限是 1000 字节负载，但实际经过 rpmsg 时，**线上 8 字节头 + 负载不能超过 496**，即负载实际上限约 **488 字节**，更大的会被内核以 -EMSGSIZE 拒绝。
- Vivian 设备树里的 `vring_buf_sz = 0x400` 是它自己能接受的上限；AP 实际用 512，并通过资源表告诉 Vivian。

## 7. 对基础层的含义

| 层 | 结论 |
|---|---|
| rpmsg 总线 | **主线 `virtio_rpmsg_bus` 直接可用，不用改** |
| rpmsg 字符设备 | 主线 `rpmsg_char` 基本可用（端点名 128 vs 32 的差异见 literpc-notes） |
| virtio transport | 需要自己写一个，约几百行：解析 0x378 资源表、分配 vring、状态字节读写、IPC 通知 |
| 需要的下层 API | 只用到 copro_pcie / copro_liteipc 的少数函数：`copro_pci_get_region`、`copro_buffer_alloc/free`、`copro_pci_msi_request`、`request_ipc_channel`、`copro_ipc_send_msg_non_block`、`copro_ipc_recv_msg`、`copro_ipc_clear_ack` |

所以真正的私有难点收缩到了最底层：**PCIe BAR 区域表（region 15/16/17/18 是什么）和 IPC 门铃机制**。

## 8. 未解决

- region 编号 15/16/17/18 在 BAR 里的位置（copro_pcie）
- IPC 通道：`request_ipc_channel` 的参数含义、门铃寄存器（copro_liteipc）
- vring 描述（vdev 资源 +0x10 起）的精确字段
- `rsc_tbl_ready` 用的是哪个 IPC 域/通道号
