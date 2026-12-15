# P1 基础：固定版本 QEMU 构建与 Vivian 设备 overlay（qemu-build）

状态：2026-12-10。所有数字都来自 `logs/qemu-build-*.log`（下文按文件名引用）。标记：【确认】= 运行过或有直接证据，【推断】= 推理所得。

## 0. 结论

| 项 | 结果 |
|---|---|
| 机制 | 树内风格 C 设备 `vivian-ep`，编进固定版本的上游 QEMU；源码在 `qemu/overlay/`，对上游的修改只有两个小 patch 【确认】（2026-12-10 时；之后加了 0003 icount 补丁（B6）和 0004 HVF 补丁（M5.6），见 `qemu/patches/`） |
| 版本 | QEMU **11.1.4**（2026-12-01 发布，当时最新稳定版），SHA-256 + OpenPGP 验签 【确认】 |
| 构建 | 只构建 aarch64-softmmu，`-O2`，不带 `-g`；从零构建 156.6 s（`-j4`），改一个设备源文件后增量构建 1.7 s，无改动 1.4 s；volume 约 362–387 MB 【确认】 |
| 骨架设备 | `1e93:100b`，BAR0 64 KiB / BAR2 16 KiB / BAR4 128 MiB（都是 64 位内存 BAR，全部陷入），MSI 32 向量（64 位、每向量屏蔽），PM + PCIe 能力，transcript 每次访问一行 【确认】 |
| smoke | 主线测试内核与原厂 GKI Image 两种内核、平铺 / 交换机两种拓扑都通过：枚举、BAR 分配、能力链、guest 访问进 transcript 【确认】（`qemu-build-smoke-summary.log`，全部 7 个用例 PASS，16 s） |
| 确定性 | `-icount shift=0,sleep=off -smp 1`（或 icount record/replay）：transcript 连时间戳都逐位相同；`-icount -smp 2` **不保证**（主线内核 8 次里 2 次不同）；不开 icount 时时间戳每次不同，但访问序列（去掉时间戳）在所有模式下都相同 【确认】（`qemu-build-icount-determinism*.log`） |

## 1. 机制选择

### 1.1 需求

P1 设备模型必须提供：固定 ID `1e93:100b`（原厂 `copro_pcie` 只认 `1e93:100b` / `15b3:101f`，见 `p0-dep-copro_pcie.md`）；BAR 号 0/2/4、64 位、64 KiB / 16 KiB / 128 MiB，同一个 BAR 里既有陷入的寄存器又有共享内存（BAR4 上的资源表、vring、LiteQueue 区）；**普通 MSI**、恰好 32 向量（`pci_alloc_irq_vectors(pdev, 32, 32, PCI_IRQ_MSI)`，不接受 MSI-X）；设备主动 DMA 进 guest RAM；定时器；每次 guest 可见访问的确定性日志。

### 1.2 三个方案的事实

**A. 树内 C 设备 + 固定上游版本（采用）**
- ID、BAR 号/大小/64 位、MSI 向量数都是设备类和 realize 里的常量：`k->vendor_id`、`pci_register_bar(pdev, idx, MEM_TYPE_64, mr)`、`msi_init(pdev, off, 32, true, pvm, errp)`。骨架已实现并经 guest 验证 【确认】。
- 陷入寄存器 = `MemoryRegionOps` 回调；共享内存 = RAM 子区域用 `memory_region_add_subregion_overlap()` 叠在 BAR 容器上；DMA = `pci_dma_read/write()`；中断 = `msi_notify()`；定时器 = `QEMU_CLOCK_VIRTUAL`。这几个 API 在固定版本里用 QEMU 自带的 `edu` 参考设备逐一验证过（DMA 需要 Bus Master、虚拟时钟定时器到期后才完成 DMA、`msi_notify` 经 GICv2m 置位 SPI）【确认】（`qemu-build-smoke-qtest-apis.log`）。
- 所有回调都在 BQL 下、由 QEMU 自己的线程执行，所以开 `-icount` 后设备行为也跟着指令计数走，transcript 可逐位复现（§8）【确认】。
- 代价：每次改模型要重编 QEMU，但增量只要 1–4 s（§3.4）【确认】；模型代码是 GPL-2.0-or-later（与 QEMU 一致），只在本地使用 【推断：无分发问题】。

