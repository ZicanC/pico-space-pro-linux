# PSL 开发工具（devtools）

> 给 PICO Space Linux（PSL，PICO Space Pro 上的“Holo Core 式”开源基础系统）写应用、服务和系统组件用的工具链：
> SDK 容器、虚拟设备（QEMU + 模拟协处理器 + Monado）、部署/运行/日志/调试、镜像工具、项目模板、自检。
> **今天没有真机，全部在 Docker + QEMU 里运行；同一套命令将来对真机照样适用。psl 永远不刷写设备。**
> 非官方项目，与 PICO / 字节跳动无关。本目录只在本地：不提交、不推送、不上传。设计见 [DESIGN.md](DESIGN.md)。

## 0. 快速开始

**宿主要求**：macOS（Apple Silicon）或 arm64 Linux；`python3` ≥ 3.9（只用标准库）、Docker（建议 ≥ 4 核 / 6 GiB）、`ssh`；
磁盘 ≥ 15 GiB。psl 依赖同一工作区里已经构建好的 `stageA/`（测试内核、PSL initramfs、rootfs 与锁定数据库），
local 包另需 `pico-copro/` 和 `monado-pico/` 的源码。`psl doctor` 会逐项检查。

从干净检出开始，完整的开发闭环（每条命令都由 `psl selftest` 自动验证过，见 §5）：

```bash
cd devtools
bin/psl doctor                                   # 宿主检查：docker、磁盘、stageA 产物、镜像、本地仓库
bin/psl sdk build                                # SDK 镜像：stageA 锁定 rootfs + 锁定的开发包（首次约 3 分钟）
bin/psl pkg build --all                          # 目标包 → 本地 pacman 仓库 out/repo/psl-local
bin/psl build samples/openxr-hello               # 在 SDK 里编译样例（容器内原生 aarch64）
bin/psl emu start                                # 虚拟设备：QEMU + 测试内核 + PSL initramfs + stageA rootfs
bin/psl devkit install                           # 开发层 + 模拟器后端要求的包（copro-sim、Monado）
bin/psl run samples/openxr-hello -- --frames 150 --check --space stage   # 部署并运行，打印位姿
bin/psl logs --user-unit monado.service -n 50    # 取日志（-u 系统单元、-k 内核、--serial 串口）
bin/psl gdb samples/openxr-hello --batch -b locate_and_print -- --frames 30   # gdbserver + SDK 里的 gdb
bin/psl emu stop
```

或者一条命令跑完以上全部步骤并逐步判定：`bin/psl selftest`（`--quick` 复用已有的包，`--keep` 结束后不关模拟器）。

## 1. 写自己的应用

```bash
bin/psl new --list                               # 模板：openxr-app、systemd-service、copro-client（local）
bin/psl new openxr-app myapp --dir ~/src         # 生成 C11 + CMake 项目（psl.json、PKGBUILD、README）
cd ~/src/myapp
psl build                                        # 在 SDK 容器里编译，安装到 build-psl/install（--release 用 -O2 -g）
psl run -- --frames 100                          # 默认先 build + deploy，再在目标上运行，退出码原样返回
psl gdb -b locate_and_print                      # 交互式 gdb（--batch：命中断点后打印回溯就结束）
psl strace --summary                             # strace -c 并取回输出
psl logs -f                                      # 跟随目标 journal
```

（把 `devtools/bin` 加进 `PATH` 后可以直接写 `psl`。）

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
| `service` | `psl deploy --pkg` 后启用的 systemd 单元 | 无 |

服务类项目（`systemd-service` 模板）走打包路径：`psl deploy --pkg` = `psl pkg build` → psl-local → 目标上 `pacman -S` → `systemctl enable --now`。

## 2. 命令参考

