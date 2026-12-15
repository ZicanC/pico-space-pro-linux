#!/usr/bin/env python3
"""SDK 自测：Linux 宿主 uid ≠ 1000 时的 uid 映射（run_in_sdk → /opt/psl-sdk/entry.sh）。在宿主上运行：
【Docker 后端测试】测的就是 Docker 版 SDK（psl-sdk 镜像、run_in_sdk 的一次性容器）：只在 PSL_BUILD_BACKEND=docker / CI 用到，
不算“本地要 Docker”。本地默认的 Builder VM 后端（SDK 根、sdk_run）由 tests/unit/test_builder_sdk.py 等覆盖。
    /usr/bin/python3 devtools/sdk/tests/uidmap-test.py
用 PSL_SDK_FORCE_UID=1001 在 macOS/Docker Desktop 上强制启用映射，检查：id -u = 1001、wheel、sudo -n true、
/work 可写、/psl/keys 里的密钥可读、HOME、登录 shell、makepkg -s（装一个 makedepend，签名校验要用没有私钥的密钥环）。
Docker Desktop 的 virtiofs 会把绑定挂载的文件按访问者映射属主，测不出 Linux 宿主上的属主问题；所以另用一个 Docker 卷
（Linux VM 里真实的 ext4 属主）模拟“宿主目录属于 uid 1001、权限 700/600”：不映射时 psl（1000）读写失败，映射后成功，
写出的文件属于 1001:1001。真正 Linux 宿主上的绑定挂载没有测过。
需要已构建的 psl-sdk:latest。临时目录 devtools/out/tmp/sdk-uidmap-test、卷 psl-sdk-uidtest-<pid>（测完删掉）。
"""
from __future__ import annotations

import os
import shutil
import sys
import time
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


def one_line(s):
    return " | ".join(l for l in s.strip().splitlines() if l.strip())


