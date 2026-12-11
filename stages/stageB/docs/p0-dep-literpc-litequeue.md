# P0 依赖与行为图：copro_literpc / copro_litequeue（面向用户态的内核 ABI）

仅本地，不发布。范围：`vendor_dlkm/copro_literpc.ko`、`copro_litequeue.ko`（6.3.1-b19307），对照 `pico-copro/src/literpc.c`、`litequeue.c`、`difftest/sim.c`。

方法：纯静态分析。新反汇编与标注在 `out/dep/p0-dep-literpc-litequeue/`（`*.annot.s` = llvm-objdump-19 + 重定位解析，工具 `annot.py` / `datadump.py` / `view.sh` / `modver.py` / `soxref.py`；`check_windows.log` = 比较指令窗口的算术复核）。
对照用的公开源码：主线 6.12.58 `drivers/rpmsg/{rpmsg_char,rpmsg_ctrl,virtio_rpmsg_bus,rpmsg_core}.c`、`include/uapi/linux/rpmsg.h`（来自 `/kcache/linux-6.12.58.tar.xz`）。未下载其他源码。

引用记法：`[LR:函数@偏移]` = copro_literpc.ko 的 `.text` 偏移；`[LQ:…]` = copro_litequeue.ko；`[GKI-RPMSG:…]` = 原厂 `system_dlkm/virtio_rpmsg_bus.ko`；`[CV:…]` = copro_virtio.ko；`[PCIE:…]` = copro_pcie.ko；`[BDE:…]` = bd_event.ko；`[VLIB:…]` = `vendor/lib64/literpc.so`。
标记：【确认】= 有直接证据（函数/偏移/字符串/数据表）；【推断】= 由结构或上下文推出。

总体结论：
- copro_literpc = 主线 `rpmsg_char.c` + `rpmsg_ctrl.c` 的改写版（fops 布局、探测流程、ioctl 幻数 0xb5 一一对应），外加：自有地址分配器、内核态 LiteRPC 客户端/服务端 API、内核态名字服务。【确认】`literpc_eptdev_fops`（`.rodata+0x30`）与主线 `rpmsg_eptdev_fops` 成员集合相同
- copro_litequeue = 平台驱动 + misc 设备 `/dev/lq` + 一页状态共享页 + 两张 128 项的队列表（COPRO 表在 PCIe 区域 19 起始处，AP 表在 AP 分配的 16 MiB 缓冲区起始处）。

---

## Part I — copro_literpc.ko

### 1. rpmsg 绑定、设备节点、sysfs、设备号

**rpmsg 驱动**
- id 表只有一项：`"rpmsg_chrdev:A55"`（80 字节 = 1 项 + 结束项）。没有 sh / scp / cam_mcu / AP 的表项。【确认】`.data+0x4a0`（`__mod_rpmsg__literpc_chrdev_id_table_device_table`），modinfo `alias: rpmsg:rpmsg_chrdev:A55`
- `struct rpmsg_driver`：`drv.name = "literpc_chrdev"`，只有 `id_table / probe / remove` 三个指针，**没有 `.callback`** → rpmsg 核心不为该通道建默认端点，通道自身地址（AP 视角 src 0x408）在 AP 侧无人监听。【确认】`.data+0xbb0` 只有 4 个重定位；主线 `rpmsg_dev_probe()` 仅在 `callback != NULL` 时建默认端点
- 匹配方式：rpmsg 总线按名字精确比较（32 字节）。通道由 copro_virtio 依据 Vivian 资源表 `__rpmsg_create_channel("rpmsg_chrdev:A55", src, dst)` 创建。【推断】（来自 virtio-notes 第 5 节与主线 `rpmsg_id_match`）
- 内核内置的主线 `rpmsg_char`（`CONFIG_RPMSG_CHAR=y`，id 表 `"rpmsg-raw"`）不会绑定这个通道；`CONFIG_RPMSG_CTRL` 未开。【确认】原厂 config；【推断】名字不同故不匹配

**模块初始化** `[LR:literpc_char_init@0x116c]`【确认】
1. `alloc_chrdev_region(&literpc_major, 0, 0x100000, "literpc")`：动态主设备号，次设备号空间 2^20
2. `class_create("literpc")` → `/sys/class/literpc/`
3. `bevent_mgr_init(&literpc_bevent)`（bd_event 模块；失败则整个模块初始化失败）
4. `__register_rpmsg_driver(&literpc_chrdev_driver)`
5. 打印 `copro_literpc init success!`（ERR 级别）

**探测** `[LR:literpc_chrdev_probe@0x2528]`【确认】，按顺序：
1. 分配控制设备对象（0x4e8 字节），内含地址管理器：1024 位位图 + 已释放地址链表 + mutex（名字 `&addr_manager->mutex`）
2. 次设备号：`ida_alloc_range(&literpc_minor_ida, 0, 0xfffff)`；`devt = MKDEV(literpc_major, minor)`。**控制设备和端点设备共用这一个 minor ida**
3. 控制设备编号：`ida_alloc(&literpc_ctrl_ida)` → 设备名 `literpc_ctrl%d`
4. `cdev_device_add`；class = `literpc`，parent = rpmsg 设备，属性组 = {`addr_used_count`, `addr_released_list_count`}（0444）
5. `dev_set_drvdata(&rpdev->dev, ctrldev)`
6. `literpc_ns_create(ctrldev)`：建内核名字服务（见第 3 节；失败只报 FAULT，不影响 probe）
7. `literpc_pm_bevent_register(ctrldev)` → `copro_pm_cons_register("literpc_pm_notify-<ctrl id>", {mask=0x9, prio=5, cb=literpc_pm_notify, priv=ctrldev})`；**返回非 0 则 probe 失败**
8. `literpc_a55_online = 1`；`literpc_bevent_push(0 /*A55_ONLINE*/, 1)`（失败只告警）
9. 打印 `literpc_chrdev_probe success! <rpmsg 设备名>: <ctrl id>`

**移除** `[LR:literpc_chrdev_remove@0x2878]`【确认】：`literpc_a55_online = 0` → `bevent_push(1 /*A55_OFFLINE*/, 1)` → `copro_pm_cons_deregister` → `literpc_ns_destroy` → 对所有子端点设备执行 `literpc_eptdev_destroy` → `cdev_device_del` → 清空地址管理器。
后果：rpmsg 通道消失（如 PCIe 断链导致 copro_virtio 反初始化）时，全部端点设备被销毁，已打开的 fd 之后 read/write 得 `-EPIPE`，poll 得 `EPOLLERR`。

**节点与编号**

| 对象 | 名字 | 编号来源 | 说明 |
|---|---|---|---|
| 字符设备区 | `literpc` | 动态 major | 【确认】 |
| class | `literpc` | | 【确认】 |
| 控制设备 | `/dev/literpc_ctrl<N>` | `literpc_ctrl_ida`，从 0 起 | 每个绑定的 rpmsg 通道一个；现实中只有 A55 → `literpc_ctrl0` 【确认】 |
| 端点设备 | `/dev/literpc<M>` | `literpc_ept_ida`，全局，从 0 起 | parent = 控制设备（同 class，无 glue 目录）→ `/sys/class/literpc/literpc_ctrl<N>/literpc<M>/` 和 `/sys/class/literpc/literpc<M>/` 都可达 【确认】`[LR:literpc_eptdev_create@0xea0]`，目录结构按主线 `get_device_parent()` 【推断】 |
| `literpc0` | `svr-FIXED_ADDR_0` | probe 时由内核名字服务占用 | `kernel_ept=1`，addr 0 【确认】创建顺序；【推断】编号恰为 0（此前无端点） |

- 原厂内核 `# CONFIG_DEVTMPFS is not set`、`# CONFIG_UEVENT_HELPER is not set`：设备节点要由用户态按 uevent 或 `/sys/class/literpc/*/dev` 自己 mknod。【确认】原厂 config
- 域发现：`/sys/class/literpc/literpc_ctrl<N>/device/name` 是 **rpmsg 核心**的 `name` 属性（值 `rpmsg_chrdev:A55\n`），不是本模块的属性。【确认】主线 `rpmsg_core.c` `rpmsg_show_attr(name, id.name, "%s\n")`；本模块控制设备只有上面两个属性

**端点设备 sysfs 属性**（`literpc_eptdev_attrs`，`.data+0x6f8`，除注明外 0444）【确认】

| 属性 | 格式 | 内容 |
|---|---|---|
| `name` | `%s\n` | 端点名截断到 31 字符（`rpmsg_channel_info.name`） |
| `src` | `%d\n` | chinfo.src：创建时的请求值；自动分配后被改写为分配到的地址，close 后不复位 |
| `dst` | `%d\n` | chinfo.dst（-1 = 任意） |
| `addr` | **`%u\n`** | 端点已打开：`ept->addr`；未打开：0xffffffff，即字符串 `4294967295` |
| `ept_name` | `%s\n` | 完整 128 字节端点名（用户库用它查重） |
| `kernel_ept` | `%d\n` | 1 = 内核 API 建的端点 |
| `tx_cnt` `rx_cnt` `tx_bytes` `rx_bytes` | `succ:%llu, fail:%llu\n` | 字节数不含 16 字节头 |
| `cb_cnt` `cb_bytes` | `cb_cnt:%llu\n` 等 | rpmsg 回调次数/字节 |
| `connected_cnt` | `%llu\n` | 被名字服务成功解析的次数 |
| `queue_depth` `queue_depth_max` | `%u\n` | 接收队列当前/最大深度 |
| `cb_time_{min,max,avg}` `rr_time_{min,max,avg}` `cb_thresh_us`(0644，默认 25000000) `timeout_cnt` `seqno_mismatch_cnt` `pcie_stall_cnt` `epipe_cnt` `last_seqno_mismatch` `last_{tx,rx,error}_time` | | 内核 API 的统计 |

