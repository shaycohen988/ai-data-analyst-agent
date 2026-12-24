"""Compares the result of each generated query with the result of the reference query.

    python -m evals.grade runs/agent-dev.jsonl
    python -m evals.grade --self-check dev

Grading is separate from generation, so a change here never means running the model again.
"""

import argparse
import json
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from evals.dataset import WAREHOUSE, load

Outcome = Literal["correct", "wrong", "no answer"]
TIMEOUT_SECONDS = 60


class Grader:
    def __init__(self, warehouse: Path = WAREHOUSE, timeout_seconds: float = TIMEOUT_SECONDS):
        self.uri = f"{warehouse.resolve().as_uri()}?mode=ro"
        self.timeout_seconds = timeout_seconds

    def grade(self, sql: str | None, reference: str) -> Outcome:
        """BIRD's rule: the same set of rows. Order and duplicates do not matter."""
        if not sql:
            return "no answer"
        expected = self.rows(reference)  # A broken reference must stop the run, not score zero.
        try:
            return "correct" if self.rows(sql) == expected else "wrong"
        except sqlite3.Error:
            return "wrong"

    def rows(self, sql: str) -> set[tuple]:
        db = sqlite3.connect(self.uri, uri=True)
        db.text_factory = lambda raw: raw.decode("utf-8", "replace")
        deadline = time.perf_counter() + self.timeout_seconds
        db.set_progress_handler(lambda: time.perf_counter() > deadline, 100_000)
        try:
            return set(db.execute(sql))
        finally:
            db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path, nargs="?", help="file written by evals.run")
    parser.add_argument("--self-check", choices=["dev", "test"], metavar="SPLIT")
    args = parser.parse_args()
    grader = Grader()

    if args.self_check:
        references = [question.sql for question in load(args.self_check)]
        with ThreadPoolExecutor(4) as pool:
            outcomes = list(pool.map(lambda sql: grader.grade(sql, sql), references))
        print(f"{outcomes.count('correct')} of {len(outcomes)} references match themselves")
        sys.exit(outcomes.count("correct") != len(outcomes))

    if not args.run:
        parser.error("name a run file, or use --self-check")
    records = [json.loads(line) for line in args.run.read_text("utf-8").splitlines()]
    references = {q.id: q.sql for split in ("dev", "test") for q in load(split)}
    with ThreadPoolExecutor(4) as pool:
        outcomes = pool.map(lambda r: grader.grade(r["sql"], references[r["id"]]), records)
        graded = [record | {"outcome": outcome} for record, outcome in zip(records, outcomes)]
    target = args.run.with_suffix(".graded.jsonl")
    target.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in graded), "utf-8")
    print(f"Wrote {target}")


if __name__ == "__main__":
    main()
