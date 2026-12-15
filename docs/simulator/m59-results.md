# M5.9 结果：无 Docker 全量回归

2026-12-13 · Mac mini M4（10 核，16 GB），macOS 26.5.1，原生 QEMU 11.1.4 + HVF。验收条件见 [ROADMAP 的 M5.9 一节](../../ROADMAP.md) 和 [加速与测试策略](acceleration-and-testing.md) 的 L3 判定。

**结论：从干净检出开始，构建和回归在禁用 Docker 的情况下全部通过，Docker 调用 0 次。** 最终结果都在同一个提交 `3536be1` 上：系统构建 16 步全部通过，全量回归 22 步全部一次通过，用时 14868 秒（约 4.1 小时），两份记录的 Docker 调用都是 0 行。各次运行分别是：

- **第一次完整构建：** 在 `32147e1` 上跑，14 步，1000 秒。它复用了之前没跑完的几次尝试在同一个构建目录里留下的结果，不是严格意义上的从零构建，见第 2 节。
- **中间一轮：** 在 `a520b66` 上构建 16 步全部通过，全量回归 22 步里 21 步通过。compositor 里有一个场景截到全黑的画面，原因是截屏前只固定等 3 秒，修好（`47c0b10`）后补跑通过。另外模拟器 6 步虽然判为通过，客体其实都没有正常关机，是启动器超时后结束 QEMU，修好见 `0d29016`、`3536be1`。
- **最终一轮：** 在 `3536be1` 上跑。构建 16 步全部通过，275 秒（同一个构建目录，不是从零开始）。全量回归 22 步全部一次通过，模拟器每一步都正常关机，QEMU 退出码 0。
- **最终一轮之后的两处修复和补跑：** 核对数字时发现两个问题，都只改了启动器（`simulator/interactive/launch.py`），不改判据。第一，完整模式 Bypass 的"输入到合成帧"客体延迟算成了 None（`211a814`）。第二，快速模式关机要约 36 秒（`5eb6f98`）。修好后在 `5eb6f98` 上补跑了模拟器 6 步，全部通过。

之前两轮（第一轮 `32147e1`、复跑 `874619e`）和中间一轮的失败和修复见第 4 节。

## 1. 环境和方法

- **干净检出。** `tools/clean-checkout.py` 在 `~/psl-clean-m59/` 下新克隆一份仓库，构建目录也是新的，不借用主工作树的任何缓存或产物。固定输入（软件包缓存、Arch Linux ARM 基础包等按锁文件下载、校验的内容）照常从网络获取。
- **禁用 Docker。** 本机仍装着 Docker Desktop，没有卸载。`psl build system --no-docker` 和 `psl test all --no-docker` 在 PATH 最前面放一个 `docker` 替身：任何调用都记进 `docker-calls.log` 并返回失败；`DOCKER_HOST` 同时指向一个不存在的套接字。所有通过的构建和全部回归的记录都是 0 行。第一次完整构建之前，有 3 次没跑完的构建尝试各记了 1 行 `docker info`，来源是 QEMU 自己的 `configure` 在探测容器工具。见第 4 节，已在 `66825e7`、`8ea4a9c` 关掉。仓库代码里没有用绝对路径调用 docker、直连 docker.sock 或调用 podman 的地方，绕不过这个替身。所以结论是"不需要 Docker"，不是"在没装 Docker 的机器上跑过"。
- **后端。** 构建在 Builder VM 里（`PSL_BUILD_BACKEND=builder`，Arch Linux ARM，内核 7.3.8）。设备虚拟机用阶段 B 定制的 `qemu-system-aarch64`（带 `vivian-ep`）。原生 QEMU 已经是本地默认后端，Docker 只作为 CI 的可选后端保留。
- **报告位置**（没有提交进仓库）：原来在干净树的 `work/devtools/out/regress/` 下。2026-12-13 删掉干净树之前，全部报告目录和运行日志复制到了主构建目录的 `work/devtools/out/regress-archive/psl-clean-m59/`，下面的编号不变：
  - 构建：第一次完整构建 `20261212-215618-build-system/`；手动选了 simulator-guest 一步的重编 `20261212-221322-build-system/`；复跑前加 `stageb-display-tools` 的那次 `20261213-012157-build-system/`；增量构建 `20261213-162748-build-system/` 和还原改动后的 `20261213-163235-build-system/`；最初没跑完的 3 次尝试 `20261212-212028`、`212116`、`214728`（各 1 次 `docker info`）。以上都在 `devtools/out/regress/` 下
  - 第一轮回归：`devtools/out/regress/20261212-221340-test-all/`
  - 复跑：`devtools/out/regress/20261213-012207-test-all/`
  - 中间一轮（`a520b66`）：构建 `devtools/out/regress/20261213-102059-build-system/`，回归 `devtools/out/regress/20261213-102919-test-all/`；compositor 的补跑 `20261213-144110-test-all/`；第一处关机修复（`0d29016`）后模拟器 6 步的补跑 `20261213-161800-test-all/`（快速模式和回放已正常关机，完整模式 4 步仍是超时后结束 QEMU，要到 `3536be1` 才修好）
  - 最终一轮（`3536be1`）：构建 `devtools/out/regress/20261213-164943-build-system/`，回归 `devtools/out/regress/20261213-165418-test-all/`
  - 最终一轮之后模拟器 6 步的补跑：`211a814` 上 `20261213-210320-test-all/`，`5eb6f98` 上 `20261213-211922-test-all/`
  - 每份报告都有 `summary.md`、`report.json`、各步日志和 `docker-calls.log`。

