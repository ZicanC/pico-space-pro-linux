# 给 devtools 的对接说明：模拟器（M4）

写给 `devtools/`（`psl` 工具、软件包、虚拟设备）。本目录没有改 devtools 的任何文件。下面是把 M4 的东西装进虚拟设备客体、并从 `psl` 调起来所需要的全部内容。

> **现状（2026-12-15）：** 这份对接说明 devtools 已经做完（`8882d6d` 起）。包是 `devtools/local/pkgs/psl-simulator`（客体里的回放脚本 `psl-sim-replay` 和两个 drop-in），`psl-copro-sim` 用 `-DCOPRO_SIM_REPLAY` 编。`psl simtest`（`devtools/psl/simtest.py`）在虚拟设备里按第 2 节回放并判定，copro-sim 和 vivian-qemu 两个后端都通过过（构建副本 `devtools/out/simtest/` 下的 `20261213-000024` 和 `20261214-041756`）。宿主上的整链回归是 `simulator/tests/run.sh`，它默认调 `psl monado replay`。下面是当时写给 devtools 的原文，留作记录。

> **验证范围。** 下面的程序和流程在 `monado-pico` 的构建容器里跑过（Debian bookworm，arm64，null 合成器），**第 2 节的启动方式也在 QEMU（TCG）客体里、经过真正的合成器（window 和 lease 两条路径）实测过**：用的是 compositor 的测试 rootfs，测试程序经共享目录送进客体，没有打包。做法、判定和结果见 [qemu.md](qemu.md)。没有验证的是：打成包之后的安装路径、`psl` 命令。全部结论是合成测试。

## 1. 要打包的东西

建议两个包。配方请按 `devtools/local/pkgs` 的风格写，这里给出内容。

### 1.1 `psl-simulator`（客体里用，进模拟器镜像，不进设备镜像）

| 装到 | 来源 | 怎么得到 |
|---|---|---|
| `/usr/bin/psl-room-app` | `simulator/app/psl-room-app.c`（同目录的 `psl_json.h`、`psl_interact.h`、`psl_xr_vk.h`，以及 `simulator/render/psl_roomrender.h`） | 见下面的编译命令 |
| `/usr/bin/psl-camrender` | `simulator/render/psl-camrender.c`（+ `psl_roomrender.h`） | `cc $CFLAGS -o psl-camrender psl-camrender.c $LDFLAGS`，无依赖 |
| `/usr/bin/psl-sim` | `simulator/tools/psl-sim` | 原样安装（Python 脚本）。它从自己所在目录的上一级找 `psl_sim` 包，见下面“安装布局” |
| `/usr/lib/psl-simulator/psl_sim/` | `simulator/psl_sim/*.py` | 原样安装 |
| `/usr/share/psl-simulator/scenarios/` | `simulator/scenarios/*` | 原样安装 |
| `/usr/share/doc/psl-simulator/` | `simulator/README.md`、`simulator/docs/*.md` | 可选 |

编译房间应用（和 `compositor/pkgs/psl-compositor-tests` 编 `psl-xr-bars` 的方式一样）：

```bash
cc $CFLAGS -std=c11 -Wall -Wextra -Werror -DPSL_ROOM_APP_VULKAN -I simulator/app \
   -o psl-room-app simulator/app/psl-room-app.c $LDFLAGS $(pkg-config --cflags --libs vulkan) -lm -ldl
```

- 头文件要 OpenXR 的（`openxr/openxr.h` 等，Arch 的 `openxr` 包）和 Vulkan 的（`vulkan-headers`）。
- 链接只要 libvulkan、libm、libdl。**不链接 OpenXR loader**：应用运行时用 `dlopen("libopenxr_loader.so.1")` 找它，所以运行时依赖 `openxr`。（给 `--runtime <库>` 或环境变量 `PSL_XR_RUNTIME` 时直接加载运行时的库、跳过 loader；容器里的测试走的是这条。**经 loader 的那条路没有验证过。** 后来在 QEMU 客体里实测过，见 [qemu.md](qemu.md) 和第 5 节第 1 条。）
- 不带 `-DPSL_ROOM_APP_VULKAN` 也能编，得到只有无头方式的版本，不需要 Vulkan。客体里请用带的。
- 这个文件自己关掉了浮点乘加融合，不需要额外的编译选项；`-O` 级别随意。

