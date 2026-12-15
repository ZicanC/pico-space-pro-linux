# PSL 基础层软件包仓库（`psl repo`、`psl image build --from-repo`）

> 状态：已实现（验证记录在 `README.md`）。只在 Docker / QEMU 里构建和验证；不碰真机，不刷写。
> 2026-12-14 起默认在 Builder VM 里构建和测试（SDK 根上的一次性 chroot、`stageA/builder/job.sh alarm`），`PSL_BUILD_BACKEND=docker`
> 还走下文说的容器；下文写“容器”的地方在默认后端下指这两者。
> 这份文档是实现的依据：命令名、目录、文件格式以这里为准；实现时发现行不通的地方，改实现的同时改这里。

## 1. 目标

1. 把 PSL 基础层（现在是 stageA 的 `rootfs/overlay` + `packages.txt` + initramfs + 内核，以及 devtools 的 6 个目标包）
   定成一份完整的 Arch 软件包清单，依赖关系写在 PKGBUILD 里。
2. 仓库 `psl` 可复现：同样的输入（配方、源码、SDK 镜像、锁定的 ALARM 快照、`repo.conf`）得到逐字节相同的包文件和
   仓库数据库。
3. 有签名方案：包和数据库的分离签名；私钥只在本机，不进任何仓库。
4. 系统镜像从这个仓库安装出来：一条命令 `psl image build --from-repo`。
5. 接进 `psl selftest`。

不做：发布到任何地方；改 `work/stageA`、`work/kernel`、`work/pico-copro`、`work/monado-pico`（只读取）；
替换现有的开发仓库 `psl-local`（它继续给 `psl pkg` / `psl deploy --pkg` 用，版本按时间递增，本来就不追求可复现）。

## 2. 目录

```
devtools/base/
  DESIGN.md  README.md
  repo.conf                仓库名、SOURCE_DATE_EPOCH、打包者字符串、压缩参数、包清单（顺序 = 构建顺序）
  versions.lock            每个包：版本、输入哈希、包文件 sha256（psl repo build 核对；--update-lock 更新）。只有输入
                           全部是源码的包；“本机的包”的条目在 out/repo/psl.local/（§4.2）
  versions.history         每个包写进过锁的最高版本（只增不减；锁条目去掉后仍然保留，§4.2）
  pkgs/<包名>/PKGBUILD …   原创的基础层包（公开候选）
  image/                   从仓库构建镜像：build-image.sh（宿主）、in-container/mkimage.sh（容器里）、
                           compare-tree.py（与 stageA 的镜像比较文件树并给每处不同归类）
  tests/                   run-all.sh（全部测试 + 汇总表）、可复现检查、签名检查、容器内脚本
    image-check.sh         镜像：构建两次逐字节相同、与 stageA 的镜像比较（§6）
    image-boot.sh          镜像在模拟器里启动到 systemd running（§6）
    repro-check.sh         引擎的容器测试（夹具包；日志在 logs/base/）
    install-check.sh       真实仓库的安装测试：psl-base + psl-xr（+ psl-keyring）装进空根，核对 overlay 文件（§3.2）
    linux-fixture-check.sh linux-pico-swan 配方的测试：用假的内核产物（§3.2）
    fixtures/              只给测试用的夹具配方和它们的 repo.conf（不进基础镜像）；fixtures/linux/ 是假内核模块的源码
    in-container/          容器里运行的检查脚本（db-check.sh、sig-check.sh、install-check.sh、make-kernel-fixture.sh、
                           linux-pkg-check.sh）
devtools/local/base-pkgs/<包名>/   依赖逆向代码或原厂内容的基础层包配方（只在本地）
devtools/psl/baserepo.py           psl repo …
devtools/out/repo/psl/             仓库：*.pkg.tar.zst、psl.db、psl.files（及 .sig）
devtools/out/repo/psl.state/       引擎的状态（不对外提供，删了可以重新生成）：meta/<包文件名>.json（.PKGINFO 和文件清单）、
                                   inputs/<包>.txt（上次构建的输入清单，只用来说明“变了什么”）、unreproducible/
devtools/out/repo/psl.local/       本机的锁（不入库；不是缓存，别删）：versions.lock、versions.history——输入里有本机密钥
                                   或别的流水线的构建产物的包（psl-keyring、psl-initramfs、linux-pico-swan）
devtools/out/repo/psl.lock         flock：同一时间只有一个 psl repo 命令写仓库
devtools/out/keys/repo/            签名密钥（GNUPGHOME 的内容：pubring.kbx、private-keys-v1.d/，0700；只在本机），
                                   以及公开的 pubkey.asc、fingerprint
devtools/out/image/                从仓库构建的镜像和清单
```

## 3. 包清单

| 包 | 架构 | 内容 | 来源（只读） | 依赖 | 位置 |
|---|---|---|---|---|---|
| `psl-filesystem` | any | overlay 的 `/etc` 全部（hostname、locale、mdev.conf、sysctl、networkd、journald、logind、resolved、sshd、sudoers、getty drop-in、屏蔽单元和默认 target 的软链接、空目录 `/etc/psl`、`/etc/ssh/authorized_keys.d`）、`/usr/lib/tmpfiles.d/psl-*.conf`、`system-preset/10-psl.preset`；`/etc/fstab`、`/etc/locale.gen` 经 divert（§3.1） | `stageA/rootfs/overlay` | `filesystem` `glibc` `systemd` `sudo` `openssh` `busybox` | `base/pkgs` |
| `psl-system` | any | overlay 的 `/usr` 里除更新工具以外的全部：`/usr/lib/psl/*` 的系统脚本和它们的单元（zram、mdev、devnodes、usb-gadget、wlan、remoteproc、thermal-guard、dump-info、log-persist、initramfs-log、create-homedir、gen-unit-overrides 及 alpm hook、pacman-init）、`bootstate`、`psl-next-boot`、`psl-factory-reset`、`psl-calib-backup`、`README` | 同上 | `psl-filesystem` `bash` `busybox` `kmod` `wpa_supplicant` `e2fsprogs` `util-linux` `pacman` `systemd` | `base/pkgs` |
| `psl-update` | any | `psl-update`、`mkverity`、`mkupdate`、`update-keep.conf`、`psl-boot-success.service` | 同上 | `psl-system` `bash` `erofs-utils` `cryptsetup` `device-mapper` `openssl` `rsync` `tar` `e2fsprogs` `util-linux` | `base/pkgs` |
| `psl-initramfs` | aarch64 | `/usr/lib/psl/boot/psl-initramfs.cpio.lz4`、`/usr/bin/psl-tool`、`/usr/lib/psl/boot/psl-initramfs.build-info`、`psl-initramfs.SHA256SUMS`（原样复制，不 strip） | `stageA/out/initramfs` | — | `base/pkgs` |
| `linux-pico-swan`（阶段 C / 可选） | aarch64 | `/usr/lib/psl/boot/Image`、`/usr/lib/modules/<release>/`（模块、depmod 的索引、config、System.map、pkgbase）、`/usr/share/doc/linux-pico-swan/build-info.txt` | `kernel/out/psl`（Stage A 会话的自编内核；产物不全时这个包跳过并写明） | `kmod` | `base/pkgs` |
| `psl-keyring` | any | `/usr/share/pacman/keyrings/psl.gpg`、`psl-trusted`、`psl-revoked`；`pacman-init.service` 的 drop-in（首次启动 `pacman-key --populate psl`）；安装脚本在密钥环已初始化时立即 populate | `out/keys/repo` 的公钥（`@repo-pubkey`；没有密钥时这个包跳过） | `pacman` | `local/base-pkgs`（内容取决于本机密钥） |
| `pico-copro` | aarch64 | 现有 | `work/pico-copro` | 现有 | `local/pkgs`（逆向，只在本地） |
| `psl-copro-sim` | aarch64 | 现有（`monado-pico` 的 check() 要用；不进基础镜像） | `work/monado-pico/sim` | 现有 | `local/pkgs` |
| `monado-pico` | aarch64 | 现有 | `work/monado-pico`、`work/pico-copro` | 现有（`pico-copro` 是静态链接进去的，不是运行依赖） | `local/pkgs`（逆向，只在本地） |
| `psl-base` | any | 元包（没有文件）：`depends` = `psl-filesystem` `psl-system` `psl-update` `psl-initramfs` + `stageA/rootfs/packages.txt` 的 ALARM 包 | `stageA/rootfs/packages.txt`（只给 check() 核对） | 见内容 | `base/pkgs` |
| `psl-xr` | any | 元包（没有文件）：`pico-copro` `monado-pico` | — | 见内容 | `local/base-pkgs` |
| `psl-devkit` | any | 现有（开发层，不属于基础镜像） | 现有 | 现有 | `pkgs` |
| `psl-emu-guest` `psl-emu-copro` | any | 模拟器专用，不进基础镜像，但进仓库 | 现有 | 现有 | 现有 |

