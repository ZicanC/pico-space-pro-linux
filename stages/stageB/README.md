# 阶段 B：PICO Space Pro 协处理器栈的 QEMU 仿真（stageb-qemu）

> **现状（2026-12-15）：** 显示链路 B11–B18 已在模拟环境做完，B19 要等真机（[显示计划](docs/display-plan.md)）。M1、M2、M3、M4 都在模拟环境通过，结论等级是合成测试（[ROADMAP](../../ROADMAP.md)）。M3 的记录见 [B18 计划的现状一节](docs/b18-mr-plan.md)。设备模型现在用 macOS 原生 QEMU 构建和运行（[m56-macos-qemu.md](docs/m56-macos-qemu.md)），`emu` / `emu-hmd` 内核在 Builder VM 里构建（[m58-builder-kernels.md](docs/m58-builder-kernels.md)）。本地默认不用 Docker（§2.1）。当前模型身份见 `qemu/MODEL_VERSION`：`m511e-2026-12-15T06:03:59Z`，原生二进制 `20f1eda0…`。下面各节保留写作时的记录。

> **2026-12-11 瘦身：本目录现在只保留"模拟 Vivian + 配置 a"。** 按方向调整（目标是在模拟环境里跑通"从启动到显示"的全链路），自写驱动（B1–B6、B8 的驱动侧）、主线内核构建、三配置（a / b / c）对照测试及其产物已**归档到分支 `later/stage-b-c`（提交 `56c4bbf`，路径 `stages/stageB/`）并从本地删除**；本地保留的是设备模型 `vivian-ep`、QEMU 构建、配置 a（原厂内核 + 原厂模块，含可选的原厂传感器 / 时间同步模块）、相关脚本、全部文档与全部日志。
> 因此下文凡提到 `drivers/`、`kernel/`、配置 b / c、`run-b` / `run-c` / `compare` / `b6-*` / `b8-*` 步骤、`psl-stageb-kbuild` / `psl-stageb-ack` 卷的章节（§4 的 b / c 列、§11 的驱动侧、§12 的驱动侧与差分矩阵等），**内容仍然有效但对象已不在本地：见分支**。这些章节没有重写，结论与证据路径保持原样（`logs/` 一个都没删）。
> `run-all.sh` 当时只含链路步骤：`image inputs qemu dtb userspace payload tests p0 run-a a-sensor summary`（`a-sensor` = 配置 a 上加载原厂 `copro_common` / `copro_sensor` / `copro_als` 后跑 `sensor-smoke`，两遍判定确定性；不涉及任何自写驱动）。被移除步骤的函数仍留在脚本里但已不可达，脚本开头有注明。
> 2026-12-15 补：之后加了显示链路的步骤，现在默认是 15 个：`image inputs qemu dtb userspace payload tests p0 run-a a-sensor b11-frame b13-eyes b12-display b16-dfs summary`。可选步骤已全部归档到分支，`--with-debug`、`--with-faults`、`--with-b8-debug`、`--with-b6-debug` 不再可用。2026-12-14 起，`run-all.sh` 只在 `PSL_STAGEB_RUNNER=docker` 时运行，否则只打印不用 Docker 的做法（§2.1）。


范围：在没有真机的前提下，把 PICO Space Pro（"swanbox"：高通 SoC、Android 16、GKI 6.12.58-android16-6）上 AP 与字节跳动协处理器 "Vivian"（PCIe 端点）之间的整条软件栈搬进 QEMU。做了四件事：P0 证明原厂 GKI Image 与 13 个原厂 copro 模块能在 QEMU `virt` 上启动、加载、probe；P1 写出 Vivian 端点的设备模型 `vivian-ep`（寄存器、邮箱 IPC、资源表 / virtio、LiteRPC 名字服务、追踪服务、LiteQueue）；P2 写出替代原厂模块的洁净室主线风格驱动 B1–B5；P3 用同一个设备模型、同一组用户态场景做差分测试——(a) 原厂内核 + 原厂模块（参考）、(b) 主线 6.12.58-stageb + 我们的驱动、(c) 原厂内核 + 我们的驱动（ACK 路线构建）——比较用户态可见结果与规范化后的设备级 transcript，直到相同或每条差异都有依据。全部验证靠静态分析、Docker 与 QEMU（TCG）（P0–P3 时；2026-12-12 起设备模型也有 macOS 原生构建，可用 HVF，见 `docs/m56-macos-qemu.md`）；从未接触真机，从未刷机。

标记：【确认】= 有运行日志（路径在同一行）；【推断】= 判断。路径相对本目录（`S` = `WORK/stageb-qemu`）。本文是 finalize 阶段（2026-12-11）的总结，已按其后的 O-1 跟进（`docs/p3-fixes.md` §6）与 O-2 关闭（§7，key: o2-close）更新到当前状态；各阶段的细节在 `docs/`（§10 文档地图）。其后的阶段 B8（传感器通路与时间同步，2026-12-11）单列在 §11；§1 的状态表与 §2 的步骤表已加上它的行，§3–§8 仍是 P0–P3 的内容。再其后的显示 / XR 链路（**B11 取帧接口、B13 左右眼后端、B12 显示状态 RPC**，2026-12-12）单列在 **§13**。

---

## 1. 状态

> **当时的状态（2026-12-11 20:45Z，已被文首的现状取代）：B6 与 B8 到此为止**——按方向调整（链路优先：本地只保留设备模型 + 配置 a）停工，不再扩展，正在跑的测试已全部停掉。
> 最后一次**完整**的一键复现：2026-12-11 19:23–19:49Z，模型二进制 `831d5d9d…`，25 个默认步骤 + `summary` **全部通过**【确认】`logs/b6-int-run-all.log`；每步的最新状态在 `out/run-all/status/`。
> 之后又起过两次**重复性**复核，都在 `b8-compare` 处被**有意停掉**：一次 `--force` 全量（20:13–20:28Z，`image`→`run-c` 全部 PASS）、一次只跑比较步骤（20:41Z，`compare` PASS：语义 27/27、不截断 27/27、strict b-c 9/9）【确认】`logs/final-compare.log`。这两次都没有重跑 `b8-compare` / `b6-compare` / `summary`，它们 19:4xZ 的 PASS 记录仍然有效（`out/run-all/status/`）。停掉时的半写文件（`logs/final-compare.log.tmp`、`logs/b8-final-compare.log.tmp`）已删除，没有残留进程或容器。
> 停工不改变"没做 / 没验证"的清单：B6 见 `docs/b6-integration.md` §10（其中 §6 那条 icount 修复**没有**做修复前后的现象复现对照）、B8 见 §11.7 与 `docs/b8-integration.md`。B7（启动协议）**只有规格和未接线的草稿**（`docs/b7-boot-spec.md`、`docs/b7-impl.md`、`drivers/psl_vivian_boot/`、`userspace/boot-tools/`、`drivers/test/b7/`、`qemu/wip/b7/`、`scripts/b7-run.sh`），没有跑过任何端到端测试，不要当成已验证的东西。

**B6 阶段的一键复现**：本阶段的 `--force` 全量运行结果写在 §12.1 的表里与 `logs/final-summary.log`。B6 把 HDMA 通路接进了 `run-all.sh`：默认步骤从 21 个增加到 **25 个**（新增 `b6-build`、`b6-a`、`b6-b`、`b6-c`、`b6-compare`），可选步骤增加 `b6-debug`；模型 overlay 没动，但 QEMU 二进制因 `qemu/patches/0003-*.patch`（icount 时钟 warp 竞态，§12.1 与 `docs/b6-integration.md` §6）变了，`qemu/MODEL_VERSION` 重新冻结为 `b6-int-2026-12-11T19:23:54Z`（二进制 `831d5d9d…`）。换二进制后配置 b 的 170 个 P3 结果文件逐字节不变，a / c 只有 `qemu.txt` 不同。

**B8 阶段的一键复现**：`./run-all.sh`（不加 `--force`；2026-12-11 17:31–17:42Z，模型二进制 `3810083a…` = `qemu/MODEL_VERSION` 的 B8 冻结），21 个默认步骤（原有 16 个 + `b8-build`、`b8-a`、`b8-b`、`b8-c`、`b8-compare`）**全部通过**，11 分 25 秒【确认】`logs/final-run-all.log`（末尾是这次的总表）。P0–P3 的步骤在新模型、新驱动二进制上重新执行：tests 14/14（1886 项检查）、P0 13/13、run-a / run-b / run-c 全部 verdict=PASS 且逐字节确定、P3 矩阵仍是语义 27/27 PASS、不截断 27/27 IDENTICAL、strict b-c 9/9（比较选项、允许清单与 o2-close 时相同）。配置 a 的运行目录与换模型之前逐字节相同，164 个结果文件里只有 18 个 `qemu.txt`（QEMU 二进制身份）不同——B8 的模型改动对 P3 的参考 transcript 没有影响【确认】`logs/final-a-reproduction.log`；b、c 的原始 transcript 随驱动二进制变化平移（`psl_literpc` / `psl_litequeue` 多了内核态接口，`docs/b8-driver.md` §6），语义比较不变【确认】`logs/final-matrix.log`、`logs/final-{b,c}-reproduction.log`。userspace 步骤的信息行：重编的 9 个二进制里 5 个与冻结 payload 逐字节相同，`copro-cli`、`test_host`、`driver-native-static`、`libpicocopro.so` 不同（大小相同；B8 之前就存在，原因见 `docs/b8-userspace.md` §5）；冻结 payload 本身按清单校验通过，**没有重新冻结**。可选步骤 `b8-debug` 单独跑（§11.3）。o2-close 阶段的那次一键复现存为 `logs/final-run-all.2026-12-11T1125Z.log`，下一段是当时的记录。

最后一次一键复现（o2-close 阶段）：`./run-all.sh`（不加 `--force`；2026-12-11 11:18–11:25Z，o2-close 阶段，模型二进制 `dbf349d4…`），16 个默认步骤（含 summary）**全部通过**：输入没变的镜像、内核、驱动、DTB、P0 按输入戳判为 UP-TO-DATE；用户态（abi-tests 改了）、tests（比较工具改了）、run-a / run-b / run-c（payload 快照变了）、compare 实际执行；7 分 2 秒【确认】`logs/final-run-all.log`（末尾是这次的总表）。run-a / b / c 的运行目录与本阶段先用组件脚本复跑的结果逐字节相同（a 164/164、b 170/170、c 190/190 个文件）【确认】`logs/final-{a,b,c}-reproduction.log`。可选步骤随后单独跑（`./run-all.sh --only b-debug,faults,summary --log final-run-all-b-debug`，结果见 §4.4、§4.5）【确认】`logs/final-run-all-b-debug.log`。当前总表 `logs/final-summary.log`（含可选步骤；其中 "run time" 行是可选步骤那次调用的耗时）。finalize 阶段的一键复现（`--force`，10 分 50 秒）及其总表存为 `logs/final-run-all.2026-12-11T0856Z.log`、`logs/final-summary.2026-12-11T0956Z.log`，其后的幂等运行 `logs/final-run-all-idempotent.log`。

| 项 | 结论 | 证据 |
|---|---|---|
| **P0** 原厂 GKI 在 QEMU 启动、13 个原厂模块加载并 probe | **PASS**：原厂 Image 原样启动；13/13 模块（含 2 个自写桩 `psl_ipc_logging_stub`、`psl_msm_pcie_stub`）加载；`copro_pcie` probe、32 个 MSI（MME=5）、5 个 liteipc 域上线；本次复现另达到内存模式握手 | `logs/final-p0-stock.log`（本次）；`docs/p0-feasibility.md`、`docs/p0-stock-boot.md`、`docs/p0-module-build.md`、`logs/p0-modbuild-stubs-load.log` |
| P0 ACK 路线（原厂内核上加载自编模块） | **PASS**：ACK `android16-6.12.58_r00` + stock-compat 补丁 + 从原厂 Image 恢复的 `Module.symvers`；`check_ko` 核对 vermagic、模块布局、导入 CRC、kCFI id、保护规则 | `docs/p0-module-build.md`；`logs/final-ack.log` |
| **P1** 设备模型 `vivian-ep`（34 个文件，约 10.5 kLOC C，其中 .c 8.8 kLOC） | **PASS**：CORE / VIRTIO / SERVICES 三层合入；`-Werror` 0 警告；冻结为 `qemu/MODEL_VERSION`（overlay `ea10d38f…`，二进制 `dbf349d4…`）；10 个 qtest 运行 + svc-unit + tools-selftest 共 1553 项检查全过 | `logs/final-qtest-summary.log`（本次）、`logs/final-qemu.log`；`docs/device-spec.md`、`docs/p1-merge.md`、`docs/p3-reference.md` §11 |
| — CORE（`vivian-ep/log/hooks/vspace/dw/mbox/ipc/pm`） | PASS：skel 121、iatu 101、mbox 129、ipc 161、hooks 46、selfdma 17 | 同上 |
| — VIRTIO（`vivian-rsc/vq/rpmsg`） | PASS：virtio 195（ring kick）+ 195（hook kick） | 同上 |
| — SERVICES（`vivian-literpc/svc-tracking/svc-simctl/lq`） | PASS：literpc 167、lq 145、svc-unit 163（ASan + UBSan） | 同上 |
| P1 运行器、initramfs、用户态、bionic root | PASS：`stock/bringup/run-{stock,mainline}.sh`（确定性配方 `--icount`）；`userspace/build.sh`（pico-copro 副本、driver-native、abi-tests 39 例、copro-cli、strace）；原厂 bionic `literpc.so` / `lite_queue.so` 在客体里直接运行（不用 LD_PRELOAD 模拟器） | `logs/final-userspace-build.log`、`logs/final-bionic-build.log`；`stock/bringup/README.md`、`userspace/README.md`、`userspace/bionic/README.md` |
| P1 比较工具 | PASS：`tnorm.py` / `tdiff.py`（N1–N18 + 修复阶段规则 + O-2 的 N12 批处理容差）、`difftest/compare.sh` + `payload-norm.py`（U1–U5）+ `uallow.py`；tools-selftest 113、compare 用例 13（12 PASS + 1 SKIP：P1 中间产物已清理）、用户态规范化自测 14、变异自测 27/27 | `logs/final-qtest-tools-selftest.log`、`logs/final-tools-compare.log`、`logs/final-selftest-p3ab.log`、`logs/final-mutations.log` |
| **P2** 洁净室驱动（约 8.8 kLOC，其中 1.2 kLOC 是主线 VRB 副本；GPL-2.0） | **PASS**：主线 base / debug（`W=1 C=1`、`WERROR`、`KMI_STRICT`）与原厂目标（`check_ko` 0 FAIL、CRC 自检）三套都编过，重编逐字节相同 | `logs/final-drivers-{mainline,mainline-debug,stock}.log`；`docs/driver-plan.md`、`docs/p2-bringup.md`、`docs/p2-kernel-build.md` |
| — B1 `psl_vivian_pci` | PCI 父设备、9 个 iATU 窗口、32 MSI、auxiliary 子设备、DMA 上下文、`.shutdown` | `drivers/psl_vivian_pci/` |
| — B2a `psl_vivian_mbox` / B2b `psl_liteipc` | 主线 mailbox 框架（每域一个控制器）+ 内存模式握手；lite_ipc msg_id 路由 | `drivers/psl_vivian_mbox/`、`drivers/psl_liteipc/` |
| — B3 `psl_vivian_virtio` (+ `psl_virtio_rpmsg_bus`) | virtio transport、资源表、0xa55；主线 VRB 副本 + 1024 字节缓冲补丁（只用于 b） | `drivers/psl_vivian_virtio/`、`drivers/psl_virtio_rpmsg_bus/` |
| — B4 `psl_literpc` | `/dev/literpc_ctrl<N>` / `/dev/literpc<M>` 兼容字符设备 + AP 地址 0 的名字服务 | `drivers/psl_literpc/` |
| — B5 `psl_litequeue` | `/dev/lq` 兼容驱动（状态页、COPRO / AP 表、AP 实例） | `drivers/psl_litequeue/` |
| **P3** 差分矩阵（9 个运行名 × a-b / a-c / b-c） | **PASS**：语义 27/27 PASS；含关机拆除的不截断比较 27/27 IDENTICAL；strict b-c 9/9 PASS（a-b、a-c 的 strict 只差 D6）；a、b、c 每个运行名两次逐字节相同。N12 通知批处理计数按 O-2 规则用容差：4 对的被容忍差值作信息列出（scenario-vendor a-b、a-c：vq0 kick 与 kick 字 a 18 / b 19；abi-exhaustive a-b a 25 / b 24、b-c 24 / 25），其余计数与允许清单精确。本次一键复现与本阶段复跑逐字节相同 | `logs/final-matrix.log`、`logs/final-{a-determinism,b-final,c-final}.log`、`logs/final-{a,b,c}-reproduction.log`；`logs/p3-fix-summary.log`；`docs/p3-diff.md` §F、`docs/p3-fixes.md` §7 |
| P3 生命周期 `stack`（b、c） | PASS：115/115，两次逐字节相同 | `out/p3/{b,c}/stack/serial.log`、`logs/final-{b,c}-final.log` |
| P3 调试内核（b，KASAN / KFENCE / lockdep / kmemleak / DMA-API / UBSAN） | **PASS**：6 个运行名 × 2 次全部 verdict=PASS、6/6 逐字节确定；与 a 比较 5/5 PASS（scenario-static、scenario-vendor、cli、abi-common、abi-disruptive，后者用户态只差 U-1）；abi-disruptive-debug 39 例 0 not ok；stack-debug **118/118**，kmemleak 0、DMA-API 0、debug_locks 1；无 KASAN / KFENCE / lockdep / UBSAN 报告（o2-close 的 b-debug 步骤，32 分 18 秒）。**O-1 已关闭**（o1-fix）：原 lr18 失败是测试侧竞争——lr16 rescan 后 abi-tests 只等 sysfs，在常驻 `mdev -d` 建出 `/dev/literpc_ctrl0` 之前（调试内核上 uevent 后 44–72 ms）就打开，ENOENT；同一时刻按 sysfs 设备号建的私有节点打开成功，驱动无问题【确认】；abi-tests 改为等节点 major:minor 与 sysfs `dev` 一致（o2-close 另等 `/dev/lq`） | `logs/final-bd-final-debug.log`、`logs/final-cmp-a-bd-*.log`、`logs/final-run-all-b-debug.log`（本次）；O-1：`logs/p3-o1-diag-summary.log`、`docs/p3-fixes.md` §6；O-2 阶段复跑 `logs/p3-o2-bd-final-debug.log` |
| **B8** 传感器通路 + 时间同步（§11） | **PASS**：5 个运行名（`sensor-abi`、`sensor-timer`、`cli-imu`、`cli-timesync`、`tsync-abi`）× a / b / c × 2 次，30/30 verdict=PASS、每个配置 5/5 逐字节确定；用户可见输出 15/15 对逐字节相同；语义 transcript 15/15 IDENTICAL（没有为 B8 新增允许清单项，批处理容差未用到）；strict b-c 4/5（`tsync-abi` 只差场景命令在启动序列里的位置）；B8 变异自测 17/17；调试内核（b）5/5、内核无报告 | `logs/b8-final-matrix.log`、`logs/b8-final-run-{a,b,c}.log`、`logs/b8-final-{a,b,c}-determinism.log`、`logs/b8-final-mutations.log`、`logs/b8-final-debug.log`；`docs/b8-integration.md` |
| — B8 设备模型（`vivian-svc-sensor`、`vivian-tsync`） | PASS：overlay 38 个文件，冻结为 build_id `b8-2026-12-11T16:23:39Z`（二进制 `3810083a…`）；qtest sensor 112、tsync 74，svc-unit 294（含传感器服务）；默认被动，P3 参考 transcript 不变 | `logs/final-qtest-summary.log`、`logs/final-a-reproduction.log`；`docs/b8-model.md` |
| — B8 洁净室驱动 `psl_copro_sensor` / `psl_copro_als` / `psl_time_sync` | PASS：三个目标都编过（共 33 个 .ko），可选模块、不进默认模块表；与原厂的差分见上；b、c 另有链路周期 / 模块重载测试（`sensor-cycle` 21/21、`tsync-abi` own + rebind 32/32） | `docs/b8-driver.md`、`docs/b8-timesync-driver.md`；`logs/b8-ts-peer-compare.log` |
| **B6** HDMA 引擎 + "主线 `dw-edma` 能否直接用"（§12） | **PASS**：原厂 `copro_hdma.ko` 在模型上加载并 probe（H1，无桩、无 DT）；**主线 `dw-edma` 0 行改动** + 281 行 glue 即可驱动同一个引擎（唯一的平台不符是 multi-MSI 的 12 行 `msi_msgdata` 修正）；H12 差分 4 个公共运行名 × a / b / c × 2 次全 PASS 且逐字节确定，`xfer` / `conc` 的用户输出三配置逐字节相同、语义 transcript 在 `xfer` / `conc` / `errors` 上 9/9 IDENTICAL，`errors` 的 a↔主线差异等于记录在案的期望差异；**未新增允许清单项**；变异自测 18/18；真实差异 7 条（F1–F7，含原厂把中止 / 丢中断报成成功、小非对齐缓冲搬错地址）；顺带读出主线两处缺陷（待上游核实） | `logs/b6-final-matrix.log`、`logs/b6-final-run-{a,b,c}.log`、`logs/b6-final-{a,b,c}-determinism.log`、`logs/b6-final-mutations.log`、`logs/b6-a-h1-probe.log`；`docs/b6-integration.md` |
| — B6 设备模型（`vivian-hdma`）与 AP 侧驱动 | PASS：模型 overlay 40 个文件（B6 冻结，本阶段**未改**）、qtest 173 + svc-unit 56 项；`psl_dw_edma`（主线逐字节副本 3061 行）+ `psl_vivian_hdma`（glue）+ `psl_hdma_test`（通用 dmaengine 客户端），三个目标都编过，可选模块、不进默认模块表 | `docs/b6-model.md`、`docs/b6-driver.md` |
| **B11 / B13 / B12** 显示链（§13） | **PASS**：一次客体启动把"合成器画帧 → 模型取帧 → 左右眼后端 → 显示状态 RPC"串起来；三步各自的客体运行都 verdict=PASS，qtest 从 16 个增到 21 个（M4 回放和 B18g 修正后 2801 项检查，含各生成器的自检），`run-all.sh` 默认步骤 13 → **14**，全部通过。B14 跟进（§13.5）：输入侧故障注入 `frame-inject`、`emu-hmd` 的替身模块、§3.2 的 CRC 笔误 | `logs/b11-*`、`logs/b13-*`、`logs/b12-*`；`docs/b11-frame-interface.md`、`docs/b13-eye-backend.md`、`docs/b12-display-rpc.md` |
| — B11 取帧接口（`vivian-frame`） | PASS：挂在虚拟显示适配器的刷新事件上（不是 `screendump`，原有截图测试不受影响）；帧号画在像素里（8 字节标记带 + CRC-8），证据表 `frames.csv`；离线回放一帧可独立复核；qtest frame 组（100 项）+ `userspace/tools/frame-mark.py decode` 两条独立解码路径；**输入侧故障注入 `frame-inject=drop:N\|replay:N`**（默认关闭，§13.5） | `docs/b11-frame-interface.md`（§8 是 devtools 对接清单）；`scripts/b11-run-frame.sh` |
| — B13 左右眼后端（`vivian-eyes`） | PASS：独立 CPU 后端模拟解压后的 DSI RX 与屏输出，产出左右眼两路；输入与左右输出及帧号都保存；插入可见测试标记后只有输出变化；**拆掉后端或重放旧帧时新测试失败，原有截图测试仍通过**（`nobackend:DETECTED stale:DETECTED`）；分眼方式、旋转、alpha 全部标为假设 | `docs/b13-eye-backend.md`；`scripts/b13-run-eyes.sh`、`scripts/b13-judge.py` |
| — B12 显示状态 RPC（`vivian-svc-display` + `psl_bddisplay` 替身） | PASS：VstService / XrDisplay LiteRPC 仿真（服务地址 0x414）+ AP 侧 `/dev/bd_display0` 替身与 `psl-vst-ap`；开屏 / 关屏 / 重复请求 / 开机闸门超时 / 恢复都重放过；记录 `0x5003` 参数与实际帧尺寸（`frame-check … match=1`）；**关屏后不误报新帧**（`frame-gate=display`，实测 `recorded=[1,3]`，关屏期间 1319 次刷新全部 `drop:display-off`）；6 个返回码**全部标明是模型自定、未证实**；compositor 的 `psl-bddisplay` 原样编译，有节点走通两个 ioctl、无节点仍按原样退出 3 | `docs/b12-display-rpc.md`；`scripts/b12-build-ap.sh`、`scripts/b12-run-display.sh` |
| — 开发工具镜像 `psl-emu-vivian-qemu:1` | **最后一次重编在 B14 之后**（2026-12-12，`e8e1df8b3f84`，模型 `b14-2026-12-12T06:14:40Z`；历史版本留了 tag `pre-b14` = `868a30f85baf`、`pre-b11` = `1324d822cf18`）：每次都用 `docker/compare-emu-qemu.sh --old <上一版>` 核对——属性只增不减（B12 那次 +26 个，B14 那次只 +`frame-inject`），不带这些属性时两边 `verify-emu-qemu.sh` 各 14 PASS / 0 FAIL、带客体启动时设备 transcript 逐字节相同，新镜像能真的取到帧（QMP 回放一帧，`in=1`）。2026-12-12 起（M5.8，`0d788ed`）macOS 上 `psl emu` 默认原生运行，带模型的后端用 `out/macos/qemu-system-aarch64`；这个镜像只给 `psl emu --runner docker` 和 CI 用（`docs/ci.md`“本地还调用 Docker 的地方”） | `docker/compare-emu-qemu.sh`（可复跑）；`logs/b12-devq-compare/` |
| — B6 `b8-c` 偶发不确定性 | **已修**：`-icount … sleep=off` 下虚拟时钟 warp 在 vCPU 片段未计入指令计数时多跳一段宿主相关的量 → 客体 `CLOCK_MONOTONIC` 播种的 LiteRPC 随机 seqno 变化（其余一切不变，人为注入偏移可完全同形复现）。`qemu/patches/0003-*.patch` 15 行关掉该窗口；确定性判定未放宽 | `docs/b6-integration.md` §6、`logs/b6-int-flake-evidence.txt` |
| P3 故障 / 生命周期测试 | PASS：开机 IPC stall 8/8 恢复、ipcstall 29/29、apmap 19/19、devorder 4/4 ×3、lr16obs（a 的 2 个 FAIL 是原厂行为） | `logs/p3-fix-tests-summary.log`、`docs/p3-fixes.md` §3.3；o2-close 的 faults 步骤 19 个运行复跑结果相同 `logs/final-faults-summary.log` |

