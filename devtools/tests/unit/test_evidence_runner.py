"""evidence.collect_versions asks Docker only when the emulator runs in Docker (M5.8/M5.9)."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from psl import common as C  # noqa: E402
from psl import emu  # noqa: E402
from psl import evidence as E  # noqa: E402


class DockerFollowsRunner(unittest.TestCase):
    def run_with(self, runner, **kw):
        with mock.patch.object(emu, "default_runner", return_value=runner), \
                mock.patch.object(C, "image_id", return_value="sha256:x") as img:
            v = E.collect_versions({"name": "t", "qemu_image": "img:1"}, **kw)
        return v, img

    def test_native_runner_does_not_ask_docker(self):
        v, img = self.run_with("native")
        img.assert_not_called()
        self.assertIsNone(v["model"]["qemu_image_id"])
        self.assertIsNone(v["images"]["sdk_image"])

    def test_docker_runner_asks_docker(self):
        v, img = self.run_with("docker")
        self.assertTrue(img.called)
        self.assertEqual(v["model"]["qemu_image_id"], "sha256:x")

    def test_explicit_argument_wins(self):
        _, img = self.run_with("docker", docker=False)
        img.assert_not_called()


if __name__ == "__main__":
    unittest.main()
