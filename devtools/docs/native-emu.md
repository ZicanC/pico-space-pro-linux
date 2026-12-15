# 设备虚拟机的原生运行方式（M5.8）

`psl emu` 的 QEMU 原来只在 Docker 容器里跑（TCG）。M5.8 加了第二种运行方式：宿主直接运行原生 QEMU，CPU 用
HVF。两种方式拼的是同一套 QEMU 参数、同一个实例目录、同一个覆盖层和凭据，`psl selftest`、`psl simtest`、
`psl displaytest` 的判据都不变。macOS 上默认用原生；`PSL_EMU_RUNNER=docker` 回到容器。Linux 编译仍由
构建后端决定（`PSL_BUILD_BACKEND`，默认 Builder VM，见 [builder-vm.md](builder-vm.md)），设备测试在设备虚拟机里跑，
两台虚拟机都由宿主上的 `psl` 调度。

实现在 [`psl/emu.py`](../psl/emu.py)（“运行方式”一节），包装脚本在 [`emu/native/run-qemu.sh`](../emu/native/run-qemu.sh)。

（实测数字和对照结果见文末，写于 2026-12-12。displaytest 其余五条路径和迁移前结果的对照见 [M5.8 对照](../../docs/simulator/m58-comparison.md)，写于 2026-12-14。）

## 用法

```bash
tools/workspace.py psl emu start                         # macOS：原生 QEMU + HVF
tools/workspace.py psl emu start --accel tcg             # 原生 QEMU + TCG
PSL_EMU_RUNNER=docker tools/workspace.py psl emu start   # 原来的 Docker 容器（TCG）
tools/workspace.py psl emu status                        # 运行方式、QEMU 二进制、-M/-cpu/-accel、进程号、套接字目录
tools/workspace.py psl emu list                          # 每个实例的运行方式（native/hvf、docker）
```

| 选项 / 环境变量 | 作用 |
|---|---|
| `psl emu start --runner native\|docker`，`PSL_EMU_RUNNER` | 这次启动的运行方式。优先级：命令行 > 环境变量 > 实例上次的 > 默认（macOS 是 `native`，其他宿主 `docker`） |
| `psl emu start --accel hvf\|tcg`，`PSL_EMU_ACCEL` | 原生运行方式的 CPU 加速，默认 `hvf`。描述里写了 `qemu_accel` 的后端（确定性配方）一律 TCG；docker 只有 TCG，`--accel hvf` 报错 |
| `PSL_EMU_NATIVE_QEMU` | 普通后端用的原生 QEMU，默认 PATH 里的 `qemu-system-aarch64`（Homebrew） |
| `PSL_EMU_RUN_DIR` | 原生实例的套接字目录的上级，默认 `/tmp/psl-emu-<uid>`（0700） |
| `PSL_EMU_QEMU_IMAGE` | 只对 docker 有效（原生运行方式给出警告） |

运行方式记在实例的 `emu.json` 里（`runner`、`accel`、`machine`、`qemu_binary`、`qemu_binary_sha256`、`run_dir`）：
`stop`、`status`、`console`、`screenshot`、QMP 都跟着实例走，不看当时的环境变量。这一版之前建的实例没有这一项，
按 docker 处理。

## 两种运行方式

