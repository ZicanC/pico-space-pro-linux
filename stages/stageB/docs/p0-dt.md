# P0：仿真用设备树——原厂 copro 节点提取与 QEMU virt DTB

范围：从原厂 AP 设备树（base DTB + 板级 DTBO）提取所有与协处理器（Vivian）有关的节点，对照模块实际读取的属性，
做成一份能挂在 QEMU `virt` 机器上的 DTB（`out/dts/virt-copro.dtb`），并给出 PCI 端点（`vivian-ep`）DT 节点的挂法。
标记：【确认】= 跑过或有直接证据（给出日志）；【推断】= 依据静态分析或惯例推出，未实测。

文件（全部在 `stageb-qemu/` 下）：

| 文件 | 作用 |
|---|---|
| `stock/dts/extract-stock.sh` | fdtoverlay 合并 base+DTBO，调用 `dtx.py` 提取 copro 节点；`--all-swan` 同时比较其他 swan 板型/SoC 变体 |
| `stock/dts/dtx.py`、`fdtlib.py` | 纯 stdlib 的 DTB 解析与提取（overlay 的 `__fixups__`/`__local_fixups__` 给出精确 phandle 位置） |
| `stock/dts/modof.py` | 扫描 .ko：每个 `of_*`/gpiod/pinctrl/icc 查找调用及其字符串参数（属性名、con_id、状态名） |
| `stock/dts/copro-nodes.dtsi` | 适配 virt 的原厂 copro 节点（每处偏差有 `VIRT:` 注释） |
| `stock/dts/virt-prelude.py` | 给 QEMU 生成的 virt 树打标签（`virt_pcie`、`virt_gpio`…）并导出 RAM 范围等宏 |
| `stock/dts/make-virt-dtb.sh` | dump virt 机器 DTB → 追加 prelude + copro-nodes.dtsi → 编译 |
| `stock/dts/check-virt-vs-stock.py` | 机械列出 virt DTB 与原厂节点的全部差异 |
| `stock/dts/dtdiff.py`、`dtx-compare.py` | DTB 结构化 diff；变体间 copro 节点集比较 |
| `stock/dts/test/run-all.sh` | 重跑本文全部步骤并写日志（`logs/p0-dt-summary.log` 汇总） |
| `stock/dts/test/qemu-dtb-override-test.sh` | 实验：QEMU 对用户 `-dtb` 改写了什么 |
| `stock/dts/test/boot-test.sh` | 启动测试（stock / stagea / stageb 内核 × 三种拓扑 × Debian QEMU / 固定版本 QEMU） |
| `out/dts/stock/vb009-dtbo074/` | 提取结果：`stock-copro-excerpt.dts`（完整摘录）、`stock-copro-props.md`、`stock-copro-refs.md`、`stock-copro.json` |
| `out/dts/virt-copro.dtb`（+`.args`、`.qemu`、`.build/`） | 交付的 DTB（固定版本 QEMU 11.1.4 dump，PSL_PCI_TOPO=0） |
| `out/dts/virt-copro-qemu10.dtb` | 同一输入、用 Debian QEMU 10.0.13 dump 的版本 |

## 0. 结论

1. 适用组合：base `vendor_boot_009.dtb`（Canoe v2）+ overlay `dtbo_074.dtb`（"Pico. swan-pvt"，board-id `<0x0b 0x0b>`）。
   copro 节点集在 Canoe/CanoeP 各 SoC 变体（vendor_boot 007/008/009/010/015/016）之间**完全相同**；swan 板型中
   dvt/dvt-pega/dvt2/rsv1/rsv2 与 pvt 相同，evb/evb-b/evt/pega/pega-haps/p1-* 只在 GPIO 分配上不同。【确认】`logs/p0-dt-stock-extract.log`
2. 传输栈需要的 DT 很小：`bytedance,copro-platform`（copro_pcie）、5 个 `bytedance,copro-ipc` + 1 个 `bytedance,lite-ipc`
   （copro_liteipc）、`bytedance,copro-virtio`（copro_virtio，只读 `label`）、`bytedance,copro-lite_queue`（不读属性）、
   `bytedance,copro-pm`、`hmd_power_manager`，外加 PCI 端点自己的节点（`memory-region`）。模块实际读取的属性名由
   `modof.py` 从重定位直接取得。【确认】`logs/p0-dt-modof.log`
3. 原厂的 PCI 端点节点带 `qcom,iommu-group`（指向 `qcom,iommu-dma = "fastmap"`）。在没有 IOMMU 的仿真里这会让 copro_pcie
   在 PCI probe 中走到 `iommu_set_fault_handler(NULL)` → `BUG_ON` → panic（`p0-dep-copro_pcie.md` §4）。
   `copro-nodes.dtsi` 默认**去掉**该属性（`-D PSL_STOCK_IOMMU_GROUP` 可恢复）。
4. QEMU virt 拿到用户 `-dtb` 时只改：所有 `memory` 节点（删掉重建）、`/psci`（重建）、`/chosen` 的 `bootargs`
   （有 `-append` 时）和 `linux,initrd-start/end`（有 `-initrd` 时），以及在每次复位时重新填充已存在的 `rng-seed`；
   其余（cpus、GIC、PCIe 主桥、平台设备、用户加的节点、被删的机器节点）原样保留。Debian 10.0.13 与固定版本 11.1.4 行为一致。【确认】
   `logs/p0-dt-qemu-override.log`、`logs/p0-dt-qemu-override-pinned.log`
5. 端点节点配方（推荐，PSL_PCI_TOPO=0）：QEMU `-device vivian-ep,bus=pcie.0,addr=0x2`（BDF 0000:00:02.0），DT 在 virt 主桥
   节点下放 `pcie_0x400@2,0 { reg = <0x1000 0 0 0 0>; memory-region = <&copro_rsvd_mem>, …; }`。原厂内核实测：
   该 PCI 设备拿到这个 of_node，节点有 `memory-region`、无 `qcom,iommu-group`。【确认】`logs/p0-dt-boot-stock-topo0-pinned-vivian.log`
6. 启动测试：原厂 GKI Image + `virt-copro` DTB，`/sys/firmware/devicetree/base` 有全部 copro 节点，37 个启用节点全部生成
   platform 设备、2 个 disabled 节点没有，原厂 `hmd_pm`/`copro_pm` 绑定成功，无 oops。详见 §7。

## 1. 输入与板型选择

- base DTB 来自 vendor_boot（21 个，`/fw/dt/blobs/vendor_boot_000…020.dtb`），按 `qcom,msm-id` 区分 SoC：
  007/008 Canoe Alt. Thermal（v2/v1）、009 Canoe v2（`<0x294 0x20000>`）、010 Canoe v1、011–016 CanoeP 各变体，
  其余是 Alor/Chora/Whale 平台。【确认】`dt/dts/vendor_boot_0*.dts` 的 `model`/`qcom,msm-id`
