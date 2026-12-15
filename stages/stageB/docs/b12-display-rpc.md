# B12 显示控制通路（模型侧服务 + AP 侧替身）

B11 把帧取出来，B13 把帧分成两只眼，B12 管的是**谁允许点屏、谁知道屏的状态**：模型里一个 LiteRPC 显示服务（名字 `vivian_vst`），AP 侧一个 `/dev/bd_display0` 替身节点加一个把节点调用转成 LiteRPC 请求的小工具。计划背景见 [display-plan.md](display-plan.md) 的 B12 行。

实现：
- 模型：`qemu/overlay/hw/misc/vivian/vivian-svc-display.{c,h}`；取帧侧的闸门在 `vivian-frame.c`（属性 `frame-gate`）
- AP 侧内核：`kmod/bd-display/psl_bddisplay.c`（misc 设备 `/dev/bd_display0`）
- AP 侧用户态：`userspace/vst/psl-vst-ap.c`
- 构建与运行：`scripts/b12-build-ap.sh`、`scripts/b12-run-display.sh`
- 测试：`qemu/test/qtest-vivian-display.py`（78 项）

【确认】= 本机实际跑出来过（第 8 节）；【假设】/【未证实】= 没有证据。**本文里除了两个请求码、两个 ioctl 号和两个服务名，其他全部是脚手架自己的约定**，见第 2 节。

## 1. 为什么需要替身

模拟内核是 mainline，用的是虚拟显卡，没有原厂的显示驱动，所以：

- 没有 `/dev/bd_display0`，开机路径里那两个 ioctl 没有接收方；
- 没有人发"显示开"，模型侧也就无从知道屏是亮的还是黑的；
- 于是"关屏后不得误报新帧"这条根本没法验证——取帧点会把任何一次刷新都当成一帧。

B12 把这条链接起来：节点 → 用户态转发 → LiteRPC → 模型状态机 → 取帧闸门。链上每一环都在本仓库里，都能单独替换。

## 2. 哪些是别处来的，哪些是脚手架自己的

**来自计划和协议记录**（[display-plan.md](display-plan.md)、`docs/protocol/copro.md`）：
- 服务名 `vivian_vst`（Vivian 侧）与 `XrDisplay`（AP 侧回调）
- 请求码 `0x5003` = 显示开、`0x5002` = 显示关（另外两个 `0x5014` 背光、`0x501a` 屏温按同一来源）
- 节点 `/dev/bd_display0` 与它的两个请求号，取自 `compositor/src/psl-bddisplay/psl-bddisplay.c`：`_IOW('D', 6, {u32 a, u32 b})` = `0x40084406`、`_IO('D', 7)` = `0x4407`。那份源码自己写明这两个号来自静态分析、**没有在硬件上跑过**，`a` / `b` 的含义不明。

**脚手架自己的**（没有任何证据说原厂是这样）：
- 请求与回复的字节布局（第 3 节）
- 全部返回码（第 5 节单列）
- 所有时序：就绪延时、开机闸门超时
- `0x5003` 的 `arg0` 位含义（第 3 节标【假设】）
- 状态机的四个状态和它们的转换条件

换句话说：**这一层能证明"软件链路通不通"，不能证明"和原厂一样"**。真实格式要等 B15/B19 有样本之后重新推导；那时只需要改 `vivian-svc-display.c` 的解包和 `psl-vst-ap.c` 的打包，链路的其他部分不动。

## 3. 线上格式（脚手架）

请求 16 字节，小端：

| 偏移 | 字段 |
|---|---|
| 0 | `op`（请求码） |
| 4 | `arg0` |
| 8 | `arg1` |
| 12 | `seq`（调用方自己的序号，模型只记录） |

回复 16 字节，小端：`op`、`result`（有符号）、`state`、`shown`（本次开屏以来面板收到的帧数）。长度不是 16 的请求一律回 `BADREQ`【确认】。

请求码与参数：

| 码 | 含义 | 参数 |
|---|---|---|
| `0x5003` | 显示开 | `arg0`: bit0 开、bit1 bypass、bit8 开机画面已亮、bit16.. 屏厂商编号（全部【假设】）；`arg1`: fps |
| `0x5002` | 显示关 | 无 |
| `0x5014` | 背光 | `arg0`: 0..255 |
| `0x501a` | 屏温 | `arg0`: 百分度，只记录 |
| `0x5000` | 查询 | 无。**这个码是脚手架加的**，原厂有没有不知道 |

