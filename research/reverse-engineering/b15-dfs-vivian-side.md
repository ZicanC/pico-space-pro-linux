# B15：DPU 模式下 Vivian 怎样解释 AP 送来的帧（Vivian 侧记录）

这份记录只依据 Vivian 侧的文件，说明 Vivian 在 DPU 模式下怎样解释 AP 送来的显示帧。它是 `stages/stageB/docs/display-plan.md` 里 B15 的一半，供 B16 的 CPU 参考解码器使用。AP 侧记录由另一份文件单独写，写这份记录时没有读它，也没有读 `display-optics-notes.md` 第 5 节。

范围只限显示画面的格式。相机、追踪算法、NPU、ISP、启动和安全机制不在范围内。

## 0. 证据来源和标记

版本是 SpaceOS 6.3.1 b19307。只做静态分析，没有运行原厂二进制。

| 简称 | 文件 | 用法 |
|---|---|---|
| VstService | `usr/bin/VstService` | 未剥离，带调试信息。读符号、结构定义、枚举和常量 |
| 库 | `lib/libvivianvst.so` | 已剥离，只剩导出符号。读导出函数、断言字符串和寄存器偏移 |
| DPU json | `usr/bin/default_l.json`、`default_r.json` 和同目录的其他 `*_l.json`、`*_r.json` | 读键和数值 |
| DSI json | `usr/bin/default-SL-SYBOE_dsi.json` 和同目录的其他 `*_dsi.json` | 读键和 DSC 参数 |
| cfg | `etc/config/VstService.cfg` | 读启动配置 |
| libdsi | `usr/lib/libdsi.so` | 只查了导出符号和字符串 |
| 设备树 | `vivian_swan.dts` | 读 `dsirx_ss`、`dsitx_ss` 和两个 `dpu` 节点 |

另外用了一个清单外的 Vivian 侧文件 `etc/daemon.json`，只用来确认 VstService 的启动命令行不带参数。Vivian 的内核镜像没有看。DPU 驱动编在内核里，里面可能有异常中断位的名字，这一点留作后续。

标记：**[确认]** 是直接从文件读到。**[推测]** 是由几处证据推出，没有逐条验证。**[无证据]** 是只看 Vivian 侧得不出。

元数据的解码、DFS 的缩放和 Alpha 的拆分都在 DPU 硬件里完成。Vivian 侧的软件只负责往寄存器里写配置。所以软件能确认的是配置的结构和取值，硬件内部怎样用这些配置大多只能推测。

## 1. 结论

1. 每眼输入是 2080×2176，每眼输出是 3552×3840 [确认]。4160×2176 的整帧怎样分给两眼，Vivian 侧只能推测是每个 DSI 口各带一眼。哪一半是左眼 [无证据]。
2. 元数据结构有 172 个元素 [确认]。它有两种内存形态：172 个 u16 共 344 字节，用于解码器预设；172 个 u32 共 688 字节，是 `struct dpu_meta_data`。“172 字节”的说法是错的。
3. 元数据里带着整套 DFS 参数：分区边界、各区缩放比和块大小 [确认]。所以 AP 可以逐帧改变分区，这是推测，因为采用元数据的动作在硬件里。
4. VstService 不读 json 里 `gp_pip.dfs` 下的 `xo0…yo5` 那组边界 [确认]。启动时写进硬件的默认分区来自 `bist.meta_enc.meta_data`，中心区是 1120×1152 像素，缩放比 1:1 [确认]。
5. 元数据带 CRC。算法是标准 CRC-32，覆盖第 4 到第 167 个元素，按 u16 小端序列化 [确认，4 组原厂预设复算一致]。硬件是否校验 [推测]。
6. 元数据在帧里的位置、每个值怎样由像素解出 [无证据]。
7. DPU 的图形通路里没有旋转或翻转的配置项 [推测]。左右眼的默认预设相同 [确认]。
8. DSI 链路只送三分量的画面，没有第四个通道 [确认]。Alpha 怎样放进画面 [无证据]。元数据解码和 Alpha 解码在硬件里是同一个可旁路的模块 [推测]。

## 2. VstService 实际读哪些 json 键

这一节先说清配置来源，因为 DPU json 里有很多键 VstService 根本不读。

`etc/daemon.json` 里 VstService 的命令行不带参数 [确认]。`VstService.cfg` 里有 `mipi-path=default-SL-SYBOE`，没有 `config-path` [确认]。配置路径的缺省值是 `default`，拼上 `/usr/bin/` 和 `_l.json`、`_r.json` [推测，由帮助文本和相邻字符串得出]。所以设备上生效的是 `default_l.json`、`default_r.json` 和 `default-SL-SYBOE_dsi.json`。

图形通路相关的三个模块读这些键：

| 模块 | 读的键（都在 `vivian_dpu_cfg` 下） | 证据 |
|---|---|---|
| `GpMdDec` | `pkg.metadata_lp`；`bist.meta_enc.meta_data`、`cfg_disable`、`use_preset`、`int_mask` | 构造函数和 `GpMdDec::initProps` [确认] |
| `GpDfs` | `gp_pip.dfs.enable`、`filter_type`、`weights_bicubic` 或 `weights_lanczos2` 或 `weights_lanczos3`、`start_thrs`、`ringbuf_num`、`bpc`、`degamma_lut`、`engamma_lut`；`pkg.metadata_lp`；`bist.meta_enc.meta_data` | 构造函数和 `GpDfs::initProps` [确认] |
| `DpuTop` | `common.top_mode`、`blend.mode`、`pkg.gp_in_wid`、`gp_in_hgt`、`gpdfs_out_wid`、`gpdfs_out_hgt` 等尺寸键、`pkg.metadata_lp` | `DpuTop::initProps` [确认] |

