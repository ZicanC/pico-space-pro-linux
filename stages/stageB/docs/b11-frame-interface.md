# B11 帧接口

本文定义 Stage B 模型与合成器、开发工具之间的帧接口：模型从哪里拿帧、每帧记录什么、输入帧和左右眼输出怎样落盘、证据表长什么样。合成器照第 3 节画帧号，开发工具照第 5 节读结果，两边都不需要再问模型实现。计划背景见 [display-plan.md](display-plan.md)。

实现：模型侧 `qemu/overlay/hw/misc/vivian/vivian-frame.{c,h}`；宿主参考实现 `userspace/tools/frame-mark.py`；测试 `qemu/test/qtest-vivian-frame.py`（B11 时 77 项，B14 起 100 项，见第 9 节）与 `scripts/b11-run-frame.sh`（带客体的整条路径）。

本文里【确认】= 在本机实际跑出来过，命令和日志在第 9 节；【假设】= 还没有证据，后续若有原厂样本须重新核对。分眼方式、旋转、DFS 元数据、返回码都仍是【假设】，B11 不碰。

## 1. 角色与边界

| 角色 | 负责 |
|---|---|
| 合成器 | 生成链路帧，按第 3 节把帧号画进像素，提交给虚拟显卡 |
| Stage B 模型 | 在刷新事件上取帧，解释帧号与元数据，落盘输入帧，调用后端产出左右眼（后端是 B13） |
| 开发工具 | 启动、采集、比较、报告；读第 5 节的证据表和落盘文件 |

模型只看像素和自己收到的 RPC，不读合成器的内部状态；编码（合成器）与解码（模型）分开实现，就是为了让两边一致有意义。B11 不引入任何原厂文件。

## 2. 取帧点

### 2.1 结论

取帧点是**模型在虚拟显卡的 QEMU console 上注册的 DisplayChangeListener**，回调 `dpy_gfx_update`。这在现有 QEMU（本项目钉的 11.1.4）和 vivian-ep 里可行，已实测通过。QMP `screendump` 保持原样，只给 B11 之前的测试用，模型不碰它。

机制：

- `qemu_console_register_listener()`（`include/ui/console.h`）是公开接口，任何设备都能在别人的 console 上挂监听器。
- 客体每次 `VIRTIO_GPU_CMD_RESOURCE_FLUSH` 都会走到 `qemu_console_update()`（`hw/display/virtio-gpu.c` → `ui/console.c`），后者遍历该 console 的监听器并调 `dpy_gfx_update(dcl, x, y, w, h)`。其它改屏路径（`set_scanout`、`update_full`）同样收口在这里。所以"虚拟显卡的每一次刷新"= 这个回调的每一次调用。
- 监听器**故意不实现 `dpy_refresh`**。`ui/console.c` 的 `gui_setup_refresh()` 只为实现了 `dpy_refresh` 的监听器启动 `QEMU_CLOCK_REALTIME` 的 GUI 定时器；不实现它，取帧完全由客体自己的 flush 驱动，不引入宿主时钟事件，运行的可复现性和 B11 之前一样。
- `dpy_gfx_switch` 给出当前 `DisplaySurface`（尺寸、步长、pixman 格式），换分辨率时会再调一次。
- 虚拟显卡可能比 vivian-ep 后创建，所以 console 的查找推迟到 `machine_init_done` 通知里做。

### 2.2 两点实测发现，接口使用者必须知道

1. **damage 矩形不等于实际改动区域。** fbdev 仿真的 damage worker 把整屏当作一次 flush：客体只改了最上面 8 行，模型收到的仍是 `dmg=0,0,1280,800 full=1`。所以不要用 damage 矩形判断"哪里变了"，要用帧号和 `sha`。
2. **没有客体画图时，virtio-gpu 自己也会发几次更新**（启动时的空 scanout，640×480）。这些帧不带标记，按第 4 节 `frame-mark=require` 被丢弃并计入 `drops`。判断"模型有没有真的收到帧"要看 `in`，不是 `updates`。

### 2.3 局限与替代办法

- **需要 pixman 吗：不需要。** 本项目钉的 Stage B QEMU 是 `--disable-pixman` 配出来的（`ui/pixman-minimal.h` 提供 surface，但 `qemu_pixman_linebuf_*` 这类合成辅助函数在该构建里不存在）。所以模型不用 screendump 那条转换路径，自己做格式转换，见第 5.2 节。支持的 surface 格式：`a8r8g8b8`、`x8r8g8b8`、`a8b8g8r8`、`x8b8g8r8`、`b8g8r8a8`、`b8g8r8x8`、`r5g6b5`。其它格式按 `drop why=surface-format` 丢弃并记一条 X 行；virtio-gpu 在本项目的配置下用 `x8r8g8b8`【确认】。
- **带 GL 的 console 不行。** `ui/console.c` 的 `console_compatible_with()` 用 `&error_fatal`，监听器不实现 GL 回调时会让 QEMU 直接退出。模型因此在挂之前自己检查 `qemu_console_has_gl()`，有 GL 就拒绝、记 `X frame tap-failed why=gl`、让取帧保持关闭。要用 GL/dmabuf 显示时必须另做一条 dmabuf 取帧路径，B11 不做。
- **blob 资源 + GL 的 flush 不经过 `qemu_console_update()`**（`virtio_gpu_resource_flush()` 里 `qemu_console_has_gl()` 分支直接走 `qemu_console_gl_update()`）。所以 virtio-gpu 必须以 2D 方式使用（不带 `-display gl=on`，不启用 virgl）。开发工具的 `vivian-qemu` 后端目前就是这样【确认】。
- **迁移/快照仍然不支持**，和模型其它部分一样。
- 替代办法（都没采用，记在这里是为了以后不用重新想）：定时 `screendump` 会漏帧且引入宿主时钟；在客体里截屏拿不到"模型看见了什么"；改 virtio-gpu 源码会破坏"不改上游源码树"的规则。

