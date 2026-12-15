"""simulator/gpu/venus/profile-gpu.py (the segment-timing run on Venus / Lavapipe): gpu-check.json names the QEMU
binary the wrapper actually ran, including a PSL_VENUS_QEMU override (the old/new alternation, apout/measure.sh)."""
import hashlib
import importlib.util
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
VDIR = ROOT / "simulator" / "gpu" / "venus"
_spec = importlib.util.spec_from_file_location("profile_gpu", VDIR / "profile-gpu.py")
PG = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(PG)


class ExecutedQemuTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.old_work, PG.WORK = PG.WORK, self.work
        self.prefix = self.work / PG.VENUS_QEMU
        self.prefix.parent.mkdir(parents=True)
        self.prefix.write_bytes(b"new qemu")

    def tearDown(self):
        PG.WORK = self.old_work
        self.tmp.cleanup()

    def test_default_is_the_prefix_binary(self):
        q = PG.executed_qemu({})
        self.assertEqual(q, {"path": PG.VENUS_QEMU, "sha256": hashlib.sha256(b"new qemu").hexdigest(),
                             "via": "prefix", "not_run": None})
        self.assertEqual(PG.executed_qemu({"PSL_VENUS_QEMU": ""})["via"], "prefix")   # the wrapper's ${:-}

    def test_override(self):
        alt = self.work / "m511e-old" / "qemu-system-aarch64-vivian"
        alt.parent.mkdir()
        alt.write_bytes(b"old qemu")
        q = PG.executed_qemu({"PSL_VENUS_QEMU": str(alt)})
        self.assertEqual(q["via"], "PSL_VENUS_QEMU")
        self.assertEqual(q["path"], str(alt.resolve()))
        self.assertEqual(q["sha256"], hashlib.sha256(b"old qemu").hexdigest())
        self.assertEqual(q["not_run"], PG.VENUS_QEMU)
        self.assertIsNone(PG.executed_qemu({"PSL_VENUS_QEMU": str(alt) + ".missing"})["sha256"])

    def test_same_default_as_the_wrapper(self):
        # qemu-vivian-venus.sh execs ${PSL_VENUS_QEMU:-$WORK/<this path>}
        sh = (VDIR / "qemu-vivian-venus.sh").read_text()
        m = re.search(r'exec "\$\{PSL_VENUS_QEMU:-\$WORK/([^}]+)\}"', sh)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), PG.VENUS_QEMU)


if __name__ == "__main__":
    unittest.main()