下面这些键名在 VstService 的只读数据里不存在，所以不会被读 [确认]：

- `gp_pip.dfs` 下的 `xo0…xo5`、`yo0…yo5`、`tcx_lut`、`tcy_lut`、`sfx_lut`、`sfy_lut`、`x_tile_num`、`y_tile_num`、`ho_unit`、`vo_unit`、`fs_mode`、`in_width`、`in_height`、`hor_offset`、`ver_offset`、`n_channels`
- 整个 `metadecoder` 段和 `metaencoder` 段，包括 `preset_metadata`
- `gp_pip.alf_dec` 和 `gp_pip.split`
- `pkg.alpha_bpc`、`pkg.dbg_bypass`、`pkg.excp_intr_en`

这些键应该是原厂算法模型用的 [推测]。json 里的 `common.comment` 列的也是模型的运行模式。读这些 json 的时候要先确认键有没有被 VstService 读，否则会把模型的参数当成设备的参数。

## 3. 每眼输入尺寸和左右拆分

| 项 | 值 | 证据 | 置信度 |
|---|---|---|---|
| DSI 接收的整帧 | 4160×2176 | DSI json `DsiRx.width`、`height` | 确认 |
| DSI 接收口数 | 2 | DSI json `DsiRx.port_num`，`mode` 为 3 | 确认 |
| 每个 DSC 画面 | 2080×2176，DSC 1.1，8 bpc，8 bpp，RGB，切片 1040×4 | DSI json `DsiRx.pps` 第一组，按 DSC PPS 字段解出 | 确认 |
| 每眼 DPU 输入 | 2080×2176 | DPU json `pkg.gp_in_wid`、`gp_in_hgt`，经 `vivianvst_dpu_pipeline_set_img_size` 的 `IMG_INST_GP_IN` 写入 | 确认 |
| 每眼 DFS 输出 | 3552×3840 | `pkg.gpdfs_out_wid`、`gpdfs_out_hgt`，`IMG_INST_DFS_OUT` | 确认 |
| DPU 实例数 | 2 | 设备树 `dpu@50200000`（id 0）和 `dpu@50360000`（id 1）；库里 `/dev/vivian_dpu0`、`/dev/vivian_dpu1` | 确认 |
| 眼的编号 | `VIVIANVST_DPU_EYE_TYPE_LEFT` = 1，`RIGHT` = 2 | VstService 调试信息 | 确认 |
| 左右眼的 DPU 配置 | `default_l.json` 和 `default_r.json` 只有相机网格文件名和 `pbp_pip.pac.bpc` 两处不同 | 两个 json 逐键比较 | 确认 |

拆分方式：4160 等于两个 2080，接收口是 2 个，每个 DSC 画面宽 2080。所以每个 DSI 口各带一眼的画面，各自是一个独立的 DSC 画面，分别进一个 DPU [推测]。接收口到 DPU 的连线在 `dsirx_ss` 硬件和内核驱动里，用户态没有相关配置。

- 哪个口或者哪一半对应左眼 [无证据]。
- 每眼是独立的 DSC 画面，所以 DSC 压缩不会让两眼在中缝处互相串色 [推测]。
- DPU 里没有按偏移裁出一眼的步骤。`hor_offset`、`ver_offset` 不被读，VstService 也没有导入 `vivianvst_dpu_dfs_set_initial_offset` [确认]。
- 设备树 `dsirx_ss` 节点的缺省尺寸是 4440×2292，和 json 不一致。运行时由 json 经 `dsi_mode_setting` 重设 [推测]。
- bypass 配置（`3552x3840_RGB-bypass_dsi.json`）里接收是 3552×3840、2 个口、每个 DSC 画面宽 1776。这时两个口各带半幅画面。所以“一个口等于一眼”只在 DPU 模式下成立 [推测]。

## 4. DFS

### 4.1 参数来源和写入路径

`GpDfs::initProps` 把 `bist.meta_enc.meta_data` 的 172 个数读成 172 个 u32。`GpDfs::validProps` 把它当作 `dpu_meta_data *` 传给 `vivianvst_dpu_dfs_cfg` [确认]。库从结构里取出下表的字段写进 DFS 寄存器，不做任何数值检查 [确认]。

| 寄存器偏移 | 内容 | 个数 | 库里的处理 |
|---|---|---|---|
| 0x690 | `fs_mode` | 1 | 只取低 2 位 |
| 0x694 | `ho_uint` | 1 | 只取低 12 位 |
| 0x698 | `vo_uint` | 1 | 只取低 12 位 |
| 0x69c | `tcxo` | 5 | 原样 |
| 0x6b0 | `tcyo` | 5 | 原样 |
| 0x6c4 | `tcxi` | 32 | 原样 |
| 0x744 | `tcyi` | 32 | 原样 |
| 0x7c4 | `sfx` | 32 | 原样 |
| 0x844 | `sfy` | 32 | 原样 |

`vivianvst_dpu_dfs_cfg` 在 VstService 里只有这一处调用。`GpDfs::updateProps` 是空函数 [确认]。所以软件只在启动 DPU 时写一次分区，没有通过 RPC 更新分区的路径。

