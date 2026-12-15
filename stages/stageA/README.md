# 阶段 A：A3（Arch rootfs）与 A2（initramfs）——构建与验证

> 状态：**只做了构建和验证，没有刷写任何东西，也没有真机**。结论来自原厂镜像的静态分析、arm64 容器和 QEMU。
> 设计参照了 SteamFrameOS（Valve Steam Frame 的 SteamOS 恢复镜像分析，本机另一处的研究检出，不在本仓库）：
> 那是一个基于 Arch、跑在高通 SM8650 上的独立 XR 系统，和 PSL 想做的最接近。参照的是做法，没有复制 Valve 的文件。

## 1. 结论摘要

| 项 | 结果 |
|---|---|
| A3 rootfs | `rootfs/build-rootfs.sh`：官方 ALARM tarball（GPG + md5）→ 宿主容器 → 按 `packages.lock` 精确安装 253 个仓库包，再装 5 个按 sha256 固定的本地包（§13）→ **ext4（开发用可写根）和 erofs（参照 SteamOS 的只读根）两种镜像，两次独立构建逐位相同**。pacman 本地库放在 `/usr/lib/psl/pacman`（同 SteamOS 的 `/usr/lib/holo/pacmandb`）。 |
| A3 容器验证 | `rootfs/verify-rootfs.sh`：chroot 检查、温控守护的假 sysfs 测试（含按顺序喂温度的状态机测试）、pacman 联网、erofs 与 ext4 逐文件比对、`systemd-nspawn` 启动，并要求 systemd 对任何单元文件都没有诊断输出，全部通过（§8）。 |
| A2 initramfs | 静态 busybox + 静态 C 小工具 `psl-tool` + **mkinitcpio 式的钩子结构**（`/init` + `/init_functions` + `/hooks/*` + 构建时生成的 `/config`），钩子名称和做法对应 SteamOS 的 `partsets`、`etc_overlay`、`blockdev_ro`、`initrd_shell`、`factory_reset`。可复现，2.4 MB（lz4）。每次构建都跑 psl-tool 的 SHA-256 自检和 busybox ash 单元测试；psl-tool 另有 17 项单元测试（真实 `lpmake` 镜像、损坏的元数据、dm 映射与回滚）。 |
| 为什么不直接用 mkinitcpio | 实测（`initramfs/test/probe-mkinitcpio.sh`）：ALARM 的 mkinitcpio-busybox 是**动态链接**的；mkinitcpio 镜像用 `lib → usr/lib` 软链接，而 bootloader 先解开的 vendor_boot ramdisk 里有真实的 `/lib` 目录，软链接建不出来，`/init` 根本跑不起来；它的 `init` 无条件挂 devtmpfs（原厂没有）；只有 base 钩子就有 6.8 MB（gzip），而 init_boot 只有 8 MiB 且要放下 2.9 MB 的原厂 ramdisk，原厂内核又没开 `RD_XZ`。 |
| 原厂模块干跑 | 用 `/init_functions` 里真实的加载代码跑原厂三组列表：vendor_boot 130、system_dlkm 78、vendor_dlkm 378，共 586 个，对照每个 `.ko` 的 `depends=` **0 处顺序违规、0 失败**；Vivian 上电模块 `copro_reset`/`copro_boot` 暂缓，只连带跳过 `copro_ramdump`、`copro_vtty`、`msm_drm`。 |
| QEMU 场景 | 主线 6.12.58 测试内核，配置逐项对齐原厂 GKI（没有 devtmpfs、fhandle、user/pid ns、autofs、VT、AF_ALG、NF_TABLES、SYSVIPC、dm-zero；usermode helper 全禁；panic_on_oops；SELinux），17 个场景（含 4096 字节逻辑扇区的 T17）；另用**真实的原厂 vendor ramdisk + 原厂第一阶段 init** 验证交接（仅本地），见 §8。 |
| 对抗式代码审查 | 5 个只读审查代理（Android 回退、busybox ash 语义、数据安全、rootfs 单元、psl-tool）各自找问题，每组再由一个代理逐条反驳核实：47 条里 39 条成立，去重后约 30 个问题，**全部修复并补了测试**。最严重的是“回 Android 时 `/run` 卸不掉 → 原厂 init 的 SwitchRoot 会 FATAL 重启进 bootloader”（伪 init 测试原来没查出来，现在 9 个回退场景都要求交接时除 `/` 外没有任何挂载），见 §8.6。 |
| 参考 Steam Frame | 按专题通读 SteamFrameOS（Valve Steam Frame 恢复镜像的分析和研究虚拟机），130 条做法逐条对照阶段 A 并核实：分区与更新、启动链与 initramfs、内核与低延迟、高通固件、虚拟机测试、其它。阶段 A 原有的 SteamOS 式结构（钩子、只读根 + var + /etc overlay、启动计数、块层只读锁）在 §4 里逐项对应；本次新采用 6 个小改动（4K 扇区测试和 4 KiB 块 ext4、启动成功要求目标 active、补建家目录、WLAN 固定 MAC 策略、RT 不默认拉满频率、telnet 救援提示），其余标明“以后”和对应阶段，见 §4。 |
| A6 只读根 + A/B 更新 | 槽镜像 = erofs + dm-verity 哈希树（文件名仍是 `psl-rootfs-aarch64.erofs`，可复现）；initramfs 里选槽、计数、建 verity、失败回退到另一个槽，都不行再回 Android；`psl-update` 写入非活动槽、回读校验、切换、启动成功后确认；更新包可签名（Ed25519）。4 个新的 QEMU 场景（完整更新、新槽失败回退、verity 发现损坏当场换槽、两个槽都不可用回 Android）。只在 QEMU 里验证，见 §11。 |
| A6 遗留项（2026-12-11） | 防降级（发布序号）、initramfs 接口版本检查、更新中途断电、`psl.verity` / `psl.verity_mode` 各取值、`activate` / `rollback`、dm-verity 设备测试：都有了 QEMU 场景（T22–T27）并通过；内核和模块随槽更新只写了设计。见 §11.9–§11.13。 |
| A3 / 图形会话集成（2026-12-11） | rootfs 加了 sway、mesa、wayland 等 76 个仓库包，预装 libhybris 三个包和合成器两个包；initramfs 把 Android 的 system / system_ext / product / odm 映射成只读设备。输入已冻结，哈希见 §13。 |
| devtools 发现的 3 个问题 | `[aur]` 源、镜像被原地改写、zram 脚本不能重复执行：都修了根因并加了回归测试，见 §12。 |
| 构建后端（M5.8，2026-12-12） | 默认在 Builder VM 里构建、QEMU 场景用 Mac 上的原生 QEMU（HVF），不用 Docker。rootfs（ext4、erofs）和 initramfs 与 Docker 构建逐字节相同；ash 31/31、psl-tool 32/32、verify 80/80、QEMU 27/27。见 §14。 |
| 最大风险 | ① bootloader 能否解锁（ABL 只见 `oem unlock-token`）；② userdata 有元数据加密，Linux 读不了，PSL 也拒绝写它；③ Android OTA 会替换 init_boot（PSL 随之消失，需要重刷）；④ Linux 下没有 Android 的温控，PSL 只有最低限度的守护（必须真机调）。 |

## 2. 目录

```
work/stageA/
├── env.sh                        公共路径与 docker 设置（DOCKER_CONFIG 指向只含 {} 的配置）
├── run-all.sh                    全链路验证（§8 就是它的结果），总结写 logs/run-all.summary
├── rootfs/                       A3
│   ├── bootstrap.conf / bootstrap.lock   ALARM tarball URL、签名指纹 / 已校验 tarball 的 sha256
│   ├── fetch-bootstrap.sh        下载 + GPG/md5 校验 + docker import
│   ├── packages.txt              顶层包列表（含“刻意不装”的理由）
│   ├── packages.lock             依赖闭包：repo/名字/版本/文件名/sha256 + 同步数据库 sha256
│   ├── rootfs.conf               镜像站、卷标、固定 UUID、大小、默认用户
│   ├── overlay/                  放进镜像的配置和 PSL 单元（见 §5.3），含 A/B 更新工具 psl-update、mkverity、mkupdate（§11）
│   ├── build-rootfs.sh / verify-rootfs.sh / in-container/（publish.sh：原子发布产物，§12）
│   ├── make-update-bundle.sh     从 out/rootfs 的槽镜像生成更新包（可选签名）
├── initramfs/                    A2
│   ├── initramfs.conf            版本、固定时间戳、Debian 快照、钩子顺序、init_boot 头参数
│   ├── src/init                  阶段运行器（38 行）
│   ├── src/init_functions        公共函数：配置、日志、设备解析、模块加载、块层锁、回退
│   ├── src/hooks/*               14 个钩子（§6.2）
│   ├── src/psl-init.conf         默认配置（/etc/psl-init.conf）
│   ├── src/psl-tool.c            super 逻辑分区映射、Virtual A/B 状态、按键、带参数 reboot
│   ├── build-initramfs.sh / in-container/build.sh
│   └── test/                     stock-dryrun、probe-mkinitcpio、make-assets、run-tests、psl-tool-test、
│                                 local-stock-handoff（仅本地）及容器脚本（含构建时运行的 ash-unit.sh）
├── kernel-test/                  QEMU 测试内核：gki-like.fragment、variants/*.fragment、原厂 IKCONFIG
├── logs/                         验证日志（§8）
├── cache/                        下载缓存、包缓存、锁定的同步数据库（不入库）
└── out/                          产物（不入库）：rootfs/、initramfs/、local-only/、test-kernel*/、qemu-assets/
```

## 3. 怎么跑

（M5.8 起默认在 Builder VM 里构建、QEMU 场景用 Mac 上的原生 QEMU，不再需要 Docker，见 §14；`PSL_BUILD_BACKEND=docker` 走下面说的 Docker 路径。）
（2026-12-12 以前）都在 macOS 上通过 Docker Desktop（arm64）执行，宿主只需要 bash、curl、docker、python3。现在默认走 Builder VM，宿主要求见 §14.1；`PSL_BUILD_BACKEND=docker` 时仍是这里说的 Docker 路径。一条命令跑完全部验证（先要有测试内核）：`./run-all.sh`；分步：

```bash
rootfs/build-rootfs.sh --relock     # 仅在要更新包版本时
rootfs/build-rootfs.sh              # 按锁重建（约 40 秒）：ext4 + erofs（带 dm-verity 哈希树的槽镜像）
rootfs/make-update-bundle.sh        # 可选：生成 psl-update 用的更新包（--key 私钥.pem 则签名）
rootfs/verify-rootfs.sh             # 容器验证（约 3 分钟）
initramfs/build-initramfs.sh        # initramfs + local-only/init_boot.psl.img
initramfs/test/stock-dryrun.sh      # 原厂模块列表干跑
initramfs/test/probe-mkinitcpio.sh  # “为什么不用 mkinitcpio”的实测依据
kernel-test/build-test-kernel.sh    # QEMU 测试内核（约 10 分钟）；KERNEL_VARIANT=fhandle|devtmpfs|base 为诊断变体
initramfs/test/psl-tool-test.sh     # psl-tool 单元测试（lpmake 生成的 v10.0/v10.2 元数据、损坏与回退、dm 映射）
initramfs/test/make-assets.sh       # QEMU 素材
initramfs/test/run-tests.sh         # 全部 QEMU 场景；也可以只跑一个：run-tests.sh T1-super-lp
initramfs/test/local-stock-handoff.sh  # 仅本地：真实原厂 vendor ramdisk + 合并后的 init_boot，验证交给原厂 init
```

## 4. 参考：Steam Frame（SteamOS on Holo Core）

> 依据：SteamFrameOS 研究检出里的 `README.md`、`analysis/SYSTEM_ARCHITECTURE_AND_DRIVERS_ZH.md`、`analysis/REPORT.md`、`vm/BOOT_TEST_ZH.md`，以及 `analysis/` 下的证据（`kernel.config`、`gpt.json`、`packages.json`、`architecture-evidence/initrd` 与 `rootfs-A` 的单元和脚本）。那是对 Valve Steam Frame 恢复镜像（SteamOS 0.3.0 VR 版，Arch 系，高通 SM8650，Valve 自己的 6.18 内核，U-Boot 引导）的静态分析，外加研究者自己搭的一个用通用内核在 Mac 上跑这份 rootfs 的 QEMU 虚拟机。
> 做法：分区与更新、启动链与 initramfs、内核与低延迟、高通固件、虚拟机测试、其它六个专题，各由一个只读代理通读上面的文档和证据并对照阶段 A 的代码，再由另一个代理逐条回到原文和代码核实。130 条全部保留（修正了措辞和行号），另补了 17 条遗漏。只借鉴做法，没有复制 Valve 的任何文件，SteamFrameOS 下载的镜像和二进制也没有带进本目录；阶段 A 的设计和 Arch Linux ARM 底座不变。

**根本差别**：Steam Frame 用自己的内核（上游驱动、devtmpfs、btrfs 都有）、U-Boot 和自己的分区表，所以“整个系统就是一个 rootfs 槽”，内核、initrd、固件都跟着槽走。swanbox 必须留在 Android 的启动链上：ABL、boot/init_boot/vendor_boot、原厂 GKI 加 vendor 模块，以及 Virtual A/B 的 super。所以 PSL 借的是用户空间怎么组织，不是启动链本身。

状态：**已采用**（阶段 A 原本就有，多为改编形式）；**本次采用**（这次参考后新加的，已测试，见 §4.7）；**以后**（适用，注明阶段）；**不适用**。

### 4.1 分区与更新方案

| Valve 的做法 | 用在 swanbox 上 | PSL |
|---|---|---|
| UFS 三个 LUN 各一张 GPT，**4096 字节逻辑扇区**。LUN0：esp、efi-A/B、rootfs-A/B（各 10 GiB；A 是 btrfs，B 全零只是预留）、var-A/B（各 256 MiB ext4）、home（100 MiB ext4）。LUN1/LUN2：平台固件和 U-Boot 的 A/B | 分区表不适用：PICO 的 GPT 归 Android 和 ABL 管，PSL 不改。4K 扇区适用：PICO 也是高通 UFS | 已采用（改编）：同样的结构放进 super 的逻辑分区，psl_root0/1 对应 rootfs-A/B，psl_var0/1 对应 var-A/B，psl_home 对应 home，psl_meta 相当于 ESP 上的启动状态。名字不带 `_a/_b`，否则 Virtual A/B 的 OTA 会改名或删除。**本次采用**：PSL 自己的 ext4 一律用 4 KiB 块，并新增 4K 扇区场景 T17 |
| 只读根：btrfs 根作为 RAUC 的 raw 槽整体写入；可写状态放在 var（含 /etc overlay 的上层）和共用的 home | 结构适用。原厂 GKI 没有 BTRFS 和 SQUASHFS，只有 EROFS（仅 lz4） | 已采用：erofs 只读根（`psl.root_mode=ro`，dm 映射也只读）+ var + /etc overlay，T8 验证；开发版默认仍是可写 ext4 |
| pacman 本地库在 `/usr/lib/holo/pacmandb`，随根整体替换，不受 /var 影响 | 适用 | 已采用：`/usr/lib/psl/pacman` |
| 第二个槽只预留、第一次更新时才写入。RAUC：`bootloader=custom`、`activate-installed=false`、raw 槽、desync/casync 增量；安装后重建另一槽的 var 并从当前 var 同步；/etc 的改动只保留白名单里的（`atomic-update-keep.conf`） | 思路适用。RAUC 的更新包是 SquashFS，原厂内核没有 | 以后（A6）：名字已经预留（psl_root1、psl_var1）。A6 用 erofs + dm-verity + 自己的后端：先写另一槽并校验，再改 psl_meta 里的启动目标（照 `activate-installed=false`）；desync 的 caibx 增量不依赖 RAUC，可以单独用；同步 var 时按白名单过滤 /etc 上层；每个槽的 roothash 放进 psl_meta |
| 启动计数：steamos-bootconf 记录 boot-attempts 和 image-invalid，RAUC 后端据此切到另一槽。steamos-boot.service 用 `After=` + `Requisite=graphical.target` + `RefuseManualStart=`，目标真的 active 才登记成功 | 适用。计数只能放在 initramfs 里做，ABL 改不了 | 已采用：psl_meta 的 ATTEMPTS/NEXT_BOOT，连续 3 次失败就回 Android。**本次采用**：psl-boot-success 加 `Requisite=multi-user.target` 和 `RefuseManualStart=yes`。只有 `After=` 时，目标没起来也会清零计数 |
| 恢复出厂：ESP 上放请求文件，initrd 用 mke2fs 重建 var-A/B 和 home、清 U-Boot 环境；首次启动和恢复出厂后，steamos-create-homedir 给 UID 1000 补建家目录 | 适用 | 已采用（改编）：`psl.factory_reset` 和 `psl-factory-reset` 只清 super 里的 psl_*，绝不按卷标找盘。清的是内容，不重建文件系统，因为 ramdisk 里没有完整的 mke2fs。**本次采用**：psl-create-homedir。psl_home 是空的或刚重置过时，首次启动会补建 /home/psl；以前 SSH 登录会落在 `/` |
| offload：把 /var/log、coredump、pacman 缓存等 bind 到共用的 home（var 只有 256 MiB） | 适用 | 以后（A6，§10 已列） |
| 内核、initrd、DTB 和 U-Boot 的载荷都放在 rootfs 槽的 /boot，随槽一起更新和回退 | 不适用：内核在 boot，PSL 在 init_boot，只有 Android OTA 会换它们 | 以后（A6）：init_boot 里的 PSL 只保留稳定的“装载器”（映射分区、计数、选槽、回退和救援）；会随版本变的部分（模块列表、固件目录等）放进根，跟着槽回退。`psl.dlkm=rootfs` 已经朝这个方向 |
| 用 QDL/EDL 按 LUN 整机重刷的恢复包 | 思路适用 | 以后（阶段 0）：上真机之前要有脚本化的安装和还原，先保存原厂 init_boot、vbmeta 及其哈希 |

### 4.2 启动链与 initramfs

