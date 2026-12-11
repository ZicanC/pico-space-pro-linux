"""开发层：psl devkit install/status，以及 psl pkg install 的实现（pkg.py 挂解析器）。

开发层 = pacman 包，不进基础镜像（参照 SteamOS 镜像里带的 gdb/strace/perf，但 PSL 让它可装可卸）：
- 任何目标：psl-devkit（gdb/gdbserver、strace、OpenXR loader、psl-app-run、psl-devkit-info）
- 模拟器（profile emu）：再加当前模拟器后端描述文件里的 guest_packages，然后启动（开机自启由包负责）描述文件里
  列出的 guest_units（系统单元）和 guest_user_units（用户 psl 的用户单元），等它们进入 active；有单元不存在或
  起不来时 psl devkit install 失败（退出码非 0）。具体是哪些包/单元由后端决定
  （例如 local/emu/backends/copro-sim.json：psl-emu-guest + psl-emu-copro，copro-sim 服务 + monado.socket），
  这里的代码不认识任何具体后端。
包来自锁定快照 + psl-local，经 SSH 反向隧道（repo.py），模拟器和真机同一条路径。
"""
from __future__ import annotations

import shlex
from typing import Dict, List

from psl import common as C
from psl import repo
from psl import target as T

BASE_PACKAGES = ["psl-devkit"]
EMU_ONLY_PREFIX = "psl-emu-"          # 只能装进模拟器的包（psl-emu-guest、psl-emu-copro …）
STATUS_OFFICIAL = ["gdb", "strace", "openxr", "vulkan-icd-loader", "vulkan-swrast"]


def _q(items: List[str]) -> str:
    return " ".join(shlex.quote(i) for i in items)


def emu_post_script(units: List[str], user_units: List[str], wait: int = 60) -> str:
    """装完包以后：重新加载单元，把后端要求的单元启动起来（开机自启由包负责），等它们进入 active。

    只 start 不 enable：开机自启由包自己负责（psl-emu-guest / psl-emu-copro 的安装脚本只在模拟器里
    enable，并记下来，卸载时撤销）。这里若再 `systemctl --user enable`，会在 ~/.config 里留下卸包也删不掉的
    链接。没被包设为开机自启的单元（系统单元、用户单元都一样）给出提示，只启动这一次。用户单元需要 psl 的
    用户管理器：包没设 linger 时这里补一次（只在后端要求了用户单元时）。

    只等存在且启动成功的单元（最多 wait 秒）。要求的单元不存在、启动失败或等完仍不是 active 时，列出这些单元和
    `systemctl --failed`，退出码 1（cmd_install 据此失败）。
    """
    return r"""
set -e
sudo systemctl daemon-reload
missing=() startfail=() want=() want_user=()
for u in %(units)s; do
  if ! systemctl cat "$u" >/dev/null 2>&1; then echo "（没有单元 $u）" >&2; missing+=("$u"); continue; fi
  systemctl is-enabled -q "$u" 2>/dev/null || echo "（注意：$u 没有被包设为开机自启，只启动这一次）" >&2
  if sudo systemctl start "$u"; then want+=("$u"); else startfail+=("$u"); fi
done
if [ %(n_user)d -gt 0 ]; then
  [ -e "/var/lib/systemd/linger/$(id -un)" ] || sudo loginctl enable-linger "$(id -un)"
  uid=$(id -u)
  export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$uid}
  for i in $(seq 1 %(wait)d); do [ -S "$XDG_RUNTIME_DIR/bus" ] && break; sleep 1; done
  systemctl --user daemon-reload
fi
for u in %(user_units)s; do
  if ! systemctl --user cat "$u" >/dev/null 2>&1; then echo "（没有用户单元 $u）" >&2; missing+=("$u（用户单元）"); continue; fi
  systemctl --user is-enabled -q "$u" 2>/dev/null || echo "（注意：用户单元 $u 没有被包设为开机自启，只启动这一次）" >&2
  if systemctl --user start "$u"; then want_user+=("$u"); else startfail+=("$u（用户单元）"); fi
done
# 等单元真正起来（copro-sim 之类的服务启动需要几秒；TCG 下更慢）。不存在、启动失败的单元不等
inactive=()
for i in $(seq 0 %(wait)d); do                  # 第 0 次立刻查，之后每秒一次；最后一次查完不再睡
  inactive=()
  for u in "${want[@]}"; do systemctl is-active -q "$u" || inactive+=("$u"); done
  for u in "${want_user[@]}"; do systemctl --user is-active -q "$u" || inactive+=("$u（用户单元）"); done
  [ ${#inactive[@]} -eq 0 ] && break
  if [ "$i" -lt %(wait)d ]; then sleep 1; fi
done
if [ $((${#missing[@]} + ${#startfail[@]} + ${#inactive[@]})) -gt 0 ]; then
  [ ${#missing[@]} -eq 0 ] || echo "后端要求的单元不存在（提供它的包没装上？）：${missing[*]}" >&2
  [ ${#startfail[@]} -eq 0 ] || echo "后端要求的单元启动失败：${startfail[*]}" >&2
  [ ${#inactive[@]} -eq 0 ] || echo "后端要求的单元等了 %(wait)d 秒仍不是 active：${inactive[*]}" >&2
  echo "== systemctl --failed" >&2
  systemctl --no-pager --failed >&2 || true
  if [ %(n_user)d -gt 0 ]; then systemctl --user --no-pager --failed >&2 || true; fi
  exit 1
fi
""" % {"units": _q(units), "user_units": _q(user_units), "n_user": len(user_units), "wait": max(1, int(wait))}


