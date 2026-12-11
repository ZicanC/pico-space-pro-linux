# P3 配置 (a) 冻结参考（key: ref-a）

状态：2026-12-11（02:10–02:40Z）。配置 (a) = 原厂 GKI 6.12.58-android16-6 + 13 个原厂 copro 模块 + `psl_copro_testctl.ko` + 设备模型 vivian-ep。
标记：【确认】= 本任务运行过，证据在 `logs/p3-ref-a-*.log` 或 `out/p3/a/`；【推断】= 判断 / 选择。

---

## 0. 结论

| 项 | 结果 |
|---|---|
| P1 基线 | 改动前克隆 `psl-stageb-qemu-p1ref`（二进制 `5bb95c703652c489`，00:58:46Z）；源码快照 `out/p3/a/model-p1ref/` 【确认】`logs/p3-ref-a-p1ref-clone.log` |
| 冻结模型 | `qemu/MODEL_VERSION`：overlay 树 `79949e20437bb094…`（34 个文件），二进制 `2de87fcfb78d83cc…`，volume `psl-stageb-qemu`，build_id `p3-ref-a-2026-12-11T02:30:40Z`。`qemu/test/p3/model-version.sh --check` 校验 【确认】 |
| 测试 | 冻结 volume 上 9 个 qtest 运行 + svc-unit + tools-selftest 全部 PASS：skel 121、iatu 101、mbox 129、ipc 161、hooks 46、literpc 167、lq 145、virtio 195（ring）/ 195（hook）、svc-unit 163、selftest 104 【确认】`logs/p3-ref-a-final-summary.log` |
| (a) 回归 | P1-0 形式与 P1 合入场景：新旧模型串口日志逐字节相同；transcript 只多 2 个 `lsha=`（预期新增）【确认】§7 |
| 参考运行 | 6 种 × 2 次，全部 `verdict=PASS`，每对的串口正文、transcript、payload 输出、strace 逐字节相同 【确认】`out/p3/a/INDEX.txt`、`logs/p3-ref-a-determinism.log` |
| 14.3 验收 | smp1 icount / smp2 icount / smp2 非 icount（+ 非 icount 重跑）4 对 `tdiff --semantic` 全部 IDENTICAL（`--strict` 也相同）【确认】`logs/p3-ref-a-accept-143.log` |
| regs.* | 决定：tnorm 规则（语义模式下只作信息、不计入判定），不用允许清单 §3 |
| strace 掩码 | 决定：a/b/c 同一程序之间**不掩码**；只在跨库（原厂 bionic 对 pico-copro）比较时用 `qemu/test/p3/strace-xlib-mask.py`，掩码后两者相同 §5 |
| pico-copro 补丁 | 0001/0002 不需要：static / dl / vendor 三个变体都 `driver.out` = `vendor.out`、0 控制失败 【确认】 |

---

## 1. 模型冻结与 P1 基线

- 步骤 0：`qemu/build-qemu.sh clone psl-stageb-qemu-p1ref`（388 MB），与默认 volume 的二进制同为 `5bb95c70…`【确认】`logs/p3-ref-a-p1ref-clone.log`。保留到 finalize 删除（finalize 注：已删除，`logs/final-cleanup.log`）。改动前的 overlay、qtest-skel/smoke、tnorm/tdiff 与 golden 拷在 `out/p3/a/model-p1ref/`。
- 开发在私有克隆 `psl-stageb-qemu-refadev` 上做，通过后再原地重建共享 volume；私有克隆已删除。两次构建（私有 / 共享）得到同一个二进制 `2de87fcf…`，`--enable-werror` 0 警告【确认】`logs/p3-ref-a-qemu-build-{dev1,dev2,shared}.log`。
- mock 检查：overlay 换入 `mock/vivian-rpmsg-mock.c` 能编译链接【确认】`logs/p3-ref-a-mock-build.log`。
- **bringup-b 的冻结克隆 `psl-stageb-qemu-b` 仍是 P1 二进制 `5bb95c70`**【确认】。对 b/c 而言新旧模型的差别只有 §2 的新增（P3 场景不用钩子与 stall），但 compare.sh 把 QEMU sha 不同计为差异，所以最终的 a-b / a-c / b-c 比较必须在 `2de87fcf`（共享 volume）上重跑 b、c【推断】。

