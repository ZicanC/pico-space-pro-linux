# PSL 安装 / 还原（`psl install`、`psl restore`、`psl simdev`）

> **状态：只在模拟设备和 QEMU 里验证过。没有真机，没有刷写过任何东西。**
> 真机路径在代码里存在，但被闸门关着（§5）：今天对真机的任何调用都以退出码 3 结束，不启动 `fastboot`。
> `psl image flash`、`psl device unlock|lock|recovery|backup|reboot-bootloader` 仍然硬禁用，这里的命令不替代它们。

设计（计划的每一步、前提检查、撤销动作）在 [`DESIGN.md`](DESIGN.md)；这份文档讲怎么用、怎么测、测到了什么、离真机还差什么。

## 1. 这些命令做什么、不做什么

| 命令 | 做什么 |
|---|---|
| `psl install --device sim:<名字>` | 在 super 里建 6 个 PSL 逻辑分区（`psl_meta`、`psl_home`、`psl_var0`、`psl_var1`、`psl_root0`、`psl_root1`，default 组，名字不带 `_a/_b`），写入 rootfs / var / home / meta 镜像，最后把当前槽的 `init_boot` 换成 PSL 的。默认只打印计划；`--execute` 才执行 |
| `psl restore --device sim:<名字>` | 先刷回**安装时那个槽**的原厂 `init_boot`，再删除 `psl_*` 分区，核对结果与安装前的记录一致；核对不了的项目单独列出来。幂等，不依赖 journal。删除数据要 `--yes-delete-psl-data`；Virtual A/B 更新没合并完时只能 `--init-boot-only` |
| `psl simdev create/info/boot/set/reconnect/digest/log` | 模拟设备：按布局档案生成的分区文件（super 里是真的 liblp 元数据，其余内容是本工具生成的假数据）和假的 fastboot（`provision/fake-fastboot`），带故障注入 |

不做的事：

- **不解锁 bootloader**，也不重新锁定。锁定的设备一律拒绝。
- 不改 GPT，不碰 `userdata`、`persist`、`modem`、`boot`、`vendor_boot` 等任何其它分区，不切换 A/B 槽，不用 EDL。
- 不发 `erase`、`format`、`-w`、`flashing …`、`oem …`、`set_active`、`update`、`flashall`、`wipe-super`：命令白名单里没有它们，
  发出之前就抛错。
- 不对真机做任何事（包括只读的演练），直到阶段 0 确认并由维护者改代码常量（§5）。

安装器只有一条执行路径：永远通过 `fastboot` 命令行。模拟时这个命令行是 `provision/fake-fastboot`，所以演练测到的
就是真机会跑的那份代码；但假 fastboot 的行为和报错文字是按 AOSP 的公开行为写的，**没有和真机对过**（§6）。

组成：`psl/lp.py`（liblp 元数据读写）、`psl/avb.py`（vbmeta / boot 头解析）、`psl/simdev.py` + `provision/fake-fastboot`、
`psl/provision.py`（计划、前提检查、journal、回滚、真机闸门）、`provision/layouts/swan.json`（设备布局，只有结构）。

宿主侧的状态（模拟设备在 `<设备目录>/host-state/`）：`journal.json`（执行日志）、`backup.json`（安装前的记录，执行到 I1
才写，之后不会被演练覆盖）、`backup.candidate.json`（每次演练读到的状态）、`lock`（执行中的互斥锁）。

## 2. 在模拟设备上试一遍

下面的输出是 2026-12-11 在 macOS（Apple M4，Python 3.9.6）上真实运行的结果，有删节（`…`）。
默认的 rootfs 是 stageA 的 `out/rootfs/psl-rootfs-aarch64.ext4`（4 GiB）；var / home / meta 没有给镜像时自动用
`mkfs.ext4 -b 4096` 生成空白镜像（2026-12-14 起不用 Docker，见下面“空白镜像”）。模拟设备的 `init_boot` 是对应的假镜像。

**空白镜像。** 卷标是分区名，UUID 和 hash 种子由卷标算出，时间固定（`E2FSPROGS_FAKE_TIME=1700000000`），同样的输入得到
同样的字节。生成方式由 `PSL_PROVISION_MKFS` 选：

| 值 | 用什么 | 说明 |
|---|---|---|
| `auto`（默认） | 先 `host`，不能用时 `builder` | 不会自动选 Docker |
| `host` | 宿主的 e2fsprogs（`PSL_E2FS_SBIN`，默认 Homebrew 的 `/opt/homebrew/opt/e2fsprogs/sbin`，Builder VM 造盘也要它） | 版本必须等于阶段 A rootfs 锁定的 e2fsprogs（现在是 1.47.4），配置用 `provision/mke2fs.conf`（同一版本的默认配置），不读宿主的配置。三个镜像约 0.2 秒 |
| `builder` | Builder VM 的 SDK 根（`psl builder sdk-run`） | 三个镜像共用一次开机，约 10 秒 |
| `docker` | 原来的 `psl-sdk:latest` 镜像 | 只在明确要求时用；`PSL_PROVISION_RUNNER=docker` 而没设 `PSL_PROVISION_MKFS` 时也走它 |

三种方式用同样的 `mkfs.ext4` 参数。同一版本的 `mkfs.ext4` 在 macOS 和 Linux 上只差超级块（含备份）里的两个字段：目录哈希的
符号标志（看编译器的 `char` 有没有符号，macOS arm64 有，Linux arm64 没有）和写入量统计 `s_kbytes_written`（mkfs 自己写了多少：
macOS 上给普通文件写零是真写，计数大；Linux 用 fallocate 清零不计数，但元数据的写入照样计，也不是 0。2026-12-14 实测 16 MiB 的
镜像 macOS 5341、Builder VM 145，256 MiB 的 33113、273）。生成后一律统一：目录哈希改成无符号（Linux arm64 的值）、写入量清零
（约定的值，哪个平台的 mkfs 都不会正好写出 0）、重算校验和，所以三种方式的结果逐字节相同。2026-12-14 实测 16 MiB、256 MiB、
256 MiB 和 3 GiB（24 个块组、5 个备份超级块）的镜像，宿主和 Builder VM 的 sha256 都相同，`e2fsck -fn` 干净。Docker 方式没有实测
（本机没有 `psl-sdk` 镜像）：它和 SDK 根用的是阶段 A 锁定的同一个 e2fsprogs 包，参数和环境也相同，所以推断它现在的结果也相同；
和以前 Docker 生成的镜像相比，推断只差 `s_kbytes_written` 变成 0（`dumpe2fs` 不再显示 “Lifetime writes”），没有拿两份镜像比较过。

