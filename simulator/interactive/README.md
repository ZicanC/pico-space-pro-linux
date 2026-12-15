# 交互式模拟器（M5.5 快速模式、M5.6 完整模式）

在 Mac 上一条命令启动 Linux 空间桌面，开一个窗口，用鼠标键盘控制视角和窗口。对应[路线图](../../ROADMAP.md)的 M5.5 和 M5.6。

> **现状（2026-12-15）：** 宿主已升到 macOS 27.3。`start`、`smoke` 的客体渲染仍是 Lavapipe，启动器没有 Venus 开关。Apple GPU（M5.10 的 Venus 路线）只在 `simulator/gpu/venus/profile-gpu.py --gpu venus` 和 `psl displaytest --gpu venus` 里用。M5.11 做了五轮模型优化，第五轮时 Venus 上双眼帧对每秒 bypass 约 71、dpu 约 60、mr 约 28（`profile`，4 个 vCPU；[M5.11 结果](../../docs/simulator/m511-results.md) 第 12 节）。图形前端 PSLSim（M5.12）见 [macos-app](../macos-app/README.md)，还没有真人点过界面。
>
> **状态（2026-12-12）：快速模式和完整模式都能用，验收的四步在这台 Mac（Apple M4，10 核，16 GB，macOS 26.5.1）上做了。** 等级是合成测试：输入、位姿、注视都是模拟器自己的构造，不是原厂机制。窗口里的抓取和释放鼠标（Cocoa）只有 QEMU 自己的行为，自测都是无窗口的（输入经 QMP 注入）。

## 用法

```bash
tools/workspace.py psl simulator start
```

```bash
tools/workspace.py psl simulator start --mode full --link bypass
```

也可以不经 `psl`：`tools/workspace.py run simulator/interactive/launch.py start …`。

| 子命令 | 作用 |
|---|---|
| `start [--mode fast\|full] [--link bypass\|dpu\|mr] [--no-tap] [--display cocoa\|none] [--size 1280x720] [--smp 6] [--mem 6144] [--accel hvf\|tcg] [--frame-hash] [--frame-dump N] [--ready-timeout 600] [--gui [--fake --out 目录]]` | 开窗口进入空间桌面。关窗口或在终端按 Ctrl+C 结束：客体关机，QEMU 退出，可以马上再启动 |
| `smoke [--mode …] [--link …] [--no-tap] [--seconds 20]` | 无窗口自测：启动，经 QMP 注入鼠标键盘，量启动用时、帧率、延迟、丢帧。报告在构建副本的 `simulator/out/interactive/smoke*/report.json` |
| `profile --link bypass\|dpu\|mr [--smp 4] [--mem 4096] [--seconds 60] [--min-pairs 120] [--max-seconds 600] [--warmup 20] [--inputs 10] [--input-dx 150] [--env K=V] [--prop K=V] [--qemu 路径] [--tag 名字]` | 完整模式的分段计时（M5.11）：无窗口启动，打开模型的 `frame-timing` 和 Monado 的指标文件，预热后在稳态窗口里量各段耗时、帧率、丢帧，再注入几次鼠标位移量输入到画面的延迟。每次一个目录 `simulator/out/interactive/profile/<时间>-<链路>[-名字]/`（不覆盖），里面有原始记录和 `report.md`；`segtiming.py <目录>` 可以从原始记录重算报告。`--qemu` 换一份 Vivian QEMU 做对照。方法和结果见 [M5.11 结果](../../docs/simulator/m511-results.md) |
| `replay [目录] [--display cocoa\|none] [--speed 1] [--tolerance 0.05]` | 重新启动，按原来的时间把一次会话的输入经 QMP 再注入一遍，比较输入事件、窗口位置、头的位置和终端里打出的文字。默认用最近一次会话 |
| `prepare` | 只编译客体程序 |

同一时间只能跑一个：每个子命令都先拿锁 `simulator/out/interactive/.session.lock`，被别的任务占着时打印占用者的进程号和命令，退出码 4。