| | native（macOS 默认） | docker |
|---|---|---|
| QEMU | 普通后端：Homebrew `qemu-system-aarch64`（11.1.4）；带设备模型的后端（描述里写了 `qemu_image`，即 `vivian-qemu*`）：阶段 B 的 macOS 版 `WORK/stageb-qemu/out/macos/qemu-system-aarch64`，启动前用 `build-qemu-macos.py --check` 确认是最新的 | 镜像 `psl-emu-qemu:1` / `psl-emu-vivian-qemu:1` 里的 QEMU |
| CPU | `-accel hvf -cpu host`（`--accel tcg` 时 `-cpu max,pauth-impdef=on`） | `-accel tcg,thread=multi -cpu max,pauth-impdef=on` |
| 机型 | `virt`；HVF 下带设备模型的后端用 `virt,kernel-irqchip=off,gic-version=3,msi=its` | `virt` |
| 进程 | `emu/native/run-qemu.sh` 在新会话里后台运行 QEMU，记下 QEMU 版本（`qemu.started`）、进程号（套接字目录的 `qemu.child`、`wrapper.pid`）、退出码（`qemu.exit`）。判断“在运行”要核对进程的命令行里有 `-name psl-emu-<实例>`（防止进程号被重用） | 容器 `psl-emu-<实例>` |
| 串口 / 监视器 / QMP | 宿主的 UNIX 套接字 `/tmp/psl-emu-<uid>/<实例>/{serial,monitor,qmp}.sock`，`psl` 直接连（QMP 管道是一个小的 Python 中继，代替 `docker exec … socat`） | 容器里的 `/run/psl-emu/*.sock`，经 `docker exec socat` |
| SSH 转发 | `hostfwd=tcp:127.0.0.1:<端口>-:22` | 容器里转发，再 `docker run -p 127.0.0.1:<端口>` |
| Docker 容器连客体（SDK 容器里的 gdb） | `host.docker.internal:<端口>`（Docker Desktop 把它转到宿主回环口，实测可达） | Docker 网络 `psl-net` 里的 `psl-emu-<实例>:<端口>` |
| 9p | `security_model=none`（QEMU 以当前用户运行，客体建的文件属当前用户） | Docker Desktop 上 `none`，Linux dockerd 上 `mapped-xattr` |
| 覆盖层 | 宿主 `qemu-img` 建，后备文件记宿主路径 | 容器里建，后备文件记容器内路径 `/base/…` |
| 伪 vendor_boot ramdisk | 宿主 `lz4 -l -9`（Homebrew） | 容器里的 `lz4 -l -9` |
| 停止 | ssh poweroff → 监视器 `system_powerdown` → SIGTERM → SIGKILL | ssh poweroff → `system_powerdown` → `docker stop` |

**换运行方式不用重建实例。** docker 建的覆盖层第一次用原生启动时，`qemu-img rebase -u` 把后备文件改记为宿主路径
（只改文件头，快照本身不变）；之后 docker 也能用它（它把快照目录按同样的路径挂进容器）。

**后端描述不用改。** 描述里的容器内路径（`{state}`、`/run/psl-emu/qmp.sock`、`/share/replay.bin`、`/emu/…`）在原生
运行方式下换成宿主路径（只换参数开头或 `=` `:` `,` 后面的整段前缀），`qemu_binary` 只对 docker 有意义。
新字段 `native_qemu_binary`、`native_qemu_machine` 可以覆盖默认值（[emu/backends/README.md](../emu/backends/README.md)）。

M5.10 起带 `-venus` 后缀的后端（`psl displaytest --gpu venus`）用 Venus 版 QEMU，由 `psl build system` 的 `venus-qemu` 步骤构建
（输入变了才重编）；缺了时 displaytest 直接报错并给出重编命令。见 [gpu-venus.md](../../docs/simulator/gpu-venus.md) 8.7。

## 已经查明的平台差异（原生运行方式怎么处理）

1. **MSI 向量**：Vivian 驱动要一块 32 个 MSI 向量。HVF 用 Hypervisor.framework 的内核 GIC 时 virt 板子只有 GICv2m，
   分不出来；所以 HVF 下带设备模型的后端用 QEMU 自己的 GICv3 + ITS（`kernel-irqchip=off,gic-version=3,msi=its`），
   CPU 仍由 HVF 执行。普通后端（copro-sim、none）用内核 GIC（快）。详见
   [m56-macos-qemu.md](../../stages/stageB/docs/m56-macos-qemu.md)。
2. **9p**：`security_model=none`。
3. **UNIX 套接字路径上限 104 字节**：套接字不放在实例目录（WORK 下的路径太长），放 `/tmp/psl-emu-<uid>/<实例>/`；
   启动前检查长度，超了报错并提示 `PSL_EMU_RUN_DIR`。
4. **错误码数值**：模型的 hook 回复和协议记录里的错误码在阶段 B 的 macOS 构建里已经统一成 Linux 的数值，判据不受影响。
5. **协议记录里的宿主路径**：模型把收到的文件路径写进记录（例如 displaytest 的 `replay_frame path=…`）。原生运行方式下
   是宿主路径（`/Users/…/out/emu/displaytest/…`），docker 下是 `/emu/…`，所以这些行逐字节不同；判据只看事件和数值。
