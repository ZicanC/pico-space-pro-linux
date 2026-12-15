# GPU 路径的接口面：libhybris（Adreno 专有库）与 Mesa Turnip + KGSL

**本文全部是静态分析和对上游代码的了解，没有任何一条在真机或 QEMU 里验证过**（本目录的 QEMU 里 GPU 是 lavapipe 软件渲染，接口面不同；2026-12 起模拟器另有可选的 Venus 路线，Mesa Venus → virglrenderer → MoltenVK → Apple GPU，见 [gpu-venus.md](../../docs/simulator/gpu-venus.md)。两者都不是这里讨论的 KGSL / Adreno 接口面）。
凡是没有标 [确认] 的句子都按 [推测] 读。[确认] 的出处是 `stages/hybris/README.md` §4（QEMU 里的加载测试）和 `research/reverse-engineering/display-notes.md`。

## 1. 合成这一侧一共有哪些接口

第 1 项推荐的结构里，和 GPU 打交道的是三个进程：

| 进程 | 要 GPU 做什么 | 用到的接口 |
|---|---|---|
| sway（wlroots） | 合成 2D 窗口到 headless 输出（成品）或头显输出（开发模式） | 渲染器三选一：GLES2（EGL + GBM）、Vulkan、pixman（纯 CPU）。上屏：DRM/KMS atomic，帧缓冲来自 GBM 或 dumb buffer |
| monado-service | XR 合成：图层 → 畸变 → 上屏 | Vulkan 1.1+；上屏：`VK_KHR_display` + `VK_EXT_acquire_drm_display`（租约）或 `VK_KHR_wayland_surface`（窗口） |
| 客户端（XR 应用、Wayland 应用） | 自己渲染，把缓冲区交给上面两个 | XR：Vulkan / GLES，交换链图像由 Monado 分配后以 fd 传给客户端（`VK_KHR_external_memory_fd`，dmabuf 或 opaque fd）+ 同步用 `VK_KHR_external_semaphore_fd` / sync fd。Wayland：`wl_shm`（CPU）或 `linux-dmabuf-v1`（GPU） |

所以"接口面"归结为四件事：**(a) 谁提供 EGL / Vulkan；(b) 缓冲区怎么分配、能不能导出成 dmabuf；(c) dmabuf 的格式和修饰符（modifier）KMS 认不认；(d) 上屏走什么。**

内核一侧两条路线相同 [确认]：GPU 是 `/dev/kgsl-3d0`（`msm_kgsl.ko`，高通下游驱动，不是 DRM 设备，没有 render node）；显示是 `msm_drm.ko`
（下游 SDE，DRM/KMS，`/dev/dri/card0`，只有 KMS、不能渲染）；共享内存靠 dma-buf heap。**GPU 和显示是两个不相干的内核设备**，
这和桌面 Linux 上"一个 DRM 设备既渲染又上屏"不同，是下面多数麻烦的来源。

## 2. 路线一：libhybris + Adreno 专有库

Adreno 的 Android 用户态库（`libEGL_adreno`、`libGLESv2_adreno`、`vulkan.adreno.so`、`libgsl`）经 libhybris 加载进 glibc 进程 [确认：27/27 能加载，
初始化到一半因为没有 GPU 和 allocator 服务而崩]。

