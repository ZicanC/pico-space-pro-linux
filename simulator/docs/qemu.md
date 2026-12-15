# 在 QEMU 客体里、经过合成器回放（M4 第五阶段）

`tests/qemu/` 把一段录制放进 QEMU（TCG）客体里回放：能回放的 copro-sim 加载录制，Monado（`pico_swan`，按帧推进）由 systemd 单元带起，合成器会话上屏，`psl-room-app --render` 跑完整段录制。不依赖 `devtools/`。全部结论是合成测试。

```bash
tools/workspace.py run simulator/tests/qemu/run-qemu.sh sim-window   # Monado 在 sway 里开全屏窗口
tools/workspace.py run simulator/tests/qemu/run-qemu.sh sim-lease    # 头显连接器 non-desktop，Monado 经 DRM 租约上屏
```

产物在构建副本的 `simulator/out/qemu/<场景>/`，汇总 `summary.log`，末行 `M4 qemu <场景>: ALL OK` 才算通过。

**2026-12-14 起默认不用 Docker（`PSL_SIM_RUNNER=builder`）。** 第 1 步（编客体用的三个程序、生成录制、对照甲）在 Builder VM 的 SDK 根里，
构建目录是 `psl monado test` 用的 vol `monado-pico-build`（先 `psl monado test` 编好 Monado）；对照乙在同一个 SDK 根里以
`--privileged` 只读挂 rootfs；第 2 步 QEMU 是宿主上原生的 `qemu-system-aarch64`（Homebrew 11.1.4，`PSL_QEMU` 可换），仍是 TCG、
参数和容器里相同（`QEMU_ACCEL=hvf` 只用来试速度）；判定本来就在宿主上。`PSL_SIM_RUNNER=docker` 还走下表里的容器。
下表和后面的结果是容器版的记录。

不用 Docker 的实测（2026-12-14，Apple M4，`docker` 换成只记录、返回失败的替身，Docker 调用 0 次）：`sim-window` 共 384 秒，
`M4 qemu sim-window: ALL OK`。第 1 步 31 秒，QEMU 343 秒（房间应用每次回放约 52 秒、1.5 帧/秒），判定几秒。客体里两次回放逐条相同；
对照乙和客体 8 条流逐条相同；三帧截屏都过（像素一致率 99.42 % 以上，形心偏差 0.32 个眼图像素以内，允许 1）；反向用例都被检出。
对照甲现在是 SDK 根里 gcc 16 编的 Monado（原来是容器里的 gcc 12）：和客体只差 `obs_views`（79 / 80 条，最大差 1.49e-7），
`obs_head`、`obs_gaze` 逐条相同（容器版是 1 / 80、33 / 80 条不同）。`sim-lease` 这次没有跑。单独重做判定：`simulator/tests/qemu/judge.sh <out 目录> <场景> 0`（整幅截屏判定后只留缩小的 PNG，要重判截屏得带 `KEEP_PPM=1` 重跑）。

## 用的是什么

| 东西 | 来源 |
|---|---|
| 内核、图形会话的测试 rootfs | `compositor/out/kernel/Image`、`compositor/out/rootfs/psl-compositor-rootfs-aarch64.ext4`（只读，QEMU 用 `snapshot=on`）。里面有 monado-pico 25.1.0-10、psl-compositor 0.1.0-5、psl-copro-sim 0.1.0-3、openxr 1.1.60、vulkan-swrast（Mesa 26.3.1，llvmpipe） |
| initramfs | `stageA/out/initramfs/psl-initramfs.cpio.lz4` |
| 客体里的入口 | rootfs 里 compositor 测试包的 `psl-comptest.service`：挂 9p 共享目录，运行共享目录里的 `guest/run.sh`。simulator 只提供这个脚本，没有再叠 rootfs 层 |
| 客体用的三个程序 | `copro-sim`（`-DCOPRO_SIM_REPLAY`）、`shim.so`、`psl-room-app`（带渲染），在 monado-pico 的构建容器里编出来，经共享目录送进客体，拷到 `/opt/psl-sim/`。rootfs 里的 psl-copro-sim 0.1.0-3 不会回放，所以换掉它的程序 |
| Monado | rootfs 里包好的那个（25.1.0-10，已经带帧时钟的驱动），没有换 |
| QEMU | 自己的测试镜像 `psl-sim-tools:1`（Debian trixie，QEMU 10.0）；容器名 `psl-sim-*`。`-M virt -cpu max -smp 4 -m 4096 -accel tcg,thread=multi`，`virtio-gpu-pci`，内核参数 `virtio_gpu.psl_hmd=1`（lease 场景再加 `virtio_gpu.psl_non_desktop=1`） |
| 录制 | `scenarios/quick-grab.json`：80 帧（1.097 s），注视杯子（第 14 帧起）→ 右手抓起（第 38 帧）→ 放下（第 62 帧）。反向用例用的是把“抓”那一步延长 0.1 s 的版本（87 帧） |
| 眼缓冲 | 每只眼 222×480（`--eye-size`，环境变量 `EYE_SIZE` 可改）。bypass 档位下运行时推荐的是 1776×3840；用小的是因为 TCG 里慢 |