## 2. 构建

| 步骤 | 用时（秒） | 说明 |
|---|---|---|
| builder | 119 | 第一次 `psl builder init`：按 packages.lock 离线安装 275 个包（输入已由干净检出取到本机）；之后启动约 6 秒。这个数字取自没跑完的 `212116`，那次 Builder VM 初始化本身是成功的 |
| vivian-qemu | 49 | macOS 原生构建带 vivian-ep 的 QEMU |
| stagea-kernel | 26 | 复用 `212116` 里编好的构建树（那次 349 秒） |
| stagea-rootfs | 77 | |
| stagea-initramfs | 19 | |
| stageb-kernel-emu | 258 | |
| stageb-kernel-hmd | 252 | |
| stageb-display-tools | 9 | 复跑前新加的一步（见第 4 节） |
| stageb-dfs-decoder | 19 | 最终一轮前新加的一步（见第 5 节），数字取自最终一轮 |
| compositor-kernel | 22 | 复用 `212116` 里编好的构建树（那次 239 秒） |
| compositor-pkgs | 0 | 输入没变，复用 `214728` 里构建的包（那次 142 秒） |
| repo | 108 | |
| compositor-rootfs | 108 | |
| desktop-pkgs | 0 | 同上，复用 `214728` 的结果（那次 13 秒） |
| desktop-rootfs | 71 | |
| simulator-guest | 10 | |

不算 Builder VM 初始化，第一次完整构建 1000 秒，算上后来新加的 `stageb-display-tools` 和 `stageb-dfs-decoder` 约 1028 秒。这次构建复用了之前没跑完的尝试留下的两个内核构建树和合成器、桌面的软件包（上表已注明）。把这四步换成第一次真正编译的用时，真正从零开始约 1700 秒，这是按各次记录相加的估算，没有单独跑过。**增量编译**：在 `0d29016` 上改一处客体程序源码（`psl-simdrive.c`），不加 `--only`，直接跑 `psl build system --no-docker`：16 步全部通过，286 秒，Docker 调用 0 次。

- simulator-guest 发现源码变了，重编 3 个客体程序，用了 9 秒。
- 合成器和桌面的软件包、rootfs 按输入戳跳过，都是 0 秒。
- 有 9 步不管输入变没变，每次都进 Builder VM 做一遍。4 个内核在持久的构建树里增量编译，每个连同虚拟机启停 22–39 秒。阶段 A rootfs 可复现地重建一遍，80 秒，内容不变的文件不发布，所以下游的输入戳不会失效。另有 repo 18 秒等。
- 把改动还原后再跑一次是 284 秒，其中 simulator-guest 因为源码又变了（还原也算改动），重编用了 9 秒。真正什么都不改时约 275 秒，见最终一轮 `3536be1` 上的构建 `164943`，那次 simulator-guest 只用 0.1 秒。

