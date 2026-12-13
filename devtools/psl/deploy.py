"""部署与调试：psl deploy / run / logs / gdb / strace / trace。

全部只依赖“目标能 SSH”（模拟器和将来的真机相同）：
- deploy：项目的 build-psl/install 用 tar 流经 SSH 推到目标 ~/apps/<名字>（先写 .psl-new 再整体替换）；
  缺的 target_deps 经锁定快照装上（devkit.install_packages → repo.install）。--pkg 则走 PKGBUILD → psl-local →
  pacman，有 service 时再 daemon-reload + enable + restart 并确认它在运行。
- run：（默认先 build + deploy）在目标上用 psl-app-run 带 OpenXR 环境运行，退出码原样返回（应用被信号结束时
  是 128+信号；--timeout 由目标上的 timeout(1) 执行，超时退出码 124）。
- logs：journalctl（系统单元 / 用户单元 / 内核），模拟器另有串口日志。
- gdb：目标上 gdbserver，SDK 容器里 gdb；SDK 与目标是同一份锁定 rootfs，所以 sysroot 用 / 就对得上。
- strace：目标上 strace 跑应用并取回输出。trace：trace-cmd（需要内核 ftrace；QEMU 测试内核没有）。
"""
from __future__ import annotations

import argparse
import dataclasses
import functools
import os
import shlex
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from psl import common as C
from psl import repo
from psl import target as T

DOCKER_HOST_ALIAS = "host.docker.internal"   # 原生模拟器实例登记的容器内地址（emu.DOCKER_HOST_ALIAS）

DEFAULT_GDB_PORT = 2345
TIMEOUT_KILL_AFTER = 5          # psl run --timeout：目标上到时先 SIGTERM，再过这么多秒还在就 SIGKILL
LOCAL_TIMEOUT_GRACE = 15        # 本地兜底：比 --timeout 多等的秒数（SSH 连接 + 上面的 SIGKILL 宽限）
STOP_GRACE = 5                  # 本地兜底时 SIGTERM ssh 之后等它退出的秒数，之后才 SIGKILL
TRACE_NO_TRACEFS = 3            # psl trace record 的退出码：内核没有 tracefs（预期内的限制）
TRACE_NO_TRACE_CMD = 2          # 目标上没有 trace-cmd


# ---------------------------------------------------------------- 项目
def _project_mod():
    from psl import project
    return project


def _devkit():
    # 用到时才导入：给目标装包统一走 devkit.install_packages（拒绝把 psl-emu-* 装进非模拟器目标、
    # psl-local 里缺本地包时提示先 psl pkg build --all）
    from psl import devkit
    return devkit


def load(path: Optional[str]) -> dict:
    return _project_mod().load_project(path)


def build(path: Optional[str], release: bool = False) -> dict:
    return _project_mod().build_project(path, release=release)


def check_remote_dir(p: str) -> str:
    """部署目录的安全检查（push_tree 会对它 rm -rf）。规则只有一份：project.check_deploy_dir（psl.json 加载时
    已经检查过；这里对传进来的任何值再检查一次）。返回规范化后的写法；不合格时 PslError（退出码 2）。"""
    return _project_mod().check_deploy_dir(p, src="部署目录")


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
    if run.startswith("/"):
        return run
    while run.startswith("./"):        # 只去掉 ./ 前缀（lstrip("./") 会把 .bin/x 的点也去掉）
        run = run[2:]
    return "./" + run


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


def fetch_and_remove(t: T.Target, remote: str, local: Path) -> bool:
    """取回目标上的输出文件，然后在目标上删掉它。文件不存在或为空时返回 False（本地不留文件、不覆盖已有的）；
    SSH 或 cat 失败时 PslError。"""
    local = Path(local)
    local.parent.mkdir(parents=True, exist_ok=True)
    part = local.with_name(local.name + ".part-psl")
    r = rpath(remote)
    script = "if [ -s %s ]; then cat %s; rc=$?; else rc=3; fi; rm -f %s; exit $rc" % (r, r, r)
    try:
        with open(part, "wb") as f:
            rc = C.run(t.ssh_cmd(script), check=False, stdout=f, text=False).returncode
        if rc == 0:
            os.replace(part, local)
            return True
    finally:
        if part.exists():
            part.unlink()
    if rc == 3:
        return False
    C.die("从目标取回 %s 失败（退出码 %d）" % (remote, rc), rc)
    return False


