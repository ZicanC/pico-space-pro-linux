"""psl doctor：宿主环境检查。只读，不构建、不启动任何东西（docker 只做查询：version、info、network/image inspect；
Builder VM 只看 psl builder status --json）。

结果分三级：PASS / WARN（能用但有缺项，会给出补救命令）/ FAIL（缺了就跑不起来）。有 FAIL 时退出码 1。
这里发的 docker 查询都有超时（DOCKER_TIMEOUT）：守护进程还在启动或卡住了时记 FAIL，跳过后面要用 docker 的检查，
照样给出完整报告。

Docker 是不是必需的，看这台宿主上新启动的设备虚拟机怎么跑（psl emu 的运行方式，PSL_EMU_RUNNER）和构建后端
（PSL_BUILD_BACKEND）：两者都不是 docker 时（M5.8 起 macOS 上的默认），Docker 是可选项——没装或者没开都只记
PASS/WARN，不算 FAIL；这时检查原生的一套：HVF、Homebrew 的 qemu、macOS 版 Vivian QEMU、Builder VM、e2fsprogs、
gnupg、zstd、lz4。
"""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from psl import common as C
from psl import target as T

DOCKER_TIMEOUT = 30          # 每个 docker 查询的超时（秒）
# psl.pkg 加载失败时用的标准包目录（同 pkg.STANDARD_DIRS；同样只算这份检出里有 PKGBUILD 的）
FALLBACK_PACKAGE_DIRS = ("pkgs/psl-devkit", "local/pkgs/pico-copro", "local/pkgs/psl-copro-sim",
                         "local/pkgs/monado-pico", "pkgs/psl-emu-guest", "local/pkgs/psl-emu-copro")
# local 配方里引用的 WORK 路径：$PSL_WORK/<路径> 或 ${PSL_WORK}/<路径>（路径到第一个空白、引号、$ 等为止）
WORK_REF_RE = re.compile(r"\$\{?PSL_WORK\}?/([A-Za-z0-9._][A-Za-z0-9._/-]*)")


def required_packages() -> List[str]:
    """psl pkg build --all 会构建的包（只算这份检出里真的有配方的：没有 local/ 的公开检出只要求公开包）。"""
    try:
        from psl import pkg
        dirs = pkg.standard_rel_dirs()
    except Exception:                       # pkg 模块坏了也要能报告清楚
        dirs = list(FALLBACK_PACKAGE_DIRS)
    return [Path(d).name for d in dirs if (C.DEVTOOLS / d / "PKGBUILD").is_file()]


def _docker(*args) -> Tuple[Optional[subprocess.CompletedProcess], str]:
    """docker 查询（capture，DOCKER_TIMEOUT 秒超时）。超时等 PslError 不往外抛：返回 (None, 错误说明)。"""
    try:
        return C.docker(*args, check=False, capture=True, timeout=DOCKER_TIMEOUT), ""
    except C.PslError as e:
        return None, str(e)


def _image_exists(ref: str) -> Tuple[Optional[bool], str]:
    """镜像在不在；查询超时/出错时 (None, 错误说明)。"""
    cp, err = _docker("image", "inspect", ref)
    return (None, err) if cp is None else (cp.returncode == 0, "")


def docker_config_note(cfg: Path) -> str:
    """DOCKER_CONFIG 的说明。docker_config_dir() 保证没有凭据助手；配置真的是 {}（或空文件）时才说“只含 {}”。"""
    try:
        text = (Path(cfg) / "config.json").read_text()
        data = json.loads(text or "{}")
    except (OSError, ValueError):
        data = None
    if data == {}:
        return "%s（只含 {}，不会弹钥匙串）" % cfg
    return "%s：没有 credsStore/credHelpers（不会弹钥匙串）" % cfg


def local_work_refs() -> Dict[str, List[str]]:
    """local/pkgs/*/PKGBUILD 引用的 WORK 路径（$PSL_WORK/<路径>）→ 用到它的配方。没有 local/pkgs 时为空。

    从配方本身读出来，这里不写死逆向源码树的布局。"""
    refs: Dict[str, List[str]] = {}
    d = C.DEVTOOLS / "local" / "pkgs"
    if not d.is_dir():
        return refs
    for p in sorted(d.iterdir()):
        try:
            text = (p / "PKGBUILD").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in WORK_REF_RE.finditer(text):
            rel = m.group(1).rstrip("/")
            if rel and ".." not in rel.split("/"):
                users = refs.setdefault(rel, [])
                if p.name not in users:
                    users.append(p.name)
    return refs


