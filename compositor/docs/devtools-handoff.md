# 给 devtools 的对接说明：图形会话（合成器 + Monado 上屏）

> 现状（2026-12-15）：devtools 已把本目录的 `monado-pico` 配方并进 `local/pkgs/monado-pico`（补丁和头文件逐字节相同，pkgrel 另编，现在是 31）；
> `vivian-qemu.env` 已去掉 `XRT_COMPOSITOR_NULL`（§2）。stageA 钉着的是 `monado-pico-25.1.0-4`、`psl-compositor-0.1.0-4`。包和测试默认在 Builder VM
> 里构建，QEMU 场景用 Mac 上的原生 QEMU（[09-builder-vm-backend.md](09-builder-vm-backend.md)）。下文里“devtools 现在那个无显示的 25.1.0-1”
> “stageA 钉着 0.1.0-3 / 预装 25.1.0-3”“在 `psl-sdk:latest` 容器里构建”是写作时的状态。

写给 `devtools/`（`psl` 工具、软件包仓库、模拟器）。本目录没有改 devtools 的任何文件；下面是接入时要拿的东西和要改的地方。
全部结论来自 arm64 容器 + QEMU（TCG）；真机上没有验证过。验证记录见 `../README.md` §3。

## 1. 包：配方、已构建的包、依赖

配方按 `devtools/local/pkgs` 的风格写（`makepkg`，在 `psl-sdk:latest` 容器里构建），可以直接拿去当底稿。

| 包 | 配方 | 已构建的包（`compositor/out/repo/`，当前构建的文件名在 `<包名>.current`，哈希在 `SHA256SUMS`） | 进设备镜像 |
|---|---|---|---|
| `monado-pico` 25.1.0-22 | `pkgs/monado-pico/`（PKGBUILD + 13 个补丁 + 5 个新源文件） | `monado-pico-25.1.0-22-aarch64.pkg.tar.zst`（stageA 冻结的是 -4，文件也还在。本目录没有 -6、-7：这两个号 devtools 用过，跳过了；-9 是 MR 约定改动前的中间版本，-10 没有交换链出错路径的修补，-11 在多图层时 Alpha 全是 1） | 是（替换 devtools 现在那个无显示的 25.1.0-1） |
| `psl-compositor` 0.1.0-6 | `pkgs/psl-compositor/` + `src/psl-bddisplay/`、`src/psl-vk-instance-ext/` | `psl-compositor-0.1.0-6-aarch64.pkg.tar.zst`（stageA 冻结的是 0.1.0-4，文件也还在）。相对 -4：多三个配置文件 `hmd-dpu-dfs`、`hmd-bypass-mr`、`hmd-dpu-mr`，改了注释和 `docs/05`；`psl-compositor-outputs` 改了，重新读配置以后头显的输出不变样（-6） | 是 |
| `psl-compositor-tests` 0.1.0-8 | `pkgs/psl-compositor-tests/` + `src/psl-wl-fill/`、`src/psl-xr-bars/` | `psl-compositor-tests-0.1.0-8-aarch64.pkg.tar.zst` | 否（测试画面客户端 + 本目录的 QEMU 入口） |

目录里可能还留着旧版本的包文件（现在是 `psl-compositor-0.1.0-3`）：那是 stageA 的 `local-packages.txt`
按文件名和 sha256 钉住的，stageA 换到新版本后会被清掉。**以 `<包名>.current` 为准。** `psl-compositor` 0.1.0-2 / 0.1.0-3 有 §4.1 末尾说的
自定义模式回退的 bug，VT 单元也不会自己切到 tty7：用 0.1.0-4。

构建：`pkgs/build-pkgs.sh`（`PKGS="monado-pico"` 只构建一个；`--force` 全部重建）。源码从 `work/monado-pico/monado` 工作树和
`work/pico-copro` 复制，原目录不改。`monado-pico` 含逆向得来的代码，只能本地使用（同 devtools 的那个包）。

### 依赖

| 包 | depends | makedepends（SDK 里要有） | 可选 |
|---|---|---|---|
| `monado-pico` | `dbus glibc libgcc libstdc++ libusb systemd-libs vulkan-icd-loader zlib wayland libdrm` | `cmake ninja python eigen vulkan-headers glslang wayland-protocols` | `vulkan-driver`（QEMU 里是 `vulkan-swrast`）、`openxr` |
| `psl-compositor` | `sway bash systemd pambase monado vulkan-icd-loader kbd`（`kbd` 是为了 `chvt`） | `vulkan-headers` | `foot`、`grim`、`vulkan-swrast` |
| `psl-compositor-tests` | `wayland openxr vulkan-icd-loader bash systemd psl-compositor` | `wayland-protocols vulkan-headers` | — |

- 相对 devtools 现在的 `monado-pico`：`depends` 多 `wayland`、`libdrm`；`makedepends` 多 `wayland-protocols`
  （`psl-sdk:latest` 里现在没有它；本目录的构建脚本按 stageA 的锁从包缓存里装）。CMake 选项多 `-DXRT_HAVE_WAYLAND=ON -DXRT_HAVE_WAYLAND_DIRECT=ON`。
