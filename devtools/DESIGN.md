# PSL 开发工具（devtools）设计

> 范围：给 PICO Space Linux（PSL）这层“Holo Core 式”基础系统写应用、驱动用户态和系统组件的开发者用的工具链。
> **今天没有真机**：所有工具都必须在 Docker + QEMU 里完整可用；同一套命令将来换成真机目标时不改用法。
> 本项目不是 PICO 官方项目。本目录只在本地，不提交、不推送、不上传。

## 0. 设计原则

1. **一个前端，多个目标**：所有操作都通过 `psl <子命令>`，操作对象是一个“目标”（target）：现在是模拟器，将来是真机（USB NCM / Wi-Fi 上的 SSH）。部署、运行、日志、调试只依赖“目标能 SSH”，不依赖 QEMU。
2. **包装，不复制**：镜像构建、rootfs、initramfs、测试内核都调用 `work/stageA` 的现有脚本和产物；pico-copro、copro-sim、monado-pico 的源码在构建时从原目录复制，不在这里另存一份。
3. **可复现**：SDK = stageA 的锁定 rootfs（178 个包，逐位可复现）+ 同一份锁定同步数据库里解析出来的开发包（`sdk/packages.lock`，带 sha256）。模拟器不改 stageA 产物：qcow2 写时复制层叠在原 ext4 上。
4. **安全**：刷写、解锁、恢复类命令存在但**硬禁用**（没有开关能打开），不调用 fastboot/adb/edl。模拟器只用开源组件（测试内核、PSL initramfs、由测试内核模块生成的“伪 vendor_boot”），不含任何原厂文件。
5. **宿主依赖最少**：macOS/Linux 上只要 `python3`（≥3.9，只用标准库）、`docker`、`ssh`。QEMU、工具链、gdb 都在容器里。Docker 一律用只含 `{}` 的 `DOCKER_CONFIG`（不弹钥匙串）。
6. **逆向产物隔离**：依赖逆向代码（pico-copro、copro-sim、monado-pico）的部分全部放在 `local/` 下，只在本地使用；其余是原创代码，将来可以进公开仓库。

## 1. 参照：Valve / Collabora 怎么做 SteamOS（Steam Frame）开发

从 `~/Documents/GitHub/SteamFrameOS` 的分析里能看到（只参照做法，没有复制任何文件）：

| SteamOS 的做法 | PSL devtools 对应 |
|---|---|
| 设备侧 `steamos-devkit-service`（Python HTTP 服务，`User=steamos`）+ polkit 助手 `steamos-devkit-mode` + DNS-SD 广播；宿主侧 devkit 客户端配对后用 SSH/rsync 把游戏推到设备 | `psl target` + `psl deploy`/`run`/`logs`/`gdb` 全走 SSH；目前密钥由模拟器启动参数注入（§4.3），真机配对服务（mDNS + 设备上确认）列为后续 |
| 镜像里直接带 `gdb`、`strace`、`perf`、`valgrind`、`renderdoc` | 开发层元包 `psl-devkit`（gdb/gdbserver、OpenXR loader、诊断脚本），用 pacman 装到目标上，不进基础镜像 |
| Steam Runtime / Holo Core 用 Docker 容器做 SDK | `psl sdk`：以锁定 rootfs 为底的 arm64 容器，头文件和库与目标逐包一致 |
| RAUC + `atomic-update-keep.conf` 指定更新时保留的 `/etc` 内容 | 不在 devtools 范围（stageA 的 A6）；devtools 只做 `psl image build/verify/info` 包装 |
| SteamOS 研究 VM：QEMU + qcow2 覆盖层 + 专用 SSH 端口 + 串口/QMP 套接字 | `psl emu`：同样的结构，但内核用 stageA 的“按原厂 GKI 配置”的测试内核、启动链用 PSL initramfs |

## 2. 工具清单（MVP / 后续）