### 4.2 分区模型

下面的模型由 4 组不同的 5 区预设归纳出来，每组的数都满足下面的关系 [确认数值关系，推测硬件按此执行]。

- 每个方向最多 5 个区。`tcxo[k]` 是第 k 区在输出画面里的右边界，累计值，左边界从 0 开始。`tcyo` 同理。末项等于输出尺寸。
- `tcxi[k]` 是第 k 区在输入画面里的右边界，累计值。末项等于每眼输入尺寸。`tcyi` 同理。数组长 32，5 区预设只用前 5 个，其余是 0。
- `sfx[k]`、`sfy[k]` 是第 k 区的缩放比，Q12 定点，4096 表示 1:1。含义是每个输出像素对应多少个输入像素。1024 就是 AP 把这个区缩到四分之一，Vivian 再放大四倍。
- 三者的关系是：第 k 区的输入宽度乘 4096，等于输出宽度乘 `sfx[k]`。
- x 和 y 独立。5 个 x 区和 5 个 y 区交出 25 个矩形区，每个矩形区的水平缩放比取 `sfx`，垂直缩放比取 `sfy`。
- 区的宽度可以是 0。`mode9_l.json` 的预设里第 4 区宽度为 0，高清区偏向一侧 [确认]。所以分区不要求对称。

### 4.3 默认预设

`default_l.json` 和 `default_r.json` 的 `bist.meta_enc.meta_data` 相同 [确认]：

| | 第 0 区 | 第 1 区 | 第 2 区 | 第 3 区 | 第 4 区 |
|---|---|---|---|---|---|
| `tcxo` | 512 | 1216 | 2336 | 3040 | 3552 |
| `tcxi` | 128 | 480 | 1600 | 1952 | 2080 |
| `tcyo` | 640 | 1344 | 2496 | 3200 | 3840 |
| `tcyi` | 160 | 512 | 1664 | 2016 | 2176 |
| `sfx`、`sfy` | 1024 | 2048 | 4096 | 2048 | 1024 |

输出侧各区宽度是 512、704、1120、704、512，高度是 640、704、1152、704、640。中心区 1120×1152，缩放比 1:1。两侧是二分之一和四分之一。

`gp_pip.dfs` 下的那组边界是另一套数：`xo` 为 0/632/1068/2484/2920/3552，`yo` 为 0/800/1220/2620/3040/3840，中心区 1416×1400。同一段里的 `tcx_lut`、`tcy_lut` 末项是 2168 和 2220，也就是说这套数对应的输入是 2168×2220，和同一段里的 `in_width` 2080、`in_height` 2176 都对不上。这组键 VstService 不读（见第 2 节），所以在设备上任何情况下都不生效 [确认]。

计划表里列的第一项差异是“DPU json 的中心区是 1416×1400”。按上面的结果，1416×1400 来自没人读的键。Vivian 实际加载的默认中心区是 1120×1152。

### 4.4 分区模式和块大小

| 项 | 值 | 证据 | 置信度 |
|---|---|---|---|
| `fs_mode` 的宽度 | 2 位 | 库写 0x690 时取低 2 位 | 确认 |
| `fs_mode` = 2 | 5×5 分区 | 所有 5 区预设都是 2 | 确认 |
| `fs_mode` = 0 | 整幅一个缩放比 | `2220_2292_split_l.json` 的预设：`tcxo` 为 0/3552，`tcxi` 为 0/2220，`sfx[0]` 为 2560，正好是 2220/3552 的 Q12 值 | 推测 |
| `fs_mode` = 1、3 | 1 可能也是 5×5，3 可能是 32×32 | 库里有一组 VstService 不调用的旧接口，模式参数 1 是整幅，2 和 3 是 5×5，4 是 32×32。如果寄存器值等于参数减 1 就得到左边的对应 | 推测 |
| `ho_uint`、`vo_uint` | 111、120 | 所有自洽的预设相同。等于 3552/32 和 3840/32 | 确认 |
| 块的含义 | 输出画面均分成 32×32 块，每块 111×120 | `tcxi`、`sfx` 等数组长 32；旧接口断言 `(num_x == 32) && (num_y == 32)` | 推测 |

整幅模式下 `tcxo` 的写法是 0/3552，第一项是 0，和 5 区模式的写法不同。这种模式下各字段的确切含义 [推测]。5 区模式下 `ho_uint`、`vo_uint` 起什么作用 [无证据]。

### 4.5 查找表和插值

