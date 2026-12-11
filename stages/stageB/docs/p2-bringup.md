# P3 配置 (b) bring-up：主线 6.12.58-stageb + clean-room 驱动（key: bringup-b）

状态：2026-12-11（02:13–04:40Z）。对象：`drivers/**`（B1–B5 + 构建脚本）在主线 base / debug 内核上对设备模型 vivian-ep 的整栈运行。
标记：【确认】= 本任务运行过，证据在 `logs/p3-bringup-b-*.log` 与 `out/p3/b/<名字>/`；【推断】= 判断。
QEMU：
- **最终运行**在 ref-a 冻结的 P3 模型上：默认 volume `psl-stageb-qemu`，二进制 `2de87fcfb78d83cc`（`qemu/MODEL_VERSION`，`qemu/test/p3/model-version.sh --check` 通过【确认】`logs/p3-bringup-b-model-check.log`），与 `out/p3/a/` 的参考运行同一二进制、同一 payload 快照（`--payload-root out/p3/a/payload`）。
- 开发期运行在本任务开始时冻结的克隆 `psl-stageb-qemu-b`（P1 二进制 `5bb95c703652c489`）上；结果归档在 `out/p3/b/p1model/`、日志 `logs/p3-bringup-b-p1model-*.log`。两个模型对 b 的差别只有 ref-a 的新增（`lsha=`、新钩子、`ipc-stall` 恢复，`docs/p3-reference.md` §2），P3 场景不用钩子。
设备模型未改动。

---

## 0. 结论

| 项 | 结果 |
|---|---|
| 驱动源码 | **配置 b 上没有发现需要修改的驱动缺陷**：整栈、ABI（含原厂上不安全的陷阱用例）、三种用户态变体的 15 步场景、copro-cli（含位姿）、模块卸载 / 重载、换序加载、PCI unbind/bind、remove/rescan 全部通过；驱动 `.c` 一行未改【确认】§3 |
| 构建脚本 | `drivers/build.sh` 修了 P1 合入时发现的问题（过期 CRC、没有 modules.list、test/ 被暂存），并改为先构建、CRC 自检、再原子发布【确认】§1 |
| 与 (a) 比较（同一模型 `2de87fcf`、同一 payload） | `difftest/compare.sh --pair a-b out/p3/a/<名字> out/p3/b/<名字>`：**scenario-static、scenario-dl、scenario-vendor、scenario-static-topo2 四个 PASS**（stdout、退出码、规范化 strace 270/270/269/270 行、语义 transcript 13 流全部相同）；abi、cli 的差异全部可解释（§4.5、§4.6）：abi 只差 2 个陷阱用例（设计上只在自写栈跑）+ 关机拆除流量（abi 无 `__END__`），去掉陷阱（`abi-notraps`）后 ABI 结果逐行相同；cli 只差位姿时间戳的常数偏移 1.4029 s【确认】`logs/p3-bringup-b-cmp-a-b-*.log` |
| 关键结果：原厂 bionic 库 | 原厂 `literpc.so` / `lite_queue.so` 在**我们的内核 + 驱动**上跑完 15 步：stdout = `vendor.out`，与 (a) 的 stdout、strace（269 行）、语义 transcript 全部相同【确认】`logs/p3-bringup-b-cmp-a-b-scenario-vendor.log` |
| 确定性 | 6 个参考名 × 2 次：12/12 PASS，6/6 两次逐字节相同（串口正文、原始 transcript、全部结果文件）【确认】`logs/p3-bringup-b-final.log` |
| debug 内核 | 冻结模型上全部场景变体、cli、abi、生命周期（重载 ×3 / 换序 / 部分重载 / unbind-bind ×3 + 持有文件 / remove-rescan ×3）：**KASAN / UBSAN / lockdep / DEBUG_OBJECTS / DMA-API / WARNING / BUG 报告 0，kmemleak 0 个未引用对象，`dma-api/error_count` 0，`debug_locks` 1**；stdout、strace、语义 transcript、ABI 结果与 base 相同；唯一未过项是 lr19 在 debug 内核上超过测试自己的 180 s 用例闹钟（§4.1）【确认】§3.3 |
| 测试侧发现 | abi lr19 受 RLIMIT_NOFILE=1024 限制不可能通过（`ulimit -n 4096` 后在 b 上通过，debug 上另需更长用例时限）；userspace 的 cli payload 用 `pose 3 --no-start` 测不到位姿（ref-a 的 cli-ref 已改为 `pose 50`）；abi-tests 不发 `__END__`；B3 单独重载要等下一个链路周期的 0xa55（与原厂设计、device-spec §8.4/§8.5 一致）§4 |

