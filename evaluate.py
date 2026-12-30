"""Question and interaction accuracy on the original database and the test suite."""

import argparse
import json
import os
from collections import Counter
from functools import lru_cache
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=["sparc", "cosql"])
    parser.add_argument("predictions", type=Path)
    parser.add_argument(
        "--suite", type=Path, default=Path("data/sparc/database-testsuite")
    )
    parser.add_argument("--coverage", action="store_true")
    args = parser.parse_args()
    os.environ["PRESS_DATASET"] = args.dataset
    from exec_eval import postprocess, remove_distinct, replace_cur_year

    from press_sql.comparison import compare_pair
    from press_sql.database import directory, path
    from press_sql.selection import structural_match

    def clean(s):
        return replace_cur_year(remove_distinct(postprocess(s)))

    @lru_cache(maxsize=1024)
    def match(db, sql, gold, suite):
        paths = sorted((args.suite / db).glob("*.sqlite")) if suite else [path(db)]
        if not paths:
            raise FileNotFoundError(args.suite / db)
        return all(
            compare_pair(p, clean(sql), clean(gold), "order by" in gold.lower()) is True
            for p in paths
        )

    dialogs = [
        d for d in json.loads((directory / "dev.json").read_text()) if d["interaction"]
    ]
    predictions = list(map(json.loads, args.predictions.read_text().splitlines()))
    if len(dialogs) != len(predictions):
        raise ValueError("Dialogue count mismatch")
    qm, im = Counter(), Counter()
    n = 0
    for d, answers in zip(dialogs, predictions):
        db = d["database_id"]
        if len(d["interaction"]) != len(answers):
            raise ValueError("Turn count mismatch")
        hits = Counter()
        for t, a in zip(d["interaction"], answers):
            if db != a["db"]:
                raise ValueError("Database mismatch")
            gold = " ".join(t["query"].strip("\t ;").split())
            sql = a["sql"]
            hits.update(
                EM=structural_match(sql, gold, db),
                EX=match(db, sql, gold, False),
                TS=match(db, sql, gold, True),
            )
            if args.coverage:
                hits.update(
                    coverage=any(
                        s and match(db, s, gold, True) for s in a["candidates"]
                    )
                )
        n += len(answers)
        qm.update(hits)
        im.update({k: v == len(answers) for k, v in hits.items()})
    for label, counts, total in [("QM", qm, n), ("IM", im, len(dialogs))]:
        print(label, total, {k: round(100 * v / total, 2) for k, v in counts.items()})


if __name__ == "__main__":
    main()
