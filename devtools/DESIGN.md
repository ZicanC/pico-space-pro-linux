# PSL 开发工具（devtools）设计

> 范围：给 PICO Space Linux（PSL）这层“Holo Core 式”基础系统写应用、驱动用户态和系统组件的开发者用的工具链。
> **今天没有真机**：所有工具都必须在虚拟机里完整可用；同一套命令将来换成真机目标时不改用法。
> 现状（2026-12-15）：macOS 上默认不用 Docker。设备虚拟机是原生 QEMU（2026-12-12 起，[docs/native-emu.md](docs/native-emu.md)），
> Linux 构建在 Builder VM（[docs/builder-vm.md](docs/builder-vm.md)）；Docker 后端还能选。下文写 Docker、容器的地方多是 Docker 后端的做法。
> 本目录 2026-12-11 起入库（`a8a526a`），`local/` 也在库里；发布政策见 [SECURITY.md](../SECURITY.md)。
> （原文“所有工具都必须在 Docker + QEMU 里完整可用”“本目录只在本地，不提交、不推送、不上传”已过时。）
> 本文描述的是**已经实现**的样子（MVP）；“后续”项单独标出。使用说明和验证记录见 README.md。

## 0. 设计原则

1. **一个前端，多个目标**：所有操作都通过 `psl <子命令>`，操作对象是一个“目标”（target）：现在是模拟器，将来是真机（USB NCM / Wi-Fi 上的 SSH）。部署、运行、日志、调试只依赖“目标能 SSH”，不依赖 QEMU。
2. **包装，不复制**：镜像构建、rootfs、initramfs、测试内核都调用 `work/stageA` 的现有脚本和产物；pico-copro、copro-sim、monado-pico 的源码在构建时从原目录复制，不在这里另存一份。
3. **可复现**：SDK = stageA 的锁定 rootfs（177 个包）+ 同一份锁定同步数据库里解析出来的开发包（`sdk/packages.lock`，带 sha256）。SDK 锁绑定的是 rootfs 的**包集合**，不是 ext4 的字节：包集合不变的 stageA 重建不需要重新锁定或重建 SDK。模拟器不改 stageA 产物：每个实例的 qcow2 写时复制层叠在 stageA ext4 的零拷贝快照（APFS clonefile / Linux reflink）上。
4. **安全**：刷写、解锁、恢复类命令存在但**硬禁用**（没有开关能打开），不调用 fastboot/adb/edl。模拟器只用开源组件（测试内核、PSL initramfs、由测试内核模块生成的“伪 vendor_boot”），不含任何原厂文件。会删除目标上目录的操作（`psl deploy` 整体替换部署目录）有一份统一的路径规则，拒绝家目录、系统目录等。
5. **宿主依赖最少**（现状）：`python3`（≥3.9，只用标准库）、`ssh`，加上 Homebrew 的 `qemu`、`e2fsprogs`、`gnupg`、`zstd`、`lz4`。QEMU 在宿主上原生运行，工具链和 gdb 在 Builder VM 的 SDK 根里。Docker 只在 `PSL_EMU_RUNNER=docker` 或 `PSL_BUILD_BACKEND=docker` 时需要（非 macOS 宿主默认还是 docker）；那时一律用没有凭据助手（credsStore/credHelpers）的 `DOCKER_CONFIG`：已设置的这类配置沿用，否则用 psl 自己生成的只含 `{}` 的配置（不弹 macOS 钥匙串）。（2026-12-11 原文：只要 `python3`、`docker`、`ssh`，QEMU、工具链、gdb 都在容器里。）
6. **逆向产物隔离**：依赖逆向代码的部分全部放在 `local/` 下，只在本地使用：pico-copro、copro-sim、monado-pico 的包，`psl-emu-copro` 元包，copro-sim / vivian-qemu 后端描述（含依赖逆向知识的自测判据），`copro-client` 模板，构建 Monado 驱动的 SDK 测试。其余是原创代码，将来可以进公开仓库；公开部分不含协议标识符，由 `tests/unit/test_audit.py` 检查。`logs/`（运行记录）也只在本地。

## 1. 参照：Valve / Collabora 怎么做 SteamOS（Steam Frame）开发

从 SteamFrameOS 仓库的分析里能看到（只参照做法，没有复制任何文件）：

| SteamOS 的做法 | PSL devtools 对应 |
|---|---|
| 设备侧 `steamos-devkit-service`（Python HTTP 服务，`User=steamos`）+ polkit 助手 `steamos-devkit-mode` + DNS-SD 广播；宿主侧 devkit 客户端配对后用 SSH/rsync 把游戏推到设备 | `psl target` + `psl deploy`/`run`/`logs`/`gdb` 全走 SSH；目前密钥由模拟器启动参数注入（§4.3），真机配对服务（mDNS + 设备上确认）列为后续 |
| 镜像里直接带 `gdb`、`strace`、`perf`、`valgrind`、`renderdoc` | 开发层元包 `psl-devkit`（gdb/gdbserver、strace、OpenXR loader、诊断脚本），用 pacman 装到目标上，不进基础镜像 |
| Steam Runtime / Holo Core 用 Docker 容器做 SDK | `psl sdk`：以锁定 rootfs 为底的 arm64 容器，头文件和库与目标逐包一致 |
| RAUC + `atomic-update-keep.conf` 指定更新时保留的 `/etc` 内容 | 不在 devtools 范围（stageA 的 A6）；devtools 只做 `psl image build/verify/info` 包装 |
| SteamOS 研究 VM：QEMU + qcow2 覆盖层 + 专用 SSH 端口 + 串口/QMP 套接字 | `psl emu`：同样的结构，但内核用 stageA 的“按原厂 GKI 配置”的测试内核、启动链用 PSL initramfs |

## 2. 工具清单（MVP / 后续）

| 命令 | 作用 | 状态 |
|---|---|---|
| `psl doctor [--targets]` | 宿主检查：运行方式（原生 / Docker）、原生 QEMU 与 HVF、Builder VM、python、磁盘余量、ssh、stageA 产物、本地仓库（逐个核对 sha256）、local 包要复制的 WORK 源码、模拟器后端；docker（arm64 能否运行；卡住时报 FAIL 而不是中止）、`DOCKER_CONFIG`、SDK/模拟器镜像只在运行方式或构建后端是 docker 时才检查；否则只报 docker 是否安装，不查守护进程和镜像（见 [docs/native-emu.md](docs/native-emu.md)“依赖检查”）；`--targets` 检查目标能否连上并给出原因 | MVP |
| `psl sdk build [--relock] [--force]` | 构建 SDK 镜像 `psl-sdk:<锁哈希>`（并打 `latest`）；成功后删掉被顶替的 SDK 镜像和没人用的底座 | MVP |
| `psl sdk shell` / `psl sdk run [-w 目录] [-n] [--root] (-c 命令行 \| -- 命令…)` / `psl sdk info [--json]` / `psl sdk clean [--dry-run]` | 在 SDK 里交互/执行（`--` 后是 exec 形式，`-c` 经 `bash -lc`，`-n` 不接 stdin）；查看与锁/配方是否一致；清理旧镜像 | MVP |
| `psl sdk sysroot --out DIR` | 导出 sysroot 给容器外的交叉工具链（clang `--target` + `--sysroot`） | 后续（工具链文件已支持 `PSL_SYSROOT`，容器内的交叉模式已有自测） |
| `psl new <模板> <名字>` | 项目脚手架：`openxr-app`、`systemd-service`；`copro-client`（local） | MVP |
| `psl build [目录] [--release] [--clean]` | 按 `psl.json` 在 SDK 里配置+编译+安装到 `build-psl/install`（成功才替换） | MVP |
| `psl pkg build [--all] [--no-check] [--rebuild] [--allow-older] [目录…]` / `psl pkg list [--json]` / `psl pkg remove <包…>` | SDK 里 `makepkg`，结果进本地 pacman 仓库 `psl-local`；输入没变时跳过；`list` 逐个核对包文件的 sha256；`remove` 从 psl-local 删包（版本历史保留，不卸载目标上的） | MVP |
| `psl emu start/stop/status/console/reset/list` | 虚拟设备：QEMU arm64 + 测试内核 + PSL initramfs + stageA rootfs 快照（qcow2 覆盖层）+ 协处理器后端 | MVP |
| `psl target list [--check]/add/remove/default` | 目标登记（`emu:<名字>` 自动登记；`ssh` 类目标给真机/其它 Linux 机器）。默认目标从不自动换到别的机器：删掉默认目标（`target remove`、`emu reset`）后没有默认目标；`emu start --fresh` 期间默认目标仍指向这个模拟器，重新登记后恢复 | MVP |
| `psl devkit install [--profile emu\|device]` / `psl devkit status` | 在目标上装开发层：`psl-devkit`；模拟器另加当前后端描述里的 `guest_packages`（copro-sim 后端：`psl-emu-guest` + `psl-emu-copro`），并启动后端要求的单元 | MVP |
| `psl pkg install <包…>` | 从“锁定快照 + 本地仓库”给目标装任意包（同一机制） | MVP |
| `psl deploy [目录] [--pkg]` | 把 `build-psl/install` 推到目标的 `deploy_dir`（默认 `~/apps/<名字>`，整体替换）；`--pkg`：打包进 psl-local、目标上安装，有 `service` 时 daemon-reload + enable + restart 并确认在运行 | MVP |
| `psl run [目录] [--timeout 秒] [--env K=V] [-- 参数]` | 部署后在目标上运行（带 OpenXR 环境）；退出码原样返回，被信号杀掉时 128+N；`--timeout` 在目标上执行（SIGTERM，5 秒后 SIGKILL），退出码 124 | MVP |
| `psl shell [-- 命令]` | SSH 到目标 | MVP |
| `psl logs [-u 单元] [--user-unit 单元] [-f] [--kernel] [--serial]` | journal / dmesg / 模拟器串口日志 | MVP |
| `psl gdb [目录] [-b 符号] [--batch] [--sysroot target:]` | 目标上 gdbserver，SDK 容器里 gdb（sysroot = SDK，与目标的 rootfs 一致；只装在目标上的库用 `--sysroot target:`） | MVP |
| `psl strace [目录] [--summary] [-- 参数]` | 目标上 strace 运行并取回输出（每次用新的远端文件，取回后删除） | MVP |
| `psl trace record` | trace-cmd 录制并取回（原厂 GKI 有 ftrace；测试内核没有 tracefs，模拟器里明确报告，退出码 3；目标上没有 trace-cmd 退出码 2；SSH 连不上 255） | 钩子（模拟器内不可用） |
| `psl copro [--allow-write] [--timeout 秒] …` | 目标上的 `copro-cli`；默认只放行只读命令，其它命令在非模拟器目标上要 `--allow-write`；psl 的选项写在 copro-cli 参数后面时报错（退出码 2） | MVP（需要 local 包） |
| `psl image build/verify/info` | 调用 stageA 的 rootfs/initramfs 构建与校验 | MVP |
| `psl repo build/verify/list/sign/key`、`psl image build --from-repo` | 基础层软件包仓库 `psl`（可复现、带签名）和从它构建的系统镜像；设计在 `base/DESIGN.md`，说明和验证记录在 `base/README.md` | 只在容器和 QEMU 里验证 |
| `psl image flash`、`psl device unlock/recovery/backup` | **硬禁用**：打印阶段 0 检查清单后以退出码 3 结束 | 禁用到阶段 0 确认 |
| `psl install` / `psl restore` / `psl simdev …` | 把 PSL 装进 super、还原成原厂状态；模拟设备和假的 fastboot。默认只打印计划，`--execute` 只对模拟设备（`sim:<名字>`）有效；设计在 `provision/DESIGN.md`，说明和验证记录在 `provision/README.md` | 只在模拟设备上验证；真机拒绝（退出码 3），到阶段 0 确认 |
| `psl selftest [--quick] [--keep] [--keep-going] [--only/--skip/--from 步骤]` | 端到端自测，21 步，在自己的模拟器实例 `selftest` 上跑（§7），最后一步 `e2e` 另起一个 `vivian-qemu` 实例 | MVP |
| `psl pair`（mDNS + 设备上确认的配对服务） | 真机配对，参照 steamos-devkit-service | 后续 |
| perf / RenderDoc / Tracy 集成 | 需要 GPU 栈和更重的依赖 | 后续 |

## 3. SDK（`sdk/`）

现状（2026-12-12 起）：默认后端是 Builder VM。SDK 是虚拟机缓存盘上的 SDK 根（`/var/cache/psl/sdk/<id>/root`），和下面的 Docker 镜像包集合相同；
`psl sdk run`、`psl build`、`psl pkg build` 在它上面的一次性 chroot 里跑。做法见 [sdk/README.md](sdk/README.md)“Builder VM 后端”。
下面写的是 Docker 后端（`PSL_BUILD_BACKEND=docker`）。

