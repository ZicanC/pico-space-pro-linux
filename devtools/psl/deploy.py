"""部署与调试：psl deploy / run / logs / gdb / strace / trace。

全部只依赖“目标能 SSH”（模拟器和将来的真机相同）：
- deploy：项目的 build-psl/install 用 tar 流经 SSH 推到目标 ~/apps/<名字>（先写 .psl-new 再整体替换）；
  缺的 target_deps 经锁定快照装上（repo.install）。--pkg 则走 PKGBUILD → psl-local → pacman。
- run：（默认先 build + deploy）在目标上用 psl-app-run 带 OpenXR 环境运行，退出码原样返回。
- logs：journalctl（系统单元 / 用户单元 / 内核），模拟器另有串口日志。
- gdb：目标上 gdbserver，SDK 容器里 gdb；SDK 与目标是同一份锁定 rootfs，所以 sysroot 用 / 就对得上。
- strace：目标上 strace 跑应用并取回输出。trace：trace-cmd（需要内核 ftrace；QEMU 测试内核没有）。
"""
from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Dict, List, Optional

from psl import common as C
from psl import repo
from psl import target as T

DEFAULT_GDB_PORT = 2345


# ---------------------------------------------------------------- 项目
def _project_mod():
    from psl import project
    return project


def load(path: Optional[str]) -> dict:
    return _project_mod().load_project(path)


def build(path: Optional[str], release: bool = False) -> dict:
    return _project_mod().build_project(path, release=release)


def check_remote_dir(p: str) -> str:
    """部署目录的安全检查（push_tree 会对它 rm -rf）：只接受 ~/<至少一级> 或至少两级的绝对路径，
    且不能是 /home/<用户> 本身、系统目录或含 . / .. 的路径。project.validate_manifest 也会检查；这里再兜一次底。"""
    import posixpath
    raw = (p or "").strip()
    if not raw or "\n" in raw or "\0" in raw:
        C.die("部署目录为空或含换行：%r" % p, 2)
    parts = raw.split("/")
    if any(x in (".", "..") for x in parts):
        C.die("部署目录不能含 . 或 ..：%r" % p, 2)
    if raw.startswith("~/"):
        rest = posixpath.normpath(raw[2:])
        if rest in ("", ".") or rest.startswith("/"):
            C.die("部署目录 %r 会指向家目录本身" % p, 2)
        return "~/" + rest
    if raw.startswith("/"):
        norm = posixpath.normpath(raw)
        comps = [x for x in norm.split("/") if x]
        top = comps[0] if comps else ""
        if (len(comps) < 2 or (top == "home" and len(comps) < 3) or (top == "root" and len(comps) < 2)
                or top in ("bin", "boot", "dev", "etc", "lib", "lib64", "proc", "run", "sbin", "sys", "usr")
                or norm in ("/var", "/var/lib", "/opt", "/srv", "/tmp", "/mnt")):
            C.die("部署目录 %r 太宽或是系统目录（会被整体替换）" % p, 2)
        return norm
    C.die("部署目录必须是 ~/… 或绝对路径：%r" % p, 2)
    return raw


def remote_dir_of(proj: dict) -> str:
    return check_remote_dir(proj.get("deploy_dir") or ("~/apps/%s" % proj["name"]))


def rpath(p: str) -> str:
    """远端路径 → shell 表达式（~ 展开为 $HOME，其余部分安全引用）。"""
    if p == "~":
        return '"$HOME"'
    if p.startswith("~/"):
        return '"$HOME"/' + shlex.quote(p[2:])
    return shlex.quote(p)


def env_exports(env: Dict[str, str]) -> str:
    return "".join("export %s=%s; " % (k, shlex.quote(str(v))) for k, v in sorted(env.items()))


def run_rel(proj: dict) -> str:
    run = proj.get("run") or ("bin/" + proj["name"])
    return run if run.startswith("/") else "./" + run.lstrip("./")