安装布局：`psl-sim` 用 `os.path.dirname(脚本)/..` 找 `psl_sim`。两种装法任选：

- 把 `tools/psl-sim` 装成 `/usr/lib/psl-simulator/tools/psl-sim`、`psl_sim/` 装成 `/usr/lib/psl-simulator/psl_sim/`，再放一个软链接 `/usr/bin/psl-sim → ../lib/psl-simulator/tools/psl-sim`（脚本用 `os.path.abspath(__file__)`，**不解析软链接**，所以这种装法要在软链接之外加一个两行的包装脚本：`exec python3 /usr/lib/psl-simulator/tools/psl-sim "$@"`）。
- 或者把 `psl_sim/` 装进 Python 的 site-packages，这时脚本里那行 `sys.path.insert` 不起作用也无妨。

`psl-drive`（键鼠窗口工具）是宿主上用的，要 tkinter 和显示器，不用装进客体。

依赖：

| | depends | makedepends |
|---|---|---|
| `psl-simulator` | `glibc python openxr vulkan-icd-loader` | `openxr vulkan-headers` |

可选：`vulkan-swrast`（客体里的 Vulkan 设备）；`gcc`（`psl-sim camera` 找不到 `psl-camrender` 时会用 `cc` 现编，装了 `/usr/bin/psl-camrender` 就不需要，调用时给 `--renderer /usr/bin/psl-camrender` 或设 `PSL_CAMRENDER`）。

### 1.2 `psl-copro-sim`（已有的包，要改两处）

1. 编 copro-sim 时加回放：

   ```bash
   gcc $CPPFLAGS $CFLAGS -Wall -Wextra -DCOPRO_SIM_REPLAY -I "$PSL_WORK/simulator/backend" -o copro-sim sim.c $LDFLAGS -lm
   ```

   `-I` 指向 `simulator/backend/`（要 `psl_replay.h` 和 `psl_simclock.h`）。不加 `-DCOPRO_SIM_REPLAY` 就和现在的包一样，不能回放。
2. 垫片 `shim.c` 和 `proto.h` 变了（多了 `/dev/copro_sensor`），随包重建即可。现有的 `copro-sim-transcript.patch` 试打过，仍然能打上。

### 1.3 `monado-pico`

驱动补丁已经变了（`monado/pico-swan/patches/0001-pico_swan-driver.patch`，26 个文件），构建副本的 `work/monado-pico/monado` 和它一致。重建即可，补丁清单不用动（compositor 和 devtools 各自的 8 个补丁都试打通过）。包号用 9 以上（compositor 那边已经到 10，以它的为准；2026-12-15 时 compositor 的配方是 21）。`pico-copro` 没有变。

## 2. 在客体里回放一段录制

一次回放要三样东西配合：回放录制的 copro-sim、开了帧时钟的 Monado、房间应用。

### 2.1 准备录制（宿主或客体都行）

```bash
psl-sim room /tmp/room.json
psl-sim record /tmp/room.json /usr/share/psl-simulator/scenarios/walk-look-grab.json /tmp/rec
```

得到 `/tmp/rec/`（清单、各条流、`room.json`、`replay.bin`）。录制可以在宿主上生成再拷进客体；它的摘要记在清单里，回放时会核对。

### 2.2 copro-sim 回放这段录制

copro-sim 启动时读环境变量 `COPRO_SIM_REPLAY=<replay.bin 的路径>`，之后不再生成固定轨迹。一个后端进程只放它启动时加载的那一段；换录制要重启它。按帧推进的录制可以重复放吗：**不可以**，放到最后一帧之后再 `step` 只会回答“结束”，要重放也得重启 copro-sim。

