# P1 合入核对（key: merge）

状态：2026-12-11（02:00–02:30Z）。对象：并行实现阶段结束后的主 overlay `qemu/overlay/hw/misc/vivian/`、`drivers/` 与默认 volume `psl-stageb-qemu`。
标记：【确认】= 本任务运行过，证据在 `logs/p1-merge-*.log`；【推断】= 判断 / 建议。
本任务**没有修改任何源文件**（§7）：合入后无需编译 / 链接修正。

---

## 0. 结论

| 项 | 结果 |
|---|---|
| 拷回核对 | 三层拥有的 34 个文件，`qemu/wip/<layer>/overlay` 与主 overlay **全部逐字节相同**；主 overlay 无多余文件 【确认】§1 |
| QEMU 主构建 | 默认 volume 构建为 no-op；在克隆 volume 上删掉 15 个 vivian 目标文件后从零重编：`--enable-werror` 下 0 警告，产物与默认 volume 的二进制**逐字节相同**（sha256 `5bb95c703652c489`，00:58:46Z 构建）【确认】`logs/p1-merge-qemu-rebuild*.log` |
| rpmsg mock | 主 overlay 换入 `mock/vivian-rpmsg-mock.c` 后能编译链接（`-Werror`）【确认】`logs/p1-merge-mock-build*.log` |
| qtest | 8 次 qtest 运行里 7 次 PASS：iatu 101/101、mbox 125/125、hooks 46/46、virtio 191/191（ring 与 hook 两种 kick 模式）、literpc 167/167、lq 145/145。**ipc 117/123 FAIL**：3 项检查 × 2 轮，测试的期望值还是 SERVICES 为桩时的（§3.2），不是模型缺陷 【确认】 |
| 主机单测 | svc-unit 163/163，tools-selftest 102/102 【确认】 |
| 驱动构建 | 主线 base 7/7、主线 debug 7/7、原厂 7/7；`check_ko` 7/7 `RESULT: OK (0 failures)` 【确认】 |
| 驱动 CRC | 合入前已发布的 `out/drivers/*` **不一致**：12 个 .ko（三个目标各 4 个：virtio / literpc / litequeue / vivian_testctl）里的 `psl_vivian_*` CRC 已过期，加载会报 "disagrees about version of symbol"。原因是 drv-ipc 01:20Z 重编了 B1，下游没跟着重编。按依赖顺序全量重编后 0 处不一致；未改动的 12 个 .ko 重编后逐字节不变（构建可复现）【确认】`logs/p1-merge-drivers-crc-{before,after}.log` |
| 冒烟 a（原厂 + 原厂模块） | 13/13 模块；握手成功；0xa55 走 IRQ 路径；virtio 状态 0→1→3→7；4 条 rpmsg 通道 + rpmsg_ctrl；有 `/dev/literpc_ctrl0`、`/dev/literpc0`、`/dev/lq`；LQ 实例命令第一次就成功；0 X、0 panic、0 `tx_ack timeout` 【确认】 |
| 冒烟 b（主线 + clean-room） | 9/9 模块，所有里程碑与 a 相同；0 X、0 WARNING 【确认】 |
| 冒烟 c（原厂 + clean-room） | 9/9 模块，所有里程碑与 a 相同；0 X 【确认】 |
| 冒烟 b-debug（主线 debug + clean-room） | 9/9 模块，里程碑同 b；0 个 KASAN / lockdep / WARNING 报告；语义 transcript 与 b 完全相同 【确认】 |
| 15 步场景 a/b/c（附加） | 三种配置的 `driver.out` 都与 copro-sim `vendor.out` **逐字节相同**；step 15 控制没有失败；transcript 都是 0 X。`tdiff --semantic` 结果：b = c 完全相同；a 与 b、a 与 c 都只差 `regs.mbx` 一个流（原厂 iATU 清除循环，§5.3）【确认】`logs/p1-merge-scenario.log` |
| 各栈第一个失败点 | 冒烟和单次 15 步场景里，三个栈**都没有失败点**。剩下的差异（§5.3）属于 P3 规范化问题，不是功能问题 【确认】 |
| 清理 | 已不存在实现者的私有 volume `psl-stageb-qemu-*`（各自已删）；本任务两次临时克隆 `psl-stageb-qemu-merge` 都已删除 【确认】`logs/p1-merge-cleanup.log` |

