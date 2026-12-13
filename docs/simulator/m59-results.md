# M5.9 结果：无 Docker 全量回归

2026-12-13 · Mac mini M4（10 核，16 GB），macOS 26.5.1，原生 QEMU 11.1.4 + HVF。验收条件见 [ROADMAP 的 M5.9 一节](../../ROADMAP.md) 和 [加速与测试策略](acceleration-and-testing.md) 的 L3 判定。

**结论：从干净检出开始，构建 14 步和回归 22 步都在禁用 Docker 的情况下通过，Docker 调用 0 次。** 第一轮有 13 步失败，原因都在仓库自身（缺一个构建步骤、两个测试依赖 Builder VM 里没有的内核功能、一处时序竞争），修好后复跑这 13 步，加上它们依赖的素材步骤，共 14 步全部通过。两轮之间改动过的代码还要在最终提交上补跑一次，见第 5 节。

## 1. 环境和方法

- **干净检出。** `tools/clean-checkout.py` 在 `~/psl-clean-m59/` 下新克隆一份仓库，构建目录也是新的，不借用主工作树的任何缓存或产物。固定输入（软件包缓存、Arch Linux ARM 基础包等按锁文件下载、校验的内容）照常从网络获取。
- **禁用 Docker。** 本机仍装着 Docker Desktop，没有卸载。`psl build system --no-docker` 和 `psl test all --no-docker` 在 PATH 最前面放一个 `docker` 替身：任何调用都记进 `docker-calls.log` 并返回失败。两轮构建和测试的记录都是 0 行。所以结论是"不需要 Docker"，不是"在没装 Docker 的机器上跑过"。
- **后端。** 构建在 Builder VM 里（`PSL_BUILD_BACKEND=builder`，Arch Linux ARM，内核 7.3.8）。设备虚拟机用阶段 B 定制的 `qemu-system-aarch64`（带 `vivian-ep`）。原生 QEMU 已经是本地默认后端，Docker 只作为 CI 的可选后端保留。
- **报告位置**（在干净树里，没有提交进仓库）：
  - 构建：`devtools/out/regress/20261212-*-build-system/`
  - 第一轮回归：`devtools/out/regress/20261212-221340-test-all/`
  - 复跑：`devtools/out/regress/20261213-012207-test-all/`
  - 每份报告都有 `summary.md`、`report.json`、各步日志和 `docker-calls.log`。

## 2. 构建

| 步骤 | 用时（秒） | 说明 |
|---|---|---|
| builder | 119 | 第一次 `psl builder init`：下载并配置 275 个包；之后启动约 6 秒 |
| vivian-qemu | 49 | macOS 原生构建带 vivian-ep 的 QEMU |
| stagea-kernel | 26 | |
| stagea-rootfs | 77 | |
| stagea-initramfs | 19 | |
| stageb-kernel-emu | 258 | |
| stageb-kernel-hmd | 252 | |
| stageb-display-tools | 9 | 复跑前新加的一步（见第 4 节） |
| compositor-kernel | 22 | |
| compositor-pkgs | 0 | 输入没变，直接用锁定的结果 |
| repo | 108 | |
| compositor-rootfs | 108 | |
| desktop-pkgs | 0 | 同 compositor-pkgs |
| desktop-rootfs | 71 | |
| simulator-guest | 10 | |

不算 Builder VM 初始化，全量构建 1001 秒，算上 `stageb-display-tools` 约 1010 秒。**增量编译**：改一处客体程序源码后再跑 `psl build system`，只重编 simulator-guest，约 9 秒，Docker 调用 0 次。干净树构建目录共约 40 GB，其中 Builder VM 的磁盘 12 GB。

## 3. 回归

第一轮在提交 `32147e1` 上跑，复跑在 `874619e` 上跑。"轮次"一列写的是这一步最后一次通过是在哪一轮。

