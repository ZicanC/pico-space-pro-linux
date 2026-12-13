# M5.10 Venus 路线

2026-12-12 · Mac mini M4（10 核，16 GB），macOS 26.5.1（25F80），只装了 Xcode 命令行工具。对应 [加速与测试策略](acceleration-and-testing.md) 第 3 节的 M5.10.2–M5.10.5，第一个候选：

```
Linux 客体 Vulkan 应用
  → Mesa Venus（vulkan-virtio 26.3.1）
  → virtio-gpu（virtio-gpu-gl-pci,venus=on,blob=on,hostmem=2G）
  → virglrenderer（venus，render server）
  → 宿主 Vulkan loader → MoltenVK 1.4.2 → Metal → Apple GPU
```

rutabaga/gfxstream 路线见 [gpu-gfxstream.md](gpu-gfxstream.md)（另一个会话）。两边共用 [`simulator/gpu/samples/`](../../simulator/gpu/samples/README.md) 的样例。

| 步骤 | 结论 | 主要证据（构建副本 `work/gpu/venus/`） |
|---|---|---|
| 1 宿主后端构建探针 | **通过，要打补丁**：virglrenderer 发布版不行，用上游主线；QEMU 11.1.4 加 5 个补丁；客体内核回移 4 个上游提交 | `BUILD-INFO.txt`、`build-host-final.log` |
| 2 客体最小样例 | **通过**：`Virtio-GPU Venus (Apple M4)`，compute / 256² / 1024² / 3552×3840 渲染读回全对，Lavapipe 对照全对 | `runs/*-final1`、`runs/*-final3` |
| 3 证明工作落在 Apple GPU | **通过**（用自写的 Metal 命令缓冲记录器代替 Metal System Trace）：宿主 Metal 命令缓冲和 GPU 时间只在计算/渲染时段出现，每次客体提交 3 / 2 个，空闲时段为 0；同一次启动的 Lavapipe 时段为 0；客体提交和宿主命令缓冲的时间序列相关 0.99 | `runs/*-trace3`（`trace-summary.md`） |
| 4 接入 Monado | **不通过，阻塞**：Monado 选中 Venus 设备后建设备失败，客体 Venus 不提供 `VK_KHR_external_memory_fd`（宿主没有 dma-buf，Mesa 不对应用开放外部内存），服务和客户端之间无法共享交换链。单进程的交换链 + Wayland 窗口呈现能用（vkcube） | `runs/*-desk-venus1`、`runs/*-share-probe`、`runs/*-desk-lvp3` |
| 5 结论 | 离屏负载上 Venus 比 Lavapipe 快 10–100 倍、宿主 CPU 降一个数量级，数值正确；但 Monado 必需的跨进程内存共享在 macOS 宿主上不存在，路线停在第 4 步。日常桌面继续用 Lavapipe | 第 5 节 |

**自动回退不计入通过**：所有 Venus 验收都带 `--expect venus`（驱动身份 `VK_DRIVER_ID_MESA_VENUS` 不符就退出码 3，不做测试），Lavapipe 对照带 `--expect lavapipe`。第 3 步另外要求宿主有对应的 Metal 命令。

## 1. 宿主后端构建探针（M5.10.2 前半）

构建脚本 [`simulator/gpu/venus/build-host.sh`](../../simulator/gpu/venus/build-host.sh)，构建根是构建副本的 `work/gpu/venus/`（`src/ build/ prefix/ venv/ mtltrace/`），不碰 `stages/stageB/qemu/build-qemu-macos.py` 和阶段 B 的 macOS 版 Vivian QEMU。

