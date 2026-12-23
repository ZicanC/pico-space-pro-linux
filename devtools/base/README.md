# PSL 基础层软件包仓库 `psl`

> 状态（2026-12-11）：仓库、签名、从仓库构建镜像都已实现，**只在 Docker 和 QEMU 里验证过**；没有发布到任何地方，
> 没有碰真机。2026-12-14 起 `base/tests/` 的容器测试和 `psl image build --from-repo` 默认在 Builder VM 里（一次性 SDK 环境见
> `tests/sdkctr.sh`，镜像构建用 stageA 的 `builder/job.sh alarm`），`PSL_BUILD_BACKEND=docker` 还走容器；禁用 Docker 时
> `run-all.sh` 的 5 个默认阶段、`--boot` 都通过，`--image` 的两次构建 erofs 逐字节相同，和 stageA 镜像的比较有没有归类的不同：
> stageA 的 rootfs 后来加了本地包（libhybris、psl-compositor、合成器那份 monado-pico 等），`compare-tree.py` 的类别还没跟上，
> 和用哪个后端无关（4 项 FAIL）。原来还有第 5 项“--meta-order 的包集合不同”，是另一个更早就有的问题：`build-info.txt` 的
> `extra_alarm_packages=` 为空时拼出的正则里有空的一支，macOS 的 `grep -E` 报 `empty (sub)expression`，和 stageA 无关；2026-12-14
> 修了 `tests/image-check.sh`（先去掉空行），这一项通过。设计和文件格式见 [`DESIGN.md`](DESIGN.md)；这里是用法、实际跑出来的结果和没做的事。
> 三位评审提了 20 条意见，逐条核实和修正的记录在 §12；**§12.2 是最终状态上的测试结果**，§5 里更早的数字保留作历史。

## 1. 这是什么

stageA 的 rootfs 是“装一批 Arch Linux ARM（ALARM）的包，再把 `overlay/` 解上去”。这里把 PSL 自己的那一层
（overlay、initramfs、内核、XR 运行时、开发层）做成 pacman 软件包，放进一个仓库 `psl`：

- **可复现**：同样的输入（配方、WORK 里声明的输入、SDK 镜像的锁、`repo.conf`）构建出逐字节相同的包文件和数据库。
  版本和每个包文件的 sha256 记在锁里，`psl repo build` 每次都核对。锁有两个文件：入库的 `base/versions.lock`
  （输入全是源码的包）和本机的 `out/repo/psl.local/versions.lock`（输入里有本机密钥或别的流水线产物的包：
  `psl-keyring`、`psl-initramfs`、`linux-pico-swan`），见 §2 末尾和 DESIGN §4.2。
- **带签名**：包和数据库的分离签名；私钥只在本机的 `out/keys/repo`。
- **能装出系统**：`psl image build --from-repo` 从这个仓库加锁定的 ALARM 快照装出系统镜像，文件树与 stageA 的镜像
  对得上（§5.4），镜像本身也逐字节可复现。

它不替换开发仓库 `psl-local`（`psl pkg build`、`psl deploy --pkg` 用的那个，版本按时间递增，不追求可复现）。
同一个目标上不要把 `[psl]` 和 `[psl-local]` 混着用：三个 local 包在 `[psl]` 里是固定版本（`0.1.0-1`、`25.1.0-1`），
比 `psl-local` 里带 `.r<时间>` 的版本低。

## 2. 包清单

构建顺序就是表里的顺序（`repo.conf`）。大小是 `out/repo/psl` 里包文件的字节数。

| 包 | 版本 | 架构 | 字节 | 内容 | 运行依赖 | 配方 |
|---|---|---|---|---|---|---|
| `psl-filesystem` | 0.4.0-2 | any | 11570 | overlay 的 `/etc`、tmpfiles、preset；`/etc/fstab`、`/etc/locale.gen` 经 divert | `filesystem` `glibc` `systemd` `sudo` `openssh` `busybox` | `base/pkgs` |
| `psl-system` | 0.4.0-1 | any | 18267 | overlay 的 `/usr` 里除更新工具以外的全部（系统脚本、单元、`bootstate`、alpm hook） | `psl-filesystem` `bash` `busybox` `kmod` `wpa_supplicant` `e2fsprogs` `util-linux` `pacman` `systemd` | `base/pkgs` |
| `psl-update` | 0.4.0-1 | any | 12546 | `psl-update`、`mkverity`、`mkupdate`、`psl-boot-success.service` | `psl-system` `bash` `erofs-utils` `cryptsetup` `device-mapper` `openssl` `rsync` `tar` `e2fsprogs` `util-linux` | `base/pkgs` |
| `psl-initramfs` | 0.3.0-2 | aarch64 | 2017788 | stageA 的 initramfs 和 `psl-tool`（原样） | — | `base/pkgs` |
| `linux-pico-swan` | 6.12.58-1 | aarch64 | 14098935 | **阶段 C / 可选**：`work/kernel` 自编的内核 `Image` 和 103 个模块、depmod 索引、config；镜像默认不装（`--with-kernel`） | `kmod` | `base/pkgs` |
| `psl-keyring` | 1-1 | any | 4629 | `[psl]` 的签名公钥的 pacman 密钥环 + `pacman-init.service` 的 drop-in | `pacman` | `local/base-pkgs` |
| `pico-copro` | 0.1.0-1 | aarch64 | 52903 | 协处理器库和 `copro-cli` | `glibc` | `local/pkgs` |
| `psl-copro-sim` | 0.1.0-1 | aarch64 | 27000 | 协处理器模拟器（`monado-pico` 的 check() 要用；不进基础镜像） | 见配方 | `local/pkgs` |
| `monado-pico` | 25.1.0-1 | aarch64 | 967721 | Monado + PICO 驱动 | `dbus` `libusb` `vulkan-icd-loader` … | `local/pkgs` |
| `psl-base` | 0.4.0-1 | any | 3323 | 元包：整个基础系统 | `psl-filesystem` `psl-system` `psl-update` `psl-initramfs` + `stageA/rootfs/packages.txt` 的 35 个 ALARM 包 | `base/pkgs` |
| `psl-xr` | 0.1.0-1 | any | 3196 | 元包：XR 运行时 | `pico-copro` `monado-pico` | `local/base-pkgs` |
| `psl-devkit` | 0.1.0-1 | any | 6618 | 开发层（不进基础镜像） | 见配方 | `pkgs` |
| `psl-emu-guest` | 0.2.0-1 | any | 8228 | 模拟器专用（不进基础镜像） | 见配方 | `pkgs` |
| `psl-emu-copro` | 0.1.0-1 | any | 5652 | 模拟器专用（不进基础镜像） | `psl-emu-guest` `psl-copro-sim` `monado-pico` `pico-copro` | `local/pkgs` |

```
psl-base ──> psl-update ──> psl-system ──> psl-filesystem ──> filesystem glibc systemd sudo openssh busybox
   │  └────> psl-initramfs
   └───────> packages.txt 的 35 个 ALARM 包（闭包 = stageA/rootfs/packages.lock 的 177 个包）
psl-xr ────> monado-pico、pico-copro
（psl-base 不依赖 linux-pico-swan、psl-keyring、psl-xr：它们不一定存在，镜像构建在仓库里有它们时另外装）
```

overlay 的每个文件属于且只属于 `psl-filesystem` / `psl-system` / `psl-update` 中的一个（每个配方的 `overlay.files`）；
devtools 里不存 overlay 的副本，构建时从只读输入复制。`mkrootfs.sh` 做的其它事哪些归包、哪些归镜像构建，见 DESIGN §3.1。

两个包的输入在这次工作期间被别的会话改过，锁跟着更新了（都是 `psl repo build --update-lock <包>` 再 `psl repo sign`）：

- `linux-pico-swan`：2026-12-11 内核会话的产物（`kernel/out/psl`，kernelrelease `6.12.58-android16-6-maybe-dirty-4k`）
  出来之后才第一次构建并登记进锁。
- `psl-initramfs`：stageA 在当天 19:19Z 重建了 initramfs（版本号还是 0.3.0，字节变了），`psl repo verify` 报“输入与锁
  不同”，于是升到 0.3.0-2。