宿主状态目录里已经有大小和类型都对的镜像（`images/<分区名>.ext4`）时直接沿用，不重新生成、也不改写它（若它被挂载写过，改目录哈希
的符号会弄坏目录索引）。2026-12-14 以前生成的镜像超级块和现在的不同，字节也就不同：这时会给一条警告，要现在的字节就删掉那个文件
再运行。

新建的模拟设备和量产真机一样**读不回分区**（`fetch=user-build`），所以“恢复包与设备对得上”走证据 (b)：`--vbmeta-digest`。
模拟设备上这个值由 `psl simdev create` / `psl simdev info` 给出，相当于用户在设备锁定且正常启动时抄下来的
`ro.boot.vbmeta.digest`。

```
$ bin/psl simdev create --small --name demo
[psl] 已创建模拟设备 out/simdev/demo（锁定，digest b19031b09719f255）
[psl] fetch=user-build（和量产真机一样读不回分区）：psl install 要加 --vbmeta-digest c7dea5aa…f703e7

$ bin/psl install --device sim:demo                    # 新建的模拟设备和出厂的真机一样是锁定的
  [FAIL] 2 bootloader 已解锁
         bootloader 是锁定的（unlocked: no）。锁定状态下换 init_boot 会让设备拒绝启动，也刷不进去。本工具不提供解锁，也不会尝试。
…
结论：前提检查没有通过（2、7、8、9、10），拒绝执行；没有发出任何写命令。          [退出码 1]

$ bin/psl simdev set --name demo --unlocked yes        # 模拟“用户已经自己解锁了”
$ bin/psl install --device sim:demo                    # 没有给 digest：没有证据，拒绝
  [FAIL] 7 恢复包与这台设备对得上
         设备不支持 fetch，读不回分区；又没有给 --vbmeta-digest（…）。没有证据说明这个恢复包能把设备还原，拒绝
结论：前提检查没有通过（7、8、9、10），拒绝执行；没有发出任何写命令。              [退出码 1]

$ bin/psl install --device sim:demo --vbmeta-digest c7dea5aa…f703e7     # 演练：只发 getvar / devices / fetch
PSL 安装计划（演练：只发只读命令，没有改动设备）
设备：sim:demo  序列号 PSLSIM0001  product swan  模式 bootloader  当前槽 a
前提检查：
  [PASS] 1 设备身份 … [PASS] 7 恢复包与这台设备对得上
         证据 (b)：设备不支持 fetch；--vbmeta-digest 与从 kit 算出的 vbmeta 摘要一致（c7dea5aa95ac…）。注意：这个值是你提供的，
         工具没有办法向设备核实它（只和恢复包对得上）；它必须是这台设备**现在这个版本**在锁定且正常启动时报告的值
  [PASS] 8 备份清单已写入并读回
         候选备份清单已写入并读回 …/host-state/backup.candidate.json（…）；执行到 I1 时启用为 backup.json；…
  … [PASS（推迟）] 10 super 空间预算   [PASS（推迟）] 11 没有同名的 psl_* 分区   [PASS] 12 没有未完成的 journal
  [PASS（推迟）] 13 恢复包的构建指纹与设备一致
         system-fingerprint 只有 fastbootd 报告：进 fastbootd（I2）之后、任何写命令之前核对，不一致或读不到就停下并回到 bootloader
步骤：
  I2   重启进 fastbootd，等 is-userspace: yes；在任何写命令之前复查（4、10、11、13）
         命令：fastboot -s PSLSIM0001 reboot fastboot
         撤销：fastboot -s PSLSIM0001 reboot bootloader    # 回到安装前的模式
  I3   创建逻辑分区 psl_meta（16 MiB）
         命令：fastboot -s PSLSIM0001 create-logical-partition psl_meta 16777216
         撤销：fastboot -s PSLSIM0001 delete-logical-partition psl_meta    # 删除逻辑分区 psl_meta（存在才删）
  …
结论：前提检查全部通过。加 --execute 才会执行（只对模拟设备）。                    [退出码 0]

$ bin/psl install --device sim:demo --vbmeta-digest c7dea5aa…f703e7 --execute
[psl] I1 写 journal（完整的计划、备份清单路径、设备序列号）；启用备份清单
[psl] I2 重启进 fastbootd，等 is-userspace: yes；在任何写命令之前复查（4、10、11、13）
[psl] 复查通过：super 6144 MiB，现有逻辑分区占 223 MiB，可用 5920 MiB；PSL 需要 5392 MiB，装完剩 528 MiB。警告：布局档案的 reserve 是 0，没有给 Android OTA 留余量
[psl] 复查通过：设备的 system-fingerprint 与恢复包的 fingerprint.txt 一致（pslsim/sim_swan/sim_swan:0/PSLSIM.0/1:user/sim-keys）
[psl] I3 创建逻辑分区 psl_meta（16 MiB） … I12 写入 psl_root0（4096 MiB）
[psl]      psl_root0：设备不支持 fetch，未能在设备上核对
[psl] I14 提交点：把 init_boot_a 换成 PSL 的 init_boot
[psl]      init_boot_a：设备不支持 fetch，未能在设备上核对
[psl] I15 结束校验：Android 的逻辑分区与安装前一致；journal 标成 installed
[psl]      Android 的 14 个逻辑分区的名字和大小与安装前相同；（仅模拟）Android 逻辑分区逐 extent 相同，各分区的内容标记都在
安装完成：journal 状态 installed（…）。要回到原厂状态：psl restore --device sim:demo        [退出码 0]

$ bin/psl simdev boot --name demo                      # 启动判定：按规则给结论，不执行任何代码
psl：已解锁，PSL init_boot，psl_root0 里有 ext4：启动 PSL

$ bin/psl install --device sim:demo --rollback         # 回滚的演练：只读 journal，不发任何设备命令
PSL 回滚计划（演练：只读了 journal，没有发任何设备命令）
journal 状态：installed
  I14  提交点：把 init_boot_a 换成 PSL 的 init_boot（done）
         撤销：fastboot -s PSLSIM0001 flash init_boot_a …/stock-kit/init_boot.img    # 刷回 kit 的原厂 init_boot
  …
注意：这次安装已经完成或者已经换过 init_boot，设备可能启动过 PSL；回滚会删除 psl_* 分区，psl_home / psl_var* 里的数据会丢失
（不可逆）。执行要同时加 --execute 和 --yes-delete-psl-data。                                      [退出码 0]

$ bin/psl simdev reconnect --name demo --mode bootloader   # 相当于按键进 bootloader（还原只在 fastboot 模式下做）
$ bin/psl restore --device sim:demo                    # 演练
  [PASS] 14 要还原的槽
         journal 记录安装在槽 a，就是当前槽
  R1   最先做：刷回原厂 init_boot 到 init_boot_a …
  R6   删除逻辑分区 psl_var1（存在才删）
         命令：fastboot -s PSLSIM0001 delete-logical-partition psl_var1
         撤销：不可逆（分区里的数据丢失）
  …
  - R2 跳过：journal 记录安装时没有改 vbmeta。
$ bin/psl restore --device sim:demo --execute
还原会删除 psl_* 分区（上面标“不可逆”的步骤，分区里的数据丢失）：确认要加 --yes-delete-psl-data。没有执行任何操作。   [退出码 1]
$ bin/psl restore --device sim:demo --execute --yes-delete-psl-data
[psl] R10 校验：init_boot_a（和 vbmeta）读回的哈希与恢复包相同；super 里不再有 psl_*；Android 逻辑分区与备份清单一致
[psl]      super 里没有 psl_*；Android 的 14 个逻辑分区的名字和大小与安装前相同；（仅模拟）Android 逻辑分区逐 extent 相同，各分区的内容标记都在；
           （仅模拟）整机摘要与安装前相同（b19031b09719…）；【未核对】init_boot_a：设备不支持 fetch，未能在设备上核对；vbmeta_a：…
还原完成：槽 a 的原厂 init_boot 已刷回，psl_* 分区已删除；journal 状态 restored。bootloader 仍是解锁状态（本工具不会锁定它）。
没有在设备上核对的项目（不是通过，也不是失败）：
  - init_boot_a：设备不支持 fetch，未能在设备上核对
  - vbmeta_a：设备不支持 fetch，未能在设备上核对                                                  [退出码 0]

$ bin/psl simdev boot --name demo
android：已解锁，原厂 init_boot：启动 Android
$ bin/psl simdev digest --name demo                    # 与解锁后、安装前的整机摘要相同
b19031b09719f255dd5b72c67f0544d06f386ab2a280d69ed8b71d2bba784390
$ bin/psl simdev log --name demo --writes              # 假 fastboot 收到的全部写命令（18 条）
  16 fastbootd  write   ok        create-logical-partition psl_meta 16777216  [改动了设备]
  …
  46 bootloader write   ok        flash init_boot_a …/stock-kit/init_boot.img  [改动了设备]
  53 fastbootd  write   ok        delete-logical-partition psl_root1  [改动了设备]
  …
```

