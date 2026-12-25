# desktop：Linux 空间桌面（M5）

> 现状（2026-12-25）：会话默认的界面是**空间外壳**：看着、捏一下来操作，有程序坞、主页、控制中心、任务中心、通知中心、窗口条、设置、
> 能打拼音的屏幕键盘，能把四周换成湖边、云海这样的环境。有平行空间、组合窗口、锁屏、首次设置（带眼睛的校准）和教程。
> 最近做的是第四批：把和原厂系统不一样的小地方改过来，例如窗口怎样跟着手走，面板后面的窗口变成半透明，窗口条平时只有图标。
> 怎么用、验证到什么程度、还差什么，见 §9；规则在 [docs/05-shell.md](docs/05-shell.md)。
> 下面到 §8 写的都是它之前的界面，现在叫“旧规则”。旧规则还在（`PSL_SPACED_SHELL=0`），原来的场景照旧通过。
>
> 2026-12-15：M5 在模拟环境通过（[ROADMAP](../ROADMAP.md)）。构建和回归默认在 Builder VM 和 Mac 上的原生 QEMU（仍是 TCG）里跑，见 §8。
> 可选的 Venus 路线上（Monado 的合成在 Apple GPU 上），本目录的 desktop-window、desktop-lease 判定器照原样通过（80/0、81/0，租约改用 dumb
> 扫描输出），见 [gpu-venus.md](../docs/simulator/gpu-venus.md) §8.3；交互式模拟器里的吞吐见同文 §8.6 和 [M5.11 结果](../docs/simulator/m511-results.md)
> 第 12 节。下面的结论和“没有时序结论”指的是本目录自己的 TCG 场景。仍然没有真机。
>
> 2026-12-12（第一、第二、第三阶段）。全部工作只在 arm64 容器和 QEMU（TCG，软件渲染）里做，没有真机。结论等级都是合成测试。
> 开头是 M5 的验收对照表。§3、§3A、§3B 是三个阶段的验证结果，每项对应日志里的一行。§4 是已知限制，§5 是没有验证和没有做的部分，
> §6 是需要别的目录配合的事。

对应 [路线图](../ROADMAP.md) 的 M5：同时运行浏览器、终端和文件管理器，能在空间中操作多个窗口，重启会话后恢复布局。
坐标系、时间和帧号照 [模拟器的共同约定](../docs/simulator/conventions.md)。

## M5 验收对照表

路线图里 M5 的验收标准是三个分句。下面分别列出每个分句在哪条上屏路径、哪种输入方式下验证到了什么程度。

先说“验证到”是什么意思，三张表共用：

- **都是 QEMU（TCG，软件渲染）里的合成测试。** 显示是 virtio-gpu 的虚拟连接器，键盘是 QEMU 的虚拟键盘，头、眼、手、手柄的数据来自
  `simulator/` 按解析式生成的录制。没有真机，没有真实的 GPU，没有真人的输入，没有任何时序方面的结论。
- **判据是画面。** QEMU 的扫描输出截屏里，每个窗口在两只眼里的位置、大小和内容，和按布局、头部位姿、视场算出的投影逐点比对
  （[docs/02-verification.md](docs/02-verification.md)）。画面的检查都配了反向用例：换一个错的布局或错的头部位姿，同一张截屏必须判失败。
- 容器里的结果只用来开发和回归，不算在表里。
- 表里的“通过”都出自 2026-12-12 的 `desktop/run-all.sh`（14 步，§3B），括号里是判定日志（构建副本的 `desktop/logs/`）。前 13 步是同一轮跑的，最后一步（MR 桌面的 DRM 租约路径）是单独重跑的，原因见 §3B 开头。

### 表一：三个分句 × 上屏路径

| 验收标准 | 窗口上屏，Bypass 链路帧 3552×3840 | DRM 租约，Bypass 链路帧 | DPU 链路帧 4160×2176（眼图转 90°） | MR：Alpha 混合，双倍宽链路帧 7104×3840 |
|---|---|---|---|---|
| **同时运行浏览器、终端和文件管理器** | **通过。** 三个应用各在自己的虚拟显示器上（按 app_id），内容能区分是哪个应用，三个窗口同时在两眼画面里按布局算出的位置上（`check-desktop-window.log` 的 `[initial]`；`check-desktop-replay.log` 的 `[r1-before]`） | **通过。** 同样的检查（`check-desktop-lease.log` 的 `[initial]`；`check-desktop-replay-lease.log` 的 `[r1-before]`） | **通过，只有静止的一张画面。** 窗口上屏和租约各一次（两份回放日志的 `[dpu]`）。用的是 `hmd-dpu` 配置，输出的是普通图像，不带 DFS | **通过。** 窗口上屏和租约各一次：三个窗口加键盘面板在左半按布局算出的位置上，右半窗口处 Alpha 255，窗口之外左右两半都是 0（`check-desktop-mr.log`、`check-desktop-mr-lease.log` 的 `[mr]`）。和相机画面的混合不在这里验证 |
| **能在空间中操作多个窗口** | **通过。** 键盘：移动、缩放、固定、切换焦点、往终端里打字（`check-desktop-window.log` 的 `[moved]`）。注视加捏合、手柄射线加扳机：抓起、拖动、放下；虚拟键盘；启动器；设置；通知；拖动中途的两帧（`check-desktop-replay.log`）。输入方式见表二 | **通过。** 同左，两个场景都在租约上跑了一遍（`check-desktop-lease.log`、`check-desktop-replay-lease.log`） | **没有验证。** DPU 下没有做任何操作 | **部分。** 只用命令把一个窗口右移、把另一个缩小，Alpha 图跟着窗口走（两份 MR 日志的 `[mr-moved]`）。键盘、注视、手、手柄在 MR 下都没有试 |
| **重启会话后恢复布局** | **通过。** 重启合成器的系统单元（sway、Monado、`psl-spaced`、三个应用全部重来）：布局文件逐字不变，每个窗口的位姿、宽度、像素尺寸、固定状态、锚点（含贴墙的）和重启前一致，截屏里窗口在恢复出来的位置上（`check-desktop-window.log` 的 `[restored]`；`check-desktop-replay.log` 的 `[restored]`，后者还包括设置） | **通过。** 同左（`check-desktop-lease.log`、`check-desktop-replay-lease.log` 的 `[restored]`） | **没有验证** | **没有验证** |

### 表二：“操作多个窗口”× 输入方式

| 输入方式 | 测试里它从哪来 | 做了哪些操作 | 验证到什么程度 | 在哪条路径上 |
|---|---|---|---|---|
| 键盘（sway 的按键绑定） | 宿主经 QMP 按在 QEMU 的虚拟键盘上，经内核、libinput、sway | Super+方向键移动两个窗口，Super+等号 / 减号缩放，Super+P 固定，Super+Tab 切焦点，往有焦点的终端里打一行字 | 布局的变化和按键一一对应；截屏里窗口在新位置上；另一个窗口没有动；固定之后移动被拒绝 | 窗口上屏、租约 |
| 键盘开菜单 | 同上 | Super+空格开启动器、按数字键启动应用；Super+逗号开设置、按数字键换档位 | 新窗口进了布局并出现在头的正前方；设置的值变了并写了盘 | 窗口上屏、租约 |
| 注视加捏合（手） | 录制回放：注视方向和手的关节由模拟器生成，经协处理器模拟器、`pico_swan` 驱动、OpenXR | 注视选中终端，右手捏合抓起，平移 (+0.12, +0.08, −0.08) 米，松开放下；对着固定住的浏览器捏合 | 事件流和按规则算出的预期逐条相同（103 条）；放下后的位姿等于预期；回放前、后和拖动中途（第 95 帧）的截屏；固定的窗口抓不动 | 窗口上屏、租约 |
| 手柄射线加扳机 | 录制回放 | 右手柄的射线选中文件管理器，扣扳机抓起，窗口跟着手柄平移和转动（同时头在转），松开放下 | 同上；拖动中途、头转到一半（第 221 帧）的截屏 | 窗口上屏、租约 |
| 虚拟键盘面板 | 录制回放（左手柄的射线点键），以及命令 | 往有键盘焦点的窗口里打字 | 终端里的 `cat` 收到的正是点的那几个键 | 窗口上屏、租约 |
| 命令（`psl-desktopctl`） | 测试脚本 | 改像素尺寸、贴墙、启动应用、多个窗口共用一个显示器、移动、缩放、设置 | 各有检查项。它不是用户的输入方式，是键盘绑定和菜单背后的入口 | 窗口上屏、租约；MR 下只有移动和缩放 |
| 鼠标 | 没有（测试里没有鼠标设备） | 没有 | **没有验证**。绑定写了（Super+滚轮缩放） | — |
| 真人的头、眼、手、真的手柄 | 没有 | 没有 | **没有验证** | — |

### 表三：限制和没做的（细节在 §4、§5）

这张表说的是旧规则。空间外壳做了其中的几项：点窗口里的东西、两只手放大缩小内容、窗口条、勿扰模式和通知的列表、能打中文的完整键盘，见 §9。

| | 内容 |
|---|---|
| 限制：环境 | 全部是模拟。软件渲染下 Monado 一帧要十几秒到一分多钟，所以只有“画面对不对”的结论，没有延迟、帧率、重投影的结论 |
| 限制：操作 | 注视和射线只能抓窗口、按虚拟键盘，不能点窗口里的东西（没有转成指针事件）。手拖窗口只平移不转。没有双手缩放。虚拟键盘只有 40 个键 |
| 限制：窗口 | 每个窗口是一个虚拟显示器，应用自己再开的窗口和主窗口平铺在一起。没有窗口装饰。MR 下窗口是不透明的矩形 |
| 限制：恢复 | 恢复的是布局（位姿、宽度、像素尺寸、锚点、固定状态）和设置。应用是重新启动的，打开的页面、目录、终端里的内容不恢复。启动器开的窗口重启后不自动重开 |
| 限制：浏览器 | 是 NetSurf。它不能代表现代网页的兼容性。Firefox、Chromium 没有试 |
| 限制：输入的来源 | 规则（比如手的拖动是 1:1 平移）是这里定的，没有和原厂行为比过。输入没有噪声、没有丢帧 |
| 没有验证 | DPU 链路帧下的操作和重启；MR 下的回放、键盘、重启；DPU 加 MR；鼠标；真实 GPU 和真机；完整列表在 §5 |
| 没有做 | 蓝牙外设（模拟环境里没有硬件）；Android 应用（Android 容器没有图形栈）；窗口里的指针；双手缩放；和别的 OpenXR 应用共存；原因在 §5 |

## 1. 结论摘要

这一节到 §8 写的是旧规则（第一到第三阶段）。空间外壳在 §9。

| 问题 | 结论 |
|---|---|
| 二维窗口怎样进三维空间 | 每个窗口全屏放在 sway 的一个虚拟输出上。`psl-spaced` 把每个输出抓下来，作为 OpenXR 的 quad 图层交给 Monado。窗口管理和输入还是 sway 的。方案比较见 [docs/01-design.md](docs/01-design.md) |
| 三个应用 | 浏览器 NetSurf 3.11，终端 foot 1.28，文件管理器 Thunar 4.20。都是原生 Wayland，都在锁定的软件源里。选型理由见 docs/01 §4 |
| 空间里的操作 | 拖动、缩放、改像素尺寸、转向、固定、切换焦点。入口是 `psl-desktopctl` 和键盘（Super+方向键等）。位姿按约定的窗口系相对房间系给出 |
| 布局持久化 | 每次改动立即写回 `~/.local/state/psl-desktop/layout`。会话重启后按窗口标识恢复位姿、宽度、像素尺寸和固定状态 |
| 怎样判定画面对不对 | 按布局和头部轨迹算出每个窗口在两眼画面里的投影，和截屏逐点比对。见 [docs/02-verification.md](docs/02-verification.md) |
| 对现有会话的影响 | 没有。包默认不启用，`compositor/` 的 rootfs 和测试里没有它 |

第二阶段（做法见 [docs/03-interaction.md](docs/03-interaction.md)）：

| 问题 | 结论 |
|---|---|
| 头部位姿从哪来 | 可以来自一段录制。`psl-spaced` 接上 `pico_swan` 驱动的帧时钟，每出一帧让录制前进一帧。默认关闭，不设环境变量时和第一阶段一样 |
| 注视和手 | 注视落在哪个窗口上就选中哪个，捏合抓起，手移动多少窗口平移多少。手柄用射线选中、扳机抓起，窗口跟着手柄平移和转动。固定的窗口抓不动 |
| 窗口事件 | 桌面自己写 `events` 流（JSON Lines）：`window_move`、`grab`、`release`、`gaze_enter`、`gaze_leave`、`key`，窗口用布局里的标识，时间是模拟时间 |
| 窗口贴在墙上 | 布局里写 `anchor=plane:<平面 id>`，位置是面内偏移。平面来自房间文件 |
| 启动器 | `psl-desktopctl launch <名字>`，或 Super+空格打开一个列出应用的小窗口按数字键。新窗口出现在头的正前方并进入布局 |
| 虚拟键盘 | `psl-spaced` 自己画的 40 键面板。射线加扳机、注视加捏合或命令都能按，字打进有键盘焦点的窗口 |
| 多个窗口共用一个显示器 | `psl-desktopctl launch <名字> --on <窗口>`：应用启动到已有窗口的虚拟显示器上，由 sway 平铺 |
| DPU 链路模式 | 能用。`psl-spaced` 不需要改，链路帧的布局和眼图的旋转都在 Monado 的驱动里 |

第三阶段（做法见 [docs/04-mr-hold-notify-settings.md](docs/04-mr-hold-notify-settings.md)）：

