# P0：原厂 GKI 内核在 QEMU virt 上启动 + 原厂模块加载实验（key: stock-boot）

范围：原厂 Image（`6.12.58-android16-6-maybe-dirty-4k`，固件 6.3.1-b19307）在 QEMU `virt`（TCG，无 KVM）上的启动方式、通用测试 initramfs、GKI/厂商模块在**没有 Vivian 设备**时的加载结果、模块签名规则、PCI/MSI 能力。没有真机；全部结论来自 Docker 内的 QEMU 运行日志（`logs/p0-stock-boot-*.log`）与公开源码。
标记：【确认】= 本任务日志或直接证据；【推断】= 由证据推出但没有直接跑出来。
QEMU：基础镜像里的 Debian `qemu-system-aarch64` 10.0.13（`QEMU emulator version 10.0.13 (Debian 1:10.0.13+ds-0+deb13u1)`）。

---

## 0. 结论

1. 原厂 Image 在 `-M virt,gic-version=3 -cpu max` 下稳定启动到 busybox initramfs。最终一轮（Docker VM 同时被其他会话的内核编译等占满）：默认变体 `Run /init as init process` 在 uptime 1.91 s，/init 自报 3.07 s，整次 QEMU 运行（启动→负载→关机）8.4 s；20 个变体的 uptime_at_init 在 0.99–3.07 s、wall 2.4–8.4 s（不含按设计超时的两个）。中止前那一轮在较空闲时测得 0.86 s / 2.0 s（日志已被本轮覆盖，仅供参考）。TCG 无 icount 时客户机时间随宿主机负载变化。20 种机器/CPU/命令行变体全部能到 userspace。【确认】`logs/p0-stock-boot-01-matrix.log`
2. 通用 initramfs 构建器 `initramfs/build-initramfs.sh` 在原厂内核和两个主线 6.12.58 内核（`out/kernel/base/Image` = `6.12.58-stageb`，`stageA/out/test-kernel/Image` = `6.12.58`）上都验证通过：模块加载、virtio-blk 双向传文件、virtio console、关机退出。【确认】`logs/p0-stock-boot-a-gki-virtio.log`、`-08-m-base.log`、`-08-m-stagea.log`
3. GKI 模块 `rpmsg_ns`、`virtio_rpmsg_bus`、`virtio_pci`（+`virtio_pci_modern_dev`、`virtio_pci_legacy_dev`）、`virtio_blk`、`virtio_console` 在原厂内核上加载并驱动 QEMU 的 virtio-pci 设备（MSI-X 经 GICv3 ITS）。【确认】
4. 厂商叶子模块 `bd_event`、`trace_console`、`hmd_pm`、`copro_pm` 直接加载成功（只带 `O` 污染）。【确认】
5. `qcom_ipc_logging` 与 `pci-msm-drv` 的**真实**依赖链在 virt 上装不上，根因只有一个：`gh_rm_heap_manager` 的 init 向 Gunyah 资源管理器要堆资源失败（`-EINVAL`），其后 `mem_buf_dev → qcom_dma_heaps → minidump → qcom_ipc_logging → crm-v2/qcom_glink → clk-qcom/rproc_qcom_common → pci-msm-drv` 全部级联 "Unknown symbol"。**两者必须换成自写桩**。【确认】`logs/p0-stock-boot-c-pci-msm.log`
6. 去掉这两条链后，`copro_pcie` 仅缺 13 个符号：`ipc_log_context_create/destroy`、`ipc_log_string` 与 10 个 `msm_pcie_*`；`copro_liteipc/virtio/literpc/litequeue`、`time_sync`、`copro_hdma`、`copro_common` 的失败全部是 copro_pcie/copro_liteipc 未加载的级联（另外 `time_sync` 也直接要 `ipc_log_*`）。【确认】`logs/p0-stock-boot-e-copro-order.log`
7. 模块签名：未签名模块可以加载（`sig_enforce=N`，且**不**打 `E` 污染）；但 Android 的 `MODULE_SIG_PROTECT` + `TRIM_UNUSED_KSYMS` 规则限制未签名模块：不得导出已签名 GKI 模块导出的符号（`exports protected symbol`，EACCES），只能导入其他未签名模块的符号或"允许导入表"里的符号（`Protected symbol`，EACCES）。**与模块名无关**（同名的未签名 `virtio_blk` 可以加载，改名的未签名 `virtio_pci` 照样被拒）。签名坏 → EKEYREJECTED；未知密钥 = 视为未签名。【确认】`logs/p0-stock-boot-06-modsig.log`
8. PCI：通用 ECAM 主桥（`pci-host-generic`）枚举正常；MSI-X 与**多消息 MSI**（qemu-xhci 拿到 3 个向量，MME=2 即 4）都经 ITS 送达；128 MiB 64 位可预取 BAR 在 highmem 开/关两种机器上都能分配（512 MiB 的 BAR 在 highmem=off 时放不下）。32 向量 MSI 没有标准 QEMU 设备可测，留到 P1 用 Vivian 模型验证。【确认 3 向量；32 向量为推断】`logs/p0-stock-boot-07-pci-*.log`
9. copro 栈加载顺序与桩清单见 `stock/boot/copro-modules.order`（§7）。probe 还被以下三件事挡住：桩模块（含 CRC 匹配）、DT 里 `bytedance,copro-platform` 节点、ID `1e93:100b` 且 MSI 能力 32 向量的 PCI 端点（P1 设备模型）。【确认】

---

## 1. 最小可靠启动命令

`stock/boot/run-qemu.sh`（宿主机上运行时自动在 `psl-stageb-base:1` 容器里重新执行自己）实际执行：

```
qemu-system-aarch64 -M virt,gic-version=3 -cpu max -smp 2 -m 2G \
  -nodefaults -display none -serial stdio -no-reboot \
  -kernel /fw/boot/boot/kernel -initrd <initramfs.cpio.gz> \
  -append "console=ttyAMA0 earlycon loglevel=8" [设备参数...]
```
外面再套 `timeout -k 5 <秒>`，串口输出去掉 `\r`/NUL 后写日志，末行 `[run-qemu] exit=<rc> wall=<s>s`；日志头记录 QEMU 版本、内核路径与 sha256 前 16 位、完整命令行。