| 接口 | 这条路线上的情况 |
|---|---|
| EGL 平台 | Adreno 的 EGL 只认 Android 的窗口系统：`ANativeWindow` + gralloc 缓冲区。libhybris 用"EGL 平台插件"把它适配到别的环境（`HYBRIS_EGLPLATFORM=`）：`null`（只有 pbuffer / FBO）、`hwcomposer`（窗口 = 经 HWC 上屏的整屏）、`wayland`（客户端：缓冲区用 `android_wlegl` 私有协议把 gralloc 句柄传给合成器）。**没有 GBM 平台**：`EGL_KHR_platform_gbm`、`EGL_MESA_platform_surfaceless` 都没有 |
| 缓冲区分配 | gralloc：`vendor.qti.hardware.display.allocator`（AIDL 服务，要在 Android 容器里跑）+ 进程内的 `mapper.qti.so` [确认]。句柄里带 dmabuf fd，但布局（步长、UBWC 压缩与否）只有 gralloc 元数据知道 |
| dmabuf / 修饰符 | Adreno 的 EGL 有 `EGL_ANDROID_image_native_buffer`、`EGL_ANDROID_get_native_client_buffer`，**没有 `EGL_EXT_image_dma_buf_import`**（Android 驱动一般不带；要上机 `eglQueryString` 确认）。也就是不能直接把任意 dmabuf 变成纹理，只能经 gralloc 句柄。修饰符这个概念在这一侧不存在；gralloc 缓冲默认是 UBWC 压缩的，要线性缓冲得用 usage 标志去要 |
| wlroots | 上游 wlroots 的 GLES2 渲染器要 `EGL_KHR_platform_gbm` 或 surfaceless + dmabuf 导入，**用不了**。现成的做法是 Droidian 的 wlroots 分支：加了 `hwcomposer` 后端和 Android 缓冲区的渲染器 / 分配器（配合 `libgbm-hybris` 之类的 gbm 垫片）。那套东西假设有 Halium 重新编译的 Android 一侧兼容库（`libhwc2_compat_layer` 等）；本项目用的是原厂 `/system`、不重新编译 Android [确认：hybris README §3.1]，这些兼容库要另想办法（自己写 composer3 AIDL 客户端，或者不用 HWC，见下） |
| 上屏 | 两个选择：(1) 容器里跑原厂 composer HAL（composer3 AIDL），由它驱动 `msm_drm`，glibc 一侧当它的客户端——这时 DRM master 是 composer 服务，**wlroots 的 DRM 后端和租约都用不了**，第 1 项的结构要改成"sway 用 hwcomposer 后端"；(2) 不跑 composer，glibc 一侧自己做 DRM/KMS：把 gralloc 缓冲里的 dmabuf fd 用 `drmPrimeFDToHandle` + `drmModeAddFB2WithModifiers` 交给 `msm_drm`。这要求要到线性缓冲，或者带上 `DRM_FORMAT_MOD_QCOM_COMPRESSED`（UBWC）并且布局和 SDE 期望的一致 |
| Monado（Vulkan） | `vulkan.adreno.so` 是 Android 的 Vulkan HAL，WSI 只有 Android 那一套（`VK_KHR_android_surface` 由 `/system/lib64/libvulkan.so` 提供）。libhybris 的 Vulkan 包装有 `null` 和 `wayland` 平台（后者同样靠 `android_wlegl`，要合成器配合）。**`VK_KHR_display`、`VK_EXT_acquire_drm_display` 肯定没有**，所以 `direct_wayland` / `vk_display` 两个目标都不能用。可行的是给 Monado 写一个新的 `comp_target`：用 `VK_ANDROID_external_memory_android_hardware_buffer` 把 gralloc 缓冲导入成渲染目标，自己经 KMS（上面的 (2)）或 HWC（(1)）翻页。Monado 的 Android 目标（`comp_window_android.c`）可以参考，但它依赖 `ANativeWindow` |
| 客户端缓冲区 | Monado 给 XR 应用的交换链图像：Adreno Android 驱动有 `VK_ANDROID_external_memory_android_hardware_buffer`，`VK_KHR_external_memory_fd`（opaque / dmabuf）不一定有。Monado 在 Android 上就是用 AHardwareBuffer 传的（`XRT_GRAPHICS_BUFFER_HANDLE_IS_AHARDWAREBUFFER`），但那是编译期选择，glibc 构建默认用 fd |
| 进程内限制 | 每个加载 Adreno 库的进程都要带 bionic 兼容垫片；可执行文件自己有 TLS 变量时要链接 `psl-tlspad.o`（Monado 肯定有）[确认：hybris 交接笔记]。XR 应用如果也要 GPU，同样受限——等于每个图形程序都要按 hybris 的方式启动 |

小结：能出图，但**合成器和 Monado 都要改代码**（hwcomposer 后端 / 新 `comp_target`），而且通用 Wayland 应用拿不到标准的 dmabuf 接口。
第 1 项推荐的结构（wlroots DRM 后端 + 租约 + Monado direct）在这条路线上**不成立**，要换成"composer HAL 或自写 KMS + Android 缓冲区"的变体。

## 3. 路线二：Mesa Turnip + KGSL（+ Zink）

Mesa 的 Turnip（Adreno 的开源 Vulkan 驱动）可以编译成直接走下游 KGSL 接口（`-Dfreedreno-kmds=kgsl`），不需要专有库、Android 容器和 bionic 垫片。
GLES / GL 用 Zink（GL-on-Vulkan）。