## 3. 帧号的像素编码（规范）

帧号的**权威载体是像素**。独立通道（LiteRPC、`/dev/bd_display0` 替身、辅助文件）只能用来确认，不能用来替代：证据表里 `frame_no_src` 必须是 `pixel`，否则该帧在报告里不算追到。

### 3.1 版面

- 一条**标记带**：64 个方格，水平排列，每格 `cell × cell` 像素，`cell` 默认 8。
- 默认位置：帧的左上角，x 从 0 开始，y 从 0 开始。`frame-mark-origin=bl` 时改为左下角（y 从 `height - cell` 开始）。
- 默认尺寸要求：宽 ≥ `64 × cell` = 512 像素，高 ≥ `cell` = 8 像素。
- 颜色：bit 1 = 纯白 `(255,255,255)`，bit 0 = 纯黑 `(0,0,0)`。带外的像素随意。
- 方格 `i`（0 起）携带第 `i` 位；8 位一字节，**字节内高位在前**（方格 0 是字节 0 的 bit 7）。

### 3.2 8 个字节

| 字节 | 内容 |
|---|---|
| 0 | 魔数 `0x5A` |
| 1 | 高 4 位 = 版本（当前 `1`），低 4 位 = kind |
| 2–5 | 帧号，无符号 32 位，**大端** |
| 6 | flags，当前全部保留，置 0 |
| 7 | CRC-8，覆盖字节 0–6 |

kind：`0` = in（应用/合成器交给显卡的帧）、`1` = eyeL、`2` = eyeR、`3` = test（离线回放、自造图）。

CRC-8：多项式 `0x07`（CRC-8/ATM），初值 `0x00`，不反转，不异或输出。

```python
def crc8(data):
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc
```

示例（可直接用来自测，三处实现已互校【确认】）：

| 帧号 | kind | 前 7 字节 | CRC-8 | 完整 8 字节 |
|---|---|---|---|---|
| 0 | 0 (in) | `5a10000000 0000` | `5b` | `5a1000000000005b` |
| 1 | 0 (in) | `5a10000000 0100` | `4e` | `5a1000000001004e` |
| 123 | 0 (in) | `5a10000000 7b00` | `6e` | `5a100000007b006e` |
| 0xDEADBEEF | 2 (eyeR) | `5a12deadbeef00` | `71` | `5a12deadbeef0071` |

（2026-12-12 更正：第一行原先写的 `…f1` 是笔误，正确的 CRC 是 `5b`；四行现在都由本节的 `crc8()`、`frame-mark.py encode` 与模型 hook `frame mark` 三方算过，一致。）

不想自己算就用 `userspace/tools/frame-mark.py encode <帧号> [--kind in|eyeL|eyeR|test]`，它打印 16 个十六进制字符；模型侧同样的查询是 hook `frame mark <帧号> [kind]`。两者和本文第 3.1/3.2 节是同一规范的三份实现，CI 里逐位比对。

### 3.3 判决规则（解码方）

对方格 `i`：取其**中心四分之一区域**（x 从 `i*cell + cell/4` 到 `i*cell + cell - cell/4`，y 同理），逐像素求亮度 `luma = (54*R + 183*G + 19*B) >> 8`，再取平均：

- 平均 ≤ 63 → bit 0
- 平均 ≥ 192 → bit 1
- 其它 → 整条带判为无效（原因 `level`）

魔数、版本、CRC 任一不符即整条带无效（原因 `magic` / `version` / `crc`）。尺寸不够是 `size`，`cell < 2` 是 `cell`。

### 3.4 合成器要做的事

1. 用自己的实现按 3.1–3.2 画带（请不要直接 import 参考实现，照规范写，这样两边一致才说明笔记读对了）。
2. 帧号从 1 开始、每帧 +1、不复用；模型默认丢弃重复帧号（`drop why=dup`）。
3. 带必须落在最终提交给显卡的那块 surface 的左上角，不能被缩放、旋转、裁切或后处理（B11 只做 Bypass 直通；DPU 模式下带会被 DFS 变换，那是 B15–B17 的事）。
4. 不要让别的东西盖住带。实测里内核的 fbcon 会清屏并从顶部写字；因此帧测试不要同时开 `console=tty0`，或者改用 `frame-mark-origin=bl`。
5. 宽度不足 512 像素时用 `--cell 4`（最小宽度 256）并把 `frame-mark-cell=4` 告诉模型，两边必须一致。
6. 附带写一份独立通道（可选）：帧号也放进自己的日志或 RPC，供交叉核对。模型目前只填 `aux_frame_no = -1`，B12 接上 `/dev/bd_display0` 替身后才会有值。