开放项（全部写明原因，见 §6–§8）：**O-1 已关闭**（测试侧竞争，abi-tests 已修，`docs/p3-fixes.md` §6；同类的 lq01 潜在竞争也已关，§7.3）；**O-2 按规则关闭**（`docs/p3-fixes.md` §7：通知批处理计数不属可观测契约，P3 比较对 N12 批处理类用容差 max(1, 5 %)、两侧非 0，差值作信息列出，R-6 精确允许被取代；已知盲点：差 1 个批处理通知查不出，见 §6）。剩余：A5（洁净室边界：已决定保留代码并写明边界，上游前需重写 B3/B4/B5，见 §5）；PM / 挂起不在 P3 范围；-smp 2 调试周期未跑；原厂内核无调试变体；coccinelle 未跑；B1 全局 CMA 回退在原厂内核上未测。B8 的开放项（真机未知量、没覆盖的场景）单列在 §11.7。

另：o2-check 发现一个**早于 O-2 的潜在缺口**（不影响当前 27/27）：`tdiff-allow.txt` 的 count 项按位置（side=a 指第一个记录）而不是按配置对生效，`compare.sh` 只把 `--pair` 传给用户态允许清单、没传给 tdiff；因此在 b-c 比较里，D6/R-4 那几条 side=a 的计数项理论上会放过 c 少一次 tx-ack MSI 22 或 (4,2) ipc-ack。真实 b-c 矩阵 9 个比较一条都没用到。修法：count 项按配置对限定，或 b-c 不用允许清单（`logs/p3-o2-check-mutations.log`）。

---

## 2. 怎么运行

### 2.1 前提
- 只在走 Docker 版时需要（`PSL_STAGEB_RUNNER=docker`，CI 用这个）：macOS 或 Linux 主机，`bash`（3.2 可用）、`python3`、Docker（Docker VM ≥ 4 核 / 6 GiB；本项目在 10 核 / 7.75 GiB 的共享 VM 上跑，构建 `-j4`、QEMU `-smp 1`）。工具镜像 `psl-stageb-base:1` 缺失时由 `docker/Dockerfile.base` 构建（Debian trixie、clang-19、gcc-14）。本地默认的原生做法见下一条。
- 2026-12-14 起本地默认不用 Docker（M5.8）：`env.sh` 里的 `docker`、`drun`、`ensure_base_image` 只在明确选了 Docker 时才运行（`PSL_STAGEB_RUNNER=docker`，或构建脚本原来的 `PSL_BUILD_BACKEND=docker`）；否则打印不用 Docker 的对应并以退出码 2 结束：QEMU 和 `vivian-ep` 用 `qemu/build-qemu-macos.py` 原生构建，设备模型测试用 `qemu/test/run-native.py`，内核、驱动和导出用 `psl build system`（Builder VM），带模型的设备用 `psl simtest --backend vivian-qemu`。`stock/dts/make-virt-dtb.sh` 在宿主上直接运行（`-P` 用原生构建的固定版本 QEMU，DTB 与容器里生成的逐字节相同）。原厂内核、原厂模块和 ACK 的研究（P0、P3 的原厂内核运行、`stock/`）、SERVICES 主机单测 `qemu/test/svc-unit/run.sh`、只经 `drun` 的其他旧构建和测试（`userspace/` 下除 `dfs/` 以外的构建、`initramfs/`、`qemu/test/` 的 smoke 和 mechanism 测试等）以及下面的 `run-all.sh` 只有 Docker 版本。CI（`.github/scripts/stageb-ci.sh`）设 `PSL_STAGEB_RUNNER=docker`。
- 原厂固件提取物（只在构建 / 运行时按路径引用，`env.sh` 可改）：
  - `PSL_BOOT_DIR=WORK/6.3.1-b19307/boot`（`boot/kernel` = 原厂 GKI Image）
  - `PSL_FS_DIR=/Volumes/psl-casefs/6.3.1-b19307/fs`（`vendor_dlkm`、`system_dlkm`、`vendor/lib64`、`system_ext/lib64`；大小写敏感卷）
  - `PSL_APEX_DIR=/Volumes/psl-casefs/6.3.1-b19307/apex/com.android.runtime`（bionic libc / linker，只在构建 bionic 程序时用）
  - `PSL_KERNEL_TARBALL=WORK/stageA/cache/kernel/linux-6.12.58.tar.xz`（+ `.tar.sign`）
- 缓存（缺失时下载并校验）：`cache/qemu/qemu-11.1.4.tar.xz`（固定 SHA-256 + OpenPGP 签名）、`cache/ack/android16-6.12.58_r00.tar.gz`（按 git tree id 校验）。
- 磁盘：空闲 ≥ 10 GiB（`run-all.sh` 检查）；完整从零构建约需 docker volume 3.3 GB + 工具镜像 1.8 GB + `out/` 0.6 GB。
- 时间：所有产物已存在时 `./run-all.sh --force` 约 11 分钟（finalize 实测 10 分 50 秒）、不加 `--force` 且输入没变约 1 分钟（payload 变了要重跑三种配置时约 7 分钟，o2-close 实测 7 分 2 秒）；从零开始另加 QEMU 构建约 3 分钟、两个内核各 4–9 分钟（`docs/p2-kernel-build.md`）、ACK 下载与准备约 10–20 分钟【推断，视网络】。

### 2.2 一条命令
以下命令要 `PSL_STAGEB_RUNNER=docker`（2026-12-14 起）。`--with-*` 的三行对应的步骤，以及 `--only run-b` 里的 `run-b`，已归档到分支 `later/stage-b-c`，main 上不再可用。
```
./run-all.sh                 # 幂等：输入没变的步骤显示 UP-TO-DATE 并跳过
./run-all.sh --force         # 忽略 run-all 自己的跳过判断（内核 / QEMU / ACK 仍按各自脚本的输入戳跳过）
./run-all.sh --list          # 步骤表与上次结果
./run-all.sh --only run-b    # 只跑某些步骤（逗号分隔）；--from STEP 从某步继续
./run-all.sh --with-debug --with-faults   # 另跑可选步骤：b 调试内核（约 45 分钟）、故障测试（约 1 分钟）
./run-all.sh --with-b8-debug              # 另跑可选步骤 b8-debug：B8 的 5 个运行名在调试内核上各一次（§11）
./run-all.sh --with-b6-debug              # 另跑可选步骤 b6-debug：B6 的 4 个运行名在调试内核上各一次（§12）
./run-all.sh --rebuild-payload            # 从构建产物重组冻结的 P3 payload 快照（默认只按清单校验；启动文件逐字节相同时保留原清单）
./run-all.sh --log NAME                   # 控制台日志改为 logs/NAME.log
```
遇到失败即停，打印该步日志路径与末 25 行，并提示 `--from <步骤>` 续跑。控制台 → `logs/final-run-all.log`（部分运行 → `final-run-all-partial.log`）；每步 `logs/final-<步骤>.log`（B8 的步骤：`logs/b8-final-build.log`、`b8-final-run-{a,b,c}.log`、`b8-final-compare.log`、`b8-final-debug.log`；B6 的步骤同形：`logs/b6-final-*.log`）；总表 `logs/final-summary.log`（每步 PASS/FAIL/UP-TO-DATE、耗时、日志、P3 矩阵、确定性、复现核对、总时间、磁盘）。运行器自己的状态在 `out/run-all/`（时间戳 / 输入指纹、步骤状态、运行目录指纹）。

### 2.3 步骤与对应的组件脚本（`run-all.sh` 只调用这些脚本）

| 步骤 | 组件脚本 | 产物 / 日志 |
|---|---|---|
| image | `env.sh ensure_base_image`（`docker/Dockerfile.base`） | `psl-stageb-base:1` |
| inputs | 检查原厂提取物、tarball、docker、磁盘 | `logs/final-inputs.log` |
| qemu | `qemu/fetch-qemu.sh`、`qemu/build-qemu.sh`、`qemu/test/p3/model-version.sh --check` | volume `psl-stageb-qemu`；`logs/final-qemu-build.log` |
| kernel | `kernel/build-kernel.sh base`、`… debug` | `out/kernel/{base,debug}/Image` |
| ack | `stock/modbuild/setup-ack.sh`、`stock/stubs/build-stubs.sh` | volume `psl-stageb-ack`、`out/modbuild/`、`out/modbuild/stubs/` |
| drivers | `drivers/build.sh mainline`、`DEBUG=1 drivers/build.sh mainline`、`drivers/build.sh stock`（B8 起都带 `TSYNC=1`：`psl_copro_sensor`、`psl_copro_als`、`psl_time_sync` 一起构建，但不进默认的 `modules.list`） | `out/drivers/{mainline,mainline-debug,stock}/`、`modules.list` ×3（+ `modules-sensor.list`、`modules.tsync.list`、`modules-b8.list`） |
| dtb | `stock/dts/make-virt-dtb.sh -P [-s 1] [-D PSL_PCI_TOPO=2]`（`--force` 时重生成到临时目录并逐字节比较） | `out/dts/virt-copro{,-smp1}.dtb`、`out/bringup/dts/virt-copro-topo2-smp1.dtb` |
| userspace | `userspace/tools/copy-pico-copro.sh --check`、`userspace/build.sh`、`userspace/bionic/build-root.sh` | `out/userspace/`、`out/bionic/` |
| payload | `scripts/p3-payload.sh check`（或 `rebuild`：快照 + `qemu/test/p3/build-p3-payload.sh`、`build-abi-common.sh`、`build-fix-payload.sh`） | `out/p3/a/payload/` + 4 个清单 |
| tests | `qemu/test/run-all.sh final-qtest 3`（10 个 qtest + svc-unit + tools-selftest）、`qemu/test/tools-selftest/run-compare.sh` | `logs/final-qtest-*.log` |
| p0 | `stock/bringup/run-stock.sh --icount --wait 40 --expect …`（5 个必须命中的行） | `logs/final-p0-stock.log` |
| run-a | `qemu/test/p3/ref-a-run.sh NAME 1\|2`（9 个名字）+ `qemu/test/p3/determinism.sh` | `out/p3/a/<名字>/`、`logs/final-a-*.log` |
| run-b | `drivers/test/p3/final-b.sh --payload-root out/p3/a/payload <9 个名字> stack` | `out/p3/b/<名字>/`、`logs/final-b-final.log` |
| run-c | `drivers/test/p3/final-c.sh <9 个名字> stack` | `out/p3/c/<名字>/`、`logs/final-c-final.log` |
| compare | `difftest/compare.sh --pair P --name N`（语义 = 判定；`--strict` 信息；默认 N12 批处理容差，O-2）、`qemu/test/tdiff.py --semantic --no-cut --batch-tolerance`（信息）、`difftest/selftest-p3ab.sh`、`difftest/selftest-mutations.py` | `logs/final-cmp-<对>-<名字>[-strict\|-nocut].log`、`logs/final-matrix.log` |
| b-debug（可选） | `final-b.sh --variant debug …` + `compare.sh --pair a-bd`（5 个运行名，含 abi-disruptive） | `out/p3/b/<名字>-debug/`、`logs/final-bd-final-debug.log`、`logs/final-cmp-a-bd-*.log` |
| faults（可选） | `drivers/test/p3/fix/build-ft.sh`、`drivers/test/p3/fix/queue.sh -j 4 …`（19 个运行，`FIX_TAG=final`） | `logs/final-faults-summary.log` |
| b8-build | 检查三份 `modules-b8.list`（drivers 步骤产出）、`userspace/build.sh --tsync-tests`（过期时）、核对 payload `out/userspace/payload/b8` | `out/b8/tsync/bin/tsync-abi`；`logs/b8-final-build.log` |
| b8-a / b8-b / b8-c | `scripts/b8-run.sh <配置> <运行名> 1\|2`（5 个运行名 × 2 次，同时最多 4 个 QEMU）+ 两次运行逐字节比较 | `out/b8/final/{a,b,c}/<运行名>/`、`logs/b8-final-{a,b,c}-<运行名>[-rep2].log`、`logs/b8-final-{a,b,c}-determinism.log` |
| b8-compare | `difftest/compare.sh --pair P --name N`（语义 = 判定；`--strict` 信息）、`difftest/selftest-b8-mutations.py` | `logs/b8-final-cmp-<对>-<运行名>[-strict].log`、`logs/b8-final-matrix.log`、`logs/b8-final-mutations.log` |
| b8-debug（可选） | `scripts/b8-run.sh bd <运行名>`（5 个运行名 × 1 次，调试内核） | `out/b8/final/bd/<运行名>/`、`logs/b8-final-bd-<运行名>-debug.log` |
| b6-build | `HDMA=1 [DEBUG=1] drivers/build.sh {mainline,stock} psl_dw_edma`（过期时；主线 `dw-edma` 副本 + glue + 客户端）、`stock/hdma-test/build.sh`（配置 a 的客户端，ACK 路线） | 三份 `modules-hdma.list`、`out/b6/hdma-test/…/psl_copro_hdma_test.ko`；`logs/b6-final-build.log` |
| b6-a / b6-b / b6-c | `scripts/b6-run.sh <配置> <运行名> 1\|2`（a 5 个、b / c 4 个运行名 × 2 次，同时最多 4 个 QEMU）+ 两次运行逐字节比较 | `out/b6/final/{a,b,c}/<运行名>/`、`logs/b6-final-{a,b,c}-<运行名>[-rep2].log`、`logs/b6-final-{a,b,c}-determinism.log` |
| b6-compare | `difftest/b6-matrix.sh`（用户输出 + 语义 transcript，规则 N20；`--strict` 信息）、`difftest/selftest-b6-mutations.py` | `logs/b6-final-cmp-<对>-<运行名>[-strict].log`、`logs/b6-final-matrix.log`、`logs/b6-final-mutations.log` |
| b6-debug（可选） | `scripts/b6-run.sh bd <运行名>`（4 个运行名 × 1 次，调试内核） | `out/b6/final/bd/<运行名>/`、`logs/b6-final-bd-<运行名>.log` |
| b11-frame | `scripts/b11-hmd-build.sh`（`emu-hmd` 内核变体导出，`emu` 原样不动）、`scripts/b11-run-frame.sh`（客体画标记带，主机核对证据表） | `out/b11/`、`logs/b11-*.log` |
| b13-eyes | `scripts/b13-run-eyes.sh`（链路 / 拆后端 / 重放旧帧三种判定）、`scripts/b13-judge.py` | `out/b13/`、`logs/b13-*.log` |
| b16-dfs | `userspace/dfs/build.sh all`（`out/b16/psl-dfs-decode` + 图案自测 + 解码器自测） | `out/b16/`、`logs/b16-dfs-*.log` |
| b12-display | `scripts/b12-build-ap.sh all`（`psl_bddisplay.ko`：`emu` 与 `emu-hmd` 各一份 + `psl-vst-ap` + 原样编译 compositor 的 `psl-bddisplay`）、`scripts/b12-run-display.sh [--variant emu-hmd]` | `out/b12/`、`logs/b12-*.log` |