状态：`off` → `starting`（收到开屏请求）→ `on`（`display-ready` 毫秒后）→ `off`；`abnormal` 由 hook 注入，只能经 `vst recover` 回到 `off`。

## 4. 状态上报

进入 `on` 时模型向 AP 的 `XrDisplay` 服务发一次反向 LiteRPC 调用，载荷是一个名字字符串：`VST_READY`。hook `vst abnormal <mipi|camera|dpu>` 发 `VST_MIPI_ABNORMAL` / `VST_CAMERA_ABNORMAL` / `VST_ABNORMAL`。名字取自协议记录里列出的那一组，**载荷里除了名字没有别的字段**——真实上报带什么结构不知道。

AP 没有这个服务时，反向调用按既有规则超时（3 秒，`X rpmsg.v0x411 lrpc-call-done status=timeout`），显示状态不受影响：上报失败不等于屏没亮【确认】。属性 `display-report=false` 可以整个关掉上报。

## 5. 返回码（全部未证实，单列）

计划要求"未证实的返回码单列"。下面**每一个都是这个模型自己定的**，没有一个来自原厂观察：

| 值 | 名字 | 模型在什么时候用它 |
|---|---|---|
| 0 | OK | 请求被接受 |
| 1 | ALREADY | 屏已经处于请求要的状态（重复开屏、重复关屏、闸门等待期间再开一次） |
| -1 | BADREQ | 长度不是 16 字节，或请求码不认识 |
| -2 | BADARG | `arg0` 没有 bit0、fps 为 0 或超过 `display-fps-max`、屏厂商编号超过 `display-vendor-max`、背光超过 255 |
| -3 | NOT_READY | 开机闸门超时；屏黑着时调背光 |
| -4 | ABNORMAL | 处于异常状态时请求开屏 |

真实固件的返回码空间、是否用负数、是否带错误子码，全都不知道。任何读到这张表的人不要把它当协议。

## 6. 取帧闸门：关屏后不得误报新帧

属性 `frame-gate=display`（默认 `off`）把取帧点和显示状态连起来：**屏不亮时，从模型外面来的帧一律记成 `drop:display-off`**，不进 `in` 行、不交给眼后端。模型自己产出的帧（眼输出）不受影响。

每次拦下都记一条 `X vst frame-gate n=<累计数>`，`vst status` 里也有 `blocked=`。

有一处物理行为值得写下来：**面板重新点亮时显示的是显存当时的内容**。关屏期间往 framebuffer 里写的东西，开屏后第一次刷新就会被正常记录——这不是误报，面板确实显示了它。客体用例因此在关屏期间写完标记带之后把它擦掉，这样"帧 2 绝不出现"才是一条真正的判定（第 8 节）。

同时模型把 `0x5003` 要的模式和**实际到达的帧尺寸**记在一起：

```
S vst frame-check mode=dpu|bypass|off fps=<n> want=<w>x<h>|unset got=<w>x<h> match=0|1|-
```

`want` 来自属性 `display-size-dpu` / `display-size-bypass`，**默认都是空的**（`want=unset`、`match=-`）：面板真实尺寸没有证据，不往默认值里写。尺寸不符的帧照样记录，只是 `match=0`——判定是留给证据表的使用者的，不是模型私自丢帧【确认】。每个（状态轮次, 宽, 高）只记一行，所以一次长跑里每换一次模式一行。

## 7. AP 侧

### 7.1 替身节点 `psl_bddisplay`

misc 设备 `/dev/bd_display0`，只做三件事：

- `_IOW('D', 6, {u32 a, u32 b})`：记下 `a`、`b`，返回 0
- `_IO('D', 7)`：记下，返回 0
- 其他请求号：`-ENOTTY`，免得被误当成实现得更多的驱动
- `read()` / `poll()`：每次 ioctl 变成一行文本（`check-power a=1 b=2`、`boot-display-on`），环形缓冲 32 行，读得太慢会收到 `overrun n=<条数>`