所以一次增量构建的下限约 4.6 分钟，主要花在阶段 A rootfs 和虚拟机启停上。给这几步加输入戳是可以做的优化，但阶段 A rootfs 的输入很多，漏掉一项就会用到过期的产物，这次没有做。之前版本写的"只重编 simulator-guest，约 9 秒"，是用 `--only` 只选了这一步的结果（`221322`），不是整套构建自己的判断。

**M5.9 之后的构建提速。** 之前每个用到 Builder VM 的步骤都自己开关机一次，什么都不改的构建里共约 11 次，每次约 8 秒。现在 `psl build system` 只开一次机，全部跑完再关。各步骤本来就支持在已经运行的虚拟机上跑，构建内容不变。同时修了一个不可复现点：合成器内核每次都重新打补丁、重新链接，版本串里的构建计数 `#N` 跟着加一，同样的输入每次得到不同的 Image。现在两个内核构建都固定了 `KBUILD_BUILD_VERSION=1`。在干净树里连续构建两次，什么都不改时总用时从 275 秒降到 193 秒，Docker 调用 0 次。阶段 A 和阶段 B 内核、rootfs、initramfs、开屏工具、DFS 解码器、合成器内核和基础仓库数据库这 9 个产物，两次逐字节相同（`20261213-215328`、`215654`）。剩下的时间主要花在阶段 A rootfs（70 秒）和两个阶段 B 内核（各 32 秒）上。给它们加输入戳还要处理几件事：虚拟机缓存盘里的 kbuild 状态、根盘被原地改动后 `builder.json` 不变，还有 repo 步骤读的未同步源码。这次分析过，没有做。

干净树构建目录当时共约 38 GB，其中 Builder VM 的磁盘 18 GB。验收后报告留档，干净树连同 M5.8 的 Docker 参照产物（`work/m58-ref`）和几处旧测试输出目录一起删掉，磁盘可用空间从 19 GB 回到 58 GB。这几处都没有构建或测试把它们当输入读：旧测试的输出再跑一次会重新生成，M5.8 的参照只在文档里作为历史提到。

中间一轮和最终一轮都在同一个干净构建目录上把树切到对应提交，再跑 `psl build system --no-docker`：`a520b66` 上 16 步全部通过，499 秒；`3536be1` 上 16 步全部通过，275 秒。两次 Docker 调用都是 0 次。这不是从零开始的构建，输入没变的步骤直接用了已有结果，所以比上表快。`3536be1` 的内核配置改动在这之前已经在同一个构建目录里试编过，所以两个阶段 B 内核各 39 秒，和不改任何东西时一样。

## 3. 回归

下表是最终一轮（`3536be1`）的结果，22 步都在同一个提交上一次跑完。

| 步骤 | 结果 | 用时（秒） | 内容 |
|---|---|---|---|
| unit | 通过 | 131 | devtools 单元测试 |
| qtest | 通过 | 12 | Vivian 模型 qtest（原生），含回放和相机模拟的独立自检 |
| stagea-verify | 通过 | 177 | 阶段 A rootfs 验证 |
| stagea-tools | 通过 | 49 | psl-tool 单元测试，verity 设备测试在设备虚拟机里跑 |
| stagea-assets | 通过 | 293 | 阶段 A 的 QEMU 素材 |
| stagea-qemu | 通过 | 880 | 阶段 A 的 QEMU 场景，含 T22 安装中途断电 |
| compositor | 通过 | 5158 | 合成器回归 19 步：窗口、DRM 租约、无显示、无补丁等。中间一轮里 nopatch 失败过一次，见第 4 节 |
| desktop | 通过 | 2863 | 空间桌面回归，含窗口和 DRM 租约的录制回放、MR |
| selftest | 通过 | 425 | `psl selftest` |
| simtest | 通过 | 34 | `psl simtest`（录制回放） |
| displaytest | 通过 | 677 | Bypass 窗口，含 4 种故障注入，5 个用例 |
| displaytest-lease | 通过 | 648 | Bypass DRM 租约，5 个用例 |
| displaytest-dpu | 通过 | 380 | DPU 窗口，9 个用例，含参考解码器对照 |
| displaytest-dpu-lease | 通过 | 384 | DPU DRM 租约，9 个用例，含参考解码器对照 |
| displaytest-mr | 通过 | 1184 | MR 窗口，14 个用例 |
| displaytest-mr-lease | 通过 | 1221 | MR DRM 租约，14 个用例 |
| sim-fast | 通过 | 95 | 交互式模拟器快速模式自测 |
| sim-replay | 通过 | 97 | 快速模式回放复核 |
| sim-full-bypass | 通过 | 45 | 完整模式 Bypass |
| sim-full-dpu | 通过 | 47 | 完整模式 DPU |
| sim-full-mr | 通过 | 47 | 完整模式 MR |
| sim-full-notap | 通过 | 23 | 模型不接取帧时，启动器提示面板无输出 |

