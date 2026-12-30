"""Repair ambiguous join syntax, unsupported literals and unmatched-row queries."""

import difflib
import re
import sqlite3
from collections import defaultdict
from functools import lru_cache

import sqlglot
from sqlglot import exp

from .database import TABLES as TB
from .database import path as DBP
from .database import schema_fields

NUM_RE = re.compile("^-?\\d+(\\.\\d+)?$")


def load_schema():
    dbs = TB.values()
    out = {}
    for db in dbs:
        tabs = [t.lower() for t in db["table_names_original"]]
        cols = [(c[0], c[1].lower()) for c in db["column_names_original"]]
        types = db["column_types"]
        fk = set()
        for a, b in db["foreign_keys"]:
            ta, ca = (tabs[cols[a][0]], cols[a][1])
            tb, cb = (tabs[cols[b][0]], cols[b][1])
            fk.add(((ta, ca), (tb, cb)))
            fk.add(((tb, cb), (ta, ca)))
        col_types = defaultdict(set)
        tab_cols = defaultdict(set)
        for (ti, cn), ty in zip(cols, types):
            if ti >= 0:
                col_types[cn].add(ty)
                tab_cols[tabs[ti]].add(cn)
        out[db["db_id"]] = {
            "fk": fk,
            "col_types": dict(col_types),
            "tab_cols": dict(tab_cols),
            "tables": set(tabs),
        }
    return out


_DOM_CACHE = {}


def col_domains(db_path):
    if db_path in _DOM_CACHE:
        return _DOM_CACHE[db_path]
    import sqlite3

    dom = defaultdict(set)
    try:
        conn = sqlite3.connect("file:" + str(db_path) + "?mode=ro", uri=True)
        conn.text_factory = lambda b: str(b, "utf-8", "ignore")
        cur = conn.cursor()
        for (tab,) in cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall():
            try:
                cols = [
                    r[1] for r in cur.execute(f'PRAGMA table_info("{tab}")').fetchall()
                ]
                for col in cols:
                    for (v,) in cur.execute(
                        f'SELECT DISTINCT "{col}" FROM "{tab}" LIMIT 3000'
                    ).fetchall():
                        if isinstance(v, str):
                            dom[col.lower()].add(v.strip().lower())
            except Exception:
                continue
        conn.close()
    except Exception:
        pass
    _DOM_CACHE[db_path] = dict(dom)
    return _DOM_CACHE[db_path]


def parse(sql):
    try:
        return sqlglot.parse_one(sql.replace('"', "'"), read="sqlite")
    except Exception:
        return None


def alias_map(ast, schema_tabs):
    m = {}
    for t in ast.find_all(exp.Table):
        name = (t.name or "").lower()
        if name in schema_tabs:
            m[(t.alias or t.name).lower()] = name
            m[name] = name
    return m


def repair_join(sql, sch, support):
    ast = parse(sql)
    if ast is None:
        return (None, 0, 0)
    amap = alias_map(ast, sch["tables"])
    tab_alias = {}
    for t in ast.find_all(exp.Table):
        name = (t.name or "").lower()
        if name in sch["tables"] and name not in tab_alias:
            tab_alias[name] = t.alias or t.name
    by_pair = defaultdict(list)
    for edge in support:
        e = sorted(edge)
        if len(e) == 2:
            by_pair[frozenset((e[0][0], e[1][0]))].append((e[0], e[1]))
    nvio = nfix = 0

    def resolve(col):
        tab = (col.table or "").lower()
        tab = amap.get(tab, tab)
        name = (col.name or "").lower()
        if not tab:
            owners = [
                t for t in set(amap.values()) if name in sch["tab_cols"].get(t, set())
            ]
            tab = owners[0] if len(owners) == 1 else ""
        return (tab, name)

    for eq in list(ast.find_all(exp.EQ)):
        l, r = (eq.left, eq.right)
        if not (isinstance(l, exp.Column) and isinstance(r, exp.Column)):
            continue
        tl, tr = (resolve(l), resolve(r))
        if not (tl[0] and tr[0]) or tl[0] == tr[0]:
            continue
        if frozenset((tl, tr)) in support or tl[1] == tr[1]:
            continue
        nvio += 1
        edges = by_pair.get(frozenset((tl[0], tr[0])), [])
        if len(edges) == 1:
            (ea_t, ea_c), (eb_t, eb_c) = edges[0]
            qa = tab_alias.get(ea_t, ea_t)
            qb = tab_alias.get(eb_t, eb_t)
            eq.set("this", exp.column(ea_c, table=qa))
            eq.set("expression", exp.column(eb_c, table=qb))
            nfix += 1
    if nfix == 0:
        return (None, nvio, 0)
    try:
        return (ast.sql(dialect="sqlite"), nvio, nfix)
    except Exception:
        return (None, nvio, nfix)


def fuzzy_candidates(lit, domain):
    if not domain:
        return None
    b = difflib.get_close_matches(lit, list(domain), n=2, cutoff=0.85)
    if b and (
        len(b) == 1
        or difflib.SequenceMatcher(None, lit, b[0]).ratio()
        - difflib.SequenceMatcher(None, lit, b[1]).ratio()
        > 0.05
    ):
        return b[0]
    contain = [v for v in domain if lit in v or v in lit]
    if len(contain) == 1:
        return contain[0]
    best = difflib.get_close_matches(lit, list(domain), n=2, cutoff=0.75)
    if len(best) >= 1 and (
        len(best) == 1
        or difflib.SequenceMatcher(None, lit, best[0]).ratio()
        - difflib.SequenceMatcher(None, lit, best[1]).ratio()
        > 0.05
    ):
        return best[0]
    return None


