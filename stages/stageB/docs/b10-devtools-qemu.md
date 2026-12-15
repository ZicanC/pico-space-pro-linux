# B10：给 devtools 用的 QEMU 镜像与位姿生产者的两个新属性

> **现状（2026-12-15）：** 2026-12-12 起（M5.8，`0d788ed`）macOS 上 `psl emu` 默认原生运行。`vivian-qemu` 后端用阶段 B 的 macOS 版 QEMU `out/macos/qemu-system-aarch64`（`qemu/build-qemu-macos.py`，见 [m56-macos-qemu.md](m56-macos-qemu.md)），不用这里的镜像。镜像只给 `psl emu --runner docker` 和 CI 用（`docs/ci.md`）。`qemu/MODEL_VERSION` 现在记的也是原生构建的二进制（`qemu_binary_from=native:out/macos/qemu-system-aarch64`），不再是 docker 卷里的那个。下面是 B10 时的记录。

范围：阶段 B9 案头研究（`docs/b9-devtools-backend.md`）工作清单的第 4、5、1 项的实现记录：

1. 设备模型新增属性 `pose-confidence`（§2.1）与 `pose-basis`（§2.2），并重新冻结 `qemu/MODEL_VERSION`（§3）；
2. 一套**单独的** QEMU 构建与 docker 镜像 `psl-emu-vivian-qemu:1`（§4–§6），它补上了冻结二进制缺的 slirp（`-netdev user`）、virtfs/9p 与显示后端（VNC），供 `psl emu` 的后端 `vivian-qemu` 使用；
3. 给 devtools 的 `qemu_args` 与接口速查（§7、§8）。

标记：【确认】= 有运行日志（路径在同一行，相对 `stageb-qemu/`）；【选择】= 实现侧的设计选择。

> **两个二进制，不要混**：冻结的 P3 参考二进制在 docker volume `psl-stageb-qemu` 里（`qemu/MODEL_VERSION`）；devtools 镜像里的二进制来自同一份上游 tarball 与同一份 overlay，但 configure 开关不同，**哈希必然不同，这是故意的**，它不能当 P3 参考（§6 的标签与 `/opt/vivian-qemu/MODEL_BUILD` 都写明了这一点）。

---

## 1. 改动一览

| 文件 | 内容 |
|---|---|
| `qemu/overlay/hw/misc/vivian/vivian-lq.c` | 位姿生产者：`lq_st_vec3()` / `lq_st_quat()`（按坐标基写矢量与四元数）、`lq_six_dof()` 多两个参数（基、confidence） |
| `qemu/overlay/hw/misc/vivian/vivian-ep.{c,h}` | 配置项 `pose_confidence`、`pose_basis`（+ realize 时派生的 `pose_basis_app`）、两个 QOM 属性、`pose-basis` 的取值检查 |
| `qemu/test/qtest-vivian-pose.py` | 新 qtest：默认、`pose-confidence=1`、`pose-basis=app`、两者并用、坏取值、两次运行逐字节相同（接入 `qemu/test/run-all.sh`，11 项检查） |
| `qemu/test/run-all.sh` | 测试表加 `pose:qtest-vivian-pose.py`（于是 tests 步骤从 15 个变 16 个） |
| `qemu/test/svc-unit/{mock-env.c,test-services.c}` | 主机单测：mock 环境补上 `pose_confidence = 3`（QOM 默认值）、新增 `t_pose_basis`（`app` 基 + confidence 1 的逐字段公式） |
| `qemu/MODEL_VERSION` | 重新冻结（§3） |
| `docker/Dockerfile.devq-builder` | 构建器镜像 `psl-stageb-devq-builder:1` = `psl-stageb-base:1` + `libslirp-dev`、`libcap-ng-dev`、`libattr1-dev` |
| `docker/Dockerfile.emu-qemu` | 运行镜像 `psl-emu-vivian-qemu:1`（trixie + bash + socat + install 前缀 + 身份标签） |
| `docker/build-emu-qemu.sh` | 可复现的一键构建（临时 volume → 导出前缀 → 打镜像 → 删临时物） |
| `docker/verify-emu-qemu.sh` | 跑起来验证（`-netdev user` / 9p / virtio-gpu / VNC / HMP `screendump` / `-M virt` 起机，可选 `--kernel` 带客体） |
| `docs/device-spec.md` §13.5、`docs/b9-devtools-backend.md` §5.3 / §5.4 / §7 / §8、`docs/b8-model.md` §7 | 规格与研究文档同步 |

