#!/usr/bin/env bash
# Deliberately disable the old rsync --delete entry point.
echo '旧的 work → Git 同步已停用。请直接编辑主仓库，运行 tools/workspace.py prepare 生成构建副本。' >&2
exit 2
