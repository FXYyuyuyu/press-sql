"""Verify entity count and follow-up references against the previous evidence."""

import re
import sqlite3
import time
from collections import Counter

from exec_eval import postprocess, remove_distinct, result_eq
from sqlglot import exp

from . import perturb as G
from .database import execute, parse, schema_fields


def probe_seed(kind, index, k):
    """Keep the two deterministic seed namespaces used for the paper's count checks."""
    namespace = {"count": 353, "reference": 355}[kind]
    return f"e{namespace}-{index}-{k}"


def singular(s):
    if s.endswith("ies"):
        return s[:-3] + "y"
    if s.endswith("s") and (not s.endswith("ss")):
        return s[:-1]
    return s


def counted_phrase(q):
    if re.search("\\b(each|per|every|by)\\b", q, re.I):
        return None
    m = re.search(
        "\\b(?:how many|number of)\\s+(?:the\\s+)?(?:(?:total|different|distinct)\\s+)*(.+?)(?=\\s+(?:are|is|have|has|had|do|does|did|with|who|that|which|were|was|in|from|at|over|under|of|for|on|can|there)\\b|[?.!,]|$)",
        q,
        re.I,
    )
    return (
        {singular(x) for x in re.findall("[a-z]+", m.group(1).lower())} if m else None
    )


def structural(sql, db, q):
    phrase = counted_phrase(q)
    if not phrase:
        return None
    t = parse(sql)
    if not isinstance(t, exp.Select) or len(list(t.find_all(exp.Select))) != 1:
        return None
    if any(
        (
            t.args.get(k)
            for k in ["order", "limit", "offset", "with", "with_", "distinct"]
        )
    ):
        return None
    if len(t.expressions) != 1:
        return None
    a = t.expressions[0]
    a = a.this if isinstance(a, exp.Alias) else a
    if not isinstance(a, exp.Count):
        return None
    group = t.args.get("group")
    having = t.args.get("having")
    if (
        not group
        or len(group.expressions) != 1
        or (not isinstance(group.expressions[0], exp.Column))
        or (not having)
        or (not list(having.find_all(exp.Count)))
    ):
        return None
    fields, pks, fks = schema_fields(db)
    key = group.expressions[0]
    aliases = {x.alias_or_name.lower(): x.name.lower() for x in t.find_all(exp.Table)}
    if key.table:
        owner = aliases.get(key.table.lower())
    else:
        owners = [
            tb for tb in aliases.values() if key.name.lower() in fields.get(tb, set())
        ]
        owner = owners[0] if len(owners) == 1 else None
    if not owner:
        return None
    entities = []
    if pks.get(owner) == {key.name.lower()}:
        entities.append(owner)
    entities.extend(
        (
            parent
            for child, c, parent, p in fks
            if child == owner and c == key.name.lower() and (pks.get(parent) == {p})
        )
    )
    matches = [
        tb
        for tb in set(entities)
        if {singular(w) for w in re.findall("[a-z]+", tb.replace("_", " ").lower())}
        <= phrase
    ]
    if len(matches) != 1:
        return None
    inner = t.copy()
    inner.set("expressions", [key.copy()])
    pred = exp.Not(this=exp.Is(this=key.copy(), expression=exp.Null()))
    wh = inner.args.get("where")
    inner.set("where", exp.Where(this=exp.and_(wh.this.copy(), pred) if wh else pred))
    outer = exp.select(exp.Count(this=exp.Star())).from_(
        exp.Subquery(
            this=inner, alias=exp.TableAlias(this=exp.to_identifier("counted_entities"))
        )
    )
    return dict(sql=outer.sql(dialect="sqlite"), entity=matches[0], key=key.sql())


def prove(sql, p, db, index, all_sql):
    import sqlite3
    import time

    norm = lambda s: remove_distinct(postprocess(s))
    lits = G.sql_literals(all_sql)
    different = 0
    for k in range(8):
        con = G.build(db, lits, probe_seed("count", index, k))
        try:

            def run(s):
                start = time.monotonic()
                con.set_progress_handler(
                    lambda: int(time.monotonic() - start > 3), 10000
                )
                rows = con.execute(norm(s)).fetchmany(20001)
                if len(rows) > 20000:
                    raise OverflowError("row cap")
                return sorted((tuple(map(repr, row)) for row in rows))

            old = run(sql)
            new = run(p["sql"])
            if len(new) != 1 or len(new[0]) != 1:
                return None
            different += old != new
        except (sqlite3.Error, OverflowError):
            return None
        finally:
            con.close()
    return (
        dict(p, proof=dict(inference_copies=8, changed_copies=different))
        if different >= 2
        else None
    )


WORDS = dict(
    zip(
        "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split(),
        range(1, 21),
    )
)


def match_table(phrase, table):
    return {
        singular(w) for w in re.findall("[a-z]+", table.lower().replace("_", " "))
    } <= phrase