| 选项 | 原因 | 证据 |
|---|---|---|
| `-M virt,gic-version=3` | GICv3 + ITS（`its=on` 是默认）。PCI MSI/MSI-X 需要 MSI 控制器；TCG 下不写 `gic-version` 会得到 GICv2+v2m（也能用，但真机是 GICv3）。 | 【确认】matrix `gic-default`: `GICv2m`；`default`: `GICv3 ITS` |
| 不要 `its=off` | GICv3 无 ITS 时机器没有任何 MSI 控制器：QEMU 直接拒绝 `msi=on` 的设备（"MSI is not supported by interrupt controller"），并把 virtio 设备的 MSI-X 能力去掉，驱动退回 INTx。Vivian 模型要 32 个 MSI，必须有 ITS（或 GICv2m）。 | 【确认】`07-pci-its-off-msi.log`、`07-pci-its-off.log` |
| `-cpu max` | 全部 ARMv8/9 特性（PAC、BTI、SVE/SME、MTE 可选），最接近真 SoC；`cortex-a53/a76`、`neoverse-n2` 也能启动。 | 【确认】matrix `cpu-*` |
| `-smp 2 -m 2G` | 项目上限；内核本身 512 MiB 也能跑。 | 【确认】matrix `mem-512m` |
| `-nodefaults` | 不建默认网卡等设备：Debian 包没有 virtio 网卡的 option ROM，不加时 QEMU 报 `failed to find romfile "efi-virtio.rom"` 并以 1 退出；也避免多余设备进入 PCI 枚举。 | 【确认】`logs/p0-stock-boot-01-nodefaults-check.log` |
| `-display none -serial stdio` | PL011（`ttyAMA0`）接到 stdout。 | 【确认】 |
| `-no-reboot` | 原厂 `CONFIG_PANIC_TIMEOUT=-1`：panic 立即重启。加了它，重启 = QEMU 退出（exit 0）；不加则无限重启（`crash-reset-allowed`：30 s 内启动 9 次直到超时）。 | 【确认】matrix `crash`、`crash-reset-allowed` |
| `console=ttyAMA0` | 内建 `CONFIG_CMDLINE="console=ttynull stack_depot_disable=on cgroup_disable=pressure kasan.stacktrace=off kvm-arm.mode=protected bootconfig"` 且 `CMDLINE_EXTEND=y`：QEMU 的 `-append` 接在后面，最后一个 `console=` 成为 `/dev/console`。不传则内核消息全进 ttynull（日志里一行内核消息都没有），但 /init 仍会自己找到 ttyAMA0 输出报告。 | 【确认】matrix `no-cmdline`（boots=0、init-done）、`console-only` |
| `earlycon` | 无参数时按 DT `/chosen/stdout-path`（`/pl011@9000000`）选 PL011：`earlycon: pl11 at MMIO 0x0000000009000000`，能看到 PL011 驱动 probe 之前的消息。 | 【确认】 |
| `loglevel=8` | KERN_DEBUG 也上串口，模块的调试输出不丢。 | 【确认】 |
| bootconfig | 命令行带 `bootconfig` 但 initrd 没有尾部块时只打一行 `'bootconfig' found on command line, but no bootconfig found`，无害。需要 `androidboot.*` 时用 `stock/boot/mkbootconfig.py` 把 bootconfig 块追加到 initramfs 末尾：`Load bootconfig: 60 bytes 5 nodes`，`/proc/bootconfig` 可读到。 | 【确认】matrix `default`、`bootconfig` |

结束方式（/init 默认 `poweroff -f`）：PSCI SYSTEM_OFF → `reboot: Power down` → QEMU exit 0【确认】。`psl.end=reboot` 同样 exit 0（因 `-no-reboot`）【确认】。`psl.end=halt` → `reboot: System halted`，QEMU 不退出，只能等超时（exit 124），**不要用**【确认】。panic（含 `panic_on_oops`）→ 立即重启 → exit 0【确认】。所以**退出码 0 不代表成功**：判定成功必须看日志里有 `psl-init: done` 且没有 `Kernel panic`。

不建议的变体：`virtualization=on`（EL2）会初始化 pKVM（`kvm [1]: Protected hVHE mode initialized successfully`，保留 18 MiB，启动变慢），对本项目无用；默认 EL1 时只打 `KVM is not available. Ignoring kvm-arm.mode` 与 `kvm [1]: HYP mode not available`【确认】。`secure=on` 能启动但无收益【确认】。

KASAN HW tags：只有 `-M virt,...,mte=on` 时才启用（`kasan: KernelAddressSanitizer initialized (hw-tags, mode=sync, vmalloc=on, stacktrace=off)`，`MTE: enabled in synchronous mode at EL1`），启动更慢（同一轮里 mte 2.97 s，紧挨着运行的 default 1.98 s；default 后来重跑时因负载更高为 3.07 s）；默认（无 MTE）时 KASAN 静默关闭，没有告警。P3 差分测试时可用 `mte=on` 让原厂模块的越界访问直接报出来。【确认】matrix `mte`
其他启动告警：`** trace_printk() being used. Allocating extra memory. **` 横幅（内核内建代码用了 trace_printk，属原厂构建本身）、`cacheinfo: Unable to detect cache hierarchy`；无 WARNING/Oops。【确认】
原厂 printk 前缀带厂商格式 `(<cpu>)[<pid>|<comm>]`，RTC 可用后还多一个 `[hh:mm:ss]` 墙钟字段，解析日志时要注意。【确认】

---

## 2. 通用 initramfs：`initramfs/build-initramfs.sh`（下一阶段的接口）

§2.1–2.6 描述脚本行为（源码在 `initramfs/`、`stock/boot/run-qemu.sh`），§2.7 是在三个内核上的实测【确认】。

〔2026-12-10 P1 infra 修订〕新增：常驻 `mdev -d`（晚注册的设备节点在 payload 运行期间出现）、`psl.mdev` / `psl.norandmaps`、`-L/-B`（`/payload/lib` 放 glibc 加载器与库）、`psl-waitfor` / `psl-dynrun`、`cpio --reproducible`（两次构建逐字节相同）、参考模式（§2.8）。`-o/-m/-p/-c` 与 `PSL` 段标记不变，旧调用方无需修改（`kernel/test/smoke.sh` 复跑 PASS：`logs/p1-infra-smoke-{base,debug}.log`）。P1 启动运行器见 `stock/bringup/README.md`。

### 2.1 构建

