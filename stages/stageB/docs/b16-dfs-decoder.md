# B16 DFS 参考解码器

状态：2026-12-12。照 Vivian 侧格式记录写的独立 CPU 参考解码器，已接进模型的眼后端。

2026-12-15 补：M2 已在模拟环境通过。和 B17 的编码器在窗口、租约两条路径上对接成功，各 8 个用例；载体层两边同源，不算独立验证（见 [ROADMAP](../../../ROADMAP.md)）。

代码：`userspace/dfs/`（参考解码器）、`qemu/overlay/hw/misc/vivian/vivian-eyes-dfs.c`（模型里的第二份实现）。
相关：`docs/display-plan.md` 行 B16、`docs/b11-frame-interface.md`（帧抽头与帧号标记带）、`docs/b13-eye-backend.md`（眼后端）、`docs/b15-comparison.md`（两侧记录的对比）。

## 1. 三层，以及每层的证据分量

解码分三层，**三层的证据分量不一样，不要混着说**：

| 层 | 做什么 | 证据来自 | 和编码器对上说明什么 |
|---|---|---|---|
| 1 载体层 | 像素 → 172 个元素 | **AP 侧**：`docs/b15-comparison.md` 的"载体层"一节。Vivian 侧记录 §5.6 明确说"元数据在帧里怎样放进像素"**没有证据** | **不算独立验证**。编码器（B17）照的是同一份 AP 侧材料，同源。对上只说明两边都照着同一份材料实现对了 |
| 2 结构层 | 172 个元素 → 字段 + 校验 | **Vivian 侧**：§5.1 结构、§5.2 元素个数、§5.4 CRC、§4.4 fs_mode | 有意义的交叉验证 |
| 3 展开层 | 按分区把 2080×2176 展开成 3552×3840 | **Vivian 侧**：§4.2 分区模型、§4.3 默认预设、§4.5 滤波器、§6 无旋转 | 有意义的交叉验证 |

本模块没有读、也不会读 AP 侧那份格式记录（`b15-dfs-ap-side.md`、`b15/ap_dfs_samples.py`），也没有读合成器正在写的 `compositor/docs/07-dfs-encode.md` 和它的编码器代码。唯一的例外就是上表第 1 层，它在 `params/vivian-side.params` 里每个键的 `.source` 行上都写明了出处。

这条规定是代码里强制的，不是口头约定：见 §3。

这份文档描述的是**本项目自己实现的一个格式解释**。记录里没有的地方都标成"实验格式"，并且在参数文件里写明。

## 2. 入口：DPU 链路、unfold 级与新属性

模型侧的属性，**全部默认关闭，不带这些属性时行为和 B13/B14 完全一样**：

| 属性 | 取值 | 默认 | 含义 |
|---|---|---|---|
| `frame-eye-link` | `bypass` \| `dpu` | `bypass` | `bypass` 是 B13 的老路径。`dpu` 按 B16 的几何切左右眼再交给 unfold 级 |
| `frame-eye-unfold` | `passthrough` \| `dfs` | `passthrough` | `passthrough` 是裁剪拷贝；`dfs` 是本阶段实现的 DFS 展开（只在 `link=dpu` 下有意义） |
| `frame-eye-dfs-row` | `top` \| `bottom` | `top` | 元数据行在首行还是末行。**假设**，两侧记录都没有证据 |
| `frame-eye-dfs-invalid` | `preset` \| `refuse` \| `hold` | `preset` | 元数据无效时的行为。**假设**，见 §4 |

几何（帧尺寸，不是格式数值）：输入 4160×2176 → 左右各 2080×2176 → 每眼面板 3552×3840；`dpu` 模式下不写 `frame-eye-panel` 就用 3552×3840。输入帧不是 4160×2176 时记一条
`X frame eyes-geom why=unexpected got=<WxH> want=4160x2176 n=<次数>`（只记一次），**不拒帧**。

每解一眼记一条证据行：

```
S frame dfs eye=L zones=frame|preset|hold issues=<n> redundancy=<n> crc=<读到>/<算出>
X frame dfs why=invalid eye=L issues=<n> action=refuse        # 只在拒帧时
```

`eyes dfs` 这个 hook 命令返回计数：`dfsrow= dfsinvalid= dfsframe= dfspreset= dfshold= dfsrefuse= dfsredundancy=`；不带 `unfold=dfs` 时返回 `ok dfs=off`。

### 两份实现，故意不共用代码

- `userspace/dfs/` 是**参考解码器**：照记录写的那一份，三种滤波器、全部参数、全部检查项。
- `vivian-eyes-dfs.c` 是**模型里的第二份实现**：只做 nearest 取样和 fs_mode=2 的 5×5 分区，为的是模型在 `dpu` 模式下能真的出面板。

