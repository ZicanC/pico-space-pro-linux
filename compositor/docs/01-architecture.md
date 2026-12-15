# 方案选择：2D 窗口和 XR 画面各走哪条路

依据：`research/reverse-engineering/display-notes.md`、`display-optics-notes.md`（静态分析）、`monado/pico-swan`（Monado v25.1.0 + `pico_swan`）、
`stages/hybris/README.md` §4（写作时用的是构建副本里的 `re/`、`monado-pico`、`hybris/`）。标记：**[确认]** = 笔记里直接读到的；**[推测]** = 推出来的；**[QEMU]** = 本目录在 QEMU 里验证过（对应日志见 README）；
**[真机]** = 只有真机能确认。

## 1. 这台设备的输出长什么样（决定方案的约束）

| 约束 | 内容 | 对合成器的含义 |
|---|---|---|
| 只有一个头显连接器 | AP 侧是一个双 DSI + DSC 的视频模式"面板"（实际是到 Vivian 的外桥），两只眼睛共用一帧 [确认]。另有一个 DP 连接器（`sde_dp`）和两个 writeback，与头显无关 | 没有"左眼一个输出、右眼一个输出"，也没有单独给桌面用的屏。谁占用这个连接器，谁就决定两只眼睛看到什么 |
| 两种链路模式 | DPU 模式 4160×2176@90（72–90 可变，双眼并排各 2080×2176，Vivian 展开成每眼 3552×3840）；bypass 模式 3552×3840@72 [确认] | 输出模式不是 EDID 给的普通模式；必须由设备相关的配置选定（见 `05-hmd-output.md`） |
| DPU 模式的帧不是普通图像 | 每眼图像是注视点子采样（DFS）后的布局，帧里还嵌着 172 个 u16 的元数据（CRC32、分区边界），Vivian 校验后才展开 [确认布局，位置推测] | 最后一道处理（畸变 → DFS 压缩 → 写元数据）必须由**同一个**程序对整帧完成。普通桌面合成器直接往这个连接器画窗口，Vivian 展开后是错的 |
| 眼图转了 90° | 眼缓冲的水平方向（95°）对应链路图每眼 2176 那一边，垂直方向（86°）对应 2080 那一边 [推测，由 DFS 分块数推出] | 每眼视口要带 90° 旋转；普通 2D 桌面直接输出会是横躺的 |
| 畸变在 AP 的 GPU 上做 | Vivian 的图形网格变形（`gp bmw`）默认关，原厂合成器每帧在 GPU 上按入瞳位置做畸变和色差 [确认 json，"在 AP 做"推测] | XR 合成器必须做畸变；2D 窗口不经过畸变直接上屏，透过镜片看是变形的 |
| 时序 | 90 Hz（11.1 ms）；原厂用 DRM vblank + Vivian 时间戳做重投影对齐 [确认] | XR 画面要自己掌握 vblank 和提交时刻，中间不能再隔一层按自己节奏合成的程序 |
| bypass 模式的含义没查清 | 3552×3840@72 的一帧怎样分给两只眼睛（同图？左右各半？）、Vivian 是否仍做屏端校正，都不知道 [真机] | 它是"第一次点亮"最省事的路径（不需要 DFS、元数据），但布局只能上机试 |

结论先说：**头显连接器只能交给 XR 合成器（Monado）独占；2D 窗口不直接上屏，而是作为图层交给 Monado。** 下面比较怎么做到。

## 2. 三种做法

### A. Monado 自带合成器直接占用 DRM/KMS（direct mode）

Monado 的主合成器是 Vulkan 的，上屏靠"目标"（`comp_target`）。v25.1.0 里和 Linux 无 X11 环境有关的有三个：

| 目标 | 怎么拿到显示器 | 需要的 Vulkan 扩展 | 谁是 DRM master |
|---|---|---|---|
| `direct_wayland` | 向 Wayland 合成器要 DRM 租约（`wp_drm_lease_device_v1`），拿到一个只含头显连接器 / CRTC / plane 的 fd | `VK_KHR_display`、`VK_EXT_direct_mode_display`、`VK_EXT_acquire_drm_display` | Wayland 合成器（出租方） |
| `direct_wayland_dumb`（本项目加的，`pkgs/monado-pico/`） | 同上，要的是同一个租约 | 不需要 KMS 相关的 Vulkan 扩展：Monado 自己在租来的 fd 上选模式、建 dumb buffer，每帧把渲染结果读回来拷进去再翻页 | Wayland 合成器（出租方） |
| `vk_display` | Vulkan 驱动自己枚举显示器（`XRT_COMPOSITOR_FORCE_VK_DISPLAY=<序号>`） | `VK_KHR_display`，且驱动自己手里要有 DRM master fd | Monado 进程（经 Vulkan 驱动） |
| `wayland`（窗口） | 普通 `xdg_toplevel`，见 B | `VK_KHR_wayland_surface` | Wayland 合成器 |

