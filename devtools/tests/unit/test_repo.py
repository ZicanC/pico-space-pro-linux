"""repo.RepoServer：路径映射、锁定数据库、本地仓库、目录穿越防护（不需要 docker）。"""
import http.client
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import common as C  # noqa: E402
from psl import repo  # noqa: E402


def _get(port, path):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", path)
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, body


class RepoServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (C.stagea_paths()["lock_db"] / "core.db").exists():
            raise unittest.SkipTest("没有 stageA 锁定数据库")

    def test_db_and_404(self):
        with repo.RepoServer(online=False) as srv:
            st, body = _get(srv.port, "/core/core.db")
            self.assertEqual(st, 200)
            self.assertEqual(body, (C.stagea_paths()["lock_db"] / "core.db").read_bytes())
            for bad in ("/core/../core/core.db", "/core/%2e%2e%2fcore.db", "/etc/passwd", "/core/core.files",
                        "/nope/x.pkg.tar.zst", "/core", "/core/a/b"):
                self.assertEqual(_get(srv.port, bad)[0], 404, bad)

    def test_cached_package(self):
        cache = C.stagea_paths()["pkg_cache"]
        pkgs = sorted(p.name for p in cache.glob("*.pkg.tar.*") if not p.name.endswith(".sig"))
        if not pkgs:
            self.skipTest("stageA 包缓存为空")
        with repo.RepoServer(online=False) as srv:
            st, body = _get(srv.port, "/core/" + pkgs[0])
            self.assertEqual(st, 200)
            self.assertEqual(len(body), (cache / pkgs[0]).stat().st_size)

    def test_index_sha(self):
        idx = repo._DbIndex(C.stagea_paths()["lock_db"] / "core.db")
        cache = C.stagea_paths()["pkg_cache"]
        for p in sorted(cache.glob("*.pkg.tar.*")):
            if p.name.endswith(".sig"):
                continue
            sha = idx.sha256(p.name)
            if sha:
                self.assertEqual(sha, C.sha256_file(p))
                return
        self.skipTest("缓存里没有 core 的包")

    def test_signature_comes_from_locked_db(self):
        """干净检出：缓存里没有 <包>.sig 时用锁定数据库里的 %PGPSIG% 写出来（pacman 的 SigLevel = Required
        总会请求它）；数据库里没有签名的包 → 404。离线也能用。"""
        import base64
        import io
        import tarfile
        from unittest import mock
        sig = bytes([0x89, 0x01]) + os.urandom(64)
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "db").mkdir()
            (t / "cache").mkdir()
            (t / "stagea-cache").mkdir()
            entries = {"core": [("foo-1.0-1-aarch64.pkg.tar.xz", base64.b64encode(sig).decode()),
                                ("bar-2.0-1-aarch64.pkg.tar.xz", None)], "extra": [], "alarm": []}
            for r, ents in entries.items():
                with tarfile.open(t / "db" / (r + ".db"), "w:gz") as tf:
                    for fn, b64 in ents:
                        desc = "%%FILENAME%%\n%s\n\n%%SHA256SUM%%\n%s\n\n" % (fn, "0" * 64)
                        if b64:
                            desc += "%%PGPSIG%%\n%s\n\n" % b64
                        data = desc.encode()
                        ti = tarfile.TarInfo(fn.rsplit("-", 1)[0] + "/desc")
                        ti.size = len(data)
                        tf.addfile(ti, io.BytesIO(data))
            paths = dict(C.stagea_paths(), lock_db=t / "db", pkg_cache=t / "stagea-cache")
            with mock.patch.object(C, "stagea_paths", lambda: paths), mock.patch.object(C, "PKG_CACHE", t / "cache"):
                with repo.RepoServer(online=False) as srv:
                    st, body = _get(srv.port, "/core/foo-1.0-1-aarch64.pkg.tar.xz.sig")
                    self.assertEqual((st, body), (200, sig))
                    self.assertEqual((t / "cache" / "foo-1.0-1-aarch64.pkg.tar.xz.sig").read_bytes(), sig)
                    self.assertEqual(_get(srv.port, "/core/bar-2.0-1-aarch64.pkg.tar.xz.sig")[0], 404)
                    self.assertEqual(_get(srv.port, "/core/foo-1.0-1-aarch64.pkg.tar.xz")[0], 404)   # 离线、没缓存

    def test_pacman_conf(self):
        conf = repo.pacman_conf(12345, True)
        self.assertIn("DBPath = /usr/lib/psl/pacman/", conf)
        self.assertIn("[psl-local]\nSigLevel = Optional TrustAll\nServer = http://127.0.0.1:12345/psl-local", conf)
        self.assertLess(conf.index("[psl-local]"), conf.index("[core]"))
        self.assertNotIn("psl-local", repo.pacman_conf(1, False))


class OfflineMissingTest(unittest.TestCase):
    """--offline：缓存里没有的包 404，并记进 stats["missing"]（remote_pacman 据此提示“包服务里缺少”）。
    用临时的假锁定数据库，不需要 stageA。"""

    def test_offline_miss_is_recorded(self):
        import tarfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            for d in ("db", "cache", "stagea-cache"):
                (t / d).mkdir()
            for r in repo.OFFICIAL_REPOS:
                with tarfile.open(t / "db" / (r + ".db"), "w:gz"):
                    pass
            (t / "cache" / "have-1.0-1-aarch64.pkg.tar.xz").write_bytes(b"x")
            paths = dict(C.stagea_paths(), lock_db=t / "db", pkg_cache=t / "stagea-cache")
            with mock.patch.object(C, "stagea_paths", lambda: paths), mock.patch.object(C, "PKG_CACHE", t / "cache"):
                with repo.RepoServer(online=False) as srv:
                    self.assertEqual(_get(srv.port, "/core/have-1.0-1-aarch64.pkg.tar.xz")[0], 200)
                    self.assertEqual(srv.stats["missing"], [])
                    self.assertEqual(_get(srv.port, "/extra/gone-2.0-1-aarch64.pkg.tar.zst")[0], 404)
                    self.assertEqual(srv.stats["missing"], ["extra/gone-2.0-1-aarch64.pkg.tar.zst（缓存里没有；--offline 不补下载）"])
                    self.assertEqual(_get(srv.port, "/core/core.files")[0], 404)      # 不是包文件：不记
                    self.assertEqual(len(srv.stats["missing"]), 1)


if __name__ == "__main__":
    unittest.main()
