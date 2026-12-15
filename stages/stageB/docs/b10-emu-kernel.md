# B10-K：`emu` 内核变体与 depmod 模块树（devtools `vivian-qemu` 后端的内核侧）

本文对应 `docs/b9-devtools-backend.md` §7 工作清单的第 **2** 项（`emu` 内核变体）与第 **3** 项（depmod 模块树 + 导出）。

范围：主线 6.12.58 的**第三个**构建变体 `emu`（`6.12.58-stageb-emu`）、针对它编出的洁净室驱动、以及 devtools 按路径引用的导出目录 `out/export/emu/`。**`base` 与 `debug` 两个变体一行没改**，它们的 Image、`stageb.fragment`、`debug.fragment`、`config.expect`、`modules.keep` 都是原样；P3 / B6 / B8 的冻结结果不受影响（理由见 §2.4）。

标记：【确认】= 有本次运行的日志作依据（路径在同一行）；【推断】= 判断。路径相对 `S = WORK/stageb-qemu`。

---

## 0. 速览

| 项 | 值 |
|---|---|
| 版本串（`kernelrelease` / vermagic 前缀） | `6.12.58-stageb-emu` |
| vermagic | `6.12.58-stageb-emu SMP preempt mod_unload modversions aarch64` |
| Image | 22 731 264 B，sha256 `ad8087b878e999eb…`（base 20 726 272 B） |
| 相对 `base` 的配置差异 | **新增 67 项、改值 4 项、取消 1 项**（§2.3 全表） |
| 断言条数 | emu 418 条（base 344 条）全部生效【确认】`logs/b10-k-kernel-all.log` |
| 内核自带模块 | 7 个：`zsmalloc` `zram` `lz4_compress` `virtio_blk` `virtio_console` `rpmsg_ns` `virtio_rpmsg_bus` |
| 洁净室模块 | 14 个 `psl_*.ko`（13 个构建目标，`psl_litequeue` 另出 `psl_vivian_testctl.ko`） |
| 导出目录 | `out/export/emu/`（§3），26 MB |
| QEMU 验证 | 两次运行 verdict=**PASS**：16/16 与 13/13 模块加载，协处理器节点全部出现，9p / virtio-net / DRM / zram / fbcon 逐项核对（§6） |
| 构建命令 | `scripts/b10k-build.sh all`（§4） |
| 不在差分矩阵里 | `emu` 是**开发用变体，不作差分证据**（b9 §3.3） |

---

## 1. 为什么配置 a 托不起 devtools 客体

`docs/b9-devtools-backend.md` §3.1 给了三条各自独立就足够的理由，这里照抄结论（本文没有重做这部分论证）：

1. **技术**：原厂 GKI config 里 `9P_FS`、`NET_9P_VIRTIO`、`VIRTIO_NET` 全是 not set（b9 §3 的对照表）→ `/mnt/host` 挂不上、客体里没有网卡 → `psl` 的 SSH 闭环（`-netdev user,hostfwd=tcp::<port>-:22`）整条断掉。想补只能走 ACK 自编模块，而 `9pnet` 的导出符号是受保护的（未签名模块被拒：`exports protected symbol p9_client_cb`，`docs/p0-stock-boot.md:205`），风险高且未验证。
2. **运行方式**：原厂模块在 `/fwfs`（原厂 `vendor_dlkm` / `system_dlkm`）并且需要两个桩模块，而 `psl emu` 的容器挂载表是写死的 4 条，没有字段能把 `/fwfs` 挂进去（b9 §1.2、§2.3）。
3. **政策**：devtools 明文规定模拟器"只用开源组件……不含任何原厂文件"（`devtools/DESIGN.md:13`），配置 a 与此直接矛盾。

配置 c（原厂 Image + 洁净室驱动）同样出局：内核仍是原厂 Image，上面第 1、3 条照样成立（b9 §3.2）。

所以路线是 **配置 b 的新变体**：主线内核 + 洁净室驱动。而 `base` 变体今天也跑不起客体——`stageb.fragment` 刻意把 9p、netdevices、DRM 等整片 `[trim]` 掉，`modules.keep` 以外的 `=m` 又被 `prune_modules` 全部关掉，所以连 `zram` 都没有。

---

## 2. `emu` 变体

### 2.1 实现方式（不动 `base`）

`kernel/` 与 `drivers/` 已经随 2026-12-11 的瘦身归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`）并从本地删除。本任务**只读**地把它们取回来，不碰任何 git 状态：

```
git -C ~/Documents/GitHub/pico-space-linux.nosync archive 56c4bbf \
    stages/stageB/kernel stages/stageB/drivers | tar -x -C S/out/export/src --strip-components=2
