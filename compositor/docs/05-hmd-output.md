# 头显输出与普通显示器的差异：设备相关配置

依据：`research/reverse-engineering/display-notes.md`、`display-optics-notes.md`（静态分析）。标记：**[确认]** 笔记里直接读到；**[推测]** 推出来的；
**[已做]** 本目录里有对应的配置或代码；**[未做]** 只有说明。QEMU 里验证了哪些，见 `compositor/README.md` 的验证表。

## 1. 差异一览

| | 普通显示器 | 这台头显 |
|---|---|---|
| 模式从哪来 | EDID | 没有 EDID。面板驱动（设备树）给两种固定时序：4160×2176@90（DPU 模式）和 3552×3840@72（bypass）[确认] |
| 一帧里是什么 | 一幅图 | 两只眼睛并排；DPU 模式下每眼还是注视点子采样（DFS）后的布局，并带帧内元数据 [确认] |
| 谁做镜片畸变 | 不需要 | 输出方在 GPU 上做（原厂按入瞳位置查 DDC 表）[确认表格式，"在 AP 做"推测] |
| 方向 | 正的 | 眼图转了 90° [推测] |
| 上电 / 点屏 | 驱动自己完成 | 要先和 Vivian 协处理器握手：`/dev/bd_display0` 的两个 ioctl + 内核经 LiteRPC 发"显示开" [确认] |
| 背光、刷新率切换 | 标准 KMS 属性 | 走字节自己的通道（Vivian / 面板 MCU）[确认] |
| 给谁用 | 桌面 | 只能给 XR 合成器；内核应当给连接器标 `non-desktop` |

## 2. 配置清单

"在哪配"一列里的文件都由 `psl-compositor` 包安装；Monado 的环境变量由 `psl-xr-env` 在每次启动 `monado.service` 前写进
`$XDG_RUNTIME_DIR/psl-compositor/monado.env`。