- 运行时在 rootfs 里要有的 Arch 包（stageA 已经全部集成进 `rootfs/packages.txt` 和它的锁）：
  `sway wayland libglvnd mesa vulkan-icd-loader vulkan-swrast openxr foot grim`。`seatd` 会被 wlroots 带进来，不要启用。
- 测试 / 诊断用（不进设备镜像，本目录的锁 `rootfs/packages.lock` 里）：`vulkan-tools`、`wayland-utils`。

### `monado-pico`：补丁清单、构建选项、版本号（**已定稿**，2026-12-11）

**2026-12-12 追加（帧号标记带，Stage B 帧接口）**：`pkgrel=5` 在下表之后多一个补丁和一个头文件，其余不变——
`frame-mark-band.patch`（最后一个打，改 `src/xrt/compositor/util/comp_render_gfx.c`，依赖前面的 `fast-path-no-timewarp-for-view-space.patch`）
和 `psl_frame_mark.h`（装到 `src/xrt/compositor/util/`）。sha256 在 `pkgs/monado-pico/PKGBUILD`。默认关闭，
用法、取值（`cell`=8、`origin`=tl）和眼标记图案见 [06-frame-mark.md](06-frame-mark.md)。

**2026-12-12 再追加（DPU 模式的 DFS 编码和帧内元数据行，B17，实验格式）**：`pkgrel=8` 在上面之后再多一个补丁和两个头文件——
`dfs-encode.patch`（最后一个打，在 `frame-mark-band.patch` 之后；改 `pico_swan_hmd.c`、`mesh.frag`、`mesh.vert`、`render_interface.h`、
`comp_render_gfx.c`，其中 `pico_swan_hmd.c` 的改动依赖 `pico_swan-view-rotation.patch`）、`psl_dfs.h`（装到 `src/xrt/auxiliary/util/`）
和 `psl_dfs_meta.h`（装到 `src/xrt/compositor/util/`）。sha256 在 `pkgs/monado-pico/PKGBUILD`。默认关闭。
参数的出处、哪些是假设、怎样配置、和帧号标记带怎样共存见 [07-dfs-encode.md](07-dfs-encode.md)。
`psl-compositor-tests` 0.1.0-4 的 `psl-xr-bars` 多了 `--pattern dfsgrid`（坐标网格）。

**2026-12-12 第三次追加（MR 透视的 Alpha 载体，B18a / B18b，实验格式）**：`pkgrel=10` 再多一个补丁和一个头文件——
`mr-alpha.patch`（最后一个打，在 `dfs-encode.patch` 之后；改 `pico_swan_hmd.c`、`mesh.frag`、`mesh.vert`、`render_interface.h`、
`render_resources.c`、`comp_render_gfx.c`、`comp_renderer.c`）和 `psl_mr.h`（装到 `src/xrt/compositor/util/`）；`psl_dfs.h`、`psl_dfs_meta.h`
也跟着改了。默认关闭。载体的摆法、取值、怎样打开、显示一侧要什么见 [08-mr-alpha.md](08-mr-alpha.md)。
`psl-compositor-tests` 0.1.0-5 的 `psl-xr-bars` 多了 `--pattern mr`，0.1.0-6 多了 `--late-swapchain N`。

**同日（上游出错路径的修补）**：`pkgrel=11` 多一个 `vk-cmd-timeout-cleanup.patch`（最后一个打，只改 `src/xrt/auxiliary/vk/vk_cmd.c`，
不依赖别的补丁；本目录的配方里它排在 `mr-alpha.patch` 之后、`mr-layer-alpha.patch` 之前）。它修的是上游 Monado 的问题：提交等待超时后释放还在队列里的 command buffer，运行中创建交换链时 `monado-service`
段错误。另加 `PSL_VK_CMD_WAIT_ATTEMPTS=<秒>`（默认仍是 10）。软件渲染的环境建议给 `monado-service` 设上它。见 `../README.md` §3.10。

**同日（多图层的 Alpha）**：`pkgrel=12` 多一个 `mr-layer-alpha.patch`（最后一个打，改 `render_gfx.c` 和 `comp_render_gfx.c`，
依赖 `mr-alpha.patch`）。它改的是上游合并图层那一步的 Alpha 混合因子和清屏颜色，只在 `PICO_SWAN_MR=1` 时生效，见 [08-mr-alpha.md](08-mr-alpha.md) §6。
`psl-compositor-tests` 0.1.0-7 的 `psl-xr-bars` 多了 `--pattern mrquads`（投影图层 + 两个四边形图层）。

`monado-pico` 25.1.0-21（-13 到 -20 是别处用过的号，跳过）修了 `xrLocateViews`：VIEW 空间里的视图位姿不再带头部运动的残差
（`locate-views-view-space.patch`，见 [08-mr-alpha.md](08-mr-alpha.md) §6.1）。用 -12 时，多图层应用的头锁定投影图层会在一部分帧里
被重投影。`psl-compositor-tests` 0.1.0-8 的 `psl-xr-bars` 每帧多打印 `view dev (左 右) deg`，结束时多一行
`view poses in VIEW space: <n> distinct, max deviation <d> deg`（修正后应为 `1 distinct`、`0.00000`）；多了 `--view-yaw DEG`（反向用例）。
逐帧检查多图层的帧时，采样点不要落在规则的格子上：图案的边界都在 64 的倍数上，间隔 8 的格子加上边界留白会看不出几个像素的平移。