6. **浮点乘加融合**（2026-12-14 修）：Linux 版模型是 gcc 编的，默认把 `a*b+c` 跨语句融合成 FMA；macOS 的 clang
   只在一条表达式之内融合。MR 相机重投影和 3D LUT 因此舍入不同，少数眼像素取到相邻的相机像素。这两段现在用
   pragma 关掉融合，两个运行器在输入、相机帧和位姿都相同时眼输出逐字节相同。见
   [M5.8 对照](../../docs/simulator/m58-comparison.md)第 4 节。

## 依赖检查（`psl doctor`）

先报“运行方式”一行：设备虚拟机怎么跑（`PSL_EMU_RUNNER`）、构建后端（`PSL_BUILD_BACKEND`）、Docker 是必需还是可选。
两者都不是 docker 时 Docker 是可选项：没装、没开、镜像缺都只记 PASS/WARN，不算 FAIL。原生的一套：

| 检查 | 内容 |
|---|---|
| HVF | `sysctl kern.hv_support` = 1 |
| 原生 QEMU（普通后端） | 版本，`-accel help` 里有 `hvf` |
| `qemu-img`、`lz4` | 建覆盖层、压缩伪 vendor_boot ramdisk |
| macOS 版 Vivian QEMU | 有、最新（`build-qemu-macos.py --check`），sha256 |
| 套接字目录 | 最长实例名下的套接字路径不超过 103 字节 |
| e2fsprogs、`gpgv`、`zstd` | Builder VM 造盘、核对签名、读包 |
| Builder VM | `psl builder status --json`：初始化了没有、包数、是否运行、`packages.lock` 是否一致 |

在去掉 Docker 的 PATH 下实测：`psl doctor` FAIL 0 / WARN 0，`psl emu start/list/shell/reset` 全程不调用 docker。

## 对照（2026-12-12，Apple M4，10 核，16 GB，macOS 26.5.1）

同一份构建副本、同一组 stageA 产物（内核 `ad8087b8`、initramfs `162d9075`、rootfs `78a4cca7`），设备虚拟机 4 核 / 2 GiB
（e2e 和 displaytest 用后端描述里的内存）。Docker 后端的 QEMU 是镜像里的 7.2.22（普通后端）和 `psl-emu-vivian-qemu:1`；
原生后端是 Homebrew 11.1.4 和阶段 B 的 macOS 版（sha256 `95a52660…`）。同时有别的会话的 Builder VM 在跑（负载 5–10）。

### `psl selftest --quick --skip unit`（构建后端固定为 Docker，只换设备虚拟机的运行方式）

| | Docker | 原生（HVF） |
|---|---|---|
| 结果 | 20/20 PASS，340 s | 20/20 PASS，131 s |
| emu（启动到系统就绪） | 42.3 s | 10.8 s |
| devkit | 38.7 s | 6.7 s |
| service | 39.6 s | 13.7 s |
| stop | 5.8 s | 2.6 s |
| e2e（vivian-qemu，出图） | 165.0 s | 38.6 s（单跑 e2e 54.3 s） |

- 判据没改，每步的结论相同；e2e 的检查点（boot、copro、session、pose、ap-scanout、client）两边都通过，客体包版本逐个相同。
- gdb 步骤：SDK 容器里的 gdb 经 `host.docker.internal` 连原生实例的 gdbserver，断点命中，回溯相同。
- 证据记录的 `versions.model`：Docker 是镜像号，原生是 `runner=native`、二进制的 WORK 相对路径、sha256、`-accel hvf`、`-M`。
- 跳过 unit 步骤的原因：另一个会话正在改 `devtools/builder/packages.txt`，`test_builder` 的锁检查暂时不过（与这里无关）；
  单元测试另外跑过（见下）。
- 日志：构建副本 `devtools/logs/selftest-20261212-172524.log`（Docker）、`selftest-20261212-173117.log`（原生）；
  证据 `out/evidence/20261212-223105-selftest`、`20261212-223452-selftest`。

### `psl simtest`（copro-sim 后端）

| | Docker | 原生（HVF） |
|---|---|---|
| 结果 | 12/12 PASS，328 s | 12/12 PASS，33 s（第二次；第一次见下面的“已知问题”） |

- 两边的运行目录互相比（`psl-sim compare docker/run1 native/run1`，run2、run-changed 同样）：每条流逐条相同。
  回放按帧时钟推进，结果与 CPU 怎么执行无关，这正是 simtest 的设计。