| 组件 | 固定版本 | 说明 |
|---|---|---|
| virglrenderer | 上游主线 `9dd172116e7939ebb570b2b2f32633c968ca35e3`（2026-12-11，版本号仍是 1.3.0） | meson `-Dvenus=true -Dbuildtype=release`；生成代码要 mako、pyyaml（`venv/`）。产物 `prefix/lib/libvirglrenderer.1.dylib`、`prefix/libexec/virgl_render_server` |
| QEMU | 11.1.4，阶段 B 同一个压缩包（`stages/stageB/qemu/VERSION`，sha256 `2ec793f6…b07458`）+ [`patches/qemu-000{1..5}`](../../simulator/gpu/venus/patches/) | `--enable-virglrenderer --disable-opengl --enable-hvf --enable-cocoa --enable-slirp --enable-virtfs`，其余同阶段 B macOS 构建；ad hoc 签名带 HVF 授权 |
| 宿主 Vulkan | Homebrew `molten-vk 1.4.2`、`vulkan-loader 1.4.363.0` | virglrenderer 运行时 dlopen `libvulkan.dylib`，启动时设 `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib`。宿主 `vulkaninfo` 存在 `evidence/host-vulkaninfo.txt`：有 `VK_EXT_external_memory_host`（`minImportedHostPointerAlignment = 0x4000`）、`VK_EXT_external_memory_metal`，没有 `VK_KHR_external_memory_fd` / `VK_EXT_external_memory_dma_buf` |
| 客体内核 | 合成器测试内核 6.12.58（同一份 `.config`、同样的 `compositor/kernel/patches`）+ [`patches/linux-6.12.58-000{1,2}`](../../simulator/gpu/venus/patches/) | [`kernel-job.sh`](../../simulator/gpu/venus/kernel-job.sh) 在 Builder VM 里编（第一次 373 秒，ccache 后 27 秒）；配置与合成器测试内核逐项相同（`kernel/config-diff.txt` 为空） |
| 工具 | meson 1.12.1、ninja 1.13.2、Apple clang 17.0.0、QEMU configure 用 Homebrew python 3.14.3 | — |

最终构建（`BUILD-INFO.txt`）：`qemu-system-aarch64` sha256 `1d45b771…6060bcf`，补丁集合哈希 `d32c1d99…1e0c97`，`libvirglrenderer` sha256 `476f9e0b…cc548e`。从压缩包和补丁重新构建一次，用这个二进制把第 2、4 步的运行重做了一遍（`runs/*-final3`、`runs/*-desk-lvp3`），结果相同。

### 走不通的接口（按碰到的顺序）

