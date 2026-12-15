# PSL 安装 / 还原（provision）设计

> 状态：**只在模拟设备和 QEMU 里验证**。没有真机，没有刷写过任何东西。真机路径存在但默认拒绝（§7）。
> `psl image flash`、`psl device unlock|lock|recovery|backup|reboot-bootloader` 仍然硬禁用，本设计不改它们。

## 1. 范围

- `psl install`：在 super 里建 PSL 逻辑分区（`psl_meta`、`psl_home`、`psl_var0`、`psl_var1`、`psl_root0`、`psl_root1`，
  名字不带 `_a/_b`，default 组；依据 stageA README §4.1、§6.5），写入 rootfs / var / home / meta 镜像，把当前槽的
  `init_boot` 换成 stageA 的 `init_boot.psl.img`（原厂 ramdisk + PSL initramfs）。
- `psl restore`：先刷回原厂 `init_boot`（和 `vbmeta`，如果改过），再删除 `psl_*` 分区，核对结果与安装前的记录一致。
- `psl simdev`：模拟设备（按原厂布局的分区表**结构**，内容全部是本工具生成的假数据）和假的 fastboot。
- 不做：解锁 bootloader、改 GPT、碰 userdata/persist/modem 等任何其它分区、EDL、切换 A/B 槽。

## 2. 组成（文件归属）

| 文件 | 内容 |
|---|---|
| `psl/lp.py` | AOSP liblp（super 元数据）的纯 Python 读写：几何区、v10.0/10.2 头、分区/extent/组/块设备表、SHA-256 校验、主备副本；增删改分区（按 liblp 的对齐和首次适配分配；和现在的 liblp 一样，分配时不看块设备的 `alignment_offset`）。 |
| `psl/avb.py` | 最小 AVB 解析：vbmeta 头与描述符（hash / chain / hashtree 只解析）、footer、hash 描述符校验、vbmeta digest、改 flags；boot 镜像头 v4 的检查；为模拟设备生成 Algorithm NONE 的 vbmeta 和带 hash footer 的镜像。 |
| `psl/simdev.py` + `provision/fake-fastboot` | 模拟设备目录和假的 fastboot 可执行文件（命令行、输出格式、失败信息尽量与真的 fastboot + ABL + fastbootd 一致），带故障注入。 |
| `provision/layouts/swan.json` | 设备布局档案：GPT 分区名与大小、super 里的逻辑分区与组、PSL 分区大小。只含结构；未在真机确认的字段标 `"confirmed": false`。 |
| `psl/provision.py` | 计划（Plan/Step）、前提检查、日志式执行（journal）、回滚、真机闸门、fastboot 传输层、`install`/`restore`/`simdev` 命令。 |
| `provision/tests/` | 交叉验证和 QEMU 测试脚本（与 lpmake/lpdump、stageA 的 psl-tool 交叉验证；模拟安装后的 super 在 QEMU 里真的启动）。2026-12-14 起默认 Linux 工具在 Builder VM 的 SDK 根里、QEMU 在宿主上原生运行；`PSL_PROVISION_RUNNER=docker` 走容器（见 `README.md`）。 |
| `tests/unit/test_lp.py` `test_avb.py` `test_simdev.py` `test_provision.py` | 单元测试（标准库 unittest，/usr/bin/python3 3.9 可跑）。 |

只有一条执行路径：安装器永远通过 `fastboot` 命令行操作设备。模拟时这个命令行是 `provision/fake-fastboot`
（环境变量 `PSL_SIMDEV=<模拟设备目录>`），真机时才是 PATH 里的 `fastboot`。所以演练测到的就是真机会跑的代码。

## 3. 模拟设备

目录结构（`psl simdev create [--name N] [--layout swan] [选项]`，默认放在 `out/simdev/<name>/`）：

