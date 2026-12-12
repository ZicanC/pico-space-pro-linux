"""psl copro …：在目标上运行 copro-cli（pico-copro 的命令行工具；local：依赖逆向得来的协议）。

- 模拟器的 copro-sim 后端（/etc/psl/emulator 的内容是 copro-sim，装了 psl-copro-sim）：经 psl-copro-env 接到
  copro-sim（LD_PRELOAD 垫片）。带设备模型的后端有真正的设备节点，与真机一样直接跑。
- 其它目标：sudo copro-cli（设备节点需要 root）。只有已知只读的子命令（domains、lookup、lq-info、help、
  pose --no-start）可以直接跑；其余一律视为会向协处理器下发命令（imu、pose、track-cmd 以及将来新增的命令），
  在非模拟器目标上要求 --allow-write（默认拒绝），与 pico-copro README 的“真机测试顺序”一致。
本文件是原创的薄封装，不含协议知识；copro-cli 本身来自 local 包 pico-copro。
"""
from __future__ import annotations

import argparse
import shlex
from typing import List, Tuple

from psl import common as C
from psl import target as T

READ_ONLY_CMDS = {"help", "--help", "-h", "domains", "lookup", "lq-info"}
# psl copro 自己的选项。copro-cli 没有同名选项，所以出现在 copro-cli 参数里时一定是写错了位置
PSL_FLAGS = ("--allow-write",)
PSL_VALUE_OPTS = ("--timeout", "--target", "-t")


def is_write(cli_args) -> bool:
    """默认拒绝：不在只读名单里的子命令都当作会下发命令。"""
    if not cli_args:
        return False
    if cli_args[0] in READ_ONLY_CMDS:
        return False
    return not (cli_args[0] == "pose" and "--no-start" in cli_args)


def misplaced_options(cli_args) -> Tuple[List[str], List[str]]:
    """copro-cli 参数里混进来的 psl 选项（cli_args 是 REMAINDER：第一个 copro-cli 参数之后的一切，包括
    `psl copro imu 10 --allow-write` 里的 --allow-write，都会原样交给 copro-cli）。返回 (psl 选项, 其余参数)。"""
    moved: List[str] = []
    rest: List[str] = []
    i = 0
    while i < len(cli_args):
        a = cli_args[i]
        if i > 0 and a in PSL_FLAGS:
            moved.append(a)
        elif i > 0 and a in PSL_VALUE_OPTS:
            moved += cli_args[i:i + 2]
            i += 1
        elif i > 0 and (a.startswith(("--timeout=", "--target=")) or (a.startswith("-t") and not a.startswith("--"))):
            moved.append(a)             # --timeout=5、--target=dev、-tdev
        else:
            rest.append(a)
        i += 1
    return moved, rest


def remote_cmd(cli_args) -> str:
    # 不用 exec、最后 exit $?：copro-cli 被信号结束时退出码是 128+信号（否则 ssh 只能报 255，像连接失败）
    a = " ".join(shlex.quote(x) for x in cli_args)
    # 只有后端标记是 copro-sim 的模拟器走垫片；其它（真机，或模拟器里带设备模型的后端）有真正的设备节点
    return ("if grep -qx copro-sim /etc/psl/emulator 2>/dev/null && command -v psl-copro-env >/dev/null 2>&1; then "
            "psl-copro-env copro-cli %s; "
            "elif command -v copro-cli >/dev/null 2>&1; then sudo copro-cli %s; "
            "else echo '目标上没有 copro-cli：psl pkg install pico-copro' >&2; exit 127; fi; exit $?" % (a, a))


def cmd_copro(args) -> int:
    cli_args = list(args.cli_args or [])
    if cli_args and cli_args[0] == "--":
        cli_args = cli_args[1:]
    moved, rest = misplaced_options(cli_args)
    if moved:
        C.die("psl 的选项要写在 copro-cli 参数前面（写在后面会原样交给 copro-cli）：psl copro %s"
              % C.quote(moved + rest), 2)
    if not cli_args:
        cli_args = ["help"]
    t = T.get(args.target)
    if t.kind != "emu" and is_write(cli_args) and not args.allow_write:
        C.die("copro-cli %s 会向协处理器下发命令；在非模拟器目标上需要显式允许，--allow-write 要写在 copro-cli 参数"
              "前面：psl copro --allow-write %s" % (cli_args[0], C.quote(cli_args)))
    return C.run(t.ssh_cmd(remote_cmd(cli_args)), check=False, timeout=args.timeout).returncode


def register(sub) -> None:
    p = sub.add_parser("copro", help="在目标上运行 copro-cli（domains / lookup / lq-info / imu / pose；local）")
    T.add_target_arg(p)
    p.add_argument("--allow-write", action="store_true", help="允许在非模拟器目标上执行会下发命令的子命令")
    p.add_argument("--timeout", type=float, default=120)
    p.add_argument("cli_args", nargs=argparse.REMAINDER,
                   help="copro-cli 的参数，例如 domains 或 lookup <服务名>（psl 的选项要写在它们前面）")
    p.set_defaults(func=cmd_copro)
