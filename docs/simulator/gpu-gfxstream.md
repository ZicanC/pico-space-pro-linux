# M5.10 rutabaga / gfxstream 路线

2026-12-12 · Mac mini M4（10 核，16 GB），macOS 26.5.1。对应 [加速与测试策略](acceleration-and-testing.md) 第 3 节的 M5.10.2–M5.10.5，第二个候选：

```
Linux 客体 Vulkan 应用
  → Mesa gfxstream Vulkan 驱动（vulkan-gfxstream 26.3.1）
  → virtio-gpu（virtio-gpu-rutabaga-pci，capset gfxstream-vulkan）
  → rutabaga_gfx → gfxstream 宿主后端（Vulkan 解码器）
  → 宿主 Vulkan loader → MoltenVK → Metal → Apple GPU
```

Venus 路线另见 [gpu-venus.md](gpu-venus.md)（另一个会话）。两边共用 `simulator/gpu/samples/` 的样例，结论放在第 5 节同一张表里。

> **现状（2026-12-15）：** 这条路线没有继续，仍停在第 4 步。Venus 路线在第二轮打通了 Monado，M5.10 按 Venus 收尾，见 [M5.10 结果](gpu-m510-results.md)。

**一句话：** 离屏 Vulkan 经 gfxstream 确实跑在 Apple GPU 上，读回正确，每次提交的额外开销约 0.7 ms（第 1–3 步通过）；Monado 接不上，因为跨设备 / 跨进程共享图像在客体驱动（OPAQUE_FD 导出没实现）和 macOS 宿主（ColorBuffer 不能导出，DMA_BUF 导入**静默读到空白**）两层都缺，另外 MoltenVK 采样器上限和 gfxstream 关闭参数缓冲的设置冲突（第 4 步阻塞）。日常仍用 Lavapipe。

| 步骤 | 结论 |
|---|---|
| 1 宿主后端构建探针 | 通过 |
| 2 客体最小样例 | 通过 |
| 3 证明落在 Apple GPU | 通过（宿主证据用 IORegistry 的按进程 GPU 时间；没有 Xcode，录不了 Metal System Trace） |
| 4 接入 Monado | 不通过：阻塞在跨设备共享图像（第 4 节 A/B/C） |
| 5 比较 | 只有离屏数字；Monado 指标无 |

所有证据在构建副本 `work/gpu/gfxstream/`（`runs/`、`compositor/`、`logs/`），不进仓库。

## 1. 宿主后端构建探针（M5.10.2 前半）

**结论：通过。** gfxstream 宿主后端、rutabaga_gfx 的 C 接口和带 rutabaga 的 QEMU 11.1.4 都在 macOS 上编过，QEMU 列出 `virtio-gpu-rutabaga-pci`，第一次启动客体就拿到了 gfxstream 设备（第 2 节）。

构建脚本 [`simulator/gpu/gfxstream/build-host.sh`](../../simulator/gpu/gfxstream/build-host.sh)，构建根是构建副本的 `work/gpu/gfxstream/`（`dl/ src/ build/ prefix/ logs/`），和阶段 B 的 macOS 版 Vivian QEMU 互不相干。

```bash
simulator/gpu/gfxstream/build-host.sh all          # fetch gfxstream rutabaga qemu probe
simulator/gpu/gfxstream/build-host.sh clean-intermediate
```

| 组件 | 固定版本 | 校验 | 构建方式 |
|---|---|---|---|
| gfxstream 宿主后端 | github.com/google/gfxstream `f88db696baccd22ecf9eec61b0669b2f20108007`（2026-12-11） | 源码包 sha256 `864b96b3…779680b` | meson，`-Dgfxstream-build=host -Ddecoders=auto`，动态库 |
| rutabaga_gfx / rutabaga_gfx_ffi | github.com/magma-gpu/rutabaga_gfx `5b1daf876a5d5e9191f32ee4bd23215601f9d370`（ffi 0.1.90） | 源码包 sha256 `25639ed6…7393c`；crates 按仓库自带 `Cargo.lock`（`cargo --locked`） | cargo，`--features gfxstream`，手写 `rutabaga_gfx_ffi.pc` |
| QEMU | 11.1.4，阶段 B 同一个压缩包（`stages/stageB/qemu/VERSION`） | sha256 `2ec793f6…b07458` | 阶段 B macOS 的 configure 选项 + `--enable-rutabaga-gfx` |
| 宿主 Vulkan | Homebrew vulkan-loader 1.4.363.0、molten-vk 1.4.2 | — | 运行时由 gfxstream dlopen |
| 工具 | Homebrew rust 1.100.1（无 rustup，仓库的 `rust-toolchain.toml` 1.88 不生效）、meson 1.12.1、ninja 1.13.2 | — | — |