| 步骤 | 结果 | 用时（秒） | 轮次 | 内容 |
|---|---|---|---|---|
| unit | 通过 | 128 | 复跑 | devtools 单元测试 |
| qtest | 通过 | 11 | 第一轮 | Vivian 模型 qtest（原生），含回放和相机模拟的独立自检 |
| stagea-verify | 通过 | 173 | 第一轮 | 阶段 A rootfs 验证：容器侧 78 项，另有 2 项在设备虚拟机里跑并通过 |
| stagea-tools | 通过 | 49 | 复跑 | psl-tool 单元测试 32/32，verity 设备测试在设备虚拟机里跑 |
| stagea-assets | 通过 | 316 | 复跑 | 阶段 A 的 QEMU 素材 |
| stagea-qemu | 通过 | 877 | 复跑 | 阶段 A 的 QEMU 场景 27/27，含 T22 安装中途断电 |
| compositor | 通过 | 5247 | 第一轮 | 合成器回归 19 步：窗口、DRM 租约、无显示、无补丁 |
| desktop | 通过 | 3542 | 第一轮 | 空间桌面回归 14 步，含窗口和 DRM 租约的录制回放、MR |
| selftest | 通过 | 470 | 第一轮 | `psl selftest` 21 步 |
| simtest | 通过 | 34 | 第一轮 | `psl simtest` 12 项（录制回放） |
| displaytest | 通过 | 558 | 复跑 | Bypass 窗口，含 4 种故障注入，5 个用例 |
| displaytest-lease | 通过 | 548 | 复跑 | Bypass DRM 租约，5 个用例 |
| displaytest-dpu | 通过 | 306 | 复跑 | DPU 窗口，8 个用例 |
| displaytest-dpu-lease | 通过 | 316 | 复跑 | DPU DRM 租约，8 个用例 |
| displaytest-mr | 通过 | 1239 | 复跑 | MR 窗口，14 个用例 |
| displaytest-mr-lease | 通过 | 1218 | 复跑 | MR DRM 租约，14 个用例 |
| sim-fast | 通过 | 83 | 第一轮 | 交互式模拟器快速模式自测，14 项 |
| sim-replay | 通过 | 76 | 第一轮 | 快速模式回放复核，4 项 |
| sim-full-bypass | 通过 | 59 | 复跑 | 完整模式 Bypass |
| sim-full-dpu | 通过 | 60 | 复跑 | 完整模式 DPU |
| sim-full-mr | 通过 | 60 | 复跑 | 完整模式 MR |
| sim-full-notap | 通过 | 38 | 复跑 | 模型不接取帧时，启动器提示面板无输出 |

**跳过项：报告上没有，实际漏了一项。** displaytest 各路径都报告 `SKIP 0，待接入 0`，但 DPU 两条路径里参考解码器对照没有跑，当时不计入任何状态，见第 5 节。stagea-verify 容器侧标为 DEFER 的 2 项（psl-update 全流程、erofs 与 ext4 逐文件一致）随后在设备虚拟机里跑过并通过，没有遗漏。

**启动、退出和重启。** 快速模式和完整模式的每一步都自己启动 QEMU，检查完后退出、释放资源。复跑里 4 个完整模式步骤接连启动了 4 次，第一轮里快速模式和回放各启动一次，每次都顺利进入空间桌面。会话内部的"退出后立即再启动"没有单独的检查项，靠这些连续启动来覆盖。

## 4. 第一轮的失败和修复

| 失败的步骤 | 原因 | 修复 |
|---|---|---|
| unit | 一项清单测试要求空目录出现在检出里，但 git 不保存空目录 | `7edb69d` |
| stagea-tools | verity 设备测试要用 EROFS，Builder VM 的内核没有；另外检查 5 在读不全伪造头时会误报通过 | 改到设备虚拟机里跑（`922a15c`）；`dd` 加 `iflag=fullblock`（`270e992`） |
| stagea-qemu（26/27） | T22 要在安装中途断电，HVF 下快慢不定，断电点有时落在安装结束之后 | 在安装流程里放一个固定的停顿点，看到标记 1 秒后再断电（`922a15c`） |
| displaytest ×6、sim-full ×4 | 用到阶段 B 的显示工具 `psl-vst-ap`，它只能经 Docker 构建，`psl build system` 也没有这一步，所以干净树里根本没有它 | 新增 `stageb-display-tools` 构建步骤，在 Builder VM 里编译（`874619e`） |

修复过程中顺带处理了：

- **`--collect` 和 vfetch 浪费空间。** 取回构建结果时用的是 APFS 克隆，`out/jobs/` 里的原件一直留着，删掉取回的副本也腾不出空间。改成在同一个卷上直接移动（`0fc72e1`）。
- **shellcheck 新增发现清零**，让 GitHub CI 重新变绿（`270e992`、`679e4db`）。其中修掉了 `b10k-build.sh` 和 `b11-hmd-build.sh` 里 `docker ps | grep -qx` 判断的一个真实缺陷。

