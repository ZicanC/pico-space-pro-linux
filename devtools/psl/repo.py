"""给目标装软件的通道：宿主上的只读 HTTP 包服务 + SSH 反向隧道（DESIGN.md §4.4）。

- core / extra / alarm：**与 rootfs 相同的锁定同步数据库**（stageA/cache/rootfs-lock-db）+ 包缓存
  （devtools/cache/pkg 可写，stageA/cache/pkg 只读）。缓存里没有的包文件按锁定版本从 ALARM 镜像站补下载，
  先用数据库里的 sha256 校验再进缓存；目标上的 pacman 还会再用数据库里的 PGPSIG 验签。
- psl-local：devtools 本地构建的包（out/repo/psl-local，未签名，只在临时配置里 TrustAll）。
- 目标经 `ssh -R 127.0.0.1:<口>:127.0.0.1:<口>` 访问，pacman 用一份临时配置（/tmp/psl-pacman.conf）。
  模拟器和真机走同一条路径；目标不需要能上网，也不会和镜像站上更新的版本混装（避免“部分升级”）。
"""
from __future__ import annotations

import base64
import binascii
import http.server
import io
import os
import re
import shlex
import socketserver
import tarfile
import threading
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from psl import common as C

OFFICIAL_REPOS = ("core", "extra", "alarm")
PKG_RE = re.compile(r"^[A-Za-z0-9@._+-]+-[^-]+-[^-]+-(aarch64|any)\.pkg\.tar\.(xz|zst|gz)(\.sig)?$")
DB_PATH_ON_TARGET = "/usr/lib/psl/pacman/"     # stageA 的 rootfs 把 pacman 本地库放在这里


def mirror_template() -> str:
    """stageA/rootfs/rootfs.conf 里的 ALARM_MIRROR（例如 http://mirror.archlinuxarm.org/$arch/$repo）。"""
    conf = C.stagea_paths()["rootfs_conf"]
    try:
        for line in conf.read_text().splitlines():
            m = re.match(r"\s*ALARM_MIRROR=['\"]?([^'\"]+)['\"]?\s*$", line)
            if m:
                return m.group(1)
    except OSError:
        pass
    return "http://mirror.archlinuxarm.org/$arch/$repo"


def local_repo_dir() -> Path:
    return C.REPO_DIR / C.LOCAL_REPO


def local_repo_db() -> Optional[Path]:
    """psl-local 的数据库文件（repo-add 生成 psl-local.db.tar.gz 和指向它的 psl-local.db 软链接）。"""
    d = local_repo_dir()
    for name in (C.LOCAL_REPO + ".db.tar.gz", C.LOCAL_REPO + ".db"):
        p = d / name
        if p.exists():
            return p.resolve()
    return None


class _DbIndex:
    """锁定数据库里 文件名 → sha256、文件名 → 签名（%PGPSIG%，base64）的索引（只在需要时才解析）。"""

    def __init__(self, db: Path):
        self.db = db
        self._idx: Optional[Dict[str, str]] = None
        self._sig: Dict[str, str] = {}
        self._lock = threading.Lock()

    def sha256(self, filename: str) -> Optional[str]:
        self._load()
        return (self._idx or {}).get(filename)

    def pgpsig(self, filename: str) -> Optional[bytes]:
        """包文件的分离签名（数据库里的 %PGPSIG%，解码后就是 <包>.sig 的内容）；没有时 None。"""
        self._load()
        b64 = self._sig.get(filename)
        if not b64:
            return None
        try:
            return base64.b64decode(b64, validate=True)
        except (ValueError, binascii.Error):
            return None

    def _load(self) -> None:
        with self._lock:
            if self._idx is None:
                self._idx = {}
                with tarfile.open(self.db, "r:*") as tf:
                    for m in tf:
                        if not m.name.endswith("/desc"):
                            continue
                        f = tf.extractfile(m)
                        if f is None:
                            continue
                        fields: Dict[str, List[str]] = {}
                        key = None
                        for line in f.read().decode("utf-8", "replace").splitlines():
                            if line.startswith("%") and line.endswith("%"):
                                key = line.strip("%")
                                fields[key] = []
                            elif line and key:
                                fields[key].append(line)
                        fn = (fields.get("FILENAME") or [None])[0]
                        sha = (fields.get("SHA256SUM") or [None])[0]
                        if fn and sha:
                            self._idx[fn] = sha
                        sig = "".join(fields.get("PGPSIG") or [])
                        if fn and sig:
                            self._sig[fn] = sig


