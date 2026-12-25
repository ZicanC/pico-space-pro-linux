# compositor：Wayland 合成器与头显显示链路（软件部分）

> 现状（2026-12-15）：构建和回归默认在 Builder VM 和 Mac 上的原生 QEMU 里跑（仍是 TCG），不用 Docker，见 [docs/09-builder-vm-backend.md](docs/09-builder-vm-backend.md)。本目录的 DFS 编码和 MR 载体已在模拟器里和 Stage B 的模型接通：M2、M3 在模拟环境通过（[ROADMAP](../ROADMAP.md)、[B18 计划现状](../stages/stageB/docs/b18-mr-plan.md)）。模拟器可选的 Venus 路线（`psl displaytest --gpu venus`、`profile-gpu.py`；交互式启动器没有 Venus 开关）让 Monado 的合成跑在 Apple GPU 上，窗口合成和扫描输出仍走 CPU（[gpu-venus.md](../docs/simulator/gpu-venus.md)）；本目录自己的场景仍是软件渲染。仍然没有真机。
>
> 2026-12-11。全部工作只在 arm64 容器和 QEMU（TCG）里做，没有真机。§3 是验证结果（每项对应日志里的一行），§7 是没有验证的部分，
> §5 是需要别的目录配合的改动；给 devtools 的对接说明单独在 `docs/devtools-handoff.md`。专题文档另有 docs/06–09（帧号标记带、DFS 编码、MR 的 Alpha 载体、Builder VM 后端）。

目标链路：阶段 A 的启动流程和 rootfs → 图形会话（sway）→ Monado（`pico_swan`）→ QEMU 的虚拟屏幕出图，窗口和 VR 帧都用像素断言。

## 1. 结论摘要

| 问题 | 结论 |
|---|---|
| 2D 窗口和 XR 画面各走哪条路 | sway（wlroots）当会话和 DRM 的主人。XR：Monado 经 DRM 租约独占头显连接器（成品），或者在 sway 里开全屏窗口（开发 / 首次点屏）。租约下由 Vulkan 驱动扫描输出；驱动没有 `VK_KHR_display` 时（lavapipe，也就是 QEMU 里）由 Monado 自己用 KMS dumb buffer 扫描输出。2D 窗口放在 sway 的虚拟输出上，以后由 overlay 应用变成 XR 图层。详见 `docs/01-architecture.md` |
| 会话怎么起 | 系统单元 `psl-compositor.service`（`User=psl` + PAM 会话 → logind 的 seat0 会话 → sway）。只在有 DRM 设备时启动（`ConditionPathExistsGlob=/sys/class/drm/card[0-9]*`），没有显示设备时被跳过、系统不会 degraded。**seatd 在没有 VT 的内核上不能用**（实测：它把 seat0 固定当作绑定 VT 的座位，打不开 tty0 就拒绝客户端），所以用 logind |
| 原厂内核配置够不够 | 够。测试内核按原厂 GKI 裁剪（无 devtmpfs、无 VT、无 fbdev 仿真），只多一块 virtio 显卡和输入；会话、合成器、Monado 都不需要 KMI 以外的东西。多开的选项和"能否做成原厂内核上的模块"见 §4 |
| GPU | QEMU 里全部是软件渲染（sway 用 pixman，Monado 用 lavapipe）。真机两条路线对合成器的要求不对等，见 `docs/04-gpu-interfaces.md`（只有静态分析） |
| 头显输出的设备相关配置 | 做成了配置文件和驱动参数（链路模式、连接器、每眼视口和旋转、上屏方式），见 `docs/05-hmd-output.md` |

## 2. 目录和复现

```
compositor/
├── README.md、docs/{01-architecture,04-gpu-interfaces,05-hmd-output,06-frame-mark,07-dfs-encode,08-mr-alpha,09-builder-vm-backend}.md、docs/devtools-handoff.md（给 devtools 的对接说明）
├── run-all.sh                 一条命令重建并重跑全部验证；汇总 logs/run-all.summary
├── env.sh                     公共环境（PSL_BUILD_BACKEND=builder|docker、docker 配置、并行度、负载等待）
├── docker/Dockerfile          psl-compositor-tools:1（Docker 后端用：编内核 + QEMU 10 + 检查脚本用的 python）
├── kernel/                    QEMU 测试内核：compositor.fragment、patches/、build-kernel.sh、tools/
├── pkgs/                      PKGBUILD：monado-pico（带显示输出）、psl-compositor、psl-compositor-tests；build-pkgs.sh
├── rootfs/                    packages.{session,test,build}.txt、packages.lock、relock.sh、build-rootfs.sh（在 stageA rootfs 上派生）
├── src/                       psl-wl-fill（Wayland 测试客户端）、psl-xr-bars（OpenXR 测试客户端）、psl-bddisplay、psl-vk-instance-ext
├── tests/                     run-qemu.sh、guest/run.sh（客体里的场景脚本）、in-container/{orchestrate,checks}.py
├── logs/                      日志
└── out/、cache/               产物和下载缓存（kernel/、repo/、rootfs/、results/<场景>/）
```

现在（2026-12-12 起）在仓库根经构建副本运行，默认 Builder VM + 原生 QEMU（TCG），见 [docs/09](docs/09-builder-vm-backend.md)：

```bash
python3 tools/workspace.py run compositor/run-all.sh              # 全部：静态检查 → 检查器自测 → 内核 → 包 → rootfs → QEMU 场景
python3 tools/workspace.py run compositor/run-all.sh --force      # 同上，构建步骤不跳过（内核、包、rootfs 全部重做）
python3 tools/workspace.py run compositor/tests/run-qemu.sh window  # 只跑一个场景；判定在 logs/check-<场景>.log
PSL_BUILD_BACKEND=docker python3 tools/workspace.py run compositor/run-all.sh   # 原来的 Docker 路径
```

前提（只读引用）：stageA 已构建（`out/rootfs`、`out/initramfs`、`cache/kernel` 里的内核源码包），`psl builder init` 过一次（SDK 根由
`psl builder sdk-run` 按需建，见 docs/09）；devtools 基础仓库里的 `psl-copro-sim`，`monado-pico/monado` 工作树，`pico-copro`。
Docker 后端另要 `psl-alarm-host`、`psl-sdk:latest` 镜像，`DOCKER_CONFIG` 指向只含 `{}` 的 config.json 所在目录（不设时用 `cache/dockercfg`）。

## 3. 验证结果

2026-12-11，`./run-all.sh` 一次跑完，汇总在 `logs/run-all.summary`（基础镜像是 stageA 冻结的那一份，`78a4cca7…`。window / lease / nodisplay 三个场景此前还用 `--force` 从头重建跑通过一次；
之后按 devtools 在 Stage B 的 emu 内核上的反馈改了 `psl-compositor`、加了 nopatch 场景，这是改完并对齐冻结镜像后的结果）：