| 项 | 值 | 出处 | 在哪配 | 状态 |
|---|---|---|---|---|
| 头显连接器 | 设备上预期是 `DSI-1`；QEMU 里是 `Virtual-1` | 设备树：双 DSI 视频模式面板 [确认]；连接器名字 [推测] | `/etc/psl/compositor.conf` 的 `HMD_CONNECTOR`（默认 `auto`：第一个已连接的 DSI 连接器，否则唯一已连接的那个） | [已做] |
| 链路模式 | `hmd-dpu`：4160×2176@90；`hmd-bypass`：3552×3840@72 | 设备树 timing@1 / timing@0 [确认] | `compositor.conf` 的 `PROFILE` → `/usr/share/psl/compositor/profiles/<名字>.env` 的 `PSL_HMD_MODE_*` | [已做] |
| 输出模式怎么设（窗口模式） | `output <连接器> mode 4160x2176@90Hz position 0 0 scale 1 transform normal`；连接器的模式表里没有这个分辨率时加 `--custom` | — | 位置和缩放由 `psl-compositor-setup` 写进 `sway-generated.conf`；模式由 `psl-compositor-outputs` 在合成器探测完连接器之后设，设上的也写进这个文件（`swaymsg reload` 以后还是它） | [已做] |
| 输出模式怎么选（租约模式） | Monado 在租来的连接器的模式表里选"与设备屏幕同尺寸、刷新率最接近"的 | 上游 Monado 按"像素最多"选，会把 bypass 的 3552×3840 选成默认 | `pkgs/monado-pico/direct-mode-match-device-screen.patch`；屏幕尺寸和刷新率来自 `PICO_SWAN_DISPLAY_MODE` | [已做] |
| 每眼视口 | DPU：左 (0,0) 2080×2176，右 (2080,0) 2080×2176 [确认]。bypass：假定左右各 1776×3840 [推测] | 合成器着色器里的 `eye * 2080`；Vivian DsiRx 每 port 2080×2176 | `PICO_SWAN_DISPLAY_MODE=dpu\|bypass`（`pico_swan` 驱动按链路帧左右对半分） | [已做]（bypass 的布局要上机确认） |
| 眼图旋转 | DPU：90°，方向未知，先用 `right`；bypass：未知，先用 `none` | DFS 分块数：眼缓冲水平方向对应每眼图像 2176 那一边 [推测] | profile 里的 `PICO_SWAN_VIEW_ROT=none\|left\|right\|180`，可左右眼分别给（`right,left`）；`pkgs/monado-pico/pico_swan-view-rotation.patch` | [已做]（方向要上机用测试图确认） |
| 眼缓冲推荐尺寸 | = 视口尺寸（旋转时宽高互换：DPU 下 2176×2080）；原厂推荐 3104×2880 | `libpxrruntime` 的 `target_eyebuffer` [确认] | `XRT_COMPOSITOR_SCALE_PERCENTAGE=100`（上游默认 140%）。要用原厂的尺寸可以改成 143 | [已做] |
| FOV | 每眼 ±47.5° × ±43° | `SDK_Lens_ConfigFile`、`pampas.yaml` [确认] | `pico_swan` 驱动内置（`pico_swan_display_params.h`） | 已有（monado-pico） |
| 外倾 | 5°，向外 | 数值 [确认]，方向 [推测] | `PICO_SWAN_CANT_DEG` | 已有（monado-pico） |
| IPD | 默认 63 mm，50–80 | 配置服务默认值 [确认]；硬件 IPD 的读取链路没有还原 | `PICO_SWAN_IPD_MM` | 已有（monado-pico） |
| 镜片畸变 | DDC 表，固定入瞳 (0, 0, 15 mm) 那一片 51×51 网格 | 表在设备的系统分区 / 工厂分区里，**不进仓库** | `PICO_SWAN_DDC_DIR=<目录>`（指向从自己设备读出的 `left/right.{yaml,bin}`）；不设 = 不做畸变 | 已有（monado-pico）；格式是推测 |
| 色差校正 | 原厂由 Pampas 生成 CAC 网格；Vivian 的 `pbp cac` 是屏端的 | [推测] 两者是否重复没有查清 | — | [未做] |
| DFS + 帧内元数据（DPU 模式） | 见 §4 | AP 侧格式记录 [实验格式] | `PROFILE=hmd-dpu-dfs`（`PICO_SWAN_DFS=1`），见 `07-dfs-encode.md` | [已做]（实验格式，只在模拟里验证过） |
| alpha / 透视混合 | Vivian 按 alpha 把图形盖在相机透视上；alpha 随帧怎么传没有查清 | `rgba_split` [确认存在，机制未知] | `PROFILE=hmd-bypass-mr` / `hmd-dpu-mr`（`PICO_SWAN_MR=1`）：本项目自己约定的双倍宽载体，见 `08-mr-alpha.md` | [已做]（实验格式，不是原厂的传法，只有模拟的 Vivian 认识） |
| 合成器渲染器 | `pixman`（CPU） | GPU 路线未定，见 `04-gpu-interfaces.md` | `compositor.conf` 的 `WLR_RENDERER` | [已做] |
| 2D 桌面放哪 | 成品：`HEADLESS-1` 虚拟输出（1920×1080）；开发：头显输出 | `01-architecture.md` | `compositor.conf` 的 `DESKTOP_OUTPUT`、`DESKTOP_MODE` | [已做] |
| 上屏方式 | 连接器是 `non-desktop` → 租约；否则 → 全屏窗口 | `01-architecture.md` | `compositor.conf` 的 `XR_PATH=auto\|lease\|window` | [已做] |
| 租约下谁来扫描输出 | Vulkan 驱动有 `VK_KHR_display` + `VK_EXT_acquire_drm_display` → 交给驱动（上游的 `direct_wayland`）；没有 → Monado 自己在租来的 fd 上用 KMS dumb buffer（`direct_wayland_dumb`，每帧一次整帧 CPU 拷贝） | lavapipe 没有 `VK_KHR_display`（QEMU 里实测：`vulkaninfo` 的实例扩展里没有）；真机 GPU 驱动待定 | `compositor.conf` 的 `LEASE_SCANOUT=auto\|vulkan\|dumb`；`auto` 由 `psl-vk-instance-ext` 探测。`pkgs/monado-pico/comp_window_direct_wayland_dumb.c` | [已做]：dumb 在 QEMU 里验证；vulkan 那条写作时没有能验证的环境，后来在模拟器的 Venus 路线上走到过，`vkCreateSwapchainKHR` 在 virtio-gpu 上返回 `VK_ERROR_FEATURE_NOT_PRESENT`，所以 Venus 下固定 dumb（[gpu-venus.md](../../docs/simulator/gpu-venus.md) §8.3）；真机上没有验证 |
| `non-desktop` 属性 | 应当为 1 | 内核面板驱动设置 `drm_display_info.non_desktop` | 内核（A1）。用原厂 `msm_drm.ko` 时没有这个属性，只能用窗口模式，或者给合成器打补丁按名字出租 | 交给内核（README 配合清单） |
| 背光 | 经 Vivian（`0x5014`），不是 KMS 属性 | [确认] | — | [未做]（属于协处理器服务） |
| 刷新率切换（72 ↔ 90） | 原厂走 `FPS_SWITCH_REQ` ioctl + 通知相机 MCU | [确认存在] | 现在只支持启动前选定一种 | [未做] |

