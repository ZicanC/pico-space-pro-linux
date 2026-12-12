# 录制目录（psl-recording，版本 1）

这里把[共同约定](../../docs/simulator/conventions.md)里“录制文件”一节细化成具体的文件和字段。读写代码在 [`psl_sim/recording.py`](../psl_sim/recording.py)。

一个目录有两种用途，格式相同，清单里的 `kind` 不同：

- `recording`：一段录制。里面是由轨迹生成的输入流，加上预期事件。
- `run`：一次回放的结果。里面是房间应用写的输出流，清单记下它回放的是哪段录制。

## 目录里的文件

| 文件 | 内容 |
|---|---|
| `manifest.json` | 清单 |
| `room.json` | 房间文件的副本，见 [room-format.md](room-format.md) |
| `<流名>.jsonl` | 一条流。JSON Lines，每行一条记录，按模拟时间升序 |
| `replay.bin` | 只在录制里有：输入流的定长二进制，给协处理器后端读，见 [backend-replay.md](backend-replay.md)。它由输入流生成，不算一条流 |
| `run.json`、`log/` | 只在运行里有：房间应用写的原始信息和各进程的日志，不参与比较 |

## 清单

```json
{
 "format": "psl-recording", "version": 1, "kind": "recording", "name": "walk-look-grab",
 "room": {"file": "room.json", "sha256": "..."},
 "advance": "frame", "frame_interval_ns": 13888889, "frames": 1023, "duration_ns": 14194444558,
 "streams": {"head": {"file": "head.jsonl", "role": "input", "count": 1023, "sha256": "..."}, "...": {}},
 "inputs_sha256": "...",
 "scenario": {}
}
```

| 字段 | 内容 |
|---|---|
| `advance` | 推进方式：`frame`（按帧推进）或 `realtime`（按实时推进） |
| `frame_interval_ns` | 帧间隔。72 Hz 是 13888889，90 Hz 是 11111111 |
| `frames` | 帧数。第 F 帧（从 1 起）的模拟时间是 (F − 1) × 帧间隔 |
| `duration_ns` | 最后一帧的模拟时间 |
| `streams` | 每条流的文件名、角色、条数、文件字节的 SHA-256 |
| `inputs_sha256` | 只在录制里有：所有输入流的总摘要。算法是按 head、imu、gaze、hands、controllers、scenario 的顺序，把存在的流的 `"<流名>:<sha256>\n"` 连起来再做 SHA-256 |
| `scenario` | 只在录制里有：生成它的轨迹脚本原文 |
| `replayed` | 只在运行里有：`{"inputs_sha256": ..., "name": ...}`，它回放的录制 |
| `backend` | 只在运行里有：协处理器后端的名字，例如 `copro-sim` |

流的角色有三种：

| 角色 | 含义 | 流 |
|---|---|---|
| `input` | 由轨迹生成，回放时喂给后端 | `head`、`imu`、`gaze`、`hands`、`controllers`、`scenario` |
| `expect` | 也由轨迹生成，是回放应当得到的结果 | `expect_events` |
| `output` | 回放时写的 | 房间应用写的 `events`、`obs_head`、`obs_views`、`obs_gaze`、`obs_hands`、`obs_controllers`；驱动写的 `drv_imu`、`drv_events`（以后还有 `camera`） |

`expect` 这个角色是本模块加的，约定文档里没有。

## 记录的共同规则

- 每条记录是一个 JSON 对象，`t` 是模拟时间，整数纳秒，不能倒退。
- 位置、速度的单位是米和米每秒，角度是弧度，四元数是 `[x, y, z, w]`。
- 数字按 Python 的最短可还原写法输出（双精度不丢位）。房间应用写的观察值来自单精度，用 9 位有效数字，同样不丢位。
- 流的摘要是文件字节的摘要，所以“逐条相同”就是文件相同。

## 输入流

脚本生成的录制里，`head`、`gaze`、`hands`、`controllers` 每帧一条，时间正好是帧的模拟时间；`imu` 是 1 kHz。格式本身不要求这样，只要求时间升序。

### head