实测可用的做法（QEMU 客体里，见 [qemu.md](qemu.md)）：给 `psl-copro-sim.service` 加一个 drop-in，从一个运行时文件读环境：

```ini
# /etc/systemd/system/psl-copro-sim.service.d/30-replay.conf（测试里写在 /run/systemd/system/ 下，再 daemon-reload）
[Service]
EnvironmentFile=-/run/psl-simulator/copro-sim.env
```

`psl` 侧的命令在回放前写这个环境文件（`COPRO_SIM_REPLAY=/路径/replay.bin`）并 `systemctl restart psl-copro-sim.service`；回放完删掉文件再重启，回到固定轨迹。实测中的几点：

- 单元以 `psl` 用户运行，录制目录和 `replay.bin` 要它可读；单元原有的 `ExecStartPost`（等 `ready`）对回放的 copro-sim 照常起作用。
- 测试 rootfs 里的 psl-copro-sim 0.1.0-3 还不会回放，测试里在 drop-in 中多写了 `ExecStart=`（清空）和 `ExecStart=/opt/psl-sim/copro-sim /run/copro-sim <transcript>` 换成新编的程序。包按 1.2 节更新之后这两行不需要。
- 每换一次录制、每重放一次都重启这个单元；测试里连续重启了 4 次，没有失败单元。

### 2.3 Monado 开帧时钟

`monado-service` 的环境里要多这几个（数据源那部分 `PICO_SWAN_SOURCE=sim`、`LD_PRELOAD=…shim.so`、`COPRO_SIM_DIR`、`PICO_COPRO_SYSFS` 照旧）：

| 变量 | 值 | 作用 |
|---|---|---|
| `PICO_SWAN_SIM_CLOCK` | `frame` | 按帧推进。后端没有加载按帧推进的录制时，**驱动拒绝创建**，Monado 起不来；所以只在回放期间设 |
| `PICO_SWAN_IMU` | `1` | 读 IMU（要 `drv_imu` 流时） |
| `PICO_SWAN_SIM_LOG_DIR` | 运行目录 | 驱动把 `drv_imu.jsonl`、`drv_events.jsonl` 写到这里。目录要已存在，`psl` 用户可写 |
| `PICO_SWAN_SIM_IMU_WAIT_MS` | 可不设 | 每帧最多等多久读齐 IMU 样本，默认 5000；等不到时 `drv_events.jsonl` 里有 `imu_incomplete` |
| `PICO_SWAN_SIM_CLOCK_SOCKET` | 可不设 | 帧时钟套接字，默认 `$XDG_RUNTIME_DIR/pico_swan_simclock`（`/run/user/1000/pico_swan_simclock`） |

用 drop-in 加 `EnvironmentFile=` 的办法**实测可用**：测试里用的是 rootfs 中 compositor 测试包已有的 `monado.service.d/20-psl-sim.conf`（`EnvironmentFile=-/run/psl-comptest-env/monado-sim.env`），往那个文件写上面这些变量和数据源的变量。devtools 自己的包可以叠一个同样写法的 drop-in（比如 `30-psl-replay.conf` 读 `/run/psl-simulator/monado.env`；这个文件名的没有测，写法相同）。回放前写文件、回放后删掉，并在两头各 `systemctl --user stop monado.service`（下一个客户端连上时按新环境启动；实测停得下来、再连能起来）。去掉 `PICO_SWAN_SIM_CLOCK` 那一行时，应用报“连不上帧时钟”并以 1 退出（实测）。

`monado.service` 是套接字激活的：房间应用连上 `monado.socket` 时它才启动，驱动这时才创建帧时钟套接字。房间应用是先建会话、再连帧时钟的，顺序没有问题（实测）。应用不给 `--runtime` 时经 OpenXR loader 和 `/etc/xdg/openxr/1/active_runtime.json` 找到 Monado（实测）。