| 问题 | 结论 |
|---|---|
| 回放场景走 DRM 租约 | 通了。同一个客体脚本、同样的检查项，租约路径上全部通过。要给 `monado-service` 设 `PSL_VK_CMD_WAIT_ATTEMPTS`（测试里是 1800） |
| “预先建交换链”保留还是去掉 | 保留。运行中创建现在是通的（一次回放里有 7 条是出帧之后建的），但 Monado 默认只等 10 秒，慢的渲染路径上不一定够（不放宽等待时观察到过超时），而创建失败时 `psl-spaced` 要退出重启。布局里已有的窗口预先建好就不会碰到。代价是内存。依据和没验证的部分见 docs/04 第 1 节 |
| `psl-spaced` 出错退出之后 | systemd 把它重新拉起，窗口接回原来的虚拟显示器，应用和 Monado 不受影响。第三阶段发现应用原来会跟着重启，改了单元的依赖，并加了检查 |
| 桌面叠在透视画面上 | `psl-spaced` 用运行时首选的环境混合模式。MR 打开时（`PROFILE=hmd-bypass-mr`）它是 Alpha 混合：窗口是不透明的矩形，背景全透明。合成器输出的双倍宽链路帧里，窗口处右半 Alpha 255，窗口之外左右两半都是 0。和相机画面的混合不在这里做 |
| 回放进行中的画面 | `psl-spacectl simclock hold <帧号>` 让回放停在指定帧，截屏后放行。检查了两帧：手拖着窗口的中途、手柄拖着窗口而头在转的中途 |
| 通知 | 用现成的 mako。通知画在一个专门的虚拟显示器上，有通知时它作为一个跟着头走的面板出现在视野右上方，没有通知时不显示 |
| 设置 | `psl-desktopctl settings`（命令）和 Super+逗号（菜单）。三项：新窗口离头多远、新窗口多宽、启动器的列表。存在 `~/.config/psl-desktop/` 里 |

## 2. 目录和复现

```
desktop/
├── README.md、docs/01-design.md（方案和结构）、docs/02-verification.md（判定方法）、docs/03-interaction.md（回放、输入、事件流、贴墙、键盘、启动器）、
│   docs/04-mr-hold-notify-settings.md（第三阶段：交换链、MR、停在指定帧、通知、设置）、docs/05-shell.md（空间外壳：规则、协议、面板、和原厂系统的差距）
├── run-all.sh                 一条命令重建并重跑全部验证；汇总 logs/run-all.summary
├── env.sh                     公共环境（PSL_BUILD_BACKEND、docker 配置、容器名前缀 psl-desktop-、负载等待）
├── docker/Dockerfile          psl-desktop-tools:2（Docker 后端用：QEMU 10 + 检查脚本用的 python + 录制用的 C 编译器）
├── src/                       psl-spaced（守护进程；space.h 是第二阶段的部分，外壳的规则、动画、环境和接线各是哪个文件见 §9.2）、psl-shell（外壳画的面板，icons/ 是自己画的图标）、
│                              shell-proto（两者之间的消息）、psl-pinyin（拼音变成词）、psl-browser（浏览器对话框里的字，网页里的输入框）、psl-spacectl（命令行客户端）、protocols/（虚拟键盘、输入法、虚拟指针协议的接口描述）、build-dev.sh
├── pkgs/                      PKGBUILD：psl-desktop（程序、会话脚本、单元、默认配置、设置和通知的脚本）、psl-desktop-tests（验证用：能回放录制的 copro-sim）；build-pkgs.sh
├── rootfs/                    packages.apps.txt（三个应用、mako、中文字体、拼音用的 librime 和词库）、packages.late.txt（锁定的版本镜像站已经没有、要拿新一点的）、packages.lock、
│                              relock.sh、build-rootfs.sh（在 compositor 的测试 rootfs 上再叠一层）
├── tests/                     shell/（外壳的单元测试、替身、演练和判定）、run-qemu.sh、run-container.sh、guest/{run,replay,shell}.sh（客体里的场景脚本；replay.sh 也管租约上的回放和 MR 桌面）、
│                              in-container/{orchestrate,checks,spacerules}.py、make-recordings.sh、scenarios/（回放场景和环境场景的轨迹脚本）
└── logs/、out/、cache/        只在构建副本里：日志、产物（repo/、rootfs/、results/<场景>/）、下载缓存
```

源码只在主仓库编辑，构建和运行在构建副本里（[docs/workspace.md](../docs/workspace.md)）：

```bash
tools/workspace.py run desktop/run-all.sh
```

```bash
tools/workspace.py run desktop/run-all.sh --list
```

```bash
STEPS="container" tools/workspace.py run desktop/run-all.sh
```

```bash
tools/workspace.py run desktop/tests/run-qemu.sh desktop-window
```

- `run-all.sh` 的步骤（20 步）：静态检查、检查器自测、外壳的单元测试、软件包、rootfs、录制、容器回归、容器回放、容器 MR 桌面、运行时的图层、外壳的面板、环境和安全圈、容器外壳场景、
  QEMU 窗口上屏、QEMU DRM 租约、QEMU 回放、QEMU 外壳、QEMU 回放（DRM 租约）、QEMU MR 桌面、QEMU MR 桌面（DRM 租约）。
  其中 `shell-unit`、`container-parts`、`container-around`、`container-shell`、`qemu-shell` 是外壳的，`container-layers` 只测运行时怎样画图层，不启动桌面，别的都用旧规则跑。
  `--force` 让构建步骤不跳过。QEMU 场景很慢（软件渲染，一帧要十几秒到一分多钟）：`qemu-shell` 将近一小时，两个回放各一刻多钟；`container-parts` 约半小时。整轮要两个半小时左右。
- 回放场景单独跑：`tools/workspace.py run desktop/tests/make-recordings.sh`，然后 `tools/workspace.py run desktop/tests/run-container.sh replay`
  或 `tools/workspace.py run desktop/tests/run-qemu.sh desktop-replay`（租约：`desktop-replay-lease`）。
- 外壳单独跑：`desktop/tests/shell/run.sh`（Mac 上直接跑，一分钟左右），然后 `tools/workspace.py run desktop/tests/run-container.sh parts`、
  `tools/workspace.py run desktop/tests/run-container.sh around`、`tools/workspace.py run desktop/tests/run-container.sh shell`，
  或 `tools/workspace.py run desktop/tests/run-qemu.sh desktop-shell`。
- 容器和 QEMU 场景测的是构建好的软件包和镜像，不是源码，源码比它们新时也不提示。改了源码连构建一起跑：
  `STEPS="pkgs recordings container-parts container-around container-shell" tools/workspace.py run desktop/run-all.sh`，
  QEMU 场景是 `STEPS="pkgs rootfs recordings qemu-shell" tools/workspace.py run desktop/run-all.sh`。没变的构建步骤自己跳过。
- MR 桌面单独跑：`tools/workspace.py run desktop/tests/run-container.sh mr`，或 `tools/workspace.py run desktop/tests/run-qemu.sh desktop-mr`
  （租约：`desktop-mr-lease`）。QEMU 的这两个场景给客体 6 GB 内存、显卡 2 GB 宿主内存（默认的原生 QEMU 直接占 Mac 的内存；Docker 后端时 Docker 的虚拟机要有这么多可用）。
- `KEEP_PPM=1` 保留截屏原图（每张 40 MB）。默认只留 1/8 的缩略图 `out/results/<场景>/*.thumb.png`。
- 改了 `rootfs/packages.apps.txt`，或者阶段 A 换了锁定的同步数据库，要先 `tools/workspace.py run desktop/rootfs/relock.sh`（要联网），
  再把 `out/lock/packages.lock` 拷回主仓库的 `desktop/rootfs/packages.lock`。第一次构建，或者取回来的锁文件里多了包时，也要运行它：只有它会下载，
  别的脚本只从 `cache/pkg` 里取，缺了就停下。锁定的那一版镜像站已经没有时，把包名写进 `rootfs/packages.late.txt` 再运行。
- 基础镜像是 `compositor/` 的测试 rootfs，它由别的会话重建，包集合会变。这不要求重新解析锁文件：`rootfs/build-rootfs.sh` 照常构建，
  只在锁定的包和基础镜像里已装的版本冲突时停下。每次构建用的是哪一份基础镜像记在 `out/rootfs/build-info.txt` 里。
- `READY_WAIT_S=<秒>` 改客体里等三个窗口就绪的上限（默认 2400）。查问题时用短的。

前提（只读引用）：`compositor/` 已跑通（`out/kernel/Image`、`out/rootfs` 的测试 rootfs、`out/repo` 里的 `monado-pico`；第三阶段要 `monado-pico 25.1.0-12`
以上，外壳的动画和 `container-layers` 要 `25.1.0-22` 以上；`psl-compositor 0.1.0-5` 以上，`qemu-shell` 要 `0.1.0-6` 以上（走一遍的中间让 sway 重新读配置）；带 7104×3840 模式的测试内核），
阶段 A 的 initramfs 和锁定的同步数据库，`psl builder init` 过一次（Builder VM 和 SDK 根，见 §8；Docker 后端另要 `psl-alarm-host`、`psl-sdk:latest` 镜像），
Stage B 的 `stageb-qemu/userspace/tools/frame-mark.py`（读帧号标记带，没有它时检查器退回到按时间范围找）。
回放场景另外只读使用：`simulator/` 的 `tools/psl-sim` 和 `backend/` 的两个头文件，`monado-pico/sim/sim.c`，
devtools 的 `psl-copro-sim` 包（容器回放用它的垫片；QEMU 用的 rootfs 里本来就有）。

在 Mac 上直接进这个桌面：交互式模拟器（[simulator/interactive/README.md](../simulator/interactive/README.md)）一条命令启动到空间桌面；
图形化的管理界面 PSLSim 见 [simulator/macos-app/README.md](../simulator/macos-app/README.md)（M5.12，2026-12-17 实际点过一遍，几项键鼠释放没实测），
它和启动器之间的接口见 [gui-control.md](../docs/simulator/gui-control.md)。

在设备（或虚拟设备）上启用：

```bash
systemctl --user enable --now psl-desktop.target
```

## 3. 验证结果（第一阶段）

下面是第一阶段跑的那一轮。同样的三个场景在第二阶段用新的包重跑过，结果在 §3A 的表里。

2026-12-12，`tools/workspace.py run desktop/run-all.sh` 一次跑完，7 步全部通过，用时 1390 秒。汇总在构建副本的
`desktop/logs/run-all.summary`。被测的是 `psl-desktop 0.1.0-1`（sha256 `553b8a08…`），基础镜像是 `compositor/` 当时的测试 rootfs
（`bbfd155b…`，里面是 `monado-pico 25.1.0-9`、`psl-compositor 0.1.0-5`），叠上去之后 318 个包，比基础镜像多 56 个。

| 步骤 | 判定日志（构建副本的 `desktop/logs/`） | 结果 |
|---|---|---|
| 静态检查 | `static-checks.log` | PASS。18 个脚本语法、锁文件覆盖包清单、宿主脚本里没有 `$VAR` 紧跟中文、源码目录里没有二进制文件 |
| 检查器自测 | `checker-selftest.log` | PASS，14 项。正确的合成画面通过，11 种错的画面和布局都判失败 |
| 软件包 | `pkg-build.log` | PASS。`check()` 里有 11 项布局文件的读写规则 |
| rootfs | `rootfs-build.log` | PASS |
| 容器回归 | `check-container.log` | PASS，76 项通过、0 项失败。不是验收用的结果 |
| **QEMU：desktop-window**（窗口上屏，bypass 链路帧） | `check-desktop-window.log` | **PASS，80 项通过、0 项失败** |
| **QEMU：desktop-lease**（DRM 租约，bypass 链路帧） | `check-desktop-lease.log` | **PASS，81 项通过、0 项失败** |

两个 QEMU 场景的步骤相同，下面每一项后面是判定日志里对应的那一行（引的是 desktop-window 的，去掉了行首的 `PASS`；
desktop-lease 里有同样的行）。出图的判据是 QEMU 的 `screendump`（virtio-gpu 的扫描输出），不依赖宿主的显示后端。

### 3.1 三个应用同时在两眼的画面里

| 验证了什么 | 日志里的行 |
|---|---|
| 三个应用各在自己的虚拟输出上 | `[initial] 输出 HEADLESS-1 上的窗口是 browser（app_id netsurf-gtk3）`、`…HEADLESS-2 上的窗口是 terminal（app_id psl-terminal）`、`…HEADLESS-3 上的窗口是 files（app_id thunar）` |
| 内容能区分是哪个应用 | `[initial] 浏览器的参考截图里是起始页：从左到右红、绿、蓝、黄四个色块`、`…终端的参考截图是深色背景加文字`、`…文件管理器的参考截图是浅色背景，里面有文件夹图标`、`…三个窗口的参考截图主色两两不同` |
| 截屏是完整的链路帧 | `[initial] 截屏的尺寸 = 链路帧（左右各一只眼）  [3552x3840，每眼 1776x3840]` |
| **三个窗口在两眼画面里的位置和按布局算出的投影一致** | `[initial] 三个窗口在两眼画面里的位置和按布局算出的投影一致  [t*=173.19 s（屏上是 Monado 的第 9 帧，合成于 156.01–173.21 s，截屏在 194.28–196.26 s），头部偏航 22.8°；全部符合]` |
| 这项检查能判错 | `[initial] 反向用例：把终端和文件管理器的参考截图对调，投影检查判失败`、`…布局里把浏览器右移 10 厘米（画面没动），投影检查判失败`、`…布局里把文件管理器放大到 1.25 倍（画面没动），投影检查判失败` |
| 头部位姿的时间基准和轨迹公式是对的 | `psl-spaced 记下的头部位姿都在合成轨迹上  [12172 帧，最大偏差 0.2 mm…]` |
| 房间系是 STAGE，头显驱动是 `pico_swan`，链路模式是 bypass | `房间系用的是 OpenXR 的 STAGE 空间`、`Monado 用的头显驱动是 pico_swan`、`链路模式是 bypass` |

### 3.2 用脚本化的输入移动和缩放两个窗口，另一个不动

输入是宿主经 QMP 按在 QEMU 虚拟键盘上的键：Super+Tab 切焦点，Super+右两次、Super+等号作用在终端上，
Super+上、Super+减号作用在文件管理器上，中间往终端里打了一行 `echo psl-desktop-ok`。像素尺寸没有键位，用命令改。

