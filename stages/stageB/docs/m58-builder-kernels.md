# M5.8：`emu` / `emu-hmd` 内核在 Builder VM 里构建（不用 Docker）

`scripts/b10k-build.sh`（`emu`，见 [b10-emu-kernel.md](b10-emu-kernel.md)）和 `scripts/b11-hmd-build.sh`（`emu-hmd`，见
[b11-frame-interface.md](b11-frame-interface.md) §7）默认在 **Builder VM** 里构建（Mac 上原生 QEMU 里的 Arch Linux ARM 构建机，
[`devtools/docs/builder-vm.md`](../../../devtools/docs/builder-vm.md)）。`PSL_BUILD_BACKEND=docker` 仍走原来的 Docker 路径，一行没变。
路径相对 `S = WORK/stageb-qemu`。2026-12-12。

2026-12-15 补：日常不用单独跑这两个脚本。`tools/workspace.py psl build system` 里的 `stageb-kernel-emu`、`stageb-kernel-hmd` 两步就是调用它们，整次构建只开一次 Builder VM（`f743ef6`）。2026-12-14 起，Venus 路线的 QEMU 和两个客体内核变体（`venus-qemu`、`venus-kernel-emu`、`venus-kernel-hmd`）也是构建系统里的增量步骤（`ef26513`），只在 macOS 上、并且建好了 Venus 宿主后端时才跑，否则跳过并写原因，见 [Venus 记录](../../../docs/simulator/gpu-venus.md)。

## 用法

```bash
python3 tools/workspace.py run stageb-qemu/scripts/b10k-build.sh all        # emu：restore prepare（宿主）+ kernel drivers modtree verify（虚拟机）
python3 tools/workspace.py run stageb-qemu/scripts/b11-hmd-build.sh all     # emu-hmd：prepare（宿主）+ src kernel drivers modtree verify（虚拟机）
INSTALL=0 python3 tools/workspace.py run stageb-qemu/scripts/b10k-build.sh all   # 结果只放 out/builder/emu/，不替换导出目录
python3 tools/workspace.py run stageb-qemu/scripts/b10k-build.sh install         # 之后再把 out/builder/emu/ 装到原处
```

单步（`kernel`、`drivers`、`modtree`、`verify`、`config`、b11 的 `src`）也可以：每一步是一个虚拟机作业，虚拟机里的工作树
留在缓存盘上，前一步的结果下一步能用。`PSL_BUILDER_DIR` 选虚拟机实例（默认 `WORK/builder`），虚拟机没开时作业自动开机、做完关机。

## 怎么做的

| 文件 | 作用 |
|---|---|
| [`scripts/builder-host.sh`](../scripts/builder-host.sh) | 宿主一侧：`builder_job` 经 `psl builder job --start --collect out/builder/<变体>` 运行下面的作业，`builder_install` 把结果复制到 Docker 路径写的位置：`out/<b10k|b11>/kernel/<变体>/`、`out/<b10k|b11>/drivers/{mainline-<变体>,mainline/<变体>}/`、`out/export/<变体>/`、`logs/` |
| [`scripts/builder-job.sh`](../scripts/builder-job.sh) | 虚拟机里：① 在缓存盘上维护一份可写的阶段 B 工作树（`/var/cache/psl/build/stageb/tree`；`env.sh`、`scripts/`、`qemu/MODEL_VERSION` 和 `out/` 下的输入从 WORK 同步）；② 用 `stageA/builder/vrun.sh` 在新的挂载命名空间里摆好 Docker 的挂载点：`/stageb` = 工作树、`/kbuild` = `/var/cache/psl/build/stageb/kbuild`（相当于 docker 卷 `psl-stageb-kbuild`）、`/kcache` = `stageA/cache/kernel`（只读）；③ 原样运行 `b10k-build.sh` / `b11-hmd-build.sh` 的这一步，`PSL_IN_BUILDER=1`；④ 结果拷到 `$PSL_OUT` |
| [`scripts/builder-env.sh`](../scripts/builder-env.sh) | `PSL_IN_BUILDER=1` 时代替 `env.sh`（经 `PSL_ENV_SH` 也传给恢复出来的 `kernel/`、`drivers/` 脚本）：变量相同，`drun` 直接运行命令（挂载点已经在了，宿主路径 = 容器路径），`docker volume/ps/rm` 是空操作 |
| `scripts/b10k-build.sh` 的 `prepare` | `build-ext-module.sh` 的 `LLVM=-19`、`llvm-nm-19` 改成取环境变量 `LLVM_SUFFIX`（默认仍是 `-19`，Docker 路径不变）。虚拟机传 `LLVM_SUFFIX=-23`，`builder-job.sh` 在一个 shim 目录里把 `clang-23`、`ld.lld-23`、`llvm-*-23` 链到 Arch 的 clang/LLVM 23.1.7 |

工具链：clang/LLD 23.1.7（Arch Linux ARM，Builder VM 的 `packages.lock`），kmod 34、sparse 0.6.5（驱动构建 `W=1 C=1`）。
内核源码签名照旧用 WKD 取 Greg Kroah-Hartman 的密钥核对（虚拟机能联网）。

## 和 Docker 产物的对照

参照物：迁移前 Docker 构建的 `out/export/emu`、`out/export/emu-hmd`、`out/b10k|b11/kernel/…`（复制在 `WORK/m58-ref/docker/stageb/`）。
复现：`INSTALL=0` 构建一次，`python3 stages/stageA/builder/compare-trees.py <Docker 的目录> out/builder/<变体>/export/<变体> --config`。