- 板级 DTBO 来自 dtbo 分区（77 个）；swan 的是 `dtbo_064…076`，`qcom,board-id = <0x0b subtype>`，
  每个都列出 Canoe/CanoeP 全部 8 个 msm-id：064 swan-dvt（0x08）、065 dvt-pega（0x09）、066 dvt2（0x0a）、067 evb-b（0x02）、
  068 evb（0x01）、069 evt（0x05）、070 pega-haps（0x06）、071 pega（0x07）、072 p1-gy（0x03）、073 p1-sl（0x04）、
  **074 swan-pvt（0x0b）**、075 rsv1（0x0c）、076 rsv2（0x0d）。【确认】
- 选 074：量产机应为 PVT 板【推断】；佐证是合并后 `/chosen/copro_bootargs = "dev_w cdt=0xB"`——dtbo_074 里有 8 个写
  `/chosen` 的片段（cdt=0x1…0xB），按顺序应用后最后一个生效，值与 board subtype 0x0b 一致（同法合并：dtbo_064 → cdt=0x8、dtbo_067 → cdt=0x2，
  都等于各自的 subtype，即 CDT 编号 = 板型 subtype）。【确认 fdtoverlay 合并结果（`fdtget`）；"bootloader 也按顺序应用"为推断】
- SoC 变体选 009（Canoe v2）。真机是 Canoe 还是 CanoeP、v1 还是 v2 无从得知，但 copro 节点集在 007/008/009/010/015/016 与
  dtbo_074 的组合里逐属性相同，所以选择不影响结果。【确认】`logs/p0-dt-stock-extract.log` 末段
- swan 板型差异（相对 074，只列 copro 相关）：064/065/066/075/076 完全相同；067/068（evb 系）与 069–073 的差别是
  `hmd_power_manager` 的 `hmd_key-gpio`（tlmm 48 而非 PMH0110I gpio13）与 pinctrl 状态、`copro_reset` 的 GPIO/pinctrl
  （evb 系用 PMH0110F gpio14 等）、`copro_boot` 无 `copmic_i2c_switch_io`、`byted_usb_c` 若干电源属性。【确认】同上日志
- 合并方法：`fdtoverlay -i vendor_boot_009.dtb -o merged.dtb dtbo_074.dtb`，所有 phandle 都能解析（dangling = 0）。
  合并结果只放在 `out/dts/stock/`（不分发）。【确认】

## 2. copro 相关节点（合并视图）

选择规则（`dtx.py`）：compatible 以 `bytedance,` 开头，或节点名匹配 `copro|lite|literpc|litequeue|hmd|bd_event|time_sync|vtty`
（去掉高通自己的 `ipclite`、`csid-lite`、`ife-lite` 等 51 个误报），加上承载端点的 PCIe 根复合体及其到端点的整条链，
再加所有被引用的 phandle 目标（60 个）。结果分组：P（PCIe 链，6）、A（传输栈核心，16）、B（构建在传输之上的服务，71，
多数是 thermal 子节点与 14 个 vtty）、C（与 Vivian 无关的其他 ByteDance 外设，12：`byted_usb_c`、`vivid`、station_*、
crownkey、led_vst、low_speed_fpga…）、D（名字命中的 pinctrl 状态 15 与虚拟温度传感器 11）。
`bd_event` 与 `literpc` 没有 DT 节点。【确认】`out/dts/stock/vb009-dtbo074/stock-copro.json`

### 2.1 清理后的摘录：PCIe 链与 A 组（注释为本文所加；完整摘录见 `out/dts/stock/vb009-dtbo074/stock-copro-excerpt.dts`）