| Valve 的做法 | 用在 swanbox 上 | PSL |
|---|---|---|
| 高通固件 → U-Boot（A/B）→ /boot 里的 Image 和 uImage 格式的 initrd（未压缩 CPIO + zstd CPIO）；DTB 用软链接选板型；cmdline 全部由 U-Boot 给（`loglevel=3 rd.log=console rd.log=file`，以及 `steamos.efi=`、`rauc.slot`） | 不适用：PICO 是 ABL + boot image v4 + AVB | 已采用（改编）：PSL ramdisk 合并进 init_boot，原来的 /init 改名为 /init.android，vendor_boot 不动。不改 cmdline，参数走 psl-init.conf < bootconfig < cmdline |
| Arch mkinitcpio：钩子 `base udev modconf keymap block filesystems fsck`，再加 `blockdev_ro partsets initrd_shell factory_reset etc_overlay deckard_fw`。initrd 里跑 udev（依赖 devtmpfs）；启动必需的驱动都内建，initrd 几乎不带模块 | 结构适用；mkinitcpio 本身在原厂内核上用不了（§8.5） | 已采用：同样的阶段划分和约定，用静态 busybox。没有 devtmpfs 时用 `mdev -d -s`。模块按原厂的三个阶段加载，驱动内建要等阶段 C |
| partsets：按 `steamos.efi=` 读本槽 efi 分区里的分区集合（self/other/A/B），生成 `/dev/disk/by-partsets/…` | 部分适用 | 已采用（改编）：本槽由 `androidboot.slot_suffix` 决定；Android 的分区用 `lp:`（一律只读），PSL 的分区用 `lpx:` 精确名。以后（A6）：self/other 的槽表放进 psl_meta |
| blockdev_ro：把 sdb/sdc/sdd 整盘设为只读 | 适用 | 已采用（改编）：按分区锁，回 Android 前全部恢复 |
| initrd_shell + auto_reboot：失败时起 adbd（FunctionFS），在 VR 控制台和串口上开 shell，打印失败原因和 init.log；20 秒无人接手就重启 | 适用。回 Android 比重启安全 | 已采用：倒计时结束后回 Android；控制台是 ttynull 时不等输入；用 USB NCM telnet（ALARM 没有 Linux 版 adbd）。**本次采用**：telnet 登录后先显示进 shell 的原因、日志最后 30 行和操作提示。真机的控制台是 ttynull，这是唯一能交互的通道 |
| fsck、etc_overlay（`index=off,metacopy=off`）、factory_reset | 适用 | 已采用。fsck 更严格：`-p` 修不了时再跑 `-f -y`，只用于 Linux 自己的分区 |
| deckard_fw：只在构建期起作用，把内建驱动 probe 时要用的固件（qupv3fw.elf、功放参数等）放进 initrd。cfg80211 是内建的，所以 regulatory.db 也放进 initrd | 思路适用 | 已采用（改编）：先建固件软链接目录、写入 `firmware_class.path`，再加载模块阶段 2/3；regulatory.db 放进 initramfs |
| initrd 日志写 /run/initramfs/init.log，由 steamos-initrd-log-import 导入 journal；steamos-dump-info 把系统信息写进 kmsg | 适用 | 已采用：psl-initramfs-log、psl-dump-info、pmsg、psl_meta/logs |
| VR 控制台（DRM client vrconsole + VT） | 适用，但前提多 | 以后（A5）：需要 A1 内核开 VT/fbdev 或自己写一个 DRM client，还要 A4 的 Vivian 先跑起来 |
| initrd 里没用 dm-verity：内核有，post-install 也拷了 roothash，但 initrd 不读它 | — | 以后（A6）：由 psl-tool 加载 verity 表 |

### 4.3 内核配置与低延迟

| 项 | Steam Frame（6.18） | PICO 原厂 GKI（6.12.58） | PSL |
|---|---|---|---|
| 抢占 | `PREEMPT=y`，不是 RT | `PREEMPT=y`，不是 RT | 继承原厂 |
| 时钟 | `HZ=1000`、`NO_HZ_IDLE`、`HIGH_RES_TIMERS` | `HZ=250`、`NO_HZ_IDLE`、`HIGH_RES_TIMERS` | 只能用 250：原厂模块按 250 编译，A1 同版本重编也不能改。高精度定时器照样可用 |
| 默认调频 | 编译期是 performance，运行时由 steamos-scheduler 设置（取值不在证据里） | 编译期是 schedutil；但设备树 bootargs 带 `cpufreq.default_governor=performance`，要靠 Android 用户态改回来 | 已采用：开机就设成 schedutil。Linux 下没有 Android 的温控 HAL，不能一直跑最高频 |
| sched_ext | `SCHED_CLASS_EXT=y`，装了 scx-scheds（含 LAVD），由 steamos-scheduler 选择 | 也有 `SCHED_CLASS_EXT=y`；但 vendor 调度模块 WALT 一定会加载（ufs-qcom 依赖 sched-walt），它对 scx 的启停有专门处理 | 以后（A5）：先在真机上验证 WALT 在的时候 scx 能不能启用 |
| uclamp | 没有 `UCLAMP_TASK` | 有 `UCLAMP_TASK`：默认每个 RT 任务都把频率拉满；原厂 `/vendor/bin/init.kernel.post_boot-*.sh` 都把它写成 0 | **本次采用**：`kernel.sched_util_clamp_min_rt_default = 0`，照原厂做 |
| 调度参数 | steamos-cfs-debugfs-tunings 开机往 sched debugfs 写参数（脚本内容不在证据里） | Android 的 post_boot 脚本写 WALT、core_ctl 等参数 | 以后（A5）：能测合成器帧时间以后再定。阶段 A 不写 WALT 参数，也就是用模块默认值 |
| CPU 分区 | system.conf `CPUAffinity=1-4`，user.conf `0-4`，游戏用 0xf8（CPU3-7）；不用 isolcpus/nohz_full | 设备树是 6+2：cluster0 是 CPU0-5，cluster1 是 CPU6-7；bootargs 里有 `irqaffinity=0-1`、`rcu_nocbs=0-7` | 以后（A5）：按 PICO 的拓扑重新设计并实测。Valve 线程脚本的 0x0f 和应用的 0xf8 在 CPU3 上重叠，要避免 |
| 内核线程优先级 | steamvr-set-kernel-thread-priorities：soundwire/Iris/SPI 设 RR 80，GPU ring 和 CRTC 设 RR 99，atomic worker 设 RR 88，MSM/DSI 工作队列设 90。报告指出脚本把 ring1 误用成了 RING0PID | — | 以后（A4/A5）：按真机上的线程名写一个自己的 oneshot 服务，找不到目标就记日志，设完读回校验 |
| 合成器和运行时 | 单元里没有 RT 设置，装了 rtkit；Turnip 设了 preempt | — | 以后（A5）：用 rtkit，或在单元里写 `CPUScheduling*`，配合显式的 uclamp_min |
| zram | holo-zram-swap + zram-generator；内核 `ZRAM=y`，ZSWAP 默认开 | zram 是 vendor 模块，没有 ZSWAP | 已采用（改编）：psl-zram 直接写 sysfs（§5.3） |
| devtmpfs 等 | 有 `DEVTMPFS`、`FHANDLE`、`USER_NS` | 都没有 | 已有变通（§7、§8.8）；A1 打开 DEVTMPFS 后可以去掉 |
| 怎么验收 | 报告要求按实测的延迟分布、故障恢复和持续负载来验收 | — | 以后：上真机先用 trace-cmd 测基线，比较 schedutil 和 performance、uclamp 改前改后的差别 |

### 4.4 高通固件与远程处理器

| Valve 的做法 | 用在 swanbox 上 | PSL |
|---|---|---|
| 全用上游内核驱动：Q6V5 PAS remoteproc、GLINK、QRTR、内核里的 PD mapper（`QCOM_PD_MAPPER`）、ath12k（WCN7850，经 MHI/QRTR_MHI）、hci_qca 蓝牙、MSM DRM。固件以未压缩文件放在 /usr/lib/firmware，用 Valve 自建的 linux-firmware-deckard（约 45 MiB），随 rootfs 槽更新。内核按路径直接加载，不需要用户态的 QMI 守护进程：没有 qrtr-ns、pd-mapper、tqftpserv、rmtfs、cnss-daemon（Frame 没有 modem，也没开 QRTR_SMD） | 原厂 GKI 用的是 vendor 模块（下游的 qca_cld3/cnss2、vendor 的 remoteproc/PIL），固件在原厂的 vendor、modem、soccp 分区里 | 已采用（改编）：只读挂载原厂分区，按原厂 ueventd 的目录顺序建固件软链接目录并写入 `firmware_class.path`；固件随 Android 槽更新，PSL 不用维护。remoteproc-start 照原厂 start_subsys 启动 soccp 和 adsp（充电模式不起 adsp）。不装 linux-firmware |
| QRTR 名字服务和 PD mapper 都在内核里 | 部分适用。原厂模块里也有内核 qrtr 和 qcom_pd_mapper，但 Android 仍然启动用户态的 vendor.pd_mapper；PICO 还有经 qrtr_smd 走的 DSP 侧 QMI，Frame 没有，所以证明不了“只靠内核就够” | 以后（阶段 3）：上机先试不跑任何守护进程，缺什么再补开源的 qrtr 或 tqftpserv（tqftpserv 按 /vendor/rfs 的映射只读提供文件）。cnss-daemon 是 WLAN 最大的未知；如果 A1 或阶段 C 换成上游驱动（ath12k），可以像 Valve 一样不需要它 |
| devcoredump：udev 规则把驱动和固件的崩溃转储交给 log-submitter | 适用 | 以后（建议的小改动）：udev 规则 + systemd-run，把转储压缩后存到 /var/lib/psl/devcoredump，只留最近 3 个 |
| 每台设备的 MAC 和校准数据从 EEPROM 读出后写入（Wi-Fi/蓝牙 MAC、功放参数） | 适用；PICO 的这些数据在 persist | 已采用：persist/factory 只读挂载，固件里的 wlan_mac.bin 软链接能解析。**本次采用**：WLAN 的 .link 补回 `MACAddressPolicy=persistent`；PSL 的 .link 盖掉了 systemd 99-default.link 里的这一项。以后（阶段 3）：蓝牙 MAC、功放参数 |
| 音频：LPASS I2S + MAX98390，按 EEPROM 选功放参数，关键步骤失败就静音退出 | 思路适用 | 以后（阶段 3）：扬声器保护参数生效之前不打开扬声器通路 |
| GPU 固件（a750_*）放在通用固件目录 | — | 已就绪：vendor/firmware 是固件目录的第一项。以后（A5）：msm_drm 要等 copro 模块能加载以后 |
| 子系统故障恢复：iris-driver-rebind 重新绑定驱动，dsp_service 设 `Restart=always` | 适用 | 以后（阶段 3）：先确认原厂 remoteproc 的 recovery/coredump 默认值 |
| 充电由用户态守护 deckard_charge_daemon 管（`WatchdogSec=60s`）；USB-C 由 PMIC 直接驱动，不走 pmic-glink | PICO 的电池和 USB-C 很可能依赖 ADSP（pmic-glink） | 已采用：psl-remoteproc 尽早启动 adsp。以后（阶段 3）：在真机上确认 Linux 下谁管充电、读数是否可信，再加低电量保护 |

### 4.5 虚拟机启动测试方法（`vm/BOOT_TEST_ZH.md`）

注意：这个虚拟机是 SteamFrameOS 研究者自己搭的，不是 Valve 的测试流程。

| 研究虚拟机的做法 | PSL |
|---|---|
| 宿主上的 QEMU 11.1.2 + HVF，4 vCPU、4 GiB。被测的是原装 rootfs（btrfs）+ Ubuntu 通用内核 6.8 + 重新生成的 initrd；手工 ssh 进去跑 verify-guest.sh | PSL 测的是自己的完整启动链：按真机顺序拼接 vendor ramdisk、PSL ramdisk 和 bootconfig，用配置对齐原厂的 6.12.58 测试内核，17 个全自动场景逐条用正则判定；QEMU 在容器里用 TCG 跑，每轮约 9 分钟。以后（A1）：可以加一个可选的宿主 HVF 跑法，TCG 仍作基准（2026-12-12 起已是默认：Mac 上原生 QEMU + HVF，`PSL_QEMU_ACCEL=tcg` 仍可选，27 个场景约 15 分钟，见 §14.3。） |
| **按 4096 字节逻辑扇区挂盘**（`logical_block_size=4096`） | **本次采用**：T17 覆盖 4K 扇区的 GPT、super 元数据、psl-tool 建 dm、4 KiB 块 ext4 的 psl_meta，以及干净交接。同时 PSL 自己的 ext4 改成 4 KiB 块：小文件系统默认是 1 KiB 块，而 1 KiB 块的 ext4 在 4K 扇区的设备上挂不上（真机用的 psl_var/psl_home/psl_meta 也必须 `mkfs.ext4 -b 4096`） |
| qcow2 写入层叠在原始镜像上，状态跨启动保留 | 已采用一半：每块盘都用 `snapshot=on`，每个场景从同样的初始状态开始。以后：加持久写入层，做冷启动复测（psl_meta 计数跨启动、`journalctl -b -1` 可读） |
| QMP 控制通道和虚拟电源键（`system_powerdown`） | 以后：加 `-qmp`，测按电源键后的有序关机（测试内核有 gpio-keys 电源键） |
| 串口接到 socket 字符设备并写 logfile，随时可以接入 | 以后：用“看到提示再输入”替换现在按时间喂输入的 FIFO |
| ssh 验证通道（专用密钥，只绑本机端口） | 以后：加一个带 user 网络的 ssh 端到端场景（用一次性密钥） |
| 用 `systemd.mask=` 屏蔽真机专用的单元（home.mount、zram 等），另建 vm-lab.target | PSL 更严格：启动真实的默认目标，不屏蔽任何单元，硬件相关的单元靠 sysfs 条件自己跳过，并要求 0 个失败单元 |
| 写明 VM 结果不代表什么；记录 QEMU、内核、systemd 的版本和输入的哈希 | 前者已采用（§8.9、§10）。以后：在 qemu-all.log 开头记录 QEMU 版本和内核/ramdisk 的哈希 |
| 先看设备内核能不能直接在 virt 上跑（Frame 的内核不行：没有 PL011 和 VIRTIO_BLK） | 以后（仅本地实验）：试原厂 GKI 能不能在 virt 上进到 PSL 的 /init |

### 4.6 其它

| Valve 的做法 | 用在 swanbox 上 | PSL |
|---|---|---|
| 设备服务彼此分开，由 systemd 管生命周期：风扇守护（`OOMScoreAdjust=-1000`、自动重启）、FPGA 上下电（`Conflicts=suspend.target` + 恢复单元）、DSP 服务 `Restart=always` | 适用 | 已采用：psl-hardware.target、psl-thermal-guard（`OOMScoreAdjust=-1000`）。以后：A4 的 psl-bootsrv.service 照 deckard-fpga 写；thermal-guard 加 `WatchdogSec`（建议的小改动） |
| 硬件服务的条件写在 /dev 或设备单元上（`ConditionPathExists=/dev/adsp`、`SYSTEMD_WANTS`） | 不适用：原厂内核上设备单元不会 active | 已采用相反的约定：只用 sysfs 做条件（写在 psl-hardware.target 里） |
| 风扇守护每个周期往 CSV 写遥测（各处温度、功率轨、转速） | 适用 | 以后（建议的小改动）：thermal-guard 每 30 秒往 journal 写一行各类区域的最高温度，供真机调阈值 |
| steamos-systemreport 一键收集；os-release 里有构建号 | 适用 | 以后（建议的小改动）：psl-report；/usr/lib/psl/build-info（只放确定性字段，保持可复现） |
| avahi 在所有接口上提供 mDNS | 适用 | 以后（建议的小改动）：给 wlan 和有线的 .network 打开 `MulticastDNS`，现在只有 usb0 开了 |
| 自动挂载只限 SD 卡，绝不挂另一个系统槽 | 适用 | 已采用：PSL 不装任何自动挂载，blockdev_ro 锁住其它分区 |
| 电源键交给会话守护；挂起与恢复；LED；充电和低电量；音频；输入设备权限（uaccess，部分设成 0666）；XR 会话（gamescope 和 SteamVR 互相绑定）；AppArmor/firewalld；设备定制打成 pacman 包 | 多数适用于后续阶段 | 以后：A4/A5/A6/阶段 3。不学 0666 和把 EEPROM 设成所有人可写（99-eeprom.rules） |

### 4.7 本次采用的小改动（都已测试，见 §8）

1. **4K 扇区**：新增 T17；PSL 自己的 ext4 一律用 4 KiB 块。
2. **启动成功登记**：psl-boot-success 加 `Requisite=multi-user.target` 和 `RefuseManualStart=yes`（参照 steamos-boot.service）。
3. **补建家目录**：psl-create-homedir.service，用 mkhomedir_helper 按 /etc/skel 建立，权限 700（参照 steamos-create-homedir）。QEMU T1/T8 都要求 `/home/psl` 存在、属主是 psl。
4. **WLAN 的 MAC 策略**：`80-psl-keep-wlan-name.link` 补回 `MACAddressPolicy=persistent`。
5. **RT 任务不默认拉满频率**：`-kernel.sched_util_clamp_min_rt_default = 0`（来自内核配置对比，照原厂的 post_boot 脚本）。
6. **telnet 救援 shell 的提示**：显示原因、日志尾和操作说明（参照 SteamOS initrd_shell 的救援控制台）；ash 单元测试覆盖横幅、正常结束和断线（SIGHUP）三种情况。

上面标“建议的小改动”的几项，本次没有做：遥测、看门狗、psl-report、build-info、Wi-Fi mDNS、devcoredump。它们不影响阶段 A 的启动链，留给上真机前后再加（§10）。

## 5. A3：Arch Linux ARM rootfs

### 5.1 信任链与可复现

1. `fetch-bootstrap.sh` 下载 `ArchLinuxARM-aarch64-latest.tar.gz`，在 Debian 容器里用 GPG 校验，**要求签名密钥指纹为** `68B3537F39A313B3E574D06777193F152BDBE6A6`，再校验 md5，sha256 写进 `bootstrap.lock`。官方只提供 "latest"，tarball 变了就报错，要显式 `--relock`。
2. tarball 只当**宿主环境**（pacman 和 `archlinuxarm-keyring`）。
3. `--relock`：刷新 core/extra/alarm 同步数据库，`pacman -Sp` 解析闭包，下载到 `cache/pkg`，把版本、文件名、sha256 和三个数据库的 sha256 写进 `packages.lock`。
4. 默认构建：核对数据库和包的 sha256 → 用锁定的数据库 `pacman --root --dbpath /usr/lib/psl/pacman` 安装（`SigLevel=Required`、`LocalFileSigLevel=Required`）→ 比对“已安装集合 == 锁文件”。
5. 规范化：`SOURCE_DATE_EPOCH` = 锁定包里最新的 BUILDDATE；清掉日志/缓存/同步库、密钥环、SSH 主机密钥、random-seed、ldconfig aux-cache、java-cacerts.jks；machine-id 置空；INSTALLDATE、shadow lastchg、所有 mtime 统一；`mkfs.ext4 -d` 固定 UUID/hash_seed/`E2FSPROGS_FAKE_TIME`；erofs 用新 rootfs 自己的 `mkfs.erofs -zlz4hc -T -U`（在 chroot 里跑，旧的引导环境没有 erofs-utils）。
6. 结果：两次构建 ext4 和 erofs 的 sha256 都相同；erofs 与 ext4 逐文件一致（§8）。

