# PRESS-SQL

**Private Reasoning and Evidence Sharing for Selection in Multi-Turn Text-to-SQL**

Six private chains answer each turn in parallel and keep their own responses. After database-guided repair, a shared chain can cast one additional vote on a contested follow-up. It reads the last submitted SQL and anonymous evidence from the two leading result groups. The selector checks the winning group on up to eight perturbed instances.

## Setup

Run from the repository root. Use a separate Python environment for the vLLM server. The client was tested with Python 3.9. The [official test-suite evaluator](https://github.com/taoyds/test-suite-sql-eval) provides the SQL parser and result comparison functions used by both selection and evaluation.

```bash
python -m pip install -r requirements.txt
python -m nltk.downloader punkt_tab
git clone https://github.com/taoyds/test-suite-sql-eval.git ../test-suite-sql-eval
git -C ../test-suite-sql-eval checkout e97acc546ecbee8fa27fa8dbf025ef61493a876c
export PYTHONPATH="$PWD/../test-suite-sql-eval"
export PYTHONHASHSEED=0
```

Place [SParC](https://yale-lily.github.io/sparc), [CoSQL](https://yale-lily.github.io/cosql) and the [official test databases](https://github.com/taoyds/test-suite-sql-eval#readme) locally.

```text
data/{sparc,cosql}/{train.json,dev.json,tables.json}
data/{sparc,cosql}/database/<db_id>/<db_id>.sqlite
data/sparc/database-testsuite/<db_id>/*.sqlite
```

Use the CoSQL SQL state tracking files as `train.json` and `dev.json`. Keep the original dialogue order. Both tasks use the SParC training file for the indexed prompt examples and the same test database suite for scoring. Test instances and development references are used only by the evaluator.

## Inference and evaluation

Start the server in the serving environment, then run the client commands in the environment configured above. The default endpoint is local. Prompts include schema and sample rows, so use a trusted endpoint.

```bash
VLLM_BATCH_INVARIANT=1 vllm serve Qwen/Qwen3-8B --served-model-name Qwen3-8B \
    --host 127.0.0.1 --max-model-len 16384 --enable-prefix-caching
```

```bash
for dataset in sparc cosql; do
    python run.py "$dataset" --output "$dataset.jsonl"
    python evaluate.py "$dataset" "$dataset.jsonl" --coverage
done
```

Each output line contains one dialogue, with the submitted SQL and repaired candidate pool for each turn. Evaluation reports question and interaction accuracy for exact match, execution and test-suite execution. The optional coverage score checks whether the pool contains a test-suite-correct query.

## Code

- [Private prompts](press_sql/prompts/__init__.py) use lexical retrieval, planning, minimal editing, semantic retrieval, fixed demonstrations and operation mapping, in voting order. [Templates](press_sql/prompts/templates.py) contain the full instructions. The adjacent JSON files supply operation examples, lessons and self-contained rewrites indexed by dialogue and turn after empty training dialogues are skipped.
- [Shared arbitration](press_sql/prompts/shared.py) builds the evidence summaries, selects three lexical examples and reranks the fourth using the disputed edits. Both leading groups must be nonempty, have at least two votes each and differ by at most one vote.
- [Repair](press_sql/repair.py), [voting and verification](press_sql/selection.py), [instance generation](press_sql/perturb.py) and [submission checks](press_sql/submission.py) run locally.

This standalone implementation recomputes repairs for every candidate. Replaying the paper's generated candidates reproduced the aggregate development scores. Individual SQL strings can differ from the archived submissions, and fresh generations can vary with the serving environment.