## 5. 还没覆盖的

- **DPU 的参考解码器对照在两轮里都没有跑。** displaytest 的 DPU 路径会把同一帧交给阶段 B 的宿主侧参考解码器（另一份独立实现）再解一遍，和模型的输出逐像素比较。干净树里这个解码器根本没有构建：它只有经 Docker 的构建脚本，`psl build system` 里也没有这一步。所以 displaytest-dpu 和 displaytest-dpu-lease 的记录里只写了一行"参考解码器没有跑"，这一项既不算通过也不算跳过，回归照样报通过。这是这份报告第一版漏掉的。M5.11 在主构建树里复跑时又暴露出另一面：那里留着一份 Docker 时代的动态链接版本，在设备虚拟机里跑不起来，错误说明把宿主的绝对路径带进了证据记录，记录被拒收。修复（未提交，随最终提交一起验证）：解码器改在 Builder VM 里静态构建，加成系统构建的 `stageb-dfs-decoder` 一步（24 秒，图案自测 12/12、解码器自测 96/96）；错误说明只留文件名；displaytest 把参考解码器对照单列成 `refdec` 一项，没跑算跳过，对不上算失败。最终提交上的补跑要把 DPU 的两条 displaytest 也算进去。
- **两轮的代码不完全相同。** 只在第一轮通过的 8 步（qtest、stagea-verify、compositor、desktop、selftest、simtest、sim-fast、sim-replay）用的是 `32147e1`。到 `874619e` 之间有 60 个文件改动，大多是 shellcheck 的写法调整，但也碰到了合成器和桌面包里的脚本、rootfs 构建脚本和测试脚本。要在最终提交上重建，再把这 8 步跑一次，M5.9 才算在单一提交上闭环。这一轮要等 M5.11 的性能测量结束再跑，免得两边互相拖慢。
- **本机装着 Docker。** 只靠 PATH 替身禁用，没有在卸载了 Docker 的机器上验证。
- **只跑了 CPU 软件渲染。** GPU（M5.10）成为默认后端之前，要按策略文档再跑一次含 GPU 的全量对照。

## 6. 资源和性能

宿主资源（取自这一步最后通过那一轮的 `summary.md`）：

| 步骤 | QEMU 内存峰值（MB） | 子进程 CPU（秒） |
|---|---|---|
| compositor | 8455 | 15120 |
| desktop | 6018 | 10122 |
| stagea-assets | 7676 | 4 |
| displaytest-mr | 2555 | 189 |
| sim-full-mr | 3087 | 192 |

回归里最大的单步内存是 compositor 的 8.5 GB，16 GB 的 Mac 能顺序跑完。全量回归两轮共用时约 4.7 小时，其中 compositor 和 desktop 占一半以上。

**快速模式**（`sim-fast`，6 vCPU / 6144 MB，1280×720 窗口）：

- 启动到空间桌面就绪 22.0 秒。
- psl-spaced 每秒提交 71.6 帧，Monado 实际合成 12.0 帧/秒（3552×3840 链路帧，软件渲染）。
- 输入桥应用鼠标位移到桌面帧拿到新位姿 0.0077 秒（客体时钟）。
- 按住 W 走 1.21 米/秒。

**完整模式**（复跑的 sim-full，6 vCPU，HVF，无窗口）：

| 链路 | 启动到桌面（秒） | Monado 合成（帧/秒） | 左右眼输出（对/秒） | 20 秒内丢帧 | 输入到合成帧（客体，秒） | 宿主注入到看见（秒） |
|---|---|---|---|---|---|---|
| Bypass（72 Hz） | 14.7 | 9.90 | 9.89 | 0 / 197 | 0.035 | 0.173 |
| DPU（90 Hz） | 15.6 | 7.62 | 7.60 | 0 / 152 | 0.108 | 0.283 |
| MR（72 Hz） | 14.5 | 3.96 | 3.95 | 0 / 80 | 0.182 | 0.497 |

[M4 的 Mac 实测](../../simulator/interactive/README.md) 里，完整 DPU 模式每秒合成约 0.84 帧、输出约 0.79 对。这次是 7.6 帧/秒。两次的测法和那之后的代码改动都不同，这里不做归因，也不算这次验收的优化成果。M5.11 会在同一台 Mac 上用固定的录制、vCPU 和内存测基线和优化后的数字（[m511-results.md](m511-results.md)）。