产物：`prefix/lib/libgfxstream_backend.0.dylib`（只连系统框架，Vulkan 运行时 dlopen）、`prefix/lib/librutabaga_gfx_ffi.dylib`、`prefix/bin/qemu-system-aarch64`（ad hoc 签名，带 HVF 授权）。探针输出 `logs/probe.txt`。

### 走不通和绕开的地方

| # | 现象 | 版本 / 复现 | 处理 |
|---|---|---|---|
| 1 | 只编 Vulkan 解码器（`-Ddecoders=vulkan`）失败：`host/frame_buffer.h:30: fatal error: 'gles_compat.h' file not found` | gfxstream f88db696；上游 f85b4674（2026-08-07）删了 `host/gles_compat.h`，`GFXSTREAM_ENABLE_HOST_GLES=0` 分支还在 include 它。`meson setup -Ddecoders=vulkan …` 后 `meson compile`。日志 `logs/gfxstream-vulkan-only-FAILED.log` | 改用 `-Ddecoders=auto`（连 GLES 解码器一起编，macOS 上走 CGL），能编过。是上游构建配置的问题，不是 macOS 接口缺失 |
| 2 | QEMU configure：`Could not find a version that satisfies the requirement wheel>=0.34.2` | 19:39–19:44 Venus 会话装 meson 时 `/opt/homebrew/bin/python3` 被指到 3.15，3.15 没有 wheel | 脚本固定 `--python=/opt/homebrew/bin/python3.14` |
| 3 | QEMU configure：`C shared or static library 'fdt' not found` | 只设 PKG_CONFIG_PATH 不够 | 和阶段 B 一样加 `--extra-cflags=-I/opt/homebrew/include --extra-ldflags=-L/opt/homebrew/lib` |
| 4 | `codesign`：`resource fork, Finder information, or similar detritus not allowed` | 拷出的二进制带扩展属性 | 签名前 `xattr -c` |
| 5 | 运行时 `failed to find romfile "efi-virtio.rom"` | 没有安装 QEMU 数据目录 | 运行时 `-L src/qemu-11.1.4/pc-bios` |

macOS 相关的源码事实（读源码得到，影响后面几步）：

- gfxstream 的 meson 只在 Linux 上定义 `GFXSTREAM_UNSTABLE_VULKAN_EXTERNAL_SYNC=1` 和 `GFXSTREAM_UNSTABLE_VULKAN_BLOB_COLOR_BUFFER=1`（外部同步对象导出、blob 颜色缓冲）。macOS 上这两项是关的，影响的是客体 dma-buf / sync_file 和宿主之间的互通（第 4 节的 Monado 和 KMS），不影响离屏样例。
- 宿主 Vulkan 选择：gfxstream 在 macOS 上默认 MoltenVK（还认 `ANDROID_EMU_VK_ICD=kosmickrisp`）。脚本不靠它的默认查找，显式给 `VK_DRIVER_FILES=/opt/homebrew/etc/vulkan/icd.d/MoltenVK_icd.json`、`ANDROID_EMU_VK_LOADER_PATH=/opt/homebrew/lib/libvulkan.1.dylib`，再照它 MoltenVK 分支的设置给 `MVK_CONFIG_USE_MTLHEAP=1`、`MVK_CONFIG_VK_SEMAPHORE_SUPPORT_STYLE=0`、`MVK_CONFIG_USE_METAL_ARGUMENT_BUFFERS=0`。
- QEMU 的 rutabaga 设备代码不分平台；blob 映射用 `memory_region_init_ram_ptr` 把 gfxstream 给的宿主指针直接挂进 hostmem 窗口。
- Venus 路线在 macOS 宿主上撞到的两个 blob 映射问题（见 [gpu-venus.md](gpu-venus.md) 第 1 节“走不通的接口”第 3、5 条），这条路线都没有遇到，原因是：
  1. **16K 宿主页、4K 客体页的对齐**：gfxstream 宿主在 capset 里报 `blobAlignment = getpagesize()`（macOS 上是 16384），并开 `deferredMapping`（`host/virtio_gpu_frontend.cpp`）。Mesa gfxstream 客体驱动把宿主可见内存的分配大小按 `blobAlignment` 取整（`ResourceTracker.cpp`，`ALIGN_POT(allocationSize, blobAlignment)`），所以 blob 在 hostmem 里的偏移和大小都是 16K 的倍数，不需要 `VIRTIO_GPU_F_BLOB_ALIGNMENT` 和内核回移。前提是 hostmem 窗口里只有 gfxstream 的 blob：客体内核按 4K 分配偏移，并不保证 16K 对齐，靠的是所有大小都是 16K 的倍数。
  2. **HVF 下 MAP_FIXED 覆盖已映射的 hostmem，客体看不到新页**：QEMU 上游的 rutabaga 设备本来就不用 MAP_FIXED，每个 blob 是 hostmem 下的一个 `MemoryRegion` 子区域（`virtio-gpu-rutabaga.c` 的 `memory_region_add_subregion`）。
  证据是第 2、3 节：所有读回都经宿主可见的映射缓冲，1744 次提交全对。

