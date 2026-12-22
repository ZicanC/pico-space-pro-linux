"""psl 命令行入口：每个模块提供 register(subparsers)，在这里按顺序挂上。

模块与命令：
  doctor   psl doctor
  sdk      psl sdk build|shell|run|info
  pkg      psl pkg build|list|remove|install
  baserepo psl repo build|verify|list|sign|key（可复现的基础层仓库 psl，base/DESIGN.md）
  project  psl new / psl build
  emu      psl emu start|stop|status|console|reset
  target   psl target … / psl shell
  devkit   psl devkit install
  deploy   psl deploy / run / logs / gdb / strace / trace
  copro    psl copro …
  image    psl image build|verify|info|flash / psl device …（刷写类硬禁用）
  simdev   psl simdev create|info|boot|set|reconnect|digest|log（模拟设备 + 假的 fastboot，只有假数据）
  provision psl install / psl restore（默认只演练；只在模拟设备上验证过，真机闸门关着）
  selftest psl selftest
  evidence psl evidence list|show|check（每次验证运行留下的证据记录）
  displaytest psl displaytest（显示链路用例：帧有没有经过设备模型；现场取帧或离线回放）
  simtest  psl simtest（在虚拟设备里回放一段录制、运行房间应用、比较两次回放；判定用 simulator 的 psl-sim）
  simulator psl simulator start|debug|smoke|prepare（交互式模拟器 M5.5：Mac 上原生 QEMU + HVF，实现在 simulator/interactive/）
  build    psl build system（全量构建，M5.9：按顺序运行各模块的构建入口）
  test     psl test all（全量回归，M5.9：设备模型、阶段 A、合成器、桌面、selftest/simtest/displaytest、交互式模拟器）
  builder  psl builder init|start|stop|status|rebuild|shell|lock|build|verify|handoff|compare（Builder VM M5.7：原生 QEMU 里的 Arch Linux ARM 构建机）
  monado   psl monado test | replay（monado/pico-swan 的独立驱动测试、M4 整链回放，在 Builder VM 的 SDK 根里，不用 Docker）
"""
from __future__ import annotations

import argparse
import importlib
import sys
import traceback

from psl import __version__
from psl import common as C

MODULES = ["doctor", "sdk", "pkg", "baserepo", "project", "emu", "target", "devkit", "deploy", "copro",
           "image", "simdev", "provision", "selftest", "evidence", "displaytest", "simtest", "simulator", "builder", "monado", "regress"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="psl",
        description="PICO Space Linux 开发工具：SDK、虚拟设备、部署、调试、镜像。"
                    "今天全部在 Docker/QEMU 和模拟设备里运行；psl image flash / psl device … 硬禁用，"
                    "psl install / restore 只对模拟设备执行（真机闸门关着，见 provision/DESIGN.md）。",
    )
    parser.add_argument("--version", action="version", version="psl " + __version__)
    sub = parser.add_subparsers(dest="command", metavar="<命令>")
    for name in MODULES:
        try:
            mod = importlib.import_module("psl." + name)
            mod.register(sub)
        except Exception as e:  # 某个模块坏了不影响其它命令
            msg = "%s: %s" % (type(e).__name__, e)

            def broken(args, _name=name, _msg=msg):
                C.die("模块 psl.%s 加载失败：%s" % (_name, _msg))
            p = sub.add_parser(name, help="（加载失败：%s）" % msg)
            p.set_defaults(func=broken)
            if C.VERBOSE:
                traceback.print_exc()
    return parser


# 这些命令把第一个 `--` 之后的所有参数原样交给目标上的应用（psl run app -- --frames 5）
SPLIT_AT_DASHDASH = {"run", "gdb", "strace"}


def main(argv=None) -> int:
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    app_args = None
    if argv and argv[0] in SPLIT_AT_DASHDASH and "--" in argv:
        i = argv.index("--")
        argv, app_args = argv[:i], argv[i + 1:]
    args, rest = parser.parse_known_args(argv)
    if app_args is not None:
        args.app_args = app_args
    if rest:
        # 只有声明了 passthrough 的命令接受未知参数（例如 psl run … -- 应用参数）
        if getattr(args, "passthrough", False):
            args.rest = rest
        else:
            parser.error("无法识别的参数：%s" % " ".join(rest))
    if not hasattr(args, "func"):
        parser.print_help()
        return 2
    try:
        rc = args.func(args)
        return int(rc or 0)
    except C.PslError as e:
        C.error(str(e))
        return e.code if isinstance(e.code, int) and e.code > 0 else 1
    except KeyboardInterrupt:
        C.error("已中断")
        return 130


if __name__ == "__main__":
    sys.exit(main())
