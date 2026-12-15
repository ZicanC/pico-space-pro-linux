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
| 4 接入 Monado | **不通过，阻塞**：Monado 选中 Venus 设备后建设备失败，客体 Venus 不提供 `VK_KHR_external_memory_fd`（宿主没有 dma-buf，Mesa 不对应用开放外部内存），服务和客户端之间无法共享交换链。单进程的交换链 + Wayland 窗口呈现能用（vkcube）。**第二轮（第 8 节）打通了**：virglrenderer + Mesa 两处补丁之后，跨进程共享图像全对，desktop/ 的窗口和租约场景在 Venus 上全部通过 | `runs/*-desk-venus1`、`runs/*-share-probe`、`runs/*-desk-lvp3`；第二轮 `runs/*-share1`、`desk/` |
| 5 结论 | 离屏负载上 Venus 比 Lavapipe 快 10–100 倍、宿主 CPU 降一个数量级，数值正确；但 Monado 必需的跨进程内存共享在 macOS 宿主上不存在，路线停在第 4 步。日常桌面继续用 Lavapipe（第一轮的结论。第二轮已过第 4 步，见第 8 节。） | 第 5 节 |

> **现状（2026-12-15）：** 第二轮以后 Venus 接通了 Monado 和空间桌面。`psl displaytest --gpu venus` 的六格（Bypass、DPU、MR × 窗口、租约）都通过。M5.10 作为研究里程碑完成，见 [M5.10 结果](gpu-m510-results.md)。M5.11 五轮以后，macOS 27.3 上 Venus 的 bypass 约 71、dpu 约 60、mr 约 28 对/秒（8.6 的“12-15 后续（M5.11 第五轮）”一条，或 [m511-results.md](m511-results.md) 第 12 节）。构建都在 `psl build system` 的五步里（8.7）。Venus 仍要显式选用，默认是 Lavapipe。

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

**Metal System Trace 录不了**：这台 Mac 没有 Xcode，`xcrun xctrace` 不存在（装 Xcode 要十几 GB，留给用户决定）。（12-15 注：现在装了 Xcode 27.3，但 `xcode-select` 有意仍指向命令行工具。要用 `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer xcrun xctrace …`。Metal System Trace 还没有录。）代替办法，三样同时记：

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

