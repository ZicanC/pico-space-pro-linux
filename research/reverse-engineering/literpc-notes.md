# LiteRPC 还原笔记（仅本地，不发布）

来源：SpaceOS 6.3.1 b19307
- AP 用户态 `vendor/lib64/literpc.so`（剥离符号，但带 .gnu_debugdata，可恢复内部函数名）
- AP 内核 `vendor_dlkm/lib/modules/copro_literpc.ko`（带函数符号）
- 反汇编文件：本目录 `*.s`，标注工具 `annot.py`

## 1. 端点信息（ioctl 0x4088b501 的 136 字节参数）

就是上游 `struct rpmsg_endpoint_info`，只把名字从 32 字节加大到 128 字节：

```c
struct literpc_endpoint_info {      /* 0x88 = 136 bytes */
    char     name[128];             /* 0x00 */
    uint32_t src;                   /* 0x80  本端地址；0xffffffff = 任意 */
    uint32_t dst;                   /* 0x84  对端地址；0xffffffff = 任意 */
};
#define LITERPC_CREATE_EPT_IOCTL  _IOW(0xb5, 0x1, struct literpc_endpoint_info)  /* 0x4088b501 */
#define LITERPC_DESTROY_EPT_IOCTL _IO(0xb5, 0x2)                                 /* 0xb502 */
```

端点名的格式：
- 服务端，按名字：`svr-<服务名>`，src = 任意（服务名不超过 27 字符）
- 服务端，固定地址：`svr-FIXED_ADDR_<addr>`，src = addr（addr < 0x400）
- 客户端，按名字：`<exe 名前 64 字符>-<pid>-<tid>-clt-<服务名>-<计数>`，src = 任意，dst = 名字服务查到的地址
- 客户端，固定地址：`<exe>-<pid>-<tid>-clt-FIXED_ADDR_<addr>-<计数>`，dst = addr

## 2. 用户态会话结构（literpc.so 内部，calloc 0xe0）

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x00 | endpoint_info (0x88) | 直接作为 ioctl 参数 |
| 0x88 | u32 | domain id |
| 0x8c | s32 | ctrl 设备号（`/dev/literpc_ctrl<N>`） |
| 0x90 | s32 | ept 设备号（`/dev/literpc<N>`） |
| 0x94 | s32 | ept 设备 fd |
| 0x98 | ptr | 服务端回调 `int cb(void *session, literpc_invoke_params *p)` |
| 0xa0 | pthread_t | 服务端接收线程 |
| 0xa8 | pthread_mutex_t | 客户端发送锁 |
| 0xd0 | u32 | session_config.timeout_ms |
| 0xd4 | u8 | session_config 标志，bit0 = 用 config 里的超时覆盖调用参数 |
| 0xd8 | u8 | seqno（连接时随机初始化，每发一次 +1） |
| 0xd9 | u8 | 标志：bit0 = 应终止，bit1 = 是服务端 |

## 3. 域 ID（`literpc_domain_id`）

| ID | 名字 | 推测 |
|---|---|---|
| 0 | `local` | 本处理器内 |
| 1 | `sh` | Vivian 上的传感器中枢 |
| 2 | `scp` | Vivian 的 SCP（`scp_fw` 分区） |
| 3 | `cam_mcu` | 相机 MCU |
| 4 | `A55` | Vivian 主 CPU（Linux） |
| 5 | `AP` | 高通 |

查找方法：遍历 `/sys/class/literpc/*/device/name`，匹配 `rpmsg_chrdev:<域名>`，对应设备 `literpc_ctrl<N>`。
（与内核模块别名 `rpmsg:rpmsg_chrdev:A55` 一致：每个域是一个 rpmsg 通道。）

## 4. 消息格式

### 用户态读写 /dev/literpcN 的缓冲区（最大 1016 字节）

```c
struct literpc_user_msg {
    uint32_t src;        /* 0x00 收：内核填来源地址；发：忽略 */
    uint32_t dst;        /* 0x04 发：目标地址；收：内核填本端地址 */
    /* ---- 以下是线上（rpmsg 负载）内容 ---- */
    uint8_t  seqno;      /* 0x08 请求的 seqno，回复原样带回 */
    uint8_t  rsv[7];     /* 0x09 填 0 */
    uint8_t  data[];     /* 0x10 负载，最大 1000 字节 */
};
```

