"""simulator/gpu/venus/venus-inputs.py and mesa-build.py (M5.10, psl build system steps venus-host, venus-qemu,
venus-guest-mesa): host.lock is checked strictly (Homebrew kegs, tools, downloads), the input stamps catch any changed,
added, removed or missing input or product, and a run with nothing changed rebuilds and rewrites nothing."""
import contextlib
import hashlib
import importlib.util
import io
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]           # checkout or build copy: both have simulator/gpu/venus/
VDIR = ROOT / "simulator" / "gpu" / "venus"


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, VDIR / file)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def flip(p: Path) -> bytes:
    """Change one byte of p (same size); returns the old content."""
    old = p.read_bytes()
    p.write_bytes(old[:-1] + bytes([old[-1] ^ 1]))
    return old


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


TOOLS = {"clang": "Apple clang version 1.0 (test)", "macos-sdk": "1.0"}


class _Work(unittest.TestCase):
    """A WORK (layout of the build copy) with every host and guest input, a fake Homebrew prefix and a host.lock."""

    def setUp(self):
        self.VI = load("venus_inputs", "venus-inputs.py")
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name) / "work"
        self.here = self.work / "simulator/gpu/venus"
        (self.here / "patches").mkdir(parents=True)
        (self.here / "mtltrace").mkdir()
        (self.here / "pkg").mkdir()
        (self.here / "guest").mkdir()
        for n in ("build-host.sh", "mesa-job.sh", "mtltrace/mtltrace.m", "pkg/PKGBUILD", "pkg/psl_venus_icd.json",
                  "guest/vkshare-probe.c", "guest/vkdevice.c", "patches/virglrenderer-0001-a.patch",
                  "patches/qemu-0001-b.patch", "patches/qemu-0002-c.patch", "patches/mesa-26.3.1-0001-d.patch",
                  "patches/linux-6.12.58-0001-e.patch"):
            (self.here / n).write_text(n + "\n")
        (self.work / "stageb-qemu/qemu").mkdir(parents=True)
        (self.work / "stageb-qemu/qemu/VERSION").write_text("# pin\nQEMU_VERSION=1.2.3\nQEMU_SHA256=abc\n")
        (self.work / "stageb-qemu/cache/qemu").mkdir(parents=True)
        (self.work / "stageb-qemu/cache/qemu/qemu-1.2.3.tar.xz").write_bytes(b"qemu tarball")
        (self.work / "devtools/builder").mkdir(parents=True)
        (self.work / "devtools/builder/base.json").write_text("{}\n")
        (self.work / "devtools/builder/packages.lock").write_text("glibc 1\n")
        # Homebrew: two kegs behind opt/ symlinks
        self.brew = Path(self.tmp.name) / "brew"
        for f, v in (("glib", "2.0"), ("molten-vk", "1.4.2")):
            k = self.brew / "Cellar" / f / v
            (k / "lib").mkdir(parents=True)
            (k / "lib" / ("lib%s.dylib" % f)).write_bytes(f.encode())
            (k / "INSTALL_RECEIPT.json").write_text('{"time": 1}')
            (self.brew / "opt").mkdir(parents=True, exist_ok=True)
            (self.brew / "opt" / f).symlink_to(k)
        self.p_brew = mock.patch.object(self.VI, "BREW", self.brew)
        self.p_tools = mock.patch.object(self.VI, "tool_values", lambda: dict(TOOLS))
        self.p_brew.start()
        self.p_tools.start()
        # downloads already in the cache
        dl = self.work / "gpu/venus/src/dl"
        (dl / "wheels").mkdir(parents=True)
        (dl / "mesa-26.3.1.tar.xz").write_bytes(b"mesa tarball")
        self.wheels = {}
        for name, files in (("mako-1.0-py3-none-any.whl", {"mako/__init__.py": "m", "mako/ext/x.py": "x"}),
                            ("markupsafe-3.0-cp314-cp314-macosx_11_0_arm64.whl",
                             {"markupsafe/__init__.py": "s", "markupsafe/_speedups.cpython-314-darwin.so": "so",
                              "markupsafe-3.0.dist-info/RECORD": "r"}),
                            ("pyyaml-6.0-cp314-cp314-macosx_11_0_arm64.whl",
                             {"yaml/__init__.py": "y", "_yaml/__init__.py": "shim", "yaml/_yaml.cpython-314-darwin.so": "so"}),
                            ("packaging-26.0-py3-none-any.whl", {"packaging/__init__.py": "p"})):
            w = dl / "wheels" / name
            with zipfile.ZipFile(w, "w") as z:
                for n, t in files.items():
                    z.writestr(n, t)
            self.wheels[name] = hashlib.sha256(w.read_bytes()).hexdigest()
        self.lockfile = self.here / "host.lock"
        lines = ["# header comment", "tool clang %s" % TOOLS["clang"], "tool macos-sdk %s" % TOOLS["macos-sdk"],
                 "git virglrenderer %s https://example.invalid/virgl.git" % ("1" * 40),
                 "git venus-protocol %s https://example.invalid/vp.git" % ("2" * 40),
                 "file mesa-26.3.1.tar.xz %s https://example.invalid/mesa-26.3.1.tar.xz"
                 % hashlib.sha256(b"mesa tarball").hexdigest()]
        lines += ["wheel %s %s https://example.invalid/%s" % (n, h, n) for n, h in sorted(self.wheels.items())]
        for f in ("glib", "molten-vk"):
            k = self.VI.keg(f)
            lines.append("brew %s %s %s" % (f, k.name, self.VI.keg_digest(k)))
        self.lockfile.write_text("\n".join(lines) + "\n")

    def tearDown(self):
        self.p_brew.stop()
        self.p_tools.stop()
        self.tmp.cleanup()

    def entries(self):
        return self.VI.read_lock(self.lockfile)

    # ---- host products as build-host.sh leaves them
    def host_built(self):
        g = self.work / "gpu/venus"
        for r in self.VI.HOST_REQUIRED + ("prefix/include/virgl/virglrenderer.h", "prefix/bin/virgl_test_server"):
            (g / r).parent.mkdir(parents=True, exist_ok=True)
            (g / r).write_bytes(r.encode())
        record = self.VI.host_inputs(self.work, self.entries(), self.here)
        with quiet(), mock.patch.object(self.VI, "linked_formulas", lambda b: ["glib"]):
            self.assertEqual(self.VI.host_stamp(self.work, self.entries(), record, self.here), 0)

    def host_check(self):
        return self.VI.host_check(self.work, self.entries(), self.here)


