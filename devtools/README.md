# PSL 开发工具（devtools）

> 给 PICO Space Linux（PSL，PICO Space Pro 上的“Holo Core 式”开源基础系统）写应用、服务和系统组件用的工具链：
> SDK 容器、虚拟设备（QEMU + 模拟协处理器 + Monado）、部署/运行/日志/调试、镜像工具、项目模板、自检。
> **今天没有真机，全部在虚拟机里运行；同一套命令将来对真机照样适用。psl 永远不刷写设备。**
> 现状（2026-12-15）：macOS 上默认不用 Docker。设备虚拟机是宿主上的原生 QEMU（HVF，见 [docs/native-emu.md](docs/native-emu.md)），
> Linux 构建在 Builder VM 里（见 [docs/builder-vm.md](docs/builder-vm.md)）。只有设了 `PSL_EMU_RUNNER=docker` 或
> `PSL_BUILD_BACKEND=docker` 才要 Docker。下文 §3、§5、§8、§9 里写着 Docker 的段落是 2026-12-11、12-12 的记录。
> 从主仓库运行 `tools/workspace.py psl doctor`。下文的 `bin/psl` 命令以构建副本为例，详见 [工作区指南](../docs/workspace.md)。设计见 [DESIGN.md](DESIGN.md)。

## 0. 快速开始

**宿主要求**（现状）：macOS（Apple Silicon）；`python3` ≥ 3.9（只用标准库）、`ssh`；Homebrew 的 `qemu`（HVF）、`e2fsprogs`、
`gnupg`、`zstd`、`lz4`。Builder VM 要先 `psl builder init` 一次。宿主剩余空间低于 `PSL_BUILDER_MIN_FREE_GB`（默认 8 GB）时它不启动。
Docker 是可选项。非 macOS 宿主默认还走 Docker 后端（原生方式只做了 macOS，见 [docs/native-emu.md](docs/native-emu.md)）。
psl 依赖同一工作区里已经构建好的 `stageA/`（测试内核、PSL initramfs、rootfs 与锁定数据库），
local 包另需 `pico-copro/` 和 `monado-pico/` 的源码。`psl doctor` 会逐项检查。

（2026-12-11 的原文要求 Docker（建议 ≥ 4 核 / 6 GiB）、磁盘 ≥ 15 GiB 和宿主镜像 `psl-alarm-host`，那是 Docker 后端的要求。）

从干净检出开始，完整的开发闭环（`psl selftest` 在它自己的模拟器实例上自动跑同样的流程并逐步判定，见 §5）：

```bash
cd devtools
bin/psl doctor                                   # 宿主检查：原生 QEMU、Builder VM、磁盘、stageA 产物、本地仓库（Docker 可选）
bin/psl builder init                             # 只要一次：Builder VM（Arch Linux ARM，原生 QEMU + HVF）
bin/psl sdk build                                # SDK 根（在 Builder VM 里）：stageA 锁定 rootfs + 锁定的开发包（第一次约 263 秒）
bin/psl pkg build --all                          # 目标包 → 本地 pacman 仓库 out/repo/psl-local
bin/psl build samples/openxr-hello               # 在 SDK 根上的一次性 chroot 里编译样例（原生 aarch64）
bin/psl emu start                                # 虚拟设备：原生 QEMU（HVF）+ 测试内核 + PSL initramfs + stageA rootfs
bin/psl devkit install                           # 开发层 + 后端要求的包（默认 copro-sim 后端：copro-sim、Monado）
bin/psl run samples/openxr-hello -- --frames 150 --check --space stage   # 部署并运行，打印位姿
bin/psl logs --user-unit monado.service -n 50    # 取日志（-u 系统单元、-k 内核、--serial 串口）
bin/psl gdb samples/openxr-hello --batch -b locate_and_print -- --frames 30   # gdbserver + SDK 里的 gdb
bin/psl emu stop
```

或者一条命令跑完以上全部步骤（再加交叉编译、服务打包部署、strace、刷写硬禁用、镜像校验）并逐步判定：`bin/psl selftest`。
它用自己的模拟器实例 `selftest`（SSH 端口 2252，目标 `emu:selftest`），不碰 `emu:default`，结束时（失败时也是）删除
这个实例；`--keep` 保留它，`--quick` 复用已有的包、跳过镜像的全量校验，`--only/--skip/--from` 选步骤。

## 1. 写自己的应用

下面的命令假定已经把 `devtools/bin` 加进 `PATH`（`export PATH="$PWD/bin:$PATH"`，在 devtools 目录里执行），
并且模拟器在运行（§0 最后关掉了它：`psl emu start`；覆盖层里的开发层还在，不用重装）。

```bash
psl new --list                                   # 模板：openxr-app、systemd-service、copro-client（local）
psl new openxr-app myapp --dir ~/src             # 生成 C11 + CMake 项目（psl.json、PKGBUILD、README）
cd ~/src/myapp
psl build                                        # 在 SDK 里编译（默认是 Builder VM 的 SDK 根），安装到 build-psl/install（--release 用 -O2 -g）
psl run -- --frames 100                          # 先 build + deploy 再运行；退出码原样返回（被信号杀掉 128+N，--timeout 到时 124）
psl gdb -b locate_and_print                      # 交互式 gdb（--batch：命中断点后打印回溯就结束）
psl strace --summary                             # strace -c 并取回输出
psl logs -f                                      # 跟随目标 journal
```

项目清单 `psl.json`：

| 字段 | 含义 | 默认 |
|---|---|---|
| `name` | 项目名（小写字母、数字、连字符） | 必填 |
| `build` | `cmake` / `meson` / `make` / `none` | `cmake` |
| `run` | 安装目录里的可执行文件（相对路径） | `bin/<name>` |
| `args` / `env` | 运行时的默认参数 / 环境变量 | `[]` / `{}` |
| `sdk_deps` | 编译前装进 SDK 容器的包（锁定快照或 psl-local） | `[]` |
| `target_deps` | 部署前确保目标上已装的包 | `[]` |
| `deploy_dir` | 目标上的目录（`~/…` 或至少两级的绝对路径；部署时整体替换） | `~/apps/<name>` |
| `service` | `psl deploy --pkg` 装包后启用并重启的 systemd 单元 | 无 |

服务类项目（`systemd-service` 模板）走打包路径：`psl deploy --pkg` = `psl pkg build` → psl-local → 目标上 `pacman -S` →
`systemctl daemon-reload`、`enable`、`restart`，再确认单元在运行（重新部署总会换成新的二进制；起不来时打印状态和最近的日志，
退出码非零）。临时包可以用 `psl pkg remove <名字>` 从 psl-local 删掉。

## 2. 命令参考

