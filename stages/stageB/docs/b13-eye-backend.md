# B13 独立 CPU 眼后端

模型在虚拟显卡的刷新事件上取到帧之后（B11，[b11-frame-interface.md](b11-frame-interface.md)），把它交给本文描述的后端：切出两只眼的区域、贴到面板尺寸、把帧号和眼别画进输出像素，再交回 B11 落盘。计划背景见 [display-plan.md](display-plan.md) 的 B13 行。

实现：`qemu/overlay/hw/misc/vivian/vivian-eyes.{c,h}`；测试 `qemu/test/qtest-vivian-eyes.py`（B13 时 98 项；B16、B18 之后 333 项，见 [b18-mr-model.md](b18-mr-model.md)）与 `scripts/b13-run-eyes.sh` + `scripts/b13-judge.py`（带客体的三个用例）。

本文里【确认】= 在本机实际跑出来过（命令和结果在第 7 节）；【假设】= 没有证据。**分眼方式是假设**，见第 2 节；DSC、DSI 时序、DFS 变换都不在这里（DFS 解码器是 B16）。

## 1. 这个后端是什么，不是什么

是：一个纯 CPU 的参考实现，站在"解压之后的 DSI RX 加两块面板"的位置上。输入一帧，输出两帧，输出按 B11 的同一套字段落盘，所以输入帧和两眼输出在同一张证据表里、用同一个帧号串起来。

不是：原厂图像通路的等价物。没有 DSC 压缩与解压、没有 DSI 行时序、没有 DFS 分区重排、没有 Alpha 合成、没有色彩校正。默认路径上**一个像素都不插值**：每个输出像素要么是某个输入像素的拷贝，要么是黑色填充（`frame-eye-fit=crop`），这样测试才能逐像素手算。

关键的可验证性：帧号和眼别**只走像素**。后端用与合成器相同的标记（[b11-frame-interface.md](b11-frame-interface.md) §3，`kind=eyeL` / `eyeR`）把它们画进输出帧，所以只拿到落盘图的人也能判断这是哪只眼、来自哪一帧。没有任何带外通道承担这件事。

## 2. 分眼方式（假设）

真实链路怎么把一帧分给两眼，**现在没有证据**。后端把三种可能都实现成可选项，由 `frame-eye-split` 选，默认 `lr`：

| 取值 | 左眼 | 右眼 |
|---|---|---|
| `lr`（默认） | 列 `0 … w/2-1` | 列 `w-w/2 … w-1` |
| `same` | 整帧 | 整帧 |
| `tb` | 行 `0 … h/2-1` | 行 `h-h/2 … h-1` |

宽或高是奇数时 `w/2` 向下取整，正中间那一列（行）不属于任何一只眼——这是记录下来的行为，不是四舍五入掉的。

计划的 B14 要用不对称四角标记和左右眼编号去验证"同图"和"左右分割"两种假设；B13 提供的就是这两条路径加上可见标记（`frame-eye-tag`），验证本身在 B14。在有原厂样本或真机之前，任何一种都不要写成已确认。

## 3. 属性

全部默认关闭或默认值：按 P0–P3 / B6 / B8 / B10 / B11 方式创建的设备行为逐字节不变（后端不接、不产出、不写文件）。

| 属性 | 默认 | 含义 |
|---|---|---|
| `frame-eyes` | `off` | `on` = 接上后端 |
| `frame-eye-split` | `lr` | `lr` / `same` / `tb`，见第 2 节【假设】 |
| `frame-eye-panel` | `""` | `""` = 面板尺寸就等于区域尺寸；`"<宽>x<高>"` 指定面板 |
| `frame-eye-fit` | `crop` | `crop` = 左上对齐，大了裁掉、小了补黑；`nearest` = 最近邻缩放，采样点取输出像素中心 |
| `frame-eye-tag` | `off` | `corner` = 画可见的不对称标记，见第 5 节 |

非法取值在 realize 阶段就被拒绝并给出原因【确认】。

`nearest` 的采样点是确定的：`sx = rx + floor((2x+1) * rw / (2*pw))`，`sy` 同理，越界时夹到区域最后一行（列）。

## 4. 故障注入

反向用例（"注入故障后必须失败"）需要模型能按要求出错。每个故障按**帧数**计，发完自动解除：

| 命令 | 效果 |
|---|---|
| `eyes fault none` | 解除 |
| `eyes fault drop [n]` | 接下来 n 帧不产出任何输出 |
| `eyes fault stale [n]` | 接下来 n 帧冻结在"面板上一次真正显示的那一帧"：输出它的像素和它的帧号 |
| `eyes fault swap [n]` | 接下来 n 帧把右眼区域放到左面板、左眼区域放到右面板 |
| `eyes fault <种类> [n] at=<帧号>` | 同上，但等到输入帧的帧号到了 `at`（或更大）才开始；`at` 已经过去时从下一帧开始。`eyes status` 的 `fault_at=` 给出等待的帧号（不在等时 -1），开始时 transcript 记一行 `fault-start kind=… at=… frame=…`。M5.10：psl displaytest 在 GPU 速度下按模型帧号定段，用它把故障放在段内第二帧，hook 晚到几帧也不影响 |

