"""Extract a private response before candidate repair and voting."""

import os
import re
import sqlite3
from contextlib import closing

import sqlglot
from sqlglot import exp


def _is_valid(sql, db_path):
    if not sql.lstrip().upper().startswith(("SELECT", "WITH")):
        return False
    try:
        with closing(
            sqlite3.connect("file:" + str(db_path) + "?mode=ro", uri=True)
        ) as con:
            con.execute("EXPLAIN " + sql)
        return True
    except (sqlite3.Error, sqlite3.Warning):
        return False


def _normalize_and_truncate(original_sql, valid_db_path):
    original_sql = " ".join(
        original_sql.replace("==", "=").replace("<>", "!=").strip(";").split()
    )
    original_sql = original_sql.replace("INNER JOIN", "JOIN").replace(
        "inner join", "join"
    )
    original_sql = original_sql.replace("LEFT JOIN", "JOIN").replace(
        "left join", "join"
    )
    while True:
        i = original_sql.find(".*")
        if i < 0:
            break
        while i >= 0 and original_sql[i] not in [" ", "("]:
            original_sql = original_sql[:i] + original_sql[i + 1 :]
            i -= 1
    sql = original_sql
    if os.path.exists(valid_db_path):
        while len(sql) > 0 and (not _is_valid(sql, valid_db_path)):
            sql = " ".join(sql.split()[:-1])
    return sql if len(sql) > 0 else original_sql


_LABEL = re.compile("^\\s*[A-Z][A-Z \\-]{1,30}:")


def extract_sql_block(text):
    t = (text or "").replace("```sql", "\n").replace("```", "\n")
    lines = t.splitlines()
    start = None
    for i in range(len(lines) - 1, -1, -1):
        ms = list(re.finditer("(?i)\\bSQL\\s*:\\s*", lines[i]))
        for m in reversed(ms):
            rest = lines[i][m.end() :].strip()
            if re.match("(?i)(SELECT|WITH)\\b", rest) or (
                not rest
                and i + 1 < len(lines)
                and re.match("(?i)\\s*(SELECT|WITH)\\b", lines[i + 1])
            ):
                start = (i, rest)
                break
        if start:
            break
    if start is None:
        for i in range(len(lines) - 1, -1, -1):
            if re.match("(?i)\\s*(SELECT|WITH)\\b", lines[i]):
                start = (i, lines[i].strip())
                break
    if start is None:
        return ""
    i, first = start
    parts = [first]
    for l in lines[i + 1 :]:
        if not l.strip() or _LABEL.match(l):
            break
        cont = (
            re.match(
                "(?i)\\s*(FROM|WHERE|JOIN|INNER|LEFT|RIGHT|CROSS|NATURAL|ON|AND|OR|NOT|GROUP|ORDER|HAVING|LIMIT|OFFSET|UNION|INTERSECT|EXCEPT|SELECT|WITH|AS|CASE|WHEN|THEN|ELSE|END|IN|EXISTS|BETWEEN|LIKE|IS|DESC|ASC)\\b",
                l,
            )
            or re.match("\\s*[(),*=<>!+\\-/|]", l)
            or l[:1] in " \t"
            or parts[-1].rstrip().endswith((",", "("))
        )
        if not cont:
            break
        parts.append(l.strip())
    return " ".join(" ".join(parts).split()).strip().rstrip(";").strip()


def structured_postprocess(response, valid_db_path):
    if not response:
        return ""
    response = re.sub("(?is)<think>.*?</think>", "", response)
    response = re.sub("(?is)^.*</think>", "", response)
    sql = extract_sql_block(response)
    if not sql.upper().startswith(("SELECT", "WITH")):
        for line in reversed(response.splitlines()):
            s = line.strip().strip("`").strip()
            if s.upper().startswith("SELECT"):
                sql = s
                break
        else:
            i = response.upper().rfind("SELECT")
            sql = response[i:] if i >= 0 else ""
    fence = sql.find("```")
    if fence >= 0:
        sql = sql[:fence]
    return _normalize_and_truncate(sql, valid_db_path)


class _ValueMap(dict):
    def __init__(self, values, db_path):
        super().__init__(values)
        self.db_path = db_path


_MAP_CACHE = {}
NUM_RE = re.compile("-?\\d+(\\.\\d+)?$")


def build_value_map(db_path, cap_per_col=3000):
    if db_path in _MAP_CACHE:
        return _MAP_CACHE[db_path]
    out = _ValueMap({}, db_path)
    if not os.path.exists(db_path):
        _MAP_CACHE[db_path] = out
        return out
    try:
        conn = sqlite3.connect("file:" + str(db_path) + "?mode=ro", uri=True)
        conn.text_factory = lambda b: str(b, "utf-8", "ignore")
        cur = conn.cursor()
        tabs = [
            r[0]
            for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        ]
        for tab in tabs:
            try:
                cols = [
                    r[1] for r in cur.execute(f'PRAGMA table_info("{tab}")').fetchall()
                ]
            except Exception:
                continue
            for col in cols:
                try:
                    rows = cur.execute(
                        f'SELECT DISTINCT "{col}" FROM "{tab}" LIMIT {cap_per_col}'
                    ).fetchall()
                except Exception:
                    continue
                for (v,) in rows:
                    if isinstance(v, str) and v and (not NUM_RE.match(v.strip())):
                        out.setdefault(v.lower(), v)
        conn.close()
    except Exception:
        pass
    _MAP_CACHE[db_path] = out
    return out


def snap_literals(sql, value_map):
    if not value_map or not sql:
        return sql
    for quote in ("'", '"'):
        pat = re.compile(quote + "([^" + quote + "]*)" + quote)

        def repl(m):
            exact = value_map.get(m.group(1).lower())
            return (
                f"{quote}{exact}{quote}"
                if exact and exact != m.group(1)
                else m.group(0)
            )

        sql = pat.sub(repl, sql)
    return sql


def _drop_order_agg(sql):
    try:
        t = sqlglot.parse_one(sql, read="sqlite")
    except Exception:
        return None
    s = t if isinstance(t, exp.Select) else None
    if s is None or not s.args.get("order"):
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
        hit = isinstance(inner, exp.AggFunc) and (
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


def _drop_having_agg(sql):
    try:
        t = sqlglot.parse_one(sql, read="sqlite")
    except Exception:
        return None
    s = t if isinstance(t, exp.Select) else None
    if s is None or not s.args.get("having") or s.args.get("order"):
        return None
    hag = {a.sql().lower() for a in s.args["having"].find_all(exp.AggFunc)}
    keep = [
        e
        for e in s.expressions
        if not (e.this if isinstance(e, exp.Alias) else e).sql().lower() in hag
    ]
    if (
        len(keep) == len(s.expressions)
        or not keep
        or any((x.find(exp.AggFunc) for x in keep))
    ):
        return None
    s.set("expressions", keep)
    return t.sql(dialect="sqlite")


def fix(sql):
    return _drop_order_agg(sql) or _drop_having_agg(sql) or sql


def _extract_sql(text):
    b = extract_sql_block(text)
    if b:
        return b
    t = (text or "").replace("```sql", "").replace("```", "")
    m = re.search("(?is)\\b(SELECT\\b.+)", t)
    return " ".join(m.group(1).split()) if m else ""