**限制**【确认】
- 次设备号 0..0xfffff（控制 + 端点合计）
- 每个控制设备的自动地址池 1024 个：0x400..0x7ff（见第 2 节）
- 端点名 128 字节（ioctl 结构）；rpmsg 通道名取前 31 字符
- 服务名 ≤ 27 字符（内核 API 与名字服务都按 28 字节含 NUL 检查）`[LR:literpc_create_server@0x300c]` `[LR:literpc_ns_cb@0x4af4]`

### 2. 控制设备 ioctl 与端点设备文件操作

**控制设备**（`literpc_ctrldev_fops`：open / release / unlocked_ioctl / compat_ioctl=compat_ptr_ioctl）
- open：`get_device`，`private_data = ctrldev`，总是 0。release：`put_device`。【确认】`[LR:literpc_ctrldev_open@0x2dd8]`
- ioctl `[LR:literpc_ctrldev_ioctl@0x2bf4]`【确认】：
  - cmd ≠ `0x4088b501` → **`-EINVAL`**（先判命令，再拷参数；不是 `-ENOTTY`）
  - `copy_from_user` 136 字节失败 → `-EFAULT`
  - 成功：`literpc_eptdev_create(ctrldev, chinfo{name 前 32 字节且 name[31]=0, src, dst}, 136 字节原结构, kernel_ept=0)`，返回 0 或负 errno（`-ENOMEM`、ida / `cdev_device_add` 的错误）
  - 控制设备上**没有** DESTROY，也没有主线的 `RPMSG_CREATE_DEV / RELEASE_DEV`

```c
struct literpc_endpoint_info {   /* 136 字节，= 主线 rpmsg_endpoint_info 把 name 从 32 扩到 128 */
    char     name[128];          /* 0x00 */
    uint32_t src;                /* 0x80  0xffffffff = 由驱动分配 */
    uint32_t dst;                /* 0x84  只保存/显示，发送时不用 */
};
#define LITERPC_CREATE_EPT_IOCTL  0x4088b501   /* _IOW(0xb5, 1, 136) */
#define LITERPC_DESTROY_EPT_IOCTL 0x0000b502   /* _IO(0xb5, 2)，只在端点设备上有效 */
```

**CREATE 时不查重**【确认】`[LR:literpc_eptdev_create@0xea0]` 全程没有按名字或地址查找：
- 同名端点已存在 → 照样再建一个同名设备（新的 `literpc<M>`），返回 0。查重是用户库的事（见 Part III）
- 固定 src 与别人冲突 → CREATE 仍成功，冲突在 open 时才暴露
- 用户 ioctl 路径不检查 src 范围（内核 API 才限制 < 0x400）

**端点设备**（`literpc_eptdev_fops`：open / release / read_iter / write_iter / poll / unlocked_ioctl / compat_ioctl）

open `[LR:literpc_eptdev_open@0x22cc]`【确认】
1. `get_device`；加 `ept_lock`
2. 已有 rpmsg 端点（已被打开）→ **`-EBUSY`**。同一端点设备同时只能有一个打开者
3. 创建时 `src == 0xffffffff`：`literpc_allocate_addr()`；无可用地址 → **`-ENOMEM`**；成功则把地址写入 chinfo.src
4. `rpmsg_create_ept(rpdev, literpc_ept_cb, eptdev, chinfo)`；返回 NULL → 归还刚分配的地址，**`-EINVAL`**。固定地址已被占用即走这条路（`virtio_rpmsg_create_ept` 对指定地址做 `idr_alloc(addr, addr+1)`，失败打印 `idr_alloc failed`）【确认】`[GKI-RPMSG:virtio_rpmsg_create_ept@0x98..0xc8]`
5. 成功：`private_data = eptdev`，打印 `created user ept:<名字>, src:<地址>, dst:<dst>`

地址分配 `[LR:literpc_allocate_addr@0x89c]` `[LR:literpc_release_addr@0xa3c]`【确认】
- **不使用 rpmsg 核心的 `RPMSG_ADDR_ANY` 分配**：驱动自己从位图挑一个索引 idx，地址 = `0x400 + idx`（0x400..0x7ff），再以**显式地址**建端点
- 首轮：从上次位置起循环递增找空位（`next = (idx+1) % 1024`），回绕一次后置 `wrapped`
- 回绕后：取最低的空闲索引，但跳过“最近释放链表”里的地址（链表最多 100 项，超出丢最旧）；都不可用时退回循环查找
- 位图全满 → 打印 `no available address`，返回 -1
- 该地址池与 virtio_rpmsg_bus 自己的动态区（≥ 1024）重叠，位图也不知道总线上别的端点；若撞上，open 得 `-EINVAL`，地址被归还，下次 open 取下一个。【确认】代码路径
- 实际不会撞：资源表里另外三个通道（`rpmsg-tty-channel`、`brpc_server`、`brpc_client`，AP 视角 src 0x401/0x405/0x403）在 AP 上**没有驱动绑定**，所以没有默认端点。【确认】vendor_boot ramdisk（385 个）、vendor_dlkm（387 个）、system_dlkm 的全部 .ko 里都没有这三个名字；带 `rpmsg:` 别名且属于本总线的只有 copro_literpc；内置驱动只有 `rpmsg_char`（`rpmsg-raw`），`CONFIG_RPMSG_TTY` 未开。copro_vtty 是平台驱动，不是 rpmsg 驱动

release（关闭 fd）`[LR:literpc_eptdev_release@0x2464]`【确认】
- 销毁 rpmsg 端点；自动分配的地址归还地址池；清空接收队列；`put_device`
- **端点设备本身不销毁**：`/dev/literpc<M>` 和 sysfs 目录继续存在，`addr` 变回 `4294967295`，可以再次 open（自动地址会重新分配）。与主线 rpmsg_char 相同
- 进程异常退出会留下“已关闭的同名端点设备”，原厂用户库遇到时直接复用（Part III）

ioctl（端点设备）`[LR:literpc_eptdev_ioctl@0x2290]`【确认】
- `0xb502` → `literpc_eptdev_destroy`：销毁 rpmsg 端点（归还地址）、唤醒阻塞的读者、`cdev_device_del`（节点消失）、`put_device`；返回 0。fd 仍然有效，其后 read/write → `-EPIPE`，poll → `EPOLLERR`
- 其他命令 → `-EINVAL`（主线的流控 ioctl 被去掉）

read `[LR:literpc_eptdev_read_iter@0x1c54]`【确认】
- 端点不存在（未建/已销毁）→ `-EPIPE`
- 队列空：`O_NONBLOCK` → `-EAGAIN`；否则可中断睡眠，等“队列非空或端点消失”；被信号打断 → `-ERESTARTSYS`；醒来发现端点消失 → `-EPIPE`（`epipe_cnt++`）
- 每次 read 取**一条**消息：拷贝 `min(用户缓冲区长度, 消息长度)` 字节，**超出部分丢弃**（skb 整条释放，不保留余下部分）
- 拷贝失败 → `-EFAULT`
- 返回值 = 拷贝的字节数 = 8 + rpmsg 负载长度（未截断时）

接收回调 `[LR:literpc_ept_cb@0xce0]`【确认】
- 为每条 rpmsg 消息分配 `len + 8` 的 skb（`GFP_ATOMIC`），内容 = `u32 发送方地址` + `u32 本端点地址(ept->addr)` + rpmsg 负载原样
- 入队尾，更新 `queue_depth_max`，唤醒读者；分配失败返回 `-ENOMEM`（消息丢失）
- **队列没有长度上限**，没有丢弃策略，也没有对 Vivian 的反压

write `[LR:literpc_eptdev_write_iter@0x1ef0]`【确认】，检查顺序即下表顺序：

| 条件 | 返回 |
|---|---|
| `copro_pci_get_stall()` 为真 | `-EBUSY`（`pcie_stall_cnt++`，打印 `literpc pcie is stalled!`） |
| 总长度不在 **17..1016** | `-EINVAL`（打印 `write len %zu is illegal!`）。16 字节（空负载）也非法 |
| `kmalloc(len)` 失败 | `-ENOMEM` |
| 从用户拷贝不完整 | `-EFAULT` |
| 取 `ept_lock` 被信号打断 | `-ERESTARTSYS` |
| 端点不存在 | `-EPIPE` |
| 发送失败 | rpmsg 返回值原样（见下） |
| 成功 | **写入的总长度 len** |

