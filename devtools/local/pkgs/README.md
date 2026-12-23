# local 包

> 这些包打包或配置的是**逆向分析得来的代码**（`work/pico-copro`、`work/monado-pico`），`license=('LicenseRef-PSL-local-research')`。

| 目录 | 包 | 源码（构建时从 WORK 复制，原目录不改） | check() |
|---|---|---|---|
| `pico-copro/` | `pico-copro` | `work/pico-copro`：`libpicocopro.{a,so.0}`、头文件 `/usr/include/pico-copro/`、`pico-copro.pc`、`/usr/bin/copro-cli` | `make check`（232 项主机单元测试） |
| `psl-copro-sim/` | `psl-copro-sim` | `work/monado-pico/sim/{sim.c,shim.c,mini.h,proto.h}`：`/usr/bin/copro-sim`、`/usr/lib/psl-copro-sim/shim.so`、`/usr/bin/psl-copro-env`、`psl-copro-sim.service` | 冒烟测试：模拟器 + 垫片、记录写 stdout、记录文件轮转、psl-copro-env 找不到程序时报错（每步有超时，EXIT trap 收拾 copro-sim） |
| `monado-pico/` | `monado-pico` | `work/monado-pico/monado`（Monado v25.1.0 + pico_swan 工作树）+ `work/pico-copro`（PICO_COPRO_DIR） | `tests_pico_swan` 两组（`ctest --no-tests=error`）+ 用 psl-copro-sim 跑隐藏用例 `[sim]`（各 120 秒上限） |
| `psl-emu-copro/` | `psl-emu-copro`（any） | 只有配置：各后端的 Monado 环境文件、psl-copro-sim.service 的 drop-in、安装脚本；依赖 psl-emu-guest、psl-copro-sim、monado-pico、pico-copro | 环境文件格式、安装脚本的逻辑（桩函数） |
| `psl-simulator/` | `psl-simulator` | `work/simulator`：`app/`（房间应用）、`render/`（相机渲染器）、`tools/psl-sim`、`psl_sim/`、`scenarios/`；另带本目录的回放助手 `psl-sim-replay` 和两个 drop-in | 用包里的 `psl-sim` 生成房间和一段录制并 validate、同一场景录两次 `replay.bin` 逐字节相同、`psl-camrender` 渲染相机帧、`psl-room-app` 不给参数时报用法 |
| `psl-emu-vivian/` | `psl-emu-vivian` | Stage B 的导出目录 `stageb-qemu/out/export/emu`：与后端内核配套的模块树（含协处理器驱动）、`modules.list`；另带本目录的加载脚本、`psl-copro-vivian.service`（只在 `/etc/psl/emulator` = vivian-qemu 时运行）、udev 规则 | 加载脚本和安装脚本的语法检查、`loader-test.sh`、单元的运行条件 |

`psl-copro-sim` 另外从 `work/simulator/backend` 取两个头文件（`psl_replay.h`、`psl_simclock.h`）：copro-sim 用 `-DCOPRO_SIM_REPLAY` 编译，
环境里有 `COPRO_SIM_REPLAY=<replay.bin>` 时回放录制（check() 的第 5 步：读不了录制时拒绝启动）。`psl-simulator` 是可选的标准包
（`pkg.OPTIONAL_DIRS`）：`work/simulator/app` 在时 `psl pkg build --all` 才构建它；它不依赖别的本地包。

构建（`--all` 按依赖顺序构建全部标准包，`pkgs/` 的两个原创包也在内）：

```bash
bin/psl pkg build --all
# = pkgs/psl-devkit local/pkgs/pico-copro local/pkgs/psl-copro-sim local/pkgs/monado-pico pkgs/psl-emu-guest local/pkgs/psl-emu-copro
```

`psl-emu-vivian`（导出目录在时）和 `psl-simulator`（`work/simulator/app` 在时）是可选的标准包，排在上面这些后面（`pkg.OPTIONAL_DIRS`）。

`psl pkg build` 只给 `local/` 下的 PKGBUILD 挂 WORK，而且只挂 `work/pico-copro`、`work/monado-pico`、`work/simulator`
和 Stage B 的导出目录（`pkg.WORK_SOURCES`；只读，
`PSL_WORK=/psl/work`）；WORK 的其它内容（固件、OTA、stageA、`devtools/out/keys`）不进构建环境（默认是 Builder VM 的一次性 chroot，Docker 后端是容器）。复制源码时不带点文件/点目录
（`.git`、`.DS_Store`、`.*.swp`）、编辑器备份、构建目录和构建产物：它们不进包，也不影响版本。

## 模拟器里怎么装

`psl devkit install --profile emu` 装 `psl-devkit` + 后端描述文件的 `guest_packages`（copro-sim 后端：
`psl-emu-guest`、`psl-emu-copro`）。`psl-emu-copro` 把其余本地包都作为依赖拉进来（`copro-cli` 在 pico-copro 里，
`psl copro` 要用）。它的环境文件按 `/etc/psl/emulator` 由 psl-emu-guest 选择：