**底座就是目标 rootfs**：从 stageA 的 `out/rootfs/psl-rootfs-aarch64.ext4` 只读挂载、打 tar 流直接 `docker import`（不落盘），先打临时标签 `psl-sdk-base:<sha12>-unverified`，逐文件核对（tree.list / tree.sha256）通过后才改成 `psl-sdk-base:<rootfs sha256 前 12 位>`；中断或核对失败时临时镜像被删掉。再在容器里用**同一份锁定同步数据库**（`stageA/cache/rootfs-lock-db`）`pacman -S` 开发包，`docker commit` 成 `psl-sdk:<lock 哈希>`（并打 `psl-sdk:latest`）。

- `sdk/packages.txt`：顶层开发包（`base-devel cmake ninja meson git python gdb openxr vulkan-headers vulkan-icd-loader glslang eigen` 等，逐项写理由）。
- `sdk/packages.lock`：`--relock` 时对锁定数据库解析出的闭包（仓库/名字/版本/文件名/sha256）+ 三个数据库的 sha256（必须等于 stageA `packages.lock` 里记录的值）+ 头部 `#rootfs-packages <包集合哈希>`。包集合哈希的规范化：取 `packages.manifest` 的 “名字 版本” 行，按字节序排序、每行以换行结尾，整体 sha256（等于 `grep -v '^#' | awk 'NF{print $1" "$2}' | LC_ALL=C sort | sha256sum`，也等于底座里 `pacman -Q | LC_ALL=C sort | sha256sum`）。只有数据库、包集合或 `packages.txt` 变了才需要 `--relock`；ext4 字节变了而包集合不变不算问题。还要求 rootfs 里每个包的版本等于 stageA `rootfs/packages.lock` 里锁定的版本。
- **底座按包集合复用**：底座镜像带标签 `org.psl.rootfs.packages`（包集合哈希）和 `org.psl.sdk.base.recipe`（导出脚本的哈希），两者都对上就复用。代价：复用的底座可能缺 stageA 后来加的非包文件（例如新的 `/usr/lib/psl` 脚本）；头文件和库与目标一致。要强制重新导出：`docker rmi psl-sdk-base:<sha12> && psl sdk build --force`。
- 构建顺序：先检查输入（数据库、包集合、rootfs 与数据库的一致性）、解析并核对锁、判断“已是最新”，最后才准备底座（只有 `--relock` 需要先有底座）。`psl sdk build` 的 stdout 只有镜像名，pacman 的输出都在 stderr。
- 清理：构建成功后删掉被顶替的 SDK 镜像和没有引用的底座；`psl sdk clean [--dry-run]` 按需做同样的事。只碰带 `org.psl.kind=sdk/sdk-base` 标签的镜像，从不删 `latest` 指向的镜像，Docker 说正在用的跳过。
- 包缓存：`devtools/cache/pkg`（可写）+ `stageA/cache/pkg`（只读复用）；签名由 pacman 用 rootfs 自带的 archlinuxarm-keyring 校验（`SigLevel = Required`）。镜像里的 keyring 不含私钥。
- 限制同 stageA：ALARM 没有快照服务，旧版本包可能从镜像站消失，复现依赖保留缓存。
- 镜像里：构建用户 `psl`（uid 1000，与目标一致；makepkg 不能用 root）、`/opt/psl-sdk/{toolchain.cmake,meson-cross.ini,env.sh,entry.sh}`、`/opt/psl-sdk/manifest.txt`、`/opt/psl-sdk/sdk-info.json`。
- **宿主 uid**：macOS（Docker Desktop）直接以 `psl` 运行。Linux 宿主的 uid 不是 1000（也不是 0）时，容器以 root 启动，`entry.sh` 把 `psl` 的 uid/gid 改成宿主的，再降权运行（`sudo` 照常可用；只改镜像自己文件系统里的属主，挂在 `/home/psl` 下的宿主目录/文件不动，只读挂载也不会让它失败）；`PSL_SDK_FORCE_UID/GID` 可以在任何宿主上测试这条路径。
- 工具链文件：容器内是原生 aarch64（Apple Silicon/arm64 Linux 原生运行；x86_64 宿主由 Docker 的 qemu-user 透明运行）；设置 `PSL_SYSROOT` 时切换为 clang `--target=aarch64-unknown-linux-gnu --sysroot=$PSL_SYSROOT` 的真交叉模式，pkg-config 指向 sysroot（`sdk/tests/cross-test.sh` 在容器里验证 CMake、env.sh、Meson 三条路径）。macOS 上 sysroot 必须放在区分大小写的卷上。
- 容器约定：`--platform linux/arm64`，加入 Docker 网络 `psl-net`（这样容器里的 ssh/gdb 能按名字连到模拟器容器；Docker Desktop 的容器连不到宿主只监听 127.0.0.1 的端口，已实测），`-v 项目:/work`，`MAKEFLAGS=-j6`（`PSL_JOBS` 可改；给共用的 Docker VM 留余量）。
- 测试：`sdk/tests/unit-test.py`（纯函数，挂进 `tests/unit`）、`cross-test.sh`、`api-test.py`、`hygiene-test.py`、`uidmap-test.py`、`base-export-test.py`；构建 Monado 驱动的测试在 `local/sdk-tests/`。

## 4. 虚拟设备（`emu/`，`psl emu`）

### 4.1 组成

```
宿主 127.0.0.1:2242 ──(docker -p)──> 容器 psl-emu-<名字>（镜像 psl-emu-qemu:1，Debian bookworm（按 digest 固定）+ qemu-system-aarch64，TCG，宿主原生平台）
                                     └ QEMU virt, -cpu max,pauth-impdef=on, 4 核, 2 GiB
                                        kernel = 实例目录里的内核快照（来自 stageA/out/test-kernel/Image，6.12.58，配置逐项对齐原厂 GKI）
                                        initrd = 伪 vendor_boot ramdisk（virtio_blk/zram 等开源模块）‖ PSL initramfs（和真机一样直接拼接）
                                        vda    = out/emu/<名字>/root.qcow2 → 只读后备 out/emu/_base/rootfs-<sha16>.ext4
                                                 （stageA ext4 的零拷贝快照，同一个 sha 的实例共用，最后一个用户 reset 时删除）
                                        net    = virtio-net + user 网络，hostfwd 22 → 2242
                                        9p     = 共享目录 out/emu/<名字>/share（标签 pslshare，客体挂在 /mnt/host）
                                        串口   = out/emu/<名字>/serial.log + 套接字（psl emu console）
```

- 启动参数：`console=ttyAMA0 panic=-1 psl.root=label:pslroot` + systemd 凭据（§4.3）。不改 stageA 的任何文件。
- **stageA 重建时**：内核和 initramfs 每次 start 都现算 sha256；和实例记录的不同就拒绝（`--allow-boot-update` 才换，并保留覆盖层），和 SHA256SUMS 不一致则当作“stageA 正在重建”拒绝。rootfs 钉在实例自己的快照上：stageA 怎么重建都不影响已有或运行中的实例（start/status 只提示；stageA 正在重建、SHA256SUMS 暂时为空时也照常启动），`psl emu reset` 或 `start --fresh` 才换到新的 rootfs。文件系统不支持克隆时退回直接用 stageA 的 ext4（不整份复制 4 GiB），这时 rootfs 一变就拒绝、要求 reset。旧版 psl 建的实例（emu.json 版本 1）要 reset 后重建。
- 并发：每个实例一把 flock（`out/emu/_lock/<名字>.lock`），共享快照和缓存另一把；`PSL_EMU_LOCK_TIMEOUT` 设等待秒数。
- 停机：先 SSH `systemctl poweroff`（QEMU 带 `-no-reboot`，客体关机即退出），超时再 `docker stop`。
- 性能：Docker 后端里没有 KVM，只能 TCG（开机到 SSH 约 20–80 秒，看负载）。2026-12-12 起 macOS 默认用宿主上的原生 QEMU + HVF（开机到 SSH 约 7–10 秒）；上面的图是 Docker 后端的，原生方式的参数、套接字和停机见 [docs/native-emu.md](docs/native-emu.md)。（原文“宿主装了带 HVF 的 qemu 时可以直接在宿主跑（后续；本机没有宿主 qemu，未验证）”已过时。）

### 4.2 协处理器后端（可插拔）

后端是一个 JSON 描述文件，Python 代码不需要改。先找 `local/emu/backends/`（依赖逆向知识的后端，只在本地），再找 `emu/backends/`（公开）。默认后端：有 `copro-sim` 描述时用它，否则用 `none`。字段说明见 `emu/backends/README.md`。

| 后端 | 位置 | 内容 | Monado 数据源 |
|---|---|---|---|
| `none` | 公开 | 没有协处理器，也没有 XR 运行时（锁定快照里没有公开的 Monado 包）；只装 `psl-emu-guest` | — |
| `copro-sim`（默认） | local | 客体里跑用户态模拟器 copro-sim（`psl-copro-sim.service`），客户端经 LD_PRELOAD 垫片把对协处理器设备节点的访问转给它 | `sim` |
| `vivian-qemu`（Stage B 的设备模型，已接入） | local | QEMU 里的 Vivian PCIe 设备模型 + 客体内核驱动（`psl-emu-vivian`），出现真正的协处理器设备节点；`vivian-qemu-frames*` 是 displaytest 用的变体 | `device`（与真机相同，不用垫片） |

描述文件字段：`qemu_image`（换成带设备模型的 QEMU 镜像）、`qemu_binary`、`qemu_args`、`kernel`/`kernel_modules`/`initrd_extra`/`cmdline_extra`（换内核或追加 ramdisk、参数）、`guest_packages`（`psl devkit install --profile emu` 时追加安装）、`guest_units` / `guest_user_units`（装完后要运行的系统单元 / `psl` 用户单元，也是 `psl devkit status` 和自测的判据）、`selftest`（后端特有的自测判据：OpenXR 系统名、STAGE 空间里的平均高度范围、要在日志里找到的行、一条只读的协处理器探测）、`monado_env`（说明用）。`local/` 下的描述强制 `local_only`，公开目录里不许出现 `local_only` 或本地包。stageb 的会话只要提供一个这样的 JSON 和对应产物即可接入。

### 4.3 不改镜像的客体配置：systemd 凭据

systemd 支持在内核命令行上传凭据：`systemd.set_credential_binary=<名字>:<base64>`。`tmpfiles.extra` 凭据被 `systemd-tmpfiles-setup.service` 当成额外的 tmpfiles.d 配置执行，用来写：

- `/etc/psl/emu/keys/psl`：devtools 生成的开发公钥（`out/keys/psl_ed25519.pub`），加上 sshd drop-in `/etc/ssh/sshd_config.d/05-psl-emu.conf`（sshd 用第一个 `AuthorizedKeysFile`，所以这里把镜像原有的路径也列上）。镜像自己的 `/etc/ssh/authorized_keys.d/psl`（stageA 的 `authorized_keys.local`）不动；
- `/etc/psl/emulator`：标记文件（写入后端名），客体里的工具和包的安装脚本据此知道自己在模拟器里。

另外几条只在模拟器里需要的调整也走凭据：`psl-zram.service` 失败后自动重试的 drop-in、屏蔽 `psl-remoteproc`（模拟器里没有远程处理器），以及只对没有自带 `serial-getty@` 覆盖的旧镜像才加的串口 getty 补丁。公钥出现在 `/proc/cmdline` 里没有问题；真机上公钥由镜像构建（stageA 的 `authorized_keys.local`）或后续的配对服务提供。

### 4.4 给目标装软件：锁定快照 + 本地仓库，经 SSH 反向隧道

目标上的 pacman 不直接上网（镜像站只有最新版本，混装会“部分升级”）。`psl devkit install` / `psl pkg install`：

1. 宿主起一个只读 HTTP 服务（Python 标准库），提供 `core/extra/alarm` = **与 rootfs 相同的锁定数据库** + 包缓存里的文件（缺的文件按锁定版本从镜像站补下载进缓存），以及 `psl-local` = 本地构建的包；
2. `ssh -R 127.0.0.1:<口>:127.0.0.1:<宿主口> 目标 sudo pacman --config /tmp/psl-pacman.conf -Sy --needed …`；
3. 官方包的签名照常校验（`SigLevel = Required`）：pacman 会另外请求 `<包>.sig`，缓存里没有时（干净检出、刚补下载的包）包服务用锁定数据库里该包的 `%PGPSIG%` 写出这个文件——不用联网，内容和镜像站上的 `.sig` 逐字节相同，由目标上的 keyring 校验；`psl-local` 未签名（`SigLevel = Optional TrustAll`，只在这份临时配置里），签名列为后续；
4. 装完删掉这次下载进目标 `/var/cache/pacman/pkg` 的包文件并 `fstrim /`（模拟器的 qcow2 不因此膨胀）。