---

## 2. 位姿生产者的两个新属性（规格 `docs/device-spec.md` §13.5）

### 2.1 `pose-confidence`（UINT8，默认 3）

- 写进 six_dof 的 `confidence` 字节（`+0x41`）；一个元素里的 `pose` 与 `pose2` 两处都用同一个值。
- 默认 3 = B9 之前硬编码的值（`vivian-lq.c` 原第 875 行），所以**默认行为逐字节不变**。
- `pose-confidence=1` 时 `pico_swan` 才会把位置判为 VALID+TRACKED（`docs/b9-devtools-backend.md` §5.3：原厂规则只认 `confidence == 1`），这是 devtools selftest 的位姿判据能过的前提。
- 取值不另作检查（UINT8 全域合法）：模型只是"写什么值"的开关，判定规则在消费端。

### 2.2 `pose-basis`（字符串，`raw` 默认 / `app`）

实现的是 `docs/b9-devtools-backend.md` §5.4 的**第 3 案**。

- `raw`（默认）：与今天完全一样——位置 `(0.1·sin t, 1.6, 0.1·cos t)`、绕 +Y 偏航 0.5 rad/s、线速度 / 线加速度 / 角速度取解析导数。冻结结果因此不动。
- `app`：对**位置、四元数的矢量部、线速度、线加速度、角速度**一律施加消费端换轴 `(x,y,z)→(−y,x,z)` 的逆变换 `(x,y,z)→(y,−x,z)`，于是：

  | 量 | `raw` 写入 | `app` 写入 | 应用（消费端换轴后）看到 |
  |---|---|---|---|
  | 位置 | `(0.1 sin t, 1.6, 0.1 cos t)` | `(1.6, −0.1 sin t, 0.1 cos t)` | `(0.1 sin t, 1.6, 0.1 cos t)` |
  | 四元数 (w,x,y,z) | `(cos t/4, 0, sin t/4, 0)` | `(cos t/4, sin t/4, 0, 0)` | `(cos t/4, 0, sin t/4, 0)` |
  | 线速度 | `(0.1 cos t, 0, −0.1 sin t)` | `(0, −0.1 cos t, −0.1 sin t)` | `(0.1 cos t, 0, −0.1 sin t)` |
  | 线加速度 | `(−0.1 sin t, 0, −0.1 cos t)` | `(0, 0.1 sin t, −0.1 cos t)` | `(−0.1 sin t, 0, −0.1 cos t)` |
  | 角速度 | `(0, 0.5, 0)` | `(0.5, 0, 0)` | `(0, 0.5, 0)` |

- 结果：客体里默认的 `PICO_SWAN_BASIS=app` 下，应用看到的平均高度就是 **1.6 m**、圆的直径 0.2 m，selftest 的 `mean_y_range [1.3, 1.9]` 成立，**不需要**推测性的 `PICO_SWAN_BASIS=raw` 覆盖。头部偏移（six_dof `+0x60`）是 0，不参与换轴。
- 其它字段（头部 `seq` / V 时钟、`timestamp`、`status40`、`confidence`、角加速度、`pose2` 的递推关系）与 `raw` 完全一致。
- 仍然是解析、确定的：没有新的随机数，不读宿主时间，只依赖 `seq` 与周期 T。
- 取值只接受 `raw` / `app`（含空串），其它值在 realize 时报错、设备不创建——与 `a55-gate` / `rsc-chans` 同一写法。

### 2.3 为什么取第 3 案（而不是环境变量）

- 取第 3 案后**客体侧的坐标基与真机相同**：`pico_swan` 照常换轴，`vivian-qemu.env` 不必写一个"推测、待真机核对"的 `PICO_SWAN_BASIS=raw`。
- 它**包含**第 1 案：devtools 如果仍想走环境变量那条路，只要不写 `pose-basis=app`（默认 `raw`）再设 `PICO_SWAN_BASIS=raw`，模型侧两条路都在。
- 第 2 案（把 `mean_y_range` 改成 `[−0.2, 0.2]`）与"STAGE 空间里的平均头高"的本意冲突，放弃。

