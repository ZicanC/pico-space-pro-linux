# difftest/native：P3 原生差分运行器（key: userspace）

规格：`docs/p0-feasibility.md` §8 (a)–(h)、`docs/driver-plan.md` §7.2、`docs/device-spec.md` §14.3 N17 / §16。旧 difftest（copro-sim + LD_PRELOAD 垫片）见 `userspace/pico-copro/difftest/`（只拷了 `driver.c`、`mini.h`、`crt_bionic.c` 和两份旧输出）。

## 1. 文件

| 文件 | 作用 |
|---|---|
| `driver-native.c` + `native-mini.h` | 场景运行器。第 1–14 步与 `driver.c` 行为、输出完全相同；新增等待、第 15 步映射、`echo __END__`。不用系统头文件（同 `mini.h`），同一源码编 glibc 静态 / glibc dlopen / bionic |
| `Makefile` | `static`（`driver-native-static`，链入 `libpicocopro.a`）、`dl`（`driver-native-dl`，dlopen，同 `driver.c`）、`bionic`（`driver-native-bionic`，`BIONIC_RT=` 运行时 APEX 的 bionic 目录，标志同旧 `run.sh`）、`bionic-syntax`（无库的语法检查） |
| `strace-norm.py` | strace 记录规范化（§4），`--self-test` 内置用例 |
| `payloads/common.sh`、`payloads/{abi,scenario,cli}/run.sh` | initramfs `/payload/run.sh` 约定的三个 payload（§5） |
| `run-native.sh` | 宿主机：一种配置 + 一个 payload 启动一次，再抽取结果（§6） |
| `ut-results.py` | 宿主机：`extract LOG DIR`（抽 `UT <名字>` 段、sha256 校验、规范化 strace、TAP 结果行）、`compare A B`（P3 判据） |

构建全部经 `userspace/build.sh`（见 `userspace/README.md`），产物与 payload 目录在 `out/userspace/`。

## 2. driver-native 与旧 driver.c 的差别

- 第 1 步前等 `/dev/literpc_ctrl0` 与 `/sys/class/literpc/literpc_ctrl0/device/name`；第 7 步（第一次 `lq_*`）前等 `/dev/lq` 出现且状态页 +4 == 1；各 30 s（`PSL_DN_WAIT_S`）。等待用 `access()` 轮询，不在 strace 记录集合里，轮询次数不进记录。超时只在 stderr 报，然后照旧执行（第 1 步得 NULL → 退出码 4，与 `driver.c` 一致）。
- 第 15 步（`driver-plan.md` §7.2）：

| copro-sim 命令 | 原生动作 | 随后等待（10 s，`PSL_DN_EVENT_WAIT_S`） |
|---|---|---|
| `state 2 1` / `state 2 0` | 写 `1` / `0` 到 `/sys/kernel/debug/psl_vivian/stall`（自写栈）或 `/sys/kernel/debug/psl_copro_testctl/stall`（原厂栈，需 `psl_copro_testctl.ko`） | 状态页 +8 变 1 / 0 |
| `state 1 0` / `state 1 1` | 写 `offline` / `online` 到 `/sys/kernel/debug/psl_litequeue/state` 或 `/sys/kernel/debug/copro_litequeue/state` | 状态页 +4 变 0 / 1，`/dev/lq` 消失 / 出现 |
| `state 0 1` / `state 0 0` | **SKIP**（运行时 PM 不在 P3 范围；stderr 记 SKIP）。`PSL_DN_SUSPEND=hook` 时经 sim_ctl 发设备钩子 `suspend` 并等 +0 == 1 | — |
| `state 3 0` | 删除（copro-sim 专有） | — |

  控制文件按存在与否自动选择，`PSL_DN_STALL_CTL` / `PSL_DN_LQ_STATE_CTL` 可覆盖。挂起子步原本的输出行（`step15 suspended: avail=…`、`step15 read=…`、`step15 close=…`）保留：旧场景里 `q` 在离线子步已关闭，这三行与是否挂起无关（copro-sim 结果为 -1 / -1 / 0）【确认】`userspace/pico-copro/difftest/out/vendor.out`。
- 第 15 步后、第 14 步拆除前经 sim_ctl 发 `echo __END__`（transcript 截断标记 N17；`PSL_DN_END_MARKER=0` 关闭）。
- stdout 格式与旧 `vendor.out` / `mine.out` 逐行相同；新增信息全部在 stderr（前缀 `driver-native:`）。退出码：0、2 用法、3 dlopen/符号、4 无 tracking 服务、5 无 sim_ctl（同 `driver.c`），6 = 场景跑完但有等待或 AP 侧控制失败。