| # | 接口 | 版本 / 现象 | 处理 |
|---|---|---|---|
| 1 | virglrenderer 发布版没有 macOS 的 Venus | Homebrew `virglrenderer 1.3.0` 不开 Venus；1.3.0 源码的 Venus 只用 fd（dma-buf、opaque fd、udmabuf）导出主机可见内存，MoltenVK 和 macOS 都没有。上游主线 2026-09 到 12 月加了 macOS 支持（POSIX shm + `VK_EXT_external_memory_host` 导入、eventfd 模拟 `8f6c5eeb`、portability 枚举） | 用主线固定提交 |
| 2 | QEMU 的 `virtio-gpu-gl` 要宿主 OpenGL | 构建时要 `epoxy/egl.h`（Homebrew libepoxy `epoxy_has_egl=0`，configure 报 `Has header "epoxy/egl.h": NO`，设备不编进去）；运行时要显示后端 `gl=on`，Cocoa 没有；virgl（vrend）不能关 | `qemu-0001`：`venus=on` 且没有 GL 显示时用 `VIRGL_RENDERER_NO_VIRGL`，只跑 Venus |
| 3 | 16K 页宿主上映射 blob 失败 | 客体 4K 页，按 4K 粒度在 hostmem 窗口里排 blob；virglrenderer 在宿主用 `mmap(MAP_FIXED)` 映到 hostmem+偏移。QEMU：`virtio_gpu_virgl_map_resource_blob: failed to map(fixed) virgl resource: Invalid argument`；客体：`response 0x1200 (command 0x208)`、Mesa `failed to allocate/map ring shmem`。诊断（`runs/*-dbg2`）：偏移 0 的 135168 字节 ring 映射成功，下一个 1 MiB 在偏移 0x21000 失败。宿主小程序复现：偏移 0x1000 的 `MAP_FIXED` 报 EINVAL，0 和 16K 倍数成功 | virtio 规范有 `VIRTIO_GPU_F_BLOB_ALIGNMENT`，QEMU 11.1.4 和主线只有头文件 → `qemu-0002` 通告 `blob_alignment = 16384`；客体内核回移 Linux `7b5121c3374e`、`6bd7e82e2653`、`47248e0d8264`（`linux-…-0001`）。Mesa 26.3.1 的 Venus 已按 `VIRTGPU_PARAM_BLOB_ALIGNMENT` 对齐尺寸 |
| 4 | 客体内核不许部分映射 blob | 尺寸对齐后 Mesa 仍按原尺寸 mmap：`mmap failed: gpu_fd=3, handle=1, size=131268, offset=4294967296, err=Invalid argument`（6.12 要求 `vm_size == node size`） | 回移上游 `7f3b11934f96`（drm/virtio: Support partial maps of GEM objects，`linux-…-0002`） |
| 5 | HVF 下 `MAP_FIXED` 映射客体看不到 | 映射成功、没有报错，但 Venus 卡住：`stuck in ring seqno wait` … `aborting on expired ring alive status`。QEMU 的 map_fixed 路径把 blob 用 `MAP_FIXED` 盖到已映射进客体的 hostmem 上；KVM 有 MMU notifier 跟着新页，HVF 没有。宿主小程序验证 `MAP_FIXED` 盖在 `hv_vm_map` 过的范围上本身成功（所以是静默的） | `qemu-0003`：macOS 上不用 map_fixed，走内存子区域（`virgl_renderer_resource_map` + `memory_region_init_ram_ptr`，HVF 映射 blob 自己的页，要求偏移和尺寸 16K 对齐——#3 已保证）。改完 ring 立刻正常，说明问题就在这里 |
| 6 | 栅栏 10 ms 轮询（性能） | 没有 EGL 时 QEMU 不开异步栅栏回调，每 10 ms 轮询一次：每次提交到栅栏返回至少 9.3 ms，中位 11.5 ms，与 GPU 工作量无关（`runs/*-trace1`） | `qemu-0004`：只跑 Venus 时开 `VIRGL_RENDERER_ASYNC_FENCE_CB`（不需要 EGL），256² 一帧往返降到约 0.85 ms |
| 7 | 只跑 Venus 时没有 2D 资源 | 没有 vrend，virglrenderer 建不了 2D 资源：客体 KMS 的 dumb buffer、光标、扫描输出全失败，sway 显示不了 | `qemu-0005`（第 4 步用）：2D 命令交给 QEMU 自己的 2D 实现（pixman，同 `virtio-gpu-pci`），Venus 上下文和 blob 不变 |

还碰到一个环境问题：`brew install meson` 顺带装了 python@3.15 并把 `/opt/homebrew/bin/python3` 指过去，3.15 下 QEMU configure 报 `No matching distribution found for wheel>=0.34.2`。19:44 已改回 3.14.3（`brew unlink python@3.14 && brew link --overwrite python@3.14`），脚本固定用 `python3.14`，共享笔记里通知了其他会话。

## 2. 客体最小样例（M5.10.2 后半）

客体是空间桌面的测试镜像（只读，`snapshot=on`）+ 阶段 A initramfs + 上面的内核变体，4 vCPU、4 GB、HVF。启动器 [`run-guest.sh`](../../simulator/gpu/venus/run-guest.sh) 用 compositor 测试包的钩子（`psl.comptest=venus`）运行 [`guest/run.sh`](../../simulator/gpu/venus/guest/run.sh)，图形会话屏蔽掉。Venus 驱动是 Arch Linux ARM 的 `vulkan-virtio 1:26.3.1-3`（和镜像里的 mesa 同版本，sha256 `9c16f117…cdc83e1`，用 ALARM 构建密钥验过签名），离线 `pacman -U`。