```json
{"t": 0, "p": [0.0, 1.62, 0.6], "q": [0.0, 0.0, 0.0, 1.0], "v": [0.0, 0.0, 0.0], "w": [0.0, 0.0, 0.0], "a": [0.0, 0.0, 0.0], "dw": [0.0, 0.0, 0.0]}
```

头显系在房间系里的位姿 `p`、`q`，线速度 `v`，角速度 `w`，都在房间系里表示。`a`（线加速度）和 `dw`（角加速度）是本模块加的可选字段，同样在房间系里；Vivian 的队列元素里有这两项，所以一并记下。

头部追踪丢失的那些帧多一个 `"tracked": false`（本模块加的可选字段，不写就是在追踪）。位姿仍然是真值：丢的是追踪，不是头。

### imu

```json
{"t": 0, "acc": [0.0, 9.80665, 0.0], "gyro": [0.0, 0.0, 0.0]}
```

头显系里的比力 `acc`（m/s²，静止时 +Y 方向读到 9.80665）和角速度 `gyro`（rad/s）。IMU 放在头显原点。

### gaze

```json
{"t": 0, "dir": [0.0, 0.0, -1.0], "valid": true}
```

头显系里的注视方向，单位向量，从两眼中点出发。

### hands

```json
{"t": 0, "left": {"tracked": true, "wrist": {"p": [...], "q": [...]}, "joints": [[px, py, pz, qx, qy, qz, qw], "... 共 26 个"], "pinch": 0.0}, "right": {"tracked": false}}
```

房间系里的手腕位姿和 26 个关节。关节顺序是 OpenXR 的 `XR_HAND_JOINT_*`（0 手掌、1 手腕、2–5 拇指、6–10 食指、11–15 中指、16–20 无名指、21–25 小指）。`pinch` 是捏合程度，0 张开，1 拇指尖和食指尖碰在一起。没在追踪时只有 `tracked: false`。

### controllers

```json
{"t": 0, "left": {"tracked": true, "p": [...], "q": [...], "v": [...], "w": [...], "buttons": ["primary", "primary_touch"], "trigger": 0.0, "squeeze": 0.0, "stick": [0.0, 0.0]}, "right": {...}}
```

房间系里的握持位姿（grip）和速度。`buttons` 是按下或触摸着的按键名字，名字和位号：

| 位 | 名字 | 位 | 名字 |
|---|---|---|---|
| 0 | `primary`（左 X / 右 A） | 5 | `primary_touch` |
| 1 | `secondary`（左 Y / 右 B） | 6 | `secondary_touch` |
| 2 | `menu` | 7 | `trigger_touch` |
| 3 | `system` | 8 | `thumbstick_touch` |
| 4 | `thumbstick` | | |

按下的键同时算触摸着；扳机只要大于 0 就算 `trigger_touch`。`trigger`、`squeeze` 在 0 到 1 之间，`stick` 每个分量在 −1 到 1 之间，+y 是推离自己的方向。没在追踪时没有位姿字段，按键和模拟量仍然有。

手柄断开连接时多一个 `"connected": false`（可选字段，不写就是连着）。这时它什么都不报：`tracked` 为 false，没有按键，模拟量全 0。

### scenario

```json
{"t": 700000000, "type": "thermal", "value": 41.5}
```

脚本里安排的环境事件，作为输入喂给后端。约定文档把这类事件只列在 `events` 里，没有区分“安排的输入”和“观察到的输出”，这条流是本模块加的。

| `type` | `value` | 后端收到后做什么 |
|---|---|---|
| `thermal` | 温度，摄氏度 | 之后写出的 IMU 事件里的温度字段是这个值（默认 30） |
| `throttle` | 整数 N ≥ 1 | 追踪队列（头部、手柄、手势、注视）每 N 帧才更新一次，1 表示每帧更新。IMU 不受影响 |
| `ipd` | 瞳距，毫米 | 之后向驱动报告这个硬件瞳距。驱动把它夹在 50 到 80 mm 之间 |
| `sleep`、`wake` | 无 | 只是标记，记进后端日志。睡着期间“什么都不追踪”体现在别的流里：头部 `tracked: false`、手和手柄 `tracked: false`、注视 `valid: false` |