## 3. bionic（给 bionic 负责人）

`make -C difftest/native OUT=<out 下的目录> BIONIC_RT=<…/com.android.runtime/lib64/bionic> bionic` 生成 `driver-native-bionic`（PIE，解释器 `/system/bin/linker64`，只依赖 `libc.so`、`libdl.so`）。已在 psl-stageb-base:1 里对原厂运行时 APEX 链接通过【确认】`logs/p1-userspace-bionic-link.log`（APEX 只读挂载、只在链接时用，产物在 `out/userspace/bionic-check/`，不分发）。
scenario payload 的 `psl.ut.variant=vendor` 约定：bionic 负责人在 payload 里提供可执行的 `/payload/bionic/run-vendor-driver.sh`，它 exec bionic 版 driver-native 并传入原厂 `literpc.so` / `lite_queue.so`；本 payload 在 strace 下调用它。strace（glibc）经加载器 `--library-path` 运行，`LD_LIBRARY_PATH` 不会传给 bionic 进程。

## 4. strace 记录与规范化

记录（scenario payload，`psl.ut.strace=1` 默认开）：
```
/payload/lib/ld-linux-aarch64.so.1 --library-path /payload/lib /payload/bin/strace -f -q -X raw -s 1100 -xx \
  -o /tmp/ut/strace.raw -e trace=openat,ioctl,mmap,munmap,read,write,close,getdents64,ppoll [-E LD_LIBRARY_PATH=/payload/lib] -- PROG
```
（aarch64 没有 `poll` 系统调用，glibc `poll()` 走 `ppoll`；Debian trixie 没有静态 strace 包，用 base 镜像的动态 strace 6.13，只依赖 `libc.so.6`【确认】`logs/p1-userspace-build.log`。）

`strace-norm.py RAW [OUT]` 规则：
- 只保留在 copro 接口上打开的 fd：`/dev/literpc*`、`/dev/lq`、`/sys/class/literpc*`、`/sys/class/misc/lq*`、debugfs 测试控制文件（改名 `<STALL_CTL>` / `<LQ_STATE_CTL>`，两种栈路径不同属设计）；加载器、libc、stdio、匿名 mmap 全部丢弃（dlopen 版与静态版规范化结果相同【确认】`logs/p1-userspace-compare.log`）。
- fd 号 → `<路径>`；openat 返回 → `FD`；mmap 返回 → `MAPk`；用户指针 → `PTR`。
- `/dev/literpcN` 上每个 read/write 缓冲第 8 字节（LiteRPC seqno，随机起始）→ `\x??`；端点名里的 `-<pid>-<tid>-clt-` → `-PID-TID-clt-`。
- 与时序有关的行丢弃：超时的 ppoll、ppoll 的超时与 `left` 值、`openat(/dev/literpcN) = -1 ENOENT`（pico-copro 等异步 mdev 节点时的重试）、退出 / 信号行；同一线程内连续相同行折叠（次数不比）。
- 按线程分块输出（`== T0`、`== T1`…，按首次出现排序；`--interleaved` 保留全局顺序）。统计只写 stderr，所以等价运行的 stdout 相同。

## 5. payload（initramfs `/payload/run.sh`）

三者都把结果打印成 `-----BEGIN PSL UT <名字>-----` … `-----END PSL UT <名字>-----`（嵌在 init 的 `PAYLOAD` 段里），打印时把控制台 loglevel 降到 1 防止内核消息插行，段后一行 `ut: sha256 <名字> <sha256> <字节数>` 供宿主机校验。内核命令行开关：

| payload | 开关（默认） | 段 |
|---|---|---|
| 全部 | `psl.ut.wait=30`（设备等待 s）、`psl.ut.timeout=600`（单个程序 s） | `UT ENV`（内核、栈、控制文件、模块、二进制 sha256） |
| `scenario` | `psl.ut.variant=static\|dl\|orig\|vendor`（static）、`psl.ut.strace=1`、`psl.ut.suspend=skip\|hook` | `UT DRIVER-STDOUT`、`DRIVER-STDERR`、`DRIVER-RC`、`STRACE-RAW`、`DIFF-VS-COPRO-SIM`（对旧 `vendor.out` 的 `diff -u`） |
| `abi` | `psl.ut.abi=ARG,ARG`（如 `--disruptive`、`--only,lq`） | `UT ABI-TAP`、`ABI-STDERR`、`ABI-RC` |
| `cli` | `psl.ut.cli_timeout=30`、`psl.ut.pose=1` | `UT TEST-HOST`、`UT CLI` |

