# 阶段 B：PICO Space Pro 协处理器栈的 QEMU 仿真（stageb-qemu）

范围：在没有真机的前提下，把 PICO Space Pro（"swanbox"：高通 SoC、Android 16、GKI 6.12.58-android16-6）上 AP 与字节跳动协处理器 "Vivian"（PCIe 端点）之间的整条软件栈搬进 QEMU。做了四件事：P0 证明原厂 GKI Image 与 13 个原厂 copro 模块能在 QEMU `virt` 上启动、加载、probe；P1 写出 Vivian 端点的设备模型 `vivian-ep`（寄存器、邮箱 IPC、资源表 / virtio、LiteRPC 名字服务、追踪服务、LiteQueue）；P2 写出替代原厂模块的洁净室主线风格驱动 B1–B5；P3 用同一个设备模型、同一组用户态场景做差分测试——(a) 原厂内核 + 原厂模块（参考）、(b) 主线 6.12.58-stageb + 我们的驱动、(c) 原厂内核 + 我们的驱动（ACK 路线构建）——比较用户态可见结果与规范化后的设备级 transcript，直到相同或每条差异都有依据。全部验证靠静态分析、Docker 与 QEMU（TCG）；从未接触真机，从未刷机。

标记：【确认】= 有运行日志（路径在同一行）；【推断】= 判断。路径相对本目录（`S` = `WORK/stageb-qemu`）。本文是 finalize 阶段（2026-12-11）的总结，已按其后的 O-1 跟进（`docs/p3-fixes.md` §6）与 O-2 关闭（§7，key: o2-close）更新到当前状态；各阶段的细节在 `docs/`（§10 文档地图）。

---

## 1. 状态

最后一次一键复现：`./run-all.sh`（不加 `--force`；2026-12-11 11:18–11:25Z，o2-close 阶段，模型二进制 `dbf349d4…`），16 个默认步骤（含 summary）**全部通过**：输入没变的镜像、内核、驱动、DTB、P0 按输入戳判为 UP-TO-DATE；用户态（abi-tests 改了）、tests（比较工具改了）、run-a / run-b / run-c（payload 快照变了）、compare 实际执行；7 分 2 秒【确认】`logs/final-run-all.log`（末尾是这次的总表）。run-a / b / c 的运行目录与本阶段先用组件脚本复跑的结果逐字节相同（a 164/164、b 170/170、c 190/190 个文件）【确认】`logs/final-{a,b,c}-reproduction.log`。可选步骤随后单独跑（`./run-all.sh --only b-debug,faults,summary --log final-run-all-b-debug`，结果见 §4.4、§4.5）【确认】`logs/final-run-all-b-debug.log`。当前总表 `logs/final-summary.log`（含可选步骤；其中 "run time" 行是可选步骤那次调用的耗时）。finalize 阶段的一键复现（`--force`，10 分 50 秒）及其总表存为 `logs/final-run-all.2026-12-11T0856Z.log`、`logs/final-summary.2026-12-11T0956Z.log`，其后的幂等运行 `logs/final-run-all-idempotent.log`。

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
| P3 故障 / 生命周期测试 | PASS：开机 IPC stall 8/8 恢复、ipcstall 29/29、apmap 19/19、devorder 4/4 ×3、lr16obs（a 的 2 个 FAIL 是原厂行为） | `logs/p3-fix-tests-summary.log`、`docs/p3-fixes.md` §3.3；o2-close 的 faults 步骤 19 个运行复跑结果相同 `logs/final-faults-summary.log` |

开放项（全部写明原因，见 §6–§8）：**O-1 已关闭**（测试侧竞争，abi-tests 已修，`docs/p3-fixes.md` §6；同类的 lq01 潜在竞争也已关，§7.3）；**O-2 按规则关闭**（`docs/p3-fixes.md` §7：通知批处理计数不属可观测契约，P3 比较对 N12 批处理类用容差 max(1, 5 %)、两侧非 0，差值作信息列出，R-6 精确允许被取代；已知盲点：差 1 个批处理通知查不出，见 §6）。剩余：A5（洁净室边界：已决定保留代码并写明边界，上游前需重写 B3/B4/B5，见 §5）；PM / 挂起不在 P3 范围；-smp 2 调试周期未跑；原厂内核无调试变体；coccinelle 未跑；B1 全局 CMA 回退在原厂内核上未测。