```

- 落点 `out/export/src/{kernel,drivers}/`：**那是 `56c4bbf` 的只读还原**（目录里有 `README-restore.txt` 写明这一点），不是在用的阶段 B 源码；`scripts/clean.sh` 的 KEEP 清单保它不被删（§5）。
- `scripts/b10k-build.sh prepare` 把还原出来的两棵树**复制**到 `out/b10k/{kdir,ddir}/`，只对副本做改动（还原树本身始终不被写）。改动是一组字面替换（下表，共 14 处），每处都要求"恰好匹配一次"，否则 `prepare` 直接报错退出：
  | 文件 | 改动 | 为什么 |
  |---|---|---|
  | `in-container-build.sh` | 变体白名单加 `emu` | 原来只接受 `base|debug` |
  | | `KDIR` / `OUT` 改成可用环境变量覆盖 | 脚本不在 `S/kernel` 了，产物也要进 `out/b10k` |
  | | `fragments()` 为 `emu` 追加 `emu.fragment` | 合并顺序最后一位 |
  | | `prune_modules` 的保留表加上 `modules.keep.emu` | `base` 的 `modules.keep` 不能动，否则 `base` 会多出 `zram` 等模块 |
  | | 两处 `check_config` 调用把 `emu.fragment` 放在**最后** | 它要能覆盖 `stageb.fragment` **和** `config.expect`（`LOCALVERSION`、`DEVTMPFS`、`VIRTIO_PCI_LIB`…） |
  | | `export_artefacts` 多导出 `modules.builtin` / `.modinfo` / `modules.order` | devtools 的 `module_closure()` 要读 `modules.builtin` 才能容忍"已内建"的模块；`depmod` 缺了会告警 |
  | `build-ext-module.sh` | 变体白名单加 `emu`、`OUT_ROOT`/容器内脚本路径可覆盖、`env.sh` 位置可覆盖 | 同上 |
  | `drivers/build.sh` | `EMU=1` → `VARIANT=emu`、`OUTNAME=mainline-emu`；内核脚本目录可覆盖 | 驱动必须针对 `emu` 的 vermagic / CRC 重编 |

- 活动树里保留的文件（不只是还原物）：
  - `scripts/b10k-emu.fragment` —— 配置片段**本体**，每一行都被断言；
  - `scripts/b10k-modules.keep.emu` —— `emu` 额外允许保留为 `=m` 的符号；
  - `scripts/b10k-build.sh` —— 还原 / 打补丁 / 构建 / 装树 / 校验；
  - `scripts/b10k-run-emu.sh` + `scripts/b10k-payload-extra.sh` —— QEMU 验证运行（§6）。

### 2.2 必须加的 CONFIG，以及每一条的理由

下表是 `scripts/b10k-emu.fragment` 的**内容**（注释里写着同样的理由）。"验证"列说明这一条是怎么确认必要的，而不是照抄 b9 的清单。

#### (1) SSH：`-netdev user,hostfwd` + `-device virtio-net-pci`

| CONFIG | 理由 | 验证 |
|---|---|---|
| `NETDEVICES=y` | `stageb.fragment:380` 把整个子系统 `[trim]` 掉了，客体里连一块网卡都注册不了 | `devtools/psl/emu.py:1060-1061` 固定加这两个参数；§6 实测 `eth0` 出现并 ping 通 10.0.2.2 |
| `VIRTIO_NET=y` | 同上（`stageb.fragment:193`） | 同上 |

#### (2) 宿主共享 `/mnt/host`：`-virtfs local,mount_tag=pslshare`

| CONFIG | 理由 | 验证 |
|---|---|---|
| `NETWORK_FILESYSTEMS=y` | `9P_FS` 的上级开关，base 里 `[trim]`（`stageb.fragment:384`） | stage A 测试内核三项全 `=y`（`stageA/out/test-kernel/config`），那是唯一跑通过的参照；§6 实测挂载成功并能读写 |
| `NET_9P=y` | 9p 协议栈，base not set（`stageb.fragment:383`） | 同上 |
| `NET_9P_VIRTIO=y` | `trans=virtio` 传输 | 同上 |
| `9P_FS=y` | 文件系统本体 | 同上 |

#### (3) virtio PCI 传输内建

| CONFIG | 理由 | 验证 |
|---|---|---|
| `VIRTIO_PCI=y`（base `=m`） | 根盘和网卡都是 **PCI** virtio 设备（`virtio-blk-pci`、`virtio-net-pci`，`emu.py:1058`、`:1061`），而伪 vendor_boot ramdisk 里只有 `virtio_blk`、`zram`、`zsmalloc`（`emu.py:101`），没有任何东西能先把传输层模块装上 | §6 实测：根本没有 `virtio_pci.ko`，`virtio-gpu-pci` / `virtio-net-pci` / `virtio-keyboard-pci` 全部正常枚举 |
| `VIRTIO_PCI_LIB=y`、`VIRTIO_PCI_LIB_LEGACY=y` | 被 `VIRTIO_PCI` select，只是断言（`config.expect` 里写的是 `=m`，所以必须在本片段覆盖） | 构建期断言 |
| `VIRTIO_BLK=m`（不变） | **故意保持模块**：这正是 psl 放进伪 vendor_boot ramdisk 的那个模块 | `emu.py:101` |

#### (4) zram 交换

| CONFIG | 理由 | 验证 |
|---|---|---|
| `ZRAM=m`、`ZSMALLOC=m` | 客体的 `psl-zram.service`；而且 `psl emu` 强制要求模块树里有这两个（`emu.py:101`、`module_closure()`） | base 实测 `# CONFIG_ZRAM is not set`（`modules.keep` 之外的 `=m` 被 `prune_modules` 全关）；§6 实测 `insmod` 成功、`/dev/zram0` 出现、`mkswap`+`swapon` 成功 |
| `ZRAM_BACKEND_LZ4=y`、`ZRAM_DEF_COMP_LZ4=y` | 与 stage A 测试内核一致（`ZRAM_DEF_COMP="lz4"`）；客体的 `zram-swap` 脚本往 `comp_algorithm` 写 `lz4`，写不进去才退回默认 | `stageA/out/test-kernel/config:2066`、`:2072`；`stageA/rootfs/overlay/usr/lib/psl/zram-swap:38` |
| （`modules.keep.emu`：`ZRAM`、`ZSMALLOC`、`LZ4_COMPRESS`） | `prune_modules` 默认会把它们关掉；`LZ4_COMPRESS` 是 `ZRAM_BACKEND_LZ4` select 出来的 `=m`，不列进保留表构建就会直接失败 | 构建日志里 7 个 `=m` |

#### (5) `/dev`：devtmpfs

| CONFIG | 理由 | 验证 |
|---|---|---|
| `DEVTMPFS=y`、`DEVTMPFS_MOUNT=y` | **不是客体的硬要求**：stage A 测试内核**没有** devtmpfs（它刻意模仿原厂 GKI），客体用 busybox `mdev -d -s`（`psl-devnodes.service`）建节点，今天就是这么跑通的。打开它是因为这是我们自己的内核，而 stage A 已经量过它的收益：设备单元从 5 个 active 变成 53 个（`stageA/README.md:462-466`），并且阶段 B 的 O-1 那个"sysfs 里有、`/dev` 里还没有"的 44–72 ms 窗口（`docs/p3-fixes.md` §6）直接消失。PSL initramfs 对两种内核都有分支（`stageA/initramfs/src/hooks/psl_devfs:8-12`：有 devtmpfs 就挂，没有就 tmpfs + mdev），rootfs 里的 PSL 单元也都不依赖设备单元，所以两种都能跑 | §6 实测：`/proc/filesystems` 有 `devtmpfs`，手工 `mount -t devtmpfs` 成功、里面有 `console` 等节点。注意阶段 B 自己的 initramfs **仍然**走 tmpfs+mdev（`initramfs/init:67-68` 明写"有 devtmpfs 的内核上一样能用"），所以"客体里由 devtmpfs 建协处理器节点"这件事**没有**在 Arch 客体里实测过（§7） |

#### (6) 显示：virtio-gpu（整条链要落在"屏幕上有画面"）

选项表取自**合成器会话的测试内核** `compositor/kernel/compositor.fragment`（只读参照，那是合成器唯一跑起来过的内核），包括它刻意关掉的两项。