有图形会话时不要设 `XRT_COMPOSITOR_NULL=1`（见 compositor 的对接说明）；没有显示设备时 `psl-xr-env` 会自己设它，房间应用在 null 合成器上照样能跑渲染方式（容器里验证的就是这种）。

### 2.4 跑房间应用

以 `psl` 用户、`XDG_RUNTIME_DIR=/run/user/1000`：

```bash
mkdir -p /tmp/run1
psl-room-app --room /tmp/rec/room.json --out /tmp/run1 --render --shot-every 20
psl-sim seal /tmp/run1 /tmp/rec --backend copro-sim
psl-sim check /tmp/rec /tmp/run1
psl-sim check-render /tmp/rec /tmp/run1
```

- 应用自己推进帧时钟：每一帧开始时往套接字发一次 `step`，后端把下一帧的数据写进队列，驱动读一遍，应用再取位姿、画图、交帧。录制放完（`step` 回答“结束”）应用自己退出，退出码 0。所以**不需要别的进程来推进时间**，也不需要知道一帧在客体里要算多久。
- 标准输出最后一行：`psl-room-app: <帧数> frames, <事件数> events, <秒> s wall (<帧率> frames/s), frame-stepped clock, inputs <摘要前 12 位>`。渲染方式开头还有一行 `psl-room-app: rendering <w>x<h> per eye (recommended …), format …, Vulkan device "…"`。
- 出错时标准错误有一行 `psl-room-app: <原因>`，退出码 1。常见的：连不上帧时钟（Monado 没设 `PICO_SWAN_SIM_CLOCK`）、运行时没有需要的扩展、会话没到 focused。
- `--out` 目录里得到 6 条观察 / 事件流、`run.json`、`shots/`。`PICO_SWAN_SIM_LOG_DIR` 指向同一个目录时，驱动的两条流也在里面（Monado 停掉之后才写完，所以 **`seal` 之前先停 `monado.service`**）。
- `seal` 给目录补上清单；`check` 对录制核对数值和事件；`check-render` 核对存下的图。三个命令成功返回 0，不一致返回 1，用法或文件问题返回 2，最后一行是 `=> PASS` 或 `=> FAIL (n)`。
- 同一段录制回放两次后 `psl-sim compare <运行 1> <运行 2>`：按帧推进时要求逐条相同。

软件渲染下的耗时：容器里（本机 CPU，当时还有别的构建在跑）320×240 的 1023 帧用了约 52 秒，每秒约 20 帧。**QEMU（TCG）里实测每帧约 1 秒**（每只眼 222×480，80 帧用 82–117 秒，比原生慢约 20 倍；详见 [qemu.md](qemu.md)）。默认的眼缓冲是推荐尺寸除以 8 / 4 / 2 / 1 里宽度仍不小于 320 的最小一档：bypass 档位下推荐尺寸是 1776×3840，默认就是 444×960，TCG 里估计每帧 4 秒左右（没有量）；嫌慢用 `--eye-size 222x480`，或不带 `--render` 跑无头方式（观察流和事件流与渲染方式逐条相同）。

要对合成器的输出截屏时用 `--hold-frames A,B,.. --hold-dir DIR`：应用交完第 N 帧后打印 `psl-room-app: holding frame N` 并等 `DIR/release-N` 出现，其间屏上稳定下来的就是第 N 帧；`--shot-frames A,B,..` 指定存哪些帧的眼图。截屏用 `psl-sim check-screen <录制> <运行> <帧> <截屏.ppm>` 检查（只适用于 bypass 档位）。

### 2.5 按实时推进