**2026-12-22**：`pkgrel=22` 多一个 `layer-color-scale-bias.patch`（最后一个打，改几种图层的着色器、`render_gfx.c`、`comp_render_gfx.c` 等，依赖 `mr-layer-alpha.patch`；
编译选项多 `-DXRT_FEATURE_OPENXR_LAYER_COLOR_SCALE_BIAS=ON`）。它是桌面外壳要的，见 `../README.md` §3.11。devtools 的那一份 2026-12-23 合并了它（`25.1.0-31`）：两份配方的补丁要逐字节相同，
`devtools/tests/unit/test_local_recipes.py` 会核对。

**补丁清单已定稿**：window 和 lease 两个场景都通过了像素断言（`../README.md` §3），本目录不再改 Monado 的补丁。
devtools 把两份配方合并成它那边的一份时，以下面这张表为准；之后如果因为真机结果要改，会先在这里更新版本号再通知。

- 版本号：`pkgver=25.1.0`，本目录的 `pkgrel=4`（合并后由 devtools 自己定 pkgrel；Stage A 现在预装的是本目录较早的 `25.1.0-3`，
  它没有最后一个补丁，租约模式在 QEMU 里用不了）。`-DGIT_DESC="v25.1.0-psl-display-$pkgrel"` 只是日志里的版本串。
- 基线：`work/monado-pico/monado` 工作树（Monado v25.1.0 + 未提交的 `pico_swan` 驱动），静态链接 `work/pico-copro`。和 devtools 现在的包相同。

补丁按这个顺序打（`patch -Np1`，都在 `pkgs/monado-pico/`；sha256 和 PKGBUILD 的 `sha256sums` 一致）：

| # | 文件 | sha256（前 16 位） | 作用 | 哪条路要它 |
|---|---|---|---|---|
| 1 | `monado-graceful-signals.patch` | `1c8c1c7efb7abd6d` | SIGINT / SIGTERM 走正常关闭流程。和 devtools 的同名补丁相同 | 都要 |
| 2 | `pico_swan-view-rotation.patch` | `ba353ca5d1808ef2` | `PICO_SWAN_VIEW_ROT`：每眼图像在链路帧里的 90° 旋转 | DPU 模式的布局 |
| 3 | `direct-mode-match-device-screen.patch` | `fdd588bc5519e077` | Vulkan 直出时选"与设备屏幕同尺寸、刷新率最接近"的模式 | lease + Vulkan 驱动扫描输出（QEMU 里走不到，没有验证） |
| 4 | `wayland-fullscreen-keep-screen-size.patch` | `014876f074b3de3e` | 全屏 Wayland 窗口的尺寸 = 设备屏幕尺寸（上游一律减半） | window |
| 5 | `fast-path-no-timewarp-for-view-space.patch` | `7a42e0175f3fc869` | 单图层快速路径不对头部锁定的图层做重投影 | 都要（测试画面是头部锁定的） |
| 6 | `lease-dumb-scanout-target.patch` | `d5af90efbc989717` | 注册新目标 `direct_wayland_dumb` 和 `XRT_COMPOSITOR_FORCE_WAYLAND_DIRECT_DUMB`（改 CMake、`comp_window.h`、`comp_compositor.c`、`comp_settings.c`） | lease + dumb（QEMU 里的租约） |
| — | `comp_window_direct_wayland_dumb.c` | `ffe354bb6618d8f4` | 新目标的实现。不是补丁：`prepare()` 里复制到 `monado/src/xrt/compositor/main/` | 同上 |

构建选项（`cmake -G Ninja`，完整的在 `pkgs/monado-pico/PKGBUILD` 的 `build()`）：

```
-DCMAKE_BUILD_TYPE=None -DCMAKE_INSTALL_PREFIX=/usr -DCMAKE_INSTALL_LIBDIR=lib
-DBUILD_TESTING=OFF                              ← 和 devtools 不同：本目录不编 Monado 的测试（见下）
-DXRT_BUILD_DRIVER_PICO_SWAN=ON -DPICO_COPRO_DIR=<pico-copro 的副本>
-DXRT_HAVE_WAYLAND=ON -DXRT_HAVE_WAYLAND_DIRECT=ON   ← 相对 devtools 新增的两项（显示输出）
-DXRT_FEATURE_SERVICE=ON -DXRT_FEATURE_SERVICE_SYSTEMD=ON
-DXRT_INSTALL_SYSTEMD_UNIT_FILES=ON -DXRT_INSTALL_ABSOLUTE_SYSTEMD_UNIT_FILES=ON
-DXRT_OPENXR_INSTALL_ABSOLUTE_RUNTIME_PATH=ON
-DXRT_FEATURE_STEAMVR_PLUGIN=OFF -DXRT_BUILD_SAMPLES=OFF
显式关掉（-DXRT_HAVE_<名字>=OFF）：OPENGL OPENGL_GLX OPENGLES EGL XCB XLIB XRANDR SDL2 LIBBSD HIDAPI OPENCV GST
                                   PERCETTO ONNXRUNTIME REALSENSE OPENVR LIBUVC JPEG BLUETOOTH SYSTEM_CJSON
```