---

## 1. 拷回核对（步骤 1）【确认】

比较 `qemu/wip/<layer>/overlay/hw/misc/vivian/<f>` 与 `qemu/overlay/hw/misc/vivian/<f>`（`cmp`），sha256 取前 8 位：

| 层 | 文件 | 结果 |
|---|---|---|
| CORE | `vivian-{types.h,ep,log,hooks,vspace,dw,mbox,ipc,pm}.{c,h}`、`meson.build`、`Kconfig`（19 个） | 全部相同（ep.c 3ea656d2、ipc.c 809818b6、dw.c 6282e59c …） |
| VIRTIO | `vivian-{rsc,vq,rpmsg}.{c,h}`、`mock/vivian-rpmsg-mock.c`（7 个） | 全部相同（rsc.c d184f1bc、vq.c e58f941a、rpmsg.c abcc55ee，与 dm-virtio 报告一致） |
| SERVICES | `vivian-{literpc,svc-tracking,svc-simctl,lq}.{c,h}`（8 个） | 全部相同 |

主 overlay 共 34 个文件，与 p1-interfaces §1 的模块表一致。模型源码里已没有 `vivian_log_unimpl` / `vivian_hook_stub` / `-ENOSYS` 桩；驱动源码里也没有 `-ENOSYS`。

---

## 2. 构建（步骤 1、2）

### 2.1 QEMU【确认】
- `qemu/build-qemu.sh`（默认 volume）：ninja 报告 no work to do，34 个 overlay 文件，二进制 `5bb95c70…`（00:58:46Z，即 SERVICES 合入后的那次构建）。`logs/p1-merge-qemu-build.log`
- 从零重编：先 `clone psl-stageb-qemu-merge`，删掉 `*hw_misc_vivian*.o`（15 个），再构建。15 个目标文件全部重编，0 个 warning，二进制 sha256 与默认 volume 相同。之后删除该克隆。`logs/p1-merge-qemu-rebuild.log`、`logs/p1-merge-qemu-rebuild-ninja.log`
- mock 检查：把 overlay 复制到临时目录，在 `meson.build` 里把 `vivian-rpmsg.c` 换成 `mock/vivian-rpmsg-mock.c`，在新克隆上构建：通过，之后删除克隆。`logs/p1-merge-mock-build.log`

### 2.2 驱动【确认】
| 目标 | 命令 | 结果 | 日志 |
|---|---|---|---|
| 主线 base | `drivers/build.sh mainline` | 7/7（W=1 C=1、WERROR、KMI_STRICT=1；VRB 为 KMI_STRICT=0，按设计报告 `rpmsg_ns_register_device(protected)`），0 warning 行 | `logs/p1-merge-drivers-mainline.log` |
| 主线 debug | `DEBUG=1 drivers/build.sh mainline` | 7/7 | `logs/p1-merge-drivers-mainline-debug.log` |
| 原厂 | `drivers/build.sh stock` | 7/7，`check_ko` 7× `RESULT: OK (0 failures)`（含 testctl 的原厂 CRC / kCFI） | `logs/p1-merge-drivers-stock.log` |

CRC 一致性：重编前后各用 `modprobe --dump-modversions` 把每个 .ko 导入的 `psl_*` 符号 CRC 与 B1/B2a/B2b 的 `Module.symvers` 对照。
- 重编前有 12 个 .ko 不一致。不一致的符号有 `psl_vivian_from_dev`、`dma_dev`、`get_provider`、`pdev`。时间（.ko 修改时间）：B1/B2a/B2b 是 01:20Z 编的，B3/B4/B5 是 00:51–01:01Z 编的【确认】。原因【推断】：MODVERSIONS 的 CRC 由导出函数原型及其可见类型算出，drv-ipc 最后一次改 B1 时这些类型变了。
- 重编后 0 处不一致。
- 重编后有变化的恰好是这 12 个 .ko，其余 12 个逐字节不变。
【推断】drv-virtio / drv-lq 报告里的实栈证据是在这次 B1 重编**之前**跑的；01:20Z 之后、本次重编之前，`out/drivers` 里的组合无法整体加载。