| 验证了什么 | 日志里的行 |
|---|---|
| 终端到了新位置、变大了 | `[moved] 窗口 terminal 到了新位置：沿自己的方向滑动 (0.2, 0, 0) 米，宽度 ×1.25  [之前 pos=-0.420,1.200,-1.500 宽 0.700 m…；之后 pos=-0.227,1.200,-1.554 宽 0.875 m…]` |
| 文件管理器到了新位置、变小了、像素尺寸改了 | `[moved] 窗口 files 到了新位置：沿自己的方向滑动 (0, 0.1, 0) 米，宽度 ×0.8`、`[moved] 文件管理器的像素尺寸改成了 1200x700（虚拟输出和抓到的画面都是）` |
| 浏览器没有动 | `[moved] 浏览器没有动  [pos=0.000,1.800,-1.600 宽 0.900 m 1280x800]` |
| 键盘输入到了有焦点的应用 | `[moved] 键盘输入到了终端：终端的画面多了文字  [0.08% 的采样点变了]` |
| **截屏里三个窗口在新布局的位置上** | `[moved] 三个窗口在两眼画面里的位置和按布局算出的投影一致  [t*=310.05 s（屏上是 Monado 的第 15 帧…），头部偏航 -21.6°；全部符合]` |
| 截屏确实不是旧布局 | `[moved] 反向用例：用移动之前的布局去对移动之后的截屏，投影检查判失败（窗口确实换了位置）` |
| 固定 | `固定（pin）之后，移动和缩放浏览器被拒绝  [pin-set=OK slide-while-pinned=ERR window browser is pinned…]`、`固定之后浏览器的位姿和宽度没有变，布局里记着 pinned` |

### 3.3 重启会话后布局恢复

重启的是合成器的系统单元（`systemctl restart psl-compositor.service`）：sway、Monado、`psl-spaced` 和三个应用全部重来。

| 验证了什么 | 日志里的行 |
|---|---|
| 旧的进程都退出了，应用是新起的 | `重启会话时旧的合成器、psl-spaced 和三个应用都退出了`、`[restored] 三个应用是重启后新起的进程  [之前 1043,1252,1323，之后 3495,3697,3765]` |
| 布局文件没有变，重启后从它恢复 | `重启会话前后，布局文件逐字相同  [3 个窗口]`、`重启后 psl-spaced 从布局文件恢复  […layout_source=file]` |
| 每个窗口的位姿、宽度、像素尺寸、固定状态和重启前一致 | `[restored] 重启后三个窗口的位姿、宽度、像素尺寸、固定状态都和重启前一致  [browser … pinned；terminal pos=-0.227,1.200,-1.554 宽 0.875 m 1024x768；files pos=0.420,1.300,-1.500 宽 0.560 m 1200x700]` |
| **截屏里三个窗口在恢复出来的位置上** | `[restored] 重启后三个窗口在两眼画面里的位置和恢复出来的布局一致  [t*=459.88 s（屏上是 Monado 的第 11 帧…），头部偏航 -6.0°；全部符合]` |

### 3.4 反向用例

| 用例 | 日志里的行 |
|---|---|
| 布局文件不存在 → 默认布局 | `反向用例：布局文件不存在时 psl-spaced 用默认布局  […layout_source=default]`、`[initial] 三个窗口的位姿和宽度 = 默认布局文件里写的` |
| 布局文件损坏 → 默认布局，并说明原因 | `反向用例：布局文件损坏时 psl-spaced 用默认布局并说明原因  […layout file malformed, 3 windows from the default layout]`、`布局文件损坏之后三个窗口回到默认布局的位置` |
| 窗口没有出现 → 断言失败 | `反向用例：文件管理器被关掉之后，“三个应用的窗口都在”这项检查判失败，缺的正是它  [检查器报告缺 ['files']]`、`反向用例：用关掉之前的参考截图对这张截屏，文件管理器的位置对不上，另外两个窗口仍然对得上` |
| 检查器对错误画面的分辨力 | §3.1、§3.2 里的四条反向用例，以及检查器自测的 11 条 |

### 3.5 两条上屏路径

| 路径 | 日志里的行 |
|---|---|
| 窗口上屏 | `上屏方式是 window  [XRT_COMPOSITOR_FORCE_WAYLAND=1 PSL_XR_PATH_RESOLVED=window]` |
| DRM 租约 | `上屏方式是 lease  [XRT_COMPOSITOR_FORCE_WAYLAND_DIRECT_DUMB=1 PSL_XR_PATH_RESOLVED=lease PSL_LEASE_SCANOUT_RESOLVED=dumb]`、`合成器把头显连接器租给了 Monado` |

DRM 租约路径一开始是不通的：Monado 在运行中创建交换链时崩溃（§6.1）。`psl-spaced` 改成会话开始时就把交换链建好之后，
这条路径和窗口上屏通过了同样的检查。Monado 的问题还在，只是不再触发。

### 3.6 速度（只是记录，不是结论）

QEMU 里 `psl-spaced` 一轮提交约 1.2 万帧，Monado 只合成了 40 多帧。没有图层时 Monado 一秒左右出一帧，有三个窗口的图层时
一帧要十几秒到 39 秒。一个场景从开机到关机约 9 到 10 分钟。这些数字只说明软件渲染很慢，不说明真机上的任何事。

### 3.7 过程中修掉的问题

| 问题 | 怎么发现的 | 怎么改的 |
|---|---|---|
| 截屏截到的是改动之前的画面 | QEMU 第一轮：文件管理器的图层不在截屏里 | 截屏前等 Monado 在改动之后又合成出 3 帧（按帧号标记带的日志数），不只数客户端的帧 |
| 全黑的参考截图让投影检查空过 | 容器里两个应用没起来，检查却通过了 | 和黑底分不开的点不参与比对，可比的点不够就判失败 |
| 窗口缩得很小时内部采样点误报 | 容器里文件管理器缩到 0.56 米宽、1200 像素 | 参考截图的均匀性按屏上的缩小倍数在更大的一片上看 |
| DRM 租约路径上 Monado 崩溃 | QEMU 的 desktop-lease 场景 | 交换链在会话开始时按上限尺寸建好（§4、§6.1） |
| 基础镜像一变就不能构建 | compositor 的测试 rootfs 中途换了包集合，rootfs 没有重建，测的还是旧包 | 只在锁定的包和基础镜像里已装的版本冲突时拒绝构建 |
| 重启后过早判定“窗口就绪” | 租约场景里重启后只记到两个应用的进程号 | 先等应用单元变成 active，再看窗口 |

## 3A. 第二阶段的验证结果

2026-12-12，`tools/workspace.py run desktop/run-all.sh` 一次跑完，10 步全部通过，用时 2730 秒。汇总在构建副本的
`desktop/logs/run-all.summary`。被测的是 `psl-desktop 0.1.0-2`（sha256 `5acbc4ce…`）和 `psl-desktop-tests 0.1.0-1`（`05987513…`）。
基础镜像是 `compositor/` 当时的测试 rootfs（`8d316ec3…`，里面是 `monado-pico 25.1.0-11`、`psl-compositor 0.1.0-5`、`psl-copro-sim 0.1.0-3`），
叠上去之后 319 个包，比基础镜像多 57 个。

| 步骤 | 判定日志（构建副本的 `desktop/logs/`） | 结果 |
|---|---|---|
| 静态检查 | `static-checks.log` | PASS。23 个脚本语法，其余同第一阶段 |
| 检查器自测 | `checker-selftest.log` | PASS，14 项 |
| 软件包 | `pkg-build.log` | PASS。`check()` 里布局文件的规则是 14 项（多了平面锚点的 3 项） |
| rootfs | `rootfs-build.log` | PASS |
| 录制 | `make-recordings.log` | PASS。`psl-sim validate` 通过 |
| 容器回归（第一阶段的） | `check-container.log` | PASS，76 项通过、0 项失败 |
| 容器回放 | `check-container-replay.log` | PASS，101 项通过、0 项失败。不是验收用的结果 |
| QEMU：desktop-window（第一阶段的） | `check-desktop-window.log` | PASS，80 项通过、0 项失败 |
| QEMU：desktop-lease（第一阶段的） | `check-desktop-lease.log` | PASS，81 项通过、0 项失败 |
| **QEMU：desktop-replay**（回放，窗口上屏） | `check-desktop-replay.log` | **PASS，102 项通过、0 项失败** |

第一阶段的三个场景（容器回归、desktop-window、desktop-lease）用第二阶段的包重跑了，检查项和第一阶段相同。

下面每一项后面是 `desktop-replay`（QEMU）判定日志里对应的那一行，去掉了行首的 `PASS`。`container-replay` 里有同样的行。
回放的录制是 `desk-drag`：432 帧，72 Hz，轨迹见 [tests/scenarios/README.md](tests/scenarios/README.md)。

### 3A.1 头部位姿来自录制

| 验证了什么 | 日志里的行 |
|---|---|
| 回放的是这段录制，输入都接上了 | `客体回放的就是这段录制（清单相同）  [432 帧，帧间隔 13888889 ns…]`、`psl-spaced 接上了驱动的帧时钟，注视、手、手柄三种输入都有，房间文件里的平面都读到了  [space sim_clock=on input=gaze,hands,controllers focused=1 planes=11…]` |
| 每一帧的头部位姿是录制里同一帧的 | `psl-spaced 每一帧用的头部位姿 = 录制里同一帧的头部位姿  [帧日志覆盖录制的 432 / 432 帧，最大偏差 5.15e-07（米或四元数分量）]` |
| 一帧走一步 | `回放开始后每出一帧录制前进一帧：不跳帧，不重复` |
| **回放前的画面，按录制第 1 帧的头部位姿投影** | `[r1-before] 回放前：四个窗口在两眼画面里的位置 = 用录制第 1 帧的头部位姿和房间文件里的平面算出的投影  [头部 0.000,1.620,0.600 偏航 0.0°，4 个窗口；全部符合]` |
| **回放后的画面，按录制最后一帧的头部位姿投影** | `[r1-after] 回放后：窗口在两眼画面里的位置 = 用录制最后一帧的头部位姿和回放后的布局算出的投影  [头部 0.000,1.620,0.600 偏航 -6.0°，4 个窗口；全部符合]` |
| 用的确实是最后一帧的头部位姿 | `[r1-after] 反向用例：换成录制第 1 帧的头部位姿（头还没转），投影检查判失败` |

### 3A.2 注视和手、手柄

| 验证了什么 | 日志里的行 |
|---|---|
| 预期是什么 | `按规则在录制的真值上算出的预期：右手抓终端，右手柄抓文件管理器，四次按键；对着固定住的浏览器捏合不算抓取  [预期 103 条：{'gaze_enter': 3, 'gaze_leave': 2, 'grab': 2, 'window_move': 90, 'release': 2, 'key': 4}；被固定挡下的抓取 1 次]` |
| **`psl-spaced` 报的事件和预期逐条一致** | `psl-spaced 写的窗口事件 = 预期事件（条数、顺序、帧号、类型、对象、执行器、按键相同；位姿在容差内）  [103 条；位置最大差 2.14e-07 米，四元数最大差 3.83e-09]` |
| **窗口在按轨迹算出的位置上** | `回放结束时每个窗口的位姿 = 按轨迹算出的位姿  [terminal pos=-0.300,1.280,-1.580 宽 0.700 m 1024x768；files pos=0.727,1.340,-1.528 宽 0.700 m 1024x768]`、`终端平移的量 = 轨迹脚本里右手移动的量 (+0.12, +0.08, −0.08) 米，朝向没变`、`文件管理器跟着右手柄平移并转动了`、`固定住的浏览器没有动` |
| **截屏和布局文件一致** | `布局文件里记的 = 回放结束时的窗口表（放下窗口时存盘）；贴墙的窗口记成 anchor=plane:wall.front`，以及上面 `[r1-after]` 的投影检查 |
| 截屏确实不是回放前的布局 | `[r1-after] 反向用例：用回放前的布局去对回放后的截屏，投影检查判失败（窗口确实被拖走了）` |
| **同一段录制回放两次，窗口事件逐行相同** | `同一段录制回放两次，窗口事件逐行相同  [105 行和 105 行]`、`两次回放之后的布局文件逐字相同` |
| **改动轨迹后比较失败** | `反向用例：回放改动过的轨迹，窗口事件和第一次回放不同`、`反向用例：改动过的轨迹回放出来的事件去和原轨迹的预期事件比，比较判失败`、`[r1-after] 反向用例：用改动过的轨迹（右手多移 5 厘米）算出的窗口位置去对这张截屏，投影检查判失败` |
| 第二份实现不是只对一段轨迹成立 | `改动过的轨迹回放出来的事件 = 按改动过的轨迹算出的预期事件  [103 条；位置最大差 2.14e-07 米]` |

另外有一条不在检查项里的观察：这一轮里 QEMU 的两次回放和容器的两次回放，四个事件文件的 SHA-256 相同（`9f552e82…`）；
两边回放改动过的轨迹得到的事件文件也相同（`a6b2491f…`）。QEMU 里是完整的系统和软件渲染，一帧比容器里慢得多。

### 3A.3 事件流和贴墙的窗口

| 验证了什么 | 日志里的行 |
|---|---|
| 事件流的格式 | `events 流：每行是一条 JSON，有 t、frame、type、object；t 是模拟时间 = (帧号 − 1) × 帧间隔，不倒退；object 是布局里的窗口标识  [105 条，类型 ['gaze_enter', 'gaze_leave', 'grab', 'key', 'release', 'window_move']]`、`回放开始前用命令摆布局产生的事件排在最前面，都记在第 1 帧上` |
| 窗口的锚点是房间文件里的平面 | `[r1-before] 浏览器的锚点是房间文件里的平面 wall.front，面内偏移 (0, 0.5)，离墙面 1 厘米，已固定` |
| 画面里它确实在墙上 | `[r1-before]` 的投影检查，以及 `反向用例：把浏览器当成还在默认位置（没有贴到墙上），投影检查判失败`、`反向用例：把房间文件里的前墙推远 30 厘米，投影检查判失败` |
| 重启后锚点恢复 | `重启后三个窗口的位姿、锚点（浏览器仍是 plane:wall.front）、固定状态都恢复了`、`[restored] 重启后（录制回到第 1 帧）三个窗口在两眼画面里的位置 = 恢复出来的布局的投影` |

### 3A.4 启动器和虚拟键盘

