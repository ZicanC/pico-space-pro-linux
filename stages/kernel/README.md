# 阶段 A1：自编内核

> 路线图里这一项已从阶段 A 移到阶段 C：阶段 A 只用原厂内核。这里的结果是摸底，留给阶段 C 用。

> 状态：**只做了构建和 QEMU 验证，没有碰真机，没有刷写任何东西**（2026-12-11）。
> 原厂文件（SpaceOS 6.3.1 b19307 的 Image、模块、配置）只在本机按路径只读引用，不在本目录里；
> 加载原厂模块的测试日志在 `logs/local-only/`，不进仓库。

## 1. 结论

| 问题 | 结论 |
|---|---|
| 能不能用公开源码编出同版本的内核 | 能。Android Common Kernel `android16-6.12.58_r00`（与原厂 `6.12.58-android16-6` 同一个 tag）+ 原厂 IKCONFIG + 7 个小补丁，clang/lld 19.1.7。`kernelrelease`、vermagic、`struct module` 的大小（0x640）和 init/exit 的重定位偏移都与原厂模块要求的一致 |
| 可复现 | 是。`psl` 变体独立构建两次，Image、配置、System.map、Module.symvers 和 103 个模块共 107 个文件的 SHA-256 全部相同（`out/psl/SHA256SUMS` 与 `logs/psl-repro.SHA256SUMS`）。Image 37,128,704 字节，sha256 `e98ae4ba…01583bc` |
| 原厂 GKI 缺、Linux 用户空间要的选项 | 分两组（§2）：32 个选项不破坏二进制兼容，进 `psl` 变体；另一组会改 `task_struct`、`cgroup` 等核心结构体，开了以后 599 个原厂模块全部受影响，只在 `full` 变体里 |
| A3（Android 容器）要的 `PID_NS`、`USER_NS` | 已打开，在 `psl` 里。实测不改变任何类型定义；QEMU 里 `unshare --pid` 得到 PID 1，`unshare -U -r` 得到 uid 0 |
| 自编内核 + 阶段 A 的 initramfs 和 rootfs | QEMU 里两种根（ext4 开发根、erofs + dm-verity 槽镜像）都启动到 `systemd running`，没有失败的单元；有 devtmpfs、47 个 `.device` 单元、VT、autofs、name_to_handle_at（§5） |
| **原厂 vendor 模块还能不能装到自编内核上** | **大部分关键驱动不能。** 不是配置的问题，是源码的问题：原厂 Image 导出的 9953 个符号里有 553 个在公开源码里没有（厂商自己加的 hook、函数和 Rust 导出）。静态分析：599 个原厂模块里 274 个解析不了符号，包括 `msm_drm`、`msm_kgsl`、`dwc3_msm`、`pci_msm_drv`、`ufs_qcom`、`copro_pcie`、`copro_reset`、`cnss2`、`camera`、`sched_walt`、`zram`（§4）。QEMU 实测与之相符（§5） |
| 所以 | **在拿到厂商的内核源码（GPL 部分）或把这些驱动换成自己的之前，真机上只能继续用原厂内核**。自编内核现在的用处：QEMU 里的开发和测试内核（比阶段 A 用的主线测试内核更接近真机配置）、为阶段 C 准备的构建和 KMI 检查工具 |

## 2. 配置：原厂缺什么，开了会不会破坏 KMI

基准是原厂内核自带的配置（`config/stock-ikconfig.config`，从 Image 的 IKCONFIG 取出；逐项审计在 `logs/stock-config-audit.txt`）。
判断“会不会破坏 KMI”的方法是测，不是猜：

1. `baseline` 变体 = 原厂配置（只改构建方式，§3）。`psl`、`full` 在它上面叠加片段。
2. 每个变体记下全部导出符号的 genksyms CRC（符号原型连同它用到的所有类型定义的哈希）和类型定义本身，用 `tools/kmi-compare.py`、`tools/symtypes-diff.py` 和基线比。
3. 另外编一个探针（`tools/layout-probe/`），量 95 个核心结构体的 `sizeof`，和原厂 Image 的 BTF 里记录的大小比。两种方法互补：`ipc_namespace` 的变化只有探针发现了。

### 2.1 不破坏二进制兼容的（`config/psl.fragment`，变体 `psl`）

