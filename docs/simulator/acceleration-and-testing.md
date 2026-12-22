# 模拟器 GPU 加速与回归测试策略

2026-12-12 · 适用范围为 Apple Silicon Mac 上的 PICO Space Simulator。对应 [M5.8–M5.11](../../ROADMAP.md)。本文区分已有能力、实测数据和待验证方案。真机 Adreno 驱动另见 [GPU 接口分析](../../compositor/docs/04-gpu-interfaces.md)。

> **现状（2026-12-15）：** M5.8、M5.9 已完成，本地默认的构建和回归不用 Docker（[M5.9 结果](m59-results.md)、[M5.8 对照](m58-comparison.md)）。M5.10 作为研究里程碑完成：Venus 路线把 Monado 的合成放到 Apple GPU 上，`--gpu venus` 的六格 displaytest 都通过。Venus 要显式选用，默认仍是 Lavapipe（[M5.10 结果](gpu-m510-results.md)）。M5.11 做了五轮，macOS 27.3 上 Venus 的 Bypass 约 71、DPU 约 60、MR 约 28 对/秒（[M5.11 结果](m511-results.md) 第 12 节）。M5.12 的 macOS 应用见 [PSLSim](../../simulator/macos-app/README.md)，启动器的约定见 [前端控制接口](gui-control.md)。界面在 2026-12-17 实际点过一遍，几项键鼠释放没实测，M5.12 完成。第 1、3、4 节是 12-12 定的计划，留作记录。

## 1. 现在做什么

**立即启动 M5.10 可行性研究，同时收尾 M5.8。** 保留可复现的 CPU 基线，把耗时的整套回归集中到稳定候选版本。每次实验仍运行能判定这次改动是否正确的最小测试。

| 工作 | 现在可以做 | 何时扩大测试范围 |
|---|---|---|
| M5.8 构建迁移 | 修复无 Docker 构建及记录问题，用固定输入复现单个包 | 工具链、内核和镜像稳定后，在独立目录跑 M5.9 |
| M5.10 GPU 研究 | 核对后端能力，跑离屏 Vulkan 样例，证明 Apple GPU 执行了客体工作 | 证据成立后接入 Monado，再跑空间桌面 |
| M5.11 图像处理 | 现在就测量分段耗时、修复采样瓶颈、减少多余拷贝 | 每次只替换一段，分别复测 DFS、MR 和故障恢复 |
| M5.9 独立验收 | 保留 CPU 路径、测试命令、输入摘要和已知失败 | 构建迁移完成即可跑，不等待 GPU。GPU 成为默认后端前再跑一次含 GPU 的全量对照 |

把 GPU 实验放在单独的构建根和显式选用的配置中。失败时保留失败报告，日常桌面仍能切回 Lavapipe。严禁让自动回退的 CPU 结果计入 GPU 验收。

## 2. 基线与耗时来源

[交互模式实测](../../simulator/interactive/README.md)使用 Mac mini M4、16 GB 内存、6 个虚拟 CPU 和 HVF。下表为已有记录，复测要记录具体版本。窗口刷新、桌面提交、合成完成和双眼输出是四个不同指标。

| 模式 | 图像尺寸 | Monado 合成帧/秒 | 完整左右眼对/秒 |
|---|---|---:|---:|
| Fast | 1280×720 预览，内部仍有高分辨率合成 | 12.0 | 未测 |
| Full Bypass | 3552×3840 | 4.2 | 4.1 |
| Full DPU | 4160×2176，DFS 展开后每眼 3552×3840 | 0.84 | 0.79 |
| Full MR | 7104×3840，含 Alpha | 4.2 | 4.2 |

