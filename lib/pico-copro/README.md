# pico-copro（原标“本地，不发布”，已过时，见 SECURITY.md）

LiteRPC / LiteQueue 兼容库：让 AP（高通）侧的 Linux 程序不依赖原厂 Android 库，直接和 Vivian 协处理器通信。
目标是 ROADMAP 阶段 A4：在原厂内核模块上读出 IMU 和头部位姿。

> **未经真机验证。** 所有协议细节来自 SpaceOS 6.3.1 b19307 的静态分析（见 `../re/*-notes.md`）。
> 仅供本地使用，按项目约定暂不提交、不发布。

## 内容

| 文件 | 作用 |
|---|---|
| `include/literpc.h` | LiteRPC API，与原厂 `literpc.so` 同名同签名（可直接替换） |
| `include/litequeue.h` | LiteQueue API，与原厂 `lite_queue.so` 同名同签名，另加 `lq_read_latest` 等扩展 |
| `include/pico_copro.h` | RPC 公共头、追踪服务客户端、SLAM 位姿解析、手柄 / 手势 / tracker / 眼动 / 键盘服务接口、IMU 环形缓冲区、时间偏移 |
| `src/literpc.c` | `/dev/literpc_ctrlN` + `/dev/literpcN`：建端点、名字服务查询、同步/异步调用、服务端线程 |
| `src/litequeue.c` | `/dev/lq`：OPEN/CLOSE ioctl、mmap、单生产者多消费者环形读写 |
| `src/tracking.c` | `brpc_tracking_svr`：START/STOP/createDataChannel/setProperty 等命令；SlamDataQueue 解析 |
| `src/sensor.c` | `/dev/copro_sensor` 等：传感器配置 ioctl（采样率为 Hz×1024）、mmap 环形缓冲区读取（带丢帧计数）、按类型解析事件 |
| `src/services.c` | 手柄、手势、tracker、眼动、键盘五个服务的命令封装和数据队列解析（见下面“其它追踪服务”） |
| `tools/copro-cli.c` | 命令行工具 |
| `src/timesync.c` | `time_sync.ko` netlink 31 客户端（偏移自动更新） |
| `tests/test_host.c` | 不依赖设备的单元测试（232 项） |
| `difftest/` | 与原厂库的差分测试（见其 README） |

## 编译

```bash
make            # libpicocopro.a + copro-cli
make check      # 主机单元测试
make libpicocopro.so
```

C11 + pthread，无其他依赖。验证情况（2026-12-11）：

| 平台 | 编译器 | 严格警告 | 单元测试 | 内存检查 |
|---|---|---|---|---|
| Linux aarch64（Docker，Debian bookworm） | gcc 12.2 | 零警告（-Werror） | 232/232 | ASan + UBSan 通过，无泄漏 |
| macOS arm64 | Apple clang 17 | 零警告（含 -Wconversion） | 232/232 | 未跑 |
| Linux aarch64（Builder VM 的 SDK 根，2026-12-14） | gcc 16 | 零警告（-Werror） | 232/232 | ASan + UBSan 通过 |

另外在 copro-sim（`../../monado/pico-swan/sim`，构建副本里是 `work/monado-pico/sim`，经 LD_PRELOAD 垫片）上用 `copro-cli controller|hand|tracker|eye|keyboard 2` 把五个服务各启动一遍并读出模拟数据，
脚本是 `../../monado/pico-swan/docker/run-copro-sim.sh`，日志在 `../../monado/pico-swan/logs/pico-copro-sim.log`。clang 在这一轮没有重跑。

复现（不用 Docker，2026-12-14 起）：`tools/workspace.py psl monado test --copro`（在 Builder VM 的 SDK 根里跑 `monado/pico-swan/docker/run-copro-sim.sh`：
`make check` 普通和 ASan/UBSan 各一遍，再用 copro-cli 读五个服务，见 [monado/pico-swan/README.md](../../monado/pico-swan/README.md)）。
原来的 Docker 做法：`docker run --rm --platform linux/arm64 -v "$PWD":/src:ro debian:bookworm`，容器内装 `gcc clang libclang-rt-14-dev make`，复制源码后 `make check`。

## 传感器（2026-12-11 按 `../../research/reverse-engineering/sensor-notes.md` 第 10 节修正）

