# 方案选择：怎样把 Wayland 的二维窗口放进三维空间

> 2026-12-22 起会话默认用空间外壳（[05-shell.md](05-shell.md)）。这里选定的结构没有变：每个窗口一块虚拟显示器，`psl-spaced` 抓下来作为图层交给 Monado。窗口怎么摆、怎么操作改由外壳的规则决定。

对应 [路线图](../../ROADMAP.md) 的 M5。全部工作只在 arm64 容器和 QEMU（TCG，软件渲染）里做，没有真机，结论等级都是合成测试。
坐标系、时间和帧号照 [模拟器的共同约定](../../docs/simulator/conventions.md)。标记：**[QEMU]** 是本目录在 QEMU 里验证过的，
**[容器]** 是只在容器里验证过的，**[假设]** 是没有证据的设定，**[没做]** 是这一轮没有做的。

## 1. 约束

| 约束 | 来源 | 对方案的含义 |
|---|---|---|
| 头显连接器只能由 Monado 一个程序写 | `compositor/docs/01-architecture.md` §1（DFS、元数据、畸变都要在最后一遍渲染里做） | 二维窗口不能直接上屏，只能作为图层交给 Monado |
| 会话和 DRM 的主人是 sway | `compositor/` 已有的会话、测试和单元 | 不换合成器，不改它的配置和测试 |
| QEMU 里只有软件渲染（写这一节时） | sway 用 pixman，Monado 用 lavapipe。2026-12-13 起模拟器另有可选的 Venus 路线，Monado 的合成跑在 Apple GPU 上，本目录的窗口和租约场景照样通过（[gpu-venus.md](../../docs/simulator/gpu-venus.md) §8.3）；sway 仍是 pixman | 窗口内容只能走 CPU 内存（wl_shm），不能依赖 dmabuf 和 GPU |
| 依赖要能从锁定的软件源装上或自己打包 | `stages/stageA` 的锁定数据库 | Rust 工具链、Godot 这类大依赖尽量不要 |
| 输入要能脚本化 | 测试要自动跑 | 操作入口要有命令行，键盘操作要走真实的输入设备 |

## 2. 比较过的做法

| 做法 | 怎么做 | 结论 |
|---|---|---|
| wlx-overlay-s（内含 WayVR） | OpenXR overlay 应用，抓屏或自带小合成器，窗口变成 XR 里的面板 | 不选。Rust，依赖多，不在锁定的软件源里，要自己打包一整条工具链。它的交互以手柄射线为主，脚本化入口要另外加。这一轮没有打包和试跑，所以它在软件渲染下能不能用也不知道 |
| wxrd（xrdesktop） | 基于 wlroots 的独立合成器，输出是 OpenXR 图层 | 不选。依赖 gulkan、gxr、xrdesktop 一串库，都不在软件源里。它自己当合成器，和现有的 sway 会话是两套 |
| Stardust XR | 自成体系的 XR 显示服务器 | 不选。取代的是整个桌面模型，范围比 M5 大 |
| 自己写一个 wlroots 合成器，每个窗口直接变成 quad 图层 | 实现 xdg-shell、座位、输入、每个窗口单独渲染到纹理 | 不选。要重做 sway 已经做好的窗口管理、输入和弹出菜单，代码量在几千行，还会和 sway 争会话 |
| **sway 的虚拟输出 + 抓屏 + quad 图层** | 每个窗口全屏放在 sway 的一个虚拟输出上；一个小程序把每个输出抓下来，作为 OpenXR 的 quad 图层交给 Monado | **选它。** 见下 |

`compositor/docs/01-architecture.md` §3 当时的设想就是最后这一种，只是“抓屏变图层”那一半留给了 wlx-overlay-s。这里自己写了这一半。

选它的理由：

