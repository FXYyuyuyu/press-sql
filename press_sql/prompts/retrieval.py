"""Turn classification and lexical features for demonstration retrieval."""

import json
import re
from collections import defaultdict
from pathlib import Path

import numpy as np

_BACKREF = re.compile("\\b(these|those|them|the above|the ones?|it|that|there|same)\\b")
_STOP = set(
    "what which who whose how many the a an of in on for to is are was list show give find all and or with by name names number".split()
)


def classify_op(cur_q):
    q = " " + cur_q.lower().strip() + " "
    back = bool(_BACKREF.search(q))
    if re.search("how many|number of|count of|total number", q):
        return "AGGREGATE"
    if re.search(
        "\\border by|\\bsort|highest|lowest|most|least|maximum|minimum|top ", q
    ):
        return "SORT"
    if re.search(
        "\\balso\\b|as well|in addition|\\btoo\\b|other than|except|not (in|one of)", q
    ):
        return "SET"
    if not back:
        return "SCRATCH"
    return "REFINE"


def _toks(s):
    return {
        w
        for w in re.findall("[a-z][a-z0-9]+", s.lower())
        if w not in _STOP and len(w) > 2
    }


_FORM = set(
    "what which who whose how many list show give find all name names number".split()
)


def _form_toks(q):
    w = re.findall("[a-z]+", (q or "").lower())
    return set(w[:3]) | set(w) & _FORM


def pair_key(prev_q, cur_q):
    return f"{(prev_q or '').strip()} [SEP] {(cur_q or '').strip()}"


HERE = Path(__file__).parent


def resource(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def training(path):
    return [d for d in json.loads(path.read_text(encoding="utf-8")) if d["interaction"]]


def query(turn):
    return " ".join(turn["query"].strip("\t ;").split())


def terms(text):
    return set(re.findall(r"[a-z0-9]+", text.lower()))


class Demonstrations:
    def __init__(self, dataset, encoder):
        self.buckets = defaultdict(list)
        self.encoder = encoder
        self.vectors = {}
        for d in training(Path("data") / dataset / "train.json"):
            prev = None
            for turn in d["interaction"]:
                q = turn["utterance"]
                bucket = classify_op(q) if prev else "FIRST"
                self.buckets[bucket].append(
                    (
                        prev["utterance"] if prev else "",
                        query(prev) if prev else "",
                        q,
                        query(turn),
                    )
                )
                prev = turn
        for bucket, items in self.buckets.items():
            self.vectors[bucket] = encoder.encode(
                [pair_key(a, b) for a, _, b, _ in items],
                batch_size=256,
                normalize_embeddings=True,
            )
        source = training(Path("data/sparc/train.json"))
        self.lessons = []
        for i, j, mistake, lesson in resource("lessons.json"):
            d = source[i]
            ts = d["interaction"]
            q = ts[j]["utterance"]
            prev = ts[j - 1]["utterance"] if j else ""
            example = (
                f"- Question: {q}"
                + (f" (follow-up to: {prev})" if prev else "")
                + f"\n  Mistake: {mistake}\n  Lesson: {lesson}\n  Correct SQL: {query(ts[j])}\n"
            )
            self.lessons.append((d["database_id"], terms(prev + " " + q), example))

    def guidance(self, db, q):
        words = terms(q)
        selected = sorted(
            (e for e in self.lessons if e[0] != db),
            key=lambda e: -len(e[1] & words) / max(1, len(e[1] | words)),
        )[:3]
        return (
            "Lessons from mistakes made on similar questions in other databases (use the lesson, not their table names):\n"
            + "".join(e[2] for e in selected)
            + "\n"
        )

    def render(self, questions, semantic):
        first = len(questions) == 1
        cur = questions[-1]
        prev = "" if first else questions[-2]
        bucket = "FIRST" if first else classify_op(cur)
        examples = self.buckets[bucket]
        if semantic:
            vector = self.encoder.encode(
                [pair_key(prev, cur)], normalize_embeddings=True
            )[0]
            chosen = [
                examples[i] for i in np.argsort(-(self.vectors[bucket] @ vector))[:6]
            ]
        elif first:
            words, form = _toks(cur), _form_toks(cur)
            chosen = sorted(
                examples,
                key=lambda e: -(
                    len(words & _toks(e[2])) + 0.2 * len(form & _form_toks(e[2]))
                ),
            )[:6]
        else:
            words = _toks(prev) | _toks(cur)
            chosen = sorted(
                examples, key=lambda e: -len(words & (_toks(e[0]) | _toks(e[2])))
            )[:6]
        lines = [
            "Similar gold examples (question -> correct SQL):"
            if first
            else "Similar gold transition examples (how the SQL changes for this kind of follow-up):"
        ]
        for i, (_, before, q, sql) in enumerate(chosen, 1):
            lines.append(f"Example {i}:")
            if first:
                lines.append(f"  Question: {q}")
            else:
                lines.extend(
                    [f"  Previous SQL: {before}", f"  Follow-up question: {q}"]
                )
            lines.append(f"  Correct SQL: {sql}")
        return "\n".join(lines) + "\n"