- 采样率的单位是 Hz×1024：用 `PC_SENSOR_HZ(hz)`。`copro-cli imu [n] [hz]` 按 Hz 传，默认 1000。
- `pc_sensor_parse` 按类型解析：1–3 是 float xyz；6（手柄）、7（tracker）、10（键盘）是紧凑的 s16，手柄和 tracker 按原厂 reader 的系数换成 rad/s、m/s²；11（ALS）用 `pc_sensor_als_raw()`，12（flicker）用 `pc_sensor_flicker_sample()`。
- ALS / flicker 的模拟参数：`pc_sensor_config_als()`、`pc_sensor_config_flicker()`。
- 读环时用环头 +0x18 的写指针判断最新一条是否已经拷完，不用再等下一条；指针不可用时退回原来的保守做法。
- 和补丁原文的一处不同：类型 6 和 10 的 `index` 都取 +0x28 的帧序号（笔记 5.3 节：两种类型布局相同），+0x27 的计数另放在 `counter`，+0x29 的标志放在 `flags`。补丁原文对键盘取的是 +0x27。
- 没做的：`/dev/copro_als`（4992 字节事件）、不经原厂内核驱动直接向 `sensor_vivian_svr` 发 OPEN / CONFIG / CLOSE。

## 其它追踪服务（手柄 / 手势 / tracker / 眼动 / 键盘）

依据 `../../research/reverse-engineering/services-notes.md`，全部是静态分析结论，**只在 copro-sim 上跑过**。头文件里每个偏移和命令都标了 `[seen]`（在原厂二进制里直接看到）或 `[inferred]`（推测）。

| 服务 | LiteRPC 服务名 | algo id | 命令（都已封装） | 数据队列 → 解析函数 |
|---|---|---|---|---|
| 手柄 | `brpc_tracking_svr` | 0x00200003 | 0x7001/0x7002 AI 模块开关、0x7003 连接、0x7004 断开、0x7005/0x7006 静止状态、0x7007 标定 / 算法信息 | `ConDataQueue` → `pc_controller_parse` |
| 手势 | `brpc_tracking_svr` | 0x00200004 | 0x9002/0x9003 DOFAE 开始 / 停止 | `HandDataQueue` → `pc_hand_parse` |
| tracker | `brpc_tracking_svr` | 0x00200006 | 0xa000 标定状态、0xa003 模式、0xa004 标定数据、0xa005/0xa006 连接 / 断开 | `TrackerDataQueue` → `pc_tracker_parse`；`TrackerBonesQueue` → `pc_bones_parse` |
| 眼动 | `brpc_eye_tracking_svr` | 0x00200007 | START / STOP（带 mode、timeout / bySleep）、0x24 key 3 取镜片信息、0xc001 评估参数 | `EyeDataQueue` → `pc_eye_parse`；`EppDataQueue` → `pc_epp_parse` |
| 键盘 | `brpc_tracking_svr` | 0x0020000a | 0xd001 标定数据 | `KeyboardDataQueue` → `pc_keyboard_parse`（和手柄同构） |

用法：`pc_service_open(&t, 服务名, algo id, 超时)` → `pc_ctrl_start()` / `pc_hand_start()` / `pc_tracker_start()` / `pc_eye_start()` / `pc_keyboard_start()`（createDataChannel + START）→ `pc_queue_reader_open(&r, 队列名, 最小元素大小)` → `pc_queue_reader_latest()` / `_next()` → 解析函数。`pc_service_call()` 可以发任意命令。

确认的部分（命令号、长度、负载偏移、元素头 0x20 字节、已列出的字段偏移）见头文件。**仍是推测的格式**：

- 手柄 / 键盘：元素里两个 `algo_result_t` 内部（pose2、速度等）是否和头部追踪的一样；键盘两个结果各是什么；`spi_event_connect_t`（0x2c）、`ControllerCalibState`（0x2a4）、`controller_alg_info_t`（0xcc）三个结构只知道大小，库只负责原样传输。
- 手势：关节数组（+0x38 起 26 个、步长 0x28）、根位姿（+0x10）、pointer 位姿（+0x45c）来自原厂客户端库的换轴函数，名字、关节顺序、每个关节后面 12 字节的含义、`hand_scale`（+0x478）是推测；位姿相对头显也是推测；`type` 哪个值是左手未知。
- tracker：`algo_result_tracker` 的大小（0x188）、序列号字段长度、+0x158/+0x159 的含义；骨骼条目只取时间戳。
- 眼动：`wcs` / `tcs` 坐标系和单位；左右眼各自的数据没有解；镜片信息 94 字节的格式；EPP 两只眼的左右顺序。
- 所有服务：除头部外，START 的两个参数（眼动是 mode / timeout，其余按 0 发）；各队列元素的实际大小（读取端只要求不小于“0x20 + 已知结构”）；回复 +0x0c 是结果码。
- Vivian → AP 的回调（0x2601、0x2200–0x2203、0x2401–0x2404、0x2501）：原厂怎么把回调挂到连接上还不知道，所以只提供了两个负载解析函数（`pc_hand_parse_cal_status`、`pc_tracker_parse_calib_result`），没有接收路径。
- 手柄的按键 / 摇杆不在这些服务里（原厂从自己的手柄服务读），库里没有对应接口。