---

## 3. 测试矩阵（步骤 1）

### 3.1 结果【确认】
| 测试 | 本次（主 volume 合入后） | 实现者报告 | 日志 |
|---|---|---|---|
| `qtest-vivian-iatu.py` | 101/101 PASS | 101/101 | `logs/p1-merge-qtest-iatu.log` |
| `qtest-vivian-mbox.py` | 125/125 PASS | 125/125 | `…-qtest-mbox.log` |
| `qtest-vivian-ipc.py` | **117/123 FAIL** | 123/123（SERVICES 为桩时） | `…-qtest-ipc.log` |
| `qtest-vivian-hooks.py` | 46/46 PASS | 46/46 | `…-qtest-hooks.log` |
| `qtest-vivian-virtio.py --kick=ring` | 191/191 PASS | 191/191（CORE WIP 快照上） | `…-qtest-virtio-ring.log` |
| `qtest-vivian-virtio.py --kick=hook` | 191/191 PASS | 191/191 | `…-qtest-virtio-hook.log` |
| `qtest-vivian-literpc.py` | 167/167 PASS | 167/167 | `…-qtest-literpc.log` |
| `qtest-vivian-lq.py` | 145/145 PASS | 145/145 | `…-qtest-lq.log` |
| `svc-unit/run.sh`（主 overlay） | 163/163 PASS | 163/163 | `logs/p1-merge-svcunit.log` |
| `tools-selftest/run-selftest.sh` | 102/102 PASS（主机 + 容器） | 102/102 | `logs/p1-merge-tools-selftest.log` |
| `qtest-skel.py`（原版） | 4 项 FAIL 后 IndexError 中止 | 同（CORE 合入后预期如此） | `…-qtest-skel-original.log` |
| `qemu/wip/core/qtest-skel.py`（CORE 改版） | 117/121 FAIL：只剩 `produce` 桩相关 2 项 × 2 轮 | 117/121（SERVICES 报告） | `…-qtest-skel-core-adapted.log` |
| `qtest-smoke.py`、`smoke-test.sh` | 未运行（写死 v1 格式，p1-interfaces §8.1 已说明必然失败） | — | — |

所有 qtest 都在同一次调用里跑两轮，两轮 transcript 逐字节相同（各测试自检）。

### 3.2 `qtest-vivian-ipc.py` 的 3 项失败（跨层，测试期望过期）【确认】
失败项（两轮相同）：
1. `mem doorbell: 'ipc-tx mode=mem n=5' … ap:lqbuf symbolised`：期望 `unhandled=1`，实际是 `S lipc.0x22231308 ipc-tx d=2 c=2 mode=mem n=5 w=[0x22231308,ap:lqbuf.lo,ap:lqbuf.hi,0x400,0x800020]`，没有 `unhandled`。
2. `r written back (ring 5 r=1), SEND stays 1, no tx-ack`：期望 `msi_counts()=={}`，实际 `{13: 1}`。
3. `(2,1) doorbell without SEND=0 in H4 …`：期望 `{21: 1}`，实际 `{13: 1, 21: 1}`。

原因：SERVICES 合入后，`vivian-lq` 注册了 0x22231308。transcript 里紧接着出现 `S lq lq op=ap-instance … reply=0x10000021`、`S lipc.0x22231308 ipc-rx d=4 c=2 mode=mem …` 和 `D pci msi v=13`，也就是 LQ 回复走环 6 + MSI 13。这是正确行为，CORE 的测试是在 SERVICES 为桩时写的。修正属于测试拥有者（CORE）：第 1 项去掉 `unhandled`，第 2、3 项允许 / 期望多出的 MSI 13；或在该段之前改用未注册的 msg_id。本任务没有改测试文件（不在可改范围内）。