| 验证了什么 | 日志里的行 |
|---|---|
| 启动一个应用，新窗口进入布局 | `启动器：psl-desktopctl launch terminal 开出新窗口 terminal-2，它有自己的虚拟显示器并进了布局`、`启动器：新窗口写进了布局文件` |
| 菜单 | `启动器：psl-desktopctl launcher 打开了菜单窗口（app_id psl-launcher）`、`启动器：在菜单里按数字键 3，启动了列表里的第三项（calendar），新窗口 calendar-2 进了布局`、`启动器：选完之后菜单窗口自己关掉了`。QEMU 里菜单是用虚拟键盘的 Super+空格打开的，数字键也是从那里按的 |
| 新窗口的位置 | `启动器：新窗口出现在头的正前方 1.2 米、比头低 0.1 米、面朝头（头部位姿是录制最后一帧的）  [pos=0.125,1.520,-0.593 宽 0.500 m 800x600，预期位置 0.125,1.520,-0.593]` |
| 画面 | `[launch] 启动器开出的窗口和原有的窗口都在两眼画面里按布局算出的位置上  [头部 0.000,1.620,0.600 偏航 -6.0°，6 个窗口；全部符合]` |
| 键盘面板在画面里 | `[r1-before] 虚拟键盘的面板在显示（psl-spaced 自己画的，640x240）`、`[r1-before] 面板上是 4 行 10 列的按键，上面有字`，面板也在 `[r1-before]`、`[r1-after]`、`[launch]` 的投影检查里 |
| **虚拟键盘能往当前窗口里输入** | `虚拟键盘：回放里左手柄的射线依次点了 p、s、l、回车，终端里的 cat 收到的正是 psl 加换行`、`虚拟键盘：用命令按 o、k、回车，同样打进了有键盘焦点的终端（文件里多了一行 ok）` |
| 收起 | `虚拟键盘收起后不再显示（窗口表里标着 hidden）` |

### 3A.5 共用显示器和 DPU 链路模式

| 验证了什么 | 日志里的行 |
|---|---|
| 一个虚拟显示器上两个应用 | `共用显示器：psl-desktopctl launch calendar --on terminal-2 之后，terminal-2 的虚拟显示器上有两个应用窗口`、`共用显示器：没有多出新的空间窗口`、`共用显示器：这个显示器的右半边现在是第二个应用的画面（和启动前不同）` |
| 画面 | `[shared] 共用显示器：两个应用平铺在同一个空间窗口里，窗口仍在按布局算出的位置上` |
| DPU 模式的链路帧 | `[dpu] 链路模式是 dpu，眼图旋转是 right（compositor 的 hmd-dpu 配置）`、`[dpu] 链路帧是 4160x2176，每只眼的视口 2080x2176，眼图自己是 2176x2080` |
| **DPU 模式下三个窗口的位置** | `[dpu] DPU 模式：三个窗口在链路帧里的位置 = 按布局投影到眼图、再顺时针转 90° 放进视口算出的位置  [头部 0.000,1.620,0.600 偏航 0.0°，3 个窗口；全部符合]` |
| 这项检查能判错 | `[dpu] 反向用例：不考虑眼图的旋转，投影检查判失败`、`[dpu] 反向用例：左右眼对调，投影检查判失败` |

### 3A.6 过程中修掉的问题

| 问题 | 怎么发现的 | 怎么改的 |
|---|---|---|
| 启动器开的终端跑到了原终端的显示器上 | 容器里 `launch terminal` 等不到新窗口 | sway 的 `for_window [app_id=…]` 是不带锚的正则，`psl-terminal` 匹配了 `psl-terminal-2-…`。会话脚本里的规则改成 `^…$` |
| 手指捏合时多出 `window_move` 事件 | 容器里实际事件比预期多 9 条 | 拇指尖和食指尖的中点在真值里不动，单精度的观察值有 10⁻⁸ 米的抖动。“动了”的门槛从 10⁻⁹ 改成 10⁻⁶ |
| 虚拟键盘的第一个键丢失 | 容器里 `psl` 只收到 `sl`；早先用 `wtype` 时丢得更多 | 量了丢键的条件（docs/03 第 7 节）。改成一个一直在的虚拟键盘，建好后等 200 毫秒，每串按键先发一个不产生字符的键 |
| 从 Super+空格打开的菜单窗口落到了别的窗口的显示器上 | QEMU 里按了数字键没有反应，窗口树里菜单在 terminal-2 的显示器上 | sway 的 `exec` 给子进程的启动令牌让新窗口回到按键时的工作区。启动应用前去掉 `XDG_ACTIVATION_TOKEN`，绑定写成 `exec --no-startup-id` |
| 合成器重启后，上一次会话里启动器开的窗口又出现在布局里 | QEMU 里第二次回放后的布局文件多了两个窗口（容器里停会话的顺序不同，没有出现） | `psl-spaced` 重启时只接回布局里有的窗口；会话启动时先摘掉输出已经不在的窗口 |
| `top` 让截屏等不到稳定 | 容器里启动器那一步要 80 秒 | 测试改用画面不变的 `calendar` |

## 3B. 第三阶段的验证结果

2026-12-12，`tools/workspace.py run desktop/run-all.sh` 的 14 步里前 13 步在同一轮里通过，各步用时合计 3698 秒。那一轮在最后一步 `qemu-mr-lease` 运行中被中断，没有写出总结行，`desktop/logs/run-all.summary` 里只有前 13 步。
最后一步随后用 `STEPS="qemu-mr-lease"` 单独重跑通过，用时 291 秒，汇总在 `desktop/logs/run-all.partial.summary`。所以 14 步都有通过的记录，但不是同一轮。被测的是 `psl-desktop 0.1.0-3`（sha256 `07d3086f…`）和 `psl-desktop-tests 0.1.0-1`（`05987513…`）。
基础镜像是 `compositor/` 当时的测试 rootfs（`dcf86e81…`，里面是 `monado-pico 25.1.0-12`、`psl-compositor 0.1.0-5`、`psl-copro-sim 0.1.0-3`），
叠上去之后 320 个包，比基础镜像多 58 个（比第二阶段多一个 `mako 1.11.0-1`）。

| 步骤 | 判定日志（构建副本的 `desktop/logs/`） | 结果 |
|---|---|---|
| 静态检查 | `static-checks.log` | PASS。27 个脚本语法，其余同前 |
| 检查器自测 | `checker-selftest.log` | PASS，24 项（原来的 14 项加 MR 的 10 项） |
| 软件包 | `pkg-build.log` | PASS。`check()` 里布局文件的规则 14 项，设置的读写规则 39 项 |
| rootfs | `rootfs-build.log` | PASS |
| 录制 | `make-recordings.log` | PASS |
| 容器回归（第一阶段的） | `check-container.log` | PASS，76 项通过、0 项失败 |
| 容器回放 | `check-container-replay.log` | PASS，163 项通过、0 项失败。不是验收用的结果 |
| 容器 MR 桌面 | `check-container-mr.log` | PASS，42 项通过、0 项失败。不是验收用的结果 |
| QEMU：desktop-window（第一阶段的） | `check-desktop-window.log` | PASS，80 项通过、0 项失败 |
| QEMU：desktop-lease（第一阶段的） | `check-desktop-lease.log` | PASS，81 项通过、0 项失败 |
| QEMU：desktop-replay（回放，窗口上屏） | `check-desktop-replay.log` | PASS，165 项通过、0 项失败 |
| **QEMU：desktop-replay-lease**（回放，DRM 租约） | `check-desktop-replay-lease.log` | **PASS，167 项通过、0 项失败** |
| **QEMU：desktop-mr**（MR 桌面，窗口上屏） | `check-desktop-mr.log` | **PASS，39 项通过、0 项失败** |
| **QEMU：desktop-mr-lease**（MR 桌面，DRM 租约） | `check-desktop-mr-lease.log` | **PASS，40 项通过、0 项失败** |

原有的十步都在：第一阶段的三个场景（容器回归、desktop-window、desktop-lease）检查项和以前相同，项数没有变（76、80、81）。
容器回放和 desktop-replay 的原有检查项一条没有删、判据没有改，后面加了第三阶段的检查项（从 101、102 项变成 163、165 项）。
和第二阶段相比，这一轮里所有会话都多了一个 mako 进程和一个画通知的虚拟显示器（没有通知时它不进窗口表），
应用单元对 `psl-desktop.service` 的依赖从 `Requires=` 改成了 `Wants=`（§3B.8）。

下面每一项后面是判定日志里对应的那一行，去掉了行首的 `PASS`。

### 3B.1 回放场景走 DRM 租约（`check-desktop-replay-lease.log`）

步骤和检查项与 `desktop-replay` 完全相同（同一个客体脚本 `tests/guest/replay.sh`），只是内核命令行让头显连接器带 `non-desktop`，
并且给 `monado-service` 设了 `PSL_VK_CMD_WAIT_ATTEMPTS=1800`。§3A 里列的每一行在这份日志里都有。和路径有关的几行：

| 验证了什么 | 日志里的行 |
|---|---|
| 走的是租约 | `上屏方式是 lease（DRM 租约），回放时的链路模式是 bypass`、`合成器把头显连接器租给了 Monado` |
| 放宽了等待 | `测试环境给 monado-service 放宽了交换链创建里的等待（软件渲染下一帧比默认的 10 秒长）  [PSL_VK_CMD_WAIT_ATTEMPTS=1800]` |
| **运行中创建交换链在租约上是通的** | `运行中（已经在出帧之后）新建的交换链都成功了：虚拟键盘、启动器开的窗口、设置的菜单、通知的面板；psl-spaced 没有重启  [出帧之后新建 7 条：keyboard terminal-2 launcher calendar-2 note-2 settings notifications]`、`这个会话里 Monado 没有报交换链创建超时` |
| 事件流和窗口上屏时一样 | `psl-spaced 写的窗口事件 = 预期事件…  [103 条…]`、`同一段录制回放两次，窗口事件逐行相同` |
| 启动器和虚拟键盘（第二阶段在租约上没有试的） | `启动器：psl-desktopctl launch terminal 开出新窗口 terminal-2…`、`虚拟键盘：回放里左手柄的射线依次点了 p、s、l、回车…` 等，和 §3A.4 相同 |
| DPU 链路帧在租约上 | `[dpu] DPU 模式：三个窗口在链路帧里的位置 = 按布局投影到眼图、再顺时针转 90° 放进视口算出的位置` |


### 3B.2 MR 桌面（`check-desktop-mr.log`、`check-desktop-mr-lease.log`）

`PROFILE=hmd-bypass-mr`。两个场景的检查项相同，下面引的是 `desktop-mr` 的。头停在录制的第 1 帧。

| 验证了什么 | 日志里的行 |
|---|---|
| `psl-spaced` 用的是 Alpha 混合模式 | `运行时报告的环境混合模式里 Alpha 混合排第一，psl-spaced 没有指定就用了它  [display blend=alpha offered=alpha,opaque]`、`psl-spaced 每一帧都是用 Alpha 混合模式提交的` |
| 链路帧是双倍宽 | `[mr] 截屏的尺寸 = 双倍宽的链路帧（左半是画面，右半是 Alpha 图）  [7104x3840，左半每眼 1776x3840]` |
| 三个应用都在 | `[mr] 输出 … 上的窗口是 browser（app_id netsurf-gtk3）` 等，和 §3.1 相同的 12 行 |
| **窗口所在位置左半是窗口画面，位置和投影一致** | `[mr] 左半：四个窗口的位置 = 按布局和录制第 1 帧的头部位姿算出的投影，窗口里是窗口的画面，窗口外圈是黑的  […4 个窗口；全部符合]` |
| **窗口处右半 Alpha 255；窗口之外左半 0、右半 0** | `[mr] 右半：窗口所在的位置 Alpha 是 255；窗口之外 Alpha 是 0，左半也是 0  [窗口里 4010 / 4010 个点的 Alpha 是 255；窗口之外 48650 / 48650 个点的 Alpha 是 0，48650 / 48650 个点的左半是 0（网格 16 像素，离窗口边 6 像素以内不比）]` |
| 这项检查能判错 | `[mr] 反向用例：布局里把浏览器右移 10 厘米（画面没动），Alpha 图的检查判失败`、`…布局里去掉文件管理器（画面里它还在），Alpha 图的检查判失败`、`…把截屏的两个半边对调，Alpha 图的检查判失败`、`…把截屏的两个半边对调，左半的投影检查判失败` |
| 移动和缩放之后 Alpha 图跟着走 | `[mr-moved] 终端沿自己的方向右移了 20 厘米，文件管理器缩到 0.8 倍`、`[mr-moved] 左半：窗口在新布局的位置上`、`[mr-moved] 右半：Alpha 图跟着窗口走（新位置上是 255，窗口之外是 0）`、`[mr-moved] 反向用例：用移动之前的布局去对移动之后的截屏，Alpha 图的检查判失败（窗口原来的地方现在是透明的）` |
| 路径 | `上屏方式是 window`；租约的那份里是 `上屏方式是 lease（DRM 租约）`、`合成器把头显连接器租给了 Monado` |

容器里（`check-container-mr.log`）另外真的跑了一次不透明模式作反向用例，QEMU 里没有跑这一步：
`[mr-opaque] 反向用例：psl-spaced 用不透明模式提交时，窗口之外的 Alpha 不是 0，Alpha 图的检查判失败`、
`[mr-opaque] 这时整幅的 Alpha 都是 255（窗口之外的左半仍然是 0）：背景不透明`。

这里验证的是合成器输出的链路帧。和相机画面混合之后是什么样，不在这里。

### 3B.3 回放进行中的画面（`check-desktop-replay.log`，租约的那份里有同样的行）

| 验证了什么 | 日志里的行 |
|---|---|
| 停住不打乱回放 | `回放开始前告诉 psl-spaced 在第 95 帧和第 221 帧停住，两次都放行了`、`停住不打乱回放：录制的每一帧仍然只处理一次、不跳帧；停住期间帧号不动，psl-spaced 照常提交画面`，以及原有的 `同一段录制回放两次，窗口事件逐行相同`（带停住的这次和不停住的第一次比） |
| 第 95 帧：手拖着终端的中途 | `[r2-hold-95] 截屏的时候回放停在第 95 帧`、`…按规则算到第 95 帧：右手正拖着窗口 terminal，窗口在拖动的中途  [拿着它的是 ('terminal', 'hand_right')；离拖动前 0.079 米，离拖动结束时 0.086 米]`、`…psl-spaced 的窗口表里每个窗口的位姿 = 按轨迹算到第 95 帧的位姿` |
| **第 95 帧的画面** | `[r2-hold-95] 回放停在第 95 帧：窗口在两眼画面里的位置 = 用录制第 95 帧的头部位姿和按轨迹算到这一帧的窗口位姿算出的投影  [头部 0.000,1.620,0.600 偏航 0.0°，4 个窗口；全部符合]` |
| 第 221 帧：手柄拖着文件管理器、头转到一半 | `[r2-hold-221] 按规则算到第 221 帧：右手柄正拖着窗口 files，窗口在拖动的中途  […离拖动前 0.163 米，离拖动结束时 0.176 米]`、`[r2-hold-221] 这一帧头正转到一半  [偏航：第 1 帧 0.0°，第 221 帧 -2.9°，最后一帧 -6.0°]` |
| **第 221 帧的画面** | `[r2-hold-221] 回放停在第 221 帧：窗口在两眼画面里的位置 = 用录制第 221 帧的头部位姿和按轨迹算到这一帧的窗口位姿算出的投影  [头部 0.000,1.620,0.600 偏航 -2.9°，4 个窗口；全部符合]` |
| 这项检查能判错 | 两帧各有 `反向用例：把 … 当成还在拖动之前的位置，投影检查判失败`、`反向用例：把 … 当成已经在拖动结束时的位置，投影检查判失败`；第 221 帧另有 `反向用例：换成录制第 1 帧的头部位姿（头还没转），投影检查判失败`、`反向用例：换成录制最后一帧的头部位姿（头已经转完），投影检查判失败` |