## 2. 设备模型改动（相对 P1）

| 改动 | 文件 | 说明 |
|---|---|---|
| `lsha=` | `vivian-log.{c,h}`、`vivian-rpmsg.{c,h}`、`mock/vivian-rpmsg-mock.c` | rpmsg 行 len > 256 时在 `sha=` 后加 `lsha=<8 位>` = sha256(data[8:len])，即不含 8 字节 LiteRPC 帧头（seqno 在帧头第 0 字节）。tnorm 已有：有 `lsha` 时比 `lsha`、丢 `sha`。场景中 2 行（step 11 的 608 / 603 字节 echo）【确认】qtest virtio 新增 2 项 |
| `x-ipc-hs-reject [on\|off]` | `vivian-ipc.c` | 下一次有效 ring info 在 hs-resp-delay 后回 `{0x2223130a, 1}` 并进 H5：`S hs hs state=resp reject=1`、`state=failed why=reject-hook`、`X hs-failed why=reject-hook`。一次性；跨链路周期保留，QEMU 复位清除 |
| `x-ipc-ring-w <c> <w>` | `vivian-ipc.c` | DMA 写 (4,c) 的 V→AP 环（2c+2）写索引 +0x10，再发 MSI 11+c；模型自己的写索引不变，回复 `ok model-w=0x..` / `no-ring` / `dma` |
| `x-ipc-hs-burst <n> [now]` | `vivian-ipc.c` | n = 2…16。不带 `now`：状态机下一次发请求（首发或重发）时把 n 份 `{0x2223130a,0…}` 一起放进 (4,2) FIFO，AP 每写一次 SEND=2 立即送下一份（`S hs hs state=req retry=K burst=n`，一次性）；配合 `hs-delay=0` 可落进 W0。带 `now`：任何状态立即注入（`S hs hs-inject n= state=`），故意违反 §6.6 规则 4，用于"真重复请求" |
| `ipc-stall` 恢复 | `vivian-mbox.{c,h}` | P1 开放问题（drv-ipc）。选择：stall 期间被吞的门铃（寄存器模式或内存模式）在 `ipc-stall off` 时若 SEND 仍为 1 且链路 up，就按原规则投递：`S ipc.d<d>c<c> ipc-stall-resume d= c=`，之后 SEND=2 + tx-ack + 路由；AP 已改写 SEND 或链路 down 过则丢弃。理由【推断】：冻结的 Vivian 恢复后会处理仍挂着的 PL320 中断；否则该通道直到下一个链路周期都是死的。P3 第 15 步的 stall 走 AP 侧 debugfs，不用此钩子，对 (a) 无影响【确认】§7 |
| E→S | — | 模型只写 A/D/S/B/X（grep `vivian-log.h` 与全部 `VLOG_*`），tnorm 把 E 当 S；device-spec §3.3/§5.3/§8.3 正文的 `E` 需由规格拥有者改成 `S`（不属本任务） |

未做（开放，P3 不需要）：不经过链路周期的握手重启提示（CORE 开放问题；B2a 重绑定会做 BME 周期）。