```dts
/* PCIe RC0（高通 pci-msm 私有驱动，不是 dwc 通用绑定） */
pcie: pcie@1c00000 {
	compatible = "qcom,pci-msm";
	reg = <0x0 0x1c00000 0x0 0x3000>, <0x0 0x1c06000 0x0 0x2000>, <0x4 0x0 0x0 0x10000000>,
	      <0x4 0xf20 0x0 0xa8>, <0x4 0x10000000 0x0 0x1000>, <0x0 0x1d07000 0x0 0x7000>;
	reg-names = "parf", "phy", "dm_core", "elbi", "iatu", "pcie_sm";
	linux,pci-domain = <0>;  bus-range = <0x0 0xff>;  device_type = "pci";
	#address-cells = <3>;  #size-cells = <2>;
	/* I/O 1 MiB @0x40200000；唯一的 MEM 窗口：32 位非预取，0x40300000 起 0x23d00000，CPU 地址 = 总线地址 */
	ranges = <0x01000000 0x0 0x40200000 0x0 0x40200000 0x0 0x00100000>,
		 <0x02000000 0x0 0x40300000 0x0 0x40300000 0x0 0x23d00000>;
	msi-parent = <&pcie_snps_msi>;		/* 该 MSI 控制器 status = "disable" */
	msi-map = <0x000 &gic_its 0x1400 1>, <0x100 &gic_its 0x1401 1>;	/* 实际走 GIC ITS */
	iommu-map = <0x000 &apps_smmu 0x1400 1>, <0x100 &apps_smmu 0x1401 1>, <0x208 &apps_smmu 0x1402 1>,
		    <0x210 &apps_smmu 0x1403 1>, <0x300 &apps_smmu 0x1404 1>, <0x400 &apps_smmu 0x1405 1>;
	perst-gpio = <&tlmm 102 0>;  wake-gpio = <&tlmm 104 0>;
	interconnects = <&pcie_noc 0xfa3>, <&mc_virt 0x11a0>;  interconnect-names = "icc_path";
	dma-coherent;  qcom,switch-supported;  qcom,boot-option = <0>;
	/* 另有 ~40 个 qcom,* 调参属性（PHY 序列、L1ss、链路速度 Gen3、clkreq…），只有 pci-msm-drv 读 */

	pcie_rp: pcie_rp {			/* 根端口 00:00.0 */
		reg = <0x0 0 0 0 0>;  device_type = "pci";  bus-range = <0x1 0xff>;
		#address-cells = <3>;  #size-cells = <2>;

		pcie_0x100@0,0 {		/* QPS615 交换机上行口 01:00.0 */
			reg = <0x10000 0 0 0 0>;  bus-range = <0x2 0xff>;

			pcie_0x210@2,0 {	/* 交换机下行口 02:02.0（兄弟 02:01.0 通 WLAN，略） */
				reg = <0x21000 0 0 0 0>;  bus-range = <0x4 0xff>;

				copro_pci: pcie_0x400@0,0 {	/* Vivian 04:00.0（1e93:100b） */
					reg = <0x40000 0 0 0 0>;
					memory-region = <&copro_rsvd_mem>, <&copro_pci_iommu_region_partition>;
					qcom,iommu-group = <&copro_pci_iommu_group>;

					copro_pci_iommu_region_partition: copro_pci_iommu_region_partition {
						/* SMMU 保留 IOVA：[0, 0xb0000000) 与 [0xf0000000, +0x50000000)；
						   phandle + 3 cell 地址（PCI #address-cells）+ 2 cell 长度 */
						iommu-addresses = <&copro_pci 0x0 0x0 0x0 0x0 0xb0000000>,
								  <&copro_pci 0x0 0x0 0xf0000000 0x0 0x50000000>;
					};
				};
			};
		};
	};
};

/ { reserved-memory {
	copro_rsvd_mem: copro_mem_region {	/* 32 MiB 可复用 CMA，4 MiB 对齐，4 GiB 以下 */
		compatible = "shared-dma-pool";
		size = <0x0 0x2000000>;  alignment = <0x0 0x400000>;
		alloc-ranges = <0x0 0x0 0x0 0xffffffff>;  reusable;
	};
}; };

&soc {	/* 以下节点都直接挂在 /soc（simple-bus）下 */
	copro_pcie_dev: bytedance,copro_pcie_dev@1e93_100b {	/* copro_pcie.ko 的 platform 半边 */
		compatible = "bytedance,copro-platform";
		reg = <0x0 0xf0000000 0x0 0x10000>;  reg-names = "smmu_iova_ipa";	/* 驱动不读 */
		interconnects = <&pcie_noc 0x35>, <&mc_virt 0x200>;  interconnect-names = "pcie_to_ddr";
		copro_wake-gpio = <&tlmm 64 GPIO_ACTIVE_LOW>;	/* Vivian 拉高 → 驱动触发重新枚举 */
		pinctrl-names = "default";
		pinctrl-0 = <&PMH0110G_GPIO5_active>, <&PMH0110G_GPIO6_active>;	/* PMIC 电平转换配对 GPIO */
	};
	copro_pci_iommu_group: copro_pci_iommu_group {	/* 无 compatible，纯数据 */
		qcom,iommu-dma = "fastmap";  qcom,iommu-pagetable = "coherent";
		qcom,iommu-geometry = <0x0 0xb0000000 0x0 0x40000000>;	/* 可用 IOVA 0xb0000000–0xefffffff */
		qcom,iommu-msi-size = <0x1000>;  qcom,iommu-faults = "stall-disable", "HUPCF", "non-fatal";
	};
	/* copro_liteipc：每个 ipc-domain 一个节点；4 = PCIe_MAILBOX（Vivian→AP 接收），其余为 AP→Vivian 发送 */
	scp_ipc:  scp_ipc  { compatible = "bytedance,copro-ipc"; ipc-domain = <1>; channel-count = <3>; busy-retry-cnt = <5000>; busy-retry-interval-min = <1000>; busy-retry-interval-max = <1000>; };
	a55_ipc:  a55_ipc  { compatible = "bytedance,copro-ipc"; ipc-domain = <2>; channel-count = <3>; busy-retry-cnt = <5000>; busy-retry-interval-min = <1000>; busy-retry-interval-max = <1000>; };
	sh_ipc:   sh_ipc   { compatible = "bytedance,copro-ipc"; ipc-domain = <3>; channel-count = <3>; busy-retry-cnt = <5000>; busy-retry-interval-min = <1000>; busy-retry-interval-max = <1000>; };
	pcie_ipc: pcie_ipc { compatible = "bytedance,copro-ipc"; ipc-domain = <4>; channel-count = <9>; busy-retry-cnt = <5000>; busy-retry-interval-min = <1000>; busy-retry-interval-max = <1000>; };
	sh_ipc1:  sh_ipc1  { compatible = "bytedance,copro-ipc"; ipc-domain = <5>; channel-count = <3>; busy-retry-cnt = <100>;  busy-retry-interval-min = <1000>; busy-retry-interval-max = <1000>; };
	lite_ipc: lite_ipc { compatible = "bytedance,lite-ipc"; tx-chan-idx = <2>; rx-chan-idx = <2>; };	/* 两个属性无人读 */
	copro,virtio_a55_vdev { compatible = "bytedance,copro-virtio"; label = "a55_master_vdev"; type = <0>; };
	copro,virtio_sh_vdev  { compatible = "bytedance,copro-virtio"; label = "sh_slave_vdev";  type = <0>; status = "disabled"; };
	copro,virtio_scp_vdev { compatible = "bytedance,copro-virtio"; label = "scp_slave_vdev"; type = <0>; status = "disabled"; };
	lite_queue: copro,lite_queue { compatible = "bytedance,copro-lite_queue"; copro,lite_queue; };
	copro_pm { compatible = "bytedance,copro-pm"; status = "ok"; };
	hmd_power_manager: hmd_power_manager {
		compatible = "hmd_power_manager";  status = "ok";
		hmd_key-gpio = <&pmh0110_i_gpios 13 0>;	/* HMD 唤醒线 */
		extcon = <&extcon_box>;			/* → /soc/ls_fpga_manager */
		pinctrl-names = "default", "irq_config", "gpio_config";
		pinctrl-0 = <&hmd_wake_irq_pmi>;  pinctrl-1 = <&hmd_wake_irq_pmi>;  pinctrl-2 = <&hmd_wake_gpio_pmi>;
	};
};
```

来源片段（dtbo_074）：RC 属性 fragment@31/@8，端点链 @33，`copro_pcie_dev`/iommu 组 @32，reserved-memory @35，ipc/virtio/lite_queue/mesh @36，
cboot/rmtfs/nv @37，copro_pm/reset/ramdump/thermal @39，vtty @40，sensor/als @41，spidev @42，time_sync @20，hmd_power_manager @51，
`/chosen/copro_bootargs` @78（最后一个写入者）。【确认】`stock-copro-props.md` 的 origin 列

### 2.2 B 组（服务层）节点一览

