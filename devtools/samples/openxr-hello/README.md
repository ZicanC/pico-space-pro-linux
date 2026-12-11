# openxr-hello

由 PSL 模板 `openxr-app` 生成的**无头 OpenXR 客户端**（C11 + CMake）：不需要任何图形 API，用 `XR_MND_headless`
建实例和会话，每帧用 `xrLocateSpace(VIEW, LOCAL)` 读头部位姿并打印一行。用来确认“运行时 → 追踪 → 应用”这条链路通了，
也是写真正应用的起点。

## 文件

| 文件 | 作用 |
|---|---|
| `main.c` | 全部代码：建实例/会话、帧循环、`locate_and_print()`（每帧的工作，调试时在这里下断点）、`--check` |
| `CMakeLists.txt` | 用 pkg-config（`openxr`）链接 OpenXR loader；警告全开（`-Wall -Wextra -Wpedantic …`） |
| `psl.json` | psl 的项目清单：构建方式、运行文件、依赖、部署目录（字段见下文） |
| `PKGBUILD` | 打成 pacman 包（`psl pkg build`），装到 `/usr/bin/openxr-hello` |
| `.gitignore` | 忽略 `build-psl/`（psl build 的输出）和 makepkg 产物 |

## 常用命令

```bash
psl build                                  # 在 SDK 容器里编译（Debug：-g -O0）→ build-psl/install/bin/openxr-hello
psl build --release                        # RelWithDebInfo（-O2 -g）
psl run -- --frames 150 --check            # （先 build + deploy）在目标上运行，退出码原样返回
psl run -- --frames 150 --check --space stage         # 同上，位姿相对地面（STAGE）：y ≈ 站立高度
psl gdb --batch -b locate_and_print -- --frames 30    # 目标上 gdbserver + SDK 里 gdb：断点、回溯（Debug 和 --release 都行）
psl strace --summary -- --frames 5         # 目标上 strace -c
psl deploy                                 # 只推送到目标 ~/apps/openxr-hello
psl logs --user-unit monado.service        # 运行时（Monado）的日志
```

目标上需要 OpenXR 运行时，由模拟器后端（或真机上的运行时包）提供：`psl devkit install` 装 `psl-devkit` 和当前后端
要求的包。只在本地的 copro-sim 后端会装 Monado 和模拟协处理器；公开的 `none` 后端没有 OpenXR 运行时，程序会以退出码 3
结束（见 devtools README §8）。`psl.json` 的 `target_deps`（`psl-devkit`）缺了的话 `psl deploy` 会自动装。
SDK 容器里没有运行时，在那里直接运行也会得到明确的错误（退出码 3）。

## 输出

标准输出只有下面几种行（便于脚本解析），进度和错误都在标准错误：

```
RUNTIME version=<主.次.补丁> name=<运行时名字>
SYSTEM id=<id> vendor=0x<厂商> orientation_tracking=<0|1> position_tracking=<0|1> name=<系统名>
POSE frame=<n> t=<XrTime，纳秒> flags=0x<XrSpaceLocationFlags> pos=<x>,<y>,<z> quat=<x>,<y>,<z>,<w>
CHECK PASS frames=<完成>/<请求> tracked=<帧数> (<百分比>%) moved=<米> m path=<米> m
CHECK FAIL <原因>: frames=… tracked=… moved=… path=…
```

- `flags`：`0x1` 姿态有效、`0x2` 位置有效、`0x4` 姿态被追踪、`0x8` 位置被追踪；`0xf` = 全部（VALID+TRACKED）。
- 坐标：OpenXR 约定，米，右手系，+Y 向上，−Z 向前。数字总是定点小数（`%.6f`），不会出现 `nan`/指数。
- `moved` = 被追踪帧里离第一帧位置最远的距离，`path` = 相邻帧位移之和。

## 选项与退出码

| 选项 | 默认 | 含义 |
|---|---|---|
| `--frames N` | 100 | 跑多少帧；0 = 一直跑到 Ctrl-C / SIGTERM |
| `--check` | 关 | 至少 80% 的帧 VALID+TRACKED，且位置移动超过 1 cm，才退出 0；打印 `CHECK PASS` / `CHECK FAIL` |
| `--timeout-ms MS` | 10000 | 等系统（HMD）就绪、等每个会话状态的最长时间 |
| `--hz HZ` | 72 | 运行时不给帧时序时（见下）自己按这个频率走帧 |
| `--space local\|stage` | local | 位姿的参照空间；`stage` 以地面为原点（高度≈站立身高） |

退出码：0 成功；1 OpenXR 调用出错（包括被 SIGINT/SIGTERM 中断后没能正常收尾）；2 参数错误；3 没有可用的运行时/系统
（没装运行时、运行时没有 `XR_MND_headless`、服务没起来、没有 HMD）；4 `--check` 判据不满足；130 被 SIGINT/SIGTERM 中断
且已正常收尾。收尾的结果（`clean shutdown` 或出错原因）总会打印在标准错误里。

## 帧循环

`XR_MND_headless` 规定无头应用“不需要调用 `xrWaitFrame`、`xrBeginFrame`、`xrEndFrame`”。程序用第一次 `xrWaitFrame`
判断运行时属于哪一种：