@unittest.skipUnless((VDIR / "venus-inputs.py").is_file(), "no simulator/gpu/venus/venus-inputs.py")
class Lock(_Work):

    def test_parse_format_roundtrip_and_scopes(self):
        es = self.entries()
        text = self.VI.format_lock(self.VI.lock_header(self.lockfile), es)
        self.assertTrue(text.startswith("# header comment\n"))
        self.assertEqual(self.VI.parse_lock(text), sorted(es, key=lambda e: (self.VI.KIND_ORDER.index(e.kind), e.name)))
        self.assertEqual(self.VI.get(es, "tool", "clang").fields, (TOOLS["clang"],))   # free text with spaces
        host = {(e.kind, e.name) for e in self.VI.entries_for(es, "host")}
        mesa = {(e.kind, e.name) for e in self.VI.entries_for(es, "mesa")}
        self.assertIn(("git", "virglrenderer"), host)
        self.assertNotIn(("git", "venus-protocol"), host)
        self.assertIn(("brew", "molten-vk"), host)
        self.assertEqual(mesa & {("brew", "glib"), ("tool", "clang"), ("git", "virglrenderer")}, set())
        self.assertIn(("file", "mesa-26.3.1.tar.xz"), mesa)
        self.assertTrue({("wheel", n) for n in self.wheels} <= host & mesa)

    def test_keg_digest_ignores_install_time_and_pycache_but_not_files(self):
        k = self.VI.keg("glib")
        d0 = self.VI.keg_digest(k)
        (k / "INSTALL_RECEIPT.json").write_text('{"time": 2}')
        (k / "sbom.spdx.json").write_text("created now")
        (k / "lib" / "__pycache__").mkdir()
        (k / "lib" / "__pycache__" / "x.cpython-314.pyc").write_bytes(b"pyc")
        (k / "lib" / "y.pyc").write_bytes(b"pyc")
        self.assertEqual(self.VI.keg_digest(k), d0)
        flip(k / "lib" / "libglib.dylib")
        self.assertNotEqual(self.VI.keg_digest(k), d0)

    def test_keg_digest_sees_symlinks_and_exec_bits(self):
        k = self.VI.keg("glib")
        d0 = self.VI.keg_digest(k)
        (k / "lib" / "libglib.1.dylib").symlink_to("libglib.dylib")
        d1 = self.VI.keg_digest(k)
        self.assertNotEqual(d1, d0)
        os.chmod(k / "lib" / "libglib.dylib", 0o755)
        self.assertNotEqual(self.VI.keg_digest(k), d1)

    def test_verify_host_matches_then_catches_each_kind_of_change(self):
        self.assertEqual(self.VI.verify_host(self.entries()), [])
        k = self.VI.keg("molten-vk")
        old = flip(k / "lib" / "libmolten-vk.dylib")
        why = self.VI.verify_host(self.entries())
        self.assertEqual(len(why), 1)
        self.assertIn("molten-vk", why[0])
        (k / "lib" / "libmolten-vk.dylib").write_bytes(old)
        # an upgrade: new keg version behind the opt/ link
        new = self.brew / "Cellar/molten-vk/1.4.3"
        shutil.copytree(k, new, symlinks=True)
        (self.brew / "opt/molten-vk").unlink()
        (self.brew / "opt/molten-vk").symlink_to(new)
        why = self.VI.verify_host(self.entries())
        self.assertTrue(any("1.4.3" in w and "1.4.2" in w for w in why), why)
        (self.brew / "opt/molten-vk").unlink()
        self.assertTrue(any("没有装 molten-vk" in w for w in self.VI.verify_host(self.entries())))
        (self.brew / "opt/molten-vk").symlink_to(k)
        self.assertEqual(self.VI.verify_host(self.entries()), [])
        with mock.patch.object(self.VI, "tool_values", lambda: dict(TOOLS, clang="Apple clang version 2.0")):
            self.assertTrue(any("clang" in w for w in self.VI.verify_host(self.entries())))

    def test_verify_host_needs_brew_entries_and_virgl_commit(self):
        es = [e for e in self.entries() if e.kind not in ("brew",) and e.name != "virglrenderer"]
        why = self.VI.verify_host(es)
        self.assertTrue(any("brew" in w for w in why) and any("virglrenderer" in w for w in why), why)

    def test_update_lock_keeps_pins_and_header_and_recomputes_the_rest(self):
        text = self.lockfile.read_text().replace(self.wheels["mako-1.0-py3-none-any.whl"], "0" * 64)
        text = "\n".join(l for l in text.splitlines() if not l.startswith("brew glib")) + "\n"
        self.lockfile.write_text(text.replace("Apple clang version 1.0 (test)", "old clang"))
        pypi = {n: ("https://example.invalid/%s" % n, h) for n, h in self.wheels.items()}
        with quiet(), mock.patch.object(self.VI, "linked_formulas", lambda b: ["glib"]), \
                mock.patch.object(self.VI, "interpreter_formulas", lambda t: []), \
                mock.patch.object(self.VI, "BREW_BASE", ("molten-vk",)), \
                mock.patch.object(self.VI, "pypi_wheel", side_effect=lambda n: pypi[n]) as looked_up, \
                mock.patch.object(self.VI, "download", side_effect=AssertionError("cached: no download")):
            self.VI.update_lock(self.work, "all", self.lockfile)
        self.assertEqual([c.args[0] for c in looked_up.call_args_list], ["mako-1.0-py3-none-any.whl"])  # changed pin only
        es = self.entries()
        self.assertTrue(self.lockfile.read_text().startswith("# header comment\n"))
        self.assertEqual(self.VI.get(es, "git", "virglrenderer").fields[0], "1" * 40)
        self.assertEqual(self.VI.get(es, "wheel", "mako-1.0-py3-none-any.whl").fields[0],
                         self.wheels["mako-1.0-py3-none-any.whl"])        # from the cached file
        self.assertEqual(self.VI.get(es, "tool", "clang").fields[0], TOOLS["clang"])
        self.assertIsNotNone(self.VI.get(es, "brew", "glib"))                # linked by a product
        self.assertEqual(self.VI.verify_host(es), [])
        with quiet(), mock.patch.object(self.VI, "linked_formulas", lambda b: ["glib"]), \
                mock.patch.object(self.VI, "interpreter_formulas", lambda t: []), \
                mock.patch.object(self.VI, "BREW_BASE", ("molten-vk",)):
            before = self.lockfile.read_text()
            self.VI.update_lock(self.work, "all", self.lockfile)
            self.assertEqual(self.lockfile.read_text(), before)              # nothing changed: same bytes

    def test_update_lock_refuses_a_renamed_wheel_with_the_old_url_and_checks_pypi(self):
        """The documented pin move (new file name) must not lock the old URL's bytes under the new name."""
        old = "mako-1.0-py3-none-any.whl"
        new = "mako-1.1-py3-none-any.whl"
        text = self.lockfile.read_text()
        self.lockfile.write_text(text.replace("wheel %s" % old, "wheel %s" % new))      # URL still .../mako-1.0...
        new_bytes = b"mako 1.1 wheel"
        pypi = {new: ("https://example.invalid/%s" % new, hashlib.sha256(new_bytes).hexdigest())}
        downloads = []

        def fake_download(url, dest, want):
            downloads.append((url, dest.name, want))
            dest.write_bytes(new_bytes)
            return hashlib.sha256(new_bytes).hexdigest()
        common = (mock.patch.object(self.VI, "pypi_wheel", side_effect=lambda n: pypi[n]),
                  mock.patch.object(self.VI, "download", side_effect=fake_download))
        with quiet(), common[0], common[1]:
            with self.assertRaises(SystemExit) as cm:
                self.VI.update_lock(self.work, "mesa", self.lockfile)
            self.assertIn("URL", str(cm.exception))
            self.assertEqual(downloads, [])
            # URL "-": looked up on PyPI, downloaded with PyPI's sha256 as the required hash
            self.lockfile.write_text(self.lockfile.read_text().replace(
                "https://example.invalid/%s" % old, "-"))
            self.VI.update_lock(self.work, "mesa", self.lockfile)
        self.assertEqual(downloads, [("https://example.invalid/%s" % new, new, pypi[new][1])])
        e = self.VI.get(self.entries(), "wheel", new)
        self.assertEqual(e.fields, (pypi[new][1], "https://example.invalid/%s" % new))

    def test_update_lock_downloads_a_new_file_pin_again(self):
        tb = self.work / "gpu/venus/src/dl/mesa-26.3.1.tar.xz"
        text = self.lockfile.read_text()
        self.lockfile.write_text(text.replace(hashlib.sha256(b"mesa tarball").hexdigest(), "0" * 64))
        with quiet(), mock.patch.object(self.VI, "download", return_value="f" * 64) as dl:
            self.VI.update_lock(self.work, "mesa", self.lockfile)
        dl.assert_called_once_with("https://example.invalid/mesa-26.3.1.tar.xz", tb, None)
        self.assertEqual(self.VI.get(self.entries(), "file", "mesa-26.3.1.tar.xz").fields[0], "f" * 64)

    def test_ensure_file_refuses_a_cached_file_with_another_hash(self):
        e = self.VI.get(self.entries(), "file", "mesa-26.3.1.tar.xz")
        tb = self.work / "gpu/venus/src/dl/mesa-26.3.1.tar.xz"
        self.VI.ensure_file(tb, e)
        flip(tb)
        with self.assertRaises(SystemExit) as cm:
            self.VI.ensure_file(tb, e)
        self.assertIn("host.lock", str(cm.exception))

    def test_download_refuses_wrong_hash_and_leaves_nothing(self):
        dest = self.work / "gpu/venus/src/dl/x.tar.xz"

        def fake_curl(cmd, **kw):
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"tampered")
            return subprocess.CompletedProcess(cmd, 0)
        with quiet(), mock.patch.object(self.VI.subprocess, "run", fake_curl):
            with self.assertRaises(SystemExit):
                self.VI.download("https://example.invalid/x", dest, "0" * 64)
            self.assertFalse(dest.exists() or dest.with_name(dest.name + ".part").exists())
            self.assertEqual(self.VI.download("https://example.invalid/x", dest, hashlib.sha256(b"tampered").hexdigest()),
                             hashlib.sha256(b"tampered").hexdigest())
            self.assertTrue(dest.is_file())


