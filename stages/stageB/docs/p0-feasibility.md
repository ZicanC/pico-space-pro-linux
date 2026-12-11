# P0 结论：原厂 GKI + 原厂 copro 模块在 QEMU 上的可行性

范围：汇总 P0 全部子任务（`p1-qemu-build.md`、`p0-stock-boot.md`、`p0-module-build.md`、`p0-dep-copro_pcie.md`、`p0-dep-copro_liteipc.md`、`p0-dep-copro_virtio.md`、`p0-dep-literpc-litequeue.md`、`p0-dt.md`、`p2-kernel-build.md`）以及对抗性评审（critic-binary-evidence、critic-emulation-feasibility、critic-completeness），给出 P0 裁决、最小集合、阻塞项、文档间矛盾的裁决、下一阶段（原厂栈对设备模型）的分步计划，以及 P3 差分测试运行器的规格。配套：`device-spec.md`（P1 设备模型规格）、`driver-plan.md`（P2 驱动计划）、`open-questions.md`（只能靠真机 / 厂商回答的问题）。
标记：【确认】= 有日志或直接证据（给出路径；关键日志行本文作者已复核）；【推断】= 推理或设计判断。

---

## 0. 裁决

| 问题 | 结论 | 证据 |
|---|---|---|
| 原厂 GKI Image 能否在 QEMU 上启动 | **能**。`-M virt,gic-version=3 -cpu max`（TCG）启动到 busybox initramfs，20 种机器 / CPU / 命令行变体全部到用户态；到 `/init` 约 1–3 s | 【确认】`logs/p0-stock-boot-01-matrix.log` |
| 原厂模块能否加载 | **能**。GKI 的 virtio / rpmsg 模块、厂商叶子模块直接加载；`qcom_ipc_logging`、`pci-msm-drv` 的真实依赖链因没有 Gunyah 装不上，换成两个自写桩后，真的 `copro_pcie`、`copro_liteipc`、`copro_virtio`、`copro_literpc`、`copro_litequeue` 连同依赖 **13/13 加载** | 【确认】`logs/p0-modbuild-stubs-load.log`（13 行 `PSL-LOAD: OK`，`copro_init--: ret 0.`） |
| copro 栈能否对仿真端点 probe | **能，已演示（P1-0，骨架端点）**。桩 + `out/dts/virt-copro.dtb` + 骨架 vivian-ep + 13 个原厂模块：32 向量 MSI 分配成功（MME = 5），`copro PCI driver probed successfully.`，CMA 绑定，唤醒 / hmd GPIO 中断挂上 PL061，5 个 liteipc 域上线，copro_virtio 注册 rsc 中断，LiteQueue 在 51 次无回复后上线，握手 120 s 超时，关机干净；无 oops / WARN / panic；拓扑 0（00:02.0）与拓扑 2（04:00.0）都通过 | 【确认】`logs/critic-emu-p10-noicount.log`、`-p10-icount-a.log`、`-p10-topo2-icount.log`、`logs/critic-emu-summary.log`（本文作者复核关键行，见 §6 P1-0） |
| copro 栈能否对仿真端点**工作** | **可行，尚未演示**。缺设备模型的寄存器 / 协议语义（骨架读 0、不发 MSI、不做 DMA）。没有发现原理性障碍 | 【推断】 |
| 自写驱动能否同时跑在主线测试内核和原厂内核上 | **能**，有约束：原厂内核上只能用"允许导入表"里的符号、不得导出受保护符号、必须用原厂签名的 `virtio_rpmsg_bus`；主线测试内核当前**缺 `CONFIG_AUXILIARY_BUS`**，须重建（§4 #8） | 【确认】`p0-module-build.md` §3–§6；`logs/critic-completeness-auxbus.log` |
| 同一内核的运行能否逐位复现 | **能**：`-icount shift=0,sleep=off -smp 1` 下，原厂内核 + 全部 copro 模块 + 骨架端点两次运行的串口日志（含 printk 时间戳）差 0 行、transcript sha256 相同 | 【确认】`logs/critic-emu-p10-icount-a.log` / `-b.log`、`logs/critic-emu-summary.log` |
| 设备级记录能否在两种内核间比较 | **规则已定，未验证**：跨内核只比规范化后的语义记录（`device-spec.md` §14.3）；尚无"原厂 vs stageb 内核同一场景"的对比，`tnorm.py` / `tdiff.py` 未写 | 【推断】 |

**原最大风险已解除**：`pci_alloc_irq_vectors(pdev, 32, 32, PCI_IRQ_MSI)` 在原厂内核 + virt ITS 上成功（`MSI@0x50 enabled=1 capable=32 (MMC=5) enabled_vectors=32 (MME=5)`，`/proc/interrupts` 有 `ITS-PCI-MSI-0000:00:02.0` hwirq 11–28）【确认】`logs/critic-emu-p10-noicount.log`。

**现在的主要风险**（按影响排序）：
1. 0xa55 走哪条路径（copro_virtio 上线时的同步读 vs MSI 11 + work）取决于时序，icount 与非 icount、不同模块顺序结果不同【确认】§5 #13；已在 `device-spec.md` §8.5 用"向量 11 解除屏蔽"门控固定为中断路径。
2. 端点自己发出的 MSI 从未经 ITS 投递过（骨架不能发 MSI；P1-0 里 32 个向量计数全 0）【确认】；P1-1 第一件事就是逐向量自测（§6）。
3. 握手对 AP 侧时序敏感：AP 早期缓存回放、模式切换无 MMIO 信号【确认 AP 行为】；规格已加防护（`device-spec.md` §6.6），全部 bring-up 在 icount 下做。
4. P3 差分的运行器、语义比较、ABI 一致性测试此前未定义；本文 §8 给出规格，尚未实现（finalize 注：P3 已实现并完成，见 `docs/p3-reference.md`、`docs/p3-diff.md` §F、`README.md`）。
5. 主线测试内核缺 auxiliary bus（P2 绑定模型的前提）【确认】。

---

## 1. 原厂内核启动