## 4. 模型属性

全部默认关闭：按 P0–P3 / B6 / B8 / B10 方式创建的设备行为和以前**逐字节一致**（不查 console、不挂监听器、不写文件、不产生 transcript 行）。

| 属性 | 默认 | 含义 |
|---|---|---|
| `frame-tap` | `off` | `console` = 在虚拟显卡的 console 上取帧 |
| `frame-console` | `""` | `""` = 第一个图形 console；也可写 `<device-id>[.<head>]` 或 `index:<n>` |
| `frame-dir` | `""` | 落盘目录（容器内路径）；`""` = 只写 transcript |
| `frame-mark` | `require` | `require` = 读不到标记就丢帧；`optional` = 读不到但整屏更新也收；`off` = 不解码，只收整屏更新。**只约束从模型外面来的帧**（console、回放）；模型自己产出的帧（`vivian_frame_emit`，B13 的眼后端）一律记录，见 [b13-eye-backend.md](b13-eye-backend.md) §5 |
| `frame-mark-cell` | `8` | 方格像素数，2–64 |
| `frame-mark-origin` | `tl` | `tl` 左上，`bl` 左下 |
| `frame-mode` | `unknown` | 声明的链路模式，原样记进证据表：`unknown` / `bypass` / `dpu` |
| `frame-max` | `0` | 最多记录多少输入帧，0 = 不限 |
| `frame-dup` | `off` | `on` = 重复帧号也记录 |
| `frame-csv-drops` | `off` | `on` = 每个被丢弃的更新也在证据表里占一行 |
| `frame-gate` | `off` | `display` = 屏没亮时不收外来帧，见 [b12-display-rpc.md](b12-display-rpc.md) §6 |
| `frame-inject` | `off` | 输入侧故障注入，`drop:<N>` 或 `replay:<N>`，见 §4.1 |

非法取值在 realize 阶段就被拒绝并给出原因【确认】。

Hook（`qom-set <dev> hook "..."`、`sim_ctl_svr` 或 scenario 文件，三个入口同一套词）：

| 命令 | 回复 |
|---|---|
| `frame status` | `ok tap=off\|console\|failed con=… w=… h=… fmt=… updates=… in=… out=… drops=… mark=… cell=… inject=off\|drop\|replay injected=… dir=… dump=on\|off` |
| `frame replay <宿主 PPM 路径>` | `ok seq=<n> frame=<n>` 或 `err <原因>` |
| `frame mark <帧号> [kind]` | `ok <16 个十六进制字符>` |
| `frame reset` | `ok`（清零计数器与序号，不动已落盘的文件） |
| `frame dump on\|off` | `ok`（默认 on。off 时证据表和 transcript 照样每帧记一行，只是不写 PPM 和旁注 JSON，`file` 列是 `-`；transcript 记一行 `dump on=…`。M5.10：bypass 一帧连两只眼约 80 MB，GPU 速度下一秒几帧，psl displaytest 只在要读的帧附近打开） |

### 4.1 输入侧故障注入 `frame-inject`（B14 追加）

**为什么要有**：B13 的故障注入都在**输出**一侧（拆掉眼后端、重放旧的眼帧），所以"每一帧都到了、没少、没重"这类判定（开发工具的 `model-continuity`）缺一个现场反向用例——没有办法让模型真的漏一帧，只能靠离线改抓取文件。这一项把注入放到输入一侧，补上这个缺口。

| 取值 | 行为 |
|---|---|
| `off`（默认，`""` 同义） | 不注入。管线与之前**逐字节一致** |
| `drop:<N>` | 外来帧每到第 N 个就吞掉一个：计数 `drops`、理由 `inject-drop`、一行 `X frame inject why=drop`；证据表里帧号出现**空洞** |
| `replay:<N>` | 外来帧每到第 N 个，就拿**上一帧的像素**顶替它：帧号、sha 都是旧的那一帧，证据表 `note=inject-replay`，一行 `X frame inject why=replay prev=<旧帧号>` |

N 的范围 1–1000000，非法取值在 realize 阶段拒绝【确认】。两点要知道：

1. `replay:<N>` **绕过重复帧检查**（否则注入出来的那一帧会按 `drop why=dup` 丢掉，看不到"旧帧被当成新帧记下来"这件事）。注入的那一行是唯一会带着旧帧号进表的情况，`note=inject-replay` 把它标出来——**判定方不要去读这个 note**，否则就不是盲测了；它只是让人看日志时不至于困惑。
2. 计数只数**能进证据表的**外来帧：`frame-max`、`frame-gate=display` 挡掉的帧不算在内，所以 `drop:2` 在关屏期间不会悄悄用完。`replay:<N>` 碰上第一帧（还没有"上一帧"）时不注入，记一行 `X frame inject why=replay-skipped reason=no-prev`。

注入只作用在**从模型外面来的**帧（console 取帧、`frame replay`），不碰模型自己产出的眼帧——那一侧的注入是 B13 的事（[b13-eye-backend.md](b13-eye-backend.md) §6）。

两条可以直接用的参数：