- 发送：`copro_pm_runtime_get_sync(&eptdev->dev)` → `O_NONBLOCK` 用 `rpmsg_trysendto(ept, buf+8, len-8, dst)`，否则 `rpmsg_sendto(...)`，`dst = *(u32 *)(buf+4)` → `copro_pm_runtime_put_sync`
- 用户缓冲区前 4 字节（src）被忽略；`dst` 不做合法性检查
- rpmsg 层错误码【确认】`[GKI-RPMSG:rpmsg_send_offchannel_raw]`：`dst == 0xffffffff` → `-EINVAL`；负载 > `buf_size − 16` → `-EMSGSIZE`；无空闲发送缓冲区：try 版 → `-ENOMEM`，阻塞版最多等 3750 jiffies（HZ=250 即 15 s），超时或被信号打断 → `-ERESTARTSYS`
- 长度窗口 17..1016 已用标志位仿真复核（`check_windows.log`）

用户缓冲区格式（read / write 相同）：

```c
struct literpc_user_msg {
    uint32_t src;      /* 读：对端地址；写：忽略 */
    uint32_t dst;      /* 读：本端点地址；写：目标地址 */
    uint8_t  wire[];   /* rpmsg 负载：u8 seqno + 7 字节保留 + 数据(1..1000) */
};
```

**笔记更正（缓冲区大小）**：literpc-notes 末尾“更正”与 virtio-notes 第 6 节称“AP 侧 rpmsg 缓冲区 512 字节，LiteRPC 负载实际上限约 488”——**错误**。
- 原厂 GKI `virtio_rpmsg_bus.ko` 不是主线原样：`buf_size = (vdev 偏移 0x3d8 处的 u32 非 0) ? 该值 : 512`，并打印 `buf size: %d`。【确认】`[GKI-RPMSG:rpmsg_probe@0x16c..0x188]`
- copro_virtio 在分配 `struct virtio_device`（0x3e0 字节）后把该字段写成 **0x400**。【确认】`[CV:master_vdev_probe@0x232c..0x2338]`
- 所以 rpmsg 缓冲区 1024 字节，MTU = 1008 = 8 字节 LiteRPC 头 + **1000 字节负载**，正好等于内核 write 上限 1016 − 8。合法长度的写不会遇到 `-EMSGSIZE`
- literpc-notes 第 4 节最初的推测（“copro_virtio 把缓冲区加大了，推测 1024”）是对的
- 0x3d8 处字段在 ACK 源码里叫什么没有查（未下载 ACK）。【推断】是 ACK 对 `struct virtio_device` 的扩展字段

poll `[LR:literpc_eptdev_poll@0x21e4]`【确认】
- 端点不存在 → `EPOLLERR`
- 队列非空 → `EPOLLIN | EPOLLRDNORM`
- 再或上 `rpmsg_poll()`；virtio 后端没有 `.poll`，所以**永远不报 `EPOLLOUT`**【确认】主线 `rpmsg_poll` + `virtio_endpoint_ops`；原厂模块符号表里也没有 poll 函数

### 3. 内核名字服务（解决 literpc-notes 第 5 节的待查项）

**是什么**【确认】`[LR:literpc_ns_create@0x47f4]` `[LR:literpc_ns_cb@0x4a88]`
- probe 时，本模块用自己的内核 API 建一个 LiteRPC 服务端：`literpc_create_server(domain, name=NULL, addr=0, cb=literpc_ns_cb)`
- 即端点名 `svr-FIXED_ADDR_0`、**AP 侧 rpmsg 地址 0**、一个内核线程（名字格式 `literpc_thread:%s`）
- domain 由 rpmsg 设备名对照 `rpmsg_chrdev:{local,sh,scp,cam_mcu,A55,AP}` 得到（`[LR:literpc_find_domain_id@0x48fc]`）；全局表 `literpc_ctrldev[6]` / `literpc_ns_session[6]` 记录每个域的控制设备和名字服务会话
- **不使用 rpmsg 名字公告**：本模块不导入任何 `rpmsg_ns` / announce 符号【确认】UND 列表；copro_virtio 不提供 `VIRTIO_RPMSG_F_NS`【推断】（引 virtio-notes 第 5 节）

**谁和它说话**
- 对端（Vivian）上的 LiteRPC 客户端要按名字连接 **AP 提供的服务**时，向 AP 地址 0 发查询；AP 内核回答。【推断】（内核只实现了应答方；请求方向由协议对称性和 AP 侧客户端的行为推出）
- 反方向：AP 的客户端（用户库和内核 `literpc_connect_server`）按名字连接时，向**对端地址 0** 发同样的查询，默认超时 5000 ms。【确认】`[LR:literpc_connect_server@0x3b40..0x3c28]`（先连 `FIXED_ADDR_0`，发名字，期望 4 字节回复）。Vivian 侧由 `lite_rpc_ns` 进程应答【推断】（literpc-notes）

**查询处理**【确认】`[LR:literpc_ns_cb]`
- 请求数据 = 服务名字符串，长度（含 NUL）必须 1..28，否则回复 0xffffffff
- 查找：在该域控制设备的子端点设备中找 `ept_name == "svr-" + 名字`（`device_find_child` + `strcmp`）
- 找到且端点已打开 → 回复 `ept->addr`（u32 小端），`connected_cnt++`
- 没找到（`server:%s not found`）、或找到但未打开（`server has crashed or the endpoint not ready`）→ 回复 **0xffffffff**
- 回复总是 4 字节；seqno 原样带回；目标 = 请求的源地址

**所以“注册”是隐式的**：用户态（`ioctl CREATE` + `open`）或内核（`literpc_create_server`）建一个名为 `svr-<名字>` 的端点并打开，就等于注册。固定地址服务（`svr-FIXED_ADDR_<n>`）不经名字服务，对端直接按地址连接。

**两条硬约束**（第一条违反时 AP 内核崩溃，`PANIC_ON_OOPS=y`）
- 查询里的名字必须在前 28 字节内以 NUL 结尾：否则触发 `__fortify_panic`（BUG）。【确认】`[LR:literpc_ns_cb@0x4b60..0x4b78, 0x4c24]`（`strnlen(..., 28) == 28` 时）
- AP 地址 0 已被内核占用，AP 用户态无法再建固定地址 0 的服务。【确认】同地址 `idr_alloc` 必然失败

**其他“像名字服务”的东西**：没有。模块里三个 `MODULE_DESCRIPTION`（chrdev driver / LiteRPC Driver / LiteRPC name service）对应三个源文件：字符设备、内核 API、名字服务。【确认】modinfo

**内核 API（导出符号，供 copro_sensor / copro_als / copro_diag / copro_thermal / copro_rmtfs / cable_mngr / msm_drm / vivid / copro_test 使用）**【确认】符号表 + 各模块 UND 列表
- `literpc_create_server(domain, name, addr, cb)`、`literpc_destroy_server(s)`、`literpc_connect_server(domain, name, addr, cfg)`、`literpc_disconnect_server(s)`、`literpc_send(s, p)`、`literpc_send_timeout(s, p, ms)`、`literpc_send_async(s, p)`、`literpc_is_a55_online()`、`literpc_bevent_cons_register/deregister`（转发到 bd_event，事件 0 = A55_ONLINE，1 = A55_OFFLINE）
- 语义与用户库一一对应：客户端端点名 `<comm 前 64>-<tgid>-<pid>-clt-<服务名>-<计数>` 或 `…-clt-FIXED_ADDR_<addr>-<计数>`；seqno 随机起始、每次 +1；seqno 不匹配就丢弃重读，第 5 次不匹配时放弃并返回 `-EPIPE`（日志里打印的上限是 3）；超时 `-ETIMEDOUT`；写失败 `-EIO`。【确认】`[LR:_literpc_send@0x4224..0x42d0, 0x4554]`
- 内核端点同样建端点设备（`kernel_ept=1`），所以也出现在 `/dev` 和 sysfs 里，并占用 `literpc<M>` 编号
- 内核服务端线程：回调输出长度 0 → **不发回复**；> 1000 → 不发回复并报错；回调返回非 0 仍照常回复。【确认】`[LR:literpc_receive_thread@0x3780..0x3794]`
- 内核路径会查重：同名端点存在且未打开 → 复用；存在且已打开 → 报 `Duplicate name`，失败。【确认】`[LR:literpc_create_ept@0x33b0..0x347c]`

### 4. 门控（stall / pm）与返回给用户态的错误码

| 操作 | `copro_pci_get_stall` | `copro_pm_runtime_get/put_sync` | 其他 |
|---|---|---|---|
| 控制设备 open / release / ioctl CREATE | 不查 | 不调 | |
| 端点 open | 不查 | 不调 | `-EBUSY` / `-ENOMEM` / `-EINVAL` |
| 端点 read | 不查 | 不调 | `-EPIPE` / `-EAGAIN` / `-ERESTARTSYS` / `-EFAULT` |
| 端点 **write** | **查，真 → `-EBUSY`（最先判断）** | **发送前后各调一次，返回值忽略** | 见第 2 节表 |
| 端点 poll / ioctl DESTROY / release | 不查 | 不调 | |
| 内核 API 发送（`literpc_ept_write_msg`） | 查，真 → `-EBUSY` | 调 | |

【确认】对全部函数的外部调用做了交叉统计：`copro_pci_get_stall` 只出现在 `literpc_eptdev_write_iter` 与 `literpc_ept_write_msg`。

- `literpc_a55_online`：只在 probe 置 1、remove 置 0，经 `literpc_is_a55_online()` 导出给别的模块；**本模块的文件操作不看它**。【确认】全模块仅 3 处引用
- copro_pm 事件回调 `literpc_pm_notify(name, event, priv)`：event 0 = suspend、3 = resume、其他 = UNKNOWN，**只打印日志**，返回 0。【确认】`[LR:literpc_pm_notify@0x2e44]`