### 2.4 测试

| 测试 | 结果 |
|---|---|
| `qemu/test/qtest-vivian-pose.py`（默认 = 3 与规格轨迹；`pose-confidence=1` 的元素与默认运行**只差两个 confidence 字节**；`pose-basis=app` 的逐字段公式 + 换轴后回到 `raw` 基 + 应用侧均高 1.6 m + 半径 0.1 m + `pose2` 递推；两属性并用；坏取值被拒；两次运行 transcript 逐字节相同） | **11/11 PASS**【确认】`logs/b10-qtest-pose.log`、`logs/final-qtest-pose.log` |
| `qemu/test/svc-unit`（新增 `t_pose_basis`） | **357/357 PASS**【确认】`logs/final-qtest-svcunit.log` |
| 全部 qtest + svc-unit + tools-selftest | **16/16 PASS，2147 项检查**【确认】`logs/final-qtest-summary.log` |
| 链路一键复现 `./run-all.sh --force --log b10-model` | 11 个步骤**全部通过**，3 分 49 秒；配置 a 的 164 个结果文件里 **146 个逐字节相同，18 个不同且全部是 `qemu.txt`**（只记 QEMU 二进制身份），serial / transcript / 结果文件无一变化；9 个运行名两次运行 9/9 逐字节确定【确认】`logs/b10-model.log`、`logs/final-summary.log`、`logs/final-a-reproduction.log`、`logs/final-a-determinism.log` |

即：两个属性的默认值让冻结行为**逐字节不变**，唯一的差别是二进制身份行。

---

## 3. 模型重新冻结

`MODEL_BUILD_TAG=b10 MODEL_NOTE=… qemu/test/p3/model-version.sh --write`：

| 项 | 旧（b6-int） | 新（b10） |
|---|---|---|
| `build_id` | `b6-int-2026-12-11T19:23:54Z` | `b10-2026-12-11T21:57:30Z` |
| `overlay_tree_sha256` | `9b980a50…` | `38e06538…` |
| `qemu_binary_sha256` | `831d5d9d…` | `3a0b83ac…` |
| `overlay_files` / `patches_tree_sha256` | 40 / `76482819…` | 40 / `76482819…`（未变） |

volume 仍是 `psl-stageb-qemu`，上游 tarball 与 3 个 patch 未动。

---

## 4. devtools 的 QEMU 构建：为什么要单独一套

冻结二进制实测缺三样（`docs/b9-devtools-backend.md` 附录 1）：`-netdev help` 没有 `user`、`-device help` 没有 `virtio-9p-pci`、`-display help` 只有 `none`。而 `psl emu` 的固定参数里 `-netdev user,hostfwd=…`（SSH 通路）与 `-virtfs local,…`（客体 `/mnt/host`）是硬要求，合成器又得把画面显示出来。所以给 devtools 重新 configure 一次：

```
（继承 qemu/in-container-build.sh 的最小集：--target-list=aarch64-softmmu --without-default-features
  --enable-tcg --enable-fdt=system --disable-tools --disable-docs --enable-werror …）
追加：--enable-slirp --enable-virtfs --enable-attr --enable-vnc --enable-pixman
```

- `--enable-slirp` → `-netdev user,hostfwd=…`（构建依赖 `libslirp-dev`）。
- `--enable-virtfs --enable-attr` → `-fsdev local,…` + `virtio-9p-pci`（构建依赖 `libcap-ng-dev`、`libattr1-dev`）。
- `--enable-vnc`（连带 `--enable-pixman`，VNC 要它，而 `--without-default-features` 把 pixman 这个 auto 特性关掉了）→ 有了显示后端：`-display none` + HMP `screendump` 与 `-vnc :N` 都能用；**gtk / sdl / opengl 仍然关着**（容器里没有 X，headless）。
- `virtio-gpu-pci` 本来就编进来了（通用 virtio 设备），配上 VNC 之后才真能"看见"。

