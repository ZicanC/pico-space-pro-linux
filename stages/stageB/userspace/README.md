# userspace：P1–P3 客体用户态（key: userspace）

范围：pico-copro 基线副本与补丁、aarch64 构建（静态 copro-cli / test_host / abi-tests / driver-native，`libpicocopro.so`，`/payload/lib` 布局）、内核 ABI 一致性测试。原生差分运行器、strace 记录与 payload 见 `difftest/native/README.md`。`userspace/bionic/` 属 bionic 负责人，不在本文范围。
标记：【确认】= 有运行证据（日志路径）或直接引用；【推断】= 推理 / 设计选择。

## 1. 目录

| 路径 | 内容 |
|---|---|
| `pico-copro/` | `WORK/pico-copro` 的逐字节副本（src、include、tools、tests、Makefile、README、`difftest/{driver.c,mini.h,crt_bionic.c}`、旧输出 `difftest/out/{vendor,mine}.out`），`SOURCE.txt` 记来源与每个文件的 sha256；**不改** |
| `pico-copro-patches/` | 构建时可选的修正（`PICO_PATCHES=1`），每个补丁的说明见其 README |
| `abi-tests/abi-tests.c` | 内核 ABI 一致性测试（静态、TAP，§3） |
| `sensor-tests/sensor-abi.c` | B8：传感器内核 ABI 测试（静态、TAP；`docs/b8-userspace.md` §4）。同目录的 `sensor-smoke.c` 属另一位作者 |
| `build.sh` | 宿主机入口：在 `psl-stageb-base:1` 里构建 + 无设备自测 + 组装 payload |
| `tools/build-in-container.sh` | `build.sh` 的容器内部分 |
| `tools/copy-pico-copro.sh` | 重新拷贝 / `--check` 校验副本与 `SOURCE.txt` 一致（来源的后续变化只提示；`--check-origin` 才判失败，见 `pico-copro-patches/README.md`） |

B8（传感器 / 时间同步）的补丁 0003–0006、`copro-cli-b8`、`payload/b8` 与新运行名见 `docs/b8-userspace.md`。

2026-12-15 补：
- 2026-12-14 起 `build.sh`、`bionic/build-root.sh` 只在 `PSL_STAGEB_RUNNER=docker` 时运行，没有不用 Docker 的版本。`dfs/` 例外，`dfs/build.sh` 默认在 Builder VM 里构建（`psl build system` 的 `stageb-dfs-decoder` 一步）。
- `pico-copro/` 是冻结副本，`README.md` 也在 `SOURCE.txt` 的校验里，不能改。它里面“负载上限约 488 字节”和“名字服务的注册机制未知”两条已被更正：上限是 1000，建并打开名为 `svr-<名字>` 的端点就是注册。见 [README](../README.md) §8。

## 2. 构建

```
userspace/build.sh [--patches 0|1] [--no-selftest]     # 日志 logs/p1-userspace-build.log（UT_LOG 可改）
```
- pico-copro 两份都编：`out/userspace/build/pico-copro-p0`（基线）与 `-p1`（打补丁）；用 pico-copro 自己的 Makefile：`make CC=gcc libpicocopro.a libpicocopro.so`，`make CC=gcc LDLIBS=-static copro-cli test_host`。两份 0 警告、`copro-cli` / `test_host` 静态、`test_host` 在 aarch64 上 `90 checks, 0 failures`【确认】`logs/p1-userspace-build.log`。`--patches` 只决定装进 `bin/`、`lib/` 与 payload 的是哪一份（默认 0）。
- 其余：`driver-native-static`（静态，链 `libpicocopro.a`）、`driver-native-dl`（dlopen）、`copro-driver`（原 `driver.c` 不改，`clang-19 … -ldl`，标志同旧 `run.sh`）、`abi-tests`（`gcc -static -Werror`）、`strace`（base 镜像的动态 strace 6.13；Debian trixie 无静态 strace 包【确认】`apt-cache search`）。
- `/payload/lib`：`ld-linux-aarch64.so.1`、`libc.so.6`、`libdl.so.2`、`libpthread.so.0`（psl-stageb-base:1 的 glibc 2.41）+ `libpicocopro.so`；构建时用 `ldd` 核对 strace、driver-native-dl、copro-driver、libpicocopro.so 的闭包都在其中【确认】。payload 里有 `lib/ld-linux-aarch64.so.1` 时 initramfs 构建器自动建 `/lib/ld-linux-aarch64.so.1` 链接（`docs/p0-stock-boot.md` §2.1）。
- 产物：`out/userspace/{bin,lib,payload/{abi,scenario,cli},BUILDINFO.txt}`（BUILDINFO 记工具版本、补丁 sha256、每个产物的 sha256）。工具链：gcc 14.2.0、clang 19.1.7、glibc 2.41。