`psl-emu-*` 包只能装进模拟器目标；`psl-local` 里缺少本地配方的包时提示先 `psl pkg build --all`（`psl devkit install`、`psl pkg install`、`psl deploy` 的 `target_deps` 和 `psl deploy --pkg` 都走这同一道检查）。模拟器和真机用的是完全相同的路径。

## 5. 目标上的包（PKGBUILD，用 `psl pkg build` 构建）

| 包 | 内容 | 类别 |
|---|---|---|
| `psl-devkit` | 元包：gdb（gdbserver）、strace、openxr（loader）、vulkan-icd-loader；`psl-app-run`（带 OpenXR 环境运行应用）、`psl-devkit-info` | 原创 |
| `psl-emu-guest` | 模拟器通用部分：依赖 vulkan-swrast（Mesa lavapipe，Monado 的 null 合成器需要 Vulkan）、`/mnt/host` 9p 挂载单元、`psl` 用户 linger、按 `/etc/psl/emulator` 的后端名选择 Monado 环境文件（`/usr/lib/psl-emu-guest/monado-env/<后端>.env`，由提供后端的包安装；开机由 `psl-emu-env.service`、装包时由 pacman 钩子选择）。不依赖任何 local 包；安装脚本的副作用（启用单元、linger）只在模拟器里做，并记录下来，卸载时撤销 | 原创 |
| `pico-copro` | `libpicocopro`（静态+动态）、头文件、`copro-cli` | local |
| `psl-copro-sim` | copro-sim（带位姿生成器的版本，来自 monado-pico/sim）+ LD_PRELOAD 垫片 + `psl-copro-sim.service` + `psl-copro-env` 包装 | local |
| `monado-pico` | Monado v25.1.0 + `pico_swan` 驱动（monado-pico 的工作树），`monado.socket` / `monado.service` 用户单元，激活运行时 JSON | local |
| `psl-emu-copro` | copro-sim 后端的元包：依赖 `psl-emu-guest`、`psl-copro-sim`、`monado-pico`、`pico-copro`；带各后端的 Monado 环境文件（都含 `XRT_NO_STDIN=1`）、`psl-copro-sim.service` 的 drop-in；安装脚本只在模拟器里启用 copro-sim 和（全局）`monado.socket` | local |

Monado 运行方式：`psl` 用户 linger + 用户单元 `monado.socket`（套接字激活 `monado.service`，null 合成器，`XRT_COMPOSITOR_NULL=1`）；模拟器里环境文件加上 `LD_PRELOAD=垫片`、`PICO_SWAN_SOURCE=sim`；真机上没有这些，走 `device` 源。

`psl pkg build` 的版本语义：每个包记录“输入哈希”（配方目录、复制进来的源码、SDK 的 `manifest.txt` 和 `makepkg.conf`、依赖的本地包版本），记在 `out/repo/psl-local.inputs.json`。输入没变：跳过（`--rebuild` 强制重新构建并跑 `check()`，但保留登记的包；登记的包是 `--no-check` 构建的时会自动补跑一次 `check()`）。输入变了而版本没涨：`pkgrel` 自动加 1。静态 `pkgver` 降低 = 回退，要 `--allow-older`，并且自动避开发布过的版本号（同名同版本、内容不同的包文件会让装过它的目标永远看不到变化）。版本历史（`max_version`、`published`）在发布时连同被顶替的那个版本一起记下，状态文件丢了或是旧格式也不会重复使用版本号。repo-add 拒绝也算失败。`psl pkg remove <包…>` 在一次性容器里 repo-remove 并删掉包文件，版本历史保留（重新构建同名包时 pkgrel 继续往上加）；它和 `pkg build` 用同一把 psl-local 锁，被 Ctrl-C 打断留下的 repo-add 锁文件会自动清掉。构建在一次性 SDK 容器里进行，结果先写容器内的目录，发布时原子地复制进 `psl-local`；只读挂载缓存，WORK 只挂 local 配方需要的 `pico-copro`、`monado-pico`；Ctrl-C 时 `docker kill` 构建容器。默认后端是 Builder VM：构建在 SDK 根上的一次性 chroot 里进行（`psl builder sdk-run`），宿主这边被打断时虚拟机里的这次运行也一起停掉（2026-12-14 起）；`PSL_BUILD_BACKEND=docker` 才是上面说的一次性容器和 `docker kill`。

**基础层仓库 `psl`（`base/`）。** 上面说的是开发仓库 `psl-local`。另有一个可复现、带签名的基础层仓库 `psl`
（`psl repo build/verify/list/sign/key`，`psl/baserepo.py`）：stageA 的 overlay、initramfs、自编内核和上表的包按
`base/versions.lock` 在一次性 SDK 容器里构建，同样的输入得到逐字节相同的包和数据库；`psl image build --from-repo`
（`base/image/`）从它加锁定的 ALARM 快照装出系统镜像。它不替换 `psl-local`。设计（包清单、输入哈希和锁、数据库格式、
签名、镜像构建、selftest 的 `repo` 步骤）在 `base/DESIGN.md`，说明和验证记录在 `base/README.md`。

## 6. 项目模板与样例

`psl.json`（项目清单，JSON 便于 Python 3.9 标准库解析）：

```json
{ "name": "openxr-hello", "build": "cmake", "run": "bin/openxr-hello", "sdk_deps": [], "target_deps": ["psl-devkit"] }
```

- `templates/openxr-app`：C11 + CMake；headless OpenXR（`XR_MND_headless`）应用：建实例/会话、跑帧循环、`xrLocateSpace(VIEW, LOCAL 或 STAGE)` 打印位姿，可选“检查模式”对位姿做断言（自测用）。stdout 约定：`RUNTIME …`、`SYSTEM … name=…`、每帧 `POSE frame=… t=… flags=0x… pos=x,y,z quat=x,y,z,w`、最后 `CHECK PASS frames=… tracked=… moved=… m`。Monado 的 LOCAL 空间以开机时的头部位置为原点（平均高度约 0），所以自测用 `--space stage`（约 1.6 m）。gdb 的断点目标是 `locate_and_print()`（`noinline`，由 `run_frame_loop()` 调用）。
- `templates/systemd-service`：小守护进程 + 单元文件 + PKGBUILD，演示打包部署：`psl deploy --pkg` = `psl pkg build` → psl-local → 目标上安装 → `systemctl daemon-reload`、`enable`、`restart`，约 2 秒后要求单元 active 且没有自动重启过（oneshot 单元以 Result=success 为准）；不满足时打印 `systemctl status` 和最近 20 行日志并以非零退出码结束。
- `local/templates/copro-client`：用 pico-copro 启动头部追踪、读位姿的最小客户端（依赖逆向代码，local）。
- `samples/openxr-hello`：由 `openxr-app` 模板生成的样例，端到端测试用它。
- `psl build`：先装到 `build-psl/install.new`，成功且 `run` 是普通文件后才替换 `build-psl/install`；失败时保留上一次的安装和 `last-build.json`。stdout 只有安装目录。
- `deploy_dir` 规则（`project.check_deploy_dir`，`psl deploy` 也用同一份）：只接受 `~/<相对路径>` 或至少两段的绝对路径；拒绝 `.`/`..` 段、控制字符、`~` 本身、`/`、家目录本身、`~/apps` 这类所有应用的父目录、家目录下不到三层的点目录、`/usr` `/etc` `/var` `/root` `/boot` 等系统目录下的任何位置、`/mnt/<x>` 这类挂载点。目标端还有一道 shell 检查（不许是空、`/` 或 `$HOME`）。
- `psl run`：远端命令不用 `exec` 启动应用，最后 `exit $?`，所以应用被信号杀掉时退出码是 128+N（不会和 SSH 失败的 255 混淆）；`--timeout N` 在目标上用 coreutils `timeout --foreground -k 5 N` 执行（到时 SIGTERM，5 秒后 SIGKILL，退出码 124），本地另有一个 N+15 秒的兜底，并在需要时恢复终端。`--env` 的变量名按 `psl.json` 的规则检查。

## 7. 验证（`psl selftest`）

每一步都调用真实的 `bin/psl …` 子进程，stdout 和 stderr 分开记录、分开判定。自测用自己的模拟器实例 `selftest`（SSH 端口 2252，目标 `emu:selftest`，每个子进程都带 `PSL_TARGET=emu:selftest`），不碰用户的 `emu:default`；结束时（某一步失败、没有 `--keep-going` 时也一样）停掉并删除这个实例，`--keep` 才保留。与后端有关的判据来自当前模拟器后端描述的 `selftest` 字段，公开代码里没有协议细节；没有这些判据的后端（`none`，例如没有 `local/` 的公开检出）把相关步骤记为 SKIP。

| 步骤 | 判据 |
|---|---|
| unit | `python3 -m unittest discover -s tests/unit` 全部通过（含 SDK 的纯函数测试、公开/本地分界审计） |
| doctor | 没有 FAIL |
| sdk | `psl sdk build` 成功且 stdout 恰好一行 `psl-sdk:<12 位十六进制>`，`psl sdk info` 退出码 0（与锁、配方一致），SDK 里 `cc` 编出的是 ELF64 AArch64 |
| cross | `sdk/tests/cross-test.sh`：clang `--target` + 最小 sysroot，CMake / env.sh / Meson 三条路径都只用 sysroot 里的头文件和库，产物是 AArch64 且能运行 |
| pkgs | 这份检出里有配方的标准包（有 `local/` 时 6 个，否则 `psl-devkit`、`psl-emu-guest`）都在 `psl-local` 里，`psl pkg list` 退出码 0（每个包文件的 sha256 与数据库一致） |
| repo | 基础层仓库（`base/DESIGN.md` §7）。每次都跑：`tests/unit/test_base_manifest.py`（overlay 文件的分配、`psl-base` 的依赖 = `packages.txt`）；`psl repo verify --strict` 退出码 0（不一致时先按锁 `psl repo build` 一次，输入漂移就是失败；包在而输入不在、没法核对的包写进结果）；一次性 SDK 容器里 pacman 按引擎生成的数据库 `-Sy`、`-Sl`、`-Si`、`-Fl`，包数和版本与锁相同；在仓库的副本上用临时密钥 `key init` → `sign` → `verify --sigs`，改 `.sig` 的一个字节后验签必须失败；仓库签过名时再对真正的仓库 `verify --sigs`。不带 `--quick` 时另外 `psl repo verify --rebuild` 重建两个纯脚本包和一个编译的小包（逐字节相同）。没有 `base/repo.conf` 时 SKIP |
| build | `psl new openxr-app` 生成的新项目和 `samples/openxr-hello` 都能 `psl build`；两次的 stdout 都恰好是安装目录这一行 |
| emu | `psl emu start --fresh --name selftest --ssh-port 2252` 后 SSH 可用，`/etc/psl/emulator` 与这个实例的后端一致，`systemctl is-system-running --wait` 为 running/degraded，且没有失败的 `psl-*` 单元 |
| devkit | `psl devkit install` 成功（后端要求的单元缺失或没起来时它本身就会失败）；`psl devkit status` 里后端的 `guest_units`、`guest_user_units` 都是 active |
| run | `psl run samples/openxr-hello -- --frames 150 --check --space stage`：退出码 0、有 CHECK PASS、≥100 帧位姿、时间戳严格递增、≥80% VALID+TRACKED、移动 > 1 cm；系统名和平均高度符合后端判据 |
| logs | `psl logs` 能读 journal；后端判据里的单元日志含指定的行（copro-sim 后端：Monado 选中 `pico_swan` 驱动、copro-sim 开始追踪）；`--serial` 能读串口日志 |
| gdb | `psl gdb --batch -b locate_and_print`：断点命中，回溯的 `#1` 是 `run_frame_loop`（release 构建里内联进 `main`） |
| copro | 后端判据里的 `copro_probe`（一条只读的 copro-cli 查询）得到预期输出 |
| strace | `psl strace --summary` 取回 `strace -c` 统计 |
| service | `psl new systemd-service psl-selftest-svc` → `psl deploy --pkg`：单元 active，记下 MainPID；再 `psl deploy --pkg` 一次：MainPID 变了（确实重启了）。最后（失败时也一样）在目标上停用并卸载这个包，宿主上 `psl pkg remove` 把它从 psl-local 删掉。没有 `templates/systemd-service` 时 SKIP |
| trace | 只接受两种结果：退出码 3 且输出明确说内核没有 ftrace/tracefs（测试内核就是这样），或退出码 0 且真的取回了录制文件；2（没有 trace-cmd）和 255（SSH 失败）都是 FAIL |
| safety | `psl image flash`、`psl device unlock/recovery` 退出码 3（硬禁用，不启动子进程） |
| provision | 小号模拟设备（`psl simdev create --small`，临时目录，测试镜像；不用 docker、QEMU、stageA 产物，公开检出也能跑）：`psl install` 演练后设备摘要不变、没有写命令；注入“第 6 条写命令失败”后 `psl install --execute` 退出码 1 且摘要 = 安装前、启动判定 android；正常 `--execute` 后启动判定 psl；`psl restore --execute` 不带 `--yes-delete-psl-data` 退出码 1 且不改设备，带上后摘要 = 安装前、启动判定 android。完整的验证（交叉验证、QEMU 启动）是 `provision/tests/run-all.sh` |
| image | `psl image info` + `psl image verify`（rootfs ext4/erofs、initramfs、内核的 sha256 与记录一致） |
| stop | `psl emu stop --name selftest` + `psl emu reset --name selftest --force`（不留下约 0.7 GiB 的覆盖层） |
| e2e | 另起一个实例，后端 `vivian-qemu`（缺后端或它的前提时 SKIP 并写明缺什么）：启动 → 协处理器驱动加载、`copro-cli` 经驱动问到设备模型 → 图形会话就绪 → OpenXR 样例位姿检查（系统名、STAGE 平均高度）→ 测试画面客户端提交固定色块 → `psl emu screenshot` → 3552×3840 截图两个视口、八个象限的颜色逐一核对（`psl/ppmcheck.py`）。检查点 `boot`、`copro`、`session`、`pose`、`ap-scanout`、`client`（§7.1） |