- `psl-filesystem`：评审之后改了安装脚本（§12 的 PKG-1），升到 0.4.0-2。

WORK 里的输入以后每变一次，对应的包就漂移一次：`psl repo verify`（和 selftest 的 `repo` 步骤）会失败并指出是哪个包，
要人来决定 `--update-lock`。这是有意的——锁不自动跟着输入走。

**两个锁文件、一份版本历史。** 表里的 `psl-initramfs`、`linux-pico-swan`、`psl-keyring` 是“本机的包”：输入是 stageA /
内核会话的构建产物和本机的签名公钥，哈希只在这台机器、这一刻成立。它们的锁条目在 `out/repo/psl.local/versions.lock`
（不入库；它不是缓存，别删），其余 11 个包在入库的 `base/versions.lock`。`psl repo` 的命令读的时候把两份合并。
`base/versions.history`（和 `out/repo/psl.local/versions.history`）记每个包写进过锁的最高版本：以后定的版本一定
比它新，所以一个版本号只对应一份内容。**不要手工删锁条目来“保持版本”**——下一次构建会从历史里的版本接着加 pkgrel。

## 3. 用法

```sh
# 仓库
bin/psl repo list                      # 每个包的版本、状态、有没有签名。状态：ok / drift / new / missing / mismatch /
                                       #   no-input（必需的输入不在）/ unchecked（包在、输入不在，没法核对）/ skipped
bin/psl repo build                     # 按 versions.lock 构建缺的包；结果的 sha256 必须等于锁里的值
bin/psl repo build --update-lock [包]  # 输入变了：接受新的输入（pkgrel 加 1），重建，写回锁
bin/psl repo verify                    # 锁 ↔ 输入 ↔ 包文件 ↔ 数据库（不起容器，1 秒左右）
bin/psl repo verify --strict           # 再严一层：unchecked 的包也算失败；起一个只读容器核对数据库依据的元数据缓存
bin/psl repo verify --rebuild [包…]    # 在全新的目录里重建，逐字节比较（全部包约 3.5 分钟）
# 签名
bin/psl repo key init                  # 第一次：在 out/keys/repo 生成本机的签名密钥（已有时拒绝）
bin/psl repo sign                      # 给每个包和 psl.db、psl.files 生成 .sig（包或数据库变了要重签）；签之前核对仓库和元数据
bin/psl repo verify --sigs             # 只用公钥核对全部 .sig
bin/psl repo key export                # 输出公钥
# 镜像
bin/psl image build --from-repo        # out/image/psl-rootfs-aarch64.erofs（+ verity）和清单，约 25 秒
bin/psl image build --from-repo --ext4 # 另外生成可写的开发根 ext4（4 GiB 稀疏文件，实际占用约 0.85 GiB）
# 测试
base/tests/run-all.sh                  # 默认的阶段，约 2 分钟；--rebuild --image --boot 或 --all 加上慢的阶段
bin/psl selftest --only repo           # 自测里的 repo 一步，约 10 秒
```

`psl repo build` 开始前核对 SDK（默认是 Builder VM 的 SDK 根，Docker 后端是 SDK 镜像）与它的锁一致（rootfs 的包集合变了要先 `psl sdk build --relock`）。并行度用
`PSL_JOBS`（这台机器上用 3）。构建前宿主把配方和输入复制成副本、按副本算哈希、容器只挂副本：别的会话在构建
期间改 WORK 不会让锁和包对不上；正好在复制的时候被改，构建会停下说“输入在读取的过程中变了”，等对方改完再来一次。

## 4. 从仓库构建镜像

`bin/psl image build --from-repo`（= `base/image/build-image.sh`）2026-12-14 起默认在 Builder VM 里用 `stageA/builder/job.sh alarm`
（锁定的引导 tarball 解开的目录，代替 `psl-alarm-host` 镜像）运行；`PSL_BUILD_BACKEND=docker` 时在 `psl-alarm-host` 的一次性容器里
（`--privileged`、没有网络，和 stageA 的 rootfs 构建一样的条件）。两种都做这些事：

1. 核对锁定的 ALARM 数据库和缓存里的包与 `stageA/rootfs/packages.lock` 一致；`[psl]` 签过名时按 `SigLevel = Required`
   验签，ALARM 的包也验签。
2. `pacman -S` 把系统装进空根（本地库在 `/usr/lib/psl/pacman`）：`psl-base`，锁里有的话加 `psl-xr`，
   仓库签了名时加 `psl-keyring`；自编内核包 `linux-pico-swan` 属于阶段 C，只有加 `--with-kernel` 才装。开始前要 `psl repo verify --strict` 通过；装哪些包按
   `psl repo list` 的结果定——锁里有而不完好的包是失败，不是“不装”。
3. 做 `mkrootfs.sh` 里除“解 overlay”以外的系统配置：`pacman.conf`、`image-info`、locale、用户、preset、开发镜像的
   免密 sudo、挂载点、清理、时间戳规范化——照它的做法写的，不调用也不修改 stageA 的任何文件。参数、卷标、固定 UUID
   在运行时从 `stageA/rootfs/rootfs.conf` 读。
4. `mkfs.erofs` + verity 哈希树（用新根自己的工具），可选 `mkfs.ext4`；输出原子发布到 `out/image/`：
   `psl-rootfs-aarch64.erofs`、`SHA256SUMS`、`build-info.txt`、`packages.manifest`、`packages.explicit`、
   `packages.extra-files`、`tree.list`、`tree.sha256`、`verity.info`，以及给比较用的 `etc-pacman.conf`、
   `packages.desc-alt`。

选项：`--ext4`；`--base-only`（只装 `psl-base`）；`--meta-order`（见下）；`--allow-unsigned`（本机有签名密钥而仓库没有
签名时，不加它构建会失败——多半是重建之后忘了 `psl repo sign`）；`--out 目录`；环境变量 `PSL_DEV_AUTOLOGIN=0`
构建正式镜像（去掉串口 root 自动登录——写 `NoExtract`，包升级时不会回来——和免密 sudo；这个变体只构建过代码路径，
没有单独测）。默认不建 ext4；目录里有上一次的 ext4 时这次构建会把它删掉（它和新的 `SHA256SUMS` 对不上）。

三件和 stageA 的做法不一样、值得知道的事：

- **事务顺序**。只写 `pacman -S psl-base` 装出来的包集合与 stageA 完全相同，但 pacman 安排的先后不同，动态分配的
  系统用户拿到的 UID 就不同（实测：`tss` 972→969、`uuidd` 971→972、`alpm` 970→971、`pcscd` 969→970，`/etc/passwd`
  等 4 个文件和 `/var` 下 2 个目录的属主跟着变）。所以默认把 `packages.txt` 的包按 stageA 的顺序列在前面，`[psl]` 的包
  跟在后面，结果与 stageA 逐字节相同。`--meta-order` 是只交 `[psl]` 的包的做法；等这些用户有了固定 UID（§9）再改默认。
- **preset-all 之后恢复包文件**。`systemctl preset-all` 会删掉 `psl-filesystem` 里的 3 个链接；构建从包文件里取回
  （stageA 是把 overlay 再解一次），之后 `pacman -Qk` 必须干净，并且 `[psl]` 的包在 `etc/systemd/system` 下的
  14 个软链接的目标逐个与包里的比较（`-Qk` 看不出目标被改）。
- **镜像里的 `[psl]` 是注释掉的**。`/etc/pacman.conf` 在锁定的三个仓库前面多一段注释（`# >>> psl` … `# <<< psl`，
  里面是注释掉的 `[psl]`、`SigLevel`、`Server`，以及构建时仓库签没签名）。仓库还没有发布的位置；一个取不到数据库的
  仓库会让 `pacman -Sy` / `-Syu` 整个失败、连 `core` / `extra` / `alarm` 也不刷新，所以不能留一节生效的 `[psl]`
  （最初的 `Server = file:///var/lib/psl/repo` 就是这个问题）。每次构建都用镜像最终的 `pacman.conf` 预演一遍
  `pacman -Sy`（`build-info.txt` 的 `pacman_sync_check=ok repos=alarm,core,extra`）。
