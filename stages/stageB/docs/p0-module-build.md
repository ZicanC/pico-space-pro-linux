# P0：给未修改的原厂 GKI 内核构建树外模块（modbuild）

范围：在**原样的**原厂 Image（`6.12.58-android16-6-maybe-dirty-4k`）上加载我们自己编译的 `.ko`：桩提供者（`msm_pcie_*`、`ipc_log_*`）以及之后的洁净室驱动。全部在 Docker + QEMU（TCG）里验证，无硬件。

## 0. 结论

1. 路线可行：ACK `android16-6.12.58_r00` 源码 + 原厂 IKCONFIG + 两个 stock-compat 补丁 + 从原厂 Image/模块恢复的 `Module.symvers`，用 Debian clang/ld.lld 19 做 `M=` 外部模块构建，产物的 vermagic、`struct module` 布局、导入 CRC、kCFI 类型 ID、PAC/SCS 标志都与原厂模块一致。【确认】（§2，`logs/p0-modbuild-build-test.log`、`out/modbuild/*/check.txt`）
2. 测试模块 A/B（平台驱动 + misc 设备 + 导出/导入 + 命名空间 + notifier + workqueue/timer/hrtimer/tasklet/irq_work/kthread/RCU + sysfs/参数/debugfs + mmap）在原厂内核上加载、被 busybox 用户态全面调用、卸载，**无 CFI 失败、无版本不符**，唯一污点是 `O`（树外，4096）。另在 `-cpu cortex-a53`（动态 SCS 把 PAC 改写成 SCS）与 `mte=on`（KASAN_HW_TAGS 同步模式）下各跑一遍，同样通过。【确认】（`logs/p0-modbuild-load-ab.log`、`-ab-cortex-a53.log`、`-ab-mte.log`）
3. **桩路线已证明**：`psl_ipc_logging_stub` + `psl_msm_pcie_stub` 就位后，**真的** `copro_pcie.ko` 加载成功（init 里两个 ipc log 上下文创建成功），随后 `copro_liteipc`、`rpmsg_ns`、`virtio_rpmsg_bus`、`copro_virtio`、`copro_literpc`、`copro_litequeue` 全部加载，13/13 OK；无 Unknown symbol、无 CRC 不符、无 CFI 问题；逆序卸载时只有原厂 `trace_console` 拒绝卸载（EAGAIN）。【确认】（`logs/p0-modbuild-stubs-load.log`；cortex-a53 下同：`logs/p0-modbuild-stubs-load-cortex-a53.log`）
4. 两个反例证明检查真的生效：不带 `--stock-crc` 的桩 → `copro_pcie: disagrees about version of symbol msm_pcie_*`（EINVAL）；故意写错类型的 `fops->open` → `CFI failure at misc_open+0x128 … expected type: 0x9829071d` → panic。【确认】（`logs/p0-modbuild-load-negative-crc.log`、`-negative-cfi.log`）
5. 无符号模块能用的 API：PCI 驱动、mailbox 控制器/客户端、virtio 核心与 vring、rpmsg 核心、remoteproc、misc/cdev/class、DMA、remap_pfn_range/vm_iomap_memory、GPIO provider、irq domain、interconnect provider、kthread/workqueue/timer/hrtimer、debugfs、platform、of_*、auxiliary bus 基本都在许可名单里；缺的主要是被 `TRIM_UNUSED_KSYMS` 裁掉的导出（如 `rpmsg_get_mtu`、`mbox_flush`、`uio_event_notify`、`virtio_add_status`），以及一个受保护的 GKI 模块导出 `rpmsg_ns_register_device`。【确认】（§6）

## 1. 构建环境

### 1.1 源码【确认】

| 项 | 值 |
|---|---|
| 仓库 / tag | `android.googlesource.com/kernel/common`，`refs/tags/android16-6.12.58_r00` |
| tag 指向的 commit | `bb362a4b5ee3881ccfd3a565d7560dee2c7155e6`（gitiles JSON） |
| 该 commit 的 tree | `9d7e746931e984a911078180818795d7f4e88d62` |
| 本地 tarball | `cache/ack/android16-6.12.58_r00.tar.gz`，254 649 722 字节，SHA-256 `ef27bb0c364fd5f926399b2471d72c1332e72118f54691730d1edfa00d8421ac` |
| 校验方式 | gitiles 的 `+archive` 包不可逐字节复现，所以校验内容：`tools/git_tree_hash.py` 由 tarball 算出 git tree id，等于上面的 tree（87289 个文件）。`logs/p0-modbuild-ack-treehash.log`、`logs/p0-modbuild-setup.log` |

解包在 docker 卷 `psl-stageb-ack`（`/ack/src`），删掉 `Documentation/`（保留 Kconfig）和其他架构的源文件（保留 Kconfig 与 syscall 表，通用 Kconfig/`checksyscalls.sh` 会读）。

### 1.2 配置【确认】

`O=/ack/out/stock`：原厂 IKCONFIG（从 Image 抽取，与 `stageA/kernel-test/stock-gki-6.12.58-android16.config` 逐字节相同）→ `olddefconfig` → `modules_prepare`。工具链 `LLVM=-19`（Debian clang 19.1.7 / LLD 19.1.7）；原厂是 Android clang 19.0.1（r536225）。

与原厂配置的全部差异（`out/modbuild/config-diff.txt`）及其影响：

| 差异 | 原因 | 对模块 ABI 的影响 |
|---|---|---|
| `RUST`、`HAVE_RUST`、`RUSTC_*`、`BINDGEN_VERSION_TEXT`、`RUST_*`、`ANDROID_BINDER_IPC_RUST=m`、`BLK_DEV_RUST_NULL`、`HAVE_CFI_ICALL_NORMALIZE_INTEGERS_RUSTC` 消失 | 镜像里没有 rustc/bindgen，Kconfig 自动关掉 | 无：只影响 Rust 代码。`CFI_ICALL_NORMALIZE_INTEGERS=y` 保持不变（不在差异里），kCFI 哈希仍按"整数归一化"计算（§2.4） |
| `ASHMEM_RUST=y` → `ASHMEM_C=y` | 上一条的连带（choice） | 无：ashmem 是内建驱动，不是模块接口 |
| `CC_VERSION_TEXT`、`CLANG_VERSION`/`LLD_VERSION`/`AS_VERSION` 190001→190107、`PAHOLE_VERSION` 125→130 | 工具链不同 | 版本号本身无影响；它们控制的特性见下两行 |
| `CC_HAS_COUNTED_BY=y`（新增） | clang 19.1 支持 `counted_by`，19.0.1 不支持 | 不改布局；只让我们模块里的 `__counted_by` 参与 FORTIFY/UBSAN 边界检查 |
| `PAHOLE_VERSION` | 同上 | 只影响 BTF 生成；外部模块因没有 vmlinux 本来就跳过 BTF（原厂无符号模块同样没有 `.BTF`，`MODULE_ALLOW_BTF_MISMATCH=y`） |