| 节点（/soc 下） | compatible | 绑定模块 | 关键属性（原厂值） |
|---|---|---|---|
| `copro,mesh_transfer` | `bytedance,copro-mesh_transfer` | copro_mesh | 标志 `copro,mesh_transfer` |
| `copro_boot`（`cboot`） | `bytedance,cboot` | copro_boot | `reg = <0>`；`ap2v_err_gpio = <&tlmm 156 0>`；`copmic_i2c_switch_io = <&tlmm 201 0>` |
| `remote_filesystem`、`copro_non-volatile` | `bytedance,rmtfs` / `bytedance,nv` | copro_rmtfs / copro_nv | `reg = <0>` |
| `copro_ramdump` | `bytedance,copro-ramdump` | copro_ramdump | `v2ap_err_gpio = <&tlmm 158 1>`；pinctrl 3 个状态 |
| `copro_reset` | `bytedance,copro-reset` | copro_reset | `reset_gpio`（PMH0110I gpio11）、`pmic_gpio`（PMH0110F gpio13）、`vph_gpio`（PMIH010x gpio2）、`ap2max77851_en0`（tlmm 98）、`hard_reset_enable = "enable"` |
| `copro_themal`/`thermal_array`（拼写原样） | `bytedance,copro-themal` / `copro,thermal-array` | copro_thermal | 7 个 `thermal@N`（topmisc/npu/lpddr/dpu/dsp/isp/cpu，`thermal-id`、`thermal_name`、`sub_cnt`）+ 子节点 `thermal_subname` |
| `time_sync@8` | `bytedance,copro-ts` | time_sync | 无 |
| `vtty_*`（14 个） | `bytedance,virt-tty` | copro_vtty | `serial`（tty 序号 0–13，不是序列号）、`perm`、`rx_mem`/`tx_mem`（头偏移、头长、数据偏移、数据长）、`rx_interval`、`rx_to_file` |
| `copro_sensor`、`copro_als` | `bytedance,copro-sensor` / `-als` | copro_sensor / copro_als | 无 |
| `spi@1a84000/spidev@0` | `copro,boot-spi` | mspidev | `dev_name = "copro_spi"`、`buf_size = <0x80000>`、`buf-reserve`、50 MHz |
| `/chosen` | — | copro_boot | `copro_bootargs = "dev_w cdt=0xB"` |

### 2.3 被引用的 phandle 目标（A/B 组用到的）

`tlmm`（`qcom,canoe-tlmm`）、`pmh0110_i_gpios`/`pmh0110_f_gpios`（`qcom,pmh0110-gpio`）、`pmih010x_gpios`、它们下面的 pinctrl 状态
（`PMH0110G_GPIO5/6_active`、`hmd_wake_irq_pmi`/`hmd_wake_gpio_pmi`、`PMH0110I_GPIO11_AP2V_RESET`、`v2ap_errstatus_io`、
`PMH0110F_GPIO9/10_*`）、`pcie_noc`/`mc_virt`（高通 interconnect）、`extcon_box`（`/soc/ls_fpga_manager`，lsfpga.ko）、
`copro_rsvd_mem`、`copro_pci_iommu_group`；RC 另外引用 `gcc`、`apps_smmu`（`qcom,qsmmu-v500`）、`gic_its`、`pcie_snps_msi` 和 PCIe pinctrl 状态。
完整表：`out/dts/stock/vb009-dtbo074/stock-copro-refs.md`。【确认】

## 3. 属性表：模块实际读什么

证据：`modof.py` 对 24 个 copro 相关模块的扫描（`logs/p0-dt-modof.log`，结构化结果 `out/dts/stock/modof.json`）——找每个
`of_*`/`gpiod`/`pinctrl`/`icc` 调用，读出调用时 x1/x2 里的字符串常量（经 ADRP/ADD 重定位）；与三份 P0 分析文档对照一致。
"core" = 由 OF/驱动核心消费（compatible、status、reg、pinctrl-N、reserved-memory 属性等），不由绑定驱动读。
**UNREAD** = 绑定驱动不读、核心也不消费。

copro_pcie（platform 节点 `bytedance,copro_pcie_dev@1e93_100b` 与 PCI 端点节点）：

| 节点 | 属性 | 谁读 | virt DTB |
|---|---|---|---|
| platform | `compatible` | of_match，【确认】 | 保留 |
| platform | `reg`、`reg-names = "smmu_iova_ipa"` | **UNREAD**（模块无 `platform_get_resource*`，也不含该字符串；只决定设备名 `f0000000.bytedance,copro_pcie_dev`） | 保留（设备名同真机） |
| platform | `interconnects` + `interconnect-names` | `copro_platform_probe`: `devm_of_icc_get("pcie_to_ddr")`【确认】 | **去掉**：virt 无 provider，有属性会永久 defer；无属性返回 NULL、icc 调用变空操作 |
| platform | `copro_wake-gpio` | `copro_platform_probe`: `of_get_named_gpio("copro_wake-gpio")` → `gpiod_to_irq` → 上升沿中断【确认】 | 改指 PL061 line 0（可产生中断） |
| platform | `pinctrl-names`/`pinctrl-0` | core（`pinctrl_bind_pins`） | 指向桩 pinctrl 的同名状态 |
| 端点 | `reg` | PCI 核心（`pci_set_of_node`，只用 devfn） | 改为 virt 拓扑的 devfn（§6） |
| 端点 | `memory-region`[0] | `copro_pci_probe`: `of_reserved_mem_device_init_by_idx(&pdev->dev, of_node, 0)`【确认】 | 保留 → 设备得到 32 MiB 专属 CMA |
| 端点 | `memory-region`[1] | copro 模块不读；高通 SMMU 栈的保留区，只有 IOMMU 驱动会看【推断】 | 保留（无消费者） |
| 端点 | `qcom,iommu-group` | `copro_pci_probe`: `__of_parse_phandle_with_args("qcom,iommu-group")`，再对目标 `of_property_read_string("qcom,iommu-dma")`【确认】 | **去掉**（见 §0.3）；`-D PSL_STOCK_IOMMU_GROUP` 恢复 |
| iommu 组 | `qcom,iommu-dma` | copro_pcie（同上） | 保留（未被引用） |
| iommu 组 | `qcom,iommu-faults/-pagetable/-geometry/-msi-size` | copro 模块不读（高通 SMMU 驱动的属性） | 保留，无消费者 |
| partition | `iommu-addresses` | IOMMU 核心（仅有 IOMMU 驱动时） | 保留，无消费者 |
| reserved | `compatible/size/alignment/reusable/alloc-ranges` | OF reserved-mem 核心 | 保留；实测建池 `created CMA memory pool at 0x00000000bdc00000, size 32 MiB`【确认】 |

copro_liteipc、copro_virtio、copro_litequeue、copro_pm、hmd_pm：