```
qemu-system-aarch64 -M virt,gic-version=3 -cpu max -smp {1|2} -m 2G -nodefaults -display none \
  -serial stdio -no-reboot -kernel <原厂 Image> -initrd <initramfs> \
  -append "console=ttyAMA0 earlycon loglevel=8" [-dtb <匹配的 virt-copro DTB> -nic none -device vivian-ep,bus=pcie.0,addr=0x2]
```
- 必须有 ITS（或 GICv2m）：`its=off` 时 QEMU 拒绝 MSI 设备【确认】`logs/p0-stock-boot-07-pci-its-off-msi.log`。
- `-nodefaults`（Debian QEMU 缺 option ROM）、`-no-reboot`（panic = QEMU 退出码 0）。**退出码 0 不代表成功**：以日志里 `psl-init: done` 且无 `Kernel panic` 判定【确认】`p0-stock-boot.md` §1。
- 内建 `CMDLINE` 以 `console=ttynull` 开头且 `CMDLINE_EXTEND=y`，必须追加 `console=ttyAMA0` 才看得到内核消息【确认】。
- KASAN HW tags 只在 `mte=on` 时生效【确认】；P3 可用它让原厂模块的越界直接报出。
- 设备模型要用固定版本 QEMU 11.1.4（`qemu/run-qemu.sh`，volume `psl-stageb-qemu`）；DTB 必须用同一组 `-machine/-cpu/-smp/-m` 生成（QEMU 不修正 DTB 里的 cpu 数）【确认】`p0-dt.md` §4。交付的 `out/dts/virt-copro.dtb` 是 `-smp 2` 版；`-smp 1` 版用 `stock/dts/make-virt-dtb.sh -P -s 1` 生成，已在原厂内核上启动并跑完 P1-0【确认】`logs/critic-emu-p10-icount-a.log`（评审的草稿 DTB 在 `out/critic-emu/virt-copro-smp1.dtb`，正式版应由 dt 负责人放到 `out/dts/`）。
- `-m` 固定为 2G：此时 32 MiB 专属 CMA 落在 0xbdc0_0000–0xbfbf_ffff，恰好在真机 SMMU IOVA 窗口 0xb000_0000–0xefff_ffff 内；`-m 1G` 或走全局 CMA 时不在【确认】`logs/critic-emu-p10-noicount.log`（`pa: 0xbdc00000`）。只是巧合，模型对窗口外地址记 `X dma-outside-iova`（`device-spec.md` §9.1）。

## 2. 哪些原厂模块能加载

| 模块 | 无 DT、无桩 | 带两个桩 | 带 virt-copro DT（无桩） | 桩 + DT + 骨架端点（P1-0） | 依据 |
|---|---|---|---|---|---|
| rpmsg_ns、virtio_rpmsg_bus（签名 GKI） | OK | OK | — | OK | 【确认】`-a-gki-virtio.log`、`stubs-load.log`、`critic-emu-p10-*.log` |
| virtio_pci(+modern/legacy)、virtio_blk、virtio_console（签名 GKI） | OK，驱动 QEMU virtio 设备（MSI-X 经 ITS） | — | — | — | 【确认】`-a-gki-virtio.log` |
| bd_event、trace_console、hmd_pm、copro_pm | OK（hmd_pm / copro_pm 只注册驱动） | OK | OK，hmd_pm / copro_pm **绑定**并投票 | OK，绑定 | 【确认】`-b1-vendor-leaf.log`、`p0-dt-boot-stock-topo0-pinned-vivian.log` |
| qcom_ipc_logging、pci-msm-drv（真） | FAIL：根因 `gh_rm_heap_manager` 向 Gunyah 要资源 -22，其后整条链 Unknown symbol | 用桩替代 | — | 用桩替代 | 【确认】`-c-pci-msm.log` |
| copro_pcie | FAIL：恰好缺 13 个符号（3 个 `ipc_log_*`、10 个 `msm_pcie_*`） | OK（无 PCI 设备 → 未 probe） | — | **probe 成功** | 【确认】`-e-copro-order.log`、`stubs-load.log`、`critic-emu-p10-noicount.log` |
| copro_liteipc、copro_virtio、copro_literpc、copro_litequeue | FAIL（级联） | OK（无 DT / 设备 → 未 probe） | — | liteipc 5 域上线、virtio 等 0xa55、litequeue 78.7 s 后上线；literpc 未 probe（无 rpmsg 通道） | 【确认】同上 |
| time_sync、copro_hdma、copro_common（参考） | FAIL（级联；time_sync 也要 ipc_log 桩） | 未测 | — | 未测 | 【确认】`-e-copro-order.log` |

签名规则：未签名模块可以加载（只打 `O` 污点）；被拒只因符号：导入了不在允许表里的符号（`Protected symbol`）或导出了受保护符号（`exports protected symbol`），errno 13（EACCES）；**与模块名无关**【确认】`logs/p0-stock-boot-06-modsig.log`（`unsigned-virtio_rpmsg_bus.ko … Protected symbol: rpmsg_ns_register_device (err -13)`、改名的 `virtio_pci` 同样被拒）。

## 3. 最小集合

### 3.1 模块与顺序（已证明可加载、可 probe 的顺序）

`bd_event → trace_console → hmd_pm → copro_pm → psl_ipc_logging_stub → psl_msm_pcie_stub → copro_pcie → copro_liteipc → rpmsg_ns → virtio_rpmsg_bus → copro_virtio → copro_literpc → copro_litequeue`【确认】`logs/p0-modbuild-stubs-load.log`、`logs/critic-emu-p10-noicount.log`（`psl-init: done: modules ok=13 failed=0`；每个 insmod 0.3 s 内返回，默认 `psl.insmod_timeout` 60 s 足够）。
另两份顺序（`stock/boot/copro-modules.order`、`modules.load` 的相对顺序）也都满足依赖，但**顺序会改变 0xa55 走哪条路径**：上表顺序里 copro_virtio 在握手线程起来约 0.45 s（icount）/ 1.19 s（非 icount）后才注册 MSI 11；`copro-modules.order` 把 copro_virtio 放在 litequeue 之后，会更晚【确认 时间戳】`logs/critic-emu-summary.log`。设备模型默认以"向量 11 解除屏蔽"门控 0xa55（`device-spec.md` §8.5），使所有顺序都走中断路径；同步读路径用场景开关专门覆盖【推断：设计】。
约束：`copro_pm` 的**设备**必须在 `copro_liteipc` probe 之前绑定（否则 `copro_pm_ipc_register` 空指针写）【确认 `p0-dep-copro_pcie.md` §7.4】；原厂签名 `rpmsg_ns`、`virtio_rpmsg_bus` 必须先于 `copro_virtio`（不能用未签名重建版）【确认】。
桩模块：`out/modbuild/stubs/{psl_ipc_logging_stub,psl_msm_pcie_stub}/*.ko`（源码 `stock/stubs/`，重建 `stock/stubs/build-stubs.sh`）。