**限制**：ALARM 没有快照服务，复现依赖保留 `cache/pkg` + `cache/rootfs-lock-db`（建议作为 release 附件或自建存档）。

### 5.2 包

见 `rootfs/packages.txt`（含每个“刻意不装”的理由）。要点：不装内核包；wpa_supplicant 而不是 iwd；`iptables-legacy`（原厂没有 NF_TABLES）；去掉 lvm2（只需要 device-mapper 的 dmsetup）、i2c-tools（没有 I2C_CHARDEV）、man-db（连带 perl，~92 MiB）、zram-generator（见下）；加了 tmux/tcpdump/rsync/trace-cmd。基础部分 177 个包、约 770 MiB；加上图形会话和 libhybris（§13）之后一共 258 个包、约 1.2 GiB；erofs 约 390 MiB。

### 5.3 系统配置与 PSL 单元（overlay/）

- 用户：`psl`（wheel，口令锁定），root 锁定；SSH 只允许公钥，公钥可放 `/etc/ssh/authorized_keys.d/<用户>`（换新的或重置过的 psl_home 也能登录；构建时 `rootfs/authorized_keys.local`）。开发镜像：wheel 免密 sudo、串口 root 自动登录（`PSL_DEV_AUTOLOGIN=0` 关闭）。**注意：开发镜像里 USB ACM 串口（ttyGS0）也是自动登录。**
- 默认目标 multi-user；休眠/挂起目标和 systemd-backlight 屏蔽；logind 短按电源键关机；PID 1 崩溃重启；停止超时 20 秒。
- journald：持久化、总量 200 MiB、30 秒落盘、notice 以上转发 kmsg。
- 原厂内核上必然失败的单元已屏蔽：systemd 262 的 socket 式 coredumpd（6.12 不支持）及其注册单元；binfmt_misc 的 automount（没有 autofs）改为直接挂载。core 文件改为直接写到 `/var/lib/psl/cores`（所有用户可写、sticky、两周清理；原厂 usermode helper 全禁，管道式 core_pattern 不生效）。
- sysctl：`kernel.unprivileged_bpf_disabled=2`（原厂靠 SELinux 策略挡，PSL 没有策略）、`kernel.printk_devkmsg=on`、`kernel.sched_util_clamp_min_rt_default=0`（原厂内核有 UCLAMP，默认每个 RT 任务都把频率拉满；原厂 vendor 的 post_boot 脚本同样写 0）。
- **不依赖 systemd 的设备单元**（原厂没有 devtmpfs 时它们不会出现，见 §8 的二分结果）。drop-in 只能加依赖、删不掉（`BindsTo=` 空赋值对依赖无效，第一版就栽在这里），所以 `usr/lib/psl/gen-unit-overrides` 在构建时从**软件包自带的** `serial-getty@.service`、`wpa_supplicant-nl80211@.service` 生成 `/etc/systemd/system` 下的完整覆盖版本，只删掉设备依赖那几行（verify 检查与软件包相比只差这几行）；软件包升级时由 pacman hook（`20-psl-unit-overrides.hook`）重新生成，上游格式变了就报错并保留旧文件。PSL 的补充放在 drop-in：getty 在节点不存在时跳过（`ConditionPathExists=/dev/%I`），`serial-getty@ttynull` 屏蔽，ttyGS0 排在 gadget 之后；zram 交换用 `psl-zram.service`（直接写 sysfs、`mkswap`、`swapon`：util-linux 2.42 的 `zramctl` 配置完会等 udev 把设备标成 initialized，而本服务排在 udev 之前，QEMU 里实测 8 秒后失败，见 `logs/qemu-diag-zramctl.log`）；wpa_supplicant 由 `psl-wlan.service`（`Type=exec`，不拖住 multi-user）轮询 `/sys/class/net/wlan0` 后拉起；USB gadget 在 multi-user 时检查 `/sys/class/udc`。A1 开 DEVTMPFS 后这些都可以删掉。
- 网络：networkd（有线/USB DHCP、wlan DHCP、USB NCM 上固定 172.16.42.1 并给主机分地址）、resolved（mDNS：`pico-swan.local`，目前只在 usb0 上）；保持内核给的 wlan 名字，并补回 `MACAddressPolicy=persistent`（PSL 的 .link 盖掉了 systemd 默认 .link 里的这一项，驱动给随机地址时 DHCP 租约会每次启动都变）。
- 首次启动、恢复出厂或换了新的 psl_home 之后，`psl-create-homedir.service` 在允许登录之前给 UID 1000 补建家目录（mkhomedir_helper，/etc/skel，权限 700；参照 SteamOS 的 steamos-create-homedir）。`psl-boot-success` 用 `Requisite=multi-user.target`：目标真的 active 才清零启动计数（参照 steamos-boot.service）。
- PSL 单元：`psl-devnodes`（`mdev -d -s` 守护：先绑定 netlink 再冷扫描，原厂无 devtmpfs）、`psl-initramfs-log` / `psl-log-persist`、`psl-boot-success`、`psl-thermal-guard`、`psl-remoteproc`、`psl-dump-info`、`psl-usb-gadget`（NCM 172.16.42.1 + ACM ttyGS0；initramfs 的 USB 调试留下的 gadget 会整个重建）、`psl-zram`、`psl-wlan`、`psl-hardware.target`；面包屑单元的输出以 notice 级别进 kmsg；温控守护在 CRIT 之后降温会恢复 CPU 和 GPU 限频，关机前在自己的 cgroup 之外（`systemd-run`）布置 15 秒强制关机兜底；工具 `psl-next-boot`、`psl-factory-reset`、`psl-calib-backup`（只读备份 persist/factory 等，**备份只留本地**）。
- 预留挂载点：`/vendor`、`/vendor_dlkm`、`/system_dlkm`、`/odm`、`/android`、`/mnt/vendor/{persist,factory}`。
- `PSL_WITH_STOCK_MODULES=1` 可把原厂模块放进 `/usr/lib/modules/<kver>/android/`，产物因此含专有文件，只能本地用；默认不这么做。

## 6. A2：initramfs

### 6.1 放在哪个镜像里

原厂是 boot 镜像头 v4 + GKI：`boot`（只有内核）、`init_boot`（通用 ramdisk：Android 第一阶段 `/init`）、`vendor_boot`（cmdline、bootconfig、dtb、vendor ramdisk：`/lib/modules` 和 `first_stage_ramdisk/fstab.qcom`）。bootloader 把 **vendor ramdisk 在前、init_boot ramdisk 在后**拼接交给内核。

推荐**替换 init_boot**：新 ramdisk = 原厂 init_boot 内容 + PSL 文件，原 `/init` 改名 `/init.android`。只改一个分区；vendor_boot 原样保留，第一阶段模块照样由 bootloader 拼进来（PSL 产物不含任何专有模块）；回 Android 时把原厂 init 放回 `/init` 再 exec（Magisk 的做法）。

- `out/initramfs/psl-initramfs.cpio.lz4`：纯 PSL（busybox GPL-2.0、e2fsck、psl-tool GPL-2.0、脚本、regulatory.db），**可以公开**；
- `out/local-only/init_boot.psl.img`：头 v4（os_version 16.0.0、patch 2026-11，与原厂一致）+ 未签名 hash footer（与原厂 init_boot 相同的形式）。**含原厂 init，不入库、不上传、没有刷写过**。合并后 5.3 MB，8 MiB 分区放得下。

**注意**：原厂把 init_boot 列为 OTA 分区。Android OTA 会写入新的 init_boot，PSL 随之消失（psl_* 逻辑分区保留），需要用新的原厂 ramdisk 重新生成并刷入。

### 6.2 钩子与启动流程

`/config`（构建时生成）：

```
EARLYHOOKS="psl_devfs initrd_shell psl_select"
HOOKS="psl_modules psl_thermal psl_key psl_vab_guard psl_preflight psl_bootstate psl_partsets psl_root"
LATEHOOKS="etc_overlay"
CLEANUPHOOKS="psl_thermal blockdev_ro psl_handoff"
```

| 阶段/钩子 | 做什么 |
|---|---|
| `/init` | 保存内核给的原始 argv；挂 /proc /sys /run；stderr 写日志、kmsg 不限速；读配置（`/etc/psl-init.conf` < bootconfig < cmdline） |
| early `psl_devfs` | 有 devtmpfs 就挂；没有（原厂）→ tmpfs + 手工 console/null/kmsg + **`mdev -d -s`**（原厂也没有 `UEVENT_HELPER`，只能用 netlink 守护进程；先绑定再冷扫描，中间出现的设备不会漏） |
| early `initrd_shell` | 替换 `launch_interactive_shell`（倒计时、USB telnet、ttynull 时不等待）。`/dev/console` 取 `/proc/consoles` 里带 C 标志的一行，名字带序号（`ttynull0`）——第一版拿 `ttynull` 比较，永远不相等，T16 抓到的 |
| early `psl_select` | `psl.boot=android|shell`；**`androidboot.mode` 不是 normal（充电、FFBM）或闹钟开机 → 交给 Android**（什么都还没加载） |
| `psl_modules` | 模块阶段 1（vendor_boot ramdisk 的 `modules.load`）；再提前加载 `qcom_dynamic_ramoops`（有了它才有 /dev/pmsg0）、`qcom-pon`/`pm8941-pwrkey`/`reboot-mode`（音量-）；调频改 schedutil |
| `psl_thermal` | initramfs 期间的温度看门狗（超过 95 °C 立即关机），交接或回 Android 前停掉 |
| `psl_key` | 2 秒窗口内按住音量-或音量+ → 回 Android（音量+ 是 gpio-keys，音量- 是 PMIC resin）。**开机瞬间按住会被 ABL 当成 fastboot/recovery 组合键，要在 logo 之后按** |
| `psl_vab_guard` | misc 里 AOSP 的 Virtual A/B 消息（偏移 32 KiB）是 snapshotted/merging → 回 Android（PSL 复现不了 snapuserd）。super 里的 `*-cow` 分区**只记日志**：合并完成后 libsnapshot 只把 misc 改回 NONE、不改写 LP 元数据，它们会一直留到下一次 OTA，拿它当信号会在每次 OTA 之后永远挡住 Linux |
| `psl_preflight` | 候选都是 `lpx:`/`lp:`/`part:` 且一个都不存在 → 在阶段 2/3 之前就回退 |
| `psl_bootstate` | 挂 `psl_meta`（同样先确认不是 Android 的分区；只能只读挂上时当作没有）：`BOOT_COUNT`+1；一次性 `NEXT_BOOT`；`ATTEMPTS` 达到上限就回 Android 一次并清零，否则 +1。每次写入都检查：清不掉的 `NEXT_BOOT` 不执行、清不掉的计数不按它回 Android（否则会每次都回）；数字先校验 |
| `psl_partsets` | 只读映射/挂载 system_dlkm、vendor_dlkm、vendor；按原厂 fstab 把 modem、bluetooth、soccp、dsp、vm-bootsys 先块层上锁再只读挂到 vendor 下；只读挂 persist/factory；按原厂 ueventd 顺序建固件搜索目录并设置 `firmware_class.path`；**然后**加载阶段 2（system_dlkm）、3（vendor_dlkm） |
| `psl_root` | 按候选找根（两种模式都先确认不是 Android 的分区；rw 时先 e2fsck，`-p` 修不了就再跑一次 `-f -y`）；只读模式下 dm 映射也只读 |
| late `etc_overlay` | var/home/`/etc` overlay、首次填充 var、恢复出厂 |
| cleanup `psl_thermal` | 停看门狗 |
| cleanup `blockdev_ro` | 最后一刻锁分区（在 preswitch 断点之后），全部记录在案；`psl.rw_parts` 的通配符不会先按 `/` 展开 |
| cleanup `psl_handoff` | 写 `/run/psl/state`、内核关键配置；把 vendor（rbind）、dlkm、persist/factory 交给新根；停 mdev/telnetd；保存日志（pmsg + psl_meta/logs） |
| `/init` | `mount --move` /dev /run /proc /sys → `switch_root /new_root /usr/lib/systemd/systemd` |

### 6.3 配置参数

都在 `/etc/psl-init.conf`（编进 ramdisk），也可以在 bootconfig 或 cmdline 用 `psl.<名字>=值` 覆盖（`-` 和 `_` 等价）；cmdline 里的列表用双引号（`psl.modules_defer="copro_reset copro_boot"`）。数值参数不是非负整数时警告并用默认值——PID 1 的 shell 遇到 `$((…))` 语法错误会直接退出，原厂 `PANIC_TIMEOUT=-1` 下就是无限重启。**默认值不需要改 cmdline**（cmdline 在 vendor_boot 里）。完整列表和注释见 `initramfs/src/psl-init.conf`，主要的：

| 参数 | 默认 | 说明 |
|---|---|---|
| `psl.root` | `lpx:psl_root0,part:linux` | 候选：`lpx:`（PSL 分区精确名）、`lp:`（Android 分区，带槽后缀）、`part:`、`label:`、`uuid:`、`dev:`、`file:PATH@SPEC`。U 盘和镜像文件要显式配置 |
| `psl.root_mode` | `rw` | `ro`：只读根 + var + `/etc` overlay |
| `psl.var` / `psl.home` / `psl.meta` | `lpx:psl_var0` / `lpx:psl_home` / `lpx:psl_meta` | 不存在就不用 |
| `psl.max_attempts` | 3 | 连续失败多少次回 Android 一次 |
| `psl.fallback` / `psl.fallback_timeout` | `auto` / 10 | 回退动作和倒计时 |
| `psl.android_key` / `psl.key_window` | `114 115` / 2 | 回 Android 的按键 |
| `psl.modules_defer` | `copro_reset copro_boot` | 暂缓的模块（依赖它们的自动跳过） |
| `psl.blockdev_ro` / `psl.rw_parts` | 1 / 空 | 块层只读锁及额外放行的分区名 |
| `psl.fsck` | `auto` | `auto`/`force`：e2fsck `-p`（force 加 `-f`），修不了再 `-f -y`（只用于已确认属于 Linux 的分区）；`preen`：只做 `-p`；`skip` |
| `psl.allow_android_host` | 0 | 允许可写使用 Android 分区（只给测试） |
| `psl.usb_debug` | 0 | NCM + telnetd |
| `psl.cpu_governor` | schedutil | |
| `psl.init_thermal_max` | 95 | initramfs 期间的温度上限 |

### 6.4 模块加载（对应原厂行为）

原厂顺序：第一阶段 init 按 vendor ramdisk 的 `modules.load`；`system_dlkm_modprobe.sh` 加载 system_dlkm 全部（过滤 `system_dlkm.modules.blocklist`）；`vendor_modprobe.sh` 加载 vendor_dlkm 的 `modules.load`（去重，过滤 blocklist）。PSL 的三个阶段相同；`modules.dep` 里的 Android 绝对路径一律按文件名解析；依赖优先递归（busybox sh 的变量是全局的，递归必须 `local`——干跑抓到过这个 bug）；softdep 指向不存在的模块只记录；单个失败不终止启动。

暂缓：`copro_reset`/`copro_boot` 会跑 Vivian 的上电时序然后等原厂 `bootsrv`（A4 之前不在 Linux 里），所以默认不加载（ROADMAP：不自行驱动 Vivian 上电）。依赖它们的 `copro_ramdump`、`copro_vtty`、`msm_drm` 自动跳过（干跑验证：只有这 3 个）。

### 6.5 根文件系统放在哪里

| 候选 | 状态 |
|---|---|
| **super 里的逻辑分区 `psl_root0`**（`lpx:`，default 组，名字不带槽后缀） | 推荐。用 fastbootd 的 `create-logical-partition` 建，不动 GPT。super 剩余空间要在真机上 `lpdump`；镜像最好按最小尺寸做、上机后再扩（`ROOTFS_SIZE=4G` 会占 4 GiB） |
| 独立 GPT 分区（`part:linux`） | 要改分区表，不推荐 |
| userdata 里的镜像文件 | **不可行也不允许**：FBE + 元数据加密（硬件封装密钥），Linux 读不了；PSL 默认拒绝可写挂载任何 Android 分区（原厂 `fstab.qcom` 列出的分区 + 固定名单） |
| U 盘（`label:`） | 要阶段 3 的 USB 驱动、Type-C 能切 host、供电够；显式配置 |

### 6.6 psl-tool

静态 C（`initramfs/src/psl-tool.c`），独立实现 AOSP liblp 的元数据格式：
- `lplist`、`lpmap <super> <slot> <名字>`（Android 分区：先 `名字_<slot>`，**一律只读**）、`lpmapx <super> <slot> <名字>`（PSL 分区：精确名，按 LP 只读属性；和 `lpmap`、fs_mgr 一样读当前槽的元数据）、拒绝 DISABLED 分区；DM ioctl 建 dm-linear，自己在 `/dev/mapper/` 建节点；
- 读元数据时与 liblp 相同：校验几何区、元数据头（v10.0/10.1 为 128 字节，Virtual A/B 设备的 v10.2 为 256 字节）和表的 **SHA-256**，主副本不过就用备份；分区的 extent 下标、组下标越界一律拒绝；
- 可写映射前再检查每个 extent 都在 super 之内、且不与同一张表里任何其它分区重叠；
- 整张 dm 表在用户态建好、检查完才 `DM_DEV_CREATE`，之后任何一步失败都删掉刚建的设备（留下的空设备会占住名字，原厂第一阶段 init 建同名设备时会 FATAL）；
- `vabstatus <misc>`：读 AOSP `misc_virtual_ab_message`（偏移 32 KiB，magic `0x56740AB0`）；
- `dmremove`、`reboot [bootloader|recovery]`、`keyheld <键码>`、`selftest`（FIPS 180-2 的 SHA-256 测试向量，构建时运行）。
- 用 AOSP `lpmake` 生成的 super 交叉验证过 `lplist` 与 `lpdump` 一致；单元测试见 §8.3。限制：不支持 retrofit super；原厂没有 dm-zero（所以 PICO 的 super 不可能有 zero extent，Android 自己也映射不了）。

### 6.7 回到 Android