def status_script(packages: List[str], units: List[str], user_units: List[str]) -> str:
    """固定格式（selftest 按行解析）：`  unit <名>: <状态>`、`  user-unit <名>: <状态>`。"""
    return r"""
# 镜像的 pacman.conf 里有目标上从不同步的仓库（ALARM 默认的 [aur]）：pacman -Q 对每个都警告，过滤掉
echo "== 包"; pacman -Q %(pkgs)s 2>&1 | grep -v "^warning: database file for '[^']*' does not exist" | sed 's/^/  /'
echo "== 模拟器标记"; if [ -e /etc/psl/emulator ]; then sed 's/^/  /' /etc/psl/emulator; else echo "  （不是模拟器）"; fi
if [ -e /run/psl-emu-guest/monado.env ]; then echo "  Monado 环境：$(readlink -f /run/psl-emu-guest/monado.env)"; fi
echo "== 单元"
for u in %(units)s; do printf '  unit %%s: %%s\n' "$u" "$(systemctl is-active "$u" 2>/dev/null)"; done
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
for u in %(user_units)s; do printf '  user-unit %%s: %%s\n' "$u" "$(systemctl --user is-active "$u" 2>/dev/null)"; done
printf '  linger: %%s\n' "$(ls /var/lib/systemd/linger 2>/dev/null | tr '\n' ' ')"
if command -v psl-devkit-info >/dev/null; then echo "== psl-devkit-info"; psl-devkit-info 2>&1 | sed 's/^/  /'; fi
true
""" % {"pkgs": _q(packages), "units": _q(units), "user_units": _q(user_units)}


def recipe_names() -> List[str]:
    """devtools 自带的包配方（pkgs/*、local/pkgs/*）：这些包只能来自 psl-local。"""
    out = []
    for d in (C.DEVTOOLS / "pkgs", C.DEVTOOLS / "local" / "pkgs"):
        if d.is_dir():
            out += [p.name for p in d.iterdir() if (p / "PKGBUILD").is_file()]
    return sorted(set(out))


def local_packages() -> List[str]:
    """psl-local 数据库里登记、且包文件确实在的包（以数据库为准：发布中的 .part 临时文件不算）。

    只看文件在不在（read_repo 的 file_exists），不算 sha256：校验是 psl pkg list / doctor 的事，坏文件在目标上
    还有 pacman 自己的校验。"""
    from psl import pkg
    return sorted(n for n, e in pkg.read_repo().items() if e.get("file_exists"))


def backend_of(t: T.Target) -> Dict:
    if t.kind != "emu" or not t.emu:
        return {}
    from psl import emu
    try:
        return emu.current_backend(t.emu) or {}
    except C.PslError:
        return {}


def packages_for(t: T.Target, profile: str) -> List[str]:
    pkgs = list(BASE_PACKAGES)
    if profile == "emu":
        if t.kind != "emu" or not t.emu:
            C.die("profile emu 只能用于模拟器目标（%s 是 %s）" % (t.name, t.kind))
        be = backend_of(t)
        if not be:
            C.die("模拟器 %s 没有记录后端（先 psl emu start）" % t.emu)
        pkgs += [p for p in be.get("guest_packages") or [] if p not in pkgs]
    return pkgs


