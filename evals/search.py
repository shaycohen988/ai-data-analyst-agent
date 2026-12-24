"""Measures search on its own, without the model that answers.

    python -m evals.search dev
    python -m evals.search dev --reworded             # the questions that evals.reword wrote
    python -m evals.search dev --index other/index.db

It compares searching by words, by meaning, and both, always with the numbers of tables and
definitions that the app uses. A table counts as needed if the reference query uses it. The right
definition is the note that BIRD wrote for that question.
"""

import argparse
import json
import statistics
from dataclasses import replace
from pathlib import Path

import sqlglot
from sqlglot import exp

from contracts.agent import Settings
from evals.dataset import INDEX, REWORDED, Question, load
from evals.reword import ENOUGH, kept
from evals.statistics import mcnemar
from services.retrieval import embed
from services.retrieval.index import By, Index


def needed_tables(sql: str) -> set[str]:
    tree = sqlglot.parse_one(sql, read="sqlite")
    temporary = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    return {table.name.lower() for table in tree.find_all(exp.Table)} - temporary


def reworded(questions: list[Question]) -> list[Question]:
    """Leaves out questions that the model could only repeat, because they would test nothing."""
    texts = json.loads(REWORDED.read_text("utf-8"))
    return [
        replace(question, text=text)
        for question in questions
        if question.id in texts
        and kept(question.text, text := texts[question.id]["text"])[1] <= ENOUGH
    ]


def try_search(
    index: Index, question: Question, by: By, settings: Settings
) -> tuple[bool, bool, int]:
    """Whether every needed table and the definition were found, and the characters sent."""
    found = index.search(question.text, settings.tables, settings.definitions, by)
    tables = {table.name.lower() for table in found.tables}
    notes = {note.text for note in found.definitions}
    size = sum(len(table.schema_text) for table in found.tables) + sum(map(len, notes))
    has_definition = not question.definition or question.definition in notes
    return needed_tables(question.sql) <= tables, has_definition, size


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("split", choices=["dev", "test"])
    parser.add_argument("--reworded", action="store_true")
    parser.add_argument("--index", type=Path, default=INDEX)
    args = parser.parse_args()
    questions = load(args.split)
    if args.reworded:
        questions = reworded(questions)
    index, settings = Index(args.index, embed.load()), Settings()

    print(f"{len(questions)} {args.split} questions{', reworded' if args.reworded else ''}.")
    print(f"{settings.tables} tables plus linked ones, {settings.definitions} definitions.\n")
    print("| Search by | All tables found | Definition found | Both found | Median characters |")
    print("| --- | --- | --- | --- | --- |")
    complete = {}
    for by in ("words", "meaning", "both"):
        results = [try_search(index, question, by, settings) for question in questions]
        complete[by] = [tables and definition for tables, definition, _ in results]
        columns = [[r[0] for r in results], [r[1] for r in results], complete[by]]
        shares = " | ".join(f"{sum(c)} ({100 * sum(c) / len(c):.1f}%)" for c in columns)
        print(f"| {by} | {shares} | {statistics.median(r[2] for r in results):,.0f} |")

    pairs = list(zip(complete["words"], complete["both"], strict=True))
    lost, won = pairs.count((True, False)), pairs.count((False, True))
    print(f"\nAgainst words alone, both together win {won} questions and lose {lost}", end="")
    print(f" (p = {mcnemar(lost, won):.2f}).")


if __name__ == "__main__":
    main()
