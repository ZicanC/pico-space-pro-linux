"""psl simulator start|debug|smoke|profile|replay|prepare|app：交互式模拟器（里程碑 M5.5–M5.6、M5.12）。

在 Mac 上用原生 QEMU（HVF 加速）启动空间桌面，开一个 Mac 窗口，用鼠标键盘控制视角和窗口。
真正的实现在 WORK/simulator/interactive/launch.py（宿主程序，只用标准库），这里只是转过去：
  psl simulator start [--mode fast|full] [--link bypass|dpu|mr] [--display cocoa|none] [--size WxH] …
  psl simulator debug [--size WxH] …    调试模式：只启动 Arch 和桌面，直接看界面；改了 desktop/ 的源码自动构建、换进去
                                        （就是 start --mode debug）
  psl simulator smoke [--mode fast|full|debug] [--link …]   无窗口自测：启动、经 QMP 注入鼠标键盘、量启动用时 / 帧率 / 延迟
  psl simulator prepare                 只编译客体程序（默认在 Builder VM 里）
  psl simulator start --gui [--fake --out 目录] …   给前端用：session.json、live.json、控制套接字（docs/simulator/gui-control.md）
  psl simulator app [--check|--test|--open|--real fast|full-bypass|debug]
                                                    macOS 应用 PSLSim（M5.12）：构建、测试、打开、对真 QEMU 的端到端，
                                                    转到 simulator/macos-app/build-app.py
完整模式（--mode full）经阶段 B 的 Vivian 模型出图。说明见 simulator/interactive/README.md。
"""
from __future__ import annotations

import argparse
import os
import sys

from psl import common as C

LAUNCHER = C.WORK / "simulator" / "interactive" / "launch.py"
APP_BUILD = C.WORK / "simulator" / "macos-app" / "build-app.py"


def cmd_simulator(args) -> int:
    if args.rest[:1] == ["app"]:
        # the macOS front end (M5.12): build / test / open, everything else goes to launch.py as before
        if not APP_BUILD.is_file():
            C.die("找不到 %s（先运行 tools/workspace.py prepare）" % APP_BUILD)
        os.execv(sys.executable, [sys.executable, "-B", str(APP_BUILD)] + args.rest[1:])
        return 0
    if not LAUNCHER.is_file():
        C.die("找不到 %s（先运行 tools/workspace.py prepare）" % LAUNCHER)
    rest = ["start", "--mode", "debug"] + args.rest[1:] if args.rest[:1] == ["debug"] else args.rest
    argv = [sys.executable, "-B", str(LAUNCHER)] + rest
    os.execv(sys.executable, argv)
    return 0


def register(sub) -> None:
    p = sub.add_parser(
        "simulator", help="交互式模拟器（M5.5）：在 Mac 上一条命令启动空间桌面，用鼠标键盘操作",
        description="转到 WORK/simulator/interactive/launch.py：start（开窗口；--gui 给前端用）、debug（只有 Arch 和桌面，"
                    "用来调试界面）、smoke（无窗口自测）、"
                    "profile（分段计时）、replay（回放复核）、prepare（只编译客体程序）。"
                    "app 转到 WORK/simulator/macos-app/build-app.py：macOS 应用 PSLSim 的构建（--check、--test、--open、--real）。"
                    "需要原生 QEMU（brew install qemu）和 desktop、compositor、stageA 的构建产物。")
    # REMAINDER：子命令后面的选项（--mode full --link mr 等）原样交给 launch.py；nargs="*" 时 psl 自己的解析器
    # 会把它们当成无法识别的参数报错
    p.add_argument("rest", nargs=argparse.REMAINDER, metavar="start|debug|smoke|profile|replay|prepare|app …",
                   help="传给 launch.py 的子命令和参数；app 和它的参数传给 build-app.py")
    p.set_defaults(func=cmd_simulator)
