#!/usr/bin/env python3
"""运行容器级运行时检查 runtime-check.sh（local）：一次性 SDK 容器，用户 psl，psl-local 只读挂在 /psl/repo。

用法（devtools 目录里或任何地方）：
    python3 local/pkgs/tests/run-runtime-check.py            # 用 out/repo/psl-local（或 PSL_OUT 指定的）
退出码 = runtime-check.sh 的退出码（0 = 全部通过）。Ctrl-C 时停掉容器。
"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))

from psl import common as C  # noqa: E402
from psl import pkg  # noqa: E402
from psl import sdk  # noqa: E402


def main() -> int:
    if pkg.repo_db() is None:
        C.die("%s 里还没有数据库：先 psl pkg build --all" % pkg.repo_dir())
    name = "psl-pkg-runtime-check-%d" % os.getpid()
    try:
        cp = sdk.run_in_sdk(["bash", "/psl/tests/runtime-check.sh"],
                            mounts=[(pkg.repo_dir(), "/psl/repo", "ro"), (HERE, "/psl/tests", "ro")],
                            env={"TINI_KILL_PROCESS_GROUP": "1"}, user="psl", network=True, keys=False,
                            check=False, name=name)
    except BaseException:
        if C.container_state(name) is not None:
            C.docker("kill", name, check=False, capture=True)
        raise
    return cp.returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except C.PslError as e:
        C.error(str(e))
        sys.exit(e.code)
