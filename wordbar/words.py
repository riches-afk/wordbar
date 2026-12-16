"""Word lists, offline dictionary and compact status-bar text. No macOS dependencies."""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import sqlite3
import unicodedata

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class ImportList:
    words: list[str]
    lines: int
    blanks: int

    @property
    def duplicates(self):
        return self.lines - self.blanks - len(self.words)


def parse(text):
    unique = {}
    blanks = 0
    lines = text.removeprefix("\ufeff").splitlines()
    for number, raw in enumerate(lines, start=1):
        word = unicodedata.normalize("NFC", " ".join(raw.split()))
        if not word:
            blanks += 1
        elif len(word) > 256 or any(unicodedata.category(c) == 'Cc' for c in word):
            raise ValueError(f"第 {number} 行含有控制字符或超过 256 个字符，请检查文件。")
        else:
            unique.setdefault(word.casefold(), word)
    if not unique:
        raise ValueError("没有可导入的内容。请每行填写一个单词或词组。")
    return ImportList(list(unique.values()), len(lines), blanks)


def read_list(path):
    try:
        return parse(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError as error:
        raise ValueError("请将词表另存为 UTF-8 编码的 TXT 文件。") from error


@dataclass(frozen=True)
class Entry:
    sound: str = ""
    zh: str = ""
    en: str = ""
    system: str = ""
    exchange: str = ""

    @property
    def gloss(self):
        return self.zh or self.system or self.en or "暂未收录，可在系统词典中查询"


class Dictionary:
    def __init__(self, path=None, fallback=lambda word: ""):
        if path is None:
            release = ROOT / "data/stardict.db"
            path = release if release.is_file() else ROOT / "data/ecdict.db"
        path = Path(path).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"未找到词典 {path}。请将解压后的 stardict.db 放入 data 目录。")
        self.path = path
        self.db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            self._prepare_dictionary()
        except (sqlite3.DatabaseError, ValueError) as exc:
            self.db.close()
            raise ValueError(f"无法读取词典 {path.name}。请使用解压后的 ECDICT SQLite 文件。\n{exc}") from exc
        self.fallback = fallback

    def _prepare_dictionary(self):
        # The release and the CSV-built dictionary use different table names.
        required = {"word", "phonetic", "translation", "definition"}
        for table in ("dict", "stardict"):
            columns = {r[1].lower() for r in self.db.execute(f"PRAGMA main.table_info({table})")}
            if not required.issubset(columns):
                continue
            self.columns = columns
            self._exchange = "exchange" if "exchange" in columns else "NULL"
            if table == "stardict":
                # Only this connection sees the alias. Keep the file read-only and indexed.
                self.db.execute("""
                    CREATE TEMP VIEW dict AS
                    SELECT * FROM main.stardict
                """)
            return
        raise ValueError("未找到包含 word、phonetic、translation、definition 的 dict 或 stardict 表。")

    def coverage(self, words):
        # Avoid opening the system dictionary thousands of times on import.
        return sum(self.db.execute(
            "SELECT 1 FROM dict WHERE word=? COLLATE NOCASE LIMIT 1", (word,)
        ).fetchone() is not None for word in words)

    @lru_cache(maxsize=768)
    def lookup(self, word, *, offline=False):
        row = self.db.execute(f"""
            SELECT phonetic, translation, definition, {self._exchange} FROM dict
            WHERE word=? COLLATE NOCASE ORDER BY (word=?) DESC, word LIMIT 1
        """, (word, word)).fetchone()
        phonetic, zh, en, exchange = [s or "" for s in row] if row else ("", "", "", "")
        # ECDICT sometimes uses Cyrillic schwa and ASCII stress marks.
        phonetic = phonetic.strip(" /").translate(str.maketrans("ә':", "əˈː"))
        if phonetic.startswith("."):
            phonetic = "ˌ" + phonetic[1:]
        # Some SQLite releases store literal backslash-n between senses.
        zh = zh.replace(r"\n", "\n").strip()
        en = en.replace(r"\n", "\n").strip()
        return Entry(phonetic, zh, en, "" if zh or offline else self.fallback(word) or "", exchange)


def shorten(value, width):
    return value if len(value) <= width else value[:width - 1] + "…"


def short_zh(text, limit):
    for line in text.splitlines():
        line = re.sub(r"^(?:(?:[a-zA-Z]+\.)+\s*|\[[^\]]*\]\s*)+", "", line.strip())
        for part in re.split(r"[,，;；、。]", line):
            if re.search("[一-鿿]", part):
                return shorten(part.strip(), limit)
    return ""


def status(word, entry, cfg, elapsed, progress=""):
    suffix = ""
    if cfg.display == "phonetic" and entry.sound:
        suffix = "/" + shorten(entry.sound, 19) + "/"
    if cfg.display == "bilingual" or (cfg.display == "reveal" and elapsed >= cfg.reveal):
        suffix = short_zh(entry.zh, cfg.zh_limit)
    return " ".join(p for p in (shorten(word, 25), suffix, progress if cfg.progress else "") if p)