1. **代码量小。** 新写的只有一个 C 程序 `psl-spaced`（约两千行，其中 Vulkan 和 OpenXR 的初始化沿用 `compositor/src/psl-xr-bars`）、
   一个几十行的命令行客户端和两个 shell 脚本。窗口管理、键盘焦点、弹出菜单、输入法、剪贴板都还是 sway 的。
2. **依赖都已经在。** sway 1.12（wlroots 0.20）自带虚拟输出和 `ext-image-copy-capture-v1`。协议文件在 wayland-protocols 里。
   OpenXR、Vulkan 的加载器和头文件已经在 SDK 镜像里。没有新增任何构建依赖。
3. **软件渲染能跑。** 抓屏用 wl_shm，上传是一次 CPU 拷贝，图层由 Monado 的常规路径合成 [QEMU]。
4. **不影响现有会话。** 包只往 `/etc/psl/compositor/sway.d/` 放一个按键配置，单元默认不启用。`compositor/` 的 rootfs 里没有这个包。
5. **每个窗口的像素尺寸可以单独定。** 虚拟输出的模式就是窗口的像素尺寸，改尺寸就是改模式。

代价和限制：

- 一个虚拟输出上的窗口由 sway 平铺。应用自己再开的顶层窗口（对话框、第二个窗口）会和主窗口挤在同一个输出上。
  第二阶段的“多个窗口共用一个显示器”用的就是这个行为 [QEMU]。
- 窗口内容多一次拷贝（合成器 → 共享内存 → Vulkan 暂存缓冲 → 交换链图像）。有 GPU 之后应当换成 dmabuf [没做]。
- `psl-spaced` 现在是 Monado 的普通（主）会话。它运行的时候别的 OpenXR 应用进不来。要和 XR 应用共存，得改用
  `XR_EXTX_overlay` [没做]。
- 指针不认识空间。鼠标在 sway 的输出布局里移动，从一个窗口移到另一个窗口靠的是虚拟输出在布局里的左右相邻关系，
  和窗口在空间里的位置无关 [没做：按视线或射线定位指针]。

## 3. 结构

```
systemd 用户会话（psl）
 └─ sway（psl-compositor.service，compositor/ 的会话，不改）
     ├─ 头显连接器 ── Monado 全屏窗口（窗口上屏），或者租给 Monado（DRM 租约）
     ├─ 虚拟输出 HEADLESS-n ── 浏览器（全屏，1280×800）      ┐
     ├─ 虚拟输出 HEADLESS-n ── 终端（全屏，1024×768）        ├─ 每个窗口一个，由 psl-desktop-session 建
     └─ 虚拟输出 HEADLESS-n ── 文件管理器（全屏，1024×768）  ┘
 ├─ psl-desktop.service：psl-spaced
 │     · Wayland 客户端：对每个虚拟输出开一个 ext-image-copy-capture 会话，画面有变化时拿到一帧（wl_shm）
 │     · OpenXR 客户端：每个窗口一条交换链（会话开始时按 2048×1536 建好，内容显示在它的一个子矩形里），
 │       画面变了才上传；每帧提交每个窗口一个 XrCompositionLayerQuad。环境混合模式用运行时首选的
 │       （MR 打开时是 Alpha 混合，背景透明；否则不透明）
 │     · 布局：每个窗口的位姿、宽度、锚点、是否固定、像素尺寸；每次改动都写回布局文件
 │     · 控制接口：unix 套接字上的文本命令（psl-spacectl）
 ├─ psl-desktop-apps.service：psl-desktop-session（建虚拟输出、启动应用、把输出交给 psl-spaced）
 │     └─ mako（通知守护进程，可选）：通知画在一个专门的虚拟输出上，有通知时这个输出作为窗口 notifications 显示
 └─ monado.service（monado.socket 按需启动，pico_swan 驱动）
```