4 个公共 B6 运行名：`xfer`、`conc`、`errors`、`align`（+ 配置 a 独有的 `stock-pm`；内容见 §12.2）。
5 个 B8 运行名：`sensor-abi`、`sensor-timer`、`cli-imu`、`cli-timesync`、`tsync-abi`（内容见 §11.2）。
9 个 P3 运行名：`scenario-static`、`scenario-dl`、`scenario-vendor`、`scenario-vendor-sysext`、`abi-common`、`cli`、`scenario-static-topo2`、`abi-disruptive`、`abi-exhaustive`（内容见 §4.1）。

### 2.4 单个配置 / 单个测试
```
source env.sh                                                  # bash，不要用 zsh
qemu/test/p3/ref-a-run.sh scenario-static 1                    # (a) 一次运行 -> out/p3/a/scenario-static/
drivers/test/p3/run-b.sh --payload-root out/p3/a/payload cli   # (b) 一次运行 -> out/p3/b/cli/
drivers/test/p3/run-b.sh --variant debug --payload-root out/p3/a/payload scenario-static   # (b) 调试内核
drivers/test/p3/run-c.sh abi-common                            # (c) 一次运行 -> out/p3/c/abi-common/
difftest/compare.sh --pair a-b --name cli out/p3/a/cli out/p3/b/cli      # 一对比较（a 放第一个）
python3 qemu/test/tdiff.py --semantic out/p3/a/cli/cli.transcript out/p3/b/cli/cli.transcript
QEMU_VOLUME=psl-stageb-qemu python3 qemu/test/qtest-vivian-ipc.py         # 一个 qtest
qemu/test/svc-unit/run.sh                                      # SERVICES 主机单测
stock/bringup/run-stock.sh --icount --wait 40                  # 原厂栈冒烟（默认 payload 打印状态）
stock/bringup/run-mainline.sh --variant base --icount --append cma=64M   # 主线 + clean-room 冒烟
difftest/native/run-native.sh --config a --payload scenario    # P1 风格的单次运行（b 要加 --append cma=64M）
```
成功判据：QEMU 运行以串口里的 `psl-init: done` 且无 `Kernel panic` 为准（退出码 0 不算）；`[bringup] verdict=PASS` 由运行器给出。

2026-12-14 起，这些命令都要 `PSL_STAGEB_RUNNER=docker`。不用 Docker 时，一个 qtest 用 `python3 qemu/test/run-native.py <日志前缀> --only ipc`（对原生构建的 QEMU，`qemu/build-qemu-macos.py`）。svc-unit 和原厂内核的运行没有原生版本。`drivers/` 下的 b、c 两行要的对象在分支 `later/stage-b-c` 上。

---

## 3. 设计

### 3.1 结构
```
 客体（QEMU virt, TCG, -icount, -smp 1）                       QEMU 11.1.4 进程（docker volume psl-stageb-qemu）
┌─────────────────────────────────────────────┐              ┌──────────── vivian-ep（qemu/overlay/hw/misc/vivian，C）─────────────┐
│ 用户态 payload：driver-native（static / dl）、│              │ CORE     ep: PCI 1e93:100b，BAR0/2/4，32 个 MSI，DMA，定时器       │
│  原厂 bionic literpc.so + lite_queue.so、     │              │          vspace: Vivian 地址空间；dw: iATU / DBI（DesignWare）     │
│  abi-tests、copro-cli、strace                 │              │          mbox: PL320 邮箱（5 域）；ipc: 寄存器 / 内存模式、握手    │
├──────── /dev/literpc_ctrl0, /dev/literpc<M>, /dev/lq, sysfs ─┤          pm、hooks（sim_ctl 测试钩子）、log（transcript 写入端）  │
│ (a) 原厂模块              (b)/(c) 洁净室驱动  │  MMIO/MSI/   │ VIRTIO   rsc: 资源表 + 0xa55；vq: vring；rpmsg: V 侧端点           │
│ copro_pcie (+2 个桩)  →   B1 psl_vivian_pci   │◄── DMA ────► │ SERVICES literpc: V 侧名字服务；svc-tracking: 追踪服务（位姿）；   │
│ copro_liteipc         →   B2a psl_vivian_mbox │              │          svc-simctl: sim_ctl_svr（测试控制）；lq: LiteQueue 表 /   │
│                           B2b psl_liteipc     │              │          AP 实例 / 位姿生产者                                      │
│ copro_virtio          →   B3 psl_vivian_virtio│              └──────────────┬──────────────────────────────────────────────────────┘
│ virtio_rpmsg_bus(原厂)→   b: psl_virtio_rpmsg_bus（主线副本 + 1024 补丁）      │ transcript v2：每条 AP 访问（A）、设备动作（D）、
│                           c: 原厂签名 VRB（transport 设 buf_size=1024）       │ 协议事件（S）、背景（B）、诊断（X），按流分组
│ copro_literpc         →   B4 psl_literpc（rpmsg_char/ctrl 派生）              ▼
│ copro_litequeue       →   B5 psl_litequeue    │       tnorm.py（N1–N18：去 seq/raw、符号化地址、按流排序、折叠重试…）
│ (测试) psl_copro_testctl   psl_vivian_testctl │       → tdiff.py（逐流比较 + N12 计数 + regs + 允许清单）
└─────────────────────────────────────────────┘       → compare.sh（启动、stdout、rc、strace、ABI/cli 结果、等待时延界、transcript）
```
- 三种配置共用同一个 QEMU 二进制、同一个 payload 快照、同一组内核命令行与设备属性；只换内核与模块表。(a) 的模块表 = 原厂默认表（`stock/boot/copro-modules.order`，两行桩）+ `psl_copro_testctl`；(b) = `out/drivers/mainline/base/modules.list`（主线 `rpmsg_ns` + 8 个 psl 模块，含 VRB 副本与 testctl）+ `cma=64M`；(c) = 原厂签名 `rpmsg_ns` / `virtio_rpmsg_bus` + 7 个 psl 模块（含 testctl），DMA 来自原厂 DTB 的 `copro_mem_region`（与原厂 `copro_pci` 同一池，DMA 地址与 a 相同）。
- 确定性配方（每个参考 / 比较运行）：`-icount shift=0,sleep=off -smp 1 -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm`、`-smp 1` 的 DTB、内核选项 `norandmaps`、固定 initramfs（`SOURCE_DATE_EPOCH=1700000000`、`cpio --reproducible`、`gzip -n`、模块按内容寻址快照）。设备模型全部在 BQL 下、由 QEMU 线程执行，定时器用 `QEMU_CLOCK_VIRTUAL`，所以开 icount 后 transcript 跟着指令数走、可逐位复现【确认】每个运行目录的 `rerun/` 与 `logs/final-*-determinism.log`。
- 比较层次：(1) 用户态可见：stdout（`driver.out`；去掉 `step15r` 9 行后等于 copro-sim 的 `vendor.out`）、退出码、`strace.norm`（只留 copro fd）、ABI 结果、cli 输出；(2) 设备级：transcript 语义形（判定）、strict（全局顺序 + `mode=`，信息）、不截断（含关机拆除，信息）。差异只能由规则（N / U）或允许清单（每项带理由与规格引用、限侧、限差值）放行；N12 通知批处理计数（vq0 kick / notify、MSI 11）按 O-2 规则在 max(1, 5 %) 内只作信息列出（`docs/p3-fixes.md` §7）。

### 3.2 关键决定与理由

| 决定 | 理由 | 依据 |
|---|---|---|
| 设备模型 = QEMU 树内 C 设备 + 固定上游版本（11.1.4 + overlay + 2 个补丁），不用 vfio-user / ivshmem | 原厂驱动只认 `1e93:100b`、要恰好 32 个普通 MSI、BAR0/2/4 的固定布局、设备主动 DMA；ivshmem ID 与 BAR 固定且只有 MSI-X；vfio-user 的外部进程定时器不受 icount 控制，transcript 不能逐位复现；树内设备增量构建 1–4 s | `docs/p1-qemu-build.md` §1 |
| 原厂内核上用桩 + ACK 路线 | 原厂 copro_pcie 依赖 `msm_pcie_*`、`ipc_log_*`（QEMU 里没有高通 RC）：自写 GPL 桩以原厂记录的 CRC 导出；自编模块必须过 vermagic、CRC、kCFI、导入保护规则，只能用 ACK 同标签源码 + stock-compat 补丁 + 从 Image 恢复的 ABI 构建 | `docs/p0-module-build.md` §3、§6、§7 |
| PCI 父设备 + auxiliary bus | 主线惯例；原厂内核 `AUXILIARY_BUS=y` 且相关符号在允许导入表；主线测试内核补了 `CONFIG_AUXILIARY_BUS=y`；`auxiliary_find_device` 在原厂被裁剪，所以子驱动经 B1 的提供者槽 + `-EPROBE_DEFER` 取邮箱 | `docs/driver-plan.md` §0、§2 |
| 主线 mailbox 框架，每个 ipc 域一个控制器；握手在控制器里 | txdone 方式是控制器级的（域 5 只能轮询）；(4,2)/(2,2) 同时承载握手与客户端消息，一个非共享 MSI 不能 `request_irq` 两次 | `docs/driver-plan.md` §0、§4.1 |
| rpmsg 缓冲 1024 字节：b 用主线 `virtio_rpmsg_bus.c` 副本 + 补丁 0001（缓冲大小取自 transport），c 用原厂签名 VRB（transport 设 `vdev->buf_size = 1024`） | 远端按 1024 切缓冲，LiteRPC 负载上限 1000（512 时只剩 488，600 / 1000 字节用例失败）；原厂内核拒绝未签名的 VRB 副本（受保护符号） | `docs/p0-dep-literpc-litequeue.md` 笔记更正、`docs/driver-plan.md` §5.1 |
| LiteRPC 用内核兼容字符设备 `psl_literpc`（主线 `rpmsg_char` + `rpmsg_ctrl` 派生） | 原厂库直接用 `/dev/literpc_ctrl<N>` / `/dev/literpc<M>`、136 字节 ioctl、8 字节地址头、sysfs `ept_name` / `addr`；AP 地址 0 的名字服务必须常驻内核；主线 rpmsg_char 端点 dst 固定、名字 32 字节、原厂没有 `RPMSG_CTRL` | `docs/driver-plan.md` §6.2 |
| LiteQueue 用内核驱动 `psl_litequeue`（`/dev/lq` 兼容） | 状态页、mmap 偏移、ioctl 号是用户库 ABI；状态与核心对象在模块级，跨解绑 / 链路周期存活；首次上线先注册 `/dev/lq`（与原厂相同的出现顺序，修复 V1） | `docs/driver-plan.md` §7.1、`docs/p3-fixes.md` V1 |
| icount 确定性 + 语义规范化 | 不同内核的时序天然不同：用 icount 让同一配置逐字节可复现，再用 tnorm 的语义规则去掉与驱动实现无关的内容（seqno、DMA 地址、跨流顺序、重试），其余逐流比较；14.3 验收证明同一内核的 smp1 / smp2 / 非 icount 运行语义相同 | `docs/device-spec.md` §14.3、`docs/transcript-v2.md`、`docs/p3-reference.md` §6 |
| 冻结参考 | 模型二进制、overlay 树、payload 快照都有哈希（`qemu/MODEL_VERSION`、`out/p3/a/payload.sha256`），每个运行目录记录它们；compare.sh 把 QEMU 二进制不同计为差异 | `docs/p3-reference.md` |

---

## 4. 证据

### 4.1 P3 矩阵（本次复现，`logs/final-matrix.log`；组件脚本版 `logs/p3-fix-summary.log` 相同）

| 运行名 | 内容 | a-b | a-c | b-c | 不截断 ×3 | 确定性 a/b/c |
|---|---|---|---|---|---|---|
| scenario-static | 15 步场景 + step15r，driver-native-static，strace | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| scenario-dl | 同上，dlopen `libpicocopro.so` | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| scenario-vendor | 原厂 bionic `vendor/lib64` 的 literpc.so / lite_queue.so | PASS² | PASS² | PASS | IDENTICAL² | 是/是/是 |
| scenario-vendor-sysext | 同上，`system_ext/lib64` 那份 | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| abi-common | abi-tests 39 例（`--no-traps`）+ `__END__` | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| cli | copro-cli 5 条命令，pose-producer=on（50 个位姿） | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| scenario-static-topo2 | 拓扑 2（根端口 + 交换机，BAR 在 32 位窗口） | PASS | PASS | PASS | IDENTICAL | 是/是/是 |
| abi-disruptive | + `--disruptive`（lr16 PCI remove / rescan） | PASS¹ | PASS¹ | PASS | IDENTICAL | 是/是/是 |
| abi-exhaustive | `ulimit -n 4096` + `--exhaustive`（lr19 地址池耗尽、lq17） | PASS² | PASS | PASS² | IDENTICAL² | 是/是/是 |

¹ 用户态允许清单 lr16 一处（U-1）。² N12 批处理容差（O-2）用到、被容忍的差值作信息列在矩阵行下：scenario-vendor a-b、a-c 的 vq0 kick 与 (2,0) kick 字 0x1 a 18 / b 19（原 R-6）；abi-exhaustive a-b a 25 / b 24、b-c b 24 / c 25（R-7）；不截断比较里这几对两侧各多 1、差值相同。精确计数时 abi-exhaustive a-b 是 2 处差异（`logs/p3-o2-cmp-a-b-abi-exhaustive-exact.log`）。每个比较都：启动 ok（`failed=0`、模块数 = 模块表：a 14、b/c 9）、`payload_rc` 相同、strace 相同（scenario 类 270/270/269/… 行）、ABI / cli 结果相同、等待时延在界内、transcript 语义 IDENTICAL（scenario 13 流、abi 12、cli 11）。strict：b-c 9/9 PASS，a-b / a-c 只差 D6（AP 实例命令的 `mode=` 与跨流位置）。
复现核对：本次一键复现的 a（164 个结果文件）、b（170）、c（190）运行目录与本阶段先用组件脚本跑出的运行目录逐字节相同（串口正文去掉 `# ` 头与 `[bringup]` 尾、transcript、全部提取文件；`model.txt` 是输入身份，单列不比）【确认】`logs/final-{a,b,c}-reproduction.log`。与 abi-tests 修改之前比：abi-* 与 stack 的串口、transcript、`env.txt`（payload 哈希）、`abi.tap` 的毫秒数变了，全部 `abi.results` 逐字节相同；scenario 类与 cli 未受影响【确认】`logs/p3-o2-rerun-fingerprint.log`。另：用户态重编 9/9 个二进制与冻结 payload 相同【确认】`logs/final-userspace.log`；finalize 时驱动三套重编 24 个 .ko、3 个 DTB 重生成、payload 快照重组（106 个启动文件）逐字节相同【确认】`logs/final-{drivers,dtb}.log`、`logs/final-payload-rebuild-test.log`。

### 4.2 剩余差异与允许清单（全部，`docs/p3-diff.md` §F.3）
`qemu/test/tdiff-allow.txt` 4 项（O-2 前 6 项：R-6 两项被批处理容差取代），`difftest/userspace-allow.txt` 11 项（只有 lr16 一处）；b-c 不需要任何一项。

| # | 差异 | 侧 | 处置 | 依据 |
|---|---|---|---|---|
| R-1 | `regs.mbx` 8 个 `cN.DSET`（W=1 R=2 / 周期） | a | `record`，只 a 侧、只这 8 个 | 原厂清 32 个入站 iATU 区域，24–31 落在邮箱存储寄存器；B1 只编 9 个窗口（device-spec §3.3、§5.2） |
| R-2 / R-3 | MSI 22、(4,2) ipc-ack 各多 1 / 周期 | a | `count … delta=1/cycle` | D6：原厂在握手前用寄存器模式发 LiteQueue AP 实例命令；B2b 等内存模式（driver-plan 4.2，N8） |
| R-4 | (4,0) 伪应答 1 / 周期 | a | 同上 | 原厂在域 4 上线时对空通道写 SEND=2（device-spec §5.3） |
| R-5 | `mode=` 与 AP 实例命令的跨流位置 | a | N8（语义不比，只 strict 报） | D6 |
| R-6 | vq0 kick 与 (2,0) kick 字多 1（scenario-vendor） | b/c | 修复阶段 `count … side=b delta=1`（2 项）；**O-2 起：N12 批处理容差，信息** | 原厂在接收回调里回答名字查询，下一条消息同一次回调消费；B4 用 work item【推断，依据 transcript 顺序】 |
| R-7 | vq0 kick 与 (2,0) kick 字少 1（abi-exhaustive，b 24 对 a / c 25） | b | N12 批处理容差，信息（O-2） | 同一机制、方向相反：B4 的回答先进 (2,0) 邮箱队列，未取走的 vq0 kick 覆盖下一次补缓冲（B3 合并）；随调度，不丢通知【推断】（`docs/p3-fixes.md` §6.5、§7） |
| U-1 | lr16：a `not ok 16`，b/c `ok 16` | a | 用户态允许清单（限 abi-disruptive、限 a-b / a-c） | 原厂观察：rescan 后名字服务端点 id 依次 1、3、2（被移除通道的 id 不释放）`logs/p3-fix-a-lr16obs.log`；B4 释放，仍是 literpc0 |
| E-1 | ENV（内核名、模块表、debugfs 路径） | 全部 | U1，只作信息 | 配置身份 |

### 4.3 测试计数（本次）
qtest：skel 121、iatu 101、mbox 129、ipc 161、hooks 46、literpc 167、lq 145、virtio 195 + 195、selfdma 17；svc-unit 163；tools-selftest 113（53 例，O-2 新增 3 例：超出容差、一侧为 0、类外计数精确）；共 1553 项检查，每个 qtest 跑两轮、两轮 transcript 逐字节相同【确认】`logs/final-qtest-summary.log`。compare.sh 用例 13 个：12 PASS（含 O-2 新增 4 个：合并的 kick 作信息 PASS、`--exact-counts` FAIL、唯一的 kick 缺失 FAIL、vq1 kick 缺失 FAIL）+ 1 SKIP（P1 的 m0 复跑用例，其 transcript 是 finalize 清理掉的中间产物）；用户态规范化自测 14/14；比较规则变异自测 27/27 符合预期（放过 5 个按设计的变异：M09、M10、M23，及 O-2 的已知盲点 M06 少 1 个 vq0 kick、M08 少 1 个 MSI 11 + notify；新 M25 少 3 个 kick、M26 少 1 个 vq-used、M27 少 1 个 vq1 kick 都被查出；验证阶段时放过 15 个）【确认】`logs/final-tools-compare.log`、`logs/final-selftest-p3ab.log`、`logs/final-mutations.log`。ABI（每个运行 39 例）：abi-common 三种配置都是 33 ok + 6 skip；abi-disruptive a 为 33 ok + 5 skip + lr16 not ok（原厂行为，U-1），b/c 34 ok + 5 skip；abi-exhaustive 三种配置都是 34 ok + 5 skip（含 lr19：1024 个端点后 -ENOMEM）【确认】`out/p3/{a,b,c}/abi-*/abi.results`。