### 3.2 桩的语义（`p0-dep-copro_pcie.md` §6、(B)）

| 桩 | 要求 | 已实现 |
|---|---|---|
| `msm_pcie_register_event`、`msm_pcie_err_handler_register` | 必须返回 0（否则 probe 失败）；后者把 `dev` 写进 handler | 【确认】`psl_msm_pcie_stub`；返回值要求经评审独立复核【确认】critic-binary [C18] |
| `msm_pcie_config_access` | 不崩（shutdown 路径必调；真模块在此空指针） | 【确认】P1-0 关机经桩打印 `config_access: rc 0 dev 0x100b allow 0 (no-op)` 后 `reboot: Power down` |
| `msm_pcie_get_link_status` | 只在唤醒 GPIO 中断处理里用（需返回 0 且 `*link_up = 1`）；probe 不需要 | 【确认】critic-binary [C18]；桩照样返回 0 / true |
| 其余 6 个 | 无操作返回 0；`do_recovery` 返回 RECOVERED | 【确认】；测重枚举 / 复位时再让 `rescan_ep` / `remove_ep` 做 `pci_rescan_bus` / 移除【推断】 |
| `ipc_log_context_create/destroy/string` | 创建返回非 NULL；`ipc_log_string` 可在中断上下文调用 | 【确认】`psl_ipc_logging_stub` |
| CRC | 与原厂导入方记录的完全一致（否则 `disagrees about version of symbol`，EINVAL） | 【确认】`--stock-crc`；反例 `logs/p0-modbuild-load-negative-crc.log` |

### 3.3 DT（`out/dts/virt-copro.dtb`，`p0-dt.md`）

必需节点【确认】：`bytedance,copro-platform`（copro_pcie 的平台半边：没有它 PCI 驱动根本不注册）、5 个 `bytedance,copro-ipc`（`ipc-domain` 1–5，域 4 `channel-count = <9>`）+ 1 个 `bytedance,lite-ipc`、`bytedance,copro-virtio` 带 `label = "a55_master_vdev"`、`bytedance,copro-lite_queue`、`bytedance,copro-pm`、`hmd_power_manager`；PCI 端点节点 `/pcie@10000000/pcie_0x400@2,0`（`reg = <0x1000 0 0 0 0>`，`memory-region` → 32 MiB CMA）。
必须**去掉**【确认】：端点的 `qcom,iommu-group`（无 IOMMU 时 BUG_ON）、平台节点的 `interconnects`（无 provider → 永久 defer）、hmd_power_manager 的 `extcon`（fw_devlink 等待）。原厂内核无 `OF_OVERLAY`，节点必须在启动 DTB 里【确认】。
日志判读：`copro_pci_init_smmu: pdev device of_node is NULL!` 在**正常**情况下也会出现（意思是"没有 `qcom,iommu-group`"）；判断 of_node 是否挂上要看 `assigned reserved memory node copro_mem_region`【确认】`logs/critic-emu-p10-noicount.log` 第 369–370 行。`p0-dt.md` §6 有一处把前者当成 of_node 缺失的症状，应更正（见报告）。

### 3.4 端点与设备模型（`device-spec.md`）

外形（骨架已有【确认】`p1-qemu-build.md` §6）：`1e93:100b`；BAR0 / 2 / 4 = 64 KiB / 16 KiB / 128 MiB 内存 BAR；MSI 32 向量 + PVM；设备放 `pcie.0` 00:02.0（拓扑 0）。
各模块"走通"所需的设备语义：

| 模块 | probe 需要 | 功能上需要 |
|---|---|---|
| copro_pcie | 只要外形（probe 不读任何寄存器做判断；P1-0 已证明）【确认】 | iATU 寄存器可读写；挂起时 CPUSS +0x238 回 3 |
| copro_liteipc | 无（各域上线只做 MMIO 写；P1-0 已证明）【确认】 | tx-ack MSI（否则每次阻塞发送 1 s 超时）；**内存模式握手由 Vivian 发起**（否则 virtio 永远起不来） |
| copro_litequeue | 无（建实例 51 次失败后照样上线：每次 1 s tx-ack 超时 + 0.5 s，共 78.7 s）【确认】`logs/critic-emu-p10-noicount.log` 8.02 s → 86.76 s | 回复 0x22231308；区域 19 可读写 |
| copro_virtio + virtio_rpmsg_bus | 无（平台驱动 probe 后等 0xa55，无超时）【确认】 | 握手 → 资源表 → 0xa55（环 2 + MSI 11）→ vq 设备端 |
| copro_literpc | 资源表里有 `rpmsg_chrdev:A55` 通道 | Vivian 地址 0 的名字服务、服务端点 |

stall 的代价：`ipc-stall on` 时 SEND 停在 1，第一次发送 1 s tx-ack 超时，之后每次发送先忙等 5000 × 1 ms 再失败【确认 AP 行为】`p0-dep-copro_liteipc.md` §3.1 #7 → stall / 离线测试一律在 icount 下跑。

### 3.5 会让原厂内核 panic（或 QEMU 中止）的输入（设备模型 / DT / 测试编排必须避开）

`PANIC_ON_OOPS=y`、kCFI 非 permissive、`UBSAN_TRAP=y`；CMDLINE 无 `panic_on_warn`【确认】：