用短的录制和小的眼缓冲是为了让一次运行在十几分钟内结束；1023 帧的 `walk-look-grab` 也在客体里完整跑过一次，见下面“长录制”一节。

## 客体里怎么带起来（实测可用的做法）

都是运行时写的文件，不改包里的单元（`tests/qemu/guest/run.sh`）：

1. **copro-sim 回放录制。** 给系统单元 `psl-copro-sim.service` 写 drop-in `/run/systemd/system/psl-copro-sim.service.d/30-replay.conf`：

   ```ini
   [Service]
   EnvironmentFile=-/run/psl-sim/copro-sim.env
   ExecStart=
   ExecStart=/opt/psl-sim/copro-sim /run/copro-sim /run/psl-sim/copro-sim.transcript
   ```

   `systemctl daemon-reload`；每次回放前往 `/run/psl-sim/copro-sim.env` 写 `COPRO_SIM_REPLAY=<录制>/replay.bin`，再 `systemctl restart psl-copro-sim.service`。单元原有的 `ExecStartPost`（等 `ready`）照常起作用。录制目录要 `psl` 用户可读。等包里的 copro-sim 会回放之后，`ExecStart` 那两行就不需要了，只留 `EnvironmentFile`。
2. **Monado 开帧时钟。** rootfs 里已有 compositor 测试包的 drop-in `monado.service.d/20-psl-sim.conf`（`EnvironmentFile=-/run/psl-comptest-env/monado-sim.env`）。往这个文件写：

   ```
   LD_PRELOAD=/opt/psl-sim/shim.so
   COPRO_SIM_DIR=/run/copro-sim
   PICO_COPRO_SYSFS=/run/copro-sim/sysfs/
   PICO_SWAN_SOURCE=sim
   PICO_SWAN_ENABLE=1
   PICO_SWAN_SIM_CLOCK=frame
   PICO_SWAN_IMU=1
   PICO_SWAN_SIM_LOG_DIR=<运行目录，psl 可写>
   PSL_FRAME_MARK=1
   PSL_FRAME_MARK_ORIGIN=bl
   ```

   `monado.service` 是用户单元、套接字激活：房间应用连上时才按当时的环境文件启动。两次回放之间 `systemctl --user stop monado.service`（驱动的两条日志这时才写完），下一次连接时重新启动。
3. **房间应用。** 以 `psl` 用户（`XDG_RUNTIME_DIR=/run/user/1000`）运行，不给 `--runtime`：经 OpenXR loader（`/usr/lib/libopenxr_loader.so.1` + `/etc/xdg/openxr/1/active_runtime.json`）找到 Monado。

## 判定和容差（容差在第一次进 QEMU 之前就写进了代码）

**1. 客体里的结果对容器里同一段录制的结果。** 有两个对照：

- 对照乙：把客体的 rootfs 只读挂进一个容器、chroot 进去，用客体里那个 `monado-service` 和同样的三个程序、同样的参数回放（原生 CPU，null 合成器；`tests/qemu/native-ref.sh`，容器要 `--privileged` 才能挂 loop，镜像文件不被写）。它和客体的差别只剩 TCG 和合成器会话。**要求 8 条流逐条相同。**
- 对照甲：monado-pico 的构建容器（Debian bookworm，自己编的 `monado-service`）。两边的 Monado 不是同一个构建，不要求逐条相同，只报告差异；数值由 `psl-sim check`（对录制的真值，容差 1e-4 m / 1e-4 rad）判定。

**2. 屏上的画面**（`psl-sim check-screen <录制> <运行> <帧> <截屏>`，`psl_sim/screen.py`）。截屏是 QEMU 的 `screendump`，也就是 virtio-gpu 头显连接器的扫描输出（3552×3840）。应用在三帧上停住（注视着杯子的一帧、抓着的一帧、放下之后的一帧，由录制的预期事件算出来：第 26、50、68 帧），停住之后等合成器又上屏 3 帧再截。