`--size` 会先检查：快速模式每边 320–4096；完整模式（预览窗口）每边 64–4096，宽度取偶数。不对就报错退出，不再出 Python 的报错堆栈。已知问题（2026-12-15 发现，未修）：快速模式用 QEMU 窗口（`--display cocoa`，默认）时，客体桌面是 640×480，`--size` 不起作用；`--display none` 时是 `--size`。这是在 `start --gui` 下截图实测的；不带 `--gui` 的 `start` 给 QEMU 的参数完全一样，应该也是这样，但没有实测。推测是 Cocoa 窗口最初的大小传给了客体，没有查实。`start` 在构建和启动过程中也能用 Ctrl+C 停下，不用等到就绪。

`start --gui` 给前端（M5.12 的 macOS 应用）用：写 `session.json` 和 `live.json`，开一个控制套接字，标准输入关闭就停止，出错时有单独的退出码。`start --gui --fake --out 目录` 是不启动 QEMU 的替身，测前端用。约定见 [前端控制接口](../../docs/simulator/gui-control.md)。不带 `--gui` 时 `start` 的行为不变。

图形前端是 macOS 应用 PSLSim：`tools/workspace.py psl simulator app --open`，说明见 [PSLSim](../macos-app/README.md)。它对真 QEMU 的端到端检查、开销对照和要真人点一遍的步骤也在那里。

每次 `start`、`smoke`、`replay` 结束时，会话的输入（客体里输入桥看到的每个键鼠事件）和结束时的窗口表存到 `simulator/out/interactive/recordings/<时间>-<命令>/`，`recordings/latest` 指向最近一次。

前提：

- 快速模式：Homebrew 的原生 QEMU（`brew install qemu`，实测 11.1.4，带 HVF 和 Cocoa）。
- 完整模式：macOS 版的阶段 B QEMU（带 Vivian 模型 `vivian-ep`），由 [`stages/stageB/qemu/build-qemu-macos.py`](../../stages/stageB/qemu/build-qemu-macos.py) 构建；启动器发现它不是最新的会先构建（增量约一分钟）。见 [macOS 版 Vivian QEMU](../../stages/stageB/docs/m56-macos-qemu.md)。
- 构建副本里已有的产物，都只读，磁盘用 `snapshot=on` 打开：
  - 空间桌面的测试镜像 `desktop/out/rootfs/psl-desktop-rootfs-aarch64.ext4`（浏览器、终端、文件管理器）
  - `stageA/out/initramfs/psl-initramfs.cpio.lz4`
  - 快速模式：合成器测试内核 `compositor/out/kernel/Image`
  - 完整模式：阶段 B 的内核和模块树 `stageb-qemu/out/export/emu[-hmd]/`、开屏工具 `stageb-qemu/out/b12/bin/psl-vst-ap`；MR 还要模拟器渲染的相机目录 `simulator/out/camera`
- 客体程序（copro-sim、垫片、输入桥）源码改了之后在 Builder VM 里编译（[`build-guest.sh`](build-guest.sh)，经 `psl builder job`，约 9 秒含虚拟机启动和关机；源码没变就用缓存）。要先 `psl builder init` 过一次。设 `PSL_GUEST_BUILD=docker` 时用原来的 `monado-pico-build` 容器。

### 窗口里的操作

| 按键 | 作用 |
|---|---|
| 在窗口里点一下 | QEMU 抓住鼠标 |
| Ctrl+Option+G | 把鼠标还给 macOS（QEMU 的 Cocoa 窗口自己的快捷键） |
| F1 或鼠标中键 | 在**视角模式**和**应用模式**之间切换。启动后是视角模式 |

视角模式（键盘鼠标被输入桥独占，桌面收不到）：