| 项 | 结果 |
|---|---|
| 配置 | 418 条断言（`stageb.fragment`、`config.expect`、`emu.fragment`、`hmd.fragment`）全部生效；7 个 `=m` 与 Docker 相同，`=y` 1191 个（Docker 1190，多的就是下面的 `LD_CAN_USE_KEEP_IN_OVERLAY`）。`.config` 只差 6 个工具链探测出来的符号：`CC_VERSION_TEXT`（`Debian clang version 19.1.7 (3+b1)` → `clang version 23.1.7`）、`CLANG_VERSION`、`AS_VERSION`、`LLD_VERSION`（190107 → 230107）、`PAHOLE_VERSION`（130 → 132）、`LD_CAN_USE_KEEP_IN_OVERLAY`（新的 lld 才有，arm64 不用） |
| 导出目录（每个变体 44 个文件，清单相同） | **18 个逐字节相同**：`kernelrelease`、`modules.list`、`modules-b8.list`、`modules-hdma.list`、`modules.dep`/`.alias`/`.symbols`/`.softdep`/`.weakdep`/`.devname`/`.order`/`.builtin`/`.builtin.modinfo` 和对应的 `.bin` 索引——模块之间的依赖、别名、导出符号、加载次序都没变 |
| Image、21 个 `.ko`、`System.map`、`config-*` | 不同：编译器不同（clang 19 → 23），不可能逐字节相同。Image 22 731 264 → 22 665 728 字节 |
| `Module.symvers` | 导出的 9606 个符号一样，其中 401 个的 modversions CRC 不同（CRC 依赖编译器对类型的处理）。所以 Docker 编的驱动不能装进虚拟机编的内核，反之亦然；`drivers` 每次都跟着内核一起重编，`check-crc.py` 14/14 通过 |
| 驱动的 KMI 检查（`KMI_STRICT=1`） | 每个模块的“未定义符号 / 不能被原厂 GKI 上的未签名模块导入”与 Docker 的日志逐行相同，只有一处：`psl_liteipc.ko` 少了一个对 `memmove` 的引用（66 对 67；clang 23 把它内联了）。`psl_virtio_rpmsg_bus.ko` 照旧只有 `rpmsg_ns_register_device(protected)` 一个（它本来就按 `KMI_STRICT=0` 构建） |
| 驱动构建日志 | `W=1 C=1 WERROR=1`：每个模块 0 行 warning/error |
| `EXPORT-INFO.txt` | 只差 `built_utc`、`image_sha256`、`exported_utc`；`emu-hmd` 的 `export_id` 跟着内容变，`model_build_id` 是现在的模型（`m56-live-2026-12-12T21:47:36Z`；Docker 那份导出时记的是更早的 `m4repl-…`）。`verify` 重新推导的 `export_id`、`model_build_id` 都是 OK |
| `emu-hmd` 补丁 | 同一个补丁（patch set `eff929750f76b044`），硬链接副本里打补丁、只解开被改的 3 个文件的硬链接，原始树没被改；`psl_hmd` / `psl_non_desktop` 参数在 Image 里 |
| `emu` 导出没被 `emu-hmd` 动过 | `verify` 的检查：`non-OK lines: 0` |

## 验证

替换前，Docker 的导出目录备份在 `WORK/m58-ref/docker/stageb/{emu,emu-hmd,b10k,b11}`（APFS 克隆）。新内核装到
`out/export/` 以后：

| 测试 | 内核 | 结果 |
|---|---|---|
| `launch.py smoke --mode full --link bypass` | `6.12.58-stageb-emu` | **PASS**，8 项全过：启动到空间桌面 14.7 秒（HVF），Vivian 驱动栈（`/dev/lq`、`/dev/literpc_ctrl0`），开屏，AP 帧进模型、左右眼有输出，帧号连续、0 帧没送到，输入经 virtio-serial 进模型，面板随头动变化，预览切换 |
| `launch.py smoke --mode full --link mr` | `6.12.58-stageb-emu-hmd` | **PASS**，8 项全过，启动 16.3 秒 |

## 实测耗时（2026-12-12，Apple M4，Builder VM 4 CPU / 4096 MB）

| 步骤 | Builder VM | Docker（`build-info.txt` 的记录） |
|---|---|---|
| emu 内核（`make -j4 Image modules`，从零） | 226–268 秒 | 414 秒（`-j3`，clang 19） |
| emu 驱动（14 个模块，`W=1 C=1`） | 31 秒 | — |
| `b10k-build.sh all`（作业：kernel drivers modtree verify） | 289 秒，整条命令 4 分 59 秒 | — |
| `b11-hmd-build.sh all`（作业：src kernel drivers modtree verify） | 330 秒，整条命令 5 分 39 秒 | — |

## 限制

- 虚拟机里 `/kbuild` 不是只读挂载（Docker 里外部模块构建时内核树是 `:ro`，用来证明剪过的对象树够用）：`builder-env.sh` 的 `drun` 不另开挂载命名空间。剪树之后的 `extmod-check` 照样通过。
- 工作树和构建树留在虚拟机的缓存盘上（约 1.8 GiB），重建虚拟机（`psl builder rebuild`）会删掉，下次从源码包重新解开。