| 命令 | 作用 | 状态 |
|---|---|---|
| `psl doctor` | 宿主检查：python、docker（arm64 能否运行）、`DOCKER_CONFIG`、磁盘余量、ssh、stageA 产物、SDK/模拟器镜像、本地仓库 | MVP |
| `psl sdk build [--relock]` | 构建 SDK 镜像 `psl-sdk:<锁哈希>` | MVP |
| `psl sdk shell` / `psl sdk run -- 命令` / `psl sdk info` | 在 SDK 里交互/执行；当前目录挂到 `/work` | MVP |
| `psl sdk sysroot --out DIR` | 导出 sysroot 给容器外的交叉工具链（clang `--target` + `--sysroot`） | 后续（工具链文件已支持 `PSL_SYSROOT`） |
| `psl new <模板> <名字>` | 项目脚手架：`openxr-app`、`systemd-service`；`copro-client`（local） | MVP |
| `psl build [目录]` | 按 `psl.json` 在 SDK 里配置+编译+安装到 `build-psl/install` | MVP |
| `psl pkg build <PKGBUILD 目录>` / `psl pkg list` | SDK 里 `makepkg`，结果进本地 pacman 仓库 `psl-local` | MVP |
| `psl emu start/stop/status/console/reset` | 虚拟设备：QEMU arm64 + 测试内核 + PSL initramfs + stageA rootfs（qcow2 覆盖层）+ 协处理器后端 | MVP |
| `psl target list/add/remove/default` | 目标登记（`emu:<名字>` 自动登记；`ssh` 类目标给真机/其它 Linux 机器） | MVP |
| `psl devkit install [--profile emu]` | 在目标上装开发层（`psl-devkit`；模拟器另加 `psl-emu-guest`、copro-sim、monado-pico） | MVP |
| `psl pkg install <包…>` | 从“锁定快照 + 本地仓库”给目标装任意包（同一机制） | MVP |
| `psl deploy [目录]` | 把 `build-psl/install` 推到目标 `~/apps/<名字>` | MVP |
| `psl run [目录] [-- 参数]` | 在目标上运行（带 OpenXR 环境） | MVP |
| `psl shell [-- 命令]` | SSH 到目标 | MVP |
| `psl logs [-u 单元] [-f] [--kernel] [--serial]` | journal / dmesg / 模拟器串口日志 | MVP |
| `psl gdb [目录] [--break 符号] [--batch]` | 目标上 gdbserver，SDK 里 gdb（sysroot 与目标一致） | MVP |
| `psl strace [目录] [-- 参数]` | 目标上 strace 运行并取回输出 | MVP |
| `psl trace record` | trace-cmd 录制并取回（原厂 GKI 有 ftrace；测试内核没有，模拟器里给出明确提示） | 钩子（模拟器内不可用） |
| `psl copro …` | 目标上的 `copro-cli`（模拟器里自动接 copro-sim） | MVP（local） |
| `psl image build/verify/info` | 调用 stageA 的 rootfs/initramfs 构建与校验 | MVP |
| `psl image flash`、`psl device unlock/recovery/backup` | **硬禁用**：打印阶段 0 检查清单后以退出码 3 结束 | 禁用到阶段 0 确认 |
| `psl selftest [--quick]` | 端到端自测（§7） | MVP |
| `psl pair`（mDNS + 设备上确认的配对服务） | 真机配对，参照 steamos-devkit-service | 后续 |
| perf / RenderDoc / Tracy 集成 | 需要 GPU 栈和更重的依赖 | 后续 |

## 3. SDK（`sdk/`）

**底座就是目标 rootfs**：从 stageA 的 `out/rootfs/psl-rootfs-aarch64.ext4` 只读挂载、打 tar 流直接 `docker import`（不落盘），得到 `psl-sdk-base:<rootfs sha256 前 12 位>`。再在容器里用**同一份锁定同步数据库**（`stageA/cache/rootfs-lock-db`）`pacman -S` 开发包，`docker commit` 成 `psl-sdk:<lock 哈希>`（并打 `psl-sdk:latest`）。