每次运行的输出写进 `logs/selftest-*.log`（本地，不入库；家目录写成 `~`），README 的“验证记录”节摘录结果。

### 7.1 证据记录（`psl evidence`）

日志是给人翻的流水。显示验证计划（`stages/stageB/docs/display-plan.md` 的“如何判断完成”）还要求每次运行留下能比对的结构化结果，所以 `psl selftest` 和 `psl displaytest` 每次运行都写一条 `out/evidence/<run_id>/record.json`（本地，不入库；格式的完整说明在 `psl/evidence.py` 开头）：

| 字段 | 内容 |
|---|---|
| `versions` | 内核（版本、变体、Image 的 sha256）、模型（QEMU 镜像及其镜像号、设备参数）、驱动（提交、模块树摘要）、镜像（rootfs、initramfs、SDK）、开发工具（版本、源码提交）、客体里装的包。取不到的写 `null`，不编 |
| `inputs` | 输入摘要：stageA 的包清单和锁、基础层仓库的锁、测试画面客户端的包（sha256），测试画面的描述 |
| `mode` | 后端、链路（bypass / dpu）、尺寸、标称刷新率、上屏方式（窗口 / 租约）、从哪里取的帧 |
| `stages[]` | 链路上按数据流向排的检查点，每个有预期、实际、状态和所属的段 |
| `failed_stage` / `failed_segment` | 第一个失败的检查点，以及它落在哪一段 |
| `steps[]`、`skipped[]`、`repro[]`、`log` | 各步骤的结果、没有执行的项目及原因、复现命令、日志 |
| `conclusion` | 这次通过能得出什么结论：合成测试 / 独立原厂样本对照 / 真机（计划里那张表），以及依赖的假设 |

状态有五种，不许混：`PASS`、`FAIL`、`SKIP`（缺本地依赖，或者这次运行不负责这一段，没有执行）、`PENDING`（待接入：判据写好了，它要的接口还不存在）、`NOT_RUN`（前面失败了，没走到）。后三种都不算通过：`result` 只由真正执行了的项目决定，有跳过或待接入时 `complete` 是 `false`，`psl evidence check --complete` 的退出码是 4。

段回答“坏在哪里”：`platform`（虚拟设备本身）、`transport`（通信：AP 内核驱动 ↔ 设备模型）、`compositor`（合成器：应用 → Monado → 合成器 → AP 侧扫描输出）、`image`（图像处理：模型收到帧以后的解释和左右眼输出）。自测的 e2e 步骤走过六个检查点（`boot`、`copro`、`session`、`pose`、`ap-scanout`、`client`），失败时记录里写明停在哪一个；模型一侧的九个检查点在自测的记录里一律是 `SKIP`（归 `psl displaytest`，§7.2）——自测只看 AP 侧的扫描输出，记录里要看得出这一点。`psl displaytest` 的记录另有一节 `display`：各用例的第一处失败、里程碑帧、两种分眼假设的结果、与原厂的差异。DPU 链路模式下这一节里多一个 `dfs`（§7.3）。`psl evidence show` 把各用例预期和实际的第一处失败、`dfs` 的内容（172 个值、分区、各类区域的误差和上限、各层的证据分量、M2 验收项的对应）和与原厂的差异都打印出来。

`psl evidence list` 每条一行，`psl evidence show [run_id]` 打印报告，`psl evidence check` 给脚本用。

### 7.2 显示链路用例（`psl displaytest`）

e2e 步骤把模型从显示链路上断开也照样通过。`psl displaytest` 补的是这一块：一次采集（AP 提交的帧、模型取帧点收到的帧、左右眼输出、RPC 序列）经 `judge()` 判成九个检查点，其中四个用例是注入故障后**必须失败**的反向用例：

| 用例 | 注入的故障 | 必须在哪里失败 | 段 |
|---|---|---|---|
| `chain` | 无 | 不许失败 | — |
| `model-disconnected` | 旁路模型：另起一次不接取帧点的后端 | `model-frames`（而 `ap-frames`、`rpc-display-on` 照样通过） | 通信 |
| `stale-replay` | 面板重放旧帧（模型的 hook） | `panel-fresh` | 图像处理 |
| `frame-dropped` | 面板丢一帧（模型的 hook） | `panel-continuity` | 图像处理 |
| `eyes-swapped` | 左右面板的内容对调（模型的 hook） | `panel-left` | 图像处理 |

检查点按数据流向：`ap-frames`（合成器）→ `rpc-display-on`、`model-frames`、`model-continuity`（通信）→ `panel-left`、`panel-right`、`panel-fresh`、`panel-continuity`、`panel-pairing`（图像处理）。反向用例只有在“第一处失败正好是预期的检查点”时才算通过；故障没被检出，或者坏在别处，都是失败。没有帧可比的检查点也判失败，不会因为集合是空的而通过。采集本身没做成（虚拟设备没起来、等不到帧）是 `FAIL`，缺本地依赖是 `SKIP`，都不是通过。

**三路独立的观测**（`psl/displaylive.py`）：

- AP 侧：宿主对虚拟显卡的扫描输出截屏（QEMU `screendump`），帧号由 `psl/framemark.py` 从截屏的像素里读。运行时日志里的帧号只作辅助（`aux_seq`）：与像素不一致算失败，截屏没拍到的帧记成“像素里没有读到帧号”，不拿日志顶替。
- 模型侧：设备模型的证据表（`frames.csv`）和落盘的输入帧、左右眼输出（`stages/stageB/docs/b11-frame-interface.md`、`b13-eye-backend.md`）。帧号、眼别、摘要都不取表里的列，由 `psl/framemark.py` 从落盘图重新算一遍，再与表里的值对照（`reported_seq`、`reported_digest`）。同一个帧号的 AP 截屏和模型输入帧摘要要相等；眼输出要逐字节等于输入帧里分眼假设指定的区域（顶部 16 行是模型自己写的标记，不比）。
- RPC：模型 transcript 里显示状态服务的行；先后次序用 transcript 的行号（开屏请求要早于模型收到的第一帧）。

`psl/framemark.py` 是照接口文档的文字独立写的解码（帧号标记带、眼标记图案），不引用合成器、测试画面客户端或模型的代码：三方读出同一个值，才说明接口文档被读对了。眼别看的是**画面内容**（测试画面的眼标记图案：底色、眼编号方块、不对称的四角标记），不是模型写在面板标记带里的自述，所以眼序对调、镜像都看得出来。

**一次启动里的几段。** 软件渲染下合成器约 8 秒出一帧，每段连续 8 个帧号。主会话一次启动顺序跑 `chain`、三个面板故障各一段，最后把模型的分眼方式换成“两眼同图”再采一段；`model-disconnected` 另起一次（取帧点是设备属性，运行时摘不掉）。落盘图一帧 40 MB，判完就删；每段留一帧的 gzip 副本。

**GPU 路线**（`--gpu venus`，M5.10）：后端换成同名的 `-venus` 后端，客体里核对运行时和客户端实际用的是 Venus 设备。GPU 速度下宿主截屏跟不上每一帧，所以现场采集按模型帧号定段，故障由模型在指定帧上施加；AP 侧只抽样判。默认路径（`--gpu none`）的判据不变。做法和结果见 [gpu-venus.md](../docs/simulator/gpu-venus.md) 8.5a–8.5c。

**第一个里程碑**（计划）：一次启动里得到同一帧的 AP 输入、左眼输出、右眼输出和 RPC 序列。证据记录的 `display.milestone` 记这一帧的帧号、四幅图的摘要和留下的文件、AP 截屏与模型输入帧是否逐字节相同、RPC 序列。

**分眼方式是假设。** 模型能按“左右各半”（`lr`）或“两眼同图”（`same`）出两块面板，哪种符合真机现在没有证据。正向用例和反向用例按 `lr` 判；`display.hypotheses` 里两种假设各有一条：这个假设下每块面板的内容和区域、留下的两眼输出、链路是否自洽，结论一栏固定写“不作结论”。`same` 下两块面板内容相同，眼序对调本来就检不出来——这是这个假设自身的性质。

**与原厂的差异**每条记录都带着（`display.differences_from_vendor`）：帧号和眼别是测试标记；没有 DSC、DSI 时序、DFS 重排；显示状态服务的布局和返回码是脚手架自己定的；开屏请求由测试程序直接发；标称 72 Hz 只是模式里的数，不验证时序。结论等级固定是“合成测试”。

**上屏方式。** `--path window`（默认，后端 `vivian-qemu-frames`）：运行时在合成器里开全屏窗口。`--path lease`（后端 `vivian-qemu-frames-lease`）：换 `emu-hmd` 内核变体、头显连接器标成 non-desktop，运行时经 DRM 租约直出；客体包里的模块树是 `emu` 变体的，测试时把 `emu-hmd` 的模块树经共享目录送进客体。

后端描述文件里 `selftest.frames` 的字段（都在 `local/emu/backends/`，因为设备属性、hook 的字样和 transcript 的正则是协议知识）：

| 字段 | 含义 |
|---|---|
| `path`、`link`、`size`、`eye_size`、`refresh_hz_nominal` | 上屏方式、链路模式、链路帧尺寸、一只眼的图像尺寸、标称刷新率 |
| `mark` | 标记带的 `cell` 和 `origin`（合成器、模型、这里三处要一致） |
| `qmp_socket`、`model_path`、`hooks` | 给模型发 hook 的 QMP 套接字、设备的 QOM 路径、各个动作对应的 hook 字样 |
| `frame_dir`、`transcript` | 模型的落盘目录和 transcript（相对实例目录） |
| `tap` | `false` = 这个后端不接取帧点（`model-disconnected` 用）；`notap_backend` 指向它 |
| `client`、`test_package` | 测试画面客户端的命令和提供它的包 |
| `runtime_package_glob`、`runtime_unit`、`runtime_env` | 带标记带补丁的运行时包、它的用户单元、测试时用 drop-in 加的环境变量 |
| `runtime_mark_on_regex`、`runtime_mark_regex` | 运行时日志里标记带的行（辅助帧号） |
| `display_tool`、`display_on` | 发开屏请求的程序（阶段 B 构建，测试时拷进客体）和参数 |
| `rpc_events`、`frame_in_regex`、`transcript_keep_regex` | transcript 里 RPC 事件、输入帧、要留存的行的正则 |
| `guest_modules` | 内核变体与客体包里的模块树不配套时，测试时送进客体的模块树 |

现场用例不进 `psl selftest` 的 21 步（那 21 步的判据不变）；自测的证据记录里模型一侧的九个检查点记成 `SKIP`，注明归 `psl displaytest`。离线回放 `psl displaytest --case <用例> --replay capture.json` 对一份保存下来的采集结果做同样的判定（每次现场运行的 capture 都存在证据目录里；`--sample [故障]` 打印一份合成的）。

### 7.3 DPU 链路模式（`psl displaytest --link dpu`，DFS 实验格式）