应用交的投影层用的就是运行时给的那一帧的视图位姿和视场，合成器上屏用同一组位姿，所以重投影是恒等变换，眼图只是被放大到各自的视口里（bypass 档位：左右各 1776×3840，不旋转，无畸变校正）。容差：

- 眼图的每个像素在屏上取它覆盖区域的中心点比较（左下角 512×8 的帧号带除外），每通道差 ≤ 8，**至少 97 % 的像素一致**（放大时的滤波会让边缘那一圈像素混色）；
- 眼图里够 12 个像素的每个物体，屏上同一种颜色的形心与期望的形心相差 **≤ 1 个眼图像素**（放大 8 倍后即 8 个屏幕像素）。期望的形心是把同一张眼图双线性放大到视口后用同样的办法量出来的，只用到眼图，不用合成器的输出。物体在眼图里的位置已经由 `check-render` 按那一帧的位姿用独立的参考渲染核对过。
  **这一条在 2026-12-12 改过，是在看到长录制的两次失败之后改的**：原来的期望值是物体在眼图里的像素的形心，容差同样是 1。原来的写法在物体被别的物体挡住一部分或带白框时自身有偏（见“长录制”一节），两种量法现在都打印，判定用新的；容差和像素一致率的门槛没有变；
- 录制说被抓着的物体，屏上必须是补色；被注视的必须有白框像素；其余的两样都不能有。

**3. 同一段录制在客体里回放两次**：`psl-sim compare`，8 条流逐条相同。第一次带停住和截屏，第二次不停，所以也说明停住不影响记录的东西。

**4. 反向用例**（都在客体里触发）：回放改过的录制，`compare` 对原来的运行、`check` 对原来的录制都必须报不一致；把抓着那一帧的截屏当成注视那一帧来检查必须不过；把一张截屏整体向右平移 2 个眼图像素，检查必须不过并且不过的要包括形心那一项（针对改过的形心判据加的）；Monado 不设 `PICO_SWAN_SIM_CLOCK` 时应用必须报“连不上帧时钟”并以 1 退出。

## 实测结果（2026-12-12，合成测试）

两个场景各跑一次，都是 `ALL OK`（window 另有一次更早的运行，数据流和截屏的数字相同）。跑的时候机器上还有别的会话的构建和 QEMU，负载 11–17。

| 项目 | sim-window | sim-lease |
|---|---|---|
| 上屏路径（`PSL_XR_PATH_RESOLVED`） | window（sway 里的全屏窗口） | lease（DRM 租约，dumb 缓冲） |
| 客体系统状态 | running，无失败单元，无等待超时 | 同左 |
| 运行时怎么找到的 | OpenXR loader + `active_runtime.json` | 同左 |
| 判定 3：客体里两次回放 | 8 条流逐条相同（头 / 视图 / 注视 / 手 / 手柄各 80 条，事件 4 条，`drv_imu` 2196 条，`drv_events` 2 条） | 同左 |
| 判定 1：对照乙（同一用户态，原生，null 合成器）对客体 | 8 条流逐条相同 | 同左 |
| 判定 1：对照甲（构建容器）对客体 | 不是逐条相同，见下 | 同左（数字相同） |
| 客体里的观察值对录制 | 通过：头部位置最大差 1.2e-8 m、朝向 2.6e-8 rad，手部关节 2.7e-7 m，传感器 1.3e-7，4 个事件一致 | 同左 |
| 客体里的眼图对参考渲染 | 36 张图，60480 个采样像素 100 % 相同 | 同左 |
| 判定 2：截屏（第 26 / 50 / 68 帧） | 三帧都通过；像素一致率 99.42–99.51 %（要求 97 %），物体形心最大偏 0.35 个眼图像素（允许 1）；第 26 帧杯子有白框，第 50 帧杯子是补色，第 68 帧都是原色 | 同左（数字相同） |
| 帧时钟：停住时合成器帧号 → 放行时 | 4→9、11→16、17→22，时钟帧号 26 / 50 / 68 没动 | 12→17、19→24、25→30，没动 |
| 判定 4：反向用例 | 4 个都被检出 | 同左 |
| QEMU 总用时 | 665 s | 609 s |