它不驱动任何硬件、不碰显示、不知道这两个调用在真机上做什么。模块名 `psl_bddisplay`，和原厂驱动没有继承关系。

**两个内核变体各一份**（B14 追加）：同一份源码 `kmod/bd-display/`，分别对着 `emu` 和 `emu-hmd` 编译——out-of-tree 模块的 vermagic 必须和内核对上，所以 `emu` 那份在 `emu-hmd` 客体里加载会被拒。

| 变体 | 产物 | 命令 |
|---|---|---|
| `emu` | `out/b12/kmod/psl_bddisplay.ko` | `scripts/b12-build-ap.sh kmod` |
| `emu-hmd`（DRM 租约路径） | `out/b12/kmod-emu-hmd/psl_bddisplay.ko` | `scripts/b12-build-ap.sh kmod-hmd` |

`scripts/b12-build-ap.sh all` 两个一起出；没有 `emu-hmd` 内核时 `kmod-hmd` 打印 SKIP 而不报错（它依赖 `scripts/b11-hmd-build.sh all`）。整条链在两个变体上都实际跑过：`scripts/b12-run-display.sh [--variant emu-hmd]`，`emu-hmd` 那次的证据在 `out/b12/run-emu-hmd/`、`logs/b12-display-emu-hmd.log`，不会覆盖默认那次。

### 7.2 转发器 `psl-vst-ap`

用裸系统调用走 `/sys/class/literpc` + `/dev/literpc<N>`（P0 测试用的同一套内核 ABI），命令行：

```
psl-vst-ap on [fps] [--bypass] [--vendor n] [--splash]
psl-vst-ap off | query | backlight <level> | temp <value>
psl-vst-ap serve [<事件数>] [--node <路径>]
```

`serve` 读节点事件，看到 `boot-display-on` 就发一次 `0x5003`。真机上开机协议 cmd 3 之后由内核发开屏请求，这里由用户态代劳：**替身里"开机闸门"落在 AP 这一侧**，模型侧的 `display-gate=boot`（见下）是另一条路径，用来在没有客体的情况下造出超时和恢复。

输出每行都以 `[vst] ` 开头。退出码：0 成功（`already` 也算成功），1 请求被拒，2 用法，3 没有 LiteRPC 端点或模型没有这个服务。

### 7.3 模型侧的开机闸门（`display-gate=boot`）

`display-gate=boot` 时，第一个 `0x5003` 不立刻回复：模型**推迟回复**（LiteRPC 的 defer），等 hook `vst gate open`，最多 `display-boot-timeout` 毫秒（默认 1250）。超时就回 `NOT_READY` 并记 `X vst reject why=gate-timeout`，状态回 `off`；之后闸门开了再发一次 `0x5003` 就能成功——这就是计划要的"超时和恢复"【确认】。等待期间再发一次开屏请求会立刻得到 `ALREADY`，第一条请求仍然保留着那个推迟的回复。

## 8. 属性与 hook

| 属性 | 默认 | 含义 |
|---|---|---|
| `display` | `off` | `on` = 挂上 `vivian_vst` 服务 |
| `svc-addr-display` | `0x414` | 服务地址 |
| `display-gate` | `none` | `boot` = 开屏要等闸门，见 7.3 |
| `display-ready` | `20` | 毫秒，`starting` → `on` |
| `display-boot-timeout` | `1250` | 毫秒 |
| `display-size-dpu` / `display-size-bypass` | 空 | `"<宽>x<高>"`，只用于 `frame-check` 比对 |
| `display-fps-max` | `240` | 超过就 `BADARG` |
| `display-vendor-max` | `2` | 超过就 `BADARG`【假设】 |
| `display-report` | `true` | 向 `XrDisplay` 上报 |
| `frame-gate` | `off` | `display` = 屏不亮时不收外来帧（第 6 节） |

默认全关：按 P0–P3 / B6 / B8 / B10 / B11 / B13 的命令行建设备，行为逐字节不变（不挂服务、不进名字服务表、无定时器、transcript 里一行都不多）【确认】。

hook：`vst status | gate open|close | abnormal <mipi|camera|dpu> | recover`。`vst` 这个词**总是注册**（服务关着时除 `status` 以外都回 `error: display=off`），这样命令词表不随属性变化。