### 3B.4 设置（`check-desktop-replay.log`）

| 验证了什么 | 日志里的行 |
|---|---|
| 能改、能拒绝 | `设置：psl-desktopctl settings 把新窗口的距离改成 0.9 米、宽度改成 0.4 米，往启动器的列表里加了一项 note`、`反向用例：距离设成 99 米、设一个没有的键，都被拒绝` |
| **改了之后起作用** | `设置：加进列表的 note 能启动，新窗口 note-2 进了布局`、`设置起作用：新窗口出现在头的正前方 0.9 米（不是默认的 1.2 米），宽 0.4 米（不是列表里写的 0.5 米）  [pos=0.094,1.520,-0.295 宽 0.400 m 640x400，预期位置 0.094,1.520,-0.295]`、`反向用例：它不在默认距离 1.2 米的位置上` |
| 菜单 | `设置的菜单：psl-desktopctl settings menu 打开了菜单窗口（app_id psl-settings）`、`设置的菜单：按数字键 1，距离换到下一档（0.90 → 1.20），另一项没有动`、`[extras] 设置的菜单按 q 之后关掉了`。QEMU 里菜单是用虚拟键盘的 Super+逗号打开的，数字键和 q 也是从那里按的 |
| **持久化** | `设置写在用户的配置目录里：settings 里是这两个键，launcher.conf 里有加的那一项`、`重启会话后设置还在：列出来的和重启前逐字相同` |

### 3B.5 通知（`check-desktop-replay.log`）

| 验证了什么 | 日志里的行 |
|---|---|
| 平时没有面板 | `通知：没有通知的时候，空间里没有通知的面板` |
| 通知到了守护进程 | `通知：notify-send 发的一条通知到了通知守护进程（mako 报告现在有 1 条，标题和正文相同）` |
| **面板出现在空间里** | `[extras] 通知的面板在显示：窗口 notifications 对应画通知的那个虚拟显示器，跟着头走（anchor=head）  [输出 HEADLESS-…，pos=0.380,0.330,-1.000 宽 0.360 m 480x160]`、`[extras] 画通知的显示器上是 mako 画的一条通知：配置里的底色上有白色的字` |
| **画面** | `[extras] 通知的面板、设置里加的应用的窗口和原有的窗口，都在两眼画面里按布局算出的位置上  [头部 0.000,1.620,0.600 偏航 -6.0°，7 个窗口；全部符合]` |
| 这项检查能判错 | `[extras] 反向用例：把通知的面板当成偏左 10 厘米，投影检查判失败`、`[extras] 反向用例：把面板的位姿当成房间系里的（不是相对头的），投影检查判失败` |
| 通知没了面板收起 | `通知：关掉这条通知（makoctl dismiss）之后，面板不再显示`、`通知的面板的位置记在布局文件里` |

### 3B.6 `psl-spaced` 出错退出之后（`check-desktop-replay.log`，租约的那份里有同样的行）

在 DPU 的那个会话里杀掉 `psl-spaced`（`SIGKILL`）。

| 验证了什么 | 日志里的行 |
|---|---|
| systemd 把它重新拉起，一次 | `psl-spaced 被杀掉（SIGKILL）之后又起来了，是一个新的进程`、`它是 systemd 按 Restart=on-failure 重新拉起的，只拉了一次  [psl-desktop.service 的重启次数 0 → 1]` |
| 应用和 Monado 不受影响 | `三个应用没有跟着重启（进程号不变）`、`Monado 没有重启` |
| **窗口接回来了** | `[dpu-recovered] 重新起来的 psl-spaced 把三个窗口接回了原来的虚拟显示器，位姿和之前一样`、`[dpu-recovered] psl-spaced 重新起来之后，三个窗口又在链路帧里按布局算出的位置上`、`[dpu-recovered] 反向用例：布局里把终端右移 10 厘米，投影检查判失败` |

### 3B.7 速度（只是记录，不是结论）

各 QEMU 场景整步的用时（含启动和按条件等待）：desktop-window 565 秒，desktop-lease 456 秒，desktop-replay 1125 秒，desktop-replay-lease 1044 秒，desktop-mr 251 秒，desktop-mr-lease 291 秒。前五个是同一轮里的数字，当时机器上别的会话也在跑 QEMU；最后一个是机器空闲时单独跑的。每帧的耗时这一阶段没有单独量。

### 3B.8 过程中修掉的问题

新加的四个 QEMU 场景和容器场景第一次跑就通过了，没有为了通过改过判据。过程中改掉的问题只有一个是测试报出来的：

| 问题 | 怎么发现的 | 怎么改的 |
|---|---|---|
| `psl-spaced` 出错重启时三个应用也跟着重启 | 租约场景最后的观察步骤（§3B.1）：不放宽等待时新开窗口，`psl-spaced` 退出重启，三个应用的进程号全变了。应用单元对 `psl-desktop.service` 写的是 `Requires=`，systemd 重启后者时把前者也重启了。这和单元文件里写的本意（窗口接着用）相反，第一、二阶段没有测到 | `psl-desktop-apps.service` 改成 `Wants=`，并加了 §3B.6 的检查（杀掉 `psl-spaced`，应用的进程号不变）。那一次观察的判定日志另存为 `check-desktop-replay-lease.requires-run.log` |

另外两处是写代码时看出来改的，没有等测试报，也没有专门的检查项：

| 改动 | 原因 |
|---|---|
| `detach` 之后窗口要等抓到新的一帧才再显示 | 通知的面板每次都是 `attach`、`detach`。不改的话第二条通知刚出现的一瞬间显示的是上一条的画面 |
| 通知的钩子不把“`attach` 等不到回答”当成失败 | 第一次显示通知时 `psl-spaced` 要建交换链，运行时正忙时回答会晚。钩子要是这时退出，面板就没有人收起了 |

## 4. 已知限制

旧规则的。空间外壳自己的限制在 §9.5。

| 限制 | 说明 |
|---|---|
| 一个虚拟输出上的窗口由 sway 平铺 | 应用自己再开的顶层窗口（对话框、第二个窗口）和主窗口挤在同一个输出上。第二阶段的“共用显示器”用的就是这个行为，没有做浮动窗口和窗口装饰 |
| 注视和射线只能抓窗口、按虚拟键盘 | 落点没有画出来，也没有转成窗口里的指针事件。点网页上的链接、选文件还得用鼠标 |
| 手拖动窗口是平移，不转 | 手的朝向没有用。手柄拖动时窗口跟着手柄转 |
| 回放进行中的画面只查了两帧 | Monado 的合成器不是帧时钟的拥有者，它出一帧时录制走到哪里不确定。要查中途的一帧，得让回放停在那一帧上（docs/04 第 3 节）。停住期间合成器重复画同一帧，所以这仍然不是运动中的画面 |
| MR 桌面里的窗口只有不透明一种 | 背景全透明，窗口是不透明的矩形。没有半透明的窗口、圆角、阴影。没有在 DPU 加 MR（带 DFS）的配置下跑过 |
| 通知的面板 | 整个 480×160 的虚拟显示器都显示出来，通知的框下面空着的部分是黑的。通知上的按钮点不了。面板最多晚 1 秒收起。办法绑在 mako 上（docs/04 第 4 节） |
| 设置只有三项 | 新窗口的距离、宽度、启动器的列表。菜单只能在几个固定的档位之间换（docs/04 第 5 节） |
| 启动器开的窗口重启后不自动重开 | 布局里留着位置，再启动同名的窗口时回到原位 |
| 虚拟键盘只有 40 个键 | 小写字母、数字、减号、空格、退格、回车。没有大写、符号、修饰键、输入法 |
| DPU 模式下输出的是普通图像 | 用的是 `compositor/` 的 `hmd-dpu` 配置。Vivian 要的 DFS 布局和帧内元数据是 `hmd-dpu-dfs`（实验格式），桌面没有在那个配置下跑过 |
| `psl-spaced` 占着 Monado 的主会话 | 它运行时别的 OpenXR 应用进不来。要共存得改用 `XR_EXTX_overlay` |
| 指针不认识空间 | 鼠标在 sway 的输出布局里移动，和窗口在空间里的位置无关 |
| 窗口内容多一次 CPU 拷贝 | 抓屏用共享内存。有 GPU 之后应当换成 dmabuf |
| 交换链预先按上限尺寸建好 | 每个窗口的交换链在会话开始时按 2048×1536 建好（比窗口实际的像素尺寸大，多占内存），窗口内容显示在它的一个子矩形里。像素尺寸超过这个上限，或者运行中新加一个布局里没有的窗口，才会在运行中新建交换链 |
| 慢的渲染路径上运行中开新窗口可能失败 | 运行中新建交换链在 Monado 默认的 10 秒等待里完不成时（软件渲染的租约路径、MR），`psl-spaced` 会退出，由 systemd 重新拉起，要开的那个窗口开不成。测试环境给 `monado-service` 设了 `PSL_VK_CMD_WAIT_ATTEMPTS` 避开。`psl-spaced` 没有做“失败后在进程里重试”（docs/04 第 1 节） |
| 恢复的只是布局 | 会话重启后应用是重新启动的。打开的页面、目录、终端里的内容不恢复 |
| 浏览器是 NetSurf | 它是独立的浏览器，但排版引擎不是主流的那几个，JavaScript 支持有限。它不能代表现代网页的兼容性 |
| 软件渲染的速度 | QEMU 里 Monado 合成一帧要十几秒（窗口上屏）到几十秒（DRM 租约），MR 的双倍宽帧要一分钟以上。这里只验证了画面正确，没有任何时序结论 |

## 5. 没有验证的和没有做的

旧规则的。空间外壳做了其中的窗口里的指针、双手缩放、窗口条、通知的列表和勿扰模式，见 §9。

没有验证（做了，但没有测试覆盖）：

| 项 | 状态 |
|---|---|
| `orient`、`turnby`、`moveby`、`width` 命令 | 实现了。`turnby` 只手工跑过，没有检查项。`move` 和 `face` 在回放场景里各用了一次（把新窗口挪开），结果进了投影检查 |
| `anchor` 命令（换锚点而窗口不动）和 `anchor=head` 的窗口 | 实现了，没有测试。贴墙用的是 `snap` 命令，那个测了 |
| 贴在墙以外的平面上（地面、天花板、家具的面） | 代码不区分，测试只贴了前墙 |
| 注视加捏合按虚拟键盘、`vkbd tap` | 实现了。测试里按键用的是手柄射线和 `vkbd key` |
| 左手抓窗口、左手柄抓窗口、两个执行器同时各抓一个 | 规则里有，测试的轨迹只用了右手和右手柄抓 |
| 追踪丢失时放下窗口 | 规则里有，测试的轨迹里没有丢失 |
| Super+K（虚拟键盘）、`psl-desktopctl close` 单独使用 | 绑定写了。`close` 只经启动器菜单关自己那一次间接跑到 |
| Super+PageUp / PageDown、Super+方括号、Super+F、Super+Shift+Tab | 绑定写了，测试只按了方向键左右和上、等号、减号、P、Tab、空格 |
| 鼠标滚轮缩放（Super+滚轮）、鼠标指针在窗口之间移动、点击 | 绑定写了。测试里没有鼠标设备 |
| Monado 中途退出之后 | `psl-spaced` 会跟着退出，由 systemd 重新拉起，再连上新的 Monado。`psl-spaced` 自己出错退出的情形第三阶段有了检查项（§3B.6）；Monado 退出的情形没有测 |
| 默认的 10 秒等待下运行中创建交换链 | 只有观察，没有检查项：它成不成取决于时机（§3B.1）。失败之后“`psl-spaced` 退出、被重新拉起、接回窗口”这一段有检查项（§3B.6，用杀进程代替失败）。真的失败一次之后再接着开窗口、连续失败时 systemd 的重启次数限制，都没有测 |
| `psl-spaced` 在别的时刻出错退出 | 只在窗口静止、回放没有开始的时候杀过一次。正拖着窗口、回放进行中、通知显示着的时候没有试 |
| MR 桌面里的回放、启动器、通知、设置 | 没有跑。MR 的两个场景只有默认的三个窗口加键盘面板，头停在录制的第 1 帧，操作只有用命令移动和缩放 |
| MR 桌面里窗口盖着窗口的地方 | 默认布局里窗口互不遮挡。检查器把“在任何一个窗口里”都算成 Alpha 255，没有专门摆一个互相遮挡的布局 |
| DPU 加 MR（`hmd-dpu-mr`） | 没有跑。那个配置带 DFS 压缩，检查器没有按分区换算窗口的位置 |
| 通知：多条同时来、通知过期（不是手动关掉）、守护进程中途退出 | 钩子里有处理，测试只发了一条、用 `makoctl dismiss` 关掉 |
| 通知的面板在头转动过程中的画面、把面板改成固定在房间里 | 只在一个头部位姿下看过画面。`anchor notifications room` 能用（和别的窗口同一条命令），没有测 |
| 设置：重新开机之后还在 | 只验证到重启图形会话。QEMU 的测试盘是只读快照 |
| 设置的菜单里的第 2 项（宽度）、`settings reset`、`settings launcher remove` 在会话里使用 | 读写规则在包的 `check()` 里测了（39 项）。会话里只用了 `set`、`launcher add` 和菜单的第 1 项 |
| `simclock hold` 在别的帧上、连续停很多次 | 测试停了两帧（95、221） |
| 按实时推进的录制 | 没有做。`psl-spaced` 只接按帧推进的帧时钟，后端不是按帧推进就拒绝 |
| 真实 GPU、真机 | 没有 |