另外两处让 `olddefconfig` 保持原厂取值（不出现在差异里，是有意为之）：

- `compat/Kconfig.ext`（经 `KCONFIG_EXT_PREFIX=/ack/compat/` 接入，与 vendor 构建用的机制相同）：声明原厂 IKCONFIG 里有、ACK 里没有的 44 个 vendor 符号（`HYPERHOLD*`、`BYTED_*`、`COPRO_VIRTIO`… ）。ACK 代码不读它们，只为配置可逐项对比。
- `patches/0001`：原厂 `# CONFIG_THP_SWAP is not set`，而 ACK 里它是无提示的 `def_bool y`；Kconfig 只给有提示的符号写 "is not set"，说明 vendor 树把它改成了可选。补丁照做，使取值为 n。它决定 `SWAP_NR_ORDERS`，从而决定 `struct swap_info_struct` 的布局。

### 1.3 stock-compat 结构体补丁（`patches/0002`）【确认】

原厂 Image 的 BTF 显示若干 vendor 成员/枚举值，ACK 源码没有。补丁按 BTF 给出的名字、类型、偏移补上（只用二进制里读出的事实，无 vendor 源码）：`virtio_device.buf_size`（offset 984，copro_virtio 用它把 rpmsg 缓冲设为 1024）、`dma_buf`/`dma_buf_export_info`/`dma_heap_ops`、`freq_qos_request.name`、`vm_area_struct.vma_type/anon_flags`、`pageflags`（`PG_graphicmem`、`PG_ui`、`PG_anon_hot`、`PG_mgtype1..3`）、`free_area.nr_type_free`、`pglist_data.zswapd*`、`vm_event_item` 的 24 个 vendor 事件、`blk` 的 `__REQ_FAULT_OUT`、`mem_cgroup` 的两段 vendor 区（用不透明 `__stock_compat_pad*` 占位，故报告为 identical-with-vendor-padding）。

### 1.4 `Module.symvers`（导入 CRC 的来源）【确认】

`tools/stock_abi.py` 只读原厂二进制：Image 的 `__ksymtab*`/`__kcrctab*`（9953 个导出）+ 857 个原厂模块的导出（4220 个），合成 14173 行；与全部原厂模块 `__versions`/`__version_ext_crcs` 里记录的 49966 条导入交叉核对，**无一不符**。同时导出 Image 内嵌的 `permitted_symbol_imports[]`（10245 项）与 `protected_symbol_exports[]`（592 项）以及 Image 的 BTF。`logs/p0-modbuild-stock-abi.log`

外部模块构建时 modpost 用这份文件给导入填 CRC，所以**导入 CRC 一律等于原厂值**，与我们源码树里类型的展开是否与 vendor 完全一致无关。

### 1.5 kernelrelease、vermagic、保护名单【确认】

- `O/localversion` 写 `-android16-6-maybe-dirty`，加 `CONFIG_LOCALVERSION="-4k"` → `6.12.58-android16-6-maybe-dirty-4k`（无 `.git`，setlocalversion 不再追加）。
- `CONFIG_MODULE_SIG_PROTECT_LIST="protected_module_names_list"`：kleaf 树里的 GKI 模块名单文件，modpost `-p` 需要它存在。`setup-ack.sh` 用 85 个已签名原厂模块的名字重建；它只在内核本体构建时用于生成受保护导出表，对外部模块无作用。

## 2. 二进制兼容性（逐项）

每个产物都由 `tools/check_ko.py` 静态核对（`build-ext-module.sh` 自动执行，结果在 `out/modbuild/<…>/check.txt`），参照物是原厂 `copro_pcie.ko`。

### 2.1 vermagic【确认】
全部产物 `6.12.58-android16-6-maybe-dirty-4k SMP preempt mod_unload modversions aarch64`，与原厂 857 个模块相同。

### 2.2 MODVERSIONS CRC【确认】

- 原厂配置：`MODVERSIONS`、`BASIC_MODVERSIONS`、`EXTENDED_MODVERSIONS`、`GENDWARFKSYMS`（ACK 已回移植），所以模块同时带 `__versions` 和 `__version_ext_crcs/names`，我们的产物也一样。
- 导入：来自恢复的 `Module.symvers`，check_ko 逐条核对，全部相等（A 83/83、B 11/11、ipc 桩 9/9、msm 桩 15/15）。
- 导出：gendwarfksyms 的 CRC 是对**导出处编译单元 DWARF 里的类型展开**做哈希，**包含参数名和成员名，不含符号名**（`msm_pcie_register_event`/`deregister_event` 共用 0x7eabc06f、`remove_ep`/`rescan_ep` 共用 0x5c0037fa）。结果还取决于该编译单元里哪些被指向的结构有完整定义：同一原型 `void (struct pci_dev *dev)` 在 CRC 候选模块里是 0x5266438e，在 msm 桩里是 0x9ce48fb9，而原厂 Image 的 `pci_set_master` 等是 0x4ff8a013。`logs/p0-modbuild-crc-candidates.log`
- 推论：只有类型简单的原型能自然复现原厂 CRC。`ipc_log_*` 三个用公开 `ipc_logging.c` 的参数名（`mod_name`、`ctxt`、`ilctxt`）后**自然相等**；十个 `msm_pcie_*` 都不相等（私有结构 + 不同 include 集）。
- 对策：`build-ext-module.sh --stock-crc`（`tools/crc_override.py`）。在第一遍编译后把 `.o.cmd` 里 `#SYMVER` 行的 CRC 换成原厂 `Module.symvers` 里该符号（必须是**模块**导出，Image 导出直接报错）的值，再跑 modpost/modfinal；日志逐个列出 natural vs stock。此时原型正确与否由 `p0-dep-copro_pcie.md` 的调用点分析负责，CRC 不再提供保证。【推断】：对 copro_pcie 用到的调用方式（直接调用、只看返回值和 `*link_up`），这种替换是安全的。