结果（`logs/kmi-psl-vs-baseline.txt`）：95 个结构体大小全部与原厂相同；17156 个导出符号里 CRC 变了 5 个；类型定义变了 2 个。

| 选项 | 为什么要 | 对应阶段 A 的哪个变通 |
|---|---|---|
| `DEVTMPFS`、`DEVTMPFS_MOUNT` | `/dev` 由内核维护，systemd 的 `.device` 单元才正常 | initramfs 里的 mdev、rootfs 里的 `psl-devnodes` 和“单元不依赖设备单元”的写法 |
| `FHANDLE` | systemd、udev 用 `name_to_handle_at` | 同上（设备单元二分，stageA README §8.8） |
| `AUTOFS_FS` | systemd 的 automount 单元 | — |
| `TMPFS_XATTR`、`TMPFS_POSIX_ACL` | `/run`、`/dev/shm` 上的 ACL 和扩展属性（journald、logind） | — |
| `DNOTIFY` | 老程序的目录通知 | — |
| `VT`、`VT_CONSOLE`、`VT_HW_CONSOLE_BINDING`、`FB`、`DRM_FBDEV_EMULATION`、`FRAMEBUFFER_CONSOLE`(+`DETECT_PRIMARY`) | 显示器上的文本控制台、logind 的 seat、Xorg/一部分合成器要 VT | 没有串口时只能靠 USB gadget 调试（stageA README §6.8） |
| `SQUASHFS`(+`XATTR`、`LZ4`、`ZSTD`、`XZ`) | RAUC 一类的更新包、AppImage、snap 式镜像 | A6 没用 RAUC 的原因之一 |
| `EROFS_FS_ZIP_ZSTD` | 槽镜像可以换成 zstd 压缩 | — |
| `DM_ZERO`、`DM_INIT`、`DM_VERITY_VERIFY_ROOTHASH_SIG` | 内核参数建 dm 表、内核里验 root hash 签名 | A6 的 verity 表只能在 initramfs 里建、不能由内核验签 |
| `CRYPTO_USER_API_HASH/SKCIPHER/RNG/AEAD`、`KEY_DH_OPERATIONS` | iwd、cryptsetup、systemd-cryptsetup 用内核的加密接口 | rootfs 里用 wpa_supplicant 而不是 iwd |
| `I2C_CHARDEV` | 用户态访问 I2C（i2c-tools、调试） | — |
| `NETFILTER_XT_MATCH_CGROUP` | 按 cgroup 的防火墙规则 | — |
| `PID_NS`、`USER_NS` | **A3 的要求**（`work/hybris/README.md` §3.4、§10，共享笔记 `hybris-a3.md`）：有了 PID 命名空间，Android 容器可以用标准的 LXC，Android init 是容器里的 PID 1，那里列的三条变通都可以去掉。也是 systemd-nspawn、bubblewrap、Flatpak、浏览器沙箱的前提 | hybris 的“挂载命名空间 + pivot_root”容器 |

唯一的 KMI 差异：`DRM_FBDEV_EMULATION` 连带打开 `FB_DEFERRED_IO`，`struct drm_fb_helper` 多一个成员 `fbdefio`（`struct fb_info` 也变，但原厂没开 `FB`，没有模块用它）。5 个 DRM 符号（`drm_crtc_init`、`drm_helper_mode_fill_fb_struct`、`drm_helper_move_panel_connectors_to_head`、`drm_mode_config_helper_suspend/resume`）的原型经指针链引用到它，所以 CRC 变了。原厂模块里只有 `msm_drm` 导入了其中一个，而且全部 599 个原厂模块没有一个导入 `drm_fb_helper_*`：它们是按“没有 fbdev 仿真”编的，不会去读写这个结构体的成员。所以判断为二进制兼容，但这是静态分析的结论，没有在真机上验证。

### 2.2 会破坏 KMI 的（`config/kmi-break.fragment`，变体 `full` = `psl` + 这些）

结果（`logs/kmi-full-vs-baseline.txt`）：11132 个符号 CRC 变了；原厂模块导入的符号里 2837 个受影响，**599 个模块全部受影响**；95 个结构体里 9 个大小变了（`task_struct` 5184→5312、`signal_struct`、`cgroup`、`cgroup_root`、`css_set`、`perf_event`、`pid_namespace`、`user_namespace`、`ipc_namespace`）。