一个事件在“模拟时间不早于事件时间的第一帧”生效，对这一帧写出的所有东西都算数（包括这一帧补写的、时间略早于事件的 IMU 样本）。

**这些事件模拟的是应用和驱动能观察到的现象，不是原厂的通知格式**：Vivian 怎样上报过热、降频和休眠没有逆向过。

## 预期事件和输出流

### expect_events、events

```json
{"t": 3861111142, "frame": 279, "type": "grab", "object": "cup", "by": "hand_right"}
{"t": 6180555605, "frame": 446, "type": "release", "object": "cup", "by": "hand_right", "p": [0.62, 0.77, -1.32], "q": [0.0, 0.0, 0.0, 1.0]}
{"t": 2680555577, "frame": 194, "type": "gaze_enter", "object": "cup"}
```

`frame` 是显示帧号（从 1 起）。`by` 是 `hand_left`、`hand_right`、`ctrl_left`、`ctrl_right` 之一。判定规则见 [room-app.md](room-app.md)。

| `type` | 其它字段 | 含义 |
|---|---|---|
| `gaze_enter`、`gaze_leave` | `object` | 注视射线开始 / 不再命中一个物体 |
| `grab` | `object`、`by` | 抓起 |
| `release` | `object`、`by`、`p`、`q` | 放下，带物体此时的位姿 |
| `haptic` | `by` | 应用让这个手柄震了一下（手柄抓起物体时） |
| `tracking_lost`、`tracking_found` | `object` | 一个设备的追踪丢了 / 回来了。`object` 是 `head`、`gaze`、`hand_left`、`hand_right`、`ctrl_left`、`ctrl_right` 之一 |
| `ipd_change` | `value` | 两眼视图的间距变了，`value` 是新的间距（米，取到 0.1 mm） |

`expect_events` 是把同一套规则用在真值输入流上算出来的；`events` 是房间应用从 OpenXR 拿到的数据上算出来的。

### obs_head

```json
{"t": 0, "frame": 1, "valid": true, "p": [...], "q": [...]}
```

应用看到的 VIEW 空间在 STAGE 空间里的位姿。`valid` 要求位置和朝向都“有效且在追踪”：头部追踪丢失时运行时仍然给一个有效但未追踪的位置，这里算 `valid: false`，位姿写成单位位姿。

### obs_views

```json
{"t": 0, "frame": 1, "valid": true, "ipd": 0.0630000010, "left": {"p": [...], "q": [...], "fov": [l, r, u, d]}, "right": {...}}
```

`xrLocateViews` 给出的左右眼视图相对 VIEW 空间的位姿和视场角，`ipd` 是两眼位置的距离（米）。

### obs_gaze

```json
{"t": 0, "frame": 1, "valid": true, "dir": [...], "origin": [...]}
```

`dir` 是头显系里的注视方向（注视空间相对 VIEW 空间的朝向乘上 −Z），可以直接和 `gaze` 流比。`origin` 是注视射线在房间系里的起点。

### obs_hands

```json
{"t": 0, "frame": 1, "left": {"tracked": true, "joints": [[...], "... 共 26 个"]}, "right": {"tracked": false}}
```

`xrLocateHandJointsEXT` 在 STAGE 空间里给出的 26 个关节。

### obs_controllers

```json
{"t": 0, "frame": 1, "left": {"tracked": true, "p": [...], "q": [...], "aim_p": [...], "aim_q": [...], "buttons": [...], "trigger": 0.0, "squeeze": 0.0, "stick": [0.0, 0.0]}, "right": {...}}
```

握持位姿、瞄准位姿（aim）和动作状态。`system` 键留给运行时，应用不绑定，所以不会出现在 `buttons` 里；`menu` 只有左手有。

### drv_imu

```json
{"t": 0, "frame": 1, "kind": "acc", "v": [0, 9.80665035, 0], "temp": 30, "index": 0}
```

`pico_swan` 驱动从 `copro_sensor` 环形缓冲读到的加速度计（`acc`）和陀螺仪（`gyro`）事件，一条一行，按读到的顺序。`t` 是事件时间戳换回的模拟时间，`frame` 是读到它的那一帧，`temp` 是事件里的温度，`index` 是事件自带的序号。只在驱动设了 `PICO_SWAN_SIM_LOG_DIR` 并打开 IMU（`PICO_SWAN_IMU=1`）时有内容。