# ---------------------------------------------------------------- 推送文件
def push_tree(t: T.Target, src: Path, remote_dir: str) -> int:
    """把 src 目录的内容推到目标 remote_dir（整体替换）。返回推送的文件数。"""
    src = Path(src)
    if not src.is_dir():
        C.die("没有 %s：先 psl build" % src)
    d = rpath(check_remote_dir(remote_dir))
    remote = ('set -e; d=%s; case "$d" in ""|/|"$HOME"|"$HOME/") echo "拒绝：部署目录 $d" >&2; exit 2;; esac; '
              'rm -rf "$d.psl-new"; mkdir -p "$d.psl-new"; tar -xzf - -C "$d.psl-new"; '
              'rm -rf "$d"; mv "$d.psl-new" "$d"' % d)
    cmd = t.ssh_cmd(remote)
    C.debug("$ " + C.quote(cmd))
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    n = 0

    def _clean(ti):
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = ""
        return ti
    try:
        with tarfile.open(fileobj=p.stdin, mode="w|gz", format=tarfile.PAX_FORMAT) as tf:
            for path in sorted(src.rglob("*")):
                rel = path.relative_to(src).as_posix()
                if rel.startswith("._") or "/._" in rel or path.name == ".DS_Store":
                    continue
                tf.add(str(path), arcname=rel, recursive=False, filter=_clean)
                if path.is_file():
                    n += 1
    except BrokenPipeError:
        pass
    finally:
        try:
            p.stdin.close()
        except BrokenPipeError:
            pass
    rc = p.wait()
    if rc != 0:
        C.die("推送到 %s:%s 失败（退出码 %d）" % (t.name, remote_dir, rc), rc)
    return n


def fetch_file(t: T.Target, remote: str, local: Path, sudo: bool = False) -> Path:
    local = Path(local)
    local.parent.mkdir(parents=True, exist_ok=True)
    with open(local, "wb") as f:
        cp = C.run(t.ssh_cmd(("sudo cat " if sudo else "cat ") + rpath(remote)), check=False, stdout=f, text=False)
    if cp.returncode != 0:
        C.die("从目标取回 %s 失败" % remote)
    return local


# ---------------------------------------------------------------- deploy / run
def ensure_target_deps(t: T.Target, proj: dict) -> None:
    deps = list(proj.get("target_deps") or [])
    missing = repo.missing_on_target(t, deps)
    if missing:
        C.info("目标上缺少 %s，经锁定快照安装" % ", ".join(missing))
        repo.install(t, missing)


def do_deploy(proj: dict, t: T.Target, deps: bool = True) -> str:
    if deps:
        ensure_target_deps(t, proj)
    rd = remote_dir_of(proj)
    t0 = time.time()
    n = push_tree(t, Path(proj["install_dir"]), rd)
    C.info("已部署 %s → %s:%s（%d 个文件，%.1fs）" % (proj["name"], t.name, rd, n, time.time() - t0))
    return rd


def deploy_pkg(proj: dict, t: T.Target) -> None:
    """--pkg：按项目的 PKGBUILD 打包进 psl-local，再在目标上用 pacman 装（服务类项目用这条路）。"""
    rc = C.run([sys.executable, str(C.DEVTOOLS / "bin" / "psl"), "pkg", "build", str(proj["root"])], check=False).returncode
    if rc != 0:
        C.die("psl pkg build %s 失败" % proj["root"], rc)
    repo.install(t, [proj.get("package") or proj["name"]], reinstall=True)
    if proj.get("service"):
        svc = proj["service"]
        t.ssh("sudo systemctl daemon-reload && sudo systemctl enable --now %s && systemctl --no-pager status %s | head -5"
              % (shlex.quote(svc), shlex.quote(svc)), check=False)


def cmd_deploy(args) -> int:
    proj = load(args.dir)
    t = T.get(args.target)
    if args.pkg:
        deploy_pkg(proj, t)
        return 0
    if args.build or not Path(proj["install_dir"]).is_dir():
        proj = build(args.dir, release=args.release)
    do_deploy(proj, t, deps=not args.no_deps)
    return 0


def remote_run_cmd(proj: dict, app_args: List[str], extra_env: Dict[str, str], wrapper: str = "") -> str:
    env = dict(proj.get("env") or {})
    env.update(extra_env)
    args = list(proj.get("args") or []) + list(app_args)
    argv = " ".join(shlex.quote(a) for a in [run_rel(proj)] + args)
    pre = (wrapper + " ") if wrapper else ""
    return ("cd %s || exit 127; %s"
            "if command -v psl-app-run >/dev/null 2>&1; then exec psl-app-run %s%s; else exec %s%s; fi"
            % (rpath(remote_dir_of(proj)), env_exports(env), pre, argv, pre, argv))


def parse_env(items: Optional[List[str]]) -> Dict[str, str]:
    out = {}
    for it in items or []:
        if "=" not in it:
            C.die("--env 需要 K=V 形式：%s" % it)
        k, v = it.split("=", 1)
        out[k] = v
    return out


def prepare(args, t: T.Target) -> dict:
    """run/gdb/strace 共用：按需 build + deploy。"""
    proj = load(args.dir)
    if not args.no_build:
        proj = build(args.dir, release=getattr(args, "release", False))
    if not args.no_deploy:
        do_deploy(proj, t, deps=True)
    return proj