| 选项 | 改了什么（由变化的类型对应到选项） | 谁要它 |
|---|---|---|
| `SYSVIPC` | `task_struct` 多 `sysvsem`、`sysvshm` | PostgreSQL、X11 的 MIT-SHM、一些老程序 |
| `RSEQ` | `task_struct` 多 `rseq*`、`mm_cid*`；`mm_struct` 多 `pcpu_cid` | glibc 2.35 起默认使用（没有也能跑，只是慢一点） |
| `SCHED_AUTOGROUP` | `signal_struct`、`task_group` 多 `autogroup` | 桌面交互性 |
| `BSD_PROCESS_ACCT` | `signal_struct` 多 `pacct`；`pid_namespace` 多 `bacct` | 进程记账 |
| `CGROUP_PIDS`、`CGROUP_DEVICE`、`CGROUP_MISC`、`CGROUP_PERF` | cgroup 子系统数 8→12：`css_set`、`cgroup`、`cgroup_root` 变大；`perf_event` 多 `cgrp` | systemd 的 `TasksMax=`（现在每个单元都有一条 `Failed to read pids.max` 的警告）、容器的设备白名单 |
| `NF_TABLES`(+`INET`、`NFT_*`) | `struct net` 多 `nft` | nftables（现在只能用 iptables-legacy） |
| `PERSISTENT_KEYRINGS` | `user_namespace` 多一个成员 | 持久密钥环 |
| `FANOTIFY` | `enum ucount_type` 多两项，`user_namespace`、`ucounts` 变大；`fsnotify_group` 变 | systemd 的一部分功能、杀毒/审计工具 |
| `CHECKPOINT_RESTORE` | `ipc_ids` 多 `next_id`，`ipc_namespace` +24 字节 | CRIU |
| `BTRFS_FS=m` | 连带 `BLK_CGROUP_PUNT_BIO`，`struct blkcg_gq` 多两个成员 | btrfs 根或 `/home` |
| `IPC_NS`、`POSIX_MQUEUE`、`HWMON`、`THERMAL_HWMON` | 没有对应到具体的类型变化，但没有单独编一个变体确认，所以留在这一组 | 容器、lm_sensors |

`FANOTIFY`、`CHECKPOINT_RESTORE`、`BTRFS_FS` 起先放在 `psl` 里，第一轮比较（`logs/kmi-psl-try1-vs-baseline.txt`）发现它们改了结构体，移到了这一组。

这一组只有在不再需要任何原厂模块二进制的时候才能开（阶段 C：所有驱动都有源码）。

## 3. 构建方式和补丁

```
./build-kernel.sh baseline|psl|full        # 输出 out/<变体>/；OUT_NAME=名字 可以换输出目录
test/boot-stagea.sh [psl]                  # QEMU：自编内核 + 阶段 A 的 initramfs 和 rootfs
test/stock-modules.sh [psl]                # QEMU（仅本地）：原厂模块在原厂 Image 和自编内核上各装一遍，逐个比较
```

- 工具链容器 `psl-stageb-base:1`（Debian trixie，clang/lld 19.1.7；`Dockerfile.toolchain` 能重建同样的镜像）。源码树和构建目录在 docker 卷 `psl-kernel-build` 里，每次构建后删掉构建目录，全部做完可以把卷也删掉（下次构建会重新解包）。
- 源码：`cache/android16-6.12.58_r00.tar.gz`（gitiles 的归档，逐字节不可复现，所以校验的是内容的 git tree id `9d7e7469…`，与 tag 的提交 `bb362a4b…` 对应）。
- 并行度最多 `-j3`（`JOBS` 可以调小），容器限 3 个 CPU；一次完整构建约 11 分钟。
- 可复现靠：固定的 `KBUILD_BUILD_TIMESTAMP`/`USER`/`HOST`、固定的源码和工具链镜像、不带调试信息。

和原厂构建不一样的地方（`config/build.fragment`），都是为了能在本机编、并且不超出磁盘预算：

