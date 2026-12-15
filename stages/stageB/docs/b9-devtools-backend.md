# B9：把阶段 B 的 QEMU 仿真接成 devtools 虚拟设备的 `vivian-qemu` 后端（案头研究）

范围：回答"`WORK/devtools` 的 `psl emu` 能不能、怎么把阶段 B 的 QEMU 11.1.4 + `vivian-ep` 设备模型当作后端 `vivian-qemu` 用"。**这是一份案头研究**：没有运行任何 QEMU、没有构建、没有改动 `devtools/`，全部结论来自读文件。

标记：【确认】= 有读到的文件作依据（`路径:行` 紧跟其后，路径相对 `WORK`）；【推断】= 判断。引用的行号是 **2026-12-11** 当天的内容；撰稿期间另一个会话正在改动 `stageb-qemu/`（`kernel/`、`out/kernel`、`out/drivers`、`drivers/` 的子目录在阅读过程中被删除或移动），所以 `out/` 下的产物路径按"可由 `run-all.sh` 重建"看待（`stageb-qemu/README.md:307`：`scripts/clean.sh outputs` 删的就是"整个 `out/` 里可由 `run-all.sh` 重建的产物"）。

---

## 0. 结论速览

| # | 问题 | 结论 |
|---|---|---|
| 1 | 要导出什么 | 三件：① **带 `vivian-ep` 的 QEMU 容器镜像**（现在只是 docker volume + trixie 工具镜像，必须重新打成镜像，而且要补 slirp / 9p 支持）；② **主线内核的新变体 `emu`**（现有 `base` 不能跑 devtools 客体）；③ **洁净室驱动 .ko + depmod 模块树**。字段映射与完整草案 JSON 见 §1.3；至少 5 个值今天填不出来 |
| 2 | QEMU 命令行 | 模型只硬要求"有 MSI 控制器的 `virt` + 32 向量 MSI + 一个空的 PCIe 槽"，`psl emu` 的 `-M virt`（TCG → GICv2m）已经够用。但有 **4 个真冲突**：没有字段能把 docker volume 挂进容器；冻结的 QEMU 构建很可能**没有 slirp（`-netdev user`）和 9p（`-virtfs`）**，这两个正是 psl 的 SSH 和 `/mnt/host` 所依赖的；`-accel tcg,thread=multi` 与 `-icount` 不能共存；`addr=0x2` 与 psl 自己的 virtio 设备撞槽（§2.3） |
| 3 | 内核 | 配置 (a)（原厂 GKI + 原厂模块）**不能**托管 devtools 客体：原厂 config 里 `9P_FS`、`NET_9P_VIRTIO`、`VIRTIO_NET` 全是 not set（没有 9p 主机共享、没有 virtio-net → 没有 SSH），而且 devtools 明文规定模拟器"不含任何原厂文件"。推荐 **配置 (b) 的一个新内核变体 `emu`**：在 `6.12.58-stageb` 上加回 9p / virtio-net / zram 等约 10 个 CONFIG。不改 `base`，所以**不影响**已冻结的 P3 结果 |
| 4 | 设备节点 | `/dev/literpc_ctrl0`、`/dev/literpc<M>`、`/dev/lq`、`/dev/copro_{sensor,ctrl,tracker,als}`：两个内核都没有 devtmpfs，客体里由 **busybox `mdev -d -s`**（`psl-devnodes.service`）建节点，与阶段 B initramfs 同一机制，**同一个 44–72 ms 的竞争窗口照样存在**（§4.4）。selftest 的 4 个键都能填，但 `mean_y_range` 现在填不对（§4.6、§5.4） |
| 5 | 最小场景 | **不需要任何钩子脚本**：`pose-producer=on` + `sensor-run=timer` 两个属性就够，客体只要装驱动 + 跑 Monado。但模型写的 `confidence = 3`，而 `pico_swan` 只认 `confidence == 1` 为"位置有效"——**不改模型，selftest 的位姿判据必然失败**（§5.3，这是本文最硬的一条发现） |
| 6 | virtio-gpu | 与 `vivian-ep` **不冲突**（槽位、MSI、内存都够，拓扑 2 已证明端点能在交换机后面工作）。但冻结的 QEMU 是 `--disable-gtk --disable-sdl --disable-vnc --disable-opengl` 构建的，**看不到画面**；而且交互式显示与确定性配方（`-icount -smp 1`）天然互斥。建议：拓扑 0、不加 virtio-gpu，Monado 继续用 null 合成器 |
| 7 | 还缺什么 | 9 项有序工作，合计约 **3–5 个工作日**（§7）；其中"后端 JSON 的最终值、客体包、selftest 判据"归 devtools 会话，"QEMU 镜像、`emu` 内核变体、模块树、`pose-confidence` 属性"归阶段 B |

---

## 1. 产物、导出方式与后端 JSON 映射

### 1.1 后端描述文件认识的字段

字段清单是权威的，只有这些（`devtools/emu/backends/README.md:11-39`）：`available`、`description`、`guest_marker`、`qemu_image`、`qemu_binary`、`qemu_args`、`kernel`、`kernel_modules`、`vendor_modules`、`initrd_extra`、`cmdline_extra`、`guest_packages`、`guest_units`、`guest_user_units`、`monado_env`、`selftest`。缺省值在 `devtools/psl/emu.py:190-209`。**没有**"挂载额外卷 / 目录"、"额外的 docker run 参数"、"换 machine / cpu / smp"这类字段。

### 1.2 产物清单

| 产物 | 现在在哪 | 怎么产生 | 导出方式 |
|---|---|---|---|
| QEMU 11.1.4 + `vivian-ep`（二进制） | docker volume `psl-stageb-qemu`，前缀 `/qemu-build/install`（`stageb-qemu/qemu/run-qemu.sh:8`、`:32`）；只构建 `aarch64-softmmu`（`stageb-qemu/qemu/in-container-build.sh:33`） | `qemu/fetch-qemu.sh`（SHA-256 + OpenPGP 验签，`stageb-qemu/docs/p1-qemu-build.md:44-52`）→ `qemu/build-qemu.sh`；从零 157 s，增量 1.7 s（同文 `:8`） | **必须新建一个 docker 镜像**：psl 只认 `qemu_image`（镜像名），`docker run` 的挂载表是写死的 4 条（`devtools/psl/emu.py:1071-1074`），没有办法把 volume 挂进去 |
| 设备模型 overlay（C 源码） | `stageb-qemu/qemu/overlay/hw/misc/vivian/`（40 个文件，`stageb-qemu/qemu/MODEL_VERSION`） | 树内设备，编进固定版本 QEMU | 随二进制一起进镜像；源码保留在 `stageb-qemu/`（GPL-2.0-or-later，`stageb-qemu/README.md:233`） |
| 冻结身份 | `model=vivian-ep`、`build_id=b6-int-2026-12-11T19:23:54Z`、`qemu_release=11.1.4`、`overlay_tree_sha256=9b980a50…`、`qemu_binary_sha256=831d5d9d…`（`stageb-qemu/qemu/MODEL_VERSION`） | `qemu/test/p3/model-version.sh` | 写进镜像标签与 `description`（§8） |
| 主线内核 Image | `stageb-qemu/out/kernel/<变体>/Image`，`kernelrelease` = `6.12.58-stageb`，同目录有 `SHA256SUMS`（本文撰稿时读到的 `base` 为 `08bb4f0f…`） | `kernel/build-kernel.sh base|debug`（4–9 分钟，`stageb-qemu/README.md:61`） | `kernel` 字段直接吃路径，同目录有 `SHA256SUMS` 时 psl 会核对（`devtools/emu/backends/README.md:19`，实现 `devtools/psl/emu.py:657`、`:667-674`） |
| 内核模块（内核自己的） | `out/kernel/<变体>/modules/*.ko` + `deps.txt` + `load-order.txt`（**平铺目录，不是 `lib/modules/<版本>`，没有 `modules.dep`**） | 同上，`kernel/modules.keep` 决定哪些 `=m` 能留下 | `kernel_modules` 要求 `lib/modules/<版本>` 且含 `modules.dep`（`devtools/psl/emu.py:921`），**要新生成一棵 depmod 树** |
| 洁净室驱动 | `out/drivers/mainline/<模块>/<模块>.ko`，加载表 `out/drivers/mainline/base/modules.list`（9 个）/ `modules-b8.list`（12 个）/ `modules-hdma.list`（12 个） | `drivers/build.sh mainline`（`TSYNC=1`、`HDMA=1` 决定是否带 B8 / B6 模块，`stageb-qemu/README.md:86`、`:102`） | 放进同一棵 depmod 树（`extra/`），由 `vendor_modules` 或客体包加载（§1.4） |
| initramfs 片段 | 阶段 B 自己的 `initramfs/build-initramfs.sh` 产物 | — | **不导出**。psl 用的是 stageA 的 PSL initramfs，并自己拼伪 vendor_boot ramdisk（`devtools/psl/emu.py:1427`）；阶段 B 的 initramfs（会放原厂模块）与它无关 |
| 原厂 Image / 原厂模块 / bionic 库 | `/fw`、`/fwfs`、`out/p3/a/payload`、`out/bionic` | 只按路径引用 | **绝不导出**（§9） |

### 1.3 完整草案 JSON

把能填的都填上，`<待定>` 标出今天填不出来的。注释用 `notes`（JSON 不能带行内注释）。

