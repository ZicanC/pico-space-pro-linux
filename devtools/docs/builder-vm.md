# Builder VM（M5.7）

Mac 上用原生 QEMU（Homebrew `qemu-system-aarch64`，`-accel hvf -cpu host`）运行一台 Arch Linux ARM 虚拟机，专门做
Linux 构建。初始化、启动、构建、导出、交给设备虚拟机安装，整条路都不用 Docker。实现在
[`psl/builder.py`](../psl/builder.py)，固定输入和客体脚本在 [`builder/`](../builder/)。M5.8 会把内核、RootFS、SDK、
Monado 这些构建迁到这台虚拟机上。（2026-12-14 已完成：内核、RootFS、SDK、Monado、合成器和桌面的构建都默认在这台虚拟机上，
见文末“迁移进度”；`psl build system` 一次构建只开一次机（`f743ef6`）。）

（实测数字和对照结果见文末，写于 2026-12-12。）

## 用法

经构建副本运行（和其他 `psl` 命令一样）：

```bash
python3 tools/workspace.py psl builder init
```

| 命令 | 作用 |
|---|---|
| `psl builder init [--cpus 4] [--mem 4096]` | 第一次初始化：核对基础镜像，造磁盘，在虚拟机里解包、按 `packages.lock` 离线装工具链，完成后关机 |
| `psl builder start` / `stop [--if-idle]` | 后台启动（SSH 就绪才返回）/ 经 QMP `system_powerdown` 关机。`--if-idle`：还有别的作业或 shell 在用时不关，退出码 3 |
| `psl builder status [--json]` | 是否运行、各磁盘镜像实际占用、缓存盘内容、ccache 命中、锁是否一致 |
| `psl builder shell [命令…]` | SSH 进虚拟机（用户 `psl`，免密 sudo）；带命令时执行后返回 |
| `psl builder rebuild [--refetch]` | 删掉根盘、缓存盘、内核和 SSH 密钥，从固定输入重新初始化；`--refetch` 连下载的基础镜像和包文件也删掉重下 |
| `psl builder lock` | 联网解析 `packages.txt`，重写 `packages.lock`（会删掉并重建虚拟机） |
| `psl builder job [--start] [--collect 目录] <脚本> [参数…]` | 在虚拟机里运行 WORK 里的一个脚本（M5.8 迁移构建的共同一步）：当前目录 `/psl/src`（WORK，只读），环境变量 `PSL_SRC`、`PSL_OUT=/psl/out/jobs/<名字>`（开始时为空）、`PSL_IN_BUILDER=1`；`--collect` 成功后把 `PSL_OUT` 的内容拷回 WORK 下的目录；`--start` 没运行时先启动、完了关机。选项写在脚本前面 |
| （磁盘） | 根盘和缓存盘是稀疏镜像：`discard=unmap,detect-zeroes=unmap`，关机前和每个作业后在客体里 `fstrim -a`，删掉的块还给宿主；宿主剩余空间低于 `PSL_BUILDER_MIN_FREE_GB`（默认 8）时拒绝启动。`job --collect` 用 APFS 克隆（`cp -c`）取回，稀疏文件不会变满 |
| `psl builder sdk-run [-v 宿主:容器[:ro\|rw\|out\|bind]] [-v 名字:容器:vol] [--root] [--net] -- 命令…` | 在 SDK 根上的一次性 chroot 里运行命令（`psl sdk run` 的底层）；`bind` 像 docker 的可写绑定挂载（不先拷，只把改过、新建、删掉的写回宿主目录）；`vol` 是虚拟机缓存盘上留着的目录 `/var/cache/psl/vol/<名字>`，相当于 docker 的命名卷（`psl monado test` 的增量构建目录用它）。宿主这边被中断（Ctrl-C、SIGTERM）时，虚拟机里的这次运行也随之停掉（2026-12-14 起；以前 ssh 断了它还会跑完） |
| `psl builder build <配方目录> [--ccache]` | 在虚拟机里按基础仓库的流程构建一个配方（例如 `local/pkgs/psl-copro-sim`），导出到 `export/` |
| `psl builder verify <包或清单>` | 核对导出的包：sha256、大小、`.PKGINFO` 里的名字和版本与清单一致 |
| `psl builder handoff <包或清单>` | 启动设备虚拟机（桌面测试镜像，`snapshot=on`），校验后 `pacman -U`，检查版本和每个文件 |
| `psl builder compare <包A> <包B>` | 比较两个包：成员清单、权限、属主、各文件 sha256，`.PKGINFO`/`.BUILDINFO` 的差异 |