`base/repo.conf` 的构建顺序：`psl-filesystem` → `psl-system` → `psl-update` → `psl-initramfs` → `linux-pico-swan` →
`psl-keyring` → `pico-copro` → `psl-copro-sim` → `monado-pico` → `psl-base` → `psl-xr` → `psl-devkit` → `psl-emu-guest` →
`psl-emu-copro`。运行依赖：

```
psl-base ──> psl-update ──> psl-system ──> psl-filesystem ──> filesystem glibc systemd sudo openssh busybox
   │  └────> psl-initramfs
   └───────> packages.txt 的 35 个 ALARM 包（闭包 = stageA/rootfs/packages.lock 的 177 个包）
psl-xr ────> monado-pico（dbus libusb vulkan-icd-loader …）、pico-copro（glibc）
psl-emu-copro ──> psl-emu-guest、psl-copro-sim、monado-pico、pico-copro
（psl-base 不依赖的：linux-pico-swan、psl-keyring、psl-xr——镜像构建在它们存在时另外装）
```

规则：

- 一个文件只属于一个包。`stageA/rootfs/overlay` 的每个文件（和空目录）都必须被分到 `psl-filesystem` / `psl-system` /
  `psl-update` 中的一个：每个配方里有一份 `overlay.files`（相对 overlay 的路径，一行一个；`目录/`、`mode=NNNN`、
  `divert` 三种标注），构建时由 `overlay-install.sh`（三个配方里各一份，内容相同）从只读输入复制——devtools 里不存
  overlay 的副本。`tests/unit/test_base_manifest.py` 核对“overlay 文件清单 = 三份清单之并，且两两不相交”，stageA 以后
  往 overlay 加文件而这里没分配时测试失败；配方的 check() 另外核对清单里的每一项都在 overlay 里。
- 分包的规则：`/etc`、tmpfiles、preset → `psl-filesystem`；更新工具 → `psl-update`；其余 → `psl-system`。与最初的表
  不同的两处：`bootstate` 归 `psl-system`（`psl-next-boot` 要用它，而 `psl-update` 依赖 `psl-system`，反过来就成了
  悬空引用），`psl-initramfs-log.service` 归 `psl-system`（它只是把 initramfs 的日志送进 journal，与更新无关）。
  `psl-system` / `psl-update` 的 check() 核对：包里的文件引用的 `/usr/lib/psl/*`、`/usr/bin/psl-*` 要么在自己的清单里，
  要么在配方写明的清单外路径里（来自依赖的包，或镜像构建生成）。
- `psl-base` 的 ALARM 依赖写死在 PKGBUILD 里；配方的 check() 和单元测试核对它与 `packages.txt` 是同一个集合。顺序与
  `packages.txt` 相同，只有 `iptables-legacy` 提到最前面：pacman 按 `depends` 的顺序解析，`iproute2` 要 `libxtables.so`，
  `iptables`（nft 版）和 `iptables-legacy` 都提供它；`iptables-legacy` 排在后面时 pacman 先选中 `iptables`，之后因为冲突
  把它去掉，却留下它带进来的 `nftables`（stageA 的镜像里没有）。`base/tests/install-check.sh` 核对
  “`pacman -Sp psl-base` 的闭包 = `packages.lock` + 本仓库的 5 个包”。
- `psl-base` 只依赖一定存在的包。`linux-pico-swan`（内核产物还没有时不存在；阶段 A 用原厂内核）、`psl-keyring`
  （取决于本机密钥）和 `psl-xr`（只在本地）不在它的依赖里，镜像构建在仓库里有它们时另外装。
- 版本：`psl-filesystem` / `psl-system` / `psl-update` / `psl-base` 的 pkgver 取 `rootfs.conf` 的 `ROOTFS_VERSION`（0.4.0）；
  `psl-initramfs` 的 pkgver 必须等于 stageA `build-info.txt` 里 `version=` 的数字部分，`linux-pico-swan` 的 pkgver 必须是
  `kernelrelease` 开头的数字版本——这两个由配方的 check() 核对，上游升了版本而配方没改时构建失败并说明。
  三个 overlay 包都声明整个 overlay 为输入：overlay 里任何一个文件变了，三个包的 pkgrel 一起加 1。
- 现有 6 个包的 PKGBUILD 不改名。它们的 `pkgver()` 用修改时间；在基础仓库里版本由 `versions.lock` 决定（§4.2）。
- 包名和 `pkgdesc` 只描述内容，不加任何关于归属或立场的标注。

### 3.1 overlay 之外：安装脚本、hook 与镜像构建步骤的分工

`stageA/rootfs/in-container/mkrootfs.sh` 除了解开 overlay 还做了不少事。原则：**包只管自己的文件生效所必需的、
可以重复执行的事；与“这是哪个镜像”有关的事（身份、用户、开发/正式的差别、清理）留给镜像构建步骤（§6）**。