### 配置怎么流动

```
/etc/psl/compositor.conf ─┐
profiles/<PROFILE>.env ───┼─► psl-compositor-setup（psl-compositor.service 的 ExecStartPre）
/sys/class/drm/*/status ──┘      ├─► $XDG_RUNTIME_DIR/psl-compositor/sway-generated.conf ─► sway（输出模式、工作区）
                                 └─► state.env
sway 起来 ─► psl-compositor-outputs：头显成了普通输出吗？要不要建 HEADLESS-1？ ─► state.env
客户端连 monado.socket ─► monado.service：ExecStartPre=psl-xr-env ─► monado.env
      PICO_SWAN_DISPLAY_MODE / PICO_SWAN_VIEW_ROT（来自 profile）
      XRT_COMPOSITOR_FORCE_WAYLAND_DIRECT=1 + XRT_COMPOSITOR_WAYLAND_CONNECTOR=<连接器>（租约，Vulkan 驱动扫描输出）
   或 XRT_COMPOSITOR_FORCE_WAYLAND_DIRECT_DUMB=1 + XRT_COMPOSITOR_WAYLAND_CONNECTOR=<连接器>（租约，KMS dumb buffer）
   或 XRT_COMPOSITOR_FORCE_WAYLAND=1 + XRT_COMPOSITOR_XCB_FULLSCREEN=1（窗口）
```

换链路模式：改 `PROFILE=`，然后 `systemctl --user restart psl-compositor.service`（Monado 跟着停，下一个客户端连接时按新配置启动）。

## 3. 窗口模式下保证"像素一一对应"

窗口模式（开发用）里 Monado 的画面要经过 sway 再上屏。只要下面几条都成立，sway 就是原样拷贝，链路帧和租约模式下一样：

- 输出 `scale 1`、`transform normal`，模式的分辨率等于链路帧；
- Monado 的窗口（`app_id` 是 `openxr`）被规则设成全屏，并固定在头显输出的工作区 `xr` 上；
- 没有别的窗口、状态栏、边框盖在上面（`default_border none`，配置里没有 bar），鼠标指针 3 秒后隐藏。

这几条都写在 `sway.conf` 和生成的配置里。QEMU 验证里拿 QEMU 的截屏（也就是 KMS 的扫描输出）逐区域比对了每眼四个象限的颜色。

## 4. DPU 模式的 DFS 和帧内元数据 [已做，实验格式]

DPU 模式下 Vivian 的每眼管线是：元数据解码 → DFS 展开（2080×2176 → 3552×3840）→ 屏端校正。`PROFILE=hmd-dpu` 输出的是普通图像，
Vivian 按 DFS 去展开它，结果会是中间正常、四周被拉伸 2 倍 / 4 倍（如果元数据无效时它不直接丢帧的话 [真机]）。

DFS 编码和帧内元数据行在 2026-12-12 做了，用 `PROFILE=hmd-dpu-dfs` 打开（等于 `hmd-dpu` 加 `PICO_SWAN_DFS=1`）。做法是把 DFS 并进畸变网格
（顶点落在 32 像素的块边界上）、压缩区做盒式预滤波、在最后一遍渲染里画一行元数据。它是**实验格式**：只照 AP 侧的格式记录实现，
没有原厂帧或真机验证过，不是原厂兼容。每个参数的出处、哪些是假设（没有眼动时的分区、元数据在首行还是末行、旋转方向、是否镜像、
常量区 0x020–0x037 的取值）、怎样配置和验证结果见 [07-dfs-encode.md](07-dfs-encode.md)。

MR 透视要把 Alpha 一起送给 Vivian。原厂怎样传没有证据，现在用的是本项目自己约定的载体（链路帧加宽一倍，右半是 Alpha 图），
只有模拟的 Vivian 认识，见 [08-mr-alpha.md](08-mr-alpha.md)；配置是 `hmd-bypass-mr` 和 `hmd-dpu-mr`。

**上真机时 bypass 模式（`PROFILE=hmd-bypass`，默认值）仍是唯一有把握出正确图像的模式。**

