"""Related-word matching against small local dictionaries, without Cocoa."""
from contextlib import closing
from pathlib import Path
from shutil import copyfile
import sqlite3
import tempfile
import unittest

from wordbar.plan import MAX_RELATED, RELATED_LIMITS, Settings
from wordbar.related import RelatedIndex, forms
from wordbar.study import Study
from wordbar.words import ROOT, Dictionary


class RelatedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        path = self.folder / "stardict.db"
        with closing(sqlite3.connect(path)) as db:
            db.execute("""CREATE TABLE stardict(word TEXT PRIMARY KEY COLLATE NOCASE,
                phonetic TEXT, exchange TEXT, frq INTEGER, bnc INTEGER DEFAULT 0,
                tag TEXT DEFAULT '', translation TEXT, definition TEXT)""")
            db.executemany("INSERT INTO stardict(word, phonetic, exchange, frq) VALUES (?,?,?,?)", [
                ("affect", "ә'fekt", "d:affected/3:affects/p:affected/i:affecting", 963),
                ("effect", "i'fekt", "", 427), ("affects", "", "0:affect/1:3s", 500),
                ("advice", "әd'vais", "", 1641), ("advise", "ədˈvaiz", "", 2552),
                ("flour", "'flauә", "s:flours/p:floured/i:flouring", 3429),
                ("flower", "ˈflauə", None, 1489), ("mayflower", "'mei.flauә", None, 12000),
                ("floor", "flɒ:", "", 800), ("four", "fɒ:", "", 247),
                ("flair", "fleә", "", 11212), ("flier", "'flaiә", "", 9443),
                ("invoke", "in'vәuk", "d:invoked/i:invoking/p:invoked/3:invokes", 5414),
                ("evoke", "i'vәuk", "", 5018), ("provoke", "prә'vәuk", "", 4821),
                ("revoke", "ri'vәuk", "", 12572), ("voice", "vɒis", "", 465),
                ("invoked", "", "0:invoke/1:dp", 0), ("invoking", None, "0:invoke/1:i", 0),
                ("run", "rʌn", "p:ran/i:running/d:run/3:runs/s:runs", 202),
                ("ran", "ræn", "0:run/1:p/s:rans", 0),
                ("ship", "ʃip", "", 1356), ("sheep", "ʃiːp", "", 2697),
                ("quiet", "ˈkwaiət", "", 1000), ("quite", "kwait", "", 500),
            ])
            db.commit()
        self.lex = Dictionary(path, fallback=lambda w: self.fail("unexpected system lookup"))
        self.addCleanup(self.lex.db.close)
        self.index = RelatedIndex.load(path)

    def match(self, word, **changes):
        return self.index.match(self.lex, word, Settings(**changes))

    def test_four_categories(self):
        self.assertEqual(self.match("AFFECT")[0], ["effect"])
        self.assertEqual(self.match("quiet")[0], ["quite"])
        self.assertEqual(self.match("advice")[1], ["advise"])
        self.assertEqual(self.match("ship")[1], ["sheep"])
        self.assertEqual(self.match("flour")[2], ["flower"])
        self.assertEqual(self.match("invoke")[3], ["invoked", "invoking", "invokes"])

    def test_forms_from_lemma_and_inflection(self):
        self.assertEqual(forms(self.lex, "invoking")["invoked"], "过去式、过去分词")
        self.assertEqual(forms(self.lex, "invoked")["invoke"], "原形")
        self.assertEqual(self.match("invoked")[3], ["invoke", "invoking", "invokes"])
        self.assertEqual(self.match("ran")[3], ["run", "running", "runs"])
        self.assertEqual(self.match("run")[3], ["ran", "running", "runs"])
        self.assertEqual(self.match("invoking")[1:3], ([], []))

    def test_historical_roots(self):
        copyfile(ROOT / "data/etymology.db", self.folder / "etymology.db")
        groups = self.match("INVOKE")
        self.assertEqual(groups[4], ["provoke", "evoke", "revoke"])
        self.assertNotIn("evoke", groups[1])
        self.assertEqual(self.match("invoke", root_limit=1)[4], ["provoke"])
        self.assertEqual(self.match("invoke", root_limit=4)[4][-1], "voice")
        self.assertEqual(self.match("invoke", root_limit=0)[1], ["evoke"])
        self.assertFalse(self.match("invoke", root_limit=0)[4])
        self.assertEqual(self.match("advice")[1], ["advise"])
        self.assertNotIn("advise", self.match("advice")[4])
        self.assertNotIn("flower", self.match("flour")[4])
        self.assertNotIn("effect", self.match("affect")[4])

    def test_root_dictionary_optional(self):
        path = self.folder / "etymology.db"
        self.assertEqual(self.match("invoke"), ([], ["evoke"], [], ["invoked", "invoking", "invokes"], []))
        self.assertFalse(path.exists())
        path.write_bytes(b"invalid database")
        with self.assertLogs(level="WARNING"):
            self.assertEqual(self.match("flour")[2], ["flower"])
        self.assertFalse(self.match("flour")[4])

    def test_limits_ranking_and_no_duplicates(self):
        groups = self.match("flour", spelling_limit=1, sound_limit=2, homophone_limit=0, form_limit=1)
        self.assertEqual(groups, (["four"], ["flier", "flair"], [], ["floured"], []))
        for word in ("flour", "advice", "affect", "run", "invoke"):
            flat = [w for group in self.match(word) for w in group]
            self.assertNotIn(word, flat)
            self.assertEqual(len(flat), len(set(flat)))
        self.assertFalse(any(self.match("take advantage of")))
        self.assertFalse(any(self.match("flour", **dict.fromkeys(RELATED_LIMITS, 0))))

    def test_legacy_dictionary(self):
        path = self.folder / "ecdict.db"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE dict(word TEXT, phonetic TEXT, translation TEXT, definition TEXT)")
            db.executemany("INSERT INTO dict VALUES (?,?,NULL,NULL)",
                           [("see", "si:"), ("sea", "siː"), ("seed", None)])
            db.commit()
        lex = Dictionary(path)
        self.addCleanup(lex.db.close)
        self.assertEqual(RelatedIndex.load(path).match(lex, "see", Settings()),
                         (["seed"], [], ["sea"], [], []))

    def test_preferences(self):
        for key in RELATED_LIMITS:
            for invalid in (-1, MAX_RELATED + 1, True, 1.5):
                with self.assertRaises(ValueError):
                    Settings(**{key: invalid})
        path = self.folder / "learning.db"
        study = Study(path)
        with closing(study.db):
            with study.db:
                study._put("settings", {"interval": 90, "form_limit": 1})  # Before historical roots.
        study = Study(path)
        with closing(study.db):
            self.assertEqual([getattr(study.cfg, key) for key in RELATED_LIMITS], [3, 3, 3, 1, 3])
            study.import_words("sample", ["affect", "effect"])
            cfg = Settings(spelling_limit=0, sound_limit=1, homophone_limit=2,
                           form_limit=MAX_RELATED, root_limit=5)
            study.configure(cfg)
            self.assertEqual(study.current, "affect")
        study = Study(path)
        with closing(study.db):
            self.assertEqual(study.cfg, cfg)