| 场景 | 判定日志 | 结果 |
|---|---|---|
| window：头显连接器是普通输出，Monado 全屏窗口 | `logs/check-window.log` | PASS，90 项通过、0 项失败 |
| lease：头显连接器带 `non-desktop`，Monado 经 DRM 租约 | `logs/check-lease.log` | PASS，83 项通过、0 项失败 |
| nodisplay：QEMU 不带显卡 | `logs/check-nodisplay.log` | PASS，20 项通过、0 项失败 |
| nopatch：内核不带头显补丁的参数，QEMU 的显卡直接给 3552×3840 | `logs/check-nopatch.log` | PASS，77 项通过、0 项失败 |
| mark-window：帧号标记带 + 眼标记图案，窗口（§3.7） | `logs/check-mark-window.log` | PASS，36 项通过、0 项失败 |
| mark-lease：帧号标记带 + 眼标记图案，DRM 租约（§3.7） | `logs/check-mark-lease.log` | PASS，37 项通过、0 项失败 |
| dfs-window：DPU 模式的 DFS 编码 + 帧内元数据行（实验格式），窗口（§3.8） | `logs/check-dfs-window.log` | PASS，74 项通过、0 项失败 |
| dfs-lease：同上，DRM 租约（§3.8） | `logs/check-dfs-lease.log` | PASS，45 项通过、0 项失败 |
| mr-window：MR 透视的 Alpha 载体（实验格式），窗口，Bypass 和 DPU 各一次（§3.9） | `logs/check-mr-window.log` | PASS，135 项通过、0 项失败（连续 7 帧逐帧检查） |
| mr-lease：同上，DRM 租约（§3.9） | `logs/check-mr-lease.log` | PASS，129 项通过、0 项失败 |
| mrq-window：MR 打开时多图层的 Alpha（投影图层 + 两个四边形图层），窗口，Bypass 和 DPU 各一次（§3.9） | `logs/check-mrq-window.log` | PASS，266 项通过、0 项失败（连续 7 帧逐帧检查、反向用例、90 Hz → 重启 → 换客户端的顺序） |
| mrq-lease：同上，DRM 租约（§3.9） | `logs/check-mrq-lease.log` | PASS，200 项通过、0 项失败 |
| swapchain-lease：租约路径上运行中创建交换链（§3.10） | `logs/check-swapchain-lease.log` | PASS，28 项通过、0 项失败 |
| 检查器自测 | `logs/checker-selftest.log` | PASS，61 项（其中 DFS 17 项、MR 30 项） |
| DFS 编码器对 AP 侧样本（不需要 QEMU） | `logs/dfs-encoder.log` | PASS，16 项 |

上表是 2026-12-12 修了 `xrLocateViews`（VIEW 空间）并加了连续多帧检查之后重跑的结果（`monado-pico 25.1.0-21`、
`psl-compositor 0.1.0-5`、`psl-compositor-tests 0.1.0-8`；19 步全部 PASS，用时 4988 秒）。前八个场景在 MR 关闭的状态下跑；
除了 mr-*、mrq-* 和自测加了检查项，其余场景的项数和上一轮相同。上一轮（`25.1.0-12`，多图层的 Alpha）是 19 步、4343 秒；
再上一轮（`25.1.0-11`，MR 的 Alpha 载体和交换链出错路径的修补）是 17 步、3196 秒。
加 DFS 那一轮（`25.1.0-8`）是 14 步、1208 秒。加帧号标记带那一轮（`25.1.0-5`）是 11 步、870 秒。原有四个场景在标记带关闭的状态下跑，原来的检查项一条没动、全部通过；window、lease、nopatch 各多了 2 条
"标记带关闭"的检查（每个 XR 截屏一条，见 §3.7），所以项数比 2026-12-11 的 88 / 81 / 75 各多 2。下面 §3.1–§3.5 引用的日志行没有变。

2026-12-22（`psl-compositor 0.1.0-6`）：合成器重新读配置（`swaymsg reload`）以后，输出不变样。头显输出的模式设上以后也写进生成的配置，
以前会回到连接器的首选模式，头显里就黑了。头显是普通输出、不建虚拟桌面时，给虚拟桌面准备的 `output HEADLESS-1 …` 一行从生成的配置里拿掉，
以前空间桌面的第一个窗口（它的虚拟显示器正好叫 `HEADLESS-1`）会变成 1920×1080。
window 为此加了 7 项。

2026-12-23（`monado-pico 25.1.0-22`，多了图层的颜色缩放和 equirect2 的修正，§3.11；`psl-compositor 0.1.0-6`）：十三个 QEMU 场景用这两个包都跑过一遍，全部通过。
window 是 97 项，其余的项数和上表一样。

出图的判据都是像素：QEMU 的 `screendump`（virtio-gpu 的 KMS 扫描输出）或客体里的合成器截图（`grim`），不依赖宿主显示后端（`-display none`）。
每个象限取中间 60% 区域里 40×40 个采样点，每通道容差 8，要求全部符合。截屏的 1/8 缩略图留在 `out/results/<场景>/*.thumb.png`。
下面每一项后面是判定日志里对应的那一行（去掉了行首的 `PASS`）。

### 3.1 会话（window 和 lease 的日志里都有这几行）

| 验证了什么 | 日志里的行 |
|---|---|
| 开机后不做任何干预，会话自己起来 | `开机后未经干预：logind 是 active`、`…user 是 active`、`…compositor 是 active`、`…session 是 active`、`…monado_socket 是 active`、`…会话里有 WAYLAND_DISPLAY`、`…psl 用户在 seat0 上有 logind 会话` |
| 内核和原厂 GKI 一样没有 devtmpfs、没有 VT | `测试内核和原厂 GKI 一样没有 devtmpfs、没有 VT  [devtmpfs=0 vt=0]` |
| 全程软件渲染 | `合成器进程的环境：pixman（CPU）渲染器、libseat 的 logind 后端`、`Vulkan 设备是 lavapipe（软件）` |
| 单元能正常停（改配置后重启会话、停 Monado 都没有等到超时） | `没有单元是靠超时后 SIGKILL 停下来的`、`客体里没有步骤超时`、`合成器没有崩溃过` |
| `psl-bddisplay` 在没有设备节点时不发 ioctl | `psl-bddisplay：没有 /dev/bd_display0 时退出码 3（不发 ioctl）` |

### 3.2 window 场景（`logs/check-window.log`）