**对照甲的差异和原因。** 第一处不同：`obs_gaze` 第 7 帧的 `dir`（-0.0194425988 对 -0.0194425976）；`obs_head` 只有第 43 帧的 `q` 不同，`obs_views` 第 43 帧起。总共 `obs_head` 1 / 80 条、`obs_gaze` 33 / 80 条、`obs_views` 24 / 80 条不同，最大差 1.2e-7；手、手柄、事件、驱动的两条流逐条相同。原因定位到“Monado 是两个不同的构建”：构建容器里是 GCC 12.2 / glibc 2.36 编的，客体里是 GCC 16.1 / glibc 2.43 编的包；把客体的用户态拿到原生 CPU 上跑（对照乙），结果就和客体逐条相同，所以不是 TCG 的浮点、也不是合成器造成的。是编译器生成的浮点指令不同还是 libm 不同，没有再往下分。房间应用和 copro-sim 在两边是同一个二进制文件。这和 README“已知限制”里原来写的“换一份不同编译选项的 `monado-service`，结果可能在最后一位上不同”是同一件事，现在是实测到了。

**每帧耗时（TCG，222×480 每眼，停住的时间已扣除）。**

| 运行 | 帧数 | 用时 | 每帧 |
|---|---|---|---|
| window：run1 / run2 / 改过的 | 80 / 80 / 87 | 105.0 s / 116.9 s / 113.5 s（更早一次 95.5 / 95.5 / 96.6 s） | 1.1–1.5 s |
| lease：run1 / run2 / 改过的 | 80 / 80 / 87 | 84.6 s / 91.6 s / 81.9 s | 0.9–1.15 s |
| 构建容器（原生，null 合成器） | 80 | 4.1–5.0 s | 0.05–0.06 s |
| 对照乙（原生，客体用户态） | 80 | 4.5 s | 0.06 s |

也就是 TCG 里比原生慢约 20 倍，每帧 1 秒左右。合成器自己上屏一帧（整幅 3552×3840）要 8–15 秒，比应用慢一个量级。

## 长录制（1023 帧的 `walk-look-grab`，2026-12-12）

```bash
SCENARIO=walk-look-grab QEMU_TIMEOUT=14400 tools/workspace.py run simulator/tests/qemu/run-qemu.sh sim-window
```

window 路径、每只眼 222×480，完整跑完（QEMU 用时 3274 秒）。产物在 `simulator/out/qemu/sim-window-walk-look-grab/`。**末行是 `FAILED (2)`**：数据流的结论全部成立，三张截屏里两张没过形心判据。

| 项目 | 结果 |
|---|---|
| 三次回放（1023 / 1023 / 改过的 1030 帧） | 都跑完，退出码 0；用时 1044 s / 900 s / 983 s，每帧约 1.0 秒 |
| 客体里两次回放 | 8 条流逐条相同（15 个事件，`drv_imu` 28390 条） |
| 对照乙（同一用户态，原生）对客体 | 8 条流逐条相同 |
| 对照甲（构建容器，另一个 Monado 构建）对客体 | `obs_head` 314 / 1023 条、`obs_gaze` 83 条、`obs_views` 756 条不同，最大差 2.4e-7（短录制上是 1 / 33 / 24 条；轨迹长、转头多，末位差出现得多，量级相同） |
| 客体里的观察值对录制 | 通过，15 个事件一致 |
| 客体里的眼图对参考渲染 | 通过 |
| 帧时钟：停住时（第 236、362、452 帧，各 48–55 秒） | 合成器帧号各走 5 帧，时钟帧号不动 |
| 反向用例 | 4 个都被检出 |
| 截屏第 236 帧（注视杯子） | 通过 |
| 截屏第 362 帧（抓着杯子） | **不过**：像素一致率 99.47 %（过），杯子、球的形心偏差 0.24 像素以内（过），右眼里“书”的形心偏 (+1.16, +1.19) 个眼图像素，超过允许的 1 |
| 截屏第 452 帧（放下之后，注视着书） | **不过**：像素一致率过；两只眼里“书”的形心偏 (+0.47, −1.07) 和 (+0.53, −1.25) |

没过的都是“书”这一个物体：第 362 帧它被手里的杯子挡住一部分，第 452 帧它带着白框。为了分清是合成器把画面放偏了还是形心这个判据本身有偏，把同一帧的眼图用双线性插值放大成一张“理想的屏”，再用同一个检查去量：书的形心在理想的屏上已经偏了 (+0.84, +0.91)（第 362 帧右眼）和 (+0.46, −0.75)、(+0.48, −0.86)（第 452 帧），方向和实测一致；实测比它多出的 0.3–0.4 个像素和没被遮挡的物体在实测里的偏差（0.2–0.35）是同一个量级。也就是说，超出的部分主要来自判据：形心是按“颜色在容差内的像素”算的，物体被别的物体或白框盖住一部分时，放大滤波在交界处混出来的颜色不对称地落进或落出容差，形心就被带偏。画面整体没有偏（像素一致率和其它物体的形心都说明这一点）。