宿主要求：Homebrew 的 `qemu`（HVF）、`e2fsprogs`（keg-only，固定路径 `/opt/homebrew/opt/e2fsprogs/sbin`，
`PSL_E2FS_SBIN` 可改）、`gnupg`（`gpgv` 核对签名）、`zstd`（读包）。系统自带的 `ssh`、`ssh-keygen`、Python 3.9+。

## 固定输入

全部在 [`devtools/builder/`](../builder/)，进仓库：

- **`base.json`**：基础镜像。Arch Linux ARM 官方的 `ArchLinuxARM-aarch64-latest.tar.gz`。这个 URL 总是指向最新的包，
  所以固定的是实际下载的那个文件：大小、sha256、`.md5`、分离签名 `.sig` 的 sha256、上游 `Last-Modified`。签名用
  **Arch Linux ARM Build System** 的密钥核对，指纹 `68B3537F39A313B3E574D06777193F152BDBE6A6` 写在 `base.json` 里，
  公钥本身在 `archlinuxarm-build-key.asc`（最小导出）。`gpgv --status-fd` 的 `VALIDSIG` 主密钥指纹必须等于固定指纹。
  上游换了新文件时 init 报错，`psl builder init --update-pin` 在签名核对通过后改写 `base.json`，之后要 `psl builder lock`。
- **`packages.txt`**：在基础镜像上要装的包：`base-devel gcc llvm clang lld e2fsprogs erofs-utils python ccache git zstd`。
- **`packages.lock`**：实际装上的每个包。`P 仓库 名字 版本 文件名 sha256` 是从镜像站下载的包文件；
  `T - 名字 版本 - -` 是基础镜像里本来就是这个版本、没有升级的包。头部记着基础镜像的 sha256（`B`）和
  `packages.txt` 的哈希（`W`），任何一个对不上 init 都拒绝。

**为什么是锁而不是快照**：Arch Linux ARM 没有官方的历史归档（Arch Linux 的 archive.archlinux.org 只有 x86_64；
社区的 ALAA 归档在这台机器上解析不到域名），镜像站只保留每个包的当前版本。所以：

1. `psl builder lock` 联网 `pacman -Syu`（`SigLevel = Required`，签名对 archlinuxarm 钥匙环），把结果写成锁，
   下载的包文件留在本机的输入目录 `WORK/builder/cache/pkgs/`。
2. `psl builder init` / `rebuild` 完全离线：输入目录里的文件先在宿主、再在客体里按锁核对 sha256，经一次性的
   `file://` 仓库安装（`pacman -Syu`，所以替换、依赖解析与联网时相同），最后要求 `pacman -Q` 与锁逐项相等。
3. 输入目录里缺文件时按文件名从镜像站下载并核对 sha256；**镜像站换了版本之后就下不到了**。这时只能用别处留下的
   这些文件（`cache/dl` + `cache/pkgs` 可以整体备份），或者 `psl builder lock` 换一份新锁。
   `rebuild` 默认不删这两个目录（它们是固定输入，不是缓存）；`rebuild --refetch` 删掉后重下，只在镜像站还有这些版本时成功。

## 初始化怎么做（不需要 Docker，不需要 root）

macOS 上解 tar 会丢掉设备节点、属主和 xattr，APFS 默认还不区分大小写（这个基础镜像里有 133 组只差大小写的路径），
所以基础镜像**不在宿主上解开**：

1. 宿主核对基础镜像（sha256 + 签名），用 Python 的 `tarfile` 直接从 tar 流里写一个 newc 格式的引导 initramfs：
   `etc/`、`usr/bin/`、`usr/lib/`（不含固件、内核模块、静态库），属主和权限照 tar 头写，加 `/dev/console` 和
   `/init`（[`guest/stage1-init`](../builder/guest/stage1-init)）。cpio 的头里本来就能写属主和设备号，宿主不需要 root。
2. 宿主用 Homebrew 的 `mke2fs` 造三块盘：空的根盘（`pslbroot`，48G 稀疏）、空的缓存盘（`pslbcache`，32G 稀疏，已有就复用），
   种子盘（`mke2fs -d`，里面是**原样的** tarball 和客体脚本、配置、SSH 公钥）。
3. 第一次启动用基础镜像自带的内核（`boot/Image`，linux-aarch64；virtio-blk、virtio-pci、ext4 都是内置的）和引导
   initramfs。`stage1-init` 在虚拟机里用 bsdtar 把 tarball 解到根盘（设备节点、属主、ACL、xattr 都保留，例如
   `newuidmap` 的 file capability），放进配置服务，`switch_root` 到根盘上的 systemd。