**跳过项：0。** 6 条 displaytest 都报告 `SKIP 0，待接入 0`。前两轮漏掉的参考解码器对照（第 5 节）现在单列成 `refdec` 一项，DPU 两条路径都通过：抽查的那一帧（这一轮是第 18 帧和第 20 帧）左右眼都与模型的输出逐像素相同（顶部标记行除外）。6 条 displaytest 走的都是默认的 Lavapipe 路径（`gpu=none`）。M5.10 为 GPU 路径加的抽样判据在这里没有生效。Bypass 和 DPU 的 4 份证据记录里，凡是按帧号定段的用例都写着 `ap_every_frame=true`：Bypass 每份 5 个用例全有，DPU 每份 9 个用例里有 8 个，`refdec` 只抽查一帧、不定段，没有这个字段。也就是按原来的严格判据判：段内每一帧都要解出来，AP 侧的帧一帧不缺。MR 的两条用的是固定的 4 帧回放窗口，没有按模型帧号定段，也就没有这个字段。

**启动、退出和重启。** 快速模式和完整模式的每一步都自己启动 QEMU，检查完后经 QMP 发 `system_powerdown`，客体关机，QEMU 退出。最终一轮里 6 步接连启动了 6 次，每次都进入空间桌面，退出码都是 0。完整模式在关机请求后约 2 秒退出。快速模式和回放当时还要约 36 秒，原因见第 4 节；修好（`5eb6f98`）后补跑，也是约 2 秒，sim-fast 从 95 秒缩短到约 60 秒。会话内部的"退出后立即再启动"没有单独的检查项，靠这些连续启动来覆盖。中间一轮和更早的运行里，这 6 步的客体都没有正常关机，是启动器超时后结束 QEMU 的（第 4 节），所以那时的"顺利退出"并不成立。

## 4. 失败和修复