```
frame-inject=drop:3      # 每 3 帧漏 1 帧：帧号出现空洞，continuity 判定必须失败
frame-inject=replay:4    # 每 4 帧重放 1 次旧帧：判定必须认出这是旧帧
```

qtest 第 9 节验证了：默认关闭时 `inject=off injected=0`；`drop:2` 回放四帧只记下 1001 与 1003；`replay:2` 的第二行帧号与 sha 都等于第一行；第一帧没有可重放的前帧时按 `replay-skipped` 处理；6 种非法取值都在 realize 被拒【确认】。

## 5. 落盘与证据表

### 5.1 目录结构

```
<frame-dir>/
  frames.csv                     证据表，见 5.3
  in/<seq>-f<帧号>.ppm           输入帧（AP 交给显卡的那一帧）
  in/<seq>-f<帧号>.json          同名随帧元数据
  eyeL/<seq>-f<帧号>.ppm         左眼输出（B13 起才有）
  eyeL/<seq>-f<帧号>.json
  eyeR/…                         右眼输出
  test/…                         kind=test 的帧
```

`<seq>` 是该 kind 的 6 位十进制采集序号（从 `000000` 起）；`<帧号>` 是 6 位十进制帧号，读不到标记时写 `fnone`。例：`in/000000-f000001.ppm`。

### 5.2 规范载荷

每帧的规范载荷是 **`height` 行、每行 `width × 3` 字节、R、G、B 各 8 位、无填充**。落盘格式是二进制 PPM（`P6`，maxval 255），头部正是 `P6\n<w> <h>\n255\n`，和 QMP screendump 的输出格式相同，所以开发工具现有的读图代码可以直接用。

- `sha` 列和 sidecar 的 `sha256` 是对**规范载荷**（不含 PPM 头）算的 SHA-256，因此和显卡当时用的像素格式无关，编码方和解码方可以各自独立算出同一个值。
- `native_format` 记下 surface 当时的 pixman 格式（例如 `x8r8g8b8`），只用于排查；离线回放没有 surface，写 `-`。
- 转换规则：32 bpp 的格式按 pixman 的定义，在**一个宿主字节序的 32 位字**里取各通道；`r5g6b5` 在一个 16 位字里取，再线性扩到 8 位（`v*255/31`、`v*255/63`）。alpha 在 B11 丢弃（Alpha 的传法是 B15 的事，仍是【假设】）。

### 5.3 frames.csv

第一行是以 `#` 开头的表头，列顺序固定，逗号分隔，不加引号（所有字段都不含逗号）：

```
#seq,kind,frame_no,frame_no_src,aux_frame_no,width,height,stride,format,native_format,damage_x,damage_y,damage_w,damage_h,full,vtime_ns,vclock_ns,mode,meta_src,source,sha,file,status,note
```

| 列 | 取值 |
|---|---|
| `seq` | 该 kind 的采集序号，十进制 |
| `kind` | `in` / `eyeL` / `eyeR` / `test` |
| `frame_no` | 帧号，十进制；`-1` = 不知道 |
| `frame_no_src` | `pixel` / `aux` / `none` |
| `aux_frame_no` | 独立通道给的帧号；`-1` = 没有（B11 恒为 -1） |
| `width`,`height` | 像素 |
| `stride` | 规范载荷的行字节数，恒等于 `width*3` |
| `format` | 恒为 `RGB8` |
| `native_format` | surface 的 pixman 格式名，或 `-` |
| `damage_*` | 本次更新的 damage 矩形（见 2.2，别拿它当"改了哪里"） |
| `full` | `1` = damage 覆盖整屏 |
| `vtime_ns` | `QEMU_CLOCK_VIRTUAL`，纳秒 |
| `vclock_ns` | B8 时间同步的 V 侧时钟；时间同步没开时写 `0`，sidecar 里写 `null` |
| `mode` | 属性 `frame-mode` 声明的模式，模型不会自己推断 |
| `meta_src` | 元数据来源：`none` / `pixel` / `aux` / `dfs`（`dfs` 留给 B15+） |
| `source` | 帧从哪来：`console` / `replay` / `backend` |
| `sha` | 规范载荷的 SHA-256（64 个十六进制字符）；丢弃行写 `-` |
| `file` | 相对 `frame-dir` 的落盘路径，或 `-` |
| `status` | `ok` 或 `drop:<原因>` |
| `note` | 补充说明或 `-` |

丢弃原因：`nomark`（读不到标记）、`crc`、`dup`、`partial`、`max`、`no-surface`、`surface-size`、`surface-format`。每个原因在 transcript 里只记一条 `X frame drop why=… first=1`，总数看 `frame status` 的 `drops`。默认只有被采集的帧进表；要看丢弃行就打开 `frame-csv-drops`。

真实一行（第 9 节那次带客体的运行）：

```
0,in,1,pixel,-1,1280,800,3840,RGB8,x8r8g8b8,0,0,1280,800,1,27198498221,0,bypass,pixel,console,7caf4658fe426bd4d111da31ece1c16f5302311368807f950484a71df3da7cfb,in/000000-f000001.ppm,ok,-
```

### 5.4 随帧 sidecar