| 项 | 值 | 证据 | 置信度 |
|---|---|---|---|
| 滤波器枚举 | 0 双线性，1 双三次，2 Lanczos2，3 Lanczos3 | 调试信息 `VIVIANVST_DPU_SCALER_FILTER_*` | 确认 |
| 默认滤波器 | 3，Lanczos3 | `gp_pip.dfs.filter_type` | 确认 |
| VstService 接受的类型 | 1、2、3。其他值记 `GpDfs unsupported filter type` | `GpDfs::initProps` | 确认 |
| 权重表长度 | 双三次和 Lanczos2 是 65 项，Lanczos3 是 97 项 | `GpDfs::initProps` 的长度检查；json 的 `weights_*` | 确认 |
| 库要求的长度 | 97 个字 | `vivianvst_dpu_dfs_set_sc_lut` 的断言 `VIVIANVST_DPU_DFS_SC_LUT_DWORDS == dwords` | 确认 |
| 权重的定点格式 | 65535 表示 1.0，有负值 | json 的 `weights_lanczos3` | 确认 |
| 相位数 | 每像素 32 个相位，表里存半边核。97 等于 3×32+1 | 由表长推出 | 推测 |
| 位深 | `gp_pip.dfs.bpc` 只能是 8 或 10，默认 8 | `GpDfs::initProps` | 确认 |
| 去伽马表 | 256 项，8 位进 10 位出 | `degamma_lut`，`vivianvst_dpu_dfs_set_degamma_lut` | 确认 |
| 加伽马表 | 1024 项，10 位进 8 位出 | `engamma_lut`，`vivianvst_dpu_dfs_set_engamma_lut` | 确认 |
| 默认伽马表的内容 | 近似线性，去伽马是乘 4，加伽马是除 4 | 两张表的首尾数值 | 确认 |
| 处理顺序 | 去伽马，缩放，加伽马 | 由表的位深推出 | 推测 |
| 起始阈值 | 580 | `gp_pip.dfs.start_thrs`，`vivianvst_dpu_dfs_set_start_threshold` | 确认 |
| 行缓冲行数 | 默认 json 里没有 `ringbuf_num` 这个键 | `vivianvst_dpu_dfs_set_ringbuf_line_num` | 确认有此参数，取值无证据 |

库只接受 97 项的表，所以实际能用的只有 Lanczos3 [推测]。默认伽马表是线性的，参考解码器在默认配置下可以不做伽马。

下面这些 [无证据]：每个输出像素的采样位置怎样取整；核在区的边界处怎样处理，是跨区取样还是截断；画面边缘怎样补边；四个通道是否用同一个核。B16 需要按算法预先定义误差范围，这些地方只能先按实验格式自定。

### 4.6 运行时会不会被每帧的元数据覆盖

软件侧能确认的有三点：

- 分区寄存器和解码器预设来自同一个 json 列表，都在启动 DPU 时写一次 [确认]。
- 软件没有读取帧内元数据的代码，也没有运行中更新分区的路径 [确认]。
- 解码器的控制寄存器 0x7940 有两个开关位，VstService 里对应的成员叫 `mCfgDisable` 和 `mUsePreset`，json 键是 `cfg_disable` 和 `use_preset`。默认 json 里没有这两个键，构造函数里的初值都是 0 [确认]。

由开关位的名字推出：两个位都是 0 时，硬件解出每帧的元数据并用它配置 DFS，覆盖启动时写入的分区。`use_preset` 置 1 时改用预设。`cfg_disable` 置 1 时解出的元数据不去配置下游 [推测]。

`pkg.metadata_lp` 非 0 时，VstService 不配置解码器，并把 `vivianvst_dpu_pipeline_set_metadata_lp` 置真 [确认]。这时分区只来自启动时写入的预设 [推测]。`metadata_lp` 为 1 的配置大多是 `top_mode` 为 3 的自测配置。默认配置里它是 0。

所以对“json 里的默认边界什么时候生效”的回答是：`gp_pip.dfs` 下的那组边界从不生效。`bist.meta_enc.meta_data` 里的分区在启动后生效，直到硬件采用了一帧有效的帧内元数据为止 [推测]。没有有效元数据时是否一直停在预设上 [推测]。

## 5. 帧内元数据

### 5.1 结构

`struct dpu_meta_data`，定义在 `vivianvst.h` 第 535 行，VstService 的调试信息里有完整布局 [确认]。下表的下标是元素下标，每个元素在结构里是一个 `uint32_t`。

| 下标 | 字段 | 个数 | 含义 | 置信度 |
|---|---|---|---|---|
| 0 | `start_info[0]` | 1 | 起始标记，所有预设里都是 240 | 取值确认，作用推测 |
| 1 | `start_info[1]` | 1 | 所有预设里都是 0 | 取值确认，作用无证据 |
| 2 | `start_info[2]` | 1 | CRC 的低 16 位 | 确认，见 5.4 |
| 3 | `start_info[3]` | 1 | CRC 的高 16 位 | 确认 |
| 4 | `dpu_mode` | 1 | 默认预设是 1 | 含义无证据 |
| 5 | `gp_mode` | 1 | 默认预设是 1，另有预设是 3 或 0 | 含义无证据 |
| 6 | `fs_mode` | 1 | 分区模式，见 4.4 | 确认 |
| 7 | `bmw_mode` | 1 | 默认预设是 0 | 含义无证据 |
| 8 到 11 | `dpu_info[0..3]` | 4 | 所有自洽的预设里都是 0 | 含义无证据 |
| 12、13 | `dpu_info[4..5]` | 2 | 每眼输入宽、高。默认 2080、2176 | 确认，在 DFS 打开的配置里和 `pkg.gp_in_*` 及 `tcxi`、`tcyi` 末项一致 |
| 14、15 | `dpu_info[6..7]` | 2 | DFS 输出宽、高。3552、3840 | 确认 |
| 16、17 | `dpu_info[8..9]` | 2 | 相机通路输入宽、高。2720、3056 | 推测，和 `pkg.cp_in_*` 一致 |
| 18 到 25 | `dpu_info[10..17]` | 8 | 默认预设里是四对 3552、3840 | 推测是后级各段的尺寸 |
| 26、27 | `dpu_info[18..19]` | 2 | 默认预设里是 1184、1280，等于输出的三分之一 | 推测是录屏缩放输出 |
| 28 | `ho_uint` | 1 | 水平块大小，111 | 确认 |
| 29 | `vo_uint` | 1 | 垂直块大小，120 | 确认 |
| 30 到 34 | `tcxo[5]` | 5 | 输出侧 x 边界 | 确认 |
| 35 到 39 | `tcyo[5]` | 5 | 输出侧 y 边界 | 确认 |
| 40 到 71 | `tcxi[32]` | 32 | 输入侧 x 边界 | 确认 |
| 72 到 103 | `tcyi[32]` | 32 | 输入侧 y 边界 | 确认 |
| 104 到 135 | `sfx[32]` | 32 | x 缩放比，Q12 | 确认 |
| 136 到 167 | `sfy[32]` | 32 | y 缩放比，Q12 | 确认 |
| 168 | `end_info[0]` | 1 | 结束标记，所有预设里都是 240 | 取值确认，作用推测 |
| 169 到 171 | `end_info[1..3]` | 3 | 所有预设里都是 0 | 取值确认，作用无证据 |