- **已知的限制：`/etc/systemd/system` 下的链接属于包**。`psl-filesystem` 拥有默认 target、屏蔽单元这些 `/etc` 软链接
  （软链接进不了 `backup=()`）：设备上 `systemctl set-default` / `unmask` / `disable` 改过的，`psl-filesystem` 升级或
  重装时会被悄悄改回去；设备上跑 `systemctl preset-all` 会删掉其中 3 个，之后 `pacman -Qk psl-filesystem` 报缺文件
  （重装这个包可以恢复）。要消除得把它们挪到 `/usr/lib/systemd/system`，这要 stageA 改 overlay（§9 第 10 条）。

镜像里所有文件的 mtime 都是 `SOURCE_DATE_EPOCH`（与 stageA 相同），所以 `pacman -Qkk` 会对每个文件报“mtime 不符”；
看文件在不在用 `pacman -Qk`。

## 5. 验证记录

2026-12-11，Apple Silicon 的 macOS + Docker Desktop，`PSL_JOBS=3`，同时有别的会话在跑内核构建。日志都在
`logs/base/`（本地，不入库；家目录和 Docker 配置路径已经从日志里去掉）。

### 5.1 `base/tests/run-all.sh`

第一次全部阶段：`run-all.sh --all`，`logs/base/run-all-20261211-190526.log`，8 个阶段全部 PASS：

| 阶段 | 结果 | 用时 | 内容 |
|---|---|---|---|
| unit | PASS | 3 s | `test_baserepo`、`test_base_manifest`、`test_base_image`：84 个测试，Python 3.9.6 和 3.14.3 各一遍 |
| repro | PASS | 60 s | 引擎测试（夹具包），9 步，62 条 PASS，见 §6（`repro-check-20261211-190529.log`） |
| verify | PASS | 1 s | `psl repo verify`、`verify --sigs`：14 个包与锁一致，签名有效 |
| install | PASS | 27 s | 真实仓库装进空根，19 条 PASS，见 §5.2 |
| linux | PASS | 36 s | `linux-pico-swan` 的配方用假的内核产物走一遍，5 步（`linux-fixture-check-20261211-190657.log`） |
| rebuild | PASS | 203 s | `psl repo verify --rebuild`：14 个包和两个数据库在全新目录里重建，逐字节相同 |
| image | PASS | 134 s | 镜像构建、可复现、与 stageA 比较，5 步 |
| boot | PASS | 73 s | 镜像在模拟器里启动 |

那一次 boot 阶段的检查都通过了，但测试结束时的清理有个 bug（没能去掉临时建的 ext4），修好后单独重跑过 boot
（`run-all-20261211-191559.log`，PASS）。

之后 stageA 重建了 initramfs 和 rootfs 镜像，`psl-initramfs` 升到 0.3.0-2（§2）。在最终的仓库状态上又跑了一次
`run-all.sh --only unit,verify,install,image,boot`：`logs/base/run-all-20261211-192615.log`，5 个阶段全部 PASS
（unit 2 s、verify 2 s、install 17 s、image 79 s、boot 107 s）。**§5.2–§5.5 的数字都来自这一次**
（`install-check-20261211-192619.log`、`image-check-20261211-192636.log`、`image-boot-20261211-192755.log`）。
`repro`、`linux`、`rebuild` 三个阶段在那个状态上没有重跑；`psl-initramfs` 0.3.0-2 单独做过
`psl repo verify --rebuild psl-initramfs`（逐字节相同）。评审之后在最终状态上把 8 个阶段全部重跑了一遍（§12.2）。

全量单元测试（Python 代码最后一次改动之后）：`/usr/bin/python3 -m unittest discover -s tests/unit` 和
`python3 -W error::DeprecationWarning -m unittest discover -s tests/unit` 都是 608 个测试，OK。

`bin/psl selftest --only repo`（最终的仓库状态）：PASS，7.8 秒（`logs/selftest-20261211-143048.log`；`--quick` 时 4.5 秒，
跳过重建）——清单测试 23 个；仓库与锁一致
（14 个包）；pacman 读到 14 个包；临时密钥签名、验签、改一个字节后被拒绝；仓库的签名有效；重建 `psl-filesystem`、
`psl-base` 逐字节相同。带这一步的完整 selftest（20 步）没有在这里跑。（2026-12-12 跑过：带 `repo` 的完整自测当时 21 步，全部 PASS，
见 [devtools/README.md](../README.md) §5；M5.9 的无 Docker 回归里也通过。）

### 5.2 安装测试（`install-check.sh`，SDK 容器，没有网络，不用 `--privileged`）

- ALARM 的包和 `[psl]` 都按 `SigLevel = Required` 验签；`pacman-key --verify` 对 16 个 `.sig`（14 个包 + 2 个数据库）通过。
- `pacman -Sp psl-base` 的闭包 = `packages.lock`（177 个包，版本相同）+ 本仓库的 5 个包。
- `pacman -S psl-base psl-xr psl-keyring` 装进空根：187 个包，没有文件冲突，没有目录权限警告。
- overlay 的 72 个条目都在：58 个文件（内容、权限、属主相同，2 个经 divert）、14 个软链接、3 个目录，各自属于
  预期的包；102 个路径与 stageA 镜像的 `tree.list` 在类型、权限、属主、链接目标上相同。
- `pacman -Qkk` 干净；initramfs 的文件与 stageA 的 `SHA256SUMS` 相符；gen-unit-overrides 生成了两个覆盖单元；
  密钥环文件正确。
- 这个测试没有装 `linux-pico-swan`（它在镜像构建和启动测试里装）。目标根里没有 `/proc`、`/sys`，
  systemd-tmpfiles 和 journal catalog 两个 hook 在这里失败（列在日志里，不算失败）；镜像构建挂了它们，没有失败的 hook。

### 5.3 镜像（`image-check.sh`）

- `bin/psl image build --from-repo`：成功，约 25 秒。188 个包 = 锁里的 177 个 + `[psl]` 的 10 个
  （`linux-pico-swan` `monado-pico` `pico-copro` `psl-base` `psl-filesystem` `psl-initramfs` `psl-keyring` `psl-system`
  `psl-update` `psl-xr`）+ 它们带进来的 `vulkan-icd-loader`。根的表观大小 829M，erofs 426549248 字节。
- **可复现**：在另一个全新的目录里再构建一次，erofs 逐字节相同（sha256 `fd0eb53d98eb9d63…`），`SHA256SUMS`
  （erofs、`packages.manifest`、`tree.list`、`tree.sha256`）相同，`build-info.txt` 只有 `built_at` 一行不同。
  `psl-initramfs` 升版本之前的仓库状态下也是这样（那时是 `00cfff17a05f04c3…`，前后多次构建都相同）。
- ext4 没有专门测可复现性；旧仓库状态下前后三次 `--ext4` 构建记下的 sha256 相同（`8503a499d35592e1…`）。

### 5.4 与 stageA 镜像的比较（`base/image/compare-tree.py`）

比较了两次，对照的是 stageA 当时发布的 `out/rootfs`（都是 177 个包、40850 个路径）。每一处不同都归了类，
“没有解释”的两次都是 0。

| 对照的 stageA 镜像 | 仓库镜像 | 路径数 | 只在仓库镜像 | 预期 | 陈旧 | 未解决 | 没有解释 |
|---|---|---|---|---|---|---|---|
| `built_at=2026-12-11T15:41:18Z` | 默认（psl-base + XR + 内核 + 密钥环） | 41156 | 306 | 319 | 4 | 0 | 0 |
| 同上 | `--base-only` | 40884 | 34 | 40 | 4 | 0 | 0 |
| 同上 | `--base-only --meta-order` | 40884 | 34 | 75 | 4 | 6 | 0 |
| `built_at=2026-12-11T19:18:23Z`（stageA 重建之后） | 默认 | 41156 | 306 | 319 | **0** | 0 | 0 |
| 同上 | `--base-only` | 40884 | 34 | 40 | **0** | 0 | 0 |
| 同上 | `--base-only --meta-order` | 40884 | 34 | 75 | **0** | 6 | 0 |

