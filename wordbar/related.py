"""Offline ECDICT neighbors and optional, documented historical root matches."""
from collections import defaultdict
from contextlib import closing
from difflib import SequenceMatcher
from functools import lru_cache
import logging
import re
import sqlite3
from string import ascii_lowercase

from .words import Dictionary

# Normalize both the older ECDICT transcription and IPA, keeping vowel length.
_TRANSCRIPTION = str.maketrans("әєɡɪʊ:'", "əɛgiuːˈ", "ˌ,.()")
_PHONES = re.compile(r"tʃ|dʒ|[aeɔ]i|[aə]u|[iuɛ]ə|.ː?")
_PAIRS = (("s", "z"), ("f", "v"), ("p", "b"), ("k", "g"), ("t", "d"), ("θ", "ð"),
          ("ʃ", "ʒ"), ("tʃ", "dʒ"), ("i", "iː"), ("u", "uː"), ("æ", "e"))
_CLOSE = {pair for a, b in _PAIRS for pair in ((a, b), (b, a))}
_FORMS = {"p": "过去式", "d": "过去分词", "i": "现在分词", "3": "第三人称单数",
          "s": "复数", "r": "比较级", "t": "最高级"}


def pronunciations(sound):
    keys = set()
    # A dot inside a compound is normally secondary stress, e.g. 'si:.wɒtә.
    for part in re.split(r"[,.]\s+|[;/]", sound or ""):
        part = part.strip().translate(_TRANSCRIPTION).lstrip("ˈ")
        if part and part.replace("ː", "").isalpha():
            keys.add(tuple(_PHONES.findall(part)))
    return keys


def _exchange(entry):
    return dict(part.split(":", 1) for part in entry.exchange.split("/") if ":" in part)


def forms(lexicon, word):
    """Follow a form back to its lemma before collecting its sibling forms."""
    word = word.lower()
    fields = _exchange(lexicon.lookup(word, offline=True))
    base = fields.get("0", "").strip().lower()
    result = defaultdict(list)
    if base and base != word:
        result[base].append("原形")
        fields = _exchange(lexicon.lookup(base, offline=True))
    for code, label in _FORMS.items():
        form = fields.get(code, "").strip().lower()
        if form and form != word:
            result[form].append(label)
    return {name: "、".join(roles) for name, roles in result.items()}


def _edits(key, symbols):
    """One insertion, deletion or substitution in a string or tuple of phones."""
    for i in range(len(key) + 1):
        left, right = key[:i], key[i:]
        if right:
            yield left + right[1:]
        for symbol in symbols:
            yield left + symbol + right
            if right and symbol != right[:1]:
                yield left + symbol + right[1:]


@lru_cache(maxsize=256)
def _same_root(path, word):
    """Only explicit links in the separate etymology dictionary qualify."""
    try:
        if not path.is_file():
            return ()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            rows = db.execute("SELECT DISTINCT related_word FROM same_root_words WHERE word=?", (word,))
            return tuple(row[0] for row in rows)
    except (OSError, sqlite3.Error) as exc:
        logging.warning("Historical roots unavailable: %s", exc)
        return ()


class RelatedIndex:
    def __init__(self):
        self.rank = {}
        self.by_sound = defaultdict(list)
        self.phones = set()

    @classmethod
    def load(cls, path):
        # The background worker owns a separate read-only SQLite connection.
        index = cls()
        lex = Dictionary(path)
        with closing(lex.db) as db:
            columns = lex.columns
            frq = "frq" if "frq" in columns else "NULL"
            bnc = "bnc" if "bnc" in columns else "NULL"
            # Keep common or exam-tagged words, plus irregular past forms
            # (e.g. knew). Older four-column dictionaries have no ranking.
            where = ""
            if {"frq", "bnc", "tag"} <= columns:
                where = "WHERE frq BETWEEN 1 AND 20000 OR bnc BETWEEN 1 AND 20000 OR tag != ''"
                if "exchange" in columns:
                    where += """ OR (phonetic != '' AND word NOT LIKE '%ed'
                                AND (exchange LIKE '%1:p%' OR exchange LIKE '%1:d%'))"""
            for word, sound, us, uk in db.execute(
                    f"SELECT word, phonetic, {frq}, {bnc} FROM dict {where}"):
                if not (word.isascii() and word.isalpha() and word.islower() and len(word) >= 2):
                    continue
                index.rank[word] = min(int(us or 100000), int(uk or 100000))
                for key in pronunciations(sound):
                    index.by_sound[key].append(word)
                    index.phones.update(key)
        index.phones = {(p,) for p in index.phones}
        return index

    def match(self, lexicon, word, cfg):
        """Return disjoint groups in menu order, skipping the current word."""
        word = word.lower()
        if not (word.isascii() and word.isalpha()) or not (
                cfg.spelling_limit or cfg.sound_limit or cfg.homophone_limit
                or cfg.form_limit or cfg.root_limit):
            return (), (), (), (), ()
        family = forms(lexicon, word)
        exclude = {word, *family}
        spelling, exact, near, close = set(), set(), set(), set()
        if cfg.spelling_limit:
            spelling.update(w for w in _edits(word, ascii_lowercase) if w in self.rank)
            for i in range(len(word) - 1):
                swap = word[:i] + word[i:i+2][::-1] + word[i+2:]
                if swap in self.rank:
                    spelling.add(swap)
        for key in pronunciations(lexicon.lookup(word, offline=True).sound):
            exact.update(self.by_sound.get(key, ()))
            if cfg.sound_limit:
                for alt in _edits(key, self.phones):
                    words = self.by_sound.get(alt)
                    if words:
                        near.update(words)
                        if len(key) == len(alt) and any(pair in _CLOSE for pair in zip(key, alt)):
                            close.update(words)

        # Reserve exact matches and grammatical forms. Prefer a close sound
        # contrast (advice/advise) over listing that pair twice.
        exact -= exclude
        exclude.update(exact)
        near -= exclude
        spelling -= exclude

        def rank(w):
            return self.rank[w], w

        preferred = sorted(close - exclude, key=rank)[:cfg.sound_limit]
        spelled = sorted(spelling.difference(preferred), key=rank)[:cfg.spelling_limit]
        same = sorted(exact, key=rank)[:cfg.homophone_limit]
        roots = []
        if cfg.root_limit and self.rank:
            # Keep spelling, close sound contrasts, homophones and inflections
            # in their original groups. Roots take priority over loose sound matches.
            reserved = {word, *family, *spelled, *preferred, *same}
            candidates = _same_root(lexicon.path.with_name("etymology.db"), word)

            def root_rank(w):
                # Prefer visible stems such as -fer and -voke. Cap overlap so
                # rare words like convoke don't outrank evoke for invoke.
                shared = SequenceMatcher(None, word, w).find_longest_match().size
                return word[-3:] != w[-3:], -min(shared, 4), rank(w)

            roots = sorted((w for w in candidates if w in self.rank and w not in reserved),
                           key=root_rank)[:cfg.root_limit]
        similar = sorted(near.difference(spelled, roots),
                         key=lambda w: (w not in close, rank(w)))[:cfg.sound_limit]
        return spelled, similar, same, list(family)[:cfg.form_limit], roots
