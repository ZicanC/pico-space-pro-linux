# userspace/bionic：在 QEMU 客体里跑原厂 bionic `literpc.so` / `lite_queue.so`（key: bionic）

目的：P3 除 pico-copro 外，也用**原厂**用户态库（SpaceOS 的 bionic `literpc.so`、`lite_queue.so`）对**真实内核接口**（`/dev/literpc*`、`/dev/lq`、sysfs、debugfs）跑差分场景，不再需要旧 difftest 的 LD_PRELOAD 垫片 + copro-sim。
标记：【确认】= 有运行证据（日志路径）；【推断】= 推理 / 设计选择。

## 1. 文件与产物

| 路径 | 内容 |
|---|---|
| `build-root.sh` | 宿主机入口：在 `psl-stageb-base:1` 里构建 + 组装根 + 静态检查 + 容器内自测（`--no-selftest` 可关）；日志 `logs/p1-bionic-build.log` |
| `tools/build-in-container.sh` | 容器内部分（步骤 1–6，见文件头） |
| `test-qemu.sh` | QEMU 启动测试（§4），日志 `logs/p1-bionic-<测试>.log`、汇总 `logs/p1-bionic-qemu-summary.log` |
| `src/bionic-smoke.c` | bionic 冒烟程序：dlopen 两个原厂库、解析 12 个 API、调用应当"优雅失败"的入口、列出已加载对象 |
| `src/pslprops.c` | `libpslprops.so`：`__system_property_get` 的 LD_PRELOAD 替身（§3） |
| `src/psl-logd.c` | 静态 glibc 的迷你 logd：收 `/dev/socket/logdw` 数据报，打印 liblog 消息 |
| `src/bmini.h` | 不依赖 NDK / 系统头文件的最小声明 |
| `guest/bionic-lib.sh`、`run-in-root.sh`、`run-vendor-driver.sh` | 装进根顶层（= 客体 `/payload/bionic/`）：挂载、chroot、logd、属性替身、报告 |
| `guest/payload-run.sh` | 独立测试 payload 的 `/payload/run.sh` |
| `guest/ld.config.txt`、`guest/props.txt` | 根里的 `/linkerconfig/ld.config.txt`、`/psl/props.txt` |

产物（含原厂文件，**只在 `out/` 下，不分发**）：
- `out/bionic/build/`：`bionic-smoke`、`copro-driver-bionic`（`userspace/pico-copro/difftest/driver.c` 原样）、`driver-native-bionic`（`difftest/native/Makefile` 的 `bionic` 目标）、`libpslprops.so`、`psl-logd`
- `out/bionic/root/`：最小根；`MANIFEST.txt` 列出每个文件的大小、sha256、来源（`vendor:` / `system:` / `apex:` = 原厂，`build:` / `guest:` = 本目录）
- `out/bionic/root.cpio`：同一棵树，条目前缀 `payload/bionic/`（newc，`SOURCE_DATE_EPOCH`、`--reproducible`、属主 0:0）。可直接**追加**到任意 initramfs 后面（内核依次解开拼接的 cpio），或在 payload 树的 `/` 解开
- `out/bionic/payload/`：独立测试 payload（`run.sh` + `bionic/`），给 `initramfs/build-initramfs.sh -p` / `run-stock.sh --payload`
- `out/bionic/payload-scenario/`：`out/userspace/payload/scenario` 的副本 + `bionic/`，P3 场景 payload 的 `psl.ut.variant=vendor` 可直接用

## 2. 根的构成

```
/system/bin/linker64        运行时 APEX bin/linker64（实文件，不用符号链接）
/system/lib64/  libc.so libm.so libdl.so ld-android.so liblog.so   （LLNDK，system / APEX）
                libpslprops.so                                     （本目录）
/vendor/lib64/  literpc.so lite_queue.so libc++.so libcutils.so libbase.so   （原厂 vendor 分区）
/system/bin/    bionic-smoke copro-driver-bionic driver-native-bionic
/linkerconfig/ld.config.txt  /psl/bin/psl-logd  /psl/props.txt  /MANIFEST.txt
/bionic-lib.sh /run-in-root.sh /run-vendor-driver.sh   挂载点 /dev /proc /sys /tmp，/payload/bin（别名目录）
```
- 闭包按 DT_NEEDED 递归计算【确认】`logs/p1-bionic-build.log`：`literpc.so` → libc、libcutils、liblog、libc++、libm、libdl；`libc.so` → ld-android；`libcutils.so` → libbase；`lite_queue.so` 无新增。解析顺序 vendor → system（跟随指向运行时 APEX 的符号链接）→ APEX。vendor 与 system 都有的库取 vendor 版（`libc++` 两份相同；`libcutils`、`libbase` 不同），与设备上 vendor 命名空间一致【推断】。
- 静态检查【确认】同上：每个 ELF 的 DT_NEEDED / PT_INTERP 都在根内；原厂库与本目录程序的全部强未定义动态符号都由根内的库定义（按名字、去版本比较）。
- `ld.config.txt`：`/system/bin/` 与 `/payload/bin/` 下的程序用一个非隔离的 default 命名空间，搜索路径 `/vendor/lib64`、`/system/lib64`。没有这个文件时 linker64 每次启动都在 stderr 和 logd 打 `Warning: failed to find generated linker configuration`（对照测试【确认】同上）。不需要 `LD_LIBRARY_PATH`。
- 大小【确认】同上：22 个文件、6 075 859 字节（原厂 5 422 808，其中 linker64 2.2 MB、libc 1.27 MB、libc++ 1.05 MB；本目录 653 051，其中静态 psl-logd 598 KB），`du` 6040 KiB；`root.cpio` 6 083 584 字节，gzip -6 后 2 235 173 字节。

