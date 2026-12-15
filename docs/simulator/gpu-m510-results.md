# M5.10 结果：macOS 虚拟 GPU 加速

2026-12-12 · Mac mini M4，16 GB，macOS 26.5.1，HVF。按 [加速与测试策略](acceleration-and-testing.md) 的 M5.10.1–M5.10.5 做了两条候选路线，各有一份完整记录：[Venus（virglrenderer + MoltenVK）](gpu-venus.md)、[rutabaga / gfxstream](gpu-gfxstream.md)。两条路线用同一套客体样例（[`simulator/gpu/samples/`](../../simulator/gpu/samples/)）、同一客体镜像和同样的指标。

> **现状（2026-12-14）：M5.10 作为研究里程碑完成。Venus 路线下空间桌面的 XR 合成在 Apple GPU 上执行，链路端到端正确**（第二轮，下面“第二轮”一节）：Monado 的图层合成、畸变、DFS 编码在 Apple GPU 上；窗口合成和上屏仍经 CPU（sway 的 pixman、WSI 共享内存或租约的 dumb 读回、virtio-gpu 2D 整帧拷贝，见 [gpu-venus.md](gpu-venus.md) 8.6 末尾的表）。`psl displaytest --gpu venus` 的 Bypass 窗口 / 租约、DPU 窗口 / 租约、MR 窗口 / 租约六格全部通过（DPU 租约 9/9 在 12-15 补上，`20261215-002434-display`）。下面这段是第一轮（12-12）的结论，留作记录：M5.10.4 当时挡在跨进程共享图像上，第二轮给客体 Mesa 加了一个补丁（宿主没有 dma-buf 时用 OPAQUE_FD 作渲染端句柄类型，gpu-venus.md 第 8 节）以后，Venus 上跨进程共享图像能用了；gfxstream 路线没有继续，仍停在那里。（12-15：M3 收尾时在 M5.11 第五轮的二进制 `3ef7e006` 上又跑了 `--link mr --gpu venus` 的窗口和租约，都通过，`20261215-065428`、`20261215-071313`，见 [B18 计划](../../stages/stageB/docs/b18-mr-plan.md) 的现状一节。M5.11 以后的吞吐见 [加速与测试策略](acceleration-and-testing.md) 第 6 节。）

**第一轮结论（12-12）：客体的离屏 Vulkan 工作能正确地交给 Apple GPU，两条路线都做到了；Monado 两条都接不上，都停在 M5.10.4，阻塞点都在 macOS 宿主缺跨进程共享图像。日常桌面和回归继续用 Lavapipe。** 两条路线都只在显式选用时生效（单独的 QEMU 和脚本），不影响默认路径。

| 步骤 | Venus | rutabaga / gfxstream |
|---|---|---|
| M5.10.1 本机能力检查 | 现有 QEMU 都没有加速设备（策略文档） | 同左 |
| 宿主后端构建 | 通过：virglrenderer 上游主线 + Homebrew MoltenVK 1.4.2 + QEMU 11.1.4 加 5 个补丁（macOS 没有 EGL；16K 宿主页对 4K 客体页；HVF 下 `MAP_FIXED` 盖上的映射客体看不见；栅栏 10 ms 轮询；2D 资源） | 通过：gfxstream、rutabaga_gfx_ffi 0.1.90、QEMU `--enable-rutabaga-gfx`；blob 天然按 16K 对齐、上游已用子区域映射 |
| M5.10.2 客体最小样例 | 通过：`Virtio-GPU Venus (Apple M4)`，Mesa 26.3.1；计算、256²/1024²/3552×3840 渲染读回全对，Lavapipe 对照全对 | 通过：`Virtio-GPU GFXStream (Apple M4)`，ALARM `vulkan-gfxstream`；同一套样例全对 |
| M5.10.3 证明落在 Apple GPU | 通过：自写注入库记下每个 Metal 命令缓冲，和客体提交按比例对应（相关 0.99，29506 次提交错 0）；空闲和 Lavapipe 段 GPU 时间为 0 | 通过：按进程的宿主 GPU 时间随时段变化（空闲 0、计算 510–567 ms/秒、渲染约 817 ms/秒），Lavapipe 段为 0 |
| M5.10.4 接入 Monado | **不通过**：客体 Venus 不提供 `VK_KHR_external_memory_fd`（宿主 MoltenVK 没有 dma-buf），Monado 建不了设备，报错明确。单进程的 vkcube 经 Wayland 窗口呈现正确 | **不通过**：MoltenVK 采样器上限和 gfxstream 的参数缓冲设置冲突；客体驱动声称支持 OPAQUE_FD 导出但不建资源；DMA_BUF 跨设备导入**静默读到空白** |
| M5.10.5 比较 | 离屏与 gfxstream 基本持平（计算 p50 27.6 / 21.8 ms，渲染 32.8 / 32.5 ms），比 Lavapipe 快 100–230 倍；宿主 CPU 从约 390% 降到 20–37% | 同左；失败方式更危险（不报错） |

