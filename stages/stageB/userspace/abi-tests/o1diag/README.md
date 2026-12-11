# abi-tests/o1diag：开放项 O-1 的诊断工具（不属 P3 矩阵）

用途：确定调试内核（b-debug）`abi-disruptive` 中 lr18 失败的原因（`docs/p3-fixes.md` "O-1 跟进"）。只在客体用户态加观测，不改驱动、不改设备模型。

| 文件 | 内容 |
|---|---|
| `make-o1diag.py` | 由修复前的 `abi-tests.c`（sha256 `71939f69…`，冻结副本 `out/p3/o1/abi-tests.c.orig`）生成诊断副本：只有加 `--o1*` 选项时才多做事（选项说明见脚本头注释） |
| `build.sh` | 生成 + 在 `psl-stageb-base:1` 里按 `userspace/build.sh` 的同一组标志编译 → `out/p3/o1/diag/bin/abi-tests-o1diag`；组装诊断 payload：`out/p3/o1/diag/payload/`（= 冻结的 `abi-common` payload，只换 `bin/abi-tests`）与 `payload-strace/`（再加 strace） |
| `abi-tests-o1diag.c` | `make-o1diag.py` 的输出（随最后一次 `build.sh` 更新，供阅读） |

诊断选项（经内核命令行 `psl.ut.abi=--disruptive,--o1trace,…` 传入，`drivers/test/p3/run-b.sh --append`，其余与矩阵的 `abi-disruptive` 配方完全相同）：
- `--o1trace`：lr16 / lr18 期间每次打开 LiteRPC 节点前记录 `/dev` 节点（lstat 的 major:minor 或不存在）与同一设备 sysfs `dev`、打开结果与 errno、lr16 各阶段时间、`/dev` 与 sysfs 列表；任何打开失败时再用 sysfs 的设备号 `mknod` 私有节点打开一次（判断内核侧是否就绪）。CLOCK_MONOTONIC 时间戳；lr16 / lr18 开头各往 `/dev/kmsg` 写一个标记，用来对齐 printk 时钟。
- `--o1watch`：lr16 前到 lr18 后的观察进程：全部 uevent（NETLINK_KOBJECT_UEVENT 组 1，即 `mdev -d` 收的同一组播）与 `/dev` 的 inotify 事件（节点建 / 删 / 属性），带时间戳。
- `--o1early`、`--o1early=imm`：在 lr16 末尾 / lr16 一看到 sysfs 控制设备回来就立刻做 lr18 的第一步（新建并打开一个端点）并记录结果。
- `--o1priv=2`：打开失败后改用私有节点继续。`--o1delay=MS`：lr18 开头先睡 MS 毫秒。

运行：`out/p3/o1/run-diag.sh TAG debug|base PAYLOAD EXTRAS`（包装 `run-b.sh`，运行目录 `out/p3/o1/runs/TAG/`，日志 `logs/p3-o1-diag-TAG[-debug].log`）。输出在 TAP 里是 `# o1:` / `# o1w:` 注释行。
