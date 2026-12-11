"""目标（target）：deploy/run/logs/gdb/devkit 等命令的操作对象。

- kind=emu：`psl emu start` 自动登记为 `emu:<实例名>`。宿主经 127.0.0.1:<端口> 连；同一 docker 网络
  （common.NETWORK）里的容器经 `psl-emu-<实例名>:<端口>` 连（Docker Desktop 的容器连不到宿主回环口）。
- kind=ssh：任意能 SSH 的 aarch64 PSL 系统（将来的真机：USB NCM 172.16.42.1 或 pico-swan.local）。
  psl 对任何目标都只做 SSH 层面的操作，永远不刷写。

注册表：out/targets.json  {"default": "...", "targets": {名字: {...}}}
默认目标只由用户（psl target default / add --default）或“还没有有效默认目标时的第一次登记”设定，绝不悄悄
换到另一台机器：默认目标指向的名字不在登记里时，不给 -t 的命令报错（模拟器 --fresh/启动失败时注销后，
重新登记同名目标即恢复）。
"""
from __future__ import annotations

import os
import re
import shlex
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from psl import common as C

REGISTRY = C.OUT / "targets.json"
KNOWN_HOSTS = C.OUT / "known_hosts"          # ssh 类目标的主机密钥（宿主上，accept-new）
KNOWN_HOSTS_IN_CONTAINER = "/tmp/psl_known_hosts"   # SDK 容器里（psl gdb 先把 KNOWN_HOSTS 的内容写进去）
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
        # 容器里的文件由调用方先用宿主 KNOWN_HOSTS 的内容填好（psl gdb）：记录过的主机照样校验，没记录过的才 accept-new
        kh = KNOWN_HOSTS_IN_CONTAINER if in_container else str(KNOWN_HOSTS)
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
        """能否登录并执行 true。超时/连不上都返回 False（不抛异常）。原因见 probe()。"""
        return probe(self, timeout)[0]

    def endpoint(self) -> str:
        s = "%s@%s:%d" % (self.user, self.host, self.port)
        if self.container_host:
            s += "（容器内 %s:%d）" % (self.container_host, self.container_port or self.port)
        return s


# ---------------------------------------------------------------- 可达性与主机密钥
def known_host_names(t: Target) -> List[str]:
    """known_hosts 里可能记着这个目标的名字：主机名（端口 22 时 ssh 用它），端口不是 22 时再加 [主机]:端口
    （ssh 实际用的是这个）。最后一个就是 ssh 现在用的；多删一条无害，下次连接时 accept-new 会重新记下。"""
    names = [t.host]
    if int(t.port) != 22:
        names.append("[%s]:%d" % (t.host, int(t.port)))
    return names


def ssh_error_reason(t: Target, stderr: Optional[str], rc: int) -> str:
    """ssh 失败的简短原因：错误输出的最后一行（主机密钥变了时给出处理办法）。"""
    text = stderr or ""
    if "REMOTE HOST IDENTIFICATION HAS CHANGED" in text:
        return ("主机密钥变了（设备重刷过？）：确认是同一台设备后 psl target remove %s 再 add，或 ssh-keygen -R %s -f %s"
                % (t.name, shlex.quote(known_host_names(t)[-1]), KNOWN_HOSTS))
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return lines[-1][:300] if lines else "ssh 退出码 %d" % rc


def probe(t: Target, timeout: float = 15) -> Tuple[bool, str]:
    """能否登录并执行 true。返回 (可达, 不可达时的简短原因)；可达时原因为 ""。不抛异常。"""
    try:
        cp = C.run(t.ssh_cmd("true", extra=["-o", "ConnectTimeout=%d" % max(3, int(timeout))]),
                   check=False, capture=True, timeout=timeout + 10)
    except C.PslError as e:
        if e.code == 124:
            return False, "超时（%d 秒）" % int(timeout + 10)
        return False, str(e).splitlines()[0][:300]
    if cp.returncode == 0:
        return True, ""
    return False, ssh_error_reason(t, cp.stderr, cp.returncode)


def forget_host_keys(t: Target, keep=()) -> List[str]:
    """从 KNOWN_HOSTS 删掉 ssh 目标的主机密钥（ssh-keygen -R；重刷过的设备会换主机密钥）。下次连接时 accept-new
    重新记下。keep 里的名字（别的已登记目标也在用）不删。返回确实删掉了记录的名字。失败只警告。"""
    if t.kind != "ssh" or not KNOWN_HOSTS.is_file():
        return []
    removed = []
    for name in known_host_names(t):
        if name in keep:
            continue
        try:
            cp = C.run(["ssh-keygen", "-R", name, "-f", str(KNOWN_HOSTS)], check=False, capture=True)
        except C.PslError as e:
            C.warn("没能从 %s 删除 %s 的主机密钥：%s" % (KNOWN_HOSTS, name, e))
            break
        if cp.returncode != 0:
            C.warn("ssh-keygen -R %s 失败（退出码 %d）：%s" % (name, cp.returncode, (cp.stderr or "").strip()[-300:]))
        elif re.search(r"found: line", (cp.stdout or "") + (cp.stderr or "")):
            removed.append(name)
    if removed:
        C.info("已从 %s 删除 %s 的主机密钥" % (KNOWN_HOSTS, ", ".join(removed)))
    return removed