- 给出了预测显示时间（`predictedDisplayTime > 0`）：运行时给无头会话也跑帧循环，程序每帧走正常的
  `xrWaitFrame` → `xrBeginFrame` → 在预测显示时间定位 → `xrEndFrame`（0 个图层）。`xrBeginFrame` 的任何成功码
  （`XR_SUCCESS`、`XR_FRAME_DISCARDED`、`XR_SESSION_LOSS_PENDING`）都算开始了一帧。
- 没有给显示时间（`predictedDisplayTime == 0`）：运行时不给无头会话跑帧循环。程序从此**不再调用**这三个函数，
  按 `--hz` 自己走帧，用 `XR_KHR_convert_timespec_time` 换算的“当前时刻”去 `xrLocateSpace`。不会故意调用一个注定
  出错的 `xrBeginFrame` 去试探。

标准错误里有一行说明走的是哪一种，结束时的统计行（`frame loop: …`）也会再写一次。

## Monado 无头会话的实际行为（v25.1.0，已对照源码 `src/xrt/state_trackers/oxr/oxr_session.c`）

- 没有合成器的会话里 `xrWaitFrame` 只把 `shouldRender` 设成 `XR_FALSE` 就立即返回，**不填** `predictedDisplayTime`/
  `predictedDisplayPeriod`，也不登记这一帧（所以没有可以开始的帧，`xrBeginFrame` 会返回 `XR_ERROR_CALL_ORDER_INVALID`）。
  上面的第二种情况说的就是它。
- `xrBeginSession` 忽略 `primaryViewConfigurationType`（程序仍然传一个 `xrEnumerateViewConfigurations` 给出的值，优先双目）。
- `LOCAL` 空间在 Monado 里是**每个应用一个**、建在创建时刻的头部位置（只保留偏航）。所以 `VIEW` 相对 `LOCAL` 的位置
  从 (0,0,0) 附近开始，高度 y ≈ 0；要看离地高度用 `--space stage`（自测 `psl selftest` 就是这样跑的）。
- 位姿来源：当前运行时给出的头部位姿。模拟器里由后端决定（本地的 copro-sim 后端是一条站立高度 1.6 m 附近慢速
  绕圈的模拟轨迹），真机上是协处理器的追踪结果。

## psl.json

```json
{ "name": "openxr-hello", "version": "0.1.0", "build": "cmake", "run": "bin/openxr-hello", "args": [],
  "sdk_deps": [], "target_deps": ["psl-devkit"], "deploy_dir": "~/apps/openxr-hello", "env": {} }
```

| 字段 | 含义 |
|---|---|
| `name` | 项目名 = 包名 = CMake 目标 = 可执行文件名（小写字母、数字、连字符；`psl new` 不接受 `all`、`install`、`test` 这类 CMake 保留名） |
| `build` | `cmake` / `meson` / `make` / `none` |
| `run` | 相对安装目录（`build-psl/install`，部署后是 `deploy_dir`）的可执行文件；构建后必须是普通文件 |
| `args` | `psl run` 时默认带上的参数（放在命令行 `--` 之后的参数前面） |
| `sdk_deps` | 构建前装进 SDK 容器的包（本地仓库 psl-local 里有就用它，否则用锁定快照） |
| `target_deps` | 目标上需要的包（`psl deploy` 检查并安装） |
| `deploy_dir` | 目标上的部署目录。`psl deploy` 会先删掉它再整体替换，所以只接受 `~/…` 或至少两段的绝对路径，不接受家目录本身、`~/apps`（所有应用的父目录）、`~/.ssh` 这类点目录和系统目录 |
| `env` | 运行时的环境变量 |
| `service` | （可选）systemd 单元名，`psl deploy --pkg` 装包后启用并重启，确认它在运行 |

## 构建细节

- `psl build` 在一次性的 SDK 容器里运行（项目目录挂到 `/work`）：`cmake -G Ninja -DCMAKE_TOOLCHAIN_FILE=/opt/psl-sdk/toolchain.cmake`，
  Debug 时 `-g -O0`，构建目录 `build-psl/debug`（`--release` 是 `build-psl/relwithdebinfo`），安装到 `build-psl/install`
  （安装目录本身就是前缀：`bin/`、`lib/`、`share/`）。新的安装结果先装进 `build-psl/install.new`，确认 `psl.json` 的 `run`
  在里面（是普通文件）之后才整体替换 `build-psl/install`；编译或安装失败时上一次的安装目录原样保留。编译输出都在
  标准错误，`psl build` 的标准输出只有安装目录这一行。SDK 与目标是同一份锁定 rootfs，库和头文件逐包一致。
- 安装后的可执行文件带 `RUNPATH $ORIGIN/../lib`：项目自己的共享库装到 `lib/` 就能在部署目录里找到。
- 部署目录可以随便放（`~/apps/openxr-hello`），程序要找自己的数据文件时按可执行文件的位置找（`$ORIGIN/../share/…`），
  不要依赖编译进去的安装前缀。
- 新增源文件：加到 `CMakeLists.txt` 的 `add_executable`，打包的话也加到 `PKGBUILD` 的 `source=()`（`sha256sums` 加一个 `SKIP`）。
- 版本号在 `psl.json`、`CMakeLists.txt`（`project(... VERSION …)`）和 `PKGBUILD`（`pkgver`）里各有一份，改的时候一起改。
- 直接在本目录运行 `makepkg` 时它会用 `./src`、`./pkg` 当工作目录（`makepkg -c` 会删掉它们），所以不要把源码放进 `src/`。
