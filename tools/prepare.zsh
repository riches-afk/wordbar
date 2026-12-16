# Shared by both Finder launchers. Keep the environment separate from user Python.
set -eu
if [[ "$OSTYPE" != darwin* ]]; then
  echo "WordBar 需要 macOS。"
  exit 1
fi
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
PY=""
for candidate in python3 python3.13 python3.12 python3.11 python3.10 python3.14; do
  if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; assert (3,10) <= sys.version_info[:2] <= (3,14)' >/dev/null 2>&1; then
    PY="$candidate"
    break
  fi
done
if [[ -z "$PY" ]]; then
  echo "请先安装 Python 3.10–3.14（建议 3.12 或 3.13），再重新运行。"
  echo "https://www.python.org/downloads/macos/"
  exit 1
fi
if [[ ! -x .venv/bin/python ]]; then
  "$PY" -m venv .venv
fi
export PIP_DISABLE_PIP_VERSION_CHECK=1
if ! .venv/bin/python -c 'import rumps; assert rumps.__version__ == "0.4.0"' 2>/dev/null; then
  echo "首次运行正在安装菜单组件，请保持联网。"
  .venv/bin/python -m pip install -r requirements.txt
fi
if [[ ! -f data/stardict.db && ! -f data/ecdict.db ]]; then
  echo "未找到离线词典。请把解压后的 stardict.db 或 ecdict.db 放入 data 目录。"
  exit 1
fi