| 节点 | 属性 | 谁读 |
|---|---|---|
| `*_ipc`（`bytedance,copro-ipc`） | `ipc-domain`（必需，1–5）、`channel-count`、`busy-retry-cnt`、`busy-retry-interval-min`、`busy-retry-interval-max` | `copro_ipc_probe`，全部 `of_property_read_u32`【确认】（缺省值与约束见 `p0-dep-copro_liteipc.md` §1.2） |
| `lite_ipc`（`bytedance,lite-ipc`） | `tx-chan-idx`、`rx-chan-idx` | **UNREAD**（`lite_ipc_probe` 无查找调用，模块不含这两个字符串）【确认】 |
| `copro,virtio_*_vdev` | `label` | `set_rsc_tbl_ready`: `of_property_read_string("label")`【确认】 |
| 同上 | `type` | **UNREAD**【确认，模块里没有对它的查找调用】 |
| 同上 | `status = "disabled"`（sh/scp） | core：不建设备 |
| `copro,lite_queue` | 标志 `copro,lite_queue` | **UNREAD**（模块没有任何 `of_*` 调用）【确认】 |
| `copro_pm` | 只有 compatible/status | probe 不读属性【确认】 |
| `hmd_power_manager` | `hmd_key-gpio` | `hmd_pm_probe`: `devm_gpiod_get_optional(dev, "hmd_key")`（con_id → `hmd_key-gpio`）【确认】 |
| 同上 | `pinctrl-names` 中的 `irq_config`/`gpio_config` | `hmd_pm_probe`: `pinctrl_lookup_state`；`default` 由 core 应用【确认】 |
| 同上 | `extcon` | **UNREAD**（hmd_pm 无 extcon 调用）；但 fw_devlink 会解析 `extcon`（6.12 `drivers/of/property.c` 有 `DEFINE_SIMPLE_PROP(extcon, …)`）→ 去掉，否则 probe 会被一个永远没有驱动的 supplier 挡住【确认 源码；阻塞效果为推断】 |

B 组（服务层，不在 P1–P3 的传输路径上）：

| 节点 | 读取的属性 | 未读 |
|---|---|---|
| `copro_vtty`（每个 vtty） | `perm`、`serial`、`rx_to_file`、`rx_mem`、`rx_interval`、`tx_mem`、`tx_interval`（`cpt_pdev_probe`）【确认】 | — |
| `copro_themal` | 按名字找 `thermal_array`、`thermal_sub_array`；`thermal-id`、`thermal_name`、`sub_cnt`、`thermal_subname`【确认】 | 子节点的 `compatible = "copro,thermal-array"` |
| `copro_ramdump` | `v2ap_err_gpio`（`ramdump_probe`）【确认】 | — |
| `copro_reset` | `hard_reset_enable`【确认】；4 个 GPIO 名经内部辅助函数传给 `of_get_named_gpio`（名字是模块里的字符串，调用点参数来自寄存器传递）【推断】 | — |
| `copro_boot` | `/chosen/copro_bootargs`（`of_get_child_by_name("chosen")` + `of_property_read_string`）【确认】；`of_find_compatible_node("qcom,msm-imem")` + `of_iomap`（IMEM 不在 copro 节点集里，virt 没有）【确认】；`ap2v_err_gpio`/`copmic_i2c_switch_io` 在 ioctl 里由 `of_get_named_gpio` 读，名字字符串不在模块而在用户态 `/vendor/bin/bootsrv`【推断】 | `reg` |
| `rmtfs`、`nv`、`mesh`、`sensor`、`als`、`time_sync` | 无（模块没有查找调用）【确认】 | 除 compatible/status 外全部（`reg`、`copro,mesh_transfer`） |
| `spidev@0`（mspidev） | `dev_name`、`buf_size`、`buf-reserve`、`spi-timing_type`（不存在）、ioctl 中 `lcd_flash_en`【确认】 | — |

## 4. QEMU virt 如何处理用户 `-dtb`（实验）

方法（`test/in-container/override-test.sh`）：以 QEMU 自己 dump 的树为底，故意写错/加标记（256 MiB 内存、多一个
`memory@90000000`、`memory-controller@1`、`/chosen` 的 bootargs/initrd/种子、`psci method = "smc"`、多一个 `cpu@7`、
`/reserved-memory`、自定义节点、删掉 `pl031` 与 `fw-cfg`），再用 `-machine dumpdtb=` 取 QEMU 改写后的树做结构化 diff；
另用 `-S` + `pmemsave` 取客体内存里真正交给内核的 DTB（复位后）。

结果（Debian 10.0.13 与固定版本 11.1.4 一致）【确认】：

| 位置 | QEMU 的处理 |
|---|---|
| 所有 `device_type = "memory"` 的 `memory@*` 节点 | 全删，按 `-m` 重建一个 `memory@40000000`（标记属性消失；`memory-controller@1` 不受影响） |
| `/psci` | 重建：`method`、`cpu_on` 等改回 QEMU 自己的值（本实验 `hvc`；机器树在 `virtualization=on` 时用 `smc`，`secure=on` 时没有 `/psci`） |
| `/chosen/bootargs` | 有 `-append` 时替换；没有则保留 DTB 里的值 |
| `/chosen/linux,initrd-start/end` | 有 `-initrd` 时写入实际位置（0x48000000 起） |
| `/chosen/rng-seed` | 每次机器复位重新随机填充（只改已存在的属性） |
| `/chosen/kaslr-seed` | **不改**（客体看到的仍是 DTB 里的值） |
| `/cpus`、GIC/ITS、`pcie@10000000`、平台设备、用户新增节点 | 不动：多出的 `cpu@7` 保留，被删的 `pl031`/`fw-cfg` 不会补回 |
| `-device` 加的 PCI 设备 | 不进 DT（由客体枚举） |
| 与 DTB 不一致的 `-smp`/`-m` | 只修正内存；cpu 数不修正 → DTB 必须与 `-smp` 匹配 |

推论：DTB 必须用与运行时相同的 `-machine`/`-cpu`/`-smp`/`-m` 生成，最好也用同一个 QEMU 二进制。make-virt-dtb.sh 把这组参数写进
`<dtb>.args`，QEMU 版本写进 `<dtb>.qemu`。机器选项对机器树的影响（同一日志末段）：`its=off` 删 ITS 并去掉主桥 `msi-map`；
`gic-version=2` 换成 GICv2 + v2m；`highmem=off` 去掉 64 位 MMIO 窗口并把 ECAM 移到 0x3f000000；`virtualization=on`/`secure=on`
改 psci 与增加安全世界节点；`-smp` 变化会移动所有 phandle 编号（所以 copro-nodes.dtsi 不硬编码 phandle，而用 prelude 标签）。
QEMU 11.1.4 的 virt（`virt-11.1`）比 10.0.13 的每个 cpu 节点多 7 个 cache 属性（`next-level-cache = <0>` 等），其余相同；
11.1.4 的 `virt-10.0` 机器类型同样带这些属性；`-nodefaults` 不改变机器树。【确认】`logs/p0-dt-qemu-compare.log`
（`stock/dts/test/qemu-version-compare.sh`）。所以交付版 DTB 用固定版本 QEMU dump（`make-virt-dtb.sh -P`）。