```
initramfs/build-initramfs.sh -o OUT.cpio.gz [-m MODULES.list] [-p PAYLOAD_DIR] [-L ELF]... [-B ELF]... [-c gzip|lz4|none]
```
- 宿主机或容器里都能运行（宿主机上自动 `drun`；此时 `-o/-m/-p` 必须在 `stageb-qemu` 之下）。
- `-m`：模块清单，每行 `<容器路径.ko> [insmod 参数...]`，`#` 开头为注释，按行序加载。路径：`/fwfs/...`（原厂 vendor_dlkm/system_dlkm，只读）、`/fw/...`（原厂 boot 镜像，如 vendor_boot ramdisk）、`/stageb/...`（自己的构建）；相对路径按 `/stageb` 解释。清单里有 `/fw`、`/fwfs` 的模块时，`-o` 必须在 `/stageb/out/` 下（脚本强制）。
- `-p`：目录整体拷进 `/payload`；`/payload/run.sh` 在模块加载后运行。
- `-L ELF`（可重复）：把动态链接 aarch64 ELF 的库闭包（`ldd` 在 `psl-stageb-base:1` 容器里解析，即 Debian trixie glibc 2.41：`ld-linux-aarch64.so.1`、`libc.so.6` …）拷进 `/payload/lib`，ELF 本身不拷；`-B ELF` 同上并把 ELF 拷到 `/payload/bin/`。ELF 可以是 `stageb-qemu` 下的宿主机路径或容器路径（如 `/usr/bin/strace`）。`/payload/lib/ld-linux-aarch64.so.1` 存在时镜像里另有 `/lib/ld-linux-aarch64.so.1 -> /payload/lib/ld-linux-aarch64.so.1`（payload 程序 exec 的动态子进程的 PT_INTERP 能解析）。〔2026-12-10 新增〕
- 内容：busybox-static（全部 applet 链接）、`/init`、`/bin/psl-waitfor`、`/bin/psl-dynrun`（2026-12-10 新增）、`/bin/kmodload`（`finit_module` 只调用一次；busybox insmod 失败后会再用 `init_module` 重试一次，导致 init 函数跑两遍、错误打两遍）、`/bin/psl-state`、`/bin/psl-pci`、`/modules/NNN-<名字>.ko` 与 `/modules/modules.list`、`/payload`。
- 可复现：固定 mtime（`SOURCE_DATE_EPOCH`，默认 1700000000；宿主机上运行时现在会传进容器，以前不传）、排序、`cpio --reproducible`（inode/设备号重编号，以前没有，所以两次构建的 cpio 不同）、`--owner 0:0`、`gzip -n`、`umask 022`。日志末行打印输出的 sha256。同一输入两次构建逐字节相同、换 `SOURCE_DATE_EPOCH` 则不同【确认】`logs/p1-infra-initramfs-repro.log`；含 13 个原厂模块的 P1-0 initramfs 两次运行 sha256 相同（`79959a99…`，`logs/p1-infra-p10-baseline{,-b}.log` 头部）。lz4 用 legacy 帧（内核只认这个）。

### 2.2 启动

```
stock/boot/run-qemu.sh -i INITRD -l LOG [-k KERNEL] [-a "追加命令行"] [-t 秒] [-M machine] [-c cpu] [-m mem] [-s smp] [-- 额外 QEMU 参数...]
```
默认内核 = 原厂 Image（按路径引用，不复制）；`-k` 可给任意宿主机路径（自动只读挂载）。额外参数里的宿主机路径若在 `stageb-qemu` 下会自动换成 `/stageb/...`。环境变量 `QEMU_BIN` 可换成 P1 的固定版本 QEMU，`NO_DEFAULT_CMDLINE=1` 只用 `-a`。

### 2.3 /init 做什么

1. 挂 `proc`、`sysfs`，`/dev`、`/run`、`/tmp` 用 tmpfs（原厂没有 `DEVTMPFS`，主线测试内核也关掉了）。
2. 手工 `mknod` null/console/zero/full/random/urandom/kmsg/tty/ptmx，再 `mdev -s` 按 `/sys/dev/{char,block}` 补全；挂 devpts、debugfs。每加载一个模块、payload 结束后都再跑一次 `mdev -s`，模块新建的设备节点会出现（快照因此不依赖守护进程的时序）。
3. stdout/stderr 切到真串口（`psl.console=` 或 `/proc/consoles` 里第一个非 ttynull 的，再退回 ttyAMA0）。〔2026-12-10 新增〕然后按 `psl.norandmaps` 写 `randomize_va_space`，并在模块加载**之前**起常驻 `mdev -d -f`（后台作业，监听 uevent netlink，先补扫一遍 /sys，再对每个 add/remove 建/删节点；需要 `CONFIG_NET`，原厂与 stageb 内核都有）。守护进程起不来时打印原因并退回只扫描。控制台行 `psl-init: settings: mdev=daemon pid=N randomize_va_space=V`。原厂 copro_litequeue 的 `/dev/lq`（insmod 后约 78 s 才注册）因此在 payload 运行期间出现【确认】`logs/p1-infra-p10-baseline.log`：`bringup: devnode /dev/lq present at uptime=81.23 (t+78s)`；以前要等 payload 结束（`logs/critic-emu-p10-noicount.log`）。
4. 按 `modules.list` 顺序用 `kmodload` 加载，每个模块后台运行、带超时；记录返回码、errno 与该模块引起的新 dmesg 行；向 `/dev/kmsg` 写 `psl-init: >>> insmod N name` 标记。
5. 运行 `sh /payload/run.sh`（可选超时）。
6. 输出分段报告，然后 `poweroff -f`。

### 2.4 内核命令行选项（`run-qemu.sh -a` 传入）

| 选项 | 默认 | 含义 |
|---|---|---|
| `psl.console=ttyAMA0` | 自动 | 报告输出到哪个 tty |
| `psl.end=poweroff\|reboot\|halt\|shell` | poweroff | 结束动作；`shell` = 串口上交互 shell（需要交互终端，自动化里别用） |
| `psl.stop_on_fail=1` | 0 | 第一个模块失败后停止加载 |
| `psl.settle=MS` | 100 | 每次 insmod 后等多久再收集 dmesg |
| `psl.insmod_timeout=S` | 60 | 单个 insmod 超时；超时记 rc=124，进程留在内核里，流程继续 |
| `psl.payload_timeout=S` | 0（不限） | payload 超时后 kill -9 |
| `psl.state=0` | 1 | 不输出 `STATE *` 段 |
| `psl.quiet_report=0` | 1 | 输出报告时不把控制台 loglevel 降到 1（默认降，避免内核消息插进段落） |
| `psl.mdev=daemon\|scan` | daemon | 〔2026-12-10〕daemon：常驻 `mdev -d` + 各次 `mdev -s`；scan：只扫描（旧行为，晚注册的节点要到 payload 之后才出现） |
| `psl.norandmaps=1` | 0 | 〔2026-12-10〕模块与 payload 之前写 0 到 `/proc/sys/kernel/randomize_va_space`。参考运行应改用内核选项 `norandmaps`（连 /init 也覆盖，§2.8） |