def identity(col, tree, db):
    fields, pks, fks = schema_fields(db)
    tables = [
        t for t in tree.find_all(exp.Table) if t.find_ancestor(exp.Select) is tree
    ]
    al = {t.alias_or_name.lower(): t.name.lower() for t in tables}
    if col.table:
        owner = al.get(col.table.lower())
    else:
        owners = [tb for tb in al.values() if col.name.lower() in fields.get(tb, set())]
        owner = owners[0] if len(owners) == 1 else None
    if not owner:
        return []
    out = []
    if pks.get(owner) == {col.name.lower()}:
        out.append(owner)
    out.extend(
        (
            parent
            for child, c, parent, p in fks
            if child == owner and c == col.name.lower() and (pks.get(parent) == {p})
        )
    )
    return list(set(out))


def contract(sql, db, q):
    phrase = counted_phrase(q)
    tree = parse(sql)
    if not phrase or not isinstance(tree, exp.Select) or len(tree.expressions) != 1:
        return None
    a = tree.expressions[0]
    a = a.this if isinstance(a, exp.Alias) else a
    if not isinstance(a, exp.Count) or isinstance(a.this, exp.Distinct):
        return None
    if any(
        (
            tree.args.get(k)
            for k in [
                "group",
                "having",
                "order",
                "limit",
                "offset",
                "distinct",
                "with",
                "with_",
            ]
        )
    ):
        return None
    fromkey = "from_" if "from_" in tree.args else "from"
    frm = tree.args.get(fromkey)
    if not frm or tree.args.get("joins"):
        return None
    _, pks, _ = schema_fields(db)
    if isinstance(frm.this, exp.Table):
        tab = frm.this
        entity = tab.name.lower()
        if not match_table(phrase, entity) or len(pks.get(entity, set())) != 1:
            return None
        key = exp.column(next(iter(pks[entity])), table=tab.alias_or_name)
        if not isinstance(a.this, exp.Star):
            if (
                not isinstance(a.this, exp.Column)
                or a.this.name.lower() != key.name.lower()
            ):
                return None
        enum = tree.copy()
        enum.set("expressions", [key])
        return dict(entity=entity, count_sql=sql, enumerator=enum.sql(dialect="sqlite"))
    if (
        isinstance(frm.this, exp.Subquery)
        and isinstance(a.this, exp.Star)
        and (not tree.args.get("where"))
    ):
        inner = frm.this.this
        if not isinstance(inner, exp.Select) or len(inner.expressions) != 1:
            return None
        key = inner.expressions[0]
        key = key.this if isinstance(key, exp.Alias) else key
        if not isinstance(key, exp.Column):
            return None
        entities = [tb for tb in identity(key, inner, db) if match_table(phrase, tb)]
        if len(entities) != 1:
            return None
        return dict(
            entity=entities[0], count_sql=sql, enumerator=inner.sql(dialect="sqlite")
        )
    return None


def reference_proposal(sql, db, q, previous):
    if not previous:
        return None
    m = re.search("\\b(?:these|those)\\s+(\\d+|" + "|".join(WORDS) + ")\\b", q, re.I)
    if not m or re.search("\\b(first|top|random|sample|any|at most|up to)\\b", q, re.I):
        return None
    n = int(m.group(1)) if m.group(1).isdigit() else WORDS[m.group(1).lower()]
    t = parse(sql)
    if not isinstance(t, exp.Select) or any(
        (t.args.get(k) for k in ["order", "offset", "with", "with_"])
    ):
        return None
    lim = t.args.get("limit")
    if (
        not lim
        or not isinstance(lim.expression, exp.Literal)
        or lim.expression.is_string
        or (str(lim.expression.this) != str(n))
    ):
        return None
    entity = previous["entity"]
    fields, pks, _ = schema_fields(db)
    tables = [x for x in t.find_all(exp.Table) if x.find_ancestor(exp.Select) is t]
    found = [x for x in tables if x.name.lower() == entity]
    if len(found) != 1 or len(pks.get(entity, set())) != 1:
        return None
    anchor = found[0]
    aliases = {x.alias_or_name.lower(): x.name.lower() for x in tables}
    for p in t.expressions:
        col = p.this if isinstance(p, exp.Alias) else p
        if not isinstance(col, exp.Column):
            return None
        if col.table:
            if aliases.get(col.table.lower()) != entity:
                return None
        else:
            owners = [
                tb
                for tb in aliases.values()
                if col.name.lower() in fields.get(tb, set())
            ]
            if owners != [entity]:
                return None
    new = re.sub("\\s+LIMIT\\s+" + str(n) + "\\s*;?\\s*$", "", sql, flags=re.I)
    if new == sql:
        return None
    enum = t.copy()
    enum.set("limit", None)
    enum.set("distinct", None)
    enum.set(
        "expressions", [exp.column(next(iter(pks[entity])), table=anchor.alias_or_name)]
    )
    return dict(
        sql=new,
        n=n,
        entity=entity,
        current_keys=enum.sql(dialect="sqlite"),
        previous=dict(previous),
    )