transcript 行见 `vivian-svc-display.h` 的头注释。

## 9. 验证状态

（2026-12-15 注：表里是 2026-12-12 的做法，`qemu/test/run-all.sh` 和 `scripts/b12-run-display.sh` 现在要 `PSL_STAGEB_RUNNER=docker`。不用 Docker 跑 qtest：`python3 qemu/test/run-native.py <日志前缀> --only vst`。）

【确认】（本机实际跑过）

| 项 | 命令 | 结果 |
|---|---|---|
| 无客体的全部接口 | `qemu/test/qtest-vivian-display.py` | 78 项检查全过，9 组：默认关闭（名字服务不认识 `vivian_vst`、transcript 无 `vst` 行、hook 拒绝）、attach 与名字服务、开屏/就绪/上报/关屏/重复、八条拒绝路径、开机闸门的超时与恢复（含闸门在超时前打开）、异常与恢复、取帧闸门与 `frame-check`（含尺寸不符、按模式各一行、不开闸门时完全不干预）、7 个非法属性值在 realize 阶段被拒、两次运行 transcript 逐字节相同 |
| 全部模型测试 | `qemu/test/run-all.sh` | 19/19 PASS（新增 `vst`；`skel` 的 hook 词表补 `vst` 后仍 121/121） |
| 带客体的整条链 | `scripts/b12-run-display.sh` | `verdict=PASS`。客体里真的发生了：`psl_bddisplay` 加载、`/dev/bd_display0` major=10；`psl-bddisplay --print-requests` 打出 `0x40084406` / `0x00004407`；**没有节点时 `psl-bddisplay` 退出码 3**（和原来一样）；有节点时两个 ioctl 都 `exit=0 ok (returned 0)`；`psl-vst-ap serve 2` 读到 `check-power a=1 b=2` 和 `boot-display-on`，随后 `0x5003 arg0=0x1 arg1=90 -> res=0`；标记带 1 被记录；`0x5002` 之后写的标记带 2（随即擦除）**一行都没进证据表**，698 次刷新全部 `drop:display-off`；再开屏（`arg0=0x3 arg1=72`，bypass）之后标记带 3 又被正常记录；`0x5014`、`0x5000` 都 `res=0` |
| 带客体的整条链，`emu-hmd` 变体 | `scripts/b12-run-display.sh --variant emu-hmd` | `verdict=PASS`（B14 追加）。`psl_bddisplay.ko`（vermagic `6.12.58-stageb-emu-hmd`）加载、`/dev/bd_display0` major=10、无节点退出码 3、两个 ioctl `exit=0`、`serve` 读到两个事件后发出 `0x5003 arg0=0x1 arg1=90 -> res=0`、`recorded=[1, 3]`、关屏期间 1703 行 `drop:display-off`、两行 `frame-check match=1`——和 `emu` 那次结论相同。证据：`logs/b12-display-emu-hmd.log`、`out/b12/run-emu-hmd/` |
| 0x5003 参数与实际尺寸 | 同上 | transcript 两行：`frame-check mode=dpu fps=90 want=1280x800 got=1280x800 match=1` 和 `mode=bypass fps=72 want=1280x800 got=1280x800 match=1` |

【未验证】

- 真机、原厂固件、真实 `VstService` 的任何行为。这一层只是替身。
- `0x5014` 背光、`0x501a` 屏温除了"被记录"以外的效果。
- 模型侧 `display-gate=boot` 的超时与恢复只在 qtest 里验过，客体用例走的是 AP 侧闸门（7.2）。
- `psl_bddisplay` 的 `overrun` 分支（读得太慢）没有专门的测试。
- `XrDisplay` 上报的真实载荷结构；AP 侧没有真的 `XrDisplay` 服务实现（客体里上报按既有规则超时）。

【假设】

- 第 2 节列出的全部脚手架约定，特别是**返回码**（第 5 节）、`arg0` 的位含义、面板尺寸。
- 真机上"谁在什么时候发 `0x5003`"的时序。本脚手架让 AP 用户态在 `boot-display-on` 之后发，这是一种可能，不是结论。