M5.11 的分段计时（`psl simulator profile`，4 vCPU / 4 GB，2026-12-13，见 [M5.11 结果](m511-results.md)）：Monado 在 Lavapipe 上的 GPU 执行占帧间隔的 85% 以上（Bypass 约 103 ms、DPU 约 119 ms、MR 约 182 ms），模型合计 11–86 ms/帧；DPU 的 DFS 编码单独约 51 ms/帧。模型侧复用分区表、去掉旧帧副本之后，DPU 从 6.59 升到 6.91 帧/秒，Bypass 和 MR 的变化在波动以内。上表是 6 vCPU 的旧记录，和这组数字不能直接比。

Fast 的桌面提交约 71.6 帧/秒。只缩小预览窗口无法消除内部合成开销。60 FPS 快速预览和 72/90 Hz 链路节拍可作为长期目标，先用实测结果判断可达性。

历史合成器回归 19 步用时 4,988 秒，其中 MR 单图层窗口、租约和多图层窗口、租约分别用时 599、598、1,362、924 秒，合计 **3,483 秒，约占 70%**。对应本地构建根下 `work/compositor/logs/run-all.summary`。这些数字包含启动、等待、截图和判定。先分开计时，不能直接把 58 分钟全部归因于渲染。一次完整运行后归档汇总，避免被下一轮覆盖。

## 3. GPU 路线与第一轮实验

HVF 加速客体 CPU。Linux 客体的 Vulkan 工作当前主要由 Lavapipe 软件执行。需要分别验证虚拟 GPU、宿主图形后端和面板取帧三个环节。

| 候选方案 | 应先验证的条件 | 失败时仍可交付的结果 |
|---|---|---|
| Mesa Venus → virglrenderer → 宿主 Vulkan → MoltenVK → Metal | macOS 能否构建后端、暴露 Venus、共享内存、导入资源并同步栅栏 | 记录第一个缺失的接口、复现程序和版本，避免直接移植整套桌面 |
| rutabaga → gfxstream Vulkan → 宿主图形后端 | 在同一 Mac 上检查构建、客体驱动、内存映射和同步，再跑同一离屏样例 | 按相同的正确性、性能和维护成本与 Venus 比较 |
| 宿主 Metal 单独处理 DFS 或 MR | CPU→GPU 上传、读回和同步后仍有净收益 | 可独立加速面板处理，结论只覆盖该阶段，客体 Monado 仍可能用 CPU |

宿主 Metal 处理 DFS / MR 这一项没有做。M5.11 以后模型每帧只有 3–14 ms，已经不是瓶颈，见 [M5.10 结果](gpu-m510-results.md) 末尾。