### 2.3 `struct module` 布局【确认】
`.gnu.linkonce.this_module` 0x640 字节、对齐 64、`init_module` 重定位在 0x188、`cleanup_module` 在 0x5f8，与 746 个原厂模块相同；运行时 A 打印 `struct module is 1600 bytes here`（=0x640）。

### 2.4 kCFI【确认】
- 原厂 `CFI_CLANG=y`、`CFI_PERMISSIVE` 未设、`CFI_ICALL_NORMALIZE_INTEGERS=y`。我们的编译行有 `-fsanitize=kcfi -fsanitize-cfi-icall-experimental-normalize-integers`。
- 类型 ID = xxHash64(Itanium 规范类型名 + `.normalized`) 低 32 位，整数按位宽写成 `u3i32`/`u3u64`/`u2u8`…（`tools/kcfi_hash.py`，含 xxh64 自检）。用它从原型算出 `p0-dep-copro_pcie.md` 记录的原厂哈希 6 个里的 5 个：`int(void)` 0x6fbb3035、`void(struct pci_dev*)` 0xb24c9d29、`pci_ers_result_t(struct pci_dev*)` 0xe32794da、msm_pcie 事件回调 `void(struct msm_pcie_notify*)` 0x10b64712；第 6 个（vendor 私有 `error_detected`）原型未知，没有对上，不影响结论。
- 我们的产物：A 的 32 个、B 的 3 个、两个桩的 7 个函数（`module_init`/`module_exit` 的函数在目标文件里只剩 `init_module`/`cleanup_module` 别名，按别名核对），函数前的 ID 全部等于按原型算出的值（`*/kcfi-expect.txt`，check_ko 核对）；`init_module`/`cleanup_module` 的 ID 与原厂 copro_pcie 相同（0x6fbb3035 / 0xe5c47d60）。
- 调用点：msm 桩调用 copro_pcie 回调前校验的常量是 0x10b64712（反汇编 `movk w17,#0x4712; movk w17,#0x10b6,lsl#16`），正是原厂回调的 ID。反过来，原厂 `misc_open` 对 `fops->open` 期望 0x9829071d，等于我们 `psl_open` 前的 ID（反例日志里内核亲口报出）。
- 与原厂模块逐类型对照（`tools/kcfi_stock_scan.py`，`logs/p0-modbuild-kcfi-stock-scan.log`）：扫描 472 个原厂模块的 95302 个函数前的 ID。我们用到的 28 种函数类型，每一种的 ID 都能在同类原厂函数前找到，例如 `int(struct platform_device*)` 0xc7f8c87c ↔ 294 个原厂 `*_probe`，`int(struct inode*,struct file*)` 0x9829071d ↔ 642 个 `*_open`，`file_operations.mmap` 0x7de14acc ↔ `copro_litequeue:lq_mmap` 等 22 个，`int(void)`/`void(void)` ↔ 1060/1501 个（含全部 `init_module`/`cleanup_module`）。
- 运行时：§4 的测试覆盖内核→模块、模块→内核、模块→模块三类间接调用，无一 CFI 失败；反例必然 trap。

### 2.5 SCS / PAC / BTI【确认】
- 原厂：`SHADOW_CALL_STACK=y`、`DYNAMIC_SCS=y`、`UNWIND_PATCH_PAC_INTO_SCS=y`、`ARM64_PTR_AUTH_KERNEL=y`、`ARM64_BTI_KERNEL` 未设、`LTO_NONE`、无 `FUNCTION_TRACER`（因此函数前没有 patchable 区，kCFI ID 紧贴函数入口）。
- 我们的编译行：`-mbranch-protection=pac-ret -ffixed-x18 -fasynchronous-unwind-tables`，产物带 `.init.eh_frame`（动态 SCS 改写所需），`.note.gnu.property` 与原厂模块逐字节相同（AArch64 FEATURE_1_AND = 2，只有 PAC）。
- `-cpu max`（有 PAC，保留 PAC）与 `-cpu cortex-a53`（无 PAC，启动打印 `Enabling dynamic shadow call stack`，加载时把模块的 PAC 指令改写成 SCS）两种情况下测试都通过。

### 2.6 结构体布局【确认】

原则：模块只需和运行中的内核在**它实际接触的类型**上一致。

- 逐模块证明（`abi-check.sh`，`logs/p0-modbuild-abi-check.log`）：把每个 `.ko` 的 DWARF 转成 BTF（就是该模块编译时用到的全部类型），与原厂 BTF 比较大小、成员名、偏移、位域、成员类型。两个桩、A、B、CFI 反例：**DIFFERENT = 0**（各 1392–1817 个类型）。原厂 BTF 里没有的只是模块自己的私有结构（`psl_*`、`msm_pcie_*`）。
- 按 API 家族证明：ABI 探针（`abi-probe/`，不加载）包含 platform/PCI/MSI/irqdomain/misc/cdev/fs/file_operations/mm/DMA/dma-buf/virtio/virtio_ring/vringh/rpmsg/remoteproc/mailbox/UIO/workqueue/timer/hrtimer/kthread/GPIO/interconnect/clk/regulator/pm/of/debugfs 等头文件，用 `-fno-eliminate-unused-debug-types` 保留全部类型：12101 个类型，**DIFFERENT = 0**，1 个 identical-with-vendor-padding（`mem_cgroup`）。`mbox_chan`、`mbox_controller`、`virtqueue`、`virtio_device`、`rpmsg_device`、`rpmsg_endpoint`、`rproc`、`pci_dev`、`msi_desc`、`irq_domain`、`miscdevice`、`cdev`、`file_operations`、`work_struct`、`timer_list`、`hrtimer` 等都在原厂 BTF 中且完全相同；家族里唯一不在原厂 BTF 的是 `struct vringh`（AP 侧用不到）。
- 全头文件扫描（`abi-sweep.sh`，4368 个头文件逐个独立编译，`logs/p0-modbuild-abi-sweep.log`，报告 `out/modbuild/abi-sweep.txt`）：见 §2.7。