- 配置完要核对 `CMakeCache.txt` 里 `XRT_HAVE_WAYLAND:BOOL=ON`、`XRT_HAVE_WAYLAND_DIRECT:BOOL=ON`：缺 `wayland-protocols`（≥ 1.22）或 `libdrm`
  时这两项会被依赖检查悄悄关掉，装出来的就是没有显示输出的包（本目录的 PKGBUILD 在这里直接失败）。
- 合并时保留 devtools 的 `check()`：把 `-DBUILD_TESTING=OFF` 去掉即可，本目录关掉它只是因为那些测试由 devtools 的包负责。
  **带着上面 6 个补丁跑 Monado 自己的测试和 `pico_swan` 的单元测试这件事本目录没有做过**，合并后第一次构建要看它们是否还过。
- `depends` 相对 devtools 多 `wayland`、`libdrm`；`makedepends` 多 `wayland-protocols`（上面的依赖表）。
- 包的构建是可复现的（同样的输入强制重建，sha256 不变）。

`psl-compositor`（0.1.0-4）进 devtools 的仓库不需要补丁：配方 `pkgs/psl-compositor/PKGBUILD` 用 `$startdir/../../src` 和 `../../docs` 找源码
（`src/psl-bddisplay/`、`src/psl-vk-instance-ext/`、`docs/05-hmd-output.md`），搬过去时这三个路径要跟着改。`check()` 可以原样保留。

## 2. 启动方式

### 2.1 单元

| 单元 | 类型 | 谁启动 | 说明 |
|---|---|---|---|
| `psl-compositor.service` | 系统单元，`User=psl`、`PAMName=psl-compositor` | `multi-user.target.wants`（包里的软链接） | sway。没有 VT 的内核（原厂 GKI、测试内核）用这个 |
| `psl-compositor-vt.service` | 同上，绑定 tty7 | 同上 | 有 VT 的内核用这个。启动前自己切到 tty7（`ExecStartPre=+/usr/bin/chvt 7`，0.1.0-4 起）。本目录的测试内核没有 VT，没在这里验证；devtools 在 Stage B 的 emu 内核上用等价的 drop-in 跑通过 |
| `psl-session.target` | 用户单元 | `psl-compositor-outputs`（sway 起来、输出就绪后） | 到达 = `WAYLAND_DISPLAY`、`SWAYSOCK` 已经交给用户会话 |
| `monado.socket` | 用户单元（上游的） | `sockets.target.wants`（包里的软链接），`psl` 用户 linger | 监听 `$XDG_RUNTIME_DIR/monado_comp_ipc` |
| `monado.service` | 用户单元（上游的）+ drop-in `10-psl-display.conf` | 第一个 OpenXR 客户端连上 `monado.socket` 时 | `ExecStartPre=psl-xr-env` 生成环境文件 |

两个合成器单元的启动条件：

```
ConditionPathExists=!/sys/class/tty/tty0          （-vt 的那个相反）
ConditionPathExistsGlob=/sys/class/drm/card[0-9]*   没有 DRM 设备就不启动（跳过，不算失败）
After=… psl-devnodes.service
```

没有显示设备时（模拟器不带显卡、真机上显示驱动没加载）系统状态是 `running`，不是 `degraded`（`tests/run-qemu.sh nodisplay` 验证）。
这时 `monado.service` 照样能起来：`psl-xr-env` 发现既没有图形会话也没有 DRM 设备，就给 Monado 写 `XRT_COMPOSITOR_NULL=1`（null 合成器，不上屏，
追踪数据照常；0.1.0-4 起，同一个场景验证）。有 DRM 设备而会话没起来仍然报错。所以 devtools 不需要自己包一层"有显卡才调用 psl-xr-env"。
显示驱动如果是开机以后才加载的，加载它的一方要自己 `systemctl start psl-compositor.service`（原厂内核上设备单元不会 active，不能靠 udev 触发）。

假定：有用户 `psl`（UID 1000，包会把它加进 `video` 组）、`systemd-logind` 和 `pam_systemd` 可用、默认目标是 multi-user。
包里没有安装脚本，启用关系全部是包里的软链接：`pacman --root` 装进镜像和装到运行中的系统结果一样。

### 2.2 配置和环境变量

设备相关的配置只有一个文件，`/etc/psl/compositor.conf`（`KEY=值`）：

| 键 | 值（默认在前） | 含义 |
|---|---|---|
| `PROFILE` | `hmd-bypass` \| `hmd-dpu` | 链路模式：3552×3840@72 / 4160×2176@90（`/usr/share/psl/compositor/profiles/<名字>.env`） |
| `HMD_CONNECTOR` | `auto` \| 连接器名 \| `none` | `auto` = 第一个已连接的 DSI 连接器，否则唯一已连接的那个（QEMU 里是 `Virtual-1`） |
| `XR_PATH` | `auto` \| `lease` \| `window` | `auto`：头显连接器是合成器的普通输出 → `window`，否则（`non-desktop`）→ `lease` |
| `LEASE_SCANOUT` | `auto` \| `vulkan` \| `dumb` | 租约下谁扫描输出，见 §2.3 |
| `DESKTOP_OUTPUT` | `auto` \| `headless` \| `hmd` | 2D 桌面放在虚拟输出 `HEADLESS-1` 还是真实输出上 |
| `DESKTOP_MODE` | `1920x1080` | 虚拟桌面的尺寸 |
| `WLR_RENDERER` | `pixman` | 合成器的渲染器（CPU） |