两条路线共同的限制和缺口：

- **没有 Metal System Trace。** 这台 Mac 没装 Xcode（`xctrace` 不存在），第 3 步改用 Metal 命令缓冲注入（Venus）和按进程的宿主 GPU 时间（gfxstream）。三项判据（正确读回、客体驱动身份、随工作量变化的宿主 GPU 命令）都成立；按策略文档原文补录 Metal System Trace 要先装 Xcode。（12-15 注：这台 Mac 现在装了 Xcode 27.3。`xcode-select` 有意仍指向命令行工具，所以 `xcrun xctrace` 默认找不到，要加 `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer`。Metal System Trace 还没有录。）
- **没有 Monado 的帧率、眼对吞吐和输入延迟。** 离屏的倍数不能换算成 Monado 帧率：Monado 每帧还要跨进程共享、同步、上屏和读回，正是走不通的部分。DRM 租约、多图层、Vivian 取帧点和链路帧都被 M5.10.4 挡住，没有测。
- **要过 M5.10.4 需要改上游。** Venus：Mesa（宿主没有 dma-buf 时也开放外部内存，或给 Monado 另一条共享路径）、virglrenderer、MoltenVK。gfxstream：gfxstream 宿主的跨设备 ColorBuffer、Mesa 客体驱动的 OPAQUE_FD、MoltenVK 参数缓冲。另一条路是让 Monado 在单进程里合成（不跨进程共享交换链），要改 monado-pico。

下一步建议：把 M5.11（DFS 和 MR 的图像处理）按原计划独立推进，它不依赖客体 GPU；Venus 的维护代价较低（一个上游、补丁约 120 行，失败报错明确），如果继续 GPU 方向，优先在 Venus 上做 Mesa 侧的外部内存，并先用 gfxstream 会话写的跨设备共享探针 `vkext-probe` 验证。

## 第二轮（2026-12-13）：空间桌面整条走 Venus

