"""Execution voting, refinement of empty results and verification across instances."""

import re
import sqlite3
import time
from collections import Counter, defaultdict
from functools import lru_cache

import numpy as np
from evaluation import (
    Evaluator,
    build_foreign_key_map,
    build_valid_col_units,
    rebuild_sql_col,
    rebuild_sql_val,
)
from exec_eval import postprocess, remove_distinct
from process_sql import get_sql

from . import perturb
from .counting import Selector
from .database import TABLES as TB
from .database import path as DBP
from .database import result
from .exclusions import submit
from .normalize import schema
from .submission import check_order, rewrite

LIT = re.compile(
    "'((?:[^']|'')*)'|\\\"([^\\\"]*)\\\"|(?<![\\w.])(-?\\d+(?:\\.\\d+)?)(?![\\w.])"
)
W = lambda s: re.sub("(?<!\\d)\\.|\\.(?!\\d)|[^a-z0-9.]+", " ", s.lower()).strip()
NUMW = {
    "one": 1,
    "first": 1,
    "two": 2,
    "second": 2,
    "both": 2,
    "twice": 2,
    "three": 3,
    "third": 3,
    "four": 4,
    "fourth": 4,
    "five": 5,
    "fifth": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "once": 1,
    "single": 1,
    "none": 0,
    "zero": 0,
}


def lits(sql):
    s = re.sub(
        "\\blimit\\s+\\d+(\\s*,\\s*\\d+)?|\\boffset\\s+\\d+", " ", sql or "", flags=re.I
    )
    out = []
    for a, b, c in LIT.findall(s):
        v = (a or b or c).strip().strip("%").strip()
        if v:
            out.append(v)
    return out


def grounded(v, ctx):
    w = W(v)
    if not w:
        return True
    if re.fullmatch("-?\\d+(\\.\\d+)?", w):
        f = float(w)
        nums = {
            float(x) for x in re.findall("-?\\d+(?:\\.\\d+)?", ctx.replace(",", ""))
        } | {float(NUMW[x]) for x in W(ctx).split() if x in NUMW}
        return f in nums
    return f" {w} " in f" {W(ctx)} "


def literal_counts(sql, ctx):
    L = lits(sql)
    g = sum((grounded(v, ctx) for v in L))
    return (len(L) - g, g)


def ix(sql):
    return int(bool(re.search("\\bintersect\\b", sql or "", re.I)))


def form(s):
    s = " " + re.sub("\\s+", " ", (s or "").strip().lower()) + " "
    return np.array(
        [
            int(s.count("select") > 1),
            int("distinct" in s),
            int(s.count(" join ") >= 2),
            int(bool(re.search("\\bgroup by\\b", s))),
            int(bool(re.search("\\b(count|sum|avg|min|max)\\s*\\(", s))),
            int(bool(re.search("\\bas t\\d\\b", s))),
        ],
        float,
    )


_P = {}


def plan_rows(sql, db):
    k = (db, sql)
    if k not in _P:
        try:
            con = sqlite3.connect(f"file:{DBP(db)}?mode=ro", uri=True)
            _P[k] = [
                str(x[-1]).lower()
                for x in con.execute("EXPLAIN QUERY PLAN " + sql).fetchall()
            ]
            con.close()
        except Exception:
            _P[k] = None
    return _P[k]


def empty_result_key(sql, db):
    rs = plan_rows(sql, db)
    seq = tuple(
        (
            m.group(1)
            for x in rs or []
            for m in [
                re.search("\\b(?:scan|search)\\s+(?:table\\s+)?([a-z_][a-z0-9_]*)", x)
            ]
            if m
        )
    )
    s = " " + re.sub("\\s+", " ", (sql or "").lower()) + " "
    m = re.search("\\bwhere\\b(.*?)(?:\\bgroup by\\b|\\border by\\b|\\blimit\\b|$)", s)
    wh = (
        (
            len(re.findall("\\band\\b|\\bor\\b", m.group(1))) + 1,
            tuple(
                sorted(
                    set(
                        re.findall(
                            "(>=|<=|!=|<>|=|>|<|\\blike\\b|\\bin\\b|\\bbetween\\b|\\bnot\\b)",
                            m.group(1),
                        )
                    )
                )
            ),
        )
        if m
        else (0, ())
    )
    return (seq, wh)


@lru_cache(2048)
def exq(sql, db):
    item = result(sql, db)
    if item is None:
        return None
    names, rows = item
    cols = tuple((x.lower() for x in names))
    bag = tuple(sorted((tuple(("" if v is None else str(v) for v in r)) for r in rows)))
    return dict(cols=cols, sig=(bag, len(cols) if rows else cols))