| 项 | 值 |
|---|---|
| 客体内核 | 6.12.58 + 回移，`[drm] features: +virgl +edid +resource_blob +host_visible`、`+context_init +blob_alignment`，hostmem 窗口 `0x8000000000 +0x80000000` |
| Mesa | 26.3.1-arch1.3（`vulkan-virtio`、`vulkan-swrast`），vulkan-icd-loader 1.4.363.0 |
| 设备 | `Virtio-GPU Venus (Apple M4)`，driverID 22（MESA_VENUS），driverName `venus`，API 1.2.357，conformance 1.4.0.0，vendor 0x106b，INTEGRATED_GPU |
| 队列 | 4 个队列族，各 1 个队列，图形 + 计算 + 传输，timestampValidBits 64 |
| 内存 | 1 个堆 16 GiB；类型 DEVICE_LOCAL / DEVICE_LOCAL+HOST_VISIBLE+COHERENT+CACHED / DEVICE_LOCAL+LAZILY_ALLOCATED |
| 扩展 | 121 个设备扩展（Lavapipe 185）。有 `KHR_swapchain`、`timeline_semaphore`、`external_fence_fd`、`external_semaphore_fd`；**没有** `KHR_external_memory_fd`、`EXT_external_memory_dma_buf`（第 4 步的阻塞点） |

样例结果（`runs/*-final1`，与 `*-final3` 相同；时间是提交到栅栏返回，不含 CPU 检查）：

| 测试 | Venus | Lavapipe | 宿主原生 MoltenVK（对照） |
|---|---|---|---|
| compute 1 Mi × 16 轮，8 次，非零偏移 + 信号量 + 栅栏 + 哨兵 | 全对，约 1.0 ms/次 | 全对，17–21 ms/次 | 全对，GPU 0.22 ms |
| render 256²，8 帧，两帧在途 | 全对，约 0.85 ms/帧 | 全对，约 0.45 ms/帧 | 全对，约 1 ms（含检查） |
| render 1024²，4 帧 | 全对，约 1.5 ms | 全对，约 3.0 ms | — |
| render 3552×3840（链路原始尺寸），6 帧 | 全对，约 2.1 ms | 全对，约 19 ms | 全对，约 2.0 ms |
| 同上，每像素加 32 轮整数运算 | 全对，4–5.5 ms | 全对，约 383 ms | — |

- 小尺寸（256²）下 Lavapipe 反而更快：Venus 每次提交有约 0.8 ms 的固定往返（客体 → virtio → render server → MoltenVK → 栅栏回来）。
- 读回的 CPU 代价：客体读主机可见内存里的 3552×3840 一帧（54.6 MB）并逐像素比较约 17 ms，两种驱动一样（`wall_ms − fence_ms`）。
- Venus 下计算派发前后的一对时间戳会倒序（样例记 -2），渲染的时间戳正常；判断不依赖时间戳。

## 3. 证明工作落在 Apple GPU（M5.10.3）

**Metal System Trace 录不了**：这台 Mac 没有 Xcode，`xcrun xctrace` 不存在（装 Xcode 要十几 GB，留给用户决定）。代替办法，三样同时记：

1. **宿主 Metal 命令缓冲**：[`mtltrace.m`](../../simulator/gpu/venus/mtltrace/mtltrace.m)，经 `DYLD_INSERT_LIBRARIES` 注入 QEMU 及其子进程（virgl_render_server 和工作进程）。拦截 `MTLCopyAllDevices` / `MTLCreateSystemDefaultDevice`，第一次调用后替换具体命令缓冲类（`AGXG16GFamilyCommandBuffer`）的 `-commit`，每个命令缓冲完成时记一行：进程、宿主实时时钟、Metal 报的 `GPUStartTime` / `GPUEndTime`、状态、标签（MoltenVK 的 `vkQueueSubmit MTLCommandBuffer on Queue 0-0`）。先在宿主上直接对着 MoltenVK 验过。
2. **按进程的宿主 GPU 时间**：IORegistry `AGXDeviceUserClient` 的 `AppUsage.accumulatedGPUTime`，只算这台 VM 的进程树（和 gfxstream 路线同一个指标）；外加系统 GPU 利用率、进程树 CPU% 和 RSS（[`gpu-sampler.py`](../../simulator/gpu/venus/gpu-sampler.py)，0.2 秒一次）。
3. **客体提交序列**：样例 `phases` 每次提交一行（客体单调时钟，时段起止另记实时时钟）。

