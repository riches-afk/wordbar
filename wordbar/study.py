"""Transactional, book-scoped study history. One local UI process owns this store."""
from collections import Counter, deque
from dataclasses import asdict, replace
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
import sqlite3
import time

from .plan import Card, Settings, scope, pick


SCHEMA = """
CREATE TABLE IF NOT EXISTS prefs (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, current TEXT, round TEXT DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS cards (
    book INTEGER NOT NULL, word TEXT NOT NULL, pos INTEGER NOT NULL,
    state TEXT DEFAULT 'new', streak INTEGER DEFAULT 0, due REAL DEFAULT 0,
    first_day TEXT DEFAULT '', last_seen REAL DEFAULT 0,
    PRIMARY KEY (book,word), UNIQUE(book,pos)
);
CREATE TABLE IF NOT EXISTS log (
    id INTEGER PRIMARY KEY, book INTEGER, day TEXT, word TEXT, action TEXT, stamp REAL
);
CREATE INDEX IF NOT EXISTS by_day ON log(book,day);
"""


class Study:
    def __init__(self, path, now=time.time):
        self.now = now
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.cfg = Settings(**self._get("settings", {}))
        self.book = self._get("book", 0)
        self._load()

    def _get(self, name, default):
        row = self.db.execute("SELECT value FROM prefs WHERE key=?", (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def _put(self, name, value):
        self.db.execute("REPLACE INTO prefs VALUES (?,?)", (name, json.dumps(value)))

    def books(self):
        return dict(self.db.execute("SELECT id,name FROM books ORDER BY id"))

    def _load(self):
        self.cards = {row["word"]: Card(**dict(row)) for row in self.db.execute("""
            SELECT word,pos,state,streak,due,first_day,last_seen
            FROM cards WHERE book=? ORDER BY pos
        """, (self.book,))}
        row = self.db.execute("SELECT * FROM books WHERE id=?", (self.book,)).fetchone()
        self.name = row["name"] if row else ""
        self.current = row["current"] if row else None
        self.played = set(json.loads(row["round"])) if row else set()
        self.history = deque(maxlen=100)
        self.forward = []
        self.undo_data = None
        self.last_review = False
        self._today()
        if self.current not in self.cards or (self.current and
                (self.cards[self.current].state == "done" or
                 (self.cfg.mode == "daily" and self.current not in self.today))):
            self.current = None
            self.next()

    def _today(self):
        self.day = self.cfg.day(self.now())
        rows = list(self.db.execute(
            "SELECT word,action FROM log WHERE book=? AND day=?", (self.book, self.day)))
        self.today = {word for word, action in rows}
        self.marked = {word for word, action in rows if action != "view"}

    def rollover(self):
        if self.cfg.day(self.now()) == self.day:
            return False
        self._today()
        if self.cfg.mode == "daily":
            self.history.clear()
            self.forward.clear()
            self.played.clear()
            self.current = None
            self.next()
            return True
        return False

    def configure(self, settings):
        old = self.cfg
        with self.db:
            self._put("settings", asdict(settings))
        self.cfg = settings
        if old.reset_hour != settings.reset_hour:
            self._today()
        if any(getattr(old, key) != getattr(settings, key) for key in
               ("mode", "order", "active", "spaced", "new_limit", "review_limit",
                "reset_hour", "keep_going")):
            self.forward.clear()
            self.history.clear()
            self.played.clear()
            self.current = None
            self.next()

    def switch(self, book):
        if book not in self.books():
            raise ValueError("词书不存在。")
        with self.db:
            self._put("book", book)
        self.book = book
        self._load()

    def import_words(self, name, words, mode="new"):
        if not words or mode not in {"new", "replace", "append"}:
            raise ValueError("请检查导入选项。")
        book = self.book
        offset = 0
        with self.db:
            if mode == "new" or not book:
                book = self.db.execute("INSERT INTO books(name) VALUES (?)", (name,)).lastrowid
                previous = {}
            elif mode == "replace":
                previous = {c.word.casefold(): c for c in self.cards.values()}
                self.db.execute("DELETE FROM cards WHERE book=?", (book,))
                self.db.execute("UPDATE books SET name=?,current=NULL,round='[]' WHERE id=?",
                                (name, book))
            else:
                previous = {}
                existing = {w.casefold() for w in self.cards}
                words = [w for w in words if w.casefold() not in existing]
                offset = len(self.cards)
            for i, word in enumerate(words, offset):
                card = previous.get(word.casefold())
                if card:
                    if card.word != word:
                        self.db.execute("UPDATE log SET word=? WHERE book=? AND word=?",
                                        (word, book, card.word))
                    card = replace(card, pos=i, word=word)
                else:
                    card = Card(word, i)
                self.db.execute("""INSERT INTO cards VALUES
                    (:book,:word,:pos,:state,:streak,:due,:first_day,:last_seen)""",
                    dict(asdict(card), book=book))
            if mode == "replace" and self.book:
                self.db.execute("""DELETE FROM log WHERE book=? AND word NOT IN
                                  (SELECT word FROM cards WHERE book=?)""", (book, book))
            self._put("book", book)
        self.book = book
        self._load()
        return len(words)

    def pool(self):
        return scope(self.cards.values(), self.cfg, self.day, self.today, self.now())

    @property
    def card(self):
        return self.cards.get(self.current)

    def _update(self, card):
        self.db.execute("""UPDATE cards SET state=:state,streak=:streak,due=:due,
            first_day=:first_day,last_seen=:last_seen WHERE word=:word AND book=:book""",
            dict(asdict(card), book=self.book))
        self.cards[card.word] = card

    def _record(self, word, action, now):
        self.today.add(word)
        if action != "view":
            self.marked.add(word)
        return self.db.execute("INSERT INTO log(book,day,word,action,stamp) VALUES (?,?,?,?,?)",
                               (self.book, self.day, word, action, now)).lastrowid

    def _show(self, card):
        now = self.now()
        self.current = card.word if card else None
        if card:
            self.last_review = bool(card.due and card.last_seen < card.due <= now)
            self.played.add(card.word)
            self._update(replace(card, last_seen=now, first_day=card.first_day or self.day))
            self._record(card.word, "view", now)
        self.db.execute("UPDATE books SET current=?, round=? WHERE id=?",
                        (self.current, json.dumps(list(self.played)), self.book))

    def _advance(self, remember=True):
        if remember and self.current:
            self.history.append(self.current)
        if self.forward:
            card = self.cards[self.forward.pop()]
        else:
            card = pick(self.pool(), self.cfg, self.now(), self.played, self.current,
                        self.marked, self.last_review)
        self._show(card)

    def next(self):
        with self.db:
            self._advance()

    def previous(self):
        if not self.history:
            return
        if self.current:
            self.forward.append(self.current)
        with self.db:
            self._show(self.cards[self.history.pop()])

    def mark(self, state):
        if not self.card:
            return
        now = self.now()
        if self.day != self.cfg.day(now):
            self._today()
        before = self.card
        with self.db:
            self._update(before.mark(state, now))
            event = self._record(before.word, state, now)
            self.undo_data = before, event
            self.forward.clear()
            if state == "done":
                self.history = deque((w for w in self.history if w != before.word), maxlen=100)
            self._advance(remember=state != "done")

    def undo(self):
        if not self.undo_data:
            return
        card, event = self.undo_data
        with self.db:
            self.db.execute("DELETE FROM log WHERE id=?", (event,))
            self._today()
            self.forward.clear()
            self.history.clear()
            self._show(card)
        self.undo_data = None

    def restore(self, word=None):
        with self.db:
            self.db.execute("""UPDATE cards SET state='new',streak=0,due=0
                WHERE book=? AND state='done' AND (? IS NULL OR word=?)""", (self.book,word,word))
        self._load()

    def reset(self):
        with self.db:
            self.db.execute("DELETE FROM log WHERE book=?", (self.book,))
            self.db.execute("""UPDATE cards SET state='new',streak=0,due=0,first_day='',
                            last_seen=0 WHERE book=?""", (self.book,))
            self.db.execute("UPDATE books SET current=NULL,round='[]' WHERE id=?", (self.book,))
        self._load()

    def export(self, path, misses=False):
        words = [c.word for c in self.cards.values() if
                 (c.state == "miss" if misses else c.state != "done")]
        if not words:
            raise ValueError("当前没有符合条件的单词。")
        if Path(path).suffix.lower() != ".txt":
            raise ValueError("请将导出文件保存为 .txt 格式。")
        with NamedTemporaryFile("w", dir=Path(path).parent, encoding="utf-8", delete=False) as out:
            temp = Path(out.name)
            try:
                out.writelines(w+"\n" for w in words)
                out.close()
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
        return len(words)

    def stats(self):
        states = Counter(c.state for c in self.cards.values())
        actions = Counter(dict(self.db.execute("""
            SELECT action,count(*) FROM log WHERE book=? AND day=? GROUP BY action
        """, (self.book, self.day))))
        learned = sum(self.cards[w].first_day == self.day for w in self.marked)
        return states, actions, learned, len(self.marked) - learned

    def next_due(self):
        pool = self.pool()
        if self.cfg.mode == "daily" and not self.cfg.keep_going and all(
                c.word in self.marked for c in pool):
            return None
        return min((c.due for c in pool), default=None)