```json
{
  "name": "vivian-qemu",
  "available": false,
  "local_only": true,
  "description": "QEMU 11.1.4 + vivian-ep 设备模型（阶段 B 冻结 b6-int-2026-12-11T19:23:54Z）+ 主线 6.12.58-stageb-emu 内核 + 洁净室驱动：客体里出现真正的 /dev/literpc*、/dev/lq、/dev/copro_*，Monado 走 device 数据源。",
  "guest_marker": "vivian-qemu",

  "qemu_image": "psl-emu-qemu-vivian:b6-int-20261211",
  "qemu_binary": "/opt/vivian-qemu/bin/qemu-system-aarch64",
  "qemu_args": [
    "-device",
    "vivian-ep,pose-producer=on,slam-rate-hz=100,sensor-run=timer,pose-confidence=1,pose-basis=app,transcript={state}/vivian.transcript"
  ],

  "kernel": "stageb-qemu/out/kernel/emu/Image",
  "kernel_modules": "stageb-qemu/out/kernel/emu/modtree/lib/modules/6.12.58-stageb-emu",
  "vendor_modules": [],
  "initrd_extra": [],
  "cmdline_extra": ["cma=64M"],

  "guest_packages": ["psl-emu-guest", "psl-emu-copro", "psl-emu-vivian"],
  "guest_units": ["psl-copro-vivian.service"],
  "guest_user_units": ["monado.socket"],

  "monado_env": {
    "PICO_SWAN_SOURCE": "device",
    "XRT_COMPOSITOR_NULL": "1",
    "XRT_NO_STDIN": "1"
  },

  "selftest": {
    "system_name_regex": "\\((?:[^(),]+, )?device\\)",
    "mean_y_range": [1.3, 1.9],
    "logs": [
      {"args": ["--user-unit", "monado.service"], "regex": "Using builder pico_swan"},
      {"args": ["-u", "psl-copro-vivian.service"], "regex": "modules loaded"},
      {"args": ["--kernel"], "regex": "psl_vivian_pci"}
    ],
    "copro_probe": {"args": ["lookup", "brpc_tracking_svr"], "regex": "0x[0-9a-fA-F]+"}
  }
}
```

逐字段说明与状态：

| 字段 | 值的来源 | 状态 |
|---|---|---|
| `available` | 先留 `false`，§7 的 1–6 项做完再翻 `true`（现在是 `false`，`devtools/local/emu/backends/vivian-qemu.json:3`） | 【确认】 |
| `guest_marker` | 必须恰好是 `vivian-qemu`：客体包按 `/etc/psl/emulator` 的内容选环境文件，而 `vivian-qemu.env` 已经存在（`devtools/local/pkgs/psl-emu-copro/vivian-qemu.env:1-5`、`PKGBUILD:31`） | 【确认】 |
| `qemu_image` | **B10 已建**：`psl-emu-vivian-qemu:1`（`docs/b10-devtools-qemu.md`）；此前。psl 对非默认镜像只检查存在性，不会替你构建（`devtools/psl/emu.py:1107-1108`："应由提供这个后端的会话构建"）。镜像里必须有 bash、socat 和 `qemu_binary`（`devtools/emu/backends/README.md:16`；socat 用于 HMP，`devtools/psl/emu.py:1125-1128`）。`qemu-img` 和 `lz4` 不必有：它们总在默认镜像里跑（`devtools/psl/emu.py:1116`、`:938`、`:1359`） | 【待定】 |
| `qemu_binary` | 镜像里 QEMU 的绝对路径（`qemu_binary` 为 null 时是 `qemu-system-aarch64`，`devtools/psl/emu.py:100`） | 【待定，随镜像】 |
| `qemu_args` | 追加在 psl 拼好的参数之后，支持 `{state}`（容器内 `/emu`）与 `{name}` 占位符（`devtools/psl/emu.py:1058-1059`）。`-device vivian-ep` 不写 `bus=`/`addr=`：详见 §2.3 的撞槽问题。`pose-confidence=1` 与 `pose-basis=app` 是阶段 B10 新增的属性（§5.3、§5.4），现在可以写 | 部分【待定】 |
| `kernel` | 绝对路径或相对 `WORK`（`devtools/emu/backends/README.md:19`，解析见 `devtools/psl/emu.py:415-417`）。必须是新变体 `emu`：`base` 跑不起 devtools 客体（§3） | 【待定：变体尚未存在】 |
| `kernel_modules` | 必须是含 `modules.dep` 的 `lib/modules/<版本>`（`devtools/psl/emu.py:921`）；而且**必须包含 `virtio_blk`、`zram`、`zsmalloc`**，否则 psl 直接报错退出（常量 `devtools/psl/emu.py:101`，闭包求解 `:922-923`，缺模块时 `C.die` 在 `:842`）。模块不能是压缩的（`:844`），平铺后文件名不能重名（`:866`） | 【待定】 |
| `vendor_modules` | 留空：协处理器栈由客体包加载，不塞进伪 vendor_boot ramdisk（理由见 §1.4） | 【推断：选择】 |
| `initrd_extra` | 留空 | 【推断：选择】 |
| `cmdline_extra` | `cma=64M`：配置 (b) 的 B1 在没有 `copro_mem_region` 的 DT 上退回全局 CMA，而默认 CMA 只有 16 MiB，AP 实例要 16 MiB（`stageb-qemu/README.md:152`、`:245`；内核默认 `CONFIG_CMA_SIZE_MBYTES=16`，`stageb-qemu/kernel/stageb.fragment:258`；现成命令行例子 `stageb-qemu/README.md:123`）。整条命令行上限 2047 字节（`devtools/psl/emu.py:98`、`:1005`），psl 自己已经占了约 1 KiB（凭据是 base64），所以别加长串 | 【确认】 |
| `guest_packages` | `psl-emu-guest`（公开：lavapipe、`mnt-host.mount` 9p 挂载、linger、按标记选 Monado 环境；`devtools/pkgs/psl-emu-guest/PKGBUILD:3-4`、`:108`）+ `psl-emu-copro`（local 元包，带 `vivian-qemu.env` 和 `copro-cli`；`devtools/local/pkgs/psl-emu-copro/PKGBUILD:20`）+ **新的 local 包 `psl-emu-vivian`**（模块树 + 加载单元，§1.4） | 2 个【确认】、1 个【待定】 |
| `guest_units` | 新包的加载单元。**不要**写 `psl-copro-sim.service`：它有 `ExecCondition=… --is copro-sim` 的 drop-in，只在 copro-sim 后端跑（`devtools/local/pkgs/psl-emu-copro/PKGBUILD:50`、`:95`） | 【待定：单元名由 devtools 定】 |
| `guest_user_units` | `monado.socket`（与 copro-sim 相同，`devtools/local/emu/backends/copro-sim.json:17`）。注意 `psl-emu-copro` 的安装脚本是**无条件**全局启用 `monado.socket` 的（同 `PKGBUILD:74`），所以装上就有 | 【确认】 |
| `monado_env` | 只作文档，实际值在 `vivian-qemu.env`（`devtools/emu/backends/README.md:27`）。现成的三行是 `PICO_SWAN_SOURCE=device`、`XRT_COMPOSITOR_NULL=1`、`XRT_NO_STDIN=1`（`devtools/local/pkgs/psl-emu-copro/vivian-qemu.env:3-5`）。本文正文曾提 `PICO_SWAN_BASIS=raw`，**B10 之后不需要了**：模型侧取了 §5.4 的第 3 案（`pose-basis=app`），客体保持默认的 `PICO_SWAN_BASIS=app`；不需要 `PICO_SWAN_ENABLE=1`（有真 `/dev/lq` 时 builder 自动参与选择，同文件 `:2`） | 部分【推断】 |
| `selftest` | 见 §4.6；`mean_y_range` 的值**今天是错的**（§5.4） | 部分【待定】 |

### 1.4 协处理器模块怎么进客体：两条路，推荐第二条

- **路 A：伪 vendor_boot ramdisk（`vendor_modules`）**。把 9 个 `psl_*` 模块也放进 `kernel_modules` 树，`vendor_modules` 列出它们，psl 按 `modules.dep` 求闭包、生成 `modules.load`，PSL initramfs 在 switch_root 之前 insmod（格式与解析 `devtools/psl/emu.py:855-874`）。好处：节点在客体 `mdev -d -s` 的冷扫描时就已存在，§4.4 的竞争窗口消失。坏处：`/lib/modules` 是平铺的、在 rootfs 里没有对应记录，客体里不能 `modprobe` / `rmmod` 重载——对开发工具是实打实的损失。
- **路 B（推荐）：客体包 `psl-emu-vivian`**，装一棵正常的 `/lib/modules/6.12.58-stageb-emu/extra/` + `depmod` + 一个 `modules-load` 式的 systemd 单元，按 `modules.list` 的顺序加载。好处：`modprobe`、`rmmod`、`dmesg` 都正常，重载链路、故障注入都能在客体里做；`guest_units` 有东西可检查。坏处：节点在启动后期才出现，要按 §4.4 的规则等。
- 两条路都要 `kernel_modules` 里有 `virtio_blk` / `zram` / `zsmalloc`（§1.3）。

---

## 2. QEMU 命令行

### 2.1 模型真正需要什么