4. [`guest/provision.sh`](../builder/guest/provision.sh)（systemd 一次性服务）：挂缓存盘、初始化钥匙环、按锁装包、
   建用户 `psl`（uid 等于宿主用户，免密 sudo，只允许密钥登录）、删掉默认的 `alarm` 用户并锁住 root 密码、
   写 fstab（缓存盘、三个 9p 共享）、把装好的内核拷到共享目录，然后关机。
5. 之后每次启动直接用导出的内核（`state/boot/Image`），`root=/dev/vda`，不用 initramfs。

**内核的选择**：用 Arch Linux ARM 包里的 `linux-aarch64`，不用仓库里的设备内核（`compositor/out/kernel/Image`）。
理由：它和用户空间、模块来自同一份锁，版本一起固定；Builder VM 要能构建设备内核（M5.8），不能反过来依赖设备内核；
设备内核的 initramfs（stage A）按设备的根分区约定启动，不适合普通的 Arch 系统。

## 目录

`WORK/builder/`（`PSL_BUILDER_DIR` 可以换位置；指向源码检出时拒绝运行）：

| 位置 | 内容 | rebuild |
|---|---|---|
| `cache/dl/` | 基础镜像和 `.sig` | 保留（`--refetch` 删） |
| `cache/pkgs/` | 锁定的包文件 | 保留（`--refetch` 删） |
| `cache/boot/` | 引导内核、引导 initramfs（按基础镜像和 stage1-init 的哈希缓存） | 删 |
| `disks/root.img` | 根盘（系统、工具链） | 删 |
| `disks/cache.img` | 缓存盘，客体 `/var/cache/psl`：`pacman/pkg`（pacman 的 CacheDir）、`ccache/`、`srcdest/`、`build/` | 删 |
| `state/` | SSH 密钥、known_hosts、内核、`builder.json`（初始化记录和耗时）、`init-serial.log` | 删 |
| `run/` | 进程号、QMP 套接字、串口日志 | — |
| `jobs/<作业>/stage/` | 构建输入的规范化副本（只读共享） | — |
| `out/` | 虚拟机可写的共享：`provision/`、`jobs/<作业>/result/` | — |
| `export/` | 导出的包和 `<包>.json` 清单 | — |
| `handoff/` | 设备虚拟机的共享目录和最近一次的结果（`last/`） | — |

共享目录（virtio-9p，`security_model=none`）：

| 标签 | 宿主 | 客体 | 模式 |
|---|---|---|---|
| `pslsrc` | `WORK`（整个构建副本） | `/psl/src` | 只读（QEMU `readonly=on`，客体也按 ro 挂） |
| `psljobs` | `WORK/builder/jobs` | `/psl/jobs` | 只读 |
| `pslout` | `WORK/builder/out` | `/psl/out` | 可写 |

`security_model=none` 加上客体用户 `psl` 的 uid 等于宿主用户：客体内核按宿主的属主做权限检查，`psl` 是文件的主人，
makepkg 写结果目录不需要任何映射；在客体里 chown 成别人的操作被 QEMU 忽略（不会改宿主文件的属主）。
`mapped-xattr` 也能用，但宿主上没有 xattr 的文件在客体里都显示成宿主 uid，和 `none` 没有区别，反而多一层元数据，所以没用。

## 构建、导出、校验、安装

`psl builder build local/pkgs/psl-copro-sim` 走的是基础仓库（`psl repo build`）的同一套步骤，只把“一次性 SDK 容器”换成
Builder VM：

1. 宿主按 `base/versions.lock` 定版本：输入哈希（`baserepo.manifest`）必须等于锁里的值，否则拒绝（版本号由
   `psl repo build --update-lock` 决定）。依赖本仓库其他包的配方现在也拒绝（见“已知限制”）。
2. 宿主把配方和声明的输入复制成规范化副本（`baserepo.stage_inputs`，时间戳 = `SOURCE_DATE_EPOCH`），放在
   `jobs/<作业>/stage/`，再按副本重算一次哈希；`job.json` 与 Docker 路径相同。
3. 客体里把 `/psl/pkgbuild`、`/psl/in`、`/psl/result`、`/psl/lib/psl` 链接到共享目录，然后**原样**运行
   `baserepo.BUILD_SH`（同一个构建目录 `/home/psl/psl-base-build`、同一份 makepkg 配置：zstd -19 单线程、固定打包者、
   `SOURCE_DATE_EPOCH`、`check()` 打开）。`--ccache` 只把其中的 `!ccache` 换成 `ccache`。
4. 宿主不跟结果目录里的软链接，把包复制到 `export/`，写 `<包>.json`：名字、版本、文件名、sha256、大小、配方、
   输入哈希、基础仓库锁里 Docker 构建的版本和 sha256、Builder VM 的身份（基础镜像 sha256、`packages.lock` 的哈希、内核）。
