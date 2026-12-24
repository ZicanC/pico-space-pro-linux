# 模拟器的前端控制接口（M5.12）

这份文档写给前端（macOS 应用、测试脚本）看。它说明前端怎样启动模拟器、读状态、发命令、停下来。

启动器仍然是 [`simulator/interactive/launch.py`](../../simulator/interactive/launch.py)。它是唯一管理 QEMU 的程序，也是唯一调用 Vivian 模型 hook 的程序。前端只是客户端。

现在的前端是 macOS 应用 PSLSim 和它的命令行工具 `pslsim`，见 [`simulator/macos-app`](../../simulator/macos-app/README.md)。

> **状态（2026-12-15）：** 这份约定和启动器、替身都已实现，`pslsim selftest --real` 对真 QEMU 跑通了（见下面“真 QEMU 端到端检查”）。界面在 2026-12-17 实际点过一遍，几项键鼠释放没实测，M5.12 完成。当时有两个已知问题：QEMU 窗口模式下就绪约 15 秒后明显变慢；快速模式加 QEMU 窗口时客体桌面是 640×480（2026-12-22 修了）。见 [PSLSim](../../simulator/macos-app/README.md)。

## 启动

```bash
tools/workspace.py psl simulator start --gui [--mode fast|full|debug] [--link bypass|dpu|mr] [--display cocoa|none] [--size 1280x720] [--shell|--classic] [--setup] …
```