| 触发 | 后果 | 规避 |
|---|---|---|
| 端点节点带 `qcom,iommu-group`（fastmap）而无 IOMMU | `iommu_set_fault_handler(NULL)` BUG_ON → panic | DT 去掉【确认】 |
| `copro_pm` 设备未 probe 时 liteipc probe | 空指针写 → panic | DT 有节点，先加载 copro_pm【确认】 |
| copro_virtio 节点缺 `label` | `strcmp(NULL)` → panic | DT 保留 label【确认】 |
| rsc_tbl_ready work 运行期间再来 MSI 11 | `copro_ipc_clear_ack(NULL)` → panic | `device-spec.md` §8.5 静默窗口【确认路径】critic-binary [C7] |
| 资源表 `chan_num > 9` | UBSAN trap → panic | 表用模板值（4）【确认】 |
| 资源表 `peer_domain` ∉ {1, 2, 4} | **不 panic**：申请 kick 通道失败，`failed to request ipc %d tx_kick_chan`，返回 -19，virtio 不起来 | 表用模板值（4）【确认】critic-binary [R10]（原文"≥ 7 → UBSAN trap"不成立） |
| 设备自己置状态字节 bit 2 | **WARN**（污点 W），不 panic | 模型永不写 0x170【确认】critic-binary [R12]（原文"BUG → panic"不成立） |
| V 侧向 AP 名字服务发不以 NUL 结尾（28 字节内）的名字 | fortify panic | `device-spec.md` §11.2 检查【确认】 |
| LiteQueue 回复 ≥ 29 字节 | fortify panic | 模型只回 5 字【确认】critic-binary [C21] |
| 同步 bevent 推送 60 s 无结果 | `panic()` | 握手线程在每次模块加载时都会跑一段不可停止的 `lite_ipc_init` 重试循环（`lite_ipc_pdev is NULL`，非 icount 约 60 ms，icount 约 1 ms）【确认】`logs/critic-emu-p10-noicount.log` 6.164–6.223 s；编排规则：日志出现 `ipc mode msg: msg_id 0x2223130a` 之前不做 link-down / rmmod / 关机【推断】 |
| D3hot 或 `link-down` 期间原厂代码读 BAR | QEMU 在非 D0 时卸下全部 BAR，读全 1（不 abort）；原厂解析器可能读到 status 0xff、chan_num / peer_domain / wr_idx 全 1【推断】 | P1-9 的 link-down 测试保证链路断开期间没有原厂代码解析 BAR 数据，或把 panic 记为预期结果【确认 QEMU 行为】`logs/critic-emu-qemu-source.log` |
| 模型对 `v ≥ 2^MME` 调 `msi_notify` | QEMU `assert` 中止（不是客体 panic，但整次运行作废） | `device-spec.md` §1 的 MSI 发送规则是强制的【确认】同上 |

## 4. 阻塞项（精确）

| # | 阻塞 | 现状 | 解除办法 |
|---|---|---|---|
| 1 | 32 向量 MSI 在原厂内核上能否分配 | **已解除**【确认】`logs/critic-emu-p10-noicount.log`、`-p10-topo2-icount.log` | — |
| 2 | 带桩的 copro_pcie 完整 probe 路径（CMA 绑定、wake GPIO 中断、无 iommu 组） | **已解除**（P1-0 同一次运行组合）【确认】同上 | — |
| 3 | 设备模型没有任何语义（骨架读 0、写丢弃，无 MSI / DMA） | 【确认】`p1-qemu-build.md` §9 | 按 `device-spec.md` 实现 |
| 4 | Vivian 侧协议：握手、资源表、0xa55、vq、名字服务、tracking、LiteQueue | 规格已定（含评审修订），未实现 | P1-1 … P1-8 |
| 5 | 客体用户态没有 devtmpfs / uevent helper：`/dev/lq` 在 payload 期间始终不出现（misc 270 已注册，`mdev -s` 只在 payload 之后跑）【确认】`logs/critic-emu-p10-noicount.log`（`t+80 … lq=online devlq=`） | 未改 | initramfs 在 payload 之前起常驻 `busybox mdev -d`（基础镜像的 busybox 1.37 支持【确认】）；payload / 运行器等节点出现再用（§8）。`initramfs/init` 不归本文，见报告 |
| 6 | 原厂 `literpc.so` / `lite_queue.so` 需要 bionic：`linker64` + libc / libcutils / liblog / libc++ / libm / libdl，`lite_queue.so` 还导入 `__system_property_get`【确认】`logs/critic-completeness-vendorlibs.log` | P1 用 pico-copro（**静态**链接构建，§8）；原厂库放到 P3 的 bionic 根（只在 `S/out` 下） | §8 (b) |
| 7 | P3"原厂内核 + 自写驱动"组合 | 必须用原厂签名 VRB、只用允许导入表符号 | `driver-plan.md` §1.2–1.4 |
| 8 | 主线测试内核 `6.12.58-stageb` 没有 `CONFIG_AUXILIARY_BUS`（config 0 行、System.map / Module.symvers 0 命中；原厂 `=y`、3/3 导出）【确认】`logs/critic-completeness-auxbus.log` | P2 绑定模型的前提缺失 | kernel-build 负责人在 `Kconfig.stageb` 加一个 `select AUXILIARY_BUS` 的隐藏项并重建 base / debug（见报告）；否则 `driver-plan.md` §0 的回退方案 |
| 9 | P3 差分的原生运行器、语义比较工具、内核 ABI 一致性测试 | 此前未定义；`difftest/driver.c` 只在 LD_PRELOAD 垫片 + copro-sim 下跑过，客体 initramfs 没有动态加载器【确认】`logs/critic-completeness-*.log`、`initramfs/build-initramfs.sh` | §8 规格；需指派实现者（见报告） |
| 10 | 端点自己的 MSI 投递（事件号 11–28 经 ITS）未跑过 | 骨架不能发 MSI；P1-0 计数全 0【确认】 | P1-1 第一步：逐向量自测钩子（`device-spec.md` §16 `msi-test`） |