两份不共用一行代码。这样两边对上是一次检查；如果共用，共用的 bug 就对不出来了。模型那份**不是画质模型**：记录自己的默认滤波器是 Lanczos3（§4.5），模型只做几何。

## 3. 参数模型与来源标注（要求 7）

`userspace/dfs/params/*.params` 是 `key = value` 文本，每个值**必须**跟一行来源标注，否则加载器拒绝整个文件：

```
preset.tcxo = 512 1216 2336 3040 3552
preset.tcxo.source = 4.3 (default_l.json / default_r.json ...) [确认]

carrier.row = top
carrier.row.assumed = 1
carrier.row.note = 实验格式. Neither record says whether ...
```

`.source` 写的是 **Vivian 侧记录的节号**（载体层那几个键例外，写的是 `docs/b15-comparison.md 载体层` 并注明 AP 侧同源）；记录里没有的值只能写 `.assumed = 1`，并在 `.note` 里写"实验格式"。只有 `record =` 这一行是记账，不算值。

`params/vivian-side.params` 现在是 **35 个值：21 个有记录节号，14 个是假设**（`--dump` 末行打印这三个数，自测核对）。另一份 `params/selftest.params` 是**编造的缩小几何**（帧 2752×64、眼 1376×64、面板 2064×96），文件头就写明 "INVENTED NUMBERS. NOT A FORMAT DESCRIPTION."，只为了让控制点能手算。

### 各参数一览

| 参数 | 值 | 出处 |
|---|---|---|
| `in.w` / `in.h` | 4160 / 2176 | §3 DSI json [确认] |
| `eye.w` / `eye.h` | 2080 / 2176 | §3 `pkg.gp_in_wid/hgt` [确认] |
| `panel.w` / `panel.h` | 3552 / 3840 | §3 `pkg.gpdfs_out_wid/hgt` [确认] |
| `eye.right_first` | 0 | **实验格式**（§3 说哪一半是左眼无证据） |
| `rotation` | 0 | §6：DPU 图形路径里没有任何旋转/翻转配置项 [确认]。帧是否已被 AP 旋转过无证据，所以仍留成参数 |
| `carrier.pixels` / `bits_per_px` / `x_left` / `x_right` / `b_redundancy` | 1376 / 2 / 0 / 2080 / 1 | `b15-comparison.md` 载体层（**AP 侧同源**） |
| `carrier.row` | `top` | **实验格式** |
| `carrier.hi` / `carrier.lo` | 128 / 127 | **实验格式**，判决阈值，见 §6 |
| `check.count` | 开 | §5.2（两处 initProps 都要求正好 172 个元素）[确认] |
| `check.crc` | 开 | §5.4（算法确认；硬件是否校验是推测——记录明确说软件不校验） |
| `check.fs_mode` | 开 | §4.4（库把 fs_mode 掩成低 2 位）[确认] |
| `check.markers` / `monotonic` / `last_equals_size` / `sf_range` / `zone_consistency` / `16bit` | 开 | **实验格式**（都是本项目加的，记录没说硬件查这些） |
| `interp` | `nearest` | **实验格式**，见 §5 |
| `interp.zone_edge` | `truncate` | **实验格式**，见 §5 |
| `meta.invalid.action` | `preset` | **实验格式**，见 §4 |
| `preset.tcxo/tcxi/tcyo/tcyi/sfx/sfy` | 见下 | §4.3 开机预设 [确认] |
| `frame.mark_origin` | `bl` | 不是格式参数，是本项目自己的帧号标记带，见 §8。**假设**（按合成器的中期结果取值） |

§4.3 的开机预设（`default_l.json` / `default_r.json` 里同一份 `bist.meta_enc.meta_data`）：输出分区宽 512/704/1120/704/512、高 640/704/1152/704/640，中心 1120×1152 为 1:1，缩放比 1024/2048/4096/2048/1024（Q12，4096 = 1:1）。

## 4. 结构层：元数据与健壮性检查（要求 2）

结构（§5.1 [确认]）：172 个元素。u16 形式 344 字节，u32 形式 688 字节。0 首标记 240、1 零、2/3 CRC 低/高、4 dpu_mode、5 gp_mode、6 fs_mode、7 bmw_mode、8–27 dpu_info[20]（12/13 眼输入、14/15 DFS 输出、16/17 相机）、28 ho_uint=111、29 vo_uint=120、30–34 tcxo、35–39 tcyo、40–71 tcxi、72–103 tcyi、104–135 sfx、136–167 sfy、168 尾标记 240、169–171 零。

