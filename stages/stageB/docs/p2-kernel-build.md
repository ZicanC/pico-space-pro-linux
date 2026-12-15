# P2 测试内核：主线 6.12.58（stage B）

> 2026-12-15 注：本文引用的 `drivers/`（除 `drivers/test/p3/payloads/`）、`kernel/`、`scripts/b6-run.sh`、`scripts/b7-run.sh`、`difftest/b6-*`、`difftest/selftest-b8-*`、`stock/hdma-test/` 等，已在 2026-12-11 归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`），main 上没有。见 [README](../README.md) 开头。

本文件描述 stage B 自有驱动（P2：PCI/iATU/MSI、mailbox、virtio transport、rpmsg、LiteQueue 的 clean-room 实现）编译所针对、并在 QEMU 中启动的主线测试内核。原厂模块只在原厂 GKI Image 上跑（P0/P3），本内核只跑我们自己的模块。

标记：【确认】= 本次运行或直接证据（日志路径已给出）；【推断】= 未直接验证。

## 1. 产物一览

| 变体 | kernelrelease | 用途 | Image | 构建耗时（-j4） |
|---|---|---|---|---|
| base | `6.12.58-stageb` | 与原厂同类的编译期加固（kCFI、SCS/PAC、UBSAN trap、FORTIFY…），用于功能测试和 P3 差分 | 20 726 272 B | 451 s |
| debug | `6.12.58-stageb-debug` | base + 运行期检查器（generic KASAN、KFENCE、lockdep、kmemleak、DEBUG_OBJECTS、DMA_API_DEBUG…），用于发现驱动 bug | 33 942 016 B | 539 s |

【确认】数值来自 `out/kernel/<v>/build-info.txt` 与 `logs/kernel-build-{base,debug}.log`。耗时随共享 Docker VM 负载波动：这两次与其他会话的 QEMU 及本任务的冒烟测试并发；同一流程在加入 dmaengine 选项之前、负载较低时的构建为 base 347 s、debug 322 s（`kernel-build-*-last-run` 已被覆盖，数字见本任务早先的同名日志记录，现已不可复查）【确认】/【推断】。对照：原厂 GKI Image 45 033 984 B。

两个变体 kernelrelease 不同，vermagic 不同，模块不能混用（lockdep/KASAN 改变结构体布局）【确认】（vermagic 检查见 §5）。

`out/kernel/<v>/` 内容：`Image`、`config`、`System.map`、`Module.symvers`、`Kconfig.stageb`（本次使用的顶层 Kconfig）、`kernelrelease`、`build-info.txt`（输入哈希、编译器、耗时、裁剪前后大小）、`SHA256SUMS`、`modules/*.ko`（7 个）+ `modules/load-order.txt`（依赖在前的 insmod 顺序）+ `modules/deps.txt`。

## 2. 输入与工具链

- 源码：`linux-6.12.58.tar.xz`（stage A 下载的缓存，`/kcache` 只读挂载），sha256 `5f1c4c54…13ac`；对未压缩 tar 做 PGP 验签，固定指纹 `647F28654894E3BD457199BE38DBBDC86092693E`（stable 签名密钥）【确认】（`build-info.txt` 的 `signature=VALIDSIG …`；验签只在首次解包时做，之后按 tarball sha256 比对戳文件 `/kbuild/.src-6.12.58.stamp`）。
- 源码树不打补丁。唯一的“改动”是把顶层 Kconfig 换成 `主线 Kconfig + kernel/Kconfig.stageb`，经 `KBUILD_KCONFIG` 传入（见 §3.2 末段）【确认】。
- 编译器：Debian clang 19.1.7、LLD 19.1.7（`LLVM=-19`），与原厂（Android clang 19.0.1 r536225）同一大版本【确认】（`build-info.txt`；原厂版本见任务背景）。
- 固定 `KBUILD_BUILD_TIMESTAMP/USER/HOST`，目的是同输入出同 Image；未做两次构建逐字节比对【推断】。
- 位置：源码树与 O= 目录在 docker volume `psl-stageb-kbuild`（`/kbuild/linux-6.12.58`、`/kbuild/out-base`、`/kbuild/out-debug`），产物导出到 `out/kernel/<v>/`。

## 3. 配置

### 3.1 合成流程（`kernel/in-container-build.sh` 的 `gen_config`）

1. `make defconfig`（arm64）。
2. 关掉全部 `CONFIG_ARCH_*` SoC 平台（与 stage A 同一表达式），合成后再对照 `arch/arm64/Kconfig.platforms` 检查无一残留【确认】。
3. `merge_config.sh -m`：`gki-like.fragment`（stage A 原件逐字复制，构建日志会报告是否仍与原件一致）→ `stageb.fragment` → `debug.fragment`（仅 debug），后者覆盖前者。
4. `olddefconfig`。
5. `prune_modules`：除 `modules.keep` 列出的 7 个符号外，所有 `=m` 关掉（最多迭代 4 轮）。结果：`make modules` 只产出 rpmsg_ns、virtio_rpmsg_bus、virtio_pci(+modern/legacy_dev)、virtio_blk、virtio_console【确认】。
6. 断言：`stageb.fragment`、`config.expect`（以及 debug 的 `debug.fragment`）里的每一行都必须在最终 `.config` 中成立（`CONFIG_X=v` 精确相等，`# CONFIG_X is not set` 即未开启）。base 343 条、debug 376 条全部生效【确认】（`logs/kernel-build-{base,debug}.log`：`all 343 asserted options took effect` / `all 376 …`）。〔2026-12-10 P1 infra：加 `AUXILIARY_BUS` 后为 344 / 377 条，见 §9〕构建结束后再断言一次，防止 syncconfig 偷改。

### 3.2 与原厂 IKCONFIG 一致的部分（驱动会碰到的子系统）

`kernel/compare-stock.sh <v>` 逐项对比 `out/kernel/<v>/config` 与 `stageA/kernel-test/stock-gki-6.12.58-android16.config`，结果在 `logs/kernel-build-stockdiff-{base,debug}.log`。下表各项 base 与原厂相同【确认】（该日志第 1 部分没有列出它们，即值一致）：

| 领域 | 选项（= 原厂值） |
|---|---|
| rpmsg | `RPMSG=y`、`RPMSG_CHAR=y`、`RPMSG_NS=m`、`RPMSG_VIRTIO=m`、无 `RPMSG_CTRL`、无 `RPMSG_TTY`、无 Qualcomm G-Link |
| remoteproc / mailbox | `REMOTEPROC=y`、`REMOTEPROC_CDEV=y`、`MAILBOX=y`（不内建任何 mailbox 控制器） |
| virtio | `VIRTIO=y`（由 REMOTEPROC 选中）、`VIRTIO_PCI=m`、`VIRTIO_PCI_LEGACY=y`、`VIRTIO_PCI_LIB(_LEGACY)=m`、`VIRTIO_BLK=m`、`VIRTIO_CONSOLE=m`、无 `VIRTIO_MMIO` |
| PCI | `PCI_HOST_GENERIC=y`（QEMU virt 的 ECAM 主桥）、`PCI_MSI=y`、`PCIEPORTBUS`、`PCIEAER`、`PCIEASPM`、`HOTPLUG_PCI_PCIE`、`PCI_IOV`、`PCI_ENDPOINT`；DesignWare 核心 `PCIE_DW(_HOST/_EP/_PLAT)` 经 `PCIE_KIRIN`/`PCIE_DW_PLAT_EP` 内建（virt 上无设备绑定） |
| 中断 | `ARM_GIC_V3=y`、`ARM_GIC_V3_ITS=y`、`ARM_GIC_V2M=y`、`GENERIC_MSI_IRQ`、`GENERIC_IRQ_CHIP=y`、`IRQ_FASTEOI_HIERARCHY_HANDLERS=y` |
| IOMMU / DMA | `IOMMU_SUPPORT=y` + `IOMMU_DEFAULT_DMA_STRICT`，无 `ARM_SMMU*`、无 `VIRTIO_IOMMU`；`CMA=y` 16 MiB、`DMA_CMA`、`SWIOTLB_DYNAMIC`、`DMA_RESTRICTED_POOL`；dma-buf（`DMABUF_HEAPS`、`UDMABUF`、`DMABUF_SYSFS_STATS`）；dmaengine 核心 `DMADEVICES=y`、`DMA_ENGINE=y`、`DMA_OF=y`、`DMA_VIRTUAL_CHANNELS=y`，不内建任何 DMA 控制器 |
| 其它平台胶水 | `UIO=y`、`GPIOLIB`、`PINCTRL`、`INTERCONNECT`、`PM`/`SUSPEND`/`PM_DEBUG`/`PM_ADVANCED_DEBUG`/`PM_WAKELOCKS`（无 GC）、`FW_LOADER(+USER_HELPER)`、`OF_RESERVED_MEM`、`REGMAP_MMIO` |
| 编译期加固 | `CFI_CLANG=y`（非 permissive）、`CFI_ICALL_NORMALIZE_INTEGERS`、`SHADOW_CALL_STACK`+`UNWIND_PATCH_PAC_INTO_SCS`+`DYNAMIC_SCS`、`ARM64_PTR_AUTH(_KERNEL)`、`ARM64_BTI`（内核本身不用 BTI）、`ARM64_MTE`、`LTO_NONE`、`INIT_STACK_ALL_ZERO`、`INIT_ON_ALLOC_DEFAULT_ON`、`HARDENED_USERCOPY`、`FORTIFY_SOURCE`、`STACKPROTECTOR_STRONG`、`UBSAN`+`UBSAN_TRAP`+`UBSAN_BOUNDS`+`UBSAN_LOCAL_BOUNDS`、`LIST_HARDENED`、`BUG_ON_DATA_CORRUPTION`、`SLAB_FREELIST_*`、`SLAB_BUCKETS`、`VMAP_STACK`、`KFENCE`（500 ms / 63 对象）、`MEM_ALLOC_PROFILING`（默认关）、`PAGE_OWNER` |
| 失败策略 | `PANIC_ON_OOPS=y`、`PANIC_TIMEOUT=-1`、softlockup/hung-task/WQ watchdog 同原厂 |
| 模块 | `MODULES`、`MODULE_UNLOAD`、`MODVERSIONS=y`、`ASM_MODVERSIONS`、无 `MODULE_ALLOW_MISSING_NAMESPACE_IMPORTS`、不压缩 |
| 几何 / 调度 | 4K 页、`VA_BITS=39`、`PA_BITS=48`、`PREEMPT`（非 dynamic）、`HZ=250`、`NR_CPUS=32`、无 NUMA/ACPI；RCU：NOCB 全 CPU + LAZY + BOOST |
| 调试接口 | `DEBUG_FS`（ALLOW_ALL）、`KALLSYMS_ALL`、`DYNAMIC_DEBUG_CORE`、`TRACE_MMIO_ACCESS`、kprobes/uprobes/synth/hist events、BPF、`IKCONFIG_PROC`；无 `FUNCTION_TRACER` |
| 控制台 / 用户空间 | `SERIAL_AMBA_PL011(_CONSOLE)=y`、无 `DEVTMPFS`、`STATIC_USERMODEHELPER`（stage A 片段） |

`kernel/Kconfig.stageb` 只给 4 个主线里没有 prompt 的符号加 prompt：`RPMSG`、`GENERIC_IRQ_CHIP`、`IRQ_FASTEOI_HIERARCHY_HANDLERS`、`DMA_VIRTUAL_CHANNELS`。ACK 用 `init/Kconfig.gki` 的 `GKI_HIDDEN_*` 隐藏选择器把它们强制为 y；主线里 `RPMSG` 是无 prompt 的 tristate，取选择者的最大值，`RPMSG_VIRTIO=m` 时只能是 m，无法得到原厂的 `RPMSG=y`+`RPMSG_VIRTIO=m` 组合。加 prompt 不改代码、不引入新符号【确认】（文件内容；断言通过）。〔2026-12-10 P1 infra：另加一个隐藏项 `PSL_STAGEB_AUXILIARY_BUS`（`def_bool y` + `select AUXILIARY_BUS`），这是唯一新增的 `CONFIG_` 符号，无代码依赖它；`CONFIG_AUXILIARY_BUS=y` 写进 `config.expect` 断言（= 原厂值），见 §9〕

### 3.3 与原厂的有意差异（base）

`compare-stock.sh` 第 1 部分（被断言、且与原厂不同）共 53 项，全部属于下表【确认】（`logs/kernel-build-stockdiff-base.log`）：

| 选项 | 原厂 | 本内核 | 原因 |
|---|---|---|---|
| `LOCALVERSION`(`_AUTO`) | `-4k`, y | `-stageb`, n | 区分 kernelrelease / vermagic |
| `KASAN` | y（`KASAN_HW_TAGS`） | base 关；debug 为 generic | HW_TAGS 需要 MTE（`-M virt,mte=on`），TCG 下很慢，且未开 MTE 时无效；debug 变体用 generic KASAN 代替 |
| `MODULE_SIG`（+`SIG_PROTECT` 等） | y | n | 无签名密钥；原厂对 vendor 模块也不强制签名（`MODULE_SIG_FORCE` 未设）。后果：本内核不复现原厂对未签名模块的**按符号**限制：导出受保护符号（`exports protected symbol`）或导入不在 `permitted_symbol_imports[]` 里的符号（`Protected symbol: … (err -13)`）被拒，errno 为 EACCES，与模块名无关【确认】`logs/p0-stock-boot-06-modsig.log`；构建期由 KMI 检查（§5）按允许导入表预判。〔2026-12-10 P1 infra 更正：原文写成“与受保护 GKI 模块同名的未签名模块被拒（EPERM）”，与 P0 实测不符〕 |
| `TRIM_UNUSED_KSYMS` | y（按 KMI 列表裁剪导出） | n | 保留主线全部导出（8429 个），便于开发。后果：驱动可能用到原厂不导出的符号 → 用 `build-ext-module.sh` 的 KMI 检查（§5）对照原厂导出表 |
| `DYNAMIC_DEBUG` | n（只有 `_CORE`） | y | 运行时打开 `pr_debug`/`dev_dbg` |
| `DEVMEM`（`STRICT_DEVMEM` 关） | n | y | 测试脚本用 busybox `devmem` 直接读写 BAR / ECAM / DMA 缓冲 |
| `DEBUG_INFO`/`_BTF`/`_NONE` | DWARF5 + BTF | 无调试信息 | 构建时间与体积；导出的 `vmlinux.zst` 只有符号，可配合 gdbstub 用 |
| `VIRTIO_BALLOON` | m | n | 协处理器栈不用 |
| 裁剪的大子系统 | y/m | n | `DRM SOUND MEDIA_SUPPORT WLAN WIRELESS BT CAN VIRTUALIZATION USB_SUPPORT NETDEVICES NETFILTER NET_9P NETWORK_FILESYSTEMS SCSI MD MMC I2C SPI IIO PWM HID_SUPPORT ARM_SCMI_PROTOCOL ARM_SCPI_PROTOCOL SURFACE_PLATFORMS F2FS_FS EROFS_FS OVERLAY_FS HIBERNATION VFIO CPU_FREQ PM_DEVFREQ NEW_LEDS WATCHDOG EDAC EXTCON SPMI PTP_1588_CLOCK INPUT_{KEYBOARD,MOUSE,TOUCHSCREEN,MISC} SERIO`：QEMU 里不用，且与被测驱动无关 |

未断言但在相关子系统内不同的项（第 2 部分，57 项，含上表）主要是：ACK 专有符号（`DMABUF_HEAPS_REF_TRACK`、`DMABUF_LEAK_DETECTOR`、`DMABUF_PROCESS_INFO`、`MODULE_SCMVERSION`、`MODULE_ALLOW_BTF_MISMATCH`、`RCU_BOOT_END_DELAY`、`PM_WAKELOCK_PID`、`PM_POWER_INFO`）；被裁剪子系统顺带消失的库符号（`PM_OPP`、`PM_GENERIC_DOMAINS*`、`REGMAP_I2C/SPI/SPMI/IRQ`、`PREEMPT_NOTIFIERS`、`VIRTIO_FS`、`VIRTIO_VSOCKETS*`）；Qualcomm 专有（`PCIE_QCOM`、`INTERCONNECT_QCOM`、`PCIE_SWITCH_QPS615`）；`DMA_ENGINE_RAID`/`ASYNC_TX_ENABLE_CHANNEL_SWITCH`（原厂 y，本内核无：async_tx RAID 卸载，与协处理器无关）；`IRQ_POLL`（原厂 n，本内核 y）【确认】（日志）。其中对 P2 驱动可能有影响的只有 genpd/OPP（若驱动要做 power-domain/OPP 则需补）【推断】。

MODVERSIONS 的 CRC 与原厂不可比：原厂用 `GENDWARFKSYMS` + `EXTENDED_MODVERSIONS`，主线 6.12 只有 genksyms【确认】（原厂 IKCONFIG：`CONFIG_GENDWARFKSYMS=y`、`# CONFIG_GENKSYMS is not set`）。因此本内核编出的模块不能装进原厂内核，反之亦然；需要在原厂内核上跑的模块用 `out/modbuild`（ACK 树 + 从原厂 Image 恢复的 Module.symvers）构建，不归本任务。

### 3.4 debug 变体额外开启（`kernel/debug.fragment`）

- 内存：`KASAN_GENERIC` + `KASAN_OUTLINE` + `KASAN_VMALLOC` + `KASAN_STACK`；KFENCE 采样 100 ms / 255 对象；`DEBUG_KMEMLEAK`（无自动扫描，`echo scan > /sys/kernel/debug/kmemleak` 按需）；`MEM_ALLOC_PROFILING_ENABLED_BY_DEFAULT`（rmmod 时报告模块遗留分配）；`PAGE_POISONING`（需 `page_poison=1`）；`DEBUG_VM`、`DEBUG_VIRTUAL`。
- 锁 / 上下文：`PROVE_LOCKING`、`DEBUG_ATOMIC_SLEEP`、`DEBUG_SPINLOCK`、`DEBUG_MUTEXES`、`DEBUG_RWSEMS`、`DEBUG_LOCK_ALLOC`、`DEBUG_PREEMPT`、`DEBUG_IRQFLAGS`、`SCHED_STACK_END_CHECK`。
- 对象生命周期：`DEBUG_OBJECTS`（+FREE/TIMERS/WORK/RCU_HEAD/PERCPU_COUNTER）、`DEBUG_LIST`、`DEBUG_NOTIFIERS`、`DEBUG_DEVRES`。
- DMA / 中断：`DMA_API_DEBUG`(+`_SG`)、`DEBUG_SG`、`DEBUG_SHIRQ`。
- UBSAN 改为报告模式（关 `UBSAN_TRAP`；`UBSAN_LOCAL_BOUNDS` 只能 trap，一并关），加 `UBSAN_SHIFT/BOOL/ENUM`。
- 已知：KASAN_STACK 让 `drivers/block/loop.c` 的 `lo_ioctl` 栈帧 2560 B，超过 `FRAME_WARN=2048`，构建日志中唯一一条 warning，无害【确认】（`logs/kernel-build-debug.log`）。base 构建 0 条 warning【确认】。

全部 debug 断言（376 条）生效【确认】。debug 相对原厂的差异见 `logs/kernel-build-stockdiff-debug.log`（第 1 部分 89 项 = base 的 53 项 + 上述检查器）。

## 4. 构建 / 重建

```
kernel/build-kernel.sh [base|debug]            # 构建；配置/源码/工具链未变则只做 extmod 检查（UP-TO-DATE）
kernel/build-kernel.sh [base|debug] config     # 只生成并断言 .config -> out/kernel/<v>/config.candidate
  环境变量：KERNEL_JOBS（默认 4）  FORCE=1（强制重建）  KEEP_OBJECTS=1（不裁剪 O= 目录，便于在树内改代码增量编译）
kernel/compare-stock.sh [base|debug]           # 与原厂 IKCONFIG 对比 -> logs/kernel-build-stockdiff-<v>.log
```

- 同一变体的容器名 `psl-stageb-kbuild-<v>` 兼作锁；两个变体可并行但请遵守 -j4 约束。
- 跳过逻辑：输入戳 = `.config` + 源码戳 + clang/lld 版本 + 固定时间戳；与 `out-<v>/.stageb-stamp` 和 `build-info.txt` 一致即跳过【确认】（脚本）。
- 裁剪：构建并导出后，`out-<v>` 只保留外部模块构建所需（与内核 `scripts/package/install-extmod-build` 同一组：`.config Makefile source Module.symvers System.map include/config/{auto.conf,kernel.release} include/generated arch/arm64/include/generated scripts`）+ `vmlinux.zst`。base 373 → 15 MiB，debug 510 → 20 MiB【确认】。裁剪后无法增量重建，任何改动都是全量重建（约 6–9 分钟）。
- 每次构建结束都会对裁剪后的树编一个带导出符号的小模块并核对 vermagic（`extmod-check: … vermagic '6.12.58-stageb SMP preempt mod_unload modversions aarch64'`）【确认】。
- 日志：`logs/kernel-build-<v>-last-run.log`（每次运行），`logs/kernel-build-<v>.log`（最后一次真正完成的构建）。

改配置的方法：只改 `kernel/stageb.fragment` / `kernel/debug.fragment`（每行都会被断言；不能设置的派生符号写进 `kernel/config.expect`）；`gki-like.fragment` 是 stage A 原件，不改。可先跑 `config` 模式确认，再全量构建。

## 5. 外部模块（P2 驱动）构建：`kernel/build-ext-module.sh`

```
kernel/build-ext-module.sh <src-dir> <out-dir> [base|debug] [make 参数...]
  例：kernel/build-ext-module.sh drivers/foo out/drivers/foo base W=1 C=1
  环境变量：INCREMENTAL=1（保留 out-dir/build）  WERROR=1（日志有 warning 即失败）  KMI_STRICT=1（见下）
```

- `<src-dir>`、`<out-dir>` 必须在 stageb-qemu 之下（映射为容器内 `/stageb/...`）。源码先复制到 `<out-dir>/build/` 再编译，源目录不被写入；`.ko`、`Module.symvers`、`build.log` 放在 `<out-dir>/`。
- 内核树（volume）以**只读**方式挂载：证明裁剪后的树足够，也保证外部构建改不了它【确认】。
- make 参数原样透传：`W=1`、`C=1`/`C=2`（sparse）、`V=1`、`KBUILD_EXTRA_SYMBOLS=/stageb/...`（容器路径）。
- 每个 `.ko` 都核对 vermagic 等于所选变体的 `<kernelrelease> SMP preempt mod_unload modversions aarch64`。
- 〔2026-12-10 P1 infra：本条描述的是旧检查；现行规则见 §9.2（对照原厂允许导入表、区分 protected / absent、`KBUILD_EXTRA_SYMBOLS`、auxiliary bus 快速失败）〕KMI 检查：逐个列出 `.ko` 的未定义符号中既不在原厂 vmlinux 导出表（`out/modbuild/Module.symvers`，modbuild 任务从原厂 Image 恢复）也不在本次构建 `Module.symvers` 里的符号。默认只报告；`KMI_STRICT=1` 时 base 变体失败，debug 变体不强制（其 `__asan_*`、`mutex_lock_nested`、`debug_dma_*` 等插桩符号任何量产内核都不导出）【确认】。本内核导出但原厂不导出的符号有 3593 个，其中与协处理器栈相关的例子：`rpmsg_send_offchannel`、`rpmsg_trysend_offchannel`、`rpmsg_get_mtu`、`rpmsg_set_flow_control`、`uio_event_notify`、`vring_create_virtqueue_dma`、`virtio_add_status`、`mbox_flush`、`mbox_client_peek_data`、`rproc_detach`、`rproc_va_to_pa`【确认】（`comm` 对比两份 Module.symvers）。驱动若需与原厂 KMI 兼容，应避开这些。

证据：`kernel/test/extmod-check.sh all` → `logs/kernel-build-extmod.log`：两个变体上 hello_stageb 以 `WERROR=1 KMI_STRICT=1 W=1 C=1` 构建通过（0 warning，sparse 运行，vermagic 正确，base 上 60 个导入符号全部在原厂导出表内）；`kernel/test/kmi_neg`（导入 `uio_event_notify`）在 base 上被 `KMI_STRICT=1` 拒绝、在 debug 上仅报告【确认】（`### EXTMOD-CHECK PASS`）。

## 6. 冒烟测试：`kernel/test/smoke.sh`

```
kernel/test/smoke.sh [base|debug|all]              # 主冒烟
kernel/test/smoke.sh <v> selftest <name[,name…]>   # 故意触发的 bug，验证检查器有效
kernel/test/smoke.sh <v> scs                       # 主冒烟，但 -cpu max,pauth=off
kernel/test/extmod-check.sh [base|debug|all]       # §5 证据
```

流程：`build-ext-module.sh` 编 `kernel/test/hello`（W=1 C=1，WERROR=1）→ gcc 静态编 `kernel/test/hello_test.c` → 用 `initramfs/build-initramfs.sh`（stock-boot 任务的通用 busybox initramfs，无 devtmpfs，只读使用，日志记录其 sha256）打包：`/init` 依次加载本变体的 `rpmsg_ns.ko`、`virtio_rpmsg_bus.ko`，再运行 `kernel/test/smoke-payload.sh` → QEMU 启动 → PSCI 关机。QEMU（Debian 10.0.13，`psl-stageb-base:1` 镜像内）参数：

```
qemu-system-aarch64 -M virt,gic-version=3 -smp 2 -m 2G -accel tcg,thread=multi -display none \
  -serial stdio -monitor none -nic none -no-reboot -cpu max -kernel Image -initrd initramfs.cpio.gz \
  -append "console=ttyAMA0 panic=-1 psl.payload_timeout=600 [psl.selftest=…]"      # 硬超时 900 s
```

hello_stageb（`kernel/test/hello/`）：模块 init 注册一个 platform device + platform driver；probe 里做 DMA API 往返（`dma_alloc_coherent` 64 KiB + `dma_map_single`），注册 misc 设备 `/dev/hello_stageb` 和 debugfs 文件。用户态 `hello_test` 做 write/pread/ioctl（经模块内函数指针表分派）/延迟 work + timer，并核对计数。内核→模块的间接调用（file_operations、probe/remove、work、timer、seq_file show）与模块内间接调用都经过 kCFI 类型检查。payload 每轮：insmod → 由 `/sys/class/misc/hello_stageb/dev` mknod → hello_test → rmmod → 确认 module/misc/driver 均消失；做 2 轮，最后 rmmod 两个 rpmsg 模块。主冒烟判定：QEMU 退出码 0、两个 rpmsg 模块 rc=0、两轮 `hello_test: PASS (22 checks, 0 failed)`、`reboot: Power down`、日志中无 Oops/panic/BUG/WARNING/KASAN/UBSAN/lockdep 报告、结束时 taint 仅为 4096（O，树外模块）。

### 6.1 结果

全部 10 个冒烟/检查器日志都是用最终 Image 跑的（日志头 `Image sha256`：base `c1d175f7f54c4137`，debug `856c3abb92a3da8b`，与 `out/kernel/<v>/Image` 一致）【确认】。

| 日志 | 内容 | 结果 | 内核→/init | 内核→关机 | QEMU 墙钟 |
|---|---|---|---|---|---|
| `logs/kernel-build-smoke-base.log` | base 主冒烟 | PASS | 0.54 s | 3.32 s | 3.5 s |
| `logs/kernel-build-smoke-base-scs.log` | base，`-cpu max,pauth=off` | PASS | 0.46 s | 2.25 s | 2.5 s |
| `logs/kernel-build-smoke-debug.log` | debug 主冒烟 | PASS | 46.96 s | 122.29 s | 129.7 s |

【确认】时间取自串口日志（`Run /init as init process`、`reboot: Power down` 的 printk 时间戳）与容器内测得的 QEMU 进程墙钟；共享 VM 下波动约 2 倍（同一 base Image 在构建并发时的一次运行为 1.04 s / 4.21 s / 4.8 s；debug 的三次启动到 /init 为 33.6–47.0 s）。debug 变体慢一个数量级，主要是 TCG 下执行 KASAN/lockdep/kmemleak 插桩代码（日志中没有单个特别长的停顿，而是均匀变慢）【确认】/【推断】。

检查器有效性（每个致命项一次启动；预期消息见 `smoke.sh` 的 `expect_selftest`）：

| 日志（`logs/kernel-build-smoke-…`） | 故意的 bug | 预期 | 结果 |
|---|---|---|---|
| `base-selftest-cfi.log` | 以 `void(*)(void)` 调用 `int(int,int)` 函数 | `CFI failure at hello_selftest_cfi…` → Oops - CFI → panic | PASS |
| `base-selftest-ubsan-bounds.log` | `int[4]` 下标 4 | `Internal error: UBSAN: array index out of bounds` → panic | PASS |
| `base-selftest-list.log` | 同一节点 `list_add` 两次 | `list_add double add` → BUG → panic | PASS |
| `base-selftest-fortify.log` | `memcpy` 32 B 到 16 B 缓冲 | `memcpy: detected buffer overflow: 32 byte write of buffer size 16` → BUG → panic | PASS |
| `base-selftest-stack.log` | 写穿局部数组 | `stack-protector: Kernel stack is corrupted in: hello_selftest_stack` → panic | PASS |
| `debug-selftest-cfi.log` | 同 base | 同 base | PASS |
| `debug-selftest-lockdep+atomic-sleep+ubsan-bounds+kasan-oob+kasan-uaf+leak.log` | AB-BA 加锁；自旋锁内 `might_sleep()`；越界下标；kmalloc 越界写；UAF 读；泄漏 1234 B | lockdep 环报告；`BUG: sleeping function called from invalid context`；`UBSAN: array-index-out-of-bounds`（同时 KASAN global-out-of-bounds）；`BUG: KASAN: slab-out-of-bounds` / `slab-use-after-free`；rmmod 时 alloc tagging 报遗留 + kmemleak `unreferenced object` 回溯到 `hello_selftest_leak`；全部非致命，最后正常关机 | PASS |

注意：第一个 KASAN 报告会给内核打 `B` taint，并因此关掉 lockdep（`Disabling lock debugging due to kernel taint`），所以同一次启动里 lockdep 用例必须排在 KASAN 用例之前【确认】（第一次按 kasan 在前的顺序运行时 lockdep 用例无报告，日志已被新顺序的运行取代）。debug 下 KASAN 需 `kasan_multi_shot`（`smoke.sh` 自动添加），否则只报第一次。

kCFI / SCS 的直接证据：
- hello_stageb.ko 中有 3 处 `brk #0x8xxx`（arm64 kCFI 失败陷阱），正好对应模块内 3 个间接调用点；24（base）/27（debug）处 `paciasp`；x18 从未被当作通用寄存器使用【确认】（冒烟日志 “kCFI/SCS evidence” 段）。
- `-cpu max` 带 PAuth（日志：`CPU features: detected: Address authentication (IMP DEF algorithm)`），DYNAMIC_SCS 因此保留 PAC、不启用影子栈：`/proc/meminfo` 的 `ShadowCallStack: 0 kB`；`-cpu max,pauth=off` 时启动期把 PAC 指令改写为 SCS 压栈/出栈，`ShadowCallStack: 356 kB`（各次运行 344–356 kB）【确认】（`smoke-base.log` / `smoke-base-scs.log`）。原厂内核也是同一机制（`UNWIND_PATCH_PAC_INTO_SCS=y`、`DYNAMIC_SCS=y`），所以两条路径都可在 QEMU 中复现。

## 7. 磁盘占用

- docker volume `psl-stageb-kbuild`：约 1664 MiB（源码树 1631 MiB + 裁剪后的 out-base 15 MiB + out-debug 20 MiB）【确认】。
- `out/kernel/`：base ≈ 27 MiB、debug ≈ 42 MiB（含 test/ 与 smoke/ 下的 hello 构建与 initramfs），`out/kernel/test` < 1 MiB【确认】（`du -sk`）。

## 8. 限制与注意

1. 没有 KASAN_HW_TAGS / MTE 运行测试；base 变体没有任何 KASAN。
2. `MODULE_SIG` 关闭：原厂对未签名模块的按**符号**拒绝（导出受保护符号 / 导入非允许符号 → EACCES，与模块名无关；同名的未签名 `virtio_blk` 可以加载）只能在原厂内核上观察（P0 已在 `logs/p0-stock-boot-06-modsig.log` 记录）；构建期预判见 §5 的 KMI 检查。〔2026-12-10 P1 infra 更正：原文写成按“受保护名称”拒绝〕
3. `TRIM_UNUSED_KSYMS` 关闭：靠 KMI 检查补位。〔2026-12-10 P1 infra：KMI 检查已改为对照原厂 `permitted_symbol_imports[]`（`out/modbuild/stock-permitted-imports.txt`）+ 本次构建与 `KBUILD_EXTRA_SYMBOLS` 的导出（我们自己的其他未签名模块），见 §9；原文“`out/modbuild/Module.symvers` 只含 vmlinux 导出”不对：该文件 14 173 行 = Image 导出 9 953 + 原厂模块导出 4 220（`p0-module-build.md` §1.4）〕
4. CRC 机制不同（genksyms vs gendwarfksyms），本内核模块与原厂内核互不兼容（vermagic 也不同）。
5. 冒烟用 Debian QEMU 10.0.13；P1 的设备模型使用 `psl-stageb-qemu` 中固定版本的 QEMU 11.1.4，届时应在那里重跑冒烟【推断】需要。
6. 冒烟依赖 stock-boot 任务的 `initramfs/build-initramfs.sh` 与 `init`（只读使用；对方在本任务运行期间修改过 build-initramfs.sh，日志头里的 sha256 因此不同：`283d48b6…` → `8985d8d4…`），若接口变化，`smoke.sh` 的 `prepare()` 需跟进。
7. hello 的 platform device 不经 DT，没有 dma_configure，走 dma-direct 的非一致性路径；真实 PCI 设备（P1）上的 DMA 配置路径不同，未覆盖。
8. 没有 virtio/rpmsg 设备：本测试只证明 rpmsg_ns / virtio_rpmsg_bus 能装载、注册驱动并卸载，未经过任何 rpmsg 通道。
9. debug 变体在 TCG 下慢（约 50 s 到 /init）；P2/P3 的大批量用例建议用 base，debug 用于定位问题。

## 9. P1 基础设施修订（2026-12-10，key infra）

### 9.1 `CONFIG_AUXILIARY_BUS=y`

- 原因：P2 驱动绑定模型 = PCI 父设备 + auxiliary 设备（`driver-plan.md` §0/§1.1）；主线里 `AUXILIARY_BUS` 是无 prompt 的 bool，只能被驱动 `select`，而 stageb 配置关掉了所有会选它的驱动，所以之前没有【确认】`logs/critic-completeness-auxbus.log`。
- 做法：`kernel/Kconfig.stageb` 末尾加 `config PSL_STAGEB_AUXILIARY_BUS / def_bool y / select AUXILIARY_BUS`；`kernel/config.expect` 加断言 `CONFIG_AUXILIARY_BUS=y`；`kernel/compare-stock.sh` 第 2 部分前缀表加 `AUXILIARY`。
- 结果【确认】`logs/p1-infra-auxbus.log`、`logs/p1-infra-kernel-build-{base,debug}.log`：

| 变体 | 断言 | Image | sha256 前 16 位 | 构建（-j4） |
|---|---|---|---|---|
| base | 344 条全部生效 | 20 726 272 B | `08bb4f0faba27334` | 210 s |
| debug | 377 条全部生效 | 33 944 064 B | `447619d3eb9f60da` | 210 s |

  两个变体的 `Module.symvers` 都导出 `auxiliary_device_init`、`__auxiliary_device_add`、`__auxiliary_driver_register`、`auxiliary_driver_unregister`（另有 `auxiliary_find_device`：主线导出、原厂被裁剪，不能用）；前四个在原厂既导出又在允许导入表内。stockdiff 第 1 部分仍为 base 53 项 / debug 89 项（`AUXILIARY_BUS` 与原厂相同，不列出）【确认】`logs/p1-infra-stockdiff-{base,debug}.log`。
- 运行期：`kernel/test/auxbus/psl_auxtest.ko`（平台父设备 + `psl_auxtest.dev.0` + auxiliary 驱动）在 base 上 probe / remove 各一次【确认】`logs/p1-infra-initramfs-icount.log`（`probe: matched psl_auxtest.dev (parent psl_auxtest_parent)`、`unloaded, probed=1 removed=1`）。
- 注意：重建会清空并重写 volume 里的 `out-<v>`，重建期间（约 3.5 min / 变体）别的任务的外部模块构建会因戳不符报错，重跑即可。之前对旧内核编出的 `.ko` 的 CRC / 戳与新内核不一致，必须重编。

### 9.2 `build-ext-module.sh` 的 KMI 检查（现行规则）

- 允许导入 = 原厂 Image 的 `permitted_symbol_imports[]`（`out/modbuild/stock-permitted-imports.txt`，10 245 项）∪ 本次构建的导出 ∪ make 参数里每个 `KBUILD_EXTRA_SYMBOLS` 文件的导出（我们自己的其他未签名模块，原厂上同样允许）。这比旧检查（全部原厂导出）更严：原厂导出但不在允许表的符号（如 `kernel_read`、`kernel_write`）在原厂内核上会 EACCES。文件缺失时退回旧检查。
- 每个未命中符号标注 `(protected)`（原厂导出但不允许：原厂上 EACCES）或 `(absent)`（原厂根本不导出，多为 `TRIM_UNUSED_KSYMS` 裁剪，如 `uio_event_notify`、`auxiliary_find_device`）。
- auxiliary bus：编译前检查所选内核 `.config` 有 `CONFIG_AUXILIARY_BUS=y` 且 `Module.symvers` 有上述 4 个导出；`KMI_STRICT=1` 时缺任何一项立即失败（两个变体都适用），否则只告警。
- 证据【确认】`logs/p1-infra-extmod.log`（`kernel/test/extmod-check.sh all`，`EXTMOD_LOG=` 可改日志名）：hello_stageb、psl_auxtest 在 base / debug 上 `WERROR=1 KMI_STRICT=1 W=1 C=1` 通过（base：60 / 15 个导入全部允许）；kmi_neg 在 base 上被拒（`uio_event_notify(absent)`）、debug 上只报告；对一个去掉 auxiliary bus 的假对象树，`KMI_STRICT=1` 在 make 之前失败（`kernel 6.12.58-stageb lacks the auxiliary bus: …`）。

### 9.3 冒烟复跑与其他

- `kernel/test/smoke.sh base` / `debug` 在新 Image 上 PASS【确认】`logs/p1-infra-smoke-base.log`（到 /init 0.43 s、关机 2.20 s、墙钟 2.3 s）、`logs/p1-infra-smoke-debug.log`（22.1 s / 92.7 s / 96.0 s）。冒烟使用的是更新后的通用 initramfs（常驻 `mdev -d`），接口兼容。
- `smoke.sh` 可用 `SMOKE_LOG_PREFIX=` 改日志名前缀，`compare-stock.sh` 可用 `STOCKDIFF_LOG=` 改日志路径（默认不变）。
- `logs/kernel-build-{base,debug}.log`（及 `-last-run`）已被本次重建覆盖，内容即上表的构建；`logs/kernel-build-smoke-*`、`kernel-build-extmod.log`、`kernel-build-stockdiff-*` 仍是 P0 旧内核的记录，本节的 `p1-infra-*` 日志取代它们。
- 主线内核上的 P1 启动运行器：`stock/bringup/run-mainline.sh`（`stock/bringup/README.md`）。