| 命令 | 作用 |
|---|---|
| `psl doctor [--targets] [--json]` | 宿主检查（PASS/WARN/FAIL，有 FAIL 时退出码 1） |
| `psl sdk build [--relock] [--force]` / `sdk clean` | 构建/清理 SDK 镜像 `psl-sdk:<锁哈希>`（并打 `psl-sdk:latest`） |
| `psl sdk shell` / `sdk run [-c 命令行] [-- 程序 参数…]` / `sdk info` | 在 SDK 里交互/执行（当前目录挂到 `/work`）；镜像状态 |
| `psl new <模板> <名字>` / `psl build [目录]` | 项目脚手架；在 SDK 里编译并安装到 `build-psl/install` |
| `psl pkg build <目录…>\|--all` / `pkg list` / `pkg install <包…>` | `makepkg` → psl-local；列出（并校验 sha256）；给目标装包 |
| `psl emu start/stop/status/console/reset/list` | 虚拟设备（`--backend`、`--name`、`--ssh-port`、`--fresh`） |
| `psl target list/add/remove/default` / `psl shell` | 目标登记（模拟器自动登记 `emu:<名字>`）；SSH 到目标 |
| `psl devkit install/status` | 开发层（psl-devkit；模拟器另加后端要求的包并启用其服务） |
| `psl deploy [--pkg]` / `psl run` | 部署（tar 流经 SSH，整体替换）/ 运行（带 OpenXR 环境） |
| `psl logs [-u 单元] [--user-unit 单元] [-k] [-f] [--serial]` | journal / 内核 / 模拟器串口日志 |
| `psl gdb [--batch] [-b 位置]` / `psl strace` / `psl trace record` | 调试器 / 系统调用跟踪 / ftrace（需要内核 ftrace） |
| `psl copro <copro-cli 参数>` | 目标上的 copro-cli（模拟器里自动接 copro-sim；真机上写操作需 `--allow-write`；local） |
| `psl image info/verify/build` | 包装 stageA 的镜像构建与校验 |
| `psl image flash`、`psl device unlock/lock/recovery/backup/reboot-bootloader` | **硬禁用**：打印阶段 0 检查清单，退出码 3，不启动任何子进程 |
| `psl selftest` | 端到端自测（§5） |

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
  所以 SDK 里编出的二进制、gdb 用的 sysroot 与目标逐包一致。
- **只依赖 SSH**：deploy/run/logs/gdb/devkit 对模拟器和将来的真机走完全相同的路径；模拟器只是登记成 `emu:<名字>` 的目标。
- **给目标装包不上网**：目标的 pacman 只看到与 rootfs 相同的锁定数据库 + psl-local（避免“部分升级”）。
- **后端可插拔**：`emu/backends/*.json`（公开）和 `local/emu/backends/*.json`（local）描述协处理器后端：
  QEMU 参数/镜像、要装的包和要启用的服务、自测判据。stageb-qemu 的 Vivian 设备模型以后只需提供一个这样的描述文件。

## 4. 目录、原创与 local

| 路径 | 内容 | 类别 |
|---|---|---|
| `bin/psl`、`psl/` | CLI | 原创 |
| `sdk/` | SDK 包清单、锁、容器内脚本、工具链文件（CMake/Meson/env） | 原创 |
| `emu/` | 模拟器镜像 Dockerfile、容器内启动脚本、公开后端 `none` | 原创 |
| `pkgs/` | `psl-devkit`、`psl-emu-guest` | 原创 |
| `templates/`、`samples/` | `openxr-app`、`systemd-service` 模板；`samples/openxr-hello` | 原创 |
| `tests/unit/` | 单元测试（含约束审计：无二进制/私钥/邮箱，公开文件里无逆向协议标识符） | 原创 |
| `local/pkgs/` | `pico-copro`、`psl-copro-sim`、`monado-pico`、`psl-emu-copro` | **local**（依赖逆向代码） |
| `local/emu/backends/` | `copro-sim`（默认后端）、`vivian-qemu`（占位） | **local** |
| `local/templates/` | `copro-client` | **local** |
| `local/sdk-tests/` | 在 SDK 里构建 Monado + pico_swan 的测试 | **local** |
| `logs/` | 本地运行记录（`.gitignore`，不发布） | 本地 |
| `out/`、`cache/` | 生成物：本地仓库、模拟器实例、密钥、包缓存（`.gitignore`） | 生成物 |

将来并入公开仓库时，除 `local/`、`logs/`、`out/`、`cache/` 外都可以入库；`tests/unit/test_audit.py` 会检查公开部分
没有混进逆向得来的协议标识符、没有依赖 local 包。没有 `local/` 的检出仍然可用：默认后端退回 `none`（纯 Linux 虚拟机，
没有 XR 运行时），自测里与协处理器有关的步骤记为 SKIP。

## 5. 验证记录

（待端到端验证完成后填写。）

## 6. MVP 与后续

（待定稿。）

## 7. 真机到来后会变的地方

（待定稿。）

## 8. 已知限制

（待定稿。）

## 9. 磁盘占用

（待定稿。）
