# kernel

**现状（2026-12-15）：** 占位目录，目前没有内容。

- 阶段 A 用原厂 GKI 6.12.58 内核和原厂模块，不改内核二进制。
- 模拟环境用的主线 6.12.58 `emu` 内核变体和驱动由 `stages/stageB/scripts/b10k-build.sh` 从分支 `later/stage-b-c` 的源码构建（见 [B10 模拟内核](../stages/stageB/docs/b10-emu-kernel.md)）。
- 阶段 C 的自编内核摸底归档在分支 `later/stage-b-c` 的 `stages/kernel/`。

路线见 [ROADMAP](../ROADMAP.md) 的阶段 A 和阶段 C。不从零编写内核。

原来的写法（已过时，用的是旧的阶段和路线编号）：内核配置与补丁，阶段 3 开始使用；先复用原厂内核（路线 B），再评估主线支持（路线 C）。