CRC（§5.4 [确认 算法]）：标准 zlib CRC-32，覆盖元素 4..167 按 u16 小端序列化后的 328 字节，低 16 位放元素 2、高 16 位放元素 3。记录明确写着 **Vivian 侧软件既不校验 CRC 也不校验首尾标记**，所以"查 CRC"本身是本解码器的选择。

检查项按顺序，每条带自己的依据，解码器输出时打 `[确认]` 或 `[实验]`：

| 检查 | 依据 |
|---|---|
| 元素个数正好 172 | [确认] §5.2 |
| 元素不超过 16 位 | [确认] §5.2（u16 形式放不下） |
| 首尾标记都是 240 | [实验] |
| CRC 对得上 | [实验]（算法 [确认]，硬件是否查是推测） |
| fs_mode 只占 2 位 | [确认] §4.4 |
| fs_mode == 2（5×5） | [实验] |
| 每轴边界非递减 | [实验] |
| 末项等于尺寸 | [实验] |
| 缩放比在 (0, 4096]（零宽分区跳过） | [实验] |
| 分区自洽：`输出宽 × sf == 输入宽 × 4096` | [实验] §4.2 的关系式 |
| 元数据声明的尺寸和眼/面板一致 | [实验] |

### 记录自己的 13 个样本

`research/reverse-engineering/b15/vivian_dfs_samples.py` 的 13 个样本全部有预期结果并且测过（`selftest.py` §3，u16 和 u32 两种形式各跑一遍）：

| 样本 | 预期 | 实际 |
|---|---|---|
| `valid_min` | 通过 | 通过（两种形式都通过） |
| `trunc_171` / `trunc_no_end` / `trunc_172_bytes` | 元素个数不对 | 拒绝（171 / 168 / 86） |
| `oob_out_right` / `oob_in_right` | 末项不等于尺寸 | 拒绝 |
| `oob_non_monotonic` | 边界递减 | 拒绝 |
| `oob_sf_zero` / `oob_sf_gt_one` | 缩放比越界 | 拒绝（0 / 8192） |
| `oob_fs_mode` | fs_mode 超 2 位 | 拒绝 |
| `oob_wide_value` | 元素超 16 位 | u32 形式拒绝；**u16 形式检不出** |
| `bad_crc` | CRC 不对 | 拒绝 |
| `bad_end_mark` | 尾标记不对 | 拒绝 |

**`oob_wide_value` 的发现**：这个样本的值超过 16 位。载体层每个元素只有 16 位（1376 像素 × 2 位 ÷ 172），所以**这一类损坏根本不可能从像素里解出来**——只有拿到 u32 形式（寄存器 / `struct dpu_meta_data`）时才检得出。自测把这一点当成一条明确的断言测着，不是当成失败掩掉。为此 `PslCarrier.elem` 和校验函数都用 `uint32_t`，这样 u32 来源能把超宽值暴露出来。

### 无效元数据时怎么办（要求 1）

§5.7 说硬件怎样判定无效、判定后做什么**没有证据**；§4.6 推测开机预设在取到有效帧之前一直有效。所以做成三选一的参数，**默认值标成假设**：

- `preset`（默认）：用 §4.3 的开机预设出图，并把问题全部记下来；
- `refuse`：不出图；
- `hold`：沿用上一个有效帧的分区；没有上一帧就拒帧。

三种都把问题列表和 CRC 记进证据里，不会悄悄吞掉。

## 5. 展开层：取样规则与**预先写明**的误差范围（要求 4）

§4.5 说默认滤波器是 Lanczos3 [确认]，但**采样位置取整、区边界处理、画面边缘处理都没有证据**。所以先定一个确定的、能手算的实验规则（写在 `psl-dfs-unfold.c` 文件头，和这里一致）：

- **(a) 取样位置**：分区 k 内，输出像素中心 u + 0.5，输入位置
  `xf = tci[k-1] + (u + 0.5) × sf[k] / 4096 − 0.5`
  整数形式分子 `(2u+1) × sf[k]`、分母 `2 × 4096`。1:1 分区（sf = 4096）给出 `xf = u`，**整分区逐像素拷贝，零插值误差**。
- **(b) 区边界**：`truncate`（默认）把每个 tap 夹在本分区的输入矩形内；`cross` 夹到整只眼，允许核伸进邻区。两种都统计被夹的 tap 数（`clamped=`）。
- **(c) 画面边缘**：夹到边缘像素（不镜像、不加黑边）。
- **(d) 三个通道共用一个核。**

