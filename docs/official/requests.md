# 官方合作申请

通过 PICO 开发者支持（[developer.picoxr.com](https://developer.picoxr.com/)）及技术合作渠道，提交项目简介、已完成的研究和明确的技术需求。

| 优先级 | 申请事项 | 状态 |
|---|---|---|
| P0 | 官方支持的自定义内核启动方式、恢复工具、适配当前版本的内核源码 | 未提交 |
| P1 | Device Tree、内核配置、编译工具链、工程固件、GPU / XR 接口文档 | 未提交 |
| P2 | 工程设备、传感器与显示接口、合法使用或再分发专有组件的授权 | 未提交 |
| P3 | 与技术工程师交流、长期社区合作机制 | 未提交 |

## GPL 源码请求

Linux 内核、U-Boot、busybox 以 GPLv2 发布。设备发售后，可以依据 GPL 向 PICO 请求对应版本的源码，这条路不依赖合作关系。

固件分析确认了以下 GPL 组件（SpaceOS 6.3.1，构建 `20261204022939`）：

| 处理器 | 组件 | 版本 / 说明 |
|---|---|---|
| 高通 canoe | Linux 内核 | `6.12.58-android16`（GKI） |
| 高通 canoe | vendor 内核模块 | 尤其是 `copro_*`（约 20 个）、`vivid`、`vivid_fw_mgr`、`lsfpga`、`hmd_pm`、`bytegpu`、`bd_*`、`byted_*` |
| 高通 canoe | 设备树 | `Pico. swan-*` 板级 dtbo |
| Vivian | Linux 内核 | `5.10.162-00594-gf1f19d1bffa`，含 `drivers/soc/bytedance/vivian_*` |
| Vivian | U-Boot | `uboot` 分区 |
| Vivian | busybox 及其他 GPL 用户空间 | 内置 initramfs |

其中 `copro_*` 模块的源码最关键：它定义了高通和 Vivian 之间的通信方式，是让 Linux 拿到追踪和显示能力的入口。

## 往来记录

| 日期 | 渠道 | 内容 | 结果 |
|---|---|---|---|
| | | | |