### 2.5 输出格式（串口日志）

- `psl-init: ...` 开头的行：进度。成功跑完一定有最后一行 `psl-init: done: modules ok=N failed=M payload_rc=R`。
- 分段：`-----BEGIN PSL <名字>-----` … `-----END PSL <名字>-----`，用 `initramfs/psl-section.sh LOG` 列出段名，`psl-section.sh LOG 名字` 取正文。顺序：
  - `PAYLOAD`：payload 的 stdout/stderr（在其他段之前，payload 运行时输出）
  - `SUMMARY`：`kernel=`、`uptime_at_init=`、`modules_tried/ok/failed=`、`payload_rc=`（无 payload 为 `none`）、`tainted=`，〔2026-12-10〕新增 `randomize_va_space=`、`mdev=daemon(<pid>,alive|dead)` / `mdev=scan(none)`
  - `MDEV-LOG`（〔2026-12-10〕仅当常驻 mdev 有输出时）：它的 stdout/stderr
  - `MODULES`：每模块一行 TSV：序号、文件名、字节数、sha256 前 16 位、rc、结果（`OK` / `FAIL errno=N (文字)` / `TIMEOUT...`）、源路径、参数
  - `MODULE-DMESG NNN-<名字>.ko`：该模块加载期间新增的内核消息（`dmesg -r`，保留 `<级别>` 前缀）
  - `NEW-AFTER-MODULES`：加载前后对比新增的 `/sys/bus`、`/sys/class`、platform/PCI 驱动与设备、`/sys/module`、debugfs 顶层、`/proc` 顶层、`/proc/devices`、`/proc/misc`、`/dev` 节点（连续编号的长序列折叠成 `名字<N> xK`）
  - `STATE <名字>`（`psl-state` 输出）：`PROC-MODULES`、`MODULE-TAINTS`、`TAINTED`、`PROC-DEVICES`、`PROC-MISC`、`PROC-INTERRUPTS`、`PROC-IOMEM`、`PCI-DEVICES`（BDF、ID、class、驱动、irq、MSI 向量、BAR）、`PCI-CAPS`（`psl-pci`：能力链与 MSI/MSI-X 解码）、`PCI-DRIVERS`、`PLATFORM-DEVICES`、`PLATFORM-DRIVERS`、`VIRTIO-DEVICES`、`RPMSG-DEVICES`、`SYS-BUS`、`SYS-CLASS`、`DEV`
  - `DMESG`：完整内核日志
- `kmodload` 返回：0 成功；1 内核拒绝（打印 errno）；2 用法/打不开文件；init 记超时为 124。常见 errno：2 ENOENT = 有未解析符号（dmesg `Unknown symbol`）；13 EACCES = GKI 符号保护；22 EINVAL = CRC 不符或 init 返回 -EINVAL；8 ENOEXEC = vermagic 不符；129 EKEYREJECTED = 签名验证失败；17 EEXIST = 已加载。

### 2.6 payload 的运行环境

`sh /payload/run.sh`，cwd 为 `/`，`PATH=/bin`（busybox 全部 applet），以 root 运行，stdout 在串口上并被包在 `PAYLOAD` 段里。〔2026-12-10〕`/payload/lib` 存在时环境里有 `PSL_LIB=/payload/lib`（**不**设全局 `LD_LIBRARY_PATH`，免得同一 payload 里的 bionic linker 看到 glibc 库）。动态 glibc 程序的运行方式：`/payload/lib/ld-linux-aarch64.so.1 --library-path /payload/lib /payload/bin/prog 参数…`，等价的 `psl-dynrun /payload/bin/prog 参数…`；程序自己再 exec 动态子进程时（如 `strace -f prog`），给那条命令加 `LD_LIBRARY_PATH=/payload/lib`（PT_INTERP 经 `/lib/ld-linux-aarch64.so.1` 符号链接解析）。`dlopen` 按 `--library-path` 搜索【确认】`logs/p1-infra-initramfs-icount.log`（`dynhello: glibc 2.41 dlopen(libc.so.6)=ok`、`direct-exec: rc=0`）。`psl-waitfor [-q] PATH [秒]`（默认 30 s 客体时间，10 ms 步进）等文件/设备节点出现，打印 `psl-waitfor: PATH present after N.NN s` 或超时，返回 0/1。自己 `mknod` 的 payload 要先 `rm -f`（常驻 mdev 可能已建好同名节点，`kernel/test/smoke-payload.sh` 就是这样做的），或干脆用 `psl-waitfor` 等节点。可用工具：`kmodload FILE.ko [参数]`（payload 自己再加载模块）、`psl-state [标签]`（随时打一份状态快照，段名带标签，例如前后对比）、`psl-pci [BDF...]`（PCI 能力解码）。把文件送回宿主机：打印到串口，或者写到 virtio-blk 磁盘（示例：`stock/boot/payloads/a-gki-virtio/run.sh` + `lib.sh` 的 `virtio_io_files`/`virtio_io_check`，在 `/dev/vdb` 上写 tar，宿主机 `tar -x`）。

### 2.7 已验证

| 内核 | 日志 | 结果 |
|---|---|---|
| 原厂 GKI `6.12.58-android16-6-maybe-dirty-4k` | `logs/p0-stock-boot-a-gki-virtio.log` 等全部 | 7 个 GKI 模块全部 OK；virtio-blk 读写、hvc0、virtserialport 宿主机侧核对通过【确认】 |
| 主线 `6.12.58-stageb`（`out/kernel/base/Image`，sha256 fa6ef080…） | `logs/p0-stock-boot-08-m-base.log` | 同一 payload，自建的 7 个模块全部 OK，宿主机核对通过【确认】 |
| 主线 `6.12.58`（`stageA/out/test-kernel/Image`，sha256 7c3e5bc6…） | `logs/p0-stock-boot-08-m-stagea.log` | virtio 驱动内建，加载其 `virtio_blk.ko`（复制到 `out/stock-boot/m-stagea-mods/`，因为构建器只认 `/stageb`、`/fw`、`/fwfs` 下的路径），宿主机核对通过，virtio-rng 由内建驱动绑定【确认】 |
| 〔2026-12-10〕原厂 GKI + 13 个 copro 模块 + vivian-ep（`stock/bringup/run-stock.sh --icount`） | `logs/p1-infra-p10-baseline.log` | 常驻 mdev：`/dev/lq` 在 payload 期间出现（t+78 s）；两次运行串口日志与 transcript 逐字节相同【确认】 |
| 〔2026-12-10〕主线 `6.12.58-stageb`（新 Image `08bb4f0f…`），`initramfs/test/run-tests.sh` | `logs/p1-infra-initramfs-{repro,icount,aslr,scan}.log` | repro：两次构建相同；icount：`/dev/psl_late`（insmod 后 3 s 注册）2.78 s 后出现、rmmod 后消失，auxiliary 绑定，`/payload/lib` 动态程序（psl-dynrun、dlopen、直接 exec），norandmaps 下两次运行布局相同；aslr：`randomize_va_space=2`、布局不同；scan（`psl.mdev=scan` 反例）：节点在 payload 期间**不**出现【确认】 |

