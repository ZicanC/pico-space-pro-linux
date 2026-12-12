# 房间应用 psl-room-app 和交互规则

`psl-room-app`（[`app/psl-room-app.c`](../app/psl-room-app.c)）是一个 OpenXR 测试应用。它读录制目录里的房间文件，每一帧把从 OpenXR 得到的头部位姿、注视、手部关节、手柄位姿和按键记下来，再根据这些数据判定注视命中和抓取，把交互事件写成 `events` 流。它不知道录制的内容，只通过 OpenXR 看世界。

## 运行

```
psl-room-app --room <room.json> --out <运行目录> [--frames N] [--socket <帧时钟套接字>]
             [--runtime <libopenxr_monado.so>] [--frame-sleep-us N]
```

- 运行时用 `dlopen` 加载，没有链接期依赖。`--runtime`（或环境变量 `PSL_XR_RUNTIME`）直接指定运行时的库，应用自己和它协商接口；不指定就用系统的 OpenXR loader（`libopenxr_loader.so.1`）。
- 需要的扩展：`XR_MND_headless`、`XR_KHR_convert_timespec_time`。有就用的扩展：`XR_EXT_hand_tracking`、`XR_EXT_eye_gaze_interaction`、`XR_BD_controller_interaction`（PICO 4 手柄的交互配置）。
- `--frame-sleep-us`：每帧在宿主上多睡一会儿，用来说明按帧推进的结果不依赖宿主快慢。
- 输出：`obs_head.jsonl`、`obs_views.jsonl`、`obs_gaze.jsonl`、`obs_hands.jsonl`、`obs_controllers.jsonl`、`events.jsonl`、`run.json`，字段见 [recording-format.md](recording-format.md)。之后用 `psl-sim seal <运行目录> <录制目录>` 补上清单。
- 结束时在标准输出打印帧数、事件数和宿主耗时。宿主耗时只打印，不进任何流。

## 一帧里做什么

1. 按帧推进时向[帧时钟端口](backend-replay.md)发 `step`，拿到显示帧号和模拟时间；回答“录制已结束”就退出。按实时推进时，应用在进入循环前发一次 `step` 让后端开始，之后每帧的模拟时间 = 当前时间 − 后端的 epoch，超过录制时长就退出；这时帧号只是应用自己的计数。
2. `xrSyncActions`。
3. 取 VIEW 在 STAGE 里的位姿，写 `obs_head`。
4. `xrLocateViews` 取左右眼视图相对 VIEW 的位姿，写 `obs_views`；两眼的距离就是在用的瞳距。
5. 取注视空间在 STAGE 里的位姿（做命中判定用）和在 VIEW 里的位姿（写 `obs_gaze` 的 `dir`）。
6. 两只手各调一次 `xrLocateHandJointsEXT`，写 `obs_hands`。
7. 取两个手柄的握持位姿、瞄准位姿和各个动作的状态，写 `obs_controllers`。
8. 用下面的规则更新交互状态，把这一帧产生的事件写进 `events`。

会话聚焦之前的循环不发 `step`，不推进模拟时间。

现在是无头会话：没有画面，也没有 `xrBeginFrame` / `xrEndFrame`（Monado 的无头会话不支持）。带渲染、跟合成器对帧的版本以后再做。

## 交互规则

规则有两份实现，内容相同：C 的在 [`app/psl_interact.h`](../app/psl_interact.h)，应用用；Python 的在 [`psl_sim/interact.py`](../psl_sim/interact.py)，生成录制时用它在真值上算预期事件。数值都在房间系里。

### 执行器

有四个执行器，按这个顺序处理：`hand_left`、`hand_right`、`ctrl_left`、`ctrl_right`。

| 执行器 | 抓取点 | 朝向 | 握合量 |
|---|---|---|---|
| 手 | 拇指尖（关节 5）和食指尖（关节 10）的中点 | 手腕（关节 1）的朝向 | 两个指尖的距离 |
| 手柄 | 握持位姿的位置 | 握持位姿的朝向 | 握持键（squeeze）的值 |

握合状态带回差：

- 手：张开时距离小于 0.025 m 变成握合；握合时距离大于 0.045 m 变成张开。
- 手柄：张开时握持键 ≥ 0.7 变成握合；握合时 < 0.3 变成张开。
- 未追踪的执行器算张开。

### 追踪丢失和恢复

每一帧先看六个设备的状态，顺序是 `head`、`gaze`、`hand_left`、`hand_right`、`ctrl_left`、`ctrl_right`：

- `head`：VIEW 的位置和朝向都有效并且在追踪。头部追踪丢了的时候运行时仍然给一个有效但未追踪的位置，这算丢失。
- `gaze`：有有效的注视射线（头部丢失时没有）。
- 手：手腕关节的位姿有效。手柄：握持位姿有效。

状态和上一帧不同就产生 `tracking_lost` 或 `tracking_found`。第一帧只记状态，不产生事件。

### 抓取和放下

每一帧对每个执行器：

1. 如果它正拿着物体并且在追踪，物体的位姿 = 执行器位姿 × 抓起时记下的相对位姿。
2. 如果这一帧从张开变成握合，而且手里没东西：在可抓取、没被别的执行器拿着的物体里，找抓取点落在其包围盒（各方向放宽 0.03 m）内的；有多个时取中心离抓取点最近的。找到就抓起，记下物体相对执行器的位姿，产生 `grab` 事件。如果执行器是手柄，紧跟着产生一个 `haptic` 事件，应用同时让这个手柄震一下（幅度 0.5、20 ms、160 Hz）。握合的那一帧抓取点不在任何物体上，就什么也不抓；之后握着移到物体上也不会抓。
3. 如果这一帧是张开的，而手里有东西：放下，产生 `release` 事件，带物体此时的位姿。物体留在原处。追踪丢失也按这条放下。

### 注视

注视有效时，从注视起点沿注视方向做射线（最远 10 m），和每个物体的包围盒求交，取最近的命中。如果有家具的包围盒在它前面（距离更近），算被挡住，没有命中。命中的物体和上一帧不同时，先对旧物体产生 `gaze_leave`，再对新物体产生 `gaze_enter`。注视无效时算没有命中。

### 瞳距

两眼视图位置的距离取到 0.1 mm。和上一帧不同就产生 `ipd_change`，`value` 是新的距离（米）。第一帧只记数值；视图无效的帧跳过。

### 一帧内事件的顺序

先是 `tracking_lost` / `tracking_found`（按设备顺序），再是四个执行器按顺序产生的 `grab`（手柄的后面跟 `haptic`）/ `release`，然后是 `gaze_leave`、`gaze_enter`，最后是 `ipd_change`。
