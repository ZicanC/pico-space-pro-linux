# macOS 版 Vivian QEMU（M5.6）

阶段 B 的 QEMU（带 Vivian 端点模型 `vivian-ep`）原来只在 Docker 的 Linux 容器里构建和运行（`qemu/build-qemu.sh`，TCG）。M5.6 把它移植到 macOS 原生构建，用 HVF 加速 CPU，接进交互式模拟器的完整模式（[`simulator/interactive/`](../../../simulator/interactive/README.md)）。

> 2026-12-12，Apple M4，macOS 26.5.1，Homebrew。下面的结论都是这台机器上的实测。

## 构建

```bash
tools/workspace.py run stageb-qemu/qemu/build-qemu-macos.py
```

- 源码和 Linux 构建完全相同：`qemu/VERSION` 固定的 QEMU 11.1.4（压缩包和 sha256 用 `fetch-qemu.sh` 已经下载并核对过签名的那一份），`overlay/` 原样拷入，`patches/*.patch` 打在原版文件的副本上。
- 配置不同：打开 HVF、Cocoa、pixman、slirp、virtfs，保留 TCG；`--enable-werror`。依赖：Xcode 命令行工具，Homebrew 的 `glib pixman libslirp dtc ninja pkgconf python-setuptools`。QEMU 的 configure 要在离线状态下用 `python/wheels` 建虚拟环境，这需要基础解释器有 tomllib（Python ≥ 3.11）和 setuptools：系统自带的 Python 3.9 没有 tomllib，Homebrew 的 Python 没有 setuptools，所以要装 `python-setuptools`。libfdt 由 `find_library` 查找，不走 pkg-config，所以要加 `-I/-L /opt/homebrew`。
- 产物：构建副本的 `stageb-qemu/out/macos/qemu-system-aarch64`。macOS 上 meson 在构建这个目标时用 `accel/hvf/entitlements.plist` 做 ad hoc 签名，脚本检查签名里有 `com.apple.security.hypervisor`，再检查二进制认得 `vivian-ep`。`BUILD-INFO.txt` 记下版本、overlay 和补丁的树哈希、二进制的 sha256。`--check` 只看是否最新（交互式模拟器启动前调用）。
- 用时：第一次（解包、配置、编译）约 70 秒，其中编译 49 秒；之后只改 overlay 的增量构建十几秒。

## 设备模型测试

```bash
tools/workspace.py run stageb-qemu/qemu/test/run-native.py
```

qtest 原来写给容器：阶段 B 目录挂在 `/stageb`，QEMU 构建卷挂在 `/qemu-build`。macOS 上不能建这两个根目录（要改 `/etc/synthetic.conf` 并重启），所以 `run-native.py` 把每个测试脚本和 `qtestlib.py` 复制到临时目录，把这两个前缀一次替换成真实路径，再用宿主的 python3 运行副本；测试本身不改。测试清单从 `run-all.sh` 里读，两边不会走样。每个测试有自己的工作目录（有的测试用 `transcript="none"`，模型会在当前目录写一个叫 `none` 的文件，并行时会互相覆盖；容器里每个测试本来就有自己的根目录）。

| 结果 | Linux（Docker，TCG 构建） | macOS（原生构建） |
|---|---|---|
| 20 个 qtest | 全部通过 | 全部通过，检查数逐个相同；整套 11 秒 |
| 协议记录（101 个） | — | 63 个和 Linux 的逐字节相同；另外 38 个只差在记录里写到的宿主文件路径（`/stageb/…` 对 `/Users/…`），以及带这个路径的回复的 `len=`（正好差路径长度之差 73 字节） |

qtest 用的是 `-accel qtest`，不经过 HVF 或 TCG。HVF 下真正的 PCIe 枚举、中断、LiteRPC、LiteQueue 由完整模式的客体验证：阶段 B 内核的 Vivian 驱动栈在 HVF 下加载后 2 秒内 `/dev/lq`、`/dev/literpc_ctrl0` 就绪，开屏请求经 LiteRPC 被模型接受，头部和手柄数据经 LiteQueue 进入 Monado（见交互式模拟器的实测）。TCG 下的同一套由原来的 Linux 测试覆盖（`psl displaytest`、`psl simtest`）。（已过时：之后在原生 TCG 下也实测了，见下面“HVF 与 TCG 对照”。）

## 平台差异（移植中找到的）

1. **错误码的数值。** 模型用宿主的 errno 作自己的返回值，写进 hook 回复和记录。macOS 上 `EAGAIN`、`ETIMEDOUT`、`ENOSYS`、`EINPROGRESS` 的数值和 Linux 不同（35、60、78、36 对 11、110、38、115），所以 macOS 构建的 `qtest-vivian-mbox`、`qtest-vivian-hooks` 各有两项检查不过（期望 `err -11`，得到 `err -35`）。改法：`vivian-types.h` 定义 `VIV_EAGAIN` 等四个，取 Linux 的数值，模型自己的结果都用它们（模型从不拿它们和 errno 或 QEMU API 的返回值比较）。Linux 构建的二进制因此一个字节都没变。
2. **HVF 映射不对齐的内存段时让 QEMU 中止。** Vivian 的 iATU 入站窗口是模型内存的 4 KiB 别名，放在 BAR2 里；Apple silicon 上 HVF 的页是 16 KiB。上游 `hvf_set_phys_mem()` 把不对齐的 RAM 段当成“取消映射”，而 `hv_vm_unmap()` 对不对齐的范围返回 `HV_BAD_ARGUMENT`，QEMU 断言失败退出（客体驱动一配置 iATU 就发生）。这样的段从来没有映射过，没有东西要撤销：补丁 `patches/0004-hvf-leave-unaligned-ram-sections-alone.patch` 直接返回，客体的访问陷入后走模拟路径。Linux 构建不编译 `accel/hvf`。
3. **MSI 向量。** Vivian 驱动要一块 32 个 MSI 向量（`pci_alloc_irq_vectors`，多消息 MSI）。QEMU 11 的 virt 板子在 HVF 用内核中断控制器（Hypervisor.framework 的 vGIC）时只配 GICv2m（64 个 SPI，和所有 virtio 设备共用），分不出连续的 32 个，探测以 `-ENOSPC` 失败。完整模式因此用 `-M virt,kernel-irqchip=off,gic-version=3,msi=its`：QEMU 自己模拟的 GICv3 加 ITS，CPU 仍然由 HVF 执行。原来这里写"TCG 下板子有 ITS"，不对：不写 `gic-version` 时 virt 在 TCG 下也是 GICv2 加 GICv2m，完整模式挂的设备一多同样分不出这 32 个（2026-12-13 在原生 TCG 下复现，`psl_vivian_pci ... need 32 MSI vectors: -28`）。现在 TCG 下的完整模式用 `-M virt,gic-version=3,msi=its`。`psl emu` 的回放后端挂的 virtio 设备少，默认的 virt 在 TCG 下还凑得出，所以没有出这个问题。