## 2. 客体最小样例（M5.10.2 后半）

**结论：通过。** 用共用样例 [`simulator/gpu/samples/vkgpu-sample.c`](../../simulator/gpu/samples/vkgpu-sample.c)（Venus 会话写，Builder VM 编，产物 `work/gpu/samples/bin/vkgpu-sample`，sha256 `c8a863fc…3999602`，gcc 16.1.1、glslang 16.6.0），没有另写样例。

客体：合成器测试内核 6.12.58（`CONFIG_DRM_VIRTIO_GPU=y`）+ 阶段 A initramfs + 空间桌面测试镜像（Mesa 26.3.1、vulkan-icd-loader 1.4.363，只读 `snapshot=on`）。Mesa 的 gfxstream 驱动直接用 Arch Linux ARM 的 **`vulkan-gfxstream 1:26.3.1-3`**（extra 仓库，`vulkan-gfxstream-1:26.3.1-3-aarch64.pkg.tar.xz`，sha256 `d27da52a0601a502cdcc4576b07c4cab27e3f9d1f8803d7a709e5add3610e456`），和镜像里的 Mesa 同版本，不用在 Builder VM 里编 Mesa。驱动库和 ICD 文件经 9p 共享放进客体，镜像不改。

运行：[`simulator/gpu/gfxstream/run-guest.py`](../../simulator/gpu/gfxstream/run-guest.py)（宿主侧，HVF，4 vCPU，4 GB，`-display none`）+ [`guest-run.sh`](../../simulator/gpu/gfxstream/guest-run.sh)（客体侧，由镜像自带的 `psl-comptest.service` 运行，跑完关机）。

```bash
simulator/gpu/gfxstream/run-guest.py --backend gfxstream --samples ../pico-space-linux-build.nosync/work/gpu/samples/bin
simulator/gpu/gfxstream/run-guest.py --backend lavapipe  --samples ../pico-space-linux-build.nosync/work/gpu/samples/bin
```

防 CPU 回退的三道检查：
1. 客体里 `VK_DRIVER_FILES` 只指向一个 ICD（gfxstream 或 lvp），loader 看不到别的驱动，所以回退会表现为"没有设备"，不会被当成 GPU 通过；
2. 样例 `--expect gfxstream`，身份不对就退出 3。每次运行还反过来试一次 `--expect lavapipe`，必须得到 3（实测 `rc=3`）；
3. 脚本自己从 vulkaninfo 取 `driverID`，要求是 `DRIVER_ID_MESA_GFXSTREAM`。

| 项 | gfxstream | Lavapipe 对照 |
|---|---|---|
| deviceName / type | `Virtio-GPU GFXStream (Apple M4)`，VIRTUAL_GPU | `llvmpipe (LLVM 23.1.5, 128 bits)`，CPU |
| driverID / driverName | `DRIVER_ID_MESA_GFXSTREAM`，`gfxstream (MoltenVK)` | `DRIVER_ID_MESA_LLVMPIPE`，`llvmpipe` |
| driverInfo / API | Mesa 26.3.1-arch1.3，1.4.357 | Mesa 26.3.1-arch1.3，1.4.363 |
| 队列 | 1 族 × 1 队列，GRAPHICS\|COMPUTE\|TRANSFER，timestampValidBits 64 | — |
| 内存 | 1 个堆 16 GiB（宿主统一内存）；类型 DEVICE_LOCAL / DEVICE_LOCAL\|HOST_VISIBLE\|HOST_COHERENT\|HOST_CACHED / DEVICE_LOCAL\|LAZILY_ALLOCATED | — |
| 扩展 | 实例 14 个（有 `VK_KHR_wayland_surface`、`xcb`、`xlib`、`headless_surface`，**没有 `VK_KHR_display`**）；设备 93 个（有 swapchain、timeline semaphore、synchronization2、external_memory_fd / dma_buf、drm_format_modifier、external_fence/semaphore_fd；没有 `VK_EXT_acquire_drm_display`） | 同样没有 `VK_KHR_display` |
| virtio-gpu 特性（客体 dmesg / debugfs） | `+virgl +edid +resource_blob +host_visible +context_init`，1 个 capset：id 3（gfxstream-vulkan），hostmem 窗口 `0x8000000000 +1 GiB` | — |
| `compute`（1 Mi 元素，16 轮，8 次，非零偏移，信号量串两次提交，栅栏，哨兵） | 8/8 正确，GPU 0.22 ms/次，墙钟约 25 ms/次（含 CPU 参考） | 8/8 正确，GPU 21–41 ms/次 |
| `render`（256×256，8 帧，2 帧在途，剪裁区，非零偏移读回） | 8/8 正确，第 3 帧起墙钟约 0.6 ms/帧 | 8/8 正确 |