`out/simdev/demo` 在装着 4 GiB rootfs 时占 924 MB（稀疏文件），用完 `rm -rf out/simdev/demo`。

其它常用选项：`--rootfs/--var-image/--home-image/--meta-image/--init-boot 文件`、`--root-mode ro`（erofs 只读根）、
`--no-reboot`、`--json`。

- `--reinstall`（先还原再安装）：执行前把还原和安装的前提检查都跑一遍，有一项不过就什么都不做。
- `--rollback`（按 journal 撤销没做完或已完成的安装）：**默认只打印要撤销的步骤，不发任何设备命令**；`--execute` 才执行；
  安装已经完成或已经换过 init_boot 时还要 `--yes-delete-psl-data`（会删掉可能有数据的分区）。
- `restore --keep-data`（保留 `psl_home` 和 `psl_var*`）、`restore --init-boot-only`（只刷回 init_boot，不删分区；
  Virtual A/B 更新没合并完时只能这样）、`restore --flash-vbmeta`（没有安装记录、也读不回分区时仍然刷回原厂 vbmeta）。
- 模拟设备的旋钮：`psl simdev create --fetch all`（能读回分区，真机上没有）、`psl simdev set --io-min 4096`（fastbootd 把
  alignment 换成 4 KiB，真机多半如此）、`--reboot-delay 秒`、`--snapshot-status snapshotted`、`--fault nth-write=3`、
  `--fault cmd=flash,part=init_boot,partial,offline`（写一半后掉线；`psl simdev reconnect` 恢复）。

同一台设备同时只允许一个执行中的 install / restore（宿主侧的锁，`host-state/lock`）；第二个立刻报错退出。

退出码：0 成功；1 前提检查没过，或执行失败并已回滚；2 回滚失败 / 还原没做完（打印还需要手工执行的命令，`psl restore` 可以接着做）；
3 真机闸门拒绝。

## 3. 测试

| 怎么跑 | 测什么 | 需要 |
|---|---|---|
| `/usr/bin/python3 -m unittest discover -s tests/unit -p 'test_lp.py'`（`test_avb.py`、`test_simdev.py`、`test_provision.py` 同理） | 单元测试：liblp 读写与分配、AVB 解析、假 fastboot 的行为、§4 的安全性质和真机闸门 | 只要 Python 3.9+ |
| `provision/tests/lp-crosscheck.sh` | `psl/lp.py` 与 AOSP `lpmake` / `lpdump` / `lpunpack` / `lpadd`、stageA 的 `psl-tool lplist` 互相读对方写的 super（逐字节、逐行比较） | Builder VM（`psl builder init`；android-tools 在 SDK 根里，来自阶段 A 的 rootfs） |
| `provision/tests/avb-crosscheck.sh` | `psl/avb.py` 与 AOSP `avbtool` / `mkbootimg` / `unpack_bootimg` 互相读写（Algorithm NONE，不用密钥） | 工作区里的 `tools/avb`、`tools/mkbootimg` |
| `provision/tests/qemu-e2e.sh [--keep]` | 端到端：完整大小的模拟设备 → `psl install --execute`（真的 stageA rootfs）→ AOSP `lpdump` 和 `psl-tool` 读 super → QEMU 启动到 systemd → `psl restore --execute` → QEMU 回退到 Android | Builder VM（`mkfs.ext4`、`lpdump`）、宿主的 `qemu-system-aarch64` 和 `timeout`（Homebrew 的 qemu、coreutils）、stageA 的产物 |
| `provision/tests/run-all.sh [--no-qemu] [--no-docker]` | 按顺序跑上面全部，写汇总表；有 FAIL 就退出码非 0 | 同上 |
| `bin/psl selftest --only provision` | selftest 的第 18 步（共 21 步）：小号模拟设备（读不回分区，走 `--vbmeta-digest`）上演练 → 注入故障的安装必须回滚 → 安装 → `--rollback` 不带确认不动设备 → 还原，摘要回到安装前 | 只要 Python；公开检出也能跑 |