## 5. make-virt-dtb.sh 与 copro-nodes.dtsi

流程：`qemu-system-aarch64 -machine <opts>,dumpdtb=…` → `dtc` 反编译 → 把 `/chosen` 的两个随机种子清零（输出可复现）→
`virt-prelude.py` 生成标签与宏（`virt_pcie`、`virt_gpio`、`virt_its`…；`VIRT_RAM_*`、`VIRT_STUB_IO_*`）→ prelude +
`copro-nodes.dtsi`（+ `-i` 附加文件）经一次 `cpp` → 追加到反编译的 DTS → `dtc -@` 编译。

```sh
stock/dts/make-virt-dtb.sh -P                     # 交付版：固定版本 QEMU 11.1.4（有 vivian-ep），PSL_PCI_TOPO=0
stock/dts/make-virt-dtb.sh -o out/dts/x.dtb       # Debian QEMU 10.0.13
stock/dts/make-virt-dtb.sh -P -D PSL_PCI_TOPO=2 -s 1 -m 1G -o out/dts/topo2.dtb
cat out/dts/virt-copro.dtb.args                   # -machine virt,gic-version=3 -cpu max -smp 2 -m 2G
```

选项：`-M/-c/-s/-m` 机器参数（缺省 `virt,gic-version=3`/`max`/2/2G）、`-o` 输出、`-i` 附加 dtsi、`-n` 不加 copro 节点、
`-D` cpp 宏、`-P` 用固定版本 QEMU（挂载 docker volume `psl-stageb-qemu` 只读）、`--qemu` 指定二进制。宏：

| 宏 | 缺省 | 含义 |
|---|---|---|
| `PSL_PCI_TOPO` | 0 | 端点拓扑（§6） |
| `PSL_EP_DEV` | 2 | 拓扑 0 下端点的设备号（同时是节点单元地址，写 1–9） |
| `PSL_RP_DEV` | 1 | 拓扑 1/2 下根端口的设备号 |
| `PSL_STOCK_IOMMU_GROUP` | 未定义 | 恢复端点的 `qcom,iommu-group`（仅当端点真有 IOMMU domain） |
| `PSL_NO_SERVICE_NODES` | 未定义 | 不带 B 组 |
| `PSL_COPRO_POOL_IN_IOVA_WINDOW` | 未定义 | CMA 池限定在 0xb0000000–0xbfffffff（原厂 IOVA 窗口内；需 `-m` ≥ 2G） |

可复现：同一输入两次构建 sha256 相同（`logs/p0-dt-build.log`）。交付版 `out/dts/virt-copro.dtb`：21195 字节，
相对机器树新增 5 棵子树（`/reserved-memory`、`/psl-stubs`、`/soc`、端点节点、`/__symbols__`），改 7 个已有属性（两个种子清零、
`/chosen/copro_bootargs`、4 个机器节点加 `phandle`），不删节点。【确认】`out/dts/virt-copro.build/summary.txt`

偏差（`VIRT:` 注释；`check-virt-vs-stock.py` 的机械结果见 `logs/p0-dt-check-virt-vs-stock.log`：87 个原厂节点比对，
243 个属性相同，CHANGED 12、DROPPED 4、MISSING 4）：

| 原厂 | virt | 原因 |
|---|---|---|
| 节点在 `/soc`（simple-bus，恒等 ranges） | 重建同名 `/soc` | 平台设备名与真机一致（`soc:a55_ipc`、`f0000000.bytedance,copro_pcie_dev`…）【确认】 |
| tlmm / PMH0110 / PMIH010x 的 GPIO | 能产生中断的 3 根改到 virt PL061（line 0 `copro_wake`、1 `hmd_key`、2 `v2ap_err`；line 3 是 virt 电源键）；其余 6 根（复位/电源/开关类）改到桩 GPIO `psl_stub_gpio`（`brcm,bcm6345-gpio`，寄存器在一页保留 RAM 上） | virt 只有一个 8 线 PL061；桩用原厂 GKI 内建驱动（`GPIO_GENERIC_PLATFORM=y`），不需额外模块 |
| 高通 pinctrl 状态（同名标签） | `pinctrl-single` 桩（`PINCTRL_SINGLE=y`）里同标签的状态，写入落在保留 RAM 页 | 消费者的 `pinctrl-N` 文本与原厂一致；selftest 证明状态被真正应用（§7） |
| `interconnects`（copro_pcie_dev） | 去掉 | 无 provider（§3） |
| `extcon`（hmd_power_manager） | 去掉 | hmd_pm 不读；fw_devlink 会等 supplier |
| `qcom,iommu-group`（端点） | 去掉 | §0.3 |
| RC `pcie@1c00000`（qcom,pci-msm）及 snps MSI | 用 virt 的 `pci-host-ecam-generic` + GICv3 ITS | 原厂驱动不能驱动通用 ECAM 主桥（`p0-dep-copro_pcie.md`） |
| `pcie_rp`/交换机节点 | 只在拓扑 1/2 出现，根端口 devfn 改为 00:01.0 | virt 的 00:00.0 是主桥功能 |
| `spidev@0`（copro,boot-spi） | 不带 | virt 没有 SPI 主机；SPI 启动阶段不仿真 |
| `/reserved-memory` | 新建（cells/ranges 同原厂），另加 64 KiB `psl-stub-io`（RAM 末尾下方 2 MiB，`no-map`） | 机器树没有 `/reserved-memory`；桩的"寄存器" |
| C/D 组、IMEM | 不带 | 与传输无关 |

## 6. PCI 端点节点配方与三种拓扑

Linux 的匹配规则（6.12 `drivers/pci/of.c`）【确认 源码】：`pci_set_of_node()` 在设备所在总线的 of_node 的**直接子节点**里找
`of_pci_get_devfn(child) == dev->devfn` 的节点，`devfn = (reg[0] >> 8) & 0xff`；`reg` 必须有 5 个 cell；节点名与 `reg` 里的
总线号不参与匹配。根总线的 of_node 是主桥节点（virt：`/pcie@10000000`）；下级总线的 of_node 是其上游桥设备的 of_node，所以
桥后的端点需要每一级桥都有节点。原厂与 stageb 内核都没开 `PCI_DYNAMIC_OF_NODES`、`OF_OVERLAY`，节点必须在启动 DTB 里。

推荐配方（拓扑 0，缺省）：