| mkrootfs.sh 做的事 | 归属 | 做法 |
|---|---|---|
| 解 overlay | 包 | `psl-filesystem` / `psl-system` / `psl-update` 的文件 |
| `/etc/fstab`、`/etc/locale.gen`（已经属于 `filesystem`、`glibc`） | 包（divert） | 装到 `/usr/share/psl-filesystem/divert/`；`psl-filesystem.install`：首次安装直接覆盖；升级时与旧默认内容相同（没改过）就换新，改过就保留并提示，文件不在就补上 |
| `chmod 0440 /etc/sudoers.d/10-wheel` | 包 | `overlay.files` 的 `mode=0440`；目录 `/etc/sudoers.d` 写成 `mode=0750`（与 `sudo` 包相同，否则 pacman 警告） |
| 空目录 `/etc/psl`、`/etc/ssh/authorized_keys.d` | 包 | `overlay.files` 里写成 `目录/`（规范化的输入副本不带空目录） |
| `gen-unit-overrides`（生成去掉设备依赖的单元） | 包 | `psl-system.install` 的 post_install / post_upgrade 运行它，pre_remove 删掉带标记的生成文件；`serial-getty@.service`、`wpa_supplicant-nl80211@.service` 所在的包以后变动时由 overlay 自带的 alpm hook 重新生成。镜像步骤不用再调用（调用也无害） |
| `pacman-key --populate psl` | 包 | `psl-keyring.install`（密钥环已初始化时）+ `pacman-init.service` 的 drop-in（首次启动） |
| `/etc/pacman.conf`：`DBPath`、去掉没锁定的仓库、加一段注释掉的 `[psl]`（§6） | 镜像步骤 | 文件属于 `pacman` 包（backup）；改它是镜像的决定，而且安装时就要用 `--dbpath` |
| `/usr/lib/psl/image-info`（镜像版本、COMPAT） | 镜像步骤 | 镜像的身份，不属于任何包 |
| `/etc/localtime`、`locale-gen`、`/etc/resolv.conf` 链接、`/etc/machine-id` 置空 | 镜像步骤 | 同 mkrootfs（`resolv.conf` 属于 `filesystem` 包；`locale-gen` 的输出不进包） |
| `useradd psl`、锁口令、`authorized_keys.local` | 镜像步骤 | 用户和登录凭据是镜像的事（`rootfs.conf` 的 `DEFAULT_USER`） |
| `systemctl preset-all` + 按 `10-psl.preset` 启用/禁用 | 镜像步骤 | preset 文件在 `psl-filesystem` 里，但 preset 要在全部包装完之后做一次；之后**必须恢复被 preset-all 删掉的包文件**：实测删掉 `psl-filesystem` 的 3 个链接（`default.target`、`serial-getty@ttynull.service`（屏蔽）、`sysinit.target.wants/proc-sys-fs-binfmt_misc.mount`）。做法：`pacman -Qk` 列出缺的，用 `bsdtar -xpf <包文件> -C <根> <路径…>` 从包里取回（mkrootfs 是把 overlay 再解一次）；`-Qk` 只看文件在不在，所以另外把 `[psl]` 的包在 `etc/systemd/system` 下的每个软链接的目标与包里的逐个比较，被改掉的也取回，最后不一致就失败。`install-check.sh` 预演了取回这一步 |
| 正式镜像去掉串口 root 自动登录（`PSL_DEV_AUTOLOGIN=0`） | 镜像步骤 | 不能只删文件：它是包里的文件，包升级时会回来。在镜像的 `pacman.conf` 里写 `NoExtract = etc/systemd/system/serial-getty@.service.d/10-psl-autologin.conf`，再删文件 |
| 开发镜像的 `NOPASSWD` sudoers | 镜像步骤 | 改写 `/etc/sudoers.d/10-wheel` 的内容（它在 `backup=()` 里，升级时不会被覆盖） |
| `/vendor` `/odm` `/vendor_dlkm` `/system_dlkm` `/android` `/mnt/vendor/{persist,factory}` 挂载点 | 镜像步骤 | 不在 overlay 里；等 stageA 把它们放进 overlay（或单独列出）后归 `psl-filesystem` |
| 原厂模块（`PSL_WITH_STOCK_MODULES=1`）、清理、时间戳规范化 | 镜像步骤 | 同 mkrootfs |

`backup=()`：`psl-filesystem` 把清单里 `/etc` 下的普通文件都列为 backup（不含 divert 的两个、软链接和 `*.example`）；
check() 和单元测试核对这个数组与清单一致。

**已知的限制（要 stageA 改 overlay 才能消除，§8）**：`/etc/systemd/system` 下的软链接（屏蔽单元、默认 target、
`sysinit.target.wants/…`）是包里的普通成员，软链接进不了 `backup=()`。所以设备上管理员做的 `systemctl set-default`、
`unmask`、`disable` 在 `psl-filesystem` 每次升级或重装时都会被悄悄改回去（要长期改只能在 `pacman.conf` 里写
`NoExtract`）；反过来，设备上跑一次 `systemctl preset-all` 会删掉其中 3 个链接，`pacman -Qk psl-filesystem` 从此报缺文件。
正确的做法是把这些“厂商默认值”放到 systemd 期望的位置（`/usr/lib/systemd/system` 下的屏蔽和默认 target、
`usr/lib/systemd/system/sysinit.target.wants/…`，或写进 `10-psl.preset`），`/etc` 留给管理员——这要改 overlay 的
内容，而镜像必须与 stageA 的逐字节一致，所以这里不能单方面改。

安装脚本只用目标根里一定有的命令：`psl-filesystem.install` 比较文件用 `busybox cmp`（`busybox` 是它的依赖；
目标根里没有 diffutils）。配方的 check() 在 SDK 容器里跑，那里什么都有，证明不了这一点——`install-check.sh` 在装好的
目标根里真的重装一遍（没改过 / 改过 / 被删掉三种情况）。

### 3.2 包清单的测试

- `tests/unit/test_base_manifest.py`（不需要 Docker）：overlay 的文件和空目录 = 三份清单之并、两两不相交；权限标注；
  `backup=()`；`psl-base` 的依赖 = `packages.txt`；`repo.conf` 的每一项都有配方、每个配方都在 `repo.conf` 里、构建依赖
  排在前面；依赖只指向本仓库或锁定的 ALARM 快照（`stageA/cache/rootfs-lock-db/*.db`，读不到时退回 `packages.lock`）；
  `psl-base` 的闭包不超出 `packages.lock`；`pkgver()` 先看 `PSL_FIXED_PKGVER`；公开配方的输入都是可选的；
  `linux-pico-swan` 在产物不全时算“输入不存在”。读不到 stageA 的输入时（公开检出）相应的测试跳过并写明。