| 后端 | `/usr/lib/psl-emu-guest/monado-env/<后端>.env` |
|---|---|
| `copro-sim` | `LD_PRELOAD=/usr/lib/psl-copro-sim/shim.so`、`COPRO_SIM_DIR=/run/copro-sim`、`PICO_COPRO_SYSFS=/run/copro-sim/sysfs/`、`PICO_SWAN_SOURCE=sim`、`PICO_SWAN_ENABLE=1`、`XRT_COMPOSITOR_NULL=1`、`XRT_NO_STDIN=1` |
| `none` | `PICO_SWAN_SOURCE=synthetic`、`PICO_SWAN_ENABLE=1`、`XRT_COMPOSITOR_NULL=1`、`XRT_NO_STDIN=1`（copro-sim 的 `ExecCondition` 不放行） |
| `vivian-qemu` | `PICO_SWAN_SOURCE=device`、`XRT_COMPOSITOR_NULL=1`、`XRT_NO_STDIN=1`（真正的 `/dev/lq`，不用垫片） |

`XRT_NO_STDIN=1`：monado-service 不是经 socket 启动时（手动运行、自定义单元）也不去 epoll stdin；socket 启动时本来就不读，
设了无害。安装脚本只在模拟器里启用 `psl-copro-sim.service`（drop-in 的 `ExecCondition=psl-emu-backend --is copro-sim`
让它只在 copro-sim 后端运行）和全局的 `monado.socket`，升级时重做，卸载时只撤销自己做过的（记在
`/var/lib/psl-emu-copro/enabled`）。真机上不装 psl-emu-guest / psl-emu-copro：Monado 走 `device` 数据源。

## 补丁（只改构建时的副本）

- `psl-copro-sim/copro-sim-transcript.patch`：copro-sim 的记录参数 `-` = stdout（服务把记录交给 journald），写文件时有大小上限
  `COPRO_SIM_TRANSCRIPT_MAX`（默认 4 MiB，超过就改名 `.1` 重新开始）。位姿本身不写记录，500 Hz 下记录不增长（运行时检查实测）；
  增长只来自客户端操作，上限和 journald 兜底，`/run`（内存）里不会无限增长。
- `monado-pico/monado-graceful-signals.patch`：上游 v25.1.0 的 monado-service 没有任何信号处理（`ipc_server_process.c` 里没有
  `sigaction`/`signal` 调用），SIGINT / SIGTERM 按默认动作直接结束进程，设备不销毁，pico_swan 发不出 STOP（真机上 Vivian 会一直跟踪）。
  补丁让 SIGINT / SIGTERM 走正常的关闭流程；`systemctl --user stop monado.service` 同样受益。建议并进 `work/monado-pico` 的补丁。
- `monado-pico/frame-mark-band.patch` + `psl_frame_mark.h`（2026-12-12 从 `work/compositor/pkgs/monado-pico/` 合并，内容相同）：测试模式下在最终上屏的
  图像左上角画帧号标记带，只认 `monado-service` 的环境变量 `PSL_FRAME_MARK=1`，默认关闭；`psl displaytest` 用它。基础仓库里带这个补丁的
  版本是 `25.1.0-7`（`25.1.0-5`、`-6` 是不带它的旧内容；合成器那边同名的包 `25.1.0-5` 内容不同，不要混）。
- `monado-pico/dfs-encode.patch` + `psl_dfs.h` + `psl_dfs_meta.h`（2026-12-12 从 `work/compositor/pkgs/monado-pico/` 合并，与那边 `25.1.0-8` 的三个文件逐字节相同）：DPU 模式的 DFS 编码和帧内元数据行，**实验格式**（只照 AP 侧一份格式记录实现，没有原厂帧或真机验证）。默认关闭，`PICO_SWAN_DFS=1` 且链路模式是 dpu 时生效；`psl displaytest --link dpu` 用它。进基础仓库时的版本是 `25.1.0-20`：这边的 pkgrel 从 20 起编，和合成器那边顺序编的号错开。**截至 2026-12-12 基础仓库还没有重建**：锁（`base/versions.lock`）和仓库里仍是不带它的 `25.1.0-7`，`psl repo verify` 因此报“monado-pico：输入与锁不同”（`psl selftest` 的 `repo` 步骤跟着失败）。重建要 `psl repo build --update-lock`，而 `lib/pico-copro`、`monado/pico-swan` 那时正被别的会话改着（`psl-copro-sim` 的输入也与锁不同），所以先没有做，等那边的输入定下来再一起重建。`psl displaytest --link dpu` 不依赖基础仓库里的这个包：它装的是 `psl pkg build local/pkgs/monado-pico` 建在 `psl-local` 里的 `25.1.0.r<时间>-1`。合成器那边后来又往 `psl_dfs.h`、`psl_dfs_meta.h` 里加了 MR 透视（它的 `25.1.0-9`、`-10`），这边没有跟。
- `monado-pico/mr-alpha.patch` + `psl_mr.h`、`mr-layer-alpha.patch`、`vk-cmd-timeout-cleanup.patch`（2026-12-12 从 `work/compositor/pkgs/monado-pico/` 的 `25.1.0-12` 合并，
  `psl_dfs.h`、`psl_dfs_meta.h` 也换成了那边的版本）：MR 透视的 Alpha 载体（**实验格式**，`PICO_SWAN_MR=1` 打开，默认关闭）、多图层时保留 Alpha、
  上游“提交并等待”超时那条出错路径的修补（另加 `PSL_VK_CMD_WAIT_ATTEMPTS`）。现在这边的 11 个补丁、5 个新源文件和打的顺序与合成器的配方
  完全相同，由 `tests/unit/test_local_recipes.py` 核对（只改一边测试就失败）；两边的包仍然不同（这边编 Monado 的测试、有 check()、版本串不同），
  所以版本号仍然错开：合成器顺序编号（到 `-12`），基础仓库里这边从 `25.1.0-20` 起。合并后 `psl pkg build` 的 check() 通过
  （`ctest -R pico_swan` 2 组、`[sim]` 用例 413 个断言；构建副本的 `logs/closeout/pkg-build-monado-20261212-101711.log`）。
  上面 DFS 那一条里“基础仓库还没有重建”的状态已经过去：基础仓库的锁在同一天更新到了 `25.1.0-20`（`base/versions.history` 里有说明）。