### 4.4 调试内核（b）【确认】`logs/final-bd-final-debug.log`、`logs/final-run-all-b-debug.log`（o2-close 的 b-debug 步骤，2026-12-11 11:32–12:05Z）、`docs/p3-diff.md` §F.4
- 6 个运行名（scenario-static、scenario-vendor、cli、abi-common、abi-disruptive、stack）× 2 次，全部 verdict=PASS、6/6 逐字节确定；与 (a) 比较 **5/5 PASS**（`compare.sh --pair a-bd`；abi-disruptive 用户态只差 U-1，允许清单现在覆盖 a-bd）【确认】`logs/final-cmp-a-bd-*.log`。
- abi-disruptive-debug：39 例 **0 not ok**（34 ok + 5 skip），abi-common-debug 0 not ok。
- stack-debug **118/118**：kmemleak 0、`dma-api/error_count` 0、`debug_locks` 1（修复阶段 117/118 的唯一失败是 lr19 超过 180 s 时限；o1-fix 去掉逐个读 `ept_name` 后 lr19 在时限内完成）【确认】`out/p3/b/stack-debug/serial.log`。
- 串口里没有 KASAN / KFENCE / lockdep / UBSAN 报告（只有 KFENCE 初始化行）；内核问题行只有 lr08 故意地址冲突引出的 `idr_alloc failed: -28`（原厂同样打印）。
- 与上一次 b-debug（finalize）比：scenario-static、scenario-vendor、cli 与本阶段先复跑的 abi-disruptive-debug 逐字节相同；abi-common-debug、stack-debug 因 abi-tests 二进制变了（O-1、O-2 两次修改）串口 / transcript 不同、`abi.results` 与 stack 结果相同（76/92 个文件相同）【确认】`logs/final-bd-reproduction.log`（finalize 版 `logs/final-bd-reproduction.2026-12-11T0955Z.log`）。
- **O-1（已关闭）**：修复阶段 abi-disruptive-debug 的 lr18 两次失败（`not ok 18`，内核无输出）。o1-fix 证实是测试侧竞争：initramfs 没有 devtmpfs，`/dev` 节点由常驻 `mdev -d` 异步创建；lr16 rescan 后只等 sysfs，lr18 在 mdev 建出 `/dev/literpc_ctrl0` 之前打开（ENOENT，`ept_new` 返回 -2，在任何 ioctl 之前）；同一时刻按 sysfs 设备号建的私有节点打开、CREATE、打开端点都成功，驱动无问题【确认】`logs/p3-o1-diag-summary.log`，o1-check 用加宽窗口独立复现并确认【确认】`logs/p3-o1-check-summary.log`。修法在 `userspace/abi-tests`（等节点 major:minor 与 sysfs `dev` 一致；o2-close 补上 rescan 后的 `/dev/lq`），驱动未改（`docs/p3-fixes.md` §6、§7.3）。

### 4.5 故障注入
- faults 阶段（56 个运行，`logs/p3-faults-summary.log`）：b、c、b-debug 在全部注入下无崩溃、无挂死、无 KASAN / lockdep / kmemleak / DMA-API 报告：客户端被杀、阻塞读被 unbind / remove / rmmod 以 EPIPE 唤醒、20 次带负载 unbind/bind、断链期间调用超时不挂、断链下 rescan 干净拒绝、link-up + rescan 恢复、越界环写索引干净报通道损坏（原厂硬中断活锁）、畸形名字查询 117 次。发现两条 major：握手 split-brain（F1，已修）、lq20 陷阱前提不成立（F2，结论撤回）【确认】`out/p3-reports/faults.json`。
- 修复阶段复测（`drivers/test/p3/fix/`，19 个运行）：开机 IPC stall 在 1.8/2.6/4.6/6 s（b）与 1.8/3.2/5.2/6 s（c）结束，8/8 无干预起来；ipcstall 29/29 ×2；apmap 19/19 ×2（c 上拿着 AP 映射跨 remove/rescan，munmap 后 AP 实例在原地址重建）；devorder 4/4 ×3；模型自 DMA 防护 qtest 17/17【确认】`logs/p3-fix-tests-summary.log`。o2-close 的 faults 步骤复跑 19 个运行，结果表与 finalize 时逐行相同（a-lr16obs 的 2 个 FAIL 是原厂行为）【确认】`logs/final-faults-summary.log`（finalize 版 `logs/final-faults-summary.2026-12-11T0910Z.log`）。

---

## 5. 洁净室与许可

- **洁净室**：驱动（`drivers/**`）与设备模型（`qemu/overlay/**`）只依据 `docs/` 的规格（`device-spec.md`、`driver-plan.md`、P0 文档的 "(C)" 节）与公开的 GPL 源码（主线 6.12.58、ACK r00）编写；没有复制原厂代码，没有把反汇编或反编译代码贴进任何文件；原厂模块的行为只在配置 (a) 运行时观察（transcript、sysfs、返回码），那是参考。审计（audit-code）的字符串 / 符号比对：与 20 个原厂 copro 模块的重合只有 ABI 标识、通用词与测试专用的原厂导出【确认】`logs/p3-audit-code-strings.log`。
- **洁净室边界（A5，编排者决定：代码保留，按下述边界表述）**
  - 本阶段的"洁净室"是**两侧分工、按规格实现**，不是法律意义上的人员隔离洁净室：
    - **逆向侧**：P0 的分析 agent 反汇编原厂二进制，用自己的话写出行为文档（`WORK/re/*.md`、`docs/p0-dep-*.md`、`device-spec.md`、`driver-plan.md`），只含行为描述、寄存器/偏移/常数表与协议格式，不含原厂代码或反编译代码。
    - **实现侧**：写驱动（`drivers/**`）和设备模型（`qemu/overlay/**`）的 agent 只读 `docs/` 与公开 GPL 源码（主线 6.12.58、ACK r00、QEMU 11.1.4），任务规则禁止它们反汇编原厂二进制、禁止复制原厂代码；原厂模块的行为只在配置 (a) 里**运行时观察**（transcript、sysfs、返回码）。
    - 两侧都是**同一模型的不同实例**，靠任务指令分隔，不是不同的人；实现侧能读到 P0 文档的全部章节，而不只是 "(C) 给洁净室作者的行为规格" 节。
  - 实际偏差：B1/B2 基本只用 (C) 节与 device-spec；**B3/B4/B5 还用了 P0 图里 (C) 节以外、带反汇编位置标签的事实**（字段偏移、写入顺序、超时常数等），文件头如实注明。修复阶段已删掉注释中的原厂内部函数名、二进制常数和"原厂 BUG()"一类说法；`driver-plan.md` / `device-spec.md` 里仍保留原厂函数名（作为行为来源的说明）。
  - 审计结论：代码里没有原厂代码、原厂日志串或代码偏移；与 20 个原厂 copro 模块的字符串重合只有 ABI 标识与通用词【确认】`logs/p3-audit-code-strings.log`。
  - **决定**：对本阶段（本地研究、按任务要求"依据笔记洁净室实现、不复制原厂代码/反汇编"）这一边界**足够**，B3/B4/B5 不重写。**如果将来要提交上游或对外发布（阶段 C）**，应另派一个只看 (C) 节与 device-spec 的作者重写 B3/B4/B5，并把 driver-plan / device-spec 中的原厂函数名换成中性描述；这项列为后续工作。
- **许可**：内核代码 GPL-2.0（每个文件 SPDX；`psl_virtio_rpmsg_bus`、`psl_literpc` 由主线 GPL-2.0 文件派生、保留版权行）；QEMU 设备与补丁 GPL-2.0-or-later；测试与工具脚本 MIT 或 GPL-2.0（见各文件 SPDX）。
- **原厂文件**：只在构建 / 运行时按路径引用（`/fw`、`/fwfs` 只读挂载）；任何拷贝只在 `out/` 下（`out/p3/a/payload` 与 `out/bionic` 含原厂 bionic 库，`out/dep` 含由原厂二进制生成的证据，`out/modbuild` 含恢复的 ABI），**不分发**；含原厂模块的 initramfs 运行后删除。文档与代码里没有设备标识、校准数据、密钥或 modinfo 作者信息。

---

## 6. 仿真**不能**证明什么

- **真机行为**：参考是原厂模块在**我们的设备模型**上的行为。模型按规格写，规格里【推断】的部分（握手重发、0xa55 门控、LiteQueue 服务、iATU 复位值、回复内容等）两边共用；模型错了两边一起错，差分看不出来。只有真机能检验模型（§7）。
- **只覆盖跑到的路径**：15 步场景（+ step15r）、39 个 ABI 用例（lr15 / lq20 陷阱不在矩阵；lq20 在当前线上格式里不可表示）、copro-cli 5 条命令、stack 生命周期、19 个故障运行。PM / 挂起（step 15 挂起子步三边 SKIP，编排决定）、拓扑 1、热插拔（QMP `device_del`）、`-smp 2` 调试周期没有跑。
- **时序与并发**：确定性配方下只有一种交错（icount、smp 1）。a-b / a-c 没有在 smp2 / 非 icount 下比较；14.3 验收只在原厂内核上做（`docs/p3-reference.md` §6）。B2a 的 SMP 竞争（A9）按代码修了，但没有在 SMP 下复现过。
- **语义规则故意丢掉的内容**：寄存器访问顺序与宽度（N10）、资源表读法（N10）、跨流顺序与 `mode=`（N8）、B 类背景（N7）、seqno 与 DMA 地址值（N5/N14、N3/N15）；用户态 ENV 与等待时长（U1、U3，等待时长有上界）。kick / notify / msi / ack 的条数现在比较（修复阶段），只放行允许清单里的精确差值；O-2 起 N12 通知批处理类（vq0 kick / kick 字、vq0 notify / notify 字、MSI 11）差 ≤ max(1, 5 %) 且两侧非 0 时只作信息：**差 1 个批处理通知（缺或多）查不出**（变异 M06、M08），逐缓冲（vq-used）与逐消息计数仍精确（`docs/p3-fixes.md` §7.2）。
- **内核日志、debugfs 布局、中断名、性能、内存占用**：不比较（driver-plan §8 第 3 条）。
- **(c) 特有**：只覆盖这一个原厂 Image 与 `/fwfs` 的签名 rpmsg 模块；DT 没有 `copro_mem_region` 时 B1 退回全局 CMA，这条在原厂内核上没测（原厂默认 CMA 只有 16 MiB，AP 实例要 16 MiB）【推断】；原厂 GKI 没有调试变体，(c) 的内存 / 锁正确性只能间接引用 (b) 调试内核；与其他原厂模块（hmd_pm、bd_event…）共存未测。
- **IOMMU**：QEMU 里没有 SMMU，DMA 地址 = 客体物理地址；真机上共享缓冲必须落在 Vivian outbound iATU 覆盖的 IOVA 窗口（open-questions A8）。
- **启动链**：仿真里 Vivian "开机即在"；真机的 Vivian 启动（copro_boot / bootsrv、PMIC、复位 GPIO）完全没有覆盖（G4）。

---

## 7. 真机上的开放问题（按层分组、按优先级；全文 `docs/open-questions.md`）

优先级：**高** = 真机上 clean-room 栈能否起来取决于它；**中** = 影响恢复路径或保真度；**低** = 只影响细节。

| 层 | 高 | 中 | 低 |
|---|---|---|---|
| PCIe 端点 / 链路 | A8 outbound iATU 覆盖的 IOVA 窗口、AP 缓冲越界时 Vivian 的反应（决定 IOMMU 下的缓冲放置与 premapped） | A2 MSI 屏蔽时是否锁存 pending；A3 iATU 入站区域数与原厂清除循环写邮箱区的副作用；A9 唤醒 GPIO / PERST 时序（真机重枚举与错误恢复靠它）；A1 真实配置空间 | A4 未命中窗口的访问结果；A5 DW 寄存器复位值；A6、A7、A10 |
| IPC 邮箱 / 握手 | C1 握手请求内容、是否 / 多久重发（原厂 AP 自己在快速重发下会失败）；C3 链路断开或 AP 模块重载后是否重新握手 | B5 tx-ack 时延；C2 握手前是否用寄存器模式发 0xa55 | B1–B4 通道分组与 DT 列含义；C4 环头未用字 |
| 资源表 / virtio | D1 运行时资源表内容（模板 vs DT 交换版，决定 rpmsg 设备名与 kick 通道）；D2 重载后是否重新发布表并重发 0xa55（决定只重载 B3 能否恢复，P3 中只靠链路周期恢复） | D3 vq0 / vq1 used.len 的填法 | D4–D6 |
| LiteRPC / 追踪 / LiteQueue | F5 Vivian 怎么写 AP 实例内存、是否校验 size / entries；E1 V 侧名字服务与服务地址 | E2 V 侧服务清单与命令格式；F1 START / STOP 参数语义；F2 队列 e_cnt、速率、元素大小；E4 是否有 V→AP 反向调用 | E3、F3、F4（坐标系，影响 Monado 而不影响 P1–P3）、F6 |
| 电源 / 复位 / 启动 | G4 Vivian 启动流程（真机上一切的前提） | G1、G2 挂起握手与触发；G3 copro_reset 心跳 | G5 时间同步 |
| 平台 / 厂商 | H1 是否有可合法获得的协议文档（可替代 A–F 大部分推断） | H2 原厂 Image 的 virtio 核心与 ACK 是否一致 | H3 量产板型 |
| P3 带出的新问题 | 真机 DT 的 `copro_mem_region` 大小（32 MiB 池 vs 16 MiB AP 实例；拿着旧映射跨 remove 时的取舍，`docs/p3-fixes.md` §4 第 3 条） | BME 关闭后 Vivian 是否真的停止 DMA（B1 `.shutdown` / remove 顺序依赖它）；kexec 后设备状态 | 原厂"名字服务 id 不随通道释放"在真机上是否同样出现（U-1） |

---

## 8. 给主会话的建议（本阶段不改 `WORK/pico-copro`、`WORK/re`、git 仓库）

1. **pico-copro 补丁**（`userspace/pico-copro-patches/`）：P3 默认**不用**它们，9 个运行名在三种配置上都通过；但两者修的是真实偏差，建议合入 `WORK/pico-copro`：
   - `0001-literpc-reuse-unopened-endpoint`：同名端点复用条件与原厂库 / 内核一致（没人打开 → 复用；已打开 → `-EINVAL`），pico-copro 原来条件相反（`docs/p0-dep-literpc-litequeue.md` §10 A#1）。
   - `0002-literpc-server-no-empty-reply`：服务端空输出不回复（内核拒绝 < 17 字节的写，原厂内核服务端同样不回复）（同上 A#2）。
   - 另：`literpc.h` 的 `LITERPC_WIRE_MAX_PAYLOAD 488` 应为 1000（A#3）；README 的"名字服务注册机制未知"已解决：建并打开名为 `svr-<名字>` 的端点即注册（A#10）。
2. **RE 笔记更正**（`WORK/re`，`docs/p0-feasibility.md` §5、`docs/p0-dep-literpc-litequeue.md` "笔记更正汇总"）：
   - AP rpmsg 缓冲是 **1024** 字节（不是 512），LiteRPC 负载上限 1000（不是 488）；GKI `virtio_rpmsg_bus.ko` 不是主线原样（缓冲大小取 `vdev->buf_size`、导出 `__rpmsg_create_channel`）——literpc-notes"更正"、virtio-notes §6、lowlevel-notes §5。
   - **AP 侧名字服务**：不用 rpmsg 名字公告；两侧各在地址 0 跑名字服务，AP 侧是内核端点 `svr-FIXED_ADDR_0`，按 `svr-<名字>` 端点名查找——literpc-notes §5；主线 `rpmsg_char` 不能直接当 LiteRPC 用——literpc-notes §6。P3 另观察到：原厂在 PCI remove / rescan 后不释放名字服务端点 id（U-1）。
   - copro_virtio 特性位 1<<33 = `VIRTIO_F_ACCESS_PLATFORM`（legacy virtio，不是 VERSION_1）——virtio-notes §5；重复 0xa55 不会"重新初始化 virtio"（work 运行中再来 MSI 11 会 panic）——virtio-notes §3。
   - iATU 清除 32 个区域、bit13 在 CTRL1——lowlevel-notes §3；LiteQueue ioctl 0x6c03 已实现、OPEN 参数布局、mmap 偏移 0x12345000、回复看第 5 字——litequeue-notes §4、§5。
3. **可以考虑并入仓库的内容**：默认全部留在本地（工作目录的规则：RE 结果不进仓库；`out/` 含原厂派生文件，绝不进仓库）。如果主会话决定把洁净室产物放进仓库，前提是先决定 A5，候选是：B1–B5 驱动与 `psl_compat.h`（GPL-2.0，Linux 移植的协处理器驱动起点）；设备模型 overlay 与两个 QEMU 补丁（作为开发 / 回归工具）；比较工具（`tnorm.py`、`tdiff.py`、`compare.sh`、`payload-norm.py`）与 `run-all.sh`；规格文档（`device-spec.md`、`driver-plan.md`、`transcript-v2.md`）须先清掉原厂内部函数名、反汇编位置标签与"(C) 之外"的引用。
4. **待决事项**：A5 已决定（见 §5，上游前重写 B3/B4/B5）；O-1 已完成（abi-tests 已按此修复、调试内核 abi-disruptive 两次通过，`docs/p3-fixes.md` §6）；O-2 已按编排者的规则关闭（N12 批处理类用容差、差值作信息，R-6 被取代，矩阵 27/27，`docs/p3-fixes.md` §7）；仍待做：给工具镜像加 coccinelle（A18）；一次 `-smp 2` 的 b 调试周期（A20）；B1 全局 CMA 回退在原厂内核上的测试。

---

## 9. 磁盘与清理

B6 阶段结束时（2026-12-11 20:3xZ）：`S` 合计 **1.2 GB**：`out/` 638 MB（其中 `out/b6` 32 MB：矩阵运行目录 `out/b6/final` 19 MB、模型作者与驱动作者的运行与证据 13 MB）、`logs/` 149 MB（`b6-*` 共约 16 MB）、`cache/` 378 MB；docker volume `psl-stageb-qemu` 363 MB（B6 集成冻结的二进制）、`psl-stageb-kbuild` 1.513 GB、`psl-stageb-ack` 1.413 GB，镜像 `psl-stageb-base:1` 1.77 GB——**本阶段没有新建 volume 或镜像**（诊断用的私有 volume `psl-stageb-qemu-b6int` 用完即删）。主机剩余空间在本阶段内从 36 GiB 降到约 11 GiB，但那主要来自别的会话（`casefs.sparseimage` 20 GB、`stageA` 13 GB、`firmware` 12 GB）；本阶段自己只增加了约 40 MB（B6 的运行目录与日志），临时文件（诊断构建的拷贝、复现循环的运行目录）用完即删。

下表是 o2-close 时的数字（o2-close 结束时，2026-12-11 12:06Z；finalize 清理后是 S 976 MB、out 454 MB，之后 o1-fix / o1-check / o2-close 的诊断与证据加了约 90 MB：out +75 MB、logs +17 MB）：

