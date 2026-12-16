#!/bin/zsh
set -eu
cd "${0:A:h}"
source tools/prepare.zsh
echo "正在检查菜单、离线词典和学习进度…"
.venv/bin/python main.py --self-test
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m pip install 'pyinstaller>=6.14,<7'
target="$PWD/dist/WordBar.app"
if [[ -e "$target" || -e "$PWD/dist/WordBar" ]]; then
  echo "dist 里已有 WordBar，请先将上一次的构建移出 dist 再重新运行。"
  exit 1
fi
.venv/bin/python -m PyInstaller --windowed --onedir --name WordBar \
  --osx-bundle-identifier local.wordbar.study --add-data "data:data" \
  --hidden-import=rumps.events --hidden-import=PyObjCTools.AppHelper main.py
"$target/Contents/MacOS/WordBar" --self-test
echo "构建成功。可将 WordBar.app 拖入应用程序文件夹，然后双击运行。"
/usr/bin/open -R "$target"