def known_hosts_text() -> str:
    """KNOWN_HOSTS 的有效行（只有公钥），给 SDK 容器里的 ssh 用；没有时返回 ""。"""
    try:
        raw = KNOWN_HOSTS.read_text(errors="replace")
    except OSError:
        return ""
    # 有效行至少三段（主机 类型 公钥）；注释、空行和别的东西都不要（也就不会和调用方的 heredoc 结束符撞上）
    keep = [l.strip() for l in raw.splitlines() if not l.lstrip().startswith("#") and len(l.split()) >= 3]
    return "\n".join(keep)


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


def registry_default() -> Optional[str]:
    """登记里的默认目标（不看 PSL_TARGET；可能是 None 或已不在登记里的名字）。"""
    return _load().get("default")


def restore_default(name: Optional[str]) -> None:
    """把登记里的默认目标原样设回 name（None 或已不在登记里的名字也照写）。psl selftest 用它撤销自测实例登记时
    对默认目标的改动：自测从来不该改变用户的默认目标。"""
    data = _load()
    if data.get("default") != name:
        data["default"] = name
        _save(data)


def _resolve(name: str, targets: Dict[str, Target]) -> Optional[str]:
    """登记里的名字（可以省略 emu: 前缀）；没有时 None。"""
    if name in targets:
        return name
    if not name.startswith("emu:") and ("emu:" + name) in targets:
        return "emu:" + name
    return None


def _how_to_register(name: str) -> str:
    if name.startswith("emu:"):
        inst = name[len("emu:"):]
        return "psl emu start%s" % ("" if inst == "default" else " --name " + shlex.quote(inst))
    return "psl target add %s --host …" % shlex.quote(name)


def get(name: Optional[str] = None) -> Target:
    """按名字取目标；不给名字时用 PSL_TARGET 或默认目标。

    不悄悄换机器：默认目标指向的名字不在登记里（模拟器 --fresh/启动失败时注销了），或者没有默认目标
    （psl target remove / psl emu reset 删掉了默认目标）时报错，告诉用户怎么办。"""
    targets = all_targets()
    src = ""
    if not name:
        name, src = os.environ.get("PSL_TARGET"), "env"
    if not name:
        name, src = _load().get("default"), "default"
    if not name:
        if not targets:
            C.die("没有选定目标：先运行 `psl emu start`（自动登记 emu:default），或 `psl target add`")
        C.die("没有默认目标：用 -t 指定，或 psl target default <名字>（现有：%s）" % ", ".join(sorted(targets)))
    real = _resolve(name, targets)
    if real is None:
        if src == "default":
            C.die("默认目标 %s 已不在登记里（不会自动换到别的目标）：%s 重新登记它，或 psl target default <名字> 换一个"
                  "（现有：%s）" % (name, _how_to_register(name), ", ".join(sorted(targets)) or "无"))
        C.die("没有名为 %s 的目标（%spsl target list 查看）" % (name, "来自环境变量 PSL_TARGET；" if src == "env" else ""))
    return targets[real]


def put(t: Target, make_default: bool = False) -> None:
    """登记/更新目标。它成为默认目标的条件：make_default，或者还没有有效的默认目标（没有默认目标，或默认目标
    指向的名字不在登记里）。默认目标正指向这个名字时（--fresh 注销后重新登记）就此恢复有效。"""
    data = _load()
    d = asdict(t)
    d.pop("name")
    data["targets"][t.name] = d
    old = data.get("default")
    if make_default or not old or old not in data["targets"]:
        data["default"] = t.name
        if old and old != t.name and not make_default:
            C.info("原来的默认目标 %s 已不在登记里，默认目标改为 %s" % (old, t.name))
    _save(data)


def remove(name: str, keep_default: bool = False) -> None:
    """删除登记。它是默认目标时：
    - keep_default=True（模拟器 --fresh、启动失败时注销）：默认目标继续指向这个名字，重新登记时自动恢复；
      在那之前不给 -t 的命令报错，不会落到别的机器上；
    - keep_default=False（psl target remove、psl emu reset）：清空默认目标，提示用 psl target default 选一个。"""
    data = _load()
    if name not in data["targets"]:
        C.die("没有名为 %s 的目标" % name)
    del data["targets"][name]
    cleared = data.get("default") == name and not keep_default
    if cleared:
        data["default"] = None
    _save(data)
    if cleared:
        rest = sorted(data["targets"])
        C.info("删除的 %s 是默认目标：现在没有默认目标%s" % (
            name, "，psl target default <名字> 选一个（现有：%s）" % ", ".join(rest) if rest else ""))