| 位置 | 大小 | 内容 |
|---|---|---|
| `S`（本目录）合计 | 1.0 GB（1 069 MiB） | 主机剩余 40 GiB |
| `cache/` | 401 MB | QEMU 与 ACK 源码包（输入，保留） |
| `out/` | 529 MB | 构建产物、运行目录、证据；含原厂派生文件，不分发。最大：`out/p3` 163 MB（a 50、fix 41、b 24、o1 23、c 19 MB；冻结 payload 在 a 下）、`out/kernel` 67 MB、`out/dep` 43 MB（P0 证据）、`out/o1-check` 43 MB（O-1 复核运行）、`out/faults` 41 MB |
| `logs/` | 127 MB | 文本证据日志（`final-*` 为一键复现，`p3-o1-*`、`p3-o2-*` 为跟进阶段） |
| docker volume `psl-stageb-qemu` | 362.8 MB | 冻结的 QEMU 构建（`qemu/MODEL_VERSION`） |
| docker volume `psl-stageb-kbuild` | 1.513 GB | 主线内核源码与对象树（剪枝后） |
| docker volume `psl-stageb-ack` | 1.413 GB | ACK 源码与 `O=` 树 |
| docker image `psl-stageb-base:1` | 1.77 GB | 工具镜像 |

B8 阶段结束时（2026-12-11 18:10Z）：`S` 合计 1.1 GB（1 122 MiB）：`out/` 598 MB（其中 `out/b8` 61 MB：矩阵运行目录 `out/b8/final` 17 MB、驱动作者的新旧模块对照 `out/b8/regress` 21 MB、各作者的运行与证据 23 MB）、`logs/` 133 MB（`b8-*` 183 个文件共 20 MB）、`cache/` 379 MB；docker volume `psl-stageb-qemu` 363 MB（B8 模型）、`psl-stageb-kbuild` 1.513 GB、`psl-stageb-ack` 1.413 GB，镜像 1.77 GB——B8 没有新建 volume 或镜像。主机剩余空间在本阶段内于 10–24 GiB 之间波动（别的会话也在用盘）；`run-all.sh` 的 inputs 步骤要求 ≥ 10 GiB，一键复现那次正好是 10 GiB。上表是 o2-close 时的数字。

finalize 阶段删除的内容（逐项列在 `logs/final-cleanup.log`）：docker volume `psl-stageb-qemu-p1ref`（P1 二进制 `5bb95c70` 的克隆，363 MB）；评审草稿 `out/critic-emu`、`out/critic-binary`（含反汇编，6 MB）；verify-diff 的重编模块、payload 副本与逐字节相同的复跑目录（13 MB）；faults 运行目录里与 `logs/p3-faults-*.log` 逐字节相同的 56 份串口副本（7 MB）；`out/` 下全部旧 initramfs 镜像与 virtio-blk 试验镜像、各运行的工作目录、自测夹具、`__pycache__`（101 MB）；运行器的控制台副本与临时清单。保留：所有被文档引用的运行目录与日志、P0/P1 证据目录、冻结 payload、修复前归档 `out/p3/fix/prev-2de87fcf`、`out/p3/b/p1model`。

清理方法（`scripts/clean.sh`，默认只列出、不删除；加 `--yes` 才执行）：
```
scripts/clean.sh intermediates        # 运行后残留的 initramfs、工作目录、比较中间件（可随时重建）
scripts/clean.sh outputs              # 整个 out/ 里可由 run-all.sh 重建的产物（保留 out/p3-reports、out/p*-reports、payload 快照与参考运行目录）
scripts/clean.sh docker               # 列出本阶段的 docker volume / 镜像（删除用命令打印出来，由人执行）
```
完全移除本阶段：删除 `S`，再 `docker volume rm psl-stageb-qemu psl-stageb-kbuild psl-stageb-ack` 与 `docker image rm psl-stageb-base:1`（只动 `psl-stageb-*`，别的会话的 docker 对象不要碰）。

---

## 10. 文档地图（`docs/`）

| 文档 | 一行说明 |
|---|---|
| `p0-feasibility.md` | P0 结论：原厂 GKI + 原厂 copro 模块在 QEMU 上的可行性、文档间矛盾裁决、P3 运行器与 ABI 测试规格（§8） |
| `p0-stock-boot.md` | 原厂 Image 在 QEMU virt 上的启动方式、通用 initramfs 接口、模块签名规则、确定性配方 |
| `p0-module-build.md` | ACK 路线：给原样原厂内核构建树外模块（桩、CRC、kCFI、导入保护、API 可用性） |
| `p0-dt.md` | 原厂 copro DT 节点提取与 QEMU virt DTB（`out/dts/virt-copro*.dtb`） |
| `p0-dep-copro_pcie.md` | 静态依赖与行为图：copro_pcie 及支撑模块（含 (C) 洁净室规格节） |
| `p0-dep-copro_liteipc.md` | 静态行为图：门铃 / 邮箱 IPC，寄存器模式与内存模式握手 |
| `p0-dep-copro_virtio.md` | 静态行为图：copro_virtio + GKI rpmsg 总线（资源表、0xa55、1024 缓冲） |
| `p0-dep-literpc-litequeue.md` | 静态行为图：LiteRPC / LiteQueue 用户态 ABI、pico-copro 偏差、笔记更正汇总（仅本地） |
| `device-spec.md` | vivian-ep 设备模型完整行为规格（寄存器、邮箱、握手、资源表、服务、钩子 §16、transcript §14） |
| `b18-mr-plan.md` | B18（M3）MR 透视的工作项与对接约定（协调会话写的计划；B18c–B18f 归模型）；末尾“现状”一节：2026-12-15 M3 在模拟环境通过 |
| `b18-mr-model.md` | B18 模型侧的实现：B18d、B18c、B18e、B18f 都已完成（2026-12-12），另有 M5.11 的线程池、相机图像复用和 `frame-unlock` |
| `b16-dfs-decoder.md` | B16 DFS 参考解码器：三层的证据分量（载体层同源 / 结构层与展开层独立）、参数与来源强制、元数据结构与检查、取样规则与预先写明的误差范围、加噪、图案与手算控制点、没验证的清单 |
| `driver-plan.md` | P2 洁净室驱动计划 B1–B5：决策摘要、模块划分、作者规则、P3 差分基准（§8） |
| `open-questions.md` | 只有真机或厂商能回答的问题（A–H），仿真里的选择与真机查法 |
| `p1-qemu-build.md` | 固定版本 QEMU 构建、overlay 机制、方案选择（树内 C 设备 vs vfio-user / ivshmem）、确定性 |
| `p1-interfaces.md` | P1 并行开发的接口契约：模型模块拆分、驱动接口、私有 volume 流程 |
| `p1-merge.md` | P1 合入核对：构建、测试矩阵、三个栈的冒烟与第一个失败点、跨层问题（02:30Z 时的状态） |
| `transcript-v2.md` | transcript 解释与工具：行语法、流分类、N1–N18 的落实、允许清单、compare.sh（现行规则见 p3-fixes §1.3） |
| `p2-kernel-build.md` | 主线 6.12.58-stageb 测试内核（base / debug）、树外模块构建与 KMI 检查 |
| `p2-bringup.md` | 配置 (b) bring-up：主线 + 洁净室驱动的整栈运行、生命周期、调试内核 |
| `p3-reference.md` | 配置 (a) 冻结参考：模型冻结、参考运行、regs / strace 决定、14.3 验收；§11 修复阶段的替换 |
| `p3-diff.md` | P3 差分：§F 最终矩阵与剩余差异（当前结论），其后为 p3-ab、p3-c 的历史记录 |
| `p3-fixes.md` | P3 修复阶段：验证发现（V/A/F）→ 处置 → 证据，已知限制；§6 O-1 跟进（关闭），§7 O-2（按规则关闭、lq01 潜在竞争、工具改动） |
| `b8-sensor-spec.md` | B8 规格（分析侧）：传感器通路——原厂 `copro_common` / `copro_sensor` / `copro_als` 的行为、`sensor_vivian_svr` 协议、用户 ABI、模型与测试场景的要求 |
| `b8-timesync-spec.md` | B8 规格（分析侧）：时间同步——原厂 `time_sync` 的行为、(4,5) 消息、netlink 31 与 `/dev/copro_ts`、配对算法与怪癖 Q1–Q7、参考向量 |
| `b8-model.md` | B8 设备模型：传感器服务 `vivian-svc-sensor`、时间同步对端 `vivian-tsync`、钩子、属性、新 transcript 记录、配置 a 的首次实验 |
| `b8-driver.md` | B8 洁净室传感器驱动 `psl_copro_sensor` / `psl_copro_als`、给 B4 / B5 加的内核态接口、与原厂的刻意差异 D1–D15、现有行为不变的证明 |
| `b8-timesync-driver.md` | B8 洁净室时间同步驱动 `psl_time_sync`、与原厂的有意差异、`tsync-abi` 三配置比较 |
| `b8-userspace.md` | B8 用户态：pico-copro 补丁 0003–0006、`copro-cli-b8 imu` / `sensor` / `timesync`、`sensor-abi`、payload 定义 |
| `b8-integration.md` | B8 集成：三配置矩阵（`scripts/b8-run.sh`）、比较规则 U6 / N19、变异自测、发现 F-1…F-4、被解释的差异、未做 |
| `b6-hdma-spec.md` | B6 规格（分析侧）：HDMA 引擎的寄存器 / 链表 / 中断契约、原厂 `copro_hdma` 的 AP 侧 ABI 与时序、主线 `dw-edma` 适配分析、场景 H1–H13、未知 U1–U11 |
| `b6-model.md` | B6 设备模型 `vivian-hdma`：引擎行为、属性、`x-hdma-*` 钩子、transcript 记录、配置 a 上的 H1 与传输实验 |
| `b6-driver.md` | B6 AP 侧驱动：主线 `dw-edma` 逐字节副本 `psl_dw_edma` + glue `psl_vivian_hdma`（281 行）+ 客户端 `psl_hdma_test`；"主线能否直接用"的裁定、多 MSI 修正、顺带读出的两处主线缺陷 |
| `b9-devtools-backend.md` | B9 案头研究：把本目录的 QEMU + `vivian-ep` 接成 devtools `psl emu` 后端 `vivian-qemu` 的产物清单、命令行冲突、内核选择、最小场景、接口约定（含实测补正） |
| `b10-devtools-qemu.md` | B10：位姿生产者的两个新属性 `pose-confidence` / `pose-basis`（默认保持冻结行为）、模型重新冻结、给 devtools 的单独 QEMU 构建与镜像 `psl-emu-vivian-qemu:1`（slirp + 9p + VNC）、验证输出、`qemu_args` 速查 |
| `b6-integration.md` | B6 集成（H12）：两个客户端的对齐、比较规则 N20、**原厂 vs 主线真实差异 F1–F7**、变异自测、`b8-c` 偶发不确定性的根因与修复、规格勘误、开放项 U12–U16 |
| `display-plan.md` | B11–B19 显示与 XR 验证计划 |
| `b10-emu-kernel.md` | `emu` 内核变体与 depmod 模块树（devtools `vivian-qemu` 后端的内核侧） |
| `b11-frame-interface.md` | B11 取帧接口、证据表 `frames.csv`、`emu-hmd` 变体 |
| `b12-display-rpc.md` | B12 显示控制通路：模型侧服务与 AP 侧 `/dev/bd_display0` 替身 |
| `b13-eye-backend.md` | B13 独立 CPU 眼后端 |
| `b15-comparison.md` | B15 两份 DFS 格式记录的逐项比对 |
| `b7-boot-spec.md`、`b7-impl.md` | B7 启动规格与未接线的实现记录（代码在分支 `later/stage-b-c`） |
| `m4-replay.md` | M4 回放：在模型里回放模拟器的录制（模型侧） |
| `m56-macos-qemu.md` | M5.6 macOS 原生 QEMU 构建，HVF 与 TCG 对照 |
| `m58-builder-kernels.md` | M5.8 `emu` / `emu-hmd` 内核在 Builder VM 里构建（不用 Docker） |

组件说明：`stock/bringup/README.md`（运行器）、`userspace/README.md`、`userspace/bionic/README.md`、`difftest/native/README.md`、`drivers/*/README.md`；阶段报告（JSON）：`out/p0-reports/`、`out/p1-reports/`、`out/p3-reports/`。

### finalize 阶段对文档的一致性修改（只加注，不改原意）
- `device-spec.md` §16：`lq-reply-len` 行注明 > 28 字节不可达（F2）；`link-up` 段注明 clean-room 栈 unbind/bind 也能恢复（F3）；§14.3 N12 注明修复阶段起计数也比较。
- `transcript-v2.md` §4：注明 N5 / N7 / N12 / N13 / U1–U5 的现行规则在 `p3-fixes.md` §1.3；§6 注明允许清单现有 6 项。
- `p0-feasibility.md` §0 第 4 条与 §8 标题：注明 P3 运行器已实现。
- `open-questions.md` 末节：注明仿真内各项在 P1–P3 后的状态（第 9 条挂起未回答）。
- `p3-reference.md` §1、`p2-bringup.md` §8：注明 volume `psl-stageb-qemu-p1ref` 已在 finalize 删除。

### B8 阶段对文档的修改（2026-12-11）
- 新增 `b8-*.md` 七份（上表）；`transcript-v2.md` §4 末尾加 N19 / U6 的注；`b8-model.md` §8、`b8-driver.md` §8、`b8-timesync-driver.md` §6、`b8-userspace.md` §7 各加一条"集成注"（原文保留）。
- 本文：§1 加 B8 的状态行与一键复现记录，§2.2 / §2.3 加 B8 的选项与步骤，§9 加当前磁盘占用，新增 §11；§3–§8 未改。`stock/bringup/README.md` 加 B8 的可选开关一节。

### o2-close 阶段对文档的修改（2026-12-11）
- `p3-fixes.md`：§7 新增；§0 "新开放项"、§1.3 N12、§4 第 5 条加指向 §7 的注（原文保留）。
- `p3-diff.md` §F：判定条件加 N12 规则；矩阵脚注 ³（27/27）；§F.3 R-6 处置改为批处理容差、新增 R-7；§F.4 调试内核、§F.5 payload、§F.6 第 4 条更新。
- `transcript-v2.md` §6、§7：允许清单 4 项、compare.sh 的批处理容差与 `--exact-counts`。

---

## 11. 阶段 B8：传感器通路与时间同步（2026-12-11）

范围：P0–P3 覆盖的是 LiteRPC 追踪服务与 LiteQueue 位姿通路。B8 把剩下两条 AP ↔ Vivian 的数据通路按同样的方法做了一遍：**传感器通路**（原厂 `copro_common` + `copro_sensor` + `copro_als`：`/dev/copro_sensor`、`copro_ctrl`、`copro_tracker`、`copro_als`，Vivian 侧服务 `sensor_vivian_svr`，数据走 LiteQueue）与**时间同步**（原厂 `time_sync`：(4,5) 上的同步脉冲消息、netlink 31、`/dev/copro_ts`）。"完成"的定义：打过补丁的 `copro-cli imu` / `copro-cli timesync` 以及两个 ABI 测试在 a / b / c 上用户可见输出相同，设备级语义 transcript 相同或每条差异有依据，全部接进 `run-all.sh`，原有 P0–P3 步骤照常通过。各部分的细节在 `docs/b8-*.md`（§10）；集成记录是 `docs/b8-integration.md`。

### 11.1 做了什么

| 部分 | 内容 | 文档 |
|---|---|---|
| 规格（分析侧） | 两份行为规格：传感器通路、时间同步（协议、用户 ABI、原厂怪癖、对模型与测试的要求） | `docs/b8-sensor-spec.md`、`docs/b8-timesync-spec.md` |
| 设备模型（+1.5 kLOC C） | `vivian-svc-sensor`（服务 `sensor_vivian_svr`：OPEN / CONFIG / CLOSE、`imu_raw_q` / `flick_data_q`、合成事件、步进与定时两种模式、故障钩子）、`vivian-tsync`（时间同步对端：合成 V 时钟、`tsync on / arm / pulse / get / now / set`）；默认被动；重新冻结为 `qemu/MODEL_VERSION` build_id `b8-…`（overlay 38 个文件，二进制 `3810083a…`）；新 qtest 2 个 + svc-unit 用例 | `docs/b8-model.md` |
| 洁净室驱动（+2.6 kLOC，GPL-2.0） | `psl_copro_sensor`（公共库 + 三个节点 + 读线程）、`psl_copro_als`、`psl_time_sync`；`psl_literpc` / `psl_litequeue` 各加一组最小的内核态接口（内核客户端、内核读者）。三个都是可选模块：不进默认的 `modules.list`，P3 的模块表与行为不变 | `docs/b8-driver.md`、`docs/b8-timesync-driver.md` |
| 用户态 | pico-copro 补丁 0003–0006（采样率 Hz × 1024、按类型解析、环指针、`/dev/copro_ts` 封装与 netlink 同步客户端、确定性的命令行输出）→ `copro-cli-b8`；ABI 测试 `sensor-abi`（31 例，TAP）、`tsync-abi`（118 项，TAP）、`sensor-smoke` | `docs/b8-userspace.md`、`userspace/pico-copro-patches/README.md` |
| 集成 | `scripts/b8-run.sh`（三配置同一份 payload / 命令行 / 设备属性）、比较规则 U6 / N19、合成用例与变异自测、`run-all.sh` 的 B8 步骤 | `docs/b8-integration.md` |

### 11.2 怎么跑

```
./run-all.sh                                          # 默认包含 b8-build、b8-a、b8-b、b8-c、b8-compare
./run-all.sh --only b8-build,b8-a,b8-b,b8-c,b8-compare
./run-all.sh --with-b8-debug                          # 另跑调试内核上的 5 个运行名（约 11 分钟）
scripts/b8-run.sh a cli-imu                           # 一次运行 -> out/b8/final/a/cli-imu/（第三个参数 2 = rerun/）
difftest/compare.sh --pair a-b --name cli-imu out/b8/final/a/cli-imu out/b8/final/b/cli-imu
difftest/selftest-b8-mutations.py                     # B8 比较的变异自测
PEER=1 TS_OUT=$PWD/out/b8/tsync-peer TS_LOGP=b8-ts-peer drivers/test/b8/run-tsync.sh b c a compare   # 时间同步驱动的完整测试（含只在自写栈上跑的阶段）
```

| 运行名 | 内容 | 比较的用户输出 |
|---|---|---|
| `sensor-abi` | `sensor-abi --strict-errno`：节点 ABI、三节点路由、ALS、采样率 / 参数、环回绕与套圈、无服务、OPEN / CONFIG 失败与超时、槽大小不符等 31 例；模型步进模式，从环里读到的每个字节与规格的合成公式比较 | TAP |
| `sensor-timer` | `sensor-abi` 的 s16：模型定时模式（`sensor-run=timer`），类型 1–3 @ 1000 Hz 跑 2 s，序号与事件自洽 | TAP |
| `cli-imu` | `copro-cli-b8 imu` / `sensor` 8 条命令（解码输出、`--raw`、分组、ctrl / tracker 节点、类型 10、ALS / flicker 原始数据、`copro_als` 的 4992 字节元素），每条命令是一次新会话 | CLI 段（65 行事件） |
| `cli-timesync` | `copro-cli-b8 timesync` 对模型的同步对端：绝对部分（`tsync arm 20000 1000 5`，推送原值）+ 相对部分（6 × `tsync pulse`，`--norm` 逐条核对不变式） | CLI 段 |
| `tsync-abi` | `tsync-abi --phase common`：`/dev/copro_ts` 与 netlink 31 的 ABI、规格 §5.6 的参考向量（24 个脉冲，对端由场景文件 `tsync on / arm / set mcu-off` 驱动） | TAP |

三种配置的模块表：a = P3 参考的原厂模块表 + `copro_common`、`copro_sensor`、`copro_als`（两个时间同步运行名再加 `time_sync`）；b / c = 洁净室栈 + `psl_copro_sensor`、`psl_copro_als`（+ `psl_time_sync`）。时间同步运行名把客体计数器设为 19.2 MHz（`-cpu max,cntfrq=19200000`，真机的频率）。运行目录 `out/b8/final/<配置>/<运行名>/`（+ `rerun/`），不写 `out/p3`。

### 11.3 结果

本次一键复现（2026-12-11 17:31–17:42Z）【确认】`logs/final-run-all.log`、`logs/b8-final-matrix.log`：