[`trace-summary.py`](../../simulator/gpu/venus/trace-summary.py) 用互相关估计客体→宿主时钟偏移（100 ms 一格，±3 s），按时段统计，每个时段两端各去 0.5 秒。命令：

```bash
simulator/gpu/venus/run-guest.sh --name trace3 --kernel venus --trace --lvp \
  --phases idle:8,compute:10,idle:8,render:10,idle:8,compute:10,render:10,idle:6 \
  --gpuargs --n,4194304,--rounds,64,--size,1024x1024,--loops,32
```

结果（`runs/20261212-205645-trace3/trace-summary.md`；同一次启动先 Venus 后 Lavapipe；客体→宿主偏移 0.0 秒，相关 0.99；Metal 命令缓冲 74032 个，状态全部为完成）：

| 驱动 | 时段 | 客体提交（9 秒） | 客体错项 | 宿主 Metal 命令缓冲 | 每次提交 | GPU 忙（命令缓冲区间并集） | 本 VM GPU 时间 | 本 VM CPU | RSS |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Venus | 空闲（3 段） | 0 | 0 | 0 | — | 0 % | 0 ms/s | 0.4–4 % | 0.97–1.01 GB |
| Venus | 计算 4 Mi × 64 轮 | 3606 / 3668 | 0 | 10911 / 11007 | 3.0 | 76 % | 857 / 863 ms/s | 20 % | 1.0 GB |
| Venus | 渲染 1024² × 32 循环 | 11162 / 11070 | 0 | 22340 / 22138 | 2.0 | 81 % | 820 / 822 ms/s | 37 % | 1.0 GB |
| Lavapipe | 空闲 | 0 | 0 | 0 | — | 0 % | 0 | 1–3 % | 0.94 GB |
| Lavapipe | 计算（同参数） | 34 / 35 | 0 | 0 | 0 | 0 % | 0 | 392 % | 0.95 GB |
| Lavapipe | 渲染（同参数） | 313 / 315 | 0 | 0 | 0 | 0 % | 0 | 389 % | 0.95 GB |

判据（文档第 3 节）三项同时成立：读回正确（每次提交抽查，错 0）、客体驱动身份是 Venus（`--expect venus`）、宿主 GPU 命令随工作量出现并按提交数成比例（计算每次 3 个命令缓冲——样例是两次 `vkQueueSubmit`，中间用信号量串起来；渲染每次 2 个），空闲和 Lavapipe 时段为 0。`trace2`（20:31）是同样的复测，判据同样成立（渲染提交率 1589 次/秒，trace3 是 1240 次/秒，运行间有波动）；`trace1`（异步栅栏补丁之前）提交率被 10 ms 轮询压到约 83 次/秒，其他判据同样成立。

测量时没有别的 QEMU 在跑（开始时 `pgrep qemu-system` 为空，系统 GPU 空闲利用率 2–4 %）。trace3 期间我在宿主上直接跑过约 1 秒的 MoltenVK 对照（不在注入范围内，不影响命令缓冲计数）。

## 4. 接入 Monado（M5.10.5）

快速模式的空间桌面原样运行（`simulator/interactive/guest/run.sh` 不改，拷进共享目录），外面包一层 [`guest/desktop.sh`](../../simulator/gpu/venus/guest/desktop.sh)：装 `vulkan-virtio`，用运行时配置给 psl 用户的 systemd 设 `VK_DRIVER_FILES`（Venus 或 Lavapipe）。QEMU 设备加 `xres=1280,yres=720`，客体就绪后保持若干秒、QMP 截屏、关机。

