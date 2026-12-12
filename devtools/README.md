# PSL 开发工具（devtools）

> 给 PICO Space Linux（PSL，PICO Space Pro 上的“Holo Core 式”开源基础系统）写应用、服务和系统组件用的工具链：
> SDK 容器、虚拟设备（QEMU + 模拟协处理器 + Monado）、部署/运行/日志/调试、镜像工具、项目模板、自检。
> **今天没有真机，全部在 Docker + QEMU 里运行；同一套命令将来对真机照样适用。psl 永远不刷写设备。**
> 从主仓库运行 `tools/workspace.py psl doctor`。下文的 `bin/psl` 命令以构建副本为例，详见 [工作区指南](../docs/workspace.md)。设计见 [DESIGN.md](DESIGN.md)。

## 0. 快速开始

**宿主要求**：macOS（Apple Silicon）或 arm64 Linux；`python3` ≥ 3.9（只用标准库）、Docker（建议 ≥ 4 核 / 6 GiB）、`ssh`；
磁盘 ≥ 15 GiB。psl 依赖同一工作区里已经构建好的 `stageA/`（测试内核、PSL initramfs、rootfs 与锁定数据库，以及构建时导入的宿主镜像 `psl-alarm-host`），
local 包另需 `pico-copro/` 和 `monado-pico/` 的源码。`psl doctor` 会逐项检查。

从干净检出开始，完整的开发闭环（`psl selftest` 在它自己的模拟器实例上自动跑同样的流程并逐步判定，见 §5）：

