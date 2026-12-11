# psl_literpc（B4）：LiteRPC 字符设备 ABI + AP 名字服务

洁净室实现，派生自主线 6.12.58 `drivers/rpmsg/rpmsg_char.c` + `rpmsg_ctrl.c`（GPL-2.0，保留其版权行）。行为规格：`docs/driver-plan.md` §6.3、`docs/p0-dep-literpc-litequeue.md` Part I §1–4 与 (C) LiteRPC 1–13。没有读、没有用任何原厂代码 / 反汇编 / 字符串。

## 外部行为（摘要）

| 项 | 实现 |
|---|---|
| 绑定 | rpmsg 驱动 `psl_literpc`，id 表 `rpmsg_chrdev:A55`，无 `.callback`（不建默认端点） |
| 设备号 / class | `alloc_chrdev_region(0x100000, "literpc")`；class `literpc`；控制设备与端点设备共用一个 minor ida |
| 控制设备 | `literpc_ctrl<N>`，父设备 = rpmsg 设备（`device/name` 来自 rpmsg 核心）；属性 `addr_used_count`、`addr_released_list_count` |
| CREATE | `0x4088b501`，136 字节 `{name[128], src, dst}`；先判命令（其他 -EINVAL）再拷参数（-EFAULT）；不查重；端点设备 `literpc<M>` 挂在控制设备目录下；返回 0；通道已移除的旧 fd 上 -ENODEV |
| 端点 open | 已打开 -EBUSY；src = 0xffffffff → 地址池 0x400..0x7ff（首轮循环递增；回绕后取最低空闲且不在最近释放的 100 个里，否则循环）；耗尽 -ENOMEM；`rpmsg_create_ept` 失败（地址冲突）→ 归还地址、-EINVAL；`src` 属性改写为分配到的地址，close 后不复位 |
| close | 销毁 rpmsg 端点、归还自动地址、丢弃未读消息；端点设备保留（`addr` = 4294967295） |
| DESTROY | 端点 fd 上 `0xb502`：销毁端点与节点，返回 0；之后 read/write -EPIPE、poll EPOLLERR；重复 DESTROY 返回 0；其他命令 -EINVAL |
| read | 一次一条：`u32 对端地址, u32 本端地址, 负载`；缓冲不够截断并丢弃余下；空队列阻塞 / -EAGAIN；端点消失 -EPIPE；队列无上限 |
| write | 判定顺序：stall -EBUSY → 长度 17..1016 否则 -EINVAL → -ENOMEM → -EFAULT → -ERESTARTSYS → 无端点 -EPIPE → `rpmsg_[try]sendto(buf+8, len-8, *(u32*)(buf+4))` 原样返回错误；成功返回总长 |
| poll | 有消息 EPOLLIN\|EPOLLRDNORM；端点消失 EPOLLERR；从不 EPOLLOUT（virtio 后端无 .poll） |
| 端点 sysfs | `name`(31) `src`(%d) `dst`(%d) `addr`(%u) `ept_name`(128) `kernel_ept` `tx_cnt` `rx_cnt` `tx_bytes` `rx_bytes`（`succ:%llu, fail:%llu`）`cb_cnt` `cb_bytes` `connected_cnt` `queue_depth` `queue_depth_max` `pcie_stall_cnt` `epipe_cnt` |
| AP 名字服务 | probe 时建内核端点设备 `svr-FIXED_ADDR_0`（= `literpc0`，本地地址 0，`kernel_ept=1`，用户 open 得 -EBUSY）；请求在 rx 回调里只拷 8+28 字节入队（≤32 个待处理），在有序 workqueue 里回答：帧 < 8 字节丢弃；数据前 min(长度,28) 字节内有 NUL → 找本控制设备下第一个 `ept_name == "svr-"+名字` 的端点（创建顺序），已打开回其地址否则 0xffffffff；无 NUL → 0xffffffff；回复 12 字节 `{seqno, 7×0, le32}` 发往请求的 src；stall 期间不回复 |
| 编号 | ida 名字号在设备删除时释放（minor 在最后一次 put 时释放）：每个通道周期重新得到 `literpc_ctrl0` / `literpc0`，即使旧 fd 仍打开 |
| stall | `psl_vivian_from_dev(rpdev)` 找到的 `psl_vivian_stalled()`（通道移除后置空，旧 fd 不再解引用）；另有测试开关 debugfs `psl_literpc/force_stall` |

不做（§6.3）：原厂内核 API `literpc_*`、bd_event、PM 回调 / runtime PM get/put（P3 不含 PM）、内核 API 的计时统计属性（`cb_time_*`、`rr_time_*`、`cb_thresh_us`、`timeout_cnt`、`seqno_mismatch_cnt`、`last_*`）。

## 构建

```
drivers/build.sh mainline psl_literpc          # W=1 C=1, WERROR=1, KMI_STRICT=1
DEBUG=1 drivers/build.sh mainline psl_literpc
drivers/build.sh stock psl_literpc             # check_ko.py
```
依赖：`psl_vivian_pci`（导入 `psl_vivian_from_dev`、`psl_vivian_stalled`）。

## 测试（无 vivian-ep）

`test/run-tests.sh [--no-icount] [--tag T] [base|debug|stock ...]`：
- `test/fakebus/psl_lrpc_fakebus.c`：**仅测试用**的 rpmsg 后端，注册通道 `rpmsg_chrdev:A55`（src 0x408 / dst 0x407）。显式地址精确分配、ANY ≥ 1024；dst 0xffffffff → -EINVAL，负载 > 1008 → -EMSGSIZE；debugfs `tx_full`（try → -ENOMEM，阻塞等 15 s / 信号 → -ERESTARTSYS）、`channel`（通道注册 / 注销）、`inject`（以任意 src 投递）、`remote`（发往无本地端点地址的消息记录 = “Vivian 侧”）。本地有端点的地址做**回环**（真实 rpmsg 不回环，仅用于测试）。`rpmsg_internal.h` 是主线原文件（与 ACK 相同，已核对）。
- `test/lrpc_test.c`：静态 TAP 测试，地址池期望值由独立参考模型给出；`test/payload/run.sh`：跑测试、卸载 / 反序重载 / 通道在时卸载、检查内核日志（与 debug 内核的 kmemleak）。
- 结果与证据见 `out/p1-reports/drv-literpc.json`、`logs/p1-drv-literpc-*.log`。