5. `psl builder verify` 重新核对；`psl builder handoff` 把包和清单放进设备虚拟机的 9p 共享，用
   [`device/install.sh`](../builder/device/install.sh) 作为 comptest 场景（`psl.comptest=builder-install`）：
   sha256、`.PKGINFO` 版本、`pacman -U`、`pacman -Q` 版本、`pacman -Qkk`、包里每个普通文件和装上的文件 sha256 相同、
   `copro-sim` 能运行。设备镜像以 `snapshot=on` 打开，不改。

## 已知限制

- **没有官方快照**：见上面“为什么是锁而不是快照”。锁能保证装上的东西逐项相同，但只有本机（或备份）留着包文件时才能重建。
- **构建环境不是一次性的**：现在直接在虚拟机系统里构建（Docker 路径每次是新容器）。`BUILD_SH` 需要装依赖时会装进
  虚拟机本身；依赖本仓库其他包的配方（会改 `/etc/pacman.conf`）被拒绝。M5.8 要换成每次构建一个干净的 chroot
  （由锁定的包生成），再迁 monado-pico、内核这些。
- **与 Docker 构建的包不逐字节相同**：工具链不同（SDK 镜像是 stage A 冻结的 rootfs，Builder VM 是 2026-12 的
  Arch Linux ARM）。详见下面的对照。
- 基础镜像的 `latest` 会变；缓存里的文件被删、上游又换了新文件时，只能 `--update-pin` 换成新的基础镜像。
- 只在 Apple M4 / macOS 26.5.1 / QEMU 11.1.4 上验证过；Linux 宿主（KVM）没有试。

## 实测（2026-12-12，Apple M4，10 核，16 GB，macOS 26.5.1，QEMU 11.1.4 + HVF；Builder VM 4 CPU、4096 MB）

### 耗时

| 步骤 | 耗时 | 说明 |
|---|---|---|
| `psl builder lock`（联网解析，新虚拟机） | 101 s | 第一次启动 94 s：解包 6 s，下载并安装 149 个包约 50 s，写锁和拷贝包文件 30 s |
| `psl builder rebuild`（离线，按锁） | 109–121 s | 宿主核对基础镜像 1.3 s，写引导 initramfs 3.2 s，造盘 3 s；第一次启动 102–112 s（解包 6 s，`pacman -Syu` 安装 80–90 s） |
| `psl builder rebuild --refetch` | 195 s | 重下基础镜像 17 s（829 MB）、149 个包文件 53 s（约 680 MB），其余同上 |
| `psl builder start` | 6.2 s | 到 SSH 可用；`stop`（QMP 关机）1.5 s |
| `psl builder build local/pkgs/psl-copro-sim` | 2.1–3.0 s | 含暂存输入、makepkg（含 `check()` 冒烟测试）、取回和写清单；整条命令 2.4 s |
| `psl builder handoff` | 33 s | 设备虚拟机启动到装完、检查完约 16 s，关机约 16 s |

### 磁盘占用（宿主上实际分配的字节；镜像都是稀疏文件）

| 位置 | 占用 |
|---|---|
| `disks/root.img`（48 G 稀疏） | 4.3 GiB（客体里 `/` 用了 3.4 GiB；初始化末尾 fstrim 之前是 5.2 GiB） |
| `disks/cache.img`（32 G 稀疏） | 1.2 GiB（其中 pacman 包缓存 650 MiB） |
| `cache/dl` + `cache/pkgs`（固定输入） | 791 MiB + 679 MiB |
| `cache/boot`（引导内核 44 MiB + 引导 initramfs 359 MiB，可删，下次 init 重新生成） | 416 MiB |
| 合计 | 约 7.4 GiB |

### 复现和对照（psl-copro-sim 0.1.0-5）

- **Builder VM 内部可复现**：同一台虚拟机连续构建两次，sha256 都是 `6793a9c4d885d1a6…`。干净的 `psl builder rebuild`
  （离线按锁）之后、`rebuild --refetch`（基础镜像和包文件全部重下）之后再构建，仍然是同一个 sha256，18 个成员逐个相同。
- **设备虚拟机安装**：`psl builder handoff` 全部通过：sha256、`.PKGINFO` 版本、`pacman -U`（桌面测试镜像里原来是
  0.1.0-3，装后 `pacman -Q` 是 0.1.0-5）、`pacman -Qkk`、6 个普通文件与包里的 sha256 相同、`copro-sim` 能运行。