2026-12-14 起这几项默认不用 Docker（`PSL_PROVISION_RUNNER=builder`）：Linux 工具在 Builder VM 的 SDK 根上的一次性 chroot 里运行
（`psl builder sdk-run`），QEMU 在宿主上原生运行，参数和容器里相同（TCG）。`PSL_PROVISION_RUNNER=docker` 还走原来的
`psl-sdk:latest`、`psl-emu-qemu:1` 两个镜像。`run-all.sh --no-docker` 只在 docker 运行方式下才跳过这两项。

`psl install` 自己在没给 `--var-image` / `--home-image` / `--meta-image` 时生成空白镜像，2026-12-14 起也不用 Docker（见上面第 2 节的
“空白镜像”）。`qemu-e2e.sh` 自己生成这三个镜像再传进去，所以不经过这条路；这条路由 `tests/unit/test_provision_blank.py` 覆盖（宿主有
e2fsprogs 1.47.4 时真的生成，并在小号模拟设备上不给镜像执行一次安装，再从模拟的 super 读回三个分区和镜像比较）。2026-12-14 还在
完整大小的 swan 模拟设备（已解锁，rootfs 用 1 MiB 的测试镜像）上不给这三个镜像，宿主和 Builder VM 两种方式各跑了一遍演练、执行安装和
执行还原：两种方式生成的镜像 sha256 相同（psl_meta `d8ec78de…`、psl_home `e28a587d…`、psl_var0 `53a50e96…`），演练不改设备摘要；
安装后从模拟的 `super.img` 读回的 `psl_meta`、`psl_home`、`psl_var0` 和镜像逐字节相同，启动判定是 psl；还原后没有 `psl_*`，
整机摘要和安装前相同，启动判定是 android。禁用 Docker 时调用 0 次。模拟设备和量产真机一样不支持 fetch，安装器自己的读回核对在
这里记为“未能在设备上核对”，上面的读回是测试直接读模拟设备的文件。

日志都在 `logs/provision/`（本地，不入库）。

### 3.0 不用 Docker 的结果（2026-12-14，macOS / Apple M4，Builder VM 4 CPU、4096 MB，宿主 QEMU 11.1.4）

`docker` 换成只记录、以 127 失败的替身（和 `psl test all --no-docker`、`psl build system --no-docker` 相同），`DOCKER_HOST` 指向不存在的套接字，Docker 调用 0 次：

- `provision/tests/lp-crosscheck.sh`：**PASS 35，FAIL 0，SKIP 0**，14 秒（含虚拟机开关机）。psl-tool 可用，android-tools 37.0.1-1。
- `provision/tests/qemu-e2e.sh`：**49 通过，0 失败**，102 秒（`logs/provision/qemu-e2e-20261214T202402Z.log`）。`psl install --execute` 9 秒，
  QEMU 启动安装后的 super 44 秒、还原后的 6 秒（TCG）。stageA 的 `out/qemu-assets/` 不在（完整素材约 11 GiB），伪 vendor ramdisk 和伪
  `/init.android` 用 stageA `mkassets.sh` 里生成这两个文件的那两段，在 SDK 根里生成到临时目录，经 `PSL_E2E_ASSETS` 交给脚本。
- `provision/tests/run-all.sh`（带 qemu-e2e 的完整一轮）：**PASS 7，FAIL 0，SKIP 0**，276 秒（`logs/provision/run-all-20261214T203336Z.log`）：unit-lp 45、unit-avb 32、unit-simdev 52、unit-provision 61 个测试通过，lp-crosscheck 35 项 13 秒，avb-crosscheck 60 项，qemu-e2e 49 项 98 秒。

### 3.1 记录的结果（2026-12-11，macOS / Apple M4，Docker Desktop）

下面是审查修复之后的最后一轮（模拟设备默认 `fetch=user-build`，安装走 `--vbmeta-digest`）：

`provision/tests/run-all.sh --no-qemu` → **PASS 6，SKIP 1（qemu-e2e，按参数跳过），FAIL 0**
（`logs/provision/run-all-20261211T171005Z.log`）：

```
结果  项目              用时  备注
PASS  unit-lp               1s  Ran 45 tests in 0.101s OK
PASS  unit-avb              0s  Ran 32 tests in 0.055s OK
PASS  unit-simdev          44s  Ran 52 tests in 43.798s OK
PASS  unit-provision       98s  Ran 61 tests in 97.352s OK
PASS  lp-crosscheck         3s  == 结果: PASS=35 FAIL=0 SKIP=0
PASS  avb-crosscheck        3s  == 结果：60 项检查，60 通过，0 失败 ==
SKIP  qemu-e2e              0s  --no-qemu
结果：7 项，PASS 6，FAIL 0，SKIP 1
```

`provision/tests/qemu-e2e.sh` 单独跑 → **49 通过，0 失败**（`logs/provision/qemu-e2e-20261211T171234Z.log`）。
这次运行时 stageA 的 `out/qemu-assets/` 不在（不是本目录的东西，原因没有查）：先有一次运行以退出码 2 结束
（“stageA 产物不可用：缺少 out/qemu-assets/vendor_ramdisk.cpio.lz4”，什么都没有验证，没有记成通过）；之后用 stageA 自己的
`initramfs/test/make-assets.sh`（`OUT_DIR` 指到 devtools 的临时目录，不写 stageA）重新生成了伪 vendor ramdisk 和伪
`/init.android`，通过新加的环境变量 `PSL_E2E_ASSETS` 交给脚本。带 qemu-e2e 的完整 `run-all.sh` 这一轮没有跑。

`bin/psl selftest --only provision` → PASS，13 秒（`logs/selftest-20261211-121438.log`）。带这一步的完整 selftest 没有重跑。

审查之前的一轮（`run-all.sh` 7 项全部 PASS，`logs/provision/run-all-20261211T151610Z.log`；当时单元测试是 44 + 32 + 44 + 39 个，
lp-crosscheck 27 项，qemu-e2e 48 项）测的是旧行为（模拟设备默认能 fetch、fastbootd 写三个元数据槽），只作历史记录。

### 3.2 QEMU 端到端测试看到了什么

日志 `logs/provision/qemu-e2e-20261211T171234Z.log`，串口日志 `…-installed.serial.log`、`…-restored.serial.log`，
`lpdump` 输出 `…-lpdump.txt`。49 项检查全部通过，主要的几项（串口摘录来自审查之前的那次运行，内容相同）：