没有做，以及原因：

| 项 | 原因 |
|---|---|
| 蓝牙外设（键盘、鼠标、手柄配对） | 没有硬件。QEMU 里没有蓝牙控制器的模型，真机的蓝牙芯片也还没有驱动。做一个假的配对界面没有意义 |
| Android 兼容层里的应用 | 阶段 A3 的 Android 容器没有图形栈：里面的应用出不了画面，没有东西可以放进空间。要等容器那边有了图形输出（比如把 SurfaceFlinger 的输出接到一个 Wayland 窗口）才能接 |
| 设置里的其它项 | 第三阶段只做了三项（新窗口的距离和宽度、启动器的列表）。默认布局、开机启动哪些应用、虚拟键盘、通知的位置和停留时间不在设置里，还是改文本文件：`/etc/psl/desktop/apps.conf`、`default-layout`、`~/.local/state/psl-desktop/layout` |
| 通知的交互、通知历史、勿扰 | 第三阶段只做到“通知出现在空间里、没了收起”。点通知上的按钮要先有窗口里的指针（下一行） |
| 半透明的窗口、窗口装饰 | MR 桌面里窗口是不透明的矩形 |
| 窗口里的指针 | 注视或射线的落点没有转成指针事件（§4） |
| 双手缩放 | 没有做。缩放用键盘或命令 |
| 和别的 OpenXR 应用共存 | `psl-spaced` 占着 Monado 的主会话。要共存得改用 `XR_EXTX_overlay` |
| Firefox、Chromium、Epiphany 这类主流引擎的浏览器 | 没有试，能不能在这个环境里启动没有结论 |

## 6. 需要其他目录配合的事（本目录没有改它们）

### 6.1 compositor（`monado-pico`）

**第三阶段的状态：下面这个问题 `compositor/` 已经查清并修了**（`compositor/README.md` §3.10，`monado-pico 25.1.0-11` 起）：超时之后 Monado 不再崩溃，
另有 `PSL_VK_CMD_WAIT_ATTEMPTS=<秒>` 放宽等待。这里用 `25.1.0-12` 在租约路径上把回放场景跑通了（§3B）。原来的记录留在下面备查。

还需要 `compositor/` 知道或者决定的事：

1. **默认的 10 秒在慢的渲染路径上仍然不够。** 测试环境靠设 `PSL_VK_CMD_WAIT_ATTEMPTS` 过去。设备的默认配置里要不要带这个变量、带多大，
   是 `compositor/` 的单元和配置的事。有 GPU 之后一帧只要几毫秒，大概不需要；软件渲染的虚拟设备（SDK 里的）需要。这里没有改任何别的目录的配置。
2. **MR 的载体是实验格式。** 桌面这边只依赖三件事：运行时把 `ALPHA_BLEND` 报在第一位；不带 `BLEND_TEXTURE_SOURCE_ALPHA` 的四边形图层
   Alpha 当 1；没有图层的地方 Alpha 是 0。第一、三条写在 `compositor/docs/08-mr-alpha.md` 里。第二条那份文档只对投影图层写明了，
   对四边形图层是从 Monado 的源码里看到的（不带这个标志时合并图层用不含 Alpha 的图像视图），并由这里的 MR 场景实测到。
   载体怎么摆（双倍宽还是别的）换了也不影响 `psl-spaced`，只影响这里的检查器（它按“右半是 Alpha 图”读截屏）。
3. **`hmd-dpu-mr` 下桌面没有跑。** 要查窗口位置，检查器得知道 DFS 的分区。`compositor/tests/in-container/dfs_checks.py` 里有这套换算，
   这里没有拿来用。

下面是第一阶段的原始记录。

**DRM 租约路径上，运行中创建交换链会让 Monado 段错误。** 现象（`tests/run-qemu.sh desktop-lease`，`psl-desktop` 改成预先建交换链之前，
跑了 4 次，4 次都在启动后 66 到 105 秒崩溃；下面是其中一次的日志）：

```
monado-service: DEBUG [comp_swapchain_create_init] CREATE … 1024x768 VK_FORMAT_B8G8R8A8_SRGB
monado-service:  WARN [vk_cmd_end_submit_wait_and_free_cmd_buffer_locked] vkWaitForFences not finished after 1 attempt(s)... （到 10 次）
monado-service: ERROR [vk_cmd_end_submit_wait_and_free_cmd_buffer_locked] vkWaitForFences: VK_TIMEOUT
monado-service: ERROR [do_post_create_vulkan_setup] vk_cmd_pool_end_submit_wait_and_free_cmd_buffer_locked failed: VK_TIMEOUT
monado-service:  WARN [target_present] Still waiting for the frame to render (30 s)
psl-spaced: xrCreateSwapchain failed: XR_ERROR_RUNTIME_FAILURE
systemd: monado.service: Main process exited, code=killed, status=11/SEGV
```

租约路径（`direct_wayland_dumb`）下一帧要把整帧读回再拷进 dumb buffer，软件渲染时一帧超过 30 秒。这期间客户端创建交换链，
Monado 的 `do_post_create_vulkan_setup` 等 10 秒就超时，之后在出错路径上崩溃。有两件事要看：

1. 交换链创建失败之后的崩溃。这是出错路径的问题，和快慢无关。没有拿到调用栈（客体里没有调试器和 core 文件）。
2. 10 秒的等待在这条路径上不够。窗口上屏路径没有遇到。

本目录当时的规避办法是 `psl-spaced` 在会话一开始、还没有图层的时候把所有窗口的交换链建好，之后不再新建（§4）。这只是避开了触发条件。
这个做法第三阶段保留了，理由见 docs/04 第 1 节。

### 6.2 simulator（M4）

第一阶段提的两件事（按录制回放的头部位姿源、能停住不动的头）第二阶段都用上了：M4 的录制回放和帧时钟。下面是用的过程中碰到的：

1. **能回放录制的 copro-sim 没有包**（写这条时的状态）。`psl-copro-sim` 包里的 `copro-sim` 是不带 `COPRO_SIM_REPLAY` 编译的。这里在自己的测试包
   `psl-desktop-tests` 里又编了一份（`/usr/lib/psl-desktop-tests/copro-sim-replay`），并用 `systemd-run` 把它放在 `psl-copro-sim.service` 的位置上。
   如果 devtools 的包直接带上回放（设了 `COPRO_SIM_REPLAY` 就回放），这一层可以去掉。
   现状：devtools 的 `psl-copro-sim` 已用 `-DCOPRO_SIM_REPLAY` 编译（`8882d6d`，环境里有 `COPRO_SIM_REPLAY=<录制>` 就回放）。
   `psl-desktop-tests` 仍自己编一份 `copro-sim-replay`，可以改用它，还没改。
2. **录制的字节和宿主有关。** 同一个轨迹脚本，在 macOS 上和在 Linux 容器里用 `psl-sim record` 生成的录制，`inputs_sha256` 不同
   （macOS 上是 `59c697e3…`，容器里是 `96887742…`）。推测是两边的数学库算三角函数差了最后一位，没有去查是哪个流。这里的录制都在容器里生成，不受影响。
   如果录制要跨机器比对摘要，要知道这件事。
3. **合成器不是帧时钟的拥有者。** 约定里写“合成器每出一帧，模拟时间前进一个帧间隔”，`backend-replay.md` 第 7 节已经指出了这个问题。
   现在是应用（`psl-spaced`）发 `step`。后果是回放进行中合成器画面里的头部位姿和应用用的那一帧可以不同，所以桌面的截屏检查只在头不动时做。
   第三阶段照房间应用 `--hold-frames` 的办法，在 `psl-spaced` 里做了等价的停住（`simclock hold`），查了中途的两帧。
   两边现在各有一份“停在指定帧”的实现，接口不同（一个是命令行参数加放行文件，一个是控制命令）。要不要统一成帧时钟自己的功能
   （比如帧时钟端口上加一条“到第 N 帧不再接受 step”）由 `simulator/` 决定，这里没有提需求。
4. **驱动的瞄准位姿等于握持位姿。** 手柄射线的方向因此就是握持位姿的 −Z。真机上两者有固定的偏移，到时候射线的落点会变。

### 6.3 stageA / devtools

暂时不需要。等空间桌面要进设备镜像时，要把 `rootfs/packages.lock` 里的 73 个包（第三阶段多了 mako，空间外壳多了中文字体、librime 和它的词库，还有它们要的库；文件里现在有 76 个，另外三个 python、mpdecimal、openssl-3 只有外壳的测试用，不进设备镜像）和 `psl-desktop` 包并进阶段 A 的包集合，
并在 SDK 的虚拟设备里带上。这一步会改冻结的输入，现在没有提。`psl-desktop-tests` 只是验证用的，不进设备镜像。

## 7. 对共同约定的问题

第一阶段提的三个问题有了答复，第二阶段照着做了：

| 约定 | 答复 | 现在的做法 |
|---|---|---|
| 模拟时间 | 从驱动的帧时钟读（`simulator/docs/backend-replay.md` 第 4、5 节） | `psl-spaced` 连帧时钟端口，事件和帧日志里的时间是模拟时间 |
| `events` 流里的窗口事件 | 桌面自己写，窗口用布局里的窗口标识 | 见 docs/03 第 5 节 |
| 窗口锚点引用房间里的平面 | 引用房间文件里平面的 id，加面内偏移 | `anchor=plane:<id>`，见 docs/03 第 6 节 |

还没有定的：

| 事情 | 现状 |
|---|---|
| 相对头显系的窗口 | 这里有 `anchor=head`。约定里只写了窗口位姿相对房间系 |
| 桌面的 `events` 和房间应用的 `events` 是不是同一条流 | 现在是两个文件、两套类型。字段名（`t`、`type`、`object`）一样，`grab`、`release`、`gaze_enter`、`gaze_leave` 的名字也一样，但 `object` 一边是窗口标识一边是房间里的物体 |
| 事件里的位姿相对什么 | 这里的 `p`、`q` 是相对锚点的（和布局文件一致），不是房间系的。贴墙的窗口要结合房间文件才能得到房间系位姿 |
| 平面系的 +Y | 这里取 法线 × `u`。房间文件格式写了“第二条边 = 法线 × u”，这里照它做的，但约定文档本身没有写 |

## 8. Builder VM 后端（M5.8）：不用 Docker 构建和回归

（2026-12-12。Apple M4，10 核，16 GB，macOS 26.5.1，QEMU 11.1.4；Builder VM 4 CPU、4096 MB。机器上同时有别的会话
在跑虚拟机，耗时只作参考。）

`env.sh` 里的 `PSL_BUILD_BACKEND` 选后端，默认 **builder**；`PSL_BUILD_BACKEND=docker` 走原来的容器路径。两条路径
跑同一份 in-container 脚本、同样的挂载点，判据和产物位置不变。

| 步骤 | builder（默认） | docker |
|---|---|---|
| 软件包 `pkgs/build-pkgs.sh` | Builder VM 里 SDK 根上的一次性 chroot（`psl builder sdk-run --root`），跑 `pkgs/in-container/build.sh` | `psl-sdk` 容器 |
| rootfs `rootfs/build-rootfs.sh` | 同上，`--root --privileged`，跑 `rootfs/in-container/mkrootfs.sh`；`/out` 结束后并回。`ROOTFS_OUT=<目录>` 可换输出目录（新镜像先放别处比较） | `psl-alarm-host` 特权容器 |
| 录制 `tests/make-recordings.sh` | Builder VM 的一次性 chroot（glibc 的 libm；在 Mac 上直接跑 psl-sim 会在三角函数上差最后一位，录制就不逐字节相同） | `psl-desktop-tools` 容器 |
| 容器回归 `tests/run-container.sh [replay\|mr]` | Builder VM 的一次性 chroot 跑 `container-run.sh`（root，没有网络，`--shm 2g`，`/res` 结束后并回），检查器在 Mac 上跑 | `psl-sdk` 容器 + 工具容器 |
| QEMU 场景 `tests/run-qemu.sh` | Mac 上直接运行 Homebrew 的 `qemu-system-aarch64`（仍是 **TCG**）、`orchestrate.py`、`checks.py`；9p 只能共享一个目录，`guest/`、`rec/` 复制进 `out/qemu-share/<场景>/`，跑完把 `results/` 移到 `out/results/<场景>/` | `psl-desktop-tools` 容器 |
| 检查器自测 | 宿主的 python3 | 工具容器 |

SDK 根和 `psl builder sdk-run` 见 `devtools/sdk/README.md` 的“Builder VM 后端”。

### 对照结果

- **psl-desktop-0.1.0-3**：和 Docker 构建的逐字节相同（`07d3086fdd59e4fc…`）。
- **psl-desktop-tests-0.1.0-1**：和 `out/repo` 里原来那份（04:46 的 Docker 构建）不同，因为输入变了：`pkgs/build-pkgs.sh`
  记的输入哈希从 `1b3971ba…` 变成 `a73ecde0…`（`monado-pico/sim` 在那之后改过）。`psl builder compare` 显示 7 个成员里
  不同的是 `copro-sim-replay`（大 8 字节，和 compositor rootfs 里 `copro-sim` 0.1.0-4→0.1.0-5 的变化一样）和随它变的
  `.PKGINFO`（size）、`.MTREE`。同一输入下的 Docker 重建没有做成（Docker Desktop 这时起不来，见下面“没做到的”）；同一
  份 `monado-pico/sim` 编出的 `psl-copro-sim-0.1.0-5` 在基础仓库里两个后端逐字节相同。
- **录制**：Builder VM 生成的 `out/recordings/` 和 Docker 的逐文件相同（`diff -r` 无差异）。
- **rootfs**：同一份输入两个后端各构建一次（`ROOTFS_OUT` 分别放到两个目录），`packages.manifest` 相同（320 个包，新增 58 个）。
  `psl builder compare-image`：59801 个条目，**59658 个完全相同**，没有只在一边的条目；内容不同的 60 个是本次安装的 58 个包的
  pacman `desc`（只有 `%INSTALLDATE%` 不同）和 2 个 fontconfig 缓存（`var/cache/fontconfig/*.cache-12`：文件头里记着字体目录的
  mtime，差 1 个字节）；83 个只有 mtime 不同：58 个 pacman `files` 数据库，`etc/{passwd,shadow,group,gshadow}`（sysusers 加用户），
  `etc/ld.so.cache`、`machine-id`，GIO/GTK/图标/MIME/gsettings 的缓存，别的 fontconfig 缓存。和原来那份 Docker 镜像（09:23，
  底座是当时的 compositor rootfs）不直接比较：底座不同。