另：o2-check 发现一个**早于 O-2 的潜在缺口**（不影响当前 27/27）：`tdiff-allow.txt` 的 count 项按位置（side=a 指第一个记录）而不是按配置对生效，`compare.sh` 只把 `--pair` 传给用户态允许清单、没传给 tdiff；因此在 b-c 比较里，D6/R-4 那几条 side=a 的计数项理论上会放过 c 少一次 tx-ack MSI 22 或 (4,2) ipc-ack。真实 b-c 矩阵 9 个比较一条都没用到。修法：count 项按配置对限定，或 b-c 不用允许清单（`logs/p3-o2-check-mutations.log`）。

---

## 2. 怎么运行

### 2.1 前提
- macOS 或 Linux 主机，`bash`（3.2 可用）、`python3`、Docker（Docker VM ≥ 4 核 / 6 GiB；本项目在 10 核 / 7.75 GiB 的共享 VM 上跑，构建 `-j4`、QEMU `-smp 1`）。工具镜像 `psl-stageb-base:1` 缺失时由 `docker/Dockerfile.base` 构建（Debian trixie、clang-19、gcc-14）。
- 原厂固件提取物（只在构建 / 运行时按路径引用，`env.sh` 可改）：
  - `PSL_BOOT_DIR=WORK/6.3.1-b19307/boot`（`boot/kernel` = 原厂 GKI Image）
  - `PSL_FS_DIR=/Volumes/psl-casefs/6.3.1-b19307/fs`（`vendor_dlkm`、`system_dlkm`、`vendor/lib64`、`system_ext/lib64`；大小写敏感卷）
  - `PSL_APEX_DIR=/Volumes/psl-casefs/6.3.1-b19307/apex/com.android.runtime`（bionic libc / linker，只在构建 bionic 程序时用）
  - `PSL_KERNEL_TARBALL=WORK/stageA/cache/kernel/linux-6.12.58.tar.xz`（+ `.tar.sign`）
- 缓存（缺失时下载并校验）：`cache/qemu/qemu-11.1.4.tar.xz`（固定 SHA-256 + OpenPGP 签名）、`cache/ack/android16-6.12.58_r00.tar.gz`（按 git tree id 校验）。
- 磁盘：空闲 ≥ 10 GiB（`run-all.sh` 检查）；完整从零构建约需 docker volume 3.3 GB + 工具镜像 1.8 GB + `out/` 0.6 GB。
- 时间：所有产物已存在时 `./run-all.sh --force` 约 11 分钟（finalize 实测 10 分 50 秒）、不加 `--force` 且输入没变约 1 分钟（payload 变了要重跑三种配置时约 7 分钟，o2-close 实测 7 分 2 秒）；从零开始另加 QEMU 构建约 3 分钟、两个内核各 4–9 分钟（`docs/p2-kernel-build.md`）、ACK 下载与准备约 10–20 分钟【推断，视网络】。