证据：`work/gpu/gfxstream/runs/20261212-195432-gfxstream-samples1/`、`…-195525-lavapipe-samples1/`（`results/guest-identity.txt`、`vulkaninfo*.txt`、`sample-*.out`、`gate-negative.out`、`serial.log`、`qemu.out`）。宿主侧 gfxstream 日志（`qemu.out`）能看到每个客体 Vulkan 实例和设备在宿主上创建、销毁（`vk_decoder_global_state.cpp: Created VkDevice … for application:'vkgpu-sample'`）。

转告样例作者（不改样例）：样例的 `driver_name()` 没有 `VK_DRIVER_ID_MESA_GFXSTREAM`（= 29，vulkan-headers 1.4.363 里有，客体也报这个），所以 gfxstream 设备打印成 `driver=other`；`--expect gfxstream` 靠 driverName 含 "gfxstream" 判断，能用，但注释里"无专用 VkDriverId"不对，建议加上按 driverID 判断。

## 3. 证明工作落在 Apple GPU（M5.10.3）

**结论：通过（宿主 GPU 证据用 IORegistry 的按进程 GPU 时间代替 Metal System Trace，原因见下）。** 判据的三项同时成立：读回正确、客体驱动身份是 gfxstream、宿主 GPU 命令随工作量变化（空闲时为零）。

**偏差：这台 Mac 没有装 Xcode，只有 Command Line Tools，`xcrun xctrace` 不存在，录不了 Metal System Trace。**（12-15 注：现在装了 Xcode 27.3，`xcode-select` 仍指向命令行工具，要用 `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer xcrun xctrace`。这条路线没有补录。） 替代办法：macOS 的 IORegistry 给每个打开 Apple GPU 的进程记账，`ioreg -r -c AGXDeviceUserClient -w0 -d 1` 里每个客户端的 `AppUsage` 有每条 Metal 命令队列的 `accumulatedGPUTime`（纳秒），按 `IOUserClientCreator = "pid N, …"` 能归到 QEMU 进程。`run-guest.py --gpu-sample 0.2` 每 0.2 秒采一次（单次约 13 ms，不需要 sudo），同时记 GPU 整体的 `Device Utilization %` 和 QEMU 的 CPU%、RSS（`gpu.csv`）。客体 phase 行带客体实时时钟，宿主记下这些行出现在串口的时刻（`phases.csv`），[`analyze-phases.py`](../../simulator/gpu/gfxstream/analyze-phases.py) 用它们对齐两边时钟（误差不超过一个采样间隔加串口延迟），每段两头各裁掉 1 秒。这是 Apple 驱动自己的 GPU 时间记账，按进程区分、随提交变化，强于"系统 GPU 占用"；但它不是逐命令缓冲的轨迹。要补 Metal System Trace，需要先装 Xcode（见第 7 节）。

做法：关预览（`-display none`），同一个 `vkgpu-sample phases` 进程按固定时段交替 `idle:10,compute:15,idle:10,render:15,idle:10,compute:15,idle:10,render:15,idle:10`。compute 是 1 Mi 元素、4096 轮（每次抽查 1024 项），render 是 1024×1024、每像素 8192 次整数循环。每次提交都读回检查，并写进客体提交序列（`results/phases-submits.log`：种类、序号、提交和栅栏完成的客体单调时钟、GPU 时间戳差、错误数）。Lavapipe 对照用同一个 QEMU 二进制、同样的参数，换成普通 virtio-gpu-pci 和 lvp ICD。

```bash
simulator/gpu/gfxstream/run-guest.py --backend gfxstream --samples …/gpu/samples/bin --tag phases --gpu-sample 0.2 --timeout 600 \
  --guest-env PSL_SAMPLE_STEPS=phases \
  --guest-env PSL_PHASES=idle:10,compute:15,idle:10,render:15,idle:10,compute:15,idle:10,render:15,idle:10 \
  --guest-env PSL_PHASE_ARGS="--n 1048576 --rounds 4096 --size 1024x1024 --loops 8192"
simulator/gpu/gfxstream/analyze-phases.py <运行目录>
```

gfxstream（`runs/20261212-195931-gfxstream-phases/`）：

| 段 | 宿主 GPU ms/秒（QEMU 进程） | GPU 整体利用率 | QEMU CPU | 客体提交数 | 客体 GPU 时间戳合计 | 读回错误 |
|---|---:|---:|---:|---:|---:|---:|
| idle | 0.0 | 0% | 0% | 0 | 0 | 0 |
| compute | 509.9 | 76% | 101% | 417 | 8796 ms | 0 |
| idle | 0.0 | 5% | 0% | 0 | 0 | 0 |
| render | 819.3 | 98% | 101% | 460 | 14526 ms | 0 |
| idle | 0.0 | 0% | 0% | 0 | 0 | 0 |
| compute | 567.2 | 76% | 101% | 412 | 8770 ms | 0 |
| idle | 0.0 | 0% | 0% | 0 | 0 | 0 |
| render | 814.7 | 98% | 101% | 455 | 14423 ms | 0 |
| idle | 0.0 | 0% | 0% | 0 | 0 | 0 |