stageA 镜像里的路径在仓库镜像里一个都不少；两边共有的 40850 个路径里，类型、权限、属主、链接目标全部相同
（默认顺序下），内容不同的只有 `/etc/pacman.conf` 和 `/etc/ld.so.cache`。`--base-only` 的镜像与 stageA 重建后的镜像相比，
共有的路径里内容不同的只有 `/etc/pacman.conf` 一个文件。各类差别：

| 类别 | 数量（默认镜像） | 原因 |
|---|---|---|
| 多出的包 | 11 | `[psl]` 的 10 个包和 `vulkan-icd-loader`（`monado-pico` 的依赖） |
| 多出的包的文件 | `linux-pico-swan` 196、`monado-pico` 30、`pico-copro` 9、`vulkan-icd-loader` 8、`psl-keyring` 5、`psl-filesystem` 5、`psl-initramfs` 4 | stageA 的镜像没有内核、XR、密钥环；`psl-initramfs` 把 initramfs 和 `psl-tool` 放进了根（`/usr/lib/psl/boot/`、`/usr/bin/psl-tool`）；`psl-filesystem` 的 5 个是 divert 的副本（`/usr/share/psl-filesystem/divert/etc/{fstab,locale.gen}` 和目录） |
| pacman 本地库的记录 | 47 | 多出的 11 个包各自的 `desc`、`files`、`mtree`、`install` |
| tmpfiles 建的目录 | 2 | `/var/lib/psl`、`/var/lib/psl/cores`：装包时 systemd-tmpfiles 的 hook 按 `psl-filesystem` 带的 `psl-cores.conf` 建的。stageA 是装完包才解 overlay，构建时没有这一步；设备上首次启动也会建 |
| `/etc/pacman.conf` | 1 | 多了 `[psl]` 一节（4 行） |
| `/etc/ld.so.cache` | 1 | 多出的包带了共享库（`--base-only` 时这一项没有） |
| 陈旧：overlay 比 stageA 的镜像新（只在第一次比较） | 3 | `/usr/bin/psl-update`、`/usr/lib/psl/bootstate`、`/usr/lib/psl/mkupdate`：仓库镜像里的内容 = overlay 当时的内容，stageA 那份镜像是这几个文件改动之前建的 |
| 陈旧：`image-info`（只在第一次比较） | 1 | stageA 那份镜像是旧的 `mkrootfs.sh` 建的，没有 `IMAGE_SEQ`、`MIN_INITRAMFS_API` 两行 |
| 只在 `--meta-order` 时：安装原因 | 35 | `packages.txt` 的 35 个包在本地库里记成“作为依赖安装”（`desc` 多一个 `%REASON%`） |
| 只在 `--meta-order` 时（未解决）：系统用户的 UID | 6 | `/etc/passwd`、`group`、`shadow`、`gshadow` 和 `/var/lib/libuuid`、`/var/lib/tpm2-tss/system/keystore` 的属主，见 §4 |

“陈旧”的 4 处在 stageA 重建镜像之后消失了（第二次比较），说明归类是对的：那不是两种构建方法的差别。
`tree.sha256` 两边格式相同，比较用了它（普通文件的内容），不只是大小。

### 5.5 启动（`image-boot.sh`）

`psl emu` 不能指定 rootfs，它启动 `PSL_STAGEA` 下的 ext4。测试不改 `psl emu`、不写 stageA：在 `out/tmp` 下搭一个只有
软链接的目录当作 `PSL_STAGEA`（`out/rootfs` 指向 `out/image`，测试内核、initramfs 指向真正的 stageA），临时构建 ext4，
用专用实例 `psl-base-image`（后端 `none`，SSH 端口 2262）启动。同一时间只起一个模拟器：已有别的实例在运行时测试记为 SKIP。

结果（`logs/base/image-boot-20261211-192755.log`，最终的仓库状态；之前两次的结果相同）：

- `psl emu start`：SSH 可用；`systemctl is-system-running` = **running**，没有失败的单元。
- `/usr/lib/psl/image-info` 的版本 = `build-info.txt` 的 `0.4.0-20261210`；根是 ext4；客体里 `pacman -Q` = `packages.manifest`
  （188 个包）；`[psl]` 的 10 个包 `pacman -Qk` 没有缺失的文件。
- sshd、systemd-networkd、systemd-resolved、psl-devnodes、psl-zram、psl-create-homedir、pacman-init 都是 active；
  首次启动的 `pacman-init` 经 `psl-keyring` 的 drop-in 把 `[psl]` 的公钥加进了密钥环。
- UID：`psl` 1000、`tss` 972、`uuidd` 971（与 stageA 的镜像相同）。
- 结束时实例删除，临时的 ext4 去掉，默认目标没有变。

启动用的是 stageA 的测试内核（模拟器的做法），**不是**镜像里 `linux-pico-swan` 的内核；这个包在这里只验证了
“装得上、文件齐”。

## 6. 可复现的证据

- 引擎（`repro-check.sh`，夹具包）：三次全新构建（一次沿用第一次的锁，一次独立生成锁并用 `-j1`）的包和数据库
  sha256 相同，两把独立生成的锁相同；输入变了不加 `--update-lock` 被拒绝并指出是哪个文件；损坏或丢失的包文件按锁
  重建出相同的字节；**反例**——故意不可复现的夹具包——`verify --rebuild` 报“不可复现”并列出不同的成员。
- 真实仓库：`psl repo verify --rebuild` 在全新的目录里重建全部 14 个包（含编译的 `pico-copro`、`psl-copro-sim`、
  `monado-pico` 和 14 MB 的 `linux-pico-swan`），每个包和 `psl.db`、`psl.files` 逐字节相同（§5.1 的 rebuild 阶段）。
- 数据库：`psl.db` / `psl.files` 是引擎自己生成的（成员排序、固定 mtime、gzip 只用存储块），与 `repo-add` 的结果逐字段
  相同，pacman 能 `-Sy`、`-Si`、`-Fl`、安装。
- 镜像：两次构建的 erofs 逐字节相同（§5.3）。
- 范围：都是同一台机器上的重复构建。换一台机器（别的 CPU、别的 Docker 版本、Linux 宿主）没有验证。
  “逐字节相同”的范围是包、数据库和镜像；签名取决于密钥，`psl-keyring` 的内容也取决于密钥（下一节）。

## 7. 签名方案与密钥

- 密钥：ed25519，`psl repo key init` 在一次性容器里生成，放在 `out/keys/repo`（GNUPGHOME，0700），**不设口令**——
  这是本机的开发密钥。`out/` 不入库、不同步；除了 `psl repo sign` 和 `key export`，psl 的命令都不读这个目录，
  包构建和镜像构建的容器不挂它（镜像构建只拿 `pubkey.asc` 和 `fingerprint` 两个公开文件的副本）。已有密钥时
  `key init` 拒绝，不覆盖、不删除。
- 签名：每个包文件和 `psl.db`、`psl.files` 各一个分离签名 `.sig`。签名时间固定为 `SOURCE_DATE_EPOCH`，所以同一把密钥
  重签得到相同的 `.sig`。包或数据库变了，旧的数据库签名会被删掉，要重新 `psl repo sign`；只有一部分文件有签名时
  `psl repo verify` 报问题。
- 验签：`psl repo verify --sigs` 只用公钥；pacman 这一侧，`[psl]` 在构建镜像和安装测试时都是 `SigLevel = Required`。
  测试证明了：有效签名通过；数据库或包改一个字节被拒绝；缺 `.sig` 被拒绝；另一把密钥签的被拒绝。
- 公钥怎么到设备上：`psl-keyring` 包带 `psl.gpg`、`psl-trusted`；首次启动时 `pacman-init.service` 经它的 drop-in
  `pacman-key --populate psl`（启动测试里确认过）。