- **与 Docker 构建对照**（`base/versions.lock` 里的 `60a302c85c8bbc3c…`，SDK 镜像里构建）：两个包都是 18 个成员，
  **16 个相同**，包括 `usr/bin/copro-sim`、`usr/lib/psl-copro-sim/shim.so` 两个二进制和 `.PKGINFO`；不同的只有：
  - `.BUILDINFO`：它记录构建环境里装着的全部包（`installed = …`）。SDK 镜像装了 305 个包（图形栈、cmake、android-tools
    等），Builder VM 220 个。对结果有影响的工具链在两边版本相同：gcc 16.1.1+r12、binutils 2.46+r70、glibc 2.43+r22、
    pacman/makepkg 7.1.0、fakeroot 1.37.2、zstd 1.6.0、libarchive 3.8.11。其余字段（构建目录、打包者、时间、
    buildenv、options）也相同。
  - `.MTREE`：它记录每个成员的 sha256，`.BUILDINFO` 那一行跟着变；其余各行相同。
  所以两个包的内容（装到系统里的每个文件）逐字节相同，整个包文件的 sha256 不同只是因为构建环境清单不同。想要整包相同，
  需要两边装着完全相同的包集合：M5.8 改成按锁生成一次性 chroot 时，可以让 Docker 和 Builder VM 用同一份包集合。
- `--ccache` 的包与不开 ccache 的包只差 `.BUILDINFO` 里的 `buildenv = ccache` 一行（和 `.MTREE`）。

### 缓存复用

- 重启后缓存盘原样挂回 `/var/cache/psl`：pacman 包缓存（650 MiB）、ccache、源码缓存都在。用 ccache 编译
  `monado-pico/sim/sim.c`（`ccache gcc -O2 -c`）：重启前未命中 1 次，`stop` / `start` 之后同一条命令命中 1 次。
- psl-copro-sim 本身用不上 ccache：PKGBUILD 用一条 `gcc … -o copro-sim sim.c` 同时编译和链接，ccache 把这种调用
  算作“Called for linking”，不缓存（`ccache -s -v` 里 4 次全是这一类）。M5.8 的大构建（内核、Monado）才有收益。

## 迁移进度（M5.8）

### 软件包、RootFS、SDK 和基础仓库（2026-12-12）

不用 Docker 了：`psl sdk build`、`psl repo build|verify|list|sign|key`、`compositor/` 和 `desktop/` 的构建和回归都有
Builder VM 后端，并且是默认的；`PSL_BUILD_BACKEND=docker`（`psl` 命令也可以 `--backend docker`）走原来的容器路径。

- **SDK 根**（`psl sdk build`）：`psl-sdk` 镜像在虚拟机里的等价物，缓存盘上的 `/var/cache/psl/sdk/<id>/root`。stageA 的
  rootfs ext4（与 Docker 底座相同的 tar 参数复制，按 `tree.list`/`tree.sha256` 逐条核对）+ 在没有网络的 chroot 里原样运行
  `sdk/in-container/build-sdk.sh build`。包集合和 `psl-sdk:latest` 相同：305 个包，`/opt/psl-sdk/manifest.txt` 一字不差。
  做法和细节见 [`../sdk/README.md`](../sdk/README.md) 的“Builder VM 后端”，客体脚本
  [`../sdk/in-builder/sdkroot.sh`](../sdk/in-builder/sdkroot.sh)。
- **一次性 chroot**（`psl builder sdk-run`，`builder.sdk_run()`）：SDK 根上叠一层 overlay，新的命名空间，默认没有网络，
  挂载有 `ro`（9p 直接绑定）、`rw`（拷进去、结束后并回）、`out`（开始为空、结束后并回）三种。一次 0.7 秒；虚拟机没开时
  自动开机、用完关机（开关机约 8 秒）。`psl repo build` 整条命令只开一次机。
- **基础仓库**（`psl repo build --backend builder`）：`pkg._run_container`、`baserepo._plain_container`、`check_sdk` 按后端
  分派，版本决定、暂存、取回、发布、数据库、锁全是同一份代码。`psl pkg build|remove` 也有 `--backend`（试过
  `sdk/tests/makepkg-test`：`makepkg -s` 在 chroot 里装 makedepend，11 s）。M5.7 的 `psl builder build`（单个配方、不装本仓库的
  依赖）不变；上面“已知限制”里“构建环境不是一次性的”说的是它，SDK 根上的一次性 chroot 解决的就是这一条。
- **compositor / desktop**：构建在一次性 chroot 里跑原来的 in-container 脚本（同样的挂载点）；QEMU 场景、检查器直接在
  Mac 上跑（Homebrew 的 QEMU，仍是 TCG）。见 [`compositor/docs/09-builder-vm-backend.md`](../../compositor/docs/09-builder-vm-backend.md)
  和 [`desktop/README.md`](../../desktop/README.md) 第 8 节。