Lavapipe 对照（`runs/20261212-200241-lavapipe-phases/`）：QEMU 进程在所有时段的宿主 GPU 时间都是 **0**（这个 QEMU 进程根本没有 Metal 客户端），GPU 整体利用率 ≤1%，工作段 QEMU CPU 约 395%（4 个 vCPU 跑满）。compute 15 秒只完成 4 次（4.6 秒/次），render 2 次（7.9 秒/帧），读回同样全对。

| 每次提交（提交 → 栅栏完成，客体单调时钟） | gfxstream | Lavapipe |
|---|---|---|
| compute（1 Mi × 4096 轮） | 墙钟 p50 21.8 ms / p95 22.3 ms，GPU 21.1 ms，n=829 | 墙钟 p50 4618 ms，n=8 |
| render（1024² × 8192 循环） | 墙钟 p50 32.5 ms / p95 33.1 ms，GPU 31.8 ms，n=915 | 墙钟 p50 7891 ms，n=4 |
| 吞吐 | compute 27.4 次/秒，render 30.5 帧/秒 | compute 0.22 次/秒，render 0.13 帧/秒 |

读法：
- 宿主上 QEMU 进程的 GPU 时间只在客体提交的时段增长，空闲段严格为 0，两轮重复一致；宿主 GPU 时间约为客体时间戳合计的 0.85–0.87 倍（客体时间戳也来自 Metal，经 MoltenVK）。
- 每次提交的墙钟只比 GPU 时间多约 0.7 ms：命令流经 virtio-gpu → rutabaga → gfxstream 解码 → MoltenVK 的往返开销小。
- 工作段 QEMU 稳定占一个核（101%），可能是 gfxstream 的解码线程或 vCPU 等栅栏，没有细查。
- 这组负载里同样的 Vulkan 工作，gfxstream 比 Lavapipe 快约 125 倍（compute）和 230 倍（render）。这是纯 GPU 计算的上限，不代表 Monado 的帧率（第 4、5 节）。

测量时的负载（`uptime`）：开始 load 13.7（Venus 会话在编 QEMU，`ninja -j4`），结束约 6.7；另有 M5.8 的 Builder VM（4 vCPU）在跑。GPU 只有本次实验在用，GPU 侧数字受影响小，CPU 侧（Lavapipe）数字可能偏低。

## 4. 接入 Monado（M5.10.5）

**结论：不通过，阻塞在跨设备 / 跨进程共享图像内存。** 单层静态图都没走到交换链。DRM 租约、多图层、Vivian 取帧点都没有测。

做法：复用合成器测试本身。客体脚本 `compositor/tests/guest/run.sh`、宿主编排 `orchestrate.py` 和判定 `checks.py` 都不改，只在运行时做三处替换，入口 [`simulator/gpu/gfxstream/run-compositor.sh`](../../simulator/gpu/gfxstream/run-compositor.sh)：
- `PSL_QEMU` 指向 [`qemu-rutabaga.sh`](../../simulator/gpu/gfxstream/qemu-rutabaga.sh)，把编排器的 `virtio-gpu-pci,<属性>` 换成 `virtio-gpu-rutabaga-pci,gfxstream-vulkan=on,hostmem=2G,wsi=surfaceless,<属性>`，并设好宿主 MoltenVK 环境；
- 共享目录里放一份客体脚本副本，会话起来后插一段：把 gfxstream ICD 设为用户管理器（monado.service）、Monado 额外环境文件和每个 `as_psl` 客户端唯一的 ICD；
- 用 HVF。

`PSL_GFX_PROBE=…` 是探测模式：会话起来后只跑一次 Monado + `psl-xr-bars`，收 Monado 的 debug 日志，然后关机。

```bash
PSL_GFX_PROBE="GFX_MONADO_ENV='XRT_LOG=debug'; GFX_FRAMES=20" simulator/gpu/gfxstream/run-compositor.sh window gfxstream
PSL_MVK_ARGBUF=1 PSL_GFX_PROBE="GFX_MONADO_ENV='XRT_LOG=debug'; GFX_FRAMES=20" simulator/gpu/gfxstream/run-compositor.sh window gfxstream
PSL_GFX_PROBE="GFX_FRAMES=20" simulator/gpu/gfxstream/run-compositor.sh window lavapipe     # 对照
```

会话本身没问题：sway（pixman）起来，Wayland 色块客户端出图，经 rutabaga 设备的扫描输出截屏正常（`wl-bypass.ppm`）；用户会话里 vulkaninfo 看到的是 `Virtio-GPU GFXStream (Apple M4)`。卡住的是 Monado，按出现顺序有三处：