- `sdk/packages.txt`：顶层开发包（`base-devel cmake ninja meson git python gdb openxr vulkan-headers vulkan-icd-loader glslang eigen` 等，逐项写理由）。
- `sdk/packages.lock`：`--relock` 时对锁定数据库解析出的闭包（仓库/名字/版本/文件名/sha256）+ 数据库的 sha256（必须等于 stageA `packages.lock` 里记录的值）。默认构建按锁安装并核对“已装集合 = rootfs 集合 ∪ SDK 锁”。
- 包缓存：`devtools/cache/pkg`（可写）+ `stageA/cache/pkg`（只读复用）；签名由 pacman 用数据库里的 PGPSIG 和 rootfs 自带的 archlinuxarm-keyring 校验（`SigLevel = Required`）。
- 限制同 stageA：ALARM 没有快照服务，旧版本包可能从镜像站消失，复现依赖保留缓存。
- 镜像里：构建用户 `psl`（uid 1000，与目标一致；makepkg 不能用 root）、`/opt/psl-sdk/{toolchain.cmake,meson-cross.ini,env.sh}`、`/opt/psl-sdk/manifest.txt`。
- 工具链文件：容器内是原生 aarch64（Apple Silicon/arm64 Linux 原生运行；x86_64 宿主由 Docker 的 qemu-user 透明运行）；设置 `PSL_SYSROOT` 时切换为 clang `--target=aarch64-unknown-linux-gnu --sysroot=$PSL_SYSROOT` 的真交叉模式，pkg-config 指向 sysroot。
- 容器约定：`--platform linux/arm64`，加入 Docker 网络 `psl-net`（这样容器里的 ssh/gdb 能按名字连到模拟器容器；Docker Desktop 的容器连不到宿主只监听 127.0.0.1 的端口，已实测），`-v 项目:/work`，`MAKEFLAGS=-j6`（Docker VM 只有 10 核 / 7.75 GiB，且和别的会话共用）。

## 4. 虚拟设备（`emu/`，`psl emu`）

### 4.1 组成

```
宿主 127.0.0.1:2242 ──(docker -p)──> 容器 psl-emu-<名字>（镜像 psl-emu-qemu，Debian bookworm + qemu-system-aarch64，TCG）
                                     └ QEMU virt, -cpu max, 4 核, 3 GiB
                                        kernel = stageA/out/test-kernel/Image（6.12.58，配置逐项对齐原厂 GKI）
                                        initrd = 伪 vendor_boot ramdisk（virtio_blk/zram 等开源模块）‖ PSL initramfs（和真机一样直接拼接）
                                        vda    = out/emu/<名字>/root.qcow2 → 只读后备 stageA/out/rootfs/psl-rootfs-aarch64.ext4
                                        net    = virtio-net + user 网络，hostfwd 22 → 2242
                                        9p     = 共享目录 out/emu/<名字>/share（标签 pslshare，客体挂在 /mnt/host）
                                        串口   = out/emu/<名字>/serial.log + 套接字（psl emu console）
```

- 启动参数：`console=ttyAMA0 panic=-1 psl.root=label:pslroot` + systemd 凭据（§4.3）。不改 stageA 的任何文件；stageA 产物的 sha256 记在 `emu.json` 里，变了就要求 `psl emu reset`。
- 停机：先 SSH `systemctl poweroff`（QEMU 带 `-no-reboot`，客体关机即退出），超时再 `docker stop`。
- 性能：Docker Desktop 里没有 KVM，只能 TCG。宿主装了带 HVF 的 qemu 时可以直接在宿主跑（`--engine host`，后续；本机没有宿主 qemu，未验证）。

### 4.2 协处理器后端（可插拔）

后端是 `emu/backends/<名字>.json` 描述文件，Python 代码不需要改：

| 后端 | 内容 | Monado 数据源 |
|---|---|---|
| `none` | 没有协处理器 | `synthetic`（Monado 驱动内置的合成轨迹） |
| `copro-sim`（默认，local） | 客体里跑用户态模拟器 copro-sim（`psl-copro-sim.service`），客户端经 LD_PRELOAD 垫片把 `/dev/literpc*`、`/dev/lq` 转给它 | `sim` |
| `vivian-qemu`（预留给 stageb-qemu） | QEMU 里的 Vivian PCIe 设备模型 + 客体内核驱动，出现真正的 `/dev/literpc*` | `device`（与真机相同，不用垫片） |