字段名 `ho_uint`、`vo_uint` 是原样照抄，原厂头文件里就是这个拼法。

DFS 寄存器只用到 `fs_mode`、`ho_uint`、`vo_uint` 和六个数组（见 4.1）。`dpu_mode`、`gp_mode`、`bmw_mode` 和 `dpu_info` 软件不用，只跟着整个结构进了解码器预设 [确认]。

### 5.2 结构大小、元素个数和实际读取长度

| 量 | 值 | 证据 |
|---|---|---|
| 元素个数 | 172 | `GpMdDec::initProps` 和 `GpDfs::initProps` 都要求 json 列表正好 172 项，否则记 `Invalid metadata length(%d)` 并返回 -1 |
| `struct dpu_meta_data` 的大小 | 688 字节，172 个 u32 | 调试信息 `DW_AT_byte_size` 为 0x2b0 |
| 解码器预设在 VstService 里的类型 | `std::vector<unsigned short>`，172 个 u16 | `GpMdDec::mPresetMd` 的类型 |
| 库实际拷贝的预设长度 | 344 字节 | `vivianvst_dpu_md_set_preset` 里 `memcpy` 的长度是 0x158 |
| 写进寄存器的长度 | 86 个 32 位字，从 0x7948 起 | 库里预设的发射函数，字数 0x56 |
| 自测编码器接受的长度 | 86 个字，344 字节 | `vivianvst_dpu_bist_set_metaenc` 的断言 `num == 86` |

以上都是 [确认]。两份旧笔记里，“172 个 u16”对解码器预设成立，“172 字节”不成立。结构本身是 172 个 u32，但所有预设里的值都不超过 16 位，解码器和编码器两头用的都是 u16 形态。所以每个元素在链路上的有效宽度是 16 位 [推测]。

`vivianvst_dpu_md_set_preset` 的原型把参数写成 `uint32_t *`，实际传进去的是 u16 数组，拷贝长度也是按 u16 算的。看原型会误以为是 172 个 u32。

json 里的值如果超过 16 位，`GpMdDec` 存进预设时截成低 16 位，`GpDfs` 保留完整的 32 位值 [确认]。

### 5.3 字节序

- 预设在内存里是 u16 小端。写寄存器时每个 32 位字装两个元素，偶数下标在低 16 位，奇数下标在高 16 位 [确认，由小端机器上的 `memcpy` 得出]。
- CRC 按 u16 小端序列化才对得上，按大端或按 u32 都对不上 [确认]。
- 元素在像素里按什么位序、字节序排列 [无证据]。

### 5.4 校验

`start_info[2]` 和 `start_info[3]` 是一个 CRC-32 的低 16 位和高 16 位。算法是标准 CRC-32，和 zlib 的 `crc32` 相同。覆盖范围是第 4 到第 167 个元素，共 164 个，每个元素按 u16 小端序列化，共 328 字节。首尾的 `start_info` 和 `end_info` 不参与。

证据：原厂 json 里一共有 4 组这两个字不为 0 的预设（`default`、`mode9` 一族、`2220_2292_split`、`2220_2292_split_dfs`），按上面的算法复算全部吻合。换成其他覆盖范围、其他序列化方式或其他常见 CRC 变体都不吻合 [确认]。

另外有几组预设这两个字是 0，分区内容是有效的（例如 `mode5` 和 `vr_no_dfs`）。VstService 加载它们时不做任何检查。所以软件不验 CRC，也不查首尾标记 [确认]。

硬件解码器是否验 CRC、是否查首尾标记 [推测会验]。CRC 字为 0 是否表示“不校验” [无证据]。

还有一组预设被 `autoswitch` 等十几个配置共用，首尾标记之间全是不成结构的测试数。选用这些配置时 VstService 也会原样把它写进 DFS 寄存器 [确认]。归纳结构时没有用这一组。

### 5.5 解码器的配置

`GpMdDec::validProps` 依次调用 [确认]：

1. `vivianvst_dpu_md_enable(handle, true)`
2. `vivianvst_dpu_md_set_dec_err1(handle, cfg_disable != 0, use_preset != 0, int_mask)`，写寄存器 0x7940：第 0 位是 `cfg_disable`，第 1 位是 `use_preset`，第 2 到 4 位是 `int_mask` 的低 3 位
3. `vivianvst_dpu_md_set_preset(handle, 预设)`，写 0x7948 起的 86 个字