| # | 现象 | 位置 / 证据 | 性质 |
|---|---|---|---|
| A | `create_compute_layer_pipeline failed: VK_ERROR_INITIALIZATION_FAILED`，Monado 合成器初始化失败，客户端拿到 `XRT_ERROR_VULKAN`。宿主 MoltenVK：`Pipeline wants to bind sampler 0-127 which goes above the limit 16`，`Shader library compile failed` | Monado 的图层 compute 着色器有 128 个采样器。gfxstream 在 macOS 上给 MoltenVK 设了 `MVK_CONFIG_USE_METAL_ARGUMENT_BUFFERS=0`（源码注释 b/364055067），不用参数缓冲时 Metal 每阶段只能绑 16 个采样器。`compositor/20261212-201801-window-gfxstream/` | 宿主 MoltenVK 配置。打开参数缓冲（`PSL_MVK_ARGBUF=1`）后这条过了，但 gfxstream 自己的 CompositorVk 顶点着色器转换失败（`SPIR-V to MSL conversion error: Argument buffer resource base type could not be determined`，就是上游关掉它的原因）。两边要的设置互相冲突，而且这个设置是整个进程共用的 |
| B | 打开参数缓冲后：`MESA: error: on_vkGetMemoryFdKHR: VkDeviceMemory does not have a resource available for export.` → `vk_ic_get_handles failed: VK_ERROR_OUT_OF_HOST_MEMORY`（comp_scratch），Monado 退出（ABRT），客户端 `Failed to retrieve shm fd` | Monado 在 Linux 上用 `VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT` 在服务和客户端之间共享交换链和暂存图像。Mesa 26.3.1 gfxstream 客体驱动（`src/gfxstream/guest/vulkan_enc/ResourceTracker.cpp`）的 `on_vkAllocateMemory` 只在 `DMA_BUF` 导出时建 virtio-gpu blob，`OPAQUE_FD` 不建，但 `vkGetPhysicalDeviceImageFormatProperties2` 照样报告 OPAQUE_FD 可导出、可导入。`compositor/20261212-201916-window-gfxstream/` | 客体驱动缺口，和宿主是 macOS 无关 |
| C | 改用 DMA_BUF：导出、导入都返回成功，但导入方读到的是空白，8 帧共 2097152 个像素全错（读回缓冲里还是哨兵 0x5a），没有任何 Vulkan 错误。宿主每次导入多一行 `Could not export ColorBuffer memory, no external handle info available` | 探针 [`guest/vkext-probe.c`](../../simulator/gpu/gfxstream/guest/vkext-probe.c)：设备 A 建可导出图像、清屏，设备 B 导入同一个 fd 拷进缓冲比较（Monado 服务和客户端之间就是这样共享的）。gfxstream 宿主 `VkEmulation::exportColorBufferMemory`：macOS 上 ColorBuffer 的内存没有外部句柄（meson 只在 Linux 上开 `GFXSTREAM_UNSTABLE_VULKAN_BLOB_COLOR_BUFFER` / `EXTERNAL_SYNC`）。`runs/20261212-*-gfxstream-ext/` | **宿主接口缺失，而且是静默输出错误**。这是第一个缺失的关键宿主接口：macOS 上 gfxstream 不能在两个宿主 VkDevice 之间共享 ColorBuffer 内存 |

`vkext-probe` 的对照（`runs/…-ext/results/ext-*.out`）：

| 驱动 | OPAQUE_FD（Monado 用的） | DMA_BUF |
|---|---|---|
| gfxstream | 声称可导出、可导入（仅独占分配）；`vkGetMemoryFdKHR` 返回 -1（VK_ERROR_OUT_OF_HOST_MEMORY） | 导出、导入成功；读回 0/8 帧正确（全是未写入的哨兵） |
| Lavapipe | 导出、导入成功；8/8 帧正确 | 不支持导出（分配返回 -2） |

同一个框架、同一个 QEMU 二进制，换成 Lavapipe（`compositor/20261212-202500-window-lavapipe/`）时，Monado + 客户端正常跑完 21 帧（`done, 21 frames submitted`），说明阻塞来自 gfxstream 这条链，不在测试框架。

其他记下的接口事实（还没轮到它们成为阻塞）：
- 客体驱动没有 `VK_KHR_display` / `VK_EXT_acquire_drm_display`，租约下只能走本项目的 `direct_wayland_dumb`：每帧从 gfxstream 设备内存经 hostmem 映射读回，再拷进 KMS dumb buffer。gfxstream 的读回经共享的 hostmem 窗口，第 3 节 render 的墙钟只比 GPU 时间多约 0.7 ms，但 3552×3840 整帧没有量过。
- Monado 申请实时全局优先级，MoltenVK 拒绝（`Unsupported global queue priority 1024`），Monado 会退回普通优先级重建设备，不致命。
- MoltenVK 警告 `Metal does not support disabling primitive restart`（Monado 的管线）。
- 外部同步：驱动报告 `SYNC_FD` 的栅栏和二值信号量可导出，`OPAQUE_FD` 和时间线信号量不行；macOS 上宿主没有开 `EXTERNAL_SYNC`，跨设备同步没有测（被 C 挡住）。
- 为第 4 步编好的"Vivian 模型 + rutabaga"QEMU（[`build-vivian-qemu.py`](../../simulator/gpu/gfxstream/build-vivian-qemu.py)，只读复用阶段 B 的 overlay 和补丁，产物 `prefix/bin/qemu-system-aarch64-vivian`，`vivian-ep` 和 `virtio-gpu-rutabaga-pci` 都在）没有用上：Monado 起不来，就测不到 Vivian 取帧点。

