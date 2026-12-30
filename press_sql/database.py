"""Read-only benchmark access. Configure one dataset per process."""

import json
import os
import sqlite3
import time
from functools import lru_cache
from pathlib import Path

import sqlglot

ROOT = Path.cwd()
DATASET = os.environ.get("PRESS_DATASET", "sparc")
directory = ROOT / "data" / DATASET
TABLES = {t["db_id"]: t for t in json.loads((directory / "tables.json").read_text())}


def path(db):
    if db not in TABLES or Path(db).name != db:
        raise ValueError(db)
    return directory / "database" / db / (db + ".sqlite")


@lru_cache(None)
def schema_fields(db):
    merged = TABLES
    t = merged[db]
    tabs = t["table_names_original"]
    cols = t["column_names_original"]
    fields = {name.lower(): set() for name in tabs}
    pks = {name.lower(): set() for name in tabs}
    for ti, col in cols:
        if ti >= 0:
            fields[tabs[ti].lower()].add(col.lower())
    for idx in t["primary_keys"]:
        for j in idx if isinstance(idx, list) else [idx]:
            ti, col = cols[j]
            pks[tabs[ti].lower()].add(col.lower())
    fk = []
    for child, parent in t["foreign_keys"]:
        a, c = cols[child]
        b, p = cols[parent]
        fk.append((tabs[a].lower(), c.lower(), tabs[b].lower(), p.lower()))
    return (fields, pks, fk)


def parse(sql):
    try:
        return sqlglot.parse_one(sql, read="sqlite") if sql else None
    except sqlglot.errors.SqlglotError:
        return None


def execute(sql, db, cap=20001):
    con = sqlite3.connect(f"file:{path(db)}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode(errors="ignore")
    start = time.monotonic()
    con.set_progress_handler(lambda: int(time.monotonic() - start > 2), 10000)
    try:
        cur = con.execute(sql)
        rows = cur.fetchmany(cap)
        return None if len(rows) >= cap else rows
    except (sqlite3.Error, sqlite3.Warning):
        return None
    finally:
        con.close()


@lru_cache(2048)
def result(sql, db):
    if not sql or not sql.lstrip().upper().startswith(("SELECT", "WITH")):
        return None
    con = sqlite3.connect(f"file:{path(db)}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode(errors="ignore")
    start = time.monotonic()
    con.set_progress_handler(lambda: int(time.monotonic() - start > 5), 10000)
    try:
        cur = con.execute(sql)
        cols = tuple((c[0] for c in cur.description))
        rows = cur.fetchmany(20001)
        if len(rows) > 20000:
            return None
        return (cols, rows)
    except (sqlite3.Error, sqlite3.Warning):
        return None
    finally:
        con.close()
