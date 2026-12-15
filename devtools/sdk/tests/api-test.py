#!/usr/bin/env python3
"""SDK 自测：psl.sdk 的 Python API（sdk_image / run_in_sdk）。在宿主上运行（Python ≥3.9，只用标准库）：
【Docker 后端测试】测的就是 Docker 版 SDK（psl-sdk 镜像、run_in_sdk 的一次性容器）：只在 PSL_BUILD_BACKEND=docker / CI 用到，
不算“本地要 Docker”。本地默认的 Builder VM 后端（SDK 根、sdk_run）由 tests/unit/test_builder_sdk.py 等覆盖。
    /usr/bin/python3 devtools/sdk/tests/api-test.py
需要已构建的 psl-sdk:latest。临时目录在 devtools/out/tmp/sdk-api-test（测完删掉）。
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

DEVTOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(DEVTOOLS))

from psl import common as C  # noqa: E402
from psl import sdk  # noqa: E402
from psl import target as T  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print("%s %s%s" % ("PASS" if cond else "FAIL", name, ("  — " + detail) if detail else ""))
    if not cond:
        FAILS.append(name)


def main() -> int:
    print("python", sys.version.split()[0])
    img = sdk.sdk_image()
    check("sdk_image() 返回 common.SDK_IMAGE", img == C.SDK_IMAGE, img)

    tmp = C.OUT / "tmp" / "sdk-api-test"
    shutil.rmtree(str(tmp), ignore_errors=True)
    (tmp / "ro").mkdir(parents=True)
    (tmp / "rw").mkdir()
    (tmp / "ro" / "in.txt").write_text("host data\n")

    # 1. exec 形式、默认用户 psl、workdir → /work、MAKEFLAGS
    cp = sdk.run_in_sdk(["sh", "-c", "id -u; id -nG; pwd; echo $MAKEFLAGS $CMAKE_BUILD_PARALLEL_LEVEL; uname -n; echo $HOME"],
                        workdir=tmp, capture=True)
    out = cp.stdout.split("\n")
    check("默认用户是 psl（uid 1000，在 wheel 里）", out[0] == "1000" and "wheel" in out[1].split(), " / ".join(out[:2]))
    check("workdir 挂到 /work 并作为工作目录", out[2] == "/work", out[2])
    check("MAKEFLAGS / CMAKE_BUILD_PARALLEL_LEVEL = JOBS", out[3] == "-j%d %d" % (C.JOBS, C.JOBS), out[3])
    check("主机名 psl-sdk、HOME=/home/psl", out[4] == "psl-sdk" and out[5] == "/home/psl", out[4] + " " + out[5])

    # 2. 字符串形式 = bash -lc（加载 /opt/psl-sdk/env.sh）
    cp = sdk.run_in_sdk('echo "$PSL_SDK_MODE $PSL_SDK_TOOLCHAIN"; command -v cmake gcc', capture=True)
    check("字符串命令走 bash -lc（env.sh 已加载，原生模式）",
          cp.stdout.startswith("native /opt/psl-sdk/toolchain.cmake"), cp.stdout.strip().replace("\n", " | "))

    # 3. psl 写进绑定挂载的文件：宿主上属于当前用户、可读写可删
    sdk.run_in_sdk(["sh", "-c", "echo from-container > made-by-psl.txt; mkdir -p sub/deeper; echo x > sub/deeper/f; ls -ln made-by-psl.txt"],
                   workdir=tmp / "rw", capture=True)
    f = tmp / "rw" / "made-by-psl.txt"
    st = f.stat()
    check("容器里 psl 写的文件在宿主上属于当前用户", st.st_uid == os.getuid(),
          "宿主 uid=%d 文件 uid=%d 权限 %o" % (os.getuid(), st.st_uid, st.st_mode & 0o777))
    f.write_text(f.read_text() + "host-append\n")
    check("宿主可读写该文件", f.read_text() == "from-container\nhost-append\n")
    shutil.rmtree(str(tmp / "rw" / "sub"))
    check("宿主可删除容器建的目录", not (tmp / "rw" / "sub").exists())

    # 4. mounts：ro / rw、自定义 work_mount
    cp = sdk.run_in_sdk(["sh", "-c", "cat /data/in.txt; touch /data/x 2>/dev/null && echo RO-WRITABLE || echo RO-OK; "
                         "echo rw > /out/rw.txt && echo RW-OK; pwd"],
                        workdir=tmp, work_mount="/src",
                        mounts=[(tmp / "ro", "/data", "ro"), (str(tmp / "rw"), "/out", "rw")], capture=True)
    lines = cp.stdout.split()
    check("mounts 只读挂载可读不可写", "host" in lines and "RO-OK" in lines, cp.stdout.strip().replace("\n", " | "))
    check("mounts 读写挂载可写", "RW-OK" in lines and (tmp / "rw" / "rw.txt").read_text() == "rw\n")
    check("work_mount 自定义为 /src", lines[-1] == "/src", lines[-1])

    # 5. env（值为 None 时透传宿主变量）
    os.environ["PSL_API_TEST_PASS"] = "passed-through"
    cp = sdk.run_in_sdk(["sh", "-c", 'echo "$FOO|$PSL_API_TEST_PASS"'],
                        env={"FOO": "bar baz", "PSL_API_TEST_PASS": None}, capture=True)
    check("env 设置与透传", cp.stdout.strip() == "bar baz|passed-through", cp.stdout.strip())

    # 6. user="root"；psl 免密 sudo
    cp = sdk.run_in_sdk(["id", "-u"], user="root", capture=True)
    check("user=root", cp.stdout.strip() == "0", cp.stdout.strip())
    cp = sdk.run_in_sdk(["sudo", "-n", "pacman", "-Q", "gcc"], capture=True)
    check("psl 免密 sudo", cp.returncode == 0 and cp.stdout.startswith("gcc "), cp.stdout.strip())

    # 7. network：True 加入 psl-net（按容器名可解析），False 只有 lo
    name = "psl-sdk-api-test-%d" % os.getpid()
    cp = sdk.run_in_sdk(["sh", "-c", "ls /sys/class/net | tr '\\n' ' '; getent hosts %s >/dev/null && echo DNS-OK" % name],
                        name=name, capture=True)
    check("network=True 加入 %s（容器名可被内置 DNS 解析）" % C.NETWORK, "eth0" in cp.stdout and "DNS-OK" in cp.stdout,
          cp.stdout.strip())
    nets = C.docker("network", "inspect", C.NETWORK, "--format", "{{.Name}}", capture=True).stdout.strip()
    check("docker 网络 %s 存在" % C.NETWORK, nets == C.NETWORK)
    cp = sdk.run_in_sdk(["sh", "-c", "ls /sys/class/net | tr '\\n' ' '"], network=False, capture=True)
    # LinuxKit 内核在每个网络命名空间里都建 gre0/sit0 之类的隧道设备，所以判据是“有 lo、没有 eth0”
    check("network=False 没有网卡（只有 lo 和内核自带的隧道设备）",
          "lo" in cp.stdout.split() and "eth0" not in cp.stdout.split(), cp.stdout.strip())

    # 8. keys：/psl/keys 只读挂载，psl 能用私钥（ssh 的权限检查通过）
    cp = sdk.run_in_sdk(["sh", "-c", "ls -ln /psl/keys; ssh-keygen -y -f %s | cut -d' ' -f1; "
                         "touch /psl/keys/x 2>/dev/null && echo KEYS-WRITABLE || echo KEYS-RO" % T.KEY_IN_CONTAINER],
                        capture=True)
    check("keys=True：%s 可被 psl 使用且挂载只读" % T.KEY_IN_CONTAINER,
          "ssh-ed25519" in cp.stdout and "KEYS-RO" in cp.stdout, cp.stdout.strip().replace("\n", " | "))
    cp = sdk.run_in_sdk(["sh", "-c", "test -e /psl/keys/psl_ed25519 && echo HAS || echo NONE"], keys=False, capture=True)
    check("keys=False 不挂密钥", cp.stdout.strip() == "NONE", cp.stdout.strip())

    # 9. 包缓存挂载
    cp = sdk.run_in_sdk(["sh", "-c", "ls /var/cache/pacman/pkg | wc -l; ls /psl/cache/stagea | wc -l; "
                         "touch /psl/cache/stagea/x 2>/dev/null && echo STAGEA-WRITABLE || echo STAGEA-RO; "
                         "touch /var/cache/pacman/pkg/.psl-w && rm /var/cache/pacman/pkg/.psl-w && echo CACHE-RW"],
                        capture=True)
    n = cp.stdout.split()
    check("devtools/cache/pkg → /var/cache/pacman/pkg（可写）", int(n[0]) > 0 and "CACHE-RW" in n, cp.stdout.strip())
    check("stageA/cache/pkg → /psl/cache/stagea（只读）", int(n[1]) > 0 and "STAGEA-RO" in n)

    # 10. check / 退出码
    try:
        sdk.run_in_sdk(["sh", "-c", "exit 7"], capture=True)
        check("check=True 时非零退出码抛 PslError", False)
    except C.PslError as e:
        check("check=True 时非零退出码抛 PslError", e.code == 7, "code=%s" % e.code)
    cp = sdk.run_in_sdk(["sh", "-c", "exit 3"], check=False, capture=True)
    check("check=False 返回退出码", cp.returncode == 3, str(cp.returncode))

    # 11. 参数校验
    for bad, why in (((tmp / "nope", "/x", "ro"), "宿主路径不存在"), ((tmp, "rel", "rw"), "容器路径不是绝对路径"),
                     ((tmp, "/x", "rx"), "模式不是 ro/rw")):
        try:
            sdk.run_in_sdk(["true"], mounts=[bad], capture=True)
            check("挂载参数校验：%s" % why, False)
        except C.PslError:
            check("挂载参数校验：%s" % why, True)

    shutil.rmtree(str(tmp), ignore_errors=True)
    print("\n%d 项失败" % len(FAILS) if FAILS else "\n全部通过")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