**B. vfio-user + 外部进程**
- QEMU 的 vfio-user 客户端设备 `vfio-user-pci` 从 **10.1.0**（2025-08-26）开始才有：`hw/vfio-user/pci.c` 在 tag v10.1.0 存在、在 v10.0.0 返回 404（gitlab raw，2026-12-10 查）【确认】；工具镜像里 Debian 的 10.0.13 没有这个设备，固定的 11.1.4 有 【确认】（`qemu-build-mechanism-facts.log`）。
- 每次陷入的 BAR 访问是一条 `VFIO_USER_REGION_READ/WRITE` 套接字消息（协议枚举见 `hw/vfio-user/protocol.h`）【确认】，即每次 MMIO 一次进程间往返；DMA 要么靠 `VFIO_USER_DMA_MAP` 传共享内存 fd（guest RAM 须用 `memory-backend-memfd,share=on`），要么逐次 `VFIO_USER_DMA_READ/WRITE` 消息 【推断】。服务端要另写（通常基于 libvfio-user，QEMU 不带）【推断】。
- 外部进程的定时器跑在主机时间上，不受 `-icount` / record-replay 控制，transcript 无法逐位复现 【推断】。这一条直接违背"确定性日志"需求。

**C. ivshmem-doorbell + 外部进程**
- ID 固定为 `1af4:1110`（Red Hat），没有改 ID 的属性 【确认】（`hw/misc/ivshmem-pci.c:43-44`，`PCI_VENDOR_ID_REDHAT_QUMRANET = 0x1af4`）。
- BAR 布局固定：BAR0 = 256 字节寄存器块（中断屏蔽/状态、IVPosition、Doorbell），BAR1 = MSI-X 独占 BAR（`vectors` 属性），BAR2 = 64 位可预取共享内存 【确认】（同文件 871、752、929–932 行）。没有普通 MSI（文件里 0 处 `msi_init`）【确认】。
- 外部进程只能读写 BAR2 共享内存并按门铃，BAR2 访问不陷入、不能产生任意寄存器语义，也没有设备主动写 guest RAM 的通路 【确认（布局）/推断（能力）】。原厂驱动根本不会绑定它（ID 不符、要 32 个普通 MSI），所以不改 QEMU 就不可用 【确认】。

**决定**：A。远端（Vivian 侧）服务在 P1 也写成同一进程里的 C 代码。若以后要接外部仿真器（例如 `WORK/pico-copro/difftest/sim.c`），只在服务层用 chardev socket 做同步消息，MMIO/中断/DMA 仍在进程内；那部分会失去逐位复现 【推断】。

## 2. 版本固定与验证

`qemu/VERSION`（bash 可 source）：

```
QEMU_VERSION=11.1.4
QEMU_SHA256=2ec793f6eb71425797906837e05f7539df2ba580810d5bcfcbb06f2dc9b07458
QEMU_URL=https://download.qemu.org/qemu-11.1.4.tar.xz
QEMU_SIGNING_FPR=CEACC9E15534EBABB82D3FA03353C9CEF108B584
```

- 选择理由：download.qemu.org 上最新的稳定 tarball（11.1.4，2026-12-01；11.1.0 为 2026-08-11）【确认】；含 vfio-user 客户端（备选方案仍可试）、`-icount` record/replay 可用于 aarch64 virt（§8）【确认】。
- 公钥获取：qemu.org/download 页面"this GPG public key"链接指向 `https://keys.openpgp.org/vks/v1/by-fingerprint/CEACC9E15534EBABB82D3FA03353C9CEF108B584`（2026-12-10 查看）【确认】。`fetch-qemu.sh` 按完整指纹从该地址下载公钥（缓存在 `cache/qemu/qemu-release-key-<fpr>.asc`），指纹本身写死在 VERSION 里。
- 验证步骤（`qemu/fetch-qemu.sh`）：① 下载 tarball 与 `.sig`；② 比对固定 SHA-256（每次构建都做）；③ 在工具容器内用一次性 `GNUPGHOME` 导入公钥，要求导入的主密钥指纹 = 固定指纹，`--status-fd` 输出里有 `GOODSIG`，且 `VALIDSIG` 的主密钥指纹 = 固定指纹；④ 结果写入 `cache/qemu/qemu-11.1.4.verified`，之后只重做 SHA-256（`QEMU_FORCE_VERIFY=1` 强制重验）。
- 本次重验：`VALIDSIG CEACC9E1…F108B584 2026-12-01 …`，签名直接由主密钥（RSA 2048，2013-10-18 创建）做出，摘要 SHA-512 【确认】（`qemu-build-fetch-verify.log`）。
- 换版本：改 VERSION 的版本、URL、SHA-256（从新 tarball 计算后**必须**过一次 GPG 验签），跑 `build-qemu.sh`；两个 patch 若不再干净应用，构建会明确报错（§5.3）。版本或 SHA 变化时 volume 里的 src/build/install 会整体重建。