### 3.3 transcript 与实现者旧版本的对照【确认】`logs/p1-merge-qtest-transcripts.log`
qtest 把 transcript 写到固定的拥有者目录。本任务先备份，跑完比较，最后**恢复原件**（`diff -rq` 确认已恢复）。
- SERVICES 的 7 个 qtest transcript、15 个 svc-unit transcript、`out/p1-interfaces` 的 5 个：完全相同。
- CORE 的 qtest transcript（在 VIRTIO / SERVICES 合入前生成）：去掉 seq 列后，唯一新增的是 realize 时的 `S lq lq op=create name=TestQueue …` 一行。ipc 主测试另多了 LQ 实例相关的 3 行（§3.2）。
- VIRTIO 的 hook 模式 transcript：多了 CORE 的 `hs state=ready|idle why=link`、`X rsc rsc-unaligned`、TestQueue 行。旧版本是在 CORE mock / WIP 上生成的。

---

## 4. 冒烟（步骤 3）

运行命令全部带 `--icount`（确定性配方），QEMU 二进制 `5bb95c70`。模块表放在临时目录，内容抄录在 `logs/p1-merge-scenario.log` 开头。workdir 用运行器默认的 `out/bringup/p1-merge-*`。

### 4.1 a：原厂 GKI + 13 个原厂模块（`run-stock.sh --icount --wait 40`）【确认】`logs/p1-merge-stock-smoke.log`、`.transcript.log`
| 里程碑 | 客体时间 / 证据 |
|---|---|
| 13/13 模块，copro_pcie probe，32 MSI（MME=5），5 个 liteipc 域上线 | `[bringup]` 信息项 |
| LQ `create_instance`（0x22231308），握手前走寄存器模式 (4,2) | 2.2959 s `lq command completed with code: 1`；transcript `lq op=ap-instance` 在 `hs state=req` 之前 |
| 握手 | 2.6559 s `ipc mem mode handshake successfully`；`hs req → ringinfo → resp → done why=ack → ready` |
| 0xa55 | 3.6557 s `RX rsc_tbl ready IRQ`；`a55 state=sent path=irq` → `consumed path=irq` |
| virtio | `vdev-status 0→1→3→7`、`vq-setup q=0/1`、`vdev-ready`；`buf size: 1024`；`registered virtio0 (type 7)` |
| rpmsg | `virtio0.{rpmsg-tty-channel,brpc_server,brpc_client,rpmsg_chrdev:A55}` + `virtio0.rpmsg_ctrl.0.0` |
| 节点 | `/dev/literpc_ctrl0`、`/dev/literpc0`（3.69 s），`/dev/lq`（payload 开始时已在；LiteQueue 状态在 2.68 s 为 online） |
| 异常 | 0 X、0 `tx_ack timeout`、0 WARNING / Oops / panic |

`[bringup] info /dev/lq during payload: no` 是因为 `/dev/lq` 在 payload 开始前就已出现，不是失败。transcript 末尾的 `msi-cfg en=0`、`link state=down`、`hs state=idle why=link`、`lq op=ap-instance-drop why=link` 来自原厂 copro_pci 关机时的拆除。

### 4.2 b：主线 6.12.58-stageb base + clean-room 驱动（`run-mainline.sh --variant base --icount --append cma=64M`）【确认】`logs/p1-merge-mainline-smoke.log`
加载顺序：`rpmsg_ns`、`psl_virtio_rpmsg_bus`、`psl_vivian_pci`、`psl_vivian_mbox`、`psl_liteipc`、`psl_vivian_virtio`、`psl_literpc`、`psl_litequeue`、`psl_vivian_testctl`，9/9 OK。
- B1：9 个 iATU 窗口，32 MSI，aux 设备 `psl_vivian.{ipc,liteipc,lq,virtio}.16`。
- 握手：1.2514 s 收到请求，1.2615 s 响应 0，进入内存模式。
- 资源表：2.2615 s，4 条通道。
- VRB：`rpmsg buffer size 1024 (transport config)`，即 patch 0001 生效。
- 2.2634 s：`4/4 rpmsg channels created`；`literpc_ctrl0 ready`。
- 2.2619 s：`LiteQueue online (with AP instance)`；COPRO 表读到 TestQueue（region 19 实现了）。
- 设备节点：`/dev/literpc0`、`/dev/literpc_ctrl0`、`/dev/lq`。
- rpmsg 设备集合与 a 相同。
- 0 X、0 WARNING。
- 注意：这里的 0x22231308 在握手之后才走内存模式发出（B2b 的 120 s 域 2 门控），所以跨流顺序与 a 不同；lq 流本身的记录相同。