---

## 1. 构建脚本修正（`drivers/build.sh`、`drivers/tools/check-crc.py`）

| # | 问题（P1 合入发现） | 根因 | 修正 | 证据 |
|---|---|---|---|---|
| 1 | `out/drivers` 里 12 个 .ko 的 `psl_vivian_*` modversion CRC 过期，整套无法加载 | 只重编 B1 时下游没跟着重编（`drivers/build.sh <target> <module>` 只编点名的模块） | 点名模块时自动扩展为"最早点名的模块 + 顺序表里它之后的全部模块"（顺序表即依赖拓扑序）；构建结束对整套做 CRC 自检：`check-crc.py` 读每个 .ko 的 `__versions`（`{u64 crc; char name[56]}`），对照链上全部 `Module.symvers`（原厂目标另加 copro_pcie 片段），任一不一致 → FAIL、不发布 | `logs/p3-bringup-b-build-{mainline,mainline-debug,stock}.log`：`CRC-CHECK: PASS 8 module(s)`；篡改一个 CRC 的自测 `MISMATCH`、rc=1【确认】`logs/p3-bringup-b-crc-selftest.log`；`drivers/build.sh mainline psl_literpc` 实际编 `psl_literpc` + `psl_litequeue`，产物与之前逐字节相同（可复现）【确认】`logs/p3-bringup-b-build-dependants.log` |
| 2 | 失败或中途的构建会覆盖已发布的模块 | 直接构建进 `out/drivers/<target>/<m>` | 先构建进 `out/drivers/.build/<target>/`，全部成功且 CRC 自检通过后逐模块 `mv` 发布；失败时已发布的整套不变 | 故意制造警告（`-- KCFLAGS=-Wpsl-bogus-option`，WERROR）：`DRIVERS-BUILD: FAIL (published set unchanged …)`，已发布 `psl_litequeue.ko` 前后都是 `f922e3f4…`【确认】`logs/p3-bringup-b-build-failtest.log` |
| 3 | 没有 `modules.list`：`run-mainline.sh` 只加载 `rpmsg_ns`，`run-native.sh --config c` 拒绝运行 | 无人生成 | 每次成功构建后生成（build-initramfs `-m` 格式，容器路径）：`out/drivers/mainline/base/modules.list`、`out/drivers/mainline/debug/modules.list`（各 9 行：本变体 `rpmsg_ns` + `psl_virtio_rpmsg_bus` + B1/B2a/B2b/B3/B4/B5 + `psl_vivian_testctl`）、`out/drivers/stock/modules.list`（9 行：签名 `rpmsg_ns`/`virtio_rpmsg_bus` + 7 个 clean-room；不含原厂栈用的 `psl_copro_testctl`） | `wrote … (9 modules)`【确认】 |
| 4 | 暂存树带模块的 `test/`、`README.md` | `cp -a $m/.` | 暂存后删除 `test/`、`README.md`（`patches/` 照旧应用后删除） | `out/drivers/.stage/*/<m>/` 只剩源码、`include/`、`psl_compat.h`、`psl_target.mk`【确认】 |

三个目标全量重编：主线 base / debug 各 7 次构建（8 个 .ko），`W=1 C=1`、`WERROR=1`、`KMI_STRICT=1`（VRB 例外，按设计），0 警告；原厂 7 次构建，`check_ko.py` 7× `RESULT: OK (0 failures)`【确认】。

---

## 2. 运行方式（本任务新增，`drivers/test/p3/`）

