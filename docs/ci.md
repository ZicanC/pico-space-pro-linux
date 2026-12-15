# CI（GitHub Actions）

`.github/workflows/` 下的工作流只跑**不需要原厂固件、不需要本地缓存**的检查。每个工作流的实际步骤都放在 `.github/scripts/` 的脚本里，CI 和本地复现执行的是同一个脚本，都在仓库根目录运行。

仓库是私有的，Actions 分钟数有限，所以：

- 除了卫生检查，每个工作流都只在自己相关的路径变动时触发（`paths`）；
- 同一分支上新的运行会取消旧的（`concurrency`）；
- Docker 镜像层用 GitHub Actions 缓存（buildx `type=gha`），QEMU 源码包用 `actions/cache`；
- 重的 job（Stage B 设备模型）只在手动触发时运行；
- 所有工作流都可以在 Actions 页面手动运行（`workflow_dispatch`）。手动触发要求工作流文件已经在默认分支上。

其他约定：第三方 action 固定到完整提交 SHA，shellcheck 和 actionlint 的镜像固定到 digest；`permissions` 只有 `contents: read`；不用任何 secret；`actions/checkout` 不保留凭据。

## Runner

| 标签 | 用途 | 说明 |
|---|---|---|
| `ubuntu-24.04-arm` | Monado、Stage A、Stage B、pico-copro 的 arm64 部分 | （下面的计价是仓库还私有时记的）2026-01 起私有仓库可以用 arm64 标准 runner：2 核，计入套餐的免费分钟数，按分钟计价比 x64 便宜（arm64 2 核 $0.005/分钟，x64 2 核 $0.006/分钟）。目标设备是 aarch64，原生跑不用 QEMU 仿真 |
| `ubuntu-24.04` | 卫生检查、devtools、pico-copro 的 x86_64 部分 | 和架构无关的检查 |

如果账户里 arm64 runner 不可用，把 `runs-on` 改成 `ubuntu-24.04`：pico-copro、Stage B 主机测试照常；Monado 会走非 aarch64 的分支（QTimer 那组测试被 `#if defined(__aarch64__)` 跳过）；Stage A 的产物是 x86_64，不再和记录的哈希比较。

## 工作流

| 工作流 | 触发 | 做什么 | 约耗时 |
|---|---|---|---|
| `hygiene.yml` | 每次 push | 见下一节 | 1 分钟 |
| `pico-copro.yml` | `lib/pico-copro/**` | arm64 gcc、arm64 clang、arm64 gcc + ASan/UBSan、x86_64 gcc 四种组合：`-Werror` 编译 `all` 和 `libpicocopro.so`，`make check`（232 项） | 每项 < 1 分钟 |
| `devtools.yml` | `devtools/**` | Python 3.9 和 3.14 跑 `python -m unittest discover -s tests/unit`（原记 312 项；2026-12-15 discover 出 1276 项）；3.14 上加 `-W error::DeprecationWarning`。`TMPDIR` 挂在开了 reflink 的 XFS 回环盘上（见下文） | 1 分钟 |
| `monado.yml` | `monado/pico-swan/**`、`lib/pico-copro/{src,include}/**` | 浅克隆 Monado `v25.1.0` 并核对提交号 `3b450e37…`，`apply-patch.sh`；用 `monado/pico-swan/docker/Dockerfile` 的镜像跑 `build.sh`（cmake + ninja + ctest 23 项）、`run-tests.sh`（两种配置）、`run-sim.sh`（copro-sim 隐藏测试 + sim 源冒烟）、`run-service.sh`（合成源冒烟） | 首次约 15 分钟，镜像缓存命中后约 8 分钟（估计） |
| `stagea.yml` | `stages/stageA/initramfs/**`、`stages/stageA/logs/initramfs-build.log` | 在 `debian:bookworm` 里跑 `initramfs/in-container/build.sh`（不挂原厂 ramdisk）：静态 `psl-tool`（`-Werror`）及其 SHA-256 自检、busybox ash 单元测试（15 项）、钩子语法和静态链接守卫、组装 cpio；产物的 SHA-256 和 `logs/initramfs-build.log` 记录的比较，不同时给警告 | 2 分钟 |
| `stageb.yml` → `host-tests` | `stages/stageB/{qemu,difftest,docker}/**`、`env.sh` | tnorm/tdiff 自测（113 项）、`compare.sh` 合成用例（9 项）、SERVICES 主机单测（163 项，ASan + UBSan，`debian:trixie`） | 2 分钟 |
| `stageb.yml` → `qemu-model` | **只手动**，勾选 `qemu` | 构建工具镜像 `psl-stageb-base:1`、QEMU 11.1.4 + `vivian-ep`（SHA-256 和 OpenPGP 签名校验），跑 `qemu/test/run-all.sh`：21 个 qtest（清单见脚本里的 `tests=`，原记 10 个）+ svc-unit + tools 自测；核对 overlay 树哈希和 `qemu/MODEL_VERSION` 一致（二进制哈希不同只给警告，它取决于工具镜像里的编译器版本）。日志作为 artifact 保留 7 天 | 20–30 分钟（估计） |