| CONFIG | 理由 | 验证 |
|---|---|---|
| `DRM=y` | base 把 DRM 整片 `[trim]`（`stageb.fragment:370`） | 合成器片段第 1 条；§6 实测 `/dev/dri/card0` + `/sys/class/drm` 出现 |
| `DRM_VIRTIO_GPU=y`、`DRM_VIRTIO_GPU_KMS=y` | QEMU 里代替原厂 `msm_drm` 的显卡驱动与它的 KMS 部分 | 同上；§6 实测 connector `card0-Virtual-1` status=connected、有 modes |
| `VIRTIO_DMA_SHARED_BUFFER=y` | 由 `DRM_VIRTIO_GPU` select，本片段只做断言（协调方点名要求的三项之一） | 构建期断言 |
| `VIRTIO_INPUT=y`、`INPUT_EVDEV=y` | 给合成器一个有真实输入设备的 seat；`psl emu` 自己今天不加输入设备，后端 `qemu_args` 可以加 `-device virtio-keyboard-pci` / `virtio-tablet-pci` | §6 的运行里加了 `virtio-keyboard-pci`，`/sys/class/input` 里出现 `input0`/`event0` |
| `I2C=y` | **不是我们想要的**，是 `DRM` 的 `select I2C`（DDC/EDID 辅助代码）；`stageb.fragment` 把 I2C 关掉了，所以必须跟着回来 | 不加这条，构建期断言会直接失败 |
| `DRM_FBDEV_EMULATION=y`、`FB=y`、`FB_DEVICE=y`、`VT=y`、`VT_CONSOLE=y`、`FRAMEBUFFER_CONSOLE=y` | **这是 `emu` 唯一一处故意与合成器测试内核不同的地方**（那边把这两项写成"必须是 not set"的构建期断言，理由是"原厂没有 fbdev 仿真和帧缓冲控制台；这里也不要（合成器必须能在没有它们时拿到 DRM master）"）。但它们关着的时候，virtio-gpu 的 scanout 在合成器出现之前一直是黑的——并行会话实测：`[drm] Initialized virtio_gpu … 1 scanout` 正常，HMP `screendump` 却是一张空白帧，于是"屏幕上到底有没有东西"在客体装好合成器之前根本没法回答。只开 `DRM_FBDEV_EMULATION` 也只能点亮一块被清零的 framebuffer；要让内核日志出现在屏幕上必须有 fbcon，而 fbcon 依赖 `VT`。对 Wayland 合成器没有影响：真正的 DRM master 出现时，DRM 的 fbdev client 会把设备交出去（所有桌面发行版都是这个组合）。代价：`/dev/tty*` 存在，客体里的 systemd 会多起一个 `getty@tty1`（屏幕上一个登录提示，stage A 的那些 getty 覆盖单元不涉及它）。要回到"原厂形状"的话，内核命令行（后端的 `cmdline_extra`）加 `fbcon=map:9` 或 `nomodeset` 即可 | §6 实测：`/dev/fb0` = `virtio_gpudrmfb` 1280x800 32bpp、`vtcon1=frame buffer device(bound=1)`、framebuffer 前 1 MiB 有 **64 015** 个非零字节 → **屏幕上确实画了东西**；配合 `console=tty0` 内核日志就出现在 virtio-gpu 上 |
| `# FB_EFI is not set`、`# FB_MODE_HELPERS is not set` | `FB=y` 把 defconfig 的这两行一起放了出来：EFI framebuffer 在 `-kernel` 启动下没有 GOP、是死代码；fbdev mode helpers 已废弃 | 构建期断言 |
| （`FONT_8x8=y`、`FONT_8x16=y`、`LOGO*`、`DUMMY_CONSOLE*`、`CONSOLE_TRANSLATIONS`） | `FRAMEBUFFER_CONSOLE` 打开后 `default y if !FONTS` 的字体和控制台配套项跟着出现，并取代了 base 的 `FONT_AUTOSELECT`；fbcon 在这个分辨率下用 8x16。没有另行干预 | §2.3 |

另外**一条也要告诉 devtools**：psl 的 `BASE_CMDLINE` 只有 `console=ttyAMA0`（`emu.py:119`），内核 printk 只会去串口。要让启动信息出现在 virtio-gpu 上（也就是让 `screendump` 有内容），后端要在 `cmdline_extra` 里加 **`console=tty0`**（放在 `console=ttyAMA0` 之前，这样 `/dev/console` 仍然是串口，日志照样进 psl 的串口日志）。本任务的验证运行就是这么做的。

**没有采用 `compositor/kernel/patches/0001-virtio-gpu-psl-test-hmd-output.patch`**，理由见 §2.5。

#### (7)(8) 把"重新打开子系统"带回来的东西重新关掉

这是本任务最花时间、b9 的清单里**没有**的一块。`make defconfig` 会把 arm64 的整份驱动清单写进 `.config`；某个子系统被 `gki-like/stageb.fragment` 关掉之后，那些行并没有被删除，只是不可见。于是本片段把子系统重新打开时，它们**全部复活**——而 `prune_modules` 只关 `=m`，`=y` 的留在 Image 里，被 select 强制过的 bool 即使 selector 消失也会"粘住"。第一轮实测：相对 `base` 多出 **241** 项，其中包括整套 `NET_VENDOR_*` / e1000 / igb / hns3 / sky2 / macb / smsc911x、完整的 PHY + MDIO 栈、NFSv3/v4 + SUNRPC + ROOT_NFS、以及一堆 I2C PMIC / GPIO expander / RTC / 时钟发生器驱动。

因此片段里有两组"关"的条目（每条都被断言，下次重建长不回来）：

| 关掉的 | 为什么会出现 | 为什么不要 |
|---|---|---|
| `ETHERNET`、`TUN`、`PHYLIB`、`MDIO_DEVICE`、`MDIO_BUS` | `NETDEVICES=y` 的连带 | 这里没有任何物理网卡、PHY 或 MDIO 总线；`NETDEVICES` 只是为了 virtio-net |
| `NFS_FS` | `NETWORK_FILESYSTEMS=y` 的连带 | 只要 9p |
| `I2C_DESIGNWARE_PLATFORM`、`I2C_RK3X`、`I2C_MUX`、`I2C_SLAVE`、`MULTIPLEXER`、`I2C_DESIGNWARE_CORE`、`GPIO_{PCA953X,MAX732X,MAX77620,TPS65219}`、`MFD_{AXP20X_I2C,BD9571MWV,MAX77620,MT6360,RK8XX_I2C,SEC_CORE,TPS65219,ROHM_BD718XX}`、`PINCTRL_MAX77620`、`COMMON_CLK_{CS2000_CP,RK808,RS9_PCIE,S2MPS11,VC3,VC5}`、`RTC_DRV_{DS3232,MAX77686,S5M}`、16 个 `REGULATOR_*` | `I2C=y`（DRM 的 select）的连带 | QEMU virt 上没有 I2C 控制器，更没有这些芯片。`REGULATOR` 本体**保持 `=y`**（和 base 一样，`REGULATOR_FIXED_VOLTAGE` / `_GPIO` 来自 defconfig），只关 I2C PMIC 驱动——否则 emu 会比 base **少**东西 |
| `DRM_NOUVEAU`、`DRM_LIMA`、`DRM_PANFROST`、`DRM_PANTHOR`、`DRM_NWL_MIPI_DSI` | `DRM=y` 的连带，而且它们的 select 会"粘住"：nouveau → `FW_CACHE=y`、lima/panfrost/panthor → `PM_DEVFREQ=y`、NWL DSI → `MULTIPLEXER=y`，这三项都是 `stageb.fragment` 断言为关的 | 同理；留着就会悄悄改掉 base 断言过的开关 |

效果：差异从 241 项压到 **41 项新增 + 4 项改值 + 0 项取消**（§2.3），也就是"base 加上 §2.2 真正要的东西，别的一点没变"。