### 2.2 一条命令
```
./run-all.sh                 # 幂等：输入没变的步骤显示 UP-TO-DATE 并跳过
./run-all.sh --force         # 忽略 run-all 自己的跳过判断（内核 / QEMU / ACK 仍按各自脚本的输入戳跳过）
./run-all.sh --list          # 步骤表与上次结果
./run-all.sh --only run-b    # 只跑某些步骤（逗号分隔）；--from STEP 从某步继续
./run-all.sh --with-debug --with-faults   # 另跑可选步骤：b 调试内核（约 45 分钟）、故障测试（约 1 分钟）
./run-all.sh --rebuild-payload            # 从构建产物重组冻结的 P3 payload 快照（默认只按清单校验；启动文件逐字节相同时保留原清单）
./run-all.sh --log NAME                   # 控制台日志改为 logs/NAME.log
```
遇到失败即停，打印该步日志路径与末 25 行，并提示 `--from <步骤>` 续跑。控制台 → `logs/final-run-all.log`（部分运行 → `final-run-all-partial.log`）；每步 `logs/final-<步骤>.log`；总表 `logs/final-summary.log`（每步 PASS/FAIL/UP-TO-DATE、耗时、日志、P3 矩阵、确定性、复现核对、总时间、磁盘）。运行器自己的状态在 `out/run-all/`（时间戳 / 输入指纹、步骤状态、运行目录指纹）。

### 2.3 步骤与对应的组件脚本（`run-all.sh` 只调用这些脚本）

| 步骤 | 组件脚本 | 产物 / 日志 |
|---|---|---|
| image | `env.sh ensure_base_image`（`docker/Dockerfile.base`） | `psl-stageb-base:1` |
| inputs | 检查原厂提取物、tarball、docker、磁盘 | `logs/final-inputs.log` |
| qemu | `qemu/fetch-qemu.sh`、`qemu/build-qemu.sh`、`qemu/test/p3/model-version.sh --check` | volume `psl-stageb-qemu`；`logs/final-qemu-build.log` |
| kernel | `kernel/build-kernel.sh base`、`… debug` | `out/kernel/{base,debug}/Image` |
| ack | `stock/modbuild/setup-ack.sh`、`stock/stubs/build-stubs.sh` | volume `psl-stageb-ack`、`out/modbuild/`、`out/modbuild/stubs/` |
| drivers | `drivers/build.sh mainline`、`DEBUG=1 drivers/build.sh mainline`、`drivers/build.sh stock` | `out/drivers/{mainline,mainline-debug,stock}/`、`modules.list` ×3 |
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

当前（o2-close 结束时，2026-12-11 12:06Z；finalize 清理后是 S 976 MB、out 454 MB，之后 o1-fix / o1-check / o2-close 的诊断与证据加了约 90 MB：out +75 MB、logs +17 MB）：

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

组件说明：`stock/bringup/README.md`（运行器）、`userspace/README.md`、`userspace/bionic/README.md`、`difftest/native/README.md`、`drivers/*/README.md`；阶段报告（JSON）：`out/p0-reports/`、`out/p1-reports/`、`out/p3-reports/`。

### finalize 阶段对文档的一致性修改（只加注，不改原意）
- `device-spec.md` §16：`lq-reply-len` 行注明 > 28 字节不可达（F2）；`link-up` 段注明 clean-room 栈 unbind/bind 也能恢复（F3）；§14.3 N12 注明修复阶段起计数也比较。
- `transcript-v2.md` §4：注明 N5 / N7 / N12 / N13 / U1–U5 的现行规则在 `p3-fixes.md` §1.3；§6 注明允许清单现有 6 项。
- `p0-feasibility.md` §0 第 4 条与 §8 标题：注明 P3 运行器已实现。
- `open-questions.md` 末节：注明仿真内各项在 P1–P3 后的状态（第 9 条挂起未回答）。
- `p3-reference.md` §1、`p2-bringup.md` §8：注明 volume `psl-stageb-qemu-p1ref` 已在 finalize 删除。

### o2-close 阶段对文档的修改（2026-12-11）
- `p3-fixes.md`：§7 新增；§0 "新开放项"、§1.3 N12、§4 第 5 条加指向 §7 的注（原文保留）。
- `p3-diff.md` §F：判定条件加 N12 规则；矩阵脚注 ³（27/27）；§F.3 R-6 处置改为批处理容差、新增 R-7；§F.4 调试内核、§F.5 payload、§F.6 第 4 条更新。
- `transcript-v2.md` §6、§7：允许清单 4 项、compare.sh 的批处理容差与 `--exact-counts`。
