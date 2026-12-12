# desktop：Linux 空间桌面（M5）

> 2026-12-12（第一阶段和第二阶段）。全部工作只在 arm64 容器和 QEMU（TCG，软件渲染）里做，没有真机。结论等级都是合成测试。
> §3 是第一阶段的验证结果，§3A 是第二阶段的，每项对应日志里的一行。§5 是没有验证和没有做的部分。§6 是需要别的目录配合的事。

对应 [路线图](../ROADMAP.md) 的 M5：同时运行浏览器、终端和文件管理器，能在空间中操作多个窗口，重启会话后恢复布局。
坐标系、时间和帧号照 [模拟器的共同约定](../docs/simulator/conventions.md)。

## 1. 结论摘要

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

## 2. 目录和复现

```
desktop/
├── README.md、docs/01-design.md（方案和结构）、docs/02-verification.md（判定方法）、docs/03-interaction.md（回放、输入、事件流、贴墙、键盘、启动器）
├── run-all.sh                 一条命令重建并重跑全部验证；汇总 logs/run-all.summary
├── env.sh                     公共环境（docker 配置、容器名前缀 psl-desktop-、负载等待）
├── docker/Dockerfile          psl-desktop-tools:1（QEMU 10 + 检查脚本用的 python）
├── src/                       psl-spaced（守护进程；space.h 是第二阶段的部分）、psl-spacectl（命令行客户端）、protocols/（虚拟键盘协议的接口描述）、build-dev.sh
├── pkgs/                      PKGBUILD：psl-desktop（程序、会话脚本、单元、默认配置）、psl-desktop-tests（验证用：能回放录制的 copro-sim）；build-pkgs.sh
├── rootfs/                    packages.apps.txt、packages.lock、relock.sh、build-rootfs.sh（在 compositor 的测试 rootfs 上再叠一层）
├── tests/                     run-qemu.sh、run-container.sh、guest/{run,replay}.sh（客体里的场景脚本）、in-container/{orchestrate,checks,spacerules}.py、
│                              make-recordings.sh、scenarios/desk-drag.json（回放场景的轨迹脚本）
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

- `run-all.sh` 的步骤：静态检查、检查器自测、软件包、rootfs、录制、容器回归、容器回放、QEMU 窗口上屏、QEMU DRM 租约、QEMU 回放。`--force` 让构建步骤不跳过。
- 回放场景单独跑：`tools/workspace.py run desktop/tests/make-recordings.sh`，然后 `tools/workspace.py run desktop/tests/run-container.sh replay`
  或 `tools/workspace.py run desktop/tests/run-qemu.sh desktop-replay`。
- `KEEP_PPM=1` 保留截屏原图（每张 40 MB）。默认只留 1/8 的缩略图 `out/results/<场景>/*.thumb.png`。
- 改了 `rootfs/packages.apps.txt`，或者阶段 A 换了锁定的同步数据库，要先 `tools/workspace.py run desktop/rootfs/relock.sh`（要联网），
  再把 `out/lock/packages.lock` 拷回主仓库的 `desktop/rootfs/packages.lock`。
- 基础镜像是 `compositor/` 的测试 rootfs，它由别的会话重建，包集合会变。这不要求重新解析锁文件：`rootfs/build-rootfs.sh` 照常构建，
  只在锁定的包和基础镜像里已装的版本冲突时停下。每次构建用的是哪一份基础镜像记在 `out/rootfs/build-info.txt` 里。
- `READY_WAIT_S=<秒>` 改客体里等三个窗口就绪的上限（默认 2400）。查问题时用短的。

前提（只读引用）：`compositor/` 已跑通（`out/kernel/Image`、`out/rootfs` 的测试 rootfs、`out/repo` 里的 `monado-pico`），
阶段 A 的 initramfs、锁定的同步数据库和 `psl-alarm-host` 镜像，devtools 的 `psl-sdk:latest` 镜像，
Stage B 的 `stageb-qemu/userspace/tools/frame-mark.py`（读帧号标记带，没有它时检查器退回到按时间范围找）。
回放场景另外只读使用：`simulator/` 的 `tools/psl-sim` 和 `backend/` 的两个头文件，`monado-pico/sim/sim.c`，
devtools 的 `psl-copro-sim` 包（容器回放用它的垫片；QEMU 用的 rootfs 里本来就有）。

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

## 4. 已知限制

| 限制 | 说明 |
|---|---|
| 一个虚拟输出上的窗口由 sway 平铺 | 应用自己再开的顶层窗口（对话框、第二个窗口）和主窗口挤在同一个输出上。第二阶段的“共用显示器”用的就是这个行为，没有做浮动窗口和窗口装饰 |
| 注视和射线只能抓窗口、按虚拟键盘 | 落点没有画出来，也没有转成窗口里的指针事件。点网页上的链接、选文件还得用鼠标 |
| 手拖动窗口是平移，不转 | 手的朝向没有用。手柄拖动时窗口跟着手柄转 |
| 回放进行中的画面没有检查 | Monado 的合成器不是帧时钟的拥有者，它出一帧时录制走到哪里不确定。截屏只在头不动的时候做（docs/02 §7.2） |
| 启动器和虚拟键盘在 DRM 租约路径上没有试 | 新窗口和第一次显示的键盘面板要在运行中创建交换链。第一阶段在 QEMU 的租约路径上看到过这时 Monado 崩溃（§6.1）。回放场景只走窗口上屏 |
| 启动器开的窗口重启后不自动重开 | 布局里留着位置，再启动同名的窗口时回到原位 |
| 虚拟键盘只有 40 个键 | 小写字母、数字、减号、空格、退格、回车。没有大写、符号、修饰键、输入法 |
| DPU 模式下输出的是普通图像 | 用的是 `compositor/` 的 `hmd-dpu` 配置。Vivian 要的 DFS 布局和帧内元数据是 `hmd-dpu-dfs`（实验格式），桌面没有在那个配置下跑过 |
| `psl-spaced` 占着 Monado 的主会话 | 它运行时别的 OpenXR 应用进不来。要共存得改用 `XR_EXTX_overlay` |
| 指针不认识空间 | 鼠标在 sway 的输出布局里移动，和窗口在空间里的位置无关 |
| 窗口内容多一次 CPU 拷贝 | 抓屏用共享内存。有 GPU 之后应当换成 dmabuf |
| 交换链的上限尺寸 | 每个窗口的交换链在会话开始时按 2048×1536 建好，窗口内容显示在它的一个子矩形里。像素尺寸超过这个上限，或者运行中新加一个布局里没有的窗口，才会在运行中新建交换链。在 QEMU 的 DRM 租约路径上，运行中新建交换链会让 Monado 崩溃（§6.1） |
| 恢复的只是布局 | 会话重启后应用是重新启动的。打开的页面、目录、终端里的内容不恢复 |
| 浏览器是 NetSurf | 它是独立的浏览器，但排版引擎不是主流的那几个，JavaScript 支持有限。它不能代表现代网页的兼容性 |
| 软件渲染的速度 | QEMU 里 Monado 合成一帧要十几秒（窗口上屏）到几十秒（DRM 租约）。这里只验证了画面正确，没有任何时序结论 |

## 5. 没有验证的和没有做的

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
| `psl-spaced` 在 Monado 中途退出后自己重连 | 单元写了 `Restart=on-failure`。没有专门的检查项 |
| 回放场景走 DRM 租约 | 没有跑。`desktop-replay` 只走窗口上屏；租约路径由第一阶段的 `desktop-lease` 覆盖 |
| 按实时推进的录制 | 没有做。`psl-spaced` 只接按帧推进的帧时钟，后端不是按帧推进就拒绝 |
| 真实 GPU、真机 | 没有 |

没有做，以及原因：

| 项 | 原因 |
|---|---|
| 蓝牙外设（键盘、鼠标、手柄配对） | 没有硬件。QEMU 里没有蓝牙控制器的模型，真机的蓝牙芯片也还没有驱动。做一个假的配对界面没有意义 |
| Android 兼容层里的应用 | 阶段 A3 的 Android 容器没有图形栈：里面的应用出不了画面，没有东西可以放进空间。要等容器那边有了图形输出（比如把 SurfaceFlinger 的输出接到一个 Wayland 窗口）才能接 |
| 设置 | 没有做界面。现在能改的东西都在文本文件里：`/etc/psl/desktop/apps.conf`、`launcher.conf`、`default-layout`、`~/.local/state/psl-desktop/layout` |
| 通知 | 没有做。没有装通知守护进程，应用发的桌面通知没有地方显示 |
| 窗口里的指针 | 注视或射线的落点没有转成指针事件（§4） |
| 双手缩放 | 没有做。缩放用键盘或命令 |
| 和别的 OpenXR 应用共存 | `psl-spaced` 占着 Monado 的主会话。要共存得改用 `XR_EXTX_overlay` |
| Firefox、Chromium、Epiphany 这类主流引擎的浏览器 | 没有试，能不能在这个环境里启动没有结论 |

## 6. 需要其他目录配合的事（本目录没有改它们）

### 6.1 compositor（`monado-pico`）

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

本目录的规避办法是 `psl-spaced` 在会话一开始、还没有图层的时候把所有窗口的交换链建好，之后不再新建（§4）。这只是避开了触发条件。

### 6.2 simulator（M4）

第一阶段提的两件事（按录制回放的头部位姿源、能停住不动的头）第二阶段都用上了：M4 的录制回放和帧时钟。下面是用的过程中碰到的：

1. **能回放录制的 copro-sim 没有包。** `psl-copro-sim` 包里的 `copro-sim` 是不带 `COPRO_SIM_REPLAY` 编译的。这里在自己的测试包
   `psl-desktop-tests` 里又编了一份（`/usr/lib/psl-desktop-tests/copro-sim-replay`），并用 `systemd-run` 把它放在 `psl-copro-sim.service` 的位置上。
   如果 devtools 的包直接带上回放（设了 `COPRO_SIM_REPLAY` 就回放），这一层可以去掉。
2. **录制的字节和宿主有关。** 同一个轨迹脚本，在 macOS 上和在 Linux 容器里用 `psl-sim record` 生成的录制，`inputs_sha256` 不同
   （macOS 上是 `59c697e3…`，容器里是 `96887742…`）。推测是两边的数学库算三角函数差了最后一位，没有去查是哪个流。这里的录制都在容器里生成，不受影响。
   如果录制要跨机器比对摘要，要知道这件事。
3. **合成器不是帧时钟的拥有者。** 约定里写“合成器每出一帧，模拟时间前进一个帧间隔”，`backend-replay.md` 第 7 节已经指出了这个问题。
   现在是应用（`psl-spaced`）发 `step`。后果是回放进行中合成器画面里的头部位姿和应用用的那一帧可以不同，所以桌面的截屏检查只在头不动时做。
4. **驱动的瞄准位姿等于握持位姿。** 手柄射线的方向因此就是握持位姿的 −Z。真机上两者有固定的偏移，到时候射线的落点会变。

### 6.3 stageA / devtools

暂时不需要。等空间桌面要进设备镜像时，要把 `rootfs/packages.lock` 里的 55 个包和 `psl-desktop` 包并进阶段 A 的包集合，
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