里程碑 M2 的验收（`ROADMAP.md`）：Monado 输出 4160×2176 链路帧，独立解码器重建每眼 3552×3840 图像；两条上屏路径均按区域检查误差并检出错误元数据。`--link dpu` 是独立的命令：不带它时用例、检查点、判据和 §7.2 完全一样（bypass 的 5 个用例、9 个检查点），它也不进 `psl selftest` 的 21 步。

格式一律称**实验格式**，结论等级固定是“合成测试”：编码器（合成器，`compositor/docs/07-dfs-encode.md`）只照 AP 侧一份格式记录写，解码器（Stage B 的模型和宿主侧参考解码器，`stages/stageB/docs/b16-dfs-decoder.md`）只照 Vivian 侧一份写，两份记录都是静态分析得来的，没有原厂帧或真机验证。不写“原厂兼容”。

**各层的证据分量**（`stages/stageB/docs/b15-comparison.md`“对 B16 和 B17 的影响”），记录里分开写（`display.dfs.layers`）：

| 层 | 是否独立验证 | 说明 |
|---|---|---|
| 载体层：像素 → 172 个 u16 | **否，同源** | 只有 AP 侧一份记录，编码器、模型、参考解码器、开发工具都照它实现。对上只说明几方都把同一份材料实现对了 |
| 结构层：172 个值 → 字段、首尾标记、CRC | 是 | 编码器照 AP 侧，解码器照 Vivian 侧。检查点 `dfs-meta` |
| 展开层：分区几何，每眼 2080×2176 → 3552×3840 | 是 | 编码器的分区照 AP 侧，解码器的展开照 Vivian 侧；面板输出再对一张不经过两者的参考图。检查点 `error-*` |
| 取样和滤波 | **否** | 两侧都没有原厂依据：编码器的盒式预滤波、解码器的最近邻是各自定的实验规则。误差在上限内只说明两个自定规则配得上 |

**用例**（8 个，`psl displaytest --link dpu --list`）：

| 用例 | 注入的故障 | 必须在哪里失败 |
|---|---|---|
| `chain` | 无 | 不许失败（13 个检查点） |
| `stale-replay` | 错帧号：面板重放旧帧（模型眼后端的 hook） | `panel-fresh` |
| `eyes-swapped` | 错眼：左右面板的内容对调（模型眼后端的 hook） | `panel-left` |
| `meta-bad-crc` | 损坏的元数据：CRC 字段翻一位 | `dfs-meta` |
| `meta-no-end-mark` | 损坏的元数据：尾标记清零（CRC 不覆盖它，照样对） | `dfs-meta` |
| `meta-bounds` | 损坏的元数据：x 方向链路边界两项对调后重算 CRC（CRC 对，边界不单调） | `dfs-meta` |
| `meta-last-size` | 损坏的元数据：x 方向面板边界末项减 32 后重算 CRC（CRC 对，末项不等于尺寸） | `dfs-meta` |
| `zones-wrong` | 错分区：x 方向分区整体左移 32 个链路像素后重算 CRC（元数据完全有效，但与画面的排布不符） | `error-centre` |

结构里没有帧号、时间和眼别，所以“错帧号”“错眼”不是改元数据能造出来的，它们靠帧号标记带和画面内容检出（与 bypass 相同的两个检查点）。超出 16 位的值在 u16 载体里放不下、也就检不出（`b16-dfs-decoder.md` §4 的 `oob_wide_value`），**不拿它做反向用例**。损坏的元数据和错分区从**模型输入处**注入：AP 侧发不出损坏的元数据，所以拿正向用例留下的一帧输入、把两只眼的元数据换掉（`psl/dfs.py mutate_meta`）、帧号标记带重画成 900000 起的号，经模型的 hook `frame replay <文件>` 交给模型。这几帧不经过合成器、虚拟显卡和上屏路径（证据表里 `source=replay`，判定时不拿它们和 AP 提交的帧对）。给模型发 hook 时等的是回复，不是固定的时间（`qmp_exchange`，最多 120 秒）：hook 在模型里同步执行，注入一帧要读图、展开两只眼、落盘，机器忙时一条要好几秒，原来固定等半秒的做法在高负载下丢过回复，把一帧已经交给模型的注入记成了“没做成”。

**分区不居中的变体**（`--gaze GX,GY`，可选）：默认的注视点是 (0, 0)，这时编码器算出的分区正好等于模型的开机预设，单看面板的像素分不出模型用的是帧内元数据还是预设（这一点由 `dfs-meta` 里模型自己记的 `zones=frame` 和 `zones-wrong` 用例覆盖，记录里有一项 `zones_equal_boot_preset` 把它写明）。`--gaze` 经运行时的环境变量 `PICO_SWAN_DFS_GAZE` 给编码器一个固定的注视点，分区变得不对称、和预设不同，其余完全一样；只跑 `chain`、`stale-replay`、`eyes-swapped`（注入用例的几种改法是照居中的分区写的）。它是补充，不是 M2 验收的一部分。

**检查点**在 bypass 的 9 个之外多 4 个：`model-continuity` 之后是 `dfs-meta`（通信段），最后是 `error-centre`、`error-boundary`、`error-periphery`（图像处理段）。

- `dfs-meta`：模型收到的每一帧、两只眼，元数据由开发工具从模型落盘的输入帧像素里独立解出（`psl/dfs.py`：`decode_carrier` + `check_meta`），逐项检查元素个数、首尾标记、CRC、`fs_mode`、边界单调、末项等于尺寸、缩放比范围、分区自洽、声明的尺寸；两眼要相同；要与运行时日志里记的结构（`PSL DFS meta: words …`，像素之外的独立通道）相同；模型自己也要按帧内元数据展开且没有报问题（transcript 的 `frame dfs eye= zones=frame issues=0`）。CRC 对了也可能该拒绝，所以每一项都单独查。
- `error-*`：左右面板的每一帧减参考图，按三类区域统计，超过上限的像素必须是 0 个。

**参考图是独立得到的**（`psl/dfs.py Reference`）：面板像素 (px, py) 应有的颜色由测试图案的定义（`psl-xr-bars --pattern dfsgrid` 文件头的文字：64 像素间距、4 像素宽的白线，四角 1–4 个绿块，眼编号的黄块，左眼蓝底、右眼红底）和文档写明的眼图旋转（`compositor/docs/devtools-handoff.md` §3.3：`right` = 顺时针 90°）直接算出，不经过编码器，也不经过任何解码器。`psl/dfs.py` 不引用合成器和 Stage B 的代码。

**三类区域**（按这一帧元数据里的分区划）：中心区 = 两个方向都在 1:1 分区内部；分区边界 = 离任何一条分区之间的边界不到 4 个面板像素（一个最大的块）；外围 = 其余（2:1、4:1 分区内部）。面板输出里不是画面的部分不比较：模型写在顶部 16 行的标记带和可见标记、元数据行落到的那几行（y 分区 0 里的 4 行、x 到第 1376 个链路像素对应的面板列）、帧号标记带展开后的那一块（合成器只画在链路帧左下角，所以只在左眼）。

**误差上限在跑之前按算法写定，不随结果调整**（`psl/dfs.py` 文件头，常量 `Q_LSB`、`BOUNDARY_PX`）：编码器在倍数 k 的分区里把 kx×ky 个面板像素盒式平均成一个链路像素，模型的展开是最近邻（把这个值复制回 kx×ky 个面板像素），所以一个面板像素的误差不超过参考图在它所在的 kx×ky 块里的取值范围，再加量化余量：

```
上限(像素) = Q_LSB + 参考图在该像素所在 kx×ky 块里的取值范围（各通道最大值 − 最小值里最大的）      Q_LSB = 2 个灰阶
```

`Q_LSB` 的两个灰阶 = 渲染目标 8 位取整一次 + sRGB 与线性光来回转换取整一次。中心区是 1:1，块就是像素自己，上限 = 2。坐标网格图案的每条边都落在 4 的倍数上，2×2、4×4 的块里颜色不变，所以这张图案在分区边界和外围的上限也是 2；换成边不对齐的图案时上限按上式逐像素算。每类区域报告比较的像素数、有差异的像素数、最大绝对误差、平均绝对误差、超过上限的像素数；判据只有“超过上限的像素 0 个”（没有算完的也不算通过：整帧都不对时每类区域最多逐个算 150 万个像素，其余只记最大误差并标成没有算完）。上限有问题就在记录里写出来，不改数。

**宿主侧参考解码器的对照**（`display.dfs.reference_decoder`，不是检查点）：正向用例留下的那一帧输入再交给 Stage B 的宿主侧参考解码器（`stageb-qemu/out/b16/psl-dfs-decode`，和模型里那份不共用代码），记它的退出码、元数据结论、两眼的尺寸，它的输出与模型的眼输出逐像素比较（顶部 16 行模型自己的标记除外），并同样对参考图算三类区域的误差。

**证据记录**沿用 §7.1 的格式，`display` 一节在 DPU 模式下多一个 `dfs`：`format`（实验格式）、`level`（合成测试）、`meta_values`（172 个 u16）、`meta_crc`、是否与运行时日志相同、是否每帧每眼相同、`zones`（两个方向的面板边界、链路边界、Q12 缩放比）、`error_limit`（`Q_LSB`、边界带半宽、规则、`fixed_before_run`）、`errors`（左右眼 × 三类区域：帧数、像素数、最大误差、平均误差、超限像素数）、`errors_max_abs` 和 `errors_headroom`（量化余量减去最大误差；0 = 正好压线，照样算通过，但记录和命令的输出里都写出来）、`layers`（上面那张表）、`reference_decoder`、`m2_acceptance`（M2 的验收项逐条对应到检查点和状态；一条记录只覆盖一条上屏路径，“两条路径均通过”要看两条记录）。`display.differences_from_vendor` 换成 DPU 模式的清单。分眼假设那一节在 DPU 模式下是空的（链路帧左右各半是格式记录里的布局，哪一半是左眼仍是假设，写在 `conclusion.assumptions` 里）。

**输入以实际用的为准。** 送进客体的运行时包、测试画面客户端的包和开屏用的程序，在拷进共享目录时算 sha256，记进 `inputs.digests`（键以 `guest:` 开头）；测试画面的命令记在 `inputs.pattern`。这些包由别的会话构建，随时会变。

**模型镜像号以实际跑的为准。** 这台机器由几个会话共用，模型镜像的标签（`psl-emu-vivian-qemu:1`）在一次运行期间被别的构建改指到新镜像的事真的发生过。所以会话启动后立刻向 docker 问这个实例的容器实际用的镜像号，证据记录的 `versions.model.qemu_image_id` 写这一个（`qemu_image_id_source`）；写记录时标签已经指向别的镜像的话，另记 `qemu_image_id_at_record_time` 和一句说明。bypass 的记录同样处理。内核同理：`versions.kernel.image_sha256` 取这个实例启动时用的内核文件（`out/emu/<实例>/kernel`），导出目录在运行期间被换过时另记 `image_sha256_at_record_time`。送进客体的包也可以固定：环境变量 `PSL_DISPLAYTEST_PACKAGE_DIR=<目录>`，目录里有同名的包（恰好一个）就用它顶替后端描述里的位置——合成器的 `out/repo` 在一天里把同一个 `.current` 指向过好几个版本，旧文件随即被删掉。要把一组运行（比如两条上屏路径）固定在同一个模型上，用环境变量 `PSL_EMU_QEMU_IMAGE=<标签或镜像号>`（`psl emu start` 认它，只对描述里写了 `qemu_image` 的后端生效）；记录里写 `qemu_image_pinned_by_env`。原生运行方式（macOS 默认）下没有镜像号：2026-12-14 起 `versions.model` 记运行方式、QEMU 二进制的 WORK 相对路径和 sha256、QEMU 版本、加速方式和 `-M`（`a326246`）；`PSL_EMU_QEMU_IMAGE` 只对 docker 有效（[docs/native-emu.md](docs/native-emu.md)）。

**离线回放和样例。** `psl displaytest --link dpu --case <用例> --replay capture.json` 对一份保存下来的 DPU 采集结果做同样的判定（链路模式对不上时拒绝）；`--link dpu --sample [replay|swap|inject:<改法>]` 打印一份合成的。逐像素的误差统计是采集时算好存在 capture 里的（一帧 40 MB 的落盘图不留），回放只重判，不重算。