- `run-b.sh [--variant base|debug] [--rep N] [--payload-root DIR] [--qemu-volume V] NAME`：一次启动 = 一个自包含运行目录 `out/p3/b/<NAME>[-debug]/`（rep 2 在其下 `rerun/`，与 `out/p3/a` 相同）。固定确定性配方（`run-mainline.sh --icount`：`-icount shift=0,sleep=off -smp 1 -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm`、`norandmaps`、`SOURCE_DATE_EPOCH` 固定的 initramfs）+ `cma=64M`（QEMU 内建 DT 无 memory-region，AP LiteQueue 实例要 16 MiB CMA）。`psl.ut.*` 参数与 (a) 的 `run.args` 相同（ENV 段的 `cmdline_ut` 因此相同）。
  - NAME（与 (a) 相同）：`scenario-static`、`scenario-dl`（别名 `scenario-dlopen`）、`scenario-vendor`、`scenario-static-topo2`、`abi`、`cli`（payload 根里有 `cli-ref` 时用它：`psl.ut.cli_timeout=60`、`pose-producer=on`）。b 专用：`abi-notraps`（`--no-traps`，与 (a) 同一用例集）、`abi-full`（`--disruptive --exhaustive`）、`abi-lr19`（`ulimit -n 4096` + `--timeout 1800` 单跑 lr19，后接 kmemleak / DMA-API / lockdep 报告）、`stack`（生命周期 payload，§3.2）、`cli-pose`（带 START 的 `copro-cli pose 3`）。
  - 输入快照：payload 启动前复制；模块按内容寻址放 `out/p3/b/.ko/<sha256>/`（initramfs 报告会打印模块源路径，同一构建的重复运行由此得到逐字节相同的 initramfs）；`inputs.txt` 记内核、每个模块、每个 payload 文件的 sha256。
  - 运行目录：`serial.log`、`<NAME>.transcript`、`ut-results.py extract` 的全部文件（`summary.txt`、`driver.out`、`strace.norm`、`abi.results`、`cli.txt`、`env.txt`…）、`modules.list`、`inputs.txt`、`kernel.txt`（内核问题行扫描：WARNING / BUG / KASAN / UBSAN / lockdep / DMA-API / kmemleak / Oops / refcount / list 损坏 / psl_* 错误）。布局可直接给 `difftest/compare.sh`。
  - `--extract-only`：不启动，按已有 `logs/<名字>.log` 重做后处理。脚本整体包在函数里：运行中改脚本不影响在跑的实例（早期两次因此丢了后处理，已补齐）。
- `final-b.sh [--qemu-volume V] [--payload-root DIR] [NAME…]`：6 个参考名各跑两次（并行），逐名写 `determinism.txt`，汇总 `logs/p3-bringup-b-final.log`。
- `summary-b.sh`：每个运行目录一行 + 比较结论，写 `logs/p3-bringup-b-summary.log`。
- 不用 `difftest/native/run-native.sh`：它把工作目录与结果写进 `out/userspace/`（不归本任务），且 b 不加 `cma=64M`；本任务直接调 `stock/bringup/run-mainline.sh`，payload 相同。

---

## 3. 测试矩阵与结果

### 3.1 主线 base 内核，最终运行（冻结模型 `2de87fcf`，payload = `out/p3/a/payload`）【确认】`logs/p3-bringup-b-final.log`、`logs/p3-bringup-b-cmp-a-b-<名字>.log`