| 需求 | 依据 |
|---|---|
| `virt` 机器 **有 MSI 控制器**：GICv3+ITS 或 GICv2m 都行；`its=off` 的 GICv3 下 QEMU 直接拒绝 MSI 设备（`msi_init` 失败） | 【确认】`stageb-qemu/docs/p0-stock-boot.md:38`、`:240`、`stageb-qemu/docs/p0-feasibility.md:38` |
| TCG 下不写 `gic-version` 得到 **GICv2m，也能用**（真机是 GICv3） | 【确认】`stageb-qemu/docs/p0-stock-boot.md:37` |
| 32 个**普通 MSI**（不是 MSI-X），multi-MSI 在 ITS 与 GICv2m 上都支持 | 【确认】`stageb-qemu/docs/p1-qemu-build.md:26`（需求）、`stageb-qemu/docs/p0-dep-copro_pcie.md:160`、`:384` |
| 一个 PCIe 槽：`1e93:100b`，BAR0 64 KiB / BAR2 16 KiB / BAR4 **128 MiB**，都是 64 位内存 BAR | 【确认】`stageb-qemu/qemu/overlay/hw/misc/vivian/vivian-ep.h:28-29`、`:40-42`、`stageb-qemu/docs/p1-qemu-build.md:8` |
| BAR4 用 64 位可预取窗口或 32 位窗口都放得下 | 【确认】`stageb-qemu/docs/p0-stock-boot.md:240`；拓扑 2 的实测就是"BAR 在 32 位窗口"（`stageb-qemu/README.md:184`） |
| 设备主动 DMA（要 Bus Master）、`QEMU_CLOCK_VIRTUAL` 定时器 | 【确认】`stageb-qemu/docs/p1-qemu-build.md:26` |
| **不需要** DTB：配置 (b) 的驱动按 PCI id 绑定，阶段 B 自己就用 QEMU 内置设备树跑 | 【确认】`stageb-qemu/stock/bringup/run-mainline.sh:7-8`、`:41`、`stageb-qemu/docs/b8-driver.md:45` |
| 内存：客体 2 GiB 够；模型自己在宿主上另占约 42 MiB（hdma-xfer 21 MiB + a55-shm 16 MiB + lq-buf 4 MiB） | 【确认】`stageb-qemu/qemu/overlay/hw/misc/vivian/vivian-vspace.h:45`、`:51`、`:56`；psl 默认 2048 MiB（`devtools/psl/emu.py:77`） |

### 2.2 psl 已经设了什么

`devtools/psl/emu.py:1043-1057` 的固定参数（容器里）：

```
-name <容器名> -M virt -cpu max,pauth-impdef=on -smp 4 -m 2048 -accel tcg,thread=multi
-display none -no-reboot -kernel /emu/kernel -initrd /emu/initrd.img -append <命令行>
-drive file=/emu/root.qcow2,if=none,id=root,format=qcow2,discard=unmap,detect-zeroes=unmap
-device virtio-blk-pci,drive=root
-netdev user,id=net0,hostfwd=tcp::<端口>-:22  -device virtio-net-pci,netdev=net0,romfile=
-virtfs local,path=/share,mount_tag=pslshare,security_model=none,id=share
-chardev socket,id=serial0,path=/run/psl-emu/serial.sock,server=on,wait=off,logfile=/emu/serial.log,logappend=off
-serial chardev:serial0  -monitor unix:/run/psl-emu/monitor.sock,server=on,wait=off
<后端的 qemu_args…>
```

对照阶段 B 的运行器（`stageb-qemu/stock/bringup/lib.sh:25`、`:219-223`）：`-M virt,gic-version=3 -cpu max -smp {1|2} -m 2G -nodefaults -display none -serial stdio -no-reboot`，加 `-dtb`（仅原厂内核）与确定性配方 `-icount shift=0,sleep=off -seed 42 -rtc base=…,clock=vm`（`:27`）。

| 项 | psl | 阶段 B | 判断 |
|---|---|---|---|
| machine | `-M virt`（TCG → GICv2m） | `-M virt,gic-version=3`（ITS） | 都能用；GICv2m 的 SPI 数（virt 上 64 个）要同时供 virtio-blk / virtio-net / virtio-9p 的 MSI-X 和 vivian 的 32 个 MSI，余量不大【推断】。想要 ITS，`-M gic-version=3` 能否靠 `qemu_args` 追加取决于 QEMU 对重复 `-machine` 的合并行为【推断，未验证】；稳妥做法是请 devtools 加一个环境变量（它已经有 `PSL_EMU_CPU`、`PSL_EMU_9P_MODEL` 这类口子，`devtools/psl/emu.py:31-32`） |
| cpu | `max,pauth-impdef=on`（PAuth 用 impdef 算法，理由 `devtools/psl/emu.py:169-173`） | `max` | 不影响模型；客体仍看到 PAuth【推断】 |
| smp / 内存 | 4 核 / 2048 MiB，可用 `psl emu start --smp/--memory` 改（`devtools/psl/emu.py:1820`、`:1342-1345`） | 1 核（确定性）/ 2 核 | 不冲突。模型在 SMP 下能用，只是 transcript 不逐位可复现（`stageb-qemu/docs/p1-qemu-build.md:12`） |
| 加速器 | `-accel tcg,thread=multi` | 无（默认单线程 TCG） | **与 `-icount` 冲突**：mttcg 下不能用 icount【推断】。对开发用途不需要 icount，所以不是阻塞项，只是"确定性配方在这个后端里拿不到" |
| 显示 | `-display none` | `-display none` | 一致；见 §6 |
| DTB | 不传 | 原厂内核必须传，且 DTB 与 `-machine/-cpu/-smp/-m` 必须逐项匹配（`stageb-qemu/stock/bringup/lib.sh:136-144`，`stageb-qemu/stock/dts/make-virt-dtb.sh:11-14`） | 配置 (b) 不需要；配置 (a) 需要为 psl 的那套机器参数**重新生成**一个 DTB（`make-virt-dtb.sh -M virt -c 'max,pauth-impdef=on' -s 4 -m 2048M`，`stageb-qemu/stock/dts/make-virt-dtb.sh:25-29`），现成的 `out/dts/*.dtb` 一个都不能用 |
| `-nodefaults` | **没有** | 有 | psl 自己给了 serial / monitor / 显示，默认设备的影响【推断】可忽略 |

### 2.3 四个真冲突（只靠 `qemu_args` 解决不了）

1. **docker volume 挂不进去**。阶段 B 的 QEMU 在 volume `psl-stageb-qemu` 里（`stageb-qemu/qemu/run-qemu.sh:32`），而 `docker run` 的参数是写死的：`-v <base>:/base:ro -v <实例目录>:/emu -v <共享目录>:/share -v <emu/in-container>:/opt/psl-emu:ro`（`devtools/psl/emu.py:1067-1075`）。没有任何后端字段能再加一个 `-v`。**必须把 QEMU 打进镜像**（`qemu_image`）。
2. **slirp（`-netdev user`）很可能不在这个 QEMU 构建里**。configure 参数里没有 `--enable-slirp`（`stageb-qemu/qemu/in-container-build.sh:32-46`），工具镜像也没装 `libslirp-dev`（`stageb-qemu/docker/Dockerfile.base:4-12`），而 QEMU 的用户态网络自 7.2 起依赖外部 libslirp【推断】。`psl emu` 的 SSH 通路**完全**建立在 `-netdev user,hostfwd=…` 上（`devtools/psl/emu.py:1051`），没有它 `psl deploy/run/logs/shell/gdb` 全部不可用。
3. **9p（`-virtfs`）很可能也不在**。同样没有 `libcap-ng-dev` / `libattr1-dev`，QEMU 的 `local` 9p 后端在 Linux 上需要它们【推断】。`-virtfs` 是 psl 固定参数（`devtools/psl/emu.py:1053`），失败会导致 QEMU 根本起不来；客体的 `/mnt/host` 也靠它（`devtools/pkgs/psl-emu-guest/PKGBUILD:4`）。
   → 2 和 3 合起来的结论：**给 devtools 用的 QEMU 必须重新构建一次**（同一 overlay、同一上游版本，configure 加 slirp + virtfs，镜像里再装 socat）。重新构建会得到**与 `MODEL_VERSION` 不同的二进制哈希**，所以它不能冒充 P3 的参考二进制（§8）。
4. **PCI 槽撞车**。psl 先创建 virtio-blk-pci、virtio-net-pci、virtio-9p-pci（`-virtfs` 会生成一个 PCI 设备），它们在 `pcie.0` 上按创建顺序自动分配 `00:01.0`、`00:02.0`、`00:03.0`【推断】。阶段 B 拓扑 0 默认 `bus=pcie.0,addr=0x2`（`stageb-qemu/stock/bringup/lib.sh:123`）**正好撞上 virtio-net**。解决：`-device vivian-ep,…` 不写 `bus`/`addr`，让 QEMU 自动选下一个空槽；配置 (b) 的驱动按 PCI id 绑定，BDF 无所谓（`stageb-qemu/stock/bringup/run-mainline.sh:64` 的检查正则就同时接受 `00:02.0` 和 `04:00.0`）。

另外两点不是冲突但要知道：

- `transcript=` 的路径是**容器内**路径，用 `{state}` 占位符落到实例目录（`devtools/psl/emu.py:1058-1059`，容器内 `/emu` = `devtools/out/emu/<名字>/`），这样 transcript 会写进实例目录，和 `serial.log` 并排。不要指向 `/stageb/...`：那是阶段 B 容器的约定，devtools 容器里没有。
- `-icount` 不用也不该用：除了与 mttcg 冲突，确定性配方还要求 `-smp 1`、固定 `-rtc`、固定 initramfs（`stageb-qemu/README.md:153`），这些 psl 都不提供，而且对交互式开发没有意义。

---

## 3. 内核：(a) / (b) / (c) 三条路，正面回答

devtools 客体 = stageA 的 Arch Linux ARM rootfs + systemd + udev，启动链是 PSL initramfs + 伪 vendor_boot ramdisk（`devtools/psl/emu.py:3-13`）。它对内核的要求，可以直接从 **psl 默认用的 stageA 测试内核**里读出来（这是唯一已经跑通的参照）：