上面是**旧判据**（期望值 = 物体在眼图里的像素的形心）下的结果，保留作记录。之后判据改成把实测的形心和“同一张眼图双线性放大后量出的形心”比，容差仍是 1 个像素（改法和条件见“判定和容差”第 2 条）。短录制的三帧里物体都没有被遮挡，所以当时没有暴露这个问题。

### 新判据下重跑（2026-12-12）

长录制完整重跑了一遍（QEMU 用时 3160 秒，三次回放 957 s / 936 s / 902 s），末行 `M4 qemu sim-window: ALL OK`：

| 截屏 | 像素一致率 | “书”的形心偏差，新判据（对双线性放大后的眼图） | 同一张截屏按旧量法 |
|---|---|---|---|
| 第 236 帧（注视杯子） | 过 | 左眼 (+0.01, −0.02)，右眼 (+0.01, −0.04) | (+0.13, −0.23)，(+0.14, −0.30) |
| 第 362 帧（抓着杯子，书被挡住一部分） | 过 | 左眼 (+0.20, +0.14)，右眼 (+0.32, +0.29) | (+0.62, +0.57)，(+1.16, +1.19) |
| 第 452 帧（注视着书，带白框） | 过 | 左眼 (+0.02, −0.32)，右眼 (+0.05, −0.39) | (+0.47, −1.07)，(+0.53, −1.25) |

三张截屏所有物体的形心偏差最大 0.39 个眼图像素（允许 1），像素一致率最低 99.39 %（要求 97 %）。这一遍的截屏和上一遍不是同一次运行，但旧量法在这一遍上的数字和上一遍相同，说明差别来自量法而不是哪一次运行。其余项目和上一遍一样：客体里两次回放 8 条流逐条相同，与对照乙逐条相同，对真值和参考渲染都过，停住时时钟不动。

反向用例在新判据下：原有的 4 个都被检出；新加的“截屏整体平移 2 个眼图像素”被检出，形心一项不过 6 处。

短录制的两个场景（`sim-window`、`sim-lease`）在新判据下也重跑了一遍，都是 `ALL OK`：三帧截屏都过，形心偏差最大 0.32 个像素，新加的平移反向用例被检出。

## 帧时钟和合成器的关系（实测）

按约定文档现在的写法，推进跟的是应用的帧，合成器重复上屏不推进。在真正的合成器下确认了：

- 应用在某一帧停住（不再交新帧）期间，合成器继续上屏（Monado 的帧号标记在走：每次停住期间至少又走了 5 帧），放行时应用向帧时钟查到的帧号仍然是停住的那一帧（不是则应用报错退出）。停住的时间在 40–70 秒。
- 反过来，TCG 里合成器比应用慢得多：整幅 3552×3840 的输出，合成器 8–15 秒才上屏一帧，应用约 1 秒一帧。应用交的 80 帧里合成器只上屏了其中一小部分（整次运行合成器帧号只走到 20–30），观察流和事件流不受影响（与对照乙逐条相同）。
- **截屏对应的应用帧号怎么查。** 帧号带里的数字是 Monado 合成器自己的帧计数，不是应用帧号。要截到确定的一帧，用应用的 `--hold-frames A,B,.. --hold-dir DIR`：应用交完第 N 帧后打印 `psl-room-app: holding frame N` 并等 `DIR/release-N` 出现；这期间屏上稳定下来的就是第 N 帧。对应关系记在结果目录的 `hold-run1.txt`（应用帧号、截屏时和放行时的合成器帧号）和应用日志的 `released frame N after … s, clock frame N` 里。不停住的时候，屏上是哪一个应用帧没有办法从截屏本身查到——帧号带不带应用帧号，这一点没有做。

## 没有覆盖的

- 只有 bypass 档位（无旋转、无畸变校正）。别的档位下眼图到面板的映射不是简单放大，`check-screen` 不适用。
- 只在三帧上截了屏；其余帧只有应用交上去之前的眼图（每 5 帧存一张，`check-render` 核对）。
- 重投影是恒等的情形。应用如果用旧位姿交帧（真实应用算得慢时会这样），画面会被运行时扭到新位姿上，这里没有测。
- 实时推进方式没有在客体里跑：每帧一秒以上，没有意义。
- QEMU 里的 Vivian 模型作后端：写这一节时还没有接（等 Stage B）。后来接上了（M4 第六、七阶段），和 copro-sim 后端 8 / 8 条流逐条相同，见 [qemu-vivian.md](qemu-vivian.md)；模型后端上的录制回放没有经过合成器上屏。
