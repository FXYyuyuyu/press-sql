"""Result-checked rewrites for exclusions, derived tables and scalar extrema."""

import re

import sqlglot
from sqlglot import exp

from . import normalize as N
from .database import TABLES as TB


def _fix_not(q):
    return re.sub("(?i)\\bNOT\\s+([\\w\\.]+)\\s+(IN|LIKE)\\b", "\\1 NOT \\2", q)


def _conj(e):
    if isinstance(e, exp.And):
        return _conj(e.left) + _conj(e.right)
    if isinstance(e, exp.Paren) and isinstance(e.this, exp.And):
        return _conj(e.this)
    return [e]


def _and(xs):
    out = xs[0]
    for x in xs[1:]:
        out = exp.And(this=out, expression=x)
    return out


def _aliases(s):
    return {
        (t.alias_or_name or t.name).lower(): t.name.lower()
        for t in s.find_all(exp.Table)
        if t.find_ancestor(exp.Select) is s
    }


def _not_exists(a):
    changed = False
    for ex in list(a.find_all(exp.Exists)):
        par = ex.parent
        if not isinstance(par, exp.Not) or not isinstance(ex.this, exp.Select):
            continue
        sub, outer = (ex.this, par.find_ancestor(exp.Select))
        if (
            outer is None
            or not sub.args.get("where")
            or sub.args.get("group")
            or sub.args.get("joins")
        ):
            continue
        oal, ial = (_aliases(outer), _aliases(sub))
        is_outer = (
            lambda c: bool(c.table)
            and c.table.lower() in oal
            and (c.table.lower() not in ial)
        )
        is_inner = (
            lambda c: bool(c.table)
            and c.table.lower() in ial
            or (not c.table and len(ial) == 1)
        )
        conj = _conj(sub.args["where"].this)
        corr = [
            c
            for c in conj
            if isinstance(c, exp.EQ)
            and isinstance(c.left, exp.Column)
            and isinstance(c.right, exp.Column)
            and (is_outer(c.left) != is_outer(c.right))
            and (is_inner(c.left) or is_inner(c.right))
        ]
        if len(corr) != 1:
            continue
        rest = [c for c in conj if c is not corr[0]]
        if any((is_outer(col) for c in rest for col in c.find_all(exp.Column))):
            continue
        oc, ic = (
            (corr[0].left, corr[0].right)
            if is_outer(corr[0].left)
            else (corr[0].right, corr[0].left)
        )
        ns = sub.copy()
        ns.set("expressions", [ic.copy()])
        ns.set("distinct", None)
        ns.set(
            "where", exp.Where(this=_and([r.copy() for r in rest])) if rest else None
        )
        par.replace(exp.Not(this=exp.In(this=oc.copy(), query=exp.Subquery(this=ns))))
        changed = True
    return changed


def _left_anti(a):
    changed = False
    for s in list(a.find_all(exp.Select)):
        js = s.args.get("joins") or []
        if (
            len(js) != 1
            or (js[0].args.get("side") or "").upper() != "LEFT"
            or (not s.args.get("where"))
        ):
            continue
        j = js[0]
        b = j.this
        if not isinstance(b, exp.Table):
            continue
        on = j.args.get("on")
        if (
            not isinstance(on, exp.EQ)
            or not isinstance(on.left, exp.Column)
            or (not isinstance(on.right, exp.Column))
        ):
            continue
        bal = (b.alias_or_name or b.name).lower()
        bc = [c for c in (on.left, on.right) if (c.table or "").lower() == bal]
        ac = [
            c for c in (on.left, on.right) if (c.table or "").lower() != bal and c.table
        ]
        if len(bc) != 1 or len(ac) != 1:
            continue
        conj = _conj(s.args["where"].this)
        isn = [
            c
            for c in conj
            if isinstance(c, exp.Is)
            and isinstance(c.this, exp.Column)
            and ((c.this.table or "").lower() == bal)
            and isinstance(c.expression, exp.Null)
        ]
        if len(isn) != 1:
            continue
        rest = [c for c in conj if c is not isn[0]]
        used = [
            c
            for c in s.find_all(exp.Column)
            if (c.table or "").lower() == bal
            and c.find_ancestor(exp.Join) is None
            and (not any((c is x or c in list(x.find_all(exp.Column)) for x in isn)))
        ]
        if used:
            continue
        sub = exp.Select(expressions=[exp.column(bc[0].name)]).from_(
            exp.Table(this=exp.to_identifier(b.name))
        )
        cond = exp.Not(this=exp.In(this=ac[0].copy(), query=exp.Subquery(this=sub)))
        s.set("joins", None)
        s.set("where", exp.Where(this=_and([r.copy() for r in rest] + [cond])))
        changed = True
    return changed