| 客体依赖 | stageA 测试内核（`stageA/out/test-kernel/config`） | 原厂 GKI config（`stageA/kernel-test/stock-gki-6.12.58-android16.config`） | 主线 `6.12.58-stageb` base |
|---|---|---|---|
| `DEVTMPFS` | **not set**（`:1723`） | **not set**（`:1869`） | not set（`stageb-qemu/kernel/gki-like.fragment:14`，逐字复制 stageA） |
| `FHANDLE` | not set（`:234`） | not set（`:260`） | not set |
| 9p 主机共享（`NET_9P` + `NET_9P_VIRTIO` + `9P_FS`） | `=y` / `=y` / `=y`（`:1556`、`:1558`、`:6368`） | `NET_9P=m` 但 **`NET_9P_VIRTIO` not set**（`:1712`）、**`9P_FS` not set**（`:7213`） | **`NET_9P` not set**（`stageb-qemu/kernel/stageb.fragment:383`，`NETWORK_FILESYSTEMS` 同 `:384`） |
| virtio-net（SSH 的唯一通路） | `=y`（`:2442`） | **not set**（`:2320`） | **not set**（`stageb-qemu/kernel/stageb.fragment:193`，`NETDEVICES` 同 `:380`） |
| virtio-blk（根文件系统） | `=m`（`:2087`） | `=m`（`:2068`） | `=m`（`stageb-qemu/kernel/stageb.fragment:189`） |
| zram / zsmalloc（`psl-zram.service`） | `=m` / `=m`（`:2065`、`:943`） | `=m` / `=m` | 片段写 `=m`（`stageb-qemu/kernel/gki-like.fragment:137-138`），但构建时 `modules.keep` 以外的 `=m` 一律关掉（`stageb-qemu/kernel/modules.keep:1-3`），实测 `# CONFIG_ZRAM is not set` |
| ext4 / tmpfs / cgroups / epoll / signalfd / inotify | 有 | 有（`:197`、`:269-271`、`:7086`、`:7152`） | ext4 `=y`（`stageb-qemu/kernel/stageb.fragment:361`） |

**关键事实**：没有 devtmpfs 不是阻塞项——devtools 客体本来就为"原厂式内核"设计，`/dev` 由 busybox `mdev -d -s` 守护进程建（`stageA/rootfs/overlay/usr/lib/systemd/system/psl-devnodes.service:4`、`stageA/rootfs/overlay/usr/lib/psl/mdev-daemon:1-5`），`psl emu` 的注释也写明"原厂式内核没有 devtmpfs"（`devtools/psl/emu.py:126`）。真正卡死的是 **9p 和 virtio-net**。

### 3.1 配置 (a)：原厂 GKI Image + 原厂 copro 模块 —— **不行**

1. **技术上**：没有 `9P_FS`、没有 `NET_9P_VIRTIO`（上表）→ `/mnt/host` 挂不上；没有 `VIRTIO_NET` → `-netdev user,hostfwd` 后面没有网卡 → **SSH 进不去**，`psl` 的全部开发闭环失效。想补这两样只能走 ACK 路线自编模块，而 `9pnet` 是签名的 GKI 模块、它的导出符号受保护（未签名的 `9pnet` 被拒：`exports protected symbol p9_client_cb`，`stageb-qemu/docs/p0-stock-boot.md:205`），自编 `9pnet_virtio` 要导入 `p9_client_*`，能不能过"允许导入表"未经验证【推断：风险高】。
2. **运行方式上**：原厂模块在 `/fwfs`（原厂 `vendor_dlkm`/`system_dlkm`，`stageb-qemu/stock/boot/copro-modules.order` 里全是 `/fwfs/...` 路径），还要两个桩模块；而 psl 的容器挂载表是写死的（§2.3 第 1 条），没法把 `/fwfs` 挂进去。
3. **政策上**：devtools 明文规定"模拟器只用开源组件…**不含任何原厂文件**"（`devtools/DESIGN.md:13`）。配置 (a) 与这条直接矛盾。

**判决：(a) 出局**，不是"难"，是三条独立理由各自都足够。

### 3.2 配置 (c)：原厂 Image + 洁净室驱动 —— 同样出局

(c) 换的是模块，内核还是原厂 Image，§3.1 的第 1 和第 3 条照样成立；而且 (c) 依赖原厂签名的 `rpmsg_ns` / `virtio_rpmsg_bus`（`stageb-qemu/README.md:152`、`stageb-qemu/docs/p0-feasibility.md:65`），仍是原厂文件。

### 3.3 配置 (b)：主线 `6.12.58-stageb` + 洁净室驱动 —— **推荐，但要一个新变体**

`base` 变体今天也跑不起客体（上表：9p、virtio-net、zram 都被关掉；`# CONFIG_NET_9P is not set` 等是 `stageb.fragment` 的 `[trim]` 条目，刻意为之）。要加回的 CONFIG（最小集）：

| CONFIG | 为什么 |
|---|---|
| `NETDEVICES=y`、`VIRTIO_NET=y` | SSH（`-netdev user,hostfwd` → 客体 22） |
| `NETWORK_FILESYSTEMS=y`、`NET_9P=y`、`NET_9P_VIRTIO=y`、`9P_FS=y` | `/mnt/host`（`mount_tag=pslshare`） |
| `ZRAM=m`、`ZSMALLOC=m`（+ 相应 backend，stageA 用 `ZRAM_BACKEND_LZ4`）并把两者加进 `kernel/modules.keep` | `psl-zram.service`；而且 psl 强制要求模块树里有 `zram`/`zsmalloc`（`devtools/psl/emu.py:101`、`:842`） |
| `virtio_blk` 留 `=m`（已满足） | 根文件系统；psl 的伪 vendor_boot ramdisk 就靠它 |
| 可选：`TMPFS_XATTR`、`FHANDLE`、`USER_NS` | stageA 测试内核都**没有**开（`stageA/out/test-kernel/config:203`、`:234`），所以**不需要**——客体已经在没有它们的内核上跑通 |

**对阶段 B 结果的影响：加一个变体，不动 `base`/`debug`，所以 P3 / B6 / B8 的冻结结果不受影响。**依据：`kernel/build-kernel.sh` 的变体是参数化的、产物按变体分目录（`stageb-qemu/kernel/build-kernel.sh:5`、`:15-17`、`:30`），而 `stageb.fragment` 的每一行都在构建后被断言（`stageb-qemu/kernel/stageb.fragment:6-8`）——所以**不能**直接改 `stageb.fragment` 的 `[trim]` 行：那会改变 `base`，使 170 个配置 (b) 的 P3 结果文件全部需要重跑和重新冻结。正确做法是新增 `kernel/emu.fragment` + `build-kernel.sh` 接受第三个变体名 `emu`，`CONFIG_LOCALVERSION="-stageb-emu"`（版本号不同，模块树和 vermagic 自然分开）。

副作用与代价【推断】：
- 多一次 4–9 分钟的内核构建和约 20 MB 的 Image，`psl-stageb-kbuild` volume 增长。
- `emu` 变体的驱动要单独编一套（`drivers/build.sh` 按内核变体输出 `out/drivers/mainline/<变体>/`），因为 vermagic 和 CRC 跟着内核走（原厂内核上的规则见 `stageb-qemu/docs/p0-stock-boot.md:220`）。
- `emu` 变体**不进差分矩阵**：它的网络/9p 代码不影响协处理器通路，但它也不是 P3 的参考对象，文档里要写明"开发用变体，不作差分证据"。

---

## 4. `/dev/literpc*`、`/dev/lq`、`/dev/copro_*` 出现的条件

### 4.1 节点清单

| 节点 | 谁注册 | 时机 |
|---|---|---|
| `/dev/literpc_ctrl<N>`（控制设备）、`/dev/literpc<M>`（端点，含 AP 侧名字服务 `literpc0`） | (b)/(c)：`psl_literpc`（主线 `rpmsg_char` + `rpmsg_ctrl` 派生）；(a)：`copro_literpc` | rpmsg 设备出现之后，即 virtio / 资源表 / 0xa55 走完 |
| `/dev/lq` | (b)/(c)：`psl_litequeue`；(a)：`copro_litequeue` | **上线时**（首次上线先注册 `/dev/lq`，与原厂相同的出现顺序）【确认】`stageb-qemu/docs/driver-plan.md` §7.1 的结论摘在 `stageb-qemu/README.md:166`；原厂实测 insmod 后约 78 s 才注册（`stageb-qemu/docs/p0-stock-boot.md:88`） |
| `/dev/copro_sensor`、`/dev/copro_ctrl`、`/dev/copro_tracker` | `psl_copro_sensor`（自建平台设备） | **probe 起就存在、与链路状态无关**【确认】`stageb-qemu/docs/b8-driver.md:44`、`:131` |
| `/dev/copro_als` | `psl_copro_als` | 同上（misc 动态次设备号） |

### 4.2 模块加载顺序