- `boot_android`：写日志（pmsg + psl_meta）→ **恢复所有块层只读锁**（BLKROSET 会一直保留到重启；先整盘后分区；解不开就设 `NEXT_BOOT=android` 重启）→ `cleanup_for_android` → `mv /init.android /init` → 用内核给的原始 argv exec。
- `cleanup_for_android` 的目标是“和内核刚启动时一样”，因为原厂第一阶段 init 有两处会 FATAL 重启进 bootloader：SwitchRoot 会把 `/` 以外的所有挂载 MS_MOVE 进 `/system`（原厂 system 里没有 `run` 目录，移不动就 FATAL）；它会给槽元数据里的**每个**逻辑分区（包括 psl_*）建同名 dm 设备（名字被占用就 FATAL）。所以：先把 PID 1 的 stderr 从 `/run/psl/initramfs.log` 换到内核打开的控制台（**第一版漏了这一步，`/run` 一直卸不掉**）→ 杀掉其它进程 → 从最深处卸载新根和 `/run/psl` 下的一切、解除 loop → 删掉记录过的 dm 映射和任何残留的 dm 设备 → 拆 USB gadget、恢复 `firmware_class.path` 原值（原值为空时写一个 NUL 字节；写 0 字节 sysfs 不会处理）和 printk 设置、删掉临时建的 `/vendor`、`/mnt/vendor` → 除 `/dev`、`/proc` 外全部卸载（卸不掉就 lazy）→ **检查不剩任何挂载和 dm 设备**，否则不交接、直接重启（这次 Linux 尝试已计数，到上限后会在映射任何东西之前就回 Android）→ 最后卸 `/dev`、`/proc`。
- 失败处理 `fail()`：倒计时无人接手、或者根本没法交互（ttynull 又没开 USB 调试）时回 Android；连 Android 也回不去就关机——绝不让调用者无限重试。
- 什么时候走：`psl.boot=android`、充电/FFBM/闹钟模式、按音量键、`NEXT_BOOT=android`、连续失败达到上限、Virtual A/B 未合并、找不到根（倒计时后）。
- **A/B 槽不是退路**：Virtual A/B 下非活动槽的动态分区在合并后是空的，高通 boot control 切槽会改写所有分槽分区的 GPT 属性。PSL 只放在活动槽上；**最后的退路是用 fastboot 刷回原厂 init_boot**（或 `psl.fallback=bootloader` 直接重启进 fastboot）。

### 6.8 没有串口时怎么调试

- 日志同时写 `/dev/kmsg`（前缀 `psl-init:`）和 `/run/psl/initramfs.log`；回退或交接前写进 `/dev/pmsg0`（pstore，需要 `qcom_dynamic_ramoops`，所以提前加载；重启后先出现在 `/sys/fs/pstore/pmsg-ramoops-0`，进入 Linux 后 systemd-pstore 会把它移到 `/var/lib/systemd/pstore/`）和 `psl_meta/logs/boot-N.log`（最近 5 次，回 Android 的那几次也有）。
- 原厂 `/dev/console` 是 ttynull（vendor_boot cmdline 和 GKI 内置 cmdline 的最后一个 `console=` 都是它）：等待输入的 shell 一律跳过；`psl.usb_debug=1` 时改为等 USB telnet（172.16.42.1:23）。telnet 登录后先显示进 shell 的原因、日志最后 30 行和操作提示（参照 SteamOS 救援控制台）。断线时 telnetd 只关 pty，登录脚本会收到 SIGHUP：它用 trap 写结束标记，`/init` 另外按登录进程是否还在判断，不会一直等下去。
- 进入 Linux 后：`psl-usb-gadget`（NCM + ACM 串口）、`psl-dump-info` 写 kmsg、journald 转发到 kmsg。

### 6.9 cmdline / bootconfig

- **必需的修改：无**。
- 可选：串口日志需要改 vendor_boot cmdline 并找到 UART 触点；但 GKI 内置 cmdline 会把 `console=ttynull` 追加在最后，`/dev/console` 仍是 ttynull（printk 会同时输出到所有 `console=`）。

### 6.10 AVB 与解锁（按目前理解）

依据 [`research/reverse-engineering/partitions-avb-notes.md`](../../research/reverse-engineering/partitions-avb-notes.md)（构建副本里是 `work/re/`）：`init_boot`、`vendor_boot` 的 sha256 嵌在顶层 vbmeta（OEM 密钥签名）。锁定状态下一定拒绝启动。解锁后 ABL 显示 `State: Unlocked, ... continue boot`（orange）；稳妥起见同时刷 `--flags 2` 的顶层 vbmeta，或用自己的密钥重做（只能改顶层，ABL 拒绝 flags 非零的 chained vbmeta）。**能不能解锁是最大的未知**（ABL 只见 `oem unlock-token`）。

## 7. 原厂 GKI 内核对 Linux 用户空间的影响

从原厂内核 IKCONFIG（`kernel-test/stock-gki-6.12.58-android16.config`）读出，并在 QEMU 测试内核里逐项复现：

| 配置 | 原厂 | 影响 | PSL 的处理 |
|---|---|---|---|
| `DEVTMPFS`、`UEVENT_HELPER` | 无 | /dev 节点没人建；不能用 hotplug 助手；**systemd 的 `.device` 单元不会变成 active**（udev 本身正常：规则、标签、数据库都在；二分确认是 devtmpfs，与 FHANDLE 无关），绑定设备单元的服务都会干等 90 秒 | initramfs：tmpfs + `mdev -d -s`；rootfs：`psl-devnodes`（mdev 守护），所有 PSL 单元都不依赖设备单元，getty/wpa_supplicant 用从软件包单元生成的覆盖版本（§5.3）。A1 开 DEVTMPFS 即可恢复 |
| `FHANDLE` | 无 | systemd 262 仍能启动到 multi-user（二分：加回 FHANDLE 不改变设备单元的问题） | — |
| `STATIC_USERMODEHELPER`（路径为空） | 有 | 内核执行不了任何 usermode helper：没有 `request_module` 自动加载、管道式 core_pattern、`orderly_poweroff` | 模块显式加载；core 写文件；温控用户态守护 |
| `PANIC_ON_OOPS`、`PANIC_TIMEOUT=-1` | 有 | 任何 oops 立即重启 | psl_meta 启动计数 |
| `USER_NS`、`PID_NS`、`SYSVIPC`、`POSIX_MQUEUE`、`CGROUP_PIDS` | 无 | podman、nspawn 容器、Flatpak 不可用；没有 pids 控制器，systemd 每启动一个单元记一行 “Failed to read pids.max”（无害） | 不装 |
| `CRYPTO_USER_API_*`、`KEY_DH_OPERATIONS` | 无 | iwd 无法启动 | wpa_supplicant |
| `NF_TABLES` | 无（有 `IP_NF_*`） | nftables、firewalld、networkd IPMasquerade 不可用 | iptables-legacy |
| `BTRFS_FS`、`SQUASHFS` | 无 | SteamOS 式 btrfs 根、RAUC bundle 不行 | ext4/erofs；A6 不用 RAUC |
| `EROFS_FS` | 有，只有 lz4 | — | erofs 镜像用 lz4hc |
| `DM_ZERO` | 无 | super 里不可能有 zero extent | — |
| `HWMON` | 无 | Valve 那种 hwmon 风扇/温控方案用不了 | thermal sysfs |
| `AUTOFS_FS`、`VT` | 无 | automount 单元失败；没有虚拟终端 | binfmt_misc 直接挂载；串口/SSH |
| `CFG80211` | 不在 GKI 里（vendor 模块） | Wi-Fi 栈在阶段 3 才有 | regulatory.db 放进 initramfs |
| `I2C_CHARDEV` | 无 | i2c-tools 没用 | 不装 |
| `BPF_UNPRIV_DEFAULT_OFF` | 无 | 非特权 bpf 默认开 | sysctl 关闭 |
| `NULL_TTY`、`CMDLINE`（`console=ttynull`，`CMDLINE_EXTEND`） | 有 | `/dev/console` 是 ttynull | 不等待控制台输入 |
| `PSTORE_RAM/CONSOLE/PMSG` | 有 | 区域由 vendor 模块 `qcom_dynamic_ramoops` 建 | 提前加载 |
| `CGROUPS`、`MEMCG`、`CPUSETS`、`BPF_SYSCALL`、`SECCOMP`、`EPOLL`、`SIGNALFD`、`TIMERFD`、`INOTIFY_USER`、`OVERLAY_FS`、`PSI` | 有 | systemd 基本要求满足 | — |
| `SECURITY_SELINUX` | 默认 LSM，无策略 | Android 外不加载策略 | QEMU 验证 systemd 正常 |
| `RD_LZ4/GZIP/ZSTD`（无 XZ） | — | initramfs 压缩格式 | lz4 legacy |
| `HZ` | 250（Steam Frame 是 1000） | 调度 tick 和基于 jiffies 的内核超时是 4 ms 粒度；高精度定时器不受影响 | 不能改：原厂模块按 250 编译（A1 同版本重编也一样） |
| `UCLAMP_TASK` | 有 | 默认每个 RT 任务都把 CPU 频率拉满 | sysctl `sched_util_clamp_min_rt_default=0`，与原厂 post_boot 脚本一致 |
| `SCHED_CLASS_EXT` + vendor 调度模块 WALT | 有；WALT 在模块阶段 1 加载（ufs-qcom 依赖 sched-walt） | Android 的 post_boot 调优（WALT、core_ctl 等）Linux 下没人执行，用的是模块默认值 | 阶段 A 不写；A5 用实测决定（§4.3） |

A1 自编内核时（`CONFIG_DEVTMPFS`、`FHANDLE`、`USER_NS` 等）可以去掉上面大部分变通；不改模块 ABI 的选项和会破坏原厂模块 ABI 的选项要分开：前者（例如 DEVTMPFS、FHANDLE）可以在 A1 同版本重编时打开，后者（例如 HZ、UCLAMP_TASK、FUNCTION_TRACER 这类会改常量或结构体布局的）要等不再用原厂模块。

## 8. 验证记录

> 2026-12-11 更新：加入 A6（含遗留项）、§12 的修复和 §13 的集成之后整套重跑（`./run-all.sh`，`logs/run-all.summary`，19:52 结束），全部通过；下面的哈希和项数已是这一轮的。ash 单元测试 31 项，容器验证 80 项，QEMU 27 个场景。Builder VM 后端（2026-12-12 起默认）的复跑结果见 §14。

最后一次完整运行：2026-12-10 18:42–18:56，`./run-all.sh` 一条命令跑完 rootfs 构建两次（比对）→ `verify-rootfs` → `build-initramfs`（含 SHA-256 自检和 ash 单元测试）→ `psl-tool-test` → `make-assets` → `run-tests` → `local-stock-handoff`，总结在 `logs/run-all.summary`；之后又单独构建一次 initramfs 比对哈希（全部在 Docker Desktop arm64 上；日志在 `logs/`）。

### 8.1 rootfs 可复现（A3）

两次独立构建（同一份 `packages.lock`，`logs/rootfs-build-A.log`、`-B.log`），文件树清单（`tree.sha256`）相同，镜像逐位相同（`logs/rootfs-repro.log`）：

| 产物 | sha256 | 说明 |
|---|---|---|
| `psl-rootfs-aarch64.ext4` | `78a4cca7b9fea4f38cd2c59ac45fa6ea4f2a02b81e95693c0bdf47770b8bddcd` | 4 GiB 稀疏，卷标 `pslroot`，固定 UUID `…e301` |
| `psl-rootfs-aarch64.erofs` | `d0a307f4efb730f63b6ed852e8f2f7b7765581a0cf00b6c3aee9f4cd3c9ea9e4` | 614,547,456 字节（erofs 609,730,560 + dm-verity 哈希树，§11.2），lz4hc，卷标 `pslroot-ro`，root hash `c5095514…7101aeb0` |

258 个包（253 个仓库包 + 5 个本地包）、展开约 1.2 GiB；`SOURCE_DATE_EPOCH=1796927701`（锁定包里最新的构建时间）；`stock_modules=0`（不含任何原厂文件）、`dev_autologin=1`（开发镜像）。

### 8.2 rootfs 容器验证

`logs/verify-rootfs.log`：**80 项全部通过**（2026-12-11；比最初多的 18 项是 §12 的回归测试、§11 的槽镜像和更新工具检查、§13 的图形会话和本地包检查）。包括：SHA256SUMS 与 e2fsck；包数量与清单一致、`pacman -Dk`、`pacman -Qkk`（所有包文件完整性，只允许我们改过的 `/etc` 备份文件和规范化的 mtime）；动态链接；pacman 库位置；没有 iwd/lvm2/i2c-tools/man-db/linux-firmware；屏蔽的单元；getty/wpa_supplicant 的覆盖单元与软件包相比只差设备依赖那几行、生成器可重复且遇到格式变化会拒绝；zram 脚本不用 zramctl；PSL 单元与工具；参照 Steam Frame 的小改动（Requisite、补建家目录——实际删掉 /home/psl 再补建并检查属主和权限、MAC 策略、uclamp）；sysctl、journald；温控守护的分级测试和按顺序喂温度的状态机测试（CRIT 后恢复 CPU/GPU 限频、关机兜底在服务 cgroup 之外）；开发/正式镜像的登录与 sudo 设置；core 目录权限；pacman 联网（锁定镜像站）；erofs 与 ext4 逐文件一致（29,708 个文件）；`systemd-nspawn` 启动到 multi-user，**状态 running（没有失败的单元）**，用户空间 2.2 秒，并且 systemd 对任何单元文件都没有诊断输出、没有排序环。（容器里的 `console-getty` 会在 `/dev/console` 上 vhangup，曾经把测试输出截断，所以测试时屏蔽它、结果另写进镜像里的文件。）

### 8.3 initramfs 构建与单元测试

`logs/initramfs-build.log`：psl-tool 用 `-Wall -Wextra -Werror` 静态编译，SHA-256 自检通过（FIPS 180-2 向量 + 一百万个 `a`）；**busybox ash 单元测试 15/15**（只用 busybox 自己的 applet：`busybox sh -n` 解析全部脚本、`num_or`、带引号的 cmdline、`/proc/consoles` 的 C 标志与 `ttynull0`、`psl.rw_parts` 不被展开、`meta_set` 的写失败路径、日志轮换、telnet 登录脚本的横幅与正常结束/断线（SIGHUP）后的结束标记）；所有 ELF 都是静态的；没有顶层 lib/bin/sbin 软链接。

| 产物 | 大小 | sha256 |
|---|---|---|
| `out/initramfs/psl-initramfs.cpio.lz4`（可公开） | 2,454,990 字节 | `162d9075075c49821e2e81c3b54566af295e1e450278555b13f70df5eb891c22` |
| `out/initramfs/psl-tool` | 静态 aarch64 | `545d53cbb49a06293ae08a29012acd9fc7615b2a039dd40905f6b1ee471a5374` |
| `out/local-only/init_boot.psl.img`（含原厂 init，仅本地） | 合并后 ramdisk 5,370,103 字节，8 MiB 分区余量 2,948,873 字节 | `f655157e860ff622e406331950eb4780469a9f59441d87db1d05bb272158375e` |

再构建一次（`logs/initramfs-build-repro.log`），三个产物的 sha256 都相同。

`logs/psl-tool-test.log`：**psl-tool 单元测试 26/26**（新增的 9 项是 `PSL_LP_FORCE_RW`、mkverity 和 verity 头的检查，见 §11.9；另有 6 项要真的建 dm-verity 设备，Docker 的内核没有 `DM_VERITY`，在容器里跳过，由 QEMU 场景 T27 在测试内核上跑同一份脚本），用锁定的 android-tools 里的 AOSP `lpmake` 生成 v10.0 和 v10.2（`--virtual-ab`）元数据：两种格式都能读、校验和全过；主几何区坏了用备份、主备都坏拒绝；v10.2 扩展头（第 128~255 字节）坏了、分区表坏了都改用备份；主备元数据都坏拒绝（不会按坏表映射）；槽 0 全坏时槽 b 照常；用 bash 构造“校验和全对、但 psl_root0 与 sys_a 重叠”的元数据——可写映射被拒绝、不建 dm 设备，只读映射照常；容器里有 device-mapper，真实映射 psl_root0 内容与镜像一致；`lpmapx` 只认精确名字；loop 设备比 extent 短时 `DM_TABLE_LOAD` 真实失败（EINVAL），**刚建的 dm 设备被删掉、没有残留**。

### 8.4 原厂模块干跑（`logs/stock-dryrun.log`）

用 `/init_functions` 里真实的加载函数，配一个按 `modinfo depends=` 检查顺序的假 `insmod`，跑原厂 6.3.1-b19307 的三组列表：

| 阶段 | 成功 | 失败 | blocklist 跳过 | 暂缓 |
|---|---|---|---|---|
| stage1（vendor_boot `modules.load`） | 130 | 0 | 0 | 0 |
| system_dlkm（全部，减 `system_dlkm.modules.blocklist`） | 78 | 0 | 7 | 0 |
| vendor_dlkm（`modules.load`，去重，减 blocklist） | 378 | 0 | 3 | 5 |

共 586 个，**顺序违规 0**。暂缓只有 `copro_reset`、`copro_boot`，因此跳过的只有依赖它们的 `copro_ramdump`、`copro_vtty`、`msm_drm`（vendor_dlkm 的“暂缓 5”= 这 2 个 + 3 个被连带跳过的）。stage1 的 130 个与独立的 Python 闭包计算一致（早先的 154 是 busybox sh 全局变量导致的递归 bug，干跑抓到并修复）。

### 8.5 为什么不用 mkinitcpio（`logs/mkinitcpio-probe.log`）

ALARM 的 `/usr/lib/initcpio/busybox` 是动态链接 PIE；镜像里 `lib`/`bin`/`sbin` 是软链接（vendor ramdisk 先解出真实的 `/lib`，内核解包器替换不了非空目录）；只有 base 钩子、不含任何模块时 gzip 6,785,784 字节、lz4 7,860,804 字节（解压 15.23 MiB），而留给 PSL 的空间不到 5,416,204 字节（8 MiB 分区 − 原厂 ramdisk 2,902,772 − 头和 AVB footer），原厂又没有 `RD_XZ`。

### 8.6 对抗式代码审查

五个只读代理分别从 Android 回退、busybox ash 语义、数据安全、rootfs 单元、psl-tool 五个角度找问题，每组结果再交给一个代理逐条反驳（重新读代码、对照 AOSP/内核/busybox 源码、用 dash/busybox 实测）。47 条里 39 条成立（被驳回的多是“已经改过了”或“触发条件不现实”），去重后约 30 个问题，全部已修复：