- **镜像对照**：`psl builder compare-image A.ext4 B.ext4 [--json 文件]`（两个镜像在虚拟机里只读挂载，逐条比较类型、权限、属主、
  大小、软链接、sha256、文件 capability，mtime 单列）。

对照（Docker 产物 ↔ Builder VM 产物）：

| 产物 | 结果 |
|---|---|
| 基础仓库 14 个包 + `psl.db`、`psl.files`（`psl repo verify --rebuild --backend builder`） | **逐字节相同**，sha256 都等于 `base/versions.lock`（`linux-pico-swan` 没有输入 `kernel/out/psl`，跳过） |
| compositor 的 monado-pico、psl-compositor、psl-compositor-tests | **逐字节相同** |
| desktop 的 psl-desktop | **逐字节相同** |
| desktop 的 psl-desktop-tests | 和原来的 Docker 包不同：输入哈希变了（`monado-pico/sim` 在 Docker 构建之后改过），`copro-sim-replay` 大 8 字节；同一输入的 Docker 重建没做成（Docker Desktop 起不来） |
| desktop 的录制 | 逐文件相同（在 Mac 上直接跑 psl-sim 则差最后一位：macOS 和 glibc 的 libm，所以放进虚拟机） |
| compositor rootfs（同一输入各建一次） | 包集合相同；51178 个条目里 51163 个完全相同，6 个 pacman `desc` 只差 `%INSTALLDATE%`，9 个只差 mtime |
| desktop rootfs（同一输入各建一次） | 包集合相同；59801 个条目里 59658 个完全相同，58 个 `desc`（安装时间）+ 2 个 fontconfig 缓存（头里的目录 mtime），83 个只差 mtime |

rootfs 本来就不是逐位可复现的（在挂载的 ext4 上安装）：差的都是安装时刻写进去的东西。

回归（判据不变，通过的项数和 Docker 相同）：compositor 的 window 90、lease 83、nodisplay 20、nopatch 77、检查器自测 61、
DFS 编码器 16；desktop 的容器回归 76、容器回放 163、容器 MR 42、检查器自测 24、QEMU desktop-window 80、desktop-lease 81、
desktop-replay 165、desktop-replay-lease 167、desktop-mr 39、desktop-mr-lease 40。交互式模拟器的快速模式自测用新的桌面 rootfs 14 项全过。

实测耗时：

| 步骤 | Builder VM | Docker |
|---|---|---|
| SDK 根，第一次 | 263 s（经 9p 读 4 GiB 的 stageA ext4、复制、再核对约 4 分钟；底座按 sha256 缓存，之后约 20 s） | — |
| `psl repo verify --rebuild`（14 个包，含 monado-pico） | 101 s | — |
| compositor 软件包（3 个） | 33 s | 22 s |
| compositor rootfs | 109 s | 20 s |
| desktop 软件包（2 个） | 13 s | — |
| desktop rootfs | 72 s | 42 s |
| desktop 录制 | 9 s | 1 s |
| SDK 根，底座已缓存（`sdkroot.sh` 改了以后） | 19 s | — |
| 一次 `psl builder sdk-run`（虚拟机已开） | 0.7 s | — |
| QEMU 场景（TCG） | compositor window 146 s、lease 142 s；desktop-window 371 s、desktop-replay 810 s | 136 s、129 s；565 s、1125 s |

磁盘：SDK 根 2.1 GiB、底座缓存 1.3 GiB，都在缓存盘上。缓存盘是宿主上的稀疏文件，删掉的 overlay 上层要 trim 才还给宿主，所以
`sdkroot.sh` 每次运行和构建完都 `fstrim /var/cache/psl`（一次 rootfs 构建前后不 trim 会多占几 GiB）。

已知限制：rootfs 构建慢在 9p 读稀疏的基础镜像（空洞也当零读）；QEMU 场景默认 TCG（`QEMU_ACCEL=hvf` 能用，compositor window
83 s，没有拿来验收）；desktop 的 psl-desktop-tests 同一输入的 Docker 重建没做成（Docker Desktop 起不来）；`linux-pico-swan`
等内核的输入还没有（另一项迁移）。`psl sdk build --relock` 原来只有 Docker 路径，2026-12-14 起在虚拟机里的 SDK 底座上运行（见 [sdk/README.md](../sdk/README.md)「Builder VM 后端：SDK 根」一节）。

### psl build / run / gdb、psl sdk run 和 psl selftest 不用 Docker（2026-12-12）