和 `.ppm` 同名的 `.json`，一行一个对象，字段名与证据表同义（`damage` 是 4 元数组，`full` 是布尔，`vclock_ns` 没有时是 `null`，另有 `mark_flags`）：

```json
{"seq":0,"kind":"in","frame_no":1,"frame_no_src":"pixel","aux_frame_no":-1,"mark_flags":0,
 "width":1280,"height":800,"stride":3840,"format":"RGB8","native_format":"x8r8g8b8",
 "damage":[0,0,1280,800],"full":true,"vtime_ns":27198498221,"vclock_ns":null,
 "mode":"bypass","meta_src":"pixel","source":"console",
 "sha256":"7caf4658…","status":"ok"}
```

### 5.5 transcript 行

流名 `frame`，数字按 transcript v2 的惯例是十六进制，帧号例外（十进制，方便肉眼比对）：

```
S frame tap con=<label> head= w= h=
S frame surface w= h= stride= fmt=<pixman 名> placeholder=0|1
S frame replay path=<转义> w= h=
S frame in seq= frame=<十进制> src=pixel|none kind= w= h= dmg=…,…,…,… full= mode= src2=console|replay sha=<前16位>
S frame out seq= frame= kind=eyeL|eyeR w= h= sha=
X frame tap-failed why=no-console|not-graphic|gl|already
X frame drop why=<原因> first=1
X frame replay-failed why=<原因>
X frame sink rc=<负 errno>
```

## 6. 合成图离线回放

不经合成器，把文件里的一张图按本接口喂进模型入口：

```
qom-set <dev> hook "frame replay /stageb/out/b11/x.ppm"
```

- 只接受二进制 PPM（`P6`，maxval 255），尺寸上限 16384×16384（B18 从 8192 提高：MR 链路帧在 DPU 模式下宽 8320，见 `docs/b18-mr-plan.md`）。
- 走的是和 console 完全相同的后半条路：解标记 → 去重 → 落盘 → 写证据表 → 调 B13 后端。证据表里 `source=replay`。
- 失败原因：`open`（打不开）、`magic`（不是 P6）、`header`、`size`（尺寸越界）、`maxval`、`short`（像素不足）、`dropped`（读到了但被丢弃规则拒了）。
- 造图：`userspace/tools/frame-mark.py new <out.ppm> <宽> <高> <帧号>` 生成"标记带 + 四角不对称标记（左上 1、右上 2、左下 3、右下 4 个方块）+ 确定性渐变"的测试图；`draw` 把带画进已有的 PPM。
- B11 只要求接口和最小实现，真正的后端（左右眼输出）是 B13。

## 7. `emu-hmd` 内核变体

`emu` 变体（[b10-emu-kernel.md](b10-emu-kernel.md)）不带头显输出补丁，继续原样给开发工具的自测用；DRM 租约测试用新增的 `emu-hmd`。

- 构建：`scripts/b11-hmd-build.sh prepare src kernel drivers modtree verify`（或 `all`）。
- 配置 = `emu` 的全部选项 + 唯一一处差异 `CONFIG_LOCALVERSION="-stageb-emu-hmd"`，所以版本号是 `6.12.58-stageb-emu-hmd`，模块树和 vermagic 不会和 `emu` 混。
- 源码补丁来自合成器会话的 `compositor/kernel/patches/`，**只读复制**到 `out/b11/kdir/patches/`（附 `SOURCE.txt` 记录来源和摘要），原件归合成器会话所有。
- 补丁不打进共享的内核源码树：脚本先在 docker 卷里用硬链接复制一份 `linux-<ver>-hmd`，把补丁要改的文件断开链接后再 patch，并检查原树没被改动。`base` / `debug` / `emu` 因此不可能受影响。
- 导出目录 `out/export/emu-hmd/`，布局与 `out/export/emu/` 完全一致（`kernelrelease`、`Image`、`config-<rel>`、`lib/modules/<rel>/{kernel,extra}`、`modules*.list`、`SHA256SUMS`、`EXPORT-INFO.txt`）。`out/export/emu/` 一个字节都不动，`verify` 会用 `SHA256SUMS -c` 复核这一点。
- 运行时参数（补丁提供）：`virtio_gpu.psl_hmd=<第几个输出>`、`virtio_gpu.psl_non_desktop=0|1`。两条时序来自合成器会话的笔记（4160×2176@90、3552×3840@72），它们是否与真机一致仍是【假设】。
- 帧测试照样可用：`scripts/b11-run-frame.sh --variant emu-hmd`【确认】。
- 两个导出的 `EXPORT-INFO.txt` 都带一行 `driver_commit=<40 位提交>`（开发工具会优先读它，不再从 `scripts/b10k-build.sh` 里读固定值）。这个值由 `scripts/b10k-build.sh restore` 解析归档提交后写进 `out/export/src/SRC-COMMIT.txt`，两个变体的导出都从那里取。`emu` 的导出因此只有 `EXPORT-INFO.txt` 变了，其余 42 个文件逐字节不变【确认】。

## 8. 对接清单

**合成器**：按第 3 节实现画带；帧号 1 起递增；带不被缩放/裁切；把 `cell` 与 `origin` 的取值告诉开发工具；不要和 `console=tty0` 同时跑。