### 2.1 测试改动（`qemu/test/**`）【确认】`logs/p3-ref-a-final-*.log`
- `qtest-vivian-ipc.py`：3 个过期期望更新（0x22231308 现在由 vivian-lq 回答：无 `unhandled`，回复在环 6 + MSI 13），并检查 `S lq lq op=ap-instance … reply=0x10000021` 与环 6 元素；新增变体 `.f` 覆盖 3 个 B2a 钩子（共 161 项）。在 P1 基线二进制上也通过（127/127，未含 `.f`）【确认】`logs/p3-ref-a-qtest-ipc-p1ref.log`。
- `qtest-skel.py`：换成 `qemu/wip/core/qtest-skel.py`，`produce TestQueue 3` → `ok 3`，改为"没有任何 `X model unimplemented`"。P1 基线上 121/121【确认】`logs/p3-ref-a-qtest-skel-p1ref.log`。
- `qtest-smoke.py` 退役（删除，副本在 `out/p3/a/model-p1ref/`）；`smoke-test.sh` 的 `qtest` 用例改跑 `qtest-skel.py`。
- `qtest-vivian-mbox.py` / `qtest-vivian-hooks.py`：按 stall 恢复改期望，新增"AP 清 SEND 后不投递"、"链路 down 时丢弃"。`qtest-vivian-virtio.py`：`lsha` 2 项。
- 全部 qtest 与 svc-unit 的 transcript 改写到 `out/p3/a/qtest/`（原 `out/p1-dm-*`、`qemu/wip/virtio/out` 保持不动，作 P1 证据）。
- 新增 `qemu/test/run-all.sh`（全部测试一次跑完）与 `qemu/test/p3/`（参考运行器与工具，§8）。

## 3. 规范化决定：`regs.*`（原厂 iATU 清除循环）

现象【确认】`logs/p1-merge-scenario.log`、`logs/p3-ref-a-regs-rule.log`：原厂 copro_pcie 对 32 个区域做"读 CTRL2、清 bit31、写回、再读"，n = 24…31 落在 BAR0 0x8104…0x8f04 = PCIe_MAILBOX 的 `c4/c12/…/c60.DSET`，tnorm 汇总成 `regs.mbx` 8 条（每条 W=1 R=2）；clean-room B1 只碰 9 个窗口，没有这个流。这是 P1 之后 a 对 b/c 唯一的语义差异。

决定：**tnorm 规则，不用允许清单**。`tnorm.py` / `tdiff.py` 新增 `--regs info|compare`：`--semantic` 默认 `info`——N7 的存储型寄存器汇总 `regs.<space>` 仍然打印（单独的 `== regs (…)` 段，tdiff 列出两侧不同的记录并给出 `regs: … DIFFERENT (info only, not counted …)`），但不计入差异；`--strict` 默认 `compare`（保持旧行为，用于同一内核）。理由：
1. `driver-plan.md` §8 第 3 条（P3 差分基准的定义）把"存储型寄存器的访问"列为**允许的差异，不得出现在语义记录里**。设备侧这些寄存器按定义没有副作用，访问与否改变不了设备行为。
2. 规则对称、与谁在 a 侧无关；允许清单的 `side=a` 项只覆盖这一种模式，下次 clean-room 驱动按惯例写 PL320 `MSET` 等存储寄存器时又会冒出来，而那同样属于 §8 第 3 条。
3. 可见性不丢（device-spec §3.1"差分可见"）：差异仍逐条列在 tdiff 输出里，只是不计数。
4. 不让 B1 复制原厂越界循环。

验证【确认】：tools-selftest 104/104（`d06` 改为 `--regs compare` 仍报差异；新 `d06b` 验证默认只报信息；`e10` 允许清单用例改为 `--regs compare`；golden 只因新段落重生成，diff 见 `out/p3/a/model-p1ref/e00-a.semantic.golden-p1`）；P1 合入的 a 对 b、a 对 c 场景 transcript 现为 IDENTICAL（13 个流全同，regs 8 条只作信息；`--regs compare` 仍报 1 个差异）【确认】`logs/p3-ref-a-regs-rule.log`。`tdiff-allow.txt` 仍为 0 项，注释已改。`docs/transcript-v2.md` §2/§4 的 N7 行需由其拥有者同步（不属本任务）。

## 4. 配置 (a) 参考运行

共同条件【确认】各运行目录 `run.args`、`serial.log` 头：`stock/bringup/run-stock.sh --icount`（`-icount shift=0,sleep=off -smp 1 -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm`、smp1 DTB、`norandmaps`、initramfs `SOURCE_DATE_EPOCH=1700000000`），模块表 `out/p3/a/payload/modules-a.list`（原厂默认表 + testctl），设备默认属性（a55-gate=vec11、握手 1 s、pose-producer=off、拓扑 0），payload 来自冻结快照 `out/p3/a/payload/`（`payload.sha256`；userspace 构建 `PICO_PATCHES=0`）。