| 失败的步骤 | 原因 | 修复 |
|---|---|---|
| unit（第一轮） | 一项清单测试要求空目录出现在检出里，但 git 不保存空目录 | `7edb69d` |
| stagea-tools（第一轮） | verity 设备测试要用 EROFS，Builder VM 的内核没有，挂载和通读失败；检查 5（root hash 不对时应该挂不上）本来就挂不上 EROFS，所以误报通过。另外伪造 verity 头时 `printf \| dd` 从管道读不全，`conv=sync` 补 0，"verity header data_blocks" 一项偶发失败（25/26，见 `270e992` 的提交说明） | 改到设备虚拟机里跑（`922a15c`）；`dd` 加 `iflag=fullblock`，检查 5 也一并加上（`270e992`） |
| stagea-qemu（第一轮，26/27） | T22 要在安装中途断电，HVF 下快慢不定，断电点有时落在安装结束之后 | 在安装流程里放一个固定的停顿点，看到标记 1 秒后再断电（`922a15c`） |
| displaytest ×6、sim-full ×4（第一轮） | 用到阶段 B 的显示工具 `psl-vst-ap`，它只能经 Docker 构建，`psl build system` 也没有这一步，所以干净树里根本没有它 | 新增 `stageb-display-tools` 构建步骤，在 Builder VM 里编译（`874619e`） |
| 构建尝试 ×3（第一次完整构建之前，`212028`、`212116`、`214728`） | 各记了 1 行 `docker info`：QEMU 的 `configure` 没有指定容器命令时会探测 docker / podman，用来做交叉编译测试的容器。后两次 vivian-qemu 因此被判"回退到 Docker" | 构建时加 `--disable-containers`（`66825e7`）和 `--container-command=no`（`8ea4a9c`）；之后所有构建都是 0 次 |
| compositor（中间一轮，nopatch 73/4） | Wayland 客户端报告 presented 之后，客体脚本固定等 3 秒就请宿主截屏。负载高时这一帧还没翻上屏，截到全黑。第一轮同一场景 77/0（复跑没有跑 compositor）；window 场景以前也这样失败过一次（[合成器文档 09](../../compositor/docs/09-builder-vm-backend.md)） | 改成 `shotwait`，宿主每 4 秒截一次，直到画面不再全黑。四个色块都不是黑色，所以判据不变（`47c0b10`） |
| sim-fast、sim-replay、sim-full ×4（中间一轮，结果通过，但退出不干净） | 每一步结束时都记了"客体没有按时关机"，是启动器超时后结束 QEMU。原因有两个。第一，`launch.py` 的 `Qmp.close()` 只关了 socket，没关 `makefile()` 产生的文件对象，连接其实一直开着；QEMU 同一时间只服务一个 QMP 客户端，stop() 新开的连接拿不到欢迎行，15 秒后超时，关机请求根本没发出去。第二，完整模式的阶段 B 内核没有 `KEYBOARD_GPIO`，virt 机器的电源键（PL061 GPIO 加 gpio-keys）到不了客体，请求发出去也没人理 | `Qmp.close()` 同时关掉文件对象，加单元测试，不修复时测试能复现 15 秒超时（`0d29016`）。emu 和 emu-hmd 内核打开 `INPUT_KEYBOARD`、`KEYBOARD_GPIO`，和原厂 GKI 一致，同时关掉 `KEYBOARD_ATKBD`，免得它把 `SERIO` 带出来；config 只多了这两项（`3536be1`）。之后完整模式约 2 秒就正常关机。每个完整模式步骤在只有 `0d29016` 的补跑（`161800`）里约 104 秒，那时关机请求已经送到客体，但客体不响应，启动器等满 60 秒；中间一轮本身约 60 秒，当时 QMP 超时 15 秒后关机请求没发出去，启动器直接结束 QEMU。两项都修好后约 47 秒；快速模式还要约 36 秒，见下一行 |
| sim-fast、sim-replay（最终一轮，正常关机但要约 36 秒） | 快速模式用 GKI 内核，USB 调试 gadget 绑在 dummy_hcd 上，但主机一端没有 ACM 驱动，没人读 ttyGS0，写进去的输出永远排不出去。开发镜像在 ttyGS0 上自动登录 root，这个 bash 卡在 TCSADRAIN（`set_termios`）里。关机时它的会话先等满 20 秒停止超时，被 SIGKILL 之后，关串口时 u_serial 还要等 15 秒排空超时 | 快速模式的内核命令行加 `systemd.mask=serial-getty@ttyGS0.service`，镜像不改。快速模式和回放都在关机请求后约 2 秒退出（`5eb6f98`） |
| sim-full-bypass（最终一轮，结果通过，但少一个数字） | "输入到合成帧"的客体延迟记成了 None。宿主经 Vivian 设备先看到了变化的第 278 帧，而这一帧的帧号标记要经过 journald、`journalctl -f`、grep 和 9p 才写进 `marks.txt`，当时还没到。这一项只是测量值，判据看的是画面有没有变，所以仍判通过 | 看到画面变化后，最多再等 5 秒让这一帧的标记到达再算（`211a814`）。补跑时这个数字正常 |
| sim-replay（M5.9 之后的快速回归，1/8 次失败） | 结束时偏航差 14.4 度。快速模式自测最后按 R 回起点，检查只看头部位置；前面抓浏览器把头转了 14.4 度，但位置一直在起点，所以检查在 R 生效前就判过了，录制保存的最终状态还是 -14.4 度，回放时 R 生效、回到 0 度。之前 7 次都恰好在 R 生效后才保存 | 检查同时等偏航角回到 0（`launch.py`，和抓浏览器之前那次复位一样）。之后快速模式自测和回放连跑 3 轮都通过，录制的最终偏航都是 0 |