| 命令 | 作用 |
|---|---|
| `psl doctor [--targets] [--json]` | 宿主检查（PASS/WARN/FAIL，有 FAIL 时退出码 1） |
| `psl sdk build [--relock] [--force]` / `sdk clean [--dry-run]` | 构建 SDK（默认是 Builder VM 里的 SDK 根，`--backend docker` 是镜像 `psl-sdk:<锁哈希>`）/ 清理 SDK 镜像；只有锁定数据库、rootfs 的包集合或 `sdk/packages.txt` 变了才要 `--relock`（`psl sdk info` 会提示）。`--relock` 两个后端都能做，Builder VM 里不用 Docker（`sdk/README.md`） |
| `psl monado test [--sim] [--service] [--asan] [--copro] [--all] [--ddc 目录]` | monado/pico-swan 的独立驱动构建和测试：在 Builder VM 的 SDK 根里原样运行 `monado-pico/docker/` 的脚本（cmake + ninja + ctest，两种配置的 `tests_pico_swan`；`--sim`、`--service` 含 monado-service 冒烟，SDK 根里有阶段 A rootfs 带的 lavapipe），不用 Docker；见 `monado/pico-swan/README.md` |
| `psl monado replay [--build]` | M4 的整链回放（`simulator/tests/in-container.sh`，`simulator/tests/run.sh` 的默认后端）：同一个 SDK 根、同一个构建目录，结果写到 WORK 的 `simulator/out/`，不用 Docker；见 `simulator/README.md` |
| `psl sdk shell` / `sdk run [-w 目录] [-n] [--root] (-c 命令行 \| -- 程序 参数…)` / `sdk info [--json]` | 在 SDK 里交互/执行（当前目录挂到 `/work`；`-n` 不接 stdin；`--` 后是 exec 形式，`-c` 经 `bash -lc`）；镜像与锁/配方是否一致 |
| `psl new <模板> <名字>` / `psl build [目录]` | 项目脚手架；在 SDK 里编译并安装到 `build-psl/install` |
| `psl pkg build <目录…>\|--all [--no-check] [--rebuild] [--allow-older]` / `pkg list [--json]` / `pkg remove <包…>` / `pkg install <包…>` | `makepkg` → psl-local（输入没变就跳过，版本自动递增、永不重复）；列出并校验 sha256；从 psl-local 删包（不卸载目标上的）；给目标装包 |
| `psl emu start/stop/status/console/reset/list/screenshot` | 虚拟设备（`--backend`、`--name`、`--ssh-port`、`--fresh`、`--runner native\|docker`、`--accel hvf\|tcg`）；macOS 默认原生 QEMU + HVF，见 [docs/native-emu.md](docs/native-emu.md)；`screenshot` 把客体显卡的扫描输出存成 PPM |
| `psl target list [--check]/add/remove/default` / `psl shell` | 目标登记（模拟器自动登记 `emu:<名字>`；默认目标不会自动换到别的机器，`--check` 给出连不上的原因；`add` 打印要放到设备上的公钥）；SSH 到目标 |
| `psl devkit install/status` | 开发层（psl-devkit；模拟器另加后端要求的包并启动后端要求的单元，开机自启由包负责；单元没起来时退出码非零） |
| `psl deploy [--pkg]` / `psl run [--timeout 秒] [--env K=V]` | 部署（tar 流经 SSH，整体替换；`--pkg` 见 §1）/ 运行（带 OpenXR 环境；`--timeout` 在目标上先 SIGTERM、5 秒后 SIGKILL，退出码 124） |
| `psl logs [-u 单元] [--user-unit 单元] [-k] [-f] [--serial]` | journal / 内核 / 模拟器串口日志 |
| `psl gdb [--batch] [-b 位置] [--sysroot target:]` / `psl strace [--summary]` / `psl trace record` | 调试器 / 系统调用跟踪 / ftrace（内核没有 tracefs 时退出码 3，目标上没有 trace-cmd 时 2，SSH 连不上 255） |
| `psl copro [--allow-write] [--timeout 秒] <copro-cli 参数>` | 目标上的 copro-cli（需要 local 的 pico-copro 包；模拟器里自动接 copro-sim；真机上写操作需 `--allow-write`；psl 自己的选项要写在 copro-cli 参数前面） |
| `psl image info/verify/build` | 包装 stageA 的镜像构建与校验 |
| `psl repo build/verify/list/sign/key` | 可复现的基础层软件包仓库 `psl`（`out/repo/psl`，按 `base/versions.lock` 构建，分离签名）；见 `base/README.md` |
| `psl image build --from-repo [--ext4]` | 从仓库 `psl` + 锁定的 ALARM 快照把系统镜像装出来（`out/image/`，erofs + verity；可复现）；见 `base/README.md` |
| `psl image flash`、`psl device unlock/lock/recovery/backup/reboot-bootloader` | **硬禁用**：打印阶段 0 检查清单，退出码 3，不启动任何子进程 |
| `psl install --device sim:<名字> [--execute]` / `psl restore --device sim:<名字> [--execute --yes-delete-psl-data]` / `psl simdev create/info/boot/set/reconnect/digest/log` | 把 PSL 装进 super（建 `psl_*` 逻辑分区、写镜像、换 `init_boot`）/ 还原成原厂状态 / 模拟设备和假的 fastboot。默认只打印计划；**只在模拟设备上执行**，真机一律拒绝（退出码 3）。见 `provision/README.md` |
| `psl selftest [--quick] [--keep] [--keep-going] [--only/--skip/--from 步骤]` | 端到端自测，21 步（§5、DESIGN.md §7）；每次运行留一条证据记录 |
| `psl evidence list/show/check [run_id]` | 验证运行的证据记录（`out/evidence/`）：版本、输入摘要、模式、预期与实际、失败落在哪一段、复现命令（DESIGN.md §7.1） |
| `psl displaytest [--list] [--link bypass\|dpu\|mr\|mr-dpu] [--path window\|lease] [--case 用例] [--replay capture.json]` | 显示链路用例：帧有没有经过设备模型。现场运行起带取帧点的虚拟设备（两次启动，约 15 分钟），五个用例里四个是注入故障后必须失败的反向用例；离线回放一份保存下来的采集结果。不在 `psl selftest` 的 21 步里（DESIGN.md §7.2）。`--link dpu` 是另一组独立的用例（里程碑 M2）：DPU 链路模式的 4160×2176 链路帧（DFS **实验格式**），模型解帧内元数据、每眼展开成 3552×3840，面板输出对一张独立算出的参考图按中心区、分区边界、外围三类区域查误差，八个用例里七个是反向用例（错眼、错帧号、错分区、四种损坏的元数据）；一次启动（DESIGN.md §7.3）。`--link mr` 是第三组（里程碑 M3，全部是**实验格式**）：MR 透视的 7104×3840 双倍宽链路帧（右半是 Alpha 图），模型拆出 Alpha、与虚拟房间的相机画面混合；14 个用例，包括同屏、断流、刷新率、两种重启、多图层、五级屏端处理和三个反向用例。前六项现场采集，其余八项由模型重放同一路径的一帧。`--link mr-dpu` 只做 8320×2176 的同屏用例（DESIGN.md §7.4）。`--link dpu` 的现场运行另有一行 `refdec`（宿主侧参考解码器对照）：没跑记 SKIP，对不上记 FAIL。`--gaze GX,GY` 只用于 `--link dpu`。`--gpu venus`（M5.10）把后端换成同名的 `-venus` 后端，客体走 Venus（Apple GPU），只有显式选用才生效；`mr-dpu` 没有 Venus 后端。GPU 下的采集按模型帧号定段，见 [gpu-venus.md](../docs/simulator/gpu-venus.md) 8.5a |
| `psl simtest [--list] [--backend copro-sim\|vivian-qemu] [--scenario 名字\|文件] [--no-render] [--eye-size WxH] [--keep]` | 录制回放用例（里程碑 M4）：在自己的虚拟设备实例 `simtest`（SSH 端口 2272）里用 `psl-simulator` 包回放一段录制、运行房间应用；同一段回放两次、改动过的一次、不开帧时钟一次，运行目录取回宿主后用 `work/simulator/tools/psl-sim` 判定（两次回放逐条相同、观察值对录制、眼图对参考渲染）。12 项检查里 4 项是必须被检出的反向用例。`--backend vivian-qemu` 把后端换成 QEMU 里的 Vivian 模型（每次回放重启一次虚拟设备）。结果在 `out/simtest/<run_id>/record.json`；不在 `psl selftest` 的 21 步里（DESIGN.md §7.5） |
| `psl builder init/start/stop/status/shell/job/sdk-run/build/verify/handoff/compare/rebuild/lock` | Builder VM（M5.7）：Mac 上原生 QEMU 跑的 Arch Linux ARM 构建虚拟机，不用 Docker。见 [docs/builder-vm.md](docs/builder-vm.md) |
| `psl build system [--only/--skip 步骤] [--keep-going] [--no-docker] [--list] [--vm-per-step]` | 全量构建（M5.9）：整次只开一次 Builder VM，输入没变的步骤很快判为最新；Venus 的几步排在最后，只在选用了 Venus 的 Mac 上跑。`--list` 看步骤。结果见 [M5.9 结果](../docs/simulator/m59-results.md) |
| `psl test all [--quick] [--only/--skip 步骤] [--keep-going] [--no-docker] [--list]` | 全量回归（M5.9）：单元测试、qtest、阶段 A、合成器和桌面、selftest、simtest、各条 displaytest、交互式模拟器等。`--list` 看步骤，`--no-docker` 时调用了 Docker 就判这一步失败。结果在 `out/regress/<时间>-<命令>/`（`report.json`、`summary.md`） |
| `psl simulator start\|smoke\|profile\|replay\|prepare\|app …` | 交互式模拟器（[simulator/interactive/README.md](../simulator/interactive/README.md)）；`start --gui` 的约定见 [前端控制接口](../docs/simulator/gui-control.md)；`app` 构建 macOS 应用 PSLSim（M5.12，[说明](../simulator/macos-app/README.md)） |

## 3. 架构

现状（2026-12-12 起）：macOS 上默认的两台虚拟机都由宿主上的 `psl` 调度。设备虚拟机是原生 QEMU 进程（HVF，套接字在
`/tmp/psl-emu-<uid>/<实例>/`，SSH 仍是 127.0.0.1 端口转发）。`psl build`、`pkg build`、`gdb` 在 Builder VM 的 SDK 根上的一次性 chroot 里跑，
gdb 经 `10.0.2.2` 连原生实例。下图是 Docker 后端（`PSL_EMU_RUNNER=docker`、`PSL_BUILD_BACKEND=docker`）的结构，2026-12-11 画的。
细节见 [docs/native-emu.md](docs/native-emu.md)、[docs/builder-vm.md](docs/builder-vm.md)。

```
宿主（macOS / Linux）
  bin/psl（Python 3.9 标准库）
   ├─ docker run psl-sdk:<锁>          一次性容器：psl build / pkg build / gdb（项目挂 /work，加入网络 psl-net）
   ├─ docker run psl-emu-<名字>        QEMU virt（TCG）← 测试内核 6.12.58 + 伪 vendor_boot ‖ PSL initramfs
   │     127.0.0.1:2242 → 客体 sshd     root.qcow2 → 只读后备：stageA rootfs ext4 的零拷贝克隆
   │                                    客体：systemd、sshd、copro-sim（模拟协处理器）、Monado（pico_swan，null 合成器）
   ├─ ssh（BatchMode，开发密钥 out/keys/）deploy / run / logs / strace / devkit
   └─ 本地 HTTP 仓库（127.0.0.1，只读）  锁定的 core/extra/alarm + psl-local，经 `ssh -R` 给目标的 pacman 用
```