1. 模拟设备是完整的 swan 布局：super 20480 MiB（稀疏文件），里面是 7 个有大小的 Android 逻辑分区（`*_a`）和 7 个大小为 0 的
   `*_b`。安装的 rootfs 与 stageA `out/rootfs/SHA256SUMS` 相符（`fcb04589…4712`，镜像版本 0.4.0-20261210）；var / home / meta 是
   容器里 `mkfs.ext4 -b 4096` 生成的 256 / 256 / 16 MiB 镜像，var 和 home 里各放了一个标记文件。
2. `psl install --execute`（证据 (b)，`--vbmeta-digest`）之后 `psl.lp` 读到 7 + 6 个分区，`psl_*` 都在 default 组；
   元数据槽 0、1 一致，第 3 个槽没被写过（里面没有 `psl_*`，和真的 fastbootd 一样）。
   AOSP `lpdump`（三个槽）读得出，槽 0 的输出与 `python3 -m psl.lp dump` 逐行相同；stageA 的 `psl-tool lplist` 列出全部 6 个 `psl_*`。
3. 把 `parts/super.img` 包成一块 GPT 盘（分区名 `super`，稀疏副本 826 MB，用完即删），用 stageA 的测试内核 + 伪 vendor ramdisk +
   PSL initramfs 启动（QEMU virt、TCG、virtio-blk、`snapshot=on`），**不改任何默认配置**，只通过 bootconfig 给
   `androidboot.slot_suffix = "_a"`（和真机一样）。67 秒后自己关机。串口上：

   ```
   psl-init: psl_meta：第 1 次启动，Linux 尝试 1/3（槽 0，good；默认槽 0；…）
   psl-init: 根文件系统：lpx:psl_root0 → /dev/mapper/psl_root0（rw,noatime）
   psl-init: /var：lpx:psl_var0 → /dev/mapper/psl_var0
   psl-init: /home：lpx:psl_home → /dev/mapper/psl_home
   psl-init: switch_root → lpx:psl_root0（/dev/mapper/psl_root0），init=/usr/lib/systemd/systemd
   PSL-E2E state=running
   PSL-E2E target=active bootok=active pid1=systemd
   PSL-E2E root=/dev/mapper/psl_root0 ext4 rw
   PSL-E2E var=/dev/mapper/psl_var0 ext4 home=/dev/mapper/psl_home ext4
   PSL-E2E marker var=psl-e2e var image home=psl-e2e home image
   PSL-E2E meta=BOOT_COUNT=1 SLOT0_ATTEMPTS=0 SLOT0_STATE=good
   ```

   `PSL-E2E` 开头的行是串口上 root 自动登录（stageA 开发镜像）之后执行的检查命令的输出：`multi-user.target` 和
   `psl-boot-success.service` 都是 active，`psl_meta` 里记下了 `SLOT0_STATE=good`。通过条件是 target / bootok / 挂载 / 标记这几行；
   `state=running` 只记录不判定。
4. `psl restore --execute --yes-delete-psl-data` 之后：`psl.lp` 读不到任何 `psl_*`，分区表摘要和整机摘要都等于安装前。
5. 还原后的 super 同样启动（ramdisk 里加上 stageA 测试用的伪 `/init.android`，`psl.fallback-timeout=3`）：

   ```
   psl-init: 早期检查：根文件系统候选（lpx:psl_root%s,part:linux）一个都不存在
   psl-init: 3s 后回到 Android。按回车留在 initramfs 调试（或 USB telnet 172.16.42.1）
   psl-init: 回到 Android：没有任何根文件系统候选（lpx:psl_root%s,part:linux，早期检查）
   FAKE-ANDROID-INIT pid=1 self=/init argv=[]
   FAKE-ANDROID-INIT leftover=[]
   ```

这个测试的边界：

- 模拟设备的 `init_boot` 是假镜像（模拟的恢复包是假的），QEMU 直接拿到内核和 initramfs。所以这里**没有**验证
  “bootloader 加载 PSL 的 init_boot”这一段，只验证了“装出来的 super + PSL initramfs + rootfs 能启动”。
- 模拟 super 里 Android 的逻辑分区只有标记，不是文件系统。stageA 的 `psl_partsets` 钩子映射得上 `system_dlkm_a` /
  `vendor_dlkm_a` / `vendor_a`、挂载不上，记三条 `WARN: 挂载 … 失败` 后继续（钩子里是 `mount_dlkm_from_super || return 0`）。
  测试脚本没有往这些分区里放任何东西；真机上这一步会加载原厂模块和固件，这里没有覆盖。
- 磁盘是 512 字节扇区的 virtio-blk；真机的 UFS 多半是 4 KiB 扇区（stageA 自己的 T 系列测试里有 4K 盘，这里没有重复）。
- stageA 的产物缺失或正在重建（SHA256SUMS 对不上）时脚本等待重试（默认 5 次 × 60 秒），还不行就以退出码 2 结束并说明，
  不会用别的东西顶替。这次运行没有遇到。

## 4. 安全模型

十条性质（DESIGN.md §6）和覆盖它们的测试（`tests/unit/test_provision.py`，除非另注）：