修复过程中顺带处理了：

- **`--collect` 和 vfetch 浪费空间。** 取回构建结果时用的是 APFS 克隆，`out/jobs/` 里的原件一直留着，删掉取回的副本也腾不出空间。改成在同一个卷上直接移动（`0fc72e1`）。
- **shellcheck 新增发现清零**，让 GitHub CI 重新变绿（`270e992`、`679e4db`）。其中修掉了 `b10k-build.sh` 和 `b11-hmd-build.sh` 里 `docker ps | grep -qx` 判断的一个真实缺陷。

## 5. 还没覆盖的

- **已在最终一轮补上的两项。** 第一，DPU 的参考解码器对照前两轮都没有跑：干净树里没有构建这个解码器，记录里只有一行"参考解码器没有跑"，不算通过也不算跳过，第一版报告漏写了。现在解码器在 Builder VM 里静态构建，成为系统构建的 `stageb-dfs-decoder` 一步。displaytest 把对照单列成 `refdec`，没跑算跳过，对不上算失败。中间一轮和最终一轮两条 DPU 路径都通过。第二，前两轮的代码不完全相同，现在 22 步都在 `3536be1` 上一次跑过。之后的 `211a814`、`5eb6f98` 只改了启动器的测量和快速模式的内核命令行，补跑了用到启动器的模拟器 6 步。
- **开发镜像在真机上可能也有关机慢的问题。** 快速模式里的原因（第 4 节）是 ttyGS0 的另一端没人读。真机接着电脑、电脑上又没有程序打开这个 ACM 串口时，情况可能一样，开发镜像关机会多等约 35 秒。这里只修了模拟器，没有改镜像，也没有真机可以验证。发布镜像不在 ttyGS0 上自动登录，但 getty 本身也要写登录提示，是否受影响也没有验证。
- **本机装着 Docker。** 只靠 PATH 替身禁用，没有在卸载了 Docker 的机器上验证。
- **两条不在 M5.9 范围里、原来只走 Docker 的路径（12-14 补上）。** `psl sdk build --relock` 和 monado/pico-swan 的独立驱动测试原来只能用 Docker，现在都在 Builder VM 里跑：relock 在 SDK 底座上运行，结果和入库的锁相同；`psl monado test` 在 SDK 根里运行同一批脚本，测试数和断言数与 Docker 相同。`psl test all` 加了一步 `monado-pico`；没有 Monado 工作树（要联网克隆）时这一步记为跳过。见 [sdk/README.md](../../devtools/sdk/README.md) 和 [pico-swan README](../../monado/pico-swan/README.md)。
- **几个可选的本地工具（12-14 补上）。** monado-service 冒烟、M4 的 `simulator/tests/run.sh` 和 `run-qemu.sh`、provision 的 `lp-crosscheck.sh`、`qemu-e2e.sh`、`run-all.sh` 默认改在 Builder VM 和宿主 QEMU 里跑，各跑过一次，Docker 调用 0 次；`run-vivian.sh` 等三个退役，指向 `psl simtest --backend vivian-qemu`。`psl test all` 的 `monado-pico` 一步现在也起 sim 源的 monado-service（SDK 根里有 lavapipe）。仍只走 Docker 的是 `lib/pico-copro/difftest`。（同一天又把其余直接调用 Docker 的地方处理完。仍只走 Docker 的是 difftest 和 hybris 的包、原厂镜像生成，它们要用到 WORK 之外的原厂数据。阶段 B 的旧 Docker 脚本要设 `PSL_STAGEB_RUNNER=docker` 才运行。分类见 [CI 文档](../ci.md)的“本地还调用 Docker 的地方”。）用时和结果见 [ROADMAP](../../ROADMAP.md) M5.8 和各自的 README。
- **回归只跑 CPU 软件渲染。** M5.10 的 Venus 路线（Apple GPU）已经能用 `--gpu venus` 跑空间桌面和 displaytest（[gpu-m510-results.md](gpu-m510-results.md)），但还不是默认后端，`psl test all` 不跑它。当时它的内核变体也不在 `psl build system` 里：`3536be1` 改了阶段 B 的内核配置之后，要手动重编、导出 Venus 内核，三条 `--gpu venus` 才重新通过（见 M5.10 结果的复核一段）。12-14 起这两个内核变体和 Venus 版 QEMU 已进 `psl build system`（`venus-kernel-emu`、`venus-kernel-hmd`、`venus-qemu`），输入变了才重编，见 [gpu-venus.md](gpu-venus.md) 8.7。GPU 成为默认后端之前，要按策略文档再跑一次含 GPU 的全量对照。

