#!/bin/zsh
set -eu
cd "${0:A:h}"
source tools/prepare.zsh
echo "请在 macOS 菜单栏中使用 WordBar。退出前请保留此终端窗口。"
exec .venv/bin/python main.py