## 3. 构建

### 3.1 用法

```
qemu/build-qemu.sh                       # 幂等；输出摘要，完整日志 logs/qemu-build-last.log
QEMU_BUILD_LOG=logs/x.log qemu/build-qemu.sh
QEMU_JOBS=2 qemu/build-qemu.sh           # 默认 min(JOBS, 4)
QEMU_CLEAN=1 qemu/build-qemu.sh          # 清空 volume 里的树后从零构建
QEMU_VOLUME=psl-stageb-qemu-xyz ...      # 另一个独立 volume（名字须以 psl-stageb-qemu 开头）
QEMU_CONFIGURE_EXTRA="--enable-trace-backends=log" ...   # 追加 configure 参数（参数变化 => 重新 configure）
```

流程：`fetch-qemu.sh`（下载 + 校验）→ 容器内 `in-container-build.sh`：解包（版本/SHA 变化才做；`roms/*/*` 固件源码树不解包）→ 同步 overlay → 应用 patch → configure（参数变化才做）→ 只构建 `meson install` 会安装的目标（模拟器 + 数据文件，不编约 200 个测试程序）→ `meson install --only-changed` → 检查 `-device help` 里有 `vivian-ep`。volume 内有 flock，同一时间只允许一个构建。

### 3.2 configure 参数

`--target-list=aarch64-softmmu --without-default-features --disable-download --enable-tcg --enable-fdt=system --disable-kvm --disable-docs --disable-tools --disable-guest-agent --disable-gtk --disable-sdl --disable-vnc --disable-opengl --disable-curses --disable-plugins --disable-rust --disable-debug-info --enable-werror --audio-drv-list=`

效果：2853 个编译单元全部 `-O2`，0 个带 `-g` 【确认】（`qemu-build-mechanism-facts.log`）；二进制 36 MB（PIE，未 strip，只有符号表）【确认】。

### 3.3 patch

| patch | 作用 |
|---|---|
| `0001-hw-misc-hook-vivian-overlay-dir.patch` | `hw/misc/Kconfig` 加 `source vivian/Kconfig`，`hw/misc/meson.build` 加 `subdir('vivian')`：唯一把 overlay 接进构建的地方 |
| `0002-meson-do-not-unpack-edk2-firmware.patch` | 不解压 `pc-bios/edk2-*.fd.bz2`（约 320 MB 进 build 树、同样多进 install）；本阶段只用 `-kernel/-initrd`。要 UEFI 启动时删掉此 patch |

### 3.4 实测时间与空间

| 场景 | 结果 | 证据 |
|---|---|---|
| 从零构建，新 volume，`-j4` | 总 156.6 s（解包 5.9、configure 10.5、ninja 139.7、install 0.3）；主机侧墙钟 157 s | `qemu-build-full.log`、`qemu-build-full.host.log` |
| 从零构建，`-j6`（中断前那次运行） | 总 68.2 s（ninja 58.9） | `qemu-build-full-j6.log` |
| 改一个设备源文件（`vivian-ep.c`） | 总 1.7 s：编 1 个对象 + 链接 | `qemu-build-incremental.log` |
| 新增一个源文件（overlay `meson.build` 改动，meson 自动重新生成） | 总 4.0 s | `qemu-build-mechanism-test.log` 第 7 步 |
| 无改动 | 总 1.4 s，不编译不链接 | `qemu-build-noop.log` |
| volume `psl-stageb-qemu` | src 179 MB + build 158 MB + install 49 MB + state 1 MB（du）；`docker system df` 计 361.5 MB | 同上 SIZE 行 |
| 下载缓存 | `cache/qemu/qemu-11.1.4.tar.xz` 141 844 288 字节 + sig + 公钥 | — |