| 验证了什么 | 日志里的行 |
|---|---|
| 没有 `non-desktop` 时 sway 把头显当普通输出，并设成链路模式 | `[boot] 合成器只有头显这一个输出（没有 non-desktop，按普通输出用）`、`[boot] Virtual-1 的模式 = 3552x3840`、`[boot] Virtual-1 的刷新率 = 72 Hz`、`[boot] Virtual-1 不缩放、不旋转` |
| Wayland 客户端在头显输出上全屏，像素正确（KMS 扫描输出） | `截屏 wl-bypass 的尺寸 = 3552x3840`、`[wl-bypass] Wayland 客户端全屏 左上象限 = red` 等 4 行 |
| Monado 选中 `pico_swan`，经 copro-sim 拿到追踪数据 | `[xr-window-bypass] Monado 选中 pico_swan，数据源是 sim`、`…copro-sim 收到了追踪 START`、`…头部位姿逐帧在变（sim 数据源在出数据）`、`…位姿的位置和朝向都有效且在追踪` |
| OpenXR 客户端看到的头显参数 | `[xr-window-bypass] 系统名含 PICO Space Pro（pico_swan 的头显）`、`…每眼推荐尺寸 = 1776x3840`；DPU：`[xr-window-dpu] 每眼推荐尺寸 = 2176x2080` |
| 上屏方式是全屏窗口 | `[xr-window-bypass] 上屏方式 = window`、`…Monado 用 Wayland 窗口目标` |
| **XR 画面的像素**，bypass 模式（3552×3840，左右各 1776×3840，不旋转） | `截屏 xr-window-bypass 的尺寸 = 3552x3840`、`[xr-window-bypass] 左眼视口 左上象限 = red` … `右眼视口 右下象限 = orange` 共 8 行 |
| 换链路模式（改 `PROFILE=hmd-dpu`、重启会话） | `[dpu] Virtual-1 的模式 = 4160x2176`、`[dpu] Virtual-1 的刷新率 = 90 Hz` |
| **XR 画面的像素**，DPU 模式（4160×2176，左右各 2080×2176，眼图顺时针转 90°） | `截屏 xr-window-dpu 的尺寸 = 4160x2176`、`[xr-window-dpu] 左眼视口 左上象限 = blue` … `右眼视口 右下象限 = magenta` 共 8 行 |
| 普通显示器（`HMD_CONNECTOR=none`、`DESKTOP_OUTPUT=hmd`）：用连接器自己的首选模式 | `[plain] Virtual-1 的模式 = 1280x720`、`[wl-plain] Wayland 客户端全屏（普通显示器） 左上象限 = cyan` 等 4 行 |

### 3.3 lease 场景（`logs/check-lease.log`）

| 验证了什么 | 日志里的行 |
|---|---|
| `non-desktop` 的连接器 sway 不当输出用，2D 桌面在虚拟输出上 | `[boot] 头显连接器是 non-desktop，合成器没有把它当输出用`、`[boot] HEADLESS-1 的模式 = 1920x1080`、`[boot] 会话状态：头显 = Virtual-1，不是输出，建了虚拟桌面` |
| Wayland 客户端在虚拟桌面上出图（合成器截图 `grim`） | `截屏 wl-headless 的尺寸 = 1920x1080`、`[wl-headless] Wayland 客户端在虚拟桌面上全屏（合成器截图） 左上象限 = red` 等 4 行 |
| sway 把头显连接器租给了 Monado | `[xr-lease-bypass] 上屏方式 = lease`、`…合成器把头显连接器租给了 Monado（Lease granted）`、`合成器能重新打开 DRM 设备（租约需要）`、`[xr-lease-dpu] 租约期间头显仍然不是合成器的输出` |
| 租约下的扫描输出方式按 Vulkan 驱动的能力选（lavapipe 没有 `VK_KHR_display` → dumb） | `[xr-lease-bypass] 租约下的扫描输出方式 = dumb（按 Vulkan 实例有没有 VK_KHR_display 定）`、`…Monado 用 DRM 租约目标（direct_wayland_dumb）` |
| Monado 在租来的连接器上自己选了链路模式并翻出画面 | `[xr-lease-bypass] 租约下 Monado 选的模式 = 3552x3840@72`、`…Monado 在租来的连接器上翻出了第一帧（KMS dumb buffer）`；DPU：`[xr-lease-dpu] 租约下 Monado 选的模式 = 4160x2176@90` |
| **XR 画面的像素**（KMS 扫描输出），bypass | `截屏 xr-lease-bypass 的尺寸 = 3552x3840`、`[xr-lease-bypass] 左眼视口 左上象限 = red` … `右眼视口 右下象限 = orange` 共 8 行 |
| **XR 画面的像素**（KMS 扫描输出），DPU | `截屏 xr-lease-dpu 的尺寸 = 4160x2176`、`[xr-lease-dpu] 左眼视口 左上象限 = blue` … `右眼视口 右下象限 = magenta` 共 8 行 |
| 追踪数据、头显参数 | 和 window 场景同样的几行，前缀是 `[xr-lease-bypass]` / `[xr-lease-dpu]` |

lease 场景相对最初的检查改了两处，都不是放宽：

1. 原来断言"Monado 用 `direct_wayland`（`XRT_COMPOSITOR_FORCE_WAYLAND_DIRECT=1`）"和日志里的 `Choosing Vk direct mode`。这个目标要
   `VK_KHR_display` + `VK_EXT_acquire_drm_display`，而 QEMU 里唯一的 Vulkan 驱动 lavapipe 没有（实测：前一轮运行里租约已经拿到，
   随后 Monado 报 `Missing required instance extensions: VK_KHR_display, VK_EXT_direct_mode_display, VK_EXT_acquire_drm_display` 退出；
   那一轮的判定留在 `logs/previous-session/`，`vulkaninfo` 的扩展列表在 `out/results/lease/vulkaninfo.txt`）。
   所以给 Monado 加了 `direct_wayland_dumb` 目标，检查改成：期望的扫描输出方式由客体里 `vulkaninfo` 的扩展列表决定
   （有 → 仍然要求 `direct_wayland`，没有 → 要求 `direct_wayland_dumb`），模式选择那一行两种目标都认（`Choosing Vk|KMS direct mode`），
   另外新增"Lease granted""翻出第一帧"两条断言。像素断言没有动。
2. 合成器截图原来由 psl 用户直接写进 9p 共享目录，权限不够（`grim rc=1`）；改成先写 `/tmp` 再由 root 拷过去。这是测试脚本的错，不是检查。

### 3.4 nodisplay 场景（`logs/check-nodisplay.log`）

| 验证了什么 | 日志里的行 |
|---|---|
| 客体里确实没有显示设备 | `客体里没有 DRM 设备（/sys/class/drm/card*、/dev/dri/card* 都没有）  [sys_cards=0 dev_cards=0]` |
| 系统不是 degraded | `开机完成后系统状态 = running（不是 degraded）  [running]`、`没有失败的单元` |
| 合成器单元被启动条件跳过，一次都没执行 | `psl-compositor.service 被启动条件跳过（inactive，ConditionResult=no）`、`psl-compositor.service 一次都没有被执行、没有重启过  [NRestarts=0 ExecMainStartTimestampMonotonic=0]`、`psl-compositor-vt.service 同样没有启动`、`日志里没有 psl-compositor.service 的重启或失败记录`、`没有 sway 进程` |
| 起作用的是包里的条件，不是 stageA 留在基础镜像里的 drop-in | `psl-compositor.service 带着“有 DRM 设备才启动”的条件（ConditionPathExistsGlob=/sys/class/drm/card[0-9]*）`、`包里的单元文件单独拿出来（不带 stageA 的 drop-in）手动启动：同样被条件跳过，系统仍是 running` |
| 其余部分照常 | `其余部分照常：logind、psl 的用户会话、monado.socket 都是 active` |
| 没有显示设备时 Monado 照样能用（null 合成器，不上屏），OpenXR 客户端拿到追踪数据 | `[xr-null] 没有显示设备时 psl-xr-env 给 Monado 选了 null 合成器（不上屏）`、`[xr-null] OpenXR 客户端连上了 Monado，头显是 pico_swan`、`[xr-null] 客户端提交完 ≥8 帧后正常退出（退出码 0）`、`[xr-null] 头部位姿逐帧在变且有效（sim 数据源）`、`[xr-null] 之后系统仍是 running，系统和用户单元都没有失败的` |

