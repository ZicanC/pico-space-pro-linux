"""evidence：证据记录的格式（状态怎么计数、失败落在哪一段、自洽检查）、版本和输入的采集、报告。
不需要 docker 或虚拟机。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import common as C  # noqa: E402
from psl import evidence as E  # noqa: E402

VERSIONS = {"devtools": {"version": "0", "commit": "abc", "dirty": False}, "kernel": {"release": "6.12"},
            "model": {"qemu_image": "m:1", "devices": ["dev,a=b"]}, "drivers": {"commit": "56c4bbf", "from": "x"},
            "images": {}}
INPUTS = {"digests": {"a": "0" * 64, "missing": None}, "pattern": None}
MODE = {"backend": "b", "link": "bypass", "size": [4, 4], "refresh_hz_nominal": 72, "path": "window", "capture": "c"}


def stages(*status):
    segs = ["platform", "transport", "compositor", "image"]
    return [E.stage("s%d" % i, segs[i % 4], "t%d" % i, "预期 %d" % i, st, "实际" if st in ("PASS", "FAIL") else "")
            for i, st in enumerate(status)]


def record(sts, steps=(), skipped=(), **kw):
    return E.make_record("selftest", "20261211-000000-selftest", versions=VERSIONS, inputs=INPUTS, mode=MODE,
                         stages=sts, steps=steps, skipped=skipped, repro=["tools/workspace.py psl selftest"],
                         now=0, **kw)


class RecordTest(unittest.TestCase):
    def test_all_pass_is_complete(self):
        r = record(stages("PASS", "PASS"))
        self.assertEqual((r["result"], r["complete"], r["failed_stage"]), ("PASS", True, None))
        self.assertEqual(E.validate(r), [])

    def test_pending_and_skip_never_count_as_pass(self):
        r = record(stages("PASS", "PENDING", "SKIP"), skipped=["s1：待接入", "s2：缺镜像"])
        self.assertEqual(r["counts"], {"pass": 1, "fail": 0, "skip": 1, "pending": 1})
        self.assertEqual((r["result"], r["complete"]), ("PASS", False))
        self.assertIn("不算通过", E.headline(r))
        self.assertEqual(E.validate(r), [])

    def test_nothing_executed_is_not_pass(self):
        r = record(stages("PENDING", "PENDING"), skipped=["都待接入"])
        self.assertEqual((r["result"], r["complete"]), ("NONE", False))
        self.assertEqual(E.validate(r), [])

    def test_first_failure_names_the_segment(self):
        r = record(stages("PASS", "FAIL", "NOT_RUN", "NOT_RUN"))
        self.assertEqual((r["result"], r["failed_stage"], r["failed_segment"]), ("FAIL", "s1", "transport"))
        self.assertIn("通信 段的 s1", E.headline(r))
        r = record(stages("PASS", "PASS", "PASS", "FAIL"))
        self.assertEqual(r["failed_segment"], "image")
        r = record(stages("PASS", "PASS", "FAIL", "FAIL"))
        self.assertEqual(r["failed_segment"], "compositor")       # 第一处

    def test_step_failure_without_stage(self):
        r = record(stages("PASS"), steps=[{"name": "unit", "title": "单元测试", "status": "FAIL", "seconds": 1,
                                           "detail": "x"}])
        self.assertEqual((r["result"], r["failed_stage"]), ("FAIL", None))
        self.assertIn("检查点以外", E.headline(r))

    def test_settle(self):
        sts = stages("NOT_RUN", "NOT_RUN", "NOT_RUN", "PENDING")
        E.settle(sts, ["s0"], "s1", {"s0": "好"}, "炸了")
        self.assertEqual([s["status"] for s in sts], ["PASS", "FAIL", "NOT_RUN", "PENDING"])
        self.assertEqual((sts[0]["actual"], sts[1]["actual"]), ("好", "炸了"))
        sts = stages("NOT_RUN", "NOT_RUN")
        E.settle(sts, ["s0", "s1"], None, {})
        self.assertEqual([s["status"] for s in sts], ["PASS", "PASS"])

    def test_bad_stage_arguments(self):
        with self.assertRaises(ValueError):
            E.stage("a", "nowhere", "t", "e")
        with self.assertRaises(ValueError):
            E.stage("a", "image", "t", "e", "OK")


class ValidateTest(unittest.TestCase):
    def test_detects_tampering(self):
        r = record(stages("PASS", "PENDING"), skipped=["x"])
        for mutate, word in (
                (lambda x: x.update(complete=True), "complete"),
                (lambda x: x.update(result="FAIL"), "result"),
                (lambda x: x["counts"].update({"pass": 2}), "counts"),
                (lambda x: x.update(skipped=[]), "skipped"),
                (lambda x: x.update(repro=[]), "复现"),
                (lambda x: x.update(failed_segment="image"), "failed_stage"),
                (lambda x: x["stages"][0].update(actual=""), "实际结果"),
                (lambda x: x["stages"][0].update(expected=""), "预期"),
                (lambda x: x["inputs"]["digests"].update(a="xyz"), "sha256"),
                (lambda x: x.update(schema="other/9"), "schema"),
                (lambda x: x.pop("mode"), "缺字段"),
                (lambda x: x.update(log=str(Path.home() / "x.log")), "家目录")):
            c = json.loads(json.dumps(r))
            mutate(c)
            bad = E.validate(c)
            self.assertTrue(any(word in b for b in bad), (word, bad))

    def test_save_refuses_inconsistent(self):
        r = record(stages("PASS"))
        r["complete"] = False
        r["counts"]["pass"] = 5
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(C.PslError):
                E.save(r, Path(d))
            self.assertEqual(list(Path(d).iterdir()), [])


class StoreTest(unittest.TestCase):
    def test_save_load_list_render(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            r = record(stages("PASS", "FAIL", "NOT_RUN", "PENDING"), skipped=["s3：待接入"],
                       steps=[{"name": "e2e", "title": "端到端", "status": "FAIL", "seconds": 3.0, "detail": "坏了"}])
            p = E.save(r, root)
            self.assertEqual(p, root / r["run_id"] / "record.json")
            self.assertEqual(E.load(r["run_id"], root), r)
            self.assertEqual(E.load("latest", root), r)
            self.assertEqual(E.load(str(p), root), r)
            self.assertEqual(E.list_runs(root), [r["run_id"]])
            self.assertEqual(E.new_run_id("selftest", root, now=0), "19700101-000000-selftest")
            (root / "19700101-000000-selftest").mkdir()
            self.assertEqual(E.new_run_id("selftest", root, now=0), "19700101-000000-selftest-2")
            text = E.render(r)
            for must in ("FAIL", "通信", "图像处理", "预期 1", "56c4bbf", "tools/workspace.py psl selftest",
                         "没有执行的（不算通过）", "合成测试通过", "bypass"):
                self.assertIn(must, text)
            with self.assertRaises(C.PslError):
                E.load("nope", root)

    def test_load_latest_empty(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(C.PslError):
                E.load("latest", Path(d))


class CollectTest(unittest.TestCase):
    def test_versions_from_export_dir(self):
        with tempfile.TemporaryDirectory() as d:
            w = Path(d)
            exp = w / "stageb-qemu" / "out" / "export" / "emu"
            exp.mkdir(parents=True)
            (exp / "Image").write_bytes(b"kernel")
            (exp / "kernelrelease").write_text("6.12.58-x\n")
            (exp / "config-6.12.58-x").write_text("CONFIG_X=y\n")
            (exp / "SHA256SUMS").write_text("0  a.ko\n")
            (exp / "modules.list").write_text("a\n")
            (exp / "EXPORT-INFO.txt").write_text("variant=emu\nbuilt_utc=2026-01-01T00:00:00Z\nimage_sha256=ff\n")
            (w / "stageb-qemu" / "scripts").mkdir()
            (w / "stageb-qemu" / "scripts" / "b10k-build.sh").write_text("COMMIT=${PSL_ARCHIVE_COMMIT:-56c4bbf}\n")
            be = {"name": "m", "kernel": "stageb-qemu/out/export/emu/Image", "kernel_modules": "x/mods",
                  "qemu_image": "img:1", "qemu_binary": "/q", "qemu_args": ["-device", "dev,a=b", "-device", "gpu"]}
            with mock.patch.object(C, "WORK", w):
                v = E.collect_versions(be, docker=False)
                self.assertEqual(v["kernel"]["release"], "6.12.58-x")
                self.assertEqual(v["kernel"]["variant"], "emu")
                self.assertEqual(v["kernel"]["image_sha256"], C.sha256_file(exp / "Image"))
                self.assertEqual(v["kernel"]["image_sha256_recorded"], "ff")
                self.assertIsNotNone(v["kernel"]["config_sha256"])
                self.assertEqual(v["drivers"]["commit"], "56c4bbf")
                self.assertIn("b10k-build.sh", v["drivers"]["from"])
                self.assertEqual(v["model"], {"qemu_image": "img:1", "qemu_image_id": None, "qemu_binary": "/q",
                                              "devices": ["dev,a=b", "gpu"]})
                self.assertEqual(len(v["backend"]["descriptor_sha256"]), 64)
                # 导出目录自己记了驱动提交时以它为准
                (exp / "EXPORT-INFO.txt").write_text("driver_commit=1234567\n")
                self.assertEqual(E.driver_source(w), {"commit": "1234567", "from": "EXPORT-INFO.txt"})
            self.assertEqual(E.driver_source(w / "nowhere"), {"commit": None, "from": None})   # 不猜

    def test_inputs_and_mode(self):
        with tempfile.TemporaryDirectory() as d:
            w = Path(d)
            (w / "p").mkdir()
            (w / "p" / "t.current").write_text("t-1.pkg.tar.zst\n")
            (w / "p" / "t-1.pkg.tar.zst").write_bytes(b"pkg")
            be = {"name": "m", "selftest": {"display": {"client": ["c"], "size": [8, 4], "viewports": [],
                                                       "test_package": "p/t.current"}}}
            with mock.patch.object(C, "WORK", w):
                i = E.collect_inputs(be)
            self.assertEqual(i["digests"]["test_package:t-1.pkg.tar.zst"], C.sha256_file(w / "p" / "t-1.pkg.tar.zst"))
            self.assertEqual(i["pattern"]["size"], [8, 4])
            m = E.mode_of(be)
            self.assertEqual((m["link"], m["size"], m["path"], m["refresh_hz_nominal"]), ("bypass", [8, 4], "window", 72))
            self.assertIn("screendump", m["capture"])
            self.assertIsNone(E.mode_of({"name": "none"})["link"])
            self.assertIsNone(E.collect_inputs(None)["pattern"])


if __name__ == "__main__":
    unittest.main()
