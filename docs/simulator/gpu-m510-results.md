# M5.10 结果：macOS 虚拟 GPU 加速

2026-12-12 · Mac mini M4，16 GB，macOS 26.5.1，HVF。按 [加速与测试策略](acceleration-and-testing.md) 的 M5.10.1–M5.10.5 做了两条候选路线，各有一份完整记录：[Venus（virglrenderer + MoltenVK）](gpu-venus.md)、[rutabaga / gfxstream](gpu-gfxstream.md)。两条路线用同一套客体样例（[`simulator/gpu/samples/`](../../simulator/gpu/samples/)）、同一客体镜像和同样的指标。

**结论：客体的离屏 Vulkan 工作能正确地交给 Apple GPU，两条路线都做到了；Monado 两条都接不上，都停在 M5.10.4，阻塞点都在 macOS 宿主缺跨进程共享图像。日常桌面和回归继续用 Lavapipe。** 两条路线都只在显式选用时生效（单独的 QEMU 和脚本），不影响默认路径。

| 步骤 | Venus | rutabaga / gfxstream |
|---|---|---|
| M5.10.1 本机能力检查 | 现有 QEMU 都没有加速设备（策略文档） | 同左 |
| 宿主后端构建 | 通过：virglrenderer 上游主线 + Homebrew MoltenVK 1.4.2 + QEMU 11.1.4 加 5 个补丁（macOS 没有 EGL；16K 宿主页对 4K 客体页；HVF 下 `MAP_FIXED` 盖上的映射客体看不见；栅栏 10 ms 轮询；2D 资源） | 通过：gfxstream、rutabaga_gfx_ffi 0.1.90、QEMU `--enable-rutabaga-gfx`；blob 天然按 16K 对齐、上游已用子区域映射 |
| M5.10.2 客体最小样例 | 通过：`Virtio-GPU Venus (Apple M4)`，Mesa 26.3.1；计算、256²/1024²/3552×3840 渲染读回全对，Lavapipe 对照全对 | 通过：`Virtio-GPU GFXStream (Apple M4)`，ALARM `vulkan-gfxstream`；同一套样例全对 |
| M5.10.3 证明落在 Apple GPU | 通过：自写注入库记下每个 Metal 命令缓冲，和客体提交按比例对应（相关 0.99，29506 次提交错 0）；空闲和 Lavapipe 段 GPU 时间为 0 | 通过：按进程的宿主 GPU 时间随时段变化（空闲 0、计算 510–567 ms/秒、渲染约 817 ms/秒），Lavapipe 段为 0 |
| M5.10.4 接入 Monado | **不通过**：客体 Venus 不提供 `VK_KHR_external_memory_fd`（宿主 MoltenVK 没有 dma-buf），Monado 建不了设备，报错明确。单进程的 vkcube 经 Wayland 窗口呈现正确 | **不通过**：MoltenVK 采样器上限和 gfxstream 的参数缓冲设置冲突；客体驱动声称支持 OPAQUE_FD 导出但不建资源；DMA_BUF 跨设备导入**静默读到空白** |
| M5.10.5 比较 | 离屏与 gfxstream 基本持平（计算 p50 27.6 / 21.8 ms，渲染 32.8 / 32.5 ms），比 Lavapipe 快 100–230 倍；宿主 CPU 从约 390% 降到 20–37% | 同左；失败方式更危险（不报错） |

两条路线共同的限制和缺口：

- **没有 Metal System Trace。** 这台 Mac 没装 Xcode（`xctrace` 不存在），第 3 步改用 Metal 命令缓冲注入（Venus）和按进程的宿主 GPU 时间（gfxstream）。三项判据（正确读回、客体驱动身份、随工作量变化的宿主 GPU 命令）都成立；按策略文档原文补录 Metal System Trace 要先装 Xcode。
- **没有 Monado 的帧率、眼对吞吐和输入延迟。** 离屏的倍数不能换算成 Monado 帧率：Monado 每帧还要跨进程共享、同步、上屏和读回，正是走不通的部分。DRM 租约、多图层、Vivian 取帧点和链路帧都被 M5.10.4 挡住，没有测。
- **要过 M5.10.4 需要改上游。** Venus：Mesa（宿主没有 dma-buf 时也开放外部内存，或给 Monado 另一条共享路径）、virglrenderer、MoltenVK。gfxstream：gfxstream 宿主的跨设备 ColorBuffer、Mesa 客体驱动的 OPAQUE_FD、MoltenVK 参数缓冲。另一条路是让 Monado 在单进程里合成（不跨进程共享交换链），要改 monado-pico。

下一步建议：把 M5.11（DFS 和 MR 的图像处理）按原计划独立推进，它不依赖客体 GPU；Venus 的维护代价较低（一个上游、补丁约 120 行，失败报错明确），如果继续 GPU 方向，优先在 Venus 上做 Mesa 侧的外部内存，并先用 gfxstream 会话写的跨设备共享探针 `vkext-probe` 验证。