```
state.json        serial（固定假值 PSLSIM0001）、product、unlocked、mode(bootloader|fastbootd|android|psl|off|brick)、
                  current-slot、snapshot-update-status、battery-soc、fetch 模式、io-min、reboot-delay、
                  system-fingerprint、故障注入配置、命令计数
gpt.json          GPT 分区名 → 大小（字节），来自布局档案
parts/<name>.img  每个 GPT 分区一个稀疏文件（super 也是一个文件，里面是真实的 liblp 元数据）
host-state/       安装器的 journal 和备份清单（模拟时放这里；真机放 devtools/local/provision/<serial>/）
```

- super：`lp.py` 按布局档案生成（Virtual A/B，v10.2，3 个元数据槽，`qti_dynamic_partitions_a/_b` 组，原厂的 7 个
  逻辑分区 ×2 槽；_a 有大小，_b 为 0，和合并后的真机一样）。逻辑分区内容是稀疏的假数据（每个分区开头写一小段
  可识别的标记，供“没有被碰过”的检查用）。
- `init_boot_a/_b`、`vbmeta_a/_b`：假的“原厂”镜像。init_boot 是合法的 boot 头 v4 + 假 ramdisk + 未签名 hash footer；
  vbmeta 是 Algorithm NONE 的顶层 vbmeta，内嵌 init_boot 的 hash 描述符（结构与原厂一致，见 re 笔记；不含原厂内容和密钥）。
- “原厂恢复包”（restore kit）：`simdev create` 同时在 `<dir>/stock-kit/` 放一份 `init_boot.img`、`vbmeta.img`、
  `fingerprint.txt`（一行假的构建指纹）、`SHA256SUMS`，相当于用户自己从官方 OTA 包里解出的镜像和元数据。
- 布局档案和 `gpt.json` 里的分区名 / 组名只允许 `[A-Za-z0-9_-]{1,36}`（它们会被拼成文件名）；分区文件必须就在
  `parts/` 里而且不是符号链接。假 fastboot 因此只碰模拟设备目录里的东西。
- 启动判定 `simdev boot`（不执行任何代码，只按规则给出结果，写回 `mode`）：
  - 锁定 + init_boot 与 vbmeta 的 hash 描述符不符 → `brick`（真机会拒绝启动）；
  - 未解锁/已解锁 + 原厂 init_boot → `android`；
  - 已解锁 + PSL init_boot + `psl_root0` 存在且有内容 → `psl`；PSL init_boot 但没有可用的根 → `android`（PSL 回退）。