### drv_events

```json
{"t": 5000000040, "frame": 361, "type": "confidence_low", "error_type": 0}
```

驱动里发生的事：`controller_found` / `controller_lost`（`hand`）、`confidence_low` / `confidence_recovered`、`tracking_state`、`tracking_restart`、`ipd`（`value_mm`、`source`）、`haptic`（`hand`、`amplitude`、`duration`、`frequency`）。运行时关掉震动电机的那次调用（幅度 0）不记：它什么时候发生取决于墙上时钟。

## 校验

`psl-sim validate <目录>` 检查：清单字段齐全、房间文件摘要相符且能通过房间校验、录制的五条输入流都在、`inputs_sha256` 相符、每条流的摘要和条数相符、时间是非负整数且不倒退、输入流没有超过 `duration_ns` 的记录，以及每种记录的字段（向量长度、单位四元数、单位注视方向、取值范围、按键名字、`scenario` 事件的类型和取值）。

## 比较

- `psl-sim compare <运行 A> <运行 B>`：按帧推进的判定。两次运行必须回放了同一份输入（`replayed.inputs_sha256` 相同）、用同一个房间、同一种推进方式，并且每条输出流的摘要相同。不同时报出第一条不同的记录和不同的字段。
- `psl-sim check <录制> <运行>`：观察值对“这段录制应当让人看到什么”，按容差。应当看到什么由 [`psl_sim/expect.py`](../psl_sim/expect.py) 从输入流算出来：它照后端的规则处理 `scenario` 事件（比如降频时每帧该看到哪一帧的数据），再加上驱动的耦合规则（头部追踪丢了，注视和手也就没有了；手柄不受影响）。检查的内容：
  - 头部位置和姿态、注视方向、手部关节位置、手柄位置和姿态、模拟量在容差内；
  - 追踪标志、注视是否有效、按键逐帧相同；
  - 有 `ipd` 事件之后，`obs_views` 的间距等于夹过的瞳距；
  - `drv_imu` 的事件个数、顺序、序号和录制一致，数值和温度在容差内；
  - 事件的帧号、类型、对象、执行者和先后顺序与 `expect_events` 相同，放下位置在容差内，`ipd_change` 的值相同。

  默认容差是位置 1e-4 m、角度 1e-4 rad、模拟量 1e-5。角度用相对旋转的 atan2 计算：用点积的反余弦会把单精度舍入（1e-7）放大成 4e-4 rad。
- `psl-sim check-realtime <录制> <运行>`：按实时推进的判定。模拟时间跟着时钟走，两次回放不会逐条相同，所以不比较两次运行，而是拿每个观察样本和轨迹在该样本模拟时间上的真值比（真值由清单里的轨迹脚本直接算，不插值）。默认容差：

  | 量 | 容差 | 为什么是这个数 |
  |---|---|---|
  | 头部位置 / 姿态 | 0.03 m / 0.06 rad | 驱动有预测，平时误差不到 0.1 mm；容差留给一次约 50 ms 的宿主停顿 |
  | 手柄位置 / 姿态 | 0.03 m / 0.06 rad | 同上 |
  | 手部关节 | 0.10 m | 驱动不预测手，返回最新样本，滞后最多一个采样间隔加停顿；手以 2 m/s 移动时就是几厘米 |
  | 注视方向 | 0.15 rad | 同样不预测 |

  宿主卡住的帧不参加数值比较：如果一帧之后隔了 100 ms 以上才有下一帧，这一帧里各个位姿是在相差很远的时刻读的，说明不了回放本身。这样的帧会被计数并写进报告，超过总帧数的 2% 就判失败。（实测碰到过一次：机器负载 17 以上时整个容器停了 1.7 s，那一帧的手柄位姿比它的时间戳晚了 1.7 s。）

  事件要求类型、对象、执行者和先后顺序与 `expect_events` 相同，不比帧号和时间。运行开头数据还没到齐时出现的 `tracking_found` 不算。带 `scenario` 事件的录制还不能用这个检查。