超过约 488 字节的请求（手柄标定 0x2bc、较大的标定数据）超出 AP 侧 rpmsg 缓冲区，真机上能否发出去待确认。

## 真机测试顺序（建议）

前提：原厂内核模块已加载、Vivian 已由原厂系统启动；需要 root（设备节点权限）。
可以先在原厂 Android 里用 NDK 编一个静态的 `copro-cli` 跑，再到 Arch 下跑。

1. `copro-cli domains` — 只读：确认 `rpmsg_chrdev:A55` 对应的 `literpc_ctrlN` 存在
2. `copro-cli lookup brpc_tracking_svr` — 只读：名字服务查询，验证 LiteRPC 收发、seqno、地址
3. `copro-cli lq-info SlamDataQueue` — 只读：验证 `/dev/lq` OPEN + mmap（队列需要已存在）
4. `copro-cli imu 50` — **会下发传感器配置**：验证 IMU 环形缓冲区和事件格式
5. `copro-cli pose 50 --no-start` — 只读：原厂追踪服务在跑时，直接读位姿，核对四元数顺序和坐标系
6. `copro-cli pose 50` — **会发 createDataChannel + START + STOP**：验证启动命令
7. `copro-cli controller 5 --no-start`（以及 `hand`、`eye`、`tracker`、`keyboard`）— 只读：原厂系统在跑对应功能时读队列，先看打印的元素大小；去掉 `--no-start` 才会发 createDataChannel + START + STOP

建议用 `PICO_COPRO_DEBUG=1` 打开日志。每一步先在原厂 Android 下对照 logcat 里的原厂日志。

## 已知限制 / 待真机确认

- 消息负载实际上限约 488 字节（AP 侧 rpmsg 缓冲区 512 字节），超过会告警；原厂 API 上限 1000。
- `lq_open` 打开后从最新元素开始读；读得太慢会读到被覆盖的数据（协议本身没有反压）。
- COPRO 队列映射为设备内存：共享内存侧只用对齐的 64 位访问。
- 时间：`pc_time_netlink_start()` 按 `time_sync.ko` 的 netlink 协议 31 自动获取偏移（Linux）；也可 `pc_time_set_offset()` 手动设置。
- 头部追踪启动序列已对齐原厂：setPropertyData(`ro.pxr.externalfunc`="0") → 4 个 createDataChannel → START(3, 0)。STOP 的参数仍按 0 发送（未逐条核对）。
- 坐标：默认对原始位姿做原厂预测路径里的基变换 `(x,y,z)→(−y,x,z)`，使结果与原厂交给应用的位姿一致；`pc_slam_set_basis(PC_BASIS_RAW)` 可取原始值。**需真机确认。**
- `algo_result_t` 只解析了已知字段；`pose2`（+0x70）未使用。
- `pc_slam_reader_open` 现在接受不小于 0x190 的元素大小（Vivian 侧的队列库把槽位向上取整到 64 字节，真机上 `SlamDataQueue` 可能报 0x1c0）；之前要求正好 0x190。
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
| IMU 读取用写指针判断最新一条是否拷完，指针不可用时只取"写计数 − 1"及更早的槽位 | 原厂 reader 用两个指针当游标，不看写计数 |
| LiteQueue 句柄：固定 64 槽位表，每次调用校验；关闭后使用返回 −1 | 同 |
| LiteQueue 状态页：在线 / PCIe 卡住检查（−1 / −16）、用户计数、挂起时 WAKEUP | 同 |
| `lq_close`：先 munmap，驱动可用才发 CLOSE，总是返回 0；对已关闭句柄会再发一次空名字的 CLOSE | 同（有意复现的原厂行为） |
| `literpc_disconnect_server` / `destroy_server` 返回 0 | 原厂尾调用日志函数，返回值无意义 |