@unittest.skipUnless((VDIR / "venus-inputs.py").is_file(), "no simulator/gpu/venus/venus-inputs.py")
class HostStamp(_Work):

    def test_up_to_date_after_a_build(self):
        self.host_built()
        self.assertEqual(self.host_check(), (0, []))

    def test_no_stamp_means_build(self):
        rc, why = self.host_check()
        self.assertEqual(rc, 1)
        self.assertIn(self.VI.HOST_STAMP, why[0])

    def test_any_changed_input_file_means_build(self):
        self.host_built()
        rels = [l.split("  ", 1)[1] for l in self.VI.host_inputs(self.work, self.entries(), self.here) if "  " in l]
        self.assertIn("simulator/gpu/venus/build-host.sh", rels)
        self.assertIn("simulator/gpu/venus/patches/qemu-0002-c.patch", rels)
        self.assertIn("stageb-qemu/cache/qemu/qemu-1.2.3.tar.xz", rels)
        self.assertNotIn("simulator/gpu/venus/patches/mesa-26.3.1-0001-d.patch", rels)
        for rel in rels:
            p = self.work / rel
            old = flip(p)
            rc, why = self.host_check()
            self.assertEqual(rc, 1, rel)
            self.assertTrue(any(rel in w for w in why), (rel, why))
            p.write_bytes(old)
            self.assertEqual(self.host_check(), (0, []), rel)

    def test_added_or_removed_patch_and_qemu_pin(self):
        self.host_built()
        extra = self.here / "patches/virglrenderer-0002-new.patch"
        extra.write_text("new\n")
        self.assertEqual(self.host_check()[0], 1)
        extra.unlink()
        self.assertEqual(self.host_check()[0], 0)
        (self.here / "patches/qemu-0002-c.patch").unlink()
        rc, why = self.host_check()
        self.assertTrue(rc == 1 and any("输入没了" in w and "qemu-0002" in w for w in why), why)
        (self.here / "patches/qemu-0002-c.patch").write_text("patches/qemu-0002-c.patch\n")
        vf = self.work / "stageb-qemu/qemu/VERSION"
        vf.write_text(vf.read_text().replace("abc", "abd"))
        self.assertTrue(any("qemu-pin" in w for w in self.host_check()[1]))

    def test_lock_change_or_machine_mismatch_means_build(self):
        self.host_built()
        k = self.VI.keg("glib")
        old = flip(k / "lib" / "libglib.dylib")                   # Homebrew changed under us
        rc, why = self.host_check()
        self.assertTrue(rc == self.VI.LOCK_MISMATCH and why[0].startswith("和 host.lock 不符"), why)
        (k / "lib" / "libglib.dylib").write_bytes(old)
        self.assertEqual(self.host_check(), (0, []))
        text = self.lockfile.read_text()
        self.lockfile.write_text(text.replace("1" * 40, "3" * 40))   # new virglrenderer pin
        self.assertTrue(any("virglrenderer" in w and "输入变了" in w for w in self.host_check()[1]))
        self.lockfile.write_text(text)
        self.lockfile.write_text(text.replace("https://example.invalid/vp.git", "https://example.invalid/vp2.git"))
        self.assertEqual(self.host_check(), (0, []))               # guest-only entry: not a host input

    def test_source_trees_venv_and_python_are_inputs(self):
        """What build-host.sh compiles: an edited virglrenderer or QEMU tree (tracked, untracked or .gitignore'd
        file), an edited venv or another PSL_QEMU_PYTHON is a rebuild, not "up to date"."""
        g = self.work / "gpu/venus"
        v = g / "src/virglrenderer-main"
        git_repo(v, {"src/a.c": "a\n", ".gitignore": "subprojects/x/\n"})
        (v / "subprojects/x").mkdir(parents=True)
        (v / "subprojects/x/p.xml").write_text("protocol\n")                 # what meson's wrap fetched
        (g / "src/qemu-1.2.3").mkdir(parents=True)
        (g / "src/qemu-1.2.3/hw.c").write_text("hw\n")
        (g / "venv/lib/site-packages/mako").mkdir(parents=True)
        (g / "venv/lib/site-packages/mako/template.py").write_text("t\n")
        self.host_built()
        self.assertEqual(self.host_check(), (0, []))
        for f in (v / "src/a.c", v / "subprojects/x/p.xml", g / "src/qemu-1.2.3/hw.c",
                  g / "venv/lib/site-packages/mako/template.py"):
            old = f.read_bytes()
            f.write_bytes(old + b"// edit\n")
            rc, why = self.host_check()
            self.assertEqual(rc, 1, f)
            self.assertTrue(any("输入变了" in w for w in why), (f, why))
            f.write_bytes(old)
            self.assertEqual(self.host_check(), (0, []), f)
        (v / "new.c").write_text("untracked\n")
        self.assertEqual(self.host_check()[0], 1)
        (v / "new.c").unlink()
        with mock.patch.object(self.VI, "QEMU_PY", "/nonexistent/python3.15"):
            rc, why = self.host_check()
        self.assertTrue(rc == 1 and any("python /nonexistent/python3.15" in w for w in why), why)
        self.assertEqual(self.host_check(), (0, []))

    def test_virgl_tree_must_be_commit_plus_patches(self):
        v = self.work / "gpu/venus/src/virglrenderer-main"
        git_repo(v, {"src/a.c": "a\n", ".gitignore": "subprojects/x/\n"})
        for p in (self.here / "patches").glob("virglrenderer-*.patch"):
            p.unlink()
        diff = "--- a/src/a.c\n+++ b/src/a.c\n@@ -1 +1 @@\n-a\n+patched\n"
        (self.here / "patches/virglrenderer-0001-a.patch").write_text(diff)
        self.assertTrue(self.VI.virgl_src_ok(self.work, self.here))          # not patched yet
        subprocess.run(["git", "-C", str(v), "apply", str(self.here / "patches/virglrenderer-0001-a.patch")], check=True)
        (v / ".psl-patches").write_text("x\n")
        (v / "subprojects/x").mkdir(parents=True)
        (v / "subprojects/x/p.xml").write_text("ignored: in the stamp, not here\n")
        self.assertEqual(self.VI.virgl_src_ok(self.work, self.here), [])
        (v / "src/a.c").write_text("patched\nedited\n")
        self.assertTrue(self.VI.virgl_src_ok(self.work, self.here))
        (v / "src/a.c").write_text("patched\n")
        (v / "src/b.c").write_text("extra\n")
        self.assertTrue(self.VI.virgl_src_ok(self.work, self.here))
        (v / "src/b.c").unlink()
        self.assertEqual(self.VI.virgl_src_ok(self.work, self.here), [])

    def test_qemu_tree_must_be_what_was_extracted(self):
        q = self.work / "gpu/venus/src/qemu-1.2.3"
        (q / "hw").mkdir(parents=True)
        (q / "hw/a.c").write_text("a\n")
        self.assertTrue(self.VI.qemu_src_ok(self.work, "P1", self.here))      # no record: re-extract
        rec, line = self.VI.qemu_src_record(self.work, "P1", self.here)
        self.VI.write_stamp(rec, [line], [])
        self.assertEqual(self.VI.qemu_src_ok(self.work, "P1", self.here), [])
        self.assertTrue(self.VI.qemu_src_ok(self.work, "P2", self.here))      # other patch set
        os.utime(q / "hw/a.c", ns=(0, 0))                                   # mtime alone: same content, still ok
        self.assertEqual(self.VI.qemu_src_ok(self.work, "P1", self.here), [])
        (q / "hw/a.c").write_text("b\n")                                    # same size, new content
        self.assertTrue(self.VI.qemu_src_ok(self.work, "P1", self.here))
        (q / "hw/a.c").write_text("a\n")
        self.assertEqual(self.VI.qemu_src_ok(self.work, "P1", self.here), [])
        (q / "subprojects").mkdir()
        (q / "subprojects/.wraplock").write_text("")                         # meson's configure creates it
        self.assertEqual(self.VI.qemu_src_ok(self.work, "P1", self.here), [])
        (q / "hw/new.c").write_text("n\n")
        self.assertTrue(self.VI.qemu_src_ok(self.work, "P1", self.here))

    def test_edited_venv_is_set_aside_and_rebuilt(self):
        v = self.work / "gpu/venus/venv"
        made = []

        def fake_run(cmd, **kw):
            if cmd[1:3] == ["-m", "venv"]:
                (v / "bin").mkdir(parents=True)
                (v / "bin/python3").write_text("py")
                made.append("venv")
            elif "pip" in cmd:
                (v / "lib").mkdir(exist_ok=True)
                (v / "lib/mako.py").write_text("m")
            return subprocess.CompletedProcess(cmd, 0, "Python 3.14.0\n", "")
        with quiet(), mock.patch.object(self.VI.subprocess, "run", fake_run), \
                mock.patch.object(self.VI, "python_line", lambda py: "python %s 3.14.0" % py):
            self.VI.ensure_venv(self.work, self.entries())
            self.VI.ensure_venv(self.work, self.entries())
            self.assertEqual(made, ["venv"])                                  # unchanged: kept
            (v / "lib/mako.py").write_text("edited")
            self.VI.ensure_venv(self.work, self.entries())
        self.assertEqual(made, ["venv", "venv"])
        old = list(v.parent.glob("venv.old-*"))
        self.assertEqual(len(old), 1)                                         # the edited one is kept, not deleted
        self.assertEqual((old[0] / "lib/mako.py").read_text(), "edited")

    def test_changed_or_missing_product_means_build(self):
        self.host_built()
        g = self.work / "gpu/venus"
        for r in self.VI.HOST_REQUIRED + ("prefix/include/virgl/virglrenderer.h", "prefix/bin/virgl_test_server"):
            old = flip(g / r)
            rc, why = self.host_check()
            self.assertTrue(rc == 1 and any("产物" in w and r in w for w in why), (r, why))
            (g / r).unlink()
            self.assertEqual(self.host_check()[0], 1, r)
            (g / r).write_bytes(old)
            self.assertEqual(self.host_check(), (0, []), r)
        (g / "prefix/include/virgl/extra.h").write_text("x")
        self.assertEqual(self.host_check()[0], 1)

    def test_stamp_refused_when_inputs_change_during_the_build_or_a_link_is_unlocked(self):
        g = self.work / "gpu/venus"
        for r in self.VI.HOST_REQUIRED:
            (g / r).parent.mkdir(parents=True, exist_ok=True)
            (g / r).write_bytes(b"x")
        record = self.VI.host_inputs(self.work, self.entries(), self.here)
        flip(self.here / "build-host.sh")
        with quiet(), mock.patch.object(self.VI, "linked_formulas", lambda b: ["glib"]):
            self.assertEqual(self.VI.host_stamp(self.work, self.entries(), record, self.here), 1)
        self.assertFalse((g / self.VI.HOST_STAMP).exists())
        record = self.VI.host_inputs(self.work, self.entries(), self.here)
        with quiet(), mock.patch.object(self.VI, "linked_formulas", lambda b: ["glib", "pcre2"]):
            self.assertEqual(self.VI.host_stamp(self.work, self.entries(), record, self.here), 1)
        self.assertFalse((g / self.VI.HOST_STAMP).exists())
        (g / self.VI.HOST_REQUIRED[0]).unlink()
        with quiet(), mock.patch.object(self.VI, "linked_formulas", lambda b: ["glib"]):
            self.assertEqual(self.VI.host_stamp(self.work, self.entries(), record, self.here), 1)