要点：
- **SDK = 目标**：SDK 的底座就是 stageA 的锁定 rootfs，开发包从同一份锁定数据库解析（`sdk/packages.lock`），
  所以 SDK 里编出的二进制、gdb 用的 sysroot 与目标的 rootfs 逐包一致。只装在目标上的包（psl-local 里的运行时、
  `psl pkg install` 装的东西）不在 SDK 里：gdb 会提示读不到这些库的符号；要单步进去时用 `psl gdb --sysroot target:`
  （从目标读库，慢一些）。
- **只依赖 SSH**：deploy/run/logs/gdb/devkit 对模拟器和将来的真机走完全相同的路径；模拟器只是登记成 `emu:<名字>` 的目标。
- **给目标装包不上网**：目标的 pacman 只看到与 rootfs 相同的锁定数据库 + psl-local（避免“部分升级”）。
- **后端可插拔**：`emu/backends/*.json`（公开）和 `local/emu/backends/*.json`（local）描述协处理器后端：
  QEMU 参数/镜像、要装的包和要启动的单元、自测判据。stageb-qemu 的 Vivian 设备模型就是这样接进来的（`vivian-qemu*` 描述）。

## 4. 目录、原创与 local

| 路径 | 内容 | 类别 |
|---|---|---|
| `bin/psl`、`psl/` | CLI | 原创 |
| `sdk/` | SDK 包清单、锁、容器内脚本、工具链文件（CMake/Meson/env） | 原创 |
| `emu/` | 模拟器镜像 Dockerfile、容器内启动脚本、`native/run-qemu.sh`（原生运行方式）、公开后端 `none` | 原创 |
| `builder/` | Builder VM 的固定输入（`base.json`、`packages.txt`、`packages.lock`）和客体脚本 | 原创 |
| `docs/` | `builder-vm.md`、`native-emu.md` | 原创 |
| `pkgs/` | `psl-devkit`、`psl-emu-guest` | 原创 |
| `templates/`、`samples/` | `openxr-app`、`systemd-service` 模板；`samples/openxr-hello` | 原创 |
| `tests/unit/` | 单元测试（含约束审计：无二进制/私钥/邮箱，公开文件里无逆向协议标识符） | 原创 |
| `base/` | 基础层软件包仓库 `psl`：设计（`DESIGN.md`）、说明和验证记录（`README.md`）、`repo.conf`、`versions.lock`、原创的包配方（`pkgs/`）、从仓库构建镜像的脚本（`image/`）、测试（`tests/`） | 原创 |
| `local/base-pkgs/` | `psl-keyring`（内容取决于本机密钥）、`psl-xr`（依赖 local 包的元包） | **local** |
| `provision/` | 安装/还原：设计（`DESIGN.md`）、说明（`README.md`）、假的 fastboot、设备布局档案（只有结构）、交叉验证和 QEMU 端到端测试 | 原创 |
| `local/provision/` | 真机的 journal、备份清单和解锁文件（现在不存在；真机路径被代码常量关着） | **local** |
| `local/pkgs/` | `pico-copro`、`psl-copro-sim`、`monado-pico`、`psl-emu-copro` | **local**（依赖逆向代码） |
| `local/pkgs/psl-simulator/`、`psl/simtest*.py`、`local/emu/backends/vivian-qemu-simreplay.json` | M4 的模拟器在客体里用的部分（房间应用、`psl-sim`、回放助手 `psl-sim-replay`）和 `psl simtest`；源码取自 `work/simulator`（只读） | **local**（配方要挂 WORK；drop-in 配的是 local 包的单元） |
| `local/emu/backends/` | `copro-sim`（默认后端）、`vivian-qemu`（Vivian 设备模型；e2e 和 `psl simtest --backend vivian-qemu` 用）、`vivian-qemu-frames*`（`psl displaytest` 的各条链路，`-venus` 后缀是 Venus 版） | **local** |
| `local/templates/` | `copro-client` | **local** |
| `local/sdk-tests/` | 在 SDK 里构建 Monado + pico_swan 的测试 | **local** |
| `logs/` | 本地运行记录（`.gitignore`，不发布） | 本地 |
| `out/`、`cache/` | 生成物：本地仓库、模拟器实例、密钥、包缓存（`.gitignore`） | 生成物 |

将来并入公开仓库时，除 `local/`、`logs/`、`out/`、`cache/` 外都可以入库；`tests/unit/test_audit.py` 会检查公开部分
没有混进逆向得来的协议标识符、没有依赖 local 包。没有 `local/` 的检出仍然可用：默认后端退回 `none`（纯 Linux 虚拟机，
没有 XR 运行时），自测里与协处理器有关的步骤记为 SKIP。

**基础层软件包仓库（`base/`）。** 除了开发仓库 `psl-local`，还有一个可复现、带签名的仓库 `psl`（`psl repo …`）：它把 stageA 的
overlay、initramfs、自编内核和 XR 运行时做成 pacman 包，按 `base/versions.lock` 构建，同样的输入得到逐字节相同的包和
数据库；`psl image build --from-repo` 从它加锁定的 ALARM 快照装出系统镜像（`out/image/`）。两者互不替代：`psl-local`
给日常开发（版本按时间递增），`psl` 给“这个系统由哪些包组成”。用法、验证结果和没做的事在 `base/README.md`，设计在
`base/DESIGN.md`；全部测试是 `base/tests/run-all.sh`。只在容器、Builder VM 和 QEMU 里验证过（2026-12-14 起默认在 Builder VM 里）。

## 5. 验证记录

现状（2026-12-15）：最近一次无 Docker 的全量回归是 M5.9（提交 `3536be1`，构建 16 步、回归 22 步，其中 `psl selftest` 通过，
Docker 调用 0 次），见 [M5.9 结果](../docs/simulator/m59-results.md)。M3 的现状见下面的“2026-12-15 更新”。
下面写“最终运行”的几段是 2026-12-11、12-12 在 Docker Desktop 上的记录，保留作历史。

所有步骤由 `psl selftest` 自动执行和判定（代码 `psl/selftest.py`，每一步的判据见 DESIGN.md §7）；每次运行的完整输出
（每条命令的 stdout、stderr 分开记录）在 `logs/selftest-<时间>.log`（本地，不入库）。

**最终运行**（2026-12-11 08:03，Apple M4 / macOS，Docker Desktop，Python 3.14.3，默认后端 copro-sim）：
`bin/psl selftest` → **18 步全部 PASS，用时 206 秒**（`logs/selftest-20261211-080315.log`）。

| 步骤 | 结果 | 用时 | 摘要 |
|---|---|---|---|
| unit | PASS | 17.3 s | 317 个单元测试 |
| doctor | PASS | 0.3 s | FAIL 0，WARN 0 |
| sdk | PASS | 0.9 s | `psl-sdk:8d017e20c6e0`（stdout 只有镜像名）与锁一致；SDK 里 `cc` → ELF64 AArch64 |
| cross | PASS | 6.3 s | clang `--target` + 最小 sysroot：CMake / env.sh / Meson 三条路径的产物都是 AArch64 且能运行 |
| pkgs | PASS | 37.8 s | 6 个包在 psl-local 里且 sha256 一致（这次重新构建并跑过 `check()` 的 3 个，输入没变沿用的 3 个） |
| build | PASS | 1.1 s | `psl new openxr-app` 的新项目和 `samples/openxr-hello` 都编译成功，stdout 只有安装目录 |
| emu | PASS | 27.4 s | `emu:selftest`（SSH 端口 2252）可用，systemd running，后端 copro-sim |
| devkit | PASS | 57.9 s | 装了 psl-devkit、psl-emu-guest、psl-emu-copro；`psl-copro-sim.service`、`monado.socket` active |
| run | PASS | 5.6 s | 150 帧位姿全部 VALID+TRACKED，移动 0.106 m，平均高度 1.60 m，系统 `Monado: PICO Space Pro (sim)` |
| logs | PASS | 3.2 s | journal 可读；Monado 的日志里选中了 `pico_swan` 驱动；copro-sim 开始追踪；串口日志可读 |
| gdb | PASS | 3.2 s | 目标上 gdbserver + SDK 容器里 gdb：断点 `locate_and_print` 命中，`#1` 回到 `run_frame_loop` |
| copro | PASS | 0.9 s | copro-cli（经 copro-sim）回答了后端描述里的只读探测 |
| strace | PASS | 1.7 s | `strace -f -c` 的统计取回到宿主 |
| service | PASS | 33.1 s | `psl new systemd-service` → `psl deploy --pkg`：服务 active（MainPID 1837）；再部署一次 → 重启（MainPID 2058）；清理干净 |
| trace | PASS | 1.0 s | 预期内的限制：测试内核没有 ftrace，`psl trace record` 明确报告（退出码 3） |
| safety | PASS | 0.3 s | `image flash`、`device unlock`、`device recovery` 都是退出码 3，不启动任何子进程 |
| image | PASS | 2.3 s | `image info` + `image verify`：rootfs ext4/erofs、initramfs、内核的 sha256 与记录一致 |
| stop | PASS | 5.6 s | 自测实例关机并删除（覆盖层、日志、目标 `emu:selftest`） |

