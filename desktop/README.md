# desktop：Linux 空间桌面（M5）

> 2026-12-12。全部工作只在 arm64 容器和 QEMU（TCG，软件渲染）里做，没有真机。结论等级都是合成测试。
> §3 是验证结果，每项对应日志里的一行。§5 是没有验证和没有做的部分。§6 是需要别的目录配合的事。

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

## 2. 目录和复现

```
desktop/
├── README.md、docs/01-design.md（方案和结构）、docs/02-verification.md（判定方法）
├── run-all.sh                 一条命令重建并重跑全部验证；汇总 logs/run-all.summary
├── env.sh                     公共环境（docker 配置、容器名前缀 psl-desktop-、负载等待）
├── docker/Dockerfile          psl-desktop-tools:1（QEMU 10 + 检查脚本用的 python）
├── src/                       psl-spaced（守护进程）、psl-spacectl（命令行客户端）、build-dev.sh（两者的编译命令）
├── pkgs/                      PKGBUILD：psl-desktop（程序、会话脚本、单元、默认配置）；build-pkgs.sh
├── rootfs/                    packages.apps.txt、packages.lock、relock.sh、build-rootfs.sh（在 compositor 的测试 rootfs 上再叠一层）
├── tests/                     run-qemu.sh、run-container.sh、guest/run.sh（客体里的场景脚本）、in-container/{orchestrate,checks}.py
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

- `run-all.sh` 的步骤：静态检查、检查器自测、软件包、rootfs、容器回归、QEMU 窗口上屏、QEMU DRM 租约。`--force` 让构建步骤不跳过。
- `KEEP_PPM=1` 保留截屏原图（每张 40 MB）。默认只留 1/8 的缩略图 `out/results/<场景>/*.thumb.png`。
- 改了 `rootfs/packages.apps.txt`，或者阶段 A 换了锁定的同步数据库，要先 `tools/workspace.py run desktop/rootfs/relock.sh`（要联网），
  再把 `out/lock/packages.lock` 拷回主仓库的 `desktop/rootfs/packages.lock`。
- 基础镜像是 `compositor/` 的测试 rootfs，它由别的会话重建，包集合会变。这不要求重新解析锁文件：`rootfs/build-rootfs.sh` 照常构建，
  只在锁定的包和基础镜像里已装的版本冲突时停下。每次构建用的是哪一份基础镜像记在 `out/rootfs/build-info.txt` 里。
- `READY_WAIT_S=<秒>` 改客体里等三个窗口就绪的上限（默认 2400）。查问题时用短的。

前提（只读引用）：`compositor/` 已跑通（`out/kernel/Image`、`out/rootfs` 的测试 rootfs、`out/repo` 里的 `monado-pico`），
阶段 A 的 initramfs、锁定的同步数据库和 `psl-alarm-host` 镜像，devtools 的 `psl-sdk:latest` 镜像，
Stage B 的 `stageb-qemu/userspace/tools/frame-mark.py`（读帧号标记带，没有它时检查器退回到按时间范围找）。

在设备（或虚拟设备）上启用：

```bash
systemctl --user enable --now psl-desktop.target
```

## 3. 验证结果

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

## 4. 已知限制

| 限制 | 说明 |
|---|---|
| 一个虚拟输出只放一个窗口 | 应用自己再开的顶层窗口（对话框、第二个窗口）和主窗口挤在同一个输出上，由 sway 平铺 |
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
| `move`、`orient`、`turnby`、`face`、`moveby`、`width` 命令 | 实现了。`turnby` 和 `face` 只手工跑过，没有检查项 |
| `anchor`（房间系和头显系之间切换）| 实现了，没有测试 |
| Super+PageUp / PageDown、Super+方括号、Super+F、Super+Shift+Tab | 绑定写了，测试只按了方向键左右和上、等号、减号、P、Tab |
| 鼠标滚轮缩放（Super+滚轮） | 绑定写了。测试里没有鼠标设备 |
| 鼠标指针在窗口之间移动、点击 | 没有测试 |
| `psl-spaced` 在 Monado 中途退出后自己重连 | 单元写了 `Restart=on-failure`，重启后按运行时目录里的记录接回窗口。只在租约路径的失败里被动触发过一次，没有专门的检查项 |
| 运行时不提供 STAGE 空间时退到 LOCAL | 代码里有，Monado 配 `pico_swan` 时用不到，没有触发过 |
| 真实 GPU、真机 | 没有 |

没有做：

- 手势和眼动输入，按视线或手柄射线定位指针
- 多个虚拟显示器（一个输出上放多个窗口的二维桌面）
- 启动器、虚拟键盘、设置、通知
- 蓝牙外设
- Android 兼容层里的应用
- DPU 链路模式下的空间桌面（只跑了 bypass）
- 和别的 OpenXR 应用共存
- Firefox、Chromium、Epiphany 这类主流引擎的浏览器（没有试，能不能在这个环境里启动没有结论）
- 接入共同约定里的模拟时间、录制文件、`events` 流和虚拟房间文件（§7）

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

1. **按录制回放的头部位姿源。** 现在头部位姿来自 `pico_swan` 的合成轨迹，按客体的单调时钟生成。约定文档要的是按模拟时间回放录制。
   有了这样的数据源，桌面的投影检查可以直接用录制里的位姿，不用再按时间搜索。
2. **能停住不动的头部位姿。** 现在的轨迹偏航摆动 ±23°，最快每秒 7°。默认布局因此排成了上下两排（docs/01 §6）。
   一个可以固定位姿的开关会让桌面的测试简单很多。

### 6.3 stageA / devtools

暂时不需要。等空间桌面要进设备镜像时，要把 `rootfs/packages.lock` 里的 55 个包和 `psl-desktop` 包并进阶段 A 的包集合，
并在 SDK 的虚拟设备里带上。这一步会改冻结的输入，现在没有提。

## 7. 对共同约定的问题

照做了的部分：坐标系、四元数顺序、窗口系、房间系对应 STAGE、结论等级。下面这些没有对上，原因写在 docs/01 §7：

| 约定 | 现状 | 需要定的事 |
|---|---|---|
| 模拟时间 | 没有用。帧日志和检查用的是客体的单调时钟 | 模拟时间从哪里读（谁提供、什么接口） |
| `events` 流里的窗口移动事件 | 没有产生 | 谁来写这条流（桌面自己写，还是交给模拟器的记录器），记录里窗口用什么标识 |
| 虚拟房间文件 | 没有读 | 窗口锚点怎样引用房间里的平面（现在窗口位姿只是房间系里的数） |
| 相对头显系的窗口 | 这里多做了一种 `anchor=head` | 约定里只写了窗口位姿相对房间系。要不要把跟随头显的窗口写进约定 |