要让这条路线走过第 4 步，至少要做（都是上游代码改动，本轮没有做）：
1. gfxstream 宿主在 macOS 上给 ColorBuffer 分配可导出的内存，并实现同一进程内两个 VkDevice 之间的导出 / 导入。`externalMemoryMode: Metal`、`MVK_CONFIG_USE_MTLHEAP=1`、`VK_EXT_external_memory_metal` 这些基础都在，缺的是 ColorBuffer 和 blob 这一层；
2. Mesa gfxstream 客体驱动对 `OPAQUE_FD` 按 DMA_BUF 的路子建 blob，或者不再声称支持 OPAQUE_FD；也可以让 Monado 改用 DMA_BUF（要改 monado-pico）；
3. MoltenVK 参数缓冲：让 gfxstream 自己的着色器兼容参数缓冲，或者 Monado 的图层着色器把采样器数降到 16 以下。

## 5. 结论（M5.10 第 4 项：比较方案）

| 步骤 | 结论 | 证据 |
|---|---|---|
| 1 宿主后端构建 | **通过**：gfxstream f88db696、rutabaga_gfx_ffi 0.1.90、QEMU 11.1.4 + rutabaga 在 macOS 上都编过。绕开一个上游构建问题（Vulkan-only 配置） | `logs/`、`prefix/`、`logs/probe.txt` |
| 2 客体最小样例 | **通过**：用 ALARM 的 vulkan-gfxstream 26.3.1，共用样例 compute / render 读回全对，三道身份检查成立 | `runs/…-samples1/` |
| 3 证明落在 Apple GPU | **通过**（用 IORegistry 的按进程 GPU 时间代替 Metal System Trace）：宿主 GPU 时间只在工作段增长，空闲为 0，Lavapipe 对照恒为 0 | `runs/…-phases/`（`gpu.csv`、`phases.csv`、`analysis.json`、`results/phases-submits.log`） |
| 4 接入 Monado | **不通过，阻塞**：A MoltenVK 采样器上限 / 参数缓冲冲突；B 客体驱动不支持 OPAQUE_FD 导出；C 宿主 macOS 上 ColorBuffer 不能跨设备共享，DMA_BUF 导入静默读到空白 | `compositor/…`、`runs/…-ext/` |
| 5 比较 | 只能比较离屏负载，见下表。Monado 的帧率、眼对吞吐、输入延迟都没有数字 | — |

### 与 Lavapipe、Venus 的比较

离屏数字来自同一客体、同一样例、同样的参数；Venus 一列等 [gpu-venus.md](gpu-venus.md) 的结果，指标和命令相同（`vkgpu-sample phases …` + 宿主 GPU 时间采样）。

| 项 | rutabaga / gfxstream | Lavapipe（CPU） | Venus |
|---|---|---|---|
| 正确性：离屏 compute / render / 非零偏移 / 两帧在途 / 栅栏 | 全对（phases 运行 1744 次提交，错 0） | 全对 | 见 gpu-venus.md |
| 正确性：跨设备共享图像（Monado 必需） | **错**：OPAQUE_FD 导出失败；DMA_BUF 导入读到空白且不报错 | 对（OPAQUE_FD） | 见 gpu-venus.md |
| 驱动身份 | `DRIVER_ID_MESA_GFXSTREAM`，`gfxstream (MoltenVK)`，VIRTUAL_GPU | `DRIVER_ID_MESA_LLVMPIPE`，CPU | — |
| 计算吞吐（1 Mi × 4096 轮） | 27.4 次/秒，提交到栅栏 p50 21.8 ms（GPU 21.1 ms） | 0.22 次/秒，p50 4618 ms | — |
| 渲染吞吐（1024² × 8192 循环 / 像素） | 30.5 帧/秒，p50 32.5 ms（GPU 31.8 ms） | 0.13 帧/秒，p50 7891 ms | — |
| 每次提交的传输开销 | 约 0.7 ms（墙钟减 GPU 时间戳） | — | — |
| 宿主 GPU（QEMU 进程，工作段） | 510–820 ms/秒，GPU 整体 76–98% | 0 | — |
| 宿主 CPU（QEMU 进程，工作段） | 约 101%（一个核） | 约 395%（4 个 vCPU 跑满） | — |
| QEMU RSS | 峰值约 1.26 GB（之后被系统压缩到约 0.27 GB） | 约 1.26 GB | — |
| Monado 合成帧率 / 完整眼对吞吐 / 输入延迟 | 无（Monado 起不来） | 已有基线：Bypass 4.2 / 4.1，DPU 0.84 / 0.79（[交互模式实测](../../simulator/interactive/README.md)） | — |
| 3552×3840 链路帧 | 未测 | 已有基线 | — |
| 维护代价 | 宿主三套上游：gfxstream（谷歌的 Android 模拟器代码库，macOS 构建 2026-08 才进上游，meson 的 Vulkan-only 配置已坏）、rutabaga_gfx（Rust，crates 按 Cargo.lock）、QEMU 的 rutabaga 设备；客体驱动现成（ALARM `vulkan-gfxstream`）。要走过第 4 步，得在 gfxstream 宿主（macOS ColorBuffer 导出）和 Mesa 客体（OPAQUE_FD）里都打补丁，并解决 MoltenVK 参数缓冲冲突，这三处都不在本项目的代码里 | 无 | 见 gpu-venus.md |