---

## Part II — copro_litequeue.ko

### 5. 设备节点、ioctl、参数布局、返回值、限制

**设备**
- 平台驱动 `copro-lite_queque`（原文拼写），匹配 `compatible = "bytedance,copro-lite_queue"`；不读任何 DT 属性（模块没有导入 `of_*`）。【确认】`.data` `lq_driver`、`.rodata+0x108`
- **`/dev/lq`**：misc 设备，名字 `lq`，动态次设备号，fops = {unlocked_ioctl, mmap, open, release}。**没有 compat_ioctl / read / write / poll**。【确认】`lq_fops`；`[LQ:lq_set_online_work@0x2730..0x2750]`
- **`/dev/lq` 只在“上线”期间存在**：上线工作末尾 `misc_register`，下线时 `misc_deregister`。【确认】`[LQ:lq_set_online@0x1ef0]`
- open / release 是空函数（返回 0）：没有每个 fd 的状态，**关闭 fd 不释放任何东西**。【确认】`[LQ:litequeue_open@0x808]`
- debugfs `copro_litequeue/`：`copro_table`、`ap_table`（列出 `addr != 0` 的表项）、`state`（读：`online`/`offline`；写 `online` 触发上线工作，写 `offline` 触发下线）、`xfer_count`（`user: %d, kernel: %d`）。【确认】`[LQ:lq_debugfs_init@0x2fbc]` `[LQ:lq_debugfs_state_write@0x35b0]`

**ioctl**（命令号直接比较，= `_IO('l', n)`）`[LQ:lq_ioctl@0x14]`【确认】

所有命令的公共前置步骤，按顺序：
1. `copro_pci_get_stall()` 为真 → **`-EBUSY`**
2. `copy_from_user(48 字节)` 失败 → **`-EFAULT`**（**每个命令都拷 48 字节**，包括 CREATE 和 WAKEUP）；随后强制 `name[31] = 0`
3. `mutex_lock_interruptible(&tbl.lock)` 被打断 → `-EINTR`
4. `copro_pm_runtime_get_sync(dev)`；命令处理；`copro_pm_runtime_put_sync(dev)`

| 命令 | 值 | 行为 | 返回 |
|---|---|---|---|
| CREATE | 0x6c01 | 打印 `Creating litequeues on the AP side is not supported.` | **-524**（`-ENOTSUPP`，用户态 errno 524） |
| OPEN | 0x6c02 | 按名字查表；置 in-use 位；回填参数；`copy_to_user` 48 字节 | 成功：**映射号 << 12**（≥ 0）；找不到：**-1**（即 errno `EPERM`）；回拷失败：清 in-use 位，-1 |
| DESTROY（笔记里的“未用”） | 0x6c03 | 按名字查表，把该 **48 字节表项清零**（直接写共享表） | 0；找不到 `-EINVAL` |
| CLOSE | 0x6c04 | 按名字查表，清 in-use 位 | 0；找不到 `-EINVAL` |
| WAKEUP | 0x6c05 | 只打印 `WAKEUP ioctl, from queue: <名字>, check suspend state: <state[0]>` | 0 |
| 其他 | | 打印 `Invalid cmd` | `-EINVAL` |

**48 字节参数**（解决 litequeue-notes 第 8 节的待查项）【确认】`[LQ:lq_ioctl@0x3f4..0x404]`：与表项完全同构。

```c
struct lq_info {            /* 0x30 字节；也是内核 lq_getinfo() 的输出、表项的布局 */
    char     name[32];      /* 0x00  入：队列名（内核强制 name[31]=0） */
    uint32_t e_sz;          /* 0x20  出（OPEN）：元素大小 */
    uint32_t e_cnt;         /* 0x24  出（OPEN）：元素个数 */
    uint64_t addr;          /* 0x28  出（OPEN）：表项里的原始地址。COPRO 队列 = Vivian 物理地址；AP 队列 = AP DMA 地址 */
};
```
- 只有 OPEN 回写；其余命令只读 name
- COPRO 队列的 `e_sz` 不是 8 的倍数时，OPEN **只打印错误、仍然成功**；AP 队列不检查。【确认】`[LQ:lq_ioctl@0x408..0x428]`

**映射号 → mmap 偏移**【确认】`[LQ:lq_ioctl@0x460, 0x4b0..0x4b8]` `[LQ:lq_mmap@0x680..0x6e4]`
- COPRO 表第 i 项：映射号 = i（0..127）
- AP 表第 i 项：映射号 = COPRO 表项数（128）+ i（128..255）
- OPEN 返回 `映射号 << 12`；用户直接把它当 mmap 的字节偏移（`vm_pgoff` = 映射号）。**0 是合法返回值**（COPRO 第 0 项）
- 状态页：`vm_pgoff == 0x12345`，即字节偏移 **0x12345000**

**查找规则** `[LQ:lq_get_info_by_name@0x134c]`【确认】
- 先查 AP 表（若存在），再查 COPRO 表；`strncmp(名字, 表项名, 32) == 0` 即命中；返回 (表项, 索引, 位置)，位置 0 = AP、1 = COPRO
- 没有魔数、没有头部、不校验 `e_sz / e_cnt / addr`
- 副作用：**空名字会命中第一个全零表项**（空串等于空串）。只要表里有全零项，对空名字做 OPEN / CLOSE / DESTROY 都“成功”

**限制**【确认】
- 每张表 128 项（COPRO 表项数写死 0x80；AP 表项数 0x80 随命令告诉 Vivian）
- in-use 位图：每张表 128 位，在驱动私有结构里（不在共享内存），**仅供 debugfs 显示**；OPEN 不因已置位而拒绝，同一队列可多次 OPEN，一次 CLOSE 即清位
- 内核态句柄：128 个（`only support %d lite queues!`）`[LQ:lq_open@0xf00..0xf3c]`
- 用户态句柄 64 个是 `lite_queue.so` 自己的限制，内核不管【推断】（litequeue-notes）
- 状态页 1 页；AP 缓冲区 16 MiB

### 6. 状态共享页（mmap 偏移 0x12345000）

一页，probe 时 `__get_free_pages(GFP_KERNEL, 0)` 分配并把前 16 字节清零，remove 才释放；下线/上线循环中**同一物理页保持不变**，旧映射一直有效。【确认】`[LQ:lq_probe@0x2338..0x2350]`

| 偏移 | 宽度 | 含义 | 谁写、何时 | 证据 |
|---|---|---|---|---|
| 0x00 | u32 | **suspended**：1 = 协处理器已挂起 | 内核：copro_pm 事件 0（suspend）置 1；事件 3（resume）清 0；上线时清 0 | `[LQ:lq_pm_notify@0x2920..0x2954]` `[LQ:lq_set_online_work@0x2850]` |
| 0x04 | u32 | **online**：1 = 已上线 | 内核：上线工作最后置 1；下线流程一开始清 0 | `[LQ:lq_set_online_work@0x2860]` `[LQ:lq_set_online@0x1ecc]` |
| 0x08 | u32 | **pcie_stall**：1 = PCIe 卡住 | 内核：copro 事件 4 置 1；事件 5 清 0；上线时清 0 | `[LQ:lq_pcie_link_state_notify@0x2a5c, 0x2a78]` |
| 0x0c | u32 | **user_count**：正在进行队列操作的用户态调用数 | **用户库**增减；内核只在上线时清 0，下线和 suspend 时读取 | `[LQ:lq_set_online@0x2044, 0x2070]` `[LQ:lq_debugfs_xfer_cnt_read@0x3890]` |
| 0x10.. | | 未使用（内核不读不写） | | |

- 每次内核写后有 `dmb ishst`。【确认】
- 内核侧对应的计数 `kernel_count` 在驱动私有结构里（不在页上），内核 `lq_*` API 进出时增减。【确认】
- 下线时内核最多等约 10 s（499 × 20 ms）让 `user_count` 和 `kernel_count` 归零，超时照样继续拆。【确认】`[LQ:lq_set_online@0x2050..0x2090]`
- mmap 实现：`remap_pfn_range(vma, vm_start, 状态页 pfn, 4096, vma->vm_page_prot)`，**长度固定 4096，不看用户请求的长度**，保护位用用户请求的（可读写）。【确认】`[LQ:lq_mmap@0x5d4..0x61c]`

**与 `pico-copro/src/litequeue.c` 的假设对比**：四个字段的偏移、含义、读写方完全一致（`state_gate` 查 +4 / +8，`users_add` 改 +0xc，`wake_if_suspended` 查 +0）。【确认】逐项对照
**与 `difftest/sim.c` 对比**：偏移 0x12345000 和四个 u32 的位置一致；差异在语义（sim 的页是静态文件，只有 `state <idx> <val>` 测试命令会改），以及下面这些：

| 项 | sim.c | 真实内核 |
|---|---|---|
| `/dev/lq` 是否一直存在 | 是 | 只在上线期间 |
| stall 时的 ioctl / mmap | 照常成功 | 内核自己查 `copro_pci_get_stall()`，返回 `-EBUSY` |
| WAKEUP 的效果 | 记日志 | 经 `copro_pm_runtime_get_sync` 唤醒链路；不直接改 +0，+0 只由 copro_pm 的 resume 事件清（两者的先后属 copro_pm，未核对） |
| state 页映射长度 | 不限 | 只映射 1 页 |