#### (9) 一条照着"已跑通的客体内核"补的

| CONFIG | 理由 |
|---|---|
| `IPV6=y` | stage A 的 rootfs（唯一跑通过的那套）跑的是 OpenSSH + systemd，它们的内核有 IPv6。没有 AF_INET6 时 sshd 只会打一行 `Bind to port 22 on :: failed` 然后继续用 IPv4 监听，**不致命**；但 SSH 正是这个后端存在的唯一理由，为省 300 KB 去赌不值 |

**明确没有加**（stage A 内核有、但在 `psl emu` 里到不了）：

| 没加 | 为什么 | 后果 |
|---|---|---|
| `MD` / `BLK_DEV_DM` / `DM_VERITY` / `EROFS_FS` / `OVERLAY_FS` | 只读根那条路：`psl emu` 固定 `psl.root=label:pslroot` 指向 ext4 的 rw qcow2（`emu.py:119`），`hooks/psl_root` 走 rw 分支，`hooks/etc_overlay` 根本到不了 | `emu` 变体**跑不了** dm-verity 只读根 / `/etc` overlay 的场景；那是 stage A 和真机的事 |
| `NETFILTER` / `BRIDGE` | user-mode 网络的 NAT 在宿主侧做 | 客体里不能做包过滤 |
| `VIRTIO_MMIO`、`HW_RANDOM_VIRTIO` | `psl emu` 只建 PCI virtio 设备，也没有 virtio-rng | 若后端以后加 `-device virtio-rng-pci`，要补 `HW_RANDOM_VIRTIO` |
| `FUSE_FS`、`NLS_UTF8`、`VFAT_FS` | 客体里没有东西挂 fuse 或 FAT/ISO | — |
| `FB`、`FRAMEBUFFER_CONSOLE`、`VT` | 见 (6) | 没有 `/dev/fb0`、没有文本控制台 |
| `FHANDLE`、`USER_NS`、`PID_NS`、`TMPFS_XATTR`、`SYSVIPC`、`CGROUP_PIDS`、`CGROUP_DEVICE` | b9 §3.3 说"可选"，实测**不需要**：stage A 测试内核这些全是 not set，客体今天就在上面跑 systemd 到 multi-user | 与 stage A 现状一致 |

systemd / pacman 需要的 cgroup / namespace / 文件系统选项**本来就在**（逐项对过 `stageA/out/test-kernel/config`）：`CGROUPS`、`MEMCG`、`BLK_CGROUP`、`CGROUP_{SCHED,FREEZER,BPF}`、`NAMESPACES`、`UTS_NS`、`IPC_NS`、`NET_NS`、`SIGNALFD`、`TIMERFD`、`EPOLL`、`EVENTFD`、`INOTIFY_USER`、`FANOTIFY`、`SECCOMP(_FILTER)`、`EXT4_FS`、`TMPFS`、`CONFIGFS_FS`、`PROC_FS`、`SYSFS`、`UNIX98_PTYS`、`SWAP`、`BINFMT_{ELF,SCRIPT,MISC}`、`KEYS`、`AUDIT`、`PSI`、`BLK_DEV_LOOP` 全部 base 已有且与 stage A 同值，所以本片段一条都不用加。

### 2.3 相对 `base` 的完整配置差异

两份 `.config` 都是用同一棵源码树、同一条流程现生成的（`config` 模式，不构建）：`out/b10k/kernel/{base,emu}/config.candidate`【确认】`logs/b10-k-kernel-config.log`。

**改值 4 项**：`LOCALVERSION "-stageb"→"-stageb-emu"`；`VIRTIO_PCI`、`VIRTIO_PCI_LIB`、`VIRTIO_PCI_LIB_LEGACY` 由 `m→y`。
**取消 1 项**：`FONT_AUTOSELECT`（被 `FRAMEBUFFER_CONSOLE` 带出来的 `FONT_8x8` / `FONT_8x16` 取代，见 §2.2(6)）。
**新增 67 项**——`emu.fragment` 里点名要的 **22** 项（按 §2.2 的分组）：

```
(1) NETDEVICES=y  VIRTIO_NET=y
(2) NETWORK_FILESYSTEMS=y  NET_9P=y  NET_9P_VIRTIO=y  9P_FS=y
(3) VIRTIO_PCI=y  VIRTIO_PCI_LIB=y  VIRTIO_PCI_LIB_LEGACY=y          （VIRTIO_BLK 仍为 =m）
(4) ZRAM=m  ZSMALLOC=m  ZRAM_BACKEND_LZ4=y  ZRAM_DEF_COMP_LZ4=y
(5) DEVTMPFS=y  DEVTMPFS_MOUNT=y
(6) DRM=y  DRM_VIRTIO_GPU=y  DRM_VIRTIO_GPU_KMS=y  VIRTIO_DMA_SHARED_BUFFER=y
    VIRTIO_INPUT=y  INPUT_EVDEV=y（base 已有，只是断言）  I2C=y
    DRM_FBDEV_EMULATION=y  FB=y  FB_DEVICE=y  VT=y  VT_CONSOLE=y  FRAMEBUFFER_CONSOLE=y
(9) IPV6=y
    LOCALVERSION="-stageb-emu"
```

剩下 **45** 项全部是 Kconfig 的 select / `default y` 派生，没有单独要求过：

```
DRM_BRIDGE DRM_GEM_SHMEM_HELPER DRM_KMS_HELPER DRM_PANEL DRM_PANEL_BRIDGE
DRM_PANEL_ORIENTATION_QUIRKS DRM_FBDEV_OVERALLOC=100 HDMI VIDEO
FB_CORE FB_NOTIFY FB_DEVICE FB_DEFERRED_IO FB_SYSMEM_FOPS FB_SYSMEM_HELPERS
FB_SYSMEM_HELPERS_DEFERRED FB_SYS_{COPYAREA,FILLRECT,IMAGEBLIT}
FRAMEBUFFER_CONSOLE_DETECT_PRIMARY FONT_8x8 FONT_8x16 LOGO LOGO_LINUX_CLUT224
VT_CONSOLE_SLEEP VT_HW_CONSOLE_BINDING CONSOLE_TRANSLATIONS
DUMMY_CONSOLE DUMMY_CONSOLE_{COLUMNS=80,ROWS=25}
I2C_BOARDINFO I2C_HELPER_AUTO RTC_I2C_AND_SPI
NETFS_SUPPORT NET_CORE NET_9P_FD NET_FAILOVER
LZ4_COMPRESS=m ZRAM_DEF_COMP="lz4" ZSMALLOC_CHAIN_SIZE=8
```

（`RTC_I2C_AND_SPI` 是 `def_bool y if I2C` 的无 prompt 符号，关不掉；`NET_9P_FD` 是 9p 的另一个传输，`NET_9P` 打开后默认就有；`LZ4_COMPRESS=m` 是 `ZRAM_BACKEND_LZ4` select 出来的，所以必须进 `modules.keep.emu`。）

