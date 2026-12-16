"""Build the bundled SQLite lookup file from upstream UTF-8 ecdict.csv."""
import csv
import sqlite3
import sys
from pathlib import Path


def build(source, destination):
    temp = destination.with_suffix(".tmp")
    temp.unlink(missing_ok=True)
    db = sqlite3.connect(temp)
    try:
        db.executescript("""
            PRAGMA journal_mode=OFF;
            PRAGMA synchronous=OFF;
            PRAGMA cache_size=-100000;
            CREATE TABLE dict(word TEXT PRIMARY KEY, phonetic TEXT, translation TEXT,
                              definition TEXT, exchange TEXT, frq INTEGER, bnc INTEGER,
                              tag TEXT) WITHOUT ROWID;
        """)
        with source.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream)
            db.executemany("INSERT OR IGNORE INTO dict VALUES (?,?,?,?,?,?,?,?)", (
                (r["word"].strip(), r["phonetic"], r["translation"].replace(r"\n", "\n"),
                 r["definition"].replace(r"\n", "\n"), r.get("exchange"), r.get("frq") or 0,
                 r.get("bnc") or 0, r.get("tag")) for r in rows if r["word"].strip()
            ))
        db.execute("CREATE INDEX folded ON dict(word COLLATE NOCASE)")
        db.commit()
        print(db.execute("SELECT count(*) FROM dict").fetchone()[0], "entries")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Invalid dictionary")
    finally:
        db.close()
    temp.replace(destination)


if __name__ == "__main__":
    build(Path(sys.argv[1]), Path(__file__).resolve().parents[1] / "data/ecdict.db")