### 2.8 参考模式（norandmaps，2026-12-10 新增）

要求逐字节可比的参考运行（P1 bring-up、P3 差分）同时满足：QEMU `-icount shift=0,sleep=off -smp 1 -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm` + `-smp 1` 的 DTB（`out/dts/virt-copro-smp1.dtb`）、内核选项 `norandmaps`（用户态 ASLR 关：pico-copro 的 LiteRPC seqno 用 `CLOCK_MONOTONIC ^ pthread_self()` 播种，后者受 ASLR 影响）、固定 initramfs（`SOURCE_DATE_EPOCH`，§2.1）。`stock/bringup/run-{stock,mainline}.sh --icount` 一次给齐这些参数；不能改命令行时用 `psl.norandmaps=1`（只覆盖 /init 之后启动的进程）。

示例与证据【确认】：
```
stock/bringup/run-stock.sh --icount --log p1-infra-p10-baseline --wait 140 --transcript logs/p1-infra-p10-baseline.transcript
initramfs/test/run-tests.sh icount      # 主线：两次运行 dynhello 的 stack/heap/main/printf 地址相同（layout-equal: yes）
initramfs/test/run-tests.sh aslr        # 同一 payload 不加 --icount：randomize_va_space=2，layout-equal: no
```
`SUMMARY` 段的 `randomize_va_space=` 与 `psl-init: settings:` 行记录本次的模式。

---

## 3. 模块实验总表（无 Vivian 设备，QEMU 自带 DT）

"污染"：原厂内核 `/proc/sys/kernel/tainted`，4096 = `O`（out-of-tree）。表中加载结果与内核消息均【确认】（所列日志）；misc 设备 `logmgr`/`trace_policy` 归 trace_console 是按模块字符串判断【推断】。

| 模块 | 来源 | 结果 | 原因 / 现象 | 日志 |
|---|---|---|---|---|
| rpmsg_ns | system_dlkm（签名） | OK | 注册 rpmsg driver `rpmsg_ns` | a、d、e |
| virtio_rpmsg_bus | system_dlkm（签名） | OK | 注册 virtio driver；无 virtio rproc 设备则不绑定 | a、d、e |
| virtio_pci_modern_dev / _legacy_dev / virtio_pci | system_dlkm（签名） | OK | 绑定 QEMU virtio-pci 设备，MSI-X 经 ITS | a |
| virtio_blk | system_dlkm（签名） | OK | `/dev/vda`(ro)、`/dev/vdb` 读写正常 | a |
| virtio_console | system_dlkm（签名） | OK | `/dev/hvc0`、`/dev/vport2p1`（name=psl.out）写出到宿主机文件 | a |
| （virtio-rng-pci） | — | 无驱动 | 原厂 `HW_RANDOM_VIRTIO` 未开，设备只被枚举 | a、07 |
| bd_event | vendor_dlkm | OK | debugfs `bevent`；`[STARTUP.Kernel.ModuleLoad] bd_event Load!` | b1、d、e |
| trace_console | vendor_dlkm | OK | netlink 协议 27、debugfs `trace_console`、misc `/dev/logmgr`、`/dev/trace_policy`；参数 `enable_debugfs=Y`、`enable_netlink=Y` | b1、d、e |
| hmd_pm | vendor_dlkm | OK | platform driver `hmd_power_manager`（无设备） | b1、d、e |
| copro_pm | vendor_dlkm | OK | platform driver `copro-pm`（无设备） | b1、d、e |
| debug_symbol、qcom-scm、secure_buffer、gh_arm_drv、gh_dbl、gh_msgq、gh_rm_drv、mem-prot、gh_mem_notifier、msm_dma_iommu_mapping、deferred-free-helper、smem、proxy-consumer、debug-regulator、gdsc-regulator、icc-clk、pinctrl-msm、pcie-pdc、qcom_smd | vendor_boot / vendor_dlkm | OK | 只注册驱动，无匹配节点（`DebugSymbol: cannot get compatible node` 等） | b2、c、d |
| gh_rm_heap_manager | vendor_boot | **FAIL EINVAL** | `gh_rm_vm_get_hyp_res: GET_HYP_RESOURCES failed with err: -22` → `gh_rm_heap_manager_init: failed to get hypervisor heap resources -22`（没有 Gunyah） | b2、c、d |
| mem_buf_dev | vendor_boot | FAIL ENOENT | `Unknown symbol gh_rm_heap_memlend_prealloc`、`gh_rm_heap_shrink` | b2、c、d |
| qcom_dma_heaps | vendor_boot | FAIL ENOENT | 缺 11 个 `mem_buf_*` | b2、c、d |
| minidump | vendor_boot | FAIL ENOENT | `Unknown symbol qcom_is_dma_buf_file` | b2、c、d |
| qcom_ipc_logging | vendor_boot | FAIL ENOENT | `Unknown symbol msm_minidump_add_region`、`msm_minidump_enabled` → **用桩** | b2、c、d |
| crm-v2、qcom_glink、qcom_glink_smem | vendor_boot / vendor_dlkm | FAIL ENOENT | 缺 `ipc_log_*`（glink_smem 另缺 `qcom_glink_native_*`） | c、d |
| clk-qcom | vendor_boot | FAIL ENOENT | 缺 `crm_*`、`msm_minidump_*` | c、d |
| rproc_qcom_common | vendor_dlkm | FAIL ENOENT | 缺 `qcom_glink_smem_*`、`qcom_glink_ssr_notify` | c、d |
| pci-msm-drv | vendor_dlkm | FAIL ENOENT | 缺 `crm_*`、`ipc_log_*`、`qcom_clk_dump`、`qcom_register_early_ssr_notifier`、`qcom_unregister_ssr_notifier` → **用桩** | c、d |
| copro_pcie | vendor_dlkm | FAIL ENOENT | 恰好 13 个：`ipc_log_string`、`ipc_log_context_create`、`ipc_log_context_destroy`、`msm_pcie_{err_handler_register,err_handler_unregister,config_access,remove_ep,register_event,deregister_event,pm_control,rescan_ep,get_link_status,do_recovery}` | d、e |
| copro_liteipc | vendor_dlkm | FAIL ENOENT | 缺 9 个 `copro_pci_*`/`copro_cons_*`/`copro_buffer_*`（级联） | d、e |
| copro_virtio | vendor_dlkm | FAIL ENOENT | 缺 `copro_pci_*`、`copro_cons_*`、`copro_buffer_*`、`request_ipc_channel`、`release_ipc_channel`、`copro_ipc_*`（级联）；它从 GKI `virtio_rpmsg_bus` 导入的 `__rpmsg_create_channel` 解析成功（在允许导入表里） | d、e |
| copro_literpc | vendor_dlkm | FAIL ENOENT | 只缺 `copro_pci_get_stall`（级联） | d、e |
| copro_litequeue | vendor_dlkm | FAIL ENOENT | 缺 `copro_pci_*`、`copro_cons_*`、`copro_buffer_*`、`lite_ipc_{send,init,register_msg_cb,deinit}`（级联） | d、e |
| time_sync（参考） | vendor_dlkm | FAIL ENOENT | 缺 `ipc_log_context_create`、`ipc_log_string`（桩）+ `lite_ipc_*`（级联） | d、e |
| copro_hdma（参考） | vendor_dlkm | FAIL ENOENT | 缺 7 个 `copro_*`（级联） | d、e |
| copro_common（参考） | vendor_dlkm | FAIL ENOENT | 只缺 `lq_open`（copro_litequeue） | d、e |