### 3.5 nopatch 场景（`logs/check-nopatch.log`）

devtools 的模拟器就是这种配置：内核没有（或没启用）virtio-gpu 的头显补丁，`-device virtio-gpu-pci,xres=3552,yres=3840`。

| 验证了什么 | 日志里的行 |
|---|---|
| 没有补丁给的时序 | `内核命令行没有头显补丁的参数`、`[boot] 模式表里有 QEMU 给的 3552x3840，没有 4160x2176` |
| bypass：模式从模式表里选，Wayland 客户端和 XR 画面的像素正确 | `[boot] 链路模式是从模式表里选的（PSL_HMD_MODE_SET=1）`、`[wl-nopatch] Wayland 客户端全屏 左上象限 = red` 等 4 行、`[xr-nopatch-bypass] 左眼视口 左上象限 = red` … 共 8 行 |
| DPU：模式表里没有 → 自定义模式回退（`swaymsg -- output … mode --custom …`） | `[dpu] 模式表里没有 4160x2176 时会话照样起来（走了自定义模式回退）  [PSL_HMD_MODE_SET=custom]`、`[dpu] swaymsg 没有把 --custom 当成自己的选项（日志里没有 unrecognized option）`、`[dpu] 自定义模式设上了：Virtual-1 = 4160x2176` |
| DPU 在自定义模式下的 **XR 画面像素** | `截屏 xr-nopatch-dpu 的尺寸 = 4160x2176`、`[xr-nopatch-dpu] 左眼视口 左上象限 = blue` … 共 8 行 |

这条回退路径在 `psl-compositor` 0.1.0-3 及以前是坏的（`--custom` 被 swaymsg 当成自己的选项，脚本失败、会话起不来；devtools 在 emu 上发现），0.1.0-4 修了。

### 3.7 帧号标记带和眼标记图案（`logs/check-mark-window.log`、`logs/check-mark-lease.log`）

Stage B 帧接口（`stages/stageB/docs/b11-frame-interface.md` §3）的合成器一侧，说明见 [docs/06-frame-mark.md](docs/06-frame-mark.md)。
两个场景都是 bypass 3552×3840，`PSL_FRAME_MARK=1`，客户端 `psl-xr-bars --pattern eyemark`。帧号由 Stage B 的参考解码器
`frame-mark.py`（只读）从 QEMU 的截屏里读回。

| 结论 | 日志行（两个日志里各有一行，下面引的是 mark-window 的；mark-lease 不同处写在括号里） |
|---|---|
| 编码和参考实现一致 | `[xr-mark-window] Monado 算出的 8 个字节 = 参考实现 encode 的结果（第一、中间、最后一帧）` |
| 帧号从 1 起逐帧 +1 | `[xr-mark-window] Monado 日志里的帧号从 1 起逐帧 +1、不重复  [19 帧…]`、`屏上的第一个帧号是 1` |
| 屏上每一张都读得出 | `[xr-mark-window] 第一帧之后每一张都读得出标记（kind=in，flags=0）`（连拍 201 次、18 张不同的；租约 149 次、15 张） |
| 帧号不乱序 | `[xr-mark-window] 屏上的帧号只增不减  [1 2 3 4 … 17]`（租约：`[1 5 7 8 … 17]`） |
| 停留够久的帧一个不缺 | `[xr-mark-window] 停留 ≥2 秒的帧号每一个都在屏上读到（没有丢帧、没有跳号）  [这样的帧 13 个：4 … 16；没读到 无]`（租约 9 个：8 … 16） |
| 像素和独立通道一致 | `[xr-mark-window] 屏上读出的每个帧号都在 Monado 的日志里（像素和独立通道一致）` |
| 眼标记图案 | `[xr-mark-window] 左半 1776x3840 = 左眼的眼标记图案（四角 1/2/3/4 个白块、中间 1 个绿块、blue底，共 18 处）`、`右半 … 右眼 … 2 个绿块、red底` |
| 租约路径确实走了租约 | `[xr-mark-lease] 上屏方式 = lease`、`[xr-mark-lease] 合成器把头显连接器租给了 Monado（Lease granted）` |
| 关闭时没有标记带 | window / lease / nopatch 的日志：`[xr-window-bypass] 帧号标记带关闭：左上角 512x8 全是 red，Monado 日志里没有标记带  [64/64 个采样点符合…]`（DPU 的是 blue），共 6 条 |

没有被采样证明的：停留不到 2 秒的帧（Monado 启动后、第一帧应用内容合成出来之前的清屏帧，窗口第 1–3 帧，租约第 1–7 帧，
相隔 0.07–0.25 秒）在不在屏上。这一轮窗口的 3 帧都读到了，租约 7 帧里读到 3 帧（日志里的 `NOTE` 行）；连拍约 0.8 秒一次，
拍不到不能说明它们没上屏，也不能说明上了。"关闭时逐像素一致"的依据是代码路径（关闭时不发任何 Vulkan 命令）加上表最后一行，
没有做整帧的逐像素对比。

### 3.8 DPU 模式的 DFS 编码和帧内元数据行（`logs/check-dfs-window.log`、`logs/check-dfs-lease.log`、`logs/dfs-encoder.log`）

`stages/stageB/docs/display-plan.md` 的 B17 里合成器这一半。**实验格式**：只照 AP 侧的格式记录实现，没有原厂帧或真机验证，
不是原厂兼容。默认关闭，默认的链路模式仍是 `hmd-bypass`。参数的出处、哪些是假设、怎样配置、和帧号标记带怎样共存、
逐条的验证结果都在 [docs/07-dfs-encode.md](docs/07-dfs-encode.md)。

这里的检查全部是自洽性检查（期望值和编码器出自同一份 AP 侧记录），结论等级是模型内部验证。和 Stage B 照 Vivian 侧记录写的
解码器（B16）对接是独立对照，本目录没有做；后来在模拟器里由 `psl displaytest --link dpu` 做了：两条路径各 8 个用例通过，
M2 在模拟环境通过（见 [ROADMAP](../ROADMAP.md)、[B15 比对](../stages/stageB/docs/b15-comparison.md)）。