- `base/tests/install-check.sh`（容器，不联网，不用 `--privileged`）：`pacman -S psl-base psl-xr psl-keyring` 装进空根，
  ALARM 的包和 `[psl]` 都按 `SigLevel = Required` 验签；闭包 = `packages.lock`；overlay 的每个路径的内容、权限、属主、
  所属的包；与 stageA 镜像的 `tree.list` 逐项比较；`pacman -Qkk`；安装脚本和 hook 的结果；preset-all 之后恢复链接。
  目标根里没有 `/proc`、`/sys`：`systemd-tmpfiles` 和 journal catalog 两个 hook 会失败（脚本列出来，不算测试失败）——
  镜像构建要在挂了它们的环境里做。
- `base/tests/linux-fixture-check.sh`（容器）：假的内核产物（只有镜像头的 Image、两个小目标文件当模块）走一遍
  `linux-pico-swan` 的配方：能构建、可复现、包的内容和 depmod 的索引正确；产物不全时跳过；产物与 SHA256SUMS 或
  pkgver 对不上时构建失败。

## 4. 可复现构建

### 4.1 环境

- 构建在 SDK 镜像里（锁定的 rootfs + 锁定的工具链，`psl sdk` 已经保证镜像与锁一致），每个包一个一次性容器，
  没有网络（依赖从锁定的 ALARM 快照缓存和 `out/repo/psl` 安装）。`psl repo build` 开始前核对 `sdk.status()`：
  镜像与锁不一致时拒绝构建（`PSL_BASE_ALLOW_STALE_SDK=1` 降为警告，结果不保证可复现；它不能和 `--update-lock`
  一起用——输入哈希里 SDK 的身份是按文件算的，别的镜像建出来的包不能写进锁）。
- **算进哈希的就是构建用的**：构建前，宿主把配方目录和声明的输入复制成规范化的副本（`out/tmp/repo-*/stage/`），
  输入哈希按这份副本再算一遍，容器只读挂这份副本。副本的哈希与“决定版本时按原处算的”不同 = 有人正在改输入，
  构建停下（不写锁）。所以别的会话在构建期间改 WORK，锁里的哈希和包的内容也不会对不上。
- 容器里只有这个配方需要的东西，全部只读：配方目录的副本、仓库目录、配方在 `psl-inputs` 里声明的输入的副本（§4.5）、
  引擎自己的代码（`devtools/psl`），外加 `run_in_sdk` 固定挂的包缓存。WORK、配方原目录和密钥目录都不挂。
  唯一可写的挂载是结果目录（`out/tmp/repo-*/result/`）；宿主从里面读东西时不跟软链接、只认普通文件
  （`O_NOFOLLOW` + `fstat`），包文件先复制到宿主自己的目录再核对、发布——构建脚本在结果目录里放一个指向宿主文件的
  软链接，拿不到任何东西。
- 依赖：`makepkg --nodeps`；引擎在构建前安装 `makedepends` + `checkdepends`，`arch` 不是 `any` 的包再加 `depends`。
  `arch=any` 的包不装运行依赖（`psl-base` 这样的元包依赖整个系统，而 SDK 的底座里 overlay 的文件不属于任何包，
  装 `psl-filesystem` 会冲突）；构建时确实要用的运行依赖同时写进 `makedepends`。
- `check()` 总是运行，没有跳过的开关：`.BUILDINFO` 记录了构建环境里装的包，装不装 `checkdepends` 会改变包的字节。
- `SOURCE_DATE_EPOCH`、`PACKAGER`、`BUILDDIR`、`LANG=C`、`LC_ALL=C`、`TZ=UTC`、`umask 022` 在 `repo.conf` / 引擎里固定；
  `MAKEFLAGS=-j<PSL_JOBS>` 不进输入哈希（并行度不影响结果，否则是配方的 bug；测试用 -j1 和 -j3 各构建一次）。
- 压缩：`zstd` 固定级别、单线程（引擎生成的 makepkg 配置里 `COMPRESSZST=(zstd -c -T1 -<级别> -)`）。
- 构建路径固定（容器里总是 `/home/psl/psl-base-build`），用户固定（`psl`）。
- 配方目录和 WORK 输入都先复制成规范化的副本再用：不带点文件、编辑器备份（配方目录另外不带 `build-psl/` 和包文件；
  输入可以用 `only=` / `exclude=` 去掉构建产物，§4.5），权限 0644/0755，所有文件 mtime = `SOURCE_DATE_EPOCH`。
  规范化是幂等的：宿主做一次（上面的副本），容器里再做一次（复制到可写的 `$PSL_WORK`），结果相同。
- 决定包字节的引擎代码（构建脚本、规范化规则、写版本的函数）没有自动进输入哈希，靠 `ENGINE_FORMAT` 这个常量；
  单元测试把这个常量和那些代码的摘要钉在一起（`EnginePinTest`）：只改代码不动常量，测试失败，逼着人决定是提高
  `ENGINE_FORMAT`（字节会变）还是用 `verify --rebuild` 证明字节不变之后只更新摘要。

### 4.2 版本与锁

- `versions.lock`（JSON，按包名排序）：`{"<包>": {"version": "<epoch:>pkgver-pkgrel", "inputs": "<sha256>", "files": {"<包文件名>": "<sha256>"}}}`。
  键是配方的 pkgbase；`files` 的键只能是包文件名（不带路径）。
- **锁有两个文件。** `base/versions.lock`（入库）只放输入全部是源码的包。输入里有本机密钥或别的流水线的构建产物的包
  ——`@repo-pubkey`（`psl-keyring`）、`stageA/out/initramfs`（`psl-initramfs`）、`kernel/out/psl`（`linux-pico-swan`）
  ——是“本机的包”：它们的哈希只在这台机器、这一刻成立（换一把密钥、重建一次内核就变），条目放在
  `out/repo/psl.local/versions.lock`（不入库）。引擎读的时候把两个文件合并，写的时候按配方的输入分开；旧布局
  （本机的包的条目还在入库的锁里）能读，下一次 `--update-lock` 时搬走。另一台机器上这些包是“锁里没有”
  （`new`，`--update-lock` 只写它自己的本机锁），不会去改入库的锁。
  范围要说清楚：入库的锁里的包，输入也来自别的工作树（stageA 的 overlay、`pico-copro`、`monado-pico` 的源码），
  它的哈希对“那些源码的同一个版本”成立；本机的包的可复现只在这台机器上验证过，也只能在这台机器上验证。
- **版本历史**：锁旁边的 `versions.history`（本机的那份在 `out/repo/psl.local/`）记每个包写进过锁的最高版本，只增不减，
  锁条目被去掉（包从清单里拿掉、或有人手工删了条目）也不删。`new` / `bump` 定的版本一定比它新——一个版本号只对应
  一份内容，版本不后退：去掉又加回来的包从历史里的版本接着加 pkgrel。手工删锁条目不是“保持版本不变”的办法
  （下一次构建会得到 pkgrel + 1）；连历史一起删等于明确放弃这个保证。