| 接口 | 这条路线上的情况 |
|---|---|
| 硬件支持 | canoe 的 GPU 是 Adreno 8 系（固件目录名 `gen80000` / `gen80200` / `gen80900` [确认]）。Mesa 26.0 起有 Adreno 8 系的初步支持（hybris README 引的是新闻，没读源码）；具体芯片号要上机从 `/sys/class/kgsl/kgsl-3d0/gpu_model` 读，再对照 Mesa 的 `freedreno_devices.py`。**这是这条路线最大的不确定性** |
| Vulkan | Turnip 是完整的桌面式 Vulkan 驱动：`VK_KHR_external_memory_fd`、`VK_EXT_external_memory_dma_buf`、`VK_EXT_image_drm_format_modifier`、`VK_KHR_external_semaphore_fd` / sync fd 都有（Monado 传交换链需要的）。KGSL 后端下，可导出的缓冲区从 dma-buf heap 分配再导入 KGSL，所以 **dmabuf 能进能出** |
| 上屏（Monado） | Mesa 的 `VK_KHR_display` 实现在公共 WSI 层，自己并不渲染到 KMS，而是把图像导出成 dmabuf 后 `drmModeAddFB2WithModifiers`。KGSL 后端手里没有 DRM 设备，所以驱动自己枚举不到显示器（`vk_display` 目标不行）；但 `VK_EXT_acquire_drm_display` 接受**外面递进来的 DRM fd**——正是 `direct_wayland`（租约）的用法。也就是：sway 把头显连接器租给 Monado → Monado 把租约 fd 交给 Turnip 的 WSI → WSI 把 Turnip 渲染的图像以 dmabuf 交给 `msm_drm` 翻页。**理论上通，没人在这个组合上试过** |
| 格式和修饰符 | WSI 会用 `drmModeGetPlane` / `IN_FORMATS` 向 KMS 查 plane 支持的格式 + 修饰符，再和 Turnip 能渲染的求交集。Turnip 的修饰符：`DRM_FORMAT_MOD_LINEAR`、`DRM_FORMAT_MOD_QCOM_COMPRESSED`（UBWC）。下游 SDE 的 plane 是否导出 `IN_FORMATS`、UBWC 版本（Adreno 8 是新一代 UBWC）和 SDE 期望的是否一致，都要上机用 `drm_info` 看；**保底是线性 XRGB8888 / ARGB8888**，4160×2176@90 的线性扫描输出带宽 SDE 能否承受也要实测 |
| sway（wlroots） | 三个渲染器的情况：**Vulkan 渲染器**——wlroots 靠 `VK_EXT_physical_device_drm` 把 Vulkan 设备和 DRM 设备对应起来，KGSL 后端没有 DRM 节点，这一步很可能失败（需要改 wlroots 或者给 Turnip 加一个假的对应关系）；**GLES2 渲染器**——要 EGL + GBM：Mesa 的 GBM 要在一个 DRM fd 上找到驱动，`card0`（`msm_drm`，只有 KMS）上要靠 kmsro 把渲染转给 Zink，Zink 下面是没有 DRM 节点的 Turnip，这个组合上游没有人测；**pixman（CPU）**——一定能用，dumb buffer 上屏（下游 SDE 是否支持 dumb buffer 也要确认，上游 drm/msm 支持）。成品结构里 sway 只合成 2D 桌面到 headless 输出，**用 pixman 起步是可以接受的**：它不在 XR 的帧路径上 |
| Wayland 客户端 | Turnip 的 Wayland WSI 走 `linux-dmabuf-v1`；合成器是 pixman 渲染器时不提供这个协议，Mesa 的 WSI 会退到 `wl_shm`（CPU 拷贝，和 QEMU 里的 lavapipe 一样）。GPU 客户端的零拷贝要等 sway 换成 GPU 渲染器 |
| XR 客户端 | 和桌面 Linux 一样：Monado 分配、fd 传递、Turnip 两边导入。不需要任何垫片 |
| Arch 打包 | Arch Linux ARM 的 mesa 包没有开 KGSL [确认：hybris README]，要自己打包：`-Dvulkan-drivers=freedreno -Dfreedreno-kmds=kgsl,msm -Dgallium-drivers=zink,llvmpipe`（保留 lavapipe 作退路），替换或并存于 `vulkan-freedreno` / `mesa`。本轮没有做这个包：没有硬件就验证不了它 |