### 3.9 MR 透视的 Alpha 载体（`logs/check-mr-window.log`、`logs/check-mr-lease.log`）

`stages/stageB/docs/b18-mr-plan.md` 的 B18a、B18b。**实验格式，而且不是原厂的传法**：链路帧加宽一倍，左半是乘过 Alpha 的 RGB，
右半是 Alpha 图，是本项目自己的约定，只有模拟的 Vivian 认识。默认关闭。用 `PROFILE=hmd-bypass-mr`（7104×3840）或
`hmd-dpu-mr`（8320×2176，带 DFS）打开。载体的细节、取值、测试图案、逐条的验证结果、约定里要讨论的地方都在
[docs/08-mr-alpha.md](docs/08-mr-alpha.md)。

这里的检查是自洽性检查（截屏和图案定义比）。混合的结果由模型一侧验证：`psl displaytest --link mr` 的 14 个用例在窗口和租约两条路径、
默认和 Venus 两条 GPU 路线上都通过，M3 在模拟环境通过（2026-12-15），见 [B18 计划的现状一节](../stages/stageB/docs/b18-mr-plan.md)。

多图层（`mrq-window`、`mrq-lease`）：MR 打开时，Monado 合并图层那一步保留 Alpha（`mr-layer-alpha.patch`，对上游合并图层代码的改动，
MR 关闭时不生效）。测试图案 `psl-xr-bars --pattern mrquads` 是透明背景的投影图层加一个不透明、一个带半透明区域的四边形图层。
见 [docs/08-mr-alpha.md](docs/08-mr-alpha.md) §6。

连续多帧：`mr-*`、`mrq-*` 每种链路模式连续截 7 张，逐帧检查。用 `25.1.0-12` 时多图层应用的头锁定投影图层会在一部分帧里被
重投影（上游 `xrLocateViews` 在 VIEW 空间里带了头部运动的残差），`25.1.0-21` 的 `locate-views-view-space.patch` 修了它。
原因、复现和修正前后的对比见 [docs/08-mr-alpha.md](docs/08-mr-alpha.md) §6.1。

### 3.10 运行中创建交换链（`logs/check-swapchain-lease.log`）

空间桌面（`desktop/README.md` §6.1）报的问题：DRM 租约路径上，客户端在运行中调 `xrCreateSwapchain`，`monado-service` 段错误。

**结论：崩在上游 Monado 的出错路径里，不在本项目的补丁里。** `src/xrt/auxiliary/vk/vk_cmd.c` 的
`vk_cmd_end_submit_wait_and_free_cmd_buffer_locked` 提交一个 command buffer 后最多等 10 次、每次 1 秒。超时后它直接销毁 fence、
释放这个还排在队列里的 command buffer；调用它的 `do_post_create_vulkan_setup`（`comp_swapchain.c`）接着销毁 command buffer 引用的
图像视图和图像。驱动之后执行到这个已经释放的 command buffer 时崩溃。软件渲染下合成器一帧几十秒，队列一直被占着，所以一定超时；
租约路径比窗口路径慢（多一次整帧读回），所以只在租约路径上遇到。没有拿到调用栈（客体里没有调试器），依据是下面的对照：

| | 未修补（`25.1.0-10`） | 修补后（`25.1.0-11`） |
|---|---|---|
| 默认的 10 秒等待 | 超时，客户端拿到 `XR_ERROR_RUNTIME_FAILURE`，随后 `monado.service` 以 SIGSEGV 退出，客户端会话丢失（2 次运行 2 次都是） | 超时，客户端拿到 `XR_ERROR_RUNTIME_FAILURE`；Monado 继续运行，客户端继续出帧，正常结束 |
| `PSL_VK_CMD_WAIT_ATTEMPTS=1800` | 没有这个变量，同上 | 不超时，`XR_SUCCESS` |

修补是 `pkgs/monado-pico/vk-cmd-timeout-cleanup.patch`，只改 `vk_cmd.c` 这一个函数：

1. 超时后先等设备空闲（`vkDeviceWaitIdle`）再做清理。调用仍然返回 `VK_TIMEOUT`，客户端仍然拿到错误，语义不变，只是不再释放还在用的对象。
2. 环境变量 `PSL_VK_CMD_WAIT_ATTEMPTS=<秒>` 放宽等待。不设时仍是 10，默认行为不变。软件渲染的测试环境可以给 `monado-service` 设上它。

场景 `swapchain-lease` 用 MR 的双倍宽帧（因为它慢，一定超时），`psl-xr-bars --late-swapchain 3` 在提交 3 帧后再建一个交换链，
默认等待和放宽等待各跑一次。这个问题该报给上游；本项目没有往外发任何东西。

### 3.11 图层的颜色缩放和 equirect2（`desktop/logs/check-container-layers.log`）

桌面外壳要让窗口淡入淡出、变淡，还要把一张环境的图铺在四周（`desktop/docs/05-shell.md` 3.11、6.6），用到两个 OpenXR 扩展。上游 Monado 25.1 在图形管线里都做得不对：

| 扩展 | 上游 | `25.1.0-22` 的 `layer-color-scale-bias.patch` |
|---|---|---|
| `XR_KHR_composition_layer_color_scale_bias` | 状态跟踪器认得，默认不编进去，合成器收到值也不用 | 编进去；四种图层（四边形、柱面、equirect2、投影）都照规范算：先除掉预乘的 Alpha，乘 scale 加 bias，限制在 0 到 1，再乘新的 Alpha，都在线性光里。单个投影图层带着它时不走快速路径 |
| `XR_KHR_composition_layer_equirect2` | 上下范围不对称时画面上下颠倒，所以只铺一部分高度的图是错的 | `upperVerticalAngle` 是图的上边，π/2 是正上方。两极附近的精度和接缝处漏掉的一个像素也修了 |

不用这两个扩展的应用，画面和以前一样。计算着色器的合成路径（`XRT_COMPOSITOR_COMPUTE=1`）没有接，`psl-xr-env` 固定用图形管线。

验证是桌面的步骤 `container-layers`：9 个场景、共 29 个图层，截屏里约 65000 个点的颜色和按规范文字另外算出来的比，每通道差不超过 5（满 255）。
拿没有这个补丁的 `25.1.0-21` 跑同一个测试（临时不要求颜色缩放的扩展），9 个场景只过 1 个：只铺上半边的图画到了地平线下面，带颜色缩放的图层都按原样画。
两个版本都有的行为由 §3 的场景守着。

### 3.6 构建和静态检查（`logs/run-all.summary` 里各一行）

`静态检查`（`logs/static-checks.log`：脚本语法、`packages.*.txt` 的每个包都在本目录或 stageA 的锁里、stageA 钉住的本目录包文件存在且哈希相符、
源码目录里没有二进制文件）、`检查器自测（像素检查能判错）`（全黑、左右眼对调、转错方向、偏移、偏色都判失败）、`测试内核`、`软件包`
（`psl-compositor` 的 `check()` 里有配置生成器、`psl-xr-env` 的四种上屏组合和"没有会话"的两种情况、`psl-vk-instance-ext` 的单元测试）、`rootfs`。