一次启动只跑一次场景（第二次运行会看到前一次留下的队列状态与端点编号）。payload 退出码 = 被测程序的退出码（进 init 的 `payload_rc`）。

## 6. 运行与比较

```
difftest/native/run-native.sh --config a|b|c|m0|s0 --payload abi|scenario|cli [--variant …] [--wait S] [--log NAME] [--build]
python3 difftest/native/ut-results.py compare out/userspace/runs/<A> out/userspace/runs/<B>
```
配置：`a` 原厂内核 + 原厂模块（`run-stock.sh` 默认清单）+ `psl_copro_testctl.ko`（快照到工作目录）；`b` stageb 内核 + 自写驱动（`run-mainline.sh` 默认清单 `out/drivers/mainline/base/modules.list`）；`c` 原厂内核 + 自写驱动（`out/drivers/stock/modules.list` 或 `--modules`）；`m0` / `s0` 主线 / 原厂内核、无模块。默认 `--icount`（确定性配方 + `norandmaps`）。日志 `logs/p1-userspace-<cfg>-<payload>.log`，工作目录 `out/userspace/work/<log>/`，结果 `out/userspace/runs/<log>/`。
P3 判据（§8 (h)）：三种配置之间 `driver.out` 相同、`strace.norm` 相同、`abi.results`（TAP 结果行，去掉 `# info` 诊断）相同，加上设备侧 `tdiff --semantic`（不属本目录）。

（2026-12-15 注：`run-native.sh` 经 `stock/bringup/` 的运行器启动，2026-12-14 起要 `PSL_STAGEB_RUNNER=docker`。配置 b、c 要的自写驱动和主线内核只在分支 `later/stage-b-c` 上。）

## 7. 已验证（2026-12-10/11）

| 运行 | 结果 | 证据 |
|---|---|---|
| 容器内无设备自测 | 静态 / dlopen / 原 driver.c 三种运行器在 1 s 等待后报 `TIMEOUT`、第 1 步 NULL、退出码 4；用法 2、坏库 3；strace 在容器里可用；规范化自测 OK | 【确认】`logs/p1-userspace-build.log` |
| m0 scenario（static / dl / orig） | 30 s 客体时间等待超时、stderr 报告、退出码 4；客体内 strace 可用，`strace.norm` 两个变体相同 | 【确认】`logs/p1-userspace-m0-scenario{,-dl,-orig}.log` |
| m0 scenario 两次 | 串口日志（去掉 `# ` 头与 `[bringup]` 尾）逐字节相同，`strace.raw` 相同 | 【确认】`logs/p1-userspace-m0-scenario{,-b}.log`、`logs/p1-userspace-compare.log` |
| a scenario（原厂内核 + 原厂模块 + 共享卷模型 75211750…，00:50:31Z 构建） | `/dev/literpc_ctrl0` 0.4 s 出现、`device/name` = `rpmsg_chrdev:A55`；pico-copro 建端点、打开 `/dev/literpc1`、向 V 地址 0 发名字查询 `brpc_tracking_svr`（34 字节 write 成功），模型尚无 V 侧名字服务 → 3 s 超时 → 第 1 步 NULL、退出码 4。原厂内核上静态程序与 strace 正常，`strace.norm` 33 行（seqno 已掩码、pid/tid 已替换） | 【确认】`logs/p1-userspace-a-scenario.log`、`out/userspace/runs/p1-userspace-a-scenario/strace.norm` |
| m0 / a cli | 客体内静态 `test_host` `90 checks, 0 failures`（主线与原厂内核）；copro-cli 报告缺设备 / 原厂 OPEN 未命中 `Operation not permitted` | 【确认】`logs/p1-userspace-{m0,a}-cli.log` |

尚未验证：完整场景（需要设备模型的 V 侧名字服务、brpc_tracking_svr、sim_ctl_svr、LiteQueue 表与自写驱动，P1-6 起）；`vendor` 变体（bionic 负责人）；挂起钩子模式。

注意：共享卷 `psl-stageb-qemu` 在本任务期间被设备模型工作原地重建（日志头 `# qemu:` 行记二进制 sha256 与构建时间）；上表最终运行全部用 75211750…（2026-12-11T00:50:31Z）。