| 运行目录 `out/p3/a/…` | 内容 | 结果 【确认】 |
|---|---|---|
| `scenario-static` | 15 步场景，driver-native-static，strace 开 | `driver.out` = `vendor.out`（`209ee984…`，diff exit 0），rc 0，0 控制失败，挂起子步 SKIP，`echo __END__` 成功；transcript 930 行 0 X；strace.norm 270 行 |
| `scenario-dl` | 同上，dlopen `libpicocopro.so` | 同上；transcript 与 static 语义相同 |
| `scenario-vendor` | bionic driver-native + 原厂 `literpc.so` / `lite_queue.so` | 同上（`driver.out` 相同）；transcript 与 static / dl **语义相同**（13 个流）【确认】`logs/p3-ref-a-variants-tdiff.log` |
| `abi` | `abi-tests --wait 30`，原厂安全子集 | 39 例：33 ok、0 not ok、6 SKIP（lr15/lq20 陷阱只在自写栈、lr16 需 `--disruptive`、lr19 需 `--exhaustive`、lr17/lq19 内核导出不可见）；rc 0。transcript 1065 行 0 X，**没有** `__END__` 标记（abi-tests 不发） |
| `cli` | copro-cli `domains` / `lookup brpc_tracking_svr` / `lq-info SlamDataQueue` / `pose 50` / `lq-info SlamDataQueue` + `p3-simctl 'echo __END__'`；**唯一** `pose-producer=on` 的运行 | `lookup` → 0x406；第一次 `lq-info SlamDataQueue` → `Operation not permitted`（队列在 pose 的 createDataChannel 之前不存在）；`pose 50` 50 行（100 Hz，V 时钟 1e12 起）；之后 `e_sz=400 e_cnt=16 wr_idx=5`；`__END__` 回复正确 |
| `scenario-static-topo2` | scenario-static，端点在 root port + switch 后（04:00.0，BAR 在 32 位窗口） | 用户态与 strace 与拓扑 0 相同；原始 transcript 只差 72 行 iATU 数值；语义 IDENTICAL；compare.sh topo0-topo2 PASS 【确认】`logs/p3-ref-a-compare-selftest.log` |
| `accept-smp2-icount`、`accept-smp2-noicount` | 14.3 验收用（§6） | 两者 verdict PASS，`driver.out` 相同 |

运行目录格式（compare.sh 可直接用）：`serial.log`、`<name>.transcript`、`ut-results.py extract` 的各段（`driver.out/err/rc`、`strace.raw/norm`、`abi.*`、`cli.txt`、`env.txt`、`summary.txt`）、`run.args`（精确命令 + 退出码）、`qemu.txt`（二进制 sha256 与构建时间）、`model.txt`（overlay 树 sha256、payload 快照 sha256）、`MODEL_VERSION`；第二次运行在 `rerun/`。

确定性【确认】`out/p3/a/INDEX.txt`：6 种参考运行与 smp2 icount 的 rep1 / rep2 串口正文（去 `# ` 头与 `[bringup]` 尾）、transcript、每个 payload 文件逐字节相同；compare.sh `--pair a-a <run> <run>/rerun` 6 个全 PASS【确认】`logs/p3-ref-a-compare-selftest.log`。

用法【推断】：`difftest/compare.sh --pair a-b out/p3/a/scenario-static <b 运行目录>`（a 放第一个）。b/c 要可比，须用同一 payload（`psl.ut.*` 相同）与同一模型二进制 `2de87fcf`。

## 5. strace 掩码决定（原厂库对 pico-copro）