## 4. 测试内核：相对 stageA 测试内核多了什么，能不能做成原厂内核上的模块

测试内核 = 主线 6.12.58 + stageA 的 `gki-like.fragment`（按原厂 GKI 裁剪）+ `kernel/compositor.fragment` + 一个测试专用补丁。
完整差异在 `out/kernel/config-diff-vs-stageA.txt`。没有打开任何会改变内核结构体布局的选项。

| 多开的选项 | 用途 | 原厂 GKI | 能否做成原厂内核上可加载的模块 |
|---|---|---|---|
| `DRM=y`、`DRM_KMS_HELPER=y`、`DRM_GEM_SHMEM_HELPER=y` | DRM 核心 | 原厂就是 `=y`（stageA 的测试内核为了编译快把 DRM 关了） | 不需要：原厂已内建 |
| `DRM_VIRTIO_GPU`、`VIRTIO_DMA_SHARED_BUFFER` | QEMU 的显卡 | 没开；`VIRTIO=y`、`VIRTIO_PCI=m` 原厂有 | **能**：驱动要导入的 216 个符号里，原厂内核导出表缺的只有 `virtio_dma_buf` 自己的 2 个（一起编成模块即可），没有用到"未签名模块不能导入"的受保护符号 |
| `VIRTIO_INPUT` | QEMU 的键盘（输入设备枚举） | 没开 | **能**：25 个符号原厂全部导出 |
| `NET_9P_VIRTIO`、`9P_FS` | 只是测试用的传输（把结果目录挂进客体） | `NET_9P=m`；另两个没开 | `NET_9P_VIRTIO` 能；**`9P_FS` 不能**（缺 `netfs_clear_inode_writeback` 等 5 个内核符号）。它不属于被验证的链路，换成别的传输（virtio-blk 上的结果盘、串口）即可 |
| `VIRTIO_BLK`、`ZRAM`、`VLAN_8021Q`、`DUMMY`、`NLS_*`、`USB_DUMMY_HCD` 从 `m` 改成 `y` | 不带模块树启动 | 原厂是 `m` 或没有 | 不涉及：只是省掉 stageA 的伪 vendor ramdisk |
| `patches/0001-virtio-gpu-psl-test-hmd-output.patch` | 让一个 virtio-gpu 输出带上头显的两种时序和 `non-desktop` 属性 | — | 测试专用，改的是 virtio-gpu 驱动自己，随模块走 |

`--force` 重建内核是在已有的构建树（docker 卷 `psl-compositor-kbuild`）上增量重做的；Image 不是逐位可复现的（每次强制重建哈希都会变，
当前的在 `out/kernel/SHA256SUMS`），软件包则是可复现的（强制重建前后 sha256 相同）。

符号核对的做法和原始输出：`kernel/tools/module-symbol-check.sh`、`logs/module-symbol-check.log`（对照的是 stageb-qemu 从原厂 Image 恢复的导出表）。
这只说明符号层面可行；真的要在原厂内核上加载，还要像 stageb-qemu 那样用 ACK 源码 + 原厂导出表的 CRC 来编（本目录没有做）。

## 5. 需要其他目录配合的改动（本目录没有改它们）

### 5.1 stageA（rootfs / initramfs）

**2026-12-12 待办：`monado-pico` 和 `psl-compositor` 要重新冻结**（已约定等 M2、M3 的包稳定后统一做一次）。
2026-12-15：M2、M3 已在模拟环境通过；stageA 的 `local-packages.txt` 仍钉着 `monado-pico-25.1.0-4`、`psl-compositor-0.1.0-4`，这项还没做。

- `monado-pico` 现在是 `25.1.0-22`：帧号标记带（§3.7）、DFS 编码（§3.8）、MR 的 Alpha 载体、多图层的 Alpha 和 `xrLocateViews` 的修正（§3.9）、交换链出错路径的修补（§3.10）、
  图层的颜色缩放和 equirect2 的修正（§3.11）。
  -13 到 -20 是别处用过的号，跳过了。-5、-8、-9、-10、-11、-12、-21 是中间版本，文件已被替换；-6、-7 是 devtools 用过的号，本目录跳过了。
- `psl-compositor` 现在是 `0.1.0-6`：多三个配置文件（`hmd-dpu-dfs`、`hmd-bypass-mr`、`hmd-dpu-mr`），`docs/05-hmd-output.md` §4 和
  `profiles/hmd-dpu.env` 的注释改对了，`compositor.conf` 的注释列出了新配置；`psl-compositor-outputs` 在重新读配置以后让头显的输出不变样（-6，§3 开头）。单元没有变。
- sha256 在 `out/repo/SHA256SUMS`。stageA 冻结的 `monado-pico-25.1.0-4` 和 `psl-compositor-0.1.0-4` 两个文件原样留着，stageA 的文件本目录没有动；
  本目录的测试 rootfs 在派生时把它们换成新版本。
- 新功能都默认关闭，关闭时的行为和冻结的版本相同。

现状（2026-12-11 读到的 `stageA/rootfs/`）：图形会话的 9 个 Arch 包（`sway wayland libglvnd mesa vulkan-icd-loader vulkan-swrast openxr foot grim`）
已经在 stageA 的 `packages.txt` 和 `packages.lock` 里；`local-packages.txt` 预装了本目录的 `monado-pico-25.1.0-4` 和 `psl-compositor-0.1.0-4`
（overlay 里那两个"没有 DRM 设备不启动"的 drop-in 已经删了，条件在包自己的单元里）。
本目录的 rootfs 是在 stageA 的 `out/rootfs/psl-rootfs-aarch64.ext4` 上派生的：只再装 2 个诊断包（`vulkan-tools`、`wayland-utils`，
`rootfs/packages.lock`）、测试包和 `psl-copro-sim`，并把 `monado-pico`、`psl-compositor` 换成本目录的当前构建。锁文件记着它对的是哪一份
stageA（锁定数据库的 sha256 + 已装包集合的哈希），`rootfs/build-rootfs.sh` 发现不符会自动重新解析。

**请 stageA 做的**：

1. **把 `local-packages.txt` 里 `psl-compositor` 那一行换成 `psl-compositor-0.1.0-4`**（文件名在 `compositor/out/repo/psl-compositor.current`，
   sha256 在 `compositor/out/repo/SHA256SUMS`）。相对现在钉着的 0.1.0-3：VT 单元启动前切到 tty7、自定义模式回退的修复、没有显示设备时
   Monado 用 null 合成器。`monado-pico-25.1.0-4` 不用动。stageA 钉着的 0.1.0-3 文件本目录先留着，换完后下一次重建 `psl-compositor` 时不再保留。