| 严重 | 问题 | 修复与测试 |
|---|---|---|
| **致命** | 回 Android 时 PID 1 的 stderr 还开着 `/run/psl/initramfs.log`，`/run` 卸不掉（`umount /dev 2>/dev/null` 也因为打开了同一 tmpfs 上的 `/dev/null` 卸不掉）；原厂 init 的 SwitchRoot 移不动 `/run` 会 FATAL 重启进 bootloader——**所有回 Android 的路径都会变砖式循环** | 先换 stderr、lazy 兜底、交接前检查一个挂载和 dm 设备都不剩（否则重启）；伪 init 报告残留挂载，9 个回退场景都要求 `leftover=[]` |
| 重要 | 失败后 `fail()` 不理会“没法交互”，ttynull 上 `psl.fallback=shell`/`psl.debug=1` 时无限重试 | 回 Android，回不去就关机 |
| 重要 | psl-tool 在 `DM_DEV_CREATE` 之后失败不删设备，空设备占住名字，原厂 init 建同名设备时 FATAL | 先建表后建设备、失败回滚；`cleanup_for_android` 也清残留 dm 设备；单元测试用真实的 `DM_TABLE_LOAD` 失败验证 |
| 重要 | `psl_vab_guard` 把 OTA 合并后残留的 `*-cow` 分区当成“正在更新”，每次 OTA 后永远挡住 Linux | 只看 misc；`*-cow` 只记日志；测试素材加了残留的 `system_a-cow` |
| 重要 | 非整数的数值参数（`psl.key_window=1.5`）或 psl_meta 里的坏数字让 `$((…))` 出错，PID 1 退出 → 无限重启 | 统一校验（`num_or`），T16 用 `psl.key_window=1.5` 验证 |
| 重要 | 固件软链接目录把顶层文件建成了目录（modem.mdt 等全部加载失败） | 只为有子目录的路径建目录；T1 检查顶层和嵌套固件 |
| 重要 | `console_usable` 拿 `ttynull` 比较，而 `/proc/consoles` 写的是 `ttynull0` | 按 C 标志取 `/dev/console`、`ttynull*` 不可交互；T16 |
| 重要 | psl_meta 不检查归属（`psl.meta=part:persist` 会可写挂载 persist）；只读模式的根也不检查 | 两处都加 `linux_owned_ok` |
| 重要 | psl_meta 写入不检查失败；busybox 把只读设备悄悄挂成只读后，`NEXT_BOOT=android` 清不掉会每次都回 Android | 只读当作没有；写失败不执行/不计数；日志按时间轮换并限大小 |
| 重要 | `psl-zram` 与 `tmp.mount` 成环，systemd 随机删掉 `tmp.mount` 或 `local-fs.target` | 去掉 `After=local-fs.target`；QEMU 与 nspawn 都要求没有排序环和单元文件诊断 |
| 重要 | 非开发镜像（`PSL_DEV_AUTOLOGIN=0`）第二次解包 overlay 时把 root 自动登录放了回来 | 删除挪到最后；verify 按 build-info 检查 |
| 重要 | 温控：CRIT 一次后降温不恢复限频；GPU 限频从不恢复；15 秒强制关机兜底会随服务一起被杀；`dump-info` 查询温度时执行了真实动作 | 全部修正；verify 用按顺序喂温度的状态机测试覆盖 |
| 重要 | `psl-wlan`（oneshot）最多拖住 multi-user 120 秒（`psl-boot-success` 也跟着晚） | `Type=exec` |
| 重要 | `StandardOutput=journal+kmsg` 不是合法值，面包屑没进 kmsg | `kmsg` + `SyslogLevel=notice` |
| 重要 | （审查之后的 QEMU 全量运行发现）zram 模块真正加载后，`psl-zram` 里的 `zramctl` 等 udev 超时失败——取决于 udev 起来得早不早，T1/T3 失败、T2/T8 碰巧通过 | 改为直接写 sysfs；verify 检查脚本不再用 `zramctl` |
| 其它 | telnet 断线后 `/init` 永远等；`setsid cttyhack sh -l \|\| sh` 在 shell 非零退出时再开一个 shell；`psl.rw_parts` 的通配符先被 `/` 展开；cmdline 带引号的值被切开；`firmware_class.path` 没恢复；`StartLimitIntervalSec` 写在 `[Service]`；`install` 缺 `-D`；USB gadget 复用 initramfs 只有 NCM 的那个；core 目录普通用户写不了；sshd 的 OOM 调整被所有会话继承；`psl-factory-reset` 的检查与 initramfs 不一致；e2fsck `-p` 修不了时没有设备上的出路；可写映射不查重叠；lpmapx 固定读槽 0；不校验元数据 SHA-256 | 均已修复（见 §5.3、§6），有测试的已列在 §8.3 和 §8.7 |

### 8.7 QEMU 场景（`logs/qemu-all.log`，每个场景的完整串口输出在 `logs/qemu/`）

**27 个场景全部通过**（2026-12-11：`== QEMU 结果: PASS=27 FAIL=0`；T18–T27 是 A/B 和 dm-verity 场景，见 §11.9。下表是 T1–T17，耗时是 12-10 那一轮的）。每个场景都要求串口里没有 `Kernel panic`；T1、T2、T8、T16、T17 还要求没有 initramfs 脚本的 shell 报错；T1、T2、T8 要求 systemd 进入 running（没有失败的单元）、0 个设备等待超时/依赖失败、没有任何单元文件诊断和排序环，T3 要求 running 和没有单元文件诊断；回 Android 的 9 个场景（T4、T5、T10–T15、T17）要求伪 init 看到的残留挂载为空。测试内核没有 devtmpfs，所有场景都走 mdev 路径。

| 场景 | 输入 | 检查（节选） | 结果 |
|---|---|---|---|
| T1-super-lp | 默认配置的完整路径：bootconfig 传参；super（v10.2，带残留 `system_a-cow`）里的 system_dlkm/vendor_dlkm/vendor 只读映射、psl_root0 可写、psl_home、psl_meta；固件盘（persist、misc 里 VAB 状态 none、modem） | 三个模块阶段的计数和顺序；固件目录顶层和嵌套文件；persist/firmware_mnt 只读；blockdev_ro 锁 6 个分区 + 3 个整盘而 dm 根照常可写；systemd **running**、没有失败单元、0 个设备等待超时/依赖失败；getty、USB gadget（NCM+ACM）、usb0 地址 172.16.42.1/24、zram 交换、psl_meta 计数、`/home/psl` 由 psl-create-homedir 补建（psl:700）；没有单元文件诊断和排序环 | **PASS**（67 秒） |
| T2-usb-label | U 盘（`psl.root="label:pslroot"`，值带双引号） | 可移动盘不锁；running；健康 | **PASS**（58 秒） |
| T3-userdata-file | userdata 分区里的镜像文件（loop），`psl.allow_android_host=1` | 宿主分区保持可写、其它整盘锁定；running | **PASS**（63 秒） |
| T4-fallback-android | 没有可用的根，倒计时 3 秒 | 倒计时后交给原厂 init：原始 argv、块设备全部恢复可写、没有 dm/loop、**除 / 外没有挂载** | **PASS**（15 秒） |
| T5-boot-android | `psl.boot=android` | 不加载任何模块就交接；干净交接 | **PASS**（3 秒） |
| T6-debug-shell | `psl.boot=shell`，经串口喂命令 | shell 里命令可用，exit 后继续启动到 multi-user | **PASS**（86 秒） |
| T7-fallback-shell | 没有 `/init.android` 的纯 PSL ramdisk，找不到根 | 直接进 shell（不倒计时），shell 里关机 | **PASS**（20 秒） |
| T8-ro-root-overlay | erofs 只读根（psl_root1，dm 也只读）+ psl_var1 + `/etc` overlay + home，`psl.rw_parts=s*` | var 首次填充、`/etc` 可写落到 upper；通配符不被 `/` 展开（super 保持可写、整盘警告）；`/home/psl` 补建；running | **PASS**（69 秒） |
| T9-factory-reset | 同 T8 + `psl.factory_reset=var` | 只清 PSL 的 var 并重新填充 | **PASS**（99 秒） |
| T10-countdown-cancel | 倒计时中按回车，shell 里 `psl-android` | 留在 initramfs，之后干净地回 Android | **PASS**（15 秒） |
| T11-vab-merging | misc 里 Virtual A/B 状态 MERGING | 不碰 super，直接干净交接 | **PASS**（7 秒） |
| T12-next-boot-android | psl_meta 里 `NEXT_BOOT=android` | 一次性回 Android，且不加载阶段 2/3 | **PASS**（6 秒） |
| T13-attempts-limit | psl_meta 里 `ATTEMPTS=3` | 到上限回 Android 一次并清零 | **PASS**（7 秒） |
| T14-super-cow | super 里只有残留的 `*-cow`、没有 PSL 根 | `*-cow` 只记日志；回 Android 的原因是“找不到根” | **PASS**（7 秒） |
| T15-charger-mode | `androidboot.mode=charger` | 什么都不加载就交给 Android | **PASS**（3 秒） |
| T16-device-cmdline-ttynull | 重放真机 cmdline（最后一个 `console=` 是 ttynull）+ `psl.boot=shell` + 带引号的 `psl.modules_defer` + `psl.key_window=1.5` | 跳过 shell 继续启动（绝不卡住），列表值正确解析，非法数字只警告；只靠 kmsg 也能看到全部日志 | **PASS**（58 秒） |
| T17-4k-sectors | **4096 字节逻辑扇区**的盘（参照 Steam Frame 研究虚拟机的挂盘方式）：4K 扇区 GPT 上的 misc（VAB none）、没有 systemd 的 linux、只含 psl_meta（4 KiB 块 ext4）的 super | 内核看到 4096 字节扇区；分区识别、super 元数据、psl-tool 建 dm、psl_meta 挂载和计数都正常；根不可用 → 干净地回 Android | **PASS**（10 秒） |

更早的一轮（审查修复后的第一次全量运行，`logs/qemu-all-run2-before-zram-fix.log`）是 14/16：T1、T3 因为上面说的 zram/udev 竞争失败，修复后重跑。

### 8.8 systemd 设备单元的二分（`logs/qemu-D1-*.log`）

同一个 rootfs、同一个 initramfs，换三种测试内核（只差一两个选项）：

| 内核变体 | `.device` 单元数 | `dev-ttyAMA0.device` |
|---|---|---|
| base（对齐原厂：无 DEVTMPFS、无 FHANDLE） | 5 | inactive |
| + FHANDLE | 5 | inactive |
| + DEVTMPFS | 53 | active |

udev 本身在三种内核上都正常（规则、标签、`/run/udev/data` 都在），区别只在 devtmpfs。所以 rootfs 里所有 PSL 单元都不依赖设备单元，getty/wpa_supplicant 用生成的覆盖版本（§5.3）。

### 8.9 交给真正的原厂 init（仅本地，`logs/local-only/`）

`initramfs/test/local-stock-handoff.sh`：用**真实的原厂 vendor_boot ramdisk**（`vendor_ramdisk00`）+ 本地合并的 init_boot ramdisk（原厂 init 改名为 `/init.android`），在 QEMU 里启动测试内核：

- L1 `psl.boot=android`：PSL 立即交接，串口出现原厂第一阶段 init 的 `init: init first stage started!`；**PASS**
- L2 找不到 Linux 根（`psl.rootwait=1 psl.fallback-timeout=0`）：原厂 130 个第一阶段模块加载失败（与测试内核不匹配，预期），早期检查发现没有根候选，回退到原厂 init；**PASS**

原厂 init 接下来加载原厂模块时失败（`Failed to insmod ... Exec format error`：原厂模块是给原厂 GKI 编的），所以 SwitchRoot 及之后的路径只能上真机确认（§10）。

## 9. 以后如何并入仓库

> 现状（2026-12）：本目录已原样入库，在 `stages/stageA/`，构建副本里是 `WORK/stageA/`（见 [docs/workspace.md](../../docs/workspace.md)）。下面的映射表是当时的建议，没有采用，留作记录。硬性规则（原厂文件只在构建时按路径引用）仍然有效。

（写作时）本目录不入库（主会话负责整合）。建议映射：

| 本目录 | 仓库位置 | 说明 |
|---|---|---|
| `env.sh` | `tools/stagea-env.sh` 或拆进各脚本 | 路径改成相对仓库根，原厂提取物路径改由环境变量提供 |
| `rootfs/{packages.txt,rootfs.conf,bootstrap.conf,overlay/,*.sh,in-container/}`、`packages.lock`、`bootstrap.lock` | `rootfs/arch/` | 入库（自己写的配置、脚本和开源包的元数据） |
| `cache/rootfs-lock-db/*.db`、`cache/pkg/` | release 附件或自建存档 | 复现所需，体积大，不入库 |
| `initramfs/src/`、`initramfs.conf`、`build-initramfs.sh`、`in-container/` | `kernel/initramfs/` | 入库（GPL-2.0） |
| `initramfs/test/` | `tests/initramfs/` | 入库；测试素材全部来自开源组件。`ash-unit.sh` 由构建脚本调用；`local-stock-handoff.sh` 要用原厂 vendor_boot 和 local-only 产物（只读挂载），只能在本地跑，不进 CI |
| `kernel-test/`（不含原厂 IKCONFIG 也可以，那只是对照用的配置文本） | `tests/kernel/` | 入库 |
| `out/`、`logs/`、`cache/`、`out/local-only/` | 不入库 | `.gitignore`：`out/`、`cache/`、`*.ext4`、`*.erofs`、`*.img`、`*.cpio*` |

硬性规则：原厂模块、固件、原厂 init、合并后的 init_boot 都**只在构建时按路径引用**，不进 git、不上传。`stock-dryrun.sh`、`build-initramfs.sh`、`probe-mkinitcpio.sh`、`local-stock-handoff.sh` 只读挂载原厂目录；校准备份只留本地。`rootfs/overlay/` 里的空目录（`etc/ssh/authorized_keys.d`、`etc/psl`）入库时要放占位文件，或者由 `mkrootfs.sh` 创建（`install -D` 已经不依赖前者）。

## 10. 未完成 / 待真机确认

- 解锁、AVB 状态、super 空间（`lpdump`）、UFS 扇区大小（`blockdev --getss`）、UART、ramoops 是否保留、ABL 的槽回退行为。
- 音量键的实际接线（设备树：音量- 是 PMIC resin，音量+ 是 gpio-keys）；按键时机与 ABL 组合键的冲突。
- 固件：阶段 3 里 WLAN（cnss2/qca_cld3）、remoteproc 能否在没有 Android HAL/守护进程（cnss-daemon、tftp_server、rmt_storage）的情况下工作。
- Vivian（A4）：`bootsrv` 在 Linux 下运行之前，copro 上电模块保持暂缓。
- 温控阈值必须在真机上按实测调整；在那之前不要长时间运行负载。
- Virtual A/B 合并期间、OTA 之后的行为；OTA 会替换 init_boot。
- A6 已做到 QEMU 验证（§11）；没做的部分和只验证到哪一步见 §11.10，其中 `/home` 外置的数据迁移（offload）、增量更新、防篡改的信任链都还没有。
- 模块并行加载、音频 blocklist、`modules.options`。
- 测试还没覆盖的（审查和核查时提出、本阶段没做）：跨两次启动的持久状态（pstore、psl_meta 计数）和 QMP 控制的掉电测试；从主机经 USB NCM 的 ssh 端到端；4K 扇区上启动到 systemd（T17 只覆盖到 initramfs 和 psl_meta，根、var、home 的 4K 挂载没端到端测）；早期 USB 救援模块（阶段 1 就起 NCM）；按键等待改用 poll；`psl-tool slotinfo`；build-info 记录全部输入的哈希；super 空间预算工具；devtmpfs 与设备单元关系在 systemd 源码层面的根因（目前只有二分结论）。
- 参考 Steam Frame 后建议、本次没做的（§4）：thermal-guard 的温度遥测和 systemd 看门狗、`psl-report` 一键收集、镜像里的 build-info、Wi-Fi/有线上的 mDNS、devcoredump 本地保存；测试方面的 QMP 电源键、串口 socket 交互、ssh 场景、持久写入层的冷启动复测、记录 QEMU 版本和输入哈希；上真机后用 trace-cmd 测调度基线，再决定 CPU 分区、RT 优先级、sched_ext 和 WALT 参数。
- 真机用的 psl_var/psl_home/psl_meta 镜像必须 `mkfs.ext4 -b 4096`：UFS 很可能是 4K 扇区，1 KiB 块的 ext4 挂不上。
- 原厂第一阶段 init 在 QEMU 里只能跑到加载模块（原厂模块与测试内核不匹配），SwitchRoot 那一步只能靠分析和伪 init 的“残留挂载”检查，必须上真机确认回 Android 的完整路径。
- 整盘只读与“盘上有要可写的分区”是取舍：同一 LUN 上有 Linux 分区时整盘设备保持可写（会警告）。
- `misc` 里没有 Virtual A/B 消息（从没进过 Android 或 misc 被清）时按“没有更新”处理；真机上 boot control HAL 首次启动就会初始化它。

## 11. A6：只读根分区 + A/B 系统更新

> 状态：只在 QEMU 和容器里验证过，没有碰真机。验证结果见 §11.9，没做的部分见 §11.10；防降级、断电、内核随槽更新的设计见 §11.11–§11.13。
> 参考：仓库 `docs/references/holo-core-steamos.md`、ROADMAP 的 A6，以及 §4.1 里 Steam Frame 的做法（RAUC raw 槽、`activate-installed=false`、按槽的 var、启动计数）。只借做法，不用 RAUC：它的更新包是 SquashFS，原厂 GKI 没有。

### 11.1 目标与边界

- 根分区只读，内容有完整性校验：erofs + dm-verity，校验表在 initramfs 里建立（原厂 GKI 有 `DM_VERITY`，没有 `DM_INIT` 和 `DM_VERITY_VERIFY_ROOTHASH_SIG`，所以不能靠内核参数或内核验签）。
- 两个系统槽，用已经预留的 `psl_root0/1`、`psl_var0/1`、`psl_meta`。选槽、计数、回退都在 initramfs 里做（ABL 改不了，也不碰 Android 的 boot control）。
- 新槽启动失败自动回到上一个好槽；两个槽都不行时回 Android（原有行为不变）。
- 更新工具 `psl-update`：写入非活动槽 → 校验 → 切换 → 启动成功后确认。
- **不在范围内**：内核、第一阶段模块和 initramfs 本身不随槽更新（它们在 boot/vendor_boot/init_boot，只有刷写才能换；设计和 AVB 的限制见 §11.13）；增量更新；真正的防篡改（见 §11.7）。

### 11.2 槽镜像格式（镜像格式有变化，devtools 请注意）