不是阻塞、但要注意：16 MiB LiteQueue AP 实例需要专属 CMA（DT `memory-region`）或 `cma=64M`（两份配置的全局 CMA 都只有 16 MiB【确认】）；原厂 printk 前缀带厂商字段，解析日志要容忍【确认】。

## 5. 文档间矛盾与裁决

| # | 矛盾 | 来源 | 裁决 | 证据 |
|---|---|---|---|---|
| 1 | "未签名模块若与受保护 GKI 模块**同名**则被拒（EPERM）" vs "按**符号**拒绝，EACCES，与名字无关" | 前者：任务 KNOWN FACTS、`p2-kernel-build.md` §3.3 表中 `MODULE_SIG` 行与 §8 第 2 条；后者：`p0-stock-boot.md` §4、`p0-module-build.md` §3 | **后者正确**。同名未签名 `virtio_blk` / `virtio_console` 加载成功，改名的 `virtio_pci` 照样被拒 | 【确认】`logs/p0-stock-boot-06-modsig.log` |
| 2 | copro_virtio 的特性位 1<<33 是 VERSION_1 vs ACCESS_PLATFORM | `re/virtio-notes.md` §5 vs `p0-dep-copro_virtio.md` §4.2 | **ACCESS_PLATFORM**（VERSION_1 = 32）；设备是 legacy virtio | 【确认】主线 `include/uapi/linux/virtio_config.h:67,76`；critic-binary [C11] |
| 3 | AP rpmsg 缓冲 512 vs 1024 | `re/virtio-notes.md` §6 等 vs 两份 dep 文档 | **1024** | 【确认】critic-binary [C13] |
| 4 | iATU 先清 16 个区域、bit13 在 CTRL2 vs 清 32 个、bit13 在 CTRL1 | `re/lowlevel-notes.md` §3 vs `p0-dep-copro_pcie.md` §3.3 | **后者** | 【确认】critic-binary [C15] |
| 5 | 资源表通道的 AP 视角地址：Vivian DT 交换版 vs 镜像模板 | `p0-dep-literpc-litequeue.md` §1–2 vs `p0-dep-copro_virtio.md` §7.8 | **静态无法裁定**；前者应标【推断】。只影响 rpmsg 设备名。默认用模板 | 模板值【确认】critic-binary [C9] |
| 6 | 三份不同的 copro 模块加载顺序 | dep 文档 (B)、`stock/boot/copro-modules.order`、实测 | 依赖上都可行；但顺序影响 0xa55 路径（#13） | 【确认】 |
| 7 | 重复 0xa55 "重新初始化 virtio" vs work 运行中再来 MSI 11 会 panic | `re/virtio-notes.md` §3 vs `p0-dep-copro_virtio.md` §2.4 | **后者** | 【确认】critic-binary [C7] |
| 8 | kick 通道 "应为 0 或 1【推断】" vs 模板 `peer_ipc_rx_chan = 0` | `p0-dep-copro_liteipc.md` §6.2 vs `p0-dep-copro_virtio.md` §0.12 | 模板静态值 0；运行时是否改写未知 | 【确认（镜像静态数据）】 |
| 9 | 平台节点 `reg` 由 probe 消费 vs 不读 | 旧说明 vs `p0-dep-copro_pcie.md` §0.2 | **不读** | 【确认】 |
| 10 | 断电通知 msg_id、0x30530705 的通道解释 | `re/boot-notes.md` 等 vs `p0-dep-copro_liteipc.md` 更正 3–4 | **后者** | 【确认】 |
| 11 | `copro_ipc_send_msg` 导出 vs 未导出 | 旧描述 vs `p0-dep-copro_liteipc.md` §5 | **未导出** | 【确认】 |
| 12 | DT 端点拓扑默认值 04:00.0（带 `qcom,iommu-group`）vs 00:02.0 | `p0-dt.md` | 用现行 `out/dts/virt-copro.dtb`（P1-0 已用它跑通） | 【确认】 |
| 13 | "0xa55 一般在 copro_virtio 注册 MSI 11 之后才能送达 → 走中断路径" / "顺序只影响时序，不影响结果" vs 实测：按规格默认时序（解除向量 13 屏蔽后约 0.61 s 写 0xa55），非 icount 运行会在 copro_virtio 加载**之前**写入（走同步读），icount 运行在之后（走中断） | `p0-dep-copro_virtio.md` §2.3、本文旧 §3.1 vs critic-emulation | **路径取决于时序**；规格改为按向量 11 解除屏蔽门控（`device-spec.md` §8.5）。请 dep-virtio 负责人改 §2.3（见报告） | 【确认】`logs/critic-emu-summary.log` 时间表 |
| 14 | "peer_domain 0 = 本地路径、≥ 7 panic" vs 干净失败 -19 | `device-spec.md` 旧 §8.2、本文旧 §3.5 vs critic-binary | **后者** | 【确认】critic-binary [R10] |
| 15 | "设备置 status bit 2 → VRB probe BUG → panic" vs WARN | 同上 vs critic-binary | **WARN（污点 W）** | 【确认】critic-binary [R12] |
| 16 | 自写 transport 一律 `virtqueue_set_dma_premapped`、"dma-direct 下不打补丁 (b) 也满足" vs 主线 VRB 不预填 `sg_dma_address`，premapped 下描述符地址为 0 | `driver-plan.md` 旧 §5 第 4 步、§5.1(b) vs `p0-dep-copro_virtio.md` (C)5、critic-binary | **后者**；`driver-plan.md` 已改为默认不设 premapped | 【确认】主线 6.12.58 `virtio_ring.c:2795–2816`、`:366–372`、`virtio_rpmsg_bus.c:177–186`（本文作者复核） |
| 17 | "驱动要求 BAR0 ≥ 0x9000【确认】" vs 驱动不检查 BAR 大小 | `device-spec.md` 旧 §1 vs critic-binary [C16] | **不检查**；0x9000 是访问范围推出的隐含需求 | 【确认】 |
| 18 | `pdev device of_node is NULL!` 是 of_node 缺失的症状 vs 正常情况也打印 | `p0-dt.md` §6（第 353 行）vs `p0-dt.md` 第 430 行、`p0-dep-copro_pcie.md` §9 | **后者** | 【确认】`logs/critic-emu-p10-noicount.log` |
| 19 | 规格 N7"cfg 原始访问默认不记" vs 骨架 `transcript-config` 默认 true | `device-spec.md` §14.3 vs `qemu/overlay/hw/misc/vivian/vivian-ep.c:177` | 规格改为"tnorm 默认丢弃 cfg 原始行"；建议 qemu-build 负责人把默认改 false（见报告） | 【确认】 |
| 20 | LiteQueue 无回复时约 76 s 上线 vs 78.7 s | 本文旧 §3.4 vs P1-0 实测 | **78.7 s** | 【确认】`logs/critic-emu-p10-noicount.log` |