上一轮（2026-12-10 22:10，217 秒，`logs/selftest-20261210-221037.log`）同样 18/18；那时 Monado 的设备名还带旧标注。

上面两次运行都早于后来加的三步：`provision`（安装/还原在模拟设备上的演练）、`repo`（基础层仓库）和
`e2e`（端到端出图）；现在一共 21 步。最近一次完整运行（2026-12-11 19:04，按 stageA 冻结的输入，`logs/selftest-20261211-190405.log`）：
**21 步全部 PASS，用时 510 秒**。

目录调整（只在主仓库编辑，构建副本自动生成）之后的基线（2026-12-11 22:50，同一组冻结的输入，`tools/workspace.py psl selftest`，
`logs/selftest-20261211-225038.log`）：**21 步全部 PASS，用时 350 秒**。这次起每次运行另留一条证据记录
（`out/evidence/20261212-035629-selftest/record.json`，`psl evidence show`）：内核 `6.12.58-stageb-emu`、模型镜像
`psl-emu-vivian-qemu:1`、驱动取自归档提交 `56c4bbf`、bypass 3552×3840 窗口路径。记录里 e2e 的六个检查点通过，模型一侧的七个检查点
当时是**待接入**（不算通过）：自测只核对 AP 侧虚拟显卡的扫描输出，看不出帧有没有经过设备模型——那是 `psl displaytest` 的事
（DESIGN.md §7.2；现场取帧在 2026-12-12 接上，见下一段）。

显示链路用例（2026-12-12，模型镜像 `868a30f85baf`，客体里的运行时是带帧号标记带的 `monado-pico`；`tools/workspace.py psl displaytest [--path lease]`）：
窗口路径和 DRM 租约路径各 **5 个用例全部 PASS**（`logs/displaytest-20261212-003018.log`、`logs/displaytest-20261212-004047.log`，
证据记录 `out/evidence/20261212-053018-display/`、`out/evidence/20261212-054047-display/`）。正向用例 9 个检查点通过；旁路模型在
`model-frames`、面板重放旧帧在 `panel-fresh`、面板丢帧在 `panel-continuity`、眼序对调在 `panel-left` 被检出。两条路径都达到计划的
第一个里程碑：一次启动里同一帧（窗口路径帧号 7，租约路径帧号 10）的 AP 截屏、模型输入帧、左右眼输出和 RPC 序列都留了下来，AP 截屏与
模型输入帧逐字节相同。模型取帧点从第 1 帧起一帧不缺（含启动时间隔很短的清屏帧）。“左右各半”和“两眼同图”两种分眼假设各采了一段、
各自自洽，**哪种符合真机不下结论**。这些都只是合成测试的结论：帧号和眼别是测试标记，没有 DSC，显示状态服务的布局和返回码是脚手架
自己定的（差异清单在每条记录的 `display.differences_from_vendor`）。同一天 `psl selftest` 的 21 步在新模型镜像上原样复跑全部 PASS
（337 秒，`logs/selftest-20261212-000947.log`）；自测记录里模型一侧的检查点现在记成跳过（归 `psl displaytest`）。

DPU 链路模式（里程碑 M2，2026-12-12；`tools/workspace.py psl displaytest --link dpu [--path lease]`，DESIGN.md §7.3）。DFS 是**实验格式**，
结论等级是**合成测试**，不是原厂兼容：编码器（合成器 B17，`local/pkgs/monado-pico` 里的三个文件与提交 `31217b2` 里合成器的那一版相同）只照
AP 侧一份格式记录，解码器（Stage B 的模型和宿主侧参考解码器，B16）只照 Vivian 侧一份，两份都是静态分析，没有原厂帧，也没有真机。

- **离线对接**（`logs/dfs-offline-20261212-033641.log`）：一张 AP 侧截屏（编码器的输出，4160×2176，没有经过模型）交给 Stage B 的宿主侧参考
  解码器 `stageb-qemu/out/b16/psl-dfs-decode`。两只眼的元数据都被接受（`metadata=valid issues=0 zones=frame`，CRC `21e62fee`，与开发工具
  自己解出的相同），重建出左右眼各 3552×3840，画面内容的眼别正确，重建图对独立参考图的误差在上限内。没有对不上的地方。
- **现场用例**。模型镜像用 `PSL_EMU_QEMU_IMAGE` 固定在 B16 的 `d08b0f434aac`（当天 `psl-emu-vivian-qemu:1` 这个标签被别的会话每隔十几分钟
  重新构建一次），窗口路径和 DRM 租约路径各 **8 个用例全部 PASS**（`logs/displaytest-20261212-045311.log`、`logs/displaytest-20261212-042724.log`；证据记录
  `out/evidence/20261212-095311-display/`、`out/evidence/20261212-092724-display/`）。正向用例 13 个检查点通过：模型收到的每一帧两只眼的元数据都有效、
  与运行时日志里记的结构相同、模型按帧内元数据展开（`zones=frame issues=0`），每眼 3552×3840。反向用例都在预期的检查点检出：错帧号在
  `panel-fresh`，错眼在 `panel-left`，四种损坏的元数据（CRC 错、缺尾标记、边界不单调、末项不等于尺寸；后三种 CRC 是对的）在 `dfs-meta`，
  错分区（元数据有效但与画面的排布不符）在 `error-centre`。两条路径都留下了同一帧的 AP 截屏、模型输入帧（两者逐字节相同）和左右眼输出；
  宿主侧参考解码器对这一帧的输出与模型的眼输出逐像素相同（顶部 16 行模型自己的标记除外）。
- **各类区域的误差**（面板输出减参考图，灰阶；两条路径、8 帧都是同样的数）。参考图由图案定义和眼图旋转直接算出，不经过编码器和解码器。
  上限在 `psl/dfs.py` 文件头写定：2 个灰阶 + 参考图在该像素所在块里的取值范围，这张图案的每条边都在 4 的倍数上，所以三类区域都是 2。

  | | 中心区（1:1），每帧 1 272 128 个像素 | 分区边界，约 23.5 万个 | 外围（2:1、4:1），约 1 200 万个 |
  |---|---|---|---|
  | 左眼 | 最大 1，平均 0.000564 | 最大 1，平均 0.001729 | 最大 2，平均 0.002081 |
  | 右眼 | 最大 2，平均 0.002316 | 最大 2，平均 0.022967 | 最大 2，平均 0.006936 |

  超过上限的像素都是 0 个。**最大误差 2 正好等于上限，没有余量**（记录里的 `errors_headroom` = 0）。有差异的像素左眼约占 0.3%、右眼约占 1%，都是底色里本该是 0
  的通道读成 1 或 2；推测是白线旁边极小的取样权重经 sRGB 曲线在暗部放大出来的，这个解释没有验证过。
- **各层的证据分量**不一样：载体层（像素 → 172 个值）只有 AP 侧一份证据，编码器、模型、参考解码器、开发工具同源，对上**不算独立验证**；
  结构层（字段、首尾标记、CRC）和展开层（分区几何）两侧独立，这两层对上才是有意义的交叉验证；取样和滤波两侧都是自定的实验规则。
- 同一天还在 Stage B 当时正在改的三个模型镜像上各跑过一遍 8 个用例，结果相同：窗口路径 `88cff9cbe9d0`
  （`out/evidence/20261212-082052-display/`；镜像号是按启动时间推断的，这条记录里写的是运行结束时标签指向的另一个，那时还没有
  “以容器实际用的为准”这一条）和 `34040abcbd3a`（`out/evidence/20261212-084644-display/`），租约路径 `988ef3711a14`
  （`out/evidence/20261212-083632-display/`）。
- **这一组之前有一次失败的运行**，留着没有删：租约路径 `out/evidence/20261212-091201-display/` 是 6 PASS、2 FAIL。第 4 个注入的 hook
  回复丢了（开发工具原来固定只等半秒，那时机器负载 20），模型其实收到并处理了那一帧；坏的是开发工具自己，不是链路。改成等到回复为止
  （DESIGN.md §7.3）以后重跑的就是上面那两条。改之前窗口路径还有一次全部 PASS 的（`out/evidence/20261212-090143-display/`）。
- **分区不居中的变体**（补充，不属于 M2 的验收项）：默认注视点居中时，帧内元数据里的分区正好等于模型的开机预设，单看面板的像素分不出
  模型用的是哪一份。`--gaze 0.4,-0.25 --case chain`（窗口路径，同一个模型镜像；`logs/displaytest-20261212-050331.log`，
  `out/evidence/20261212-100331-display/`）让编码器出不对称的分区（x 方向链路边界 224、576、1696、2048、2080，y 方向 320、736、1888、2176、
  2176，最外一区是空的），正向用例 13 个检查点照样通过，各类区域的最大误差 1–2、超过上限的像素 0 个，参考解码器与模型逐像素相同。
  这一次客体里的测试画面包已经被合成器会话换成了 `psl-compositor-tests 0.1.0-6`（前面几次是 `0.1.0-5`），记录的输入摘要里有。