sysfs/procfs 影响（无 Vivian 设备时，`NEW-AFTER-MODULES` 与 payload `d-copro`）：只有上表 OK 的模块留下 `/sys/module/*`、platform driver（全部未绑定）、debugfs `bevent`、`trace_console`、misc 设备 `logmgr`、`trace_policy`；没有 copro 字符设备/类。失败的模块不留痕迹。PCI 总线上只有主桥 `1b36:0008`。污染：`tainted=4096`（`O`），每个厂商模块 `/sys/module/<m>/taint = O`；GKI 模块无污染。【确认】`logs/p0-stock-boot-e-copro-order.log`

真实依赖闭包（modinfo `depends=`，`stock/boot/modclosure.py`）：8 个 copro 模块共 44 个模块、0 缺失；其中 19 个失败。vendor_dlkm 与 vendor_boot ramdisk 的同名文件逐字节相同。【确认】

---

## 4. 模块签名与 MODULE_SIG_PROTECT（实验 06）

配置：`MODULE_SIG=y`、无 `MODULE_SIG_FORCE`、`MODULE_SIG_PROTECT=y`（`MODULE_SIG_PROTECT_LIST` 指向一份"其导出符号受保护的已签名模块名单"）、`TRIM_UNUSED_KSYMS=y`、`MODVERSIONS=y` + `EXTENDED_MODVERSIONS=y` + `BASIC_MODVERSIONS=y`、`GENDWARFKSYMS=y`。【确认】原厂 config
签名概况（不含签名者信息）：system_dlkm 85 个模块全部签名，每个模块**两层**签名、两层内容不同，外层 sha256，单一密钥；vendor_dlkm 387 个、vendor_boot ramdisk 385 个全部未签名。【确认】`06-modsig.log` 尾部 HOST SURVEY

| 变体（由 `stock/boot/mksigtests.py` 生成，只在 `out/`） | 结果 | 内核消息 |
|---|---|---|
| 原版签名 GKI 模块 | OK | — |
| 去掉外层签名、保留内层（`sig1-rpmsg_ns`） | OK | 内核只看最后一层 |
| 签名保留、改一字节（`tampered-rpmsg_ns`） | EKEYREJECTED(129) | 无（不受 sig_enforce 影响，坏签名一律拒绝） |
| 全部签名去掉（`unsigned-rpmsg_ns`）、外加去掉 intree（`unsigned-oot-`）、用未知密钥重签（`resigned-`） | EACCES(13) | `rpmsg_ns: exports protected symbol rpmsg_ns_register_device`（未知密钥 = 未签名） |
| 未签名 `virtio_rpmsg_bus` | EACCES | `Protected symbol: rpmsg_ns_register_device (err -13)`（导入受保护符号） |
| 未签名 `virtio_pci`、改名 `virtio_pcx` | EACCES | `Protected symbol: vp_modern_probe (err -13)` 等 |
| 未签名 `virtio_blk`、`virtio_console`（只导入允许的内建符号，同名 GKI 模块） | **OK** | 无污染 |
| 未签名 `9pnet`、去 intree、改名 `9pnex` | EACCES | `exports protected symbol p9_client_cb` |
| 未签名厂商模块用未知密钥签（`resigned-bd_event`） | OK | 仍是 `O` |
| 厂商模块 vermagic 版本号改为 6.12.59 | OK | MODVERSIONS 下 vermagic 只比较第一个空格之后的部分 |
| vermagic 标志 `SMP`→`SMQ` | ENOEXEC(8) | `version magic '... SMQ preempt ...' should be '... SMP preempt ...'` |
| 改 `__versions`（基本表）第一个 CRC | OK | 有扩展表时内核只查扩展表【推断，与结果一致】 |
| 改 `__version_ext_crcs` 第一个 CRC | EINVAL(22) | `icc_clk: disagrees about version of symbol devm_kmalloc` |
| 厂商模块加 `intree=Y` | OK | 不再打 `O` 污染 |

规则（ACK 6.12 `kernel/module/main.c` 与上表一致）【确认】：
1. `sig_ok` 只在签名能用内建密钥验证时为真；没有签名或密钥未知 → 未签名，照常加载；签名存在但验证失败 → 拒绝。
2. `MODULE_SIG_PROTECT` 下未签名模块**不打 `E` 污染**（`/proc/sys/kernel/tainted` 只有 `O`，`sig_enforce=N`）。
3. 未签名模块不能导出 `protected_symbol_exports`（名单内已签名模块的导出）里的符号 → `exports protected symbol`，EACCES。
4. 未签名模块只能导入：其他未签名模块导出的符号，或"允许导入表"（`permitted_symbol_imports`，即 GKI ABI 符号表）里的符号；否则 `Protected symbol: X (err -13)`。**这对 vmlinux 的导出同样适用**。
5. 模块名不参与判断。之前"同名受保护模块被 EPERM 拒绝"的说法不对：错误码是 EACCES(13)，原因是符号。

