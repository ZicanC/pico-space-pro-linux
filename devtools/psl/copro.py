"""psl copro …：在目标上运行 copro-cli（pico-copro 的命令行工具；local：依赖逆向得来的协议）。

- 模拟器（/etc/psl/emulator 存在且装了 psl-copro-sim）：经 psl-copro-env 接到 copro-sim（LD_PRELOAD 垫片）。
- 其它目标：sudo copro-cli（设备节点需要 root）。只有已知只读的子命令（domains、lookup、lq-info、help、
  pose --no-start）可以直接跑；其余一律视为会向协处理器下发命令（imu、pose、track-cmd 以及将来新增的命令），
  在非模拟器目标上要求 --allow-write（默认拒绝），与 pico-copro README 的“真机测试顺序”一致。
本文件是原创的薄封装，不含协议知识；copro-cli 本身来自 local 包 pico-copro。
"""
from __future__ import annotations

import argparse
import shlex

from psl import common as C
from psl import target as T

READ_ONLY_CMDS = {"help", "--help", "-h", "domains", "lookup", "lq-info"}


def is_write(cli_args) -> bool:
    """默认拒绝：不在只读名单里的子命令都当作会下发命令。"""
    if not cli_args:
        return False
    if cli_args[0] in READ_ONLY_CMDS:
        return False
    return not (cli_args[0] == "pose" and "--no-start" in cli_args)


def remote_cmd(cli_args) -> str:
    a = " ".join(shlex.quote(x) for x in cli_args)
    return ("if [ -e /etc/psl/emulator ] && command -v psl-copro-env >/dev/null 2>&1; then "
            "exec psl-copro-env copro-cli %s; "
            "elif command -v copro-cli >/dev/null 2>&1; then exec sudo copro-cli %s; "
            "else echo '目标上没有 copro-cli：psl pkg install pico-copro' >&2; exit 127; fi" % (a, a))


def cmd_copro(args) -> int:
    cli_args = list(args.cli_args or [])
    if cli_args and cli_args[0] == "--":
        cli_args = cli_args[1:]
    if not cli_args:
        cli_args = ["help"]
    t = T.get(args.target)
    if t.kind != "emu" and is_write(cli_args) and not args.allow_write:
        C.die("copro-cli %s 会向协处理器下发命令；在非模拟器目标上需要显式加 --allow-write" % cli_args[0])
    return C.run(t.ssh_cmd(remote_cmd(cli_args)), check=False, timeout=args.timeout).returncode


def register(sub) -> None:
    p = sub.add_parser("copro", help="在目标上运行 copro-cli（domains / lookup / lq-info / imu / pose；local）")
    T.add_target_arg(p)
    p.add_argument("--allow-write", action="store_true", help="允许在非模拟器目标上执行会下发命令的子命令")
    p.add_argument("--timeout", type=float, default=120)
    p.add_argument("cli_args", nargs=argparse.REMAINDER, help="copro-cli 的参数，例如 domains 或 lookup <服务名>")
    p.set_defaults(func=cmd_copro)