- **交互式模拟器的自测**：新的 rootfs 先放在单独的目录，用一棵只换了 `desktop/out/rootfs` 的目录树（`PSL_WORK` 指过去）跑
  `simulator/interactive/launch.py smoke --smp 4 --mem 6144`：**PASS，14 项全过**（启动到就绪 21.9 秒，psl-spaced 提交 71.9 帧/秒，
  Monado 合成 8.5 帧/秒——4 个 vCPU，README 里的 12 帧/秒是 6 个）。之后才替换 `out/rootfs`（原来的在构建副本的
  `m58-compare/docker/desktop/rootfs/` 留着）。

### 回归（判据不变）

| 步骤 | 结果 | builder | Docker（上一次 run-all） |
|---|---|---|---|
| 静态检查 | PASS | 0 s | 0 s |
| 检查器自测 | PASS 24/0 | 21 s（宿主 python 3.14） | 19 s |
| 容器回归 | PASS 76/0 | 48 s | 41 s |
| 容器回放 | PASS 163/0 | 110 s | 129 s |
| 容器 MR 桌面 | PASS 42/0 | 33 s | 67 s |
| QEMU desktop-window | PASS 80/0 | 371 s | 565 s |
| QEMU desktop-lease | PASS 81/0 | 356 s | 456 s |
| QEMU desktop-replay | PASS 165/0 | 810 s | 1125 s |
| QEMU desktop-replay-lease | PASS 167/0 | 804 s | 1044 s |
| QEMU desktop-mr | PASS 39/0 | 307 s | 251 s |
| QEMU desktop-mr-lease | PASS 40/0 | 304 s | — |

通过的检查项数和 Docker 的完全相同（Docker 那一列的 desktop-mr-lease 不在上一次 run-all 的汇总里，项数 40 和
`logs/check-desktop-mr-lease.log` 的一样）。容器回放和容器 MR 桌面是用 Builder VM 生成的录制跑的。构建耗时：软件包 13 s（含虚拟机开关机约 8 s），rootfs 72 s（Docker 42 s；慢在经 9p 读
4 GiB 的稀疏底座镜像），录制 9 s。

### 没做到的

- 同一份输入下 psl-desktop-tests 的 Docker 重建：这时 Docker Desktop 起不来（构建副本所在的磁盘一度满了，之后 `docker`
  报 “Docker Desktop is unable to start”）。
- 有了 Docker 之后的复现：`cp -c work/desktop/out/repo/psl-desktop-tests-0.1.0-1-aarch64.pkg.tar.zst /tmp/vm.pkg.tar.zst`，
  `PSL_BUILD_BACKEND=docker PKGS=psl-desktop-tests tools/workspace.py run desktop/pkgs/build-pkgs.sh --force`，
  再 `tools/workspace.py psl builder compare /tmp/vm.pkg.tar.zst work/desktop/out/repo/psl-desktop-tests-0.1.0-1-aarch64.pkg.tar.zst`。
- 外壳的步骤（§9.4）只在 Builder VM 这条路径上跑过。录制里多了一步编译，工具镜像为此多装了 gcc，换成 `psl-desktop-tools:2`，这个镜像还没有构建过。

## 9. 空间外壳（2026-12-25）

会话默认的界面。功能、操作和布局照 PICO Space Pro 原厂系统的用户空间做，代码和图标都是自己写的，仓库里没有原厂的文件。
规则、数字和协议在 [docs/05-shell.md](docs/05-shell.md)，它和原厂系统还差什么、分几批做在那份文档的第 11 节。

§1 到 §8 写的是它之前的界面，下面叫“旧规则”。旧规则还在：把 `/etc/psl/desktop/desktop.env` 里的 `PSL_SPACED_SHELL` 改成 0 再重启会话。
原来的容器和 QEMU 场景都这样跑，结果没有变。

| 主页和程序坞 | 控制中心，后面是打开的应用 |
|---|---|
| <img src="../docs/images/shell-home.png" width="400" alt="主页上七个应用，第四个是设置，下面是程序坞"> | <img src="../docs/images/shell-control.png" width="420" alt="前面是控制中心，后面的文件管理器窗口和程序坞变得半透明"> |

两张都是交互式模拟器快速模式（`start --size 3552x3840`）里 Monado 合成出来的左眼，裁出中间一块，横向拉开到戴上时看到的比例。

| 湖边，沉浸度一半 | 屏幕键盘打拼音 |
|---|---|
| <img src="../docs/images/shell-scenery.png" width="420" alt="湖边的风景从正前方张开了一半，四边是房间的墙，前面是文件管理器的窗口和程序坞"> | <img src="../docs/images/shell-typing.png" width="400" alt="终端的窗口，下面是屏幕键盘，键盘上面一行小字是拼音 ni hao shi jie，拼音下面一排是候选的词"> |

| 平行空间 | 组合窗口 |
|---|---|
| <img src="../docs/images/shell-spaces.png" width="410" alt="湖边的风景前面是平行空间的面板，一排四个空间和一个加号，空间里有开着的应用的图标"> | <img src="../docs/images/shell-group.png" width="410" alt="云海前面两个窗口并排，左边是终端，右边是文件管理器，下面只有一条窗口条，上面有两个应用的图标"> |
| **锁屏** | **首次设置** |
| <img src="../docs/images/shell-pin.png" width="410" alt="湖边的风景前面只有数字盘，上面写着输入锁屏密码，四个圆点亮了两个"> | <img src="../docs/images/shell-setup.png" width="410" alt="首次设置的第一页，写着你好和选择语言，两个按钮是中文和 English"> |

这六张是调试模式（9.3）的画面，外面的房间是画出来的。

界面默认是中文，从外壳打开的应用也用中文。控制中心里可以换成英文，或者跟随系统。镜像里的中文字体是思源黑体，只有简体字形。

### 9.1 怎么操作

主要用看和捏。没有眼动数据时改用头的正前方；拿起手柄时改用手柄的射线和扳机。

第一次开机先走一遍首次设置：选语言，戴好，校准眼睛，练习捏和滚动。有无线网卡、还没有连上网络时多一页，说网络要从电脑上设置。校准以前用头指：转头把圆点对准按钮，捏一下。走完以后不再出来，在设置的“通用”里可以再走一遍。

| 想做的事 | 操作 |
|---|---|
| 点按 | 看着它，拇指和食指捏一下。按钮看着时会变亮，应用窗口里面的不会 |
| 滚动 | 看着内容，捏住上下移动 |
| 右键 | 看着，捏住不动 0.75 秒再松开 |
| 按着左键拖 | 捏住不动 0.75 秒，再移动 |
| 移动窗口 | 看着窗口下面的图标，捏住移动。手转到哪边，窗口就转到哪边；手往前伸，它走远，收回来就走近；甩出去它再滑一段。看起来的大小差不多，总是对着人 |
| 改窗口大小 | 看着窗口角的外面，出现水滴以后捏住拉。应用按新的分辨率重新排版。“设置”窗口的大小是固定的，不能改 |
| 放大缩小内容 | 两只手一起捏住窗口的内容，拉开是放大，合拢是缩小。应用收到的是 Ctrl 加滚轮 |
| 直接用指尖 | 键盘、面板或窗口在手边时，用指尖按、按住、滑，和碰平板一样；也可以伸手捏住它们 |
| 关闭、最小化 | 看着窗口下面的图标，左边出来红叉，右边出来横线，捏一下 |
| 固定位置、专注、组合、移到别的空间 | 点窗口下面的图标，在菜单里 |
| 把两三个窗口组合在一起 | 捏住一个窗口的条，拖到另一个的条旁边停一下，两条都亮起蓝边时松开。两条本来就挨着的（接连打开的窗口就是这样），先拖远一些再拖回来。或者在窗口条的菜单里选“组合窗口”；换排法和取消也在这个菜单里。组合以后只剩一条窗口条，上面的关闭把它们全关掉；只关一个，从任务中心里关 |
| 主页 | 抬手、手心朝自己、看着手，捏一下出现的按钮；或者按旋钮 |
| 控制中心 | 手心的按钮捏住 0.6 秒；或者按功能键；或者点时间那一条 |
| 关掉主页、控制中心这些面板 | 看着面板外面空的地方捏一下，或者捏它下面的叉，或者按旋钮。捏旁边的窗口也是关掉面板，这一下点不到窗口里的东西，再捏才点得到 |
| 移动程序坞 | 捏住它最下面的圆钮，或者底板上空白的地方 |
| 窗口归位 | 按住旋钮 0.5 秒，或者控制中心里的“窗口归位” |
| 看一眼房间 | 旋钮按两下；再按一下旋钮或功能键回来，手心的按钮也行 |
| 换环境 | 控制中心里的“环境”捏一下是开关，按住选湖边、云海、夜空、摄影棚。它从正前方张开，转旋钮改张开多大，转到头四周都是 |
| 截屏 | 控制中心里的“截屏”，按住选当前窗口还是整个视野。图片在 `~/Pictures` 里 |
| 改设置 | 控制中心里的齿轮，或者主页上的“设置”，它是一个普通的窗口 |
| 换平行空间 | 程序坞下面一排最左边的按钮，看着一个空间捏一下。每个空间有自己的窗口、环境和程序坞，一次只看见一个。可以加、改名、删，最多十个。窗口条的菜单能把窗口移到别的空间 |
| 锁上 | 控制中心里的“锁定”。还没有密码时，点它是设四位数字的密码；设好了还没有锁，再点一次才锁。设了密码以后，开机时也会锁。摘下头显还不会自己锁：佩戴传感器没有接（见 9.5） |
| 开锁 | 看着数字捏，输完四位自己打开。看不见手时，按旋钮就是按下亮着的键。忘了密码，从电脑上连进来运行 `psl-desktopctl passcode remove`（要有 ssh 的密钥，或者是开发用的镜像）；连不进来就只能重新装系统 |
| 校准眼睛 | 控制中心里的“校准眼睛”。看着圆点捏一下，一共五个。首次设置里也有这一步。眼睛偏得点不中按钮时，按四下功能键换成用头指，出来的卡片上有“重新校准” |
| 学基本动作 | 控制中心里的“教程”，七步，在真的桌面上做 |
| 打字 | 捏一下输入框，键盘就出来，收起以后再捏也一样；窗口条的菜单里也能叫出来。打开主页这些面板时它收起。捏住最下面中间的把手挪它，放得多远，下次打开还是多远，超过一米的下次在一米 |
| 打中文 | 键盘上的“中/英”键换语言。看着字母捏出拼音，再看着上面的词捏一下；空格是第一个词 |

人走开半米以后，环境慢慢让开，露出真的房间，走到一米半时完全让开。只在有相机画面（MR 输出）而且沉浸度高于 0.52 时这样。

接了键盘时：Super+H 或 Ctrl+Esc 主页，Super+D 程序坞回到眼前，Super+C 控制中心，Super+N 通知中心，Super+Tab 任务中心，Super+K 屏幕键盘，Super+空格 换中英文，Super+R 窗口归位，
Super+W 关窗口，Super+↓ 最小化，Super+↑ 只留眼前的窗口、再按一次回来，Super+S 平行空间，Super+Ctrl+左右 换到旁边的空间，Super+Shift+L 锁上，Super+L 是看房间、不是锁屏，Print 截屏，Shift+Print 截整个视野。主页、控制中心这些面板开着时，Esc 关掉它。两只手都放在键盘上时，手指碰到一起不算捏。打中文时词在光标下面，按 1 到 7 选；在对话框里词排在拼音后面。

### 9.2 由什么组成

| 部分 | 做什么 |
|---|---|
| [`src/psl-spaced/shell_core.c`](src/psl-spaced/shell_core.c) | 规则：窗口和面板在哪、指着什么、一次捏合算什么。不依赖 OpenXR、Vulkan、Wayland，每帧喂一次位姿，吐出事件和要画的东西 |
| [`src/psl-spaced/shell_motion.c`](src/psl-spaced/shell_motion.c) | 动画：出现、消失、滑动时画在哪里、多透明。只改画面，不改规则 |
| [`src/psl-spaced/surround.c`](src/psl-spaced/surround.c)、[`environment.c`](src/psl-spaced/environment.c) | 环境：四张全景图由程序算出来，没有图片文件；张开多大、朝哪边、怎么换 |
| [`src/psl-spaced/shell.h`](src/psl-spaced/shell.h) | 把规则接到运行时、虚拟显示器和虚拟指针上，并给下面的 `psl-shell` 开一个套接字 |
| [`src/psl-spaced/flat.c`](src/psl-spaced/flat.c)、[`photo.c`](src/psl-spaced/photo.c) | 不经过运行时，用 CPU 把现在的样子画成一张图：调试模式（§9.3）和整个视野的截屏 |
| [`src/psl-shell/`](src/psl-shell/) | 画所有面板并执行点按：主页、程序坞、窗口条、菜单、控制中心、任务中心、通知中心、平行空间、数字盘、首次设置、教程、对话框、电源、提示、键盘。设置应用也是它（`psl-shell --settings`） |
| [`src/psl-pinyin/`](src/psl-pinyin/) | 把拼音变成词，用 librime 和它的朙月拼音词库。单独的小程序，`psl-shell` 要打中文时才启动它 |
| [`src/psl-browser/`](src/psl-browser/) | 只装进 NetSurf 的一小段代码：让它的对话框和按钮说用户的语言，给下载的列表加上能关掉它的标题栏，告诉输入法光标在网页的哪个输入框里。启动 NetSurf 的脚本是 [`pkgs/psl-desktop/psl-browser`](pkgs/psl-desktop/psl-browser) |
| [`src/shell-proto/`](src/shell-proto/) | `psl-spaced` 和 `psl-shell` 之间的消息 |
| `psl-desktopctl open`、`adopt`、`reap`，`psl-app-run` | 每个窗口一块虚拟显示器，每个应用一个 systemd scope。`psl-spaced` 或 `psl-shell` 退出重来时应用不受影响 |

### 9.3 改界面

```bash
tools/workspace.py psl simulator debug
```