目标改成打通 Linux 空间桌面的完整 GPU 渲染链路：psl-desktop → Monado → 双眼输出由 Apple GPU 渲染，Vivian 取帧点拿到正确画面。只做 Venus 路线。详细记录见 [gpu-venus.md 第 8 节](gpu-venus.md#8-第二轮空间桌面整条走-venus2026-12-13)。

**结论：渲染链路通了，画面在每一段都对；吞吐是 Lavapipe 的 4.6–4.8 倍，输入到画面的延迟约降到三分之一。displaytest 第一次按原来的采集判 FAIL（现场采集按“几秒一帧”设计，GPU 速度下 AP 侧截屏跟不上、故障注入落在段外）；改成按模型帧号定段、由模型在指定帧上施加故障以后，`--gpu venus` 的 window、lease、dpu 全部 PASS。限制：GPU 速度下 AP 侧只截到段内 3–4 帧，其余帧没有独立观察。日常运行和回归继续用 Lavapipe。**

| 验收项（按顺序） | 结果 | 证据 |
|---|---|---|
| 跨进程共享图像（Monado 的前提） | Mesa（+17/−1）和 virglrenderer（+140/−1）各一个补丁后，Venus 下两个进程共享 optimal 外部图像 4 种尺寸 × 8 帧全对；换回原包驱动明确报不支持 | `runs/20261213-060540-share-r2`、`-060702-share-stock-r2` |
| 单图层静态 / 窗口模式（desktop/ 自带的场景和判定器） | desktop-window PASS 80/0；Lavapipe 对照 80/0 | `desk/20261213-060941-desktop-window-venus` |
| DRM 租约 | desktop-lease PASS 81/0；Venus 的图像不能在租来的 fd 上直接扫描输出，固定走 dumb（每帧读回一次）；Lavapipe 对照 81/0 | `desk/20261213-061256-desktop-lease-venus` |
| 多图层 | 只在 desktop-window 的 3 个 quad 图层上看过画面；MR（Alpha 混合）没测：要 `desk-drag` 录制，displaytest 的 MR 用例还没有 Venus 描述（12-14 已补测：MR 窗口和租约多图层三类区域最大偏差 0，见下面“MR 在 Venus 上”） | — |
| Vivian 取帧点（`psl displaytest --gpu venus`） | GPU 核对 3 次都通过（Monado 和测试画面客户端只加载补丁版 Venus 驱动，设备 `Virtio-GPU Venus (Apple M4)`）；第一次（原来的采集）chain 的模型侧检查点全 PASS、整体 FAIL，见下；改采集以后 3 条全部 PASS，反向用例都检出 | 第一次：`20261213-113548-display`（window）、`-113905-display`（lease）、`-114224-display`（dpu）；改采集以后：`20261213-145009-display`（window）、`-145431-display`（lease）、`-132959-display`（dpu） |

**displaytest 为什么判 FAIL.** AP 侧是 3552×3840 的 screendump，约 1.7 秒一张；判据要求段内 8 个连续帧号每个都从截屏像素里解出来。Venus 下 Monado 在 TCG 里约 4.7 帧/秒，只截得到约八分之一。故障 hook 按截屏看到段首的时机发，这时模型已经过了几帧，所以 stale-replay、frame-dropped 有的没检出（eyes-swapped、model-disconnected 都检出了）。只放宽 AP 判据会让反向用例假通过，所以判据不变、如实记 FAIL（父会话 12-13 定）。以 `20261213-113548-display` 为准，GPU 速度下**有效**的：GPU 核对、rpc-display-on、model-continuity、正向的 panel-left / right / fresh / continuity / pairing、model-disconnected（整次运行不接取帧点）、refdec（判据有效，这次因 chain 没留帧没跑成）；**无效**的：ap-frames（要求每帧都被截到）、model-frames（拿近乎空的 AP 采样列表比）、stale-replay、frame-dropped 和 eyes-swapped（故障只打几帧，按截屏时机发，可能落在段外；eyes-swapped 这次 3 次都检出是碰巧）。

**之后改了采集（12-13，见 gpu-venus.md 8.5a）**：模型的 `eyes fault` 接受 `at=<帧号>`，到了那一帧自己施加；新增 `frame dump on|off`，段外的帧不落盘（GPU 速度下每帧都落盘几分钟就写满磁盘）。harness 按模型证据表的帧号定段，段延长到截屏至少采到 3 帧。ap-frames 只判截屏采到的帧（独立观察：像素可解、递增、在段内、摘要和模型收到的相同）；段内完整性只把截屏采到的帧当独立证据，模型帧号和运行时日志（AP 自报）之间的差只列出。原因是 Venus 下合成器会用后一帧盖掉还没上屏的帧，模型帧号本来就不连续，和链路丢帧分不开。改完以后 `--gpu venus` 的 window、lease、dpu 全部 PASS，反向用例都在该失败的检查点检出（记录号见 gpu-venus.md 8.5a）；默认路径的 6 个 displaytest 也重跑了（同上）。这套采样判据只用于 GPU 路线：`--gpu none` 时段的来历写 `ap_every_frame`，判据和原来一样严（段内每帧都要截到并解出帧号，AP 提交过的帧模型一个不能缺）。

**性能**（M5.11 的 `launch.py profile`，由 `simulator/gpu/venus/profile-gpu.py` 换 GPU 路线；同一 QEMU 二进制和内核，HVF 4 vCPU / 4 GB，3 轮交替；每次核对客体实际用的驱动，12 次都对）：

| 链路 | GPU | 左右眼 对/秒 | 输入到画面 P50 | QEMU 进程树 CPU | 宿主 GPU 时间 |
|---|---|---:|---:|---:|---:|
| bypass | Venus | 38.5（36.4–45.1） | 56 ms | 95% | 141 ms/秒 |
| bypass | Lavapipe | 8.31（8.28–8.35） | 208 ms | 359% | 0 |
| dpu | Venus | 33.6（31.9–34.1） | 67 ms | 99% | 145 ms/秒 |
| dpu | Lavapipe | 7.07（6.90–7.12） | 201 ms | 349% | 0 |

Monado 合成帧率和眼对吞吐的中位数相同（每个合成的帧模型都收下了；dpu Lavapipe 的合成帧率最小值是 6.89）。背景负载（QEMU 以外）119–229%。Venus 下每帧 GPU 执行只有 2–3.6 ms，时间花在 Venus 的同步往返和 virtio-gpu 2D 扫描输出的整帧 CPU 拷贝（约 55 MB 一帧）上。

**Metal 执行证据**：注入 mtltrace 的一次运行里，Apple M4 上每秒完成 256 个 Metal 命令缓冲（Monado 那一路 189 个/秒、GPU 忙 121.5 ms/秒），全部 completed；Lavapipe 臂的宿主 GPU 时间为 0。当时 Xcode 没装，没有 Metal System Trace（12-15 已装，仍没录，见上面的注）。

**这一轮新加的东西**：QEMU 第 6 个补丁（Venus-only 的 virtio-gpu-gl 控制台不报 GL 标志，否则取帧点挂不上）；客体包 `psl-gpu-venus`（Builder VM 编，两次构建逐字节相同，只装 `/usr/lib/psl-venus/` 和独立 ICD，日常 rootfs 不装）；`psl displaytest --gpu none|venus`（默认 none 不变，找不到 `-venus` 描述就报错，不回退，客体里核对设备、对不上判失败）和 6 个 `-venus` 后端描述；`build-vivian-qemu.py`（带 vivian-ep 的 Venus 版 QEMU，`--check` 对 overlay 和补丁）、`kernel-export.py`（内核变体的证据字段）、`profile-gpu.py`。

**没做的**：GPU 速度下 AP 侧每帧的独立观察（要比 screendump 快得多的扫描输出钩子）；租约 dumb 读回的计时；Metal System Trace。MR 和 MR 多图层在 12-14 补上，见下面的“MR 在 Venus 上”。

**复核（2026-12-13 晚，`03dd85c`）**：M5.9 之后阶段 B 的 emu 内核补了电源键驱动（`3536be1`），在最新代码上重跑 `--gpu venus`，第一次 5 个用例全部 SKIP：`kernel-export.py emu --check` 发现 Venus 内核变体的 config 和阶段 B 的 emu 不同。这是预期的保护，过期的内核不会被拿来跑。当时 Venus 的两个内核变体由 `kernel-emu-job.sh` 单独编译，不在 `psl build system` 里，所以阶段 B 的内核配置或模块树一变，就要手动重编这两个变体再导出。12-14 起这两个变体和 Venus 版 QEMU 是 `psl build system` 的 `venus-kernel-emu`、`venus-kernel-hmd`、`venus-qemu` 三步，输入变了才重编，不用再手动做（见 [gpu-venus.md](gpu-venus.md) 8.7 末尾）。重编、导出以后三条都通过：window 5/5（`20261214-035030-display`）、lease 5/5（`20261214-035511-display`）、dpu 9/9（`20261214-035936-display`，refdec 第 104 帧左右眼与模型的输出逐像素相同），SKIP 0，客体核对的设备都是 `Virtio-GPU Venus (Apple M4)`，反向用例都在该失败的检查点检出。

## MR 在 Venus 上（2026-12-14）

详细记录见 [gpu-venus.md 8.5b](gpu-venus.md)。

**结论：`psl displaytest --link mr --gpu venus` 的窗口和租约都是 14/14，MR 的眼对吞吐是 Lavapipe 的 2.8 倍。** 第一次跑两条都是 0/14：模型的时钟跟着帧号走，Venus 下约 5 秒就到了相机目录排好的第 22 帧断流，harness 还没准备好；MR 的现场采集也还是按“几秒一帧”设计的；相机录制只有 6 秒。改法是三个方案比较、三位评审打分以后定的：只改 harness，不改模型。GPU 路线用一份来回折返、延长到 900 秒的相机目录，断流排在第 490 帧、恢复在第 850 帧；MR 的每段按模型帧号定；svc-reset 等时钟不会再锚回断流段以后才发。`--gpu none` 的采集和判据不变。

| 项 | 结果 | 证据 |
|---|---|---|
| MR 窗口（`--link mr --gpu venus`） | 14/14：6 个现场用例、8 个重放用例；反向用例在 mr-transparent、mr-camera、mr-recovery 检出；多图层三类区域最大偏差 0 | `20261214-105149-display` |
| MR 租约（`--path lease`） | 14/14，同上 | `20261214-110950-display` |
| DPU 租约（`--link dpu --path lease --gpu venus`，12-15 补） | 9/9，禁用 Docker 下跑，Docker 调用 0 次；Venus 六格（Bypass、DPU、MR × 窗口、租约）至此全部通过 | `20261215-002434-display` |
| MR 吞吐（`profile-gpu.py --link mr`，3 轮交替） | Venus 10.37 对/秒、输入到画面 P50 194 ms、QEMU CPU 105%、宿主 GPU 66 ms/秒；Lavapipe 3.73 对/秒、520 ms、300% | `profile/20261214-06*-mr-m510-mr2-r*` |
| 默认路径不受影响 | 56 份已存的 MR 采集重判，结论和实际值不变；六条默认 displaytest 复跑见 gpu-venus.md 8.5c | — |

MR 在 Venus 下的瓶颈已经不在客体 GPU：Monado 合成中位数 11 ms，但双倍宽链路帧（7104×3840）经 virtio-gpu 2D 扫描输出整帧 CPU 拷贝，AP 输出要 91 ms（这个数不成立：Venus 的 GPU 时间戳不在客体时钟里。按同一个钟，从 Monado 开始画到模型收到约 17 ms，见 [gpu-venus.md](gpu-venus.md) 8.6 “AP 输出的分解”）；模型一侧每帧 77 ms（相机重投影 36、Alpha 混合 21、取帧拷贝 13）。交互模拟器的相机录制原来也只有 6 秒，Venus 下几秒就放完，之后模型计时里全是 display-off；启动器现在折返到 30 分钟。


**没有做的候选（12-14 记）：** 策略文档 §3 里可选的“DFS / MR 交给宿主 Metal 计算”没有做。M5.11 以后模型每帧只有 3–14 ms（[m511-results.md](m511-results.md) 第 10、11 节），已经不是瓶颈；剩下的大头当时以为在上屏（AP 输出），宿主 Metal 计算帮不上。（12-14 之后更正：AP 输出原来的数含时钟差。真正的代价是模型在 QEMU 主循环的全局锁里跑，客体每帧停住，MR 约 14 ms。M5.11 第五轮试了放开全局锁，没有可测出的提升。见 [gpu-venus.md](gpu-venus.md) 8.6 和 [m511-results.md](m511-results.md) 第 12 节。）