| 运行名 | 三配置各自的结果（a = b = c） | 用户输出 a-b / a-c / b-c | 语义 transcript a-b / a-c / b-c | strict a-b / a-c / b-c | 确定性 a/b/c |
|---|---|---|---|---|---|
| sensor-abi | 31 例：27 例通过 + 4 例 SKIP（s16、s23、s24m、s26），0 not ok | 相同 ×3 | IDENTICAL ×3（12 流） | D6 / D6 / PASS | 是/是/是 |
| sensor-timer | s16 1/1 | 相同 ×3 | IDENTICAL ×3（12 流） | D6 / D6 / PASS | 是/是/是 |
| cli-imu | 8 条命令 0 条失败，65 行事件 | 相同 ×3 | IDENTICAL ×3（12 流） | D6 / D6 / PASS | 是/是/是 |
| cli-timesync | 10 条推送正确、0 条错误、1 条 `none`（加载后第一个脉冲不配对，Q1） | 相同 ×3 | IDENTICAL ×3（13 流） | D6 / D6 / PASS | 是/是/是 |
| tsync-abi | 118/118 | 相同 ×3 | IDENTICAL ×3（11 流） | D6 / D6 / E-3 | 是/是/是 |

- 每个比较：启动 ok（模块数 = 模块表：a 17 / 18，b、c 11 / 12）、`payload_rc` 相同、等待时延在界内。a-b、a-c 用到的允许清单项就是 P3 原有的 4 项（启动阶段的 R-1…R-4，§4.2）；b-c 不用任何一项。计数全部精确相同（N12 批处理容差一次都没有生效）。
- strict 一列是信息：a-b、a-c 的 FAIL 只有 P3 已知的 D6（AP 实例命令的 `mode=` 与跨流位置）；b-c 的 `tsync-abi`（E-3）是场景文件在虚拟时间 1000 ms 执行的 `tsync on` / `tsync arm` 落在启动序列的不同位置（b 启动比 c 快），语义比较按流进行、不受影响。
- 被解释的差异全表在 `docs/b8-integration.md` §5：除上面两条外，是 U6（`SENSOR-ENV` / `TSYNC-ENV` / `SENSOR-STDERR` 段只作信息）、N19（相对触发的同步脉冲的 `tick` / `vts` 与 `tsync now` 的读数）、以及只在不带稳定等待时出现的 F-1（§11.4）。矩阵里没有被允许清单压下去的失败用例；4 例 SKIP 在三配置上是同样的 4 例，原因写在 TAP 里。
- 确定性：每个配置每个运行名两次运行的原始 transcript 与用户输出逐字节相同【确认】`logs/b8-final-{a,b,c}-determinism.log`。耗时：b8-a 130 s、b8-b 23 s、b8-c 27 s、b8-compare 24 s。
- 比较规则的自测：tools-selftest 129 项 / 61 例（新增 8 例）；`selftest-b8-mutations.py` 17/17——15 个注入的缺陷（少一次 CONFIG / CLOSE、多一次 OPEN、CONFIG 改一个字节、少一个传感器事件、少一条同步消息或它的应答、绝对脉冲 vts 差 1 ns、相对脉冲的 `mcu_off`、用户输出改一行等）全部查出；2 个按规则放过（B09 定时模式少一行背景记录，N7；B14 相对脉冲只改 tick，N19）【确认】`logs/b8-final-mutations.log`、`logs/final-qtest-tools-selftest.log`。
- 时间同步驱动作者的完整测试改用模型对端（`PEER=1`）：a（原厂 `time_sync.ko`）118/118；b、c 118/118 + own / rebind 32/32；`common` 三配置逐字节相同【确认】`logs/b8-ts-peer-compare.log`、`logs/b8-ts-peer-run-{a,b,c}.log`。
- 调试内核（可选步骤 `b8-debug`，b，KASAN / KFENCE / lockdep / kmemleak / DMA-API / UBSAN）：5 个运行名各一次，5/5 verdict=PASS、`payload_rc=0`，`run-b.sh` 的内核问题扫描 0 行（串口里没有 KASAN / KFENCE / lockdep / UBSAN / DMA-API 报告）；`sensor-abi`、`sensor-timer` 的 TAP 与 `cli-imu` 的 CLI 段与 base 内核逐字节相同；`cli-timesync` 10 条推送正确、`tsync-abi` 118/118（时间表推后，不与 base 逐字节比）；519 秒。这些 payload 自己不触发 kmemleak 扫描——kmemleak 的证据是驱动作者的 `sensor-cycle-debug`（两次扫描 0 个对象）与 `run-tsync.sh bd`（报告 0 行）【确认】`logs/b8-final-debug.log`、`logs/b8-final-bd-<运行名>-debug.log`、`logs/b8-final-run-all-debug.log`；`docs/b8-driver.md` §6.1、`docs/b8-timesync-driver.md` §5.3。第一次运行时 `cli-imu` 的 CLI 段与 base 的行序不同（payload 的输出竞争，已修，`docs/b8-integration.md` §4 F-4）。

### 11.4 原厂行为与规格的对照（"规格说的"对"原厂在模型上实际做的"）

规格由分析侧静态写出；配置 a 是第一次让这四个原厂模块真正跑起来。

| 项 | 结论 | 依据 |
|---|---|---|
| 传感器：线上顺序、OPEN / CONFIG / CLOSE 字段、三节点路由、环头与槽、errno 表（含〔附带〕的）、R2（映射是设备内存，非对齐访问 SIGBUS）、R3 / R4（线程亲和性回退）、无服务时 `open()` 失败 `EPERM`（5 次名字查询约 39 ms） | 与规格一致 | `docs/b8-model.md` §5.3、`out/b8/final/a/sensor-abi/` |
| 时间同步：118 项（设备与套接字 ABI、配对窗口、Q1–Q3、§5.6 参考向量） | 与规格一致；另补测到规格没写的两点（缓冲区后半段不可读的 write 也返回 `-EINVAL`；应答发往请求头里 `nlmsg_pid` 指的端口） | `docs/b8-timesync-driver.md` §5.3、`out/b8/final/a/tsync-abi/` |
| **F-1 重配不只在链路重建时发生**（规格 §1.6 写"只在链路重建场景里看得到"） | **规格不完整**：开机后第一个"A55 上线"事件到达 100 ms 后原厂同样跑重配；此时若已有配置过的客户端，原厂不关已有会话就再 OPEN 一次，原会话的服务端客户端泄漏、其类型保持启用 | `docs/b8-integration.md` §4 F-1；`out/b8/race/a-cli-imu/serial.log`（原厂内核日志）、`logs/b8-int-race-cmp-a-b-cli-imu.log` |
| F-2 配对窗口按**到达时刻**算 | 与规格一致，但对测试有后果：脉冲到消息的延迟（模型默认 2 ms）直接吃掉 ±15 ms 窗口的余量；"脉冲 − 14 ms" 的写入在 2 ms 延迟下三配置都不配对 | `docs/b8-integration.md` §4 F-2；`out/b8/delay2ms/` |
| 规格没有定的清理序列（队列打不开时是否发 CLOSE；ALS 的 client_id 为负 / 名字无结尾） | 没有实测（模型没有能触发的钩子） | `docs/b8-driver.md` §8 |
| R1（OPEN 回复的队列名没有 NUL → 原厂 panic） | 没有在原厂上试（按规格会 panic）；洁净室驱动上是干净的错误返回 | `docs/b8-driver.md` §5 D1 |

### 11.5 洁净室驱动与原厂的刻意差异（全表在 `docs/b8-driver.md` §5、`docs/b8-timesync-driver.md` §3）

线上格式与用户 ABI 不变；差异集中在内存安全与原厂缺陷上：
- 传感器：畸形 OPEN 回复不 panic（D1）；环头不暴露内核指针、写者状态不放在共享页里（D2）；环用普通内核内存（D3）；每个文件拥有自己的环（D4）；ALS 核对队列槽大小（D7）；线程不自选实时优先级与亲和性（D8）；不绑原厂 DT 节点（D11）；没有 PM 回调（D12）。**D16（集成阶段补记）**：上线事件到来时已有活动会话则不重配——不复现 F-1 的泄漏。
- 时间同步：事件驱动而不是每 jiffy 轮询；校验 `nlmsg_len`；状态全部加锁；登记表上限 64；模块可以干净卸载；内核内接口用自己的符号名。原厂怪癖 Q1–Q4、Q6 照原样复现（用户可见结果要逐字节相同）。
- 照原样保留的原厂行为：不解释 RPC 回复里的结果码（D5）、client_id 为负时继续（D6）、`×625/12` 的计数换算写死。

### 11.6 洁净室声明（B8）

- **分析侧**只产出 `docs/b8-sensor-spec.md` 与 `docs/b8-timesync-spec.md`（行为、协议格式、偏移与常数表，用自己的话写）。
- **实现侧**（模型、两套驱动、用户态测试、集成）只读 `docs/` 与公开源码（主线 6.12.58、ACK、QEMU 11.1.4），不读 `WORK/re/**`、不打开或反汇编原厂二进制；原厂模块只在配置 a 里作为黑盒运行，观察设备模型写出的 transcript、测试程序的输出与内核日志。各自的声明见 `docs/b8-driver.md` §9、`docs/b8-timesync-driver.md` §4、`docs/b8-integration.md` §8。
- **例外**：用户态作者读过分析侧给出的库补丁提案 `pico-copro-sensor.patch`（原样收为补丁 0003）。它是用户态源码补丁，不是内核驱动的实现材料；与规格不一致的两处按规格改（补丁 0004）。
- §5 的边界同样适用：两侧是同一模型的不同实例、靠任务指令分隔，不是法律意义上的人员隔离。B8 的三个驱动只依据两份规格（没有 P0 图那类带反汇编位置标签的材料），代码里没有原厂函数名、日志文本或内部符号。

### 11.7 开放项

- **只有真机能回答的**：同步脉冲的硬件来源与周期、脉冲到 (4,5) 消息的延迟（F-2）、`coproMcuOffset` 的含义与变化、Vivian 时钟漂移；头显 IMU 及其余传感器类型的单位、量程、坐标轴与各字段的真实取值（模型里是合成公式）；真实采样率下 LiteQueue 的压力与丢帧；`sensor_vivian_svr` 对参数的校验与结果码；F-1 的泄漏在真机启动时序下是否发生。
- **仿真里没有覆盖的场景**（`docs/b8-integration.md` §7）：链路周期 / 模块重载只在 b、c 上跑（`sensor-cycle`、`tsync-abi` 的 own / rebind 阶段），不在三配置矩阵里；`sensor-abi` 的 s23、s24m、s26；定时模式只跑了 2 s 的 s16（没有 ALS 270 Hz、没有定时模式下的套圈）；时间同步的 S3（漂移扫描）、S12（位姿端到端）、S16（断链期间的脉冲）、Q4、Q6；PM / 挂起；`-smp 2` 与非 icount 下的 a-b / a-c；调试内核只有 b。
- **工具的已知取舍**：N19 遮住相对脉冲的时间量（由 `copro-cli --norm` 在客体里核对）；定时模式的事件是 B 类、条数不比。两者各有一个按设计放过的变异（B14、B09）。

### 11.8 给其他会话的请求（本阶段不改 `WORK/pico-copro`、`WORK/re`、git 仓库）

1. **`WORK/pico-copro` 需要补丁 0003–0006**（`userspace/pico-copro-patches/`，连同 §8 第 1 条的 0001 / 0002）：没有它们，`copro-cli imu` 的采样率单位是错的、类型 6 / 7 / 10–14 不能解析、没有 `copro-cli timesync`。B8 的结果全部来自打过补丁的 `copro-cli-b8`。
2. **`WORK/pico-copro` 与本目录副本已不同步**：`userspace/pico-copro/` 是 P3 的冻结基线（19 个文件与 `SOURCE.txt` 一致）；来源那边之后又有改动，`copy-pico-copro.sh --check` 现在只把来源的漂移报成 `note:`（`--check-origin` 是原来的严格检查）。是否重新拷贝并重建冻结 payload，由主会话决定；本阶段没有重新冻结。
3. **规格更正**（分析侧文档）：`docs/b8-sensor-spec.md` §1.6 应补上 F-1（开机后第一个上线事件同样触发重配，且不检查已有会话）；`docs/b8-timesync-spec.md` §5 的测试提示应写明配对窗口对"脉冲到消息延迟"的敏感性（F-2）。
4. `docs/b8-driver.md` §5 的差异表应正式加入 D16（现在是文末的集成注）。

---

## 12. 阶段 B6：HDMA 引擎与"主线 `dw-edma` 能否直接用"（2026-12-11）

范围：P0–P3 与 B8 覆盖的是邮箱 IPC、virtio / rpmsg、LiteRPC、LiteQueue 与传感器 / 时间同步这几条**控制与小数据**通路。B6 做的是**大块数据**通路：Vivian PCIe 端点里的 Synopsys DesignWare **HDMA** 引擎——AP 远程编程、引擎搬数据、完成发 MSI 的那一条（规格 `docs/b6-hdma-spec.md`）。三件事：(1) 把模型里原来只有寄存器存储的 HDMA 区变成**真会搬数据的引擎**（`docs/b6-model.md`）；(2) 让**未改动的主线 `dw-edma`** 驱动同一个引擎（`docs/b6-driver.md`）；(3) 把原厂 `copro_hdma.ko` 与主线 `dw-edma` 在同一个模型、同一份场景表上**逐条对比**（H12，`docs/b6-integration.md`）。

### 12.1 结论

| 项 | 结论 | 证据 |
|---|---|---|
| **F5 裁定**（`open-questions.md`） | 规格裁定"iATU 直写与 HDMA 两条路都在用，按用途分工"：环 / vring / LiteQueue 这类小结构走 Vivian 侧 outbound 窗口 + CPU 访问（模型直接 DMA 等价），**大块数据（启动镜像、ramdump、NV / rmtfs / mesh、日志）走 HDMA**。B6 只实现并验证 AP 可观测的 HDMA 那一条；本阶段没有新的 F5 证据 | `docs/b6-hdma-spec.md` §1 |
| **模型实现了什么** | `vivian-hdma`：BAR0+0x4000 的 8 通道 × 2 方向寄存器块（布局 = 主线 `struct dw_hdma_v0_regs`）、链表与非链表两种执行、按 AP 写入的 `msi_stop`/`msi_abort`/`msi_msgdata` 原样发完成 / 中止 MSI、规格 §2.7 的全部错误情形、新 V RAM 区 `hdma_transfer`、属性 `hdma-ap-chans` / `hdma-delay-us`、7 个 `x-hdma-*` 钩子（填图案 / 求 CRC / 读 / 读写寄存器 / 注入中止 / 延迟完成 / 状态）。**不敲门铃就什么都不做**：对 P3 / B8 的既有 transcript 没有影响 | `docs/b6-model.md`；qtest 173 项 + svc-unit 56 项 |
| **H1 原厂 `copro_hdma.ko` 在模型上** | **加载并 probe 成功，不需要任何新桩、不需要设备树片段**：14/14 模块、`copro_dma_probe done`、6 条 dmaengine 通道、`/proc/interrupts` 里 6 条 MSI（索引 **0、1、2、5、6、7**）；上线流量正好 78 次 BAR0 访问（关引擎 48 + 每通道 5 × 6），与规格 §3.3 的预估逐条相符 | `logs/b6-a-h1-probe.log`；`docs/b6-model.md` §6.1 |
| **"主线 `dw-edma` 能直接用吗"** | **能。对主线代码的改动是 0 行**（既没有 patch 目录也没有 `#ifdef`，`psl_dw_edma` 是主线 6.12.58 `drivers/dma/dw-edma` 的逐字节副本，3061 行），全部适配在 glue `psl_vivian_hdma` 里：**281 行有效 C 代码**（含注释 388 行），对 B1 `psl_vivian_pci` 的改动 **0 行**；内核不用重编（`CONFIG_DW_EDMA` 仍是 not set，副本按外部模块编）；不需要 `drivers/dma/virt-dma.c`；配置 c（原厂内核）上未签名的 `psl_dw_edma.ko` 的 42/42 导入全部可解析且在许可名单里。唯一的"主线假设与本平台不符"是 **multi-MSI 的 `msi_msgdata` 修正**：端点的 32 个向量来自一个 MSI 能力，Linux 只保留一个 `msi_desc`，`get_cached_msi_msg()` 对所有向量返回向量 0 的消息，于是 `dw_edma_probe()` 把同一个 `msi_msgdata` 写进 6 个通道；glue 在 probe 后读回并按 `base \| 向量号` 改写——**12 行代码**（+20 行注释），不改这 12 行时读方向（AP→Vivian）永远等不到完成 | `docs/b6-driver.md` §3、§3.1 |
| **顺带读出的两处主线缺陷**（观察，未修，供上游核实） | ① `dw_hdma_v0_core_ch_status()` 调 `GET_CH_32(dw, chan->id, chan->dir, ch_stat)`，而宏形参是 `(dw, dir, ch, name)`——**两个实参颠倒**，读到的是别的通道 / 方向的 `ch_stat`；只有 `device_terminate_all()` 的"假忙"判断会走到。② **一次丢失的完成中断会永久毒化一个通道**：`dw_edma_device_terminate_all()` 在 `EDMA_ST_BUSY` 时只置 `EDMA_REQ_STOP`（等下一次中断落实），`dw_edma_free_chan_resources()` 自旋 5 s 后放弃，通道停在 BUSY，之后 `alloc_chan_resources` 一直 `-EBUSY`，而 `__dma_request_channel()` 遇 alloc 失败就整体失败 → **整个设备后续的 `dma_request_chan()` 全失败**（修正前的那次运行里确实如此）。两条都是对公开主线源码的阅读结论，**建议上游核实**；本阶段不改主线副本 | `docs/b6-driver.md` §3.2 |
| **H12 原厂 vs 主线差分** | 4 个公共运行名 × a / b / c × 2 次（a 另有 `stock-pm`）= 26 次运行全部 PASS 且两遍逐字节相同；**`xfer`（75 行结果）与 `conc`（48 行）的用户可见输出三配置逐字节相同**；`errors` 的 a↔主线差异恰好等于记录在案的 31 行期望差异；语义 transcript 在 `xfer`、`conc`、`errors` 上 **a-b / a-c / b-c 全部 IDENTICAL（9/9）**；**没有新增任何允许清单项**；变异自测 18/18 | `logs/b6-final-matrix.log`、`logs/b6-final-mutations.log`；`docs/b6-integration.md` §0、§4 |
| **真实差异（全表 7 条）** | F1 `llp` 的形式（原厂写 V 地址、主线写 BAR4 总线地址 → 按 N20 b 归一，两者指同一块链表内存）；F2 多 MSI 的 `msi_msgdata` 修正写（最终寄存器内容相同 → 按 N20 c 比较"引擎会用的值"）；**F3 中止在 AP 侧看起来像成功**（原厂返回 0，数据没搬；主线报 `aborted`）；**F4 丢失的完成**（原厂 5 s 超时后返回 0 并废掉该通道；主线报 `timeout`）；F5 原厂 API 没有通道排队（客户端层抹平）；**F6 小 / 非页对齐 AP 缓冲**（原厂通路在 26 个探测用例里有 5 个搬错地址却返回成功——失败集合随客户端二进制变化，主线 26/26 全对；页对齐用例两侧全对）；F7 初始化流量位置（实测相同）。关引擎序列、通道配置、启动序列、中断处理、多 chunk、向量分配**逐条相同**——规格 §5.3 第 3 条成立 | `docs/b6-integration.md` §4 |
| **`b8-c` 偶发不确定性** | **根因定位并修掉**：`-icount shift=0,sleep=off` 下主线循环的 `icount_start_warp_timer()` 可能在 vCPU 片段尚未计入指令计数时把虚拟时钟跳到下一个定时器——多跳的量取决于宿主调度；客体用 `CLOCK_MONOTONIC` 播种的 LiteRPC 随机 seqno 因此变化，**指令流与用户输出完全不变**。人为注入 7919 ns 偏移复现出**完全同形**的现象（7031 行里 466 行不同，每行只差 LiteRPC 帧第 0 字节，TAP 逐字节相同）。`qemu/patches/0003-*.patch`（15 行）关掉这个唯一的宿主时序入口；确定性判定**没有放宽**（仍要求原始 transcript 逐字节相同） | `docs/b6-integration.md` §6、`logs/b6-int-flake-evidence.txt` |
| **规格勘误（实验得出）** | ① **`msi_watermark` 从不被写**（原厂与主线都只写 5 个 MSI 寄存器）；② **`llp` 里是 Vivian 物理地址**，不是 PCIe 总线地址（`b7-boot-spec.md` §4.5 对、规格 §2.2/§2.6 需改；两种形式都应合法）。另有两条措辞建议（哑读不可观测、H7 的"等待"是调用者的责任）。**没有改规格文件本身** | `docs/b6-integration.md` §7 |