无设备自测（容器内，默认开）：三种场景运行器 1 s 等待后报 `TIMEOUT`、第 1 步 NULL、退出码 4；用法错 2、坏库 3；`abi-tests --wait 1` 恰好 lr01 / lq01 两项 `not ok`、其余 SKIP、退出码 1；copro-cli 报缺设备；容器内 strace + 规范化可用【确认】`logs/p1-userspace-build.log`。

## 3. ABI 一致性测试（`abi-tests`）

只用原始系统调用（不经 pico-copro），被测的是内核 ABI。每条 `docs/p0-dep-literpc-litequeue.md` (C) 一个用例（编号 LR1–13 / LQ1–11 = (C) 中 LiteRPC / LiteQueue 列表的序号），外加 `docs/p0-feasibility.md` §8 列出的场景未覆盖行为；期望值抄自规格文本，来自设备模型选择的值（TestQueue 几何、sim_ctl 回复文本）标"模型"。Vivian 侧动作经 LiteRPC 调 sim_ctl_svr（`echo`、`produce`、`create-queue`、`call`、`ap-queue`、`ns-query-raw`、`lq-reply-len`，`docs/device-spec.md` §16）。

```
abi-tests [--wait S] [--only lr|lq|ID[,ID..]] [--traps|--no-traps] [--disruptive] [--exhaustive]
          [--timeout S] [--stall-ctl PATH] [--lq-state-ctl PATH] [--list]
```
- 每个用例在 fork 出的子进程里跑（崩溃 / 超时只影响本项，`alarm` 60 s，慢项 180 s），失败的破坏性用例之后父进程恢复 stall = 0 / LiteQueue online。
- 前提（并发等待 `--wait` 秒）：LiteRPC 控制设备、`/dev/lq` 在线、sim_ctl_svr（名字服务查到且 `echo` 回显）、COPRO 表里有 TestQueue。缺前提时 lr01 / lq01 报 `not ok`，依赖它的用例 `SKIP prereq: …`。
- 栈自动识别（`/sys/module/psl_*` = 自写，`copro_*` = 原厂）；**panic 陷阱**（lr15 未终止名字查询、lq20 29 字节 LiteQueue 回复，`p0-feasibility.md` §3.5）只在自写栈上跑。
- 输出 TAP 13：结果行 `ok N - <id> <标题> [<规格引用>]`；`# info:` 为信息行（配置间可不同），`#   FAIL (line L) <表达式>: …` 解释失败。P3 只比较结果行（`ut-results.py` 生成 `abi.results`）。退出码 0 = 无 `not ok`。