| # | 性质 | 测试 |
|---|---|---|
| 1 | 默认只演练：不带 `--execute` 时假 fastboot 的 command.log 里只有 `getvar` / `devices` / `fetch`，设备摘要不变；`--rollback` 不带 `--execute` 一条命令都不发；演练不改动已有的 `backup.json` | `PreflightTest.test_dry_run_is_read_only`、`test_backup_manifest`；`ReviewSafetyTest.test_rollback_cli_needs_execute_and_confirmation`；`KillTest.test_killed_before_a_write_then_rollback`；selftest 的 provision 步骤；`qemu-e2e.sh` 第 4 步 |
| 2 | 锁定的 bootloader → 拒绝，零写命令 | `PreflightTest.test_locked_refuses_with_zero_writes` |
| 3 | 没有备份哈希或恢复手段的证据 → 拒绝，零写命令 | `PreflightTest.test_kit_evidence`、`test_fetch_unsupported_needs_digest`、`test_backup_manifest`；`RestoreTest.test_restore_rejects_wrong_kit` |
| 4 | 每一步要么有撤销动作，要么在计划里标“不可逆”；删可能有数据的分区都要 `--yes-delete-psl-data` | `PlanTest.test_every_step_has_undo_or_is_marked_irreversible`、`test_restore_needs_explicit_confirmation`；`ReviewSafetyTest.test_rollback_cli_needs_execute_and_confirmation`、`test_reinstall_checks_install_before_restoring`；`KillTest.test_killed_after_commit_then_rollback_from_bootloader` |
| 5 | 中途失败能还原：每一条写命令失败、写一半失败、掉线后重连、进程被杀，最终设备 = 安装前；回滚不在没看到设备上的结果时报告成功；读回失败不会悄悄变成“未核对”；坏掉的 journal 不当作“没有 journal” | `RollbackTest.test_fault_at_every_write_command`、`test_partial_writes`、`test_offline_then_reconnect`、`test_offline_during_restore`；`KillTest.*`；`ReviewSafetyTest.test_undo_delete_read_failure_is_not_absence`、`test_corrupt_journal_is_not_no_journal`；`ReviewUnitTest.test_rollback_device_check_catches_leftover`、`test_fetch_classification`；`ReviewBugsTest.test_readback_failure_fails_the_step` |
| 6 | 只可能发出白名单里的命令，目标分区不在白名单 → 发出之前就抛错 | `WhitelistTest.test_bad_commands_raise_before_spawn`、`test_good_commands`；`WiringTest.test_no_forbidden_words_in_installer_commands`；`RollbackTest.test_fault_at_every_write_command`（一次完整安装 + 还原的每条命令都过白名单） |
| 7 | 安装 → 还原之后，模拟设备与安装前逐字节相同（只对 `io-min = 0` 的模拟设备；`io-min` 非 0 时比分区表和 super 以外的分区文件） | `RollbackTest.test_fault_at_every_write_command`（后半）、`RestoreTest.test_restore_without_journal_and_without_backup`、`test_keep_data_then_reinstall`；`ReviewFidelityTest.test_io_min_and_boot_slots`；`qemu-e2e.sh` 第 7 步（完整大小的设备） |
| 8 | 安装后的 super 能被 AOSP `lpdump` 和 `psl-tool` 读出，并在 QEMU 里启动；还原后 PSL 找不到根 | `provision/tests/qemu-e2e.sh`；格式本身：`lp-crosscheck.sh` |
| 9 | 还原只刷安装时改过的那个槽，不把恢复包写到切槽之后的当前槽上；Virtual A/B 更新进行中不删除逻辑分区；槽被标成 unbootable 时还原照做 | `ReviewSafetyTest.test_restore_after_slot_switch`、`test_restore_slot_records`；`ReviewFidelityTest.test_restore_refuses_deletes_during_snapshot_update`、`test_restore_rechecks_snapshot_in_fastbootd`、`test_psl_partitions_with_updated_attribute`；`ReviewBugsTest.test_restore_when_slot_is_marked_unbootable` |
| 10 | 同一台设备同时只有一个执行者；过时的计划不执行 | `ReviewBugsTest.test_host_lock_and_stale_plan` |

模拟设备本身的行为（假 fastboot 的拒绝、故障注入、启动判定）由 `tests/unit/test_simdev.py` 覆盖。

顺序上的保证：安装先建分区、写数据（对 Android 没有影响，都能删掉），最后一步才换 `init_boot`（提交点）；还原第一步就刷回
原厂 `init_boot`，之后不管哪一步失败设备都只会启动 Android。

已知的弱点（都只在模拟里出现过或推理得到）：

- 空间预算是下界：按“现有分区连续排列”算，真机上分区表有碎片时可能更紧，这时创建失败、走回滚。
- 还原的最后一次删除如果只写了一个元数据槽就失败，另一个槽是旧的，后面没有命令会重写它；模拟里整机摘要会发现，
  fastboot 本身没有修的办法。没有专门的测试。
- 证据 (b)（`--vbmeta-digest`）是用户给的值，工具只能拿它和恢复包比，没有办法向设备核实；设备自己说的只有
  fastbootd 里的 `system-fingerprint`（第 13 项），而它要等进了 fastbootd 才读得到。
- 还原只知道“安装时改的是哪个槽”。那个槽之后又被 OTA 写过（两轮 OTA，A→B→A）时，R1 会把旧版本的 init_boot 写上去，
  在 bootloader 里发现不了。
- 没有任何安装记录（journal 和 backup.json 都丢了）时还原只能按当前槽处理；PSL 如果装在另一个槽上，这次还原碰不到它
  （计划里会明说）。
- 演练有宿主侧的副作用：写候选清单 `backup.candidate.json`、fetch 的临时文件、生成假 init_boot，以及（没有给镜像时）
  生成空白镜像（见第 2 节）。已有的 `backup.json` 和 `journal.json` 演练不会动。
- 宿主侧的锁用 flock：没有 fcntl 的平台（Windows）上不加锁。

## 5. 真机闸门

真机 = 任何不是 `sim:` 的 `--device`。执行需要**同时**满足四项，缺一项就拒绝并列出原因：

1. `local/provision/REAL-DEVICE-UNLOCK` 存在，内容三行：`stage0-confirmed: yes`、`serial: <设备序列号>`、
   `i-accept-the-risk-of-bricking-this-device`。**只能由用户手工创建**；psl 没有任何命令会创建或修改它，自动化工具和代理也不得创建。
2. 命令行 `--real-device --serial <同一个序列号>`。
3. 交互式终端里再输入一次序列号（不是 tty 就拒绝）。
4. 代码常量 `psl/provision.py` 里的 `REAL_DEVICE_STAGE0_DONE`。**现在是 `False`：前三项都满足也拒绝**，演练（不带
   `--execute`）同样拒绝。没有环境变量或命令行选项能改它；阶段 0 确认后由维护者改源码。

```
$ bin/psl install --device real --execute --real-device --serial X
拒绝操作真机（没有启动 fastboot，没有执行任何操作）：
  - 代码常量 provision.REAL_DEVICE_STAGE0_DONE 是 False：阶段 0（能否解锁、恢复手段）还没有确认，真机一律拒绝（包括只读的演练）
  - 没有解锁文件 local/provision/REAL-DEVICE-UNLOCK（只能由用户手工创建，psl 不会创建它）
  - 不是交互式终端：真机执行需要人在终端里再输入一次序列号
今天可以做的：在模拟设备上演练（psl simdev create，然后 psl install --device sim:<名字>）。        [退出码 3]
```

测试：`GateTest.test_truth_table`（四项的全部组合）、`test_constant_is_false`、`test_everything_but_the_constant`、
`test_cli_never_spawns_real_fastboot`（PATH 最前面放记录调用的假 `fastboot` / `adb` / `edl`，20 种参数组合，零调用）。
因为常量是 False，闸门后面的真机代码路径**从来没有执行过**。