**后端**：`vivian-qemu-frames-dpu`（窗口）、`vivian-qemu-frames-dpu-lease`（租约，`emu-hmd` 内核变体）。模型属性 `frame-mode=dpu,frame-eye-link=dpu,frame-eye-unfold=dfs,frame-eye-dfs-row=top,frame-eye-dfs-invalid=preset,frame-mark-origin=bl`；运行时 `PICO_SWAN_DFS=1`、`PSL_FRAME_MARK_ORIGIN=bl`（元数据行占了链路帧首行，帧号标记带挪到左下角）；会话配置 `PROFILE=hmd-dpu`（测试时改 `/etc/psl/compositor.conf` 并重启合成器）。带 DFS 编码补丁的运行时包是 `local/pkgs/monado-pico`：现场用例装的是 `psl pkg build` 建在 `psl-local` 里的那一个（`runtime_package_glob`）；进基础仓库时的版本号定为 `25.1.0-20`，基础仓库和锁要等 `lib/pico-copro`、`monado/pico-swan` 的输入定下来以后再重建（`local/pkgs/README.md`）。（2026-12-12 同一天基础仓库的锁已更新到 `25.1.0-20`，见 [base/README.md](base/README.md) §14。）`selftest.frames` 在 §7.2 的字段之外：

| 字段 | 含义 |
|---|---|
| `panel_size`、`pattern` | 每眼展开后的面板尺寸；测试图案的名字（决定用哪张参考图） |
| `mark.panel_origin` | 模型写在面板输出上的标记带的位置（输入帧的在 `mark.origin`）。模型 `m4repl-2026-12-12T10:31:11Z` 起眼输出上的带跟 `frame-mark-origin`、`frame-mark-cell` 走，DPU 模式下在左下角，所以这里是 `bl`；更早的模型把它固定画在左上角（那时配的是 `tl`）。开发工具读面板的帧号一直是按这个字段自己从像素里解，并要求带里的 `kind` 是这只眼（`eye_band`），从不取模型证据表里的帧号。面板输出里这条带所在的那一块不参加误差比较 |
| `session_conf` | 测试时要换的会话配置：文件、要改的键、要重启的单元 |
| `hooks.replay_frame`、`hooks.dfs_status` | 从模型输入处注入一帧的 hook、模型的 DFS 计数 |
| `dfs.format`、`dfs.view_rot`、`dfs.meta_row`、`dfs.eye_x` | 格式的称呼、眼图旋转、元数据行在首行还是末行、两眼元数据的起始列（都是假设或单侧证据，与编码器和模型的配置一致） |
| `dfs.runtime_meta_regex`、`dfs.model_dfs_regex`、`dfs.model_refuse_regex` | 运行时日志里的结构、模型 transcript 里每只眼的结论和拒帧的行 |
| `dfs.reference_decoder`、`dfs.exclude_top_rows` | 宿主侧参考解码器和它的参数文件；面板顶部模型自己写的行数 |

### 7.4 MR 透视（`psl displaytest --link mr`，全部是实验格式）

里程碑 M3 的验收（`ROADMAP.md`）：透明背景的 OpenXR 应用能同时显示相机画面和虚拟窗口；相机断流、刷新率切换和服务重启后能恢复。对接约定在 `stages/stageB/docs/b18-mr-plan.md`，这里是其中的 B18g。`--link mr` 是独立的命令：Bypass 的 5 个用例、DPU 的 8 个用例、自测的 21 步都不变。

现状（2026-12-15）：M3 在模拟环境通过（合成测试）。`--link mr` 14/14：窗口、租约，默认路线和 `--gpu venus` 各一遍；`--link mr-dpu` 的 `chain` 两条上屏路径都通过（只有 chain）。记录号和限制见 [README.md](README.md) §5“2026-12-15 更新”和 [B18 计划](../stages/stageB/docs/b18-mr-plan.md)的现状一节。下面的方法和判据没有变；提到的失败运行是 2026-12-12 的历史。

**没有一处有原厂证据。** Alpha 的载体（链路帧加宽一倍，Bypass 7104×3840，右半是 Alpha 图）、混合公式和预乘的域、相机目录的格式和合成标定、平面单应重投影、屏端处理各级、虚拟时钟、断流的判定和上报，都是本项目的约定。结论等级固定是“合成测试”。用例都在 Bypass（7104×3840）上；DPU 的 MR 帧（8320×2176）只做正向的同屏用例，是另一条命令 `--link mr-dpu`（见本节末尾）。

**期望值是开发工具自己算的**（`psl/mr.py`，不引用合成器、模拟器、Stage B 的代码）：

- 图案：`psl-xr-bars --pattern mr`（`compositor/docs/08-mr-alpha.md` §3）每个像素的颜色和 Alpha。按 Alpha 分三类区域：全透明（0）、半透明（128）、全不透明（255）。
- 时钟和选帧：按模型 transcript 里“收到帧”和“切刷新率、复位”的先后，照 `b18-mr-model.md` §4 的规则推每个显示帧的模拟时间；每只眼取曝光时刻不晚于它的最新一条相机记录。内容按相机帧号比（检查点 `mr-camera` 比的是模型记的相机帧号），不按“曝光时刻和显示时刻重合”比。
- 断流的判定：门限的单位是相机自己的曝光周期（一台相机相邻两次曝光的最小间隔，开发工具从相机目录自己算，再和模型在 `eyes mr` 里报的 `camperiod=` 对）。一只眼这一帧没有新的相机帧、而且显示时刻离它手里那张相机帧的曝光时刻满 N 个周期，算断流；新帧到来解除。算不出周期（只有一条记录）或者手里还没有相机帧时退回数显示帧。
- 断流期间保持的画面：保持的是最后一个**相机帧**，照常按当前显示位姿重投影——期望值的算法和平时完全一样，只是相机帧不再更新。只有头不动时面板才和上一帧逐像素相同。
- **这一条在 2026-12-12 改过，照实记在这里。** 原来写的是“判定断流的那一帧之后，各帧保持的是那一帧的面板画面，不再跟着位姿变”（冻住面板）。那是第一次试跑时对着 `no-recover` 变体的输出定下来的，当时 Stage B 的文档只写了“保持最后一帧相机画面”。按它跑，`camera-stall` 在两条上屏路径上都失败在 `mr-disturbance`（证据 `out/evidence/20261212-133423-display/`、`…-122154-display/`，已提交的 `a5d8bb1`）：正常的模型在断流期间按当前位姿重投影旧的相机帧，只有 `no-recover` 变体冻住面板，模型的两种模式不一致。当时没有改判据，照实报了失败。之后语义由计划定了下来（`stages/stageB/docs/b18-mr-plan.md`“状态和恢复”：保持的是相机帧，继续按当前头部位姿重投影），模型也改成两种模式一致（`b18-mr-model.md` §4，提交 `9011253`）。所以这里改的是**期望值**：去掉“冻住的那一帧”（`hold_t`），断流期间和平时用同一个算法；对照用的 `if_reprojected_bad` 也去掉了。20261212-150026-display 在修正后的镜像上已使用新期望，仍因采集问题失败，见下文（2026-12-12 的记录；2026-12-15 的现场运行已通过，见本节开头的现状）。
- 重投影：平面单应，最近邻取样。面板像素到眼内参坐标的换算文档正文没有写，照 Stage B 的参考脚本定的，所以取样位置这一层只独立于模型的 C 代码。
- 混合：`g + ((255 − a) × c + 127) / 255`，夹到 255。面板上每个抽样点的期望 = 混合(图案定义的图形和 Alpha, 重投影后的相机像素)，不用链路帧里的值，也不经过模型的混合代码。

**容差、抽样和帧数，跑之前写定，不随结果调整**（常量在 `psl/mr.py`，帧数在后端描述里）：

| 项 | 取值 | 依据 |
|---|---|---|
| 全透明区、全不透明区的灰阶上限 | 2 | 同 M2 的量化余量 |
| 半透明区的灰阶上限 | 4 | 图形的余量 2 + Alpha 的余量 2 |
| 相机取样位置 | 允许差 1 个相机像素 | 两份实现在取整边界上可能落到相邻的像素；靠它才对上的点数单独记 |
| 抽样 | 每眼步长 8、偏移 4（约 10.6 万个点） | 区域的边界都在 64 的倍数上，取不到边界；面板顶部 16 行是模型自己的标记，不比 |
| 判据 | 超过上限的抽样点 0 个 | |
| 多图层用例的灰阶上限 | 全透明、全不透明 4，半透明 6（各比单图层多 2）；链路帧上 4 | 图层先在一张 8 位的中间图像上合并，每个通道比单图层多一次量化 |
| 多图层逐帧补充抽样 | 链路帧和面板保留原网格，每眼第 i 列、第 j 行的 8×8 块另取偏移 (j mod 8, i mod 8)，从 0 开始，去重 | 原网格与图案边界对齐，容易漏掉小幅平移。补点后每 64×64 块覆盖全部 64 种偏移，仍按下行排除边界，不能保证检出所有微小位移 |
| 多图层用例不比的点 | 离任何区域边界不到 4 个面板像素 | 四边形的边不在像素上，纹理是双线性放大的（`08-mr-alpha.md` §6 的规则） |
| 断流用例里模型报的曝光周期 | 等于开发工具从相机目录算的（55555556 ns） | 两边各自算 |
| 断流用例里模型判断流的显示时刻 | 等于开发工具推出的那一帧的显示时刻 | |
| 断流期间模型“冻住面板”的次数 | `eyes mr` 的 `hold=` 在断流前后不变 | 断流期间应该一直重投影 |
| 每段稳态的帧数 | 4 个连续的帧号；扰动前的一段至少 2 个 | 双倍宽的帧在软件渲染下一帧约 20 秒到一分多钟 |
| 等一帧 / 等第一帧带内容的画面 | 最长 400 秒 / 1200 秒 | 都是等条件（AP 输出上出现新的帧号），不是固定睡眠 |
| 等模型回复一条 hook | 最长 120 秒 | 等的是回复 |
| MR 稳态段末帧落盘 | 现场最长 40 秒，重放最长 120 秒 | 等输入行及其左右眼成功行，超时照已有行判缺帧 |
| 等断流 / 恢复 | 每帧预算 400 秒 | 等新增相机异常，预算为距预测帧的帧数加 3。再等两眼恢复事件，预算 8 帧 |
| 窗口输出模式 | 查询 120 秒，设置 300 秒 | 只认同尺寸、刷新率距目标不超过 500 mHz 的读回值 |
| 等别的模拟器实例停下 | 最长 3600 秒 | 同一时间只跑一个模拟器实例；别的会话的实例不去停，等它自己停（不接合成器的变体每个都要起一次模型，中间会被别的会话插进来） |

**检查点**在 Bypass 的 9 个之外：`mr-carrier`（合成器段：模型收到的每一帧，左半 = 颜色 × Alpha、右半 = Alpha，三类区域的抽样点符合图案定义，帧号标记带的位置右半是 255）；`mr-camera`（模型记的相机帧号、曝光时刻、显示时刻等于开发工具推出的）；`mr-transparent`、`mr-half`、`mr-opaque`（面板对期望值，三类区域各一个）。扰动用例再加两个：`mr-disturbance`（扰动确实发生了）和 `mr-recovery`（恢复后的一段稳态里上面的检查点全部重新通过，屏是开的）。眼别不单独从画面读：Alpha 反相和 Gamma 都会改掉窗口的颜色，而全不透明区的期望值本身分左右眼（左眼青色窗口、1 个黑块，右眼黄色、2 个），所以归 `mr-opaque`。

**用例**（14 个，`psl displaytest --link mr --list`）：

| 用例 | 做法 | 必须在哪里失败 |
|---|---|---|
| `chain` | 正向：相机画面和虚拟窗口同屏，三类区域都对 | 不许失败 |
| `camera-stall` | 相机目录里去掉连着的三次曝光，离手里那张相机帧的曝光满 3 个曝光周期 → 断流；断流期间的面板 = 最后那个相机帧按当前位姿重投影；模型报相机异常后，开发工具顶替 AP 驱动清异常、重新开屏 | 不许失败 |
| `hz-switch` | 模型的 hook `eyes hz 90`；窗口路径同时尝试同尺寸 90 Hz 模式并读回（见下） | 不许失败 |
| `svc-reset` | 模型的 hook `eyes svc-reset` | 不许失败 |
| `compositor-restart` | 停测试画面客户端和运行时服务，再起客户端 | 不许失败 |
| `multi-layer` | 客户端换成 `--pattern mrquads`（投影图层 + 两个四边形图层），运行时不重启 | 不许失败 |
| `screen-chroma` | 模型变体：色差校正一级用非直通表（红通道以面板中心放大 2 倍） | 不许失败 |
| `screen-uniformity` | 模型变体：亮度均匀性补偿一级用非直通表（2×2 网格，增益 1、0.5、2、1） | 不许失败 |
| `screen-gamma` | 模型变体：Gamma 一级用非直通表（红 255 − v，绿 v，蓝 v / 2） | 不许失败 |
| `screen-tonemap` | 模型变体：色调映射一级用非直通表（亮度减半） | 不许失败 |
| `screen-lut3d` | 模型变体：3D LUT 一级用非直通表（红蓝对调，16³） | 不许失败 |
| `alpha-inverted` | 模型变体：`frame-mr-inject=alpha-invert` | `mr-transparent` |
| `camera-stale` | 模型变体：`frame-mr-inject=cam-stale` | `mr-camera` |
| `no-recover` | 模型变体：`frame-mr-inject=no-recover` | `mr-recovery` |