- `psl build`、`psl run|deploy|strace --build`（`project.py`）在 SDK 根上的一次性 chroot 里配置、编译、安装项目；
  `psl gdb`（`deploy.py`）的 gdb 也在那里跑，ssh 经 `10.0.2.2` 连原生模拟器实例在宿主上的端口转发。`psl sdk run|shell`
  有了 Builder VM 路径（默认）。
- `sdk_run` 新的挂载方式 `bind`：9p 上叠 overlay，不先拷，结束后把改过、新建、删掉的东西改回宿主目录（overlay 里的 psl 映射成
  宿主 uid）；`in`：只拷进去（开发密钥）。原来的 `rw` 是整棵树拷进拷出，`psl sdk run` 不带 `-w` 时会把整个当前目录
  （`devtools/` 有 1.2 GiB）拷一遍再写回去，所以 `/work` 改用 `bind`。
- 验收：`PSL_BUILD_BACKEND=builder`，PATH 前面放一个立即失败的 `docker` 替身，`psl selftest --keep-going`：21 步里 20 步
  PASS（sdk 0.9 s、cross 7.6 s、pkgs 75 s、repo 17 s、build 1.5 s、gdb 2.3 s、e2e 33 s，共 340 s；虚拟机这时已经开着）。
  unit 失败是 `test_audit` 把别的会话的 `logs/displaytest-*.log` 里 `psl emu status` 打印的“用户名@host.docker.internal”这种地址当成邮箱。
  docker 替身还记到 3 次调用，都不在构建路径上：`psl doctor`（`doctor.py` 在有 `docker` 命令时就查守护进程）和自测结束写
  证据记录时的两次 `docker image inspect`（`selftest.py` 按 `C.have("docker")` 决定要不要查镜像）。
  （后来修了：`psl doctor` 在 Docker 可选时不再查守护进程；M5.9 的无 Docker 回归里 Docker 调用 0 次，见
  [M5.9 结果](../../docs/simulator/m59-results.md)。）


### 内核与阶段 A 镜像（2026-12-12）

阶段 A 的测试内核、rootfs、initramfs、QEMU 素材，阶段 B 带 Vivian 驱动的 `emu` / `emu-hmd` 内核，合成器测试内核，都默认在
Builder VM 里构建（`PSL_BUILD_BACKEND=docker` 仍走原来的路径，判据和产物位置不变）；阶段 A 的 QEMU 场景在 Mac 上直接用
Homebrew QEMU 跑（HVF，`PSL_QEMU_ACCEL=tcg` 可选）。细节、对照表和耗时在各模块的文档里：
[阶段 A §14](../../stages/stageA/README.md)、[阶段 B m58-builder-kernels.md](../../stages/stageB/docs/m58-builder-kernels.md)、
[合成器 kernel/README.md](../../compositor/kernel/README.md)。

**做法**：都是 `psl builder job`。原来的 in-container 脚本不改或只加 `PSL_IN_BUILDER` 分支，由
[`stages/stageA/builder/vrun.sh`](../../stages/stageA/builder/vrun.sh) 在虚拟机里摆出和 `docker run` 一样的挂载点：每次
`sudo unshare -m` 一个新的挂载命名空间（同时跑的作业互不干扰），`--root 目录` 时以 overlayfs 把目录当容器镜像（改动不留下）。
“镜像”有三种：虚拟机自己的系统（内核构建，用虚拟机的 GCC 16 / clang 23）、锁定的 Arch Linux ARM 引导 tarball 解开的目录
（相当于 `psl-alarm-host`：rootfs、素材、验证）、按 `initramfs.conf` 的 Debian 快照 `debootstrap` 出的 chroot（initramfs）。
构建树放在缓存盘 `/var/cache/psl/build/{stagea-kbuild,stageb,compositor-kbuild}`，相当于原来的 docker 卷。