## 6. 真机前还缺什么

下面每一条都是没有确认的事；任何一条的答案都可能让现在的计划要改。标“（AOSP 源码）”的是从 AOSP 公开源码
（`fastboot/`、`fastboot/device/`、`fs_mgr/liblp/`）读出来的行为，这台设备的厂商构建是否一致没有确认。

1. **怎么解锁 bootloader 不知道。** 逆向笔记里只见到 `oem unlock-token` 的痕迹，没有见过完整流程，也不知道解锁是否清数据、
   是否需要厂商签发的 token。锁定的设备上这套工具什么都做不了。
2. **super 的真实大小、剩余空间、组名都没有确认。** 布局档案 `layouts/swan.json` 里 23 个字段标着 `confirmed: false`
   （super 20480 MiB、组 `qti_dynamic_partitions_a/_b`、各逻辑分区大小、product 名……）。需要真机的 `lpdump` 和
   `fastboot getvar all`。PSL 现在要 5392 MiB；按档案里的数字装完只剩 973 MiB，Android OTA 的余量是 0（`reserve_mib`）。
3. **这台设备有没有 fastbootd、支不支持 `create-logical-partition` 不知道。** 没有的话整个方案（在 super 里建分区）要换路。
4. **读不回分区，恢复包只能靠用户的话和一个指纹来对。** （AOSP 源码）ABL 没有 `fetch`；fastbootd 在 user 构建上
   `getvar max-fetch-size` 就失败，userdebug 上也只允许 fetch `vendor_boot`。所以证据 (a) 在量产真机上不存在，写入之后的
   读回校验、还原后的 R10 读回也都只能标“未核对”。证据 (b)（`--vbmeta-digest`）**是用户给的值，工具无法向设备核实**：
   OTA 之前抄下来的旧值、或者相邻版本的恢复包，都能通过第 7 项。真机的 digest 还覆盖 chained vbmeta，恢复包里必须带齐
   `vbmeta_system`、`vbmeta_vendor`、`boot`、`recovery` 等镜像；这条路径只在模拟设备上用顶层 vbmeta 测过，从来没有和
   真实的 digest 对过。判断“fetch 不支持”用的几句报错文字（客户端的 “Device does not support fetch command”、fastbootd 的
   “Fetch is not allowed on user build” 等）也只和 AOSP 源码对过。
5. **`system-fingerprint` 能不能用没有确认。** 第 13 项拿恢复包的 `fingerprint.txt` 和 fastbootd 的
   `getvar system-fingerprint` 比，这是唯一一项设备自己说的版本信息。（AOSP 源码）fastbootd 有这个变量，取
   `ro.system.build.fingerprint`；但 fastbootd 跑在 recovery 里，这台设备上它报不报、报的是不是当前槽系统的指纹，
   没有确认。`fingerprint.txt` 要用户从 OTA 包的元数据里取，格式和来源也还没有定。读不到就拒绝安装——如果真机上
   确实读不到，这一项要换办法。
6. **解锁后的 ABL 会不会启动改过的 `init_boot`**（不动 vbmeta）不知道。可能需要 `--vbmeta disable-verification`
   （写入 flags=2 的 vbmeta，计划里的 I13），也可能两种都不行。模拟设备的启动判定只是我们写的规则。
7. **装着 PSL 的 init_boot 时 `reboot fastboot` 还起不起得来不知道。** 有 init_boot 分区的设备上，recovery / fastbootd
   启动时用的通用 ramdisk 也来自 init_boot，也就是说 PSL 的 `/init` 会先跑。还原因此把 R1（刷回原厂 init_boot）放在
   bootloader 里、进 fastbootd 之前做，按 journal 回滚也是先在当前模式刷回 init_boot 再进 fastbootd；但安装途中
   （I14 之后）如果需要重新进 fastbootd，就依赖 stageA 的 init 在 recovery 模式下正确交回给 Android。没有测过。
8. **真的 fastboot 传 4 GiB 的 rootfs 从来没有试过。** `max-download-size`、sparse 分片、fastbootd 在 flash 逻辑分区前
   是否 resize（安装器现在按“会 resize 成镜像大小”来定分区大小）都没有在真机上见过；假 fastboot 的行为和报错文字是凭 AOSP 的
   公开行为写的。
9. **真机的 fastbootd 写出来的 super 元数据和模拟的不一样。** （AOSP 源码）每次 create / delete / resize：读当前槽的表，
   改完只写 slot-count（2）个元数据槽，**第 3 个槽保持旧内容**；并且把块设备的 alignment 换成内核报的 BLKIOMIN
   （UFS 上多半是 4096，不是布局档案里的 1 MiB），之后新分配的 extent 按它对齐，`alignment_offset` 也可能被填上非零值
   （分配时不用它）。所以：真机上 `psl_*` 的 extent 位置不会和任何一次模拟相同；“安装再还原之后逐字节相同”在真机上
   不成立（模拟设备用 `--io-min 4096` 可以看到这一点），能比的只有 `getvar` 给出的分区名和大小；空间预算按 1 MiB 对齐
   估算，偏保守。`lp-crosscheck.sh` 用 `lpadd` 核对过“alignment 被改成 4096 的表”上的分配结果，但没有覆盖
   `logical_block_size` 512 和多块设备。
10. **Android OTA 的影响。** OTA 会把新的 `init_boot` 写到另一个槽并切过去（PSL 的入口不再被启动，要重装）。（AOSP 源码，
    liblp `UpdateMetadataForInPlaceSnapshot`）更新时目标槽的分区表这样来：当前槽的表里，带目标槽后缀的分区去掉，带当前槽
    后缀的改名，其余的——包括 default 组里不带后缀的 `psl_*`——**原样保留并加上 UPDATED 属性**，只写目标槽那一个元数据槽。
    所以 `psl_*` 不会被 OTA 删掉，但会带上 UPDATED，两个槽的表从此不同；fastbootd 的 resize（flash 逻辑分区前那一次）
    会把 UPDATED 清掉。这些在模拟里用 `simulate_ota()` 造出来测过（还原、`--keep-data`、stageA `psl-tool lplist`）。
    **没有确认的**：PSL 占掉的空间会不会让 OTA 失败或退回到 `/data` 上的 COW；带 UPDATED 的 `psl_*` 会不会被 snapshot /
    合并流程当成“有快照的分区”处理；厂商的 update_engine 是否与 AOSP 一致。安装前后都应该先关掉自动更新。
