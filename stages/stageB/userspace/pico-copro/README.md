# pico-copro（本地，不发布）

LiteRPC / LiteQueue 兼容库：让 AP（高通）侧的 Linux 程序不依赖原厂 Android 库，直接和 Vivian 协处理器通信。
目标是 ROADMAP 阶段 A4：在原厂内核模块上读出 IMU 和头部位姿。

> **未经真机验证。** 所有协议细节来自 SpaceOS 6.3.1 b19307 的静态分析（见 `../re/*-notes.md`）。
> 这是本地研究代码，按项目约定暂不提交、不发布。

## 内容

| 文件 | 作用 |
|---|---|
| `include/literpc.h` | LiteRPC API，与原厂 `literpc.so` 同名同签名（可直接替换） |
| `include/litequeue.h` | LiteQueue API，与原厂 `lite_queue.so` 同名同签名，另加 `lq_read_latest` 等扩展 |
| `include/pico_copro.h` | RPC 公共头、追踪服务客户端、SLAM 位姿解析、IMU 环形缓冲区、时间偏移 |
| `src/literpc.c` | `/dev/literpc_ctrlN` + `/dev/literpcN`：建端点、名字服务查询、同步/异步调用、服务端线程 |
| `src/litequeue.c` | `/dev/lq`：OPEN/CLOSE ioctl、mmap、单生产者多消费者环形读写 |
| `src/tracking.c` | `brpc_tracking_svr`：START/STOP/createDataChannel/setProperty 等命令；SlamDataQueue 解析 |
| `src/sensor.c` | `/dev/copro_sensor` 等：传感器配置 ioctl、mmap 环形缓冲区读取（带丢帧计数） |
| `tools/copro-cli.c` | 命令行工具 |
| `src/timesync.c` | `time_sync.ko` netlink 31 客户端（偏移自动更新） |
| `tests/test_host.c` | 不依赖设备的单元测试（90 项） |
| `difftest/` | 与原厂库的差分测试（见其 README） |

## 编译

```bash
make            # libpicocopro.a + copro-cli
make check      # 主机单元测试
make libpicocopro.so
```

C11 + pthread，无其他依赖。验证情况（2026-12-10）：

| 平台 | 编译器 | 严格警告 | 单元测试 | 内存检查 |
|---|---|---|---|---|
| Linux aarch64（Docker，Debian bookworm） | gcc 12.2 | 零警告 | 90/90 | ASan + UBSan 通过，无泄漏 |
| Linux aarch64（同上） | clang 14.0.6 | 零警告 | 90/90 | ASan + UBSan 通过 |
| macOS arm64 | Apple clang 17 | 零警告（含 -Wconversion） | 90/90 | UBSan + malloc 调试通过（ASan 在该 macOS 上自身无法初始化） |

复现：`docker run --rm --platform linux/arm64 -v "$PWD":/src:ro debian:bookworm`，容器内装 `gcc clang libclang-rt-14-dev make`，复制源码后 `make check`。

## 真机测试顺序（建议）

前提：原厂内核模块已加载、Vivian 已由原厂系统启动；需要 root（设备节点权限）。
可以先在原厂 Android 里用 NDK 编一个静态的 `copro-cli` 跑，再到 Arch 下跑。

1. `copro-cli domains` — 只读：确认 `rpmsg_chrdev:A55` 对应的 `literpc_ctrlN` 存在
2. `copro-cli lookup brpc_tracking_svr` — 只读：名字服务查询，验证 LiteRPC 收发、seqno、地址
3. `copro-cli lq-info SlamDataQueue` — 只读：验证 `/dev/lq` OPEN + mmap（队列需要已存在）
4. `copro-cli imu 50` — **会下发传感器配置**：验证 IMU 环形缓冲区和事件格式
5. `copro-cli pose 50 --no-start` — 只读：原厂追踪服务在跑时，直接读位姿，核对四元数顺序和坐标系
6. `copro-cli pose 50` — **会发 createDataChannel + START + STOP**：验证启动命令

建议用 `PICO_COPRO_DEBUG=1` 打开日志。每一步先在原厂 Android 下对照 logcat 里的原厂日志。

## 已知限制 / 待真机确认

- 消息负载实际上限约 488 字节（AP 侧 rpmsg 缓冲区 512 字节），超过会告警；原厂 API 上限 1000。
- `lq_open` 打开后从最新元素开始读；读得太慢会读到被覆盖的数据（协议本身没有反压）。
- COPRO 队列映射为设备内存：共享内存侧只用对齐的 64 位访问。
- 时间：`pc_time_netlink_start()` 按 `time_sync.ko` 的 netlink 协议 31 自动获取偏移（Linux）；也可 `pc_time_set_offset()` 手动设置。
- 头部追踪启动序列已对齐原厂：setPropertyData(`ro.pxr.externalfunc`="0") → 4 个 createDataChannel → START(3, 0)。STOP 的参数仍按 0 发送（未逐条核对）。
- 坐标：默认对原始位姿做原厂预测路径里的基变换 `(x,y,z)→(−y,x,z)`，使结果与原厂交给应用的位姿一致；`pc_slam_set_basis(PC_BASIS_RAW)` 可取原始值。**需真机确认。**
- `algo_result_t` 只解析了已知字段；`pose2`（+0x70）未使用。
- 名字服务的注册机制未知：用本库创建的服务端，对端能否按名字找到还需验证。
- 句柄不是线程安全的（LiteRPC 会话内部有锁，可多线程调用 send；LiteQueue 句柄每线程一个）。

## 与原厂行为的对应

| 本库 | 原厂 |
|---|---|
| 客户端端点名 `<exe 完整路径前 64 字符>-<pid>-<tid>-clt-<svc>-<n>` | 同 |
| 名字服务：连固定地址 0，发 `服务名\0`，收 u32 地址，默认 5 s | 同 |
| 同名端点已存在时复用 | 同 |
| seqno 不匹配最多重读 3 次（-EPIPE） | 同 |
| 服务端回调返回错误照样回复 | 同 |
| IMU 读取只取"写计数 − 1"及更早的槽位 | 原厂客户端未见此保护（本库更保守） |
| LiteQueue 句柄：固定 64 槽位表，每次调用校验；关闭后使用返回 −1 | 同 |
| LiteQueue 状态页：在线 / PCIe 卡住检查（−1 / −16）、用户计数、挂起时 WAKEUP | 同 |
| `lq_close`：先 munmap，驱动可用才发 CLOSE，总是返回 0；对已关闭句柄会再发一次空名字的 CLOSE | 同（有意复现的原厂行为） |
| `literpc_disconnect_server` / `destroy_server` 返回 0 | 原厂尾调用日志函数，返回值无意义 |