def antijoin(sql, db):
    try:
        a = sqlglot.parse_one((sql or "").replace('"', "'"), read="sqlite")
    except Exception:
        return None
    if not _not_exists(a) | _left_anti(a):
        return None
    out = _fix_not(a.sql(dialect="sqlite"))
    try:
        if not N.parses(out, db) or not N.same_result(sql, out, db):
            return None
    except Exception:
        return None
    return out


def _pk(db):
    t = TB[db]
    tabs = [x.lower() for x in t["table_names_original"]]
    out = {}
    for p in t["primary_keys"]:
        if isinstance(p, int):
            ti, c = t["column_names_original"][p]
            out[tabs[ti]] = c.lower()
    return out


def _check(sql, out, db):
    try:
        return (
            out
            if out and out != sql and N.parses(out, db) and N.same_result(sql, out, db)
            else None
        )
    except Exception:
        return None


def _parse(sql):
    try:
        return sqlglot.parse_one((sql or "").replace('"', "'"), read="sqlite")
    except Exception:
        return None


def single_key_difference(sql, db):
    a = _parse(sql)
    if (
        not isinstance(a, exp.Select)
        or a.args.get("joins")
        or any((a.args.get(k) for k in ("group", "order", "limit", "having")))
        or (len(a.expressions) != 1)
    ):
        return None
    w = a.args.get("where")
    if (
        w is None
        or not isinstance(w.this, exp.Not)
        or (not isinstance(w.this.this, exp.In))
    ):
        return None
    inn = w.this.this
    q = inn.args.get("query")
    if q is None:
        return None
    sub = q.this if isinstance(q, exp.Subquery) else q
    tabs = [t for t in a.find_all(exp.Table) if t.find_ancestor(exp.Select) is a]
    if (
        len(tabs) != 1
        or not isinstance(inn.this, exp.Column)
        or (not isinstance(a.expressions[0], exp.Column))
    ):
        return None
    k = _pk(db).get(tabs[0].name.lower())
    if not k or inn.this.name.lower() != k or a.expressions[0].name.lower() != k:
        return None
    left = exp.Select(expressions=[a.expressions[0].copy()]).from_(tabs[0].copy())
    out = exp.Except(this=left, expression=sub.copy(), distinct=True)
    return _check(sql, _fix_not(out.sql(dialect="sqlite")), db)


def derived_alias(sql, db):
    a = _parse(sql)
    if a is None:
        return None
    changed = False
    for s in a.find_all(exp.Select):
        fr = s.args.get("from") or s.args.get("from_")
        if fr is None or not isinstance(fr.this, exp.Subquery) or (not fr.this.alias):
            continue
        al = fr.this.alias.lower()
        if any(
            (
                (c.table or "").lower() == al
                for c in s.find_all(exp.Column)
                if c.find_ancestor(exp.Select) is s
            )
        ):
            continue
        fr.this.set("alias", None)
        changed = True
    return _check(sql, _fix_not(a.sql(dialect="sqlite")), db) if changed else None