**误差范围，事先写明，事后没有调过**：

| 滤波器 | 误差范围 |
|---|---|
| `nearest`（默认） | 精确。每个输出像素就是某一个输入像素，`floor(xf + 0.5)`，可手算 |
| `bilinear` | 每轴两 tap，权重 1−frac 和 frac，double 累加、四舍五入：与实数双线性相差 **≤ 1 LSB**；1:1 分区上是恒等 |
| `lanczos3` | a=3 连续核、每轴 6 tap，按实际用到的权重和归一化（被夹的边缘仍是单位增益），double 累加、四舍五入、夹到 0..255。1:1 分区上核退化成 δ，**逐位恒等**；常数区**精确保持常数**。其他位置**没有可对的基准**：记录给了滤波器名字和 97 项表，但没给硬件的相位量化，所以这是一个**独立的 Lanczos3，不是 DPU 那一个的模型** |

§4.5 的 32 相半核表**没有复制**：用它需要原厂权重表，那是厂商文件。默认 gamma 表是线性的（§4.5），所以不做 gamma。

实测（`selftest.py` §5）：三种滤波器在 1:1 分区上都逐位恒等；lanczos3 在常数区偏差 0 像素；bilinear 在半采样位置与两邻居均值相差 ≤ 1 LSB；`truncate` 被夹的 tap 比 `cross` 多（11777 对 3626），两者都报出了数目。

## 6. 噪声：代替没有模拟的 DSC（要求 3）

链路上是 DSC 有损压缩，本项目没有模拟 DSC，用加噪代替：把元数据像素的标称 0/255 往中间推 N 个灰阶，看还能不能解出。判决阈值是 `carrier.hi = 128` / `carrier.lo = 127`（**实验格式**）：某通道 ≥ 128 算 1，≤ 127 算 0，夹在中间的算 ambiguous 并计数上报（本实现在 128 处落子，不静默）。

实测幅度（`selftest.py` §6）：

| 推进幅度 | 结果 |
|---|---|
| 16 / 64 / 100 / 127 | 仍然全部解出，CRC 通过 |
| 200（越过阈值） | **不**解出，明确拒绝，没有静默出错 |
| `hi=200 lo=55` | 1376 个载体像素全部被报成 ambiguous |

B 通道是冗余位：某个像素的 B 和两位的"与"不符时计 `redundancy_err` 并上报；`carrier.b_redundancy = 0` 可以停用。

## 7. 图案与手算控制点（要求 5）

`userspace/tools/dfs-patterns.py` 生成坐标网格、单像素脉冲、色条、左右眼纯色，并带 `decode-grid` / `crosstalk` / `selftest`（12 项，全过）。

缩小几何（`params/selftest.params`）上手算并核对过的控制点：

- x 分区 0 是 1/4 放大：面板 x=0..3 读输入 0，x=4 读输入 1，x=255 读输入 63；
- 1:1 中心分区 944 像素逐像素拷贝；
- 输入 (221,15) 的单像素脉冲**正好**落在面板 (565,31)，别处无亮点；
- 色条跨中心分区仍是色条，边界位置对得上；
- 左右眼纯色图：两块面板都没有对侧颜色（串眼 0）；
- `decode-grid` 两轴都递增，没有镜像。

真实尺寸（`params/vivian-side.params`，`selftest.py` §8）：4160×2176 → 3552×3840，元数据带 §4.3 的预设，走满 25 个分区矩形、13 639 680 次取样、0 个被夹 tap；1120×1152 的中心分区逐像素精确；x 分区 0 是 4 倍放大（面板 x 读输入 x//4）、分区 1 是 2 倍；右眼读的是帧的后 2080 列。

模型那一份（`qtest-vivian-eyes.py` §11）用同一套手算控制点核对：中心分区逐像素、分区 0 的 1/4 放大、脉冲落点、右眼取后半、证据行、三种 invalid 动作、`row=bottom`、以及坏元数据的四类。

**一个格式性质，不是 bug**：元数据行在画面里面（§5.6 推测），所以它落到的那些输出行（y 分区 0）带的是元数据图样，不是画面。自测把这一点当成断言测着（"只有 y 分区 0 的那几行被影响"）。

## 8. 帧号标记带与元数据行共存（要求 6）

帧号标记带是**本项目自己的东西**（`docs/b11-frame-interface.md` §3），不是格式的一部分。它占 64 个格、每格 8 像素，所以和元数据行可以共存，只要不在同一行：

- `frame-mark-origin=bl` + `frame-eye-dfs-row=top`：带在最后 8 行，元数据在首行；
- `frame-mark-origin=tl` + `frame-eye-dfs-row=bottom`：反过来。