录制用 `psl-sim record … --advance realtime` 生成，Monado 设 `PICO_SWAN_SIM_CLOCK=realtime` 和 `PICO_SWAN_TIME_OFFSET_NS=7000000000`（copro-sim 的时钟偏移，默认 7 s），应用加 `--frame-sleep-us 4000`，检查用 `psl-sim check-realtime`。软件渲染每帧要几秒的环境里实时方式没有意义，客体里建议只用按帧推进。

## 3. 相机帧（给 M3）

```bash
psl-sim camera /tmp/rec /tmp/camera --renderer /usr/bin/psl-camrender
```

输出目录就是 Stage B 模型 `frame-mr-camera=dir:<目录>` 要的那种。它在**宿主**上给 QEMU 用，不是客体里的东西：要么在宿主上直接跑仓库里的 `simulator/tools/psl-sim`，要么 `psl` 提供一个宿主侧的入口。格式和差异见 [camera.md](camera.md)。

## 4. 建议的 `psl` 命令

只是建议，名字你们定：

| 命令 | 做什么 |
|---|---|
| `psl sim record <场景> <录制目录>` | 宿主：`psl-sim room` + `psl-sim record` |
| `psl sim replay <录制目录> <运行目录> [--render]` | 把录制送进客体，按 2.2–2.4 配环境、跑应用、停 Monado、`seal`，把运行目录取回宿主 |
| `psl sim check <录制目录> <运行目录>` | `psl-sim check`（渲染过的再加 `check-render`） |
| `psl sim compare <运行 1> <运行 2>` | `psl-sim compare` |
| `psl simtest` | （后来实际做成的不是这个：`psl simtest` 在 psl 的虚拟设备里装 `psl-simulator`，按第 2 节回放、判定，`--backend copro-sim\|vivian-qemu`、`--scenario`。宿主整链回归由 `psl monado replay` 做，下面这段是当时的建议原文。）宿主上的整链回归：`simulator/tests/run.sh`（在 monado-pico 构建容器里，约 2 分钟；2026-12-14 起默认经 `psl monado replay` 在 Builder VM 的 SDK 根里，不用 Docker），日志里有一行 `M4 replay: ALL OK`（Builder VM 方式下它后面还有 psl 的状态行） |

## 5. 实测结论和还没验证的

1. **已实测**（QEMU 客体，compositor 的测试 rootfs，window 和 lease 两条路径，见 [qemu.md](qemu.md)）：systemd 单元加 drop-in 的启动方式、套接字激活的 Monado、`psl` 用户的权限、经 OpenXR loader 加载运行时。**没验证**：打成 `psl-simulator` 包之后的路径（测试里程序放在 `/opt/psl-sim/`）、`psl` 命令。
2. **已实测**：经真正的合成器上屏时，应用交的投影层和合成器上屏用的是同一组视图位姿，重投影是恒等变换；截屏里物体的位置与眼图相差不到 0.35 个眼图像素，注视和抓起的变化能从截屏判定。只测了 bypass 档位、三帧。
3. **已实测**：帧时钟跟应用的帧走。应用停住时合成器继续重复上屏，模拟时间不动；合成器比应用慢、漏掉应用的帧时，观察流和事件流也不受影响。帧号带里的数字是 Monado 合成器的帧计数，不是应用帧号；截屏对应哪个应用帧要靠 `--hold-frames`（见 2.4），不停住时从截屏本身查不到。
4. 逐条相同只在同一个 `monado-service` 构建之间成立：构建容器里编的 Monado 和包里的 Monado 在注视方向、视图位姿上有 1e-7 量级的末位差异（远小于 `check` 的容差）。比较两次运行前先确认是同一个包。
5. QEMU 里的 Vivian 模型能回放录制了，房间应用在它上面跑通。写这一条时（第六阶段）和 copro-sim 不是逐条相同（注视读不到、IMU 被读到的帧不同）。第七阶段驱动改为等齐这一帧的 IMU、模型加了眼动服务名之后，8 条流逐条相同，见 [qemu-vivian.md](qemu-vivian.md)。接口见 [backend-replay.md](backend-replay.md) 第 6 节。