### 卫生检查（`hygiene.yml`）

都由 `.github/scripts/hygiene.py` 完成（只用 Python 标准库）：

| 检查 | 规则 |
|---|---|
| `files` | 已跟踪文件里不能有固件、镜像、编译产物、压缩包（按扩展名，如 `.img .bin .ko .so .apk .elf .zip .dtb .cpio .lz4`，和按文件头魔数，如 ELF、Android boot / sparse 镜像、OTA payload、zip、gzip、xz、zstd、lz4、cpio）；不能有 NUL 字节（`.log` 允许极少量，串口日志里会混进个别 NUL）；单个文件不超过 2 MiB；不能有私钥（PEM / OpenSSH / PGP）和常见的令牌格式（AWS、GitHub、GitLab、Slack、`sk-…`、Google API key）；不能有署名行（合著者尾注、AI 工具生成的署名） |
| `commits HEAD` | 全部提交信息里不能有署名行（2026-12-15 main 上共 132 个提交，全看一遍仍然很便宜） |
| `links` | Markdown 里的相对链接（含图片和引用式链接，跳过代码块和行内代码）指向的文件或目录必须存在；已知失效的放在 `md-links-baseline.txt`（目前为空） |
| `shellcheck` | `*.sh`、`*.bash` 和带 sh/bash shebang 的文件，用固定版本 shellcheck 0.12.0、`-S warning`，按（文件, 规则）计数和 `shellcheck-baseline.txt` 比较，只有超出基线的才失败。现有 100 条、168 个 warning 进了基线，不要求改现有脚本 |
| actionlint | 检查 `.github/workflows/*.yml` |

修好了基线里的问题后运行 `hygiene.py shellcheck --update` 收紧基线；有意提交一个大文件或特殊文件时，在 `hygiene.py` 的 `ALLOW_PATHS` 里加一条并写明原因。

## 本地复现

在仓库根目录执行。Docker 相关的步骤在 Apple Silicon 上就是原生 arm64，和 CI 的 arm64 runner 一致。产物和日志写到 `.ci-build/`（已在 `.gitignore`）。

```bash
# 卫生检查
python3 .github/scripts/hygiene.py files
python3 .github/scripts/hygiene.py commits HEAD
python3 .github/scripts/hygiene.py links
python3 .github/scripts/hygiene.py shellcheck  # 要 shellcheck 0.12.0（Homebrew 的就是），或
# SHELLCHECK="docker run --rm -v $PWD:/mnt:ro -w /mnt --entrypoint shellcheck koalaman/shellcheck:v0.12.0"
actionlint                                   # Homebrew；或 docker run --rm -v "$PWD:/repo:ro" -w /repo rhysd/actionlint:1.7.12

# pico-copro
make -C lib/pico-copro CFLAGS="-O2 -g -Werror" all libpicocopro.so check

# devtools（macOS 的 APFS 本身支持零拷贝克隆，不用另挂盘）
(cd devtools && python3 -W error::DeprecationWarning -m unittest discover -s tests/unit)

# Monado pico_swan（会在 monado/pico-swan/monado 放一份 Monado 克隆，已在 .gitignore）
.github/scripts/monado-ci.sh image
.github/scripts/monado-ci.sh patch
.github/scripts/monado-ci.sh build
.github/scripts/monado-ci.sh tests
.github/scripts/monado-ci.sh sim
.github/scripts/monado-ci.sh service
# 本地不用 Docker 时：在 Builder VM 的 SDK 根里跑同一批脚本（Monado 克隆在 work/monado-pico/monado，见 monado/pico-swan/README.md）。
# --all 含 build、tests、sim、service 四步对应的脚本（sim 源和合成源的 monado-service 冒烟，SDK 根里有 lavapipe），另加 asan、copro
tools/workspace.py psl monado test --all

# Stage A initramfs
.github/scripts/stagea-ci.sh initramfs

# Stage B
.github/scripts/stageb-ci.sh tools
.github/scripts/stageb-ci.sh svc-unit
.github/scripts/stageb-ci.sh qemu            # 用独立的 docker 卷 psl-stageb-qemu-ci，不动 psl-stageb-qemu
# stageb-ci.sh 设 PSL_STAGEB_RUNNER=docker：阶段 B 的 env.sh 只在明确选了 Docker 时才让 docker / drun 运行（见下面“本地还调用 Docker 的地方”）
# 本地不用 Docker 的对应：python3 stages/stageB/qemu/build-qemu-macos.py；python3 stages/stageB/qemu/test/run-native.py <日志前缀>
```