### 2.4 为什么 `base` / `debug` 和冻结结果不会变

1. `emu.fragment` / `modules.keep.emu` 只在 `VARIANT=emu` 时参与合并与断言（`fragments()`、`prune_modules`、`check_config` 三处都带 `[ "$VARIANT" != emu ]` 判断），`base` / `debug` 的输入文件一个字节没改。
2. 产物按变体分目录（`out-emu` / `out/b10k/kernel/emu`），`base` / `debug` 的 docker volume 目录和 `out/kernel/{base,debug}` 都没被写过。
3. 本任务**重新生成**了一份 base 的 `.config`（只为做 §2.3 的对照），用的是 `config` 模式，写在 `out/b10k/kernel/base/config.candidate`，没有触碰 `out/kernel/`；它的 344 条断言全部生效，与 `docs/p2-kernel-build.md` §3.1 记的 343+1 条一致【确认】`logs/b10-k-kernel-config.log`。
   注意 `out/kernel/{base,debug}` 在本任务开始时**本来就不存在**（瘦身时被删了，`scripts/clean.sh outputs` 也会删），所以本任务连"可能覆盖"的机会都没有；`emu` 的产物全部在 `out/b10k/` 和 `out/export/` 下。
4. 版本串不同（`-stageb-emu`），vermagic 与 CRC 自然分开，两套模块树互不兼容——这也是 b9 §8 约定好的。

### 2.5 合成器会话的那个补丁：没有采用

`compositor/kernel/patches/0001-virtio-gpu-psl-test-hmd-output.patch`（4.2 KB，改 `virtgpu_display.c` / `virtgpu_drv.h` / `virtgpu_vq.c`）做的事是：加两个模块参数 `virtio_gpu.psl_hmd=N` / `psl_non_desktop=1`，让第 N 个 virtio-gpu 输出带上 PICO Space Pro 头显的两组时序（4160x2176@90、3552x3840@72）并被标成 **non-desktop**，这样 Wayland 合成器会把它当作可 DRM-lease 的头显而不是桌面输出。

**跳过，理由**：

1. 它与"屏幕上出现画面"无关。出画面需要的是 `/dev/dri/cardN` + 一个 connected 的 connector，§6 已经实测到了；补丁只影响 connector 报出来的**模式列表和 non-desktop 标志**，是给头显/OpenXR 配置做实验用的（补丁注释自己写着 "PSL test only … Never meant for a device kernel"）。
2. 它破坏阶段 B 内核的一条硬规矩：**源码树不打补丁**（`docs/p2-kernel-build.md` §2："源码树不打补丁。唯一的'改动'是把顶层 Kconfig 换成主线 Kconfig + `kernel/Kconfig.stageb`"）。`emu` 变体的 Image 现在仍然可以只用"已验签的主线 tarball + 片段"复现；打了补丁就不行了，而 `emu` 的用途之一恰恰是给 devtools 一个可追溯的内核。
3. 两边的用途不同：合成器会话要的是"假装有头显"，devtools 后端要的是"客体里有真正的协处理器节点 + 一块能出画面的显卡"。头显时序属于前者。

**替代方案**（留给需要的人）：要在模拟器里验证头显/leasing 行为，就用合成器会话自己那个带补丁的测试内核；如果确实要在 `emu` 上做，建议再加一个 `emu-hmd` 变体（同样的片段 + 这个补丁）而不是改 `emu`——这样 `emu` 的"无补丁"性质和 devtools 引用的那份导出都不受影响。本文作者没有做这件事，因为今天没有需求驱动它。

---

## 3. 导出目录与契约

### 3.1 布局（按 devtools 会话给的约定）

```
S/out/export/emu/
├── kernelrelease                     6.12.58-stageb-emu（一行）
├── Image                             22 731 264 B（22 MB）
├── config-6.12.58-stageb-emu         构建用的 .config（溯源）
├── EXPORT-INFO.txt                   版本串、构建时间、image_sha256、模块个数
├── modules.list                      协处理器栈默认加载顺序（9 个模块名）
├── modules-b8.list                   + B8 传感器 / 时间同步（12 个）
├── modules-hdma.list                 + B6 HDMA（12 个）
├── SHA256SUMS                        上面所有文件 + 模块树里每个文件
└── lib/modules/6.12.58-stageb-emu/
    ├── kernel/                       7 个内核自带模块（zram、zsmalloc、virtio_blk…）
    ├── extra/                        14 个 psl_*.ko（洁净室驱动）
    ├── modules.dep / .alias / .symbols / .devname / .builtin(.modinfo) / .order / *.bin
    └── System.map                    depmod 用（也留着做符号解析）
```

- **与本任务原始要求的差别**：原始要求写的是 `out/export/boot/Image` + `out/export/lib/modules/<版本>/`。按 devtools 会话后来给的约定改成了上面的 `out/export/emu/...`（`kernelrelease`、`Image`、`lib/modules/<版本>/`、`modules.list`、`SHA256SUMS` 全部齐备），`out/export/boot/` **不存在**。
- `modules.list` 用的是**模块名**（一行一个，依赖在前），不是容器路径，因为 devtools 侧要用 `modprobe -d <dir> -S <版本> <名字>` 或按 `lib/modules/<版本>/{kernel,extra}/<名字>.ko` 解析；文件头三行把这两种用法都写了。阶段 B 自己那份带容器路径的清单仍在 `out/b10k/drivers/mainline/emu/modules*.list`（`build-initramfs.sh -m` 格式）。

### 3.2 后端 JSON 怎么填

```json
"kernel":         "stageb-qemu/out/export/emu/Image",
"kernel_modules": "stageb-qemu/out/export/emu/lib/modules/6.12.58-stageb-emu",
"vendor_modules": []
```

- `kernel` 是相对 `WORK` 的路径（`emu.py:424 _work_path()`：非绝对路径按 `C.WORK` 解析）。
- **`SHA256SUMS` 的格式**：psl 在 `kernel` 的**同目录**找 `SHA256SUMS`，按"行尾文件名以 `Image` 结尾"取记录值，再和现算的 sha256 比（`emu.py:657`、`:662-683`，`common.py:233-242 recorded_sha256()`）。所以格式就是 `sha256sum`/`shasum -a 256` 的标准两列输出，`<64 位小写十六进制><两个空格><路径>`，路径相对 `out/export/emu/`。本导出里只有一行以 `Image` 结尾，不会误匹配。记录值与现算值不一致时 psl 会判定"正在重建"并拒绝启动，所以**改了 Image 一定要重新生成 SHA256SUMS**（`b10k-build.sh modtree` 一起做）。
- `kernel_modules` 必须是 `lib/modules/<版本>` 且目录下有 `modules.dep`（`emu.py:828`）。psl 用它生成伪 vendor_boot ramdisk：`module_closure()` 解析 `modules.dep`，按名字找模块并带上全部依赖，**压缩的模块直接报错**（"initramfs 的 busybox insmod 只认 .ko"，`emu.py:849`），然后 `vendor_ramdisk_entries()` 把它们**平铺**成 `/lib/modules/<basename>.ko` + `modules.load` + `modules.dep`——所以**同名模块会直接 die**（`emu.py:875`）。两条都在 §4.3 校验过。
- `VENDOR_MODULES = ("virtio_blk", "zram", "zsmalloc")` 是 psl 写死的（`emu.py:101`），依赖自动带上（`zram` → `zsmalloc` + `lz4_compress`），所以后端的 `vendor_modules` 可以留空。
- 洁净室模块**不**进伪 vendor_boot ramdisk：它们在根文件系统挂上之后由客体单元（b9 §4.5 的 `psl-copro-vivian.service`）按 `modules.list` 的顺序 `modprobe`。
- 版本串契约：`6.12.58-stageb-emu`。它和 `base`（`6.12.58-stageb`）**不兼容**，模块树不能混用；`emu` 的 Image 只能配 `out/export/emu/lib/modules/6.12.58-stageb-emu`。