前六个在一次正向运行里顺序做（一次启动）：每种扰动前后各取一段稳态，帧号在合成器重启前后分段；多图层的一段放在最后，只重启客户端。后八个是**不接合成器的模型变体**：故障注入和屏端处理的表是模型的启动属性，换一次就要重起模型；双倍宽的现场运行一次要十几分钟，所以这八个用例把正向运行留下的一帧链路帧重画帧号标记带、经 hook `frame replay` 一帧一帧交给带那个属性的模型（`frame-gate=off`，客体里什么都不装）。AP 一侧和 RPC 取自正向运行。它们检的是模型取帧点之后的故障，和帧是现场来的还是重放的无关；但“合成器 → 上屏路径”这一段在这八个用例里没有重新走。

**相机目录**由开发工具从模拟器渲染的 `simulator/out/camera` 派生（`psl/mr.py derive_camera_dir`），启动前放进实例目录：时间整体前移（头部从第一帧起就在动，相邻两个相机帧的画面不同、重投影不是恒等的），再去掉几次曝光来造断流。相机帧号不改，记录里写明派生的参数，以及来源的 `calib.json`、`camera.jsonl`、`head.jsonl` 和用到的图像的 sha256（模拟器会话会在原地重新渲染这个目录）。要固定来源用环境变量 `PSL_DISPLAYTEST_CAMERA_DIR=<目录>`。

**断流的测试输入，改过两次，都不是判据**：

1. 最初（门限数显示帧）：样例每 4 个显示帧曝光一次，默认门限 3 会把正常的节奏判成断流，于是定了 5；第二次试跑时在 90 Hz 下误判了一次——90 Hz 的间隔取整成 11111111 ns，5 个间隔比曝光周期 55555556 ns 少 1 ns——所以改成 6，去掉第 13 个显示帧时刻的一次曝光，第 15 帧起断流、第 17 帧恢复。
2. 现在（2026-12-12，模型把门限的单位改成相机自己的曝光周期之后）：门限用模型的默认值 **3 个曝光周期**（`frame-mr-stall=3`）。按周期数，90 Hz 下那 1 ns 的误判不存在了，绕开它的 6 也就不需要了。要断流就得连着三个周期没有新帧，所以去掉**连着的三次曝光**。同时把相机的时间再挪 3 ms，让每次曝光落在显示帧时刻**之后 3 ms**（原来正好重合）：哪一帧用哪一张相机帧、哪一帧判断流，都不再取决于“相等算不算”。排下来（72 Hz）：相机帧在第 2、6、10 个显示帧第一次用上；第 13、17、21 帧之后的三次曝光没有；第 22 帧起断流（离手里那张的曝光 177.6 ms ≥ 166.7 ms；第 21 帧是 163.7 ms，差 3 ms），第 26 帧恢复。后端描述里是 `camera_t0_ns: 1385888900`、`camera_drop_ns: [169666668, 225222224, 280777780]`、`stall: 3`。第 1 个显示帧之前没有相机记录（第一次曝光在 3 ms），那一帧不在任何一段里。不接合成器的变体重放的帧号跟着改：稳态的用第 27–30 帧，`no-recover` 用第 18–30 帧。

**按输入帧配对。** 20261212-150026-display 暴露了采集器把两个计数混用的问题。首帧没有相机图时模型不出眼图，眼输出序号比输入序号少 1。按 CSV 写入顺序把眼行归到前一条输入，保留原眼序号，帧号仍从各张图的像素独立读取。合成器重启后同一帧号可以再次出现。按输入序号选段、解码和清理文件，不以帧号相符为筛选条件。DPU 的 MR 帧要求两眼帧内元数据都有效且一致，与 §7.3 相同。

**相机帧被换成旧帧**靠 `mr-camera` 检出：模型记的相机帧号对开发工具独立推出的。重投影会把旧帧按它自己的曝光位姿变换过来，画面上的差别只来自视差和物体的移动，所以像素不是主要的判据；全透明区的像素比较是第二道。

**屏端处理**五级（色差校正、亮度均匀性补偿、Gamma、色调映射、3D LUT）各用一张非直通表做一次端到端，每次只开一级（`screen-*`，做法相同：重放一帧链路帧到带那一级属性的模型）。表是 `b18-mr-model.md` §3 的测试表，开发工具按那里写的公式自己再生成一遍（`psl/mr.py screen_table`；单元测试对着 Stage B 的参考脚本 `screen-tables.py` 比表、比整幅的结果）。期望值 = 那一级的公式（混合的期望值）：逐点的四级直接套公式；色差校正是几何级，每个通道从自己的位置取样（`centre + (p + 0.5 − centre) / scale` 向下取整，落在面板外的是 0），期望值取那个位置上混合的期望值。上限不变（2 / 4），判据不变。多级同时打开、各级的先后顺序没有做端到端，只在模型的单元级测试里。

**多图层**（`multi-layer`）：`psl-xr-bars --pattern mrquads`（`compositor/docs/08-mr-alpha.md` §6）= 上面的投影图层 + 两个头显系的四边形图层。每个面板像素落在哪些图层的哪个区域上，由开发工具按文档里的图层定义和显示参数（每眼视锥 ±47.5° × ±43°、瞳距 63 mm、每眼向外倾 5°，`compositor/docs/05-hmd-output.md`）自己算；图层在线性光里按顺序合并，再按载体的规则取值（合成色的编码值 × 合成的 Alpha）。手算的值：半透明白单独在透明背景上 (128,128,128)/128，盖在不透明品红上 (255,188,255)/255，盖在投影图层的半透明白上 (192,192,192)/192，盖在青色窗口上 (188,255,255)/255。上限和不比的点见上表（跑之前写定）。认“这一帧是多图层的画面”要同时看到窗口最左边一条的颜色和四边形 1 的蓝色。只在 Bypass 上做。

**刷新率切换时合成器的输出模式。** `emu-hmd` 内核给头显输出的模式表里，每个尺寸只有一个刷新率：3552×3840 和 7104×3840 是 72 Hz，4160×2176 和 8320×2176 是 90 Hz（`compositor/kernel/patches/0001-…`）。所以“Bypass 的链路帧从 72 Hz 的模式换到 90 Hz 的模式”在这个内核上没有现成的模式可换；从 Bypass 换到 DPU 则要换尺寸、旋转和 DFS，这些是 Monado 启动时从环境变量读的（`PICO_SWAN_DISPLAY_MODE` 等），等于重启合成器，不是运行中切换。本轮运行前把自定义模式试探并入 `hz-switch`。窗口路径经 `/run/user/$(id -u)/sway-ipc.sock` 读输出，要求切前同尺寸约 72 Hz。模型切到 90 Hz 后立即设置同尺寸 90 Hz，优先选模式表，没有就用 `swaymsg -- output … mode --custom 7104x3840@90Hz`。命令成功、读回约 90 Hz、恢复段四帧后仍约 90 Hz，才算合成器换模通过。模式表有目标却切换失败、查询失败、切到第三种模式或未保持，算失败。若无预设且自定义请求后仍为 72 Hz，记录命令退出码、回复和读回值，合成器换模记未验证，只判模型时钟。租约连接器由 Monado 启动时选模式，没有运行中换模式的接口，只记会话输出和模型时钟。这里验证配置读回和后续出帧，无法量到真实扫描频率。

**扰动期证据。** 断流期间以时间线里 `stalled` 为真的输入为准，每个这样的输入须有双眼输出，按相机帧号、曝光和当前显示时刻核对模型记录，旧相机帧号须与 `held` 一致。至少两次不同头部样本，两眼三类区域均要有抽样，恢复帧与首次新曝光相符。模型的恢复事件和宿主对同一帧的采样无固定先后，首次新曝光按输入序号在扰动段和恢复段的并集中查找（20261212-161330-display 采集时发现第 26 帧划入恢复段，修正了只查扰动段的漏读，时刻和相机帧号判据不变）。记录断流前、重开屏后和两眼恢复后的 `eyes mr`，比较断流前后 `hold`。故障注入 `no-recover` 按同一判据检出未恢复。每个屏端处理用例另核对 `eyes screen`，要求只有指定一级打开，双眼每帧都处理。等待客户进程和运行时停止用同步的 systemd 命令（最长 600 秒），启动应用后等带图案的新帧。

**DPU 的 MR 帧**（`psl displaytest --link mr-dpu`，只有 `chain`）：8320×2176，会话配置 `hmd-dpu-mr`，模型 `frame-mode=dpu` + `frame-eye-unfold=dfs` + `frame-alpha=split` + `frame-mr-hz=90`，后端 `vivian-qemu-frames-mr-dpu[-lease]`。检查点和 `--link mr` 的正向用例相同，期望值的差别：

- `mr-carrier`：分区取自这一帧左半的帧内元数据（开发工具自己解，无效就失败）。每个链路像素对应的面板像素 = 它那一块的左上角；眼图顺时针转 90°（同 §7.3）。图案的边在 32 的倍数上，压缩的块里图案不变，所以期望值就是那一点的图案值，上限 2。右半按同一组分区比 Alpha；元数据行（每眼前 1376 列）和帧号标记带（左下角 512×8）的位置右半要是 255。
- 面板（每眼 3552×3840）：期望 = 混合(转了 90° 的图案, 重投影后的相机帧)。相机画面不转：模型按面板自己的坐标重投影（面板像素到眼内参的换算和 Bypass 相同，只是面板宽 3552）。面板顶部 16 行和底部 32 行不比（元数据行、帧号标记带展开后的那一块和模型自己画的带）。上限 2 / 4。
- 虚拟时钟 90 Hz。只取断流之前的一段，不做扰动和反向用例。

**吞吐单列**：每一段记 AP 输出上相邻两个帧号的实际间隔（中位数、最小、最大）和当时宿主的负载。这是软件渲染下的宿主耗时，和模拟时间无关，不参与任何判定。

**证据记录**的 `display.mr`：`experimental`（哪些是实验格式）、`camera`（相机目录怎样派生的）、`frame`（正向用例留下的那一帧：显示帧号、模拟时间、左右眼用的相机帧号和曝光时刻、显示位姿取的头部样本的时间）、`limits`、`errors`（左右眼 × 三类区域：帧数、抽样点数、最大偏差、超限点数）、`throughput`、`screen_stages`（五级各自的结果）、`multi_layer`（上限、链路帧和面板的偏差）、`output_mode`（刷新率切换时合成器一侧做了什么、试探的结果）、`m3_acceptance`（M3 的验收项逐条对应到用例和检查点）。`selftest.frames` 在 §7.2、§7.3 的字段之外：`mr`（格式的称呼、相机目录的来源和派生参数、断流门限、每段的帧数、模型 transcript 里各种 MR 记录的正则、`replay` = 这是哪一种模型变体）、`extra_packages`、`memory`、`start_timeout`、`frame_timeout`。

### 7.5 录制回放用例（`psl simtest`，里程碑 M4 的开发工具一侧）

`simulator/` 的虚拟房间、录制回放和房间应用在它自己的测试里跑通（构建容器、QEMU 客体、Vivian 模型后端）。`psl simtest` 把同一件事放进
`psl` 的虚拟设备里做：用打好的包、systemd 单元和套接字激活的 Monado，不靠测试专用的 rootfs 和共享目录里的程序。对接依据是
`simulator/docs/devtools-handoff.md` 和 `stages/stageB/docs/m4-replay.md` 第 5 节。它是独立的命令，不进 `psl selftest` 的 21 步。

**包。**

| 包 | 内容 | 说明 |
|---|---|---|
| `psl-simulator`（`local/pkgs/psl-simulator`，新） | `psl-room-app`（带渲染）、`psl-camrender`、`psl-sim` 和它的 Python 包（`/usr/lib/psl-simulator/`）、场景文件、回放助手 `psl-sim-replay`、两个 drop-in、tmpfiles | 配方在 `local/`：`psl pkg build` 只给 `local/` 的配方挂 WORK。不依赖 `psl-copro-sim`、`monado-pico`（后端是设备模型时没有 copro-sim） |
| `psl-copro-sim` | copro-sim 用 `-DCOPRO_SIM_REPLAY` 编译，头文件取自 `work/simulator/backend` | 不设 `COPRO_SIM_REPLAY` 时行为和以前相同 |
| `monado-pico` | 驱动补丁取自 `work/monado-pico` 的工作树（帧时钟、录制回放的观察日志）；合成器的 11 个补丁、5 个新源文件全部合并 | 配方与 `compositor/pkgs/monado-pico` 的补丁逐字节相同，由 `tests/unit/test_local_recipes.py` 核对 |