11. **更新进行到一半时不能删逻辑分区。** （AOSP 源码）fastbootd 的 create / delete / resize 不查 snapshot 状态（只有
    `flash`/`erase` 对 userdata、metadata、misc 查）；它把当前槽的表写回两个槽，更新没合并完时这会把回退用的那个槽的表
    盖掉。所以安装、还原、按 journal 回滚在 `snapshot-update-status` 不是 `none` 时都拒绝删分区（还原可以
    `--init-boot-only`），进 fastbootd 之后再查一次。没有确认的：这台设备的 ABL 在 bootloader 模式下报不报
    `snapshot-update-status`（读不到按“不是 none”处理，即拒绝）。
12. **切槽之后的还原。** 还原只刷“安装时改过的那个槽”的 init_boot（按槽后缀指名，例如 `init_boot_a`），不碰当前槽。
    没有确认的：ABL 是否允许在当前槽是 b 时刷 `init_boot_a`；那个槽之后又被 OTA 写过（两轮 OTA）时没有办法发现，R1 会把
    旧版本的镜像写上去；安装记录（journal、backup.json）都丢了时只能按当前槽处理。本工具不改 `slot-unbootable` 之类的槽
    标志：PSL 启动失败把重试次数耗尽之后，刷回 init_boot 是否足以让 bootloader 重新启动那个槽，没有确认。
13. **`reboot fastboot` 要多久不知道。** （AOSP 源码）客户端发完命令会一直等到设备在 fastbootd 里重新出现，耗时 = 设备
    重启进 recovery 的时间。现在的处理：这条命令的子进程超时 = `--wait-timeout`（真机默认 300 秒），超时不算失败，
    再用 `getvar is-userspace` 轮询同样长的时间。模拟里用 `--reboot-delay` 测过；真机的实际时间没有量过。
    `is-userspace` 在 ABL 上读不到时，现在把“读得到 product”当作在 bootloader——也没有确认。
14. **删除不存在的分区不会报错。** （AOSP 源码）`delete-logical-partition` 对不存在的名字也返回 OKAY。安装器不靠返回值，
    删除前后各读一次分区表来确认；读不到就算失败。真机上 `getvar all` 的输出格式（尤其 `is-logical:`、
    `partition-size:` 这些行）只对假 fastboot 测过。
15. **4 KiB 扇区的 UFS。** liblp 的偏移以 512 字节为单位、与扇区大小无关，PSL 的 ext4 一律 4 KiB 块；但 super 在 4K 设备上的
    对齐、`logical_block_size` 的真实取值没有确认。
16. **EDL 是最后的救砖手段，这个工具里没有。** 如果 `init_boot` 和 bootloader 都进不去，这里的 `psl restore` 帮不上忙。
    阶段 0 要先确认有没有可用的 firehose 和完整的分区备份。
17. **电量和温度。** 只检查 `battery-soc-ok`（读不到就拒绝）；长时间刷写时的温度、掉电没有处理，靠 journal 事后恢复。
18. **宿主只在 macOS 上跑过。** Linux、Windows 宿主没有测过（udev 权限、USB 驱动、路径）；宿主侧的互斥锁用 flock，
    Windows 上没有。
19. **真的 `fastboot` 客户端的版本差异。** 输出格式（`getvar` 在 stderr、`Finished. Total time`）、`fetch` 是否存在、
    `reboot fastboot` 的等待行为随版本变；解析代码只对假 fastboot 测过。
20. **进 bootloader 的方式。** 还原要求设备在 fastboot 模式；从 PSL 或 Android 里进 bootloader 现在靠人按键，没有 adb / SSH 路径。

## 7. 需要 stageA 配合

- **var / home / meta 的 4 KiB 块空白镜像**，以及一份清单：镜像 → 分区名 → 分区大小。现在安装器自己生成空白 ext4（第 2 节），
  分区大小写在 `layouts/swan.json` 的 `psl` 段，两边靠人对齐。
- **`init_boot.psl.img` 的稳定位置和格式**，加一份构建记录，把它和所用的原厂 `init_boot` 的哈希绑在一起。现在安装器自己解开
  ramdisk、逐个文件比对原厂内容（对本地的 stageA 产物只读跑过一次，通过），这应该变成读记录。
- **A6（只读根 + A/B）**：`psl_meta` 里槽表的格式和初始内容（现在刷的是空的 ext4，由 initramfs 第一次启动时写）；
  `psl_root1` / `psl_var1` 各该写什么（现在只建分区、不写内容）；根变成 erofs + dm-verity 之后，安装器的默认值要改成
  `--root-mode ro`，分区大小改成“镜像 + 余量”。这次 QEMU 测试用的是 ext4 可写根（`psl_root0` 4096 MiB，`psl_root1` 512 MiB 空着），
  stageA 的默认候选已经是 `lpx:psl_root%s`，启动时走的是槽 0。
- 测试用的伪 vendor ramdisk 和伪 `/init.android`（`out/qemu-assets/`）现在是借用 stageA 的测试素材；它们的位置变了
  `qemu-e2e.sh` 要跟着改。

## 8. 公开与本地

可以公开的（原创，不含任何原厂内容、密钥、设备标识或逆向得来的协议标识符；`tests/unit/test_audit.py` 检查）：

- `psl/lp.py`、`psl/avb.py`、`psl/simdev.py`、`psl/provision.py`：依据的是 AOSP 公开的 liblp、AVB、boot 镜像和 fastboot 的格式与行为。
- `provision/` 下的全部文件：`DESIGN.md`、`README.md`、`fake-fastboot`、`layouts/swan.json`（只有分区名和大小这类结构，
  未确认的字段都标了出来）、`tests/`。
- `tests/unit/test_lp.py`、`test_avb.py`、`test_simdev.py`、`test_provision.py`。模拟设备的内容（假的 init_boot、vbmeta、
  分区标记）全部由代码生成，序列号是固定的假值 `PSLSIM0001`。

必须留在本地的：

- `local/provision/`：真机的 journal、`backup.json`、`REAL-DEVICE-UNLOCK`（含真实序列号）。现在不存在。
  注意（2026-12-15）：`devtools/local/` 的其它内容已经入库，这个目录没有写进 `.gitignore`，建了以后不要提交。
- 任何真的原厂恢复包（`init_boot.img`、`vbmeta.img` 等原厂镜像）和 stageA 的 `out/local-only/`（里面有原厂 ramdisk）。
  `avb-crosscheck.sh` 对本地原厂镜像的只读检查只在日志里记一行 PASS / FAIL / SKIP。
- `logs/provision/`、`out/`（生成物和运行记录，`.gitignore`）。