对后续阶段的含义：P2 的自写驱动若要在原厂内核上加载（P3 差分），只能用允许导入表里的符号（兄弟任务 `out/modbuild/stock-permitted-imports.txt`，10245 个），不能导出与 GKI 已签名模块重名的符号，不能导入 `rpmsg_ns_register_device`、`vp_modern_*` 这类 GKI 模块私有导出；CRC 必须与原厂一致。桩模块导出的 `ipc_log_*`、`msm_pcie_*` 原本就由未签名厂商模块导出，不受保护（`stock-module-exports.tsv` 中 `unsigned_may_export=1`）。【确认规则；对自写驱动的影响为推断】

---

## 5. PCI（实验 07 与 a）

设备：两个 `ivshmem-plain`（BAR2 = 64 位可预取，大小 = 后端内存：128 MiB 与 512 MiB）、`qemu-xhci,msi=on,msix=off`（纯 MSI，16 向量能力）、`virtio-rng-pci`；不加载任何模块（ECAM 主桥、PCIe 端口服务、xhci-pci 都是内建）。

| 项 | 结果 | 证据 |
|---|---|---|
| 主桥 | `pci-host-generic 4010000000.pcie: ECAM at [mem 0x4010000000-0x401fffffff] for [bus 00-ff]`；窗口 IO `0x3eff0000`、MEM32 `0x10000000-0x3efeffff`、MEM64 `0x8000000000-0xffffffffff`。highmem=off 时 ECAM 换到 `0x3f000000`（bus 00-0f），没有 MEM64 窗口 | 【确认】`07-pci-gicv3.log`、`07-pci-highmem-off.log` |
| 枚举 | `1b36:0008` 主桥 + 全部 QEMU 设备，资源分配正常 | 【确认】 |
| MSI-X | virtio-blk/console 经 `ITS-PCI-MSIX-*` 收到中断 | 【确认】`a-gki-virtio.log` |
| 多消息 MSI | xhci（`0000:00:04.0`）：`MSI@0x70 enabled=1 capable=16 (MMC=4) enabled_vectors=4 (MME=2) 64bit=1 maskable=0 addr=0x0000000008090040 data=0x0`（地址 = ITS 的 GITS_TRANSLATER），`msi_irqs` 3 个，`ITS-PCI-MSI-0000:00:04.0` | 【确认】`07-pci-gicv3.log` |
| GICv2m 下多消息 MSI | 同样 3 个向量，地址 `0x08020040`、data `0x50`（SPI 80 起），`GICv2m-PCI-MSI-0000:00:04.0` | 【确认】`07-pci-gicv2m.log` |
| 无 ITS 的 GICv3 | QEMU 拒绝 `msi=on`（`MSI is not supported by interrupt controller`，exit 1）；`msi=auto` 时 xhci 无 MSI 能力、走 INTx（`GICv3 35 Level xhci-hcd:usb1`），virtio-rng 的 MSI-X 能力和 MSI-X BAR 也被 QEMU 去掉 | 【确认】`07-pci-its-off-msi.log`、`07-pci-its-off.log` |
| 128 MiB 64 位 BAR | highmem 开：`BAR 2 [mem 0x8020000000-0x8027ffffff 64bit pref]: assigned`；highmem=off：`BAR 2 [mem 0x10000000-0x17ffffff 64bit pref]: assigned`（落在 32 位窗口） | 【确认】 |
| 512 MiB 64 位 BAR | highmem 开：`0x8000000000-0x801fffffff`；highmem=off：`BAR 2 [mem size 0x20000000 64bit pref]: can't assign; no space` | 【确认】`07-pci-highmem-off.log` |
| 32 向量 MSI | 未测：没有标准 QEMU 设备宣告 32 个 MSI 向量（xhci 上限 16，且驱动只要 CPU 数+1 个）。ITS 与 GICv2m 都声明 `MSI_FLAG_MULTI_PCI_MSI`（见 `p0-dep-copro_pcie.md`），预期可行；P1 设备模型 + 桩到位后用 copro_pcie 实测 | 【推断】 |

对 P1 设备模型：必须在 `gic-version=3`（ITS 开）或 GICv2m 的机器上实例化（否则 QEMU 的 `msi_init` 失败）；BAR4 128 MiB 用 64 位可预取或 32 位均可放下；BAR0/BAR2 很小，无压力。【确认/推断见上】

---

## 6. 实验脚本与日志索引

全部在 `stock/boot/`，`run-all.sh` 依次运行 01–08（本轮 21:47:53Z–21:55:05Z，约 7 分钟，Docker VM 有负载），控制台输出在 `logs/p0-stock-boot-run-all.log`。

| 脚本 | 内容 | 日志 |
|---|---|---|
| `01-boot-matrix.sh [变体]` | 20 个变体：GIC/ITS/highmem/EL2/EL3/MTE/CPU/内存/命令行/bootconfig/结束方式/panic；外加 `nodefaults-check` | `p0-stock-boot-01-<变体>.log`，汇总 `-01-matrix.log`，`-01-nodefaults-check.log` |
| `02-gki-virtio.sh` | GKI virtio/rpmsg 模块 + virtio-blk/console/rng | `-a-gki-virtio.log`（尾部 HOST CHECK） |
| `03-vendor-leaf.sh` | b1 叶子模块；b2 qcom_ipc_logging 真实闭包 | `-b1-vendor-leaf.log`、`-b2-ipc-logging.log` |
| `04-pci-msm-chain.sh` | pci-msm-drv 真实闭包（30 个） | `-c-pci-msm.log` |
| `05-copro.sh [d\|e]` | d：copro 栈真实闭包（44 个）；e：按 `copro-modules.order`、不带桩 | `-d-copro-real.log`、`-e-copro-order.log` |
| `06-modsig.sh` | 签名/保护/vermagic/CRC 变体 | `-06-modsig.log`（尾部 HOST SURVEY） |
| `07-pci.sh [变体]` | PCI 枚举、BAR、MSI/MSI-X | `-07-pci-{gicv3,highmem-off,gicv2m,its-off-msi,its-off}.log` |
| `08-mainline.sh [base\|stagea]` | 构建器在两个主线内核上的验证 | `-08-m-base.log`、`-08-m-stagea.log` |
| `lib.sh` | `run_exp`（构建+启动+摘要，环境变量 `EXP_KERNEL`、`EXP_MACHINE`、`EXP_TIMEOUT`）、`closure_list`、`virtio_io_files`、`virtio_io_check` | — |
| `modclosure.py` | modinfo `depends=` 闭包与加载顺序 | — |
| `mksigtests.py`、`mkbootconfig.py` | 签名变体；bootconfig 尾部块 | — |