| 文件 | 作用 |
|---|---|
| `/usr/bin/psl-spaced` | 上面说的守护进程。源码 `src/psl-spaced/psl-spaced.c`，命令列表在 `handle_command()` 前面的注释里 |
| `/usr/bin/psl-spacectl` | 给 `psl-spaced` 发一条命令并打印回答 |
| `/usr/bin/psl-desktopctl` | 用户入口。认识“当前窗口”（键盘焦点所在的那个），改像素尺寸时同时改虚拟输出的模式，切换焦点 |
| `/usr/lib/psl-desktop/psl-desktop-session` | 启动和停止应用及其虚拟输出 |
| `/etc/psl/desktop/apps.conf` | 启动哪些应用：窗口标识、app_id、默认像素尺寸、命令 |
| `/etc/psl/desktop/launcher.conf`、`/usr/lib/psl-desktop/psl-launcher-menu` | 第二阶段：启动器列出的应用，和启动器的菜单 |
| `/usr/lib/psl-desktop/settings.sh`、`psl-settings-menu`、`~/.config/psl-desktop/settings`、`~/.config/psl-desktop/launcher.conf` | 第三阶段：设置的读写规则、设置的菜单、用户的设置和用户自己的启动器列表 |
| `/usr/lib/psl-desktop/psl-notify-hook` | 第三阶段：有通知时把画通知的虚拟输出交给 `psl-spaced` 显示，通知没了收起 |
| `/etc/psl/desktop/default-layout` | 默认布局 |
| `/etc/psl/compositor/sway.d/50-psl-desktop.conf` | 键盘和鼠标滚轮的绑定 |
| `~/.local/state/psl-desktop/layout` | 保存的布局 |
| `psl-desktop.target` | 整个空间桌面。默认不启用，`systemctl --user enable psl-desktop.target` 之后随图形会话启停 |

第二阶段加进 `psl-spaced` 的部分在 `src/psl-spaced/space.h` 里（帧时钟、输入、交互规则、事件流、平面锚点、虚拟键盘面板），
都是不设环境变量就不起作用的。见 [03-interaction.md](03-interaction.md)。

两种上屏路径（窗口、DRM 租约）对 `psl-spaced` 没有区别。它只和 Monado 说 OpenXR，上屏方式由 `compositor/` 的 `psl-xr-env` 决定。

交换链预先建好而不是按需建，最初是因为在 QEMU 的 DRM 租约路径上，运行中创建交换链会让 Monado 等待超时后崩溃。那个崩溃
`compositor/` 已经修了（`monado-pico 25.1.0-11` 起），运行中创建现在是通的 [QEMU]。预先建好的做法第三阶段决定保留，理由换了：
Monado 默认只等 10 秒，慢的渲染路径上不够，而创建失败对 `psl-spaced` 是致命的（退出后由 systemd 重新拉起）。
详见 [04-mr-hold-notify-settings.md](04-mr-hold-notify-settings.md) 第 1 节。
预先建好之后，改窗口的像素尺寸只是换一个子矩形，不碰交换链。子矩形的右边和下边各多上传一列、一行重复的像素，
这样边缘处的纹理过滤不会采到矩形外面的内容。

## 4. 应用的选择

| 应用 | 选了什么 | 理由 |
|---|---|---|
| 终端 | foot 1.28 | 已经在阶段 A 的 rootfs 里，原生 Wayland，启动快 |
| 文件管理器 | Thunar 4.20 | GTK3，原生 Wayland，在锁定的软件源里。依赖比 Nautilus、Dolphin 小。pcmanfm 在软件源里只有 GTK2 版本，只能跑在 X11 上 |
| 浏览器 | NetSurf 3.11 | 独立的浏览器，自带排版引擎（HTML、CSS，JavaScript 支持有限）。GTK3，原生 Wayland，不需要 GPU，在锁定的软件源里，装上只多几个小库 |