| id | 规格 | 期望（摘要） | 需要 | 原厂栈 a 实测 |
|---|---|---|---|---|
| lr01 | LR1 | `literpc` class；`literpc_ctrl0/device/name` = `rpmsg_chrdev:A55\n`；`/dev` 节点号与 sysfs `dev` 一致 | — | **ok** |
| lr02 | LR11、Part I §1 | `literpc0` = `svr-FIXED_ADDR_0`，`addr` = `0\n` | | **ok** |
| lr03 | LR2、LR3 | CREATE 返回 0；子设备在控制设备下与 class 下；`ept_name` = 完整 100 字符名 + `\n`；未打开 `addr` = `4294967295\n`；节点出现 | | **ok** |
| lr04 | LR2 | 同名 CREATE 两次都成功，两个设备 | | **ok** |
| lr05 | LR2、Part I §2 | 控制设备未知 ioctl（含主线 `0x4028b501`）→ EINVAL（先判命令）；CREATE 坏指针 → EFAULT | | **ok** |
| lr06 | LR4 | open 分配 0x400..0x7ff | | **ok** |
| lr07 | LR4 | 第二次 open → EBUSY | | **ok** |
| lr08 | LR4 | 固定 src 0x3f0 生效；同地址第二个端点 open → EINVAL；第一个关闭后可用 | | **ok** |
| lr09 | LR5、LR3 | close 保留设备与节点、`addr` 复位；重新 open 分新地址；未读消息丢弃 | （sim_ctl） | **ok**（sim_ctl 部分未查） |
| lr10 | LR6 | 端点未知 ioctl → EINVAL；DESTROY → 0、sysfs 目录与节点消失；之后 read/write EPIPE、poll POLLERR | | **ok** |
| lr11 | LR7 | 一次一条；头 = 对端地址 + 本端地址；seqno 回显；截断后余下丢弃（EAGAIN）；空队列 O_NONBLOCK EAGAIN | sim_ctl | skip（sim_ctl：V 侧名字服务未回复） |
| lr12 | LR8、LR10 | 16 / 1017 / 1100 字节 → EINVAL；dst 0xffffffff → EINVAL；17 字节 → 17；1016 字节（负载 1008，src 字段填垃圾）→ 1016，回复 995 字节 | （sim_ctl） | **ok**（sim_ctl 部分未查） |
| lr13 | LR9 | 有消息 revents = POLLIN\|POLLRDNORM；从不 POLLOUT | sim_ctl | skip（sim_ctl：V 侧名字服务未回复） |
| lr14 | LR11 | Vivian 经 AP 名字服务调已打开的 `svr-abi_echo` → `reply:pong:ping`；已建未打开 / 不存在 → `no-server`（模型文本） | sim_ctl | skip（sim_ctl：V 侧名字服务未回复） |
| lr15 | LR11（陷阱） | 28 字节无 NUL、29 字节名字 → `ffffffff`；之后正常查询仍解析 | sim_ctl，自写栈 | skip（陷阱） |
| lr16 | LR12 | PCI remove → 全部 `literpc*` 消失；rescan → `literpc0` 重新是名字服务 | `--disruptive` | skip |
| lr17 | LR13 | 内核导出符号：用户态不可观察 | — | skip（N/A） |
| lr18 | LR8、Part I §4 | stall 时 write → EBUSY，read / open 不受影响；解除后恢复 | sim_ctl、stall 控制 | skip（sim_ctl：V 侧名字服务未回复） |
| lr19 | LR4 | 地址池耗尽 → ENOMEM | `--exhaustive` | skip |
| lq01 | LQ1 | `/dev/lq` 是 `/sys/class/misc/lq/dev`；open/close 无副作用；+4 == 1 | — | **ok** |
| lq02 | LQ2 | 0x6c01 → -1 errno 524 | | **ok** |
| lq03 | LQ2、LQ4、LQ7 | OPEN TestQueue：返回 映射号<<12、= 0（模型：COPRO 第 0 项）、e_sz 0x40 / e_cnt 8（模型）、addr 页对齐且在区域 19 [0x2_13c0_2000, 0x2_1400_0000) | TestQueue | skip（模型无 TestQueue） |
| lq04 | LQ2 | OPEN 未命中 → -1 EPERM，参数不被改写 | | **ok** |
| lq05 | LQ2 | CLOSE 命中 0（可重复）、未命中 EINVAL；OPEN 两次都成功 | | **ok**（命中部分因无 TestQueue 未查） |
| lq06 | LQ2 | 0x6c05 → 0（名字无关） | | **ok** |
| lq07 | LQ2 | 未知命令（0x6c00、0x6c06、0x6cff、`_IOWR('l',2,48)`、0x4088b501）→ EINVAL | | **ok** |
| lq08 | LQ2 | 所有命令（含 CREATE、WAKEUP、未知命令）先拷 48 字节：只有 32 字节可读 → EFAULT | | **ok** |
| lq09 | LQ2、LQ3 | 32 字节无 NUL 名字被强制 name[31]=0 后命中 31 字符队列；比较止于 NUL；`TestQueueX` 未命中 | sim_ctl、TestQueue | skip |
| lq10 | LQ3、Part III #9 | 空名字命中第一个全零项：e_sz/e_cnt/addr = 0；有模型服务时映射号 = 128（AP 表优先、默认空）；CLOSE "" → 0 | | **ok**（映射号 0：无 AP 实例） |
| lq11 | LQ5、LQ6 | 偏移 0x12345000 映射状态页，两个映射同一页（+0x10 写读），字 0/1/0 | | **ok** |
| lq12 | LQ5 | 队列映射长度必须 = round_up(e_sz·e_cnt+0x40, 4096)：TestQueue 4096 可、8192 EINVAL；AbiBigQ（256×32）12288 可、8192 / 16384 EINVAL | TestQueue 或 sim_ctl | skip |
| lq13 | LQ5、Part II §7 | 页偏移 256、0x12344、0x12346 → EINVAL | | **ok** |
| lq14 | LQ9 | 队列 +0 wr_idx < e_cnt；`produce 1` 后 +1；元素按 §13.2 图样（字节 i = (seq·7+i)&0xff，+0x10 = seq） | sim_ctl、TestQueue | skip |
| lq15 | LQ2 | 0x6c03 清表项：之后 OPEN EPERM；再 DESTROY EINVAL | sim_ctl | skip |
| lq16 | LQ3、LQ4、LQ8 | AP 队列映射号 128+i、addr 为页对齐 AP DMA 地址、可映射；同名 COPRO 项存在时仍命中 AP 表 | sim_ctl（`ap-queue`） | skip |
| lq17 | LQ10、LQ1、LQ6 | offline：+4 = 0、`/dev/lq` 消失、旧 fd OPEN -1、队列 mmap EINVAL；online：节点回来、状态 {0,1,0,0}（+0xc 被清）、旧 fd 恢复工作 | LiteQueue 状态控制 | **ok**（重新上线 76.7 s：模型不回建实例命令，51 次重试） |
| lq18 | LQ2、LQ5、LQ6 | stall：+8 = 1；全部 ioctl（含未知命令）EBUSY、队列 mmap EBUSY；解除后 +8 = 0 | stall 控制 | **ok**（队列 mmap 部分因无 TestQueue 未查） |
| lq19 | LQ11 | 内核导出符号：N/A | — | skip（N/A） |
| lq20 | LQ8（陷阱） | `lq-reply-len 29` 后 offline/online：不崩溃、重试后带 AP 实例上线 | sim_ctl、状态控制，自写栈 | skip（陷阱） |