### 7. COPRO 实例

- 表的位置：`copro_pci_get_region(19, &region)` 返回的虚拟地址**原样**作为表基址 → **表在区域 19 的偏移 0**；项数 128 → 占 0x1800 字节；**没有头部、没有魔数**。【确认】`[LQ:lq_set_online_work@0x2688..0x2728]`（项数 0x80 存入实例，`region.virt` 存为表地址）
- 区域 19 = BAR4 + 0x7c0_0000，大小 0x40_0000，对应 Vivian 物理 0x2_13c0_0000。【确认】本次复核 `copro_pci_space_info[19]`（copro_pcie.ko `.data+0x1e8`）
- AP 内核**从不初始化或写入** COPRO 表（唯一例外是 ioctl 0x6c03 清零一项）；表由 Vivian 填。【确认】全模块对表的写只有 `[LQ:lq_ioctl@0x15c..0x164]`
- 有效表项的识别：查找只看名字；debugfs 只看 `addr != 0`。【确认】`[LQ:lq_copro_tbl_show@0x31b0]`
- `copro_pci_get_region(19)` 失败 → 报 FAULT，上线工作中止，驱动保持离线。【确认】

**地址换算** `copro_pci_target_to_addr(u64 target, out)`【确认】`[PCIE:copro_pci_target_to_addr@0x34dc..0x3560]`，表数据本次复核（`copro_iatu+0x228` 起，每项 0x20：`u8 bar; u32 bar_off; u64 target_base; u64 size`）
- 在 inbound iATU 表里找满足 `base <= target < base + size` 的窗口；`off = target − base + bar_off`
- 输出 `{ u64 phys = BAR[bar] 的 CPU 物理基址 + off; u64 virt = BAR[bar] 的内核映射基址 + off }`（注意顺序与 `copro_pci_get_region` 的 `{virt, phys, size}` 相反）
- 找不到窗口 → `-ENOMEM`；设备未就绪 → `-ENODEV`
- 9 个窗口同 lowlevel-notes 第 3 节。区域 19 落在窗口 8（BAR4+0x42_1000 ↔ 0x2_0c42_1000，大小 0x7bd_f000），即 `BAR4 偏移 = target − 0x2_0c00_0000`
- 换算不限于区域 19：COPRO 表项的 `addr` 可以指向任何 inbound 窗口（例如 SENSOR_HUB_DDR / SRAM）。【推断】传感器服务的 `is_ddr` 标志可能就是选这个

**mmap（队列）** `[LQ:lq_mmap@0x680..0x7e0]`【确认】
1. `copro_pci_get_stall()` 真 → `-EBUSY`；`copro_pm_runtime_get_sync`
2. `vm_pgoff >= copro_cnt + ap_cnt` → `-EINVAL`（`invalid offset`）。离线时两个计数都是 0，所以任何队列偏移都失败
3. 期望长度 `want = (e_sz * e_cnt + 0x103f) & 0xfffff000`（32 位运算，= `round_up(e_sz*e_cnt + 0x40, 4096)`）；`vm_end − vm_start != want` → **`-EINVAL`**（`lq_mmap size mismatch`）。长度必须**恰好相等**
4. COPRO 队列：`copro_pci_target_to_addr(entry.addr)` 失败 → `-ENOMEM`；页保护改为 `pgprot_noncached`（AttrIndx = 设备内存 nGnRnE，加 PXN|UXN）；`remap_pfn_range(vma, vm_start, phys >> 12, want, prot)`
5. AP 队列：见第 8 节
6. `copro_pm_runtime_put_sync`

队列缓冲区格式（内核 `lq_read` / `lq_write` 证实）：`+0x00 u32 wr_idx`，`+0x40` 起 `e_cnt` 个 `e_sz` 字节的槽位；读者索引在句柄里；写者不查满；读用 `dmb oshld`，写完数据后 `dmb oshst` 再写 `wr_idx`。【确认】`[LQ:lq_read@0x1ad8..0x1b7c]` `[LQ:lq_write@0x175c..0x17cc]`

### 8. AP 实例

上线工作里的顺序 `[LQ:lq_set_online_work@0x2594]`【确认】：
1. `copro_pci_get_dev()` 取 PCI 设备的 `struct device`；把它 +0x278 处的指针抄到本平台设备的同一偏移（【推断】是 `dma_ops`：紧邻其后的 +0x280 / +0x288 被当作 `dma_mask` / `coherent_dma_mask` 使用），再做 `dma_coerce_mask_and_coherent(本设备, PCI 设备的 dma mask，取不到则 32 位)`
2. `lq_cmd_init`：`lite_ipc_init(0x22231308)` + `lite_ipc_register_msg_cb(handle, lq_handle_resp)`
3. `copro_buffer_alloc("litequeue", 0x1000000, GFP_KERNEL)`：16 MiB。取其 DMA 地址（对象 +0x28 → 首指针 → +0x10）和内核虚拟地址（对象 +0x30）。【确认】指针链；【推断】+0x28 是 `sg_table *`
4. `lq_send_create_instance_cmd(dev, dma_addr, 16 MiB, 128 项, 类型 0)`
5. 成功：AP 表项数 = 128，**AP 表地址 = 缓冲区虚拟地址（偏移 0）**，记录 DMA 基址和缓冲区对象

**发给 Vivian 的 liteipc 命令**【确认】`[LQ:lq_send_create_instance_cmd@0x2be4..0x2c84]`：`lite_ipc_send(handle, msg, 20)`，5 个 u32：

| 字 | 值 | 含义 |
|---|---|---|
| 0 | 0x22231308 | 消息 ID |
| 1 | dma_addr 低 32 位 | |
| 2 | dma_addr 高 32 位 | |
| 3 | `(size >> 14) & 0xffff` | 16 KiB 为单位；16 MiB → 0x400 |
| 4 | `0x20 | (type & 3) << 14 | (entries & 0xff) << 16` | 现值 0x00800020（type 0，128 项） |

- 字 4 各位段的名字（低 4 位 = 消息类型 0 请求 / 1 回复，bit 4..7 = 命令 2 “建实例”，31..28 = 结果码）是【推断】；位的位置是【确认】

**等待的回复** `[LQ:lq_handle_resp@0x2e6c]`【确认】
- 回调收到 `(data, len)`；**`len >= 29` 直接 `__fortify_panic`（BUG）**——回复不得超过 28 字节（7 个 u32）
- 字 0 必须 = 0x22231308，否则 `Invalid msg_id`
- **字 4 的低 4 位必须 = 1**，否则 `Invalid msg type`
- 通过后把字 4 存回命令结构并 `complete()`；发送方检查 **字 4 的 bit 31..28 == 1** 才算成功，其他值 → `lq command failed with code`（`-EIO`）
- 字 1..3 不看

**超时与重试**【确认】`[LQ:lq_send_create_instance_cmd@0x2c38..0x2d1c]`
- 每次等待 375 jiffies（HZ=250 → **1.5 s**）；超时 `-ETIMEDOUT`
- `lite_ipc_send` 返回非 0：睡 500 ms，记 `-EAGAIN`
- 共 **51 次**尝试（计数 50 递减到 0）；下线标志置位时提前停止。全无回复时约 76.5 s
- 同一时刻只允许一条命令（`lq command is pending` → `-EBUSY`）

**没有回复的后果：驱动照常上线，只是没有 AP 实例**【确认】`[LQ:lq_set_online_work@0x27f0..0x282c → 0x2688]`
- 释放 16 MiB 缓冲区，报 `lq failed to create AP instance`，`lq_cmd_deinit`，然后**继续**建 COPRO 实例、注册 `/dev/lq`、置 online
- 此时查找只看 COPRO 表（每次查找打印 `AP table not init`）
- `lq_cmd_init` 失败、`copro_buffer_alloc` 失败同样只是跳过 AP 实例
- 没有后续重试；要等下一次下线/上线循环

**AP 表与 Vivian 的写入方式**
- AP 表在缓冲区偏移 0，128 × 0x30 = 0x1800 字节；AP 内核不初始化、不写入（除 0x6c03）。【确认】
- 缓冲区初始内容为 0【推断】（`copro_buffer_alloc` 内部走 DMA 分配；本模块没有 memset）
- Vivian 需要自己把 `{name, e_sz, e_cnt, addr}` 写进这张表，`addr` 用 **AP 的 DMA 地址**，范围在 `[dma_base, dma_base + 16 MiB)`；队列缓冲区也在这 16 MiB 内。【确认】内核按 `addr − dma_base` 计算偏移（`[LQ:lq_open@0x115c..0x1170]`、`[LQ:lq_mmap@0x794..0x7ac]`）
- 队列缓冲区偏移必须页对齐、占整页：用户 mmap 时 `vm_pgoff = (addr − dma_base) >> 12`，然后 `dma_mmap_attrs(PCI 设备, vma, 缓冲区虚拟地址, dma_base, 16 MiB, 0)`。【确认】
- Vivian 用什么通道写 AP 内存（outbound iATU 直写还是 HDMA）本模块看不出来。【未解决】

### 9. 上线/下线、WAKEUP / CLOSE 语义、内核 API