| 运行 | 结果 | 两次运行 | 与 (a) `compare.sh --pair a-b` |
|---|---|---|---|
| scenario-static | rc 0，stdout = `vendor.out`（diff exit 0），step 15 控制 0 失败、挂起子步 SKIP，`echo __END__` 回 `__END__`；strace.norm 270 行；transcript 646 行、0 X | 逐字节相同 | **PASS**（stdout、rc、strace、transcript 13 流相同；a 独有 `regs.mbx` 8 条只作信息） |
| scenario-dl | 同上（driver-native-dl + libpicocopro.so） | 相同 | **PASS** |
| scenario-vendor | 原厂 bionic `literpc.so` / `lite_queue.so` + `driver-native-bionic`：rc 0，stdout = `vendor.out`；strace.norm 269 行 | 相同 | **PASS** |
| scenario-static-topo2 | 拓扑 2（根端口 + 交换机，04:00.0）：stdout、strace.norm 与拓扑 0 相同 | 相同 | **PASS** |
| abi | 39 项：35 ok / 0 not ok / 4 skip（lr16 需 `--disruptive`、lr19 需 `--exhaustive`、lr17/lq19 内核导出不可观察）。陷阱 lr15（28 字节无 NUL / 29 字节名字查询）、lq20 通过、无崩溃 | 相同 | FAIL：只差 lr15、lq20（a 上 SKIP）与关机拆除流量，§4.5 |
| cli（cli-ref） | `domains` → A55 `literpc_ctrl0`；`lookup brpc_tracking_svr` 0x406；首次 `lq-info SlamDataQueue` EPERM（队列在 createDataChannel 前不存在）；`pose 50` 50 行（conf 3 st 1）；之后 `e_sz=400 e_cnt=16 wr_idx=5`；`__END__` 回复正确 | 相同 | FAIL：只差位姿 `ts=` 的常数偏移，§4.6；transcript 11 流 IDENTICAL |
| abi-notraps（附加） | 33 ok / 0 not ok / 6 skip，**`abi.results` 与 (a) 逐行相同** | — | transcript 只差关机拆除（§4.5） |

里程碑（`out/p3/b/scenario-static/scenario-static.transcript`）【确认】：`iatu-ready n=9` → `hs state=req → ringinfo base=ap:ipcbuf size=0xc000 n=0xfe esz=0x20 → resp → done why=ack → ready` → LQ `ap-instance … reply=0x10000021` → `a55 state=sent/consumed path=irq` → `vdev-status 0→0→1→3`、`vq-setup q=0`、`q=1`（num 0x200、align 0x10）、`vdev-status 3→7`、`vdev-ready bufs=ap:rpmsgbuf len=0x80000`；0 X 行。客体侧（`stack` 日志 `showstate`）：`/sys/bus/rpmsg/devices` = 4 个资源表通道（`rpmsg-tty-channel` 1025/1026、`brpc_server` 1027/1028、`brpc_client` 1029/1030、`rpmsg_chrdev:A55` 1031/1032）+ `virtio0.rpmsg_ctrl.0.0`；`/dev/literpc_ctrl0`（`device/name` = `rpmsg_chrdev:A55`）、`literpc0` = `svr-FIXED_ADDR_0`；`/dev/lq`、状态页 `0,1,0,0`、AP 实例 `ap_dma=0xb9b00000`、16 MiB、`cmd_attempts=1`。

### 3.2 b 专用运行（base，冻结模型）

| 运行 | 内容 | 结果【确认】 | 日志 |
|---|---|---|---|
| stack | 生命周期 payload `drivers/test/p3/payloads/stack/run.sh`（下列 8 步） | **114/114 PASS**；第 7 步 abi 39/39 ok（含 lr16、lr19：`1024 endpoints opened before exhaustion`、陷阱 lr15/lq20） | `logs/p3-bringup-b-stack.log` |
| abi-full | `--disruptive --exhaustive` | 36 ok / 1 not ok / 2 skip：**lr16（PCI remove/rescan 后全部 literpc* 消失、literpc0 重新是名字服务）ok**；lr19 not ok（`1019 endpoints opened`，RLIMIT_NOFILE，§4.1） | `logs/p3-bringup-b-abi-full.log` |
| abi-lr19 | lr19 单跑，`ulimit -n 4096` | ok：`lr19 1024 endpoints opened before exhaustion` → -ENOMEM | `logs/p3-bringup-b-abi-lr19.log` |
| cli-pose | `copro-cli pose 3`（带 createDataChannel + START），`pose-producer=on` | `start: ok`，3 条位姿 `conf=3 st=1`，`lq-info SlamDataQueue` e_sz 400 / e_cnt 16：COPRO 队列的 BAR 映射在活的生产者下可读 | `logs/p3-bringup-b-cli-pose.log` |

P1 模型上的同名运行（`out/p3/b/p1model/`）结果相同：stack 114/114，abi-full 36/1/2，abi-lr19 ok，cli-pose 3 条位姿【确认】`logs/p3-bringup-b-p1model-*.log`。

