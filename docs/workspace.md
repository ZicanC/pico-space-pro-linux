# 工作区与仓库的对应关系

开发在本地 work 目录（`~/Documents/GitHub/pico-space-linux-work.nosync`，不进 iCloud）里进行。各阶段的工作成果用 [`tools/sync-work.sh`](../tools/sync-work.sh) 同步进仓库，脚本可以重复运行（先 `--dry-run` 看会改什么）。

> **本仓库必须保持私有。** `research/reverse-engineering/` 和各阶段文档里有对原厂二进制的逆向分析（函数地址、结构布局、常量），`stages/stageA/kernel-test/` 里有原厂内核配置文本。仓库要公开时，必须先改写 git 历史把这些内容移除，只改当前文件是不够的。

## 对应关系

| work 目录 | 仓库位置 | 内容 |
|---|---|---|
| `re/` | `research/reverse-engineering/` | 逆向笔记（`*-notes.md`）、分析脚本、函数地址表和交叉引用表 |
| `pico-copro/` | `lib/pico-copro/` | Linux 侧 LiteRPC / LiteQueue / 传感器兼容库，含与原厂库的差分测试 |
| `monado-pico/` | `monado/pico-swan/` | Monado `pico_swan` 驱动（补丁形式）、copro-sim、Docker 构建与测试 |
| `stageA/` | `stages/stageA/` | Arch Linux ARM rootfs、initramfs 与 `psl-tool`、QEMU 测试、验证日志 |
| `kernel/` | 分支 `later/stage-b-c` 的 `stages/kernel/` | 自编同版本内核的摸底（阶段 C）。不在 main 上 |
| `hybris/` | `stages/hybris/` | libhybris 和 Android 容器：三个软件包、bionic 兼容垫片、挂载和容器脚本、QEMU 测试 |
| `stageb-qemu/` | `stages/stageB/` | 在 QEMU 里模拟 Vivian，原厂内核加原厂 copro 驱动在它上面运行。自写驱动和三配置对比在分支 `later/stage-b-c` |
| `devtools/` | `devtools/` | `psl` 开发工具：SDK、虚拟设备、部署调试、打包、模板（进行中） |

每个目录的 README 是入口。脚本仍然按 work 目录的路径编写（`env.sh` 等）；在仓库里直接运行，需要先把 `WORK`、`PSL_WORK` 之类的变量指过去，或者以后统一改成相对仓库根的路径。

## 不入库的内容

| 类别 | 例子 | 怎么重新得到 |
|---|---|---|
| 原厂固件与提取物 | OTA 包、分区镜像、`casefs.sparseimage`、`6.3.1-b19307/` | 校验值见 [manifests/](../manifests/)，提取方法见 [analysis/](../analysis/README.md) |
| 原厂二进制及其派生物 | `.so`、`.ko`、拆分出的 `.debug`、APK 里的库、`llvm-objdump` 生成的反汇编（`.s`） | 用 `research/reverse-engineering/` 里的脚本，从提取物重新生成 |
| 构建产物与缓存 | rootfs 镜像、initramfs、测试内核、pacman 缓存、bootstrap tarball | 各阶段 README 的“怎么跑” |
| 上游项目原样拷贝 | Monado 源码树、AOSP `avb` / `mkbootimg` | Monado 用 `monado/pico-swan/apply-patch.sh` 按固定提交获取；AOSP 工具取自 AOSP 上游 |
| 密钥 | 测试用的一次性 ssh 密钥 | 测试脚本运行时生成 |

`devtools/.gitignore` 忽略了 `logs/`；同步后用 `git add -f devtools/logs` 把验证日志一并提交。