**probe** `[LQ:lq_probe@0x22a0]`【确认】
1. debugfs（失败忽略）；初始化延迟工作 `lq_set_online_work`；分配状态页；初始化 `tbl.lock`
2. `copro_pm_cons_register("liteuqeue_pm_notify", {mask=0x9, prio=4, cb=lq_pm_notify, priv=pdev})`，失败 → probe 失败
3. `copro_cons_register("liteuqeue_pcie_notify", {mask=0x73, prio=4, cb=lq_pcie_link_state_notify, priv=pdev})`，失败 → probe 失败
4. `copro_pci_get_pci_dev()` 非空且未上线 → 立刻排队上线工作；为空 → 打印 `PCIe not ready during probe for lite_queue.`，等事件

**驱动状态的通知**（回调原型 `int cb(const char *name, int event, void *priv)`）【确认】`[LQ:lq_pcie_link_state_notify@0x2984]` `[LQ:lq_pm_notify@0x2888]`

| 来源 | 事件 | 动作 |
|---|---|---|
| copro（PCIe） | 1 | linkup：未上线则排队上线工作 |
| copro（PCIe） | 0、6 | linkdown：`lq_set_online(false)`（两个事件号走同一分支，6 的名字未知） |
| copro（PCIe） | 4 / 5 | 置 / 清状态页 `pcie_stall` |
| copro_pm | 0 / 3 | 置 / 清状态页 `suspended`（suspend 时若计数非 0 只告警） |
| debugfs `state` | `online` / `offline` | 排队上线工作 / `lq_set_online(false)` |
| remove | | `lq_set_online(false)` |

- 消费者描述符布局 `{u64 事件位掩码; u32 优先级; 回调; priv}`：bd_event 按优先级升序插入链表。【确认】`[BDE:bevent_comsume_register@0xb10..0xb58]`；掩码按 `1 << event` 匹配【推断】（0x73 = 事件 {0,1,4,5,6}，0x9 = {0,3}，与回调里处理的事件号吻合）

**上线工作** `lq_set_online_work`：第 8 节步骤 1–5 → COPRO 实例（第 7 节）→ `misc_register` → 状态页 `{0, 1, 0, 0}` → `kernel_count = 0` → 置 ONLINE 标志。【确认】
**下线** `lq_set_online(false)` `[LQ:lq_set_online@0x1e44]`【确认】：取消未执行的上线工作 → 状态页 online = 0 → 清 ONLINE 标志 → `misc_deregister` → 对仍在用的内核句柄打印并减引用 → 等计数归零（≤ 约 10 s）→ 清 COPRO 实例 → 释放 AP 缓冲区、清 AP 实例 → `lq_cmd_deinit`。
用户态已有的队列映射不会被撤销。【推断】（没有 unmap 调用；链路断开后访问 BAR 映射的后果取决于硬件）

**WAKEUP（0x6c05）**：本身只打印。实际效果来自 ioctl 公共路径里的 `copro_pm_runtime_get_sync` / `put_sync`：同步唤醒协处理器链路。用户库在 `state[0] != 0` 时调它，然后直接访问队列。【确认】代码路径；【推断】设计意图
**CLOSE（0x6c04）**：只清 in-use 位，不影响映射、不影响其他打开者、不通知 Vivian。【确认】

**内核导出 API**（`EXPORT_SYMBOL`；使用者：copro_common(`lq_open`)、copro_sensor、copro_als、vivid、copro_test）【确认】

| 函数 | 行为 | 失败返回 |
|---|---|---|
| `void *lq_open(const char *name)` | 名字 < 32；要求 ONLINE；查 stall；占一个内核句柄槽（128 个，每个 0x58 字节）；查表；置 in-use；COPRO 用 `target_to_addr` 的 virt，AP 用 `virt + (addr − dma_base)`；读、写索引都初始化为当前 `wr_idx`（从最新开始） | NULL |
| `int lq_close(void *h)` | 清 in-use 位，引用减到 0 时清槽 | -1（句柄非法/离线）、`-EINTR` |
| `int lq_read(void *h, void *buf, u32 cnt)` | 返回读到的元素数（≥ 0），`memcpy` 直接读共享内存 | -1、-16（stall） |
| `int lq_write(void *h, const void *buf, u32 cnt)` | 返回 cnt，不查满 | -1、-16 |
| `int lq_getinfo(void *h, struct lq_info *out)` | 拷出 48 字节 `{name, e_sz, e_cnt, addr}` | -1 |
| `int lq_get_avail_cnt(void *h)` | `(wr − rd) mod e_cnt` | -1、-16 |

- 内核 API 不看状态页的 suspended；每次调用自己做 `copro_pm_runtime_get_sync/put_sync` 并增减 `kernel_count`。【确认】

---

## Part III — 用户态 ABI 交叉核对

### 10. pico-copro / copro-sim 与真实内核的差异

**A. pico-copro 依赖了真实模块没有、或不同的行为**

| # | 位置 | pico-copro 的做法 | 真实内核 / 原厂库 | 影响 |
|---|---|---|---|---|
| 1 | `literpc.c` `open_eptdev` | 同名端点已存在：`addr == -1` → 返回 `-EEXIST`；否则去 open 复用 | **条件反了**。原厂库：`atoi(addr) == -1`（存在但没人打开）→ `We will reuse it`，直接 open；否则 → `already exists and has ept … Cannot reuse it` + `Duplicate name`，返回 `-EINVAL`。【确认】`[VLIB:literpc_open_eptdev@0x4850..0x4898, 0x4980]`。内核行为与原厂库一致：未打开的可 open；已打开的 open 得 `-EBUSY` | 服务端进程异常退出后重启：原厂库能复用遗留端点，pico-copro 失败；端点正被占用时 pico-copro 重试 1000 次（约 1 s）后才以 `EBUSY` 失败。README “同名端点已存在时复用：同”不成立 |
| 2 | `literpc.c` `do_send` / `server_thread` | 允许 `in_len == 0`、服务端 `out_len == 0`，写 16 字节 | 内核拒绝 < 17 字节的写（`-EINVAL`） | 空请求得 `-EIO`；空回复发不出去，对端超时。内核服务端的做法是“空输出不回复” |
| 3 | `literpc.h` `LITERPC_WIRE_MAX_PAYLOAD 488`、README | 认为线上负载上限 488，超过就告警 | rpmsg 缓冲区是 1024，上限就是 1000（第 2 节笔记更正） | 只是多余告警，无功能影响 |
| 4 | `literpc.c` `do_send` | 任何 write 失败都折成 `-EIO` | 内核区分 `-EBUSY`（PCIe stall）、`-EPIPE`（端点被销毁）、`-EINVAL`、`-ENOMEM`、`-ERESTARTSYS`（等发送缓冲区 15 s 超时；【推断】没有待处理信号时用户态会看到 errno 512） | 调用方无法区分“稍后重试”与“会话已死” |
| 5 | `literpc.c` `literpc_create_server(…, NULL, 0, …)` | 允许建固定地址 0 的服务端 | AP 地址 0 是内核名字服务；同名端点 `svr-FIXED_ADDR_0` 已存在且被内核占用 | 必然失败（按 #1 的逻辑是 1 s 后 `EBUSY`） |
| 6 | `literpc.c` `open_eptdev` | 靠 `atoi()` 解析 `addr` | 内核用 `%u` 打印，未打开时是 `4294967295`；`atoi` 在 LP64 的 glibc/bionic 上截断成 -1（原厂库同样依赖这一点） | 可用，但属实现相关行为；洁净室驱动必须照样输出 `%u` |
| 7 | `litequeue.c` `mgr_init`（`pthread_once`） | 第一次用时打开 `/dev/lq` 并映射状态页，失败结果永久缓存 | `/dev/lq` 只在上线后出现；上线可能比模块加载晚很多（Vivian 不回复建实例命令时晚约 76 s） | 过早调用一次 `lq_open`，本进程之后永远失败 |
| 8 | `litequeue.c` `lq_open` | `e_sz` 不是 8 的倍数 → 拒绝（`EPROTO`） | 内核对 COPRO 队列只打印错误，对 AP 队列不检查 | pico-copro 更严；遇到这类 AP 队列会与原厂行为不同 |
| 9 | `litequeue.c` `lq_close` 注释 | 认为对已关闭句柄发空名字 CLOSE 会被驱动“无害地拒绝” | 空名字命中第一个全零表项，清它的 in-use 位并返回 0；只有表里没有空项时才 `-EINVAL` | 无实际危害，注释不准确 |
| 10 | README “名字服务的注册机制未知” | | 已解决：建并打开名为 `svr-<名字>` 的端点即注册（第 3 节） | 用 pico-copro 建的服务端，对端可以按名字找到 |

上表“真实内核”一栏的依据见 Part I / II 对应小节（均为【确认】，除表内另注）；pico-copro 一栏来自直接阅读所列函数的源码。

其余核对一致的点【确认】：ioctl 号与 136 / 48 字节结构；`device/name` 与 `ept_name` 的 sysfs 路径；16 字节用户头；read 一次一条；write 成功返回全长；状态页四个字段；OPEN 返回值直接当 mmap 偏移；映射长度公式；DESTROY 在端点 fd 上发。

**B. copro-sim（`difftest/sim.c`）与真实内核不同的地方**（两个库对 sim 表现一致，不代表对真实内核也正确）