"原厂栈 a 实测"列 = 原厂 GKI + 13 个原厂模块 + `psl_copro_testctl.ko` + 共享卷 `psl-stageb-qemu` 的设备模型（二进制 sha256 75211750…，2026-12-11T00:50:31Z 构建：已有 rpmsg 通道 `rpmsg_chrdev:A55`，尚无 V 侧名字服务 / sim_ctl_svr、COPRO 表内容、建实例回复）上的最终结果：**23 ok / 0 not ok / 16 skip**。不需要 Vivian 服务的 LiteRPC 用例（lr01–lr10、lr12）与能跑的 LiteQueue 用例全部通过：规格里的 CREATE 不查重、未知 ioctl EINVAL / 坏指针 EFAULT、open 时分配 0x400..0x7ff（实测 0x404）、二次 open EBUSY、固定地址冲突 EINVAL、close 保留设备且 `addr` 复位、DESTROY 后 EPIPE / POLLERR、write 长度窗口与 dst 0xffffffff EINVAL、errno 524 / EPERM / EINVAL、48 字节先拷（EFAULT）、stall 时 EBUSY、状态页、离线 / 上线（无建实例回复时 76.7 s 重新上线）都在原厂模块上得到运行验证【确认】`logs/p1-userspace-a-abi.log`。同一用例在较早的骨架模型上（无 rpmsg 通道）为 12 ok / 1 not ok（lr01）/ 26 skip（日志已被最终运行覆盖，本段数字以最终运行为准）。主线内核无驱动：lr01、lq01 `not ok`，其余 SKIP【确认】`logs/p1-userspace-m0-abi.log`。

## 4. 已验证 / 未验证

【确认】（证据见 `difftest/native/README.md` §7）：构建与自测；主线内核（m0）上三个 payload 全部启动、程序运行、等待超时路径与错误报告正确；两次运行逐字节相同；原厂内核（a）上 static 程序与 strace 可用、`test_host` 通过、ABI 用例 23 项对原厂模块通过（0 失败）、场景跑到第 1 步的名字查询（V 侧名字服务未实现）；bionic 变体能对原厂运行时 APEX 链接。
未验证：需要 Vivian 服务（sim_ctl_svr、名字服务、tracking、COPRO 表）的 ABI 用例与完整 15 步场景（设备模型 SERVICES 层与自写驱动，P1-6 以后）；自写驱动上的任何用例（配置 b / c）；`lr16` / `lr19`（选项开启才跑）；陷阱用例（需自写栈）。

## 5. 归属与产物

本任务拥有：`userspace/**`（`userspace/bionic/**` 除外）、`difftest/native/**`、`logs/p1-userspace-*.log`。构建与运行产物在 `out/userspace/`（`build/ bin/ lib/ payload/ selftest/ runs/ work/ bionic-check/`；`work/` 里的 initramfs 含原厂模块，只在 `out/` 下，不分发）。