- 配置 (b)（9 个）：`rpmsg_ns` → `psl_virtio_rpmsg_bus` → `psl_vivian_pci` → `psl_vivian_mbox` → `psl_liteipc` → `psl_vivian_virtio` → `psl_literpc` → `psl_litequeue` → `psl_vivian_testctl`【确认】`out/drivers/mainline/base/modules.list`（本文读到的生成时间 2026-12-11T20:16:21Z）。
- 加 B8 传感器通路（12 个）：上表之后 `psl_copro_sensor` → `psl_copro_als` → `psl_time_sync`【确认】`out/drivers/mainline/base/modules-b8.list`；顺序理由（ALS 依赖 `psl_copro_sensor.ko`）见 `stageb-qemu/docs/b8-driver.md:40`。
- 加 B6 HDMA（12 个）：`psl_dw_edma` → `psl_vivian_hdma` → `psl_hdma_test`【确认】`out/drivers/mainline/base/modules-hdma.list`。开发后端里 `psl_hdma_test`、`psl_vivian_testctl` 可以不装（纯测试模块）【推断】。
- 配置 (a) 的顺序在 `stageb-qemu/stock/boot/copro-modules.order`（13 个，两行 `#STUB` 必须由调用方替换），本后端用不到。

### 4.3 模型侧必须走到的握手里程碑

| 里程碑 | 可观察的判据 |
|---|---|
| 枚举：`1e93:100b`，BAR0/2/4 已分配 | `stageb-qemu/stock/bringup/run-mainline.sh:64` 的正则 `^0000:0[04]:0[02]\.0 id=0x1e93:0x100b` |
| 32 个 MSI 已启用 | `MSI@0x50 enabled=1 capable=32 (MMC=5) enabled_vectors=32 (MME=5)`（同文 `:66`） |
| auxiliary 子设备出现（B1 的提供者槽） | `bringup: auxiliary devices: …`（同文 `:67`） |
| IPC 域上线 + 握手 | 配置 (a) 的判据是 `ipc domain N set to online successfully`（`stageb-qemu/stock/bringup/run-stock.sh:103`）；开机 IPC stall 在 **1.8 / 2.6 / 4.6 / 6 s** 结束，8/8 无干预起来【确认】`stageb-qemu/README.md:218` |
| 资源表 + 0xa55 → virtio / rpmsg 上线 | 之后才有 `/dev/literpc*` |
| LiteQueue 上线 | 之后才有 `/dev/lq`；AP 实例命令每 1.5 s 重试、最多 51 次（`stageb-qemu/docs/device-spec.md` §13.3） |

即：**上电后几秒内自动走完，不需要任何外部触发**。

### 4.4 谁建节点，以及已知的时序坑

- 两个内核都没有 devtmpfs（§3），**udev 不会建节点**；客体里由 `psl-devnodes.service` 跑 `busybox mdev -d -s`（先绑 netlink 再冷扫描，`Type=forking`，`Restart=always`）建（`stageA/rootfs/overlay/usr/lib/psl/mdev-daemon:1-5`、`stageA/rootfs/overlay/usr/lib/systemd/system/psl-devnodes.service:12-17`）。systemd-udevd 仍在跑，只负责规则、属性和设备单元（同文件 `:3`）。
- 阶段 B 的 initramfs 用的是同一个机制（常驻 `mdev -d`，`stageb-qemu/docs/p0-stock-boot.md:88`），所以**阶段 B 观测到的竞争在 devtools 客体里同样成立**：
  - **节点 vs uevent 竞争（O-1）**：调试内核上 PCI rescan 之后，sysfs 里 `literpc_ctrl0`（244:0）已经出现，而 `mdev -d` 要在收到 uevent 后 **44–72 ms** 才 `mknod`；在这个窗口里 `open("/dev/literpc_ctrl0")` 得 ENOENT。`/dev/lq` 同样滞后 53 ms。base 内核上窗口只有 0.08 ms【确认】`stageb-qemu/docs/p3-fixes.md` §6.0、§6.2（表中 `o1watch-debug`、`o1earlyb` 两行）。
  - **结论性的修法**（阶段 B 已采用，devtools 侧的工具和 selftest 应照抄）：打开新建设备的节点之前，等节点存在、是字符设备、且 `st_rdev` 等于 sysfs 的 `dev`（≤ 10 s，10 ms 一次）；remove 之后要等旧节点被 mdev 删完再 rescan【确认】`stageb-qemu/docs/p3-fixes.md` §6.3。
  - 别只等 sysfs：`/sys/class/literpc/literpc_ctrl0` 出现**不**代表 `/dev` 节点已经在。
- 传感器节点没有这个问题的"链路"部分（probe 起就存在），但仍要等 mdev 建出节点；**首次打开才建会话**：客户端计数 0→1 的 `open()` 向模型发 OPEN 建会话，回到 0 的 `close()` 拆会话；上限 5 个 fd；读线程的闸门是"本会话内有过一次成功的路由类型配置"【确认】`stageb-qemu/docs/b8-driver.md:80-83`。也就是说：**节点在、但不配置就没有数据**。
- 链路断开/重连：上线 100 ms 后的 delayed work 重建会话并重发每个节点最后一条成功配置，失败每 1 s 重试共 5 次；没有客户端时什么都不做【确认】`stageb-qemu/docs/b8-driver.md:76`。

### 4.5 配置 (b) 下 `psl-copro-vivian.service` 的建议形态【推断】

`After=psl-devnodes.service`、`Wants=psl-hardware.target`，按 `modules.list` 顺序 `modprobe`，然后用上面的 `wait_devnode` 规则等 `/dev/literpc_ctrl0` 与 `/dev/lq`（超时 30 s 就 `exit 1` 并打印 `dmesg` 尾部），最后打印一行 `modules loaded`（给 `selftest.logs` 当判据）。注意 `psl emu` 会屏蔽 `psl-remoteproc.service`（`devtools/psl/emu.py:123`），不要依赖它。

### 4.6 `selftest` 能检查什么

`psl selftest` 的后端相关判据只有 4 个键（`devtools/emu/backends/README.md:30-37`），类型在加载时就被校验（`devtools/psl/emu.py:271-308`）：

| 键 | 建议值 | 依据 / 状态 |
|---|---|---|
| `copro_probe` | `{"args": ["lookup", "brpc_tracking_svr"], "regex": "0x[0-9a-fA-F]+"}` | 模型的 V 侧名字服务确实有 `brpc_tracking_svr`（默认地址 0x406）【确认】`stageb-qemu/qemu/overlay/hw/misc/vivian/vivian-svc-tracking.c:8`、`:231`；与 copro-sim 的判据完全一样（`devtools/local/emu/backends/copro-sim.json:30`），所以可以照抄 |
| `logs` | ① `--user-unit monado.service` → `Using builder pico_swan`（与 copro-sim 相同，`devtools/local/emu/backends/copro-sim.json:27`）；② `-u psl-copro-vivian.service` → `modules loaded`（新单元自己打印）；③ `--kernel` → `psl_vivian_pci`（内核日志里有驱动名） | ① 【确认】；②③【推断，正则待实测确认】。`psl logs` 的参数形式见 `devtools/README.md` §2 命令表 |
| `system_name_regex` | `\((?:[^(),]+, )?device\)` | 【确认】系统名是 `PICO Space Pro (<源名>)`（`monado-pico/monado/src/xrt/drivers/pico_swan/pico_swan_hmd.c:871`），`device` 源的名字就是 `"device"`（`monado-pico/monado/src/xrt/drivers/pico_swan/pico_swan_source.c:472`）；正则形状照 copro-sim 的 `sim` 版本改 |
| `mean_y_range` | **今天填不对**，见 §5.4 | 【待定】 |

通用判据（不在后端描述里，但后端必须满足）：`openxr-hello --check` 退出 0、≥ N 帧位姿、时间戳**严格递增**、`VALID+TRACKED ≥ 80%`、`moved > 0.01 m`（`devtools/psl/selftest.py:141-154`）。第 4 条就是 §5.3 那个 `confidence` 问题会踩中的地方。

---

## 5. pico-copro 读 IMU 与位姿的最小场景

### 5.1 模型侧要开什么

| 能力 | 开关 | 默认 | 不开的后果 |
|---|---|---|---|
| 位姿（`SlamDataQueue`，0x190 字节/元素，100 Hz） | 属性 `pose-producer=on`（或钩子 `pose on`）；速率 `slam-rate-hz`（默认 100） | **off** | 队列里永远没有新元素。默认关是刻意的：difftest 要确定的元素数【确认】`stageb-qemu/docs/device-spec.md` §13.5（"**默认关**（评审后修订）"一段）、属性定义 `stageb-qemu/qemu/overlay/hw/misc/vivian/vivian-ep.c:980-981` |
| 追踪服务 `brpc_tracking_svr` | 总是在（realize 时登记，地址属性 `svc-addr-tracking` 默认 0x406） | 开 | — |
| 位姿生产者的运行条件 | **START 已发、队列存在、`link = up`** 三者同时成立 | — | 【确认】`stageb-qemu/docs/device-spec.md` §13.5 |
| IMU / 传感器事件 | 属性 `sensor-run=timer`（`QEMU_CLOCK_VIRTUAL` 定时器按各类型周期产生事件；`step` 模式只有钩子能产生） | `step` | 没有钩子就一条数据都没有【确认】`stageb-qemu/docs/b8-model.md` §2.2（"步进模式（默认，`sensor-run=step`）" / "定时模式（`sensor-run=timer`）"） |
| 传感器服务 `sensor_vivian_svr` | 总是在（`svc-addr-sensor` 默认 0x412）；**完全被动**：没有客户端时不记 transcript、不起定时器 | 开 | 【确认】`stageb-qemu/docs/b8-model.md` §1 末段"**被动性**" |
| `imu_raw_q` / `flick_data_q` 队列 | 由客户端的 **OPEN** 请求在回复之前登记（`imu_raw_q`：e_sz 0xc0、e_cnt 128，缓冲在传感器集线器 SRAM） | — | 【确认】`stageb-qemu/docs/b8-model.md` §2.1 |
| 时间同步对端 | 属性 `tsync`（默认 false）；开了之后位姿生产者改用同一个 V 时钟 | off | 开发后端建议**不开**：它需要 `-cpu max,cntfrq=19200000` 这类配方（`stageb-qemu/docs/b8-timesync-spec.md:108`），而 psl 的 `-cpu` 是固定的（§2.2） |

