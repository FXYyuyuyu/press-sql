"""Select two competing results, ground their evidence and retrieve four rewrite demonstrations."""

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from functools import lru_cache

from sqlglot import exp, parse, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify

from ..database import DATASET, ROOT, result
from . import schema, system, templates, user
from .retrieval import query, resource, training


@lru_cache(maxsize=256)
def catalog(ds, db):
    path = ROOT / "data" / ds / "database" / db / (db + ".sqlite")
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    ) as con:
        return {
            table: {
                col: "UNKNOWN"
                for (col,) in con.execute(
                    "SELECT name FROM pragma_table_info(?)", (table,)
                )
            }
            for (table,) in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }


@lru_cache(maxsize=2048)
def bound(ds, db, sql):
    if not sql:
        return None
    try:
        nodes = parse(sql, read="sqlite")
        if len(nodes) != 1 or not isinstance(nodes[0], exp.Select):
            return None
        node = nodes[0]
        tables = list(node.find_all(exp.Table))
        if (
            not tables
            or len({t.name.casefold() for t in tables}) != len(tables)
            or next(node.find_all(exp.Subquery, exp.CTE, exp.Window), None) is not None
        ):
            return None
        if any(
            (
                j.args.get("side") or j.args.get("method") or j.args.get("using")
                for j in node.args.get("joins", [])
            )
        ):
            return None
        node = qualify(
            node,
            dialect="sqlite",
            schema=catalog(ds, db),
            expand_stars=False,
            quote_identifiers=False,
            identify=False,
            validate_qualify_columns=True,
        )
        mapping = {
            t.alias_or_name.casefold(): t.name.casefold()
            for t in node.find_all(exp.Table)
        }
        for c in node.find_all(exp.Column):
            if c.table.casefold() not in mapping:
                return None
            c.set("table", exp.to_identifier(mapping[c.table.casefold()]))
        for t in node.find_all(exp.Table):
            t.set("alias", None)
        return node
    except (SqlglotError, ValueError):
        return None


def predicates(node):
    where = node.args.get("where")

    def terms(e):
        if isinstance(e, exp.And):
            return terms(e.left) + terms(e.right)
        return [e]

    return terms(where.this) if where else []


def tree(sql):
    try:
        nodes = parse(sql, read="sqlite")
    except (SqlglotError, ValueError):
        return None
    return nodes[0] if len(nodes) == 1 and isinstance(nodes[0], exp.Query) else None


def column(col):
    return ".".join((x for x in (col.table, col.name) if x))


def summary(ds, db, sql):
    node = bound(ds, db, sql)
    original = node if node is not None else tree(sql)
    if not isinstance(original, exp.Select):
        return {}
    result = {
        "tables": sorted({x.name for x in original.find_all(exp.Table)}),
        "grouped": bool(original.args.get("group")),
        "ordered": bool(original.args.get("order")),
        "limited": bool(original.args.get("limit")),
    }
    if node is not None:
        known = []
        for x in predicates(node):
            (a, b) = (x.args.get("this"), x.args.get("expression"))
            if isinstance(a, exp.Column) and isinstance(b, exp.Literal):
                known.append(
                    dict(column=column(a), comparison=x.key, literal=str(b.this)[:48])
                )
        result["comparisons"] = known[:8]
        result["other_filter_count"] = len(predicates(node)) - len(known)
    return result


def atoms(ds, db, sql, words):
    return {
        (v["column"].lower(), v["comparison"], v["literal"])
        for v in summary(ds, db, sql).get("comparisons", [])
        if v["literal"]
        and re.search("(?<!\\w)" + re.escape(v["literal"]) + "(?!\\w)", words, re.I)
    }


def message(ds, did, db, tid, options, words):
    payload = {}
    if options:
        order = hashlib.sha256(f"520/{ds}/{did}/{tid}".encode()).digest()[0] % 2
        (a, b) = options[:: 1 if not order else -1]
        cards = []
        for s in (a, b):
            result = packet(ds, db, s)
            conditions = summary(ds, db, s)
            cards.append(
                dict(
                    observed={
                        k: result[k]
                        for k in ("rows", "columns", "sample")
                        if k in result
                    },
                    conditions=conditions,
                    spoken_conditions=sorted(atoms(ds, db, s, words)),
                )
            )
        payload["competing_interpretations"] = cards
    if not payload:
        return ""
    return (
        "Use the following observations only to check the exact dialogue wording. Both current interpretations may be wrong. Keep a prior restriction only when the user still refers to the restricted set. Distinguish returned attributes from columns used for filtering or ranking. Keep your original response format.\n"
        + json.dumps(payload, ensure_ascii=False)
    )


_WORD = re.compile("[a-z0-9_']+")


def _toks(s):
    return {w for w in _WORD.findall((s or "").lower()) if len(w) > 2}


def lexical(q):
    key = _toks(q)
    return sorted(range(len(bank)), key=lambda i: -jac(key, bank[i]["_t"]))


def jac(a, b):
    return len(a & b) / max(len(a | b), 1)


def demos(ids):
    return "".join(
        (
            f"Previous question (self-contained): {r['prev_q']}\nPrevious SQL: {r['prev_sql']}\nFollow-up: {r['cur_q']}\nSELF-CONTAINED: {r['sc']}\nSQL: {r['gold']}\n\n"
            for r in (bank[i] for i in ids)
        )
    )