| 改动 | 原因 | 影响 |
|---|---|---|
| 不带调试信息（没有 DWARF、BTF） | 带 BTF 的构建目录有十几 GB | `PROBE_EVENTS_BTF_ARGS` 没有了；`struct module` 里 4 个 BTF 成员用补丁 0003 保留，布局不变 |
| `GENKSYMS` 代替 `GENDWARFKSYMS` | 后者需要 DWARF | 算出来的 CRC 和原厂不是一个算法，所以用补丁 0004 在 modpost 里按符号名写入**原厂的 CRC**（来自 Stage B 从原厂 Image 和模块里恢复的 `Module.symvers`）；自己算的“自然 CRC”另存，只用来在变体之间比较 |
| 不裁剪导出（没有 `TRIM_UNUSED_KSYMS`） | 白名单是厂商的 | 导出只多不少 |
| 模块签名保护关掉（`MODULE_SIG_PROTECT_LIST=""`），不给模块签名 | 没有原厂的签名密钥 | 原厂签过名的模块按“未签名”加载（内核被标记 tainted） |
| Debian 的 clang 19.1.7，不是 Android 的 clang r536225（19.0.1） | 后者要另外下载约 1 GB | 生成的代码不逐字节相同；kCFI、SCS、PAC 等选项相同 |

补丁（`patches/`，按顺序打；前两个来自 Stage B）：

| 补丁 | 内容 |
|---|---|
| 0001、0002 | 让 `THP_SWAP` 可选；按原厂 BTF 补上厂商在若干结构体里加的成员（布局对齐） |
| 0003 | 没有 BTF 时也保留 `struct module` 的 4 个 BTF 成员 |
| 0004 | modpost 写入原厂 CRC、记录自然 CRC |
| 0005 | 调度器布局：`SCHED_CLASS_EXT` 不再依赖 BTF；`task_group` 的 `shares_min`；`struct rq` 的 OEM 数据 |
| 0006 | 三张名字表补上厂商加的枚举值对应的条目（否则 `BUILD_BUG_ON`） |
| 0007 | btrfs 编成模块时导入 ACK 的 VFS 导出命名空间（只有 `full` 变体用到） |

`baseline` 是在加 0007 之前编的（它不含 btrfs，0007 对它没有影响），所以它的 `build-info.txt` 里补丁集的哈希和另外两个变体不同。

## 4. 原厂模块为什么大多装不上

`tools/stock-modules-resolve.py`（不加载任何东西，只看符号；`logs/stock-modules-resolve-psl.txt`）：

- 原厂 Image 导出 9953 个符号。自编内核有其中 9400 个，CRC（写入的是原厂值）全部一致；**缺 553 个**。
- 这 553 个里：40 个在公开源码里有、只是没导出（例如 `saved_command_line`、`find_task_by_pid_ns`、`file_open_name`、`__kernel_read`）；3 个是 static；**510 个公开源码里根本没有**：378 个是厂商加的 hook 跟踪点（`android_vh_*` / `android_rvh_*`，例如 GPU、温控、调度相关的），其余是厂商函数（`track_dmabuf_file_get`、`usblt_trace*`、`register_app_start_notifier`、内存回收相关的等）和只有开了 Rust 才导出的符号。
- 599 个原厂模块（按名字去重）里 **325 个解析得了，274 个不行**（73 个直接缺符号，201 个是依赖的模块装不上）：vendor_boot 385 个里 182 个，system_dlkm 85 个里 6 个，vendor_dlkm 387 个里 214 个。
- 试算过补救的上限：把那 40 个补成导出，还有 272 个不行；再假设所有 hook 跟踪点都补上空实现，还有 257 个不行。显示、GPU、USB、PCIe、UFS、Vivian（copro）这些驱动在所有部分补救的情况下都装不上，只有把 553 个全部补齐才行。所以没有做“补导出”的补丁：它改变不了结论。

结论：原厂内核不是纯 GKI，是改过的；这些改动的源码不在公开的 ACK 里。要让自编内核带起这台设备，要么拿到厂商的内核源码，要么不用这些原厂模块（阶段 C）。

## 5. 验证结果