改完：`systemctl restart psl-compositor.service`（Monado 跟着停，下一个客户端连接时按新配置启动）。

合成器进程的环境（单元里写死）：`XDG_SEAT=seat0 XDG_SESSION_TYPE=wayland LIBSEAT_BACKEND=logind`，加上 `compositor.conf` 里的 `WLR_RENDERER`。

运行时状态（都在 `$XDG_RUNTIME_DIR/psl-compositor/`，即 `/run/user/1000/psl-compositor/`）：

| 文件 | 谁写 | 内容 |
|---|---|---|
| `state.env` | `psl-compositor-setup`、`psl-compositor-outputs` | `PSL_PROFILE`、`PSL_HMD_CONNECTOR`、`PSL_HMD_MODE_{W,H,HZ}`、`PSL_HMD_IS_OUTPUT`（0/1）、`PSL_HEADLESS`（0/1）… |
| `sway-generated.conf` | `psl-compositor-setup`；`psl-compositor-outputs` 把设上的头显模式补进去，不建虚拟桌面时去掉它的那一行 | 合成器配置里设备相关的部分 |
| `monado.env` | `psl-xr-env`（每次 `monado.service` 启动前） | Monado 的环境，见下 |

会话就绪的判据（脚本里可以这样等）：

```bash
systemctl --user is-active psl-session.target        # active
grep -q '^PSL_HMD_IS_OUTPUT=' /run/user/1000/psl-compositor/state.env
```

客户端要的环境：`XDG_RUNTIME_DIR=/run/user/1000`；Wayland 客户端再加 `WAYLAND_DISPLAY`（`systemctl --user show-environment` 里有，通常是 `wayland-1`）；
`swaymsg` 要 `SWAYSOCK=/run/user/1000/sway-ipc.sock`。OpenXR 客户端不需要 `WAYLAND_DISPLAY`（它只连 `monado.socket`）。

### 2.3 Monado 怎么接上

OpenXR 客户端 → `/etc/xdg/openxr/1/active_runtime.json`（包里的软链接，指向 Monado）→ 连 `monado.socket` → systemd 启动 `monado.service`：
`ExecStartPre=/usr/lib/psl-compositor/psl-xr-env` 写 `monado.env`，`monado-service` 读它。`monado.env` 的内容：

```
PICO_SWAN_DISPLAY_MODE=bypass|dpu        来自 profile
PICO_SWAN_VIEW_ROT=none|right|…          来自 profile
XRT_COMPOSITOR_SCALE_PERCENTAGE=100      眼缓冲推荐尺寸 = 视口尺寸
XRT_COMPOSITOR_COMPUTE=0                 用图形管线（网格）合成路径
—— 上屏方式三选一 ——
window：        XRT_COMPOSITOR_FORCE_WAYLAND=1  XRT_COMPOSITOR_XCB_FULLSCREEN=1
lease + vulkan：XRT_COMPOSITOR_FORCE_WAYLAND_DIRECT=1       XRT_COMPOSITOR_WAYLAND_CONNECTOR=<连接器>
lease + dumb：  XRT_COMPOSITOR_FORCE_WAYLAND_DIRECT_DUMB=1  XRT_COMPOSITOR_WAYLAND_CONNECTOR=<连接器>
PSL_XR_PATH_RESOLVED=window|lease        （给人和测试看的）
PSL_LEASE_SCANOUT_RESOLVED=vulkan|dumb   （只在 lease 时有）
```

- **window**：Monado 在 sway 里开一个 `app_id=openxr` 的全屏窗口，sway 把它放到头显输出上（像素一一对应）。头显连接器没有
  `non-desktop` 属性时走这条（模拟器里默认就是这样，除非内核命令行带 `virtio_gpu.psl_non_desktop=1`）。
- **lease**：sway 不把 `non-desktop` 的连接器当输出，经 `wp_drm_lease_device_v1` 租给 Monado。租来以后谁把画面送上去：
  - `vulkan`：Vulkan 驱动（`VK_KHR_display` + `VK_EXT_direct_mode_display` + `VK_EXT_acquire_drm_display`）。**没有能验证它的环境。**
    （后来模拟器可选的 Venus 路线上走到过这条，`vkCreateSwapchainKHR` 在 virtio-gpu 上失败，见 [gpu-venus.md](../../docs/simulator/gpu-venus.md) §8.3。）
  - `dumb`：Monado 自己在租来的 fd 上选模式、建 dumb buffer、每帧读回渲染结果拷进去再翻页。软件渲染的 lavapipe 没有 `VK_KHR_display`，
    所以 **QEMU 里租约只能走这条**；`LEASE_SCANOUT=auto` 会自动选它（`psl-vk-instance-ext` 探测实例扩展）。

