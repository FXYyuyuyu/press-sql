"""Generate SQLite instances from schema, sampled domains and candidate constants."""

import math
import random
import sqlite3
from collections import defaultdict

import sqlglot
from sqlglot import exp

from .database import TABLES as TB
from .database import path as DBP

ORIG = DBP


def sql_literals(sqls):
    L = defaultdict(set)
    for q in sqls:
        try:
            a = sqlglot.parse_one((q or "").replace('"', "'"), read="sqlite")
        except Exception:
            continue
        if a is None:
            continue
        for s in a.find_all(exp.Select):
            al = {
                (x.alias_or_name or x.name).lower(): x.name.lower()
                for x in s.find_all(exp.Table)
            }
            for cmp in [
                n
                for T in (exp.EQ, exp.NEQ, exp.GT, exp.LT, exp.GTE, exp.LTE, exp.Like)
                for n in s.find_all(T)
            ]:
                l, r = (cmp.left, cmp.right)
                if isinstance(r, exp.Column) and isinstance(l, exp.Literal):
                    l, r = (r, l)
                if not (isinstance(l, exp.Column) and isinstance(r, exp.Literal)):
                    continue
                tq = (l.table or "").lower()
                tn = (
                    al.get(tq)
                    if tq
                    else list(al.values())[0]
                    if len(set(al.values())) == 1
                    else None
                )
                v = r.this
                if not r.is_string:
                    try:
                        v = float(v) if "." in v else int(v)
                    except ValueError:
                        pass
                elif isinstance(cmp, exp.Like):
                    v = v.strip("%")
                if tn:
                    L[tn, l.name.lower()].add(v)
    return L


def schema(db):
    t = TB[db]
    tabs = t["table_names_original"]
    fk = {}
    for a, b in t["foreign_keys"]:
        ta, ca = t["column_names_original"][a]
        tb, cb = t["column_names_original"][b]
        fk[tabs[ta].lower(), ca.lower()] = (tabs[tb].lower(), cb.lower())
    return fk


_SRC = {}


def _source(db):
    if db in _SRC:
        return _SRC[db]
    src = sqlite3.connect(f"file:{ORIG(db)}?mode=ro", uri=True)
    src.text_factory = lambda b: b.decode(errors="ignore")
    ddl = [
        (n, s)
        for n, s in src.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        if s
    ]
    cols = {
        n: [r[1] for r in src.execute(f'PRAGMA table_info("{n}")').fetchall()]
        for n, _ in ddl
    }
    vals = {}
    for n, _ in ddl:
        for c in cols[n]:
            try:
                vals[n.lower(), c.lower()] = [
                    r[0]
                    for r in src.execute(
                        f'SELECT "{c}" FROM "{n}" WHERE "{c}" IS NOT NULL LIMIT 3000'
                    ).fetchall()
                ]
            except Exception:
                vals[n.lower(), c.lower()] = []
    src.close()
    _SRC[db] = (ddl, cols, vals)
    return _SRC[db]


def build(db, lits, seed, path=":memory:"):
    rng = random.Random(seed)
    ddl, cols, vals = _source(db)
    fk = schema(db)
    order, seen = ([], set())

    def visit(n, stack=()):
        if n in seen or n in stack:
            return
        for c in cols[n]:
            p = fk.get((n.lower(), c.lower()))
            if p:
                pn = next((x for x, _ in ddl if x.lower() == p[0]), None)
                if pn and pn != n:
                    visit(pn, stack + (n,))
        seen.add(n)
        order.append(n)

    for n, _ in ddl:
        visit(n)
    con = sqlite3.connect(path)
    con.text_factory = lambda b: b.decode(errors="ignore")
    for n, s in ddl:
        try:
            con.execute(s)
        except Exception:
            pass
    gen = defaultdict(list)
    for n in order:
        m = int(round(math.exp(rng.uniform(math.log(5), math.log(150)))))
        rows = []
        for _ in range(m):
            row = []
            for c in cols[n]:
                key = (n.lower(), c.lower())
                p = fk.get(key)
                if p and gen.get(p):
                    v = rng.choice(gen[p])
                else:
                    pool = vals.get(key) or []
                    L = sorted(lits.get(key, ()), key=repr)
                    u = rng.random()
                    if L and u < 0.15:
                        v = rng.choice(L)
                    elif pool:
                        v = rng.choice(pool)
                    elif L:
                        v = rng.choice(L)
                    else:
                        v = rng.randint(1, 100)
                    if (
                        isinstance(v, (int, float))
                        and (not isinstance(v, bool))
                        and (rng.random() < 0.1)
                    ):
                        v = v + rng.choice([-1, 1])
                row.append(v)
            rows.append(row)
        q = f'INSERT OR IGNORE INTO "{n}" VALUES ({",".join("?" * len(cols[n]))})'
        for r in rows:
            try:
                con.execute(q, r)
            except Exception:
                pass
        con.commit()
        for c in cols[n]:
            try:
                gen[n.lower(), c.lower()] = [
                    x[0] for x in con.execute(f'SELECT "{c}" FROM "{n}"').fetchall()
                ]
            except Exception:
                pass
    return con