### 4.3 c：原厂 GKI + 原厂签名 `rpmsg_ns`/`virtio_rpmsg_bus` + clean-room 原厂构建（`run-stock.sh --icount --modules … --append cma=64M`）【确认】`logs/p1-merge-stockpsl-smoke.log`
9/9 模块。各里程碑：握手 1.6327 s、资源表 2.6327 s、`buf size: 1024`（原厂 VRB 读 `vdev->buf_size`）、4/4 通道、LQ online 并带 AP 实例。设备节点与 rpmsg 设备集合同 b。0 X、0 WARNING。

### 4.4 冒烟 transcript 的语义差异【确认】`logs/p1-merge-smoke-tdiff.log`
- b 对 c：IDENTICAL。
- a 对 b、a 对 c：只有两类差异。
  - 关机拆除（`hs`、`lq`、`pci` 三个流末尾）。冒烟没有 `__END__` 标记，所以没被截断。
  - `regs.mbx` 只出现在 a（§5.3）。

### 4.5 debug 内核冒烟
见 §4.7。

### 4.6 附加：15 步场景（`out/userspace/payload/scenario`，driver-native-static）【确认】`logs/p1-merge-scenario.log`
用 `run-stock.sh` / `run-mainline.sh` 直接跑（不经过 `run-native.sh`，以免写 `out/userspace/`）。内核参数是 `psl.ut.wait=30 psl.ut.variant=static psl.ut.strace=0`，b、c 另加 `cma=64M`。a 的模块表是默认原厂表加 `psl_copro_testctl.ko`。结果用 `ut-results.py extract` 提取到临时目录，所有段都 sha256-ok。
- a、b、c 都是 `driver.rc=0`、`diff exit status 0`，`driver.out` sha256 都是 `209ee9848a131c73…`，与 `vendor.out` 相同。stderr 里都有 `step15 suspend sub-step: SKIP`、`end marker: echo __END__ ret=0` 和 `0 wait/control failure(s)`。
- transcript：a 929 行、b 645 行、c 645 行，都是 0 X；tdiff 在 `echo __END__` 处截断。
  - b 对 c：IDENTICAL，13 个流全同。
  - a 对 b、a 对 c：13 个流全同，只多一个 a 独有的流 `regs.mbx`（8 条记录）。
- 这只是**单次**运行，不是 P3：没有 strace 比较，没有 ABI 测试，没有重复运行验证确定性，也没有 vendor bionic 变体。

### 4.7 debug 内核冒烟（`run-mainline.sh --variant debug --icount --append cma=64M`）
【确认】`logs/p1-merge-mainline-debug-smoke.log`、`.transcript.log`：9/9 模块，verdict PASS，墙钟 279 s。内核是 debug Image `447619d3`（KASAN、lockdep、kmemleak、DMA_API_DEBUG）。
- 客体时间：19.77 s 进入内存模式；23.57 s 读到资源表；23.68 s 4/4 通道；25.55 s `literpc_ctrl0`；27.78 s `LiteQueue online (with AP instance)`。
- payload 结束时 `/dev/lq`、`/dev/literpc_ctrl0` 都在，COPRO 表能读到 TestQueue。
- 0 个 WARNING / KASAN / UBSAN / lockdep 报告（匹配到的 2 行只是 "RCU lockdep checking is enabled" 启动信息），transcript 0 X。
- 与 base 冒烟的 transcript 做 `tdiff --semantic`：IDENTICAL。

---

## 5. 各栈的第一个失败点与剩余差异