上游版本、overlay、patch 与冻结构建完全相同，只有这 4 个 configure 开关不同 → **二进制哈希不同是预期的**。

---

## 5. 怎么构建 / 重建

```
export DOCKER_CONFIG=…            # 本机约定
docker/build-emu-qemu.sh          # 幂等；--keep-volume 保留临时 volume 以便增量重建
docker/verify-emu-qemu.sh         # 跑起来验证（见 §6）
```

`docker/build-emu-qemu.sh` 的五步：

1. 构建器镜像 `psl-stageb-devq-builder:1`（`docker/Dockerfile.devq-builder`：`psl-stageb-base:1` + 三个 dev 包）；
2. 在**临时** volume `psl-stageb-qemu-devq` 里用 `qemu/build-qemu.sh` 构建（`BASE_IMAGE`、`QEMU_VOLUME`、`QEMU_CONFIGURE_EXTRA` 三个环境变量就够，**冻结的 `psl-stageb-qemu` 一个字节都不碰**）；
3. 只把 install 前缀（约 50 MB）拷到临时构建上下文；
4. `docker build -f docker/Dockerfile.emu-qemu` → `psl-emu-vivian-qemu:1`，标签与镜像里的 `/opt/vivian-qemu/MODEL_BUILD` 记下 `build_id`、本二进制 sha256、冻结 P3 二进制 sha256 与"故意不同"的说明；
5. 删掉临时 volume 与上下文（`--keep-volume` 时保留 volume）。

构建日志：`logs/b10-devq-qemu-build.log`。

---

## 6. 镜像与验证

### 6.1 身份

| 项 | 值 |
|---|---|
| 镜像 | `psl-emu-vivian-qemu:1`（docker，`linux/arm64`，**306 MB**；debian trixie + bash + socat + 50 MB 的 install 前缀） |
| QEMU 二进制 | `/opt/vivian-qemu/bin/qemu-system-aarch64`（`PATH` 里也有） |
| 身份文件 | `/opt/vivian-qemu/MODEL_BUILD`（同样的内容在镜像标签 `org.psl.*` 里） |
| `model` / `build_id` | `vivian-ep` / `b10-2026-12-11T21:57:30Z`（= `qemu/MODEL_VERSION` 的 build_id） |
| `qemu_release` / `overlay_tree_sha256` | `11.1.4` / `38e06538…`（与冻结构建同源） |
| 本镜像二进制 sha256 | `21acf0475b3901d346577c1df30494d4ceb9da41b0c5264c814a3e58c78e4cb8` |
| 冻结 P3 二进制 sha256 | `3a0b83accf6f9fc0d5d97fb3811e65b1d170945f83a0a0885cfdef19129e375f`（**故意不同**；标签 `org.psl.note` 写明"不是 P3 参考二进制"） |

构建期的临时 volume `psl-stageb-qemu-devq` 与构建器镜像 `psl-stageb-devq-builder:1` 都已删除（重建时 `docker/build-emu-qemu.sh` 自动重做；冻结的 `psl-stageb-qemu` 与工具镜像 `psl-stageb-base:1` 未动）。

### 6.2 验证（`docker/verify-emu-qemu.sh`，都是实际跑出来的）

**(1) 无客体**（`logs/b10-devq-verify-noguest/`，`verify overall: PASS`，14/14）：

```
VERIFY PASS  -netdev help lists 'user' (slirp)
VERIFY PASS  -device help has virtio-9p-pci (virtfs/9p)
VERIFY PASS  -device help has virtio-gpu-pci
VERIFY PASS  -device help has vivian-ep
-display backends: none                     # gtk/sdl 仍关着（VNC 不是 -display 后端）
VERIFY PASS  gtk/sdl stay disabled
VERIFY PASS  QEMU started with all of the above (-vnc :9 accepted)
VERIFY PASS  HMP over socat works (info status)
VERIFY PASS  info pci shows the vivian-ep endpoint 1e93:100b
VERIFY PASS  info qtree shows virtio-gpu-pci
VERIFY PASS  info qtree shows virtio-9p-pci (9p share attached)
VERIFY PASS  info network shows the user netdev
VERIFY PASS  VNC is compiled in: -vnc :9 accepted and 'info vnc' answers   # info vnc: Server :::5909
VERIFY PASS  HMP screendump wrote a frame of the virtio-gpu output: P6 640 480 255 (921615 bytes)
VERIFY PASS  vivian-ep wrote its transcript
```