### 3.3 一个要提醒 devtools 的坑：`virtio_rpmsg_bus`

模块树里有两个实现同一件事的模块：内核自带的 `virtio_rpmsg_bus.ko`（`RPMSG_VIRTIO=m`，和 base 一样）和我们的 `psl_virtio_rpmsg_bus.ko`。阶段 B 自己的 initramfs 里没有 udev，按清单显式 `insmod`，所以不会撞；**客体里有 udev**，它可能按 modalias 自动把内核自带的那个先装上，抢在 `psl_virtio_rpmsg_bus` 之前绑定 rpmsg virtio 设备。建议客体包里放一行 `blacklist virtio_rpmsg_bus`（或 `install virtio_rpmsg_bus /bin/false`）。本任务没有在客体里实测这个竞争（§7）。

---

## 4. 怎么重建（精确命令）

（2026-12-15 注：M5.8 起 `scripts/b10k-build.sh` 默认在 Builder VM 里构建，不用 Docker，命令见 [m58-builder-kernels.md](m58-builder-kernels.md)；日常用 `tools/workspace.py psl build system`，里面的 `stageb-kernel-emu` 一步就是它。下面是原来的 Docker 做法，要 `PSL_BUILD_BACKEND=docker`。`scripts/b10k-run-emu.sh` 经 `stock/bringup/lib.sh`，要 `PSL_STAGEB_RUNNER=docker`。）

全部在 `S` 目录下运行，并且先 `export DOCKER_CONFIG=...`（见 README §2.1 的约定）。

```
# 一条命令：还原 → 打补丁 → 内核 → 驱动 → 模块树 + 导出 → 校验
JOBS=3 scripts/b10k-build.sh all

# 或者分步（每步都可单独重跑）
JOBS=3 scripts/b10k-build.sh restore    # git archive 56c4bbf -> out/export/src/{kernel,drivers}（只读还原）
JOBS=3 scripts/b10k-build.sh prepare    # -> out/b10k/{kdir,ddir}（打上 §2.1 的改动）
JOBS=3 scripts/b10k-build.sh config     # 只生成并断言 .config -> out/b10k/kernel/emu/config.candidate
JOBS=3 scripts/b10k-build.sh kernel     # 构建（FORCE=1 强制重建）-> out/b10k/kernel/emu/
JOBS=3 scripts/b10k-build.sh drivers    # EMU=1 TSYNC=1 HDMA=1 drivers/build.sh mainline
JOBS=3 scripts/b10k-build.sh modtree    # 装树 + depmod + 导出 Image/SHA256SUMS -> out/export/emu/
JOBS=3 scripts/b10k-build.sh verify     # 模块树校验 -> logs/b10-k-verify.log
```

验证运行（§6）：

```
JOBS=3 scripts/b10k-run-emu.sh --set b8 --wait 25 --log b10-k-run-b8     # 12 个洁净室模块 + B8
JOBS=3 scripts/b10k-run-emu.sh --wait 15 --log b10-k-run-default         # 默认 9 个
JOBS=3 scripts/b10k-run-emu.sh --set hdma                                # + B6 HDMA
B10K_NET=user B10K_9P=1 scripts/b10k-run-emu.sh --set b8                 # 等 devtools 的 QEMU 镜像
```

`b10k-run-emu.sh` 复用 `stock/bringup/lib.sh`（所以 `--icount`、`--topo`、`--expect`、`--dry-run` 等选项都在），
但**不改** `run-mainline.sh`：后者只认 `base` / `debug`，原样保留。

- docker volume `psl-stageb-kbuild` 不存在时自动创建（本任务重建过它；它是阶段 B 自己的卷）。容器名统一 `psl-stageb-emuk-*`。
- `JOBS` 默认 3（`-j3`，与本会话的并发约定一致）。
- 构建用时与产物见 §5；日志全部以 `logs/b10-k-` 开头。

---

## 5. 构建与导出的实测数字

| 项 | 值 | 证据 |
|---|---|---|
| 内核构建 | 414 s（`-j3`，与别的会话共用 Docker VM），objtree 416 MiB → 裁剪后 16 MiB | `logs/b10-k-kernel-all.log` |
| `Image` | 22 731 264 B（base 20 726 272 B，+10%；多出来的几乎全是 DRM + fbdev + 网络栈） | `out/b10k/kernel/emu/build-info.txt` |
| `image_sha256` | `ad8087b878e999ebf35d3b914248da88db002b995c1c047c718855d718996722` | 同上 |
| 可复现 | 配置定稿前的那一版配置构建了两次（333 s / 342 s），两次 `image_sha256` **逐字节相同**（`7333a99f0b12f4ce…`）；流程里的固定时间戳 / user / host 起作用 | 两次 `build-info.txt`（第二次是为了多导出 `modules.builtin`） |
| 断言 | emu 418 条、base 344 条全部生效 | `logs/b10-k-kernel-{all,config}.log` |
| 构建告警 | 0 条（`grep -cE '(warning\|error):'`） | `logs/b10-k-kernel-all.log` |
| extmod 自检 | `psl_extcheck.ko` 针对裁剪后的 `out-emu` 编译通过，vermagic `6.12.58-stageb-emu SMP preempt mod_unload modversions aarch64` | 同上 |
| 洁净室驱动 | 13 个目标、14 个 `.ko`，全部 `WERROR=1` + `W=1 C=1`（`psl_dw_edma` 按原规则不带 `W=1`）+ `KMI_STRICT=1`（`psl_virtio_rpmsg_bus` 按原规则 report-only），每个模块 0 个"在原厂 GKI 上不可导入"的符号，CRC 自检 14/14 通过 | `logs/b10-k-drivers.log` |
| 导出 | `out/export/emu` 26 MB：`Image` 22 MB + 模块树 4.4 MB（7 + 14 个 `.ko`） | `logs/b10-k-verify.log` |

### 5.1 模块树校验（`b10k-build.sh verify`）

全部结果在 `logs/b10-k-verify.log`：