描述文件字段：`qemu_image`（换成带设备模型的 QEMU 镜像）、`qemu_args`、`kernel`/`initrd_extra`（换内核或追加 ramdisk）、`guest_packages`（`psl devkit install --profile emu` 时追加安装）、`monado_env`。stageb 的会话只要提供一个这样的 JSON 和对应产物即可接入。

### 4.3 不改镜像的客体配置：systemd 凭据

systemd 262 支持在内核命令行上传凭据：`systemd.set_credential_binary=tmpfiles.extra:<base64>`。`systemd-tmpfiles-setup.service` 会把它当成额外的 tmpfiles.d 配置执行，用来写：

- `/etc/ssh/authorized_keys.d/psl`：devtools 生成的开发密钥（`out/keys/psl_ed25519.pub`；stageA 的 sshd 已认这个路径）；
- `/etc/psl/emulator`：标记文件（写入后端名），客体里的工具据此知道自己在模拟器里。

公钥出现在 `/proc/cmdline` 里没有问题；真机上公钥由镜像构建（stageA 的 `authorized_keys.local`）或后续的配对服务提供。

### 4.4 给目标装软件：锁定快照 + 本地仓库，经 SSH 反向隧道

目标上的 pacman 不直接上网（镜像站只有最新版本，混装会“部分升级”）。`psl devkit install` / `psl pkg install`：

1. 宿主起一个只读 HTTP 服务（Python 标准库），提供 `core/extra/alarm` = **与 rootfs 相同的锁定数据库** + 包缓存里的文件（缺的文件按锁定版本从镜像站补下载进缓存），以及 `psl-local` = 本地构建的包；
2. `ssh -R 127.0.0.1:<口>:127.0.0.1:<宿主口> 目标 sudo pacman --config /tmp/psl-pacman.conf -Sy --needed …`；
3. 官方包的签名照常用数据库里的 PGPSIG 校验；`psl-local` 未签名（`SigLevel = Optional TrustAll`，只在这份临时配置里），签名列为后续。

模拟器和真机用的是完全相同的路径。

## 5. 目标上的包（PKGBUILD，用 `psl pkg build` 构建）

| 包 | 内容 | 类别 |
|---|---|---|
| `psl-devkit` | 元包：gdb（gdbserver）、openxr（loader）、vulkan-icd-loader；`psl-app-run`（带 OpenXR 环境运行应用）、`psl-devkit-info` | 原创 |
| `psl-emu-guest` | 模拟器专用：vulkan-swrast（Mesa lavapipe，Monado 的 null 合成器需要 Vulkan）、`/mnt/host` 9p 挂载单元、`psl` 用户 linger、按 `/etc/psl/emulator` 选择 Monado 环境 | 原创 |
| `pico-copro` | `libpicocopro`（静态+动态）、头文件、`copro-cli` | local |
| `psl-copro-sim` | copro-sim（带位姿生成器的版本，来自 monado-pico/sim）+ LD_PRELOAD 垫片 + `psl-copro-sim.service` + `psl-copro-env` 包装 | local |
| `monado-pico` | Monado v25.1.0 + `pico_swan` 驱动（monado-pico 的工作树），`monado-service` 作为 `psl` 用户的 systemd 用户服务，激活运行时 JSON | local |

Monado 运行方式：`psl` 用户 linger + 用户单元 `psl-monado.service`（null 合成器，`XRT_COMPOSITOR_NULL=1`）；模拟器里由 `psl-emu-guest` 的 drop-in 加上 `LD_PRELOAD=垫片`、`PICO_SWAN_SOURCE=sim`；真机上没有这个 drop-in，走 `device` 源。

## 6. 项目模板与样例

`psl.json`（项目清单，JSON 便于 Python 3.9 标准库解析）：

```json
{ "name": "openxr-hello", "build": "cmake", "run": "bin/openxr-hello", "sdk_deps": [], "target_deps": ["psl-devkit"] }
```