`stack` 的步骤（每次重载 / 重绑后都跑功能检查 fcheck：5 个 rpmsg 设备、`literpc_ctrl0`/`literpc0`、`/dev/lq` online 且有 AP 实例、`copro-cli lookup brpc_tracking_svr`、`track-cmd 0x0b` 往返、`lq-info TestQueue`）：
1. 整栈起来后跑一次 15 步场景（stdout = `vendor.out`）。
2. 9 个模块全部 rmmod（栈消失、端点无驱动）→ 按序 kmodload，×3。
3. 另一种加载顺序：B1、literpc、testctl、mbox、liteipc、litequeue、virtio、`rpmsg_ns`、VRB 最后（VRB 前 0 个 rpmsg 设备；之后经总线通知建通道）。
4. 部分重载：`psl_literpc`；`psl_litequeue`+testctl；VRB；`psl_vivian_virtio`（等下一个链路周期，§4.3）；`psl_vivian_mbox` + 依赖者（新链路周期、重新握手）。
5. PCI driver unbind / bind ×3；再一次带着打开的 `/dev/lq`、`/dev/literpc_ctrl0` unbind：栈消失，持有期间 `rmmod psl_litequeue` / `psl_literpc` 被拒，rebind 后功能正常。
6. PCI remove / rescan ×3。
7. 以上全部之后：`ulimit -n 4096; abi-tests --disruptive --exhaustive`。
8. debug 内核：kmemleak scan ×2、`dma-api/error_count`、`/proc/lockdep_stats` 的 `debug_locks`、内核日志扫描。

### 3.3 主线 debug 内核（generic KASAN、KFENCE、PROVE_LOCKING、DEBUG_KMEMLEAK、DMA_API_DEBUG、UBSAN、DEBUG_OBJECTS、DEBUG_LIST、DEBUG_ATOMIC_SLEEP）

冻结模型 `2de87fcf` 上（`out/p3/b/<名字>-debug/`，日志 `logs/p3-bringup-b-<名字>-debug.log`）【确认】：

| 运行 | 结果 | 墙钟 |
|---|---|---|
| scenario-static (debug) | rc 0，stdout = `vendor.out`；strace.norm 与 base 逐字节相同；语义 transcript 与 base IDENTICAL；内核问题行 0 | 254 s |
| scenario-dl (debug) | 同上 | 233 s |
| scenario-vendor (debug) | 原厂 bionic 库：同上 | 310 s |
| cli (debug) | `cli.txt` 屏蔽 `ts=` 后与 base 相同；transcript 与 base IDENTICAL；问题行 0 | 213 s |
| abi (debug) | 35 ok / 0 not ok / 4 skip，`abi.results` 与 base 逐行相同（陷阱 lr15、lq20 在 KASAN 下不崩溃）；问题行只有 lr08 的 `idr_alloc failed: -28`（§4.4） | 223 s |
| stack (debug) | **116/117**：15 步场景、全部重载 ×3、换序加载、部分重载、unbind/bind ×3 + 持有文件、remove/rescan ×3，每次之后功能检查全部通过；**kmemleak 0 个未引用对象、`dma-api/error_count` 0、`debug_locks` 1、内核日志 0 问题行**（WARNING / BUG / KASAN / UBSAN / lockdep / DMA-API / ODEBUG / refcount / list 损坏）；唯一失败 = 第 7 步 abi 的 lr19 `case did not finish within 180 s`（§4.1），其余 38 例 ok（含 lr16、陷阱） | 1473 s |

P1 模型 `5bb95c70` 上（开发期，`out/p3/b/p1model/*-debug`，日志 `logs/p3-bringup-b-p1model-*-debug.log`）结果相同：scenario-static / dlopen / vendor、cli、cli-pose 全部 PASS、问题行 0；abi-full 36/1/2（lr19 180 s 闹钟）；stack 116/117（同一 lr19）、kmemleak 0、DMA-API 0、`debug_locks` 1【确认】。

