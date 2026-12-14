"""psl simulator start|smoke|profile|replay|prepare：交互式模拟器（里程碑 M5.5–M5.6）。

在 Mac 上用原生 QEMU（HVF 加速）启动空间桌面，开一个 Mac 窗口，用鼠标键盘控制视角和窗口。
真正的实现在 WORK/simulator/interactive/launch.py（宿主程序，只用标准库），这里只是转过去：
  psl simulator start [--mode fast|full] [--link bypass|dpu|mr] [--display cocoa|none] [--size WxH] …
  psl simulator smoke [--mode fast|full] [--link …]   无窗口自测：启动、经 QMP 注入鼠标键盘、量启动用时 / 帧率 / 延迟
  psl simulator prepare                 只编译客体程序（默认在 Builder VM 里）
完整模式（--mode full）经阶段 B 的 Vivian 模型出图。说明见 simulator/interactive/README.md。
"""
from __future__ import annotations

import argparse
import os
import sys

from psl import common as C

LAUNCHER = C.WORK / "simulator" / "interactive" / "launch.py"


def cmd_simulator(args) -> int:
    if not LAUNCHER.is_file():
        C.die("找不到 %s（先运行 tools/workspace.py prepare）" % LAUNCHER)
    argv = [sys.executable, "-B", str(LAUNCHER)] + args.rest
    os.execv(sys.executable, argv)
    return 0


def register(sub) -> None:
    p = sub.add_parser(
        "simulator", help="交互式模拟器（M5.5）：在 Mac 上一条命令启动空间桌面，用鼠标键盘操作",
        description="转到 WORK/simulator/interactive/launch.py：start（开窗口）、smoke（无窗口自测）、prepare（只编译客体程序）。"
                    "需要原生 QEMU（brew install qemu）和 desktop、compositor、stageA 的构建产物。")
    # REMAINDER：子命令后面的选项（--mode full --link mr 等）原样交给 launch.py；nargs="*" 时 psl 自己的解析器
    # 会把它们当成无法识别的参数报错
    p.add_argument("rest", nargs=argparse.REMAINDER, metavar="start|smoke|profile|replay|prepare …",
                   help="传给 launch.py 的子命令和参数")
    p.set_defaults(func=cmd_simulator)