整份工作流也可以用 [act](https://github.com/nektos/act) 跑，例如：

```bash
act push -W .github/workflows/stagea.yml --container-architecture linux/arm64 \
  -P ubuntu-24.04=catthehacker/ubuntu:act-24.04 -P ubuntu-24.04-arm=catthehacker/ubuntu:act-24.04 --bind
```

`--bind` 让工作区按原路径挂进 act 容器，脚本里的 `docker run -v "$PWD:…"` 才能挂到同一个目录。devtools 要再加 `--container-options --privileged`（挂 XFS 回环盘）。matrix 工作流用 `--matrix name:…` 一项一项跑，否则几项共用一个目录会互相干扰。

## 不在 CI 里的部分

| 部分 | 原因 |
|---|---|
| Stage A rootfs（`build-rootfs.sh`、`verify-rootfs.sh`） | 按锁重建要用锁定时保存的同步数据库 `stageA/cache/rootfs-lock-db/{core,extra,alarm}.db`，它们只在本地缓存里，不在仓库，干净检出走到“校验锁定的同步数据库”就会失败；ALARM 镜像站也不保留旧版本的包。要进 CI，得把这三个数据库（和锁定的包，或一个能长期取到它们的地方）放到 CI 能拿到的位置 |
| Stage A `psl-tool-test.sh`、QEMU 启动场景 | 依赖 rootfs 镜像和测试内核（测试内核按原厂配置编译，场景里有原厂 ramdisk） |
| Stage B P0、run-a / run-b / run-c、P3 比较、`selftest-p3ab.sh`、`selftest-mutations.py` | 需要原厂 GKI 内核、原厂模块和 `out/p3/` 下的运行结果，都不在仓库里 |
| `lib/pico-copro/difftest` | 需要解包后的 SpaceOS 用户空间（原厂 `literpc.so` / `lite_queue.so`）。本地也仍只走 Docker，原因见它的 README |
| devtools `psl selftest` | 需要已经构建好的 Stage A 产物和 SDK（默认是 Builder VM 里的 SDK 根，Docker 镜像只是后端之一） |

## 本地还调用 Docker 的地方（2026-12-14）

本地默认的路径（`psl build system`、`psl test all`、`psl sdk build [--relock]`、`psl monado test`、`psl install`）都不用 Docker。
2026-12-14 把树里（`.github/` 之外）剩下的每一处 `docker` 调用都过了一遍，按 `devtools/psl/regress.py` 的办法禁用 Docker
（PATH 最前面放一个只记录、返回失败的 `docker` 替身，`DOCKER_HOST` 指向不存在的套接字）逐个跑过，Docker 调用 0 次。分四类：

| 类 | 是什么 | 现在 |
|---|---|---|
| 改成不用 Docker（c） | `psl install` 没给 var/home/meta 镜像时生成空白 ext4（默认宿主的 e2fsprogs 1.47.4，不行时 Builder VM；`PSL_PROVISION_MKFS=docker` 才用容器）；`devtools/base/tests/` 的容器测试和 `psl image build --from-repo`（Builder VM）；`local/pkgs/tests/run-runtime-check.py`、`pkgs/tests/build-semantics.sh`（Builder VM）；compositor、desktop 的 `rootfs/relock.sh`（Builder VM）；`stages/hybris/qemu/run-qemu-test.sh`（Builder VM 打 initramfs，宿主 QEMU）；`stages/stageB/stock/dts/make-virt-dtb.sh -P`（原生构建的固定版本 QEMU） | 默认不用 Docker；原来的容器路径用 `PSL_BUILD_BACKEND=docker`、`PSL_HYBRIS_RUNNER=docker`、`PSL_STAGEB_RUNNER=docker` 还能选 |
| 旧脚本，默认拦下（b） | 阶段 B 按 Docker 卷和 `psl-stageb-base` 容器做的研究和旧脚本：`run-all.sh`、`qemu/build-qemu.sh`、`qemu/run-qemu.sh`、`qemu/test/run-all.sh` 和直接运行的 `qtest-*.py`、`stock/` 下的 DT、启动、ACK 模块研究，以及别的 `drun` 调用方；`simulator/tests/qemu/` 退役的三个 Vivian 脚本 | 默认只打印不用 Docker 的对应（`build-qemu-macos.py`、`run-native.py`、`psl build system`、`psl simtest --backend vivian-qemu`），退出码 2；`PSL_STAGEB_RUNNER=docker`（或 `PSL_BUILD_BACKEND=docker`）、`PSL_SIM_RUNNER=docker` 时照旧运行。只有一部分有原生的对应（QEMU 构建、设备模型 qtest、tools 自测、内核和驱动构建、带模型的设备）；没有的：原厂内核和 ACK 模块的研究、SERVICES 主机单测 `svc-unit`（ASan + UBSan，`stageb-ci.sh svc-unit` 也是容器），以及只经 `drun` 的其他旧构建和测试（`userspace/` 下除 `dfs/` 以外的构建、`initramfs/` 的构建和测试、`qemu/test/` 的 smoke、mechanism 测试、P3 载荷构建） |
| 测的就是 Docker（a） | `devtools/sdk/tests/` 的 `api-test.py`、`uidmap-test.py`、`hygiene-test.py`、`base-export-test.py`（Docker 版 SDK 镜像）；`stages/stageB/docker/` 的三个脚本（`psl emu --runner docker` 用的 QEMU 镜像）；`stages/stageB/scripts/clean.sh docker`；`monado/pico-swan/docker/run.sh`（CI 的构建镜像入口）；psl 各命令的 Docker 后端（`PSL_BUILD_BACKEND=docker`、`PSL_EMU_RUNNER=docker`） | 保留，标明是 Docker 后端，不算“本地要 Docker” |
| 仍只走 Docker | `lib/pico-copro/difftest/difftest.sh`（要约 14 GB 用户自己解包的原厂分区，Builder VM 看不到，见它的 README）；`stages/hybris/` 的包构建和原厂镜像生成（`pkg/build-packages.sh`、`qemu/build-stock-images.sh`、`run-all.sh` 里的检查：原厂文件树在 WORK 之外的 `/Volumes/psl-casefs`，Builder VM 只共享 WORK；产物已经由阶段 A 按 sha256 锁定，换环境重建要先证明逐字节相同）；`stages/stageA/initramfs/test/stock-dryrun.sh`、`probe-mkinitcpio.sh`（要原厂文件，只在本地用，不在 `run-all.sh` 里，见[阶段 A 的 README](../stages/stageA/README.md) §14.5；2026-12-15 补记） | 一次性的核对和很少重建的产物，不在默认构建和回归里 |

CI 仍用 Docker 后端：各工作流照旧，`stageb-ci.sh` 设 `PSL_STAGEB_RUNNER=docker`。

## devtools 的临时目录

`psl emu` 给 Stage A rootfs 做快照只用零拷贝克隆，`tests/unit/test_emu.py` 里有测试默认临时目录支持它：在 macOS（APFS）上成立，在 Linux 常见的 ext4 上不成立（`test_base_snapshot_refusals_leave_nothing` 会失败，`test_base_snapshot` 被跳过）。CI 不改测试，而是把 `TMPDIR` 放到 `mkfs.xfs -m reflink=1` 的回环盘上，这样两个测试都真正执行。