- 输入哈希 = 引擎的格式版本 + `repo.conf` 里影响构建的项（`source_date_epoch`、`packager`、`zstd_level`）+ SDK 的身份
  （`sdk/packages.lock` 的 sha256 和 SDK 配方哈希——文件算出来的，不依赖本机的镜像 ID）+ 配方目录 + 声明的输入的
  规范化内容（路径、可执行位、sha256、软链接目标）+ 构建容器里装着的本仓库包的版本：§4.1 的依赖规则要装的包里
  属于本仓库的，加上它们的运行依赖的闭包（pacman 装一个包会把它的 `depends` 一起装上），名字按 pkgname 找、找不到
  再按 `provides` 找。被依赖的包升了版本，依赖它的编译包也要升。全部在宿主上算，不起容器；`psl repo verify` /
  `list` 因此很快。静态算不到的路径（经 ALARM 的包绕回本仓库）由构建后的核对兜底：构建脚本列出容器里实际装着的
  本仓库的包，与哈希里记的不完全相同就失败。
- `psl repo build`：
  - 输入哈希与锁相同：构建结果的 sha256 必须等于锁里的值，否则失败（“不可复现”）。已有的包文件 sha256 相符时不重建。
    “不可复现”没有绕过的开关（`--update-lock` 也不接受）：那是配方或环境的 bug；有 sha256 与锁相符的参考包时列出
    不同的成员，这次的包留在 `out/repo/psl.state/unreproducible/`。
  - 输入哈希与锁不同（或锁里没有这个包）：失败，并说明哪个包的输入变了、变的是哪些文件（与上次构建存下的输入清单
    比较）；加 `--update-lock` 才接受：版本的 pkgrel 加 1（或用配方里更高的版本），重建，写回锁。
  - 清单里去掉的包：`--update-lock`（不带包名）时从锁里去掉，包文件删除。
  - 版本在宿主上决定，写进容器里的 PKGBUILD 副本（`pkgver=` / `pkgrel=` / `epoch=` 行）；生成的包文件名不是
    `<包>-<锁定的版本>-<arch>.pkg.tar.zst` 时构建失败。
- 有 `pkgver()` 的现有配方：引擎导出 `PSL_FIXED_PKGVER`，配方的 `pkgver()` 里先看它（`pico-copro`、`psl-copro-sim`、`monado-pico` 三个 local 配方加了这一行；
  它们在基础仓库里的版本因此是 `0.1.0-1`、`25.1.0-1` 这样的固定版本，不带 `.r<时间>`）；
  `psl pkg build`（开发仓库）不设这个变量，行为不变。

### 4.3 数据库

`repo-add` 生成的数据库里有 mtime、属主和成员顺序的差异。引擎自己生成 `psl.db` / `psl.files`（普通文件，不是指向
`.tar.gz` 的软链接；内容是 gzip 包着的 GNU tar，成员按名字排序，mtime = `SOURCE_DATE_EPOCH`，uid/gid 0，gzip 头不带
时间和文件名），内容字段与 `repo-add`（pacman 7，不带 `--include-sigs`）相同；测试在容器里用 `pacman -Sy` +
`pacman -Si/-Fl` + 安装证明 pacman 接受它，并与 `repo-add` 的结果逐字段比较（`base/tests/in-container/db-check.sh`）。

- gzip 只用“存储”块（不压缩）：宿主上的 Python 可能是 3.9 也可能更新，zlib 的版本和实现不同时压缩结果不保证相同；
  不压缩就没有这个问题（数据库很小）。单元测试里写死了一个已知输入的摘要，两个 Python 都要算出它。
- 宿主的 Python 标准库读不了 zstd，所以每个包的 `.PKGINFO` 和文件清单在一个只读的一次性容器里（root，没有网络，
  只挂包所在的目录）从包文件本身取出（与 `repo-add` 相同的 `bsdtar` 命令，输出是 JSON）——不用构建容器另外写的
  任何文件。结果缓存在 `out/repo/psl.state/meta/`，按包文件的 sha256 认；缺失时重新取。缓存自己没有别的保护，
  所以 `psl repo sign` 之前和 `psl repo verify --strict` 时从包文件重新取一遍与缓存比较，不一致就不签名
  （`psl repo verify` 不带 `--strict` 时只拿同一份缓存比，看不出缓存被改）。
- 数据库只收锁里登记、文件存在且 sha256 相符的包；每次发布一个包后就重写，所以与仓库目录总是一致。
  数据库变了，它原来的 `.sig` 就删掉（要重新 `psl repo sign`）。

### 4.4 可复现检查

`psl repo verify --rebuild`：在全新的临时仓库目录里把全部包再构建一遍（不读旧包文件），逐个比较 sha256，再比较
`psl.db`、`psl.files`。不相同时列出两个包里不同的成员和它们的权限、sha256（在一次性容器里解开比较；SDK 镜像里
没有 `diffoscope`）。`--rebuild <包名>…` 只重建指定的包，其余的包（可能被依赖）从现有仓库复制 sha256 与锁相符的文件。
测试里有一个故意不可复现的夹具包，证明这一步真的能发现问题。

### 4.5 配方接口

- `repo.conf`：`键 = 值`（`name`、`source_date_epoch`、`packager`、`zstd_level`、`key_uid`）；`pkg = <相对 devtools 的
  配方目录>` 可以重复，顺序 = 构建顺序（被依赖的排前面）。`local/` 下的目录不存在（公开检出）时跳过。
- 配方目录 = PKGBUILD + 源文件 + 可选的 `psl-inputs`。`psl-inputs` 每行声明一个 WORK 输入：

  ```
  [?]<输入> [only=<名字>,…] [exclude=<通配>,…] [require=<名字>,…]
  ```

  `<输入>` 只能是：`stageA/rootfs/overlay`、`stageA/rootfs/packages.txt`、`stageA/out/initramfs`、`kernel/out/psl`、
  `pico-copro`、`monado-pico`（相对 WORK；名单写死在引擎里，配方加不了别的），以及 `@repo-pubkey`（`out/keys/repo`
  的 `pubkey.asc` 和 `fingerprint`，给 `psl-keyring`；私钥文件不读、不挂）。前面加 `?` = 可选：输入不存在时这个包
  跳过并写明（`linux-pico-swan`、`psl-keyring`），不加时输入不存在是错误。被跳过的包不能被别的包在构建时依赖。
  `psl repo list` 的状态因此不只是“跳过”一种：可选输入不在而且锁里没有这个包（或输入所在的工作树整个不在——
  公开检出）= `skipped`；锁里有、包文件完好、只是输入不在 = `unchecked`（包还在仓库和数据库里，但没法核对它是否
  仍与输入相符——`verify` 列出来，`verify --strict` 算失败）；锁里有而包文件缺失或损坏 = `missing` / `mismatch`
  （是问题：`build` 此时也修不了）；必需的输入不在 = `no-input`（是问题）。
  `only=` 只取输入目录顶层的这些名字；`exclude=` 按文件/目录名排除（任何层级）。点文件和编辑器备份总是排除；
  空目录不算输入。`require=`：输入目录顶层必须有这些名字，缺一个就当作“输入不存在”并在跳过的说明里列出缺什么——
  给“目录在、产物还没生成完”的情况用（`kernel/out/psl` 里只有 `config-diff.txt` 时 `linux-pico-swan` 跳过；
  `SHA256SUMS` 是内核构建最后写的文件，有它才算完整）。它只决定输入在不在，不进输入哈希。
  公开配方（`base/pkgs`）的输入都写成可选的：公开检出里没有 WORK，这些包跳过而不是报错。
