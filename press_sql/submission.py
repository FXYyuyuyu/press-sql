"""Final checks on projected aggregates and SQL expression form."""

import re

import sqlglot
from sqlglot import exp

from . import normalize as _N
from . import rewrites
from .database import TABLES as TB

ASK = re.compile(
    "\\b(number|numbers|how many|count|counts|total|amount|sum|average|avg|mean)\\b",
    re.I,
)


def check_order(sql, q, cond):
    try:
        t = sqlglot.parse_one(sql, read="sqlite")
    except Exception:
        return None
    s = t if isinstance(t, exp.Select) else None
    if s is None or not s.args.get("order"):
        return None
    if cond and ASK.search(q):
        return None
    oaggs = {
        a.sql().lower()
        for o in s.args["order"].expressions
        for a in o.find_all(exp.AggFunc)
    }
    oalias = {
        o.this.name.lower()
        for o in s.args["order"].expressions
        if isinstance(o.this, exp.Column)
    }
    keep, drop = ([], [])
    for e in s.expressions:
        inner = e.this if isinstance(e, exp.Alias) else e
        is_agg = isinstance(inner, exp.AggFunc)
        hit = is_agg and (
            inner.sql().lower() in oaggs
            or (isinstance(e, exp.Alias) and e.alias.lower() in oalias)
        )
        (drop if hit else keep).append(e)
    if not drop or not keep or any((x.find(exp.AggFunc) for x in keep)):
        return None
    for e in drop:
        if isinstance(e, exp.Alias):
            for o in s.args["order"].expressions:
                if (
                    isinstance(o.this, exp.Column)
                    and o.this.name.lower() == e.alias.lower()
                ):
                    o.set("this", e.this.copy())
    s.set("expressions", keep)
    return t.sql(dialect="sqlite")


def pks(db):
    t = TB[db]
    tabs = [x.lower() for x in t["table_names_original"]]
    out = set()
    for p in t["primary_keys"]:
        for j in p if isinstance(p, list) else [p]:
            ti, c = t["column_names_original"][j]
            if not isinstance(p, list):
                out.add((tabs[ti], c.lower()))
    return out


def _fix_not(q):
    import re as _re

    return _re.sub("(?i)\\bNOT\\s+([\\w\\.]+)\\s+(IN|LIKE)\\b", "\\1 NOT \\2", q)


def _up(s):
    p = s.parent
    while isinstance(p, (exp.Subquery, exp.Paren)):
        p = p.parent
    return p


def rewrite(sql, db):
    try:
        a = sqlglot.parse_one((sql or "").replace('"', "'"), read="sqlite")
    except Exception:
        return None
    P = pks(db)
    changed = False
    for s in list(a.find_all(exp.Select)):
        al = {}
        for tb in s.find_all(exp.Table):
            if tb.find_ancestor(exp.Select) is s:
                al[(tb.alias_or_name or tb.name).lower()] = tb.name.lower()
        tabs = set(al.values())
        single = len(tabs) == 1 and (not s.args.get("joins"))
        if any(
            (
                (j.args.get("side") or "").upper() in ("LEFT", "RIGHT", "FULL")
                for j in s.args.get("joins") or []
            )
        ):
            continue
        for c in list(s.find_all(exp.Count)):
            if c.find_ancestor(exp.Select) is not s:
                continue
            arg = c.this
            dist = isinstance(arg, exp.Distinct)
            col = arg.expressions[0] if dist and arg.expressions else arg
            if not isinstance(col, exp.Column) or isinstance(col.this, exp.Star):
                continue
            t = (
                al.get(col.table.lower())
                if col.table
                else next(iter(tabs))
                if len(tabs) == 1
                else None
            )
            if t is None or (t, col.name.lower()) not in P:
                continue
            if dist and (not single):
                continue
            c.set("this", exp.Star())
            changed = True
    for s_ in list(a.find_all(exp.Select)):
        g = s_.args.get("group")
        if not g:
            continue
        al = {}
        for tb in s_.find_all(exp.Table):
            if tb.find_ancestor(exp.Select) is s_:
                al[(tb.alias_or_name or tb.name).lower()] = tb.name.lower()
        tabs = set(al.values())

        def tab_of(col):
            return (
                al.get(col.table.lower())
                if col.table
                else next(iter(tabs))
                if len(tabs) == 1
                else None
            )

        cols = [e for e in g.expressions if isinstance(e, exp.Column)]
        if len(cols) != len(g.expressions):
            continue
        keyt = {
            tab_of(c) for c in cols if tab_of(c) and (tab_of(c), c.name.lower()) in P
        }
        keep = [
            c for c in cols if tab_of(c) not in keyt or (tab_of(c), c.name.lower()) in P
        ]
        if 0 < len(keep) < len(cols):
            g.set("expressions", keep)
            changed = True
    import re as _re

    out = _fix_not(a.sql(dialect="sqlite")) if changed else None
    cur = out or sql
    has = any(
        (
            isinstance(p, (exp.In, exp.Exists))
            for s_ in a.find_all(exp.Select)
            if s_.args.get("distinct")
            for p in [_up(s_)]
        )
    )
    if has:
        new = _re.sub(
            "(?i)(\\b(?:IN|EXISTS)\\s*\\(\\s*SELECT\\s+)DISTINCT\\s+", "\\1", cur
        )
        if new != cur:
            out = new
    cur = out or sql
    try:
        n2 = _N.normalize(cur, db)
        if n2 and n2[0] and (n2[0] != cur):
            out = n2[0]
        elif not _N.parses(cur, db):
            r = _N.rewrite(cur)
            if r:
                t2 = sqlglot.parse_one(r, read="sqlite")
                w = t2.find(exp.Where)
                if (
                    w is not None
                    and isinstance(w.this, exp.Paren)
                    and isinstance(w.this.this, exp.Or)
                ):
                    w.set("this", w.this.this)
                    r = _fix_not(t2.sql(dialect="sqlite"))
                if _N.parses(r, db) and _N.same_result(cur, r, db):
                    out = r
    except Exception:
        pass
    cur = out or sql
    try:
        t7 = sqlglot.parse_one((cur or "").replace('"', "'"), read="sqlite")
        hit7 = False
        for s7 in t7.find_all(exp.Select):
            if any(
                (
                    (j.args.get("side") or "").upper() in ("LEFT", "RIGHT", "FULL")
                    for j in s7.args.get("joins") or []
                )
            ):
                continue
            for c7 in s7.find_all(exp.Count):
                if (
                    c7.find_ancestor(exp.Select) is s7
                    and isinstance(c7.this, exp.Column)
                    and (not isinstance(c7.this.this, exp.Star))
                ):
                    c7.set("this", exp.Star())
                    hit7 = True
        if hit7:
            r7 = _fix_not(t7.sql(dialect="sqlite"))
            if _N.same_result(cur, r7, db):
                out = r7
    except Exception:
        pass
    for fn in (
        rewrites.antijoin,
        rewrites.single_key_difference,
        rewrites.derived_alias,
        rewrites.scalar_extreme,
        rewrites.set_membership,
    ):
        try:
            out = fn(out or sql, db) or out
        except (
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            AttributeError,
            sqlglot.errors.SqlglotError,
        ):
            continue
    return out