LiteRPC：
- 端点编号从 0 起；真实内核 `literpc0` 是内核名字服务，内核客户端也占编号
- 地址在 CREATE 时分配（0x420 起）并立刻写进 `addr`；真实内核在 **open** 时分配（0x400..0x7ff），未打开时 `addr` = `4294967295`
- 同一端点设备可多次 open；真实内核第二次 open 得 `-EBUSY`
- 写长度：只把 < 16 当短写记录，接受 16 和 > 1016；真实内核只接受 17..1016
- 地址 0 的名字服务在 sim 里同时解析“远端服务”和本地 `svr-` 端点，并在本地端点之间按地址转发；真实系统里 AP 发往地址 0 的查询只到 Vivian 的名字服务，AP 内核的名字服务只回答**来自 Vivian** 的查询，rpmsg 不做本地回环
- 未知 ioctl 返回 `ENOTTY`；真实内核返回 `EINVAL`
- DESTROY 后 sim 关闭数据套接字；真实内核是 read/write `-EPIPE`、poll `EPOLLERR`

LiteQueue：
- OPEN 返回 `0x100000 + (i << 12)`；真实内核返回 `映射号 << 12`（可以是 0）
- 找不到队列：errno `ENOENT`；真实内核返回 -1（errno `EPERM`）
- 不回填 +0x28 的地址；真实内核回填
- mmap 接受“不超过队列大小”的任意长度；真实内核要求恰好相等
- CLOSE / WAKEUP 永远成功；真实内核 CLOSE 对不存在的名字返回 `-EINVAL`，所有命令在 stall 时 `-EBUSY`
- 没有 0x6c01（-524）和 0x6c03（清表项）的语义

---

## 笔记更正汇总

| 笔记 | 原说法 | 更正 | 证据 |
|---|---|---|---|
| literpc-notes“更正”、virtio-notes §6、lowlevel-notes §5 | AP rpmsg 缓冲区 512，LiteRPC 负载上限约 488；GKI `virtio_rpmsg_bus` 是主线原样 | 缓冲区 1024（copro_virtio 设置，GKI 模块读取），负载上限 1000；GKI 模块与主线有差异（可配置缓冲区大小、导出 `__rpmsg_create_channel`、日志文本不同） | `[GKI-RPMSG:rpmsg_probe@0x16c]` `[CV:master_vdev_probe@0x2338]` |
| literpc-notes §5 | 名字服务注册机制待查，猜测用 rpmsg 名字公告 | 不用公告。两侧各在地址 0 跑名字服务；AP 侧在内核里，按 `svr-<名字>` 端点名查找 | `[LR:literpc_ns_cb]` |
| literpc-notes §6 | 主线 `rpmsg_char` 几乎可直接当 LiteRPC 用 | 不行：8 字节地址头、136 字节 ioctl、自有地址池 0x400..0x7ff、`addr`/`ept_name` 属性、地址 0 的内核名字服务、write 长度规则与 `-EBUSY`、1024 字节缓冲区，原厂库都依赖 | Part I |
| litequeue-notes §4 | 0x6c03 未用 | 已实现：把指定名字的表项清零 | `[LQ:lq_ioctl@0x134..0x164]` |
| litequeue-notes §4、§8 | OPEN 参数除 name 外字段待查 | `+0x20 e_sz, +0x24 e_cnt, +0x28 u64 addr`，与表项同构 | `[LQ:lq_ioctl@0x3f4..0x404]` |
| litequeue-notes §4 | mmap 偏移 = 魔数 0x12345 | 是页偏移；字节偏移 0x12345000 | `[LQ:lq_mmap@0x5c4]` |
| litequeue-notes §5 | 回复“第 4 字低 4 位 = 1，其余为状态码” | 是第 5 个字（下标 4）：低 4 位 = 1，bit 31..28 = 1 才成功；请求的字 3 = `size >> 14`（16 位） | `[LQ:lq_handle_resp@0x2edc]` `[LQ:lq_send_create_instance_cmd@0x2ce8]` |
| litequeue-notes §8 | 状态页字段待查 | 见第 6 节 | |
| pico-copro README | 同名端点复用与原厂相同；消息负载上限约 488；名字服务注册机制未知 | 复用条件相反；上限 1000；注册是隐式的 | Part III |

---

## (A) 设备模型必须满足的条件

前提（由 copro_pcie / copro_liteipc / copro_virtio 的文档负责）：PCI 枚举、BAR0/2/4、inbound iATU、MSI、IPC 门铃、资源表握手（0xa55）。以下只列这两个模块自己的要求，按发生顺序。

**让 copro_literpc 走通**
1. Vivian 资源表的通道列表里要有名字恰为 `rpmsg_chrdev:A55` 的通道（Vivian DT：Vivian 视角 src 0x407 / dst 0x408）。没有它 literpc 不会 probe
2. 接受 AP 分配的 **1024 字节** rpmsg 缓冲区（16 字节 rpmsg 头 + 最多 1008 字节负载）。缓冲区个数：vring ≥ 256 项时 512 个，否则 2 × vring 项数；前一半收、后一半发。【确认】`[GKI-RPMSG:rpmsg_probe@0x150..0x1c0]`
3. 不要指望 rpmsg 名字公告；AP 侧也不会发
4. **Vivian 地址 0 上要有名字服务**：收到 `src = AP 临时地址(0x400..0x7ff), dst = 0`、负载 `[seqno][7 字节][服务名\0]` 的消息后，向该 src 回 `[同一 seqno][7 字节 0][u32 地址 或 0xffffffff]`。AP 客户端默认等 5 s
5. 各服务端点：回复必须发往请求的 src、带回请求的 seqno（AP 只校验第 0 字节）；负载 1..1000 字节。**不要发空负载**（AP 侧发不出空负载，协议里不存在）
6. 若要测试“Vivian 调 AP 的服务”：先向 **AP 地址 0** 发名字查询（名字必须 NUL 结尾、含 NUL ≤ 28 字节，否则 AP 内核 BUG），拿到地址后再发请求
7. 不要向 AP 上刚创建、尚未完成 open 的端点地址发消息：接收回调会解引用还没赋值的端点指针。【推断】（`rpmsg_create_ept` 返回后才保存指针，窗口很小）
8. `copro_pci_get_stall()` 必须为假，否则所有 write 得 `-EBUSY`

**让 copro_litequeue 走通**
1. DT 里有 `compatible = "bytedance,copro-lite_queue"` 的平台设备节点
2. PCI 设备已 probe（`copro_pci_get_pci_dev()` 非空），或之后经 copro 事件链投递事件 1（linkup）
3. liteipc 通道可用：能把 5 个 u32 `[0x22231308, addr_lo, addr_hi, 0x400, 0x00800020]` 送到 Vivian
4. Vivian 在 1.5 s 内回 `[0x22231308, x, x, x, w4]`，其中 `w4 & 0xf == 1` 且 `w4 >> 28 == 1`，总长 **≤ 28 字节**（超长会让 AP 内核 BUG）。不回复：AP 重试 51 次（约 76 s）后放弃 AP 实例，仍然上线
5. BAR4 偏移 0x7c0_0000 起 4 MiB（区域 19）必须是可读写的存储；偏移 0 起 0x1800 字节是 COPRO 表。全零 = 没有队列，足以让驱动上线并创建 `/dev/lq`
6. 要让 AP 打开某个 COPRO 队列：在表里写 `{name[32], e_sz(8 的倍数), e_cnt, addr}`，`addr` 是落在某个 inbound 窗口内的 Vivian 物理地址（区域 19 内即 0x2_13c0_0000 + 页对齐偏移）；该处放 `u32 wr_idx`（< e_cnt）+ 0x40 起的元素区
7. 要让 AP 打开某个 AP 队列：经 Vivian→AP 的内存通路，在 AP 缓冲区偏移 0 的表里写表项，`addr` = 步骤 3 里的 DMA 基址 + 页对齐偏移；数据写到该处。QEMU 里没有 SMMU（原厂 config 无 `ARM_SMMU*`）时 DMA 地址即 guest 物理地址【推断】
8. 生产者按“写数据 → 更新 `wr_idx`”的顺序写；可随时覆盖旧数据
9. 断链 / stall / suspend 的模拟：通过 copro 事件 0 或 6、4、5 以及 copro_pm 事件 0、3 传到本模块（由 copro_pcie / copro_pm 触发）

## (B) 桩 / 环境需求

**DT**
- `soc { copro,lite_queue { compatible = "bytedance,copro-lite_queue"; copro,lite_queue; }; }`（原厂 dtbo_064：fragment 目标 `&soc`）。本模块不读属性
- copro_literpc 不需要 DT 节点

**符号提供者与本模块期望的语义**（P0 用原厂模块即可；若换成桩，必须满足这些语义）