def _app_args(args) -> List[str]:
    a = list(getattr(args, "app_args", None) or []) + list(getattr(args, "rest", None) or [])
    if a and a[0] == "--":
        a = a[1:]
    return a


def cmd_run(args) -> int:
    t = T.get(args.target)
    proj = prepare(args, t)
    remote = remote_run_cmd(proj, _app_args(args), parse_env(args.env))
    tty = args.tty if args.tty is not None else (sys.stdin.isatty() and sys.stdout.isatty())
    C.info("在 %s 上运行 %s" % (t.name, proj["name"]))
    cp = C.run(t.ssh_cmd(remote, tty=tty), check=False, timeout=args.timeout)
    return cp.returncode


# ---------------------------------------------------------------- logs
def journal_cmd(args) -> str:
    parts = ["sudo", "journalctl", "--no-pager", "-o", args.output]
    if not args.all_boots:
        parts.append("-b")
    if args.kernel:
        parts.append("-k")
    for u in args.unit or []:
        parts += ["-u", u]
    if args.grep:
        parts += ["-g", args.grep]
    if args.since:
        parts += ["--since", args.since]
    if args.follow:
        parts.append("-f")
    parts += ["-n", str(args.lines)]
    # 用户单元（如 monado.service）：`sudo journalctl --user-unit X` 会按调用者（root）的 uid 过滤，看不到 psl 的
    # 用户单元，所以直接按字段匹配：服务自己的输出（_SYSTEMD_USER_UNIT）或 systemd --user 关于它的消息（USER_UNIT）。
    # 字段匹配必须放在选项之后；多个 match 之间用 + 表示“或”。
    matches = []
    for u in args.user_unit or []:
        if matches:
            matches.append("+")
        matches.append("_SYSTEMD_USER_UNIT=" + u)
        matches += ["+", "USER_UNIT=" + u]
    if matches and args.unit:
        C.die("-u 与 --user-unit 请分开查（journalctl 的字段匹配与 -u 组合时语义不直观）", 2)
    return " ".join(shlex.quote(p) for p in parts + matches)


def _tail(path: Path, n: int) -> List[str]:
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        C.die("读不到串口日志 %s" % path)
    lines = data.decode("utf-8", "replace").replace("\r", "").splitlines()
    return lines[-n:]


def cmd_logs(args) -> int:
    t = T.get(args.target)
    if args.serial:
        if t.kind != "emu":
            C.die("--serial 只适用于模拟器目标（真机的串口尚未确定，见 stageA README §6.8）")
        from psl import emu
        path = emu.serial_log_path(t.emu)
        for line in _tail(path, args.lines):
            print(line)
        if args.follow:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                try:
                    while True:
                        b = f.readline()
                        if b:
                            sys.stdout.write(b.decode("utf-8", "replace").replace("\r", ""))
                            sys.stdout.flush()
                        else:
                            time.sleep(0.5)
                except KeyboardInterrupt:
                    return 0
        return 0
    if args.save:
        with open(args.save, "w") as f:
            cp = C.run(t.ssh_cmd(journal_cmd(args)), check=False, stdout=f)
        C.info("已保存到 %s" % args.save)
        return cp.returncode
    return C.run(t.ssh_cmd(journal_cmd(args)), check=False).returncode


# ---------------------------------------------------------------- gdb
def gdb_script(t: T.Target, proj: dict, app_args: List[str], port: int, gdb_cmds: List[str],
               interactive: bool, env: Dict[str, str]) -> str:
    opts = t.ssh_opts(key="/tmp/psl_key", in_container=True) + ["-o", "ExitOnForwardFailure=yes"]
    ssh = "ssh " + " ".join(shlex.quote(o) for o in opts) + " " + shlex.quote(t.dest(in_container=True))
    server = remote_run_cmd(proj, app_args, env, wrapper="gdbserver --once 127.0.0.1:%d" % port)
    cmds = "\n".join(gdb_cmds)
    gdb = "gdb -q -nx -x /tmp/psl.gdb" if interactive else "gdb -q -nx -batch -x /tmp/psl.gdb"
    return "\n".join([
        "set -uo pipefail",
        "install -m600 /psl/keys/psl_ed25519 /tmp/psl_key",
        "cat > /tmp/psl.gdb <<'PSL_GDB_EOF'",
        cmds,
        "PSL_GDB_EOF",
        "%s -L 127.0.0.1:%d:127.0.0.1:%d %s > /tmp/gdbserver.log 2>&1 &" % (ssh, port, port, shlex.quote(server)),
        "SSHPID=$!",
        "for i in $(seq 1 240); do",
        "  grep -q 'Listening on port' /tmp/gdbserver.log && break",
        "  if ! kill -0 $SSHPID 2>/dev/null; then echo 'gdbserver 没有起来：'; cat /tmp/gdbserver.log; exit 1; fi",
        "  sleep 0.5",
        "done",
        "grep -q 'Listening on port' /tmp/gdbserver.log || { echo 'gdbserver 超时'; cat /tmp/gdbserver.log; exit 1; }",
        "cd /work",
        gdb + "; RC=$?",
        "sleep 1; kill $SSHPID 2>/dev/null; wait $SSHPID 2>/dev/null",
        "echo '--- gdbserver（目标）输出 ---'; sed 's/^/| /' /tmp/gdbserver.log | tail -40",
        "exit $RC",
    ]) + "\n"


