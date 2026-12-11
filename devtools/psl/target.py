"""目标（target）：deploy/run/logs/gdb/devkit 等命令的操作对象。

- kind=emu：`psl emu start` 自动登记为 `emu:<实例名>`。宿主经 127.0.0.1:<端口> 连；同一 docker 网络
  （common.NETWORK）里的容器经 `psl-emu-<实例名>:<端口>` 连（Docker Desktop 的容器连不到宿主回环口）。
- kind=ssh：任意能 SSH 的 aarch64 PSL 系统（将来的真机：USB NCM 172.16.42.1 或 pico-swan.local）。
  psl 对任何目标都只做 SSH 层面的操作，永远不刷写。

注册表：out/targets.json  {"default": "...", "targets": {名字: {...}}}
"""
from __future__ import annotations

import os
import shlex
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from psl import common as C

REGISTRY = C.OUT / "targets.json"
KEY_IN_CONTAINER = "/psl/keys/psl_ed25519"   # 约定：容器里开发密钥的挂载位置（目录 /psl/keys 只读）


@dataclass
class Target:
    name: str
    kind: str                      # "emu" | "ssh"
    host: str
    port: int = 22
    user: str = "psl"
    container_host: Optional[str] = None
    container_port: Optional[int] = None
    emu: Optional[str] = None      # kind=emu 时的模拟器实例名
    note: str = ""
    extra: Dict[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------ SSH
    def _host_key_opts(self, in_container: bool = False) -> List[str]:
        if self.kind == "emu":
            # 模拟器每次 reset 都会重新生成主机密钥
            return ["-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null"]
        kh = "/tmp/psl_known_hosts" if in_container else str(C.OUT / "known_hosts")
        return ["-o", "StrictHostKeyChecking=accept-new", "-o", "UserKnownHostsFile=" + kh]

    def ssh_opts(self, key: Optional[str] = None, in_container: bool = False) -> List[str]:
        if key is None:
            key = str(C.ensure_dev_key()[0])
        port = self.container_port if (in_container and self.container_port) else self.port
        return ["-i", key, "-p", str(port), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
                "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
                "-o", "LogLevel=ERROR"] + self._host_key_opts(in_container)

    def dest(self, in_container: bool = False) -> str:
        host = self.container_host if (in_container and self.container_host) else self.host
        return "%s@%s" % (self.user, host)

    def ssh_cmd(self, remote: Optional[str] = None, *, tty: bool = False,
                extra: Sequence[str] = ()) -> List[str]:
        # extra 放在默认选项前面：ssh 对同一个 -o 选项取第一次出现的值，这样调用者能覆盖默认值（如 ConnectTimeout）
        cmd = ["ssh"] + list(extra) + self.ssh_opts()
        if tty:
            cmd.append("-t")
        cmd.append(self.dest())
        if remote is not None:
            cmd.append(remote)
        return cmd

    def ssh(self, remote: str, *, check: bool = True, capture: bool = False, input=None,
            timeout: Optional[float] = None, tty: bool = False, extra: Sequence[str] = (),
            text: bool = True, stdin=None, stdout=None):
        """在目标上执行一条 shell 命令（字符串，由远端的登录 shell 解释）。"""
        return C.run(self.ssh_cmd(remote, tty=tty, extra=extra), check=check, capture=capture,
                     input=input, timeout=timeout, text=text, stdin=stdin, stdout=stdout)

    def container_ssh_opts(self) -> List[str]:
        """给 SDK 容器里的 ssh 用（密钥挂在 KEY_IN_CONTAINER，容器需加入 common.NETWORK）。"""
        return self.ssh_opts(key=KEY_IN_CONTAINER, in_container=True)

    def reachable(self, timeout: float = 15) -> bool:
        """能否登录并执行 true。超时/连不上都返回 False（不抛异常）。"""
        try:
            cp = C.run(self.ssh_cmd("true", extra=["-o", "ConnectTimeout=%d" % max(3, int(timeout))]),
                       check=False, capture=True, timeout=timeout + 10)
        except C.PslError:
            return False
        return cp.returncode == 0

    def endpoint(self) -> str:
        s = "%s@%s:%d" % (self.user, self.host, self.port)
        if self.container_host:
            s += "（容器内 %s:%d）" % (self.container_host, self.container_port or self.port)
        return s


# ---------------------------------------------------------------- 注册表
def _load() -> dict:
    data = C.load_json(REGISTRY, None) or {}
    data.setdefault("default", None)
    data.setdefault("targets", {})
    return data


def _save(data: dict) -> None:
    C.save_json(REGISTRY, data)


def all_targets() -> Dict[str, Target]:
    data = _load()
    out = {}
    for name, d in data["targets"].items():
        d = dict(d)
        d["name"] = name
        out[name] = Target(**d)
    return out


def default_name() -> Optional[str]:
    return os.environ.get("PSL_TARGET") or _load().get("default")


def get(name: Optional[str] = None) -> Target:
    """按名字取目标；不给名字时用 PSL_TARGET 或默认目标。"""
    name = name or default_name()
    targets = all_targets()
    if not name:
        if len(targets) == 1:
            return next(iter(targets.values()))
        C.die("没有选定目标：先运行 `psl emu start`（自动登记 emu:default），或 `psl target add`")
    if name not in targets and not name.startswith("emu:") and ("emu:" + name) in targets:
        name = "emu:" + name
    if name not in targets:
        C.die("没有名为 %s 的目标（psl target list 查看）" % name)
    return targets[name]


def put(t: Target, make_default: bool = False) -> None:
    data = _load()
    d = asdict(t)
    d.pop("name")
    data["targets"][t.name] = d
    if make_default or not data.get("default") or data["default"] not in data["targets"]:
        data["default"] = t.name
    _save(data)


def remove(name: str) -> None:
    data = _load()
    if name not in data["targets"]:
        C.die("没有名为 %s 的目标" % name)
    del data["targets"][name]
    if data.get("default") == name:
        data["default"] = next(iter(data["targets"]), None)
    _save(data)


def register_emu(instance: str, host_port: int, container_port: Optional[int] = None,
                 note: str = "") -> Target:
    """由 psl emu start 调用：登记/更新 emu:<实例名>。"""
    t = Target(name="emu:" + instance, kind="emu", host="127.0.0.1", port=int(host_port),
               user="psl", container_host="psl-emu-" + instance,
               container_port=int(container_port or host_port), emu=instance, note=note)
    put(t)
    return t


def add_target_arg(p) -> None:
    p.add_argument("-t", "--target", metavar="名字", help="目标（默认：PSL_TARGET 或 psl target default 设置的目标）")


# ---------------------------------------------------------------- 命令
def cmd_list(args) -> int:
    data = _load()
    targets = all_targets()
    if not targets:
        print("（没有目标；psl emu start 会自动登记 emu:default）")
        return 0
    dflt = default_name()
    for name, t in sorted(targets.items()):
        mark = "*" if name == dflt else " "
        line = "%s %-16s %-4s %s" % (mark, name, t.kind, t.endpoint())
        if args.check:
            line += "  " + ("可达" if t.reachable(timeout=8) else "不可达")
        if t.note:
            line += "  # " + t.note
        print(line)
    return 0


def cmd_add(args) -> int:
    if args.name.startswith("emu:"):
        C.die("emu: 前缀留给模拟器（psl emu start 自动登记）")
    t = Target(name=args.name, kind="ssh", host=args.host, port=args.port, user=args.user,
               note=args.note or "")
    put(t, make_default=args.default)
    C.info("已登记目标 %s → %s" % (t.name, t.endpoint()))
    C.warn("ssh 类目标（真机）尚未经过验证；psl 只通过 SSH 部署/调试，永远不会刷写或解锁设备")
    return 0


def cmd_remove(args) -> int:
    remove(args.name)
    C.info("已删除目标 %s" % args.name)
    return 0


def cmd_default(args) -> int:
    get(args.name)
    data = _load()
    data["default"] = args.name if args.name in data["targets"] else "emu:" + args.name
    _save(data)
    C.info("默认目标：%s" % data["default"])
    return 0


def cmd_shell(args) -> int:
    t = get(args.target)
    remote = " ".join(args.cmd) if args.cmd else None
    if remote is None:
        cp = C.run(t.ssh_cmd(None, tty=True), check=False)
    else:
        cp = C.run(t.ssh_cmd(remote, tty=args.tty), check=False)
    return cp.returncode


def register(sub) -> None:
    p = sub.add_parser("target", help="目标管理（模拟器/真机）")
    sp = p.add_subparsers(dest="target_cmd", metavar="<子命令>")
    q = sp.add_parser("list", help="列出目标（* 为默认）")
    q.add_argument("--check", action="store_true", help="顺便检查 SSH 是否可达")
    q.set_defaults(func=cmd_list)
    q = sp.add_parser("add", help="登记一个 SSH 目标（将来的真机）")
    q.add_argument("name")
    q.add_argument("--host", required=True)
    q.add_argument("--port", type=int, default=22)
    q.add_argument("--user", default="psl")
    q.add_argument("--note")
    q.add_argument("--default", action="store_true", help="设为默认目标")
    q.set_defaults(func=cmd_add)
    q = sp.add_parser("remove", help="删除目标登记")
    q.add_argument("name")
    q.set_defaults(func=cmd_remove)
    q = sp.add_parser("default", help="设置默认目标")
    q.add_argument("name")
    q.set_defaults(func=cmd_default)
    p.set_defaults(func=lambda a: (p.print_help(), 2)[1])

    p = sub.add_parser("shell", help="SSH 到目标（不给命令时开交互 shell）")
    add_target_arg(p)
    p.add_argument("--tty", action="store_true", help="执行命令时也分配终端")
    p.add_argument("cmd", nargs="*", help="要执行的命令（写在 -- 之后）")
    p.set_defaults(func=cmd_shell)
