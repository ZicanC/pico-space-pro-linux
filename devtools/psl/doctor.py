"""psl doctor：宿主环境检查。只读，不构建、不启动任何东西（除了一个 `docker version`/`docker info`）。

结果分三级：PASS / WARN（能用但有缺项，会给出补救命令）/ FAIL（缺了就跑不起来）。有 FAIL 时退出码 1。
"""
from __future__ import annotations

import json
import os
import platform
import sys
from pathlib import Path
from typing import List, Tuple

from psl import common as C
from psl import target as T

FALLBACK_PACKAGES = ["psl-devkit", "psl-emu-guest", "pico-copro", "psl-copro-sim", "monado-pico", "psl-emu-copro"]


def required_packages() -> List[str]:
    """psl pkg build --all 会构建的包（只算这份检出里真的有配方的：没有 local/ 的公开检出只要求公开包）。"""
    try:
        from psl import pkg
        dirs = list(pkg.STANDARD_DIRS)
    except Exception:
        return list(FALLBACK_PACKAGES)
    return [Path(d).name for d in dirs if (C.DEVTOOLS / d / "PKGBUILD").is_file()]


class Report:
    def __init__(self):
        self.items: List[Tuple[str, str, str]] = []

    def add(self, status: str, name: str, detail: str = "") -> None:
        self.items.append((status, name, detail))

    def ok(self, name, detail=""):
        self.add("PASS", name, detail)

    def warn(self, name, detail=""):
        self.add("WARN", name, detail)

    def fail(self, name, detail=""):
        self.add("FAIL", name, detail)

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


def check_host(r: Report) -> None:
    v = sys.version_info
    (r.ok if v >= (3, 9) else r.fail)("Python", "%d.%d.%d（%s）" % (v.major, v.minor, v.micro, sys.executable))
    r.ok("宿主系统", "%s %s %s" % (platform.system(), platform.release(), platform.machine()))
    for cmd in ("docker", "ssh", "ssh-keygen"):
        (r.ok if C.have(cmd) else r.fail)("命令 " + cmd, "" if C.have(cmd) else "没有找到，请安装")
    if C.have("qemu-system-aarch64"):
        r.ok("宿主 qemu（可选）", "已安装；psl emu 目前仍在容器里用 TCG 运行")
    free = C.disk_free_gib(C.DEVTOOLS)
    if free < 5:
        r.fail("磁盘余量", "%.1f GiB（至少需要 5 GiB；SDK 镜像约 2 GiB，模拟器覆盖层约 1 GiB）" % free)
    elif free < 15:
        r.warn("磁盘余量", "%.1f GiB（偏紧；建议 15 GiB 以上）" % free)
    else:
        r.ok("磁盘余量", "%.1f GiB" % free)


def check_docker(r: Report) -> bool:
    if not C.have("docker"):
        return False
    cfg = C.docker_config_dir()
    r.ok("DOCKER_CONFIG", "%s（只含 {}，不会弹钥匙串）" % cfg)
    cp = C.docker("version", "--format", "{{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}",
                  check=False, capture=True, timeout=30)
    if cp.returncode != 0:
        r.fail("docker 守护进程", (cp.stderr or "").strip()[-300:] or "连不上")
        return False
    r.ok("docker 守护进程", cp.stdout.strip())
    cp = C.docker("info", "--format", "{{.NCPU}} {{.MemTotal}} {{.Architecture}}", check=False, capture=True, timeout=30)
    if cp.returncode == 0:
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
    net = C.docker("network", "inspect", C.NETWORK, check=False, capture=True)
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
    if C.image_exists(C.SDK_IMAGE):
        # `docker image inspect .Size` 在 containerd 镜像存储下是压缩后的大小，会误导；用 image ls 的磁盘占用
        size = C.docker("image", "ls", "--format", "{{.Size}}", C.SDK_IMAGE, check=False, capture=True).stdout.strip()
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
    if C.image_exists(C.EMU_IMAGE):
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
    r.ok("模拟器后端", "%s；默认 %s" % (", ".join(detail) or "（无）", default))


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
        elif t.reachable(timeout=8):
            r.ok(label, t.endpoint() + "，SSH 可达")
        else:
            (r.warn if t.kind == "emu" else r.warn)(label, t.endpoint() + "，SSH 不可达"
                                                    + ("（模拟器没在运行？psl emu start）" if t.kind == "emu" else ""))


def check_usage(r: Report) -> None:
    parts = {"out": C.OUT, "cache": C.CACHE}
    sizes = ", ".join("%s %s" % (k, _gib(_du(v))) for k, v in parts.items())
    r.ok("devtools 占用", sizes)


def run_checks(probe_targets: bool = False) -> Report:
    r = Report()
    check_host(r)
    docker_ok = check_docker(r)
    check_stagea(r, docker_ok)
    if docker_ok:
        check_images(r)
    check_repo(r)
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
    p = sub.add_parser("doctor", help="检查宿主环境（docker、磁盘、stageA 产物、SDK/模拟器镜像、本地仓库）")
    p.add_argument("--targets", action="store_true", help="同时检查各目标的 SSH 可达性")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_doctor)
