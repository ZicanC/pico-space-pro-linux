# rootfs

**现状（2026-12-15）：** 占位目录，目前没有内容。用户空间已定为 Arch Linux ARM：

- 阶段 A 的 rootfs 和 initramfs（可复现构建，QEMU 里 17 个启动场景通过）：[stages/stageA/](../stages/stageA/README.md)
- 合成器和空间桌面的 rootfs：[compositor/rootfs/](../compositor/rootfs/)、[desktop/rootfs/](../desktop/rootfs/)
- 基础层软件包仓库和镜像构建：[devtools/base/](../devtools/base/README.md)

原来的计划（已过时，用的是旧的阶段编号）：RootFS 构建（候选：Buildroot、Debian ARM64、Holo Core；架构待核实）。阶段 3 开始使用。第一个目标：最小 RootFS 在 QEMU 中启动到 Shell。
