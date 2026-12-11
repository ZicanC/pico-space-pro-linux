# @PSL_NAME@

> **只在本地使用。** 这个项目由 PSL 的 local 模板 `copro-client` 生成，链接 **pico-copro**——一个按静态分析
> （逆向）写出来的 Vivian 协处理器协议库（LiteRPC / LiteQueue），未经真机验证。基于它的代码只在本地使用，
> 不提交、不推送、不发布。与 PICO / 字节跳动无关。

最小的 pico-copro 客户端（C11 + CMake）：经追踪服务 `brpc_tracking_svr` 启动头部追踪（原厂顺序：setProperty →
4 个 createDataChannel → START），从 LiteQueue `SlamDataQueue` 读最新的头部位姿并打印，结束时发 STOP。
相当于 `copro-cli pose` 的精简版，适合作为直接和协处理器打交道的程序的起点（正常的应用应该走 OpenXR，见 `openxr-app` 模板）。

## 文件

| 文件 | 作用 |
|---|---|
| `main.c` | 启动追踪、读 `SlamDataQueue`、打印位姿、STOP；模拟器里自动经 `psl-copro-env` 重新执行（见下） |
| `CMakeLists.txt` | 找 `pico_copro.h` 和 `libpicocopro`（优先静态库，部署的程序不依赖 `libpicocopro.so`） |
| `psl.json` | `sdk_deps: ["pico-copro"]`：`psl build` 先把本地包 pico-copro 装进 SDK 容器；`target_deps` 也带上它（附带 `copro-cli`，便于对照） |
| `PKGBUILD` | 打包（`makedepends` 含 pico-copro）；如果链接的是 `libpicocopro.so`，把 `pico-copro` 加进 `depends` |

## 前提

- 本地仓库里要有 pico-copro 包：`psl pkg build local/pkgs/pico-copro`（`psl pkg list` 查看）。
- 模拟器：协处理器后端 `copro-sim`（默认）+ `psl devkit install`（装 `psl-copro-sim`，提供 copro-sim 服务和 `psl-copro-env`）。
- 真机：原厂内核模块已加载、Vivian 已启动，并且需要 root（设备节点权限）；先按 pico-copro README 的“真机测试顺序”用
  `copro-cli` 逐步确认。会向协处理器下发命令的操作（START/STOP）在真机上要格外小心，可以先用 `--no-start` 只读。

## 常用命令

```bash
psl build                                 # SDK 里编译（先装 sdk_deps 里的 pico-copro）
psl run -- --count 50                     # 模拟器里：启动追踪 → 打印 50 个位姿 → STOP
psl run -- --no-start --count 50          # 只读：另一个客户端（例如 Monado 的 pico_swan 驱动）已在追踪时用
psl copro pose 20                         # 对照：目标上的 copro-cli
psl logs -u psl-copro-sim.service         # 模拟器：copro-sim 收到的命令（START/STOP、createDataChannel）
```

## 输出

```
POSE n=<序号> ts=<Vivian 时钟，纳秒> pos=<x>,<y>,<z> quat=<x>,<y>,<z>,<w> status=<s> conf=<c>
```

pico-copro 默认已把原始位姿换到原厂交给应用的坐标基（OpenXR 约定：右手系、+Y 向上、−Z 向前，单位推测是米）；
`status=1` 表示在追踪。`ts` 是协处理器的时钟，不是主机时钟（换算见 pico-copro 的 `pc_time_*`）。

| 选项 | 默认 | 含义 |
|---|---|---|
| `--count N` | 20 | 打印多少个位姿；0 = 一直到 Ctrl-C / SIGTERM |
| `--no-start` | 关 | 不发 START/STOP，只读队列（队列必须已经存在） |
| `--interval-ms MS` | 20 | 两次打印之间的间隔 |
| `--timeout-ms MS` | 5000 | 连接追踪服务的超时；超过这么久没有新位姿就报错退出 |

退出码：0 成功；1 读队列出错；2 参数错误；3 连不上追踪服务 / 启动追踪失败 / 打不开队列；4 超时没有新位姿；130 被中断。

## 模拟器里的 LD_PRELOAD 垫片

模拟器里没有真的 `/dev/literpc*`、`/dev/lq`：copro-sim 在用户态模拟协处理器，客户端要经 LD_PRELOAD 垫片把这些设备
转给它，`psl-copro-env <命令>` 负责设置（`LD_PRELOAD`、`COPRO_SIM_DIR`、`PICO_COPRO_SYSFS`）。程序启动时如果发现
`/etc/psl/emulator` 的内容是 `copro-sim` 而垫片还没设置，就自动经 `psl-copro-env` 重新执行自己（和 `psl copro` 对
`copro-cli` 的处理一样）；设置环境变量 `PSL_COPRO_CLIENT_NO_REEXEC=1` 可以关掉这个行为。

## 其它

- 新增源文件：加到 `CMakeLists.txt`，并加到 `PKGBUILD` 的 `source=()`（`sha256sums` 加一个 `SKIP`）。
- 直接在本目录运行 `makepkg` 时它会用 `./src`、`./pkg` 当工作目录（`makepkg -c` 会删掉它们），所以不要把源码放进 `src/`。