- 结果：`out/simtest/20261212-223508-simtest`（Docker）、`20261212-224539-simtest`（原生）。

### `psl displaytest`（bypass，窗口路径）

Docker 后端那一半没有现跑成：这次 Docker 那一半跑到 chain 段时宿主磁盘一度写满（QEMU 的 screendump 写不出文件，
`No space left on device`），之后 Docker Desktop 的守护进程不再响应（`docker image inspect` 挂了 35 分钟），只好结束它。
Docker Desktop 不是这里起的，没有重启。所以对照用的是同一天早些时候的 Docker 结果 `out/evidence/20261212-130733-display`
（5/5 PASS；同一个内核、initramfs、rootfs；客体包略旧：monado-pico `25.1.0.r20261212.074317-1`、psl-emu-copro `0.1.0-11`、
psl-emu-vivian `0.1.0-5`，现在是 `…151557-1`、`-13`、`-6`；模型镜像 `sha256:73c8e892…`）。原生那一半写记录时
displaytest.py 会查 Docker 镜像号，守护进程卡住时会一起挂住，所以 PATH 里放了一个立即返回失败的 `docker` 替身（相当于
“连不上 Docker”），记录里的 `qemu_image_id` 因此是空的，真正用的模型以注释里的二进制 sha256 为准。

| | Docker（旧结果） | 原生 HVF | 原生 TCG |
|---|---|---|---|
| 结果 | 5/5 PASS | 0/5（chain 段 `ap-frames` FAIL） | 5/5 PASS |
| 主会话 + 不接取帧点的会话 | 687.9 s + 295.7 s | 74 s + 约 30 s | 534.3 s + 184.2 s |
| 整条命令 | 约 17 分钟 | 111 s | 735 s |

**原生 TCG 和 Docker 逐项比较：**
- 9 个检查点和 5 个用例的结论、每个检查点的实际值（“8 帧，帧号 5–12”、hook 之后检出的帧号 13/22/30 等）全部相同。
- 里程碑帧（帧号 7）的 AP 截屏摘要相同（`707e6ea5…`），AP 输出等于模型输入。
- 留下的 15 张图（chain/replay/drop/swap/same 的 AP、输入、左右眼）解压后逐字节相同。
- 模型的证据表 `frames.csv`：130 行，去掉 `vtime_ns`、`vclock_ns` 两列（虚拟时间，随运行速度不同）后逐行相同。
- 协议记录（显示相关的 243 行、不接取帧点的 6 行）：去掉每行开头的记录序号后逐行相同。序号不同是因为模型给所有记录
  统一编号，其中包括 100 Hz 的传感器/位姿记录；开屏之前过了多久（启动快慢）决定了前面有多少条，所以整体差一个常数。
- 运行时的帧号标记日志逐字节相同。

**原生 HVF 为什么不过：** AP 侧的判据靠宿主截屏采样、从像素里读帧号，每段要采到 8 个不同的帧号。一张 3552×3840 的
截屏要约 1 秒；TCG 下软件渲染一帧约 8 秒，采样跟得上。HVF 下客体每秒出 3–4 帧，一段 8 帧两三秒就过去了，只采到 2 个
帧号，还有 6 张是写到一半的画面（读不出帧号）。模型一侧和面板一侧的检查点（rpc-display-on、model-continuity、panel-*）
在 HVF 下都通过。判据不改，所以 `psl displaytest` 在原生运行方式下默认加 `--accel tcg`（`psl/displaylive.py` 的
`accel_args()`；`PSL_EMU_ACCEL=hvf` 可以强制 HVF，只看模型一侧时有用）。复现：
`PSL_EMU_ACCEL=hvf tools/workspace.py psl displaytest`。

### 启动和单项耗时

| 操作 | Docker（TCG） | 原生（HVF） |
|---|---|---|
| `psl emu start --fresh`（none，到 SSH） | — | 10.3 s（第二次起 7.2–7.3 s）；整条命令 14.8 s |
| `psl emu start --fresh`（vivian-qemu，到 SSH） | — | 7.4 s；整条命令 11.9 s |
| `psl devkit install`（vivian-qemu，驱动栈就绪） | — | 8.6 s（协处理器驱动栈加载完、设备节点都在，后端要求的单元 active） |
| `psl emu stop` | 5.8 s（selftest 里） | 2–3 s |