## 4. 接入 Monado（M5.10.4）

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
#    --stock-mesa：用 ALARM 原包驱动。第二轮起 run-guest.sh 默认盖上补丁版驱动，复现第一轮必须加这个选项
simulator/gpu/venus/run-guest.sh --name samples --kernel venus --stock-mesa [--cmp] [--debug]
# 4. 第 3 步：见第 3 节的命令（--trace 注入 mtltrace，结束时自动生成 trace-summary.md）
# 5. 第 4 步：见第 4 节的命令
```

**第二轮之后复现第一轮**：第一轮客体用的是 ALARM 原包 `vulkan-virtio 1:26.3.1-3` 的 `libvulkan_virtio.so`（sha256 `2e95c680…`，每次运行记在 `results/guest-versions.txt`），宿主是不带补丁的 virglrenderer 主线 9dd17211。现在 `run-guest.sh` 和 `guest/desktop.sh` 默认盖上第二轮的补丁版驱动，所以第 3–5 步都要加 `--stock-mesa`。宿主的 `build-host.sh` 现在总会打上 virglrenderer 补丁，没有不打补丁的开关。这个补丁只改带外部内存的图像和外部属性查询，第一轮的离屏样例用不到它们；第 4 步原包驱动不提供 `VK_KHR_external_memory_fd`，同样停在那里。要逐字节复现第一轮的宿主，得先把 `patches/virglrenderer-*.patch` 移走再跑 `build-host.sh`，它会按补丁哈希重编。

`run-guest.sh` 的输出在 `work/gpu/venus/runs/<时间>-<名字>/`：`run.json`（二进制、内核、镜像的 sha256 和内核命令行）、`qemu-cmdline.txt`、`serial.log`、`qemu.log`、`qemu-guest-errors.log`、`results/`（样例输出、提交日志、客体版本和 virtio-gpu 能力）；`--trace` 时另有 `mtl.<pid>`、`gpu-util.tsv`、`host-load.txt`、`trace-summary.{md,json}`。

本轮的运行目录（`work/gpu/venus/runs/20261212-…`）：`200006-first`（未回移的内核，映射失败）、`200128-dbg1` / `200400-dbg2`（定位 #3）、`201412-align1` … `201849-align3`（#4、#5）、`202439-subregion1`（第一次通过）、`202635-trace1`、`203038-asyncfence1`、`203125-trace2`、`203758-desk-venus1`、`205053-share-probe`、`205136-desk-lvp1`、`205436-desk-lvp2`、`205645-trace3`、`210023-final1`、`210331-final2-cmp`，以及用最终脚本构建的二进制重做的 `desk-lvp3`、`final3`。构建根共约 2.7 GB（其中 rootfs 是 APFS 克隆，不另占空间）；中间产物（virglrenderer 1.3.0 源码、原始文件副本、Builder VM 上的内核构建树）已删。

## 7. 没做到的和下一步

- Metal System Trace 没录。12-12 时没有 Xcode。12-15 已装 Xcode 27.3，要补就在第 3 节的同一命令运行时用 `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer xcrun xctrace record --template 'Metal System Trace' --attach <QEMU 进程>`。
- 第 4 步之后的 DRM 租约、多图层、Vivian 取帧点都没测（前提不成立）。Vivian 取帧要把 5 个 QEMU 补丁并进阶段 B 的 macOS 构建。（第一轮的状态。第二轮已做：租约见 8.3，Vivian 取帧点用 `build-vivian-qemu.py` 编的 QEMU，见 8.4、8.5a，多图层见 8.5b。）
- 补丁的去向：`qemu-0002`（blob_alignment）、`qemu-0003`（HVF 不用 map_fixed）、`qemu-0004`（无 EGL 的异步栅栏）是 macOS 宿主上 QEMU 的真实缺口，值得整理后报上游；`qemu-0001` / `0005`（无 GL 的 Venus-only 模式）是否适合上游要看 QEMU 社区对“没有 GL 显示的 virtio-gpu-gl”的态度。
- 让 Monado 能用的上游工作：Mesa Venus 在 macOS 宿主上开放外部内存（基于 virglrenderer 已有的 shm 资源导出 / 导入），并确认 MoltenVK 能在导入的主机内存上建 Monado 需要的图像。这是一项独立的上游开发，不是本项目的配置问题。
- 本轮没比较输入延迟：Monado 在 Venus 上不出帧。（第二轮在 8.6 比较了输入到画面。）

## 8. 第二轮：空间桌面整条走 Venus（2026-12-13）

目标改成 M5.10 打通 Linux 空间桌面的完整 GPU 渲染链路：psl-desktop → Monado → 双眼输出由 Apple GPU 渲染，Vivian 取帧点拿到正确画面。第一轮停在第 4 节的阻塞点上，这一轮按代价从低到高试了两条路。

### 8.1 Monado 进程内模式：走不通

Monado v25.1.0 在进程内模式下（不构建 monado-service，应用和合成器在同一进程），客户端合成器（`compositor/client/comp_vk_client.c`）照样用 `vk_create_image_from_native` 按 fd 导入原生合成器分配的交换链图像。`state_trackers/oxr/oxr_vulkan.c` 无论哪种模式，都把 `VK_KHR_external_memory_fd` 列为必需的设备扩展。合成器的 VkDevice 和应用的 VkDevice 始终是两个，也没有共用一个 VkDevice 的路径。要走这条路得给 Monado 加一条新的共享设备路径，桌面还得改成进程内运行，代价比第二条高。只有栅栏同步有退路：没有 sync fd 时客户端会 `vkQueueWaitIdle`。

### 8.2 跨进程共享图像：Mesa 和 virglrenderer 两处补丁

| 上游 | 补丁 | 增 / 删 | 做什么 |
|---|---|---|---|
| virglrenderer 主线 9dd17211 | [`virglrenderer-0001-vkr-emulated-external-memory-images-macos.patch`](../../simulator/gpu/venus/patches/virglrenderer-0001-vkr-emulated-external-memory-images-macos.patch) | +140 / −1 | 主线在 macOS 上已经用 POSIX shm + host 指针导入冒充 opaque fd，可导出的内存也已经是 shm，缓冲区能共享。补丁补上图像：MoltenVK 的 optimal 图像，像素在它自己的 MTLTexture 里，不在绑定的内存里，导入方绑同一块 shm 什么也看不到；线性图像则是内存上的视图（以缓冲区为底的 MTLTexture）。所以带 `VkExternalMemoryImageCreateInfo` 的图像在宿主上建成线性的（`vkCreateImage` 和 `vkGetDeviceImage*` 两个查询都改），外部图像 / 缓冲区的属性查询由补丁自己回答，`vkCreateDevice` 去掉冒充的扩展，shm 导入时换成能接受 host 指针的内存类型（不换的话 MoltenVK 拒绝只有设备本地属性的类型）。线性图像在 MoltenVK 上只能 1 个 mip、1 层、单采样、不能是深度格式：外部图像的格式查询按线性回答，所以这些限制客体看得到；超出限制的外部图像，`vkCreateImage` 先用宿主的线性格式查询核对，对不上就返回 `VK_ERROR_UNKNOWN` 并记日志。不让 MoltenVK 自己报错，因为它会返回 `vkCreateImage` 不允许的错误码；`VK_ERROR_FORMAT_NOT_SUPPORTED` 也不在 `vkCreateImage` 允许的返回码里。**影响**：OpenXR 的双眼数组交换链（arraySize 2）和深度交换链在这条路上不能跨进程共享；桌面只用单层彩色交换链，不受影响 |
| Mesa 26.3.1 | [`mesa-26.3.1-0001-venus-opaque-fd-renderer-handle.patch`](../../simulator/gpu/venus/patches/mesa-26.3.1-0001-venus-opaque-fd-renderer-handle.patch) | +17 / −1 | 宿主渲染器没有 dma-buf、但有 `VK_KHR_external_memory_fd` 时，用 OPAQUE_FD 作渲染端句柄类型，对应用开放 `VK_KHR_external_memory_fd`。dma-buf 仍不开放：这种 blob 出了 Venus 没人能用，而且只要报告了 dma-buf，Venus 就会拒绝没有 DRM 格式修饰符的外部图像（MoltenVK 没有修饰符），WSI 也会离开软件路径 |

客体驱动在 Builder VM 里编：[`mesa-job.sh`](../../simulator/gpu/venus/mesa-job.sh) 只编 Venus，输入固定（Mesa 压缩包 sha256、venus-protocol v1.1.3 的提交号、Builder VM 的锁）。Builder VM 里 glibc、libdrm、wayland、expat、zstd 的版本和 rootfs 逐项相同。产物是 `libvulkan_virtio.so`（sha256 `fab14182…`）。同一个作业还打客体包 `psl-gpu-venus`（[`pkg/PKGBUILD`](../../simulator/gpu/venus/pkg/PKGBUILD)），包里只有 `/usr/lib/psl-venus/`（库和设备核对工具 `psl-venus-device`）和 `/usr/share/psl-venus/psl_venus_icd.json`。ICD 不放在 `icd.d` 里，只有 `VK_DRIVER_FILES` 指向它时才生效，日常 rootfs 不装。宿主端由 `build-host.sh` 打上 virglrenderer 补丁（补丁的哈希变了就重新编）。

**第一次验证：客体里两个进程共享图像**（[`guest/vkshare-probe.c`](../../simulator/gpu/venus/guest/vkshare-probe.c)）。程序先 fork，两个进程各自建 VkInstance：在 Venus 下是两个 virtio-gpu 上下文，在宿主上是两个 render server 工作进程。父进程按 Monado 服务的做法分配并导出 optimal、外部、专用分配的图像；子进程导入后按 psl-spaced 的做法写入；父进程读回到非零偏移，逐像素比较，前后各留哨兵字。运行命令是 `run-guest.sh --share --kernel venus`（`runs/*-share1`）：

| 驱动 | 256² copy | 1024² copy | 1024² clear | 2048² copy |
|---|---|---|---|---|
| Venus（补丁版） | 8 帧全对 | 8 帧全对 | 8 帧全对 | 8 帧全对 |
| Lavapipe | 8 帧全对 | 8 帧全对 | 8 帧全对 | 8 帧全对 |

反向对照：换回 ALARM 原包的驱动（`--stock-mesa`，`runs/*-share-stock`，驱动 sha256 `2e95c680…`），Venus 的四项都以退出码 4 结束（`VK_KHR_external_memory_fd missing`），Lavapipe 照样全对。可见是补丁带来的差别，探针也确实能判出“不支持”。同一次运行里原有的离屏样例 `venus-all` 仍然全对。外部图像的属性是 features=0x6（可导出、可导入），maxArrayLayers=1，因为线性图像只能 1 层、1 个 mip、单采样。

12-13 06:05 用评审后重编的探针（`ebb0f571…`，对端退出时父进程带回子进程的退出码）复跑：`runs/20261213-060540-share-r2` 两种驱动四项全对；`--stock-mesa` 的 `runs/20261213-060702-share-stock-r2` 里，Venus 四项由子进程报 `UNSUPPORTED VK_KHR_external_memory_fd missing`，父进程以同样的退出码 4 结束（以前是父进程自己读到对端断开），Lavapipe 全对。两次里 gfxstream 会话的 `vkext-probe`（`venus-share-sameproc`）都是 rc=1：它还要求 `VK_EXT_external_memory_dma_buf`，补丁有意不开放（见上表），第一轮和 `share1` 也一样。

### 8.3 空间桌面在 Venus 上

**快速模式**（`run-guest.sh --desktop venus --kernel venus`，`runs/20261213-001718-desk-venus2`）：Monado 在 Venus 上建设备成功，会话 running，3 个窗口都挂上了。截屏和第一轮 Lavapipe 的截屏（`desk-lvp3`）相比，911 360 个像素里有 446 个不同（非黑像素 34 586 个），出入在窗口内容上。

**desktop/ 自带的 QEMU 场景和判定器**：调用的是 `desktop/tests/in-container/orchestrate.py` 和 `checks.py`，只读调用、不改。包装脚本是 [`desktop-check.sh`](../../simulator/gpu/venus/desktop-check.sh)，和 `desktop/tests/run-qemu.sh` 只差三处：QEMU 换成 Venus 版（经一个小包装把 `virtio-gpu-pci` 这一个参数换成 `virtio-gpu-gl-pci,venus=on,blob=on,hostmem=2G`），内核换成 Venus 变体，客体先装驱动、设好 `VK_DRIVER_FILES`。判据是 desktop/ 原来的那套：三个窗口在两眼画面里的投影逐点比对，键盘移动和缩放，固定，重启会话后恢复，关掉一个应用，布局文件损坏，另有反向用例。加速方式是 HVF，所以这里只看画面对不对，不出时序结论。

| 场景 | Venus | 证据（`work/gpu/venus/desk/`） |
|---|---|---|
| desktop-window（Monado 在 sway 里开全屏窗口，3 个 quad 图层） | **PASS 80 / 0**；12-13 06:09 复跑 **PASS 80 / 0** | `20261213-003822-desktop-window-venus/`、`20261213-060941-desktop-window-venus/` |
| desktop-lease（DRM 租约直出） | 第一次失败（见下），改用 dumb 扫描输出后 **PASS 81 / 0**；06:12 复跑 **PASS 81 / 0** | `*-desktop-lease-venus/`（三次） |
| 对照：desktop-window，Lavapipe，同一个 QEMU、内核、包装 | PASS 80 / 0（Monado 只映射了 `libvulkan_lvp.so`）；06:16 复跑 PASS 80 / 0 | `20261213-012656-desktop-window-lvp/`、`20261213-061606-desktop-window-lvp/` |
| 对照：desktop-lease，Lavapipe | PASS 81 / 0（`auto` 在 Lavapipe 上也解析成 dumb） | `20261213-061920-desktop-lease-lvp/` |
| desktop-mr / desktop-replay | 没跑：要 `desk-drag` 录制，构建副本里没有，生成录制是 desktop/ 的事 | — |

每次运行都在客体里确认过：monado-service 只映射了 `/usr/lib/libvulkan_virtio.so`（补丁版，sha256 同上），没有 `libvulkan_lvp.so`，Monado 日志里选中的是 `Virtio-GPU Venus (Apple M4)`（`results/monado-maps.txt`、`monado-device.txt`）。

**租约上的发现**：Venus 经 Mesa 的公共 WSI 报告了 `VK_KHR_display`、`VK_EXT_direct_mode_display`、`VK_EXT_acquire_drm_display`，合成器的 `LEASE_SCANOUT=auto` 因此选了 vulkan 直出。但在 virtio-gpu 上 `vkCreateSwapchainKHR` 报 `VK_ERROR_FEATURE_NOT_PRESENT`：租来的 DRM fd 上没法扫描输出 Venus 的图像，宿主没有 dma-buf。Monado 随后退出，测试等满 2400 秒超时。Venus 下改为固定 `LEASE_SCANOUT=dumb`（Monado 的 `direct_wayland_dumb`：每帧读回一次再拷进 KMS dumb buffer）。渲染仍在 GPU 上，只有上屏这一步经 CPU，这一步的耗时要单独记（第 8.6 节）。

另一个现象：两次运行里 Monado 都报了 `vk_csci_get_image_external_support: VK_ERROR_FORMAT_NOT_SUPPORTED`，是某种格式的外部图像查询被拒（线性图像不能是深度格式）。Monado 把这种格式从交换链格式里去掉，接着正常运行。要用深度交换链的 OpenXR 应用会受影响，桌面不用。

### 8.4 用 displaytest 判据核对 Vivian 取帧点：准备

按父会话定的方案 A，对 devtools 的改动保持最小：

- `psl displaytest --gpu none|venus`，默认 none，行为完全不变。选 venus 时，后端名加 `-venus` 后缀；找不到这个后端描述就报错退出，不回退。
- `--gpu venus` 时，测试画面客户端出了第一帧以后，在客体里核对设备（`Session.check_gpu`）。monado-service 和测试画面客户端都必须映射了选中的驱动库，并且没有 `libvulkan_lvp.so`；选中的 ICD 给出的设备名要匹配 `^Virtio-GPU Venus \(Apple `：宿主那边的设备也必须是 Apple GPU，`Virtio-GPU Venus (llvmpipe …)` 这类宿主软件设备同样判失败。QEMU 包装脚本把宿主的 `VK_DRIVER_FILES` 固定为 MoltenVK 的 ICD。对不上就抛错，用例判失败。核对结果写进证据记录的 `display.gpu_check`，内容有：客体驱动的 sha256；宿主文件的 sha256（补丁版 QEMU、包装脚本、`VIVIAN-QEMU-INFO.txt`、virglrenderer、render server、内核 Image 和 `SHA256SUMS`、MoltenVK 的 ICD 和 dylib、Vulkan 加载器）；`host_versions`，即宿主 MoltenVK 和 vulkan-loader 的版本，从 Homebrew 的 `opt/` 链接读。`--gpu venus` 不能配 `--replay`。
- **启动前的宿主检查**（`host_check_problems`，后端描述的 `selftest.frames.gpu.host_checks`）：`build-vivian-qemu.py --check` 查补丁版 QEMU 是不是当前阶段 B overlay 和补丁编的，`kernel-export.py <变体> --check` 查内核变体和阶段 B 的模块树、config、Module.symvers 配不配套。哪项不通过就算缺前提，不启动，并给出重编命令；不自动重编，也不回退。
- **模型的标识**：原生运行方式下 `native_qemu_binary` 是包装脚本。`model_image_id` 和 `model_identity.qemu_binary_sha256` 记真正跑的二进制（`selftest.frames.gpu.qemu_binary`），包装脚本另记在 `qemu_wrapper` / `qemu_wrapper_sha256`。包装脚本里没写这个二进制就判采集失败。
- **与原厂的差别**：`--gpu venus` 的记录里，`differences_from_vendor` 中说软件渲染和 2D virtio-gpu 的两条换成 GPU 路线的说法，具体差别取自后端描述的 `selftest.frames.gpu.differences_from_vendor`（租约的两个多一条 dumb 扫描输出）。
- 包固定目录 `PSL_DISPLAYTEST_PACKAGE_DIR` 现在 `.pkg.tar.zst`、`.xz`、`.gz` 都认，`psl-gpu-venus`（`.xz`）也能固定。
- 本任务在 `displaylive.py` 里 +146 / −8，在 `displaytest.py` 里 +35 / −2（这是 `--gpu` 选项那一轮的；8.5a 的采集改造另外加了不少，见 `git diff`）（两个文件里别的会话没提交的改动都保留，所以 `git diff` 的行数更大：M3 会话的一行、M5.11 的 refdec）。单元测试：`test_displaylive.GpuTest` 7 个（描述文件的比对覆盖 window、lease、dpu、dpu-lease 四对）、`GpuHostTest` 5 个（含证据记录里的 QEMU 路径是 WORK 下的相对路径），`test_displaytest.GpuCommandTest` 4 个，包固定的老用例加了 `.xz` 的情形。`cd devtools && python3 -m unittest discover -s tests/unit`（12-13 07:30）：983 个，OK（跳过 10 个）。
- 后端描述 `devtools/local/emu/backends/vivian-qemu-frames{,-notap,-lease,-lease-notap,-dpu,-dpu-lease}-venus.json`，由原来的描述生成，单元测试保证除了 GPU 路线以外没有别的差别（DPU 的两个是 12-13 06:07 按同样的变换补的，`psl displaytest --link dpu --gpu venus` 用；DPU 没有不接取帧点的变体，原来的描述也没有）。改的有：`native_qemu_binary` 换成 [`qemu-vivian-venus.sh`](../../simulator/gpu/venus/qemu-vivian-venus.sh)，它设 `DYLD_FALLBACK_LIBRARY_PATH`（好让 render server 找到 Homebrew 的 libvulkan），把宿主 ICD 固定为 MoltenVK，然后执行 [`build-vivian-qemu.py`](../../simulator/gpu/venus/build-vivian-qemu.py) 编的 vivian-ep + Venus 补丁的 QEMU（现在 6 个补丁，第 6 个见 8.5；采集改造后重编为 `66a48f52…`，见 8.5a）；显卡参数；内核；`runtime_env` / `client_env` 的 `VK_DRIVER_FILES`；`extra_packages` 加 `psl-gpu-venus`；租约的两个另设 `session_conf` LEASE_SCANOUT=dumb。
- 内核变体由 [`kernel-emu-job.sh`](../../simulator/gpu/venus/kernel-emu-job.sh) 编：阶段 B 的 emu / emu-hmd 用同一份 `.config`、同一个 Kconfig.stageb、同样的 clang 23，再加两个 blob 回移补丁。作业要求 `Module.symvers` 和阶段 B 的逐行相同，两个变体都满足，所以阶段 B 导出的模块树（含 Vivian 驱动）原样沿用。Image 的 sha256：emu `e2bc26cd…`，emu-hmd `807a920f…`。
- **内核的证据字段**：证据记录从 Image 旁边的文件读内核身份（`config-<release>`、`EXPORT-INFO.txt`、`modules.list`、`SHA256SUMS`，后者的 sha256 就是 `modules_sums_sha256`）。原来作业只写了一个只含 Image 的 `SHA256SUMS`，意思和阶段 B 不同，config 和模块的身份也丢了。现在由宿主上的 [`kernel-export.py`](../../simulator/gpu/venus/kernel-export.py) 按阶段 B 导出目录的格式补齐。`SHA256SUMS` 包括本目录的 Image、config、kernelrelease、`EXPORT-INFO.txt`、模块列表，再加阶段 B 的 `lib/modules/…` 各行（客体实际拿到的模块树），所以同时说明内核、配置和模块。`EXPORT-INFO.txt` 写明 config、Module.symvers、模块树的来处和它们的 sha256。两个变体已导出（`SHA256SUMS` 的 sha256：emu `03fcdc8f…`，emu-hmd `79989937…`）。一个已知的出入：模块树里的 `System.map` 是阶段 B 的 Image 的。作业以后不再写 `SHA256SUMS`，改写 `Image.sha256`，`build-info.txt` 多记一行比较时阶段 B 的 Module.symvers 的 sha256。

**客体包 `psl-gpu-venus-26.3.1-1-aarch64.pkg.tar.xz`**（sha256 `c226c4fa…`，xz 压缩，约 500 KB）：

| 路径 | 内容 |
|---|---|
| `/usr/lib/psl-venus/libvulkan_virtio.so` | 补丁版 Venus 驱动（sha256 `fab14182…`） |
| `/usr/lib/psl-venus/psl-venus-device` | 设备核对工具（[`guest/vkdevice.c`](../../simulator/gpu/venus/guest/vkdevice.c)），每个物理设备一行 `device index=… name="…" driverID=… driver="…"`，`Session.check_gpu` 读它 |
| `/usr/share/psl-venus/psl_venus_icd.json` | ICD，`library_path` 指向上面的库；不在 `icd.d` 里，加载器不会自己找到 |
| `/usr/share/psl-venus/build-info.txt` | Mesa 压缩包和补丁的 sha256、venus-protocol 提交号、Builder VM 的内核和 gcc / glibc / libdrm / wayland / expat / zstd 版本、库的 NEEDED 列表 |
| `/usr/share/licenses/psl-gpu-venus/license.rst` | Mesa 的许可证 |

依赖只有 rootfs 里已有的库（expat、glibc、libdrm、systemd-libs、vulkan-icd-loader、wayland、zlib、zstd），文件时间和 builddate 固定为 `SOURCE_DATE_EPOCH=1763596800`。日常 rootfs 和 stages/ 下的包列表都没有引用它，只有 `-venus` 后端描述的 `extra_packages` 在会话开始时把它装进客体。12-13 04:22 第二次构建（作业名 `m510-venus-mesa`，构建树清空后从头编，ninja 259 步）：`libvulkan_virtio.so`、`psl-venus-device` 和整个包都和第一次逐字节相同（`fab14182…`、`29b155a1…`、`c226c4fa…`）。两次在同一台 Builder VM 上，作业用了 ccache（如果装了的话），所以这只说明同一环境里可重复，不等于换一台机器也能复现。Builder VM 自己的工具链版本记在 build-info 里，但没有单独锁定。

**Venus 版 Vivian QEMU 和阶段 B overlay 的对应**：`stages/stageB/qemu/overlay/hw/misc/vivian/` 还在被别的会话改。构建开始前先删掉 `VIVIAN-QEMU-INFO.txt`，构建和检查都成功后才写回。写回的内容是这个二进制的输入（QEMU 压缩包、configure 参数、overlay 摘要、每个补丁的 sha256）和二进制本身的 sha256。overlay 摘要按 `sync_overlay` 实际拷贝的文件集合（`files_under`，不含 `.DS_Store` 和编辑器备份）计算。`--check` 不构建，拿记录和当前的输入、二进制比，有出入就退出 1 并列出来；构建失败时不留记录，`--check` 也就不会说“最新”。12-13 03:05 用旧版 `--check`（拿构建目录里的 overlay 副本比）查过一次，结果一致。改成现在的格式以后，现有二进制没有新格式的记录，而且 04:30 前后 overlay 又变了（摘要从 `f793c84e…` 变成 `df850bb6…`），所以跑 displaytest 之前要重编一次。12-13 04:19 按 M5.11 定稿的 overlay（`df850bb6…`，59 个文件）重编：二进制 sha256 `6a5f2499…`，`--check` 判为最新。在构建副本上用 displaylive 的宿主检查跑两个 `-venus` 描述（窗口、租约），都通过。12-13 06:22 第一次跑 displaytest 时 QEMU 启动就退出（见 8.5），加了第 6 个补丁后于 06:24 重编（增量，只重编了 `virtio-gpu-base.c`）：二进制 sha256 `43c9d2a6…`，overlay 摘要不变（`df850bb6…`，M5.11 最后的 DFS hold 越界读修正 03:59 已在内），`--check` 判为最新。

### 8.5 displaytest 的结果：模型侧全对，现场采集的时序假设在 GPU 下不成立

12-13 06:22 起跑（M5.11 的虚拟机都已关，`build-vivian-qemu.py --check` 和两个 `kernel-export.py --check` 都通过）。

**先修了两处才跑得起来：**

1. **QEMU 第 6 个补丁** [`qemu-0006-virtio-gpu-venus-only-console-not-gl.patch`](../../simulator/gpu/venus/patches/qemu-0006-virtio-gpu-venus-only-console-not-gl.patch)（+8 / −1）。第一次运行时 QEMU 一启动就退出：`The console requires a GL context.`。`virtio-gpu-gl-pci` 的控制台总是报 `GRAPHIC_FLAGS_GL`，Vivian 模型的取帧点（`vivian-ep frame-tap=console`）挂的是普通的显示监听者，QEMU 不让它挂到 GL 控制台上。`run-guest.sh` 和 `desktop-check.sh` 用 `-display none`，没有监听者，所以以前没碰到。可是 Venus-only 的设备（没有宿主 OpenGL，qemu-0001）扫描输出全走 qemu-0005 的 pixman 2D 路径，本来就不需要 GL 上下文。补丁让这种设备不报 GL 标志；有 OpenGL 显示或不开 Venus 时和上游一样。`launch.py` 的 `frame-console` 也靠这个补丁。
2. **证据记录里的宿主路径**：记录的注释里写了真正的 QEMU 二进制的绝对路径，`evidence.validate` 拒绝写入（“记录里有宿主的家目录路径”）。`Session._real_qemu` 改用 `emu._public_path`，写成 WORK 下的相对路径，单元测试补了一条。

**三次运行**（`psl displaytest --gpu venus`、`--path lease --gpu venus`、`--link dpu --gpu venus`；TCG，和对应的 Lavapipe 描述一样）：

| 运行 | 证据记录 | GPU 核对 | chain 的模型侧检查点 | 结论 |
|---|---|---|---|---|
| window | `20261213-113548-display` | 通过：`Virtio-GPU Venus (Apple M4)`，monado-service 和 psl-xr-bars 只加载 `/usr/lib/psl-venus/libvulkan_virtio.so` | rpc-display-on、model-continuity、panel-left / right / fresh / continuity / pairing 全 PASS | FAIL（7 / 7） |
| lease | `20261213-113905-display` | 通过（同上） | 同上，全 PASS | FAIL（7 / 7） |
| dpu（window） | `20261213-114224-display` | 通过（同上） | 同上，外加 dfs-meta、error-centre / boundary / periphery 全 PASS | FAIL（11 / 10，跳过 1） |

三次的失败都出在同一处：**ap-frames**（段内 8 个连续帧号每一个都要从 AP 侧的 screendump 像素里解出来）只拿到 1–2 个帧号；随之 **model-frames** 报“模型收到了 AP 没有提交过的帧号”，因为 AP 那边的列表几乎是空的。原因是采集方式的时序假设：AP 侧是 3552×3840 的 QEMU screendump，约 1.7 秒采一张；displaytest 的判据和采集按“软件渲染下合成器约 8 秒才出一帧”设计（记录里与原厂的差别也这么写）。Venus 下 Monado 在 TCG 里约 4.7 帧/秒（帧号 5→28 用了 4.9 秒），只能截到约八分之一的帧。试过 `XRT_COMPOSITOR_DEFAULT_FRAMERATE=1`，窗口路径不认，帧率没变（只在构建副本上试，没留下改动）。

**反向用例在这个速度下也不可靠。** 离线重判每个用例留下的采集（`displaytest.judge`）：

| 用例 | 该失败的检查点 | window | lease | dpu |
|---|---|---|---|---|
| model-disconnected | model-frames | 检出（模型一帧都没收到） | 检出 | — |
| eyes-swapped | panel-left | 检出 | 检出 | 检出 |
| stale-replay | panel-fresh | **没检出** | **没检出** | 检出 |
| frame-dropped | panel-continuity | **没检出** | 检出 | — |

没检出的那几次，左右眼的帧号序列完整、严格递增：故障打在了段外。harness 等 screendump 上出现段首的帧号才发 hook（`eyes fault stale 2` / `drop 1`），这时模型已经往前走了好几帧。DPU 的 5 个元数据注入用例和 refdec 没跑成：它们要用 chain 留下的输入帧作底图，chain 因为 ap-frames 失败没有留。

**结论**：GPU 这条渲染链路端到端是通的：Monado 和测试画面客户端确实跑在 Apple GPU 上，Vivian 取帧点拿到的每一帧，帧号、眼别、像素区域、左右配对都对。但 displaytest 现场采集的时序设计（AP 用 screendump 采样定段、按采样时机发故障 hook）只适合几秒一帧的软件渲染，所以按现有判据，`--gpu venus` 的三次都判 FAIL，而且反向用例的检出不可信。只放宽 ap-frames 会让反向用例“假通过”，不可取。

**父会话的决定（12-13）：判据不变，`--gpu venus` 如实记 FAIL**；之后改采集方式（按模型侧的帧号定段、由模型在指定帧号上施加故障），见 8.8。以 window 的记录 `20261213-113548-display` 为准，在 GPU 速度下：

| 检查点 / 用例 | 在 GPU 速度下 | 理由 |
|---|---|---|
| GPU 核对（`display.gpu_check`） | 有效 | 在客体里直接读进程映射和设备名，和帧率无关 |
| rpc-display-on | 有效 | 读模型的 transcript |
| model-continuity | 有效 | 模型证据表里的帧号，模型自己连续记录 |
| panel-left / right / fresh / continuity / pairing（正向 chain） | 有效 | 模型落盘的每一帧都由开发工具从像素独立解码，不靠采样 |
| model-disconnected | 有效 | 不接取帧点是整次运行的状态，和 hook 时机无关 |
| eyes-swapped | 这次检出了，但不可靠 | `eyes fault swap 3` 只换 3 帧，和 stale-replay、frame-dropped 一样按截屏时机发；这次 3 次都落进了段里，是碰巧（先前写成“整段持续”，不对） |
| refdec（dpu） | 判据有效，这次没跑成 | 离线解码一帧留下的输入帧；chain 因 ap-frames 失败没有留帧 |
| **ap-frames** | **无效** | 要求段内每帧都被 1.7 秒一张的截屏拍到，4.7 帧/秒下做不到 |
| **model-frames** | **无效** | “是 AP 提交过的帧号”拿 AP 采样列表比，列表几乎是空的 |
| **stale-replay、frame-dropped** | **无效** | 故障只打几帧，hook 按截屏时机发，落在段外（有时检出、有时没有） |


### 8.5a 采集改造：按模型帧号定段，故障由模型在指定帧上施加（12-13）

父会话定的改法，模型和 harness 两边都改，默认路径也跟着换（判据在默认路径上不放宽，见下）：

**模型（stage B overlay，默认行为不变，两个都有 qtest）：**

- `eyes fault <种类> [n] at=<帧号>`（`vivian-eyes.c`）：故障等输入帧的帧号到了 `at` 才开始，`at` 已过就从下一帧开始；`eyes status` 多一个 `fault_at=`，开始时 transcript 记 `fault-start kind=… at=… frame=…`。qtest `qtest-vivian-eyes.py` 6b 节（等到第 9 帧才丢、stale 在第 8 帧、晚到的 hook、参数错误）。
- `frame dump on|off`（`vivian-frame.c`）：off 时证据表和 transcript 照样每帧一行，只是不写 PPM 和旁注。改造后第一次在 Venus 上跑时磁盘被写满：模型每帧都落盘（bypass 一帧连两只眼约 80 MB），以前只有段内的帧会被 harness 删掉，软件渲染下段外没几帧，GPU 下一秒约 5 帧，几分钟就是十几 GB。qtest `qtest-vivian-frame.py` 7b 节。
- 两份 QEMU 都重编：stage B 的 macOS 版 `3d129904…`（原生 qtest 21 个全过，eyes 370 项、frame 111 项），Venus 版 `66a48f52…`（overlay 摘要 `155e9729…`，`--check` 最新）。

**harness（`devtools/psl/displaylive.py`）：**

- `segment_model`：先看模型证据表里帧号前进的速度，段首放在当前帧号之后约 5 秒（软件渲染下 2 帧，Venus/TCG 下约 15–30 帧）；故障 hook 带 `at=<段内第二帧>`（和原来“段首出现后才发”一样落在第二帧，重放旧帧时面板重复的仍是段内的帧号）；段至少 8 帧，延长到 AP 截屏在段内至少采到 3 个帧号（最长 64 帧）。故障实际从哪一帧开始，从 transcript 的 `fault-start` 读回来记进采集；不在段内就判采集失败。
- 段外不落盘：段开始时 `frame dump off`，发完 hook 打开，到段尾再关；段首之前落盘的随即删掉。DPU 注入的那一帧前后开关一次。
- 截屏偶尔不完整（负载高时 QEMU 写到一半停顿半秒）：重截一次，再不全这一次不算。
- model-disconnected 那次启动模型不收帧，段仍按 AP 截屏定，同样要截到 3 个帧号。

**判据（`devtools/psl/displaytest.py`，只对带 `source.segment` 的采集；MR、合成样例、旧采集照原来的判）：**

| 检查点 | 判什么 | 观察是否独立 |
|---|---|---|
| ap-frames（改名“AP 侧采样到的帧”） | 截屏采到 ≥3 个帧号，像素可解、严格递增、在段内、尺寸对；模型也收到的帧，截屏的像素摘要和模型收到的相同。实际值写“截屏采到 N 帧 / 段内 M 帧” | 独立（宿主截屏 vs 模型落盘） |
| model-frames | 模型收到 ≥8 个帧号、在前进；每个都是 AP 提交过的（截屏采到的或运行时日志里有的） | 运行时日志是 AP 自报 |
| model-continuity（改名“段内完整”） | 截屏采到的帧（扫描输出上确实有）模型一个不缺，缺了判失败；模型帧号和运行时日志之间的差只列出 | 只有截屏那一半独立 |

**和父会话原话的出入**：父会话说段内完整性取自“模型侧自己连续的帧号”。实际跑下来，Venus 下模型的帧号并不连续：运行时日志里有 77、85，模型的输入行从 76 直接到 78，中间也没有被拒的行。取帧点根本没收到这一帧的显示更新：合成器（sway）用后一帧盖掉了还没上屏的那一帧，这一帧画过，但从没到过扫描输出。所以“模型帧号连续”在 GPU 速度下判不了链路丢帧；运行时日志又是 AP 自报（同源）。现在只把截屏采到的帧当作完整性的独立证据，其余的差在实际值里列出来，写明“和链路上丢帧分不开”。记录里 `display.segments` 写了每段的来历、截到哪些帧、故障在哪一帧开始，`differences_from_vendor` 多一条说明。这套采样判据只用于 GPU 路线：harness 在段的来历里写 `ap_every_frame`（`--gpu none` 时为真），为真时 `judge` 用原来的判据，段内每一帧都要从截屏像素里解出来、AP 提交过的帧模型一个不能缺，运行时日志里有、截屏和模型都没有的帧照旧判失败（12-13 提交前审查时补上；在这之前默认路径也走了采样判据，规则上比原来松，见下表后的说明）。

**结果：Venus 3 条、默认路径 6 条，全部 PASS**（12-13 08:14–09:58，代码是最终版本；Venus 的 window、lease 在最后又跑了一遍，下表是那一遍）：

| 运行 | 证据记录 | 用例 | 段（帧数 / 截屏采到） |
|---|---|---|---|
| Venus window | `20261213-145009-display` | 5 / 5 | 23–76 帧 / 3–4 帧 |
| Venus lease | `20261213-145431-display` | 5 / 5 | 21–141 帧 / 3–4 帧 |
| Venus dpu（window） | `20261213-132959-display` | 9 / 9（含 5 个元数据注入、refdec：第 96 帧逐像素相同） | 17–24 帧 / 3–4 帧 |
| 默认 bypass window | `20261213-133341-display` | 5 / 5 | 8 帧 / 8 帧 |
| 默认 bypass lease | `20261213-134504-display` | 5 / 5 | 8 帧 / 8 帧 |
| 默认 dpu window | `20261213-135607-display` | 9 / 9（refdec：第 20 帧） | 8 帧 / 8 帧 |
| 默认 dpu lease | `20261213-140235-display` | 9 / 9 | 8 帧 / 8 帧 |
| 默认 mr window | `20261213-140853-display` | 14 / 14（MR 走原来的采集，没改） | — |
| 默认 mr lease | `20261213-142942-display` | 14 / 14 | — |

- 反向用例在两条路径上都在该失败的检查点检出：model-disconnected → model-frames，stale-replay → panel-fresh，frame-dropped → panel-continuity，eyes-swapped → panel-left，DPU 的元数据注入 → dfs-meta / error-centre。每个故障都从 `at` 指定的那一帧开始（记录里 `display.segments.cases.*.fault_started_at`）。
- 默认路径每段仍是 8 帧、每帧都截到；模型帧号和运行时日志之间没有差。上表默认路径的 6 条是在补上 `ap_every_frame` 之前跑的，当时用的是采样判据；按这些实际值，原来的判据也会通过，但要以 M5.9 最终回归里按严格判据重跑的结果为准。
- Venus 下截屏只采到段内一小部分帧（3–4 帧 / 17–141 帧），**这部分是独立观察**；没截到的帧只靠模型自己的落盘图和运行时日志。chain 段里运行时日志有、模型没收到的帧：window 1 个、dpu 3 个、lease 0 个（合成器盖掉的帧，见上）。
- 要恢复“每帧都有独立观察”，需要比 screendump 快得多的 AP 侧采集（例如在扫描输出上挂一个只记帧号和摘要的钩子），或者让被测链路慢下来；这次不做。

### 8.5b MR 在 Venus 上（12-14）

MR 的 displaytest 原来没有 `-venus` 描述。12-14 补了两份（`vivian-qemu-frames-mr-venus.json`、`-mr-lease-venus.json`，变换和 lease 的 Venus 版相同：两份 MR 描述都用 emu-hmd 内核），第一次跑两条都是 0/14。原因有三个，都和 MR 的相机时间有关：

1. **模型的时钟跟着帧号走。** 每收一帧，显示时间按帧号前进一个间隔（`vivian-eyes.c` 541–557）。相机目录按设计在第 13、17、21 帧之后少三次曝光，所以第 22 帧断流。Venus 下模型约 5 秒就收完了第 1–22 帧，这时 harness 还在做 GPU 核对。断流后显示服务进 abnormal，模型拦掉所有帧（结束时 `in=22 drops=6111`）。
2. **MR 的现场采集还是旧的。** 8.5a 只改了 bypass 和 DPU。MR 的 `_run_mr_main` 按 AP 截屏取段：chain 取到了第 34–37 帧，模型已经在第 22 帧停住，这一段是空的。相机异常的事件计数又是在断流之后才取的，等新事件永远等不到。后面的现场用例和 8 个重放用例都跟着失败。
3. **相机录制只有 6 秒。** 派生目录只取 6 秒（约 432 帧）。即使断流排对了，GPU 速度下一两分钟就放完，之后一直断流。交互模拟器也有同样的问题，见下面的吞吐。

改法是三个方案比较、三位评审打分以后定的（工作流 `mr-venus-design`）：只改 harness，不改模型。

- **相机时间线（只有两份 `-venus` 描述）**：相机目录从十几秒的渲染录制来回折返，延长到 900 秒（`camera_fold`，`psl/mr.py` 的 `_derive_folded`）。曝光周期正好是显示间隔的 4 倍，折返轴放在曝光之后半个周期，折返以后曝光和头部样本仍在来源的网格上。第一遍和不折返的派生逐字节相同。去掉第 120–211 次曝光（`camera_drop_range`），第 490 帧断流，第 850 帧恢复（`gpu_timeline`）。harness 按相机目录再推一遍断流和恢复的帧号，和描述对不上就报错。
- **MR 的 GPU 现场采集**（`_run_mr_main_gpu`，`--gpu none` 仍走原来的 `_run_mr_main`，函数体没改）：每段按模型帧号定（`mr_segment`），段外不落盘；断流前只留最近 40 帧；看到相机异常以后顶替 AP 清异常、重新开屏，留够 4 个断流中的帧；恢复帧 850 之前重新打开落盘。chain 尽量在断流之前取，取不到就用恢复后的一段。
- **svc-reset 的保护**：hz 切换不改时钟，svc-reset 会把时钟锚回 (帧号 − 1) × 间隔。90 Hz 下太早复位，时钟会落回断流段里，再断一次流。harness 先算出最早安全的帧号（`svc_reset_safe_from`），等模型过了这一帧再发。复位之后要是又断流，就不出 svc-reset 的采集，并报错。三位评审都核实了这个问题。
- **磁盘**：落盘总量上限 10 GiB，超了就关落盘并报错；开跑前要求至少 25 GiB 可用。
- **判据**（`displaytest.py`，只对带 `source.segment` 的采集）：重放用例借用 chain 的 AP 采样，按 chain 自己的窗口判（`ap_window`）；camera-stall 多一项核对，断流和恢复的显示时间必须等于按排定的帧号算出的值。反向用例都是重放，目标检查点在放宽的几项之后，判定要求第一个失败的就是目标检查点，所以放宽只会去掉前面多余的失败，不会让反向用例假通过。

**结果：两条都是 14/14。**

| 运行 | 证据记录 | 就绪时模型帧号 | 断流 / 开屏后收帧 / 恢复 | svc-reset 等到 | 落盘峰值 | 用时 |
|---|---|---|---|---|---|---|
| Venus mr window | `20261214-105149-display` | 38 | 490 / 548 / 850 | 1147 | 7.8 GB | 17.5 分钟 |
| Venus mr lease | `20261214-110950-display` | 32 | 490 / 541 / 850 | 1125 | — | 16.3 分钟 |

- 客体核对的设备都是 `Virtio-GPU Venus (Apple M4)`，开头和结束各核对一次。
- 反向用例都在该失败的检查点检出：alpha-inverted → mr-transparent，camera-stale → mr-camera，no-recover → mr-recovery。
- 默认路径：offline 重判 56 份已存的 MR 采集（12-14 的 4 次运行），检查点和实际值和改之前完全相同；六条默认 displaytest 在最终代码上复跑，结果见 8.5c。
- 单元测试 1048 个，OK（跳过 10 个）。新加的有折返派生（第一遍逐字节相同、网格、帧号唯一、折返处位姿不跳）、`IndexedCamera` 和 `Camera` 在 1 万个随机时刻上一致、断流排程（默认 22/26，GPU 490/850）、svc-reset 安全帧（早一帧就再断流）、一个按帧率出帧的假会话跑完整个 GPU 流程，以及各种失败情形（就绪太晚、开屏太晚、复位后再断流、磁盘上限、结束时 GPU 核对失败）。
- 限制：断流排在固定的帧号上，是按 TCG 下 Venus 的速度定的。宿主快得多时会报“就绪时模型已经到了帧号”，调大 `stall_frame` 即可，不会假通过。要彻底不依赖帧率，得让模型在指定帧上自己停相机（方案二，要改模型，这次没做）。

**交互模拟器的 MR 相机**：启动器（`launch.py`）原来也只取 6 秒相机录制。Venus 下 Monado 每秒约 60 帧，几秒就放完，之后模型计时里全是 display-off，`profile-gpu.py --link mr` 算不出吞吐。启动器现在同样折返，延长到 30 分钟（`LIVE_CAMERA_SPAN_NS`，派生约 1 秒，64800 条曝光、129600 条头部样本，在模型每流 262144 条的上限以内）。吞吐见 8.6。

### 8.5c 默认路径复跑（12-14）

改完 harness 以后，六条默认 displaytest（不加 `--gpu`，原生 QEMU sha `e8583bf0…`，TCG）在最终代码上各跑一次，12-14 06:38–07:53：

| 链路 | 路径 | 证据记录 | 结果 | 用时 |
|---|---|---|---|---|
| bypass | window | `20261214-113831-display` | 5/5 | 11.5 分钟 |
| bypass | lease | `20261214-114957-display` | 5/5 | 10.7 分钟 |
| dpu | window | `20261214-120040-display` | 9/9 | 6.2 分钟 |
| dpu | lease | `20261214-120652-display` | 9/9 | 6.3 分钟 |
| mr | window | `20261214-121310-display` | 14/14 | 20.9 分钟 |
| mr | lease | `20261214-123405-display` | 14/14 | 19.8 分钟 |

- MR 两条走的还是原来的流程（`_run_mr_main`）：相机目录没有折返（210 条记录、432 条头部样本），去掉的还是第 57–62 个相机帧（三次曝光），断流在第 22 帧、恢复在第 26 帧，和改之前一样。
- 日志在 `work/devtools/out/m58-compare/default6/`。

### 8.6 性能：Venus 对 Lavapipe，完整链路（M5.11 的分段计时）

**方法.** 用 M5.11 的 `launch.py profile`（完整模式、无窗口：Monado 自己的逐帧计数、模型的逐段计时、注入鼠标量输入到画面），由新写的 [`profile-gpu.py`](../../simulator/gpu/venus/profile-gpu.py) 包一层，`launch.py` 一行不改。两臂只差 GPU 路线：

- 都用 `-venus` 后端描述，所以内核（`gpu/venus/kernel-emu`）和 QEMU（`build-vivian-qemu.py` 编的 `43c9d2a6…`，经包装脚本）是同一份；HVF，4 vCPU / 4 GB；
- Venus：`virtio-gpu-gl-pci,venus=on,blob=on,hostmem=2G`，客体装 `psl-gpu-venus`；Lavapipe：日常的 `virtio-gpu-pci`，ICD 是 `lvp_icd.json`；
- 客体先跑 [`guest/desktop.sh`](../../simulator/gpu/venus/guest/desktop.sh)（装包、设用户管理器和 Monado 的 `VK_DRIVER_FILES`、就绪后记 Monado 和 psl-spaced 的映射、跑 `psl-venus-device`），再原样跑 `launch.py` 的客体脚本；
- 每次运行后按映射和设备名判回退（`gpu-check.json`）：Venus 臂要求 monado-service 和 psl-spaced 只映射 `/usr/lib/psl-venus/libvulkan_virtio.so`，设备 `Virtio-GPU Venus (Apple …`；Lavapipe 臂反过来。对不上退出码 3，不算数。12 次全部通过；
- `gpu-sampler.py` 每秒采一次 QEMU 进程树（含 render server）的 GPU 时间、CPU、RSS，取 `launch.py` 的稳态窗口（≥60 秒、≥120 对眼帧）；
- 3 轮交替（bypass Venus → bypass Lavapipe → dpu Venus → dpu Lavapipe），12-13 06:47–07:22。每次开始时记 `sysctl vm.loadavg` 和 CPU 前 8 的进程（`campaign.log`），窗口内 `launch.py` 每 10 秒再记一次（`report.json` 的 `host_load`）。QEMU 以外的背景负载 119–229%（主要是 node、Chrome、iCloud 的 Storage / ApplicationsStorageExtension），1 分钟负载 4.5–9.2。

**结果**（每格是 3 轮的中位数，括号里是最小–最大；目录 `work/simulator/out/interactive/profile/20261213-0*-m510-r*`）：

| 链路 | GPU | Monado 合成 帧/秒 | 左右眼 对/秒 | 输入到画面 P50 ms | Monado 每帧 GPU ms | QEMU 进程树 CPU | 宿主 GPU 时间 | RSS 峰值 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| bypass | **Venus** | 38.5（36.4–45.1） | **38.5（36.4–45.1）** | 56（56–58） | 2.0（只有 1 轮有样本） | 95%（90–105） | 141 ms/秒（133–169） | 2.31 GB |
| bypass | Lavapipe | 8.31（8.28–8.35） | 8.31（8.28–8.35） | 208（154–230） | 103 | 359%（356–361） | 0 | 2.72 GB |
| dpu | **Venus** | 33.6（31.9–34.1） | **33.6（31.9–34.1）** | 67（66–78） | 3.3–3.6（2 轮有样本） | 99%（96–104） | 145 ms/秒（143–151） | 2.09 GB |
| dpu | Lavapipe | 7.07（6.89–7.12） | 7.07（6.90–7.12） | 201（189–221） | 116–121 | 349%（346–349） | 0 | 2.82 GB |

- 眼对吞吐：bypass 是 Lavapipe 的 4.6 倍，dpu 是 4.8 倍。每个合成的帧模型都收下了，两只眼都有输出（合成了没收下 0、收下没两只眼 0）。Lavapipe 的数和 M5.11 的基线（[m511-results.md](m511-results.md) 表 1 的中位数：bypass 8.26、dpu 6.91）一致。
- **Venus 下时间不花在 GPU 执行上。** 6 次 Venus 运行里，Monado 每帧 GPU 执行只有 2–3.6 ms，但 “Monado 合成”（取应用帧 → GPU 完成）中位数 6.7–25 ms，帧间隔中位数 20–33 ms；模型处理一帧 10.3 ms（bypass）/ 17 ms（dpu），不是瓶颈。合成里多出来的时间是 Venus 的往返和同步（客体提交 → virtio-gpu → render server → Metal → 栅栏回来）。另一大段是 AP 输出（Monado 的 GPU 结束 → 模型收到这一帧，中位数 23–37 ms；跨时钟，M5.11 说明过不完全可靠。12-14 查明这个数不成立，Venus 的 GPU 时间戳不在客体时钟里，见下面的“AP 输出的分解”）：sway 合成，再经 virtio-gpu 的 2D 路径整帧 CPU 拷贝（3552×3840×4 ≈ 55 MB 一帧）。要再快，得让扫描输出不走 CPU 拷贝（blob 扫描输出或 dma-buf，macOS 宿主上现在都没有），并减少每帧的同步往返。
- Venus 臂第 1 轮 bypass 偏高（45.1），那次背景负载并不低（195%），第 2、3 轮 36.4、38.5；3 轮的离散比 Lavapipe 大，是 GPU 路线对宿主上别的进程（WindowServer、Chrome 也用 GPU）更敏感，还是背景负载本身的波动，这组数分不开。
- `segtiming.py` 报告里 “其中 GPU 执行（Lavapipe）” 这一行的标题是写死的，Venus 臂里那个数是 Venus 的；Venus 下 Monado 的 GPU 计时样本很少（每次 1 个左右），只作参考。报告里的 `qemu_sha256` 是包装脚本的（`45fa974c…`），真正的二进制见 `gpu-check.json` 的 `host_files`。

**Metal 执行证据**（`--trace`，不算性能运行；`20261213-072236-bypass-m510-trace`）：注入的 `libpslmtltrace.dylib` 挂上了 `-[AGXG16GFamilyCommandBuffer commit] device=Apple M4`。稳态窗口 60.3 秒内，两个 render server 工作进程共完成 256 个 Metal 命令缓冲/秒，全部 status=completed：一个 189 个/秒，GPU 忙 121.5 ms/秒（Monado 合成那一路，每个合成帧约 5 个、3.2 ms）；一个 66.7 个/秒、GPU 时间约 0（和这次的应用提交率 66.7 帧/秒相同，是 psl-spaced 那一路）。按进程树计的 GPU 时间 138 ms/秒，和命令缓冲的累计同一量级；Lavapipe 臂的 GPU 时间是 0。这次运行合成 37.9 帧/秒，和不注入时一样，注入本身不拖慢。

**MR（12-14 补测）**：同样 3 轮交替（MR Venus → MR Lavapipe），12-14 06:26–06:38，启动器已经改成 30 分钟的折返相机（8.5b）。改之前的那 3 轮（04:24–04:55）Venus 臂全部无效：相机录制几秒就放完，之后模型计时里全是 display-off，吞吐是 None。目录 `work/simulator/out/interactive/profile/20261214-06*-mr-m510-mr2-r*`。

| 链路 | GPU | Monado 合成 帧/秒 | 左右眼 对/秒 | 输入到画面 P50 ms | 模型合计 ms/帧 | QEMU 进程树 CPU | 宿主 GPU 时间 |
|---|---|---:|---:|---:|---:|---:|---:|
| mr | **Venus** | 10.37（10.34–10.46） | **10.37（10.34–10.45）** | 194（186–196） | 77.4 | 105%（105–106） | 66 ms/秒（66–67） |
| mr | Lavapipe | 3.73（3.70–3.75） | 3.73（3.70–3.75） | 520（519–522） | 79.4 | 300%（293–304） | 0 |

- 眼对吞吐是 Lavapipe 的 2.8 倍，比 bypass 和 dpu 的 4.6–4.8 倍小。每个合成的帧模型都收下了。
- **MR 在 Venus 下的瓶颈不在客体 GPU。** Monado 合成中位数只有 11 ms（Lavapipe 179 ms），但 AP 输出要 91 ms（这个数不成立，见下面的“AP 输出的分解”）：MR 的链路帧是 7104×3840 的双倍宽，virtio-gpu 2D 扫描输出每帧整帧 CPU 拷贝约 109 MB，是 bypass 的两倍。模型一侧每帧 77 ms（相机重投影 36、Alpha 混合 21、取帧拷贝 13），单这一项就把上限压在约 13 帧/秒。两项加起来，帧间隔中位数 95 ms。
- 所以 MR 要再快，一是扫描输出不走 CPU 拷贝（同上，macOS 宿主上现在没有），二是模型的相机重投影和 Alpha 混合（M5.11 的事，可以考虑多线程或交给宿主 GPU）。
- 这次 MR 测的是有新相机帧的情况。M5.11 的 MR 数字是在相机录制放完、按断流重投影最后一帧时量的（[m511-results.md](m511-results.md) 第 3 节）；断流时模型照样按当前位姿重投影，每帧的工作量一样，这次两臂都是约 36 ms，所以模型侧的数大致可以比。
- **12-14 后续（M5.11 第二轮）：** 相机重投影和 Alpha 混合改成查表加按行多线程，输出逐字节不变。同样交替 3 轮新旧模型：Venus 上 MR 10.1 → 17.6 对/秒（17.1–18.4），P50 约 194 → 113 ms，模型 78.5 → 36.5 ms/帧，QEMU CPU 约 105% → 170%；Lavapipe 3.6 → 4.4 对/秒。数字和方法见 [m511-results.md](m511-results.md) 第 9 节。
- **12-14 后续（M5.11 第三轮）：** 取帧拷贝、Bypass 裁切、DFS 展开等也按行多线程，三条链路都受益，输出逐字节不变。Venus 上交替 3 轮：bypass 43 → 59 对/秒、dpu 36 → 58、mr 17.6 → 25.0，模型每帧 10.6 → 3.2、17.3 → 5.1、36.4 → 21.2 ms；Lavapipe 上 mr 4.4 → 4.7。上面 bypass、dpu 那段说的“模型处理一帧 10.3 / 17 ms”是这之前的数。现在 MR 剩下的大头是 AP 输出（中位数约 50 ms，7104×3840 整帧经 virtio-gpu 2D 拷贝，跨时钟只作参考；12-14 查明这个数不成立，真正从 Monado 开始画到模型收到约 17 ms，见下面的“AP 输出的分解”）。见 [m511-results.md](m511-results.md) 第 10 节。
- **12-14 后续（M5.11 第四轮）：** 目录相机按内容复用平面，头不动时相机段 7.4 → 0.2 ms。Venus 上 MR 24.2 → 29.7 对/秒（交替 3 轮），模型 20.5 → 13.7 ms/帧。见 [m511-results.md](m511-results.md) 第 11 节。
- **12-15 后续（M5.11 第五轮）：** 模型计算时放开全局锁（`frame-unlock`，默认关），开和关交替 3 轮吞吐没有可测出的差别；macOS 27.3 升级后 Venus 上 bypass 约 71、dpu 约 60、mr 约 28 对/秒。见 [m511-results.md](m511-results.md) 第 12 节。

**DRM 租约（dumb 扫描输出）的读回代价没有单测**：`launch.py` 的完整模式只有窗口路径。租约下 Monado 每帧多一次 GPU → dumb buffer 的读回，`desktop-lease` 和 displaytest 的租约运行都只验证了画面，没有计时。

**哪一步在 GPU 上、哪一步在 CPU 上（`--gpu venus`，12-14 核对代码后记）：**

| 环节 | 在哪里执行 | 说明 |
|---|---|---|
| 应用画面（psl-desktop 的窗口内容） | CPU | sway 用 pixman 合成窗口；psl-spaced 每帧两次 CPU 拷贝（共享内存 → 像素 → 暂存缓冲），再由 GPU 拷进图像 |
| Monado 图层合成、畸变网格、DFS 编码、元数据行 | **Apple GPU** | 经 Venus → virglrenderer → MoltenVK → Metal；Metal 命令缓冲记录确认在 Apple M4 上完成 |
| 窗口路径交出眼帧 | GPU 拷贝 + CPU 拷贝 | Venus WSI 走软件路径（宿主没有 dma-buf）：GPU 拷到缓冲，再 CPU 拷进 wl_shm；sway 的 pixman 合成到 HMD 输出的 dumb buffer |
| 租约路径交出眼帧 | GPU 拷贝 + CPU 拷贝 | `LEASE_SCANOUT=dumb`：GPU 把图像拷到主机可见缓冲，等栅栏，再 CPU 拷进 dumb buffer |
| 扫描输出到 Vivian 模型 | CPU | virtio-gpu 2D 的 TRANSFER_TO_HOST / RESOURCE_FLUSH，整帧拷贝约 55 MB（MR 约 109 MB）；取帧点再把显示面转成 RGB |
| Vivian 模型（DFS 展开、MR 相机和混合、面板输出） | 宿主 CPU 线程池 | 这是在模拟设备硬件，按设计就在 CPU 上 |

上屏这几步要上 GPU，需要 macOS 宿主上的 dma-buf 或 blob 扫描输出（MoltenVK、virglrenderer、QEMU 都没有），不是 M5.10 能做的事。窗口路径各步的耗时见下面的“AP 输出的分解”；租约路径的 dumb 读回还没有单独计时。

**AP 输出的分解（12-14，M5.11 第四轮之后）**

**方法.** 工具都在 [`simulator/gpu/venus/apout/`](../../simulator/gpu/venus/apout/)，都不改正式的构建和运行：

- 宿主：[`build.sh`](../../simulator/gpu/venus/apout/build.sh) 把 `build-vivian-qemu.py` 打好补丁的源码树克隆到临时目录，跑 [`instrument.py`](../../simulator/gpu/venus/apout/instrument.py)，用同一条 configure 编一份带计时的 Venus 版 QEMU。设了 `PSL_APOUT_TRACE` 时它记每条 virtio-gpu 控制命令的通知、开始、结束、应答时刻，单独记 TRANSFER_TO_HOST_2D 的拷贝和 RESOURCE_FLUSH 里的显示更新（取帧点和整个模型都在这里面），另记 vCPU 退出后等 BQL 超过 0.3 ms 的次数、主循环一次持有 BQL 超过 0.3 ms 的时段、超过 0.2 ms 的下半部（BH）。时钟和模型的逐帧记录相同（`QEMU_CLOCK_REALTIME`）。插桩全部成功后才在临时源码树里留标记，上次中途失败的树挪开重新克隆，不会拿半插桩的树去编；`build-vivian-qemu.py` 的源码目录里有不止一棵 `qemu-*` 时拒绝。
- 客体：[`measure.sh`](../../simulator/gpu/venus/apout/measure.sh) 包一层 `profile-gpu.py`（`PSL_VENUS_QEMU` 指向上面那份 QEMU，稳态窗口 30 秒），就绪 40 秒后把 [`aptrace.sh`](../../simulator/gpu/venus/apout/aptrace.sh) 放进交互模式的调试钩子目录（共享目录的 `cmd/`），由客体以 root 跑 8 秒。交互模式的共享目录只有一个，已经有 QEMU、`profile-gpu.py`、displaytest 或交互会话在跑时 `measure.sh` 拒绝开始。它只用内核自带的 ftrace，不装包：virtio_gpu 命令的入队和应答、sway 的原子提交、Monado 和 sway 的 DRM ioctl 和 unix 套接字发送、所有 CPU 的调度切换。时钟用 `mono`，和 Monado 的帧号日志是同一个钟。
- 对钟：客体把 TRANSFER、SET_SCANOUT、FLUSH 入队后只通知一次，宿主记下通知的时刻。宿主通知时刻减客体入队时刻，等于时钟差加通知延迟；取每秒的下包络拟合一条直线，拟合后通知延迟的中位数是 0.03–0.17 ms。客体的 CLOCK_MONOTONIC 相对宿主会漂移：MR 的两次运行是 −576、−915 ppm（8 秒里差出 4–7 ms），bypass 3 ppm，dpu 306 ppm。原因没查（可能是客体的时间同步在调频）。只用一个常数对钟，会差出几毫秒。
- 帧的起点用 Monado 的帧号日志（开始画这一帧时打的），不用 Monado 指标里的 GPU 结束时间戳，原因见下面第 1 条。每帧按帧号对上：帧号日志 → Venus WSI 线程（`vn_wsi`）提交后睡下、唤醒 sway → sway 的原子提交 → 宿主开始传送 → 模型收到。
- 分析：[`analyse.py`](../../simulator/gpu/venus/apout/analyse.py)。MR、bypass、dpu 各测一次（12-14 19:42、19:51、20:37，1 分钟负载 5–7）。MR 在 19:53 又测了一次，那次负载波动，各段都偏大（模型中位数 23.6 ms），下表不用。追踪本身有开销（调度切换全部记录），吞吐和不追踪时差不多：MR 29.8 对/秒，bypass 68.7，dpu 64.1。

各段的中位数（ms）：

| 段 | MR 7104×3840 | bypass 3552×3840 | dpu 4160×2176 |
|---|---:|---:|---:|
| 帧号日志 → 模型收到（客体开始画 → 取帧点拿到这一帧） | 16.6 | 9.8 | 8.7 |
| 其中 帧号日志 → WSI 提交（Monado 在宿主 GPU 上合成、WSI 的 GPU 拷贝、等栅栏、拷进 wl_shm） | 10.0 | 6.2 | 6.2 |
| 　　其中 WSI 线程拷进 wl_shm（提交前最后一段在 CPU 上） | 3.0 | 1.7 | 1.0 |
| 其中 WSI 提交 → sway 原子提交（pixman 把全屏窗口合成到 HMD 输出的 dumb buffer） | 3.4 | 1.9 | 1.1 |
| 其中 sway 原子提交 → 宿主开始传送（内核工作线程入队、通知） | 0.14 | 0.09 | 0.18 |
| 其中 宿主开始传送 → 模型收到（TRANSFER_TO_HOST_2D、SET_SCANOUT） | 2.9 | 1.6 | 1.1 |
| TRANSFER_TO_HOST_2D 的拷贝（宿主，每秒字节数） | 3.0（36 GB/s） | 1.55（35 GB/s） | 1.1（33 GB/s） |
| RESOURCE_FLUSH 的显示更新（取帧点 + 整个模型） | 14.0 | 3.3 | 4.9 |
| 　　其中 取帧拷贝（显示面 → RGB） | 2.25 | 1.2 | 0.75 |
| 每帧主循环持有 BQL（传送开始 → FLUSH 结束） | 18.7 | 4.9 | 6.1 |
| 客体所有 CPU 上都没有任何事件的空档（只数长于 5 ms 的） | 每帧一段（226/226），22.6 | 约 2/3 的帧（352/547），5.4 | 每帧一段（521/521），6.2 |

表里的样本不是同一批：TRANSFER 拷贝、RESOURCE_FLUSH、取帧拷贝、BQL 这几行是宿主 60 秒窗口里的全部帧（MR 约 1700 帧），“帧号日志 → 模型收到”和它下面的几行只有客体追踪的 8 秒里对上帧号的帧（MR 约 220 帧），所以子段的中位数可以比所在的段大（MR 的拷贝 3.0 ms，“宿主开始传送 → 模型收到”2.9 ms）。空档那一行的阈值是 5 ms：bypass 每帧持锁 4.9 ms，只有约 2/3 的帧超过阈值，它的中位数也只算了超过的那些，偏大。

1. **报告里的“AP 输出”这个数不成立。** Venus 下 Monado 指标里的 GPU 起止时间戳（VK_EXT_calibrated_timestamps 经 Venus 拿到）不在客体的时钟里：GPU 结束比这一帧的帧号日志还早 11–38 ms（四次运行各自的中位数），算出的 GPU 时长也是负的。`segtiming.py` 的 AP 输出是“模型收到 − GPU 结束”，所以多出这么多：前面写的 MR 91 ms、约 50 ms（M5.11 以后 48–56 ms），bypass、dpu 的 23–37 ms 和 13–25 ms，都是这么来的。按帧号日志算，MR 从开始画到模型收到一共 16.6 ms，bypass 9.8，dpu 8.7。真正的 AP 输出（GPU 画完 → 模型收到）比这还短，至少是 WSI 提交 → 模型收到：MR 6.5，bypass 3.6，dpu 2.4 ms。M5.11 说过跨时钟的段不可靠（[m511-results.md](m511-results.md) 第 3 节）；这里查到两个原因：Venus 的 GPU 时间戳不在客体时钟里，客体的钟相对宿主还会漂移几百 ppm。Lavapipe 的 GPU 时间戳取自客体 CPU 的时钟，应该不受第一条影响。

   **`segtiming.py` 已改（12-14 之后）**：只有 GPU 时间戳在客体时钟里（GPU 结束在帧号日志之后、Monado 完成之前，GPU 时长不为正的帧不超过 5%）而且不是 Venus 路线时，AP 输出才从 GPU 结束算；否则起点改用帧号日志，时钟差的下限也从帧号日志算，报告里写明用了哪个起点（`report.json` 的 `segments.ap_output.anchor`、`ap_anchor`，对照表的“AP 起点”一列）。另加一段“帧号日志 → 模型收到”，各路线都报，Venus 和 Lavapipe 之间比这一段；Venus 下“GPU 执行”那一行混了两个时钟，标为不可靠。路线从 `gpu-check.json` 或启动器记下的内核参数（`psl.gpumonado`）得知。构建副本里已存的 109 次 profile 运行用 `segtiming.py compare --rebuild` 离线重算过：Lavapipe 和日常设备的 53 次各段逐项不变（GPU 时间戳全部通过核对，起点仍是 GPU 结束），Venus 的 56 次全部改用帧号日志。其中 `m510`、`m511c`、`m511d` 这 34 次有 AP 输出的 Venus 运行，GPU 时长不为正的帧占 99–100%，跨时钟可靠的从 7 次变成 19 次（误差上限 1.4–14.8 ms）。按帧号日志重算的中位数（ms，只列可靠的轮次；`segtiming` 用常数时钟差的上界，每个值最多长出各自的误差上限）：

   | 运行 | bypass | dpu | MR |
   |---|---|---|---|
   | M5.11 第三轮 新（`m511c`） | 11.4、4.6 | 7.9、11.8、9.0 | 19.9、18.8 |
   | M5.11 第三轮 旧（`m511c`） | 12.2、10.1 | 7.2 | 16.0、16.3 |
   | M5.11 第四轮 新 / 旧（`m511d`，只有 MR） | | | 14.4 / 17.4、13.9 |
   | M5.10 第二轮（`m510`） | 8.0 | 8.3、7.6 | 6.5（`mr2`） |
   | 上面的分解（帧号日志 → 模型收到，逐秒拟合对钟） | 9.8 | 8.7 | 16.6 |

   和分解的数在同一个量级：原来报的 23–56 ms 多出来的部分就是 GPU 时间戳的钟差。两边的方法不同：分解按 virtio-gpu 的通知逐秒拟合了漂移，`segtiming` 只有一个常数时钟差，所以这 34 次里还有 15 次因为下限在窗口内移动超过 10 ms 或上下限交叉被标为不可靠（三条链路、新旧臂都有）；帧号日志用的是 journald 收到这行日志的时刻，比 Monado 真正打日志略晚，会让值略短。`m510` 的 MR 三轮（`mr-r*-venus`）模型没收下帧，算不出。真正的 AP 输出（GPU 画完 → 模型收到）仍只能从分解看（至少 WSI 提交 → 模型收到那几段）。
2. **路径上有四次整帧拷贝，都已经到了内存带宽**：WSI 拷进 wl_shm、sway 合成、virtio-gpu 传送、取帧点转 RGB，MR 合计约 11.6 ms。宿主上的两次约 35 GB/s（读写合计约 70 GB/s）。在宿主上单测 104 MB 的 memcpy：1 个线程 2.56 ms，4 个 2.20，8 个 2.16，多线程最多快 15%。取帧点直接读 virtio-gpu 的显示面（就是资源的 pixman 图像），传送和取帧点之间没有第二份拷贝。传送也不是逐行拷：矩形是整宽的，一次 `iov_to_buf`，客体 dumb buffer 的后备内存段数：MR 2–4 段，bypass 6–366 段，dpu 5–1208 段（上千段是偶尔的），都只是逐段 memcpy。
3. **真正贵的是 BQL：传送和整个模型都在 QEMU 主循环里、持有 BQL 时做，这段时间客体整体停住。** HVF 下 vCPU 每次退出（定时器、IPI、WFI 后的唤醒、MMIO）都要先拿 BQL（`target/arm/hvf/hvf.c` 里 `hv_vcpu_run()` 之后的 `bql_lock()`），主循环处理 TRANSFER + FLUSH 的时候，vCPU 一个个卡在这里：bypass 每秒约 127 次、每次约 5 ms，dpu 每秒约 129 次、每次约 6 ms；MR 和 dpu 的客体追踪里每帧都有一段所有 CPU 都没有任何事件的空档（bypass 的停顿只比 5 ms 的阈值短一点，约 2/3 的帧测到）。sway 的翻页事件在原子提交后立刻送出（virtio-gpu 没有真正的垂直同步），但唤醒 sway 的 IPI 要等这段停顿结束，sway 才把帧回调交给 Monado，Monado 才开始下一帧。所以整条链是串行的：MR 一帧约 16.6（开始画 → 模型收到）+ 14（模型）+ 唤醒 ≈ 33.6 ms（实测 29.8 对/秒）；bypass 约 9.8 + 3.3 + 唤醒 ≈ 14.6 ms（实测 68.7 对/秒）；dpu 约 8.7 + 4.9 + 唤醒 ≈ 15.6 ms（实测 64.1 对/秒）。

**试过、没有采用的改动：**

- **传送放到工作线程。** 命令挂起，拷完再应答、接着处理队列，命令的处理和应答顺序不变；只在资源不在任何扫描输出上（显示、截图、光标都读不到它）、至少 4 MiB、没开 icount、虚拟机在跑时这样做，复位、迁移前停机都先等工作线程（拆除设备时的等待写在 `virtio_gpu_device_unrealize` 里，可 Venus 用的 virtio-gpu-gl 有自己的 unrealize、不经过它，这是草稿的缺陷）。字节核对：每次完成时在 BQL 下按原来的写法从客体内存再拷一遍、逐字节比较。MR 的稳态运行里 1741 次异步传送 0 次不同（复核时又跑一次，1751 次 0 次不同）；但复核的 bypass 运行里 3542 次有 3 次不同，都在状态切换时（QEMU 启动、显示打开、关机），即客体在传送还在工作线程上时写了这块资源。这项核对还有两个盲区：比的是完成时的客体内存，不是提交时的，提交后、工作线程读之前客体写进去的改动查不出来；所有记录都是整宽的矩形，按行拷的部分矩形路径没有覆盖。所以这个草稿不能算逐字节正确，要重新拿起来，得改成和提交时的副本比，并覆盖部分矩形。但吞吐反而下降：两对短测（各 30 秒窗口）MR 30.0 → 24.0、29.8 → 24.3 对/秒，bypass 68.7 → 68.8 不变。原因看 Monado 的计时就明白：传送期间客体能跑了，sway 提前把帧回调交给 Monado，Monado 提前开始下一帧，但这一帧做到一半碰上模型那 14 ms 的停顿，“Monado 合成”从 10.9 ms 变成 30.2 ms，整体反而慢。只把传送移出 BQL 不够，模型照样把客体停住。补丁没有放进 `patches/`。
- **多线程拷贝**：内存带宽到顶（第 2 条），MR 每帧最多省约 0.4 ms，没做。
- **Hypervisor.framework 的内核中断控制器**（`kernel-irqchip=on`，QEMU 11.1.4 支持）：virt 板子这时只有 64 个 SPI 的 GICv2m，Vivian 要 32 个连续的 MSI 向量（[m56-macos-qemu.md](../../stages/stageB/docs/m56-macos-qemu.md) 第 3 条），所以现在用 QEMU 自己的 GICv3 + ITS。在临时构建里把 GICv2m 加到 128 个 SPI（平台总线的中断号往后挪）以后能起来，Vivian 拿到 32 个向量，Venus 也正常；但 MR 28.0 对/秒（同一时段不改的 29.8），vCPU 照样每帧等 BQL：WFI 之后的唤醒走 QEMU 的停机等待，也要 BQL。没有采用。
- **免拷贝的 blob 扫描输出**：macOS 上 QEMU 编的是 udmabuf 的桩（`virtio-gpu-udmabuf-stubs.c`），客体内存的 blob 映射不出来；客体 sway 的 dumb buffer 是 2D 资源（命令是 RESOURCE_CREATE_2D、TRANSFER_TO_HOST_2D、SET_SCANOUT，每帧换一次扫描输出）；要让 sway 直接扫描输出 Venus 的 host3d blob，得有 linux-dmabuf，pixman 渲染器没有。走不通。
- **让 sway 少合成一次**：Monado 每帧报整个窗口有损坏，窗口是 shm 缓冲，wlroots 只对 dma-buf 做直接扫描输出。不行。

**结论**：在 AP 输出路径上（QEMU 补丁、取帧点、客体配置）这一轮没有找到既不改输出又能明显变快的改动，补丁和二进制都没动：Venus 版 QEMU 仍是 `96914527…`，改之前的那份另存在 `WORK/gpu/venus/m511e-old/`。要再快，得让模型不在 BQL 里跑（取帧点转完 RGB 就交给工作线程，主循环随即放开），或者让 HVF 的 vCPU 退出不必都拿 BQL。前者改变模型处理帧的时序（转写里事件的先后、排在帧号上的故障何时生效），后者是 QEMU 核心的改动，都要先定方案。能省出的是每帧客体停住的时间：MR 约 14 ms，bypass 约 3.3 ms，dpu 约 4.9 ms。（12-15 后续：M5.11 第五轮试了接近前者的做法，像素计算时放开全局锁（`frame-unlock`，默认关），Venus 版 QEMU 重编为 `3ef7e006…`。开和关交替 3 轮，吞吐差别在波动以内，见 [m511-results.md](m511-results.md) 第 12 节。）

### 8.7 复现（第二轮）

构建全部在 `psl build system` 的五步里（12-14 起，见下面的说明），没有手动的了。

```bash
# 宿主后端、Venus 版 QEMU、客体驱动和 psl-gpu-venus 包、两个内核变体：输入变了才重编，没变时五步共约 3–6 秒
# 第一次在这台 Mac 上用 Venus：PSL_VENUS=1（以后 WORK/gpu/venus/prefix 在，就自动维护）
PSL_VENUS=1 tools/workspace.py psl build system --only venus-host,venus-qemu,venus-guest-mesa,venus-kernel-emu,venus-kernel-hmd
# 等价的单独命令（--check 只核对，不构建）
simulator/gpu/venus/build-host.sh                       # 宿主：virglrenderer + QEMU + mtltrace；--check / --force / --update-lock
python3 simulator/gpu/venus/venus-inputs.py qemu --jobs 4  # build-vivian-qemu.py，并记下它对着哪个 libvirglrenderer 编的；qemu --check
python3 simulator/gpu/venus/mesa-build.py               # 客体驱动和包（Builder VM 作业 mesa-job.sh）；--check / --force / --update-lock
python3 simulator/gpu/venus/kernel-build.py emu        # 或 emu-hmd；内部是 kernel-emu-job.sh 的 Builder VM 作业 + kernel-export.py
python3 simulator/gpu/venus/kernel-build.py emu --check
# 跨进程共享探针（补丁版驱动；--stock-mesa 换回原包驱动做反向对照）
simulator/gpu/venus/run-guest.sh --share --kernel venus [--stock-mesa]
# desktop/ 自带的场景和判定器，跑在 Venus 或 Lavapipe 上
simulator/gpu/venus/desktop-check.sh desktop-window venus
simulator/gpu/venus/desktop-check.sh desktop-lease venus
simulator/gpu/venus/desktop-check.sh desktop-window lvp
simulator/gpu/venus/desktop-check.sh desktop-lease lvp
# Vivian 取帧点（结果见 8.5、8.5b）
tools/workspace.py psl displaytest --gpu venus
tools/workspace.py psl displaytest --path lease --gpu venus
tools/workspace.py psl displaytest --link dpu --gpu venus
tools/workspace.py psl displaytest --link dpu --path lease --gpu venus
tools/workspace.py psl displaytest --link mr --gpu venus
tools/workspace.py psl displaytest --link mr --path lease --gpu venus
# 性能：M5.11 的分段计时（launch.py profile）换成 Venus / Lavapipe，同一 QEMU 和内核，交替跑（结果见 8.6）
# 在构建副本里跑（tools/workspace.py prepare 之后，cd ../pico-space-linux-build.nosync/work）
python3 simulator/gpu/venus/profile-gpu.py --gpu venus --link bypass --tag m510-r1-venus
python3 simulator/gpu/venus/profile-gpu.py --gpu lvp --link bypass --tag m510-r1-lvp
python3 simulator/interactive/segtiming.py compare simulator/out/interactive/profile/*-m510-r*
# Metal 执行证据（注入 mtltrace，不算性能运行）
python3 simulator/gpu/venus/profile-gpu.py --gpu venus --link bypass --trace --tag m510-trace
# AP 输出的分解（结果见 8.6，同样在构建副本里跑）：临时目录里编带计时的 QEMU，测一次，出表
simulator/gpu/venus/apout/build.sh <临时目录>
simulator/gpu/venus/apout/measure.sh mr <临时目录>/build/qemu-system-aarch64 apout-mr
python3 simulator/gpu/venus/apout/analyse.py gpu/venus/apout/apout-mr simulator/out/interactive/profile/<时间>-mr-apout-mr
# 用完清理 Builder VM 缓存盘上的构建树
tools/workspace.py psl builder job --start simulator/gpu/venus/mesa-job.sh --clean
tools/workspace.py psl builder job --start simulator/gpu/venus/kernel-emu-job.sh --clean   # 内核作业成功时自己会删，失败后才要
```

**`psl build system` 里的五步**（12-14）：

- 五步排在步骤表最后：`venus-host`、`venus-qemu`、`venus-guest-mesa`、`venus-kernel-emu`、`venus-kernel-hmd`。它们要的阶段 B QEMU 源码、构建记录和导出目录前面都已经有了；排在最后，Venus 这几步失败时（没加 `--keep-going`）也不会挡住默认路径的步骤。宿主后端在 Venus 版 QEMU 之前（QEMU 链接它的 libvirglrenderer）。
- 步骤表里的 `check`：这条命令退出 0 就记为通过（已是最新），不跑构建，也不为它开虚拟机。
- **选用**：只在选用了 Venus 的 Mac 上跑。设了 `PSL_VENUS=1`，或者 `WORK/gpu/venus/prefix` 已经存在（以前建过宿主后端），`venus-host` 和 `venus-guest-mesa` 就跑；`venus-qemu` 和两个内核另外要宿主后端已经建好（`prefix/lib/pkgconfig/virglrenderer.pc`）。`PSL_VENUS=0` 五步一律跳过。别的机器（没有 prefix、没设变量，或不是 macOS）记为跳过，原因写在报告里：不构建、不联网取 Venus 的输入，默认路径（Lavapipe）的构建不变慢。
- **固定输入 `simulator/gpu/venus/host.lock`**（入库）：Homebrew 的 keg（meson、ninja、pkgconf、glib、pixman、libslirp、dtc、libepoxy、molten-vk、vulkan-loader、vulkan-headers、vulkan-tools、python-setuptools、python@3.14，加上产物链接到的 gettext、pcre2 和 meson 的解释器 python@3.15），每个记版本和 keg 摘要（keg 里每个文件的路径和 sha256，不含 INSTALL_RECEIPT.json、sbom.spdx.json 这类带安装时间的文件和运行时写的 `__pycache__`）；clang 版本和 macOS SDK 版本；virglrenderer 和 venus-protocol 的提交；Mesa 压缩包的 sha256 和下载地址；四个 Python wheel（mako、markupsafe、pyyaml、packaging）的 sha256 和地址。`build-host.sh`、`mesa-build.py` 构建前逐项核对，Builder VM 里的 `mesa-job.sh` 再核对一遍 Mesa 压缩包、venus-protocol 的提交和 pylib（pylib 里的 `.psl-pylib` 记着由哪些 wheel 做成和文件树摘要，作业里重算比对），不符就拒绝并说明是哪一项（例如“Homebrew 的 molten-vk 是 1.4.3，host.lock 是 1.4.2”）。`build-host.sh --check` 这时退出 4（不是普通的“要构建”的 1）：只因为 `WORK/gpu/venus/prefix` 在而选上 Venus 的机器上（没设 `PSL_VENUS=1`），`venus-host` 这一步记为跳过、原因里列出不符的项，默认的 `psl build system` 不会因为一次 `brew upgrade` 或命令行工具更新变红；设了 `PSL_VENUS=1` 才照常构建、拒绝、报失败。联网只在原来就联网的地方：virglrenderer、venus-protocol 按提交浅取，Mesa 压缩包和 wheel 按 sha256 下载，都缓存在 `WORK/gpu/venus/src/`（`dl/`、`dl/wheels/`）。virglrenderer 代码生成用的 venv 改由 python3.14 和这几个 wheel 建（pip 不联网、不解析依赖），客体作业用的 `pylib` 由同样的 wheel 去掉编译扩展做成，不再从 venv 手拷。Homebrew 升级了锁里的包时构建会拒绝：`brew pin` 住，或确认新版可用后 `build-host.sh --update-lock`（`mesa-build.py --update-lock` 管客体部分）。`--update-lock` 保留手写的提交和文件名，按本机重写其余各项，并打印增删的行。tool 和 brew 行记的是跑它的那台机器（keg 摘要还和 Homebrew 的瓶子有关），别的机器上一般对不上，所以这是本机的操作，只在要大家一起换版本时才提交。换 wheel 或压缩包的版本时文件名和 URL 要一起改（URL 的最后一段必须是新文件名，wheel 的 URL 也可以写 `-` 按 PyPI 查），否则 `--update-lock` 拒绝，不会把旧 URL 下下来的文件记到新名字下；wheel 一律按 PyPI 的 sha256 核对，换了版本的压缩包重新下载，不信旧的缓存。
- `venus-host` 跑 [`build-host.sh`](../../simulator/gpu/venus/build-host.sh)。`WORK/gpu/venus/HOST-BUILD-INPUTS.txt` 记下这次构建的输入（host.lock 的宿主条目原文；`build-host.sh`、virglrenderer 补丁、QEMU 补丁、`mtltrace.m` 的 sha256；阶段 B 固定的 QEMU 版本和压缩包 sha256）和产物的 sha256（libvirglrenderer、virgl_render_server、virgl_test_server、virglrenderer.pc 和头文件、宿主 QEMU、libpslmtltrace）。输入和产物一项不差、本机也和 host.lock 相符时，`build-host.sh` 什么也不做：不重写 BUILD-INFO.txt，不重编 mtltrace。记录在构建开始前删掉，全部成功后才写；构建期间输入变了、或产物链接了锁里没有的 Homebrew 包，也不写。要重编时各部分仍是增量的：virglrenderer 的提交、补丁、venv、锁里的 Homebrew 条目变了才重新配置，否则 ninja 增量；宿主 QEMU 在 python（路径和版本）、锁里的 Homebrew / 工具条目或 configure 参数变了时重新配置（`build/.qemu-config`），因为 Cellar 路径和检测到的版本都在配置结果里，只跑 ninja 不会更新。
- **源码树也按内容核对**（12-14 复核后补的）：记录里还有 virglrenderer 源码树（包括 meson 取进来的子项目和 .gitignore 掉的文件，不含 `.git`）、宿主 QEMU 源码树（7.8 万个文件，按文件的大小、修改时间、ctime、inode 缓存 sha256，第一次约 7 秒，之后约 1 秒）、venv 的文件摘要，以及 `PSL_QEMU_PYTHON` 的路径和版本。改了其中任何一处，`--check` 都报要构建。构建时 virglrenderer 必须恰好是锁里的提交 + 补丁（按 git 看到的已跟踪和未跟踪文件比），不是就 `git reset --hard`、重新打补丁；QEMU 源码树必须和解包、打完补丁时记下的摘要（`src/.psl-src-qemu-<版本>`）相同，不是就重新解包。所以记录里说的源码就是编进去的源码。venv 的 `.psl-venv` 也记了文件摘要，被改过的 venv 挪到 `venv.old-<时间>` 后重建；pylib 同理，并且不许有符号链接（树摘要只算普通文件），客体作业里也查一遍。脚本只删能证明自己做的、没被改过的目录，别的都挪开保留。
- `venus-qemu` 跑 [`venus-inputs.py`](../../simulator/gpu/venus/venus-inputs.py) `qemu`：先 `build-vivian-qemu.py --check`（阶段 B 的 overlay、补丁、二进制），再比 `WORK/gpu/venus/VIVIAN-QEMU-VIRGL.txt`：这个 QEMU 是对着哪个 libvirglrenderer（sha256）、哪组头文件和 pc 文件编的，以及当时二进制的 sha256。宿主后端重编了 virglrenderer，这一步就跑 `build-vivian-qemu.py`（ninja 增量，再做它自己的设备检查）。
- `venus-guest-mesa` 跑 [`mesa-build.py`](../../simulator/gpu/venus/mesa-build.py)：按 host.lock 准备好输入，再在 Builder VM 里跑 `mesa-job.sh`。`WORK/gpu/venus/mesa/BUILD-INPUTS.txt` 记下 host.lock 的客体条目、Mesa 压缩包、venus-protocol 的 HEAD（工作树有没有改动）、pylib 的树摘要、`mesa-job.sh`、Mesa 补丁、`pkg/PKGBUILD`、`pkg/psl_venus_icd.json`、`guest/vkshare-probe.c`、`guest/vkdevice.c`、Builder VM 的 `base.json` 和 `packages.lock`、作业命令行，以及全部产物（`libvulkan_virtio.so`、`vkshare-probe`、`psl-venus-device`、`build-info.txt`、`SHA256SUMS`、`psl-gpu-venus-*.pkg.tar.*`）的 sha256。所以 `packages.lock` 变了时客体驱动包和两个内核一样会重编；包缺了、被改了、多出一个别的包，都报要重编（以前三步照样通过，`--gpu venus` 到采集时才报找不到包）。作业成功、取回的文件和作业写的 SHA256SUMS 相符之后才写记录。`psl builder job --collect` 只覆盖同名文件，所以包的版本或 pkgrel 变了以后旧包还在；作业成功后，SHA256SUMS 里没有的 `psl-gpu-venus-*` 包挪到 `gpu/venus/mesa/old-<时间>/`（保留，不删），记录和 `profile-gpu.py` 只看到这次的包。venus-protocol 的工作树“干净”也包括 .gitignore 掉的文件（`mesa-job.sh` 整棵拷进去）。
- `venus-kernel-emu`、`venus-kernel-hmd` 跑 [`kernel-build.py`](../../simulator/gpu/venus/kernel-build.py)。Image 旁边的 `BUILD-INPUTS.txt` 记下这次构建的全部输入的 sha256：阶段 B 的 config、Kconfig.stageb、Module.symvers、kernelrelease，emu-hmd 另有阶段 B 的合成器内核补丁，两个 Venus 内核补丁、`kernel-emu-job.sh`、内核压缩包、Builder VM 的 `base.json` 和 `packages.lock`、作业命令行，还有产出的 Image。多一项、少一项、改一个字节都算变了，就在 Builder VM 里重编，再跑 `kernel-export.py` 和 `--check`。这个记录在作业开始前删掉，全部成功后才写，所以中断的构建下次一定重编。模块树不是 Image 的输入，由 `kernel-export.py` 管：只有导出文件过时（比如阶段 B 重新导出了模块树）时只重写导出文件，不开虚拟机；`kernel-export.py` 拒绝导出时（比如作业产出的 build-info.txt 丢了，或以后它的规则变严），重写导出没用，就在 Builder VM 里重编。只重写导出仍然失败时也改为重编，不会每次都卡在同一个错误上。
- 完整跑 `psl build system`（不加 `--only`）时，两个内核步骤记为通过，但不是“已是最新”：阶段 B 的 `b10k-build.sh all`、`b11-hmd-build.sh all` 每次都重写自己导出目录的 EXPORT-INFO.txt（里面有 `exported_utc`），Venus 的导出记着这个文件的 sha256，所以每次在宿主上重写一次导出文件（不到 1 秒，不开虚拟机，Image 不动）。只跑这五步（`--only`）时阶段 B 没重跑，五步都是“已是最新”。
- 实测（同一台 M4 Mac，12-14 晚上，宿主负载 3–7）：
  - 宿主后端第一次按记录构建（旧的 virglrenderer 构建目录按新的配置条件重新配置、整个重编，宿主 QEMU ninja 增量重编 2 个文件）16.7 秒。从 host.lock 重建的 libvirglrenderer（`58721a55…`）、virgl_render_server（`8939bf29…`）、宿主 QEMU（`cd68e8ce…`）、mtltrace 和 12-13 手动编的逐字节相同。原来手建的 venv 不是按锁做的，挪到 `venv.old-<时间>` 保留；原来手拷的 `pylib` 和 wheel 做出来的逐文件相同，原地认下（只写 `.psl-pylib`）。
  - 紧接着再跑 `build-host.sh`：约 1 秒，“已是最新”，BUILD-INFO.txt、libpslmtltrace.dylib、记录的修改时间都没变。
  - `venus-qemu` 第一次（还没有 VIVIAN-QEMU-VIRGL.txt）跑 `build-vivian-qemu.py`：1 秒，ninja 重编 2 个文件后二进制不变（`96914527…`）。
  - `venus-guest-mesa` 第一次（记录是新的）：Builder VM 作业 16 秒（ccache 命中），连开关机共 26 秒；`psl-gpu-venus-26.3.1-1-aarch64.pkg.tar.xz`（`c226c4fa…`）和 `libvulkan_virtio.so`（`fab14182…`）与 12-13 手动打的逐字节相同。
  - 之后只跑这五步（`--only`，`--no-docker`）：五步都是“已是最新”，共 2.2–3.6 秒（`venus-host` 0.9–2.3 秒，主要是给锁里 17 个 keg 算摘要；其余各 0.1–0.2 秒），没开虚拟机。加上源码树和 venv 的核对以后（12-14 夜里复核），`build-host.sh --check` 约 3 秒，五步在宿主负载 12 时共约 5 秒（`venus-host` 4.6 秒）。
  - 在临时副本（`PSL_WORK=<副本>`）里逐项改一个字节再改回，36 项都被对应的检查报出、指明是哪一项，改回后又是已是最新：`venus-host` 管 `build-host.sh`、virglrenderer 补丁、QEMU 补丁、`mtltrace.m`、QEMU 压缩包、新增一个补丁、锁里的 molten-vk 版本（本机不符）、virglrenderer 提交、clang 版本、Homebrew keg 里的文件（假的 Homebrew 前缀里克隆一份 molten-vk 改一个字节），以及六个产物；`venus-qemu` 管 libvirglrenderer、头文件、pc 文件、Venus 版 QEMU 二进制和阶段 B 的 overlay；`venus-guest-mesa` 管 `packages.lock`、`base.json`、`mesa-job.sh`、`PKGBUILD`、ICD 文件、Mesa 补丁、`vkdevice.c`、`vkshare-probe.c`、Mesa 压缩包、pylib 里的文件、锁里的 wheel 哈希、venus-protocol 工作树多一个文件、`libvulkan_virtio.so`、包被改、包不见了、SHA256SUMS。Homebrew 不符时 `build-host.sh`（不带参数）在动任何文件之前就拒绝；Mesa 压缩包不符时 `mesa-build.py` 不启动 Builder VM 就拒绝。
  - 五步全部通过后跑 `psl displaytest --gpu venus`（窗口 Bypass）：5/5 通过，约 4 分 30 秒（`20261215-005723-display`，证据记录里包 `c226c4fa…`、内核 `4d231570…`、QEMU `96914527…`、libvirglrenderer `58721a55…`）。
  - 两个内核步骤的实测见 12-14 下午的记录：第一次运行各约 86 秒（Builder VM 作业 85 秒，ccache 全部命中），产出的 Image 和 12-13 手动编的逐字节相同（emu `4d231570…`，emu-hmd `2239985c…`）；输入逐项改一个字节，`kernel-build.py --check` 都报要重编并指出是哪一项；只动阶段 B 的导出目录时报只需重新导出，`kernel-build.py emu` 在宿主上约 1 秒重写完。

### 8.8 还没做的

- **displaytest 在 GPU 速度下的现场采集**：已改（8.5a），Venus 3 条和默认路径 6 条都通过。剩下的限制：Venus 下截屏只采到段内几帧，其余帧没有独立观察；要恢复需要更快的 AP 侧采集（扫描输出钩子）或让链路慢下来。devtools/DESIGN.md §7.2 原来只按软件渲染写（约 8 秒一帧、AP 截屏每帧都拍到）；12-15 在那里补了一段“GPU 路线”，简述这次的采集改法并指回 8.5a–8.5c。
- **租约（dumb 扫描输出）的每帧读回耗时**没有计时（8.6 末尾）。
- **模型在 BQL 里跑，客体每帧停住**（8.6 “AP 输出的分解”）：MR 每帧约 14 ms，bypass 约 3.3 ms，dpu 约 4.9 ms。要省掉，得让模型离开主循环的 BQL，或者让 HVF 的 vCPU 退出不必都拿 BQL，都要先定方案。12-15 M5.11 第五轮试了让像素计算放开全局锁（`frame-unlock`，默认关），开和关交替 3 轮吞吐没有可测出的差别，见 [m511-results.md](m511-results.md) 第 12 节。HVF 的 vCPU 退出不拿全局锁这条没有做。`profile` 报告里的“AP 输出”在 Venus 下原来不成立（GPU 时间戳不在客体时钟里）；`segtiming.py` 已改为在 Venus 上从帧号日志算并写明起点（8.6 第 1 条），但它只用一个常数时钟差，客体时钟的漂移仍会让部分运行标为不可靠，要和分解一样逐段拟合还没做。
- **MR**：12-14 做了（8.5b）。`psl displaytest --link mr --gpu venus` 的窗口和租约都是 14/14，包括多图层（multi-layer 一段，窗口 20 帧、租约 16 帧，左右眼全透明、半透明、全不透明三类区域最大偏差都是 0）。MR 吞吐见 8.6。还没做的：desktop-mr / desktop-replay 要 `desk-drag` 录制（desktop/ 的事）；GPU 路线的断流排在固定帧号上，按 TCG 下 Venus 的速度定（8.5b 末尾）。12-15 M3 收尾时在第五轮的二进制 `3ef7e006` 上又跑了一遍，窗口、租约都通过（`20261215-065428`、`20261215-071313`，见 [B18 计划](../../stages/stageB/docs/b18-mr-plan.md) 现状一节）。`--link mr-dpu` 没有 Venus 后端。
- **宿主 QEMU（`build-host.sh`）**：加了 qemu-0006 以后于 12-13 07:26 重编（补丁哈希 `b0532c60…`，`qemu-system-aarch64` `cd68e8ce…`，virglrenderer 两个产物不变），供 `run-guest.sh` / `desktop-check.sh` 用；8.2、8.3 的复跑用的是重编前（5 个补丁）的二进制。12-14 夜里加了源码树核对和 QEMU 的配置条件后，宿主 QEMU 源码重新解包、重新配置、整个重编一次（1 分 45 秒），二进制变成 `15369182…`（virglrenderer 的两个产物、mtltrace 不变）；和 `cd68e8ce…` 为什么不同没查（旧的是 12-13 在旧配置上增量编的），这个二进制不进 Vivian 和 displaytest。qemu-0006 只影响有显示监听者的情形，这两个脚本都是 `-display none`，结果不受影响。
- **构建**：五步都在 `psl build system` 里（8.7 末尾），宿主后端和客体驱动包的外部输入固定在 host.lock。剩下的限制：`psl displaytest --gpu venus` 启动前自己跑的是 `build-vivian-qemu.py --check`，不看 VIVIAN-QEMU-VIRGL.txt，所以只单独重编了宿主后端、没跑 `venus-qemu` 时它不会发现（`build-vivian-qemu.py` 不在这次改动的范围里，以后可以把 libvirglrenderer 的 sha256 并进它的 VIVIAN-QEMU-INFO.txt）；Homebrew 只能装当前版本，锁里的版本被 Homebrew 升级掉之后换不回去，只能确认新版可用后 `--update-lock`（keg 摘要和版本都写在锁里，换机器时可以逐项对照）；产物和 pc 文件里有 WORK 的绝对路径，换了 WORK 位置要重编（记录本身只用相对路径）；Builder VM 里 Mesa 用到的 glibc、libdrm 等由 `devtools/builder/packages.lock` 固定，不在 host.lock 里。
- 日常运行和回归仍用 Lavapipe；Venus 只在显式选用（`--gpu venus`、`-venus` 后端描述、`profile-gpu.py`、`simulator/gpu/venus/` 下的脚本）时生效。