`out/rootfs/psl-rootfs-aarch64.erofs` 从“纯 erofs”变成“erofs + dm-verity 哈希树”，文件名不变，约大 1%。整个文件原样写进 `psl_root<n>` 的开头即可，分区可以比镜像大。不走 verity 时它照样能当普通 erofs 挂载（erofs 只看超级块里的大小）。

| 范围（4096 字节的块） | 内容 |
|---|---|
| `[0, D)` | erofs。`D` = erofs 超级块里的 `blocks` × 块大小 |
| `[D, D+4096)` | PSL verity 头：文本，第一行 `PSLVERITY1`，其后 `data_blocks`、`data_block_size`、`hash_block_size`、`hash_start_block`、`algorithm`、`salt`、`root_hash`、`image_bytes`，NUL 填充 |
| `[D+4096, 末尾)` | veritysetup 的超级块（1 块）+ sha256 哈希树 |

- 生成：`/usr/lib/psl/mkverity`（在镜像里，构建和做测试素材时在 chroot 里跑；用镜像自带的 `veritysetup`）。盐值由固定 UUID 派生，所以镜像仍然逐位可复现。
- root hash 同时写在 `out/rootfs/build-info.txt`（`verity_root_hash=`）和 `out/rootfs/verity.info`。
- ext4 镜像（开发用可写根）不变，不带 verity。
- 镜像身份：`/usr/lib/psl/image-info`（`IMAGE_VERSION`、`COMPAT`），在只读根里，随槽走。

### 11.3 分区布局（名字没变，多了两条要求）

| 逻辑分区 | 用途 | 要求 |
|---|---|---|
| `psl_root0`、`psl_root1` | 两个系统槽 | 大小 ≥ 槽镜像，建议留出增长空间。LP 属性用 `none`（标成 `readonly` 也行：非活动槽由 initramfs 强制可写映射） |
| `psl_var0`、`psl_var1` | 每个槽自己的 `/var`（含 `/etc` overlay 的上层） | ext4、4 KiB 块。`psl_var1` 可以不格式化，第一次更新时由 `psl-update` 建 |
| `psl_home` | 两个槽共用 | 不变 |
| `psl_meta` | 启动状态（下表）和最近的 initramfs 日志 | 不变；`bootstate` 可以是空文件 |

只装一个槽（只有 `psl_root0`，没有 `psl_root1`）照样能用，只是没有可回退的槽，`psl-update install` 会拒绝执行。

`psl_meta` 里 `bootstate` 的键（`KEY=VALUE`，一次改多个键时整文件原子替换）：

| 键 | 含义 |
|---|---|
| `ACTIVE=0\|1` | 默认启动的槽。缺省 0 |
| `SLOT<n>_STATE` | `good`（启动成功过）、`new`（刚装、还没成功过）、`bad`（新装的槽试满次数或根不可用）、`empty`。缺省：`ACTIVE` 那个槽按 `good`，另一个按 `empty` |
| `SLOT<n>_ATTEMPTS` | 这个槽已开始但还没成功的启动次数，成功后清零（取代原来的 `ATTEMPTS`） |
| `SLOT<n>_VERSION`、`SLOT<n>_ROOTHASH` | 更新时记下的版本和 verity root hash。记了 root hash 的槽，镜像头里的值必须与它相同 |
| `SLOT<n>_REASON` | 最近一次被跳过或标坏的原因 |
| `NEXT_BOOT`、`BOOT_COUNT` | 不变 |

### 11.4 initramfs 里的流程

配置默认值改成按槽的写法，`%s` 换成槽号：`psl.root=lpx:psl_root%s,part:linux`、`psl.var=lpx:psl_var%s`。写死槽号（例如 `psl.root=lpx:psl_root1`）就是不分槽的老行为。新增 `psl.root_mode=auto`（默认）、`psl.verity=auto|require|off`、`psl.verity_mode=eio|restart|panic`。

1. **选槽**（`psl_bootstate`，在模块阶段 2/3 之前，所以模块把内核弄崩也会计数）：先 `ACTIVE`，再另一个。只考虑 `good`/`new` 的槽；`ATTEMPTS` 已到上限（默认 3）的跳过，其中 `new` 的直接改成 `bad`。选中后 `ATTEMPTS`+1。
2. **没有可启动的槽**：把 `good` 槽的计数清零，这次回 Android（和原来“连续 3 次失败回 Android 一次”相同）。
3. **挂根**（`psl_root`）：先只读映射，看文件系统魔数——erofs 就按只读根处理（verity + var + `/etc` overlay），ext4 就换成可写映射（开发根，行为和以前一样）。这样同一个 init_boot 两种镜像都能启动，不用改 vendor_boot 里的 cmdline。
4. **verity**：`psl-tool verityinfo` 读头并检查，`psl-tool veritymap` 建只读的 dm-verity 设备 `<名字>-verity`，根挂在它上面。`psl_meta` 记了 root hash 而镜像头里的不一样，或者要求校验而镜像不带哈希树，这个槽就不可用。
5. **槽的根不可用**（分区不存在、verity 对不上、挂不上、没有 systemd）：当场记下原因（`new` → `bad`，`good` → 计数置满），同一次启动里直接换另一个槽，不用再重启三次。
6. **非活动槽**：根挂好之后，把另一个槽的 `psl_root`、`psl_var` 映射成可写，路径写进 `/run/psl/state`（`OTHER_ROOT_DEV`、`OTHER_VAR_DEV`）。必须在这里做：进入 Linux 前 super 会被块层锁成只读，之后再也建不了可写映射。
7. `/run/psl/state` 新增 `SLOT`、`SLOTTED`、`ACTIVE`、`VERITY_NAME`、`VERITY_ROOT_HASH`、`OTHER_SLOT`。

损坏的处理：默认 `eio`——读到坏块返回 I/O 错误，不重启。`psl-boot-success` 登记成功前检查 dm-verity 的状态，发现损坏就不登记，计数照常累加，到上限后回退。`restart` 是一发现就重启，回退更快，但启动成功之后才读到的坏块会造成反复重启，所以不是默认值。

### 11.5 更新包与 `psl-update`

更新包是一个不压缩的 tar（erofs 自己已经压缩），成员顺序固定：`manifest`、`manifest.sig`（可选）、`rootfs.img`（§11.2 的槽镜像）。可以是文件、块设备，也可以从标准输入读（`ssh … psl-update install -`），不需要先在设备上存一份。用 `rootfs/make-update-bundle.sh`（或镜像里的 `/usr/lib/psl/mkupdate`）生成。

`manifest`：`FORMAT=psl-update-1`、`VERSION`、`SEQ`（发布序号，§11.11）、`MIN_INITRAMFS_API`（§11.13）、`COMPAT`、`IMAGE_SIZE`、`IMAGE_SHA256`、`VERITY_ROOT_HASH`。`SEQ` 和 `MIN_INITRAMFS_API` 是后加的，没有时按 0 算；格式名没变。

| 命令 | 做什么 |
|---|---|
| `psl-update status` | 当前槽、默认槽、每个槽的状态/版本/计数、verity 状态 |
| `psl-update install [--no-activate] [--allow-unsigned] [--allow-downgrade] <包\|->` | 见下 |
| `psl-update activate [n]` / `rollback` | 把默认槽改成 n（缺省是另一个槽）；只接受 `good`/`new` 的槽 |
| `psl-update boot-ok` | 登记本次启动成功（`psl-boot-success.service` 调用；`psl-update confirm` 是同一个命令） |
| `psl-update verify` | 通读当前根，让 dm-verity 校验每一块 |

`install` 的步骤，任何一步失败都不会切换默认槽：

1. 检查：分槽启动、`psl_meta` 可写、另一个槽的分区已映射且可写。
2. 先把目标槽标成 `empty`（从这一刻起它不会被启动）。
3. 读 `manifest`：校验签名（§11.7）、`FORMAT`、`COMPAT` 与当前镜像相同、initramfs 接口版本够新（§11.13）、发布序号不低于下限（§11.11）、镜像放得进分区。
4. 把 `rootfs.img` 写进目标槽，刷盘。
5. **回读校验**：从设备上读回 `IMAGE_SIZE` 字节算 SHA-256，必须等于 `manifest` 里的值；镜像头里的 root hash 必须等于 `VERITY_ROOT_HASH`。
6. 准备新槽的 var：重建 `psl_var<另一槽>`，先放新镜像自带的 `/var` 初始内容，再把当前 `/var` 同步过去（不带缓存、临时文件、core）。`/etc` 的改动（overlay 上层）只带白名单里的（`/usr/lib/psl/update-keep.conf`，可在 `/etc/psl/update-keep.conf` 追加；`ETC_KEEP=all` 则全带）。参照 SteamOS 的 `atomic-update-keep.conf`：全带过去的话，旧的 `/etc` 文件会一直盖住新镜像里的同名文件。
7. 记下 `SLOT<n>_STATE=new`、版本、发布序号、root hash，并把 `ACTIVE` 指向新槽（`--no-activate` 则不改，相当于 RAUC 的 `activate-installed=false`）。重启后生效。

旧槽和它的 var 一个字节都不动，所以回退之后回到的是更新前的系统和更新前的 `/var`；`/home` 两个槽共用。

### 11.6 回退路径一览

| 情况 | 结果 |
|---|---|
| 新槽能启动到 multi-user | `boot-ok`：`new` → `good`，计数清零 |
| 新槽启动中崩溃或卡住被重启，连续到上限 | 标成 `bad`，下一次启动回到旧槽；旧槽启动成功后 `ACTIVE` 改回旧槽 |
| 新槽的根不可用（verity 对不上、挂不上） | 同一次启动里标 `bad` 并换旧槽 |
| 用了很久的好槽开始失败 | 计数到上限后换另一个 `good` 槽；没有就清零计数、回 Android 一次 |
| 两个槽都不可用 | 回 Android（倒计时、按键、`psl-next-boot` 等原有通道都不变） |

### 11.7 完整性与签名：能防什么，不能防什么

- **能防**：存储位翻转、写了一半的镜像、写错分区、更新包传输损坏。dm-verity 在读每一块时校验；更新时有整镜像的回读校验。
- **更新包签名**：`/etc/psl/update-keys/*.pem` 里有公钥时，`manifest.sig`（Ed25519，对 `manifest` 的签名，`openssl pkeyutl`）必须能被其中一把验证，否则拒绝安装；`manifest` 里的 `IMAGE_SHA256` 把签名延伸到整个镜像。镜像里不带任何公钥：没装公钥时接受未签名的包并警告（开发阶段）。测试用的密钥对在做测试素材时临时生成，不入库。
- **不能防**：能改 `psl_meta` 或 init_boot 的人。root hash 的信任根在可写的 `psl_meta` 和未签名的 init_boot 里；解锁后的设备没有从 bootloader 延伸过来的信任链。要做到防篡改，得把公钥放进 initramfs 并让 init_boot 自己被 AVB 用自定义密钥校验，这取决于解锁方式，留到真机阶段。
- **防降级**（§11.11）：按发布序号拒绝旧包。和上一条一样，挡不住能改 `psl_meta` 的人。

### 11.8 文件

| 文件 | 说明 |
|---|---|
| `initramfs/src/psl-tool.c` | 新增 `verityinfo`、`veritymap`，`PSL_LP_FORCE_RW` |
| `initramfs/src/init_functions` | 槽的公共函数：`meta_get/meta_set/meta_setm`、`slot_state`、`slot_pick`、`slot_fail`、`slot_spec` |
| `initramfs/src/hooks/psl_bootstate`、`psl_root`、`etc_overlay`、`psl_preflight`、`psl_handoff` | 选槽、verity、按槽的 var、状态 |
| `rootfs/overlay/usr/bin/psl-update` | 更新工具 |
| `rootfs/overlay/usr/lib/psl/mkverity`、`mkupdate`、`update-keep.conf`、`bootstate` | 生成槽镜像和更新包、`/etc` 白名单、`bootstate setm` |
| `rootfs/make-update-bundle.sh` | 在宿主上从 `out/rootfs` 生成更新包 |
| `initramfs/test/in-container/mkassets.sh`、`qemu-tests.sh` | A/B 测试盘、更新包、多次启动的场景 |

### 11.9 验证结果（2026-12-11 19:52 结束的一轮，`./run-all.sh`，`logs/run-all.summary`）

| 检查 | 结果 | 日志 |
|---|---|---|
| rootfs 两次构建 | 逐位相同（`TREE-SAME`）；第二次构建没有动已发布的镜像（`IMAGES-UNTOUCHED`） | `logs/rootfs-repro.log` |
| 容器验证 | 80/80。其中 A6（防降级、initramfs 接口版本的拒绝也在里面）：`veritysetup verify` 用 build-info 里的 root hash 通过；`psl-update install` 全流程（两个 loop 设备当另一个槽）——未签名、别人签的、签名后改过 manifest、别的设备的包、镜像被改、不是更新包、镜像比分区大，7 种都被拒绝且默认槽不变；从标准输入流式安装；var 的内容和 `/etc` 白名单；`boot-ok`；`ETC_KEEP=all`；可写根上拒绝 | `logs/verify-rootfs.log` |
| ash 单元测试 | 31/31。选槽 11 项：空状态、新槽、新槽试满标 bad 并回退、好槽试满换槽、没有可启动的槽、根不可用当场换槽、不分槽、坏数字 | `logs/initramfs-build.log` |
| psl-tool 单元测试 | 26/26；6 项 dm-verity 设备测试在容器里跳过，由 T27 跑 | `logs/psl-tool-test.log` |
| QEMU | 27/27 | `logs/qemu-all.log`、`logs/qemu/` |
| 全部跑完后的镜像 | 与 `SHA256SUMS` 一致，文件没被动过（`OUTPUT-INTACT`） | `logs/rootfs-output-intact.log` |

A/B 的 QEMU 场景（盘是可写副本，写入跨启动保留；每次启动的串口日志在 `logs/qemu/<场景>.b<n>.log`）：

| 场景 | 内容 | 结果 |
|---|---|---|
| T18-ab-update | 启动 1：槽 0（v1）的根挂在 dm-verity 上，systemd running。先装两个坏包（签名后改过 manifest、没有签名）都被拒绝；再装签名的 v2：写入槽 1、回读校验、准备 var、默认槽改成 1。启动 2：从槽 1 启动 v2，root hash 与 `psl_meta` 的记录一致；`/var` 的内容和白名单里的 `/etc` 改动带过来了，不在白名单的没带，machine-id 不变；启动成功后槽 1 变成 `good` | **PASS**（2 次启动，243 秒）；另检查了 `MIN_SEQ` 在新版本启动成功后被抬高 |
| T19-ab-rollback | 默认槽 1 是新装的。前两次启动 PID 1 立刻退出（内核 panic 重启），上限设为 2。第三次启动：槽 1 标成 `bad`，回到槽 0，systemd running；默认槽改回 0 | **PASS**（3 次启动，127 秒）；第三次启动里 `activate 1`（槽 1 是 bad）被拒绝 |
| T20-ab-verity-corrupt | 两个槽都是好的，槽 0 的第 0 块改一个字节。verity 表能建，挂载时内核报 `data block 0 is corrupted`；槽 0 记为不可用，同一次启动里改用槽 1，默认槽改成 1 | **PASS**（1 次启动，113 秒） |
| T21-ab-none-android | 槽 0 在 `psl_meta` 里记的 root hash 与镜像头不符，槽 1 是 `bad`：回 Android，交接时没有残留的挂载和 dm 设备 | **PASS**（11 秒） |
| T22-ab-powercut | 更新中途断电（`kill -9` QEMU）两次：写镜像写到 64 MiB 时、准备新槽的 var 时。每次之后都照常从槽 0 启动（systemd running，没有失败的单元），槽 1 是 `empty`，默认槽没变；第三次启动完整安装；第四次从槽 1 启动新系统，`/var` 和白名单里的 `/etc` 改动都在 | **PASS**（4 次启动，403 秒） |
| T23-ab-downgrade | `psl_meta` 里的下限 `MIN_SEQ=99`：序号 2 的包被拒绝（槽 1 保持 `empty`，默认槽不变）；同一个包加 `--allow-downgrade` 装上了 | **PASS**（1 次启动，156 秒） |
| T24-ab-verity-modes | 槽 0 里一个启动时不读的文件（canary）被改了一个字节。`eio`（默认）：读它返回 I/O 错误，verity 状态 V→C，`psl-update verify` 报告损坏，`psl-update boot-ok` 拒绝登记；`restart`：读到坏块内核立刻重启；`panic`：内核 panic | **PASS**（3 次启动，223 秒） |
| T25-ab-verity-switch | `psl.verity=off`：不建 dm-verity，被改过的文件照样读得出来（内容不对，没人发现）；`auto` + 不带 verity 头的镜像：不校验、照常启动；`require` + 同一个镜像：槽 0 不可用，当场改用槽 1 | **PASS**（3 次启动，289 秒） |
| T26-ab-activate | 两个槽都是好的：`rollback` 把默认槽改成 1，下次从槽 1 启动；再 `activate 0` 改回来；槽号不对的被拒绝 | **PASS**（2 次启动，214 秒） |
| T27-verity-device | `psl-tool veritymap` 的 6 项设备测试，在启动好的系统里跑：建出只读设备、dm 表与 `veritysetup open` 建的逐字段相同、挂载并通读后状态 V、坏块返回 I/O 错误且状态变 C、root hash 不对时挂不上、拒绝普通文件 | **PASS**（103 秒） |

原有场景里与 A6 有关的变化：T1（可写的 ext4 开发根）现在走默认的 `psl.root=lpx:psl_root%s` 和 `root_mode=auto`，并检查另一个槽被映射成可写；T8（不带哈希树的 erofs）检查“不做完整性校验”的提示；T13 的计数键改成 `SLOT0_ATTEMPTS`。

### 11.10 没做的，和只验证到哪一步

- **全部只在 QEMU（TCG，主线 6.12.58 测试内核）和容器里验证**。真机上的 dm-verity 性能、UFS 4K 扇区上的槽镜像、super 里放不放得下两个约 614 MiB 的根槽，都没有数据。
- **断电只模拟了“没有易失写缓存的盘”**（§11.12）：真实 UFS 的写缓存、写了一半的扇区没有模拟。测了两个断电点，不是任意时刻。
- **运行中才发现的损坏**（`eio` 模式）：`boot-ok` 是启动时登记的，之后才读到的坏块不会让槽自动作废；要靠定期 `psl-update verify`（没有做成定时任务）。`restart` 模式下，坏块如果总在启动成功之后才被读到，会反复重启而不换槽，所以默认是 `eio`。
- **防降级和签名都挡不住能写 `psl_meta` 的人**（§11.7、§11.11）。
- **initramfs 接口版本只在安装时检查**，启动时不检查（§11.13）。
- **内核、第一阶段模块、initramfs 随槽更新**只有设计（§11.13）。
- **增量更新、`/home` 外置（offload）、更新后清理旧槽**都没做。
- **4K 扇区上的 A/B**没有单独的场景（T17 只到 initramfs）。
- **devtools 一侧**：安装脚本要按 §11.2、§11.3 写槽镜像和建分区（槽镜像现在约 614 MiB）；模拟器里 zram 的重试 drop-in 和 `pacman -Q` 的警告过滤可以去掉（§12）。这些不是 stageA 的文件，没有改。