`-j4` 比 `-j6` 慢一倍多，不只是并行度：构建期间同一个 Docker VM 里还有其他会话的 QEMU / 原厂启动容器在跑（`psl-emu-default`、`psl-stageb-stockboot-*`）【确认：docker ps】，时间受负载影响 【推断】。为了验证从零构建，`-j4` 那次用的是临时 volume `psl-stageb-qemu-scratch`，测完已删除。两个 volume 生成的二进制 sha256 不同（dcfb9375… vs eb83e6e7…），构建不是逐位可复现的，原因未查 【确认（现象）】。

## 4. 运行

```
qemu/run-qemu.sh [qemu 参数…]            # 参数原样传给 qemu-system-aarch64，路径用容器路径
QEMU_TIMEOUT=600 （默认）/ 0 = 不限；超时退出码 124
QEMU_DOCKER_ARGS="-p 127.0.0.1:1234:1234"  # 例如 gdbstub
QEMU_VOLUME=…  QEMU_BIN=…  QEMU_CONTAINER_NAME=…
```

容器内挂载：`/stageb`（rw）、`/fw` `/fwfs` `/re` `/kcache`（ro，同 `drun`）、`/stagea` = `WORK/stageA/out`（ro，主线测试内核 `/stagea/test-kernel/Image`）、`/qemu-build` = volume（ro）。stdin/stdout 直通（`-serial stdio` 可用），有 tty 时加 `-t`。

最小示例（原厂内核 + 设备在交换机后面，BDF 04:00.0 与原厂 DT 一致）：

```
qemu/run-qemu.sh -M virt,gic-version=3 -cpu max -smp 2 -m 2G -display none -nodefaults \
  -serial stdio -kernel /fw/boot/boot/kernel -initrd /stageb/qemu/test/out/initramfs.cpio \
  -append "console=ttyAMA0 rdinit=/init" \
  -device pcie-root-port,id=rp0,bus=pcie.0,chassis=1 -device x3130-upstream,id=up,bus=rp0 \
  -device xio3130-downstream,id=dn1,bus=up,chassis=2,addr=1 \
  -device xio3130-downstream,id=dn2,bus=up,chassis=3,addr=2 \
  -device vivian-ep,bus=dn2,transcript=/stageb/out/x.transcript
```

## 5. overlay 布局与扩展

### 5.1 目录

```
qemu/
  VERSION  fetch-qemu.sh  build-qemu.sh  in-container-build.sh  run-qemu.sh
  patches/NNNN-*.patch            # 对上游文件的修改（-p1，按文件名排序应用，fuzz 0）
  overlay/hw/misc/vivian/         # 只能"新增"的文件，按相对路径复制进源码树
    Kconfig                       # config VIVIAN_EP（PCI_DEVICES 时默认 y）
    meson.build                   # 模型源文件清单
    vivian-ep.h  vivian-ep.c      # 设备状态 / PCI 外形
    vivian-log.h vivian-log.c     # transcript
  test/                           # smoke / 机制 / 确定性测试（§7、§8）
```

volume 内：`/qemu-build/src/qemu-<ver>/`（源码 + overlay + patch）、`build/`、`install/`、`state/`（解包标记、overlay 清单、被 patch 文件的原始副本）。

### 5.2 加源文件

1. 在 `overlay/hw/misc/vivian/` 新建 `.c/.h`；2. 把 `.c` 加进该目录 `meson.build` 的 `files(...)`；3. `qemu/build-qemu.sh`。meson 会自动重新生成（4 s 级）。新目录同理（再加一个 `subdir()` 就需要一个 patch）。

### 5.3 规则（由脚本强制，`test/mechanism-test.sh` 验证，全部 PASS）【确认】

