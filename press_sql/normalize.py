"""Normalize aliases and membership syntax for the benchmark SQL parser."""

import re
from functools import lru_cache

import sqlglot
from process_sql import Schema, get_schema, get_sql
from sqlglot import exp

from .database import path as DBP
from .database import result


@lru_cache(128)
def schema(db):
    return Schema(get_schema(str(DBP(db))))


def parses(sql, db):
    try:
        get_sql(schema(db), sql)
        return True
    except Exception:
        return False


def _in_to_or(node):
    if (
        isinstance(node, exp.In)
        and node.args.get("expressions")
        and (not node.args.get("query"))
    ):
        vals = node.args["expressions"]
        ors = [exp.EQ(this=node.this.copy(), expression=v.copy()) for v in vals]
        out = ors[0]
        for o in ors[1:]:
            out = exp.Or(this=out, expression=o)
        return exp.Paren(this=out)
    return node


def rewrite(sql):
    try:
        t = sqlglot.parse_one(sql, read="sqlite")
    except Exception:
        return None
    t = t.transform(_in_to_or)
    for sel in t.find_all(exp.Select):
        rest = " ".join(
            (
                x.sql().lower()
                for k, x in sel.args.items()
                if k != "expressions" and isinstance(x, exp.Expression)
            )
        )
        new = []
        for a in sel.expressions:
            if isinstance(a, exp.Alias) and (
                not re.search("\\b" + re.escape(a.alias.lower()) + "\\b", rest)
            ):
                new.append(a.this)
            else:
                new.append(a)
        sel.set("expressions", new)
    out = t.sql(dialect="sqlite")
    return out.replace("<>", "!=")


def same_result(a, b, db):
    x, y = (result(a, db), result(b, db))
    return bool(
        x
        and y
        and (len(x[0]) == len(y[0]))
        and (sorted(x[1], key=repr) == sorted(y[1], key=repr))
    )


def normalize(sql, db):
    if not sql or parses(sql, db):
        return (sql, False)
    new = rewrite(sql)
    if new and parses(new, db) and same_result(sql, new, db):
        return (new, True)
    return (sql, False)