def cmd_gdb(args) -> int:
    t = T.get(args.target)
    proj = prepare(args, t)
    from psl import sdk
    rel_exe = (Path(proj["run_path"]).resolve().relative_to(Path(proj["root"]).resolve())).as_posix()
    port = args.port or DEFAULT_GDB_PORT
    cmds = ["set pagination off", "set confirm off", "set print pretty on",
            "set sysroot %s" % args.sysroot,
            # 项目自带的共享库（安装在 build-psl/install/lib，目标上在 <部署目录>/lib）
            "set solib-search-path /work/build-psl/install/lib",
            "file /work/%s" % rel_exe,
            "target remote 127.0.0.1:%d" % port]
    for b in args.breaks or []:
        cmds.append("break %s" % b)
    interactive = not args.batch
    if args.batch:
        cmds += ["continue", "bt", "info frame"]
        if args.locals:
            cmds.append("info locals")
        cmds += list(args.ex or [])
        cmds += ["kill", "quit"]
    else:
        cmds += list(args.ex or [])
    script = gdb_script(t, proj, _app_args(args), port, cmds, interactive, parse_env(args.env))
    if t.kind == "ssh":
        C.warn("SDK 容器经 docker 默认网络连接 %s；连不上时检查容器能否访问该地址" % t.host)
    cp = sdk.run_in_sdk(script, workdir=Path(proj["root"]), network=True, keys=True,
                        interactive=interactive, check=False)
    return cp.returncode


# ---------------------------------------------------------------- strace / trace
def cmd_strace(args) -> int:
    t = T.get(args.target)
    proj = prepare(args, t)
    remote_out = "/tmp/psl-strace-%s.txt" % proj["name"]
    flags = "-f -tt" + (" -c" if args.summary else "")
    if args.filter:
        flags += " -e trace=" + shlex.quote(args.filter)
    wrapper = "strace %s -o %s" % (flags, remote_out)
    rc = C.run(t.ssh_cmd(remote_run_cmd(proj, _app_args(args), parse_env(args.env), wrapper=wrapper)),
               check=False).returncode
    out = Path(args.output) if args.output else Path(proj["root"]) / "build-psl" / ("strace-%s.txt" % time.strftime("%Y%m%d-%H%M%S"))
    fetch_file(t, remote_out, out)
    lines = out.read_text(errors="replace").splitlines()
    print("\n".join(lines[-(40 if args.summary else 15):]))
    C.info("strace 输出（%d 行）：%s；应用退出码 %d" % (len(lines), out, rc))
    return rc


def cmd_trace(args) -> int:
    t = T.get(args.target)
    probe = ("[ -d /sys/kernel/tracing/events ] || sudo mount -t tracefs nodev /sys/kernel/tracing 2>/dev/null; "
             "[ -d /sys/kernel/tracing/events ] && command -v trace-cmd >/dev/null")
    if t.ssh(probe, check=False, capture=True).returncode != 0:
        print("目标 %s 不能录制 ftrace：内核没有 tracefs（QEMU 测试内核没开 CONFIG_FTRACE；原厂 GKI 有，真机上可用）"
              "或没有 trace-cmd。" % t.name, file=sys.stderr)
        return 3
    events = args.events or "sched:sched_switch"
    ev = " ".join("-e " + shlex.quote(e) for e in events.split(","))
    remote = "/tmp/psl-trace.dat"
    t.ssh("sudo trace-cmd record %s -o %s sleep %d >/dev/null && sudo chmod 644 %s"
          % (ev, remote, args.duration, remote))
    out = Path(args.output or ("trace-%s.dat" % time.strftime("%Y%m%d-%H%M%S")))
    fetch_file(t, remote, out)
    C.info("已取回 %s（%d 字节）；查看：psl sdk run -- trace-cmd report %s" % (out, out.stat().st_size, out.name))
    return 0