- overlay 只复制内容变化了的文件，ninja 只重编依赖它的对象；从 overlay 删掉的文件也会从源码树删掉。
- overlay 不能覆盖上游已有文件（报错 "would replace an upstream file"）；改上游文件只能用 patch。
- patch 每次都从 `state/pristine/` 的原始副本重新应用到暂存目录，结果只在不同处写回：改 patch、加 patch、删 patch 都会收敛，patch 集不变则不碰任何文件；不能干净应用的 patch 直接失败，源码树不变。
- 机制测试（这次在临时 volume 上跑）：加 overlay 文件 + patch、重复构建无动作、改 patch、坏 patch、覆盖上游文件、恢复到基线（`edu.c` 与 tarball 逐字节相同）、改一个模型源文件、加/删模型源文件，共 10 步 （`qemu-build-mechanism-test.log`）。

## 6. 骨架设备 `vivian-ep`

### 6.1 外形 【确认：qtest 逐项比对 + 两种内核 guest 读回】

| 项 | 值 |
|---|---|
| ID / class / rev | `1e93:100b`，class 0x0b40（协处理器），rev 0 |
| BAR0 | 64 KiB，64 位非预取内存 BAR（寄存器块：port logic / iATU / HDMA / PCIe mailbox） |
| BAR2 | 16 KiB，同上（IPC 门铃页） |
| BAR4 | 128 MiB，同上（日志 / SRAM / DDR 窗口、资源表、共享内存） |
| 能力链 | 0x40 PM（v1.2，NoSoftReset）→ 0x50 MSI（32 向量、64 位、每向量屏蔽，msgctl 0x018a）→ 0x70 PCIe（v2；挂在 PCIe 根总线上是 RCiEP 类型 9，挂在下行口后面是 Endpoint 类型 0）|
| 属性 | `transcript=<path>`（空 = 不记录）、`transcript-config=on`（记录配置空间访问）、`transcript-vtime=off`（每行附 `@<QEMU_CLOCK_VIRTUAL ns>`）、`msi-per-vector-mask=on` |

真实设备的 BAR 是否可预取、MSI 能力偏移未知；原厂驱动不检查这些（`p0-dep-copro_pcie.md` §3.2）【推断：无影响】。

### 6.2 transcript 格式（`vivian-log.h`）

```
# vivian-ep transcript v1: <seq> R|W <region> <offset> <size> <value> | <seq> E <event>
0 E reset
3 R cfg 0x00000000 4 0x100b1e93
237 W bar0 0x00008024 4 0x00000a55
243 W bar4 0x07c00040 8 0x1122334455667788
```

region ∈ `cfg` `bar0` `bar2` `bar4`；size 为字节数，value 恰好 2×size 位十六进制。`impl` 访问宽度 = `valid` 宽度（1–8），所以每次 guest 访问以原始宽度只记一行，不被拆分或加宽 【确认：8/16/32/64 位访问都按原宽度出现】。行缓冲：QEMU 被杀最多丢当前一行。

### 6.3 扩展时要用的 QEMU API（11.1.4 头文件）

| 需求 | API | 头文件 / 备注 |
|---|---|---|
| 陷入寄存器 | `memory_region_init_io(mr, owner, &ops, opaque, name, size)`；`MemoryRegionOps{.read,.write,.endianness,.valid,.impl}` | `include/system/memory.h`；骨架里 `vivian_ep_bar_read/write()` 按 `(bar, addr)` 分派 |
| BAR 内共享内存 | `memory_region_init_ram(mr, owner, name, size, errp)`（返回 bool）+ `memory_region_add_subregion_overlap(&bar->container, off, &ram, 1)` | 骨架的 BAR = 容器，`mmio`（优先级 0）铺满；RAM 区域叠在上面后，该段 guest 访问不再陷入、也不进 transcript（需要时由模型在"门铃"写入时自己记录）【推断】 |
| 与外部进程共享内存 | `memory_region_init_ram_from_fd()` / `-object memory-backend-memfd,share=on` | 仅在将来接外部仿真器时需要 |
| 设备 DMA | `pci_dma_read(pdev, addr, buf, len)` / `pci_dma_write(...)`，返回 `MemTxResult` | `include/hw/pci/pci_device.h`；走设备的 bus-master 地址空间，Bus Master 位清零时访问不落到 RAM 【确认：qtest-apis】 |
| MSI | `msi_init(pdev, 0x50, 32, true, pvm, errp)`；`msi_enabled(pdev)`；`msi_notify(pdev, vector)` | `include/hw/pci/msi.h`；guest 只启用 N 个向量时 vector 必须 < N；被屏蔽时置 pending 位 【推断：上游语义】 |
| 定时器 | `timer_new_ns(QEMU_CLOCK_VIRTUAL, cb, s)`、`timer_mod(t, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + ns)`、`timer_del(t)` | `include/qemu/timer.h`；虚拟时钟随 VM 停止而停，`-icount` 下由指令数推进 |
| 复位 | `ResettableClass.phases.hold` = `vivian_ep_reset_hold()` | 目前只记一行 `E reset` |
| 确定性运行 | `-icount shift=0,sleep=off -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm -smp 1`；逐位重放：`-icount shift=0,sleep=off,rr=record\|replay,rrfile=F` | 见 §8；模型不得用主机线程 / 主机时间（`QEMU_CLOCK_REALTIME`/`HOST`）驱动 guest 可见行为 【推断】 |