浏览器是三个里面最需要说明的。软件源里还有 Firefox、Chromium、Epiphany（WebKitGTK）。它们的引擎完整得多，也都需要更多内存和启动时间。
这一轮没有试它们，所以它们在这个模拟环境里能不能启动、要多久，没有结论 [没做]。NetSurf 打开本地页面没有问题 [QEMU]，但它不能代表
现代网页的兼容性。三个应用都不经过 Xwayland。

装这三个应用给测试 rootfs 增加了 55 个包（GTK3、图标主题、xfconf 等），清单在 `rootfs/packages.lock`。

## 5. 窗口在空间里的表示

- 窗口位姿就是约定文档里的“窗口系”相对锚点坐标系的位姿：原点在窗口中心，+X 向右，+Y 向上，窗口面朝 +Z。这也正好是
  OpenXR quad 图层的位姿定义，所以直接提交，不做换算。
- 锚点（`anchor`）有两种：`room` 是房间系，对应 OpenXR 的 STAGE 空间；`head` 是头显系，对应 VIEW 空间。默认都是 `room`。
  Monado 配 `pico_swan` 驱动时提供 STAGE 空间 [QEMU]。运行时不提供 STAGE 的话退到 LOCAL，`psl-spacectl status` 会写明。
- 大小有两个量。`width` 是窗口在空间里的宽度，单位米，高度按像素的宽高比算。`pixels` 是虚拟输出的像素尺寸。前者决定看起来多大，
  后者决定里面能放多少内容。
- 固定（`pinned`）：固定了的窗口拒绝一切改变位姿、大小和锚点的命令，直到取消固定。

操作和它们的入口：

| 操作 | 命令（`psl-desktopctl`） | 键盘 | 验证 |
|---|---|---|---|
| 摆放到指定位置 | `move 窗口 X Y Z`、`orient 窗口 偏航 俯仰` | 无 | [容器]，没有单独的 QEMU 检查项 |
| 拖动 | `slide 窗口 DX DY DZ`（沿窗口自己的右、上、朝向观察者的方向），`moveby`（沿锚点坐标系的轴） | Super+方向键（左右上下各 10 厘米），Super+PageUp / PageDown（远近） | [QEMU]，方向键左右和上 |
| 缩放 | `scale 窗口 倍数`、`width 窗口 米` | Super+等号（1.25 倍）、Super+减号（0.8 倍） | [QEMU] |
| 改像素尺寸 | `pixels 窗口 宽 高` | 无 | [QEMU] |
| 转向 | `turnby 窗口 度`、`face 窗口`（转到正对头显） | Super+方括号、Super+F | [容器] 只跑过命令，没有检查项 |
| 固定 | `pin 窗口 0\|1\|toggle` | Super+P | [QEMU] |
| 换锚点 | `anchor 窗口 room\|head`（按当前头部位姿换算，窗口不跳） | 无 | [没做] 没有测试 |
| 切换键盘焦点 | `focus 窗口\|next\|prev` | Super+Tab | [QEMU] |
| 鼠标滚轮缩放 | 同 `scale` | Super+滚轮 | [没做] 测试里没有鼠标设备 |

`窗口` 可以写 `focused`，意思是键盘焦点所在的窗口。键盘操作都作用在它上面。

## 6. 布局文件

文本，一行一个窗口，写法见 `/etc/psl/desktop/default-layout`：

```
# psl-desktop layout v1
window id=browser anchor=room pinned=0 pos=0.000000,1.800000,-1.600000 ori=0.000000,0.000000,0.000000,1.000000 width=0.900000 pixels=1280x800
```

- 每次改动都立即写回（先写临时文件，`fsync`，再改名）。退出时再写一次。
- 启动时读 `~/.local/state/psl-desktop/layout`。文件不存在或者格式不对，就用 `/etc/psl/desktop/default-layout`，并在日志和
  `status` 里写明原因。默认布局也读不出来时按内置规则排在一段弧上。格式不对的文件整份不用，不会只用其中一部分。