- `psl-keyring` 的内容取决于本机的密钥，所以它的锁条目在本机的锁里（`out/repo/psl.local/versions.lock`），不在入库的
  `base/versions.lock` 里：换一台机器或换一把密钥，它是“锁里没有”（`new`），`--update-lock` 只写那台机器自己的锁。
- 没有密钥也能用：仓库照样构建，镜像构建不验 `[psl]` 的签、不装 `psl-keyring`，`build-info.txt` 写 `repo_signed=0`，
  镜像的 `/etc/pacman.conf` 里那段注释也写明没有验签。**有**密钥（或锁里有 `psl-keyring`）而仓库没有签名时，镜像
  构建失败，要明确加 `--allow-unsigned`（`image-check.sh` 第 6 步把 `.sig` 暂时挪开测了这两种情况）。
  完全没有密钥的机器上的构建没有单独跑过。
- 开发 SSH 密钥和签名密钥分开：`psl sdk shell` / `psl sdk run` / 部署用的容器（有网络）只挂 `out/keys/psl_ed25519`
  和它的 `.pub` 两个文件，不再挂整个 `out/keys`（`out/keys/repo` 在里面）。
- 没解决的：正式发布用的密钥放在哪里、怎么轮换和吊销，没有设计。`psl-revoked` 现在是空的。

## 8. 公开与本地

- 公开候选（原创）：`psl/baserepo.py`、`base/` 的全部（`repo.conf`、`versions.lock`、`pkgs/` 的 6 个配方、`image/`、
  `tests/`）、`pkgs/` 的两个开发层包。`base/pkgs` 的配方不带 stageA 的文件，构建时从只读输入复制；输入都写成可选的，
  没有 WORK 的公开检出里这些包跳过，不报错。
- 只在本地（`local/`）：`pico-copro`、`psl-copro-sim`、`monado-pico`、`psl-emu-copro`、`psl-xr`（依赖逆向代码）；
  `psl-keyring`（取决于本机密钥）。
- 待定：`linux-pico-swan` 的配方是公开候选，但它的二进制包里的内核配置来自原厂的 IKCONFIG，能不能公开由维护者定。
- `base/versions.lock` 里有 5 个 local 包（`pico-copro`、`psl-copro-sim`、`monado-pico`、`psl-xr`、`psl-emu-copro`）的
  条目；公开检出里它们显示 skipped。`psl-keyring`、`psl-initramfs`、`linux-pico-swan` 的条目不在里面（本机的锁）。
- 生成物都在 `out/`（不入库）：`out/repo/psl`、`out/repo/psl.state`（缓存，可删）、`out/repo/psl.local`（本机的锁，
  别删）、`out/keys/repo`、`out/image`。

## 9. 需要 Stage A 配合的事

不改 stageA 的文件，这里只列出来：

1. `mkrootfs.sh` 改成“装 `psl-base`”而不是“解 overlay”，`packages.txt` 变成 `psl-base` 的依赖（单一来源）。在那之前
   两边各有一份文件清单，靠 `tests/unit/test_base_manifest.py` 保证不漂移：overlay 加了文件而这里没分配，测试失败。
2. `psl-base` 的依赖里 `iptables-legacy` 要排在 `iproute2` 和 `base` 前面，否则 pacman 先选中 nft 版的 `iptables`，
   留下锁里没有的 `nftables`。
3. 给动态分配的系统用户（`tss`、`uuidd`、`alpm`、`pcscd`）定固定的 UID/GID。现在它们取决于事务里包的先后；
   镜像构建靠“按 `packages.txt` 的顺序列包”才与现在的镜像一致（§4）。
4. `systemctl preset-all` 之后要恢复被它删掉的包文件（3 个链接）；正式镜像去掉自动登录要用 `NoExtract`，只删文件的话
   包升级时会回来。（第 10 条做了之后这一步可以去掉。）
5. `mkrootfs.sh` 里建的挂载点目录（`/vendor`、`/odm`、`/vendor_dlkm`、`/system_dlkm`、`/android`、`/mnt/vendor/*`）
   放进 overlay 之后可以归 `psl-filesystem`；`pacman-init.service` 可以顺便 `--populate psl`。
6. 内核和 initramfs 的产物保持现在的位置和 `SHA256SUMS`（`kernel/out/psl`、`stageA/out/initramfs`）；版本变了要改
   对应配方的 `pkgver`（check() 会拦住）。内核产物每变一次，`linux-pico-swan` 就要 `--update-lock` 并重签。
7. stageA 的产物（overlay、initramfs、内核）每改一次，对应的包就要 `--update-lock` 并重签（§2）；发布的 `out/rootfs`
   比 overlay 旧时 `compare-tree.py` 会把差别归到“陈旧”（§5.4）。
8. rootfs 的包集合变了，SDK 镜像就过期：`psl repo build` 会拒绝，要先 `psl sdk build --relock`；之后每个包的输入哈希
   都变，下一次 `--update-lock` 全部包的 pkgrel 加 1。
9. 要定的事：`[psl]` 在设备上的 `Server`（镜像里现在是注释掉的一段，没有地址）；包化之后 `psl-update` 的“镜像版本”
   与包版本怎么对应；内核包里的 `Image` 怎么进启动分区（这个包只把它放在 `/usr/lib/psl/boot/`，不写任何分区）。
10. overlay 里 `/etc/systemd/system` 下的厂商默认值（`default.target`、屏蔽单元的链接 `hibernate.target` /
    `sleep.target` / `suspend.target` / `serial-getty@ttynull.service`、`sysinit.target.wants/proc-sys-fs-binfmt_misc.mount`
    等）挪到 `/usr/lib/systemd/system`（或写进 `10-psl.preset`），`/etc` 留给管理员。现在它们是包拥有的 `/etc` 软链接：
    管理员的 `set-default` / `unmask` 在包升级时被改回去，`preset-all` 会删掉其中 3 个（§4 的“已知的限制”）。
11. initramfs、内核的产物重建之后字节变了而版本号不变（这次遇到两回）：对应的包只能 `--update-lock`。产物要是带上
    可复现的来源（源码版本 + 构建环境），`psl-initramfs` / `linux-pico-swan` 才可能回到入库的锁里；现在它们的锁条目
    只在本机（§2）。

## 10. 没做的、没验证的

- 没有发布，没有真机；`psl image flash`、`psl device *` 仍然硬禁用，这里的代码不调用 fastboot / adb / edl。
- erofs 槽镜像没有启动过（只读根 + verity + 按槽的 `/var` 要 stageA 的 QEMU 测试素材 `out/qemu-assets`，它不在，
  也不能替 stageA 生成）。启动测试用的是同一次构建的 ext4。erofs 只经过 `fsck.erofs` 和哈希树生成。
- `linux-pico-swan` 的内核没有启动过；模拟器用的是 stageA 的测试内核。
- 正式镜像（`PSL_DEV_AUTOLOGIN=0`）、`PSL_WITH_STOCK_MODULES=1`（没有实现）都没有构建过。未签名的镜像只构建过
  `--base-only --allow-unsigned` 这一种（§12）；完全没有密钥的机器上没有跑过。
- 包的升级：`psl-filesystem` 的安装脚本在真的目标根里测过重装（= 升级的脚本路径，三种情况，§12 的 PKG-1）；
  真的“旧版本 → 新版本”的 `pacman -U`、卸载（`pacman -R`）、其它包的升级没有测过。
- 可复现只在这一台机器上验证过；Linux 宿主（uid 映射）没有测。
- ~~带 `repo` 步骤的完整 `psl selftest`（20 步）没有在这里跑。~~ 2026-12-12 跑过带 `repo` 的完整自测（当时 21 步，全部 PASS，
  见 [devtools/README.md](../README.md) §5）；M5.9 的无 Docker 回归里也通过。
- 三个 overlay 包都把整个 overlay 声明为输入：overlay 里改任何一个文件，三个包的 pkgrel 一起加 1。
- 镜像构建在容器的文件系统里写约 1.3 GiB（`--ext4` 时更多），随容器删除；Docker Desktop 的虚拟磁盘文件会因此变大，
  不会马上缩回去。

## 11. 磁盘占用