def representative(cands, db, ctx):
    columns = Counter((exq(c["sql"], db)["cols"] for c in cands if exq(c["sql"], db)))
    if columns:
        selected = columns.most_common(1)[0][0]
        cands = [
            c
            for c in cands
            if exq(c["sql"], db) and exq(c["sql"], db)["cols"] == selected
        ]
    weights = np.array([-1, 1, 0, -1, -1, 1])
    return max(
        cands,
        key=lambda c: (
            -literal_counts(c["sql"], ctx)[0],
            ix(c["sql"]),
            float(weights @ form(c["sql"])),
            -c["slot"],
        ),
    )


def select(t, info=None):
    db = t["db"]
    cands = t["cands"]
    groups = defaultdict(list)
    for i, c in enumerate(cands):
        item = exq(c["sql"], db)
        if item:
            groups[item["sig"]].append(i)
    if not groups:
        return cands[0]

    def winner(g):
        return max(g, key=lambda k: (len(g[k]), -g[k][0]))

    key = winner(groups)
    mem = groups[key]
    if info is not None:
        info.update(
            groups=dict(enumerate(groups.values())), win=list(groups).index(key)
        )
    if not key[0]:
        refined = defaultdict(list)
        for i, c in enumerate(cands):
            item = exq(c["sql"], db)
            if item:
                refined[item["sig"], empty_result_key(c["sql"], db)].append(i)
        mem = refined[winner(refined)]
    return representative([cands[i] for i in mem], db, t["ctx"])


def structural_match(a, b, db):
    sc = schema(db)

    def parsed(query):
        p = get_sql(sc, query)
        valid = build_valid_col_units(p["from"]["table_units"], sc)
        return rebuild_sql_col(valid, rebuild_sql_val(p), build_foreign_key_map(TB[db]))

    try:
        return bool(Evaluator().eval_exact_match(parsed(a), parsed(b)))
    except (AssertionError, KeyError, ValueError, IndexError, TypeError):
        return False


def verify(chosen, members, t, index):
    db = t["db"]
    sqls = {m["sql"] for m in members}
    if len(sqls) < 2:
        return chosen
    lits = perturb.sql_literals([c["sql"] for c in t["cands"] if c["sql"]])
    active = set(sqls)
    for k in range(8):
        try:
            con = perturb.build(db, lits, f"infer-{index}-{k}")
        except (KeyError, sqlite3.Error):
            continue
        try:
            signatures = {}
            for sql in sorted(active):
                start = time.monotonic()
                con.set_progress_handler(
                    lambda: int(time.monotonic() - start > 5), 10000
                )
                try:
                    rows = con.execute(remove_distinct(postprocess(sql))).fetchmany(
                        200001
                    )
                    if len(rows) > 200000:
                        return chosen
                    signatures[sql] = sorted(
                        (tuple(sorted(map(repr, r))) for r in rows)
                    )
                except (sqlite3.Error, sqlite3.Warning):
                    signatures[sql] = None
            active = {s for s in active if signatures[s] == signatures[chosen["sql"]]}
        finally:
            con.close()
        if len(active) < 2:
            return chosen
    classes = []
    for m in members:
        if m["sql"] not in active:
            continue
        for group in classes:
            a, b = sorted((m["sql"], group[0]["sql"]))
            if a == b or structural_match(a, b, db):
                group.append(m)
                break
        else:
            classes.append([m])
    current = next((group for group in classes if chosen in group))
    best = max(classes, key=len)
    return representative(best, db, t["ctx"]) if len(best) > len(current) else chosen


class Decision:
    def __init__(self):
        self.selector = Selector()
        self.previous = None

    def choose(self, did, db, questions, pool):
        if len(questions) == 1:
            self.previous = None
        t = dict(
            db=db,
            did=did,
            tid=len(questions) - 1,
            q=questions[-1],
            ctx=" ".join(questions),
            cands=[dict(slot=i, sql=s) for i, s in enumerate(pool)],
        )
        info = {}
        winner = self.selector.choose(t, info)
        if "win" in info:
            members = [t["cands"][k] for k in info["groups"][info["win"]]]
            if winner in members:
                winner = verify(winner, members, t, self.selector.index - 1)
        sql = winner["sql"] or "SELECT *"
        sql = check_order(sql, t["q"], True) or sql
        sql = rewrite(sql, db) or sql
        sql = check_order(sql, t["q"], True) or sql
        sql, self.previous, _ = submit(t["q"], sql, DBP(db), self.previous)
        return sql