# ---------------------------------------------------------------- deploy / run
def ensure_target_deps(t: T.Target, proj: dict) -> None:
    deps = list(proj.get("target_deps") or [])
    missing = repo.missing_on_target(t, deps)
    if missing:
        C.info("目标上缺少 %s，经锁定快照安装" % ", ".join(missing))
        _devkit().install_packages(t, missing)


def do_deploy(proj: dict, t: T.Target, deps: bool = True) -> str:
    if deps:
        ensure_target_deps(t, proj)
    rd = remote_dir_of(proj)
    t0 = time.time()
    n = push_tree(t, Path(proj["install_dir"]), rd)
    C.info("已部署 %s → %s:%s（%d 个文件，%.1fs）" % (proj["name"], t.name, rd, n, time.time() - t0))
    return rd


def service_restart_script(svc: str) -> str:
    """deploy --pkg 装完包之后在目标上执行（bash -s）：daemon-reload → enable → restart（`enable --now` 对已在运行
    的服务什么也不做，pacman 换掉的程序不会重新加载）→ 稍等之后确认服务在运行（没有在启动后崩溃、没有被
    Restart= 自动重启过；oneshot 服务成功跑完也算）。正常时打印 status 的前几行、退出码 0；否则打印
    systemctl status 和最近 20 行 journal，退出码非零。"""
    return r"""
svc=%(svc)s
rc=0
sudo systemctl daemon-reload || rc=$?
if [ $rc = 0 ]; then sudo systemctl enable "$svc" || rc=$?; fi
if [ $rc = 0 ]; then sudo systemctl restart "$svc" || rc=$?; fi
if [ $rc = 0 ]; then
  sleep 2                                    # 刚启动就崩溃的服务这时处于 failed 或 activating（auto-restart）
  st=$(systemctl is-active "$svc" 2>/dev/null)
  n=$(systemctl show -p NRestarts --value "$svc" 2>/dev/null)
  if [ "$st" = active ] && [ "${n:-0}" = 0 ]; then
    systemctl --no-pager status "$svc" 2>&1 | head -5
    exit 0
  fi
  if [ "$(systemctl show -p Type --value "$svc" 2>/dev/null)" = oneshot ] &&
     [ "$(systemctl show -p Result --value "$svc" 2>/dev/null)" = success ]; then
    echo "$svc（oneshot）已成功运行完"
    exit 0
  fi
  echo "$svc 没有在运行（is-active：${st:-?}，自动重启次数：${n:-?}）" >&2
  rc=3
fi
echo "--- systemctl status $svc" >&2
systemctl --no-pager status "$svc" >&2
echo "--- journalctl -u $svc（最近 20 行）" >&2
sudo journalctl --no-pager -u "$svc" -n 20 >&2
exit $rc
""" % {"svc": shlex.quote(svc)}


def deploy_pkg(proj: dict, t: T.Target) -> int:
    """--pkg：按项目的 PKGBUILD 打包进 psl-local，再在目标上用 pacman 装（服务类项目用这条路）。psl.json 有
    service 时重启它并确认它在运行（不在运行时返回非零）。返回退出码。"""
    rc = C.run([sys.executable, str(C.DEVTOOLS / "bin" / "psl"), "pkg", "build", str(proj["root"])], check=False).returncode
    if rc != 0:
        C.die("psl pkg build %s 失败" % proj["root"], rc)
    pkg = proj.get("package") or proj["name"]
    _devkit().install_packages(t, [pkg], reinstall=True)
    svc = proj.get("service")
    if not svc:
        C.info("已在 %s 上安装 %s（psl.json 没有 service，不启停服务）" % (t.name, pkg))
        return 0
    C.info("重启服务 %s（daemon-reload → enable → restart）并确认它在运行" % svc)
    rc = t.ssh("bash -s", input=service_restart_script(svc), check=False).returncode
    if rc == 255:
        C.error("SSH 到 %s 失败（退出码 255）：包已安装，服务 %s 的状态未知" % (t.name, svc))
    elif rc != 0:
        C.error("服务 %s 没有正常运行（退出码 %d）：上面是 systemctl status 和最近的 journal；完整日志：psl logs -t %s -u %s"
                % (svc, rc, t.name, svc))
    else:
        C.info("已在 %s 上安装 %s，服务 %s 在运行新装的版本" % (t.name, pkg, svc))
    return rc


