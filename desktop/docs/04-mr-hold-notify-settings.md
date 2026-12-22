# 第三阶段：租约上的回放、MR 桌面、回放中途的画面、通知、设置

> 2026-12-22 起会话默认用空间外壳（[05-shell.md](05-shell.md)）。第 4、5 节的 mako 和设置菜单是旧规则的；用外壳时通知和设置由 `psl-shell` 管。前三节两边共用。

这份文档写第三阶段加的东西是怎么做的。验证的办法在 [02-verification.md](02-verification.md) 第 8 节，跑出来的结果在 [README](../README.md) §3B。
结论等级都是合成测试（容器和 QEMU，软件渲染）。标记同 01：**[QEMU]**、**[容器]**、**[假设]**、**[没做]**。

## 1. 运行中创建交换链，和“预先建好”的去留

第一阶段在 DRM 租约路径上看到：`psl-spaced` 运行中调 `xrCreateSwapchain`，Monado 等 10 秒超时，之后在出错路径上崩溃。当时的规避办法是
会话一开始就给布局里的每个窗口按 2048×1536 建好交换链。

`compositor/` 后来查清并修了那个问题（`compositor/README.md` §3.10，`monado-pico 25.1.0-11` 起）：

- 超时之后 Monado 不再崩溃。调用仍然失败，客户端拿到 `XR_ERROR_RUNTIME_FAILURE`。
- 环境变量 `PSL_VK_CMD_WAIT_ATTEMPTS=<秒>` 可以把那次等待放长。不设时还是 10 秒。

**在这个模拟环境里，运行中创建交换链现在是通的 [QEMU]。** 回放场景里有 7 条交换链是出帧之后才建的（虚拟键盘的面板、启动器开的三个窗口、
设置的菜单、设置里加的应用、通知的面板）。窗口上屏路径不用设那个变量；租约路径和 MR（双倍宽）下一帧要几十秒到一分多钟，测试给
`monado-service` 设了 `PSL_VK_CMD_WAIT_ATTEMPTS=1800`。

**预先建好的做法保留，理由不再是“规避崩溃”，而是“创建失败的代价大，而默认配置下它确实会失败”：**

| 理由 | 依据 |
|---|---|
| 默认的 10 秒在慢的渲染路径上不一定够 | 那个变量是测试环境里放宽用的，设备的默认配置里没有它。租约场景最后有一步只作观察、不计入通过与否：不设这个变量，运行中用启动器新开一个窗口。跑过两次，一次创建超时（Monado 报 `VK_TIMEOUT`，`psl-spaced` 报 `xrCreateSwapchain failed`），一次在 10 秒内建成了。成不成取决于它正好撞上合成器一帧的哪一段 **[QEMU，各一次]** |
| 创建失败时 `psl-spaced` 退出重启 | `psl-spaced` 把 OpenXR 调用失败当成致命错误：退出，由 systemd 按 `Restart=on-failure` 重新拉起，从运行时目录里的记录把窗口接回来。上面超时的那一次看到的就是这个过程，Monado 没有跟着崩（`compositor/` 的修补起作用了）。重新起来这一段现在有一项确定的检查：杀掉 `psl-spaced`，它被拉起一次，三个窗口接回原来的虚拟显示器，画面回到按布局算出的位置上，三个应用和 Monado 的进程号不变 **[QEMU]** |
| 失败的那一次要开的窗口没开成，其余窗口要等 `psl-spaced` 回来 | 启动命令因为等不到回答而失败，留下一个没有应用的空窗口（观察到的）。`psl-spaced` 退出到重新提交图层之间屏上没有窗口，这一点是从过程推出来的，没有截屏 **[假设]**。布局里已有的窗口预先建好，就不会在运行中走到创建这一步 |
| 改窗口的像素尺寸不用重建 | 内容显示在交换链的一个子矩形里，改尺寸只是换子矩形。这一条和运行时快慢无关 |

代价是内存：每个窗口的交换链按 2048×1536 分配（每幅图像 12.6 MB，外加一块同样大的暂存缓冲），比窗口实际的像素尺寸大。
真机上有了 GPU、一帧只要几毫秒之后，创建不会超时，应当改成按实际尺寸按需建 **[没做]**。

预先建好只管得到布局里已有的窗口。启动器新开的窗口、第一次显示的面板仍然是运行中建的，在慢的路径上、默认的等待下仍然可能失败。
这要靠运行时那边的等待时间解决（README §6.1），`psl-spaced` 这边没有做“失败后在进程里重试”。

**顺带修掉的一个问题。** 第一次看到上面那个失败过程时，三个应用的进程号也变了：应用单元对 `psl-desktop.service` 写的是 `Requires=`，
systemd 重启 `psl-spaced` 时把应用单元也重启了，三个应用全部重来。这和单元文件注释里写的本意（窗口接着用）相反。
`psl-desktop-apps.service` 改成了 `Wants=`。上面那项“杀掉 `psl-spaced`”的检查就是为它加的。