| 检查 | 结果 | 日志 |
|---|---|---|
| 源码校验 | tree id 相符（87289 个文件） | `logs/build-*.log` |
| 三个变体构建 | 都成功。`psl`：Image 37,128,704 字节，103 个模块，导出 17313 个符号 | `logs/build-{baseline,psl,full}.log`，`out/<变体>/build-info.txt` |
| 可复现 | `psl` 两次构建 107 个文件的 SHA-256 全部相同 | `out/psl/SHA256SUMS`、`logs/psl-repro.SHA256SUMS`、`logs/build-psl-repro.log` |
| 与原厂的接口一致性 | vermagic 相同；`struct module` 0x640，init@0x188、exit@0x5f8；95/95 个结构体大小与原厂 BTF 相同 | `out/psl/build-info.txt`、`out/psl/layout.txt` |
| KMI：`psl` 对基线 | 5 个符号 CRC 不同（§2.1） | `logs/kmi-psl-vs-baseline.txt` |
| KMI：`full` 对基线 | 11132 个符号 CRC 不同，9 个结构体大小不同（§2.2） | `logs/kmi-full-vs-baseline.txt` |
| (a) QEMU 启动阶段 A 的用户空间 | **2/2**：ext4 根和 erofs + dm-verity 根都到 `systemd running`，失败的单元 0 个，没有等待设备超时。`/dev` 是 devtmpfs，没有“无 devtmpfs”标记，47 个 `.device` 单元，`dev-ttyAMA0.device` active；VT 有（`/dev/tty0`、`tty1`）；`name_to_handle_at`、autofs、squashfs、tmpfs xattr、AF_ALG 都在；PID/用户命名空间可用；zram 交换正常。第一阶段模块用的是自编内核自己编出来的 `virtio_pci`、`virtio_blk`、`zram` | `logs/boot-stagea-psl-summary.txt`、`logs/boot-stagea-psl-{ext4,erofs}.log` |
| (b) 原厂模块实际加载（QEMU，仅本地） | 857 个原厂模块文件按原厂的三个阶段和顺序各 insmod 一遍。原厂 Image：349 个成功；自编 `psl`：304 个成功。**46 个在原厂 Image 上能装、在自编内核上装不上，反过来的没有**。两边都没有“版本不符”（CRC）、vermagic、`struct module` 大小方面的拒绝，自编内核上没有 oops，失败的原因都是 `Unknown symbol`。装不上的 46 个包括 `zram`、`sched_walt`、`rust_binder`、`copro_pm`、`hmd_pm`、`hci_uart`、两个 USB PHY、一组 `byted_*` 和温控模块 | `logs/local-only/stock-modules-compare.txt` |

对 (b) 的说明：QEMU 里没有高通的硬件和 hypervisor，`msm_drm`、`msm_kgsl`、`ufs_qcom` 这些模块在**原厂 Image 上也装不上**（依赖链上有模块探测失败），所以实测只能看出 46 个的差别；274 这个数来自 §4 的静态分析。两者不矛盾：实测装不上的 46 个都在静态分析的 274 个里面。

**一条没有查清的告警**：自编内核（`baseline` 和 `psl` 都有，所以与新开的选项无关）在 systemd 启动过程中出现一次 `WARNING: kernel/sched/fair.c:5348 place_entity`（`WARN_ON_ONCE(!load)`，调用链 `reweight_entity ← dequeue_entities`），之后系统正常。原厂 Image 在同样的 QEMU 里跑 systemd 会不会出现没有测（原厂 Image 的测试只装模块，不起 systemd）。可能是这个版本调度器的已知问题，也可能与补丁 0005 的布局对齐有关，要在用自编内核做更多事情之前查清。

没有验证的：真机上的任何行为；用 Android 的 clang 构建；`full` 变体的启动测试；`drm_fb_helper` 那一项的二进制兼容（只有静态分析）。

## 6. 真机上换内核会动哪些分区（只是说明，没有做）

依据 `work/re/partitions-avb-notes.md`（AVB 结构是对固件镜像的分析，ABL 的行为是读字符串推断的，都没有在真机上确认）。

| 分区 | 内容 | 换自编内核时 |
|---|---|---|
| `boot_<槽>` | 内核 Image（boot image v4，没有 ramdisk），带 OEM 密钥签名的 AVB footer，顶层 vbmeta 以 chain 方式固定了公钥 | **要换**：用自编的 Image 重新打包 |
| `vendor_boot_<槽>` | 第一阶段的 385 个模块、DTB、bootconfig。哈希在顶层 vbmeta 里 | **要换**：里面的模块是按原厂内核编的，182 个装不上（§4），要换成与自编内核配套的模块。DTB 和 bootconfig 可以沿用 |
| `init_boot_<槽>` | 通用 ramdisk（Android 的第一阶段 init；阶段 A 把 PSL 的 initramfs 合并在这里）。哈希在顶层 vbmeta 里 | 内核本身不要求换；PSL 的 initramfs 已经在这里。有了 devtmpfs 之后 initramfs 可以简化，那是另一次改动 |
| `vendor_dlkm`、`system_dlkm`（super 里） | 第二、三阶段的模块，dm-verity，由 `vbmeta_vendor` 保护 | 不用刷：PSL 可以从自己的 rootfs 槽里加载配套的模块（stageA README §11.13），不去挂这两个分区 |
| `dtbo_<槽>` | 设备树叠加 | 不动 |
| `vbmeta_<槽>` | 顶层 vbmeta（OEM 密钥签名），内嵌 `init_boot`、`vendor_boot`、`dtbo` 的哈希，chain 到 `boot` | 见下 |