**没有钩子脚本能用吗？能。** 两个属性（`pose-producer=on`、`sensor-run=timer`）就够，二者都能写进 `-device vivian-ep,…`，也就是能写进 `qemu_args`。失去的是：注入故障、单步产生指定条数事件、`ap-queue` / `create-queue` / `produce` 这类精确控制、以及 `scenario=` 场景文件（固定虚拟时间注入消息）——换句话说**失去的是测试能力，不是功能**。`hook` 还是 QOM 属性（`stageb-qemu/qemu/overlay/hw/misc/vivian/vivian-ep.c:1028-1031`），将来要用可以经 QMP；但 `psl emu` 只开了 HMP 监视器套接字（`devtools/psl/emu.py:1057`、`:1123-1131` 的 `monitor_command`），没有 QMP 套接字——**HMP 里设 QOM 属性需要 `qom-set`，HMP 有这条命令**，所以理论上 `psl emu` 的监视器通路能触发钩子【推断，未验证】。

### 5.2 客体侧要跑什么

1. 装 `psl-emu-guest` + `psl-emu-copro` + `psl-emu-vivian`（§1.4），`psl devkit install --profile emu` 会按 `guest_packages` 装（`devtools/DESIGN.md` §2 的 `psl devkit` 行）。
2. 按 §4.2 的顺序加载模块，等 `/dev/literpc_ctrl0`、`/dev/lq`（§4.4 的规则）。
3. 位姿：`monado.socket` → `monado.service`（null 合成器），`pico_swan` 从 `/dev/lq` 的 `SlamDataQueue` 读；它自己经 `brpc_tracking_svr` 做 `createDataChannel` + `START`（`monado-pico/README.md:340` 描述了这套 START/STOP 序列），**所以队列与 START 都由客体产生，模型不需要预建**（V 侧队列缓冲由模型在 `createDataChannel` 时分配，`stageb-qemu/docs/device-spec.md` §13.1）。
4. IMU：打开 `/dev/copro_sensor` 并下配置 ioctl `0x40016d08`（类型→节点的路由表见 `stageb-qemu/docs/b8-driver.md:81-83`），`sensor-run=timer` 下数据就会流进来。`userspace/sensor-tests/sensor-smoke.c` 是阶段 B 自己的客体测试程序（`stageb-qemu/docs/b8-model.md` §1 表），可以作为 devtools 侧写 `psl copro`/示例程序的参照。

### 5.3 **必须先修的一条：`confidence`**

- 模型写 `status40 = 1`、**`confidence = 3`**【确认】`stageb-qemu/qemu/overlay/hw/misc/vivian/vivian-lq.c:874-875`，规格同（`stageb-qemu/docs/device-spec.md` §13.5 的 six_dof 一行）。
- `pico_swan` 按原厂规则**只认 `confidence == 1`** 为"位置有效"，`status40` 和 `confidence` 都只按 `== 1` 判断；位置 VALID+TRACKED 的唯一条件是 `confidence == 1`【确认】`monado-pico/README.md:23`、`:107`、`:110`。
- 后果：Monado 会把位置标成无效，`openxr-hello --check` 的 `VALID+TRACKED ≥ 80%` 判据必然失败（`devtools/psl/selftest.py:151`），`mean_y_range` 的样本集会是空的。**也就是说：不动模型，这个后端连 selftest 的位姿步骤都过不去。**
- 建议修法（阶段 B）：新增属性 `pose-confidence`（UINT8，**默认 3**），`-device vivian-ep,pose-confidence=1` 时写 1。默认值不变 → P3 / B6 / B8 的冻结结果逐字节不变（唯一用到位姿生产者的运行名是 `cli`，`pose-producer=on`、50 个位姿，`stageb-qemu/README.md:183`）。工时：模型 + qtest 约 1–2 小时【推断】。
- **【已实现，B10】**：属性 `pose-confidence`（UINT8，默认 3）已加进 `vivian-ep`，`-device vivian-ep,pose-confidence=1` 时位姿的两处 six_dof（`pose` 与 `pose2`）的 `confidence` 字节都写 1；默认值 3 时产物逐字节不变（证据见 `docs/b10-devtools-qemu.md` §2）。
- 另一个选择是把生产者的 `confidence` 直接改成 1（更"真实"：原厂语义里 1 才是正常值，参照 `monado-pico/README.md:169` 的合成源），但那会改变 `cli` 运行的用户可见输出与 transcript，要重新冻结参考——不建议。

### 5.4 客体会看到什么数据：合成、确定但**坐标基不对**

- 轨迹（确定性，只依赖 seq 与周期 T）：`t = seq·T`；绕 +Y 匀速 0.5 rad/s 偏航；位置 **(0.1·sin t, 1.6, 0.1·cos t) m**；速度/角速度取解析导数【确认】`stageb-qemu/docs/device-spec.md` §13.5。文档自己就写了"数值不代表真机坐标约定（原始队列与应用位姿可能差绕 Z 90°，未定【推断】）"。
- `pico_swan` 的换轴是 **向量 (x,y,z)→(−y,x,z)**（四元数同理），作用在位置、速度、加速度、角速度上，然后在换轴后的坐标里加头部偏移；`status40 == 1` 时偏移取 six_dof 的 `+0x60`【确认】`monado-pico/README.md:121-122`、`:355`。模型的 `+0x60` 是 0（`stageb-qemu/docs/device-spec.md` §13.5），所以偏移为 0。
- 于是应用看到的是 **(−1.6, 0.1·sin t, 0.1·cos t)**：**高度 y ≈ 0.1·sin t，平均约 0**，而不是 1.6 m。copro-sim 的 `[1.3, 1.9]` 之所以成立，是因为它的合成源**按 app→raw 逆变换写入**（`monado-pico/README.md:169`、`:318`、`devtools/local/emu/backends/copro-sim.json:24`）；阶段 B 的模型是直接按原始基写的。
- 三个可选处置【推断】：
  1. **`monado_env` / `vivian-qemu.env` 加 `PICO_SWAN_BASIS=raw`**（不换轴，`monado-pico/README.md:185`）→ app 的 y 就是 1.6，`mean_y_range` 可以沿用 `[1.3, 1.9]`（草案 JSON 取这条）。代价：这个后端下的坐标基与真机不同，`PICO_SWAN_BASIS` 本身还是"推测，待真机核对"（`monado-pico/README.md:21`）。
  2. 保持 `basis=app`，把 `mean_y_range` 定成 `[-0.2, 0.2]`——但这与"STAGE 空间里的平均高度"的本意（人头高度）冲突，而且 `moved > 0.01 m` 仍能过（轨迹直径 0.2 m）。
  3. 阶段 B 给生产者加一个 `pose-basis=raw|app` 属性（默认 `raw` = 现状），`app` 时按逆变换写 1.6 m 的站立高度。最干净，但多一项模型工作。
- **决定与实现【已实现，B10】：取第 3 案**——`vivian-ep` 新增属性 `pose-basis=raw|app`（默认 `raw` = 今天的轨迹，冻结结果不动）。`app` 时位置、四元数矢量部、线速度、线加速度、角速度按换轴的逆变换 `(x,y,z)→(y,−x,z)` 写入（写出的位置是 `(1.6, −0.1·sin t, 0.1·cos t)`），于是应用侧看到站立高度 1.6 m 与直径 0.2 m 的圆。
  - 为什么不取第 1 案（`PICO_SWAN_BASIS=raw`）：那条路要求客体用一个与真机不同的坐标基，而 `PICO_SWAN_BASIS` 本身还是"推测、待真机核对"；取第 3 案后**客体侧的基与真机相同**，`vivian-qemu.env` 不必写这个推测性的开关，默认的 `PICO_SWAN_BASIS=app` 就对，selftest 的 `mean_y_range [1.3, 1.9]` 直接成立。
  - 第 3 案**包含**第 1 案：devtools 若仍想走环境变量那条路，只要不写 `pose-basis=app`（默认 `raw`）再设 `PICO_SWAN_BASIS=raw` 即可，模型侧两条路都在。
  - 第 2 案（把 `mean_y_range` 改成 `[-0.2, 0.2]`）被放弃：它与"STAGE 空间平均头高"的本意冲突。
  - 实现保持确定性与解析性：没有新的随机数、不读宿主时间，只依赖 `seq` 与周期 T（`docs/device-spec.md` §13.5、`docs/b10-devtools-qemu.md` §2）。
- 确定性：没有 `-icount` 时 transcript 的时间戳每次不同，但访问序列相同（`stageb-qemu/docs/p1-qemu-build.md:12`）。生产者按 `QEMU_CLOCK_VIRTUAL` 走，TCG + mttcg 下客体读到的元素条数**每次都会不同**【推断】——selftest 只检查帧数下界、时间戳单调、平均高度区间，这些对条数不敏感，所以可以接受。
- 时间戳单调性：头 `+0x08` = V 时钟，`pose.timestamp = v_ns − 2 ms`，`v_ns = QEMU_CLOCK_VIRTUAL + vclock-offset`（默认 1e12 ns）【确认】`stageb-qemu/docs/device-spec.md` §13.5 → 严格递增，满足 selftest 的要求。

---

## 6. 同时开 virtio-gpu 显示会不会冲突