另：`p2-kernel-build.md` 的冒烟测试用 Debian QEMU 10.0.13，设备模型用固定版本 11.1.4；两者机器树只差 cpu 节点的 7 个 cache 属性【确认】`logs/p0-dt-qemu-compare.log`，P2 需要在 11.1.4 上重跑冒烟【推断】。

## 6. 下一阶段分步计划（原厂栈对设备模型）

**通用设置**（评审后修订）：
- 固定版本 QEMU（`qemu/run-qemu.sh`），`-M virt,gic-version=3 -cpu max -m 2G -nodefaults -no-reboot -nic none -dtb <匹配的 virt-copro DTB> -device vivian-ep,bus=pcie.0,addr=0x2,transcript=/stageb/out/p1/<step>.transcript`；initramfs 用 `initramfs/build-initramfs.sh`（模块清单按 §3.1，输出放 `out/` 下）。
- **每一步 bring-up 默认在 icount 下跑**：`-icount shift=0,sleep=off -smp 1 -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm` + `-smp 1` DTB。协议卡住时快约 25 倍（142.7 s 客体时间 6 s 墙钟 vs 154 s），且不受共享 VM 负载抖动影响【确认】`logs/critic-emu-summary.log`。非 icount `-smp 2` 运行作为单独的压力检查，不作为通过判据。
- 原厂参考记录与对应的 bring-up 运行用**同一种模式**录制：icount `-smp 1` 下模块加载阶段的虚拟时间比非 icount 压缩约 2.6 倍（copro_pcie insmod → LiteQueue work：0.92 s vs 2.48 s），两种模式下原厂代码的交错不同【确认】同上。
- 编排规则：日志出现 `ipc mode msg: msg_id 0x2223130a` 之前不做 link-down / rmmod / 关机（§3.5）；payload 在 `mdev -d` 起来之后运行，并等它要用的节点出现（§8 (d)）；参考运行命令行加 `norandmaps`（§8 (f)）。
- 每步证据写 `logs/p1-bringup-<NN>-*.log`，判定看日志关键行。下表"可观察"一栏的内核日志串都存在于原厂模块且 printk 可见【确认】critic-binary [C24]；出现与否是本计划要验证的【推断】。