### 2.7 剩余差异类型（`compat/known-abi-differences.txt`）【确认差异；“不相关”为推断但有依据】

全头文件扫描（`abi-sweep.sh`，本次重跑）：4368 个头文件中 3964 个可独立编译（404 个不能单独编译，跳过）；14981 个 struct 名里 5545 个与原厂相同、1 个 identical-with-vendor-padding（`mem_cgroup`）、5 个不同，3894 个 enum 里 3 个不同，union/typedef 无不同；其余是原厂 BTF 里没有的类型。**8 个不同类型全部在已知名单里，0 个意外**。对照：没有 0002 补丁的纯 ACK 树有 51 个不同类型（`out/modbuild/abi-sweep-pristine.txt`，上一轮）。另有 4 个同名但无共同成员、不可比的结构（`analog_parameters`、`clk`、`fq_flow`、`map_info`，都是不同子系统的私有同名结构）。

| 类型 | 差异 | 为什么与我们无关 |
|---|---|---|
| `enum __kvm_host_smccc_func` | 原厂多 4 个 pKVM IOMMU nested 调用号，其后编号整体后移 | arm64 pKVM 私有（EL2 hypervisor 与内建宿主接口），模块不可见 |
| `enum kvm_pgtable_stage2_flags` | 我们多 `KVM_PGTABLE_S2_PREFAULT_BLOCK` | 同上 |
| `enum flat_binder_object_flags`、`struct binder_node` | 原厂多 `FLAG_BINDER_FLAG_BUFFER_CHECK_SKIP`；`binder_node` 末尾多 3 个 `android_oem_data` | `drivers/android/` 私有头，只给内建 binder |
| `struct f_uac1_opts`、`struct f_uac2_opts` | 原厂多 4 个 126 字节的 alt 名字段 | USB gadget 音频 function 私有头，只给 GKI 的 usb_f_uac* |
| `struct rq`、`struct task_group` | `rq.android_oem_data1` 长度不同；`task_group` 多 `shares_min` | `kernel/sched/sched.h`，调度器私有，从不暴露给模块 |

这些头文件都不在 `include/linux` 的公共接口里，§6 的 API 家族一个也没用到它们；逐模块检查也证明我们的模块不接触它们。

## 3. MODULE_SIG_PROTECT：无符号模块能导入/导出什么【确认】

依据：ACK 源码 `kernel/module/main.c`、`signing.c`；原厂实测 `logs/p0-stock-boot-06-modsig.log`（兄弟任务）与本任务日志。

| 规则 | 条件 | 内核消息 | errno |
|---|---|---|---|
| 无符号模块可以加载 | `MODULE_SIG=y`、无 `SIG_FORCE`；`SIG_PROTECT` 时**不**打 `E`（unsigned）污点 | 无 | — |
| 树外污点 | modinfo 无 `intree=Y` | `<mod>: loading out-of-tree module taints kernel.`（污点 `O`，/proc/sys/kernel/tainted = 4096） | — |
| 导入 | 无符号模块只能导入：(a) 无符号模块的导出；(b) `permitted_symbol_imports[]`（10245 项）里的符号。Image 导出里有 107 个不在名单内；已签名 GKI 模块的 419 个导出里 355 个在名单内 | `<mod>: Protected symbol: <sym> (err -13)` | EACCES |
| 导出 | 无符号模块不得导出 `protected_symbol_exports[]`（592 项，kleaf 生成的全部 GKI 模块导出；其中 419 个由本机 system_dlkm 的已签名模块导出） | `<mod>: exports protected symbol <sym>` | EACCES |
| 重复导出（通用） | 与已加载的 Image/模块导出同名 | `<mod>: exports duplicate symbol <sym> (owned by <owner>)` | ENOEXEC |
| 签名损坏 | 带签名尾但校验失败（不论是否强制） | — | EKEYREJECTED（"Key was rejected by service"） |
| vermagic 不符 | 模块带 CRC 时只比较 release 之后的标志部分（`SMP preempt mod_unload modversions aarch64`）；兄弟任务里改了 release 的副本照样加载，改了标志的被拒 | `version magic '…' should be '…'` | ENOEXEC |
| CRC 不符 | | `disagrees about version of symbol <sym>` + `Unknown symbol <sym> (err -22)` | EINVAL |
| 符号不存在 | | `Unknown symbol <sym> (err -2)` | ENOENT |

**按名字拒绝不存在**：ACK 的模块加载代码里没有按模块名的检查。兄弟任务的实测：与 GKI 模块**同名**、只导入许可符号的无符号副本 `unsigned-virtio_blk`、`unsigned-virtio_console` 加载成功；改了名的副本（`renamed-virtio_pci`→`virtio_pcx`、`renamed-9pnet`）照样因为 *Protected symbol / exports protected symbol* 被拒，errno 是 13（EACCES）而不是 EPERM。任务说明里 "名字与受保护 GKI 模块相同 → EPERM" 的说法不成立【确认】。名字只会因与已加载模块重名而 EEXIST（通用行为）。我们的模块名都以 `psl_` 开头，check_ko 也核对不与 85 个已签名模块重名。

推论：桩导出 `msm_pcie_*`/`ipc_log_*` 合法——它们原本属于**无符号** vendor 模块，不在保护名单里；但若要替换 GKI 模块（例如自带 `virtio_rpmsg_bus`），无符号副本必然因导出受保护符号失败，只能直接使用原厂签名模块。

## 4. 加载测试（原厂 Image，QEMU virt TCG，busybox initramfs）【确认】

脚本：`test/run-load-test.sh <scenario>`（场景 = `test/scenarios/<名>.sh` + `.files`；initramfs 由 `tools/mkcpio.py` 生成，内核无 devtmpfs，`/dev` 节点按 `/sys/class/*/<名>/dev` 现场 mknod）。QEMU：`-M virt,gic-version=3 -cpu max -smp 2 -m 2G -accel tcg,thread=multi -nic none -no-reboot`，每次 5–9 秒。

