"""Carry exclusion scope forward only when the observed bags agree."""

import re
import sqlite3
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

COMPARISONS = (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE, exp.Like, exp.Between)


def parse_exclusion(sql):
    if not sql or "not" not in sql.lower():
        return None
    try:
        root = parse_one(sql, read="sqlite")
    except (SqlglotError, ValueError):
        return None
    if not isinstance(root, exp.Select) or not root.args.get("where"):
        return None
    if any(
        (
            root.args.get(k)
            for k in (
                "group",
                "having",
                "order",
                "limit",
                "offset",
                "with",
                "with_",
                "qualify",
            )
        )
    ):
        return None
    if not all((isinstance(p, exp.Column) for p in root.expressions)):
        return None
    condition = root.args["where"].this
    parts = list(condition.flatten()) if isinstance(condition, exp.And) else [condition]
    exclusions = [
        p for p in parts if isinstance(p, exp.Not) and isinstance(p.this, exp.In)
    ]
    if len(exclusions) != 1:
        return None
    anchor = exclusions[0]
    membership = anchor.this
    sub = membership.args.get("query")
    if not isinstance(membership.this, exp.Column) or not isinstance(sub, exp.Subquery):
        return None
    query = sub.this
    if not isinstance(query, exp.Select) or len(query.expressions) != 1:
        return None
    value = query.expressions[0]
    if not isinstance(value, exp.Column) or any(
        (query.args.get(k) for k in ("limit", "offset", "group", "having"))
    ):
        return None
    return (root, parts, anchor, query)


def has_value_filter(query):
    where = query.args.get("where")
    if not where:
        return False
    for node in where.walk():
        if isinstance(node, COMPARISONS) and node.find_ancestor(exp.Select) is query:
            operands = list(node.args.values())
            if any((isinstance(x, exp.Column) for x in operands)) and any(
                (isinstance(x, exp.Literal) for x in operands)
            ):
                return True
    return False


def difference_sql(parsed):
    root, parts, anchor, _ = parsed

    def branch(include):
        result = root.copy()
        clauses = [p.copy() for p in parts if p is not anchor]
        if include:
            clauses.append(anchor.this.copy())
        result.set("where", exp.Where(this=exp.and_(*clauses)) if clauses else None)
        return result

    return exp.Except(this=branch(False), expression=branch(True), distinct=True).sql(
        dialect="sqlite"
    )


NEGATION = re.compile(
    "\\b(?:no|not|without|except|excluding|exclude|excluded|neither|never|remove|other than)\\b|n['’]t\\b",
    re.I,
)


def propose(question, prediction, previous=None):
    parsed = parse_exclusion(prediction)
    if not parsed or not has_value_filter(parsed[3]):
        return (prediction, None)
    signature = parsed[2].this.args["query"].sql(dialect="sqlite", normalize=True)
    if not NEGATION.search(question) and signature != previous:
        return (prediction, None)
    return (difference_sql(parsed), signature)


def observed(connection, sql):
    deadline = time.monotonic() + 5
    connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
    cursor = connection.execute(sql)
    records = cursor.fetchmany(20001)
    if cursor.description is None or len(records) > 20000:
        return None
    bag = Counter((tuple(((type(v), v) for v in row)) for row in records))
    return (len(cursor.description), bag)


def submit(question, sql, database, previous=None):
    proposal, signature = propose(question, sql, previous)
    if signature is None:
        return (sql, None, "ineligible")
    try:
        with closing(
            sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True)
        ) as con:
            con.execute("BEGIN")
            first, second = (observed(con, sql), observed(con, proposal))
    except (sqlite3.Error, sqlite3.Warning):
        return (sql, None, "unavailable")
    if first is None or second is None:
        return (sql, None, "unavailable")
    if first != second:
        return (sql, None, "different")
    return (proposal, signature, "empty" if not first[1] else "equal")