模型代码本身没有用到 Linux 专用的接口（没有 memfd、eventfd、`/dev/shm`、KVM）；共享内存和文件访问都经 GLib 和 QEMU 的抽象。

## HVF 与 TCG 对照（2026-12-13）

同一个原生构建（`qemu/MODEL_VERSION` 记的二进制 `3d129904…`），同一个阶段 B emu 内核。HVF 和 TCG 都在客体里实测，不再引用迁移前 Linux 上的测试。

| 方面 | HVF | TCG |
|---|---|---|
| PCIe 枚举 | 完整模式：`psl_vivian_pci` 绑定，`/dev/lq`、`/dev/literpc_ctrl0` 出现（M5.9 的 sim-full ×4，`3536be1`） | 完整模式 Bypass：BAR 分配、`psl_vivian_pci` 绑定、iATU 9 个入站窗口，`/dev/lq`、`/dev/literpc_ctrl0` 出现；回放后端同样绑定 |
| 中断（MSI） | 32 个向量经 GICv3 ITS（`kernel-irqchip=off`），驱动栈 2 秒内就绪 | 原来的 `-M virt` 下以 `-28` 失败（见上面第 3 条）；改成 `gic-version=3,msi=its` 后驱动栈就绪 |
| LiteRPC | 开屏请求 `res=0`；回放时 tracking 服务的 INFO/STEP/OUTPUT | 开屏请求 `res=0`；回放同上 |
| LiteQueue | 实时输入经 virtio-serial 进模型，约 170 条/秒，帧号连续、丢帧 0 | 实时输入约 130 条/秒，帧号连续、丢帧 0（TCG 下 Lavapipe 只有约 0.1 帧/秒） |
| 客体里的追踪回放 | `psl simtest --backend vivian-qemu --no-render`：11 通过、0 失败（`20261214-041652-simtest`） | 同上，11 通过、0 失败（`20261214-041756-simtest`），回放的输入摘要和 HVF 下逐个相同（`779baee14d92`、`ab15f0acf2c8`） |

TCG 下完整模式自测原来还有一项不过："预览可以切换 AP 输出 / 左眼 / 右眼 / 双眼并排"。它切换视图后固定等 1.5 秒，而 TCG 下大约 10 秒才出一帧，预览还没有按新视图重画。现在切换后至少等 1.5 秒，并等到预览收到新的一帧（最多 40 秒）；改完以后完整模式 Bypass 在 TCG 和 HVF 下都全部通过。TCG 下"输入到合成帧"的客体延迟仍然常常测不到：帧号标记 5 秒内还没到，这只是测量值，判据看的是画面变化。回放的两条记录都只用了 `--no-render`，眼图检查没有跑。

## 为完整模式加的三个属性（默认都不改变模型）

| 属性 | 作用 |
|---|---|
| `sim-live=<chardev>` | 实时的头部和手柄记录（`struct sim_live`），按 `slam-rate-hz` 写进 SlamDataQueue、ConDataQueue、SimCtrlInput，换算和录制回放相同。hook `live`。测试：`qtest-vivian-live.py`（27 项） |
| `frame-preview=on`、`frame-preview-size=WxH` | 模型自己的图形控制台：AP 输入帧、左眼、右眼或双眼并排，缩小显示；hook `preview`；一秒没有帧显示“无输出”画面。取帧永远不接到这个控制台上。图形前端（M5.12 的 PSLSim）经启动器 `ctl.sock` 的 `view` 请求切换它，不直接调 hook，见 [前端控制接口](../../../docs/simulator/gui-control.md) |
| `frame-hash=off` | 不给每帧算 sha256（`frames.csv` 和记录里写 `-`）。bypass 一帧约 80 MB，GLib 的软件 SHA-256 在这台机器上约 550 MB/s，要约 150 毫秒 |

## 性能

完整模式下用 macOS 的 `sample` 看 QEMU 进程（DPU 链路）：主循环约 70% 在 `select` 里空等；模型的取帧、DFS 展开和写记录约占主循环的四分之一。帧率低（bypass 约 4 帧/秒，DPU 约 0.8 帧/秒）的原因在客体：Monado 按链路原始分辨率用软件渲染合成。Apple GPU 加速另外评估。（这是 2026-12-12 时的数字。之后 M5.10 的 Venus 路线把 Monado 的合成放到 Apple GPU 上，M5.11 优化了模型，见 [M5.10 结果](../../../docs/simulator/gpu-m510-results.md) 和 [M5.11 结果](../../../docs/simulator/m511-results.md)。）