两处语义要记清：

1. **`stale` 的"上一帧"是面板真正显示过的那一帧**，不是上一个输入帧。被 `drop` 吞掉的帧没上过面板，所以不算。于是"输入 7、8、9，其中 8 被 drop、9 被 stale"的输出帧号是 `7, 7`【确认】。
2. **还没显示过任何东西时 `stale` 放行当前帧**（记一条 `X frame skip why=stale-none`），这样在第一帧之前就armed的故障会从第二帧起冻结，而不是什么都不产出【确认】。
3. **`swap` 下标记带仍然按面板写**（左面板写 `eyeL`），而可见标记跟着**内容**走（左面板上出现右眼的两个方块）。这正是眼序错误从外面看到的样子【确认】。

"后端断开"不是故障，是 `frame-eyes=off` 或运行时 `eyes off`：此时输入帧照样记录，眼输出一条都没有。

## 5. 输出帧里有什么

一帧眼输出 = 区域像素 + 模型自己写的两样东西：

1. **标记带**（必有，只要帧号已知且面板宽 ≥ 64×`frame-mark-cell` 像素）：画在 **`frame-mark-origin` 指定的那一边**（`tl` 顶部、`bl` 底部），格子大小是 `frame-mark-cell`，内容按 [b11-frame-interface.md](b11-frame-interface.md) §3，`kind` 为 `eyeL`(1) / `eyeR`(2)，帧号与输入帧相同。面板装不下 64 格时不画带，证据表里该行 `frame_no_src=none`、`note=size`——有行、有图，只是没有帧号，不会静悄悄地丢掉【确认】。

   **2026-12-12 修的一个错，值得记下来**：这里原来固定画在**左上、格子固定 8**，而证据表解码时是按 `frame-mark-origin` / `frame-mark-cell` 读的。两边不一致的后果比"读不到"更糟：
   - `frame-mark-origin=bl` 时（B18g 的 MR 用例就是这么跑的），右眼那行是 `frame_no_src=none note=level`（底部那一行在右半区没有带）；
   - 左眼那行却报 `frame_no_src=pixel`——读到的其实是**输入帧自己的带**，它随着被拷贝的区域一起留在面板底部。解码出来的 `kind` 是 `in` 而不是 `eyeL`，也就是说那个帧号**不是眼输出自己的**。`stale` 注入下输入带和眼输出的帧号本来就不同，这一行会稳定地给出错的帧号。
   - `frame-mark-cell` 不是 8 时两眼都是 `note=magic`。

   现在画带用的就是证据表解码用的那套几何（`vivian_frame_mark_geom()`），`qemu/test/qtest-vivian-eyes.py` 第 13 节覆盖 `bl`/`tl` × 格子 8/4/16，并且**查解码出来的 `kind` 必须是 `eyeL`/`eyeR`**——输入带的 `kind` 永远是 `in`，所以上面那种串台过不了这一关。
2. **可见标记**（`frame-eye-tag=corner`）：标记带下面一行方块，左眼 1 个、右眼 2 个，每个 8×8 像素。不对称是故意的：交换、镜像、旋转都会在图里看出来。

计划要求"插入可见测试标记后仅输出变化"：实测把 `frame-eye-tag` 打开以后，**输入帧的落盘图逐字节不变**，只有眼输出变了【确认】。

这两样加起来占用输出帧顶部的 16 行（不带标记时 8 行）。逐像素比对时要把这些行排除，`scripts/b13-judge.py` 的 `--tag` 就是干这个的。

### 关于 `frame-mark` 的一处规则

`frame-mark=require`（默认）只约束**从模型外面来的帧**（console 取帧、离线回放）：没有标记就不知道是哪一帧，所以拒收。模型**自己产出的**帧（`vivian_frame_emit`，也就是本后端）一律记录——出处本来就是已知的，丢掉只会把眼测试要看的证据藏起来。B11 的实现里改了这一点，并在 `vivian-frame.h` 里写明。

## 6. 证据与测试

### 6.1 落盘

沿用 B11 的目录与证据表（[b11-frame-interface.md](b11-frame-interface.md) §5），眼输出落在 `eyeL/` 和 `eyeR/`，行里 `source=backend`、`native_format=-`、`kind=eyeL|eyeR`，帧号与输入帧相同。转成开发工具的 capture 时 `left[]` / `right[]` 就是这两类行（§11 的字段对照表，`frame-capture.py` 已经支持）。

### 6.2 transcript

```
S frame eyes-attach split=<名> panel=<宽>x<高>|auto fit=<名> tag=0|1
S frame eyes frame=<输出帧号> in=<输入帧号> split=<名> swap=0|1 stale=0|1
S frame out seq= frame= kind=eyeL|eyeR w= h= sha=        （每只眼一条，B11 写）
X frame skip why=off|drop|stale-none|region|panel n=<累计数>
X frame fault kind=<名> n=<帧数>
```

被 `drop` 吞掉的帧只有 `X frame skip`，没有 `S frame eyes`——面板上确实什么都没发生。