| 路径 | 大小 |
|---|---|
| `out/image`（只有 erofs 和清单） | 414M |
| `out/repo/psl`（14 个包 + 签名 + 数据库） | 17M |
| `out/repo/psl.state`（缓存）、`out/repo/psl.local`（本机的锁） | 380K、8K |
| `out/keys/repo` | 28K |
| `logs/base` | 约 0.8M |
| `base/` + `local/base-pkgs/` | 约 0.4M |

测试的临时文件（第二份镜像、临时 ext4、模拟器实例、临时密钥）都在 `out/tmp`、`out/emu`、`out/keys/repo/.test-*` 下，
结束时删除。

## 12. 评审之后的修正（2026-12-11）

三位评审（可复现、安全、正确性）提了 20 条意见。每一条都先对着代码和产物核实，再改；能加回归测试的都加了。
20 条全部属实（没有一条是评审看错了）；其中 PKG-2 这里改不了（要 stageA 改 overlay），只写明了限制。

### 12.1 逐条

| 编号 | 问题 | 改了什么 | 回归测试 |
|---|---|---|---|
| R1 | 输入哈希在宿主上算，容器晚一步才复制同一份输入：别的会话在中间改了输入，锁里是 A 的哈希、包是 B 建的 | 构建前宿主把配方和输入复制成规范化的副本，哈希按副本算，容器只挂副本；副本的哈希与决定版本时的不同就停下（`stage_inputs`） | `test_r1_*`（3 个）；真实容器里重做了评审的实验（见下） |
| R2 | 包从清单里去掉再加回来、或手工删锁条目，版本从配方里的重新开始：同一个文件名两份内容，版本后退 | `versions.history` 记每个包写进过锁的最高版本，去掉条目也不删；`new` / `bump` 定的版本一定比它新 | `test_r2_version_never_reused`、`DecideTest.test_floor` |
| R3 | 输入哈希只记直接写出名字的本仓库依赖；经 `provides` 或间接装进容器的没记 | 依赖取闭包（认 `provides`，`provides` 也要是字面量并与 srcinfo 核对）；构建后把容器里实际装着的本仓库包与哈希里记的比较，不同就失败 | `test_r3_*`（3 个） |
| R4、LOCK-1 | 入库的锁里有只在本机成立的条目（`psl-keyring` 取决于本机密钥，`psl-initramfs`、`linux-pico-swan` 取决于别的流水线的产物） | 锁拆成两个文件：这三个包的条目在 `out/repo/psl.local/versions.lock`（不入库）；旧布局能读，`--update-lock` 时搬走。范围的限制写进了 DESIGN §4.2 | `test_r4_*`（2 个，其中一个核对真实的 `base/versions.lock` 里没有本机的包）；`linux-fixture-check.sh` 多一条 |
| R5、ENG-1 | 输入不在的包一律 `skipped`：包文件丢了、坏了、必需的输入没了，`verify` / `list` / 签名 / 镜像构建都看不出来 | 状态细分：`unchecked`（包在、输入不在）、`missing` / `mismatch`（文件有问题，照常报）、`no-input`（必需的输入不在）；只有“锁里没有”或“整个工作树不在”才是 `skipped`。`verify --strict` 把 `unchecked` 也算失败；镜像构建用 `--strict`，装哪些包看 `psl repo list` 而不是看目录里有什么文件 | `test_r5_*`（2 个）、`test_eng1_targets_come_from_the_lock_not_from_a_glob` |
| R6 | 决定包字节的引擎代码不在输入哈希里，只有手工维护的 `ENGINE_FORMAT` | 单元测试把 `ENGINE_FORMAT` 和那些代码（构建脚本、规范化、写版本）的摘要钉在一起，只改一边就失败 | `EnginePinTest` |
| R7 | `PSL_BASE_ALLOW_STALE_SDK=1` 时还能 `--update-lock`：锁里 SDK 的身份是按文件算的，包却是别的镜像建的 | 这个开关不能和 `--update-lock` 一起用（直接失败） | `test_r7_stale_sdk_cannot_update_lock` |
| R8 | “逐字节相同”的日常证据偏薄：自测只重建脚本包；全量重建没有在最终的锁上跑过 | 自测慢的部分多重建一个编译的包（`pico-copro`）；`run-all.sh --all` 在最终的锁上重跑（§12.2）。没做：`--update-lock` 时每个包构建两次再写锁 | `test_rebuild_includes_one_compiled_package` |
| T1 | 宿主跟着结果目录（构建容器可写）里的软链接读文件：构建脚本可以让宿主把任何宿主文件（签名私钥）复制进仓库 | 结果目录里的东西一律 `O_NOFOLLOW` 打开、只认普通文件；包文件先复制到宿主自己的目录再核对、发布 | `test_t1_*`（2 个）；真实容器里跑了完整的攻击链（见下） |
| T2 | `psl sdk shell/run`、部署的容器（有网络）挂着整个 `out/keys`，签名私钥在里面 | `run_in_sdk(keys=True)` 只挂开发 SSH 密钥的两个文件 | `test_t2_sdk_containers_never_get_the_signing_key` |
| T3 | `psl.db` 是按元数据缓存生成的，缓存只按包的 sha256 认；改了缓存，数据库里的依赖就和包不一致，照样被签名 | 元数据只从包文件本身取（只读容器，输出 JSON），不再用构建容器写的旁路文件；`psl repo sign` 之前和 `verify --strict` 时从包文件重新取一遍与缓存比较 | `test_t3_*`（2 个）、`test_meta_fallback_reads_from_container` |
| T4 | 有密钥而仓库没签名时，镜像构建悄悄出一个没验签的镜像，镜像里没有记录 | 这种情况失败，除非加 `--allow-unsigned`；镜像的 `/etc/pacman.conf` 里那段注释写明构建时签没签名，`build-image.sh` 结尾也打印 | `test_t4_*`；`image-check.sh` 第 6 步真的构建了一次未签名的镜像 |
| T5 | PKGBUILD 的包名、锁里的文件名直接拼进路径，没有校验 | 包名按 pacman 的规则校验；锁里 `files` 的键只能是不带路径的包文件名，值只能是 sha256 | `test_parse_pkgbuild_rejects`、`test_t5_lock_file_names_are_validated` |
| PKG-1 | `psl-filesystem` 的安装脚本用 `cmp`，镜像里没有（没有 diffutils）：每次升级，没改过的 `/etc/fstab`、`/etc/locale.gen` 都不换新，还提示“被改过” | 改用 `busybox cmp`（`busybox` 是它的依赖），比较本身失败时说明原因。包升到 0.4.0-2 | `install-check.sh` 在装好的目标根里重装三次（没改过 / 改过 / 被删掉）；`InstallScriptTest` |
| PKG-2 | `/etc/systemd/system` 下的链接属于包：管理员的 `set-default` / `unmask` 升级时被改回去，`preset-all` 会删掉包文件 | **没改**（镜像必须与 stageA 的逐字节一致，要 stageA 改 overlay）。限制写进了 §4、DESIGN §3.1，交给 stageA（§9 第 10 条） | — |
| IMG-1 | 镜像的 `pacman.conf` 里 `[psl]` 指向一个没有数据库的目录：`pacman -Sy` / `-Syu` 整个失败，`core` / `extra` / `alarm` 也不刷新（比 stageA 的镜像倒退） | `[psl]` 改成注释掉的一段；每次构建都用镜像最终的 `pacman.conf` 预演 `pacman -Sy`，同步不了就失败 | `test_img1_no_unreachable_repo_in_the_image`；每次镜像构建 |
| IMG-2 | preset 之后只检查包文件在不在，链接的目标被改了看不出来 | `[psl]` 的包在 `etc/systemd/system` 下的每个软链接，目标与包里的逐个比较，不同就取回，最后不一致就失败 | `test_img2_*`；每次镜像构建（14 个链接） |
| IMG-3 | `compare-tree.py` 对 `/etc/pacman.conf`、`/etc/ld.so.cache`、本地库的 `desc` 只按路径就算“预期” | 三处都核对内容：`pacman.conf` 去掉标记的那段注释后必须与 stageA 的逐字节相同；`ld.so.cache` 只有多出的包确实带共享库才算预期；`desc` 必须正好只差 `%REASON%` | `test_img3_*`（4 个） |
| TEST-1 | 自测的 `repo` 步骤把跳过的测试算作跑过；verify 失败后按锁重建，结果里只剩一句“这次按锁构建过” | 结果里写明跳过了几个；第一次核对报的问题写进结果；`--strict` 的问题只有 `unchecked` 可以放过并且写明 | `test_unittest_counts_include_skipped`、`test_only_unchecked_problems_are_tolerated` |