- **没有验证的**：原厂帧和真机；DSC；元数据行在首行还是末行、哪一半是左眼、眼图旋转方向、是否镜像（都是假设，编码器和解码器配成一样）；
  结构里 12 个常量（编码器写的是占位的 0，解码器不查）；每帧变化的注视点；带畸变表的网格；需要重投影的图层；硬件对无效元数据的反应
  （模型按假设用开机预设出图）；超出 16 位的值（在 u16 载体里检不出，没有做成用例）。损坏的元数据是从模型输入处注入的，不经过合成器和上屏路径。
- **基础仓库还没有跟上**：`local/pkgs/monado-pico` 加了 DFS 补丁以后，`psl repo verify` 报“monado-pico：输入与锁不同”
  （另有别的会话引起的“psl-copro-sim：输入与锁不同”），`psl selftest` 的 `repo` 步骤因此过不了，要等那边的输入定下来以后
  `psl repo build --update-lock`（`local/pkgs/README.md`）。这不影响 `psl displaytest`：它装的是 `psl-local` 里建好的包。
- **Bypass 没有被改坏**：全部改完以后在同一个模型镜像上复跑 `tools/workspace.py psl displaytest`（窗口路径），5 个用例全部 PASS、
  9 个检查点和原来的判据都没有变，两种分眼假设各自自洽（`logs/displaytest-20261212-043732.log`，
  `out/evidence/20261212-093732-display/`）。租约路径的 Bypass 这次没有复跑。
- **21 步自测**的判据没有动。全部改完以后跑了其中 20 步（`tools/workspace.py psl selftest --quick --keep-going --skip repo`，同一个模型镜像）：
  **20 步全部 PASS，641 秒**（`logs/selftest-20261212-051019.log`，`out/evidence/20261212-102100-selftest/`）。`repo` 这一步**没有跑**：
  `psl repo verify` 现在报两处输入与锁不同（见上面“基础仓库”那一条），这一步在核对不过时会按锁 `psl repo build`，在别的会话还在改这些输入的时候不该由这边去构建。
  所以这一步既不算通过，也不算回归。

**MR 透视（M3，2026-12-12，合成测试）**。Alpha 载体、编码域预乘和混合、相机标定、平面单应重投影、屏端处理、虚拟时钟及断流判定都是实验约定，均无原厂证据。
测试方法、误差上限和条件等待见 [DESIGN.md](DESIGN.md) §7.4。证据目录在构建副本的 `work/devtools/out/evidence/` 下。

**2026-12-15 更新：M3 已在原生 QEMU 上通过。** 现在不用设置镜像号和固定输入，直接运行下面的命令，加 `--path lease` 跑租约路径，加 `--gpu venus` 走 Venus（`mr-dpu` 不支持 Venus）。

```sh
tools/workspace.py psl displaytest --link mr
tools/workspace.py psl displaytest --link mr-dpu
```

- `--link mr` 14/14：窗口 `20261215-160433`、租约 `20261215-153904`（默认路线，QEMU `20f1eda0`），Venus 窗口 `20261215-065428`、Venus 租约 `20261215-071313`（QEMU `3ef7e006`）。
- `--link mr-dpu` 的 `chain` 14 个检查点都通过：窗口 `20261215-152945`、租约 `20261215-153424`（QEMU `20f1eda0`），每次约 4.5 分钟。这两条取代了下面 Docker 镜像上的 `20261212-153445` / `20261212-160423`。
- 租约路径上 `hz-switch` 只切模型的虚拟时钟，记录里 `output_mode.hz_switch.switched=false` 并写明原因：连接器已租给 Monado，运行中没法换模式。
- `mr-dpu` 记录里 `display.link` 写的是 `mr`，要看 `mode.backend` 或复现命令区分。`mr-dpu` 不在回归列表里。
- 汇总和限制见 [B18 计划的现状一节](../stages/stageB/docs/b18-mr-plan.md)。

下面是 2026-12-12 在 Docker 镜像上的记录，保留作历史。

本轮使用 `emu-hmd`，模型镜像包含 `9011253` 的断流修正。指定镜像号和固定输入后从主仓库运行，两个命令分别加 `--path lease` 可跑租约路径。

```sh
export PSL_EMU_QEMU_IMAGE=sha256:dd4ba2732604b05ba21080e24a3ae9240a4894a7ff6040717fcec2a110525bd5
out="$(cd ../pico-space-linux-build.nosync/work/devtools/out && pwd -P)"
export PSL_DISPLAYTEST_PACKAGE_DIR="$out/mr-pin"
export PSL_DISPLAYTEST_CAMERA_DIR="$out/mr-pin-camera"
tools/workspace.py psl displaytest --link mr
tools/workspace.py psl displaytest --link mr-dpu
```

这两个本地目录来自合成器构建和模拟器渲染。与 `20261212-133423-display` 核对过三个包的 SHA-256 和按旧参数派生的相机输入。
`monado-pico 25.1.0-12`（`6626cdb06005…`）、`psl-compositor 0.1.0-5`（`4d7111594443…`）、`psl-compositor-tests 0.1.0-7`（`677dfc490cb5…`）
的完整摘要见 `inputs.digests`。相机目录见 `display.mr.camera`。新输入的 210 张图摘要为 `a66344e4984c…`，与旧输入的差别见 §7.4。
旧记录未单列 `head.jsonl` 的摘要，本轮核对了与模拟器输出相同（`73b16dc4a2cd…`）。

- **MR-DPU 同屏**。窗口 `20261212-153445-display`（复核第 6–9 帧，另解压第 7 帧重算），租约 `20261212-160423-display`（第 11–14 帧），
  `chain` 各 14 个检查点通过。每眼 3552×3840，三类区域抽样最大偏差 0，未用相邻相机像素。宿主每帧中位数分别为 64.7、53.1 秒。未测这个尺寸下的其他用例。

**MR 窗口 7104×3840，`20261212-161330-display`，现场记录 12/14，M3 尚未验收。** 发现多图层载体与合成器图案定义不符后停止新一轮测试。
本镜像上的 MR 租约（7104×3840）及普通 Bypass、DPU 窗口回归未跑。

| 验收或检查项 | 窗口用例 | 结果 |
|---|---|---|
| 相机与虚拟窗口同屏 | `chain` | PASS，帧 5–8 |
| 断流和恢复 | `camera-stall` | 原记录 FAIL，首错 `mr-recovery`。修正采集段读取后，同一份 capture 离线重判 PASS，未再现场复验 |
| 刷新率切换 | `hz-switch` | PASS。Sway 的 Virtual-1 用自定义模式，切前、切后、帧 31–34 后分别读到 72000、90000、90000 mHz。模型间隔切至 11111111 ns |
| 服务重启后恢复 | `svc-reset`、`compositor-restart` | 均 PASS。模型复位后取帧 36–39，Monado 重新激活后取帧 4–7 |
| 投影和两个四边形 | `multi-layer` | FAIL，首错 `mr-carrier`，见下文 |
| 屏端非直通表 | `screen-chroma`、`screen-uniformity`、`screen-gamma`、`screen-tonemap`、`screen-lut3d` | 均 PASS。每次只开一级，各处理 4 帧双眼 |
| 反向检查 | `alpha-inverted`、`camera-stale`、`no-recover` | 均 PASS，依次首错 `mr-transparent`、`mr-camera`、`mr-recovery` |

- 断流时 `camperiod=55555556` ns，门限 3 个曝光周期。第 22–25 帧双眼保持相机帧 55/56，按四个当前头部样本重投影，8 张面板抽样都符合，`hold=0`。
  第 26 帧用相机帧 63/64（曝光 336333336 ns，显示 347222225 ns）。模型恢复事件比同一帧的 AP 截屏先到，帧 26 在恢复段 26–29 内。判定器只从扰动段找恢复帧，误报期望为空。修正后两段一起查，原始记录未改。
- 多图层第 15、17 帧的载体符合，16、18 帧不符。四帧的 AP 与模型输入摘要分别相同。保存的 `layers-f000016-in.ppm.gz` 第一个超限点是左眼 (540,4)，右半 (4092,4) 的三个通道都是 124，应为 0，上限 4。
  左眼角标 (68,68) 应为不透明白，实际透明黑。合成器自己的 `QuadModel` 与开发工具对这两点的期望相同，差异在相机混合之前，原因尚未确定。
- 通过的正向段面板最大偏差为 0，相机取样位置的 1 像素容差有用到，每眼每帧最多 20 点。屏端与反向用例重放窗口链路帧，未重复经过合成器。软件渲染各段每帧中位数 20.4–32.2 秒。
  未验证真实扫描频率、黑屏与重同步、租约运行中换模、多级同时开启和带深度的重投影。