- 假 fastboot 的行为（要与真实工具一致的部分）：
  - `-s SERIAL`、`devices`、`getvar <名>`/`getvar all`（输出在 stderr，格式 `名: 值`，结尾 `Finished. Total time:`）；
    变量：`product`、`serialno`、`unlocked`、`secure`、`current-slot`、`slot-count`、`is-userspace`、`has-slot:<p>`、
    `partition-size:<p>`（十六进制）、`partition-type:<p>`、`is-logical:<p>`、`super-partition-name`、
    `snapshot-update-status`、`battery-soc-ok`、`battery-voltage`、`max-download-size`、`slot-successful:<s>`、`slot-unbootable:<s>`。
  - `flash <分区> <文件>`：锁定时失败（`FAILED (remote: 'Flashing is not allowed in Lock State')`）；镜像比分区大失败；
    逻辑分区只能在 fastbootd 里刷；不带槽后缀的分槽分区名按当前槽解析。
  - `create-logical-partition`、`delete-logical-partition`、`resize-logical-partition`：只在 fastbootd；用 `lp.py`
    读**当前槽**的元数据、改完只写 slot-count（2）个元数据槽，第 3 个槽不动（AOSP fastbootd 的
    `UpdateAllPartitionMetadata`）。空间不够、重名按真实信息失败；**删除不存在的分区返回 OKAY**（AOSP 的
    `DeletePartitionHandler` 不查存在与否）；resize 清掉分区的 UPDATED 属性。这些命令**不查** snapshot-update-status
    （AOSP 也不查），所以安装器和还原器自己查。
  - `io-min`（默认 0）：非 0 时每次改表前把块设备的 alignment 换成它（liblp `UpdateBlockDeviceInfo` 用内核的 BLKIOMIN
    覆盖表里的值；真机 UFS 上多半是 4096）。默认不改，这样“安装再还原之后逐字节相同”才能用摘要检查。
  - `fetch <分区> <文件>`，四种模式：`user-build`（**默认**，和量产真机一样：ABL 没有 fetch，user 构建的 fastbootd
    也不支持）、`none`、`vendor_boot`（userdebug 的 fastbootd，只允许 vendor_boot）、`all`（真机上没有，只为测试
    读回比对那条代码路径）。
  - `getvar system-fingerprint`（只在 fastbootd）。
  - `reboot`、`reboot bootloader`、`reboot fastboot`；`reboot-delay` 非 0 时设备要过这么久才重新出现，
    `reboot fastboot` 的客户端会一直等到那时（真的客户端也是）。
  - `simdev.SimDevice.simulate_ota()`（测试用）：按 liblp `UpdateMetadataForInPlaceSnapshot` 的公开实现模拟一次
    Virtual A/B OTA 之后的样子——目标槽的表里 Android 分区改名、`psl_*` 留着、全部带 UPDATED，只写目标槽那一个
    元数据槽；目标槽的 init_boot / vbmeta 换成另一个版本；current-slot 切过去。
  - 其它命令（`erase`、`format`、`flashing …`、`oem …`、`set_active`、`update`、`flashall`、`wipe-super`、`-w`）：
    **假 fastboot 记录并返回失败**；安装器从不发出它们（测试断言）。
  - 每条命令追加到 `<dir>/command.log`（测试据此断言“只读阶段没有任何写命令”等）。
- 故障注入（`state.json` 的 `faults` 或环境变量 `PSL_SIMDEV_FAULT`）：第 N 条写命令失败；指定命令失败；
  写到一半（文件已部分写入）再失败；之后设备“掉线”（后续命令全部失败，直到 `simdev reconnect`）；fetch 不支持；
  进程在命令返回后被杀（由测试对安装器做，不是对设备）。

## 4. 安装计划

`psl install --device sim:<name>|real [--kit DIR] [--rootfs FILE] [--init-boot FILE] [--root-mode rw|ro] [--vbmeta-digest HEX] [--execute]`
默认只生成并打印计划（演练，exit 0；前提不满足 exit 1 并列出原因）。`--execute` 才会执行，而且只对模拟设备；真机见 §7。

### 4.1 前提检查（全部只读；任何一项不过就拒绝，不执行任何写命令）

1. 设备身份：`product` 与布局档案一致；`serialno` 与 `-s` 一致；只有一台设备。
2. **bootloader 已解锁**（`unlocked: yes`）。锁定 → 拒绝，并说明本工具不提供解锁。
3. 处于 bootloader 或 fastbootd；`current-slot` 可读；当前槽 `slot-successful: yes`、`slot-unbootable: no`。
4. Virtual A/B 没有进行中的更新（`snapshot-update-status: none`）；进 fastbootd（I2）之后再查一次。
5. 电量：`battery-soc-ok: yes`（读不到时拒绝，可用 `--skip-battery-check` 且只对模拟设备）。
6. 原厂恢复包（kit）齐全且自洽：`init_boot.img` 是 boot 头 v4；`vbmeta.img` 里 `init_boot` 的 hash 描述符与
   `init_boot.img` 相符；大小不超过设备分区（两个槽都查）；`fingerprint.txt`（如果有）正好一行。