**AVB 的影响**：

- 锁定状态下，上面任何一个分区改了都会被 ABL 拒绝启动（`boot` 要 OEM 私钥重签，`vendor_boot`/`init_boot` 的哈希在 OEM 签名的 vbmeta 里）。**必须先解锁 bootloader**；能不能解锁还不知道（ABL 里只看到 `oem unlock-token` 一类的命令，没有标准的 `flashing unlock`）。
- 解锁之后（orange）：ABL 的字符串显示校验失败也继续启动。稳妥的做法是同时刷一个 `avbtool make_vbmeta_image --flags 2` 生成的顶层 vbmeta（关闭校验）。注意 ABL 拒绝 flags 非零的 chained vbmeta，只能在顶层关。
- 关掉校验之后 Android 一侧的 dm-verity 也跟着关了；原厂系统的完整性保护、以及依赖“设备已锁定”的功能（密钥认证、DRM、可能还有厂商服务）会受影响。
- 回滚索引：`boot` 在位置 3，值是 1793491200。解锁状态下不检查；如果以后用自己的密钥重新锁定，已经写进设备的回滚索引不能降低。

**怎么回到原厂内核**：

1. 动手之前先备份：当前槽的 `boot`、`vendor_boot`、`init_boot`、`vbmeta`、`dtbo` 各读出一份并记下 SHA-256（与 OTA 包里解出来的原厂镜像对比应当相同）。另一个槽保持原厂状态不动。
2. 只改一个槽（比如 `_b`），另一个槽留作原厂的退路：自编内核启动失败时，`fastboot --set-active=a`（或 ABL 的槽重试计数用完自动切回）就回到完整的原厂系统。
3. 完全还原：把备份的（或 OTA 包里的）原厂 `boot`、`vendor_boot`、`init_boot`、`vbmeta` 刷回被改的槽。镜像与原厂逐字节相同，AVB 校验就能通过；之后可以重新锁定（锁定会清除用户数据，而且在镜像没有完全还原时锁定会让设备无法启动，所以锁之前要先确认能正常启动）。
4. fastboot 进不去时的最后手段是 EDL（高通 9008）整机重刷，需要厂商的 firehose 程序；有没有、能不能用也没有确认。

**现阶段的建议**：不要在真机上换内核。原因不是 AVB，而是 §4：换了之后显示、存储、USB 这些驱动都装不上，设备起不来。这一节只在阶段 C 有了驱动源码之后才用得上。

## 7. 目录

```
README.md               本文
build-kernel.sh env.sh kernel.conf Dockerfile.toolchain
config/                 stock-ikconfig.config（原厂配置）、Kconfig.ext（原厂配置里厂商符号的占位定义）、
                        build.fragment、psl.fragment、kmi-break.fragment
patches/                7 个补丁
in-container/build.sh   容器里的构建步骤
tools/                  git_tree_hash.py、config_diff.py、kmi-compare.py、symtypes-diff.py、
                        stock-modules-resolve.py、layout-check.py、layout-probe/
test/                   boot-stagea.sh、stock-modules.sh（及容器里的部分）
cache/                  源码归档（243 MB，不进仓库）
out/<变体>/             Image、config、System.map、Module.symvers、modules/、natural-crcs.tsv、symtypes.txt.xz、
                        layout.txt、build-info.txt、SHA256SUMS（不进仓库）
logs/                   构建和比较的日志；logs/local-only/ 含原厂模块名和加载结果，不进仓库
```

占用：`cache/` 243 MB，`out/` 约 160 MB，合计不到 0.5 GB。docker 卷 `psl-kernel-build` 已删除。