- 容器里配方能依赖的环境：
  - `$PSL_WORK=/psl/work`：声明的输入的规范化副本在 `$PSL_WORK/<输入>`（`@repo-pubkey` 在 `$PSL_WORK/repo-pubkey/`）；
    现有 local 配方的 `$PSL_WORK/pico-copro` 写法不用改。没声明的输入不存在。
  - `$PSL_FIXED_PKGVER`：锁定的 pkgver（不含 epoch、pkgrel）；`$PSL_BASE_REPO=1`。
  - `$SOURCE_DATE_EPOCH`、`LANG=C`、`LC_ALL=C`、`TZ=UTC`、`umask 022`、没有网络、用户 `psl`（免密 sudo）。
  - `$startdir=/home/psl/psl-base-build/recipe`（配方目录的规范化副本），`BUILDDIR=/home/psl/psl-base-build/build`。
- PKGBUILD 的限制：`pkgname`、`pkgver`、`pkgrel`、`epoch`、`arch`、`depends`、`makedepends`、`checkdepends`、`provides`
  必须是顶格的字面量（引擎在宿主上静态读取；构建后用 `makepkg --printsrcinfo` 核对，不一致就失败）；`arch` 只有
  一个值；`pkgname` / `pkgbase` 必须符合 pacman 的包名规则（它们会成为文件名的一部分）。
  有 `pkgver()` 的配方第一行写 `if [ -n "${PSL_FIXED_PKGVER:-}" ]; then printf '%s' "$PSL_FIXED_PKGVER"; return; fi`。

## 5. 签名

- 密钥：`psl repo key init` 在 `out/keys/repo`（GNUPGHOME）生成 ed25519 签名密钥，不设口令（本机开发密钥；正式发布的
  密钥放哪里是以后的事，见 README）。`psl repo key export` 输出公钥。密钥目录在 `out/` 下，不同步、不入库。
  psl 的其它命令不读这个目录，也不把它挂进任何容器：`psl pkg build` 和 `psl repo build` 不挂密钥；
  `sdk.run_in_sdk(keys=True)`（`psl sdk shell/run`、部署——这些容器有网络）只挂开发 SSH 密钥的两个文件
  （`out/keys/psl_ed25519`、`psl_ed25519.pub`），不挂 `out/keys` 目录。已有密钥时 `key init` 拒绝
  （不覆盖、不删除）。密钥在一次性容器里生成（root，没有网络，只挂密钥目录），目录里除了 gpg 的文件还有公开的
  `pubkey.asc`（`key export` 的输出）和 `fingerprint`。密钥的创建时间也固定为 `SOURCE_DATE_EPOCH`：签名时间是它，
  密钥比签名“新”的话 gpg/pacman 会拒绝。密钥目录只能是 `out/keys/repo` 或它的子目录（测试用的临时密钥在
  `out/keys/repo/.test-*`，测试结束时删除）。
- `psl repo sign`：给每个包文件和 `psl.db`、`psl.files` 生成分离签名 `.sig`。签名在一次性容器里做，只挂密钥目录
  （只读；容器把它复制到自己的 /tmp 再用）和仓库目录。Ed25519 签名本身是确定的，签名包里的时间戳固定为
  `SOURCE_DATE_EPOCH`（`--faked-system-time`），所以同一把密钥重签得到相同的 `.sig`；不同的密钥当然不同——
  “逐字节相同”的范围是包和数据库，不含签名。仓库与锁不一致时不签。
- `psl repo verify --sigs`：一次性容器里只挂仓库目录（只读）、`pubkey.asc` 和 `fingerprint`，逐个核对
  `VALIDSIG <指纹>`；不挂密钥目录。`psl repo verify`（不带 `--sigs`）只看“要么都有 .sig，要么都没有”。
- `psl repo sign` 签的是什么：签之前核对仓库与锁一致，并从包文件重新取元数据与缓存比较（§4.3）——数据库是按
  缓存生成的，不给没核对过的数据库签名。
- `psl-keyring` 包带公钥。没有密钥时仓库照样能构建，镜像构建不验 `[psl]` 的签，并在 `build-info.txt` 和镜像的
  `/etc/pacman.conf` 里写明“未签名”（§6）。有密钥（或锁里有 `psl-keyring`）而仓库没有签名时镜像构建失败，
  除非明确加 `--allow-unsigned`。
- 测试：用临时密钥签名；pacman 在容器里验签通过；改一个字节后验签失败；用另一把密钥签的被拒绝。

## 6. 从仓库构建镜像

`psl image build --from-repo [--ext4] [--base-only] [--meta-order] [--allow-unsigned] [--out 目录]`（= `base/image/build-image.sh`，同样的参数）：

1. 前提：`out/repo/psl` 与锁一致（`psl repo verify --strict`：包在而输入不在、没法核对的包也算失败，元数据缓存也
   核对；否则先 `psl repo build`；签过名的还要 `verify --sigs` 通过）；stageA 的锁定快照缓存（`cache/rootfs-lock-db`、
   `cache/pkg`）和宿主镜像 `psl-alarm-host` 在。
   签名：仓库签过名就验签。没签名时——本机没有密钥而且锁里没有 `psl-keyring`：照常构建（未签名模式）；有密钥
   （或锁里有 `psl-keyring`）：失败，除非加 `--allow-unsigned`（多半是重建之后忘了 `psl repo sign`）。