7. **恢复包与这台设备对得上**（两种证据之一，否则拒绝）：
   (a) `fastboot fetch` 读回当前槽的 `init_boot`、`vbmeta`，SHA-256 与 kit 相同。**量产真机上多半做不到**
       （ABL 没有 fetch，user 构建的 fastbootd 拒绝 fetch），模拟设备默认也做不到。
   (b) 用户给出设备在**锁定且正常启动**时报告的 vbmeta digest（`--vbmeta-digest`，来自 Android 的
       `ro.boot.vbmeta.digest`），与从 kit 算出的顶层 vbmeta 摘要一致。**这个值是用户给的，工具无法向设备核实**；
       它只能说明“恢复包和用户抄下来的那个版本一致”。（真机上 digest 还覆盖 chained vbmeta；kit 要带齐，见 §9。）
   fetch 失败只有在这个模式下还没成功过、而且失败信息明确是“不支持”时才算“不支持”；别的失败一律算失败。
8. 备份清单：演练把这次读到的状态（kit 每个文件的 SHA-256、设备上读回的分区、分区表、`getvar all`、模拟设备的整机
   摘要）写成**候选清单** `backup.candidate.json` 并读回校验；**演练从不改动已有的 `backup.json`**。执行到 I1 才启用：
   已有一份确认过（`confirmed`）的、记录同一个恢复包和同一个槽的 `backup.json` → 保留不覆盖；记录不同 → 旧的另存为
   `backup.prev-<时间>.json`；`confirmed` 要到 I2 复查确认“设备上没有 `psl_*`”之后才置为 true。
9. PSL 产物：`init_boot.psl.img`（boot 头 v4，≤ 分区大小，且其中的原厂 ramdisk 来自同一个 kit——逐条目比对；模拟时
   由 simdev 生成对应的假 PSL init_boot）；rootfs 镜像与 stageA `out/rootfs/SHA256SUMS` 相符；var、home、meta 镜像是
   4 KiB 块的 ext4（检查超级块）。
10. super 空间预算：从 `partition-size:super` 和各逻辑分区大小算出可用空间（按 liblp：1 MiB 对齐、元数据区），
    要放得下全部 PSL 分区，并留出布局档案里的 `reserve`（给 Android OTA 的余量，默认 0，打印警告）。
    真机上 fastboot 给不出 extent 级的信息，所以这是下界检查；实际创建失败时走回滚。
11. super 里没有同名 `psl_*` 分区（已有 → 提示先 `psl restore` 或 `--reinstall`，后者 = 先还原再安装）。
12. 设备上没有未完成的 journal（有 → 只允许 `psl restore` 或 `psl install --rollback`）。**`journal.json` 存在但读不了
    （截断、损坏、状态不认识、形状不对）不等于“没有 journal”**：按“有未完成的安装”处理，只允许 `psl restore`，
    安装器不会覆盖它。
13. 恢复包的构建指纹（`fingerprint.txt`）与设备在 fastbootd 里报告的 `system-fingerprint` 一致。这是唯一一项
    **设备自己说的**、能把恢复包和设备现在的版本对上的信息。读不到或不一致 → 拒绝。kit 里没有这个文件：模拟设备放行
    并明说，真机拒绝。

bootloader 模式下 10、11、13 读不到需要的变量：演练里标“推迟”，执行时在 I2（进 fastbootd）之后、任何写命令之前复查
（连同 4）。

### 4.2 步骤

每一步有：编号、说明、要发的 fastboot 命令、**撤销动作**或**不可逆标记**、执行后的校验。

