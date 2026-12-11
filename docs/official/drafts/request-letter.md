# 给 PICO 的请求信（草稿）

> 使用前把【】里的内容换成你自己的信息。
> 建议渠道：PICO 开发者平台的技术支持 / 联系入口（developer.picoxr.com），以及 PICO 客服（说明是 GPL 源码请求，请转交开源合规或法务团队）。
> 两件事可以分开发：第一部分（GPL 源码）是法定义务，不依赖合作意愿；第二部分是合作请求，可以选择性发送。

---

## 中文版

**主题：PICO Space Pro（SpaceOS 6.3.1）GPL 源码请求及开发者技术合作咨询**

您好，

我是 PICO Space Pro 的用户【姓名 / 昵称】，正在做一个面向开发者的独立社区项目：研究如何在这台设备上运行标准 Linux 系统，为后续开发者提供一个基础层。项目目前是私有的研究仓库，与 PICO 官方无关，我们也不会对外声称获得了官方支持。

### 一、GPL 源码请求

设备随附的固件中包含以 GPL-2.0 许可发布的软件。根据 GPL-2.0 第 3 条，请提供以下组件与我设备上固件版本对应的完整源代码（包括编译所需的配置文件和脚本）：

固件版本：SpaceOS 6.3.1，构建指纹
`Pico/swan/swan:16/BQ2A.260122.002-BP2A.250705.008/20261204022939:user/release-keys`

1. 主处理器 Linux 内核 `6.12.58-android16`，包括所有 vendor 内核模块，尤其是：
   - `copro_*` 系列（copro_pcie、copro_pm、copro_hdma、copro_liteipc、copro_virtio、copro_literpc、copro_litequeue、copro_sensor、copro_boot 等）
   - `vivid`、`vivid_fw_mgr`、`lsfpga`、`hmd_pm`
   - 以及其他声明 GPL 许可的模块
   - 对应的设备树源文件（`swan` 板级）
2. 协处理器（Vivian）上运行的 Linux 内核 `5.10.162-00594-gf1f19d1bffa`
3. 协处理器使用的 U-Boot
4. 协处理器 initramfs 中的 GPL 用户空间组件（如 busybox）

如提供源码需要收取合理的复制和寄送费用，请告知金额和方式。如果源码已在某处公开，请告诉我获取地址即可。

### 二、开发者技术合作（可选）

如果 PICO 愿意支持这类社区开发，我们希望了解以下内容是否有可能提供：

1. 官方支持的引导加载程序解锁方式，以及变砖后的恢复工具
2. 主处理器与协处理器之间 copro 通信协议的开发文档
3. 与技术人员交流的渠道

我们承诺：不公开发布原厂固件、密钥或专有代码；研究以只读为主，不提供任何绕过安全机制的工具；任何对外发布的内容都不会使用 PICO 的商标或暗示官方背书。

感谢您的时间，期待回复。

【姓名】
【联系方式】
【设备序列号（如对方要求核实购买）】

---

## English version

**Subject: GPL source code request for PICO Space Pro (SpaceOS 6.3.1) and developer cooperation inquiry**

Hello,

I am a PICO Space Pro owner, 【name】, working on an independent community project that studies how to run a standard Linux system on this device as a base layer for other developers. The project is a private research repository, is not affiliated with PICO, and will not claim official support.

**1. GPL source code request**

The firmware shipped with my device contains software licensed under GPL-2.0. Under Section 3 of GPL-2.0, I request the complete corresponding source code, including build configuration and scripts, for the following components of firmware

SpaceOS 6.3.1, build fingerprint
`Pico/swan/swan:16/BQ2A.260122.002-BP2A.250705.008/20261204022939:user/release-keys`

1. The main SoC Linux kernel `6.12.58-android16` and all vendor kernel modules, in particular the `copro_*` modules (copro_pcie, copro_pm, copro_hdma, copro_liteipc, copro_virtio, copro_literpc, copro_litequeue, copro_sensor, copro_boot, …), `vivid`, `vivid_fw_mgr`, `lsfpga`, `hmd_pm`, any other GPL-licensed modules, and the `swan` device tree sources.
2. The co-processor (Vivian) Linux kernel `5.10.162-00594-gf1f19d1bffa`.
3. The co-processor U-Boot.
4. GPL user-space components in the co-processor initramfs (e.g. busybox).

If there is a reasonable charge for providing the source, please let me know. If the source is already published, a link is enough.

**2. Developer cooperation (optional)**

If PICO is open to supporting this kind of community development, we would like to know whether any of the following could be made available: an officially supported bootloader unlock method and recovery tools; developer documentation for the copro protocol between the main SoC and the co-processor; a contact for technical discussion.

We will not publish stock firmware, keys or proprietary code, will not release tools that bypass security mechanisms, and will not use PICO trademarks or imply endorsement.

Thank you for your time.

【name】
【contact】