2. 单元自带的启动条件：`ConditionPathExistsGlob=/sys/class/drm/card[0-9]*` + `After=psl-devnodes.service`（按 `psl-hardware.target` 里写的约定只看 sysfs；
   设备节点由 `psl-compositor-run` 等，最多 15 秒）。没有显示设备时系统是 `running`：§3.4。
3. `psl-compositor` 新增依赖 `vulkan-icd-loader`、`kbd`（都已经在 stageA 的包集合里）。
4. （可选）`psl-boot-success` 可以把"图形会话起来了"算进启动成功的条件：`systemctl is-active psl-compositor.service`——但只在有显示设备时。
5. erofs 只读根：`/etc/psl/compositor.conf` 是要改的配置（选链路模式），需要落在 `/etc` 的 overlay 上（stageA 已有 `/etc` overlay）。
6. `psl` 用户 linger（`/var/lib/systemd/linger/psl`）包里带了，另有 tmpfiles.d 兜底。只读根 + 独立 `/var` 时要确认首次填充 `/var` 会带上它。

**与冻结的 stageA 对齐（已完成）**：stageA 于 2026-12-11 声明冻结，基础镜像 `psl-rootfs-aarch64.ext4` 的 sha256 是 `78a4cca7…bddcd`，
initramfs `162d9075…1c22`；它预装的就是本目录的 `monado-pico-25.1.0-4` 和 `psl-compositor-0.1.0-4`（按文件名 + sha256 固定）。
冻结后本目录重跑了 `./run-all.sh`：`logs/rootfs-build.log` 里 `base_sha256=78a4cca7…`，派生镜像只比基础镜像多 4 个包
（`out/rootfs/packages.added`：测试包、`psl-copro-sim`、两个诊断包），四个场景全过——§3 就是这一轮的结果。

**约束**：`out/repo/` 里这两个包文件不能动。要换版本（任何会改变文件名或 sha256 的重建）先告诉 stageA；`pkgs/build-pkgs.sh` 不带 `--force`
时输入没变就不会重建，带 `--force` 重建出来的哈希也相同（构建可复现），但改了源码或配方就必须升 `pkgrel` 并通知。
之前请 stageA 做的事（换到当前构建、删掉它 overlay 里那两个 drop-in）都已完成，上面第 1、2 条现在只是记录。

**initramfs**：不需要改。本目录的 QEMU 验证用的就是 stageA 的 `psl-initramfs.cpio.lz4`（不带伪 vendor ramdisk，`psl.root=label:pslroot`）。
真机上显示驱动 `msm_drm` 现在被 stageA 暂缓加载（连同 `copro_reset` / `copro_boot`）：要点屏必须先解决这一步（属于 A4）。在那之前没有 DRM 设备，
合成器单元被启动条件跳过；加载显示驱动的那一方要在加载后 `systemctl start psl-compositor.service`。

### 5.2 devtools

完整的对接说明在 **`docs/devtools-handoff.md`**（包和依赖、启动方式、可断言的出图途径、QEMU 显示设备和内核配置）。要改的地方：

现状（2026-12-15）：第 1 条已做（devtools 的 `local/pkgs/monado-pico` 合并了本目录的配方和补丁，打开 Wayland 两项）；第 2 条对 `vivian-qemu`
后端已做（`vivian-qemu.env` 不再写 `XRT_COMPOSITOR_NULL`，没有显卡的 `copro-sim`、`none` 仍写着）；第 3 条已做（模拟器的 vivian-qemu
后端带 `virtio-gpu-pci`）；第 4 条没做（`psl-xr` 仍只依赖 `pico-copro`、`monado-pico`）。下面是写作时的清单：

1. `local/pkgs/monado-pico`：换成（或并入）`compositor/pkgs/monado-pico/` 的配方：打开 `XRT_HAVE_WAYLAND`、`XRT_HAVE_WAYLAND_DIRECT`；
   `depends` 加 `wayland`、`libdrm`，`makedepends` 加 `wayland-protocols`（SDK 镜像里也要加）；带上 6 个补丁和 `comp_window_direct_wayland_dumb.c`。
2. `psl-emu-copro` 的三个环境文件和 `local/emu/backends/*.json` 里写死了 `XRT_COMPOSITOR_NULL=1`：有图形会话时要去掉（上屏方式由 `psl-xr-env` 决定）。
3. 模拟器（`psl emu`）：加 `-device virtio-gpu-pci`（`-display none` 即可，截图走 QMP `screendump`）；内核带 `DRM_VIRTIO_GPU`（+ `VIRTIO_INPUT`）。
   要验证租约模式还要 `kernel/patches/0001-virtio-gpu-psl-test-hmd-output.patch` 和内核命令行 `virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1`。
4. `psl pkg` / 基础仓库接入 `psl-compositor`；`psl-xr` 元包依赖它。

### 5.3 内核（现在以原厂内核为准；自编内核在阶段 C）

1. 用原厂 `msm_drm.ko` 时头显连接器**没有 `non-desktop` 属性** → 只能用窗口模式（`XR_PATH=window`，默认的 `auto` 会自动落到它）。
   要用租约模式，需要给合成器打补丁按连接器名字出租，或者等阶段 C 的面板驱动设 `non_desktop`。
2. 模拟器用的内核需要 `DRM_VIRTIO_GPU`（+ `VIRTIO_INPUT`）：可以是内建，也可以是模块（§4）。

### 5.4 monado-pico

1. 合入 `PICO_SWAN_VIEW_ROT`（`pkgs/monado-pico/pico_swan-view-rotation.patch`）。
2. 合入 `direct_wayland_dumb` 目标（`pkgs/monado-pico/lease-dumb-scanout-target.patch` + `comp_window_direct_wayland_dumb.c`）：现在是本目录的包在构建时加进去的。
3. bypass 帧的双眼布局、眼图旋转方向：上机确认后改 profile 里的默认值。
4. DPU 模式的 DFS 网格和帧内元数据（`docs/05` §4）。
5. `monado-graceful-signals.patch`：早先有一轮里 `systemctl --user stop monado.service` 等到 90 秒超时才被 SIGKILL（当时 Monado 的窗口不可见、呈现阻塞）。
   窗口问题修掉之后没有再出现：两个场景里 `没有单元是靠超时后 SIGKILL 停下来的` 都通过（Monado 各停了两次）。

## 6. Monado 换数据源：从 copro-sim 换成经 copro 驱动的模拟 Vivian（Stage B）

> 现状（2026-12-15）：本目录的场景仍用 copro-sim。devtools 的模拟器已按下面的做法换过来：`vivian-qemu` 系列后端用 `PICO_SWAN_SOURCE=device`、
> 不用垫片（`devtools/local/pkgs/psl-emu-copro/vivian-qemu.env`），`psl displaytest` 的 M1–M3 都跑在这些后端上（[ROADMAP](../ROADMAP.md)）。

`pico_swan` 的 `sim` 源就是真机源的代码路径，区别只在"设备节点在哪"。现在 QEMU 里的做法（`tests/guest/run.sh` 的 `sim_on`）：