跑的那条命令（容器内，与 `psl emu` 的固定参数同形）：`-M virt -cpu max -smp 2 -m 1024 -accel tcg,thread=multi -display none -vnc :9 -device vivian-ep,pose-producer=on,sensor-run=timer,pose-basis=app,pose-confidence=1,transcript=… -netdev user,id=net0,hostfwd=tcp::12222-:22 -device virtio-net-pci,… -fsdev local,id=share,path=…,security_model=none -device virtio-9p-pci,fsdev=share,mount_tag=pslshare -device virtio-gpu-pci -serial file:… -monitor unix:…`。

**(2) 带客体：配置 a 的原厂 bring-up 跑在这个二进制上**（`logs/b10-devq-verify/`，`verify overall: PASS`）：
用 `stock/bringup/run-stock.sh --dry-run` 得到的同一套配方（原厂 GKI Image 只按路径只读挂载、13 个原厂模块的 initramfs、`out/dts/virt-copro.dtb`、`-M virt,gic-version=3 -smp 2 -m 2G`、`vivian-ep` 固定在 `bus=pcie.0,addr=0x2`），再加上 user netdev + 9p + virtio-gpu + VNC：

- 客体正常启动并打到控制台（563 行），原厂协处理器栈上线：`copro_pci_probe` → virtio / rpmsg → `literpc literpc_ctrl0: literpc_chrdev_probe success`，`bringup: devnode /dev/literpc0 / /dev/literpc_ctrl0 present`；设备 transcript 609 行——**设备模型在这个二进制上照样工作**；
- 上面 14 项检查在客体运行期间**全部再过一遍**（HMP、`info pci` 的 `1e93:100b`、9p、virtio-gpu、user netdev、`info vnc`、`screendump`）。
- 注意 PCI 槽：`vivian-ep` 要固定 `addr=0x2` 时必须**先**创建它，否则 `-virtfs`/9p 会先占掉 2 号槽（实测报 `slot 2 function 0 not available ... in use by virtio-9p-pci`）。`psl emu` 的后端不写 `bus`/`addr`（B9 §2.3），不会遇到这个问题。

**(3) virtio-gpu 被客体真正驱动**（`logs/b10-devq-verify-emuk/`）：用并行会话导出的 `emu` 内核（`out/export/emu/Image`，`CONFIG_DRM_VIRTIO_GPU=y`）在本镜像上启动，客体日志里：

```
[drm] pci: virtio-gpu-pci detected at 0000:00:04.0
[drm] features: -virgl +edid -resource_blob -host_visible
[drm] number of scanouts: 1
[drm] Initialized virtio_gpu 0.1.0 for 0000:00:04.0 on minor 0
```

即**客体侧的 virtio-gpu 驱动在这个二进制上成功初始化了设备**（该次启动没有 rootfs，`drm` 初始化之后内核按预期在挂载根文件系统时 panic，所以那一轮的 HMP 检查没做——HMP / screendump 由 (1) 和 (2) 证明）。`screendump` 得到的 640×480 帧是**空白**的：原厂 GKI 没有 virtio-gpu 驱动，`emu` 内核也关掉了 `DRM_FBDEV_EMULATION`，没有东西往上画（见 §9）。

---

## 7. devtools 该怎么用（`qemu_args` 与后端 JSON）

按 `docs/b9-devtools-backend.md` §2（拓扑 0、不写 `bus=` / `addr=`，让 QEMU 自动选空槽，驱动按 PCI id 绑定）：

```json
"qemu_image": "psl-emu-vivian-qemu:1",
"qemu_binary": "/opt/vivian-qemu/bin/qemu-system-aarch64",
"qemu_args": [
  "-device",
  "vivian-ep,pose-producer=on,slam-rate-hz=100,sensor-run=timer,pose-confidence=1,pose-basis=app,transcript={state}/vivian.transcript"
]
```