class Report:
    def __init__(self):
        self.items: List[Tuple[str, str, str]] = []
        self.soft = False          # True 时 fail() 记成 WARN（检查的是可选项，例如原生运行方式下的 Docker）

    def add(self, status: str, name: str, detail: str = "") -> None:
        self.items.append((status, name, detail))

    def ok(self, name, detail=""):
        self.add("PASS", name, detail)

    def warn(self, name, detail=""):
        self.add("WARN", name, detail)

    def fail(self, name, detail=""):
        self.add("WARN" if self.soft else "FAIL", name, detail)

    @property
    def failed(self) -> bool:
        return any(s == "FAIL" for s, _, _ in self.items)


def _du(path: Path) -> int:
    """实际占用的字节（按 st_blocks，稀疏文件只算已分配部分）。"""
    total = 0
    if not path.exists():
        return 0
    for root, dirs, files in os.walk(path):
        for f in files:
            try:
                st = os.lstat(os.path.join(root, f))
                total += st.st_blocks * 512
            except OSError:
                pass
    return total


def _gib(n: float) -> str:
    return "%.2f GiB" % (n / (1 << 30))


def emu_runner() -> str:
    """新启动的设备虚拟机的运行方式（psl emu 的 default_runner；emu 模块坏了时按平台猜）。"""
    try:
        from psl import emu
        return emu.default_runner()
    except Exception:
        return "native" if sys.platform == "darwin" else "docker"


def build_backend() -> str:
    """构建后端（PSL_BUILD_BACKEND；psl sdk 的 backend()，没有这个函数的旧版本当作 docker）。"""
    try:
        from psl import sdk
        if hasattr(sdk, "backend"):
            return sdk.backend(None)
    except Exception:
        pass
    return (os.environ.get("PSL_BUILD_BACKEND") or "docker").strip() or "docker"


def docker_required() -> bool:
    return emu_runner() == "docker" or build_backend() == "docker"


def check_host(r: Report) -> None:
    v = sys.version_info
    (r.ok if v >= (3, 9) else r.fail)("Python", "%d.%d.%d（%s）" % (v.major, v.minor, v.micro, sys.executable))
    r.ok("宿主系统", "%s %s %s" % (platform.system(), platform.release(), platform.machine()))
    r.ok("运行方式", "设备虚拟机 %s（PSL_EMU_RUNNER），构建 %s（PSL_BUILD_BACKEND）；Docker %s"
         % (emu_runner(), build_backend(), "必需" if docker_required() else "可选"))
    for cmd in ("ssh", "ssh-keygen"):
        (r.ok if C.have(cmd) else r.fail)("命令 " + cmd, "" if C.have(cmd) else "没有找到，请安装")
    if docker_required():
        (r.ok if C.have("docker") else r.fail)("命令 docker", "" if C.have("docker") else "没有找到，请安装")
    else:
        r.ok("命令 docker（可选）", "已安装" if C.have("docker") else
             "没有（原生运行方式不用；PSL_EMU_RUNNER=docker 或 PSL_BUILD_BACKEND=docker 时才要）")
    free = C.disk_free_gib(C.DEVTOOLS)
    if free < 5:
        r.fail("磁盘余量", "%.1f GiB（至少需要 5 GiB；SDK 镜像约 2 GiB，模拟器覆盖层约 1 GiB）" % free)
    elif free < 15:
        r.warn("磁盘余量", "%.1f GiB（偏紧；建议 15 GiB 以上）" % free)
    else:
        r.ok("磁盘余量", "%.1f GiB" % free)


