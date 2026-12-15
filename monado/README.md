# monado

[Monado](https://monado.freedesktop.org/) OpenXR Runtime 集成：合成、追踪、设备接口。

> 原来的计划：阶段 5 开始使用。
> 现状（2026-12-15）：已经在用，只在模拟环境里验证过，没有真机。

- [pico-swan/](pico-swan/README.md)：Monado v25.1.0 的 `pico_swan` 驱动（头显、手柄、手势、眼动），只在模拟数据上验证过。
- 带显示输出、DFS 和 MR 补丁的包配方在 [compositor/pkgs/monado-pico](../compositor/pkgs/monado-pico/)（说明见 [compositor/docs/devtools-handoff.md](../compositor/docs/devtools-handoff.md)），devtools 的基础仓库用同样的补丁。
- M1–M5 的模拟器验证都经过它，见 [ROADMAP](../ROADMAP.md)。
