"""Match question spans against SQLite text values."""

import os
import re

from ..database import ROOT

_VH_IDX = {}
_VH_STOP = {
    "the",
    "and",
    "for",
    "with",
    "what",
    "which",
    "who",
    "are",
    "all",
    "show",
    "list",
    "give",
    "find",
    "how",
    "many",
    "that",
    "this",
    "those",
    "these",
    "them",
    "their",
    "have",
    "has",
    "was",
    "were",
    "from",
    "each",
    "number",
    "name",
    "names",
    "about",
    "more",
    "than",
    "less",
    "most",
    "least",
    "also",
    "only",
    "other",
    "there",
    "its",
}


def _vh_index(dataset, db_id):
    key = (dataset, db_id)
    if key in _VH_IDX:
        return _VH_IDX[key]
    import sqlite3

    idx = {}
    p = os.path.join(ROOT / "data" / dataset, "database", db_id, db_id + ".sqlite")
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        con.text_factory = lambda b: str(b, "utf-8", "ignore")
        for (t,) in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall():
            for c in [
                r[1] for r in con.execute(f'PRAGMA table_info("{t}")').fetchall()
            ]:
                try:
                    for (v,) in con.execute(
                        f'SELECT DISTINCT "{c}" FROM "{t}" LIMIT 3000'
                    ).fetchall():
                        if (
                            isinstance(v, str)
                            and v.strip()
                            and (not re.match("^-?[\\d.]+$", v.strip()))
                        ):
                            idx.setdefault(v.strip().lower(), set()).add(f"{t}.{c}")
                except Exception:
                    pass
        con.close()
    except Exception:
        pass
    _VH_IDX[key] = idx
    return idx


def _value_hint_line(dataset, db_id, question, max_items=8):
    idx = _vh_index(dataset, db_id)
    if not idx:
        return ""
    q = question.strip()
    cands = [
        m.strip()
        for m in re.findall("[\"\\u201c\\u2018\\'](.+?)[\"\\u201d\\u2019\\']", q)
    ]
    toks = re.findall("[A-Za-z0-9][A-Za-z0-9\\-\\.&/']*", q)
    for n in (4, 3, 2, 1):
        for i in range(len(toks) - n + 1):
            g = " ".join(toks[i : i + n])
            if n == 1 and (len(g) < 3 or g.lower() in _VH_STOP):
                continue
            cands.append(g)
    seen, out = (set(), [])
    for c in cands:
        k = c.lower().strip(" .?!,'")
        if not k or k in seen or k not in idx:
            continue
        seen.add(k)
        if any((k in s_ and k != s_ for s_ in seen)):
            continue
        out.append(f"'{c.strip(' .?!,')}' -> {', '.join(sorted(idx[k]))}")
        if len(out) >= max_items:
            break
    return (
        "Values from the question found in the database (value -> table.column where it occurs): "
        + "; ".join(out)
        + "\n"
        if out
        else ""
    )
