from datetime import datetime
import json
import sqlite3
from pathlib import Path
import tempfile
import unittest

from wordbar.plan import Clock, Settings, Card, HOUR, DAY
from wordbar.words import Dictionary, Entry, ROOT, parse, read_list, status
from wordbar.study import Study


class WordTests(unittest.TestCase):
    def test_import(self):
        data = parse("\ufeff  Earn \n earn \r\n\n take   care \nTake care\n")
        self.assertEqual(data.words, ["Earn", "take care"])
        self.assertEqual((data.lines, data.blanks, data.duplicates), (5, 1, 2))

    def test_bad_input(self):
        for text in [" \t\n\n", "bad\0line", "x"*257]:
            with self.assertRaises(ValueError):
                parse(text)
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp)/"bad.txt"
            file.write_bytes(b"\xff\xfe")
            with self.assertRaisesRegex(ValueError, "UTF-8"):
                read_list(file)

    def test_sample_dictionary(self):
        lex = Dictionary()
        self.addCleanup(lex.db.close)
        sample = read_list(ROOT/"data/sample.txt").words
        self.assertEqual(lex.coverage(sample), len(sample))
        self.assertEqual(set(sample), set(json.loads((ROOT/"data/examples.json").read_text("utf-8"))))
        self.assertIn("放弃", lex.lookup("ABANDON").zh)
        self.assertIn("利用", lex.lookup("take advantage of").zh)
        self.assertTrue(lex.lookup("abandon").sound)
        self.assertGreater(lex.db.execute("SELECT count(*) FROM dict").fetchone()[0], 700000)

    def test_unknown_fallback(self):
        called = []
        lex = Dictionary(fallback=lambda w: called.append(w) or "system gloss")
        self.addCleanup(lex.db.close)
        lex.lookup("abandon")
        for _ in range(2):
            self.assertEqual(lex.lookup("abcxyznotaword123").gloss, "system gloss")
        self.assertEqual(len(called), 1)

    def test_displays(self):
        e = Entry("əˈbændən", "vt. 放弃, 遗弃\nn. 放任")
        for mode, elapsed, expected in [
            ("english", 55, "abandon"), ("bilingual", 1, "abandon 放弃"),
            ("phonetic", 20, "abandon /əˈbændən/"), ("reveal", 39.9, "abandon"),
            ("reveal", 40, "abandon 放弃")]:
            self.assertEqual(status("abandon", e, Settings(display=mode), elapsed, "1/20"), expected)
        self.assertEqual(status("x", Entry(), Settings(display="phonetic", progress=True), 0, "1/20"), "x 1/20")

    def test_preferences(self):
        for bad in [dict(interval=0), dict(reveal=60), dict(active=-1), dict(display="unknown"),
                    dict(new_limit=0), dict(reveal=float("nan")), dict(reset_hour=24)]:
            with self.assertRaises(ValueError):
                Settings(**bad)
        self.assertAlmostEqual(Settings().resized(90).reveal, 60)
        self.assertLess(Settings().resized(1).reveal, 1)

    def test_timing_nested(self):
        ts = [100]
        c = Clock(lambda: ts[0])
        ts[0] += 30
        c.hold("menu")
        ts[0] += 40
        c.hold("sleep")
        c.hold("menu", False)
        ts[0] += 1000
        self.assertEqual(c.elapsed, 30)
        c.hold("sleep", False)
        ts[0] += 5
        self.assertEqual(c.elapsed, 35)
        c.hold("pin")
        c.reset()
        ts[0] += 500
        self.assertEqual(c.elapsed, 0)
        c.hold("pin", False)
        ts[0] += 60
        self.assertEqual(c.elapsed, 60)

    def test_intervals(self):
        c = Card("word", 0)
        for delay in [HOUR, DAY, DAY*3, DAY*7, DAY*15, DAY*30, DAY*60, DAY*90, DAY*90]:
            c = c.mark("known", 100)
            self.assertEqual(c.due, 100+delay)
        self.assertEqual(c.mark("miss", 100).due, 700)
        self.assertEqual(c.mark("miss", 100).mark("known", 200).due, 3800)
        self.assertEqual(c.mark("done", 200).due, 0)


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name)/"state.db"
        self.t = datetime(2025, 4, 5, 8, 0, 0).timestamp()
        self.s = self.start()

    def start(self):
        s = Study(self.file, lambda: self.t)
        self.addCleanup(s.db.close)
        return s

    def setup_words(self, words="abcde", **changes):
        self.s.configure(Settings(**changes))
        self.s.import_words("one", list(words))
        return self.s

    def test_one_time_import(self):
        f = self.file.with_name("words.txt")
        f.write_text("red\nblue\n", encoding="utf-8")
        self.s.import_words(f.name, read_list(f).words)
        f.write_text("green\n", encoding="utf-8")
        self.assertEqual(list(self.start().cards), ["red", "blue"])
        self.assertEqual(f.read_text(encoding="utf-8"), "green\n")

    def test_inactive(self):
        self.assertIsNone(self.s.current)
        self.assertEqual(self.s.stats()[2:], (0, 0))

    def test_file_order_passive(self):
        s = self.setup_words(order="file")
        for expected in "abcdeabcde":
            self.assertEqual(s.current, expected)
            s.next()
        self.assertEqual(s.stats()[0], {"new":5})
        self.assertEqual(s.stats()[1], {"view":11})
        self.assertFalse(s.marked)

    def test_rolling(self):
        s = self.setup_words(active=2)
        self.assertEqual([c.word for c in s.pool()], list("ab"))
        s.mark("done")
        self.assertEqual([c.word for c in s.pool()], list("bc"))
        s.next()
        self.assertEqual(s.current, "c")
        s.configure(Settings(active=0))
        self.assertEqual(len(s.pool()), 4)

    def test_shuffle(self):
        s = self.setup_words(order="shuffle")
        last = None
        for _ in range(5):
            seen = set()
            self.assertNotEqual(last, s.current)
            for i in range(5):
                seen.add(s.current)
                last = s.current
                s.next()
            self.assertEqual(seen, set("abcde"))

    def test_cooldown_and_due(self):
        s = self.setup_words()
        s.mark("miss")
        self.assertEqual(s.current, "b")
        for _ in range(9):
            s.next()
            self.assertNotEqual(s.current, "a")
        self.t += 600
        s.next()
        self.assertEqual(s.current, "a")
        s.next()
        self.assertNotEqual(s.current, "a")
        self.assertEqual(s.stats()[0], {"new":4, "miss":1})

    def test_spaced_toggle(self):
        s = self.setup_words("a")
        s.mark("known")
        self.assertIsNone(s.current)
        self.assertEqual(s.next_due(), self.t+HOUR)
        s.configure(Settings(spaced=False))
        self.assertEqual(s.current, "a")
        s.configure(Settings(spaced=True))
        self.assertIsNone(s.current)
        self.t += HOUR
        s.next()
        self.assertEqual(s.current, "a")

    def test_done_and_undo(self):
        s = self.setup_words("a")
        s.mark("done")
        self.assertIsNone(s.current)
        self.assertIsNone(s.next_due())
        s.undo()
        self.assertEqual(s.current, "a")
        self.assertEqual(s.card.state, "new")
        self.assertEqual(s.stats()[1]["done"], 0)
        self.assertFalse(s.marked)
        s.mark("done")
        s.restore("a")
        self.assertEqual(s.current, "a")

    def test_undo_previous_state(self):
        s = self.setup_words("a", spaced=False)
        s.mark("miss")
        before = s.card
        s.mark("known")
        s.undo()
        self.assertEqual(s.card, before)
        self.assertEqual(s.stats()[1]["miss"], 1)
        self.assertEqual(s.stats()[1]["known"], 0)

    def test_navigation(self):
        s = self.setup_words()
        s.next()
        s.next()
        s.previous()
        self.assertEqual(s.current, "b")
        s.previous()
        self.assertEqual(s.current, "a")
        s.next()
        self.assertEqual(s.current, "b")
        s.next()
        self.assertEqual(s.current, "c")
        s.next()
        self.assertEqual(s.current, "d")

    def test_restart(self):
        s = self.setup_words(active=3, display="bilingual")
        s.mark("miss")
        s.next()
        s2 = self.start()
        self.assertEqual(s2.current, "c")
        self.assertEqual(s2.cfg, s.cfg)
        self.assertEqual(s2.stats(), s.stats())
        self.assertEqual(s2.cards["a"].due, self.t+600)
        s2.next()
        self.assertEqual(s2.current, "b")

    def test_book_operations(self):
        s = self.setup_words()
        s.mark("done")
        s.mark("miss")
        s.import_words("two", list("abc"))
        self.assertEqual(s.cards["a"].state, "new")
        s.switch(1)
        self.assertEqual(s.current, "c")
        self.assertEqual(s.import_words("three", list("Bfz"), "append"), 2)
        self.assertEqual(list(s.cards), list("abcdefz"))
        s.import_words("replacement", list("Aby"), "replace")
        self.assertEqual(s.cards["A"].state, "done")
        self.assertEqual(s.cards["b"].state, "miss")
        self.assertEqual(s.current, "y")
        self.assertEqual(s.stats()[2], 2)
        s.reset()
        self.assertEqual(s.current, "A")
        self.assertEqual(s.stats()[0], {"new":3})
        self.assertEqual(s.stats()[1], {"view":1})
        self.assertEqual(s.books(), {1:"replacement", 2:"two"})

    def test_rollback(self):
        s = self.setup_words()
        with self.assertRaises(sqlite3.IntegrityError):
            s.import_words("bad", ["x", "x"], "replace")
        self.assertEqual(self.start().cards, s.cards)

    def test_export(self):
        s = self.setup_words()
        s.mark("done")
        s.mark("miss")
        path = self.file.with_suffix(".txt")
        self.assertEqual(s.export(path), 4)
        self.assertEqual(read_list(path).words, list("bcde"))
        self.assertEqual(s.export(path, True), 1)
        self.assertEqual(read_list(path).words, ["b"])
        with self.assertRaises(ValueError):
            s.export(self.file)

    def test_daily(self):
        s = self.setup_words(mode="daily", new_limit=2, review_limit=1)
        s.mark("done")
        self.assertEqual(s.current, "b")
        s.mark("miss")
        self.assertIsNone(s.current)
        self.assertEqual(s.stats()[2:], (2,0))
        self.t += DAY
        self.assertTrue(s.rollover())
        self.assertEqual(s.current, "b")
        self.assertEqual(s.stats()[2:], (0,0))
        s.mark("known")
        self.assertIn(s.current, "cd")
        s.mark("known")
        self.assertEqual(s.stats()[2:], (1,1))
        self.assertEqual({c.word for c in s.pool()}, set("bcd"))

    def test_daily_stop(self):
        s = self.setup_words(mode="daily", new_limit=2, keep_going=False)
        s.mark("known")
        s.mark("known")
        self.t += 2*HOUR
        s.next()
        self.assertIsNone(s.current)
        self.t += DAY
        s.rollover()
        self.assertIsNotNone(s.current)

    def test_rollover_hour(self):
        cfg = Settings(reset_hour=9)
        self.assertEqual(cfg.day(self.t), "2025-04-04")
        self.assertEqual(cfg.day(self.t + HOUR), "2025-04-05")


    def test_due_while_paused(self):
        s = self.setup_words("a")
        s.mark("miss")
        self.t += 620
        self.assertLess(s.next_due(), self.t)
        s.next()
        self.assertEqual(s.current, "a")

    def test_multiple_due(self):
        s = self.setup_words()
        s.mark("miss")
        s.mark("miss")
        self.assertEqual(s.current, "c")
        self.t += 601
        s.next()
        self.assertEqual(s.current, "a")
        s.next()
        self.assertEqual(s.current, "d")
        s.next()
        self.assertEqual(s.current, "b")

    def test_prioritize_due_over_old_unmarked(self):
        s = self.setup_words(mode="daily", new_limit=2, review_limit=1)
        s.next()
        s.mark("miss")
        self.t += DAY
        s.rollover()
        self.assertEqual(s.current, "b")

    def test_previous_after_mastered(self):
        s = self.setup_words("ab")
        s.next()
        s.next()
        s.mark("done")
        self.assertNotIn("a", s.history)
        s.previous()
        self.assertNotEqual(s.current, "a")