输入：同为配置 (a) 的 `scenario-vendor` 与 `scenario-dl`（bionic 一侧的 `/proc/self/exe` 已别名为 `driver-native-dl`）。未掩码 193 行不同，只有三类【确认】`logs/p3-ref-a-strace-xlib.log`：
1. openat 标志：原厂库对设备节点与 sysfs 属性不加 O_CLOEXEC（`0x2` / `0`），pico-copro 加（`0x80002` / `0x80000`）；opendir 在 bionic 是 `0x84000`，glibc 是 `0x84800`（多 O_NONBLOCK）。
2. sysfs 属性读的缓冲大小：原厂 32 / 128，pico-copro 127 / 135；返回长度与数据相同。
3. 拆除：drv_echo 服务线程。原厂库阻塞在 `read` 上，DESTROY 后得 `-1 EPIPE`；pico-copro 先 `ppoll` 再 `read`，DESTROY 后 `ppoll` 得 `revents=0x8`（POLLERR）。

决定：
- **P3 判据（a/b/c 之间同一程序）不掩码**，`strace-norm.py` 不改。这三类对同一个库是常量，掩掉会盖住内核造成的变化（例：sysfs 返回长度、opendir 结果）。
- **跨库比较**另用 `qemu/test/p3/strace-xlib-mask.py`：X1 清 O_CLOEXEC，O_NONBLOCK 只在带 O_DIRECTORY 时清（设备节点的访问模式与 O_NONBLOCK 保留，它们改变读语义）；X2 sysfs 读在 返回值 < count 时把 count 记为 `N`（截断会体现在返回值与数据上）；X3 去掉"紧跟同一 fd 的 read 的 POLLIN ppoll"，把接收循环在已销毁端点上的结束（`read = -1 EPIPE` 或 `ppoll revents=0x8`）统一成 `WAIT(<fd>) = ENDPOINT-DESTROYED`——两者都是 (C) 规定的 DESTROY 结果，各自由 abi-tests 单独检查。
- 结果：掩码后 vendor 与 dl **完全相同**（256 行）；static 与 dl 只差端点名里的程序路径（设计如此）。不给 pico-copro 打补丁：差异是库内部选择，opendir 那条是 libc 层面，补不了【确认】。

## 6. device-spec 14.3 验收

同一内核（原厂）、同一场景（scenario-static）三种时序【确认】`logs/p3-ref-a-accept-143.log`：

| 对 | `--semantic` | `--strict` | `--raw` |
|---|---|---|---|
| smp1 icount 对 smp2 icount | IDENTICAL | 相同 | 不同 |
| smp1 icount 对 smp2 非 icount | IDENTICAL | 相同 | 不同 |
| smp2 icount 对 smp2 非 icount | IDENTICAL | 相同 | 不同 |
| smp2 非 icount 对其重跑 | IDENTICAL | 相同 | 不同 |

原始差异的全部内容【确认】：rpmsg `data=` 首字节（LiteRPC seqno，pico-copro 以 `CLOCK_MONOTONIC ^ pthread_self()` 播种）与覆盖它的 `sha=`（N14 / N5 处理；`lsha=` 三者相同）；非 icount 下另有一行 `pci.mask msi-mask v=11 m=0` 位置不同（N7 排除）。所以没有需要修改的规则，也没加允许清单项。smp2 icount 两次运行逐字节相同；smp2 非 icount 两次不同（只在上述项）。
注意：smp2 icount 运行的日志头写 `icount=0 smp=2`，因为 icount 参数经 `--extra-qemu` 传入（见 `# cmd:` 行）。

## 7. (a) 回归（P1-0 与 P1 场景）

`qemu/test/p3/regress-a.sh`：同一输入分别在 P1 基线 volume 与新模型上跑【确认】`logs/p3-ref-a-regress-{p1ref,dev1}-{p10,scen}.log`、`out/p3/a/regress/`：
- P1-0（默认 payload，`--wait 140`）：串口正文 1882 行相同，transcript 654 行逐字节相同（`02ddbb25…`）。
- P1 场景（strace 关）：串口正文 2123 行相同；transcript 930 行只有 2 行不同，就是新增的 `lsha=7eab6e9d` / `lsha=eabc669c`。
- 说明：今天在基线 volume 上重跑的场景与 `logs/p1-merge-scen-a.log` 不逐字节相同，原因是输入不同——initramfs 里的 `modules.list` 记录 testctl 源路径（`out/p3/a/payload/…` 对 `out/drivers/stock/…`），镜像大 35 字节，引导时序微变，seqno 起点随之不同；同输入时两个模型相同（上面结果）【确认】两份日志头 `# initramfs:` 行。