上游依据：[QEMU virtio-gpu](https://www.qemu.org/docs/master/system/devices/virtio/virtio-gpu.html) 说明 Venus 需要对应的加速设备、host blob 和能力集，同时列出 rutabaga/gfxstream 路径。[Mesa Venus](https://docs.mesa3d.org/drivers/venus.html) 给出了 Linux、Android 的宿主驱动要求及映射限制。[MoltenVK](https://github.com/KhronosGroup/MoltenVK) 将 Vulkan 的一部分能力映射到 Metal。三者在本项目 macOS 环境中的端到端兼容性，12-12 时**待验证**。之后的结果：Venus 打了 QEMU、virglrenderer、Mesa 的补丁以后接通了（[gpu-venus.md](gpu-venus.md) 第 1、8 节）。gfxstream 停在跨进程共享图像（[gpu-gfxstream.md](gpu-gfxstream.md) 第 4 节）。仅在可信客体上进行加速实验。

### M5.10.1 本机能力检查

在仓库根执行。只读检查不启动虚拟机。

```bash
build="${PSL_BUILD_DIR:-$PWD/../pico-space-linux-build.nosync}"
for q in "$(command -v qemu-system-aarch64)" "$build/work/stageb-qemu/out/macos/qemu-system-aarch64"; do
  test -x "$q" || { echo "缺少 QEMU $q" >&2; continue; }
  echo "$q"
  "$q" --version
  "$q" -device help 2>&1 | grep -E 'virtio-gpu|virtio-vga'
  "$q" -device virtio-gpu-pci,help 2>&1 | grep -Ei 'venus|blob|virgl|hostmem'
done
```

2026-12-12 在本机检查 Homebrew 和 Vivian 定制版 QEMU 11.1.4，两者都列出 `virtio-gpu-device` 和 `virtio-gpu-pci`，有 `blob`、`hostmem` 属性，未列出加速设备或 `venus` 选项。下一步先做最小宿主后端构建探针。不要直接给现有二进制追加 `venus=true`。（之后：Venus 的宿主后端和带 `venus` 的 QEMU 都建好了，由 `psl build system` 的 `venus-host`、`venus-qemu` 两步维护，见 [gpu-venus.md](gpu-venus.md) 8.7。Venus 版 QEMU 是另一个二进制。12-15 用上面的命令复查阶段 B 的 QEMU，结果不变：只有 `blob`、`hostmem`，没有 `venus`。）

### M5.10.2–M5.10.5 执行顺序与退出条件

1. **客体最小样例**。记录内核、Mesa、宿主后端版本和 Vulkan 设备、队列、扩展。先在无窗口客体运行固定输入的整数计算，再渲染 256×256 离屏色块，读回与 CPU 参考结果比较。加入非零偏移、重复提交和同步栅栏，排查映射与旧帧问题。
2. **证明工作落在 Apple GPU**。关闭预览，用固定时段交替执行空闲、计算和渲染，保存宿主 Metal System Trace 与客体提交序列。强制 Lavapipe 再做对照。必须同时有正确读回、客体驱动身份和随工作量变化的对应宿主 GPU 命令。仅凭设备名、Cocoa 窗口流畅度或系统 GPU 占用不判通过。
3. **接入 Monado**。从单层静态图开始，验证交换链、同步、窗口呈现，再测 DRM Lease 和多图层。确认 Vivian 取帧点仍能读到对应帧；若只能通过 CPU 读回获取，单独记录读回耗时。窗口通过不代表租约通过。
4. **比较方案**。在相同分辨率和输入下比较延迟、完整眼对吞吐、正确性、CPU/内存占用与维护代价。若缺关键接口、输出错误或传输抵消收益，暂停该路径，记录阻塞点，优先做 M5.11 的独立优化。

## 4. M5.11 与采样提速

**先改采样，再决定哪些测试切换 HVF。** [原生模拟器排查](../../devtools/docs/native-emu.md)记录，3552×3840 宿主截图约需 1 秒，HVF 下客体每秒出 3–4 帧，连续 8 帧的场景可能只采到 2 个有效帧号。TCG 下同一测试约 8 秒一帧。提高 GPU 吞吐后，轮询更容易漏帧。

拟议改造（12-12 的计划。状态，12-15：没有按原样做。GPU 速度下改成按模型帧号定段、由模型在指定帧上施加故障、段外不落盘，见 [gpu-venus.md](gpu-venus.md) 8.5a、8.5b。带序号的帧快照和确认机制没有做，所以 Venus 下 AP 侧截屏只采到段内 3–4 帧）：

1. 在 AP 扫描输出完成处发布带序号的不可变帧快照，模型输入和左右眼输出继续各自采证。保留像素中的帧号和眼别检查，禁止从模型输出反推 AP 的预期值。
2. 正确性模式用有界缓冲及确认机制，拿到完整画面后再推进；超时给出最后帧号和所在环节。性能模式不等待截图，统计队列溢出、采集漏帧、模型丢帧和左右眼不配对。两种模式分开报告。
3. 日常抽取帧号、小块图像及摘要，关键帧、首个异常和里程碑验收保留完整画面。低分辨率必须降低实际渲染目标，并使用合法的 DFS 分区和元数据布局。原始尺寸和边界用例不可省略。
4. 同一录制在 TCG 和 HVF 下验证 8 个连续不同帧、双眼配对和四种故障（断开、重放、丢帧、交换眼序）。比较故障首次命中的检查点。达到等价后只迁移已验证场景，保留确定性 TCG 回归。

**按实测耗时优化图像处理**。分别标记应用提交、Monado 合成、DFS 编码、AP 输出、Vivian 解码、相机重投影、Alpha 混合和面板完成。先尝试复用缓冲、缓存不变的分区表和减少整帧复制。再按热点试验 SIMD、分块并行或 Metal。动态注视点改变时必须使缓存失效。对照 M2 中心、边缘和分区边界误差，保留 M3 多图层、相机断流恢复、色彩和反向用例。（结果见 [m511-results.md](m511-results.md)：做了五轮，输出逐字节不变。包括分区表缓存、缓冲交换、相机和混合查表、整台设备按行并行、目录相机按内容复用平面。第五轮放开全局锁（`frame-unlock`）没有可测出的提升，默认关。）

## 5. 分级测试和改动选择

下表是调度建议，时间为优化目标。现有入口见 [regress.py](../../devtools/psl/regress.py)。以下命令从仓库根运行，需要相应构建产物。L0–L3 是工作约定，没有新增命令行参数。

| 级别 | 何时运行 | 内容与时间目标 |
|---|---|---|
| L0 | 每次修改 | 只跑相关单测、固定向量和离线回放，目标 30 秒内 |
| L1 | 提交前 | 模型基础检查及快速启动，目标 3–5 分钟 |
| L2 | 模块集成 | 受影响的一条完整路径及对应反向用例，目标 10–30 分钟。超出时拆分记录 |
| L3 | 稳定候选、合入默认后端、发布前 | 干净构建、全量回归及专项矩阵。预留数小时，依据分项报告调整 |

```bash
# L0 示例：只验证帧标记
(cd devtools && python3 -m unittest discover -s tests/unit -p 'test_framemark.py')

# L1 示例：无 Docker 的模型与快速模式检查
tools/workspace.py psl test all --only qtest,sim-fast --no-docker

# L2 示例：根据改动选一条或多条，专项命令本身不证明无 Docker
tools/workspace.py psl displaytest --link dpu --case chain
tools/workspace.py psl displaytest --link mr --path lease --case multi-layer
tools/workspace.py psl test all --only sim-full-bypass,sim-full-notap --no-docker
```

| 改动范围 | 最低建议覆盖 |
|---|---|
| 启动器、键鼠、录制 | Fast 启动、输入与回放，检查退出后资源释放 |
| 桌面的界面（外壳、面板、规则） | `desktop/tests/shell/run.sh`，`STEPS="pkgs container-parts" tools/workspace.py run desktop/run-all.sh`（容器里测的是构建好的软件包，所以先构建），再用调试模式看一眼 |
| GPU 后端、Monado、交换链 | 离屏样例、单层和多层、window 与 lease，强制 CPU 对照 |
| Vivian、采集或判定逻辑 | qtest、模型断开、旧帧、错眼和丢帧。修改判定器时重放一份已知失败记录 |
| DFS、元数据 | 非中心注视点、损坏字段、错分区、双眼重建和边界误差 |
| 相机、MR、色彩 | 同屏、多层、透明度、断流、刷新率、服务恢复及屏端校正 |
| 构建器、锁文件、内核或公共接口 | 重建下游受影响产物，选择相关启动和设备用例；范围不明确时扩大到 L3 |

`--quick` 当前包含 unit、qtest、sim-fast、sim-debug、sim-replay、sim-full-bypass、sim-full-notap 和 macos-app（macOS 应用的 swift test 和替身端到端），比上面的 L1 更广。应用的核心对真 QEMU 的端到端是 sim-app-fast、sim-app-debug 和 sim-app-full-bypass，不在 `--quick` 里，改了启动器的 `--gui` 部分或应用时跑。用 `--list` 查看步骤。先按模块筛选，交互回放前准备录制。缓存以源码、锁文件、工具链、配置及输入摘要为键。只复用只读基础镜像和可验证产物。并行任务分开使用构建根、写入层、端口与日志；同一 GPU 的性能测试串行运行。发生内存交换或磁盘不足时降低并发。

`psl build system` 里用到 Builder VM 的步骤共用一次开机：第一个这样的步骤之前开机，全部跑完再关机。虚拟机在这之前就开着的，沿用，结束时也不关。各步骤自己的 `psl builder job --start` 和 `sdk-run` 遇到已经在运行的虚拟机，直接用，用完不关，所以构建内容不变。`--vm-per-step` 恢复每步各自开关机。内核构建固定了版本串里的构建计数（`KBUILD_BUILD_VERSION=1`），同样的输入得到逐字节相同的 Image。

`--gpu venus` 要的五样东西也在 `psl build system` 里，排在最后：宿主后端（`venus-host`，virglrenderer + MoltenVK）、Venus 版 QEMU（`venus-qemu`）、客体驱动和 `psl-gpu-venus` 包（`venus-guest-mesa`，Builder VM）、两个内核变体（`venus-kernel-emu`、`venus-kernel-hmd`）。每一步先核对输入，没变就不构建、不开虚拟机：只跑这五步时都记为“已是最新”，共约 3–6 秒；完整构建时阶段 B 每次重写自己的导出目录，两个内核步骤在宿主上重写一次导出文件（不到 1 秒）。宿主后端和客体驱动的外部输入（Homebrew 的 MoltenVK、vulkan-loader 等，virglrenderer 和 venus-protocol 的提交，Mesa 压缩包，Python wheel）固定在 `simulator/gpu/venus/host.lock`，本机不符时拒绝构建（没设 `PSL_VENUS=1`、只因为以前建过宿主后端而选上的机器上记为跳过并列出不符的项，不让默认构建变红）。只在选用了 Venus 的 Mac 上跑：设了 `PSL_VENUS=1`，或者 `WORK/gpu/venus/prefix` 已经存在；`PSL_VENUS=0` 一律跳过，别的机器也跳过。见 [gpu-venus.md](gpu-venus.md) 8.7。

### L3 与 M5.9 的独立判定

用已提交的候选版本，从仓库根执行以下示例。目标目录应未被占用。工具只携带列出的固定输入，未提交的改动不进入候选版本。

```bash
dest="$HOME/psl-clean-$(date +%Y%m%d-%H%M%S)"
python3 tools/clean-checkout.py "$dest" --rev HEAD &&
(
  cd "$dest/repo" || exit 1
  export PSL_BUILD_DIR="$dest/build"
  tools/workspace.py psl build system --no-docker &&
  tools/workspace.py psl test all --no-docker --keep-going
)
```

核对 `inputs.json`、构建记录和构建根下 `work/devtools/out/regress/<运行编号>/` 的 `report.json`、`summary.md`、`docker-calls.log`。逐项登记失败和跳过。仅部分通过或跳过不能判定全量完成。禁用 Docker 的运行记录还需与未安装 Docker 环境中的冷启动结果区分。现有全量入口（`psl test all`）跑默认 GPU 路线的六条 displaytest（Bypass、DPU、MR × window、lease），不跑 `--gpu venus`，也不跑 `--link mr-dpu`。所选 GPU 后端的专项矩阵另跑，分别归档。

## 6. 性能报告与合入决策

- 固定提交、机器、QEMU 版本、加速器、虚拟 CPU、内存、驱动、链路、分辨率、录制摘要和采样设置。预热后交替跑 CPU 与候选路径至少 3 轮，每轮建议收集至少 120 对完整眼帧。样本不足时报告实际数量和原因。
- 记录构建、启动、等帧、复制、判定和清理耗时。以完整且不重复的眼对数除以测量时长计算眼对吞吐。输入延迟按同一时钟的输入事件到首次可见更新计算，报中位数和 P95。跨主客体时钟未经对齐时只分段报告；只采到两次截图时给时间区间。
- 先确认画面和故障检测正确，再比较性能。收益低于重复运行波动、延迟恶化或只能在低分辨率通过时，保留实验开关。提交报告时区分已验证、未验证和阻塞，记录回退办法。

| 提交 / 后端 | 链路 / 尺寸 | 样本数 | 合成 FPS / 眼对每秒 | 输入延迟 P50 / P95 | 采集漏帧 / 面板丢帧 | 正确性与首个失败点 | 结论 |
|---|---|---:|---|---|---|---|---|
| Lavapipe（12-13） | Bypass 3552×3840 | 3 轮 × 约 500 对，输入 30 次 | 8.31 对/秒 | 208 / 256 ms | 0 / 0 | 通过 | 基线 |
| Venus（12-13，M5.10） | Bypass 3552×3840 | 3 轮 × 约 2300 对，输入 30 次 | 38.5 对/秒 | 56 / 64 ms | 0 / 0 | displaytest 窗口 / 租约通过 | 4.6 倍 |
| Venus（`a187dec`，M5.11 第三轮） | Bypass 3552×3840 | 3 轮 × 约 3100 对，输入 30 次 | 56.6 对/秒 | 30 / 41 ms | 0 / 0 | 通过 | 再快约 35% |
| Lavapipe（12-13） | DPU 4160×2176 → 3552×3840 | 3 轮 × 约 420 对，输入 30 次 | 7.07 对/秒 | 201 / 252 ms | 0 / 0 | 通过 | 基线 |
| Venus（12-13，M5.10） | DPU 同上 | 3 轮 × 约 2000 对，输入 30 次 | 33.6 对/秒 | 67 / 77 ms | 0 / 0 | displaytest 窗口 / 租约通过 | 4.8 倍 |
| Venus（`a187dec`，M5.11 第三轮） | DPU 同上 | 3 轮 × 约 3100 对，输入 30 次 | 56.0 对/秒 | 39 / 54 ms | 0 / 0 | 通过 | 再快约 60% |
| Lavapipe（12-14） | MR 7104×3840 | 3 轮 × 约 220 对，输入 30 次 | 3.73 对/秒 | 520 / 546 ms | 0 / 0 | 通过 | 基线 |
| Venus（12-14，M5.10） | MR 7104×3840 | 3 轮 × 约 620 对，输入 30 次 | 10.37 对/秒 | 194 / 289 ms | 0 / 0 | displaytest 窗口 / 租约通过 | 2.8 倍 |
| Venus（`4f5fb91`，M5.11 第四轮） | MR 7104×3840 | 3 轮 × 约 1800 对，输入 30 次 | 29.7 对/秒 | 70 / 96 ms | 0 / 0 | 通过 | 再快约 2.9 倍 |
| Venus（`069fdf4`，M5.11 第五轮，frame-unlock 关，macOS 27.3） | Bypass / DPU / MR | 每条 3 轮，每轮约 60 秒，输入 30 次 | 71.1 / 60.9 / 27.9 对/秒 | 26 / 34、38 / 50、70 / 91 ms | 0 / 0 | 通过（第 12 节） | 系统升级后测的，和上面几行不直接比 |

表中各格是 3 轮的中位数；P50 / P95 每轮只有 10 次输入注入，样本少。都是窗口路径的完整模式（`launch.py profile`，经 `profile-gpu.py`）；租约路径只核对了正确性，没有测性能。“采集漏帧 / 面板丢帧”是合成了模型没收下的帧数和收下了没有两只眼的帧数。数据来源：[gpu-venus.md](gpu-venus.md) 8.6、[m511-results.md](m511-results.md) 第 10、11、12 节。结论：Venus 作为显式选用的后端保留；默认后端仍是 Lavapipe（理由见 [ROADMAP](../../ROADMAP.md) 的 M5.10 状态）。