| 检查 | 结果 |
|---|---|
| 压缩模块 | **0 个**（`*.ko.gz/.xz/.zst` 一个都没有） |
| 同名模块 | **0 对**（psl 的伪 vendor_boot `/lib/modules` 是平铺的，同名会直接 die） |
| `virtio_blk` / `zram` / `zsmalloc` | 都在 `kernel/` 里，`modprobe --show-depends` 解析正确：`zram` → `zsmalloc` + `lz4_compress` + `zram` |
| `virtio_pci` / `virtio_gpu` / `virtio_net` / `9pnet_virtio` | `modprobe` 报 `builtin <名字>`——说明 `modules.builtin(.bin)` 在树里并且生效（devtools 的 `module_closure()` 正是靠这个容忍"已内建"） |
| 14 个 `psl_*` | 全部解析成功，依赖链与 `modules.list` 的顺序一致（例：`psl_copro_als` → pci, mbox, liteipc, literpc, litequeue, copro_sensor, copro_als） |
| vermagic | 21 个模块全部 `6.12.58-stageb-emu SMP preempt mod_unload modversions aarch64` |
| 索引 | `modules.dep` 21 行、`modules.alias` 16 行、`modules.builtin` 180 行 |
| `SHA256SUMS` | 43 行（导出目录里每个文件，含模块树） |

---

## 6. 验证（QEMU + `vivian-ep`，没有 Arch 客体）

用 `scripts/b10k-run-emu.sh`（§2.1）在**冻结的阶段 B QEMU**（docker volume `psl-stageb-qemu`）上跑 `emu` 内核 + 阶段 B 的 busybox initramfs，**模块全部来自导出的模块树** `out/export/emu/lib/modules/6.12.58-stageb-emu/{kernel,extra}`，而不是构建目录。两次运行都 `verdict=PASS`：

| 运行 | 日志 | 模块 | 结果 |
|---|---|---|---|
| `--set b8 --wait 25` | `logs/b10-k-run-b8.log` | 16/16 加载成功（12 个洁净室 + `rpmsg_ns` + `zsmalloc`/`lz4_compress`/`zram`/`virtio_blk`） | PASS，46 s |
| `--set default --wait 15` | `logs/b10-k-run-default.log` | 13/13（默认 9 个 + 4 个） | PASS，29 s |

QEMU 身份：`QEMU emulator version 11.1.4`，二进制 sha256 `3a0b83accf6f9fc0…`，built 2026-12-11T21:57:30Z——也就是并行会话**重新冻结后**的那个模型二进制（`b10-2026-12-11T21:57:30Z`）。`lib.sh` 不比对 `MODEL_VERSION`，只把二进制身份记进日志头，所以没有出现不匹配的报错；本任务按"就用现有二进制"处理。内核命令行：`console=tty0 console=ttyAMA0 earlycon loglevel=8 cma=64M`（`cma=64M` 与阶段 B 的 P3 运行一致，见下）。

### 6.1 协处理器节点（本任务的核心判据）

`--set b8` 的运行里，`/dev` 下出现了全套节点【确认】`logs/b10-k-run-b8.log`：

```
/dev/literpc_ctrl0   244,0      /dev/copro_sensor    10,259
/dev/literpc0        244,1      /dev/copro_ctrl      10,260
/dev/lq              10,258     /dev/copro_tracker   10,261
                                /dev/copro_als       10,262
```

链路里程碑也都走到了：`vivian-ep` 枚举（`0000:00:02.0 id=0x1e93:0x100b`）、endpoint 绑定到驱动、32 个 MSI（MME=5）、auxiliary 子设备、`LiteQueue online` + **`LiteQueue AP instance created`**、`rpmsg host is online`。
`taint=4096`（只有"树外模块"这一位），没有 panic / Oops / WARNING。

> **`cma=64M` 是必需的**：第一次运行用默认 CMA（16 MiB）时出现 `no 16 MiB DMA buffer for the LiteQueue AP instance (CMA too small?)` → `failed to create the AP instance: -12`，LiteQueue 仍然 online 但没有 AP 实例。这**不是** `emu` 的回归：阶段 B 的 P3 运行本来就在命令行里带 `cma=64M`（例 `logs/p3-fix-b-stack.log` 的 `Kernel command line`）。b9 §1.3 的草案 JSON 里 `"cmdline_extra": ["cma=64M"]` 因此是**必填**的，不是可选项。

### 6.2 `emu` 新增能力逐项核对

`scripts/b10k-payload-extra.sh` 在客体里跑，输出都是 `b10k:` 前缀【确认】`logs/b10-k-run-b8.log`：

| 能力 | 结果 |
|---|---|
| devtmpfs | `/proc/filesystems` 有 `devtmpfs`；手工 `mount -t devtmpfs` 成功，里面 **144** 个节点，`console` 是字符设备；**协处理器节点在 devtmpfs 里也都在**：`copro_als copro_ctrl copro_sensor copro_tracker copro_ts dri literpc0 literpc_ctrl0 lq` |
| 9p | `9p` 在 `/proc/filesystems` 里，virtio 传输驱动已注册（`/sys/bus/virtio/drivers/9pnet_virtio` 存在）。**没有挂上宿主共享**：冻结的 QEMU 没有 virtfs（见 6.3） |
| virtio-net | `eth0` 出现，`driver=virtio_net`，`ifconfig` 起来后 `operstate=up carrier=1`，拿到 IPv6 link-local。**没有 ping 通**：冻结的 QEMU 没有 slirp（见 6.3） |
| virtio-gpu / DRM | `[drm] pci: virtio-gpu-pci detected at 0000:00:03.0`、`features: -virgl +edid`、`number of scanouts: 1`、`[drm] Initialized virtio_gpu 0.1.0`；`/dev/dri/card0`（226,0）+ `renderD128`（226,128）；connector `card0-Virtual-1` **status=connected enabled**，26 个模式（1280x800 + 5120x2160…） |
| 屏幕上有东西 | `/dev/fb0` = `virtio_gpudrmfb` 1280x800 32bpp stride 5120；`vtcon1 = frame buffer device (bound=1)`、`active vt = tty1`；framebuffer 前 1 MiB 里 **64 015 个非零字节** → fbcon 确实把内核日志画上去了（这就是"screendump 不再是空白帧"的客体侧证据） |
| virtio-input | `/sys/class/input` 里 `input0` + `event0`（运行里加了 `-device virtio-keyboard-pci`） |
| zram | `insmod` 成功（`zsmalloc` → `lz4_compress` → `zram`），`/sys/block/zram0` 出现，`disksize=67108864`、`algorithm=lz4`（**不是**退回默认的 lzo-rle），`mkswap` + `swapon` 成功，`/proc/swaps` 里 `/dev/zram0 partition 65532` |

### 6.3 冻结 QEMU 的两个缺口（b9 §2 的预测被证实）

