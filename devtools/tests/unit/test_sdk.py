"""把 sdk/tests/unit-test.py（SDK 的纯函数测试：锁、包集合哈希、uid 映射、sdk run 参数、clean 的选择，
不起容器、不碰 stageA）挂进 tests/unit：`python3 -m unittest discover -s tests/unit` 和 psl selftest 的
unit 步骤会一起跑它。"""
import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / "sdk" / "tests" / "unit-test.py"
_SPEC = importlib.util.spec_from_file_location("psl_sdk_unit_test", str(_PATH))
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)


def load_tests(loader, tests, pattern):
    return loader.loadTestsFromModule(_MOD)