## 6. 资源和性能

宿主资源（取自最终一轮 `3536be1` 的 `summary.md`）：

| 步骤 | QEMU 内存峰值（MB） | 子进程 CPU（秒） |
|---|---|---|
| stagea-assets | 7802 | 5 |
| stagea-verify | 7585 | 6 |
| compositor | 2562 | 14962 |
| desktop | 3492 | 8846 |
| displaytest-mr | 2351 | 208 |
| sim-full-mr | 3100 | 142 |

最终一轮里最大的单步内存是 stagea-assets 的 7.8 GB。中间一轮 compositor 到过 4.4 GB，前两轮到过 8.5 GB。16 GB 的 Mac 能顺序跑完。最终一轮全量回归用时 14868 秒（约 4.1 小时），其中 compositor 和 desktop 占一半以上。

下面的模拟器数字取自 `5eb6f98` 上的补跑（`20261213-211922-test-all`）。每个数字都只采一次样，括号里是中间一轮、最终一轮、`211a814` 补跑和这次共 4 次运行的范围，用来看波动有多大。

**快速模式**（`sim-fast`，6 vCPU / 6144 MB，画面 1280×720，回归里不开窗口）：

- 启动到空间桌面就绪 20.6 秒（20.5–21.4）。
- psl-spaced 每秒提交 71.6 帧，Monado 实际合成 12.0 帧/秒（3552×3840 链路帧，软件渲染）。4 次运行几乎一样。
- 输入桥应用鼠标位移到桌面帧拿到新位姿 0.014 秒（客体时钟，0.002–0.015）。这一项取决于位移落在桌面帧循环的哪个位置，所以波动大。
- 按住 W 1.01 秒走了 1.21 米，约 1.2 米/秒。

**完整模式**（sim-full，6 vCPU，HVF，无窗口）：

| 链路 | 启动到桌面（秒） | Monado 合成（帧/秒） | 左右眼输出（对/秒） | 20 秒内丢帧 | 输入到合成帧（客体，秒） | 宿主注入到看见（秒） |
|---|---|---|---|---|---|---|
| Bypass（72 Hz） | 15.2（13.1–15.2） | 10.64 | 10.64 | 0 / 213 | 0.096（0.034–0.101） | 0.234（0.213–0.254） |
| DPU（90 Hz） | 15.2（14.8–15.6） | 8.70 | 8.75 | 0 / 175 | 0.106（0.074–0.159） | 0.280（0.239–0.318） |
| MR（72 Hz） | 17.1（14.5–17.1） | 4.24 | 4.25 | 0 / 84 | 0.202（0.158–0.255） | 0.513（0.485–0.568） |

合成和输出帧率 4 次运行之间相差不到 3%，4 次都没有丢帧。Bypass 的客体延迟在最终一轮里没有测到（第 4 节），范围取另外 3 次。"20 秒内丢帧"的分母是这 20 秒里 Monado 合成的帧数，丢帧是其中没送到面板的。

[M4 的 Mac 实测](../../simulator/interactive/README.md) 里，完整 DPU 模式每秒合成约 0.84 帧、输出约 0.79 对。这次是 8.7 帧/秒。两次的测法和那之后的代码改动都不同，这里不做归因，也不算这次验收的优化成果。M5.11 已在同一台 Mac 上用固定的录制、vCPU 和内存测了基线和优化后的数字，见 [m511-results.md](m511-results.md)。