- `templates/openxr-app`：C11 + CMake；headless OpenXR（`XR_MND_headless`）应用：建实例/会话、跑帧循环、`xrLocateSpace(VIEW, LOCAL)` 打印位姿，可选“检查模式”对位姿做断言（自测用）。
- `templates/systemd-service`：小守护进程 + 单元文件 + PKGBUILD，演示打包和 `psl pkg install`。
- `local/templates/copro-client`：用 pico-copro 启动头部追踪、从位姿队列读数据的最小客户端（依赖逆向代码，local）。
- `samples/openxr-hello`：由 `openxr-app` 模板生成的样例，端到端测试用它。

## 7. 验证（`psl selftest`）

| 步骤 | 判据 |
|---|---|
| 单元测试 | `python3 -m unittest`：命令行拼装、凭据编码、清单解析、刷写硬禁用（假 fastboot/adb 不能被调用） |
| doctor | 全部必需项通过 |
| SDK | 镜像存在且 `manifest` 与锁一致；SDK 里 `cc` 编出的程序是 aarch64 ELF |
| 包 | 五个包构建成功并进入 `psl-local` |
| 样例 | `psl build samples/openxr-hello` 成功 |
| 模拟器 | `psl emu start` 后 SSH 可用、`systemctl is-system-running` 为 running/degraded 且无 PSL 单元失败 |
| devkit | `psl devkit install --profile emu` 成功，monado 服务和 copro-sim 运行 |
| 部署+运行 | `psl deploy` + `psl run`：OpenXR 会话建立，读到 N 帧 VALID+TRACKED 的位姿，且位姿随时间变化（来自模拟器的轨迹） |
| 日志 | `psl logs -u` 能看到 Monado 选中 `pico_swan`、copro-sim 收到 START |
| 调试 | `psl gdb --batch`：断点命中、回溯包含应用函数 |
| copro | 后端描述里的 `copro_probe`（copro-sim 后端：一条只读的 copro-cli 查询）得到预期输出 |
| 安全 | `psl image flash` 退出码 3，假 fastboot 未被调用 |

每次运行的输出写进 `logs/selftest-*.log`，README 的“验证记录”节摘录结果。

## 8. 真机到来后会变的地方

- 目标：`psl target add dev --host 172.16.42.1`（USB NCM，stageA 的 `psl-usb-gadget`）或 `pico-swan.local`（mDNS）。其余命令不变。
- 密钥：镜像构建时放入；之后做配对服务（参照 steamos-devkit-service：mDNS 广播 + 设备上确认）。
- `psl devkit install` 不带 `--profile emu`：不装 lavapipe、copro-sim；GPU 栈待定（Turnip-KGSL 或 Freedreno）；Monado 走 `device` 源。
- `psl trace` 在原厂 GKI 上可用（有 ftrace）。
- `psl image flash` 等：阶段 0（解锁 + 可靠恢复）确认后才实现；只允许写 init_boot 和 `psl_*` 逻辑分区，先备份，永远不碰 userdata。
- `psl emu` 保留作 CI 和无设备开发。

## 9. 目录与归属

```
devtools/
├── bin/psl                 入口（python3）
├── psl/                    CLI（标准库）：cli、common（docker/ssh/路径）、sdk、emu、target、repo（HTTP 仓库 + 隧道）、
│                           devkit、deploy（deploy/run/logs/gdb/strace/trace）、project（new/build）、image、doctor、copro、selftest
├── sdk/                    packages.txt、packages.lock、in-container/、toolchain/
├── emu/                    Dockerfile（QEMU 镜像）、backends/*.json、in-container/
├── pkgs/                   psl-devkit、psl-emu-guest（原创）
├── templates/              openxr-app、systemd-service（原创）
├── samples/openxr-hello    样例（原创）
├── local/                  **只在本地**：pkgs/{pico-copro,psl-copro-sim,monado-pico}、templates/copro-client、backends 的 copro-sim 部分
├── tests/                  单元测试 + 端到端
├── logs/                   验证日志（保留）
├── out/                    产物（不入库）：repo/、emu/、keys/、build/
└── cache/                  包缓存（不入库）
```

将来并入公开仓库时：除 `local/`、`out/`、`cache/` 外都可以入库（建议放 `tools/devtools/`）。`local/` 等原厂回复后再决定。