### 5.1 第一个失败点【确认】
| 栈 | 冒烟 | 15 步场景 |
|---|---|---|
| a 原厂 + 原厂模块 | 无（握手、0xa55、状态 7、4 通道、`/dev/literpc_ctrl0`、`/dev/lq` 全部达到） | 无（stdout = vendor.out） |
| b 主线 + clean-room | 无 | 无 |
| c 原厂 + clean-room | 无 | 无 |

### 5.2 本次未覆盖【确认：未运行】
- ABI 测试 payload（`userspace/abi-tests`）在 b、c 上未运行，因此 lr15 / lq20 陷阱用例、literpc 地址池等没有在真实模型上验证。
- strace 比较和 vendor bionic 变体未运行。
- 拓扑 2、非 icount、`-smp 2` 未运行。
- B2a 的拒绝 / 越界 / 重复请求路径没有设备钩子，无法测试（drv-ipc）。

### 5.3 P3 会看到的差异：原厂 iATU 清除循环（`regs.mbx`）【确认】
- 现象：原厂 copro_pcie 对 n = 0…31 清 CTRL2 的 bit31。n ≥ 24 时写到 BAR0 `0x8104…0x8f04`，模型记为 `ipc.d4c{4,12,…,60}` 的 `c<k>.DSET` 读写，tnorm 归入 `regs.mbx`。clean-room B1 只碰 9 个窗口，符合 device-spec §3.3 "clean-room 驱动只碰它用的 9 个区域"。
- 冲突：driver-plan §8 第 3 条把"存储型寄存器的访问"列为**允许的差异**（不得进入语义记录），而 tnorm 的语义模式把 `regs.<space>` 的读写计数当作比较对象（transcript-v2.md、tools 报告 spec_gaps "N7 … counts are compared"）。
- 建议【推断】：由 tnorm 拥有者修改规则，例如语义模式下 `regs.*` 只作信息、不计入判定，或至少不计 `k ≥ 通道数` 的邮箱偏移，并同步 transcript-v2.md；不要用 allow-list 掩盖。不建议让 B1 复制原厂的越界循环。
- 关机拆除差异会被 N17 截断（场景运行里已验证：截断后 hs、lq、pci 流相同）。

---

## 6. 清理（步骤 4）【确认】`logs/p1-merge-cleanup.log`
- 开始时 `docker volume ls`：只有 `psl-stageb-ack`、`psl-stageb-kbuild`、`psl-stageb-qemu`。实现者的 `psl-stageb-qemu-{core,virtio,services,p1if}` 已由各自删除，没有需要清理的。
- 本任务两次 `clone psl-stageb-qemu-merge`（从零重编、mock 链接检查），用完都 `drop` 了。
- 保留：`psl-stageb-qemu`（默认，共享）、`psl-stageb-kbuild`、`psl-stageb-ack`（不是私有 QEMU volume，不归本任务）。
- `out/bringup/p1-merge-*` 里的 initramfs（a、c 的含原厂模块）运行后已删除，只留 `modules.list` 等小文件。

---

## 7. 修改记录
本任务对 `qemu/overlay/hw/misc/vivian/` 与 `drivers/` **没有任何修改**：构建、链接、qtest（ipc 测试的期望值问题除外，不属于编译 / 链接修正）都无需修正。重新生成的只有构建产物：`out/drivers/{mainline,mainline-debug,stock}/*`（全量重编）和 `out/drivers/.stage/`。

---

## 8. 实现者提出的跨层问题与评估