判断：
- gfxstream 的命令流传输在 macOS 上能用，开销小（每次提交约 0.7 ms），离屏 Vulkan 计算和渲染确实跑在 Apple GPU 上，数值正确。
- 但 Monado 依赖的跨进程图像共享在这条路线上缺了两层（客体驱动和宿主），而且 DMA_BUF 那条会**静默出错**。按文档的规则，这条路线停在 M5.10.5，阻塞点就是上表第 C 项（第一个缺失的宿主接口）和第 B 项。日常桌面继续用 Lavapipe，这条路线保持实验开关（`run-guest.py`、`run-compositor.sh` 都要显式选用），不影响默认路径。
- 第 3 节的倍数（125–230 倍）只说明 GPU 计算能力，不能换算成 Monado 帧率：Monado 的每帧还包括跨进程共享、同步和读回（租约 dumb 路径），而这几项恰恰是走不通的部分。

## 6. 复现

```bash
# 1. 宿主后端（约 15 分钟，-j4）
simulator/gpu/gfxstream/build-host.sh all
# 共用样例（Venus 会话的脚本）和本路线的探针，在 Builder VM 里编
tools/workspace.py psl builder job --start --collect gpu/samples/bin simulator/gpu/samples/build.sh
tools/workspace.py psl builder job --start --collect gpu/gfxstream/bin simulator/gpu/gfxstream/guest/build.sh
# 客体驱动：vulkan-gfxstream-1:26.3.1-3（ALARM extra），解到 work/gpu/gfxstream/guest/vulkan-gfxstream/
# 2. 样例
B=../pico-space-linux-build.nosync/work/gpu
simulator/gpu/gfxstream/run-guest.py --backend gfxstream --samples $B/samples/bin --samples $B/gfxstream/bin \
  --guest-env PSL_SAMPLE_STEPS="info compute render ext-opaque ext-dmabuf"
# 3. GPU 证据（第 3 节的命令）+ 分析
simulator/gpu/gfxstream/analyze-phases.py <运行目录>
# 4. Monado（第 4 节的命令）
simulator/gpu/gfxstream/build-vivian-qemu.py          # 完整模式要用，本轮没用上
# 清理中间产物（保留 prefix/、logs/、dl/、runs/、compositor/）
simulator/gpu/gfxstream/build-host.sh clean-intermediate
```

客体驱动包现在由人手下载解包，`build-host.sh` 不管。ALARM 仓库会滚动更新，复现时要按上面的 sha256 核对。

## 7. 没做到的和下一步

- **Metal System Trace 没有录**：当时本机没有 Xcode。12-15 已装 Xcode 27.3，要补就在第 3 节的同一次运行上加 `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer xcrun xctrace record --template 'Metal System Trace' --attach <QEMU pid> --time-limit 120s --output work/gpu/gfxstream/evidence/…trace`，和 `gpu.csv` 对照。
- Monado 单层 / 多层、DRM 租约、窗口呈现、Vivian 取帧点、3552×3840 链路帧、输入延迟：全部被第 4 节的阻塞挡住，没有数字。
- 宿主 CPU 101% 的来源（gfxstream 解码线程还是 vCPU 等栅栏）没有细查。
- 测量时 M5.8 的 Builder VM 和 Venus 会话的 QEMU 编译在跑，开始时 load 13.7；GPU 侧只有本实验在用。
- 第 4 节第 1–3 项都要改上游代码。按文档的规则，这条路线暂停，转去做 M5.11 的独立优化，等 Venus 路线的结论出来再比较。（Venus 的结论已经出来：第二轮接通了 Monado，gfxstream 没有再做。见 [M5.10 结果](gpu-m510-results.md)。）