## 8. 复现命令

```
source env.sh                                   # bash
# 0. P1 基线（已做）
qemu/build-qemu.sh clone psl-stageb-qemu-p1ref
# 1. 构建冻结模型并核对
qemu/build-qemu.sh && qemu/test/p3/model-version.sh --check
# 2. 全部模型测试
QEMU_VOLUME=psl-stageb-qemu qemu/test/run-all.sh p3-ref-a-final 3
# 3. payload 快照（已做，来源 out/userspace/payload/{scenario,abi,cli}、out/bionic/payload-scenario、
#    out/drivers/stock/psl_copro_testctl/psl_copro_testctl.ko；见 out/p3/a/payload.sha256）+ cli-ref
qemu/test/p3/build-p3-payload.sh
# 4. 参考运行（NAME：scenario-static scenario-dl scenario-vendor abi cli scenario-static-topo2
#    accept-smp2-icount accept-smp2-noicount；REP 1 = 运行目录，2 = rerun/）
qemu/test/p3/ref-a-run.sh scenario-static 1 && qemu/test/p3/ref-a-run.sh scenario-static 2
# 5. 判定
qemu/test/p3/determinism.sh                     # out/p3/a/INDEX.txt
qemu/test/p3/accept-143.sh                      # logs/p3-ref-a-accept-143.log
qemu/test/p3/strace-xlib-mask.py out/p3/a/scenario-vendor/strace.norm   # 跨库掩码
QEMU_VOLUME=psl-stageb-qemu-p1ref qemu/test/p3/regress-a.sh p1ref
QEMU_VOLUME=psl-stageb-qemu qemu/test/p3/regress-a.sh new && qemu/test/p3/regress-a.sh --compare p1ref new
```
每次参考运行墙钟 9–14 s（3 路并行，16 次约 2 分钟，02:30:54–02:32:30Z）【确认】各日志 `[bringup] exit` 行。

## 9. 留给其他任务 / 开放问题
- b、c 的最终比较用 `2de87fcf`（§1）；同一 payload 的 `psl.ut.*` 参数见各 `run.args`。b 需要 `cma=64M`（p1-merge §8），这不影响用户态 / transcript 的可比性【推断】。
- abi 运行的 transcript 没有 `__END__`，拆除流量（`hs`/`lq`/`pci` 末尾）会进入比较：compare 拥有者需对 abi 用 `--no-transcript` 或只比 ABI 结果，或给 abi-tests 加结束标记（userspace 拥有者）【推断】。
- `docs/transcript-v2.md`：同步 N7 的 `--regs` 规则与新事件 `lsha=`、`hs … burst= / reject=1`、`hs-inject`、`ipc-stall-resume`；`docs/device-spec.md`：E→S、§16 新钩子与 stall 恢复（规格拥有者）。
- SERVICES 开放问题"ap-queue 初始 wr_idx 3"维持（与 copro-sim 一致）；"`X lq lqtbl-write` 是否比较"：X 类按集合比较，clean-room 写非零表项时会被报出——这是有意的（driver-plan §8 第 1 条"LiteQueue 表写入"属比较对象）【推断】。

## 10. 磁盘
`out/p3/a` 约 32 MB（payload 快照 22 MB：含原厂 bionic 库，只在 `out/` 下，不分发；运行目录各 0.5–2 MB；work 目录里的 initramfs 运行后已删）。`logs/p3-ref-a-*` 约 6 MB。新 volume：`psl-stageb-qemu-p1ref`（388 MB，保留）；`psl-stageb-qemu-refadev` 已删。主机剩余约 36 GiB。