- 布局按窗口标识对应。布局里有而这次没有启动的窗口保留着，下次启动还在原处。
- 会话重启之后应用是重新启动的，恢复的是每个窗口的位姿、宽度、像素尺寸、锚点和固定状态。应用内部的状态（打开的页面、目录、
  终端里的内容）不恢复 [没做]。

默认布局是上下两排：浏览器在正前方 1.6 米、中心高 1.80 米，终端和文件管理器在它下面左右各一个。没有排成一横排，是因为模拟环境里
头部按合成轨迹左右摆动约 23°，一横排的三个窗口在摆到头的时候会有一个整个离开一只眼的视野。

## 7. 和共同约定的对应，以及没有对上的地方

| 约定 | 这里的做法 |
|---|---|
| 空间坐标系、四元数顺序、单位 | 一致。布局文件、控制命令、帧日志都用它 |
| 窗口系，窗口位姿相对房间系 | 一致（`anchor=room`）。另外多了一种相对头显系的锚点 |
| 房间系对应 STAGE | 一致 |
| 模拟时间、录制文件 | 第二阶段接上了，默认关闭。设 `PSL_SPACED_SIM_CLOCK` 时 `psl-spaced` 连驱动的帧时钟端口，每出一帧让录制前进一帧，头部位姿、注视、手、手柄都来自录制。不设时和第一阶段一样（合成轨迹，客体的单调时钟） |
| `events` 流里的窗口移动事件 | 第二阶段做了。桌面自己写 `events` 流，窗口用布局里的窗口标识 |
| 虚拟房间文件、窗口锚点 | 第二阶段做了。`anchor=plane:<平面 id>` 引用房间文件里的平面，位置是面内偏移 |
| 显示帧号 | 回放时事件和帧日志里的帧号是录制的帧号（第 F 帧对应模拟时间 (F − 1) × 帧间隔）。不回放时没有用 |

这三项的做法写在 [03-interaction.md](03-interaction.md)。

## 8. 第二阶段加的东西和仍然没有做的

第二阶段做了：回放录制的头部位姿和输入、注视加捏合和手柄射线加扳机拖窗口、事件流、贴在房间平面上的窗口、启动器、虚拟键盘、
多个窗口共用一个虚拟显示器、DPU 链路模式下的桌面。做法见 [03-interaction.md](03-interaction.md)，验证见 [02-verification.md](02-verification.md) 第 7 节。

多个窗口共用一个显示器没有引入新的结构。本来每个空间窗口就是一个虚拟输出，上面是 sway 的一个工作区。
`psl-desktopctl launch <名字> --on <窗口>` 只是把新应用启动到那个工作区上，sway 把它和原有的窗口平铺。空间里仍然是一个 quad。

DPU 链路模式对 `psl-spaced` 是透明的：链路帧的尺寸和眼图的旋转都在 Monado 的 `pico_swan` 驱动里（`PICO_SWAN_DISPLAY_MODE`、
`PICO_SWAN_VIEW_ROT`，由 `compositor/` 的配置给出），应用看到的只是推荐的眼图尺寸从 1776×3840 变成 2176×2080。这里没有改代码，只加了验证。
要注意的是 `hmd-dpu` 这个配置输出的是普通图像。Vivian 在 DPU 模式下要的是 DFS 布局加帧内元数据，那是 `hmd-dpu-dfs`（实验格式），
桌面没有在那个配置下跑过。

第三阶段做了（[04-mr-hold-notify-settings.md](04-mr-hold-notify-settings.md)）：回放场景走 DRM 租约、桌面叠在透视画面上（MR，Alpha 混合模式）、
回放停在指定帧时的画面、通知（mako）、设置的最小入口。

仍然没有做：蓝牙外设、Android 兼容层里的应用、和别的 XR 应用共存。窗口里的指针（注视或射线落点转成指针事件）和双手缩放，旧规则没有，空间外壳做了，见 [05-shell.md](05-shell.md) 4.5、5.6。
原因写在 README 第 5 节。
