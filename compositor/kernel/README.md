# 合成器测试内核

主线 6.12.58 + 阶段 A 的 `gki-like.fragment` + `compositor.fragment` + `patches/`（virtio-gpu 的头显输出测试补丁），
只编 `Image`。交互式模拟器快速模式（`simulator/interactive/launch.py`）和合成器的 QEMU 测试用它（`out/kernel/Image`）。

```bash
python3 tools/workspace.py run compositor/kernel/build-kernel.sh    # 产物：out/kernel/{Image,config,kernelrelease,config-diff-vs-stageA.txt,SHA256SUMS}
```

## Builder VM 后端（M5.8，2026-12-12）

默认（`PSL_BUILD_BACKEND=builder`）在 Builder VM 里编（[`devtools/docs/builder-vm.md`](../../devtools/docs/builder-vm.md)）：
`build-kernel.sh` 经 `psl builder job --start --collect compositor/out/kernel` 运行 [`builder-job.sh`](builder-job.sh)，
它用 `stageA/builder/vrun.sh` 摆好和 Docker 一样的挂载点（`/src /stagea /tar /stageaout /build /out`，每次一个新的挂载命名空间），
原样运行 `in-container-build.sh`。工具链是虚拟机自己的（Arch Linux ARM 的 GCC 16.1.1、binutils 2.46），构建树在虚拟机缓存盘
`/var/cache/psl/build/compositor-kbuild`（相当于 docker 卷 `psl-compositor-kbuild`）。`PSL_BUILD_BACKEND=docker` 仍用
`psl-compositor-tools` 容器。`PSL_BUILDER_DIR` 选虚拟机实例；虚拟机没开时自动开机、做完关机。多出一个 `out/kernel/toolchain.txt`。

### 和 Docker 产物的对照

复现：两种后端各编一次，`python3 stages/stageA/builder/compare-trees.py <Docker 的 out/kernel> <Builder VM 的 out/kernel> --config`。

| 文件 | 结果 | 原因 |
|---|---|---|
| `kernelrelease` | 相同（`6.12.58`） | |
| `config` | 只差 11 个工具链探测出来的符号：`CC_VERSION_TEXT`（`gcc (Debian 14.2.0-19) 14.2.0` → `gcc (GCC) 16.1.1 20260430`）、`GCC_VERSION`、`AS_VERSION`、`LD_VERSION`、`PAHOLE_VERSION`（0 → 132）、`CC_HAS_COUNTED_BY`、`GCC_PLUGINS` 及其子项（都是 n）、`RANDSTRUCT_*`（n）。`in-container-build.sh` 断言的选项全部照样成立 | Docker 镜像是 Debian trixie 的 GCC 14.2 / binutils 2.44，虚拟机是 GCC 16.1.1 / binutils 2.46 |
| `Image` | 不同（25 092 608 → 25 219 584 字节） | 编译器不同，不可能逐字节相同 |
| `config-diff-vs-stageA.txt` | 117 行，是 Docker 版 132 行的子集：少掉的 15 行全是工具链符号 | Docker 里阶段 A 内核（GCC 12）和合成器内核（GCC 14）编译器不同，差异里混着工具链符号；现在两个内核都用虚拟机的 GCC 16，只剩真正的配置差异 |

### 验证

- `tools/workspace.py run simulator/interactive/launch.py smoke`（快速模式，用 `out/kernel/Image`）：**PASS**，15 项检查全过，
  启动到空间桌面就绪 20.4 秒（2026-12-12）。
- 实测耗时（Apple M4，Builder VM 4 CPU / 4096 MB，从零构建）：作业 302 秒，整条命令 5 分 11 秒。Docker 记录是约 15–25 分钟（`-j3`）。