| 产物 | 和 Docker 产物比 | 原来的测试 |
|---|---|---|
| 阶段 A rootfs | ext4、erofs **逐字节相同**（冻结的 `78a4cca7…`、`d0a307f4…`） | verify 80/80：要挂 erofs 的 2 项（本机内核没有 EROFS）在阶段 A 测试内核的设备虚拟机里跑，同一份判据 |
| 阶段 A initramfs（含仅本地的 init_boot） | **逐字节相同**（`162d9075…`；本地的 `f655157e…`、`340ed8bc…`） | ash 31/31、psl-tool 32/32（容器 26 项同 Docker；6 项 veritymap 设备测试要挂 erofs，在阶段 A 测试内核的设备虚拟机里跑，Docker 那次是跳过） |
| 阶段 A 测试内核 | 模块清单和 `modules.dep`/`.alias`/`.symbols` 相同；Image、`.ko` 因编译器不同（Debian GCC 12.2 → Arch GCC 16.1.1）而不同，配置只差 18 个工具链符号 | QEMU 27/27（HVF，14 分 42 秒；T22 的第二个断电点改成注入的停顿点后又跑一遍，27/27，14 分 51 秒，见阶段 A README §14.3） |
| 阶段 B emu / emu-hmd | 18 个模块索引和加载清单相同；Image、`.ko` 因 clang 19 → 23 不同，配置只差 6 个工具链符号；401/9606 个 modversions CRC 不同（驱动跟着重编） | 完整模式 smoke（bypass 用 emu、mr 用 emu-hmd）都 PASS |
| 合成器测试内核 | 配置只差 11 个工具链符号（Debian GCC 14.2 → GCC 16.1.1） | 快速模式 smoke PASS |

实测（4 CPU / 4096 MB，从零）：阶段 A 内核 521 秒、rootfs 226 秒、initramfs 65 秒（含 debootstrap）、素材 373 秒；阶段 B
`b10k-build.sh all` 289 秒、`b11-hmd-build.sh all` 330 秒；合成器内核 302 秒。

**遇到的问题（给 Builder VM 本身的）**：

- **缓存盘把宿主磁盘写满过**（17:40 和 17:55 前后两次，宿主一度只剩约 200 MB，同时在跑的别的会话可能因此失败）：缓存盘是稀疏文件，
  客体里删掉的文件要 `fstrim` 才还给宿主，写下去的零块（lpmake 写超级分区镜像时有几个 GiB）也实打实占宿主空间。现在每个作业
  结束时 `fstrim /var/cache/psl`，`mkassets.sh` 在 lpmake 之后马上 `fallocate -d` + `fstrim`。建议 `builder.py` 给缓存盘加
  `detect-zeroes=unmap`（零块直接变空洞），`psl builder status` 报宿主剩余空间，或作业开始前检查剩余空间。
  （后来做了：缓存盘加了 `detect-zeroes=unmap`，宿主剩余空间低于 `PSL_BUILDER_MIN_FREE_GB`（默认 8）时拒绝启动，见上面“用法”表。）
- **`psl builder job --collect` 把稀疏文件写成实际大小**（Python `shutil.copy2` 在 macOS 上不保留空洞：1 MiB 数据的 2 GiB 文件
  拷出来占 2 GiB）。rootfs 和 QEMU 素材因此不用 `--collect`，由 `stageA/env.sh` 的 `vfetch` 从 `out/jobs/<作业>/` 用 APFS 克隆取回。
  后来 `--collect` 也改用克隆；M5.9 又发现克隆让 `out/jobs/` 里一直留着原件，删掉取回的目录腾不出空间（两个构建树的 QEMU
  素材一共多占约 23 GB）。现在两者在同一卷上都直接移走（rename），结果只留一份；跨卷时才退回克隆或复制。
- **9p 共享上的文件不能做 loop 设备**（loop 挂载变成只读、veritysetup 读到的内容不对），9p 上的软链接也读不了 xattr（`mkfs.erofs`
  失败）。需要的地方都先复制到缓存盘上（`job.sh alarm --out-local / --copy`）。
- **Builder VM 的内核（`linux-aarch64` 7.3.8）没有 EROFS**，也没有 `erofsfuse`：rootfs 验证里挂载 erofs 的两项改在设备虚拟机里跑（阶段 A 测试内核，Mac 上的原生 QEMU），见阶段 A README §14.2。
- 容器和虚拟机共用网络命名空间（Docker 的容器各有一个），`systemd-nspawn` 启动被测 rootfs 时要 `--private-network`。

### 全量构建 `psl build system`（M5.9 起）

上面这些构建都是 `psl build system` 的步骤（`--list` 看全部）。整次只开一次 Builder VM（`f743ef6`；加上内核版本串里固定构建计数
（`d6b201a`），什么都不改的构建 275 → 193 秒，产物逐字节相同，见 [ROADMAP](../../ROADMAP.md) M5.9 的状态），`--vm-per-step` 回到每步各开各关。
12-14 起最后几步是 Venus 的宿主后端、QEMU、客体 Mesa 和两个内核变体（`1b44918`、`ef26513`），输入按
`simulator/gpu/venus/host.lock` 和各自的输入记录核对，没变时不重编；只在设了 `PSL_VENUS=1` 或以前建过宿主后端的 Mac 上跑。
结果见 [M5.9 结果](../../docs/simulator/m59-results.md)、[gpu-venus.md](../../docs/simulator/gpu-venus.md) 8.7。