**保留的失败记录**

- 旧镜像 `73c8e89237f2` 的窗口 `20261212-133423-display`、租约 `20261212-122154-display` 均为 8/9。两边的 `camera-stall` 首错均在
  `mr-disturbance`，恢复段通过。当时预期冻结面板，正常模型重投影，`no-recover` 却冻结。计划随后明确保持相机帧，两个模式均按当前位姿重投影。
- 新镜像的窗口 `20261212-150026-display` 为 0/14。首帧显示在 0 ns，首曝光在 3 ms，模型跳过第一对眼图。输入和眼输出的独立计数相差 1，旧采集器按同一序号配对，
  `camera-stall` 把输入 18–21 配给眼图 19–22，首错 `panel-left`。其他五个现场用例都少了段首眼图，首错 `panel-continuity`。
  保存的输入帧 5 和两张眼图 6 均为采集序号 4。左眼透明区按帧 5 的位姿重算有 5556 个点超限，按帧 6 重算为 0。
  余下八个模型变体因 `simtest` 在运行，启动前就采集失败。`20261212-154425-display` 中断，缺完整记录，不计通过。

早期回归（2026-12-12，镜像 `73c8e89237f2`；Stage B 在这一版里把眼输出上的帧号标记带改成跟
`frame-mark-origin`、`frame-mark-cell` 走，DPU 模式下从左上角挪到了左下角，所以两个 DPU 后端的 `mark.panel_origin` 改成了 `bl`，
误差比较多去掉面板左下角那 512×8 的一块）：

- M2 的 DPU 用例：窗口路径 **8/8 PASS**（`logs/displaytest-20261212-075025.log`，`out/evidence/20261212-125025-display/`），
  租约路径 **8/8 PASS**（`logs/displaytest-20261212-075928.log`，`out/evidence/20261212-125928-display/`）。各类区域的误差数字和 M2 那次
  相同（最大 2，仍然压线）。模型的证据表现在给眼输出记了帧号，和开发工具自己从像素里解出的逐帧相同（M2 那次证据表里眼输出的帧号全是
  空的，判定用的一直是开发工具自己解的值）。
- Bypass 的 5 个用例（窗口路径）：**5/5 PASS**（`logs/displaytest-20261212-080733.log`，`out/evidence/20261212-130733-display/`）。
- 21 步自测里的 20 步（`--quick --keep-going --skip repo`）：**20 步 PASS，496 秒**（`logs/selftest-20261212-082425.log`，
  `out/evidence/20261212-133241-selftest/`）；`repo` 步骤和上次一样没有跑（基础仓库的锁还没有更新）。

开发工具收尾（2026-12-12，日志和结果都在构建副本的 `devtools/` 下，不入库；结论等级只算合成测试）。

- **模拟器进了包**（DESIGN.md §7.5，`local/pkgs/README.md`）。新包 `psl-simulator`；`psl-copro-sim` 带录制回放；`monado-pico` 的配方合并了
  合成器的全部 11 个补丁（与 `compositor/pkgs/monado-pico` 逐字节相同）。`psl pkg build` 三个包的 check() 都通过
  （`logs/closeout/pkg-build-copro-sim-20261212-101643.log`、`pkg-build-simulator-20261212-101656.log`、
  `pkg-build-monado-20261212-101711.log`：`ctest -R pico_swan` 2 组、`[sim]` 用例 413 个断言）。
- **`psl simtest`，copro-sim 后端**（`tools/workspace.py psl simtest`）：**12 项检查全部 PASS，460 秒**
  （`logs/simtest-20261212-102534.log`，`out/simtest/20261212-152534-simtest/record.json`）。录制 `quick-grab` 80 帧，改动版 87 帧；
  每只眼 222×480，null 合成器，三次回放在客体里用了 51、71、107 秒。两次回放逐条相同（`psl-sim compare`），观察值对录制、眼图对参考渲染
  都通过；四个反向用例都被检出：改动过的轨迹对原来的运行（`compare` 退出码 1）、对原来的录制（`check` 退出码 1）、按另一段录制 seal
  （退出码 1）、不开帧时钟（应用以 1 退出，`cannot connect to the simulation clock`）。经 OpenXR loader、套接字激活的 Monado、
  包里的程序和单元——这些是 `simulator` 的交接说明里标成“没验证”的部分。
- **`psl simtest --backend vivian-qemu`**：**12 项检查全部 PASS，686 秒**（`logs/simtest-20261212-103441.log`，
  `out/simtest/20261212-153441-simtest/record.json`）。模型镜像 `psl-emu-vivian-qemu:1` = `dd4ba2732604`，内核 `6.12.58-stageb-emu`，
  虚拟设备启动 5 次（装包一次，每次回放前各一次）；Monado 的日志里是 `created with device source`、`simulation clock: frame-stepped`；
  三次回放里模型的记录都没有 `imu-not-taken`。
- **两个后端之间**（不是 `psl simtest` 的检查项，手工跑的一条命令）：`psl-sim compare` 比上面两次运行各自的 `run1`（同一段录制、
  同一个 `monado-pico` 包）：8 条流逐条相同，退出码 0（`logs/closeout/simtest-cross-backend-compare.txt`；`drv_imu` 2196 条）。
- 在这两次之前有一次**失败的运行**，留着没有删：`out/simtest/20261212-152024-simtest/`（`logs/simtest-20261212-102024.log`），
  三次回放都以“连不上帧时钟”失败。原因不在回放：客体里的 `monado-pico` 是 stageA 的镜像预装的 `25.1.0-4`（版本串
  `v25.1.0-psl-display-4`），`psl devkit install` 没有把它换成 `psl-local` 里新建的包。`simtest` 现在装完以后核对并点名重装
  （DESIGN.md §7.5“客体里的包必须是 `psl-local` 的那一版”），判据没有动。**同样的事也发生在 `psl selftest` 上**：最近几次自测日志里
  `RUNTIME` 一行的版本串都是 `v25.1.0-psl-display-4`，也就是说 copro-sim 后端上的 `run`、`logs`、`gdb` 这些步骤跑的是 stageA 冻结的
  那个运行时，不是 `psl-local` 里的；自测的行为和判据这次没有改。
- **基础仓库的锁**跟上了各模块已提交的输入：`monado-pico 25.1.0-20`、`psl-copro-sim 0.1.0-4`、`psl-filesystem 0.4.0-5`、
  `psl-system 0.4.0-4`、`psl-update 0.4.0-4`、新包 `psl-simulator 0.1.0-1`，原因在 `base/versions.history`；
  `psl repo verify --strict --sigs` 一致，`psl repo verify --rebuild` 14 个包和两个数据库逐字节相同（`base/README.md` §14）。
- **完整的 21 步自测**（不跳过 `repo`；`tools/workspace.py psl selftest`，不带 `--quick`）：**21 步全部 PASS，645 秒**
  （`logs/selftest-20261212-104956.log`，`out/evidence/20261212-160041-selftest/record.json`）。模型镜像 `psl-emu-vivian-qemu:1` =
  `dd4ba2732604`，内核 `6.12.58-stageb-emu`。`unit` 859 个单元测试；`pkgs` 8 个包（多了 `psl-emu-vivian`、`psl-simulator`）；`repo`：
  清单测试 23 个，`--strict` 下 14 个包与锁一致，签名有效，重建 `psl-filesystem`、`psl-base`、`pico-copro` 逐字节相同。当时显示测试的
  实例 `displaytest` 也在运行。之前因为锁没跟上而跳过 `repo` 的两次记录（上文“20 步”）保持原样。证据记录的 `complete` 仍是 `false`：
  模型一侧的检查点按设计记成跳过（归 `psl displaytest`）。这次自测里 copro-sim 后端和 e2e 的运行时仍然是 stageA 预装的
  `monado-pico 25.1.0-4`（见上面“失败的运行”那一条）。
- **脚本检查**。CI 的 shellcheck（`.github/scripts/hygiene.py shellcheck`，0.12.0）：`devtools/` 下超出基线的问题从 39 条清到 0
  （全仓库 105 → 66，剩下的在 compositor、desktop、simulator、stages）。变量后面紧跟中文（`$VAR中文`）在 macOS 自带的 bash 3.2 下会把
  后面的字节读进变量名：`devtools/` 下 20 个脚本 89 处改成了 `${VAR}`，新加的单元测试 `tests/unit/test_shell_hygiene.py` 看着；
  只在 Linux 容器或客体里运行、而且是 SDK 镜像或软件包输入的 8 个脚本没有改（清单和理由在那个测试里）。改过的脚本实际跑过的：
  `provision/tests/run-all.sh --no-qemu`（6 项 PASS，`logs/provision/run-all-20261212T152934Z.log`）、
  `base/tests/run-all.sh` 的 unit、repro、verify、install、linux 五个阶段（PASS，`logs/base/run-all-20261212-153816.log`）。

