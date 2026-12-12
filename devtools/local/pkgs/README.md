# local 包（只在本地，绝不发布）

> 这些包打包或配置的是**逆向分析得来的代码**（`work/pico-copro`、`work/monado-pico`），`license=('LicenseRef-PSL-local-research')`。
> 只能在本机和本机的模拟器里使用：不要发布、上传，不要放进公开仓库或公开的软件源；`psl-local` 仓库同理。

| 目录 | 包 | 源码（构建时从 WORK 复制，原目录不改） | check() |
|---|---|---|---|
| `pico-copro/` | `pico-copro` | `work/pico-copro`：`libpicocopro.{a,so.0}`、头文件 `/usr/include/pico-copro/`、`pico-copro.pc`、`/usr/bin/copro-cli` | `make check`（232 项主机单元测试） |
| `psl-copro-sim/` | `psl-copro-sim` | `work/monado-pico/sim/{sim.c,shim.c,mini.h,proto.h}`：`/usr/bin/copro-sim`、`/usr/lib/psl-copro-sim/shim.so`、`/usr/bin/psl-copro-env`、`psl-copro-sim.service` | 冒烟测试：模拟器 + 垫片、记录写 stdout、记录文件轮转、psl-copro-env 找不到程序时报错（每步有超时，EXIT trap 收拾 copro-sim） |
| `monado-pico/` | `monado-pico` | `work/monado-pico/monado`（Monado v25.1.0 + pico_swan 工作树）+ `work/pico-copro`（PICO_COPRO_DIR） | `tests_pico_swan` 两组（`ctest --no-tests=error`）+ 用 psl-copro-sim 跑隐藏用例 `[sim]`（各 120 秒上限） |
| `psl-emu-copro/` | `psl-emu-copro`（any） | 只有配置：各后端的 Monado 环境文件、psl-copro-sim.service 的 drop-in、安装脚本；依赖 psl-emu-guest、psl-copro-sim、monado-pico、pico-copro | 环境文件格式、安装脚本的逻辑（桩函数） |

构建（`--all` 按依赖顺序构建全部标准包，`pkgs/` 的两个原创包也在内）：

```bash
bin/psl pkg build --all
# = pkgs/psl-devkit local/pkgs/pico-copro local/pkgs/psl-copro-sim local/pkgs/monado-pico pkgs/psl-emu-guest local/pkgs/psl-emu-copro
```

`psl pkg build` 只给 `local/` 下的 PKGBUILD 挂 WORK，而且只挂 `work/pico-copro` 和 `work/monado-pico`（只读，
`PSL_WORK=/psl/work`）；WORK 的其它内容（固件、OTA、stageA、`devtools/out/keys`）不进容器。复制源码时不带点文件/点目录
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
- monado-pico 的版本串（`GIT_DESC`）是 `v25.1.0-psl-r<时间>-<pkgrel>`，不含驱动名：日志里的“starting up”行不会让
  “选中了 pico_swan”这类检查误判。

## 版本

local 包的 `pkgver()` 给出 `<上游版本>.r<YYYYMMDD>.<HHMMSS>`：复制来的源码和本目录里配方文件最新的修改时间（UTC）。
`psl pkg build` 另外按内容决定（见 `psl/pkg.py`）：输入（配方 + 复制来的源码 + SDK + 本地依赖的版本）没变就不构建、
版本不变；变了而时间没变新（例如从备份恢复的文件）就沿用登记的版本、pkgrel 加 1。所以版本只升不降，`pacman -S --needed`
总能拿到新内容。

## 运行时检查（容器级）

`tests/runtime-check.sh` 在一次性 SDK 容器里（目标的用户空间，没有内核和 systemd）检查：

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