- 优点：Monado 直接对着 vblank 提交，没有中间合成；畸变、（以后的）DFS 和元数据都在它的最后一遍渲染里，正好满足 §1 的约束。
- 缺点：Monado 不管 2D 窗口、输入焦点、会话；头显连接器被它占着，别的程序画不上去。
- `direct_wayland` 的前提：内核给头显连接器打上 `non-desktop` 属性，wlroots 系合成器才会把它拿出来出租而不是当桌面用。
  这是内核面板驱动的事（`drm_display_info.non_desktop`），要交给 A1 内核（见 README 的配合清单）。
- `direct_wayland` 还要求 Vulkan 驱动有 KMS 上屏的扩展。Mesa 的软件渲染（lavapipe）没有 `VK_KHR_display`（QEMU 里实测），所以
  QEMU 里租约这条路用的是 `direct_wayland_dumb`：租约、连接器、模式选择、KMS 扫描输出都和成品一样，只有"谁把像素放进帧缓冲"不同
  （CPU 拷贝代替驱动的 dmabuf）。它每帧多一次整帧拷贝，定位是软件渲染和首次点屏，不是成品路径。
- `vk_display` 的前提：Vulkan 驱动自己能打开并掌握 KMS 设备。Mesa 的软件渲染（lavapipe）不会自己去拿 master fd，Turnip 走 KGSL 时手里也没有
  DRM 设备 [推测，见 `04-gpu-interfaces.md`]，所以这条路在本项目里两种 GPU 路线上都不通用；租约那条路由别人把 fd 递进来，不受这个限制。

### B. Monado 作为 Wayland 客户端跑在 wlroots 系合成器里

Monado 开一个全屏窗口，合成器把它和别的窗口一起合成后上屏。

- 优点：不需要 `non-desktop`、租约和任何 KMS 相关的 Vulkan 扩展，软件渲染也能跑；同一个合成器里还能开终端、看日志。**上手和调试最容易，QEMU 里能完整验证。**
- 缺点：多一次合成（多一帧延迟，软件渲染时更明显）；帧节奏跟着外层合成器走，Monado 的显示时间预测是按"交换链 present"估的；
  外层合成器不知道畸变 / DFS / 元数据，只有在 Monado 窗口**恰好全屏、不缩放、像素一一对应**时结果才对——这点可以配置保证（见 `05-hmd-output.md`），
  但任何盖在上面的 2D 窗口都会破坏 DPU 模式的帧。
- 适合：开发和首次点屏（bypass 模式，没有元数据要求）。不适合作为成品的 XR 路径。

### C. 嵌套：把 2D 窗口作为图层交给 Monado

2D 窗口由一个 Wayland 合成器管理，但它不上屏：窗口内容变成 OpenXR 的 quad / cylinder 图层，由 Monado 和 XR 应用的画面一起做畸变后输出。
这是 Steam Frame（gamescope + SteamVR）和 Quest / visionOS 的做法。现有的开源组件：

| 组件 | 做法 | 能否直接用 |
|---|---|---|
| gamescope | 自己是合成器，后端有 DRM、Wayland、SDL、headless、**OpenVR**（把画面交给 SteamVR 当 overlay） | **没有 OpenXR 后端**，对接不了 Monado。只能当"嵌在别的合成器里的游戏用合成器"，解决不了这里的问题 |
| wlx-overlay-s（内含 WayVR） | OpenXR overlay 应用（`XR_EXTX_overlay`，Monado 支持）；能抓屏（wlr-screencopy / PipeWire），WayVR 部分自带一个小 Wayland 合成器，窗口直接变成 XR 里的面板；有手柄 / 手势指点 | 维护活跃，明确支持 Monado。Rust，依赖多，本轮没有打包和验证 |
| wxrd（xrdesktop 项目） | 基于 wlroots 的独立合成器，输出就是 OpenXR 图层 | 依赖 gulkan / gxr / xrdesktop 一串库，上游近两年改动少 |
| Stardust XR | 自成体系的 XR 显示服务器，带 Wayland 兼容层 | 取代的是整个桌面模型，范围比这里要的大 |
| wlroots headless 输出 + 抓屏 | sway / labwc 可以在运行时建 headless 输出，窗口照常工作，内容由 overlay 应用抓走 | 合成器这一半本轮在 QEMU 里验证了（见 README），"抓屏变图层"那一半要靠上面的 wlx-overlay-s |

- 优点：唯一能在成品里同时满足"2D 窗口可用"和 §1 全部约束的做法。
- 缺点：组件多；2D 窗口多一次拷贝（抓屏 → 纹理 → 图层），没有 GPU dmabuf 时是 CPU 拷贝；输入要从手柄 / 手势射线转成指针事件。

## 3. 推荐

**分两层，会话始终是同一个：一个 wlroots 系合成器当会话和 DRM 的主人，Monado 向它要头显。**

```
systemd（linger 的 psl 用户会话）
 └─ sway（wlroots，经 logind（libseat 的 logind 后端）拿 DRM master 和输入设备；seatd 在没有 VT 的内核上用不了）
     ├─ 输出 HEADLESS-1（虚拟的 2D 桌面，1920×1080 之类）←─ 2D 窗口都在这里
     ├─ 头显连接器（non-desktop）── 不当桌面，经 wp_drm_lease 租给 ──► monado-service（direct_wayland）
     │                                                                  · XR 应用的图层
     │                                                                  · overlay 应用抓 HEADLESS-1 → quad 图层（做法 C）
     │                                                                  · 畸变 / 90° 旋转 /（以后）DFS + 元数据
     └─ 可选：DP 连接器，普通外接显示器
```