def cmd_deploy(args) -> int:
    proj = load(args.dir)
    t = T.get(args.target)
    if args.pkg:
        return deploy_pkg(proj, t)
    if args.build or not Path(proj["install_dir"]).is_dir():
        proj = build(args.dir, release=args.release)
    do_deploy(proj, t, deps=not args.no_deps)
    return 0


def secs(t: float) -> str:
    """秒数 → timeout(1) 认的写法（不用科学计数法；至少 0.001）。"""
    s = ("%.3f" % t).rstrip("0").rstrip(".")
    return s if s not in ("", "0") else "0.001"


def remote_run_cmd(proj: dict, app_args: List[str], extra_env: Dict[str, str], wrapper: str = "",
                   timeout: Optional[float] = None) -> str:
    """在目标上运行应用的命令（由目标上登录用户的 shell 执行）。

    - 不用 exec：shell 留在前面，最后 `exit $?` 经 SSH 的 exit-status 报告应用的退出码；应用被信号结束时就是
      128+信号。（应用自己成了 SSH 会话的进程时，sshd 只发 exit-signal，OpenSSH 客户端不认、以 255 退出，
      和连接失败分不开。）trap：-t 时 Ctrl-C 的 SIGINT 也发给 shell，没有 trap 时 shell 会跟着被信号结束。
    - timeout（秒）：用目标上的 coreutils timeout 限时（--foreground：-t 时应用照样能读终端、收到 Ctrl-C）；
      到时先 SIGTERM，再过 TIMEOUT_KILL_AFTER 秒还在就 SIGKILL。超时的退出码 124（被 SIGKILL 时 137）。"""
    env = dict(proj.get("env") or {})
    env.update(extra_env)
    args = list(proj.get("args") or []) + list(app_args)
    argv = " ".join(shlex.quote(a) for a in [run_rel(proj)] + args)
    tmo = ("timeout --foreground -k %s %s " % (secs(TIMEOUT_KILL_AFTER), secs(timeout))) if timeout is not None else ""
    wrap = (wrapper + " ") if wrapper else ""
    return ("trap 'exit $?' INT QUIT; cd %s || exit 127; %s"
            "if command -v psl-app-run >/dev/null 2>&1; then %spsl-app-run %s%s; else %s%s%s; fi; exit $?"
            % (rpath(remote_dir_of(proj)), env_exports(env), tmo, wrap, argv, tmo, wrap, argv))


def parse_env(items: Optional[List[str]]) -> Dict[str, str]:
    """--env K=V（可多次）。变量名的规则与 psl.json 的 env 相同（project.ENV_KEY_RE）。"""
    out = {}
    for it in items or []:
        if "=" not in it:
            C.die("--env 需要 K=V 形式：%s" % it, 2)
        k, v = it.split("=", 1)
        if not _project_mod().ENV_KEY_RE.fullmatch(k):
            C.die("--env 变量名不合法：%r（只能有字母、数字、下划线，且不以数字开头）" % k, 2)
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


def _save_tty():
    """本地终端（stdin）的 termios 设置；不是终端时 None。ssh -t 把终端切到 raw 模式，被 SIGKILL 时来不及恢复。"""
    try:
        import termios
    except ImportError:
        return None
    try:
        if not sys.stdin.isatty():
            return None
        fd = sys.stdin.fileno()
        return fd, termios.tcgetattr(fd)
    except (termios.error, OSError, ValueError):
        return None


def _tty_key(attrs) -> list:
    """比较用的终端设置：去掉 PENDIN（内核自己维护的状态位：切回规范模式时 BSD/macOS 会把它置上）。"""
    import termios
    a = list(attrs)
    a[3] &= ~getattr(termios, "PENDIN", 0)
    return a


def _restore_tty(saved) -> None:
    """终端设置和 _save_tty 时不一样了（ssh 没能恢复）才写回去。"""
    if not saved:
        return
    import termios
    fd, attrs = saved
    try:
        if _tty_key(termios.tcgetattr(fd)) != _tty_key(attrs):
            termios.tcsetattr(fd, termios.TCSADRAIN, attrs)
    except (termios.error, OSError, ValueError):
        pass