def main() -> int:
    print("python", sys.version.split()[0], "宿主", sys.platform, "uid", os.getuid())
    os.environ.pop("PSL_SDK_FORCE_GID", None)
    image, meta = sdk._sdk_meta()
    labels = sdk._labels(meta)
    check("SDK 镜像带 entry.sh（标签 org.psl.sdk.entry）", labels.get("org.psl.sdk.entry") == sdk.ENTRY_IN,
          "%s %s" % (image, labels.get("org.psl.sdk.entry")))
    tmp = C.OUT / "tmp" / "sdk-uidmap-test"
    shutil.rmtree(str(tmp), ignore_errors=True)
    tmp.mkdir(parents=True)

    # 0. 默认路径不变：没有 PSL_SDK_FORCE_UID 时 macOS 上不映射（-u psl，没有 --entrypoint）
    os.environ.pop("PSL_SDK_FORCE_UID", None)
    a = sdk._run_args(["true"], image=image, labels=labels, keys=False, network=False)
    check("默认（macOS）不映射：-u psl、没有 --entrypoint", sdk.uid_map() is None and "--entrypoint" not in a
          and a[a.index("-u") + 1] == "psl", " ".join(a[a.index("-u"):a.index("-u") + 2]))
    t0 = time.time()
    cp = sdk.run_in_sdk(["id", "-u"], keys=False, network=False, capture=True)
    t_plain = time.time() - t0
    check("默认路径 id -u = 1000", cp.stdout.strip() == "1000", "%s（%.2f s）" % (cp.stdout.strip(), t_plain))

    # 1. 强制映射到 1001
    os.environ["PSL_SDK_FORCE_UID"] = "1001"
    a = sdk._run_args(["true"], image=image, labels=labels, keys=False, network=False)
    check("PSL_SDK_FORCE_UID=1001：以 root 启动 + --entrypoint entry.sh + PSL_HOST_UID/GID",
          a[a.index("-u") + 1] == "0:0" and a[a.index("--entrypoint") + 1] == sdk.ENTRY_IN
          and "PSL_HOST_UID=1001" in a and "PSL_HOST_GID=1001" in a)
    t0 = time.time()
    cp = sdk.run_in_sdk(["sh", "-c", "id -u; id -g; id -nG; echo $HOME $USER; pwd; stat -c %%u:%%g /home/psl; "
                         "sudo -n true && echo SUDO-OK; sudo -n id -u; "
                         "echo from-1001 > /work/made-by-mapped-psl.txt && echo WORK-OK; "
                         "head -c 10 %s >/dev/null && echo KEY-OK; ssh-keygen -y -f %s | cut -d' ' -f1"
                         % (T.KEY_IN_CONTAINER, T.KEY_IN_CONTAINER)],
                        workdir=tmp, keys=True, network=False, capture=True)
    t_map = time.time() - t0
    out = cp.stdout.splitlines()
    print("  输出：" + one_line(cp.stdout))
    check("映射后 id -u = 1001、id -g = 1001", out[0:2] == ["1001", "1001"], " ".join(out[0:2]))
    check("映射后仍在 wheel 组", "wheel" in out[2].split(), out[2])
    check("HOME=/home/psl USER=psl，工作目录 /work", out[3] == "/home/psl psl" and out[4] == "/work", out[3] + " " + out[4])
    check("/home/psl 改成 1001:1001", out[5] == "1001:1001", out[5])
    check("免密 sudo 照常可用（sudo -n id -u = 0）", "SUDO-OK" in out and out[out.index("SUDO-OK") + 1] == "0")
    check("/work 可写", "WORK-OK" in out and (tmp / "made-by-mapped-psl.txt").read_text() == "from-1001\n")
    check("/psl/keys 里的开发密钥可读、ssh-keygen 可用", "KEY-OK" in out and "ssh-ed25519" in out)
    check("映射的额外开销小", t_map < t_plain + 3.0, "映射 %.2f s，默认 %.2f s" % (t_map, t_plain))

    # 2. 字符串命令（bash -lc）：登录 shell 加载 env.sh
    cp = sdk.run_in_sdk('echo "$(id -u) $PSL_SDK_MODE $PSL_SDK_TOOLCHAIN"', keys=False, network=False, capture=True)
    check("映射 + 字符串命令走 bash -lc（env.sh 已加载）", cp.stdout.strip() == "1001 native /opt/psl-sdk/toolchain.cmake",
          cp.stdout.strip())

    # 3. user=root 不映射
    cp = sdk.run_in_sdk(["id", "-u"], user="root", keys=False, network=False, capture=True)
    check("user=root 不经过 entry.sh", cp.stdout.strip() == "0", cp.stdout.strip())

    # 4. makepkg -s（makedepend tree 从锁定数据库装：sudo pacman + 签名校验）
    pk = tmp / "makepkg-test"
    shutil.copytree(str(DEVTOOLS / "sdk" / "tests" / "makepkg-test"), str(pk))
    cp = sdk.run_in_sdk("id -u; makepkg -s --noconfirm 2>&1 | grep -E 'Installing missing|installing tree|Finished|ERROR'; "
                        "ls -n *.pkg.tar.zst", workdir=pk, keys=False, network=True, capture=True, check=False)
    print("  makepkg：" + one_line(cp.stdout)[:400])
    pkgs = list(pk.glob("psl-sdk-makepkg-test-*.pkg.tar.zst"))
    check("映射后 makepkg -s 成功（以 1001 运行，sudo pacman 装 makedepend）",
          cp.returncode == 0 and cp.stdout.startswith("1001") and len(pkgs) == 1,
          "rc=%d %s" % (cp.returncode, [p.name for p in pkgs]))

    # 5. Docker 卷模拟 Linux 宿主的属主语义
    vol = "psl-sdk-uidtest-%d" % os.getpid()
    C.docker("volume", "create", vol, capture=True)
    try:
        C.docker("run", "--rm", "--pull", "never", "--platform", C.PLATFORM, "--network", "none", "-u", "0:0",
                 "-v", "%s:/v" % vol, image, "sh", "-c",
                 "mkdir -p /v/work /v/keys && echo secret > /v/keys/k && chown -R 1001:1001 /v "
                 "&& chmod 700 /v/work /v/keys && chmod 600 /v/keys/k", capture=True)
        probe = ["sh", "-c", "id -u; touch /v/work/f 2>/dev/null && echo VOL-WRITE-OK || echo VOL-WRITE-DENIED; "
                 "cat /v/keys/k 2>/dev/null && echo VOL-KEY-OK || echo VOL-KEY-DENIED"]

        def run_with_volume():
            args = sdk._run_args(probe, image=image, labels=labels, keys=False, network=False, capture=True)
            i = args.index(image)
            args[i:i] = ["-v", "%s:/v" % vol]
            return C.docker(*args, check=False, capture=True)

        os.environ.pop("PSL_SDK_FORCE_UID", None)
        cp = run_with_volume()
        print("  卷，不映射：" + one_line(cp.stdout))
        check("（对照）不映射：psl=1000 写不进属于 1001 的 700 目录、读不了 600 密钥 —— 这就是 Linux 宿主上的问题",
              "VOL-WRITE-DENIED" in cp.stdout and "VOL-KEY-DENIED" in cp.stdout)
        os.environ["PSL_SDK_FORCE_UID"] = "1001"
        cp = run_with_volume()
        print("  卷，映射到 1001：" + one_line(cp.stdout))
        check("映射后：能写属于 1001 的 700 目录、能读 600 密钥", "VOL-WRITE-OK" in cp.stdout and "VOL-KEY-OK" in cp.stdout)
        cp = C.docker("run", "--rm", "--pull", "never", "--platform", C.PLATFORM, "--network", "none", "-u", "0:0",
                      "-v", "%s:/v" % vol, image, "stat", "-c", "%u:%g", "/v/work/f", capture=True, check=False)
        check("映射后写出的文件属于 1001:1001（真实属主，不是 virtiofs 的映射）", cp.stdout.strip() == "1001:1001",
              cp.stdout.strip())
    finally:
        C.docker("volume", "rm", "-f", vol, check=False, capture=True)
        os.environ.pop("PSL_SDK_FORCE_UID", None)

    shutil.rmtree(str(tmp), ignore_errors=True)
    print("\n%d 项失败" % len(FAILS) if FAILS else "\n全部通过")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
