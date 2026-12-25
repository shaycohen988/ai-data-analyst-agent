"""Measures search on its own, without the model that answers.

    python -m evals.search dev
    python -m evals.search dev --reworded             # the questions that evals.reword wrote
    python -m evals.search dev --index other/index.db

It compares searching by words, by meaning, and both, always with the numbers of tables and
definitions that the app uses, and the first version of this project. A table counts as needed if
the reference query uses it. The right definition is the note that BIRD wrote for that question.
"""

import argparse
import json
import sqlite3
import statistics
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import sqlglot
from sqlglot import exp

from contracts.agent import Settings
from contracts.retrieval import SearchResponse
from evals.dataset import INDEX, REWORDED, Question, load
from evals.reword import ENOUGH, kept
from evals.statistics import mcnemar
from services.retrieval import embed
from services.retrieval.index import By, Index
from services.retrieval.text import keyword_query


def needed_tables(sql: str) -> set[str]:
    tree = sqlglot.parse_one(sql, read="sqlite")
    temporary = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    return {table.name.lower() for table in tree.find_all(exp.Table)} - temporary


def reworded(questions: list[Question]) -> list[Question]:
    """Leaves out what tests nothing: questions that the model only repeated, or got wrong."""
    texts = json.loads(REWORDED.read_text("utf-8"))
    return [
        replace(question, text=text)
        for question in questions
        if question.id in texts
        and not texts[question.id].get("wrong")
        and kept(question.text, text := texts[question.id]["text"])[1] <= ENOUGH
    ]


class FirstVersion:
    """Search as it was before descriptions and vectors: names of tables and columns only."""

    def __init__(self, index: Index):
        self.index = index
        self.db = sqlite3.connect(":memory:")
        self.db.execute("CREATE VIRTUAL TABLE t USING fts5(names, tokenize = 'porter unicode61')")
        with index._connect() as db:
            rows = db.execute("SELECT rowid, names FROM tables").fetchall()
        self.db.executemany("INSERT INTO t (rowid, names) VALUES (?, ?)", rows)

    def search(self, query: str) -> SearchResponse:
        hits = self.db.execute(
            "SELECT rowid FROM t WHERE t MATCH ? ORDER BY bm25(t), rowid LIMIT 5",
            (keyword_query(query) or '""',),
        )
        names = [self.index.names[id_] for (id_,) in hits]
        names += [link for name in names for link in self.index.links.get(name, [])]
        return SearchResponse(
            tables=self.index.tables({name.lower() for name in names}),
            definitions=self.index.search(query, definitions=3, by="words").definitions,
        )


def judge(found: SearchResponse, question: Question) -> tuple[bool, bool, int]:
    """Whether every needed table and the definition were found, and the characters sent."""
    tables = {table.name.lower() for table in found.tables}
    notes = {note.text for note in found.definitions}
    size = sum(len(table.schema_text) for table in found.tables) + sum(map(len, notes))
    has_definition = not question.definition or question.definition in notes
    return needed_tables(question.sql) <= tables, has_definition, size


def compare(complete: dict[str, list[bool]], first: str, second: str) -> str:
    pairs = list(zip(complete[first], complete[second], strict=True))
    lost, won = pairs.count((True, False)), pairs.count((False, True))
    return f"{second} against {first}: wins {won}, loses {lost}, p = {mcnemar(lost, won):.3f}"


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
    first = FirstVersion(index)

    def by(way: By) -> Callable[[str], SearchResponse]:
        return lambda text: index.search(text, settings.tables, settings.definitions, way)

    ways = {
        "first version": first.search,
        "words": by("words"),
        "meaning": by("meaning"),
        "both": by("both"),
    }
    print(f"{len(questions)} {args.split} questions{', reworded' if args.reworded else ''}.")
    print(f"{settings.tables} tables plus linked ones, {settings.definitions} definitions.")
    print("First version: names only, 5 tables plus linked ones, 3 definitions.\n")
    print("| Search by | All tables found | Definition found | Both found | Median characters |")
    print("| --- | --- | --- | --- | --- |")
    complete = {}
    for name, search in ways.items():
        results = [judge(search(question.text), question) for question in questions]
        complete[name] = [tables and definition for tables, definition, _ in results]
        columns = [[r[0] for r in results], [r[1] for r in results], complete[name]]
        shares = " | ".join(f"{sum(c)} ({100 * sum(c) / len(c):.1f}%)" for c in columns)
        print(f"| {name} | {shares} | {statistics.median(r[2] for r in results):,.0f} |")
    print()
    for other in ("first version", "words"):
        print(compare(complete, other, "both"))


if __name__ == "__main__":
    main()