---

## 7. copro 栈：模块清单、顺序、桩，以及还挡住 probe 的东西

`stock/boot/copro-modules.order` 可直接作为构建器 `-m` 清单（`#STUB`/`#OPT` 行是注释，调用方用 sed 替换/启用；文件头有示例）。顺序 = 原厂加载顺序（`stageA/logs/stock-dryrun-order.txt`）中的相对顺序，满足全部 `depends=`：

| # | 模块 | 路径 | 备注 |
|---|---|---|---|
| 1 | **桩** qcom_ipc_logging | — | 导出 `ipc_log_context_create`(0x946a038b)、`ipc_log_context_destroy`(0x059e503c)、`ipc_log_string`(0x5feed93c)；使用者 copro_pcie、time_sync |
| 2 | rpmsg_ns | `/fwfs/system_dlkm/lib/modules/rpmsg_ns.ko` | 签名 GKI |
| 3 | virtio_rpmsg_bus | `/fwfs/system_dlkm/lib/modules/virtio_rpmsg_bus.ko` | 签名 GKI；copro_virtio 用其 `__rpmsg_create_channel` |
| 4 | **桩** pci-msm-drv | — | 导出 `msm_pcie_register_event`(0x7eabc06f)、`deregister_event`(0x7eabc06f)、`err_handler_register`(0xa10e827c)、`err_handler_unregister`(0x5c54a68b)、`config_access`(0x3b0f26fa)、`remove_ep`(0x5c0037fa)、`rescan_ep`(0x5c0037fa)、`pm_control`(0x5df79c99)、`get_link_status`(0xdac9fc43)、`do_recovery`(0x36286860)；probe 只要求 `register_event` 与 `err_handler_register` 返回 0（`p0-dep-copro_pcie.md`） |
| 5 | bd_event | `/fwfs/vendor_dlkm/lib/modules/bd_event.ko` | |
| 6 | hmd_pm | `/fwfs/vendor_dlkm/lib/modules/hmd_pm.ko` | |
| 7 | copro_pm | `/fwfs/vendor_dlkm/lib/modules/copro_pm.ko` | |
| 8 | trace_console | `/fwfs/vendor_dlkm/lib/modules/trace_console.ko` | |
| 9 | copro_pcie | `/fwfs/vendor_dlkm/lib/modules/copro_pcie.ko` | |
| 10 | copro_literpc | `/fwfs/vendor_dlkm/lib/modules/copro_literpc.ko` | |
| 11 | copro_liteipc | `/fwfs/vendor_dlkm/lib/modules/copro_liteipc.ko` | |
| (12) | time_sync | `/fwfs/vendor_dlkm/lib/modules/time_sync.ko` | 可选（`#OPT`），也要桩 1 |
| 13 | copro_litequeue | `/fwfs/vendor_dlkm/lib/modules/copro_litequeue.ko` | |
| (14) | copro_common | `/fwfs/vendor_dlkm/lib/modules/copro_common.ko` | 可选 |
| (15) | copro_hdma | `/fwfs/vendor_dlkm/lib/modules/copro_hdma.ko` | 可选 |
| 16 | copro_virtio | `/fwfs/vendor_dlkm/lib/modules/copro_virtio.ko` | |

CRC 取自导入方的扩展版本表（兄弟任务 `out/modbuild/stock-module-imports.tsv`，与真模块导出的 CRC 一致）。【确认】桩可以不签名、模块名任意：内核不读 `depends=`（只有 modprobe/depmod 用），这些符号也不在受保护导出表里。【确认符号不受保护；"名字任意"为推断（kernel/module 不解析 depends）】

还挡住 copro_pcie probe 的东西（按出现顺序）：
1. 两个桩模块，导出上表符号且 **CRC 完全一致**（否则 EINVAL "disagrees about version of symbol"，见 §4）。没有桩时 copro_pcie 以 ENOENT 失败（13 个 Unknown symbol）。【确认】
2. DT 节点 `compatible = "bytedance,copro-platform"`：module init 只注册 platform driver，PCI driver 要等 platform probe 才注册；QEMU virt 的 DT 没有这个节点（DT 方案见兄弟任务 `p0-dt-*`）。【确认，静态分析见 `p0-dep-copro_pcie.md` §1–2】
3. PCI 端点 `1e93:100b`（或 `15b3:101f`），BAR0/2/4 为内存 BAR，MSI 能力 32 向量，机器有 ITS/GICv2m（§5）。【确认需求；32 向量分配待 P1 实测】
4. probe 之后，`copro_liteipc` 等需要 Vivian 侧协议（握手 msg_id 0x2223130a、资源表、vq 通知，见 `p0-dep-copro_liteipc.md`、`p0-dep-literpc-litequeue.md`）——P1 远端服务。【推断】

其他 copro_* 模块（copro_sensor、copro_als、copro_mesh、copro_rmtfs、copro_nv、copro_diag、copro_thermal、copro_reset、copro_vtty、copro_test）不在本任务范围；`copro_reset` 还要 `msm_pcie_dsp_link_control`(0x41ef2711)，`copro_test` 要 `msm_pcie_rescan_ep/remove_ep`。【确认，导入表】

---

## 8. 未决问题

1. 32 向量多消息 MSI 在原厂内核 + ITS 上能否一次分配成功（`pci_alloc_irq_vectors(pdev, 32, 32, PCI_IRQ_MSI)`）：需 P1 设备模型与桩。
2. 桩模块用哪套源码/头文件编出与原厂一致的 CRC（gendwarfksyms 依赖 DWARF 类型）：由 modbuild/P2 任务确定；不一致时可考虑直接改写桩的 CRC 表。
3. DT 节点注入方式（QEMU `-dtb` 改过的 virt DT 还是 overlay）：兄弟 DT 任务。
4. 原厂 GKI 模块的两层签名里内层用的哈希（config 写 `MODULE_SIG_HASH="sha1"`，外层是 sha256）不影响加载，未深究。