内核行为（`copro_literpc.ko`）：
- 写：`rpmsg_sendto(ept, buf + 8, len - 8, dst = *(u32 *)(buf + 4))`；fd 为非阻塞时改用 `rpmsg_trysendto`。
- 收（`literpc_ept_cb`）：分配 skb，先放 4 字节 rpmsg 来源地址，再放 4 字节本端地址（`ept->addr`），再放线上数据。

所以 **rpmsg 线上格式 = 8 字节头（1 字节 seqno + 7 字节保留） + 最多 1000 字节负载**。
1008 字节超过 virtio_rpmsg 默认的 512 字节缓冲区，说明 copro_virtio 把缓冲区加大了（推测 1024 字节）。

### 调用参数

```c
struct literpc_invoke_params {   /* 32 bytes */
    void     *in;                /* 0x00 */
    uint32_t  in_len;            /* 0x08  <= 1000 */
    void     *out;               /* 0x10 */
    uint32_t  out_len;           /* 0x18  调用前：out 容量；返回后：实际长度 */
};
struct literpc_session_config {
    uint32_t timeout_ms;
    uint8_t  flags;              /* bit0：启用 timeout_ms */
};
```

### 一次调用的过程

客户端（`_literpc_send`）：
1. 组 `{src=0, dst=session.dst, seqno=session.seqno++, data=in}`，写入 fd。
2. 异步（`literpc_send_async`）到此结束；同步则 `poll` 等待（`literpc_send` 无限等，`send_timeout` 用参数或 config 超时）。
3. 读回复，要求 seqno 一致，不一致最多重读 3 次（返回 -EPIPE）；超时返回 -ETIMEDOUT。
4. 把 `data` 复制到 `out`，`out_len` = 回复长度 - 16。

服务端（`literpc_receive_thread`）：
1. 读请求，调用回调，`in` 指向请求 data。
2. 回复 `{dst=请求的 src, seqno=请求的 seqno, data=out}`。回调返回错误也照样回复。

## 5. 名字服务

- 客户端按名字连接时，先连**固定地址 0**（同一个域），发送 `服务名\0`（≤ 28 字节），收 4 字节 u32 地址，默认超时 5000 ms。
- 返回 0xffffffff 表示服务还没创建（客户端返回 -EAGAIN）。
- Vivian 侧的名字服务进程是 `lite_rpc_ns`（`S21literpcns` 启动）。
- 待查：名字服务如何得知 `svr-<名字>` 端点的地址（内核有 `literpc_ns_cb` / `literpc_ns_create`，可能用 rpmsg 名字公告）；AP 侧提供的服务（remote_fs 等）由谁做名字服务。

## 6. 对基础层的含义

只要 rpmsg 通道（copro_pcie → copro_liteipc → copro_virtio）能工作，主线内核的 `rpmsg_char` 几乎可以直接当 LiteRPC 用：
- 端点名长度 128 vs 上游 32：需要一个很小的补丁，或者名字控制在 32 字节内（服务端 `svr-xxx` 足够短，客户端名字可以自己定短的）。
- 用户态缓冲区多出的 8 字节地址头：上游 `rpmsg_char` 没有这一层，需要在用户态库里用 `RPMSG_CREATE_EPT` 时固定 dst，或者给 rpmsg_char 加一个模式。
- 线上格式（seqno + 7 字节保留 + 负载）完全在用户态处理，自己写一个兼容库即可。

## 7. 未解决

- 名字服务的注册机制
- copro_virtio 的 vring 布局和缓冲区大小（需要看 copro_virtio.ko）
- 各服务（`sensor_vivian_svr`、`brpc_tracking_svr` …）的命令格式（负载里第一个字段推测是命令号，见 libpxrproxyservice 日志 `rsp.command = %d`）
- LiteQueue 的共享内存布局

## 更正（看完 copro_virtio 之后）

AP 侧 rpmsg 总线是 GKI 原版，缓冲区 512 字节，rpmsg 负载上限 496 字节。
所以 LiteRPC 线上 8 字节头 + 负载 ≤ 496，**负载实际上限约 488 字节**；用户态库检查的 1000 只是它自己的上限。
之前"1008 字节说明缓冲区被加大"的推测是错的，详见 `virtio-notes.md` 第 6 节。