```dts
&virt_pcie {					/* /pcie@10000000，pci-host-ecam-generic */
	copro_pci: pcie_0x400@2,0 {		/* 00:02.0 */
		reg = <0x1000 0x0 0x0 0x0 0x0>;	/* bus << 16 | dev << 11 | fn << 8 = 2 << 11 */
		memory-region = <&copro_rsvd_mem>, <&copro_pci_iommu_region_partition>;
		/* 不要 qcom,iommu-group（无 IOMMU 时 BUG_ON） */
		copro_pci_iommu_region_partition: copro_pci_iommu_region_partition { iommu-addresses = …; };
	};
};
```

```sh
qemu-system-aarch64 $(cat out/dts/virt-copro.dtb.args) -dtb out/dts/virt-copro.dtb -nic none \
    -device vivian-ep,bus=pcie.0,addr=0x2 …        # 固定版本 QEMU（qemu/run-qemu.sh）
```

要点：`addr` 必须写死且与 `PSL_EP_DEV` 一致（不写时 QEMU 取第一个空槽，例如 qemu 冒烟测试里的 00:01.0；另外缺省网卡也会占
00:01.0，所以加 `-nic none` 或 `-nodefaults`）。不匹配时设备没有 of_node，copro_pcie 只是告警（"Failed to init reserved mem
device, err = -22"），拿不到专属 CMA，退回系统 DMA 池。【确认 告警路径见 p0-dep-copro_pcie.md §9】
〔2026-12-10 P1 infra 更正〕原文把 `copro_pci_init_smmu: pdev device of_node is NULL!` 也列为 of_node 缺失的症状，不对：它在**正常**
情况下也打印（含义是节点里没有 `qcom,iommu-group`，本配方故意不带），与 of_node 是否挂上无关（同见本文 §9 第 435 行附近、`p0-dep-copro_pcie.md`
§9、`p0-feasibility.md` §5 #18）。判断 of_node 是否挂上看 `copro_pci 0000:00:02.0: assigned reserved memory node copro_mem_region`
（缺失时才是上面的 -22 告警）。【确认】`logs/p1-infra-p10-baseline.log`：of_node = `pcie_0x400`、`assigned reserved memory node
copro_mem_region` 与 `pdev device of_node is NULL!` 同时出现（`logs/critic-emu-p10-noicount.log` 同样）。

三种测试拓扑（`PSL_PCI_TOPO`，`boot-test.sh` 里的 QEMU 参数与之一一对应）：

| 拓扑 | QEMU | 端点 BDF | 端点 of_node | 特点 |
|---|---|---|---|---|
| 0（推荐） | `-device vivian-ep,bus=pcie.0,addr=0x2` | 00:02.0 | `/pcie@10000000/pcie_0x400@2,0` | 最简单、确定；QEMU 把根总线上的 PCIe 功能做成 RC 集成端点（无链路寄存器）；不能热插拔 |
| 1 | `pcie-root-port,id=rp0,bus=pcie.0,addr=1.0,chassis=1` + `vivian-ep,bus=rp0` | 01:00.0 | `…/pcie_rp/pcie_0x400@0,0` | 有上游桥（链路状态、pciehp 热插拔、二级总线复位） |
| 2 | 根端口 + `x3130-upstream` + 两个 `xio3130-downstream`（02:01.0、02:02.0）+ `vivian-ep,bus=dsp2` | 04:00.0 | `…/pcie_rp/pcie_0x100@0,0/pcie_0x210@2,0/pcie_0x400@0,0` | 与原厂总线号、节点链完全一致（交换机后，原厂 `msm_pcie_rescan_ep` 翻转的正是 02:02.0） |

推荐拓扑 0 用于 P1–P3：copro_pcie 的 probe 不依赖拓扑（链路相关的 `msm_pcie_*` 全是桩），P2 自己的驱动也不依赖；端点直接在
根总线，DT 只要一个节点。三种拓扑在原厂内核上都已验证 of_node 挂接（§7）。【确认】

两个会让人改选拓扑 1/2 的差别：
- BAR 地址：copro_pcie 把 **BAR 的 resource start**（CPU 物理地址，virt 上等于总线地址）写进端点的 inbound iATU 的
  LOWER/UPPER_BASE（`p0-dep-copro_pcie.md` §3.3）。拓扑 0 下 vivian-ep 的 64 位 BAR 在 0x80_0000_0000 以上，UPPER_BASE = 0x80；
  真机（32 位窗口）与拓扑 1/2 下都是 0。【确认 BAR 位置见 §7；iATU 写法见引用文档】设备模型若按 (BAR 基址 + 偏移) 匹配 iATU 窗口，
  需要按 64 位处理；若要与真机同形，可让 vivian-ep 的 BAR 用 32 位类型（拓扑 0 下 32 位 BAR 会进 32 位窗口，pci-testdev 已示范；
  128 MiB 的 BAR4 放得下约 750 MiB 的窗口）【推断】，或用拓扑 1。
- 链路与热插拔：要模拟 Vivian 重启/链路断开/重新枚举（`copro_wake` → rescan、`msm_pcie_do_recovery`）、或依赖上游桥
  `PCI_EXP_LNKSTA` 时用拓扑 2（或 1）：根总线不支持热插拔，根端口/交换机下行口可以。

## 7. 启动测试证据

`stock/dts/test/boot-test.sh`：用 make-virt-dtb.sh 生成 DTB（加 `test/selftest-nodes.dtsi`：一个 `regulator-fixed` 经桩 GPIO
line 31 使能并选桩 pinctrl 的一个状态），busybox initramfs 打印 `/sys/firmware/devicetree/base`、platform/PCI 设备、devlink、
debugfs，再 insmod 原厂 `bd_event`/`hmd_pm`/`copro_pm`，最后脚本逐项判定。QEMU：`-cpu max -smp 2 -m 2G -accel tcg`，
`-append "console=ttyAMA0 earlycon kasan=off panic=-1"`，硬超时 300 s。

结果（`logs/p0-dt-summary.log`，2026-12-10 全部重跑一遍）【确认】：