| 按键 | 作用 |
|---|---|
| 移动鼠标 | 转头（每个计数 0.12°），俯仰限制在 ±85° |
| W / S / A / D | 前进、后退、左移、右移，1.2 米/秒 |
| E / Q | 升、降 |
| 按住 Shift | 3 米/秒 |
| 左键 | 右手柄扳机。手柄的射线就是视线，所以看着一个窗口按住左键再转头或走动，就把窗口拖走了 |
| 右键 | 右手柄握键 |
| R | 回到起点（站在桌面默认布局前，`0, 1.62, 0.6`，朝 −Z） |

应用模式：键盘鼠标照常交给桌面（sway），比如在终端里打字。头停在切换时的位置。

完整模式下窗口先显示**设备模型的预览**（双眼并排）。在启动器的终端里输入 `a` / `l` / `r` / `s` 回车，预览切到 AP 输出 / 左眼 / 右眼 / 双眼并排；QEMU 窗口的 View 菜单里还有虚拟显卡本身（AP 的输出，链路的原始分辨率）。启动器每两秒报一次模型收帧和出帧的速率和当前帧号；面板没有输出时打一行“面板无输出：<原因>”，预览变成红色斜纹。

## 怎么接起来的

```
快速模式
Mac：launch.py ── Homebrew QEMU（HVF，Cocoa）── virtio 键盘/鼠标，virtio-gpu
客体：psl-simdrive（输入桥）── struct sim_live（160 字节，250 次/秒）── copro-sim（COPRO_SIM_LIVE）
      ── LiteQueue ── pico_swan（sim 数据源）── Monado ── psl-spaced ── sway ── virtio-gpu ── Mac 窗口（`--display none` 时是 `--size`；QEMU 窗口下实测 640×480，见上面的已知问题）

完整模式
Mac：launch.py ── macOS 版阶段 B QEMU（HVF，GICv3 + ITS，Cocoa）
客体：psl-simdrive ── /dev/virtio-ports/psl.live ── （宿主回环 UDP）── vivian-ep 的 sim-live
      ── SlamDataQueue / ConDataQueue / SimCtrlInput（经 PCIe）── Vivian 驱动栈（/dev/lq）── pico_swan（device）
      ── Monado（帧号标记）── psl-spaced ── sway ── virtio-gpu（链路原始分辨率）
      ── vivian-ep 取帧 ── 眼后端（bypass 左右切分 / DPU 的 DFS 展开 / MR 的相机混合）── 左右眼
      ── 模型的预览控制台 ── Mac 窗口
```

- **输入桥**（`psl-simdrive.c`）：客体里的 C 程序，只用内核头文件。快速模式写 copro-sim 的数据报套接字，完整模式写 virtio-serial 口。头部位姿按偏航、俯仰算四元数（OpenXR 坐标，+Y 向上，−Z 向前），右手柄和头同位姿，注视朝正前方。状态每秒写 10 次到共享目录；`--record` 把读到的每个键鼠事件记下来（时间戳是客体的 CLOCK_MONOTONIC）。
- **copro-sim 的实时输入**（`monado/pico-swan/sim/sim.c`，`COPRO_SIM_LIVE`）：收到 `struct sim_live` 后，头部、右手柄和注视换成最新的状态；不设这个变量时 copro-sim 的行为不变。
- **Vivian 模型的实时输入**（`vivian-ep` 的 `sim-live=<chardev>`）：同样的记录，按 `slam-rate-hz` 经回放模块的写入函数（和录制回放同一套换算，`vendor/psl_replay.h`）写进 SlamDataQueue、ConDataQueue 和 SimCtrlInput。见 [`qtest-vivian-live.py`](../../stages/stageB/qemu/test/qtest-vivian-live.py)。
- **模型的预览控制台**（`frame-preview=on`）：模型自己的图形控制台，把取到的 AP 帧或眼后端输出的左右眼缩到 `frame-preview-size` 显示；hook `preview ap|left|right|sbs|status`。所选的来源一秒没有新帧就显示“无输出”画面。
- **客体脚本**（`guest/run.sh`）：用 compositor 测试包的钩子（内核命令行 `psl.comptest=interactive-fast|interactive-full`）运行。完整模式下装阶段 B 的模块树、按 `modules-b8.list` 加载驱动栈、等 `/dev/lq`，Monado 用 `PICO_SWAN_SOURCE=device`，按链路换合成器的 PROFILE，发开屏请求。两种模式都打开 Monado 的帧号标记，把每帧一行的日志写到 `results/marks.txt`。
- **宿主启动器**（`launch.py`）：完整模式的模型属性、内核、开屏参数、Monado 环境取自 `psl displaytest` 的后端描述（`devtools/local/emu/backends/vivian-qemu-frames[-dpu|-mr|-notap].json`），改动只有：去掉固定轨迹（`pose-producer`）和落盘（`frame-dir`），加上 `sim-live`、预览和 `frame-hash=off`。initrd 前面拼上 `psl emu` 同样生成的伪 vendor_boot ramdisk（阶段 B 内核的 `virtio_blk` 是模块）。

