"""simulator/gpu/venus/kernel-build.py (M5.10, psl build system steps venus-kernel-emu / venus-kernel-hmd):
the input record is strict (any changed, added, removed or missing input means "rebuild") and only the export can be
redone without a VM job."""
import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]           # checkout or build copy: both have simulator/gpu/venus/
SCRIPT = ROOT / "simulator" / "gpu" / "venus" / "kernel-build.py"


def load():
    spec = importlib.util.spec_from_file_location("venus_kernel_build", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class _Tree(unittest.TestCase):
    """A WORK with every input of both variants (no tests of its own)."""

    def setUp(self):
        self.K = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        for variant in ("emu", "emu-hmd"):
            rec = self.work / self.K.KE.RECORD[variant]
            rec.mkdir(parents=True)
            for f in self.K.RECORD_FILES:
                (rec / f).write_text("%s %s\n" % (variant, f))
        hmd = self.work / self.K.HMD_PATCHES
        hmd.mkdir(parents=True)
        (hmd / "0001-hmd.patch").write_text("hmd patch\n")
        (hmd / "SOURCE.txt").write_text("not a patch\n")
        pd = self.work / "simulator/gpu/venus/patches"
        pd.mkdir(parents=True)
        for n in ("linux-6.12.58-0001-a.patch", "linux-6.12.58-0002-b.patch", "mesa-26.3.1-0001-x.patch",
                  "qemu-0001-y.patch"):
            (pd / n).write_text(n + "\n")
        (self.work / "simulator/gpu/venus/kernel-emu-job.sh").write_text("#!/bin/bash\n")
        (self.work / "stageA/cache/kernel").mkdir(parents=True)
        (self.work / "stageA/cache/kernel/linux-6.12.58.tar.xz").write_bytes(b"tarball")
        (self.work / "devtools/builder").mkdir(parents=True)
        (self.work / "devtools/builder/base.json").write_text("{}\n")
        (self.work / "devtools/builder/packages.lock").write_text("lock\n")
        self.export_state = ([], [])                  # (problems, stale files) of kernel-export.py --check

    def tearDown(self):
        self.tmp.cleanup()

    def export(self, work, variant):
        return self.export_state

    def built(self, variant):
        """State right after a successful build: Image plus the record kernel-build.py writes."""
        out = self.K.out_dir(self.work, variant)
        out.mkdir(parents=True, exist_ok=True)
        (out / "Image").write_bytes(b"image " + variant.encode())
        (out / self.K.STAMP).write_text("\n".join(self.K.inputs(self.work, variant) + [self.K.image_line(out)]) + "\n")

    def check(self, variant):
        return self.K.check(self.work, variant, export=self.export)


@unittest.skipUnless(SCRIPT.is_file(), "no simulator/gpu/venus/kernel-build.py next to devtools/")
class KernelBuildRecord(_Tree):

    def test_inputs_cover_what_the_job_reads(self):
        for variant in ("emu", "emu-hmd"):
            paths = self.K.input_paths(self.work, variant)
            rec = self.K.KE.RECORD[variant]
            for f in ("config", "Kconfig.stageb", "Module.symvers", "kernelrelease"):
                self.assertIn("%s/%s" % (rec, f), paths)
            for f in ("simulator/gpu/venus/patches/linux-6.12.58-0001-a.patch",
                      "simulator/gpu/venus/patches/linux-6.12.58-0002-b.patch", "simulator/gpu/venus/kernel-emu-job.sh",
                      "stageA/cache/kernel/linux-6.12.58.tar.xz", "devtools/builder/packages.lock"):
                self.assertIn(f, paths)
            self.assertFalse([p for p in paths if "mesa-" in p or "qemu-" in p or p.endswith("SOURCE.txt")])
        self.assertIn("%s/0001-hmd.patch" % self.K.HMD_PATCHES, self.K.input_paths(self.work, "emu-hmd"))
        self.assertNotIn("%s/0001-hmd.patch" % self.K.HMD_PATCHES, self.K.input_paths(self.work, "emu"))
        self.assertTrue(self.K.inputs(self.work, "emu-hmd")[-1].endswith("kernel-emu-job.sh emu-hmd"))

    def test_up_to_date(self):
        for variant in ("emu", "emu-hmd"):
            self.built(variant)
            self.assertEqual(self.check(variant), (0, []))

    def test_no_record_means_rebuild(self):
        self.built("emu")
        (self.K.out_dir(self.work, "emu") / self.K.STAMP).unlink()
        rc, why = self.check("emu")
        self.assertEqual(rc, 1)
        self.assertIn("BUILD-INPUTS.txt", why[0])

    def test_any_changed_input_means_rebuild(self):
        for variant in ("emu", "emu-hmd"):
            self.built(variant)
            for rel in self.K.input_paths(self.work, variant):
                p = self.work / rel
                old = p.read_bytes()
                p.write_bytes(old[:-1] + bytes([old[-1] ^ 1]))          # one byte, same size
                rc, why = self.check(variant)
                self.assertEqual(rc, 1, rel)
                self.assertTrue(any(rel in w for w in why), (rel, why))
                p.write_bytes(old)
                self.assertEqual(self.check(variant), (0, []), rel)

    def test_added_removed_or_missing_input_means_rebuild(self):
        self.built("emu-hmd")
        pd = self.work / "simulator/gpu/venus/patches"
        (pd / "linux-6.12.58-0003-c.patch").write_text("new\n")
        self.assertEqual(self.check("emu-hmd")[0], 1)
        (pd / "linux-6.12.58-0003-c.patch").unlink()
        self.assertEqual(self.check("emu-hmd")[0], 0)
        (pd / "linux-6.12.58-0002-b.patch").unlink()
        rc, why = self.check("emu-hmd")
        self.assertEqual(rc, 1)
        self.assertTrue(any("输入没了" in w and "0002-b" in w for w in why))
        (pd / "linux-6.12.58-0002-b.patch").write_text("linux-6.12.58-0002-b.patch\n")
        (self.work / self.K.HMD_PATCHES / "0002-more.patch").write_text("x\n")
        self.assertEqual(self.check("emu-hmd")[0], 1)
        (self.work / self.K.HMD_PATCHES / "0002-more.patch").unlink()
        self.assertEqual(self.check("emu-hmd")[0], 0)
        tb = self.work / "stageA/cache/kernel/linux-6.12.58.tar.xz"
        tb.unlink()
        rc, why = self.check("emu-hmd")
        self.assertEqual(rc, 1)
        self.assertTrue(any("missing  stageA/cache/kernel/linux-6.12.58.tar.xz" in w for w in why))

    def test_replaced_image_means_rebuild(self):
        self.built("emu")
        (self.K.out_dir(self.work, "emu") / "Image").write_bytes(b"something else")
        rc, why = self.check("emu")
        self.assertEqual(rc, 1)
        self.assertIn("Image", why[-1])

    def test_stale_export_only_needs_no_vm(self):
        self.built("emu")
        self.export_state = ([], ["EXPORT-INFO.txt", "SHA256SUMS"])
        rc, why = self.check("emu")
        self.assertEqual(rc, self.K.EXPORT_ONLY)
        self.assertIn("kernel-export.py emu --check", why[0])
        self.assertIn("SHA256SUMS", why[0])

    def test_export_refusal_means_rebuild(self):
        # kernel-export.py would refuse (a job output lost or edited, a stricter rule): re-exporting cannot fix that
        self.built("emu")
        self.export_state = (["没有 gpu/venus/kernel-emu/build-info.txt"], [])
        rc, why = self.check("emu")
        self.assertEqual(rc, 1)
        self.assertIn("build-info.txt", why[0])

    def test_record_from_the_other_variant_does_not_match(self):
        self.built("emu")
        out_hmd = self.K.out_dir(self.work, "emu-hmd")
        out_hmd.mkdir(parents=True)
        (out_hmd / "Image").write_bytes(b"image emu")
        (out_hmd / self.K.STAMP).write_text((self.K.out_dir(self.work, "emu") / self.K.STAMP).read_text())
        self.assertEqual(self.check("emu-hmd")[0], 1)


@unittest.skipUnless(SCRIPT.is_file(), "no simulator/gpu/venus/kernel-build.py next to devtools/")
class KernelBuildRun(_Tree):
    """build(): the record is removed before a VM job and written only after job, export and --check succeeded with
    unchanged inputs; an export-only run that still fails falls back to the VM job."""

    def go(self, check_rc, job_rc=0, export_rcs=(0,), job_effect=None, force=False):
        """Run build("emu") with check() and every command stubbed; returns (rc, commands run, record at job time)."""
        out = self.K.out_dir(self.work, "emu")
        calls, at_job = [], []
        export_rcs = list(export_rcs)

        def run(cmd, work):
            calls.append("job" if "builder" in cmd else ("export-check" if "--check" in cmd else "export"))
            if calls[-1] == "job":
                at_job.append((out / self.K.STAMP).is_file())
                (out / "Image").write_bytes(b"new image")
                if job_effect:
                    job_effect()
                return job_rc
            return export_rcs.pop(0) if len(export_rcs) > 1 else export_rcs[0]
        with mock.patch.object(self.K, "check", lambda w, v: (check_rc, ["why"] if check_rc else [])), \
                mock.patch.object(self.K, "run", run), contextlib.redirect_stdout(io.StringIO()):
            rc = self.K.build(self.work, "emu", force=force)
        return rc, calls, at_job

    def stamp(self):
        p = self.K.out_dir(self.work, "emu") / self.K.STAMP
        return p.read_text().splitlines() if p.is_file() else None

    def test_up_to_date_runs_nothing(self):
        self.built("emu")
        before = self.stamp()
        self.assertEqual(self.go(0), (0, [], []))
        self.assertEqual(self.stamp(), before)

    def test_vm_build_writes_record_after_success(self):
        self.built("emu")
        rc, calls, at_job = self.go(1)
        self.assertEqual((rc, calls, at_job), (0, ["job", "export", "export-check"], [False]))
        out = self.K.out_dir(self.work, "emu")
        self.assertEqual(self.stamp(), self.K.inputs(self.work, "emu") + [self.K.image_line(out)])
        self.assertIn(self.K.KE.sha(out / "Image"), self.stamp()[-1])

    def test_force_runs_the_job_when_up_to_date(self):
        self.built("emu")
        self.assertEqual(self.go(0, force=True)[1], ["job", "export", "export-check"])

    def test_failed_job_leaves_no_record(self):
        self.built("emu")
        self.assertEqual(self.go(1, job_rc=1)[:2], (1, ["job"]))
        self.assertIsNone(self.stamp())

    def test_failed_export_after_job_leaves_no_record(self):
        self.built("emu")
        self.assertEqual(self.go(1, export_rcs=(1,))[:2], (1, ["job", "export"]))
        self.assertIsNone(self.stamp())
        self.built("emu")
        self.assertEqual(self.go(1, export_rcs=(0, 1))[:2], (1, ["job", "export", "export-check"]))
        self.assertIsNone(self.stamp())

    def test_input_changed_during_job_leaves_no_record(self):
        self.built("emu")
        tb = self.work / "stageA/cache/kernel/linux-6.12.58.tar.xz"
        rc, calls, _ = self.go(1, job_effect=lambda: tb.write_bytes(b"other tarball"))
        self.assertEqual(rc, 1)
        self.assertIsNone(self.stamp())

    def test_export_only_needs_no_job(self):
        self.built("emu")
        rc, calls, _ = self.go(self.K.EXPORT_ONLY)
        self.assertEqual((rc, calls), (0, ["export", "export-check"]))
        self.assertEqual(self.stamp()[:-1], self.K.inputs(self.work, "emu"))

    def test_failed_export_only_falls_back_to_the_job(self):
        self.built("emu")
        rc, calls, at_job = self.go(self.K.EXPORT_ONLY, export_rcs=(1, 0, 0))
        self.assertEqual((rc, calls, at_job), (0, ["export", "job", "export", "export-check"], [False]))
        self.assertIn(self.K.KE.sha(self.K.out_dir(self.work, "emu") / "Image"), self.stamp()[-1])


if __name__ == "__main__":
    unittest.main()