def _stop_process(p: subprocess.Popen, grace: Optional[float] = None) -> int:
    """SIGTERM（ssh 会恢复本地终端、关掉连接），grace（默认 STOP_GRACE）秒后还在才 SIGKILL。返回退出码。"""
    if p.poll() is None:
        p.terminate()
        try:
            return p.wait(timeout=STOP_GRACE if grace is None else grace)
        except subprocess.TimeoutExpired:
            p.kill()
    return p.wait()


def run_with_timeout(cmd: List[str], tty: bool = False, timeout: Optional[float] = None) -> Tuple[int, bool]:
    """运行（ssh）命令，继承 stdio，等它结束。返回 (退出码, 是否在本地超时)。

    timeout 只是本地兜底（真正的超时在目标上执行，见 remote_run_cmd）：多等 LOCAL_TIMEOUT_GRACE 秒还没结束，
    就 SIGTERM → STOP_GRACE 秒后 SIGKILL。tty=True 时事后检查本地终端，没恢复就恢复（不让终端停在 raw 模式）。"""
    cmd = [str(c) for c in cmd]
    C.debug("$ " + C.quote(cmd))
    saved = _save_tty() if tty else None
    try:
        try:
            p = subprocess.Popen(cmd)
        except FileNotFoundError:
            C.die("找不到命令：%s" % cmd[0], 127)
        try:
            return p.wait(timeout=None if timeout is None else timeout + LOCAL_TIMEOUT_GRACE), False
        except subprocess.TimeoutExpired:
            return _stop_process(p), True
        except KeyboardInterrupt:
            _stop_process(p)
            raise
    finally:
        _restore_tty(saved)


def check_timeout(value: Optional[float]) -> Optional[float]:
    if value is not None and not (0 < value < float("inf")):
        C.die("--timeout 要是正的秒数，现在是 %r" % value, 2)
    return value