### 12.2 怎么跑

```
./run-all.sh --only b6-build,b6-a,b6-b,b6-c,b6-compare
scripts/b6-run.sh a|b|c|bd xfer|conc|errors|align|stock-pm [1|2]
difftest/b6-matrix.sh
```

| 运行名 | 覆盖 | 内容 |
|---|---|---|
| `xfer` | H2–H7、H13 | 单段双向、模型预置内容的读出、`vmalloc` 64 KiB 多段、**1400 个互不相邻页**（两个 chunk）、长度 1 / 4097 / 1 MiB、同通道 16 轮、指定通道 0/1/2、双向并发、4 作业抢 3 通道；6 处模型 CRC 校验 |
| `conc` | H6、H7（真并发） | 同上并发部分 + 6 作业 × 2 轮双向 `loop`，设备属性 `hdma-delay-us=2000`（完成延迟 2 ms，6 个通道真的同时在飞） |
| `errors` | H8、H9 | 注入中止、Vivian 侧地址不在 V RAM、完成 MSI 推迟 600 s（= 丢中断）后在同通道 / 另一通道 / 另一方向各跑一次 |
| `align` | 规格 U11 | 5 × 5 的 (长度, 缓冲内偏移) 扫描 + `vmalloc`，每个用例用模型 CRC 核对（F6 的证据） |
| `stock-pm` | H10、H11 | 只有配置 a：stall 门禁（置位后 `send` 立即 `-EBUSY` 且**没有任何 HDMA 寄存器流量**）、挂起 / 恢复（恢复后出现一轮关引擎 + 6 通道 × 5 次 MSI 配置写）、PCI remove / rescan 的链路周期（期间 `state=0`、`send` `-EIO`，之后恢复正常） |

两个测试客户端的**对齐**是 H12 的前提：配置 a 的客户端（调原厂导出 API）加了一个与 `psl_hdma_test` **完全相同的命令与结果行**的 debugfs 入口，于是同一份 payload 驱动两边；`status` 的取值差异、通道排队差异、多 chunk 的构造见 `docs/b6-integration.md` §2.2。

### 12.3 调试内核（可选步骤 `b6-debug`）

`./run-all.sh --with-b6-debug --only b6-debug`：4 个运行名在主线 debug 内核（KASAN / KFENCE / lockdep / kmemleak / DMA-API / UBSAN）上各跑一次，判定 = `verdict=PASS` 且内核问题扫描 0 行；`xfer`、`errors` 的用户输出另与 base 内核逐字节比较（信息）。

这个步骤**第一次跑就查出了一个真缺陷**（`docs/b6-integration.md` §4 F8，在**我们的测试客户端**里，不是驱动或引擎）：`psl_hdma_test` 把会取互斥锁的 `dma_request_channel()` 当成 `wait_event_timeout()` 的条件，于是在通道被占满时 `__might_sleep` 报 `do not call blocking ops when !TASK_RUNNING`（`xfer`、`conc` 各 4 行，结果本身全部正确）。只有本阶段新增的"真并发"场景才会走到那条路径。已修（约 12 行：在 `TASK_RUNNING` 下申请通道，改等通道释放计数器）。

修复后重跑：**4/4 PASS、内核问题扫描 0 行**（没有 KASAN / KFENCE / lockdep / UBSAN / DMA-API 报告），`xfer` 75/75、`conc` 48/48、`errors` 13 条、`align` 52 条 + 27 处模型校验全部正确；`xfer`、`errors` 的用户输出与 base 内核逐字节相同【确认】`logs/b6-final-debug.log`、`logs/b6-final-bd-*.log`（2026-12-11 20:01–20:12Z，11 分）。

### 12.4 洁净室声明（B6）

- **分析侧**只产出 `docs/b6-hdma-spec.md`（寄存器 / 链表 / 中断契约、原厂 AP 侧 ABI 与时序、主线适配分析、场景表、未知项），一律按主线公开定义引用，不重抄硬件手册、不含反汇编。
- **实现侧**（模型、驱动与 glue、集成）只读 `docs/`、本仓库 `S/` 下的源码与日志、以及**公开的**主线 Linux 6.12.58（`drivers/dma/dw-edma` 等）与 QEMU 11.1.4 源码；不读 `WORK/re/**`、不打开或反汇编任何原厂二进制。原厂 `copro_hdma.ko` 只在配置 a 里作为**黑盒**运行，观察的是模型写出的 transcript、客户端的返回值与搬到的字节、以及它自己打印的内核日志。各自的声明见 `docs/b6-driver.md` §8、`docs/b6-integration.md` §9。
- `psl_dw_edma` 是主线源码的逐字节副本（出处与 sha256 在 `drivers/psl_dw_edma/README.md`）；§5 的边界同样适用。

### 12.5 开放项

- `docs/b6-integration.md` §8 的 U12（真机上 multi-MSI 的 `msi_msgdata` 由谁修正）、**U13（F6 的真实原因：原厂通路对小 / 非页对齐缓冲为何搬错地址）**、U14（丢中断后通道的恢复条件）、U15（真实完成延迟与合并）、U16（非链表模式在真机上是否被用）。
- 规格 §7 的 U1（cycle / CB 位的真实语义）、U5（寄存器复位值）、U6（真实硬件的错误行为）、U7 仍未知；**U9、U10 已关闭**（原厂模块能在模型上 probe；未签名的主线 `dw_edma.ko` 能在原厂内核上跑）。
- **需要真机的最小清单**：6 个通道 `msi_msgdata` 的实际内容（U12）；一次非页对齐小缓冲的传输在真机上是否也搬错（U13——若也错，那是原厂栈的一个真实缺陷）；完成 MSI 的真实延迟与是否合并（U15）；整块 HDMA 寄存器的复位值（规格 U5）。
- 建议上游核实的两处主线缺陷见 §12.1（`docs/b6-driver.md` §3.2）。

---

## 13. 显示 / XR 链路：B11 取帧接口、B13 左右眼后端、B12 显示状态 RPC（2026-12-12）

计划在 `docs/display-plan.md`。三件事合起来回答一个问题：**在没有真机、没有真屏的情况下，怎么证明"合成器真的画出了这一帧，而且这一帧真的到了屏上"**，并且让这个证明在拆掉任何一环时失败。

### 13.1 做了什么

| | 模型侧 | AP / 客体侧 | 文档 |
|---|---|---|---|
| **B11** 取帧接口 | `vivian-frame.{c,h}`：`qemu_console_register_listener()` 挂在虚拟显示适配器的刷新事件上（**故意不实现 `dpy_refresh`**，保持确定性）；帧号从像素里的标记带解出来；证据表 `frames.csv` + 每帧 PPM/JSON | 合成器按规范画 8 字节标记带（64 格、CRC-8）；`userspace/tools/frame-mark.py`（独立解码）、`frame-capture.py`（转 `psl-display-capture/1`） | `docs/b11-frame-interface.md` |
| **B13** 左右眼后端 | `vivian-eyes.{c,h}`：独立的 CPU 后端，模拟解压后的 DSI RX 与两块屏的输出，产出 `eyeL` / `eyeR` 两路并各自写标记带 | 无（纯模型侧） | `docs/b13-eye-backend.md` |
| **B12** 显示状态 RPC | `vivian-svc-display.{c,h}`：VstService / XrDisplay LiteRPC 仿真（rpmsg 地址 0x414）、状态机 `OFF/STARTING/ON/FAULT`、开机闸门、取帧闸门 | `kmod/bd-display/`（`/dev/bd_display0` 替身）、`userspace/vst/psl-vst-ap.c`（裸系统调用的 LiteRPC 客户端） | `docs/b12-display-rpc.md` |

**这三步都是脚手架，不是协议实现。** 只有服务名（`vivian_vst` / `XrDisplay`）、请求码（`0x5003` / `0x5002` / `0x5014` / `0x501a` / `0x5000`）、节点名与两个 ioctl 号来自计划、仓库根的 `docs/protocol/copro.md` 与 compositor 的源码注释；**线上字节布局、全部返回码、全部时序、`arg0` 的位含义、面板尺寸、分眼方式、旋转、alpha 都是脚手架自己定的，文档里逐条标成假设**。真格式等 B15 之后拿到样本再推导，届时只需改模型的解包与 `psl-vst-ap` 的打包。

### 13.2 怎么跑

```
./run-all.sh --only b11-frame,b13-eyes,b12-display      # 三步（各自会按需跳过）
qemu/test/run-all.sh b13check                           # 19 个 qtest，2400 项检查
docker/compare-emu-qemu.sh                              # devtools 镜像新旧对照
```

（2026-12-12 时的命令。2026-12-14 起都要 `PSL_STAGEB_RUNNER=docker`。不用 Docker 时跑 qtest：`python3 qemu/test/run-native.py b13check`。现在共 21 个 qtest。`b16-dfs` 加入后，默认步骤是 15 个。）

默认步骤从 13 个增加到 **14 个**（新增 `b12-display`；`b11-frame`、`b13-eyes` 也在默认列表里）。新增的模型属性**默认全部关闭**，所以 P3 的参考 transcript 与原有截图测试都不受影响（`qemu/MODEL_VERSION` 的 `change=` 行写明了这一点）。

### 13.3 结果【确认】

- **qtest**：frame / eyes / vst 三组分别 **100 / 98 / 78** 项；`qemu/test/run-all.sh` 从 16 个测试增到 **19 个、2423 项检查，0 失败**；`qtest-skel` 仍 121/121。
- **B11**：客体画的帧号在主机侧由两条独立路径解出同一个值（模型自己的解码 + `frame-mark.py`）；离线回放一张合成图能走完整条记录路径。
- **B13**：`chain:PASS nobackend:DETECTED stale:DETECTED`——拆掉后端和重放旧帧都让新测试失败，而原有的 `screendump` 截图测试照样通过。devtools 的只读判定器 `devtools/psl/displaytest.py` 对同一份抓取给出 `model=3 left=3 right=3`，`model-continuity` / `panel-left` / `panel-right` / `panel-pairing` 全 PASS（`ap-frames`、`rpc-display-on`、`model-frames` 需要 devtools 自己的 AP 侧帧与 RPC 记录，仍 FAIL）。
- **B12**：`[b12] display verdict=PASS`，细节见 §1 状态表那一行。
- **一键复现**：`./run-all.sh --from qemu --force` 14 步全过。配置 a 的复现判为 DIFFERS，164 个文件里 18 个不同——B13 那次逐一核对过，**全部是 QEMU 二进制身份的 `qemu.txt`**，非 `qemu.txt` 差异 0 个；B12 那次没有再逐一核对。
- （2026-12-15 注：上面 B13 那条里 `ap-frames`、`rpc-display-on`、`model-frames` 的状态是 2026-12-12 时的。之后开发工具补上了 AP 侧帧和 RPC 记录，这三项在 `psl displaytest` 里都通过，例如记录 `20261215-160433` 的 chain 用例。）

### 13.4 洁净室声明（B11 / B13 / B12）

- 分析侧只产出 `docs/` 下的规范（接口文档、协议猜测与假设清单），不含反汇编、不抄原厂二进制里的字节。
- 实现侧只读 `docs/`、本仓库源码与日志、公开的 QEMU 11.1.4 与 Linux 6.12.58 源码；compositor 的 `psl-bddisplay.c` 以**只读副本**参与编译（`out/b12/psl-bddisplay.readonly.c`，0444），一个字没改。
- 没有任何设备标识、标定数据、密钥或原厂二进制进入本目录。

### 13.5 B14 的三项跟进（2026-12-12，开发工具会话提出）

1. **文档笔误已改**：`docs/b11-frame-interface.md` §3.2 示例表里帧号 0 的 CRC 原先写成 `f1`，正确是 `5b`。四行示例现在都填了完整的 8 字节，并由本节的 `crc8()`、`frame-mark.py encode` 与模型 hook `frame mark` 三方算过一致（qtest 第 1 节本来就在核对这些向量，笔误只在文档里）。
2. **替身模块多了 `emu-hmd` 一份**：同一份 `kmod/bd-display/` 源码对着 `emu-hmd` 内核再编一次（`scripts/b12-build-ap.sh kmod-hmd` → `out/b12/kmod-emu-hmd/`，`all` 两个一起出，没有那个内核就 SKIP）。`scripts/b12-run-display.sh --variant emu-hmd` 在那个变体上把整条"替身节点 → `serve` → `0x5003`"跑通了：`verdict=PASS`、`recorded=[1, 3]`、两行 `frame-check match=1`（`logs/b12-display-emu-hmd.log`）。
3. **输入侧故障注入加了**：新属性 `frame-inject=drop:<N>|replay:<N>`（默认 `off`），`docs/b11-frame-interface.md` §4.1。`drop` 让证据表的帧号出现空洞，`replay` 把上一帧的像素按旧帧号再记一次——这就是 `model-continuity` 一直缺的现场反向用例。qtest frame 组从 77 项增到 **100 项**。模型重新冻结为 `build_id=b14-2026-12-12T06:14:40Z`（overlay 仍 46 个文件，`9b5e7190…`，二进制 `3f2ca745…`）。

### 13.6 B16：DFS 参考解码器（2026-12-12）

照 **Vivian 侧**格式记录（`research/reverse-engineering/b15-dfs-vivian-side.md`）写的独立 CPU 参考解码器，并接进模型的眼后端。详见 **`docs/b16-dfs-decoder.md`**。

1. **三层，证据分量不同**（这是这一项的要点）：
   - **载体层**（像素 → 172 个元素）照的是 `docs/b15-comparison.md` 的"载体层"一节，**出自 AP 侧，和合成器的编码器同源**。这一层将来和 B17 对接成功**不算独立验证**。
   - **结构层**（172 个元素 → 字段 + 校验）和**展开层**（按分区把 2080×2176 展开成 3552×3840）只照 Vivian 侧记录（§5.1 / §5.2 / §5.4 / §4.2 / §4.3 / §4.5 / §6）。这两层和编码器对上才是有意义的交叉验证。
2. **参数 + 来源强制**：35 个值，**21 个有记录节号，14 个是假设**；有值而不写 `.source` 或 `.assumed = 1` 的键，加载器拒绝整个文件。记录里没有的一律写"实验格式"：元数据行首/末（`carrier.row`）、哪一半是左眼、判决阈值、区边界规则、无效元数据的动作。
3. **健壮性不只验 CRC**：元素个数、首尾标记、CRC-32（元素 4..167 按 u16 LE）、fs_mode 位宽、边界单调、末项等于尺寸、缩放比范围、分区自洽 `输出宽 × sf == 输入宽 × 4096`、声明尺寸一致——每条都带 `[确认]`/`[实验]` 依据。记录自己的 **13 个样本全部给了预期结果并测过**（u16 和 u32 两种形式）。一个发现：`oob_wide_value` 的超宽值在 u16 载体里**根本检不出来**，因为每元素只有 16 位；这一点当成明确断言测着。
4. **插值的规则和误差范围事先写明**（§4.5 说取整、区边界、画面边缘都无证据）：取样位置 `xf = tci[k-1] + (u+0.5)·sf/4096 − 0.5`，1:1 分区零误差逐像素拷贝；nearest 精确、bilinear ≤ 1 LSB、lanczos3 在 1:1 分区逐位恒等、常数区精确。**32 相半核表没有复制**（那要原厂权重表），所以 lanczos3 是独立实现，不是 DPU 那一个的位级模型。
5. **加噪代替没有模拟的 DSC**：标称 0/255 往中间推 16/64/100/127 仍全部解出，推 200 明确拒绝不静默；阈值 128/127 写进文档，夹在中间的像素计数上报。
6. **模型侧两份实现，故意不共用代码**：`frame-eye-unfold=dfs` 现在真的能跑（`vivian-eyes-dfs.c`，只做 nearest 几何，不是画质模型），和 `userspace/dfs/` 的参考解码器一行代码都不共用——qtest 用同一套手算控制点分别核对两边。新属性 `frame-eye-dfs-row=top|bottom`、`frame-eye-dfs-invalid=preset|refuse|hold`，**默认值都标成假设**。帧号标记带与元数据行可以共存（带在 `bl` + 元数据在首行，已测）。**对接取值**：合成器会话的 DPU 编码器窗口目前出的就是这一对（元数据在首行、标记带左下、方格 8，是它的中期结果），所以参考解码器的默认值取这一对，但仍标成假设；模型侧 `frame-mark-origin` 的默认值没有改（改它会改变旧行为），DPU 模式下显式写 `frame-mark-origin=bl`。

自测：参考解码器 **96 项**、图案 12 项、qtest eyes 组 117 → **157 项**，全套 19/19 PASS（**2482 项**）。真实尺寸 4160×2176 → 3552×3840 走过全路径（25 个分区、13 639 680 次取样、中心 1120×1152 逐像素精确）。模型重新冻结为 `build_id=b16-2026-12-12T07:22:53Z`（overlay **47** 个文件，`64dc6acb…`，二进制 `86860972…`），镜像重编，`compare-emu-qemu.sh --old psl-emu-vivian-qemu:pre-b16-dfs`：属性 79 → 81（只多了那两个，没少），两个镜像 **14 VERIFY PASS / 0 FAIL 且逐行相同**，transcript 词汇未变。

### 13.7 开放项

- **格式全未证实**：返回码、`arg0` 位、时序、面板尺寸、分眼与旋转（`docs/b12-display-rpc.md` §5、`docs/b13-eye-backend.md` §7 逐条列出）。
- **真机上的 `VstService` 行为完全未知**：背光与屏温除了"被记录"以外有什么效果、关屏后面板真实残留、异常上报的真实语义。
- `psl_bddisplay` 替身的 `overrun` 分支没有专门测过；AP 侧没有真的 `XrDisplay` 服务，状态上报在客体里按既有规则超时（不影响屏状态）。
- ~~**没有用 devtools 镜像实际取过一次帧**：等 B14 的 `LiveAdapter` 接上（devtools 会话在做）。~~（已过时：`psl displaytest` 从 2026-12-12 起现场取帧，先用 Docker 镜像，现在用原生 QEMU，见 `docs/b18-mr-plan.md` 的现状一节。）
- **B16 的载体层和编码器同源**（§13.6）：那一层出自 AP 侧材料，对接成功不算独立验证；独立的只有结构层和展开层。
- **B16 里标成假设的**：元数据行在首行还是末行、哪一半是左眼、无效元数据时的行为、插值的取整与边界规则、判决阈值。DSC 没有模拟（用加噪替身），Lanczos3 不是 DPU 那一个的位级模型，fs_mode 1/3 没做。

---

## 14. M3 · MR 透视：模型侧的 B18c–B18f（2026-12-12 起）

**现状（2026-12-15）：M3 在模拟环境通过**，结论等级是合成测试。`psl displaytest --link mr` 的 14 个用例在窗口和租约两条路径上都通过，默认路线和 Venus 路线都跑过。`--link mr-dpu` 在两条路径上通过，只跑了同屏一个用例。记录编号和限制见 `docs/b18-mr-plan.md` 的现状一节。下面是 2026-12-12 起模型侧的记录。

计划与对接约定在 **`docs/b18-mr-plan.md`**（协调会话写的），模型侧的实现记在 **`docs/b18-mr-model.md`**。共同约定（坐标系、模拟时间、帧号、录制文件）在仓库的 `docs/simulator/conventions.md`。

**整项都是实验格式**：Alpha 载体、相机标定、重投影、屏端处理各级顺序，两份 B15 记录都没有证据，这里实现的是计划文档约定的那一套，没有和原厂对照过。