### 11.11 防降级

目的是不让设备被（误）装回一个更旧的系统：旧版本的更新包即使签名有效，也是“合法但过期”的。

- 每个镜像有一个**发布序号**：`rootfs.conf` 的 `ROOTFS_SEQ`（整数，每发布一版加 1），写进镜像的 `/usr/lib/psl/image-info`（`IMAGE_SEQ`）和更新包的 `manifest`（`SEQ`）。`manifest` 是签名覆盖的，所以装了公钥的设备上序号改不了。
- 设备记一个**下限** `MIN_SEQ`（在 `psl_meta` 的 bootstate 里）：`psl-update boot-ok` 在一个镜像启动成功后，把它抬到这个镜像的序号，只升不降。
- `psl-update install` 拒绝 `SEQ` 小于 max(`MIN_SEQ`, 正在运行的镜像的 `IMAGE_SEQ`) 的包；没有 `SEQ` 的包按 0 算。检查在写任何数据之前，失败后目标槽是 `empty`、默认槽不变。序号相等可以装（重装同一版）。
- `--allow-downgrade` 可以强制（本机 root 的明确操作，会打印警告）。
- **下限在新版本启动成功之后才抬高**，所以装完新版本、还没启动成功时，旧槽照常可以回退。已经装在另一个槽里的旧系统也不受影响：`psl-update rollback` 和 initramfs 的自动回退不看序号。防的是“再装一个旧包”，不是“回到手里还留着的旧槽”。
- **不防**能写 `psl_meta` 的人（把 `MIN_SEQ` 改小即可），和 §11.7 的限制一样。真正的防回滚要把序号放在改不了的地方（AVB 的 rollback index 存在 RPMB/TEE 里），那需要 init_boot 和 vbmeta 由我们自己的密钥签名并锁回去，取决于解锁方式，留到真机阶段。

`status` 会显示“发布序号：运行中的镜像 N，防降级下限 M”。

### 11.12 更新中途断电

设计上靠三点，不需要额外的日志或恢复步骤：

1. **目标槽先标 `empty` 再写**。`empty` 的槽 initramfs 不会去启动，所以写到一半、校验之前、var 准备到一半时断电，下次启动都还是原来的槽，默认槽没变。重新 `install` 即可，不需要清理（工作目录在 `/run`，重启就没了）。
2. **`ACTIVE` 最后才改，而且和 `SLOT<n>_STATE=new` 在同一次原子替换里**。bootstate 的每次修改都是“写新文件 → 刷盘 → 改名覆盖 → sync”，任何时刻断电，文件要么是旧内容要么是新内容。initramfs 里的写法相同，只是没有单独的刷盘一步，靠 ext4 的 `auto_da_alloc`（改名覆盖时先把新文件的数据落盘）。
3. **正在用的槽一个字节都不写**：根是只读的 erofs；它的 var 和 `psl_meta` 是 ext4，断电后由 initramfs 的 `fsck`（`e2fsck -p`）回放日志。

T22 在 QEMU 里验证了两个断电点（写镜像途中、准备 var 途中），做法是客户机在注入的停顿点停住、打标记，宿主见到标记后 `kill -9` QEMU（§14.3）：客户机里还没交给虚拟盘的数据全部丢失，已经交出去的保留。这相当于没有易失写缓存的盘；**真实 UFS 的写缓存、掉电时写了一半的扇区没有模拟**，要在真机上用反复断电来测。

断电发生在新槽第一次启动的过程中，和启动失败一样计数（§11.6）。

### 11.13 内核、vendor 模块和 initramfs 怎么跟着槽更新（设计，没有实现）

现状：`psl-update` 只更新 `psl_root<n>`（和它的 var）。内核在 `boot`，第一阶段模块和 DTB 在 `vendor_boot`，PSL 的 initramfs 合并在 `init_boot` 里（§6.1），这三个分区由 ABL 按 **Android 的槽**（`_a`/`_b`）加载，PSL 的槽（0/1）ABL 不知道。

**已经随槽走的**：第二、三阶段的模块。initramfs 优先从选中的根里的 `/usr/lib/modules/<内核版本>/android` 加载（`psl.dlkm=auto`），所以把这部分模块放进槽镜像，它们就和系统一起更新、一起回退。原厂模块不能放进我们发布的镜像，只能由安装工具在设备上从它自己的 `vendor_dlkm`/`system_dlkm` 复制进去。

**现在加上的**：接口版本检查。initramfs 有一个接口版本 `PSL_INITRAMFS_API`（写进 `/run/psl/state` 的 `INITRAMFS_API`），镜像在 `image-info` 里声明它要求的最低版本（`rootfs.conf` 的 `ROOTFS_MIN_INITRAMFS_API`），更新包的 `manifest` 带着它（`MIN_INITRAMFS_API`）。`psl-update install` 拒绝要求比设备上的 initramfs 更新的包，并提示先更新 init_boot。这只是安装时的检查：用别的办法写进槽里的镜像，initramfs 启动时不检查（启动不了会按 §11.6 回退）。

**AVB 把能做的事限制在哪里**（依据 [`research/reverse-engineering/partitions-avb-notes.md`](../../research/reverse-engineering/partitions-avb-notes.md)，没有在真机上确认）：

| 设备状态 | boot / init_boot / vendor_boot 能不能换 | 对随槽更新意味着什么 |
|---|---|---|
| 锁定 | 不能。`init_boot`、`vendor_boot` 的哈希在顶层 vbmeta 里，`boot` 有 OEM 密钥的签名，ABL 都会校验 | PSL 根本启动不了，谈不上更新 |
| 解锁（orange） | 能，ABL 不拦（校验出错也继续启动）；稳妥起见配一个 `--flags 2` 的顶层 vbmeta | 技术上 Linux 里可以写这三个分区，但没有校验、也没有 ABL 层面的回退保护，写坏一个就要靠 fastboot 或 EDL 救 |
| 解锁后刷自定义密钥再锁回去（yellow） | 只能换成用自己的密钥签过的 | 才有完整的信任链和 rollback index；ABL 支不支持没有确认 |

**为什么不直接把 PSL 的槽对应到 Android 的 `_a`/`_b`**：`_b` 一侧的 `boot_b`/`init_boot_b`/`vendor_boot_b` 是 Android 自己的 OTA 要用的（Virtual A/B 更新时写非活动槽）。拿它装 Linux 的内核，Android 就不能再 OTA；而且“回 Android”这条路（同一个内核、同一个 init_boot 里的 `/init.android`）要求内核能带起 Android，也就是原厂内核。

所以按阶段分三种做法：

1. **用原厂内核的阶段（现在）**：`boot`、`vendor_boot` 不动，PSL 只占 init_boot 里的一段 ramdisk。内核和第一阶段模块不更新（它们本来就是原厂的）。initramfs 保持小而稳定，接口有不兼容的改动时提高接口版本，由上面的检查挡住不匹配的组合。更新 initramfs = 重新生成并刷写当前 Android 槽的 `init_boot`（安装工具的事，不是 `psl-update` 的事）。Android 做过 OTA 之后活动槽换了，新槽的 `init_boot` 是原厂的，PSL 要重新装进去。
2. **自编内核、Android 仍要能启动的阶段**：做不到两全。自编内核带不起原厂 vendor 模块（见本机私有数据目录里迁移前的内核工作副本 `legacy/kernel/README.md`，不在仓库里；参见 [docs/workspace.md](../../docs/workspace.md)），换了 `boot` 之后 Android 就启动不了。只能把 ABL 的两个槽分给两个系统：`_a` 留给 Android（原厂 boot/init_boot/vendor_boot/vbmeta 原样），`_b` 给 Linux。切换系统 = 切换 ABL 的活动槽。代价：Android 不能再 OTA；Linux 的启动链只有一份，更新它不是 A/B 的。ABL 自己有槽的重试计数，Linux 一侧连续启动失败会退回 `_a`（Android），算是一条保底的路，但行为要在真机上确认。
3. **要让内核也真正 A/B**：把内核、模块、initramfs 都放进槽镜像（`/usr/lib/modules/<版本>/` 下），`boot_b` 里只留一个很少改动的“引导内核” + initramfs，它选好 PSL 的槽之后 `kexec` 进槽里的内核。这样内核跟着槽更新和回退，`boot_b` 几乎不用再刷。前提：引导内核要有 `KEXEC`（原厂 GKI 没有：`# CONFIG_KEXEC is not set`，所以只能在自编内核阶段做）；高通平台上 kexec 之后外设、协处理器和 hypervisor 的状态能不能接上是未知数，必须在真机上试。

三种做法里，只有第 1 种的检查部分写了代码；第 2、3 种只是设计。

## 12. devtools 发现的 3 个问题：根因、修复、回归测试

| 问题 | 根因 | 修复 | 回归测试 |
|---|---|---|---|
| `pacman.conf` 里有一个永远同步不上的 `[aur]` | 镜像用的是 ALARM 软件包自带的 `pacman.conf`，里面有 `[core] [extra] [alarm] [aur]` 四个仓库；而锁文件只锁了前三个（`rootfs.conf` 的 `ALARM_REPOS`）。目标按锁定快照装包时 `[aur]` 没有数据库，`pacman -Q` 每次为它报一条警告，devtools 只好过滤输出 | `mkrootfs.sh` 构建时把 `pacman.conf` 里不在 `ALARM_REPOS` 中的仓库段整段删掉，并当场核对剩下的仓库列表等于 `ALARM_REPOS`，不等就构建失败 | `verify.sh`：`pacman-conf --repo-list` 必须正好是 `core extra alarm`、文件里没有 `[aur]`；`pacman -Sy` 之后 `pacman -Q` 不能有任何 `warning` |
| ext4 镜像被原地改写，构建或使用之后输出变了 | `mkrootfs.sh` 用 `cp` 把新镜像写到 `/out` 下的同名文件：inode 不变，内容先截断再写回。构建期间读它的人读到半截；对它做的 APFS 克隆每次重建后都要重新占一份空间，哪怕内容一样；清单文件也是直接 `>` 写进 `/out`。使用阶段（验证、素材、QEMU）本来就只用副本，这次加了检查来保证 | 新增 `rootfs/in-container/publish.sh`：产物先在容器里的暂存目录生成，发布时**内容相同就完全不动**（inode、mtime 不变），**内容不同就写临时名再 rename**（新 inode，已打开旧文件的进程继续读到旧内容）。镜像设成 0444。镜像先发布、`SHA256SUMS` 最后发布 | `verify.sh`：publish 的两条路径各一项（inode/mtime 不变；rename 后旧硬链接和已打开的句柄仍是旧内容、不留临时文件）；镜像是 0444 且构建脚本里没有往 `/out` 的 `cp`。`run-all.sh`：第二次构建后两个镜像的 inode 和 mtime 与第一次相同（`IMAGES-UNTOUCHED`）；全部测试跑完后再核对 `SHA256SUMS` 和 inode（`OUTPUT-INTACT`） |
| zram 启动脚本重复执行会出问题 | `zram-swap start` 不是幂等的：已经有 zram 交换时再执行，会跳过在用的设备、`hot_add` 一个新的再配一遍；上次执行在“设了 disksize 之后”失败的话，那个设备永远不会被复用，每重试一次多一个设备。另外它等 mdev 建设备节点最多 5 秒，负载高时（TCG）等不到就失败，这正是 devtools 要加“失败自动重试”的原因 | 重写 `usr/lib/psl/zram-swap`：已有 zram 交换就直接返回 0；配置过但没在用的设备先 reset 再复用；设了 disksize 之后任何一步失败都把设备 reset 回未配置状态再退出；设备节点不再干等 mdev，等不到就按 sysfs 的设备号自己 `mknod`；`stop` 把配置过但没在用的设备也 reset | `verify.sh`：用伪造的 sysfs 跑 4 种情况（已在用、半途失败的设备复用且失败时自己收拾、节点自己建、stop）。QEMU T1：真实内核上再 `start` 一次、`systemctl restart psl-zram`、手工造出“设了 disksize 没成为交换”的状态后再 `start`，三次都返回 0，zram 设备始终 1 个、交换 1 个 |

devtools 模拟器里给 `psl-zram.service` 加的“失败自动重试”drop-in（`devtools/DESIGN.md` §4.3、`devtools/psl/emu.py` 的 `ZRAM_DROPIN`）现在不需要了；留着也无害，因为 `start` 已经幂等。镜像里 `pacman -Q` 的警告过滤（`devtools/psl/devkit.py`）同样可以去掉。这两处是 devtools 的文件，这里没有改。

**对使用方可见的变化**：`out/rootfs/` 下的两个镜像现在是只读文件（0444），要改必须先复制；内容没变的重建不会更新它们的修改时间；多了 `verity.info`，`build-info.txt` 多了 `image_version`、`erofs_data_size`、`verity_root_hash`。`psl-rootfs-aarch64.erofs` 的格式变化见 §11.2。

## 13. A3（libhybris）和图形会话的集成（2026-12-11）

目标是模拟环境里“从启动到显示”的整条链路：rootfs 要带上合成器、Monado 和 libhybris。依据 [`stages/hybris/README.md`](../hybris/README.md) §10 和 [`compositor/README.md`](../../compositor/README.md) §5.1。测试内核没有变，仍然按原厂 GKI 的配置（没有 devtmpfs、VT、PID/用户命名空间）。

### 13.1 改了什么

| 项 | 内容 |
|---|---|
| 仓库包 | `packages.txt` 加了 `sway wayland libglvnd mesa vulkan-icd-loader vulkan-swrast openxr foot grim libdrm libusb`。用 `build-rootfs.sh --relock-keep`（新增）解析：**不刷新同步数据库**，原有 177 个包版本不变，新增 76 个，共 253 个 |
| 本地包 | `rootfs/local-packages.txt`（新增）：不在 ALARM 仓库里、由 `work/` 下别的目录构建的包，每行“包名 sha256 路径”。构建时按路径取文件、核对 sha256、`pacman -U`；文件不在或哈希不符就停。现在 5 个：`android-headers` 16.0.0.r1-1、`libhybris` 0.1.0+r2026.06.24.g7079712-1、`psl-hybris` 0.1.0-1（`hybris/out/pkg`），`monado-pico` 25.1.0-4、`psl-compositor` 0.1.0-4（`compositor/out/repo`）。都是开源代码编的，不含原厂文件 |
| 默认用户 | 改成在装本地包之前建：`psl-compositor` 的 sysusers 规则 `m psl video` 在用户不存在时会自己建一个 UID 不是 1000 的 `psl`。`psl` 现在在 `wheel` 和 `video` 组 |
| 可复现 | `/var/cache/fontconfig` 的内容每次生成都不同，镜像里清空，首次用到字体时重建 |
| initramfs | `psl_partsets` 新增 `map_android_parts`：把 Android 的 `system`、`system_ext`、`product`、`odm`（`psl-init.conf` 的 `PSL_ANDROID_MAP`）映射成只读 dm 设备 `/dev/mapper/<名字><槽后缀>`，不挂载，给 rootfs 里的 `psl-android-mount` 用；分区不存在不算错；回 Android 前照常拆掉。`vendor` 原来就映射并挂载 |
| 没有改的 | 合成器要的 `/etc/psl/compositor.conf` 落在 `/etc` overlay 上、更新时保留：`update-keep.conf` 里本来就有整个 `psl` 目录。`seatd` 只是依赖，没有启用。Android 容器和挂载单元装了但没有启用 |

合成器单元在没有显示设备时不启动，这个条件在 `psl-compositor` 包自己的单元里（`ConditionPathExistsGlob=/sys/class/drm/card[0-9]*`，排在 `psl-devnodes` 之后）。集成过程中用的是 0.1.0-2，它没有这个条件：stageA 的测试内核没有显示设备，sway 每两秒崩溃重启一次、永不停止（系统状态仍是 running，所以场景照样通过，是看日志发现的）。stageA 一度加过 drop-in，包里有了条件之后删掉了。

### 13.2 验证

- 容器验证新增 8 项：仓库包都在；本地包的版本与清单一致、文件都在、全部依赖满足；libhybris、垫片、Monado、sway 的动态链接；`seatd` 没启用、合成器单元随 multi-user 启动、`psl` linger、OpenXR 运行时指向 Monado；`psl` 是 UID 1000 且在 `wheel`、`video` 组；合成器单元带 DRM 条件且 stageA 没有叠 drop-in；Android 容器单元没有启用。
- QEMU T1 新增断言：没有显示设备时合成器 `inactive`、重启 0 次、日志里没有它退出或失败的记录；linger 生效、`user@1000` 在运行、`seatd` 没有运行；`system_a`、`odm_a` 被映射成只读设备（测试盘里 `odm_a` 的 LP 属性故意是可写的），`system_ext`、`product` 不存在时只记日志。
- 全套结果见 §8、§11.9：rootfs 两次构建逐位相同，80/80、31/31、26/26、QEMU 27/27、原厂 init 交接 2/2。
- **stageA 自己没有验证出图**：测试内核没有 DRM。出图（window / lease 两种模式）由 `compositor/` 在它自己的测试内核上、以这份 rootfs 为基础验证；libhybris 加载原厂库由 `stages/hybris/` 验证。

### 13.3 已冻结的输入（2026-12-11）

下面这些定稿了，非必要不再改；要改先通知 devtools 和合成器。

| 文件 | sha256 |
|---|---|
| `rootfs/packages.txt` | `f92b30951f8192be877afda6c754c0383117b7842b49a7c76d1be6e8bc1e6699` |
| `rootfs/packages.lock`（253 个包） | `fbc92181f82abac85861b4e84c04b58f7812bd6c0213997d5198d75b90efff1f` |
| `rootfs/local-packages.txt`（5 个包） | `25ab27faa4abadffa18f260145054760cf4d4f20e54b12b87ba5a4dc98383d54` |
| `rootfs/rootfs.conf` | `65d967c41f72357f7661d07ceb6048607b65b0099c56a0244af27207e6874c65` |
| `rootfs/overlay`（72 个文件；每个文件“路径 + 内容 sha256 + 权限”排序后的总哈希） | `0c5c2c11c978afd8a1710b544aff2303bcaaf266b1291546b663e8d31a95917c` |
| `out/initramfs/psl-initramfs.cpio.lz4` | `162d9075075c49821e2e81c3b54566af295e1e450278555b13f70df5eb891c22` |
| `out/rootfs/psl-rootfs-aarch64.ext4` | `78a4cca7b9fea4f38cd2c59ac45fa6ea4f2a02b81e95693c0bdf47770b8bddcd` |
| `out/rootfs/psl-rootfs-aarch64.erofs` | `d0a307f4efb730f63b6ed852e8f2f7b7765581a0cf00b6c3aee9f4cd3c9ea9e4` |