# ---------------------------------------------------------------- 注册
def _common_app_args(p, gdb: bool = False) -> None:
    T.add_target_arg(p)
    p.add_argument("dir", nargs="?", help="项目目录（默认当前目录，需有 psl.json）")
    p.add_argument("--no-build", action="store_true", help="不重新编译")
    p.add_argument("--no-deploy", action="store_true", help="不重新部署（用目标上已有的）")
    p.add_argument("--release", action="store_true", help="RelWithDebInfo 构建")
    p.add_argument("--env", action="append", metavar="K=V", help="附加环境变量（可多次）")
    p.set_defaults(app_args=[])          # `--` 之后的参数由 cli 原样放进 app_args


def register(sub) -> None:
    p = sub.add_parser("deploy", help="把项目的安装目录推到目标 ~/apps/<名字>（--pkg：打包后用 pacman 装）")
    T.add_target_arg(p)
    p.add_argument("dir", nargs="?", help="项目目录（默认当前目录）")
    p.add_argument("--build", action="store_true", help="先重新编译")
    p.add_argument("--release", action="store_true")
    p.add_argument("--no-deps", action="store_true", help="不检查/安装 psl.json 里的 target_deps")
    p.add_argument("--pkg", action="store_true", help="按项目的 PKGBUILD 打包进 psl-local，再在目标上 pacman 安装")
    p.set_defaults(func=cmd_deploy)

    p = sub.add_parser("run", help="（默认先 build + deploy）在目标上运行项目，退出码原样返回")
    _common_app_args(p)
    p.add_argument("--timeout", type=float, help="超时（秒）")
    p.add_argument("--tty", action="store_true", default=None, help="分配终端（默认：本地是终端时才分配）")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("logs", help="目标的 journal / 内核日志；模拟器另有 --serial")
    T.add_target_arg(p)
    p.add_argument("-u", "--unit", action="append", help="系统单元（可多次）")
    p.add_argument("--user-unit", action="append", help="用户单元（如 monado.service）")
    p.add_argument("-k", "--kernel", action="store_true", help="内核日志")
    p.add_argument("-g", "--grep", help="按正则过滤")
    p.add_argument("--since", help="journalctl --since")
    p.add_argument("-n", "--lines", type=int, default=200)
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument("--all-boots", action="store_true", help="不限于本次启动")
    p.add_argument("-o", "--output", default="short-precise", help="journalctl 输出格式")
    p.add_argument("--serial", action="store_true", help="模拟器串口日志（宿主上的文件）")
    p.add_argument("--save", metavar="文件", help="写进本地文件")
    p.set_defaults(func=cmd_logs)

    p = sub.add_parser("gdb", help="目标上 gdbserver + SDK 里的 gdb（--batch 非交互）")
    _common_app_args(p)
    p.add_argument("-b", "--break", dest="breaks", action="append", metavar="位置", help="断点（可多次）")
    p.add_argument("--batch", action="store_true", help="非交互：continue → bt → kill")
    p.add_argument("--locals", action="store_true", help="--batch 时打印局部变量")
    p.add_argument("--ex", action="append", metavar="命令", help="额外的 gdb 命令（可多次）")
    p.add_argument("--port", type=int, help="gdbserver 端口（默认 %d）" % DEFAULT_GDB_PORT)
    p.add_argument("--sysroot", default="/", help="gdb sysroot（默认 /：SDK 与目标同一份锁定 rootfs；target: 则从目标读）")
    p.set_defaults(func=cmd_gdb)

    p = sub.add_parser("strace", help="在目标上用 strace 运行项目并取回输出")
    _common_app_args(p)
    p.add_argument("--summary", action="store_true", help="strace -c 统计")
    p.add_argument("--filter", help="strace -e trace=…")
    p.add_argument("-o", "--output", help="本地输出文件（默认 build-psl/strace-时间.txt）")
    p.set_defaults(func=cmd_strace)

    p = sub.add_parser("trace", help="trace-cmd 录制（需要内核 ftrace）")
    sp = p.add_subparsers(dest="trace_cmd", metavar="<子命令>")
    q = sp.add_parser("record", help="录制并取回 trace.dat")
    T.add_target_arg(q)
    q.add_argument("-e", "--events", help="逗号分隔的事件（默认 sched:sched_switch）")
    q.add_argument("-d", "--duration", type=int, default=5)
    q.add_argument("-o", "--output")
    q.set_defaults(func=cmd_trace)
    p.set_defaults(func=lambda a: (p.print_help(), 2)[1])