```
psl-copro-sim.service（用户态模拟器） ← LD_PRELOAD=/usr/lib/psl-copro-sim/shim.so 把 /dev/literpc*、/dev/lq 转给它
monado.service 的环境（/run/psl-comptest-env/monado-sim.env，由 20-psl-sim.conf 读取）：
  LD_PRELOAD=…/shim.so  COPRO_SIM_DIR=/run/copro-sim  PICO_COPRO_SYSFS=/run/copro-sim/sysfs/
  PICO_SWAN_SOURCE=sim  PICO_SWAN_ENABLE=1
```

换成 Stage B 的设备模型（QEMU 的 `vivian-ep` + 自写的 copro 驱动，客体里出现真的 `/dev/literpc*`、`/dev/lq`）时，Monado 这一侧要改的只有环境：

| 项 | 现在（copro-sim） | 换成 copro 驱动 |
|---|---|---|
| `LD_PRELOAD`、`COPRO_SIM_DIR`、`PICO_COPRO_SYSFS` | 设 | **去掉**（用真的设备节点和 sysfs） |
| `PICO_SWAN_SOURCE` | `sim` | `device`（或不设：默认值） |
| `PICO_SWAN_ENABLE` | `1`（垫片不拦截 `access("/dev/lq")`） | 可以去掉：`/dev/lq` 存在时 builder 自动参与 |
| `psl-copro-sim.service` | 启动 | 不启动 |
| 设备节点权限 | — | `psl` 用户要能读写 `/dev/literpc*`、`/dev/lq`（udev 规则或 mdev 配置；没有 devtmpfs 时节点由 mdev 建） |
| 时钟 | sim / 合成源默认用 CLOCK_MONOTONIC | 真机源默认按 QTimer 对时（`PICO_SWAN_HOST_CLOCK`）；设备模型里 Vivian 时间戳的时基要和它一致，否则预测时刻会被判为偏离 |
| 显示相关（`PICO_SWAN_DISPLAY_MODE`、`PICO_SWAN_VIEW_ROT`、上屏方式） | 由 `psl-xr-env` 生成 | 不变 |

也就是：本目录的测试脚本里把 `sim_on` 换成"加载 copro 驱动模块 + 等 `/dev/lq` 出现"，不写 `monado-sim.env`；其余（会话、合成器、像素断言）不用动。
QEMU 命令行要多一个 `-device vivian-ep,…`，内核要带 Stage B 的驱动（或作为模块放进 initramfs / rootfs）——这两样在 `tests/run-qemu.sh` 和
`tests/in-container/orchestrate.py` 里各加一个参数即可。检查项里"copro-sim 收到了追踪 START"要换成设备模型 transcript 里对应的那一行。

## 7. 没有验证的 / 真机前还缺的

没有验证（QEMU 里验证不了，或者这一轮没有做）：

| 项 | 为什么没验证 |
|---|---|
| 租约 + Vulkan 驱动扫描输出（上游的 `direct_wayland`，`LEASE_SCANOUT=vulkan`） | 需要 `VK_KHR_display` + `VK_EXT_acquire_drm_display`，lavapipe 没有。QEMU 里验证的是 `dumb` 那条；租约本身（协议、sway 出租、连接器、模式选择、KMS 上屏）是验证过的，没验证的只是"由 Vulkan 驱动把图像送进帧缓冲"这一段 |
| `LEASE_SCANOUT=auto` 选到 `vulkan` 的那个分支 | 同上，本目录的环境里走不到。`psl-xr-env` 的选择逻辑只在包的 `check()` 里用假的探测程序测过。2026-12-13 在模拟器可选的 Venus 路线上走到了：Venus 报告了这三个扩展，`auto` 选了 vulkan，但 virtio-gpu 上 `vkCreateSwapchainKHR` 返回 `VK_ERROR_FEATURE_NOT_PRESENT`（宿主没有 dma-buf），Monado 退出；Venus 下因此固定 `LEASE_SCANOUT=dumb`。见 [gpu-venus.md](../docs/simulator/gpu-venus.md) §8.3。真机 GPU 上仍没有验证 |
| 有 VT 的内核上的 `psl-compositor-vt.service` | 本目录的测试内核没有 VT。devtools 在 Stage B 的 emu 内核（有 VT 和 fbcon）上跑过：不先切到 tty7 会话就不活跃、sway 超时退出；0.1.0-4 的单元加了 `ExecStartPre=+/usr/bin/chvt 7`（和 devtools 临时用的 drop-in 相同），**这个版本的单元本身还没有在有 VT 的内核上跑过** |
| 显示驱动在开机之后才加载的情况 | 启动条件只在启动时判断一次；约定由加载驱动的一方 `systemctl start`，没有实测 |
| 驱动拒绝自定义模式时的行为 | `nopatch` 场景里 virtio-gpu 接受了自定义模式（§3.5）。拒绝时脚本只告警、输出保持原模式、会话照样起来——这个分支没有被触发过 |
| 一个输入设备都没有 | 本目录一直带着 `virtio-keyboard-pci`。devtools 在 emu 上实测：没有输入设备时 sway 的 libinput 后端启动失败。本目录没有为它加场景，也没有改合成器去容忍这种情况 |
| `direct_wayland_dumb` 在真实 KMS 驱动上 | 只在 virtio-gpu 上跑过；`msm_drm` 是否支持租约下的 modeset 和 dumb buffer 不知道（`docs/04` §4） |
| 帧节奏、延迟、性能 | 本目录的 TCG + 软件渲染下一帧要几秒，只验证了画面正确，没有任何时序结论。交互式模拟器的 profile（HVF；Venus 经 `profile-gpu.py`）里的实测见 [M5.11 结果](../docs/simulator/m511-results.md) 第 10–12 节和 [gpu-venus.md](../docs/simulator/gpu-venus.md) §8.6；那也是模拟环境，不代表真机 |
| 镜片畸变（DDC 表） | 表不进仓库，QEMU 里 `PICO_SWAN_DDC_DIR` 没设，色块边界是直的 |
| GPU 路线（Turnip / libhybris） | 只有静态分析（`docs/04`） |
| 数据源换成经 copro 驱动的模拟 Vivian（Stage B） | 本目录用的是 copro-sim；怎么换见 §6，本目录没有实测。devtools 的模拟器已经这样跑（`vivian-qemu` 系列后端，`PICO_SWAN_SOURCE=device`，见 `devtools/local/pkgs/psl-emu-copro/vivian-qemu.env`），M1–M3 的 displaytest 都在它上面通过 |
| `psl-bddisplay` 的两个 ioctl | 请求号来自静态分析，默认只演练（不带 `--commit` 不发） |

真机前还缺的：`non-desktop` 在真机内核上的来源（§5.3）、bypass 帧的双眼布局和旋转方向、DPU 模式的 DFS 与帧内元数据、2D 窗口变成 XR 图层
（overlay 应用）、背光和刷新率切换（经协处理器，`docs/05`）。