### 14.1 B18d 拆 Alpha 和混合（完成）

- **载体**：链路帧宽一倍，左半是预乘过 Alpha 的画面，右半是 Alpha 图（值写在 R/G/B）。眼别切分、面板 fit、DPU 展开、元数据行、帧号标记带**只认左半**；右半走同一套几何，DPU 模式下**用左半解出的同一组分区**展开。标称 Bypass 7104×3840 / DPU 8320×2176；非标称尺寸记一条 `X frame mr-geom` 并照常出图，**只有奇数宽才拒帧**。`VIVIAN_FRAME_MAX_DIM` 8192 → 16384（DPU 的 MR 帧宽 8320）。
- **混合**：`输出 = 图形 + (1 − Alpha) × 相机`，整数 `g + ((255 − a)·c + 127) / 255`；`a=255` 精确得 `g`、`a=0` 精确得 `g+c`，两端都能手算。夹到 255 的像素计数（`clip=`），Alpha 三通道不一致也计数（`alphadis=`）。
- **新属性，全部默认关闭**：`frame-alpha=off|split`、`frame-mr-camera=off|rgb:R/G/B|file:<ppm>`、`frame-mr-inject=off|alpha-invert`。给了相机却没开载体 → realize 阶段拒绝。分隔符用 `/` 不是 `,`（逗号会切断 `-device` 选项，有反向用例）。
- **跑过的**：qtest eyes 组 157 → **198 项 0 失败**，全套 19/19 PASS（**2523 项**）。全不透明逐字节等于图形、全透明等于图形+相机（黑画面时精确等于相机）、横向斜坡逐通道等于公式、`file:` 静态图原样、DPU+MR 的分区对齐与"只把 1:1 区的 Alpha 置 0"按区混合。**反向用例**：Alpha 反相、不开载体、只拆不混、Alpha 三通道不一致、奇数宽、相机文件读不到、`rgb:1,2,3`、没开载体就给相机。
- 模型重新冻结为 `build_id=b18d-2026-12-12T07:45:54Z`（overlay **48** 个文件 `ec7a8a7d…`，二进制 `521f1ab9…`），镜像重编，`compare-emu-qemu.sh --old psl-emu-vivian-qemu:pre-b18d`：属性 **81 → 84**（只多那三个，没少），两镜像 14 VERIFY PASS / 0 FAIL 逐行相同。
- **一个要反馈给合成器的发现**：计划说"Alpha 半边的元数据行写 0"，但左半的元数据行是载体、不是预乘画面，所以那几行出来是"元数据图样 + 相机"并夹到 255，不是"只有相机"（已测，`clip=` 非零）。改法在合成器那一侧（那一行写 255 最省事），我没有自己改。另外：DPU 模式下 Alpha 和画面走同一组分区压缩（真机若用 Lanczos3，Alpha 与画面模糊方式不同会出光晕）；Alpha 占满三通道等于三倍带宽传一个值，而链路是 DSC 有损。
- **没验证的**：原厂的载体/预乘/混合顺序全无证据；相机现在是常量色或静态图，**没有帧号、位姿、重投影**（B18c）；屏端处理（B18e）、时序与断流（B18f）还没做；真实尺寸只验了属性与几何，吞吐没量。

### 14.2 B18c 相机通路（完成）

- **录制目录**：`frame-mr-camera=dir:<目录>`，里面是 `calib.json`、`camera.jsonl`、`head.jsonl` 和相机图像，字段照共同约定的 `camera` / `head` 流。**标定是合成的**（`userspace/tools/mr-camgen.py` 生成；内参 `fx=fy=宽`、主点在中心、外参 ±32 mm，都为了能手算），仓库里不放原厂或个体标定数据。
- **每显示帧每只眼**：显示时刻 = `(n−1)×间隔`（72 Hz 13888889 ns / 90 Hz 11111111 ns，`frame-mr-hz`）→ 选 `sim_time ≤ 显示时刻` 的最新相机记录（重复用就计数，B18f 的断流判定建在这上面）→ 取曝光位姿和显示位姿（查表取最近的旧样本，**不插值**）→ 平面单应 `H = K_eye·(R + t·nᵀ/d)·K_cam⁻¹`，最近邻取样，视场外留黑并计数。没有深度、没有畸变——计划第一步只做平面单应。
- **属性**：`frame-mr-reproject=off|homography`（默认 `off` = B18d 的缩放）、`frame-mr-hz=72|90`、`frame-mr-inject` 新增 `cam-stale`（发上一条记录，devtools 要的"相机帧换成旧帧"）。
- **跑过的**：qtest eyes 198 → **230 项 0 失败**，全套 19/19 PASS（**2555 项**）。期望值全部来自 `mr-camgen.py`（**独立实现同一套重投影**，自带 16 项自测，在 qtest 里先验证它自己）：恒等位姿逐像素相符；选帧与两个时刻和它一致；曝光早一帧 + 5° 偏航时点移动 **fx·tan(5°)=44.8 px**（实测 45）且每个亮像素都回到相机那个点；30° 偏航时 36626 像素计入视场外；慢相机 `reuse=4`；没有可用相机帧时**跳帧**并报 `X frame cam why=no-frame`。**反向用例 9 条**：`reproject=off` 点不动、`cam-stale` 拿到更旧的帧、7 种 realize 拒绝（目录不存在、`calib.json` 没相机、时间倒退、未知 reproject、`hz=60`、`cam-stale` 没 `dir:`、没开载体）。
- 冻结为 `b18c-2026-12-12T08:23:11Z`（overlay **49** 文件 `db6777c1…`，二进制 `ba79b9e5…`），镜像重编，`compare-emu-qemu.sh`：属性 **84 → 86**（只多 `frame-mr-hz`、`frame-mr-reproject`），两镜像 14 VERIFY PASS / 0 FAIL 逐行相同。
- **没验证的**：原厂的标定格式、重投影做法、真实外参全无证据；只有平面单应，无深度/畸变/时间插值；相机图像还是合成图案，`simulator/` 的房间渲染没接；72/90 现在只是启动属性。

### 14.3 B18e 屏端处理（完成）

- **五级，固定顺序 chroma → uniformity → gamma → tonemap → lut3d，各自单独开关，默认全直通**：只有给了表文件（`frame-screen-chroma` / `-uniformity` / `-gamma` / `-tonemap` / `-lut3d`）那一级才打开。chroma 是每通道径向缩放（唯一的几何级）；uniformity 是粗网格 1/256 增益；gamma 是每通道 256 项查表；tonemap 是对亮度 `(77R+150G+29B)/256` 查表再等比缩放三通道（保色相）；lut3d 是 N³ 三线性插值。**顺序本身是假设**，没有记录说原厂按什么顺序。
- 表是 JSON，字段逐个查范围，**不合格在 realize 阶段拒绝**；全部由 `userspace/tools/screen-tables.py` 按公式生成，**仓库里没有任何原厂或个体标定数据**。
- **跑在成品面板图上，混合之后、帧号标记带之前**——标记带是我们自己的测试标记，这样其它测试才继续读得出帧号（也是一条有意的假设）。
- **跑过的**：qtest eyes 230 → **272 项 0 失败**，全套 19/19 PASS（**2597 项**）。期望值来自 `screen-tables.py`（独立实现同一套五级，自带 15 项自测，在 qtest 里先验证它自己）：一级不开时逐字节不变；五级各自的直通表逐字节不变且只有那一级跑过；五级各自的非直通表逐像素相符（并先断言该表确实改变了图）；手算单点 gamma `(10,20,30)→(245,20,15)`、lut3d `→(30,20,10)`、tonemap 灰 100→50；五级全开时逐像素等于同序的独立实现，夹值被计数。**反向用例 13 条**：倒序结果不同（证明"固定顺序"是真假设）、开着 gamma 时帧号仍读得出、11 种坏表全部在 realize 拒绝。
- 冻结为 `b18e-2026-12-12T08:40:37Z`（overlay **50** 文件 `3c9dcbcc…`，二进制 `dff836bb…`），镜像重编，`compare-emu-qemu.sh`：属性 **86 → 91**（只多那五个），两镜像 14 VERIFY PASS / 0 FAIL 逐行相同。
- **没验证的**：原厂有哪几级、顺序、算法和表格式全无证据；真机表是个体标定数据，不入库；chroma 没有畸变多项式、uniformity 没有插值、tonemap 的保色相做法是自选；运行时改表还没做；真实面板尺寸下的耗时没量。

### 14.4 `emu-hmd` 的两个 MR 模式（已在，重建带进去了）

7104×3840 和 8320×2176 不需要我这边新写：**合成器会话已经把它们加进了 `compositor/kernel/patches/0001-virtio-gpu-psl-test-hmd-output.patch`**（连同 `#undef XRES_MAX` / `#define XRES_MAX 16384`，因为这两个模式比 virtio-gpu 驱动原来的 8192 上限宽）。那份补丁是合成器会话的，我这边只读着用。

我重建了 `emu-hmd` 内核把它们带进来：`scripts/b11-hmd-build.sh all` 之后 `out/export/emu-hmd/Image` 里四个模式名都在（`4160x2176`、`3552x3840`、`8320x2176`、`7104x3840`），`emu` 变体里**一个 MR 模式都没有**（按要求没动它）。

**新鲜度问题已修**：第一次 `all` 时 `src` 步骤正确应用了新补丁，内核步骤却判成 `up to date: configuration, source and toolchain unchanged`，Image 里没有新模式。原因是容器内的 `input_stamp()`（来自 b10k 那套内核脚本，由归档提交恢复出来、只读）只哈希 `.config`、上游 tarball 的签名戳、编译器版本和版本字符串——**不包含打过补丁的源码**。对 base/debug/emu 没问题（它们用的是未打补丁的树），对 `emu-hmd` 就漏了。

修法在我自己的 `scripts/b11-hmd-build.sh` 里（那份 `in-container-build.sh` 是恢复出来的只读副本，prepare 本来就已经在打补丁式改写它）：

1. `prepare` 把补丁集的 sha256 写成 `kdir/patchset.sha`；
2. 同时改写 `input_stamp()`，`VARIANT=emu-hmd` 时把 `patchset.sha` 一起哈希进去；
3. `src` 步骤不再自己算一遍补丁哈希，改成读同一个文件，两处永远不会不一致（没有 `patchset.sha` 就要求先跑 `prepare`）。

这样补丁一变，`prepare` 写出的 sha 就变，内核步骤的戳也变，**不带 `FORCE=1` 也会重建**。

### 14.5 B18f 时序和恢复（完成）

- **虚拟时钟**：每显示帧推进一个帧间隔（72 Hz 13888889 ns / 90 Hz 11111111 ns），**从不读宿主真实耗时**；连续帧的结果和 B18c 的 `(n−1)×间隔` 完全一致。**刷新率切换**（`eyes hz 72|90`）、**帧号重启**（合成器重启）和**无编号帧**都"重定基到一个间隔之后"，所以**时间永不倒退、一段记录可以跨越重启**。`eyes clock` 给出 `hz/interval/t/frame/rebases/svcresets/stalled`。
- **相机断流**：每只眼各记"多久没有新相机帧"；达到 `frame-mr-stall`（默认 **3 个相机曝光周期**，`0`=永不上报；周期取录制里相邻曝光的最小间隔，算不出来时退回数显示帧——B18g 改的，原来数显示帧会把"相机比显示慢"的正常节奏判成断流）就**继续给最后那张相机帧并按当前头部位姿重投影**（头不动才逐像素相同；只有没记录可投时才冻住面板，`hold=` 只数那些）、记 `X frame cam why=stalled … held=<帧号> frames=<k>`、并让显示服务进 `abnormal` + 发 `VST_CAMERA_ABNORMAL`（和 B12 的 `vst abnormal camera` 同一条路）。新相机帧**解除模型自己的断流**并记 `S frame cam recovered`；**显示服务的异常仍由 AP 的 `vst recover` 清**——真机上恢复由 AP 驱动，模型不悄悄清别人的服务状态（有意的选择）。
- **显示服务复位**（`eyes svc-reset`）：忘掉时钟、暂存帧、断流，**计数器不清**（一次运行一张证据表），记 `S frame svc-reset`；之后合成器从帧 1 回来，`t` 从 0 继续，混合照常。
- **故障注入三条齐了**：`alpha-invert`（B18d）、`cam-stale`（B18c）、**`no-recover`**（断流后无论来多少新帧都不恢复）。
- **跑过的**：qtest eyes 272 → **307 项 0 失败**，全套 19/19 PASS（**2632 项**）。每种扰动"稳态→扰动→稳态"三段：MR 全关时时钟照样走；72→90 切换后第一帧正好 +11111111；帧号重启后 `t` 继续加而不倒退（`rebases=1`）；断流在第 2 个无新帧的曝光周期触发、`held=3`、服务变 `abnormal`，断流期间头不动时面板与上一帧**逐像素相同**、头在动时每个亮点都落在 mr-camgen 独立算出的"旧相机帧按当前位姿重投影"的位置上（两种模式各一条，`hold=0`）；新帧后 `recovered=2`、`vst recover` 才清服务；复位后计数器留着、帧 1 又在 `t=0`。**反向用例 5 条**：`frame-mr-stall=0` 不上报但照样复用、`no-recover` 永不恢复、三种 realize 拒绝。
- 冻结为 `b18f-2026-12-12T08:52:53Z`（overlay 仍 **50** 文件 `089f4018…`，二进制 `1bc6ff80…`），镜像重编，`compare-emu-qemu.sh`：属性 **91 → 92**（只多 `frame-mr-stall`），两镜像 14 VERIFY PASS / 0 FAIL 逐行相同。
- **没验证的**：真机的断流判定、保持策略、上报消息和恢复时序全无证据；**宿主实际耗时和吞吐没有量**（计划里要求单独报告，这一项没做）；刷新率切换没有模拟换模式时的黑屏/重同步；`eyes svc-reset` 只模拟"模型显示服务复位"这一种。

M3 模型侧四项（B18c–B18f）做完。`emu-hmd` 的两个 MR 模式（7104×3840、8320×2176）已经由合成器会话加在 `compositor/kernel/patches/0001-virtio-gpu-psl-test-hmd-output.patch` 里（连同把 `XRES_MAX` 提到 16384），我这边重建了 `emu-hmd` 内核把它们带进去；`emu` 变体没动。

### 14.6 宿主耗时和吞吐（完成）

量法本身踩了一个坑：顺序一个个量，同一配置两遍能差一倍，还出现过"某配置比它自己的子集还快"。改成**交错测**（一组配置的 QEMU 同时开着轮流各放一帧）之后数字才站得住。结论只有量级上的两条：**开 MR 大约把每帧处理翻一倍**（DPU 25.0 → 52.0 ms，Bypass 35.7 → 72–90 ms），**DPU 链路比 Bypass 便宜**（9.0 对 13.6 Mpx）。MR 四个变种之间的差别全在噪声里——这台机器 10 核、量时负载 6.3–9.1（别的会话在跑 QEMU），同配置两次能差 10–15 ms。详细表和每一行的计数器见 `docs/b18-mr-model.md` §5，harness 是 `qemu/test/bench-vivian-mr.py`（`-n` 给帧数，`--only` 挑配置）。

（这些是 2026-12-12 的数字，在 M5.11 之前。之后经过五轮优化：整台设备一个线程池、相机图像按内容复用、可选的 `frame-unlock`。第五轮在 Venus 路线上量到每秒约 bypass 71、dpu 60、mr 28 对双眼帧。见 [M5.11 结果](../../docs/simulator/m511-results.md) §§9–12 和 [Venus 记录](../../docs/simulator/gpu-venus.md) §8.6 的分段计时。）

### 14.7 用渲染出来的房间跑相机通路（完成）

M4 会话的 `psl-sim camera` 输出（构建副本 `simulator/out/camera/`：1023 帧录制、两路相机 512 帧 320×240）**实跑通了**：`qemu/test/qtest-vivian-camsim.py`，**19 项 0 失败**，判据还是 `mr-camgen.py`（同一约定的另一份实现，这次指向渲染目录）。选帧、每只眼各自的相机、曝光/显示时刻、`oob=0`、alpha=0 处逐点等于判据单应指向的相机像素、alpha=255 处房间不透过来，全对。顺带改了两处：**`camera.jsonl` / `head.jsonl` 的时间字段 `t` 和 `sim_time_ns` 都认**（相机目录因此可以直接是录制目录的一部分），**每条流 4096 的静默截断改成报错并把上限提到 262144**（72 Hz 约 60 分钟）。**限制**：重投影是 `plane_m` 单平面的，渲染画面有真实远近，所以只有那个距离上的东西位置对；要做带深度的重投影需要渲染器每帧给一张深度图（每像素到光心的米数，float32，同分辨率同相机编号，无效给 0/NaN，外加近/远裁剪面）——M3 验收不要求，没做。

### 14.8 M4 回放：在模型里回放模拟器的录制（M4 已在模拟环境通过）

**现状：** 原标题写的是“模型侧完成，客体端到端未验证”，已过时。2026-12-12，同一段录制在 copro-sim 和本模型两个后端上 8 条流逐条相同，见 `simulator/docs/qemu-vivian.md`。现在不用 Docker 的做法是 `psl simtest --backend vivian-qemu`。下面是模型侧当时的记录。

`sim-replay=<宿主路径>` 读 M4 的 `replay.bin`（**默认空 = 关**，不给录制行为一字不变），按 `simulator/docs/backend-replay.md` §6 把头、手柄+按键、手势、眼动、IMU 五条流写进对应队列，处理 `scenario`（温度、降频、瞳距、睡眠/唤醒），加载录制后停掉模型自己的固定轨迹；算术全部用模拟器会话的 `psl_replay.h`（只读副本在 `qemu/overlay/.../vendor/`，`scripts/replay-vendor.sh check` 进了套件防止悄悄分叉）。`qemu/test/qtest-vivian-replay.py` **82 项 0 失败**：INFO/STEP 逐字节、每条队列元素逐字段、§3 的服务门控、IMU"时刻之前的每条都要发"、scenario 的效果、以及 9 条反向用例。细节、和 copro-sim 的差别（IMU 传输、序号基点、按实时推进用的是 QEMU 虚拟时钟）、以及**还没验证的**（客体里的 `psl-sim compare` 逐条比较、`drv_imu` 是否一致）都在 `docs/m4-replay.md`。

**B18g 报回来的两件事（2026-12-12 修）**：(1) 眼输出的标记带原来固定画在左上、格子固定 8，而证据表按 `frame-mark-origin` / `frame-mark-cell` 解码——`bl` 下右眼行成了 `frame_no_src=none`，左眼行更糟，报的是**输入帧的带**（`kind=in`）透过来的帧号。现在两边共用 `vivian_frame_mark_geom()`，qtest 第 13 节覆盖 `bl`/`tl` × 格子 8/4/16 并校验带里的 `kind`。详情见 [b13-eye-backend.md](docs/b13-eye-backend.md) §2.1。(2) 镜像每次重编除了移动的 `:1` 还会打一个不可变标签 `psl-emu-vivian-qemu:<build_id>-<二进制 sha 前 12 位>`，并打印镜像号；`out/export/emu-hmd/EXPORT-INFO.txt` 里新增 `export_id`（整棵树的摘要，`verify` 会重算核对）和 `model_build_id`，使用方可以核对自己跑的是哪一份。

**客体里跑通了一次**（`scripts/m4-run-replay.sh`，`logs/m4-replay.log`）：带 `sim-replay=` 的模型上十二个模块照常加载（ok=12 failed=0），AP 用 `copro-cli sim-step` 逐帧推进模拟时钟，`copro-cli pose` 从 SlamDataQueue 读回六条位姿，时间戳精确是 1e9+i·13888889、位置精确是录制里的 `[0.01·i, 1.6, -0.02·i]`——整条"录制 → 模型 RAW 轴 → 驱动 → 库 app 轴"把房间坐标原样还回来了。为此给 `copro-cli` 加了 `sim-info` / `sim-step`（`pc_tracking_cmd_raw` 保留回复负载）。**这不是端到端比较**：`psl-sim compare` 还要房间应用进客体，缺口写在 `docs/m4-replay.md` §5.4。