- **收尾时没有通过或没有验证的**（都不在 `psl selftest` 的 21 步里）：
  - `base/tests/run-all.sh` 的 image 阶段 FAIL（5 项，都是“与 stageA 的镜像比较”：stageA 的镜像预装了 5 个本地包，基础仓库的镜像
    没有跟；可复现的部分通过）。boot 阶段 PASS。详见 `base/README.md` §14.1。
  - `local/pkgs/tests/run-runtime-check.py`：70 条 PASS、**5 条 FAIL**（`logs/closeout/runtime-check.out`）。失败的都和 SDK 底座
    （= stageA 的 rootfs）里现在预装了 `psl-compositor`、`monado-pico 25.1.0-4` 有关：linger 文件属于 `psl-compositor`、`monado-pico`
    不是作为依赖装上的、`pacman -Qkk` 报 `monado-pico` 的文件被改过。这个检查上一次跑是 2026-12-11 早上，在 stageA 冻结之前；
    检查脚本的判据没有动，哪几条该跟着 stageA 改没有处理。2026-12-14 跟进：默认改在 Builder VM 的 SDK 根里跑（`PSL_BUILD_BACKEND=docker`
    用容器），判据跟着 stageA 改了：rootfs 预装的 `monado-pico` 先换装成 psl-local 的构建并记成依赖（不换的话测的是 rootfs 那份）、
    核对被测包的版本都等于 psl-local 里的、rootfs 自带的 linger 测时挪开测完放回。禁用 Docker 时 82 条 PASS、0 条 FAIL
    （见 `local/pkgs/README.md`「运行时检查」）。
  - `provision/tests/qemu-e2e.sh`：**没有跑成**（退出码 2，“环境不满足：缺少 stageA 的 `out/qemu-assets/vendor_ramdisk.cpio.lz4`”），
    所以这个脚本和 `in-container/e2e-qemu.sh` 里改过的写法只过了语法检查和 shellcheck。
  - `local/sdk-tests/monado-build-test.sh`（改了一行日志）没有重跑。
  - 最终状态的全量单元测试：859 个，Python 3.14.3（`-W error::DeprecationWarning`）和 3.9.6 都通过
    （`logs/closeout/unit-final-py314.log`、`unit-final-py39.log`；开始时的基线是 832 个）。

`e2e` 步骤另起一个实例，用带设备模型和显卡的后端 `vivian-qemu`（local；QEMU 镜像、内核、模块树来自 `stageb-qemu`，
测试画面客户端来自 `compositor`，缺任何一样时这一步跳过并写明缺什么）：虚拟设备启动 → 协处理器驱动加载、`copro-cli` 经驱动
问到设备模型 → 图形会话就绪 → OpenXR 样例的位姿检查（系统名 `PICO Space Pro (device)`、STAGE 空间平均高度）→ 测试画面客户端
提交固定色块 → `psl emu screenshot`（QEMU screendump）→ 截图 3552x3840 的两个视口、八个象限的颜色逐一核对（`psl/ppmcheck.py`）。
截图留在 `out/selftest/e2e-ok.ppm`。安装/还原自己的测试和结果见 `provision/README.md`。

**从干净检出再跑两遍**（`devtools` 复制到 `out/fresh-checkout/<名字>/devtools`，不带 `out/`、`cache/`、`logs/`、`build-psl/`；
`PSL_WORK=<WORK> bin/psl selftest`；跑完删除）：

- 带 `local/`：**18 步全部 PASS，249 秒**（`logs/selftest-clean-checkout-20261210-221415.log`）。6 个包全部从零构建，
  包缓存为空：开发层用到的 32 个包按锁定版本从镜像站补下载，签名由包服务从锁定数据库写出。
- 不带 `local/`（公开检出）：**15 PASS、3 SKIP、0 FAIL，193 秒**（`logs/selftest-public-checkout-20261210-221824.log`）。
  默认后端退回 `none`，只构建公开的 2 个包；run、gdb、copro 因为没有 XR 运行时和协处理器记为 SKIP，其余（含 strace 和服务打包部署）都通过。
- 第一次从干净检出跑时发现了一个只有干净检出才会遇到的问题：补下载的包没有 `.sig`，目标上的 pacman（`SigLevel = Required`）
  拒绝安装（`logs/selftest-clean-checkout-first-attempt-20261210-201421.log`）。已修复并加了单元测试。

**输出摘录**（最终运行的日志）：

```text
$ psl run samples/openxr-hello --no-build -- --frames 150 --check --space stage
RUNTIME version=25.1.0 name=Monado(XRT) by Collabora et al 'v25.1.0-psl-r20261211.130208-1'
SYSTEM id=1 vendor=0x2a orientation_tracking=1 position_tracking=1 name=Monado: PICO Space Pro (sim)
POSE frame=0 t=34737121 flags=0xf pos=-0.095700,1.618471,-0.029009 quat=-0.000000,0.094118,0.000000,0.995561
POSE frame=1 t=48719785 flags=0xf pos=-0.095495,1.618679,-0.029677 quat=-0.000000,0.094854,0.000000,0.995491
…
POSE frame=149 t=2137541203 flags=0xf pos=-0.022318,1.584330,-0.097478 quat=-0.000000,0.179186,0.000000,0.983815
CHECK PASS frames=150/150 tracked=150 (100%) moved=0.1060 m path=0.1174 m

$ psl gdb samples/openxr-hello --no-build --no-deploy --batch -b locate_and_print -- --frames 30
Breakpoint 1, locate_and_print (app=0xfffffffff920, frame=0, t=40804176) at /work/main.c:696
#0  locate_and_print (app=0xfffffffff920, frame=0, t=40804176) at /work/main.c:696
#1  0x0000aaaaaaaa5f38 in run_frame_loop (app=0xfffffffff920) at /work/main.c:810
#2  0x0000aaaaaaaa6580 in main (argc=3, argv=0xfffffffffb88) at /work/main.c:916

$ psl devkit status
  unit psl-copro-sim.service: active
  user-unit monado.socket: active
  linger: psl
```

**其它自动测试**（不在 selftest 里，各自有日志在 `logs/`）：独立评审之后的多轮修复都附带单元测试，并用“改回去测试就失败”的
变异检查确认过；SDK 的 `sdk/tests/{api-test.py,hygiene-test.py,uidmap-test.py,base-export-test.py}`；包的
`pkgs/tests/build-semantics.sh`、`pkgs/tests/vercmp-vs-pacman.py`（与 pacman 自己的 vercmp 对照 126 个有序版本对，0 个不一致）、
`local/pkgs/tests/run-runtime-check.py`；`local/sdk-tests/monado-build-test.sh`（在 SDK 里构建 Monado + pico_swan 并跑它的测试）。

## 6. MVP 与后续

**MVP（已实现）**——由 `psl selftest` 端到端验证的部分（每一步的判据见 DESIGN.md §7）：

- 宿主检查 `psl doctor`；SDK 镜像（锁定 rootfs + 锁定开发包，按包集合锁定，自动清理旧镜像）；容器内的真交叉模式自测。
- 项目脚手架和构建：`psl new openxr-app`、`psl build`（失败不破坏上一次的安装，stdout 只有安装目录）。
- 目标包：`psl pkg build/list/remove`，本地 pacman 仓库 `psl-local`（输入哈希、自动版本且永不重复、sha256 校验）。
- 虚拟设备：`psl emu`（QEMU + 测试内核 + PSL initramfs + stageA rootfs 的零拷贝快照，实例互不影响，stageA 重建不影响已有实例），
  可插拔后端（`none` 公开；`copro-sim` 默认、`vivian-qemu` 带 Vivian 设备模型，local）。
- 开发层和给目标装包：锁定快照 + psl-local，经 SSH 反向隧道，模拟器和真机同一条路径；干净检出（包缓存为空）也能装。
- 开发闭环：`psl deploy/run/shell/logs/gdb/strace`，只依赖 SSH；读到模拟协处理器经 Monado 给出的位姿；`psl copro`（只读命令默认放行）。
- 服务打包部署：`psl new systemd-service` → `psl deploy --pkg`（装包、启用、重启并确认在运行），重新部署确实换了进程。
- 镜像工具 `psl image info/verify`（包装 stageA）；刷写/解锁/恢复类命令硬禁用。
- 安装/还原 `psl install` / `psl restore` / `psl simdev`：**只在模拟设备和 QEMU 里验证**，真机路径被闸门关着（`provision/README.md`）。
- 基础层软件包仓库 `psl repo` 和从仓库构建镜像 `psl image build --from-repo`：包和镜像都逐字节可复现，镜像在模拟器里
  启动到 systemd running；只在容器和 QEMU 里验证（`base/README.md`）。
- 自测 `psl selftest`：21 步（第 21 步 `e2e` 用 `vivian-qemu` 后端出图），判据来自后端描述（公开代码里没有协议细节），在自己的模拟器实例上跑、结束时删除。