`psl-spaced` 的代码没有因为这一节改逻辑，只改了注释。

## 2. MR 桌面：Alpha 混合模式

`compositor/` 的 MR 输出见 `compositor/docs/08-mr-alpha.md`：`PROFILE=hmd-bypass-mr` 时链路帧是 7104×3840，左半是乘过 Alpha 的画面，
右半是 Alpha 图；运行时向应用报告 `ALPHA_BLEND`（首选）和 `OPAQUE`。**这个载体是那边的实验格式**，这里只是用它。

`psl-spaced` 这边改了一处：环境混合模式不再写死成 `OPAQUE`。

- 启动时问运行时支持哪些模式（`xrEnumerateEnvironmentBlendModes`），用运行时排在最前面的那个（在 `ALPHA_BLEND` 和 `OPAQUE` 里选）。
  MR 关着时运行时只报 `OPAQUE`，行为和以前一样。MR 开着时自动用 `ALPHA_BLEND`。
- `PSL_SPACED_BLEND=opaque|alpha|auto` 可以指定。指定的模式运行时不支持时记一行日志，照运行时的首选来。
- `psl-spacectl status` 多一行 `display blend=alpha offered=alpha,opaque`。帧日志每条多一个 `blend`。

窗口的图层没有改：

- 四边形图层不带 `XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT`。Monado 对不带这个标志的图层用不含 Alpha 的图像视图，
  所以窗口盖住的地方 Alpha 是 1，和抓到的像素里第四个字节是什么无关。
- 没有窗口的地方 `psl-spaced` 什么都不提交。Monado 在 MR 打开时把中间图像清成 Alpha 0，所以那里左半是 0、右半是 0。

也就是：窗口是不透明的矩形，背景全透明，透出来的是相机画面。窗口本身半透明、窗口带圆角或阴影，都 **[没做]**。
和相机画面的混合在别的模块里做，这里只看合成器输出的链路帧。

**DPU 加 MR（`hmd-dpu-mr`）没有跑 [没做]。** 那个配置同时打开 DFS 压缩，链路帧里窗口的位置要按 DFS 的分区换算，检查器没有做这一步。

## 3. 让回放停在指定帧

目的是给“回放进行中”的某一帧截屏。Monado 的合成器不是帧时钟的拥有者，软件渲染下它出一帧的时间里 `psl-spaced` 已经走过了几十帧，
不停下来就说不清屏上是哪一帧。做法和 `simulator/` 的房间应用的 `--hold-frames` 等价，由 `psl-spaced` 自己实现：

| 命令 | 作用 |
|---|---|
| `psl-spacectl simclock hold 95,221` | 登记要停住的帧（录制的帧号，要在走到之前给，最多 16 个） |
| `psl-spacectl simclock release` | 放行，从下一帧接着走 |
| `psl-spacectl simclock status` | 末尾多了 `held=<帧号>`（0 是没停）和 `holds_done=<放行过几次>` |

走到登记的帧时：这一帧照常处理（读输入、算交互、提交图层），之后 `psl-spaced` 不再给帧时钟发 `step`，也不读输入，但照常每帧提交图层。
状态和 `simclock start` 之前一样，只是停在中间的一帧上。驱动的头部位姿跟着帧时钟，所以停住期间 Monado 取到的头部位姿就是这一帧的，
合成器重复画的也就是这一帧。等它出了几帧之后截屏，屏上的画面对应的应用帧就是确定的。

停住不改变回放的结果：事件流里没有多出或少掉任何一条（测试里第二次回放带着两次停住，事件文件和不停住的第一次逐字节相同）。
帧日志每条多了一个 `live`：这一帧有没有读输入。停住期间的帧 `sim_frame` 不变、`live` 是 `false`。

## 4. 通知

用的是软件源里现成的 mako 1.11（原生 Wayland，用 layer-shell 把通知画在指定的输出上；它的依赖已经都在三个应用的依赖闭包里，
只多装这一个包）。`notify-send` 来自 libnotify，本来就是 Thunar 的依赖。

```
应用 ──(org.freedesktop.Notifications，会话总线)──> mako ──(layer-shell)──> 虚拟输出 HEADLESS-n（480×160，只画通知）
                                                     │ on-notify
                                                     └──> psl-notify-hook ──> psl-spacectl attach notifications HEADLESS-n
                                                                               ……通知都没了之后 detach
```