class RepoServer:
    """只读包服务。start() 返回 127.0.0.1 上的端口；stop() 关闭。stats 记录服务/补下载/缺失的文件。"""

    def __init__(self, online: bool = True, quiet: bool = True):
        p = C.stagea_paths()
        self.lock_db = p["lock_db"]
        self.caches = [C.PKG_CACHE, p["pkg_cache"]]
        self.online = online
        self.quiet = quiet
        self.mirror = mirror_template()
        self.index = {r: _DbIndex(self.lock_db / (r + ".db")) for r in OFFICIAL_REPOS}
        self.stats = {"served": [], "downloaded": [], "missing": []}
        self._dl_lock = threading.Lock()
        self.httpd = None
        self.thread = None
        C.PKG_CACHE.mkdir(parents=True, exist_ok=True)
        for r in OFFICIAL_REPOS:
            C.require(self.lock_db / (r + ".db"),
                      "锁定的同步数据库来自 stageA（rootfs/build-rootfs.sh）；没有它就不能保证和 rootfs 同一快照")

    # ------------------------------------------------------------ 路径映射
    def resolve(self, repo: str, name: str) -> Optional[Path]:
        if "/" in name or name.startswith(".") or ".." in name:
            return None
        if repo == C.LOCAL_REPO:
            p = local_repo_dir() / name
            return p.resolve() if p.exists() else None
        if repo not in OFFICIAL_REPOS:
            return None
        if name == repo + ".db":
            return self.lock_db / name
        if not PKG_RE.match(name):
            return None            # .files、.db.sig 等一律 404（SigLevel 里数据库签名是可选的）
        for d in self.caches:
            p = d / name
            if p.exists():
                return p
        if name.endswith(".sig"):
            # pacman（SigLevel = Required）总会另外请求 <包>.sig。缓存里没有时（例如干净检出、包是刚补下载的）
            # 用锁定数据库里的 %PGPSIG% 写出来：不用联网，内容就是 pacman 要用 keyring 校验的那份签名
            return self._sig_from_db(repo, name)
        if self.online:
            return self._download(repo, name)
        self.stats["missing"].append("%s/%s（缓存里没有；--offline 不补下载）" % (repo, name))
        return None

    def _sig_from_db(self, repo: str, name: str) -> Optional[Path]:
        data = self.index[repo].pgpsig(name[:-len(".sig")])
        if not data:
            self.stats["missing"].append("%s/%s（锁定数据库里没有这个包的签名）" % (repo, name))
            return None
        dst = C.PKG_CACHE / name
        with self._dl_lock:
            if not dst.exists():
                tmp = dst.with_name(dst.name + ".part-psl")
                tmp.write_bytes(data)
                os.replace(tmp, dst)
        return dst

    def _download(self, repo: str, name: str) -> Optional[Path]:
        sha = self.index[repo].sha256(name)
        if not sha:
            self.stats["missing"].append("%s/%s（不在锁定数据库里）" % (repo, name))
            return None
        url = self.mirror.replace("$arch", "aarch64").replace("$repo", repo).rstrip("/") + "/" + name
        dst = C.PKG_CACHE / name
        with self._dl_lock:
            if dst.exists():
                return dst
            tmp = dst.with_name(dst.name + ".part-psl")
            try:
                C.info("补下载 %s（锁定版本）" % name)
                with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
                    while True:
                        b = r.read(1 << 20)
                        if not b:
                            break
                        f.write(b)
                got = C.sha256_file(tmp)
                if got != sha:
                    tmp.unlink()
                    self.stats["missing"].append("%s/%s（sha256 不符：镜像站上的文件已变）" % (repo, name))
                    return None
                os.replace(tmp, dst)
                self.stats["downloaded"].append(name)
                return dst
            except Exception as e:  # 网络错误、404（镜像站已删除旧版本）
                if tmp.exists():
                    tmp.unlink()
                self.stats["missing"].append("%s/%s（%s）" % (repo, name, e))
                return None

    # ------------------------------------------------------------ HTTP
    def _handler(self):
        server = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *a):
                if not server.quiet:
                    C.info("repo: " + (fmt % a))

            def _serve(self, body: bool):
                path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
                parts = [x for x in path.split("/") if x]
                f = server.resolve(parts[0], parts[1]) if len(parts) == 2 else None
                if f is None or not f.is_file():
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                size = f.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                if body:
                    with open(f, "rb") as fh:
                        while True:
                            b = fh.read(1 << 20)
                            if not b:
                                break
                            self.wfile.write(b)
                    server.stats["served"].append(parts[1])

            def do_GET(self):
                self._serve(True)

            def do_HEAD(self):
                self._serve(False)

        return H

    def start(self) -> int:
        class _Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self.httpd = _Srv(("127.0.0.1", 0), self._handler())
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self.httpd.server_address[1]

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    def __enter__(self):
        self.port = self.start()
        return self

    def __exit__(self, *exc):
        self.stop()


