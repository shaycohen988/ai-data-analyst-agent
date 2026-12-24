"""Measures search on its own, without a model.

    python -m evals.search dev

A table counts as needed if the reference query uses it. The right definition is the note that
BIRD wrote for that question.
"""

import argparse
import statistics
from collections.abc import Callable

import sqlglot
from sqlglot import exp

from evals.dataset import INDEX, Question, load
from services.retrieval import embed
from services.retrieval.index import Index


def needed_tables(sql: str) -> set[str]:
    tree = sqlglot.parse_one(sql, read="sqlite")
    temporary = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    return {table.name.lower() for table in tree.find_all(exp.Table)} - temporary


def percent(questions: list[Question], hit: Callable[[Question], bool]) -> str:
    return f"{100 * sum(map(hit, questions)) / len(questions):.1f}%"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("split", choices=["dev", "test"])
    args = parser.parse_args()
    questions, index = load(args.split), Index(INDEX, embed.load())

    print(f"{len(questions)} {args.split} questions\n")
    print("| Tables by keyword | All needed tables found | Median characters sent |")
    print("| --- | --- | --- |")
    for count in (3, 5, 8):
        found = {q.id: index.search(q.text, tables=count).tables for q in questions}

        def complete(q: Question, found=found) -> bool:
            return needed_tables(q.sql) <= {table.name.lower() for table in found[q.id]}

        size = statistics.median(sum(len(t.schema_text) for t in ts) for ts in found.values())
        print(f"| {count}, plus linked tables | {percent(questions, complete)} | {size:,.0f} |")

    noted = [q for q in questions if q.definition]
    print("\n| Definitions | Right one found |\n| --- | --- |")
    for count in (1, 3, 5):

        def right(q: Question, count=count) -> bool:
            notes = index.search(q.text, definitions=count).definitions
            return q.definition in {note.text for note in notes}

        print(f"| {count} | {percent(noted, right)} |")


if __name__ == "__main__":
    main()