**devtools 要改的一处**：`psl-emu-copro` 的三个环境文件（`copro-sim.env`、`none.env`、`vivian-qemu.env`）和 `local/emu/backends/*.json`
里写死了 `XRT_COMPOSITOR_NULL=1`。有图形会话时要去掉它，否则 Monado 用 null 合成器、不上屏（`psl-xr-env` 生成的上屏变量不起作用）。
数据源那部分环境（`PICO_SWAN_SOURCE`、`LD_PRELOAD` 等）不用动；本目录的测试是用 drop-in
`monado.service.d/20-psl-sim.conf`（`EnvironmentFile=-/run/psl-comptest-env/monado-sim.env`）把它叠上去的，可以照这个做。
换成经 copro 驱动的模拟 Vivian 时这一侧怎么改，见 `../README.md` §6。
（2026-12-15：`vivian-qemu.env` 已去掉 `XRT_COMPOSITOR_NULL`，并用 `PICO_SWAN_SOURCE=device`；没有显卡的 `copro-sim.env`、`none.env` 仍写着它。）

## 3. 可断言的出图途径

### 3.1 固定测试画面

帧测试（`psl displaytest`）用的另一套画面——帧号标记带 `PSL_FRAME_MARK=1` 和 `psl-xr-bars --pattern eyemark`——单独写在
[06-frame-mark.md](06-frame-mark.md)：模型那边要配 `frame-mark-cell=8`、`frame-mark-origin=tl`；帧号计的是合成器的帧，
`monado-service` 重启后从 1 重新开始。

DPU 模式的 DFS 帧（实验格式，[07-dfs-encode.md](07-dfs-encode.md)）：给 `monado-service` 加 `PICO_SWAN_DFS=1`，会话的配置用
`PROFILE=hmd-dpu`。元数据行默认在首行，所以帧号标记带要挪到左下角：`PSL_FRAME_MARK_ORIGIN=bl`，模型那边配
`frame-mark-origin=bl`、`frame-mark-cell=8`。画面用 `psl-xr-bars --pattern dfsgrid`。元数据里常量区 0x020–0x037 是占位的 0，
解码端如果检查这 12 个数，用 `PICO_SWAN_DFS_META_CONST` 给。也可以直接用 `PROFILE=hmd-dpu-dfs`（`psl-compositor` 0.1.0-5 起）。

MR 帧（实验格式，[08-mr-alpha.md](08-mr-alpha.md)）：`PROFILE=hmd-bypass-mr`（7104×3840）或 `hmd-dpu-mr`（8320×2176，带 DFS），画面用
`psl-xr-bars --pattern mr`。显示一侧要有这两个模式：内核的 virtio-gpu 驱动最大宽度要从 8192 提上去，QEMU 的显卡要
`max_hostmem`（本目录用 2 GB），客体内存本目录用 6 GB。DPU 下标记带仍然要 `PSL_FRAME_MARK_ORIGIN=bl`。

两个客户端在 `psl-compositor-tests` 包里（源码 `src/psl-xr-bars/`、`src/psl-wl-fill/`）。

**`psl-xr-bars`**（OpenXR，Vulkan）：每眼提交固定的四象限色块，图层在 VIEW 空间（头部锁定），所以屏上的画面不随位姿变；位姿仍然逐帧查询并打印。

```
客户端看到的每眼图像：   左眼  red   green        右眼  cyan   magenta
                              blue  yellow             white  orange
颜色值（sRGB 8 位）：red ff0000  green 00ff00  blue 0000ff  yellow ffff00  cyan 00ffff  magenta ff00ff  white ffffff  orange ff8000
```

```bash
# 客体里，以 psl 用户（需要 XDG_RUNTIME_DIR=/run/user/1000）
psl-xr-bars                 # 一直提交到收到 SIGTERM；--frames N 提交 N 帧后退出
# 标准输出：
#   psl-xr-bars: runtime Monado …
#   psl-xr-bars: system "Monado: PICO Space Pro (…)", views <w>x<h> + <w>x<h>, …
#   psl-xr-bars: frame <n> submitted, head pos (x y z) ori (x y z w) flags 0xf
#   psl-xr-bars: done, <n> frames submitted, <m> distinct head poses
```

**`psl-wl-fill`**（Wayland，`wl_shm`）：`psl-wl-fill --fullscreen --colors c0,c1,c2,c3`，四个象限（左上、右上、左下、右下）各一种颜色；
第一帧上屏后打印 `psl-wl-fill: presented <w>x<h>`。

### 3.2 截图命令

判据不依赖宿主的显示后端（QEMU 用 `-display none` 就行）：

