"""Private chain prompts in the fixed voting order. History holds (response, SQL) pairs."""

import re
import sqlite3
from contextlib import closing
from functools import lru_cache

from ..database import DATASET, TABLES, path
from . import templates as T
from .retrieval import resource
from .values import _value_hint_line

PRIVATE = ("lexical", "planning", "editing", "semantic", "fixed", "operations")
THINK = (True, True, False, True, False, True, True)
BUDGET = (4000, 4000, 1500, 4000, 2000, 4000, 4000)


@lru_cache(64)
def schema(db):
    meta = TABLES[db]
    cols = meta["column_names_original"]
    tables = meta["table_names_original"]
    lines = []
    with closing(
        sqlite3.connect(path(db).resolve().as_uri() + "?mode=ro", uri=True)
    ) as conn:
        conn.text_factory = lambda b: b.decode(errors="ignore")
        for i, name in enumerate(tables):
            fields = [
                f"    {col} {meta['column_types'][k]}"
                for k, (t, col) in enumerate(cols)
                if i == t
            ]
            keys = [cols[k][1] for k in meta["primary_keys"] if cols[k][0] == i]
            if keys:
                fields.append("    primary key (" + ", ".join(keys) + ")")
            for a, b in meta["foreign_keys"]:
                if cols[a][0] == i:
                    fields.append(
                        f"    foreign key ({cols[a][1]}) references {tables[cols[b][0]]}({cols[b][1]})"
                    )
            lines.append("create table " + name + " (\n" + ",\n".join(fields) + "\n)")
            rows = conn.execute(
                'SELECT * FROM "' + name.replace('"', '""') + '" LIMIT 3'
            ).fetchall()
            if rows:
                lines.extend(
                    [
                        "/*",
                        str(len(rows))
                        + " example row"
                        + ("s" if len(rows) > 1 else "")
                        + f" from table {name}:",
                        "\t".join(c for t, c in cols if t == i),
                    ]
                )
                lines.extend("\t".join(map(str, r)) for r in rows)
                lines.append("*/")
    return "\n".join(lines)


def user(content):
    return dict(role="user", content=content)


def system(content):
    return dict(role="system", content=content)


def operations(db, history, previous):
    spec = resource("operations.json")
    lines = ["SQL operation catalog (mined from the training data):"]
    for c in spec["catalog"]:
        line = f"- {c['comp']}: {c['usage']}."
        if c.get("cues"):
            line += " Typical wording: " + ", ".join(c["cues"]) + "."
        e = next((e for e in c.get("examples", []) if e["db"] != db), None)
        if e:
            line += f"\n    e.g. Q: {e['q']}\n         SQL: {e['sql']}"
        lines.append(line)
    text = "\n".join(lines) + "\n\n"
    instruction = T.FOLLOWUP if history else T.OPERATIONS
    if history:
        text += "In FOLLOW-UP questions, these operations are typically newly introduced by the following wording:\n"
        text += (
            "\n".join(
                "- " + k + ": " + ", ".join(v) for k, v in spec["followup"].items()
            )
            + "\n\n"
        )
        text += "Previous questions:\n" + previous + "\n"
        response, sql = history[-1]
        match = re.search(r"(?im)^\s*OPS\s*:\s*(.+)$", response)
        if match:
            text += "Previous operations: " + match[1].strip() + "\n"
        text += "Previous SQL: " + (sql or "(none)") + "\n\n"
    else:
        text += "This is the first question of the conversation.\n\n"
    return instruction, text


def private(slot, db, questions, history, demos):
    if len(history) != len(questions) - 1:
        raise ValueError("Incomplete private history")
    kind = PRIVATE[slot]
    ddl = "Database schema:\n" + schema(db)
    previous = "\n".join(f"{i}. {q}" for i, q in enumerate(questions[:-1], 1))
    q = questions[-1]
    if kind == "editing":
        sql = history[-1][1] if history else ""
        return [
            system(T.EDIT),
            user(
                ddl
                + "\n\nPrevious questions:\n"
                + (previous or "(none)")
                + "\n\nPrevious SQL: "
                + (sql or "(none - this is the first question; write a new query)")
                + "\n\nFollow-up question: "
                + q
            ),
        ]
    if kind == "operations":
        instruction, body = operations(db, history, previous)
        return [
            system(instruction),
            user(ddl + "\n\n" + body + "Current question: " + q),
        ]
    instruction = T.PLAN if kind == "planning" else T.SYSTEM
    if kind == "semantic" and not history:
        instruction += T.SHAPE
    messages = [system(instruction)]
    if kind != "planning":
        messages.extend(T.DEMOS)
    messages.append(user(ddl))
    for earlier, (response, _) in zip(questions, history):
        messages.extend(
            [user("Question: " + earlier), dict(role="assistant", content=response)]
        )
    prefix = ""
    if kind in ("lexical", "semantic"):
        prefix = demos.render(questions, kind == "semantic")
        if kind == "lexical" and not history:
            prefix += demos.guidance(db, q)
        if kind == "semantic" and history:
            prefix += _value_hint_line(DATASET, db, q)
    return messages + [user(prefix + "Question: " + q)]