## 5. `/dev/bd_display0` 的两个 ioctl 什么时候调用

只在使用原厂 `msm_drm.ko`（含 `bd_display`）时存在。`libbddisplay.so` 就是这两个调用的包装 [确认]：

| 调用 | 请求号 | 参数 |
|---|---|---|
| `bddisplay_check_power_state(a, b)` | `0x40084406` = `_IOW('D', 6, 8 字节)` | `{u32 a, u32 b}`，含义未知 |
| `bddisplay_copro_boot_display_on()` | `0x4407` = `_IO('D', 7)` | 无 |

原厂的时序 [确认调用关系，时序细节推测]：

```
Vivian 上电，SBL / U-Boot 早期点屏（开机画面）
  │ 启动协议 cmd 3 "屏幕配置"
  ▼
AP：bootsrv ── bddisplay_check_power_state(a, b)        ← 先确认电源状态
            └─ bddisplay_copro_boot_display_on()        ← 内核里 complete_all(boot_config_done)
  ⋮
AP：第一次对头显连接器 modeset（原厂是 SurfaceFlinger；PSL 是 sway 或 Monado）
  ▼
内核 bd_disp_copro_display_on()：
  1. 如果设了"等待启动配置"，等 boot_config_done（最多 1250 jiffies = 5 秒）
  2. 经 LiteRPC 向 Vivian 的 VstService 发 0x5003（显示开；arg0 区分 DPU / bypass，arg1 = 帧率）
  3. 等应答（875 jiffies = 3.5 秒），然后拉一下低速 FPGA 的 reconfig 脚
```

对 PSL 的含义：

- 这两个 ioctl 属于**协处理器启动服务**（路线图 A4 的 bootsrv 替代品）：它收到 cmd 3 时调用，而不是合成器调用。
  本目录提供了 `psl-bddisplay`（`check-power <a> <b>`、`boot-display-on`），默认只演练、加 `--commit` 才真的发，供那个服务或手工调试使用。
  `a`、`b` 传什么没有查清（要看原厂 bootsrv 的调用点）。
- 顺序要求只有一条：**`boot-display-on` 要早于图形会话的第一次 modeset**，否则内核那一步会白等 5 秒（之后是继续还是放弃没有确认 [真机]）。
  落到 systemd 上：协处理器启动服务在系统层，`After=` Vivian 的远程处理器启动；图形会话在用户层（`psl-compositor.service`），天然更晚。
  如果以后要保险，可以让 `psl-compositor.service` 的启动条件再加一个标志文件（协处理器服务在 `boot-display-on` 成功后创建）。
- 关显示（`0x5002`）、背光（`0x5014`）由内核在 DPMS off / 背光设备写入时自己发，用户态不用管。
- 如果改用上游 `drm/msm` + 自写的面板 / 桥驱动（`display-notes.md` §5），就没有 `bd_display`，也没有这两个 ioctl：
  `0x5003` 要由 PSL 自己在 DSI 视频流起来之后发（内核里做，或者用户态经 pico-copro 的 LiteRPC 做），时机同上表第 2 步。
- stageA 现在暂缓加载 `msm_drm`（连同 `copro_reset` / `copro_boot`），所以这一整节在 A4 之前都不会被触发。

## 6. 上机顺序（每一步都可以单独停下）

1. 只读检查：`cat /sys/class/drm/card*-*/status`、`modes`；`psl-compositor-setup --print` 看它选了哪个连接器、生成了什么。
2. `PROFILE=hmd-bypass`、`XR_PATH=window`、`DESKTOP_OUTPUT=hmd`：起会话，在头显输出上直接跑 `psl-wl-fill --fullscreen`（四象限色块）。
   看到什么就知道 bypass 帧怎样分给两只眼睛（同图 / 左右各半 / 别的），以及方向。
3. 同一配置跑 Monado + `psl-xr-bars`（每眼四象限、颜色各不相同）：确认左右眼没有接反、`PICO_SWAN_VIEW_ROT` 该取什么。
4. 有了 `non-desktop`（或给合成器打了按名字出租的补丁）之后换 `XR_PATH=lease`，重复第 3 步。
5. `PROFILE=hmd-dpu`：先确认链路能起来（Vivian 的 DsiRx 认 4160×2176@90 的 DSC 流），再看没有元数据时的表现，然后做 §4。
6. 接上 DDC 表（`PICO_SWAN_DDC_DIR`）看畸变。