```bash
simulator/gpu/venus/run-guest.sh --name desk-venus1 --kernel venus --desktop venus --seconds 40
simulator/gpu/venus/run-guest.sh --name desk-lvp3 --kernel venus --desktop lvp --seconds 45 --cmd simulator/gpu/venus/guest/wsi-check.sh
```

| 运行 | 结果 |
|---|---|
| Monado 用 Venus（`*-desk-venus1`） | sway 起来了（2D 路径），Monado 选中 `Virtio-GPU Venus (Apple M4)` 后报 `VkPhysicalDevice does not support required extension VK_KHR_external_memory_fd` → `vk_create_device: VK_ERROR_EXTENSION_NOT_PRESENT` → 合成器初始化失败；帧号标记 0 帧，桌面窗口等 600 秒超时，截屏全黑 |
| 跨设备图像共享探针（gfxstream 会话的 `vkext-probe`，`*-share-probe`） | Venus：`vkGetPhysicalDeviceImageFormatProperties2` 外部内存（OPAQUE_FD 和 DMA_BUF）返回 -11，`exportable=0 importable=0`，启用 `VK_KHR_external_memory_fd` 建设备返回 -7。Lavapipe：OPAQUE_FD 8 帧全对（DMA_BUF 不支持） |
| 对照：同一个 QEMU，Monado 用 Lavapipe（`*-desk-lvp1`、`*-desk-lvp3`） | 21 秒就绪，三个窗口挂上；Monado 79.6 秒合成 791 帧，**9.9 帧/秒**（4 vCPU；README 的基线 12.0 帧/秒是 6 vCPU、Homebrew QEMU） |
| 单进程交换链 + Wayland 窗口呈现（vkcube，同一桌面里） | Venus 和 Lavapipe 都能跑：Venus 的 WSI 图像走 Mesa 的 prime blit（日志里 8 次 `vn_wsi_create_image: legacy_scanout=0, prime_blit=1`），8 秒内持续运行；放到单独的 headless 输出上全屏，grim 截图两边都是正确的 vkcube 画面（`results/vkcube-{venus,lvp}.png`） |

**阻塞点**：Mesa 26.3.1 的 Venus 只有在宿主渲染器提供 `VK_EXT_external_memory_dma_buf` 时才对应用开放 `VK_KHR_external_memory_fd` / `VK_EXT_external_memory_dma_buf`（`vn_physical_device.c`）。MoltenVK 没有 dma-buf；virglrenderer 主线在 macOS 上注入的 `VK_KHR_external_memory_fd` 只用来通过 Venus 的物理设备筛选（Mesa !40478 放宽的是筛选，不是应用可见的外部内存）。Monado 的服务和 OpenXR 客户端是两个进程，交换链靠外部内存 fd 共享，所以第一步建设备就失败。要走过去，需要上游在 macOS 宿主上实现 Venus 上下文之间的内存导出 / 导入（virglrenderer 的 shm + host-pointer 资源已经有了，缺的是 Mesa 的开放条件，以及 MoltenVK 能否在导入的主机内存上建平铺图像——gfxstream 路线在同类问题上看到导入后读到空白），不在本项目代码里。

没做的：DRM 租约（Venus 没有 `VK_KHR_display` / `VK_EXT_acquire_drm_display`，而且 Monado 设备都建不起来）、多图层、Vivian 取帧点（本构建根的 QEMU 不带 vivian-ep；要把这 5 个补丁并进阶段 B 的 macOS 构建，按本任务的约束不改 `stages/`）。只能经 CPU 读回时的读回耗时见第 2 节：链路一帧约 17 ms。

## 5. 结论（比较方案）

离屏数字来自同一客体镜像、同一样例。rutabaga/gfxstream 一列抄自 [gpu-gfxstream.md](gpu-gfxstream.md) 第 5 节（同样的参数和指标）；Venus 的“同参数”两行是 `run-guest.sh --cmp`（`runs/*-final2-cmp`）。