- `pose-producer=on` + `sensor-run=timer`：位姿与传感器数据自己走（不需要钩子脚本）。
- `pose-confidence=1`：`pico_swan` 才认位置有效。
- `pose-basis=app`：应用侧站立高度 1.6 m，`monado_env` 保持默认的 `PICO_SWAN_BASIS=app`，selftest 的 `mean_y_range [1.3, 1.9]` 可以照用。
- `transcript={state}/vivian.transcript`：`{state}` = 容器内 `/emu`（实例目录），与 `serial.log` 并排。
- 想要显示：`qemu_args` 是原样追加的 QEMU 参数表（`devtools/psl/emu.py:1058`），所以显示这一路不用改 psl——在同一个表里再加 `"-device", "virtio-gpu-pci", "-vnc", ":0"` 就行：psl 固定的 `-display none` 与 `-vnc` 并存，HMP `screendump` 也能随时抓帧（§6.2 实测）。完整示例：

```json
"qemu_args": [
  "-device", "vivian-ep,pose-producer=on,slam-rate-hz=100,sensor-run=timer,pose-confidence=1,pose-basis=app,transcript={state}/vivian.transcript",
  "-device", "virtio-gpu-pci",
  "-vnc", ":0"
]
```

- 不提供 `-icount` 确定性配方（与 `-accel tcg,thread=multi` 冲突，`docs/b9-devtools-backend.md` §2.3）。

---

## 8. 给 devtools 的速查（四条）

1. **镜像名**：`psl-emu-vivian-qemu:1`（本机已构建；重建用 `stageb-qemu/docker/build-emu-qemu.sh`）。
2. **镜像里的 QEMU 路径**：`/opt/vivian-qemu/bin/qemu-system-aarch64`（身份文件 `/opt/vivian-qemu/MODEL_BUILD`；镜像里有 bash 与 socat）。
3. **位姿有效性属性**：`pose-confidence`，devtools 传 **`pose-confidence=1`**（模型默认 3 = 阶段 B 冻结行为）。
4. **坐标基决定**：取 B9 §5.4 的**第 3 案**——新属性 `pose-basis`，devtools 传 **`pose-basis=app`**（默认 `raw` 保持冻结轨迹）；客体保持默认 `PICO_SWAN_BASIS=app`，selftest 的 `mean_y_range` 仍是 `[1.3, 1.9]`。

---

## 9. 没做 / 没验证

1. **画面里有内容的 screendump 没做**：只证明了 screendump 路径能出帧、客体能初始化 virtio-gpu。要看到真正的图像，需要一个有 rootfs 的 `emu` 客体 + 会画东西的东西（Monado 合成器或 fbcon；`emu` 内核的 `DRM_FBDEV_EMULATION` 是关的）。
2. **SSH / 9p 的"端到端"没做**：验证到的是 QEMU 侧接受 `-netdev user,hostfwd=…` 与 `-fsdev local` + `virtio-9p-pci` 并把设备建起来；没有客体真的 `ssh` 进去或 `mount -t 9p` 挂上 `/mnt/host`（需要 `emu` 客体与 psl 的 rootfs，属 B9 工作清单第 6–8 项）。
3. **psl 自己没跑过**：`psl emu start` / `psl selftest` 由 devtools 会话跑；本阶段只保证镜像、二进制路径与 `qemu_args` 可用。
4. **`-icount` 确定性配方在这个镜像里没验证**（也不打算提供，B9 §2.3）。
5. **镜像不是多架构**：只建了 `linux/arm64`（本机 Docker VM 的架构）。
6. `pose-basis=app` 的数值由模型侧 qtest / svc-unit 验证；**`pico_swan` 实际换轴后的平均高度与 VALID+TRACKED 比例仍待 devtools 实测**（B9 §10 第 5 条）。
7. B9 工作清单的第 2、3、6、7、8 项（`emu` 内核变体、depmod 树、客体包、后端 JSON 定稿、跑 selftest）不在本阶段范围内：`emu` 内核与模块树由并行会话做（`docs/b10-emu-kernel.md`、`out/export/`）。