小结：**接口面和第 1 项推荐的结构完全吻合**（标准 Vulkan + dmabuf + DRM 租约），不用改 Monado；sway 先用 CPU 渲染也能成立。风险集中在两点：Mesa 对这颗 GPU 的支持程度，以及 Turnip 的 dmabuf 和下游 SDE 的 plane 能不能对上格式。

## 4. 对比和建议

| | libhybris + Adreno | Turnip + KGSL |
|---|---|---|
| 第 1 项的结构（wlroots DRM + 租约 + Monado direct） | 不成立，要 hwcomposer 后端或新 `comp_target` | 成立 |
| 需要改的代码 | wlroots（或换 Droidian 分支）、Monado 上屏目标、每个 GPU 进程的启动方式 | 理想情况只需要打一个 mesa 包；可能要给 wlroots 的 GPU 渲染器打补丁（可以先不用） |
| 需要的运行环境 | Android 容器（allocator、可能还有 composer）+ bionic 垫片 | 只要 `/dev/kgsl-3d0` 和 GPU 固件（固件由内核驱动从 vendor 分区加载） |
| 驱动成熟度 | 原厂驱动，功能和性能有保证 | 取决于 Mesa 对 Adreno 8 系的支持，可能缺特性或有渲染错误 |
| 注视点 / DFS | 原厂合成器用的 `GL_QCOM_texture_foveated_subsampled_layout` 只有专有库有 | 没有这个扩展，DFS 布局要自己在着色器里做（本来也得自己做：元数据格式要自己写） |
| 主要风险 | 工程量大，且通用 Linux 图形程序都不能直接用 | 硬件支持不确定 |

建议：**真机上先试 Turnip + KGSL**（接口面标准、和已验证的软件栈一致、试错成本低：打一个包、跑 `vulkaninfo` 就知道行不行），libhybris 作为它不行时的退路，
并且保留给"必须用原厂库"的部分（相机等，见 hybris README）。这和 hybris README §4.1"值得并排试"的结论一致，这里补充的是：从合成器一侧看，两条路线不是对等的。

真机上按这个顺序检查（每一步都只读或只创建自己的缓冲区）：

1. `cat /sys/class/kgsl/kgsl-3d0/gpu_model`、`ls /dev/dri/`、`drm_info`（连接器、plane 的 `IN_FORMATS`、是否支持 dumb buffer、`non-desktop` 属性）。
2. 自己打的 mesa（Turnip KGSL）：`vulkaninfo` 能否枚举出设备；看 `VK_KHR_display`、`VK_EXT_acquire_drm_display`、`VK_EXT_image_drm_format_modifier`、`VK_EXT_external_memory_dma_buf` 在不在。
3. `vkcube --wsi wayland`（sway 用 pixman 渲染器）：验证渲染和 `wl_shm` 回退。
4. Monado 窗口模式（做法 B）跑 `psl-xr-bars`：验证 Monado 的 Vulkan 合成器和交换链 fd 传递。
5. Monado 租约模式（做法 A）：验证 WSI 的 dmabuf 能被 `msm_drm` 接受；失败时看是格式 / 修饰符问题还是 SDE 拓扑问题。
6. 上面任何一步在 Turnip 上走不通，再对 libhybris 路线做同样的 1–2 步（`eglQueryString`、`vkEnumerateInstanceExtensionProperties`），核对 §2 表里的每一条推测。

## 5. 本文里最需要核实的推测（按影响排序）

1. Mesa 当前版本的 Turnip 能不能驱动这颗 Adreno 8 系 GPU（KGSL 后端）。
2. Turnip（KGSL）+ `VK_EXT_acquire_drm_display` + 下游 SDE：WSI 的 dmabuf 能否 `AddFB2` 成功、能否 atomic 翻页。
3. 下游 `msm_drm` 是否支持 DRM 租约下的 modeset（SDE 的 CRTC / plane 分配比较特殊）、是否支持 dumb buffer。
4. Adreno Android 库的 EGL / Vulkan 扩展列表（§2 里"没有 dmabuf 导入""没有 `VK_KHR_display`"是按 Android 驱动的通例写的）。
5. gralloc 能否分配线性、可扫描输出的缓冲区，以及 SDE 对 UBWC 修饰符的要求。
6. `bytegpu.ko`（字节自己的 GPU 相关模块，作用未查）会不会要求用户态配合。