def cmd_run(args) -> int:
    timeout = check_timeout(args.timeout)
    env = parse_env(args.env)
    t = T.get(args.target)
    proj = prepare(args, t)
    remote = remote_run_cmd(proj, _app_args(args), env, timeout=timeout)
    tty = args.tty if args.tty is not None else (sys.stdin.isatty() and sys.stdout.isatty())
    C.info("在 %s 上运行 %s%s" % (t.name, proj["name"], "（限时 %s 秒）" % secs(timeout) if timeout else ""))
    t0 = time.time()
    rc, local_timeout = run_with_timeout(t.ssh_cmd(remote, tty=tty), tty=tty, timeout=timeout)
    # 目标上的 timeout(1)：到时结束了应用 → 124；应用不理 SIGTERM、被 SIGKILL → 137
    if timeout is not None and (local_timeout or (rc in (124, 137) and time.time() - t0 >= timeout)):
        C.error("%s 运行超过 --timeout %s 秒，已结束（退出码 124）" % (proj["name"], secs(timeout)))
        return 124
    if rc == 255:
        C.warn("退出码 255：通常是 SSH 连接失败或中断（应用被信号结束时退出码是 128+信号）")
    return rc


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
               interactive: bool, env: Dict[str, str], known_hosts: str = "") -> str:
    """SDK 容器里执行的脚本。known_hosts：宿主 out/known_hosts 的内容（ssh 类目标），先写进容器里的
    T.KNOWN_HOSTS_IN_CONTAINER，记录过的主机密钥就会被校验（否则容器里的 accept-new 什么都接受）。"""
    opts = t.ssh_opts(key="/tmp/psl_key", in_container=True) + ["-o", "ExitOnForwardFailure=yes"]
    ssh = "ssh " + " ".join(shlex.quote(o) for o in opts) + " " + shlex.quote(t.dest(in_container=True))
    server = remote_run_cmd(proj, app_args, env, wrapper="gdbserver --once 127.0.0.1:%d" % port)
    cmds = "\n".join(gdb_cmds)
    gdb = "gdb -q -nx -x /tmp/psl.gdb" if interactive else "gdb -q -nx -batch -x /tmp/psl.gdb"
    kh = []
    if known_hosts.strip():
        kh = ["cat > %s <<'PSL_KH_EOF'" % T.KNOWN_HOSTS_IN_CONTAINER, known_hosts.strip("\n"), "PSL_KH_EOF"]
    return "\n".join([
        "set -uo pipefail",
        "install -m600 /psl/keys/psl_ed25519 /tmp/psl_key",
    ] + kh + [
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
    env = parse_env(args.env)
    t = T.get(args.target)
    proj = prepare(args, t)
    known_hosts = ""
    if t.kind == "ssh":
        # 先从宿主连一次：连不上早点报错，连上了 out/known_hosts 里就有它的主机密钥（容器里据此校验）
        ok, why = T.probe(t)
        if not ok:
            C.die("连不上目标 %s：%s" % (t.name, why), 255)
        known_hosts = T.known_hosts_text()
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
    if sdk.active_backend() == "builder":
        return _gdb_in_builder(t, proj, _app_args(args), port, cmds, interactive, env, known_hosts)
    script = gdb_script(t, proj, _app_args(args), port, cmds, interactive, env, known_hosts=known_hosts)
    if t.kind == "ssh":
        C.warn("SDK 容器经 docker 默认网络连接 %s；连不上时检查容器能否访问该地址" % t.host)
    cp = sdk.run_in_sdk(script, workdir=Path(proj["root"]), network=True, keys=True,
                        interactive=interactive, check=False)
    return cp.returncode


def builder_view(t: T.Target) -> T.Target:
    """从 Builder VM 里（QEMU 用户网络）怎么连目标：原生模拟器（宿主回环口上的端口转发，容器里经 host.docker.internal）
    → 10.0.2.2:<同一个端口>；ssh 目标照原地址（虚拟机能出网，127.0.0.1 也换成 10.0.2.2）；Docker 里的模拟器（只在
    Docker 网络 psl-net 里可达）连不到。"""
    from psl import builder as BV
    if t.kind == "emu" and t.container_host not in (None, DOCKER_HOST_ALIAS):
        C.die("目标 %s 是 Docker 里的模拟器（只在 Docker 网络里可达）：Builder VM 里的 gdb 连不到它；用原生实例（psl emu start），"
              "或 PSL_BUILD_BACKEND=docker" % t.name)
    return dataclasses.replace(t, container_host=BV.vm_host(t.host), container_port=t.port)


def _gdb_in_builder(t: T.Target, proj: dict, app_args, port: int, cmds, interactive: bool, env, known_hosts: str) -> int:
    """psl gdb 的 Builder VM 路径（M5.8）：同一个 gdb_script，在 SDK 根上的一次性 chroot 里跑；ssh 经 10.0.2.2 连原生实例
    （宿主上的端口转发），-L 把目标上 gdbserver 的端口转到 chroot 的回环口。项目目录只读挂在 /work，开发密钥拷进 /psl/keys。"""
    from psl import builder as BV
    script = gdb_script(builder_view(t), proj, app_args, port, cmds, interactive, env, known_hosts=known_hosts)
    with BV.vm_session():
        cp = BV.sdk_run(script, mounts=[(Path(proj["root"]), "/work", "ro")] + BV.dev_key_mounts(), network=True,
                        workdir="/work", name="gdb", tty=interactive and sys.stdin.isatty() and sys.stdout.isatty())
    return cp.returncode


def _with_backend(fn):
    """run / gdb / strace / deploy：构建（--build）和 gdb 按 PSL_BUILD_BACKEND 选后端（默认 Builder VM，M5.8）。"""
    @functools.wraps(fn)
    def wrapped(args):
        from psl import sdk
        with sdk.use_backend(None):
            return fn(args)
    return wrapped


# ---------------------------------------------------------------- strace / trace
def strace_remote_out(proj: dict) -> str:
    """目标上 strace -o 的文件：每次一个新名字（不会把上一次的输出当成这一次的）。"""
    return "/tmp/psl-strace-%s-%d-%d.txt" % (proj["name"], os.getpid(), int(time.time() * 1000))


def cmd_strace(args) -> int:
    env = parse_env(args.env)
    t = T.get(args.target)
    proj = prepare(args, t)
    remote_out = strace_remote_out(proj)
    flags = "-f -tt" + (" -c" if args.summary else "")
    if args.filter:
        flags += " -e trace=" + shlex.quote(args.filter)
    wrapper = "strace %s -o %s" % (flags, shlex.quote(remote_out))
    remote = "rm -f %s; %s" % (shlex.quote(remote_out), remote_run_cmd(proj, _app_args(args), env, wrapper=wrapper))
    rc = C.run(t.ssh_cmd(remote), check=False).returncode
    out = Path(args.output) if args.output else Path(proj["root"]) / "build-psl" / ("strace-%s.txt" % time.strftime("%Y%m%d-%H%M%S"))
    if not fetch_and_remove(t, remote_out, out):
        # strace 没有打开 -o 就退出了（例如 --filter 写错），或者应用目录不在（cd 失败，127）
        C.error("strace 没有产生输出（退出码 %d）" % rc)
        return rc if rc else 1
    lines = out.read_text(errors="replace").splitlines()
    print("\n".join(lines[-(40 if args.summary else 15):]))
    C.info("strace 输出（%d 行）：%s；应用退出码 %d" % (len(lines), out, rc))
    return rc


def trace_probe_script(tracing: str = "/sys/kernel/tracing") -> str:
    """psl trace record 之前在目标上检查：退出码 TRACE_NO_TRACEFS = 内核没有 tracefs（挂载也不行），
    4 = 没有 trace-cmd，0 = 可以录制。"""
    d = shlex.quote(tracing)
    return ("[ -d %s/events ] || sudo mount -t tracefs nodev %s 2>/dev/null; "
            "[ -d %s/events ] || exit %d; command -v trace-cmd >/dev/null 2>&1 || exit 4; exit 0"
            % (d, d, d, TRACE_NO_TRACEFS))


def cmd_trace(args) -> int:
    t = T.get(args.target)
    cp = t.ssh(trace_probe_script(), check=False, capture=True)
    if cp.returncode == 255:
        err = [l for l in (cp.stderr or "").splitlines() if l.strip()]
        C.die("连不上目标 %s（ssh 退出码 255）：%s" % (t.name, "\n".join(err[-3:]) or "ssh 没有输出"), 255)
    if cp.returncode == TRACE_NO_TRACEFS:
        print("目标 %s 不能录制 ftrace：内核没有 tracefs（QEMU 测试内核没开 CONFIG_FTRACE；原厂 GKI 有，真机上可用）。"
              % t.name, file=sys.stderr)
        return TRACE_NO_TRACEFS
    if cp.returncode == 4:
        print("目标 %s 上没有 trace-cmd：psl pkg install -t %s trace-cmd" % (t.name, t.name), file=sys.stderr)
        return TRACE_NO_TRACE_CMD
    if cp.returncode != 0:
        C.die("在目标 %s 上检查 ftrace 失败（退出码 %d）：%s" % (t.name, cp.returncode, (cp.stderr or "").strip()[-500:]),
              cp.returncode)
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
    p.set_defaults(func=_with_backend(cmd_deploy))

    p = sub.add_parser("run", help="（默认先 build + deploy）在目标上运行项目，退出码原样返回")
    _common_app_args(p)
    p.add_argument("--timeout", type=float, metavar="秒",
                   help="限时：到时在目标上结束应用（先 SIGTERM，%d 秒后 SIGKILL），退出码 124" % TIMEOUT_KILL_AFTER)
    p.add_argument("--tty", action="store_true", default=None, help="分配终端（默认：本地是终端时才分配）")
    p.set_defaults(func=_with_backend(cmd_run))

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
    p.set_defaults(func=_with_backend(cmd_gdb))

    p = sub.add_parser("strace", help="在目标上用 strace 运行项目并取回输出")
    _common_app_args(p)
    p.add_argument("--summary", action="store_true", help="strace -c 统计")
    p.add_argument("--filter", help="strace -e trace=…")
    p.add_argument("-o", "--output", help="本地输出文件（默认 build-psl/strace-时间.txt）")
    p.set_defaults(func=_with_backend(cmd_strace))

    p = sub.add_parser("trace", help="trace-cmd 录制（需要内核 ftrace）")
    sp = p.add_subparsers(dest="trace_cmd", metavar="<子命令>")
    q = sp.add_parser("record", help="录制并取回 trace.dat")
    T.add_target_arg(q)
    q.add_argument("-e", "--events", help="逗号分隔的事件（默认 sched:sched_switch）")
    q.add_argument("-d", "--duration", type=int, default=5)
    q.add_argument("-o", "--output")
    q.set_defaults(func=cmd_trace)
    p.set_defaults(func=lambda a, _p=p: (_p.print_help(), 2)[1])     # _p=p：定义时绑定（见 target.register）
