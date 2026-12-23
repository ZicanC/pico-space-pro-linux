# 交互式模拟器（M5.5 快速模式、M5.6 完整模式）

在 Mac 上一条命令启动 Linux 空间桌面，开一个窗口，用鼠标键盘控制视角和窗口。对应[路线图](../../ROADMAP.md)的 M5.5 和 M5.6。

> **新加的（2026-12-22）：** 桌面默认是[外壳](../../desktop/docs/05-shell.md)了（看着东西捏手指，应用从主页打开），见[外壳](#外壳)；原来的桌面用 `start --classic`。窗口里可以用鼠标当眼睛和手（F2），键盘上的 H 和 [ ] 代替头显的旋钮，J 代替功能键，- = 代替音量键，见[窗口里的操作](#窗口里的操作)。两种模式都在 QEMU 里跑过，输入经 QMP 注入；还没有人在窗口里用真的鼠标试过。
>
> **调试模式（2026-12-22）：** `tools/workspace.py psl simulator debug` 只启动 Arch 和用户空间，直接看界面，改了代码自动换上，见[调试模式](#调试模式)。
>
> **现状（2026-12-15）：** 宿主已升到 macOS 27.3。`start`、`smoke` 的客体渲染仍是 Lavapipe，启动器没有 Venus 开关。Apple GPU（M5.10 的 Venus 路线）只在 `simulator/gpu/venus/profile-gpu.py --gpu venus` 和 `psl displaytest --gpu venus` 里用。M5.11 做了五轮模型优化，第五轮时 Venus 上双眼帧对每秒 bypass 约 71、dpu 约 60、mr 约 28（`profile`，4 个 vCPU；[M5.11 结果](../../docs/simulator/m511-results.md) 第 12 节）。图形前端 PSLSim（M5.12）见 [macos-app](../macos-app/README.md)，2026-12-17 实际点过一遍，几项键鼠释放没实测。
>
> **状态（2026-12-12）：快速模式和完整模式都能用，验收的四步在这台 Mac（Apple M4，10 核，16 GB，macOS 26.5.1）上做了。** 等级是合成测试：输入、位姿、注视都是模拟器自己的构造，不是原厂机制。窗口里的抓取和释放鼠标（Cocoa）只有 QEMU 自己的行为，自测都是无窗口的（输入经 QMP 注入）。

## 用法

```bash
tools/workspace.py psl simulator start
```

```bash
tools/workspace.py psl simulator start --mode full --link bypass
```

```bash
tools/workspace.py psl simulator debug
```

也可以不经 `psl`：`tools/workspace.py run simulator/interactive/launch.py start …`。

| 子命令 | 作用 |
|---|---|
| `start [--mode fast\|full\|debug] [--link bypass\|dpu\|mr] [--no-tap] [--display cocoa\|none] [--size 1280x720] [--smp 6] [--mem 6144] [--accel hvf\|tcg] [--frame-hash] [--frame-dump N] [--ready-timeout 600] [--shell\|--classic] [--gui [--fake --out 目录]]` | 开窗口进入空间桌面。关窗口或在终端按 Ctrl+C 结束：客体关机，QEMU 退出，可以马上再启动 |
| `debug …` | 只有 `psl simulator` 有，就是 `start --mode debug …`：[调试模式](#调试模式)。`--size`、`--smp`、`--mem` 的默认值是 1920x1200、4、3072 |
| `smoke [--mode …] [--link …] [--no-tap] [--seconds 20]` | 无窗口自测：启动，经 QMP 注入鼠标键盘，量启动用时、帧率、延迟、丢帧。报告在构建副本的 `simulator/out/interactive/smoke*/report.json` |
| `profile --link bypass\|dpu\|mr [--smp 4] [--mem 4096] [--seconds 60] [--min-pairs 120] [--max-seconds 600] [--warmup 20] [--inputs 10] [--input-dx 150] [--env K=V] [--prop K=V] [--qemu 路径] [--tag 名字]` | 完整模式的分段计时（M5.11）：无窗口启动，打开模型的 `frame-timing` 和 Monado 的指标文件，预热后在稳态窗口里量各段耗时、帧率、丢帧，再注入几次鼠标位移量输入到画面的延迟。每次一个目录 `simulator/out/interactive/profile/<时间>-<链路>[-名字]/`（不覆盖），里面有原始记录和 `report.md`；`segtiming.py <目录>` 可以从原始记录重算报告。`--qemu` 换一份 Vivian QEMU 做对照。方法和结果见 [M5.11 结果](../../docs/simulator/m511-results.md) |
| `replay [目录] [--display cocoa\|none] [--speed 1] [--tolerance 0.05]` | 重新启动，按原来的时间把一次会话的输入经 QMP 再注入一遍，比较输入事件、窗口位置、头的位置和终端里打出的文字。默认用最近一次会话 |
| `prepare` | 只编译客体程序 |

同一时间只能跑一个：每个子命令都先拿锁 `simulator/out/interactive/.session.lock`，被别的任务占着时打印占用者的进程号和命令，退出码 4。

`--size` 会先检查：快速模式每边 320–4096；调试模式每边 640–4096；完整模式（预览窗口）每边 64–4096，宽度取偶数。不对就报错退出，不再出 Python 的报错堆栈。2026-12-22 之前，快速模式用 QEMU 窗口（`--display cocoa`，默认）时客体桌面一直是 640×480，`--size` 不起作用：开着 `zoom-to-fit` 时，QEMU 把窗口刚打开时的 640×480 告诉了客体。现在快速模式不开这个选项，窗口就是 `--size` 那么大，不能用鼠标拉大。`start` 在构建和启动过程中也能用 Ctrl+C 停下，不用等到就绪。

`start --gui` 给前端（M5.12 的 macOS 应用）用：写 `session.json` 和 `live.json`，开一个控制套接字，标准输入关闭就停止，出错时有单独的退出码。`start --gui --fake --out 目录` 是不启动 QEMU 的替身，测前端用。约定见 [前端控制接口](../../docs/simulator/gui-control.md)。不带 `--gui` 时 `start` 的行为不变。

图形前端是 macOS 应用 PSLSim：`tools/workspace.py psl simulator app --open`，说明见 [PSLSim](../macos-app/README.md)。它对真 QEMU 的端到端检查、开销对照和要真人点一遍的步骤也在那里。

每次 `start`、`smoke`、`replay` 结束时，会话的输入（客体里输入桥看到的每个键鼠事件）和结束时的窗口表存到 `simulator/out/interactive/recordings/<时间>-<命令>/`，`recordings/latest` 指向最近一次。调试模式没有输入桥，不存记录，`replay` 重放不了它。

前提：

- 快速模式和调试模式：Homebrew 的原生 QEMU（`brew install qemu`，实测 11.1.4，带 HVF 和 Cocoa）。
- 完整模式：macOS 版的阶段 B QEMU（带 Vivian 模型 `vivian-ep`），由 [`stages/stageB/qemu/build-qemu-macos.py`](../../stages/stageB/qemu/build-qemu-macos.py) 构建；启动器发现它不是最新的会先构建（增量约一分钟）。见 [macOS 版 Vivian QEMU](../../stages/stageB/docs/m56-macos-qemu.md)。
- 构建副本里已有的产物，都只读，磁盘用 `snapshot=on` 打开：
  - 空间桌面的测试镜像 `desktop/out/rootfs/psl-desktop-rootfs-aarch64.ext4`（浏览器、终端、文件管理器）
  - `stageA/out/initramfs/psl-initramfs.cpio.lz4`
  - 快速模式和调试模式：合成器测试内核 `compositor/out/kernel/Image`
  - 完整模式：阶段 B 的内核和模块树 `stageb-qemu/out/export/emu[-hmd]/`、开屏工具 `stageb-qemu/out/b12/bin/psl-vst-ap`；MR 还要模拟器渲染的相机目录 `simulator/out/camera`
- 客体程序（copro-sim、垫片、输入桥）源码改了之后在 Builder VM 里编译（[`build-guest.sh`](build-guest.sh)，经 `psl builder job`，约 9 秒含虚拟机启动和关机；源码没变就用缓存）。要先 `psl builder init` 过一次。设 `PSL_GUEST_BUILD=docker` 时用原来的 `monado-pico-build` 容器。调试模式不用这些程序，但桌面在 Builder VM 里构建，同样要先 `psl builder init` 过一次。构建还要 librime 和 LevelDB 的头文件，从桌面镜像的包缓存 `desktop/cache/pkg` 里取，没有时先运行 `tools/workspace.py run desktop/rootfs/relock.sh`（要联网）。

### 调试模式

改桌面的界面时用这个：

```bash
tools/workspace.py psl simulator debug
```

它就是 `start --mode debug`，`--size`、`--smp`、`--mem`、`--display` 照样能加。默认 1920×1200、4 个 vCPU、3072 MB 内存。
QEMU 的窗口和画面一样大，不能拉小。没写 `--size` 时先看屏幕放不放得下，放不下就用放得下的最大的 16:10，例如 1920×1080、不是 Retina 的屏幕上是 1504×940。

- 只启动 Arch 和用户空间：sway、`psl-spaced`、外壳、应用。没有头显硬件的模拟，没有 Monado，没有显示链。
- 画面是一只眼睛看到的样子，正对着界面，不用转头。鼠标不用先抓住，移进窗口就能用。
- 规则、面板、应用都是头显上的同一份代码，只有最后画到屏幕的那一步换成了 `psl-spaced` 自己画（[`view.h`](../../desktop/src/psl-spaced/view.h)）。

| 鼠标和键盘 | 作用 |
|---|---|
| 移动 | 看。指着哪里就是看着哪里，能捏的东西会亮 |
| 左键 | 捏。按住移动就是捏着拖 |
| 右键 | 长按 |
| 滚轮 | 滚动鼠标指着的内容（鼠标代表手柄时不滚，按住左键拖）；捏着窗口条时把窗口推远、拉近；按住左键捏住窗口里的内容、半秒以内就开始转时放大、缩小（代表两只手）；指着空的地方时转头 |
| 按住中键移动 | 转头 |
| 键盘 | 直接打进有焦点的应用。屏幕键盘不会自己出来，要用 ⌃⌥K 叫 |
| ⌃⌥H、⌃⌥C、⌃⌥N、⌃⌥T | 主页、控制中心、通知、任务 |
| ⌃⌥K | 屏幕键盘 |
| ⌃⌥I | 打中文，或者打英文 |
| ⌃⌥W、⌃⌥↓ | 关窗口、最小化 |
| ⌃⌥R | 窗口归位 |
| ⌃⌥L | 看房间，再按一次回来（⌃⌥H 也行） |
| ⌃⌥[、⌃⌥] | 转旋钮：环境收起一点、张开一点，按住就一直转。环境在控制中心里选 |
| ⌃⌥S | 截图，整个视野。图片在客体的 `~/Pictures` 里 |
| ⌃⌥M | 鼠标代表手，或者手柄 |
| ⌃⌥P | 抬起左手、手心朝自己，出现手心按钮；再按一次放下。鼠标代表手的时候才有 |
| ⌃⌥O | 能捏的地方都画上框 |
| ⌃⌥Z | 放大三倍，对准鼠标指着的地方；再按一次回来 |
| ⌃⌥0 | 头转回正前方 |

⌃⌥ 是 Ctrl+Option。这些键在 [`guest/debug.sh`](guest/debug.sh) 里。

**改代码。** 开着它直接改 `desktop/src` 和 `desktop/pkgs/psl-desktop` 里的文件：

1. 文件一保存就在 Builder VM 里重新构建，用的是软件包自己的 `PKGBUILD`。
2. 只把真的变了的文件换进客体，只重启用到它们的程序。换 `psl-shell` 或 `psl-spaced` 时打开的窗口都还在；换会话脚本、systemd 单元、sway 的配置或 `desktop.env` 时整个桌面重来一次，打开的应用会关掉。
3. 编译不过时，终端里是编译器的原话，桌面还是原来的。改好再保存就行。
4. 源码里删掉或者改了名的文件，客体里也去掉。
5. 程序卡住了、一启动就崩溃，也换得掉：停它最多等 3 秒（整个桌面重来时最多约 20 秒），桌面还没起来时改好的也马上换上。

桌面的日志直接出现在终端里（去掉了 systemd 每次都有的那几行，完整的在 `simulator/out/interactive/share/results/log.txt`）。桌面镜像不用重做：启动时先按现在的源码构建，再装进这一次的客体，磁盘是快照。源码和上次一样就不构建，也不开 Builder VM。这次开了的，结束时关掉；里面还有别的构建在跑就留着，终端里会说。

要用脚本来点时，客体里 `psl-spacectl view tap dock library`、`view drag`、`view where` 这些命令都能用，列表在 `view.h` 开头。`psl-spacectl dump view 文件` 把现在的画面存成 PPM。可以在主页里打开终端直接打。从 Mac 上：在构建副本的 `simulator/out/interactive/share/cmd/` 里用别的名字写好脚本，再改名成 `名字.sh`，客体以 root 运行它一次，输出在 `share/results/cmd-名字.out`。脚本里的命令前面加 `setpriv --reuid=1000 --regid=1000 --init-groups env HOME=/home/psl XDG_RUNTIME_DIR=/run/user/1000`。

**自测。** `tools/workspace.py psl simulator smoke --mode debug`，不开窗口：鼠标点主页和终端，键盘打字，⌃⌥C，换上新的 `psl-shell`、`psl-spaced` 和 `desktop.env`，查日志里有没有崩溃、终端的字体是不是等宽。报告和五张画面在 `simulator/out/interactive/smoke-debug/`。

**实测（2026-12-22，M4 Mac，1920×1200）：** 自测全部通过。

| 做什么 | 用时 |
|---|---|
| 启动到能用（桌面已经构建过） | 19 秒 |
| 改 `psl-shell` 的源码，存盘到新的界面出来 | 5.8 秒，其中大约 5 秒是构建（Builder VM 已经开着） |
| 改 `psl-spaced` 的源码，同样 | 6.1 秒 |
| 只算换上的那一步：`psl-shell`、`psl-spaced`、整个桌面重来 | 0.7 秒、0.7 秒、1.0 秒 |
| 换掉卡住的 `psl-spaced`、卡住的 `psl-shell` | 5.7 秒、4.9 秒 |
| 一启动就崩溃的 `psl-spaced`，换成改好的 | 约 4 秒 |

鼠标和键盘的每一种用法另有 47 项测试（[`test_view.py`](../../desktop/tests/shell/test_view.py)），也都通过。这些都是脚本在操作，还没有人在这个窗口里用过真的鼠标和键盘。

**这里看不出来的：**

- 点得准不准。鼠标没有眼睛的抖动，也没有手的误差，按钮够不够大要用[录制的场景](../../desktop/tests/shell/tour.py)或者真机来看。
- 双眼、畸变、颜色和性能。没有显示链，也没有 Monado。`live.json` 里的帧率是 `psl-spaced` 每秒走几步，不是画面的帧率。
- 边上的东西会显得长一些，和广角照片一样。程序坞在很低的地方，看起来比戴着时高大约六分之一。
- 1920×1200 下最小的字偏小，因为一次放进了上下 76° 的视野。要看清按 ⌃⌥Z，或者在 Retina 屏幕上用 `--size 2560x1600`（别的屏幕放不下这么大的窗口）。

### 外壳

```bash
tools/workspace.py psl simulator start
```

- 桌面有两套规则，由 `/etc/psl/desktop/desktop.env` 里的 `PSL_SPACED_SHELL` 决定。`--shell` 用外壳：先出现主页和程序坞，应用从主页打开。`--classic` 用旧规则：开机打开浏览器、终端和文件管理器，用射线抓窗口。不写时是 `--shell`。
- 桌面镜像里的 `psl-desktop` 包要带 `psl-shell`。没有时终端里提示“这个桌面镜像里没有外壳（psl-shell），启动的是旧规则的桌面”，三个应用照旧打开。
- 两种模式都能用。`smoke` 和 `profile` 总是用旧规则，它们要量那三个窗口；`replay` 用录的时候那一套（记录里 `meta.json` 的 `desktop`，以前的记录没有这一项，按旧规则）。
- 环境（湖边、云海、夜空、摄影棚）在这里也画。客体的 Vulkan 是 CPU 做的，真机上这时不画，这里用 `PSL_SPACED_ENVIRONMENT=1` 打开，图也小一些。画它要时间：快速模式 `--size 1920x1080`，开着一个窗口，没有环境时 Monado 每秒合成 10 到 12 帧，张开一半时 6.4 帧，张开到头 7.7 帧（2026-12-22，每种取 25 秒的中位数）。
- 换默认值：改 `launch.py` 开头的 `DESKTOP = "shell"`，还有 PSLSim 的 `LaunchOptions.swift`（两边的默认值要一样，测试会查）。PSLSim 左边的「桌面」里也能选。

### 窗口里的操作

| 按键 | 作用 |
|---|---|
| 在窗口里点一下 | QEMU 抓住鼠标 |
| Ctrl+Option+G | 把鼠标还给 macOS（QEMU 的 Cocoa 窗口自己的快捷键） |
| F1 或鼠标中键 | 在**视角模式**和**应用模式**之间切换。启动后是视角模式 |
| F2 | 视角模式里换指东西的方式：**手柄**，或者**眼睛和手**。启动后是手柄 |

Mac 键盘上的 F1、F2 平时是亮度键，要和 fn 一起按。

视角模式（键盘鼠标被输入桥独占，桌面收不到）里，鼠标的作用看用哪种方式：

| 鼠标 | 手柄 | 眼睛和手 |
|---|---|---|
| 移动 | 转头（每个计数 0.12°），俯仰限制在 ±85° | 移动目光，左右最多 20°，上下最多 15°；再往外头跟着转 |
| 左键 | 右手柄扳机。手柄的射线就是视线，所以看着一个窗口按住左键再转头或走动，就把窗口拖走了 | 右手捏合。按住时手跟着目光走，所以捏住的东西也跟着目光走 |
| 右键 | 右手柄握键 | 按住时移动鼠标只转头，目光停在房间里原来的地方 |

外壳里手柄指着的地方有一个点。眼睛没有：看着能按的东西，它会亮起来；看着应用窗口里面，什么都不显示。要在应用里点得准，按 F2 换回手柄。旧规则的桌面里，捏着的窗口移动的距离和手一样，目光转 15° 只有大约 0.12 米。

键盘在两种方式里一样：

| 按键 | 作用 |
|---|---|
| W / S / A / D | 前进、后退、左移、右移，1.2 米/秒 |
| E / Q | 升、降 |
| 按住 Shift | 3 米/秒 |
| R | 回到起点（站在桌面默认布局前，`0, 1.62, 0.6`，朝 −Z） |
| H | 旋钮。外壳里按一下是主页，按两下看房间，按住半秒窗口归位 |
| J | 功能键。外壳里按一下是控制中心 |
| [ / ] | 转旋钮，每下二十分之一圈，按住就一直转。外壳里是沉浸度 |
| - / = | 音量减、音量加 |

头显的键按下和松开都原样送进桌面，长按、连按、组合键都由桌面判断（[外壳 6.2](../../desktop/docs/05-shell.md)）。旧规则的桌面不认这些键，按了没有反应。

两种模式的差别在 Vivian 模型：它从实时输入里只取头和右手柄，没有目光，也没有手。

| | 快速模式 | 完整模式 |
|---|---|---|
| 手柄 | 有 | 有 |
| 眼睛和手 | 有。这时没有手柄在追踪 | 用右手柄代替：射线沿着目光，左键是扳机。所以总能看到点，但没有捏合 |
| 头显的键 | 有 | 有 |
| 左手柄 | 不在追踪 | 一直在追踪，停在固定的地方。外壳用右手柄指东西，不受它影响 |

手只有右手，没有手掌朝上的按钮（用 H），也做不了双手的动作。这些要用[场景](../docs/scenario-format.md)。

应用模式：键盘鼠标照常交给桌面（sway），比如在终端里打字。头停在切换时的位置。

完整模式下窗口先显示**设备模型的预览**（双眼并排）。在启动器的终端里输入 `a` / `l` / `r` / `s` 回车，预览切到 AP 输出 / 左眼 / 右眼 / 双眼并排；QEMU 窗口的 View 菜单里还有虚拟显卡本身（AP 的输出，链路的原始分辨率）。启动器每两秒报一次模型收帧和出帧的速率和当前帧号；面板没有输出时打一行“面板无输出：<原因>”，预览变成红色斜纹。

## 怎么接起来的

```
调试模式
Mac：launch.py（debugmode.py：构建、换上、日志）── Homebrew QEMU（HVF，Cocoa）── virtio 键盘/平板，virtio-gpu
客体：平板 ── psl-spaced（view.h：鼠标当眼睛和手；flat.c：把图层画成一只眼睛看到的画面）── sway 里占满屏幕的窗口 ── virtio-gpu ── Mac 窗口
      应用 ── sway 的虚拟显示器 ── psl-spaced；psl-shell ── psl-spaced（和头显上一样）

快速模式
Mac：launch.py ── Homebrew QEMU（HVF，Cocoa）── virtio 键盘/鼠标，virtio-gpu
客体：psl-simdrive（输入桥）── struct sim_live（160 字节，250 次/秒）── copro-sim（COPRO_SIM_LIVE）
      ── LiteQueue ── pico_swan（sim 数据源）── Monado ── psl-spaced ── sway ── virtio-gpu ── Mac 窗口（大小是 `--size`）
头显的键另走：psl-simdrive ── psl-spaced 的控制套接字（两种模式一样）

完整模式
Mac：launch.py ── macOS 版阶段 B QEMU（HVF，GICv3 + ITS，Cocoa）
客体：psl-simdrive ── /dev/virtio-ports/psl.live ── （宿主回环 UDP）── vivian-ep 的 sim-live
      ── SlamDataQueue / ConDataQueue / SimCtrlInput（经 PCIe）── Vivian 驱动栈（/dev/lq）── pico_swan（sim 数据源，不加垫片）
      ── Monado（帧号标记）── psl-spaced ── sway ── virtio-gpu（链路原始分辨率）
      ── vivian-ep 取帧 ── 眼后端（bypass 左右切分 / DPU 的 DFS 展开 / MR 的相机混合）── 左右眼
      ── 模型的预览控制台 ── Mac 窗口
```

- **输入桥**（`psl-simdrive.c`）：客体里的 C 程序，只用内核头文件。快速模式写 copro-sim 的数据报套接字，完整模式写 virtio-serial 口。头部位姿按偏航、俯仰算四元数（OpenXR 坐标，+Y 向上，−Z 向前）。用手柄时右手柄和头同位姿，注视朝正前方；用眼睛和手时送目光和右手（捏合点、方向、捏合的程度），捏着的时候手按目光转过的角度移动。再短的一下点按也至少送 0.06 秒，免得落在桌面的两帧之间。状态每秒写 10 次到共享目录；`--record` 把读到的每个键鼠事件记下来（时间戳是客体的 CLOCK_MONOTONIC）。`--control` 是 `psl-spaced` 的控制套接字，头显的键从这里送进去（和 `psl-spacectl key`、`crown` 一样）；测试内核没有 uinput，做不成真的按键事件。
- **copro-sim 的实时输入**（`monado/pico-swan/sim/sim.c`，`COPRO_SIM_LIVE`）：收到 `struct sim_live` 后，头部和注视换成最新的状态，`flags` 说这一次是右手柄还是右手（26 个关节由捏合点、方向和捏合的程度算出）；没有说到的手柄和手都算没在追踪。不设这个变量时 copro-sim 的行为不变。
- **Vivian 模型的实时输入**（`vivian-ep` 的 `sim-live=<chardev>`）：同样的记录，按 `slam-rate-hz` 经回放模块的写入函数（和录制回放同一套换算，`vendor/psl_replay.h`）写进 SlamDataQueue、ConDataQueue 和 SimCtrlInput。它只看 `flags` 里的头和右手柄，不写眼动和手势的队列，左手柄一直算在追踪；完整模式要有目光和手，得改这里。见 [`qtest-vivian-live.py`](../../stages/stageB/qemu/test/qtest-vivian-live.py)。
- **模型的预览控制台**（`frame-preview=on`）：模型自己的图形控制台，把取到的 AP 帧或眼后端输出的左右眼缩到 `frame-preview-size` 显示；hook `preview ap|left|right|sbs|status`。所选的来源一秒没有新帧就显示“无输出”画面。
- **客体脚本**（`guest/run.sh`）：用 compositor 测试包的钩子（内核命令行 `psl.comptest=interactive-fast|interactive-full`）运行。完整模式下装阶段 B 的模块树、按 `modules-b8.list` 加载驱动栈、等 `/dev/lq`，按链路换合成器的 PROFILE，发开屏请求。Monado 用 `PICO_SWAN_SOURCE=sim`，但不加垫片，读的还是真的设备节点（[qemu-vivian](../docs/qemu-vivian.md) 里的 `sim` 一行）：驱动只在这个数据源下才读 SimCtrlInput。2026-12-22 以前用的是 `device`，完整模式里鼠标左右键因此一直没有传到桌面。桌面用哪一套规则看内核命令行有没有 `psl.simshell`（`--shell`），脚本据此改 `desktop.env`；磁盘是快照，镜像不变。外壳接管了电源键（按了只打开关机面板），所以结束时启动器除了按电源键，还让脚本执行 `systemctl poweroff`。两种模式都打开 Monado 的帧号标记，把每帧一行的日志写到 `results/marks.txt`。
- **宿主启动器**（`launch.py`）：完整模式的模型属性、内核、开屏参数、Monado 环境取自 `psl displaytest` 的后端描述（`devtools/local/emu/backends/vivian-qemu-frames[-dpu|-mr|-notap].json`），改动只有：去掉固定轨迹（`pose-producer`）和落盘（`frame-dir`），加上 `sim-live`、预览和 `frame-hash=off`，Monado 的数据源换成 `sim`（见上一条）。initrd 前面拼上 `psl emu` 同样生成的伪 vendor_boot ramdisk（阶段 B 内核的 `virtio_blk` 是模块）。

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

外壳（2026-12-22，4 个 vCPU，3 GB，宿主同时在编译别的东西；桌面镜像是 12 月 13 日的，启动时换上还没发布的 `psl-desktop` 包；输入经 QMP 注入）：

| 项目 | 快速模式，眼睛和手 | 完整模式 bypass，眼睛和手（右手柄代替） |
|---|---|---|
| 启动到就绪（主页和程序坞出现） | 22.0 秒 | 20.1 秒 |
| 看着主页里终端的图标点一下 | 图标亮起来，20 毫秒的一下就打开 | 一样 |
| 看着窗口下面的横条，按住，目光向左 12° | 窗口从 `0, 1.559, -1.149` 到 `-0.384, 1.656, -1.144`（同时向上 3°） | 从 `0, 1.559, -1.149` 到 `-0.379, 1.564, -1.109` |
| H、J、= 和 ] | 主页、控制中心、音量提示、沉浸度 | 一样 |
| 回放刚才的会话 | 230 个输入事件一个不差，窗口位置差 0.000 米 | 124 个，0.000 米 |

快速模式里还试了：看着键盘面板的键捏手指打字；F2 换回手柄，点应用窗口里面、拖窗口；按 F1 之后用键盘在终端里打字。完整模式的另外两条链路也试过。MR：主页和窗口后面是相机画面，按六下 ] 房间暗了三成，按两下 H 只剩房间。DPU：打开终端、拖窗口、头显的键都和 bypass 一样。

旧规则的 `smoke` 同一天也重跑了：快速模式和完整模式的三条链路全部通过，完整模式多了拖窗口一项。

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
| 1. 从 Mac 启动 QEMU，自动进入空间桌面，持续显示三个应用；关闭后释放资源、可再次启动 | **做到了。** 两种模式都自动进入桌面（浏览器、终端、文件管理器；2026-12-22 起默认是外壳，先出现主页，这三个窗口用 `--classic`）。结束时经 QMP 让客体关机，QEMU 退出码 0，套接字目录删掉。2026-12-13 的三项修复（`0d29016`、`3536be1`、`5eb6f98`）之前，客体其实没有正常关机，是启动器超时后结束 QEMU；三项都修好后，两种模式都在关机请求后约 2 秒退出（原因和修复见 [M5.9 结果](../../docs/simulator/m59-results.md) 第 4 节）；连续启动多次没有残留。窗口直接关掉时启动器也会收尾 |
| 2. 鼠标转头，WASD 移动，Q/E 升降；视角和应用输入之间切换；拖动窗口、在终端打字；释放鼠标回到 macOS | **做到了，释放鼠标没有人工验证。** 自测覆盖转头、走动、拖窗口、切换、打字（快速模式）；完整模式覆盖转头经 Vivian 模型进入桌面，拖窗口 2026-12-22 才修好（见上面客体脚本一条），自测里也加了这一项。释放鼠标靠 QEMU Cocoa 的 Ctrl+Option+G，自测是无窗口的 |
| 3. 完整模式：Bypass、DPU、MR；切换 AP 输出、左眼、右眼、双眼并排；以帧号关联输入和面板画面；断开模型时明确提示面板无输出 | **做到了。** 三条链路都从 AP 输出经模型出左右眼，预览四种视图可切换，输入和面板画面按帧号关联，`--no-tap` 时提示面板无输出 |
| 4. 启动耗时、实测帧率、输入到画面的延迟、丢帧数；回放同一段操作复核；标称刷新率和实测帧率分开记录 | **做到了。** 数字见上表。回放复核了输入事件和窗口位置。快速模式的输入到画面只有上下界（没有帧号可对） |

## 已知限制

- 帧率受客体的软件渲染限制（见上）。Apple GPU 加速另外评估（路线图 M5.6–M5.9 的说明）。后来（2026-12-14）M5.10 作为研究里程碑完成：Venus 路线把 Monado 的合成放到 Apple GPU 上，窗口合成和扫描输出仍走 CPU。`start`、`smoke` 还没有 Venus 开关，要用 Venus 跑 `simulator/gpu/venus/profile-gpu.py --gpu venus` 或 `psl displaytest --gpu venus`，见 [gpu-venus.md](../../docs/simulator/gpu-venus.md) 和 [M5.10 结果](../../docs/simulator/gpu-m510-results.md)。
- 头部位姿没有速度和加速度，驱动的预测按静止处理。
- 手和手柄都只有右边的。完整模式没有手和目光，用右手柄代替（见[窗口里的操作](#窗口里的操作)）。
- 宿主很忙时，完整模式里很短的一下点按偶尔会丢：20 毫秒的点按，宿主负载 150 以上时 240 次到了 236 次，负载 12 左右时 240 次都到。快速模式忙的时候也没有丢。
- 输入桥标称每秒送 250 条，实际少一些：宿主不太忙时快速模式 234 条、完整模式 211 条，很忙时 110 到 180 条。它每 0.1 秒经 9p 写一次状态文件，宿主很忙时一次的中位数是 13 毫秒，十次里有一次超过 59 毫秒，这段时间头部位姿不更新。
- 完整模式下 HVF 用 QEMU 自己的 GICv3 + ITS（`kernel-irqchip=off`）：Vivian 驱动要一块 32 个 MSI 向量，HVF 内核中断控制器下只有 GICv2m，分不出来（见 [macOS 版 Vivian QEMU](../../stages/stageB/docs/m56-macos-qemu.md)）。
- MR 的相机是模拟器渲染的一段录制（十几秒），启动器把它来回折返，延长到 30 分钟的模拟时间（`launch.py` 的 `LIVE_CAMERA_SPAN_NS`），折返处头部的运动反向。模型的相机时钟跟着帧号走，以前只取 6 秒（约 432 帧）：Lavapipe 下两分钟左右放完，Venus 下几秒就放完，之后模型按断流处理（2026-12-14 Venus 下测 MR 吞吐时，放完以后模型计时里每一帧都是 display-off，吞吐算不出来）。现在 30 分钟以后才会断流。
- 完整模式的回放（`replay --mode full`）和快速模式同一套机制。跑过一次：录的是完整模式自测的会话（只有一个鼠标位移事件），重放后事件、三个窗口的位置、头的位置和朝向都一致；更长的完整模式操作没有回放过。