**开发工具**：镜像 `psl-emu-vivian-qemu:1` 最后一次重打是 B14 之后（2026-12-12，`e8e1df8b3f84`，模型 `b14-2026-12-12T06:14:40Z`，容器内二进制 sha256 `1f910ba4…`）。历史版本都留了 tag：`pre-b14` = `868a30f85baf`（B12 那版，开发工具的 21 步自测在它上面过过）、`pre-b11` = `1324d822cf18`。每次重打都用 `docker/compare-emu-qemu.sh --old <上一版>` 核对过：属性只增不减、不加 `frame-*` / `display-*` 属性时两边的 `verify-emu-qemu.sh` 逐项相同（14 PASS / 0 FAIL）、带客体启动时设备 transcript 逐字节相同、新镜像能真的取到帧。B14 那次新增的属性只有 `frame-inject` 一个。

现场取帧要加的东西，全在一处列齐（容器内路径）：

| 位置 | 参数 |
|---|---|
| QEMU 命令行 | `-device virtio-gpu-pci`（2D，**不要** GL / virgl：模型拒绝 GL console 并 `error_fatal` 退出） |
| vivian-ep 属性，取帧 | `frame-tap=console`、`frame-dir=<容器内目录，必须可写>`、`frame-mode=bypass\|dpu`（只是写进证据表的标签） |
| vivian-ep 属性，可选 | `frame-mark=require\|optional\|off`（默认 require）、`frame-mark-cell=8`、`frame-mark-origin=tl\|bl`、`frame-max=<N>`、`frame-dup=on`、`frame-csv-drops=on`（调试用，会让表变得很大）、`frame-console=<id>`（有多个显示适配器时指定） |
| vivian-ep 属性，反向用例 | `frame-inject=drop:<N>`（漏帧）、`frame-inject=replay:<N>`（重放旧帧）：现场反向用例，§4.1；**正向跑的时候不要加** |
| vivian-ep 属性，左右眼（B13） | `frame-eyes=on`、`frame-eye-split=lr\|same\|tb`、`frame-eye-panel=<宽>x<高>`、`frame-eye-fit=crop\|nearest`、`frame-eye-tag=corner` |
| vivian-ep 属性，显示状态（B12） | `display=on`、`frame-gate=display`（屏不亮时不收外来帧）、`display-size-dpu` / `display-size-bypass`、`display-gate=boot`；见 [b12-display-rpc.md](b12-display-rpc.md) |
| 客体内核命令行 | 不要 `console=tty0`（文字控制台会自己刷屏，把标记带覆盖掉） |
| 客体模块（可选，B12） | `/dev/bd_display0` 替身：`emu` 用 `out/b12/kmod/psl_bddisplay.ko`，**`emu-hmd` 用 `out/b12/kmod-emu-hmd/psl_bddisplay.ko`**（同一份源码、各自内核的 vermagic，`scripts/b12-build-ap.sh all` 两个一起出） |

一条能直接用的例子：

```
-device virtio-gpu-pci
-device vivian-ep,...,frame-tap=console,frame-mode=bypass,frame-dir=/out/frames,frame-eyes=on,frame-eye-tag=corner
```

跑完读 `frames.csv`；判断"帧是否经过模型"用 `in` 行和 `frame_no_src=pixel`，不要用 `updates`（虚拟显卡开机时自己会发两次刷新）；要逐帧核对就用 `userspace/tools/frame-mark.py decode <ppm>` 独立解一遍；`userspace/tools/frame-capture.py <frame-dir> -o cap.json` 直接把证据表转成 `psl-display-capture/1`。

**断开模型就应失败的测试**（计划要求，已经写好）：`qtest-vivian-frame.py` 第 3、7 节断言 `frame status` 的计数和证据表行数，不只看 hook 回复——所以把取帧点拿掉、把帧喂给别处或重放旧帧时，`in` 与行数对不上，测试失败；`scripts/b11-run-frame.sh` 在客体写完带之后再核对证据表，表不存在或帧号对不上就返回 3。

## 9. 验证状态

（2026-12-15 注：表里的命令是 2026-12-12 的做法。现在模型用 `qemu/build-qemu-macos.py` 原生构建；qtest 用 `python3 qemu/test/run-native.py <日志前缀> --only frame`；`emu-hmd` 内核默认在 Builder VM 里构建，见 [m58-builder-kernels.md](m58-builder-kernels.md)；`build-qemu.sh` 和经 `stock/bringup/lib.sh` 的 `b11-run-frame.sh` 要 `PSL_STAGEB_RUNNER=docker`。）

【确认】（本机实际跑过）