---

## 11. 修复阶段（key: fix，2026-12-11 06:00–08:40Z）：被替换的冻结与决定

本文 §0–§10 是 ref-a 的冻结记录（二进制 `2de87fcf`）。修复阶段改了模型与比较规则，以下各条**取代**上文对应内容；处置细节见 `docs/p3-fixes.md`。

### 11.1 新冻结模型
- `qemu/MODEL_VERSION`：build_id `p3-fix-2026-12-11T06:35:09Z`，overlay 树 `ea10d38ff957bf92…`（34 个文件），二进制 `dbf349d46a3d366c…`，volume `psl-stageb-qemu`（先在克隆 `psl-stageb-qemu-p3fix` 上构建并测试，再把 src/build/install/state 整体拷入共享 volume，两处二进制相同）【确认】`logs/p3-fix-qemu-build.log`、`model-version.sh --check`。
- 改动（audit-code A1/A16/A17）：AP DMA 落在本设备 BAR → `X pci dma-drop why=self-bar`；BAR2/BAR4 恢复重入保护；vq 每次 DMA 后复查 running/num；exit 停全部定时器；迁移阻断。
- 测试：`qemu/test/run-all.sh p3-fix-qtest`：skel 121、iatu 101、mbox 129、ipc 161、hooks 46、literpc 167、lq 145、virtio 195/195、**selfdma 17（新）**、svc-unit 163、tools-selftest 106，全部 PASS【确认】`logs/p3-fix-qtest-summary.log`。
- (a) 参考运行在新二进制上全部重跑（9 个运行名 × 2，逐字节确定），旧目录移到 `out/p3/fix/prev-2de87fcf/a/`。

### 11.2 规则决定的变化（取代 §3）
- **regs**：`--regs info` 仍单独成段，但差异计数；允许清单 `record regs.mbx '^A reg c(4|12|…|60)\.DSET …' side=a` 放行原厂 iATU 清除循环这 8 个寄存器。理由：verify-diff 证明旧规则会放过任何一侧的任何存储型访问（例：出站 iATU 写）。侧限定的 record 项只丢"对方没有"的记录，同一运行自比仍然相等。
- **N12**：计数比较，允许清单新类 `count`（精确差值，可按链路周期）；`--batch-tolerance`（本节写于 ref-a 阶段时默认关；2026-12-11 起 P3 比较默认开、只作用于 N12 批处理类，允许清单 4 项，见 `p3-fixes.md` §7）让批处理相关计数（vq0 kick/notify、MSI 11）差 max(1, 5 %) 只作信息。`tdiff-allow.txt` 现在 6 项（不再是 0 项）。
- **N13、N5、U3、启动检查**：见 `docs/p3-fixes.md` §1.3。
- 14.3 验收（§6，smp2 / 非 icount）在新规则下：计数会因批处理不同而变化，验收比较应加 `--batch-tolerance`（或 `--counts info`）；本阶段未重跑 14.3 验收【推断】。

### 11.3 钩子注意事项（faults F6）
`x-ipc-ring-w 0 <w>` 经 sim_ctl（LiteRPC）下发时不持久：sim_ctl 的回复本身走 (4,0) 通知，模型随即重写写索引。要让 (4,0) 写索引的破坏生效，必须从场景文件或 QMP 发（例：`scenario=…` 中 `T x-ipc-ring-w 0 254`）。

### 11.4 payload 快照
`out/p3/a/payload` 由 `qemu/test/p3/build-fix-payload.sh` 刷新：driver-native 三个变体含 `step15r`；新增 `abi-lr19`、`scenario-vendor-sysext`（`build-sysext-payload.sh`）；`payload.sha256` 107 个文件，另有 `payload-abi-common.sha256`、`payload-abi-lr19.sha256`、`payload-scenario-vendor-sysext.sha256`。ref-a-run.sh 新运行名：`abi-disruptive`、`abi-exhaustive`、`scenario-vendor-sysext`。
