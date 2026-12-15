#!/usr/bin/env python3
"""运行容器级运行时检查 runtime-check.sh（local）：一次性 SDK 环境，用户 psl，psl-local 只读挂在 /psl/repo。

用法（devtools 目录里或任何地方）：
    python3 local/pkgs/tests/run-runtime-check.py            # 用 out/repo/psl-local（或 PSL_OUT 指定的）
后端（PSL_BUILD_BACKEND，和 psl sdk / psl pkg 相同）：
    builder（默认，不用 Docker）  Builder VM 的 SDK 根上的一次性 chroot（psl builder sdk-run 的 sdk_run；联网，
                                  挂载和容器相同）。虚拟机没开时自动开、用完关。chroot 里放一个 /run/systemd/container，
                                  让 systemd-detect-virt 像在容器里一样说“是容器”（Builder VM 本身是虚拟机，不然安装脚本
                                  会当成在模拟器里）
    docker                        原来的 psl-sdk 镜像（一次性容器）
退出码 = runtime-check.sh 的退出码（0 = 全部通过）。Ctrl-C 时停掉容器（docker）。
"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))

from psl import common as C  # noqa: E402
from psl import pkg  # noqa: E402
from psl import sdk  # noqa: E402

SCRIPT = "/psl/tests/runtime-check.sh"
# Builder VM 里：先标成容器（只在这次一次性的 overlay 里，用完即弃），再以 psl 运行检查
BUILDER_CMD = ("sudo install -d -m 0755 /run/systemd && echo psl-sdk | sudo tee /run/systemd/container >/dev/null"
               " && exec bash " + SCRIPT)


def mounts():
    return [(pkg.repo_dir(), "/psl/repo", "ro"), (HERE, "/psl/tests", "ro")]


def run_builder(name: str) -> int:
    from psl import builder as BL
    cp = BL.sdk_run(["bash", "-c", BUILDER_CMD], mounts=mounts(), env={"TINI_KILL_PROCESS_GROUP": "1"},
                    user="psl", network=True, name=name, workdir="/tmp")
    return cp.returncode


def run_docker(name: str) -> int:
    try:
        cp = sdk.run_in_sdk(["bash", SCRIPT], mounts=mounts(), env={"TINI_KILL_PROCESS_GROUP": "1"}, user="psl",
                            network=True, keys=False, check=False, name=name)
    except BaseException:
        if C.container_state(name) is not None:
            C.docker("kill", name, check=False, capture=True)
        raise
    return cp.returncode


def main() -> int:
    if pkg.repo_db() is None:
        C.die("%s 里还没有数据库：先 psl pkg build --all" % pkg.repo_dir())
    name = "psl-pkg-runtime-check-%d" % os.getpid()
    if sdk.backend(None) == "docker":
        return run_docker(name)
    return run_builder(name)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except C.PslError as e:
        C.error(str(e))
        sys.exit(e.code)