```bash
cd devtools
bin/psl doctor                                   # 宿主检查：docker、磁盘、stageA 产物、镜像、本地仓库
bin/psl sdk build                                # SDK 镜像：stageA 锁定 rootfs + 锁定的开发包（首次约 3 分钟）
bin/psl pkg build --all                          # 目标包 → 本地 pacman 仓库 out/repo/psl-local
bin/psl build samples/openxr-hello               # 在 SDK 里编译样例（容器内原生 aarch64）
bin/psl emu start                                # 虚拟设备：QEMU + 测试内核 + PSL initramfs + stageA rootfs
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
psl build                                        # 在 SDK 容器里编译，安装到 build-psl/install（--release 用 -O2 -g）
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
| `psl sdk build [--relock] [--force]` / `sdk clean [--dry-run]` | 构建/清理 SDK 镜像 `psl-sdk:<锁哈希>`（并打 `psl-sdk:latest`）；只有锁定数据库、rootfs 的包集合或 `sdk/packages.txt` 变了才要 `--relock`（`psl sdk info` 会提示） |
| `psl sdk shell` / `sdk run [-w 目录] [-n] [--root] (-c 命令行 \| -- 程序 参数…)` / `sdk info [--json]` | 在 SDK 里交互/执行（当前目录挂到 `/work`；`-n` 不接 stdin；`--` 后是 exec 形式，`-c` 经 `bash -lc`）；镜像与锁/配方是否一致 |
| `psl new <模板> <名字>` / `psl build [目录]` | 项目脚手架；在 SDK 里编译并安装到 `build-psl/install` |
| `psl pkg build <目录…>\|--all [--no-check] [--rebuild] [--allow-older]` / `pkg list [--json]` / `pkg remove <包…>` / `pkg install <包…>` | `makepkg` → psl-local（输入没变就跳过，版本自动递增、永不重复）；列出并校验 sha256；从 psl-local 删包（不卸载目标上的）；给目标装包 |
| `psl emu start/stop/status/console/reset/list` | 虚拟设备（`--backend`、`--name`、`--ssh-port`、`--fresh`） |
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
| `psl displaytest [--list] [--link bypass\|dpu\|mr] [--path window\|lease] [--case 用例] [--replay capture.json]` | 显示链路用例：帧有没有经过设备模型。现场运行起带取帧点的虚拟设备（两次启动，约 15 分钟），五个用例里四个是注入故障后必须失败的反向用例；离线回放一份保存下来的采集结果。不在 `psl selftest` 的 21 步里（DESIGN.md §7.2）。`--link dpu` 是另一组独立的用例（里程碑 M2）：DPU 链路模式的 4160×2176 链路帧（DFS **实验格式**），模型解帧内元数据、每眼展开成 3552×3840，面板输出对一张独立算出的参考图按中心区、分区边界、外围三类区域查误差，八个用例里七个是反向用例（错眼、错帧号、错分区、四种损坏的元数据）；一次启动（DESIGN.md §7.3）。`--link mr` 是第三组（里程碑 M3，全部是**实验格式**）：MR 透视的 7104×3840 双倍宽链路帧（右半是 Alpha 图），模型拆出 Alpha、与虚拟房间的相机画面混合；九个用例：相机画面和虚拟窗口同屏、相机断流、刷新率切换、模型显示服务复位、合成器重启、Gamma 一级的屏端处理，和三个反向用例（Alpha 反相、相机帧换成旧帧、恢复没有发生）；一次正向运行加四次不接合成器的模型变体（DESIGN.md §7.4） |

## 3. 架构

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
  QEMU 参数/镜像、要装的包和要启动的单元、自测判据。stageb-qemu 的 Vivian 设备模型以后只需提供一个这样的描述文件。

## 4. 目录、原创与 local

| 路径 | 内容 | 类别 |
|---|---|---|
| `bin/psl`、`psl/` | CLI | 原创 |
| `sdk/` | SDK 包清单、锁、容器内脚本、工具链文件（CMake/Meson/env） | 原创 |
| `emu/` | 模拟器镜像 Dockerfile、容器内启动脚本、公开后端 `none` | 原创 |
| `pkgs/` | `psl-devkit`、`psl-emu-guest` | 原创 |
| `templates/`、`samples/` | `openxr-app`、`systemd-service` 模板；`samples/openxr-hello` | 原创 |
| `tests/unit/` | 单元测试（含约束审计：无二进制/私钥/邮箱，公开文件里无逆向协议标识符） | 原创 |
| `base/` | 基础层软件包仓库 `psl`：设计（`DESIGN.md`）、说明和验证记录（`README.md`）、`repo.conf`、`versions.lock`、原创的包配方（`pkgs/`）、从仓库构建镜像的脚本（`image/`）、测试（`tests/`） | 原创 |
| `local/base-pkgs/` | `psl-keyring`（内容取决于本机密钥）、`psl-xr`（依赖 local 包的元包） | **local** |
| `provision/` | 安装/还原：设计（`DESIGN.md`）、说明（`README.md`）、假的 fastboot、设备布局档案（只有结构）、交叉验证和 QEMU 端到端测试 | 原创 |
| `local/provision/` | 真机的 journal、备份清单和解锁文件（现在不存在；真机路径被代码常量关着） | **local** |
| `local/pkgs/` | `pico-copro`、`psl-copro-sim`、`monado-pico`、`psl-emu-copro` | **local**（依赖逆向代码） |
| `local/emu/backends/` | `copro-sim`（默认后端）、`vivian-qemu`（占位） | **local** |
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
`base/DESIGN.md`；全部测试是 `base/tests/run-all.sh`。只在容器和 QEMU 里验证过。

## 5. 验证记录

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

MR 透视（里程碑 M3，2026-12-12；`tools/workspace.py psl displaytest --link mr [--path lease]`，DESIGN.md §7.4）。**全部是实验格式**：
Alpha 载体（双倍宽链路帧，Bypass 7104×3840，右半是 Alpha 图）、混合公式、相机目录和合成标定、平面单应重投影、屏端处理、虚拟时钟、
断流的判定，都是本项目的约定，没有原厂证据；结论等级是**合成测试**。只做了 Bypass，DPU 的 8320×2176 没有做端到端。

- **用的版本**。模型镜像固定在 `psl-emu-vivian-qemu:m4repl-2026-12-12T10-31-11Z-5f99a02ea46d`（`73c8e89237f2`）；内核 `emu-hmd`
  （窗口路径也用它，只是不给 `psl_non_desktop`）；相机目录固定成 `simulator/out/camera` 的一份拷贝（`PSL_DISPLAYTEST_CAMERA_DIR`；模拟器会话当天原地重渲过一次，重渲前后逐字节相同）；
  客体里的包取自合成器会话的 `compositor/out/repo`，并用 `PSL_DISPLAYTEST_PACKAGE_DIR` 固定成同一组：`monado-pico 25.1.0-12`（sha256 `6626cdb06005…`）、`psl-compositor 0.1.0-5`
  （`4d7111594443…`）、`psl-compositor-tests 0.1.0-7`（`677dfc490cb5…`）。合成器提交 `b262338` 时是 `25.1.0-11` 和 `0.1.0-6`，
  第一次完整运行用的就是那两个（`04101767…`、`79a53abc…`）；之后它的工作区又往前走了，旧文件已经不在 `out/repo` 里。
- **现场结果**（窗口路径和 DRM 租约路径各一遍，都是全尺寸 7104×3840）：9 个用例里 **8 个 PASS、`camera-stall` FAIL，两条路径相同**
  （窗口 `logs/displaytest-20261212-083423.log`、`out/evidence/20261212-133423-display/`；租约 `logs/displaytest-20261212-072154.log`、
  `out/evidence/20261212-122154-display/`）。

  | 用例 | 窗口 | 租约 | 说明 |
  |---|---|---|---|
  | `chain`：相机画面和虚拟窗口同屏 | PASS | PASS | 14 个检查点；全透明处是相机画面、半透明处按公式、全不透明处是图形，左右眼都对 |
  | `camera-stall`：相机断流和恢复 | **FAIL** | **FAIL** | 第一处失败 `mr-disturbance`，见下一条；`mr-recovery` 通过 |
  | `hz-switch`：72 → 90 Hz | PASS | PASS | 切换后帧间隔 11111111 ns，检查点重新通过 |
  | `svc-reset`：模型显示服务复位 | PASS | PASS | 之后屏是开的、混合继续 |
  | `compositor-restart`：运行时服务重启 | PASS | PASS | 帧号从 1 重新开始，之后屏是开的、混合继续 |
  | `screen-gamma`：Gamma 一级 | PASS | PASS | 不接合成器的模型变体 |
  | `alpha-inverted` | PASS | PASS | 按预期在 `mr-transparent` 检出 |
  | `camera-stale` | PASS | PASS | 按预期在 `mr-camera` 检出 |
  | `no-recover` | PASS | PASS | 按预期在 `mr-recovery` 检出 |

- **`camera-stall` 没有通过，原因在模型和它的文档对不上**，判据没有改：相机断流本身被判出来了（两只眼各一条断流记录，上报了
  `VST_CAMERA_ABNORMAL`，显示服务进了 abnormal），开发工具顶替 AP 驱动清异常、重新开屏之后相机也恢复了，恢复后的 4 帧全部通过。
  失败的是“断流期间保持最后一帧”：`b18-mr-model.md` §4 写的是每只眼存一份面板大小的相机平面、断流期间面板的相机部分和上一帧逐像素
  相同；实际上不带故障注入的模型在断流的第 2 帧（帧号 16）没有保持，而是把旧的相机帧按当前的显示位姿重新投影了一遍——按“保持”算有
  2101 个抽样点不符，按“重投影旧帧”算是 0 个。带 `no-recover` 注入的模型倒是保持的。两种做法哪一种对，要 Stage B 定（改模型或改文档），
  定了以后这里的期望值跟着走。
- 在这两次之前的运行，留着没有删：`out/evidence/20261212-110151-display/`（窗口；`camera-stall` 的失败是开发工具自己把断流期间的
  落盘图提前删掉了，已修）；一次在 90 Hz 下误判了第二次断流，中断了，没有记录（原因和处理见 DESIGN.md §7.4 的“相机目录”：断流门限
  从 5 改成了 6）；`out/evidence/20261212-115524-display/`（窗口，结果和上表相同，那时记录里还没有“按重投影算”的对照数字）；
  还有一次刚起就失败（模拟器会话正在原地重渲相机目录），没有写出记录。
- **期望值是开发工具自己算的**（`psl/mr.py`）：图案定义 + 相机帧（按虚拟时钟选帧、平面单应重投影）+ 混合公式，不经过模型的混合代码。
  两条路径上、所有通过的帧里，面板的抽样点（每眼约 10.6 万个）与期望值的最大偏差是 **0**，上限是 2（半透明区 4），没有压线；
  载体（链路帧两个半边对图案定义）的最大偏差也是 0。相机取样位置的 1 个像素容差在部分帧里用到了，每帧最多 20 个点（约万分之二）。
- **吞吐单列**（宿主的实际耗时，软件渲染，和模拟时间无关，不参与判定）：有应用画面时，窗口路径各段每帧的中位数是 26.0–42.9 秒（宿主 1 分钟负载 12.6–15.1），租约路径 17.6–35.2 秒（负载 12.3–20.3）；
  合成器会话在更重的负载下量到过 70–85 秒。72 Hz 实时要 13.9 毫秒一帧，差三个数量级，所以时序只在模型的虚拟时钟上验证。
  每一段的数字在证据记录的 `display.mr.throughput` 里。
- **没有验证的**：原厂的 Alpha 载体、混合、相机标定和重投影、屏端处理的顺序和表——全都没有证据；DPU 的 MR 帧；深度（只有 2 米处一个平面）；
  屏端处理的另外四级（只在模型的单元级测试里验证）；真机换刷新率时的黑屏和重同步（这里只切了模型的虚拟时钟）；多图层应用的 Alpha
  （合成器那边现在全是 1）；故障注入和 Gamma 的四个用例不接合成器（重放正向运行留下的一帧）；相机帧被换成旧帧主要靠模型自己记的帧号对
  开发工具推出的帧号检出，像素只是第二道。

新模型镜像上的回归（2026-12-12，镜像 `73c8e89237f2`，就是上面 MR 用的那一个；Stage B 在这一版里把眼输出上的帧号标记带改成跟
`frame-mark-origin`、`frame-mark-cell` 走，DPU 模式下从左上角挪到了左下角，所以两个 DPU 后端的 `mark.panel_origin` 改成了 `bl`，
误差比较多去掉面板左下角那 512×8 的一块）：

- M2 的 DPU 用例：窗口路径 **8/8 PASS**（`logs/displaytest-20261212-075025.log`，`out/evidence/20261212-125025-display/`），
  租约路径 **8/8 PASS**（`logs/displaytest-20261212-075928.log`，`out/evidence/20261212-125928-display/`）。各类区域的误差数字和 M2 那次
  相同（最大 2，仍然压线）。模型的证据表现在给眼输出记了帧号，和开发工具自己从像素里解出的逐帧相同（M2 那次证据表里眼输出的帧号全是
  空的，判定用的一直是开发工具自己解的值）。
- Bypass 的 5 个用例（窗口路径）：**5/5 PASS**（`logs/displaytest-20261212-080733.log`，`out/evidence/20261212-130733-display/`）。
- 21 步自测里的 20 步（`--quick --keep-going --skip repo`）：**20 步 PASS，496 秒**（`logs/selftest-20261212-082425.log`，
  `out/evidence/20261212-133241-selftest/`）；`repo` 步骤和上次一样没有跑（基础仓库的锁还没有更新）。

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
  可插拔后端（`none` 公开；`copro-sim` 默认、`vivian-qemu` 占位，local）。
- 开发层和给目标装包：锁定快照 + psl-local，经 SSH 反向隧道，模拟器和真机同一条路径；干净检出（包缓存为空）也能装。
- 开发闭环：`psl deploy/run/shell/logs/gdb/strace`，只依赖 SSH；读到模拟协处理器经 Monado 给出的位姿；`psl copro`（只读命令默认放行）。
- 服务打包部署：`psl new systemd-service` → `psl deploy --pkg`（装包、启用、重启并确认在运行），重新部署确实换了进程。
- 镜像工具 `psl image info/verify`（包装 stageA）；刷写/解锁/恢复类命令硬禁用。
- 安装/还原 `psl install` / `psl restore` / `psl simdev`：**只在模拟设备和 QEMU 里验证**，真机路径被闸门关着（`provision/README.md`）。
- 基础层软件包仓库 `psl repo` 和从仓库构建镜像 `psl image build --from-repo`：包和镜像都逐字节可复现，镜像在模拟器里
  启动到 systemd running；只在容器和 QEMU 里验证（`base/README.md`）。
- 自测 `psl selftest`：20 步，判据来自后端描述（公开代码里没有协议细节），在自己的模拟器实例上跑、结束时删除。

实现了、但只有单元测试或人工验证（没有进 selftest）的部分：`psl image build`（调用 stageA 的构建脚本，耗时长）、
`psl sdk shell` / `psl emu console` / 交互式 `psl gdb`（需要终端）、`ssh` 类目标（`psl target add` 等；没有真机）、
`psl new copro-client`（local 模板）、`psl gdb --sysroot target:`、Linux 宿主上的 uid 映射（只在 Docker Desktop 上模拟过）。
没有 `local/` 的公开检出：单元测试和 `psl selftest` 的通用步骤（见 §5 的结果）。

**后续（未实现）**

| 项 | 说明 |
|---|---|
| `psl sdk sysroot` | 导出 sysroot 给宿主上的 clang 交叉编译（macOS 上要放在区分大小写的卷上；工具链文件已支持 `PSL_SYSROOT`） |
| `psl pair` | 真机配对服务：mDNS 广播 + 设备上确认（参照 steamos-devkit-service）；现在模拟器的密钥由启动参数注入 |
| `vivian-qemu` 后端 | 接入 stageb-qemu 的 Vivian PCIe 设备模型和客体驱动：只需它的 QEMU 镜像/内核产物，并把占位描述改成 `available: true` |
| psl-local 签名 | 现在 psl-local 未签名（只在临时 pacman 配置里 `TrustAll`） |
| 宿主 QEMU（HVF） | Docker Desktop 里只能 TCG；宿主装了带 HVF 的 qemu 时可直接在宿主跑，未实现 |
| perf / RenderDoc / Tracy | 需要 GPU 栈和更重的依赖 |
| 真机用的 Monado 包/配置 | 替代模拟器专用的 `psl-emu-copro`，走 `device` 数据源 |
| `psl image flash` 等 | 阶段 0（解锁 + 可靠恢复）确认之前保持硬禁用 |
| `psl sdk build --rebase` | 强制重新导出底座（现在要 `docker rmi psl-sdk-base:<sha12> && psl sdk build --force`） |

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

- **只有 TCG**：Docker Desktop 里没有 KVM，模拟器开机到 SSH 约 20–80 秒（看负载），客体里的程序比真机慢一个数量级。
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
