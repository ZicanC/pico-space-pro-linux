# Builder VM（M5.7）

Mac 上用原生 QEMU（Homebrew `qemu-system-aarch64`，`-accel hvf -cpu host`）运行一台 Arch Linux ARM 虚拟机，专门做
Linux 构建。初始化、启动、构建、导出、交给设备虚拟机安装，整条路都不用 Docker。实现在
[`psl/builder.py`](../psl/builder.py)，固定输入和客体脚本在 [`builder/`](../builder/)。M5.8 会把内核、RootFS、SDK、
Monado 这些构建迁到这台虚拟机上。

（实测数字和对照结果见文末，写于 2026-12-12。）

## 用法

经构建副本运行（和其他 `psl` 命令一样）：

```bash
python3 tools/workspace.py psl builder init
```

| 命令 | 作用 |
|---|---|
| `psl builder init [--cpus 4] [--mem 4096]` | 第一次初始化：核对基础镜像，造磁盘，在虚拟机里解包、按 `packages.lock` 离线装工具链，完成后关机 |
| `psl builder start` / `stop` | 后台启动（SSH 就绪才返回）/ 经 QMP `system_powerdown` 关机 |
| `psl builder status [--json]` | 是否运行、各磁盘镜像实际占用、缓存盘内容、ccache 命中、锁是否一致 |
| `psl builder shell [命令…]` | SSH 进虚拟机（用户 `psl`，免密 sudo）；带命令时执行后返回 |
| `psl builder rebuild [--refetch]` | 删掉根盘、缓存盘、内核和 SSH 密钥，从固定输入重新初始化；`--refetch` 连下载的基础镜像和包文件也删掉重下 |
| `psl builder lock` | 联网解析 `packages.txt`，重写 `packages.lock`（会删掉并重建虚拟机） |
| `psl builder job [--start] [--collect 目录] <脚本> [参数…]` | 在虚拟机里运行 WORK 里的一个脚本（M5.8 迁移构建的共同一步）：当前目录 `/psl/src`（WORK，只读），环境变量 `PSL_SRC`、`PSL_OUT=/psl/out/jobs/<名字>`（开始时为空）、`PSL_IN_BUILDER=1`；`--collect` 成功后把 `PSL_OUT` 的内容拷回 WORK 下的目录；`--start` 没运行时先启动、完了关机。选项写在脚本前面 |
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