只启动 Arch 和用户空间，开一个窗口直接看界面：鼠标当眼睛和手，键盘直接打字。改了 `src/` 或 `pkgs/psl-desktop/` 里的文件，几秒后自动构建、换上，日志在终端里。
换 `psl-shell` 或 `psl-spaced` 时打开的窗口都还在；换会话脚本、systemd 单元、sway 的配置或 `desktop.env` 时整个桌面重来一次，打开的应用会关掉。
不要头显的模拟，也不用重做镜像。第一次用之前要有构建好的镜像、内核和 Builder VM，见[用法](../simulator/interactive/README.md#用法)最后的“前提”。操作和按键见[调试模式](../simulator/interactive/README.md#调试模式)，它怎么画见 [docs/05-shell.md](docs/05-shell.md) 的 8.7。

### 9.4 验证到什么程度

2026-12-25，被测的是 `psl-desktop 0.1.0-13`，基础镜像里是 `monado-pico 25.1.0-22`、`psl-compositor 0.1.0-6`。判定日志在构建副本的 `desktop/logs/`。

外壳自己的步骤：

| 步骤 | 查什么 | 结果 |
|---|---|---|
| `shell-unit` | 规则引擎对着文档逐条查：每条规则的边界两侧、按键和手势的时限、空间、组合、锁和眼睛的校准，随机走 30 万步没有不该有的状态；动画；环境的图、张开和安全圈；CPU 画的画面和整个视野的截屏；两个程序之间的消息；快捷键和面板的名字，写在几处的都一样；把下面“走一遍”的操作先对着规则演练 | PASS，243 组。Mac 的套接字少一种类型，5 组在那里跳过，它们在 Linux 里通过 |
| `container-parts` | 面板的每一种样子画成图，英文 318 张，中文 317 张，查按钮有没有出界、重叠、太小，外壳自己的字放不放得下；窗口条、菜单、应用、键盘、空间、数字盘、首次设置和教程对着替身跑；拼音用真的 librime 和词库跑；会话脚本单独对着替身跑，在后面的整个桌面里对着真的 sway 跑；`psl-spaced` 对着替身的外壳换空间、组合窗口、锁上再开、进首次设置、量眼睛，中间反复重启；最后是整个桌面，画在平面上，用鼠标和键盘操作：点、拖、滚动、改大小、截屏、改设置、换环境、换空间、组合窗口，用快捷键，在浏览器里下载、在网页的输入框里打字，打开浏览器和文件管理器的对话框，在终端、文件管理器和对话框里打中文（这里的拼音程序是替身，真的在“走一遍”里用），锁上再开，从首次设置的第一页走到最后一页 | PASS，19 部分通过、0 项失败 |
| `container-layers` | Monado 的两处补丁：半透明的图层、只有一部分的全景图层。Monado 画的和按 OpenXR 规范算的比 | PASS，9 项通过、0 项失败 |
| `container-around` | 真的 Monado，MR 的双倍宽输出（左半是颜色，右半是透明度）：环境张开一半、全部张开，人走开 0.95 米，重置视图，关掉，再打开。每一步在两只眼的画面里每隔 40 像素取一个点，颜色和透明度同另外算出来的比 | PASS，21 项通过、0 项失败 |
| `container-shell` | 走一遍：真的 sway（输出是虚拟的）、Monado、`psl-spaced` 和 `psl-shell`，录制里的眼睛和手来操作。没有 systemd，程序由测试脚本启动和重新拉起 | PASS，123 项通过、0 项失败 |
| **`qemu-shell`** | 同一遍，在整机里：真的内核，程序由 systemd 启动和重新拉起，画面从头显的输出上截 | **PASS，124 项通过、0 项失败** |

“走一遍”是 55 秒的录制：看着主页上的图标，打开终端，在里面点一下、右键一下、滚动，移动窗口，拉右下角改大小，手心按钮回主页，打开第二个应用，把它拿起来再放回去，最小化再叫回来，
开关控制中心，控制中心开着时捏旁边的窗口（只关掉控制中心），换到另一个空间再回来，把一个窗口拿到另一个旁边组合起来，一起移动，从菜单里拆开，锁上，捏四个数字开锁，转身，归位，用窗口条关掉，
在键盘上看着字母捏出“你好”，打开湖边的环境，转旋钮到头，最后捏住窗口左下角的水滴，把它拉到两千多宽（换空间、放好密码文件、锁上、归位、光标进输入框、选环境、转旋钮是用命令代替的）。
其中 25 处截下头显的画面，有两处停在动画的中间，两处手里拿着窗口；有两处还截了整个视野。判据：

- 看得见的窗口和面板、它们的位姿和大小，和另外按规则算出来的比：允许差 4 毫米、0.25°，实际最多差 0.3 毫米；动画走到一半时，每一块的透明度也对得上；
- 31 次捏合每一次都落在该落的对象上，得到该得的结果，没有多也没有少；
- 画面上每个窗口、面板的颜色和边在算出来的位置上，空的地方是黑的，打开环境以后是环境里那一点的颜色。互斥面板后面的窗口、手里拿着的窗口有多透明，也按算出来的查。锁上以后只有数字盘，别的地方全是黑的（那时没有开环境）。整个视野的截屏用同一份计划再查一遍；
- 终端里的程序收到一次左键、一次右键，位置差不超过 4 像素，滚动的方向也对，打进去的正好是“你好”。滚动的总量取自 `psl-spaced` 的记录，和手的位移对得上；
- 没锁的时候和锁着的时候，`psl-shell` 都停掉过再起来；`psl-spaced` 杀掉过一次。窗口和面板都回到原处，应用的进程没有变。锁着时 `psl-shell` 没了，窗口也不露出来，它起来以后还锁着；用 `psl-desktopctl passcode remove` 去掉密码，锁马上开；
- 反向：把计划里的窗口挪 1 厘米或 3 厘米，环境转 3°，透明度多算 0.15，对应的检查要判失败，确实失败了。

原来的步骤都用旧规则跑，判据没有变：

| 步骤 | 结果 |
|---|---|
| 检查器自测 | PASS，35 项通过、0 项失败 |
| 容器回归、容器回放、容器 MR 桌面 | 76、163、42 项通过，0 项失败 |
| QEMU：desktop-window、desktop-lease | 80、81 项通过，0 项失败 |
| QEMU：desktop-replay、desktop-replay-lease | 165、167 项通过，0 项失败 |
| QEMU：desktop-mr、desktop-mr-lease | 39、40 项通过，0 项失败 |

[交互式模拟器](../simulator/interactive/README.md#首次设置锁屏和平行空间)的三种模式里也都走过一遍，鼠标和键盘是脚本送进去的：
首次设置从第一页到最后一页（完整模式没有眼睛的数据，量不了圆点，选“先用头指”过去），从主页打开终端，移动它，拉大，看着它的条关掉，设密码、锁上、开锁、摘下戴上，加一个空间，换过去再换回来，删掉它。
调试模式里还走完了七步教程，组合、拆开过窗口，在锁着的时候杀掉过两个程序。

除了这些步骤，还随机操作过整个桌面，一部分用带内存检查的构建：

- 第四批（`0.1.0-13`）：用真的应用随机操作 56 次，浏览器和文件管理器的对话框也在里面，一共约十七个小时、约 5.5 万个动作。最后四次（每次 17 分钟，两次多半在用浏览器）用的是最后一版，没有发现错误。
  另外 10 次两个程序都带内存检查，每次 350 到 600 个动作，杀掉或重启 16 到 30 次，没有内存错误。有真的 Monado 时也随机操作过四次（2 到 25 分钟），没有一个程序自己退出；其中三次带内存检查，一共杀掉 34 次，没有内存错误。
  每个程序都在 46 种状态的正中间被杀掉过，例如手里拿着窗口、一个面板正在换成另一个、拼音打到一半、锁着的时候。连同 sway 重读配置一共 184 种组合。起来以后窗口每次都在原处，面板、键盘和输入每次都还能用。
  锁屏单独随机操作过 7 次，每次 4 分钟：锁上再打开 195 轮、2660 个动作，中间约 6 万次查看，没有东西漏出来。
  规则和动画的最后一版各单独随机走过 30 遍，每遍 30 万步和 20 万步，每遍中间外壳断开约 170 次，每一步都查有没有不该有的状态。
- 第三批（`0.1.0-12`）：六次，每次五分钟，一共 1450 个随机动作，中间 155 次杀掉 `psl-spaced` 或 `psl-shell`，没有内存错误，密码没有出现在日志和事件记录里。给两个程序发过 9.6 万条乱写的消息，用改坏的状态、设置和密码文件启动过 368 次，它们没有退出。
  只有一种情况会丢东西：状态一帧写一次，刚组合好、这一帧还没写完时杀掉 `psl-spaced`，起来以后就没有组合。专门在这一刻杀过 72 次，写进了文件的每次都回得来。
- 第二批（`0.1.0-10`）：四次，每次五分钟，一共 4020 个动作，中间 187 次杀掉 `psl-spaced`、`psl-shell` 或 `psl-pinyin`，没有内存错误。
  拼音程序单独随机打过 4 万步，和直接问 librime 得到的一样；写着学到的词时杀掉它 150 次，词库没有坏。
- 第一批：11 次，每次 540 到 765 个动作。那时有一次点按没有到应用，那个应用刚启动 0.16 秒。后来专门对着刚出现的窗口点了 330 多次，没有再现，原因没有查清。

sway 1.12 有一个错：输入法的小窗还挂着，它所在的窗口却关了，焦点又马上到了同一个程序另一个窗口的输入框（例如对话框和它后面的窗口），sway 就用到已经释放的内存，整个桌面跟着退出。
外壳避开了它：在对话框里、在开着对话框的窗口里都不开小窗，关窗口之前先收掉小窗。这一条有测试（`test_keyboard_view.py`，真的 sway 和 GTK 的对话框），避开的办法去掉时测试会失败。

### 9.5 限制和没有验证的

| 限制 | 说明 |
|---|---|
| 全部是合成测试 | 头、眼、手来自按解析式生成的录制和模拟器的键鼠，没有真机，没有真人的眼睛和手。捏合的门限、注视的平滑、拖动的比例没有在人身上试过，戴上是不是顺手没有结论 |
| 有的字还是英文 | 程序自己没有中文翻译时是英文，例如系统监视器（htop）。浏览器打不开网页时给的说明有一半是英文。换语言时外壳马上换，已经开着的应用要关掉再打开 |
| 中文只能打拼音 | 词库是朙月拼音，出来的是简体字。打全拼，只打声母也行（`zhg` 的前两个词里有“中国”）。没有双拼、手写和语音，打完一个词不猜下一个。镜像的字体里没有的字不出现 |
| 网页里哪个是密码框，键盘不知道 | 从 NetSurf 外面只看得出光标在哪里。在网页里打密码以前先换成英文，不然字母当作拼音，写在键盘上和网页里。键盘上也看不到光标前面的字，只有一个“…” |
| 每个窗口一块虚拟显示器 | 最多同时开 16 个窗口，所有空间加在一起。应用自己开的对话框浮在它的主窗口上，不另外占一块 |
| 松手的一刻窗口可能轻轻滑一下 | 两指分开超过 3 厘米才算松开（捏合力度是“标准”时）。在那以前手指已经在张开，捏着的点在动，窗口也跟着动一点。放下的位置取的是最后还捏着的那一帧 |
| 桌上放着的手柄会接管指向 | 手离开视野半秒以后，还在追踪的手柄就算“拿在手里” |
| 窗口条可能被程序坞挡住 | 很高的窗口，下面的条落在程序坞后面。捏住程序坞下面的圆钮把它挪开，或者捏住窗口上面的角把窗口拉小；也可以从任务中心里关 |
| 整个视野的截屏里没有真的房间 | 只有窗口、面板和环境，相机的画面不进图片。有 MR 输出时那里是一间画出来的空房间，没有时是黑的 |
| 环境是静止的图 | 四张，都由程序算出来，没有会动的东西，也没有声音。选一张要等它算几秒。Vulkan 是 CPU 做的时候不画，测试和交互式模拟器里用一个变量打开 |
| 选环境会慢慢多占内存 | 每选一次，`psl-spaced` 多占约 0.14 MB，到它退出才还。选一千次才多 140 MB，平时感觉不到。原因在 Monado 的客户端库里（交换链的命令缓冲没有放掉），还没有给它加补丁 |
| 安全圈只看头走了多远 | 不认识墙和家具。只在有 MR 输出时有，沉浸度不超过 0.52 时不管。没有 MR 输出时看房间是黑的 |
| 状态和开关只接了有接口的 | WLAN 开关走 `/dev/rfkill`，网络名字走无线扩展接口，亮度要有可写的背光文件。没有这些、或者系统不许这个用户写时就用不了，按了说明原因（设置里直接写在旁边）。头显上普通用户写不写得了 `/dev/rfkill` 没有验证，写不了时要加一条 udev 规则。蓝牙还没有后端 |
| 别的 OpenXR 应用进不来 | 和旧规则一样，`psl-spaced` 占着 Monado 的主会话 |
| 时钟是世界标准时间 | 镜像里没有设时区，设置里也还不能选 |
| 锁屏只挡拿起头显的人 | 挡不住从电脑连进来的，也挡不住用户自己运行的程序：它们能删掉密码。磁盘没有加密。锁着时键盘和鼠标碰不到应用，直接报位置的指点设备（有的 KVM 切换器这样）还挡不住。佩戴传感器还没有接（要真机），所以现在只有开机时锁，或者自己去锁；要有程序在每次摘下时运行 `psl-spacectl worn off`、戴上时运行 `psl-spacectl worn on`，摘下头显才会自己锁 |
| 眼睛的校准只用算出来的数据试过 | 假设眼睛偏多少是跟着看的方向均匀变的，看五个点就算得出来；有一个点和另外四个差 3° 以上，就重看它。真的眼睛是不是这样、3° 合不合适，要戴上才知道 |
| 首次设置里不能选网络 | 设置应用里也只有开关。第一次连网要用数据线从电脑上设置 |
| 恢复 | `psl-spaced`、`psl-shell` 重启后窗口、空间、组合和锁都还在。整个会话重启后恢复设置、有哪些空间和程序坞，不自动打开上次的应用 |

没有验证：真机上的旋钮、功能键、电源键（按键驱动要真机）；鼠标和触摸板；同时开十个以上的窗口；连续用几个小时。
DPU 链路帧下的外壳没有自动的场景，只在[交互式模拟器](../simulator/interactive/README.md)的完整模式里试过一遍。