本地包按文件名和 sha256 固定：`hybris/out/pkg`、`compositor/out/repo` 里对应的文件被删或被改，stageA 的构建会停下来。

### 13.4 没做的

- libhybris、Android 容器在 stageA 的 QEMU 里没有运行过（没有原厂分区的素材；只验证了包装上了、单元没有自启动、Android 分区被映射出来）。
- 合成器清单里的可选项“把图形会话起来了算进启动成功的条件”没有做：那样没有显示设备时每次启动都会被算成失败。
- 镜像变大的影响没有处理：槽镜像从约 395 MiB 到约 614 MiB，`vulkan-swrast` 和 `llvm-libs` 是软件渲染用的，真机的 GPU 驱动确定之后可以去掉。

## 14. M5.8：Builder VM 后端（不用 Docker，2026-12-12）

构建脚本默认在 **Builder VM** 里运行（Mac 上原生 QEMU 里的 Arch Linux ARM 构建机，见
[`devtools/docs/builder-vm.md`](../../devtools/docs/builder-vm.md)），QEMU 场景直接用 Mac 上的 Homebrew QEMU。
`PSL_BUILD_BACKEND=docker` 仍走原来的 Docker 路径。两条路径用**同一份** in-container 脚本、同样的判据，产物放在同一个位置。

### 14.1 用法

命令和以前一样（经构建副本：`python3 tools/workspace.py run stageA/<脚本>`）。宿主要求：Homebrew 的 `qemu`、`gnupg`
（`gpgv`）、`coreutils`（QEMU 场景要 GNU `timeout`、`dd`、`cp`），以及初始化好的 Builder VM（`psl builder init`）。
`PSL_BUILDER_DIR` 选虚拟机实例（默认 `WORK/builder`）；虚拟机没开时作业自动开机、做完关机，已经开着就直接用。

| 脚本 | Builder VM 里怎么跑 |
|---|---|
| `kernel-test/build-test-kernel.sh` | `builder/job.sh kernel`：虚拟机自己的工具链（GCC 16.1.1、binutils 2.46），挂载点和容器相同（`/src /cache /build /out`），构建树在虚拟机缓存盘 `/var/cache/psl/build/stagea-kbuild`（相当于 docker 卷 `psl-stagea-kbuild`） |
| `rootfs/build-rootfs.sh` | `builder/job.sh rootfs`：宿主上用 `gpgv` 和 Builder VM 固定的同一把 Arch Linux ARM 构建密钥核对引导 tarball（不再 `docker import`）；虚拟机里把**同一个 tarball** 解成目录当作 `psl-alarm-host` 镜像，每次运行一层新的 overlay（和容器一样，改动不留下），原样运行 `mkrootfs.sh`。结果先取回暂存目录，再按 `publish.sh` 的规则发布到 `out/rootfs`（内容没变的文件不动） |
| `rootfs/verify-rootfs.sh`、`initramfs/test/psl-tool-test.sh`、`initramfs/test/make-assets.sh` | `builder/job.sh alarm`：同一个 `psl-alarm-host` 替身、同样的挂载点、同一段脚本。`verify-rootfs.sh` 要挂 erofs 的两项、`psl-tool-test.sh` 的 6 项 veritymap 设备测试在阶段 A 测试内核的设备虚拟机里跑（§14.2），所以它们要先有测试内核 |
| `initramfs/build-initramfs.sh` | `builder/job.sh initramfs`：按 `initramfs.conf` 的 Debian 快照 `debootstrap` 出的 chroot（相当于 `debian:bookworm`），原样运行 `build.sh`。合并原厂 init_boot（仅本地）时，宿主先把原厂 init_boot 和 AOSP 工具复制到 WORK 下的暂存目录（虚拟机看不到 WORK 外面的链接目标），用完删掉 |
| `initramfs/test/local-stock-handoff.sh`（仅本地） | 不进虚拟机：在 Mac 上直接用 Homebrew QEMU 运行 `in-container/local-stock-handoff.sh`（`PSL_QEMU_ACCEL` 同下）：L1、L2 **2/2 通过**（和 Docker 相同） |
| `initramfs/test/run-tests.sh` | 不进虚拟机：在 Mac 上直接运行 `in-container/qemu-tests.sh`（Homebrew `qemu-system-aarch64`）。`PSL_QEMU_ACCEL=hvf`（默认，`-cpu host`）或 `tcg`（`-cpu max`，和容器里一样的确定性模拟） |

`builder/vrun.sh` 是虚拟机里“`docker run`”的替身：每次一个新的挂载命名空间（`sudo unshare -m`），按 `-v` 绑定挂载；
`--root 目录` 时以 overlayfs 把目录当容器镜像（上层是这次运行的临时目录），挂好 `/proc /sys /dev`，换上虚拟机的
`/etc/resolv.conf`。阶段 B 和合成器的内核构建也用它。`builder/compare-trees.py` 比较两个产物目录（下面的对照都用它）。

### 14.2 和 Docker 产物的对照

参照物是迁移前 Docker 构建的产物（复制在构建副本的 `m58-ref/docker/` 下）。复现：两种后端各构建一次，然后
`python3 stages/stageA/builder/compare-trees.py <Docker 产物目录> <Builder VM 产物目录> --config`。

| 产物 | 结果 | 差异的原因 |
|---|---|---|
| rootfs（`out/rootfs`） | **ext4 和 erofs 镜像逐字节相同**（`78a4cca7…`、`d0a307f4…`，就是 §13.3 冻结的哈希），`packages.manifest`、`tree.sha256`、`verity.info`、`SHA256SUMS` 等 11 个文件相同；重建没有改动已发布的镜像（inode、mtime 不变） | `build-info.txt` 只差 `built_at`；`tree.list` 有 5 行不同：构建时那个文件系统上的**目录大小**（`/usr/include` 20480 对 16384 等，ext4 目录块的分配次序不同），镜像里的目录由 `mkfs.ext4 -d` / `mkfs.erofs` 自己重建，不受影响。多了 `builder-toolchain.txt`（虚拟机内核和包版本） |
| 测试内核（`out/test-kernel`） | 同样的 539 个模块（文件清单相同）；`kernelrelease` 相同（`6.12.58`）；`modules.dep`、`modules.alias`、`modules.symbols`、`modules.softdep`、`modules.order`、`modules.builtin`、`modules.builtin.modinfo`、`modules.devname` 逐字节相同（模块之间的依赖、别名、导出符号都没变）；Image 和每个 `.ko` 不同 | 编译器不同：Docker 是 Debian bookworm 的 `gcc 12.2.0-14+deb12u1` / binutils 2.40，虚拟机是 Arch Linux ARM 的 `gcc 16.1.1 20260430` / binutils 2.46。配置只差 18 个由工具链探测出来的符号（`CC_VERSION_TEXT`、`GCC_VERSION`、`AS_VERSION`、`LD_VERSION`、`PAHOLE_VERSION`、`CC_HAS_ASM_GOTO_OUTPUT`、`GCC_ASM_GOTO_OUTPUT_BROKEN`、`GCC_PLUGINS` 等），GKI 对齐的断言全部照样成立；Image 小了 1.3 MiB（24 420 864 对 25 801 216 字节）。虚拟机的 depmod（kmod 34）多生成一个 `modules.weakdep` |
| initramfs（`out/initramfs`） | **4 个文件全部逐字节相同**：`psl-initramfs.cpio.lz4`（`162d9075…`，§13.3 冻结的哈希）、`psl-tool`（`545d53cb…`）、`SHA256SUMS`、`build-info.txt`；`build-deps.txt`（快照里装上的 busybox-static、e2fsck-static、gcc、libc6-dev… 的版本）相同。仅本地的 `local-only/init_boot.psl.img`（`f655157e…`）和合并后的 ramdisk（`340ed8bc…`）与 12-11 那次 Docker 构建的哈希（`logs/initramfs-build.log`）相同 | 两边是同一个 Debian 快照（bookworm `20261201T000000Z`）装出来的同一套包，`build.sh` 原样运行 |
| QEMU 素材（`out/qemu-assets`） | 由上面两项生成；A/B 场景用到的 root hash 每次构建都不同（素材里的镜像带随机内容的 canary），Docker 路径也一样，所以不比哈希，比 QEMU 场景的结果 | — |

其它判据（Builder VM 后端，2026-12-12）：

| 检查 | 结果 | 说明 |
|---|---|---|
| ash 单元测试（`build-initramfs.sh` 里） | 31/31 | 和 Docker 相同 |
| psl-tool 单元测试 | **32/32** = 容器里 26/26 + 设备虚拟机里 veritymap 设备测试 6/6 | 容器部分和 Docker 相同（Docker 是 26/26，6 项设备测试因为 Docker Desktop 的内核没有 `DM_VERITY` 跳过，由 QEMU T27 跑）。Builder VM 的内核有 dm-verity 但没有 EROFS：直接在里面跑，第 3 项（经 dm-verity 挂载 erofs）失败，第 5 项（root hash 不对时挂不上）会因为根本挂不了 erofs 而“通过”，不算数。所以这 6 项整组推迟：容器里照常生成 `v.erofs`/`v.env`，连同 `psl-tool` 和 `verity-dev-tests.sh` 放进 ctl 盘，用 `rootfs/in-container/erofs-vm-pack.sh` 打的同一种启动包、阶段 A 测试内核（EROFS、dm-verity、loop 都在内核里）启动，在被测 rootfs 的可写副本（`snapshot=on`）里 chroot 运行同一份 `verity-dev-tests.sh`（判据和说明文字不变，和 T27 同一份）。第 5 项这次是真的：内核报 `metadata block … is corrupted`，erofs 读不出超级块。日志 `logs/psl-tool-test.log`（含设备虚拟机那段）、`logs/psl-tool-test-vdtvm.log`（串口全文） |
| rootfs 验证（`verify-rootfs.sh`） | **80/80**（和 Docker 相同；容器里 78 项 + 设备虚拟机里 2 项） | Builder VM 的内核（Arch Linux ARM 的 `linux-aarch64` 7.3.8）**没有 EROFS**（既不是模块也没编进去），要挂 erofs 的两项不能在容器替身里跑：“psl-update 全流程”（`psl-update` 自己要 `mount -t erofs` 新槽来准备 var，这是产品代码，不能换成用户态解包）和“erofs 与 ext4 内容逐文件一致”（判据是用内核挂载 erofs、逐个文件算 sha256，再和构建时的 `tree.sha256` 比）。这两项改在**设备虚拟机**里跑：阶段 A 的测试内核（EROFS、loop、ext4 编进内核，配置对齐原厂 GKI）+ Mac 上的原生 QEMU，vda 是被测的 ext4（`snapshot=on`，相当于容器里的可写副本 `/tmp/w.ext4`），vdb 是被测的 erofs（只读），vdc 是 `verify.sh` 写出的 ctl 盘。跑的是**同一个** `updtest`（`chroot` 进被测 rootfs 运行）和**同一条** `find … \| sort -z \| xargs -0 sha256sum` + `diff -q`，用的是 rootfs 自己的工具；说明文字也是同一份。和 Docker 唯一的不同是 erofs 由测试内核的驱动挂载，而 Docker 用的是 Docker Desktop 的内核——测试内核更接近设备上的原厂 GKI，所以这样更贴近判据本意。不选 `fsck.erofs --extract`：它是用户态解压，测不到内核能不能挂载、读对，`psl-update` 那一项也根本绕不开内核挂载。逐文件比较是 39 002 个文件，和 Docker 那次相同。实现：`rootfs/in-container/erofs-vm-pack.sh`（打启动包：rootfs 自己的静态 busybox、测试内核的 `virtio_blk.ko`、`/init`；`/dev` 照 PSL initramfs 的 `psl_devfs` 补 devpts、`/dev/fd` 等）、`erofs-vm-check.sh`（虚拟机里跑的两项）、`verify.sh` 的 `PSL_VERIFY_EROFS_DIR`（不设时和以前完全一样），日志 `logs/verify-rootfs-erofsvm.log`。另外两处为虚拟机调整过：`/out` 先复制到虚拟机缓存盘上再挂进去（9p 上的文件做 loop 设备读出来不对，veritysetup 会失败），`systemd-nspawn` 加 `--private-network`（`PSL_NSPAWN_NET`；容器和虚拟机共用网络命名空间，被测系统的 sshd 抢不到 22 端口） |

### 14.3 QEMU 场景（Mac 原生 QEMU 11.1.4，HVF）

用 Builder VM 构建的测试内核、rootfs 和素材，`run-tests.sh` **27/27 通过**，总共 14 分 42 秒（`logs/qemu/`）。
普通场景 T1–T3、T8、T9、T16 各约 33 秒（Docker 里 TCG 要几分钟）；A/B 场景 T18 72 秒（Docker 243 秒）、T22 108 秒（403 秒）、
T25 102 秒（289 秒）。`PSL_QEMU_ACCEL=tcg`（原生 QEMU 的 TCG，`-cpu max`，和容器里一样的模拟方式）也试过：T1 通过，66 秒。

第一次在 HVF 下跑，T19、T20、T22、T23、T25 各有一次启动缺了最后的 `PSL-BOOTTEST done`：测试 rootfs 里的
`boottest` 经一个异步的 `>(…)` 转写进程把每行同时写到 stdout 和 kmsg，打完 `done` 立刻 `systemctl poweroff`，
关机抢在转写进程之前，最后几行到不了串口（TCG 慢，碰巧来得及）。修法在 `in-container/mkassets.sh`：打完 `done`
先关掉管道、等转写进程结束（最多 10 秒）再关机。判据没改，重新生成素材后 27/27。

M5.9 的干净检出回归里 T22 失败过一次（26/27）：b2 原来是“串口出现「准备槽 1 的 var」后 0.5 秒 `kill -9`”，这个时长是按
Docker 时代的 TCG 定的；HVF 下整个准备 var 的步骤在 0.5 秒内就做完了（`install-vdb rc=0`），槽 1 装好并成了默认槽，
b3、b4 的期望全对不上（主树那次 27/27 是碰巧赶上）。现在断电点是确定的，和 b1 一样用注入的停顿点：测试 rootfs 的
`boottest` 新增步骤 `installvarcut-<盘>`，在 PATH 最前面放一个只打标记（`PSL-BOOTTEST var-stalled`）、不返回的 `rsync`
替身再调 `psl-update install`。psl-update 本身没改（它用调用者的 PATH），于是新槽的 var 已经 `mkfs`、挂上、拷进新镜像自带的
`/var`，停在第一个 rsync（把当前 `/var` 盖上去）处；宿主见到标记 1 秒后断电。实测标记比「准备槽 1 的 var」晚 0.03 秒出现，
可见原来的 0.5 秒在 HVF 下根本卡不住。判据没改（b2 之后照常从槽 0 启动、槽 1 是 `empty`、默认槽没变，b3、b4 同前），
Docker/TCG 路径用的是同一份脚本。T22 在 HVF 下连跑三次都通过（111、109、107 秒），之后全部 27 个场景 27/27（14 分 51 秒）。

### 14.4 实测耗时（2026-12-12，Apple M4，Builder VM 4 CPU / 4096 MB）

| 步骤 | 耗时 | 说明 |
|---|---|---|
| `build-test-kernel.sh`（从零构建） | 作业 521 秒，整条命令 8 分 43 秒 | Image + 539 个模块，`-j4` |
| `build-rootfs.sh` | 作业 226 秒，整条命令 4 分 49 秒 | 含第一次解开引导 tarball（约 1 分钟）；之后的重建不用再解 |
| `build-initramfs.sh`（含原厂合并） | 作业 65 秒，整条命令 1 分 14 秒 | 含第一次 `debootstrap` 和快照里的 `apt-get`（约 60 秒）；Debian 的 chroot 留在缓存盘上，下次直接用 |
| `psl-tool-test.sh` | 作业 104 秒；加上设备虚拟机后整条命令 50 秒 | 容器部分 26 项 + 设备虚拟机 6 项（约 10 秒）；后来那次虚拟机缓存盘上已经有解开的引导 tarball |
| `verify-rootfs.sh` | 整条命令 2 分 54 秒 | 容器部分作业 160 秒（含 `pacman -Sy` 联网和 nspawn 启动），设备虚拟机约 10 秒 |
| `make-assets.sh` | 作业 373 秒（重跑 311 秒） | 素材约 11 GiB（稀疏）；平时用不到，可以删，要跑 QEMU 场景时重建 |
| `run-tests.sh`（HVF） | 14 分 42 秒（T22 改成停顿点断电后 14 分 51 秒） | 27 个场景 |

### 14.5 限制和注意事项

- **磁盘**：虚拟机的缓存盘是宿主上的稀疏文件，客体里删掉的块要 `fstrim` 才还给宿主。每个作业结束时 `job.sh` 会
  `fstrim /var/cache/psl`；`mkassets.sh` 在 lpmake 写完整块的零之后马上 `fallocate -d` + `fstrim`。即便如此，
  `make-assets.sh` 在虚拟机里还要十几 GiB 临时空间，宿主上至少留 20 GiB 再跑。
- `psl builder job --collect` 在 macOS 上用 Python 的 `shutil.copy2`，**稀疏文件会写成实际大小**（4 GiB 的 rootfs
  镜像、整盘镜像）。所以 rootfs 和 QEMU 素材不用 `--collect`，由 `env.sh` 的 `vfetch` 从作业输出目录用 APFS 克隆
  （`cp -c`）取回。
- 9p 共享上的文件 loop 挂载只能只读、软链接读不了 xattr（`mkfs.erofs` 失败），所以 QEMU 素材的 `/out` 先放在虚拟机的
  缓存盘上，做完再逐项拷出来（拷一项删一项再 `fstrim`）。
- `PSL_WITH_STOCK_MODULES=1`（把原厂模块放进 rootfs）只支持 Docker 后端：原厂 fs 目录不在 WORK 里。
- `stock-dryrun.sh`、`probe-mkinitcpio.sh`（要原厂文件、只在本地用，不在 `run-all.sh` 里）还没迁，仍用 Docker。
- `KERNEL_VARIANT=fhandle|devtmpfs|base` 的诊断内核走同一条路径，但这次没有在虚拟机里编过。