核实时重做的实验：

- PKG-1：改之前的包上跑新加的升级测试，3 条都 FAIL，输出里是评审说的 `.INSTALL: line 26: cmp: command not found`
  和两条假的“被改过”（`logs/base/install-check-20261211-200342.log`）；改之后 3 条 PASS。
- IMG-1：新的预演在镜像的根里用镜像自己的 pacman 和最终的 `pacman.conf` 同步，`alarm core extra` 都成功
  （`build-info.txt`：`pacman_sync_check=ok repos=alarm,core,extra`）。
- R1（真实的 SDK 容器，夹具包）：容器启动前往 `packages.txt` 里加一行。包里的文件是构建开始时的内容；输入保持被改的
  样子时 `list` 报 `drift`；改回去之后 `verify` 没有问题，`verify --rebuild` 逐字节相同（评审那次是“不可复现”）。
- T1（真实的 SDK 容器）：一个恶意配方在 `build()` 里把 `/psl/result/<包文件名>` 做成指向宿主文件的软链接，构建脚本的
  `cp` 在容器里顺着它写成功了；宿主拒绝（`Too many levels of symbolic links`），仓库目录里没有那个宿主文件的内容，
  锁没有写。这两个实验的输出在 `logs/base/review-fix-exp.log`。

修正引擎之后，输入哈希的算法对现有的包没有变（`psl repo verify` 在改完引擎、还没重建任何包的时候就是一致的），
`ENGINE_FORMAT` 仍然是 `psl-base-build/1`；构建脚本确实改了（不再写旁路的元数据文件、多写一份“装着的本仓库包”），
全量重建证明 14 个包的字节没有变（§12.2 的 rebuild）。

### 12.2 最终状态上的测试结果

仓库：14 个包，`psl-filesystem` 0.4.0-2，其余版本不变；重新签名。镜像：重建（`psl-filesystem` 和 `pacman.conf` 变了）。

`base/tests/run-all.sh --all`（`logs/base/run-all-20261211-201142.log`），8 个阶段全部 PASS：

| 阶段 | 结果 | 用时 | 内容 |
|---|---|---|---|
| unit | PASS | 4 s | `test_baserepo`、`test_base_manifest`、`test_base_image`：116 个测试，Python 3.9.6 和 3.14.3 各一遍 |
| repro | PASS | 62 s | 引擎测试（夹具包），9 步，62 条 PASS（`repro-check-20261211-201146.log`） |
| verify | PASS | 2 s | `psl repo verify`、`verify --sigs`：14 个包与锁一致，签名有效 |
| install | PASS | 34 s | 22 条 PASS，比以前多 3 条升级测试（`install-check-20261211-201250.log`） |
| linux | PASS | 66 s | 5 步，20 条 PASS，多一条“锁条目在本机的锁里”（`linux-fixture-check-20261211-201324.log`） |
| rebuild | PASS | 242 s | `psl repo verify --rebuild`：14 个包和两个数据库在全新目录里重建，逐字节相同（16 行“重建相同”） |
| image | PASS | 191 s | 6 步，16 条 PASS（`image-check-20261211-201832.log`）：构建；第二次构建 erofs 逐字节相同（sha256 `8294ef3bb6a3ec3d…`，426549248 字节）；与 stageA 比较；`--base-only`；`--meta-order`；未签名 |
| boot | PASS | 204 s | 仓库镜像（临时的 ext4）在模拟器里启动到 `running`，9 条 PASS（`image-boot.log`） |

与 stageA 镜像的比较（`compare-tree.py`，现在三处内容差别都是核对过的）：默认镜像 预期 319 / 陈旧 0 / 未解决 0 /
没有解释 0；`--base-only` 40 / 0 / 0 / 0；`--base-only --meta-order` 75 / 0 / 6 / 0（35 个 `desc` 确认只差 `%REASON%`，
6 处是 §4 说的系统用户 UID）；未签名的 `--base-only`：没有“没有解释”的。数字与评审之前相同——`pacman.conf` 的差别从
“多一节 `[psl]`（4 行）”变成了“多一段注释（7 行）”。

收尾（文档改完之后、代码不再动的状态）：

- 全量单元测试：`/usr/bin/python3 -m unittest discover -s tests/unit`（3.9.6）和
  `python3 -W error::DeprecationWarning -m unittest discover -s tests/unit`（3.14.3）都是 643 个测试，OK
  （评审之前是 608 个）。
- `base/tests/run-all.sh`（默认的 5 个阶段）：`logs/base/run-all-20261211-202907.log`，全部 PASS
  （unit 116 个测试、repro 62 条、verify、install 22 条、linux 20 条）。
- `bin/psl repo verify`：一致；`bin/psl repo verify --strict --sigs`：一致，签名有效。
- `bin/psl selftest --only repo`：PASS，41 秒（`logs/selftest-20261211-152821.log`，当时全量单元测试在同时跑）——
  清单测试 23 个；仓库与锁一致（`--strict`，14 个包）；pacman 读到 14 个包；临时密钥签名、验签、篡改后被拒绝；
  仓库的签名有效；重建 `psl-filesystem`、`psl-base`、`pico-copro` 逐字节相同。

### 12.3 评审之后仍然没做的

- PKG-2（`/etc/systemd/system` 下的链接属于包）：要 stageA 改 overlay（§9 第 10 条）。
- `psl-base` 0.4.0-1 这个版本号在评审之前被用过两次（重排依赖之后手工删了锁条目再建）。版本历史是从现在的锁开始记的，
  管不到那一次；旧的那份只在本机存在过。以后不会再发生（R2）。
- `--update-lock` 时每个包构建两次、两次相同才写锁（R8 的可选建议）没有做：写锁仍然是单次构建，靠之后的
  `verify --rebuild` 发现不可复现。
- `psl pkg`（开发仓库 `psl-local`）的结果目录有 T1 同类的读法（宿主直接读 `decision.json`、`built.txt`；包文件是发布
  容器复制的，不经宿主，所以不会把宿主文件复制进仓库）。`psl/pkg.py` 不在这次修改的范围里，没有动。
- 未签名的状态写在镜像的 `/etc/pacman.conf` 的注释里，没有写进 `/usr/lib/psl/image-info`（那个文件的格式归 stageA，
  加字段会让它与 stageA 的镜像不同）。
- 入库的锁里的包，输入来自别的工作树的源码（overlay、`pico-copro`、`monado-pico`）：别的检出里这些源码不是同一个版本时
  照样会 `drift`。锁记的是“这些源码的这个版本”，没有记它们的提交号。
- 可复现仍然只在这一台机器上验证过。

## 13. 方向调整之后的状态（2026-12-11）

- 自编内核整体移到阶段 C：`linux-pico-swan` 标成“阶段 C / 可选”。镜像默认不装它（要装加 `--with-kernel`），
  虚拟设备和自测不依赖 `WORK/kernel` 的产物；`kernel/out/psl` 不存在时这个包在 `psl repo list` 里是 `skipped`，
  `psl repo verify --strict` 照样通过。它的包文件、签名、本机锁条目和状态文件已经删掉；配方和它的夹具测试保留
  （`base/pkgs/linux-pico-swan/`、`base/tests/linux-fixture-check.sh`、`base/tests/fixtures/` 里它用到的部分）。
  把配方目录移走时要同时删掉 `base/repo.conf` 里的 `pkg = base/pkgs/linux-pico-swan` 一行和 `run-all.sh` 的 `linux` 阶段。
