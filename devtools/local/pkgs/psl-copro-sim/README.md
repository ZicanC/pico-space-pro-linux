# psl-copro-sim（本地，不发布）

> 来自逆向分析得来的代码（`work/monado-pico/sim`、`work/pico-copro/difftest`），只在本地使用，绝不发布或上传。

用户态的 PICO 协处理器模拟器，给没有硬件的 PSL 模拟器用：

| 文件 | 作用 |
|---|---|
| `/usr/bin/copro-sim` | 模拟 `copro_literpc` / `copro_litequeue` 驱动和 Vivian 侧服务（名字服务、`brpc_tracking_svr`、LiteQueue 队列、驱动状态页），带位姿生成器 |
| `/usr/lib/psl-copro-sim/shim.so` | LD_PRELOAD 垫片：把 `/dev/literpc_ctrlN`、`/dev/literpcN`、`/dev/lq` 的 open/ioctl/mmap/close 转给 copro-sim，记录 literpc sysfs 的访问 |
| `/usr/bin/psl-copro-env` | 设好 `LD_PRELOAD`、`COPRO_SIM_DIR`、`PICO_COPRO_SYSFS` 后 exec 程序：`psl-copro-env copro-cli lookup brpc_tracking_svr`（copro-cli 在 pico-copro 包里）；程序找不到时说明原因并以 127 退出 |
| `psl-copro-sim.service` | 以 `psl` 运行 `copro-sim /run/copro-sim -`，`COPRO_SIM_POSE_HZ=500`；模拟器里由 psl-emu-copro 启用（它的 drop-in 加了 ExecCondition：只在 copro-sim 后端运行） |

## copro-sim 命令行

```
copro-sim <模拟器目录> <记录>
```

- `<模拟器目录>`：`ctl.sock`、`data.sock`（给垫片的 SOCK_SEQPACKET 套接字）、`sysfs/`（假的 `/sys/class/literpc`）、
  `shm/`（队列和状态页的 mmap 后备文件）；套接字建好后写 `ready` 文件（不会删除；服务的 RuntimeDirectory 在停止时整个删掉）。
- `<记录>`：每一个设备层操作一行（OPEN/CLOSE、IOCTL、TX/RX 消息、MMAP、名字服务查询、`TRK cmd=…`、
  `TRK create-data-channel …`、`TRK tracking started/stopped`、`SIM first-pose`、`SIM stop`）。
  - 本包的补丁：`-` = 写到 stdout（服务用它把记录交给 journald）；写文件时有大小上限
    `COPRO_SIM_TRANSCRIPT_MAX`（字节，默认 4 MiB，0 = 不限），超过就改名为 `<记录>.1` 重新开始。
  - 位姿本身不写记录（只有第一帧写一行 `SIM first-pose`），所以 500 Hz 下记录不随时间增长；增长只来自客户端的操作
    （每次连接几十到一两百行）。客户端把状态页设成“挂起”时每次读队列都会发 WAKEUP，那时才会每毫秒一行——上限和 journald 兜底。
- 环境：`COPRO_SIM_POSE_HZ`（收到 START 后写位姿的频率，0 = 关）、`COPRO_SIM_POSE_OFFSET_NS`（Vivian 时钟 = CLOCK_MONOTONIC − 偏移，默认 7 s）。
- 环境 `COPRO_SIM_REPLAY=<replay.bin 的路径>`（本包用 `-DCOPRO_SIM_REPLAY` 编译，头文件取自 `work/simulator/backend`）：
  启动时加载一段录制（`psl-sim record` / `psl-sim pack` 生成），之后不再生成固定轨迹，头部、手柄、手、注视四个队列和
  `/dev/copro_sensor` 的 IMU 环形缓冲放的是录制里的数据；按帧推进的录制由 AP 侧（Monado 的帧时钟）发 `step` 推进。
  一个进程只放它启动时加载的那一段，放完再 `step` 只回答“结束”：换录制、重放都要重启。读不了录制时不启动
  （`cannot load replay pack`，退出码 1）。不设这个变量时和以前一样。格式和规则见 `work/simulator/docs/backend-replay.md`；
  虚拟设备里由 `psl-simulator` 包的 `psl-sim-replay` 经 drop-in 的环境文件设置它（`psl simtest`）。
- SIGTERM / SIGINT：写 `SIM stop (poses written N)` 后退出。

## 控制接口 simctl

copro-sim 的名字服务里有一个 `sim_ctl_svr`（地址 0x410）：LiteRPC 客户端（例如用 pico-copro 的
`literpc_connect_server("sim_ctl_svr", …)` 写的测试程序）发一条文本命令，收到文本回复：

| 命令 | 作用 | 回复 |
|---|---|---|
| `produce <队列> <n>` | 往队列写 n 个测试图案元素 | `ok n` / `no-queue` |
| `pose <队列> <n>` | 立即写 n 个位姿（间隔 2 ms，最后一个是当前时刻） | `ok n` / `fail` |
| `call <服务> <文本>` | 以 0x411 的身份调用客户端建的服务端 `svr-<服务>`，等 3 s 回复 | `reply:<文本>` / `no-server` |
| `state <i> <值>` | 写驱动状态页第 i 个 u32（0 挂起、1 在线、2 PCIe 卡住、3 用户数） | `ok` |
| `echo <文本>` | 回显 | `<文本>` |

copro-cli 没有发 simctl 命令的子命令。