| # | 步骤 | 撤销 | 说明 |
|---|---|---|---|
| I1 | 写 journal（计划、备份清单路径、设备序列号）；启用备份清单 | 关闭 journal | 之后每一步执行前后都原子更新 journal |
| I2 | `reboot fastboot`，等 `is-userspace: yes`；复查 4、10、11、13 | `reboot bootloader` | 子进程超时不算失败（设备可能还在重启），接着轮询 |
| I3..I8 | `create-logical-partition psl_meta/psl_home/psl_var0/psl_var1/psl_root0/psl_root1 <大小>` | `delete-logical-partition <名>` | 每个分区一步；创建后读 `partition-size` 校验 |
| I9..I12 | `flash psl_meta/psl_home/psl_var0/psl_root0 <镜像>` | 删除那个分区（幂等） | 写完后如果设备支持 fetch 就读回比对 |
| I13 | （可选，`--vbmeta disable-verification`）`flash vbmeta_<槽> <flags=2 的副本>` | `flash vbmeta_<槽> <kit 的原厂 vbmeta>` | 默认不做（少碰一个分区）；真机上是否需要待确认 |
| I14 | `flash init_boot_<槽> <init_boot.psl.img>` | `flash init_boot_<槽> <kit 的原厂 init_boot>` | **提交点**：这一步之前设备仍然只会启动 Android |
| I15 | 结束校验：Android 的逻辑分区与 I2 记下的完全一致（名字/大小；模拟时逐 extent 比对），标记 journal 为 `installed` | — | 核对不了也算失败 |
| I16 | `reboot`（`--no-reboot` 可跳过） | — | |

顺序的理由：先建分区和写数据（这些对 Android 无影响、都能删掉），最后才换 init_boot。任何一步失败 →
按相反顺序执行已完成步骤的撤销动作。撤销里“删除分区”之前和之后各读一次分区表（**读不到就是失败，不是“分区不存在”**
——真的 fastbootd 删除不存在的分区也返回 OKAY）；离开 fastbootd 之前在设备上确认这次安装创建的 `psl_*` 都不在了，
才把 journal 标成 `rolled-back`。撤销失败或核对不过 → 停下，打印还需要手工执行的命令，journal 留在
`rollback-failed`，`psl restore` 可以接着做（它是幂等的）。I2 复查时发现设备上本来就有 `psl_*`（不是这次建的）：不动
它们，回滚的结论里写明“设备不是原厂状态”。

进程被杀或断电 → 下次运行看到未完成的 journal，拒绝新的安装。`psl install --rollback` **默认只打印要撤销的步骤
（只读 journal，不发任何设备命令）**，加 `--execute` 才执行；安装已经完成、或者提交点（I14）已经开始过时，回滚会删掉
可能有用户数据的分区，还要 `--yes-delete-psl-data`。

`--reinstall`（先还原再安装）执行之前把还原**和安装**的前提检查都跑一遍，任何一项不过就什么都不做；还原做完之后
安装才失败时，结论里如实写“还原已经执行”。

宿主侧的互斥：执行中的 install / restore / rollback 持有 `<状态目录>/lock`（flock，拿不到立刻报错）。拿到锁之后
如果 journal 和生成计划时看到的不一样，计划作废。

没有不可逆步骤：安装只新增 `psl_*` 分区、替换 init_boot（有备份）。删除别人的数据的动作一条都没有。

## 5. 还原计划

`psl restore --device … [--kit DIR] [--keep-data] [--init-boot-only] [--flash-vbmeta] [--execute]`

前提检查（编号沿用 §4.1）：

- 1、2（仍要求已解锁，否则刷不了）、6。
- 3，放宽：只要求在 fastboot 模式、`current-slot` 读得到。槽被标成 unsuccessful / unbootable **不拦**（PSL 启动失败把
  重试次数耗尽正是需要还原的时候），只在计划里提醒；本工具不改槽标志。
- 4：`snapshot-update-status` 不是 `none` → 拒绝删除分区。fastbootd 的删除读当前槽的表、写回两个槽；更新进行到一半时
  当前槽的表可能是 OTA 的目标表，这样一写就把回退用的那个槽的表盖掉了。这时只能 `--init-boot-only`（只做 R1/R2，
  不进 fastbootd，journal 标 `restore-partial`），等 Android 合并完再完整还原。R3 之后、第一条删除之前再查一次。