快速模式用的是普通显示器的路径：Monado 在 sway 里开全屏窗口，按 bypass 的链路尺寸（3552×3840）渲染；启动器把 Virtual-1 换成 `--size` 的模式，再用输出缩放（`--size` 的高 / 3840）把整张链路帧缩进去。所以快速模式的窗口里看到的是 Monado 合成好的双眼画面，不经过 Vivian 显示模型。

## 实测结果

快速模式，`smoke`（2026-12-12，HVF，6 个 vCPU，6 GB）：

| 项目 | 结果 |
|---|---|
| 启动到空间桌面就绪 | 21.4 秒（其他几次 20.5–21.3 秒） |
| 帧率 | psl-spaced 提交 71.6 帧/秒；Monado 实际合成 12.0 帧/秒（帧号标记）。标称刷新 72 Hz（bypass）。合成器按 3552×3840 用软件渲染，这是瓶颈 |
| 输入到画面 | 输入桥应用鼠标位移到 psl-spaced 拿到新位姿的第一帧 0.009 秒（客体时钟）；注入到窗口截图变化在 [0, 0.94] 秒之间（一次截图 0.009 秒，没有帧号可对，只是上下界） |
| 移动 | 按住 W 1.01 秒走了 1.21 米（标称 1.2 米/秒） |
| 拖窗口 | 浏览器从 `0, 1.8, -1.6` 拖到 `0.547, 1.8, -1.531` |
| 应用模式 | 切换后鼠标不转头；在终端里打的 shell 命令执行了 |
| 回放 | 重放一次自测会话：219 个输入事件一个不差，三个窗口的位置差 0.000 米，头的位置和朝向一致，终端里打出同样的文字。注入最晚比原时间晚 12 毫秒 |

完整模式，`smoke --mode full`（2026-12-12，同一台机器，HVF，6 个 vCPU；M5.11 的模型优化之前）。后来 2026-12-15 PSLSim 按默认的 6 个 vCPU、Lavapipe 实测，Bypass 约 12 对/秒、MR 约 6 对/秒（内嵌画面；QEMU 窗口模式只在就绪后头 15 秒左右是这个数）：Bypass 约是下表的 3 倍（12 对 4.1），MR 略高（6 对 4.2），原因没有单独分析，见 [macos-app](../macos-app/README.md) 的性能页典型值和开销对照：

| 链路 | 启动到就绪 | Monado 合成 | 模型收下 / 左右眼输出 | 没送到面板的帧 | 输入到第一张变化的面板帧 |
|---|---|---|---|---|---|
| Bypass 3552×3840，标称 72 Hz | 16.4 秒 | 4.2 帧/秒 | 4.1 / 4.1 对/秒 | 0（63 帧里） | 第 103 帧；输入桥到这一帧合成 0.25 秒（客体时钟），宿主注入到看见 0.53 秒 |
| DPU 4160×2176（DFS），标称 90 Hz | 15.0 秒 | 0.84 帧/秒 | 0.79 / 0.79 对/秒 | 0（13 帧里） | 第 35 帧；0.54 秒，宿主 1.46 秒 |
| MR 7104×3840（alpha 分离 + 相机），标称 72 Hz | 16.4 秒 | 4.2 帧/秒 | 4.2 / 4.2 对/秒 | 0（63 帧里） | 第 98 帧；0.17 秒，宿主 0.49 秒 |
| Bypass，模型不接取帧（`--no-tap`） | 15.6 秒 | — | — | — | 启动器提示“面板无输出：模型没有接上 AP 的输出（frame tap=off）”，预览进入无输出画面 |