| 维度 | 判断 |
|---|---|
| PCIe 槽位 / 总线拓扑 | 不冲突。拓扑 0 下 `pcie.0` 有 32 个槽，psl 只占 3 个（§2.3）；模型对 BDF 没有任何假设——拓扑 2（根端口 + 交换机，端点在 `0000:04:00.0`）的整套 P3 运行名全部 PASS 且 transcript IDENTICAL【确认】`stageb-qemu/README.md:184`、拓扑定义 `stageb-qemu/stock/bringup/lib.sh:124-128`。配置 (b) 的驱动按 PCI id 绑定，不读 DT（`stageb-qemu/docs/b8-driver.md:45`） |
| MSI 向量预算 | 够。`vivian-ep` 要 32 个普通 MSI；`virtio-gpu-pci` 只要少量 MSI-X【推断】。但 psl 的 `-M virt` 在 TCG 下是 **GICv2m**（§2.2），virt 的 v2m SPI 数有限，再加一个设备余量更小【推断】。想稳就上 `gic-version=3`（ITS） |
| 内存 | 够。`virtio-gpu-pci` 的 BAR 很小（不是 VGA/VRAM 变体）；真正占地方的是 `vivian-ep` 的 BAR4 128 MiB 和模型的约 42 MiB 宿主 RAM（§2.1） |
| **看得见吗** | **看不见**。冻结的 QEMU 是 `--disable-gtk --disable-sdl --disable-vnc --disable-opengl` 构建的【确认】`stageb-qemu/qemu/in-container-build.sh:42`，而 psl 又固定 `-display none`（`devtools/psl/emu.py:1045`）。要交互式显示，至少得给 devtools 的 QEMU 构建加回一个 UI（VNC 最省事），并让 psl 能换 `-display`——两处改动 |
| 确定性 vs 交互 | 互斥。确定性配方要 `-icount shift=0,sleep=off -smp 1` 并且禁止宿主时序进入虚拟时钟（`stageb-qemu/README.md:153`、`stageb-qemu/qemu/MODEL_VERSION` 的 `patches/0003-*` 一行）；交互式显示本身就是宿主时序输入。两者只能二选一 |
| Monado 合成器 | 现在三个后端的环境文件都强制 `XRT_COMPOSITOR_NULL=1`，`psl-emu-copro` 的 `check()` 甚至逐个断言这一行存在（`devtools/local/pkgs/psl-emu-copro/PKGBUILD:42`）。真合成器还需要一个能工作的 Vulkan 设备：模拟器里只有 lavapipe（软件光栅，`devtools/pkgs/psl-emu-guest/PKGBUILD:3`），在 TCG 客体里跑 Vulkan 合成会慢到没有意义【推断】 |

**判决**：`vivian-qemu` 后端的第一版**不要** virtio-gpu。最安全的拓扑 = **拓扑 0，`-device vivian-ep` 不指定 `bus`/`addr`，Monado 保持 null 合成器**。显示是一件独立的事（属于 devtools 的"GPU 栈待定"一行，`devtools/README.md:262`），做之前先把 `gic-version` 和 UI 两件事定了。

---

## 7. `available: true` 之前还缺什么（有序工作清单）

| # | 工作 | 工时【推断】 | 归属 |
|---|---|---|---|
| 1 | ~~**给 devtools 用的 QEMU 镜像**：同一 overlay / 同一上游 11.1.4 重新 configure（加 slirp + virtfs，必要时 UI），Dockerfile 基于 trixie，装 bash + socat，`COPY` install 前缀；打标签带 `MODEL_VERSION` 的 `build_id`；明确声明"二进制哈希 ≠ P3 冻结二进制" （已做，B10：镜像 `psl-emu-vivian-qemu:1`，构建与验证见 `docs/b10-devtools-qemu.md`）~~ | — | 阶段 B |
| 2 | **`emu` 内核变体**：`kernel/emu.fragment`（§3.3 的 10 个 CONFIG）+ `build-kernel.sh` 第三个变体 + `modules.keep` 加 `ZRAM`/`ZSMALLOC`；`CONFIG_LOCALVERSION="-stageb-emu"` | 0.5 天（构建 4–9 分钟 ×n 轮） | 阶段 B |
| 3 | **depmod 模块树**：把 `emu` 变体的内核模块 + 洁净室 `.ko` 装成 `lib/modules/6.12.58-stageb-emu/`（`extra/` 放 `psl_*`），跑 `depmod`，确保 `virtio_blk`/`zram`/`zsmalloc` 在内、全部未压缩、文件名不重复；放在一个**稳定、不会被 `clean.sh outputs` 删掉**的路径（建议 `out/export/`，并在 `scripts/clean.sh` 的保留清单里加一行） | 0.5 天 | 阶段 B |
| 4 | ~~**`pose-confidence` 属性**（§5.3）+ qtest + 确认 P3 的 `cli` 运行逐字节不变~~ **已做（B10）**：默认 3，`docs/b10-devtools-qemu.md` §2 | — | 阶段 B |
| 5 | ~~**坐标基决策**（§5.4 的三选一）；若选第 3 案，再加 `pose-basis` 属性~~ **已做（B10）**：取第 3 案，属性 `pose-basis=raw\|app`（默认 `raw`），`app` 下应用侧 1.6 m；selftest 的 `mean_y_range [1.3, 1.9]` 可沿用，`monado_env` 不必加 `PICO_SWAN_BASIS=raw` | — | 阶段 B |
| 6 | **客体包 `psl-emu-vivian`**：模块树 + `psl-copro-vivian.service`（§4.5 的等节点规则）+ 卸载时撤销；`vivian-qemu.env` 若要加 `PICO_SWAN_BASIS` 则一并改（注意 `PKGBUILD` 的 `check()` 会断言环境文件的内容与 sha256） | 0.5–1 天 | **devtools** |
| 7 | **后端 JSON 定稿**：填 `qemu_image` / `qemu_binary` / `kernel` / `kernel_modules` / `selftest`，`available: true` | 1–2 小时 | **devtools** |
| 8 | **跑一次 `psl selftest`**，按实测修 `logs` 正则和 `mean_y_range`；记录启动到 SSH 的时间（TCG 下 copro-sim 后端是 20–80 s，`devtools/README.md:274`，加上协处理器握手的 2–6 s） | 0.5 天 | **devtools** |
| 9 | 可选：`gic-version=3`（给 psl 加环境变量或后端字段）、QMP / 钩子通路、virtio-gpu | 各 2–4 小时 | devtools（psl 侧）+ 阶段 B（模型侧） |

归 devtools 会话、**不**归阶段 B 的决定：客体包的名字与单元名、`guest_units` 的内容、selftest 的最终正则、要不要为 `-M`/`-accel`/`-display` 加新字段或环境变量、`local/` 的审计规则（`devtools/tests/unit/test_audit.py` 的检查范围，`devtools/emu/backends/README.md:6`）。

---

## 8. 给 devtools 会话的接口约定

阶段 B 承诺保持稳定的东西（变更会在 `stageb-qemu/README.md` 和本文里写明）：

| 项 | 约定 | 依据 |
|---|---|---|
| 设备模型版本 | `model=vivian-ep`、`build_id=b6-int-2026-12-11T19:23:54Z`、`qemu_release=11.1.4`、`overlay_tree_sha256=9b980a50…`、`qemu_binary_sha256=831d5d9d…`；**模型 overlay 冻结**，改动必须重新冻结并通告 | `stageb-qemu/qemu/MODEL_VERSION` |
| QOM 名字与设备身份 | 类型名 `vivian-ep`；`1e93:100b`；BAR0 64 KiB / BAR2 16 KiB / BAR4 128 MiB（64 位内存 BAR）；PM@0x40、MSI@0x50（32 向量、64 位、每向量屏蔽）、PCIe@0x70 | `stageb-qemu/qemu/overlay/hw/misc/vivian/vivian-ep.h:28-42`、`vivian-ep.c:821-825`、`stageb-qemu/docs/p1-qemu-build.md:205` |
| 属性名 | `transcript`、`pose-producer`、`slam-rate-hz`、`pose-confidence`（B10，默认 3）、`pose-basis`（B10，默认 `raw`）、`sensor-run`、`svc-addr-tracking`、`svc-addr-sensor`、`tsync`、`hdma-ap-chans`…（现有名字不改；新增属性一律给"保持现状"的默认值） | `stageb-qemu/qemu/overlay/hw/misc/vivian/vivian-ep.c:952-1002` |
| 服务名 | `brpc_tracking_svr`（0x406）、`sim_ctl_svr`、`sensor_vivian_svr`（0x412） | `vivian-svc-tracking.c:8`、`stageb-qemu/docs/b8-model.md` §2.1 |
| 模块名 | `psl_vivian_pci`、`psl_vivian_mbox`、`psl_liteipc`、`psl_vivian_virtio`、`psl_virtio_rpmsg_bus`、`psl_literpc`、`psl_litequeue`、`psl_copro_sensor`、`psl_copro_als`、`psl_time_sync`、`psl_dw_edma`、`psl_vivian_hdma`（+ 测试模块 `psl_vivian_testctl`、`psl_hdma_test`） | `out/drivers/mainline/base/modules*.list` |
| 加载顺序 | 见 §4.2；顺序由 `modules.list` / `modules-b8.list` / `modules-hdma.list` 给出，**以这些文件为准**，不要在客体包里硬编码 | 同上 |
| 节点名 | `/dev/literpc_ctrl<N>`、`/dev/literpc<M>`、`/dev/lq`、`/dev/copro_sensor`、`/dev/copro_ctrl`、`/dev/copro_tracker`、`/dev/copro_als`（与真机 / 原厂相同，这是用户态 ABI） | `stageb-qemu/docs/b8-driver.md:131`、`stageb-qemu/README.md:165-166` |
| 平台驱动名 | `psl_copro_sensor` / `psl_copro_als`（**与原厂的 `bytedance_copro_sensor` 不同**，不是 ABI） | `stageb-qemu/docs/b8-driver.md:164` |
| 内核变体 | `base`（P3 参考）、`debug`、拟增 `emu`（开发用，不作差分证据）；`emu` 的 `kernelrelease` 与 `base` 不同，模块树互不兼容 | §3.3 |
| 产物路径 | `out/` 下的一切都可被 `scripts/clean.sh outputs` 删除重建（`stageb-qemu/README.md:307`），**所以导出路径要单独约定并加入保留清单**（§7 第 3 项）；本文撰稿期间 `out/kernel`、`out/drivers` 确实被另一会话清掉 | 【确认，观察】 |
| 不承诺 | transcript 的行格式（v2，`stageb-qemu/docs/transcript-v2.md`）在 B9 之后仍可能演进；钩子命令集随阶段增长；`-icount` 配方不在这个后端里提供 | — |