### 6.3 hook

`eyes status|on|off|split <same|lr|tb>|tag <on|off>|fault <none|drop|stale|swap> [n]`，回复见 `vivian-eyes.h`。`eyes status` 的 `in` / `out` / `skipped` 是判断"后端有没有真的在工作"的依据，别用 hook 回复本身当证据。

### 6.4 三个用例一把尺子

`scripts/b13-run-eyes.sh` 跑三次客体（同一个内核、同一套标记带负载，只换设备属性），三次都用**同一个** `scripts/b13-judge.py` 判定：

| 用例 | 注入 | 要求 |
|---|---|---|
| `chain` | 无 | 判定必须 PASS（含逐像素比对） |
| `nobackend` | 后端不接 | 判定必须**失败** |
| `stale` | 开机即 `eyes fault stale`，面板冻结 | 判定必须**失败** |

反向用例只有在判定真的失败时才算通过。判定项按帧的流向排：有带帧号的输入帧 → 每个输入帧号都有 eyeL 和 eyeR → 每张眼图自己的像素能解回那个帧号和那只眼 → 眼帧号严格递增 → （`--pixels`）眼像素等于输入区域。

同时每一次运行里 B11 的输入侧检查都照样通过，这就是计划里那句"断开后端或重放旧帧时新测试失败，原有截图测试仍可通过"。

## 7. 验证状态

【确认】（本机实际跑过）

| 项 | 命令 | 结果 |
|---|---|---|
| 无客体的全部接口 | `qemu/test/qtest-vivian-eyes.py` | 98 项检查全过，9 组：默认断开、`lr` 逐像素、`same` / `tb`、面板 crop 与 nearest（手算采样点）、可见标记（输入图逐字节不变）、四种故障注入与参数校验、运行时断开再接上、8 个非法属性值在 realize 阶段被拒且报错文字正确、两次运行 transcript 逐字节相同 |
| 全部模型测试 | `qemu/test/run-all.sh` | 18/18 PASS（新增 `eyes`，`skel` 的 hook 词表补上 `eyes` 后回到 121/121） |
| 带客体的正向用例 | `scripts/b13-run-eyes.sh --only chain` | `verdict=PASS`：3 个输入帧各有 eyeL、eyeR（帧号 1、2、3），每张眼图自己的带能解回帧号和眼别，逐像素比对与输入区域完全一致 |
| 原有链路没被 B13 破坏 | `run-all.sh --from qemu --force` | 13 个默认步骤全部 PASS：qtest 18/18（2322 项检查）、P0 13/13、配置 a 9 场景 ×2 全 verdict=PASS 且 9/9 确定、新增的 `b13-eyes` 步骤 PASS。配置 a 的 164 个结果文件里 18 个不同，全部是记录 QEMU 二进制身份的 `qemu.txt` |
| 开发工具的判定 | 把 `chain` 用例的证据表转成 `psl-display-capture/1` 后调 `judge()` | 七个检查点里四个 PASS：`model-continuity`、`panel-left`（3 帧眼标记全是 L）、`panel-right`、`panel-pairing`（3 个帧号左右眼都有）。剩下三个失败的正是不属于本接口的部分：`ap-frames`、`model-frames`（都要开发工具自己采的 AP 侧帧）和 `rpc-display-on`（B12） |
| 带客体的反向用例 | `scripts/b13-run-eyes.sh --only nobackend,stale` | 两个都被判定抓到：`nobackend` 报"没有任何眼帧"，`stale` 报眼帧号 `[1, 1, 1]` 不严格递增且缺 2、3；两次运行里 B11 的输入侧检查都仍然 PASS |

【未验证】

（2026-12-15 注：第一条和最后一条已过时。真实合成器的帧和 DRM 租约路径由 M1–M3 的 `psl displaytest` 覆盖；实际尺寸在 M2（每眼 3552×3840）和 M3 的用例里跑过，宿主耗时见 [M5.11 结果](../../../docs/simulator/m511-results.md)，内存没有单独量过；B12 的 RPC 序列和关屏后不误报新帧见 [b12-display-rpc.md](b12-display-rpc.md) §9。）

- 真实合成器提交的帧、DRM 租约路径、4160×2176 / 3552×3840 这类实际尺寸下的性能与内存（qtest 用的是 1024×64 这类小图，客体跑的是 1280×800）。
- `frame-eye-fit=nearest` 只在 qtest 里按手算采样点验证过，没在客体上跑过。
- `swap` 故障只在 qtest 里验证过（客体用例是 `chain` / `nobackend` / `stale` 三个）。
- B12 的 RPC 序列、关屏后不得误报新帧。

【假设】

- **分眼方式**（第 2 节）。`lr` 是默认值，不是结论。
- 面板尺寸、旋转方向、Alpha 传法、色彩校正：B13 一律不下结论。面板尺寸只是一个可配的数。
- 本后端与原厂图像通路的关系未知；它只能支撑"在指明的假设下软件链路能工作"这一级结论（计划"如何判断完成"那张表的第一行）。
