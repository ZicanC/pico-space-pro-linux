# 帧号标记带和眼标记图案（Stage B 帧接口的合成器一侧）

接口定义在 [`stages/stageB/docs/b11-frame-interface.md`](../../stages/stageB/docs/b11-frame-interface.md) 第 3 节，计划背景在
[`display-plan.md`](../../stages/stageB/docs/display-plan.md)。本文只写合成器这一侧做了什么、怎么打开、验证到哪。
验证结果和日志行在 [README §3.7](../README.md)。

## 1. 标记带

**画在哪。** Monado 主合成器最终目标的 render pass 里、畸变网格之后（`comp_render_gfx.c` 的两处：有图层时的网格
合成、没有图层时的清屏），用 `vkCmdClearAttachments` 画：先整条涂黑，再给每一段连续的 1 涂白。这块图像就是交给显示
的那一块——窗口路径下是 Monado 全屏窗口的缓冲区（合成器 sway 不缩放、不旋转，像素一一对应，见 [05 §3](05-hmd-output.md)），
租约路径下是 Monado 自己扫描输出的那一帧。三种上屏目标（`wayland`、`direct_wayland`、`direct_wayland_dumb`）共用这个
render pass，所以实现只有一份。

**实现。** `pkgs/monado-pico/psl_frame_mark.h`（照规范第 3.1–3.2 节写的，没有引用 Stage B 的参考实现）和
`pkgs/monado-pico/frame-mark-band.patch`（在上面两处各加一行调用）。包版本 `monado-pico 25.1.0-5`。

**怎么打开。** 只认 `monado-service` 进程的环境变量，默认关闭：

| 变量 | 默认 | 含义 |
|---|---|---|
| `PSL_FRAME_MARK` | 不设 = 关 | `1` 打开 |
| `PSL_FRAME_MARK_CELL` | `8` | 方格像素数，2–64。要和模型的 `frame-mark-cell` 一致 |
| `PSL_FRAME_MARK_ORIGIN` | `tl` | `tl` 左上，`bl` 左下。要和模型的 `frame-mark-origin` 一致 |

`/etc/psl/compositor.conf` 里没有对应的开关（它是测试用的，不属于设备配置）。测试时给 `monado.service` 加一个
drop-in，或者像本目录的测试那样往 `psl-compositor-tests` 提供的环境文件里加一行：

```sh
echo PSL_FRAME_MARK=1 >> /run/psl-comptest-env/monado-sim.env      # monado.service 下次启动时生效
# 或者：~/.config/systemd/user/monado.service.d/frame-mark.conf
#   [Service]
#   Environment=PSL_FRAME_MARK=1
```

**关闭时。** `psl_frame_mark_draw()` 第一次调用读一次环境变量，之后每帧在函数开头直接返回，不往命令缓冲区里写任何
东西，所以输出和没有这个补丁时一样。原有四个场景都在关闭状态下跑，并且各多了一条检查：左上角 512×8 全是测试图案
本来的颜色，Monado 日志里没有标记带的行。

**帧号。** kind 固定为 `in`（0），flags 为 0。帧号从 1 起，Monado 每往目标上画一帧加 1：

- 计的是**合成器的帧**，不是应用的帧。Monado 按显示节拍出帧，应用没交新帧时会重复上一帧的内容，但帧号照样加 1；
  没有应用时的清屏帧也计数、也带标记。
- 帧号在 `monado-service` 的一次运行里不复用。服务重启后从 1 重新开始（socket 激活下，最后一个客户端断开后服务
  会退出）；模型按帧号去重，所以一次采集里不要跨服务重启，或者在重启时对模型发 `frame reset`。
- 一帧画完之后如果送显失败（例如窗口大小变化导致交换链重建），这个帧号就不会出现在屏上，表现为跳号。本目录的
  验证里没有出现过。
- 目标比标记带小（宽 < 64×cell 或高 < cell）时不画，日志里告警一次，帧号不前进。

**独立通道。** 每画一帧，Monado 的日志（用户单元 `monado.service` 的 journal）里有一行：

```
PSL frame mark: on, cell 8, origin tl, kind in, first frame number 1         （打开时一次）
PSL frame mark: frame <十进制帧号> bytes <16 个十六进制字符> target <宽>x<高>   （每帧一行）
```

**限制。**

- 只接在图形管线的合成路径上。`XRT_COMPOSITOR_COMPUTE=1`（计算着色器路径）没有接；`psl-xr-env` 固定写
  `XRT_COMPOSITOR_COMPUTE=0`，所以正常配置下用不到那条路径。
