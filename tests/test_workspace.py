"""Exercise the build mirror without using real firmware or a developer's build."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "repo"
        self.build = self.root.parent / "build"
        self.source = self.root / "stages/stageB"
        self.source.mkdir(parents=True)
        (self.root / "tools").mkdir()
        shutil.copy(Path(__file__).resolve().parents[1] / "tools/workspace.py", self.root / "tools")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.src = self.source / "file"
        self.src.write_text("original")
        self.dst = self.build / "work/stageb-qemu/file"

    def invoke(self, action="prepare", ok=True):
        result = subprocess.run([sys.executable, "tools/workspace.py", action],
                                cwd=self.root, capture_output=True,
                                env=dict(os.environ, PSL_BUILD_DIR=str(self.build)))
        self.assertEqual(result.returncode == 0, ok, result.stderr)

    def test_refresh_and_removal(self):
        self.invoke()
        self.src.write_text("changed")
        self.invoke("check", False)
        self.assertEqual(self.dst.read_text(), "original")
        self.invoke()
        self.assertEqual(self.dst.read_text(), "changed")
        output = self.dst.with_name("private")
        output.write_text("keep")
        self.src.unlink()
        self.invoke()
        self.assertFalse(self.dst.exists())
        self.assertEqual(output.read_text(), "keep")

    def test_conflict(self):
        self.invoke()
        self.dst.write_text("local edit")
        self.invoke(ok=False)
        self.assertEqual(self.dst.read_text(), "local edit")
        self.assertEqual(self.src.read_text(), "original")

    def test_link_escape(self):
        self.dst.parent.parent.mkdir(parents=True)
        self.dst.parent.symlink_to(self.root)
        self.invoke(ok=False)
        self.assertFalse((self.root / "file").exists())


if __name__ == "__main__":
    unittest.main()
