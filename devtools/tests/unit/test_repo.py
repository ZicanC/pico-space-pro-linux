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

    def test_pacman_conf(self):
        conf = repo.pacman_conf(12345, True)
        self.assertIn("DBPath = /usr/lib/psl/pacman/", conf)
        self.assertIn("[psl-local]\nSigLevel = Optional TrustAll\nServer = http://127.0.0.1:12345/psl-local", conf)
        self.assertLess(conf.index("[psl-local]"), conf.index("[core]"))
        self.assertNotIn("psl-local", repo.pacman_conf(1, False))


if __name__ == "__main__":
    unittest.main()