## 3. 客体内运行方式

`run-in-root.sh PROG [ARGS]`（`bionic-lib.sh`）：
1. 挂载：`ROOT/proc` 新 procfs（vendor `literpc.so` 读 `/proc/self/exe` 取端点名）、`ROOT/sys` = `/sys` 的 rbind（含 `/sys/kernel/debug`）、`ROOT/dev` = `/dev` 的 rbind（`/init` 的常驻 `mdev -d` 之后创建的节点在 chroot 里同样可见）、`ROOT/tmp` tmpfs。已挂载则跳过（busybox 无 `mountpoint`，查 `/proc/mounts`）。
2. `psl-logd` 绑 `/dev/socket/logdw`；先把 `/proc/sys/net/unix/max_dgram_qlen` 提到 600（Android init.rc 的值；内核默认 10 时 liblog 的突发消息被丢，自测里曾观察到 liblog 的丢弃计数事件）。
3. `env -u LD_LIBRARY_PATH PATH=/system/bin LD_PRELOAD=/system/lib64/libpslprops.so … chroot ROOT PROG ARGS`；stdout/stderr/退出码 = 程序的。
4. 撤销挂载（`umount -l`，逆序）、停 logd，然后在 **stderr** 打印 `bionic: logcat: <缓冲区> <级别>/<tag>: <消息>` 与 `bionic: prop: get <名字> -> <长度> '<值>'`。

属性（`psl.bionic.props=`，环境变量 `BIONIC_PROPS` 优先）：客体没有属性服务也没有 `/dev/__properties__`，bionic 自己的 `__system_property_get` 对任何名字返回 0 / ""。
- `log`（默认）：预载 `libpslprops.so`，返回值与 bionic 相同（全空），每次调用记日志。
- `FILE`（根内路径，如 `/psl/props.txt`）：按 `name=value` 行给值（截到 91 字节），并记日志。
- `off`：不预载，用 bionic 自己的函数（对照测试：同样返回 0 / ""，冒烟测试通过【确认】`logs/p1-bionic-build.log`）。
观察到的查询（黑盒，来自替身日志）：`lite_queue.so` 每次 `lq_open` 重试都查 `ro.arch`；另有 libc 的 `libc.debug.malloc.options`、`libc.debug.hooks.enable`、`heapprofd.enable`、`persist[.vendor].fd.tracker.enable` 与 `ro.log.file_logger.path`【确认】同上。是否需要给 `ro.arch` 设值未知（设备上的值未知），默认保持空 = 与旧 Docker difftest 相同的条件【推断】。

`run-vendor-driver.sh`（`difftest/native/payloads/scenario` 的 `psl.ut.variant=vendor` 约定）：无参数时运行 `driver-native-bionic /vendor/lib64/literpc.so /vendor/lib64/lite_queue.so`（`psl.bionic.prog=orig` 或 `BIONIC_PROG=orig`：`copro-driver-bionic`，先用 `psl-waitfor` 等 `/dev/literpc_ctrl0`、`/dev/lq`，同场景 payload 的 orig 变体）。**stdout 只有驱动自己的输出**。
- 程序路径别名：vendor `literpc.so` 用程序完整路径构造客户端端点名（logcat 实测 `exe path: …`、端点 `/payload/bin/driver-native-dl-<pid>-<tid>-clt-brpc_tracking_svr-0`【确认】`logs/p1-bionic-build.log`）。为使原厂与 pico-copro 两次运行的端点名在 `-PID-TID-` 规范化后相同，程序以其 glibc 对应物在 payload 里的路径运行：native → `/payload/bin/driver-native-dl`，orig → `/payload/bin/copro-driver`（根内硬链接；旧 difftest 两边都用 `/data/copro-driver` 是同一做法）。`psl.bionic.exe=PATH` 可改（目录须在 `ld.config.txt` 中）。

内核命令行开关汇总：`psl.bionic.props=log|off|FILE`、`psl.bionic.logd=1|0`、`psl.bionic.prog=native|orig`、`psl.bionic.exe=PATH`；独立 payload 另有 `psl.bionic.tests=smoke,native,orig`（默认 smoke,native）、`psl.bionic.wait=S`（设备等待，同时作 `PSL_DN_WAIT_S`，默认 30）、`psl.bionic.timeout=S`（每项，默认 600）。独立 payload 输出段 `-----BEGIN PSL BIONIC <名字>-----`：`ENV`、每项 `<项>-STDOUT` / `-STDERR` / `-RC`，段后 `bionic: sha256 <名字> <sha256> <字节>`。