def _sysctl(name: str) -> Optional[str]:
    try:
        cp = subprocess.run(["sysctl", "-n", name], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return cp.stdout.strip() if cp.returncode == 0 else None


def _first_line(argv: List[str], timeout: float = 30) -> Tuple[Optional[int], str]:
    try:
        cp = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return None, str(e)
    lines = [x for x in (cp.stdout or "").splitlines() if x.strip()]
    return cp.returncode, lines[0].strip() if lines else ""


def builder_status() -> Tuple[Optional[dict], str]:
    """psl builder status --json（子进程：只读，不启动虚拟机）。返回 (状态, 出错说明)。"""
    try:
        cp = subprocess.run([sys.executable, str(C.DEVTOOLS / "bin" / "psl"), "builder", "status", "--json"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=90)
    except (OSError, subprocess.SubprocessError) as e:
        return None, str(e)
    if cp.returncode != 0:
        return None, ((cp.stderr or "").strip().splitlines() or ["退出码 %d" % cp.returncode])[-1]
    try:
        return json.loads(cp.stdout), ""
    except ValueError:
        return None, "输出不是 JSON：%s" % (cp.stdout or "")[:200]


def check_native(r: Report) -> None:
    """原生运行方式要的东西：HVF、Homebrew 的 qemu（HVF）、qemu-img、lz4，带设备模型的后端要的 macOS 版 Vivian QEMU，
    Linux 编译用的 Builder VM 和它要的 e2fsprogs、gnupg、zstd。原生是默认运行方式时缺了记 FAIL/WARN，否则只记 WARN。"""
    need = emu_runner() == "native"
    bad = r.fail if need else r.warn
    if sys.platform == "darwin":
        hv = _sysctl("kern.hv_support")
        (r.ok if hv == "1" else bad)("HVF", "kern.hv_support=%s" % hv if hv is not None else "读不到 kern.hv_support")
    try:
        from psl import emu
    except Exception as e:                       # emu 模块坏了也要给出报告
        bad("原生 QEMU", "读不了 psl.emu：%s" % e)
        return
    qemu = emu.native_qemu_binary({})
    if qemu.is_file():
        rc, ver = _first_line([str(qemu), "--version"])
        accels = ""
        try:
            cp = subprocess.run([str(qemu), "-accel", "help"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, timeout=30)
            accels = " ".join(x.strip() for x in (cp.stdout or "").splitlines()[1:] if x.strip())
        except (OSError, subprocess.SubprocessError):
            pass
        if sys.platform == "darwin" and "hvf" not in accels.split():
            bad("原生 QEMU（普通后端）", "%s：%s，没有 HVF（加速器 %s）" % (qemu, ver, accels or "?"))
        else:
            r.ok("原生 QEMU（普通后端）", "%s：%s（加速器 %s）" % (qemu, ver, accels or "?"))
    else:
        bad("原生 QEMU（普通后端）", "没有 %s（brew install qemu）" % qemu)
    for cmd, hint in (("qemu-img", "brew install qemu"), ("lz4", "brew install lz4")):
        (r.ok if C.have(cmd) else bad)("命令 " + cmd, "" if C.have(cmd) else "没有（%s）" % hint)
    model = next((n for n in ("vivian-qemu",) if n in emu.list_backends()), None)
    if model:
        try:
            be = emu.load_backend(model)
            binary = emu.native_qemu_binary(be)
            problem = emu.check_model_qemu(binary)
        except C.PslError as e:
            problem, binary = str(e), None
        if problem:
            r.warn("macOS 版 Vivian QEMU", problem + "（带设备模型的后端 vivian-qemu* 要它）")
        else:
            r.ok("macOS 版 Vivian QEMU", "%s，最新（sha256 %s）" % (C.rel(binary), C.sha256_file(binary)[:12]))
    run_root = emu.native_run_root()
    longest = str(run_root / ("x" * 32) / "monitor.sock")
    if len(os.fsencode(longest)) >= emu.SUN_PATH_MAX:
        bad("套接字目录", "%s 太长：最长的实例名下套接字路径 %d 字节（上限 %d；PSL_EMU_RUN_DIR 换一个短目录）"
            % (run_root, len(os.fsencode(longest)), emu.SUN_PATH_MAX - 1))
    else:
        r.ok("套接字目录", "%s（PSL_EMU_RUN_DIR 可改）" % run_root)
    # Builder VM（Linux 编译）：它自己的依赖和状态
    e2fs = Path(os.environ.get("PSL_E2FS_SBIN") or "/opt/homebrew/opt/e2fsprogs/sbin") / "mke2fs"
    bneed = build_backend() == "builder"
    bbad = r.fail if bneed else r.warn
    (r.ok if e2fs.is_file() else bbad)("e2fsprogs", str(e2fs) if e2fs.is_file() else
                                       "没有 %s（brew install e2fsprogs；Builder VM 造盘用）" % e2fs)
    for cmd, hint in (("gpgv", "brew install gnupg"), ("zstd", "brew install zstd")):
        (r.ok if C.have(cmd) else bbad)("命令 " + cmd, "" if C.have(cmd) else "没有（%s；Builder VM 用）" % hint)
    st, err = builder_status()
    if st is None:
        r.warn("Builder VM", "psl builder status 失败：%s" % err)
    elif not st.get("initialized"):
        (r.fail if bneed else r.warn)("Builder VM", "没有初始化（psl builder init）：%s" % st.get("dir"))
    else:
        detail = "%s，初始化于 %s，%s 个包，%s" % (st.get("dir"), st.get("initialized"), st.get("packages"),
                                            "运行中（SSH %s）" % st.get("ssh_port") if st.get("running") else "没有运行")
        if st.get("lock_current") is False:
            r.warn("Builder VM", detail + "；packages.lock 改过了（psl builder rebuild）")
        else:
            r.ok("Builder VM", detail)


def check_docker(r: Report) -> bool:
    """docker 能用时返回 True。任何一个查询超时都记 FAIL 并返回 False（后面要用 docker 的检查跳过，不再一个个等超时）。
    Docker 可选（原生运行方式 + Builder VM 构建）时，查不通只记 WARN。"""
    if not C.have("docker"):
        return False
    if not docker_required():
        # 原生运行方式 + Builder VM 构建：不碰 Docker（M5.9：没装、没启动或卡住都不影响）。要检查就设
        # PSL_EMU_RUNNER=docker 或 PSL_BUILD_BACKEND=docker
        r.ok("docker", "可选，当前运行方式不用，不检查守护进程（PSL_EMU_RUNNER=docker 或 PSL_BUILD_BACKEND=docker 时才查）")
        return False
    old, r.soft = r.soft, not docker_required()       # Docker 可选：这一段里的 FAIL 都降成 WARN
    try:
        return _check_docker(r)
    finally:
        r.soft = old


def _check_docker(r: Report) -> bool:
    r.ok("DOCKER_CONFIG", docker_config_note(C.docker_config_dir()))
    cp, err = _docker("version", "--format", "{{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}")
    if cp is None:
        r.fail("docker 守护进程", "%s（Docker 还在启动，或者卡住了：等它就绪或重启 Docker 后再运行 psl doctor）" % err)
        return False
    if cp.returncode != 0:
        r.fail("docker 守护进程", (cp.stderr or "").strip()[-300:] or "连不上")
        return False
    r.ok("docker 守护进程", cp.stdout.strip())
    cp, err = _docker("info", "--format", "{{.NCPU}} {{.MemTotal}} {{.Architecture}}")
    if cp is None:
        r.fail("docker 资源", "%s（守护进程卡住了？）" % err)
        return False
    if cp.returncode != 0:
        r.warn("docker 资源", "docker info 失败：%s" % ((cp.stderr or "").strip()[-300:] or "退出码 %d" % cp.returncode))
    else:
        try:
            ncpu, mem, arch = cp.stdout.split()
            ncpu, mem = int(ncpu), int(mem)
            detail = "%d 核、%s 内存、%s" % (ncpu, _gib(mem), arch)
            if arch not in ("aarch64", "arm64"):
                detail += "（非 arm64：arm64 容器靠 binfmt + qemu-user 运行，会慢很多）"
                r.warn("docker 资源", detail)
            elif ncpu < 4 or mem < 6 * (1 << 30):
                r.warn("docker 资源", detail + "（建议至少 4 核 / 6 GiB：模拟器 2 GiB + 编译）")
            else:
                r.ok("docker 资源", detail)
        except ValueError:
            r.warn("docker 资源", cp.stdout.strip())
    net, err = _docker("network", "inspect", C.NETWORK)
    if net is None:
        r.fail("docker 网络 " + C.NETWORK, err)
        return False
    r.ok("docker 网络 " + C.NETWORK, "已存在" if net.returncode == 0 else "没有（第一次用时自动创建）")
    return True


def check_stagea(r: Report, docker_ok: bool) -> None:
    p = C.stagea_paths()
    hint = "在 %s 里按其 README 构建" % C.STAGEA
    items = [
        ("测试内核", p["kernel"], "kernel-test/build-test-kernel.sh"),
        ("测试内核模块", p["kernel_modules"], "kernel-test/build-test-kernel.sh"),
        ("PSL initramfs", p["initramfs"], "initramfs/build-initramfs.sh"),
        ("rootfs ext4", p["rootfs_ext4"], "rootfs/build-rootfs.sh"),
        ("rootfs 校验和", p["rootfs_sums"], "rootfs/build-rootfs.sh"),
        ("锁定同步数据库", p["lock_db"] / "core.db", "rootfs/build-rootfs.sh"),
        ("rootfs 包锁", p["packages_lock"], "rootfs/build-rootfs.sh --relock"),
    ]
    for name, path, script in items:
        if path.exists():
            r.ok("stageA " + name, C.rel(path) if str(path).startswith(str(C.DEVTOOLS)) else str(path))
        else:
            r.fail("stageA " + name, "缺少 %s（%s：%s）" % (path, hint, script))
    if docker_ok:
        try:
            r.ok("stageA 宿主镜像", C.host_alarm_image())
        except C.PslError as e:
            r.warn("stageA 宿主镜像", str(e) + "（只有 psl sdk build 需要）")


def check_images(r: Report) -> None:
    have, err = _image_exists(C.SDK_IMAGE)
    if have is None:                       # 守护进程卡住了：记 FAIL，不再查后面的镜像
        r.fail("SDK 镜像", err)
        return
    if have:
        # `docker image inspect .Size` 在 containerd 镜像存储下是压缩后的大小，会误导；用 image ls 的磁盘占用
        ls, _ = _docker("image", "ls", "--format", "{{.Size}}", C.SDK_IMAGE)
        size = ls.stdout.strip() if ls is not None and ls.returncode == 0 else ""
        detail = "%s（磁盘占用 %s）" % (C.SDK_IMAGE, size.splitlines()[0] if size else "?")
        stale = None
        try:
            from psl import sdk
            if hasattr(sdk, "status"):
                st = sdk.status()
                if isinstance(st, dict) and st.get("up_to_date") is False:
                    stale = st.get("reason") or "与 sdk/packages.lock 或 rootfs 不一致"
        except Exception:
            pass
        if stale:
            r.warn("SDK 镜像", detail + "：" + stale + "（psl sdk build）")
        else:
            r.ok("SDK 镜像", detail)
    else:
        r.warn("SDK 镜像", "没有 %s（psl sdk build）" % C.SDK_IMAGE)
    have, err = _image_exists(C.EMU_IMAGE)
    if have is None:
        r.fail("模拟器镜像", err)
    elif have:
        r.ok("模拟器镜像", C.EMU_IMAGE)
    else:
        r.warn("模拟器镜像", "没有 %s（psl emu start 第一次运行时自动构建）" % C.EMU_IMAGE)


def check_repo(r: Report) -> None:
    d = C.REPO_DIR / C.LOCAL_REPO
    entries = {}
    try:
        from psl import pkg
        entries = pkg.read_repo() if pkg.repo_db() else {}
    except Exception as e:                      # 数据库读不了也要报告出来
        r.warn("本地仓库 psl-local", "读不了数据库：%s" % e)
        return
    want = required_packages()
    missing = [p for p in want if p not in entries]
    bad = []
    for name, e in sorted(entries.items()):
        f = d / e.get("filename", "")
        if not f.is_file():
            bad.append("%s（文件缺失）" % name)
        elif e.get("sha256") and C.sha256_file(f) != e["sha256"]:
            bad.append("%s（sha256 与数据库不符）" % name)
    if bad:
        r.fail("本地仓库 psl-local", "损坏：%s（psl pkg build 重新构建）" % ", ".join(bad))
    elif missing:
        r.warn("本地仓库 psl-local", "缺少 %s（psl pkg build --all，见 README）" % ", ".join(missing))
    else:
        r.ok("本地仓库 psl-local", "%d 个包，sha256 与数据库一致：%s" % (len(entries), ", ".join(sorted(entries))))


def check_local_sources(r: Report) -> None:
    """有 local/pkgs 的检出：local 配方从 WORK 复制的源码目录在不在。缺了只记 WARN：psl-local 里可能已经有
    构建好的包，只是再构建这些 local 包会失败。没有 local/pkgs（公开检出）时不报这一项。"""
    if not (C.DEVTOOLS / "local" / "pkgs").is_dir():
        return
    refs = local_work_refs()
    if not refs:
        return
    missing: Dict[str, List[str]] = {}
    for rel, users in sorted(refs.items()):
        parts = rel.split("/")
        for i in range(1, len(parts) + 1):          # 报第一个缺的上级目录：整个源码树都没有时只说它
            head = "/".join(parts[:i])
            if not (C.WORK / head).exists():
                lst = missing.setdefault(head, [])
                lst.extend(u for u in users if u not in lst)
                break
    if missing:
        r.warn("local 包的源码", "%s 下缺少 %s：构建这些 local 包会失败（psl pkg build；psl-local 里已有的包不受影响）"
               % (C.WORK, "；".join("%s/（%s 要用）" % (k, "、".join(v)) for k, v in sorted(missing.items()))))
    else:
        r.ok("local 包的源码", "%s 下有 %s" % (C.WORK, "、".join(k + "/" for k in sorted(refs))))


def check_backends(r: Report) -> None:
    try:
        from psl import emu
        names = sorted(emu.list_backends())
        default = getattr(emu, "DEFAULT_BACKEND", "?")
    except Exception as e:
        r.warn("模拟器后端", "读不了后端描述：%s" % e)
        return
    detail = []
    for n in names:
        try:
            be = emu.load_backend(n)
        except C.PslError as e:
            detail.append("%s（无效：%s）" % (n, e))
            continue
        tags = []
        if be.get("local_only"):
            tags.append("local")
        if not be.get("available", True):
            tags.append("占位")
        detail.append(n + ("（%s）" % "、".join(tags) if tags else ""))
    r.ok("模拟器后端", "%s；默认 %s；新启动的运行方式 %s" % (", ".join(detail) or "（无）", default, emu_runner()))


def probe_target(t, timeout: float = 8) -> Tuple[bool, str]:
    """(SSH 可达, 不可达的原因)。target 模块提供 probe(t, timeout=…) → (可达, 原因) 时用它显示原因（例如 ssh 的
    最后一行错误）；没有时退回 Target.reachable()，只有可达/不可达。"""
    probe = getattr(T, "probe", None)
    if callable(probe):
        try:
            res = probe(t, timeout=timeout)
        except TypeError:                       # 签名对不上：当作没有 probe
            res = None
        except C.PslError as e:
            return False, str(e)
        if isinstance(res, tuple) and len(res) == 2:
            return bool(res[0]), str(res[1] or "").strip()
        if isinstance(res, bool):
            return res, ""
    return bool(t.reachable(timeout=timeout)), ""


def check_targets(r: Report, probe: bool) -> None:
    targets = T.all_targets()
    if not targets:
        r.ok("目标", "还没有（psl emu start 会登记 emu:default）")
        return
    dflt = T.default_name()
    for name, t in sorted(targets.items()):
        label = "目标 %s%s" % (name, "（默认）" if name == dflt else "")
        if not probe:
            r.ok(label, t.endpoint())
            continue
        ok, why = probe_target(t, timeout=8)
        if ok:
            r.ok(label, t.endpoint() + "，SSH 可达")
        else:
            r.warn(label, t.endpoint() + "，SSH 不可达" + ("：" + why if why else "")
                   + ("（模拟器没在运行？psl emu start）" if t.kind == "emu" else ""))


def check_usage(r: Report) -> None:
    parts = {"out": C.OUT, "cache": C.CACHE}
    sizes = ", ".join("%s %s" % (k, _gib(_du(v))) for k, v in parts.items())
    r.ok("devtools 占用", sizes)


def run_checks(probe_targets: bool = False) -> Report:
    r = Report()
    check_host(r)
    check_native(r)
    docker_ok = check_docker(r)
    check_stagea(r, docker_ok)
    if docker_ok:
        old, r.soft = r.soft, not docker_required()
        try:
            check_images(r)
        finally:
            r.soft = old
    check_repo(r)
    check_local_sources(r)
    check_backends(r)
    check_targets(r, probe_targets)
    check_usage(r)
    return r


def cmd_doctor(args) -> int:
    r = run_checks(probe_targets=args.targets)
    if args.json:
        print(json.dumps([{"status": s, "check": n, "detail": d} for s, n, d in r.items], ensure_ascii=False, indent=2))
    else:
        for s, n, d in r.items:
            print("%-4s  %s %s" % (s, C.pad(n, 24), d))
        nf = sum(1 for s, _, _ in r.items if s == "FAIL")
        nw = sum(1 for s, _, _ in r.items if s == "WARN")
        print("\n结论：%s（FAIL %d，WARN %d）" % ("有必需项缺失" if nf else "可以使用", nf, nw))
    return 1 if r.failed else 0


def register(sub) -> None:
    p = sub.add_parser("doctor", help="检查宿主环境（原生 QEMU、Builder VM、docker、磁盘、stageA 产物、SDK/模拟器镜像、本地仓库）")
    p.add_argument("--targets", action="store_true", help="同时检查各目标的 SSH 可达性")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_doctor)