- DPU 模式下标记带同样画在链路帧上、不经过眼图的旋转，也不经过 DFS。打开 DFS 编码（`PICO_SWAN_DFS=1`）时元数据行
  默认占首行，标记带要挪到左下角（`PSL_FRAME_MARK_ORIGIN=bl`）；约定和验证见 [07-dfs-encode.md](07-dfs-encode.md) §5、§7。
- 窗口路径下最终上屏的是 sway。sway 只在有新内容时重画，并且一个刷新周期里只取最新的一次提交：Monado 出帧比显示
  刷新还快时，屏上会跳号。软件渲染下每帧要几秒，验证里没有出现；有 GPU 之后这一点要重新看。
- 不要同时开 `console=tty0`（见接口文档 3.4 第 4 条）。本目录的测试内核没有 VT，不存在这个问题。

## 2. 眼标记图案

`psl-xr-bars --pattern eyemark`（包 `psl-compositor-tests 0.1.0-3`）。每眼图像里，以 `S = min(宽, 高) / 24` 为单位，
坐标按应用自己看到的图像：

| 内容 | 位置 |
|---|---|
| 背景 | 左眼蓝 `(0,0,255)`，右眼红 `(255,0,0)` |
| 四角标记 | 白色 S×S 方块，间隔 2S，离边 S：左上 1 个、右上 2 个、左下 3 个、右下 4 个（从角往中间数） |
| 眼编号 | 绿色 2S×2S 方块，间隔 4S，居中：左眼 1 个、右眼 2 个 |

bypass 下每眼 1776×3840，S = 74。整帧 3552×3840 里因此有两套四角标记：如果面板显示的是整帧（"两眼同图"），一块
面板上能看到两套标记、两种底色；如果是左右各半，每块面板上只有一套，并且由底色和绿块个数能说出是哪只眼、有没有
对调或镜像。四角标记离边一个 S，不会被最上面 8 行的标记带盖住。

除 `--pattern` 外客户端的行为和原来一样（VIEW 空间的投影图层，不重投影；默认图案仍是四象限色块）。

**【假设】** 链路帧里"左眼在左半、右眼在右半、bypass 不旋转"来自 `pico_swan` 驱动现在的显示参数，没有真机证据；
图案本身不依赖这个假设，检查脚本里的期望位置依赖。

## 3. 验证方式

场景 `mark-window` 和 `mark-lease`（`tests/run-qemu.sh <场景>`，也在 `run-all.sh` 里）：bypass，打开标记带，客户端画
眼标记图案。

1. 从 Monado 启动之前开始，宿主约每 0.5 秒对 QEMU 的显示输出做一次 QMP `screendump`，只留最上面 16 行，内容变了
   才存一张（`out/results/<场景>/xr-<场景>-b<序号>.ppm`）。到 Monado 画出第 18 帧为止。
2. 每一张都交给 Stage B 的参考解码器 `stageb-qemu/userspace/tools/frame-mark.py decode`（只读挂载，没有改它）。
   检查：第一张带标记的画面之后每一张都读得出（kind=in、flags=0）；帧号只增不减、从 1 开始；每个帧号都在 Monado
   的日志里；Monado 日志里的帧号是 1、2、3…；日志里的 8 个字节和参考实现 `encode` 的结果相同；**在屏上停留 ≥2 秒
   的帧号每一个都读到，读到的最后 8 个帧号连续**。
3. 再截一张整帧：左上角读得出帧号，左右两半分别是左眼、右眼的眼标记图案（多一块、少一块、对调、镜像、两眼同图
   都会判失败，检查器自测里有这几种反例）。

连拍是采样，不是取帧点。一次 `screendump` 要写 40 MB，实际约 0.8 秒一次，停留时间比这短的帧拍不到。实测里
Monado 刚启动、客户端的第一帧还没合成出来时有几帧清屏帧（窗口路径第 1–3 帧，租约路径第 1–7 帧），相隔只有
0.07–0.25 秒；之后带内容的帧在软件渲染下相隔 8–15 秒。所以"没有跳号"只对停留 ≥2 秒的帧断言（按 Monado 日志的
时间戳划分），更短的帧只断言不乱序，并在检查日志的 NOTE 行里列出哪些读到了、哪些没读到。这不是放宽：采样本来就
证明不了那几帧在不在屏上。逐帧的核对要靠 Stage B 模型的取帧点（每次刷新都拿到），由 devtools 那一侧做。