- `psl-desktop-session start` 在应用都起来之后再建一个虚拟输出，写一份 mako 的配置（`$XDG_RUNTIME_DIR/psl-desktop/mako.conf`：
  画在这个输出上，一次显示一条，占满输出的宽度，默认 10 秒后消失）并启动 mako。没有装 mako 时跳过，不算会话启动失败。
  `PSL_DESKTOP_NOTIFY=0` 关掉这一部分。
- mako 每收到一条通知运行一次 `/usr/lib/psl-desktop/psl-notify-hook`：把那个输出作为窗口 `notifications` 交给 `psl-spaced`，
  然后每秒问一次 mako 还剩几条（`busctl` 调 `fr.emersion.Mako.ListNotifications`），剩 0 条就 `detach`。同一时间只有一个钩子在守（`flock`）。
- 所以没有通知的时候空间里没有这个面板，窗口表里它是 `output=-`。有通知时它和别的窗口一样是一个四边形图层。

窗口标识 `notifications` 在 `psl-spaced` 里是保留的，有三处和普通窗口不同：

| | 普通窗口 | `notifications` |
|---|---|---|
| 第一次出现时放在哪 | 启动器把它放到头的正前方 | 相对头显（`anchor=head`），在视野的右上方：(0.38, 0.33, −1.0) 米，宽 0.36 米。跟着头走 |
| 画的顺序 | 按窗口表 | 和虚拟键盘的面板一起，画在所有应用窗口上面 |
| 注视和射线 | 能选中、能抓 | 不参与：射线穿过去。它只是看的 |

它在布局文件里有自己的一行，可以用 `psl-desktopctl move notifications …`、`anchor notifications room` 等挪到别处，重启后还在那。
`psl-spacectl list` 里它带着 ` panel` 标记，`psl-desktopctl focus next`（Super+Tab）不会把键盘焦点切到它上面。

限制：

- 面板是整个 480×160 的输出。通知的文字少、mako 画的框不到 160 像素高时，下面空着的部分是黑的（不透明）。
- 通知上的按钮点不了：注视和射线没有转成指针事件（和别的窗口一样），面板自己也不接受射线。关掉通知用 `makoctl dismiss`，或者等它过期。
- 钩子靠每秒轮询知道通知没了，所以面板最多晚 1 秒收起。
- 换了别的通知守护进程，这套办法里“画在哪个输出上”和“还剩几条”两处要跟着改：它们用的是 mako 自己的配置项和 D-Bus 接口。
- 面板跟着头走这一点只在一个头部位姿下（偏航 −6°）看过画面。头在转的过程中它的画面没有检查。

## 5. 设置

范围是三项，都和启动器有关：

| 键 | 含义 | 默认 |
|---|---|---|
| `launch.distance` | 启动器开出的新窗口出现在头的正前方多远（米，0.3 到 5） | 1.20 |
| `launch.width` | 新窗口在空间里的宽度（米，0.1 到 5），或 `auto`：用启动器列表里那个应用自己的宽度 | auto |
| 启动器的列表 | 用户自己的一份，格式和 `/etc/psl/desktop/launcher.conf` 相同。有它就不用系统的那份 | 没有（用系统的） |

存在用户的配置目录里：`~/.config/psl-desktop/settings`（每行 `键=值`）和 `~/.config/psl-desktop/launcher.conf`。改了立即写盘
（先写临时文件再改名）。文件里的值不合法时那一项用默认值。布局里已经记着的窗口不受前两项影响，它回到上次的位置和大小。

入口有两个：

- 命令：`psl-desktopctl settings`（列出）、`settings get <键>`、`settings set <键> <值>`、`settings reset <键|all>`、
  `settings launcher list | add <名字> <宽x高> <宽度米> <命令…> | remove <名字> | reset`。不合法的值和没有的键被拒绝，原来的值不变。
- 菜单：`psl-desktopctl settings menu`，键盘上是 Super+逗号。和启动器的菜单一样，是出现在头前方的一个小终端窗口，
  按 1、2 把那一项换到下一个档位（距离 0.9 / 1.2 / 1.5 / 2.0 米，宽度 auto / 0.5 / 0.7 / 0.9 米），按 q 或 Esc 关闭。

读写规则在 `/usr/lib/psl-desktop/settings.sh` 里，`psl-desktopctl`、启动器的菜单和设置的菜单都引入它。`psl-spaced` 不知道设置的存在：
这三项都是在启动应用的那一刻由 `psl-desktopctl` 读出来、转成 `width` 和 `summon` 命令的。

限制：

- 只有这三项。默认布局、开机启动哪些应用、虚拟键盘、通知的位置和停留时间都不在设置里，还是改文本文件或者用移动窗口的命令。
- 菜单只能在固定的几个档位之间换，不能输入任意的数；启动器的列表只能用命令改。
- 设置的持久化只验证到“重启图形会话之后还在”。QEMU 的测试盘是只读快照，没有做过真正的重新开机。