| 内核 | QEMU | 拓扑 | 端点 | 日志 `logs/…` | 结果 |
|---|---|---|---|---|---|
| 原厂 GKI | 11.1.4 | 0 | vivian-ep 00:02.0 | `p0-dt-boot-stock-topo0-pinned-vivian-run1.log` | 31/31 PASS |
| 原厂 GKI | 11.1.4 | 0 | vivian-ep 00:02.0 | `p0-dt-boot-stock-topo0-pinned-vivian.log`（复跑，最后一次 22:04Z） | 31/31 PASS；CHECK/PCIDEV/PDEV 行与 run1 逐行相同 |
| 原厂 GKI | 11.1.4 | 1 | vivian-ep 01:00.0 | `p0-dt-boot-stock-topo1-pinned-vivian.log` | 32/32 PASS |
| 原厂 GKI | 11.1.4 | 2 | vivian-ep 04:00.0 | `p0-dt-boot-stock-topo2-pinned-vivian.log` | 32/32 PASS |
| 原厂 GKI | 10.0.13 | 0/1/2 | pci-testdev | `p0-dt-boot-stock-topo{0,1,2}.log` | 31/31、32/32、32/32 PASS |
| 阶段 A 主线内核 | 11.1.4 | 0 | vivian-ep | `p0-dt-boot-stagea-topo0-pinned-vivian.log` | 26/26 PASS（不加载原厂模块） |
| stageb 内核（`out/kernel/base`，6.12.58-stageb） | 11.1.4 | 0 | vivian-ep | `p0-dt-boot-stageb-topo0-pinned-vivian.log` | 26/26 PASS（不加载原厂模块） |

拓扑 1/2 多出的一项是"PCIe 端口服务的 MSI 走 ITS"（`ITS-PCI-MSIX-0000:00:01.0 … PCIe PME, aerdrv, pciehp`）。
`p0-dt-boot-stock-topo2.log` 里有一个 CPU 并发打印造成的乱码字节，`grep` 不加 `-a` 会把它当二进制（summary 里有一行补记）。

关键观测（`logs/p0-dt-boot-stock-topo0-pinned-vivian.log`）【确认】：
- `PCIDEV 0000:00:02.0 id=0x1e93:0x100b class=0x0b4000 of_node=/pcie@10000000/pcie_0x400@2,0`，
  `EPNODE props: copro_pci_iommu_region_partition memory-region name phandle reg`；
- 38 个 `/soc` 节点可见，37 个启用节点都有 platform 设备（`f0000000.bytedance,copro_pcie_dev`、`soc:a55_ipc`、
  `soc:copro,virtio_a55_vdev`、`soc:copro,lite_queue`、`soc:copro_pm`、`soc:hmd_power_manager`…），两个 disabled vdev 没有；
- `Reserved memory: created CMA memory pool at 0x00000000bdc00000, size 32 MiB`；
- 桩 pinctrl 状态写入可读回（`PINS pin 31 … bfe0007c 0000005a`），桩 GPIO 被 regulator 驱动为高（`gpio-543 … out hi`）；
- 原厂 `hmd_pm` 绑定 `soc:hmd_power_manager`：拿到 PL061 line 1 作 `hmd_key` 并注册 `hmd_wakeup_irq`，pinctrl 切到
  `gpio_config`；`copro_pm` 绑定 `soc:copro_pm` 并投票（`hmd_pm_vote … client:copro, vote:1`）；
- 无 deferred 设备、无 oops/panic；
- 拓扑 0 下 vivian-ep 的三个 64 位非预取 BAR 被分到 virt 的 64 位 MMIO 窗口（`BAR 4 [mem 0x8000000000-0x8007ffffff 64bit]: assigned`）；
  拓扑 1/2 下（桥的非预取窗口只有 32 位）落在 4 GiB 以下（`04:00.0: BAR 4 [mem 0x10000000-0x17ffffff 64bit]`）；拓扑 0 的
  pci-testdev（32 位 BAR）也在 4 GiB 以下（`BAR 0 [mem 0x10000000-0x10000fff]`）。原厂 RC 只有 32 位窗口（§6、§9）。

## 8. 复现

```sh
cd stageb-qemu
bash stock/dts/test/run-all.sh                 # 全部步骤，共享 Docker VM 上实测约 8 分钟（提取 18 个组合占一半）；--skip-extract 跳过提取
bash stock/dts/extract-stock.sh                # 只提取 009+074 → out/dts/stock/vb009-dtbo074/
bash stock/dts/make-virt-dtb.sh -P             # → out/dts/virt-copro.dtb
QEMU=pinned bash stock/dts/test/boot-test.sh stock 0   # → logs/p0-dt-boot-stock-topo0-pinned-vivian.log
bash stock/dts/test/qemu-dtb-override-test.sh pinned
```

`bash stock/dts/test/qemu-version-compare.sh` → `logs/p0-dt-qemu-compare.log`（§4 末尾的两版 QEMU 机器树比较）。

磁盘：`out/dts/` 约 31 MB（主要是 18 个合并后的原厂 DTB，各约 1 MB，及其提取结果）。没有新的 docker volume；只读挂载了 `psl-stageb-qemu`。

## 9. 未决问题

1. 真机用的是哪个 SoC 变体/板型无法从固件确定；选择不影响 copro 节点（§1），但影响 RC/其它节点。【推断】
2. 带桩的 copro_pcie 尚未在本 DTB 上实际 probe（桩模块属模块构建任务）：要验证 `memory-region` 绑定 CMA（`copro_buffer_alloc`
   走 "cma" 分支）、`copro_wake-gpio` 中断注册、以及无 `qcom,iommu-group` 时只打 "pdev device of_node is NULL!"。
3. BAR 窗口：拓扑 0 下 vivian-ep 的 64 位 BAR 落在 4 GiB 以上，copro_pcie 会把这个地址写进 iATU 的 UPPER_BASE；原厂 RC 只有一个
   32 位非预取窗口（BAR 全在 0x40300000–0x63ffffff）。由 P1 决定：设备模型按 64 位处理，或改用 32 位 BAR / 拓扑 1（§6）。
   `highmem=off` 也能去掉 64 位窗口，但会移动 ECAM 和 bus-range（需重新生成 DTB）。
4. 拓扑 0 下端点是 RC 集成端点，没有链路寄存器；依赖上游桥 `PCI_EXP_LNKSTA` 的代码（原厂 `msm_pcie_get_link_status` 的语义）
   需要拓扑 1/2，或由桩直接返回"链路 up"。
5. `copro_boot` 依赖 `qcom,msm-imem` 节点（IMEM 里的启动信息）与用户态 bootsrv 经 ioctl 传入的 GPIO 名；仿真 copro 启动流程时
   需要一个由 RAM 支撑的 IMEM 桩节点。B 组其它模块未逐一验证 probe。
6. `copro_reset` 的 4 个 GPIO 名是否都经 `get_reset_gpio()` 读取，modof 的寄存器跟踪看不到（参数经函数传递）。【推断】
7. kaslr-seed：DTB 里为 0，客体 KASLR 种子来自 RNDR（`-cpu max`）；需要逐次可比的地址布局时加 `nokaslr`，或用 `-icount` + `-seed`。【推断】
8. QEMU 11.1.4 cpu 节点的 `next-level-cache = <0>`（phandle 0）是 QEMU 生成的，内核按"无下一级 cache"处理【推断】，无害。