def exact_case(db_path, col, lowered):
    import sqlite3

    try:
        conn = sqlite3.connect("file:" + str(db_path) + "?mode=ro", uri=True)
        conn.text_factory = lambda b: str(b, "utf-8", "ignore")
        cur = conn.cursor()
        for (tab,) in cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall():
            cols = [r[1] for r in cur.execute(f'PRAGMA table_info("{tab}")').fetchall()]
            for c in cols:
                if c.lower() != col:
                    continue
                for (v,) in cur.execute(
                    f'SELECT DISTINCT "{c}" FROM "{tab}" LIMIT 3000'
                ).fetchall():
                    if isinstance(v, str) and v.strip().lower() == lowered:
                        return v.strip()
    except Exception:
        pass
    return None


def repair_value(sql, db_path):
    ast = parse(sql)
    if ast is None:
        return (None, 0, 0)
    dom = col_domains(db_path)
    nfired = nsub = 0
    for cmp_t in (exp.EQ, exp.NEQ):
        for node in ast.find_all(cmp_t):
            l, r = (node.left, node.right)
            col, lit_node = (None, None)
            if isinstance(l, exp.Column) and isinstance(r, exp.Literal) and r.is_string:
                col, lit_node = (l, r)
            elif (
                isinstance(r, exp.Column) and isinstance(l, exp.Literal) and l.is_string
            ):
                col, lit_node = (r, l)
            if col is None:
                continue
            lit = lit_node.this.strip()
            if NUM_RE.match(lit):
                continue
            cname = (col.name or "").lower()
            d = dom.get(cname)
            if d is None or lit.lower() in d:
                continue
            nfired += 1
            hit = fuzzy_candidates(lit.lower(), d)
            if hit is None:
                continue
            exactv = exact_case(db_path, cname, hit) or hit
            lit_node.set("this", exactv)
            nsub += 1
    if nsub == 0:
        return (None, nfired, 0)
    try:
        return (ast.sql(dialect="sqlite"), nfired, nsub)
    except Exception:
        return (None, nfired, nsub)


def flat_and(n):
    if isinstance(n, exp.And):
        return flat_and(n.this) + flat_and(n.expression)
    if isinstance(n, exp.Paren):
        return flat_and(n.this)
    return [n]


def repair_null_join(sql, db):
    a = parse_join(sql, db)
    if a is None:
        return (sql, False)
    a = a.copy()
    changed = False
    for sel in a.find_all(exp.Select):
        wh = sel.args.get("where")
        if wh is None:
            continue
        nulls = {
            ((x.this.table or "").lower(), x.this.name.lower())
            for x in flat_and(wh.this)
            if isinstance(x, exp.Is)
            and isinstance(x.this, exp.Column)
            and isinstance(x.expression, exp.Null)
        }
        if not nulls:
            continue
        for j in sel.args.get("joins") or []:
            if (
                j.args.get("side")
                or (j.args.get("kind") or "INNER").upper() != "INNER"
                or (not isinstance(j.this, exp.Table))
            ):
                continue
            al, t = (j.this.alias_or_name.lower(), j.this.name.lower())
            keys = set(schema_fields(db)[1].get(t, set()))
            on = j.args.get("on")
            if on is not None:
                keys |= {
                    c.name.lower()
                    for c in on.find_all(exp.Column)
                    if (c.table or "").lower() == al
                }
            if any((q == al and c in keys for q, c in nulls)):
                j.set("side", "LEFT")
                j.set("kind", None)
                changed = True
    return (a.sql(dialect="sqlite") if changed else sql, changed)


def uncast(sql):
    if not sql or not re.search("\\bcast\\s*\\(", sql, re.I):
        return sql
    try:
        a = sqlglot.parse_one(sql, read="sqlite")
    except Exception:
        return sql
    return a.transform(lambda n: n.this if isinstance(n, exp.Cast) else n).sql(
        dialect="sqlite"
    )


SCHEMA = load_schema()


def parse_join(sql, db):
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
        columns = {v for cols in SCHEMA[db]["tab_cols"].values() for v in cols}
        for c in list(tree.find_all(exp.Column)):
            if (
                not c.table
                and c.this.args.get("quoted")
                and (c.name.lower() not in columns)
            ):
                c.replace(exp.Literal.string(c.name))
        return tree
    except (ValueError, sqlglot.errors.SqlglotError, AttributeError):
        return None


@lru_cache(8192)
def repair(sql, db):
    if not sql:
        return ""
    schema = SCHEMA[db]
    try:
        support = {frozenset(pair) for pair in schema["fk"]}
        sql = repair_join(sql, schema, support)[0] or sql
        sql = repair_value(sql, DBP(db))[0] or sql
        sql = repair_null_join(sql, db)[0]
        return uncast(sql)
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        sqlite3.Error,
        sqlglot.errors.SqlglotError,
    ):
        return sql