默认配置下三个值都是 0。`int_mask` 有 3 位，推测对应三种解码错误的中断屏蔽 [推测]。寄存器名里的 `dec_err1` 说明硬件有解码错误的概念 [推测]。

`GpMdDec::updateProps` 是空函数，AP 不能通过 RPC 改预设 [确认]。

### 5.6 在帧里的位置和像素编码

元数据在帧里的位置 [无证据]。每个值怎样由像素解出 [无证据]。Vivian 侧只有下面这些旁证：

- DSI 接收高度是 2176，等于每眼输入高度。`tcxi`、`tcyi` 的末项是 2080 和 2176，DFS 把整幅 2080×2176 都当作图像。所以元数据不在图像之外的附加行或附加列里，而是占用图像内部的像素 [推测]。
- 画面经过 8 bpp 的 DSC 有损压缩。元数据要能在压缩后解出来，编码必须有冗余 [推测]。
- 两个 DPU 各有一个解码器和一份预设。所以每眼的画面各带一份元数据 [推测]。
- 模型用的 `metaencoder` 段写着宽 2080、高 2176、`bpc` 8、`channels` 3。`bist.meta_enc.bpc` 是 8。这说明编码对象是整幅 8 位三通道图像，不说明位置。
- DPU 硬件里有自测用的元数据编码器（`vivianvst_dpu_bist_enable_metaenc`、`vivianvst_dpu_bist_set_metaenc`）。在真机上让它出图，再用 DPU 的内存转储功能抓下图形通路的输入，就能直接看到像素布局。这需要真机。

### 5.7 元数据无效时的行为

硬件怎样判定无效、判定后做什么 [无证据]。软件侧能确认的只有 DPU 异常事件的处理，在 `VstService::processDpuEvent` 里 [确认]：

- 事件的类型字段为 0xFFFFFFFF 时是异常事件，带两个状态字 `exp0`、`exp1`（`struct vivian_dpu_event` 的同名成员）。
- `exp0` 和 0x60007FBF 相与后不为 0，或者 `exp1` 不为 0，就上报。
- `exp0` 等于 0x1 报 `VST_DPU_ERR_GP_DFS_FAILED`，0x2 报 `VST_DPU_ERR_GP_BMW_FAILED`，0x10 或 0x20 报 `VST_DPU_ERR_CP_BMW_FAILED`，0x40000000 和 0x80000000 是屏端下溢和上溢，其他值报 `VST_DPU_ERR_UNKNOWN`。
- 上报后转储现场，然后调用 `StopVst` 停掉显示。

元数据解码错误对应哪一个异常位 [无证据]。如果它落在被上报的位里，结果是显示被停掉 [推测]。如果硬件改用预设继续出图，软件不会知道 [推测]。

VstService 里有一条日志 `metadata is invalid! magic`。它说的是相机网格队列的 `MeshMetaData`，和帧内元数据无关，不要混淆 [确认]。

## 6. 旋转和方向

| 项 | 结果 | 证据 | 置信度 |
|---|---|---|---|
| 旋转、翻转、镜像的配置项 | 没有 | VstService 的只读数据、库、libdsi 的字符串里都没有相关字样；所有 DPU json 和 DSI json 的键名里没有；设备树里没有；`dpu_meta_data` 没有相关字段 | 确认没有配置项 |
| DFS 的方向 | 输入的 x 对输出的 x，y 对 y，逐区轴对齐缩放 | 第 4 节的分区模型 | 推测 |
| 左右眼是否互为镜像 | 默认预设左右眼相同，而且本身左右对称 | `default_l.json` 和 `default_r.json` 的预设逐项相同 | 确认 |
| 输入和输出的长宽关系 | 输入 2080×2176 和输出 3552×3840 都是高大于宽，DFS 前后不换轴 | 第 3 节 | 确认 |
| 图形网格变形 | 默认关闭 | `gp_pip.bmw.enable` 为 0，`GpBmw` 构造函数读这个键 | 确认关闭 |

DSI json 里的 `pin_swap` 是通道引脚的交换，和画面方向无关 [推测]。

图形网格变形如果打开，可以实现任意几何变换，包括旋转 [推测]。AP 可以在运行中更新这张网格（`VstDpuDevice::updateGpMeshProps`）。这条路径这次没有展开。

所以 DPU 图形通路在默认配置下不旋转也不翻转画面 [推测]。AP 送来的画面相对于场景是否已经旋转过 [无证据]。屏本身的扫描方向由屏的初始化命令决定，这次没有查 [无证据]。

## 7. Alpha

能确认的事实：

- DSI 链路上的 DSC 画面是 8 bpc 的 RGB 三分量（PPS 里 `convert_rgb` 为 1）。链路上没有第四个通道 [确认]。
- DPU 内部有单独的 Alpha 平面。证据是中断 `DPU_INTR_ALPHA_WR_DDR_DONE`、内存通路来源 `VIVIANVST_DPU_DDR_PATH_SRC_GP_ALPHA`、转储类型 `VIVIANVST_DPU_PIPELINE_DUMP_GPALF` [确认]。
- 可旁路的硬件模块表里有 `VIVIANVST_DPU_IP_TYPE_B_GP_ALPHADEC`，是第 8 位 [确认]。
- `GpMdDec::getIpMsk` 返回的正是第 8 位，模块表里也没有单独的元数据解码器 [确认]。`GpDfs::getIpMsk` 在 `metadata_lp` 为 0 时返回 DFS、DFS 行缓冲和这个第 8 位三者之和 [确认]。也就是说 VstService 里的元数据解码模块对应的硬件模块就是这个 Alpha 解码器 [推测]。
- 混合模式由 `blend.mode` 经 `vivianvst_dpu_pipeline_set_blend_mode` 设置，默认是 2，枚举是 `BLEND_MODE_0` 到 `BLEND_MODE_3` [确认]。各模式的含义 [无证据]。
- 硬件有自测用的 Alpha 发生器，出棋盘格（`vivianvst_dpu_bist_enable_alfenc`、`vivianvst_dpu_bist_set_alpha_chess`、`vivianvst_dpu_bist_set_alpha_bpc`）[确认]。