实现了、但只有单元测试或人工验证（没有进 selftest）的部分：`psl image build`（调用 stageA 的构建脚本，耗时长）、
`psl sdk shell` / `psl emu console` / 交互式 `psl gdb`（需要终端）、`ssh` 类目标（`psl target add` 等；没有真机）、
`psl new copro-client`（local 模板）、`psl gdb --sysroot target:`、Linux 宿主上的 uid 映射（只在 Docker Desktop 上模拟过）。
没有 `local/` 的公开检出：单元测试和 `psl selftest` 的通用步骤（见 §5 的结果）。

**后续（未实现）**

| 项 | 说明 |
|---|---|
| `psl sdk sysroot` | 导出 sysroot 给宿主上的 clang 交叉编译（macOS 上要放在区分大小写的卷上；工具链文件已支持 `PSL_SYSROOT`） |
| `psl pair` | 真机配对服务：mDNS 广播 + 设备上确认（参照 steamos-devkit-service）；现在模拟器的密钥由启动参数注入 |
| ~~`vivian-qemu` 后端~~ | 已接入（描述里 `available: true`）：e2e、`psl simtest --backend vivian-qemu`、`psl displaytest` 都用它 |
| psl-local 签名 | 现在 psl-local 未签名（只在临时 pacman 配置里 `TrustAll`） |
| ~~宿主 QEMU（HVF）~~ | 已做（M5.8）：macOS 上默认原生 QEMU + HVF，见 [docs/native-emu.md](docs/native-emu.md)；Linux 宿主的原生方式（KVM）没有做 |
| perf / RenderDoc / Tracy | 需要 GPU 栈和更重的依赖 |
| 真机用的 Monado 包/配置 | 替代模拟器专用的 `psl-emu-copro`，走 `device` 数据源 |
| `psl image flash` 等 | 阶段 0（解锁 + 可靠恢复）确认之前保持硬禁用 |
| `psl sdk build --rebase` | 强制重新导出底座（现在要 `docker rmi psl-sdk-base:<sha12> && psl sdk build --force`；只对 Docker 后端，Builder VM 的 SDK 底座见 [sdk/README.md](sdk/README.md)“Builder VM 后端”） |

## 7. 真机到来后会变的地方

| 方面 | 模拟器（今天） | 真机（将来） |
|---|---|---|
| 目标 | `emu:default`，`psl emu start` 自动登记 | `psl target add dev --host 172.16.42.1`（USB NCM）或 `pico-swan.local`（mDNS），`psl target default dev` |
| 密钥 | `psl emu` 经内核命令行凭据注入开发公钥 | 镜像构建前 `cp out/keys/psl_ed25519.pub stageA/rootfs/authorized_keys.local`（`psl target add` 会提示），以后用配对服务 |
| 开发层 | `psl devkit install` = `psl-devkit` + 后端的 `guest_packages`（lavapipe、copro-sim、Monado） | 自动 `--profile device`：只装 `psl-devkit`；`psl-emu-*` 包拒绝安装；GPU 栈待定（Turnip-KGSL / Freedreno） |
| 协处理器 | copro-sim（用户态模拟器 + LD_PRELOAD 垫片） | 真正的协处理器设备节点（先用原厂内核驱动，再换成自写驱动，最后进主线）；Monado 走 `device` 数据源 |
| `psl copro` | 所有命令可用 | 默认只放行只读命令，写操作要 `--allow-write` |
| deploy / run / logs / gdb / strace | 经 SSH | **不变** |
| `psl trace` | 测试内核没有 ftrace，明确报告不可用 | 原厂 GKI 有 ftrace，可用 |
| `psl image flash` | 硬禁用 | 阶段 0 确认后才实现：只写 init_boot 和 `psl_*` 逻辑分区，先备份，永不碰 userdata |
| 自测 | `psl selftest` 全流程（自己的模拟器实例） | 需要一份设备描述（期望的系统名、服务等判据）；emu/stop 步骤换成“目标可达”，其余不变 |

`psl emu` 会保留，用于 CI 和没有设备时的开发。

## 8. 已知限制

- **原生 HVF 下启动快，Docker 后端只有 TCG**：macOS 原生运行方式开机到 SSH 约 7–10 秒（[docs/native-emu.md](docs/native-emu.md)）；
  `PSL_EMU_RUNNER=docker` 时仍只有 TCG，约 20–80 秒（看负载）。`psl displaytest` 在原生方式下默认 `--accel tcg`（原因见同文）。
  带设备模型时的吞吐和分段耗时见 [M5.11 结果](../docs/simulator/m511-results.md) §10–12 和 [gpu-venus.md](../docs/simulator/gpu-venus.md) 8.6。
  （2026-12-11 原文：只有 TCG，Docker Desktop 里没有 KVM，客体里的程序比真机慢一个数量级。）
- **Monado headless 没有帧时序**：样例在运行时不提供帧时序时按自己的节拍（`--hz`）调用 `xrLocateSpace`；正常的 Wait/Begin/End 帧循环只用模拟这种运行时的垫片测过。
- **测试内核没有 ftrace、devtmpfs**：`psl trace` 在模拟器里不可用（明确报告，退出码 3）。
- **`none` 后端没有 XR 运行时**：锁定的包快照里没有公开的 Monado 包；没有 `local/` 的检出只能跑通用步骤。
- **复现依赖缓存**：ALARM 没有快照归档，旧版本包会从镜像站消失；`cache/pkg` 和 `stageA/cache/pkg` 要保留。
- **底座复用的代价**：包集合不变时复用的 SDK 底座可能缺 stageA 后来加的非包文件（头文件和库一致）。
- **快照的磁盘代价**：stageA 重建 rootfs 后，已有实例仍用旧快照，每个旧 sha 约占 790 MiB，直到 `psl emu reset`。
- **没有在这些环境里测过**：Linux 宿主（uid 映射、reflink、9p 的 mapped-xattr）、x86_64 宿主（模拟器镜像要按原生平台重建，SDK 经 qemu-user 会很慢）、macOS 宿主上的交叉模式、rootless Docker / userns-remap。
- **psl-local 未签名**；同一时间只允许一个 `psl pkg build` / `psl pkg remove` 写 psl-local（flock）。
- **开发密钥按检出生成**（`out/keys/`），不区分用户；`ssh` 类目标只用这把密钥登录。
- **gdb 读不到只装在目标上的库的符号**（例如 OpenXR loader 加载的 Monado 运行时）：gdb 会警告，不影响应用本身的断点和回溯；
  要单步进去用 `psl gdb --sysroot target:`。
- **`psl deploy --pkg` 的健康检查只看重启后约 2 秒**：更晚才崩的服务要看 `psl logs -u <服务>`。
- **没有终端时 Ctrl-C 只结束本地的 ssh**：目标上的程序要到下一次写输出时才会退出；需要限时请用 `psl run --timeout`。
  `psl copro --timeout` 仍是本地超时（远端的 copro-cli 同样要到下一次写输出才退出）。
- **只有单元测试的路径**（没有真机）：`ssh` 类目标的主机密钥处理（`known_hosts`、`ssh-keygen -R`）、`psl target list --check` 给出的原因、gdb 在 SDK 容器里核对设备的主机密钥。

## 9. 磁盘占用

下表是 2026-12-11 Docker 后端的数字。现在默认不建这些 Docker 镜像。Builder VM 的占用见 [docs/builder-vm.md](docs/builder-vm.md)：
初始化后约 7.4 GiB；SDK 根 2.1 GiB、底座缓存 1.3 GiB，在它的缓存盘上。

截至最终运行之后（模拟器实例已删除）：

| 项 | 大小 | 说明 |
|---|---|---|
| `psl-sdk:<锁哈希>`（= `psl-sdk:latest`） | 2.61 GB | 其中 1.15 GB 是底座 `psl-sdk-base:<sha12>`（两者共用），SDK 自己 1.46 GB；旧镜像构建成功后自动删除 |
| `psl-emu-qemu:1` | 0.36 GB | 其中 0.20 GB 与已有的 `debian:bookworm` 共用，新增 0.16 GB |
| `devtools/cache/pkg` | 0.26 GB | 包缓存（`stageA/cache/pkg` 只读复用，不重复存） |
| `devtools/out/` | 1.4 MB | psl-local（6 个包）、开发密钥、状态文件 |
| `devtools/out/repo/psl`、`out/image`（用了 `psl repo` / `psl image build --from-repo` 才有） | 18 MB、419 MB | 基础层仓库（14 个包 + 签名）；从仓库构建的 erofs 镜像和清单（`base/README.md` §11；上面的合计不含这两项） |
| `devtools/logs/`、源码 | 约 3 MB | |
| **合计（持久）** | **约 3.0 GB** | Docker 约 2.77 GB + devtools 约 0.27 GB |

运行时另外占用：一个装了开发层的模拟器实例约 0.7 GB（qcow2 覆盖层），外加 rootfs 快照（APFS 克隆，和 stageA 的 ext4 共用块，
stageA 原地改写 ext4 之后才真正占用约 0.8 GB）。`psl emu reset` 删除实例和没人用的快照；`psl selftest` 结束时自动删除它的实例。
`psl sdk clean` 删除被顶替的 SDK/底座镜像（只碰带 `org.psl.kind` 标签的镜像）。