2. 在 `psl-alarm-host` 的一次性容器里（`--privileged`：要在新根里挂 `/proc` `/sys` `/dev` 再 chroot，与 stageA 的
   mkrootfs 相同的条件；`--network none`）运行 `image/in-container/mkimage.sh`。根目录和中间文件都在容器里，随容器删除。
   挂进去的都是只读的：`stageA/rootfs`（`rootfs.conf`、`packages.lock`、`packages.txt`、可选的 `authorized_keys.local`）、
   锁定的数据库、两个包缓存、仓库目录、公钥的两个公开文件（不挂密钥目录）；只有输出目录可写。
   - 临时 `pacman.conf`：`[psl]` 指向仓库目录（签过名时 `SigLevel = Required`，否则 `Never`），`[core] [extra] [alarm]`
     用锁定的数据库（直接放进 sync 目录）和缓存里的包，ALARM 的包按 `Required` 验签。
   - 装哪些包：`psl-base`；锁里有的话加 `psl-xr`；`linux-pico-swan` 属于阶段 C / 可选，只有加 `--with-kernel` 才装（镜像和虚拟设备默认不依赖它）；仓库签了名而且锁里有 `psl-keyring` 时加它
     （`--base-only` 只装 `psl-base`）。“有没有”按 `psl repo list --json` 的结果定，不看仓库目录里碰巧有什么文件：
     锁里有而状态不是 ok 的包是失败，不是“不装”。pacman 本地库在 `/usr/lib/psl/pacman`。安装日志里出现文件冲突、目录权限不一致
     （为挂载预先建的 `/run`、`/tmp` 除外，stageA 也一样）或失败的安装脚本时构建失败。
   - **事务顺序**：只写 `pacman -S psl-base …` 装出来的包集合与 stageA 完全相同，但事务里包的先后不同，动态分配的
     系统用户（`tss`、`uuidd`、`alpm`、`pcscd`）拿到的 UID/GID 就与 stageA 的镜像不同（实测）。所以默认把
     `packages.txt` 的包按 stageA 的顺序列在前面、`[psl]` 的包跟在后面——结果与 stageA 相同（`/etc/passwd` 等逐字节
     相同），`packages.txt` 的包也和 stageA 一样是“显式安装”。`--meta-order` 是只把 `[psl]` 的包交给 pacman 的做法，
     留着给以后用：等这些用户有了固定的 UID（§8），默认就可以换成它。
   - 核对：`packages.lock` 的每个包都装上了、版本相同；锁以外的只有 `[psl]` 的包和它们带进来的 ALARM 依赖
     （现在只有 `vulkan-icd-loader`），写进 `build-info.txt`。
   - 剩下的系统配置步骤（`pacman.conf`、镜像身份、locale、用户、preset、开发/正式的差别、挂载点、清理、时间戳规范化）
     与 stageA 的 `mkrootfs.sh` 相同——照它的做法写的，不调用也不修改它；差别只有“overlay 由包提供”和 §3.1 写明的
     几处（preset 之后从包文件取回被删、被改的链接并逐个核对目标；正式镜像用 `NoExtract`）。`PSL_DEV_AUTOLOGIN=0`
     构建正式镜像。没有实现的：`PSL_WITH_STOCK_MODULES=1`（原厂模块；镜像因此含专有文件，留在 stageA）。
   - 镜像里的 `/etc/pacman.conf`：只留锁定过的仓库（与 stageA 相同），前面加一段**注释掉的** `[psl]`：

     ```
     # >>> psl
     # （说明：这个镜像的包来自 [psl]；构建时仓库签没签名、验没验签；密钥指纹）
     #[psl]
     #SigLevel = Required DatabaseOptional      （没签名时 Never）
     #Server = <仓库地址>
     # <<< psl
     ```

     `[psl]` 还没有发布的位置，所以不能是生效的一节：pacman 同步时只要有一个仓库取不到数据库，整个 `-Sy` / `-Syu`
     就失败，`core` / `extra` / `alarm` 也不刷新（实测；最初的做法 `Server = file:///var/lib/psl/repo` 就是这样，
     比 stageA 的镜像倒退了）。有了地址之后在设备上去掉注释、填上 `Server`。这一段同时是镜像里“构建时仓库签没签名”
     的记录，也是这个文件与 stageA 的镜像唯一的差别（`compare-tree.py` 按标记去掉它再比较）。
   - `pacman -Sy` 的预演（每次构建都做）：把镜像最终的 `pacman.conf` 原样拿来，只把每个仓库的 `Server` / `Include`
     换成根里一个放着锁定数据库的目录，在根里用镜像自己的 pacman 同步——每个生效的仓库都必须同步成功，否则构建失败。
   - `mkfs.erofs` + verity（在新根里 chroot，用根自己的 `erofs-utils` 和 `/usr/lib/psl/mkverity`），`--ext4` 时另外
     `mkfs.ext4`；参数、卷标和固定 UUID 取自 `stageA/rootfs/rootfs.conf`，命令行与 mkrootfs 相同。
3. 输出 `out/image/`：`psl-rootfs-aarch64.erofs`（+ `--ext4` 时的 `psl-rootfs-aarch64.ext4`，4 GiB 的稀疏文件）、
   `packages.manifest`、`packages.explicit`、`packages.extra-files`（锁以外的每个包的文件清单：`包 路径`）、`tree.list`、
   `tree.sha256`、`verity.info`、`fsck-erofs.log`、`rootfs.du`、`build-info.txt`、`SHA256SUMS`，以及给比较用的
   `etc-pacman.conf`（镜像里 `/etc/pacman.conf` 的全文）和 `packages.desc-alt`（本地库每个 `desc` 在“显式安装 /
   作为依赖安装”两种情况下的 sha256；生成时自检每个 `desc` 正好是两者之一）。原子发布（同目录的临时名 +
   rename；内容没变的文件完全不动；镜像先发布，`SHA256SUMS` 最后）。默认只有 erofs：这次没建 ext4 而目录里有上一次的
   ext4 时把它删掉（它与新的 `SHA256SUMS` 对不上）。同一个输出目录同一时间只有一次构建（锁目录 `.build.lock`）。
4. 镜像可复现：连续两次构建的 erofs 逐字节相同（`tests/image-check.sh`）。`build-info.txt` 里只有 `built_at` 不同。
   ext4 用了与 stageA 相同的固定参数，但没有测过它的可复现性。

与 stageA 镜像的关系（`tests/image-check.sh`、`tests/image-boot.sh`，结果在 README）：

- 文件树比较：`image/compare-tree.py <stageA 的 out/rootfs> <out/image> --overlay <overlay>` 读两边的 `tree.list`、
  `tree.sha256`、`packages.manifest`，给每一处不同归类；归不进任何一类的算“没有解释”，退出码 1。类别：
  - 预期：多出的包和它们的文件（`packages.extra-files`）、pacman 本地库里它们的记录、`/var/lib/psl/cores`（装包时
    tmpfiles hook 按 `psl-filesystem` 的 tmpfiles.d 建的目录；stageA 是装完包才解 overlay，没有这一步；设备上首次启动
    也会建），以及三处“内容不同”——这三处不按路径放行，都核对差别的内容：
    `/etc/pacman.conf`：`etc-pacman.conf` 必须就是镜像里的那份（sha256），去掉 `# >>> psl … # <<< psl` 一段（里面
    只能有注释）和正式镜像的 `NoExtract` 行之后，必须与 stageA 的逐字节相同；
    `/etc/ld.so.cache`：只有多出的包确实带了共享库时才算预期（`--base-only` 时不该不同）；
    本地库的 `desc`（`--meta-order` 时）：stageA 的那份必须正好是 `packages.desc-alt` 里“只差安装原因”的另一种形式。
  - 陈旧：stageA 发布的镜像比它现在的源码旧——overlay 的文件在仓库镜像里等于 overlay 现在的内容而 stageA 的镜像里
    不是；`image-info` 少了新字段。重建 stageA 的镜像后消失。
  - 未解决：`--meta-order` 时动态系统用户的 UID/GID（见上）。默认的顺序下没有。
