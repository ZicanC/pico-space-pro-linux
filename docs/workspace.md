# 本地工作区

日常只打开 `~/Documents/GitHub/pico-space-linux.nosync`。在这里编辑、审查、提交代码。所有示例都从仓库根执行。

| 同级目录 | 用途 |
|---|---|
| `pico-space-linux.nosync/` | 主仓库。原有源码路径不变 |
| `pico-space-linux-data.nosync/` | 私有数据。含 firmware、extracted、casefs.sparseimage、AOSP tools、official 和 legacy/kernel |
| `pico-space-linux-build.nosync/work/` | 构建副本（WORK）：Builder VM、原生 QEMU 和可选的 Docker 后端都用它；各组件的 out、cache、logs 及本地运行状态 |
| `pico-space-linux-ci.nosync/` | 独立 Git 工作树，保留 ci-actions 分支 |
| `pico-space-linux-work.nosync` | 指向 build 下的 work，兼容旧脚本和已挂载镜像。不要在此编辑 |
| `pico-space-linux`、`pico-space-linux-ci` | 原有主仓库和 CI 快捷路径 |

`/Volumes/psl-casefs/6.3.1-b19307/vivian_rootfs/` 是已挂载的 Vivian 原厂根文件系统。其镜像在 data 中。挂载期间不要删除或替换镜像。

## 常用命令

```bash
tools/workspace.py check
tools/workspace.py prepare
tools/workspace.py psl doctor
tools/workspace.py run stageb-qemu/run-all.sh --list
tools/workspace.py psl selftest
```

- `check` 比较源码和构建副本，发现差异返回非零。`prepare` 只更新构建副本。`run` 和 `psl` 运行前自动准备，进入旧脚本时分别保留模块布局和调用者的当前路径。
- `run` 使用下表右列路径，工作目录为 build 下的 work。传给 `psl` 的相对路径从调用目录解析。开发工具文档里的 `bin/psl …` 可替换成 `tools/workspace.py psl …`，同时按当前目录调整样例路径。
- `run stageb-qemu/run-all.sh` 是阶段 B 的旧 Docker 流程：`--list` 照常列出，真正运行要 `PSL_STAGEB_RUNNER=docker`，否则只打印不用 Docker 的对应（见 [CI 文档](ci.md)“本地还调用 Docker 的地方”）。日常的构建和回归用 `tools/workspace.py psl build system` 和 `tools/workspace.py psl test all`。
- 首次准备只提供源文件。编译环境、上游 Monado、固件、挂载卷和阶段 A 产物仍按各模块说明准备。新增检出可用 `PSL_BUILD_DIR` 指定独立构建根，非默认根不自动连接私有输入。

| 唯一编辑位置 | build 下 work 中的运行路径 |
|---|---|
| research/reverse-engineering | re |
| lib/pico-copro | pico-copro |
| monado/pico-swan | monado-pico |
| stages/stageA | stageA |
| stages/stageB | stageb-qemu |
| stages/hybris | hybris |
| compositor | compositor |
| devtools | devtools |
| desktop | desktop |
| simulator | simulator |

归档的驱动和内核研究保留在 `later/stage-b-c`。本机 data/legacy/kernel 保留迁移前的内核工作副本。不要从其他分支运行旧的反向同步脚本。

## 更新与保护

Docker 会单独挂载整个模块，Builder VM 把整个构建副本经 9p 只读共享进虚拟机（见 [Builder VM](../devtools/docs/builder-vm.md)），跨挂载点的源码链接在这两处都可能失效。因此保留自动生成的实体副本。工具依据 Git 跟踪文件和未忽略的新文件生成清单，排除模块顶层的 logs、out、cache 及 build-psl。历史验证日志保留在 Git。本地新增测试日志需审查、脱敏后再选择性入库。

构建根的 `.sources.json` 保存来源及摘要。工具只移除上次生成、源码已移除且摘要未变的文件。遇到独立修改时，先比较两侧，把需要的改动合入主仓库，再将冲突副本移至备份位置重试。运行构建时避免同时切分支或更新同一副本。主线的 `tools/sync-work.sh` 已停用。

**不要整目录删除 build。** 旧工作区包含本地逆向产物、打过补丁的上游 Monado、开发密钥、日志和模拟器状态。先核对独有文件，再按模块清理可再生的 out/cache。data、build、固件、密钥、设备标识和个体标定资料均不入库。仓库历史包含私有逆向记录，公开前须审查历史，见 [SECURITY.md](../SECURITY.md)。

## 本机迁移回退

本次移动在同一文件系统内完成。data/layout.json 记录旧名称、数据路径和迁移时的文件编号。需要恢复旧目录布局时先结束相关构建并安全卸载镜像，备份后在 data 目录运行 `python3 restore-layout.py --check`。确认无冲突后用 `python3 restore-layout.py --restore` 还原路径。它不重置 Git、不恢复旧同步脚本，也不撤销之后的文件编辑。回退后直接使用旧 work 路径，暂停使用新构建入口。