- `monado-pico/locate-views-view-space.patch`（2026-12-12 从那边的 `25.1.0-21` 合并）：上游 `xrLocateViews` 在 VIEW 空间里的视图位姿带着头部运动的残差。
  `monado-pico/layer-color-scale-bias.patch`（2026-12-23 从那边的 `25.1.0-22` 合并，编译选项多 `XRT_FEATURE_OPENXR_LAYER_COLOR_SCALE_BIAS`）：图层的颜色乘数和偏移
  （`XR_KHR_composition_layer_color_scale_bias`，淡入淡出和半透明用），以及上游只画一部分的 equirect2 图层上下颠倒的修补。现在是 13 个补丁、5 个新源文件，
  基础仓库里的版本是 `25.1.0-31`。
- monado-pico 的版本串（`GIT_DESC`）是 `v25.1.0-psl-r<时间>-<pkgrel>`，不含驱动名：日志里的“starting up”行不会让
  “选中了 pico_swan”这类检查误判。

## 版本

local 包的 `pkgver()` 给出 `<上游版本>.r<YYYYMMDD>.<HHMMSS>`：复制来的源码和本目录里配方文件最新的修改时间（UTC）。
`psl pkg build` 另外按内容决定（见 `psl/pkg.py`）：输入（配方 + 复制来的源码 + SDK + 本地依赖的版本）没变就不构建、
版本不变；变了而时间没变新（例如从备份恢复的文件）就沿用登记的版本、pkgrel 加 1。所以版本只升不降，`pacman -S --needed`
总能拿到新内容。

## 运行时检查（容器级）

`tests/runtime-check.sh` 在一次性的 SDK 环境里（目标的用户空间，没有内核和 systemd）检查。默认是 Builder VM 的 SDK 根上的一次性
chroot（2026-12-14 起，不用 Docker；`run-runtime-check.py` 在里面放一个 `/run/systemd/container`，让安装脚本像在容器里一样认为
“不是模拟器”），`PSL_BUILD_BACKEND=docker` 时用原来的 `psl-sdk` 容器。阶段 A 的 rootfs 现在预装了合成器的 `monado-pico` 和
`psl-compositor`（带着 psl 的 linger）：第 0 步把 rootfs 里已有的被测包换装成 psl-local 的构建并记成依赖（pacman 装依赖时不会换掉
已装的包，不换的话测的是 rootfs 那份），第 2 步核对被测包的版本都等于 psl-local 里的；rootfs 的 linger 测时挪开、测完放回。
2026-12-14 禁用 Docker 跑过：82 条 PASS、0 条 FAIL，约 25 秒。检查的内容：

1. 不是模拟器时装 psl-emu-guest 只装文件（不启用单元、不设 linger）；
2. 模拟器里**只点名装** `psl-devkit psl-emu-guest psl-emu-copro`（与 `psl devkit install --profile emu` 相同），依赖带进
   pico-copro、psl-copro-sim、monado-pico；文件、单元、安装脚本启用的单元和 linger、pacman 钩子选好的环境；
3. `systemd-analyze verify`、ELF 的 NEEDED ⊆ depends 和 RELRO + BIND_NOW、照单元起 copro-sim、
   `psl-copro-env copro-cli lookup`、psl-copro-env 找不到程序时的报错；
4. 只用选好的环境文件起 monado-service（stdin = /dev/null）：monado-ctl、`psl-app-run` + `tests/xr-probe.c`
   （无头 OpenXR 会话读位姿）、记录不增长、SIGINT/SIGTERM → STOP；
5. 升级时重新启用、卸载只撤销自己做过的（管理员启用的 monado.socket 和 linger 不动）。

```bash
python3 local/pkgs/tests/run-runtime-check.py      # 用 out/repo/psl-local；退出码 0 = 全部通过
```

socket 激活、systemd 下的 ExecCondition、9p 挂载、开机时的 linger 只能在启动的模拟器里验证（psl selftest）。