| 运行 | 结果 |
|---|---|
| abi-lr19 (debug，P1 模型) | **未完成，本任务手动停止**：`--timeout 1800`（lr19 是 exhaustive 用例，闹钟 3 × 1800 = 5400 s 客体时间）；`-icount shift=0` 下客体时钟按"1 指令 = 1 ns"走，KASAN + TCG 执行远慢于 10⁹ 指令 / s，客体 5400 s 对应数小时墙钟。墙钟 6166 s 时 lr19 仍在建端点（无 `psl-init: done`、无报告）；停止的是本任务自己的容器 `psl-stageb-br-mainline-37010`【确认】`logs/p3-bringup-b-p1model-abi-lr19-debug.log`。lr19 的驱动路径（地址池分配 / 回收、端点设备增删）在 base 上通过；debug 上同一路径的 KASAN / kmemleak 覆盖来自 lr03–lr10、lr16 与 stack 第 7 步（lr19 子进程被 180 s 闹钟杀掉时它打开的大量端点经 close 路径归还地址，之后 kmemleak 0、无 KASAN 报告）【确认 stack-debug 结果 / 推断 覆盖范围】 |

---

## 4. 剩余差异与说明

### 4.1 abi lr19（测试缺陷，归 userspace）【确认】
`--exhaustive` 下 lr19 在第 1019 个端点报 `create #1019: No such file or directory`、`open … returned 1022`：abi-tests 的软上限 RLIMIT_NOFILE = 1024，1019 个端点 fd + 0/1/2 + 控制 fd 之后 `opendir`（`lr_ids`）得 EMFILE，被当成 ENOENT；地址池 0x400–0x7ff 有 1024 个地址，不提高上限永远到不了 -ENOMEM（原厂栈同样）。同一二进制在 `ulimit -n 4096` 下：`lr19 1024 endpoints opened before exhaustion`、ok（`abi-lr19`、`stack` 第 7 步）。另外 `lr_ids` 每建一个端点都把控制设备下全部 `literpc*/ept_name` 读一遍（O(n²)，约 50 万次 sysfs 读），debug 内核上超过用例的 180 s（3 × 默认 60 s）闹钟；`--timeout 1800` 也不够：闹钟按客体时间计，icount 下客体时间与执行的指令数成正比（§3.3 abi-lr19 行）。建议 abi-tests 在 lr19 里 `setrlimit(RLIMIT_NOFILE, 2048)`，按 CREATE 之后的最大编号直接定位新设备，或给 `--exhaustive` 更长时限。

### 4.2 userspace cli payload 的位姿项【确认】
`out/userspace/payload/cli` 跑 `copro-cli pose 3 --no-start`：新启动里没人发 createDataChannel，SlamDataQueue 不存在，任何配置都得到 `open SlamDataQueue: Operation not permitted`、rc 0（P1 模型上的 b 运行 `out/p3/b/p1model/cli/cli.txt`）。ref-a 的 `cli-ref`（最终参考）改为 `pose 50`（带 START），b 上 50 条位姿；`cli-pose` 运行同样读到位姿。

### 4.3 `psl_vivian_virtio` 单独重载（与原厂一致的限制，非缺陷）【确认运行 / 推断原厂】
只 rmmod/insmod B3 时，新实例在 (4,0) 上等 0xa55，同一链路周期内设备不再发（device-spec §8.4 每个链路周期发布一次表、§8.5 规则 6），于是没有 rpmsg 设备；`psl_vivian_mbox` 重载（BME 关→开 = 新链路周期）后整栈恢复【确认】`stack` 日志 "partial virtio" / "partial mbox"。原厂 copro_virtio 上线时同步读一次环 2、读不到就等 MSI 11（`p0-dep-copro_virtio.md` §2.1–2.2），同样等不到【推断】；真 Vivian 在 AP 模块重载后是否重发 0xa55 未知（同文"未解决"2）。驱动不做偏离原厂的绕行（例如不等 0xa55 直接读表）。

### 4.4 内核日志
`psl_literpc virtio0.rpmsg_chrdev:A55.1031.1032: idr_alloc failed: -28`：abi lr08 故意制造地址冲突时 rpmsg 总线（`__rpmsg_create_ept`）打印；原厂栈同一用例打印同一行（`logs/p1-userspace-a-abi.log`）【确认】。内核日志文本属允许差异（driver-plan §8 第 3 条）。