- 启动：`tests/image-boot.sh`。`psl emu` 不能指定 rootfs，它用 `PSL_STAGEA` 下的 `out/rootfs/psl-rootfs-aarch64.ext4`
  （内核命令行 `psl.root=label:pslroot`）。测试不改 `psl emu`：在 `out/tmp` 下搭一个只有软链接的目录当作 `PSL_STAGEA`
  （`out/rootfs` → 镜像目录，内核、initramfs、`rootfs/` → 真正的 stageA），用专用实例 `psl-base-image`（后端 `none`）
  启动仓库镜像的 ext4，到 `systemctl is-system-running` = `running`，再核对包集合、`[psl]` 的包的文件、密钥环；结束时
  `psl emu reset` 删除实例，临时建的 ext4 也去掉。erofs 槽镜像的启动（只读根 + verity + 按槽的 `/var`）要 stageA 的
  QEMU 测试素材（`out/qemu-assets`），没有测。

## 7. selftest

新增一步 `repo`（在 `pkgs` 之后，当时一共 20 步；后来又加了 `e2e`，现在 21 步；不用模拟器）。每一步都是真实的 `bin/psl …` 子进程：

- 快速部分（每次都跑，约 5 秒）：
  1. 清单一致性：`tests/unit/test_base_manifest.py`（overlay 文件分配、`psl-base` 依赖 = `packages.txt`）。结果里写明
     跑了几个测试、其中几个因为这份检出里没有 stageA / local 的输入而跳过（跳过的不算跑过）。
  2. `psl repo verify --strict`：锁与 `out/repo/psl` 一致，元数据缓存与包文件一致。不一致时先按锁 `psl repo build`
     一次（不加 `--update-lock`：输入漂移就是失败，要人来决定升不升版本），再核对；第一次核对报的问题写进这一步的
     结果（不让“这次按锁构建过”一句话盖住）。`psl repo list --json` 里只能有 ok / skipped / unchecked；unchecked
     （包在、输入不在，没法核对输入）的包名写进结果，除此之外 `--strict` 报的任何问题都是失败。
  3. 数据库可被 pacman 读取：一次性 SDK 容器里 `pacman -Sy`、`-Sl`、逐个 `-Si`、`-Fy`、`-Fl`；包数和版本与锁相同。
  4. 临时密钥签名与验签：在仓库的副本上（`out/tmp` 下；临时密钥在 `out/keys/repo/.test-selftest-<pid>`，结束时都删）
     `key init` → `sign` → `verify --sigs`，再改 `psl.db.sig` 的一个字节，`verify --sigs` 必须失败。内容取决于密钥的包
     （`psl-keyring`，输入是 `@repo-pubkey`）换了密钥就与锁不符，所以副本用去掉它们的清单和锁，数据库由
     `psl repo build`（不起构建容器）重新生成。仓库本身签过名时再对它 `verify --sigs`。
- 慢的部分（`--quick` 时跳过，约 10 秒）：`psl repo verify --rebuild` 重建两个纯脚本包（按 `psl-filesystem`、`psl-base`、
  `psl-devkit`、`psl-emu-guest` 的顺序取仓库里有的前两个）和一个真正编译的小包（`pico-copro`，没有就 `psl-copro-sim`；
  公开检出里两个都没有时只重建脚本包并写明），逐字节相同。全部包的重建、镜像构建和启动放在
  `base/tests/run-all.sh`（`--rebuild`、`--image`、`--boot`），不进默认自测（磁盘和时间）。
- 没有 `base/repo.conf` 的检出记为 SKIP。

## 8. 需要 Stage A 配合（不改它的文件，写进报告）

- overlay 归包之后，`mkrootfs.sh` 应该改成“装 `psl-base`”而不是“解 overlay”；在那之前两边各有一份文件清单，
  靠 §3 的测试保证不漂移。
- `packages.txt` 应该变成 `psl-base` 的依赖（单一来源）。注意顺序：`iptables-legacy` 要排在 `iproute2`（和 `base`）
  前面，见 §3。
- `mkrootfs.sh` 里建的挂载点目录（`/vendor`、`/odm`、`/vendor_dlkm`、`/system_dlkm`、`/android`、`/mnt/vendor/*`）
  放进 overlay（或列成清单）之后可以归 `psl-filesystem`；`pacman-init.service` 可以顺便 `--populate psl`
  （现在由 `psl-keyring` 的 drop-in 补上）。
- 内核（`work/kernel`）和 initramfs 的产物要有稳定的位置、SHA256SUMS 和版本号，`linux-pico-swan` / `psl-initramfs`
  才能定版本。
- `psl-update` 现在只更新根镜像；包化之后“镜像版本”与“包版本”的对应关系要定。
- 动态分配的系统用户（`tss`、`uuidd`、`alpm`、`pcscd`）的 UID/GID 取决于事务里包的先后。要让 `pacman -S psl-base`
  与现在的镜像一致，得给它们定固定的 UID（例如 `psl-filesystem` 带一份排在前面的 `sysusers.d`）；在那之前镜像构建
  按 `packages.txt` 的顺序列包（§6）。
- stageA 发布的 `out/rootfs` 比它的 overlay 和 `mkrootfs.sh` 旧时（`compare-tree.py` 的“陈旧”一类），重建一次
  （实测：重建之后这一类变成 0）；`[psl]` 在设备上没有 `Server`（镜像里是注释掉的一段，§6），要等仓库有了发布位置再定。
- overlay 里 `/etc/systemd/system` 下的“厂商默认值”（屏蔽单元的链接、`default.target`、`sysinit.target.wants/…`）
  挪到 `/usr/lib/systemd/system`（或写进 `10-psl.preset`）：现在它们是包拥有的 `/etc` 软链接，管理员的
  `set-default` / `unmask` 在包升级时被改回去，`preset-all` 又会删掉其中 3 个（§3.1 的“已知的限制”）。挪走之后
  `/etc` 归管理员，镜像构建里“preset 之后取回链接”那一步也可以去掉。
- initramfs 和内核的产物重建之后字节变了而版本号没变（实测过两次）：对应的包只能 `--update-lock`（pkgrel 加 1）。
  产物带上自己的可复现来源（源码版本 + 构建环境的哈希）之后，这两个包才可能回到入库的锁里（§4.2）。

## 9. 公开与本地

- 公开候选（完全原创）：`psl/baserepo.py`、`base/`（配方里的源码来自 stageA 的原创脚本）、`psl-filesystem`、
  `psl-system`、`psl-update`、`psl-initramfs`（不含原厂 ramdisk）、`psl-base`。
- 只在本地：`pico-copro`、`monado-pico`、`psl-copro-sim`、`psl-emu-copro`、`psl-xr`（依赖逆向代码）；
  `psl-keyring`（取决于本机密钥）；`linux-pico-swan` 的二进制包（源码是公开的 ACK，但配置来自原厂 IKCONFIG——
  能否公开由维护者定）。