| 步 | 设备模型新增 | 加载 / 运行 | 可观察（通过判据） |
|---|---|---|---|
| P1-0 | 无（骨架） | 桩 + 原厂模块全部（§3.1） | **已完成**【确认】`logs/critic-emu-p10-noicount.log`（基线）、`-p10-icount-a/-b.log`、`-p10-topo2-icount.log`：`copro PCI driver probed successfully.`、`--: Platform driver probed successfully.`、9 条 `inbound region[i] …`、`MSI … enabled_vectors=32 (MME=5)`、`assigned reserved memory node copro_mem_region`、5 条 `ipc domain N set to online successfully.`、`copro_virtio: rsc_tbl_ready irq registered.`、`lq failed to create AP instance`（86.76 s）、`wait for copro handshake request timeout`（128.16 s）、`psl-init: done: modules ok=13 failed=0`、`reboot: Power down`。运行脚本草稿 `out/critic-emu/run-p10.sh`，正式化见报告 |
| P1-1 | **第一件事：`msi-test` 钩子**（链路 up 后 32 个向量各发一次）；然后 iATU 语义、vspace、PL320 寄存器模式（存储、SEND = 1 → SEND = 2 + tx-ack MSI）、MSI 发送规则（`device-spec.md` §1） | 同上 | `/proc/interrupts` 中 `ITS-PCI-MSI-0000:00:02.0` 已注册向量的计数恰好各 +1、未注册的被屏蔽向量保持 pending 直到 request_irq（模型记 `msi v=… pending=1` 再 `deferred=1`）；transcript `E iatu-ready ref=ok`，原厂访问无 `iatu-miss`；内核日志**无** `wait chan (2) for tx_ack timeout`（LiteQueue 的 51 次发送都拿到 tx-ack，改为等回复超时）。注意：5 条域上线、`lite-ipc-rx` / `a55_rsc_tbl_intr` 中断名、`ipc-ack d=4 c=0 spurious=1` 在骨架上已经出现，**不能**作为 P1-1 判据【确认】 |
| P1-2 | V 侧路由 + LiteQueue AP 实例回复 + COPRO 表（含 TestQueue） | 同上（initramfs 起常驻 `mdev -d`） | 无 `lq failed to send command` / `lq failed to create AP instance`；`/sys/kernel/debug/copro_litequeue/state` = `online`，LiteQueue 在 litequeue 加载后 2 s 内上线；`/dev/lq` 节点出现；`copro_table` 列出 TestQueue；transcript `lipc.0x22231308` 命令与回复 |
| P1-3 | 握手状态机（含 `device-spec.md` §6.6 修订的防护）、内存模式环 | 同上 | `ipc mem mode handshake successfully`；transcript `hs state=done base=ap:ipcbuf size=0xc000 n=0xfe esz=0x20`；之后 (2,x) 门铃前有 SEND = 0 写；无 `X hs-*`。场景 B（信息性）：`hs-delay=0` 且 `hs-retry` 很小，观察 lite-ipc 未就绪窗口（icount 下约 1 ms，非 icount 约 50 ms【确认 时间戳】）内若缓存 ≥ 2 份请求是否导致原厂握手失败，用于验证规格的回放模型 |
| P1-4 | 资源表发布 / 解码、0xa55 规则（默认 `a55-gate=vec11`）、模型自管 MSI 锁存、vq 设备端（只回收，不投递） | 同上 | `RX rsc_tbl ready IRQ`（中断路径）、`init completed successfully`、`buf size: 1024`、`registered … (type 7)`；`/sys/bus/rpmsg/devices/` **5 项**（4 个通道 + VRB 的 `rpmsg_ctrl`）【确认】主线 `virtio_rpmsg_bus.c:952`；通道命名 `<virtio 设备>.<通道名>.<src>.<dst>`（十进制，主线 `rpmsg_core.c:632`）；transcript `vdev-status` 0→1→3→7、`vq-setup q=0/1 num=0x200 align=0x10`、`kick q=0`；**无 panic / WARN**。场景 B：`a55-gate=hs` 且 copro_virtio 最后加载 → 同步读路径（无 `RX rsc_tbl ready IRQ`，模型记 `msi v=11 deferred-drop why=consumed`） |
| P1-5 | — | + copro_literpc 绑定 | `copro_literpc init success!`、`literpc_chrdev_probe success! …: 0`；`/sys/class/literpc/literpc_ctrl0/device/name` = `rpmsg_chrdev:A55`；`/sys/class/literpc/literpc0/ept_name` = `svr-FIXED_ADDR_0`、`addr` = 0 |
| P1-6 | rpmsg 路由、LiteRPC 帧、V 侧名字服务、brpc_tracking_svr | payload：**静态链接**的 pico-copro 追踪客户端或 §8 原生运行器第 1–3 步 | transcript `rpmsg dir=a2v dst=0x0 …` + `ns side=v name=brpc_tracking_svr addr=0x406`、`trk cmd=0x23 …`、`lq op=create name=SlamDataQueue e_sz=0x190`、`trk cmd=0xa`；用户态 API 返回 0 |
| P1-7 | `produce` 钩子；位姿生产者（**默认关**） | payload：`lq_open("SlamDataQueue")`、读元素；`produce TestQueue 5/10`（溢出覆盖） | `OPEN` 返回 `映射号 << 12`；mmap 长度检查；difftest 第 7–8 步输出与 copro-sim 版一致（除 copro-sim 专有偏移，`p0-dep-literpc-litequeue.md` §10.B）。位姿另跑一次（`pose-producer=on`），用 copro-cli `pose` 按结构比较（e_sz 0x190、时间戳单调、数值有限），不按值比较 |
| P1-8 | 反向调用客户端、sim_ctl_svr（`device-spec.md` §16 的文本语义） | payload：建服务 `drv_echo`，经 sim_ctl `call drv_echo hello` | transcript `ns side=ap name=drv_echo addr=ape#k`、请求 / 回复两条 rpmsg；sim_ctl 回 `reply:…` |
| P1-9 | CPUSS PM 语义、`suspend` / `ipc-stall` / `link-down` 钩子（icount 下跑） | payload：`suspend` → WAKEUP；`ipc-stall on` 后发 lite_ipc；link-down 流程：`link-down` → sysfs remove → `link-up` → rescan | 挂起：transcript `pm op=cpuss-238` 写 1 → 读到 3 → 写 0xffffffff，`pm op=d3hot` 之后**没有** BAR 访问记录（QEMU 卸下 BAR），状态页 `suspended` = 1，WAKEUP 后 `cpuss-240` = 0xaabb；stall：`wait chan (%d) for tx_ack timeout`，之后每次发送约 5 s；rescan：新链路周期内握手与 0xa55 各一次、无 panic。早做一次 `-smp 1` icount 的挂起（同步 bevent 推送在 `-smp 1` 下的挂起路径尚未测过）【推断】 |
| P1-10 | transcript v2 全部规则、`tnorm.py` / `tdiff.py`、§8 原生运行器 | difftest 15 步全场景，icount `-smp 1` + `norandmaps` 跑两次 | 两次原始 transcript 逐字节相同 → 作为 P3 的原厂参考记录；规范化自测：同一内核 `-smp 1` / `-smp 2` / 非 icount 三种运行之间**语义 diff 为 0**（`device-spec.md` §14.3 验收）；用户态输出存档 |

P1-1 起每步都是在模型里加一层并复跑前面所有步骤（回归）。

## 7. 磁盘与运行成本（供排期）

- 原厂内核启动 + 13 个模块加载：非 icount 约 5–8 s 到 copro 栈全部加载【确认】`logs/critic-emu-summary.log`；完整 P1-0（含 120 s 握手超时与 30 s 观察）非 icount 154 s 墙钟、icount 6 s 墙钟【确认】同上。
- 协议不完整时的等待成本（客体时间）：LiteQueue 无回复 78.7 s；握手无请求 120 s；stall 后每次 lite_ipc 发送约 5 s【确认 / 推断 见 §3.4】。icount `sleep=off` 下空闲被跳过，墙钟成本小。
- 现有 docker volume：`psl-stageb-qemu` 约 362 MB、`psl-stageb-ack` 约 1.4 GB、`psl-stageb-kbuild` 约 1.66 GB【确认】各子任务报告。评审草稿：`out/critic-emu/` 2.2 MB、`out/critic-binary/` 约 4 MB（含反汇编，不分发）。本修订没有新建 volume 或大文件。

## 8. P3 差分运行器与 ABI 一致性测试（规格；finalize 注：已实现，见 `docs/p3-reference.md`、`docs/p3-diff.md`）

背景【确认】：`pico-copro/difftest/driver.c` 用 `dlopen/dlsym` 解析库 API，只在 `difftest/run.sh` 的 LD_PRELOAD 垫片（把 `/dev` 节点变成 socket）+ copro-sim 下跑过；客体 initramfs 只有 busybox-static 与 kmodload，没有 `ld-linux`、`libc.so.6`、`libdl`（`initramfs/build-initramfs.sh`）；第 15 步发 copro-sim 专有的 `state <idx> <val>`；垫片产生的 OPEN / IOCTL / MMAP / SYSFS-OPEN 记录在原生运行时不存在。pico-copro 的 `lq_open` 用 `pthread_once` 缓存一次失败的 `/dev/lq` 打开直到进程结束；控制设备 open 不重试。