- 帧号来自 Monado 画在每帧上的标记（`PSL_FRAME_MARK`），模型按标记认帧；“没送到面板的帧”是 Monado 合成了、模型没有收下的帧号。“输入到面板帧”：先截一张预览，注入鼠标位移，然后反复截预览、同时读模型报的当前帧号，第一张变了的截图对应的帧号就是那一帧；再从 Monado 的日志查这一帧的合成时间，和输入桥记下的应用时间相减（两者都是客体的 CLOCK_MONOTONIC）。
- 速率低的原因：用 macOS 的 `sample` 看 QEMU，主循环约 70% 在空等，模型自己（取帧、DFS 展开、写记录）约占四分之一；瓶颈是客体里 Monado 按链路原始分辨率软件渲染（DPU 还多一遍 DFS）。所以帧率和延迟是“软件渲染下的完整链路”的数，不是设备上的数。模型给每帧算 sha256 原来要再占约 150 毫秒一帧（GLib 的软件实现约 550 MB/s），交互运行用 `frame-hash=off` 关掉，`--frame-hash` 可以打开。
- 完整模式的启动比快速模式快（约 15 秒对 21 秒）：两边的镜像相同，差别在内核和设备；没有细查。

完整模式，`profile`（M5.11，2026-12-13，HVF，**4 个 vCPU / 4 GB**，宿主有背景负载；每组 3 轮交替的中位数，详见 [M5.11 结果](../../docs/simulator/m511-results.md)）。和上表的 vCPU、内存不同，两表不能直接比：

| 链路 | 模型 | Monado 合成 | 左右眼对/秒 | 输入到画面 P50 / P95（宿主） | 合成了没收下 | 每帧：Monado GPU / 模型合计 |
|---|---|---:|---:|---|---:|---|
| Bypass 3552×3840 | 优化前 | 8.18 帧/秒 | 8.18 | 200 / 259 ms | 0 | 104 / 11.7 ms |
| | 优化后 | 8.26 帧/秒 | 8.26 | 191 / 265 ms | 0 | 102 / 10.7 ms |
| DPU 4160×2176 | 优化前 | 6.59 帧/秒 | 6.59 | 279 / 345 ms | 0 | 119 / 25.2 ms |
| | 优化后 | 6.91 帧/秒 | 6.91 | 248 / 306 ms | 0 | 119 / 17.4 ms |
| MR 7104×3840 | 优化前 | 3.57 帧/秒 | 3.57 | 549 / 578 ms | 0 | 183 / 85.9 ms |
| | 优化后 | 3.62 帧/秒 | 3.62 | 546 / 569 ms | 0 | 182 / 83.8 ms |

模型侧的三项优化只在 DPU 上超出轮间波动；Bypass 和 MR 的差别在波动以内。瓶颈仍是客体里 Lavapipe 的合成，其中 DPU 的 DFS 编码约占每帧 51 ms。

以上是 M5.11 第一轮。之后又做了四轮（2026-12-14 到 12-15）：MR 的相机平面和 Alpha 混合、整台设备一个线程池、目录相机复用平面、可选的 `frame-unlock`（默认关，没有可测出的提升）。Venus 路线上第五轮时 bypass 约 71、dpu 约 60、mr 约 28 对/秒。见 [M5.11 结果](../../docs/simulator/m511-results.md) 第 9–12 节。Venus 上“AP 输出”一段原来的数是时钟没对齐造成的，按帧标记重算的方法和分解见 [gpu-venus.md](../../docs/simulator/gpu-venus.md) 8.6。

## 对照验收步骤