（Docker 一列的单项数字见上面 selftest 的表；早先的 Docker 启动到 SSH 一般是 40–55 秒。）

## 单元测试

`cd devtools && python3 -m unittest discover -s tests/unit`：新增 `NativeRunnerTest`（参数拼装、路径换算、加速方式与机型、
运行方式的记录和默认值、进程判断、套接字目录、套接字中继）、`test_doctor.py`、selftest 和 displaylive 的几项。

## 已知问题和没做的

- **原生 simtest 第一次跑时客体卡死过一次**：`pacman` 装 python 时 SSH 断开（退出码 255），之后 ssh poweroff 和监视器
  `system_powerdown` 都没有反应，SIGTERM 后 QEMU 正常退出（退出码 0）；串口日志在 pacman 开始之后两分钟没有任何输出。
  手工重做同样的安装（4.4 s）和整个 simtest 重跑（33 s）都通过。见下面“卡死的排查”。
- ~~构建后端是 Builder VM 时，`psl build`、`psl run --build`（project.py）和 gdb（deploy.py）仍然用 Docker 的 SDK 容器；
  这两处属于构建迁移那一块（另一个会话），这里没有改。所以“完全没有 Docker 的 selftest”还要等它们迁完。~~
  （2026-12-12 已迁：都在 SDK 根上的一次性 chroot 里跑，见 [builder-vm.md](builder-vm.md)“psl build / run / gdb……不用 Docker”；
  M5.9 的无 Docker 回归里 selftest 通过，Docker 调用 0 次，见 [M5.9 结果](../../docs/simulator/m59-results.md)。）
- `displaytest.py` 写记录时查 Docker 镜像号，没装 Docker 时会失败、守护进程卡住时会挂住（上面用替身绕过）；这个文件不归这里改，
  已经告诉它的主人。原生运行方式下记录里 `qemu_image_id_source` 那句说明仍写“docker container inspect”，真正的模型身份见
  `display.notes`。（2026-12-14 已修：原生时 `versions.model` 写运行方式、二进制路径、sha256、QEMU 版本、加速方式和 `-M`，
  不写镜像标签；之前的记录没有重写。）
- `simulator/tests/qemu/`（simulator 自己的容器测试脚手架）没有迁。（2026-12-14 已迁：准备和对照在 SDK 根里，QEMU 在宿主上原生运行，
  见 [ROADMAP](../../ROADMAP.md) M5.8 的状态。）
- Linux 宿主上的原生运行方式（KVM）没有做：非 macOS 默认仍是 docker。

## 卡死的排查（原生 simtest 第一次那次）

- 现象：客体里 `pacman` 正在解包 python 时 SSH 断开；之后两分钟串口没有任何输出（没有 soft lockup、RCU stall 之类的内核消息），
  ssh poweroff、监视器 `system_powerdown` 都没反应；给 QEMU 发 SIGTERM 立即正常退出（退出码 0），说明 QEMU 的主循环在，停住的是客体
  （vCPU 不再前进，或者中断不再送达）。当时宿主负载 10 左右（另外两台 Builder VM 在编译），Docker 那一半刚跑完。
- 排除：客体 CPU 特性里没有 SVE/SME（`-cpu host` 没有暴露），不是 M4 的 SME 状态问题。
- 复现不了：同样的安装手工做一次（4.4 s）通过；整个 simtest 重跑通过（33 s）；之后的 selftest、e2e、displaytest、10 轮压力测试
  （4 路 150 MB 随机写 + sha256、整个 `/usr/lib` 打包再解包、sync，负载最高 13）都没有再出现。
- 怀疑点：普通后端（copro-sim、none）用的是 QEMU 11 新加的 HVF 内核 GIC（Hypervisor.framework 的 vGIC）；带设备模型的后端用的是
  QEMU 自己的 GICv3（`kernel-irqchip=off`），在这条路上没有见过卡死。中断丢失能解释“串口完全安静”。还没有证据。
- 再出现时：先 `psl emu screenshot` / `psl emu console` 看客体是否还活着，保留实例目录（`--keep`，别 reset），记下 `qemu.log` 和
  `serial.log`；绕过办法是 `--accel tcg`、`PSL_EMU_RUNNER=docker`，或者在后端描述里写 `"native_qemu_machine": "virt,kernel-irqchip=off"`
  换成 QEMU 自己的 GIC 对比。