| 来源 | 请求 / 问题 | 评估 |
|---|---|---|
| CORE、VIRTIO、SERVICES | 用 `qemu/wip/core/qtest-skel.py` 取代 `qemu/test/qtest-skel.py`，并把 `produce TestQueue 3` 的期望改成 `ok 3`、去掉 vivian-lq 的 unimplemented 期望 | **同意**。原版 4 项 FAIL 后中止；改版 117/121，剩下的正好是这 2 项 × 2 轮【确认】。需指定共享工具拥有者 |
| 本任务新发现 | `qtest-vivian-ipc.py` 3 项期望过期（§3.2） | **CORE 修测试**，模型无需改【确认】 |
| 本任务新发现 | `out/drivers` CRC 过期（§2.2） | 已全量重编修复【确认】。建议：B1 / B2 的导出原型或可见结构一改，就跑 `drivers/build.sh <target>`（不带模块名）全量重编；`drivers/build.sh` 可增加 CRC 自检【推断】 |
| 全部驱动、userspace、infra | 发布 `out/drivers/mainline/<variant>/modules.list` 与 `out/drivers/stock/modules.list` | **仍缺**【确认】。没有它，`run-mainline.sh` 默认只加载 `rpmsg_ns.ko`，`run-native.sh --config c` 直接拒绝运行。本任务用的列表（§4、`logs/p1-merge-scenario.log`）可以直接采用：主线 9 行；原厂 = 签名 `rpmsg_ns`/`virtio_rpmsg_bus` + 7 个 clean-room 模块。最好由 `drivers/build.sh` 生成 |
| drv-lq、本任务 | b（主线）需要 `cma=64M`，否则没有 AP 实例 | **`run-native.sh` 的 b、c 默认不加 `cma=64M`**【确认：脚本里没有】。b 用 QEMU 内建 DT，没有 memory-region，所以必须加；c 在原厂 DTB 上有专用 CMA，可能不需要，未验证【推断】。建议 P3 运行器给 b、c 固定加 |
| tools、本任务 | P3 规范化 | §5.3 的 `regs.mbx` 问题要先在 tnorm 里解决；`lsha=` 仍未加（`vivian-rpmsg.c` 里没有）【确认】，因此超过 256 字节的负载在跨内核比较中不被比较 |
| VIRTIO | CORE 合入后在默认 volume 跑 virtio qtest；只能有一个向量 11 过期规则 | **已满足**：191/191（两种模式）；`vivian_msi_set_expiry` 只在 `vivian-rsc.c:775` 调用【确认】 |
| VIRTIO | SERVICES 刷新私有 mock | 不影响主构建；主 overlay 的 mock 能链接【确认】 |
| VIRTIO | P3 用 `x-rpmsg-v2a` 场景；名字必须 ≤ 28 字节 | 记录给 P3 |
| SERVICES | 修订 device-spec §16：lq-reply-len ≥ 29 不可达 | **同意**，与 drv-lq（psl_ipc_msg 最多 7 字）一致；abi-tests lq20 只能在驱动单测里覆盖【推断】 |
| SERVICES | 场景 payload 可作配置 (a) | **再次确认**，而且 b、c 也一样（§4.6） |
| CORE | 告知 SERVICES：回复在握手前走寄存器模式，握手后排队到 ready | 运行中观察到：a 在握手前（寄存器模式），b、c 在握手后（内存模式）【确认】。已关闭 |
| CORE | 把 spec_gaps 并入 device-spec（E→S、`en=0 ref=off`、link-down 清 SEND 等） | 文档工作，归 spec 拥有者 |
| CORE（开放问题） | 不经过链路周期的握手重启 | 本次运行未触发；B2a 重绑定时会做 BME 周期（drv-ipc），所以对 clean-room 不是问题；对原厂 liteipc rmmod/insmod 仍开放 |
| drv-ipc | CORE 增加测试钩子：拒绝 ring info、越界 w、连续 N 个握手请求 | **未实现**（CORE 只有 `x-ipc-{force-mem,a2v,v2a,notify,state}`）【确认】。建议在集成阶段由 CORE 加 |
| drv-ipc（开放问题） | `ipc-stall` 期间丢失的寄存器模式门铃让通道一直 SEND=1 | 模型行为问题，需 CORE / spec 决定：`ipc-stall off` 时补投递，或置 SEND=2。P3 step 15 的 stall 只走 AP 侧 debugfs，不受影响（场景中 0 控制失败）【推断】 |
| drv-ipc | `pkill -f run-tests.sh` 事故 | 无法追溯；drv-literpc、drv-lq 的最终报告都是 PASS，本次合入验证也未见异常 |
| drv-virtio | mbox_free_channel 之后不得再回调 | 代码检查：`psl_shutdown` 在 rx 侧持 `rx_lock` 清 `rx_active`，tx 侧 `irq_work_sync`，看起来满足【推断：未专门测试】 |
| drv-virtio | 带 LiteRPC 用户的实栈运行，检查 `X vq-addr` | **已满足**：b、c 的 15 步场景 transcript 都是 0 X【确认】 |
| drv-virtio（开放问题） | 原厂签名 VRB 是否总有 rpmsg_ctrl | a、c 都观察到 `virtio0.rpmsg_ctrl.0.0`【确认】 |
| drv-virtio、drv-literpc | `drivers/build.sh` 把 `test/`、`README.md` 一起暂存 | 无害，属外观问题；同意加 `rm -rf "$st/test"` |
| drv-literpc | 在 vivian-ep 上重跑 ABI 检查 + `ns-query-raw` 陷阱 | **未做**（§5.2），留给集成阶段 |
| drv-literpc | B1 保持 `psl_vivian_from_dev`/`stalled` 原型稳定 | 本次 CRC 事件正是这个风险：`psl_vivian_from_dev` 的 CRC 已经变了，重编后才恢复一致 |
| drv-lq | `psl_vivian_v2phys()` 加进 B1 | 未加（`psl_vivian.h` 中无此函数），psl_litequeue 仍带私有窗口表；功能上可用（b、c 的场景通过）。低优先级 |
| drv-lq | region 19 + 0x22231308 回复送达 | **已满足**：b、c 都是 `LiteQueue online (with AP instance)`，COPRO 表能读到 TestQueue【确认】 |
| drv-lq（开放问题） | B2b 在 `EVT_REMOVE` 时中止挂起的发送 | 本次运行没有触发 remove，开放 |
| userspace | 各 stack 的 debugfs 控制 | 主线上存在 `psl_vivian`、`psl_litequeue`、`copro_litequeue`（符号链接）、`psl_copro_testctl`。场景 step 15 在 a、b、c 上都 0 失败【确认】 |
| bionic | 回归参考二进制 `5bb95c70` | 默认 volume 仍是这个二进制【确认】，bionic 的日志仍可作参考 |
| infra | P1 证据按里程碑固定到私有 volume | 合入后默认 volume 已稳定在 `5bb95c70`；建议在集成阶段改模型前先克隆一个固定 volume 作 P3 参考【推断】 |
| 多方 | 目录归属：`out/p1-dm-core`、`out/p1-dm-services`、`out/p1-drv-literpc`、`out/p1-drv-lq`、`out/drivers/test-drv-virtio`、`out/userspace`、`out/bionic`、`out/bringup` | 建议全部追认：都只放测试产物，无冲突 |
| 多方 | `docs/p1-interfaces.md` 补充各层新增 API / 事件 / 钩子；README 指针 | 文档工作，需要指定拥有者（本任务不改） |
| interfaces | 淘汰 `qtest-smoke.py` 和 `smoke-test.sh` 的 qtest 用例 | 同意（v1 格式，必然失败） |

