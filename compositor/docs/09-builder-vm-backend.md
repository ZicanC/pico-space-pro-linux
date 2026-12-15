# Builder VM 后端（M5.8）：不用 Docker 构建和回归

（2026-12-12。Apple M4，10 核，16 GB，macOS 26.5.1，QEMU 11.1.4；Builder VM 4 CPU、4096 MB。同一台机器上同时有别的会话
在跑虚拟机，耗时只作参考。）

## 怎么用

`env.sh` 里的 `PSL_BUILD_BACKEND` 选后端，默认 **builder**；`PSL_BUILD_BACKEND=docker` 走原来的容器路径。两条路径跑
同一份 in-container 脚本、同样的挂载点，判据和产物位置不变。

| 步骤 | builder（默认） | docker |
|---|---|---|
| 软件包 `pkgs/build-pkgs.sh` | Builder VM 里 SDK 根上的一次性 chroot（`psl builder sdk-run --root`），跑 `pkgs/in-container/build.sh` | `psl-sdk` 容器 |
| rootfs `rootfs/build-rootfs.sh` | 同上，`--root --privileged`（loop 设备经 `/dev` 可用），跑 `rootfs/in-container/mkrootfs.sh`；`/out` 是“只写”挂载，结束后结果并回 `out/rootfs` | `psl-alarm-host` 特权容器 |
| QEMU 场景 `tests/run-qemu.sh` | Mac 上直接运行 Homebrew 的 `qemu-system-aarch64`（仍是 **TCG**，`-cpu max`）和 `tests/in-container/orchestrate.py`、`checks.py` | `psl-compositor-tools` 容器里的 QEMU 10 |
| 检查器自测 | 宿主的 python3（只用标准库） | 同上，容器里 |
| DFS 编码器对 AP 侧样本 | Builder VM 的一次性 chroot（aarch64 Linux 的 gcc） | 容器 |
| 测试内核 | 写作时不在本文范围（另一项迁移）；现在默认也在 Builder VM 里编（`kernel/builder-job.sh`，虚拟机自己的 GCC），见 `kernel/README.md`（`354eca2`） | 容器 |

```bash
python3 tools/workspace.py run compositor/run-all.sh          # 默认 builder
PSL_BUILD_BACKEND=docker python3 tools/workspace.py run compositor/run-all.sh
QEMU_ACCEL=hvf tests/run-qemu.sh window                     # 只用来试速度；判据按 TCG 定
```

Mac 上原生跑 QEMU 时，9p 只能共享一个目录（容器里是 `guest/` 只读 + `results/` 两个挂载）：`run-qemu.sh` 把 `guest/`
复制进 `out/qemu-share/<场景>/`，跑完把 `results/` 移到 `out/results/<场景>/`。QMP 套接字放在 `/tmp/psl-comp-<pid>.sock`
（macOS 的 UNIX 套接字路径上限 104 字节）。`orchestrate.py` 新加 `--qmp`、`--accel`，环境变量 `PSL_QEMU` 可换 QEMU。

SDK 根、`psl builder sdk-run` 的细节见 `devtools/sdk/README.md` 的“Builder VM 后端”和 `devtools/docs/builder-vm.md`。

## 对照结果

### 软件包：逐字节相同

`pkgs/build-pkgs.sh --force` 在 Builder VM 里构建的三个包和 Docker 构建的（`out/repo/SHA256SUMS`）sha256 相同：

| 包 | sha256 |
|---|---|
| monado-pico-25.1.0-21-aarch64.pkg.tar.zst | `c6d991bb69308dee…` |
| psl-compositor-0.1.0-5-aarch64.pkg.tar.zst | `4d71115944436284…` |
| psl-compositor-tests-0.1.0-8-aarch64.pkg.tar.zst | `764071b7a90b9b38…` |

原因：SDK 根的包集合和 `psl-sdk` 镜像逐包相同（305 个包，`/opt/psl-sdk/manifest.txt` 一字不差），构建目录、打包者、
`SOURCE_DATE_EPOCH` 都由 `build.sh` 固定，所以连 `.BUILDINFO`（记录构建环境的包集合）都一样。

### rootfs：装了什么相同，文件内容只差安装时间

这个镜像本来就不是逐位可复现的（在挂载的 ext4 上安装，见 `rootfs/build-rootfs.sh` 的说明）。对照用同一份输入、
两个后端各构建一次（Docker 一次是 22:28 用 `PSL_BUILD_BACKEND=docker` 重建的；`out/rootfs` 里原来那份 Docker 镜像
构建于 12:50，当时基础仓库的 `psl-copro-sim` 还是 0.1.0-4，所以它和现在的输入不同，不拿来比）：