| 日志 | 内容 | 结果 |
|---|---|---|
| `p0-modbuild-load-ab.log` | A、B 加载 → B 注册平台设备使 A probe → 用户态 `psl_test_user`：open/read/write/llseek/poll/ioctl（加法；work→timer→hrtimer→tasklet→irq_work→kthread→delayed work→call_rcu 链；模块→内核间接调用；A→B notifier）/mmap（fault 页与 remap_pfn_range 页）/sysfs 属性/带自定义 ops 的模块参数/debugfs seq_file → 计数器核对 → rmmod B、A | `PSL-USER: PASS`，28 类回调全部进入，卸载 OK，tainted=4096，无 CFI/版本/oops 消息 |
| `p0-modbuild-load-ab-cortex-a53.log` | 同上，`-cpu cortex-a53`（动态 SCS 改写生效） | PASS |
| `p0-modbuild-load-ab-mte.log` | 同上，`mte=on`（`kasan: … hw-tags, mode=sync`） | PASS，无 KASAN 报告 |
| `p0-modbuild-load-negative-cfi.log` | 反例：`fops->open` 类型故意写错 | `CFI failure at misc_open+0x128/0x17c (target: psl_bad_open …; expected type: 0x9829071d)` → `Kernel panic - not syncing: Oops - CFI` |

## 5. 桩路线证明【确认】

源码：`stock/stubs/psl_ipc_logging_stub/`、`stock/stubs/psl_msm_pcie_stub/`（GPL-2.0，无 vendor 代码），构建 `stock/stubs/build-stubs.sh`（`--stock-crc`）。

- `psl_ipc_logging_stub`：`ipc_log_context_create` 返回非空的静态上下文（最多 32 个，超出共用一个），`ipc_log_context_destroy` 返回 0，`ipc_log_string` 可在中断上下文调用、默认什么都不做（模块参数 `echo=1` 时用 `%pV` 打印）。三个导出的 CRC **自然**等于原厂（0x946a038b / 0x059e503c / 0x5feed93c）。
- `psl_msm_pcie_stub`：`register_event`/`err_handler_register` 返回 0 并记住登记（后者像真实现一样把 `dev` 写进 handler），`get_link_status` 返回 0 且 `*link_up = true`，`do_recovery` 返回 RECOVERED，`pm_control`/`config_access`/`remove_ep`/`rescan_ep` 无操作返回 0，`deregister`/`unregister` 忘记登记。debugfs `psl_msm_pcie_stub/registrations` 列出登记，`inject_event` 按 `p0-dep-copro_pcie.md` §6 的方式调用登记的回调（调用点 kCFI 期望 0x10b64712，与原厂回调一致）。十个导出用 `--stock-crc` 带原厂 CRC；`static_assert` 固定 `msm_pcie_register_event` 0x60 字节、`options` 在 0x58、错误处理结构 0x38 字节。
- `logs/p0-modbuild-stubs-load.log`：依次 `bd_event, trace_console, hmd_pm, copro_pm, psl_ipc_logging_stub, psl_msm_pcie_stub, copro_pcie, copro_liteipc, rpmsg_ns, virtio_rpmsg_bus, copro_virtio, copro_literpc, copro_litequeue`，**13/13 `PSL-LOAD: OK`**。copro_pcie init 打印 `copro_init++`、两次 `context "copro-pcie"/"copro-pcie-long" (50 pages, version 0) -> ok`、`copro_init--: ret 0.`；`/proc/modules` 显示 copro_pcie 被 liteipc/litequeue/literpc/virtio 引用、两个桩被 copro_pcie 引用。注册的驱动：platform `copro-platform`、`copro-ipc`、`lite-ipc`、`copro_virtio`、`copro-lite_queque`、`copro-pm`、`hmd_power_manager`，rpmsg `literpc_chrdev`、`rpmsg_ns`，virtio `virtio_rpmsg_bus`；没有 DT 节点/PCI 设备所以都没有 probe（预期）。dmesg 检查只有树外污点一行。逆序卸载 12 个成功，`trace_console` 拒绝（EAGAIN，原厂模块自身行为）。
- 反例 `logs/p0-modbuild-load-negative-crc.log`：同一桩不带 `--stock-crc`，copro_pcie 对十个符号报 `disagrees about version of symbol`，加载失败（EINVAL）。

## 6. 无符号树外模块的 API 可用性表【确认】

由 `stock/modbuild/api/make-table.sh` 生成（`api/api-families.txt` → `out/modbuild/api-availability.md`）。依据：Image 导出表、原厂模块导出表、许可名单；不可用的符号再 grep ACK 源码分类。ᴳ = `EXPORT_SYMBOL_GPL`（我们的模块都是 GPL）。"（裁剪…）" = ACK 源码里有 EXPORT，但原厂 Image 因 `TRIM_UNUSED_KSYMS` 没导出：无符号模块**无法**使用，需自行实现或绕开。