| 项 | 命令 | 结果 |
|---|---|---|
| 模型构建 | `tools/workspace.py run stageb-qemu/qemu/build-qemu.sh` | 编译链接通过，`logs/qemu-build-last.log` |
| 无客体的全部接口 | `python3 qemu/test/qtest-vivian-frame.py` | **100 项**检查全过，含编码三方互校、证据表/sidecar/落盘、8 类拒绝原因、属性校验、监听器挂载与挂不上、两次运行 transcript 逐字节相同，以及第 9 节的输入侧注入（`drop:2` 的帧号空洞、`replay:2` 的旧帧号 + 旧 sha、无前帧时 `replay-skipped`、6 种非法取值被拒、默认 `inject=off`） |
| 带客体的整条路径 | `tools/workspace.py run stageb-qemu/scripts/b11-run-frame.sh` | `verdict=PASS`；客体往 `/dev/fb0` 写 3 条带（1280×800，stride 5120，32 bpp），模型采到帧号 1、2、3，落盘 3 张 PPM + 3 个 sidecar，独立解码器从落盘图里读回同样的帧号 |
| `emu-hmd` 内核与导出 | `scripts/b11-hmd-build.sh prepare src kernel drivers modtree verify` | 配置断言 418/418，内核 275 秒编完，21 个模块 vermagic 全是 `6.12.58-stageb-emu-hmd`，`psl_hmd` / `psl_non_desktop` 在 Image 和 `modules.builtin.modinfo` 里都在，`modprobe --show-depends` 对每个模块都解得出 |
| `emu-hmd` 上的取帧 | `scripts/b11-run-frame.sh --variant emu-hmd` | `verdict=PASS`，帧号 1、2、3，transcript 与 `emu` 那次逐字节相同（sha256 `25ea08e0…`） |
| `emu` 导出未受影响 | `shasum -a 256 -c out/export/emu/SHA256SUMS` | 见 `logs/b11-hmd-verify.log` 的 `non-OK lines: 0`；重新导出前后逐文件比对，只有 `EXPORT-INFO.txt` 的摘要变了 |
| capture 格式对接 | 第 11 节的交叉核对 | 开发工具的 `judge()` 接受本接口转出的 capture，`model-continuity` PASS |
| `emu-hmd` 的替身模块 | `scripts/b12-build-ap.sh kmod-hmd` | `psl_bddisplay.ko` 16392 字节，vermagic `6.12.58-stageb-emu-hmd`，与 `emu` 那份同源不同内核；**在 `emu-hmd` 客体里实际加载过没有：没有**（B14 的租约路径由开发工具会话跑；已过时：之后 `scripts/b12-run-display.sh --variant emu-hmd` 加载成功，`insmod 10 psl_bddisplay.ko rc=0 OK`，见 `logs/b12-display-emu-hmd.log`） |
| 原有链路没被 B11 破坏 | `run-all.sh`（新模型二进制，`--force`） | 12 个默认步骤全部 PASS：qtest 17/17（2224 项检查，含帧测试的 77 项）、P0 13/13、配置 a 9 个场景 ×2 全部 verdict=PASS 且 9/9 确定、a-sensor 两遍 transcript 相同、新增的 `b11-frame` 步骤 PASS。配置 a 的 164 个结果文件里 18 个不同，全部是记录 QEMU 二进制身份的 `qemu.txt`，和以往每次换模型一样 |

模型身份重新冻结为 `qemu/MODEL_VERSION` 的 `build_id=b11-2026-12-12T03:51:20Z`（overlay 42 个文件 `955ac850…`，二进制 `28f3409a…`），里面的 `previous=` / `change=` 两行写明所有 `frame-*` 属性默认关闭，因此冻结结果逐字节不变。

这一轮里 `run-all.sh` 抓到一处真实回归并已修：`qemu/test/qtest-skel.py` 断言 hook 词表是完整列表，新增的 `frame` 命令不在里面（119/121）。词表里补上了 `frame`。

【未验证】

（2026-12-15 注：下面前三条和 72/90 Hz 一条已过时。`psl displaytest` 从 M1 起在窗口和 DRM 租约两条路径上现场取帧，`ap-frames` 通过，例如记录 `20261215-160433`；72 → 90 Hz 切换由 B18f 和 M3 的 `hz-switch` 用例覆盖，见 [b18-mr-plan.md](b18-mr-plan.md) 的现状一节；`emu-hmd` 的替身模块已在客体里加载，见 `logs/b12-display-emu-hmd.log` 和 [b12-display-rpc.md](b12-display-rpc.md) §9。其余各条没有重新核对。）

- `ap[]` 侧（AP 提交的帧）和完整的 `psl displaytest` 用例都还没跑过，只核对了格式（第 11 节）。
- 开发工具镜像 `psl-emu-vivian-qemu:1` 已经重打（2026-12-12，含 B11/B12/B13，见第 8 节），不加 `frame-*` 属性时行为与上一版一致【确认】；但**用那个镜像实际取一次帧还没有做过**——开发工具那一侧的 `LiveAdapter` 接上之后才能验。
- 真正的 Wayland 合成器提交的帧、DRM 租约路径还没有。左右眼输出见 [b13-eye-backend.md](b13-eye-backend.md)，`/dev/bd_display0` 替身见 [b12-display-rpc.md](b12-display-rpc.md)。
- 72/90 Hz、模式切换、丢帧的时序行为（B18）。
- `r5g6b5` 和除 `x8r8g8b8` 之外的 surface 格式只在代码里支持，没有实际跑过。
- `frame-inject` 只在 qtest 的离线回放上验过，**没有在带客体的现场取帧里跑过**（`scripts/b11-run-frame.sh` 不加这个属性）；`emu-hmd` 的替身模块也还没在客体里加载过。

【假设】