### 4.5 abi：陷阱用例与关机拆除【确认】`logs/p3-bringup-b-cmp-a-b-abi.log`、`…-abi-notraps.log`
- `abi.results` 只差 2 行：lr15、lq20 在 (a) 上 `# SKIP panic trap for the stock modules`，在 b 上 ok。这是设计（`p0-feasibility.md` §8：陷阱只在 (b)(c) 跑）。transcript 里对应多出 `hook ns-query-raw` ×3、`lq-reply-len 29`、`ap-queue AbiTrapQ`、第二次 `lq ap-instance`（n=0x7）、`X lq lq-reply-len want=0x1d sent=0x1c why=max-7-ipc-words`（模型一条消息最多 7 字，29 字节回复送不出来，SERVICES 已知；lq20 实际验证的是"不崩溃、重新上线"），rpmsg.v0x410 的 `ape#k` 编号随之后移。
- `abi-notraps`（`--no-traps`）：`abi.results` 与 (a) **逐行相同**；transcript 12 个流里 9 个相同，只剩 `hs`/`lq`/`pci` 末尾的关机拆除：原厂 copro_pci 的 `.shutdown` 走完整 remove（`msi-cfg en=0`、`link state=down`、`hs state=idle why=link`、`lq ap-instance-drop why=link`、`pci-cmd bme=0`），B1 没有 `.shutdown`（drv-ipc 的设计选择）。driver-plan §8 第 3 条把关机拆除列为允许差异（N17 截断之后）；abi-tests 不发 `echo __END__`，所以没被截断。补救归测试侧（abi payload 末尾发 `__END__`，或比较 abi 时 `--no-transcript`），不改驱动【推断】。

### 4.6 cli：位姿时间戳【确认】`logs/p3-bringup-b-cmp-a-b-cli.log`
`cli.txt` 把 `ts=<数>` 换成 `ts=T` 后与 (a) 逐字节相同；50 个时间戳在 a、b 之间是常数偏移 1 402 870 682 ns，间隔都是 10 ms，位姿值逐条相同。原因：`ts` = V 时钟（QEMU 虚拟时钟 + 偏移），START 的时刻取决于各自内核的启动耗时（主线更快）。transcript 11 流 IDENTICAL。属时序值，不是驱动行为差异。

### 4.7 `/dev/lq` 出现时刻（跨流顺序，非比较项）【确认】
ENV 段 `devnodes=`：(a) payload 开始时已有 `lq`，b 没有（随后出现，程序都会等）。原因：原厂 copro_litequeue 在握手前用寄存器模式发 0x22231308，clean-room `psl_liteipc` 的域 2 发送等握手完成后走内存模式（B2b 门控，p1-merge §4.2），所以 LQ 上线晚约一个握手。lq 流本身的记录相同；N8 不比较跨流顺序。

### 4.8 未覆盖
- PM / 挂起（编排者决定不在 P3 范围；step 15 挂起子步三种配置都 SKIP）。
- 非 icount、`-smp 2`（P3 参考用确定性配方；ref-a 的 14.3 验收在原厂内核上做）。
- `psl_litequeue` 在 AP 实例命令重试途中被移除（drv-lq 开放问题）：模型第一次就回复，触发不到。
- 配置 c（原厂内核 + 本驱动）不在本任务范围；`out/drivers/stock/modules.list` 已生成供其使用。

---

## 5. 复现

```
source env.sh                                   # bash
drivers/build.sh mainline; DEBUG=1 drivers/build.sh mainline; drivers/build.sh stock
qemu/test/p3/model-version.sh --check           # 冻结模型 2de87fcf 在 psl-stageb-qemu 上
drivers/test/p3/final-b.sh --qemu-volume psl-stageb-qemu --payload-root out/p3/a/payload   # 6 × 2 + 确定性
for n in scenario-static scenario-dl scenario-vendor scenario-static-topo2 abi cli; do
  difftest/compare.sh --pair a-b out/p3/a/$n out/p3/b/$n; done
R="drivers/test/p3/run-b.sh --qemu-volume psl-stageb-qemu --payload-root out/p3/a/payload"
$R abi-notraps; $R stack; $R abi-full; $R abi-lr19; $R cli-pose                         # b 专用（base）
$R --variant debug --timeout 7200 stack; $R --variant debug scenario-vendor; …           # debug
drivers/test/p3/summary-b.sh
```