| 家族 | 无符号模块可用 | 不可用 / 未导出 |
|---|---|---|
| PCI driver | `__pci_register_driver`, `pci_unregister_driver`, `pci_enable_device`, `pcim_enable_device`, `pci_disable_device`, `pci_set_master`, `pci_clear_master`, `pci_request_regions`, `pci_release_regions`, `pcim_iomap_regions`, `pcim_iomap_table`, `pci_iomap`, `pci_iounmap`, `pci_alloc_irq_vectors`, `pci_alloc_irq_vectors_affinity`, `pci_irq_vector`, `pci_free_irq_vectors`, `pci_enable_msi`, `pci_disable_msi`, `pci_read_config_dword`, `pci_write_config_dword`, `pci_read_config_word`, `pci_find_ext_capability`ᴳ, `pci_find_capability`, `pci_device_is_present`ᴳ, `pci_rescan_bus`ᴳ, `pci_stop_and_remove_bus_device_locked`ᴳ, `pci_lock_rescan_remove`ᴳ, `pci_unlock_rescan_remove`ᴳ, `pci_save_state`, `pci_restore_state`, `pci_set_power_state`, `pci_dev_get`, `pci_dev_put`, `pci_get_device`, `pci_bus_read_config_dword`, `pci_generic_config_read`ᴳ, `pci_host_probe`ᴳ, `pci_ecam_create`ᴳ | `pci_msi_vec_count` (裁剪: ACK 源码有 EXPORT) |
| mailbox | `mbox_controller_register`ᴳ, `mbox_controller_unregister`ᴳ, `devm_mbox_controller_register`ᴳ, `mbox_chan_received_data`ᴳ, `mbox_chan_txdone`ᴳ, `mbox_client_txdone`ᴳ, `mbox_request_channel`ᴳ, `mbox_request_channel_byname`ᴳ, `mbox_send_message`ᴳ, `mbox_free_channel`ᴳ | `devm_mbox_controller_unregister` (裁剪: ACK 源码有 EXPORT), `mbox_client_peek_data` (裁剪: ACK 源码有 EXPORT), `mbox_flush` (裁剪: ACK 源码有 EXPORT) |
| virtio core | `register_virtio_device`ᴳ, `unregister_virtio_device`ᴳ, `__register_virtio_driver`ᴳ, `unregister_virtio_driver`ᴳ, `virtio_check_driver_offered_feature`ᴳ, `virtio_config_changed`ᴳ, `virtio_reset_device`ᴳ, `virtio_max_dma_size`ᴳ, `vring_new_virtqueue`ᴳ, `vring_create_virtqueue`ᴳ, `vring_del_virtqueue`ᴳ, `vring_interrupt`ᴳ, `vring_transport_features`ᴳ, `virtqueue_add_inbuf`ᴳ, `virtqueue_add_outbuf`ᴳ, `virtqueue_add_sgs`ᴳ, `virtqueue_kick`ᴳ, `virtqueue_kick_prepare`ᴳ, `virtqueue_notify`ᴳ, `virtqueue_get_buf`ᴳ, `virtqueue_get_buf_ctx`ᴳ, `virtqueue_detach_unused_buf`ᴳ, `virtqueue_enable_cb`ᴳ, `virtqueue_disable_cb`ᴳ, `virtqueue_enable_cb_delayed`ᴳ, `virtqueue_get_vring_size`ᴳ, `virtqueue_get_desc_addr`ᴳ, `virtqueue_get_avail_addr`ᴳ, `virtqueue_get_used_addr`ᴳ, `virtqueue_is_broken`ᴳ, `virtio_break_device`ᴳ | `virtio_add_status` (裁剪: ACK 源码有 EXPORT) |
| rpmsg core | `__register_rpmsg_driver`, `unregister_rpmsg_driver`, `rpmsg_create_ept`, `rpmsg_destroy_ept`, `rpmsg_send`, `rpmsg_sendto`, `rpmsg_trysend`, `rpmsg_trysendto`, `rpmsg_poll`, `rpmsg_create_channel`, `rpmsg_release_channel`, `rpmsg_register_device`, `rpmsg_register_device_override`, `rpmsg_unregister_device`, `rpmsg_find_device`, `rpmsg_chrdev_eptdev_create`, `__rpmsg_create_channel` (已签名 GKI 模块 virtio_rpmsg_bus，在许可名单) | `rpmsg_send_offchannel` (裁剪: ACK 源码有 EXPORT), `rpmsg_get_mtu` (裁剪: ACK 源码有 EXPORT), `rpmsg_set_flow_control` (裁剪: ACK 源码有 EXPORT), `rpmsg_ns_register_device` (已签名 GKI 模块 rpmsg_ns，不在许可名单：protected), `rpmsg_ctrldev_register_device` (此内核版本无此函数) |
| remoteproc | `rproc_alloc`, `devm_rproc_alloc`, `rproc_add`, `rproc_del`, `rproc_free`, `rproc_put`, `rproc_boot`, `rproc_shutdown`, `rproc_vq_interrupt`, `rproc_report_crash`, `rproc_add_carveout`, `rproc_mem_entry_init`, `rproc_of_resm_mem_entry_init`, `rproc_elf_load_rsc_table`, `rproc_elf_load_segments`, `rproc_get_by_phandle`, `rproc_add_subdev`, `rproc_remove_subdev` | `devm_rproc_add` (裁剪: ACK 源码有 EXPORT) |
| misc/cdev/class/device | `misc_register`, `misc_deregister`, `cdev_init`, `cdev_alloc`, `cdev_add`, `cdev_del`, `cdev_device_add`, `cdev_device_del`, `alloc_chrdev_region`, `register_chrdev_region`, `unregister_chrdev_region`, `__register_chrdev`, `__unregister_chrdev`, `class_create`ᴳ, `class_destroy`ᴳ, `class_register`ᴳ, `class_unregister`ᴳ, `device_create`ᴳ, `device_destroy`ᴳ, `device_register`ᴳ, `device_unregister`ᴳ, `device_add`ᴳ, `device_del`ᴳ, `put_device`ᴳ, `get_device`ᴳ, `dev_set_name`ᴳ, `devm_kmalloc`ᴳ, `devm_kfree`ᴳ, `sysfs_emit`ᴳ, `device_create_file`ᴳ | - |
| dma | `dma_alloc_attrs`, `dma_free_attrs`, `dmam_alloc_attrs`, `dma_mmap_attrs`, `dma_get_sgtable_attrs`, `dma_map_page_attrs`, `dma_unmap_page_attrs`, `dma_map_sg_attrs`, `dma_map_sgtable`ᴳ, `dma_unmap_sg_attrs`, `__dma_sync_single_for_cpu`, `__dma_sync_single_for_device`, `dma_set_mask`, `dma_set_coherent_mask`, `dma_alloc_pages`ᴳ, `dma_free_pages`ᴳ, `dma_buf_export`ᴳ, `dma_buf_fd`ᴳ, `dma_buf_get`ᴳ, `dma_buf_put`ᴳ | `dma_sync_single_for_cpu` (6.12 头文件里是 inline/宏), `dma_sync_single_for_device` (6.12 头文件里是 inline/宏) |
| mm mapping | `remap_pfn_range`, `vm_iomap_memory`, `vm_insert_page`, `vmf_insert_pfn`, `vmf_insert_mixed`, `__alloc_pages_noprof`, `__free_pages`, `get_free_pages_noprof`, `free_pages`, `vmalloc_noprof`, `vfree`, `vmap`, `vunmap`, `ioremap_prot`, `iounmap`, `memremap`, `memunmap`, `__kmalloc_noprof`, `__kmalloc_cache_noprof`, `kfree` | `vm_insert_pages` (裁剪: ACK 源码有 EXPORT), `alloc_pages_noprof` (裁剪: ACK 源码有 EXPORT), `kmalloc_trace_noprof` (此内核版本无此函数) |
| gpio provider | `gpiochip_add_data_with_key`ᴳ, `devm_gpiochip_add_data_with_key`ᴳ, `gpiochip_remove`ᴳ, `gpiochip_get_data`ᴳ, `gpiochip_generic_request`ᴳ, `gpiochip_generic_free`ᴳ, `gpiod_get`ᴳ, `gpiod_set_value`ᴳ | - |
| irq domain / irq | `irq_domain_instantiate`ᴳ, `irq_domain_create_simple`ᴳ, `irq_domain_remove`ᴳ, `irq_domain_free_irqs_common`ᴳ, `irq_create_mapping_affinity`ᴳ, `irq_dispose_mapping`ᴳ, `__irq_resolve_mapping`ᴳ, `generic_handle_domain_irq`ᴳ, `generic_handle_irq`ᴳ, `irq_domain_xlate_onecell`ᴳ, `irq_domain_xlate_twocell`ᴳ, `irq_set_chip_and_handler_name`ᴳ, `irq_set_chip_data`, `handle_simple_irq`ᴳ, `handle_level_irq`ᴳ, `handle_edge_irq`, `irq_set_chained_handler_and_data`ᴳ, `request_threaded_irq`, `devm_request_threaded_irq`, `free_irq`, `enable_irq`, `disable_irq`, `disable_irq_nosync`, `irq_set_irq_wake`, `irq_set_affinity`ᴳ | `__irq_domain_add` (此内核版本无此函数), `platform_msi_create_irq_domain` (此内核版本无此函数) |
| interconnect provider | `icc_provider_init`ᴳ, `icc_provider_register`ᴳ, `icc_provider_deregister`ᴳ, `icc_node_create`ᴳ, `icc_node_add`ᴳ, `icc_link_create`ᴳ, `icc_nodes_remove`ᴳ, `icc_std_aggregate`ᴳ, `of_icc_xlate_onecell`ᴳ, `of_icc_get`ᴳ, `icc_set_bw`ᴳ, `icc_put`ᴳ, `icc_enable`ᴳ, `icc_disable`ᴳ | `icc_node_del` (裁剪: ACK 源码有 EXPORT), `icc_node_destroy` (裁剪: ACK 源码有 EXPORT), `icc_get` (此内核版本无此函数) |
| kthread/workqueue/timer/hrtimer | `kthread_create_on_node`, `kthread_stop`, `kthread_should_stop`, `kthread_bind`, `kthread_park`ᴳ, `wake_up_process`, `alloc_workqueue`ᴳ, `destroy_workqueue`ᴳ, `queue_work_on`, `queue_delayed_work_on`, `mod_delayed_work_on`ᴳ, `cancel_work_sync`ᴳ, `cancel_delayed_work_sync`, `flush_work`ᴳ, `flush_delayed_work`, `__flush_workqueue`, `system_wq`, `system_highpri_wq`ᴳ, `init_timer_key`, `mod_timer`, `add_timer`, `timer_delete_sync`, `timer_delete`, `hrtimer_init`ᴳ, `hrtimer_start_range_ns`ᴳ, `hrtimer_cancel`ᴳ, `hrtimer_forward`ᴳ, `schedule_timeout`, `msleep`, `usleep_range_state` | `del_timer_sync` (6.12 头文件里是 inline/宏), `hrtimer_setup` (此内核版本无此函数) |
| debugfs | `debugfs_create_dir`ᴳ, `debugfs_create_file`ᴳ, `debugfs_create_file_unsafe`ᴳ, `debugfs_create_u32`ᴳ, `debugfs_create_x32`ᴳ, `debugfs_create_bool`ᴳ, `debugfs_create_blob`ᴳ, `debugfs_create_regset32`ᴳ, `debugfs_remove`ᴳ, `debugfs_lookup_and_remove`ᴳ, `debugfs_lookup`ᴳ, `seq_read`, `seq_lseek`, `single_open`, `single_release` | `debugfs_create_file_full` (此内核版本无此函数) |
| platform | `__platform_driver_register`ᴳ, `platform_driver_unregister`ᴳ, `__platform_driver_probe`ᴳ, `platform_device_register_full`ᴳ, `platform_device_register`ᴳ, `platform_device_unregister`ᴳ, `platform_device_alloc`ᴳ, `platform_device_add`ᴳ, `platform_device_put`ᴳ, `platform_get_resource`ᴳ, `platform_get_irq`ᴳ, `platform_get_irq_optional`ᴳ, `devm_platform_ioremap_resource`ᴳ, `devm_platform_get_and_ioremap_resource`ᴳ, `devm_ioremap_resource`, `devm_ioremap` | - |
| of helpers | `of_property_read_variable_u32_array`ᴳ, `of_property_read_variable_u64_array`ᴳ, `of_property_read_string`ᴳ, `of_property_read_string_helper`ᴳ, `of_find_property`, `of_get_property`, `__of_parse_phandle_with_args`, `of_count_phandle_with_args`, `of_address_to_resource`ᴳ, `of_iomap`, `of_irq_get`ᴳ, `of_irq_get_byname`ᴳ, `irq_of_parse_and_map`ᴳ, `of_reserved_mem_lookup`ᴳ, `of_reserved_mem_device_init_by_idx`ᴳ, `of_reserved_mem_device_release`ᴳ, `of_platform_populate`ᴳ, `of_platform_depopulate`ᴳ, `of_find_compatible_node`, `of_device_is_compatible`, `of_match_device`, `of_get_child_by_name`, `of_get_next_child`, `of_dma_configure_id`ᴳ, `device_property_read_u32_array`ᴳ, `fwnode_property_read_u32_array`ᴳ | `of_parse_phandle_with_args` (6.12 头文件里是 inline/宏), `of_node_put` (裁剪: ACK 源码有 EXPORT) |
| auxiliary bus | `__auxiliary_driver_register`ᴳ, `auxiliary_driver_unregister`ᴳ, `auxiliary_device_init`ᴳ, `__auxiliary_device_add`ᴳ | `auxiliary_find_device` (裁剪: ACK 源码有 EXPORT) |
| uio | `__uio_register_device`ᴳ, `uio_unregister_device`ᴳ | `__devm_uio_register_device` (裁剪: ACK 源码有 EXPORT), `uio_event_notify` (裁剪: ACK 源码有 EXPORT) |