- 其余选项和普通的 `start` 一样，见 [交互式模拟器](../../simulator/interactive/README.md)。
- `--shell` 用[空间外壳](../../desktop/docs/05-shell.md)启动桌面，`--classic` 用旧规则。都不写时是外壳。PSLSim 总是写明其中一个。
- `--setup` 让外壳先走[首次设置](../../desktop/docs/05-shell.md)。不写就直接是桌面。不能和 `--classic` 一起用。
- `--mode debug` 是[调试模式](../../simulator/interactive/README.md#调试模式)：只有 Arch 和桌面。和另外两种的差别集中写在下面的[调试模式](#调试模式)一节。
- `workspace.py`、`psl`、`launch.py` 一路用 execv 接力，前端拿到的进程号就是启动器自己。
- 标准输入要接一根管道，并且一直开着。**标准输入关闭（EOF）就停止。** 前端崩溃时管道会关闭，QEMU 不会留下来。
- 没有前端、想在终端里试的时候，用 `tail -f /dev/null | tools/workspace.py psl simulator start --gui …`，或者直接在终端里运行（按 Ctrl+D 就停止）。
- `--gui` 下终端里的 `a` / `l` / `r` / `s` 回车照样能切预览。
- 快速模式的画面在 `--display cocoa`（QEMU 窗口）和 `none` 时都是 `--size` 那么大。2026-12-22 之前 QEMU 窗口下是 640×480。
- `--gui` 下 QEMU 在自己的会话里（`start_new_session`）。发给前端进程组的信号不会直接打到 QEMU，客体总能正常关机。
- 建议前端设 `PYTHONUNBUFFERED=1`，并把 `/opt/homebrew/bin` 放进 `PATH`（从访达启动的应用没有 Homebrew 的路径）。

## 同一时间只跑一个

- 每个子命令（`start`、`smoke`、`profile`、`replay`、`prepare`），带不带 `--gui`，都先拿锁 `simulator/out/interactive/.session.lock`。
- 锁被占用时，启动器打印占用者的进程号和命令，退出码 4。它不碰别人的 `share/`、`full/`、`serial.log`，也不写 `session.json`。
- 拿不到锁时启动器会在 0.5 秒内再试几次，所以前端用共享锁探测一下（只占几微秒）不会让刚好在启动的任务误报占用。锁文件里记的进程已经不在时，提示会这样说，不报那个进程号对应的命令。
- 锁是 `fcntl.flock`。占用者退出（包括崩溃）时内核自动释放，不会残留。

## 退出码

| 退出码 | 意思 | 什么时候有 |
|---|---|---|
| 0 | 正常结束：前端或终端要求停止，或者就绪后 QEMU 正常退出（关了窗口、客体关机）。后一种不记错误，`session.json` 是 `stopped` | 都有 |
| 1 | 出错：缺文件、构建失败、参数不对（比如 `--size`）、启动器内部错误 | 都有 |
| 2 | 命令行写错了（argparse） | 都有 |
| 4 | 锁被别的任务占着 | 所有子命令 |
| 5 | 等到 `--ready-timeout` 客体还没就绪。启动器记下错误、关机、退出 | 只有 `--gui` |
| 6 | QEMU 自己退出了：就绪前退出（不管退出码），或者就绪后退出码不是 0 | 只有 `--gui` |

不带 `--gui` 时，`start` 的输出、退出码和按键都和以前一样（就绪超时只打一行提示，继续运行）。

## 文件和套接字在哪里

| 东西 | 位置 |
|---|---|
| `session.json` | 构建副本的 `simulator/out/interactive/session.json` |
| `live.json` | 同一目录的 `live.json` |
| `ctl.sock`、`qmp-tools.sock`、`qmp.sock` | 运行目录（`tempfile.mkdtemp(prefix="psl-sim-")`），路径写在 `session.json` 的 `ctl`、`qmp_tools`、`run_dir` 里 |

套接字不放在 `out/interactive/` 下：那里的路径约 107 字节，超过 macOS 的 104 字节上限。

两个 JSON 文件都是先写临时文件再改名，读的一方不会读到半个文件。前端可以监视目录，也可以每秒轮询一次。

## session.json（`psl-sim-session/1`）

阶段变化、出错、里程碑出现时写一次。

| 字段 | 含义 |
|---|---|
| `schema` | 固定 `psl-sim-session/1` |
| `pid` | 启动器的进程号 |
| `qemu_pid` | QEMU 的进程号。QEMU 起来之前是 `null`；替身也是 `null` |
| `cmd`、`argv` | `start`；启动器收到的参数 |
| `fake` | 是不是替身（`--fake`） |
| `mode`、`link`、`no_tap` | `fast` 快速 / `full` 完整 / `debug` 调试；链路（只有完整模式有，别的是 `null`）；模型不接取帧 |
| `display`、`size` | `cocoa` 或 `none`；分辨率（完整模式宽度已取偶数） |
| `smp`、`mem`、`accel` | vCPU 数、内存 MB、加速（快速模式总是 `hvf`） |
| `gpu` | 客体的 Vulkan：现在总是 `lvp`（Lavapipe） |
| `desktop` | `shell`（空间外壳）或 `classic`（旧规则）。就绪以前是要求的，就绪以后是客体真的启动的：镜像里没有外壳时会退回旧规则 |
| `setup` | 要不要先走首次设置（`--setup`）。`true` 时“就绪”是首次设置的页面出来了，不是程序坞 |
| `phase` | 阶段，见下 |
| `started`、`updated` | 启动器开始的时间、这次写文件的时间（Unix 秒） |
| `ready_s` | QEMU 启动到客体就绪用了几秒，就绪前是 `null` |
| `ctl`、`qmp_tools`、`run_dir` | 控制套接字、工具 QMP 套接字、运行目录 |
| `out`、`live`、`share`、`serial`、`qemu_out` | 输出目录、`live.json`、9p 共享目录、串口日志、QEMU 的输出 |
| `milestones[]` | 客体的里程碑：`{t, text}`。`t` 是从 QEMU 启动算起的秒数，`text` 是串口里 `PSL-COMPTEST` 后面的内容 |
| `errors[]` | 错误：`{t, kind, text, file}`。`t` 从启动器开始算起；`text` 是中文；`file` 是可以打开看的文件或 `null` |
| `exit_code` | 结束时的退出码，运行中是 `null` |
| `recording` | 这次的操作记录目录（`recordings/<时间>-start`），没有就是 `null` |

阶段（`phase`）：

| 阶段 | 意思 |
|---|---|
| `preparing` | 检查 QEMU、编译客体程序 |
| `building-qemu` | 完整模式下重新构建 macOS 版 Vivian QEMU（约一分钟） |
| `booting` | QEMU 已启动，等客体就绪 |
| `ready` | 客体就绪，空间桌面在跑 |
| `stopping` | 正在关机 |
| `stopped` | 结束了，退出码 0 |
| `failed` | 结束了，出了错（退出码不是 0） |

正常的顺序是 `preparing → booting → ready → stopping → stopped`。快速模式没有要检查和构建的东西，`preparing` 只有几毫秒，前端多半看不到。

任何阶段都可以停：

- 准备中（`preparing`、`building-qemu`）停：构建中会结束构建任务（先 SIGINT 让它收尾，再 SIGTERM、SIGKILL）。在终端里按 Ctrl+C 时，构建任务自己也收到了这个 SIGINT，启动器就不再补发，先等它最多 30 秒自己收尾（比如 Builder VM 的任务要先把虚拟机关掉），再 SIGTERM。没有构建在跑时，启动器在启动 QEMU 之前处理这个请求，QEMU 不会启动（实测 0.1 秒停下）。
- 启动中（`booting`）停：启动器发 `system_powerdown`。客体还没准备好时，这一下电源键会丢，所以启动器每 5 秒再按一次，直到 QEMU 退出（最多等 60 秒，再不行就结束 QEMU）。实测 7–9 秒停下，客体正常关机，不用等到就绪超时。
- 就绪后停：一次 `system_powerdown`，实测内嵌画面约 2 秒、QEMU 窗口 7–12 秒。

错误的种类（`errors[].kind`）：

| kind | 意思 | `file` |
|---|---|---|
| `die` | 启动器出错退出（同时 `phase` 变成 `failed`） | `null` |
| `qemu-exit` | QEMU 自己退出了，`text` 里有退出码和 `qemu.out` 的最后 20 行 | `qemu.out` |
| `guest-timeout` | 客体等某一步超时（串口里的 `PSL-COMPTEST timeout …`），运行不停 | `share/results/diag-<名字>.txt` |
| `ready-timeout` | 等到 `--ready-timeout` 还没就绪 | `serial.log` |
| `panel` | 完整模式：面板没有输出了，`text` 是原因 | `null` |
| `desktop-build` | 调试模式：改过的源码没有构建成，运行不停，桌面还是原来的 | `null` |

**旧文件：** 启动器异常死掉时（比如被强制结束），`session.json` 会停在 `ready` 之类的阶段。前端看到阶段不是 `stopped` 或 `failed`，就检查 `pid` 还在不在、锁是不是空闲。进程不在或锁空闲，就说明是上次留下的。

## live.json（`psl-sim-live/1`）

每 2 秒写一次，每条控制命令之后也写一次。`booting` 之前，客体相关的字段都是 `null`（共享目录里可能还是上一次的内容）。

| 字段 | 含义和来源 |
|---|---|
| `phase` | 同 `session.json` |
| `t`、`elapsed` | 写文件的时间；启动器开始以来的秒数 |
| `uptime` | 客体的开机秒数（`status.txt`） |
| `input` | 输入桥的状态（`simdrive.status`，每秒 10 次）：`mode`（`view` 视角 / `app` 应用）、`head`（米，x/y/z）、`yaw`、`pitch`（度）、`points`（`controller` 手柄，`hand` 眼睛和手；还不知道时是 `null`）、`keyboards`、`mice`。`simdrive.status` 里还有 `eyes`（目光相对头的偏航和俯仰，度）、`pinch`（0 到 1），`live.json` 不带这两项 |
| `desktop.submit_fps` | **桌面提交帧率**：psl-spaced 每秒提交的帧（`status.txt` 的帧数和开机时间，客体时钟）。这不是屏幕上的帧率 |
| `desktop` 其余 | `xr`、`session`、`windows`、`attached`（psl-spacectl status）；`monado`、`spaced`（服务状态） |
| `composed_fps` | **Monado 合成帧率**：最近 10 秒（客体时钟，跳过最新的 1 秒，因为标记经日志和 9p 有延迟）里帧号标记的个数 ÷ 10。标记停了就是 0 |
| `latency` | **实时延迟，只有客体时钟上的「输入→合成」一段**：输入桥应用一次输入（`last_input_ns`）到它之后第一帧合成（帧号标记）。`bridge_to_compose_ms` 最近一次，`median_ms` 最近 20 次的中位数，`n` 次数，`clock` 固定 `guest`。这是下限，不含合成以后到屏幕的部分。权威的输入到画面延迟用 `profile` 量（宿主时钟） |
| `model` | 完整模式、就绪以后才有，否则 `null`。来自启动器每 2 秒一轮的模型 hook：`in_fps` 模型收帧速率，`pairs_fps` 左右眼每秒出几对，`drops`，`tap`，`view` 当前预览，`stale` 预览是否显示“无输出”，`frame_no` 预览里的帧号，`in_age_ms`、`eye_age_ms`，`live_msgs` 模型收到的实时输入记录数，`vst_state` 显示服务的状态 |
| `no_output` | 完整模式：面板无输出的原因（中文），有输出时是 `null` |
| `windows[]` | 窗口表（`windows.txt`）：`id`、`anchor`、`pinned`、`pos`、`width`、`pixels`、`output`，只读 |

## 控制套接字 ctl.sock

一次连接一个请求：前端发一行 JSON，启动器回一行 JSON，然后关闭连接。启动器是单线程的，在每个等待的地方（构建、启动、主循环、关机）处理请求，所以从准备到关机都能用。整行请求要在连上后 1 秒内发完，否则启动器不回复、直接关掉连接（一个不说话的客户端最多耽误启动器 1 秒）。

| 请求 | 回复 |
|---|---|
| `{"op":"ping"}` | `{"ok":true,"op":"ping","pid":…,"phase":…}` |
| `{"op":"status"}` | `{"ok":true,"op":"status","live":{…}}`，`live` 和 `live.json` 一样 |
| `{"op":"view","view":"ap\|left\|right\|sbs"}` | 完整模式、就绪以后：`{"ok":true,"op":"view","view":"left","reply":"ok view=left"}`。启动器在自己的 QMP 连接上调用模型的 `preview <视图>`，夹在两轮状态查询之间 |
| `{"op":"stop"}` | `{"ok":true,"op":"stop","phase":…}`，然后按正常流程停止：构建中结束构建，启动或运行中让客体关机 |

出错时回复 `{"ok":false,"op":…,"code":…,"error":"中文说明"}`：

| code | 什么时候 |
|---|---|
| `bad_request` | 不是一行 JSON、没有 `op`、不认识的 `op`、`view` 的值不对 |
| `not_full` | 快速模式或调试模式下切预览（它们只有一个画面） |
| `not_ready` | 还没就绪就切预览 |
| `hook_failed` | 模型没有切换（比如预览关着）或 QMP 出错 |

## QMP 的使用规则

- 前端只用 `qmp-tools.sock`，只发 `qmp_capabilities`、`input-send-event`、`screendump`。主套接字 `qmp.sock` 归启动器。
- **前端不许发 `qom-set`、`qom-get` 等 `qom-*` 命令。** 模型的 hook 属性每台设备只有一个“最后的回复”，两个客户端同时用会读到别人的回复。切预览请走 `ctl.sock` 的 `view`。
- QEMU 的每个 QMP 套接字一次只服务一个客户端。前端保持一条连接就好，用完要关掉。
- QMP 会夹带异步事件（带 `event` 键的行），读回复时要跳过。
- 输入事件的写法和 `launch.py` 的 `Qmp.key` / `Qmp.rel` / `Qmp.button` 一样：键用 `qcode`，鼠标用 `rel` 的 `x` / `y` 和 `btn`。
- 截图：完整模式用 `device="vivian"`（模型的预览控制台），快速模式和调试模式不带 `device`。
- `screendump` 写成文件，每张都真的写到磁盘上（1920x1200 是 7 MB）。`filename` 也可以是命名管道，PSLSim 就这么做：先打开读的一端，再发 `screendump`，边写边读。没有人读的管道会让 QEMU 停住。只支持 PPM。不要截虚拟显卡 `gpu0`：它是链路的原始分辨率，很大。截图在 QEMU 的全局锁下进行，会拖慢客体，频率要克制。
- 内嵌画面的做法（PSLSim 的「画面」页）：截图、键鼠输入、F1 / R 按钮共用一条 `qmp-tools.sock` 连接，按顺序发。截图的间隔 = 每张的耗时 ÷ 10%，最短 100 毫秒（最多每秒 10 张），最长 2 秒；所以截图最多占客体约 10% 的时间。
- 实测（2026-12-15，1280×720 预览）：每张约 4–6 毫秒（QEMU 窗口模式下 4–10 毫秒），每秒约 9 张，占用 4–6%。开销对照（完整模式 MR，交替 3 轮，每轮 40 秒）：开着截图比不截图少 3.3% 的左右眼对/秒（5.88 对 6.08），在 10% 的预算以内。QEMU 窗口模式下就绪约 15 秒后掉到 1.53，原因很可能是 macOS 的 App Nap，见 [PSLSim 的说明](../../simulator/macos-app/README.md#开销对照内嵌画面和-qemu-窗口)。

## 调试模式

`--mode debug` 时和上面不一样的：

| 东西 | 调试模式 |
|---|---|
| `--size` | 每边 640–4096，默认 1920x1200。画面的大小就是它，`--display cocoa` 时也是。只有一个例外：`cocoa`，写的是默认大小（或者没写），屏幕又放不下这个窗口，就用放得下的最大的 16:10。实际的大小在 `session.json` 的 `size` 里 |
| `preparing` | 源码变了就在 Builder VM 里构建桌面，几秒到十几秒。没变就几乎没有 |
| `session.json` 的 `desktop` | 总是 `shell` |
| `live.json` | 没有输入桥、Monado 和模型，所以 `input`、`latency` 里的值和 `composed_fps`、`model` 都是 `null`。`desktop.monado` 是 `none`。`desktop.submit_fps` 是 `psl-spaced` 每秒走几步，最多 60，画得慢时变少。没有变化时不画，所以它不是画面的帧率 |
| 鼠标 | 客体里是平板，报的是位置：`input-send-event` 用 `abs`，`axis` 是 `x` 或 `y`，值 0–32767 对应画面的左到右、上到下。`rel` 没有作用。按键 `btn` 和滚轮 `wheel-up`、`wheel-down` 照旧 |
| 键盘 | 直接进有焦点的应用，没有 F1 和视角模式。桌面的功能是 Ctrl+Alt 加一个键，见[按键表](../../simulator/interactive/README.md#调试模式) |
| 截图 | 画面静止时客体几乎不忙，前端可以截得快一些：PSLSim 最快每 40 毫秒一张，用的时间不超过一半；画面不动时逐渐放慢到每秒一张，有输入就马上恢复 |

替身也认 `--mode debug`：`abs` 移动画面里的十字，没有输入桥。

## 替身：--fake

```bash
python3 simulator/interactive/launch.py start --gui --fake --out 目录 [--mode fast|full|debug] [--link …] [--size WxH] [--ready-timeout S]
```

- 不启动 QEMU，不需要构建副本，不拿锁，不碰 `simulator/out/interactive/`。几乎不占 CPU，适合在主机正忙时测前端。
- 约 1.2 秒走完 `preparing → booting → ready`。在 `--out` 目录写同样格式的 `session.json` 和 `live.json`（`fake` 为 `true`），数字是合成的。
- 提供同样的 `ctl.sock`，和一个小的 QMP（`qmp-tools.sock`）：
  - 先要 `qmp_capabilities`；回复之后发一个 `RESUME` 事件，检验前端会跳过事件。
  - `input-send-event`：每次调用追加一行到 `目录/inputs.jsonl`，并作用到假的输入桥：F1 切换视角 / 应用，`rel` 转头（每个计数 0.12°），W/A/S/D 走动，R 回到起点，F2 换 `points`（手柄，或者眼睛和手）。头显的键和外壳的快捷键（H、J、[、]、-、=、V、X、←、→）只记进文件，不起作用。
  - `screendump`：按 `--size` 写一张 P6，颜色随预览视图变，竖条随偏航、横条随俯仰、色块随输入次数变。快速模式带 `device` 会报 `DeviceNotFound`。
  - `qom-*` 一律拒绝，并记到 `目录/forbidden.jsonl`。
  - 一次只服务一个客户端。
- `ctl stop`、标准输入关闭、Ctrl+C 都会停止，退出码 0。
- 环境变量 `PSL_SIMFAKE_FAIL` 演一种失败：`die`（退出码 1）、`qemu-exit`（6）、`ready-timeout`（5，配合 `--ready-timeout`）、`guest-timeout`（记一条错误，继续运行）、`panel`（完整模式，记一条面板无输出）。

## 真 QEMU 端到端检查

`pslsim selftest --real` 用 macOS 应用的同一套代码，按这份约定对真 QEMU 跑一遍：就绪、锁（第二个任务退出码 4）、`ctl` 的 `ping` 和 `view`、截图随预览变、F1 和转头改变 `live.json`、20 张截图、`live.json` 的数字都有值、内嵌画面的核心路径、各阶段停止、只关标准输入、只杀 QEMU（`qemu-exit`、退出码 6）、模型断开（`panel`）。场景和结果见 [PSLSim 的说明](../../simulator/macos-app/README.md#真-qemu-端到端)。回归里是 `psl test all` 的 `sim-app-fast`、`sim-app-debug` 和 `sim-app-full-bypass`（不在 `--quick` 里）。

## 共享的样例

`devtools/tests/fixtures/sim-gui/` 里的 `session.json`、`live.json`、`ctl.jsonl` 是这份约定的样例。Python 的单元测试（`test_launch_gui.py`、`test_simfake.py`）检查启动器和替身写出的文件和回复，字段和类型都要和样例一致；前端的测试也读同一批样例。改约定时先改这份文档和样例。