反向需要 devtools 承诺的【推断】：`psl emu` 的固定 QEMU 参数（尤其 `-netdev user`、`-virtfs`、`-accel tcg,thread=multi`、`-display none`）若要改，提前通知；`qemu_args` 的追加位置（在所有固定参数**之后**）保持不变（`devtools/psl/emu.py:1058`）。

---

## 9. 洁净室与许可说明

- **可以导出、可以进镜像的**：
  - QEMU 11.1.4 上游源码 + `qemu/overlay/**` + 2 个 patch：GPL-2.0-or-later，与 QEMU 一致【确认】`stageb-qemu/README.md:233`。
  - 洁净室驱动 `drivers/**`：GPL-2.0（每文件 SPDX；`psl_virtio_rpmsg_bus`、`psl_literpc` 由主线 GPL-2.0 文件派生并保留版权行）【确认】同上。
  - 主线内核 Image 与它自己的模块：GPL-2.0。
  - 注意：psl 自己生成的伪 vendor_boot ramdisk 是"由 GKI 测试内核的主线（GPL）模块生成的构建产物，模块里带 modinfo（含作者信息）：`out/` 不入库、不发布"【确认】`devtools/psl/emu.py:25`。
- **绝不导出、绝不分发、只在构建/运行时按路径引用的**（都是原厂二进制或其派生物）：
  - 原厂 GKI Image `PSL_BOOT_DIR/boot/kernel`；原厂 `vendor_dlkm` / `system_dlkm` 模块（`/fwfs`）；原厂 bionic libc / linker（`PSL_APEX_DIR`）；`out/p3/a/payload`、`out/bionic`（含原厂 bionic 库）、`out/dep`（由原厂二进制生成的证据）、`out/modbuild`（恢复的 ABI）【确认】`stageb-qemu/README.md:54-57`、`:234`。
  - 规则原文："只在构建 / 运行时按路径引用（`/fw`、`/fwfs` 只读挂载）；任何拷贝只在 `out/` 下…**不分发**；含原厂模块的 initramfs 运行后删除。文档与代码里没有设备标识、校准数据、密钥或 modinfo 作者信息"【确认】`stageb-qemu/README.md:234`。
- 这条规则与 devtools 的"模拟器不含任何原厂文件"（`devtools/DESIGN.md:13`）正好对齐：**`vivian-qemu` 后端的全部产物都是开源件**，这也是 §3 判决配置 (a)/(c) 出局的第三条理由。
- 洁净室边界：驱动与设备模型只依据 `docs/` 的规格和公开 GPL 源码写成，没有复制原厂代码；但 B3/B4/B5 用到了 P0 文档中 "(C)" 节以外、带反汇编位置标签的事实，**如果将来要上游或对外发布，应另派只看 (C) 节与 device-spec 的作者重写 B3/B4/B5**【确认】`stageb-qemu/README.md:230`、`:232`。接入 devtools（本地研究工具）**不构成发布**，所以这条不阻塞本文的工作，但 `psl-emu-vivian` 这类客体包与 `local/emu/backends/vivian-qemu.json` 必须留在 `devtools/local/` 下、不进公开仓库（`devtools/DESIGN.md:15`、`devtools/emu/backends/README.md:5-6`）。
- `devtools/local/pkgs/psl-emu-copro` 的许可字段已经是 `LicenseRef-PSL-local-research` 并在文件头写明"绝不能发布、上传"（`devtools/local/pkgs/psl-emu-copro/PKGBUILD:4-5`、`:19`）；新的 `psl-emu-vivian` 若只含 GPL 的 `.ko` 和自写单元，许可可以写 GPL-2.0，但**仍建议留在 `local/`**：它依赖的后端描述本身是 local 的。

---

## 10. 本文没能确定的事

1. 冻结的 QEMU 构建到底有没有 slirp / virtfs：只能从 configure 参数和工具镜像的依赖反推（§2.3 第 2、3 条），没有运行 `qemu-system-aarch64 -netdev help`。
2. QEMU 对重复 `-machine` / `-accel` / `-display` 的合并或覆盖行为（决定 `qemu_args` 能不能改 `gic-version`、关掉 mttcg）。
3. psl 的三个 virtio 设备在 `pcie.0` 上的实际槽号（§2.3 第 4 条按创建顺序推断）。
4. GICv2m 在 psl 那套设备下还剩多少 SPI 余量。
5. `pico_swan` 在 `PICO_SWAN_BASIS=raw` 下的实际平均高度与 `VALID+TRACKED` 比例（§5.4 的三个方案都需要实测才能定 `mean_y_range`）。
6. `selftest.logs` 里 `--kernel` 与新单元的正则（要等真实日志）。
7. 伪 vendor_boot ramdisk 里加载协处理器栈（§1.4 路 A）会不会与 PSL initramfs 的 switch_root 和 `psl-devnodes` 的冷扫描产生新的相互作用。

---

## 附：实测补正与本地现状（2026-12-11 21:1xZ，编排者补写）

本文正文写作期间本目录在瘦身，以下两点请以此节为准。

### 1. 冻结 QEMU 的能力：实测，不是推断【确认】

在冻结的二进制（docker volume `psl-stageb-qemu` 里的 `/qemu/build/qemu-system-aarch64`，即 `qemu/MODEL_VERSION` 的 `831d5d9d…`）上直接问它自己：

| 问题 | 实测结果 | 对接含义 |
|---|---|---|
| `-netdev help` | `socket stream dgram hubport tap bridge vhost-user`——**没有 `user`** | slirp 没编进去，`psl emu` 靠 user-net + hostfwd 的 SSH **用不了** |
| `-device help \| grep 9p` | 只有 `s25fl129p0/1`（SPI 闪存，名字里恰好有 "9p"）——**没有 `virtio-9p-pci` / `virtio-9p-device`** | virtfs 没编进去，`/mnt/host` 的 9p 共享**用不了** |
| `-display help` | 只有 `none` | 没有 GUI 后端，看不见画面（与正文第 6 问一致） |
| `-device help \| grep gpu` | 有 `virtio-gpu-pci`（别名 `virtio-gpu`）、`virtio-gpu-device` | 设备模型侧可以加，但没有显示后端去显示它 |

所以正文第 2 问的结论（**必须为 devtools 重新构建一次 QEMU**，加 `--enable-slirp` 与 virtfs，二进制哈希会与 `MODEL_VERSION` 不同）成立，而且现在是实测而非反推；正文把它列在"无法从文件确定"里的那一条可以划掉。

### 2. 本地现状：正文引用的部分路径已归档到分支

`kernel/`、`drivers/`（除 `drivers/test/p3/payloads/`）、`out/kernel`、`out/drivers`、docker 卷 `psl-stageb-kbuild` / `psl-stageb-ack` 已归档到分支 `later/stage-b-c`（提交 `56c4bbf`，`stages/stageB/`）并从本地删除，见 `README.md` 开头的瘦身说明。对本文的影响：

- 正文第 3 问推荐的"新内核变体 `emu`"与第 1 问要导出的洁净室 `.ko` + depmod 树，**都要先从分支取回 `kernel/`、`drivers/` 并重建 `psl-stageb-kbuild`（配置 c 另需 `psl-stageb-ack`）**，这是工作清单第 2、3 项的前置条件，约各 10–20 分钟。
- 本地仍可直接跑的是：设备模型（卷 `psl-stageb-qemu`）、配置 a（原厂内核 + 原厂模块，含原厂传感器 / 时间同步模块）、`run-all.sh` 的 11 个链路步骤。
- 正文第 5 问的"最小场景不需要钩子"只用到设备模型属性，**不受影响**；第 5 问发现的 `confidence = 3`（`qemu/overlay/hw/misc/vivian/vivian-lq.c:875`）与坐标基那条已复核，仍然成立。

### 3. 之后的变化（2026-12-15 注）

- `vivian-qemu` 后端已经做出来了。2026-12-12 起（M5.8，`0d788ed`）在 macOS 上默认原生运行，用阶段 B 的 macOS 版 QEMU，见 [m56-macos-qemu.md](m56-macos-qemu.md)。
- 第 2 问说 `-M virt`（TCG 下是 GICv2m）已经够用，这只对挂的设备少的回放后端成立。完整模式挂的设备多，GICv2m 分不出连续的 32 个向量，探测以 `-28` 失败，所以 HVF 和 TCG 下的完整模式都改用 `gic-version=3,msi=its`（m56 平台差异第 3 条）。