合计： 324 个 Image 导出可用, 1 个来自已签名 GKI 模块且在许可名单（需先加载该模块）, 0 个来自无符号 vendor 模块, 1 个受保护, 28 个未导出。

要点：
- PCI：常用接口齐全；`pci_msi_vec_count` 被裁剪（可用 `pci_alloc_irq_vectors(…, 32, 32, PCI_IRQ_MSI)` 的返回值代替）。
- mailbox：控制器与客户端核心接口齐全；`mbox_flush`、`mbox_client_peek_data`、`devm_mbox_controller_unregister` 被裁剪。
- virtio：`register_virtio_device`、`vring_new_virtqueue`/`vring_create_virtqueue`、`vring_interrupt`、`virtqueue_*` 齐全——自写 virtio 传输层可行；`virtio_add_status` 被裁剪（核心内部会处理状态位）。
- rpmsg：驱动/端点/通道接口与 `rpmsg_chrdev_eptdev_create` 可用；`rpmsg_get_mtu`、`rpmsg_set_flow_control`、`rpmsg_send_offchannel` 被裁剪；`rpmsg_ns_register_device` 属已签名 `rpmsg_ns` 且不在许可名单（protected）；`__rpmsg_create_channel` 由签名的 `virtio_rpmsg_bus` 导出且在许可名单内，先加载该模块即可用。
- UIO：`__uio_register_device` 可用，但 `uio_event_notify` 被裁剪 → 需要中断通知的 UIO 用法不可行（只剩纯 mmap），改用 misc/cdev。
- remoteproc：`rproc_alloc/add/del/boot/vq_interrupt…` 可用，`devm_rproc_add` 被裁剪。
- 6.12 里是 inline/宏或已改名的（不是缺失）：`dma_sync_single_for_*`→`__dma_sync_single_for_*`、`del_timer_sync`→`timer_delete_sync`、`of_parse_phandle_with_args`→`__of_parse_phandle_with_args`、`of_node_put`（`OF_DYNAMIC=n` 时为空 inline）、`kmalloc_trace_noprof`→`__kmalloc_cache_noprof`；`__irq_domain_add`、`hrtimer_setup`、`debugfs_create_file_full` 在此版本不存在（用 `irq_domain_instantiate`/`irq_domain_create_simple`、`hrtimer_init`、`debugfs_create_file`）。替代名都已核对：在 Image 导出表且在许可名单内。