| 项 | Venus | Lavapipe（CPU） | rutabaga / gfxstream |
|---|---|---|---|
| 正确性：离屏 compute / render / 非零偏移 / 两帧在途 / 栅栏 / 3552×3840 | 全对（trace3 两个 Venus 段 29506 次提交，错 0） | 全对 | 全对 |
| 正确性：跨设备共享图像（Monado 必需） | **不支持**（外部内存不开放，报错明确） | 对（OPAQUE_FD） | **错**：OPAQUE_FD 导出失败；DMA_BUF 导入读到空白且不报错 |
| 驱动身份 | `DRIVER_ID_MESA_VENUS`，`Virtio-GPU Venus (Apple M4)` | `DRIVER_ID_MESA_LLVMPIPE` | `DRIVER_ID_MESA_GFXSTREAM` |
| 计算 1 Mi × 4096 轮 | p50 27.6 ms/次（GPU 24.1 ms），约 36 次/秒 | p50 4618 ms | p50 21.8 ms（GPU 21.1 ms） |
| 渲染 1024² × 8192 循环 | p50 32.8 ms/帧（GPU 31.1 ms），约 30.5 帧/秒 | p50 7891 ms | p50 32.5 ms（GPU 31.8 ms） |
| 每次提交的固定开销 | 约 0.8 ms（256² 往返）；异步栅栏补丁前约 10 ms | — | 约 0.7 ms |
| 3552×3840 一帧（渲染 + 拷到主机可见内存） | 约 2.1 ms（重着色 4–5.5 ms） | 约 19 ms（重着色 383 ms） | 未测 |
| 宿主 GPU（本 VM 进程，工作段） | 820–863 ms/秒，命令缓冲忙 76–81 % | 0 | 510–820 ms/秒 |
| 宿主 CPU（本 VM 进程，工作段） | 20–37 % | 约 390 %（4 vCPU 跑满） | 约 101 % |
| RSS（QEMU 进程树） | 约 1.0 GB | 约 0.95 GB | 约 1.26 GB |
| Monado 合成帧率 / 眼对吞吐 / 输入延迟 | 无（Monado 起不来） | 本构建 9.9 帧/秒（快速模式，4 vCPU）；README 基线 Bypass 4.2 / 4.1、DPU 0.84 / 0.79 | 无 |
| 维护代价 | 宿主：virglrenderer 未发布的主线（macOS 支持 2026-09 起才进）、Homebrew MoltenVK、QEMU 5 个补丁（约 120 行增删，其中 0002–0004 是 macOS/HVF 特有的缺口）；客体：内核回移 4 个上游提交（或换用含这些提交的新内核），Mesa 用 ALARM 现成包。要过第 4 步还缺上游 Mesa + virglrenderer + MoltenVK 三处 | 无 | 三套上游（gfxstream、rutabaga、QEMU 设备），第 4 步缺三处（见该文） |

判断：

- Venus 在 macOS 上能把客体 Vulkan 离屏工作正确地交给 Apple GPU，GPU 受限的负载下与 gfxstream 基本持平，比 Lavapipe 快一到两个数量级，宿主 CPU 从约 4 个核降到 0.2–0.4 个核。
- 但 Monado 的进程结构（服务 + 客户端共享交换链）需要客体驱动开放外部内存，这在 macOS 宿主上不存在；按文档规则这条路线**停在第 4 步**，阻塞点是“客体 Venus 不提供 `VK_KHR_external_memory_fd`（宿主无 dma-buf）”。与 gfxstream 相比，Venus 的失败是明确报错而不是静默读到空白。
- 离屏的倍数不能换算成 Monado 帧率：Monado 每帧还要跨进程共享、同步、上屏（快速模式经 sway 的 CPU 合成和 2D 扫描输出）和读回，这些正是走不通或没测的部分。日常桌面和回归继续用 Lavapipe；这条路线只在显式选用（`run-guest.sh`、`--kernel venus`、单独的 QEMU）时生效，不影响默认路径。

## 6. 复现