## 7. smoke 测试

`qemu/test/smoke-test.sh [case…]`（默认全部 7 个用例；只跑子集时摘要写 `qemu-build-smoke-summary-<cases>.log`，不覆盖全量摘要）。initramfs 由 `test/build-initramfs.sh` 生成：busybox-static + `barpoke`（静态 musl，按精确宽度经 sysfs `resourceN` mmap 访问 BAR，原厂内核没有 `/dev/mem` 也能用）+ `guest-init.sh`；归档可复现（两次生成 sha256 相同 4a8cfe5e…）【确认】。

| 用例 | 内容 | 结果 |
|---|---|---|
| qtest | 无内核，qtest 协议经 ECAM 读 ID / 能力链、按固件方式定大小并分配 BAR、各宽度访问，transcript 与预期文本逐行相同，跑两遍 sha 相同 | PASS |
| qtest-apis | `edu` 参考设备上验证 `pci_dma_read/write`、虚拟时钟定时器、`msi_notify` | PASS |
| icount | 主线测试内核，`-icount -smp 1` 启动 3 次，transcript 含时间戳逐位相同（82e97ce0…，与中断前那次运行的哈希也相同） | PASS |
| test-flat / test-switch | 主线测试内核（6.12.58 GKI-like），设备在 00:01.0 / 04:00.0 | PASS |
| stock-flat / stock-switch | 原厂 `6.12.58-android16-6-maybe-dirty-4k` Image，同上 | PASS |

每个启动用例检查：guest 在预期 BDF 看到 `1e93:100b`；BAR0/2/4 已分配且大小为 65536 / 16384 / 134217728；PM@0x40、MSI@0x50（32 向量、64 位、pvm）、PCIe@0x70 及端口类型；transcript 里有内核写 BAR0/BAR4 定大小的配置周期和 guest 的 8/16/32/64 位 BAR 读写（含 BAR2 最后一个字节、BAR4 最后一个 qword）【确认】（`qemu-build-smoke-summary.log`，每次启动 1–3 s，全程 16 s；串口与 transcript 在 `qemu-build-smoke-<case>.{serial,transcript}.log`）。原厂内核在交换机拓扑下给 PCIe 端口分配的是 `ITS-PCI-MSI` 中断（`-M virt,gic-version=3` 默认带 ITS），说明 MSI 域可用 【确认】；`vivian-ep` 自己的 32 个 MSI 还没有驱动去申请，未在 guest 里验证 【未测】。

## 8. 确定性

`qemu/test/determinism-test.sh`（默认 8 种配置 × `DET_RUNS` 次，2 个并行，主机负载故意不均；有差异时打印第一处串口差异）。所有配置都带 `-seed 42`（guest RNG、DT 里的 KASLR 种子）和 `-rtc base=…,clock=vm`，`transcript-vtime=on`。证据：`qemu-build-icount-determinism.log`（8 种配置各 4 次）、`qemu-build-icount-determinism-smp2.log`（两种 `-smp 2` icount 配置各 8 次）：