## 6. 磁盘
- `out/p3/b` 17 MB（最终运行 + `p1model/` 7.9 MB + 模块快照 `.ko/` 1 MB；`scenario-vendor*` 的 initramfs 含原厂 bionic 文件，运行后已删，0 个 initramfs 残留）；`out/drivers` 33 MB（三个目标的构建产物，含 `build/` 目标文件）；`logs/p3-bringup-b-*` 67 个文件 7.6 MB。
- docker：本任务的克隆 `psl-stageb-qemu-b`（388 MB，P1 二进制 `5bb95c70`）在最终运行改用冻结模型后已删除；同一 P1 二进制仍由 ref-a 的 `psl-stageb-qemu-p1ref` 保留，`p1model` 运行可在其上复现（`--qemu-volume psl-stageb-qemu-p1ref`）【确认】`logs/p3-bringup-b-cleanup.log`（finalize 注：该 volume 已于 2026-12-11 删除，`logs/final-cleanup.log`；要复现须从 P1 源码快照 `out/p3/a/model-p1ref/` 另建）。没有新建镜像。
- 主机剩余约 35 GiB。

---

## 7. 修复阶段的驱动改动（key: fix，2026-12-11 06:00–08:40Z）

本文 §0–§6 是 bringup-b 阶段（模型 `2de87fcf`、修复前的驱动）的记录。修复阶段改了驱动行为，下面是对 b 的影响；逐条处置与证据见 `docs/p3-fixes.md`，最终矩阵见 `docs/p3-diff.md` §F。

| 改动 | 设备 / 用户可见效果 | 证据 |
|---|---|---|
| B1 remove：子设备 → MSI 关 → BME 关 → 释放子设备交回的 DMA 缓冲 | pci 流与原厂逐条相同（此前 BME 先于 MSI 关，由 mbox 的 quiesce 造成） | `logs/p3-fix-cmp-a-b-abi-disruptive.log` |
| B1 `.shutdown`（MSI 关 + 清消息 + BME 关） | 关机拆除与原厂相同；§4.5 的"关机拆除"差异不再存在 | `logs/p3-fix-cmp-*-nocut.log` |
| B1 DMA 上下文（保留内存挂接活到最后一个缓冲） | 被映射拿住的 LQ AP 缓冲回到原池（c 上实测，b 用全局 CMA 本来就无此问题） | `logs/p3-fix-{b,c}-apmap.log` |
| B2a 握手：ring info 未被取走时继续等 | 开机 IPC stall 的任何相位都能自己完成握手（此前 split-brain，只能 unbind/bind） | `logs/p3-fix-{b,c}-boot-*.log` |
| B5：probe 后第一次上线先注册 `/dev/lq` | §4.7 改变：`/dev/lq` 在 1.38 s 出现，比 `literpc_ctrl0`（2.34 s）早约 1 s；payload 开始时 `devnodes=lq`（与 a 相同） | `out/p3/b/scenario-static/serial.log` |
| B5：AP 缓冲复用、offline 可中止、AP 表读序、COPRO mmap 窗口界、debugfs 改名 `tbl_copro/tbl_ap` | 无用户可见差异（stack 115/115） | `out/p3/b/stack/serial.log` |
| B3：复位被拒时关 BME；VRB 私有结构运行时校验 | 正常路径无变化 | 全部运行 |
| B4：名字服务端点与 ctrl 节点同锁创建 | rescan 后名字服务总是 literpc0 | `logs/p3-fix-b-lr16obs.log` |
| `drivers/build.sh`：`-ffile-prefix-map` | 换输出根重编逐字节相同 | `logs/p3-fix-build-reproduce-sha.log` |

运行器：`drivers/test/p3/run-b.sh` 新增运行名 `abi-disruptive`、`abi-exhaustive`、`scenario-vendor-sysext`；`payloads/stack/run.sh` 的场景检查改为"去掉 step15r 后 = vendor.out"并检查 step15r 读到 2+2 个元素。§3.1 的旧 `out/p3/b/<名字>/` 运行目录已移到 `out/p3/fix/prev-2de87fcf/b/`，当前目录是修复后的运行（`logs/p3-fix-b-final.log`：10 个名字两次逐字节相同）。调试内核结果见 `docs/p3-diff.md` §F.4。