规格（建议目录 `S/difftest/native/`，实现者另行指派）：
- (a) **glibc 侧**：`driver.c` 不改，按 `run.sh` 的编译参数 + `-ldl` 构建；把 `ld-linux-aarch64.so.1`、`libc.so.6`、`libdl.so.2`（取自 `psl-stageb-base:1`）与 `libpicocopro.so` 放进 `/payload/lib`，用 `/payload/lib/ld-linux-aarch64.so.1 --library-path /payload/lib /payload/copro-driver /payload/lib/libpicocopro.so /payload/lib/libpicocopro.so` 运行。copro-cli 等简单 payload 直接静态链接（`make CC=gcc LDFLAGS=-static`）。
- (b) **bionic 侧**（仅 P3，用原厂库）：最小根 `S/out/difftest/bionic-root`（`linker64` + 上述 6 个库 + 原厂 `literpc.so` / `lite_queue.so` + `__system_property_get` 所需的属性区或桩），只打进 `S/out` 下的 initramfs，不分发。
- (c) `driver-native.c`：第 1–14 步原样；第 15 步改为调用本地辅助函数，映射见 `driver-plan.md` §7.2（stall / 离线 / 挂起由 AP 内核侧真实事件触发）；去掉 `state 3 0`。
- (d) init 在 payload 之前起常驻 `mdev -d`；运行器在第 1 步前等 `/dev/literpc_ctrl0` 与 `/sys/class/literpc/literpc_ctrl0/device/name`，在第一次 `lq_*` 调用前等 `/dev/lq` 出现且状态页 +4 == 1（超时 30 s，失败即报）。
- (e) 用户态记录：用 `strace -f -X raw -e trace=openat,ioctl,mmap,read,write,close,getdents64,poll`（动态 strace 放 `/payload/lib`）代替垫片记录，再规范化 pid、fd、用户指针、LiteRPC seqno 字节。
- (f) 参考运行：内核命令行 `norandmaps`（或 payload 前写 0 到 `/proc/sys/kernel/randomize_va_space`），QEMU `-icount shift=0,sleep=off -smp 1 -seed 42`，固定 initramfs（`SOURCE_DATE_EPOCH`），模型 `pose-producer=off`。原因：pico-copro 用 `CLOCK_MONOTONIC ^ pthread_self()` 播种 `lrand48`，seqno 初值随机，pthread_self 受 ASLR 影响【确认】`pico-copro/src/literpc.c:77-82,432`。
- (g) 运行器最后经 sim_ctl 发 `echo __END__`，作为 transcript 截断标记（`device-spec.md` §14.3 N17）。
- (h) 通过判据：(a) 原厂内核 + 原厂模块、(b) stageb 内核 + 自写驱动、(c) 原厂内核 + 自写驱动三种配置下：stdout 相同、规范化 strace 相同、`tdiff --semantic` 无差异。

**内核 ABI 一致性测试**（建议目录 `S/userspace/abi-tests/`）：静态链接 C、TAP 输出，`p0-dep-literpc-litequeue.md` (C) 每条一个用例（LiteRPC 13 条 + LiteQueue 11 条），期望值抄自 (C) 文本。必须覆盖 15 步场景没碰到的行为：第二次 open → -EBUSY；未知 ioctl → -EINVAL；write 16 / 1017 字节 → -EINVAL；DESTROY 后 read → -EPIPE、poll → EPOLLERR；read 截断；`addr` = 4294967295；close 后重新 open；mmap 长度错 → -EINVAL；OPEN 未命中 → -1/EPERM；0x6c01 → -524；0x6c03；CLOSE 未命中 → -EINVAL；空名字匹配；stall 下 ioctl / mmap → -EBUSY。panic 陷阱输入（28 字节无 NUL 的名字查询、LiteQueue ≥ 29 字节回复）用模型钩子 `ns-query-raw` / `lq-reply-len`（`device-spec.md` §16）注入，**只在 (b)(c) 配置跑**（原厂模块上预期 panic）。

---

## 9. 评审后修订（2026-12-10）

依据：`out/p0-reports/critic-binary-evidence.json`、`critic-emulation-feasibility.json`、`critic-completeness.json`；本修订作者复核了 `logs/critic-emu-summary.log`、`logs/critic-emu-p10-noicount.log` 关键行、`logs/critic-emu-qemu-source.log`、`logs/critic-completeness-*.log`、`logs/critic-binary-evidence.log`，并在 `psl-stageb-kbuild` 主线源码里核对了 `virtqueue_set_dma_premapped` / `vring_map_one_sg` / `rpmsg_sg_init`，在 `out/kernel/base/config` 核对了 `AUXILIARY` 为 0 行。
- §0：probe 已演示（P1-0）；32 MSI 风险解除；跨内核可比性降为【推断】；同内核逐位复现升为【确认】（覆盖完整原厂 copro 栈）；列出新的主要风险。
- §3.1：删去"顺序不影响结果"；0xa55 路径改由模型门控。§3.2：`get_link_status` 不是 probe 必需。§3.3：of_node 日志判读。§3.4：LiteQueue 78.7 s、stall 成本。
- §3.5：peer_domain 改为 -19 干净失败；status bit 2 改为 WARN；新增 D3hot / link-down 全 1 读与 `msi_notify` 断言两行；`lite_ipc_init` 重试循环升为【确认】并给出编排规则。
- §4：阻塞 1、2 解除；#5 实测确认；新增 #8（auxiliary bus）、#9（P3 运行器 / ABI 测试）、#10（端点 MSI 投递）。
- §5：新增矛盾 #13–#20。
- §6：全部 bring-up 用 icount；参考与 bring-up 同模式；P1-0 标为完成；P1-1 判据改为需要语义的检查并以 `msi-test` 开头；P1-4 改为 5 项 rpmsg 设备与两种 0xa55 路径场景；P1-7 位姿生产者默认关；P1-9 D3hot / link-down 流程；P1-10 加规范化自测。
- §7：成本用实测值。§8：新增原生运行器与 ABI 一致性测试规格。