- 帧内编码只是本虚拟链路的约定，和原厂帧内编码的关系未知；报告里必须标明这一点。
- 分眼方式、旋转方向、Alpha 传法、DFS 元数据常量、各类返回码——B11 一律不下结论。
- `emu-hmd` 的两条链路时序取自合成器会话的笔记，未经真机确认。

## 10. 给 B13 / B12 的接口

B13 的独立 CPU 后端（已实现，见 [b13-eye-backend.md](b13-eye-backend.md)）通过 `vivian_frame_set_sink()` 挂上来，每采到一帧输入就被调用一次：

```c
typedef int (*VivianFrameSinkFn)(void *opaque, const VivianFrameInfo *in,
                                 const uint8_t *rgb);
```

`rgb` 是第 5.2 节的规范载荷（`in->height` 行 × `in->width * 3` 字节），只在调用期间有效。后端用

```c
bool vivian_frame_emit(VivianFrame *f, VIVIAN_FRAME_EYE_L, in, w, h, rgb);
```

交回左右眼，落盘、证据表、transcript 由本模块统一处理，所以两眼输出和输入帧用同一套字段和同一个帧号。返回负 errno 会被记成 `X frame sink rc=…`。

B12 已经做完（[b12-display-rpc.md](b12-display-rpc.md)）：0x5003 的参数与实际帧尺寸的比对记在 `S vst frame-check` 行上，另有属性 `frame-gate=display` 让屏不亮时不收外来帧（记成 `drop:display-off`）。`aux_frame_no` 与 `meta_src=aux` 仍然恒为 -1 / `none`：带外帧号通道没有人需要，所以没有实现。

## 11. 与开发工具的 capture 格式对接

开发工具侧接收的中立格式是 `psl-display-capture/1`（`devtools/psl/displaytest.py` 的模块说明、`devtools/DESIGN.md` §7.1–§7.2）。本接口的字段与它一一对得上，转换脚本是 `userspace/tools/frame-capture.py`（`<frame-dir>` → capture JSON，不改 `devtools/` 下任何文件）。

| capture 字段 | 本接口的来源 |
|---|---|
| `frame.seq` | `frame_no`，且 `frame_no_src=pixel`；`-1` 或非 pixel → `null` |
| `frame.aux_seq` | `aux_frame_no`，`-1` 时不写（B11 恒为 -1，B12 起才有） |
| `frame.eye` | `kind`：`eyeL`→`"L"`，`eyeR`→`"R"`，`in`/`test`→`null`。眼标记不是另一套机制，就是第 3.2 节标记第 1 字节的 kind 半字节 |
| `frame.size` | `[width, height]` |
| `frame.t_ns` | `vtime_ns`（`QEMU_CLOCK_VIRTUAL`） |
| `frame.digest` | `sha`（规范载荷的 sha256） |
| `model[]` | `kind=in` 的 `status=ok` 行（`kind=test` 也归这里，额外带 `"replay": true`） |
| `left[]` / `right[]` | `kind=eyeL` / `kind=eyeR` 的行（B13 起才有，在那之前是空的） |
| `mode.link` | 属性 `frame-mode` → 证据表的 `mode` 列 |
| `mode.size` | 输入帧的 `[width, height]` |

**本接口不提供、必须由别处填的**（不是遗漏，是分工）：

- `ap[]` ——AP 提交到链路的帧，由开发工具自己采集。这一条必须保持独立观测：`model-disconnected` 反向用例的判定前提正是"`ap` 照样通过而 `model` 失败"，如果两边都来自模型取帧点，这个用例就失去意义。`frame-capture.py` 的 `--ap` 选项只给判定逻辑的离线自测用，生成的 capture 里 `source.ap_from_model` 会标成 `true`。
- `rpc[]` ——B12（VstService / XrDisplay）。
- `mode.panel_size` / `refresh_hz_nominal` / `path` ——面板尺寸、标称刷新率、上屏方式（窗口 / 租约）由开发工具和合成器决定，脚本只做命令行透传。

**两处命名差异，别混**：

1. 证据表的 `seq` 列是**采集序号**（第几次采到），capture 里的 `frame.seq` 是**帧号**（画进像素的那个）。转换时 `frame.seq` 取的是 `frame_no` 列，不是 `seq` 列。
2. 证据表用 `-1` 表示"不知道"，capture 用 `null` / 省略。

**判定方对数据的额外要求**（读 `judge()` 得到的，不是本接口能保证的）：至少 `MIN_FRAMES`（当前 8）个**不同**的帧号才算"帧在流动"；`ap[]` 的帧号集合必须覆盖 `model[]`（模型收到 AP 没提交过的帧号算失败）；所有帧的尺寸要等于 `mode.size`。`scripts/b11-run-frame.sh` 只画 3 帧（`--frames N` 可调），够验证取帧点，不够喂 `judge()`。

交叉核对【确认】：把 `scripts/b11-run-frame.sh` 那次运行的证据表转成 capture，直接调用开发工具的 `judge(cap, 3)`（只读导入，没动 `devtools/`），7 个检查点里 `model-continuity` 判 PASS（帧号 1–3 一个不缺），其余全部因为 `ap[]`、`left[]`、`right[]`、`rpc[]` 为空而失败——正是当前分工下应有的结果，说明字段名和类型两边对得上。