def install_packages(t: T.Target, packages: List[str], *, online: bool = True, reinstall: bool = False) -> None:
    """其它模块用：在目标上安装包（官方包来自锁定快照，本地包来自 psl-local）。"""
    emu_only = [p for p in packages if p.startswith(EMU_ONLY_PREFIX)]
    if emu_only and t.kind != "emu":
        C.die("%s 只能装进模拟器（%s 是 %s 目标）" % (", ".join(emu_only), t.name, t.kind), 2)
    have_local = set(local_packages())
    recipes = set(recipe_names())
    missing = [p for p in packages if p in recipes and p not in have_local]
    if missing:
        C.die("本地仓库 psl-local 里没有 %s：先 psl pkg build --all（见 README“构建目标包”）" % ", ".join(missing))
    repo.install(t, packages, online=online, reinstall=reinstall)


def cmd_install(args) -> int:
    t = T.get(args.target)
    profile = args.profile
    if profile == "auto":
        profile = "emu" if t.kind == "emu" else "device"
    pkgs = packages_for(t, profile) + [p for p in (args.extra or []) if p]
    C.info("在 %s 上安装开发层（profile %s）：%s" % (t.name, profile, " ".join(pkgs)))
    install_packages(t, pkgs, online=not args.offline, reinstall=args.reinstall)
    be = backend_of(t) if profile == "emu" else {}
    units = list(be.get("guest_units") or [])
    user_units = list(be.get("guest_user_units") or [])
    post_rc = 0
    if profile == "emu":
        C.info("启动后端 %s 要求的单元（开机自启由包负责）：%s"
               % (be.get("name", "?"), " ".join(units + user_units) or "（无）"))
        post_rc = t.ssh("bash -s", input=emu_post_script(units, user_units), timeout=600, check=False).returncode
    t.ssh("bash -s", input=status_script(pkgs + STATUS_OFFICIAL, units, user_units), check=False)
    if post_rc != 0:                    # 状态先打印出来，便于看是哪个单元
        C.die("后端 %s 要求的单元没有全部运行起来（退出码 %d，见上面的输出；psl logs -u <单元> 看原因）"
              % (be.get("name", "?"), post_rc), post_rc)
    return 0


def cmd_status(args) -> int:
    t = T.get(args.target)
    be = backend_of(t)
    pkgs = list(BASE_PACKAGES) + list(be.get("guest_packages") or []) + STATUS_OFFICIAL
    return t.ssh("bash -s", input=status_script(pkgs, list(be.get("guest_units") or []),
                                                 list(be.get("guest_user_units") or [])),
                 check=False).returncode


def add_pkg_install_args(p) -> None:
    T.add_target_arg(p)
    p.add_argument("packages", nargs="+", help="包名（锁定快照里的官方包，或 psl-local 里的本地包）")
    p.add_argument("--reinstall", action="store_true", help="已安装也重新安装")
    p.add_argument("--offline", action="store_true", help="缓存里没有的包不去镜像站补下载")


def cmd_pkg_install(args) -> int:
    t = T.get(args.target)
    install_packages(t, list(args.packages), online=not args.offline, reinstall=args.reinstall)
    t.ssh("pacman -Q %s 2>&1 | grep -v \"^warning: database file for '[^']*' does not exist\"" % _q(list(args.packages)),
          check=False)
    return 0


def register(sub) -> None:
    p = sub.add_parser("devkit", help="在目标上安装/查看开发层（gdb、OpenXR loader；模拟器另加后端要求的包和服务）")
    sp = p.add_subparsers(dest="devkit_cmd", metavar="<子命令>")
    q = sp.add_parser("install", help="安装开发层")
    T.add_target_arg(q)
    q.add_argument("--profile", choices=["auto", "emu", "device"], default="auto",
                   help="auto：模拟器目标用 emu（再装后端的 guest_packages），其它用 device（只装 psl-devkit）")
    q.add_argument("--extra", action="append", metavar="包", help="额外安装的包（可多次）")
    q.add_argument("--reinstall", action="store_true")
    q.add_argument("--offline", action="store_true", help="缓存里没有的包不去镜像站补下载")
    q.set_defaults(func=cmd_install)
    q = sp.add_parser("status", help="开发层的包和服务状态")
    T.add_target_arg(q)
    q.set_defaults(func=cmd_status)
    p.set_defaults(func=lambda a, _p=p: (_p.print_help(), 2)[1])