## 4. 验证

容器内自测（Docker VM 内核 6.12.76-linuxkit，chroot）【确认】`logs/p1-bionic-build.log`：冒烟 rc 0（两库 dlopen、12 个符号、加载对象全部来自根内预期路径）；`driver-native-bionic` 与 `copro-driver-bionic` 均 `step1 connect brpc_tracking_svr: NULL`、退出码 4，stdout 只有该行；liblog 消息完整、无丢弃记录；属性文件 / off / 无 linker 配置三项对照；挂载全部撤销。

QEMU（`test-qemu.sh`，8 项全部 PASS【确认】`logs/p1-bionic-qemu-summary.log`；除 stock-s0 外都在固定 QEMU 11.1.4、共享卷二进制 sha256 `5bb95c703652c489`（00:58:46Z 构建，含 CORE + VIRTIO + SERVICES）、`--icount` 上）：

| 测试 | 配置 | 结果 | 证据 |
|---|---|---|---|
| stock-s0 | 原厂内核，无模块、无设备，`stock/boot/run-qemu.sh`（Debian QEMU，-smp 2，非 icount） | 冒烟 rc 0；`literpc_connect_server` → NULL（errno 2，`/sys/class/literpc` 不存在）；`lq_open` → NULL（库内重试约 2 s，stderr `lq_get_mgr : Error, no device fd:/dev/lq!`）；native / orig 均 `step1 connect brpc_tracking_svr: NULL`、退出码 4 | `logs/p1-bionic-stock-s0.log` |
| mainline-m0 / -b | 6.12.58-stageb 内核，无模块，vivian-ep | 同上（`lq_open` 重试 1064 ms）；两次串口日志逐字节相同 | `logs/p1-bionic-mainline-m0{,-b}.log` |
| stock-a | 原厂内核 + 13 个原厂模块 + vivian-ep | 当前设备模型已能完成握手与 rpmsg：冒烟 `literpc_connect_server` 得到句柄、`lq_open(TestQueue)` 句柄（e_sz 0x40、e_cnt 8）、`NoSuchQueue` EPERM；native 15 步跑完（退出码 6 = 无 stall 控制文件），orig 退出码 0 | `logs/p1-bionic-stock-a.log` |
| scenario-a / -m0 | P3 场景 payload `psl.ut.variant=vendor`、strace 开 | 契约可用：`ut-results.py extract` 全部段 sha256-ok，strace.raw 2204 行 → strace.norm 267 行（a）；m0 退出码 4 | `logs/p1-bionic-scenario-{a,m0}.log`，`out/bionic/runs/` |
| scenario-a-tc / -dl-tc | 原厂内核 + 原厂模块 + `psl_copro_testctl.ko`；vendor（bionic + 原厂库）对 dl（glibc + pico-copro） | 两者退出码 0，stdout 都与旧 copro-sim `vendor.out` 相同；`ut-results.py compare`：`driver.out IDENTICAL`，`strace.norm` 194 行不同 | `logs/p1-bionic-compare-a.log` |

strace.norm 差异的全部来源【确认】`logs/p1-bionic-compare-a.log`：(1) openat 标志：原厂库打开 `/dev/literpc*`、`/dev/literpc_ctrl0`、`/dev/lq`、sysfs 属性不带 `O_CLOEXEC`（0x2 / 0），pico-copro 带（0x80002 / 0x80000）；目录打开 bionic `opendir` = 0x84000，glibc = 0x84800（多 `O_NONBLOCK`，libc 差异）；(2) sysfs 属性 read 缓冲大小（原厂 32 / 128，pico-copro 127 / 135）；(3) 拆除时服务端接收线程：原厂 `read` → EPIPE，pico-copro `ppoll` → revents 0x8（POLLERR）。屏蔽 (1)(2) 后只剩 (3) 的 3 行；ioctl、/dev/literpc* 读写内容与顺序、/dev/lq 与 mmap 全部相同。

## 5. 给 P3 / 其他负责人

- 场景 payload 的 vendor 变体只需要 payload 里有 `bionic/`（= `out/bionic/root`）：`out/bionic/payload-scenario` 是现成组合；更好的做法是 `userspace/build.sh` 在 `out/bionic/root` 存在时把它拷到 `out/userspace/payload/scenario/bionic`，`run-native.sh --variant vendor` 即可用（属 userspace 负责人）。
- strace（glibc，动态）经加载器 `--library-path` 运行，不把 `LD_LIBRARY_PATH` 传给 bionic 进程；`run-in-root.sh` 另外显式去掉它。被跟踪的还有包装脚本、`chroot`、`psl-logd`：它们的 fd 不在 copro 接口上，`strace-norm.py` 会丢掉。
- 原厂文件只在 `out/bionic/**` 与运行器工作目录（`out/bionic/work/**`）里；源码目录不含原厂内容。