@unittest.skipUnless((VDIR / "venus-inputs.py").is_file(), "no simulator/gpu/venus/venus-inputs.py")
class Pylib(_Work):

    def test_pure_python_parts_only(self):
        dest = Path(self.tmp.name) / "pl"
        self.VI.build_pylib(sorted((self.work / "gpu/venus/src/dl/wheels").glob("*.whl")), dest)
        files = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
        self.assertEqual(files, ["mako/__init__.py", "mako/ext/x.py", "markupsafe/__init__.py",
                                 "packaging/__init__.py", "yaml/__init__.py"])

    def test_missing_package_is_refused(self):
        dest = Path(self.tmp.name) / "pl"
        with self.assertRaises(SystemExit):
            self.VI.build_pylib([self.work / "gpu/venus/src/dl/wheels/mako-1.0-py3-none-any.whl"], dest)

    @unittest.skipUnless(shutil.which("sha256sum") and shutil.which("bash"), "no sha256sum")
    def test_digest_is_the_one_mesa_job_sh_computes(self):
        with quiet():
            self.VI.ensure_pylib(self.work, self.entries())
        pl = self.work / "gpu/venus/pylib"
        (pl / "mako" / "__pycache__").mkdir()
        (pl / "mako" / "__pycache__" / "x.pyc").write_bytes(b"pyc")
        script = (VDIR / "mesa-job.sh").read_text()
        line = next(l for l in script.splitlines() if l.startswith("tree=$("))
        cmd = line[len("tree=$("):-1].replace('"$PL"', '"%s"' % pl)
        got = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(got, self.VI.pylib_digest(pl))
        self.assertIn("tree %s" % got, (pl / self.VI.PYLIB_MARK).read_text().splitlines())

    def test_adopt_identical_replace_marked_keep_hand_made(self):
        pl = self.work / "gpu/venus/pylib"
        self.VI.build_pylib(sorted((self.work / "gpu/venus/src/dl/wheels").glob("*.whl")), pl)   # "hand-made" copy
        ino = (pl / "mako/__init__.py").stat().st_ino
        with quiet():
            self.VI.ensure_pylib(self.work, self.entries())
        self.assertEqual((pl / "mako/__init__.py").stat().st_ino, ino)                       # adopted in place
        self.assertTrue((pl / self.VI.PYLIB_MARK).is_file())
        (pl / "packaging/__init__.py").unlink()                                            # ours, unchanged
        shutil.rmtree(pl)
        with quiet():
            self.VI.ensure_pylib(self.work, self.entries())
        with mock.patch.object(self.VI, "PYLIB_PACKAGES", self.VI.PYLIB_PACKAGES), quiet():
            # a different wheel set: our unedited copy is simply replaced
            (pl / self.VI.PYLIB_MARK).write_text((pl / self.VI.PYLIB_MARK).read_text().replace("wheel ", "wheel x", 1))
            self.VI.ensure_pylib(self.work, self.entries())
        self.assertEqual(list(pl.parent.glob("pylib.old-*")), [])
        (pl / "mako/__init__.py").write_text("edited")
        with quiet():
            self.VI.ensure_pylib(self.work, self.entries())                                   # ours, edited: kept aside
        self.assertEqual((pl / "mako/__init__.py").read_text(), "m")
        old = list(pl.parent.glob("pylib.old-*"))
        self.assertEqual(len(old), 1)
        self.assertEqual((old[0] / "mako/__init__.py").read_text(), "edited")
        shutil.rmtree(old[0])
        (pl / self.VI.PYLIB_MARK).unlink()
        (pl / "mako/__init__.py").write_text("hand edit")
        with quiet():
            self.VI.ensure_pylib(self.work, self.entries())                                   # not ours: kept aside
        old = list(pl.parent.glob("pylib.old-*"))
        self.assertEqual(len(old), 1)
        self.assertEqual((old[0] / "mako/__init__.py").read_text(), "hand edit")

    def test_symlink_in_pylib_is_caught_and_not_adopted(self):
        with quiet():
            self.VI.ensure_pylib(self.work, self.entries())
        pl = self.work / "gpu/venus/pylib"
        (pl / "mako/zz_link.py").symlink_to("__init__.py")
        self.assertEqual(self.VI.pylib_digest(pl), self.VI.pylib_digest(pl))
        why = self.VI.verify_mesa(self.work, self.entries())
        self.assertTrue(any("符号链接" in w for w in why), why)
        with quiet():
            self.VI.ensure_pylib(self.work, self.entries())
        self.assertFalse((pl / "mako/zz_link.py").is_symlink())
        self.assertEqual(len(list(pl.parent.glob("pylib.old-*"))), 1)