| 配置 | 含时间戳 | 去掉时间戳 |
|---|---|---|
| 主线 / 原厂，`-icount shift=0,sleep=off -smp 1` | 4/4 相同（smoke 的 icount 用例另有 3/3，哈希与中断前那次运行相同） | 相同 |
| 主线 / 原厂，icount record（1 次）+ replay（3 次），`-smp 1` | 4/4 相同，且与上一行哈希相同；记录文件 329 KB / 439 KB | 相同 |
| 主线，`-icount -smp 2` | 4/4 相同，但 8 次里 2 次不同（3 种哈希）；第一处差异在内核启动 0.123612 s 处，printk 时间戳差 1 µs。本会话较早的两轮（日志已被覆盖）分别是 3 同 1 异、4 个全不同 | 相同 |
| 原厂，`-icount -smp 2` | 4/4、8/8 相同（不代表有保证） | 相同 |
| 主线 / 原厂，无 icount，`-smp 2`（MTTCG） | 4/4 都不同，从最早的 printk（`sched_clock:` 一行）起时间戳就不同 | 相同 |

结论 【确认（现象）】：
1. 要逐位复现（含虚拟时间）：`-icount … -smp 1`；要严格保证则用 record/replay（11.1.4 拒绝多 vCPU 的 record/replay："Record/replay is not supported with multiple CPUs"，`system/vl.c` 的 `replay_add_blocker("multiple CPUs")`）。
2. `-icount` 下多 vCPU 用单线程轮转 TCG（`accel/tcg/tcg-all.c`：只有 `!icount_enabled()` 才开 MTTCG）【确认】，但 vCPU 切换点仍可能依赖主机时序 【推断：轮转 kick 定时器回调可能由主循环线程在主机相关的时刻执行】，所以不能当作确定的。
3. 本测试负载里 guest 侧是单线程顺序访问设备，所以所有模式的访问序列都相同；差分测试（P3）比较"原厂模块 vs 自写驱动"时本来时间就不同，应比较去掉时间戳的 transcript（默认 `transcript-vtime=off`），需要复现设备定时器行为时再用 icount 【推断】。

## 9. 限制

- 只有 TCG：Docker VM 没有 `/dev/kvm`，`--disable-kvm` 【确认】。不过 M4 上 TCG 启动这两个内核到 busybox 只要 1–3 s 【确认】。
- 一切在 Docker（Linux arm64）里运行；macOS 上没有 qemu。（2026-12-12 起有 macOS 原生构建，HVF 和 TCG 都能用，见 [m56-macos-qemu.md](m56-macos-qemu.md)。）VM 与其他会话共享（10 核 / 7.75 GiB），构建默认最多 `-j4`，guest 最多 `-smp 2 -m 2G`。
- 没有 edk2 固件（patch 0002），只能 `-kernel/-initrd` 直接启动。
- 骨架没有任何寄存器语义：所有 BAR 读 0、写丢弃；DMA / 定时器 / MSI 只在 `edu` 上验证了 API，`vivian-ep` 本身尚未产生 MSI 或 DMA。
- 原厂内核没有 `CONFIG_DEVMEM`，guest 测试工具改用 sysfs `resourceN` mmap 【确认：stock 串口 "devmem unavailable"】。
- `transcript-config=on` 时内核 PCI 扫描的配置周期也进 transcript（每次启动 ~140 行），不同拓扑 / 内核的前缀因此不同。
- 设备不可迁移（无 vmstate）；用 `rrsnapshot` 或 savevm 前要补 vmstate 【推断】。
- 构建本身不是逐位可复现的（§3.4）。

## 10. 文件与证据

脚本：`qemu/{VERSION,fetch-qemu.sh,build-qemu.sh,in-container-build.sh,run-qemu.sh}`、`qemu/patches/000{1,2}-*.patch`、`qemu/overlay/hw/misc/vivian/*`、`qemu/test/{smoke-test.sh,mechanism-test.sh,determinism-test.sh,mechanism-facts.sh,qtest-smoke.py,qtest-apis.py,build-initramfs.sh,guest-init.sh,barpoke.c}`。

日志：`logs/qemu-build-fetch-verify.log`、`-download.log`、`-full.log`、`-full.host.log`、`-full-j6.log`、`-incremental.log`、`-incremental-j6.log`、`-noop.log`、`-mechanism-test.log`、`-mechanism-facts.log`、`-smoke-summary.log`、`-smoke-run.log`、`-smoke-<case>.{serial,transcript}.log`、`-icount-determinism.log`、`-icount-determinism-smp2.log`、`-determinism-run.log`。逐次启动的确定性 transcript / 串口在 `qemu/test/out/det/`（约 1.7 MB）。