| 符号（提供者） | 调用方式 | 期望 |
|---|---|---|
| `copro_pci_get_stall(void)`（copro_pcie） | 两个模块 | 返回 bool；真 → write / ioctl / mmap / 内核 API 返回 `-EBUSY`(-16) |
| `copro_pm_runtime_get_sync(struct device *)` / `put_sync`（copro_pm） | 每次发送、每次 LQ ioctl/mmap/内核 API 前后 | 返回值被忽略；不能长时间阻塞 |
| `copro_pm_cons_register(name, desc)` / `copro_cons_register(name, desc)`（copro_pm / copro_pcie） | probe | **必须返回 0**；`desc = {u64 mask; u32 prio; int (*cb)(const char *, int, void *); void *priv}`；之后在事件发生时调 `cb(name, event, priv)` |
| `copro_pm_cons_deregister(name)` / `copro_cons_deregister(name)` | remove | |
| `copro_pci_get_pci_dev(void)` | LQ probe、debugfs | 非空 = PCIe 已就绪 |
| `copro_pci_get_dev(void)` | LQ 上线工作 | 返回带可用 `dma_ops` / `dma_mask` 的 `struct device *`；空 → 不上线 |
| `copro_pci_get_region(19, out)` | LQ 上线工作 | 返回 0 并填 `{virt, phys, u32 size}`；非 0 → 不上线 |
| `copro_pci_target_to_addr(u64, out)` | LQ mmap / `lq_open` / debugfs | 返回 0 并填 `{phys, virt}`；非 0 → `-ENOMEM` / NULL |
| `copro_buffer_alloc(name, size, gfp)` / `copro_buffer_free(buf)` | LQ AP 实例 | 返回对象：+0x28 处指针链给出 DMA 地址，+0x30 是内核虚拟地址；对象必须能配合 `dma_mmap_attrs(PCI 设备, …)` |
| `lite_ipc_init(u32 id)` / `lite_ipc_register_msg_cb(h, cb)` / `lite_ipc_send(h, buf, len)` / `lite_ipc_deinit(h)`（copro_liteipc） | LQ 命令通道 | init 返回非空句柄；register / send 返回 0 表示成功；收到首字为该 id 的消息时调 `cb(data, len)`，`len ≤ 28` |
| `bevent_mgr_init/deinit`、`bevent_push`、`bevent_comsume_register/deregister`（bd_event） | literpc | `bevent_mgr_init` 返回非 0 → literpc 模块初始化失败；`bevent_push` 失败只告警 |
| `trace_report(u32 code, NULL, fmt, …)`（trace_console） | 两个模块的故障路径 | code：literpc 0x700，litequeue 0x800；返回值不用 |

**内核设施**：rpmsg 核心（内置）+ 原厂 GKI `virtio_rpmsg_bus.ko`（带 1024 字节缓冲区支持；主线版本固定 512，不能直接替代）；misc、debugfs、`remap_pfn_range`、`dma_mmap_attrs`、`system_wq`；`CONFIG_ARCH_HAS_DMA_OPS=y`（LQ 抄 `dma_ops` 指针）。
**MODVERSIONS**：两个模块的导入/导出 CRC 列在 `out/dep/p0-dep-literpc-litequeue/modversions.txt`。同一原型的不同符号 CRC 相同（如 `rpmsg_sendto` = `rpmsg_trysendto`，`copro_pm_cons_register` = `copro_cons_register` = `literpc_bevent_cons_register`），说明 CRC 只由类型决定。【确认】数据；【推断】由 gendwarfksyms 生成
**用户态环境**：无 devtmpfs / uevent helper，initramfs 要自己建节点（`/sys/class/literpc/*/dev`、`/sys/class/misc/lq/dev`，节点会动态出现和消失）；LQ 调试需要挂 debugfs。

**加载顺序**（modules.load）：bd_event → copro_pm → copro_pcie → copro_liteipc → copro_litequeue → copro_literpc → copro_virtio；trace_console 在后但被依赖关系提前。【确认】`modules.load` 行 395–426

## (C) 给洁净室驱动作者的行为规格

只描述外部可观察的行为；要让原厂 `literpc.so` / `lite_queue.so` 和 pico-copro 不改就能跑，下面每一条都要满足。

**LiteRPC 字符设备**
1. class `literpc`；对名为 `rpmsg_chrdev:<域>` 的 rpmsg 通道各建一个控制设备 `literpc_ctrl<N>`，其 sysfs `device/name` 读出 `rpmsg_chrdev:<域>\n`
2. 控制设备 ioctl `0x4088b501`（136 字节 `{name[128], u32 src, u32 dst}`）：建端点设备 `literpc<M>`（控制设备的子设备，同 class），不查重，返回 0。其他命令 `-EINVAL`
3. 端点设备 sysfs 至少提供：`ept_name`（完整名字 + `\n`）、`addr`（`%u\n`；未打开时 `4294967295`）
4. open：已打开 → `-EBUSY`；`src == 0xffffffff` 时从 0x400..0x7ff 分配本端地址，否则用给定地址；地址冲突 → `-EINVAL`；地址耗尽 → `-ENOMEM`
5. close：释放 rpmsg 端点和自动地址，丢弃未读消息，**保留端点设备**，可再次 open
6. 端点 ioctl `0xb502`：销毁端点设备并返回 0；该 fd 之后 read/write `-EPIPE`、poll `EPOLLERR`；其他命令 `-EINVAL`
7. read：一次一条；内容 `u32 对端地址 + u32 本端地址 + rpmsg 负载`；缓冲区不够则截断并丢弃余下部分；空队列时阻塞或 `-EAGAIN`；端点消失 `-EPIPE`
8. write：总长 17..1016，否则 `-EINVAL`；前 4 字节忽略，`+4` 的 u32 是目标地址，`+8` 起原样作为 rpmsg 负载；成功返回总长；链路 stall `-EBUSY`；端点消失 `-EPIPE`；`O_NONBLOCK` 时不等发送缓冲区
9. poll：有消息 `EPOLLIN|EPOLLRDNORM`；端点消失 `EPOLLERR`；不报 `EPOLLOUT`
10. rpmsg 负载上限 1008 字节（缓冲区 1024）
11. 每个域在**本侧地址 0** 提供名字服务：请求数据 = 服务名（NUL 结尾，含 NUL ≤ 28），回复 = u32：名为 `svr-<服务名>` 且已打开的端点的地址，否则 0xffffffff；回复带回请求的 8 字节头的第 0 字节
12. rpmsg 通道移除时销毁全部端点设备
13. 若还要让其他原厂内核模块链接：导出第 3 节列出的 `literpc_*` 符号，语义同上

**LiteQueue**
1. 上线后才存在的 misc 设备 `/dev/lq`；open/close 无副作用
2. ioctl 参数统一 48 字节 `{name[32], u32 e_sz, u32 e_cnt, u64 addr}`，先拷入；stall 时全部 `-EBUSY`
   - `0x6c01` → -524；`0x6c02` → 回填三字段，返回 `映射号 << 12`，找不到返回 -1；`0x6c03` → 清表项；`0x6c04` → 0，找不到 `-EINVAL`；`0x6c05` → 唤醒链路，返回 0；其他 `-EINVAL`
3. 查找顺序：AP 表优先，再 COPRO 表；名字按 32 字节比较
4. 映射号：COPRO 第 i 项 = i，AP 第 i 项 = 128 + i
5. mmap：页偏移 0x12345 → 状态页（1 页，可读写）；页偏移 = 映射号 → 队列，长度必须等于 `round_up(e_sz*e_cnt + 0x40, 4096)`，否则 `-EINVAL`；COPRO 队列按非缓存设备内存映射 BAR，AP 队列映射 AP 缓冲区内 `addr − dma_base` 处
6. 状态页：`+0 suspended`、`+4 online`、`+8 pcie_stall`（内核写）、`+0xc user_count`（用户写，上线时清 0）
7. COPRO 表：PCIe 区域 19（BAR4+0x7c0_0000）偏移 0，128 项 × 48 字节，无头部；`addr` 是 Vivian 物理地址，经 inbound iATU 表换算
8. AP 实例：分配 16 MiB DMA 内存，经 liteipc 发 `[0x22231308, lo, hi, size>>14, 0x20|type<<14|entries<<16]`，等 `[0x22231308, …, 字4: 低4位=1 且 高4位=1]`；每次 1.5 s，最多 51 次；失败则不带 AP 实例上线。AP 表在该内存偏移 0
9. 队列内存：`+0 u32 wr_idx`，`+0x40` 元素区；单生产者覆盖写，读者自持读索引；打开时从当前 `wr_idx` 开始
10. 上线条件：PCIe 链路可用；linkdown 时下线并移除 `/dev/lq`，状态页 online 先清 0，等待进行中的访问结束（≤ 10 s）
11. 若还要让其他原厂内核模块链接：导出第 9 节的 6 个 `lq_*` 符号

## 未解决

- Vivian 侧名字服务（`lite_rpc_ns`）如何得知 Vivian 本地服务的地址：推测与 AP 对称，未看 Vivian 侧二进制
- Vivian 往 AP 实例内存写表项和数据走哪条通路（outbound iATU 直写 / HDMA），以及它是否检查命令里的 size / entries
- 建实例命令字 4 各位段的正式含义（0x20、type 的取值集合）；回复里除字 0、字 4 外是否有内容
- copro（PCIe）事件 6 的名字；事件 2、3 是否存在（本模块未订阅）
- `struct virtio_device` 偏移 0x3d8 的字段在 ACK 源码中的名字（未对照 ACK 源码）
- `copro_buffer_alloc` 返回对象的完整结构、16 MiB 从哪个池分配（属 copro_pcie）
- liteipc 把 0x22231308 消息放在哪个域/通道、内存模式下回调的 `len` 是否可能超过 28（属 copro_liteipc；超过会触发本模块 BUG）
- 原厂 `lite_queue.so` 的行为只引用了既有笔记和字符串，没有重新反汇编核对；`literpc.so` 只核对了端点复用分支
- 本文全部结论来自静态分析，没有在 QEMU 里运行验证
