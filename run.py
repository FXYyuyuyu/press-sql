"""Run the paper configuration with an OpenAI-compatible Qwen3 endpoint."""

import argparse
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=["sparc", "cosql"])
    parser.add_argument("--url", default="http://localhost:8000/v1")
    parser.add_argument("--model", default="Qwen3-8B")
    parser.add_argument("--tokenizer", default="Qwen/Qwen3-8B")
    parser.add_argument("--encoder", default="BAAI/bge-base-en-v1.5")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.environ["PRESS_DATASET"] = args.dataset
    from openai import OpenAI
    from sentence_transformers import SentenceTransformer
    from transformers import AutoTokenizer

    from press_sql.database import directory
    from press_sql.prompts import BUDGET, THINK
    from press_sql.prompts.retrieval import Demonstrations
    from press_sql.selection import Decision

    tokenizer = AutoTokenizer.from_pretrained(args.tokenizer)
    client = OpenAI(
        base_url=args.url, api_key=os.getenv("OPENAI_API_KEY", "local"), timeout=900
    )
    demos = Demonstrations(
        args.dataset, SentenceTransformer(args.encoder, device="cpu")
    )
    decision = Decision()

    def generate(slot, messages):
        length = len(
            tokenizer.apply_chat_template(
                messages,
                tokenize=True,
                add_generation_prompt=True,
                enable_thinking=THINK[slot],
            )
        )
        budget = min(BUDGET[slot], 16384 - length - 128)
        if budget <= 0:
            raise ValueError("Prompt exceeds context budget")
        answer = client.chat.completions.create(
            model=args.model,
            messages=messages,
            temperature=0,
            top_p=1,
            max_tokens=budget,
            extra_body={"chat_template_kwargs": {"enable_thinking": THINK[slot]}},
        )
        return answer.choices[0].message.content or ""

    dialogues = [
        d for d in json.loads((directory / "dev.json").read_text()) if d["interaction"]
    ]
    with (
        args.output.open("x", encoding="utf-8") as out,
        ThreadPoolExecutor(6) as executor,
    ):
        for i, d in enumerate(dialogues):
            turns = dialogue(
                i,
                d["database_id"],
                [t["utterance"] for t in d["interaction"]],
                demos,
                decision,
                generate,
                executor,
            )
            print(json.dumps(turns, ensure_ascii=False), file=out, flush=True)
            print(f"{args.dataset} {i + 1}/{len(dialogues)}", flush=True)


def extract(slot, db, q, raw):
    from press_sql.database import path
    from press_sql.extraction import (
        _extract_sql,
        build_value_map,
        fix,
        snap_literals,
        structured_postprocess,
    )

    response = raw
    if slot in (1, 2, 5, 6):
        text = re.sub(r"(?s)<think>.*?</think>", "", raw).strip()
        if slot == 1:
            header = re.sub(r"(?im)^\s*SQL\s*:.*$", "", text).strip()
        else:
            key = {2: "EDIT", 5: "OPS", 6: "SELF-CONTAINED"}[slot]
            match = re.search(r"(?im)^\s*" + key + r"\s*:\s*(.+)$", text)
            value = match[1].strip() if match else ""
            header = key + ": " + (value or (q if slot == 6 else ""))
        response = header + "\nSQL: " + _extract_sql(text)
    sql = structured_postprocess(response, path(db))
    sql = snap_literals(sql, build_value_map(path(db)))
    if slot in (3, 5) and sql:
        new = fix(sql)
        lines = list(re.finditer(r"(?im)^\s*SQL\s*:\s*.*$", response))
        if lines and new != sql:
            response = (
                response[: lines[-1].start()]
                + "SQL: "
                + new
                + response[lines[-1].end() :]
            )
        sql = new
    return response, sql


def dialogue(did, db, questions, demos, decision, generate, executor):
    from press_sql.prompts import PRIVATE, private
    from press_sql.prompts.shared import arbitration, contest
    from press_sql.repair import repair

    histories = [[] for _ in PRIVATE]
    records = []
    for t, q in enumerate(questions):
        qs = questions[: t + 1]
        pending = [
            executor.submit(generate, i, private(i, db, qs, h, demos))
            for i, h in enumerate(histories)
        ]
        pool = []
        for i, future in enumerate(pending):
            response, sql = extract(i, db, q, future.result())
            histories[i].append((response, sql))
            pool.append(repair(sql, db))
        options = contest(db, qs, pool)
        if options:
            messages = arbitration(did, db, qs, records[-1]["sql"], options)
            _, sql = extract(6, db, q, generate(6, messages))
            pool.append(repair(sql, db))
        chosen = decision.choose(did, db, qs, pool)
        records.append(dict(db=db, sql=chosen, candidates=pool))
    return records


if __name__ == "__main__":
    main()