def register_emu(instance: str, host_port: int, container_port: Optional[int] = None,
                 note: str = "") -> Target:
    """由 psl emu start 调用：登记/更新 emu:<实例名>（默认目标的规则见 put）。"""
    t = Target(name="emu:" + instance, kind="emu", host="127.0.0.1", port=int(host_port),
               user="psl", container_host="psl-emu-" + instance,
               container_port=int(container_port or host_port), emu=instance, note=note)
    put(t)
    return t


def add_target_arg(p) -> None:
    p.add_argument("-t", "--target", metavar="名字", help="目标（默认：PSL_TARGET 或 psl target default 设置的目标）")


# ---------------------------------------------------------------- 命令
def cmd_list(args) -> int:
    targets = all_targets()
    if not targets:
        print("（没有目标；psl emu start 会自动登记 emu:default）")
        return 0
    dflt = default_name()
    real = _resolve(dflt, targets) if dflt else None
    for name, t in sorted(targets.items()):
        mark = "*" if name == real else " "
        line = "%s %-16s %-4s %s" % (mark, name, t.kind, t.endpoint())
        if args.check:
            ok, why = probe(t, timeout=8)
            line += "  " + ("可达" if ok else "不可达（%s）" % why)
        if t.note:
            line += "  # " + t.note
        print(line)
    if not dflt:
        C.info("没有默认目标：不给 -t 的命令会报错；psl target default <名字> 选一个")
    elif real is None and os.environ.get("PSL_TARGET"):
        C.warn("环境变量 PSL_TARGET=%s 不在登记里" % dflt)
    elif real is None:
        C.warn("默认目标 %s 不在登记里：%s 重新登记它，或 psl target default <名字> 换一个"
               % (dflt, _how_to_register(dflt)))
    return 0


def cmd_add(args) -> int:
    if args.name.startswith("emu:"):
        C.die("emu: 前缀留给模拟器（psl emu start 自动登记）")
    t = Target(name=args.name, kind="ssh", host=args.host, port=args.port, user=args.user,
               note=args.note or "")
    put(t, make_default=args.default)
    C.info("已登记目标 %s → %s" % (t.name, t.endpoint()))
    _, pub = C.ensure_dev_key()
    if t.user == "psl":           # stageA 的镜像构建只把 authorized_keys.local 装给默认用户 psl
        where = "构建镜像前复制到 %s；或追加到设备上的 ~/.ssh/authorized_keys" % (C.STAGEA / "rootfs" / "authorized_keys.local")
    else:
        where = "追加到设备上 %s 的 ~/.ssh/authorized_keys" % t.user
    C.info("psl 只用开发密钥登录：设备上的 %s 用户要信任公钥 %s（%s）" % (t.user, pub, where))
    C.warn("ssh 类目标（真机）尚未经过验证；psl 只通过 SSH 部署/调试，永远不会刷写或解锁设备")
    return 0


def cmd_remove(args) -> int:
    t = all_targets().get(args.name)
    remove(args.name)
    C.info("已删除目标 %s" % args.name)
    if t is not None and t.kind == "ssh":
        # 重新 add 一台重刷过的设备时不会撞上旧的主机密钥；别的已登记目标还在用的名字不删
        keep = set()
        for o in all_targets().values():
            if o.kind == "ssh":
                keep.update(known_host_names(o))
        forget_host_keys(t, keep=keep)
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
    q = sp.add_parser("remove", help="删除目标登记（ssh 目标顺带删掉 out/known_hosts 里它的主机密钥）")
    q.add_argument("name")
    q.set_defaults(func=cmd_remove)
    q = sp.add_parser("default", help="设置默认目标")
    q.add_argument("name")
    q.set_defaults(func=cmd_default)
    # _p=p：默认参数在定义时绑定；直接引用 p 会在调用时拿到后面重新赋值的解析器（psl target 打印 psl shell 的用法）
    p.set_defaults(func=lambda a, _p=p: (_p.print_help(), 2)[1])

    p = sub.add_parser("shell", help="SSH 到目标（不给命令时开交互 shell）")
    add_target_arg(p)
    p.add_argument("--tty", action="store_true", help="执行命令时也分配终端")
    p.add_argument("cmd", nargs="*", help="要执行的命令（写在 -- 之后）")
    p.set_defaults(func=cmd_shell)