对冻结的二进制查过【确认】：`-netdev help` 只列 `socket stream dgram hubport tap bridge vhost-user`——**没有 `user`（slirp）**；`-fsdev help` 没有任何类型，`-device help` 里没有任何 9p 设备——**没有 virtfs**。这正是 b9 §2 结论 2 和 §7 第 1 项说的"必须重新 configure 一个带 slirp + virtfs 的 QEMU 镜像"。

因此本任务的运行把网卡挂在一个空 hub 上（`-netdev hubport`）：驱动、PCI 传输、链路状态都验证到了，只是没有对端。`scripts/b10k-run-emu.sh` 留了开关，等 devtools 的 QEMU 镜像（b9 §7 第 1 项）做好以后可以直接用：

```
B10K_NET=user B10K_9P=1 scripts/b10k-run-emu.sh --set b8
```

这两项**不是内核侧的问题**：9p 文件系统和 virtio-net 驱动在内核里都在、都注册了。

---

## 7. 没有验证的东西

（2026-12-15 注：第 1 条里“客体能不能启动”和第 3 条已过时。完整模式在 `6.12.58-stageb-emu` 上启动到空间桌面，Vivian 驱动栈就绪，开屏后 AP 帧进模型、左右眼有输出，见 [m58-builder-kernels.md](m58-builder-kernels.md) 的验证表。第 1 条里列的各个服务、pacman、SSH 这里没有逐项重新核对。）

1. **Arch Linux ARM 客体本身**：本任务从头到尾没有启动过 devtools 的客体（没有 rootfs、没有 systemd、没有 udev、没有 pacman）。所以以下都**只是推断**：
   - systemd 在 `emu` 上能启动到 `multi-user.target`、设备单元变 active（stage A 在它自己的 devtmpfs 变体上量过 53 个 active，但那是 stage A 的内核）；
   - `psl-zram.service`、`psl-devnodes.service`、`psl-copro-vivian.service`（还不存在）的行为；
   - pacman / SSH 登录 / `psl shell` / `psl logs` / `psl selftest`；
   - 打开 devtmpfs 之后客体里会多出来的 `getty@tty1` 到底什么样。
2. **SSH 端到端**与**`/mnt/host` 真实挂载**：缺 slirp / virtfs（§6.3）。本任务只验证了内核侧。
3. **Wayland 合成器真的在 `emu` 上出图**：只验证到 `/dev/dri/card0` + connected connector + fbcon 画面。合成器本身属于另一个会话，而且它的测试内核与 `emu` 在 fbdev / fbcon 上有意不同（§2.2(6)），**合成器没有在 `emu` 上跑过**。
4. **HMP `screendump`**：阶段 B 的运行器用 `-monitor none`，本任务没法在运行中发 HMP 命令，所以"screendump 里有内容"是**从客体侧**证明的（framebuffer 非零字节），不是从宿主侧截的图。
5. **`virtio_rpmsg_bus` 与 `psl_virtio_rpmsg_bus` 在 udev 下的竞争**（§3.3）：阶段 B 的 initramfs 没有 udev，这个竞争没能复现也没能排除。
6. **只读根路径**（dm-verity / erofs / `/etc` overlay）：`emu` 没有这些选项，按 §2.2(9) 的理由。
7. **确定性 / 差分**：`emu` 没有进 P3 / B6 / B8 的差分矩阵，也没有做 `--icount` 的逐字节复现判定（b9 §3.3 已经把它定义为"开发用变体，不作差分证据"）。两次运行的 transcript sha256 不同（`47c9eabf…` / `4d6f796c…`），因为模块集合不同、`--wait` 不同——**没有**做同配置两次的逐字节比较。
8. **`-smp 2` 之外的拓扑**：只跑了默认 `--topo 0`、`-smp 2`、非 icount。`--topo 2`（root port + switch）、调试内核、PM / 挂起都没碰。
9. **真机**：与整个阶段 B 一样，从未接触真机。

---

## 8. 磁盘、清理与归属

| 项 | 大小 |
|---|---|
| `out/export/`（**保留**，见下） | 28 MB（`emu/` 26 MB + `src/` 1.6 MB 的只读还原） |
| `out/b10k/`（可重建的中间物） | 41 MB（`kernel/emu` 26 MB、`drivers/mainline-emu` 7 MB、`kdir`/`ddir` 2 MB、两次运行的工作目录 6 MB） |
| docker volume `psl-stageb-kbuild`（本任务重建的，原来被删了） | 1.494 GB（源码树 1.631 GiB 中的大头 + 裁剪后的 `out-emu` 16 MiB） |
| 本任务新增的 docker 镜像 | 0 个（只用现成的 `psl-stageb-base:1`） |
| 宿主空闲空间（结束时） | 28 GiB |

`scripts/clean.sh` 的改动（唯一改到别人文件的地方）：
- 头部新增一段 **KEEP 清单**，写明 `out/export` 是 devtools 按路径引用的导出（含 `out/export/src` 这份只读 git 还原），只能由 `scripts/b10k-build.sh` 重建；
- 代码里加了 `KEEP=("$O/export")` 和 `kept()`，`list_or_rm` 碰到 KEEP 里的路径只打印 `(KEEP)` 不删；
- `intermediates` 的 `find` 加了 `-path "$O/export" -prune`，免得将来 `out/export` 里出现 `*.cpio.gz` 被当成中间物删掉。
实测 `scripts/clean.sh intermediates` / `outputs`（dry run）都不再列出 `out/export`，`outputs` 列的仍然是 `out/userspace`、`out/bionic`、`out/run-all`（`out/kernel/{base,debug}`、`out/drivers` 本来就已经不在了）。

另外查过**没有别的东西会删 `out/export`**：`run-all.sh` 与 `qemu/`、`difftest/`、`scripts/` 下的脚本里，只有 `clean.sh` 和本任务自己的两个 `b10k-*` 脚本提到 `out/export`【确认】（`grep -rln out/export`）。

本任务没有动：`S/qemu/**`、`S/docs/b9-devtools-backend.md`、`S/docs/b10-devtools-qemu.md`、`S/docker/`、docker volume `psl-stageb-qemu`、`out/p3`、`out/userspace`、`out/dts`、`out/bringup`、`out/kernel`、`out/drivers`，以及归档仓库的 git 状态（只用过 `git archive`）。没有提交、没有推送、没有切分支。

日志一览（全部 `logs/b10-k-` 前缀）：

| 日志 | 内容 |
|---|---|
| `b10-k-kernel-config.log` | 最后一次 `config` 模式（含 base 的对照生成在同名日志的早期运行里被覆盖，差异结果记在 §2.3） |
| `b10-k-kernel-all.log` | `emu` 内核的完整构建（定稿配置） |
| `b10-k-drivers.log` | 13 个洁净室模块针对 `emu` 的构建 + CRC 自检 |
| `b10-k-verify.log` | 模块树与导出的校验（§5.1） |
| `b10-k-run-b8.log` | QEMU 运行，B8 模块集（§6） |
| `b10-k-run-default.log` | QEMU 运行，默认模块集 |