- `packages.manifest`、`packages.added`：相同（262 个包，新增 6 个）。
- `psl builder compare-image <Docker 的> <Builder VM 的>`（两个镜像只读挂载，逐条比较类型、权限、属主、大小、软链接、
  sha256、文件 capability）：51178 个条目，**51163 个完全相同**，没有只在一边的条目。
  - 6 个文件内容不同：本次安装的 6 个包的 pacman 本地数据库 `usr/lib/psl/pacman/local/<包>/desc`。逐行比较只有
    `%INSTALLDATE%` 一行不同（安装时刻）。
  - 9 个文件只有 mtime 不同：`etc/ld.so.cache`（ldconfig 钩子重写）、`etc/machine-id` 和 `var/lib/dbus/machine-id`
    （清空后重写）、6 个包的 pacman `files` 数据库。
- 复现：

  ```bash
  python3 tools/workspace.py run compositor/rootfs/build-rootfs.sh --force                      # builder
  cp -c work/compositor/out/rootfs/psl-compositor-rootfs-aarch64.ext4 /tmp/a.ext4             # 留一份（APFS 克隆）
  PSL_BUILD_BACKEND=docker python3 tools/workspace.py run compositor/rootfs/build-rootfs.sh --force
  python3 tools/workspace.py psl builder compare-image /tmp/a.ext4 work/compositor/out/rootfs/psl-compositor-rootfs-aarch64.ext4
  /opt/homebrew/opt/e2fsprogs/sbin/debugfs -R "cat /usr/lib/psl/pacman/local/monado-pico-25.1.0-21/desc" <镜像>
  ```

  （`/tmp/a.ext4` 要在 WORK 外时 `compare-image` 会先复制进虚拟机的作业目录；放在 WORK 里更快。）

### QEMU 回归：判据不变，全部通过

用 Builder VM 构建的 rootfs、Mac 上原生的 QEMU 11.1.4（TCG）：

| 场景 | 结果 | 原生 QEMU | Docker（QEMU 10，上一次 run-all） |
|---|---|---|---|
| window | PASS 90/0 | 146 s | 136 s |
| lease | PASS 83/0 | 142 s | 129 s |
| nodisplay | PASS 20/0 | 80 s | 92 s |
| nopatch | PASS 77/0 | 127 s | 131 s |
| 检查器自测 | PASS 61/0 | 229 s（宿主 python 3.14） | 175 s |
| DFS 编码器对 AP 侧样本 | PASS 16/0 | 9 s（含虚拟机开关机） | 0 s |

通过的检查项数和 Docker 的完全相同。其余场景（mark、dfs、mr、mrq、swapchain）走同一个脚本，没有逐个重跑。

window 在 TCG 下一共跑了 3 次：两次 PASS 90/0，一次 FAIL 86/4。失败的那次 `wl-bypass` 的截屏全黑：客体脚本
`tests/guest/run.sh` 在 Wayland 客户端报告 presented 之后固定 `sleep 3` 就截屏，机器负载高时（同时有别的会话的 QEMU，负载 7–9）
合成器还没把 3552x3840 的一帧翻上屏。紧接着重跑 PASS。这是客体脚本固定等待时间的老问题，和后端无关；没有改它（判据和等待
逻辑保持原样），改成“截到非黑为止”（同 `shotwait`）是后续可做的事。

2026-12-13 补记：M5.9 的最终全量回归（`a520b66`）里 nopatch 的 `wl-nopatch` 也这样截到全黑（FAIL 73/4，上一轮同一场景
PASS 77/0）。已改：`wl_client` 走 QEMU 截屏时用 `shotwait <名字> 120`，宿主每 4 秒截一次，直到画面不再全黑。四个色块都
不是黑色，所以只改截屏时机，判据不变。grim 路径是合成器自己截图，不受影响，没改。

## 耗时

| 步骤 | builder | docker |
|---|---|---|
| SDK 根（第一次；之后已有就跳过） | 263 s（其中经 9p 读 4 GiB 的 stageA ext4、复制、再核对约 4 分钟；底座按 sha256 缓存后约 20 s） | `psl sdk build` |
| 软件包（3 个，`--force`） | 33 s（含虚拟机开关机约 8 s） | 22 s |
| rootfs（`--force`） | 109 s | 20 s |

rootfs 慢在 `mkrootfs.sh` 经 9p 读两遍 4 GiB 的稀疏基础镜像（核对 sha256、`cp --sparse`）：9p 把空洞当零读过去。

## 限制

- QEMU 场景默认 TCG：判据（截屏像素、帧号）是按 TCG 下的软件渲染定的。HVF 能用：`QEMU_ACCEL=hvf tests/run-qemu.sh window`
  PASS 90/0，83 s（TCG 146 s）；只试了这一个场景，没有拿它做验收。
- rootfs 的 9p 读取是现在最慢的一步；要快可以先把基础镜像复制到虚拟机的缓存盘（按 sha256 缓存），没有做。
- 测试内核的迁移不在这里，见 `kernel/README.md`（`354eca2`）。