def scalar_extreme(sql, db):
    a = _parse(sql)
    if not isinstance(a, exp.Select) or any(
        (a.args.get(k) for k in ("group", "order", "limit", "having"))
    ):
        return None
    w = a.args.get("where")
    if w is None or not isinstance(w.this, exp.EQ):
        return None
    l, r = (w.this.left, w.this.right)
    if isinstance(l, exp.Subquery):
        l, r = (r, l)
    if (
        not isinstance(l, exp.Column)
        or not isinstance(r, exp.Subquery)
        or (not isinstance(r.this, exp.Select))
    ):
        return None
    sub = r.this
    if sub.args.get("where") or sub.args.get("joins") or len(sub.expressions) != 1:
        return None
    agg = sub.expressions[0]
    if (
        not isinstance(agg, (exp.Max, exp.Min))
        or not isinstance(agg.this, exp.Column)
        or agg.this.name.lower() != l.name.lower()
    ):
        return None
    a.set("where", None)
    a = a.order_by(
        exp.Ordered(
            this=l.copy(),
            desc=isinstance(agg, exp.Max),
            nulls_first=isinstance(agg, exp.Min),
        )
    ).limit(1)
    out = _fix_not(a.sql(dialect="sqlite"))
    try:
        return out if N.parses(out, db) else None
    except Exception:
        return None


def set_membership(sql, db):
    a = _parse(sql)
    if (
        not isinstance(a, exp.Select)
        or a.args.get("group")
        or (not a.args.get("where"))
    ):
        return None
    PK = _pk(db)

    def conj(e):
        if isinstance(e, exp.And):
            return conj(e.left) + conj(e.right)
        return [e]

    cs = conj(a.args["where"].this)
    ins = [
        c
        for c in cs
        if isinstance(c, exp.In)
        and isinstance(c.this, exp.Column)
        and (c.args.get("query") is not None)
    ]
    if len(ins) != 1:
        return None
    inn = ins[0]
    q = inn.args["query"]
    sub = q.this if isinstance(q, exp.Subquery) else q
    if (
        not isinstance(sub, exp.Select)
        or sub.args.get("joins")
        or any(
            (sub.args.get(k) for k in ("group", "limit", "order", "having", "distinct"))
        )
        or (len(sub.expressions) != 1)
    ):
        return None
    ts = [t for t in sub.find_all(exp.Table) if t.find_ancestor(exp.Select) is sub]
    if len(ts) != 1 or not isinstance(sub.expressions[0], exp.Column):
        return None
    t2 = ts[0].name
    k = PK.get(t2.lower())
    if not k or sub.expressions[0].name.lower() != k:
        return None
    otabs = [t for t in a.find_all(exp.Table) if t.find_ancestor(exp.Select) is a]
    if t2.lower() in {t.name.lower() for t in otabs}:
        return None
    unq = [
        c
        for c in a.find_all(exp.Column)
        if c.find_ancestor(exp.Select) is a and (not c.table)
    ]
    if unq:
        if len(otabs) != 1:
            return None
        for c in unq:
            c.set("table", exp.to_identifier(otabs[0].alias_or_name))
    rest = [c for c in cs if c is not inn]
    w2 = sub.args.get("where")
    if w2 is not None:
        cond = w2.this.copy()
        for col in cond.find_all(exp.Column):
            if not col.table:
                col.set("table", exp.to_identifier(t2))
        rest.append(cond)
    a.set(
        "joins",
        (a.args.get("joins") or [])
        + [
            exp.Join(
                this=exp.Table(this=exp.to_identifier(t2)),
                on=exp.EQ(this=inn.this.copy(), expression=exp.column(k, table=t2)),
            )
        ],
    )
    if rest:
        w = rest[0]
        for r in rest[1:]:
            w = exp.And(this=w, expression=r)
        a.set("where", exp.Where(this=w))
    else:
        a.set("where", None)
    return _check(sql, _fix_not(a.sql(dialect="sqlite")), db)
