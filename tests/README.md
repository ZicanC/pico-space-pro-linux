# tests

测试与验证记录。每项硬件测试记录：日期、固件版本、步骤、结果、证据（脱敏后的日志或照片）。

**现状（2026-12-15）：** 还没有真机，所以这里还没有硬件测试记录。目前只有 `tools/workspace.py` 的单元测试，从仓库根运行：`python3 -m unittest tests.test_workspace`（3 项）。

各模块的测试在各自目录里，本地的汇总入口是 `tools/workspace.py psl test all`（见 [devtools/](../devtools/README.md)）。有真机以后（M6），硬件测试记录按上面的格式放在这里。