```bash
# 1. 宿主后端（全新构建约 6 分钟，-j4）
simulator/gpu/venus/build-host.sh
# 2. 客体内核变体（Builder VM）和共用样例
tools/workspace.py psl builder job --start --collect gpu/venus/kernel simulator/gpu/venus/kernel-job.sh
tools/workspace.py psl builder job --start simulator/gpu/venus/kernel-job.sh --clean      # 删 Builder VM 缓存盘上的构建树
tools/workspace.py psl builder job --start --collect gpu/samples/bin simulator/gpu/samples/build.sh
# 客体驱动：vulkan-virtio-1:26.3.1-3-aarch64.pkg.tar.xz 和 .sig（ALARM extra）放进 work/gpu/venus/guest-pkgs/，
#   gpgv --keyring <(gpg --dearmor < work/devtools/builder/archlinuxarm-build-key.asc) …sig …pkg.tar.xz
# 3. 第 2 步：离屏样例（Venus + Lavapipe + 跨设备共享探针；--cmp 加同参数比较）
simulator/gpu/venus/run-guest.sh --name samples --kernel venus [--cmp] [--debug]
# 4. 第 3 步：见第 3 节的命令（--trace 注入 mtltrace，结束时自动生成 trace-summary.md）
# 5. 第 4 步：见第 4 节的命令
```

`run-guest.sh` 的输出在 `work/gpu/venus/runs/<时间>-<名字>/`：`run.json`（二进制、内核、镜像的 sha256 和内核命令行）、`qemu-cmdline.txt`、`serial.log`、`qemu.log`、`qemu-guest-errors.log`、`results/`（样例输出、提交日志、客体版本和 virtio-gpu 能力）；`--trace` 时另有 `mtl.<pid>`、`gpu-util.tsv`、`host-load.txt`、`trace-summary.{md,json}`。

本轮的运行目录（`work/gpu/venus/runs/20261212-…`）：`200006-first`（未回移的内核，映射失败）、`200128-dbg1` / `200400-dbg2`（定位 #3）、`201412-align1` … `201849-align3`（#4、#5）、`202439-subregion1`（第一次通过）、`202635-trace1`、`203038-asyncfence1`、`203125-trace2`、`203758-desk-venus1`、`205053-share-probe`、`205136-desk-lvp1`、`205436-desk-lvp2`、`205645-trace3`、`210023-final1`、`210331-final2-cmp`，以及用最终脚本构建的二进制重做的 `desk-lvp3`、`final3`。构建根共约 2.7 GB（其中 rootfs 是 APFS 克隆，不另占空间）；中间产物（virglrenderer 1.3.0 源码、原始文件副本、Builder VM 上的内核构建树）已删。

## 7. 没做到的和下一步

- Metal System Trace 没录（没 Xcode）。若要按文档原样补，需要用户装 Xcode，然后在第 3 节的同一命令运行时 `xcrun xctrace record --template 'Metal System Trace' --attach <QEMU 进程>`。
- 第 4 步之后的 DRM 租约、多图层、Vivian 取帧点都没测（前提不成立）。Vivian 取帧要把 5 个 QEMU 补丁并进阶段 B 的 macOS 构建。
- 补丁的去向：`qemu-0002`（blob_alignment）、`qemu-0003`（HVF 不用 map_fixed）、`qemu-0004`（无 EGL 的异步栅栏）是 macOS 宿主上 QEMU 的真实缺口，值得整理后报上游；`qemu-0001` / `0005`（无 GL 的 Venus-only 模式）是否适合上游要看 QEMU 社区对“没有 GL 显示的 virtio-gpu-gl”的态度。
- 让 Monado 能用的上游工作：Mesa Venus 在 macOS 宿主上开放外部内存（基于 virglrenderer 已有的 shm 资源导出 / 导入），并确认 MoltenVK 能在导入的主机内存上建 Monado 需要的图像。这是一项独立的上游开发，不是本项目的配置问题。
- 本轮没比较输入延迟：Monado 在 Venus 上不出帧。