def pacman_conf(port: int, with_local: bool) -> str:
    lines = [
        "# psl 生成的临时配置：锁定快照 + 本地仓库，经 SSH 反向隧道由开发机提供",
        "[options]",
        "DBPath = " + DB_PATH_ON_TARGET,
        "CacheDir = /var/cache/pacman/pkg/",
        "LogFile = /var/log/pacman.log",
        "GPGDir = /etc/pacman.d/gnupg/",
        "HookDir = /etc/pacman.d/hooks/",
        "Architecture = aarch64",
        "SigLevel = Required DatabaseOptional",
        "LocalFileSigLevel = Optional",
        "ParallelDownloads = 2",
        "DisableDownloadTimeout",
    ]
    if with_local:
        lines += ["", "[%s]" % C.LOCAL_REPO, "SigLevel = Optional TrustAll",
                  "Server = http://127.0.0.1:%d/%s" % (port, C.LOCAL_REPO)]
    for r in OFFICIAL_REPOS:
        lines += ["", "[%s]" % r, "Server = http://127.0.0.1:%d/%s" % (port, r)]
    return "\n".join(lines) + "\n"


def remote_pacman(t, pacman_args: Sequence[str], *, online: bool = True, check: bool = True,
                  timeout: Optional[float] = 3600, capture: bool = False, clean_cache: bool = True):
    """在目标 t 上用锁定快照执行 `sudo pacman <pacman_args>`（经反向隧道）。返回 CompletedProcess。

    clean_cache：事后删掉这次下载进目标 /var/cache/pacman/pkg 的包文件并 fstrim（包随时可以从宿主再取；
    模拟器的 qcow2 覆盖层因此不会白白多出几百 MB）。"""
    with RepoServer(online=online) as srv:
        port = srv.port
        with_local = local_repo_db() is not None
        conf = pacman_conf(port, with_local)
        lines = [
            "set -e",
            "umask 022",
            # 首次启动时 pacman-init.service 才初始化密钥环（先 --init 再 --populate）：等它整个做完。只看
            # trustdb.gpg 在不在是不够的——--init 一结束它就在了，而密钥要到 --populate 之后才有。
            # start 一个正在运行的 oneshot 会等它结束；已经做完（或条件不满足）时立即返回
            "sudo systemctl start pacman-init.service 2>/dev/null || true",
            "cat > /tmp/psl-pacman.conf <<'PSL_EOF'",
            conf.rstrip("\n"),
            "PSL_EOF",
            "touch /tmp/psl-pacman.stamp",
            "set +e",
            "sudo pacman --config /tmp/psl-pacman.conf " + " ".join(shlex.quote(a) for a in pacman_args),
            "rc=$?",
        ]
        if clean_cache:
            lines += [
                "sudo find /var/cache/pacman/pkg -maxdepth 1 -type f -name '*.pkg.tar*' "
                "-newer /tmp/psl-pacman.stamp -delete 2>/dev/null",
                "sudo fstrim / >/dev/null 2>&1",
            ]
        lines.append("exit $rc")
        script = "\n".join(lines) + "\n"
        extra = ["-R", "127.0.0.1:%d:127.0.0.1:%d" % (port, port), "-o", "ExitOnForwardFailure=yes"]
        cp = t.ssh("bash -s", input=script, check=False, capture=capture, timeout=timeout, extra=extra)
        if srv.stats["missing"]:
            C.warn("包服务里缺少：\n  " + "\n  ".join(srv.stats["missing"]))
        if srv.stats["downloaded"]:
            C.info("补下载进缓存：%s" % ", ".join(srv.stats["downloaded"]))
        if check and cp.returncode != 0:
            detail = ("\n" + cp.stderr[-2000:]) if capture and cp.stderr else ""
            C.die("目标上的 pacman 失败（退出码 %d）%s" % (cp.returncode, detail), cp.returncode)
        return cp


def install(t, packages: Sequence[str], *, online: bool = True, reinstall: bool = False) -> None:
    """在目标上安装包（官方包来自锁定快照，本地包来自 psl-local）。"""
    if not packages:
        return
    args = ["-Sy", "--noconfirm"] + ([] if reinstall else ["--needed"]) + list(packages)
    remote_pacman(t, args, online=online)


def missing_on_target(t, packages: Sequence[str]) -> List[str]:
    """目标上还没装的包（pacman -T 的语义：依赖串可以带版本约束）。"""
    if not packages:
        return []
    cp = t.ssh("pacman -T " + " ".join(shlex.quote(p) for p in packages), check=False, capture=True)
    if cp.returncode == 0:
        return []
    if cp.returncode == 127:          # pacman -T：有未满足的依赖时退出码 127，并逐行打印它们
        return [l.strip() for l in cp.stdout.splitlines() if l.strip()]
    C.die("在目标上检查依赖失败（pacman -T 退出码 %d）：%s" % (cp.returncode, (cp.stderr or "").strip()[-500:]))
    return []