由此推出：Alpha 和元数据一样，是藏在 RGB 画面里送过来的，由同一个硬件模块在 DFS 之前或同时解出 [推测]。

模型用的键（VstService 不读）给出两种拆法 [推测，只能说明原厂模型的设计]：

- `gp_pip.alf_dec`：在 2080×2176 上，输入四通道，输出三通道加 Alpha。默认 json 里 `enable` 是 0。
- `gp_pip.split`：在 3552×3840 上，输入四通道，输出三通道加 Alpha。默认 json 里 `enable` 是 1。配合 `gp_pip.dfs.mode` 为 `argb`、`n_channels` 为 4，意思是 DFS 带着四个通道一起缩放，缩放之后再拆出 Alpha 送去和相机画面混合。

下面这些 [无证据]：Alpha 在 2080×2176 的画面里占哪些像素；是每像素一个值还是降采样；位深是多少（模型键 `pkg.alpha_bpc` 是 8）；`gp_mode` 是否选择 Alpha 的传法；Alpha 是否预乘。

## 8. 合成样本

脚本是 `research/reverse-engineering/b15/vivian_dfs_samples.py`，只用标准库。

```bash
python3 research/reverse-engineering/b15/vivian_dfs_samples.py --selfcheck
```

```bash
python3 research/reverse-engineering/b15/vivian_dfs_samples.py --out DIR
```

不给 `--out` 时写到新建的临时目录。每个样本输出 u16 小端和 u32 小端两种字节串，另有一个 `manifest.json` 列出元素、参考校验器的结论和下表的说明。

样本是实验格式。它只到元数据结构这一层，不是一帧画面，因为像素载体没有证据（见 5.6）。样本完全由脚本按参数算出。默认分区是脚本自选的一组数（输出侧 x 方向各区宽 448、800、1056、800、448，y 方向 576、800、1088、800、576），故意不取原厂预设的边界。

Vivian 侧有两条路径会碰到元数据：一是作为 json 预设被 VstService 加载，这条路径软件行为可以确认。二是作为帧内元数据被硬件解码，这条路径只能推测或没有证据。

| 类别 | 样本 | 内容 | 作为 json 预设 | 作为帧内元数据 |
|---|---|---|---|---|
| 最小有效 | `valid_min` | 5×5 分区，2080×2176 到 3552×3840，标记和 CRC 齐全 | 两个模块都接受，写入解码器预设和 DFS 寄存器 [确认] | 推测被采用并覆盖预设的分区 |
| 截断 | `trunc_171` | 少最后一个元素 | 两个模块都记 `Invalid metadata length` 并返回 -1 [确认]。DPU 属性初始化失败 [推测] | 无证据 |
| 截断 | `trunc_no_end` | 缺 `end_info`，168 个元素 | 同上 | 无证据 |
| 截断 | `trunc_172_bytes` | 只有 172 字节，即 86 个元素，在 `tcyi` 中途截止 | 同上 | 无证据 |
| 越界 | `oob_out_right` | `tcxo` 末项超出输出宽度 | 软件不查，原样写入 [确认] | 无证据 |
| 越界 | `oob_in_right` | `tcxi` 末项超出每眼输入宽度 | 同上 | 无证据 |
| 越界 | `oob_non_monotonic` | `tcyo` 不单调 | 同上 | 无证据 |
| 越界 | `oob_sf_zero` | 中心区 `sfx` 为 0 | 同上 | 无证据 |
| 越界 | `oob_sf_gt_one` | `sfy[0]` 为 8192 | 同上 | 无证据 |
| 越界 | `oob_fs_mode` | `fs_mode` 为 7 | DFS 寄存器收到 3，预设里保留 7 [确认] | 无证据 |
| 越界 | `oob_wide_value` | 一个元素超出 16 位 | 预设截成低 16 位，DFS 寄存器收到完整值，两处不一致 [确认] | 无证据 |
| 校验错 | `bad_crc` | CRC 翻转一位 | 软件不验，照常写入 [确认] | 推测被硬件拒绝 |
| 校验错 | `bad_end_mark` | 尾标记清零 | 软件不查，照常写入 [确认] | 无证据 |

越界值写进寄存器之后硬件怎样处理 [无证据]。软件侧已知的唯一反应是 DPU 报出异常后停掉显示（见 5.7）。

“校验错”这一类是任务要求的三类之外加的，因为 B16 要求能检出损坏的元数据。

脚本里的参考校验器是给 B16 用的实验规则。其中只有“元素个数必须是 172”和“`fs_mode` 只有 2 位”在 Vivian 侧软件里有对应检查。其余规则（标记、CRC、单调、边界末项等于尺寸、缩放比范围）是按第 4、5 节的模型自定的，硬件是否这样检查没有证据。校验器只处理 5×5 分区，整幅模式的预设会被它判为无效。按这些规则，原厂的 4 组 5 区预设除 CRC 字为 0 的以外都能通过校验。

