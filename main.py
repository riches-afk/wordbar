"""WordBar macOS entry point."""
from pathlib import Path
from logging.handlers import RotatingFileHandler
import fcntl
import logging
import sys


def main():
    if sys.platform != "darwin":
        raise SystemExit("WordBar 需要 macOS。可用 python3 -m unittest discover -s tests 测试学习功能。")
    from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
    NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    from wordbar import mac
    from wordbar.words import ROOT
    from wordbar.study import Study
    from wordbar.app import WordBar
    base = Path.home() / "Library/Application Support/WordBar"
    base.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, handlers=[
        RotatingFileHandler(base / "app.log", maxBytes=400000, backupCount=1, encoding="utf-8")
    ], format="%(asctime)s %(levelname)s %(message)s")
    if "--self-test" in sys.argv:
        from wordbar.words import read_list
        study = Study(":memory:")
        study.import_words("示例", read_list(ROOT / "data/sample.txt").words)
        app = WordBar(study)
        assert app.title == "reluctant"
        assert app.lexicon.lookup("abandon").zh
        app._mark("known")
        app._render()
        assert app.title == "abandon"
        app.study.undo()
        app._render()
        assert app.title == "reluctant"
        app._quit()
        print("WordBar macOS menu smoke test passed.")
        return
    with (base / "instance.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            mac.alert("WordBar 已在运行", "请点击菜单栏中的单词。")
            return
        try:
            app = WordBar(Study(base / "learning.db"))
            app.run()
        except Exception as exc:
            logging.exception("Could not start")
            mac.alert("WordBar 启动失败", f"{exc}\n\n诊断日志位于 {base / 'app.log'}")
            raise


if __name__ == "__main__":
    main()