@lru_cache(None)
def shape(sql):
    try:
        x = parse_one(sql, read="sqlite")
    except Exception:
        return {}
    if not isinstance(x, exp.Select):
        return {}

    def norm(e):
        if not e:
            return ""
        c = e.copy()
        for col in c.find_all(exp.Column):
            col.set("table", None)
        return c.sql(dialect="sqlite", normalize=True)

    def cols(e):
        return (
            tuple(sorted((c.name.lower() for c in e.find_all(exp.Column)))) if e else ()
        )

    fields = tuple((norm(e.unalias()) for e in x.expressions))
    count = list(x.find_all(exp.Count))
    return dict(
        display=fields,
        arity=len(fields),
        distinct=bool(x.args.get("distinct")),
        count="distinct"
        if any((isinstance(i.this, exp.Distinct) for i in count))
        else "rows"
        if count
        else "",
        aggregate=tuple(sorted((i.key for i in x.find_all(exp.AggFunc)))),
        tables=tuple(sorted((i.name.lower() for i in x.find_all(exp.Table)))),
        roles=tuple((cols(j) for j in x.args.get("joins", []))),
        scope=cols(x.args.get("where")),
        **{
            k: norm(x.args.get(k))
            for k in ["where", "having", "order", "group", "limit"]
        },
    )


def op(x, y):
    if x == y:
        return "keep"
    if not x:
        return "add"
    if not y:
        return "drop"
    if isinstance(x, tuple) and isinstance(y, tuple):
        if set(x) < set(y):
            return "extend"
        if set(y) < set(x):
            return "reduce"
    return "replace"


def pattern(a, b, axes):
    return {(k, op(a.get(k), b.get(k))) for k in axes} | {
        (k, "target", b.get(k))
        for k in ("arity", "distinct", "count", "aggregate")
        if k in axes
    }


@lru_cache(None)
def features(i):
    r = bank[i]
    return (shape(r["prev_sql"]), shape(r["gold"]), _toks(r["cur_q"]))


def packet(ds, db, sql):
    (names, rows) = result(sql, db)
    return dict(
        rows=len(rows),
        columns=list(names[:12]),
        sample=[
            [None if x is None else str(x)[:64] for x in row[:12]] for row in rows[:3]
        ],
    )


def contest(db, questions, pool):
    if len(questions) < 2 or questions[-1].strip() == "* I have left the chat *":
        return None
    groups = defaultdict(list)
    for sql in pool:
        item = result(sql, db)
        if not item:
            continue
        (names, rows) = item
        key = (
            len(names),
            tuple(sorted((tuple(map(repr, r)) for r in rows))),
            () if rows else tuple((c.lower() for c in names)),
        )
        groups[key].append(sql)
    top = sorted(groups, key=lambda k: -len(groups[k]))[:2]
    if len(top) < 2 or not all((k[1] for k in top)):
        return None
    (a, b) = [groups[k] for k in top]
    return [a[0], b[0]] if len(b) >= 2 and len(a) - len(b) <= 1 else None


def build_bank():
    source = training(ROOT / "data/sparc/train.json")
    for i, j, sc in resource("rewrites.json"):
        turns = source[i]["interaction"]
        (a, b) = turns[j - 1 : j + 1]
        yield dict(
            prev_q=a["utterance"],
            cur_q=b["utterance"],
            prev_sql=query(a),
            gold=query(b),
            sc=sc,
            _t=_toks(a["utterance"] + " " + b["utterance"]),
        )


bank = list(build_bank())


def retrieve(qs, previous, options):
    anchored = sorted(_toks(" ".join(qs[:-2])) & _toks(previous.replace("_", " ")))
    q = " ".join([*anchored, *qs[-2:]])
    order = lexical(q)
    new = order[:4]
    p = shape(previous)
    (x, y) = map(shape, options)
    axes = sorted((j for j in x.keys() & y.keys() if x[j] != y[j]))
    if axes:
        targets = [pattern(p, c, axes) for c in (x, y)]

        def score(i):
            (before, after, w) = features(i)
            r = pattern(before, after, axes)
            return (
                0.5 * jac(_toks(q), bank[i]["_t"])
                + 0.3 * jac(_toks(qs[-1]), w)
                + 0.2 * max((jac(r, z) for z in targets))
            )

        new[-1] = max(order[3:32], key=score)
    return new


def arbitration(did, db, qs, previous, options):
    instruction = templates.ARBITRATION
    examples = demos(retrieve(qs, previous, options))
    text = (
        "Examples of how to rewrite a follow-up into a self-contained question and answer it:\n\n"
        + examples
    )
    text += "Database schema:\n" + schema(db) + "\n\n"
    if len(qs) > 2:
        text += "Earlier user questions:\n" + "\n".join(qs[:-2]) + "\n"
    text += f"Previous question: {qs[-2]}\nPrevious SQL: {previous}\n\nCurrent question: {qs[-1]}"
    text += "\n\n" + message(DATASET, did, db, len(qs) - 1, options, " ".join(qs))
    return [system(instruction), user(text)]