- 上面各节里“默认镜像”的数字（多出的包 11 个、`linux-pico-swan` 196 个文件等）是装内核包时记的；现在的默认镜像
  少这一个包，最近一次 `run-all.sh --all`（`logs/base/run-all-20261211-204742.log`）是在不装内核包的情况下全部通过的。
- 自测的 `repo` 步骤原来把“可选输入不在而跳过”的包当成“被重建”，已修正（`repo_all_reused`，有单元测试）。

## 14. 锁跟上各模块已提交的输入（2026-12-12）

§2 的包表是 2026-12-11 的版本，留作历史。现在的仓库是 **15 个配方、14 个包**（`linux-pico-swan` 的输入不在，跳过）：

| 包 | 版本 | 相对上一把锁 |
|---|---|---|
| `psl-filesystem` / `psl-system` / `psl-update` | 0.4.0-5 / 0.4.0-4 / 0.4.0-4 | 各加 1：三个包共用的 `overlay-install.sh` 改了（`# shellcheck shell=bash`、`${变量}` 的写法），overlay 没有变 |
| `psl-copro-sim` | 0.1.0-4 | 加 1：copro-sim 带录制回放（`-DCOPRO_SIM_REPLAY`，输入多了 `simulator/backend`），`monado/pico-swan/sim` 的源码变了 |
| `monado-pico` | 25.1.0-20 | 从 -7 跳到 -20：驱动补丁变了，配方合并了合成器的全部 11 个补丁；合成器那边同名的包顺序编到 -12，基础仓库从 -20 起错开 |
| `psl-simulator` | 0.1.0-1 | 新包（`local/pkgs/psl-simulator`，输入 `simulator` 的 `app`、`render`、`tools`、`psl_sim`、`scenarios`） |
| `psl-base`、`psl-xr`、`psl-devkit`、`psl-emu-guest`、`psl-emu-copro`、`pico-copro` | 不变 | 输入哈希没变 |
| `psl-initramfs`、`psl-keyring`（本机的锁） | 0.3.0-4、1-3 | 不变 |

每个版本为什么变，写在 `base/versions.history` 里键以 `#` 开头的条目中（引擎不把它们当版本下限，写锁时原样保留；
`tests/unit/test_baserepo.py` 的 `test_history_notes_are_kept_and_not_versions`）。配方能声明的 WORK 输入多了 `simulator`。

实际跑过的（日志都在构建副本的 `devtools/logs/closeout/`）：

- `psl repo build --update-lock`：退出码 0，重建 6 个包、沿用 8 个（`repo-update-lock-20261212-103351.log`）。
- `psl repo sign`，然后 `psl repo verify --strict --sigs`：“与 base/versions.lock 一致，签名有效”。
- `psl repo verify --rebuild`（全部包，全新目录）：14 个包和 `psl.db`、`psl.files` **逐字节相同**，16 行“重建相同”
  （`repo-verify-rebuild-20261212-103604.log`）。仍然只是这一台机器上的重复构建。

要知道的两件事：

- **更新锁会删掉仓库目录里被顶替的包文件**（引擎的 `cleanup_stale`：仓库目录里只留锁登记的文件，`psl repo verify` 也把多余的包文件
  算作问题）。compositor 的 rootfs 构建和 desktop 的容器测试按 `psl-copro-sim-*.pkg.tar.zst` 通配取这个目录里的包，所以它们下一次拿到的
  是 0.1.0-4。更新前仓库目录的完整副本和两份旧锁在 `out/repo/psl.retired/20261212-before-lock-update/`（不入库，可以删）。
- **锁文件写在哪里**。`psl repo build --update-lock` 写的是它运行的那份 `devtools/base/`，也就是构建副本；而构建副本是从主仓库生成的，
  别的会话的 `tools/workspace.py` 一看到“构建副本有独立修改”就停。这次的做法：更新期间把构建副本的 `versions.lock`、`versions.history`
  随时拷回主仓库（内容相同就不算独立修改），结束后在主仓库里补说明条目再 `prepare`。更稳妥的做法是直接让引擎写主仓库的那一份
  （`psl repo build --update-lock --lock <主仓库>/devtools/base/versions.lock`），这次没有这样做，没有验证过。

### 14.1 `base/tests/run-all.sh` 在更新后的仓库上（2026-12-12）

| 阶段 | 结果 | 说明 |
|---|---|---|
| unit、repro、verify、install、linux | PASS | `logs/base/run-all-20261212-153816.log`：117 个单元测试、引擎测试 62 条、仓库与锁一致且签名有效、安装测试 22 条、内核包配方 20 条 |
| rebuild | 没有经这个脚本跑 | 单独跑的 `psl repo verify --rebuild` 就是这个阶段做的事（上面，逐字节相同） |
| image | **FAIL（5 项）** | `logs/base/run-all-20261212-154551.log`、`image-check-20261212-154554.log`。可复现的部分通过（两次构建的 erofs 逐字节相同，sha256 `833d17cb7449…`，614760448 字节）；失败的 5 项全部是“与 stageA 的镜像比较”，见下 |
| boot | PASS | `logs/base/run-all-20261212-160106.log`、`image-boot-20261212-160106.log`：仓库镜像（临时的 ext4，带 `monado-pico 25.1.0-20`）在模拟器里启动到 `running`，没有失败的单元，客体里 `pacman -Q` = `packages.manifest`（262 个包），`[psl]` 的 9 个包 `-Qk` 没有缺失的文件，9 条 PASS。第一次尝试被跳过（显示测试的实例在运行），等它停了才跑的 |

image 阶段上一次跑是 2026-12-11 15:52，那之后 stageA 冻结的镜像变了两处，这个阶段从那时起就过不了，只是没有人再跑它：

1. **stageA 的包集合里有了字体和图形会话**，装包时 fontconfig 的 hook 生成的缓存文件带时间戳，两次构建不同
   （第一次重跑，`image-check-20261212-154011.log`：只差 `/var/cache/fontconfig/` 下两个文件）。stageA 的 `mkrootfs.sh` 在同一时间
   加了“删掉这些缓存”，`base/image/in-container/mkimage.sh` 没有跟。**这次补上了**（同样的一行），可复现恢复。
2. **stageA 的镜像预装了 5 个本地包**（`rootfs/local-packages.txt`：`android-headers`、`libhybris`、`psl-hybris`、`psl-compositor`，以及合成器
   构建的 `monado-pico 25.1.0-4`），基础仓库里没有前四个，`monado-pico` 是这边自己的版本（现在 `25.1.0-20`）。`compare-tree.py` 把它们列为
   “没有解释”：默认镜像 452 处、`--base-only` 476 处。**这一条没有处理**：要么把这几个包也纳入基础仓库，要么让比较工具认识 stageA 的
   本地包清单，两种都要先定方向。和这次的锁更新无关（更新前 `monado-pico` 是 `25.1.0-7`，同样与 stageA 的 `-4` 不同）。

### 14.2 又跟上一次（2026-12-23）

| 包 | 版本 | 相对上一把锁 |
|---|---|---|
| `monado-pico` | 25.1.0-31 | 配方合并了合成器 `25.1.0-22` 的 `layer-color-scale-bias.patch`，编译选项多一项 |
| `psl-copro-sim` | 0.1.0-6 | `sim.c` 能从实时输入收到眼睛和右手。配方里 `README.md` 的校验值从 12 月 15 日起就不对，包构建不了，改正了 |
| `psl-simulator` | 0.1.0-2 | `psl_sim` 的手（关节、捏合）变了 |

其余 11 个包没有变。`psl repo build --update-lock` 重建这三个包用了 73 秒，`psl repo sign` 后 `psl repo verify --strict --sigs` 一致，`psl repo verify --rebuild`
14 个包和两个数据库逐字节相同（91 秒），`psl selftest --only repo` 通过。锁先从构建副本拷回主仓库，再在主仓库里补说明，然后把说明拷回构建副本。

配方的校验值不对到这次才发现，因为中间没有构建过这个包。`tests/unit/test_local_recipes.py` 现在核对所有配方里的校验值，改了文件忘了改它，单元测试就失败。
