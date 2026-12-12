"""镜像工具：包装 stageA 的构建/校验脚本（不复制它们）；刷写、解锁、恢复类命令**硬禁用**。

psl image build --from-repo：不走 stageA 的 rootfs 构建，而是从基础层仓库 [psl]（psl repo，base/DESIGN.md §6）把系统
装出来——调用 base/image/build-image.sh，产物在 out/image/（只在容器里构建，同样不碰任何设备）。

硬禁用的含义：psl image flash 和 psl device unlock|lock|recovery|backup|reboot-bootloader 不启动任何子进程，
也没有环境变量或参数能打开它们。psl 里唯一会调用 fastboot 的代码在 psl/provision.py（psl install / psl restore）：
它只在模拟设备（psl simdev + provision/fake-fastboot）上执行，对真机有闸门（代码常量
REAL_DEVICE_STAGE0_DONE = False，为 False 时连只读的演练也不启动真的 fastboot），只允许写 init_boot / vbmeta 和
super 里的 psl_* 逻辑分区，先备份，永远不碰 userdata。这个模块本身不调用 fastboot / adb / edl / dd。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from psl import common as C

DISABLED_EXIT = 3

STAGE0 = [
    "确认能否解锁 bootloader、引导自定义 boot / init_boot / vendor_boot（ABL 只见 oem unlock-token，可能需要厂商 token）",
    "确认恢复手段：A/B 回滚、fastboot、高通 EDL（9008），以及有没有可用的官方刷机包",
    "备份原厂分区的 hash 和必要镜像（只存本地）",
    "准备串口或 adb 等调试手段",
    "制定温控和电源安全规则：不自行驱动 Vivian 的上电 GPIO",
]

DISABLED_CMDS = {
    ("image", "flash"): "把 PSL 镜像写进设备分区",
    ("device", "unlock"): "解锁 bootloader",
    ("device", "lock"): "重新锁定 bootloader",
    ("device", "recovery"): "从故障中恢复设备（刷回原厂分区）",
    ("device", "backup"): "从设备读出原厂分区做备份",
    ("device", "reboot-bootloader"): "让设备重启进 fastboot",
}

# stageA 脚本（相对 stageA 目录）
SCRIPTS = {
    "rootfs": ["rootfs/build-rootfs.sh"],
    "relock": ["rootfs/build-rootfs.sh", "--relock"],
    "initramfs": ["initramfs/build-initramfs.sh"],
    "kernel": ["kernel-test/build-test-kernel.sh"],
    "assets": ["initramfs/test/make-assets.sh"],
    "verify-rootfs": ["rootfs/verify-rootfs.sh"],
    "qemu-tests": ["initramfs/test/run-tests.sh"],
}


def disabled_message(group: str, cmd: str) -> str:
    what = DISABLED_CMDS.get((group, cmd), "操作真机")
    lines = [
        "psl %s %s（%s）已硬禁用。" % (group, cmd, what),
        "原因：阶段 0 尚未确认（ROADMAP：没有可靠的恢复手段就不刷写任何分区）。",
        "这条命令不调用 fastboot / adb / edl，也没有开关能打开它；没有执行任何操作。",
        "（psl install / psl restore 里有调用 fastboot 的代码，但只对模拟设备执行：真机闸门关着，同样要等阶段 0。）",
        "阶段 0 检查清单：",
    ]
    lines += ["  [ ] " + s for s in STAGE0]
    lines.append("今天可以做的：psl image build / verify / info，在模拟器里验证（psl emu start），"
                 "以及在模拟设备上演练安装和还原（psl simdev create，然后 psl install --device sim:<名字>）。")
    return "\n".join(lines)


def cmd_disabled(args) -> int:
    print(disabled_message(args.disabled_group, args.disabled_cmd), file=sys.stderr)
    return DISABLED_EXIT


# ---------------------------------------------------------------- info / verify
def _read(p: Path) -> str:
    try:
        return p.read_text().strip()
    except OSError:
        return ""


def _rootfs_conf() -> dict:
    out = {}
    for line in _read(C.stagea_paths()["rootfs_conf"]).splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip("'\"")
    return out


def image_info() -> dict:
    p = C.stagea_paths()
    conf = _rootfs_conf()
    info = {
        "stageA": str(C.STAGEA),
        "rootfs": {
            "ext4": str(p["rootfs_ext4"]), "exists": p["rootfs_ext4"].exists(),
            "sha256": C.recorded_sha256(p["rootfs_sums"], p["rootfs_ext4"].name),
            "erofs_sha256": C.recorded_sha256(p["rootfs_sums"], p["rootfs_erofs"].name),
            "label": conf.get("ROOTFS_LABEL"), "uuid": conf.get("ROOTFS_UUID"), "size": conf.get("ROOTFS_SIZE"),
            "packages": max(0, len(_read(p["rootfs_manifest"]).splitlines()) - 1),
            "build_info": _read(p["rootfs_dir"] / "build-info.txt"),
        },
        "initramfs": {
            "file": str(p["initramfs"]), "exists": p["initramfs"].exists(),
            "sha256": C.recorded_sha256(p["initramfs_sums"], p["initramfs"].name),
            "build_info": _read(p["initramfs"].parent / "build-info.txt"),
        },
        "test_kernel": {
            "image": str(p["kernel"]), "exists": p["kernel"].exists(),
            "release": _read(p["kernelrelease"]),
            "sha256": C.recorded_sha256(p["kernel_dir"] / "SHA256SUMS", "Image"),
        },
        "local_only": {
            "init_boot": str(C.STAGEA / "out" / "local-only" / "init_boot.psl.img"),
            "exists": (C.STAGEA / "out" / "local-only" / "init_boot.psl.img").exists(),
            "note": "含原厂 init：只在本地，不分发、不上传，没有刷写过",
        },
    }
    lockhdr = [l for l in _read(p["packages_lock"]).splitlines() if l.startswith("#db ")]
    info["lock_db"] = {l.split()[1]: l.split()[2] for l in lockhdr if len(l.split()) >= 3}
    if (C.DEVTOOLS / "sdk" / "packages.lock").exists():
        # SDK 锁绑定的是 rootfs 的包集合（#rootfs-packages），不是 ext4 的字节：包集合不变的 stageA 重建不用 relock
        try:
            from psl import sdk
            _, pkgs = sdk.rootfs_snapshot(wait=0)
            info["sdk_lock_matches_rootfs"] = sdk.parse_lock().get("rootfs_packages") == sdk.package_set_hash(pkgs)
        except C.PslError:
            info["sdk_lock_matches_rootfs"] = False
    return info


def cmd_info(args) -> int:
    info = image_info()
    if args.json:
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0
    r, i, k, lo = info["rootfs"], info["initramfs"], info["test_kernel"], info["local_only"]
    print("stageA：%s" % info["stageA"])
    print("rootfs：%s%s" % (r["ext4"], "" if r["exists"] else "（不存在）"))
    print("  卷标 %s  UUID %s  大小 %s  包 %d 个" % (r["label"], r["uuid"], r["size"], r["packages"]))
    print("  sha256(ext4)  %s" % r["sha256"])
    print("  sha256(erofs) %s" % r["erofs_sha256"])
    for line in r["build_info"].splitlines():
        print("  | " + line)
    print("initramfs：%s%s" % (i["file"], "" if i["exists"] else "（不存在）"))
    print("  sha256 %s" % i["sha256"])
    print("测试内核：%s  %s" % (k["release"] or "?", k["image"] if k["exists"] else "（不存在）"))
    print("锁定同步数据库：%s" % ", ".join("%s=%s…" % (n, s[:12]) for n, s in sorted(info["lock_db"].items())))
    if "sdk_lock_matches_rootfs" in info:
        print("SDK 锁与当前 rootfs 的包集合对应：%s" % ("是" if info["sdk_lock_matches_rootfs"]
                                                     else "否（包集合变了或 stageA 正在重建：psl sdk info 看原因，必要时 psl sdk build --relock）"))
    if lo["exists"]:
        print("本地专用：%s（%s）" % (lo["init_boot"], lo["note"]))
    return 0


def verify_quick() -> list:
    """按 SHA256SUMS 重新计算校验和（ext4 4 GiB，M 系列 Mac 上几秒）。返回 [(名字, 结果, 说明)]。"""
    p = C.stagea_paths()
    checks = [
        (p["rootfs_ext4"], p["rootfs_sums"]),
        (p["rootfs_erofs"], p["rootfs_sums"]),
        (p["initramfs"], p["initramfs_sums"]),
        (p["kernel"], p["kernel_dir"] / "SHA256SUMS"),
    ]
    res = []
    for f, sums in checks:
        want = C.recorded_sha256(sums, f.name)
        if not f.exists():
            res.append((f.name, "FAIL", "文件不存在"))
        elif not want:
            res.append((f.name, "FAIL", "%s 里没有记录" % sums))
        else:
            got = C.sha256_file(f)
            res.append((f.name, "PASS" if got == want else "FAIL",
                        got if got == want else "记录 %s，实际 %s" % (want, got)))
    return res


def run_stagea(name: str, extra=(), dry_run: bool = False) -> int:
    script = SCRIPTS[name]
    path = C.STAGEA / script[0]
    C.require(path, "stageA 目录不完整")
    cmd = ["bash", str(path)] + script[1:] + list(extra)
    if dry_run:
        print("将执行：" + C.quote(cmd))
        return 0
    C.docker_config_dir()      # 让 stageA 的脚本沿用同一份 {} 配置
    C.info("调用 stageA：%s" % C.quote(cmd))
    return C.run(cmd, check=False, cwd=C.STAGEA).returncode


def cmd_verify(args) -> int:
    rc = 0
    for name, st, detail in verify_quick():
        print("%s: %s  %s" % (st, name, detail))
        if st != "PASS":
            rc = 1
    if args.full:
        rc |= run_stagea("verify-rootfs", dry_run=args.dry_run)
    if args.qemu is not None:
        rc |= run_stagea("qemu-tests", [args.qemu] if args.qemu else [], dry_run=args.dry_run)
    return 1 if rc else 0


def build_plan(args) -> list:
    parts = [n for n in ("relock", "rootfs", "initramfs", "kernel", "assets") if getattr(args, n, False)]
    if not parts:
        parts = ["rootfs", "initramfs"]
    if "relock" in parts and "rootfs" not in parts:
        parts.insert(parts.index("relock") + 1, "rootfs")     # 刷新锁之后必须按新锁重建
    return parts


AFTER_BUILD_HINT = (
    "之后对已有模拟器实例的影响：\n"
    "  - rootfs：有 rootfs 快照的实例继续用各自的快照，psl emu reset（或 start --fresh）才换到新的 rootfs；"
    "没有快照的实例（文件系统不支持零拷贝克隆）在 rootfs 变了以后只能 reset\n"
    "  - 内核/initramfs：字节变了时 psl emu start 会拒绝启动已有实例，要加 --allow-boot-update（保留客体里的改动）"
    "或 reset\n"
    "  - SDK：只有 rootfs 的包集合或锁定数据库变了才需要 psl sdk build --relock（psl sdk info 会提示）")


FROM_REPO_SCRIPT = C.DEVTOOLS / "base" / "image" / "build-image.sh"
FROM_REPO_OUT = C.OUT / "image"
FROM_REPO_ONLY = ("ext4", "base_only", "with_kernel", "meta_order", "allow_unsigned", "out")       # 只对 --from-repo 有意义的参数


def from_repo_argv(args) -> list:
    """base/image/build-image.sh 的命令行（psl image build --from-repo 就是它的包装）。"""
    cmd = ["bash", str(FROM_REPO_SCRIPT)]
    if getattr(args, "ext4", False):
        cmd.append("--ext4")
    if getattr(args, "base_only", False):
        cmd.append("--base-only")
    if getattr(args, "with_kernel", False):
        cmd.append("--with-kernel")
    if getattr(args, "meta_order", False):
        cmd.append("--meta-order")
    if getattr(args, "allow_unsigned", False):
        cmd.append("--allow-unsigned")
    if getattr(args, "out", None):
        cmd += ["--out", str(Path(args.out).expanduser().resolve())]
    return cmd


def build_from_repo(args) -> int:
    stagea = [n for n in ("relock", "rootfs", "initramfs", "kernel", "assets") if getattr(args, n, False)]
    if stagea:
        C.die("--from-repo 不能和 stageA 的构建选项（%s）一起用" % " ".join("--" + n for n in stagea), 2)
    C.require(FROM_REPO_SCRIPT, "这份检出里没有 base/image（从仓库构建镜像的脚本）")
    cmd = from_repo_argv(args)
    if args.dry_run:
        print("将执行：" + C.quote(cmd))
        return 0
    C.docker_config_dir()
    C.info("从仓库 [psl] 构建镜像：%s（结果写在 %s）" % (C.quote(cmd), C.rel(Path(args.out).expanduser().resolve())
                                                 if getattr(args, "out", None) else C.rel(FROM_REPO_OUT)))
    rc = C.run(cmd, check=False, cwd=C.DEVTOOLS, env={"PSL_WORK": str(C.WORK), "PSL_STAGEA": str(C.STAGEA)}).returncode
    if rc != 0:
        C.die("从仓库构建镜像失败（退出码 %d；日志 logs/base/image-build.log）" % rc, rc)
    return 0


def cmd_build(args) -> int:
    if getattr(args, "from_repo", False):
        return build_from_repo(args)
    extra = [n for n in FROM_REPO_ONLY if getattr(args, n, None)]
    if extra:
        C.die("%s 只能和 --from-repo 一起用" % " ".join("--" + n.replace("_", "-") for n in extra), 2)
    parts = build_plan(args)
    C.info("构建 stageA 产物：%s（结果写在 %s/out）。%s" % (" → ".join(parts), C.STAGEA, AFTER_BUILD_HINT))
    for n in parts:
        rc = run_stagea(n, dry_run=args.dry_run)
        if rc != 0:
            C.die("stageA 的 %s 失败（退出码 %d）" % (n, rc), rc)
    return 0


def register(sub) -> None:
    p = sub.add_parser("image", help="镜像：build/verify/info（调用 stageA；build --from-repo 从仓库 psl 构建）；flash 硬禁用")
    sp = p.add_subparsers(dest="image_cmd", metavar="<子命令>")
    q = sp.add_parser("info", help="stageA 产物的版本、校验和、包数")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_info)
    q = sp.add_parser("verify", help="按 SHA256SUMS 校验；--full 跑 stageA 的容器验证，--qemu 跑 QEMU 场景测试")
    q.add_argument("--full", action="store_true", help="另外运行 stageA rootfs/verify-rootfs.sh（约 3 分钟）")
    q.add_argument("--qemu", nargs="?", const="", metavar="场景", help="另外运行 stageA 的 QEMU 场景测试（可指定一个场景名）")
    q.add_argument("--dry-run", action="store_true", help="只打印要执行的 stageA 命令")
    q.set_defaults(func=cmd_verify)
    q = sp.add_parser("build", help="调用 stageA 构建（默认 rootfs + initramfs）；--from-repo：从仓库 [psl] 构建镜像",
                      description="不带 --from-repo：调用 stageA 的构建脚本（默认 rootfs + initramfs），结果在 stageA 的 "
                                  "out/。--from-repo：从基础层仓库 [psl]（psl repo build）+ 锁定的 ALARM 快照把系统装出来，"
                                  "生成 erofs(+verity) 槽镜像，结果在 out/image/（base/README.md）。两种都只在容器里构建。")
    for n, h in (("relock", "刷新包锁（rootfs/build-rootfs.sh --relock），之后按新锁重建 rootfs"),
                 ("rootfs", "rootfs（ext4 + erofs）"), ("initramfs", "initramfs"),
                 ("kernel", "QEMU 测试内核（约 10 分钟）"), ("assets", "QEMU 测试素材")):
        q.add_argument("--" + n, action="store_true", help=h)
    q.add_argument("--from-repo", action="store_true",
                   help="从仓库 [psl] 构建镜像（base/image/build-image.sh）：装 psl-base，仓库里有的话加 psl-xr，"
                        "仓库签了名时加 psl-keyring；自编内核包要另外加 --with-kernel")
    q.add_argument("--ext4", action="store_true", help="（--from-repo）另外生成可写的开发根 ext4（4 GiB 稀疏文件）；默认只有 erofs")
    q.add_argument("--base-only", action="store_true", help="（--from-repo）只装 psl-base")
    q.add_argument("--with-kernel", action="store_true",
                   help="（--from-repo）另外装自编内核包 linux-pico-swan（阶段 C / 可选，默认不装）")
    q.add_argument("--meta-order", action="store_true",
                   help="（--from-repo）只把 [psl] 的包交给 pacman，不先按 stageA 的顺序列 packages.txt 的包")
    q.add_argument("--allow-unsigned", action="store_true",
                   help="（--from-repo）本机有签名密钥而仓库没有签名时也构建（默认失败：多半是忘了 psl repo sign）")
    q.add_argument("--out", metavar="目录", help="（--from-repo）输出目录（默认 out/image）")
    q.add_argument("--dry-run", action="store_true", help="只打印要执行的命令")
    q.set_defaults(func=cmd_build)
    q = sp.add_parser("flash", help="（硬禁用，阶段 0 之前不可用）")
    q.add_argument("rest", nargs=argparse.REMAINDER)
    q.set_defaults(func=cmd_disabled, disabled_group="image", disabled_cmd="flash", passthrough=True)
    # _p=p：在定义时绑定（直接引用 p 会拿到下面重新赋值的 device 解析器）
    p.set_defaults(func=lambda a, _p=p: (_p.print_help(), 2)[1])

    p = sub.add_parser("device", help="真机操作：unlock/lock/recovery/backup/reboot-bootloader（全部硬禁用）")
    sp = p.add_subparsers(dest="device_cmd", metavar="<子命令>")
    for (g, c), what in DISABLED_CMDS.items():
        if g != "device":
            continue
        q = sp.add_parser(c, help="（硬禁用）" + what)
        q.add_argument("rest", nargs=argparse.REMAINDER)
        q.set_defaults(func=cmd_disabled, disabled_group="device", disabled_cmd=c, passthrough=True)
    p.set_defaults(func=lambda a, _p=p: (_p.print_help(), 2)[1])