两种都支持；第一种已在 qtest 里测过（带在 bl，帧号 4242 读出来，元数据仍从首行解出）。

**对接取值（2026-12-12）**：合成器会话的 DPU 编码器窗口目前出的是**元数据行在链路帧首行、帧号标记带在左下角、方格 8**。这是它的**中期结果**（完整回归当时还在跑），所以参考解码器的 `frame.mark_origin` 默认值取 `bl`（配 `carrier.row = top`），但**仍然标成假设**——元数据行在首行还是末行，两侧格式记录都没有证据，这只是两边约定的摆法。

模型侧的 `frame-mark-origin` 默认值**没有改**（仍是 `tl`，B11 的老行为）：改它会改变不带新属性时的行为。DPU 模式要跑这一对就显式写 `-device vivian-ep,...,frame-eye-unfold=dfs,frame-eye-dfs-row=top,frame-mark-origin=bl`。

## 9. 构建与自测

```
userspace/dfs/build.sh [build|test|all]
```

在 stage B 基础镜像里用 `gcc -O2 -std=c99 -Wall -Wextra -Werror -pedantic` 编译（不依赖宿主编译器），产物 `out/b16/psl-dfs-decode`，日志 `logs/b16-dfs-{build,test}.log`。`qemu/test/run-all.sh` 的 `b16-dfs` 步骤跑的就是它。（2026-12-13 起（M5.9，`6dca5ae`）`userspace/dfs/build.sh` 默认在 Builder VM 里构建和自测，`PSL_BUILD_BACKEND=docker` 才走上面的基础镜像；`psl build system` 里是 `stageb-dfs-decoder` 一步。）

命令行：

```
psl-dfs-decode --params <file> --dump                        # 参数与来源统计
psl-dfs-decode --params <file> --in <ppm> --left L --right R # 整帧解码
psl-dfs-decode --params <file> --meta-bin <blob> [--u32]     # 只验一份元数据
```

退出码：0 成功、1 拒绝、2 用法、3 元数据无效。

## 10. 跑过的

（2026-12-12 时的记录。表里的 `qemu/test/run-all.sh` 和 `docker/compare-emu-qemu.sh` 现在要 `PSL_STAGEB_RUNNER=docker`；不用 Docker 跑 qtest 用 `python3 qemu/test/run-native.py <日志前缀> --only eyes`。）

| 项 | 结果 |
|---|---|
| `userspace/dfs/selftest.py` | **96 项，0 失败**（参数加载器与来源规则、`vivian-side.params` 内容、记录的 13 个样本 × 两种形式、缩小几何全路径、插值、12 类像素级损坏、噪声 5 档、三种 invalid 动作、旋转与换眼、真实尺寸全路径） |
| `userspace/tools/dfs-patterns.py selftest` | 12 项，0 失败 |
| `qemu/test/qtest-vivian-eyes.py` | **157 项，0 失败**（B13/B14 的 117 项 + B16 的 40 项） |
| `qemu/test/run-all.sh` 全套 | 19/19 PASS |
| 模型编译 | `-Wall -Wextra -Werror` 干净；`-device vivian-ep,help` 列出 4 个新属性 |
| `docker/compare-emu-qemu.sh` | 不带新属性时行为逐行相同，见 README §13.6 |

## 11. 没验证的

- **载体层和编码器同源**（AP 侧），对接成功不算独立验证。独立的只有结构层和展开层。
- 元数据行在首行还是末行：无证据，两种都支持，默认 `top` 是假设。
- 哪一半是左眼：无证据，`eye.right_first` 默认 0 是假设。
- 旋转：DPU 路径里没有配置项 [确认]，但 AP 是否已经旋转过无证据。
- 元数据无效时硬件的真实行为：无证据，三种动作都是本项目定的。
- 插值的取整、区边界、画面边缘：无证据，§5 的规则是实验格式。**Lanczos3 不是 DPU 那一个的位级模型。**
- DSC 没有模拟，用加噪代替；真实链路的误差分布未知。
- fs_mode 1 和 3 的含义：记录里是猜测，解码器只做 fs_mode=2。
- `ho_uint=111` / `vo_uint=120` 只做记录，没参与解码。
- 帧号标记带在 DPU 模式下的位置：等合成器会话定。（2026-12-15 注：两边已约定 `bl`、元数据行在首行，见第 8 节“对接取值”，M2 按这个取值通过；仍是本项目的约定，没有原厂证据。）
- 真机没碰过：以上全部只在 QEMU 和宿主上跑过。
