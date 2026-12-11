# pico-copro 补丁（提案，构建时可选应用）

`userspace/pico-copro/` 是 `WORK/pico-copro` 的逐字节副本（`SOURCE.txt` 记来源与 sha256，`userspace/tools/copy-pico-copro.sh --check` 校验），作为 P3 基线**不改**。修正只以补丁形式放在这里，由 `userspace/build.sh --patches 1`（或环境变量 `PICO_PATCHES=1`）在暂存副本 `out/userspace/build/pico-copro-p1/` 上按文件名顺序 `patch -p1 -F0` 应用；默认 `PICO_PATCHES=0`（基线）。两种构建每次都编，两份 `test_host` 都必须通过【确认】`logs/p1-userspace-build.log`（p0、p1 各 `90 checks, 0 failures`）。

这些补丁是给主会话的提案（是否合回 `WORK/pico-copro` 由主会话决定）。

| 补丁 | 问题（依据） | 对 P3 的影响 | 默认 |
|---|---|---|---|
| `0001-literpc-reuse-unopened-endpoint.patch` | `open_eptdev` 的同名端点复用条件反了：pico-copro 在 `addr == -1`（存在但无人打开）时返回 `-EEXIST`，有地址（正被占用）时反而去复用。原厂库与内核相反：未打开 → 复用；已打开 → `Duplicate name`，`-EINVAL`【确认】`docs/p0-dep-literpc-litequeue.md` Part III #1 | 15 步场景单次运行**不触发**（客户端名含 pid/tid/计数，`drv_echo` 在第 14 步销毁）【推断：代码路径】。但同一次启动里先后跑多次场景、且前一次没走到第 14 步（超时被杀）时，遗留的 `svr-drv_echo` 让下一次第 5 步失败（基线）/ 被复用（补丁，同原厂）。P3 规定一次启动只跑一次场景（`payloads/scenario`），所以不是必需 | 0 |
| `0002-literpc-server-no-empty-reply.patch` | 服务端回调输出长度 0 时 pico-copro 照样写 16 字节，内核拒绝（write 长度 17..1016，`-EINVAL`）；原厂内核服务端的做法是"空输出不回复"【确认】同上 Part III #2、Part I §3 | 场景里唯一的服务端 `drv_echo` 总有输出（≥ 5 字节）→ **不触发**。补丁只去掉一次必然失败的 write 与日志，对端看到的结果相同（都收不到回复） | 0 |

### B8 补丁（传感器 / 时间同步；`docs/b8-userspace.md`）

0003–0006 同样只在 `PICO_PATCHES=1` 的暂存副本上应用，不改基线副本，也不改默认装进 `bin/copro-cli`、`lib/` 与冻结 P3 payload 的基线构建。B8 的 payload 需要打过补丁的命令行，所以 `build.sh` 另外总是把 p1 构建的 `copro-cli` 装成 `out/userspace/bin/copro-cli-b8`（及 `payload/b8/bin/copro-cli-b8`）。四个补丁按文件名顺序叠加，`-F0` 干净应用；p1 的 `test_host` 为 `123 checks, 0 failures`（基线 90）。