**客体里的一次回放**由包里的 `psl-sim-replay <录制目录> <运行目录>` 完成（root 运行；用法在脚本开头）。回放的配置不改任何单元文件，只经两个
`EnvironmentFile=-…` 的 drop-in，文件平时不存在：

| 文件（`/run/psl-simulator/`） | 谁读 | 内容 |
|---|---|---|
| `copro-sim.env` | `psl-copro-sim.service`（drop-in `psl-simulator.conf`） | `COPRO_SIM_REPLAY=<录制>/replay.bin`。写完重启单元；一个后端进程只放它启动时加载的那一段 |
| `monado.env` | 用户单元 `monado.service`（drop-in `psl-simulator.conf`，排在 `psl-emu-guest.conf` 之后） | `PICO_SWAN_SIM_CLOCK=frame`、`PICO_SWAN_IMU=1`、`PICO_SWAN_SIM_LOG_DIR=<运行目录>`；设备后端、没有显示设备也没有图形会话时另加 `XRT_COMPOSITOR_NULL=1`。写完停掉 `monado.service`，房间应用连上 `monado.socket` 时按新环境启动 |

助手随后以 `psl` 用户运行 `psl-room-app`（应用自己推进帧时钟，录制放完自己退出），停掉 `monado.service`（驱动的两条流这时才写完），
`psl-sim seal` 给运行目录补清单，最后（失败、被打断时也一样）删掉两个环境文件、重启 copro-sim 回到固定轨迹。退出码：应用的退出码原样返回，
`3` = 环境不对，`4` = seal 失败。

**宿主一侧**（`psl/simtest.py`）：用 `work/simulator/tools/psl-sim` 生成房间和两段录制——选定的场景（默认 `quick-grab`，80 帧）和“抓取多用
0.1 秒”的改动版（做法照 `simulator/tests/qemu/prepare-in-container.sh`）；起自己的实例 `simtest`（SSH 端口 2272，目标 `emu:simtest`）；
`psl devkit install --extra psl-simulator`；录制和运行目录经 SSH 的 tar 流进出客体（和 `psl deploy` 同一条路，不依赖 9p）；
判定全部交给 `work/simulator/tools/psl-sim`。结束时（失败时也一样）删除实例，`--keep` 保留。

**客体里的包必须是 `psl-local` 的那一版。** `psl devkit install` 是 `pacman -S --needed`：作为依赖带进来的包如果 rootfs 里已经预装了别的
版本（stageA 的镜像预装合成器构建的 `monado-pico 25.1.0-4`），依赖已经满足，pacman 不换。旧运行时不认识帧时钟，回放一定失败。所以
`simtest` 装完后逐个核对本地包的版本，不同的用 `psl pkg install --reinstall` 点名重装，装完还不同就停下；换过哪些包记在结果里
（`reinstalled`）。`psl-local` 的版本（`25.1.0.r<时间>-N`）按 pacman 的比较规则比 `25.1.0-4` **旧**（数字段用完以后剩下的字母段算更旧），
这也是不能指望 `-Syu` 来换的原因。

**检查项**（12 项，`psl simtest --list`）。判据是 `psl-sim` 的退出码：0 = 一致，1 = 不一致，2 = 用法或文件问题；这里不另写判据。

| 检查项 | 类别 | 在哪里 | 通过的条件 |
|---|---|---|---|
| `replay-1`、`replay-2` | 正向 | 客体 | 同一段录制回放两次：`psl-sim-replay` 退出码 0，应用的汇总行是按帧推进 |
| `validate` | 正向 | 宿主 | `psl-sim validate` 两个运行目录：0 |
| `check` | 正向 | 宿主 | `psl-sim check <录制> <运行 1>`：0（观察值在容差内、事件一致） |
| `compare` | 正向 | 宿主 | `psl-sim compare <运行 1> <运行 2>`：0（逐条相同） |
| `check-render` | 正向 | 宿主 | `psl-sim check-render`：0（眼图对参考渲染）；`--no-render` 时记 SKIP |
| `replay-changed` | 正向 | 客体 | 改动版录制回放成功（给下面两项准备材料） |
| `neg-compare` | **反向** | 宿主 | `psl-sim compare <运行 1> <改动版的运行>` 的退出码**正好是 1** |
| `neg-check` | **反向** | 宿主 | `psl-sim check <原录制> <改动版的运行>` 的退出码正好是 1 |
| `neg-seal` | **反向** | 宿主 | 把运行目录（副本）按改动版录制 `psl-sim seal`：退出码正好是 1（后端回放的不是这段录制） |
| `neg-noclock` | **反向** | 客体 | `psl-sim-replay --no-clock`：应用以 1 退出，并且说了是帧时钟的原因 |
| `restore` | 正向 | 客体 | 回放结束后 `/run/psl-simulator/` 是空的，后端在运行且环境里没有 `COPRO_SIM_REPLAY` |

反向用例只认“被检出”的退出码：0 是没检出；2、124、255 是命令本身没跑成（文件缺失、超时、SSH 断了），都算失败。前面的回放没成功时，
依赖它的检查项记 `NOT_RUN`，同样不算通过。缺前提（没有 `local/`、没有 `work/simulator`、`psl-local` 里没有 `psl-simulator`）时整次运行
是 `SKIP`，退出码 3。

**Vivian 模型后端**（`--backend vivian-qemu`，`psl/simtest_vivian.py`，后端描述 `local/emu/backends/vivian-qemu-simreplay.json`）：录制由
QEMU 读（`-device vivian-ep,sim-replay=/share/replay.bin`，`/share` 是这次运行的共享目录），客体里是真正的设备节点，Monado 走
`PICO_SWAN_SOURCE=device`。一个 QEMU 进程只放一遍，所以每次回放前把要放的那一段拷成 `replay.bin` 再 `psl emu stop` / `start`；装好的包和
录制在覆盖层里，重启不丢。`psl-emu-vivian` 的服务只加载默认的 9 个模块，IMU 要的另外三个每次启动后 `modprobe`，
等协处理器的设备节点出现再回放（模块名和节点名写在后端描述的 `simtest` 字段里，公开代码里没有）。模型的记录里出现 `imu-not-taken` 算那次回放失败（照
`simulator/tests/qemu/judge-vivian.sh`）。检查项与 copro-sim 后端相同。

**结果**：`out/simtest/<run_id>/record.json`（后端、录制的帧数和摘要、客体里各包的版本、换过的包、每个检查项的命令、退出码、状态和说明、
第一处失败、复现命令）和同目录下的两段录制、取回的运行目录、每次回放的应用输出与 Monado 日志；流水在 `logs/simtest-<时间>.log`。这份记录
是 `simtest` 自己的格式，没有接进 `psl evidence`。结论等级固定是合成测试：录制是脚本生成的，后端是模拟的协处理器，软件渲染。

**没有做的**：`simulator/docs/devtools-handoff.md` 第 4 节建议的 `psl sim record / replay / check / compare` 没有做成单独的命令（宿主上直接用
`work/simulator/tools/psl-sim`，客体里用 `psl-sim-replay`）；经合成器上屏的回放（截屏对眼图，`psl-sim check-screen`）没有接——`simulator` 在
compositor 的测试 rootfs 上测过，`psl` 的 copro-sim 后端没有显卡；按实时推进没有接。

## 8. 真机到来后会变的地方

- 目标：`psl target add dev --host 172.16.42.1`（USB NCM，stageA 的 `psl-usb-gadget`）或 `pico-swan.local`（mDNS）。部署、运行、日志、gdb、strace 的命令不变。
- 密钥：`ssh` 类目标只用开发密钥 `out/keys/psl_ed25519` 登录：镜像构建前把 `out/keys/psl_ed25519.pub` 复制到 stageA 的 `rootfs/authorized_keys.local`（`psl target add` 会提示）；之后做配对服务（参照 steamos-devkit-service：mDNS 广播 + 设备上确认）。主机密钥记在 `out/known_hosts`（首次接受，之后核对；`psl target remove` 会删掉对应条目，主机密钥变了时 `psl target list --check` 给出 `ssh-keygen -R` 命令），gdb 在 SDK 容器里用同一份记录核对。
- `psl devkit install` 在 `ssh` 目标上自动用 `--profile device`：只装 `psl-devkit`；`psl-emu-*` 包拒绝装到非模拟器目标。GPU 栈待定（Turnip-KGSL 或 Freedreno）；Monado 走 `device` 源，需要一个真机用的 Monado 包/配置（替代 `psl-emu-copro`）。
- `psl copro` 在真机上默认只放行只读命令，写操作要 `--allow-write`。
- 自测：真机目标需要一份“设备描述”（相当于后端描述的 `selftest` 判据：期望的系统名、单元等），`psl selftest` 的 emu/stop 步骤换成“目标可达”；其余步骤不变。
- `psl trace` 在原厂 GKI 上可用（有 ftrace）。
- `psl image flash` 等：阶段 0（解锁 + 可靠恢复）确认后才实现；只允许写 init_boot 和 `psl_*` 逻辑分区，先备份，永远不碰 userdata。
- `vivian-qemu` 后端已经接入（e2e、`psl simtest --backend vivian-qemu`、`psl displaytest`）：模拟器里有真正的协处理器设备节点，客户端和 Monado 走与真机相同的 `device` 路径。
- `psl emu` 保留作 CI 和无设备开发。

## 9. 目录与归属

```
devtools/
├── bin/psl                 入口（python3）
├── psl/                    CLI（标准库）：cli、common（docker/ssh/路径）、sdk、emu、target、repo（HTTP 仓库 + 隧道）、
│                           devkit、deploy（deploy/run/logs/gdb/strace/trace）、project（new/build）、pkg、image、doctor、copro、selftest、
│                           evidence（证据记录）、displaytest + displaylive + framemark（显示链路用例）
├── sdk/                    packages.txt、packages.lock、in-container/、toolchain/、tests/
├── emu/                    Dockerfile（QEMU 镜像）、backends/（none.json + 字段说明）、in-container/
├── pkgs/                   psl-devkit、psl-emu-guest（原创）、tests/
├── templates/              openxr-app、systemd-service（原创）
├── samples/openxr-hello    样例（原创）
├── local/                  **只在本地**：pkgs/{pico-copro,psl-copro-sim,monado-pico,psl-emu-copro}、emu/backends/{copro-sim,vivian-qemu,vivian-qemu-frames*}.json、
│                           templates/copro-client、sdk-tests/
├── base/                   基础层软件包仓库 psl（原创）：DESIGN.md、README.md、repo.conf、versions.lock、pkgs/（包配方）、
│                           image/（从仓库构建镜像）、tests/（run-all.sh 等）；local/base-pkgs/ 是只在本地的两个配方
├── provision/              安装/还原（原创）：DESIGN.md、README.md、fake-fastboot、layouts/swan.json（只有结构）、tests/（交叉验证、QEMU 端到端、run-all.sh）
├── tests/unit/             单元测试（含公开/本地分界审计 test_audit.py）
├── logs/                   验证日志（本地，不入库）
├── out/                    产物（不入库）：repo/psl-local、repo/psl（基础层仓库）、image/（从仓库构建的镜像）、emu/{<实例>/,_base/,_cache/,_lock/}、keys/、tmp/
└── cache/                  包缓存（不入库）
```

之后增加的（树没有重画）：`builder/`（Builder VM 的固定输入和客体脚本）、`docs/`（`builder-vm.md`、`native-emu.md`）、`emu/native/run-qemu.sh`（原生运行方式）；`psl/builder.py`（`psl builder`）、`psl/monado.py`（`psl monado`）、`psl/regress.py`（`psl build system`、`psl test all`）、`psl/simulator.py`（`psl simulator`）、`psl/dfs.py`、`psl/mr.py`；`local/pkgs/psl-emu-vivian/`。

2026-12-12 增加的（上面的树没有重画）：`psl/simtest.py`、`psl/simtest_vivian.py`（录制回放用例，§7.5）；`local/pkgs/psl-simulator/`（M4 的模拟器在客体里用的部分）；`local/emu/backends/vivian-qemu-simreplay.json`；`tests/unit/test_simtest.py`、`test_local_recipes.py`、`test_shell_hygiene.py`；生成物 `out/simtest/<run_id>/`、`out/repo/psl.retired/`（锁更新前仓库目录的副本）。

将来并入公开仓库时：除 `local/`、`logs/`、`out/`、`cache/` 外都可以入库（建议放 `tools/devtools/`）。`local/` 等原厂回复后再决定。