## 9. `display-notes.md` 第 3 节需要更正的地方

旧笔记没有改动，这里列出不一致的地方。

1. 3.2 节写“元数据 172 字节”。应为 172 个元素，u16 形态 344 字节，u32 形态 688 字节。
2. 3.2 节把 `xo = 0/632/1068/2484/2920/3552`、`yo = 0/800/1220/2620/3040/3840` 当作 DFS 的分区边界。这组键 VstService 不读，而且对应的是 2168×2220 的输入。设备上的默认边界见 4.3。
3. 3.2 节的“32×32 tile LUT”来自 `x_tile_num`、`y_tile_num`，这两个键也不被读。32 这个数在结构里以数组长度的形式存在，默认预设用的是 5×5。
4. 3.2 节写“Lanczos/bicubic”。默认是 Lanczos3，而且库只接受 97 项的表。
5. 3.2 节把 `split（RGBA→RGB+alpha）` 列为管线的一步。`gp_pip.split` 的键 VstService 不读，这一步只能算推测。
6. 3.2 节把 `metadecoder` 段当作元数据解码器的配置。VstService 读的是 `bist.meta_enc`。`metadecoder.preset_metadata` 里的数（例如 888×960）是模型的测试数据。
7. 3.2 节整节标的是 [确认]。上面几条说明其中一部分只是 json 里有这些键，不等于设备在用。

另外发现 `mts_dsitxperf_l.json`、`mts_dsitxperf_r.json` 和 `mts_dsitxperf_dsi.json` 不是合法的 json，解析会失败。它们是产线测试配置，不影响默认路径。

## 10. 置信度汇总

| 内容 | 确认 | 推测 | 无证据 |
|---|---|---|---|
| 每眼输入尺寸和拆分 | 整帧 4160×2176，2 个口，每个 DSC 画面 2080×2176，每眼输入 2080×2176，输出 3552×3840，两个 DPU | 每个口各带一眼；两眼之间没有 DSC 串色 | 哪个口或哪一半是左眼 |
| DFS 分区 | 参数来源、寄存器布局、默认预设的边界和缩放比、Q12 定点、`xo/yo` 那组键不生效、块大小 111×120 | 分区模型在硬件里的执行方式；`fs_mode` 0、1、3 的含义；32×32 模式 | 5 区模式下块大小的作用 |
| DFS 插值 | 滤波器枚举、默认 Lanczos3、表长、权重定点格式、伽马表尺寸和默认内容 | 32 相位半边核；去伽马后缩放再加伽马；只有 Lanczos3 可用 | 采样位置取整、区边界和画面边缘的处理、行缓冲行数 |
| 运行时覆盖 | 软件只在启动时写一次分区；没有软件更新路径；两个开关位默认是 0 | 硬件用帧内元数据覆盖预设；`use_preset`、`cfg_disable`、`metadata_lp` 的作用 | 没有有效元数据时的确切行为 |
| 旋转和方向 | 没有旋转类配置项；左右眼预设相同；网格变形默认关闭 | DPU 默认不旋转不翻转 | AP 送来的画面是否已旋转；屏的扫描方向 |
| 元数据结构 | 172 个元素的完整布局和字段名；344 和 688 两个长度；86 个字；内存里 u16 小端；CRC 算法和覆盖范围；软件不校验 | 起止标记的作用；`dpu_info[8..19]` 的含义；硬件验 CRC；链路上每元素 16 位 | `dpu_mode`、`gp_mode`、`bmw_mode`、`dpu_info[0..3]` 的含义；CRC 为 0 的含义 |
| 元数据在帧里的位置和像素编码 | 无 | 在图像内部；编码有冗余；每眼各带一份 | 位置、每个值怎样由像素解出、像素里的位序 |
| 元数据无效时的行为 | DPU 异常事件的分类和停显示的流程 | 解码错误可能走这条路径，也可能改用预设 | 判定条件、对应的异常位、硬件的实际反应 |
| Alpha | 链路只有三分量；DPU 内部有 Alpha 平面；元数据解码模块对应的硬件模块是 Alpha 解码器；混合模式可配 | Alpha 藏在 RGB 画面里；模型的两种拆法 | Alpha 占哪些像素、位深、是否预乘、混合模式的含义 |

需要真机或原厂样本才能确认的事：

1. 元数据和 Alpha 在 2080×2176 画面里的像素布局。最直接的办法是抓一帧 AP 送出的画面，或者在真机上让 DPU 的自测编码器出图再转储。
2. 硬件是否校验 CRC 和标记，校验失败时是沿用上一帧、改用预设还是报异常。
3. 每帧元数据是否真的覆盖分区。在真机上改变注视点或分区后读回 0x69c 起的 DFS 寄存器即可判断。
4. Lanczos3 在区边界和画面边缘的处理，以及输出的逐像素数值。需要一对输入和输出的转储。
5. 哪个 DSI 口对应左眼。
6. `dpu_mode`、`gp_mode`、`bmw_mode` 的取值含义。

不需要真机但这次没做的事：查 Vivian 内核镜像里 DPU 驱动的异常中断位名字，可能给出解码错误对应的位。它不在这次允许的文件清单里。