| 补丁 | 内容（逐块） | 依据 |
|---|---|---|
| `0003-sensor-q10-rate-typed-events.patch` | 分析侧提案 `pico-copro-sensor.patch` 原样收入（对副本无偏移应用）。**采样率单位**：`PC_SENSOR_HZ(hz) = hz << 10`，`copro-cli imu` 的第二个参数改为 Hz 并经它换算（原来把"厂商单位"原样下发，1000 会被当成约 0.98 Hz），默认 500 → 1000；**类型表**补全 8、9、13、14、15；**按类型解析**：原来所有类型都按 3 个 float + `+0x30` 序号解析，现在 1 / 2 / 3 走 float（1 / 2 另取 `+0x24`），6 / 10（紧凑 s16 布局，`+0x19` 陀螺、`+0x1f` 加速度、`+0x2a` 第二时间戳，手柄按原厂系数与符号换算、键盘不换算）、7（`+0x28` / `+0x2e` / `+0x34` 磁力计 / `+0x1c` 第二时间戳）各自解析，11（`pc_sensor_als_raw`）与 12（`pc_sensor_flicker_sample`，每 10 字节一个采样）用访问函数；**参数字**：`pc_sensor_config_als`（q1 = again \| atime << 16，q2 = astep）、`pc_sensor_config_flicker`（q3 = fgain \| ftime << 16）；**环读取**：用 `+0x18` / `+0x20` 两个指针判断最新一个槽是否拷完（原来永远不信最新的一个，步进式投放时最后一个事件读不出来）；最小元素长度 0x38 → 0x40；`test_host` 加环指针与各类型解析用例 | `docs/b8-sensor-spec.md` §2.4、§2.7、§2.8、§3.2 |
| `0004-sensor-spec-corrections.patch` | 0003 与规格不一致之处，按规格改（清单见下） | 同上 §2.7 B、§3.3 |
| `0005-timesync-copro-ts-and-sync-client.patch` | 库里原来没有 `/dev/copro_ts` 封装：加 `pc_ts_open` / `pc_ts_write_tick`（write 8 字节 tick，**返回 0 才算成功**）/ `pc_ts_get_offset`（ioctl 0x40016d01）/ `pc_ts_get_qtimer_ns`（0x40016d02）/ `pc_ts_clean`（0x40016d03）、`pc_time_qns(tick) = tick × 625 / 12`；netlink 31 的同步客户端 `pc_time_netlink_open` / `_recv` / `_close`（无后台线程，逐条取 32 字节推送 → `struct pc_time_sample`）；原有的 `pc_time_netlink_start` 改为复用它，并在登记后按原厂库的做法用 ioctl 01 取初始偏移（登记本身不推送当前值）。原有 netlink 代码与规格 §4.1 核对一致（绑定 `getpid()`、请求补到 0x410 字节、`UNREGISTER` 同样补齐、负载长度 32 判推送），没有需要改的行为 | `docs/b8-timesync-spec.md` §4.1、§4.2、§4.4 |
| `0006-cli-deterministic-sensor-timesync.patch` | `copro-cli imu`（同义词 `sensor`）：`--dev`、`--types`、`--q`、`--raw`、`--norm`、`--group`、`--timeout-ms`、`--ready`、`--keep`；按类型打印（不再把所有类型当 xyz）；新子命令 `copro-cli timesync`（`--count`、`--tick`、`--ticks-stdin`、`--norm` 等）；库里为此加 `pc_sensor_config_raw`、`pc_sensor_next_buf`（可取完整的 4992 字节元素）、`pc_sensor_elem_size`、`PC_SENSOR_DEV_ALS`。输出不含墙上时间，同样的事件 / 推送得到逐字节相同的文本（用法见 `docs/b8-userspace.md` §3） | B8 任务要求（跨配置比较） |

**0003 与规格的不一致（规格为准，0004 修正）**：
1. 环指针的可用性判断：0003 把 `+0x20`（基址）为 0 当作"指针不可用"并退回"不信最新一个槽"。规格 §3.3 允许替代驱动填**任意一对**满足"差 = 下一个写入槽的字节偏移"的值（例如基址 0xc0，也可以是 0），只有差有意义。0004 去掉"基址非 0"的条件；指针对不自洽（写指针 < 基址、差不是元素大小的整数倍）时才退回。
2. 键盘 IMU（类型 10）的序号：0003 取 `+0x27`。规格 §2.7 的布局 B 对类型 6 / 10 相同：`+0x27` 是计数、`+0x28` 是帧序号。0004 两种类型都取 `+0x28`，`+0x27` 放进 `ev->count`。
规格没有规定、0003 自行选择而保留的：tracker（类型 7）的温度换算沿用手柄公式（规格只给了手柄的）；类型 8 / 9 / 15 / 13 / 14 不解析（只给原始字节；CLI 按规格偏移打印 13 / 14 的几个字段）。

**`tools/copy-pico-copro.sh --check` 的语义变化**：`WORK/pico-copro`（来源）在 2026-12-11 11:00Z 之后被继续开发（8 个文件变了，另多了 `src/services.c`），旧的 `--check` 因"来源变了"而失败，与本目录无关。副本是 P3 的冻结基线（冻结 payload 里的二进制由它编出），不能跟着来源走；所以 `--check` 现在只把"副本 ≠ SOURCE.txt"当失败，来源的变化只打印 `note:` 行；要旧的严格行为用 `--check-origin`。来源里与 B8 有关的改动以 0003 的形式进来。

未做补丁的已知差异（判断为不影响 P3 场景，记录备查）：
- Part III #2 客户端发空请求（`in_len == 0`）：原厂库行为未核对，保持原样（内核 `-EINVAL` → pico-copro 折成 `-EIO`）。场景没有空请求。
- Part III #4 write 错误一律折成 `-EIO`：场景第 15 步 stall 期间不发 LiteRPC 调用（`driver-plan.md` §7.2），不触发。
- Part III #7 `lq_open` 用 `pthread_once` 缓存第一次失败的 `/dev/lq` 打开：`driver-native` 在第一次 `lq_*` 前等 `/dev/lq` 出现且状态页 +4 == 1（`p0-feasibility.md` §8 (d)），copro-cli payload 先 `psl-waitfor`。
- Part III #3 488 字节告警：只在 `PICO_COPRO_DEBUG=1` 时打印，无功能影响。