- 7：kit 与 `backup.json` 里记录的哈希一致（防止拿错版本的原厂镜像；没有 backup.json 时要求证据 (b) 或显式
  `--kit-unverified-i-accept`——后者只对模拟设备）。
- 14：**要还原的槽 = 安装时改过的槽**（journal 的计划，或 `backup.json` 的 `last_install` / `slot`），不是“现在的
  当前槽”。两者不同（装过 OTA、切过槽）时只刷回记录的那个槽，**不会**把恢复包里的旧镜像写到当前槽上；两份记录互相
  矛盾 → 拒绝；都没有 → 只能按当前槽处理，并在计划里明说。

| # | 步骤 | 可逆性 | 说明 |
|---|---|---|---|
| R1 | `flash init_boot_<安装时的槽> <原厂>` | 可逆（再装一次） | **最先做**：之后无论哪一步失败，这个槽都只会启动 Android |
| R2 | 如果 vbmeta 被改过：`flash vbmeta_<槽> <原厂>` | 可逆 | 只有“有记录说明安装改过它”（journal 的 I13，或 `backup.json` 的 `last_install`）或“fetch 读回确实不同”才刷。判断不了 → **不刷**（`--flash-vbmeta` 才刷）：没有证据说明它被改过，而把旧版本的 vbmeta 写到可能已经更新过的槽上更危险 |
| R3 | `reboot fastboot`；再查 `snapshot-update-status` | — | 不是 none → 停下，一条删除都不发 |
| R4..R9 | `delete-logical-partition psl_root1/psl_root0/psl_var1/psl_var0/psl_home/psl_meta`（存在才删） | **不可逆：分区里的数据丢失** | 计划里明确标“不可逆”；`--keep-data` 保留 psl_home（和 psl_var*），只删根和 meta；执行需要 `--yes-delete-psl-data` |
| R10 | 校验：init_boot（、vbmeta）读回哈希 = kit；super 里不再有 `psl_*`（或只剩保留的）；Android 逻辑分区与 `backup.json` 的分区表一致 | — | 不符 → 失败。**核对不了的项目**（设备读不回分区、没有安装前的记录、切过槽）逐条列成“未核对”打印出来并记进 journal：不算通过，也不算失败 |
| R11 | 关闭 journal（`restored`），`reboot bootloader` 后 `reboot` | — | |

还原是幂等的：任何时候重跑都收敛到“安装时的槽上是原厂 init_boot + 没有 psl_*”。它不依赖 journal（journal 丢了、坏了
也能还原，只要有 kit；坏的 `journal.json` 改名成 `journal.corrupt-<时间>.json` 留底）。
还原**不会**重新锁定 bootloader（`flashing lock` 会清数据，而且在改过的设备上锁定可能变砖），只打印提示。

已知做不到的：安装之后那个槽又被 OTA 写过两轮（A→B→A）时，R1 会把旧版本的 init_boot 写上去；在 bootloader 里
没有办法发现（见 README“真机前还缺什么”）。

## 6. 安全性质（都有测试）

1. 默认只演练：不带 `--execute` 时，假 fastboot 的 command.log 里只有 `getvar`/`devices`（以及 `fetch`，只读）。
   `psl install --rollback` 不带 `--execute` 时一条设备命令都不发。演练不改动已有的 `backup.json`。
2. 锁定的 bootloader → 拒绝，零写命令。
3. 没有备份哈希或恢复手段的证据 → 拒绝，零写命令。
4. 每一步要么有撤销动作，要么在计划输出里标“不可逆”；测试遍历所有步骤断言这一点。删除可能有用户数据的分区
   （还原、`--reinstall`、对已完成的安装 `--rollback`）都要 `--yes-delete-psl-data`。
5. 中途失败能还原：对安装的每一条写命令注入失败（第 1…N 条）、写一半失败、掉线后重连，最终设备状态 = 安装前
   （所有 GPT 分区文件的 SHA-256、super 元数据的分区表语义相等、`simdev boot` = android）。进程被杀后用
   `psl install --rollback --execute` 和 `psl restore` 都能还原。回滚不会在没有看到设备上的结果时报告成功。