| 画面 | 路径 | 状态 |
|---|---|---|
| XR | **做法 A（`direct_wayland`，DRM 租约）**：Monado 独占头显连接器，直接对 vblank | 租约链路 [QEMU]（把第二个 virtio-gpu 输出标成 non-desktop）；真机还要 GPU 驱动和面板驱动 [真机] |
| 2D 窗口 | **做法 C**：窗口在 sway 的 headless 输出上，由 overlay 应用变成 Monado 的图层 | headless 输出上跑客户端并出图 [QEMU]；变成 XR 图层这一步没有做（缺 wlx-overlay-s 的打包和验证） |
| 开发 / 首次点屏 | **做法 B**：同一个 sway 直接驱动头显输出，Monado 全屏窗口 | [QEMU]，含同分辨率输出上的布局检查 |

两种模式只差一件事：头显连接器有没有 `non-desktop`。有 → sway 不碰它，Monado 租走（成品）；没有 → sway 当普通输出用，Monado 开窗口（开发）。
Monado 这边按 `XRT_COMPOSITOR_FORCE_WAYLAND_DIRECT` / `XRT_COMPOSITOR_FORCE_WAYLAND` 切换，配置文件见 `../pkgs/psl-compositor/`（`compositor.conf`、`profiles/`、`sway.conf`）。

理由：

1. **头显只能有一个写者**（§1 的 DFS / 元数据 / 畸变约束）。做法 B 做不到这点，所以只能是开发手段。
2. **租约优于 `vk_display`**：`vk_display` 要 Vulkan 驱动自己掌握 KMS 设备，本项目的三种驱动情况（lavapipe、Turnip + KGSL、libhybris 的 Adreno 库）
   都不满足或不确定；租约把 KMS fd 从外面递进来，Monado 只需要 `VK_EXT_acquire_drm_display`。而且会话、输入、热插拔（头显是光纤线缆，会拔）、
   DP 外接屏都留在一个通用合成器里，不用往 Monado 里加。
3. **为什么是 sway**：需要的是 wlroots 的 DRM 后端、headless 后端、`wp_drm_lease_device_v1`、`wlr-screencopy`，再加"能用配置文件固定输出模式和窗口位置"。
   sway、labwc 都满足；cage 只能全屏跑一个程序，没有输出配置和多窗口，不够。选 sway 是因为：配置和 IPC（`swaymsg`）能把输出模式、位置、
   哪个窗口全屏到哪个输出写死并在测试里查询；能在运行时建 / 删 headless 输出（`create_output`）；平铺布局是确定的，适合没有鼠标的设备和自动化验证。
   labwc 是等价的备选（堆叠式，更像传统桌面），换它只需要换配置，不影响 Monado 一侧。
4. **gamescope 不选**：它的 XR 出口只有 OpenVR。等有人做了 OpenXR 后端再看。
5. **不需要 Xwayland**（基础层）：Monado、OpenXR 客户端、终端都是原生 Wayland。Xwayland 留给以后的桌面层按需装（sway 支持按需启动），装了也不影响上面的结构。

## 4. 依赖真机才能确认的结论

| 结论 / 假设 | 为什么 QEMU 里确认不了 | 真机上怎么确认 |
|---|---|---|
| `non-desktop` + 租约在 `msm_drm`（原厂 SDE 或上游 drm/msm）上可用 | QEMU 是 virtio-gpu，plane / CRTC 结构简单；SDE 的 4 LM / 4 DSC 拓扑在租约下能否正常 modeset 不知道 | 先 `drm_info` 看连接器属性，再让 Monado 租一次 |
| Monado 的 Vulkan 能在真机 GPU 上跑，并支持 `VK_EXT_acquire_drm_display` | QEMU 里是 lavapipe | 见 `04-gpu-interfaces.md` §4 的检查表 |
| 90 Hz 下 direct mode 的时序够用 | TCG 软件渲染一帧要几百毫秒到几秒，只能验证功能 | Monado 的帧时序日志（`U_PACING_COMP`）+ 原厂的 `info/vsync` |
| bypass 模式的双眼布局；DPU 模式不带元数据时 Vivian 的行为 | 没有 Vivian 的显示管线模型 | `05-hmd-output.md` §6 的上机顺序 |
| 眼图 90° 旋转的方向、外倾方向 | 只有数值，方向是推测 | 显示一张带方向标记的测试图 |
| 2D 窗口变 XR 图层的开销（抓屏拷贝）可接受 | 没做 | 装上 wlx-overlay-s 后量 |
| sway 在原厂内核（无 VT、无 devtmpfs）上拿设备 | **这条 QEMU 里验证了**（用 logind；最初设想的 seatd 在没有 VT 的内核上拒绝客户端，见 README §1）：测试内核就是按原厂 GKI 配置裁的 | — |