| 途径 | 命令 | 截到的是什么 | 适用 |
|---|---|---|---|
| **KMS 扫描输出**（推荐） | 宿主侧 QMP：`{"execute":"screendump","arguments":{"filename":"<路径>.ppm"}}` | virtio-gpu 的扫描输出，也就是内核真正送上连接器的那一帧。PPM（P6） | window 和 lease 都行；不需要客体里的任何传输（文件写在 QEMU 进程这一侧） |
| 合成器截图 | 客体里，psl 用户：`grim -o <输出名> -t ppm <文件>`（要 `WAYLAND_DISPLAY`） | sway 合成后的某个输出（`wlr-screencopy`） | window 模式的头显输出（`Virtual-1`）、虚拟桌面（`HEADLESS-1`）。**租约出去的连接器截不到**（它不是 sway 的输出） |

QMP 的用法见 `tests/in-container/orchestrate.py`（`-qmp unix:<路径>,server=on,wait=off`，先发 `qmp_capabilities`）。
软件渲染下 Monado 第一帧要几秒才上屏：客户端打印 `frame 4 submitted` 之后，每隔几秒截一次，直到画面不是全黑，再等 6 秒截最后一张
（`orchestrate.py` 的 `shotwait`；只决定什么时候截，不决定通过与否）。

### 3.3 期望值

截图坐标系：左上角为原点。每个视口再分四个象限，下表按 [左上, 右上, 左下, 右下] 列出。

| `PROFILE` | 截图尺寸 | 左眼视口 (x, y, w, h) | 左眼象限 | 右眼视口 | 右眼象限 | 客户端看到的每眼尺寸 |
|---|---|---|---|---|---|---|
| `hmd-bypass` | 3552×3840 | (0, 0, 1776, 3840) | red, green, blue, yellow | (1776, 0, 1776, 3840) | cyan, magenta, white, orange | 1776×3840 |
| `hmd-dpu` | 4160×2176 | (0, 0, 2080, 2176) | blue, red, yellow, green | (2080, 0, 2080, 2176) | white, cyan, orange, magenta | 2176×2080 |

（`hmd-dpu` 下眼图顺时针转了 90°，`PICO_SWAN_VIEW_ROT=right`：图像的左上角到了视口的右上角。没有 DDC 表时不做镜片畸变，色块边界是直的。）

window 和 lease 两种上屏方式的期望值相同。`psl-wl-fill` 全屏时四个象限就是 `--colors` 给的四种颜色，尺寸等于所在输出的模式。

判定用现成的检查器（纯 Python 3 标准库，可以直接复制走）：

```bash
python3 compositor/tests/in-container/checks.py --shot <截图.ppm> xr-bypass      # 或 xr-dpu
python3 compositor/tests/in-container/checks.py --shot <截图.ppm> wl:ff0000,00ff00,0000ff,ffffff
# 每个象限取中间 60% 的区域里 40×40 个采样点，每通道容差 8，必须全部符合；末行 RESULT shot:<图案> PASS|FAIL，退出码 0 / 1
python3 compositor/tests/in-container/checks.py --selftest   # 检查器自测：全黑、左右眼对调、转错方向、偏移、偏色都必须判失败
```

除了像素，日志里可以断言的行（`journalctl --user -u monado.service`）：

```
pico_swan_hmd_create … created with <数据源> source: display bypass 3552x3840@72Hz …      选中了 pico_swan 和链路模式
Lease granted                                                                           （lease）合成器把连接器租出来了
Choosing KMS direct mode <n>: 3552x3840@72.00 (matches the device's screen)             （lease + dumb；vulkan 时是 "Choosing Vk direct mode"）
First frame on the leased connector: 3552x3840, dumb buffer scanout                     （lease + dumb）第一帧已经翻上去
```

## 4. QEMU 显示设备和内核配置

### 4.1 QEMU

本目录验证用的命令行（`out/results/<场景>/qemu-cmdline.txt` 有完整的一份）里和显示有关的部分：

```
-display none                              不需要任何宿主显示后端
-device virtio-gpu-pci,xres=1280,yres=720  一块 virtio 显卡，一个扫描输出（xres/yres 只决定 EDID 的首选模式）
-device virtio-keyboard-pci                **必需**：一个输入设备都没有时 sway 的 libinput 后端启动失败（devtools 在 emu 上实测；本目录一直带着）
-qmp unix:<路径>,server=on,wait=off        截图用（screendump）
-m 3072 -smp 4                             验证用的规格（3552×3840 的帧缓冲 + 软件渲染；更小的内存没有试过）
```

- QEMU 版本：最初验证用的是 Debian trixie 的 10.0.x（Docker 后端仍是它）；2026-12-12 起默认是 Mac 上的原生 QEMU 11.1.4（TCG，见 [09](09-builder-vm-backend.md)）。需要的只是 `virtio-gpu-pci`（不要 virgl / `virtio-gpu-gl`，全程软件渲染）和 QMP 的 `screendump`。
  **`-display none` 就够**，所以 Stage B 冻结的那个只有 `-display none` 的 QEMU 在显示这一项上可以直接用。
- 本目录的测试另外用了 `-fsdev … -device virtio-9p-pci` 把结果目录挂进客体；这只是测试传输，不属于被验证的链路。Stage B 的 QEMU 没有 virtfs：
  截图走 QMP 不受影响，日志改用 devtools 自己的通道（串口、virtio-blk 上的结果盘）。