## 7. 脚本与用法

| 文件 | 作用 |
|---|---|
| `stock/modbuild/setup-ack.sh [--reset]` | 幂等：下载/校验 tarball（tree id）、恢复原厂 ABI、抽取 IKCONFIG、在卷 `psl-stageb-ack` 里解包/打补丁/配置/`modules_prepare`/装 `Module.symvers`，打印配置差异。日志 `logs/p0-modbuild-setup.log`（追加） |
| `stock/modbuild/build-ext-module.sh [--extra-symbols F] [--include D] [--stock-crc] [--no-check] <src> <out>` | 外部模块构建 + `check_ko.py` 静态核对；源码目录复制到容器临时目录构建，源码树保持干净 |
| `stock/modbuild/abi-check.sh [KO…]` | 逐模块布局检查（§2.6） |
| `stock/modbuild/abi-sweep.sh [jobs]` | 全头文件布局扫描（§2.7） |
| `stock/modbuild/api/make-table.sh` | 重新生成 §6 的表 |
| `stock/modbuild/test/build-test.sh` | 构建 A、B 和用户态测试程序（静态链接） |
| `stock/modbuild/test/run-load-test.sh <scenario>` | QEMU 加载测试；环境变量 `CPU`、`MACHINE`、`LOG` |
| `stock/modbuild/test/run-all.sh` | 以上全部按顺序执行并汇总（`logs/p0-modbuild-load-summary.log`） |
| `stock/stubs/build-stubs.sh [--natural-crc]` | 构建两个桩（`--natural-crc` 另建反例用的不改 CRC 版本） |
| `stock/modbuild/tools/` | `stock_abi.py`（ABI 恢复）、`check_ko.py`、`crc_override.py`、`kcfi_hash.py`、`kcfi_stock_scan.py`、`btf_diff.py`、`abi_sweep.py`、`api_table.py`、`mkcpio.py`、`config_diff.py`、`git_tree_hash.py`、`extract_ikconfig.py` |

给后续驱动作者：照 `stock/stubs/*` 的样子写 `Kbuild` + 源码，`build-ext-module.sh <src> <out>`；若源码目录里放 `kcfi-expect.txt`（`函数 规范类型名`），check_ko 会核对 kCFI ID；`check.txt` 里任何 FAIL 都对应一个内核会拒绝或 panic 的原因。

## 8. 局限与未解决

- 导出 CRC：复杂原型无法自然复现原厂值（§2.2）；冒充 vendor 模块导出时只能 `--stock-crc`，原型正确性靠调用点分析【确认】。我们自己模块之间互相导出导入没有这个问题。
- 原厂 BTF 里没有的类型（ABI 探针里 1042 个，多是内建代码不用的头文件类型）无法比对【确认】；只有在与原厂模块共享这类结构时才有风险【推断】。
- 被 `TRIM_UNUSED_KSYMS` 裁掉的导出对无符号模块永久不可用（§6）【确认】。
- 工具链是 Debian clang 19.1.7 而非 Android clang 19.0.1：kCFI 算法、ABI、标志一致（§2.4/2.5 已证）；代码生成细节不同，对兼容性无影响【推断】。
- 只在 QEMU 上验证；真机的 PAC 密钥、MTE 异步模式、vendor hook 行为未测【推断】。`-cpu max`（PAC 保留）、`cortex-a53`（动态 SCS）、`mte=on`（KASAN 同步）三种组合都已测【确认】。
- 原厂模块不会 probe（无 DT 节点/PCI 设备）：probe 路径的兼容性由 P1/P2 的设备模型验证。

## 9. 磁盘占用

| 位置 | 大小 |
|---|---|
| docker 卷 `psl-stageb-ack`（ACK 源码精简后 1.5G 解包 + 28M 构建树） | 约 1.4 GB |
| `cache/ack/`（tarball） | 256 MB |
| `out/modbuild/`（ABI 表、BTF、产物、initramfs） | 约 24 MB |
| `stock/modbuild/`、`stock/stubs/` | < 1 MB |

容器全部 `--rm`；没有使用 psl-stageb-* 以外的镜像/卷。