def proof(sql, p, db, index, all_sql):
    norm = lambda s: remove_distinct(postprocess(s))
    prev = p["previous"]
    copies = 0

    def checks(run, fn):
        scalar = run(fn(prev["count_sql"]))
        oldkeys = run(fn(prev["enumerator"]))
        newkeys = run(fn(p["current_keys"]))
        full = run(fn(p["sql"]))
        limited = run(fn(sql))
        if len(scalar) != 1 or len(scalar[0]) != 1:
            return None
        value = scalar[0][0]
        if (
            not isinstance(value, int)
            or value != len(oldkeys)
            or len(full) != value
            or (Counter(map(tuple, oldkeys)) != Counter(map(tuple, newkeys)))
        ):
            return None
        return (value, Counter(map(tuple, full)) != Counter(map(tuple, limited)))

    def on_original(s):
        rows = execute(s, db)
        if rows is None:
            raise ValueError("original execution unknown")
        return rows

    try:
        for fn in [lambda s: s, norm]:
            c = checks(on_original, fn)
            if c is None or c[0] != p["n"]:
                return None
    except ValueError:
        return None
    lits = G.sql_literals(all_sql + [prev["count_sql"], prev["enumerator"]])
    for k in range(8):
        con = G.build(db, lits, probe_seed("reference", index, k))
        try:

            def run(s):
                start = time.monotonic()
                con.set_progress_handler(
                    lambda: int(time.monotonic() - start > 3), 10000
                )
                rows = con.execute(s).fetchmany(20001)
                if len(rows) > 20000:
                    raise OverflowError("row cap")
                return rows

            cs = [checks(run, fn) for fn in [lambda s: s, norm]]
            if any((c is None for c in cs)):
                return None
            copies += all((c[1] for c in cs))
        except (sqlite3.Error, OverflowError):
            return None
        finally:
            con.close()
    return (
        dict(p, proof=dict(identity_multiset_copies=8, truncating_copies=copies))
        if copies >= 2
        else None
    )


def aligned(p, kind, db, index, all_sql, candidates):
    normal = lambda s: remove_distinct(postprocess(s))
    lits = G.sql_literals(all_sql)
    if kind == "reference":
        previous = p["previous"]
        lits = G.sql_literals(all_sql + [previous["count_sql"], previous["enumerator"]])
    candidates = list(dict.fromkeys(candidates))
    active = set(candidates)

    def compare(run):
        refs = {fn: run(fn(p["sql"])) for fn in [lambda s: s, normal]}
        for s in list(active):
            for fn, ref in refs.items():
                got = run(fn(s))
                if ref is None or got is None or (not result_eq(ref, got, False)):
                    active.discard(s)
                    break

    compare(lambda s: execute(s, db))
    if not active:
        return set()
    for k in range(8):
        seed = (
            probe_seed("count", index, k)
            if kind == "count"
            else probe_seed("reference", index, k)
        )
        con = G.build(db, lits, seed)
        try:

            def run(s):
                start = time.monotonic()
                con.set_progress_handler(
                    lambda: int(time.monotonic() - start > 3), 10000
                )
                try:
                    rows = con.execute(s).fetchmany(20001)
                    return rows if len(rows) <= 20000 else None
                except (sqlite3.Error, sqlite3.Warning):
                    return None

            compare(run)
        finally:
            con.close()
        if not active:
            break
    return active


class Selector:
    def __init__(self):
        self.ledger = {}
        self.index = 0

    def choose(self, t, info=None):
        i = self.index
        self.index += 1
        key = str(t["did"])
        from . import selection as S

        details = {}
        chosen = S.select(t, info=details)
        before = chosen
        all_sql = [c["sql"] for c in t["cands"] if c["sql"]]
        p = structural(chosen["sql"], t["db"], t["q"])
        kind = None
        if p:
            p = prove(chosen["sql"], p, t["db"], i, all_sql)
        if p:
            kind = "count"
        else:
            p = reference_proposal(chosen["sql"], t["db"], t["q"], self.ledger.get(key))
            if p:
                p = proof(chosen["sql"], p, t["db"], i, all_sql)
            if p:
                kind = "reference"
        if p:
            matches = aligned(
                p,
                kind,
                t["db"],
                i,
                all_sql,
                [c["sql"] for c in t["cands"] if S.exq(c["sql"], t["db"]) is not None],
            )
            if matches:
                restricted = dict(
                    t, cands=[c for c in t["cands"] if c["sql"] in matches]
                )
                chosen = S.select(restricted)
                if chosen["sql"] != before["sql"]:
                    for group, indices in details.get("groups", {}).items():
                        if any(
                            (
                                t["cands"][k]["slot"] == chosen["slot"]
                                and t["cands"][k]["sql"] == chosen["sql"]
                                for k in indices
                            )
                        ):
                            details["win"] = group
                            break
        self.ledger[key] = contract(chosen["sql"], t["db"], t["q"])
        if info is not None:
            info.update(details)
        return chosen