6. 安装器发出的命令只可能是白名单里的（`getvar`、`devices`、`fetch`、`reboot [bootloader|fastboot]`、
   `create/delete-logical-partition psl_*`、`flash psl_*|init_boot|vbmeta`）；目标分区名不在白名单 → 在发出之前就抛错。
   没有 `erase`、`format`、`-w`、`flashing`、`oem`、`set_active`。
7. 安装 → 还原之后，模拟设备与刚创建时逐字节相同（除 command.log、state 的命令计数）。**这条只对模拟设备成立，
   而且要 `io-min = 0`**：真机的 fastbootd 会把表里的 alignment 字段换成内核的 BLKIOMIN、只写两个元数据槽，super 的
   元数据回不到逐字节相同；`io-min` 非 0 的模拟设备上改比“super 以外的分区文件相同 + 分区表逐 extent 相同”。
   真机上能比的只有 `getvar` 给出的分区名和大小。
8. 安装后的模拟 super 能被 AOSP `lpdump` 和 stageA 的 `psl-tool lplist` 读出，并且在 QEMU 里用 stageA 的测试内核 +
   PSL initramfs 从 `lpx:psl_root0` 启动到 systemd；还原后的 super 启动时 PSL 找不到根（这里只验证元数据，不带 PSL init_boot）。
9. 还原不会把恢复包写到安装时没有动过的槽上；Virtual A/B 更新进行中不删除逻辑分区。
10. 同一台设备同时只有一个执行者（宿主侧的锁）；过时的计划不执行。

## 7. 真机闸门

真机 = 任何不是 `sim:` 的设备。执行（`--execute`）需要**同时**满足，缺一拒绝并说明：

1. `devtools/local/provision/REAL-DEVICE-UNLOCK` 存在（原文“`local/` 不入公开仓库”已过时：2026-12-11 起 `devtools/local/` 已入库；这个文件含真实序列号，只能留在本机、不要提交。这个目录现在不存在，也没有写进 `.gitignore`），由用户**手工**创建，内容三行：
   `stage0-confirmed: yes`、`serial: <设备序列号>`、`i-accept-the-risk-of-bricking-this-device`。
   psl 没有任何命令会创建或修改这个文件；自动化工具和代理也不得创建它。
2. 命令行 `--real-device --serial <同一个序列号>`。
3. 交互式终端里再输入一次序列号（非 tty 拒绝）。
4. 代码常量 `provision.REAL_DEVICE_STAGE0_DONE`，现在是 `False`：**为 False 时前三项都满足也拒绝**。
   阶段 0（能否解锁、恢复手段）确认后由维护者改成 True——这就是“用户明确解禁”。

演练（不带 `--execute`）对真机也被拒绝，直到常量为 True：读变量虽然无害，但“不和真机通信”是当前阶段的规则。
测试：四项的各种组合都不会启动 PATH 里的 `fastboot`（测试在 PATH 放一个记录调用的假程序，断言零调用）。

## 8. 与 stageA 的接口

读取（不修改）：`out/rootfs/psl-rootfs-aarch64.{ext4,erofs}` + `SHA256SUMS`、`out/local-only/init_boot.psl.img` + `SHA256SUMS`、
`out/initramfs/`、`out/test-kernel/`、`out/qemu-assets/`（QEMU 测试用）。分区名、大小和 `psl.root` 的默认值以 stageA README 为准，
集中在 `provision/layouts/swan.json` 的 `psl` 段，A6 改布局时只改这一处。

需要 stageA 配合（见 README.md“需要 stageA 配合”）：var、home、meta 的 4 KiB 块空白镜像、镜像与分区大小的清单、A6 的槽表格式。

## 9. 真机前还缺什么

见同目录的 README.md“真机前还缺什么”一节。