- 头显的两种链路时序（3552×3840@72、4160×2176@90）和 `non-desktop` 属性不是 QEMU 给的，是测试内核的补丁给的（下一节）。
  不带补丁时 window 模式仍然能用：`psl-compositor-outputs` 发现模式表里没有需要的分辨率就让 sway 设自定义模式（`swaymsg -- output … mode --custom …`）。
  这条回退路径在 `nopatch` 场景里验证过（0.1.0-3 及以前这里有 bug：`--custom` 被 swaymsg 自己的选项解析吃掉，会话起不来）。lease 模式则必须有 `non-desktop`。

### 4.2 内核：哪些是出图必需的，哪些只是本目录测试用的

`kernel/compositor.fragment` 是叠在 stageA 的 `gki-like.fragment`（按原厂 GKI 裁剪）上的。逐项分类（给 Stage B 的 `emu` 内核变体用）：

| 选项 / 补丁 | 分类 | 说明 |
|---|---|---|
| `CONFIG_DRM=y` | **出图必需** | 原厂 GKI 本来就是 `=y`（stageA 的测试内核为了编译快关掉了） |
| `CONFIG_DRM_VIRTIO_GPU=y`、`CONFIG_DRM_VIRTIO_GPU_KMS=y` | **出图必需** | QEMU 的显卡。可以是模块（符号层面核对过：`../README.md` §4；作为模块加载没有实测） |
| `# CONFIG_DRM_FBDEV_EMULATION is not set`、`# CONFIG_FRAMEBUFFER_CONSOLE is not set` | **保持关闭** | 和原厂一样。会话就是在没有它们的内核上验证的；打开以后的行为没有试过 |
| `CONFIG_VIRTIO_INPUT=y` | **出图必需** | QEMU 的键盘。一个输入设备都没有时 sway 的 libinput 后端启动失败（devtools 在 emu 上实测），所以 QEMU 要带 `virtio-keyboard-pci`、内核要有这个驱动。可以是模块 |
| `kernel/patches/0001-virtio-gpu-psl-test-hmd-output.patch` + `virtio_gpu.psl_hmd=1` | window 模式**不需要**；要原厂的精确时序时才要 | 给第一个输出加上头显的两种时序（3552×3840@72、4160×2176@90）。不带时：QEMU 用 `-device virtio-gpu-pci,xres=3552,yres=3840` 直接给出 bypass 的分辨率，DPU 的 4160×2176 由 sway 设自定义模式（`tests/run-qemu.sh nopatch` 验证，两种模式都有像素断言；刷新率是 QEMU / CVT 给的，不是 72 / 90） |
| 同一个补丁 + `virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1` | **租约模式必需** | 给那个输出的连接器设 `non-desktop`（只对 `psl_hmd` 指定的输出起作用，两个参数要一起给；`psl_hmd=N` 指第 N 个输出），sway 才会把它拿出来出租。只验证 window 模式可以不带这个参数 |
| `CONFIG_NET_9P=y`、`CONFIG_NET_9P_VIRTIO=y`、`CONFIG_9P_FS=y` | 只是本目录测试用 | 把结果目录挂进客体的传输。和出图无关；Stage B 的 QEMU 没有 virtfs，不要带 |
| `CONFIG_VIRTIO_BLK`、`SCSI_VIRTIO`、`ZRAM`、`ZSMALLOC`、`VLAN_8021Q`、`DUMMY`、`NLS_UTF8`、`NLS_CP437`、`USB_DUMMY_HCD` 从 `m` 改成 `y` | 只是本目录测试用 | 为了不带模块树启动（省掉 stageA 的伪 vendor ramdisk）。和出图无关，`emu` 内核按自己的做法来 |

- 补丁只改 virtio-gpu 驱动（`virtgpu_display.c`、`virtgpu_drv.h`、`virtgpu_vq.c`），两个参数默认都是 0：不给内核命令行参数时行为和不打补丁一样。
  它是给模拟环境用的，不进设备内核。针对主线 6.12.58；`emu` 内核如果是别的版本，可以用 `kernel/tools/gen-hmd-patch.py` 重新生成后再核对。
- 不需要 devtmpfs、VT、fbdev：`/dev/dri/card0`、`/dev/input/event*` 由 stageA 的 `psl-devnodes` 建。
- 没有任何显示设备的内核 / QEMU 也能正常启动（合成器单元被启动条件跳过，系统 `running`）：所以带不带这些选项不影响别的场景。
- 已构建的测试内核：`compositor/out/kernel/Image`（主线 6.12.58，sha256 在同目录的 `SHA256SUMS`；Image 不是逐位可复现的），完整配置 `out/kernel/config`，
  相对 stageA 测试内核的差异 `out/kernel/config-diff-vs-stageA.txt`。构建：`kernel/build-kernel.sh`。

## 5. 复现本目录的验证

```bash
python3 tools/workspace.py run compositor/run-all.sh               # 全部步骤和场景见 ../README.md §3；汇总 logs/run-all.summary
python3 tools/workspace.py run compositor/tests/run-qemu.sh window  # 只跑一个场景；结果 out/results/<场景>/，判定 logs/check-<场景>.log
```

（写作时的做法是 `cd compositor; ./run-all.sh`，场景只有 window、lease、nodisplay、nopatch 四个。）