| 路线图的验收步骤（M5.5–M5.6） | 现状 |
|---|---|
| 1. 从 Mac 启动 QEMU，自动进入空间桌面，持续显示三个应用；关闭后释放资源、可再次启动 | **做到了。** 两种模式都自动进入桌面（浏览器、终端、文件管理器）。结束时经 QMP 让客体关机，QEMU 退出码 0，套接字目录删掉。2026-12-13 的三项修复（`0d29016`、`3536be1`、`5eb6f98`）之前，客体其实没有正常关机，是启动器超时后结束 QEMU；三项都修好后，两种模式都在关机请求后约 2 秒退出（原因和修复见 [M5.9 结果](../../docs/simulator/m59-results.md) 第 4 节）；连续启动多次没有残留。窗口直接关掉时启动器也会收尾 |
| 2. 鼠标转头，WASD 移动，Q/E 升降；视角和应用输入之间切换；拖动窗口、在终端打字；释放鼠标回到 macOS | **做到了，释放鼠标没有人工验证。** 自测覆盖转头、走动、拖窗口、切换、打字（快速模式）；完整模式覆盖转头经 Vivian 模型进入桌面。释放鼠标靠 QEMU Cocoa 的 Ctrl+Option+G，自测是无窗口的 |
| 3. 完整模式：Bypass、DPU、MR；切换 AP 输出、左眼、右眼、双眼并排；以帧号关联输入和面板画面；断开模型时明确提示面板无输出 | **做到了。** 三条链路都从 AP 输出经模型出左右眼，预览四种视图可切换，输入和面板画面按帧号关联，`--no-tap` 时提示面板无输出 |
| 4. 启动耗时、实测帧率、输入到画面的延迟、丢帧数；回放同一段操作复核；标称刷新率和实测帧率分开记录 | **做到了。** 数字见上表。回放复核了输入事件和窗口位置。快速模式的输入到画面只有上下界（没有帧号可对） |

## 已知限制

- 帧率受客体的软件渲染限制（见上）。Apple GPU 加速另外评估（路线图 M5.6–M5.9 的说明）。后来（2026-12-14）M5.10 作为研究里程碑完成：Venus 路线把 Monado 的合成放到 Apple GPU 上，窗口合成和扫描输出仍走 CPU。`start`、`smoke` 还没有 Venus 开关，要用 Venus 跑 `simulator/gpu/venus/profile-gpu.py --gpu venus` 或 `psl displaytest --gpu venus`，见 [gpu-venus.md](../../docs/simulator/gpu-venus.md) 和 [M5.10 结果](../../docs/simulator/gpu-m510-results.md)。
- 头部位姿没有速度和加速度，驱动的预测按静止处理。
- 手柄只有右手；手势、眼动的独立输入没有做（注视固定朝正前方）。
- 完整模式下 HVF 用 QEMU 自己的 GICv3 + ITS（`kernel-irqchip=off`）：Vivian 驱动要一块 32 个 MSI 向量，HVF 内核中断控制器下只有 GICv2m，分不出来（见 [macOS 版 Vivian QEMU](../../stages/stageB/docs/m56-macos-qemu.md)）。
- MR 的相机是模拟器渲染的一段录制（十几秒），启动器把它来回折返，延长到 30 分钟的模拟时间（`launch.py` 的 `LIVE_CAMERA_SPAN_NS`），折返处头部的运动反向。模型的相机时钟跟着帧号走，以前只取 6 秒（约 432 帧）：Lavapipe 下两分钟左右放完，Venus 下几秒就放完，之后模型按断流处理（2026-12-14 Venus 下测 MR 吞吐时，放完以后模型计时里每一帧都是 display-off，吞吐算不出来）。现在 30 分钟以后才会断流。
- 完整模式的回放（`replay --mode full`）和快速模式同一套机制。跑过一次：录的是完整模式自测的会话（只有一个鼠标位移事件），重放后事件、三个窗口的位置、头的位置和朝向都一致；更长的完整模式操作没有回放过。