def git_repo(d: Path, files=None) -> str:
    d.mkdir(parents=True)
    for n, t in (files or {}).items():
        (d / n).parent.mkdir(parents=True, exist_ok=True)
        (d / n).write_text(t)
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@example.invalid")
    for c in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", "-C", str(d)] + c, check=True, env=env, capture_output=True)
    return subprocess.run(["git", "-C", str(d), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


@unittest.skipUnless((VDIR / "mesa-build.py").is_file() and shutil.which("git"), "no mesa-build.py or git")
class MesaStamp(_Work):

    def setUp(self):
        super().setUp()
        self.M = load("venus_mesa_build", "mesa-build.py")
        self.M.VI = self.VI                                 # the patched module (fake Homebrew, tools)
        vp = self.work / self.VI.VP_DIR
        commit = git_repo(vp, {".gitignore": "build/\n"})
        self.lockfile.write_text(self.lockfile.read_text().replace("2" * 40, commit))
        with quiet():
            self.VI.ensure_pylib(self.work, self.entries())

    def collect(self, pkg=b"package"):
        """What a successful mesa-job.sh leaves in WORK/gpu/venus/mesa after --collect."""
        out = self.work / self.M.OUT
        out.mkdir(parents=True, exist_ok=True)
        for n in ("libvulkan_virtio.so", "vkshare-probe", "psl-venus-device", "build-info.txt"):
            (out / n).write_bytes(n.encode())
        (out / "psl-gpu-venus-26.3.1-1-aarch64.pkg.tar.xz").write_bytes(pkg)
        names = ["libvulkan_virtio.so", "vkshare-probe", "psl-venus-device", "psl-gpu-venus-26.3.1-1-aarch64.pkg.tar.xz"]
        (out / "SHA256SUMS").write_text("".join("%s  %s\n" % (self.VI.sha(out / n), n) for n in names))

    def build(self, job_rc=0, **kw):
        def fake_run(cmd, work):
            if job_rc == 0:
                self.collect(**kw)
            return job_rc
        with quiet(), mock.patch.object(self.M, "run", fake_run):
            return self.M.build(self.work, self.entries())

    def check(self):
        return self.M.check(self.work, self.entries())

    def test_build_then_up_to_date_then_no_job(self):
        self.assertEqual(self.check()[0], 1)
        self.assertEqual(self.build(), 0)
        self.assertEqual(self.check(), (0, []))
        with quiet(), mock.patch.object(self.M, "run", side_effect=AssertionError("no VM job when up to date")):
            self.assertEqual(self.M.build(self.work, self.entries()), 0)

    def test_failed_job_leaves_no_record(self):
        self.assertEqual(self.build(), 0)
        flip(self.here / "mesa-job.sh")
        self.assertEqual(self.build(job_rc=1), 1)
        self.assertFalse((self.work / self.M.OUT / self.M.STAMP).exists())
        self.assertEqual(self.check()[0], 1)

    def test_any_changed_input_means_rebuild(self):
        self.assertEqual(self.build(), 0)
        rels = self.M.input_files(self.work)
        for must in ("devtools/builder/packages.lock", "simulator/gpu/venus/pkg/PKGBUILD",
                     "simulator/gpu/venus/patches/mesa-26.3.1-0001-d.patch", "simulator/gpu/venus/guest/vkdevice.c"):
            self.assertIn(must, rels)
        for rel in rels:
            p = self.work / rel
            old = flip(p)
            rc, why = self.check()
            self.assertEqual(rc, 1, rel)
            p.write_bytes(old)
            self.assertEqual(self.check(), (0, []), rel)

    def test_new_packages_lock_says_which_input(self):
        self.assertEqual(self.build(), 0)
        (self.work / "devtools/builder/packages.lock").write_text("glibc 2\n")
        rc, why = self.check()
        self.assertTrue(rc == 1 and any("packages.lock" in w for w in why), why)

    def test_missing_edited_or_extra_package_means_rebuild(self):
        self.assertEqual(self.build(), 0)
        out = self.work / self.M.OUT
        pkg = out / "psl-gpu-venus-26.3.1-1-aarch64.pkg.tar.xz"
        old = flip(pkg)
        self.assertEqual(self.check()[0], 1)
        pkg.unlink()
        rc, why = self.check()
        self.assertTrue(rc == 1 and any("产物" in w and pkg.name in w for w in why), why)
        pkg.write_bytes(old)
        self.assertEqual(self.check(), (0, []))
        (out / "psl-gpu-venus-26.3.1-2-aarch64.pkg.tar.xz").write_bytes(b"other")
        self.assertEqual(self.check()[0], 1)

    def test_venus_protocol_and_pylib_and_tarball_are_checked_against_the_lock(self):
        self.assertEqual(self.build(), 0)
        vp = self.work / self.VI.VP_DIR
        (vp / "local.txt").write_text("edit")
        why = self.VI.verify_mesa(self.work, self.entries())
        self.assertTrue(any("改动" in w for w in why), why)
        (vp / "local.txt").unlink()
        self.assertEqual(self.check(), (0, []))
        (vp / "build").mkdir()
        (vp / "build/x").write_text(".gitignore'd, but mesa-job.sh copies the whole tree")
        self.assertTrue(any("改动" in w for w in self.VI.verify_mesa(self.work, self.entries())))
        shutil.rmtree(vp / "build")
        self.assertEqual(self.check(), (0, []))
        pl = self.work / "gpu/venus/pylib"
        old = flip(pl / "yaml/__init__.py")
        self.assertTrue(any("pylib" in w for w in self.check()[1]))
        (pl / "yaml/__init__.py").write_bytes(old)
        flip(self.work / "gpu/venus/src/dl/mesa-26.3.1.tar.xz")
        self.assertTrue(any("sha256" in w for w in self.check()[1]))

    def test_older_package_left_by_collect_is_moved_aside(self):
        """--collect never removes files: a pkgrel bump would leave the old package next to the new one."""
        self.assertEqual(self.build(), 0)
        out = self.work / self.M.OUT
        stale = out / "psl-gpu-venus-26.3.1-0-aarch64.pkg.tar.xz"
        stale.write_bytes(b"older package")
        self.assertEqual(self.check()[0], 1)
        flip(self.here / "pkg/PKGBUILD")
        self.assertEqual(self.build(), 0)
        self.assertEqual(self.check(), (0, []))
        self.assertFalse(stale.exists())
        kept = list(out.glob("old-*/" + stale.name))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_bytes(), b"older package")

    def test_sums_must_match_collected_files(self):
        self.assertEqual(self.build(), 0)
        out = self.work / self.M.OUT
        flip(out / "vkshare-probe")
        self.assertTrue(any("vkshare-probe" in w for w in self.M.sums_problems(self.work)))

    def test_inputs_changing_during_the_job_leave_no_record(self):
        def fake_run(cmd, work):
            self.collect()
            flip(self.here / "pkg/PKGBUILD")
            return 0
        with quiet(), mock.patch.object(self.M, "run", fake_run):
            self.assertEqual(self.M.build(self.work, self.entries()), 1)
        self.assertFalse((self.work / self.M.OUT / self.M.STAMP).exists())


@unittest.skipUnless((VDIR / "venus-inputs.py").is_file(), "no simulator/gpu/venus/venus-inputs.py")
class QemuVirgl(_Work):
    """venus-qemu: build-vivian-qemu.py --check, plus the libvirglrenderer the binary was built against."""

    def setUp(self):
        super().setUp()
        self.root = self.work / "gpu/venus"
        for r in ("prefix/lib/libvirglrenderer.1.dylib", "prefix/lib/pkgconfig/virglrenderer.pc",
                  "prefix/include/virgl/virglrenderer.h", "prefix/bin/" + self.VI.QEMU_OUT):
            (self.root / r).parent.mkdir(parents=True, exist_ok=True)
            (self.root / r).write_bytes(r.encode())
        self.vivian_check_rc = 0
        self.calls = []

    def run_fake(self, cmd):
        self.calls.append(cmd[2:])
        return self.vivian_check_rc if "--check" in cmd else 0

    def q(self, check):
        with quiet(), mock.patch.dict(os.environ, {"PSL_VENUS_ROOT": str(self.root)}):
            return self.VI.qemu(self.work, check, 4, run=self.run_fake)

    def test_dylib_header_or_binary_change_means_rebuild(self):
        self.assertEqual(self.q(True), 1)                   # no record yet
        self.assertEqual(self.q(False), 0)
        self.assertEqual(self.calls[-1], ["--jobs", "4"])
        self.assertEqual(self.q(True), 0)
        for r in ("prefix/lib/libvirglrenderer.1.dylib", "prefix/include/virgl/virglrenderer.h",
                  "prefix/lib/pkgconfig/virglrenderer.pc", "prefix/bin/" + self.VI.QEMU_OUT):
            old = flip(self.root / r)
            self.assertEqual(self.q(True), 1, r)
            (self.root / r).write_bytes(old)
            self.assertEqual(self.q(True), 0, r)

    def test_vivian_check_failure_is_a_rebuild(self):
        self.assertEqual(self.q(False), 0)
        self.vivian_check_rc = 1
        self.assertEqual(self.q(True), 1)

    def test_failed_build_leaves_no_record(self):
        self.assertEqual(self.q(False), 0)
        with quiet(), mock.patch.dict(os.environ, {"PSL_VENUS_ROOT": str(self.root)}):
            self.assertEqual(self.VI.qemu(self.work, False, 4, run=lambda c: 2), 2)
        self.assertFalse((self.root / self.VI.QEMU_SIDE).exists())


if __name__ == "__main__":
    unittest.main()