---

## 9. 磁盘
- 本任务日志 `logs/p1-merge-*` 约 1.3 MB（含 7 份 transcript `.transcript.log`）。
- `out/bringup/p1-merge-*`（7 个 workdir）：删除 initramfs 后共 56 KB。
- 临时克隆 `psl-stageb-qemu-merge`（388 MB）两次都已删除。
- 没有新建镜像或 volume。主机剩余空间约 39 GiB。

## 10. 证据索引
`logs/p1-merge-summary.log`（总表）、`-qemu-build.log`、`-qemu-rebuild{,-ninja}.log`、`-mock-build{,-ninja}.log`、`-qtest-{iatu,mbox,ipc,hooks,virtio-ring,virtio-hook,literpc,lq,skel-original,skel-core-adapted}.log`、`-qtest-transcripts.log`、`-svcunit.log`、`-tools-selftest.log`、`-drivers-{mainline,mainline-debug,stock}.log`、`-drivers-crc-{before,after}.log`、`-stock-smoke.log`、`-mainline-smoke.log`、`-stockpsl-smoke.log`（各自带 `.transcript.log`）、`-smoke-tdiff.log`、`-scen-{a,b,c}.log`（+ `.transcript.log`）、`-scenario.log`、`-mainline-debug-smoke.log`、`-cleanup.log`。
